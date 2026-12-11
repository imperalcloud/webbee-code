"""Autopilot approves only what the kernel left to it; a human-only confirm still asks the person."""
import asyncio

import pytest

from webbee.consent import handle_confirm_request, needs_human


@pytest.mark.parametrize("extra", [
    {"confirm_code": "AB12CD"}, {"level": 2}, {"level": "3"}, {"level": "x"},
    {"requires_human": True}, {"force_prompt": True}, {"proof_mode": "STRICT"},
])
def test_needs_human(extra):
    assert needs_human({"req_id": "r", "app_id": "a", "tool": "t", **extra})


@pytest.mark.parametrize("extra", [{}, {"level": 1}, {"confirm_code": "  "}, {"requires_human": "yes"}])
def test_left_to_autopilot(extra):
    assert not needs_human({"req_id": "r", "app_id": "a", "tool": "t", **extra})


def _run(frame, mode, reply="да"):
    asked = []

    async def ask(app_id, tool, args):
        asked.append(tool)
        return reply

    return asyncio.run(handle_confirm_request(frame, mode, ask)), asked


def test_autopilot_still_approves_plain_requests():
    out, asked = _run({"req_id": "r1", "app_id": "a", "tool": "send"}, "autopilot")
    assert out == {"req_id": "r1", "result": {"approved": True}} and asked == []


def test_autopilot_asks_the_person_for_a_confirm_code():
    out, asked = _run({"req_id": "r2", "app_id": "a", "tool": "drop", "confirm_code": "Q7"}, "autopilot")
    assert out == {"req_id": "r2", "result": {"consent_reply": "да"}} and asked == ["drop"]


def test_plan_mode_still_declines_and_read_verbs_still_pass():
    out, _ = _run({"req_id": "r3", "app_id": "a", "tool": "drop", "level": 3}, "plan")
    assert out["result"] == {"approved": False, "reason": "plan_mode"}
    out, asked = _run({"req_id": "r4", "tool": "intel_sync_local", "level": 3}, "autopilot")
    assert out["result"] == {"approved": True} and asked == []
