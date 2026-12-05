"""Unified terminal grid design tokens, glyphs, and borderless rule primitives.

Implements ``terminal-grid-v2`` for Webbee:
- 7 canonical block kinds (``BLOCK_KINDS``) with zero vertical ``│`` borders
  so terminal drag-copy always stays clean.
- Dual-contrast palette readable on BOTH dark (#09090b/#18181b) and light
  (#f6f7f9/#ffffff) terminals, with dedicated ``brand`` (Webbee speech)
  distinct from ``warning`` (only items waiting on the user).
- Automatic fallback to 16-color ANSI and plain ``NO_COLOR`` output.
- Strictly 1-cell-wide, non-VS16, non-ambiguous glyphs (``GLYPHS``) so header
  and footer rules align to the exact terminal width ``W``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.padding import Padding
from rich.text import Text

BLOCK_KINDS: tuple[str, ...] = (
    "speech",
    "question",
    "error",
    "step",
    "external",
    "job",
    "kernel",
)

NARROW_WIDTH: int = 68
HEADER_INDENT: int = 2
BODY_INDENT: int = 4

# Every glyph here is strictly 1 code point, 1 terminal cell wide, East Asian
# Width in ("N", "Na"), and free of VS16 (U+FE0F). Enforced by test_ui_tokens.py.
GLYPHS: dict[str, str] = {
    "user": "❯",       # U+276F
    "brand": "✦",      # U+2726
    "guide": "✧",      # U+2727 -- the Guide: Webbee's sibling star, never her gold
    "thought": "›",    # U+203A
    "collapsed": "▸",  # U+25B8
    "expanded": "▾",   # U+25BE
    "ok": "✓",         # U+2713
    "fail": "✗",       # U+2717
    "question": "?",   # U+003F
    "confirm": "!",    # U+0021
    "billing": "$",    # U+0024
    "warn": "⚠",       # U+26A0 (strictly no U+FE0F)
    "pause": "⏸",      # U+23F8
    "kernel": "⌘",     # U+2318
    "external": "✉",   # U+2709 (strictly no U+FE0F)
    "job": "⚙",        # U+2699
    "copy": "⧉",       # U+29C9
}

# Dual-contrast truecolor/256 hex values verified >= 3.0 WCAG contrast on both
# dark (#09090b / #18181b) and light (#f6f7f9 / #ffffff) terminal backgrounds.
PALETTE_HEX: dict[str, str] = {
    "muted": "#71717a",
    "border_subtle": "#71717a",
    "brand": "#bf8000",          # Webbee signature gold (distinct from orange warning)
    "guide": "#7c3aed",          # the Guide's own violet: not Webbee's gold, not a log's gray (owner 2026-12-05)
    "warning": "#ea580c",
    "warning_border": "#ea580c",
    "danger": "#dc2626",
    "danger_border": "#dc2626",
    "success": "#16a34a",
    "info": "#3b82f6",
    "info_bold": "#3b82f6",
    "accent": "#0891b2",
    "accent_border": "#0891b2",
    # Model tier semantic hues (Smart / SuperSmart / UltraSmart)
    "tier_webbeesmart": "#0d9488",
    "tier_supersmart": "#3b82f6",
    "tier_ultrasmart": "#c026d3",
    # Mode semantic hues (matching toolbar/composer ❯: default / plan / autopilot)
    "mode_default": "#0891b2",
    "mode_plan": "#8b5cf6",
    "mode_autopilot": "#bf8000",
}

_STYLES_TRUECOLOR: dict[str, str] = {
    "text": "",
    "muted": "#71717a",
    "border_subtle": "#71717a",
    "brand": "bold #bf8000",
    "guide": "bold #7c3aed",
    "warning": "bold #ea580c",
    "warning_border": "#ea580c",
    "danger": "bold #dc2626",
    "danger_border": "#dc2626",
    "success": "bold #16a34a",
    "info": "#3b82f6",
    "info_bold": "bold #3b82f6",
    "accent": "bold #0891b2",
    "accent_border": "#0891b2",
    "tier_webbeesmart": "#0d9488",
    "tier_webbeesmart_bold": "bold #0d9488",
    "tier_supersmart": "#3b82f6",
    "tier_supersmart_bold": "bold #3b82f6",
    "tier_ultrasmart": "#c026d3",
    "tier_ultrasmart_bold": "bold #c026d3",
    "mode_default": "bold #0891b2",
    "mode_plan": "bold #8b5cf6",
    "mode_autopilot": "bold #bf8000",
}

_STYLES_ANSI16: dict[str, str] = {
    "text": "",
    "muted": "dim",
    "border_subtle": "dim",
    "brand": "bold yellow",
    "guide": "bold magenta",
    "warning": "bold bright_red",
    "warning_border": "bright_red",
    "danger": "bold red",
    "danger_border": "red",
    "success": "bold green",
    "info": "blue",
    "info_bold": "bold blue",
    "accent": "bold cyan",
    "accent_border": "cyan",
    "tier_webbeesmart": "cyan",
    "tier_webbeesmart_bold": "bold cyan",
    "tier_supersmart": "blue",
    "tier_supersmart_bold": "bold blue",
    "tier_ultrasmart": "magenta",
    "tier_ultrasmart_bold": "bold magenta",
    "mode_default": "bold cyan",
    "mode_plan": "bold magenta",
    "mode_autopilot": "bold yellow",
}

TIER_DISPLAY_NAMES: dict[str, str] = {
    "webbeesmart": "Smart",
    "supersmart": "SuperSmart",
    "ultrasmart": "UltraSmart",
}


def tier_role(tier: str, *, bold: bool = False) -> str:
    """Map a model tier identifier to its semantic color role."""
    key = (tier or "").strip().lower()
    if key == "supersmart":
        base = "tier_supersmart"
    elif key == "ultrasmart":
        base = "tier_ultrasmart"
    else:
        base = "tier_webbeesmart"
    return f"{base}_bold" if bold else base


def tier_display_name(tier: str) -> str:
    """Human-facing label for a model tier (Smart / SuperSmart / UltraSmart)."""
    key = (tier or "").strip().lower()
    return TIER_DISPLAY_NAMES.get(key, tier.strip() if tier else "")


def mode_role(mode: str) -> str:
    """Map an execution mode ('default' | 'plan' | 'autopilot') to its semantic color role."""
    key = (mode or "").strip().lower()
    if key == "plan":
        return "mode_plan"
    if key == "autopilot":
        return "mode_autopilot"
    return "mode_default"

# Semantic role mapping for each of the 7 block kinds.
BLOCK_ROLE_MAP: dict[str, tuple[str, str]] = {
    # block_kind -> (header_accent_role, rule_border_role)
    "speech": ("brand", "border_subtle"),
    "question": ("warning", "warning_border"),
    "error": ("danger", "danger_border"),
    "step": ("info", "border_subtle"),
    "external": ("accent", "accent_border"),
    "job": ("info_bold", "info"),
    "kernel": ("info", "border_subtle"),
}


def is_narrow(width: int) -> bool:
    """True when the terminal width is narrow (<= 68 cols, e.g. 60 cols)."""
    return width <= NARROW_WIDTH


def resolve_color_mode(
    console: Console | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Return ``'none'``, ``'ansi16'``, or ``'truecolor'`` for the active terminal."""
    environ = os.environ if env is None else env
    if environ.get("NO_COLOR"):
        return "none"
    if console is not None:
        if getattr(console, "no_color", False):
            return "none"
        cs = getattr(console, "color_system", None)
        if cs is None:
            return "none"
        if cs == "standard":
            return "ansi16"
        return "truecolor"
    return "truecolor"


