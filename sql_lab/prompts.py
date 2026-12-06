"""Prompts and schema serialisation.

Schema context reaches the model in two tiers:

  - Detailed tier: the tables the user ticked, with every column, type and
    key listed.
  - Overview tier: the remaining tables in the database, by name only. This
    keeps the token count down while still giving the model a feel for the
    whole database.
"""

from __future__ import annotations

from typing import Iterable

from .dialects.base import Table

DIALECT_NOTE = {
    "postgres": "PostgreSQL",
    "mysql": "MySQL 8.x",
    "sqlite": "SQLite 3",
}


def _column_line(column) -> str:
    """Render one column as a single aligned line for the model."""
    parts = [column.name.ljust(28), column.data_type.ljust(16)]
    if not column.nullable:
        parts.append("NOT NULL")
    if column.is_pk:
        parts.append("PK")
    if column.is_fk and column.fk_ref:
        parts.append(f"FK -> {column.fk_ref}")
    if column.comment:
        parts.append(f"-- {column.comment}")
    return "  ".join(parts).rstrip()


def serialize_tables(tables: Iterable[Table]) -> str:
    """Render table structures as text for the model, columns included.

    Args:
        tables: The tables to render.

    Returns:
        A block per table with its qualified name, estimated row count,
        comment, and one line per column.
    """
    lines: list[str] = []
    for table in tables:
        header = f"## {table.qualified}"
        if table.row_estimate:
            header += f"  (~{table.row_estimate} rows)"
        if table.comment:
            header += f"  -- {table.comment}"
        lines.append(header)
        for column in table.columns:
            lines.append(_column_line(column))
        lines.append("")
    return "\n".join(lines).strip()


MAX_DETAILED_CHARS = 6000


def build_schema_context(
    all_tables: list[Table],
    selected: list[str],
    max_chars: int = MAX_DETAILED_CHARS,
) -> str:
    """Assemble the schema context: full columns for selected tables, names for the rest.

    Ticking many tables and expanding every column makes the prompt large
    enough to be unusably slow, so the expanded total is capped. Tables past
    the cap are downgraded to name only.

    Args:
        all_tables: Every table in the database.
        selected: Qualified or bare names the user ticked. Matching is
            case-insensitive.
        max_chars: Budget for the fully expanded section.

    Returns:
        The schema context, ready to embed in a prompt.
    """
    selected_set = {s.lower() for s in selected}
    picked: list[Table] = []
    others: list[Table] = []
    for table in all_tables:
        if table.qualified.lower() in selected_set or table.name.lower() in selected_set:
            picked.append(table)
        else:
            others.append(table)

    detailed: list[Table] = []
    overflow: list[Table] = []
    used = 0
    for table in picked:
        block = len(serialize_tables([table]))
        if detailed and used + block > max_chars:
            overflow.append(table)
            continue
        detailed.append(table)
        used += block

    chunks: list[str] = []
    if detailed:
        chunks.append("### Tables relevant to the request (full columns)\n")
        chunks.append(serialize_tables(detailed))
    if overflow:
        chunks.append(
            "### Also ticked, but listed by name only\n"
            "(too many tables were ticked to expand every column; if you need "
            "the columns of one of these, say which table you mean and state "
            "the columns you are assuming)\n"
            + "\n".join(t.qualified for t in overflow)
        )
    if others:
        chunks.append("### Other tables in the database (names only, in case you need to switch)\n")
        chunks.append("\n".join(t.qualified for t in others))
    if not chunks:
        chunks.append(
            "(No tables are available. Ask the user to tick tables in the left "
            "pane or refresh the schema.)"
        )
    return "\n\n".join(chunks)


GENERATE_SYSTEM = """You are a senior data engineer translating business requirements into runnable SQL.

Hard rules:
1. Use only table and column names that actually exist in the schema below.
   **Never invent a table or column name.**
2. If the request needs a field the schema does not have, write the query
   against the closest available definition and state clearly under
   "Assumptions" what you substituted and why.
3. Output **one** SQL statement only (no multiple statements, no semicolon
   separators). It must be a SELECT or a WITH ... SELECT.
4. Do not write INSERT / UPDATE / DELETE / DDL, and do not write
   SELECT ... INTO.
5. Prefer CTEs (WITH) to break a complex definition into steps, and alias
   columns with readable business names.
6. Anything easy to get wrong — time ranges, amount definitions, tax
   inclusion, deduplication — must be spelled out under "Assumptions".
7. Do not add your own LIMIT (the tool appends one automatically) unless the
   user explicitly asked for a row count.

Follow this output format exactly, with no extra preamble:

```sql
<single SQL statement>
```

**Tables used**:
- schema.table — one line on what it is used for

**Assumptions**:
- one bullet per definition choice you made; write "None" if there are none.
"""


