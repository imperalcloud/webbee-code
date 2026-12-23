"""The terminal says it TOOK a request before it runs it (the kernel's rule 5, 2026-11-26).

Live 2026-11-26: a bash request was published and never answered; its session stood 18 minutes -- between "the
kernel sent it" and "the client began" there was no fact. A request frame that asks for the word (``ack``) is
answered at once through the door a result takes; a frame that does not ask is run as before; a request of
another turn is neither run nor acknowledged -- so the kernel hears in seconds that nobody took it."""
import asyncio

from tests.test_session import _FakeCfg


def _run(monkeypatch, frames, post_ack_raises=False):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root})

    class _Imperal:
        def __init__(self, cfg, token_provider): pass
        async def whoami(self): return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _Imperal)
    events = []

    class _Exec:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None): pass
        def run(self, tool, args):
            events.append(("run", tool))
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _Exec)

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        for f in frames:
            yield f

    monkeypatch.setattr(ST, "stream_frames", _stream)

    class _Resp:
        def __init__(self, body): self.status_code, self._b = 200, body
        def raise_for_status(self): pass
        def json(self): return self._b

    class _Client:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, path, headers=None, json=None, **kw):
            if path == "/v1/agent/sessions":
                return _Resp({"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"})
            res = (json or {}).get("result") or {}
            if res.get("state") == "ack":
                events.append(("ack", json["req_id"]))
                if post_ack_raises:
                    raise RuntimeError("gateway down")
            else:
                events.append(("result", json["req_id"], res.get("ok")))
            return _Resp({})

    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    class _Sink:
        def tool_start(self, *a): ...
        def tool_result(self, *a, **k): ...
        def progress(self, *a): ...
        def usage(self, *a): ...
        def foreign_turn(self, *a): ...

    async def token():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token, workspace_root=".")
    out = asyncio.run(sess.run("do it", _Sink()))
    return out, events


def test_a_request_that_asks_is_acknowledged_before_it_runs(monkeypatch):
    out, ev = _run(monkeypatch, [
        {"type": "tool_request", "task_id": "OURS", "req_id": "r1", "tool": "read_file", "args": {}, "ack": 1},
        {"type": "final", "task_id": "OURS", "text": "done"}])
    assert out == "done"
    assert ev == [("ack", "r1"), ("run", "read_file"), ("result", "r1", True)]


def test_a_request_that_does_not_ask_runs_as_before(monkeypatch):
    _, ev = _run(monkeypatch, [
        {"type": "tool_request", "task_id": "OURS", "req_id": "r1", "tool": "read_file", "args": {}},
        {"type": "final", "task_id": "OURS", "text": "done"}])
    assert ev == [("run", "read_file"), ("result", "r1", True)]


def test_a_request_sent_again_is_answered_with_its_result_not_run_or_acknowledged_twice(monkeypatch):
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T
    import httpx
    import imperal_mcp.client as ic

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root})

    class _Imperal:
        def __init__(self, cfg, token_provider): pass
        async def whoami(self): return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _Imperal)
    events = []
    first_result_posted = asyncio.Event()

    class _Exec:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None): pass
        def run(self, tool, args):
            events.append(("run", tool))
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _Exec)

    req = {"type": "tool_request", "task_id": "OURS", "req_id": "r1", "tool": "read_file", "args": {}, "ack": 1}

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield req
        await asyncio.wait_for(first_result_posted.wait(), timeout=2.0)
        yield dict(req)
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _stream)

    class _Resp:
        def __init__(self, body): self.status_code, self._b = 200, body
        def raise_for_status(self): pass
        def json(self): return self._b

    class _Client:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, path, headers=None, json=None, **kw):
            if path == "/v1/agent/sessions":
                return _Resp({"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"})
            res = (json or {}).get("result") or {}
            if res.get("state") == "ack":
                events.append(("ack", json["req_id"]))
            else:
                events.append(("result", json["req_id"], res.get("ok")))
                first_result_posted.set()
            return _Resp({})

    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    class _Sink:
        def tool_start(self, *a): ...
        def tool_result(self, *a, **k): ...
        def progress(self, *a): ...
        def usage(self, *a): ...
        def foreign_turn(self, *a): ...

    async def token():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token, workspace_root=".")
    out = asyncio.run(sess.run("do it", _Sink()))
    assert out == "done"
    assert events == [("ack", "r1"), ("run", "read_file"), ("result", "r1", True), ("result", "r1", True)]


