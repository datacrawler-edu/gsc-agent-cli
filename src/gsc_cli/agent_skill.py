"""Plantillas embebidas de instrucciones para agentes de IA (EN / ES)."""

from __future__ import annotations

AGENTS_MD_SNIPPET_EN = """\
## Google Search Console (read-only) — `gsc` CLI

Use the local `gsc` CLI (compact JSON on stdout; errors on stderr with exit code 1):

- Check session health: `gsc auth status` (local, instant) or `gsc auth doctor` (live API check).
- Never run `gsc auth login` yourself in a headless shell; if unauthenticated or expired, ask the user to run it in their terminal.
- List accessible properties: `gsc sites` (reuse the canonical `site_url` like `sc-domain:example.com` to skip extra `sites.list` calls).
- Main analytics query: `gsc query --site <site_url> --dims query --days 28 --limit 20`
  - `--dims ""` returns period totals; `--fields query,clicks,impressions` cuts token usage.
  - `ctr` is a `0-1` ratio; lower `position` is better (`--sort-by position --asc`).
  - Data typically lags 1–3 days; always cap rows with `--limit` or save large pulls with `--json-out FILE`.
- Compare two periods (fetched in parallel):
  - `gsc compare --site <site_url> --dims query --days 28 --limit 30` (last 28 days vs previous 28)
  - `gsc compare --site <site_url> --dims query --days 28 --yoy --limit 30` (year-over-year)
  - Or explicit dates: `--a-start YYYY-MM-DD --a-end YYYY-MM-DD --b-start YYYY-MM-DD --b-end YYYY-MM-DD`.
- URL inspection (pass `--summary` to save ~70% tokens):
  - `gsc inspect --site <site_url> --url https://... --summary`
  - Batch: `gsc inspect --site <site_url> --urls-file urls.txt --summary`
- Sitemaps: `gsc sitemaps --site <site_url>` / `gsc sitemap --site <site_url> --feedpath URL`.
- Export CSV/XLSX: `gsc export --site <site_url> --dims query,page --days 90 --out data.csv --format csv`.
- Multi-account: pass `--profile <name>` when the user manages several Google accounts (`gsc auth profiles`).
- Do not call `mobile-friendly` (retired by Google).
"""

SKILL_MD_CONTENT_EN = """\
---
name: gsc-cli
description: Query Google Search Console data in read-only mode using the local `gsc` CLI (organic traffic, queries, pages, period comparisons, URL index inspection, and sitemaps).
---

# Google Search Console CLI (`gsc`)

Use the local `gsc` command to inspect the user's Google Search Console properties. Every operation is **read-only** (`webmasters.readonly`), prints **compact JSON to stdout**, and writes errors to **stderr** (exit code `1`).

*(Both English commands like `sites`, `query`, `compare`, `inspect`, `export` and Spanish commands like `listar-propiedades`, `consultar`, `comparar`, `inspeccionar`, `exportar` work identically.)*

## Operating rules for agents

1. **Check auth before guessing**: run `gsc auth status` (offline, fast) or `gsc auth doctor` (verifies token refresh and live API access).
2. **Never launch an interactive login in an agent shell**: if `authenticated` is `false` or the token expired, ask the user to run `gsc auth login` in their terminal.
3. **Start with `gsc sites`** if you do not know the exact `site_url`. Once you have it, pass the canonical value (`sc-domain:example.com` or `https://www.example.com/`) on subsequent calls to skip extra `sites.list` roundtrips.
4. **Keep context lean**:
   - Use `--limit` (20–50 while exploring) and `--fields` to drop unused metrics.
   - Use `--json-out file.json` when pulling hundreds or thousands of rows, then analyze with Python or `jq`.
   - Always pass `--summary` to `gsc inspect` unless the user explicitly asks for the raw Google payload.
5. **Prefer `--days` and `--yoy`** over calculating relative dates by hand.
6. **Multi-account setups**: run `gsc auth profiles` and pass `--profile <name>` when working across multiple Google accounts.
7. **Skip `mobile-friendly`**: Google retired the Mobile-Friendly Test API.

## Common commands

```bash
# Session and properties
gsc auth status
gsc auth doctor
gsc sites

# Search Analytics
gsc query --site sc-domain:example.com --dims query --days 28 --limit 20
gsc query --site sc-domain:example.com --dims query,page --days 90 --sort-by clicks --limit 50 --fields query,page,clicks,impressions,position
gsc query --site sc-domain:example.com --dims "" --days 28   # period totals

# Filters (single quotes outside, double quotes inside in bash & PowerShell)
gsc query --site sc-domain:example.com --dims query --filters '[{"dimension":"query","operator":"contains","expression":"pricing"}]' --limit 30

# Period comparison (runs period A and B in parallel)
gsc compare --site sc-domain:example.com --dims query --days 28 --limit 30
gsc compare --site sc-domain:example.com --dims page --days 28 --yoy --sort-by clicks_delta --limit 30
gsc compare --site sc-domain:example.com --dims query --a-start 2026-09-01 --a-end 2026-09-28 --b-start 2026-10-01 --b-end 2026-10-28 --limit 30

# URL inspection (single or batch)
gsc inspect --site sc-domain:example.com --url https://example.com/ --summary
gsc inspect --site sc-domain:example.com --urls-file urls.txt --summary --delay 0.5

# Sitemaps and exports
gsc sitemaps --site sc-domain:example.com
gsc export --site sc-domain:example.com --dims query,page --days 90 --out gsc_90d.csv --format csv
```

## Metric conventions

- `ctr`: ratio between `0` and `1` (`0.045` = `4.5%`).
- `position`: impression-weighted average position; **lower is better** (use `--sort-by position --asc` or `--sort-by position_delta --asc`).
- Search Console data usually has a 1–3 day reporting lag.
"""

