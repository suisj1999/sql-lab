"""The route table.

Adding an endpoint is one entry here. The table is keyed by method and
path, so a request with the wrong method is an unknown endpoint — the same
answer the previous if-chain gave.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Callable

from .actions import ACTIONS, ModelAction, run_action
from .errors import ApiError
from .handlers import Request, get_health, get_plan, get_schema, get_settings
from .handlers import list_connections, list_databases, create_connection
from .handlers import delete_connection, put_settings, run_query

Handler = Callable[[Request], dict[str, Any]]


def _model_endpoint(action: ModelAction) -> Handler:
    """Build the non-streaming handler for a model action.

    Args:
        action: The action the endpoint runs.

    Returns:
        A handler that answers with the action's response payload.
    """
    def handler(request: Request) -> dict[str, Any]:
        return run_action(action, request.payload)
    return handler


ROUTES: dict[tuple[str, str], Handler] = {
    ("GET", "/api/connections"): list_connections,
    ("POST", "/api/connections"): create_connection,
    ("POST", "/api/connections/delete"): delete_connection,
    ("GET", "/api/settings"): get_settings,
    ("POST", "/api/settings"): put_settings,
    ("GET", "/api/databases"): list_databases,
    ("GET", "/api/health"): get_health,
    ("POST", "/api/schema"): get_schema,
    ("POST", "/api/run"): run_query,
    ("POST", "/api/plan"): get_plan,
    ("POST", "/api/generate"): _model_endpoint(ACTIONS["generate"]),
    ("POST", "/api/optimize"): _model_endpoint(ACTIONS["optimize"]),
    ("POST", "/api/explain"): _model_endpoint(ACTIONS["explain"]),
}

STREAM_ROUTES: dict[str, ModelAction] = {
    "/api/generate/stream": ACTIONS["generate"],
    "/api/optimize/stream": ACTIONS["optimize"],
    "/api/explain/stream": ACTIONS["explain"],
}


def handle_api(path: str, method: str, query: dict[str, list[str]],
               payload: dict[str, Any],
               started_at: float = 0.0) -> dict[str, Any]:
    """Dispatch a non-streaming API request.

    Args:
        path: The request path.
        method: The HTTP method.
        query: Parsed query string parameters.
        payload: The parsed JSON body.
        started_at: When the server started, for the uptime report.

    Returns:
        The JSON-serialisable response body.

    Raises:
        ApiError: For an unknown route, or whatever the handler raises.
    """
    handler = ROUTES.get((method, path))
    if handler is None:
        raise ApiError(f"Unknown endpoint: {method} {path}", 404, code="not_found")
    return handler(Request(method, path, query, payload, started_at))
