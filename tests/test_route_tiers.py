"""A7-01 — which credential each sleep route takes, on both hops.

Play and stop are household actions. They used to be ``@open_endpoint``
on the core (anyone on the LAN could start a sound in any room for a day,
or stop one) while their dashboard proxies carried no marker, so the
web gate put them on the ADMIN tier and a paired phone was refused. Both
hops are now ``@device_endpoint``: the household token or an admin
Bearer, nothing else; the web proxy forwards the caller's credential to
the core route, which checks it again.

REV-14 (2026-10-08): the two READS that list the active sessions — the
dashboard's ``GET /overview`` and the core's ``GET /state`` — answered any
LAN host, and a session list says which rooms have somebody asleep and
until when. Both are device-tier reads now.

DB-free: the routers are mounted behind the real gate
(``domovoi.webkit.enforce_route_tier``) with ``domovoi.admin_auth``'s
database primitives replaced by an in-memory household (admin set up,
one valid token), the same seam the core's auth tests use.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from domovoi import admin_auth, webkit
from domovoi.sdk.testing import make_stub_sdk

from domovoi_plugin_sleep import core as core_mod
from domovoi_plugin_sleep import web as web_mod

TOKEN = "household-token-for-the-tier-tests"

# Every route with the tier it must carry. An unmarked GET asks for no
# credential at all (webkit.enforce_route_tier), so it reads "open" here
# and must be listed as such on purpose.
CORE_TIERS = {
    # The catalog's names and the page's settings: no file names, no
    # folder (those are the household read /sounds/files).
    ("GET", "/sounds"): "open",
    ("GET", "/sounds/files"): "device",
    ("GET", "/state"): "device",
    ("POST", "/play"): "device",
    ("POST", "/stop"): "device",
    ("POST", "/stories"): "device",
    ("POST", "/stories/ideas"): "device",
    ("POST", "/stories/{story_id}/stop"): "device",
    # 1.5.0: a household's own sounds, added and removed from the page.
    ("POST", "/sounds/remove"): "device",
    ("POST", "/regenerate"): "admin",
}
WEB_TIERS = {
    ("GET", "/overview"): "device",
    ("POST", "/play"): "device",
    ("POST", "/stop"): "device",
    # Storytime: starting, stopping and the ideas are household actions;
    # a story's read says what a room is listening to (and heartbeats a
    # browser story). Its audio is a household read like its words.
    ("POST", "/stories"): "device",
    ("POST", "/stories/ideas"): "device",
    ("POST", "/stories/{story_id}/stop"): "device",
    ("GET", "/stories/{story_id}"): "device",
    # Story history (1.4.0): what was told in which room, its words, and
    # the Markdown downloads, all household reads.
    ("GET", "/stories/history"): "device",
    ("GET", "/stories/history/export"): "device",
    ("GET", "/stories/{story_id}/text"): "device",
    ("GET", "/stories/{story_id}/export"): "device",
    ("GET", "/stories/{story_id}/segments/{n}/stream"): "device",
    # The browser player's sounds, a household's own recordings among them.
    ("GET", "/sounds/{key}/stream"): "device",
    ("POST", "/sounds/upload"): "device",
    ("POST", "/sounds/remove"): "device",
    ("POST", "/regenerate"): "admin",
}


def _tiers(router) -> dict[tuple[str, str], str]:
    out = {}
    for route in router.routes:
        tier = webkit.endpoint_tier(getattr(route, "endpoint", None))
        for method in getattr(route, "methods", None) or ():
            if method == "HEAD":
                continue          # rides with its GET
            if method == "GET" and tier == "admin":
                out[(method, route.path)] = "open"   # unmarked: no credential
                continue
            out[(method, route.path)] = tier
    return out


@pytest.fixture
def household(monkeypatch):
    """Admin set up (so no pre-setup grace), one valid household token."""
    admin_auth.DEVICE_TOKEN_BACKOFF.reset()

    @asynccontextmanager
    async def scope():
        yield object()

    async def has_admin_auth(_s):
        return True

    async def validate_token(_s, token):
        return False

    async def validate_device_token(_s, candidate):
        return candidate == TOKEN

    monkeypatch.setattr(admin_auth, "session_scope", scope)
    monkeypatch.setattr(admin_auth, "has_admin_auth", has_admin_auth)
    monkeypatch.setattr(admin_auth, "validate_token", validate_token)
    monkeypatch.setattr(admin_auth, "validate_device_token", validate_device_token)
    yield
    admin_auth.DEVICE_TOKEN_BACKOFF.reset()


def _gated(router, prefix: str) -> TestClient:
    app = FastAPI()
    app.include_router(
        router, prefix=prefix, dependencies=[Depends(webkit.enforce_route_tier)]
    )
    return TestClient(app, raise_server_exceptions=False)


class _ForwardingCore:
    """Records the credential each proxied call carried to the core."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.gets: list[str] = []

    async def get(self, path, *, params=None):
        self.gets.append(path)
        if path.endswith("/sounds"):
            return {"sounds": [], "generating": True,
                    "defaults": {"default_timer_min": 45, "file_length_min": 60}}
        return {}

    async def post(self, path, *, json=None):
        self.calls.append((path, None))
        return {"ok": True}

    async def post_admin(self, path, *, json=None, request=None, forward_auth=True):
        token = request.headers.get("x-device-token") if request is not None else None
        self.calls.append((path, token))
        return {"ok": True}


