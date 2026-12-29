# gsc-agent-cli

A local, read-only Google Search Console CLI built for people who work with coding agents like **Claude Code, Codex, OpenCode, Gemini CLI, and Cursor**.

You install it once on your machine, sign in with your own Google account, and let your agent query Search Console directly—traffic trends, period comparisons, URL index inspection, sitemaps, and CSV/Excel exports—without running a background server or giving anything write access to your properties.

---

## Why a local CLI instead of an MCP?

If you already use an agent that has shell access, wrapping Google Search Console in an MCP server usually creates more friction than it solves. Here is why this project is a plain CLI instead:

- **Zero idle context tax.** An MCP server loads the full JSON schema for every tool into your prompt on every single conversation—even when you are not doing SEO work. For Search Console, 9–10 tools with filters, dimensions, and date arguments easily burn 2,000–4,000 tokens before you type a word. With a CLI and a small skill file, the cost at rest is zero; the agent only reads the instructions when Search Console actually comes up.
- **No background processes to babysit.** MCP servers stay alive in memory per editor window, eat RAM while idle, and have a habit of hanging on `stdio` or leaving orphaned processes behind (especially on Windows). A CLI runs, prints JSON, and exits.
- **Real SEO data is too big for chat context.** Search Console queries routinely return thousands of rows. With a CLI, your agent can write 25,000 rows to disk with `--json-out` or `gsc export` and slice them with Python, `pandas`, or `jq`—instead of dumping raw payloads straight into the context window.
- **One setup works everywhere.** Install `gsc-agent-cli` once and it works across Claude Code, Codex, OpenCode, Gemini CLI, Cursor, shell scripts, and cron jobs. No copying slightly different JSON config blocks into four different apps.
- **Dead-simple debugging.** When something goes wrong (expired token, wrong property format, missing permission), you run the exact same command in your terminal and see the exact error right away.

**When is an MCP still the right choice?** If you live inside a chat client that has no local shell—like standard Claude Desktop for non-technical workflows—an agent cannot run a CLI, so an MCP is the only path. For every terminal-capable agent, a CLI is lighter, faster to debug, and easier to compose.

---

## Design principles

