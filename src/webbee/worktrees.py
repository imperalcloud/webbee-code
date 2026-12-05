"""Auto-worktree isolation for same-repo second tabs (W4b T5). Opening a
SECOND session tab against a repo root some OTHER slot already has open
gives that tab its own `git worktree` checkout — parallel writes from two
tabs in the same repo no longer collide (the "my drill leaked into your
thread" class of bug). Every call here is synchronous (plain `subprocess`) —
callers run it via `asyncio.to_thread` so a slow/hanging git never blocks the
event loop.

Fail-soft by design: ANY failure (no git binary, not a git repo, a dirty ref,
disk full, timeout) returns None/False rather than raising — the caller
degrades to the SHARED checkout with an honest note, never blocking the tab
from opening at all."""
import os
import subprocess

WORKTREE_ROOT = os.path.expanduser("~/.cache/webbee/worktrees")
_ADD_TIMEOUT_S = 30
_STATUS_TIMEOUT_S = 10


def worktree_path(repo_root: str, slot_id: str) -> str:
    """PURE — the deterministic path a given (repo_root, slot_id) pair would
    live at, `{basename}-{slot_id}` under the shared cache root. Two repos
    with the same basename can't collide in practice: slot_id is minted
    fresh per tab (uuid4 hex), so the pair is unique even then."""
    basename = os.path.basename(os.path.normpath(repo_root)) or "repo"
    return os.path.join(WORKTREE_ROOT, f"{basename}-{slot_id}")


def create_worktree(repo_root: str, slot_id: str) -> "str | None":
    """`git worktree add <path> HEAD` off `repo_root` — returns the new
    worktree's path on success, None on ANY failure (missing git, repo_root
    not a git repo, a path collision, timeout). Never raises."""
    path = worktree_path(repo_root, slot_id)
    sweep_dead_worktrees(repo_root)
    try:
        os.makedirs(WORKTREE_ROOT, exist_ok=True)
        # locked with this process's pid: a sweep from any later tab keeps it while this Webbee lives
        proc = subprocess.run(
            ["git", "-C", repo_root, "worktree", "add", "--lock", "--reason", f"{_LOCK_PREFIX}{os.getpid()}",
             path, "HEAD"],
            capture_output=True, text=True, timeout=_ADD_TIMEOUT_S,
        )
        if proc.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    return path


def is_clean(path: str) -> bool:
    """True iff `git status --porcelain` at `path` reports no changes at
    all. A dirty worktree is never removed (sweep_dead_worktrees)."""
    try:
        proc = subprocess.run(
            ["git", "-C", path, "status", "--porcelain"],
            capture_output=True, text=True, timeout=_STATUS_TIMEOUT_S,
        )
        return proc.returncode == 0 and not proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False


_LOCK_PREFIX = "webbee pid "


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True                          # it exists, owned by someone else: never ours to judge
    return True


def _held_by_live_webbee(lock_reason: "str | None") -> bool:
    """A worktree locked by a Webbee whose process still runs is in use. A lock that is not ours (a person's own
    `git worktree lock`) is kept too: only a dead Webbee's lock, or no lock, lets a sweep look further."""
    if lock_reason is None:
        return False
    if not lock_reason.startswith(_LOCK_PREFIX):
        return True
    try:
        return _pid_alive(int(lock_reason[len(_LOCK_PREFIX):].strip()))
    except ValueError:
        return True


def _head_is_kept(repo_root: str, head: str) -> bool:
    """True when some branch, remote branch or tag contains ``head``: removing the checkout loses no commit."""
    try:
        proc = subprocess.run(["git", "-C", repo_root, "for-each-ref", "--count=1", "--contains", head,
                               "refs/heads", "refs/remotes", "refs/tags"],
                              capture_output=True, text=True, timeout=_STATUS_TIMEOUT_S)
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def sweep_dead_worktrees(repo_root: str) -> list:
    """Remove this repo's tab worktrees under the cache root that nobody can need any more: not held by a live
    Webbee, no uncommitted change, and their commit kept by a branch or tag. Anything else stays (a dirty one is
    never touched). Live 2026-12-05: 61 tab worktrees, 359 MB, piled up because none was ever removed. Returns the
    paths removed; never raises."""
    removed = []
    try:
        proc = subprocess.run(["git", "-C", repo_root, "worktree", "list", "--porcelain"],
                              capture_output=True, text=True, timeout=_STATUS_TIMEOUT_S)
        if proc.returncode != 0:
            return removed
    except (OSError, subprocess.SubprocessError):
        return removed
    root = os.path.realpath(WORKTREE_ROOT) + os.sep
    entries, cur = [], {}
    for line in proc.stdout.splitlines() + [""]:
        if not line.strip():
            if cur:
                entries.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key] = val if key != "locked" else (val or "")
    for e in entries:
        path = e.get("worktree") or ""
        if not path or not os.path.realpath(path).startswith(root):
            continue                                   # only the worktrees Webbee itself made
        if _held_by_live_webbee(e.get("locked")):
            continue
        if not is_clean(path) or not _head_is_kept(repo_root, e.get("HEAD") or ""):
            continue
        try:
            done = subprocess.run(["git", "-C", repo_root, "worktree", "remove", "--force", "--force", path],
                                  capture_output=True, text=True, timeout=_ADD_TIMEOUT_S)
            if done.returncode == 0:
                removed.append(path)
        except (OSError, subprocess.SubprocessError):
            continue
    return removed


def list_worktrees() -> list:
    """Every worktree directory ever created under the cache root (this
    process or a past one) — a plain filesystem listing, no git calls, so it
    never blocks or fails on a broken checkout. [] when the cache root
    itself doesn't exist yet (no worktree has ever been created)."""
    if not os.path.isdir(WORKTREE_ROOT):
        return []
    return sorted(
        os.path.join(WORKTREE_ROOT, name)
        for name in os.listdir(WORKTREE_ROOT)
        if os.path.isdir(os.path.join(WORKTREE_ROOT, name))
    )
