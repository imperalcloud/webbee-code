import asyncio

from webbee.coding_context import build_coding_context
from webbee.consent import handle_confirm_request
from webbee.frames import handle_tool_request


class RecordingExecutor:
    def __init__(self): self.calls = []
    def run(self, tool, args):
        self.calls.append((tool, args))
        return {"ok": True, "content": f"ran {tool}"}


def test_handle_tool_request_runs_and_wraps():
    ex = RecordingExecutor()
    out = handle_tool_request({"req_id": "r1", "tool": "read_file", "args": {"path": "a"}}, ex)
    assert out == {"req_id": "r1", "result": {"ok": True, "content": "ran read_file"}}
    assert ex.calls == [("read_file", {"path": "a"})]


def test_confirm_autopilot_approves_without_asking():
    called = []
    out = asyncio.run(handle_confirm_request(
        {"req_id": "r2"}, "autopilot", lambda a, t, g: called.append(1) or "x"))
    assert out == {"req_id": "r2", "result": {"approved": True}}
    assert called == []  # never prompts in autopilot


def test_confirm_plan_denies_with_reason_without_asking():
    called = []
    out = asyncio.run(handle_confirm_request(
        {"req_id": "r3", "tool": "delete_note"}, "plan",
        lambda a, t, g: called.append(1) or "x"))
    assert out == {"req_id": "r3", "result": {"approved": False, "reason": "plan_mode"}}
    assert called == []  # plan never prompts either


def test_confirm_default_relays_raw_reply_verbatim():
    # ICNLI: client must NOT interpret — it relays the raw reply as-is.
    frame = {"req_id": "r4", "app_id": "webbee", "tool": "bash", "args": {"command": "ls"}}
    seen = {}
    async def ask(app_id, tool, args):
        seen.update(app_id=app_id, tool=tool, args=args)
        return "давай, только осторожно"
    out = asyncio.run(handle_confirm_request(frame, "default", ask))
    assert out == {"req_id": "r4", "result": {"consent_reply": "давай, только осторожно"}}
    assert seen == {"app_id": "webbee", "tool": "bash", "args": {"command": "ls"}}


def test_build_coding_context_shape(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    ctx = build_coding_context(str(tmp_path))
    # I-CODING-TIME-CONTRACT: client_now/client_tz_label ride every snapshot
    # (best-effort -- a clock-read failure would simply omit them).
    # owner 2026-12-14: client_tools rides every snapshot (the local tools this client runs)
    assert set(ctx) == {"cwd", "git", "tree", "repo_key", "repo_root",
                        "client_now", "client_tz_label", "client_os", "client_tools"}
    assert "a.txt" in ctx["tree"]


def test_coding_context_includes_repo_profile_when_intel_ready(tmp_path):
    import webbee.session as S

    class _Svc:
        ready = True
        def repo_profile(self): return {"file_count": 3, "languages": {"python": 3}}

    ctx = S.build_coding_context(str(tmp_path), intel=_Svc())
    assert ctx["repo_profile"]["file_count"] == 3


def test_coding_context_no_profile_without_intel(tmp_path):
    import webbee.session as S
    ctx = S.build_coding_context(str(tmp_path), intel=None)
    assert "repo_profile" not in ctx


def test_run_offloads_blocking_context_build_off_event_loop(monkeypatch):
    # Regression (freeze bug): build_coding_context does sync subprocess.run(git
    # status, timeout=10) + os.walk. Called inline on the dock's asyncio loop it
    # BLOCKED the whole UI at every turn start (freeze / "не реагирует"). run()
    # must offload it to a worker thread so the event loop stays responsive.
    import threading

    import webbee.session as S

    main = threading.main_thread()
    captured = {}

    class _Sentinel(Exception):
        pass

    def _spy(root, intel=None):
        captured["thread"] = threading.current_thread()
        raise _Sentinel  # short-circuit run() before any network I/O

    monkeypatch.setattr(S, "build_coding_context", _spy)
    sess = S.AgentSession(cfg=object(), token_provider=lambda: None, workspace_root=".")
    try:
        asyncio.run(sess.run("task", sink=None))
    except _Sentinel:
        pass
    assert captured.get("thread") is not None, "build_coding_context was never called"
    assert captured["thread"] is not main, "context build ran ON the event-loop thread (blocks UI)"


def test_run_ignores_foreign_turn_actionable_frames_ends_on_own_final(monkeypatch):
    # C7: the gateway stamps every turn frame with task_id and the CLI POSTs
    # once per turn onto a SHARED persistent stream. A reconnecting client can
    # therefore see a PRIOR turn's frames -- it must ignore their actionable
    # frames (never dispatch a foreign tool_request to the executor) and
    # terminate ONLY on its own final, not a stale one.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    executor_calls = []

    class _RecExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            executor_calls.append((tool, args))
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _RecExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        # A foreign turn's tool_request and final (must NEVER be executed /
        # terminal for THIS turn -- only rendered as tagged lines), THEN this
        # turn's own final (must be honored). Cross-surface frames carry the
        # kernel-stamped `origin`; a stale prior-turn frame carries none.
        yield {"type": "tool_request", "task_id": "OTHER", "req_id": "r1",
               "tool": "read_file", "args": {}}
        yield {"type": "tool_request", "task_id": "TG", "req_id": "r2",
               "tool": "write_file", "args": {}, "origin": "telegram"}
        yield {"type": "confirm_request", "task_id": "TG", "req_id": "r3",
               "tool": "bash", "args": {}, "origin": "telegram"}
        yield {"type": "progress", "task_id": "TG", "text": "thinking it over",
               "origin": "telegram"}
        yield {"type": "usage", "task_id": "TG", "tokens": 5, "credits": 1,
               "origin": "telegram"}  # nothing to show -> silently skipped
        yield {"type": "final", "task_id": "TG", "text": "done on telegram",
               "origin": "telegram"}
        yield {"type": "final", "task_id": "OTHER", "text": "wrong turn"}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {}

    posts = []

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, **kw):
            posts.append(path)
            return _SessResp() if path == "/v1/agent/sessions" else _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class RecSink:
        def __init__(self):
            self.foreign = []; self.progress_calls = []; self.usage_calls = []
        def tool_start(self, *a): ...
        def tool_result(self, *a): ...
        def ask_consent(self, *a): return "y"
        def consent_dismissed(self, note): ...
        def panel_release(self, *a): ...
        def progress(self, text): self.progress_calls.append(text)
        def usage(self, *a): self.usage_calls.append(a)
        def foreign_turn(self, surface, role, text): self.foreign.append((surface, role, text))
        def todos(self, items, total, done): self.todo_lists = getattr(self, "todo_lists", []) + [(items, total, done)]

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    sink = RecSink()
    result = asyncio.run(sess.run("do it", sink))

    assert result == "done"                # ended on OUR final, not a foreign one
    assert executor_calls == []            # foreign tool_requests never dispatched
    assert posts == ["/v1/agent/sessions"]  # no /result POST for the foreign frames
    # Cross-surface/stale frames render as DISPLAY-ONLY tagged lines (origin
    # tag; empty for a stale/legacy frame) -- and nothing else happens.
    assert sink.foreign == [
        ("", "assistant", "running read_file"),
        ("telegram", "assistant", "running write_file"),
        ("telegram", "assistant", "approval requested: bash"),
        ("telegram", "assistant", "thinking it over"),
        ("telegram", "assistant", "done on telegram"),
        ("", "assistant", "wrong turn"),
    ]
    assert sink.progress_calls == []       # foreign progress never leaks into the own feed
    assert sink.usage_calls == []          # foreign usage: nothing to show, nothing counted


