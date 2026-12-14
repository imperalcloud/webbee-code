"""The map of the repositories the agent works in (owner 2026-12-14).

A working folder is often more than one repository, and a repository often has worktrees: copies of it on other
branches, kept for work outside main (``.scratch/lane-<task>/<repo>``). The kernel saw such a folder as one flat set
of paths, so a file and its copy in a worktree were "two different objects" (live 2026-12-14, Ignat: every edit in a
worktree stopped on "which of the two?"). The owner: the agent must always see where the working repository is, and
when there are several, see it and say so plainly. Only git on the person's machine knows this, so the client sends
it: ``coding_context["checkouts"]`` -- one row per checkout,

    {"path": <relative to the working folder, or absolute when outside it>, "branch": <name or None>,
     "head": <8 hex>, "detached": bool, "worktree_of": <the main checkout's path, only on a linked worktree>}

the main checkout of each repository first, then its worktrees. Read with ``git worktree list --porcelain``;
fail-soft: a repository git cannot read is left out, a folder without one gives []."""
from __future__ import annotations

import os
import subprocess

MAP_MAX = 40            # checkouts kept: a folder of repositories with their lanes (live: 6 repositories, 5 lanes)
GIT_TIMEOUT_S = 5


def _porcelain(repo: str) -> list:
    """The checkouts ``git worktree list --porcelain`` names for one repository, main first; [] when unreadable."""
    try:
        proc = subprocess.run(["git", "-C", repo, "worktree", "list", "--porcelain"],
                              capture_output=True, text=True, timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out, cur = [], {}
    for line in proc.stdout.splitlines() + [""]:
        if not line.strip():
            if cur.get("worktree"):
                out.append(cur)
            cur = {}
            continue
        key, _, value = line.partition(" ")
        cur[key] = value if value else True
    return out


def _shown(path: str, cwd: str) -> str:
    """A path as the agent writes it: relative to the working folder when inside it, else absolute."""
    real = os.path.realpath(path)
    try:
        rel = os.path.relpath(real, cwd)
    except ValueError:              # another drive (Windows)
        return real
    if rel == ".":
        return "."
    return real if rel.startswith("..") else rel.replace(os.sep, "/")


def _repositories(cwd: str) -> list:
    """The repositories the working folder is: its own, else the ones it holds."""
    from webbee.repo import find_repo_root
    root = find_repo_root(cwd)
    if os.path.exists(os.path.join(root, ".git")):
        return [root]
    try:
        from webbee.intel.service import sub_repositories
        return [os.path.join(cwd, r) for r in sub_repositories(cwd)]
    except Exception:  # noqa: BLE001 -- a folder that cannot be listed has no map
        return []


def repo_map(cwd: str) -> list:
    """The checkouts of the working folder's repositories: each main checkout, then its worktrees."""
    cwd = os.path.realpath(cwd)
    rows, seen = [], set()
    for repo in _repositories(cwd):
        entries = _porcelain(repo)
        if not entries:
            continue
        main = os.path.realpath(str(entries[0].get("worktree")))
        for e in entries:
            real = os.path.realpath(str(e.get("worktree")))
            if real in seen or e.get("bare"):
                continue
            seen.add(real)
            branch = str(e.get("branch") or "")
            row = {"path": _shown(real, cwd),
                   "branch": branch[len("refs/heads/"):] if branch.startswith("refs/heads/") else (branch or None),
                   "head": str(e.get("HEAD") or "")[:8], "detached": bool(e.get("detached"))}
            if real != main:
                row["worktree_of"] = _shown(main, cwd)
            rows.append(row)
            if len(rows) >= MAP_MAX:
                return rows
    return rows
