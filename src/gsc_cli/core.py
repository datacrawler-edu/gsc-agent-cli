"""Núcleo de lógica de SOLO LECTURA para la API de Google Search Console.

Optimizado para uso intensivo desde terminal y agentes de IA locales:
- Imports perezosos (sin cargar googleapiclient hasta realizar una llamada de red).
- Caché en disco de propiedades por perfil (TTL 15 min) y resolución directa sin
  llamada extra cuando `--site` ya es una propiedad canónica (`sc-domain:` o `https://.../`).
- Reintentos automáticos con exponential backoff ante errores 429/5xx.
- Descarga paralela de periodos A y B en `comparar_periodos`.
- Atajos de fechas (`days`, `yoy`), proyección de campos (`fields`) y resumen
  compacto en `inspeccionar` (`summary=True`) para minimizar tokens.

No se exponen operaciones de escritura.
"""

from __future__ import annotations

import json
import os
import random
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from gsc_cli.auth import get_service
from gsc_cli.config import (
    atomic_write_text,
    get_default_site,
    get_profile_paths,
    resolve_profile_name,
)
from gsc_cli.errors import ToolError
from gsc_cli.export import normalize_rows, write_csv, write_excel

# Dimensiones de agrupación (alias flexibles -> valor que envía la API).
_DIMENSION_MAP = {
    "query": "query",
    "page": "page",
    "country": "country",
    "device": "device",
    "date": "date",
    "searchappearance": "searchAppearance",
    "hour": "hour",
    "brandedclassification": "brandedClassification",
}
ALLOWED_DIMENSIONS = sorted(set(_DIMENSION_MAP.values()))

# Dimensiones válidas para filtros (la API no admite date/hour como filtro).
_FILTER_DIMENSION_MAP = {
    "query": "query",
    "page": "page",
    "country": "country",
    "device": "device",
    "searchappearance": "searchAppearance",
    "brandedclassification": "brandedClassification",
}
ALLOWED_FILTER_DIMENSIONS = sorted(set(_FILTER_DIMENSION_MAP.values()))

_FILTER_OPERATOR_MAP = {
    "equals": "equals",
    "notequals": "notEquals",
    "contains": "contains",
    "notcontains": "notContains",
    "includingregex": "includingRegex",
    "excludingregex": "excludingRegex",
}
ALLOWED_FILTER_OPERATORS = sorted(set(_FILTER_OPERATOR_MAP.values()))

_SEARCH_TYPE_MAP = {
    "web": "web",
    "image": "image",
    "video": "video",
    "news": "news",
    "discover": "discover",
    "googlenews": "googleNews",
    "webmultimodal": "web_multimodal",
}
ALLOWED_SEARCH_TYPES = [
    "web",
    "image",
    "video",
    "news",
    "discover",
    "googleNews",
    "web_multimodal",
]

_DATA_STATE_MAP = {
    "all": "all",
    "final": "final",
    "hourlyall": "hourly_all",
}
ALLOWED_DATA_STATES = ["all", "final", "hourly_all"]

_AGGREGATION_MAP = {
    "auto": "AUTO",
    "byproperty": "BY_PROPERTY",
    "bypage": "BY_PAGE",
    "bynewsshowcasepanel": "BY_NEWS_SHOWCASE_PANEL",
}

_SCOPE_MAP = {
    "overall": "OVERALL",
    "generativeai": "GENERATIVE_AI",
}

MAX_ROWS_CAP = 100_000
API_MAX_ROW_LIMIT = 25_000
SITES_CACHE_TTL_SECONDS = 900  # 15 minutos en disco y memoria
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_CANONICAL_DOMAIN_RE = re.compile(r"^sc-domain:[^\s/]+$", re.IGNORECASE)
_CANONICAL_URL_RE = re.compile(r"^https?://[^\s/]+(?:/[^\s]*)?/$", re.IGNORECASE)

_sites_cache: Dict[str, Dict[str, Any]] = {}
_sites_lock = threading.Lock()


def clear_sites_cache(profile: Optional[str] = None, *, remove_disk: bool = False) -> None:
    """Limpia la caché de propiedades accesibles en memoria (y opcionalmente en disco)."""
    with _sites_lock:
        if profile is None:
            _sites_cache.clear()
        else:
            name = resolve_profile_name(profile)
            _sites_cache.pop(name, None)
            if remove_disk:
                get_profile_paths(name).sites_cache_file.unlink(missing_ok=True)


def _norm_key(value: Any) -> str:
    return str(value).strip().lower().replace("-", "").replace("_", "").replace(" ", "")


def _format_http_error(exc: Any, context: Optional[str] = None) -> str:
    status = getattr(getattr(exc, "resp", None), "status", None)
    detail_msg = ""
    try:
        payload = json.loads(exc.content.decode("utf-8"))
        detail_msg = payload.get("error", {}).get("message", "")
    except Exception:
        detail_msg = ""

    prefix = f"Error de Search Console ({status})"
    if context:
        prefix += f" [{context}]"
    msg = f"{prefix}: {detail_msg or exc}"

    hint = ""
    if status == 403:
        hint = (
            "Sin permisos para esta propiedad. "
            "Verifica que la cuenta autenticada (o la Service Account) tenga acceso en Search Console "
            "y usa 'gsc listar-propiedades --force-refresh' para ver las propiedades disponibles."
        )
    elif status == 400:
        hint = (
            "Revisa fechas, dimensiones, filtros, aggregation_type, scope y tipo de búsqueda "
            "(algunas combinaciones no están permitidas, por ejemplo query con scope "
            "generative_ai, query con googleNews/web_multimodal, o hour sin dataState hourly_all)."
        )
    elif status == 404:
        hint = (
            "El recurso no existe en esa propiedad (por ejemplo, la propiedad no está "
            "registrada en Search Console o el sitemap no está enviado)."
        )
    elif status == 409:
        hint = "El recurso ya existe en Search Console."
    elif status == 429:
        hint = "Se superó la cuota de la API incluso tras reintentos; espera unos minutos."
    elif status == 401:
        hint = (
            "Token inválido o caducado. Pide al usuario que ejecute 'gsc auth login' "
            "en su terminal."
        )
    if hint:
        msg = f"{msg.rstrip('.')}. {hint}"
    return msg


