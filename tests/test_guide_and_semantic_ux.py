"""Unit & integration tests for the inline Guide UX, semantic palette, and
mode/tier visual identity package.
"""
from __future__ import annotations

import asyncio
import io
import threading
from types import SimpleNamespace

import pytest
from prompt_toolkit.formatted_text import to_formatted_text
from rich.console import Console

from webbee import frames as F
from webbee import session as S
from webbee import ui_tokens as T
from webbee.output_pane import OutputPane
from webbee.render import RichSink


def _pane_text(pane: OutputPane) -> str:
    return "".join(text for _, text in to_formatted_text(pane._formatted()))


def _make_sink(*, width: int = 90, color_mode: str = "truecolor", lang: str = "en"):
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=width,
        force_terminal=(color_mode != "none"),
        no_color=(color_mode == "none"),
        color_system=None if color_mode == "none" else ("standard" if color_mode == "ansi16" else "truecolor"),
    )
    sink = RichSink(console=con, live_enabled=False, input_fn=lambda p: "", clock=lambda: 0.0)
    sink._ui_lang = lambda: lang
    return sink, buf


def _make_pane_sink(*, width: int = 90, lang: str = "en"):
    pane = OutputPane(width=width)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        input_fn=lambda p: "",
        clock=lambda: 0.0,
        on_output=pane.notify,
    )
    sink._ui_lang = lambda: lang
    return sink, pane


def test_show_guide_frame_dispatches_all_phases_and_origin_tag():
    got: list[tuple[str, str]] = []

    class _Sink:
        def guide_say(self, text: str, *, phase: str = "opening") -> None:
            got.append((phase, text))

    s = _Sink()
    F.show_guide_frame(s, {"type": "guide", "phase": "opening", "text": "Смотрю конфиг."})
    F.show_guide_frame(s, {"type": "guide", "phase": "beat", "text": "Нашла порт, проверяю."})
    F.show_guide_frame(s, {"type": "guide", "phase": "ack_steer", "text": "Учла правку."}, tag="[telegram] ")
    # Blank/non-string frames are silently ignored
    F.show_guide_frame(s, {"type": "guide", "phase": "opening", "text": "   "})
    F.show_guide_frame(s, {"type": "guide", "phase": "opening", "text": None})

    assert got == [
        ("opening", "Смотрю конфиг."),
        ("beat", "Нашла порт, проверяю."),
        ("ack_steer", "[telegram] Учла правку."),
    ]


def test_show_guide_frame_falls_back_to_answer_delta_on_minimal_sink():
    deltas: list[str] = []

    class _MinimalSink:
        def answer_delta(self, text: str) -> None:
            deltas.append(text)

    s = _MinimalSink()
    F.show_guide_frame(s, {"type": "guide", "phase": "opening", "text": "Гляну сейчас."})
    assert deltas == ["Гляну сейчас."]


def test_guide_say_renders_inline_in_brand_gold_and_keeps_tray_clean():
    sink, buf = _make_sink(width=90, color_mode="truecolor", lang="ru")
    sink.begin_turn()
    sink.guide_say("Проверяю настройки Nginx и логи.", phase="opening")
    sink.guide_say("Учла твоё уточнение по домену.", phase="ack_steer")

    raw = buf.getvalue()
    assert "Проверяю настройки Nginx и логи." in raw
    assert "Учла твоё уточнение по домену." in raw
    # Signature brand gold (#bf8000 -> RGB 191;128;0)
    assert "38;2;191;128;0" in raw
    # Borderless grid invariant
    assert "│" not in raw
    # Bottom status tray must NOT contain the Guide prose
    st = sink.status()
    assert "Проверяю настройки Nginx" not in st["current"]
    assert "Учла твоё уточнение" not in st["current"]


def test_guide_say_clean_under_no_color():
    sink, buf = _make_sink(width=80, color_mode="none", lang="en")
    sink.begin_turn()
    sink.guide_say("Checking repo status.", phase="opening")
    raw = buf.getvalue()
    assert "Checking repo status." in raw
    assert "\x1b[" not in raw
    assert "│" not in raw


