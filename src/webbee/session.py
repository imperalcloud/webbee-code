import asyncio
import hashlib
import json
import os
import time
from collections import OrderedDict, deque

from webbee.coding_context import build_coding_context, detect_verify_cmd
from webbee import proofs as _proofs
from webbee.http import make_client
from webbee.consent import _retire, race_consent
from webbee.frames import (
    DECISION_TYPES,
    _MARATHON_FACT_TYPES,
    _first_time,
    _is_foreign_frame,
    _origin_tag,
    _progress_text,
    _summary,
    decision_note,
    handle_action_frame,
    handle_step_finished,
    handle_step_started,
    handle_tool_request,
    marathon_note,
    render_foreign_frame,
    render_todo_frame,
    show_answer_delta,
    show_guide_frame,
    show_thinking,
    show_tool_result,
    show_thinking_live,
    clear_answer_delta,
    stop_report_lines,
)


# W1 Task 10 (own-task watchdog): a test seam for the deduped-twin-hang clock
# below -- monkeypatched as `webbee.session._monotonic` so a test can drive
# elapsed-time without a real sleep.
_monotonic = time.monotonic

# Deduped-twin hang (W1 front-3b): a turn's task_id can be ring-dropped
# kernel-side as an at-least-once twin, so the shared stream carries ONLY
# frames tagged with OTHER task_ids while this turn's own task_id never
# appears. Left alone the dock spins "working" forever. Past this many
# seconds of foreign-only traffic with zero own frames, end the turn honestly.
_FOREIGN_ONLY_DEADLINE_S = 90.0


_SEEN_KEEP = 64   # kernel re-dispatch only ever targets the CURRENT pending
                  # req_id -- a small recency window is enough; unbounded full
                  # results (file bodies, bash output) were the many-hour-
                  # marathon RAM leak (W1 front-1).


# Kernel silence on THIS turn (2026-10-30 review M7): the dock showed
# "working" forever when the kernel workflow died -- nothing on the stream ever
# says so. Past the first bound the user is told (and the wait goes on: a long
# brain step is legal); past the second the turn ends honestly, the same way
# the foreign-only deadline above ends it. A request the kernel still sends
# later is picked up by the idle attach poll. Only the turn's OWN frames (and
# our own result posts) count as activity; a local tool run or a consent
# prompt is never timed.
_KERNEL_QUIET_NOTE_S = 10 * 60.0
_KERNEL_QUIET_END_S = 30 * 60.0

# The result channel's size bound (2026-10-30 review H5): a view_image result
# carries the whole image as base64, and a big one came back 413 -- the old
# code took any 4xx as delivered, so the kernel waited out its tool-wait
# expiry (up to ~65 min). A result is cut to this before it is posted, with an
# honest note of what was cut.
# The bound is the door's own (measured 2026-11-27: the gateway takes a body of 1 MiB -- nginx
# `client_max_body_size 1m` -- and a view_image result of 1 153 322 bytes came back 413 while this bound stood at
# 4 MB, so the cut never ran). A result is also one workflow signal, kept in the run's history: it stays small.
_RESULT_MAX_BYTES = 960 * 1024


def _size_words(n: int) -> str:
    return f"{n // (1024 * 1024)} MB" if n >= 1024 * 1024 else f"{n // 1024} KB"

# Executed-result record on disk (2026-10-30 review H6): attach() makes the
# kernel re-send the pending request, and the in-memory `seen` map is new for
# every _serve_stream -- so a crash/kill between running a tool and posting its
# result ran it AGAIN (bash twice, an edit applied twice). Each executed
# tool_request's result is written here BEFORE it is posted; a req_id found
# here re-posts the stored result instead of running again.
_RESULT_CACHE_DIR = os.path.expanduser("~/.cache/webbee/results")   # test seam: monkeypatch this name
_RESULT_KEEP = 64                       # per session -- the same recency window as _SEEN_KEEP
_RESULT_STORE_MAX_BYTES = 1024 * 1024   # one stored result; a bigger one is kept cut (it ran once already)
_RESULT_STORE_TTL_S = 24 * 3600.0       # the server keeps 24h of stream -- an older record is never re-sent
_RESULT_DIR_TTL_S = 7 * 24 * 3600.0     # whole session folders untouched this long are removed


def _json_bytes(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))


def _cut_text(text: str, max_bytes: int) -> str:
    return text.encode("utf-8")[:max(0, max_bytes)].decode("utf-8", errors="ignore")


def _cap_result(out: dict, limit: int = _RESULT_MAX_BYTES) -> dict:
    """`out` ({"req_id", "result"}) cut to at most `limit` bytes of JSON. A
    result that fits is returned unchanged. Otherwise big non-text fields (a
    view_image `image_data`) are dropped and named, then `content` is cut with
    a note of how much was sent; if even that does not fit, only ok + the cut
    content go. Never raises."""
    try:
        total = _json_bytes(out)
    except Exception:
        return out
    if total <= limit:
        return out
    res = out.get("result")
    res = dict(res) if isinstance(res, dict) else {"ok": False, "content": str(res)}
    notes = []
    # When a result carries both the new `images` list and legacy `png_base64`, drop the legacy duplicate first.
    if isinstance(res.get("images"), list) and res.get("images") and isinstance(res.get("png_base64"), str) and res["png_base64"]:
        res["png_base64"] = ""
        if _json_bytes({"req_id": out.get("req_id"), "result": res}) <= limit:
            return {"req_id": out.get("req_id"), "result": res}
    for key in [k for k, v in res.items() if k != "content" and isinstance(v, str) and len(v) > 64 * 1024]:
        size = len(res.pop(key))
        if key == "image_data":
            res["native_vision"] = False
            notes.append(f"[image not sent: {size} bytes of image data is over the "
                         f"{_size_words(limit)} a result can carry -- shrink or crop it and view it again]")
        else:
            notes.append(f"[{key} not sent: {size} bytes]")
    if isinstance(res.get("images"), list) and res["images"] and _json_bytes({"req_id": out.get("req_id"), "result": res}) > limit:
        orig_count = len(res["images"])
        kept = list(res["images"])
        while kept and _json_bytes({"req_id": out.get("req_id"), "result": {**res, "images": kept}}) > limit:
            kept.pop()
        res["images"] = kept
        notes.append(f"[images trimmed: kept {len(kept)} of {orig_count} to fit {_size_words(limit)}]")
    content = str(res.get("content", ""))
    note = "\n".join(notes)
    capped = {"req_id": out.get("req_id"), "result": {**res, "content": content + ("\n" + note if note else "")}}
    if _json_bytes(capped) <= limit:
        return capped
    content_bytes = len(content.encode("utf-8"))
    cut_note = (f"\n… [result cut: {content_bytes} bytes of output, only the start is sent -- "
                f"a result can carry at most {_size_words(limit)}]")
    rest = {**res, "content": ""}
    budget = limit - _json_bytes({"req_id": out.get("req_id"), "result": rest}) - _json_bytes(note + cut_note) - 1024
    if budget < limit // 2:     # other big fields (a huge diff) -- send only ok + the cut text
        rest = {"ok": bool(res.get("ok"))}
        budget = limit - 4096 - _json_bytes(note + cut_note)
    # JSON escaping can grow text (quotes, control chars): halve until it fits
    while True:
        head = _cut_text(content, budget)
        capped = {"req_id": out.get("req_id"),
                  "result": {**rest, "content": head + ("\n" + note if note else "") + cut_note}}
        if _json_bytes(capped) <= limit or budget <= 0:
            return capped
        budget //= 2


class _ResultStore:
    """On-disk record of this session's executed tool_request results, one
    small JSON file per req_id under _RESULT_CACHE_DIR/<session>. Keyed by
    task_id + req_id (a req_id's counter can restart in a new kernel run; a
    turn's task_id cannot repeat) and checked against the tool name and age, so
    a stale record is never mistaken for this request. A write-tier tool is
    marked `started` before it runs: a crash during the run leaves the mark,
    and the re-sent request answers "outcome unknown, not run again" instead
    of applying the change twice. Fail-soft both ways: an unreadable or
    unwritable cache is exactly today's behaviour (the tool runs)."""

    def __init__(self, session_id: str, task_id: str) -> None:
        self.task_id = str(task_id or "")
        self.enabled = bool(session_id and self.task_id)
        h = hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:16]
        self.dir = os.path.join(_RESULT_CACHE_DIR, h)

    def _path(self, rid) -> str:
        h = hashlib.sha256(f"{self.task_id}\0{rid}".encode("utf-8")).hexdigest()[:24]
        return os.path.join(self.dir, h + ".json")

    def get(self, rid, tool: str):
        """The stored {"req_id", "result"} for `rid`, or None (not run here)."""
        if not self.enabled or not rid:
            return None
        try:
            with open(self._path(rid), encoding="utf-8") as f:
                rec = json.load(f)
            if (rec.get("task_id") != self.task_id or rec.get("req_id") != rid
                    or rec.get("tool") != tool or time.time() - float(rec.get("at", 0)) > _RESULT_STORE_TTL_S):
                return None
            if rec.get("state") == "started":
                return {"req_id": rid, "result": {
                    "ok": False,
                    "content": (f"{tool} was started before webbee stopped and its outcome is unknown -- "
                                "not run again; check the workspace (git status, read the file) before retrying")}}
            out = rec.get("out")
            return out if isinstance(out, dict) else None
        except Exception:
            return None

    def mark_started(self, rid, tool: str) -> None:
        self._write(rid, {"state": "started", "tool": tool})

    def put(self, rid, tool: str, out: dict) -> None:
        self._write(rid, {"state": "done", "tool": tool, "out": _cap_result(out, _RESULT_STORE_MAX_BYTES)})

    def _write(self, rid, rec: dict) -> None:
        if not self.enabled or not rid:
            return
        try:
            first = not os.path.isdir(self.dir)
            # the user's own: a tool's output may hold anything it read (security review 2026-10-30)
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            try:
                os.chmod(self.dir, 0o700)
            except OSError:
                pass
            path = self._path(rid)
            tmp = f"{path}.{os.getpid()}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({**rec, "task_id": self.task_id, "req_id": rid, "at": time.time()}, f,
                          ensure_ascii=False, default=str)
            os.replace(tmp, path)                     # atomic: a crash mid-write never leaves half a record
            self._prune()
            if first:
                self._prune_old_sessions()
        except Exception:
            pass

    def _prune(self) -> None:
        names = [n for n in os.listdir(self.dir) if n.endswith(".json")]
        if len(names) <= _RESULT_KEEP:
            return
        paths = sorted((os.path.join(self.dir, n) for n in names), key=os.path.getmtime)
        for p in paths[:len(paths) - _RESULT_KEEP]:
            try:
                os.remove(p)
            except OSError:
                pass

    def _prune_old_sessions(self) -> None:
        import shutil
        now = time.time()
        for n in os.listdir(_RESULT_CACHE_DIR):
            p = os.path.join(_RESULT_CACHE_DIR, n)
            try:
                if p != self.dir and os.path.isdir(p) and now - os.path.getmtime(p) > _RESULT_DIR_TTL_S:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass


