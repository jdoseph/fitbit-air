"""Bearer auth, /health, /status and /profile tests (Slice 3 AC-2, AC-7, AC-8)."""

from __future__ import annotations

from contextlib import closing
from datetime import date

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from fitbit_air import db
from fitbit_air.api import app
from fitbit_air.auth import require_bearer_token

TOKEN = "s3cret-token"
D = date(2026, 3, 1)
PROTECTED = [
    ("GET", "/today?date=2026-03-01"),
    ("GET", "/profile"),
    ("GET", "/status"),
    ("PUT", "/profile"),
    ("GET", "/feed"),
    ("POST", "/coach/brief"),
    ("POST", "/coach/ask"),
    ("GET", "/sleep"),
    ("GET", "/vitals"),
    ("GET", "/readiness"),
]
DOCS_PATHS = ("/docs", "/openapi.json", "/redoc", "/docs/oauth2-redirect")
TRAILING_SLASH_PATHS = ("/today/", "/profile/")
VALID_PROFILE = {"max_hr_bpm": 185, "default_rhr_bpm": 50.0, "default_sleep_need_min": 450}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "auth.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.delenv("FITBIT_AIR_STALE_HOURS", raising=False)
    monkeypatch.setenv("FITBIT_AIR_COACH_CLIENT", "fake")  # coach routes: zero network
    return path


