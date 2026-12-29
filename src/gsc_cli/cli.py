#!/usr/bin/env python3
"""Interfaz de línea de comandos de SOLO LECTURA para Google Search Console.

Diseñada para uso desde terminal y desde agentes de IA locales (Claude Code, Codex,
OpenCode, Gemini CLI, Cursor).

Salida: JSON compacto por stdout (UTF-8). Errores: mensaje por stderr y código de salida 1.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from gsc_cli import __version__
from gsc_cli.errors import ToolError

# Silenciar logs INFO por defecto para mantener stdout limpio (solo JSON).
logging.getLogger("gsc_cli").setLevel(logging.WARNING)

PROG = "gsc"

GLOBAL_EPILOG = """\
Comandos de autenticación y perfiles:
  auth login           Inicia sesión OAuth de solo lectura con tu client_secret.json.
  auth service-account Configura una cuenta de servicio (Service Account).
  auth status          Muestra el estado de sesión local y rutas (sin red).
  auth doctor          Diagnóstico completo de entorno, token y conectividad real.
  auth logout          Cierra sesión y elimina credenciales (--revoke opcional).
  auth profiles        Lista todos los perfiles locales configurados.
  auth use             Cambia el perfil por defecto.
  auth set-site        Guarda una propiedad por defecto para el perfil.

Comandos de consulta (solo lectura):
  listar-propiedades   Lista propiedades accesibles (sites.list) y su permission_level.
  obtener-propiedad    Detalle y permiso de una propiedad (sites.get).
  consultar            Consulta Search Analytics (searchanalytics.query). Comando principal.
  comparar             Compara dos periodos A vs B en paralelo (--days / --yoy o fechas).
  inspeccionar         Inspección de URL individual o por lote (--summary, --urls-file).
  listar-sitemaps      Sitemaps registrados (sitemaps.list); admite --sitemap-index.
  obtener-sitemap      Detalle de un sitemap (sitemaps.get).
  exportar             Guarda Search Analytics en CSV y/o XLSX.
  skill                Imprime instrucciones listas para Claude Code / Codex / AGENTS.md.
  amigabilidad-movil   [Legacy/deprecado] Mobile-Friendly Test retirado por Google.

Primeros pasos:
  1. gsc auth login --client-secrets /ruta/a/client_secret.json
  2. gsc auth doctor --pretty
  3. gsc consultar --site sc-domain:ejemplo.com --dims query --days 28 --limit 20

Notas para agentes de IA:
  - --profile NOMBRE permite gestionar varias cuentas de Google por separado.
  - Pasar el site_url canónico ('sc-domain:ejemplo.com' o 'https://ejemplo.com/') evita
    llamadas extra a sites.list.
  - --dims "" devuelve totales; --fields limita columnas; --summary recorta inspeccionar.
  - Salida JSON compacta por stdout; errores por stderr con código de salida 1.
"""


# --------------------------------------------------------------------------- #
# Helpers de argumentos
# --------------------------------------------------------------------------- #
def _parse_dims(value: str | None) -> list[str] | None:
    """'query,page' -> ['query','page']; ''/'none'/'total' -> []; None -> default."""
    if value is None:
        return None
    text = value.strip()
    if text.lower() in ("", "none", "ninguna", "total", "totales"):
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _parse_csv_list(value: str | None) -> list[str] | None:
    if value is None:
        return None
    items = [part.strip() for part in value.split(",") if part.strip()]
    return items or None


def _load_json_arg(value: str | None, name: str) -> Any:
    """Acepta un JSON inline o '@ruta/al/archivo.json'. Devuelve None si no se pasó."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.startswith("@"):
        path = Path(text[1:]).expanduser()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ToolError(f"{name}: no se pudo leer {path}: {exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ToolError(f"{name} no es JSON válido: {exc}") from exc


def _add_profile_arg(parser: argparse.ArgumentParser, *, is_root: bool = False) -> None:
    kwargs: dict[str, Any] = {
        "metavar": "NOMBRE",
        "help": "Perfil local a usar (sobrescribe GSC_PROFILE y el perfil por defecto).",
    }
    if is_root:
        kwargs["default"] = None
    else:
        kwargs["default"] = argparse.SUPPRESS
    parser.add_argument("--profile", **kwargs)


def _add_output_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Indenta el JSON de salida (más legible para humanos).",
    )
    parser.add_argument(
        "--json-out",
        dest="json_out",
        metavar="FILE",
        default=None,
        help="Guarda la respuesta JSON en FILE (UTF-8) y muestra un resumen en stdout.",
    )


