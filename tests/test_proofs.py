"""K2 / frame pipeline spec v1 step 4: proof labels under an answer, the proof mode chip, late answers never run."""
import asyncio
import io

from webbee import proofs as P


PROOF = {"line": "L3 checked 2 · L1 read 1 · unchecked 1", "counts": {"L1": 1, "L3": 2, "unchecked": 1},
         "wrong": [{"label": "L3 checked", "claim": f"claim {i}", "why": "no check ran after the edit"}
                   for i in range(5)]}


def test_parse_proof_keeps_the_line_counts_and_wrong_labels():
    p = P.parse_proof(PROOF)
    assert p["line"] == PROOF["line"] and p["counts"]["L3"] == 2 and len(p["wrong"]) == 5


def test_no_proof_from_an_older_kernel_draws_nothing():
    assert P.parse_proof(None) is None and P.parse_proof({}) is None and P.parse_proof("x") is None
    assert P.proof_lines(None) == [] and P.headless_line(None) == ""


def test_proof_lines_show_three_wrong_labels_then_the_rest_as_a_count():
    lines = P.proof_lines(P.parse_proof(PROOF), mode="strict")
    assert lines[0] == "proof (strict): L3 checked 2 · L1 read 1 · unchecked 1"
    assert sum(ln.startswith("  ✗ [L3 checked] claim") for ln in lines) == 3
    assert lines[-1] == "  +2"


def test_the_plain_mode_is_not_news_and_an_unknown_mode_is_never_guessed():
    p = P.parse_proof({"line": "L1 read 1"})
    assert P.proof_lines(p, mode="normal") == ["proof: L1 read 1"]
    assert P.proof_lines(p, mode="whatever") == ["proof: L1 read 1"]
    assert P.parse_mode("STRICT") == "strict" and P.parse_mode("loose") == ""


def test_headless_prints_the_closing_line():
    assert P.headless_line(P.parse_proof(PROOF)) == "proof: L3 checked 2 · L1 read 1 · unchecked 1"


def test_only_kind_answered_is_a_late_answer():
    assert P.is_late_answer({"kind": "answered", "text": "x"})
    assert not P.is_late_answer({"text": "push the fix"}) and not P.is_late_answer(None)


def test_the_renderer_draws_the_proof_under_the_answer_and_the_late_answer():
    from rich.console import Console
    from webbee.render import RichSink
    sink = RichSink(Console(file=io.StringIO(), width=120, color_system=None))
    sink.begin_turn()
    sink._final_proof = P.parse_proof(PROOF)
    sink._final_proof_mode = "strict"
    sink.end_turn("the answer")
    out = sink.console.file.getvalue()
    assert "proof (strict): L3 checked 2" in out and "+2" in out
    assert sink._final_proof is None                                   # consumed by its turn
    sink.late_answer({"kind": "answered", "text": "the corrected answer", "proof": {"line": "L3 checked 1"}})
    out = sink.console.file.getvalue()
    assert "the corrected answer" in out and "proof: L3 checked 1" in out


def test_strict_mode_is_said_once_per_turn():
    from rich.console import Console
    from webbee.render import RichSink
    sink = RichSink(Console(file=io.StringIO(), width=120, color_system=None))
    sink.proof_mode_changed("normal")
    sink.proof_mode_changed("strict", "a release")
    sink.proof_mode_changed("strict", "a release")
    out = sink.console.file.getvalue()
    assert out.count("strict proof") == 1 and "a release" in out and sink._proof_mode == "strict"


def test_fetch_names_the_late_final_cap_only_when_asked(monkeypatch):
    import webbee.thread as TH
    paths = []

    class _R:
        def json(self): return {"items": []}

    async def fake_request(cfg, client, method, path, **kw):
        paths.append(path)
        return _R()
    monkeypatch.setattr(TH, "_request", fake_request)

    async def tp(): return "tok"
    asyncio.run(TH.fetch_pending_steer(object(), tp, "sid", reader="webbee:h:1:0", caps="late_final"))
    asyncio.run(TH.fetch_pending_steer(object(), tp, "sid", reader="webbee:h:1:0"))
    assert paths[0].endswith("&caps=late_final") and "caps=" not in paths[1]