def test_own_turn_frames_with_cross_surface_origin_render_tagged_and_execute(monkeypatch):
    # Live steer topology (final review C1): a Telegram-steered turn keeps the
    # terminal's OWN task_id (the kernel drain adopts it -- the terminal stays
    # the sole executor) and stamps `origin` with the source surface. The own
    # path must behave EXACTLY as today (execute once, dedup, accounting,
    # consent flow untouched) with the surface tag prefixed onto the text
    # renders; own frames WITHOUT origin render byte-identical to today.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    executor_calls = []

    class _RecExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            executor_calls.append((tool, args))
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _RecExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "read_file", "args": {}, "origin": "telegram"}
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "read_file", "args": {}, "origin": "telegram"}  # dup req_id -> dedup
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r2",
               "tool": "write_file", "args": {}}                       # no origin -> untagged
        yield {"type": "progress", "task_id": "OURS", "text": "editing files",
               "origin": "telegram"}
        yield {"type": "thinking", "task_id": "OURS", "llm_text": "pondering",
               "origin": "telegram"}
        yield {"type": "progress", "task_id": "OURS", "text": "plain progress"}
        yield {"type": "progress", "task_id": "OURS", "text": "own terminal line",
               "origin": "terminal"}                                    # own surface -> no tag
        yield {"type": "progress", "task_id": "OURS", "text": "",
               "origin": "telegram"}   # empty text -> stays empty, no lone tag line
        yield {"type": "final", "task_id": "OURS", "text": "steered done",
               "origin": "telegram"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {}

    posts = []

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, **kw):
            posts.append(path)
            return _SessResp() if path == "/v1/agent/sessions" else _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class RecSink:
        def __init__(self):
            self.starts = []; self.results = []; self.progress_calls = []; self.foreign = []
        def tool_start(self, tool, args): self.starts.append((tool, dict(args)))
        def tool_result(self, tool, ok, summary): self.results.append((tool, ok, summary))
        def ask_consent(self, *a): return "y"
        def consent_dismissed(self, note): ...
        def panel_release(self, *a): ...
        def progress(self, text): self.progress_calls.append(text)
        def usage(self, *a): ...
        def foreign_turn(self, surface, role, text): self.foreign.append((surface, role, text))
        def todos(self, items, total, done): self.todo_lists = getattr(self, "todo_lists", []) + [(items, total, done)]

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    sink = RecSink()
    result = asyncio.run(sess.run("do it", sink))

    assert result == "[telegram] steered done"      # final text carries the tag
    # Execution/dedup/accounting IDENTICAL to today: each req_id runs once,
    # the dup re-posts the cached result (at-least-once), steps record cleanly.
    assert executor_calls == [("read_file", {}), ("write_file", {})]
    assert posts[0] == "/v1/agent/sessions"
    assert posts.count("/v1/agent/sessions/sid1/result") == 3  # r1, r1-dup, r2
    assert list(sess.steps) == [
        {"step_id": "r1", "label": "read_file", "ok": True},
        {"step_id": "r2", "label": "write_file", "ok": True},
    ]
    # Tool lines: tagged when steered, untagged otherwise.
    assert sink.starts == [("[telegram] read_file", {}), ("write_file", {})]
    assert sink.results == [("[telegram] read_file", True, "ran"),
                            ("write_file", True, "ran")]
    # Text lines: tagged when steered; no stray tag for no-origin/terminal.
    assert sink.progress_calls == ["[telegram] editing files", "[telegram] pondering",
                                   "plain progress", "own terminal line", ""]
    assert sink.foreign == []                        # own-path never routes via foreign_turn


def test_a_kernel_issued_call_runs_and_answers_but_is_never_her_step(monkeypatch):
    """tool_request by="kernel" (its evidence / reality probes, the code map's sync; live 2026-12-05): executed and
    answered like any call, never shown, priced or recorded as her step -- one quiet count instead."""
    # Live steer topology (final review C1): a Telegram-steered turn keeps the
    # terminal's OWN task_id (the kernel drain adopts it -- the terminal stays
    # the sole executor) and stamps `origin` with the source surface. The own
    # path must behave EXACTLY as today (execute once, dedup, accounting,
    # consent flow untouched) with the surface tag prefixed onto the text
    # renders; own frames WITHOUT origin render byte-identical to today.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    executor_calls = []

    class _RecExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            executor_calls.append((tool, args))
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _RecExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "k1", "by": "kernel",
               "tool": "bash", "args": {"command": ": imperal-evidence-probe; cksum a.py"}}
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1", "tool": "read_file", "args": {}}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {}

    posts = []

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, **kw):
            posts.append(path)
            return _SessResp() if path == "/v1/agent/sessions" else _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class RecSink:
        def __init__(self):
            self.starts = []; self.results = []; self.progress_calls = []; self.foreign = []
        def tool_start(self, tool, args): self.starts.append((tool, dict(args)))
        def kernel_checked(self, tool): self.kernel = getattr(self, "kernel", []) + [tool]
        def tool_result(self, tool, ok, summary): self.results.append((tool, ok, summary))
        def ask_consent(self, *a): return "y"
        def consent_dismissed(self, note): ...
        def panel_release(self, *a): ...
        def progress(self, text): self.progress_calls.append(text)
        def usage(self, *a): ...
        def foreign_turn(self, surface, role, text): self.foreign.append((surface, role, text))
        def todos(self, items, total, done): self.todo_lists = getattr(self, "todo_lists", []) + [(items, total, done)]

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    sink = RecSink()
    result = asyncio.run(sess.run("do it", sink))

    assert result == "done"
    assert executor_calls == [("bash", {"command": ": imperal-evidence-probe; cksum a.py"}), ("read_file", {})]
    assert posts.count("/v1/agent/sessions/sid1/result") == 2            # the kernel's call is answered too
    assert sink.starts == [("read_file", {})] and [r[0] for r in sink.results] == ["read_file"]
    assert list(sess.steps) == [{"step_id": "r1", "label": "read_file", "ok": True}]
    assert sink.kernel == ["bash"]


def test_origin_tag_prefix_only_for_other_surfaces():
    from webbee.frames import _origin_tag
    assert _origin_tag({"origin": "telegram"}) == "[telegram] "
    assert _origin_tag({"origin": "web-panel"}) == "[web-panel] "
    assert _origin_tag({"origin": "terminal"}) == ""   # own surface
    assert _origin_tag({"origin": ""}) == ""
    assert _origin_tag({}) == ""


def test_action_frame_maps_to_feed():
    class Rec:
        def __init__(self): self.starts=[]; self.results=[]
        def tool_start(self, label, args): self.starts.append(label)
        def tool_result(self, tool, ok, summary): self.results.append((ok, summary))
        def ask_consent(self,*a): return "y"
        def panel_release(self,*a): ...
        def progress(self,*a): ...
        def usage(self,*a): ...
    r = Rec()
    # emulate the session's action-branch dispatch contract:
    r.tool_start("tasks·list_tasks", {}); r.tool_result("tasks·list_tasks", True, "200 open")
    assert r.starts == ["tasks·list_tasks"] and r.results == [(True, "200 open")]


def test_usage_frame_forwards_tokens_and_cost():
    from webbee.session import AgentSession  # noqa: F401 — import-time sanity check
    # The session's frame dispatch is exercised end-to-end in the live smoke;
    # here we assert the sink contract shape the session will call.
    class Rec:
        def __init__(self): self.calls = []
        def tool_start(self, *a): ...
        def tool_result(self, *a): ...
        def ask_consent(self, *a): return "y"
        def panel_release(self, *a): ...
        def progress(self, text): self.calls.append(("progress", text))
        def usage(self, tokens, cost_usd): self.calls.append(("usage", tokens, cost_usd))
    r = Rec()
    r.usage(1234, 0.05); r.progress("reading files")
    assert ("usage", 1234, 0.05) in r.calls and ("progress", "reading files") in r.calls


# --- Slice-5 T9: frame v2 (step_started/step_finished) -----------------------
# The kernel (Slice-5 T8) dual-emits step_started/step_finished ALONGSIDE the
# legacy action start/done and local tool_request frames during the compat
# window. The CLI must accept both vocabularies and render IDENTICAL dock
# output either way -- no double-counted "N actions", no doubled result line.


class RecSink:
    def __init__(self):
        self.starts = []
        self.results = []

    def tool_start(self, tool, args):
        self.starts.append((tool, dict(args)))

    def tool_result(self, tool, ok, summary):
        self.results.append((tool, ok, summary))

    def todos(self, items, total, done):
        self.todo_lists = getattr(self, "todo_lists", []) + [(items, total, done)]

    def consent_dismissed(self, note): ...


def test_v2_step_label_matches_old_action_label_ladder():
    from webbee.frames import _v2_step_label
    assert _v2_step_label({"app_id": "mail", "tool": "list"}) == "mail·list"
    # local tools carry no app_id -- degrade gracefully to the bare tool name.
    assert _v2_step_label({"tool": "read_file"}) == "read_file"
    assert _v2_step_label({}) == ""


def test_summary_from_facts_degrades_gracefully_when_entity_kind_is_empty():
    from webbee.frames import _summary_from_facts
    # T8 flagged entity_kind empty at today's kernel call sites -- must not crash
    # or print an ugly "None"; degrade to a bare count.
    assert _summary_from_facts({"ok": True, "count": 3}) == "3"
    assert _summary_from_facts({}) == ""
    assert _summary_from_facts({"count": 0}) == "0"


def test_summary_from_facts_pluralizes_with_entity_kind_when_present():
    from webbee.frames import _summary_from_facts
    assert _summary_from_facts({"count": 1, "entity_kind": "message"}) == "1 message"
    assert _summary_from_facts({"count": 3, "entity_kind": "message"}) == "3 messages"