def _add_site_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--site",
        "--site-url",
        dest="site_url",
        default="",
        metavar="URL",
        help="Propiedad de Search Console (sc-domain:ejemplo.com, URL o alias). "
        "Si se omite usa GSC_DEFAULT_SITE o la propiedad guardada del perfil.",
    )


def _add_analytics_args(
    parser: argparse.ArgumentParser,
    *,
    default_sort: str = "impressions",
    default_limit: int | None = 100,
    with_offset: bool = False,
    with_fields: bool = False,
) -> None:
    _add_site_arg(parser)
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        metavar="N",
        help="Atajo: últimos N días completos (1-500, defecto 28 si se omiten --start/--end).",
    )
    parser.add_argument(
        "--start",
        "--start-date",
        dest="start_date",
        default="",
        metavar="YYYY-MM-DD",
        help="Fecha inicio (por defecto: según --days o hace 28 días).",
    )
    parser.add_argument(
        "--end",
        "--end-date",
        dest="end_date",
        default="",
        metavar="YYYY-MM-DD",
        help="Fecha fin (por defecto: ayer).",
    )
    parser.add_argument(
        "--dims",
        "--dimensions",
        dest="dimensions",
        nargs="?",
        const="",
        default=None,
        metavar="DIM1,DIM2",
        help="Dimensiones separadas por comas: query, page, country, device, date, "
        "searchAppearance, hour, brandedClassification. '' para totales (una fila).",
    )
    parser.add_argument(
        "--type",
        "--search-type",
        dest="search_type",
        default="web",
        help="Tipo de búsqueda: web (defecto), image, video, news, discover, googleNews, "
        "web_multimodal.",
    )
    parser.add_argument(
        "--filters",
        default=None,
        metavar="JSON",
        help='Filtros AND simples en JSON: [{"dimension":"query","operator":"contains",'
        '"expression":"seo"}]. Operadores: equals, notEquals, contains, notContains, '
        "includingRegex, excludingRegex.",
    )
    parser.add_argument(
        "--filter-groups",
        dest="filter_groups",
        default=None,
        metavar="JSON",
        help="Filtros avanzados en formato API (lista de grupos con filters/filterLists). "
        "Acepta @archivo.json.",
    )
    parser.add_argument(
        "--sort-by",
        dest="sort_by",
        default=default_sort,
        help=f"Campo de orden (por defecto {default_sort}).",
    )
    parser.add_argument(
        "--asc",
        "--ascending",
        dest="ascending",
        action="store_true",
        help="Orden ascendente (con position: muestra primero las mejores posiciones).",
    )
    if default_limit is not None:
        parser.add_argument(
            "--limit",
            type=int,
            default=default_limit,
            help=f"Máximo de filas a devolver tras ordenar (por defecto {default_limit}).",
        )
    if with_fields:
        parser.add_argument(
            "--fields",
            default=None,
            metavar="COL1,COL2",
            help="Proyección de columnas por fila para ahorrar tokens (ej. query,clicks,impressions).",
        )
    parser.add_argument(
        "--max-rows",
        dest="max_rows",
        type=int,
        default=25000,
        help="Máximo de filas a descargar de la API antes de ordenar, 1-100000 (defecto 25000).",
    )
    if with_offset:
        parser.add_argument(
            "--offset",
            type=int,
            default=0,
            help="startRow inicial de la API para paginar (por defecto 0).",
        )
    parser.add_argument(
        "--data-state",
        dest="data_state",
        default="all",
        help="all (defecto), final o hourly_all (automático con dims=hour).",
    )
    parser.add_argument(
        "--aggregation-type",
        dest="aggregation_type",
        default=None,
        help="auto (defecto), by_property, by_page, by_news_showcase_panel.",
    )
    parser.add_argument(
        "--scope",
        default=None,
        help="overall (defecto) o generative_ai (no admite agrupar por query).",
    )


