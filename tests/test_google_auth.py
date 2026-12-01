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
API_TOKEN = "test-api-token-slice-04"


@pytest.fixture(autouse=True)
def _clean_oauth_env_and_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate OAuth env vars, API token, token path, and FastAPI overrides."""
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", API_TOKEN)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.delenv("GOOGLE_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.delenv("FITBIT_AIR_GOOGLE_SCOPES", raising=False)
    monkeypatch.setenv("FITBIT_AIR_GOOGLE_TOKEN_PATH", str(tmp_path / "oauth" / "google_tokens.json"))
    yield
    app.dependency_overrides.pop(google_auth.get_oauth_http_client, None)


@pytest.fixture
def client() -> TestClient:
    """Same pattern as tests/test_api.py: every request carries the Slice 3 API token."""
    return TestClient(app, headers={"Authorization": f"Bearer {API_TOKEN}"})


@pytest.fixture
def browser() -> TestClient:
    """A browser: no Authorization header, keeps cookies between requests."""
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


def test_auth_start_sets_signed_httponly_lax_state_cookie_bound_to_state(client: TestClient) -> None:
    resp = client.get("/auth/google/start", follow_redirects=False)
    assert resp.status_code == 302
    state = parse_qs(urlparse(resp.headers["location"]).query)["state"][0]
    set_cookie = resp.headers["set-cookie"]
    assert set_cookie.startswith(f"{google_auth.STATE_COOKIE_NAME}=")
    lowered = set_cookie.lower()
    assert "httponly" in lowered
    assert "samesite=lax" in lowered
    assert "path=/auth/google" in lowered
    assert "secure" not in lowered  # plain-http loopback; Secure is set only for https requests
    cookie_value = client.cookies.get(google_auth.STATE_COOKIE_NAME)
    assert cookie_value.split(".")[0] == state
    assert google_auth.verify_state_cookie(cookie_value, state)
    # The API token is never placed in the Google redirect URL or the cookie.
    assert API_TOKEN not in resp.headers["location"]
    assert API_TOKEN not in cookie_value

    https = TestClient(app, base_url="https://testserver", headers={"Authorization": f"Bearer {API_TOKEN}"})
    secure_resp = https.get("/auth/google/start", follow_redirects=False)
    assert "secure" in secure_resp.headers["set-cookie"].lower()


def test_auth_start_requires_api_token(browser: TestClient) -> None:
    # No credentials on GET: a local token form, never a redirect, cookie, or state.
    form = browser.get("/auth/google/start", follow_redirects=False)
    assert form.status_code == 200
    assert form.headers["content-type"].startswith("text/html")
    assert 'name="api_token"' in form.text
    assert 'method="post"' in form.text
    assert "set-cookie" not in form.headers
    assert "accounts.google.com" not in form.text

    wrong_bearer = browser.get(
        "/auth/google/start", headers={"Authorization": "Bearer wrong"}, follow_redirects=False
    )
    assert wrong_bearer.status_code == 401

    for kwargs in (
        {},
        {"data": {"api_token": "wrong"}},
        {"data": {"api_token": ""}},
        {"json": {"api_token": "wrong"}},
        {"json": {"api_token": API_TOKEN}},  # only a form field or Bearer header is accepted
        {"headers": {"Authorization": "Bearer wrong"}},
    ):
        resp = browser.post("/auth/google/start", follow_redirects=False, **kwargs)
        assert resp.status_code == 401, kwargs
        assert "set-cookie" not in resp.headers
        assert "location" not in resp.headers
    assert browser.cookies.get(google_auth.STATE_COOKIE_NAME) is None


def test_auth_start_fails_closed_when_api_token_unset(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "")
    resp = browser.post("/auth/google/start", data={"api_token": ""}, follow_redirects=False)
    assert resp.status_code == 401
    resp = browser.get("/auth/google/start", headers={"Authorization": "Bearer "}, follow_redirects=False)
    assert resp.status_code == 401


def test_only_exact_google_auth_paths_bypass_bearer_middleware(browser: TestClient) -> None:
    for method, path in (
        ("GET", "/auth/google/other"),
        ("GET", "/auth/google"),
        ("POST", "/auth/google/callback"),
        ("PUT", "/auth/google/start"),
        ("GET", "/auth/google/callbackx"),
        ("GET", "/AUTH/google/callback"),
    ):
        assert browser.request(method, path).status_code == 401, (method, path)


def test_browser_form_post_then_callback_writes_tokens(browser: TestClient, tmp_path: Path) -> None:
    _override_oauth_client(
        lambda req: httpx.Response(
            200,
            json={
                "access_token": "ya29.browser",
                "refresh_token": "1//browser",
                "expires_in": 3600,
                "scope": " ".join(google_auth.DEFAULT_SCOPES),
            },
        )
    )
    resp = browser.post("/auth/google/start", data={"api_token": API_TOKEN}, follow_redirects=False)
    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith(google_auth.AUTHORIZATION_URL)
    assert API_TOKEN not in location
    state = parse_qs(urlparse(location).query)["state"][0]

    cb = browser.get("/auth/google/callback", params={"code": "c-browser", "state": state})
    assert cb.status_code == 200
    saved = json.loads((tmp_path / "oauth" / "google_tokens.json").read_text(encoding="utf-8"))
    assert saved["refresh_token"] == "1//browser"
    # The cookie is cleared after use.
    assert browser.cookies.get(google_auth.STATE_COOKIE_NAME) is None


def test_callback_without_matching_cookie_is_rejected_and_keeps_existing_tokens(
    client: TestClient, tmp_path: Path
) -> None:
    """Account-swap / login-CSRF: a valid-looking code+state without the starter's cookie."""
    token_path = tmp_path / "oauth" / "google_tokens.json"
    google_auth.save_tokens(token_path, {"access_token": "ya29.owner", "refresh_token": "1//owner"})
    before = token_path.read_bytes()
    _override_oauth_client(lambda req: pytest.fail("token endpoint must not be called"))

    # A genuine state minted for the owner's browser...
    state, _ = _start_and_get_state(client)
    owner_cookie = client.cookies.get(google_auth.STATE_COOKIE_NAME)

    # ...replayed from a different browser with no cookie.
    stranger = TestClient(app)
    resp = stranger.get("/auth/google/callback", params={"code": "attacker-code", "state": state})
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"

    # A cookie for a different state (e.g. the attacker's own flow).
    other_state, _ = _start_and_get_state(client)
    assert other_state != state
    stranger.cookies.set(google_auth.STATE_COOKIE_NAME, client.cookies.get(google_auth.STATE_COOKIE_NAME))
    resp = stranger.get("/auth/google/callback", params={"code": "attacker-code", "state": state})
    assert resp.status_code == 400

    # A forged cookie with the right state but a bad signature.
    s, exp, _sig = owner_cookie.split(".")
    stranger.cookies.set(google_auth.STATE_COOKIE_NAME, f"{s}.{exp}.{'0' * 64}")
    resp = stranger.get("/auth/google/callback", params={"code": "attacker-code", "state": state})
    assert resp.status_code == 400

    # A cookie whose expiry was edited (signature no longer matches).
    stranger.cookies.set(google_auth.STATE_COOKIE_NAME, f"{s}.{int(exp) + 3600}.{_sig}")
    resp = stranger.get("/auth/google/callback", params={"code": "attacker-code", "state": state})
    assert resp.status_code == 400

    assert token_path.read_bytes() == before


