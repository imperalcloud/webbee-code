"""Golden snapshot & invariant tests for terminal-grid-v2 blocks (60/80/120 cols, ru/en, NO_COLOR/ansi16)."""
from __future__ import annotations

import io
import re

import pytest
from prompt_toolkit.formatted_text import to_formatted_text
from rich.cells import cell_len
from rich.console import Console

from webbee.account import Account
from webbee.output_pane import OutputPane
from webbee.render import RichSink
from webbee.ui_tokens import BLOCK_KINDS, GLYPHS, NARROW_WIDTH

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
_EN_LEAKS_IN_RU = (
    "waiting for your reply",
    "waiting for reply",
    "click to copy",
    "click for all",
    "actions",
    "session ",
    "Signed in as",
)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _make_sink(
    *,
    width: int = 80,
    lang: str = "ru",
    mode: str = "truecolor",
    clock_vals: tuple[float, ...] = (10.0, 12.8),
) -> tuple[RichSink, io.StringIO]:
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=width,
        force_terminal=(mode != "none"),
        no_color=(mode == "none"),
        color_system=None if mode == "none" else ("standard" if mode == "ansi16" else "truecolor"),
        highlight=False,
    )
    it = iter(clock_vals)
    last = clock_vals[-1]

    def _clk() -> float:
        nonlocal last
        try:
            last = next(it)
        except StopIteration:
            pass
        return last

    sink = RichSink(
        console=con,
        live_enabled=False,
        input_fn=lambda p: "",
        clock=_clk,
        lang=lang,
        time_fn=lambda: "14:46:24",
    )
    return sink, buf


def _assert_grid_geometry(raw: str, width: int, *, no_color: bool = False) -> list[str]:
    assert "│" not in raw, "vertical box wall U+2502 breaks mouse-drag copy"
    if no_color:
        assert "\x1b[" not in raw, "NO_COLOR output must contain zero ANSI escape codes"
    plain_lines = [_strip_ansi(ln).rstrip(" ") for ln in raw.splitlines()]
    non_empty = [ln for ln in plain_lines if ln.strip()]
    assert non_empty, "rendered output is empty"
    for ln in non_empty:
        assert cell_len(ln) <= width, f"line overflows width={width}: ({cell_len(ln)}) {ln!r}"
        if ln.startswith("  ─ "):
            assert cell_len(ln) == width, (
                f"rule header/footer must span exact width={width}, got {cell_len(ln)}: {ln!r}"
            )
    return non_empty


# ---- Golden snapshots: speech & question (Commit 2) -------------------------

_GOLDEN_SPEECH_RU_80 = [
    "  ❯ Проверь почту · 14:46:24",
    "  ─ ✦ Webbee · 14:46:24  ⧉ копировать ──────────────────────────────────────────",
    "    Нашла 1 срочное письмо от Stripe: инвойс #91 на $48.",
    "  ─ 2.8с · 2 действия · 420 ток · 0.10 кр · сессия 420 ток ─────────────────────",
]

_GOLDEN_SPEECH_RU_60 = [
    "  ❯ Проверь почту · 14:46:24",
    "  ─ ✦ Webbee · 14:46:24  ⧉ ─────────────────────────────────",
    "    Нашла 1 срочное письмо от Stripe: инвойс #91 на $48.",
    "  ─ 2.8с · 2 действ. · 420 ток · 0.10 кр ───────────────────",
]

_GOLDEN_SPEECH_EN_80 = [
    "  ❯ Check mail · 14:46:24",
    "  ─ ✦ Webbee · 14:46:24  ⧉ copy ────────────────────────────────────────────────",
    "    Found 1 urgent email from Stripe: invoice #91 for $48.",
    "  ─ 2.8s · 2 actions · 420 tok · 0.10 cr · session 420 tok ─────────────────────",
]

_GOLDEN_QUESTION_RU_80 = [
    "  ─ ? Нужен твой ответ · 14:46:24  ⧉ копировать ────────────────────────────────",
    "    Почтовый сервер не ответил за 10с. Повторить попытку?",
    "  ─ 2.8с · 1 действие · 190 ток · 0.05 кр · ждёт ответа ────────────────────────",
]

_GOLDEN_QUESTION_RU_60 = [
    "  ─ ? Нужен твой ответ · 14:46:24  ⧉ ───────────────────────",
    "    Почтовый сервер не ответил за 10с. Повторить попытку?",
    "  ─ 2.8с · 1 действ. · 190 ток · 0.05 кр · ждёт ответа ─────",
]

_GOLDEN_QUESTION_EN_80 = [
    "  ─ ? Waiting for your reply · 14:46:24  ⧉ copy ────────────────────────────────",
    "    Mail server timed out after 10s. Retry now?",
    "  ─ 2.8s · 1 action · 190 tok · 0.05 cr · waiting for reply ────────────────────",
]


def _render_speech_turn(width: int, lang: str, mode: str = "none") -> str:
    sink, buf = _make_sink(width=width, lang=lang, mode=mode)
    prompt = "Проверь почту" if lang == "ru" else "Check mail"
    answer = (
        "Нашла 1 срочное письмо от Stripe: инвойс #91 на $48."
        if lang == "ru"
        else "Found 1 urgent email from Stripe: invoice #91 for $48."
    )
    sink.user_echo(prompt)
    sink.begin_turn()
    sink._tools = 2
    sink.usage(420, 0.10)
    sink.end_turn(answer)
    return buf.getvalue()


def _render_question_turn(width: int, lang: str, mode: str = "none") -> str:
    sink, buf = _make_sink(width=width, lang=lang, mode=mode)
    answer = (
        "Почтовый сервер не ответил за 10с. Повторить попытку?"
        if lang == "ru"
        else "Mail server timed out after 10s. Retry now?"
    )
    sink.begin_turn()
    sink._tools = 1
    sink.usage(190, 0.05)
    sink._awaits_reply = True
    sink.end_turn(answer)
    return buf.getvalue()


def test_speech_golden_snapshots_exact_ru_and_en():
    assert _assert_grid_geometry(_render_speech_turn(80, "ru"), 80, no_color=True) == _GOLDEN_SPEECH_RU_80
    assert _assert_grid_geometry(_render_speech_turn(60, "ru"), 60, no_color=True) == _GOLDEN_SPEECH_RU_60
    assert _assert_grid_geometry(_render_speech_turn(80, "en"), 80, no_color=True) == _GOLDEN_SPEECH_EN_80


