"""HTTP API for SQL Lab.

The package is split by responsibility:

``errors``      the error type and the shared error body
``guards``      the pure request guards
``responses``   writing JSON, static files and SSE frames
``target``      resolving the database a request is aimed at
``actions``     the model-backed actions and the streamed frames
``handlers``    one function per endpoint
``routes``      the route table
``server``      the request handler and the server entry point
"""

from .errors import ApiError, error_body, error_status
from .routes import ROUTES, STREAM_ROUTES, handle_api
from .server import Handler, serve

__all__ = [
    "ApiError",
    "Handler",
    "ROUTES",
    "STREAM_ROUTES",
    "error_body",
    "error_status",
    "handle_api",
    "serve",
]
