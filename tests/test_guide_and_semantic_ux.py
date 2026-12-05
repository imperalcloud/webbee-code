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


def test_k89_early_opening_before_usage_and_first_words_footer():
    """k89: early guide(opening) arrives before usage/tools and populates first-words time in footer."""
    from rich.console import Console
    import io
    from webbee.render import RichSink

    now = [100.0]

    def _clk():
        return now[0]

    # Wide RU: shows both "первые слова 0.6с" and total "12.4с"
    buf_ru = io.StringIO()
    con_ru = Console(file=buf_ru, width=100, force_terminal=True, color_system="truecolor")
    sink_ru = RichSink(console=con_ru, live_enabled=False, lang="ru", clock=_clk, time_fn=lambda: "12:00:00")
    sink_ru.begin_turn()
    now[0] = 100.6
    sink_ru.guide_say("Смотрю конфигурацию и тесты.", phase="opening")
    now[0] = 103.0
    sink_ru.usage(1200, 0.02)
    sink_ru.tool_start("read_file", {"path": "webbee/pyproject.toml"})
    sink_ru.tool_result("read_file", True, "ok")
    now[0] = 112.4
    sink_ru.end_turn("Проверила конфиг.")
    out_ru = buf_ru.getvalue()
    assert "Смотрю конфигурацию и тесты." in out_ru
    assert "отклик 0.6с" in out_ru
    assert "12.4с" in out_ru
    assert sink_ru._last_first_words_s == pytest.approx(0.6, abs=1e-3)

    # Wide EN (100 cols): "first 0.6s" + "12.4s"
    now[0] = 150.0
    buf_en_w = io.StringIO()
    con_en_w = Console(file=buf_en_w, width=100, force_terminal=True, color_system="truecolor")
    sink_en_w = RichSink(console=con_en_w, live_enabled=False, lang="en", clock=_clk, time_fn=lambda: "12:00:00")
    sink_en_w.begin_turn()
    now[0] = 150.6
    sink_en_w.guide_say("Checking config now.", phase="opening")
    now[0] = 162.4
    sink_en_w.end_turn("Done.")
    out_en_w = buf_en_w.getvalue()
    assert "first 0.6s" in out_en_w
    assert "12.4s" in out_en_w

    # Narrow EN (60 cols): compact "0.6s/12.4s"
    now[0] = 200.0
    buf_en = io.StringIO()
    con_en = Console(file=buf_en, width=60, force_terminal=True, color_system="truecolor")
    sink_en = RichSink(console=con_en, live_enabled=False, lang="en", clock=_clk, time_fn=lambda: "12:00:00")
    sink_en.begin_turn()
    now[0] = 200.6
    sink_en.guide_say("Checking config now.", phase="opening")
    now[0] = 212.4
    sink_en.end_turn("Done.")
    out_en = buf_en.getvalue()
    assert "0.6s/12.4s" in out_en


def test_k91_beat_between_steps_and_consecutive_beats():
    """k91: beat between tool steps and two distinct beats in a row both render; exact consecutive duplicate is deduped."""
    sink, pane = _make_pane_sink(width=90, lang="ru")
    sink.begin_turn()
    sink.guide_say("Открываю файлы модуля.", phase="opening")
    sink.tool_start("read_file", {"path": "a.py"})
    sink.tool_result("read_file", True, "ok")
    sink.guide_say("Нашла расхождение в контракте, проверяю вызывающий код.", phase="beat")
    sink.guide_say("Сверила второй модуль — причина подтвердилась.", phase="beat")
    sink.guide_say("Сверила второй модуль — причина подтвердилась.", phase="beat")  # exact dup ignored
    sink.tool_start("bash", {"command": "pytest -q"})
    sink.tool_result("bash", True, "passed")
    sink.end_turn("Исправление готово.")

    text = _pane_text(pane)
    assert text.count("Открываю файлы модуля.") == 1
    assert text.count("Нашла расхождение в контракте, проверяю вызывающий код.") == 1
    assert text.count("Сверила второй модуль — причина подтвердилась.") == 1
    assert text.index("Открываю файлы модуля.") < text.index("Нашла расхождение в контракте, проверяю вызывающий код.")
    assert text.index("Нашла расхождение в контракте, проверяю вызывающий код.") < text.index("Сверила второй модуль — причина подтвердилась.")


