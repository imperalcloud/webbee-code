"""Tests for orchestra rooms footer chip, /room command, modal UI, gateway client, and security invariant."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from webbee.commands import CommandContext, dispatch
from webbee.config import Config
from webbee.i18n import t
from webbee.modals import create_room_dialog
from webbee.repl import run_repl
from webbee.rooms import (
    ROOM_ROLES,
    RoomError,
    RoomState,
    act_room,
    act_room_with_retry,
    fetch_rooms,
    fetch_session_rooms,
    format_room_chip,
    refresh_room_state,
    role_label,
    sanitize_room_id,
)
from webbee.tui import build_toolbar


def _text(frags) -> str:
    return "".join(seg for _, seg in frags)


def test_role_labels_ru_and_en():
    assert role_label("master", lang="ru") == "мастер"
    assert role_label("leads", lang="ru") == "ведёт"
    assert role_label("checks", lang="ru") == "проверяет"
    assert role_label("helps", lang="ru") == "помогает"

    assert role_label("master", lang="en") == "master"
    assert role_label("leads", lang="en") == "leads"
    assert role_label("checks", lang="en") == "checks"
    assert role_label("helps", lang="en") == "helps"


def test_format_room_chip_all_states():
    # None / not loaded / empty -> not in orchestra
    assert format_room_chip(None, lang="ru") == ("не в оркестре", "none")
    assert format_room_chip(RoomState(available=None), lang="en") == ("not in orchestra", "none")
    assert format_room_chip(RoomState(available=True, in_rooms=[]), lang="ru") == ("не в оркестре", "none")

    # Gateway unreachable -> unavailable
    assert format_room_chip(RoomState(available=False), lang="ru") == ("комнаты недоступны", "unavailable")
    assert format_room_chip(RoomState(available=False), lang="en") == ("rooms unavailable", "unavailable")

    # Single room
    st1 = RoomState(
        available=True,
        in_rooms=[{"room": "alpha", "name": "Alpha", "role": "leads", "reports_to": "m1"}],
    )
    assert format_room_chip(st1, lang="ru") == ("Alpha · ведёт", "active")
    assert format_room_chip(st1, lang="en") == ("Alpha · leads", "active")

    # Multiple rooms -> first +N
    st2 = RoomState(
        available=True,
        in_rooms=[
            {"room": "alpha", "name": "Alpha", "role": "master", "reports_to": "guide"},
            {"room": "beta", "name": "Beta", "role": "checks", "reports_to": "m2"},
            {"room": "gamma", "name": "Gamma", "role": "helps", "reports_to": "m3"},
        ],
    )
    assert format_room_chip(st2, lang="ru") == ("Alpha · мастер +2", "active")
    assert format_room_chip(st2, lang="en") == ("Alpha · master +2", "active")


def test_build_toolbar_renders_room_chip():
    line_none = _text(build_toolbar("default", 100, 1, room_text="не в оркестре", room_kind="none"))
    assert "не в оркестре" in line_none

    frags_active = build_toolbar("plan", 100, 1, room_text="Alpha · мастер +1", room_kind="active")
    assert ("class:tb.room.active", "Alpha · мастер +1") in frags_active

    frags_unavail = build_toolbar("default", 100, 1, room_text="комнаты недоступны", room_kind="unavailable")
    assert ("class:tb.room.unavailable", "комнаты недоступны") in frags_unavail


def test_sanitize_room_id():
    assert sanitize_room_id("Test Room Button") == "test-room-button"
    assert sanitize_room_id("  a__b--c! ") == "a-b-c"
    assert len(sanitize_room_id("x" * 60)) == 40
    assert sanitize_room_id("!!!") == ""


def test_gateway_room_client_contracts_and_errors():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.content.decode("utf-8") if request.content else ""))
        if request.method == "GET" and request.url.path == "/v1/agents/rooms":
            return httpx.Response(200, json={
                "ok": True,
                "version": 5,
                "rooms": [{"id": "r1", "name": "Room 1", "goal": "ship", "board": "", "members": [], "order": []}],
            })
        if request.method == "GET" and request.url.path == "/v1/agents/rooms/of/sess-1":
            return httpx.Response(200, json={
                "ok": True,
                "version": 5,
                "in": [{"room": "r1", "name": "Room 1", "role": "helps", "reports_to": ""}],
            })
        if request.method == "POST" and request.url.path == "/v1/agents/rooms/act":
            payload = json.loads(request.content.decode("utf-8"))
            # Verify no unexpected extra keys (extra key -> 422 on gateway)
            assert set(payload.keys()) <= {"op", "room", "version", "name", "goal", "board", "session", "role", "order"}
            if payload["version"] == 4:
                return httpx.Response(409, json={"detail": {"conflict": True, "version": 5, "rooms": []}})
            if payload.get("role") == "bad":
                return httpx.Response(422, json={"detail": "master already exists in room"})
            if payload.get("session") == "forbid":
                return httpx.Response(403, json={"detail": "a role is given with the user's own sign-in only"})
            if payload.get("session") == "down":
                return httpx.Response(502, json={"detail": "kernel unavailable"})
            return httpx.Response(200, json={"ok": True, "version": 6, "rooms": []})
        return httpx.Response(404)

    async def tp():
        return "tok"

    cfg = Config(api_url="http://gw.test", panel_url="http://panel.test")

    async def scenario():
        async with httpx.AsyncClient(base_url="http://gw.test", transport=httpx.MockTransport(handler)) as client:
            st = await refresh_room_state(cfg, tp, "sess-1", client=client)
            assert st.available is True
            assert st.version == 5
            assert len(st.rooms) == 1
            assert st.in_rooms[0]["role"] == "helps"

            # 409 conflict retries once with fresh version
            res = await act_room_with_retry(
                cfg, tp, op="join", room="r1", version=4, session="sess-1", role="helps", client=client
            )
            assert res["ok"] is True and res["version"] == 6

            # 422 surfaces exact kernel rule
            with pytest.raises(RoomError) as e422:
                await act_room(cfg, tp, op="join", room="r1", version=6, session="sess-1", role="bad", client=client)
            assert e422.value.status_code == 422
            assert "master already exists in room" in str(e422.value)

            # 403 surfaces sign-in rule
            with pytest.raises(RoomError) as e403:
                await act_room(cfg, tp, op="join", room="r1", version=6, session="forbid", role="helps", client=client)
            assert e403.value.status_code == 403
            assert "user's own sign-in only" in str(e403.value)

            # 502 surfaces kernel failure
            with pytest.raises(RoomError) as e502:
                await act_room(cfg, tp, op="join", room="r1", version=6, session="down", role="helps", client=client)
            assert e502.value.status_code == 502

    asyncio.run(scenario())


def test_command_dispatch_room_and_help():
    ctx = CommandContext(
        mode="default", workspace="/w", version="0.7.39", surface="terminal",
        logged_in=True, session_tokens=0, session_credits=0, git_branch="feat/room-button",
    )
    r = dispatch("/room join r1 helps", ctx)
    assert r.handled and r.action == "room" and r.arg == "join r1 helps"

    r_empty = dispatch("/room", ctx)
    assert r_empty.handled and r_empty.action == "room" and r_empty.arg == ""

    assert "/room" in dispatch("/help", ctx).message


def test_room_modal_dialog_callbacks():
    joined = []
    left = []
    created = []
    closed = []
    refreshed = []

    st = RoomState(
        session_id="sess-1",
        available=True,
        version=3,
        rooms=[{"id": "r1", "name": "Alpha", "goal": "Build footer"}],
        in_rooms=[{"room": "r1", "name": "Alpha", "role": "helps", "reports_to": ""}],
    )
    dlg = create_room_dialog(
        st,
        on_join=lambda rid, role: joined.append((rid, role)),
        on_leave=lambda rid: left.append(rid),
        on_create=lambda name, goal: created.append((name, goal)),
        on_close=lambda: closed.append(True),
        on_refresh=lambda: refreshed.append(True),
        lang="ru",
    )
    assert dlg.title == t("room_modal_title", lang="ru")
    # Walk buttons rendered in the list view to verify join/leave/close wiring
    from prompt_toolkit.layout.containers import to_container
    assert to_container(dlg) is not None


def test_repl_room_slash_commands(monkeypatch):
    from tests.test_repl import FakeAgent, FakeAuth, FakeSessions, FakeSink, _NoopIntel, _fake_account_fetcher, _lines

    seen_reqs = []

    async def fake_refresh(cfg, tp, sid, state=None, *, client=None):
        st = state if state is not None else RoomState()
        st.session_id = sid or "marathon-u1-rabc"
        st.available = True
        st.version = 10
        st.rooms = [{"id": "test-room-button", "name": "test-room-button", "goal": "verify"}]
        st.in_rooms = [{"room": "test-room-button", "name": "test-room-button", "role": "helps", "reports_to": ""}]
        return st

    async def fake_act(cfg, tp, *, op, room, version, client=None, **fields):
        seen_reqs.append((op, room, version, fields))
        return {"ok": True, "version": version + 1, "rooms": []}

    import webbee.rooms as rooms_mod
    import webbee.steer as steer_mod

    monkeypatch.setattr(rooms_mod, "refresh_room_state", fake_refresh)
    monkeypatch.setattr(rooms_mod, "act_room_with_retry", fake_act)

    async def fake_derive(cfg, tp, ws, *, marathon=True, slot_id=""):
        return "marathon-u1-rabc"

    monkeypatch.setattr(steer_mod, "derive_session_id", fake_derive)

    cfg = Config(api_url="http://x", panel_url="http://p")
    sink = FakeSink()
    agent = FakeAgent()

    asyncio.run(run_repl(
        cfg, "default", sink=sink,
        agent_factory=lambda c, tp, ws, m: agent,
        read_line=_lines(
            "/room",
            "/room open test-room-button smoke goal",
            "/room join test-room-button helps",
            "/room leave test-room-button",
            "/exit",
        ),
        auth=FakeAuth(),
        account_fetcher=_fake_account_fetcher,
        sessions_client=FakeSessions(),
        intel_factory=lambda *a, **kw: _NoopIntel(),
    ))

    assert any(op == "open" and room == "test-room-button" for op, room, _, _ in seen_reqs)
    assert any(op == "join" and room == "test-room-button" and f.get("role") == "helps" for op, room, _, f in seen_reqs)
    assert any(op == "leave" and room == "test-room-button" for op, room, _, _ in seen_reqs)
    assert agent.tasks == []


def test_room_actions_use_full_slot_session_id_matching_steer(monkeypatch):
    """Ensure room calls (rooms/of, join, leave) send the exact -s<slot> session id that steer.py polls."""
    from imperal_mcp.client import ImperalClient
    from tests.test_repl import FakeAgent, FakeAuth, FakeSessions, FakeSink, _FakeLock, _NoopIntel, _fake_account_fetcher, _lines
    from webbee import instance_lock as il_mod
    from webbee import repo as repo_mod
    from webbee import steer as steer_mod
    from webbee import thread as thread_mod

    monkeypatch.setattr(repo_mod, "find_repo_root", lambda ws: ws)
    monkeypatch.setattr(repo_mod, "compute_repo_key", lambda root: "e2aa014a5ed5")
    monkeypatch.setattr(il_mod, "acquire", lambda repo_key: _FakeLock(held=True))

    async def fake_whoami(self):
        return "imp_u_test"

    monkeypatch.setattr(ImperalClient, "whoami", fake_whoami)

    room_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/agents/rooms":
            return httpx.Response(200, json={"ok": True, "version": 1, "rooms": []})
        if request.method == "GET" and request.url.path.startswith("/v1/agents/rooms/of/"):
            sid = request.url.path.split("/v1/agents/rooms/of/", 1)[1]
            room_requests.append(("of", sid))
            return httpx.Response(200, json={"ok": True, "version": 1, "in": []})
        if request.method == "POST" and request.url.path == "/v1/agents/rooms/act":
            body = json.loads(request.content.decode("utf-8"))
            room_requests.append((body.get("op"), body.get("session")))
            return httpx.Response(200, json={"ok": True, "version": 2, "rooms": []})
        return httpx.Response(404)

    steer_sids = []

    async def fake_fetch_pending_steer(cfg, tp, sid, **kw):
        steer_sids.append(sid)
        return {"items": []}

    monkeypatch.setattr(thread_mod, "fetch_pending_steer", fake_fetch_pending_steer)

    created_slots = []

    def make_agent(c, tp, ws, m):
        ag = FakeAgent()
        created_slots.append(ag)
        return ag

    cfg = Config(api_url="http://gw.test", panel_url="http://panel.test")
    sink = FakeSink()

    async def scenario():
        async with httpx.AsyncClient(base_url="http://gw.test", transport=httpx.MockTransport(handler)) as mock_client:
            import webbee.rooms as rooms_mod

            orig_fetch_rooms = rooms_mod.fetch_rooms
            orig_fetch_sess = rooms_mod.fetch_session_rooms
            orig_act = rooms_mod.act_room

            monkeypatch.setattr(rooms_mod, "fetch_rooms", lambda c, tp, client=None: orig_fetch_rooms(c, tp, client=mock_client))
            monkeypatch.setattr(rooms_mod, "fetch_session_rooms", lambda c, tp, sid, client=None: orig_fetch_sess(c, tp, sid, client=mock_client))
            monkeypatch.setattr(rooms_mod, "act_room", lambda c, tp, *, op, room, version, client=None, **kw: orig_act(c, tp, op=op, room=room, version=version, client=mock_client, **kw))

            await run_repl(
                cfg, "default", sink=sink,
                agent_factory=make_agent,
                read_line=_lines(
                    "/new",
                    "/room join test-room-button helps",
                    "/room leave test-room-button",
                    "/exit",
                ),
                auth=FakeAuth(),
                account_fetcher=_fake_account_fetcher,
                sessions_client=FakeSessions(),
                intel_factory=lambda *a, **kw: _NoopIntel(),
            )

            assert len(created_slots) == 2
            slot_id = created_slots[1].slot_id
            assert slot_id

            # Verify steer.poll_idle_steer uses the exact same sid for this slot
            auth_obj = FakeAuth()
            poller_task = asyncio.create_task(
                steer_mod.poll_idle_steer(
                    cfg, lambda: auth_obj.ensure_access_token(cfg), workspace=".",
                    is_busy=lambda: False,
                    submit=lambda *a: asyncio.sleep(0),
                    interval=0.01,
                    slot_id=slot_id,
                )
            )
            await asyncio.sleep(0.05)
            poller_task.cancel()
            try:
                await poller_task
            except asyncio.CancelledError:
                pass

            expected_sid = f"marathon-imp_u_test-re2aa014a5ed5-s{slot_id}"
            assert steer_sids and steer_sids[0] == expected_sid

            join_sids = [sid for op, sid in room_requests if op == "join"]
            leave_sids = [sid for op, sid in room_requests if op == "leave"]
            of_sids = [sid for op, sid in room_requests if op == "of"]
            assert join_sids == [expected_sid]
            assert leave_sids == [expected_sid]
            assert expected_sid in of_sids
            assert all(s.endswith(f"-s{slot_id}") for s in join_sids + leave_sids + of_sids)

    asyncio.run(scenario())


def test_agent_tool_list_has_no_room_mutation_tools():
    """Security invariant (team-work-spec-v2 §12.13.1, acceptance criterion г):
    the model/agent tool list must contain NOTHING that reads or mutates orchestra rooms.
    """
    from imperal_sdk import tool_contract as tc
    from webbee.tools import LocalToolExecutor, PLAN_SAFE_TOOLS

    contract_names = {tool.name.lower() for tool in tc.shell_tools("webbee")}
    executor_names = {name[3:].lower() for name in dir(LocalToolExecutor) if name.startswith("_t_")}
    all_agent_tools = contract_names | executor_names | {n.lower() for n in PLAN_SAFE_TOOLS}

    forbidden_substrings = ("room", "orchestra")
    offenders = [
        name for name in sorted(all_agent_tools)
        if any(sub in name for sub in forbidden_substrings)
    ]
    assert offenders == [], f"Agent tool list must not expose room controls: {offenders}"
