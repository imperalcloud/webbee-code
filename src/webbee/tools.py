import logging
import os
import re
import subprocess
import threading
import time

from imperal_sdk import code_index as ci
from imperal_sdk import tool_contract as ci_contract
from datetime import datetime


# Tools that MUTATE the workspace -> auto-checkpoint before each run: the contract's writes and commands (the SDK's
# one list, ICNLI 3.5) that change files; a rollback snapshots itself, so not listed.
_WRITE_TIER = set((ci_contract.names_by_effect("write", "webbee", "client")
                   | ci_contract.names_by_effect("run", "webbee", "client")) - {"checkpoint_rollback"})
# The tools plan mode runs -- the ones that only read: the contract's reads, and the few this executor answers beyond
# the contract (an allowlist: any tool added later is refused in plan mode until it reads -- security review 2026-10-30)
PLAN_SAFE_TOOLS = frozenset(ci_contract.names_by_effect("read", "webbee", "client") | {
    "read_url", "web_search", "view_image", "intel_sync_local", "intel_sync_remote"})

SNAPSHOT_UNCOVERED_NAMED = 20        # the paths a snapshot left out that one result names (the rest is a count)


def snapshot_fact(cp, shadow=None) -> dict:
    """What a tool result says of the snapshot taken before it: ``{"id", "uncovered": [[path, why]...], "more"}`` --
    the id to roll back to and what the snapshot does NOT hold (a file too large, a virtualenv, a repository it
    could not list), ``more`` being how many beyond the named; or ``{"none": why}`` when no snapshot was taken."""
    if not isinstance(cp, dict) or not cp.get("id"):
        why = str(getattr(shadow, "last_error", "") or getattr(shadow, "pause_reason", "") or "the snapshot failed")
        return {"none": why}
    left = [[str(p), str(w)] for p, w in (cp.get("uncovered") or []) if p]
    out = {"id": str(cp["id"]), "uncovered": left[:SNAPSHOT_UNCOVERED_NAMED]}
    if len(left) > SNAPSHOT_UNCOVERED_NAMED:
        out["more"] = len(left) - SNAPSHOT_UNCOVERED_NAMED
    return out


# Informational stale-view warning appended to a SUCCESSFUL edit/write when
# the on-disk file is newer than the agent's last read (external edit under
# the agent). Never blocks the work -- the brain just learns to re-read.
_STALE_NOTE = "\n⚠ file changed on disk since you last read it — re-read to be safe"

# Every successful write_file/edit_file/multi_edit computes a unified diff
# (0.3.40, I-STREAM-STEP-DIFF): cheap (difflib on two already-in-memory
# strings, no subprocess, no extra disk I/O beyond the write that already
# happened) and capped so a rewritten 50k-line file can never blow up a
# frame or the terminal -- the point is "what changed", not "the whole file
# again". A binary/undecodable file (caught by the caller's own try/except)
# never reaches this -- no diff is produced rather than a garbled one.
_DIFF_CAP = 4000

# Output discipline (I-TOOLS-HONEST-TRUNCATION): EVERY tool that can emit an
# unbounded amount of text caps it AND says so. Silence is the bug -- a capped
# result that looks complete makes the agent conclude "that's all there is"
# and reason from a half-truth. Measured before this existed: `bash` returned
# 200,001 chars uncapped (one `cat` of a big log burned the context), and
# `grep` returned exactly 200 of 500 real matches with NO marker at all.
_BASH_OUT_CAP = 30000          # chars of combined stdout+stderr
_GLOB_MAX = 2000               # paths a glob answers with (the rest counted)
_GREP_HIT_CAP = 200            # matching lines
_READ_LINE_CAP = 2000          # lines per read_file call without explicit limit (a file over the whole bound)
# A file up to this many lines (and chars: a minified one) is read WHOLE, a window asked or
# not (2026-10-30: a 592-line file was read ~40 times in 35-70 line windows shifted by 5 and
# edited from a stale memory of it -- the kernel's frame kept a whole read only ~300 lines; it
# keeps a file whole up to 5000 now, in the cached head). The team's repositories: p99 ~1450
# lines, the longest 5934.
_READ_WHOLE_LINES = 5000
_READ_WHOLE_CHARS = 250_000
# A longer code file, read without a window, answers with its OUTLINE first (CPC outline /
# read_symbol); offset/limit reads any window of it.
_OUTLINE_FIRST_LINES = _READ_WHOLE_LINES


def _truncated(text: str, cap: int, unit: str = "chars") -> str:
    """PURE. Cap `text`, appending an HONEST marker when anything was dropped.
    Keeps the HEAD (where errors and headers live) and the TAIL (where summaries live) and states how much is gone
    so the agent can decide to narrow the command instead of assuming it saw
    everything."""
    t = text or ""
    if len(t) <= cap:
        return t
    dropped = len(t) - cap
    # the head AND the tail (2026-10-30 review: a test run, a build, a compiler print their summary at the END --
    # kept only by its head, a long pytest run never showed which tests failed)
    head, tail = cap // 3, cap - cap // 3
    return (t[:head] +
            f"\n\n… ⚠ TRUNCATED: {dropped:,} of {len(t):,} {unit} hidden here -- showing the first {head:,} and the "
            f"last {tail:,}. Narrow the command (head/tail/grep) to see the middle.\n\n" + t[-tail:])


def _norm(text: str, eol: str) -> str:
    """``text`` in the file's own line endings' working form: a CRLF file is edited as ``\n`` text."""
    return text.replace("\r\n", "\n") if eol == "\r\n" else text


def _read_text(p: str) -> tuple:
    """``(text, eol)`` of a file read with its line endings kept (2026-10-30 review: a text-mode read and write turned a
    CRLF file into LF -- or an LF file into CRLF on Windows -- whole, on every edit, while the diff showed one line):
    a file whose every line ends in CRLF is worked on as ``\n`` text and written back in CRLF; any other file as it
    is."""
    with open(p, "r", encoding="utf-8", newline="") as f:
        raw = f.read()
    crlf = raw.count("\r\n")
    eol = "\r\n" if crlf and crlf == raw.count("\n") else "\n"
    return _norm(raw, eol), eol


