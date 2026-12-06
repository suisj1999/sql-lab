"""Error types shared by the API layer.

Every failure that reaches the client is turned into a body by
:func:`error_body`, so the JSON endpoints and the SSE streams report the
same thing for the same failure.
"""

from __future__ import annotations

from typing import Any

from .. import safety
from ..llm import LLMError


class ApiError(Exception):
    """An error to report to the client with a specific status.

    Attributes:
        message: The text shown to the user.
        status: The HTTP status a JSON endpoint answers with.
        raw: The model output that led to the error, when there is one.
        code: A short machine-readable tag, for example ``not_found``.
    """

    def __init__(self, message: str, status: int = 400, raw: str | None = None,
                 code: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.raw = raw
        self.code = code


def error_body(exc: Exception) -> dict[str, Any]:
    """Build the response body for a failed request.

    Args:
        exc: The exception that ended the request.

    Returns:
        A JSON-serialisable body with an ``error`` message and a ``code``
        tag, plus the raw model output when there is one worth showing.
    """
    if isinstance(exc, ApiError):
        body: dict[str, Any] = {"error": exc.message, "code": exc.code or "error"}
        if exc.raw:
            body["raw"] = exc.raw
        return body
    if isinstance(exc, safety.UnsafeStatement):
        return {"error": str(exc), "code": "unsafe"}
    if isinstance(exc, LLMError):
        return {"error": str(exc), "code": "llm"}
    return {"error": f"{type(exc).__name__}: {exc}", "code": "internal"}


def error_status(exc: Exception) -> int:
    """Return the HTTP status for a failed request.

    Args:
        exc: The exception that ended the request.

    Returns:
        The status a JSON endpoint answers with. An SSE stream always
        answers 200 and reports the failure as an ``error`` event instead.
    """
    if isinstance(exc, ApiError):
        return exc.status
    if isinstance(exc, safety.UnsafeStatement):
        return 400
    if isinstance(exc, LLMError):
        return 502
    return 500
