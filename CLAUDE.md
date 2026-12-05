# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A local, web-based SQL workbench: browse the schema of a real database in the left pane,
generate / optimise / explain SQL from business requirements in the middle, and run it
read-only on the right. Stdlib `http.server` plus plain HTML/CSS/JS (no build step),
single-user local tool, default `http://127.0.0.1:8787`.

`README.md` already documents usage, configuration fields and a curl walkthrough — read it
first. This file only records the architectural constraints and gotchas the README omits.

## Conventions

- **Language**: the project is English throughout — docstrings, comments, identifiers,
  prompts, UI copy and documentation. Keep it that way in new code.
- **Docstrings**: Google style. Sections are `Args:`, `Returns:`, `Raises:`, in that
  order, with a one-line summary ending in a period.
- Tests use stdlib `unittest`; method names are `test_<behaviour>` and use
  `assertEqual` / `assertIn` / `assertRaises` rather than bare asserts.

## Commands

```bash
uv sync
.venv/bin/python server.py [--host 127.0.0.1] [--port 8787]
.venv/bin/python -m unittest discover -s tests          # all tests
.venv/bin/python -m unittest tests.test_safety.CheckReadonly.test_x   # a single case
```

No linter, formatter or type checker is configured, and there is no git repository.
`.venv` is Python 3.14 (`requires-python >= 3.12`).

## Architecture

Request path: `server.py` → `sql_lab/api.py` (routing + SSE) → `config` (connections
and settings) + `dialects/*` (database access) + `prompts` (schema serialisation and
prompt assembly) + `llm` (model calls). `safety.py` is the one module factored out on
its own, because it is pure functions and unit tested.

**Three-layer read-only boundary — any single layer failing still leaves the tool
read-only.** Touching the execution path means all three layers have to be considered:
1. `safety.check_readonly()`: statement validation (pure, covered by
   `tests/test_safety.py`). It also **returns the normalised SQL** (with `LIMIT`
   appended), so callers must use the return value rather than their input.
2. `dialects/*.connect()`: PG `default_transaction_read_only=on` plus
   `statement_timeout=15s`; MySQL `SET SESSION TRANSACTION READ ONLY` plus
   `MAX_EXECUTION_TIME`; SQLite `file:<path>?mode=ro`.
3. `dialects/*.run()`: `fetchmany(max_rows + 1)` detects truncation; the extra rows are
   dropped and `truncated` is set.

**Dialect abstraction** (`dialects/base.py`): `connect` / `list_databases` /
`list_schemas` / `introspect` / `run` / `explain`, all producing `Table` / `Column` /
`QueryResult` dataclasses. When adding a dialect, `list_schemas` defaults to `[]` (only
PostgreSQL has a schema level).

**The streaming and non-streaming paths share `api._prepare_prompt()`**, which returns
`(system, user, selected_tables)`. Change the prompt assembly in that one place only;
the final `done` event of `/api/generate` and `/api/generate/stream` must stay
structurally identical, because the frontend parses both.

**Schema context reaches the model in two tiers** (`prompts.build_schema_context`):
ticked tables get their full column list, everything else gets table names only; when
the expanded text exceeds `prompts.MAX_DETAILED_CHARS` (6000) tables are downgraded to
name only. In optimise and explain mode nothing is ticked, so
`safety.find_referenced_tables()` extracts table names from the SQL — that extractor
deliberately over-matches rather than under-matches.

**Configuration is not in the repository**: connections (with passwords) and settings
are written to `~/.config/sql-lab/` with mode 0600. Passwords are never sent to the
frontend (`config.public_connections()` filters out `password`).

**Model settings and the API key come from a `.env` file**, not from the ambient shell
environment. `config._env_files()` returns the candidate files in priority order —
`<project root>/.env`, then `~/.config/sql-lab/.env` — and `SQLLAB_ENV_FILE` replaces
that list with a single file. `config._parse_env_file()` is a small parser (`KEY=value`,
`#` comments, optional `export` prefix, quoted values keep their spaces); an unquoted
value ends at an inline ` #` comment. `config.env_value()` reads the `.env` files
first and falls back to `os.environ`; `config.resolve_api_key()` wraps it for the key.
The files are re-read on every call, so edits apply without a restart.

