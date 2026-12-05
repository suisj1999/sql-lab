# SQL Lab

A local, web-based SQL workbench: browse the schema of a real database on the
left, generate / optimise / explain SQL from business requirements in the
middle, and run it on the right.

- **Form factor**: an HTTP server on localhost; open `http://127.0.0.1:8787`
- **Dialects**: PostgreSQL, MySQL, SQLite
- **Model**: Anthropic-compatible protocol, defaulting to the local MiniMax
  gateway (`https://api.minimaxi.com/anthropic`)
- **Execution**: SQL can be run from the page, but it is **forced read-only**

## Running

```bash
cd ~/projects/sql-lab
uv sync
.venv/bin/python server.py            # defaults to 127.0.0.1:8787
.venv/bin/python server.py --port 9000
```

Dependencies (`pyproject.toml`): `anthropic`, `psycopg[binary]`, `pymysql`.
The frontend is plain HTML/CSS/JS with no build step.

## Configuration

Connections and settings live in `~/.config/sql-lab/` and are **not in the
repository**:

| File | Contents | Mode |
|---|---|---|
| `connections.json` | Database connections (including passwords) | 0600 |
| `settings.json` | Model, base_url, reasoning effort, max rows per run | 0600 |

On first launch a connection `pg_local` is seeded (local PostgreSQL database
`tax_ai`), with the password read from `DB_PASSWORD` in
`~/projects/Tax.ai/backend/.env`. If that cannot be read, fill it in from
"Manage connections" in the UI. MySQL and SQLite connections are added in the
same dialog; for SQLite, enter the path to the database file.

### The `.env` file

Model settings and the API key come from a `.env` file, which is read on every
call — editing it takes effect without restarting the server:

```bash
# ~/projects/sql-lab/.env
ANTHROPIC_BASE_URL=https://api.minimaxi.com/anthropic
ANTHROPIC_MODEL=MiniMax-M2.7-highspeed
ANTHROPIC_AUTH_TOKEN=sk-cp-...
```

Two locations are consulted, in this order:

1. `<project root>/.env` — the one shipped with the checkout (gitignored, keep
   it at mode 0600).
2. `~/.config/sql-lab/.env` — a machine-wide fallback.

`SQLLAB_ENV_FILE=/path/to/file` replaces both with a single file. The format is
`KEY=value`, one per line; `#` starts a comment, an optional `export` prefix is
accepted, and a value may be quoted (`A="two words"`) to keep its spaces.

A variable that appears in no `.env` file falls back to the process
environment, and then to the built-in default.

### Precedence

Each setting is resolved independently, highest priority first:

1. `settings.json` (`~/.config/sql-lab/`)
2. the `.env` files
3. the process environment
4. the built-in default

So `settings.json` can pin a value that overrides the `.env`, and the `.env`
overrides whatever the shell happens to export. Model configuration (the `llm`
section of `settings.json`):

```json
{
  "llm": {
    "base_url": "https://api.minimaxi.com/anthropic",
    "api_key_env": "ANTHROPIC_AUTH_TOKEN",
    "model": "MiniMax-M2.7-highspeed",
    "max_tokens": 8000,
    "reasoning_effort": "low"
  },
  "max_rows": 500
}
```

- The API key is read from the named variable (`api_key_env`, default
  `ANTHROPIC_AUTH_TOKEN`) in the `.env` files, then from the environment. The
  tool never writes it; the key only ends up on disk because you put it in
  `.env` yourself.
- `reasoning_effort` only has an effect on models that support
  `reasoning.effort`; if the model returns a 400 the request is retried once
  without the parameter. Switching to official Claude only needs a different
  `base_url` and key.
- Prefer a highspeed model such as `MiniMax-M2.7-highspeed` or
  `MiniMax-M2.5-highspeed`: `MiniMax-M3.1-Flash` spends most of its token
  budget on internal reasoning (measured at 30–60 seconds per call, sometimes
  with an empty response body).

## Read-only boundary

Three layers block writes, and the tool stays read-only even if any single
layer fails.

**1. Statement validation** (`sql_lab/safety.py`, pure functions, unit tested)

- After comments and string literals are stripped, the statement must begin
  with `SELECT` or `WITH`.
- `WITH` must be followed by `SELECT` (this rejects data-modifying CTEs such
  as `WITH x AS (DELETE ...)`).