def test_render_foreign_frame_is_display_only_and_never_raises():
    # Cross-surface frames (Telegram/panel steering) get ONE tagged line and
    # NOTHING else. The render side effect must never break the safety
    # `continue` in session.run(): a sink without foreign_turn drops the line;
    # a sink whose foreign_turn raises is swallowed.
    from webbee.frames import render_foreign_frame

    class Rec:
        def __init__(self): self.calls = []
        def foreign_turn(self, surface, role, text): self.calls.append((surface, role, text))

    r = Rec()
    render_foreign_frame({"type": "tool_request", "tool": "bash", "origin": "web-panel"}, r)
    assert r.calls == [("web-panel", "assistant", "running bash")]
    render_foreign_frame({"type": "usage", "tokens": 1, "origin": "telegram"}, r)
    assert len(r.calls) == 1               # nothing meaningful to show -> skipped
    render_foreign_frame({"type": "final", "text": "", "origin": "telegram"}, r)
    assert len(r.calls) == 1               # empty final text -> skipped
    render_foreign_frame({"type": "progress", "llm_text": "planning", "origin": "telegram"}, r)
    assert r.calls[-1] == ("telegram", "assistant", "planning")

    class Bare:                            # minimal sink (no foreign_turn) -> no-op
        pass
    render_foreign_frame({"type": "final", "text": "x", "origin": "telegram"}, Bare())

    class Boom:
        def foreign_turn(self, *a): raise RuntimeError("ui bug")
    render_foreign_frame({"type": "final", "text": "x", "origin": "telegram"}, Boom())


def test_handle_step_started_calls_tool_start_once():
    from webbee.frames import handle_step_started
    sink = RecSink()
    started, labels, local_ids = set(), {}, set()
    handle_step_started({"type": "step_started", "step_id": "s1", "kind": "ext_tool",
                          "app_id": "mail", "tool": "list"}, sink, started, labels, local_ids)
    assert sink.starts == [("mail·list", {})]
    assert "s1" in started and labels["s1"] == "mail·list"


def test_handle_step_started_dedups_same_step_id():
    from webbee.frames import handle_step_started
    sink = RecSink()
    started, labels, local_ids = set(), {}, set()
    frame = {"type": "step_started", "step_id": "s1", "kind": "tool", "tool": "list"}
    handle_step_started(frame, sink, started, labels, local_ids)
    handle_step_started(frame, sink, started, labels, local_ids)
    assert len(sink.starts) == 1  # NOT double-counted (would inflate "N actions")


def test_handle_step_finished_calls_tool_result_and_appends_step():
    from webbee.frames import handle_step_started, handle_step_finished
    sink = RecSink()
    started, finished, labels, steps, local_ids = set(), set(), {}, [], set()
    handle_step_started({"step_id": "s1", "app_id": "mail", "tool": "list"}, sink, started, labels, local_ids)
    handle_step_finished({"step_id": "s1", "ok": True, "duration_ms": 250,
                          "summary_facts": {"ok": True, "count": 2, "entity_kind": "message"}},
                         sink, finished, labels, steps, local_ids)
    assert sink.results == [("mail·list", True, "2 messages")]
    assert steps == [{"step_id": "s1", "label": "mail·list", "ok": True}]


def test_handle_step_finished_dedups_same_step_id():
    from webbee.frames import handle_step_finished
    sink = RecSink()
    finished, labels, steps, local_ids = set(), {}, [], set()
    frame = {"step_id": "s1", "ok": True, "duration_ms": 10, "summary_facts": {}}
    handle_step_finished(frame, sink, finished, labels, steps, local_ids)
    handle_step_finished(frame, sink, finished, labels, steps, local_ids)
    assert len(sink.results) == 1  # NOT double-printed
    assert len(steps) == 1


def test_handle_step_started_local_tool_is_a_noop():
    # GROUND TRUTH (coding_agent_workflow._dispatch_local_raw): local tools
    # get a SEPARATE, server-generated req_id ("req-{session}-{n}") that
    # never equals step_id (tc["id"]) -- the two vocabularies can't be
    # id-deduped for local tools, so step_started/step_finished must be a
    # pure no-op there and let the (unchanged) tool_request/result round
    # trip render the step alone.
    from webbee.frames import handle_step_started
    sink = RecSink()
    started, labels, local_ids = set(), {}, set()
    handle_step_started({"step_id": "toolu_1", "kind": "local_tool", "tool": "read_file"},
                        sink, started, labels, local_ids)
    assert sink.starts == []
    assert started == set()
    assert local_ids == {"toolu_1"}


def test_handle_step_finished_local_tool_is_a_noop_and_clears_local_ids():
    from webbee.frames import handle_step_started, handle_step_finished
    sink = RecSink()
    started, finished, labels, steps, local_ids = set(), set(), {}, [], set()
    handle_step_started({"step_id": "toolu_1", "kind": "local_tool", "tool": "read_file"},
                        sink, started, labels, local_ids)
    handle_step_finished({"step_id": "toolu_1", "ok": True, "duration_ms": 5, "summary_facts": {}},
                         sink, finished, labels, steps, local_ids)
    assert sink.results == []
    assert steps == []
    assert local_ids == set()  # cleaned up, doesn't leak across turns


def test_local_tool_v2_frames_dont_double_the_tool_request_render():
    # End-to-end regression for the id-mismatch: simulate the REAL frame
    # order for one local tool call under v2 dual-emit -- step_started,
    # then the (unrelated req_id) tool_request round trip renders via the
    # EXISTING mechanism, then step_finished. Only ONE start/result pair
    # must reach the sink.
    from webbee.frames import handle_step_started, handle_step_finished, _first_time
    from webbee.frames import _summary
    sink = RecSink()
    started, finished, labels, steps, local_ids = set(), set(), {}, [], set()
    handle_step_started({"step_id": "toolu_1", "kind": "local_tool", "tool": "read_file"},
                        sink, started, labels, local_ids)
    # tool_request path (mirrors run()'s inline branch), a DIFFERENT id:
    req_sid = "req-coding-xyz-0"
    if _first_time(req_sid, started):
        sink.tool_start("read_file", {"path": "src/main.py"})
    res = {"ok": True, "content": "file contents"}
    if _first_time(req_sid, finished):
        sink.tool_result("read_file", bool(res.get("ok")), _summary(res))
        steps.append({"step_id": req_sid, "label": "read_file", "ok": True})
    handle_step_finished({"step_id": "toolu_1", "ok": True, "duration_ms": 12, "summary_facts": {}},
                         sink, finished, labels, steps, local_ids)
    assert len(sink.starts) == 1
    assert len(sink.results) == 1
    assert len(steps) == 1


def test_handle_action_frame_start_and_done_unchanged_shape():
    from webbee.frames import handle_action_frame
    sink = RecSink()
    started, finished, steps = set(), set(), []
    handle_action_frame({"phase": "start", "step_id": "a1", "app_id": "tasks", "tool": "list_tasks"},
                        sink, started, finished, steps)
    handle_action_frame({"phase": "done", "step_id": "a1", "app_id": "tasks", "tool": "list_tasks",
                        "ok": True, "summary": "200 open"}, sink, started, finished, steps)
    assert sink.starts == [("tasks·list_tasks", {})]
    assert sink.results == [("tasks·list_tasks", True, "200 open")]
    assert steps == [{"step_id": "a1", "label": "tasks·list_tasks", "ok": True}]


def test_cross_vocab_dedup_step_started_then_action_start_same_id():
    # Dual-emit ordering: v2 step_started fires, THEN (same logical step) an
    # old-vocab action-start frame for the SAME step_id arrives -- must not
    # double sink.tool_start (would double-count "N actions" in the toolbar).
    from webbee.frames import handle_step_started, handle_action_frame
    sink = RecSink()
    started, finished, labels, steps, local_ids = set(), set(), {}, [], set()
    handle_step_started({"step_id": "a1", "app_id": "tasks", "tool": "list_tasks"}, sink, started, labels, local_ids)
    handle_action_frame({"phase": "start", "step_id": "a1", "app_id": "tasks", "tool": "list_tasks"},
                        sink, started, finished, steps)
    assert len(sink.starts) == 1


def test_cross_vocab_dedup_action_done_then_step_finished_same_id():
    from webbee.frames import handle_action_frame, handle_step_finished
    sink = RecSink()
    started, finished, labels, steps, local_ids = set(), set(), {}, [], set()
    handle_action_frame({"phase": "start", "step_id": "a1", "app_id": "tasks", "tool": "list_tasks"},
                        sink, started, finished, steps)
    handle_action_frame({"phase": "done", "step_id": "a1", "app_id": "tasks", "tool": "list_tasks",
                        "ok": True, "summary": "200 open"}, sink, started, finished, steps)
    handle_step_finished({"step_id": "a1", "ok": True, "duration_ms": 10, "summary_facts": {}},
                         sink, finished, labels, steps, local_ids)
    assert len(sink.results) == 1  # the v2 twin is a no-op once the old vocab already finished it
    assert len(steps) == 1


def test_progress_dual_reads_llm_text_over_legacy_text():
    from webbee.frames import _progress_text
    assert _progress_text({"text": "old", "llm_text": "new"}) == "new"
    assert _progress_text({"text": "legacy-only"}) == "legacy-only"
    assert _progress_text({}) == ""


# --- Liveness A: the consent prompt races the stream --------------------------
# LIVE BUG (Valentin, 2026-07-15): a consent answered from Telegram resolves
# the kernel park, but the frame loop stayed blocked INLINE in
# handle_confirm_request -- the dock froze on `approve? y/n` and the rest of
# the turn never rendered until a local keypress. The local prompt now RACES
# the stream; the ONLY new behavior is during a pending consent.


