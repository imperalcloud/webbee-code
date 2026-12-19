"""webbee tools-serve: the terminal's executor answers another client line by line (owner 2026-12-14: the desktop
runs every terminal tool through it)."""
import io
import json

from webbee.tools import LocalToolExecutor
from webbee.tools_serve import serve, tool_names


def _run(lines, executor):
    out = io.StringIO()
    code = serve(".", stdin=io.StringIO("\n".join(json.dumps(x) for x in lines) + "\n"), stdout=out, executor=executor)
    return code, [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


def test_ready_line_names_the_tools_then_each_request_gets_its_answer(tmp_path):
    (tmp_path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    ex = LocalToolExecutor(str(tmp_path))
    code, out = _run([
        {"id": "r1", "tool": "read_file", "args": {"path": "a.txt"}},
        {"id": "r2", "tool": "write_file", "args": {"path": "b.txt", "content": "new\n"}},
        {"id": "r3", "tool": "no_such_tool", "args": {}},
    ], ex)
    assert code == 0
    assert out[0]["ready"] is True and "read_file" in out[0]["tools"]
    assert out[0]["coding_context"] is True
    assert "write_file" in out[0]["writes"] and "read_file" not in out[0]["writes"]
    assert "read_file" in out[0]["plan_safe"] and "checkpoint_rollback" not in out[0]["plan_safe"]
    assert "write_file" not in out[0]["plan_safe"] and "bash" not in out[0]["plan_safe"]
    by_id = {o["id"]: o["result"] for o in out[1:]}
    assert by_id["r1"]["ok"] is True and "two" in str(by_id["r1"]["content"])
    assert by_id["r2"]["ok"] is True and (tmp_path / "b.txt").read_text(encoding="utf-8") == "new\n"
    assert by_id["r2"]["path"] == "b.txt"
    assert by_id["r3"]["ok"] is False


def test_the_tool_list_is_the_terminal_own():
    names = tool_names()
    for t in ("read_file", "bash", "outline", "read_symbol", "search_code", "checkpoint", "web_search"):
        assert t in names
    # the cloud's own index refresh is not in the contract list, yet the executor answers it (no unknown tool)
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        res = LocalToolExecutor(d).run("intel_sync_local", {"root": ""})
    assert "unknown tool" not in str(res.get("content"))


def test_a_cancel_line_stops_running_commands(tmp_path):
    class Ex(LocalToolExecutor):
        stopped = 0

        def cancel_running(self):
            Ex.stopped += 1
            return 0

    code, out = _run([{"cancel": True}], Ex(str(tmp_path)))
    assert code == 0 and Ex.stopped == 1 and len(out) == 1


def test_bad_lines_are_skipped_never_fatal(tmp_path):
    out = io.StringIO()
    code = serve(".", stdin=io.StringIO("not json\n[1,2]\n\n"), stdout=out, executor=LocalToolExecutor(str(tmp_path)))
    assert code == 0 and len(out.getvalue().splitlines()) == 1


def test_held_lists_waited_commands_and_background_needs_a_session(tmp_path):
    code, out = _run([{"id": "h", "held": "s1"}, {"id": "b", "background": "s1"}], LocalToolExecutor(str(tmp_path)))
    by_id = {o["id"]: o["result"] for o in out[1:]}
    assert by_id["h"] == []
    assert "session" in by_id["b"][0]


def test_session_jobs_reuse_the_terminal_session_code(tmp_path):
    import asyncio
    from webbee.config import Config
    from webbee.session import AgentSession
    from webbee.tools_serve import _Token, session_jobs

    ex = LocalToolExecutor(str(tmp_path))
    jobs = session_jobs(Config.from_env(), _Token(""), ex, asyncio.new_event_loop())
    assert jobs._adopt.__func__ is AgentSession._adopt
    assert callable(ex.keep_on_timeout)
    assert asyncio.run(jobs.background_running()) == []


def test_tools_serve_coding_context_returns_canonical_lightweight_snapshot(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")

    class _FakeIntel:
        ready = True

        def repo_profile(self, *, include_contracts=True):
            data = {
                "repo_key": "rk_demo",
                "content_digest": "c" * 64,
                "file_count": 2,
                "languages": {"python": 1},
                "index_fresh": True,
                "code_map": {"synced": False},
                "test_hint_files": ["pyproject.toml"],
                "endpoint_count": 5,
                "schema_count": 7,
            }
            if include_contracts:
                data["endpoints"] = [{"route": "/heavy"}]
                data["schemas"] = [{"name": "Heavy"}]
            return data

    ex = LocalToolExecutor(str(tmp_path), indexer=_FakeIntel())
    code, out = _run([{"id": "ctx1", "coding_context": True}], ex)
    assert code == 0
    assert out[0]["coding_context"] is True
    res = out[1]["result"]
    assert res["ok"] is True
    ctx = res["coding_context"]
    assert ctx["cwd"] == str(tmp_path.resolve())
    assert ctx["verify_cmd"] == "pytest -q"
    assert "client_now" in ctx
    assert "client_os" in ctx
    assert "read_file" in ctx["client_tools"]
    rp = ctx["repo_profile"]
    assert rp["endpoint_count"] == 5
    assert rp["schema_count"] == 7
    assert rp["content_digest"] == "c" * 64
    assert "endpoints" not in rp
    assert "schemas" not in rp

