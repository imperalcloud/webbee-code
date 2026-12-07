"""One-executor client tests: per-process instance_id, per-conversation flock,
stream `superseded` termination, 409 handling on /result & /ack, idle-poller
pause while superseded, /takeover + UI status, tab-restore skip for held
sessions, and headless secondary-window slot isolation."""
from __future__ import annotations

import asyncio
import re

import pytest

from webbee import instance_lock as IL
from webbee.commands import CommandContext, dispatch
from webbee.config import Config
from webbee.session import AgentSession
from webbee.slots import SessionSlot
from webbee.stream import stream_frames
from webbee.tui import build_toolbar


class _FakeSink:
    def __init__(self) -> None:
        self.notes: list[str] = []
        self.turns: list[str] = []
        self._busy = False

    def note(self, msg: str) -> None:
        self.notes.append(msg)

    def begin_turn(self) -> None:
        self._busy = True

    def end_turn(self, text: str) -> None:
        self._busy = False
        self.turns.append(text)

    def is_busy(self) -> bool:
        return self._busy

    def consent_pending(self) -> bool:
        return False

    def abort(self) -> None:
        self._busy = False


async def _tok() -> str:
    return "tok-test"


def _cfg() -> Config:
    return Config(api_url="http://gw.test", panel_url="http://panel.test")


# ── 1. Instance ID & per-conversation flock ──────────────────────────────────

def test_instance_id_is_stable_and_matches_gateway_pattern():
    a = IL.get_instance_id()
    b = IL.get_instance_id()
    assert a == b
    assert re.fullmatch(r"[A-Za-z0-9._-]{3,64}", a)


def test_session_lock_acquire_conflict_probe_and_release():
    sid = "marathon-imp_u_TEST-r1234567890ab-s111111"
    assert IL.is_session_held(sid) is False

    lock1 = IL.acquire_session(sid)
    assert lock1.held is False
    assert IL.is_session_held(sid) is True

    lock2 = IL.acquire_session(sid)
    assert lock2.held is True
    assert lock2.holder.get("pid") == __import__("os").getpid()
    assert f"pid {__import__('os').getpid()}" in lock2.holder_label()
    lock2.close()  # harmless no-op

    # Different session id never collides
    other = IL.acquire_session("marathon-imp_u_TEST-r1234567890ab-s222222")
    assert other.held is False
    other.close()

    lock1.close()
    assert IL.is_session_held(sid) is False

    # Empty session_id is a no-op
    empty = IL.acquire_session("")
    assert empty.held is False
    assert IL.is_session_held("") is False


# ── 2. stream_frames stops cleanly on `superseded` (no reconnect loop) ──────

def test_stream_frames_terminates_cleanly_on_superseded(monkeypatch):
    import webbee.stream as S

    connects = []

    class _SSE:
        def __init__(self, sid, data):
            self.id = sid
            self._data = data

        def json(self):
            return self._data

    class _ES:
        async def aiter_sse(self):
            yield _SSE("1-0", {"type": "superseded", "reason": "another_terminal", "session_id": "s1"})

    class _Ctx:
        async def __aenter__(self):
            return _ES()

        async def __aexit__(self, *a):
            return False

    def _connect(client, method, url, headers=None, **kw):
        connects.append(dict(headers or {}))
        return _Ctx()

    monkeypatch.setattr(S, "aconnect_sse", _connect)

    async def _headers():
        return {"Authorization": "Bearer t", "X-Webbee-Instance": "wb-1-abc"}

    async def _run():
        got = []
        async for frame in stream_frames(object(), "s1", _headers, start_id="0-0"):
            got.append(frame)
        return got

    frames = asyncio.run(_run())
    assert len(frames) == 1
    assert frames[0]["type"] == "superseded"
    assert len(connects) == 1
    assert connects[0]["X-Webbee-Instance"] == "wb-1-abc"


# ── 3. AgentSession: headers, superseded frame, 409, local flock, takeover ──

def test_session_executor_headers_include_instance_id_and_cancel_omits_it():
    sess = AgentSession(_cfg(), _tok, ".", instance_id="wb-42-deadbeef")
    plain = asyncio.run(sess._headers())
    exec_h = asyncio.run(sess._executor_headers())
    assert "X-Webbee-Instance" not in plain
    assert exec_h["X-Webbee-Instance"] == "wb-42-deadbeef"
    assert exec_h["Authorization"] == "Bearer tok-test"


