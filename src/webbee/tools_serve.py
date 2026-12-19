"""``webbee tools-serve``: this terminal's own tool executor for another client on the same computer.

Owner 2026-12-14: every tool Webbee Code runs in the terminal must run in Webbee Desktop too, fully. One executor
for both - the desktop starts this process in the agent's folder and hands it each tool the cloud asks for; the
answers are the terminal's, byte for byte, and a tool added here is in the desktop at once.

The wire is JSON lines on stdin / stdout:
  out, first:  {"ready": true, "version": "...", "tools": [names this executor runs], "coding_context": true}
  in:          {"id": "...", "tool": "read_file", "args": {...}, "token": "<optional fresh access token>"}
  out:         {"id": "...", "result": {...the tool's result, as the terminal posts it...}}
  in:          {"id": "...", "coding_context": true} -> {"id", "result": {...canonical coding_context + verify_cmd...}}
  in:          {"cancel": true}  -> every running command is stopped (the person pressed Stop)
  in:          {"id": "...", "held": "<session id>"} -> {"id", "result": [{"command", "started"}]}: the commands waited for
  in:          {"id": "...", "background": "<session id>"} -> {"id", "result": [lines]}: they go to the background
A request may carry "session_id": a command that outlasts its wait becomes a job of that session (not stopped),
exactly as in the terminal (AgentSession.keep_on_timeout / _adopt, the same code).
Requests run side by side (a long command never holds a read); writes and commands one at a time, like the terminal.
The process ends when stdin closes. Nothing is printed to stdout but these lines; logs go to webbee.log.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from webbee import __version__

# the tools that change files or run commands: one at a time, the terminal's own rule (tools._WRITE_TIER)
_SERIAL = frozenset({"write_file", "append_file", "edit_file", "multi_edit", "bash", "shell",
                     "checkpoint", "checkpoint_rollback"})


_FILE_WRITES = frozenset({"write_file", "append_file", "edit_file", "multi_edit"})


class _Token:
    """The access token the client gave last; a request may bring a fresh one (the client refreshes it)."""

    def __init__(self, token: str) -> None:
        self.value = token
        self._lock = threading.Lock()

    def set(self, token: str) -> None:
        if token:
            with self._lock:
                self.value = token

    async def __call__(self) -> str:
        with self._lock:
            return self.value


def tool_names() -> list:
    """Every tool this executor runs: the client-run tools of the shared contract, the same list the terminal sends
    as ``client_tools``."""
    try:
        from imperal_sdk.tool_contract import shell_tools
        return sorted(t.name for t in shell_tools("webbee") if t.executed_by == "client")
    except Exception:
        from webbee.tools import LocalToolExecutor
        return sorted(n[3:] for n in dir(LocalToolExecutor) if n.startswith("_t_"))


def build_executor(root: str, token: _Token):
    """The executor exactly as the terminal session builds it: code index, time machine, cloud client."""
    from webbee.config import Config
    from webbee.tools import LocalToolExecutor
    from webbee import boot

    cfg = Config.from_env()
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, name="webbee-tools-loop", daemon=True).start()

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    shadow = run(boot.start_shadow(cfg, root, None))

    def client_factory():
        from imperal_mcp.client import ImperalClient
        return ImperalClient(cfg, token)

    ex = LocalToolExecutor(root, indexer=None, shadow=shadow, client_factory=client_factory)
    if cfg.intel_enabled:
        # a big folder indexes for minutes: the executor answers at once and the code index joins when it is built
        # (the terminal boots the same way); until then the code tools say the index is not ready
        def _attach(fut) -> None:
            try:
                intel, _watch = fut.result()
            except Exception:
                return
            if intel is not None:
                if hasattr(intel, "attach_vault"):
                    intel.attach_vault(client_factory)
                ex.indexer = intel

        asyncio.run_coroutine_threadsafe(boot.start_intel(cfg, root, None), loop).add_done_callback(_attach)
    ex._serve_jobs = session_jobs(cfg, token, ex, loop)
    return ex


def session_jobs(cfg, token, executor, loop):
    """The terminal session's own job code for this executor (AgentSession: _job_door, _adopt, keep_on_timeout,
    background_running - the same functions, no copy): a command that outlasts its wait becomes a job of the
    session; the person can send what is waited for to the background."""
    from webbee.session import AgentSession

    class _Jobs:
        _headers = AgentSession._headers
        _http_client = AgentSession._http_client
        _job_door = AgentSession._job_door
        _adopt = AgentSession._adopt
        background_running = AgentSession.background_running
        keep_on_timeout = AgentSession.keep_on_timeout

        def __init__(self) -> None:
            self.cfg, self.token_provider, self._executor, self._client = cfg, token, executor, None
            self.session_id = ""
            self.loop = loop

    jobs = _Jobs()
    executor.keep_on_timeout = jobs.keep_on_timeout(loop)
    return jobs


def serve(root: str, stdin=None, stdout=None, executor=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    token = _Token(os.environ.get("WEBBEE_TOOLS_TOKEN", ""))
    out_lock = threading.Lock()

    def say(obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=str)
        with out_lock:
            stdout.write(line + "\n")
            stdout.flush()

    try:
        ex = executor or build_executor(os.path.realpath(root), token)
    except Exception as e:  # the client falls back to its own tools and says why
        say({"ready": False, "version": __version__, "error": f"{type(e).__name__}: {e}"})
        return 1
    names = tool_names()
    # which of them change files or run commands - the terminal's own list (plan mode refuses these)
    # which change files or run commands, and which plan mode may run - the terminal's own lists; plan mode runs
    # only `plan_safe` (an allowlist: a tool added later is refused there until it is a read)
    from webbee.tools import _WRITE_TIER, PLAN_SAFE_TOOLS
    say({"ready": True, "version": __version__, "tools": names,
         "writes": sorted(t for t in names if t in _WRITE_TIER),
         "plan_safe": sorted(PLAN_SAFE_TOOLS),
         "coding_context": True})

    serial = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="webbee-tool")

    def handle(req: dict) -> None:
        rid = req.get("id")
        tool = str(req.get("tool") or "")
        raw_args = req.get("args")
        args: dict = raw_args if isinstance(raw_args, dict) else {}
        if isinstance(raw_args, str):   # some providers send the arguments as a JSON string: run() reads it
            args = raw_args  # type: ignore[assignment]
        try:
            if tool in _SERIAL:
                with serial:
                    res = ex.run(tool, args)
            else:
                res = ex.run(tool, args)
        except Exception as e:  # run() never raises; this is the last guard so the client never waits forever
            res = {"ok": False, "content": f"{type(e).__name__}: {e}"}
        if isinstance(res, dict) and tool in _FILE_WRITES and isinstance(args, dict) and "path" not in res:
            try:   # the changed file, by the terminal's own path rule - the client shows where it is
                res["path"] = ex._rel(args)
            except Exception:
                pass
        say({"id": rid, "result": res})

    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(req, dict):
            continue
        token.set(str(req.get("token") or ""))
        jobs = getattr(ex, "_serve_jobs", None)
        if jobs is not None and req.get("session_id"):
            jobs.session_id = str(req.get("session_id"))
        if req.get("coding_context") is not None:
            pool.submit(_coding_context_op, req, ex, say)
            continue
        if req.get("held") is not None or req.get("background") is not None:
            pool.submit(_jobs_op, req, ex, jobs, say)
            continue
        if req.get("cancel"):
            try:
                ex.cancel_running()
            except Exception:
                pass
            continue
        if req.get("tool"):
            pool.submit(handle, req)
    pool.shutdown(wait=True)
    return 0


def _coding_context_op(req: dict, ex, say) -> None:
    """Build the canonical lightweight coding_context (+ verify_cmd) for another client
    (Webbee Desktop) using the terminal's own build_coding_context and this runner's
    already-live code index — zero logic duplication."""
    rid = req.get("id")
    try:
        from webbee.coding_context import build_coding_context, detect_verify_cmd
        ws = str(getattr(ex, "root", "") or os.getcwd())
        ctx = build_coding_context(ws, intel=getattr(ex, "indexer", None))
        root = ctx.get("repo_root") or ctx.get("cwd") or ws
        ctx["verify_cmd"] = detect_verify_cmd(root)
        say({"id": rid, "result": {"ok": True, "coding_context": ctx}})
    except Exception as e:
        say({"id": rid, "result": {"ok": False, "error": f"{type(e).__name__}: {e}"}})


def _jobs_op(req: dict, ex, jobs, say) -> None:
    """What the person does with waited commands: list them, or send them to the background (as jobs)."""
    rid = req.get("id")
    try:
        if req.get("held") is not None:
            held = ex.held_running() if hasattr(ex, "held_running") else []
            say({"id": rid, "result": [{"command": h.command, "started": h.started} for h in held]})
            return
        if jobs is None:
            say({"id": rid, "result": ["the background needs a session: none here"]})
            return
        jobs.session_id = str(req.get("background") or jobs.session_id)
        lines = asyncio.run_coroutine_threadsafe(jobs.background_running(), jobs.loop).result(timeout=90)
        say({"id": rid, "result": list(lines)})
    except Exception as e:
        say({"id": rid, "result": [f"{type(e).__name__}: {e}"]})


def main(argv=None) -> None:
    import argparse
    p = argparse.ArgumentParser(prog="webbee tools-serve")
    p.add_argument("--root", default=os.getcwd(), help="the agent's folder")
    a = p.parse_args(argv)
    raise SystemExit(serve(a.root))