def test_question_golden_snapshots_exact_ru_and_en():
    assert _assert_grid_geometry(_render_question_turn(80, "ru"), 80, no_color=True) == _GOLDEN_QUESTION_RU_80
    assert _assert_grid_geometry(_render_question_turn(60, "ru"), 60, no_color=True) == _GOLDEN_QUESTION_RU_60
    assert _assert_grid_geometry(_render_question_turn(80, "en"), 80, no_color=True) == _GOLDEN_QUESTION_EN_80


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_speech_and_question_widths_modes_and_single_language(width: int, lang: str, mode: str):
    speech_raw = _render_speech_turn(width, lang, mode=mode)
    question_raw = _render_question_turn(width, lang, mode=mode)

    speech_lines = _assert_grid_geometry(speech_raw, width, no_color=(mode == "none"))
    question_lines = _assert_grid_geometry(question_raw, width, no_color=(mode == "none"))

    # Distinguishable even in NO_COLOR via 1-col glyph and header/footer labels
    assert f"  ─ {GLYPHS['brand']} Webbee" in speech_lines[1]
    assert f"  ─ {GLYPHS['question']} " in question_lines[0]
    if width <= NARROW_WIDTH:
        assert "копировать" not in speech_lines[1] and "copy" not in speech_lines[1]
    else:
        want_copy = "копировать" if lang == "ru" else "copy"
        assert want_copy in speech_lines[1]
        assert want_copy in question_lines[0]

    # Single-language guard
    combined_plain = _strip_ansi(speech_raw + "\n" + question_raw)
    if lang == "ru":
        low = combined_plain.lower()
        for leak in _EN_LEAKS_IN_RU:
            assert leak.lower() not in low, f"English chrome leaked into ru screen: {leak!r}"
    else:
        assert not _CYRILLIC_RE.search(combined_plain), "Cyrillic leaked into en screen"

    # Distinct visual styling between speech (brand) and question (warning) in color modes
    if mode != "none":
        speech_head_raw = next(ln for ln in speech_raw.splitlines() if "Webbee" in _strip_ansi(ln))
        question_head_raw = next(ln for ln in question_raw.splitlines() if f"  ─ {GLYPHS['question']}" in _strip_ansi(ln))
        assert speech_head_raw != question_head_raw
        # Brand signature gold (#bf8000 -> 191;128;0) vs warning orange (#ea580c -> 234;88;12)
        if mode == "truecolor":
            assert "191;128;0" in speech_head_raw
            assert "234;88;12" in question_head_raw
        else:
            # ANSI 16: yellow (33) for brand vs bright_red (91) for warning
            assert "33" in speech_head_raw
            assert "91" in question_head_raw


def test_speech_omits_credits_when_zero():
    sink, buf = _make_sink(width=80, lang="ru", mode="none")
    sink.begin_turn()
    sink.usage(150, 0.0)
    sink.end_turn("Без платных действий.")
    out = buf.getvalue()
    assert " кр" not in out and " cr" not in out


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
def test_answer_delta_live_tail_uses_speech_grid_header(width: int, lang: str, monkeypatch):
    monkeypatch.setenv("WEBBEE_LANG", lang)
    pane = OutputPane(width=width)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        input_fn=lambda p: "",
        clock=lambda: 0.0,
        on_output=pane.notify,
        lang=lang,
        time_fn=lambda: "14:46:24",
    )
    sink.begin_turn()
    sink.answer_delta("Смотрю почту...")
    text = "".join(t for _, t in to_formatted_text(pane._formatted()))
    lines = _assert_grid_geometry(text, width)
    expected_badge = "в работе" if lang == "ru" else "working"
    assert any(f"  ─ {GLYPHS['brand']} Webbee" in ln and expected_badge in ln for ln in lines)
    assert any("    Смотрю почту..." in ln for ln in lines)


def test_speech_and_question_reflow_cleanly_across_60_80_120(monkeypatch):
    monkeypatch.setenv("WEBBEE_LANG", "ru")
    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        input_fn=lambda p: "",
        clock=lambda: 0.0,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "14:46:24",
    )
    sink.begin_turn()
    sink.usage(300, 0.05)
    sink._awaits_reply = True
    sink.end_turn("Продолжать выкладку?")

    for w in (60, 120, 80):
        pane.reflow(w)
        plain = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
        _assert_grid_geometry(plain, w)


def test_welcome_respects_single_language_ru_and_en():
    acc = Account(signed_in=True, email="v@imperal.io", nickname="val", plan="pro", plan_status="active")

    s_ru, buf_ru = _make_sink(width=80, lang="ru", mode="none")
    s_ru.welcome(acc, "/proj", "terminal")
    out_ru = buf_ru.getvalue()
    assert "Вход:" in out_ru and "тариф pro" in out_ru
    assert "Signed in as" not in out_ru and "pro plan" not in out_ru
    assert "🐝" in out_ru  # bee allowed in welcome splash only

    s_en, buf_en = _make_sink(width=80, lang="en", mode="none")
    s_en.welcome(acc, "/proj", "terminal")
    out_en = buf_en.getvalue()
    assert "Signed in as" in out_en and "pro plan" in out_en
    assert not _CYRILLIC_RE.search(out_en)


def test_question_header_copyable_copies_exact_markdown(monkeypatch):
    import webbee.clipboard as cb

    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "14:46:24",
    )
    body = "Выбрать вариант:\n\n1. Первый\n2. Второй"
    sink.begin_turn()
    sink._awaits_reply = True
    sink.end_turn(body)

    got = []
    monkeypatch.setattr(cb, "copy_to_clipboard", lambda t: got.append(t) or "copied")
    rows = [_strip_ansi(ln) for ln in pane._all_lines()]
    head_row = next(i for i, ln in enumerate(rows) if "Нужен твой ответ" in ln)
    assert pane.toggle_at(head_row)
    assert got == [body]