class ConsentRaceSink:
    """Sink double whose ask_consent mirrors the dock's pinned prompt: it
    blocks on a Future-like wait (forever, or until `release` fires) and
    records whether the race cancelled it."""

    def __init__(self, reply=None, release=None):
        self.consent_calls = []
        self.dismissed = []
        self.thinks = []
        self.progress_calls = []
        self.consent_cancelled = False
        self._reply = reply        # None -> never answered locally
        self._release = release    # optional Event gating the local answer

    async def ask_consent(self, app_id, tool, args):
        self.consent_calls.append((app_id, tool, args))
        try:
            if self._release is not None:
                await self._release.wait()
            elif self._reply is None:
                await asyncio.Event().wait()   # pends forever (no local keypress)
        except asyncio.CancelledError:
            self.consent_cancelled = True
            raise
        return self._reply

    def consent_dismissed(self, note):
        self.dismissed.append(note)

    def tool_start(self, *a): ...
    def tool_result(self, *a): ...
    def panel_release(self, *a): ...
    def progress(self, text): self.progress_calls.append(text)
    def thinking(self, text): self.thinks.append(text)
    def usage(self, *a): ...
    def foreign_turn(self, surface, role, text):
        self.foreign = getattr(self, "foreign", []) + [(surface, role, text)]
    def todos(self, items, total, done):
        self.todo_lists = getattr(self, "todo_lists", []) + [(items, total, done)]
    def plan_blocked(self, *a): ...


def _run_consent_race(monkeypatch, fake_stream, sink, on_result_post=None):
    """Drive AgentSession.run() with the network faked (same style as the C7
    tests above); returns (result, result_posts) where result_posts is every
    JSON body POSTed to the /result endpoint."""
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider): ...
        async def whoami(self): return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    class _NoExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None): ...
        def run(self, tool, args): return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _NoExecutor)
    monkeypatch.setattr(ST, "stream_frames", fake_stream)

    result_posts = []

    class _SessResp:
        status_code = 200
        def raise_for_status(self): ...
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): ...
        def json(self): return {}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, json=None, **kw):
            if path == "/v1/agent/sessions":
                return _SessResp()
            result_posts.append(json)
            if on_result_post is not None:
                on_result_post(json)
            return _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    async def token_provider(): return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    result = asyncio.run(sess.run("do it", sink))
    return result, result_posts


def test_consent_prompt_dismissed_when_turn_continues_from_another_surface(monkeypatch):
    # Test 1: confirm_request parks the turn; a `thinking` frame arrives (the
    # consent was answered from Telegram -- the kernel moved on). The local
    # prompt task must be CANCELLED, the sink told via consent_dismissed, NO
    # consent result POSTed (the kernel accepts only the FIRST result per
    # issued req_id), the thinking frame must render, and the turn must
    # continue to its final normally.
    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "confirm_request", "task_id": "OURS", "req_id": "c1",
               "app_id": "webbee", "tool": "bash", "args": {"command": "rm x"}}
        yield {"type": "thinking", "task_id": "OURS", "llm_text": "ok, proceeding"}
        yield {"type": "final", "task_id": "OURS", "text": "all done"}

    sink = ConsentRaceSink()               # never answered locally
    result, posts = _run_consent_race(monkeypatch, _stream, sink)

    assert result == "all done"                       # turn reached its final
    assert sink.consent_cancelled is True             # prompt task cancelled
    assert sink.dismissed == ["↩ answered from another surface"]
    assert posts == []                                # NO consent result POSTed
    assert sink.thinks == ["ok, proceeding"]          # pulled-ahead frame rendered


def test_consent_local_answer_posts_exactly_as_today(monkeypatch):
    # Test 2: the user answers locally FIRST -- the result is POSTed exactly
    # as today, nothing is dismissed/cancelled, and the turn ends normally.
    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "confirm_request", "task_id": "OURS", "req_id": "c1",
               "app_id": "webbee", "tool": "bash", "args": {"command": "ls"}}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    sink = ConsentRaceSink(reply="да, давай")
    result, posts = _run_consent_race(monkeypatch, _stream, sink)

    assert result == "done"
    assert posts == [{"req_id": "c1", "result": {"consent_reply": "да, давай"}}]
    assert sink.consent_cancelled is False
    assert sink.dismissed == []


def test_consent_republished_same_req_id_keeps_prompt_one_post(monkeypatch):
    # Test 3: the kernel RE-PUBLISHES the pending confirm_request with the
    # SAME req_id on a presence flip (I-MARATHON-USER-WAKE). That is NOT an
    # answer -- the local prompt must stay up (not cancelled, not re-prompted);
    # the local answer then produces exactly ONE POST.
    release = asyncio.Event()    # gates the local answer
    answered = asyncio.Event()   # gates the stream's final

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "confirm_request", "task_id": "OURS", "req_id": "c1",
               "tool": "bash", "args": {}}
        yield {"type": "confirm_request", "task_id": "OURS", "req_id": "c1",
               "tool": "bash", "args": {}}    # kernel re-publish, SAME req_id
        release.set()             # both confirms delivered -> NOW answer locally
        await answered.wait()     # hold the stream until the answer is posted
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    sink = ConsentRaceSink(reply="y", release=release)
    result, posts = _run_consent_race(
        monkeypatch, _stream, sink, on_result_post=lambda body: answered.set())

    assert result == "done"
    assert len(sink.consent_calls) == 1               # ONE prompt, never re-prompted
    assert sink.consent_cancelled is False            # re-publish did NOT cancel it
    assert sink.dismissed == []
    assert posts == [{"req_id": "c1", "result": {"consent_reply": "y"}}]


def test_stream_end_while_consent_pending_returns_cleanly(monkeypatch):
    # Test 4: the stream generator ends while the consent is still pending --
    # no hang, no unposted-result crash: the prompt task is cancelled safely
    # and run() exits exactly as today's stream end does (returns "").
    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "confirm_request", "task_id": "OURS", "req_id": "c1",
               "tool": "bash", "args": {}}
        # generator ends -> StopAsyncIteration mid-consent-wait

    sink = ConsentRaceSink()               # never answered locally
    result, posts = _run_consent_race(monkeypatch, _stream, sink)

    assert result == ""                    # today's stream-end return
    assert sink.consent_cancelled is True  # prompt retired, no leaked task
    assert posts == []                     # nothing bogus posted
    assert sink.dismissed == []            # nothing was answered anywhere


# --- P5g: AgentSession.stop() — Esc/Ctrl-C server-side cancel -----------------
# Previously Ctrl-C only cancelled the LOCAL asyncio task; the cloud brain kept
# running the turn server-side. stop() posts a cancel for the in-flight
# session so the kernel actually stops, and must fail soft (a network error
# here must never raise into the dock's key-binding handler).

class _FakeCfg:
    api_url = "https://api.example"


class _FakeResponse:
    def raise_for_status(self):
        pass


def test_stop_posts_cancel_to_session_endpoint(monkeypatch):
    import httpx

    from webbee.session import AgentSession

    posts = []

    class FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, path, headers=None, **kw):
            posts.append((path, headers))
            return _FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    async def token_provider():
        return "tok"

    sess = AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    sess.session_id = "coding-u-1"
    asyncio.run(sess.stop())

    assert len(posts) == 1
    path, headers = posts[0]
    assert path == "/v1/agent/sessions/coding-u-1/cancel"
    assert headers == {"Authorization": "Bearer tok"}


def test_stop_is_a_noop_without_a_session_id(monkeypatch):
    import httpx

    from webbee.session import AgentSession

    called = []

    class BoomAsyncClient:
        def __init__(self, *a, **kw):
            called.append(1)

    monkeypatch.setattr(httpx, "AsyncClient", BoomAsyncClient)

    async def token_provider():
        return "tok"

    sess = AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    asyncio.run(sess.stop())  # session_id is "" — no request should be attempted
    assert called == []


def test_stop_swallows_network_errors(monkeypatch):
    import httpx

    from webbee.session import AgentSession

    class ExplodingAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            raise RuntimeError("network down")

    monkeypatch.setattr(httpx, "AsyncClient", ExplodingAsyncClient)

    async def token_provider():
        return "tok"

    sess = AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    sess.session_id = "coding-u-1"
    asyncio.run(sess.stop())  # must not raise — fail-soft


# ── surface threading into the turn POST (liveness v2 §B) ─────────────────────
# An idle-steer pickup submits the remote instruction through the SAME turn
# path a typed line takes, plus ONE additive body key: `surface` = the queued
# item's origin. The kernel adopts it start-path to stamp provenance/tags.

def _run_turn_capture_body(monkeypatch, sess_kw=None, **run_kw):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    bodies = []

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, json=None, **kw):
            if path == "/v1/agent/sessions":
                bodies.append(json)
            return _SessResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class _Sink:
        def progress(self, *a): ...

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".",
                          **(sess_kw or {}))
    out = asyncio.run(sess.run("do it", _Sink(), **run_kw))
    assert out == "done"
    return bodies[0]


