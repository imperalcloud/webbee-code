"""0.3.37 — closing the terminal stops being destructive.

Three previously-missing behaviours, tested at their pure seams:
  * `tab_store`          — remember the tab layout per-repo, fail-soft.
  * `plan_tab_restore`   — reconcile the layout against what Temporal STILL
                           reports Running: re-attach vs restore-state-only.
  * `session_indicator`  — a PERSISTENT answer to "is a workflow running",
                           instead of one boot note that scrolls away.
  * `repl.restore_tabs`  — rebuild the remembered tabs through the ordinary
                           tab factory, degrading to fewer tabs on any error.
"""
import asyncio

import pytest

from webbee import tab_store
from webbee.active_sessions import (live_session_ids, plan_tab_restore,
                                    session_indicator)


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(tab_store, "_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(tab_store, "_repo_key_for", lambda ws: "abc123")
    return tmp_path


# ── tab_store: the memory ─────────────────────────────────────────────────
def test_round_trip_remembers_the_layout(cache):
    tabs = [tab_store.tab_record(session_id="marathon-u-rabc123", label="webbee",
                                 mode="plan", workspace="/w", draft="half typed"),
            tab_store.tab_record(session_id="", label="scratch")]
    tab_store.save_tabs("/w", tabs, "u")
    got = tab_store.load_tabs("/w", "u")
    assert [t["label"] for t in got] == ["webbee", "scratch"]
    assert got[0]["session_id"] == "marathon-u-rabc123"
    assert got[0]["mode"] == "plan"
    assert got[0]["draft"] == "half typed"


def test_autopilot_is_never_remembered(cache):
    """Same safety rule as mode_store: autopilot auto-approves every tool
    call, so it must be re-chosen explicitly, never resumed off disk."""
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-r1", mode="autopilot")], "u")
    assert tab_store.load_tabs("/w", "u")[0]["mode"] == "default"


def test_load_with_no_file_is_empty_not_an_error(cache):
    assert tab_store.load_tabs("/w", "u") == []
    assert tab_store.load_tabs("/w") == []


def test_a_single_corrupt_line_costs_only_that_tab(cache):
    p = tab_store._path_for("/w", "u")
    p_dir = __import__("os").path.dirname(p)
    __import__("os").makedirs(p_dir, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write('{"session_id": "marathon-u-rgood1", "label": "keeps"}\n')
        fh.write('{not json at all\n')
        fh.write('{"session_id": "marathon-u-rgood2", "label": "also keeps"}\n')
    got = tab_store.load_tabs("/w", "u")
    assert [t["label"] for t in got] == ["keeps", "also keeps"]


def test_save_failure_is_swallowed_not_raised(cache, monkeypatch):
    def _boom(*a, **k):
        raise OSError("read-only home")
    monkeypatch.setattr(tab_store, "_path_for", _boom)
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-rs")], "u")   # must not raise


def test_the_tab_ceiling_is_enforced(cache):
    many = [tab_store.tab_record(session_id=f"marathon-u-rs{i}") for i in range(tab_store.MAX_TABS + 9)]
    tab_store.save_tabs("/w", many, "u")
    assert len(tab_store.load_tabs("/w", "u")) <= tab_store.MAX_TABS


def test_clear_forgets_the_layout(cache):
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-rs")], "u")
    tab_store.clear_tabs("/w", "u")
    assert tab_store.load_tabs("/w", "u") == []


def test_tabs_of_one_account_never_load_for_another(cache):
    """#3514: per-account tab isolation prevents cross-account label/draft leaks."""
    tab_store.save_tabs("/w", [
        tab_store.tab_record(session_id="marathon-userA-rabc", label="secret task", draft="private draft"),
    ], "userA")
    assert tab_store.load_tabs("/w", "userB") == []
    got_a = tab_store.load_tabs("/w", "userA")
    assert len(got_a) == 1 and got_a[0]["draft"] == "private draft"


def test_a_foreign_session_id_in_the_file_is_dropped(cache):
    """#3514 belt check: a foreign account's session_id inside A's file is skipped."""
    p = tab_store._path_for("/w", "userA")
    __import__("os").makedirs(__import__("os").path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write('{"session_id": "marathon-userB-rabc", "label": "leaked", "draft": "nope"}\n')
        fh.write('{"session_id": "marathon-userA-rabc", "label": "own", "draft": "ok"}\n')
    got = tab_store.load_tabs("/w", "userA")
    assert [t["label"] for t in got] == ["own"]


def test_empty_imperal_id_refuses_save_and_load(cache):
    """#3514: when signed out (no imperal_id), never persist or load account-blind tabs."""
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-userA-rabc", label="x")], "")
    assert tab_store.load_tabs("/w", "") == []
    assert not __import__("os").path.exists(tab_store._legacy_path_for("/w"))


def test_legacy_account_blind_file_is_dropped_on_load(cache):
    """#3514: pre-fix account-blind tabs-{repo_key}.jsonl is cleaned up on load."""
    legacy = tab_store._legacy_path_for("/w")
    __import__("os").makedirs(__import__("os").path.dirname(legacy), exist_ok=True)
    with open(legacy, "w", encoding="utf-8") as fh:
        fh.write('{"session_id": "marathon-userA-rabc", "label": "old"}\n')
    assert tab_store.load_tabs("/w", "userB") == []
    assert not __import__("os").path.exists(legacy)


# ── plan_tab_restore: attach vs state-only ────────────────────────────────
def test_a_still_running_session_is_marked_for_reattach():
    saved = [
        {"session_id": "live-1", "label": "a"},
        {"session_id": "dead-with-draft", "label": "b", "draft": "keep me"},
        {"session_id": "dead-no-draft", "label": "c", "draft": ""},
    ]
    plan = plan_tab_restore(saved, [{"session_id": "live-1"}])
    assert len(plan) == 2
    assert plan[0]["session_id"] == "live-1" and plan[0]["attach"] is True
    assert plan[1]["session_id"] == "dead-with-draft" and plan[1]["attach"] is False


def test_a_closed_tab_without_draft_is_not_restored():
    """#3514: closed/stale tabs without an unsent draft stay closed."""
    assert plan_tab_restore([{"session_id": "marathon-A-rk", "label": "done", "draft": ""}], []) == []
    kept = plan_tab_restore([{"session_id": "marathon-A-rk", "label": "done", "draft": "x"}], [])
    assert len(kept) == 1 and kept[0]["attach"] is False and kept[0]["draft"] == "x"


def test_a_parked_session_carries_its_pending_consent_through():
    plan = plan_tab_restore([{"session_id": "s1"}],
                            [{"session_id": "s1", "pending_consent": True}])
    assert plan[0]["attach"] is True and plan[0]["pending_consent"] is True


def test_a_tab_that_never_ran_anything_restores_as_state_only():
    plan = plan_tab_restore([{"session_id": "", "label": "scratch", "draft": "wip"}], [])
    assert plan[0]["attach"] is False and plan[0]["label"] == "scratch"


def test_junk_records_are_ignored_not_trusted():
    assert plan_tab_restore(["not a dict", None, {"session_id": "ok", "draft": "x"}], [])[0]["session_id"] == "ok"
    assert len(plan_tab_restore(["junk"], [])) == 0


def test_live_session_ids_skips_blank_ids():
    assert live_session_ids([{"session_id": "a"}, {"session_id": ""}, {}]) == {"a"}


# ── session_indicator: the persistent truth ───────────────────────────────
def test_nothing_running_says_nothing():
    assert session_indicator([], "abc") == ""


def test_own_repo_live_is_reported():
    out = session_indicator([{"session_id": "marathon-u-rabc"}], "abc")
    assert "live" in out


def test_own_repo_parked_mentions_the_approval():
    out = session_indicator([{"session_id": "marathon-u-rabc", "pending_consent": True}], "abc")
    assert "approval" in out


def test_only_other_repos_live_is_counted_separately():
    out = session_indicator([{"session_id": "marathon-u-rzzz"},
                             {"session_id": "marathon-u-ryyy"}], "abc")
    assert "2" in out and "elsewhere" in out


# ── restore_tabs: the orchestration ───────────────────────────────────────
class _Slot:
    def __init__(self):
        self.label = ""
        self.label_pinned = False
        self.draft = ""
        self.draft_cursor = 0


class _Slots:
    def __init__(self):
        self.slots = []
    def add(self, s):
        self.slots.append(s)
        return len(self.slots) - 1


def _run(coro):
    return asyncio.run(coro)


def test_restore_skips_the_first_record_because_boot_already_made_that_tab(cache):
    from webbee.repl import restore_tabs
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-r1", label="one"),
                               tab_store.tab_record(session_id="marathon-u-r2", label="two")], "u")
    slots = _Slots()
    notes = []
    opened = _run(restore_tabs("/w", slots, lambda rec: _mk(), note=notes.append,
                               sessions_fn=lambda: _wrap([{"session_id": "marathon-u-r2"}]),
                               imperal_id="u"))
    assert opened == 1                       # only the SECOND record
    assert slots.slots[0].label == "two"
    assert "restored 1 tab(s)" in notes[0] and "running server-side" in notes[0]


def test_a_lone_remembered_tab_restores_nothing(cache):
    from webbee.repl import restore_tabs
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-r1")], "u")
    assert _run(restore_tabs("/w", _Slots(), lambda rec: _mk(), imperal_id="u")) == 0


def test_a_failing_tab_build_costs_one_tab_not_the_boot(cache):
    from webbee.repl import restore_tabs
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-r1"),
                               tab_store.tab_record(session_id="marathon-u-r2", label="boom", draft="a"),
                               tab_store.tab_record(session_id="marathon-u-r3", label="fine", draft="b")], "u")
    slots = _Slots()

    async def _make(rec):
        if rec.get("label") == "boom":
            raise RuntimeError("agent build failed")
        return _Slot()
    opened = _run(restore_tabs("/w", slots, _make, imperal_id="u"))
    assert opened == 1 and slots.slots[0].label == "fine"