**Each setting resolves independently**: `settings.json` → the `.env` files → the process
environment → the built-in default. `load_settings()` merges the `llm` mapping one level
deep, so a partial `settings.json` keeps the remaining defaults. The API key is never
*written* by the tool, but it does live on disk if you put it in `.env` yourself —
`.env` is gitignored and should stay at mode 0600. The variable name comes from
`settings.llm.api_key_env`, default `ANTHROPIC_AUTH_TOKEN`.

**Request guards sit in front of every route** (`api.Handler`): the `Host` header must
name this server (loopback name, loopback address, or the bound address — public DNS
names are refused so a rebound domain cannot reach the API), and a POST with a foreign
`Origin` or `Sec-Fetch-Site: cross-site` is refused. Every response carries a CSP,
`X-Content-Type-Options`, `Referrer-Policy` and `X-Frame-Options`; `version_string()` is
overridden so the banner does not disclose the Python version. The helpers
(`_split_host_port`, `_is_loopback`, `_host_allowed`) are pure and unit tested in
`tests/test_api.py`.

## Non-obvious gotchas

- **The `.env` files beat the shell environment.** `config.env_value()` looks in the
  `.env` files first and only falls back to `os.environ`, so an exported
  `ANTHROPIC_BASE_URL` in the shell does not override the project `.env`. This is
  deliberate — it lets a checkout pin its own gateway — but it surprises anyone who
  expects the usual "environment wins" order.
- **Streaming cannot use the SDK's `messages.stream()`**: the current gateway (the
  MiniMax Anthropic-compatible endpoint) does not support that wrapper and its
  `text_stream` is always empty. `llm.stream_complete()` calls
  `messages.create(stream=True)` and iterates `content_block_delta` events by hand.
- **Streaming errors surface only after the stream is entered**, so the retry has to
  wrap the entire `with client.messages.create(...)` block, not just the call.
- **`reasoning.effort` travels through `extra_body`** (the installed anthropic SDK has
  no `reasoning` field). When the model answers 400 the request is retried once
  without the parameter. Official Claude does not accept it at all.
- **An empty body** (the model spent the whole token budget on reasoning) raises
  `_NO_TEXT_MESSAGE`, which tells the user to switch to a highspeed model.
- **`llm.extract_sql()` takes the last non-empty code block** (models often show an
  example before the answer) and copes with both an unclosed fence and bare SQL.
- **Keyword matching in `safety` only applies in "command position"** (start of
  statement, after `(`, after `)`; after a comma only the most dangerous subset is
  checked), so `SELECT id, copy FROM t` is not flagged as a write. Preserve that
  invariant when extending `COMMAND_KEYWORDS` / `COMMA_KEYWORDS`.
- **`check_readonly` uses two different texts internally**: `strip_noise()` strips
  quotes and comments for keyword matching, but recognising CTE names (often quoted
  aliases) needs the quote-preserving `_strip_comments_only()` text, or the CTE is
  invisible.
- **`api.jsonable()`** converts Decimal / date / bytes into JSON-safe types — do not
  bypass it when adding fields to a result set.
- Static file serving has a directory-traversal guard (`STATIC_DIR.resolve() in
  target.parents`), and SSE responses carry `Connection: close` plus
  `X-Accel-Buffering: no`.
- **The handler runs HTTP/1.1** for keep-alive, so every response must carry an accurate
  `Content-Length`. The SSE response is the exception: it sets `Connection: close` and
  `self.close_connection = True` instead.
- **The CSP forbids inline styles and scripts**, so nothing may set a `style=""`
  attribute in markup or add an `onclick=` handler — write it in `style.css` or in
  `app.js`. `style.css` sets inline styles through the CSSOM, which CSP does not block.
- **The frontend keeps ARIA state in one place**: `selectTab()` in `app.js` is the only
  thing that writes `aria-selected` and the roving `tabindex` for a tablist. New tabs
  belong to a `role="tablist"` and must be wired through `wireTablist()`.

## Prompts are a contract

The system prompts in `prompts.py` specify an output format that both the backend and
the frontend parse: `extract_sql()` looks for a fenced ` ```sql ` block, and
`renderMarkdown()` in `static/app.js` turns a line of the form `**Heading**:` into a
sub-heading. Changing the prompt wording is fine; changing the fence syntax or the
heading shape breaks parsing on both sides.

The prompts are in English, but the model is still asked for readable business aliases,
and users may work in Chinese — `safety` deliberately supports non-ASCII CTE names, and
`tests/test_safety.py` keeps fixtures that exercise exactly that.
