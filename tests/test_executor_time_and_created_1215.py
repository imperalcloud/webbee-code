"""Owner 2026-12-15: the executor -- the one place a local call runs -- says how long the call itself took
(``duration_ms``: every surface shows it, never the gap between two frames) and whether a write CREATED the file
(``created``: the kernel proves a created file by its existence after; a changed one only by its declared check)."""
from webbee.tools import LocalToolExecutor


def test_a_call_carries_its_own_time(tmp_path):
    out = LocalToolExecutor(str(tmp_path)).run("write_file", {"path": "a.txt", "content": "x"})
    assert isinstance(out.get("duration_ms"), int) and 0 <= out["duration_ms"] < 60_000


def test_a_write_says_whether_it_created_the_file(tmp_path):
    ex = LocalToolExecutor(str(tmp_path))
    assert ex.run("write_file", {"path": "new.txt", "content": "one"})["created"] is True
    assert ex.run("write_file", {"path": "new.txt", "content": "two"})["created"] is False


def test_a_refused_call_has_no_made_up_time(tmp_path):
    out = LocalToolExecutor(str(tmp_path)).run("no_such_tool", {})
    assert out["ok"] is False and "duration_ms" not in out