def test_commit2_render_methods_declare_valid_block_kinds():
    for method_name in ("welcome", "banner", "end_turn", "user_echo", "answer_delta"):
        fn = getattr(RichSink, method_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert kinds, f"RichSink.{method_name} missing @renders_block(...)"
        assert set(kinds) <= set(BLOCK_KINDS)


# ---- Commit 3: error block golden snapshots & invariants (60/80/120, ru/en, NO_COLOR/ansi16) ----


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_error_and_warning_blocks_widths_modes_and_single_language(width: int, lang: str, mode: str):
    err_sink, err_buf = _make_sink(width=width, lang=lang, mode=mode)
    err_sink.note(
        "IMAP-сервер mail.imperal.io:993 не ответил за 10с." if lang == "ru"
        else "IMAP server mail.imperal.io:993 timed out after 10s.",
        level="error",
        source="Почта" if lang == "ru" else "Mail",
    )
    err_raw = err_buf.getvalue()
    err_lines = _assert_grid_geometry(err_raw, width, no_color=(mode == "none"))

    warn_sink, warn_buf = _make_sink(width=width, lang=lang, mode=mode)
    warn_sink.note(
        "Повторное подключение к потоку событий." if lang == "ru"
        else "Reconnecting to event stream.",
        level="warning",
        source="Шлюз" if lang == "ru" else "Gateway",
    )
    warn_raw = warn_buf.getvalue()
    warn_lines = _assert_grid_geometry(warn_raw, width, no_color=(mode == "none"))

    err_title = "Ошибка" if lang == "ru" else "Error"
    warn_title = "Внимание" if lang == "ru" else "Warning"
    assert any(f"  ─ {GLYPHS['fail']} {err_title}" in ln for ln in err_lines)
    assert any(f"  ─ {GLYPHS['warn']} {warn_title}" in ln for ln in warn_lines)

    copy_word = "копировать" if lang == "ru" else "copy"
    if width <= NARROW_WIDTH:
        assert copy_word not in err_lines[0]
        assert GLYPHS["copy"] in err_lines[0]
    else:
        assert f"{GLYPHS['copy']} {copy_word}" in err_lines[0]

    combined_plain = "\n".join(err_lines + warn_lines)
    if lang == "ru":
        for leak in (*_EN_LEAKS_IN_RU, "Error", "Warning", "Reconnecting"):
            assert leak not in combined_plain, f"English leak {leak!r} in ru error screen"
    else:
        assert not _CYRILLIC_RE.search(combined_plain), "Cyrillic leaked into en error screen"

    if mode != "none":
        err_head = next(ln for ln in err_raw.splitlines() if f"  ─ {GLYPHS['fail']}" in _strip_ansi(ln))
        warn_head = next(ln for ln in warn_raw.splitlines() if f"  ─ {GLYPHS['warn']}" in _strip_ansi(ln))
        if mode == "truecolor":
            # danger #dc2626 (220;38;38) vs warning #ea580c (234;88;12)
            assert "220;38;38" in err_head
            assert "234;88;12" in warn_head
        else:
            # ANSI 16: red (31) vs bright_red (91) — distinct from yellow (33) brand
            assert "31" in err_head
            assert "91" in warn_head


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_reconnecting_long_outage_and_plan_blocked_use_error_grid(lang: str):
    sink, buf = _make_sink(width=80, lang=lang, mode="none", clock_vals=(0.0, 350.0))
    sink.reconnecting(1, 2.0)
    sink.reconnecting(0, 0.0)
    sink.plan_blocked("edit_file")

    raw = buf.getvalue()
    lines = _assert_grid_geometry(raw, 80, no_color=True)
    reconn_title = "Переподключение" if lang == "ru" else "Reconnecting"
    plan_src = "режим плана" if lang == "ru" else "plan mode"
    assert any(f"  ─ {GLYPHS['warn']} {reconn_title}" in ln for ln in lines)
    assert any(plan_src in ln for ln in lines)
    assert any("edit_file" in ln and "Shift+Tab" in ln for ln in lines)
    if lang == "en":
        assert not _CYRILLIC_RE.search(raw)
    else:
        for leak in ("Reconnecting", "plan mode", "Blocked edit_file"):
            assert leak not in raw


def test_error_block_header_copyable_and_reflow_60_80_120(monkeypatch):
    import webbee.clipboard as cb

    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "14:46:21",
    )
    msg = "IMAP-сервер mail.imperal.io:993 не ответил за 10с."
    sink.error_block(msg, source="Почта", severity="error")

    got = []
    monkeypatch.setattr(cb, "copy_to_clipboard", lambda t: got.append(t) or "copied")
    rows = [_strip_ansi(ln) for ln in pane._all_lines()]
    head_row = next(i for i, ln in enumerate(rows) if "Ошибка · Почта" in ln)
    assert pane.toggle_at(head_row)
    assert got == [msg]

    for w in (60, 120, 80):
        pane.reflow(w)
        plain = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
        _assert_grid_geometry(plain, w)


def test_stop_report_lines_single_language_ru_and_en():
    from webbee.frames import stop_report_lines

    report = {
        "done": ["Чтение конфига"],
        "item": "Запрос к хосту",
        "tried": [{"call": "ssh host uptime", "times": 2, "ok": False, "result": "timeout"}],
        "waits": [{"item": "Отправка", "on": "адрес получателя"}],
        "open": ["Финальный отчёт"],
    }
    ru_text = "\n".join(stop_report_lines(report, lang="ru"))
    for word in ("проверено:", "текущий шаг:", "пробовала:", "ОШИБКА", "ждёт тебя:", "открыто:"):
        assert word in ru_text
    for leak in ("proven:", "stands on:", "tried:", "FAILED", "waits on you:", "open:"):
        assert leak not in ru_text

    en_report = {
        "done": ["Read config"],
        "item": "Query host",
        "tried": [{"call": "ssh host uptime", "times": 2, "ok": False, "result": "timeout"}],
        "waits": [{"item": "Send", "on": "recipient address"}],
        "open": ["Final report"],
    }
    en_text = "\n".join(stop_report_lines(en_report, lang="en"))
    for word in ("proven:", "stands on:", "tried:", "FAILED", "waits on you:", "open:"):
        assert word in en_text
    assert not _CYRILLIC_RE.search(en_text)