@pytest.fixture
def anon(db_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    return TestClient(app)


@pytest.fixture
def client(db_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


def _call(c: TestClient, method: str, path: str, **kw):
    if method == "PUT":
        kw.setdefault("json", VALID_PROFILE)
    elif path == "/coach/ask":
        kw.setdefault("json", {"question": "Rest today?"})
    return c.request(method, path, **kw)


def _url(c: TestClient, path: str) -> str:
    # Absolute URL so httpx doesn't parse "//health" as a scheme-relative URL (host "health").
    return f"{str(c.base_url).rstrip('/')}{path}"


def _assert_401(resp) -> None:
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


# --- /health ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/health", "/health/"])
def test_health_is_public(anon, path) -> None:
    resp = anon.get(path, follow_redirects=False)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/health", "/health/"])
def test_health_public_even_when_token_unset(db_path, monkeypatch, path) -> None:
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    resp = TestClient(app).get(path, follow_redirects=False)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/health", "/health/"])
@pytest.mark.parametrize("token_env", [TOKEN, None])
def test_health_head_is_public(db_path, monkeypatch, path, token_env) -> None:
    # Liveness probes often use HEAD; it must not require a token (or the server token).
    if token_env is None:
        monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FITBIT_AIR_API_TOKEN", token_env)
    resp = TestClient(app).head(path, follow_redirects=False)
    assert resp.status_code == 200
    assert resp.content == b""


@pytest.mark.parametrize("path", ["/health", "/health/"])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_health_non_get_head_requires_auth(anon, path, method) -> None:
    _assert_401(anon.request(method, path, follow_redirects=False))


@pytest.mark.parametrize("path", ["/health-foo", "/health/foo"])
def test_health_prefix_paths_are_not_public(anon, client, db_path, monkeypatch, path) -> None:
    _assert_401(anon.get(path, follow_redirects=False))
    _assert_401(anon.get(path, headers={"Authorization": "Bearer wrong-token"}, follow_redirects=False))
    assert client.get(path, follow_redirects=False).status_code == 404
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    _assert_401(TestClient(app).get(path, follow_redirects=False))


def test_health_touches_no_db(tmp_path, monkeypatch) -> None:
    path = tmp_path / "untouched.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    assert TestClient(app).get("/health").status_code == 200
    assert TestClient(app).get("/health/").status_code == 200
    assert not path.exists()


# --- 401 paths -------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_missing_header_401(anon, method, path) -> None:
    _assert_401(_call(anon, method, path))


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize(
    "header",
    [f"Basic {TOKEN}", TOKEN, "Bearer", "Bearer   ", f"Token {TOKEN}", "Bearer wrong-token", f"Bearer {TOKEN}x"],
)
def test_malformed_or_wrong_token_401(anon, method, path, header) -> None:
    _assert_401(_call(anon, method, path, headers={"Authorization": header}))


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize("env_value", [None, "", "   "])
def test_unset_server_token_fails_closed(db_path, monkeypatch, method, path, env_value) -> None:
    if env_value is None:
        monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FITBIT_AIR_API_TOKEN", env_value)
    c = TestClient(app)
    _assert_401(_call(c, method, path))
    _assert_401(_call(c, method, path, headers={"Authorization": "Bearer "}))
    _assert_401(_call(c, method, path, headers={"Authorization": f"Bearer {TOKEN}"}))


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_valid_token_200(client, method, path) -> None:
    assert _call(client, method, path).status_code == 200


def test_scheme_is_case_insensitive_and_token_stripped(anon, monkeypatch) -> None:
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", f"  {TOKEN}\n")
    assert anon.get("/profile", headers={"Authorization": f"bearer {TOKEN}"}).status_code == 200
    assert anon.get("/profile", headers={"Authorization": f"BEARER   {TOKEN} "}).status_code == 200


def test_token_read_per_request(anon, monkeypatch) -> None:
    hdr = {"Authorization": f"Bearer {TOKEN}"}
    assert anon.get("/profile", headers=hdr).status_code == 200
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "rotated")
    _assert_401(anon.get("/profile", headers=hdr))
    assert anon.get("/profile", headers={"Authorization": "Bearer rotated"}).status_code == 200


def test_unknown_routes_are_not_leaked_without_token(anon) -> None:
    # Fail-closed default: any route other than /health needs the token.
    _assert_401(anon.get("/today", follow_redirects=False))
    _assert_401(anon.get("/does-not-exist", follow_redirects=False))


@pytest.mark.parametrize("path", DOCS_PATHS)
def test_docs_routes_401_without_valid_token_and_disabled_with_token(anon, client, path) -> None:
    _assert_401(anon.get(path, follow_redirects=False))
    _assert_401(anon.get(path, headers={"Authorization": "Bearer wrong-token"}, follow_redirects=False))
    _assert_401(anon.get(path, headers={"Authorization": f"Basic {TOKEN}"}, follow_redirects=False))
    assert client.get(path, follow_redirects=False).status_code == 404


@pytest.mark.parametrize("path", DOCS_PATHS)
@pytest.mark.parametrize("env_value", [None, "", "   "])
def test_docs_routes_401_when_token_unset(db_path, monkeypatch, path, env_value) -> None:
    if env_value is None:
        monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FITBIT_AIR_API_TOKEN", env_value)
    c = TestClient(app)
    _assert_401(c.get(path, follow_redirects=False))
    _assert_401(c.get(path, headers={"Authorization": f"Bearer {TOKEN}"}, follow_redirects=False))


@pytest.mark.parametrize("path", TRAILING_SLASH_PATHS)
def test_trailing_slash_protected_paths_401_not_307(anon, db_path, monkeypatch, path) -> None:
    _assert_401(anon.get(path, follow_redirects=False))
    _assert_401(anon.get(path, headers={"Authorization": "Bearer wrong-token"}, follow_redirects=False))
    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    _assert_401(TestClient(app).get(path, follow_redirects=False))


# --- Bypass matrix (fail-closed: 401 without a valid token, never a 307 skip) -----------

BYPASS_CASES = [
    # case variants are not public (exact, case-sensitive match)
    ("GET", "/Health"),
    ("GET", "/HEALTH"),
    ("GET", "/Health/"),
    ("GET", "/Docs"),
    ("HEAD", "/HEALTH"),
    # double slash
    ("GET", "//health"),
    ("GET", "//health/"),
    ("HEAD", "//health"),
    ("GET", "//today"),
    # disabled docs
    ("GET", "/docs"),
    ("GET", "/redoc"),
    ("GET", "/openapi.json"),
    ("GET", "/docs/oauth2-redirect"),
    # trailing-slash redirects
    ("GET", "/today/"),
    ("GET", "/profile/"),
    ("HEAD", "/today/"),
    # HEAD / OPTIONS on protected paths
    ("HEAD", "/today"),
    ("HEAD", "/profile"),
    ("HEAD", "/status"),
    ("OPTIONS", "/today"),
    ("OPTIONS", "/profile"),
    ("OPTIONS", "/status"),
    # OPTIONS on health is not a public method
    ("OPTIONS", "/health"),
    ("OPTIONS", "/health/"),
    # percent-encoded paths that decode to protected routes
    ("GET", "/%74oday"),
    ("GET", "/%70rofile"),
    ("GET", "/%73tatus"),
    ("GET", "/%64ocs"),
    ("HEAD", "/%74oday"),
]
BYPASS_IDS = [f"{m} {p}" for m, p in BYPASS_CASES]


@pytest.mark.parametrize(("method", "path"), BYPASS_CASES, ids=BYPASS_IDS)
@pytest.mark.parametrize(
    "auth",
    [None, "Bearer wrong-token", f"Basic {TOKEN}", f"Token {TOKEN}"],
    ids=["no-header", "wrong-token", "basic", "token-scheme"],
)
def test_bypass_attempts_401_without_valid_token(anon, method, path, auth) -> None:
    headers = {"Authorization": auth} if auth is not None else {}
    resp = anon.request(method, _url(anon, path), headers=headers, follow_redirects=False)
    _assert_401(resp)
    assert "location" not in resp.headers


@pytest.mark.parametrize(("method", "path"), BYPASS_CASES, ids=BYPASS_IDS)
@pytest.mark.parametrize("env_value", [None, "", "   "])
def test_bypass_attempts_401_when_server_token_unset(db_path, monkeypatch, method, path, env_value) -> None:
    if env_value is None:
        monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FITBIT_AIR_API_TOKEN", env_value)
    c = TestClient(app)
    resp = c.request(
        method, _url(c, path), headers={"Authorization": f"Bearer {TOKEN}"}, follow_redirects=False
    )
    _assert_401(resp)


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/today"), ("GET", "/profile"), ("GET", "/status"), ("GET", "/health-foo"), ("GET", "//today")],
)
@pytest.mark.parametrize(
    "values",
    [[f"Bearer {TOKEN}", f"Bearer {TOKEN}"], [f"Bearer {TOKEN}", "Bearer wrong"], ["Bearer wrong", f"Bearer {TOKEN}"]],
    ids=["same-twice", "valid-then-wrong", "wrong-then-valid"],
)
def test_duplicate_authorization_headers_401(anon, method, path, values) -> None:
    headers = [("Authorization", v) for v in values]
    _assert_401(anon.request(method, _url(anon, path), headers=headers, follow_redirects=False))


