"""Fail-closed bearer token authentication for every route except ``GET``/``HEAD /health``."""

from __future__ import annotations

import hmac
import os
from collections.abc import Mapping

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

_UNAUTHORIZED_DETAIL = "Not authenticated"
_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}

# Routes reachable without a token (liveness only: no data, no DB, no secrets).
# Exact paths only -- never prefix-match (e.g. ``/health-foo`` stays protected).
PUBLIC_PATHS = frozenset({"/health", "/health/"})
# HEAD is allowed for liveness probes; every other method on PUBLIC_PATHS needs a token.
PUBLIC_METHODS = frozenset({"GET", "HEAD"})


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_UNAUTHORIZED_DETAIL,
        headers=dict(_UNAUTHORIZED_HEADERS),
    )


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": _UNAUTHORIZED_DETAIL},
        headers=dict(_UNAUTHORIZED_HEADERS),
    )


def is_public_request(method: str, path: str) -> bool:
    """Return True iff the request is ``GET``/``HEAD`` on ``/health`` (or ``/health/``).

    Exact, case-sensitive path match: ``/HEALTH``, ``//health`` etc. stay protected.
    """
    return method.upper() in PUBLIC_METHODS and path in PUBLIC_PATHS


def _extract_authorization(headers: Headers | Mapping[str, str]) -> str | None:
    if isinstance(headers, Headers):
        values = headers.getlist("authorization")
        return values[0] if len(values) == 1 else None
    return headers.get("Authorization") or headers.get("authorization")


def is_valid_bearer_token(authorization: str | None) -> bool:
    """Return True iff ``authorization`` matches ``Bearer <FITBIT_AIR_API_TOKEN>``.

    The expected token is read per call and an unset/blank token rejects
    everything (fail-closed).
    """
    expected = os.environ.get("FITBIT_AIR_API_TOKEN", "").strip()
    if not expected or not authorization:
        return False
    scheme, _, supplied = authorization.strip().partition(" ")
    supplied = supplied.strip()
    if scheme.lower() != "bearer" or not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def is_request_authorized(method: str, path: str, headers: Headers | Mapping[str, str]) -> bool:
    """Shared fail-closed check used by both middleware and ``require_bearer_token``."""
    if is_public_request(method, path):
        return True
    return is_valid_bearer_token(_extract_authorization(headers))


def require_bearer_token(request: Request) -> None:
    """FastAPI dependency: 401 unless ``Authorization: Bearer <FITBIT_AIR_API_TOKEN>``.

    Shares validation with :class:`BearerAuthMiddleware` so route-level and
    HTTP/ASGI middleware enforcement stay consistent. Only ``GET``/``HEAD`` on
    :data:`PUBLIC_PATHS` is exempt; an unset/blank token rejects everything.
    """
    if not is_request_authorized(
        request.scope.get("method", ""),
        request.scope.get("path", ""),
        request.headers,
    ):
        raise _unauthorized()


class BearerAuthMiddleware:
    """ASGI middleware enforcing fail-closed bearer auth before routing/redirects."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not is_request_authorized(
            scope.get("method", ""),
            scope.get("path", ""),
            Headers(scope=scope),
        ):
            await _unauthorized_response()(scope, receive, send)
            return
        await self.app(scope, receive, send)
