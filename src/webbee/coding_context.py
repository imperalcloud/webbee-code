"""Coding-context snapshot for the cloud brain (extracted verbatim from
webbee.session): build_coding_context packages cwd/git/tree/repo identity
(+ optional repo_profile), and detect_verify_cmd is the CLIENT-detected
proof-of-done command a marathon carries in that context.

client_now (2026-07-31, I-CODING-TIME-CONTRACT): the machine's OWN wall-clock
reading, captured fresh on every snapshot -- distinct from whatever timezone
the user has CONFIGURED in their Imperal profile/panel. The brain needs BOTH:
the configured timezone (what the user SET) and the actual reading on the
machine running the agent (what time it REALLY is there) so it can flag a
drift (wrong system clock, VM in a different zone, stale profile setting)
instead of silently trusting one source. Best-effort: any clock read failure
degrades to an absent key, never blocks the turn."""
import os
import subprocess
from datetime import datetime

# Heavy dependency/build dirs the file-tree walk and the agent `grep` tool
# must NEVER descend: they blow up walk time on real repos and (with the tree's
# 200-file cap) would otherwise fill the snapshot with dependency junk instead
# of the user's own code. `.git` + all dotdirs are pruned separately by the
# callers; these are the non-dot offenders. Shared with tools.grep_files.
WALK_IGNORE_DIRS = frozenset({
    "node_modules", "vendor", "dist", "build", "target", "__pycache__",
    ".git", ".venv", "venv", ".next", ".cache", ".tox", ".mypy_cache",
    ".pytest_cache",
})


_HEAVY_PROFILE_KEYS = frozenset({
    "endpoints",
    "schemas",
    "contract_evidence_limit",
    "contract_evidence_complete",
})


def lightweight_repo_profile(profile: dict) -> dict:
    """Return a lightweight copy of ``repo_profile`` safe for per-turn ``coding_context``:
    keeps counts, languages, freshness, code_map, repos, test_hint_files, git_ref,
    top_symbols, and content_digest, while stripping heavy ``endpoints`` / ``schemas``
    arrays (fetched on demand via ``contract_slice`` or ``repo_profile``)."""
    return {k: v for k, v in profile.items() if k not in _HEAVY_PROFILE_KEYS}


def build_coding_context(workspace_root: str, intel=None) -> dict:
    """Snapshot handed to the cloud brain: cwd (realpath), `git status -sb`
    (empty for non-git/any error), a bounded newline-joined file tree, and —
    when a ready intel service is injected — the lightweight precomputed
    repo_profile (without heavy endpoints/schemas arrays).
    The profile is READ from the already-built index (cheap); indexing never
    happens inline here."""
    cwd = os.path.realpath(workspace_root)
    try:
        proc = subprocess.run(
            ["git", "status", "-sb"], cwd=cwd,
            capture_output=True, text=True, timeout=10,
        )
        git = proc.stdout if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        git = ""
    from imperal_sdk.paths import rel_within
    paths = []
    for dirpath, dirnames, filenames in os.walk(cwd):
        dirnames[:] = [d for d in dirnames
                       if d not in WALK_IGNORE_DIRS and not d.startswith(".")]
        for fn in filenames:
            rel = rel_within(os.path.join(dirpath, fn), cwd)
            if rel is None:
                continue
            paths.append(rel)
            if len(paths) >= 200:
                break
        if len(paths) >= 200:
            break
    from webbee.repo import compute_repo_key, find_repo_root
    root = find_repo_root(cwd)
    import platform
    d = {"cwd": cwd, "git": git, "tree": "\n".join(paths),
         "repo_key": compute_repo_key(root), "repo_root": root,
         # the kernel writes its probes for this system (macOS nc bounds a connect only by -G; Windows has no nc)
         "client_os": platform.system()}
    # I-CODING-TIME-CONTRACT: the machine's actual local wall-clock, ISO 8601
    # WITH UTC offset (so the kernel can compare it against the user's
    # CONFIGURED timezone without re-resolving anything) + the IANA zone name
    # the OS reports, when available. Never raises -- a clock/tzdata error
    # just omits the key, the kernel falls back to the configured-only view.
    try:
        _now_local = datetime.now().astimezone()
        d["client_now"] = _now_local.isoformat(timespec="seconds")
        _tzname = _now_local.tzname()
        if _tzname:
            d["client_tz_label"] = _tzname
    except Exception:
        pass
    # owner 2026-12-14: the local tools this client runs -- the kernel ships the model only these (and its own); the
    # one contract says which (imperal_sdk.tool_contract: executed_by "client" in the "webbee" shell)
    try:
        from imperal_sdk.tool_contract import shell_tools
        d["client_tools"] = sorted(t.name for t in shell_tools("webbee") if t.executed_by == "client")
    except Exception:
        pass
    # owner 2026-12-14: the repositories and their worktrees (copies on other branches, .scratch lanes) -- so the
    # agent always sees where the working repository is; git on this machine is the only one that knows
    try:
        from webbee.repo_map import repo_map
        checkouts = repo_map(cwd)
        if checkouts:
            d["checkouts"] = checkouts     # not "repos": the kernel reads that key as a folder's repository names
    except Exception:
        pass
    if intel is not None and getattr(intel, "ready", False):
        try:
            try:
                prof = intel.repo_profile(include_contracts=False)
            except TypeError:
                prof = intel.repo_profile()
            if isinstance(prof, dict):
                d["repo_profile"] = lightweight_repo_profile(prof)
        except Exception:
            pass
    return d


def detect_verify_cmd(repo_root: str) -> str:
    """Best-effort project test command, CLIENT-detected from the repo layout.

    SECURITY-load-bearing: in a marathon the kernel runs ONLY this command as
    proof-of-done — the cloud brain can never author a shell command. So this
    is deliberately small + honest: a fixed command per recognised ecosystem,
    NO guessing beyond these. An empty string means "no known runner" → the
    kernel falls back to an LLM-judged done-check. Checked in a stable order."""
    import json as _json

    root = repo_root or "."

    def _has(name: str) -> bool:
        return os.path.isfile(os.path.join(root, name))

    if _has("pyproject.toml") or _has("setup.cfg") or _has("tox.ini"):
        return "pytest -q"
    if _has("package.json"):
        try:
            with open(os.path.join(root, "package.json"), encoding="utf-8") as f:
                pkg = _json.load(f)
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
            if isinstance(scripts, dict) and scripts.get("test"):
                return "npm test"
        except (OSError, ValueError):
            pass
    if _has("Cargo.toml"):
        return "cargo test"
    if _has("go.mod"):
        return "go test ./..."
    if _has("Makefile"):
        try:
            import re as _re
            with open(os.path.join(root, "Makefile"), encoding="utf-8") as f:
                if _re.search(r"(?m)^test:", f.read()):
                    return "make test"
        except OSError:
            pass
    return ""
