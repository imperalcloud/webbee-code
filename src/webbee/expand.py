"""A transcript record that a click opens and closes in place.

The owner, 2026-11-26: under her comments she runs commands, reads and writes -- and each of it was one cut line,
two at most; only a diff was seen, and not whole. A click on an action's line now opens what the client itself
holds of it: the whole command or arguments and the whole result, as plain lines with no frame around them, so a
drag copies exactly the text. A second click closes it. The record carries its own detail -- no table of line
numbers beside the transcript to keep in step with it."""
from collections import deque

from rich.text import Text

from webbee import i18n
from webbee.ui_tokens import BODY_INDENT, GLYPHS, style_for

_HELD_MAX = 300                 # actions whose whole detail stays in memory; an older one says it is gone
_held = deque()


class Expandable:
    """``closed`` is what the record always shows; ``opened`` builds what a click adds under it."""

    def __init__(self, closed, opened=None, whole=None):
        self.closed = closed
        self._opened = opened
        self._whole = whole          # () -> the block's own text, for a click on the opened block's head line
        self._closed_rows = 0        # lines the closed part took when it was last drawn
        self.open = False
        if opened is not None:
            _held.append(self)
            while len(_held) > _HELD_MAX:
                _held.popleft()._opened = _gone

    def toggle(self) -> bool:
        self.open = not self.open
        return self.open

    def copy_text(self, row: int) -> str:
        """The block's whole text when the click is on the opened block's HEAD line (the first line under the
        action's own); "" anywhere else -- there a click opens or closes."""
        if self.open and self._whole is not None and self._closed_rows and row == self._closed_rows:
            try:
                return str(self._whole() or "")
            except Exception:
                return ""
        return ""

    def __rich_console__(self, console, options):
        self._closed_rows = len(console.render_lines(self.closed, options, pad=False))
        yield self.closed
        if self.open and self._opened is not None:
            yield self._opened()


_RULE = "─" * 44


class _StyledBlock:
    """Reflow-safe, theme-aware opened block: resolves semantic roles at print time so NO_COLOR emits 0 ANSI."""

    def __init__(self, head: str, build_parts, left: int):
        self._head = head
        self._build_parts = build_parts
        self._left = left

    def __rich_console__(self, console, options):
        from rich.padding import Padding

        muted = style_for("muted", console=console)
        border = style_for("border_subtle", console=console)
        parts = self._build_parts(console)
        yield Padding(Text(self._head, style=muted), (0, 0, 0, self._left))
        for p in parts:
            yield Padding(p, (0, 0, 0, self._left + 2))
        rule_w = max(8, min(len(_RULE), options.max_width - self._left))
        yield Padding(Text("─" * rule_w, style=border), (0, 0, 0, self._left))


def _block(head: str, parts, left: int):
    """One opened block on one grid: a head line, the parts each kept at the same left edge -- a line too long for
    the terminal wraps UNDER its own start, never back to the screen's edge -- and a closing rule, so where the
    block begins and ends is plain however long it is."""
    if callable(parts):
        return _StyledBlock(head, parts, left)
    return _StyledBlock(head, lambda _console: parts, left)


def _fmt_step_duration(duration_ms, lang: str) -> str:
    try:
        ms = int(duration_ms or 0)
    except (TypeError, ValueError):
        ms = 0
    if ms <= 0:
        return "<1мс" if lang == "ru" else "<1ms"
    return i18n.fmt_duration(ms / 1000.0, lang=lang)


def _fmt_step_meta(tool: str, duration_ms, cost_cr, lang: str, clean) -> str:
    parts = [clean(tool)]
    if duration_ms is not None:
        parts.append(_fmt_step_duration(duration_ms, lang))
    if cost_cr is not None:
        try:
            parts.append(i18n.t("footer_credits", lang=lang, credits=f"{float(cost_cr):.2f}"))
        except (TypeError, ValueError):
            pass
    return " · ".join(p for p in parts if p)