def test_a_gateway_that_cannot_list_sessions_still_restores_state(cache):
    from webbee.repl import restore_tabs
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-r1"),
                               tab_store.tab_record(session_id="marathon-u-r2", label="two", draft="wip")], "u")
    slots, notes = _Slots(), []

    async def _boom():
        raise OSError("gateway unreachable")
    opened = _run(restore_tabs("/w", slots, lambda rec: _mk(), sessions_fn=_boom,
                               note=notes.append, imperal_id="u"))
    assert opened == 1
    assert "finished" in notes[0]        # honest: nothing confirmed running


def test_the_remembered_draft_comes_back(cache):
    from webbee.repl import restore_tabs
    tab_store.save_tabs("/w", [tab_store.tab_record(session_id="marathon-u-r1"),
                               tab_store.tab_record(session_id="marathon-u-r2", draft="unsent idea")], "u")
    slots = _Slots()
    _run(restore_tabs("/w", slots, lambda rec: _mk(), imperal_id="u"))
    assert slots.slots[0].draft == "unsent idea"
    assert slots.slots[0].draft_cursor == len("unsent idea")


async def _mk():
    return _Slot()


async def _wrap(v):
    return v


# ── snapshot_tabs: what gets remembered ───────────────────────────────────
def test_snapshot_skips_home_and_reads_the_session_id_off_the_agent():
    from webbee.repl import snapshot_tabs

    class _Agent:
        session_id = "marathon-u-rabc"

    class _S:
        def __init__(self, kind, label):
            self.kind, self.label = kind, label
            self.agent = _Agent()
            self.mode, self.workspace, self.draft = "plan", "/w", ""

    class _M:
        slots = [_S("home", "Home"), _S("session", "webbee")]
    got = snapshot_tabs(_M())
    assert len(got) == 1 and got[0]["label"] == "webbee"
    assert got[0]["session_id"] == "marathon-u-rabc"


def test_snapshot_tolerates_a_half_built_slot_during_shutdown():
    from webbee.repl import snapshot_tabs

    class _Bare:
        pass

    class _M:
        slots = [_Bare()]
    got = snapshot_tabs(_M())          # must not raise
    assert len(got) == 1 and got[0]["session_id"] == ""
