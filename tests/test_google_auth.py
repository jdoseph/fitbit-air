"""Offline tests for Google OAuth 2.0 routes, token store, and refresh (AC-3, AC-4)."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from fitbit_air import google_auth
from fitbit_air.api import app

CLIENT_ID = "test-client-id.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret-shhh"


@pytest.fixture(autouse=True)
def _clean_oauth_env_and_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate OAuth env vars, token path, pending CSRF states, and FastAPI overrides."""
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.delenv("GOOGLE_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.delenv("FITBIT_AIR_GOOGLE_SCOPES", raising=False)
    monkeypatch.setenv("FITBIT_AIR_GOOGLE_TOKEN_PATH", str(tmp_path / "oauth" / "google_tokens.json"))
    with google_auth._states_lock:
        google_auth._pending_states.clear()
    yield
    app.dependency_overrides.pop(google_auth.get_oauth_http_client, None)
    with google_auth._states_lock:
        google_auth._pending_states.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _override_oauth_client(handler) -> list[httpx.Request]:
    captured: list[httpx.Request] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    def _dep():
        with httpx.Client(transport=httpx.MockTransport(transport_handler)) as hc:
            yield hc

    app.dependency_overrides[google_auth.get_oauth_http_client] = _dep
    return captured


def _start_and_get_state(client: TestClient) -> tuple[str, dict[str, list[str]]]:
    resp = client.get("/auth/google/start", follow_redirects=False)
    assert resp.status_code == 302
    parsed = urlparse(resp.headers["location"])
    params = parse_qs(parsed.query)
    return params["state"][0], params


# --- GET /auth/google/start --------------------------------------------------------------


def test_auth_start_redirects_with_minimum_scopes_and_offline_consent(client: TestClient) -> None:
    resp = client.get("/auth/google/start", follow_redirects=False)
    assert resp.status_code == 302
    parsed = urlparse(resp.headers["location"])
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == google_auth.AUTHORIZATION_URL
    params = parse_qs(parsed.query)
    assert params["client_id"] == [CLIENT_ID]
    assert params["redirect_uri"] == [google_auth.DEFAULT_REDIRECT_URI]
    assert params["response_type"] == ["code"]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    assert len(params["state"][0]) >= 32

    scopes = params["scope"][0].split()
    assert tuple(scopes) == google_auth.DEFAULT_SCOPES
    assert len(scopes) == 3
    for forbidden in (".writeonly", ".irn.", ".ecg.", ".location.", ".nutrition.", ".mindfulness."):
        assert all(forbidden not in s for s in scopes)


def test_auth_start_honors_optional_env_overrides_and_treats_empty_as_unset(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "https://mac.tailnet.ts.net/auth/google/callback")
    monkeypatch.setenv("FITBIT_AIR_GOOGLE_SCOPES", "https://www.googleapis.com/auth/googlehealth.sleep.readonly")
    _, params = _start_and_get_state(client)
    assert params["redirect_uri"] == ["https://mac.tailnet.ts.net/auth/google/callback"]
    assert params["scope"] == ["https://www.googleapis.com/auth/googlehealth.sleep.readonly"]

    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "")
    monkeypatch.setenv("FITBIT_AIR_GOOGLE_SCOPES", "")
    _, params = _start_and_get_state(client)
    assert params["redirect_uri"] == [google_auth.DEFAULT_REDIRECT_URI]
    assert tuple(params["scope"][0].split()) == google_auth.DEFAULT_SCOPES


@pytest.mark.parametrize(
    ("cid", "secret"),
    [
        (None, CLIENT_SECRET),
        (CLIENT_ID, None),
        ("", CLIENT_SECRET),
        (CLIENT_ID, ""),
    ],
)
def test_auth_start_503_when_client_env_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, cid: str | None, secret: str | None
) -> None:
    if cid is None:
        monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    else:
        monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", cid)
    if secret is None:
        monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    else:
        monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", secret)

    resp = client.get("/auth/google/start", follow_redirects=False)
    assert resp.status_code == 503
    assert "GOOGLE_OAUTH_CLIENT_ID" in resp.json()["detail"]
    assert "GOOGLE_OAUTH_CLIENT_SECRET" in resp.json()["detail"]