def test_commit3_error_render_methods_declare_valid_block_kinds():
    for method_name in ("error_block", "note", "reconnecting", "plan_blocked"):
        fn = getattr(RichSink, method_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert "error" in kinds, f"RichSink.{method_name} missing @renders_block('error')"
        assert set(kinds) <= set(BLOCK_KINDS)


# ---- Commit 3: error block golden snapshots & invariants (60/80/120, ru/en, NO_COLOR/ansi16) ----


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_error_and_warning_blocks_widths_modes_and_single_language(width: int, lang: str, mode: str):
    err_sink, err_buf = _make_sink(width=width, lang=lang, mode=mode)
    err_sink.note(
        "IMAP-сервер mail.imperal.io:993 не ответил за 10с." if lang == "ru"
        else "IMAP server mail.imperal.io:993 timed out after 10s.",
        level="error",
        source="Почта" if lang == "ru" else "Mail",
    )
    err_raw = err_buf.getvalue()
    err_lines = _assert_grid_geometry(err_raw, width, no_color=(mode == "none"))

    warn_sink, warn_buf = _make_sink(width=width, lang=lang, mode=mode)
    warn_sink.note(
        "Повторное подключение к потоку событий." if lang == "ru"
        else "Reconnecting to event stream.",
        level="warning",
        source="Шлюз" if lang == "ru" else "Gateway",
    )
    warn_raw = warn_buf.getvalue()
    warn_lines = _assert_grid_geometry(warn_raw, width, no_color=(mode == "none"))

    err_title = "Ошибка" if lang == "ru" else "Error"
    warn_title = "Внимание" if lang == "ru" else "Warning"
    assert any(f"  ─ {GLYPHS['fail']} {err_title}" in ln for ln in err_lines)
    assert any(f"  ─ {GLYPHS['warn']} {warn_title}" in ln for ln in warn_lines)

    copy_word = "копировать" if lang == "ru" else "copy"
    if width <= NARROW_WIDTH:
        assert copy_word not in err_lines[0]
        assert GLYPHS["copy"] in err_lines[0]
    else:
        assert f"{GLYPHS['copy']} {copy_word}" in err_lines[0]

    combined_plain = "\n".join(err_lines + warn_lines)
    if lang == "ru":
        for leak in (*_EN_LEAKS_IN_RU, "Error", "Warning", "Reconnecting"):
            assert leak not in combined_plain, f"English leak {leak!r} in ru error screen"
    else:
        assert not _CYRILLIC_RE.search(combined_plain), "Cyrillic leaked into en error screen"

    if mode != "none":
        err_head = next(ln for ln in err_raw.splitlines() if f"  ─ {GLYPHS['fail']}" in _strip_ansi(ln))
        warn_head = next(ln for ln in warn_raw.splitlines() if f"  ─ {GLYPHS['warn']}" in _strip_ansi(ln))
        if mode == "truecolor":
            # danger #dc2626 (220;38;38) vs warning #ea580c (234;88;12)
            assert "220;38;38" in err_head
            assert "234;88;12" in warn_head
        else:
            # ANSI 16: red (31) vs bright_red (91) — distinct from yellow (33) brand
            assert "31" in err_head
            assert "91" in warn_head


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_reconnecting_long_outage_and_plan_blocked_use_error_grid(lang: str):
    sink, buf = _make_sink(width=80, lang=lang, mode="none", clock_vals=(0.0, 350.0))
    sink.reconnecting(1, 2.0)
    sink.reconnecting(0, 0.0)
    sink.plan_blocked("edit_file")

    raw = buf.getvalue()
    lines = _assert_grid_geometry(raw, 80, no_color=True)
    reconn_title = "Переподключение" if lang == "ru" else "Reconnecting"
    plan_src = "режим плана" if lang == "ru" else "plan mode"
    assert any(f"  ─ {GLYPHS['warn']} {reconn_title}" in ln for ln in lines)
    assert any(plan_src in ln for ln in lines)
    assert any("edit_file" in ln and "Shift+Tab" in ln for ln in lines)
    if lang == "en":
        assert not _CYRILLIC_RE.search(raw)
    else:
        for leak in ("Reconnecting", "plan mode", "Blocked edit_file"):
            assert leak not in raw


def test_error_block_header_copyable_and_reflow_60_80_120(monkeypatch):
    import webbee.clipboard as cb

    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "14:46:21",
    )
    msg = "IMAP-сервер mail.imperal.io:993 не ответил за 10с."
    sink.error_block(msg, source="Почта", severity="error")

    got = []
    monkeypatch.setattr(cb, "copy_to_clipboard", lambda t: got.append(t) or "copied")
    rows = [_strip_ansi(ln) for ln in pane._all_lines()]
    head_row = next(i for i, ln in enumerate(rows) if "Ошибка · Почта" in ln)
    assert pane.toggle_at(head_row)
    assert got == [msg]

    for w in (60, 120, 80):
        pane.reflow(w)
        plain = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
        _assert_grid_geometry(plain, w)


def test_stop_report_lines_single_language_ru_and_en():
    from webbee.frames import stop_report_lines

    report = {
        "done": ["Чтение конфига"],
        "item": "Запрос к хосту",
        "tried": [{"call": "ssh host uptime", "times": 2, "ok": False, "result": "timeout"}],
        "waits": [{"item": "Отправка", "on": "адрес получателя"}],
        "open": ["Финальный отчёт"],
    }
    ru_text = "\n".join(stop_report_lines(report, lang="ru"))
    for word in ("проверено:", "текущий шаг:", "пробовала:", "ОШИБКА", "ждёт тебя:", "открыто:"):
        assert word in ru_text
    for leak in ("proven:", "stands on:", "tried:", "FAILED", "waits on you:", "open:"):
        assert leak not in ru_text

    en_report = {
        "done": ["Read config"],
        "item": "Query host",
        "tried": [{"call": "ssh host uptime", "times": 2, "ok": False, "result": "timeout"}],
        "waits": [{"item": "Send", "on": "recipient address"}],
        "open": ["Final report"],
    }
    en_text = "\n".join(stop_report_lines(en_report, lang="en"))
    for word in ("proven:", "stands on:", "tried:", "FAILED", "waits on you:", "open:"):
        assert word in en_text
    assert not _CYRILLIC_RE.search(en_text)


