"""Read-only statement validation.

Every user-supplied statement must pass through here before it is executed.
This is the middle layer of the three-layer read-only boundary: the connection
layer (read-only transactions) and the result layer (row cap) are implemented
by each dialect, while this layer rejects statements that look like a SELECT
but are not.
"""

from __future__ import annotations

import re

DEFAULT_MAX_ROWS = 500

# Keywords that mark a write operation when they appear in "command position"
# (at the start of a statement, or right after `(` or `)`). Data-modifying
# CTEs such as `WITH x AS (DELETE ... RETURNING *)` can only appear there.
# Ordinary column names and aliases are unaffected: `update_flag` never
# matches because of the word boundary.
COMMAND_KEYWORDS = (
    "insert",
    "update",
    "delete",
    "drop",
    "truncate",
    "alter",
    "create",
    "grant",
    "revoke",
    "copy",
    "call",
    "execute",
    "do",
    "vacuum",
    "analyze",
    "reindex",
    "cluster",
    "lock",
    "merge",
)

# Only the most dangerous subset is checked after a comma. Commas also appear
# in SELECT lists, and words like `copy`, `comment` or `set` are plausible
# column names, so checking the full set there would cause false rejections.
COMMA_KEYWORDS = (
    "insert",
    "update",
    "delete",
    "merge",
    "truncate",
    "call",
    "execute",
)

# Entry points that reach the filesystem, the network, or the host OS.
FORBIDDEN_FUNCTIONS = (
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "lo_import",
    "lo_export",
    "dblink",
    "dblink_exec",
    "load_extension",
    "sys_exec",
    "sys_eval",
    "benchmark",
    "sleep",
    "pg_sleep",
    "waitfor",
)

# Clauses that write to the filesystem or export data outward.
FORBIDDEN_CLAUSES = (
    "into outfile",
    "into dumpfile",
    "into @",
    "load data",
    "load xml",
    "outfile",
    "dumpfile",
)

_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")
_IDENTIFIER_LITERAL = re.compile(r'"(?:[^"]|"")*"')
_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)

# A table name, quoted or bare, and optionally schema-qualified.
_IDENTIFIER_NAME = r'(?:"[^"]*"|`[^`]*`|[^\W\d][\w$]*)'


def _unquote(name: str) -> str:
    """Return an identifier with its quotes removed."""
    if len(name) >= 2 and name[0] == name[-1] and name[0] in '"`':
        return name[1:-1]
    return name


def _strip_literals_keep_identifiers(sql: str) -> str:
    """Remove comments and string literals but keep quoted identifiers.

    Table names are frequently quoted, and :func:`strip_noise` blanks them,
    so the reference extractor has to work on text that keeps the quotes.

    Args:
        sql: Raw SQL text.

    Returns:
        The SQL with comments removed and literal contents blanked.
    """
    text = _LINE_COMMENT.sub(" ", sql)
    text = _BLOCK_COMMENT.sub(" ", text)
    return _STRING_LITERAL.sub("''", text)


class UnsafeStatement(ValueError):
    """Raised when a statement fails read-only validation."""


def strip_noise(sql: str) -> str:
    """Strip comments and string literals, leaving only structural text.

    Args:
        sql: Raw SQL text.

    Returns:
        The SQL with comments removed and literal contents blanked, suitable
        for keyword matching. Quoted identifiers are blanked too, so this
        output must not be used when CTE names need to be recognised.
    """
    text = _LINE_COMMENT.sub(" ", sql)
    text = _BLOCK_COMMENT.sub(" ", text)
    text = _STRING_LITERAL.sub("''", text)
    text = _IDENTIFIER_LITERAL.sub('""', text)
    return text


def _top_level_keyword(text: str) -> str:
    """Return the first keyword of the outermost statement, lowercased."""
    match = re.search(r"[A-Za-z_]+", text)
    return match.group(0).lower() if match else ""


def has_top_level_limit(text: str) -> bool:
    """Report whether the outermost query carries its own LIMIT.

    Args:
        text: SQL text that has already been through :func:`strip_noise`.

    Returns:
        True if a LIMIT appears outside any parentheses. A LIMIT belonging to
        a subquery does not count.
    """
    depth = 0
    for match in re.finditer(r"\blimit\b|\(|\)", text, re.I):
        token = match.group(0).lower()
        if token == "(":
            depth += 1
        elif token == ")":
            depth = max(0, depth - 1)
        elif token == "limit" and depth == 0:
            return True
    return False


