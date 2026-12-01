"""Google OAuth 2.0 (GCP Testing mode) for Google Health API v4.

Provides configuration from environment variables, an outside-repo token store
(atomic writes, ``0o600``), automatic access-token refresh with clear 7-day
Testing-mode expiry errors, and the FastAPI ``/auth/google/*`` router.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, RedirectResponse

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"

DEFAULT_REDIRECT_URI = "http://127.0.0.1:8000/auth/google/callback"
DEFAULT_TOKEN_PATH = "~/.config/fitbit-air/google_tokens.json"
DEFAULT_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
    "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
)

STATE_TTL = timedelta(minutes=10)
MAX_PENDING_STATES = 16
ACCESS_TOKEN_EXPIRY_MARGIN = timedelta(seconds=60)
DEFAULT_EXPIRES_IN_S = 3600

REAUTH_INSTRUCTIONS = (
    "Re-authorize by starting the API (uv run uvicorn fitbit_air.api:app) and opening "
    "http://127.0.0.1:8000/auth/google/start in a browser."
)
TESTING_MODE_EXPIRY_NOTE = (
    "Google OAuth apps in GCP Testing mode issue refresh tokens that expire after 7 days."
)
CONNECTED_MESSAGE = (
    "Google Health connected. In GCP Testing mode tokens expire after 7 days; "
    "re-visit /auth/google/start weekly."
)
NOT_CONFIGURED_DETAIL = (
    "Google OAuth is not configured: set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET."
)


# --- Errors ------------------------------------------------------------------------


class GoogleAuthError(RuntimeError):
    """Base class for Google OAuth failures that require user action."""


class GoogleAuthRequiredError(GoogleAuthError):
    """No usable token file (missing, corrupt, or lacking a refresh token)."""


class GoogleTokenExpiredError(GoogleAuthError):
    """Refresh token expired/revoked (``invalid_grant``) or API kept returning 401."""


class GoogleOAuthServerError(RuntimeError):
    """Google's token endpoint failed transiently (5xx); not an auth problem."""


# --- Configuration -------------------------------------------------------------------


def _env(name: str) -> str | None:
    return os.environ.get(name) or None


def get_client_id() -> str | None:
    return _env("GOOGLE_OAUTH_CLIENT_ID")


def get_client_secret() -> str | None:
    return _env("GOOGLE_OAUTH_CLIENT_SECRET")


def get_redirect_uri() -> str:
    return _env("GOOGLE_OAUTH_REDIRECT_URI") or DEFAULT_REDIRECT_URI


def get_scopes() -> tuple[str, ...]:
    override = _env("FITBIT_AIR_GOOGLE_SCOPES")
    if override:
        scopes = tuple(s for s in override.split() if s)
        if scopes:
            return scopes
    return DEFAULT_SCOPES


def resolve_token_path(token_path: Path | str | None = None) -> Path:
    """Explicit path, else ``$FITBIT_AIR_GOOGLE_TOKEN_PATH``, else the default (``~`` expanded)."""
    raw = str(token_path) if token_path else (_env("FITBIT_AIR_GOOGLE_TOKEN_PATH") or DEFAULT_TOKEN_PATH)
    return Path(raw).expanduser()


def _utcnow() -> datetime:
    return datetime.now(UTC)


# --- Token store -------------------------------------------------------------------------


