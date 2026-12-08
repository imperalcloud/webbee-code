"""What an open plan item still needs, as the kernel says it (spec v1 §P, P-b4).

The kernel adds three optional fields to an item of the `todo` frame, only while its plan closure by proof is on:
``level`` {have, need, words}, ``waits_for`` (a blocked item not answered yet) and ``answered`` (the person's answer
to a blocked item). Without them an item has no note and renders as before.
"""
from __future__ import annotations

NOTE_CHARS = 120     # the note follows the item on one line; the kernel cuts an answer at 300


def _dep_nums(raw) -> list[int]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[int] = []
    for x in raw:
        if isinstance(x, bool):
            continue
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in out:
            out.append(n)
    return out


def proof_note(item) -> str:
    """PURE. The note for one todo item: its answer, what it waits for, its open dependencies, or the level it still
    needs; "" when the kernel sent none, or the item is done. A row the sink already reduced carries the note as
    ``proof_note``."""
    if not isinstance(item, dict) or str(item.get("status") or "") in ("completed", "cancelled"):
        return ""
    if isinstance(item.get("proof_note"), str):
        return item["proof_note"]
    note = ""
    answered = str(item.get("answered") or "").strip()
    waits = str(item.get("waits_for") or "").strip()
    deps = _dep_nums(item.get("waiting_on_deps"))
    level = item.get("level") if isinstance(item.get("level"), dict) else {}
    if answered:
        note = f"answered: {answered}"
    elif waits:
        note = f"waits for: {waits}"
    elif deps:
        note = "after " + ", ".join(f"#{n}" for n in deps)
    elif level:
        try:
            short = int(level.get("need") or 0) > int(level.get("have") or 0)
        except (TypeError, ValueError):
            short = False
        if short:
            note = str(level.get("words") or "").strip()
    note = " ".join(note.split())
    return note if len(note) <= NOTE_CHARS else note[:NOTE_CHARS - 1].rstrip() + "…"