def test_k92_ack_steer_phase_and_inject_omits_task_id(monkeypatch):
    """k92: ack_steer renders localized ack label in RU/EN, and terminal inject payload never sends task_id."""
    import webbee.thread as WT

    sink_ru, pane_ru = _make_pane_sink(width=90, lang="ru")
    sink_ru.begin_turn()
    sink_ru.guide_say("Учла уточнение, добавлю проверку подвала.", phase="ack_steer")
    out_ru = _pane_text(pane_ru)
    assert "приняла" in out_ru
    assert "Учла уточнение, добавлю проверку подвала." in out_ru

    sink_en, pane_en = _make_pane_sink(width=90, lang="en")
    sink_en.begin_turn()
    sink_en.guide_say("Got your note, adjusting scope.", phase="ack_steer")
    out_en = _pane_text(pane_en)
    assert "got it" in out_en
    assert "Got your note, adjusting scope." in out_en

    # Verify terminal mid-turn inject payload has no task_id (required by k92 steer_ack_args)
    captured: list[tuple[str, str, dict]] = []

    class _FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class _FakeClient:
        async def request(self, method, path, json=None, headers=None):
            captured.append((method, path, dict(json or {})))
            return _FakeResp()

    async def _tok():
        return "tok"

    class _Cfg:
        api_url = "https://api.example"

    ok = asyncio.run(WT.inject_to_session(_Cfg(), _tok, "sid-92", "проверь ещё логи", "iid-1", client=_FakeClient()))
    assert ok is True
    assert len(captured) == 1
    method, path, body = captured[0]
    assert method == "POST"
    assert path == "/v1/agent/sessions/sid-92/inject"
    assert body == {"text": "проверь ещё логи", "steer_iid": "iid-1"}
    assert "task_id" not in body


def test_k90_long_guide_reply_600_chars_no_duplicate_and_guide_badge():
    """k90: long ~620-char direct Guide reply streamed via answer_delta + final renders once without truncation or duplicate."""
    long_reply = (
        "Разобрала всю картину по стопке k89–k92 и клиентской части терминала. "
        "Во-первых, раннее чтение намерения в k89 запускает вступительную реплику Гида параллельно сборке каталога, "
        "так что пользователь видит живую реакцию ещё до первого шага инструментов. "
        "Во-вторых, прямой ответ Гида в k90 больше не ограничен короткой фразой и спокойно умещает содержательное "
        "объяснение с фактами без искусственного обрыва на середине мысли. "
        "В-третьих, ритмичные отбивки beat в k91 идут прямо в потоке между шагами, а подтверждение уточнения ack_steer "
        "в k92 мгновенно реагирует на слово пользователя посреди хода. Всё синхронизировано и готово к проверке."
    )
    assert len(long_reply) >= 600

    sink, pane = _make_pane_sink(width=90, lang="ru")
    sink.begin_turn()
    # Stream chunks via answer_delta, then finish with final answered_by="guide"
    sink.answer_delta(long_reply[:250])
    sink.answer_delta(long_reply[250:])
    sink._answered_by = "guide"
    sink.end_turn(long_reply)

    text = _pane_text(pane)
    assert text.count("Разобрала всю картину по стопке k89–k92") == 1
    assert text.count("Всё синхронизировано и готово к проверке.") == 1
    assert "Гид" in text


