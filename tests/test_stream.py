"""U0 reconnecting listener: yields frames, records last id, reconnects with
Last-Event-ID after a mid-stream drop, and stops on generator close."""
import asyncio

import httpx
import pytest

from webbee.stream import stream_frames


class _FakeSSE:
    def __init__(self, sse_id, data):
        self.id = sse_id
        self._data = data

    def json(self):
        import json
        return json.loads(self._data)


class _Script:
    """Each connect() pops one script entry: list of (id, json) then an
    optional exception to raise mid-stream."""
    def __init__(self, connects):
        self.connects = list(connects)
        self.seen_headers: list = []


def _fake_aconnect(script):
    class _ES:
        def __init__(self, events, err):
            self._events, self._err = events, err

        async def aiter_sse(self):
            for sse_id, data in self._events:
                yield _FakeSSE(sse_id, data)
            if self._err:
                raise self._err

    class _Ctx:
        def __init__(self, events, err):
            self._es = _ES(events, err)

        async def __aenter__(self):
            return self._es

        async def __aexit__(self, *a):
            return False

    def _connect(client, method, url, headers=None, **kw):
        script.seen_headers.append(dict(headers or {}))
        events, err = script.connects.pop(0)
        return _Ctx(events, err)

    return _connect


async def test_reconnects_with_last_event_id(monkeypatch):
    import webbee.stream as S
    script = _Script([
        ([("1-0", '{"type": "progress", "text": "a"}')], httpx.ReadError("drop")),
        ([("2-0", '{"type": "final", "text": "b"}')], None),
    ])
    monkeypatch.setattr(S, "aconnect_sse", _fake_aconnect(script))
    monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)  # fast test

    async def headers():
        return {"Authorization": "Bearer t"}

    got = []
    async for frame in stream_frames(object(), "s1", headers, start_id="0-0"):
        got.append(frame)
        if frame.get("type") == "final":
            break
    assert [f["type"] for f in got] == ["progress", "final"]
    # first connect: start_id; second connect: resumed from the LAST SEEN id
    assert script.seen_headers[0]["Last-Event-ID"] == "0-0"
    assert script.seen_headers[1]["Last-Event-ID"] == "1-0"


async def test_malformed_frame_is_skipped_not_fatal(monkeypatch):
    """C2: one non-JSON SSE frame must not kill the turn -- it's skipped and
    the next valid frame still comes through."""
    import webbee.stream as S
    script = _Script([
        ([("1-0", "not json"), ("2-0", '{"type": "final", "text": "ok"}')], None),
    ])
    monkeypatch.setattr(S, "aconnect_sse", _fake_aconnect(script))
    monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)

    async def headers():
        return {"Authorization": "Bearer t"}

    got = []
    async for frame in stream_frames(object(), "s1", headers, start_id="0-0"):
        got.append(frame)
        if frame.get("type") == "final":
            break
    assert [f["type"] for f in got] == ["final"]  # malformed frame skipped, not yielded


class _FakeAuthResponse:
    def __init__(self, status_code):
        self.status_code = status_code

    async def aread(self):
        return b""


class _ESWithResponse:
    def __init__(self, status_code):
        self.response = _FakeAuthResponse(status_code)

    async def aiter_sse(self):
        return
        yield  # pragma: no cover - unreachable; raise happens before this is called


class _CtxWithResponse:
    def __init__(self, status_code):
        self._es = _ESWithResponse(status_code)

    async def __aenter__(self):
        return self._es

    async def __aexit__(self, *a):
        return False


async def test_403_raises_stream_auth_error_and_does_not_retry(monkeypatch):
    """C1: a non-retryable 4xx (expired token / ownership 403) must surface
    immediately as StreamAuthError, NOT be swallowed and retried forever."""
    import webbee.stream as S
    from webbee.stream import StreamAuthError

    calls = []

    def _connect(client, method, url, headers=None, **kw):
        calls.append(1)
        return _CtxWithResponse(403)

    monkeypatch.setattr(S, "aconnect_sse", _connect)
    monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)

    async def headers():
        return {"Authorization": "Bearer t"}

    with pytest.raises(StreamAuthError):
        async for _ in stream_frames(object(), "s1", headers, start_id="0-0"):
            pass

    assert calls == [1]  # connected exactly once -- did NOT loop/retry


# --- verdict/transient split (401/403/404 raise; everything else retries) ---