def test_state_cookie_expires_and_signing_key_rotates_with_api_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _override_oauth_client(lambda req: pytest.fail("token endpoint must not be called"))
    state, _ = _start_and_get_state(client)
    cookie = client.cookies.get(google_auth.STATE_COOKIE_NAME)
    assert google_auth.verify_state_cookie(cookie, state)

    later = datetime.now(UTC) + google_auth.STATE_TTL + timedelta(seconds=5)
    monkeypatch.setattr(google_auth, "_utcnow", lambda: later)
    assert not google_auth.verify_state_cookie(cookie, state)
    resp = client.get("/auth/google/callback", params={"code": "abc", "state": state})
    assert resp.status_code == 400

    monkeypatch.setattr(google_auth, "_utcnow", lambda: datetime.now(UTC))
    assert google_auth.verify_state_cookie(cookie, state)
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "rotated-token")
    assert not google_auth.verify_state_cookie(cookie, state)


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


def test_save_tokens_tightens_preexisting_loose_directory(tmp_path: Path) -> None:
    token_dir = tmp_path / "loose"
    token_dir.mkdir()
    token_dir.chmod(0o755)
    path = google_auth.save_tokens(token_dir / "google_tokens.json", {"refresh_token": "1//r"})
    assert stat.S_IMODE(token_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # Re-saving keeps both modes.
    token_dir.chmod(0o755)
    google_auth.save_tokens(path, {"refresh_token": "1//r2"})
    assert stat.S_IMODE(token_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