def test_pending_states_capped_at_max_and_prunes_expired(client: TestClient) -> None:
    with google_auth._states_lock:
        google_auth._pending_states["stale-state"] = datetime.now(UTC) - timedelta(seconds=1)
    states = [_start_and_get_state(client)[0] for _ in range(google_auth.MAX_PENDING_STATES + 4)]
    with google_auth._states_lock:
        assert "stale-state" not in google_auth._pending_states
        assert len(google_auth._pending_states) == google_auth.MAX_PENDING_STATES
        assert states[0] not in google_auth._pending_states
        assert states[-1] in google_auth._pending_states


# --- GET /auth/google/callback -----------------------------------------------------------


def test_auth_callback_exchanges_code_writes_0600_tokens_and_hides_secrets(
    client: TestClient, tmp_path: Path
) -> None:
    state, _ = _start_and_get_state(client)
    access_tok = "ya29.secret-access-token"
    refresh_tok = "1//secret-refresh-token"
    captured = _override_oauth_client(
        lambda req: httpx.Response(
            200,
            json={
                "access_token": access_tok,
                "refresh_token": refresh_tok,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": " ".join(google_auth.DEFAULT_SCOPES),
            },
        )
    )

    resp = client.get("/auth/google/callback", params={"code": "auth-code-123", "state": state})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "7 days" in body["message"]
    assert "/auth/google/start" in body["message"]
    assert tuple(body["scopes"]) == google_auth.DEFAULT_SCOPES
    assert body["missing_scopes"] == []
    assert body["expires_at"]
    # Never leak tokens or client secret in HTTP response.
    raw_text = resp.text
    for secret in (access_tok, refresh_tok, CLIENT_SECRET):
        assert secret not in raw_text

    # Verify form-encoded token exchange request.
    assert len(captured) == 1
    req = captured[0]
    assert req.method == "POST"
    assert str(req.url) == google_auth.TOKEN_URL
    form = parse_qs(req.content.decode("utf-8"))
    assert form == {
        "code": ["auth-code-123"],
        "client_id": [CLIENT_ID],
        "client_secret": [CLIENT_SECRET],
        "redirect_uri": [google_auth.DEFAULT_REDIRECT_URI],
        "grant_type": ["authorization_code"],
    }

    # Verify token file permissions (0o600), parent dir (0o700), and JSON structure.
    token_path = tmp_path / "oauth" / "google_tokens.json"
    assert token_path.exists()
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_path.parent.stat().st_mode) == 0o700
    saved = json.loads(token_path.read_text(encoding="utf-8"))
    assert saved["access_token"] == access_tok
    assert saved["refresh_token"] == refresh_tok
    assert saved["token_type"] == "Bearer"
    assert saved["scope"] == " ".join(google_auth.DEFAULT_SCOPES)
    assert datetime.fromisoformat(saved["expires_at"]) > datetime.fromisoformat(saved["obtained_at"])

    # Replaying the exact same state is rejected (single-use CSRF protection).
    replay = client.get("/auth/google/callback", params={"code": "auth-code-123", "state": state})
    assert replay.status_code == 400
    assert replay.json()["status"] == "error"