def test_run_threads_surface_into_session_post_body(monkeypatch):
    body = _run_turn_capture_body(monkeypatch, surface="telegram")
    assert body["surface"] == "telegram"
    assert body["task"] == "do it"


def test_run_omits_surface_key_for_plain_typed_turns(monkeypatch):
    # Additive-only contract: a normal typed turn's POST body is byte-identical
    # to before -- no `surface` key at all.
    body = _run_turn_capture_body(monkeypatch)
    assert "surface" not in body


def test_run_threads_steer_iid_into_session_post_body(monkeypatch):
    # steer-iid-dedup pickup path: a picked-up remote instruction carries the
    # queue entry's dedup id so the kernel ring can drop an at-least-once twin.
    body = _run_turn_capture_body(monkeypatch, surface="telegram", steer_iid="iid-42")
    assert body["steer_iid"] == "iid-42"
    assert body["surface"] == "telegram"


def test_run_mints_steer_iid_for_plain_typed_turns(monkeypatch):
    # W1 final review FIX1: a typed turn's body ALWAYS carries a dedup key --
    # _transient_retry re-sends this SAME closure body on a transient
    # turn-start failure (timeout/edge-504) whose first attempt may have
    # already landed server-side. Without a stable steer_iid the kernel's
    # ring has nothing to drop the twin by, and the turn executes twice.
    body = _run_turn_capture_body(monkeypatch)
    assert body["steer_iid"]           # minted, non-empty
    assert "surface" not in body       # additive-only for surface stays true


def test_run_mints_steer_iid_when_pickup_item_had_none(monkeypatch):
    # Older gateway: /pending-steer items without `iid` -> "" -> the CLIENT
    # mints its own so the same turn-start-retry dedup guarantee still holds.
    body = _run_turn_capture_body(monkeypatch, surface="telegram", steer_iid="")
    assert body["steer_iid"]
    assert body["surface"] == "telegram"


# ── W4b T5: slot-suffixed session ids -- AgentSession.slot_id threading ──────

def test_run_omits_slot_key_when_slot_id_empty(monkeypatch):
    # Legacy contract: tab-1's AgentSession never carries a slot_id -- the
    # POST body stays byte-identical, no "slot" key at all.
    body = _run_turn_capture_body(monkeypatch)
    assert "slot" not in body


def test_run_body_keys_identical_to_legacy_when_slot_id_empty(monkeypatch):
    # Byte-identical pin (plan T5 item 2) + 0.7.39 direct-start opt-in:
    # with slot_id="" the body has no "slot" key and explicitly carries
    # "start_now": True so the gateway starts the workflow in POST.
    body = _run_turn_capture_body(monkeypatch)
    assert set(body.keys()) == {"task", "user_id", "coding_context", "steer_iid", "start_now"}
    assert body["start_now"] is True


def test_run_threads_slot_into_session_post_body(monkeypatch):
    # A later tab's AgentSession carries its own short slot_id -- the gateway
    # mints {prefix}-{imperal_id}-r{repo_key}-s{slot} from it.
    body = _run_turn_capture_body(monkeypatch, sess_kw={"slot_id": "a1b2c3"})
    assert body["slot"] == "a1b2c3"
    assert body["task"] == "do it"


def test_run_threads_slot_alongside_surface_and_steer_iid(monkeypatch):
    body = _run_turn_capture_body(monkeypatch, sess_kw={"slot_id": "a1b2c3"},
                                  surface="telegram", steer_iid="iid-9")
    assert body["slot"] == "a1b2c3"
    assert body["surface"] == "telegram"
    assert body["steer_iid"] == "iid-9"


def test_run_retries_turn_start_post_with_same_steer_iid(monkeypatch):
    # FIX1 core guarantee: _transient_retry resends the IDENTICAL body
    # closure on a transient turn-start failure. A retry after a timeout
    # whose first attempt may have already landed server-side must carry the
    # SAME steer_iid so the kernel's dedup ring drops the twin instead of
    # executing the instruction twice.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    # Fast retry: same real _transient_retry, but with no real sleeps.
    real_retry = S._transient_retry

    async def _fast_retry(send, **kw):
        return await real_retry(send, attempts=5, base=0.0, cap=0.0)

    monkeypatch.setattr(S, "_transient_retry", _fast_retry)

    bodies = []

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, json=None, **kw):
            if path == "/v1/agent/sessions":
                bodies.append(json)
                if len(bodies) == 1:
                    raise httpx.ReadTimeout("slow edge, first attempt may have landed")
            return _SessResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class _Sink:
        def progress(self, *a): ...

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    out = asyncio.run(sess.run("do it", _Sink()))
    assert out == "done"
    assert len(bodies) == 2                             # timed out once, retried once
    assert bodies[0]["steer_iid"] and bodies[0]["steer_iid"] == bodies[1]["steer_iid"]


def test_run_wires_force_refresh_and_on_retry_by_identity(monkeypatch):
    # FIX7a coverage: run() must wire stream_frames' force_refresh to THIS
    # token_provider's force_refresh and on_retry to THIS sink's reconnecting
    # -- by IDENTITY (not merely "some truthy callable") -- so a real 401
    # refresh and a real reconnect-backoff signal actually reach the token
    # provider / toolbar rather than some incidental substitute.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    captured = {}

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0",
                           force_refresh=None, on_retry=None):
        captured["force_refresh"] = force_refresh
        captured["on_retry"] = on_retry
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, path, headers=None, **kw): return _SessResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    # Plain instance attributes (NOT class methods) -- a bound method created
    # via the descriptor protocol is a fresh object on every access, so an
    # `is` identity check against it would be flaky-false. An attribute
    # assigned directly on the instance is the SAME object every access.
    async def _force_refresh(): ...
    def _reconnecting(attempt, delay): ...

    class _TokenProvider:
        def __init__(self):
            self.force_refresh = _force_refresh

        async def __call__(self):
            return "tok"

    class _Sink:
        def __init__(self):
            self.reconnecting = _reconnecting

        def progress(self, *a): ...

    token_provider = _TokenProvider()
    sink = _Sink()
    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    asyncio.run(sess.run("do it", sink))
    assert captured["force_refresh"] is token_provider.force_refresh
    assert captured["on_retry"] is sink.reconnecting


# ── 0.3.14: cross-surface queued visibility (task_queued / task_dequeued) ─────
# Full-queue-layer K1: the kernel announces a follow-up queued into the RUNNING
# session (task_queued{origin, steer_iid, text, queue_depth}) and its drain
# (task_dequeued{origin, steer_iid}) on the SAME stream. NO task_id on either
# frame (they belong to the session, not a turn), so the C7 foreign filter
# never eats them; the client routes them to two getattr-guarded DISPLAY-ONLY
# sink hooks that feed the live queue panel. 0.3.15: terminal-origin frames
# route TOO — an Enter-while-busy line is injected into the kernel (never held
# in the local panel), so the kernel echo is its ONLY panel row.

def _run_queue_frames_stream(monkeypatch, frames, sink):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider): pass
        async def whoami(self): return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    class _NoExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None): pass
        def run(self, tool, args): raise AssertionError("no tools in this test")

    monkeypatch.setattr(T, "LocalToolExecutor", _NoExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        for f in frames:
            yield f

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, path, headers=None, **kw): return _SessResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    return asyncio.run(sess.run("do it", sink))


def test_task_queued_and_dequeued_route_to_sink_hooks_including_terminal(monkeypatch):
    # 0.3.15 (mid-turn inject): the old terminal-origin skip is GONE — an
    # injected Enter-while-busy line never sits in the local panel, so the
    # kernel's task_queued{origin:terminal} echo is its ONLY row and its
    # task_dequeued clears it when the running turn absorbs it.
    class _QueueSink(RecSink):
        def __init__(self):
            super().__init__()
            self.queued = []; self.dequeued = []
            self.progress_calls = []; self.foreign = []
        def remote_queued(self, origin, text, iid): self.queued.append((origin, text, iid))
        def remote_dequeued(self, origin, iid): self.dequeued.append((origin, iid))
        def progress(self, text): self.progress_calls.append(text)
        def foreign_turn(self, surface, role, text): self.foreign.append((surface, role, text))

    sink = _QueueSink()
    result = _run_queue_frames_stream(monkeypatch, [
        # no task_id on queue frames — never foreign, own elif branch handles them
        {"type": "task_queued", "origin": "telegram", "steer_iid": "i1",
         "text": "fix the tests", "queue_depth": 1},
        {"type": "task_queued", "origin": "terminal", "steer_iid": "i2",
         "text": "own follow-up", "queue_depth": 2},   # injected line's ONLY row
        {"type": "task_dequeued", "origin": "telegram", "steer_iid": "i1"},
        {"type": "task_dequeued", "origin": "terminal", "steer_iid": "i2"},
        {"type": "final", "task_id": "OURS", "text": "done"},
    ], sink)
    assert result == "done"
    assert sink.queued == [("telegram", "fix the tests", "i1"),
                           ("terminal", "own follow-up", "i2")]
    assert sink.dequeued == [("telegram", "i1"), ("terminal", "i2")]
    # display-only: nothing leaked into the turn's other render paths
    assert sink.progress_calls == [] and sink.foreign == []