def test_answer_delta_auto_promotes_on_first_tool_or_thinking_but_not_on_direct_reply():
    # Case A: working turn (delta -> tool_start -> tool_result -> end_turn)
    sink, pane = _make_pane_sink(width=90, lang="ru")
    sink.begin_turn()
    sink.answer_delta("Гляну pyproject.toml и вернусь с версией.")
    assert pane.live_tail == "Гляну pyproject.toml и вернусь с версией."

    sink.tool_start("read_file", {"path": "webbee/pyproject.toml"})
    # Live tail promoted into permanent inline Guide line and cleared from transient tail
    assert pane.live_tail == ""
    assert "Гляну pyproject.toml и вернусь с версией." in pane.dump()

    sink.tool_result("read_file", True, "version = 0.7.36")
    sink.end_turn("Версия в `webbee/pyproject.toml`: **0.7.36**.")
    rendered = _pane_text(pane)
    assert rendered.count("Гляну pyproject.toml и вернусь с версией.") == 1
    assert rendered.count("0.7.36") >= 1

    # Case B: pure Guide direct reply (delta -> end_turn with 0 steps, no duplication)
    sink2, pane2 = _make_pane_sink(width=90, lang="ru")
    sink2.begin_turn()
    sink2.answer_delta("Привет! Я тут и готова помочь.")
    sink2.end_turn("Привет! Я тут и готова помочь.")
    rendered2 = _pane_text(pane2)
    assert pane2.live_tail == ""
    assert rendered2.count("Привет! Я тут и готова помочь.") == 1


def test_semantic_palette_distinguishes_brand_gold_from_warning_and_defines_tier_and_mode_roles():
    assert T.PALETTE_HEX["brand"] == "#bf8000"
    assert T.PALETTE_HEX["brand"] != T.PALETTE_HEX["warning"]
    assert T.style_for("brand", color_mode="ansi16") != T.style_for("warning", color_mode="ansi16")

    tier_hexes = {T.PALETTE_HEX[T.tier_role(t)] for t in ("webbeesmart", "supersmart", "ultrasmart")}
    assert len(tier_hexes) == 3

    mode_hexes = {T.PALETTE_HEX[T.mode_role(m)] for m in ("default", "plan", "autopilot")}
    assert len(mode_hexes) == 3


def test_welcome_banner_uses_signature_brand_gold():
    sink, buf = _make_sink(width=90, color_mode="truecolor", lang="en")
    account = SimpleNamespace(
        signed_in=True,
        email="admin@imperal.io",
        nickname="",
        plan="pro",
        plan_status="active",
        lang="en",
    )
    sink.welcome(account, "/tmp/demo", "terminal")
    raw = buf.getvalue()
    assert "__" in raw
    assert "38;2;191;128;0" in raw


@pytest.mark.parametrize(
    "tier,expected_rgb,expected_label",
    [
        ("webbeesmart", "38;2;13;148;136", "Smart"),
        ("supersmart", "38;2;59;130;246", "SuperSmart"),
        ("ultrasmart", "38;2;192;38;211", "UltraSmart"),
    ],
)
def test_model_tier_tints_thinking_steps_and_footer_badge(tier: str, expected_rgb: str, expected_label: str):
    sink, buf = _make_sink(width=90, color_mode="truecolor", lang="en")
    sink.begin_turn()
    sink.thinking("Evaluating layout constraints.", tier=tier)
    assert getattr(sink, "_active_tier", "") == tier
    sink.tool_start("read_file", {"path": "a.py"})
    sink.tool_result("read_file", True, "12 lines")
    sink._answered_by = tier
    sink._final_model_tier = tier
    sink.end_turn("Done.")

    raw = buf.getvalue()
    assert expected_rgb in raw
    assert expected_label in raw


@pytest.mark.parametrize(
    "mode,expected_rgb",
    [
        ("default", "38;2;8;145;178"),
        ("plan", "38;2;139;92;246"),
        ("autopilot", "38;2;191;128;0"),
    ],
)
def test_user_echo_tints_prompt_arrow_by_active_mode(mode: str, expected_rgb: str):
    sink, buf = _make_sink(width=90, color_mode="truecolor", lang="en")
    sink._active_mode = mode
    sink.user_echo("check tests")
    raw = buf.getvalue()
    assert "check tests" in raw
    assert expected_rgb in raw