def _cancel_running(executor) -> None:
    """Kill the commands the executor still runs in its worker thread (Esc /
    stop, 2026-10-30 review H3): cancelling the asyncio task leaves the thread
    -- and its subprocess, up to 3600 s -- running. `cancel_running` is
    optional (an older or fake executor lacks it); never raises."""
    fn = getattr(executor, "cancel_running", None)
    if fn is None:
        return
    try:
        fn()
    except Exception:
        pass


def _remember(seen: OrderedDict, rid, out) -> None:
    """LRU-bounded store for `seen` -- the run() dedup cache. A (re-)store
    always counts as the most-recent touch; the least-recently-touched entry
    is evicted once the store grows past _SEEN_KEEP."""
    seen[rid] = out
    seen.move_to_end(rid)
    while len(seen) > _SEEN_KEEP:
        seen.popitem(last=False)


def _is_transient_status(status: int) -> bool:
    return status >= 500 or status in (408, 429)


def _transient_exceptions():
    # Lazy import (module-level `import httpx` would move httpx's cost to CLI
    # boot -- session.py is imported by repl.py at module top, and the rest of
    # this module already keeps httpx as a run()-local, boot-time-optimization
    # import). `except <call expression>` is valid Python -- the call just
    # has to happen on every except test, which is cheap (import is memoized).
    import httpx
    return (httpx.HTTPError, OSError)


async def _transient_retry(send, *, attempts: int = 5, base: float = 1.0, cap: float = 8.0):
    """Bounded transient-retry for gateway WRITE calls (turn-start POST): a
    502 during a deploy must not kill the turn. Verdict/normal statuses return
    immediately; TRANSPORT errors (httpx.HTTPError/OSError) and 5xx/408/429
    retry with capped backoff -- anything else (a bug in the caller) is not a
    transient condition and must surface immediately, not be retried 5x.
    The LAST failure is returned/raised for the caller's raise_for_status."""
    backoff = base
    last_exc = None
    last_resp = None
    n = max(1, attempts)
    for i in range(n):
        try:
            resp = await send()
            if not _is_transient_status(resp.status_code):
                return resp
            last_resp, last_exc = resp, None
        except _transient_exceptions() as e:
            last_exc, last_resp = e, None
        if i < n - 1:               # never sleep after the FINAL attempt
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, cap)
    if last_exc is not None:
        raise last_exc
    return last_resp