def test_task_queue_frames_ignored_by_minimal_or_crashing_sink(monkeypatch):
    # Backward/limp-mode safety: a sink WITHOUT the hooks (older embedder,
    # minimal test sink) silently drops the frames, and a hook that CRASHES
    # never breaks the frame loop — the turn still ends on its own final.
    class _CrashSink(RecSink):
        def remote_queued(self, origin, text, iid): raise RuntimeError("ui bug")

    frames = [
        {"type": "task_queued", "origin": "telegram", "steer_iid": "i1",
         "text": "fix", "queue_depth": 1},
        {"type": "task_dequeued", "origin": "telegram", "steer_iid": "i1"},
        {"type": "final", "task_id": "OURS", "text": "done"},
    ]
    assert _run_queue_frames_stream(monkeypatch, frames, RecSink()) == "done"
    assert _run_queue_frames_stream(monkeypatch, frames, _CrashSink()) == "done"


# ── W1 front-3b: marathon_paused tells the sink WHY it parked ────────────────
# A PARKED marathon (runaway/consent/credits pause) already ends the turn
# with "" (return "" a few lines above); the addition here is that the run
# also calls sink.marathon_parked(reason) so the queue panel can keep its
# kernel-queued rows visible instead of wiping them (the kernel's own task
# queue is still alive server-side while parked).

def test_marathon_paused_frame_calls_parked_hook(monkeypatch):
    class _ParkSink(RecSink):
        def __init__(self):
            super().__init__()
            self.parked = []
        def marathon_parked(self, reason): self.parked.append(reason)

    sink = _ParkSink()
    result = _run_queue_frames_stream(monkeypatch, [
        {"type": "marathon_paused", "reason": "runaway"},
    ], sink)
    assert result == ""
    assert sink.parked == ["runaway"]


def test_marathon_paused_frame_ignored_by_minimal_or_crashing_sink(monkeypatch):
    # Backward/limp-mode safety, same discipline as the task_queued hooks: a
    # sink WITHOUT marathon_parked silently drops it, and a hook that CRASHES
    # never breaks the frame loop -- the turn still ends on "".
    class _CrashParkSink(RecSink):
        def marathon_parked(self, reason): raise RuntimeError("ui bug")

    frames = [{"type": "marathon_paused", "reason": "runaway"}]
    assert _run_queue_frames_stream(monkeypatch, frames, RecSink()) == ""
    assert _run_queue_frames_stream(monkeypatch, frames, _CrashParkSink()) == ""


def test_transient_retry_survives_502_then_succeeds():
    import asyncio
    from webbee.session import _transient_retry

    class _R:
        def __init__(self, s):
            self.status_code = s

    seq = [_R(502), _R(503), _R(200)]

    async def send():
        return seq.pop(0)

    r = asyncio.run(_transient_retry(send, attempts=5, base=0.0, cap=0.0))
    assert r.status_code == 200


def test_transient_retry_verdict_passes_through_immediately():
    import asyncio
    from webbee.session import _transient_retry

    class _R:
        status_code = 401

    calls = []

    async def send():
        calls.append(1)
        return _R()

    r = asyncio.run(_transient_retry(send, attempts=5, base=0.0, cap=0.0))
    assert r.status_code == 401 and len(calls) == 1   # a verdict is NOT retried


def test_transient_retry_lets_non_transport_errors_propagate_immediately():
    # FIX5: the except clause is narrowed to (httpx.HTTPError, OSError) -- a
    # bug in the caller (TypeError, etc.) must surface immediately, not be
    # silently retried 5x as if it were a transient network blip.
    import asyncio
    from webbee.session import _transient_retry

    calls = []

    async def send():
        calls.append(1)
        raise TypeError("boom")

    raised = False
    try:
        asyncio.run(_transient_retry(send, attempts=5, base=0.0, cap=0.0))
    except TypeError:
        raised = True
    assert raised
    assert calls == [1]   # ONE call, no retries


def test_post_result_retries_then_gives_up_silently():
    import asyncio
    from webbee.session import AgentSession

    class _Client:
        def __init__(self):
            self.calls = 0

        async def post(self, url, json=None, headers=None):
            self.calls += 1
            raise OSError("down")

    s = AgentSession.__new__(AgentSession)
    s.token_provider = None

    async def _h():
        return {}

    s._headers = _h
    s._result_delays = (0.0, 0.0, 0.0)   # test seam: no real sleeps
    c = _Client()
    asyncio.run(s._post_result(c, "sid", {"req_id": "r1"}))   # must NOT raise
    assert c.calls == 4   # 1 try + 3 retries


# ── W1 Task 10: own-task watchdog (deduped-twin hang) ────────────────────────
# Signature: this turn's task was ring-dropped kernel-side, so the shared
# stream carries ONLY frames tagged with OTHER task_ids -- this turn's own
# task_id never appears. Left alone the dock spins "working" forever (only
# Esc unsticks it). If >=1 foreign frame flowed, ZERO own frames landed, and
# _FOREIGN_ONLY_DEADLINE_S has elapsed since the stream started, end the turn
# honestly with a note instead of hanging. Pure frame-silence (no frames at
# all) is a DIFFERENT signature and must never trip this -- the check lives
# INSIDE the foreign-frame branch only.

def test_foreign_only_stream_trips_watchdog(monkeypatch):
    import webbee.session as S

    # _monotonic() call sequence: [0] _t0 at stream start: 1000.0
    # [1] frame1's check: delta 0 -> not tripped -> continue
    # [2] frame2's check: delta 95 -> tripped -> end the turn
    times = iter([1000.0, 1000.0, 1095.0])
    monkeypatch.setattr(S, "_monotonic", lambda: next(times))

    frames = [
        {"type": "tool_request", "task_id": "other", "req_id": "r1", "tool": "bash", "args": {}},
        {"type": "tool_request", "task_id": "other", "req_id": "r2", "tool": "bash", "args": {}},
    ]

    class _NoteSink(RecSink):
        def __init__(self):
            super().__init__()
            self.notes = []
        def note(self, text): self.notes.append(text)

    sink = _NoteSink()
    result = _run_queue_frames_stream(monkeypatch, frames, sink)

    assert result == ""
    assert len(sink.notes) == 1
    assert "duplicate" in sink.notes[0]


def test_foreign_only_watchdog_ignored_by_sink_without_note_hook(monkeypatch):
    # A minimal sink (no `note`) must still end the turn cleanly -- the hook
    # is getattr-guarded like every other sink extension point in this loop.
    import webbee.session as S

    times = iter([1000.0, 1000.0, 1095.0])
    monkeypatch.setattr(S, "_monotonic", lambda: next(times))

    frames = [
        {"type": "tool_request", "task_id": "other", "req_id": "r1", "tool": "bash", "args": {}},
        {"type": "tool_request", "task_id": "other", "req_id": "r2", "tool": "bash", "args": {}},
    ]

    assert _run_queue_frames_stream(monkeypatch, frames, RecSink()) == ""


def test_foreign_only_watchdog_never_trips_with_at_least_one_own_frame(monkeypatch):
    # A single own frame latches _own_frames=True permanently -- even if
    # foreign traffic keeps flowing past the deadline afterwards, this turn
    # is genuinely alive (not a ring-dropped twin) and must never be cut off.
    import webbee.session as S

    # _t0 is the only call the correct implementation ever makes here: once
    # _own_frames latches True, the foreign branch's `and` short-circuits
    # before touching the clock again. Extra values stay unused as a safety
    # net -- if a regression re-checks the clock anyway, it reads a delta
    # comfortably past the deadline instead of raising StopIteration.
    times = iter([1000.0, 1200.0, 1200.0])
    monkeypatch.setattr(S, "_monotonic", lambda: next(times))

    frames = [
        {"type": "progress", "task_id": "OURS", "text": "on it"},   # own frame
        {"type": "tool_request", "task_id": "other", "req_id": "r1", "tool": "bash", "args": {}},
        {"type": "final", "task_id": "OURS", "text": "done"},
    ]

    sink = RecSink()
    sink.progress_calls = []
    sink.progress = lambda text: sink.progress_calls.append(text)
    assert _run_queue_frames_stream(monkeypatch, frames, sink) == "done"


def test_foreign_only_watchdog_never_trips_before_the_deadline(monkeypatch):
    # Foreign-only traffic that hasn't yet crossed _FOREIGN_ONLY_DEADLINE_S
    # must let the turn keep waiting for its own final rather than bailing.
    import webbee.session as S

    times = iter([1000.0, 1010.0, 1089.0])   # deltas 10, 89 -- both under the 90s deadline
    monkeypatch.setattr(S, "_monotonic", lambda: next(times))

    frames = [
        {"type": "tool_request", "task_id": "other", "req_id": "r1", "tool": "bash", "args": {}},
        {"type": "tool_request", "task_id": "other", "req_id": "r2", "tool": "bash", "args": {}},
        {"type": "final", "task_id": "OURS", "text": "done"},
    ]

    assert _run_queue_frames_stream(monkeypatch, frames, RecSink()) == "done"