def test_end_turn_footer_shows_guide_badge_when_answered_by_guide():
    sink_ru, buf_ru = _make_sink(width=90, color_mode="truecolor", lang="ru")
    sink_ru.begin_turn()
    sink_ru._answered_by = "guide"
    sink_ru.end_turn("Привет!")
    assert "Гид" in buf_ru.getvalue()

    sink_en, buf_en = _make_sink(width=90, color_mode="truecolor", lang="en")
    sink_en.begin_turn()
    sink_en._answered_by = "guide"
    sink_en.end_turn("Hi!")
    assert "Guide" in buf_en.getvalue()


def test_agent_session_advertises_guide_inline_and_dispatches_guide_and_final_meta(monkeypatch):
    import httpx
    import imperal_mcp.client as ic
    import webbee.stream as ST
    import webbee.tools as WT
    from tests.test_session import _FakeCfg

    posted_bodies: list[tuple[str, dict]] = []
    tool_done = threading.Event()

    monkeypatch.setattr(
        S,
        "build_coding_context",
        lambda root, intel=None: {"cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root},
    )

    class _Imperal:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _Imperal)

    class _Exec:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            return {"ok": True, "content": "ok"}

    monkeypatch.setattr(WT, "LocalToolExecutor", _Exec)

    class _Resp:
        status_code = 200
        reason_phrase = "OK"

        def __init__(self, body):
            self._b = body

        def raise_for_status(self):
            pass

        def json(self):
            return self._b

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, path, headers=None, json=None, **kw):
            posted_bodies.append((path, dict(json or {})))
            if path == "/v1/agent/sessions":
                return _Resp({"session_id": "sid-g1", "last_id": "0-0", "task_id": "T1"})
            tool_done.set()
            return _Resp({})

    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    async def _stream(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "guide", "task_id": "T1", "phase": "opening", "text": "Смотрю файлы.", "turn_seq": 1}
        yield {"type": "tool_request", "task_id": "T1", "req_id": "r1", "tool": "read_file", "args": {}}
        while not tool_done.is_set():
            await asyncio.sleep(0.01)
        yield {"type": "guide", "task_id": "T1", "phase": "beat", "text": "Нашла конфиг, проверяю.", "turn_seq": 1}
        yield {"type": "guide", "task_id": "T1", "phase": "ack_steer", "text": "Учла твоё уточнение.", "turn_seq": 1}
        yield {
            "type": "final",
            "task_id": "T1",
            "text": "Готово.",
            "answered_by": "ultrasmart",
            "model_tier": "ultrasmart",
        }

    monkeypatch.setattr(ST, "stream_frames", _stream)

    events: list[tuple] = []

    class _Sink:
        def guide_say(self, text: str, *, phase: str = "opening") -> None:
            events.append(("guide", phase, text))

        def tool_start(self, tool, args):
            events.append(("tool_start", tool))

        def tool_result(self, tool, ok, summary):
            events.append(("tool_result", tool, ok))

        def progress(self, text):
            events.append(("progress", text))

        def usage(self, *a):
            ...

        def foreign_turn(self, *a):
            ...

    async def _tok():
        return "tok"

    sess = S.AgentSession(cfg=_FakeCfg(), token_provider=_tok, workspace_root=".", mode="autopilot")
    sess.model_tier = "ultrasmart"
    sink = _Sink()
    ans = asyncio.run(sess.run("check", sink))

    assert ans == "Готово."
    sess_req = [b for p, b in posted_bodies if p == "/v1/agent/sessions"][0]
    caps = (sess_req.get("coding_context") or {}).get("client_capabilities") or []
    assert "guide_inline" in caps
    assert events == [
        ("guide", "opening", "Смотрю файлы."),
        ("tool_start", "read_file"),
        ("tool_result", "read_file", True),
        ("guide", "beat", "Нашла конфиг, проверяю."),
        ("guide", "ack_steer", "Учла твоё уточнение."),
    ]
    assert getattr(sink, "_active_mode", "") == "autopilot"
    assert getattr(sink, "_active_tier", "") == "ultrasmart"
    assert getattr(sink, "_answered_by", "") == "ultrasmart"
    assert getattr(sink, "_final_model_tier", "") == "ultrasmart"
