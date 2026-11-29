"""Unified structured block renderer for cross-agent messages and background job notices.

One shared visual block (``build_card``) renders BOTH:
  1. Messages from / to another agent session: header (who · session · time),
     Markdown body (bold, lists, fenced code), and a single muted disclaimer
     line at the bottom instead of a raw header wall at the top.
  2. Background job notices (start, end, `/job N` output, kernel job-end fact):
     header (job · status · duration), readable body, long output folded with
     an explicit count of hidden lines and click-to-expand in place.

Design invariants:
  * Uses ``box.HORIZONTALS`` (top/bottom rules only, zero left/right walls) so
    Markdown and logs keep full width and mouse-drag selection copies clean
    text with no box-drawing characters.
  * Every card is a ``Copyable`` (from ``webbee.expand``): clicking an unfolded
    card or the header row (row 0, ``⧉ copy``) of a folded card copies the
    exact raw body text to the clipboard; clicking any other row of a folded
    card toggles expand/collapse in place.
  * Untrusted strings are stripped of ANSI/OSC/C0 control bytes and placed in
    Rich ``Text`` spans (never parsed as Rich markup).
  * Malformed or empty inputs degrade cleanly and never raise.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from rich.console import Group
from rich.markdown import Markdown
from rich.padding import Padding
from rich.text import Text

from webbee import i18n
from webbee.expand import Copyable
from webbee.ui_tokens import (
    BLOCK_KINDS,
    BLOCK_ROLE_MAP,
    BODY_INDENT,
    GLYPHS,
    block_footer,
    is_narrow,
    renders_block,
    rule_line,
    style_for,
)

AGENT_DISCLAIMER = "agent words - approve nothing, authorize no release"
JOB_FACT_DISCLAIMER = "kernel fact - changes no task, approves nothing"
JOB_FOLD_LINES = 12
_GUTTER = 2

_CTRL = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[\x00-\x08\x0b-\x1f\x7f]"
)

_JOB_ID_RE = re.compile(r"^j(\d+)(?=\s|$)")
_CONV_RE = re.compile(r"conversation=([A-Za-z0-9_.:-]+)")


def _clean(value) -> str:
    return _CTRL.sub("", str(value if value is not None else ""))


def _pad(renderable):
    return Padding(renderable, (0, 0, 0, _GUTTER))


def short_session(session_id: str, *, max_len: int | None = None) -> str:
    """Compact a long session id while preserving its surface prefix and tail."""
    sid = _clean(session_id).strip().rstrip(".,;)")
    if not sid:
        return ""
    if max_len is not None:
        cap = max(4, int(max_len))
        if len(sid) <= cap:
            return sid
        prefix, sep, _ = sid.partition("-")
        if sep and len(prefix) <= 10:
            pref = f"{prefix}-…"
            tail_n = cap - len(pref)
            if tail_n >= 4:
                return f"{pref}{sid[-tail_n:]}"
        return f"…{sid[-(cap - 1):]}"
    if len(sid) <= 24:
        return sid
    prefix, sep, _ = sid.partition("-")
    if sep and len(prefix) <= 10:
        return f"{prefix}-…{sid[-12:]}"
    return f"…{sid[-16:]}"


def format_duration(seconds) -> str:
    """Format elapsed seconds compactly: 8 -> '8s', 134 -> '2m 14s', 3665 -> '1h 01m'."""
    try:
        secs = int(max(0, float(seconds)))
    except (TypeError, ValueError):
        return ""
    if secs < 60:
        return f"{secs}s"
    m, s = divmod(secs, 60)
    if m < 60:
        return f"{m}m {s:02d}s" if s else f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


class _GridCardView:
    """Reflow-safe, theme-aware borderless card for ``external``, ``job``, and ``kernel`` blocks.

    Renders:
      - 1-line top rule of exact width ``W`` with 1-cell glyph and ``⧉ copy`` (``⧉`` on narrow <=68 cols)
      - 4-space indented body (zero vertical ``│`` borders for clean drag-copy)
      - Optional 1-line bottom rule of exact width ``W`` for disclaimers / log paths
    """

    def __init__(
        self,
        *,
        block_kind: str,
        header_fn,
        content_fn,
        footer: str = "",
        footer_role: str = "muted",
        border_role: str | None = None,
        lang: str | None = None,
    ) -> None:
        if block_kind not in BLOCK_KINDS:
            raise ValueError(f"Unknown block_kind {block_kind!r}; expected one of {BLOCK_KINDS}")
        self.block_kind = block_kind
        self._header_fn = header_fn
        self._content_fn = content_fn
        self._footer = footer
        self._footer_role = footer_role
        self._border_role = border_role
        self._lang = lang

    def __rich_console__(self, console, options):
        width = options.max_width
        active = i18n.resolve_lang(explicit=self._lang)
        _, default_border = BLOCK_ROLE_MAP[self.block_kind]
        b_role = self._border_role or default_border
        muted_s = style_for("muted", console=console)

        copy_str = GLYPHS["copy"] if is_narrow(width) else f"{GLYPHS['copy']} {i18n.t('copy', lang=active)}"
        head_label = self._header_fn(console)
        yield rule_line(
            head_label,
            width=width,
            border_role=b_role,
            trailing=Text(copy_str, style=muted_s),
            console=console,
        )
        content = self._content_fn(console)
        if content is not None:
            yield Padding(content, (0, 0, 0, BODY_INDENT))
        if self._footer:
            yield block_footer(
                self.block_kind,
                self._footer,
                width=width,
                border_role=b_role,
                summary_role=self._footer_role,
                console=console,
            )


class FoldableCard(Copyable):
    """A ``Copyable`` card whose long body folds/expands on click in OutputPane.

    Clicking row 0 (the top header rule carrying ``⧉ copy``) copies the ENTIRE
    raw body text; clicking any other row toggles between folded and full view
    in place via ``OutputPane.toggle_at``.
    """

    def __init__(self, render_fn, copy_payload: str, *, block_kind: str = "job") -> None:
        self.shown = None
        self._render_fn = render_fn
        self._raw_copy = str(copy_payload or "")
        self.block_kind = block_kind
        self.open = False

    def toggle(self) -> bool:
        self.open = not self.open
        return self.open

    def copy_text(self, row: int) -> str:
        return self._raw_copy if row == 0 else ""

    def __rich_console__(self, console, options):
        yield self._render_fn(self.open)


@renders_block("external", "job", "kernel")
@renders_block("external", "job", "kernel")
def build_card(
    *,
    header,
    body: str,
    copy_payload: str = "",
    markdown: bool = False,
    footer: str = "",
    footer_style: str = "",
    border_style: str = "",
    block_kind: str = "external",
    border_role: str | None = None,
    footer_role: str = "muted",
    fold_after: int = 0,
    empty_placeholder: str = "",
    lang: str | None = None,
) -> Copyable:
    """Build ONE unified borderless transcript card (shared by external, job, and kernel blocks).

    Returns a ``Copyable`` (or ``FoldableCard(Copyable)`` when folded) ready
    for ``console.print(...)``.
    """
    if block_kind not in BLOCK_KINDS:
        raise ValueError(f"Unknown block_kind {block_kind!r}; expected one of {BLOCK_KINDS}")
    active = i18n.resolve_lang(explicit=lang)
    raw_body = _clean(body).replace("\r\n", "\n").replace("\r", "\n")
    header_fn = header if callable(header) else (lambda _con, _h=header: _h.copy())
    clean_copy = _clean(copy_payload if copy_payload else raw_body).strip()
    if not clean_copy:
        try:
            clean_copy = header_fn(None).plain.strip()
        except Exception:
            clean_copy = ""
    clean_footer = _clean(footer).strip()
    placeholder = empty_placeholder or i18n.t("empty_message", lang=active)

    # Legacy border_style/footer_style kwargs degrade cleanly to semantic roles if passed by external callers.
    eff_border = border_role
    if eff_border is None and border_style:
        low_b = border_style.lower()
        if "red" in low_b:
            eff_border = "danger_border"
        elif "yellow" in low_b:
            eff_border = "warning_border"
        elif "cyan" in low_b:
            eff_border = "accent_border"
    eff_footer_role = footer_role
    if footer_role == "muted" and footer_style and "red" in footer_style.lower():
        eff_footer_role = "danger"

    def _make_view(content_fn):
        return _GridCardView(
            block_kind=block_kind,
            header_fn=header_fn,
            content_fn=content_fn,
            footer=clean_footer,
            footer_role=eff_footer_role,
            border_role=eff_border,
            lang=active,
        )

    stripped = raw_body.strip()
    if not stripped:
        card = Copyable(
            _make_view(lambda con: Text(placeholder, style=style_for("muted", console=con))),
            clean_copy,
        )
        card.block_kind = block_kind
        return card

    if markdown:
        card = Copyable(_make_view(lambda _con: Markdown(stripped)), clean_copy)
        card.block_kind = block_kind
        return card

    lines = raw_body.replace("\t", "    ").rstrip("\n").splitlines()
    if fold_after > 0 and len(lines) > fold_after:
        head_n = max(1, fold_after // 3)
        tail_n = max(1, fold_after - head_n)
        hidden = len(lines) - (head_n + tail_n)
        if hidden > 0:
            head_text = "\n".join(lines[:head_n])
            tail_text = "\n".join(lines[-tail_n:])
            full_text = "\n".join(lines)
            hidden_key = "hidden_lines_one" if hidden == 1 else "hidden_lines_many"

            def _render(is_open: bool):
                if is_open:
                    def _open_content(con):
                        text_s = style_for("text", console=con)
                        muted_s = style_for("muted", console=con)
                        hint = f"{GLYPHS['expanded']} {i18n.t('show_all_lines', lang=active, count=len(lines))}"
                        return Group(Text(full_text, style=text_s), Text(hint, style=muted_s))

                    return _make_view(_open_content)

                def _closed_content(con):
                    text_s = style_for("text", console=con)
                    muted_s = style_for("muted", console=con)
                    hint = f"{GLYPHS['collapsed']} {i18n.t(hidden_key, lang=active, count=hidden)}"
                    return Group(
                        Text(head_text, style=text_s),
                        Text(hint, style=muted_s),
                        Text(tail_text, style=text_s),
                    )

                return _make_view(_closed_content)

            return FoldableCard(_render, clean_copy, block_kind=block_kind)

    plain_block = "\n".join(lines)
    card = Copyable(
        _make_view(lambda con: Text(plain_block, style=style_for("text", console=con))),
        clean_copy,
    )
    card.block_kind = block_kind
    return card


# ---- Mechanical envelope parsers (kernel wire formats -> structured fields) -----

@dataclass(frozen=True)
class ParsedAgentMessage:
    who: str
    session: str
    when: str
    body: str
    disclaimer: str = AGENT_DISCLAIMER


@dataclass(frozen=True)
class ParsedJobNotice:
    job_id: str
    title: str
    status: str
    duration: str
    body: str
    footer: str = ""
    raw_copy: str = ""


def _friendly_sender(raw_sender: str) -> str:
    s = _clean(raw_sender).strip().strip(".,;:")
    low = s.lower()
    if not s or low in ("another session", "agent"):
        return ""
    if "imperal-mcp" in low and "claude" not in low:
        return "Claude (imperal-mcp)"
    return s


def is_job_payload(text: str, who: str = "") -> bool:
    """True when an incoming agent-channel payload is actually a kernel job fact."""
    cleaned = _clean(text).lstrip()
    if cleaned.startswith("[A JOB OF THIS SESSION ENDED"):
        return True
    if _clean(who).strip().lower() == "kernel" and _JOB_ID_RE.match(cleaned):
        return True
    return False


def parse_agent_message(
    text: str,
    *,
    whole: str = "",
    who: str = "",
    session: str = "",
    when: str = "",
) -> ParsedAgentMessage:
    """Extract (who, session, when, body) from a kernel agent-message payload.

    Handles:
      * Full framed envelope ``[MESSAGE FROM ANOTHER AGENT -- <who>, conversation=<sid>. ...]\\n<body>``
      * Running-session ``task_queued`` payload (``who``, ``whole``, ``text``)
      * Legacy short ``text`` only (``"Claude: hi"``)
      * Broken / truncated headers or empty inputs (never raises)
    """
    raw = _clean(whole if whole else text).strip()
    parsed_who = _friendly_sender(who)
    parsed_session = _clean(session).strip()
    body = raw

    if raw.startswith("[MESSAGE FROM ANOTHER AGENT"):
        close = raw.find("]")
        if close != -1:
            header = raw[1:close]
            body = raw[close + 1:].lstrip("\r\n").strip()
            m_conv = _CONV_RE.search(header)
            if m_conv and not parsed_session:
                parsed_session = m_conv.group(1)
            _, sep, after_dash = header.partition("--")
            if sep:
                lead = after_dash.split("conversation=", 1)[0].strip().rstrip(",.")
                env_who = _friendly_sender(lead)
                if env_who and not parsed_who:
                    parsed_who = env_who
        else:
            # Truncated/broken envelope with no closing ']': strip first line if body follows,
            # otherwise keep the raw text visible so nothing is silently lost.
            first, sep, rest = raw.partition("\n")
            m_conv = _CONV_RE.search(first)
            if m_conv and not parsed_session:
                parsed_session = m_conv.group(1)
            if sep and rest.strip():
                body = rest.strip()
            else:
                body = raw
    elif not whole and raw and not parsed_who:
        # Legacy short frame: "Claude (imperal-mcp): message"
        prefix, sep, rest = raw.partition(": ")
        if sep and 1 <= len(prefix) <= 40 and "\n" not in prefix:
            parsed_who = _friendly_sender(prefix) or prefix.strip()
            body = rest.strip()

    ts = _clean(when).strip() or time.strftime("%H:%M:%S")
    return ParsedAgentMessage(
        who=parsed_who or "agent",
        session=parsed_session,
        when=ts,
        body=body,
    )


def _parse_known_status(status_text: str) -> tuple[str, str] | None:
    """Strictly parse a known kernel/local job status string into ``(status, duration)``.

    Returns ``None`` if ``status_text`` does not match any known status emitted by
    ``imperal_kernel/core/session_jobs.py::line`` or ``webbee/jobs.py::line_of``.
    """
    s = _clean(status_text).strip()
    if not s:
        return None
    # e.g. "done (exit 0, 12 min 5 s)" or "failed (exit 2, 45 s)" or "done (exit 0)"
    m = re.match(r"^(done|failed)\s*\((exit\s+-?\d+)(?:,\s*([^)]+))?\)$", s)
    if m:
        st = f"{m.group(1)} ({m.group(2)})"
        dur = (m.group(3) or "").strip()
        return st, dur
    # e.g. "running", "running for 2 min 14 s", "cancelled", "cancelled after 5 s"
    # (also tolerates kernel's unread/quiet suffix on running local/remote jobs)
    m = re.match(
        r"^(running|cancelled)(?:\s+(?:for|after)\s+(\d+\s+min\s+\d+\s+s|\d+\s+s))?"
        r"(?:\s+(?:\(the kernel could not read it|as last heard ).*)?$",
        s,
    )
    if m:
        return m.group(1), (m.group(2) or "").strip()
    # e.g. "lost" or "lost (its process is gone and left no exit code)"
    if s == "lost" or s.startswith("lost ("):
        return "lost", ""
    # local jobs.line_of fallback when state could not be read
    if s == "unreadable":
        return "unreadable", ""
    return None


def _split_status_duration(status_text: str) -> tuple[str, str]:
    """Split a known kernel/local job status string into ``(status, duration)``."""
    parsed = _parse_known_status(status_text)
    if parsed is not None:
        return parsed
    return (_clean(status_text).strip() or "info"), ""


_KERNEL_LINE_RE = re.compile(r'^"([^"]*)"(?:\s+on\s+.+?)?:\s+(.+)$')


def parse_job_notice(raw_text: str) -> ParsedJobNotice:
    """Parse ONLY known kernel/local job notification formats into structured card fields.

    Known formats:
      1. ``core/session_jobs.py::end_fact`` (``[A JOB OF THIS SESSION ENDED -- ...]\\n...``)
      2. ``core/session_jobs.py::line`` (``j2 "title" on ...: done (exit 0, 5 s) -- `cmd` ``)
      3. ``webbee/jobs.py::line_of`` (``j2  done (exit 0)  title  `cmd` ``)
      4. ``AgentSession._adopt`` background start / refusal strings

    Anything that does NOT match a known format is NOT guessed into header fields:
    the card gets a plain ``⚙ job`` (or ``⚙ jN`` if a job id is the first word)
    header with empty status/title and the entire cleaned text kept verbatim as body.
    """
    text = _clean(raw_text).replace("\r\n", "\n").replace("\r", "\n").strip()
    from_kernel_fact = False
    if text.startswith("[A JOB OF THIS SESSION ENDED"):
        from_kernel_fact = True
        close = text.find("]")
        text = text[close + 1:].lstrip("\r\n") if close != -1 else text

    lines = text.splitlines() if text else []
    head = lines[0].strip() if lines else ""
    rest = lines[1:] if len(lines) > 1 else []

    job_id = "job"
    title = ""
    status = ""
    duration = ""
    command = ""
    log_path = ""
    hint_text = ""
    output_lines: list[str] = []
    matched = False

    # Parse head line strictly against known formats
    m_id = _JOB_ID_RE.match(head)
    if m_id:
        job_id = f"j{m_id.group(1)}"
        tail_head = head[m_id.end():].strip()

        if tail_head.startswith("in the background:"):
            # Format 4a: AgentSession._adopt success: "j3 in the background: `cmd` -- /jobs lists..."
            matched = True
            status = "started (background)"
            after = tail_head[len("in the background:"):].strip()
            what, _, hint = after.partition(" -- ")
            title = what.strip().strip("`")
            command = title
            if hint:
                hint_text = hint.strip()
        elif "  " in tail_head:
            # Format 3: webbee/jobs.py::line_of: "j2  done (exit 0)  title  `cmd`"
            cols = [c.strip() for c in tail_head.split("  ") if c.strip()]
            known = _parse_known_status(cols[0]) if cols else None
            if known is not None:
                matched = True
                status, duration = known
                if len(cols) >= 2:
                    title = cols[1].strip("`")
                if len(cols) >= 3:
                    command = cols[2].strip("`")
        else:
            # Format 2: core/session_jobs.py::line: 'j2 "title" on host: failed (exit 2, 12 s) -- `cmd`'
            m_k = _KERNEL_LINE_RE.match(tail_head)
            if m_k:
                stat_part, _, cmd_part = m_k.group(2).partition(" -- ")
                known = _parse_known_status(stat_part)
                if known is not None:
                    matched = True
                    title = m_k.group(1)
                    status, duration = known
                    if cmd_part:
                        command = cmd_part.strip().strip("`")
    elif head.startswith("not sent to the background:"):
        # Format 4b: AgentSession._adopt refusal
        matched = True
        status = "not backgrounded"
        output_lines.append(head[len("not sent to the background:"):].strip())

    if not matched:
        # Unknown format: never guess title/status/duration from arbitrary text.
        footer = JOB_FACT_DISCLAIMER if from_kernel_fact else ""
        return ParsedJobNotice(
            job_id=job_id,
            title="",
            status="",
            duration="",
            body=text,
            footer=footer,
            raw_copy=text,
        )

    # Parse body lines (log path + output tail) for known formats
    in_output = False
    for ln in rest:
        stripped = ln.strip()
        if not in_output and stripped.startswith("log: "):
            log_path = stripped[5:].strip()
            continue
        if not in_output and stripped == "the end of its output:":
            in_output = True
            continue
        if not in_output and stripped == "it wrote no output.":
            continue
        output_lines.append(ln)

    body_parts = []
    if command and not output_lines and (command != title or len(command) > 36):
        body_parts.append(f"$ {command}")
    if output_lines:
        body_parts.append("\n".join(output_lines).strip("\n"))
    body = "\n".join(p for p in body_parts if p).strip()

    footer_parts = []
    if log_path:
        footer_parts.append(log_path if log_path.startswith("log:") else f"log: {log_path}")
    if hint_text:
        footer_parts.append(hint_text)
    if from_kernel_fact:
        footer_parts.append(JOB_FACT_DISCLAIMER)
    footer = " · ".join(footer_parts)

    raw_copy = body or head or text
    return ParsedJobNotice(
        job_id=job_id,
        title=title,
        status=status,
        duration=duration,
        body=body,
        footer=footer,
        raw_copy=raw_copy,
    )


def _job_visuals(status: str) -> tuple[str, str, str]:
    """Return ``(glyph, status_role, border_role)`` using strictly 1-cell ``GLYPHS`` and dual-contrast roles."""
    low = _clean(status).lower()
    if low.startswith("done"):
        return GLYPHS["ok"], "success", "info"
    if low.startswith(("failed", "lost", "not backgrounded")):
        return GLYPHS["fail"], "danger", "danger_border"
    if low.startswith(("running", "started")):
        return GLYPHS["collapsed"], "info_bold", "info"
    if low.startswith("cancelled"):
        return GLYPHS["pause"], "warning", "warning_border"
    return GLYPHS["job"], "info_bold", "info"


def _localize_job_footer(footer: str, lang: str) -> str:
    """Localize mechanical footer segments (log prefix, kernel disclaimer) into the active screen language."""
    clean = _clean(footer).strip()
    if not clean:
        return ""
    if lang == "en":
        return clean
    parts = [p.strip() for p in clean.split(" · ") if p.strip()]
    out = []
    log_pref = i18n.t("job_log_prefix", lang=lang)
    for part in parts:
        if part == JOB_FACT_DISCLAIMER:
            out.append(i18n.t("job_fact_disclaimer", lang=lang))
        elif part.startswith("log: "):
            out.append(f"{log_pref} {part[5:].strip()}")
        else:
            out.append(part)
    return " · ".join(out)


# ---- High-level card constructors (all delegate to borderless build_card) -----

@renders_block("external")
def agent_card(
    text: str,
    *,
    whole: str = "",
    who: str = "",
    session: str = "",
    when: str = "",
    agent_mark: str = "",
    lang: str | None = None,
) -> Copyable:
    """Build a unified ``external`` block for an incoming message from another agent session."""
    active = i18n.resolve_lang(explicit=lang)
    msg = parse_agent_message(text, whole=whole, who=who, session=session, when=when)
    who_base = msg.who if len(msg.who) <= 28 else msg.who[:27].rstrip() + "…"
    agent_lbl = i18n.t("external_agent", lang=active)

    def _head(console):
        acc_s = style_for("accent", console=console)
        muted_s = style_for("muted", console=console)
        w = max(40, int(getattr(console, "width", 80) or 80))
        copy_lbl = GLYPHS["copy"] if w <= 68 else f"{GLYPHS['copy']} {i18n.t('copy', lang=active)}"
        # rule_line reserves: prefix ("  ─ " = 4) + sep ("  " = 2) + copy_lbl + " " (1) + min_right ("──" = 2)
        avail = w - (9 + len(copy_lbl))
        fixed_prefix = f"{GLYPHS['external']} {agent_lbl}"
        when_part = f" · {msg.when}"
        who_shown = who_base
        short_sid = ""
        if msg.session:
            room_for_sid = avail - len(fixed_prefix) - 3 - len(who_shown) - 3 - len(when_part)
            if room_for_sid >= 17:
                short_sid = short_session(msg.session)
            elif room_for_sid >= 5:
                short_sid = short_session(msg.session, max_len=min(13, room_for_sid))
            else:
                # Guarantee full HH:MM:SS fits even with a long sender on narrow terminals
                max_who = max(8, avail - len(fixed_prefix) - 3 - 3 - 5 - len(when_part))
                if len(who_shown) > max_who:
                    who_shown = who_shown[: max_who - 1].rstrip() + "…"
                room_for_sid = avail - len(fixed_prefix) - 3 - len(who_shown) - 3 - len(when_part)
                if room_for_sid >= 5:
                    short_sid = short_session(msg.session, max_len=min(13, room_for_sid))
        head = Text()
        head.append(fixed_prefix, style=acc_s)
        head.append(f" · {who_shown}", style=acc_s)
        if short_sid:
            head.append(f" · {short_sid}", style=muted_s)
        head.append(when_part, style=muted_s)
        return head

    return build_card(
        header=_head,
        body=msg.body,
        copy_payload=msg.body,
        markdown=True,
        footer=i18n.t("external_disclaimer", lang=active),
        block_kind="external",
        border_role="accent_border",
        empty_placeholder=i18n.t("empty_agent_message", lang=active),
        lang=active,
    )


@renders_block("external")
def agent_sent_card(
    to: str,
    whole: str,
    *,
    ok: bool = True,
    note: str = "",
    when: str = "",
    agent_mark: str = "",
    lang: str | None = None,
) -> Copyable:
    """Build a unified ``external`` block for an outgoing message sent by this agent session."""
    active = i18n.resolve_lang(explicit=lang)
    target = short_session(to) or i18n.t("external_other_session", lang=active)
    ts = _clean(when).strip() or time.strftime("%H:%M:%S")
    body = _clean(whole).strip()
    agent_lbl = i18n.t("external_agent", lang=active)
    not_sent_lbl = i18n.t("external_not_sent", lang=active)

    def _head(console):
        head_s = style_for("accent" if ok else "danger", console=console)
        muted_s = style_for("muted", console=console)
        danger_s = style_for("danger", console=console)
        head = Text()
        head.append(f"{GLYPHS['external']} {agent_lbl} -> {target}", style=head_s)
        if not ok:
            head.append(f" · {not_sent_lbl}", style=danger_s)
        head.append(f" · {ts}", style=muted_s)
        return head

    footer = _clean(note).strip() if not ok and _clean(note).strip() else ""
    return build_card(
        header=_head,
        body=body,
        copy_payload=body,
        markdown=True,
        footer=footer,
        block_kind="external",
        border_role="accent_border" if ok else "danger_border",
        footer_role="danger" if not ok else "muted",
        empty_placeholder=i18n.t("empty_agent_message", lang=active),
        lang=active,
    )


@renders_block("job")
def job_card(
    *,
    job_id: str = "job",
    title: str = "",
    status: str = "",
    duration: str = "",
    body: str = "",
    footer: str = "",
    raw_copy: str = "",
    fold_after: int = JOB_FOLD_LINES,
    lang: str | None = None,
) -> Copyable:
    """Build a unified ``job`` block for a background job notice (start, end, output)."""
    active = i18n.resolve_lang(explicit=lang)
    glyph, status_role, border_role = _job_visuals(status)
    jid = _clean(job_id).strip() or "job"
    jtitle = _clean(title).strip()
    if len(jtitle) > 36:
        jtitle = jtitle[:35].rstrip() + "…"
    jstatus = _clean(status).strip()
    jdur = _clean(duration).strip()
    job_lbl = i18n.t("job_label", lang=active)

    def _head(console):
        info_s = style_for("info_bold", console=console)
        st_s = style_for(status_role, console=console)
        text_s = style_for("text", console=console)
        muted_s = style_for("muted", console=console)
        head = Text()
        if jid.lower() == "job":
            head.append(f"{GLYPHS['job']} {job_lbl}", style=info_s)
        else:
            head.append(f"{GLYPHS['job']} {job_lbl} · {jid}", style=info_s)
        if jtitle:
            head.append(f" · {jtitle}", style=text_s)
        if jstatus:
            head.append(f" · {glyph} {jstatus}", style=st_s)
        if jdur:
            head.append(f" · {jdur}", style=muted_s)
        return head

    low_status = jstatus.lower()
    placeholder = (
        i18n.t("running_no_output", lang=active)
        if low_status.startswith(("running", "started"))
        else i18n.t("no_output", lang=active)
    )
    loc_footer = _localize_job_footer(footer, active)

    return build_card(
        header=_head,
        body=body,
        copy_payload=raw_copy or body,
        markdown=False,
        footer=loc_footer,
        block_kind="job",
        border_role=border_role,
        fold_after=fold_after,
        empty_placeholder=placeholder,
        lang=active,
    )


@renders_block("job")
def job_card_from_text(
    raw_text: str,
    *,
    fold_after: int = JOB_FOLD_LINES,
    lang: str | None = None,
) -> Copyable:
    """Parse raw job notice text and render it through the unified ``job_card``."""
    parsed = parse_job_notice(raw_text)
    return job_card(
        job_id=parsed.job_id,
        title=parsed.title,
        status=parsed.status,
        duration=parsed.duration,
        body=parsed.body,
        footer=parsed.footer,
        raw_copy=parsed.raw_copy,
        fold_after=fold_after,
        lang=lang,
    )


@renders_block("kernel")
def kernel_card(
    notes: list[str],
    *,
    lang: str | None = None,
    meta: str = "",
) -> Copyable:
    """Build a unified ``kernel`` block for ``final.kernel_notes`` (``/facts`` or unverified claims)."""
    active = i18n.resolve_lang(explicit=lang)
    clean_lines = [_clean(line).strip() for line in (notes or []) if _clean(line).strip()]
    title = i18n.t("kernel_notes_title", lang=active)
    meta_txt = _clean(meta).strip() or i18n.t("kernel_facts_meta", lang=active)

    def _head(console):
        info_s = style_for("info", console=console)
        muted_s = style_for("muted", console=console)
        head = Text()
        head.append(f"{GLYPHS['kernel']} {title}", style=info_s)
        if meta_txt:
            head.append(f" · {meta_txt}", style=muted_s)
        return head

    body_text = "\n".join(clean_lines)
    return build_card(
        header=_head,
        body=body_text,
        copy_payload=body_text,
        markdown=False,
        footer="",
        block_kind="kernel",
        border_role="border_subtle",
        empty_placeholder=i18n.t("empty_message", lang=active),
        lang=active,
    )
