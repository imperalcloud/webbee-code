"""Decision v1 events are shown in the terminal, never decided there."""
from webbee.frames import DECISION_TYPES, _foreign_note, decision_note


def test_pending_names_the_request_and_where_to_approve():
    n = decision_note({"type": "decision.pending", "title": "git push  to" + chr(10) + "main"}, lang="en")
    assert "git push to main" in n
    assert "phone" in n and "panel" in n


def test_pending_in_russian():
    n = decision_note({"type": "decision.pending", "tool": "deploy"}, lang="ru")
    assert n.startswith("Ждёт твоего решения: deploy")


def test_resolved_shows_status():
    assert decision_note({"type": "decision.resolved", "title": "x", "status": "approved"},
                         lang="en") == "Decision approved: x"


def test_other_frames_and_empty_title():
    assert decision_note({"type": "final"}) == ""
    assert "?" in decision_note({"type": "decision.pending"}, lang="en")


def test_foreign_decision_frame_is_display_only_text():
    assert set(DECISION_TYPES) == {"decision.pending", "decision.resolved"}
    assert _foreign_note({"type": "decision.resolved", "title": "x", "status": "rejected"})