def test_the_session_takes_the_proof_mode_frame_and_the_final_proof(monkeypatch):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST

    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root})

    class _Who:
        def __init__(self, cfg, tp): pass
        async def whoami(self): return "user-1"
    monkeypatch.setattr(ic, "ImperalClient", _Who)

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "proof_mode", "mode": "strict", "floor": "normal", "reason": "a release"}
        yield {"type": "final", "task_id": "OURS", "text": "done", "proof_mode": "strict", "proof": PROOF}
    monkeypatch.setattr(ST, "stream_frames", _stream)

    posted = {}

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _Client:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, path, headers=None, json=None, **kw):
            if path == "/v1/agent/sessions":
                posted.update(json or {})
            return _Resp()
    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    class _Sink:
        modes = []
        def proof_mode_changed(self, mode, reason=""): self.modes.append((mode, reason))
        def progress(self, *a): ...
        def usage(self, *a): ...

    class _Cfg:
        api_url = "https://api.example"

    async def tp(): return "tok"
    sess = S.AgentSession(cfg=_Cfg(), token_provider=tp, workspace_root=".")
    sink = _Sink()
    assert asyncio.run(sess.run("do it", sink)) == "done"
    assert sink.modes == [("strict", "a release")]
    assert sess.last_proof["line"].startswith("L3 checked 2") and sink._final_proof_mode == "strict"
    caps = posted["coding_context"]["client_capabilities"]
    assert "proof_labels" in caps and "late_final" in caps and "marathon" not in posted


def test_a_late_final_is_drawn_once_whether_the_stream_or_the_inbox_comes_first():
    P._SHOWN_LATE.clear()
    frame = {"type": "final", "late": True, "_sse_id": "1733-0", "text": "x"}
    assert P.late_iid(frame) == "final.1733-0"
    assert P.late_iid({"type": "final", "_sse_id": "1733-0"}) == ""          # not late: no inbox copy exists
    assert P.first_showing("final.1733-0") is True
    assert P.first_showing("final.1733-0") is False                          # the other path skips it
    P._SHOWN_LATE.clear()


def test_the_session_acks_a_late_final_it_read_from_the_stream(monkeypatch):
    import httpx
    import imperal_mcp.client as ic
    import webbee.session as S
    import webbee.stream as ST
    import webbee.thread as TH
    P._SHOWN_LATE.clear()
    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root})

    class _Who:
        def __init__(self, cfg, tp): pass
        async def whoami(self): return "user-1"
    monkeypatch.setattr(ic, "ImperalClient", _Who)

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "final", "task_id": "OURS", "text": "late words", "late": True, "_sse_id": "9-0"}
    monkeypatch.setattr(ST, "stream_frames", _stream)
    acked = []

    async def fake_ack(cfg, tp, sid, iid, reader, **kw):
        acked.append((sid, iid, reader.split(":")[0]))
        return True
    monkeypatch.setattr(TH, "ack_pending_steer", fake_ack)

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"session_id": "sid1", "last_id": "0-0", "task_id": "OURS"}

    class _Client:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, path, **kw): return _Resp()
    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    class _Sink:
        def progress(self, *a): ...
        def usage(self, *a): ...

    class _Cfg:
        api_url = "https://api.example"

    async def tp(): return "tok"
    sess = S.AgentSession(cfg=_Cfg(), token_provider=tp, workspace_root=".")
    assert asyncio.run(sess.run("do it", _Sink())) == "late words"
    assert acked == [("sid1", "final.9-0", "webbee-stream")]
    assert P.first_showing("final.9-0") is False                             # the poller will not draw it again
    P._SHOWN_LATE.clear()