class Copyable:
    """A transcript record a click copies WHOLE, as it was written: the head of an answer carries the answer's
    own text. A drag over a drawn answer can only copy what the terminal shows (wrapped lines, a list's drawn
    bullets, a table's frame); the click gives the text itself, with nothing added."""

    def __init__(self, shown, copy_text: str):
        self.shown = shown
        self.copy_text = copy_text

    def __rich_console__(self, console, options):
        yield self.shown


class HeaderCopyable(Copyable):
    """A ``Copyable`` record where ONLY clicking row 0 (the header carrying ``⧉ copy``) copies the payload;
    clicking body rows returns ``""`` so non-expandable short blocks stay inert on body click."""

    def __init__(self, shown, copy_payload: str):
        self.shown = shown
        self._raw_copy = str(copy_payload or "")

    def copy_text(self, row: int) -> str:
        return self._raw_copy if row == 0 else ""


def _gone(lang: str | None = None):
    active = i18n.resolve_lang(explicit=lang)
    return _block(f"{GLYPHS['expanded']} {i18n.t('expand_gone', lang=active, max=_HELD_MAX)}", [], BODY_INDENT)


def _text(text: str, clean) -> str:
    return clean(text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")).rstrip("\n")


def step_body(tool: str, args, result, clean, *, duration_ms=None, cost_cr=None, lang: str | None = None):
    """The whole of one local action: step meta (tool · duration · cost cr), what was asked (a command as it was
    written, other arguments by name) and all the client holds of the result. ``clean`` strips terminal escapes --
    the content is a tool's, untrusted; a tab becomes four spaces, so columns stand where the tool put them."""
    active = i18n.resolve_lang(explicit=lang)
    a = args if isinstance(args, dict) else {}
    r = result if isinstance(result, dict) else {}
    content = _text(str(r.get("content") or ""), clean)
    n = content.count("\n") + 1 if content else 0
    lines_lbl = i18n.t("expand_lines_one" if n == 1 else "expand_lines_many", lang=active, count=n)
    head = (
        f"{GLYPHS['expanded']} {clean(tool)} · {lines_lbl} · "
        f"{GLYPHS['copy']} {i18n.t('expand_copy_all', lang=active)} · "
        f"{i18n.t('expand_close_hint', lang=active)}"
    )

    def _build(console):
        info_s = style_for("info", console=console)
        muted_s = style_for("muted", console=console)
        text_s = style_for("text", console=console)
        parts = []
        if duration_ms is not None or cost_cr is not None:
            parts.append(Text(_fmt_step_meta(tool, duration_ms, cost_cr, active, clean), style=muted_s))
        command = a.get("command")
        if isinstance(command, str) and command:
            parts.append(Text("$ " + _text(command, clean), style=info_s))
        asked = Text()
        for key in sorted(k for k in a if k != "command"):
            value = a[key]
            shown = _text(value if isinstance(value, str) else repr(value), clean)
            if asked.plain:
                asked.append("\n")
            asked.append(f"{clean(key)}: ", style=muted_s)
            asked.append(("\n" + shown) if "\n" in shown else shown, style=text_s)
        if asked.plain:
            parts.append(asked)
        if parts:
            parts.append(Text(""))             # what was asked and what came back stand apart
        parts.append(Text(content, style=text_s) if content else Text(i18n.t("no_output", lang=active), style=muted_s))
        return parts

    return _block(head, _build, BODY_INDENT)


def protocol_body(lines: dict, *, lang: str | None = None):
    """A step's protocol (learned / expect / need) opened whole: each label on its own line, its value beside it
    and wrapped under its own start. The values come cleaned by the caller."""
    active = i18n.resolve_lang(explicit=lang)
    head = (
        f"{GLYPHS['expanded']} {i18n.t('expand_notes', lang=active)} · "
        f"{GLYPHS['copy']} {i18n.t('expand_copy_all', lang=active)} · "
        f"{i18n.t('expand_close_hint', lang=active)}"
    )

    def _build(console):
        muted_s = style_for("muted", console=console)
        text_s = style_for("text", console=console)
        body = Text()
        for i, (key, value) in enumerate(lines.items()):
            if i:
                body.append("\n")
            body.append(f"{key}: ", style=muted_s)
            body.append(str(value), style=text_s)
        return [body]

    return _block(head, _build, BODY_INDENT + 2)


def step_text(args, result, clean) -> str:
    """The same action as plain text, for the clipboard: the command (or the arguments), an empty line, the
    result -- nothing drawn, nothing indented."""
    a = args if isinstance(args, dict) else {}
    head = []
    if isinstance(a.get("command"), str) and a["command"]:
        head.append("$ " + _text(a["command"], clean))
    for key in sorted(k for k in a if k != "command"):
        value = a[key]
        head.append(f"{clean(key)}: " + _text(value if isinstance(value, str) else repr(value), clean))
    r = result if isinstance(result, dict) else {}
    content = _text(str(r.get("content") or ""), clean)
    return "\n".join(head) + ("\n\n" if head and content else "") + content


def diff_rest(lines, clean, *, lang: str | None = None):
    """The lines of a diff past the ones always shown, in dual-contrast diff colours, at the diff's left edge."""
    active = i18n.resolve_lang(explicit=lang)
    head = (
        f"{GLYPHS['expanded']} {i18n.t('diff_more_lines', lang=active, count=len(lines))} · "
        f"{GLYPHS['copy']} {i18n.t('expand_copy_all', lang=active)} · "
        f"{i18n.t('expand_close_hint', lang=active)}"
    )

    def _build(console):
        add_s = style_for("success", console=console)
        del_s = style_for("danger", console=console)
        hunk_s = style_for("info", console=console)
        muted_s = style_for("muted", console=console)
        body = Text()
        for i, line in enumerate(lines):
            if i:
                body.append("\n")
            style = (
                add_s if line.startswith("+") and not line.startswith("+++") else
                del_s if line.startswith("-") and not line.startswith("---") else
                hunk_s if line.startswith("@@") else muted_s
            )
            body.append(_text(line, clean), style=style)
        return [body]

    return _block(head, _build, BODY_INDENT)


def _shown(preview) -> str:
    """A stored preview (JSON text of a value) as a person reads it: a text as itself, a structure indented."""
    import json
    raw = str(preview or "")
    try:
        value = json.loads(raw)
    except Exception:
        return raw                                   # a preview cut mid-value is shown as it was kept
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


class RemoteStep:
    """The detail of an action the SERVER ran (an app's tool, a connection's command): the client holds only its
    line, the kernel keeps the record (bounded previews, the owner's own, 24 hours). It is asked for when the
    line is first opened; until it comes the block says so, and what the step's start frame told (the arguments
    of a connection's command) is shown at once."""

    def __init__(self, tool: str, args, fetch, clean, *, duration_ms=None, cost_cr=None, lang: str | None = None):
        self.tool, self.args, self._fetch, self._clean = tool, args if isinstance(args, dict) else {}, fetch, clean
        self.duration_ms = duration_ms
        self.cost_cr = cost_cr
        self.lang = lang
        self.state = "new"                           # new -> loading -> done
        self.detail: dict = {}

    async def load(self) -> bool:
        """Fetch the record once. True: the block has something new to show."""
        if self.state != "new":
            return False
        self.state = "loading"
        try:
            got = await self._fetch()
        except Exception:
            got = {}
        self.detail = got if isinstance(got, dict) else {}
        self.state = "done"
        return True

    def _part(self, name: str, field, *, console, active: str) -> list:
        f = field if isinstance(field, dict) else {}
        text = _text(_shown(f.get("preview")), self._clean)
        if not text or text in ("{}", "null"):
            return []
        muted_s = style_for("muted", console=console)
        text_s = style_for("text", console=console)
        head = Text(f"{name}:", style=muted_s)
        if f.get("truncated"):
            head.append(
                "  " + i18n.t("expand_server_truncated", lang=active, total=int(f.get("total_bytes") or 0)),
                style=muted_s,
            )
        return [head, Text(text, style=text_s)]

    def body(self):
        active = i18n.resolve_lang(explicit=self.lang)
        clean, tool = self._clean, self._clean(self.tool)

        def _asked_parts(console):
            muted_s = style_for("muted", console=console)
            text_s = style_for("text", console=console)
            out = []
            if self.duration_ms is not None or self.cost_cr is not None:
                d_ms = self.detail.get("duration_ms") if self.state == "done" and self.detail else self.duration_ms
                out.append(Text(_fmt_step_meta(self.tool, d_ms, self.cost_cr, active, clean), style=muted_s))
            asked = Text()
            for key in sorted(self.args):
                value = self.args[key]
                shown = _text(value if isinstance(value, str) else repr(value), clean)
                if asked.plain:
                    asked.append("\n")
                asked.append(f"{clean(key)}: ", style=muted_s)
                asked.append(("\n" + shown) if "\n" in shown else shown, style=text_s)
            if asked.plain:
                out.append(asked)
            return out

        if self.state != "done":
            return _block(f"{GLYPHS['expanded']} {tool} · {i18n.t('expand_loading', lang=active)}",
                          _asked_parts, BODY_INDENT)
        d = self.detail
        if not d:
            head = (
                f"{GLYPHS['expanded']} {tool} · {i18n.t('expand_no_server_record', lang=active)} · "
                f"{i18n.t('expand_close_hint', lang=active)}"
            )
            return _block(head, _asked_parts, BODY_INDENT)
        dur_str = _fmt_step_duration(d.get("duration_ms") or self.duration_ms or 0, active)
        head = (
            f"{GLYPHS['expanded']} {tool} · {dur_str} · "
            f"{GLYPHS['copy']} {i18n.t('expand_copy_all', lang=active)} · "
            f"{i18n.t('expand_close_hint', lang=active)}"
        )

        def _done_parts(console):
            muted_s = style_for("muted", console=console)
            meta = []
            if self.cost_cr is not None or d.get("duration_ms") is not None or self.duration_ms is not None:
                d_ms = d.get("duration_ms") if d.get("duration_ms") is not None else self.duration_ms
                meta.append(Text(_fmt_step_meta(self.tool, d_ms, self.cost_cr, active, clean), style=muted_s))
            args_p = self._part(i18n.t("expand_args_label", lang=active), d.get("args"),
                                console=console, active=active)
            if not args_p:
                # Fallback to locally known args (without duplicating meta line)
                asked = Text()
                text_s = style_for("text", console=console)
                for key in sorted(self.args):
                    value = self.args[key]
                    shown = _text(value if isinstance(value, str) else repr(value), clean)
                    if asked.plain:
                        asked.append("\n")
                    asked.append(f"{clean(key)}: ", style=muted_s)
                    asked.append(("\n" + shown) if "\n" in shown else shown, style=text_s)
                if asked.plain:
                    args_p = [asked]
            res_p = self._part(i18n.t("expand_result_label", lang=active), d.get("result"),
                               console=console, active=active)
            out = list(meta) + list(args_p)
            if args_p and res_p:
                out.append(Text(""))
            out.extend(res_p or [Text(i18n.t("expand_no_result", lang=active), style=muted_s)])
            return out

        return _block(head, _done_parts, BODY_INDENT)

    def text(self) -> str:
        """The record as plain text, for the clipboard ("" until it has come)."""
        d = self.detail if self.state == "done" else {}
        out = []
        for name in ("args", "result"):
            f = d.get(name) if isinstance(d.get(name), dict) else {}
            shown = _text(_shown(f.get("preview")), self._clean)
            if shown and shown not in ("{}", "null"):
                out.append(("arguments" if name == "args" else "result") + ":\n" + shown)
        return "\n\n".join(out)