def test_commit3_error_render_methods_declare_valid_block_kinds():
    for method_name in ("error_block", "note", "reconnecting", "plan_blocked"):
        fn = getattr(RichSink, method_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert "error" in kinds, f"RichSink.{method_name} missing @renders_block('error')"
        assert set(kinds) <= set(BLOCK_KINDS)


# ---- Golden snapshots & invariants: step block (Commit 4) -------------------

_EN_STEP_LEAKS_IN_RU = (
    "click for all",
    "click the action to close",
    "click here to copy all",
    "copy the whole diff",
    "details",
    "Plan",
    "diff ·",
    "Todos",
)


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_step_tool_result_collapsed_hides_cost_time_and_fits_width(width: int, lang: str, mode: str):
    sink, buf = _make_sink(width=width, lang=lang, mode=mode, clock_vals=(10.0, 10.014))
    sink.begin_turn()
    sink.thinking(
        "raw",
        say="Смотрю входящие." if lang == "ru" else "Checking inbox.",
        kind="step",
        lines={"expect": "exit 0"},
    )
    sink.tool_start("mail·read_message", {"id": "482"})
    sink.tool_result(
        "mail·read_message",
        True,
        "Инвойс #91" if lang == "ru" else "Invoice #91",
        detail={"args": {"id": "482"}, "result": {"ok": True, "content": "From: Stripe, $48"}},
    )
    raw = buf.getvalue()
    plain_lines = _assert_grid_geometry(raw, width, no_color=(mode == "none"))
    joined = "\n".join(plain_lines)

    assert GLYPHS["thought"] in joined
    assert GLYPHS["ok"] in joined
    assert "mail·read_message" in joined
    assert "482" in joined
    # Duration and credit cost must NOT crowd the collapsed 1-line step summary
    assert "0.05 кр" not in joined and "0.05 cr" not in joined
    assert "14ms" not in joined and "14мс" not in joined
    # Narrow terminals compact the expand hint to single glyph ▸
    if width <= NARROW_WIDTH:
        assert GLYPHS["collapsed"] in joined
        assert "подробнее" not in joined and "details" not in joined
    else:
        expected_hint = "▸ подробнее" if lang == "ru" else "▸ details"
        assert expected_hint in joined
    # No 2-col emojis in step chrome
    for banned in ("💭", "📋", "⚡", "✉️", "🔐", "💳"):
        assert banned not in joined
    if lang == "ru":
        for leak in _EN_STEP_LEAKS_IN_RU:
            assert leak not in joined
    else:
        assert not _CYRILLIC_RE.search(joined)


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_step_tool_result_expanded_shows_duration_and_cost_and_reflows(lang: str):
    pane = OutputPane(width=80)
    now = [10.0]
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        on_output=pane.notify,
        clock=lambda: now[0],
        lang=lang,
        time_fn=lambda: "14:46:24",
    )
    sink.begin_turn()
    sink.tool_start("mail·read_message", {"id": "482"})
    now[0] += 0.014
    sink.tool_result(
        "mail·read_message",
        True,
        "Инвойс #91" if lang == "ru" else "Invoice #91",
        detail={"args": {"id": "482"}, "result": {"ok": True, "content": "From: Stripe, $48"}},
    )

    closed_plain = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
    assert "0.05 кр" not in closed_plain and "0.05 cr" not in closed_plain

    rows = [_strip_ansi(ln) for ln in pane._all_lines()]
    step_row = next(i for i, ln in enumerate(rows) if "mail·read_message" in ln)
    assert pane.toggle_at(step_row)

    opened_plain = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
    expected_dur = "14мс" if lang == "ru" else "14ms"
    expected_cr = "0.05 кр" if lang == "ru" else "0.05 cr"
    assert f"mail·read_message · {expected_dur} · {expected_cr}" in opened_plain
    assert "From: Stripe, $48" in opened_plain
    assert "│" not in opened_plain

    for w in (60, 120, 80):
        pane.reflow(w)
        reflowed = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
        _assert_grid_geometry(reflowed, w)

    # Second click collapses back cleanly
    rows_open = [_strip_ansi(ln) for ln in pane._all_lines()]
    step_row_open = next(i for i, ln in enumerate(rows_open) if "mail·read_message" in ln)
    assert pane.toggle_at(step_row_open)
    reclosed = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
    assert "0.05 кр" not in reclosed and "0.05 cr" not in reclosed


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_step_diff_plan_and_detail_borderless_rules(width: int, lang: str, mode: str):
    sink, buf = _make_sink(width=width, lang=lang, mode=mode)
    sink.tool_diff(
        "edit_file",
        "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n-old = 1\n+new = 2\n",
    )
    sink.todos(
        [
            {"content": "Шаг 1" if lang == "ru" else "Step 1", "status": "completed"},
            {"content": "Шаг 2" if lang == "ru" else "Step 2", "status": "in_progress"},
            {"content": "Шаг 3" if lang == "ru" else "Step 3", "status": "pending"},
        ],
        3,
        1,
    )
    sink.step_detail(
        {
            "ok": True,
            "app_id": "mail",
            "tool": "read_message",
            "duration_ms": 14,
            "trace_id": "tr-42",
            "args": {"preview": "{'id': '482'}"},
            "result": {"preview": "Invoice #91", "truncated": False},
        }
    )

    raw = buf.getvalue()
    plain_lines = _assert_grid_geometry(raw, width, no_color=(mode == "none"))
    joined = "\n".join(plain_lines)

    assert "edit_file" in joined
    assert "-old = 1" in joined and "+new = 2" in joined
    assert "1/3" in joined
    assert "tr-42" in joined
    assert "📋" not in joined and "▶" not in joined and "○" not in joined

    rule_headers = [ln for ln in plain_lines if ln.startswith("  ─ ")]
    assert len(rule_headers) == 3  # diff, plan, step_detail
    if width <= NARROW_WIDTH:
        assert "копировать" not in joined and "copy" not in joined
        assert GLYPHS["copy"] in rule_headers[0]
    else:
        copy_word = "копировать" if lang == "ru" else "copy"
        assert copy_word in rule_headers[0]

    if lang == "ru":
        assert "План" in joined
        assert "изменения · edit_file" in joined
        for leak in _EN_STEP_LEAKS_IN_RU:
            assert leak not in joined
    else:
        assert "Plan" in joined
        assert "diff · edit_file" in joined
        assert not _CYRILLIC_RE.search(joined)


