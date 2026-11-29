"""Guards for terminal-grid-v2 tokens, dual-contrast palette, 1-cell glyphs, and borderless rules."""
from __future__ import annotations

import io
import unicodedata

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from webbee.ui_tokens import (
    BLOCK_KINDS,
    BLOCK_ROLE_MAP,
    GLYPHS,
    NARROW_WIDTH,
    PALETTE_HEX,
    GridBlock,
    block_footer,
    block_header,
    is_narrow,
    resolve_color_mode,
    rule_line,
    style_for,
)


def _hex_to_rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def _rel_luminance(hex_color: str) -> float:
    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (_lin(v) for v in _hex_to_rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _wcag_contrast(fg: str, bg: str) -> float:
    l1 = _rel_luminance(fg)
    l2 = _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_block_kinds_and_role_separation():
    assert BLOCK_KINDS == ("speech", "question", "error", "step", "external", "job", "kernel")
    assert set(BLOCK_ROLE_MAP.keys()) == set(BLOCK_KINDS)

    # Speech (Webbee brand) and question (waiting for human) MUST NOT share a role or color.
    speech_accent, speech_border = BLOCK_ROLE_MAP["speech"]
    question_accent, question_border = BLOCK_ROLE_MAP["question"]
    assert speech_accent == "brand"
    assert speech_border == "border_subtle"
    assert question_accent == "warning"
    assert question_border == "warning_border"
    assert PALETTE_HEX[speech_accent] != PALETTE_HEX[question_accent]
    assert style_for("brand", color_mode="ansi16") != style_for("warning", color_mode="ansi16")
    assert style_for("brand", color_mode="truecolor") != style_for("warning", color_mode="truecolor")


def test_palette_dual_contrast_dark_and_light():
    dark_bgs = ("#09090b", "#18181b")
    light_bgs = ("#f6f7f9", "#ffffff")
    for role, hex_color in PALETTE_HEX.items():
        for bg in dark_bgs + light_bgs:
            ratio = _wcag_contrast(hex_color, bg)
            assert ratio >= 3.0, f"role={role} ({hex_color}) contrast vs {bg} is {ratio:.2f} < 3.0"


def test_text_role_always_terminal_default():
    for mode in ("truecolor", "ansi16", "none"):
        assert style_for("text", color_mode=mode) == ""


def test_color_modes_no_color_and_ansi16():
    # NO_COLOR env overrides everything
    con_tc = Console(file=io.StringIO(), force_terminal=True, color_system="truecolor", width=80)
    assert resolve_color_mode(con_tc, env={"NO_COLOR": "1"}) == "none"
    assert style_for("brand", console=con_tc, env={"NO_COLOR": "1"}) == ""
    assert style_for("warning", console=con_tc, env={"NO_COLOR": "1"}) == ""

    # Console with no_color / color_system=None
    con_plain = Console(file=io.StringIO(), no_color=True, width=80)
    assert resolve_color_mode(con_plain, env={}) == "none"

    # 16-color standard terminal
    con_16 = Console(file=io.StringIO(), force_terminal=True, color_system="standard", width=80)
    assert resolve_color_mode(con_16, env={}) == "ansi16"
    ansi_accents = {
        style_for(r, console=con_16, env={})
        for r in ("brand", "warning", "danger", "success", "info_bold", "accent")
    }
    assert len(ansi_accents) == 6
    assert all("#" not in s for s in ansi_accents)

    # Truecolor terminal
    assert resolve_color_mode(con_tc, env={}) == "truecolor"
    assert "#" in style_for("brand", console=con_tc, env={})


def test_glyphs_strict_single_cell_invariants():
    assert len(GLYPHS) >= 16
    for key, glyph in GLYPHS.items():
        assert len(glyph) == 1, f"{key!r}: {glyph!r} has len {len(glyph)} != 1"
        assert cell_len(glyph) == 1, f"{key!r}: {glyph!r} has cell_len {cell_len(glyph)} != 1"
        eaw = unicodedata.east_asian_width(glyph)
        assert eaw in ("N", "Na"), f"{key!r}: {glyph!r} has East Asian Width {eaw!r}"
        assert "\ufe0f" not in glyph, f"{key!r}: {glyph!r} contains VS16"


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("kind", BLOCK_KINDS)
def test_header_and_footer_exact_width_all_blocks(kind: str, width: int):
    glyph_for_kind = {
        "speech": "brand",
        "question": "question",
        "error": "fail",
        "step": "ok",
        "external": "external",
        "job": "job",
        "kernel": "kernel",
    }[kind]
    hdr = block_header(
        kind,
        f"Заголовок {kind} с длинным описанием проверки сетки",
        width=width,
        glyph_key=glyph_for_kind,
        meta="14:46:21",
        action=f"{GLYPHS['copy']} копировать" if not is_narrow(width) else GLYPHS["copy"],
        color_mode="truecolor",
    )
    assert "\n" not in hdr.plain
    assert cell_len(hdr.plain) == width
    assert "│" not in hdr.plain

    ftr = block_footer(
        kind,
        "2.8с · 2 действия · 420 ток · 0.10 cr",
        width=width,
        trailing="ждёт ответа" if kind == "question" else "",
        color_mode="truecolor",
    )
    assert "\n" not in ftr.plain
    assert cell_len(ftr.plain) == width
    assert "│" not in ftr.plain


def test_rule_line_collapses_newlines_and_handles_long_labels():
    line = rule_line("first line\nsecond line " + ("x" * 100), width=60, trailing="⧉ copy")
    assert "\n" not in line.plain
    assert cell_len(line.plain) == 60
    assert "…" in line.plain


@pytest.mark.parametrize("width", [60, 80, 120])
@pytest.mark.parametrize("mode", ["truecolor", "ansi16", "none"])
def test_grid_block_renders_borderless_and_respects_narrow(width: int, mode: str):
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=width,
        force_terminal=(mode != "none"),
        no_color=(mode == "none"),
        color_system=None if mode == "none" else ("standard" if mode == "ansi16" else "truecolor"),
    )
    blk = GridBlock(
        block_kind="question",
        title="Нужен твой ответ",
        glyph_key="question",
        meta="14:46:22",
        action=f"{GLYPHS['copy']} копировать",
        action_narrow=GLYPHS["copy"],
        body=Text("Выбери вариант 1 или 2."),
        footer="2.8с · 2 действия · 0.10 cr",
        footer_narrow="2.8с · 2 действ.",
        footer_trailing="ждёт ответа",
        color_mode=mode,
    )
    con.print(blk)
    raw = buf.getvalue()
    assert "│" not in raw
    if mode == "none":
        assert "\x1b[" not in raw
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(lines) >= 3
    if width <= NARROW_WIDTH:
        assert "копировать" not in lines[0]
        assert "2 действ." in lines[-1]
    else:
        assert "копировать" in lines[0]
        assert "2 действия" in lines[-1]


def test_unknown_block_kind_rejected():
    with pytest.raises(ValueError, match="Unknown block_kind"):
        block_header("banner_custom", "Oops", width=80)
    with pytest.raises(ValueError, match="Unknown block_kind"):
        block_footer("banner_custom", "Oops", width=80)
    with pytest.raises(ValueError, match="Unknown block_kind"):
        GridBlock(block_kind="banner_custom", title="Oops", body=Text("x"))
