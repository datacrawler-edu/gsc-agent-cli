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
