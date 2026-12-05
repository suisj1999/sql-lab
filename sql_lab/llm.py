"""LLM invocation.

Speaks the Anthropic-compatible protocol. The default configuration points at
the gateway in this machine's environment (currently MiniMax's
Anthropic-compatible endpoint); switching to api.anthropic.com only requires
changing ``base_url`` and the key.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import anthropic

from .config import load_settings, resolve_api_key


class LLMError(RuntimeError):
    """Raised when an LLM call fails."""


# Some models (M3.1-Flash) spend their whole token budget on internal
# reasoning and return no visible text.
_NO_TEXT_MESSAGE = (
    "The model returned only reasoning content and no text, which usually "
    "means max_tokens was consumed by thinking. Switching to a faster model "
    "(for example MiniMax-M2.7-highspeed) generally resolves this."
)


def llm_status() -> dict[str, Any]:
    """Return the model status shown in the frontend top bar.

    Returns:
        A mapping with the configured ``model`` and ``base_url``, plus a
        ``configured`` flag that is true only when the API key is present in
        the environment.
    """
    settings = load_settings()
    llm = settings["llm"]
    key = resolve_api_key(llm.get("api_key_env", "ANTHROPIC_AUTH_TOKEN"))
    return {
        "model": llm.get("model"),
        "base_url": llm.get("base_url"),
        "configured": bool(key),
    }


def _client() -> anthropic.Anthropic:
    """Build a client for non-streaming calls.

    Returns:
        A configured Anthropic client.

    Raises:
        LLMError: If the API key environment variable is unset.
    """
    settings = load_settings()
    llm = settings["llm"]
    api_key = resolve_api_key(llm.get("api_key_env", "ANTHROPIC_AUTH_TOKEN"))
    if not api_key:
        raise LLMError(
            f"No API key found. Set {llm.get('api_key_env')} in the .env file "
            f"or the environment, or point the settings at another source."
        )
    return anthropic.Anthropic(
        api_key=api_key,
        base_url=llm.get("base_url"),
        timeout=120.0,
        max_retries=2,
    )


def _effort_kwargs(llm: dict[str, Any]) -> dict[str, Any]:
    """Build the reasoning-effort request fragment.

    MiniMax's M3.1 uses adaptive thinking, where a lower effort noticeably
    shortens the wait. Official Claude does not accept the parameter and is
    retried without it after a 400. The installed anthropic SDK has no
    ``reasoning`` field yet, so it has to travel through ``extra_body``.

    Args:
        llm: The ``llm`` section of the settings.

    Returns:
        Keyword arguments to merge into the request, empty when no effort is
        configured.
    """
    effort = str(llm.get("reasoning_effort") or "").strip()
    return {"extra_body": {"reasoning": {"effort": effort}}} if effort else {}


def _request(client: anthropic.Anthropic, llm: dict[str, Any], **kwargs):
    """Issue a request, retrying once without reasoning effort on a 400.

    Args:
        client: The Anthropic client.
        llm: The ``llm`` section of the settings.
        **kwargs: Remaining arguments for ``messages.create``.

    Returns:
        The message response.
    """
    try:
        return client.messages.create(**_effort_kwargs(llm), **kwargs)
    except anthropic.BadRequestError:
        if not _effort_kwargs(llm):
            raise
        return client.messages.create(**kwargs)


def complete(system: str, user: str) -> str:
    """Run one turn and return the plain text response.

    Args:
        system: The system prompt.
        user: The user message.

    Returns:
        The concatenated text blocks of the response.

    Raises:
        LLMError: If the API call fails or the response contains no text.
    """
    settings = load_settings()
    llm = settings["llm"]
    try:
        response = _request(
            _client(), llm,
            model=llm.get("model"),
            max_tokens=int(llm.get("max_tokens", 8000)),
            system=system,
            messages=[{"role": "user", "content": user}],
        )
    except anthropic.APIError as exc:
        raise LLMError(f"Model call failed: {exc}") from exc
    parts = [
        block.text for block in response.content
        if getattr(block, "type", None) == "text"
    ]
    text = "\n".join(parts).strip()
    if not text:
        raise LLMError(_NO_TEXT_MESSAGE)
    return text


def stream_complete(system: str, user: str) -> Iterator[str]:
    """Stream one turn, yielding text as it arrives.

    This has to iterate the raw events of ``messages.create(stream=True)``
    manually: the gateway does not support the SDK's ``messages.stream()``
    helper, whose ``text_stream`` comes back permanently empty.

    Args:
        system: The system prompt.
        user: The user message.

    Yields:
        Text deltas in order.

    Raises:
        LLMError: If the API call fails or the stream produces no text.
    """
    settings = load_settings()
    llm = settings["llm"]
    api_key = resolve_api_key(llm.get("api_key_env", "ANTHROPIC_AUTH_TOKEN"))
    if not api_key:
        raise LLMError(
            f"No API key found. Set {llm.get('api_key_env')} in the .env file "
            f"or the environment, or point the settings at another source."
        )
    client = anthropic.Anthropic(
        api_key=api_key,
        base_url=llm.get("base_url"),
        timeout=180.0,
        max_retries=1,
    )
    kwargs = dict(
        model=llm.get("model"),
        max_tokens=int(llm.get("max_tokens", 8000)),
        system=system,
        messages=[{"role": "user", "content": user}],
        stream=True,
    )
    # Streaming errors surface only once the stream is entered, so the retry
    # has to wrap the whole `with` block rather than just the call.
    produced = False
    for extra in ([_effort_kwargs(llm), {}] if _effort_kwargs(llm) else [{}]):
        try:
            with client.messages.create(**extra, **kwargs) as stream:
                for event in stream:
                    if getattr(event, "type", None) != "content_block_delta":
                        continue
                    text = getattr(getattr(event, "delta", None), "text", None)
                    if text:
                        produced = True
                        yield text
            if produced:
                return
            break
        except anthropic.BadRequestError:
            if extra:
                continue
            raise
        except anthropic.APIError as exc:
            raise LLMError(f"Model call failed: {exc}") from exc

    raise LLMError(_NO_TEXT_MESSAGE)


_FENCE = re.compile(r"```[A-Za-z]*\s*\n?([\s\S]*?)```")
_OPEN_FENCE = re.compile(r"```[A-Za-z]*\s*\n([\s\S]*)$")


def extract_sql(text: str) -> str:
    """Pull the SQL out of a model response.

    Handles the two ways models deviate from the requested format: they
    sometimes emit no code fence at all, and they sometimes leave a fence
    unclosed.

    Args:
        text: The raw model response.

    Returns:
        The SQL, or an empty string when none could be found.
    """
    matches = [m for m in _FENCE.findall(text) if m.strip()]
    if matches:
        # Take the last non-empty block: models sometimes show an example
        # before the final answer.
        return matches[-1].strip()

    open_fence = _OPEN_FENCE.search(text)
    if open_fence:
        candidate = open_fence.group(1).strip()
        if candidate:
            return candidate

    lines = text.strip().splitlines()
    for index, line in enumerate(lines):
        if re.match(r"^(select|with|values)\b", line.strip(), re.I):
            return "\n".join(lines[index:]).strip()
    return ""