def style_for(
    role: str,
    *,
    console: Console | None = None,
    color_mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve a semantic token role to a Rich style string for the terminal mode."""
    mode = color_mode or resolve_color_mode(console, env=env)
    if mode == "none":
        return ""
    if mode == "ansi16":
        return _STYLES_ANSI16.get(role, "")
    return _STYLES_TRUECOLOR.get(role, "")


def _truncate_text_cells(text: Text, max_cells: int) -> Text:
    """Return a copy of ``text`` truncated with ``…`` so its cell width <= ``max_cells``."""
    if max_cells <= 0:
        return Text("")
    if text.cell_len <= max_cells:
        return text.copy()
    if max_cells == 1:
        return Text("…")
    out = text.copy()
    out.truncate(max_cells, overflow="ellipsis")
    # Rich's truncate is character/cell-aware; guard edge cases with exact cell loop.
    while out.cell_len > max_cells and len(out) > 1:
        out = out[:-2]
        out.append("…")
    return out


def _single_line(text: Text) -> Text:
    """Collapse any embedded newlines/CRs into single spaces so rules never wrap."""
    raw = text.plain
    if "\n" not in raw and "\r" not in raw:
        return text.copy()
    cleaned = Text()
    for span_text, span_style in ((raw.replace("\r", " ").replace("\n", " "), text.style),):
        cleaned.append(span_text, style=span_style)
    return cleaned


def rule_line(
    label: Text | str,
    *,
    width: int,
    border_role: str = "border_subtle",
    label_role: str = "muted",
    trailing: Text | str | None = None,
    console: Console | None = None,
    color_mode: str | None = None,
    env: Mapping[str, str] | None = None,
    indent: int = HEADER_INDENT,
) -> Text:
    """Build a single-line borderless rule whose exact visual width equals ``width``.

    Shape: ``  ─ <label>[  <trailing>] ────────...``
    Guarantees ``"\\n" not in line.plain`` and ``cell_len(line.plain) == width``
    for any ``width >= 10``.
    """
    w = max(10, int(width))
    b_style = style_for(border_role, console=console, color_mode=color_mode, env=env)
    l_style = style_for(label_role, console=console, color_mode=color_mode, env=env)

    prefix_str = (" " * indent) + "─ "
    prefix_w = cell_len(prefix_str)

    lbl = label.copy() if isinstance(label, Text) else Text(str(label), style=l_style)
    lbl = _single_line(lbl)

    trail: Text | None = None
    if trailing is not None:
        t_obj = trailing.copy() if isinstance(trailing, Text) else Text(str(trailing), style=l_style)
        t_obj = _single_line(t_obj)
        if t_obj.cell_len > 0:
            trail = t_obj

    # Reserve at least " ─" (2 cells) at the right edge when width permits.
    min_right = 2
    avail = max(1, w - prefix_w - min_right)

    if trail is not None:
        sep = "  "
        # If trail alone leaves too little space for label, drop trail gracefully on extreme widths.
        if trail.cell_len + len(sep) + 4 <= avail:
            max_lbl = avail - trail.cell_len - len(sep)
            lbl = _truncate_text_cells(lbl, max_lbl)
        else:
            trail = None
            lbl = _truncate_text_cells(lbl, avail)
    else:
        lbl = _truncate_text_cells(lbl, avail)

    line = Text(no_wrap=True, overflow="crop")
    line.append(prefix_str, style=b_style)
    line.append_text(lbl)
    if trail is not None:
        line.append("  ")
        line.append_text(trail)

    rem = w - line.cell_len
    if rem >= 2:
        line.append(" " + ("─" * (rem - 1)), style=b_style)
    elif rem == 1:
        line.append("─", style=b_style)
    elif rem < 0:
        line = _truncate_text_cells(line, w)
        if line.cell_len < w:
            line.append("─" * (w - line.cell_len), style=b_style)

    return line


def block_header(
    block_kind: str,
    title: str,
    *,
    width: int,
    glyph_key: str | None = None,
    meta: str = "",
    action: str = "",
    accent_role: str | None = None,
    border_role: str | None = None,
    console: Console | None = None,
    color_mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Text:
    """Render a canonical 1-line header for one of the 7 ``BLOCK_KINDS``."""
    if block_kind not in BLOCK_KINDS:
        raise ValueError(f"Unknown block_kind {block_kind!r}; expected one of {BLOCK_KINDS}")
    default_accent, default_border = BLOCK_ROLE_MAP[block_kind]
    a_style = style_for(accent_role or default_accent, console=console, color_mode=color_mode, env=env)
    m_style = style_for("muted", console=console, color_mode=color_mode, env=env)

    label = Text()
    if glyph_key:
        glyph = GLYPHS[glyph_key]
        label.append(f"{glyph} ", style=a_style)
    label.append(title, style=a_style)
    if meta:
        label.append(f" · {meta}", style=m_style)

    trailing = Text(action, style=m_style) if action else None
    return rule_line(
        label,
        width=width,
        border_role=border_role or default_border,
        trailing=trailing,
        console=console,
        color_mode=color_mode,
        env=env,
    )


def block_footer(
    block_kind: str,
    summary: str,
    *,
    width: int,
    trailing: str = "",
    badge: tuple[str, str] | None = None,
    border_role: str | None = None,
    summary_role: str = "muted",
    console: Console | None = None,
    color_mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Text:
    """Render a canonical 1-line footer for one of the 7 ``BLOCK_KINDS``."""
    if block_kind not in BLOCK_KINDS:
        raise ValueError(f"Unknown block_kind {block_kind!r}; expected one of {BLOCK_KINDS}")
    _, default_border = BLOCK_ROLE_MAP[block_kind]
    s_style = style_for(summary_role, console=console, color_mode=color_mode, env=env)
    m_style = style_for("muted", console=console, color_mode=color_mode, env=env)
    t_style = style_for(
        "warning" if block_kind == "question" else "muted",
        console=console,
        color_mode=color_mode,
        env=env,
    )
    label = Text()
    if badge and badge[0]:
        b_text, b_role = badge
        label.append(b_text, style=style_for(b_role, console=console, color_mode=color_mode, env=env))
        if summary or trailing:
            label.append(" · ", style=m_style)
    if summary and trailing:
        label.append(summary, style=s_style)
        label.append(" · ", style=m_style)
        label.append(trailing, style=t_style)
    elif trailing:
        label.append(trailing, style=t_style)
    elif summary:
        label.append(summary, style=s_style)
    return rule_line(
        label,
        width=width,
        border_role=border_role or default_border,
        trailing=None,
        console=console,
        color_mode=color_mode,
        env=env,
    )


def format_credits(credits: float | int) -> str:
    """Format positive credit amount for footers/details; empty string when <= 0."""
    try:
        val = float(credits or 0)
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    if val >= 0.005:
        return f"{val:.2f}"
    return f"{val:.4f}".rstrip("0").rstrip(".")


def renders_block(*kinds: str):
    """Mark a renderer method with one or more canonical ``BLOCK_KINDS``."""
    if not kinds:
        raise ValueError("renders_block requires at least one block kind")
    for k in kinds:
        if k not in BLOCK_KINDS:
            raise ValueError(f"Unknown block_kind {k!r}; expected one of {BLOCK_KINDS}")

    def _decorator(fn):
        fn._block_kinds = tuple(kinds)
        return fn

    return _decorator


@dataclass
class GridHeader:
    """Reflow-safe 1-line borderless block header (measures width at print time)."""

    block_kind: str
    title: str
    glyph_key: str | None = None
    meta: str = ""
    action: str = ""
    action_narrow: str = ""
    accent_role: str | None = None
    border_role: str | None = None
    color_mode: str | None = None

    def __post_init__(self) -> None:
        if self.block_kind not in BLOCK_KINDS:
            raise ValueError(f"Unknown block_kind {self.block_kind!r}; expected one of {BLOCK_KINDS}")

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        width = options.max_width
        action = (self.action_narrow or self.action) if is_narrow(width) else self.action
        yield block_header(
            self.block_kind,
            self.title,
            width=width,
            glyph_key=self.glyph_key,
            meta=self.meta,
            action=action,
            accent_role=self.accent_role,
            border_role=self.border_role,
            console=console,
            color_mode=self.color_mode,
        )


@dataclass
class GridFooter:
    """Reflow-safe 1-line borderless block footer (measures width at print time)."""

    block_kind: str
    summary: str
    summary_narrow: str = ""
    trailing: str = ""
    badge: tuple[str, str] | None = None
    border_role: str | None = None
    summary_role: str = "muted"
    color_mode: str | None = None

    def __post_init__(self) -> None:
        if self.block_kind not in BLOCK_KINDS:
            raise ValueError(f"Unknown block_kind {self.block_kind!r}; expected one of {BLOCK_KINDS}")

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        width = options.max_width
        summary = (self.summary_narrow or self.summary) if is_narrow(width) else self.summary
        yield block_footer(
            self.block_kind,
            summary,
            width=width,
            trailing=self.trailing,
            badge=self.badge,
            border_role=self.border_role,
            summary_role=self.summary_role,
            console=console,
            color_mode=self.color_mode,
        )


@dataclass
class GridBlock:
    """Borderless 7-block renderable: header rule + 4-space indented body + optional footer rule."""

    block_kind: str
    title: str
    body: object
    glyph_key: str | None = None
    meta: str = ""
    action: str = ""
    action_narrow: str = ""
    footer: str = ""
    footer_narrow: str = ""
    footer_trailing: str = ""
    accent_role: str | None = None
    border_role: str | None = None
    color_mode: str | None = None

    def __post_init__(self) -> None:
        if self.block_kind not in BLOCK_KINDS:
            raise ValueError(f"Unknown block_kind {self.block_kind!r}; expected one of {BLOCK_KINDS}")

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        width = options.max_width
        narrow = is_narrow(width)
        action = (self.action_narrow or self.action) if narrow else self.action
        yield block_header(
            self.block_kind,
            self.title,
            width=width,
            glyph_key=self.glyph_key,
            meta=self.meta,
            action=action,
            accent_role=self.accent_role,
            border_role=self.border_role,
            console=console,
            color_mode=self.color_mode,
        )
        if self.body is not None:
            yield Padding(self.body, (0, 0, 0, BODY_INDENT))
        foot_text = (self.footer_narrow or self.footer) if narrow else self.footer
        if foot_text or self.footer_trailing:
            yield block_footer(
                self.block_kind,
                foot_text,
                width=width,
                trailing=self.footer_trailing,
                border_role=self.border_role,
                console=console,
                color_mode=self.color_mode,
            )
