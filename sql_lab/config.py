"""Configuration and connection management.

Connection credentials (including passwords) are persisted only to
``~/.config/sql-lab/connections.json`` with mode 0600 and never enter the
repository. Model settings live in a ``.env`` file, which is read at call
time so editing it takes effect without a restart.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.path.expanduser("~/.config/sql-lab"))
CONNECTIONS_FILE = CONFIG_DIR / "connections.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_SETTINGS: dict[str, Any] = {
    "llm": {
        "base_url": "https://api.anthropic.com",
        "api_key_env": "ANTHROPIC_AUTH_TOKEN",
        "model": "claude-sonnet-4-6",
        "max_tokens": 8000,
        # Reasoning effort: some models (e.g. MiniMax-M3.1) accept low/minimal
        # and respond noticeably faster. Models that reject the parameter get
        # retried once without it after a 400.
        "reasoning_effort": "low",
    },
    "max_rows": 500,
}


def _ensure_dir() -> None:
    """Create the config directory with owner-only permissions."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        CONFIG_DIR.chmod(stat.S_IRWXU)
    except OSError:
        pass


def _read_json(path: Path, default: Any) -> Any:
    """Read a JSON file, falling back to ``default`` when absent or malformed."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    """Write JSON to ``path`` and clamp its mode to 0600."""
    _ensure_dir()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


# ── .env files ────────────────────────────────────────────────────


def _env_files() -> list[Path]:
    """Return the ``.env`` files to read, highest priority first.

    ``SQLLAB_ENV_FILE`` selects a single file and replaces the list. Without
    it the project's own ``.env`` is read first and the one in the config
    directory second.

    Returns:
        The candidate paths, in priority order.
    """
    override = os.environ.get("SQLLAB_ENV_FILE")
    if override:
        return [Path(os.path.expanduser(override))]
    return [PROJECT_ROOT / ".env", CONFIG_DIR / ".env"]


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse one ``.env`` file.

    Handles ``KEY=value``, an optional ``export`` prefix, ``#`` comments and
    single or double quoted values. An unquoted value ends at an inline
    comment.

    Args:
        path: The file to read.

    Returns:
        The variables defined in the file; empty when it does not exist.
    """
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def _env_values() -> dict[str, str]:
    """Return the variables from every ``.env`` file, merged by priority.

    Returns:
        The merged mapping; earlier files win over later ones.
    """
    merged: dict[str, str] = {}
    for path in _env_files():
        for key, value in _parse_env_file(path).items():
            merged.setdefault(key, value)
    return merged


def env_value(name: str, default: str | None = None) -> str | None:
    """Look up a variable, preferring the ``.env`` files.

    The ``.env`` files win over the inherited process environment, so a
    project can pin a value without the ambient shell overriding it. The
    files are re-read on every call, so edits apply without a restart.

    Args:
        name: The variable name.
        default: Returned when the variable is defined nowhere.

    Returns:
        The variable value, or ``default``.
    """
    value = _env_values().get(name)
    if value is None:
        value = os.environ.get(name)
    return default if value is None else value


def resolve_api_key(api_key_env: str) -> str:
    """Return the API key held in the named variable.

    Args:
        api_key_env: The name of the variable holding the key.

    Returns:
        The key, or an empty string when it is not set.
    """
    return env_value(api_key_env, "") or ""


def load_settings() -> dict[str, Any]:
    """Load settings merged over the defaults.

    The model settings resolve in this order: ``settings.json``, then the
    ``.env`` files, then the process environment, then the built-in default.
    The nested ``llm`` mapping is merged one level deep so a partial
    override keeps the remaining defaults.

    Returns:
        The effective settings.
    """
    settings = _read_json(SETTINGS_FILE, {})
    merged = {**DEFAULT_SETTINGS, **settings}

    defaults_llm = dict(DEFAULT_SETTINGS["llm"])
    defaults_llm["base_url"] = env_value("ANTHROPIC_BASE_URL", defaults_llm["base_url"])
    defaults_llm["model"] = env_value("ANTHROPIC_MODEL", defaults_llm["model"])
    merged["llm"] = {**defaults_llm, **settings.get("llm", {})}
    return merged


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Persist settings and return the merged result.

    Args:
        settings: The full settings mapping to write to disk.

    Returns:
        The settings as reloaded through :func:`load_settings`.
    """
    _write_json(SETTINGS_FILE, settings)
    return load_settings()


def load_connections() -> list[dict[str, Any]]:
    """Return all stored connections, passwords included."""
    return _read_json(CONNECTIONS_FILE, [])


def save_connections(connections: list[dict[str, Any]]) -> None:
    """Overwrite the stored connection list."""
    _write_json(CONNECTIONS_FILE, connections)


def public_connections() -> list[dict[str, Any]]:
    """Return connections with the ``password`` field stripped, for the frontend."""
    return [
        {k: v for k, v in conn.items() if k != "password"}
        for conn in load_connections()
    ]


def get_connection(conn_id: str) -> dict[str, Any]:
    """Look up a single connection by id.

    Args:
        conn_id: The connection identifier.

    Returns:
        The full connection mapping, password included.

    Raises:
        KeyError: If no connection with that id is stored. The API layer turns
            this into a 404.
    """
    for conn in load_connections():
        if conn.get("id") == conn_id:
            return conn
    raise KeyError(f"Connection not found: {conn_id}")


def upsert_connection(conn: dict[str, Any]) -> dict[str, Any]:
    """Insert or update a connection.

    An edit that omits the password keeps the previously stored one, so the
    frontend can round-trip the password-free representation it receives from
    :func:`public_connections`.

    Args:
        conn: The connection mapping to store. An ``id`` is generated when
            absent.

    Returns:
        The stored connection with the password stripped.
    """
    connections = load_connections()
    payload = dict(conn)
    payload.setdefault("id", f"conn_{len(connections) + 1}_{abs(hash(conn.get('name', ''))) % 10000}")
    if not payload.get("password"):
        for existing in connections:
            if existing.get("id") == payload["id"]:
                payload["password"] = existing.get("password", "")
                break
    for index, existing in enumerate(connections):
        if existing.get("id") == payload["id"]:
            connections[index] = payload
            break
    else:
        connections.append(payload)
    save_connections(connections)
    return {k: v for k, v in payload.items() if k != "password"}


def delete_connection(conn_id: str) -> None:
    """Remove the connection with the given id, if it exists."""
    connections = [c for c in load_connections() if c.get("id") != conn_id]
    save_connections(connections)


def ensure_default_connection() -> None:
    """Seed a local PostgreSQL connection on first run.

    The password is read from ``DB_PASSWORD`` in
    ``~/projects/Tax.ai/backend/.env`` — the same database already in use on
    this machine. When it cannot be read the password is left empty for the
    user to fill in from the connection manager.
    """
    connections = load_connections()
    if connections:
        return
    password = _read_tax_ai_password()
    connections.append(
        {
            "id": "pg_local",
            "name": "Local PostgreSQL (tax_ai)",
            "kind": "postgres",
            "host": "localhost",
            "port": 5432,
            "user": "tax_ai",
            "password": password,
            "database": "tax_ai",
        }
    )
    save_connections(connections)


def _read_tax_ai_password() -> str:
    """Return ``DB_PASSWORD`` from the sibling Tax.ai project, or an empty string."""
    env_path = Path(os.path.expanduser("~/projects/Tax.ai/backend/.env"))
    if not env_path.exists():
        return ""
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("DB_PASSWORD="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        return ""
    return ""
