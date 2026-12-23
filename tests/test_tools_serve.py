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


def test_ping_and_read_do_not_stall_behind_running_write_tool(tmp_path):
    """Inline ping and read_pool must answer immediately even while write_pool is busy with bash."""
    import queue
    import threading

    bash_started = threading.Event()
    bash_release = threading.Event()
    in_q: queue.Queue = queue.Queue()
    out_q: queue.Queue = queue.Queue()

    class _LiveStdin:
        def __iter__(self):
            while True:
                item = in_q.get()
                if item is None:
                    return
                yield item

    class _LiveStdout:
        def write(self, s):
            for line in s.splitlines():
                if line.strip():
                    out_q.put(json.loads(line))
            return len(s)

        def flush(self):
            pass

    class _Ex(LocalToolExecutor):
        def run(self, tool, args):
            if tool == "bash":
                bash_started.set()
                assert bash_release.wait(5), "test never released bash"
                return {"ok": True, "content": "bash done"}
            return super().run(tool, args)

    (tmp_path / "note.txt").write_text("hello-utf8-привет\n", encoding="utf-8")
    ex = _Ex(str(tmp_path))
    result_code: list[int] = []
    t = threading.Thread(
        target=lambda: result_code.append(serve(str(tmp_path), stdin=_LiveStdin(), stdout=_LiveStdout(), executor=ex)),
        daemon=True,
    )
    t.start()

    ready = out_q.get(timeout=5)
    assert ready["ready"] is True
    assert ready["ping"] is True

    in_q.put(json.dumps({"id": "w1", "tool": "bash", "args": {"command": "echo hi"}}) + "\n")
    assert bash_started.wait(5)

    # While bash holds write_pool, both ping and read_file must answer immediately.
    in_q.put(json.dumps({"id": "p1", "ping": True}) + "\n")
    in_q.put(json.dumps({"id": "r1", "tool": "read_file", "args": {"path": "note.txt"}}) + "\n")

    got = {}
    for _ in range(2):
        msg = out_q.get(timeout=3)
        got[msg["id"]] = msg["result"]

    assert got["p1"] == {"ok": True, "alive": True}
    assert got["r1"]["ok"] is True
    assert "hello-utf8-привет" in str(got["r1"]["content"])

    bash_release.set()
    w1 = out_q.get(timeout=3)
    assert w1["id"] == "w1" and w1["result"]["ok"] is True

    in_q.put(None)
    t.join(timeout=5)
    assert result_code == [0]


def test_stray_stdout_print_is_redirected_to_stderr_when_using_sys_stdio(tmp_path, monkeypatch):
    """Noisy print() inside a tool must never corrupt the JSON-lines protocol on real stdout."""
    import sys

    proto_buf = io.StringIO()
    err_buf = io.StringIO()
    in_buf = io.StringIO(json.dumps({"id": "r1", "tool": "noisy", "args": {}}) + "\n")

    class _NoisyEx(LocalToolExecutor):
        def run(self, tool, args):
            print("NOISY LIBRARY WARNING")
            return {"ok": True, "content": "clean"}

    monkeypatch.setattr(sys, "stdin", in_buf)
    monkeypatch.setattr(sys, "stdout", proto_buf)
    monkeypatch.setattr(sys, "stderr", err_buf)

    code = serve(str(tmp_path), executor=_NoisyEx(str(tmp_path)))
    assert code == 0
    lines = [json.loads(x) for x in proto_buf.getvalue().splitlines() if x.strip()]
    assert lines[0]["ready"] is True
    assert lines[1] == {"id": "r1", "result": {"ok": True, "content": "clean"}}
    assert "NOISY LIBRARY WARNING" in err_buf.getvalue()
    assert sys.stdout is proto_buf  # restored on exit


def test_slow_shadow_does_not_block_build_executor_and_attaches_when_ready(tmp_path, monkeypatch):
    """A slow shadow git init must not block tools-serve startup; it attaches asynchronously once ready."""
    import asyncio
    import time
    import webbee.boot as boot
    import webbee.tools_serve as ts

    release = asyncio.Event()
    sentinel_shadow = object()

    async def _slow_shadow(cfg, workspace, factory):
        await asyncio.sleep(0.15)
        return sentinel_shadow

    monkeypatch.setattr(boot, "start_shadow", _slow_shadow)
    monkeypatch.setattr(ts, "_SHADOW_START_TIMEOUT_S", 0.03)
    monkeypatch.setenv("WEBBEE_INTEL", "0")

    t0 = time.monotonic()
    ex = ts.build_executor(str(tmp_path), ts._Token(""))
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5
    assert ex.shadow is None

    deadline = time.monotonic() + 2.0
    while ex.shadow is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ex.shadow is sentinel_shadow


def test_windows_stop_group_kills_whole_tree_and_falls_back_to_proc_kill(monkeypatch):
    """Windows _stop_group must run taskkill /F /T /PID to close grandchild pipes and fall back cleanly."""
    import subprocess
    from webbee import tools as T

    calls = []

    def _fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0)

    class _Proc:
        pid = 4242
        killed = 0

        def kill(self):
            self.killed += 1

    monkeypatch.setattr(subprocess, "run", _fake_run)
    p = _Proc()
    T._stop_group(p, posix=False)
    assert calls and calls[0][0] == ["taskkill", "/F", "/T", "/PID", "4242"]
    assert p.killed == 1

    # Fallback when taskkill is missing or errors
    def _missing(*a, **kw):
        raise FileNotFoundError("no taskkill")

    monkeypatch.setattr(subprocess, "run", _missing)
    p2 = _Proc()
    T._stop_group(p2, posix=False)
    assert p2.killed == 1