class _FakeSSEDict:
    """One SSE frame whose payload is already a dict (test convenience --
    the real gateway sends JSON text; _parse_frame only needs .json())."""
    def __init__(self, sse_id, data):
        self.id = sse_id
        self._data = data

    def json(self):
        return self._data


class _FakeStatusSource:
    """A connect that resolves to a bare status code -- a 401/403/404
    verdict, or a transient 5xx/408/429 -- with no frames."""
    def __init__(self, status_code):
        self.response = _FakeAuthResponse(status_code)

    async def aiter_sse(self):
        return
        yield  # pragma: no cover - unreachable; raise happens before this


class _FakeFrameSource:
    """A connect that streams the given frames (dicts with 'id'/'data') then
    closes cleanly -- no .response attribute, so stream.py treats it as 2xx."""
    def __init__(self, frames):
        self._frames = frames

    async def aiter_sse(self):
        for f in self._frames:
            yield _FakeSSEDict(f.get("id"), f["data"])


class _FakeConnectCtx:
    def __init__(self, event_source):
        self._es = event_source

    async def __aenter__(self):
        return self._es

    async def __aexit__(self, *a):
        return False


class _FakeServer:
    """Pops one scripted connect per aconnect_sse call: an int entry is a
    bare status code, a list entry is a run of frames to stream successfully."""
    def __init__(self, entries):
        self._entries = list(entries)
        self.connects = 0
        self.seen_headers: list = []

    def connect(self, client, method, url, headers=None, **kw):
        self.seen_headers.append(dict(headers or {}))
        self.connects += 1
        entry = self._entries.pop(0)
        es = _FakeStatusSource(entry) if isinstance(entry, int) else _FakeFrameSource(entry)
        return _FakeConnectCtx(es)


@pytest.fixture
def fake_sse_server(monkeypatch):
    """Factory fixture: fake_sse_server([502, [...]]) patches
    webbee.stream.aconnect_sse and returns the _FakeServer for assertions."""
    def _make(entries):
        import webbee.stream as S
        server = _FakeServer(entries)
        monkeypatch.setattr(S, "aconnect_sse", server.connect)
        monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)
        monkeypatch.setattr(S, "_BACKOFF_MAX", 0.005)
        return server

    return _make


async def _default_headers_provider():
    return {"Authorization": "Bearer t"}


def collect_frames(server, *, headers_provider=None, force_refresh=None,
                    on_retry=None, stop_on="final"):
    """Drain stream_frames against a fake_sse_server-built server until the
    terminal frame, returning the list of parsed frames. Owns its own event
    loop so callers stay plain `def` tests."""
    async def _run():
        hp = headers_provider or _default_headers_provider
        got = []
        async for frame in stream_frames(
            object(), "s1", hp, start_id="0-0",
            force_refresh=force_refresh, on_retry=on_retry,
        ):
            got.append(frame)
            if frame.get("type") == stop_on:
                break
        return got

    return asyncio.run(_run())


def flaky_headers_provider(fail_first_with):
    """A headers_provider that raises the given exception on its first call
    (simulating a refresh that hit a mid-deploy gateway) then succeeds."""
    state = {"calls": 0}

    async def _provider():
        state["calls"] += 1
        if state["calls"] == 1:
            raise fail_first_with
        return {"Authorization": "Bearer t"}

    return _provider


def test_502_retries_then_resumes(fake_sse_server):
    """A transient 502 must NOT raise StreamAuthError: connect #1 -> 502,
    connect #2 -> one frame. Also asserts on_retry fired with attempt=1 then
    the online signal (0, 0.0)."""
    calls = []
    server = fake_sse_server([502, [{"id": "1-1", "data": {"type": "final", "text": "ok"}}]])
    frames = collect_frames(server, on_retry=lambda a, d: calls.append(a))
    assert [f["type"] for f in frames] == ["final"]
    assert calls[0] == 1 and calls[-1] == 0
    assert server.connects == 2


def test_401_forces_one_refresh_then_verdict(fake_sse_server):
    """401 -> force_refresh() -> ONE reconnect. Second 401 -> StreamAuthError."""
    from webbee.stream import StreamAuthError

    forced = []

    async def force():
        forced.append(True)

    server = fake_sse_server([401, 401])
    with pytest.raises(StreamAuthError):
        collect_frames(server, force_refresh=force)
    assert forced == [True]
    assert server.connects == 2


