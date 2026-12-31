"""Tandem room client and UI helpers for Webbee terminal footer & /room.

Security invariant (team-work-spec-v2 §12.13.1):
    Room mutations (open / join / leave / order) may ONLY be invoked from direct
    human UI handlers (clicking the footer room chip / modal buttons or typing
    the `/room` slash command). Nothing here is ever exposed as a model tool.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from webbee.i18n import t

ROOM_ROLES: tuple[str, ...] = ("master", "leads", "checks", "helps")

_ROOM_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_ALLOWED_ACT_FIELDS = ("name", "goal", "board", "session", "role", "order")
_CYRILLIC_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "є": "ye", "і": "i", "ї": "yi", "ґ": "g",
}


class RoomError(RuntimeError):
    """Error raised when a gateway room call fails."""

    def __init__(self, message: str, *, status_code: int = 0, detail: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


@dataclass
class RoomState:
    """In-memory snapshot of rooms for one session slot (no disk persistence; truth is in the kernel)."""

    session_id: str = ""
    available: bool | None = None   # None = not loaded yet; True = ok; False = gateway unreachable
    version: int = 0
    in_rooms: list[dict] = field(default_factory=list)   # [{room, name, role, reports_to}]
    rooms: list[dict] = field(default_factory=list)      # [{id, name, goal, board, members, order}]
    error: str = ""


def role_label(role: str, *, lang: str | None = None) -> str:
    """Human-readable label for a tandem role."""
    r = str(role or "").strip().lower()
    if r in ROOM_ROLES:
        return t(f"room_role_{r}", lang=lang)
    return r or "?"


def sanitize_room_id(name: str) -> str:
    """Derive a valid room id (lowercase ASCII letters, digits, hyphens, up to 40 chars).

    Transliterates Cyrillic and strips Latin diacritics so non-ASCII room names
    produce clean, deterministic room IDs instead of an empty slug.
    """
    raw = str(name or "").strip().lower()
    translit = "".join(_CYRILLIC_MAP.get(ch, ch) for ch in raw)
    normalized = unicodedata.normalize("NFKD", translit).encode("ascii", "ignore").decode("ascii")
    slug = _ROOM_SLUG_RE.sub("-", normalized).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:40].strip("-")


def resolve_room_id(rooms: list[dict] | None, ident: str) -> str:
    """Resolve user input (room id, room name, or slug) against known rooms."""
    raw = str(ident or "").strip()
    if not raw:
        return ""
    items = [r for r in (rooms or []) if isinstance(r, dict)]
    for r in items:
        if str(r.get("id") or "") == raw:
            return raw
    low = raw.lower()
    for r in items:
        rid = str(r.get("id") or "")
        if rid.lower() == low:
            return rid
    for r in items:
        rname = str(r.get("name") or "").strip().lower()
        if rname and rname == low:
            return str(r.get("id") or raw)
    slug = sanitize_room_id(raw)
    if slug:
        for r in items:
            rid = str(r.get("id") or "")
            if rid.lower() == slug:
                return rid
    return slug or raw


def format_room_chip(state: RoomState | None, *, lang: str | None = None) -> tuple[str, str]:
    """Return ``(text, kind)`` for the footer room button.

    ``kind`` is one of: ``'unavailable'``, ``'none'``, ``'active'``.
    """
    if state is None or state.available is None:
        return t("room_none", lang=lang), "none"
    if state.available is False:
        return t("room_unavailable", lang=lang), "unavailable"
    in_rooms = list(state.in_rooms or [])
    if not in_rooms:
        return t("room_none", lang=lang), "none"
    first = in_rooms[0]
    room_name = str(first.get("name") or first.get("room") or "?").strip()
    role_word = role_label(str(first.get("role") or ""), lang=lang)
    base = f"{room_name} · {role_word}" if role_word else room_name
    if len(in_rooms) > 1:
        return f"{base} +{len(in_rooms) - 1}", "active"
    return base, "active"


def _extract_error_message(resp) -> tuple[str, Any]:
    """Extract clean human-facing error detail from a gateway HTTP response."""
    detail: Any = None
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, str) and detail.strip():
                return detail.strip(), detail
            if isinstance(detail, dict):
                msg = detail.get("message") or detail.get("error")
                if msg:
                    return str(msg), detail
            err = data.get("error")
            if err:
                return str(err), detail
    except Exception:
        pass
    code = getattr(resp, "status_code", 0)
    if code == 502:
        return "kernel did not respond (502)", detail
    if code == 403:
        return "a role is given with the user's own sign-in only (403)", detail
    return f"HTTP {code}", detail


async def fetch_rooms(cfg, token_provider, *, client=None) -> dict:
    """GET /v1/agents/rooms -> ``{ok, version, rooms}``."""
    from webbee.http import bearer_headers, make_client

    token = await token_provider()
    headers = bearer_headers(token)
    own = client is None
    c = make_client(cfg, timeout=15) if own else client
    try:
        resp = await c.get("/v1/agents/rooms", headers=headers)
        if resp.status_code != 200:
            msg, detail = _extract_error_message(resp)
            raise RoomError(msg, status_code=resp.status_code, detail=detail)
        data = resp.json() or {}
        return {
            "ok": bool(data.get("ok", True)),
            "version": int(data.get("version") or 0),
            "rooms": list(data.get("rooms") or []),
        }
    except RoomError:
        raise
    except Exception as exc:
        raise RoomError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if own:
            await c.aclose()


async def fetch_session_rooms(cfg, token_provider, session_id: str, *, client=None) -> dict:
    """GET /v1/agents/rooms/of/{session_id} -> ``{ok, version, in}``."""
    from webbee.http import bearer_headers, make_client

    sid = str(session_id or "").strip()
    if not sid:
        return {"ok": True, "version": 0, "in": []}
    token = await token_provider()
    headers = bearer_headers(token)
    own = client is None
    c = make_client(cfg, timeout=15) if own else client
    try:
        resp = await c.get(f"/v1/agents/rooms/of/{sid}", headers=headers)
        if resp.status_code != 200:
            msg, detail = _extract_error_message(resp)
            raise RoomError(msg, status_code=resp.status_code, detail=detail)
        data = resp.json() or {}
        return {
            "ok": bool(data.get("ok", True)),
            "version": int(data.get("version") or 0),
            "in": list(data.get("in") or []),
        }
    except RoomError:
        raise
    except Exception as exc:
        raise RoomError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if own:
            await c.aclose()


async def act_room(
    cfg,
    token_provider,
    *,
    op: str,
    room: str,
    version: int,
    client=None,
    **fields,
) -> dict:
    """POST /v1/agents/rooms/act with strict allowed payload fields.

    Returns ``{ok, version, rooms}`` on 200, or raises ``RoomError`` (with
    ``status_code=409`` and ``detail={'conflict': True, 'version', 'rooms'}``
    on version conflict, or ``status_code=422`` with exact kernel detail).
    """
    from webbee.http import bearer_headers, make_client

    body: dict[str, Any] = {"op": op, "room": room, "version": int(version)}
    for k in _ALLOWED_ACT_FIELDS:
        v = fields.get(k)
        if v is not None:
            body[k] = v

    token = await token_provider()
    headers = bearer_headers(token)
    own = client is None
    c = make_client(cfg, timeout=15) if own else client
    try:
        resp = await c.post("/v1/agents/rooms/act", json=body, headers=headers)
        if resp.status_code == 200:
            data = resp.json() or {}
            return {
                "ok": bool(data.get("ok", True)),
                "version": int(data.get("version") or 0),
                "rooms": list(data.get("rooms") or []),
            }
        msg, detail = _extract_error_message(resp)
        raise RoomError(msg, status_code=resp.status_code, detail=detail)
    except RoomError:
        raise
    except Exception as exc:
        raise RoomError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if own:
            await c.aclose()


async def act_room_with_retry(
    cfg,
    token_provider,
    *,
    op: str,
    room: str,
    version: int,
    client=None,
    **fields,
) -> dict:
    """Execute ``act_room``, refreshing version once on 409 conflict."""
    try:
        return await act_room(
            cfg, token_provider, op=op, room=room, version=version, client=client, **fields
        )
    except RoomError as exc:
        if exc.status_code != 409:
            raise
        fresh = await fetch_rooms(cfg, token_provider, client=client)
        return await act_room(
            cfg,
            token_provider,
            op=op,
            room=room,
            version=int(fresh.get("version") or 0),
            client=client,
            **fields,
        )


async def refresh_room_state(
    cfg,
    token_provider,
    session_id: str,
    state: RoomState | None = None,
    *,
    client=None,
) -> RoomState:
    """Load both ``/v1/agents/rooms`` and ``/v1/agents/rooms/of/{session_id}`` into ``RoomState``."""
    target = state if state is not None else RoomState()
    if session_id:
        target.session_id = session_id
    sid = target.session_id
    try:
        all_rooms = await fetch_rooms(cfg, token_provider, client=client)
        of_sess = await fetch_session_rooms(cfg, token_provider, sid, client=client)
        target.available = True
        target.version = int(of_sess.get("version") or all_rooms.get("version") or 0)
        target.rooms = list(all_rooms.get("rooms") or [])
        target.in_rooms = list(of_sess.get("in") or [])
        target.error = ""
    except RoomError as exc:
        target.available = False
        target.error = str(exc)
    except Exception as exc:
        target.available = False
        target.error = f"{type(exc).__name__}: {exc}"
    return target