AGENTS_MD_SNIPPET_ES = """\
## Google Search Console (solo lectura) — comando `gsc`

Usa el CLI local `gsc` (salida JSON por stdout; errores por stderr con exit code 1):

- Diagnóstico rápido de sesión: `gsc auth status` (o `gsc auth doctor` para probar conectividad real).
- Si no hay sesión activa o el token caducó, **no ejecutes `gsc auth login` por tu cuenta**: indica al usuario que lo ejecute en su terminal.
- Propiedades accesibles: `gsc listar-propiedades` (usa el `site_url` canónico como `sc-domain:dominio.com` para evitar llamadas extra).
- Consulta principal: `gsc consultar --site <site_url> --dims query --days 28 --limit 20`
  - `--dims ""` devuelve totales globales; `--fields query,clicks,impressions` ahorra tokens.
  - `ctr` está en rango `0-1`; `position` menor es mejor (`--sort-by position --asc`).
  - Datos con 1–3 días de retraso; acota siempre con `--limit` o usa `--json-out FILE`.
- Comparar periodos (descarga en paralelo):
  - `gsc comparar --site <site_url> --dims query --days 28 --limit 30` (últimos 28 días vs 28 anteriores)
  - `gsc comparar --site <site_url> --dims query --days 28 --yoy --limit 30` (año contra año)
  - O fechas exactas: `--a-start YYYY-MM-DD --a-end YYYY-MM-DD --b-start YYYY-MM-DD --b-end YYYY-MM-DD`.
- Inspeccionar URLs (usa `--summary` para ahorrar ~70% de tokens):
  - `gsc inspeccionar --site <site_url> --url https://... --summary`
  - Lote: `gsc inspeccionar --site <site_url> --urls-file urls.txt --summary`
- Sitemaps: `gsc listar-sitemaps --site <site_url>` / `gsc obtener-sitemap --site <site_url> --feedpath URL`.
- Exportar CSV/XLSX: `gsc exportar --site <site_url> --dims query,page --days 90 --out datos.csv --format csv`.
- Multi-cuenta: añade `--profile <nombre>` si el usuario gestiona varias cuentas de Google.
- No llames a `amigabilidad-movil` (API retirada por Google).
"""