def _retry_delay_seconds(exc: Any, attempt: int) -> float:
    resp = getattr(exc, "resp", None)
    if resp is not None:
        retry_after = None
        if hasattr(resp, "get"):
            retry_after = resp.get("retry-after") or resp.get("Retry-After")
        if retry_after is not None:
            try:
                val = float(str(retry_after).strip())
                if 0 < val <= 60:
                    return val
            except ValueError:
                pass
    base = min(8.0, 0.75 * (2**attempt))
    return base + random.uniform(0.0, 0.35)


def _execute(request, context: Optional[str] = None):
    """Ejecuta una petición de la API con reintentos automáticos ante errores 429/5xx."""
    from googleapiclient.errors import HttpError

    try:
        max_retries = max(0, int(os.environ.get("GSC_MAX_RETRIES", "3")))
    except ValueError:
        max_retries = 3

    for attempt in range(max_retries + 1):
        try:
            return request.execute()
        except HttpError as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status in _RETRYABLE_STATUS_CODES and attempt < max_retries:
                time.sleep(_retry_delay_seconds(exc, attempt))
                continue
            raise ToolError(_format_http_error(exc, context)) from exc
        except (TimeoutError, socket.timeout) as exc:
            if attempt < max_retries:
                time.sleep(_retry_delay_seconds(exc, attempt))
                continue
            raise ToolError(
                "Timeout de red al conectar con Google tras varios reintentos. "
                "Revisa tu conexión/proxy e intenta de nuevo."
            ) from exc


# --------------------------------------------------------------------------- #
# Validación y normalización
# --------------------------------------------------------------------------- #
def _parse_date(value: str, name: str) -> date:
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{name} debe tener formato YYYY-MM-DD (recibido: {value!r}).") from exc


def _validate_date_range(start_date: str, end_date: str) -> Tuple[str, str]:
    start = _parse_date(start_date, "start_date")
    end = _parse_date(end_date, "end_date")
    if end < start:
        raise ToolError(
            f"end_date ({end.isoformat()}) no puede ser anterior a start_date ({start.isoformat()})."
        )
    return start.isoformat(), end.isoformat()


def _validate_days(days: Optional[int], default: int = 28) -> int:
    if days is None:
        return default
    try:
        val = int(days)
    except (TypeError, ValueError) as exc:
        raise ToolError("days debe ser un entero positivo.") from exc
    if val < 1 or val > 500:
        raise ToolError("days debe estar entre 1 y 500.")
    return val


def _default_date_range(days: int = 28, *, anchor_end: Optional[date] = None) -> Tuple[str, str]:
    """Últimos N días completos (excluye hoy, que aún no tiene datos consolidados)."""
    end = anchor_end if anchor_end is not None else (date.today() - timedelta(days=1))
    start = end - timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def _resolve_date_range(start_date: str, end_date: str, days: Optional[int] = None) -> Tuple[str, str]:
    n_days = _validate_days(days, default=28)
    start = (start_date or "").strip()
    end = (end_date or "").strip()
    if not start and not end:
        return _default_date_range(n_days)
    if not start:
        end_parsed = _parse_date(end, "end_date")
        start = (end_parsed - timedelta(days=n_days - 1)).isoformat()
    elif not end:
        start_parsed = _parse_date(start, "start_date")
        end = (start_parsed + timedelta(days=n_days - 1)).isoformat()
        yesterday = date.today() - timedelta(days=1)
        if date.fromisoformat(end) > yesterday:
            end = yesterday.isoformat()
    return _validate_date_range(start, end)


def _subtract_one_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        # 29 de febrero -> 28 de febrero del año anterior
        return d.replace(year=d.year - 1, day=28)


def _resolve_compare_ranges(
    period_a_start: str,
    period_a_end: str,
    period_b_start: str,
    period_b_end: str,
    days: Optional[int] = None,
    yoy: bool = False,
) -> Tuple[str, str, str, str]:
    has_explicit = any(
        (x or "").strip() for x in (period_a_start, period_a_end, period_b_start, period_b_end)
    )
    if has_explicit:
        if not (period_a_start and period_a_end and period_b_start and period_b_end):
            raise ToolError(
                "Debes indicar --a-start, --a-end, --b-start y --b-end (YYYY-MM-DD), "
                "o bien omitirlas y usar --days N [--yoy]."
            )
        a_start, a_end = _validate_date_range(period_a_start, period_a_end)
        b_start, b_end = _validate_date_range(period_b_start, period_b_end)
        return a_start, a_end, b_start, b_end

    if days is None and not yoy:
        raise ToolError(
            "Debes indicar --a-start/--a-end/--b-start/--b-end o usar --days N (ej. --days 28 [--yoy])."
        )

    n_days = _validate_days(days, default=28)
    b_end_date = date.today() - timedelta(days=1)
    b_start_date = b_end_date - timedelta(days=n_days - 1)

    if yoy:
        a_start_date = _subtract_one_year(b_start_date)
        a_end_date = _subtract_one_year(b_end_date)
    else:
        a_end_date = b_start_date - timedelta(days=1)
        a_start_date = a_end_date - timedelta(days=n_days - 1)

    return (
        a_start_date.isoformat(),
        a_end_date.isoformat(),
        b_start_date.isoformat(),
        b_end_date.isoformat(),
    )


def _canonical_dimension(value: Any) -> str:
    return _DIMENSION_MAP.get(_norm_key(value), "")


def _canonical_filter_dimension(value: Any) -> str:
    return _FILTER_DIMENSION_MAP.get(_norm_key(value), "")