def test_transient_auth_error_from_headers_provider_retries(fake_sse_server):
    """A TransientAuthError raised by headers_provider (refresh hit a gateway
    deploy) is retried, not fatal."""
    from imperal_mcp.auth import TransientAuthError

    provider = flaky_headers_provider(fail_first_with=TransientAuthError("502"))
    server = fake_sse_server([[{"id": "1-1", "data": {"type": "final", "text": "ok"}}]])
    frames = collect_frames(server, headers_provider=provider)
    assert frames and server.connects >= 1


# ── FIX2: the refresh budget is burned only by a COMPLETED refresh ──────────
# Before the fix, `auth_retried = True` was set BEFORE `await force_refresh()`
# -- if force_refresh itself failed transiently (a gateway mid-deploy), the
# ONE-per-outage-window budget was already spent, so the retried 401 (still
# the SAME outage) hit the "second 401 is the real verdict" branch instead of
# getting its own refresh attempt.

def test_401_refresh_transient_failure_does_not_burn_budget(fake_sse_server):
    """force_refresh raises TransientAuthError on its FIRST call (gateway
    redeploying mid-rotation), succeeds on the second. Server: 401, 401, then
    frames. The turn must RESUME (frames delivered), force_refresh called
    TWICE, and no StreamAuthError -- the failed refresh attempt must not have
    burned the one-per-window budget."""
    from imperal_mcp.auth import TransientAuthError

    calls = {"n": 0}

    async def force():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransientAuthError("gateway redeploying")

    server = fake_sse_server([401, 401, [{"id": "1-1", "data": {"type": "final", "text": "ok"}}]])
    frames = collect_frames(server, force_refresh=force)
    assert [f["type"] for f in frames] == ["final"]
    assert calls["n"] == 2
    assert server.connects == 3


# ── FIX3: strict 4xx taxonomy -- every 4xx except 408/429 is a verdict ──────
# Deterministic client errors (400/402/405/413/422/...) must surface
# immediately instead of being treated as transient and retried forever.

def test_400_raises_stream_auth_error_immediately(fake_sse_server):
    from webbee.stream import StreamAuthError

    server = fake_sse_server([400])
    with pytest.raises(StreamAuthError):
        collect_frames(server)
    assert server.connects == 1


# ── FIX7d coverage: the 401-refresh SUCCESS half, and re-arming across a
# later, independent outage window on the SAME stream. ──────────────────────

def test_401_refresh_success_then_frames_resume(fake_sse_server):
    """The success half of the 401-refresh dance (only the failure half --
    401,401 -> StreamAuthError -- had coverage before): 401 -> ONE successful
    force_refresh -> reconnect -> frames actually flow."""
    forced = []

    async def force():
        forced.append(True)

    server = fake_sse_server([401, [{"id": "1-1", "data": {"type": "final", "text": "ok"}}]])
    frames = collect_frames(server, force_refresh=force)
    assert [f["type"] for f in frames] == ["final"]
    assert forced == [True]
    assert server.connects == 2


def test_401_budget_rearms_for_a_later_independent_outage(fake_sse_server):
    """After a successful refresh+resume, a LATER 401 on the same stream must
    get its OWN fresh refresh (not an immediate verdict) -- the one-per-
    outage-window budget re-arms once the connection is actually back."""
    calls = []

    async def force():
        calls.append(1)

    server = fake_sse_server([
        401,
        [{"id": "1-1", "data": {"type": "progress", "text": "p"}}],
        401,
        [{"id": "2-1", "data": {"type": "final", "text": "ok"}}],
    ])
    frames = collect_frames(server, force_refresh=force)
    assert [f["type"] for f in frames] == ["progress", "final"]
    assert calls == [1, 1]          # TWO successful refreshes, not one-then-verdict
    assert server.connects == 4


def test_stream_frames_passes_read_none_timeout_for_shared_httpx_client(monkeypatch):
    """0.7.39: reusing a shared httpx.AsyncClient (default 10s read timeout)
    for SSE must pass an explicit per-request httpx.Timeout(read=None) so
    quiet turns >10s do not trigger ReadTimeout."""
    import webbee.stream as S

    seen_kwargs = []

    class _ES:
        async def aiter_sse(self):
            yield _FakeSSE("1-0", '{"type": "final", "text": "ok"}')

    class _Ctx:
        async def __aenter__(self):
            return _ES()

        async def __aexit__(self, *a):
            return False

    def _capture_connect(client, method, url, headers=None, **kw):
        seen_kwargs.append(kw)
        return _Ctx()

    monkeypatch.setattr(S, "aconnect_sse", _capture_connect)

    async def headers():
        return {"Authorization": "Bearer t"}

    async def _run():
        async with httpx.AsyncClient(base_url="https://api.example", timeout=10.0) as client:
            got = []
            async for frame in stream_frames(client, "s1", headers, start_id="0-0"):
                got.append(frame)
                if frame.get("type") == "final":
                    break
            return got

    got = asyncio.run(_run())
    assert [f["type"] for f in got] == ["final"]
    assert len(seen_kwargs) == 1
    timeout = seen_kwargs[0].get("timeout")
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read is None


