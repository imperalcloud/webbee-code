"""Spec v1 §P (kernel P-b4): an open plan item says what it still needs; without the kernel's fields, nothing."""
from webbee.proof_note import NOTE_CHARS, proof_note
from webbee.todo_panel import todo_fragments


def _text(frags):
    return "".join(f[1] for f in frags)


LEVEL = {"have": 1, "need": 3, "words": "level now L1 read, needs L3 checked"}


def test_no_kernel_fields_no_note_and_the_panel_is_unchanged():
    plain = [{"content": "write the test", "status": "in_progress"}]
    assert proof_note(plain[0]) == ""
    assert _text(todo_fragments(plain)) == _text(todo_fragments([dict(plain[0])]))
    assert " · " not in _text(todo_fragments(plain))


def test_the_note_is_the_answer_then_the_wait_then_the_level_needed():
    assert proof_note({"content": "a", "status": "pending", "level": LEVEL}) == LEVEL["words"]
    assert proof_note({"content": "a", "status": "pending", "waits_for": "the owner's go", "level": LEVEL}) \
        == "waits for: the owner's go"
    assert proof_note({"content": "a", "status": "pending", "answered": "yes, ship it", "level": LEVEL}) \
        == "answered: yes, ship it"


def test_a_level_already_met_or_a_done_item_has_no_note():
    assert proof_note({"content": "a", "status": "in_progress", "level": {"have": 3, "need": 3, "words": "x"}}) == ""
    assert proof_note({"content": "a", "status": "completed", "level": LEVEL}) == ""
    assert proof_note({"content": "a", "status": "pending", "level": {"have": "?", "need": 2}}) == ""


def test_a_long_answer_is_cut_to_one_line():
    note = proof_note({"content": "a", "status": "pending", "answered": "word " * 100})
    assert len(note) <= NOTE_CHARS and note.endswith("…") and "\n" not in note


def test_the_docked_panel_shows_the_note_after_the_item():
    out = _text(todo_fragments([{"content": "run the suite", "status": "in_progress", "level": LEVEL}]))
    assert "run the suite · level now L1 read, needs L3 checked" in out


def test_waiting_on_deps_shows_after_numbers_and_yields_to_answer_or_wait():
    assert proof_note({"content": "deploy", "status": "pending", "waiting_on_deps": [2, 3], "level": LEVEL}) \
        == "after #2, #3"
    assert proof_note({"content": "deploy", "status": "pending", "waiting_on_deps": [2, 3],
                       "waits_for": "owner go", "level": LEVEL}) == "waits for: owner go"
    assert proof_note({"content": "deploy", "status": "pending", "waiting_on_deps": [2, 3],
                       "answered": "ship it", "level": LEVEL}) == "answered: ship it"
    assert proof_note({"content": "deploy", "status": "completed", "waiting_on_deps": [2, 3]}) == ""
    assert proof_note({"content": "deploy", "status": "pending", "waiting_on_deps": []}) == ""
    assert proof_note({"content": "deploy", "status": "pending", "depends_on": [2]}) == ""
    out = _text(todo_fragments([{"content": "deploy", "status": "pending", "waiting_on_deps": [2, 3]}]))
    assert "deploy · after #2, #3" in out