def _validate_dimensions(dimensions: Optional[List[str]], default: List[str]) -> List[str]:
    raw = default if dimensions is None else dimensions
    if not isinstance(raw, (list, tuple)):
        raise ToolError("dimensions debe ser una lista de dimensiones.")
    dims: List[str] = []
    invalid: List[str] = []
    for item in raw:
        text = str(item).strip()
        if not text:
            continue
        canonical = _canonical_dimension(text)
        if not canonical:
            invalid.append(text)
        elif canonical not in dims:
            dims.append(canonical)
    if invalid:
        raise ToolError(
            f"Dimensiones no válidas: {invalid}. Permitidas: {ALLOWED_DIMENSIONS}."
        )
    return dims


def _validate_search_type(search_type: str) -> str:
    value = (search_type or "web").strip()
    canonical = _SEARCH_TYPE_MAP.get(_norm_key(value))
    if not canonical:
        raise ToolError(
            f"search_type no válido: {value!r}. Permitidos: {ALLOWED_SEARCH_TYPES}."
        )
    return canonical


def _validate_data_state(data_state: str) -> str:
    value = (data_state or "all").strip()
    canonical = _DATA_STATE_MAP.get(_norm_key(value))
    if not canonical:
        raise ToolError(
            f"data_state no válido: {value!r}. Permitidos: {ALLOWED_DATA_STATES}."
        )
    return canonical


def _validate_aggregation_type(aggregation_type: Optional[str]) -> Optional[str]:
    if aggregation_type is None or not str(aggregation_type).strip():
        return None
    value = str(aggregation_type).strip()
    canonical = _AGGREGATION_MAP.get(_norm_key(value))
    if not canonical:
        raise ToolError(
            f"aggregation_type no válido: {value!r}. Permitidos: "
            "auto, by_property, by_page, by_news_showcase_panel."
        )
    return canonical


def _validate_scope(scope: Optional[str]) -> Optional[str]:
    if scope is None or not str(scope).strip():
        return None
    value = str(scope).strip()
    canonical = _SCOPE_MAP.get(_norm_key(value))
    if not canonical:
        raise ToolError(f"scope no válido: {value!r}. Permitidos: overall, generative_ai.")
    return canonical


def _validate_filter(filt: Dict[str, Any]) -> Dict[str, str]:
    if not isinstance(filt, dict):
        raise ToolError("Cada filtro debe ser un objeto {dimension, operator, expression}.")
    dimension = _canonical_filter_dimension(filt.get("dimension"))
    if not dimension:
        raise ToolError(
            f"Dimensión de filtro no válida: {filt.get('dimension')!r}. "
            f"Permitidas: {ALLOWED_FILTER_DIMENSIONS}."
        )
    operator = _FILTER_OPERATOR_MAP.get(_norm_key(filt.get("operator")))
    if not operator:
        raise ToolError(
            f"Operador de filtro no válido: {filt.get('operator')!r}. "
            f"Permitidos: {ALLOWED_FILTER_OPERATORS}."
        )
    expression = filt.get("expression")
    if expression is None or str(expression) == "":
        raise ToolError("El filtro requiere 'expression' no vacía.")
    return {"dimension": dimension, "operator": operator, "expression": str(expression)}