OPTIMIZE_SYSTEM = """You are a database performance engineer reviewing and rewriting SQL.

Hard rules:
1. Use only table and column names that actually exist in the schema below.
   Do not invent any.
2. Preserve the **business semantics** of the original query: the same
   filters, the same aggregation, the same meaning of the output. If you
   believe the original SQL is semantically wrong, say so under
   "Semantic changes" and give your corrected version.
3. Output **one** rewritten SQL statement (SELECT or WITH ... SELECT), with
   no semicolon separators.
4. List the problems in the original SQL one by one, most impactful first:
   full table scans, missing indexes, N+1, repeated subqueries, implicit type
   conversions, functions wrapped around indexed columns, cartesian products,
   missing sort keys, over-fetching columns, and so on.
5. If the original SQL is already reasonable against this schema, say
   "No rewrite needed" explicitly and explain why.

Follow this output format exactly:

**Diagnosis**:
1. [severity: high/medium/low] what the problem is — which table and column
   it involves — how to fix it

**Rewritten SQL**:

```sql
<single SQL statement>
```

**What changed**:
- one bullet per change, and why it is faster.

**Semantic changes**:
- state honestly anything that no longer matches; write "None" if nothing does.
"""


EXPLAIN_SYSTEM = """You are a database engineer explaining a piece of SQL clearly.

Hard rules:
1. Use only table and column names that actually exist in the schema below.
   Do not invent any.
2. Explain in plain English what this SQL does: which tables it reads, how
   they are joined, what the filters are, what the aggregation means, and
   what each column of the result represents.
3. Call out anything easy to misread — a missing join condition producing a
   cartesian product, time-range boundaries, inconsistent amount units, an
   unfiltered soft-delete flag.
4. Do not rewrite the SQL. Only explain it.

Follow this output format exactly:

**What this SQL does**:
- one paragraph summary

**Step by step**:
1. fragment — meaning

**Result columns**:
- column — meaning and unit

**Watch out for**:
- one bullet per caveat; write "None" if there are none.
"""


def build_generate_user(
    question: str,
    schema_context: str,
    dialect: str,
    notes: str = "",
) -> str:
    """Build the user message for SQL generation.

    Args:
        question: The business requirement as typed by the user.
        schema_context: Output of :func:`build_schema_context`.
        dialect: The connection kind, used to look up a dialect description.
        notes: Optional extra definition notes from the user.

    Returns:
        The user message.
    """
    parts = [
        f"SQL dialect: {DIALECT_NOTE.get(dialect, dialect)}",
        "",
        "Database schema:",
        schema_context,
        "",
        f"Business requirement: {question.strip()}",
    ]
    if notes.strip():
        parts += ["", f"Additional notes: {notes.strip()}"]
    return "\n".join(parts)


def build_sql_user(
    sql: str,
    schema_context: str,
    dialect: str,
    label: str,
) -> str:
    """Build the user message for a task that works on an existing statement.

    Optimise and explain differ only in what they ask the model to do, so the
    message shape is assembled once.

    Args:
        sql: The statement the task is about.
        schema_context: Output of :func:`build_schema_context`.
        dialect: The connection kind.
        label: The line introducing the statement, e.g. ``"SQL to review:"``.

    Returns:
        The user message.
    """
    return "\n".join([
        f"SQL dialect: {DIALECT_NOTE.get(dialect, dialect)}",
        "",
        "Database schema:",
        schema_context,
        "",
        label,
        "```sql",
        sql.strip(),
        "```",
    ])


def build_optimize_user(
    sql: str,
    schema_context: str,
    dialect: str,
) -> str:
    """Build the user message for SQL optimisation.

    Args:
        sql: The statement to review.
        schema_context: Output of :func:`build_schema_context`.
        dialect: The connection kind.

    Returns:
        The user message.
    """
    return build_sql_user(sql, schema_context, dialect, "SQL to review:")


def build_explain_user(
    sql: str,
    schema_context: str,
    dialect: str,
) -> str:
    """Build the user message for SQL explanation.

    Args:
        sql: The statement to explain.
        schema_context: Output of :func:`build_schema_context`.
        dialect: The connection kind.

    Returns:
        The user message.
    """
    return build_sql_user(sql, schema_context, dialect, "SQL to explain:")