class AgentSession:
    """Client-side driver for one coding turn against the Imperal cloud.
    The brain runs server-side; this is the hands — it streams kernel-
    pre-approved tool_request frames over SSE, runs each tool locally, relays
    confirm_request replies RAW for the brain to interpret, drives the sink
    for live UI, and posts results back until a final frame arrives.

    P1: one POST per turn (server reloads the shared webbee-terminal thread,
    so context carries across turns). Persistent signal-based sessions are P3."""

    def __init__(self, cfg, token_provider, workspace_root: str, mode: str = "default", intel=None,
                 shadow=None, slot_id: str = "", model_tier: str = "", imperal_id: str = "",
                 client=None, instance_id: "str | None" = None) -> None:
        self.cfg = cfg
        self.token_provider = token_provider
        self.workspace_root = workspace_root
        self.mode = mode
        # webbee-code-model-tier-slash-command-v1: "" = server admin default
        # (client never chose one); else "webbeesmart"|"supersmart"|"ultrasmart".
        # Mutated in place by repl.set_slot_tier, exactly like self.mode is
        # mutated by set_slot_mode -- read fresh into coding_context on every
        # turn below, so a mid-session /model change takes effect next turn.
        self.model_tier = model_tier
        self.session_id: str = ""
        self.steps: deque = deque(maxlen=200)
        self._task_id: str = ""
        self._executor = None  # the running turn's LocalToolExecutor -- stop() kills its commands
        self._intel = intel  # IntelService, or None (base install / boot failure)
        self._shadow = shadow  # ShadowGit, or None (git unavailable / boot failure)
        # Cached imperal_id avoids a redundant GET /v1/auth/me (~0.9s) before every turn;
        # seeded from Account on first tab and cleared on /logout or /login.
        self._imperal_id: str = str(imperal_id or "")
        # Optional shared keep-alive httpx.AsyncClient owned by repl.py (0.7.39):
        # reused across turns/doors without closing so TCP+TLS stays warm.
        self._client = client
        # W4b T5: "" (tab-1 / the fallback loop's only slot) keeps every turn's
        # POST body byte-identical to before this feature existed -- a later
        # tab's own short slot_id rides the body as `slot`, and the gateway
        # mints an `-s{slot}`-suffixed session id from it.
        self.slot_id = slot_id
        # One-executor identity: process-stable id sent on SSE /stream and
        # POST /result as `X-Webbee-Instance` so the gateway enforces a single
        # active executor per session while allowing seamless same-window reconnects.
        from webbee.instance_lock import get_instance_id
        self.instance_id: str = get_instance_id() if instance_id is None else str(instance_id)
        self.superseded: bool = False
        self.last_stream_id: str = ""
        self._serving = asyncio.Lock()
        self._session_lock = None
        self._session_lock_sid: str = ""
        self._session_lock_holder: str = ""

    def acquire_session_lock(self, session_id: str) -> bool:
        """Acquire this session's local per-conversation flock (idempotent for
        the same session_id on this AgentSession). Returns True when acquired
        (or already held by this AgentSession), False when another tab/process
        currently holds it."""
        sid = str(session_id or "").strip()
        if not sid:
            self._session_lock_holder = ""
            return True
        if self._session_lock is not None and self._session_lock_sid == sid:
            self._session_lock_holder = ""
            return True
        self.release_session_lock()
        from webbee.instance_lock import acquire_session
        lock = acquire_session(sid)
        if lock.held:
            self._session_lock_holder = lock.holder_label()
            return False
        self._session_lock = lock
        self._session_lock_sid = sid
        self._session_lock_holder = ""
        return True

    def release_session_lock(self) -> None:
        """Release the local per-conversation flock if held. Never raises."""
        lock = self._session_lock
        self._session_lock = None
        self._session_lock_sid = ""
        if lock is not None:
            try:
                lock.close()
            except Exception:
                pass

    def _file_client_factory(self):
        """Zero-arg callable -> ImperalClient, for read_file's native-document
        path (native-document-read-v1).

        A FACTORY, not a client: LocalToolExecutor runs in a worker thread with
        its own event loop, so the client must be built there, not shared from
        here. Returns None when this session has no cloud config -- the read
        then degrades to one honest sentence instead of a crash.

        Threadsafe Loop-Bridge (Python 3.6 - 3.14+):
        token_provider is bound to the main event loop's lock. We bridge it across
        thread boundaries via asyncio.run_coroutine_threadsafe so worker event loops
        never raise RuntimeError: Lock is bound to a different event loop.
        """
        cfg, token_provider = self.cfg, self.token_provider
        if cfg is None or token_provider is None:
            return None

        import asyncio

        try:
            main_loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                main_loop = asyncio.get_event_loop()
            except RuntimeError:
                main_loop = None

        def _make():
            from imperal_mcp.client import ImperalClient

            if main_loop is None or main_loop.is_closed():
                # the session's loop has ended (webbee quitting): its token cannot be asked -- no client, the caller
                # skips this send (2026-11-15: a sync at exit failed with "Event loop is closed")
                return None
            if main_loop.is_running():
                async def _bridged_token_provider() -> str:
                    try:
                        current_loop = asyncio.get_running_loop()
                    except RuntimeError:
                        current_loop = None
                    if current_loop is main_loop:
                        return await token_provider()
                    fut = asyncio.run_coroutine_threadsafe(token_provider(), main_loop)
                    return await asyncio.wrap_future(fut)
                return ImperalClient(cfg, _bridged_token_provider)

            return ImperalClient(cfg, token_provider)

        return _make

    async def _headers(self) -> dict:
        from webbee.http import bearer_headers
        token = await self.token_provider()
        return bearer_headers(token)

    async def _executor_headers(self) -> dict:
        """Auth headers plus `X-Webbee-Instance` for executor-bound endpoints
        (`GET .../stream` and `POST .../result`), keeping `_headers()` exact
        for non-executor calls like `/cancel`."""
        headers = await self._headers()
        inst = str(getattr(self, "instance_id", "") or "").strip()
        if inst:
            headers = {**headers, "X-Webbee-Instance": inst}
        return headers

    async def _post_switch(self, door: str, body: dict) -> bool:
        """The one way a switch made in the terminal reaches the session that is already running: a POST to the
        session's own door at the gateway, which signals the kernel. False when there is no session yet or no live
        one took it -- the next turn's coding_context carries the same value anyway. Never raises."""
        if not self.session_id or self.cfg is None or self.token_provider is None:
            return False
        try:
            import httpx

            headers = await self._headers()
            async with self._http_client(timeout=15) as client:
                kw = {"timeout": 15} if isinstance(client, httpx.AsyncClient) else {}
                resp = await client.post(f"/v1/agent/sessions/{self.session_id}/{door}", json=body, headers=headers, **kw)
            return resp.status_code == 200 and bool((resp.json() or {}).get("ok"))
        except Exception:
            return False

    async def _job_door(self, sid: str, door: str, body: dict):
        """One call of a job door of the gateway for session ``sid``: the kernel's answer as a dict, or None when
        it did not get through (no session, the network, a refusal). Never raises."""
        if not sid or self.cfg is None or self.token_provider is None:
            return None
        try:
            import httpx

            headers = await self._headers()
            async with self._http_client(timeout=20) as client:
                kw = {"timeout": 20} if isinstance(client, httpx.AsyncClient) else {}
                resp = await client.post(f"/v1/agent/sessions/{sid}/jobs/{door}", json=body, headers=headers, **kw)
            if resp.status_code == 200:
                got = resp.json()
                return got if isinstance(got, dict) else None
            if door == "adopt":
                detail = ""
                try:
                    err_body = resp.json()
                    if isinstance(err_body, dict):
                        detail = str(err_body.get("detail") or err_body.get("error") or "").strip()
                except Exception:
                    pass
                return {"ok": False, "error": detail or f"HTTP {resp.status_code}", "status_code": resp.status_code}
            return None
        except Exception:
            return None

    async def report_job(self, sid: str, n: int, stdout: str):
        """Tell the kernel what a job's poll line printed on this machine (``webbee.jobwatch``): the kernel reads
        it with its own reader. The raw output, nothing of the terminal's own."""
        return await self._job_door(sid, f"{int(n)}/report", {"stdout": str(stdout or "")})

    async def background_running(self) -> list:
        """The person sends what this terminal is waiting for to the background (the owner, 2026-11-27). Each
        waited command becomes a job of the session: the kernel gives it its number and its record
        (``SessionJobAdoptWorkflow``), its run folder takes the job's name, and the wait ends -- the process is
        not touched. Returns one line per command, saying what happened; [] when nothing is being waited for.
        A command the kernel did not take stays in the foreground, said with the reason."""
        executor = self._executor
        held = executor.held_running() if executor is not None and hasattr(executor, "held_running") else []
        return [(await self._adopt(h))[1] for h in held]

    async def _adopt(self, h) -> tuple:
        """One waited command becomes a job of the session: ``(moved?, the line that says what happened)``. The
        kernel gives the number and writes the record; the run folder takes the job's name; the wait ends. A
        command the kernel did not take stays where it is."""
        from imperal_sdk import session_jobs as sj

        from webbee import jobs
        sid = self.session_id
        title = " ".join(h.command.split())[:sj.TITLE_CHARS]
        got = await self._job_door(sid, "adopt", {"command": h.command[:2000], "title": title,
                                                  "started_ts": h.started})
        try:
            n = int((got or {}).get("n") or 0)
        except (TypeError, ValueError):
            n = 0
        # the folder is the one the SDK names for this session and number -- what the answer says of it is
        # compared, never used
        if not (got or {}).get("ok") or n < 1 or (got or {}).get("dir") != sj.job_dir(sid, n):
            return False, ("not sent to the background: "
                           + (str((got or {}).get("error") or "the kernel gave it no job number")
                              if got else "the kernel could not be reached") + f" -- `{title}` stays in front")
        if h.proc.poll() is not None:
            return False, f"`{title}` ended before it was moved: its result is the call's own"
        try:
            jobs.link(h, sid, n, title)
        except OSError as exc:
            return False, (f"not sent to the background: {type(exc).__name__} naming job {sj.job_id(n)} on this "
                           f"machine -- `{title}` stays in front")
        jobs.release(h, n)
        return True, (f"{sj.job_id(n)} in the background: `{title}` -- /jobs lists, /job {n} shows its output, "
                      f"/job {n} cancel ends it")

    def keep_on_timeout(self, loop):
        """What the executor does with a command that outlasts its wait: ``(held) -> bool``, run from the
        executor's own thread. The command is not stopped -- it becomes a job (``_adopt``, on the session's
        loop); False when the kernel did not take it in time, and the executor then stops it as before."""
        import asyncio as _asyncio

        def keep(held) -> bool:
            if loop is None or loop.is_closed() or not self.session_id:
                return False
            try:
                return bool(_asyncio.run_coroutine_threadsafe(self._adopt(held), loop).result(timeout=30)[0])
            except Exception:
                return False
        return keep

    async def post_mode(self, mode: str) -> bool:
        """Tell the running session its new coding mode (the kernel's ``set_mode``): autopilot is asked nothing
        from now on, the others are asked again."""
        return await self._post_switch("mode", {"mode": mode})

    async def post_tier(self, tier: str) -> bool:
        """Tell the running session its new model tier (the kernel's ``set_model_tier``): its next step runs on
        that model. Before this the tier travelled only with a turn's start, so a switch made while she worked
        changed the label in the terminal and nothing else."""
        return await self._post_switch("tier", {"tier": tier})

    def clear_identity(self) -> None:
        """Drop cached imperal_id and active session binding (called on /logout or /login, #3514)."""
        self._imperal_id = ""
        self.session_id = ""
        self.release_session_lock()

    async def _resolve_imperal_id(self) -> str:
        if self._imperal_id:
            return self._imperal_id
        from imperal_mcp.client import ImperalClient
        iid = await ImperalClient(self.cfg, self.token_provider).whoami()
        self._imperal_id = str(iid or "")
        return self._imperal_id

    async def run(self, task: str, sink, *, marathon: bool = False, goal: str = "",
                  surface: str = "", steer_iid: str = "", on_accepted=None, origin: str = "") -> str:
        import httpx
        from uuid import uuid4

        from webbee.tools import LocalToolExecutor

        # FIX1 (W1 final review): every turn-start POST needs a stable dedup
        # key. A typed turn mints its own (steer_iid arrives empty); a steer
        # pickup keeps the queue entry's OWN id. Either way, _transient_retry
        # below re-sends this SAME closure -- so a retry after an ambiguous
        # failure (timeout / edge-504 whose first attempt may have already
        # landed) carries the IDENTICAL key, and the kernel's steer-iid ring
        # drops the twin instead of executing the instruction twice.
        steer_iid = steer_iid or uuid4().hex

        # Offload to a worker thread — build_coding_context runs sync
        # subprocess.run(git status, timeout=10) + os.walk; inline on the dock's
        # asyncio loop it froze the whole UI at every turn start.
        coding_context = await asyncio.to_thread(build_coding_context, self.workspace_root, self._intel)
        from webbee import __version__
        coding_context = {
            **coding_context,
            "client_version": __version__,
            # proof_labels: final.proof + the proof_mode frame; late_final: a late answer may come back through the
            # idle inbox as kind "answered" (kernel contract K2, frame pipeline spec v1 step 4)
            "client_capabilities": ["answer_delta", "kernel_notes_field", "guide_inline", *_proofs.CAPABILITIES],
        }
        if self.model_tier:
            coding_context = {**coding_context, "model_tier": self.model_tier}
        from webbee import prefs
        if prefs.kernel_notes():     # the person's `/facts on`: the kernel prints its line of facts under an answer
            coding_context = {**coding_context, "kernel_notes": True}
        # the mode this turn runs under: in autopilot the kernel asks no consent at all (no card, no park); a switch
        # mid-turn reaches the running session through post_mode
        coding_context = {**coding_context, "mode": str(self.mode or "default")}
        # verify_cmd is CLIENT-detected here and carried in coding_context on EVERY turn (spec C5: the kernel picks
        # the turn's shape, so it may need the trusted proof-of-done on a turn the client thought single) -- the
        # command the kernel runs, never brain-authored.
        root = coding_context.get("repo_root") or coding_context.get("cwd") or self.workspace_root
        verify_cmd = await asyncio.to_thread(detect_verify_cmd, root)
        coding_context = {**coding_context, "verify_cmd": verify_cmd}
        imperal_id = await self._resolve_imperal_id()
        executor = LocalToolExecutor(self.workspace_root, indexer=self._intel,
                                     shadow=self._shadow,
                                     client_factory=self._file_client_factory())

        body = {"user_id": imperal_id, "task": task, "coding_context": coding_context,
                "start_now": True}
        if surface:
            # Liveness v2 §B: an idle-steer pickup carries the queued item's
            # origin surface so the kernel adopts it start-path (provenance +
            # [surface] tags). Additive-only -- a typed turn's body is
            # byte-identical to before.
            body["surface"] = surface
        # steer-iid-dedup: ALWAYS present now (FIX1 above) -- W1 turn-start
        # retries need the ring dedup, so a typed turn's minted id rides the
        # body exactly like a pickup's own id. No longer additive-only for
        # this key (surface/marathon/goal above still are).
        body["steer_iid"] = steer_iid
        if origin:
            # G4: who put a picked-up item (person:<surface> | peer:<session> | assignment:<session> | kernel), as the
            # queue item said; the gateway checks it against its own record and never takes it from the client.
            # Additive-only: a typed turn's body has no origin key.
            body["origin"] = origin
        if self.slot_id:
            # W4b T5: slot-suffixed session ids -- the gateway mints
            # {prefix}-{imperal_id}-r{repo_key}-s{slot} when a slot rides the
            # body. Additive-only: "" (tab-1 / fallback's only slot) keeps
            # today's body byte-identical, no "slot" key at all.
            body["slot"] = self.slot_id
        if marathon and goal:
            # no "marathon" flag (spec step 4): the gateway frames every turn the same and the Guide picks its shape;
            # the goal still names what a long run is for
            body["goal"] = goal

        headers = await self._headers()
        async with self._http_client(timeout=60) as client:         # keepalive: reuse shared pool or scoped client
            _post_kw = {"timeout": 60.0} if isinstance(client, httpx.AsyncClient) else {}
            resp = await _transient_retry(lambda: client.post(
                "/v1/agent/sessions", json=body, headers=headers, **_post_kw))
            resp.raise_for_status()
            if on_accepted is not None:
                # the kernel took the turn (2xx): an idle-steer pickup acks its queue item now (inbox schema I v1),
                # in the background -- the stream never waits on it, and a failed ack only means a redelivery the
                # poller dedups by iid
                fut = asyncio.ensure_future(on_accepted())
                fut.add_done_callback(lambda f: f.cancelled() or f.exception())
            _sess = resp.json()
            session_id = _sess["session_id"]
            start_id = _sess.get("last_id", "0-0")
            task_id = _sess.get("task_id", "")
            return await self._serve_stream(sink, client, session_id, start_id, task_id,
                                            executor, marathon=marathon)

    async def attach(self, sink, *, task_id: str, start_id: str, marathon: bool = True,
                     session_id: str = "", force_takeover: bool = False) -> str:
        """Attach-on-poll (idle terminal picks up a kernel-dispatched task):
        NO start POST. A marathon turn woken by a panel/Telegram message
        while this terminal sat idle can dispatch a local tool_request/
        confirm_request that nothing attaches -- the gateway's
        `GET .../pending-steer` response flags this via its additive
        `attach` field (set only when the drain found no items AND the
        session's stream tail holds an unanswered request) and hands the
        client `task_id`/`last_id` to resume from. This session id is
        DERIVED the same way `webbee.steer.derive_session_id` derives it
        for polling in the first place (this AgentSession already knows its
        own workspace + slot_id, so the derivation is reused verbatim, not
        reinvented) -- simply opening the SSE stream against it fires
        `client_connected` server-side, which makes the kernel re-dispatch
        the pending request onto the stream. From there this runs through
        the EXACT SAME frame-loop `run()` uses (`_serve_stream`): tool
        execution, consent racing, dedup, and the final/marathon_paused
        exits all behave identically to a normal turn -- including
        begin_turn/end_turn semantics, busy gates, and Esc/stop (both
        driven by the caller around this call, same as any other turn)."""
        import httpx

        from webbee.steer import derive_session_id
        from webbee.tools import LocalToolExecutor

        sid = str(session_id or "").strip() or await derive_session_id(
            self.cfg, self.token_provider, self.workspace_root,
            slot_id=self.slot_id)
        executor = LocalToolExecutor(self.workspace_root, indexer=self._intel,
                                     shadow=self._shadow,
                                     client_factory=self._file_client_factory())
        async with self._http_client(timeout=60) as client:         # keepalive: reuse shared pool or scoped client
            return await self._serve_stream(sink, client, sid, start_id, task_id,
                                            executor, marathon=marathon,
                                            force_takeover=force_takeover)

    async def takeover(self, sink, *, session_id: str = "", task_id: str = "",
                       start_id: str = "0-0", marathon: bool = True) -> str:
        """Explicit user-requested takeover of a paused/superseded conversation.

        Connects to the gateway stream with this process's `X-Webbee-Instance`
        (bypassing the local flock refusal) so the gateway atomically transfers
        the sole-executor lease here and sends `superseded` to the previous
        window.
        """
        sid = str(session_id or self.session_id or "").strip()
        self.superseded = False
        return await self.attach(
            sink,
            task_id=task_id,
            start_id=start_id,
            marathon=marathon,
            session_id=sid,
            force_takeover=True,
        )

    async def _serve_stream(self, sink, client, session_id: str, start_id: str,
                            task_id: str, executor, *, marathon: bool = False,
                            force_takeover: bool = False) -> str:
        """One active SSE stream per AgentSession at a time (client_connected
        storm defense): a second turn on the same session waits for the first
        instead of opening a parallel socket with the same X-Webbee-Instance."""
        async with self._serving:
            return await self._serve_stream_locked(
                sink, client, session_id, start_id, task_id, executor,
                marathon=marathon, force_takeover=force_takeover,
            )

    async def _serve_stream_locked(self, sink, client, session_id: str, start_id: str,
                                   task_id: str, executor, *, marathon: bool = False,
                                   force_takeover: bool = False) -> str:
        """The frame-loop phase of ONE coding turn -- factored out of `run()`
        (behavior-preserving split) so `attach()` (no start POST at all --
        see there) can drive the identical loop against a session id it
        derived itself instead of one a fresh POST just minted. Sets
        `self.session_id`/`self._task_id` itself (rather than trusting the
        caller already did) so every frame-loop reference to `self._task_id`
        below (the C7 foreign-frame filter, the consent race) sees the
        RIGHT turn's id regardless of which caller reached this point."""
        self.session_id = session_id
        self._task_id = task_id
        if not self.acquire_session_lock(session_id) and not force_takeover:
            self.superseded = True
            self.last_end = "locked_locally"
            who = f" ({self._session_lock_holder})" if self._session_lock_holder else ""
            self._tell(
                sink,
                f"⚠ this session is already held by another terminal{who} "
                "— paused here (press Ctrl+R or run /takeover to take it back)",
            )
            return ""
        self.superseded = False
        self.steps = deque(maxlen=200)
        if getattr(self, "model_tier", ""):
            try:
                setattr(sink, "_active_tier", self.model_tier)
            except Exception:
                pass
        if getattr(self, "mode", ""):
            try:
                setattr(sink, "_active_mode", self.mode)
            except Exception:
                pass

        seen: OrderedDict = OrderedDict()  # req_id -> already-posted result
                                            # (at-least-once dedup); LRU-64 via
                                            # _remember -- see _SEEN_KEEP.
        # Slice-5 T9: id-sets shared across BOTH vocabularies for EXT tools
        # (the kernel reuses the SAME tc["id"] as step_id there), so a step
        # announced by one vocabulary is never re-announced by its
        # dual-emitted twin. step_labels carries a v2 step_started's label
        # forward to its later step_finished (which carries no app_id/tool
        # of its own — facts-only). local_ids tracks LOCAL-tool v2 step_ids,
        # which use a disjoint id space from the tool_request round trip
        # (see webbee.frames' module docstring) and are a pure no-op.
        started: set = set()
        finished: set = set()
        step_labels: dict = {}
        local_ids: set = set()
        step_args: dict = {}       # step_id -> what a server-run step's start frame said was asked

        def _step_record(step_id: str):
            # the kernel's record of a step the SERVER ran, asked for when its line is first opened
            from webbee.details import build_step_ref, fetch_step_detail
            return fetch_step_detail(self.cfg, self.token_provider, build_step_ref(session_id, step_id))
        from webbee.stream import stream_frames
        _fr = getattr(self.token_provider, "force_refresh", None)
        _rc = getattr(sink, "reconnecting", None)
        stream = stream_frames(client, session_id, self._executor_headers, start_id=start_id,
                               force_refresh=_fr, on_retry=_rc)
        # Liveness A: explicit __anext__ pulls (not `async for`) so a
        # pending local consent can RACE the stream. Between iterations at
        # most ONE of carry_task/carry_frame is set — a consent race hands
        # ownership of its pulled-ahead pull back to this loop: a pending
        # task when consent won, an already-pulled frame when the stream
        # won. Everything else is byte-identical to the old async-for.
        carry_task = None    # a still-pending __anext__ task (consent won)
        carry_frame = None   # an already-pulled frame (the stream won)
        _t0 = _monotonic()   # W1 Task 10: own-task watchdog start
        _own_frames = False  # -> True the instant ANY non-foreign frame lands
        from webbee.tools import _WRITE_TIER, PLAN_SAFE_TOOLS
        self._executor = executor           # stop() kills what it still runs
        try:                                # a command that outlasts its wait runs on as a job, never killed
            executor.keep_on_timeout = self.keep_on_timeout(asyncio.get_running_loop())
        except Exception:
            pass
        store = _ResultStore(session_id, task_id)
        loop = asyncio.get_running_loop()
        # a running local command is seen live: the executor names each newest line of its output from its worker
        # thread, the sink shows it on the loop (an optional hook, as tool_diff is -- a plain sink has none)
        _live = getattr(sink, "tool_output", None)
        if _live is not None and hasattr(executor, "on_output"):
            def _heard(line: str, _live=_live, _loop=loop) -> None:
                if line:
                    _loop.call_soon_threadsafe(_live, line)
            executor.on_output = _heard
        # where the terminal stands when it stops answering is written down by the terminal itself (stallwatch)
        from webbee import stallwatch as _sw

        def _stalled(path: str, why: str, _loop=loop, _note=getattr(sink, "note", None)) -> None:
            if _note is not None:
                _loop.call_soon_threadsafe(_note, f"⚠ the terminal stalled: {why} — the stacks are in {path}")
        _sw.ensure(loop, on_stall=_stalled)
        _last_own = loop.time()             # M7: the turn's own last activity
        _quiet_noted = False
        _held_final = ""                    # the newest answer of a marathon turn, shown if a stop follows it
        _held_answered_by = ""
        _held_model_tier = ""
        _held_proof = None                  # final.proof of the newest milestone of a marathon turn
        _held_proof_mode = ""
        self.last_proof = None              # final.proof of this turn (headless prints its line)
        self.last_end = ""                  # how this turn ended, once the kernel says it
        _got_final = False                  # True once a terminal final/marathon_complete arrived
        _answer_turn_seq = None             # latest turn_seq seen on answer_delta frames
        # Non-blocking tool dispatch: a slow local tool must never hold back SSE frame reads
        # or ack posts for neighboring requests (2026-11-29 live: parallel view_image calls
        # starved sibling acks past the kernel's 3x15s deadline). Read-tier tools run
        # concurrently; write-tier tools still ack immediately and serialize on prior work.
        in_flight: dict = {}                # req_id -> running tool Task
        pending_reposts: dict = {}          # req_id -> duplicate-request repost count while in-flight
        repost_tasks: set = set()           # background repost tasks for already-finished req_ids
        last_write = None                   # latest in-flight write-tier Task (serialization barrier)
        _sw_active: dict = {}               # sid -> active watchdog status label
        _killed_running = False             # H3: call _cancel_running(executor) once on cancel

        def _sw_set(key: str, label: str) -> None:
            if label:
                _sw_active[key] = label
            else:
                _sw_active.pop(key, None)
            _sw.mark(next(iter(_sw_active.values()), ""))

        async def _repost_cached(cached_out: dict, tool_name: str) -> None:
            nonlocal _last_own, _quiet_noted
            await self._post_result(client, session_id, cached_out, sink=sink, tool=tool_name)
            _last_own, _quiet_noted = loop.time(), False

        async def _run_tool_req(req_frame: dict, req_tag: str, wait_on: tuple) -> None:
            nonlocal _last_own, _quiet_noted, _killed_running
            req_rid = req_frame.get("req_id")
            req_sid = str(req_rid or "")
            req_tool = str(req_frame.get("tool", "") or "")
            try:
                if req_frame.get("ack"):
                    # Acknowledge immediately before waiting on any barrier or running the tool.
                    await self._post_ack(client, session_id, req_rid)
                for dep in wait_on:
                    if dep is not None and not dep.done():
                        await dep
                stored = await asyncio.to_thread(store.get, req_rid, req_tool)
                if stored is not None:
                    # H6: ran before this client restarted (or was killed mid-run) -- never run twice.
                    req_out = stored
                    _remember(seen, req_rid, req_out)
                    _note = getattr(sink, "note", None)
                    if _note is not None:
                        try:
                            _note(f"↺ {req_tool} already ran before the reconnect — its result is sent again, "
                                  "not run twice")
                        except Exception:
                            pass
                else:
                    # a call the kernel issued itself (by="kernel": its evidence, the reality index, the code map's
                    # sync) is the kernel's measurement: run and answered like any other, never shown or priced as
                    # her step -- one quiet "the kernel checked N" line (live 2026-12-05)
                    _by_kernel = req_frame.get("by") == "kernel"
                    # UI rendering is guarded so it can never block the result POST below.
                    if _first_time(req_sid, started):
                        try:
                            if _by_kernel:
                                _kc = getattr(sink, "kernel_checked", None)
                                if _kc is not None:
                                    _kc(req_tool)
                            else:
                                sink.tool_start(req_tag + req_frame.get("tool", ""), req_frame.get("args", {}))
                        except Exception:
                            pass
                    if req_tool in _WRITE_TIER:
                        await asyncio.to_thread(store.mark_started, req_rid, req_tool)
                    _sw_set(req_sid, f"tool {req_tool}")
                    try:
                        req_out = await asyncio.to_thread(handle_tool_request, req_frame, executor)
                    except asyncio.CancelledError:
                        # H3: Esc cancels this await, not the worker thread --
                        # kill the command it runs, then let the cancel through.
                        if not _killed_running:
                            _killed_running = True
                            _cancel_running(executor)
                        raise
                    finally:
                        _sw_set(req_sid, "")
                    req_out = _cap_result(req_out)
                    # H6: written BEFORE the post -- a crash after this line re-sends instead of re-running.
                    await asyncio.to_thread(store.put, req_rid, req_tool, req_out)
                    res = req_out["result"]
                    if _first_time(req_sid, finished) and not _by_kernel:
                        try:
                            show_tool_result(sink, req_tag + req_frame.get("tool", ""), bool(res.get("ok")),
                                             _summary(res), req_frame.get("args", {}), res)
                            _diff = res.get("diff") if isinstance(res, dict) else ""
                            if _diff:
                                _td = getattr(sink, "tool_diff", None)
                                if _td is not None:
                                    _td(req_frame.get("tool", ""), _diff)
                            self.steps.append({"step_id": req_sid,
                                               "label": req_frame.get("tool", ""),
                                               "ok": bool(res.get("ok"))})
                        except Exception:
                            pass
                    _remember(seen, req_rid, req_out)
                _sw_set(req_sid, f"post the result of {req_tool}")
                try:
                    ok_posted = await self._post_result(client, session_id, req_out, sink=sink, tool=req_tool)
                    if self.superseded:
                        return
                    while ok_posted and pending_reposts.get(req_rid, 0) > 0:
                        pending_reposts[req_rid] -= 1
                        ok_posted = await self._post_result(client, session_id, req_out, sink=sink, tool=req_tool)
                        if self.superseded:
                            return
                finally:
                    _sw_set(req_sid, "")
                _last_own, _quiet_noted = loop.time(), False
            finally:
                pending_reposts.pop(req_rid, None)
                if in_flight.get(req_rid) is asyncio.current_task():
                    in_flight.pop(req_rid, None)

        async def _drain_tools() -> None:
            while in_flight or repost_tasks:
                batch = list(in_flight.values()) + list(repost_tasks)
                if not batch:
                    break
                await asyncio.gather(*batch)

        try:
            while True:
                if carry_frame is not None:
                    frame, carry_frame = carry_frame, None
                else:
                    if carry_task is None:
                        carry_task = asyncio.ensure_future(stream.__anext__())
                    # The pending pull stays in carry_task while it is awaited,
                    # so the finally below retires it on any exit (Esc, the
                    # silence deadline) -- asyncio.wait never cancels it.
                    quiet = loop.time() - _last_own
                    bound = _KERNEL_QUIET_END_S if _quiet_noted else _KERNEL_QUIET_NOTE_S
                    done, _ = await asyncio.wait({carry_task}, timeout=max(0.0, bound - quiet))
                    if not done:
                        if in_flight or repost_tasks:
                            # Local tools are actively running; the kernel is waiting on us, not silent.
                            _last_own, _quiet_noted = loop.time(), False
                            continue
                        quiet = loop.time() - _last_own
                        if quiet >= _KERNEL_QUIET_END_S:
                            _note = getattr(sink, "note", None)
                            if _note is not None:
                                _note(f"⚠ no activity from the kernel for {int(quiet // 60)} min — this turn is "
                                      "ended here; anything the kernel still sends is picked up when the "
                                      "terminal is idle")
                            return ""
                        if not _quiet_noted and quiet >= _KERNEL_QUIET_NOTE_S:
                            _quiet_noted = True
                            _note = getattr(sink, "note", None)
                            if _note is not None:
                                _note(f"⏳ no activity from the kernel for {int(quiet // 60)} min — "
                                      "still waiting (Esc stops the turn)")
                        continue
                    pull, carry_task = carry_task, None
                    try:
                        frame = pull.result()
                    except StopAsyncIteration:
                        break
                _fid = frame.get("_sse_id") if isinstance(frame, dict) else None
                if _fid:
                    self.last_stream_id = str(_fid)
                ftype = frame.get("type")

                if ftype == "superseded":
                    self.superseded = True
                    self.last_end = "superseded"
                    self.release_session_lock()
                    self._tell(
                        sink,
                        "⚠ this session continued in another terminal "
                        "— paused here (press Ctrl+R or run /takeover to take it back)",
                    )
                    return ""

                if force_takeover and self._session_lock is None:
                    # Opportunistically claim the local flock once the superseded window releases it.
                    self.acquire_session_lock(session_id)

                # A frame from a DIFFERENT turn on the shared persistent stream
                # (task_id absent on legacy kernels -> treated as own). C7 safety:
                # foreign actionable frames are NEVER executed/consented and NEVER
                # end this turn -- but instead of vanishing they (and any origin-
                # stamped cross-surface display frame, e.g. a Telegram-steered
                # turn's progress) now render ONE tagged, display-only line.
                if _is_foreign_frame(frame, self._task_id):
                    render_foreign_frame(frame, sink)
                    if (not _own_frames and self._task_id
                            and _monotonic() - _t0 > _FOREIGN_ONLY_DEADLINE_S):
                        # Deduped-twin hang (W1 front-3b): the kernel ring
                        # dropped this turn's task as a twin -- its task_id
                        # will never appear on the stream. Foreign traffic
                        # flowing + zero own frames is the signature; end
                        # honestly instead of spinning "working" forever.
                        _note = getattr(sink, "note", None)
                        if _note is not None:
                            _note("⚠ this message produced no work of its own "
                                  "(likely a duplicate the kernel dropped) — done waiting")
                        return ""
                    continue
                _own_frames = True
                _last_own, _quiet_noted = loop.time(), False

                # Live steer topology: a Telegram/panel-steered turn keeps THIS
                # client's task_id (the terminal stays the sole executor) with
                # `origin` stamped -- tag the text renders below; everything
                # else (execution, dedup, consent, accounting) is unchanged.
                _tag = _origin_tag(frame)

                if ftype == "tool_request":
                    rid = frame.get("req_id")
                    tool = str(frame.get("tool", "") or "")
                    if rid in in_flight:
                        # Already taken and running: never execute twice, but ack re-sent
                        # requests immediately (after reconnect/wake, kernel waits on ack/result)
                        # and repost result once ready.
                        pending_reposts[rid] = pending_reposts.get(rid, 0) + 1
                        if frame.get("ack"):
                            _at = asyncio.create_task(self._post_ack(client, session_id, rid))
                            repost_tasks.add(_at)
                            _at.add_done_callback(repost_tasks.discard)
                    elif rid in seen:
                        seen.move_to_end(rid)
                        _rt = asyncio.create_task(_repost_cached(seen[rid], tool))
                        repost_tasks.add(_rt)
                        _rt.add_done_callback(repost_tasks.discard)
                    elif self.mode == "plan" and tool not in PLAN_SAFE_TOOLS:
                        # M3: plan mode is read-only on THIS side too -- refuse inline without running.
                        if frame.get("ack"):
                            await self._post_ack(client, session_id, rid)
                        out = {"req_id": rid, "result": {
                            "ok": False,
                            "content": f"plan mode: {tool} changes files/runs commands -- not run"}}
                        _pb = getattr(sink, "plan_blocked", None)
                        if _pb is not None:
                            try:
                                _pb(tool)
                            except Exception:
                                pass
                        _remember(seen, rid, out)
                        await self._post_result(client, session_id, out, sink=sink, tool=tool)
                        _last_own, _quiet_noted = loop.time(), False
                    else:
                        _is_write = tool in _WRITE_TIER
                        if _is_write:
                            _wait_on = tuple(t for t in in_flight.values() if not t.done())
                        elif last_write is not None and not last_write.done():
                            _wait_on = (last_write,)
                        else:
                            _wait_on = ()
                        _task = asyncio.create_task(_run_tool_req(frame, _tag, _wait_on))
                        in_flight[rid] = _task
                        if _is_write:
                            last_write = _task

                elif ftype == "confirm_request":
                    rid = frame.get("req_id")
                    if rid in seen:
                        seen.move_to_end(rid)
                        await self._post_result(client, session_id, seen[rid], sink=sink)
                    else:
                        if self.mode == "plan":
                            sink.plan_blocked(frame.get("tool", ""))
                        # Liveness A: the local prompt races the stream so a
                        # consent answered from ANOTHER surface (Telegram
                        # relay) unfreezes this terminal instead of leaving
                        # the dock stuck on `approve? y/n`.
                        race = await race_consent(frame, sink, stream,
                                                  mode=self.mode, task_id=self._task_id)
                        carry_task, carry_frame = race.carry_task, race.carry_frame
                        if race.stream_ended:
                            break
                        if race.out is not None:
                            _remember(seen, rid, race.out)
                            await self._post_result(client, session_id, race.out, sink=sink)
                        _last_own, _quiet_noted = loop.time(), False   # a consent wait is the user's, not the kernel's

                elif ftype == "panel_release_required":
                    sink.panel_release(frame.get("panel_url", ""), frame.get("summary", ""))

                elif ftype in DECISION_TYPES:   # Decision v1: shown only; the person decides on a device / panel
                    _note = decision_note(frame)
                    if _note:
                        sink.progress(_note)

                elif ftype == "action":  # R2 — ext-tool call (server-side) surfaced in the feed
                    handle_action_frame(frame, sink, started, finished, self.steps, fetch=_step_record)

                elif ftype == "step_started":  # v2 (Slice-5 T8 dual-emit)
                    handle_step_started(frame, sink, started, step_labels, local_ids, step_args)

                elif ftype == "step_finished":  # v2 (Slice-5 T8 dual-emit)
                    handle_step_finished(frame, sink, finished, step_labels, self.steps, local_ids,
                                         step_args, _step_record)

                elif ftype == "thinking":  # system-driven reasoning -> the 💭 block
                    # The selected tier belongs to THIS running AgentSession: passing it keeps the visible
                    # reasoning colour in lock-step with the model that produced the frame.
                    show_thinking(sink, _tag, _progress_text(frame), self.model_tier, frame)

                elif ftype == "thinking_delta":  # the thought as it is being written -> the live line
                    show_thinking_live(sink, _tag, frame)

                elif ftype == "proof_mode":  # K2: the Guide set or raised the proof mode of this turn
                    _pm = _proofs.parse_mode(frame.get("mode"))
                    if _pm:
                        _pm_hook = getattr(sink, "proof_mode_changed", None)
                        if callable(_pm_hook):
                            _pm_hook(_pm, str(frame.get("reason") or "").strip())
                        else:
                            setattr(sink, "_proof_mode", _pm)

                elif ftype == "guide":  # inline Guide speech (opening / beat / ack_steer)
                    _ftid = frame.get("task_id", "")
                    if _ftid and self._task_id and _ftid != self._task_id:
                        continue
                    show_guide_frame(sink, frame, tag=_tag)

                elif ftype == "answer_delta":  # live answer chunk (Guide lead-in / streaming words) -> live tail
                    _ftid = frame.get("task_id", "")
                    if _ftid and self._task_id and _ftid != self._task_id:
                        continue
                    _seq = frame.get("turn_seq")
                    if isinstance(_seq, int) and not isinstance(_seq, bool):
                        if _answer_turn_seq is not None and _seq < _answer_turn_seq:
                            continue
                        if _answer_turn_seq is not None and _seq > _answer_turn_seq:
                            clear_answer_delta(sink)
                        _answer_turn_seq = _seq
                    show_answer_delta(sink, frame)

                elif ftype == "progress":  # P2 — dual-reads llm_text (v2) / text (legacy)
                    _text = _progress_text(frame)
                    sink.progress(_tag + _text if _text else "")

                elif ftype == "usage":  # P2 — cumulative tokens + credits (Slice C; raw $ stays server-side)
                    sink.usage(
                        int(frame.get("tokens", 0) or 0),
                        int(frame.get("credits", 0) or 0),
                    )
                    # billing spec K.3: the charged turn's split rides the same frame (kernel I.3); a sink
                    # without the hook (a minimal one) keeps the two totals only
                    _split_keys = ("fresh_in", "cache_read", "cache_write", "out", "service_credits")
                    _bd_hook = getattr(sink, "usage_breakdown", None)
                    if _bd_hook is not None and frame.get("charged") and any(k in frame for k in _split_keys[:4]):
                        _bd_hook({k: int(frame.get(k, 0) or 0) for k in _split_keys})

                elif ftype in ("task_queued", "task_dequeued"):
                    # Full-queue-layer K1: a follow-up queued into the RUNNING
                    # kernel session shows in the live queue panel the instant
                    # it queues (tagged by origin) and leaves the panel when
                    # the kernel drains it. These frames carry NO task_id
                    # (they belong to the session, not a turn), so the C7
                    # filter never eats them; getattr-guarded like todos/
                    # queued_run — a minimal sink drops them, a render error
                    # never breaks the loop. Terminal-origin rows render TOO
                    # (mid-turn inject, 0.3.15): an injected line never sits
                    # in the LOCAL panel — the kernel's echo is its only row,
                    # and task_dequeued clears it when the turn absorbs it.
                    _origin = str(frame.get("origin", "") or "")
                    _hook = getattr(sink, "remote_queued" if ftype == "task_queued"
                                    else "remote_dequeued", None)
                    if _hook is not None:
                        _iid = str(frame.get("steer_iid", "") or "")
                        try:
                            if ftype == "task_queued":
                                _hook(_origin, str(frame.get("text", "") or ""), _iid)
                            else:
                                _hook(_origin, _iid)
                        except Exception:
                            pass
                    # another agent's message also stays in the scrollback: its
                    # panel row leaves as soon as the turn takes it
                    _say = getattr(sink, "agent_message", None)
                    if ftype == "task_queued" and _origin == "agent" and _say is not None:
                        _msg_text = str(frame.get("text", "") or "")
                        _msg_iid = str(frame.get("steer_iid", "") or "")
                        _kw = {}
                        if frame.get("whole"):
                            _kw["whole"] = str(frame.get("whole") or "")
                        if frame.get("who"):
                            _kw["who"] = str(frame.get("who") or "")
                        _sess = str(frame.get("session") or frame.get("conversation")
                                    or frame.get("from_session") or "")
                        if _sess:
                            _kw["session"] = _sess
                        _when = str(frame.get("when") or frame.get("at") or "")
                        if _when:
                            _kw["when"] = _when
                        try:
                            if _kw:
                                try:
                                    _say(_msg_text, _msg_iid, **_kw)
                                except TypeError:
                                    _say(_msg_text, _msg_iid)
                            else:
                                _say(_msg_text, _msg_iid)
                        except Exception:
                            pass
                    elif ftype == "task_queued" and _origin == "job":
                        _jnotice = getattr(sink, "job_notice", None)
                        if _jnotice is not None:
                            try:
                                _jnotice(str(frame.get("whole") or frame.get("text") or ""),
                                         iid=str(frame.get("steer_iid") or ""))
                            except Exception:
                                pass

                elif ftype in ("job_started", "job_finished", "job_ended", "job_status"):
                    _jnotice = getattr(sink, "job_notice", None)
                    if _jnotice is not None:
                        try:
                            from webbee.blocks import format_duration
                            _dur = str(frame.get("duration") or "")
                            if not _dur and frame.get("duration_s") is not None:
                                _dur = format_duration(frame.get("duration_s"))
                            _status = str(frame.get("status") or frame.get("state") or "")
                            if not _status:
                                _status = "started" if ftype == "job_started" else "done"
                            if frame.get("exit_code") is not None and "exit" not in _status:
                                _status = f"{_status} (exit {frame.get('exit_code')})"
                            _jnotice(
                                str(frame.get("line") or frame.get("text") or ""),
                                job_id=str(frame.get("job_id") or frame.get("id") or ""),
                                title=str(frame.get("title") or ""),
                                status=_status,
                                duration=_dur,
                                body=str(frame.get("tail") or frame.get("output") or frame.get("body") or ""),
                                footer=str(frame.get("footer") or (f"log: {frame['log']}" if frame.get("log") else "")),
                                iid=str(frame.get("iid") or ""),
                            )
                        except Exception:
                            pass

                elif ftype == "user_message":
                    # Block 1 realtime steer sync: a remote surface (Desktop, iOS, Panel, Telegram)
                    # steered this live terminal session; render it cleanly via foreign_turn (deduped).
                    _um_surface = str(frame.get("surface") or "").strip()
                    _um_text = str(frame.get("text") or frame.get("content") or "").strip()
                    _um_id = str(frame.get("client_msg_id") or frame.get("id") or frame.get("turn_id") or "")
                    _seen_um = getattr(sink, "_seen_remote_user_msgs", None)
                    if _seen_um is None:
                        _seen_um = set()
                        setattr(sink, "_seen_remote_user_msgs", _seen_um)
                    if (
                        _um_text
                        and _um_surface not in ("", "terminal")
                        and (not _um_id or _um_id not in _seen_um)
                    ):
                        if _um_id:
                            if len(_seen_um) > 512:
                                _seen_um.clear()
                            _seen_um.add(_um_id)
                        _ft = getattr(sink, "foreign_turn", None)
                        if _ft is not None:
                            try:
                                _ft(_um_surface, "user", _um_text)
                            except Exception:
                                pass

                elif ftype == "agent_message_sent":  # this session's agent wrote to another session
                    _sent = getattr(sink, "agent_sent", None)
                    if _sent is not None:
                        try:
                            _when = str(frame.get("when") or frame.get("at") or "")
                            _skw = {"ok": bool(frame.get("ok")), "note": str(frame.get("note") or ""),
                                    "iid": str(frame.get("iid") or "")}
                            if _when:
                                _skw["when"] = _when
                            try:
                                _sent(str(frame.get("to") or ""), str(frame.get("whole") or ""), **_skw)
                            except TypeError:
                                _skw.pop("when", None)
                                _sent(str(frame.get("to") or ""), str(frame.get("whole") or ""), **_skw)
                        except Exception:
                            pass

                elif ftype == "marathon_complete":  # U4 — the whole GOAL is done: terminal
                    # how the run ended, as the kernel says it (answer | question | brake; "" from a kernel that
                    # does not say): a question waits for the person's reply -- the dock shows it as such
                    self.last_end = str(frame.get("end") or "")
                    setattr(sink, "_awaits_reply", bool(frame.get("awaits_reply")) or self.last_end == "question")
                    setattr(sink, "_answered_by", str(frame.get("answered_by") or _held_answered_by or "").strip())
                    setattr(sink, "_final_model_tier", str(frame.get("model_tier") or _held_model_tier or "").strip())
                    self.last_proof = _proofs.parse_proof(frame.get("proof")) or _held_proof
                    setattr(sink, "_final_proof", self.last_proof)
                    setattr(sink, "_final_proof_mode", _proofs.parse_mode(frame.get("proof_mode")) or _held_proof_mode)
                    _raw_kn = frame.get("kernel_notes")
                    setattr(
                        sink,
                        "_kernel_notes",
                        [str(x).strip() for x in _raw_kn if str(x or "").strip()]
                        if isinstance(_raw_kn, list)
                        else [],
                    )
                    # a stop that ends as a question carries the kernel's report of it: the facts under the words
                    _err_blk = getattr(sink, "error_block", None)
                    if _err_blk is not None:
                        from webbee import i18n as _i18n
                        _lang = getattr(sink, "_ui_lang", lambda: _i18n.resolve_lang())()
                        _facts = stop_report_lines(frame.get("report"), lang=_lang)
                        if _facts:
                            _err_blk(
                                "\n".join(_facts),
                                severity="warning",
                                title=_i18n.t("kernel_waits_title", lang=_lang),
                                glyph_key="pause",
                            )
                    else:
                        _facts = stop_report_lines(frame.get("report"))
                        _note = getattr(sink, "note", None)
                        if _facts and _note is not None:
                            _note("\n".join(["⏸ The work waits on you. What the kernel holds:", *_facts]))
                    await _drain_tools()
                    _got_final = True
                    return frame.get("text", "")

                elif ftype in _MARATHON_FACT_TYPES:  # U4 — marathon plan/milestone/pause/todo
                    # Facts-only. A `todo` fact carries the FULL list -> the
                    # dedicated full-checklist render (falls back to the old
                    # one-line note on a minimal sink). The other facts render
                    # ONE human-readable line. Guarded: a minimal sink (no
                    # `note`) simply drops the fact rather than crashing the
                    # turn (the stream reader already tolerates unknown frame
                    # types by ignoring them).
                    if ftype == "todo":
                        render_todo_frame(frame, sink)
                    elif ftype == "marathon_paused" and getattr(sink, "error_block", None) is not None:
                        from webbee import i18n as _i18n
                        _lang = getattr(sink, "_ui_lang", lambda: _i18n.resolve_lang())()
                        _why = str(frame.get("why") or "").strip()
                        _reason = str(frame.get("reason") or frame.get("summary") or "").strip()
                        _title = _i18n.t("kernel_stop_title" if _why else "marathon_stopped", lang=_lang)
                        _lines = []
                        if _why:
                            _lines.append(_why)
                            _lines.extend(stop_report_lines(frame.get("report"), lang=_lang))
                        elif _reason:
                            _lines.append(_reason)
                        sink.error_block("\n".join(_lines), severity="warning", title=_title, glyph_key="pause")
                    else:
                        _note = getattr(sink, "note", None)
                        if _note is not None:
                            _note(marathon_note(frame))
                    if ftype == "marathon_paused":
                        # Parked (out-of-credits / consent / runaway) -> end the
                        # turn so the dock leaves "working"; the note shows why, and
                        # the run resumes on the user's next reply. The kernel's task
                        # queue stays alive server-side while parked -- tell the sink
                        # via marathon_parked() so end_turn keeps the queue-panel's
                        # remote rows (tagged parked) instead of wiping them (W1
                        # front-3b: an empty panel over a non-empty kernel queue lies).
                        # getattr-guarded like every other sink hook here: a minimal
                        # sink drops it, a crashing hook never breaks the turn.
                        _parked = getattr(sink, "marathon_parked", None)
                        if _parked is not None:
                            try:
                                _parked(str(frame.get("reason", "") or ""))
                            except Exception:
                                pass
                        self.last_end = str(frame.get("end") or "brake")       # a pause is the kernel's stop
                        setattr(sink, "_answered_by", str(frame.get("answered_by") or _held_answered_by or "").strip())
                        setattr(sink, "_final_model_tier", str(frame.get("model_tier") or _held_model_tier or "").strip())
                        self.last_proof = _proofs.parse_proof(frame.get("proof")) or _held_proof
                        setattr(sink, "_final_proof", self.last_proof)
                        setattr(sink, "_final_proof_mode", _proofs.parse_mode(frame.get("proof_mode")) or _held_proof_mode)
                        # the answer delivered before the stop is the turn's text: the person reads it under the
                        # stop line ("" only when the kernel sent none)
                        return _held_final

                elif ftype == "final":
                    # In a MARATHON a `final` is a PER-MILESTONE result, NOT the end
                    # of the run -> keep streaming (the goal ends on marathon_complete
                    # / marathon_paused, or a user-stop `final` with stopped=true). A
                    # non-marathon coding turn's `final` is terminal (unchanged).
                    if marathon and not frame.get("stopped"):
                        # kept: when a stop follows it (marathon_paused), this text is all the person gets to
                        # read of why the work stopped -- it was dropped, and the stop showed as one line with
                        # nothing under it (live 2026-11-19: nine stops, each answered by a bare "continue")
                        clear_answer_delta(sink)
                        if frame.get("text") or "answered_by" in frame:
                            _held_answered_by = str(frame.get("answered_by") or "").strip()
                        if frame.get("text") or "model_tier" in frame:
                            _held_model_tier = str(frame.get("model_tier") or "").strip()
                        _held_final = (_tag + str(frame.get("text") or "")) if frame.get("text") else _held_final
                        if frame.get("proof") is not None or frame.get("proof_mode"):
                            _held_proof = _proofs.parse_proof(frame.get("proof")) or _held_proof
                            _held_proof_mode = _proofs.parse_mode(frame.get("proof_mode")) or _held_proof_mode
                        _liid = _proofs.late_iid(frame)
                        if _liid:                          # K2: shown from the stream -> the inbox copy is acked
                            await self._ack_late_final(_liid)
                            _proofs.first_showing(_liid)
                        continue
                    # I-VISIBLE-ASSISTANT-QUESTION: stash the kernel's own
                    # awaits_reply fact on the sink itself (run()'s return
                    # contract is a bare str -- widening it here would touch
                    # every caller). end_turn() reads + clears it, so a sink
                    # with no support for the field (a bare test double)
                    # just never sees the attribute -- harmless getattr.
                    setattr(sink, "_awaits_reply", bool(frame.get("awaits_reply")))
                    setattr(sink, "_answered_by", str(frame.get("answered_by") or "").strip())
                    setattr(sink, "_final_model_tier", str(frame.get("model_tier") or "").strip())
                    self.last_proof = _proofs.parse_proof(frame.get("proof"))
                    setattr(sink, "_final_proof", self.last_proof)
                    setattr(sink, "_final_proof_mode", _proofs.parse_mode(frame.get("proof_mode")))
                    _raw_kn = frame.get("kernel_notes")
                    setattr(
                        sink,
                        "_kernel_notes",
                        [str(x).strip() for x in _raw_kn if str(x or "").strip()]
                        if isinstance(_raw_kn, list)
                        else [],
                    )
                    await _drain_tools()
                    _got_final = True
                    _text = frame.get("text", "")
                    _liid = _proofs.late_iid(frame)
                    if _liid:
                        # K2 (late_final): a final this client read after its turn had ended; the same answer waits in
                        # the idle inbox as "final.<entry id>" -- ack it so it is never drawn a second time
                        await self._ack_late_final(_liid)
                        if not _proofs.first_showing(_liid):
                            return ""                      # already drawn from the inbox as a correction
                    return _tag + _text if _text else ""
        finally:
            # H3: cancel any still-running tool tasks and await their cancel handlers (which kill running commands).
            _active_tools = [t for t in in_flight.values() if not t.done()]
            _active_reposts = [t for t in repost_tasks if not t.done()]
            for _t in _active_tools:
                _t.cancel()
            for _t in _active_reposts:
                _t.cancel()
            if _active_tools or _active_reposts:
                await asyncio.gather(*_active_tools, *_active_reposts, return_exceptions=True)
            _sw.mark("")
            # Never leak a pulled-ahead __anext__ past the loop (e.g. an
            # exit while a consent race's carry is still pending).
            if not _got_final:
                clear_answer_delta(sink)
            if carry_task is not None:
                await _retire(carry_task)
            _aclose = getattr(stream, "aclose", None)
            if _aclose is not None:
                try:
                    await _aclose()
                except Exception:
                    pass
            self.release_session_lock()

        return ""

    async def _ack_late_final(self, iid: str) -> None:
        """K2: tell the inbox a late final was shown from the stream, so the poller never hands it over again."""
        if not (iid and self.session_id and self.cfg is not None and self.token_provider is not None):
            return
        import socket
        from webbee import thread as _thread
        reader = f"webbee-stream:{socket.gethostname()}:{os.getpid()}"[:80]
        try:
            await _thread.ack_pending_steer(self.cfg, self.token_provider, self.session_id, iid, reader)
        except Exception:
            pass                             # fail-soft: the poller's own dedup (first_showing) still holds

    # Patient delivery backoff (~85s total, aligned with Desktop agent.rs ~90s):
    # survives gateway deploys, transient Wi-Fi/NAT drops, and laptop wakeups without
    # losing tool results. Tests override per-instance to (0.0, ...).
    _result_delays = (0.5, 1.5, 3.0, 5.0, 10.0, 15.0, 20.0, 30.0)
    _ack_delays = (0.2, 0.8, 2.0)      # class attr — tests override per instance
    _ack_timeout = 5.0                 # the word is small; a slow post must not hold the tool back

    async def _post_ack(self, client, session_id: str, req_id) -> bool:
        """Tell the kernel this terminal TOOK a request, before the tool runs (2026-11-26: a request the
        terminal never answered held its session 18 minutes -- between "sent" and "began" there was no fact).
        It goes by the door a result takes, as ``{"state": "ack"}`` -- no outcome in it, so it is never read as
        the result. Retries transient network/5xx/timeout errors and a single 401 refresh; a tool still runs
        even if the ack cannot be delivered."""
        url = f"/v1/agent/sessions/{session_id}/result"
        payload = {"req_id": req_id, "result": {"state": "ack"}}
        refreshed = False
        delays = [0.0, *self._ack_delays]
        transient = (*_transient_exceptions(), asyncio.TimeoutError)
        while delays:
            delay = delays.pop(0)
            if delay:
                await asyncio.sleep(delay)
            try:
                headers = await self._executor_headers()
                r = await asyncio.wait_for(
                    client.post(url, json=payload, headers=headers),
                    timeout=self._ack_timeout)
            except transient:
                continue
            except Exception:
                return False
            status = int(getattr(r, "status_code", 0) or 0)
            if 200 <= status < 300:
                return True
            if status == 409:
                self.superseded = True
                self.release_session_lock()
                return False
            if status == 410:
                return False
            if status == 401 and not refreshed:
                refreshed = True
                _fr = getattr(self.token_provider, "force_refresh", None)
                if _fr is not None:
                    _auth = next((v for k, v in (headers or {}).items() if str(k).lower() == "authorization"), "")
                    _stale = _auth[7:].strip() if isinstance(_auth, str) and _auth.lower().startswith("bearer ") else None
                    try:
                        if _stale:
                            try:
                                await _fr(_stale)
                            except TypeError:
                                await _fr()
                        else:
                            await _fr()
                    except Exception:
                        pass
                delays.insert(0, 0.0)
                continue
            if _is_transient_status(status):
                continue
            return False
        return False

    async def _post_result(self, client, session_id: str, out: dict, *, sink=None, tool: str = "") -> bool:
        """POST one result under its req_id; True once a 2xx took it. Never
        raises into the stream loop. W1: bounded transient retries (5xx/408/
        429, transport errors) -- the kernel dedups by req_id, so a duplicate
        post is safe. 2026-10-30 review H5: only a 2xx counts as delivered (a
        413/400/422 used to count too, and the kernel then waited out its
        tool-wait expiry, up to ~65 min). A 401 refreshes the token once and
        posts again; any other refusal posts a small {"ok": false} note under
        the SAME req_id so the kernel moves on with the reason. A result that
        could not be delivered at all is told to the sink."""
        url = f"/v1/agent/sessions/{session_id}/result"
        refreshed = False
        last = ""
        verdict = False       # the gateway answered with a non-retryable status
        delays = list((0.0,) + tuple(self._result_delays))
        while delays:
            delay = delays.pop(0)
            if delay:
                await asyncio.sleep(delay)
            try:
                headers = await self._executor_headers()
                r = await client.post(url, json=out, headers=headers)
            except Exception as e:
                last, verdict = type(e).__name__, False
                continue
            status = int(getattr(r, "status_code", 0) or 0)
            if 200 <= status < 300:
                return True
            if status == 409:
                self.superseded = True
                self.release_session_lock()
                return False
            if status == 410:
                # Turn already closed on the gateway/kernel — stop cleanly without a bogus fallback POST.
                return False
            last = f"{status} {getattr(r, 'reason_phrase', '') or ''}".strip()
            if status == 401 and not refreshed:
                refreshed = True
                _fr = getattr(self.token_provider, "force_refresh", None)
                if _fr is not None:
                    _auth = next((v for k, v in (headers or {}).items() if str(k).lower() == "authorization"), "")
                    _stale = _auth[7:].strip() if isinstance(_auth, str) and _auth.lower().startswith("bearer ") else None
                    try:
                        if _stale:
                            try:
                                await _fr(_stale)
                            except TypeError:
                                await _fr()
                        else:
                            await _fr()
                    except Exception:
                        pass
                delays.insert(0, 0.0)          # post again at once with the new token
                continue
            if _is_transient_status(status):
                verdict = False
                continue
            verdict = True
            break
        size = 0
        try:
            size = _json_bytes(out)
        except Exception:
            pass
        rid = out.get("req_id") if isinstance(out, dict) else None
        if verdict and rid is not None:
            # The gateway refused THIS body (too large, malformed, expired
            # auth that survived a refresh): a small note still unblocks the
            # kernel, with the reason, instead of a silent wait.
            note = {"req_id": rid, "result": {
                "ok": False, "content": f"result could not be delivered: {last}, {size} bytes"}}
            try:
                headers = await self._executor_headers()
                r = await client.post(url, json=note, headers=headers)
                if 200 <= int(getattr(r, "status_code", 0) or 0) < 300:
                    self._tell(sink, f"⚠ the result of {tool or 'a tool'} could not be delivered ({last}, "
                                     f"{size} bytes) — the kernel was told it failed")
                    return False
            except Exception:
                pass
        self._tell(sink, f"⚠ the result of {tool or 'a tool'} could not be delivered to the kernel "
                         f"({last or 'no answer'}) — it is sent again when the kernel asks for it again")
        return False

    @staticmethod
    def _tell(sink, text: str) -> None:
        _note = getattr(sink, "note", None) if sink is not None else None
        if _note is None:
            return
        try:
            _note(text)
        except Exception:
            pass

    def _http_client(self, *, timeout: float = 60.0):
        """Yield the injected keep-alive client without closing it, or open a
        scoped client for callers/tests that did not supply one."""
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _scope():
            shared = getattr(self, "_client", None)
            if shared is not None:
                yield shared
                return
            async with make_client(self.cfg, timeout=timeout) as client:
                yield client

        return _scope()

    async def stop(self) -> None:
        """P5g: server-side stop for Esc/Ctrl-C. Posts a cancel for the
        in-flight turn so the kernel tears down server-side (not just the
        local asyncio task). Fail-soft — the local task.cancel() the dock
        already does is what actually tears the UI down, so a network error
        here must never raise into the key-binding handler. The commands the
        local executor still runs are killed first (review H3): the thread a
        cancelled tool runs in does not stop with the task."""
        _cancel_running(getattr(self, "_executor", None))
        if not self.session_id:
            return
        try:
            headers = await self._headers()
            shared = getattr(self, "_client", None)
            if shared is not None:
                await shared.post(
                    f"/v1/agent/sessions/{self.session_id}/cancel", headers=headers,
                )
            else:
                async with make_client(self.cfg, timeout=10) as client:
                    await client.post(
                        f"/v1/agent/sessions/{self.session_id}/cancel", headers=headers,
                    )
        except Exception:
            pass
