"""Per-repo single-instance advisory lock (0.3.25 Part C, second-instance
collision fix): today a second `webbee` launched in the SAME repo derives
the SAME legacy session id as the first (tab-1's `slot_id` is always ""),
so both processes poll/stream the IDENTICAL gateway session and starve each
other -- looks frozen, live-reproduced twice (Valentin, 2026-07-19/20).

`acquire(repo_key)` takes a non-blocking exclusive `flock` on
`~/.cache/webbee/instance-{repo_key}.lock` (same repo-identity/cache-dir
house pattern as `mode_store` — `webbee.repo.compute_repo_key`). The FIRST
process to open a given repo keeps the fd open for its whole lifetime; the
kernel drops the flock automatically the instant that fd closes — process
exit, crash, `kill -9`, all release it for free, no stale-lock cleanup ever
needed anywhere. A SECOND process trying the SAME repo_key finds the lock
already held and gets `held=True` back — `repl._make_session_slot` reads
that to mint a fresh `slot_id` for what would otherwise be its own tab 1,
exactly like every LATER tab already does, and leaves an honest transcript
note instead of silently starving.

Fail-soft in BOTH directions, matching `mode_store`'s posture: ANY error
acquiring the lock (a read-only home, a full disk, no `fcntl` on this
platform, a filesystem that doesn't support `flock` at all) degrades to
"proceed as primary" (`held=False`) — a false negative here is, at worst,
the very starvation this module exists to fix; it is never a reason to
crash the terminal."""
from __future__ import annotations

import os
import re
from uuid import uuid4

_CACHE_DIR = os.path.expanduser("~/.cache/webbee")   # test seam: monkeypatch this name
_SAFE_LOCK_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")
_INSTANCE_ID: "str | None" = None


def get_instance_id() -> str:
    """Return a process-stable Webbee instance identifier for `X-Webbee-Instance`.

    Generated once per OS process so every reconnect from the SAME terminal
    window carries the identical instance id (gateway treats it as a seamless
    same-instance reconnect), while a second terminal window generates a
    distinct id (gateway enforces one-executor and cleanly supersedes the old
    window). Format matches gateway's `^[A-Za-z0-9._-]{3,64}$`.
    """
    global _INSTANCE_ID
    if _INSTANCE_ID is None:
        _INSTANCE_ID = f"wb-{os.getpid()}-{uuid4().hex[:12]}"
    return _INSTANCE_ID


def _path_for(repo_key: str) -> str:
    return os.path.join(_CACHE_DIR, f"instance-{repo_key}.lock")


def _session_lock_path(session_id: str) -> str:
    safe = _SAFE_LOCK_KEY_RE.sub("_", str(session_id or "").strip())[:120]
    return os.path.join(_CACHE_DIR, f"session-{safe}.lock")


def _current_tty() -> str:
    """Best-effort short tty name for holder diagnostics (e.g. 'ttys004'), or ''."""
    import sys
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            fd = stream.fileno()
            if os.isatty(fd):
                name = os.ttyname(fd)
                return os.path.basename(name) if name else ""
        except Exception:
            continue
    return ""


def _read_holder(fd: int) -> dict:
    """Read holder metadata JSON from an already-locked fd, fail-soft."""
    try:
        import json
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 512).decode("utf-8", "replace").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_holder(fd: int) -> None:
    """Write this process's pid/tty/instance metadata into the locked fd, fail-soft."""
    try:
        import json
        payload = json.dumps({
            "pid": os.getpid(),
            "tty": _current_tty(),
            "instance_id": get_instance_id(),
        }).encode("utf-8")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload)
    except Exception:
        pass


class InstanceLock:
    """The result of one `acquire()` call. `held` is True iff SOME OTHER
    process already owned this repo's lock at that moment (this instance is
    SECONDARY); `holder` holds best-effort metadata (`pid`, `tty`, `instance_id`)
    of the holding terminal when `held` is True. `close()` releases the fd (a
    no-op the second time, and on a `held=True` result — there is nothing of
    this instance's own to release) and never raises."""

    def __init__(self, held: bool, fd: "int | None", holder: "dict | None" = None) -> None:
        self.held = held
        self._fd = fd
        self.holder: dict = dict(holder or {})

    def holder_label(self) -> str:
        """Human-readable description of the terminal holding this lock, or ''."""
        parts = []
        pid = self.holder.get("pid")
        if pid:
            parts.append(f"pid {pid}")
        tty = str(self.holder.get("tty") or "").strip()
        if tty:
            parts.append(tty)
        inst = str(self.holder.get("instance_id") or "").strip()
        if not parts and inst:
            parts.append(inst)
        return " · ".join(parts)

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


def _acquire_path(path: str) -> InstanceLock:
    """Acquire a non-blocking exclusive flock on `path`, fail-soft on OS errors."""
    try:
        import fcntl
        os.makedirs(_CACHE_DIR, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except Exception:
        return InstanceLock(held=False, fd=None)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        holder = _read_holder(fd)
        os.close(fd)
        return InstanceLock(held=True, fd=None, holder=holder)
    except Exception:
        os.close(fd)
        return InstanceLock(held=False, fd=None)
    _write_holder(fd)
    return InstanceLock(held=False, fd=fd)


def acquire(repo_key: str) -> InstanceLock:
    """Try to become the primary Webbee for `repo_key`. Never raises: any
    failure along the way degrades to `InstanceLock(held=False, fd=None)`
    (module docstring) — this instance simply proceeds as primary."""
    return _acquire_path(_path_for(repo_key))


def acquire_session(session_id: str) -> InstanceLock:
    """Acquire a per-conversation advisory flock for `session_id`.

    Protects against two tabs or two local Webbee processes attaching to the
    same conversation simultaneously. Empty session_id is a harmless no-op.
    Never raises (same fail-soft posture as `acquire`).
    """
    sid = str(session_id or "").strip()
    if not sid:
        return InstanceLock(held=False, fd=None)
    return _acquire_path(_session_lock_path(sid))


def is_session_held(session_id: str) -> bool:
    """Non-blocking probe: True iff another open fd currently holds the local
    per-conversation flock for `session_id`. Never leaves a lock held."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    lock = acquire_session(sid)
    try:
        return bool(lock.held)
    finally:
        lock.close()