@pytest.mark.parametrize("path", ["/%68ealth", "/%68ealth/", "/health%2F", "/%48ealth"])
def test_percent_encoded_health_pins_actual_behavior(anon, path) -> None:
    # The client/ASGI layer decodes the path before the middleware sees it. Anything that
    # decodes to exactly ``/health`` or ``/health/`` reaches the liveness route (and only
    # ever returns {"status": "ok"}); anything else (``/%48ealth`` -> ``/Health``) is 401.
    resp = anon.get(path, follow_redirects=False)
    if path == "/%48ealth":
        _assert_401(resp)
    else:
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


def test_valid_token_on_bypass_variants_does_not_reach_data(client) -> None:
    # With a valid token, variants route normally (unknown variants 404) rather than
    # being rewritten onto a data route.
    for path in ("//today", "//health", "//health/", "/HEALTH", "/docs"):
        assert client.get(_url(client, path), follow_redirects=False).status_code == 404, path


def test_require_bearer_token_exported_and_consistent(monkeypatch) -> None:
    def _req(method: str, path: str, auth: str | None = None) -> Request:
        headers = [(b"authorization", auth.encode("utf-8"))] if auth is not None else []
        return Request({"type": "http", "method": method, "path": path, "headers": headers})

    monkeypatch.delenv("FITBIT_AIR_API_TOKEN", raising=False)
    require_bearer_token(_req("GET", "/health"))
    require_bearer_token(_req("GET", "/health/"))
    require_bearer_token(_req("HEAD", "/health"))
    require_bearer_token(_req("HEAD", "/health/"))
    for bad in (
        _req("GET", "/today"),
        _req("GET", "/health-foo"),
        _req("POST", "/health"),
        _req("OPTIONS", "/health"),
        _req("GET", "/HEALTH"),
        _req("GET", "//health"),
    ):
        with pytest.raises(HTTPException) as exc:
            require_bearer_token(bad)
        assert exc.value.status_code == 401
        assert exc.value.headers == {"WWW-Authenticate": "Bearer"}

    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    require_bearer_token(_req("GET", "/today", f"Bearer {TOKEN}"))
    with pytest.raises(HTTPException) as exc:
        require_bearer_token(_req("GET", "/today", "Bearer wrong"))
    assert exc.value.status_code == 401
    assert exc.value.headers == {"WWW-Authenticate": "Bearer"}


