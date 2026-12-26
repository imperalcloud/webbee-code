"""Block 1 CLI tests: realtime `user_message` SSE frame rendering and dedup."""
from __future__ import annotations

import asyncio
import json

from webbee.config import Config
from webbee.session import AgentSession


class _SpySink:
    def __init__(self):
        self.foreign: list[tuple[str, str, str]] = []

    def foreign_turn(self, surface: str, role: str, text: str) -> None:
        self.foreign.append((surface, role, text))

    def note(self, text: str) -> None:
        pass


def test_user_message_frame_renders_remote_steer_and_dedups(monkeypatch):
    frames = [
        {
            "type": "user_message",
            "surface": "desktop",
            "text": "check gateway logs",
            "client_msg_id": "cmid_1",
        },
        # Duplicate with same client_msg_id must be ignored
        {
            "type": "user_message",
            "surface": "desktop",
            "text": "check gateway logs",
            "client_msg_id": "cmid_1",
        },
        # Terminal-origin frame must not double-echo locally
        {
            "type": "user_message",
            "surface": "terminal",
            "text": "local typed line",
            "client_msg_id": "cmid_local",
        },
        # Second distinct remote steer from iOS renders
        {
            "type": "user_message",
            "surface": "ios",
            "content": "also check tests",
            "client_msg_id": "cmid_2",
        },
        {
            "type": "marathon_complete",
            "text": "All checked.",
        },
    ]

    async def _fake_stream_frames(*args, **kwargs):
        for i, fr in enumerate(frames, 1):
            yield {**fr, "_sse_id": f"1-{i}"}

    import types
    import webbee.stream as stream_mod

    monkeypatch.setattr(stream_mod, "stream_frames", _fake_stream_frames)

    cfg = Config(api_url="https://auth.imperal.io", panel_url="https://panel.imperal.io")
    agent = AgentSession(cfg, lambda: "tok", workspace_root="/tmp")
    agent.acquire_session_lock = lambda _sid: True
    agent.release_session_lock = lambda: None
    sink = _SpySink()

    async def _run():
        return await agent._serve_stream_locked(
            sink,
            None,
            "marathon-imp_u_test-r1-s1",
            "0-0",
            "t1",
            types.SimpleNamespace(),
            marathon=True,
        )

    out = asyncio.run(_run())
    assert out == "All checked."
    assert sink.foreign == [
        ("desktop", "user", "check gateway logs"),
        ("ios", "user", "also check tests"),
    ]