def test_stream_raw_heartbeat_resets_silence_watchdog(monkeypatch):
    """Point 1: ': heartbeat' arrives on response.aiter_text (invisible to aiter_sse)
    and must keep the silence watchdog from tripping during quiet intervals."""
    import webbee.stream as S

    clock = {"mono": 100.0}

    class _Resp:
        status_code = 200

        async def aiter_text(self):
            yield ": heartbeat\n\n"

        async def aclose(self):
            pass

    class _ES:
        def __init__(self):
            self.response = _Resp()

        async def aiter_sse(self):
            # Pull raw lines via resp.aiter_text (mirroring httpx_sse), while emitting no JSON frame yet
            async for _chunk in self.response.aiter_text():
                pass
            clock["mono"] += 0.04
            yield _FakeSSEDict("1-0", {"type": "final", "text": "ok"})

    class _Ctx:
        async def __aenter__(self):
            return _ES()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(S, "aconnect_sse", lambda *a, **kw: _Ctx())

    async def _run():
        got = []
        async for frame in stream_frames(
            object(), "s1", _default_headers_provider, start_id="0-0",
            silence_limit=0.05, wake_interval=0.01,
            _wall=lambda: 1000.0, _mono=lambda: clock["mono"],
        ):
            got.append(frame)
            if frame.get("type") == "final":
                break
        return got

    got = asyncio.run(_run())
    assert [f["type"] for f in got] == ["final"]


def test_stream_silence_aborts_closes_idle_and_retries(monkeypatch):
    """Point 1: when no bytes arrive for silence_limit, stream_frames closes the response,
    closes idle connections, signals on_retry, and reconnects with Last-Event-ID."""
    import webbee.stream as S
    import webbee.http as H

    closed_idle = []
    closed_resps = []
    retries = []
    seen_headers = []
    connects = {"n": 0}
    clock = {"mono": 100.0}

    async def fake_close_idle(client):
        closed_idle.append(client)
        return 0

    monkeypatch.setattr(H, "close_idle_connections", fake_close_idle)
    monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)

    class _SilentResp:
        status_code = 200

        async def aiter_text(self):
            return
            yield

        async def aclose(self):
            closed_resps.append(True)

    class _SilentES:
        def __init__(self):
            self.response = _SilentResp()

        async def aiter_sse(self):
            # Hang until silence_limit passes on clock["mono"]
            for _ in range(10):
                clock["mono"] += 0.03
                await asyncio.sleep(0.01)
            return
            yield

    class _Ctx:
        def __init__(self, idx):
            self._idx = idx

        async def __aenter__(self):
            if self._idx == 1:
                return _SilentES()
            return _FakeFrameSource([{"id": "5-0", "data": {"type": "final", "text": "recovered"}}])

        async def __aexit__(self, *a):
            return False

    def _connect(client, method, url, headers=None, **kw):
        connects["n"] += 1
        seen_headers.append(dict(headers or {}))
        return _Ctx(connects["n"])

    monkeypatch.setattr(S, "aconnect_sse", _connect)

    async def _run():
        got = []
        async for frame in stream_frames(
            "shared-client", "s1", _default_headers_provider, start_id="3-0",
            on_retry=lambda a, d: retries.append(a),
            silence_limit=0.05, wake_interval=0.01,
            _wall=lambda: 1000.0, _mono=lambda: clock["mono"],
        ):
            got.append(frame)
            if frame.get("type") == "final":
                break
        return got

    got = asyncio.run(_run())
    assert [f["type"] for f in got] == ["final"]
    assert closed_resps == [True]
    assert closed_idle == ["shared-client"]
    assert retries[0] == 1 and retries[-1] == 0
    assert seen_headers[1]["Last-Event-ID"] == "3-0"