# --------------------------------------------------------------------------- #
# Manejadores de auth y utilidades (imports perezosos para arranque rápido)
# --------------------------------------------------------------------------- #
def _cmd_auth_login(a: argparse.Namespace) -> Any:
    from gsc_cli import auth

    return auth.login_oauth(
        profile=a.profile,
        client_secrets=a.client_secrets,
        port=a.port,
        no_browser=a.no_browser,
        default_site=a.default_site,
        verify=not a.no_verify,
    )


def _cmd_auth_service_account(a: argparse.Namespace) -> Any:
    from gsc_cli import auth

    return auth.configure_service_account(
        key_file=a.key_file,
        profile=a.profile,
        copy_key=a.copy_key,
        default_site=a.default_site,
        verify=not a.no_verify,
    )


def _cmd_auth_status(a: argparse.Namespace) -> Any:
    from gsc_cli import auth

    return auth.auth_status(profile=a.profile)


def _cmd_auth_doctor(a: argparse.Namespace) -> Any:
    from gsc_cli import auth

    return auth.auth_doctor(profile=a.profile)


def _cmd_auth_logout(a: argparse.Namespace) -> Any:
    from gsc_cli import auth

    return auth.logout(
        profile=a.profile,
        remove_client_secret=a.remove_client_secret,
        revoke=a.revoke,
    )


def _cmd_auth_profiles(a: argparse.Namespace) -> Any:
    from gsc_cli import auth

    return auth.list_profiles()


def _cmd_auth_use(a: argparse.Namespace) -> Any:
    from gsc_cli import config

    return config.set_default_profile(a.profile_name)


def _cmd_auth_set_site(a: argparse.Namespace) -> Any:
    from gsc_cli import config

    return config.set_profile_default_site(
        "" if a.clear else (a.site_url or ""),
        profile=a.profile,
    )