def _validate_filter_list(item: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(item, dict):
        raise ToolError("Cada elemento de filterLists debe ser {dimension, expressions}.")
    dimension = _canonical_filter_dimension(item.get("dimension"))
    if dimension not in ("country", "device"):
        raise ToolError(
            "filterLists solo admite dimensiones 'country' o 'device' "
            "(según la API de Search Console)."
        )
    expressions = item.get("expressions")
    if isinstance(expressions, str):
        expressions = [expressions]
    if not isinstance(expressions, list) or not expressions:
        raise ToolError("filterLists requiere 'expressions' como lista no vacía.")
    if len(expressions) > 1000:
        raise ToolError("filterLists admite como máximo 1000 expressions por lista.")
    clean = [str(x) for x in expressions if str(x) != ""]
    if not clean:
        raise ToolError("filterLists requiere al menos una expression no vacía.")
    return {"dimension": dimension, "expressions": clean}


def _build_filter_groups(
    filters: Optional[List[Dict[str, str]]],
    filter_groups: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    groups: List[Dict[str, Any]] = []

    if filter_groups:
        if not isinstance(filter_groups, list):
            raise ToolError("filter_groups debe ser una lista de grupos.")
        for group in filter_groups:
            if not isinstance(group, dict):
                raise ToolError("Cada grupo de filtros debe ser un objeto.")
            raw_filters = group.get("filters") or []
            raw_lists = group.get("filterLists") or group.get("filter_lists") or []
            if not isinstance(raw_filters, list) or not isinstance(raw_lists, list):
                raise ToolError("'filters' y 'filterLists' deben ser listas.")

            parsed_filters = [_validate_filter(f) for f in raw_filters]
            parsed_lists = [_validate_filter_list(item) for item in raw_lists]
            if not parsed_filters and not parsed_lists:
                continue

            out: Dict[str, Any] = {}
            if parsed_filters:
                gtype_raw = str(
                    group.get("groupType") or group.get("group_type") or "and"
                ).strip().lower()
                if gtype_raw == "and":
                    out["groupType"] = "AND"
                elif gtype_raw == "or":
                    out["groupType"] = "or"
                else:
                    raise ToolError("groupType debe ser 'and' o 'or'.")
                out["filters"] = parsed_filters
            if parsed_lists:
                out["filterLists"] = parsed_lists
            groups.append(out)

    if filters:
        if not isinstance(filters, list):
            raise ToolError("filters debe ser una lista de objetos.")
        parsed = [_validate_filter(f) for f in filters]
        if parsed:
            groups.append({"groupType": "AND", "filters": parsed})

    return groups


def _validate_max_rows(max_rows: int) -> int:
    try:
        value = int(max_rows)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_rows debe ser un entero.") from exc
    if value < 1:
        raise ToolError("max_rows debe ser >= 1.")
    if value > MAX_ROWS_CAP:
        raise ToolError(f"max_rows no puede superar {MAX_ROWS_CAP}.")
    return value


def _validate_limit(limit: int, default: int = 100) -> int:
    try:
        value = int(limit) if limit is not None else default
    except (TypeError, ValueError) as exc:
        raise ToolError("limit debe ser un entero.") from exc
    if value < 1:
        raise ToolError("limit debe ser >= 1.")
    return value


def _validate_offset(offset: int) -> int:
    try:
        value = int(offset)
    except (TypeError, ValueError) as exc:
        raise ToolError("offset debe ser un entero >= 0.") from exc
    if value < 0:
        raise ToolError("offset debe ser >= 0.")
    return value


def _project_rows(
    rows: List[Dict[str, Any]],
    fields: Optional[List[str]],
    allowed_fields: List[str],
) -> List[Dict[str, Any]]:
    if not fields:
        return rows
    cleaned = [f.strip() for f in fields if str(f).strip()]
    if not cleaned:
        return rows
    invalid = [f for f in cleaned if f not in allowed_fields]
    if invalid:
        raise ToolError(
            f"Campos no válidos en --fields: {invalid}. Disponibles para esta consulta: {allowed_fields}."
        )
    return [{k: row[k] for k in cleaned if k in row} for row in rows]


# --------------------------------------------------------------------------- #
# Resolución de propiedades y caché en memoria + disco por perfil
# --------------------------------------------------------------------------- #
def _normalize_site_key(value: str) -> str:
    text = (value or "").strip().lower()
    text = re.sub(r"^sc-domain:", "", text)
    text = re.sub(r"^https?://", "", text)
    text = re.sub(r"^www\.", "", text)
    return text.rstrip("/")


def _is_canonical_site_url(value: str) -> bool:
    return bool(_CANONICAL_DOMAIN_RE.match(value) or _CANONICAL_URL_RE.match(value))


def _load_sites_disk_cache(profile_name: str, now: float) -> Optional[List[Dict[str, str]]]:
    if os.environ.get("GSC_SERVICE_ACCOUNT") or os.environ.get("GSC_TOKEN_FILE"):
        # Con overrides de entorno no reutilizamos caché en disco del perfil para evitar mezclas.
        return None
    cache_file = get_profile_paths(profile_name).sites_cache_file
    if not cache_file.is_file():
        return None
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        ts = float(payload.get("timestamp", 0.0))
        items = payload.get("items")
        if now - ts < SITES_CACHE_TTL_SECONDS and isinstance(items, list):
            return items
    except Exception:
        return None
    return None


def _save_sites_disk_cache(profile_name: str, sites: List[Dict[str, str]], now: float) -> None:
    if os.environ.get("GSC_SERVICE_ACCOUNT") or os.environ.get("GSC_TOKEN_FILE"):
        return
    try:
        cache_file = get_profile_paths(profile_name).sites_cache_file
        atomic_write_text(
            cache_file,
            json.dumps({"timestamp": now, "items": sites}, ensure_ascii=False) + "\n",
            private=True,
        )
    except Exception:
        pass


def _fetch_sites_from_api(profile: Optional[str] = None) -> List[Dict[str, str]]:
    service = get_service(profile=profile)
    response = _execute(service.sites().list(), "sites.list")
    entries = response.get("siteEntry", [])
    sites = [
        {
            "site_url": entry.get("siteUrl", ""),
            "permission_level": entry.get("permissionLevel", ""),
        }
        for entry in entries
        if entry.get("siteUrl")
    ]
    sites.sort(key=lambda x: x["site_url"])
    return sites


def _get_accessible_sites(
    *,
    force: bool = False,
    profile: Optional[str] = None,
) -> List[Dict[str, str]]:
    profile_name = resolve_profile_name(profile)
    now = time.time()

    if not force:
        with _sites_lock:
            entry = _sites_cache.get(profile_name)
            if entry and entry["items"] and now - entry["timestamp"] < SITES_CACHE_TTL_SECONDS:
                return entry["items"]

        disk_items = _load_sites_disk_cache(profile_name, now)
        if disk_items is not None:
            with _sites_lock:
                _sites_cache[profile_name] = {"items": disk_items, "timestamp": now}
            return disk_items

    sites = _fetch_sites_from_api(profile=profile_name)
    with _sites_lock:
        _sites_cache[profile_name] = {"items": sites, "timestamp": now}
    _save_sites_disk_cache(profile_name, sites, now)
    return sites


def _resolve_site_url(site_url: Optional[str], profile: Optional[str] = None) -> str:
    raw = (site_url or get_default_site(profile) or "").strip()
    if not raw:
        hint = ""
        try:
            sites = _get_accessible_sites(profile=profile)
            if sites:
                names = ", ".join(s["site_url"] for s in sites[:15])
                hint = f" Propiedades accesibles: {names}."
        except Exception:
            pass
        raise ToolError(
            "Debes indicar --site (ej. 'https://www.ejemplo.com/' o 'sc-domain:ejemplo.com'), "
            "configurar GSC_DEFAULT_SITE o guardar uno con 'gsc auth set-site <url>'." + hint
        )

    # Optimización: si ya es una propiedad canónica, evitamos una llamada extra a sites.list.
    if _is_canonical_site_url(raw):
        return raw

    try:
        sites = _get_accessible_sites(profile=profile)
    except Exception:
        return raw

    urls = [s["site_url"] for s in sites]
    if raw in urls:
        return raw

    key = _normalize_site_key(raw)
    matches = [u for u in urls if _normalize_site_key(u) == key]
    if len(matches) == 1:
        return matches[0]

    host = raw
    if "://" in raw:
        host = urlparse(raw).netloc or raw
    host = host.strip("/").lower()
    host = re.sub(r"^www\.", "", host)
    host = re.sub(r"^sc-domain:", "", host)

    candidates = [
        f"sc-domain:{host}",
        f"https://{host}/",
        f"https://www.{host}/",
        f"http://{host}/",
        f"http://www.{host}/",
    ]
    lower_map = {u.lower(): u for u in urls}
    for candidate in candidates:
        if candidate in urls:
            return candidate
        if candidate.lower() in lower_map:
            return lower_map[candidate.lower()]

    return raw


# --------------------------------------------------------------------------- #
# Search Analytics
# --------------------------------------------------------------------------- #
def _query_search_analytics(
    site_url: str,
    start_date: str,
    end_date: str,
    dimensions: List[str],
    search_type: str,
    filter_groups: List[Dict[str, Any]],
    max_rows: int,
    data_state: str,
    offset: int = 0,
    aggregation_type: Optional[str] = None,
    scope: Optional[str] = None,
    profile: Optional[str] = None,
    fresh_service: bool = False,
) -> Tuple[List[Dict[str, Any]], bool]:
    service = get_service(profile=profile, fresh=fresh_service)
    base_body: Dict[str, Any] = {
        "startDate": start_date,
        "endDate": end_date,
        "dimensions": dimensions,
        "type": search_type,
        "dataState": data_state.upper(),
    }
    if aggregation_type:
        base_body["aggregationType"] = aggregation_type
    if scope:
        base_body["scope"] = scope
    if filter_groups:
        base_body["dimensionFilterGroups"] = filter_groups

    all_rows: List[Dict[str, Any]] = []
    start_row = offset
    truncated = False

    while True:
        remaining = max_rows - len(all_rows)
        if remaining <= 0:
            truncated = True
            break
        batch_limit = min(API_MAX_ROW_LIMIT, remaining)
        body = dict(base_body, rowLimit=batch_limit, startRow=start_row)
        request = service.searchanalytics().query(siteUrl=site_url, body=body)
        response = _execute(request, f"searchanalytics {site_url}")
        batch = response.get("rows", [])
        if not batch:
            break
        all_rows.extend(batch)
        start_row += len(batch)
        if len(batch) < batch_limit:
            break
        if len(all_rows) >= max_rows:
            truncated = True
            break

    return all_rows, truncated


def _compute_totals(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    clicks = sum(float(r.get("clicks", 0.0)) for r in rows)
    impressions = sum(float(r.get("impressions", 0.0)) for r in rows)
    ctr = (clicks / impressions) if impressions else 0.0
    if impressions:
        position = (
            sum(
                float(r.get("position", 0.0)) * float(r.get("impressions", 0.0))
                for r in rows
            )
            / impressions
        )
    else:
        position = 0.0
    return {
        "clicks": clicks,
        "impressions": impressions,
        "ctr": round(ctr, 6),
        "position": round(position, 2),
    }


def _sort_rows(
    rows: List[Dict[str, Any]], sort_by: str, ascending: bool
) -> List[Dict[str, Any]]:
    allowed = {"clicks", "impressions", "ctr", "position"}
    if sort_by not in allowed:
        raise ToolError(f"sort_by no válido: {sort_by!r}. Permitidos: {sorted(allowed)}.")
    return sorted(
        rows,
        key=lambda r: float(r.get(sort_by, 0.0) or 0.0),
        reverse=not ascending,
    )


def _summarize_inspection(result: Dict[str, Any]) -> Dict[str, Any]:
    """Extrae los campos SEO accionables de inspectionResult (ahorra ~70% tokens)."""
    idx = result.get("indexStatusResult") or {}
    rich = result.get("richResultsResult") or {}
    mobile = result.get("mobileUsabilityResult") or {}
    rich_items = [
        item.get("richResultType")
        for item in (rich.get("detectedItems") or [])
        if isinstance(item, dict) and item.get("richResultType")
    ]
    summary: Dict[str, Any] = {
        "verdict": idx.get("verdict"),
        "coverage_state": idx.get("coverageState"),
        "indexing_state": idx.get("indexingState"),
        "page_fetch_state": idx.get("pageFetchState"),
        "robots_txt_state": idx.get("robotsTxtState"),
        "crawled_as": idx.get("crawledAs"),
        "last_crawl_time": idx.get("lastCrawlTime"),
        "google_canonical": idx.get("googleCanonical"),
        "user_canonical": idx.get("userCanonical"),
        "sitemap": idx.get("sitemap") or [],
        "referring_urls": idx.get("referringUrls") or [],
        "rich_results_verdict": rich.get("verdict"),
        "rich_results_types": rich_items,
    }
    if mobile:
        summary["mobile_verdict"] = mobile.get("verdict")
    if result.get("inspectionResultLink"):
        summary["inspection_link"] = result.get("inspectionResultLink")
    return summary


# --------------------------------------------------------------------------- #
# Funciones públicas de solo lectura
# --------------------------------------------------------------------------- #
def listar_propiedades(
    force_refresh: bool = False,
    *,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Lista las propiedades de Search Console accesibles para la cuenta autenticada (sites.list)."""
    sites = _get_accessible_sites(force=force_refresh, profile=profile)
    return {"total": len(sites), "sites": sites}


def obtener_propiedad(
    site_url: str = "",
    *,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Obtiene una propiedad concreta y su nivel de permiso (sites.get)."""
    site = _resolve_site_url(site_url, profile=profile)
    service = get_service(profile=profile)
    request = service.sites().get(siteUrl=site)
    result = _execute(request, f"sites.get {site}")
    return {
        "site_url": result.get("siteUrl", site),
        "permission_level": result.get("permissionLevel", ""),
    }


def consultar_rendimiento(
    site_url: str = "",
    start_date: str = "",
    end_date: str = "",
    dimensions: Optional[List[str]] = None,
    search_type: str = "web",
    filters: Optional[List[Dict[str, str]]] = None,
    filter_groups: Optional[List[Dict[str, Any]]] = None,
    limit: int = 100,
    sort_by: str = "impressions",
    ascending: bool = False,
    max_rows: int = 25000,
    offset: int = 0,
    data_state: str = "all",
    aggregation_type: Optional[str] = None,
    scope: Optional[str] = None,
    *,
    days: Optional[int] = None,
    fields: Optional[List[str]] = None,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Consulta Search Analytics (searchanalytics.query) para una propiedad."""
    start, end = _resolve_date_range(start_date, end_date, days=days)
    dims = _validate_dimensions(dimensions, ["query"])
    stype = _validate_search_type(search_type)
    state = _validate_data_state(data_state)
    if "hour" in dims and state != "hourly_all":
        state = "hourly_all"
    agg = _validate_aggregation_type(aggregation_type)
    perf_scope = _validate_scope(scope)
    groups = _build_filter_groups(filters, filter_groups)
    max_rows_val = _validate_max_rows(max_rows)
    offset_val = _validate_offset(offset)
    limit_val = min(_validate_limit(limit), max_rows_val)

    allowed_fields = dims + ["clicks", "impressions", "ctr", "position"]
    if fields:
        _project_rows([], fields, allowed_fields)

    site = _resolve_site_url(site_url, profile=profile)
    raw_rows, truncated = _query_search_analytics(
        site_url=site,
        start_date=start,
        end_date=end,
        dimensions=dims,
        search_type=stype,
        filter_groups=groups,
        max_rows=max_rows_val,
        data_state=state,
        offset=offset_val,
        aggregation_type=agg,
        scope=perf_scope,
        profile=profile,
    )
    normalized = normalize_rows(raw_rows, dims)
    totals = _compute_totals(normalized)
    ordered = _sort_rows(normalized, sort_by, ascending)
    page_rows = _project_rows(ordered[:limit_val], fields, allowed_fields)

    return {
        "site_url": site,
        "start_date": start,
        "end_date": end,
        "search_type": stype,
        "dimensions": dims,
        "data_state": state,
        "aggregation_type": agg.lower() if agg else "auto",
        "scope": perf_scope.lower() if perf_scope else "overall",
        "filters_applied": groups,
        "offset": offset_val,
        "totals": totals,
        "total_rows_fetched": len(normalized),
        "returned_rows": len(page_rows),
        "truncated": truncated,
        "rows": page_rows,
    }


def comparar_periodos(
    site_url: str = "",
    period_a_start: str = "",
    period_a_end: str = "",
    period_b_start: str = "",
    period_b_end: str = "",
    dimensions: Optional[List[str]] = None,
    search_type: str = "web",
    filters: Optional[List[Dict[str, str]]] = None,
    filter_groups: Optional[List[Dict[str, Any]]] = None,
    limit: int = 50,
    sort_by: str = "clicks_delta",
    ascending: bool = False,
    max_rows: int = 25000,
    data_state: str = "all",
    aggregation_type: Optional[str] = None,
    scope: Optional[str] = None,
    *,
    days: Optional[int] = None,
    yoy: bool = False,
    fields: Optional[List[str]] = None,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Compara el rendimiento de dos periodos (A = base/anterior, B = nuevo/actual) en paralelo."""
    a_start, a_end, b_start, b_end = _resolve_compare_ranges(
        period_a_start, period_a_end, period_b_start, period_b_end, days=days, yoy=yoy
    )
    dims = _validate_dimensions(dimensions, ["query"])
    stype = _validate_search_type(search_type)
    state = _validate_data_state(data_state)
    if "hour" in dims and state != "hourly_all":
        state = "hourly_all"
    agg = _validate_aggregation_type(aggregation_type)
    perf_scope = _validate_scope(scope)
    groups = _build_filter_groups(filters, filter_groups)
    max_rows_val = _validate_max_rows(max_rows)
    limit_val = _validate_limit(limit, default=50)

    allowed_sort = {
        "clicks_delta",
        "impressions_delta",
        "ctr_delta",
        "position_delta",
        "clicks_b",
        "impressions_b",
        "clicks_a",
        "impressions_a",
    }
    if sort_by not in allowed_sort:
        raise ToolError(f"sort_by no válido: {sort_by!r}. Permitidos: {sorted(allowed_sort)}.")

    allowed_fields = dims + [
        "clicks_a",
        "clicks_b",
        "clicks_delta",
        "clicks_delta_pct",
        "impressions_a",
        "impressions_b",
        "impressions_delta",
        "impressions_delta_pct",
        "ctr_a",
        "ctr_b",
        "ctr_delta",
        "position_a",
        "position_b",
        "position_delta",
    ]
    if fields:
        _project_rows([], fields, allowed_fields)

    site = _resolve_site_url(site_url, profile=profile)

    def fetch(start: str, end: str):
        raw, trunc = _query_search_analytics(
            site_url=site,
            start_date=start,
            end_date=end,
            dimensions=dims,
            search_type=stype,
            filter_groups=groups,
            max_rows=max_rows_val,
            data_state=state,
            aggregation_type=agg,
            scope=perf_scope,
            profile=profile,
            fresh_service=True,
        )
        return normalize_rows(raw, dims), trunc

    # Ejecutamos periodo A y periodo B en paralelo con clientes HTTP independientes.
    with ThreadPoolExecutor(max_workers=2) as executor:
        fut_a = executor.submit(fetch, a_start, a_end)
        fut_b = executor.submit(fetch, b_start, b_end)
        rows_a, trunc_a = fut_a.result()
        rows_b, trunc_b = fut_b.result()

    def index_rows(rows: List[Dict[str, Any]]) -> Dict[tuple, Dict[str, Any]]:
        indexed: Dict[tuple, Dict[str, Any]] = {}
        for row in rows:
            key = tuple(row.get(d, "") for d in dims)
            indexed[key] = row
        return indexed

    map_a = index_rows(rows_a)
    map_b = index_rows(rows_b)

    def metric(row: Optional[Dict[str, Any]], name: str) -> Optional[float]:
        if row is None:
            return None
        return float(row.get(name, 0.0))

    comparison: List[Dict[str, Any]] = []
    for key in set(map_a) | set(map_b):
        ra = map_a.get(key)
        rb = map_b.get(key)

        clicks_a = metric(ra, "clicks") or 0.0
        clicks_b = metric(rb, "clicks") or 0.0
        impr_a = metric(ra, "impressions") or 0.0
        impr_b = metric(rb, "impressions") or 0.0
        ctr_a = metric(ra, "ctr") if ra is not None else None
        ctr_b = metric(rb, "ctr") if rb is not None else None
        pos_a = metric(ra, "position") if ra is not None else None
        pos_b = metric(rb, "position") if rb is not None else None

        item: Dict[str, Any] = {dim: value for dim, value in zip(dims, key)}
        item.update(
            {
                "clicks_a": clicks_a,
                "clicks_b": clicks_b,
                "clicks_delta": round(clicks_b - clicks_a, 4),
                "impressions_a": impr_a,
                "impressions_b": impr_b,
                "impressions_delta": round(impr_b - impr_a, 4),
                "ctr_a": ctr_a,
                "ctr_b": ctr_b,
                "ctr_delta": round((ctr_b or 0.0) - (ctr_a or 0.0), 6)
                if (ctr_a is not None or ctr_b is not None)
                else None,
                "position_a": round(pos_a, 2) if pos_a is not None else None,
                "position_b": round(pos_b, 2) if pos_b is not None else None,
                "position_delta": round(pos_b - pos_a, 2)
                if (pos_a is not None and pos_b is not None)
                else None,
                "clicks_delta_pct": round((clicks_b - clicks_a) / clicks_a * 100, 2)
                if clicks_a
                else None,
                "impressions_delta_pct": round((impr_b - impr_a) / impr_a * 100, 2)
                if impr_a
                else None,
            }
        )
        comparison.append(item)

    def sort_key(item: Dict[str, Any]):
        value = item.get(sort_by)
        if value is None:
            return float("inf") if ascending else float("-inf")
        return value

    comparison.sort(key=sort_key, reverse=not ascending)

    totals_a = _compute_totals(rows_a)
    totals_b = _compute_totals(rows_b)
    final_rows = _project_rows(comparison[:limit_val], fields, allowed_fields)

    return {
        "site_url": site,
        "search_type": stype,
        "dimensions": dims,
        "data_state": state,
        "aggregation_type": agg.lower() if agg else "auto",
        "scope": perf_scope.lower() if perf_scope else "overall",
        "filters_applied": groups,
        "period_a": {"start_date": a_start, "end_date": a_end, "totals": totals_a},
        "period_b": {"start_date": b_start, "end_date": b_end, "totals": totals_b},
        "totals_delta": {
            "clicks_delta": round(totals_b["clicks"] - totals_a["clicks"], 4),
            "impressions_delta": round(
                totals_b["impressions"] - totals_a["impressions"], 4
            ),
            "ctr_delta": round(totals_b["ctr"] - totals_a["ctr"], 6),
            "position_delta": round(totals_b["position"] - totals_a["position"], 2),
        },
        "total_keys": len(comparison),
        "returned_rows": len(final_rows),
        "truncated": bool(trunc_a or trunc_b),
        "rows": final_rows,
    }


def inspeccionar_url(
    site_url: str = "",
    inspection_url: str = "",
    language_code: str = "es",
    *,
    summary: bool = False,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspecciona una URL con la URL Inspection API (urlInspection.index.inspect)."""
    if not inspection_url or not str(inspection_url).strip():
        raise ToolError("Debes indicar --url (o --urls-file para inspeccionar un lote).")
    url = str(inspection_url).strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ToolError("inspection_url debe comenzar por http:// o https://.")

    site = _resolve_site_url(site_url, profile=profile)
    service = get_service(profile=profile)
    body = {
        "inspectionUrl": url,
        "siteUrl": site,
        "languageCode": (language_code or "es").strip(),
    }
    request = service.urlInspection().index().inspect(body=body)
    response = _execute(request, f"urlInspection {url}")
    result = response.get("inspectionResult")
    if result is None:
        raise ToolError(
            "La API no devolvió inspectionResult para esa URL. Verifica que la URL "
            "pertenezca a la propiedad y que la cuenta tenga acceso."
        )
    if summary:
        return {
            "site_url": site,
            "inspection_url": url,
            "summary": _summarize_inspection(result),
        }
    return {"site_url": site, "inspection_url": url, "inspection_result": result}


def inspeccionar_lote(
    site_url: str = "",
    urls: Optional[List[str]] = None,
    language_code: str = "es",
    *,
    summary: bool = True,
    delay: float = 0.0,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspecciona un lote de URLs en una sola ejecución del CLI."""
    cleaned: List[str] = []
    seen: set[str] = set()
    for raw in urls or []:
        u = str(raw).strip()
        if not u or u.startswith("#") or u in seen:
            continue
        if not re.match(r"^https?://", u, re.IGNORECASE):
            raise ToolError(f"URL inválida en lote (debe empezar por http:// o https://): {u!r}")
        seen.add(u)
        cleaned.append(u)

    if not cleaned:
        raise ToolError("No se encontraron URLs válidas para inspeccionar.")
    if delay < 0:
        raise ToolError("delay debe ser >= 0.")

    site = _resolve_site_url(site_url, profile=profile)
    service = get_service(profile=profile)
    lang = (language_code or "es").strip()

    results: List[Dict[str, Any]] = []
    ok_count = 0
    error_count = 0

    for idx, url in enumerate(cleaned):
        if idx > 0 and delay > 0:
            time.sleep(delay)
        body = {"inspectionUrl": url, "siteUrl": site, "languageCode": lang}
        try:
            response = _execute(
                service.urlInspection().index().inspect(body=body),
                f"urlInspection {url}",
            )
            insp = response.get("inspectionResult")
            if insp is None:
                raise ToolError("La API no devolvió inspectionResult.")
            entry: Dict[str, Any] = {"inspection_url": url, "ok": True}
            if summary:
                entry["summary"] = _summarize_inspection(insp)
            else:
                entry["inspection_result"] = insp
            results.append(entry)
            ok_count += 1
        except ToolError as exc:
            results.append({"inspection_url": url, "ok": False, "error": str(exc)})
            error_count += 1

    return {
        "site_url": site,
        "total": len(cleaned),
        "succeeded": ok_count,
        "failed": error_count,
        "results": results,
    }


def listar_sitemaps(
    site_url: str = "",
    sitemap_index: Optional[str] = None,
    *,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Lista los sitemaps enviados/registrados en Search Console (sitemaps.list)."""
    site = _resolve_site_url(site_url, profile=profile)
    service = get_service(profile=profile)
    index_url = (sitemap_index or "").strip()
    kwargs: Dict[str, Any] = {"siteUrl": site}
    if index_url:
        kwargs["sitemapIndex"] = index_url
    response = _execute(service.sitemaps().list(**kwargs), f"sitemaps.list {site}")
    sitemaps = response.get("sitemap", [])
    result: Dict[str, Any] = {"site_url": site, "total": len(sitemaps), "sitemaps": sitemaps}
    if index_url:
        result["sitemap_index"] = index_url
    return result


def obtener_sitemap(
    site_url: str = "",
    feedpath: str = "",
    *,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Obtiene el detalle de un sitemap concreto registrado en Search Console (sitemaps.get)."""
    if not feedpath or not str(feedpath).strip():
        raise ToolError("Debes indicar feedpath (URL del sitemap).")
    site = _resolve_site_url(site_url, profile=profile)
    service = get_service(profile=profile)
    request = service.sitemaps().get(siteUrl=site, feedpath=str(feedpath).strip())
    result = _execute(request, f"sitemaps.get {site}")
    return {"site_url": site, "feedpath": str(feedpath).strip(), "sitemap": result}


def probar_amigabilidad_movil(
    url: str = "",
    request_screenshot: bool = False,
    *,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Ejecuta Mobile-Friendly Test para una URL (legacy/deprecado por Google)."""
    target = (url or "").strip()
    if not target or not re.match(r"^https?://", target, re.IGNORECASE):
        raise ToolError("Debes indicar url con http:// o https://.")
    service = get_service(profile=profile)
    body = {"url": target, "requestScreenshot": bool(request_screenshot)}
    try:
        response = _execute(
            service.urlTestingTools().mobileFriendlyTest().run(body=body),
            f"mobileFriendlyTest {target}",
        )
    except ToolError as exc:
        raise ToolError(
            f"{exc} Nota: mobileFriendlyTest es un endpoint legacy retirado por Google."
        ) from exc
    return {"url": target, "result": response}


def exportar_datos(
    site_url: str = "",
    start_date: str = "",
    end_date: str = "",
    output_path: str = "gsc_export.csv",
    dimensions: Optional[List[str]] = None,
    search_type: str = "web",
    filters: Optional[List[Dict[str, str]]] = None,
    filter_groups: Optional[List[Dict[str, Any]]] = None,
    format: str = "both",
    sort_by: str = "impressions",
    ascending: bool = False,
    max_rows: int = 25000,
    data_state: str = "all",
    aggregation_type: Optional[str] = None,
    scope: Optional[str] = None,
    *,
    days: Optional[int] = None,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Exporta resultados de Search Analytics a CSV y/o XLSX en disco."""
    fmt = (format or "both").strip().lower()
    if fmt not in ("both", "csv", "xlsx"):
        raise ToolError("format debe ser 'both', 'csv' o 'xlsx'.")
    if not output_path or not str(output_path).strip():
        raise ToolError("Debes indicar output_path.")

    start, end = _resolve_date_range(start_date, end_date, days=days)
    dims = _validate_dimensions(dimensions, ["query", "page"])
    stype = _validate_search_type(search_type)
    state = _validate_data_state(data_state)
    if "hour" in dims and state != "hourly_all":
        state = "hourly_all"
    agg = _validate_aggregation_type(aggregation_type)
    perf_scope = _validate_scope(scope)
    groups = _build_filter_groups(filters, filter_groups)
    max_rows_val = _validate_max_rows(max_rows)

    site = _resolve_site_url(site_url, profile=profile)
    raw_rows, truncated = _query_search_analytics(
        site_url=site,
        start_date=start,
        end_date=end,
        dimensions=dims,
        search_type=stype,
        filter_groups=groups,
        max_rows=max_rows_val,
        data_state=state,
        aggregation_type=agg,
        scope=perf_scope,
        profile=profile,
    )
    normalized = normalize_rows(raw_rows, dims)
    ordered = _sort_rows(normalized, sort_by, ascending)

    export_dir_env = (os.environ.get("GSC_EXPORT_DIR") or "").strip()
    base_dir = Path(export_dir_env).expanduser() if export_dir_env else Path.cwd()
    target = Path(str(output_path).strip()).expanduser()
    if not target.is_absolute():
        target = base_dir / target
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    base_target = target.with_suffix("")

    files: Dict[str, str] = {}
    if fmt in ("both", "csv"):
        csv_path = base_target.with_suffix(".csv")
        write_csv(csv_path, ordered, dims)
        files["csv"] = str(csv_path)
    if fmt in ("both", "xlsx"):
        xlsx_path = base_target.with_suffix(".xlsx")
        write_excel(xlsx_path, ordered, dims)
        files["xlsx"] = str(xlsx_path)

    return {
        "site_url": site,
        "start_date": start,
        "end_date": end,
        "dimensions": dims,
        "data_state": state,
        "aggregation_type": agg.lower() if agg else "auto",
        "scope": perf_scope.lower() if perf_scope else "overall",
        "rows_exported": len(ordered),
        "truncated": truncated,
        "files": files,
    }