def test_serve_stream_handles_superseded_frame_and_releases_lock(monkeypatch):
    import webbee.stream as S

    seen_headers = []

    async def _fake_stream(client, sid, headers_provider, **kw):
        seen_headers.append(await headers_provider())
        yield {"type": "superseded", "session_id": sid, "reason": "another_terminal"}

    monkeypatch.setattr(S, "stream_frames", _fake_stream)

    sess = AgentSession(_cfg(), _tok, ".", instance_id="wb-10-aaaaaaaa")
    sink = _FakeSink()
    sid = "marathon-imp_u_TEST-rabcdef123456-s001"
    out = asyncio.run(sess._serve_stream(sink, object(), sid, "0-0", "t1", executor=object()))

    assert out == ""
    assert sess.superseded is True
    assert sess.last_end == "superseded"
    assert IL.is_session_held(sid) is False
    assert seen_headers and seen_headers[0]["X-Webbee-Instance"] == "wb-10-aaaaaaaa"
    assert any("this session continued in another terminal" in n for n in sink.notes)


def test_serve_stream_refuses_when_local_flock_already_held_unless_takeover(monkeypatch):
    import webbee.stream as S

    stream_calls = []

    async def _fake_stream(client, sid, headers_provider, **kw):
        stream_calls.append(sid)
        yield {"type": "final", "text": "reclaimed!"}

    monkeypatch.setattr(S, "stream_frames", _fake_stream)

    sid = "marathon-imp_u_TEST-rabcdef123456-s002"
    holder = IL.acquire_session(sid)
    assert holder.held is False
    try:
        sess = AgentSession(_cfg(), _tok, ".", instance_id="wb-20-bbbbbbbb")
        sink = _FakeSink()

        # Normal stream attempt refuses without hitting gateway
        out1 = asyncio.run(sess._serve_stream(sink, object(), sid, "0-0", "t1", executor=object()))
        assert out1 == ""
        assert sess.superseded is True
        assert sess.last_end == "locked_locally"
        assert stream_calls == []
        assert any("/takeover" in n and f"pid {__import__('os').getpid()}" in n for n in sink.notes)

        # Explicit force_takeover bypasses local flock and connects
        out2 = asyncio.run(
            sess._serve_stream(sink, object(), sid, "0-0", "t2", executor=object(), force_takeover=True)
        )
        assert out2 == "reclaimed!"
        assert sess.superseded is False
        assert stream_calls == [sid]
    finally:
        holder.close()


def test_post_result_and_ack_409_marks_superseded_without_retrying():
    class _Resp409:
        status_code = 409
        reason_phrase = "Conflict"

    class _Client:
        def __init__(self):
            self.calls = []

        async def post(self, url, json=None, headers=None):
            self.calls.append((url, json, dict(headers or {})))
            return _Resp409()

    sid = "marathon-imp_u_TEST-rabcdef123456-s003"
    sess = AgentSession(_cfg(), _tok, ".", instance_id="wb-30-cccccccc")
    sess._result_delays = (0.001, 0.001)
    sess._ack_delays = (0.001,)
    assert sess.acquire_session_lock(sid) is True
    assert IL.is_session_held(sid) is True

    client = _Client()
    sink = _FakeSink()
    ok = asyncio.run(sess._post_result(client, sid, {"req_id": "r1", "result": {"ok": True}}, sink=sink, tool="bash"))
    assert ok is False
    assert sess.superseded is True
    assert IL.is_session_held(sid) is False
    # Exactly ONE POST — never retried and never sent fallback failure note
    assert len(client.calls) == 1
    assert client.calls[0][2]["X-Webbee-Instance"] == "wb-30-cccccccc"

    # Same for _post_ack
    sess2 = AgentSession(_cfg(), _tok, ".", instance_id="wb-31-dddddddd")
    client2 = _Client()
    ok_ack = asyncio.run(sess2._post_ack(client2, sid, "r2"))
    assert ok_ack is False
    assert sess2.superseded is True
    assert len(client2.calls) == 1
    assert client2.calls[0][2]["X-Webbee-Instance"] == "wb-31-dddddddd"


# ── 4. Idle steer poller pauses while superseded ─────────────────────────────

def test_poll_idle_steer_pauses_while_superseded(monkeypatch):
    import webbee.thread as TH
    from webbee.steer import poll_idle_steer

    fetches = []

    async def _fake_fetch(cfg, tp, sid, **kw):
        fetches.append(sid)
        return {"items": [{"text": "hi", "surface": "telegram", "iid": "1"}]}

    monkeypatch.setattr(TH, "fetch_pending_steer", _fake_fetch)

    async def _run():
        task = asyncio.create_task(
            poll_idle_steer(
                _cfg(),
                _tok,
                workspace=".",
                is_busy=lambda: False,
                live_session_id=lambda: "marathon-u-r1",
                submit=lambda *a, **kw: asyncio.sleep(0),
                is_superseded=lambda: True,
                interval=0.005,
            )
        )
        await asyncio.sleep(0.03)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    assert fetches == []


# ── 5. Slash command, slot glyph, toolbar banner ─────────────────────────────