def _cmd_skill(a: argparse.Namespace) -> Any:
    from gsc_cli.agent_skill import get_agent_instructions

    text = get_agent_instructions(fmt=a.format, lang=a.lang)
    if a.out:
        path = Path(a.out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return {
            "written": str(path.resolve()),
            "format": a.format,
            "lang": a.lang,
            "bytes": len(text.encode("utf-8")),
        }
    return {"_raw_text": text}


# --------------------------------------------------------------------------- #
# Manejadores de consulta Search Console
# --------------------------------------------------------------------------- #
def _cmd_listar_propiedades(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.listar_propiedades(force_refresh=a.force_refresh, profile=a.profile)


def _cmd_obtener_propiedad(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.obtener_propiedad(site_url=a.site_url, profile=a.profile)


def _cmd_consultar(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.consultar_rendimiento(
        site_url=a.site_url,
        start_date=a.start_date,
        end_date=a.end_date,
        dimensions=_parse_dims(a.dimensions),
        search_type=a.search_type,
        filters=_load_json_arg(a.filters, "--filters"),
        filter_groups=_load_json_arg(a.filter_groups, "--filter-groups"),
        limit=a.limit,
        sort_by=a.sort_by,
        ascending=a.ascending,
        max_rows=a.max_rows,
        offset=a.offset,
        data_state=a.data_state,
        aggregation_type=a.aggregation_type,
        scope=a.scope,
        days=a.days,
        fields=_parse_csv_list(a.fields),
        profile=a.profile,
    )


def _cmd_comparar(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.comparar_periodos(
        site_url=a.site_url,
        period_a_start=a.period_a_start,
        period_a_end=a.period_a_end,
        period_b_start=a.period_b_start,
        period_b_end=a.period_b_end,
        dimensions=_parse_dims(a.dimensions),
        search_type=a.search_type,
        filters=_load_json_arg(a.filters, "--filters"),
        filter_groups=_load_json_arg(a.filter_groups, "--filter-groups"),
        limit=a.limit,
        sort_by=a.sort_by,
        ascending=a.ascending,
        max_rows=a.max_rows,
        data_state=a.data_state,
        aggregation_type=a.aggregation_type,
        scope=a.scope,
        days=a.days,
        yoy=a.yoy,
        fields=_parse_csv_list(a.fields),
        profile=a.profile,
    )


def _cmd_inspeccionar(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    if a.urls_file:
        path = Path(a.urls_file).expanduser()
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except OSError as exc:
            raise ToolError(f"--urls-file: no se pudo leer {path}: {exc}") from exc
        use_summary = not a.full
        return core.inspeccionar_lote(
            site_url=a.site_url,
            urls=lines,
            language_code=a.language_code,
            summary=use_summary,
            delay=a.delay,
            profile=a.profile,
        )

    return core.inspeccionar_url(
        site_url=a.site_url,
        inspection_url=a.inspection_url or "",
        language_code=a.language_code,
        summary=bool(a.summary and not a.full),
        profile=a.profile,
    )


def _cmd_listar_sitemaps(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.listar_sitemaps(
        site_url=a.site_url,
        sitemap_index=a.sitemap_index,
        profile=a.profile,
    )


def _cmd_obtener_sitemap(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.obtener_sitemap(
        site_url=a.site_url,
        feedpath=a.feedpath,
        profile=a.profile,
    )


def _cmd_amigabilidad_movil(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.probar_amigabilidad_movil(
        url=a.url,
        request_screenshot=a.request_screenshot,
        profile=a.profile,
    )


def _cmd_exportar(a: argparse.Namespace) -> Any:
    from gsc_cli import core

    return core.exportar_datos(
        site_url=a.site_url,
        start_date=a.start_date,
        end_date=a.end_date,
        output_path=a.output_path,
        dimensions=_parse_dims(a.dimensions),
        search_type=a.search_type,
        filters=_load_json_arg(a.filters, "--filters"),
        filter_groups=_load_json_arg(a.filter_groups, "--filter-groups"),
        format=a.format,
        sort_by=a.sort_by,
        ascending=a.ascending,
        max_rows=a.max_rows,
        data_state=a.data_state,
        aggregation_type=a.aggregation_type,
        scope=a.scope,
        days=a.days,
        profile=a.profile,
    )


# --------------------------------------------------------------------------- #
# Construcción del parser
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "CLI de SOLO LECTURA para Google Search Console (searchanalytics, sites, "
            "sitemaps, URL Inspection). Optimizado para terminal y agentes de IA locales."
        ),
        epilog=GLOBAL_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _add_profile_arg(parser, is_root=True)
    sub = parser.add_subparsers(dest="command", metavar="<comando>", required=True)

    # auth -------------------------------------------------------------------
    p_auth = sub.add_parser(
        "auth",
        help="Gestiona autenticación OAuth, Service Account, diagnóstico y perfiles.",
        description="Inicia sesión, comprueba conectividad o gestiona perfiles locales.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    auth_sub = p_auth.add_subparsers(dest="auth_command", metavar="<subcomando>", required=True)

    pa = auth_sub.add_parser(
        "login",
        help="Inicia sesión OAuth (solo lectura) con tu client_secret.json.",
        epilog=(
            "Ejemplos:\n"
            "  gsc auth login --client-secrets ./client_secret.json\n"
            "  gsc auth login --profile cliente1 --default-site sc-domain:ejemplo.com\n"
            "  gsc auth login --no-browser --port 8085"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(pa)
    pa.add_argument(
        "--client-secrets",
        dest="client_secrets",
        default=None,
        metavar="PATH",
        help="Ruta al archivo client_secret.json descargado de Google Cloud (se copia al perfil).",
    )
    pa.add_argument(
        "--port",
        type=int,
        default=0,
        help="Puerto local para el callback OAuth (0 = puerto libre automático).",
    )
    pa.add_argument(
        "--no-browser",
        dest="no_browser",
        action="store_true",
        help="No abre el navegador automáticamente (imprime la URL para abrirla manualmente).",
    )
    pa.add_argument(
        "--default-site",
        dest="default_site",
        default=None,
        metavar="URL",
        help="Guarda además una propiedad por defecto para este perfil.",
    )
    pa.add_argument(
        "--no-verify",
        dest="no_verify",
        action="store_true",
        help="Omite la llamada de verificación a sites.list tras iniciar sesión.",
    )
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_login)

    pa = auth_sub.add_parser(
        "service-account",
        aliases=["sa"],
        help="Configura una Service Account para el perfil.",
        epilog="Ejemplo:\n  gsc auth service-account --key-file ./sa-gsc.json --profile ci",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(pa)
    pa.add_argument(
        "--key-file",
        dest="key_file",
        required=True,
        metavar="PATH",
        help="Ruta al archivo JSON de clave privada de la Service Account.",
    )
    pa.add_argument(
        "--copy",
        dest="copy_key",
        action="store_true",
        help="Copia la clave JSON dentro de la carpeta del perfil (con permisos restringidos).",
    )
    pa.add_argument(
        "--default-site",
        dest="default_site",
        default=None,
        metavar="URL",
        help="Guarda una propiedad por defecto para este perfil.",
    )
    pa.add_argument(
        "--no-verify",
        dest="no_verify",
        action="store_true",
        help="Omite la llamada de verificación a sites.list.",
    )
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_service_account)

    pa = auth_sub.add_parser(
        "status",
        help="Muestra el estado de autenticación local y rutas (sin red).",
    )
    _add_profile_arg(pa)
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_status)

    pa = auth_sub.add_parser(
        "doctor",
        aliases=["check"],
        help="Diagnóstico completo: credenciales, renovación y conectividad real a la API.",
    )
    _add_profile_arg(pa)
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_doctor)

    pa = auth_sub.add_parser(
        "logout",
        help="Elimina el token o credenciales configuradas en el perfil.",
    )
    _add_profile_arg(pa)
    pa.add_argument(
        "--remove-client-secret",
        dest="remove_client_secret",
        action="store_true",
        help="Elimina también el client_secret.json guardado en el perfil.",
    )
    pa.add_argument(
        "--revoke",
        action="store_true",
        help="Revoca también el token OAuth en el servidor de Google antes de borrarlo.",
    )
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_logout)

    pa = auth_sub.add_parser(
        "profiles",
        aliases=["perfiles"],
        help="Lista todos los perfiles locales configurados.",
    )
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_profiles)

    pa = auth_sub.add_parser(
        "use",
        aliases=["set-default"],
        help="Establece el perfil por defecto.",
    )
    pa.add_argument("profile_name", metavar="PERFIL", help="Nombre del perfil por defecto.")
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_use)

    pa = auth_sub.add_parser(
        "set-site",
        help="Guarda o borra la propiedad por defecto de un perfil.",
        epilog=(
            "Ejemplos:\n"
            "  gsc auth set-site sc-domain:ejemplo.com\n"
            "  gsc auth set-site --clear"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(pa)
    pa.add_argument(
        "site_url",
        nargs="?",
        default=None,
        metavar="URL",
        help="Propiedad de Search Console por defecto para este perfil.",
    )
    pa.add_argument(
        "--clear",
        action="store_true",
        help="Elimina la propiedad por defecto guardada en el perfil.",
    )
    _add_output_args(pa)
    pa.set_defaults(func=_cmd_auth_set_site)

    # skill ------------------------------------------------------------------
    p = sub.add_parser(
        "skill",
        aliases=["agent-instructions"],
        help="Imprime o guarda instrucciones listas para Claude Code, Codex o AGENTS.md.",
        epilog=(
            "Ejemplos:\n"
            "  gsc skill --format agents\n"
            "  gsc skill --format skill --lang en --out ~/.claude/skills/gsc-cli/SKILL.md"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--format",
        choices=["agents", "skill"],
        default="agents",
        help="'agents' (bloque compacto para AGENTS.md/CLAUDE.md) o 'skill' (SKILL.md completo).",
    )
    p.add_argument(
        "--lang",
        choices=["en", "es"],
        default="en",
        help="Idioma de las instrucciones: 'en' (defecto) o 'es'.",
    )
    p.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Escribe las instrucciones directamente en FILE.",
    )
    _add_output_args(p)
    p.set_defaults(func=_cmd_skill)

    # listar-propiedades -----------------------------------------------------
    p = sub.add_parser(
        "listar-propiedades",
        aliases=["propiedades", "sites", "list-sites"],
        help="Lista propiedades accesibles (sites.list).",
        description="Lista propiedades de Search Console accesibles: site_url y permission_level.",
        epilog="Ejemplo: gsc sites --pretty",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    p.add_argument(
        "--force-refresh",
        dest="force_refresh",
        action="store_true",
        help="Ignora la caché local de 15 minutos y consulta la API.",
    )
    _add_output_args(p)
    p.set_defaults(func=_cmd_listar_propiedades)

    # obtener-propiedad ------------------------------------------------------
    p = sub.add_parser(
        "obtener-propiedad",
        aliases=["propiedad", "site", "get-site"],
        help="Detalle de una propiedad (sites.get).",
        epilog="Ejemplo: gsc obtener-propiedad --site sc-domain:ejemplo.com",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_site_arg(p)
    _add_output_args(p)
    p.set_defaults(func=_cmd_obtener_propiedad)

    # consultar --------------------------------------------------------------
    p = sub.add_parser(
        "consultar",
        aliases=["rendimiento", "query"],
        help="Consulta Search Analytics (searchanalytics.query).",
        description=(
            "Consulta Search Analytics y devuelve filas con las dimensiones pedidas más "
            "clicks, impressions, ctr (0-1) y position (media ponderada), totales y aviso "
            "truncated si se alcanza --max-rows."
        ),
        epilog=(
            "Ejemplos:\n"
            "  gsc consultar --site sc-domain:ejemplo.com --dims query --days 28 --limit 20\n"
            "  gsc consultar --site sc-domain:ejemplo.com --dims query,page --days 90 --fields query,page,clicks\n"
            '  gsc consultar --site sc-domain:ejemplo.com --dims ""   (totales del periodo)\n'
            "  gsc consultar --site sc-domain:ejemplo.com --dims query "
            '--filters \'[{"dimension":"query","operator":"contains","expression":"seo"}]\''
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_analytics_args(
        p,
        default_sort="impressions",
        default_limit=100,
        with_offset=True,
        with_fields=True,
    )
    _add_output_args(p)
    p.set_defaults(func=_cmd_consultar)

    # comparar ---------------------------------------------------------------
    p = sub.add_parser(
        "comparar",
        aliases=["comparar-periodos", "compare"],
        help="Compara dos periodos A (base) vs B (nuevo) en paralelo.",
        description=(
            "Compara el rendimiento de dos periodos (descargados en paralelo). "
            "Admite fechas explícitas (--a-start/--a-end/--b-start/--b-end) o el atajo "
            "--days N [--yoy]."
        ),
        epilog=(
            "Ejemplos:\n"
            "  gsc comparar --site sc-domain:ejemplo.com --dims query --days 28 --limit 30\n"
            "  gsc comparar --site sc-domain:ejemplo.com --dims page --days 28 --yoy --limit 30\n"
            "  gsc comparar --site sc-domain:ejemplo.com --dims query "
            "--a-start 2026-10-01 --a-end 2026-10-28 --b-start 2026-11-01 --b-end 2026-11-28\n"
            "Para position_delta usa --asc (negativo = mejora)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_site_arg(p)
    p.add_argument("--days", type=int, default=None, metavar="N", help="Compara los últimos N días completos frente a los N días anteriores (o año anterior con --yoy).")
    p.add_argument("--yoy", action="store_true", help="Con --days N, compara frente al mismo periodo del año anterior (Year-over-Year).")
    p.add_argument("--a-start", "--period-a-start", dest="period_a_start", default="", metavar="YYYY-MM-DD", help="Inicio del periodo base A.")
    p.add_argument("--a-end", "--period-a-end", dest="period_a_end", default="", metavar="YYYY-MM-DD", help="Fin del periodo base A.")
    p.add_argument("--b-start", "--period-b-start", dest="period_b_start", default="", metavar="YYYY-MM-DD", help="Inicio del periodo nuevo B.")
    p.add_argument("--b-end", "--period-b-end", dest="period_b_end", default="", metavar="YYYY-MM-DD", help="Fin del periodo nuevo B.")
    p.add_argument("--dims", "--dimensions", dest="dimensions", nargs="?", const="", default=None, metavar="DIM1,DIM2", help="Dimensiones separadas por comas (defecto query). '' para totales.")
    p.add_argument("--type", "--search-type", dest="search_type", default="web", help="web (defecto), image, video, news, discover, googleNews, web_multimodal.")
    p.add_argument("--filters", default=None, metavar="JSON", help="Filtros AND simples en JSON.")
    p.add_argument("--filter-groups", dest="filter_groups", default=None, metavar="JSON", help="Filtros avanzados en formato API.")
    p.add_argument("--limit", type=int, default=50, help="Máximo de filas a devolver (defecto 50).")
    p.add_argument("--fields", default=None, metavar="COL1,COL2", help="Proyección de columnas por fila para ahorrar tokens.")
    p.add_argument(
        "--sort-by",
        dest="sort_by",
        default="clicks_delta",
        help="clicks_delta (defecto), impressions_delta, ctr_delta, position_delta, "
        "clicks_b, impressions_b, clicks_a, impressions_a.",
    )
    p.add_argument("--asc", "--ascending", dest="ascending", action="store_true", help="Orden ascendente.")
    p.add_argument("--max-rows", dest="max_rows", type=int, default=25000, help="Máximo de filas por periodo (1-100000).")
    p.add_argument("--data-state", dest="data_state", default="all", help="all (defecto), final o hourly_all.")
    p.add_argument("--aggregation-type", dest="aggregation_type", default=None, help="auto (defecto), by_property, by_page, by_news_showcase_panel.")
    p.add_argument("--scope", default=None, help="overall (defecto) o generative_ai.")
    _add_output_args(p)
    p.set_defaults(func=_cmd_comparar)

    # inspeccionar -----------------------------------------------------------
    p = sub.add_parser(
        "inspeccionar",
        aliases=["inspeccionar-url", "inspect"],
        help="Inspección de URL individual o por lote (urlInspection.index.inspect).",
        description=(
            "Inspecciona una URL o un archivo de URLs: veredicto de indexabilidad, cobertura, "
            "último rastreo, canonical, sitemap y mejoras detectadas. Usa --summary para "
            "devolver un resumen compacto (ahorra ~70% de tokens)."
        ),
        epilog=(
            "Ejemplos:\n"
            "  gsc inspeccionar --site sc-domain:ejemplo.com --url https://ejemplo.com/ --summary\n"
            "  gsc inspeccionar --site sc-domain:ejemplo.com --urls-file urls.txt --delay 0.5"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_site_arg(p)
    p.add_argument("--url", "--inspection-url", dest="inspection_url", default=None, metavar="URL", help="URL exacta a inspeccionar (debe pertenecer a la propiedad).")
    p.add_argument("--urls-file", dest="urls_file", default=None, metavar="FILE", help="Archivo de texto con una URL por línea (ignora líneas vacías y # comentarios).")
    p.add_argument("--summary", action="store_true", help="Devuelve solo los campos SEO clave (ahorra ~70%% tokens; activo por defecto en --urls-file).")
    p.add_argument("--full", action="store_true", help="Devuelve el objeto inspectionResult completo incluso con --urls-file.")
    p.add_argument("--delay", type=float, default=0.0, metavar="SEG", help="Pausa en segundos entre URLs al usar --urls-file (defecto 0).")
    p.add_argument("--language", "--language-code", dest="language_code", default="es", metavar="CODE", help="Idioma de los mensajes (defecto es).")
    _add_output_args(p)
    p.set_defaults(func=_cmd_inspeccionar)

    # listar-sitemaps --------------------------------------------------------
    p = sub.add_parser(
        "listar-sitemaps",
        aliases=["sitemaps", "list-sitemaps"],
        help="Lista sitemaps registrados (sitemaps.list).",
        epilog="Ejemplo: gsc listar-sitemaps --site sc-domain:ejemplo.com",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_site_arg(p)
    p.add_argument("--sitemap-index", dest="sitemap_index", default=None, metavar="URL", help="URL de un sitemap index para listar los sitemaps que incluye.")
    _add_output_args(p)
    p.set_defaults(func=_cmd_listar_sitemaps)

    # obtener-sitemap --------------------------------------------------------
    p = sub.add_parser(
        "obtener-sitemap",
        aliases=["sitemap", "get-sitemap"],
        help="Detalle de un sitemap (sitemaps.get).",
        epilog="Ejemplo: gsc obtener-sitemap --site sc-domain:ejemplo.com --feedpath https://ejemplo.com/sitemap.xml",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_site_arg(p)
    p.add_argument("--feedpath", required=True, metavar="URL", help="URL exacta del sitemap.")
    _add_output_args(p)
    p.set_defaults(func=_cmd_obtener_sitemap)

    # amigabilidad-movil -----------------------------------------------------
    p = sub.add_parser(
        "amigabilidad-movil",
        aliases=["mobile-friendly"],
        help="[Legacy/deprecado] Mobile-Friendly Test retirado por Google.",
        epilog="Nota: Google retiró este endpoint; se mantiene solo por compatibilidad.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    p.add_argument("--url", required=True, metavar="URL", help="URL a analizar (http:// o https://).")
    p.add_argument("--screenshot", "--request-screenshot", dest="request_screenshot", action="store_true", help="Solicita captura de pantalla.")
    _add_output_args(p)
    p.set_defaults(func=_cmd_amigabilidad_movil)

    # exportar ---------------------------------------------------------------
    p = sub.add_parser(
        "exportar",
        aliases=["exportar-datos", "export"],
        help="Exporta Search Analytics a CSV y/o XLSX.",
        description=(
            "Guarda resultados de Search Analytics en disco. Si la ruta es relativa se "
            "resuelve desde GSC_EXPORT_DIR o, si no está definida, desde la carpeta actual."
        ),
        epilog=(
            "Ejemplos:\n"
            "  gsc exportar --site sc-domain:ejemplo.com --days 90 --out datos.csv --format csv\n"
            "  gsc exportar --site sc-domain:ejemplo.com --dims query,page --out reportes/noviembre --format both\n"
            "La extensión se ajusta a .csv/.xlsx según --format (both genera ambos)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_profile_arg(p)
    _add_site_arg(p)
    p.add_argument("--days", type=int, default=None, metavar="N", help="Atajo: últimos N días completos (1-500, defecto 28).")
    p.add_argument("--start", "--start-date", dest="start_date", default="", metavar="YYYY-MM-DD", help="Fecha inicio (por defecto: según --days o hace 28 días).")
    p.add_argument("--end", "--end-date", dest="end_date", default="", metavar="YYYY-MM-DD", help="Fecha fin (por defecto: ayer).")
    p.add_argument("--out", "--output-path", dest="output_path", default="gsc_export.csv", metavar="PATH", help="Ruta de salida (defecto gsc_export.csv).")
    p.add_argument("--dims", "--dimensions", dest="dimensions", nargs="?", const="", default=None, metavar="DIM1,DIM2", help="Dimensiones separadas por comas (defecto query,page).")
    p.add_argument("--type", "--search-type", dest="search_type", default="web", help="web (defecto), image, video, news, discover, googleNews, web_multimodal.")
    p.add_argument("--filters", default=None, metavar="JSON", help="Filtros AND simples en JSON.")
    p.add_argument("--filter-groups", dest="filter_groups", default=None, metavar="JSON", help="Filtros avanzados en formato API.")
    p.add_argument("--format", default="both", choices=["both", "csv", "xlsx"], help="both (defecto), csv o xlsx.")
    p.add_argument("--sort-by", dest="sort_by", default="impressions", help="clicks, impressions (defecto), ctr o position.")
    p.add_argument("--asc", "--ascending", dest="ascending", action="store_true", help="Orden ascendente.")
    p.add_argument("--max-rows", dest="max_rows", type=int, default=25000, help="Máximo de filas a descargar (1-100000).")
    p.add_argument("--data-state", dest="data_state", default="all", help="all (defecto), final o hourly_all.")
    p.add_argument("--aggregation-type", dest="aggregation_type", default=None, help="auto (defecto), by_property, by_page, by_news_showcase_panel.")
    p.add_argument("--scope", default=None, help="overall (defecto) o generative_ai.")
    _add_output_args(p)
    p.set_defaults(func=_cmd_exportar)

    return parser


# --------------------------------------------------------------------------- #
# Punto de entrada
# --------------------------------------------------------------------------- #
def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        except Exception:
            pass


def _emit(result: Any, args: argparse.Namespace) -> int:
    if isinstance(result, dict) and set(result.keys()) == {"_raw_text"}:
        sys.stdout.write(result["_raw_text"])
        return 0

    text = json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None)
    target = getattr(args, "json_out", None)
    if target:
        path = Path(target).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        summary = {"written": str(path.resolve()), "bytes": len(text.encode("utf-8"))}
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except ToolError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("ERROR: cancelado por el usuario.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR inesperado ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    return _emit(result, args)


if __name__ == "__main__":
    raise SystemExit(main())