class _NoRows:
    """A session with no rooms and no sessions: the overview's two reads."""

    async def execute(self, *a, **kw):
        class _Result:
            def all(self):
                return []

            def mappings(self):
                return self

        return _Result()


class _Ctx:
    def __init__(self) -> None:
        self.slug = "sleep"
        self.core = _ForwardingCore()
        self.routers: list = []

    @asynccontextmanager
    async def db_session_scope(self):
        yield _NoRows()

    def add_router(self, router) -> None:
        self.routers.append(router)


def _core_router():
    return core_mod._build_core_router(make_stub_sdk("sleep"))


def _web():
    ctx = _Ctx()
    web_mod.register_web(ctx)
    return ctx, ctx.routers[0]


# ─── the tables ──────────────────────────────────────────────────────────


def test_core_routes_carry_the_household_tier() -> None:
    assert _tiers(_core_router()) == CORE_TIERS


def test_web_routes_carry_the_household_tier() -> None:
    _, router = _web()
    assert _tiers(router) == WEB_TIERS


#: The one read anyone may make: the core's catalog of names.
OPEN_READS = {("GET", "/sounds")}


def test_nothing_is_open_to_a_caller_with_no_credential() -> None:
    _, router = _web()
    core = {k for k, v in _tiers(_core_router()).items() if v == "open"}
    web = {k for k, v in _tiers(router).items() if v == "open"}
    assert core == OPEN_READS
    assert web == set()


def test_the_open_catalog_names_no_file_or_folder(stub_sdk) -> None:
    app = FastAPI()
    app.include_router(core_mod._build_core_router(stub_sdk), prefix="/v1/plugins/sleep")
    from conftest import seed_sound_files

    folder = seed_sound_files(stub_sdk.data_dir)
    (folder / "Grandma reading.mp3").write_bytes(b"ID3")
    body = TestClient(app).get("/v1/plugins/sleep/sounds").json()
    assert body["sounds"] and "dir" not in body
    assert all("filename" not in s for s in body["sounds"])
    assert str(stub_sdk.data_dir) not in str(body)
    # A household's own recordings are named only in the household read.
    assert all(s["builtin"] for s in body["sounds"])
    assert "grandma" not in str(body).lower()
    files = TestClient(app).get("/v1/plugins/sleep/sounds/files").json()
    assert {"key": "grandma reading", "title": "Grandma reading", "builtin": False,
            "filename": "Grandma reading.mp3"} in files["sounds"]


@pytest.mark.parametrize("path", [
    "/api/plugins/sleep/stories/1/segments/1/stream",
    "/api/plugins/sleep/sounds/brown%20noise/stream",
])
def test_the_audio_streams_refuse_an_anonymous_caller(household, path) -> None:
    ctx, router = _web()
    client = _gated(router, "/api/plugins/sleep")
    assert client.get(path).status_code == 401
    assert ctx.core.gets == []


def test_the_sound_files_read_refuses_an_anonymous_caller(household) -> None:
    client = _gated(_core_router(), "/v1/plugins/sleep")
    assert client.get("/v1/plugins/sleep/sounds/files").status_code == 401
    ok = client.get("/v1/plugins/sleep/sounds/files",
                    params={"device_token": TOKEN})
    assert ok.status_code == 200, ok.text


# ─── the gate, both hops ─────────────────────────────────────────────────


BODIES = {
    "/play": {"room_id": "bedroom", "sound": "brown noise", "minutes": 1440},
    "/stop": {"room_id": "bedroom"},
}


@pytest.mark.parametrize("path", sorted(BODIES))
def test_the_core_refuses_an_anonymous_caller(household, path) -> None:
    client = _gated(_core_router(), "/v1/plugins/sleep")
    resp = client.post(f"/v1/plugins/sleep{path}", json=BODIES[path])
    assert resp.status_code == 401, resp.text


@pytest.mark.parametrize("path", sorted(BODIES))
def test_the_core_lets_the_household_token_through(household, path) -> None:
    client = _gated(_core_router(), "/v1/plugins/sleep")
    resp = client.post(
        f"/v1/plugins/sleep{path}", json=BODIES[path],
        headers={admin_auth.DEVICE_TOKEN_HEADER: TOKEN},
    )
    # Past the gate: whatever the stub SDK makes of the body, it is not
    # a credential refusal.
    assert resp.status_code not in (401, 403), resp.text