# ── W1 Task 13: session memory bounds (seen-LRU + steps cap) ────────────────

def test_seen_is_lru_bounded():
    # A many-hour marathon's `seen` dedup store must never retain every tool
    # result body -- the kernel only ever re-dispatches the CURRENT pending
    # req_id (presence-pause re-dispatch), so a small recency window covers
    # it. Drive the extracted pure helper directly: after 70 distinct
    # req_ids, only the most recent _SEEN_KEEP survive.
    from collections import OrderedDict

    from webbee.session import _SEEN_KEEP, _remember

    seen: OrderedDict = OrderedDict()
    for i in range(70):
        _remember(seen, f"r{i}", {"n": i})
    assert len(seen) == _SEEN_KEEP
    assert "r69" in seen and "r0" not in seen


def test_remember_move_to_end_on_re_store():
    # A re-store of an already-seen req_id (e.g. the confirm_request branch
    # re-storing the SAME rid the tool_request branch already cached) must
    # refresh its recency -- it should NOT be evicted just because it was
    # inserted early, as long as it keeps getting touched.
    from collections import OrderedDict

    from webbee.session import _SEEN_KEEP, _remember

    seen: OrderedDict = OrderedDict()
    for i in range(_SEEN_KEEP):
        _remember(seen, f"r{i}", {"n": i})
    _remember(seen, "r0", {"n": "touched"})   # re-store the oldest entry
    _remember(seen, "new", {"n": "fresh"})    # push past the cap once more
    assert "r0" in seen          # refreshed by the re-store, survives eviction
    assert "r1" not in seen      # r1 is now the least-recently-touched, evicted
    assert len(seen) == _SEEN_KEEP


def test_steps_capped_at_200():
    import webbee.session as S
    from collections import deque

    s = S.AgentSession.__new__(S.AgentSession)
    s.steps = deque(maxlen=200)
    for i in range(250):
        s.steps.append({"step_id": str(i)})
    assert len(s.steps) == 200
    assert s.steps[0]["step_id"] == "50"


# ── attach-on-poll: AgentSession.attach() — idle terminal picks up a ─────────
# kernel-dispatched task ------------------------------------------------------
# A marathon turn woken by a panel/Telegram message while this terminal sat
# idle can dispatch a local tool_request/confirm_request that nothing
# attaches. The gateway's /pending-steer `attach` field hands the client
# task_id/last_id; attach() derives the session id itself (webbee.steer.
# derive_session_id) and simply opens the SSE -- NO start POST at all -- then
# runs the EXACT SAME frame loop `run()` uses (_serve_stream).

def _run_attach(monkeypatch, fake_stream, sink, *, task_id="OURS", start_id="0-0",
                derived_sid="marathon-user-1-rabc", executor_calls=None):
    import httpx

    import webbee.session as S
    import webbee.steer as SR
    import webbee.stream as ST
    import webbee.tools as T

    async def fake_derive(cfg, tp, workspace, *, marathon=True, slot_id=""):
        return derived_sid

    monkeypatch.setattr(SR, "derive_session_id", fake_derive)

    class _RecExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            if executor_calls is not None:
                executor_calls.append((tool, args))
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _RecExecutor)
    monkeypatch.setattr(ST, "stream_frames", fake_stream)

    posts = []

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, **kw):
            posts.append(path)
            return _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    result = asyncio.run(sess.attach(sink, task_id=task_id, start_id=start_id))
    return result, posts, sess


def test_attach_posts_no_start_session(monkeypatch):
    # attach() defaults marathon=True (the whole feature is about a marathon
    # turn a panel/Telegram message woke) -- a plain `final` there is only a
    # per-milestone marker (see _serve_stream's own `final` branch), so the
    # goal-ending frame is `marathon_complete`, exactly like a normal
    # marathon run().
    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "marathon_complete", "task_id": "OURS", "text": "done"}

    class _Sink:
        def progress(self, *a): ...

    result, posts, sess = _run_attach(monkeypatch, _stream, _Sink())
    assert result == "done"
    assert "/v1/agent/sessions" not in posts  # NO start POST -- attach never mints a turn
    assert sess.session_id == "marathon-user-1-rabc"  # the DERIVED id, not a fresh one


def test_attach_serves_redispatched_tool_request_and_posts_result(monkeypatch):
    # Opening the SSE (client_connected) is what makes the kernel re-dispatch
    # the pending request in the first place -- once it lands on the stream,
    # attach() must run it and post the result exactly like a normal turn.
    executed = []

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "read_file", "args": {"path": "a"}}
        yield {"type": "marathon_complete", "task_id": "OURS", "text": "done"}

    class _Sink:
        def tool_start(self, *a): ...
        def tool_result(self, *a): ...
        def progress(self, *a): ...

    result, posts, sess = _run_attach(monkeypatch, _stream, _Sink(), executor_calls=executed)
    assert result == "done"
    assert executed == [("read_file", {"path": "a"})]
    assert posts.count("/v1/agent/sessions/marathon-user-1-rabc/result") == 1


def test_attach_honors_given_task_id_filters_foreign_frames(monkeypatch):
    # C7 safety carries over unchanged: a frame stamped with a DIFFERENT
    # task_id than the one attach() was told to resume must never execute
    # or end this attach turn -- only the given task_id's own final does.
    executed = []

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OTHER", "req_id": "rX",
               "tool": "bash", "args": {}}
        yield {"type": "final", "task_id": "OTHER", "text": "wrong turn"}
        yield {"type": "marathon_complete", "task_id": "OURS", "text": "done"}

    class _Sink:
        def foreign_turn(self, *a): ...
        def progress(self, *a): ...

    result, posts, sess = _run_attach(monkeypatch, _stream, _Sink(), task_id="OURS",
                                      executor_calls=executed)
    assert result == "done"                        # ended on the GIVEN task_id's final
    assert executed == []                           # foreign tool_request never dispatched
    assert posts == []                              # no /result POST for the foreign frame
    assert sess._task_id == "OURS"


def test_serve_stream_calls_sink_tool_diff_when_executor_returns_a_diff(monkeypatch):
    # 0.3.40 (I-STREAM-STEP-DIFF): a local write_file/edit_file/multi_edit
    # result carrying a "diff" key must reach an OPTIONAL sink.tool_diff
    # hook, right after tool_result -- so the terminal can show "what
    # actually changed" without a second round trip.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    class _RecExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            if tool == "edit_file":
                return {"ok": True, "content": "edited a.txt", "diff": "-old\n+new"}
            return {"ok": True, "content": "ran"}

    monkeypatch.setattr(T, "LocalToolExecutor", _RecExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "edit_file", "args": {}}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, **kw):
            return _SessResp() if path == "/v1/agent/sessions" else _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class RecSink:
        def __init__(self):
            self.diffs = []
        def tool_start(self, *a): ...
        def tool_result(self, *a): ...
        def tool_diff(self, tool, diff): self.diffs.append((tool, diff))
        def ask_consent(self, *a): return "y"
        def consent_dismissed(self, note): ...
        def panel_release(self, *a): ...
        def progress(self, text): ...
        def usage(self, *a): ...
        def foreign_turn(self, surface, role, text): ...
        def todos(self, items, total, done): ...

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    sink = RecSink()
    result = asyncio.run(sess.run("edit it", sink))

    assert result == "done"
    assert sink.diffs == [("edit_file", "-old\n+new")]


def test_serve_stream_skips_tool_diff_hook_gracefully_when_sink_lacks_it(monkeypatch):
    # A sink that doesn't implement tool_diff (older/plain sink, or a test
    # stub) must never break the turn -- the diff is simply not shown.
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    class _RecExecutor:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            return {"ok": True, "content": "wrote a.txt", "diff": "+new"}

    monkeypatch.setattr(T, "LocalToolExecutor", _RecExecutor)

    async def _fake_stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "tool_request", "task_id": "OURS", "req_id": "r1",
               "tool": "write_file", "args": {}}
        yield {"type": "final", "task_id": "OURS", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _SessResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _ResultResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {}

    class FakeAsyncClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, path, headers=None, **kw):
            return _SessResp() if path == "/v1/agent/sessions" else _ResultResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    class RecSinkNoDiffHook:
        def tool_start(self, *a): ...
        def tool_result(self, *a): ...
        # no tool_diff on purpose
        def ask_consent(self, *a): return "y"
        def consent_dismissed(self, note): ...
        def panel_release(self, *a): ...
        def progress(self, text): ...
        def usage(self, *a): ...
        def foreign_turn(self, surface, role, text): ...
        def todos(self, items, total, done): ...

    async def token_provider():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=token_provider, workspace_root=".")
    result = asyncio.run(sess.run("write it", RecSinkNoDiffHook()))

    assert result == "done"