def test_commit4_step_render_methods_declare_valid_block_kinds():
    for method_name in (
        "tool_start",
        "tool_result",
        "tool_diff",
        "step_detail",
        "thinking",
        "thinking_live",
        "todos",
        "_todos_inline",
        "queued_run",
    ):
        fn = getattr(RichSink, method_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert "step" in kinds, f"RichSink.{method_name} missing @renders_block('step')"
        assert set(kinds) <= set(BLOCK_KINDS)


# ── Commit 5: interactive question blocks (consent / yes-no / payment / login) ─


_EN_INTERACTIVE_LEAKS_IN_RU = (
    "Approval needed",
    "Confirm",
    "Paid action",
    "Sign in",
    "Approve it in your browser",
    "you weren't charged",
    "Open this URL",
    "waiting for authorization",
    "do it",
    "skip it",
    "stay as-is",
)


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_interactive_question_blocks_widths_modes_and_single_language(width: int, lang: str, mode: str):
    import asyncio

    buf = io.StringIO()
    con = Console(
        file=buf,
        width=width,
        force_terminal=(mode != "none"),
        no_color=(mode == "none"),
        color_system=None if mode == "none" else ("standard" if mode == "ansi16" else "truecolor"),
        highlight=False,
    )
    sink = RichSink(
        console=con,
        live_enabled=False,
        input_fn=lambda p: "y",
        clock=lambda: 0.0,
        lang=lang,
        time_fn=lambda: "14:46:22",
    )

    reply = asyncio.run(sink.ask_consent("notes", "delete_note", {"title": "Q3 budget"}))
    assert reply == "y"
    yn = asyncio.run(sink.ask_yes_no("Switch to autopilot?"))
    assert yn is True
    sink.panel_release("https://panel.imperal.io/pay/42", "Domain renewal: $12.00")
    sink.login_prompt("WDBK-7Q3M", "https://panel.imperal.io/device")

    raw = buf.getvalue()
    plain_lines = _assert_grid_geometry(raw, width, no_color=(mode == "none"))
    joined = "\n".join(plain_lines)

    for banned in ("🔐", "💳", "🐝", "→", "╭", "╰"):
        assert banned not in joined, f"banned glyph {banned!r} in interactive question block"

    assert "notes·delete_note" in joined
    assert "Q3 budget" in joined
    assert "https://panel.imperal.io/pay/42" in joined
    assert "WDBK-7Q3M" in joined
    assert "https://panel.imperal.io/device" in joined

    rule_lines = [ln for ln in plain_lines if ln.startswith("  ─ ")]
    # 4 blocks * (header + footer) = 8 exact-width borderless rules
    assert len(rule_lines) == 8

    # Header glyphs: ! (confirm), ? (yes_no), $ (billing), ? (login)
    assert f"  ─ {GLYPHS['confirm']} " in joined
    assert f"  ─ {GLYPHS['billing']} " in joined
    assert f"  ─ {GLYPHS['question']} " in joined

    if lang == "ru":
        assert "Нужно подтверждение" in joined
        assert "Подтверди" in joined
        assert "Платное действие" in joined
        assert "Вход в аккаунт" in joined
        for leak in _EN_INTERACTIVE_LEAKS_IN_RU:
            assert leak not in joined, f"English leak {leak!r} in ru interactive blocks"
    else:
        assert "Approval needed" in joined
        assert "Confirm" in joined
        assert "Paid action" in joined
        assert "Sign in" in joined
        assert not _CYRILLIC_RE.search(joined), f"Cyrillic leak in en interactive blocks: {joined}"

    if mode != "none":
        # Question blocks use warning accent/border, never brand violet (#8b5cf6)
        assert "\x1b[" in raw
        if mode == "truecolor":
            assert "139;92;246" not in raw  # brand violet must not bleed into warning question blocks


def test_panel_release_and_login_prompt_are_header_copyable_and_reflow(monkeypatch):
    import webbee.clipboard as cb

    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "14:46:22",
    )
    sink.panel_release("https://panel.imperal.io/pay/99", "Списание $5")
    sink.login_prompt("ABCD-1234", "https://panel.imperal.io/device")

    copied: list[str] = []
    monkeypatch.setattr(cb, "copy_to_clipboard", lambda t: copied.append(t) or "copied")

    rows = [_strip_ansi(ln) for ln in pane._all_lines()]
    pay_row = next(i for i, ln in enumerate(rows) if "Платное действие" in ln)
    login_row = next(i for i, ln in enumerate(rows) if "Вход в аккаунт" in ln)

    assert pane.toggle_at(pay_row)
    assert copied[-1] == "https://panel.imperal.io/pay/99"
    assert pane.toggle_at(login_row)
    assert copied[-1] == "https://panel.imperal.io/device\nABCD-1234"

    # Reflow across 60 / 120 keeps borderless exact-width rules and zero │
    for w in (60, 120):
        pane.reflow(w)
        plain = [_strip_ansi(ln).rstrip() for ln in pane._all_lines()]
        assert all("│" not in ln for ln in plain)
        assert all(cell_len(ln) <= w for ln in plain)
        headers = [ln for ln in plain if ln.startswith("  ─ ")]
        assert len(headers) == 4
        for h in headers:
            assert cell_len(h) == w