def test_duplicate_in_flight_request_re_acknowledges_without_running_twice(monkeypatch):
    """Point 4 (k126 local-tool-ack-park-v1): a re-sent tool_request while rid is still
    in_flight must send ack immediately every time, never run the tool twice, and repost
    the result once finished."""
    import threading
    import webbee.session as S
    import webbee.stream as ST

    started = threading.Event()
    release = threading.Event()
    events = []
    ack_count = {"n": 0}
    second_ack_sent = asyncio.Event()

    class _Exec:
        def run(self, tool, args):
            events.append(("run", tool))
            started.set()
            assert release.wait(5), "test never released in-flight tool"
            return {"ok": True, "content": "ran"}

    class _Client:
        async def post(self, url, json=None, headers=None):
            res = (json or {}).get("result") or {}
            if res.get("state") == "ack":
                ack_count["n"] += 1
                events.append(("ack", json["req_id"]))
                if ack_count["n"] >= 2:
                    second_ack_sent.set()
            else:
                events.append(("result", json["req_id"], res.get("ok")))
            return type("_R", (), {"status_code": 200, "reason_phrase": ""})()

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        req = {"type": "tool_request", "task_id": "OURS", "req_id": "r1", "tool": "read_file", "args": {}, "ack": 1}
        yield req
        while not started.is_set():
            await asyncio.sleep(0.01)
        yield dict(req)  # duplicate arrives while r1 is still in_flight
        await asyncio.wait_for(second_ack_sent.wait(), timeout=2.0)
        release.set()
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _stream)
    s = S.AgentSession(cfg=None, token_provider=None, workspace_root=".")

    async def _tok():
        return "tok"

    s.token_provider = _tok
    s._result_delays = (0.0,)
    s._ack_delays = (0.0,)
    sink = type("_S", (), {"tool_start": lambda *a: None, "tool_result": lambda *a, **k: None,
                           "progress": lambda *a: None, "note": lambda *a: None})()
    out = asyncio.run(s._serve_stream(sink, _Client(), "sid1", "0-0", "OURS", _Exec()))
    assert out == "done"
    assert events.count(("run", "read_file")) == 1
    assert events.count(("ack", "r1")) == 2
    assert events.count(("result", "r1", True)) == 2


def test_post_ack_retries_transient_status_and_401_refresh():
    import webbee.session as S

    s = S.AgentSession(cfg=None, token_provider=None, workspace_root=".")
    tokens = {"t": "old"}

    async def _tok():
        return tokens["t"]

    async def _refresh():
        tokens["t"] = "fresh"
        return "fresh"

    _tok.force_refresh = _refresh
    s.token_provider = _tok
    s._ack_delays = (0.0, 0.0)

    statuses = [502, 401, 200]
    seen_auth = []

    class _Client:
        async def post(self, url, json=None, headers=None):
            seen_auth.append((headers or {}).get("Authorization"))
            st = statuses.pop(0)
            return type("_R", (), {"status_code": st})()

    ok = asyncio.run(s._post_ack(_Client(), "sid1", "r1"))
    assert ok is True
    assert seen_auth == ["Bearer old", "Bearer old", "Bearer fresh"]


def test_a_request_of_another_turn_is_neither_run_nor_acknowledged(monkeypatch):
    _, ev = _run(monkeypatch, [
        {"type": "tool_request", "task_id": "OTHER", "req_id": "x1", "tool": "bash", "args": {}, "ack": 1},
        {"type": "final", "task_id": "OURS", "text": "done"}])
    assert ev == []                       # the kernel hears no word for x1: it says so in seconds, not in an hour


def test_a_word_that_could_not_be_sent_never_holds_the_tool_back(monkeypatch):
    _, ev = _run(monkeypatch, [
        {"type": "tool_request", "task_id": "OURS", "req_id": "r1", "tool": "read_file", "args": {}, "ack": 1},
        {"type": "final", "task_id": "OURS", "text": "done"}], post_ack_raises=True)
    assert ev == [("ack", "r1"), ("run", "read_file"), ("result", "r1", True)]


def test_long_tool_does_not_block_ack_or_execution_of_sibling_read(monkeypatch):
    """2026-11-29 live regression: 4 parallel view_image calls starved sibling acks past 3x15s
    when _serve_stream awaited each tool inline. A slow read tool must not delay acking or
    running a neighboring read-tier request."""
    import threading
    import webbee.session as S
    import webbee.stream as ST

    r1_started = threading.Event()
    r1_release = threading.Event()
    events = []

    class _Exec:
        def run(self, tool, args):
            tag = args.get("tag", tool)
            events.append(("start", tag))
            if tag == "slow":
                r1_started.set()
                assert r1_release.wait(5), "sibling never released slow tool"
            elif tag == "fast":
                r1_release.set()
            events.append(("done", tag))
            return {"ok": True, "content": f"ran {tag}"}

    class _Client:
        async def post(self, url, json=None, headers=None):
            res = (json or {}).get("result") or {}
            if res.get("state") == "ack":
                events.append(("ack", json["req_id"]))
            else:
                events.append(("result", json["req_id"], res.get("ok")))
            return type("_R", (), {"status_code": 200, "reason_phrase": ""})()

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "view_image", "args": {"tag": "slow"}, "ack": 1}
        while not r1_started.is_set():
            await asyncio.sleep(0.01)
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r2",
               "tool": "view_image", "args": {"tag": "fast"}, "ack": 1}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _stream)
    s = S.AgentSession(cfg=None, token_provider=None, workspace_root=".")

    async def _tok():
        return "tok"

    s.token_provider = _tok
    s._result_delays = (0.0,)
    sink = type("_S", (), {"tool_start": lambda *a: None, "tool_result": lambda *a, **k: None,
                           "progress": lambda *a: None, "note": lambda *a: None})()
    out = asyncio.run(s._serve_stream(sink, _Client(), "sid1", "0-0", "OURS", _Exec()))
    assert out == "done"
    # r2 was acknowledged AND completed while r1 was waiting on r1_release
    assert ("ack", "r2") in events
    assert events.index(("ack", "r2")) < events.index(("done", "slow"))
    assert events.index(("done", "fast")) < events.index(("done", "slow"))