def test_takeover_command_slot_glyph_and_toolbar():
    ctx = CommandContext(
        mode="default", workspace=".", version="0.7.40", surface="terminal",
        logged_in=True, session_tokens=0, session_credits=0, git_branch="main",
    )
    res = dispatch("/takeover", ctx)
    assert res.handled is True
    assert res.action == "takeover"

    class _Ag:
        superseded = True

    slot = SessionSlot(kind="session", workspace=".", label="demo", pane=object(), sink=_FakeSink(), agent=_Ag())
    assert slot.status_glyph() == "⏸"

    tb = build_toolbar("default", 0, 0, busy=False, superseded=True)
    text = "".join(t for _, t in tb)
    assert "paused" in text and "/takeover" in text and "Ctrl+R" in text


# ── 6. Tab restore skips sessions held by another running window ─────────────

def test_restore_tabs_skips_session_held_by_another_window(tmp_path, monkeypatch):
    from webbee import tab_store
    from webbee.repl import restore_tabs

    monkeypatch.setattr(tab_store, "_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(tab_store, "_repo_key_for", lambda ws: "rk1")

    held_sid = "marathon-u-rrk1-sheld01"
    free_sid = "marathon-u-rrk1-sfree02"
    tab_store.save_tabs("/w", [
        tab_store.tab_record(session_id="marathon-u-rrk1-sboot", label="boot"),
        tab_store.tab_record(session_id=held_sid, label="in-use"),
        tab_store.tab_record(session_id=free_sid, label="free"),
    ], "u")

    class _S:
        def __init__(self):
            self.label = ""
            self.label_pinned = False
            self.draft = ""
            self.draft_cursor = 0

    class _Mgr:
        def __init__(self):
            self.slots = []

        def add(self, s):
            self.slots.append(s)
            return len(self.slots) - 1

    holder = IL.acquire_session(held_sid)
    assert holder.held is False
    try:
        mgr = _Mgr()

        async def _mk(rec):
            return _S()

        async def _live():
            return [{"session_id": held_sid}, {"session_id": free_sid}]

        opened = asyncio.run(restore_tabs("/w", mgr, _mk, sessions_fn=_live, imperal_id="u"))
        assert opened == 1
        assert [s.label for s in mgr.slots] == ["free"]
    finally:
        holder.close()


# ── 7. Headless secondary process acquires distinct slot_id ──────────────────

def test_run_headless_secondary_mints_slot_id_when_repo_lock_held(monkeypatch):
    from webbee.repl import run_headless
    import webbee.repl as R

    captured = {}

    class _FakeAgent:
        def __init__(self, cfg, tp, ws, mode, slot_id=""):
            captured["slot_id"] = slot_id

        async def run(self, task, sink, *, marathon=False, goal=""):
            return "done"

        def release_session_lock(self):
            captured["released"] = True

    class _Auth:
        async def ensure_access_token(self, cfg, force=False):
            return "tok"

    class _HeldLock:
        held = True
        closed = False

        def close(self):
            self.closed = True

    lock = _HeldLock()
    monkeypatch.setattr(IL, "acquire", lambda key: lock)
    monkeypatch.setattr(R, "AgentSession", _FakeAgent)

    sink = _FakeSink()
    out = asyncio.run(run_headless(_cfg(), "autopilot", "say hi", marathon=False, sink=sink, auth=_Auth()))
    assert out == "done"
    assert len(captured["slot_id"]) == 6
    assert captured.get("released") is True
    assert lock.closed is True


# ── 8. One active SSE stream per AgentSession + clean stream.aclose() ────────

def test_serve_stream_serializes_concurrent_calls_and_closes_stream(monkeypatch, tmp_path):
    import webbee.stream as ST

    active = 0
    max_active = 0
    closed = 0
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    async def fake_stream(client, sid, headers, start_id="0-0", **kw):
        nonlocal active, max_active, closed
        active += 1
        max_active = max(max_active, active)
        try:
            if not first_entered.is_set():
                first_entered.set()
                await release_first.wait()
            yield {"type": "final", "text": "ok", "task_id": "t1"}
        finally:
            active -= 1
            closed += 1

    monkeypatch.setattr(ST, "stream_frames", fake_stream)
    agent = AgentSession(_cfg(), _tok, str(tmp_path), mode="autopilot")

    async def _run_both():
        class _Exec:
            def cancel_running(self):
                pass
        t1 = asyncio.create_task(
            agent._serve_stream(_FakeSink(), None, "marathon-u-r1-s1", "0-0", "t1", _Exec())
        )
        await first_entered.wait()
        t2 = asyncio.create_task(
            agent._serve_stream(_FakeSink(), None, "marathon-u-r1-s1", "0-0", "t1", _Exec())
        )
        await asyncio.sleep(0.02)
        assert max_active == 1
        release_first.set()
        return await asyncio.gather(t1, t2)

    r1, r2 = asyncio.run(_run_both())
    assert r1 == "ok" and r2 == "ok"
    assert max_active == 1
    assert closed == 2