def _write_text(p: str, text: str, eol: str = "\n") -> None:
    """Write ``text`` (``\n`` lines) in ``eol`` line endings, atomically: a temporary file beside it, then a rename
    (2026-10-30 review: open "w" truncated first -- a crash or a full disk left a cut source file). The file's mode
    is kept."""
    import tempfile
    data = _norm(text, eol).replace("\n", "\r\n") if eol == "\r\n" else text
    d = os.path.dirname(p) or "."
    fd, tmp = tempfile.mkstemp(prefix=".webbee-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        try:
            os.chmod(tmp, os.stat(p).st_mode & 0o7777)
        except OSError:
            pass                          # a new file: the default mode
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _stop_group(proc, posix: bool) -> None:
    """Stop a command and every process it started: SIGTERM to its group, SIGKILL 3 s later
    (Windows: taskkill /F /T /PID to terminate the whole process tree so grandchildren never
    keep stdout pipes open, with fallback to proc.kill())."""
    import signal
    try:
        if posix:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
        else:
            pid = getattr(proc, "pid", None)
            if pid:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                proc.kill()
            except (OSError, ProcessLookupError):
                pass
    except (OSError, ProcessLookupError):
        pass


def _whole_log(held) -> bytes:
    """Everything a stopped command wrote, read once it is gone (what it printed while it was being stopped too)."""
    try:
        held.proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    try:
        with open(os.path.join(held.folder, "log"), "rb") as f:
            return f.read()
    except OSError:
        return b""


def _backgrounded(held, out: str, waited: int = 0) -> dict:
    """The result of a command that went to the background while the agent's call was waiting for it -- sent there
    by the person, or (``waited``: the call's own bound, in seconds) because it outlasted the wait. It did NOT
    finish: the result says so first and is never ``ok`` -- an unfinished command is no proof of anything."""
    from imperal_sdk import session_jobs as sj
    jid = sj.job_id(held.job)
    why = (f"STILL RUNNING AFTER {int(waited)} s -- NOT STOPPED, NOT FINISHED" if waited
           else "SENT TO THE BACKGROUND BY THE PERSON -- NOT FINISHED")
    head = (f"[{why}: this command runs on as job {jid} of this "
            f"session on the person's own machine; its outcome is not known yet. job_status(id=\"{jid}\") reads "
            f"the end of its output, job_cancel(id=\"{jid}\") ends it, and this session is told when it ends. "
            "Do not run it again"
            + ("; go on with what does not need its result." if waited else ".") + "]")
    full = len(out)
    out = _truncated(out, _BASH_OUT_CAP)
    return {"ok": False, "content": head + ("\nits output until now:\n" + out if out.strip() else ""),
            "backgrounded": True, "job": jid, "output_chars": full, "truncated": full > _BASH_OUT_CAP}


def _last_line(chunk: bytes) -> str:
    """PURE. The newest non-empty line of a piece of a command's output (a progress bar redraws with a carriage
    return: its newest state is the line)."""
    for line in reversed(re.split(r"[\r\n]+", chunk.decode("utf-8", "replace"))):
        if line.strip():
            return line.strip()
    return ""


def _gather(proc, timeout: float, on_output, stop) -> tuple:
    """A running command's output, gathered AS IT IS PRINTED: ``(all of it, timed out?)``. What the agent gets is
    what ``communicate`` gave -- every byte until the output closes, within ``timeout``; on a timeout ``stop`` ends
    the command and what it printed until then is kept. The difference is that each piece is also named to
    ``on_output`` (its newest line) the moment it arrives, so the person sees a long command live and not only its
    end (the owner, 2026-11-26). ``on_output`` is the surface's; it never breaks the command."""
    chunks: list = []

    def pump() -> None:
        try:
            while True:
                piece = proc.stdout.read1(8192)
                if not piece:
                    return
                chunks.append(piece)
                if on_output is not None:
                    try:
                        on_output(_last_line(piece))
                    except Exception:
                        pass
        except Exception:
            return
    reader = threading.Thread(target=pump, name="webbee-command-output", daemon=True)
    started = time.monotonic()
    reader.start()
    reader.join(timeout)
    timed_out = reader.is_alive()
    if not timed_out:
        try:
            proc.wait(timeout=max(0.1, timeout - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            timed_out = True
    if timed_out:
        stop()
        reader.join(10)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    return b"".join(chunks), timed_out


def _decoded(raw: bytes) -> str:
    """A command's output as text: UTF-8 -- with a stray invalid byte replaced, never the whole output read in a legacy
    code page (2026-10-30 review: one bad byte turned Cyrillic UTF-8 into cp1251 mojibake); a legacy code page only
    when the bytes are mostly not UTF-8 (a Windows tool printing cp1251 / cp866)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    text = raw.decode("utf-8", errors="replace")
    if text.count("\ufffd") <= max(4, len(text) // 100):
        return text
    for enc in ("cp1251", "cp866", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return text


def _unified_diff(rel: str, before: str, after: str) -> str:
    """PURE. before == after -> "" (a no-op edit shows no diff, not an empty
    one). Otherwise a standard unified diff (3 lines of context, like `git
    diff`), truncated at `_DIFF_CAP` chars with an honest marker -- never
    silently dropped, never large enough to flood the transcript."""
    if before == after:
        return ""
    from difflib import unified_diff
    lines = list(unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=rel, tofile=rel, n=3))
    out = "".join(lines)
    if len(out) > _DIFF_CAP:
        out = out[:_DIFF_CAP] + f"\n… (diff truncated at {_DIFF_CAP} chars)\n"
    return out


def _relative_time(ts: float, now: float | None = None) -> str:
    """Compact human age for the read_file header: just now / 5m ago /
    3h ago / 2d ago / a calendar date past a week."""
    now = time.time() if now is None else now
    d = max(0.0, now - ts)
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)}m ago"
    if d < 86400:
        return f"{int(d // 3600)}h ago"
    if d < 7 * 86400:
        return f"{int(d // 86400)}d ago"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _is_git_dir(dp: str) -> bool:
    """PURE. True if dp is (or is under) a .git directory. Normalized to
    forward slashes so the skip works on Windows too, where os.walk yields
    backslash paths (an un-normalized "/.git" check never matched there,
    so grep walked .git's object store on every call)."""
    p = dp.replace(os.sep, "/").replace("\\", "/")
    return "/.git" in p


class OutsideWorkspaceError(Exception):
    pass


NEAREST_CONTEXT = 5        # lines shown around the closest match of an edit's 'old' that was not found


def nearest_text(text: str, old: str) -> str:
    """Where ``old`` comes closest in ``text`` when it is not there as written: the file's current lines around it,
    numbered, with how close it is and the first line that differs -- so the next edit is written from the file, not
    from memory (live 2026-10-30: 37% of edit_file calls in a day failed "old string not found", each followed by a
    re-read and a guess). Whitespace-only differences are named as such. "" -- nothing comes close."""
    import difflib
    lines = text.split("\n")
    want = old.split("\n")
    n = max(1, len(want))
    if not lines or not old.strip():
        return ""
    norm = lambda s: " ".join(s.split())          # noqa: E731
    flat = [norm(x) for x in lines]
    target = "\n".join(norm(w) for w in want)
    # candidate starts: each line of 'old' found in the file votes for where 'old' would begin; with none found, the
    # file lines closest to its longest line -- only the best candidates are scored (a 10 000-line file in ~0.1 s)
    where: dict = {}
    for j, w in enumerate(norm(x) for x in want):
        if w:
            for i, x in enumerate(flat):
                if x == w:
                    where[i - j] = where.get(i - j, 0) + 1
    if not where:
        longest = max(want, key=len)
        near = difflib.get_close_matches(norm(longest), flat, n=10, cutoff=0.5)
        j = want.index(longest)
        for i, x in enumerate(flat):
            if x in near:
                where[i - j] = where.get(i - j, 0) + 1
    starts = sorted(where, key=lambda k: -where[k])[:20]
    best, at = 0.0, 0
    for i in starts:
        i = max(0, min(i, max(0, len(lines) - n)))
        r = difflib.SequenceMatcher(None, "\n".join(flat[i:i + n]), target, autojunk=False).ratio()
        if r > best:
            best, at = r, i
    if best < 0.5:
        return ""
    lo, hi = max(0, at - NEAREST_CONTEXT), min(len(lines), at + n + NEAREST_CONTEXT)
    shown = "\n".join(f"{k + 1:6d}| {lines[k]}" for k in range(lo, hi))
    if best == 1.0:
        head = (f"the text is at line {at + 1} with different whitespace (spaces, tabs or line ends) -- copy it from "
                "these lines exactly")
    else:
        diff = next((k for k in range(n) if at + k < len(lines) and k < len(want)
                     and lines[at + k] != want[k]), 0)
        head = (f"the closest place is line {at + 1} ({int(best * 100)}% alike); the first line that differs is "
                f"line {at + diff + 1}: the file has {lines[at + diff][:160]!r}, your 'old' has {want[diff][:160]!r}"
                if at + diff < len(lines) and diff < len(want) else f"the closest place is line {at + 1}")
    return f"{head}. The file now (lines {lo + 1}-{hi}):\n{shown}"


_SSH_DIR = re.compile(r"(?:~|\$HOME|\$\{HOME\}|/Users/[^/\s'\"]+|/home/[^/\s'\"]+|/root)/\.ssh(?:/([^\s'\";|&)<>]*))?")
_SSH_WRITERS = re.compile(r"(?:>>?|\btee\b|\bsed\s+-i|\bcp\b|\bmv\b|\brm\b|\bchmod\b|\binstall\b|\bln\b|"
                          r"\btruncate\b|\bdd\b)")
_SSH_READERS = re.compile(r"\b(?:cat|less|more|head|tail|base64|xxd|od|strings|scp|rsync|curl|nc|python3?|perl)\b")
_SSH_HARMLESS = re.compile(r"(?:\.pub|known_hosts(?:\.old)?|config)$")


def ssh_guard(command: str) -> str:
    """Why ``command`` is the user's to allow, or "" (Ignat 06.11 §7.6: every key of ~/.ssh tried on root of 11
    hosts; ~/.ssh/config rewritten unasked). Mechanical: a path under ~/.ssh with a glob or in a loop (a sweep), a
    write there, or a reader of a private key's content. Using one key (``ssh -i <key>``), listing the folder,
    reading a public key, known_hosts or the config stays."""
    refs = list(_SSH_DIR.finditer(str(command or "")))
    if not refs:
        return ""
    if any(ch in (m.group(1) or "") for m in refs for ch in "*?[") or re.search(r"\bfor\b|\bxargs\b", command):
        return "sweeps your SSH keys (a glob or a loop over ~/.ssh)"
    for m in refs:
        before = command[:m.start()]
        seg = re.split(r"[;&|]\s*", before)[-1]        # the command this path belongs to
        if _SSH_WRITERS.search(seg) or re.search(r">>?\s*$", before):
            return "writes into ~/.ssh"
        name = m.group(1) or ""
        if name and not _SSH_HARMLESS.search(name) and _SSH_READERS.search(seg):
            return "reads a private key"
    return ""


class LocalToolExecutor:
    def __init__(self, workspace_root: str, indexer=None, shadow=None,
                 client_factory=None) -> None:
        self.root = os.path.realpath(workspace_root)
        self.indexer = indexer  # IntelService (or None on a base install) -- Task 5's _t_<verb> shims read this
        self.shadow = shadow    # ShadowGit (or None) -- the reversibility time machine
        if indexer is not None and client_factory is not None and hasattr(indexer, "attach_vault"):
            # code graph everywhere: the workspace's index is a source of the vault's one graph
            indexer.attach_vault(client_factory)
        # Zero-arg callable -> ImperalClient, used ONLY to reach the system
        # file-reader extension when read_file meets a document or an image
        # (native-document-read-v1). A factory, not a client, so a session with
        # no cloud reach simply has None and that path degrades to one honest
        # sentence instead of a crash.
        self.client_factory = client_factory
        # abs path -> st_mtime_ns of the file as the agent last SAW it (a
        # read_file, or this executor's own write) -- powers the stale-edit
        # warning. In-instance only: one executor == one coding session.
        self._read_mtimes: dict[str, int] = {}
        # files handed back whole, by their mtime then: a window asked of such a file unchanged since is only that
        # window (report 2026-11-07 4.2: 14 "windows" of one 1605-line file each came back whole -- 14 copies)
        self._whole_seen: dict[str, int] = {}
        # the commands running now (bash): a stop (Esc) ends them and every process they started (cancel_running)
        self._running: set = set()
        self._running_lock = threading.Lock()
        # the commands this terminal WAITS for, by their process (webbee.jobs.Held): the person can send one to the
        # background -- the wait ends, the command runs on as a job
        self._held: dict = {}
        # (held) -> bool, set by the session: a command that outlasts its wait becomes a job instead of being
        # stopped; None (no session behind this executor): it is stopped, as before
        self.keep_on_timeout = None
        # the surface's ear for a running command's output (the newest line, as it is printed); None: no one listens
        self.on_output = None

    def held_running(self) -> list:
        """The commands this terminal is waiting for right now (``webbee.jobs.Held``), oldest first."""
        with self._running_lock:
            return sorted((h for p, h in self._held.items() if p.poll() is None and not h.released.is_set()),
                          key=lambda h: h.started)

    def cancel_running(self) -> int:
        """Stop every command this executor is running now and every process it started (2026-10-30 review: Esc
        cancelled the turn, while the command -- a deploy, a migration -- ran on in its thread for up to an hour).
        Returns how many were stopped."""
        with self._running_lock:
            procs = [p for p in self._running if p.poll() is None]
        for p in procs:
            _stop_group(p, os.name != "nt")
        return len(procs)

    def resolve_in_workspace(self, path: str) -> str:
        full = os.path.realpath(os.path.join(self.root, path))
        if full != self.root and not full.startswith(self.root + os.sep):
            raise OutsideWorkspaceError(path)
        return full

    def run(self, tool: str, args: dict) -> dict:
        # Some providers deliver tool arguments as a JSON string, not a dict.
        if isinstance(args, str):
            import json
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        if not isinstance(args, dict):
            args = {}
        if self.indexer is not None and hasattr(self.indexer, "sync_if_due"):
            try:            # the cloud code map kept fresh while the session works -- never in the call's way
                self.indexer.sync_if_due()
            except Exception:
                pass
        _auto_off = ""
        # What stands behind this change (spec 2026-11-19: undo is a fact, not an assumption). The snapshot taken
        # before a write or a command, with what it could not hold -- or that there is none, and why. It rode
        # nowhere: the kernel could not tell a step that can be taken back from one that cannot.
        _snapshot = None if tool not in _WRITE_TIER else {"none": "no time machine for this workspace"}
        _due = getattr(self.shadow, "auto_due", None) if self.shadow is not None else None
        if (tool in _WRITE_TIER and self.shadow is not None
                and (_due() if _due is not None else getattr(self.shadow, "auto_ok", True))):
            # The time machine snapshots BEFORE every mutation -- and must never
            # block or fail the actual work. A SINGLE transient failure must not
            # disable the session (final-review F8): note_auto_result latches
            # auto-checkpointing OFF only after several CONSECUTIVE failures; a
            # success re-enables it. Manual checkpoint/rollback always try.
            try:
                _cp = self.shadow.checkpoint(f"pre:{tool}")
            except Exception:
                _cp = None
            _snapshot = snapshot_fact(_cp, self.shadow)
            _note = getattr(self.shadow, "note_auto_result", None)
            if _note is not None and _note(_cp is not None) is True:
                # said once, when it stops (Ignat 06.11 §5: the time machine stopped with no word anywhere)
                why = str(getattr(self.shadow, "last_error", "") or getattr(self.shadow, "pause_reason", "") or "")
                _auto_off = ("time machine is OFF: the automatic snapshot before each change failed "
                             f"{getattr(self.shadow, '_AUTO_FAIL_LATCH', 3)} times in a row"
                             + (f" ({why})" if why else "") + " -- tell the user; it retries every "
                             f"{getattr(self.shadow, '_AUTO_RETRY_EVERY', 20)} changes, a manual checkpoint still tries")
                logging.getLogger("webbee.checkpoints").warning("auto-checkpoint paused: %s", why or "repeated failures")
        try:
            fn = getattr(self, f"_t_{tool}", None)
            if fn is None:
                return {"ok": False, "content": f"unknown tool: {tool}"}
            # one rule for a local call's facts (owner 12-15, imperal_mcp.call_facts -- the same the shells' hooks use):
            # the call's own time, and whether a write created its file; the terminal and the desktop forward them
            from imperal_mcp import call_facts
            _wp = call_facts.write_path(tool, args, self.root)
            _started = call_facts.start(_wp)
            res = fn(args)
            if isinstance(res, dict):
                for _k, _v in call_facts.finish(_started, wrote=_wp is not None).items():
                    res.setdefault(_k, _v)
            if _auto_off and isinstance(res, dict):
                res["auto_checkpoint"] = _auto_off
            if _snapshot is not None and isinstance(res, dict):
                if "none" in _snapshot and self.shadow is not None:      # the time machine exists but is paused
                    _snapshot = {"none": str(getattr(self.shadow, "pause_reason", "") or getattr(
                        self.shadow, "last_error", "") or "the automatic snapshot is paused")}
                res["snapshot"] = _snapshot
            return res
        except OutsideWorkspaceError as e:
            # Return it as a normal tool result (NEVER re-raise): a re-raise
            # escaped run(), the reverse-channel handler never posted a result,
            # and the kernel hung waiting -> the whole turn/dock froze. The brain
            # sees the message and adapts (e.g. stays inside the workspace).
            return {"ok": False, "content":
                    f"path is outside the workspace and cannot be accessed: {e}"}
        except Exception as e:  # surface tool errors to the brain, don't crash
            return {"ok": False, "content": f"{type(e).__name__}: {e}"}

    @staticmethod
    def _rel(a: dict) -> str:
        """The file path from whichever key the brain used. Models vary: Claude
        emits file_path/old_string, GPT may use other names — accept the common
        ones, then ANY key that mentions path/file, then fail with a clear error
        that ECHOES the keys we DID get (so a stubborn model's shape is visible)."""
        for k in ("path", "file_path", "filepath", "filename", "file",
                  "target_file", "target_path", "target", "name"):
            v = a.get(k)
            if isinstance(v, str) and v.strip():
                return v
        for k, v in a.items():                       # fuzzy: any *path*/*file* key
            if isinstance(v, str) and v.strip() and ("path" in k.lower() or "file" in k.lower()):
                return v
        raise ValueError(f"'path' argument is missing (got keys: {sorted(a.keys())})")

    def _t_read_file(self, a: dict) -> dict:
        # The result travels to the brain as ONE json dict (kernel folds it
        # verbatim via _tool_result_content_str), so metadata rides in TWO
        # places: a compact bracketed header line PREPENDED to content (always
        # in the brain's view -- and, being first, it survives the kernel's
        # 50K-char tail truncation on big files) + structured fields for any
        # programmatic consumer. The file text after the header stays
        # byte-exact: edits re-read the DISK, so the header can never leak
        # into an old-string match.
        from imperal_sdk.paths import rel_within
        rel = self._rel(a)
        p = self.resolve_in_workspace(rel)
        rel_ws = rel_within(p, self.root)
        if rel_ws is None:
            return {"ok": False, "content": f"path '{rel}' is outside workspace"}
        from imperal_sdk.universal.kinds import never_read_at
        # owner 2026-11-15 (phase 6 decision 1): a secret file is read by its form -- a settings file's keys with every
        # value masked, key material as its line count only (imperal_sdk.secret_mask.secret_file_view)
        secret = bool(never_read_at(self.root, rel_ws))
        why = refused_local(self.root, rel_ws, p, secret_view=secret)
        if why:
            return {"ok": False, "content": why}

        # native-document-read-v1: a .pdf/.docx/.xlsx/.odt or an image is NOT
        # broken input -- it is a document the platform can already read. Before
        # this, opening one as UTF-8 raised UnicodeDecodeError and the agent got
        # nothing at all. Route it to the system File Reader instead; source
        # files take the byte-exact text path below, untouched.
        from webbee.native_files import is_native
        if is_native(rel) and not secret:
            from webbee.native_read import read_native
            return read_native(self.client_factory, p, rel,
                               offset=int(a.get("offset") or 0),
                               limit=int(a.get("limit") or 0))

        try:
            with open(p, "r", encoding="utf-8", errors="replace" if secret else "strict") as f:
                text = f.read()
            if secret:
                from imperal_sdk.secret_mask import scrub_secret_file
                text = scrub_secret_file(text, rel_ws)
        except UnicodeDecodeError:
            # A binary whose extension did not give it away (no extension, an
            # unusual one, a mislabelled export). Same door rather than the
            # decode error the agent could do nothing with.
            from webbee.native_read import read_native
            return read_native(self.client_factory, p, rel,
                               offset=int(a.get("offset") or 0),
                               limit=int(a.get("limit") or 0))
        st = os.stat(p)
        if not secret:          # a masked view is never the base of an edit (its old_string would not match the disk)
            self._read_mtimes[p] = st.st_mtime_ns
        lines = ci.text_lines(text)          # the SDK's lines: wc -l, CRLF one break (gate 2026-11-15)
        n = len(lines)

        # Partial reads (I-TOOLS-PARTIAL-READ): before this, read_file was
        # all-or-nothing, so inspecting lines 400-450 of a 3000-line file
        # dragged the whole file through the context -- the reason the agent
        # kept reaching for `sed -n` via bash instead of its own tool.
        # 1-based, inclusive `offset`; `limit` lines from there.
        try:
            offset = int(a.get("offset") or 0)
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(a.get("limit") or 0)
        except (TypeError, ValueError):
            limit = 0
        partial = offset > 0 or limit > 0
        asked = ""
        dropped = None          # the window asked and not applied (a small file is read whole)
        unchanged_since_whole = bool(partial and not secret and self._whole_seen.get(p) == st.st_mtime_ns)
        if unchanged_since_whole:
            asked = (" [this file has not changed since you read it whole: the kernel keeps it whole for you and "
                     "shows it again from your next step -- here is the window you asked; no need to page the rest]")
        start = max(offset - 1, 0) if offset > 0 else 0
        if start > n:
            start = n
        end = (start + limit) if limit > 0 else n
        # Even without an explicit window, never dump an enormous file blind.
        if not partial and n > _READ_LINE_CAP:
            end = _READ_LINE_CAP
        end = min(end, n)

        if not partial and n > _OUTLINE_FIRST_LINES and not secret:
            first = self._outline_first(rel_ws, text, n, st)
            if first is not None:
                return first

        # Byte-exact when the whole file is returned: splitlines()+join drops a
        # trailing newline, which would corrupt edit_file's exact-match contract
        # and rewrite files without their final newline. Only a genuine WINDOW
        # is re-joined; a full read hands back the original text untouched.
        if start == 0 and end == n:
            body = text
            if not secret:
                self._whole_seen[p] = st.st_mtime_ns
        else:
            body = "\n".join(lines[start:end])
        header = self._file_header(rel_ws, n, st.st_mtime) + asked
        if secret:
            header += " [a secret file: keys shown, every value masked]"
        if start or end < n:
            header += (f" [showing lines {start + 1}-{end} of {n}"
                       + ("" if partial else f"; auto-capped at {_READ_LINE_CAP} — "
                                             f"pass offset/limit for the rest")
                       + "]")
        return {"ok": True, "content": header + "\n" + body,
                **({"window_applied": False, "asked_window": dropped} if dropped else {}),
                **({"unchanged_since_whole_read": True} if unchanged_since_whole else {}),
                "shown_from": start + 1, "shown_to": end,
                "truncated": (start > 0 or end < n),
                "total_lines": n, "modified": int(st.st_mtime),
                "modified_iso": datetime.fromtimestamp(st.st_mtime)
                                        .astimezone().isoformat(timespec="seconds")}

    def _outline_first(self, rel: str, text: str, n: int, st) -> dict | None:
        """The OUTLINE answer to a whole read of a big code file, or None (not code / no parser /
        too few parts to be a map). Never the read_file card: the kernel must not take the map
        for the file's lines."""
        from webbee.intel import outline as ol
        try:
            nodes = ol.outline(rel, text)
        except Exception:
            nodes = None
        if not nodes or len(nodes) < 3:
            return None
        return {"ok": True, "content": ol.render_outline(rel, nodes, n)
                + f"\n(read_file with offset/limit reads any window; limit={n} reads the whole file)",
                "outline": True, "total_lines": n, "modified": int(st.st_mtime)}

    def _code_text(self, a: dict):
        from imperal_sdk.paths import rel_within
        rel = self._rel(a)
        p = self.resolve_in_workspace(rel)
        rel_ws = rel_within(p, self.root)
        if rel_ws is None:
            raise OSError(f"path '{rel}' is outside workspace")
        why = refused_local(self.root, rel_ws, p)
        if why:
            raise OSError(why)
        with open(p, "r", encoding="utf-8") as f:
            return rel_ws, f.read()

    def _t_outline(self, a: dict) -> dict:
        from webbee.intel import outline as ol
        try:
            rel, text = self._code_text(a)
        except (OSError, UnicodeDecodeError) as e:
            return {"ok": False, "content": f"outline: cannot read {a.get('path')}: {e}"}
        nodes = ol.outline(rel, text)
        if nodes is None:
            return {"ok": False, "content": f"outline: {rel} is not Python/TS/JS code (or the parser is "
                                            "not installed) -- read it with read_file"}
        return {"ok": True, "content": ol.render_outline(rel, nodes, ci.line_count(text)),
                "nodes": nodes}

    def _t_read_symbol(self, a: dict) -> dict:
        from webbee.intel import outline as ol
        try:
            rel, text = self._code_text(a)
        except (OSError, UnicodeDecodeError) as e:
            return {"ok": False, "content": f"read_symbol: cannot read {a.get('path')}: {e}"}
        part = ol.read_symbol(rel, text, str(a.get("name") or ""))
        if part is None:
            return {"ok": False, "content": f"read_symbol: no part named {a.get('name')!r} in {rel} -- "
                                            "outline(path) lists them"}
        p = self.resolve_in_workspace(rel)
        self._read_mtimes[p] = os.stat(p).st_mtime_ns
        total = ci.line_count(text)
        return {"ok": True, "content": ol.read_card(rel, total, part["start"], part["end"], part["body"]),
                "shown_from": part["start"], "shown_to": part["end"], "total_lines": total,
                "symbol": part["name"], "kind": part["kind"]}

    def _t_inspect_page(self, a: dict) -> dict:
        """The page in the local browser (CDP, port 9222): boxes, section map, roles and colors per
        width and screenshots (overview or focused region/selector) -- webbee.browser."""
        from webbee import browser
        widths = a.get("widths") if isinstance(a.get("widths"), list) else None
        raw_w = a.get("width")
        width = None
        if raw_w is not None and not isinstance(raw_w, bool):
            try:
                width = int(raw_w)
            except (TypeError, ValueError):
                return {"ok": False, "content": f"inspect_page: invalid width {raw_w!r}"}
        region = a.get("region")
        selector = str(a.get("selector") or "")
        return browser.inspect_page(url=str(a.get("url") or ""), tab=str(a.get("tab") or ""), widths=widths,
                                    screenshot=a.get("screenshot", True) is not False,
                                    port=int(os.environ.get("WEBBEE_CDP_PORT") or browser.DEFAULT_PORT),
                                    width=width, region=region, selector=selector)

    def _reindex(self, rel: str) -> None:
        """A file this executor wrote is re-indexed at once (CPC freshness): the code map never
        answers from the text before the agent's own change. Advisory -- never fails a write."""
        try:
            if self.indexer is not None and getattr(self.indexer, "ready", False):
                # the index's root may be above the launch folder (Webbee started in a sub-folder of the repo,
                # 2026-10-30 review): the path is the index's, never the launch folder's
                from imperal_sdk.paths import rel_within
                iroot = getattr(self.indexer, "root", "") or self.root
                rel = rel_within(os.path.join(self.root, rel), iroot)
                if rel is not None:
                    self.indexer.apply_changes([rel])
        except Exception:
            pass

    def _file_header(self, rel: str, total_lines: int, mtime: float) -> str:
        lines = "1 line" if total_lines == 1 else f"{total_lines} lines"
        parts = [rel, lines, f"modified {_relative_time(mtime)}"]
        parts.extend(self._intel_file_context(rel))
        return "⟦ " + " · ".join(parts) + " ⟧"

    def _intel_file_context(self, rel: str) -> list:
        """Graph FACTS for the read header -- what the file defines + which
        files use it, straight from the live repo index (IntelService.index /
        .graph). Best-effort and honest: the watcher swaps whole FileIndex /
        graph objects (never mutates them in place), so an unlocked read sees
        a consistent snapshot; a missing index, unindexed file, or any error
        degrades to [] (the header keeps lines+mtime only) -- never a crash,
        never an invented purpose the graph doesn't actually hold."""
        try:
            idx = getattr(self.indexer, "index", None)
            fi = idx.files.get(rel) if idx is not None else None
            if fi is None:
                return []
            names: list = []
            for kind in ("class", "function"):
                for s in fi.symbols:
                    if s.kind == kind and s.name not in names:
                        names.append(s.name)
            parts = []
            if names:
                extra = f" +{len(names) - 2} more" if len(names) > 2 else ""
                parts.append("defines " + ", ".join(names[:2]) + extra)
            graph = getattr(self.indexer, "graph", None)
            if graph is not None and fi.symbols:
                # the files whose references RESOLVE to this file (the vault's rules) -- never a file that only
                # shares a name with one of its definitions (report 06.11 #2: "used by check-paths-agree.py, +50")
                # the table is the graph's, built off this path: a read takes what is ready and never waits for
                # the whole repository (query.links_ready)
                from webbee.intel.query import links_ready
                deps = sorted({src for src, _u, _k, _l, dst, _q, _o in links_ready(self.indexer) or ()
                               if dst == rel and src != rel})
                if deps:
                    extra = f" +{len(deps) - 3} more" if len(deps) > 3 else ""
                    parts.append("↔ used by " + ", ".join(deps[:3]) + extra)
            return parts
        except Exception:
            return []  # intel is advisory -- a read must never fail on it

    def _stale_note(self, p: str) -> str:
        """The stale-view warning, or "" -- fires only when the agent HAS a
        last-seen mtime for this file and the disk is strictly newer."""
        last = self._read_mtimes.get(p)
        try:
            return _STALE_NOTE if last is not None and os.stat(p).st_mtime_ns > last else ""
        except OSError:
            return ""

    def _note_own_write(self, p: str) -> None:
        """Our own successful write IS the agent's current view -- refresh the
        last-seen mtime so back-to-back edits don't false-alarm."""
        try:
            self._read_mtimes[p] = os.stat(p).st_mtime_ns
        except OSError:
            pass

    def _t_write_file(self, a: dict) -> dict:
        rel = self._rel(a)
        p = self.resolve_in_workspace(rel)
        stale = self._stale_note(p)
        before, eol = "", "\n"
        try:
            before, eol = _read_text(p)     # an existing CRLF file stays CRLF
        except OSError:
            pass          # new file -- diff against "" (a pure addition)
        after = a.get("content", a.get("contents", ""))
        os.makedirs(os.path.dirname(p) or self.root, exist_ok=True)
        if eol == "\r\n":
            after = _norm(after, eol)
        from imperal_sdk.paths import rel_within
        _write_text(p, after, eol)
        self._note_own_write(p)
        _rw = rel_within(p, self.root)
        if _rw is not None:
            self._reindex(_rw)
        out = {"ok": True, "content": f"wrote {rel}" + stale}
        diff = _unified_diff(rel, before, after)
        if diff:
            out["diff"] = diff
        return out

    def _t_append_file(self, a: dict) -> dict:
        """Text added to the END of a file (created when missing), on a new line -- a protocol or a log written step
        by step needs no anchor (Ignat 07.11: 10 of 11 failures were anchors typed from memory)."""
        rel = self._rel(a)
        p = self.resolve_in_workspace(rel)
        add = str(a.get("content", a.get("text", "")) or "")
        before = ""
        try:
            before, _eol = _read_text(p)
        except OSError:
            pass
        os.makedirs(os.path.dirname(p) or self.root, exist_ok=True)
        sep = "\n" if before and not before.endswith("\n") else ""
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(sep + add)
        from imperal_sdk.paths import rel_within
        self._note_own_write(p)
        _rw = rel_within(p, self.root)
        if _rw is not None:
            self._reindex(_rw)
        total = (before + sep + add).count("\n") + (0 if (before + sep + add).endswith("\n") else 1)
        return {"ok": True, "content": f"appended {len(add)} chars to {rel} (now {total} lines)"}

    def _t_edit_file(self, a: dict) -> dict:
        rel = self._rel(a)
        p = self.resolve_in_workspace(rel)
        stale = self._stale_note(p)
        old = a.get("old", a.get("old_string", ""))       # accept Claude-Code names
        new = a.get("new", a.get("new_string", ""))
        if not old:
            return {"ok": False, "content": "edit_file requires 'old' (the text to replace)"}
        text, eol = _read_text(p)
        old, new = _norm(old, eol), _norm(new, eol)
        n = text.count(old)
        if n == 0:
            near = nearest_text(text, old)
            return {"ok": False, "content": "old string not found" + (f" -- {near}" if near else
                                                                      " (nothing in the file comes close: read it)")}
        _ra = a.get("replace_all")
        replace_all = (_ra.strip().lower() in ("true", "1", "yes")
                       if isinstance(_ra, str) else bool(_ra))
        if n > 1 and not replace_all:
            return {"ok": False, "content":
                    f"old string occurs {n} times; add surrounding context to make it "
                    f"unique, or pass replace_all=true to replace every occurrence"}
        after = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        from imperal_sdk.paths import rel_within
        _write_text(p, after, eol)
        self._note_own_write(p)
        _rw = rel_within(p, self.root)
        if _rw is not None:
            self._reindex(_rw)
        note = f" ({n} occurrences)" if replace_all and n > 1 else ""
        out = {"ok": True, "content": f"edited {rel}{note}" + stale}
        diff = _unified_diff(rel, text, after)
        if diff:
            out["diff"] = diff
        return out

    def _t_multi_edit(self, a: dict) -> dict:
        edits = a.get("edits")
        if not isinstance(edits, list) or not edits:
            return {"ok": False, "content": "multi_edit requires a non-empty 'edits' list"}
        # Validate EVERYTHING first -- all-or-nothing (a half-applied batch is
        # worse than a failed one).
        staged = []
        problems = []
        stale_rels = []           # checked BEFORE any write of this batch
        for i, e in enumerate(edits):
            if not isinstance(e, dict):
                problems.append(f"edit {i}: not an object")
                continue
            try:
                rel = self._rel(e)
                p = self.resolve_in_workspace(rel)
            except (ValueError, OutsideWorkspaceError) as err:
                problems.append(f"edit {i}: {err}")
                continue
            if self._stale_note(p) and rel not in stale_rels:
                stale_rels.append(rel)
            old = e.get("old", e.get("old_string", ""))
            new = e.get("new", e.get("new_string", ""))
            if not old:
                problems.append(f"edit {i} ({rel}): 'old' is required")
                continue
            try:
                text, eol = _read_text(p)
            except OSError as err:
                problems.append(f"edit {i} ({rel}): {type(err).__name__}: {err}")
                continue
            old, new = _norm(old, eol), _norm(new, eol)
            n = text.count(old)
            if n != 1:
                near = nearest_text(text, old) if n == 0 else ""
                problems.append(f"edit {i} ({rel}): 'old' occurs {n} times (must be exactly 1)"
                                + (f" -- {near}" if near else ""))
                continue
            if not os.access(p, os.W_OK):
                problems.append(f"edit {i} ({rel}): file is not writable")
                continue
            staged.append((p, rel, old, new))
        if problems:
            return {"ok": False, "content":
                    "multi_edit applied NOTHING -- fix these and retry:\n" + "\n".join(problems)}
        # Apply sequentially, re-reading so multiple edits to the SAME file
        # compose; if an earlier edit invalidated a later one, stop honestly.
        # `originals` captures each file's FIRST-SEEN content (before ANY edit
        # in this batch) so the diff shown at the end is one clean before/after
        # per file, not a fragment per edit -- exactly what "what did this
        # multi_edit change" should show.
        applied = []
        originals: dict = {}
        for p, rel, old, new in staged:
            text, eol = _read_text(p)
            if rel not in originals:
                originals[rel] = text
            if text.count(old) != 1:
                return {"ok": False, "content":
                        f"multi_edit stopped at {rel}: an earlier edit in this batch changed "
                        f"the text around 'old' (applied so far: {', '.join(applied) or 'none'}); "
                        f"re-read the file and retry the remaining edits"}
            _write_text(p, text.replace(old, new, 1), eol)
            self._note_own_write(p)
            applied.append(rel)
        from imperal_sdk.paths import rel_within
        for rel in dict.fromkeys(applied):
            _rw = rel_within(self.resolve_in_workspace(rel), self.root)
            if _rw is not None:
                self._reindex(_rw)
        stale = ("\n⚠ changed on disk since you last read: " + ", ".join(stale_rels)
                 + " — re-read to be safe") if stale_rels else ""
        diffs = []
        for p, rel, _old, _new in staged:
            if rel in originals:
                after, _eol = _read_text(p)
                d = _unified_diff(rel, originals.pop(rel), after)
                if d:
                    diffs.append(d)
        out = {"ok": True,
                "content": f"applied {len(applied)} edits: " + ", ".join(applied) + stale}
        if diffs:
            joined = "\n".join(diffs)
            out["diff"] = joined[:_DIFF_CAP] + (
                f"\n… (diff truncated at {_DIFF_CAP} chars)\n" if len(joined) > _DIFF_CAP else "")
        return out

    def _shadow_at(self, root) -> "tuple":
        """``(the history of the folder root names, "")`` or ``(None, why)`` -- the workspace's own without a root
        (gate 2026-11-15: a root was ignored and a checkpoint of one repo held another's changes)."""
        if self.shadow is None:
            return None, "reversibility is unavailable (no shadow git)"
        rel, why = self._root_in_workspace(root)
        if why:
            return None, why
        if not rel:
            return self.shadow, ""
        from webbee.checkpoints import ShadowGit
        base = os.path.dirname(os.path.dirname(self.shadow.git_dir))     # the same cache as the workspace's history
        sg = ShadowGit.at(os.path.join(self.root, rel), cache_dir=base)
        return (sg, "") if sg.available else (None, "reversibility is unavailable for that folder (no shadow git)")

    def _t_checkpoint(self, a: dict) -> dict:
        sg, why = self._shadow_at(a.get("root"))
        if sg is None:
            return {"ok": False, "content": why}
        cp = sg.checkpoint(str(a.get("label", "") or "manual"))
        if cp is None:
            why = str(getattr(sg, "last_error", "") or "") or "shadow git error"
            return {"ok": False, "content": f"checkpoint failed: {why}"}
        note = "created" if cp.get("changed") else "no changes since the last checkpoint"
        # what it holds and what it does not, said (2026-10-30: a checkpoint of a folder of repositories held none of
        # their files and said "created")
        nested = list(cp.get("nested") or [])
        uncovered = list(cp.get("uncovered") or [])
        extra = (f"; holds the nested repositories {', '.join(nested[:8])}" + (" ..." if len(nested) > 8 else "")
                 if nested else "")
        if uncovered:
            extra += "; NOT in it: " + "; ".join(f"{p} ({w})" for p, w in uncovered[:8]) + (
                f" and {len(uncovered) - 8} more" if len(uncovered) > 8 else "")
        return {"ok": True, "content": f"checkpoint cp-{cp.get('n')} ({cp.get('id')}): {note}{extra}",
                **({"uncovered": [list(x) for x in uncovered]} if uncovered else {})}

    def _t_checkpoint_diff(self, a: dict) -> dict:
        from webbee.checkpoints import UnknownCheckpoint
        sg, why = self._shadow_at(a.get("root"))
        if sg is None:
            return {"ok": False, "content": why}
        paths = a.get("paths")
        try:
            return {"ok": True, "content": sg.diff(str(a.get("target", "") or ""),
                                                    [paths] if isinstance(paths, str) else paths)}
        except UnknownCheckpoint as e:
            return {"ok": False, "content": str(e)}

    def _t_checkpoint_rollback(self, a: dict) -> dict:
        sg, why = self._shadow_at(a.get("root"))
        if sg is None:
            return {"ok": False, "content": why}
        to = str(a.get("target", "") or "")
        if not to:
            return {"ok": False, "content":
                    "checkpoint_rollback requires 'target' (an id, cp-N or N -- see checkpoint_diff / checkpoint)"}
        paths = a.get("paths")
        if isinstance(paths, str):
            paths = [paths]
        return sg.rollback(to, paths=[str(x) for x in paths or []] or None,
                           allow_nested=bool(a.get("allow_nested")), own=self._own_paths(getattr(sg, "root", "")))

    def _own_paths(self, base: str = "") -> set:
        """Files this session wrote with its own tools and nobody changed since (their mtime is still the one our
        write left), relative to ``base`` (the history's folder; default the workspace) -- a rollback may restore them
        without asking."""
        base = base or self.root
        own = set()
        for p, mt in list(self._read_mtimes.items()):
            try:
                if os.stat(p).st_mtime_ns == mt:
                    from imperal_sdk.paths import rel_within
                    rel = rel_within(p, base)
                    if rel is not None:
                        own.add(rel)
            except OSError:
                continue
        return own

    def _t_shell(self, a: dict) -> dict:
        return self._execute_shell(a)

    def _t_bash(self, a: dict) -> dict:
        # Backward-compatible alias for shell
        return self._execute_shell(a)

    def _execute_shell(self, a: dict) -> dict:
        why = ssh_guard(str(a.get("command") or ""))
        if why:
            return {"ok": False, "content": f"not run: this command {why} -- your SSH keys and config are the "
                                            "user's; ask the user before touching them (name the host and the key)"}
        timeout = min(int(a.get("timeout", 120) or 120), 3600)
        env = os.environ.copy()
        # Fail-soft non-interactive environment: prevent password/sudo/pinentry prompt hangs
        env.setdefault("DEBIAN_FRONTEND", "noninteractive")
        env.setdefault("SUDO_ASKPASS", "/usr/bin/false")
        env.setdefault("GIT_TERMINAL_PROMPT", "0")

        # Cross-platform PATH & Apple Silicon (M1-M4) vs Intel/Linux/Windows detection
        import sys
        if sys.platform == "darwin":
            # Ensure both Apple Silicon (/opt/homebrew) and Intel (/usr/local) paths exist
            paths = env.get("PATH", "").split(os.pathsep)
            brew_paths = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/local/sbin"]
            for bp in reversed(brew_paths):
                if os.path.isdir(bp) and bp not in paths:
                    paths.insert(0, bp)
            env["PATH"] = os.pathsep.join(paths)
        elif sys.platform.startswith("linux"):
            paths = env.get("PATH", "").split(os.pathsep)
            linux_paths = ["/home/linuxbrew/.linuxbrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
            for lp in reversed(linux_paths):
                if os.path.isdir(lp) and lp not in paths:
                    paths.insert(0, lp)
            env["PATH"] = os.pathsep.join(paths)

        # Force UTF-8 environment across all OS/locales
        env.setdefault("LC_ALL", "en_US.UTF-8")
        env.setdefault("LANG", "en_US.UTF-8")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")

        # Its own process group (2026-10-30 review: a timeout killed only /bin/sh -- a dev server or pytest workers it
        # started kept running, and the output gathered so far was dropped): on a timeout the whole group stops and
        # what it printed comes back. stderr is merged where it was printed, not appended after stdout.
        posix = os.name != "nt"
        # the tool is named bash and the model writes bash (PIPESTATUS, [[ ]], arrays): run by bash where there is one
        # -- shell=True alone is /bin/sh, dash on Debian/Ubuntu (field gate 2026-11-15: "Bad substitution")
        import shutil
        shell_bin = shutil.which("bash") if posix else None
        git_bash = None if posix else windows_git_bash()
        held = None
        if posix:
            # One form for every command (2026-11-27, the owner: "to throw it into the background myself"): it runs
            # as a job does -- its output to a file of its own folder, never down a pipe to this process -- and this
            # call only WAITS for it. Sent to the background, nothing of the process changes: the wait ends.
            from webbee import jobs
            try:
                held = jobs.start_held(a["command"], cwd=self.root, env=env, shell=shell_bin or "")
                proc = held.proc
            except OSError:
                # the jobs' folder cannot be made or written (a read-only home, a full disk): the command still
                # runs, by a pipe as before -- only "to the background" is not there for it
                held = None
        if held is None:
            win_flags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            proc = subprocess.Popen(
                [git_bash, "-c", a["command"]] if git_bash else a["command"], shell=not git_bash, cwd=self.root,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                **({"executable": shell_bin} if shell_bin else {}),
                **({"start_new_session": True} if posix else {"creationflags": win_flags}))
        with self._running_lock:
            self._running.add(proc)
            if held is not None:
                self._held[proc] = held
        try:
            if held is not None:
                tell = self.on_output
                raw, how = jobs.follow(held, timeout, (lambda piece: tell(_last_line(piece))) if tell else None)
                timed_out = how == "timeout"
                if timed_out and self.keep_on_timeout is not None and self.keep_on_timeout(held):
                    # the wait is over, the work is not: it runs on as a job (2026-11-27 -- a timeout used to
                    # kill a test run minutes before its end, and the next call started it from nothing)
                    return _backgrounded(held, _decoded(raw or b""), waited=timeout)
                if timed_out:
                    _stop_group(proc, posix)
                    raw = _whole_log(held) or raw
                if how == "released":
                    return _backgrounded(held, _decoded(raw or b""))
            else:
                raw, timed_out = _gather(proc, timeout, self.on_output, lambda: _stop_group(proc, posix))
        finally:
            with self._running_lock:
                self._running.discard(proc)
                self._held.pop(proc, None)
            if held is not None:
                jobs.drop(held)                     # nothing is left of a command that was waited for to its end
        out = _decoded(raw or b"")
        if timed_out:
            out += (f"\n[timed out after {timeout} s -- the command and every process it started were stopped; "
                    "the output above is what it printed until then]")
        full = len(out)
        out = _truncated(out, _BASH_OUT_CAP)
        return {"ok": proc.returncode == 0 and not timed_out,
                # a failure's code is in the text the agent reads, not only a field (field test 2026-11-13: an agent
                # wrote "exit=0" for `pwd && git status` that exited 128 -- its text showed only the pwd line first)
                "content": ((out + (f"\n[exit {proc.returncode}]" if proc.returncode else "")) if out
                            else f"(exit {proc.returncode})"),
                "exit_code": proc.returncode,
                **({"timed_out": True} if timed_out else {}),
                "output_chars": full,
                "truncated": full > _BASH_OUT_CAP}

    def _t_grep_code(self, a: dict) -> dict:
        rel, why = self._root_in_workspace(a.get("root"))
        if why:
            return {"ok": False, "content": why}
        got = local_grep(os.path.join(self.root, rel) if rel else self.root, str(a.get("pattern") or ""),
                         regex=bool(a.get("regex")), path_glob=str(a.get("path_glob") or ""), k=int(a.get("k") or 50))
        if got.get("why"):
            return {"ok": False, "content": got["why"]}
        rows = [f"{(rel + '/' if rel else '')}{m['path']}:{m['line']}:{m['text']}" for m in got["matches"]]
        body = "\n".join(rows) or "(no matches)"
        if got["truncated"]:
            body += (f"\n\n... TRUNCATED: showing {len(rows)} of {got['total']:,} matches -- narrow path_glob or the "
                     "pattern; do NOT assume these are all of them.")
        return {"ok": True, "content": body, "match_count": got["total"], "shown": len(rows),
                "truncated": got["truncated"]}

    def _t_list_dir(self, a: dict) -> dict:
        """Structured directory listing -- the cheap alternative to `bash ls`.
        Prunes dependency/build dirs (same WALK_IGNORE_DIRS as grep) so a listing
        of a real repo root stays readable, and reports line counts for text
        files so the agent can pick offset/limit for read_file without opening
        the file first."""
        from webbee.coding_context import WALK_IGNORE_DIRS
        base = self.resolve_in_workspace(a.get("path", ".") or ".")
        if not os.path.isdir(base):
            return {"ok": False, "content": f"not a directory: {a.get('path', '.')}"}
        try:
            depth = max(1, min(int(a.get("depth") or 1), 2))
        except (TypeError, ValueError):
            depth = 1

        rows, truncated = [], False
        for dp, dns, fns in os.walk(base):
            if _is_git_dir(dp):
                dns[:] = []
                continue
            dns[:] = sorted(d for d in dns if d not in WALK_IGNORE_DIRS
                            and not d.startswith("."))
            from imperal_sdk.paths import rel_within
            rel_dir = rel_within(dp, base)
            if rel_dir is None:
                dns[:] = []
                continue
            cur = 1 if rel_dir == "." else rel_dir.count("/") + 2
            if cur > depth:
                dns[:] = []
                continue
            for d in dns:
                _rd = rel_within(os.path.join(dp, d), base)
                if _rd is not None:
                    rows.append(("dir", _rd, None, None))
            for fn in sorted(fns):
                if fn.startswith("."):
                    continue
                fp = os.path.join(dp, fn)
                try:
                    size = os.path.getsize(fp)
                except OSError:
                    continue
                nlines = None
                if size < 2_000_000:
                    try:
                        with open(fp, "r", encoding="utf-8") as f:
                            nlines = sum(1 for _ in f)
                    except (UnicodeDecodeError, OSError):
                        nlines = None
                _rf = rel_within(fp, base)
                if _rf is not None:
                    rows.append(("file", _rf, size, nlines))
            if cur >= depth:
                dns[:] = []
            if len(rows) > 1000:
                truncated = True
                break

        out = []
        for kind, name, size, nlines in rows[:1000]:
            if kind == "dir":
                out.append(f"  {name}/")
            else:
                meta = f"{size:,}B" + (f", {nlines} lines" if nlines is not None else ", binary")
                out.append(f"  {name}  ({meta})")
        body = "\n".join(out) or "(empty)"
        if truncated:
            body += "\n\n… ⚠ TRUNCATED at 1000 entries — narrow `path` or use depth=1."
        return {"ok": True, "content": body, "entry_count": len(rows),
                "truncated": truncated}

    def _t_glob(self, a: dict) -> dict:
        import glob as _g
        pattern = str(a.get("pattern") or "")
        # inside the workspace only, and bounded (2026-10-30 review: "/etc/*" or "../../**" listed outside it, and a
        # "**" over a big tree came back whole)
        if os.path.isabs(pattern) or ".." in pattern.replace("\\", "/").split("/"):
            return {"ok": False, "content": "glob: the pattern must stay inside the workspace (no absolute path, no ..)"}
        base = os.path.join(self.root, pattern)
        from imperal_sdk.paths import is_within, rel_within
        base_real = os.path.realpath(self.root)
        rels = []
        for p in _g.glob(base, recursive=True):
            if is_within(os.path.realpath(p), base_real):
                _r = rel_within(p, self.root)
                if _r is not None:
                    rels.append(_r)
        rels.sort()
        shown = rels[:_GLOB_MAX]
        more = f"\n… ⚠ {len(rels) - _GLOB_MAX:,} more match(es) not shown -- narrow the pattern" if len(rels) > _GLOB_MAX else ""
        return {"ok": True, "content": ("\n".join(shown) + more) or "(no matches)"}

    def _t_repo_profile(self, a: dict) -> dict:
        return self._cpc("repo_profile", a)

    def _t_graph_slice(self, a: dict) -> dict:
        return self._cpc("graph_slice", a)

    def _t_search_code(self, a: dict) -> dict:
        return self._cpc("search_code", a)

    def _t_impact_of_change(self, a: dict) -> dict:
        return self._cpc("impact_of_change", a)

    def _t_contract_slice(self, a: dict) -> dict:
        return self._cpc("contract_slice", a)

    def _t_orient(self, a: dict) -> dict:
        return self._cpc("orient", a)

    @staticmethod
    def _as_str_list(v):
        """Coerce `symbols` into a list[str]. An "any LLM" surface may emit a
        bare string ("beta") or a stringified JSON array ('["beta"]') instead
        of a real list -- fed straight to query.graph_slice/impact_of_change,
        `for name in symbols` iterates characters and silently returns
        total:0 (a false negative the brain reads as "no callers")."""
        import json as _j
        if isinstance(v, list):
            return [str(x) for x in v]
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                try:
                    p = _j.loads(s)
                    if isinstance(p, list):
                        return [str(x) for x in p]
                except Exception:
                    pass
            return [s] if s else []
        return []

    def _cpc(self, verb: str, a: dict) -> dict:
        out = self._cpc_local(verb, a)
        # frame phase A: the kernel asks the vault graph first; this local index is the fallback -- links by name
        if isinstance(out, dict) and out.get("ok", True) is not False:
            out = {**out, "coarse": "vault graph unavailable: links by name"}
        return out

    def _t_intel_sync_local(self, a: dict) -> dict:
        """The workspace into the vault's code graph now (frame phase A): the kernel asks before a local code
        question when the vault's copy is behind the last edit. A read: nothing is written or run."""
        if self.indexer is None or not hasattr(self.indexer, "sync_now"):
            return {"ok": False, "content": "intel_sync_local: no code index in this session"}
        out = self.indexer.sync_now()
        if out.get("pending"):     # a state, not a failure: the first sync of the workspace is still running
            return {"ok": True, "content": {"repo_key": "", "pending": out["pending"]}}
        if out.get("ok") is False:
            return {"ok": False, "content": f"intel_sync_local: {out.get('content')}"}
        counts = {k: v for k, v in out.items() if k not in ("repo_key", "synced_at", "repos")}
        # a folder of repositories: each one synced under its own key (``repos``: folder -> key)
        return {"ok": True, "content": {"repo_key": out.get("repo_key") or "", "synced_at": out["synced_at"],
                                        **({"repos": out["repos"]} if out.get("repos") else {}), "counts": counts}}

    def _root_in_workspace(self, root) -> "tuple[str, str]":
        """``(the root's path relative to the workspace, "")`` -- ``""`` for the workspace itself -- or ``("", why)``
        for a root that is not a folder inside the workspace."""
        r = str(root or "").strip()
        if not r or r in (".", "./"):
            return "", ""
        full = os.path.realpath(r if os.path.isabs(os.path.expanduser(r)) else os.path.join(self.root, r))
        base = os.path.realpath(self.root)
        if not (full == base or full.startswith(base + os.sep)):
            return "", f"root '{root}' is outside the workspace {base}"
        if not os.path.isdir(full):
            return "", f"root '{root}' does not exist (looked for {full}); a relative root is taken from {base}"
        from imperal_sdk.paths import rel_within
        rel = rel_within(full, base)
        if rel is None:
            return "", f"root '{root}' is outside the workspace {base}"
        return ("" if rel == "." else rel), ""

    def _cpc_local(self, verb: str, a: dict) -> dict:
        if self.indexer is None:
            from webbee import boot
            why = boot.INTEL_DOWN_REASON or "the code index is not running in this session"
            return {"ok": False, "content": f"intel not available: {why}. It ships with webbee (no extra to install); "
                                            "restart webbee in the repository, and if it repeats, see "
                                            "~/.cache/webbee/tui-stderr.log"}
        from webbee.intel import query
        sub, why = self._root_in_workspace(a.get("root"))
        if why:
            return {"ok": False, "content": why}
        if sub:
            # field test 2026-11-13: root="core/wpanel-gateway" and root="non_existent_dir" both answered with the
            # whole folder's profile -- a search is narrowed to the folder, any other answer says what it covers
            if verb in ("search_code", "orient"):
                out = (query.search_code(self.indexer, a.get("query", ""), int(a.get("k", 20) or 20), a.get("kind"),
                                         f"{sub}/*" if not a.get("path_glob") else f"{sub}/{a.get('path_glob')}")
                       if verb == "search_code" else query.orient(self.indexer, a.get("query", "")))
                if verb == "orient" and isinstance(out, dict):
                    data = out.get("data") if isinstance(out.get("data"), dict) else None
                    if data is not None and isinstance(data.get("items"), list):
                        data["items"] = [i for i in data["items"]
                                         if not isinstance(i, dict) or not i.get("path")
                                         or str(i.get("path")).startswith(sub + "/")]
                return out
            # any other answer is the folder's own: its own index (gate 2026-11-15: repo_profile of root= answered the
            # whole workspace with a note); imperal-mcp builds the same per root
            svc = self._indexer_at(sub)
            if svc is None:
                return {"ok": False, "content": f"root={a.get('root')}: its index could not be built"}
            return self._cpc_on(svc, verb, a)
        return self._cpc_on(self.indexer, verb, a)

    def _indexer_at(self, sub: str):
        """The code index of a folder inside the workspace (built once, kept for the session)."""
        cache = self.__dict__.setdefault("_sub_indexers", {})
        if sub not in cache:
            try:
                from webbee.intel.service import IntelService
                from webbee.repo import compute_repo_key
                full = os.path.join(self.root, sub)
                svc = IntelService(full, compute_repo_key(full), cache_dir=getattr(self.indexer, "cache_dir", ""))
                svc.load_or_build()
                cache[sub] = svc
            except Exception:
                cache[sub] = None
        return cache[sub]

    def _cpc_on(self, svc, verb: str, a: dict) -> dict:
        from webbee.intel import query
        if verb == "repo_profile":
            return query.repo_profile(svc)
        if verb == "graph_slice":
            return query.graph_slice(svc, self._as_str_list(a.get("symbols")), int(a.get("depth", 1) or 1))
        if verb == "search_code":
            return query.search_code(svc, a.get("query", ""), int(a.get("k", 20) or 20), a.get("kind"),
                                     a.get("path_glob"))
        if verb == "impact_of_change":
            return query.impact_of_change(svc, self._as_str_list(a.get("symbols")))
        if verb == "contract_slice":
            return query.contract_slice(svc, a.get("query", ""), a.get("kind", "all"), int(a.get("k", 50) or 50))
        if verb == "orient":
            return query.orient(svc, a.get("query", ""))
        return {"ok": False, "content": f"unknown cpc verb: {verb}"}

    def _t_intel_sync_remote(self, a: dict) -> dict:
        """Sync a repo on a server the USER reaches with their own ssh into the vault's code graph
        (code graph spec §4.7, plan 3 Task 5): ``{host, root, paths?}``. SFTP only -- no exec channel,
        nothing written on the server, nothing but indexable files read; never prompts: a key that
        needs a passphrase, a hardware touch or 2FA -> ``partial_reason = "needs interactive login"``
        unless an open master connection (``ssh -O check``) carries it."""
        host = str(a.get("host") or "").strip()
        if not host:
            return {"ok": False, "content": "intel_sync_remote: host is required"}
        if self.client_factory is None:
            return {"ok": False, "content": "intel_sync_remote: this session cannot reach the cloud"}
        try:
            out = _run_async(remote_sync(self.client_factory(), host, str(a.get("root") or "."),
                                         [str(p) for p in a.get("paths") or []]))
        except Exception as e:
            return {"ok": False, "content": f"intel_sync_remote: {type(e).__name__}: {e}"}
        return {"ok": bool(out.get("repo_key")), "content": out}

    def _t_web_search(self, a: dict) -> dict:
        """Search the web using Imperal's system web-search extension."""
        query = str(a.get("query", "") or a.get("q", "")).strip()
        if not query:
            return {"ok": False, "content": "'query' argument is missing"}
        if self.client_factory is None:
            return {"ok": False, "content": "web search needs cloud reach, which this session cannot reach right now"}

        num_results = min(max(int(a.get("num_results", 10) or 10), 1), 50)
        params = {"query": query, "num_results": num_results}
        if a.get("include_domains"):
            params["include_domains"] = a["include_domains"]
        if a.get("recency_days"):
            params["recency_days"] = int(a["recency_days"])
        if a.get("type"):
            params["type"] = a["type"]
        if a.get("category"):
            params["category"] = a["category"]

        import asyncio

        async def _call():
            client = self.client_factory()
            return await client.run_tool("web-search", "web_search", params)

        try:
            resp = asyncio.run(_call())
            data = resp.get("data") if isinstance(resp, dict) else getattr(resp, "data", None)
            if not resp or (isinstance(resp, dict) and not resp.get("ok", True) and "data" not in resp):
                msg = resp.get("error") or resp.get("message") or "Web search failed"
                return {"ok": False, "content": f"Web search failed: {msg}"}

            items = []
            if isinstance(data, dict):
                items = data.get("items") or data.get("results") or []
            elif isinstance(data, list):
                items = data

            if not items:
                return {"ok": True, "content": f"No web search results found for: {query}"}

            formatted = [f"=== Web search results for '{query}' ==="]
            for i, it in enumerate(items[:num_results], 1):
                t = it.get("title") or "(Untitled)"
                u = it.get("url") or ""
                s = it.get("snippet") or it.get("description") or ""
                formatted.append(f"{i}. {t}\n   URL: {u}\n   Snippet: {s}\n")
            return {"ok": True, "content": "\n".join(formatted).strip()}
        except Exception as e:
            return {"ok": False, "content": f"Web search error: {type(e).__name__}: {e}"}

    def _t_read_url(self, a: dict) -> dict:
        """Read a web page into clean Markdown using Imperal's system web-search extension."""
        url = str(a.get("url", "")).strip()
        if not url:
            return {"ok": False, "content": "'url' argument is missing"}
        if self.client_factory is None:
            return {"ok": False, "content": "reading web pages needs cloud reach, which this session cannot reach right now"}

        params = {"url": url}
        import asyncio

        async def _call():
            client = self.client_factory()
            return await client.run_tool("web-search", "read_url", params)

        try:
            resp = asyncio.run(_call())
            data = resp.get("data") if isinstance(resp, dict) else getattr(resp, "data", None)
            if not resp or (isinstance(resp, dict) and not resp.get("ok", True) and "data" not in resp):
                msg = resp.get("error") or resp.get("message") or "Failed to read URL"
                return {"ok": False, "content": f"Read URL failed: {msg}"}

            content = ""
            if isinstance(data, dict):
                content = data.get("content") or data.get("markdown") or data.get("text") or ""
                title = data.get("title") or url
            else:
                content = str(data)
                title = url

            head = f"⟦ {title} · {url} ⟧"
            return {"ok": True, "content": f"{head}\n{content}".strip()}
        except Exception as e:
            return {"ok": False, "content": f"Read URL error: {type(e).__name__}: {e}"}

    def _t_view_image(self, a: dict) -> dict:
        """View a local image file natively with Vision and fallback OCR/text."""
        rel = self._rel(a)
        p = self.resolve_in_workspace(rel)

        if not os.path.exists(p):
            return {"ok": False, "content": f"image file not found: {rel}"}

        from webbee.native_files import classify, human_size
        kind, mime = classify(rel)
        if kind != "image":
            # Best-effort extension guess
            from webbee.native_files import guess_mime
            mime = guess_mime(rel)

        size = os.path.getsize(p)

        import base64
        try:
            with open(p, "rb") as f:
                raw_bytes = f.read()
        except Exception as e:
            return {"ok": False, "content": f"failed to read image: {e}"}
        # Kernel carries up to 600 000 base64 chars (~435 KB raw) per image; shrink
        # anything larger before sending, and state plainly in content if shrinking fails.
        shrunk = ""
        attach_image = True
        unshrunk_note = ""
        if len(raw_bytes) > IMAGE_MAX_BYTES:
            small = shrink_image(raw_bytes, IMAGE_MAX_BYTES)
            if small is not None:
                raw_bytes, mime, shrunk = small[0], "image/jpeg", f" · shown as {small[1]}x{small[2]} JPEG"
            else:
                attach_image = False
                unshrunk_note = (
                    f"\nImage could not be shrunk under {human_size(IMAGE_MAX_BYTES)} "
                    f"(file is {human_size(size)}); image not attached — only text/metadata is available."
                )

        b64_img = base64.b64encode(raw_bytes).decode("ascii") if attach_image else ""
        if attach_image and len(b64_img) > IMAGE_MAX_B64_CHARS:
            attach_image = False
            b64_img = ""
            unshrunk_note = (
                f"\nEncoded image exceeds {IMAGE_MAX_B64_CHARS} base64 chars "
                f"(file is {human_size(size)}); image not attached — only text/metadata is available."
            )

        head = f"⟦ {rel} · {human_size(size)} · {mime or 'image'}{shrunk} ⟧"

        fallback_text = ""
        # Only fall back to remote OCR/text extraction when the image itself could not be attached.
        # When image_data is already sent natively, calling read_native adds 20-60s of redundant cloud I/O.
        if not attach_image and self.client_factory is not None:
            try:
                from webbee.native_read import read_native
                res = read_native(self.client_factory, p, rel)
                if res.get("ok"):
                    fallback_text = res.get("content", "")
            except Exception:
                pass

        content = head + unshrunk_note + (f"\n\nOCR / Text Context:\n{fallback_text}" if fallback_text else "")
        out = {
            "ok": True,
            "native_vision": attach_image,
            "mime_type": mime,
            "size": size,
            "content": content,
        }
        if attach_image:
            out["image_data"] = b64_img
        return out


# What one image may weigh in a result: the kernel carries up to 600 000 base64
# chars per image (~450 000 raw bytes). 435 KB raw encodes to 593 920 base64
# chars -- guaranteed to fit the kernel's per-image cap and leave headroom under
# session._RESULT_MAX_BYTES (960 KB).
IMAGE_MAX_B64_CHARS = 600_000
IMAGE_MAX_BYTES = 435 * 1024


def shrink_image(raw: bytes, limit: int = IMAGE_MAX_BYTES):
    """``(jpeg_bytes, width, height)`` of the image made to fit ``limit``, or None when it cannot be done here
    (no Pillow, not an image it reads). The whole picture is kept: first the quality goes down, then the size."""
    try:
        import io
        from PIL import Image
        from webbee.media import open_image
        im = open_image(io.BytesIO(raw))       # raster formats only, a bounded canvas
        im.load()
        if im.mode not in ("RGB", "L"):
            flat = Image.new("RGB", im.size, (255, 255, 255))
            rgba = im.convert("RGBA")
            flat.paste(rgba, mask=rgba.split()[3])
            im = flat
        for _ in range(8):
            for quality in (85, 70, 55):
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=quality, optimize=True)
                if buf.tell() <= limit:
                    return buf.getvalue(), im.size[0], im.size[1]
            if min(im.size) < 64:
                return None
            im = im.resize((max(1, im.size[0] * 3 // 4), max(1, im.size[1] * 3 // 4)))
        return None
    except Exception:
        return None


# ── code graph everywhere (plan 3 Task 5): the user's own SSH feeds the vault's graph ───────────────

def _run_async(coro):
    """The executor runs in a worker thread: a fresh event loop for one call."""
    import asyncio
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def ssh_config_paths() -> list:
    p = os.path.expanduser("~/.ssh/config")
    return [p] if os.path.exists(p) else []


def master_open(host: str) -> bool:
    """An open OpenSSH master connection to ``host`` (``ssh -O check``) -- the user is already logged in."""
    import subprocess
    try:
        r = subprocess.run(["ssh", "-O", "check", host], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def known_fingerprints(host: str) -> list:
    """The host key fingerprints the user's known_hosts holds for the real host an alias resolves to
    (``ssh -G`` for HostName / Port, ``ssh-keygen -lF``) -- local files only."""
    import subprocess
    try:
        g = subprocess.run(["ssh", "-G", host], capture_output=True, text=True, timeout=10)
        conf = dict(ln.split(" ", 1) for ln in g.stdout.splitlines() if " " in ln)
        name, port = conf.get("hostname", host), conf.get("port", "22")
        key = name if port == "22" else f"[{name}]:{port}"
        r = subprocess.run(["ssh-keygen", "-lF", key], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({w for ln in r.stdout.splitlines() for w in ln.split() if w.startswith("SHA256:")})


class _Attrs:
    def __init__(self, type_: int, size: int, mtime: float) -> None:
        self.type, self.size, self.mtime = type_, size, mtime


class _Entry:
    def __init__(self, filename: str, attrs: _Attrs) -> None:
        self.filename, self.attrs = filename, attrs


class SystemSftp:
    """The SFTP surface the sdk's walk needs (``readdir`` / ``open``), over the user's system ``sftp``
    in batch mode through an open master connection -- no prompt, no exec channel."""

    _MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
                                            "Nov", "Dec"), start=1)}

    def __init__(self, host: str) -> None:
        self.host = host
        self._dirs: dict = {}        # dir -> its entries (lstat answers from the parent's listing)
        self._real: dict = {}        # dir -> the server's resolved path of it

    async def _batch(self, commands: str) -> str:
        import asyncio
        proc = await asyncio.create_subprocess_exec(
            "sftp", "-q", "-b", "-", "-o", "BatchMode=yes", self.host, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate(commands.encode("utf-8"))
        if proc.returncode != 0:
            raise OSError(err.decode("utf-8", "replace").strip()[:200] or "sftp failed")
        return out.decode("utf-8", "replace")

    @staticmethod
    def _quote(path: str) -> str:
        # one batch line per command: a control character in a path (a newline names a second command,
        # and sftp's "!" runs a LOCAL shell) is refused -- names come from the server's listing
        p = str(path)
        if any(ord(c) < 32 or ord(c) == 127 for c in p):
            raise OSError("refused: a control character in a remote path")
        return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def _mtime(self, mon: str, day: str, when: str) -> float:
        import datetime
        try:
            if ":" in when:
                year = datetime.date.today().year
                hh, mm = when.split(":")
                dt = datetime.datetime(year, self._MONTHS[mon], int(day), int(hh), int(mm))
            else:
                dt = datetime.datetime(int(when), self._MONTHS[mon], int(day))
            return dt.timestamp()
        except (KeyError, ValueError):
            return 0.0

    async def readdir(self, path: str) -> list:
        out = await self._batch(f"ls -la {self._quote(path)}\n")
        entries = []
        for ln in out.splitlines():
            parts = ln.split(None, 8)
            if len(parts) < 9 or parts[0][:1] not in "-dl":
                continue
            name = parts[8].split(" -> ", 1)[0] if parts[0][0] == "l" else parts[8]
            name = name.rsplit("/", 1)[-1]
            kind = {"d": 2, "l": 3}.get(parts[0][0], 1)
            entries.append(_Entry(name, _Attrs(kind, int(parts[4]) if parts[4].isdigit() else 0,
                                               self._mtime(parts[5], parts[6], parts[7]))))
        return entries

    async def lstat(self, path: str):
        """The entry's own attributes (a symlink is type 3), from its directory's listing."""
        import posixpath
        d, b = posixpath.split(str(path).rstrip("/") or "/")
        if d not in self._dirs:
            self._dirs[d] = {e.filename: e.attrs for e in await self.readdir(d or "/")}
        if b not in self._dirs[d]:
            raise OSError(path)
        return self._dirs[d][b]

    async def realpath(self, path: str) -> str:
        """Where the server resolves ``path`` (``cd`` + ``pwd``: the links on the way resolved) -- the sdk
        keeps every read under the repo root by it. A file resolves through its directory."""
        import posixpath
        p = str(path).rstrip("/") or "/"
        if p not in self._real:
            try:
                out = await self._batch(f"cd {self._quote(p)}\npwd\n")
                line = next((ln for ln in out.splitlines() if ln.startswith("Remote working directory:")), "")
                if not line:
                    raise OSError(path)
                self._real[p] = line.split(":", 1)[1].strip()
            except OSError:
                d, b = posixpath.split(p)
                if not b or d == p:
                    raise
                self._real[p] = posixpath.join(await self.realpath(d or "/"), b)
        return self._real[p]

    def open(self, path: str, mode: str = "rb"):
        sftp = self

        class _Reader:
            async def __aenter__(self_inner):
                return self_inner

            async def __aexit__(self_inner, *exc):
                return False

            async def read(self_inner, n: int = -1) -> bytes:
                import tempfile
                with tempfile.TemporaryDirectory() as d:
                    local = os.path.join(d, "f")
                    await sftp._batch(f"get {sftp._quote(path)} {sftp._quote(local)}\n")
                    with open(local, "rb") as f:
                        return f.read() if n is None or n < 0 else f.read(n)
        return _Reader()


async def _open_sftp(host: str):
    """``(sftp, conn, fingerprints, why)``: asyncssh over the user's ssh config, agent and known_hosts
    (never a prompt), else the system sftp over an open master connection, else ``why``."""
    if master_open(host):
        return SystemSftp(host), None, known_fingerprints(host), ""
    try:
        import asyncssh
    except ImportError:
        return None, None, [], "asyncssh is not installed"
    try:
        conn = await asyncssh.connect(host, config=ssh_config_paths(), passphrase=None, connect_timeout=20)
    except (asyncssh.PermissionDenied, asyncssh.KeyImportError, asyncssh.KeyEncryptionError):
        return None, None, [], "needs interactive login"
    except Exception as e:      # unreachable, refused, a host key that changed: said, never guessed past
        return None, None, [], f"{type(e).__name__}: {e}"
    key = conn.get_server_host_key()
    # the negotiated key and the host's other keys the user's known_hosts trusts: a server has several (RSA,
    # ECDSA, ed25519) and another source may have met it by a different one -- one machine, never two
    fps = sorted({key.get_fingerprint("sha256")} if key else set())
    fps = sorted(set(fps) | set(known_fingerprints(host)))
    return await conn.start_sftp_client(), conn, fps, ""


async def _no_repo_at(sftp, ci, root: str) -> str:
    """Why ``root`` on the server is no repository to sync ("" when it is one): it must exist and be (inside) a
    repository -- a ``.git`` or a manifest at it or above."""
    try:
        await sftp.readdir(root)
    except Exception as e:
        return f"{root} does not exist or is not a readable directory ({type(e).__name__})"
    repo_root = await ci.sftp_repo_root(sftp, root)
    try:
        names = {e.filename for e in await sftp.readdir(repo_root)}
    except Exception:
        names = set()
    if not ci.is_project_root(names):
        return f"{root} is in no repository (no .git or project manifest at it or above)"
    return ""


async def remote_head(host: str, root: str) -> dict:
    """The commit the server's repo at ``root`` is on -- a few small SFTP reads (``.git/HEAD`` and its ref), never a
    listing: ``{"commit", "branch", "root", "why"}``; ``why`` says what failed (an unknown host, a missing folder)."""
    from imperal_sdk import code_index as ci
    sftp, conn, _fps, why = await _open_sftp(host)
    if sftp is None:
        return {"commit": "", "branch": "", "root": root, "why": f"{host}: {why}"}
    try:
        missing = await _no_repo_at(sftp, ci, root)
        if missing:
            return {"commit": "", "branch": "", "root": root, "why": f"{host}: {missing}"}
        repo_root = await ci.sftp_repo_root(sftp, root)
        ident = ci.git_identity((await ci.sftp_read_meta(sftp, repo_root))["files"])
        return {"commit": ident.get("commit") or "", "branch": ident.get("branch") or "", "root": repo_root, "why": ""}
    except Exception as e:
        return {"commit": "", "branch": "", "root": root, "why": f"{host}: {type(e).__name__}: {e}"}
    finally:
        if conn is not None:
            conn.close()


# ---- the code itself is read where it lives (owner 2026-11-04: the vault holds the code index, never the code) ----
REMOTE_READ_CAP = 2 * 1024 * 1024      # one file read from a server for its lines
REMOTE_GREP_LINES = 2000               # matching lines taken from a server's grep
REMOTE_TIMEOUT_S = 30.0


async def remote_run(host: str, argv: list, timeout: float = REMOTE_TIMEOUT_S, cap: int = REMOTE_READ_CAP) -> tuple:
    """``(exit code, stdout bytes, why)`` of one read-only command on ``host`` over the user's own ssh (their config,
    agent, known_hosts; ``BatchMode``: never a prompt). Every argument is quoted; at most ``cap`` bytes are kept."""
    import asyncio
    import shlex
    try:
        proc = await asyncio.create_subprocess_exec(
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", host, "--", shlex.join([str(a) for a in argv]),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL)
    except OSError as e:
        return -1, b"", f"ssh could not start: {e}"
    try:
        out = await asyncio.wait_for(proc.stdout.readexactly(cap + 1), timeout)
    except asyncio.IncompleteReadError as e:          # the whole output, under the cap: the command ends itself
        out = e.partial
    except asyncio.TimeoutError:
        out = None
    try:
        if out is None or len(out) > cap:              # past the cap or the time: stopped, what came is kept
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            if out is None:
                return -1, b"", f"{host}: no answer in {int(timeout)} s"
        err = await asyncio.wait_for(proc.stderr.read(4000), 5)
        rc = await asyncio.wait_for(proc.wait(), 5)
        if len(out) > cap:
            rc = 0
    except asyncio.TimeoutError:
        return -1, b"", f"{host}: the command did not end"
    why = err.decode("utf-8", "replace").strip()[:300] if rc not in (0, 1) and not out else ""
    return rc, out, why


def _remote_refused(path: str) -> str:
    """Why a server's path is never read (a secret by its name or where it lies -- the same list as a local file)."""
    from imperal_sdk.universal.kinds import never_read
    return "this file is never read (a secret by its name or where it lies)" if never_read(path) else ""


async def remote_read(host: str, root: str, rel: str, cap: int = REMOTE_READ_CAP) -> dict:
    """A server file's text for its lines (outline / read_symbol on ``host:<alias>``): ``{text, total_lines, path,
    truncated, why}``. The path stays under ``root``; never a secret by its name or by where a link leads; at most
    ``cap`` bytes; nothing is kept or sent anywhere but the answer."""
    import posixpath
    base = posixpath.normpath(str(root or "/"))
    path = posixpath.normpath(posixpath.join(base, str(rel or "")))
    if not (path == base or path.startswith(base.rstrip("/") + "/")):
        return {"text": "", "why": f"{rel} is outside {base}"}
    refused = _remote_refused(path)
    if refused:
        return {"text": "", "why": refused}
    rc, real, why = await remote_run(host, ["readlink", "-f", "--", path], cap=4096)
    real_path = real.decode("utf-8", "replace").strip() or path
    if rc != 0 or why:
        return {"text": "", "why": why or f"{path}: not found on {host}"}
    refused = _remote_refused(real_path)
    if refused:
        return {"text": "", "why": refused}
    rc, raw, why = await remote_run(host, ["head", "-c", str(cap + 1), "--", real_path], cap=cap + 1)
    if rc != 0 or why:
        return {"text": "", "why": why or f"{path}: cannot be read on {host}"}
    truncated = len(raw) > cap
    text = raw[:cap].decode("utf-8", "replace")
    return {"text": text, "total_lines": ci.line_count(text), "path": path,
            "truncated": truncated, "why": ""}


GREP_FILE_MAX = 2 * 1048576     # a text file bigger than this is data, not something to grep through
GREP_EXTRA_MAX = 20000          # text files beyond the code index searched in one call
LOCK_FILES = frozenset({"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "cargo.lock",
                        "composer.lock", "gemfile.lock", "go.sum", "pipfile.lock"})
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*[+*{]|"
                                r"\((?:[^()\\]|\\.)*\|(?:[^()\\]|\\.)*\)\s*[+*{]")


def windows_git_bash() -> str | None:
    """Git for Windows' bash (``<git>/bin/bash.exe``) -- the bash the tool's name promises on Windows; never
    System32's bash.exe (WSL: another system's files and paths). None: no Git Bash, the command runs in cmd.exe."""
    import shutil
    git = shutil.which("git")
    if not git:
        return None
    here = os.path.dirname(os.path.realpath(git))
    for up in (os.path.dirname(here), os.path.dirname(os.path.dirname(here))):      # <git>/cmd, <git>/mingw64/bin
        cand = os.path.join(up, "bin", "bash.exe")
        if os.path.isfile(cand) and "system32" not in cand.lower():
            return cand
    return None


def refused_local(ws: str, rel: str, full: str, secret_view: bool = False) -> str:
    """Why a local tool never opens this file, or "": a secret by its name, by its real path (the workspace itself a
    secret store, a link into one), anything but a regular file, a cloud placeholder -- the one rule of read_file,
    outline, read_symbol and grep_code in Webbee and imperal-mcp (final review 2026-11-04; webbee's read_file had none,
    2026-11-15). ``secret_view``: the caller shows a secret file by its form (read_file, owner 2026-11-15) -- only
    the other refusals stand."""
    from imperal_sdk.universal.kinds import never_read_at
    if not secret_view and never_read_at(ws, rel):
        return f"{rel}: this file is never read (a secret by its name or where it lies)"
    try:
        st = os.stat(full)
    except OSError as exc:
        return f"{rel}: {exc}"
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode):
        return f"{rel}: not a regular file"
    try:
        from imperal_sdk.universal.index import is_placeholder
        if is_placeholder(rel, st):
            return f"{rel}: a cloud placeholder (reading it would download it)"
    except ImportError:
        pass
    return ""


def check_pattern(pattern: str, regex: bool) -> str:
    """Why a search pattern cannot run, or "": a regex that does not compile (the engine's words, where, and how to
    fix it) or one that can run without end (field test 2026-11-13; webbee raised PatternError raw, 2026-11-15)."""
    if not regex:
        return ""
    if _NESTED_QUANTIFIER.search(str(pattern or "")):
        return ("a nested quantifier (a repeated group around a repeated piece) can run without end -- use a literal "
                "or a simpler pattern")
    try:
        re.compile(pattern)
    except re.error as exc:
        at = f" at position {exc.pos}: {pattern[:exc.pos]}<HERE>{pattern[exc.pos:]}" if exc.pos is not None else ""
        return (f"not a valid regular expression ({exc.msg}){at} -- escape ( ) [ ] . * + ? with a backslash to match "
                "them literally, or pass regex=false for an exact text")
    return ""


def grep_files(ws: str):
    """The files grep_code reads, code first: the code index's own files, then every other text file git tracks or
    would track (configs, docs, CI) -- never a secret (refused_local), never a dependency or build folder, a lock file,
    a binary or a file over GREP_FILE_MAX (live 2026-11-13: a version string in server.json was "not found")."""
    from webbee.intel.service import _local_listing
    seen = set()
    for item in _local_listing(ws):
        seen.add(item["path"])
        yield item["path"]
    if not os.path.isdir(os.path.join(ws, ".git")):
        return
    try:
        r = subprocess.run(["git", "-C", ws, "ls-files", "-co", "--exclude-standard", "-z"],
                           capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return
    if r.returncode != 0:
        return
    extra = 0
    for rel in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not rel or rel in seen:
            continue
        parts = rel.split("/")
        if any(d == ".git" or d in ci.SKIP_DIRS for d in parts[:-1]) or parts[-1].lower() in LOCK_FILES:
            continue
        full = os.path.join(ws, rel)
        if refused_local(ws, rel, full):
            continue
        try:
            if os.path.getsize(full) > GREP_FILE_MAX:
                continue
            with open(full, "rb") as f:
                if b"\0" in f.read(4096):
                    continue
        except OSError:
            continue
        extra += 1
        if extra > GREP_EXTRA_MAX:
            return
        yield rel


def local_grep(ws: str, pattern: str, regex: bool = False, path_glob: str = "", k: int = 50) -> dict:
    """An exact text (or a regex) in a local repository's files: ``{matches: [{path, line, text}], total, truncated,
    why}`` -- the one local search of Webbee's grep_code and imperal-mcp's (paths relative to ``ws``)."""
    why = check_pattern(pattern, regex)
    if why:
        return {"matches": [], "total": 0, "truncated": False, "why": why}
    k = max(1, min(int(k or 50), 500))
    rx = re.compile(pattern) if regex else None
    real_ws = os.path.realpath(ws)
    matches, total = [], 0
    for rel in grep_files(ws):
        if path_glob and not ci.path_matches(rel, path_glob):
            continue
        full = os.path.join(ws, rel)
        real = os.path.realpath(full)
        if os.path.islink(full) or not (real == real_ws or real.startswith(real_ws + os.sep)):
            continue                       # never a link, never a path that resolves outside the repo
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                for n, line in enumerate(f, start=1):
                    part = line[:2000]
                    if (rx.search(part) if rx else pattern in part):
                        total += 1
                        if len(matches) < k:
                            matches.append({"path": rel, "line": n, "text": line.rstrip("\n")[:300]})
        except OSError:
            continue
    return {"matches": matches, "total": total, "truncated": total > len(matches), "why": ""}


async def remote_grep(host: str, root: str, pattern: str, k: int = 50, path_glob: str = "",
                      regex: bool = False) -> dict:
    """An exact text (or an extended regex) in a server repo's code files, searched ON the server (``git grep``,
    else ``grep -r``): ``{matches: [{path, line, text}], total, truncated, why}``. Only the code files the index
    reads (``code_index.indexable``), never a secret; at most ``REMOTE_GREP_LINES`` lines come back."""
    why = check_pattern(pattern, regex)
    if why:
        return {"matches": [], "total": 0, "truncated": False, "why": why}
    flag = "-E" if regex else "-F"
    glob = ["--", path_glob] if path_glob else []
    rc, out, why = await remote_run(host, ["git", "-C", root, "grep", "-n", "-I", "--no-color", flag, "-e", pattern,
                                           *glob], cap=REMOTE_GREP_LINES * 400)
    rel_base = ""
    if rc not in (0, 1) or why:          # not a git repository there: grep, without the dependency trees
        rc, out, why = await remote_run(host, ["grep", "-rnI", flag, "--exclude-dir=.git", "--exclude-dir=node_modules",
                                               "--exclude-dir=venv", "--exclude-dir=.venv", "-e", pattern, root],
                                        cap=REMOTE_GREP_LINES * 400)
        rel_base = root.rstrip("/") + "/"
        if rc not in (0, 1) or why:
            return {"matches": [], "total": 0, "truncated": False, "why": why or f"grep failed on {host}"}
    matches, total = [], 0
    lines = out.decode("utf-8", "replace").split("\n")
    for ln in lines[:REMOTE_GREP_LINES]:
        path, sep, rest = ln.partition(":")
        num, sep2, text = rest.partition(":")
        if not (sep and sep2 and num.isdigit()):
            continue
        if rel_base and path.startswith(rel_base):
            path = path[len(rel_base):]
        if not ci.indexable(path) or _remote_refused(path) or (path_glob and not ci.path_matches(path, path_glob)):
            continue
        total += 1
        if len(matches) < k:
            matches.append({"path": path, "line": int(num), "text": text[:300]})
    return {"matches": matches, "total": total, "truncated": total > len(matches) or len(lines) > REMOTE_GREP_LINES,
            "why": ""}


async def remote_sync(client, host: str, root: str, paths: list) -> dict:
    """List and read the repo holding ``root`` on ``host`` over SFTP (the sdk's one walk: .gitignore,
    secrets and dependency trees skipped), extract and embed here, and sync it into the vault through
    the gateway (the sdk's one sync). ``paths``: only these files changed (a partial listing)."""
    import posixpath
    import time

    from imperal_sdk import code_index as ci
    from webbee.intel.service import vault_sync
    t0 = time.monotonic()
    sftp, conn, fps, why = await _open_sftp(host)
    if sftp is None:
        return {"repo_key": "", "partial_reason": why, "content": f"{host}: {why}"}
    try:
        missing = await _no_repo_at(sftp, ci, root)
        if missing:
            # never a walk of the folder above (live 2026-10-25: a root that did not exist synced /home for 30 min)
            return {"repo_key": "", "partial_reason": missing, "content": f"{host}: {missing}"}
        repo_root = await ci.sftp_repo_root(sftp, root)
        try:     # the repo's identity is its real path: a symlinked dir names the release it points into
            real_root = str(await sftp.realpath(repo_root) or repo_root) if hasattr(sftp, "realpath") else repo_root
        except Exception:
            real_root = repo_root
        meta_files = (await ci.sftp_read_meta(sftp, repo_root))["files"]
        if paths:
            listing = []
            for p in paths:
                rel = p[len(repo_root) + 1:] if p.startswith(repo_root.rstrip("/") + "/") else p
                try:
                    st = await sftp.stat(posixpath.join(repo_root, rel)) if hasattr(sftp, "stat") else None
                    listing.append({"path": rel, "size": int(getattr(st, "size", 0) or 0),
                                    "mtime": float(getattr(st, "mtime", 0) or 0)} if st else {"path": rel, "size": 0,
                                                                                             "mtime": time.time()})
                except Exception:
                    listing.append({"path": rel, "size": -1, "mtime": 0.0})
            tree = {"items": listing, "partial": "", "os": ci.sftp_os(repo_root)}
        else:
            tree = await ci.sftp_list_tree(sftp, repo_root)
        meta = {"machine": {"fingerprints": fps,
                            "machine_id": meta_files.get("/etc/machine-id", b"").decode("utf-8", "replace").strip(),
                            "label": host},
                "root": real_root, "root_path": real_root, "os": tree["os"], "source": "system_ssh", "ref": host,
                "machine_kind": "ssh", "git": ci.git_identity(meta_files), "listing_complete": not paths}
        if tree.get("partial"):
            meta["partial_listing"] = tree["partial"]

        async def read(ps):
            got, todo = {}, list(ps)
            for _ in range(64):
                if not todo:
                    break
                ans = await ci.sftp_read_many(sftp, repo_root, todo)
                got.update(ans["files"])
                todo = list(ans["rest"])
            return got
        out = await vault_sync(client, meta, tree["items"], read)
    finally:
        if conn is not None:
            conn.close()
    log_line = (f"code sync repo={out.get('repo_key')} source=system_ssh listed={out.get('listed')} "
                f"changed={out.get('changed')} read_bytes={out.get('read_bytes')} new_blobs={out.get('new_blobs')} "
                f"extract_ms={out.get('extract_ms')} links+={out.get('links_added')} links-={out.get('links_removed')} "
                f"unresolved={out.get('unresolved')} partial={out.get('partial_reason') or '-'} "
                f"ms={int((time.monotonic() - t0) * 1000)}")
    import logging
    logging.getLogger("webbee.intel").info(log_line)
    return {**out, "root": repo_root, "host": host}