def split_statements(sql: str) -> list[str]:
    """Split SQL on top-level semicolons.

    Semicolons inside string literals or parentheses do not split.

    Args:
        sql: Raw SQL text, possibly containing several statements.

    Returns:
        The non-empty statements, in order.
    """
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_string = False
    i = 0
    text = _strip_comments_only(sql)
    while i < len(text):
        ch = text[i]
        if ch == "'":
            in_string = not in_string
            buf.append(ch)
        elif in_string:
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == ";" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _strip_comments_only(sql: str) -> str:
    """Remove comments but keep string literals intact.

    Splitting statements has to track quote pairing, so literals must survive.
    """
    text = _LINE_COMMENT.sub(" ", sql)
    return _BLOCK_COMMENT.sub(" ", text)


def find_referenced_tables(sql: str) -> list[str]:
    """Roughly extract the table names a statement references.

    Used to decide which table schemas to feed the model in optimize and
    explain mode. This is deliberately not a precise parser: it prefers
    over-matching (feeding slightly too much schema) over missing a table.

    Args:
        sql: Raw SQL text.

    Returns:
        Referenced table names in first-seen order, CTE names excluded.
        Quotes are stripped, so ``FROM "Orders"`` yields ``Orders``.
    """
    text = _strip_literals_keep_identifiers(sql)
    ctes = _cte_names(text)
    found: list[str] = []
    name = rf"(?:{_IDENTIFIER_NAME}\.)?{_IDENTIFIER_NAME}"
    patterns = (
        rf"\bfrom\s+({name})",
        rf"\bjoin\s+({name})",
        rf"\bupdate\s+({name})",
        rf"\binto\s+({name})",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            raw = match.group(1).strip()
            if raw.lower() in ("select", "lateral", "unnest", "values"):
                continue
            plain = ".".join(_unquote(part) for part in raw.split("."))
            if plain.lower() in ctes:
                continue
            if plain not in found:
                found.append(plain)
    return found


def ensure_limit(sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> str:
    """Append a row cap when the outermost query lacks one.

    Args:
        sql: A single statement.
        max_rows: The cap to append.

    Returns:
        The statement with a trailing ``LIMIT`` added if it had none.
    """
    text = sql.strip().rstrip(";").strip()
    if not text:
        return text
    if has_top_level_limit(strip_noise(text)):
        return text
    return f"{text}\nLIMIT {int(max_rows)}"


def _find_command_keywords(text: str) -> list[tuple[str, str]]:
    """Find forbidden keywords sitting in command position.

    Command position means: at the start of the statement, right after ``(``
    (inside a CTE or subquery body), right after ``)`` (where a CTE ends), or
    right after ``,``. Only the most dangerous subset is checked after a
    comma, so that a legitimate column list such as ``SELECT id, copy FROM t``
    is not mistaken for a write.

    Args:
        text: SQL text that has already been through :func:`strip_noise`.

    Returns:
        ``(keyword, position_label)`` pairs for each hit.
    """
    hits: list[tuple[str, str]] = []
    for word in COMMAND_KEYWORDS:
        for match in re.finditer(rf"\b{word}\b", text, re.I):
            position = _command_position(text, match.start())
            if position in ("inside CTE / subquery", "after CTE"):
                hits.append((match.group(0).lower(), position))
    for word in COMMA_KEYWORDS:
        for match in re.finditer(rf"\b{word}\b", text, re.I):
            if _command_position(text, match.start()) == "in CTE list":
                hits.append((match.group(0).lower(), "in CTE list"))
    return hits


def _skip_balanced_parens(text: str, index: int) -> int:
    """Return the index just past the ``)`` matching the ``(`` at ``index``.

    Parentheses inside string literals are ignored. Returns ``len(text)`` when
    the parentheses never balance.
    """
    depth = 0
    in_string = False
    while index < len(text):
        ch = text[index]
        if in_string:
            if ch == "'":
                in_string = False
        elif ch == "'":
            in_string = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return len(text)


# CTE names may be quoted identifiers; Chinese aliases are common in practice.
_CTE_NAME = r'(?:"[^"]*"|`[^`]*`|[^\W\d][\w$]*)'
_CTE_HEADER = re.compile(rf"({_CTE_NAME})\s*(\([^)]*\))?\s*as\s*", re.I)


def _skip_ctes(text: str) -> tuple[set[str], str]:
    """Return the CTE names of a leading WITH clause and the text after it.

    Args:
        text: SQL text that still contains its quotes — CTE names are often
            quoted aliases, and stripping them would hide the CTE.

    Returns:
        The lowercased CTE names and the remaining text.
    """
    names: set[str] = set()
    s = re.sub(r"^\s*with\b", "", text, flags=re.I).lstrip()
    if re.match(r"recursive\b", s, re.I):
        s = re.sub(r"^recursive\b", "", s, flags=re.I).lstrip()
    while True:
        match = _CTE_HEADER.match(s)
        if not match:
            break
        names.add(match.group(1).strip('"`').lower())
        index = match.end()
        if index >= len(s) or s[index] != "(":
            break
        s = s[_skip_balanced_parens(s, index):].lstrip()
        if s.startswith(","):
            s = s[1:].lstrip()
            continue
        break
    return names, s


def _cte_names(text: str) -> set[str]:
    """Return the lowercased names declared in a leading WITH clause.

    Args:
        text: SQL text that still contains its quotes — stripping them would
            make the CTE names unrecognisable.

    Returns:
        The declared CTE names, or an empty set when there is no WITH clause.
    """
    return _skip_ctes(text)[0]


def _first_keyword_after_ctes(text: str) -> str:
    """Return the main query's first keyword, skipping all CTE definitions.

    Args:
        text: SQL text that still contains its quotes — CTE names are often
            quoted aliases.

    Returns:
        The lowercased keyword, or an empty string if none is found.
    """
    _, s = _skip_ctes(text)
    match = re.match(r"[A-Za-z_]+", s)
    return match.group(0).lower() if match else ""


def _command_position(text: str, index: int) -> str | None:
    """Classify the keyword at ``index`` by what precedes it.

    Returns:
        A label describing the command position, or None when the keyword is
        not in one.
    """
    prefix = text[:index].rstrip()
    if not prefix:
        return "start of statement"
    last = prefix[-1]
    if last == "(":
        return "inside CTE / subquery"
    if last == ")":
        return "after CTE"
    if last == ",":
        return "in CTE list"
    return None


def check_readonly(sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> str:
    """Validate and normalise a single read-only statement.

    Args:
        sql: The raw statement as typed by the user.
        max_rows: Row cap to append when the statement has no top-level LIMIT.

    Returns:
        The statement safe to execute — callers must use this return value
        rather than the input, because a LIMIT may have been appended.

    Raises:
        UnsafeStatement: If the statement is empty, is not a single statement,
            does not start with SELECT / WITH / VALUES / TABLE, carries a
            write keyword in command position, calls a forbidden function, or
            uses a forbidden clause.
    """
    if not sql or not sql.strip():
        raise UnsafeStatement("SQL is empty.")

    statements = split_statements(sql)
    if not statements:
        raise UnsafeStatement("SQL is empty or contains only comments.")
    if len(statements) > 1:
        raise UnsafeStatement(
            f"Only a single statement is allowed, detected {len(statements)}. "
            "Write operations and multiple statements are always rejected."
        )

    statement = statements[0]
    text = strip_noise(statement).strip()
    if not text:
        raise UnsafeStatement("SQL is empty or contains only comments.")

    keyword = _top_level_keyword(text)
    if keyword not in ("select", "with", "values", "table"):
        raise UnsafeStatement(
            f"Only SELECT / WITH queries are allowed, statement starts with {keyword.upper()}."
        )

    if keyword == "with":
        # WITH must be followed by SELECT, otherwise it is a write such as
        # WITH ... INSERT/UPDATE. Use the quote-preserving text here — CTE
        # names are frequently quoted aliases.
        next_keyword = _first_keyword_after_ctes(_strip_comments_only(statement).strip())
        if next_keyword not in ("select", "values", "table"):
            raise UnsafeStatement(
                f"Only SELECT may follow a CTE, detected {next_keyword.upper() or 'unknown'}."
            )

    lowered = text.lower()
    for word, position in _find_command_keywords(text):
        raise UnsafeStatement(
            f"Forbidden keyword {word.upper()} detected (at {position})."
        )
    for fn in FORBIDDEN_FUNCTIONS:
        if re.search(rf"\b{re.escape(fn)}\s*\(", lowered):
            raise UnsafeStatement(f"Forbidden function {fn}() detected.")
    for clause in FORBIDDEN_CLAUSES:
        if clause in lowered:
            raise UnsafeStatement(f"Forbidden clause {clause.upper()} detected.")
    if re.search(r"\bfor\s+(update|share|no\s+key\s+update|key\s+share)\b", lowered):
        raise UnsafeStatement("FOR UPDATE / FOR SHARE locking clauses are not allowed.")
    if re.search(r"\binto\b", lowered) and not re.search(
        r"\binto\s+(outfile|dumpfile)\b", lowered
    ):
        raise UnsafeStatement("SELECT ... INTO is not allowed (it creates a new table).")

    return ensure_limit(statement, max_rows)