def test_stream_wake_reconnects_immediately_without_backoff(monkeypatch):
    """Points 2 & 3: WakeDetector detecting OS sleep closes response + idle connections
    and reconnects immediately with Last-Event-ID and no backoff/retry penalty."""
    import webbee.stream as S
    import webbee.http as H

    closed_idle = []
    closed_resps = []
    retries = []
    seen_headers = []
    connects = {"n": 0}
    clock = {"wall": 1000.0, "mono": 10.0}

    async def fake_close_idle(client):
        closed_idle.append(client)
        return 0

    monkeypatch.setattr(H, "close_idle_connections", fake_close_idle)

    class _WakeResp:
        status_code = 200

        async def aiter_text(self):
            return
            yield

        async def aclose(self):
            closed_resps.append(True)

    class _WakeES:
        def __init__(self):
            self.response = _WakeResp()

        async def aiter_sse(self):
            # Sleep happens on first wait
            clock["wall"] += 120.0
            clock["mono"] += 0.01
            await asyncio.sleep(0.05)
            return
            yield

    class _Ctx:
        def __init__(self, idx):
            self._idx = idx

        async def __aenter__(self):
            if self._idx == 1:
                return _WakeES()
            return _FakeFrameSource([{"id": "9-0", "data": {"type": "final", "text": "after-wake"}}])

        async def __aexit__(self, *a):
            return False

    def _connect(client, method, url, headers=None, **kw):
        connects["n"] += 1
        seen_headers.append(dict(headers or {}))
        return _Ctx(connects["n"])

    monkeypatch.setattr(S, "aconnect_sse", _connect)

    async def _run():
        got = []
        async for frame in stream_frames(
            "shared-client", "s1", _default_headers_provider, start_id="7-0",
            on_retry=lambda a, d: retries.append(a),
            silence_limit=75.0, wake_interval=0.005,
            _wall=lambda: clock["wall"], _mono=lambda: clock["mono"],
        ):
            got.append(frame)
            if frame.get("type") == "final":
                break
        return got

    got = asyncio.run(_run())
    assert [f["type"] for f in got] == ["final"]
    assert closed_resps == [True]
    assert closed_idle == ["shared-client"]
    assert retries == []  # immediate reconnect without backoff penalty
    assert seen_headers[1]["Last-Event-ID"] == "7-0"


async def test_401_passes_stale_access_token_to_force_refresh(monkeypatch):
    import webbee.stream as S

    state = {"tok": "tok-old", "stale": []}
    connects = {"n": 0}

    async def headers():
        return {"Authorization": f"Bearer {state['tok']}"}

    async def force_refresh(stale_access_token=None):
        state["stale"].append(stale_access_token)
        state["tok"] = "tok-fresh"
        return state["tok"]

    def _connect(client, method, url, headers=None, **kw):
        connects["n"] += 1
        if connects["n"] == 1:
            return _FakeConnectCtx(_FakeStatusSource(401))
        return _FakeConnectCtx(_FakeFrameSource([{"id": "1-0", "data": {"type": "final", "text": "ok"}}]))

    monkeypatch.setattr(S, "aconnect_sse", _connect)
    monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)

    got = []
    async for frame in stream_frames(object(), "s1", headers, force_refresh=force_refresh):
        got.append(frame)
        if frame.get("type") == "final":
            break
    assert [f["type"] for f in got] == ["final"]
    assert state["stale"] == ["tok-old"]


async def test_403_html_waf_challenge_retries_as_transient(monkeypatch):
    import webbee.stream as S

    class _WafResp:
        status_code = 403
        headers = {"content-type": "text/html; charset=utf-8", "cf-mitigated": "challenge"}

        async def aread(self):
            return b"<!DOCTYPE html><html><title>Just a moment...</title></html>"

    class _WafES:
        response = _WafResp()

        async def aiter_sse(self):
            return
            yield

    connects = {"n": 0}

    def _connect(client, method, url, headers=None, **kw):
        connects["n"] += 1
        if connects["n"] == 1:
            return _FakeConnectCtx(_WafES())
        return _FakeConnectCtx(_FakeFrameSource([{"id": "2-0", "data": {"type": "final", "text": "recovered"}}]))

    monkeypatch.setattr(S, "aconnect_sse", _connect)
    monkeypatch.setattr(S, "_BACKOFF_BASE", 0.001)

    async def headers():
        return {"Authorization": "Bearer tok"}

    got = []
    async for frame in stream_frames(object(), "s1", headers):
        got.append(frame)
        if frame.get("type") == "final":
            break
    assert connects["n"] == 2
    assert [f["type"] for f in got] == ["final"]



