"""Proof labels under an answer (frame pipeline spec v1, step 4; kernel contract K2).

A client that names the capability ``proof_labels`` gets ``final.proof``: the closing line the kernel wrote for the
answer (``L3 checked 2 · L1 read 1 · unchecked 1``), the counts per level and the labels it found wrong. The proof mode
the answer was checked under rides ``final.proof_mode`` and, while the turn runs, the ``proof_mode`` frame (set or
raised by the Guide, only upwards inside a turn). A client that names ``late_final`` may get a late answer back
through its idle inbox as an item of kind ``answered`` -- it is shown as a correction, never run as a new task.

Everything here is pure: the session stores, the renderer draws, the headless run prints.
"""
from __future__ import annotations

CAPABILITIES = ("proof_labels", "late_final")
LATE_FINAL_CAP = "late_final"
WRONG_SHOWN = 3            # owner-facing: at most three wrong labels, the rest as "+N" (the kernel sends at most 10)
MODES = ("fast", "normal", "strict")


def parse_proof(raw) -> dict | None:
    """``final.proof`` normalized, or None when the kernel sent none (an older kernel, or no capability)."""
    if not isinstance(raw, dict):
        return None
    line = str(raw.get("line") or "").strip()
    raw_counts = raw.get("counts")
    counts = raw_counts if isinstance(raw_counts, dict) else {}
    wrong = []
    for w in raw.get("wrong") or []:
        if not isinstance(w, dict):
            continue
        claim = " ".join(str(w.get("claim") or "").split())
        if not claim:
            continue
        wrong.append({"label": str(w.get("label") or "").strip(), "claim": claim,
                      "why": " ".join(str(w.get("why") or "").split())})
    if not line and not wrong:
        return None
    return {"line": line, "counts": {str(k): v for k, v in counts.items()}, "wrong": wrong}


def parse_mode(raw) -> str:
    """A proof mode the client knows, else "" (never guessed)."""
    m = str(raw or "").strip().lower()
    return m if m in MODES else ""


def proof_lines(proof: dict | None, *, mode: str = "") -> list[str]:
    """The quiet lines under an answer: the closing line (with the mode when it is not the plain one), then one line
    per wrong label, at most ``WRONG_SHOWN`` and "+N" for the rest."""
    if not proof:
        return []
    mode = parse_mode(mode)
    head = proof.get("line") or ""
    lines = []
    if head:
        lines.append(f"proof ({mode}): {head}" if mode and mode != "normal" else f"proof: {head}")
    wrong = proof.get("wrong") or []
    for w in wrong[:WRONG_SHOWN]:
        why = f" -- {w['why']}" if w.get("why") else ""
        label = f"[{w['label']}] " if w.get("label") else ""
        lines.append(f"  ✗ {label}{w['claim']}{why}")
    if len(wrong) > WRONG_SHOWN:
        lines.append(f"  +{len(wrong) - WRONG_SHOWN}")
    return lines


def headless_line(proof: dict | None) -> str:
    """The one plain line a headless run prints after ``end:`` ("" when there is no proof)."""
    return f"proof: {proof['line']}" if proof and proof.get("line") else ""


_SHOWN_LATE: set[str] = set()      # "final.<stream entry id>" already drawn in this process (stream or inbox)


def late_iid(frame) -> str:
    """The inbox id of a late final read from the stream ("final.<its SSE id>"), "" when it is not a late one."""
    if isinstance(frame, dict) and frame.get("late") and frame.get("_sse_id"):
        return f"final.{frame['_sse_id']}"
    return ""


def first_showing(iid: str) -> bool:
    """True the first time a late answer ``iid`` is drawn in this process; the same final read again -- from the
    stream after the inbox, or the inbox after the stream -- is not drawn twice."""
    if not iid:
        return True
    if iid in _SHOWN_LATE:
        return False
    _SHOWN_LATE.add(iid)
    return True


def is_late_answer(item) -> bool:
    """A pending-steer item that is a late answer of an earlier turn (never a task to run)."""
    return isinstance(item, dict) and str(item.get("kind") or "") == "answered"