def test_auth_callback_rejects_invalid_expired_state_missing_code_and_access_denied(
    client: TestClient,
) -> None:
    _override_oauth_client(lambda req: pytest.fail("token endpoint must not be called"))

    denied = client.get(
        "/auth/google/callback",
        params={"error": "access_denied", "error_description": "User declined"},
    )
    assert denied.status_code == 400
    assert denied.json()["status"] == "error"
    assert denied.json()["error"] == "access_denied"
    assert "User declined" in denied.json()["detail"]

    bad_state = client.get("/auth/google/callback", params={"code": "abc", "state": "bogus"})
    assert bad_state.status_code == 400

    with google_auth._states_lock:
        google_auth._pending_states["expired-state"] = datetime.now(UTC) - timedelta(seconds=5)
    expired = client.get("/auth/google/callback", params={"code": "abc", "state": "expired-state"})
    assert expired.status_code == 400

    valid_state, _ = _start_and_get_state(client)
    no_code = client.get("/auth/google/callback", params={"state": valid_state})
    assert no_code.status_code == 400


def test_auth_callback_preserves_existing_refresh_token_or_errors_if_none(
    client: TestClient, tmp_path: Path
) -> None:
    _override_oauth_client(
        lambda req: httpx.Response(
            200,
            json={"access_token": "ya29.new-access", "token_type": "Bearer", "expires_in": 3600},
        )
    )
    # Without existing refresh_token -> 502.
    state1, _ = _start_and_get_state(client)
    resp1 = client.get("/auth/google/callback", params={"code": "c1", "state": state1})
    assert resp1.status_code == 502

    # With existing stored refresh_token -> preserved on re-auth.
    token_path = tmp_path / "oauth" / "google_tokens.json"
    google_auth.save_tokens(token_path, {"refresh_token": "1//existing-refresh"})
    state2, _ = _start_and_get_state(client)
    resp2 = client.get("/auth/google/callback", params={"code": "c2", "state": state2})
    assert resp2.status_code == 200
    saved = json.loads(token_path.read_text(encoding="utf-8"))
    assert saved["refresh_token"] == "1//existing-refresh"
    assert saved["access_token"] == "ya29.new-access"


def test_auth_callback_reports_partial_and_empty_granted_scopes(client: TestClient) -> None:
    granted_one = google_auth.DEFAULT_SCOPES[0]
    _override_oauth_client(
        lambda req: httpx.Response(
            200,
            json={
                "access_token": "ya29.partial",
                "refresh_token": "1//partial",
                "expires_in": 3600,
                "scope": granted_one,
            },
        )
    )
    state, _ = _start_and_get_state(client)
    resp = client.get("/auth/google/callback", params={"code": "c1", "state": state})
    assert resp.status_code == 200
    assert resp.json()["scopes"] == [granted_one]
    assert resp.json()["missing_scopes"] == list(google_auth.DEFAULT_SCOPES[1:])

    _override_oauth_client(
        lambda req: httpx.Response(
            200,
            json={
                "access_token": "ya29.empty",
                "refresh_token": "1//empty",
                "expires_in": 3600,
                "scope": "",
            },
        )
    )
    state2, _ = _start_and_get_state(client)
    resp2 = client.get("/auth/google/callback", params={"code": "c2", "state": state2})
    assert resp2.status_code == 200
    assert resp2.json()["scopes"] == []
    assert resp2.json()["missing_scopes"] == list(google_auth.DEFAULT_SCOPES)


def test_auth_callback_502_on_token_endpoint_failure_without_leaking_secret(
    client: TestClient,
) -> None:
    _override_oauth_client(
        lambda req: httpx.Response(
            400, json={"error": "invalid_grant", "error_description": f"bad {CLIENT_SECRET}"}
        )
    )
    state, _ = _start_and_get_state(client)
    resp = client.get("/auth/google/callback", params={"code": "bad", "state": state})
    assert resp.status_code == 502
    assert CLIENT_SECRET not in resp.text
    assert "invalid_grant" in resp.json()["detail"]


# --- Token refresh & expiry --------------------------------------------------------------