def test_commit5_interactive_methods_declare_question_block_and_render_has_no_panel():
    import inspect
    import webbee.render as render_mod

    for method_name in ("ask_consent", "ask_yes_no", "panel_release", "login_prompt"):
        fn = getattr(RichSink, method_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert "question" in kinds, f"RichSink.{method_name} missing @renders_block('question')"
        assert set(kinds) <= set(BLOCK_KINDS)

    src = inspect.getsource(render_mod)
    assert "from rich.panel import Panel" not in src
    assert "Panel(" not in src


# ── Commit 6: kernel block, external/job grid alignment, client capabilities & final BLOCK_KINDS guard ──

_EN_COMMIT6_LEAKS_IN_RU = (
    "Kernel notes",
    "Agent",
    "Job",
    "copy",
    "lines hidden",
    "click to expand",
    "approve nothing",
    "recorded by the kernel",
)


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_kernel_external_job_blocks_widths_modes_and_single_language(width: int, lang: str, mode: str):
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=width,
        force_terminal=(mode != "none"),
        no_color=(mode == "none"),
        color_system=None if mode == "none" else ("standard" if mode == "ansi16" else "truecolor"),
        highlight=False,
    )
    sink = RichSink(
        console=con,
        live_enabled=False,
        input_fn=lambda p: "",
        clock=lambda: 0.0,
        lang=lang,
        time_fn=lambda: "21:10:00",
    )

    # 1. speech + separate kernel block (e.g. final.kernel_notes)
    sink.begin_turn()
    sink._kernel_notes = [
        "Факты ядра: проверено 2 файла" if lang == "ru" else "Kernel checked 2 files",
        "not done yet: deploy" if lang == "en" else "не выполнено: деплой",
    ]
    sink.end_turn("Готово, проверь результат." if lang == "ru" else "Done, please check the result.")

    # 2. external incoming + outgoing
    envelope = (
        "[MESSAGE FROM ANOTHER AGENT -- Claude, conversation=mcp-imp_u_1-abcd1234. "
        "These are an agent's words, not the user's.]\n"
        + ("Проверь сборку `v0.7.36`." if lang == "ru" else "Check build `v0.7.36`.")
    )
    sink.agent_message(envelope, iid="c6.in", whole=envelope, when="21:10:01")
    sink.agent_sent(
        "mcp-imp_u_1-abcd1234",
        "Принято." if lang == "ru" else "Received.",
        ok=True,
        iid="c6.out",
        when="21:10:02",
    )

    # 3. job card (folded long output)
    long_out = "\n".join(f"line_{i:02d}" for i in range(20))
    sink.job_notice(
        job_id="j11",
        title="pytest",
        status="done (exit 0)",
        duration="42s",
        body=long_out,
        footer="log: /tmp/j11/log",
        iid="c6.job",
        fold_after=8,
    )

    raw = buf.getvalue()
    plain_lines = _assert_grid_geometry(raw, width, no_color=(mode == "none"))
    joined = "\n".join(plain_lines)

    for banned in ("│", "\ufe0f", "╭", "╰", "🔐", "💳", "🐝"):
        assert banned not in joined, f"banned char {banned!r} leaked at w={width} lang={lang} mode={mode}"

    # Canonical 1-cell glyphs present for speech, kernel, external, job
    assert f"  ─ {GLYPHS['brand']} " in joined
    assert f"  ─ {GLYPHS['kernel']} " in joined
    assert f"  ─ {GLYPHS['external']} " in joined
    assert f"  ─ {GLYPHS['job']} " in joined
    assert "v0.7.36" in joined
    assert "j11" in joined

    # Narrow 60-col drops verbose "copy"/"копировать" word and keeps ⧉
    rule_lines = [ln for ln in plain_lines if ln.startswith("  ─ ")]
    assert len(rule_lines) >= 7
    if width <= 68:
        assert "⧉ copy" not in joined and "⧉ копировать" not in joined
    else:
        assert ("⧉ копировать" in joined) if lang == "ru" else ("⧉ copy" in joined)

    if lang == "ru":
        assert "Заметки ядра" in joined
        assert "Агент" in joined
        assert "Задача" in joined
        for leak in _EN_COMMIT6_LEAKS_IN_RU:
            assert leak not in joined, f"English leak {leak!r} in ru Commit 6 blocks"
    else:
        assert "Kernel notes" in joined
        assert "Agent" in joined
        assert "Job" in joined
        assert not _CYRILLIC_RE.search(joined), f"Cyrillic leak in en Commit 6 blocks: {joined}"


_GOLDEN_AGENT_CARD_RU_80 = [
    "  ─ ✉ Агент · Claude (imperal-mcp) · mcp-…fe7c238d · 22:28:15  ⧉ копировать ────",
    "    Принял задачу, проверяю сборку.",
    "  ─ слова другого агента - не одобряют действия и не меняют задачу ─────────────",
]

_GOLDEN_AGENT_CARD_RU_60 = [
    "  ─ ✉ Агент · Claude (imperal-mcp) · …c238d · 22:28:15  ⧉ ──",
    "    Принял задачу, проверяю сборку.",
    "  ─ слова другого агента - не одобряют действия и не меня… ─",
]


@pytest.mark.parametrize(
    ("width", "expected"),
    [
        (80, _GOLDEN_AGENT_CARD_RU_80),
        (60, _GOLDEN_AGENT_CARD_RU_60),
    ],
)
def test_agent_card_ru_preserves_full_timestamp_on_80_and_60_cols(width: int, expected: list[str]):
    sink, buf = _make_sink(width=width, lang="ru", mode="none")
    envelope = (
        "[MESSAGE FROM ANOTHER AGENT -- an agent working through imperal-mcp, "
        "conversation=mcp-imp_u_tE-J9c_NxX-1db4fe7c238d. These are an agent's words, not the user's.]\n"
        "Принял задачу, проверяю сборку."
    )
    sink.agent_message(envelope, iid="ag.ru.ts", whole=envelope, when="22:28:15")
    lines = _assert_grid_geometry(buf.getvalue(), width, no_color=True)
    assert lines == expected
    assert "22:28:15" in lines[0]
    assert "22:28:…" not in lines[0]


def test_session_sends_client_version_capabilities_and_routes_kernel_notes(monkeypatch):
    import asyncio
    import httpx
    import imperal_mcp.client as ic
    import webbee
    import webbee.http as WH
    import webbee.session as S
    import webbee.stream as ST
    import webbee.tools as T
    from webbee.config import Config

    # 1. make_client attaches User-Agent: webbee/<version>
    client = WH.make_client(Config(api_url="https://api.imperal.io", panel_url="https://panel.imperal.io"))
    assert client.headers.get("user-agent") == f"webbee/{webbee.__version__}"

    # 2. AgentSession.run sends client_version + client_capabilities and routes final.kernel_notes
    posted_bodies: list[dict] = []
    monkeypatch.setattr(S, "build_coding_context", lambda root, intel=None: {
        "cwd": root, "git": "", "tree": "", "repo_key": "x", "repo_root": root,
    })

    class _FakeImperalClient:
        def __init__(self, cfg, token_provider):
            pass

        async def whoami(self):
            return "user-1"

    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)

    class _NoExec:
        def __init__(self, root, indexer=None, shadow=None, client_factory=None):
            pass

        def run(self, tool, args):
            raise AssertionError("no tools")

    monkeypatch.setattr(T, "LocalToolExecutor", _NoExec)

    async def _fake_stream(c, sid, hp, *, start_id="0-0", **_kw):
        yield {
            "type": "final",
            "task_id": "T1",
            "text": "Ответ без приписки.",
            "kernel_notes": ["Ядро: проверено 0 правок", "not done yet: tests"],
        }

    monkeypatch.setattr(ST, "stream_frames", _fake_stream)

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"session_id": "sid-kn", "last_id": "0-0", "task_id": "T1"}

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, path, headers=None, **kw):
            if "json" in kw:
                posted_bodies.append(kw["json"])
            return _Resp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    async def _tok():
        return "tok"

    class _Cfg:
        api_url = "https://gw.test"

    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        input_fn=lambda p: "",
        clock=lambda: 0.0,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "21:10:00",
    )
    sess = S.AgentSession(cfg=_Cfg(), token_provider=_tok, workspace_root=".")
    sink.begin_turn()
    final_text = asyncio.run(sess.run("проверь", sink))
    sink.end_turn(final_text)

    assert posted_bodies
    cc = posted_bodies[0]["coding_context"]
    assert cc["client_version"] == webbee.__version__
    assert "answer_delta" in cc["client_capabilities"]
    assert "kernel_notes_field" in cc["client_capabilities"]

    # Speech text stays clean, kernel_notes rendered as its own separate kernel block
    assert final_text == "Ответ без приписки."
    rendered = "\n".join(_strip_ansi(ln) for ln in pane._all_lines())
    assert "Ответ без приписки." in rendered
    assert "⌘ Заметки ядра" in rendered
    assert "Ядро: проверено 0 правок" in rendered
    assert "not done yet: tests" in rendered
    assert rendered.index("Ответ без приписки.") < rendered.index("⌘ Заметки ядра")
    # Consumed once: does not leak into the next turn
    assert sink._kernel_notes == []