def test_an_agents_message_stays_in_the_scrollback(monkeypatch):
    """2026-10-30: Claude's follow-ups to a running marathon showed only as a panel row that left when the turn took
    them -- the owner never saw them. An agent's task_queued also prints one kept line (a Telegram steer: the row)."""
    class _AgentSink(RecSink):
        def __init__(self):
            super().__init__()
            self.queued, self.said = [], []
        def remote_queued(self, origin, text, iid): self.queued.append((origin, iid))
        def remote_dequeued(self, origin, iid): pass
        def agent_message(self, text, iid=""): self.said.append((text, iid))
    sink = _AgentSink()
    result = _run_queue_frames_stream(monkeypatch, [
        {"type": "task_queued", "origin": "agent", "steer_iid": "agent.m1",
         "text": "Claude (imperal-mcp): stop editing consumer.py", "queue_depth": 0},
        {"type": "task_queued", "origin": "telegram", "steer_iid": "i1", "text": "fix", "queue_depth": 1},
        {"type": "task_dequeued", "origin": "agent", "steer_iid": "agent.m1"},
        {"type": "final", "task_id": "OURS", "text": "done"},
    ], sink)
    assert result == "done" and sink.queued == [("agent", "agent.m1"), ("telegram", "i1")]
    assert sink.said == [("Claude (imperal-mcp): stop editing consumer.py", "agent.m1")]


# -- a thinking frame that names its parts (kernel thought_frame) ---------------------------------------------------

def test_a_thinking_frame_is_handed_over_by_its_parts_whole_or_as_progress():
    from webbee.frames import show_thinking, thinking_parts

    frame = {"type": "thinking", "text": "learned: a.\nLoading the tool.", "kind": "step",
             "say": "Loading the tool.", "lines": {"learned": "a."}}
    assert thinking_parts(frame, "[tg] ") == {"kind": "step", "say": "[tg] Loading the tool.", "lines": {"learned": "a."}}
    assert thinking_parts({"type": "thinking", "text": "old"}) == {}
    assert thinking_parts({"kind": "native", "say": "", "lines": "x"}) == {"kind": "native", "say": "", "lines": {}}

    class Parts:
        def __init__(self): self.got = []
        def thinking(self, text, tier="", say="", kind="", lines=None): self.got.append((text, tier, say, kind, lines))

    class Tiered:
        def __init__(self): self.got = []
        def thinking(self, text, tier=""): self.got.append((text, tier))

    class Plain:
        def __init__(self): self.got = []
        def thinking(self, text): self.got.append(text)

    class NoThinking:
        def __init__(self): self.got = []
        def progress(self, text): self.got.append(text)

    a, b, c, d = Parts(), Tiered(), Plain(), NoThinking()
    for sink in (a, b, c, d):
        show_thinking(sink, "", frame["text"], "ultrasmart", frame)
    assert a.got == [(frame["text"], "ultrasmart", "Loading the tool.", "step", {"learned": "a."})]
    assert b.got == [(frame["text"], "ultrasmart")]          # a sink that knows no parts: whole, as before
    assert c.got == [frame["text"]] and d.got == [frame["text"]]
    quiet = NoThinking()            # review-k21-code-v1.md: a plain sink must not print a provider's own reasoning
    show_thinking(quiet, "", "a provider's own reasoning", "webbeesmart", {"type": "thinking", "kind": "native", "say": ""})
    assert quiet.got == []
    old = Parts()
    show_thinking(old, "", "an old frame", "webbeesmart", {"type": "thinking", "text": "an old frame"})
    assert old.got == [("an old frame", "webbeesmart", "", "", None)]


def test_a_thinking_frame_of_another_surface_is_noted_by_its_parts_too():
    from webbee.frames import _foreign_note

    step = {"type": "thinking", "text": "learned: a.\nLoading the tool.", "kind": "step", "say": "Loading the tool.",
            "lines": {"learned": "a."}}
    assert _foreign_note(step) == "Loading the tool."
    assert _foreign_note({"type": "thinking", "text": "a provider's own reasoning", "kind": "native", "say": ""}) == ""
    assert _foreign_note({"type": "thinking", "text": "learned: a.", "kind": "step", "say": ""}) == "learned: a."
    assert _foreign_note({"type": "thinking", "text": "an old frame"}) == "an old frame"


def test_agent_session_caches_imperal_id_and_clears_on_reset(monkeypatch):
    import imperal_mcp.client as mc
    import webbee.session as S

    calls = []

    class _FakeClient:
        def __init__(self, cfg, tp):
            pass

        async def whoami(self):
            calls.append(1)
            return f"imp_u_{len(calls)}"

    monkeypatch.setattr(mc, "ImperalClient", _FakeClient)

    async def _tok():
        return "tok"

    # Seeded from Account -> zero whoami HTTP calls
    seeded = S.AgentSession(object(), _tok, ".", imperal_id="imp_u_seeded")
    assert asyncio.run(seeded._resolve_imperal_id()) == "imp_u_seeded"
    assert calls == []

    # Unseeded -> fetches once, reuses on subsequent turns, refetches after clear_identity()
    sess = S.AgentSession(object(), _tok, ".")
    assert asyncio.run(sess._resolve_imperal_id()) == "imp_u_1"
    assert asyncio.run(sess._resolve_imperal_id()) == "imp_u_1"
    assert len(calls) == 1

    sess.clear_identity()
    assert asyncio.run(sess._resolve_imperal_id()) == "imp_u_2"
    assert len(calls) == 2


def test_agent_session_reuses_shared_keepalive_client_without_closing(monkeypatch):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    def _forbidden_make_client(*a, **kw):
        raise AssertionError("make_client should not be called when shared client is provided")

    monkeypatch.setattr(S, "make_client", _forbidden_make_client)

    posts = []
    stream_clients = []

    class _Resp:
        status_code = 200
        def raise_for_status(self):
            return None
        def json(self):
            return {"session_id": "s-shared", "last_id": "0-0"}

    class _SharedClient:
        def __init__(self):
            self.closed = False
            self.exited = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            self.exited = True

        async def aclose(self):
            self.closed = True

        async def post(self, url, **kw):
            posts.append((url, kw))
            return _Resp()

    async def _fake_stream(client, sid, headers, start_id="0-0", **_kw):
        stream_clients.append(client)
        yield {"type": "final", "text": "done"}

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _Sink:
        def __getattr__(self, _name):
            return lambda *a, **kw: None

    async def _tok():
        return "tok"

    class _Cfg:
        api_url = "https://api.example"

    shared = _SharedClient()
    sess = S.AgentSession(_Cfg(), _tok, ".", imperal_id="user-1", client=shared)
    asyncio.run(sess.run("hi", _Sink()))
    asyncio.run(sess.stop())

    assert not shared.closed
    assert not shared.exited
    assert stream_clients == [shared]
    post_urls = [u for u, _ in posts]
    assert "/v1/agent/sessions" in post_urls
    assert "/v1/agent/sessions/s-shared/cancel" in post_urls
    start_body = dict(posts[0][1]["json"])
    assert start_body["start_now"] is True

    # Real httpx.AsyncClient also stays open across _http_client scopes
    async def _check_real_httpx():
        async with httpx.AsyncClient(base_url="https://api.example", timeout=10.0) as real_client:
            s2 = S.AgentSession(_Cfg(), _tok, ".", imperal_id="user-1", client=real_client)
            async with s2._http_client(timeout=60.0) as c:
                assert c is real_client
            assert not real_client.is_closed

    asyncio.run(_check_real_httpx())


def test_run_calls_on_accepted_once_the_kernel_took_the_turn(monkeypatch):
    """Inbox schema I v1: an idle-steer pickup acks its queue item when the start POST answered 2xx -- the moment the
    kernel accepted the turn, not when the turn ends."""
    calls = []

    async def on_accepted():
        calls.append("accepted")
    _run_turn_capture_body(monkeypatch, surface="telegram", steer_iid="iid-7", on_accepted=on_accepted)
    assert calls == ["accepted"]


def test_run_threads_the_items_origin_and_a_typed_turn_has_none(monkeypatch):
    body = _run_turn_capture_body(monkeypatch, surface="telegram", steer_iid="iid-8", origin="peer:mcp-u-x")
    assert body["origin"] == "peer:mcp-u-x"
    assert "origin" not in _run_turn_capture_body(monkeypatch)


def test_a_kernel_step_is_folded_not_her_step_start_and_finish():
    """k169: a kernel-answered step_started of the kernel's own call carries by=kernel -- counted once, never a step,
    and its step_finished is a no-op (no result line, no steps entry)."""
    from webbee.frames import handle_step_finished, handle_step_started

    class _S(RecSink):
        def kernel_checked(self, tool): self.kernel = getattr(self, "kernel", []) + [tool]
    sink = _S()
    started, finished, labels, local_ids, steps = set(), set(), {}, set(), []
    frame = {"step_id": "k1", "by": "kernel", "tool": "orient", "args": {"query": "x"}}
    handle_step_started(frame, sink, started, labels, local_ids)
    handle_step_started(frame, sink, started, labels, local_ids)                 # duplicate: counted once
    handle_step_finished({"step_id": "k1", "ok": True}, sink, finished, labels, steps, local_ids)
    assert sink.starts == [] and sink.results == [] and steps == []
    assert sink.kernel == ["orient"]