- **Strictly read-only.** Uses the `webmasters.readonly` scope only. Neither you nor your agent can accidentally delete a property, submit a broken sitemap, or change account settings.
- **Your credentials stay on your machine.** Each user authenticates locally with their own Google Cloud OAuth client (or a Service Account). Tokens are stored inside your OS config folder with restricted permissions, written atomically so parallel agent calls will not corrupt them. Nothing passes through a third-party server.
- **Built for short, repeated agent calls.** Heavy Google libraries and `openpyxl` are lazy-loaded, property lists are cached on disk per profile (15-minute TTL), passing a canonical `site_url` skips `sites.list` altogether, period comparisons run both date windows in parallel, and transient `429`/`5xx` responses retry automatically with backoff.
- **Lean output by default.** Compact UTF-8 JSON on `stdout`, clear errors on `stderr` (exit code `1`), `--fields` column projection, deterministic `--days` / `--yoy` date shortcuts, and `--summary` on URL inspection (cutting ~70% of Google's raw boilerplate).

---

## Quick setup with your AI agent

If you use Claude Code, Codex, OpenCode, Gemini CLI, or Cursor, you can copy and paste this prompt directly into your agent:

```text
Install gsc-agent-cli from https://github.com/datacrawler-edu/gsc-agent-cli.git (prefer `pipx install` or `uv tool install`, fall back to `pip install`), verify `gsc --version`, and configure its skill/instructions for this agent using `gsc skill`. Do not run `gsc auth login` yourself—once installed, show me the exact command to sign in with my Google Cloud `client_secret.json` and link me to docs/OAUTH_SETUP.md.
```

---

## Manual install

Requires **Python 3.10+**.

```bash
# Recommended: isolated install with pipx (or uv tool install)
pipx install git+https://github.com/datacrawler-edu/gsc-agent-cli.git

# Or with uv
uv tool install git+https://github.com/datacrawler-edu/gsc-agent-cli.git

# Or from a local clone
git clone https://github.com/datacrawler-edu/gsc-agent-cli.git
cd gsc-agent-cli
pip install .
```

This exposes `gsc`, `gsc-cli`, `gsc-agent-cli`, and `python -m gsc_cli`.

---

## Getting started (3 minutes)

### 1. Create your own `client_secret.json` in Google Cloud

Each user brings their own free Google Cloud Desktop OAuth client—it takes about two minutes and avoids Google's OAuth app verification hurdles. If you prefer headless auth for servers or CI, Service Accounts are supported too.

Full visual walkthrough with screenshots: **[`docs/OAUTH_SETUP.md`](docs/OAUTH_SETUP.md)**.

### 2. Sign in from your terminal

```bash
gsc auth login --client-secrets ./client_secret.json --pretty
```

Your browser opens to approve read-only Search Console access. The CLI copies the client config and stores your refreshable token in your user config directory:

- **Linux:** `~/.config/gsc-cli/profiles/default/`
- **macOS:** `~/Library/Application Support/gsc-cli/profiles/default/`
- **Windows:** `%APPDATA%\gsc-cli\profiles\default\`

Verify everything works with a single diagnostic check:

```bash
gsc auth doctor --pretty
```

### 3. Hand it to your agent

Install the bundled Agent Skill (works with Claude Code, Codex, OpenCode, and other Agent Skills compatible tools):

```bash
gsc skill --format skill --out ~/.claude/skills/gsc-cli/SKILL.md
```

Or print a short instruction block to paste into `AGENTS.md` / `CLAUDE.md`:

```bash
gsc skill --format agents
```

*(Spanish instructions are also built in: pass `--lang es`. The repository also includes [`skills/gsc-cli/SKILL.md`](skills/gsc-cli/SKILL.md) ready to copy.)*

---

## Everyday examples

```bash
# List every property your account can access
gsc sites --pretty

# Top 20 queries over the last 28 full days, keeping only the fields you need
gsc query --site sc-domain:example.com --dims query --days 28 --limit 20 --fields query,clicks,impressions,position

# Period totals only (no dimension breakdown)
gsc query --site sc-domain:example.com --dims "" --days 90 --pretty

# Compare the last 28 days against the previous 28 days (fetched in parallel)
gsc compare --site sc-domain:example.com --dims query --days 28 --limit 30 --pretty

# Same window year-over-year (YoY)
gsc compare --site sc-domain:example.com --dims page --days 28 --yoy --sort-by clicks_delta --limit 30

# Filter queries containing a term (single quotes outside, double quotes inside)
gsc query --site sc-domain:example.com --dims query \
  --filters '[{"dimension":"query","operator":"contains","expression":"pricing"}]' --limit 30

# Inspect indexing status for a single URL (compact summary)
gsc inspect --site sc-domain:example.com --url https://example.com/pricing/ --summary --pretty

# Inspect a batch of URLs in one run
gsc inspect --site sc-domain:example.com --urls-file urls.txt --delay 0.5

# Save a large pull to JSON without flooding agent context
gsc query --site sc-domain:example.com --dims query,page --days 90 --limit 5000 --json-out gsc_90d.json

# Export directly to CSV and/or Excel
gsc export --site sc-domain:example.com --dims query,page --days 90 --out report.csv --format csv
```

---

## Multiple Google accounts (profiles)

If you manage several client accounts or separate personal and work properties, use `--profile` (accepted before or after the subcommand):

```bash
# Authenticate a second account (reuses default's client_secret.json if you omit --client-secrets)
gsc auth login --profile client-a --default-site sc-domain:client-a.com --pretty

# Query a specific profile
gsc query --profile client-a --dims query --days 28 --limit 20

# Inspect or switch your default profile
gsc auth profiles --pretty
gsc auth use client-a
```

---

## Headless / CI usage (Service Accounts)

No browser needed when running in automation:

```bash
# Store a Service Account on a profile
gsc auth service-account --key-file ./gsc-sa.json --profile ci --pretty

# Or pass it directly via environment variable
export GSC_SERVICE_ACCOUNT=/path/to/gsc-sa.json
gsc sites --pretty
```

Make sure the Service Account's `client_email` has been added as a user (Restricted or Full) inside Google Search Console for the properties you want to query.

---

## Command reference

### Auth & profiles (`gsc auth ...`)

| Command | What it does |
| --- | --- |
| `gsc auth login` | Interactive read-only OAuth login (`--client-secrets`, `--no-browser`, `--port`, `--default-site`) |
| `gsc auth service-account` | Configure a Service Account (`--key-file`, `--copy`, `--default-site`) |
| `gsc auth status` | Local session state, paths, and active env overrides (no network call) |
| `gsc auth doctor` | End-to-end check: credentials, token refresh, and live `sites.list` latency |
| `gsc auth logout` | Delete saved credentials (`--revoke` revokes the token with Google; `--remove-client-secret` optional) |
| `gsc auth profiles` | List all configured local profiles |
| `gsc auth use <name>` | Switch the default profile |
| `gsc auth set-site <url>` | Save a default property for the profile (`--clear` to remove) |

### Read-only Search Console commands

Both English and Spanish command names work interchangeably:

| English | Spanish | API endpoint | Purpose |
| --- | --- | --- | --- |
| `sites` | `listar-propiedades` | `sites.list` | Accessible properties and permission levels |
| `site` | `obtener-propiedad` | `sites.get` | Single property details |
| `query` | `consultar` | `searchanalytics.query` | Search Analytics metrics (`--days`, `--dims`, `--filters`, `--fields`, `--limit`) |
| `compare` | `comparar` | `searchanalytics.query` ×2 | Period A vs B with deltas & `%` changes (`--days N [--yoy]` or explicit dates) |
| `inspect` | `inspeccionar` | `urlInspection.index.inspect` | Single URL or `--urls-file` batch (`--summary` recommended) |
| `sitemaps` | `listar-sitemaps` | `sitemaps.list` | Registered sitemaps (`--sitemap-index` optional) |
| `sitemap` | `obtener-sitemap` | `sitemaps.get` | Details for a single sitemap (`--feedpath`) |
| `export` | `exportar` | `searchanalytics.query` | Save results as `.csv`, `.xlsx`, or `both` |
| `skill` | `skill` | local | Print or write `SKILL.md` / `AGENTS.md` instructions (`--lang en\|es`) |

---

## Environment variables

| Variable | Description |
| --- | --- |
| `GSC_CONFIG_DIR` | Custom base directory for profiles, tokens, and cache |
| `GSC_PROFILE` | Active profile override |
| `GSC_DEFAULT_SITE` | Default property when `--site` is omitted |
| `GSC_SERVICE_ACCOUNT` | Path to a Service Account JSON key |
| `GSC_CLIENT_SECRETS` | Path to an OAuth `client_secret.json` |
| `GSC_TOKEN_FILE` | Path to an OAuth token file |
| `GSC_EXPORT_DIR` | Base directory for relative `gsc export` paths (default: current directory) |
| `GSC_TIMEOUT` | HTTP timeout in seconds (default: `60`) |
| `GSC_MAX_RETRIES` | Automatic retries on `429`/`5xx` responses (default: `3`) |

---

## Development

```bash
pip install -e ".[dev]"
pytest -v
```

## License

MIT — see [`LICENSE`](LICENSE).