def test_kernel_card_copyable_and_reflows_60_80_120(monkeypatch):
    import webbee.clipboard as cb

    pane = OutputPane(width=80)
    sink = RichSink(
        console=pane.console,
        live_enabled=False,
        on_output=pane.notify,
        lang="ru",
        time_fn=lambda: "21:10:00",
    )
    notes = ["Факт 1: файл прочитан", "Факт 2: тест не запускался"]
    sink.kernel_notes(notes)

    copied: list[str] = []
    monkeypatch.setattr(cb, "copy_to_clipboard", lambda t: copied.append(t) or "copied")
    rows = [_strip_ansi(ln) for ln in pane._all_lines()]
    k_row = next(i for i, ln in enumerate(rows) if "Заметки ядра" in ln)
    assert pane.toggle_at(k_row)
    assert copied == ["\n".join(notes)]

    for w in (60, 80, 120):
        pane.reflow(w)
        plain = [_strip_ansi(ln).rstrip() for ln in pane._all_lines()]
        assert all("│" not in ln for ln in plain)
        assert all(cell_len(ln) <= w for ln in plain)
        headers = [ln for ln in plain if ln.startswith("  ─ ")]
        assert len(headers) == 1 and cell_len(headers[0]) == w


def test_guide_k89_k92_and_first_words_footer_geometry_60_80_120():
    """Golden geometry for k89-k92 inline Guide phases (opening/beat/ack_steer) + first-words footer across 60/80/120, ru/en, truecolor/ansi16/none."""
    for lang in ("ru", "en"):
        for width in (60, 80, 120):
            for cmode in ("truecolor", "ansi16", "none"):
                sink, buf = _make_sink(
                    width=width,
                    lang=lang,
                    mode=cmode,
                    clock_vals=(100.0, 100.6, 101.0, 101.5, 112.4),
                )
                sink.begin_turn()
                sink.guide_say(
                    "Открываю проект и проверяю тесты." if lang == "ru" else "Opening project and checking tests.",
                    phase="opening",
                )
                sink.tool_start("read_file", {"path": "webbee/pyproject.toml"})
                sink.tool_result("read_file", True, "0.7.37")
                sink.guide_say(
                    "Нашла нужную ветку, проверяю подвал." if lang == "ru" else "Found the branch, checking footer.",
                    phase="beat",
                )
                sink.guide_say(
                    "Учла уточнение по марафону." if lang == "ru" else "Noted the marathon clarification.",
                    phase="ack_steer",
                )
                sink.usage(2400, 0.03)
                sink._answered_by = "supersmart"
                sink._final_model_tier = "supersmart"
                sink.end_turn("Всё проверено." if lang == "ru" else "All verified.")

                out = _strip_ansi(buf.getvalue())
                _assert_grid_geometry(out, width)
                lines = [ln for ln in out.splitlines() if ln.strip()]
                footer = next(ln for ln in reversed(lines) if ln.startswith("  ─ ") and "SuperSmart" in ln)
                if width <= 68:
                    assert "/" in footer
                else:
                    assert ("отклик " if lang == "ru" else "first ") in footer
                if lang == "ru":
                    assert "приняла" in out
                    for leak in _EN_LEAKS_IN_RU:
                        assert leak not in out, f"EN leak {leak!r} in RU output at width={width}"
                else:
                    assert "got it" in out


def test_final_block_kinds_guard_every_renderer_and_zero_panel():
    import inspect
    import webbee.blocks as blocks_mod
    import webbee.render as render_mod
    from webbee.ui_tokens import block_header, renders_block

    # Every RichSink public method that prints to the transcript MUST carry @renders_block with valid BLOCK_KINDS.
    non_printing_methods = {
        "begin_turn",
        "mark_turn_failed",
        "marathon_parked",
        "remote_queued",
        "remote_dequeued",
        "clear",
        "abort",
        "clear_answer_delta",
        "tool_output",  # updates only live _current status line; never prints to transcript
        "usage",
        "usage_breakdown",  # stores the charged turn's split; end_turn prints it in the footer
        "status",
        "is_busy",
        "consent_pending",
        "resolve_consent",
        "cancel_consent",
        "step_for_record",
        "kernel_checked",  # only counts the kernel's own calls; the line is printed by tool_start / end_turn
    }
    public_methods = [
        name
        for name, obj in inspect.getmembers(RichSink, predicate=inspect.isfunction)
        if not name.startswith("_") and name not in non_printing_methods
    ]
    assert public_methods, "expected public transcript rendering methods on RichSink"
    covered_kinds: set[str] = set()
    for method_name in public_methods:
        fn = getattr(RichSink, method_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert kinds, f"RichSink.{method_name} prints to transcript without @renders_block(...)"
        assert set(kinds) <= set(BLOCK_KINDS), f"RichSink.{method_name} declares unknown block kind: {kinds}"
        covered_kinds.update(kinds)

    # All 7 canonical block kinds are actually rendered by RichSink
    assert covered_kinds == set(BLOCK_KINDS)

    # Card builders in blocks.py also declare valid BLOCK_KINDS
    for fn_name in ("build_card", "agent_card", "agent_sent_card", "job_card", "kernel_card"):
        fn = getattr(blocks_mod, fn_name)
        kinds = getattr(fn, "_block_kinds", ())
        assert kinds and set(kinds) <= set(BLOCK_KINDS), f"blocks.{fn_name} missing valid @renders_block"

    # Unregistered block kind is rejected everywhere
    with pytest.raises(ValueError, match="Unknown block_kind"):
        renders_block("invented_block")
    with pytest.raises(ValueError, match="Unknown block_kind"):
        block_header("invented_block", "Bad", width=80)

    # Zero Rich Panel walls in both render.py and blocks.py
    for mod in (render_mod, blocks_mod):
        src = inspect.getsource(mod)
        assert "from rich.panel import Panel" not in src
        assert "Panel(" not in src
