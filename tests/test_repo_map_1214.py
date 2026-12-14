"""The map of repositories and their worktrees rides in coding_context (owner 2026-12-14)."""
import os
import subprocess

import pytest

from webbee.coding_context import build_coding_context
from webbee.repo_map import repo_map


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


def _repo(path):
    os.makedirs(path)
    _git("init", "-q", "-b", "main", cwd=path)
    with open(os.path.join(path, "types.py"), "w") as f:
        f.write("x = 1\n")
    _git("add", ".", cwd=path)
    _git("commit", "-qm", "one", cwd=path)


@pytest.fixture
def folder(tmp_path):
    """A folder of two repositories; the first has a worktree in .scratch on its own branch."""
    root = tmp_path / "work"
    _repo(str(root / "core" / "sdk"))
    _repo(str(root / "frontend"))
    os.makedirs(root / ".scratch" / "lane-ch11")
    _git("worktree", "add", "-q", "-b", "lane/ch11", str(root / ".scratch" / "lane-ch11" / "sdk"),
         cwd=str(root / "core" / "sdk"))
    return str(root)


def test_a_folder_of_repositories_with_a_worktree(folder):
    rows = repo_map(folder)
    by_path = {r["path"]: r for r in rows}
    assert by_path["core/sdk"]["branch"] == "main" and "worktree_of" not in by_path["core/sdk"]
    lane = by_path[".scratch/lane-ch11/sdk"]
    assert lane["branch"] == "lane/ch11" and lane["worktree_of"] == "core/sdk" and len(lane["head"]) == 8
    assert by_path["frontend"]["branch"] == "main"
    assert [r["path"] for r in rows].index("core/sdk") < [r["path"] for r in rows].index(".scratch/lane-ch11/sdk")


def test_inside_one_repository_its_worktrees_are_named_too(folder):
    rows = repo_map(os.path.join(folder, "core", "sdk"))
    assert rows[0]["path"] == "." and rows[0]["branch"] == "main"
    assert rows[1]["worktree_of"] == "." and rows[1]["branch"] == "lane/ch11"


def test_no_repository_no_map(tmp_path):
    assert repo_map(str(tmp_path)) == []


def test_coding_context_carries_the_map(folder):
    d = build_coding_context(folder)
    assert any(r.get("worktree_of") == "core/sdk" for r in d["checkouts"])