@pytest.mark.parametrize("path", sorted(BODIES))
def test_the_dashboard_hop_takes_the_household_token_and_forwards_it(
    household, path
) -> None:
    ctx, router = _web()
    client = _gated(router, "/api/plugins/sleep")
    anonymous = client.post(f"/api/plugins/sleep{path}", json=BODIES[path])
    assert anonymous.status_code == 401
    assert ctx.core.calls == []

    resp = client.post(
        f"/api/plugins/sleep{path}", json=BODIES[path],
        headers={admin_auth.DEVICE_TOKEN_HEADER: TOKEN},
    )
    assert resp.status_code == 200, resp.text
    assert ctx.core.calls == [(path.lstrip("/"), TOKEN)]


# ─── the session reads (REV-14) ──────────────────────────────────────────


def test_the_overview_refuses_an_anonymous_caller(household) -> None:
    """The phase-1 shape: ``curl /api/plugins/sleep/overview`` from any host
    on the LAN listed every room with somebody asleep."""
    ctx, router = _web()
    client = _gated(router, "/api/plugins/sleep")
    resp = client.get("/api/plugins/sleep/overview")
    assert resp.status_code == 401, resp.text
    assert ctx.core.gets == []


@pytest.mark.parametrize(
    "credential", ["header", "query"],
)
def test_the_overview_answers_a_paired_device(household, credential) -> None:
    ctx, router = _web()
    client = _gated(router, "/api/plugins/sleep")
    if credential == "header":
        resp = client.get(
            "/api/plugins/sleep/overview",
            headers={admin_auth.DEVICE_TOKEN_HEADER: TOKEN},
        )
    else:
        resp = client.get("/api/plugins/sleep/overview", params={"device_token": TOKEN})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["sessions"] == [] and body["core_online"] is True
    # The defaults come with the catalog now: the overview never needs the
    # core's (device-tier) session read.
    assert body["defaults"] == {"default_timer_min": 45, "file_length_min": 60}
    # The open list (built-ins), then the household read for the
    # household's own recordings, asked for as this caller.
    assert ctx.core.gets == ["/v1/plugins/sleep/sounds", "/v1/plugins/sleep/sounds/files"]


def test_the_core_session_read_refuses_an_anonymous_caller(household) -> None:
    client = _gated(_core_router(), "/v1/plugins/sleep")
    resp = client.get("/v1/plugins/sleep/state")
    assert resp.status_code == 401, resp.text


def test_the_core_session_read_lets_the_household_token_through(household) -> None:
    client = _gated(_core_router(), "/v1/plugins/sleep")
    resp = client.get(
        "/v1/plugins/sleep/state", headers={admin_auth.DEVICE_TOKEN_HEADER: TOKEN}
    )
    assert resp.status_code not in (401, 403), resp.text


def test_the_catalog_carries_the_defaults(stub_sdk) -> None:
    app = FastAPI()
    app.include_router(core_mod._build_core_router(stub_sdk), prefix="/v1/plugins/sleep")
    resp = TestClient(app).get("/v1/plugins/sleep/sounds")
    assert resp.status_code == 200, resp.text
    assert resp.json()["defaults"] == {
        "default_timer_min": int(stub_sdk.config.default_timer_min),
        "file_length_min": int(stub_sdk.config.file_length_min),
    }


# ─── R7F-WEB-3: the routes a page loads BY URL (Domovoi 1.6.0) ───────────
#
# On SDK 1.27 the media cookie opens only plugin routes marked
# ``@device_endpoint(by_url=True)``. The browser player's two streams are
# loaded by an <audio>, and each asks the core's /sounds/files with the
# caller's own credential, so both hops are marked. Nothing else is: the
# exports and every JSON read go by header.

CORE_BY_URL = {("GET", "/sounds/files")}
WEB_BY_URL = {
    ("GET", "/sounds/{key}/stream"),
    ("GET", "/stories/{story_id}/segments/{n}/stream"),
}


def _by_url(router) -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in router.routes
        if webkit.is_loaded_by_url(getattr(route, "endpoint", None))
        for method in getattr(route, "methods", None) or ()
        if method != "HEAD"
    }


@pytest.mark.skipif(not getattr(webkit, "DEVICE_ENDPOINT_BY_URL", False),
                    reason="the core predates the by-URL marker (SDK 1.27)")
def test_only_the_streams_are_loaded_by_url_on_both_hops() -> None:
    _, router = _web()
    assert _by_url(_core_router()) == CORE_BY_URL
    assert _by_url(router) == WEB_BY_URL
    # The marker never moves a route off the household tier.
    assert all(CORE_TIERS[k] == "device" for k in CORE_BY_URL)
    assert all(WEB_TIERS[k] == "device" for k in WEB_BY_URL)
    assert webkit.by_url_conflicts([_core_router(), router]) == []


def test_an_older_core_loads_the_routes_unmarked() -> None:
    """Without the SDK 1.27 flag the plugin falls back to the plain
    marker (an older core's device_endpoint takes no by_url)."""
    if getattr(webkit, "DEVICE_ENDPOINT_BY_URL", False):
        assert web_mod.by_url is not webkit.device_endpoint
        assert core_mod.by_url is not core_mod.device_endpoint
    else:
        assert web_mod.by_url is webkit.device_endpoint
        assert core_mod.by_url is core_mod.device_endpoint