- Multiple statements are rejected (anything after a top-level semicolon).
- Write keywords only count in "command position" (start of statement, after
  `(`, after `)`), so a legitimate column such as `SELECT id, copy FROM t` is
  not misjudged.
- `SELECT ... INTO`, `FOR UPDATE` / `FOR SHARE`, `INTO OUTFILE` and dangerous
  functions such as `pg_read_file` / `pg_sleep` / `dblink` are rejected.
- When there is no top-level `LIMIT`, `LIMIT 500` is appended automatically.

**2. Connection layer**

- PostgreSQL: `default_transaction_read_only = on` plus
  `statement_timeout = 15s` immediately after connecting.
- MySQL: `SET SESSION TRANSACTION READ ONLY` plus `MAX_EXECUTION_TIME = 15000`.
- SQLite: opened as `file:<path>?mode=ro`, so the driver rejects writes.

**3. Result layer**: at most 500 rows per run; anything beyond that is
truncated and flagged `truncated` in the UI.

## Request guards

The server holds database credentials, so it refuses requests that did not
come from the page it serves.

- **Host validation** — the `Host` header must name the server: `localhost`,
  a loopback address, or the address the server is bound to. A public DNS
  name is refused even when it resolves to this machine, which is what stops
  a rebound domain from reaching the API.
- **Cross-origin rejection** — a POST whose `Origin` names a different host,
  or that carries `Sec-Fetch-Site: cross-site`, is answered with 403. This
  blocks a hostile page from driving the API through the browser.
- **Response headers** — every response carries `Content-Security-Policy`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and
  `X-Frame-Options: DENY`. The server banner does not disclose the Python
  version.

A rebound host is rejected:

```bash
curl -s -H 'Host: evil.example.com' localhost:8787/api/connections
# {"error": "This server only answers requests addressed to it by name."}
```

A cross-origin POST is rejected:

```bash
curl -s -X POST localhost:8787/api/run \
  -H 'Origin: http://evil.example.com' \
  -d '{"conn_id":"pg_local","sql":"SELECT 1"}'
# {"error": "Cross-origin requests are not allowed."}
```

## Model context

Tables ticked in the left pane are given to the model with their full column
list; every other table is passed by name only. When many tables are ticked
the total expanded column text is capped (6000 characters by default, see
`prompts.MAX_DETAILED_CHARS`); tables past the cap are downgraded to name
only, so a single request does not become unusably slow.

## Interaction

Generate / optimise / explain all stream back over SSE: as the model produces
text the UI shows it, and SQL is written straight into the editor rather than
after a long wait.

Time to first token from the gateway varies a lot (seconds to over a minute),
so the status bar runs a stopwatch, and clicking the same button again cancels
the request in flight.

## Layout

```
sql-lab/
├── server.py            # entry point
├── sql_lab/
│   ├── config.py        # connection and settings persistence
│   ├── safety.py        # read-only statement validation (pure functions)
│   ├── llm.py           # Anthropic SDK calls, including streaming
│   ├── prompts.py       # the three prompt sets + schema serialisation
│   ├── api.py           # http.server routing + JSON API + SSE
│   └── dialects/        # postgres / mysql / sqlite
├── static/              # index.html / style.css / app.js
└── tests/               # read-only validation and request-guard unit tests
```

## Self-check

```bash
.venv/bin/python -m unittest discover -s tests
```

Walk the whole chain with curl:

```bash
curl -s localhost:8787/api/databases?conn_id=pg_local
curl -s -X POST localhost:8787/api/schema -d '{"conn_id":"pg_local","database":"tax_ai"}'
curl -s -X POST localhost:8787/api/generate/stream \
  -H 'Content-Type: application/json' \
  -d '{"conn_id":"pg_local","database":"tax_ai","question":"total output-invoice amount per company over the last 30 days","tables":["public.output_invoice","public.company"]}'
curl -s -X POST localhost:8787/api/run \
  -H 'Content-Type: application/json' \
  -d '{"conn_id":"pg_local","database":"tax_ai","sql":"SELECT 1"}'
```

Writes must be rejected:

```bash
curl -s -X POST localhost:8787/api/run \
  -H 'Content-Type: application/json' \
  -d '{"conn_id":"pg_local","database":"tax_ai","sql":"DELETE FROM output_invoice"}'
# {"error": "Only SELECT / WITH queries are allowed, statement starts with DELETE.", "code": "unsafe"}
```