def test_marathon_complete_and_paused_propagate_answered_by_and_model_tier(monkeypatch):
    """AgentSession._serve_stream propagates answered_by and model_tier on marathon_complete (direct and via held final) and marathon_paused."""
    import httpx
    import imperal_mcp.client as ic
    import webbee.stream as ST
    import webbee.tools as WT
    from tests.test_session import _FakeCfg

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

    class _Exec:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            return {"ok": True, "content": "ok"}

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
            if path == "/v1/agent/sessions":
                return _Resp({"session_id": "sid-m1", "last_id": "0-0", "task_id": "TM1"})
            return _Resp({})

    monkeypatch.setattr(ic, "ImperalClient", _Imperal)
    monkeypatch.setattr(WT, "LocalToolExecutor", _Exec)
    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    async def _tok():
        return "tok"

    class _Sink:
        def guide_say(self, text: str, *, phase: str = "opening") -> None:
            pass

        def tool_start(self, *a):
            pass

        def tool_result(self, *a):
            pass

        def progress(self, *a):
            pass

        def usage(self, *a):
            pass

        def foreign_turn(self, *a):
            pass

    # Case 1: intermediate final carries answered_by="guide", marathon_complete omits it -> must still propagate
    async def _stream_held(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "final", "task_id": "TM1", "text": "Привет от Гида!", "answered_by": "guide"}
        yield {"type": "marathon_complete", "task_id": "TM1", "text": "Привет от Гида!"}

    monkeypatch.setattr(ST, "stream_frames", _stream_held)
    sess1 = S.AgentSession(cfg=_FakeCfg(), token_provider=_tok, workspace_root=".", mode="default")
    sink1 = _Sink()
    ans1 = asyncio.run(sess1.run("привет", sink1, marathon=True, goal="привет"))
    assert ans1 == "Привет от Гида!"
    assert getattr(sink1, "_answered_by", "") == "guide"

    # Case 2: marathon_complete itself carries answered_by & model_tier -> overrides any earlier value
    async def _stream_direct(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "final", "task_id": "TM1", "text": "Шаг 1", "answered_by": "webbeesmart", "model_tier": "webbeesmart"}
        yield {
            "type": "marathon_complete",
            "task_id": "TM1",
            "text": "Финальный ответ.",
            "answered_by": "supersmart",
            "model_tier": "supersmart",
        }

    monkeypatch.setattr(ST, "stream_frames", _stream_direct)
    sess2 = S.AgentSession(cfg=_FakeCfg(), token_provider=_tok, workspace_root=".", mode="default")
    sink2 = _Sink()
    ans2 = asyncio.run(sess2.run("сделай", sink2, marathon=True, goal="сделай"))
    assert ans2 == "Финальный ответ."
    assert getattr(sink2, "_answered_by", "") == "supersmart"
    assert getattr(sink2, "_final_model_tier", "") == "supersmart"

    # Case 3: marathon_paused preserves held answered_by/model_tier
    async def _stream_paused(client, session_id, headers_provider, *, start_id="0-0", **_kw):
        yield {"type": "final", "task_id": "TM1", "text": "Нужен ответ.", "answered_by": "ultrasmart", "model_tier": "ultrasmart"}
        yield {"type": "marathon_paused", "task_id": "TM1", "reason": "needs_user"}

    monkeypatch.setattr(ST, "stream_frames", _stream_paused)
    sess3 = S.AgentSession(cfg=_FakeCfg(), token_provider=_tok, workspace_root=".", mode="default")
    sink3 = _Sink()
    ans3 = asyncio.run(sess3.run("вопрос", sink3, marathon=True, goal="вопрос"))
    assert ans3 == "Нужен ответ."
    assert getattr(sink3, "_answered_by", "") == "ultrasmart"
    assert getattr(sink3, "_final_model_tier", "") == "ultrasmart"



def test_a_beat_is_the_guide_s_remark_not_webbee_s_words_and_shows_once_per_turn():
    """Owner 2026-12-05: "✦ Webbee: Снова отвлеклась…" again and again read as her own voice -- a beat goes under the
    Guide's name, quiet, and the same remark once per turn (not only when it follows itself)."""
    sink, buf = _make_sink(width=90, color_mode="none", lang="ru")
    sink.begin_turn()
    sink.guide_say("Снова отвлеклась, возвращаюсь к патчу B.", phase="beat")
    sink.tool_start("read_file", {"path": "a.py"})
    sink.guide_say("Другая реплика.", phase="beat")
    sink.guide_say("Снова отвлеклась, возвращаюсь к патчу B.", phase="beat")
    raw = buf.getvalue()
    assert raw.count("Снова отвлеклась") == 1
    line = [ln for ln in raw.splitlines() if "Гид" in ln]
    assert line and "Webbee" not in line[0] and "✦" not in line[0]
    sink.guide_say("Гляну сейчас.", phase="opening")
    assert "✦ Webbee" in buf.getvalue()                                  # her own lead-in stays her voice


def test_the_guide_has_its_own_star_and_colour_never_a_log_s_gray():
    """Owner 2026-12-05 (after k174-guide): "Гид ... рендерится серым вообще и его путаешь с логом" -- a beat carries
    the Guide's own star and violet, its words in plain text; Webbee keeps her gold star."""
    sink, buf = _make_sink(width=90, color_mode="truecolor", lang="ru")
    sink.begin_turn()
    sink.guide_say("Нашла расхождение, проверяю вызывающий код.", phase="beat")
    raw = buf.getvalue()
    head = [ln for ln in raw.splitlines() if "Гид" in ln][0]
    assert "✧" in head and "✦" not in head
    assert "38;2;124;58;237" in head                     # #7c3aed, the Guide's violet
    body = [ln for ln in raw.splitlines() if "расхождение" in ln][0]
    assert "38;2;113;113;122" not in body               # #71717a, the muted gray of logs, is not on its words