def test_ensure_valid_access_token_missing_or_corrupt_raises_auth_required(tmp_path: Path) -> None:
    missing = tmp_path / "missing_tokens.json"
    with pytest.raises(google_auth.GoogleAuthRequiredError) as exc_info:
        google_auth.ensure_valid_access_token(token_path=missing)
    assert str(missing) in str(exc_info.value)
    assert "/auth/google/start" in str(exc_info.value)

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    with pytest.raises(google_auth.GoogleAuthRequiredError):
        google_auth.ensure_valid_access_token(token_path=corrupt)

    no_refresh = tmp_path / "no_refresh.json"
    no_refresh.write_text(json.dumps({"access_token": "ya29.only"}), encoding="utf-8")
    with pytest.raises(google_auth.GoogleAuthRequiredError):
        google_auth.ensure_valid_access_token(token_path=no_refresh)


def test_ensure_valid_access_token_uses_cached_token_when_fresh(tmp_path: Path) -> None:
    token_path = tmp_path / "tokens.json"
    google_auth.save_tokens(
        token_path,
        {
            "access_token": "ya29.still-fresh",
            "refresh_token": "1//refresh",
            "expires_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
        },
    )
    http = httpx.Client(transport=httpx.MockTransport(lambda req: pytest.fail("should not refresh")))
    with http:
        tok = google_auth.ensure_valid_access_token(token_path=token_path, http_client=http)
    assert tok == "ya29.still-fresh"


def test_ensure_valid_access_token_refreshes_expired_and_persists_0600(tmp_path: Path) -> None:
    token_path = tmp_path / "tokens.json"
    google_auth.save_tokens(
        token_path,
        {
            "access_token": "ya29.expired",
            "refresh_token": "1//old-refresh",
            "token_type": "Bearer",
            "scope": " ".join(google_auth.DEFAULT_SCOPES),
            "expires_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            "obtained_at": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
        },
    )
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "access_token": "ya29.refreshed",
                "refresh_token": "1//rotated-refresh",
                "expires_in": 3600,
                "token_type": "Bearer",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        tok = google_auth.ensure_valid_access_token(token_path=token_path, http_client=http)

    assert tok == "ya29.refreshed"
    assert len(captured) == 1
    assert str(captured[0].url) == google_auth.TOKEN_URL
    form = parse_qs(captured[0].content.decode("utf-8"))
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == ["1//old-refresh"]

    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    saved = json.loads(token_path.read_text(encoding="utf-8"))
    assert saved["access_token"] == "ya29.refreshed"
    assert saved["refresh_token"] == "1//rotated-refresh"
    assert datetime.fromisoformat(saved["expires_at"]) > datetime.now(UTC) + timedelta(minutes=50)


def test_ensure_valid_access_token_invalid_grant_raises_token_expired(tmp_path: Path) -> None:
    token_path = tmp_path / "tokens.json"
    google_auth.save_tokens(
        token_path,
        {
            "access_token": "ya29.old",
            "refresh_token": "1//expired-7d",
            "expires_at": (datetime.now(UTC) - timedelta(days=8)).isoformat(),
        },
    )
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            400,
            json={
                "error": "invalid_grant",
                "error_description": "Token has been expired or revoked.",
            },
        )
    )
    with httpx.Client(transport=transport) as http:
        with pytest.raises(google_auth.GoogleTokenExpiredError) as exc_info:
            google_auth.ensure_valid_access_token(token_path=token_path, http_client=http)

    msg = str(exc_info.value)
    assert "7 days" in msg
    assert "Testing mode" in msg
    assert "/auth/google/start" in msg


def test_ensure_valid_access_token_500_raises_server_error_not_auth_error(tmp_path: Path) -> None:
    token_path = tmp_path / "tokens.json"
    google_auth.save_tokens(
        token_path,
        {
            "access_token": "ya29.old",
            "refresh_token": "1//valid",
            "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        },
    )
    transport = httpx.MockTransport(lambda req: httpx.Response(503, text="Service Unavailable"))
    with httpx.Client(transport=transport) as http:
        with pytest.raises(google_auth.GoogleOAuthServerError):
            google_auth.ensure_valid_access_token(token_path=token_path, http_client=http)