def load_tokens(token_path: Path | str | None = None) -> dict[str, Any]:
    """Read the token JSON; raise :class:`GoogleAuthRequiredError` if unusable."""
    path = resolve_token_path(token_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise GoogleAuthRequiredError(
            f"Google Health is not authorized yet: no token file at {path}. {REAUTH_INSTRUCTIONS}"
        ) from exc
    except (OSError, ValueError) as exc:
        raise GoogleAuthRequiredError(
            f"Google token file at {path} is unreadable or corrupt. {REAUTH_INSTRUCTIONS}"
        ) from exc
    if not isinstance(data, dict) or not data.get("refresh_token"):
        raise GoogleAuthRequiredError(
            f"Google token file at {path} has no refresh_token. {REAUTH_INSTRUCTIONS}"
        )
    return data


def _try_load_existing(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_tokens(token_path: Path | str | None, data: Mapping[str, Any]) -> Path:
    """Atomically write tokens: temp file in same dir -> chmod 0o600 -> os.replace."""
    path = resolve_token_path(token_path)
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)
        os.chmod(parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(data), fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    return path


def _parse_expires_at(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _expires_in(payload: Mapping[str, Any]) -> int:
    try:
        return int(payload.get("expires_in", DEFAULT_EXPIRES_IN_S))
    except (TypeError, ValueError):
        return DEFAULT_EXPIRES_IN_S


def _google_error(response: httpx.Response) -> tuple[str | None, str | None]:
    try:
        body = response.json()
    except ValueError:
        return None, None
    if not isinstance(body, dict):
        return None, None
    error = body.get("error")
    if isinstance(error, dict):  # Google API-style envelope
        return str(error.get("status") or error.get("code") or ""), error.get("message")
    return (str(error) if error else None), body.get("error_description")


# --- Refresh -------------------------------------------------------------------------------


def _require_client_credentials() -> tuple[str, str]:
    client_id, client_secret = get_client_id(), get_client_secret()
    if not client_id or not client_secret:
        raise GoogleAuthError(NOT_CONFIGURED_DETAIL)
    return client_id, client_secret


def refresh_access_token(
    tokens: dict[str, Any], *, token_path: Path | str | None = None, http_client: httpx.Client
) -> dict[str, Any]:
    """Exchange the stored refresh token for a new access token and persist it."""
    client_id, client_secret = _require_client_credentials()
    response = http_client.post(
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_id,
            "client_secret": client_secret,
        },
    )
    if response.status_code >= 500:
        raise GoogleOAuthServerError(
            f"Google token endpoint returned HTTP {response.status_code}; try again later."
        )
    if response.status_code != 200:
        error, _description = _google_error(response)
        if response.status_code == 400 and error == "invalid_grant":
            raise GoogleTokenExpiredError(
                "Google refresh token has expired or was revoked (invalid_grant). "
                f"{TESTING_MODE_EXPIRY_NOTE} {REAUTH_INSTRUCTIONS}"
            )
        raise GoogleAuthError(
            f"Google token refresh failed (HTTP {response.status_code}, error={error or 'unknown'}). "
            f"{REAUTH_INSTRUCTIONS}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise GoogleAuthError("Google token refresh returned invalid JSON.") from exc
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise GoogleAuthError("Google token refresh response did not include an access_token.")
    now = _utcnow()
    updated = dict(tokens)
    updated["access_token"] = payload["access_token"]
    updated["token_type"] = payload.get("token_type", updated.get("token_type", "Bearer"))
    if payload.get("scope"):
        updated["scope"] = payload["scope"]
    if payload.get("refresh_token"):  # rotated
        updated["refresh_token"] = payload["refresh_token"]
    updated["expires_at"] = (now + timedelta(seconds=_expires_in(payload))).isoformat()
    updated["obtained_at"] = now.isoformat()
    save_tokens(token_path, updated)
    return updated


def ensure_valid_access_token(
    *,
    token_path: Path | str | None = None,
    http_client: httpx.Client | None = None,
    force_refresh: bool = False,
) -> str:
    """Return a non-expired access token, refreshing (and persisting) if needed."""
    tokens = load_tokens(token_path)
    expires_at = _parse_expires_at(tokens.get("expires_at"))
    if (
        not force_refresh
        and tokens.get("access_token")
        and expires_at is not None
        and expires_at > _utcnow() + ACCESS_TOKEN_EXPIRY_MARGIN
    ):
        return str(tokens["access_token"])

    if http_client is not None:
        return str(refresh_access_token(tokens, token_path=token_path, http_client=http_client)["access_token"])
    with httpx.Client(timeout=20.0) as client:
        return str(refresh_access_token(tokens, token_path=token_path, http_client=client)["access_token"])


# --- CSRF state ----------------------------------------------------------------------------

_pending_states: dict[str, datetime] = {}
_states_lock = threading.Lock()


def _prune_states(now: datetime) -> None:
    for key in [k for k, exp in _pending_states.items() if exp <= now]:
        del _pending_states[key]
    while len(_pending_states) >= MAX_PENDING_STATES:
        oldest = min(_pending_states, key=_pending_states.__getitem__)
        del _pending_states[oldest]


def _new_state() -> str:
    state = secrets.token_urlsafe(32)
    now = _utcnow()
    with _states_lock:
        _prune_states(now)
        _pending_states[state] = now + STATE_TTL
    return state


def _consume_state(state: str | None) -> bool:
    if not state:
        return False
    with _states_lock:
        expires = _pending_states.pop(state, None)
    return expires is not None and expires > _utcnow()


def build_authorization_url(state: str) -> str:
    client_id = get_client_id()
    params = {
        "client_id": client_id or "",
        "redirect_uri": get_redirect_uri(),
        "response_type": "code",
        "scope": " ".join(get_scopes()),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{AUTHORIZATION_URL}?{urlencode(params)}"


# --- FastAPI router ---------------------------------------------------------------------------

router = APIRouter(prefix="/auth/google", tags=["google-auth"])


def get_oauth_http_client() -> Iterator[httpx.Client]:
    """Injectable HTTP client for the token exchange (tests override with MockTransport)."""
    with httpx.Client(timeout=20.0) as client:
        yield client


def _error(status_code: int, detail: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"status": "error", **extra, "detail": detail})


@router.get("/start")
def google_auth_start() -> Any:
    if not get_client_id() or not get_client_secret():
        return JSONResponse(status_code=503, content={"detail": NOT_CONFIGURED_DETAIL})
    return RedirectResponse(build_authorization_url(_new_state()), status_code=302)


@router.get("/callback")
def google_auth_callback(
    http_client: Annotated[httpx.Client, Depends(get_oauth_http_client)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> JSONResponse:
    if error:
        detail = f"Google authorization failed: {error_description or error}."
        if error == "access_denied":
            detail += " Permissions were not granted; re-visit /auth/google/start to try again."
        return _error(400, detail, error=error)
    if not _consume_state(state):
        return _error(400, "Invalid or expired OAuth state; re-visit /auth/google/start.")
    if not code:
        return _error(400, "Missing authorization code; re-visit /auth/google/start.")
    client_id, client_secret = get_client_id(), get_client_secret()
    if not client_id or not client_secret:
        return JSONResponse(status_code=503, content={"detail": NOT_CONFIGURED_DETAIL})

    try:
        response = http_client.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": get_redirect_uri(),
                "grant_type": "authorization_code",
            },
        )
    except httpx.HTTPError:
        return _error(502, "Could not reach Google's token endpoint; try again.")
    if response.status_code != 200:
        google_error, _ = _google_error(response)
        return _error(
            502,
            f"Google token exchange failed (HTTP {response.status_code}, "
            f"error={google_error or 'unknown'}).",
        )
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not payload.get("access_token"):
        return _error(502, "Google token exchange returned no access_token.")

    token_path = resolve_token_path()
    refresh_token = payload.get("refresh_token")
    if not refresh_token:
        refresh_token = (_try_load_existing(token_path) or {}).get("refresh_token")
    if not refresh_token:
        return _error(
            502,
            "Google did not grant a refresh token. Remove Fitbit Air's access at "
            "https://myaccount.google.com/permissions and re-visit /auth/google/start.",
        )

    requested = get_scopes()
    granted_raw = payload.get("scope")
    granted = granted_raw.split() if isinstance(granted_raw, str) else list(requested)
    missing = [s for s in requested if s not in granted]

    now = _utcnow()
    expires_at = (now + timedelta(seconds=_expires_in(payload))).isoformat()
    save_tokens(
        token_path,
        {
            "access_token": payload["access_token"],
            "refresh_token": refresh_token,
            "token_type": payload.get("token_type", "Bearer"),
            "scope": " ".join(granted),
            "expires_at": expires_at,
            "obtained_at": now.isoformat(),
        },
    )
    return JSONResponse(
        status_code=200,
        content={
            "status": "ok",
            "message": CONNECTED_MESSAGE,
            "scopes": granted,
            "missing_scopes": missing,
            "expires_at": expires_at,
        },
    )