# --- /profile ---------------------------------------------------------------------------


def test_get_profile_defaults(client) -> None:
    assert client.get("/profile").json() == {
        "name": "Joseph Do",
        "max_hr_bpm": 190,
        "default_rhr_bpm": 55.0,
        "default_sleep_need_min": 480,
    }


def test_put_profile_persists_and_preserves_name(client, db_path) -> None:
    resp = client.put("/profile", json=VALID_PROFILE)
    assert resp.status_code == 200
    assert resp.json() == {"name": "Joseph Do", **VALID_PROFILE}
    assert client.get("/profile").json() == {"name": "Joseph Do", **VALID_PROFILE}
    with closing(db.get_connection(db_path)) as conn:
        p = db.get_user_profile(conn)
    assert (p.max_hr_bpm, p.default_rhr_bpm, p.default_sleep_need_min) == (185, 50.0, 450)


def test_put_profile_name_is_stripped(client) -> None:
    resp = client.put("/profile", json={**VALID_PROFILE, "name": "  Joe  "})
    assert resp.status_code == 200
    assert resp.json()["name"] == "Joe"


@pytest.mark.parametrize(
    "patch",
    [
        {"max_hr_bpm": 0},
        {"max_hr_bpm": -10},
        {"default_rhr_bpm": 0},
        {"default_rhr_bpm": -1.5},
        {"default_rhr_bpm": 185},
        {"default_rhr_bpm": 200.0},
        {"default_sleep_need_min": 0},
        {"default_sleep_need_min": -30},
        {"name": ""},
        {"name": "   "},
        {"max_hr_bpm": "abc"},
    ],
)
def test_put_profile_invalid_422(client, patch) -> None:
    before = client.get("/profile").json()
    assert client.put("/profile", json={**VALID_PROFILE, **patch}).status_code == 422
    assert client.get("/profile").json() == before


@pytest.mark.parametrize("missing", ["max_hr_bpm", "default_rhr_bpm", "default_sleep_need_min"])
def test_put_profile_missing_field_422(client, missing) -> None:
    body = {k: v for k, v in VALID_PROFILE.items() if k != missing}
    assert client.put("/profile", json=body).status_code == 422


def test_put_profile_non_finite_rhr_422(client) -> None:
    for body in (
        '{"max_hr_bpm": 190, "default_rhr_bpm": NaN, "default_sleep_need_min": 480}',
        '{"max_hr_bpm": 190, "default_rhr_bpm": Infinity, "default_sleep_need_min": 480}',
        '{"max_hr_bpm": NaN, "default_rhr_bpm": 55.0, "default_sleep_need_min": -Infinity}',
    ):
        resp = client.put("/profile", content=body, headers={"Content-Type": "application/json"})
        assert resp.status_code == 422, body


def test_put_profile_immediately_changes_today_scores(client, db_path) -> None:
    with closing(db.get_connection(db_path)) as conn:
        db.upsert_sleep(conn, D, 460, 420, None)  # need falls back to the profile default
        db.insert_workout(conn, D, "2026-03-01T07:00:00", 45, 163, 180)
        db.insert_workout(conn, D, "2026-03-01T18:00:00", 30, 109, 125)

    before = client.get("/today?date=2026-03-01").json()
    assert before["sleep"]["value"] == 89
    assert (before["strain"]["value"], before["strain"]["total_trimp"]) == (13.3, 123.6)

    assert client.put(
        "/profile", json={"max_hr_bpm": 200, "default_rhr_bpm": 60.0, "default_sleep_need_min": 420}
    ).status_code == 200

    after = client.get("/today?date=2026-03-01").json()
    assert after["sleep"]["value"] == 97  # dur 1.0, eff 420/460
    assert after["strain"]["total_trimp"] != before["strain"]["total_trimp"]
    assert after["strain"]["value"] != before["strain"]["value"]


# --- /status ----------------------------------------------------------------------------


def test_status_shape(client) -> None:
    body = client.get("/status").json()
    assert body["status"] == "ok"
    assert body["timezone"] == "America/Chicago"
    assert body["server_time"].endswith("Z") and len(body["server_time"]) == 20
    assert body["jobs"] == []
    assert body["freshness"] == {
        "last_synced_at": None,
        "is_stale": True,
        "stale_reason": "No successful sync job recorded yet.",
        "stale_threshold_hours": 4,
    }