def test_write_tool_acks_immediately_while_waiting_for_in_flight_read(monkeypatch):
    """A write-tier tool arriving while a read-tier tool is still running must acknowledge
    immediately (never timing out the kernel ack), then wait for the read to finish before running."""
    import threading
    import webbee.session as S
    import webbee.stream as ST

    read_started = threading.Event()
    write_acked = threading.Event()
    events = []

    class _Exec:
        def run(self, tool, args):
            events.append(("start", tool))
            if tool == "read_file":
                read_started.set()
                assert write_acked.wait(5), "write_file was not acked while read_file was running"
            events.append(("done", tool))
            return {"ok": True, "content": f"ran {tool}"}

    class _Client:
        async def post(self, url, json=None, headers=None):
            res = (json or {}).get("result") or {}
            if res.get("state") == "ack":
                events.append(("ack", json["req_id"]))
                if json["req_id"] == "r2":
                    write_acked.set()
            else:
                events.append(("result", json["req_id"], res.get("ok")))
            return type("_R", (), {"status_code": 200, "reason_phrase": ""})()

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "read_file", "args": {}, "ack": 1}
        while not read_started.is_set():
            await asyncio.sleep(0.01)
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r2",
               "tool": "write_file", "args": {}, "ack": 1}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _stream)
    s = S.AgentSession(cfg=None, token_provider=None, workspace_root=".")

    async def _tok():
        return "tok"

    s.token_provider = _tok
    s._result_delays = (0.0,)
    sink = type("_S", (), {"tool_start": lambda *a: None, "tool_result": lambda *a, **k: None,
                           "progress": lambda *a: None, "note": lambda *a: None})()
    out = asyncio.run(s._serve_stream(sink, _Client(), "sid1", "0-0", "OURS", _Exec()))
    assert out == "done"
    assert events.index(("ack", "r2")) < events.index(("done", "read_file"))
    assert events.index(("done", "read_file")) < events.index(("start", "write_file"))


def test_silence_clock_does_not_trip_while_local_tool_runs(monkeypatch):
    """M7 silence guard must not end the turn while a local tool is executing in the background."""
    import time
    import webbee.session as S
    import webbee.stream as ST

    monkeypatch.setattr(S, "_KERNEL_QUIET_NOTE_S", 0.05)
    monkeypatch.setattr(S, "_KERNEL_QUIET_END_S", 0.15)
    notes = []

    class _Exec:
        def run(self, tool, args):
            time.sleep(0.25)
            return {"ok": True, "content": "slow ok"}

    class _Client:
        async def post(self, url, json=None, headers=None):
            return type("_R", (), {"status_code": 200, "reason_phrase": ""})()

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "bash", "args": {}}
        await asyncio.sleep(0.30)
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _stream)
    s = S.AgentSession(cfg=None, token_provider=None, workspace_root=".")

    async def _tok():
        return "tok"

    s.token_provider = _tok
    s._result_delays = (0.0,)
    sink = type("_S", (), {"tool_start": lambda *a: None, "tool_result": lambda *a, **k: None,
                           "progress": lambda *a: None, "note": lambda self, t: notes.append(t)})()
    out = asyncio.run(s._serve_stream(sink, _Client(), "sid1", "0-0", "OURS", _Exec()))
    assert out == "done"
    assert notes == []


def test_post_ack_and_result_stop_cleanly_on_410_without_fallback_note():
    """HTTP 410 (turn closed on gateway/kernel) must exit immediately without retries or bogus fallback POST."""
    import webbee.session as S

    s = S.AgentSession(cfg=None, token_provider=None, workspace_root=".")

    async def _tok():
        return "tok"

    s.token_provider = _tok
    s._ack_delays = (0.0, 0.0)
    s._result_delays = (0.0, 0.0)
    posts = []

    class _Client:
        async def post(self, url, json=None, headers=None):
            posts.append(json)
            return type("_R", (), {"status_code": 410, "reason_phrase": "Gone"})()

    assert asyncio.run(s._post_ack(_Client(), "sid1", "r1")) is False
    assert len(posts) == 1

    posts.clear()
    notes = []
    sink = type("_S", (), {"note": lambda self, t: notes.append(t)})()
    assert asyncio.run(s._post_result(_Client(), "sid1", {"req_id": "r1", "result": {"ok": True}}, sink=sink, tool="bash")) is False
    assert len(posts) == 1
    assert notes == []


def test_default_result_and_ack_retry_windows_are_patient():
    """Default retry budgets survive gateway deploys and short network drops (~85s result, >=3 ack retries)."""
    import webbee.session as S

    assert sum(S.AgentSession._result_delays) >= 80.0
    assert len(S.AgentSession._ack_delays) >= 3

