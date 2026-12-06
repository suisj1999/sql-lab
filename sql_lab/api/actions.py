"""The model-backed actions.

Each action owns the one place where a model answer becomes a response
payload. The JSON endpoint and the streamed ``done`` event both call
:func:`ModelAction.finalize`, so the two cannot drift apart — that contract
used to be kept by copying the payload builder twice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from .. import prompts, safety
from ..llm import complete, extract_sql, stream_complete
from .errors import ApiError, error_body
from .target import Target, resolve_target


@dataclass(frozen=True)
class ActionContext:
    """Everything an action needs to talk to the model.

    Attributes:
        system: The system prompt.
        user: The assembled user message.
        selected: The tables whose columns go into the schema context.
        payload: The original request body.
    """

    system: str
    user: str
    selected: list[str]
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelAction:
    """One model-backed action: how to ask, and how to read the answer.

    Attributes:
        name: The action name, used as the key in :data:`ACTIONS`.
        prepare: Builds the prompt from the request. Raises
            :class:`ApiError` when the request is missing its input.
        finalize: Turns the model answer into the response payload.
    """

    name: str
    prepare: Callable[[dict[str, Any], Target], ActionContext]
    finalize: Callable[[str, ActionContext], dict[str, Any]]


def schema_context(target: Target, selected: list[str]) -> str:
    """Introspect the database and serialise the schema for the model.

    Args:
        target: The database the request is aimed at.
        selected: The tables the user ticked.

    Returns:
        The schema context string.
    """
    tables = target.dialect.introspect(target.connection, target.database)
    return prompts.build_schema_context(tables, selected)


def _prepare_generate(payload: dict[str, Any], target: Target) -> ActionContext:
    """Build the prompt for the generate action.

    Args:
        payload: The request body.
        target: The database the request is aimed at.

    Returns:
        The prompt context.

    Raises:
        ApiError: If the requirement is missing.
    """
    question = (payload.get("question") or "").strip()
    if not question:
        raise ApiError("Describe your business requirement first.",
                       400, code="bad_request")
    selected = list(payload.get("tables") or [])
    context = schema_context(target, selected)
    user = prompts.build_generate_user(
        question, context, target.connection.get("kind", ""), payload.get("notes") or "",
    )
    return ActionContext(prompts.GENERATE_SYSTEM, user, selected, payload)


def _prepare_optimize(payload: dict[str, Any], target: Target) -> ActionContext:
    """Build the prompt for the optimise action.

    Args:
        payload: The request body.
        target: The database the request is aimed at.

    Returns:
        The prompt context.

    Raises:
        ApiError: If the statement is missing.
    """
    sql = (payload.get("sql") or "").strip()
    if not sql:
        raise ApiError("Paste the SQL you want processed first.",
                       400, code="bad_request")
    selected = list(payload.get("tables") or safety.find_referenced_tables(sql))
    context = schema_context(target, selected)
    user = prompts.build_optimize_user(sql, context, target.connection.get("kind", ""))
    return ActionContext(prompts.OPTIMIZE_SYSTEM, user, selected, payload)


def _prepare_explain(payload: dict[str, Any], target: Target) -> ActionContext:
    """Build the prompt for the explain action.

    Args:
        payload: The request body.
        target: The database the request is aimed at.

    Returns:
        The prompt context.

    Raises:
        ApiError: If the statement is missing.
    """
    sql = (payload.get("sql") or "").strip()
    if not sql:
        raise ApiError("Paste the SQL you want processed first.",
                       400, code="bad_request")
    selected = list(payload.get("tables") or safety.find_referenced_tables(sql))
    context = schema_context(target, selected)
    user = prompts.build_explain_user(sql, context, target.connection.get("kind", ""))
    return ActionContext(prompts.EXPLAIN_SYSTEM, user, selected, payload)


def _finalize_generate(text: str, ctx: ActionContext) -> dict[str, Any]:
    """Turn the model's answer into the generate response.

    Args:
        text: The raw model answer.
        ctx: The prompt context.

    Returns:
        The response payload.

    Raises:
        ApiError: If the answer contains no parseable SQL.
    """
    text = text.strip()
    sql = extract_sql(text)
    if not sql:
        raise ApiError(
            "The model returned no parseable SQL. Rephrase and try again.",
            502, raw=text, code="no_sql",
        )
    return {"sql": sql, "raw": text, "used_tables": safety.find_referenced_tables(sql)}


def _finalize_optimize(text: str, ctx: ActionContext) -> dict[str, Any]:
    """Turn the model's answer into the optimise response.

    Args:
        text: The raw model answer.
        ctx: The prompt context.

    Returns:
        The response payload.
    """
    text = text.strip()
    rewritten = extract_sql(text)
    return {
        "report": text,
        "sql": rewritten or (ctx.payload.get("sql") or ""),
        "rewritten": bool(rewritten),
        "used_tables": ctx.selected,
    }


def _finalize_explain(text: str, ctx: ActionContext) -> dict[str, Any]:
    """Turn the model's answer into the explanation response.

    Args:
        text: The raw model answer.
        ctx: The prompt context.

    Returns:
        The response payload.
    """
    return {"report": text.strip()}


ACTIONS: dict[str, ModelAction] = {
    "generate": ModelAction("generate", _prepare_generate, _finalize_generate),
    "optimize": ModelAction("optimize", _prepare_optimize, _finalize_optimize),
    "explain": ModelAction("explain", _prepare_explain, _finalize_explain),
}


def run_action(action: ModelAction, payload: dict[str, Any]) -> dict[str, Any]:
    """Run one action end to end and return its response payload.

    This is the non-streaming path. It shares :func:`ModelAction.finalize`
    with the streaming path.

    Args:
        action: The action to run.
        payload: The request body.

    Returns:
        The response payload.

    Raises:
        ApiError: If the request is invalid or the model call fails.
    """
    ctx = action.prepare(payload, resolve_target(payload))
    text = complete(ctx.system, ctx.user)
    return action.finalize(text, ctx)


def stream_events(action: ModelAction,
                  payload: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield the frames of a streamed model action.

    Args:
        action: The action to run.
        payload: The request body.

    Yields:
        ``("delta", {"text": ...})`` for every streamed piece, then
        ``("done", payload)`` on success or ``("error", body)`` on failure.
    """
    try:
        ctx = action.prepare(payload, resolve_target(payload))
    except Exception as exc:  # noqa: BLE001 - the stream reports every failure
        yield "error", error_body(exc)
        return

    pieces: list[str] = []
    try:
        for piece in stream_complete(ctx.system, ctx.user):
            pieces.append(piece)
            yield "delta", {"text": piece}
    except (BrokenPipeError, ConnectionResetError):
        # The browser cancelled or closed the page; nothing to report.
        return
    except Exception as exc:  # noqa: BLE001
        body = error_body(exc)
        partial = "".join(pieces)
        if partial and "raw" not in body:
            body["raw"] = partial
        yield "error", body
        return

    try:
        yield "done", action.finalize("".join(pieces), ctx)
    except Exception as exc:  # noqa: BLE001
        yield "error", error_body(exc)