SKILL_MD_CONTENT_ES = """\
---
name: gsc-cli
description: Consulta datos de Google Search Console en solo lectura usando el CLI local `gsc` (tráfico orgánico, consultas, páginas, comparativas de periodos, inspección de indexación y sitemaps).
---

# Google Search Console CLI (`gsc`)

Usa el comando local `gsc` para consultar datos de Search Console de la cuenta del usuario. Todas las operaciones son **solo lectura** (`webmasters.readonly`), devuelven **JSON compacto por stdout** y errores por **stderr** (código de salida `1`).

## Reglas operativas para agentes

1. **Verifica autenticación primero si hay dudas**: ejecuta `gsc auth status` (local, instantáneo) o `gsc auth doctor` (valida conectividad real).
2. **Nunca intentes hacer login interactivo desde un entorno sin navegador**: si `authenticated` es `false` o el token caducó, pide al usuario que ejecute `gsc auth login` en su terminal.
3. **Empieza por `gsc listar-propiedades`** si no conoces el `site_url` exacto. Después pasa siempre el `site_url` canónico (`sc-domain:ejemplo.com` o `https://www.ejemplo.com/`) para evitar consultas extra a `sites.list`.
4. **Ahorra tokens**:
   - Usa `--limit` ajustado (20–50 para exploración) y `--fields` si pides muchas filas.
   - Usa `--json-out archivo.json` si necesitas descargar cientos/miles de filas para procesarlas con Python/jq.
   - En `inspeccionar`, añade siempre `--summary` salvo que el usuario pida el JSON crudo completo.
5. **Prefiere `--days` y `--yoy`** para rangos relativos en lugar de calcular fechas a mano.
6. **Multi-cuenta**: si el usuario trabaja con varios clientes/cuentas, consulta `gsc auth profiles` y pasa `--profile <nombre>`.
7. **Evita `amigabilidad-movil`**: es un endpoint legacy retirado por Google.

## Comandos principales

```bash
# Estado y propiedades
gsc auth status
gsc auth doctor
gsc listar-propiedades

# Rendimiento (Search Analytics)
gsc consultar --site sc-domain:ejemplo.com --dims query --days 28 --limit 20
gsc consultar --site sc-domain:ejemplo.com --dims query,page --days 90 --sort-by clicks --limit 50 --fields query,page,clicks,impressions,position
gsc consultar --site sc-domain:ejemplo.com --dims "" --days 28   # totales del periodo

# Filtros (en PowerShell y bash: comillas simples por fuera, dobles por dentro)
gsc consultar --site sc-domain:ejemplo.com --dims query --filters '[{"dimension":"query","operator":"contains","expression":"seo"}]' --limit 30

# Comparación de periodos (paralela)
gsc comparar --site sc-domain:ejemplo.com --dims query --days 28 --limit 30
gsc comparar --site sc-domain:ejemplo.com --dims page --days 28 --yoy --sort-by clicks_delta --limit 30
gsc comparar --site sc-domain:ejemplo.com --dims query --a-start 2026-09-01 --a-end 2026-09-28 --b-start 2026-10-01 --b-end 2026-10-28 --limit 30

# Inspección de indexación (individual o por lote)
gsc inspeccionar --site sc-domain:ejemplo.com --url https://ejemplo.com/ --summary
gsc inspeccionar --site sc-domain:ejemplo.com --urls-file urls.txt --summary --delay 0.5

# Sitemaps y exportación
gsc listar-sitemaps --site sc-domain:ejemplo.com
gsc exportar --site sc-domain:ejemplo.com --dims query,page --days 90 --out gsc_datos.csv --format csv
```

## Convenciones de métricas

- `ctr`: ratio entre `0` y `1` (ej. `0.045` = `4,5%`).
- `position`: posición media ponderada por impresiones; **menor es mejor** (usa `--sort-by position --asc` o `--sort-by position_delta --asc`).
- Los datos recientes de Search Console tienen un retraso habitual de 1 a 3 días.
"""

# Compatibilidad hacia atrás con los nombres originales.
AGENTS_MD_SNIPPET = AGENTS_MD_SNIPPET_ES
SKILL_MD_CONTENT = SKILL_MD_CONTENT_ES


def get_agent_instructions(*, fmt: str = "agents", lang: str = "en") -> str:
    if lang == "es":
        return SKILL_MD_CONTENT_ES if fmt == "skill" else AGENTS_MD_SNIPPET_ES
    return SKILL_MD_CONTENT_EN if fmt == "skill" else AGENTS_MD_SNIPPET_EN
