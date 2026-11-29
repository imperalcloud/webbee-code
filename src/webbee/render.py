import asyncio
import re
import time

from rich.align import Align
from rich.console import Console
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.text import Text

from webbee.banner_art import WEBBEE_CODE
from webbee import i18n
from webbee.sizing import trunc
from webbee.pricing_constants import estimate_action_cost
from webbee.ui_tokens import (
    GLYPHS,
    GridFooter,
    GridHeader,
    format_credits,
    renders_block,
    style_for,
)

_GUTTER = 2   # left margin (cols) — the single consistent transcript gutter.
              # Chrome lines prefix a 2-space string ("  "); block renderables
              # (Markdown answer, Panels, Table) are wrapped in _pad() to match,
              # so NOTHING renders flush against the screen edge.


def _age_from_iso(iso_str: str) -> str:
    """home-tab-durations-v1: 'how long ago' from a server ISO8601 timestamp
    (created_at/last_seen_at), e.g. '14m', '2h14m', '3d2h'. "" on anything
    unparseable -- never a fake/garbled age. Naive-vs-aware tolerant (treats
    a naive timestamp as UTC, matching the server's own convention)."""
    if not iso_str:
        return ""
    try:
        from datetime import datetime, timezone
        s = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        secs = (datetime.now(timezone.utc) - dt).total_seconds()
        if secs < 0:
            return ""
        s_i = int(secs)
        if s_i < 60:
            return "<1m"
        m, _ = divmod(s_i, 60)
        h, m = divmod(m, 60)
        d, h = divmod(h, 24)
        if d:
            return f"{d}d{h}h"
        if h:
            return f"{h}h{m}m"
        return f"{m}m"
    except Exception:
        return ""


def _pad(renderable):
    """Indent a block renderable by the transcript gutter so its left edge
    lines up with the 2-space chrome ('  🐝 Webbee', '  13.9s · …', the ❯ bar)."""
    return Padding(renderable, (0, 0, 0, _GUTTER))


# Untrusted content (tool output, kernel-relayed text) must never carry raw
# escape/control bytes into the terminal: a \x1b[?1003h inside a printed tool
# summary silently flips the terminal into any-event mouse tracking (the
# mouse-garbage bug's evil twin); OSC can retitle/exfiltrate. Rich's Text
# passes raw \x1b through untouched, so we strip at the sink: CSI and OSC
# sequences whole, then every remaining C0 control byte except \n and \t.
_CTRL = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"            # CSI (incl. private modes)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"   # OSC (BEL/ST or unterminated)
    r"|[\x00-\x08\x0b-\x1f\x7f]"             # other C0 + DEL (keeps \t \n)
)


def _clean(s) -> str:
    """Strip escape sequences + control bytes from untrusted display text."""
    return _CTRL.sub("", str(s or ""))

_ICON = {"read_file": "📖", "grep_code": "🔎", "glob": "🗂️ ", "write_file": "✏️",
         "edit_file": "🔧", "shell": "⚡", "bash": "⚡", "web_search": "🌐 ", "read_url": "📄",
         "view_image": "🖼️"}
from types import MappingProxyType   # noqa: E402 -- read-only tables: no module state a tab could change

# what a shell command DID, as its call says it (the tool contract's ``effect.kind``): a read is shown as a read --
# the person sees what she reads, not only that a shell ran (owner 2026-11-27: "I see only that she says she reads")
_SHELL_KIND = MappingProxyType({"read": ("📖", "Read (shell)"), "check": ("🧪", "Check"), "change": ("⚡", "Shell Exec")})
# the kernel's own reads, named for what they read
_KERNEL_TOOL = MappingProxyType({"vault_log_read": ("📖", "Read Output"), "read_symbol": ("📖", "Read Code"),
                "outline": ("📖", "Read Code"), "recall": ("🧠", "Recall"), "recall_context": ("🧠", "Recall"),
                "state_lens": ("🧠", "Read State"), "search_history": ("🔎", "Find History"),
                "live_sessions": ("🧠", "Sessions"), "message_session": ("✉️", "Message")})


def call_subject(tool: str, args) -> str:
    """PURE. What a call is ABOUT, for its line: the path, pattern or command it names; for a page of a stored
    output -- which output and which part of it (the owner, 2026-11-27: a long output read back in pages showed
    as the same line again and again, and looked like a loop); for any other call that names none of those, its
    own short arguments. Never empty when the call said anything."""
    a = args if isinstance(args, dict) else {}
    named = a.get("path") or a.get("pattern") or a.get("command")
    if named:
        return str(named)
    if (tool or "").strip().split("·")[-1] == "vault_log_read" and a.get("ref"):
        name = str(a.get("ref")).rsplit("/", 1)[-1]
        try:
            start = int(a.get("offset") or 0)
        except (TypeError, ValueError):
            start = 0
        part = f" from char {start}" if start else " from its start"
        return name + part + (f" · lines with {str(a.get('grep'))!r}" if a.get("grep") else "")
    shown = [f"{k}={v}" for k, v in a.items()
             if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip()]
    return " ".join(shown[:4])


def _tool_meta(tool: str, args=None) -> tuple[str, str]:
    t = (tool or "").strip()
    if t in ("bash", "shell", "run_command") and isinstance(args, dict):
        kind = str((args.get("effect") or {}).get("kind") or "") if isinstance(args.get("effect"), dict) else ""
        if kind in _SHELL_KIND:
            return _SHELL_KIND[kind]
    if t in _KERNEL_TOOL:
        return _KERNEL_TOOL[t]
    if t.startswith("conn-ssh"):
        return "🌐", "SSH Exec"
    if t in ("read_file", "read_document"):
        return "📖", "Read File"
    if t in ("edit_file", "multi_edit"):
        return "🔧", "Edit File"
    if t == "write_file":
        return "✏️", "Write File"
    if t in ("grep_code", "search_code"):
        return "🔎", "Search Code"
    if t in ("glob", "list_dir"):
        return "🗂️", "List Files"
    if t in ("bash", "shell"):
        return "⚡", "Shell Exec"
    if t in ("web_search", "read_url", "read_url_rendered"):
        return "🌐", "Web Search"
    if t.startswith("tasks"):
        return "⚡", "Tasks"
    if t.startswith("notes"):
        return "📝", "Notes"
    if t.startswith("mail"):
        return "✉️", "Mail"
    return "⚡", t


_BEE = "yellow"       # bee-yellow brand accent — logo / 🐝 / notes / busy dot ONLY
# the mark of a message from another session. The envelope takes two cells in most terminals while the layout counts
# one, so the glyph ran into the word after it: the emoji form and two spaces keep a clear gap in every terminal.
AGENT_MARK = "✉️  [agent] "
_ACCENT = "cyan"      # interactive chrome ONLY — live caret / mode / panel url

def _tier_thinking_style(tier: str) -> str:
    if tier == "supersmart":
        return "italic #5f87ff"
    if tier == "ultrasmart":
        return "italic #ff5fd7"
    return "italic #5fd7af"

# ---- welcome copy (single source of truth for the splash + its tests) ------
# The privacy promise is claims-disciplined: every clause is TRUE and enforced
# today — user data is never sold and never used to train any model (ours or
# third-party; documented in the DPA), and PII is masked before tool output
# re-enters the model (platform-enforced and covered by the platform's own
# test suite). Deliberately NOT said: "we collect nothing" (sessions ARE
# stored so Webbee can resume your work) and "guaranteed" (we say what is
# enforced, not what is promised). Change the wording only with a source.
WELCOME_PRIVACY = "🔒 Your work stays yours — never sold, never training data."
WELCOME_PRIVACY_DETAIL = "PII is masked before it reaches the model."
WELCOME_HINT = "Type a task — Webbee runs it to completion · /help · Ctrl-D to exit"


def _fmt_tokens(n: int) -> str:
    """Compact count for the live toolbar: 900 -> '900', 2_100 -> '2.1k',
    1_500_000 -> '1.5M', 2_000_000 -> '2M', 3_200_000_000 -> '3.2B'. Used for
    both token counts and (integer) credits so big numbers stay readable."""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return "0"
    a = abs(n)
    if a < 1000:
        return str(n)
    for div, suf in ((1_000_000_000, "B"), (1_000_000, "M"), (1000, "k")):
        if a >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".") + suf
    return str(n)


def _salient_arg(args: dict) -> str:
    """The one human-readable arg to show for a tool/consent call (PURE) — a
    title/path/command/name over an opaque id; falls back to the first id-ish
    value. Keeps the feed readable instead of dumping a raw args dict."""
    if not isinstance(args, dict):
        return ""
    for k in ("title", "name", "path", "pattern", "command", "query", "q"):
        v = args.get(k)
        if v:
            return str(v)
    for k in ("id", "note_id", "folder_id", "task_id"):
        v = args.get(k)
        if v:
            return str(v)
    return ""


def _invalidate() -> None:
    """Redraw the running prompt_toolkit app if any. No-op when none is active
    (tests / non-tty fallback) — the fallback when no output pane is wired."""
    try:
        from prompt_toolkit.application import get_app_or_none
        app = get_app_or_none()
        if app is not None:
            app.invalidate()
    except Exception:
        pass


class RichSink:
    """Rich implementation of TurnSink. Turn output (action feed, 🐝 answer,
    footer) is rendered by the Rich Console. In the full-screen dock the Console
    writes ANSI into the OutputPane's buffer (repl passes console=pane.console +
    on_output=pane.notify) and the pane shows it in a scrollable region above
    the fixed input; after each render this sink calls on_output() so the pane
    follows the tail. The live status (busy/elapsed/tokens) is the dock toolbar,
    fed by status(). Consent runs through the dock via an asyncio.Future
    (resolve_consent), with a sync input fallback for non-tty.

    Tests pass live_enabled=False + inject input_fn/clock and no on_output; then
    _nudge() is a harmless no-op and consent uses the injected input_fn."""

    def __init__(self, console=None, *, live_enabled=True, input_fn=input,
                 clock=time.monotonic, on_output=None, lang: str | None = None,
                 time_fn=None):
        self.console = console or Console()
        self._live_enabled = live_enabled
        self._input = input_fn
        self._clock = clock
        self._on_output = on_output      # pane.notify (scroll+redraw) in the dock
        self._lang = lang                # optional explicit UI language override ("en"|"ru")
        self._time_fn = time_fn          # optional () -> "HH:MM:SS" override (deterministic tests)
        self.tokens = 0
        self.credits = 0
        self.session_tokens = 0
        self.session_credits = 0
        self._tools = 0
        self._started = None
        self._busy = False
        self._current = ""
        self._pending = ("", "")
        self._consent = None            # asyncio.Future while awaiting a reply
        self._consent_summary = ""
        # webbee-code-click-to-expand-v1: maps a printed record index (pane's
        # RecordingConsole ring position, 0-based) -> 1-based step number for
        # THIS turn, so a mouse click on a tool_result line can look its own
        # step back up without any new wire protocol -- begin_turn resets both
        # every turn, exactly like self.steps itself resets in session.py.
        self._step_index = 0
        self._step_records: dict = {}
        # Cross-surface items already queued in the RUNNING kernel session
        # (full-queue-layer K1: task_queued/task_dequeued frames). The dock's
        # queue panel reads THIS list object every redraw — mutate in place
        # only (append/del/clear), never rebind.
        self.remote_pending: list = []
        # The repl's OWN type-ahead deque (the SAME object tui mutates),
        # shared by reference at boot. remote_queued reconciles against it:
        # a kernel task_queued echo carrying a local QueuedLine's steer_iid
        # is positive proof the inject landed — the local twin is removed so
        # one message is one row with ONE owner (the kernel). None until the
        # repl wires it (minimal sinks / unit tests without a queue).
        self.local_pending = None
        # The current coding checklist (sticky todo panel, 0.3.15) — the twin
        # of remote_pending: todos() replaces its contents in place on every
        # todo frame; the dock's todo panel reads THIS list object every
        # redraw. Sticky: it persists across turn ends (the panel stays up)
        # and clears only on /clear.
        self.current_todos: list = []
        self._todo_counts = (0, 0)      # kernel-reported (done, total)
        self._todos_dirty = False       # a turn touched the list -> end_turn records it
        self._reconnecting = 0          # stream transport down (W1 front-5): armed attempt#, 0 = none
        self._reconnect_since = None    # clock() at the moment the outage started
        self._turn_failed = False       # ERROR (not a user stop) ended the last turn (W1 front-3b)
        self._parked = False            # marathon PARKED this turn (W1 front-3b) -> end_turn keeps remote_pending
        self._live_answer = ""          # transient streaming answer text (answer_delta frames)
        self._step_gap = False          # step/speech gap guard (safe when end_turn runs without begin_turn)
        self._awaits_reply = False      # kernel signal that the current final answer awaits a human reply
        self._pending_start = 0.0       # monotonic start of active tool call
        self._live_at = 0.0             # throttle clock for live line redraws

    def _output_pane(self):
        pane = getattr(self.console, "_pane", None)
        if pane is not None and hasattr(pane, "append_live_tail"):
            return pane
        bound = getattr(self._on_output, "__self__", None)
        if bound is not None and hasattr(bound, "append_live_tail"):
            return bound
        return None

    def _nudge(self) -> None:
        """After output/state changes: let the pane follow the tail + redraw."""
        if self._on_output is not None:
            self._on_output()
        else:
            _invalidate()

    def _ui_lang(self) -> str:
        return i18n.resolve_lang(explicit=self._lang)

    def _wall_hms(self) -> str:
        if callable(self._time_fn):
            return str(self._time_fn())
        return time.strftime("%H:%M:%S")

    def _style(self, role: str) -> str:
        return style_for(role, console=self.console)

    # ---- welcome ------------------------------------------------------------
    @renders_block("speech")
    def welcome(self, account, cwd: str, surface: str) -> None:
        """One-time launch splash, trimmed to what a human actually needs:
        the WEBBEE CODE logo (the brand), ONE identity line (who am I / plan —
        plan status shows only when it needs attention), the privacy promise
        (true, enforced claims only — see WELCOME_PRIVACY above), and one hint
        line to get going. Runs BEFORE the dock starts. Clears the screen ONLY
        in the non-pane path (the full-screen dock owns its own alternate
        screen — clearing there would corrupt it).

        Every line is wrapped in `Align.center` (W2 front-2, replay-safe)
        instead of a baked `.center(w)` string."""
        if self._on_output is None:
            self.console.clear()

        if getattr(account, "signed_in", False) and getattr(account, "lang", ""):
            i18n.set_account_lang(account.lang)

        lang = self._ui_lang()
        brand_s = self._style("brand")
        accent_s = self._style("accent")
        muted_s = self._style("muted")
        text_s = self._style("text")

        self.console.print()
        self.console.print(Align.center(Text(WEBBEE_CODE, style=brand_s)))
        self.console.print(Align.center(Text("🐝", style=brand_s)))
        self.console.print(Align.center(Text("ICNLI AI Cloud OS · Agent", style=accent_s)))
        self.console.print(Align.center(Text("·  i m p e r a l . i o  ·", style=muted_s)))
        self.console.print()
        if account.signed_in:
            who = account.email or ""
            if account.nickname:
                who += f" · @{account.nickname}"
            if account.plan:
                who += f" · {i18n.t('welcome_plan', lang=lang, plan=account.plan)}"
                if account.plan_status and account.plan_status != "active":
                    who += f" ({account.plan_status})"
            self.console.print(Align.center(
                Text.assemble((i18n.t("welcome_signed_in", lang=lang), muted_s), (who, text_s))))
        else:
            self.console.print(Align.center(Text(i18n.t("welcome_not_signed_in", lang=lang), style=muted_s)))
        self.console.print()
        self.console.print(Align.center(Text(i18n.t("welcome_privacy", lang=lang), style=text_s)))
        self.console.print(Align.center(Text(i18n.t("welcome_privacy_detail", lang=lang), style=muted_s)))
        self.console.print()
        self.console.print(Align.center(Text(i18n.t("welcome_hint", lang=lang), style=muted_s)))
        self.console.print()
        self._nudge()

    @renders_block("speech")
    def banner(self) -> None:
        """The Webbee Code brand logo, printed at the top of every NEW session
        tab (0.3.29) so each tab opens with the logo the launch splash has
        always carried — just the brand block, no identity/privacy (those stay
        on the one-time boot `welcome`). Align.center = reflow-safe."""
        brand_s = self._style("brand")
        accent_s = self._style("accent")
        muted_s = self._style("muted")
        self.console.print()
        self.console.print(Align.center(Text(WEBBEE_CODE, style=brand_s)))
        self.console.print(Align.center(Text("🐝", style=brand_s)))
        self.console.print(Align.center(Text("ICNLI AI Cloud OS · Agent", style=accent_s)))
        self.console.print(Align.center(Text("·  i m p e r a l . i o  ·", style=muted_s)))
        self.console.print()
        self._nudge()

    # ---- turn lifecycle -------------------------------------------------
    def begin_turn(self) -> None:
        self._tools = 0
        self._started = self._clock()
        self._current = ""
        self._pending = ("", "")
        self.tokens = 0        # per-turn live counters (usage frames are per-turn cumulative)
        self.credits = 0
        self._busy = True
        self._reconnecting = 0
        self._reconnect_since = None
        self._turn_failed = False
        self._parked = False
        # webbee-code-click-to-expand-v1: fresh per-turn -- step numbering
        # (and thus which printed record maps to which step) restarts with
        # every turn, exactly like self.steps itself does in session.py.
        self._step_index = 0
        self._step_records = {}
        self._step_gap = False     # the gap just below is the first step's own: none is added above its thought
        self.clear_answer_delta()
        self.console.print()   # breathing room between the user's message and the response
        self._nudge()

    def mark_turn_failed(self) -> None:
        """The turn ended in an ERROR (not a user stop): the dock's drain rule
        holds the type-ahead queue instead of burning one queued line into
        each failing turn (W1 front-3b). One-turn flag; begin_turn clears."""
        self._turn_failed = True

    def marathon_parked(self, reason: str) -> None:
        """The run PARKED (runaway/consent/credits — kernel keeps its task
        queue alive waiting for a wake). end_turn must NOT clear the remote
        rows: they are still queued server-side; the panel would lie
        (W1 front-3b, the post-runaway 'empty panel over a non-empty kernel
        queue'). Rows re-tag ⏸ parked; the next run's task_dequeued frames
        remove them by iid as the kernel drains."""
        self._parked = True

    @renders_block("speech", "question")
    def end_turn(self, final_text: str) -> None:
        # I-VISIBLE-ASSISTANT-QUESTION: pop the fact session.py stashed on
        # THIS call (set-then-consumed, never lingers past one turn) --
        # getattr default False covers every sink that never sets it (a
        # bare test double, or a turn that never reached the kernel signal).
        _awaits_reply = bool(getattr(self, "_awaits_reply", False))
        self._awaits_reply = False
        self._busy = False
        # The kernel session's own queue only exists while a run is live —
        # once this turn returns COMPLETE or user-stopped, the terminal no
        # longer streams its dequeue frames, so any leftover remote rows
        # would linger as phantoms: clear them (in place — the panel holds
        # this list object). A PARKED turn is different: the kernel queue is
        # still alive server-side waiting for a wake, so the rows are kept
        # (tagged parked, ⏸ in the panel) instead of wiped — the next run's
        # task_dequeued frames remove them by iid as the kernel drains.
        if self._parked:
            for r in self.remote_pending:
                r["parked"] = True
            self._parked = False
        else:
            self.remote_pending.clear()
        # Sticky-todo scrollback record (0.3.15): in the dock the live panel
        # replaced the inline re-renders, so print the FINAL checklist state
        # ONCE per turn that touched it — the transcript keeps the history
        # while the panel itself persists (sticky) into idle.
        if self._on_output is not None and self._todos_dirty and self.current_todos:
            done, total = self._todo_counts
            self._todos_inline(self.current_todos, total, done)
        self._todos_dirty = False
        self.clear_answer_delta()
        final_text = _clean(final_text)
        lang = self._ui_lang()
        block_kind = "question" if (_awaits_reply and final_text) else "speech"
        if final_text:
            if self._tools or self._step_gap:
                self.console.print()   # separation after steps before the focus block
            from webbee.expand import Copyable
            title = i18n.t("needs_reply", lang=lang) if _awaits_reply else i18n.t("speaker_webbee", lang=lang)
            glyph_key = "question" if _awaits_reply else "brand"
            header = GridHeader(
                block_kind=block_kind,
                title=title,
                glyph_key=glyph_key,
                meta=self._wall_hms(),
                action=f"{GLYPHS['copy']} {i18n.t('copy', lang=lang)}",
                action_narrow=GLYPHS["copy"],
            )
            self.console.print(Copyable(header, final_text.strip()))
            self.console.print(Padding(Markdown(final_text), (0, 0, 0, 4)))
        elapsed = self._elapsed()
        self.session_tokens += self.tokens
        self.session_credits += self.credits
        elapsed_str = i18n.fmt_elapsed(elapsed, lang=lang)
        actions_wide = i18n.fmt_actions(self._tools, lang=lang, narrow=False)
        actions_narrow = i18n.fmt_actions(self._tools, lang=lang, narrow=True)
        tok_str = i18n.t("footer_tokens", lang=lang, tokens=_fmt_tokens(self.tokens))
        cr_val = format_credits(self.credits)
        cr_str = i18n.t("footer_credits", lang=lang, credits=cr_val) if cr_val else ""
        sess_str = (
            i18n.t("footer_session", lang=lang, tokens=_fmt_tokens(self.session_tokens))
            if self.session_tokens > 0
            else ""
        )

        wide_parts = [elapsed_str, actions_wide, tok_str]
        narrow_parts = [elapsed_str, actions_narrow, tok_str]
        if cr_str:
            wide_parts.append(cr_str)
            narrow_parts.append(cr_str)
        if sess_str and not _awaits_reply:
            wide_parts.append(sess_str)

        trailing = i18n.t("waiting_reply", lang=lang) if _awaits_reply else ""
        self.console.print(
            GridFooter(
                block_kind=block_kind,
                summary=" · ".join(wide_parts),
                summary_narrow=" · ".join(narrow_parts),
                trailing=trailing,
            )
        )
        self.console.print()   # breathing room before the next prompt
        self._nudge()

    @renders_block("error")
    def error_block(
        self,
        message: str,
        *,
        source: str = "",
        severity: str = "error",
        title: str | None = None,
        glyph_key: str | None = None,
        footer: str = "",
    ) -> None:
        """Render a unified borderless ``error`` block (danger or warning) with 1-col glyph and Copyable header."""
        from webbee.expand import Copyable

        lang = self._ui_lang()
        clean_msg = _clean(message).replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ").strip()
        clean_src = _clean(source).strip()
        clean_footer = _clean(footer).strip()

        is_warn = severity == "warning"
        accent_role = "warning" if is_warn else "danger"
        border_role = "warning_border" if is_warn else "danger_border"
        g_key = glyph_key or ("warn" if is_warn else "fail")
        if g_key not in GLYPHS:
            g_key = "warn" if is_warn else "fail"
        head_title = _clean(title).strip() if title else i18n.t("warning_title" if is_warn else "error_title", lang=lang)
        ts = self._wall_hms()
        meta = f"{clean_src} · {ts}" if clean_src else ts

        header = GridHeader(
            block_kind="error",
            title=head_title,
            glyph_key=g_key,
            meta=meta,
            action=f"{GLYPHS['copy']} {i18n.t('copy', lang=lang)}",
            action_narrow=GLYPHS["copy"],
            accent_role=accent_role,
            border_role=border_role,
        )
        copy_payload = clean_msg or head_title
        self.console.print(Copyable(header, copy_payload))
        if clean_msg:
            self.console.print(Padding(Text(clean_msg, style=self._style("text")), (0, 0, 0, 4)))
        if clean_footer:
            self.console.print(
                GridFooter(
                    block_kind="error",
                    summary=clean_footer,
                    border_role=border_role,
                )
            )
        self._step_gap = True
        self._nudge()

    @renders_block("error")
    def note(
        self,
        message: str,
        *,
        level: str = "info",
        source: str = "",
        title: str | None = None,
        glyph_key: str | None = None,
    ) -> None:
        if level in ("error", "warning"):
            self.error_block(message, source=source, severity=level, title=title, glyph_key=glyph_key)
            return
        # _pad (not a "  " prefix) so a wrapped line keeps the gutter — a bare
        # prefix indents only the first visual line and continuations hug the
        # screen edge. Uses terminal default text style for dark+light readability.
        t_now = self._wall_hms()
        self.console.print(_pad(Text.assemble(
            (f"{t_now} ", self._style("muted")),
            (_clean(message), self._style("text")),
        )))
        self._nudge()

    @renders_block("error")
    def reconnecting(self, attempt: int, delay: float) -> None:
        """Stream transport down (W1 front-5): attempt>0 arms the toolbar's
        `⟳ reconnecting` state (busy stays true — the steer poller keeps off);
        attempt==0 clears it, printing ONE honest warning block when the outage
        lasted >300s (the 24h/10k durable stream may have trimmed frames past our
        Last-Event-ID — progress lines may be missing, work is NOT lost)."""
        if attempt:
            if self._reconnect_since is None:
                self._reconnect_since = self._clock()
            self._reconnecting = int(attempt)
        else:
            since, self._reconnect_since = self._reconnect_since, None
            self._reconnecting = 0
            if since is not None and self._clock() - since > 300:
                lang = self._ui_lang()
                self.error_block(
                    i18n.t("reconnected_long_outage", lang=lang),
                    severity="warning",
                    title=i18n.t("reconnecting_title", lang=lang),
                    glyph_key="warn",
                )
                return
        self._nudge()

    def todos(self, items: list, total: int, done: int) -> None:
        """Checklist state for the coding TODO scratchpad. The kernel
        republishes the FULL list on every todo_write; each update replaces
        `current_todos` IN PLACE (the dock's sticky todo panel holds this
        list object and re-reads it every redraw — 0.3.15, no more inline
        scroll-away in the dock; end_turn prints the final checklist ONCE as
        the scrollback record). Headless / non-dock sinks (no on_output pane)
        keep today's full inline render. Defensive both ways: malformed items
        are skipped, bad counts degrade, never raises."""
        rows = []
        for item in (items if isinstance(items, (list, tuple)) else ()):
            if not isinstance(item, dict):
                continue                       # malformed entry — skip, never raise
            content = _clean(item.get("content", "")).strip()
            if not content:
                continue
            rows.append({"content": content,
                         "status": str(item.get("status", "") or "")})
        self.current_todos[:] = rows           # in place — the panel holds this list
        try:
            self._todo_counts = (int(done), int(total))
        except (TypeError, ValueError):
            self._todo_counts = (sum(1 for r in rows if r["status"] == "completed"),
                                 len(rows))
        self._todos_dirty = True
        if self._on_output is not None:        # dock: the sticky panel renders it live
            self._nudge()
            return
        self._todos_inline(items, total, done)

    def _todos_inline(self, items, total, done) -> None:
        """The Claude-Code-style INLINE checklist render (the pre-0.3.15
        behavior, verbatim): one line per item — ✓ completed (dim, struck) ·
        ▶ in progress (bold, so "what's happening now" pops) · ○ pending
        (muted), order preserved. Used by the headless/non-dock path on every
        todo frame and by end_turn's one-shot scrollback record in the dock."""
        try:
            head = f"📋 Todos ({int(done)}/{int(total)})"
        except (TypeError, ValueError):
            head = "📋 Todos"
        body = Text()                          # empty base style — segments below
        body.append(head, style=f"bold {_BEE}")   # carry their OWN, no bleed-through
        for item in (items if isinstance(items, (list, tuple)) else ()):
            if not isinstance(item, dict):
                continue                       # malformed entry — skip, never raise
            content = _clean(item.get("content", "")).strip()
            if not content:
                continue
            status = str(item.get("status", "") or "")
            if status == "completed":
                glyph, g_style, t_style = "✓", "green", "dim strike"
            elif status == "in_progress":
                glyph, g_style, t_style = "▶", f"bold {_BEE}", "bold"
            else:                              # pending / unknown -> not started yet
                glyph, g_style, t_style = "○", "grey66", "grey66"
            body.append(f"\n  {glyph} ", style=g_style)
            body.append(content, style=t_style)
        self.console.print(_pad(body))
        self._nudge()

    @renders_block("speech")
    def user_echo(self, text: str) -> None:
        """Commit the just-sent user message as a clean unboxed speech line
        using terminal-default text color (readable on dark and light themes)."""
        t_now = self._wall_hms()
        line = Text()
        line.append(f"{GLYPHS['user']} ", style=self._style("brand"))
        line.append(_clean(text), style=self._style("text"))
        line.append(f" · {t_now}", style=self._style("muted"))
        self.console.print(_pad(line))
        self._nudge()

    def remote_queued(self, origin: str, text: str, iid: str) -> None:
        """Full-queue-layer K1 (`task_queued` frame): a follow-up queued into
        the RUNNING kernel session from another surface shows in the live
        queue panel the instant it queues — tagged `[origin]`, "as if typed".
        DISPLAY-ONLY: it renders above the local rows but is never pullable
        (↑/click) — the kernel owns it; only a `task_dequeued` (or turn end)
        removes it. This is the ONE reconciliation chokepoint (0.3.16): the
        steer_iid minted at enqueue time dedups the display too — a frame
        delivered twice (publish retry / SSE resume) never doubles a row, and
        the echo of a terminal-injected line whose POST merely LOOKED failed
        removes its local fallback twin (the echo is positive proof it
        landed; kernel-owned = one row). Empty iid (legacy kernels) always
        appends — text is never a dedup key."""
        iid = str(iid or "")
        if iid:
            if any(r.get("iid") == iid for r in self.remote_pending):
                self._nudge()
                return
            lp = self.local_pending
            if lp is not None:
                twin = next((q for q in lp if getattr(q, "iid", "") == iid), None)
                if twin is not None:
                    try:
                        lp.remove(twin)
                    except ValueError:
                        pass
        self.remote_pending.append({"origin": _clean(str(origin or "")),
                                    "text": _clean(str(text or "")),
                                    "iid": iid})
        self._nudge()

    def agent_message(self, text: str, iid: str = "", whole: str = "", who: str = "",
                      session: str = "", when: str = "") -> None:
        """Another agent's message landed in the session (either a running
        `task_queued[origin=agent]` frame or an idle-steer pickup): rendered
        through the unified ``webbee.blocks`` card (header with sender /
        session / time, Markdown body, muted bottom disclaimer, ``Copyable``).
        Kernel job end-facts arriving over the agent channel route through
        ``job_card_from_text`` on the same unified card. Display-only; a frame
        delivered twice (publish retry / SSE resume) prints once."""
        iid = str(iid or "")
        seen = self.__dict__.setdefault("_agent_seen", set())
        if iid and iid in seen:
            return
        if iid:
            seen.add(iid)
        from webbee import blocks
        raw = str(whole or "") if whole else str(text or "")
        if blocks.is_job_payload(raw, who=who):
            card = blocks.job_card_from_text(raw)
        else:
            card = blocks.agent_card(
                str(text or ""),
                whole=str(whole or ""),
                who=str(who or ""),
                session=str(session or ""),
                when=str(when or ""),
                agent_mark=AGENT_MARK,
            )
        self.console.print(card)
        self._nudge()

    def agent_sent(self, to: str, whole: str, ok: bool = True, note: str = "",
                   iid: str = "", when: str = "") -> None:
        """THIS session's agent wrote to another session (a kernel
        ``agent_message_sent`` frame): rendered through the same unified
        ``webbee.blocks`` card (Markdown body, ``Copyable``, red footer on
        delivery refusal). Display-only; a frame delivered twice prints once."""
        iid = str(iid or "")
        seen = self.__dict__.setdefault("_agent_seen", set())
        if iid and iid in seen:
            return
        if iid:
            seen.add(iid)
        from webbee import blocks
        card = blocks.agent_sent_card(
            str(to or ""),
            str(whole or ""),
            ok=bool(ok),
            note=str(note or ""),
            when=str(when or ""),
            agent_mark=AGENT_MARK,
        )
        self.console.print(card)
        self._nudge()

    def job_notice(self, raw_text: str = "", *, job_id: str = "", title: str = "",
                   status: str = "", duration: str = "", body: str = "",
                   footer: str = "", raw_copy: str = "", iid: str = "",
                   fold_after: int = 12) -> None:
        """A background job event (start, completion, or `/job N` output):
        rendered through the SAME unified ``webbee.blocks`` card as agent
        messages, with status/duration header, folded long output (showing how
        many lines are hidden, click to expand), and ``Copyable`` click-copy."""
        iid = str(iid or "")
        seen = self.__dict__.setdefault("_job_seen", set())
        if iid and iid in seen:
            return
        if iid:
            seen.add(iid)
        from webbee import blocks
        if job_id or status or (body and not raw_text):
            card = blocks.job_card(
                job_id=job_id or "job",
                title=title,
                status=status or "info",
                duration=duration,
                body=body,
                footer=footer,
                raw_copy=raw_copy,
                fold_after=fold_after,
            )
        else:
            card = blocks.job_card_from_text(str(raw_text or ""), fold_after=fold_after)
        self.console.print(card)
        self._nudge()

    def remote_dequeued(self, origin: str, iid: str) -> None:
        """The kernel drained (or dedup-dropped) one queued item
        (`task_dequeued` frame): remove its panel row by `iid`. The
        oldest-same-origin fallback is LEGACY-ONLY (empty iid — the kernel
        queue is FIFO, so the oldest row of that origin is the one that just
        started): a NON-empty unmatched iid is a no-op, because the kernel
        emits one dequeue per pop INCLUDING dedup-dropped twins, and a twin's
        second dequeue must never eat a different same-origin row. Nothing
        matched → no-op (the row was already cleared or never announced)."""
        iid = str(iid or "")
        origin = _clean(str(origin or ""))
        rows = self.remote_pending
        idx = next((i for i, r in enumerate(rows) if iid and r.get("iid") == iid),
                   None)
        if idx is None and not iid:
            idx = next((i for i, r in enumerate(rows) if r.get("origin") == origin),
                       None)
        if idx is None:
            return
        del rows[idx]
        self._nudge()

    def queued_run(self, remaining: int) -> None:
        """The tiny lifecycle marker printed right before a drained queued
        line starts: `▶ running queued message` (+ how many still wait) — a
        drain is never a silent start; the drained text's normal ❯ user_echo
        follows immediately."""
        tail = f" · {remaining} still queued" if remaining else ""
        self.console.print(_pad(Text.assemble(
            ("▶ ", f"bold {_BEE}"),
            (f"running queued message{tail}", "italic grey66"))))
        self._nudge()

    def foreign_turn(self, surface: str, role: str, text: str) -> None:
        """One tagged line for a turn that lives on ANOTHER surface (a
        Telegram/panel-steered turn on the shared stream, or a replayed prior
        turn). DISPLAY-ONLY: never touches _tools/tokens/_busy, so the
        terminal's own turn accounting stays uncontaminated. Agent messages and
        kernel job end-facts (e.g. replayed from thread history) render through
        the unified card instead of a raw single-line dump."""
        raw = str(text or "")
        clean_surf = _clean(surface)
        if clean_surf == "agent" or raw.lstrip().startswith(
            ("[MESSAGE FROM ANOTHER AGENT", "[A JOB OF THIS SESSION ENDED")
        ):
            self.agent_message(raw, whole=raw)
            return
        who = "you" if role == "user" else "🐝 webbee"
        surface = clean_surf
        tag = "" if surface in ("", "terminal") else f" [{surface}]"
        t_now = time.strftime("%H:%M:%S")
        self.console.print(_pad(Text.assemble(
            (f"{t_now} ", "dim grey50"),
            (f"{who}{tag}: {_clean(text)}", _BEE),
        )))
        self._nudge()

    def consent_dismissed(self, note: str) -> None:
        """Liveness A: the pending consent was answered on ANOTHER surface
        (e.g. relayed from Telegram) — the kernel park is over. Retire the
        pinned prompt so the dock leaves `approve? y/n`: cancel the armed
        Future (consent_pending() flips False, so the toolbar repaints out of
        the consent state on the next _nudge) and print ONE note-style line
        so the scrollback shows why the y/n prompt vanished."""
        if self._consent is not None and not self._consent.done():
            self._consent.cancel()
        self._consent = None
        self._consent_summary = ""
        self.console.print(_pad(Text(_clean(note), style=_BEE)))
        self._nudge()

    def clear(self) -> None:
        """/clear: wipe the pane/screen + reset the session counters. The
        sticky todo panel resets with it (in place — the panel holds the
        list object); a mid-run abort deliberately does NOT (the last known
        plan state is still true and the panel is always-on)."""
        self.console.clear()
        self.tokens = 0
        self.credits = 0
        self.session_tokens = 0
        self.session_credits = 0
        self._tools = 0
        self._current = ""
        self.current_todos.clear()
        self._todos_dirty = False
        self.clear_answer_delta()
        self._nudge()

    def abort(self) -> None:
        """Ctrl-C mid-turn: clear busy so the toolbar drops back to idle. No
        printing — the caller (repl.py) prints the note. Remote rows clear
        too — the stream is gone, their dequeue frames can never arrive."""
        self._busy = False
        self.remote_pending.clear()
        self.clear_answer_delta()
        self._nudge()

    # ---- TurnSink -------------------------------------------------------
    def tool_start(self, tool: str, args: dict) -> None:
        self._tools += 1
        arg = call_subject(tool, args)
        self._pending = (tool, str(arg))
        w = self.console.width
        self._current = f"{tool} {str(arg)[:trunc(w, 0.3, 40)]}".strip()
        self._nudge()  # the completed line is printed in tool_result

    def thinking_live(self, say: str) -> None:
        """The words she is writing now, before the thought is finished: the newest of them on the live line. The
        finished thought is printed by ``thinking``; nothing is printed here."""
        now = self._clock()
        if now - getattr(self, "_live_at", 0.0) < 0.1:
            return
        self._live_at = now
        text = " ".join(_clean(say).split())
        room = trunc(self.console.width, 0.7, 70)
        self._current = "💭 " + (text if len(text) <= room else "…" + text[-(room - 1):])
        self._nudge()

    @renders_block("speech")
    def answer_delta(self, text: str) -> None:
        """Incremental live answer text (Guide lead-in / streaming answer):
        appended to OutputPane's transient live tail and replaced by the
        complete Markdown answer at end_turn without duplication."""
        clean = _clean(text)
        if not clean:
            return
        self._live_answer += clean
        pane = self._output_pane()
        if pane is not None:
            pane.append_live_tail(clean)
        else:
            self._nudge()

    def clear_answer_delta(self) -> None:
        """Clear any unfinished live answer tail (end_turn, abort, or broken stream)."""
        self._live_answer = ""
        pane = self._output_pane()
        if pane is not None:
            pane.clear_live_tail()

    def tool_output(self, line: str) -> None:
        """The newest line a running local command printed: shown on the live line beside the command, so a long
        run is seen moving. Nothing is printed into the transcript -- the result line still says how it ended."""
        tool = self._pending[0]
        if not tool:
            return                                   # no command is running: a late line of one that ended
        now = self._clock()
        if now - getattr(self, "_live_at", 0.0) < 0.1:
            return                                   # at most ten redraws a second, whatever the command prints
        self._live_at = now
        w = self.console.width
        self._current = f"{tool} › {_clean(line).strip()[:trunc(w, 0.6, 60)]}"
        self._nudge()

    def tool_result(self, tool: str, ok: bool, summary: str, detail=None) -> None:
        # detail: {"args", "result"} of an action the client ran itself -- a click on the line opens it whole
        _tool, arg = self._pending if self._pending[0] else (tool, "")
        icon, category = _tool_meta(_tool, detail.get("args") if isinstance(detail, dict) else None)
        mark = "✓" if ok else "✗"
        mark_color = "bold green" if ok else "bold red"
        w = self.console.width
        duration_ms = 0
        if hasattr(self, "_pending_start") and self._pending_start > 0:
            duration_ms = max(0, int((self._clock() - self._pending_start) * 1000))
        self._pending = ("", "")
        self._pending_start = 0.0
        cost_cr = estimate_action_cost(_tool, arg)
        dur_str = f"{duration_ms}ms" if duration_ms > 0 else "<1ms"
        cost_str = f"{cost_cr:.2f} cr"
        self._step_index += 1
        idx = self._step_index
        line = Text()
        line.append(f"{idx}. ", style="dim")
        line.append(f"{icon}  ")
        line.append(f"{category:<12} ", style="bold white" if cost_cr > 0 else "none")
        prefix_len = len(f"{idx}. ") + 4 + 13 + _GUTTER
        right_len = 8 + 9 + 3 + len(_tool)
        available_arg = max(16, w - prefix_len - right_len - 2)
        arg_clean = _clean(arg).strip()
        if len(arg_clean) > available_arg:
            arg_disp = arg_clean[:available_arg - 1] + "…"
        else:
            arg_disp = arg_clean
        line.append(f"{arg_disp:<{available_arg}} ", style="cyan" if cost_cr > 0 else "none")
        line.append(f"{dur_str:>6}  ", style="dim")
        line.append(f"{cost_str:>7}  ", style="cyan" if cost_cr > 0 else "dim")
        line.append(f"{mark}  ", style=mark_color)
        line.append(f"{_tool}", style="dim grey50")
        clean_summary = _clean(summary).strip()
        if clean_summary:
            line.append(chr(10))
            line.append("   └─ ", style="dim grey50")
            line.append(clean_summary, style="dim")
        if isinstance(detail, dict):
            from webbee.expand import Expandable, step_body
            line.append("  ▸ click for all" if clean_summary else chr(10) + "   └─ ▸ click for all",
                        style="dim grey50")
            _args, _res = detail.get("args"), detail.get("result")
            if callable(detail.get("remote")):      # the server ran it: its record is asked for at the first open
                from webbee.expand import RemoteStep
                _remote = RemoteStep(_tool, _args, detail["remote"], _clean)
                _line = Expandable(_pad(line), lambda: _pad(_remote.body()), _remote.text)
                _line.remote = _remote
                self.console.print(_line)
            else:
                from webbee.expand import step_text
                self.console.print(Expandable(_pad(line), lambda: _pad(step_body(_tool, _args, _res, _clean)),
                                              lambda: step_text(_args, _res, _clean)))
        else:
            self.console.print(_pad(line))
        rc = getattr(self.console, "record_count", None)
        if callable(rc):
            self._step_records[rc() - 1] = self._step_index
        self._nudge()

    def step_for_record(self, record_idx: int) -> "int | None":
        """webbee-code-click-to-expand-v1: 1-based step number that produced
        `record_idx` (a pane RecordingConsole ring position), or None if that
        record isn't a tool_result line (e.g. a progress/thinking/banner
        line -- nothing to expand there, same as clicking blank space)."""
        return self._step_records.get(record_idx)

    async def ask_consent(self, app_id: str, tool: str, args: dict) -> str:
        """Ask for consent and return the user's RAW reply (trimmed only) —
        NEVER interpret (the kernel decides, ICNLI). When the dock is running
        the reply comes through the pinned box via an asyncio.Future (no
        blocking input on the event loop); otherwise fall back to the injected
        sync reader (tests / non-tty).

        webbee-code-consent-card-v1: this used to be one dim, easy-to-miss
        line in the feed plus a SEPARATE hint buried in the toolbar below --
        several users said it wasn't obvious what was even being asked, let
        alone how to answer it. Now it's a bordered card printed RIGHT IN
        THE CONVERSATION, at the moment it's asked -- same proven Panel this
        module already uses for the billing/login prompts, so it reflows to
        whatever width the terminal actually has (phone SSH client, a narrow
        tmux pane, a full-width window -- all get a readable card, not a
        clipped line). The question AND the "how to answer" instructions
        live in the SAME box, so there's nothing to hunt for elsewhere on
        screen. The protocol contract is unchanged: still a bare raw string
        relayed verbatim for the kernel to interpret (ICNLI, safe-by-default)."""
        label = _clean(f"{app_id}·{tool}" if app_id else tool)
        sal = _clean(_salient_arg(args))[:500]
        body = Text()
        body.append(label, style=f"bold {_ACCENT}")
        if sal:
            body.append("\n" + sal, style="white")
        body.append("\n\n")
        body.append("y", style="bold green")
        body.append(" / ", style="dim")
        body.append("yes", style="bold green")
        body.append("  →  do it     ", style="dim")
        body.append("n", style="bold red")
        body.append(" / ", style="dim")
        body.append("no", style="bold red")
        body.append("  →  skip it\n", style="dim")
        body.append("or just type your own reply in any language — Enter to send", style="dim")
        self.console.print(_pad(Panel(body, title="🔐 wants to do this — approve?",
                                      border_style=_BEE)))
        fut = self._arm_consent(label, sal)
        if fut is None:                       # non-tty / no running app
            try:
                raw = self._input("     ")
            except Exception:
                raw = "declined"
        else:
            self._nudge()
            try:
                raw = await fut
            except (asyncio.CancelledError, Exception):
                raw = "declined"
        self._consent = None
        self._consent_summary = ""
        raw = (raw or "").strip()
        self.console.print(Text("  ↳ " + raw, style="dim"))   # quiet echo of the reply
        self._nudge()
        return raw

    async def ask_yes_no(self, question: str, timeout: float = 60.0) -> bool:
        """Terminal-LOCAL one-tap confirm for a remotely-requested privilege
        upgrade (the autopilot safe-asymmetry): print the question and arm
        the SAME pinned-input future the consent prompt uses (the dock's
        Enter handler routes the raw reply here; the toolbar flips to the
        reply state). STRICT gate — True only on an explicit local yes
        (y/yes); n, an empty reply, no dock, a prompt error or the timeout
        all return False, so the caller keeps the current mode. This is a
        LOCAL policy decision, not a kernel consent, so the reply is
        interpreted here rather than relayed (ICNLI raw-relay applies to
        kernel consents only).

        webbee-code-consent-card-v1: same bordered-card treatment as
        ask_consent -- a bare "⚠ ..." line was just as easy to miss as the
        old one-line kernel consent was. The card reflows to the terminal's
        real width on any device, and states the y/n instructions right
        where the question is instead of leaving them implicit."""
        body = Text()
        body.append(_clean(question), style=f"bold {_BEE}")
        body.append("\n\n")
        body.append("y", style="bold green")
        body.append(" / ", style="dim")
        body.append("yes", style="bold green")
        body.append("  →  allow     ", style="dim")
        body.append("n", style="bold red")
        body.append(" / ", style="dim")
        body.append("no", style="bold red")
        body.append("  →  stay as-is (default)", style="dim")
        self.console.print(_pad(Panel(body, title="⚠ another surface is asking",
                                      border_style=_BEE)))
        fut = self._arm_consent(question, question)
        try:
            if fut is None:                    # non-tty / no dock → sync reader
                raw = self._input("     allow? [y/n] ")
            else:
                self._nudge()
                raw = await asyncio.wait_for(fut, timeout)
        except Exception:                      # timeout / prompt error → decline
            raw = ""
        finally:
            self._consent = None
            self._consent_summary = ""
        raw = (raw or "").strip().lower()
        self.console.print(Text("  ↳ " + (raw or "(no reply)"), style="dim"))
        self._nudge()
        return raw in ("y", "yes")

    def panel_release(self, panel_url: str, summary: str) -> None:
        body = Text.assemble(
            (summary + "\n\n" if summary else "", "white"),
            ("Approve it in your browser:\n", "white"),
            (f"  {panel_url}\n", f"bold {_ACCENT}"),
            ("Then ask again — you weren't charged.", "dim"),
        )
        self.console.print(_pad(Panel(body, title="💳 This costs money", border_style="magenta")))
        self._nudge()

    def login_prompt(self, user_code: str, url: str) -> None:
        """Device-code sign-in: show the URL to open + the code to enter, as a
        clear framed block. A bare print would be invisible in the full-screen
        dock, so this renders into the feed; the terminal then polls silently
        until you authorize in the browser."""
        body = Text.assemble(
            ("Open this URL in any browser (a phone is fine):\n", "white"),
            (f"  {url}\n\n", f"bold {_ACCENT}"),
            ("and enter this code:\n", "white"),
            (f"  {user_code}\n\n", f"bold {_BEE}"),
            ("Waiting for you to authorize…", "dim"),
        )
        self.console.print(_pad(Panel(body, title="🐝 Connect this terminal", border_style=_BEE)))
        self._nudge()

    def sessions_table(self, sessions) -> None:
        """Active sessions as a compact table (English-only): #, session, IP,
        last-seen, and a bee-yellow 'this device' marker for the current one."""
        from rich.table import Table
        self.console.print(Text("  Active sessions", style=f"bold {_BEE}"))
        if not sessions:
            self.console.print(Text("  (none)", style="dim"))
            self._nudge()
            return
        t = Table(show_header=True, header_style="dim", box=None, padding=(0, 3, 0, 0))
        t.add_column("#", style="dim", justify="right")
        t.add_column("session")
        t.add_column("ip", style="dim")
        t.add_column("last seen", style="dim")
        t.add_column("age", style="dim")
        t.add_column("")
        for i, s in enumerate(sessions, 1):
            label = str(s.get("label") or s.get("surface") or "?")
            ip = str(s.get("ip_address") or "-")
            seen = str(s.get("last_seen_at") or "")[:16].replace("T", " ")
            # home-tab-durations-v1: how long this session has existed,
            # from the server's own created_at -- "" (blank cell) on an
            # older gateway that doesn't send it yet, never a fake age.
            age = _age_from_iso(str(s.get("created_at") or ""))
            here = Text("this device", style=f"bold {_BEE}") if s.get("current") else Text("")
            t.add_row(str(i), label, ip, seen, age, here)
        self.console.print(_pad(t))
        self.console.print(Text("  /sessions revoke <#>  ·  /logout-others", style="dim"))
        self._nudge()

    def tool_diff(self, tool: str, diff: str) -> None:
        """0.3.40 (I-STREAM-STEP-DIFF): a compact unified diff right after a
        write_file/edit_file/multi_edit result -- "what did that edit
        actually change", without opening the file yourself. Manually
        colored (no Syntax/pygments dependency, no extra import weight):
        `+` lines green, `-` lines red, `@@` hunk headers dim-cyan, file
        header lines (`---`/`+++`) and everything else dim -- the same
        3-color convention `git diff` itself uses, just plain Rich Text so
        it costs nothing beyond what's already imported. Wrapped in the SAME
        dim-bordered Panel as `step_detail` for one consistent "extra detail"
        visual language, title names the tool so it reads standalone even if
        scrolled past the result line above it."""
        if not diff:
            return
        body = Text()
        lines = diff.splitlines()
        cap = 200   # hard render cap -- _DIFF_CAP already bounds chars; this bounds LINES
        shown = lines[:cap]
        for i, line in enumerate(shown):
            if i:
                body.append("\n")
            if line.startswith("+++") or line.startswith("---"):
                body.append(_clean(line), style="dim bold")
            elif line.startswith("@@"):
                body.append(_clean(line), style="cyan dim")
            elif line.startswith("+"):
                body.append(_clean(line), style="green")
            elif line.startswith("-"):
                body.append(_clean(line), style="red")
            else:
                body.append(_clean(line), style="dim")
        cap = 40 if len(lines) > 60 else cap      # a long diff shows its head; a click opens the rest in place
        panel_lines = lines[:cap]
        if len(lines) > cap:
            body = Text()
            for i, line in enumerate(panel_lines):
                if i:
                    body.append("\n")
                body.append(_clean(line), style=("dim bold" if line.startswith(("+++", "---")) else
                                                 "cyan dim" if line.startswith("@@") else
                                                 "green" if line.startswith("+") else
                                                 "red" if line.startswith("-") else "dim"))
            body.append(f"\n… {len(lines) - cap} more lines (truncated here) -- ▸ click for all", style="dim italic")
        panel = _pad(Panel(body, border_style="dim", title=f"diff · {tool}" if tool else "diff",
                           title_align="left"))
        if len(lines) > cap:
            from webbee.expand import Expandable, diff_rest
            _rest = lines[cap:]
            _all = "\n".join(_clean(ln) for ln in lines)
            self.console.print(Expandable(panel, lambda: _pad(diff_rest(_rest, _clean)), lambda: _all))
        else:
            self.console.print(panel)
        self._nudge()

    def step_detail(self, detail: dict) -> None:
        """P1b drill-down: one bordered block — facts row + bounded
        args/result previews (already PII-masked server-side)."""
        def _prev(p):
            p = p or {}
            note = f"  (truncated, {p.get('total_bytes', 0)} bytes total)" if p.get("truncated") else ""
            return (_clean(p.get("preview", ""))[:2000]) + note

        mark = "✓" if detail.get("ok") else "✗"
        head = (f"{mark} {detail.get('app_id', '')}·{detail.get('tool', '')}  "
                f"{(detail.get('duration_ms', 0) or 0) / 1000:.1f}s  "
                f"trace {detail.get('trace_id', '')}")
        body = f"{head}\n\nargs:\n{_prev(detail.get('args'))}\n\nresult:\n{_prev(detail.get('result'))}"
        self.console.print(_pad(Panel(body, border_style="dim", title="step detail", title_align="left")))
        self._nudge()

    def progress(self, text: str) -> None:
        if text:
            self.console.print(_pad(Text(_clean(text), style="dim italic")))
            self._nudge()

    def thinking(self, text: str, tier: str = "", say: str = "", kind: str = "", lines=None) -> None:
        if self._current.startswith("💭 "):
            self._current = ""            # the thought is finished: its live line gives way to the printed block
        # System-driven reasoning as a distinct 💭 block — visually colored in the active
        # model's hue family so the user immediately perceives which model is reasoning.
        # A frame that names its parts (kind): the words for the person (say) are the block; the step's protocol
        # (lines: learned / expect / need) is one small dim line under it, cut to the width; a provider's own
        # reasoning stream (native) is not drawn. The owner, 2026-11-26: "the right thoughts, not everything
        # in a row". The kernel names the parts, this only draws them.
        if kind:
            if kind == "native":
                return
            # the label comes off the wire as the value does: both are cleaned of terminal escapes
            proto = " · ".join(f"{_clean(str(k))}: {_clean(str(v))}" for k, v in (lines or {}).items()
                               if str(v or "").strip())
            if not (say or proto):
                return
            if not tier:
                try:
                    from webbee.tier_store import load_tier
                    tier = load_tier() or "webbeesmart"
                except Exception:
                    tier = "webbeesmart"
            t_now = time.strftime("%H:%M:%S")
            # a step stands apart from the one before it: one empty line above its thought (the owner 2026-11-26:
            # the steps ran into each other). Not after the turn's own opening gap -- never two in a row.
            if getattr(self, "_step_gap", False):
                self.console.print()
            self._step_gap = True
            if say:
                self.console.print(_pad(Text.assemble(
                    (f"{t_now} ", "dim grey50"), ("💭 ", "dim"), (_clean(say), _tier_thinking_style(tier)))))
            if proto:
                # the step's protocol is one small line cut to the width -- and a click opens it whole, each label
                # on its own line (before, what did not fit was simply gone past the right edge)
                from webbee.expand import Expandable, protocol_body
                shown = {_clean(str(k)): _clean(str(v)) for k, v in (lines or {}).items() if str(v or "").strip()}
                small = Text.assemble(("         " if say else f"{t_now} ", "dim grey50"), (proto, "dim grey50"))
                small.no_wrap, small.overflow = True, "ellipsis"
                self.console.print(Expandable(
                    _pad(small), lambda: _pad(protocol_body(shown)),
                    lambda: "\n".join(f"{k}: {v}" for k, v in shown.items())))
            self._nudge()
            return
        if text:
            if not tier:
                try:
                    from webbee.tier_store import load_tier
                    tier = load_tier() or "webbeesmart"
                except Exception:
                    tier = "webbeesmart"
            style = _tier_thinking_style(tier)
            t_now = time.strftime("%H:%M:%S")
            line = Text.assemble(
                (f"{t_now} ", "dim grey50"),
                ("💭 ", "dim"),
                (_clean(text), style),
            )
            self.console.print(_pad(line))
            self._nudge()

    @renders_block("error")
    def plan_blocked(self, tool: str) -> None:
        """Plan mode auto-declines writes/destructive. Tell the user WHY and how
        to allow it (Shift+Tab). Autopilot and default never reach this."""
        lang = self._ui_lang()
        clean_tool = _clean(tool).strip() or ("действие" if lang == "ru" else "action")
        self.error_block(
            i18n.t("plan_blocked_body", lang=lang, tool=clean_tool),
            severity="warning",
            source=i18n.t("plan_mode_source", lang=lang),
            glyph_key="warn",
        )

    def usage(self, tokens: int, credits: int) -> None:
        # Cumulative frame — trust the server's running totals verbatim.
        # Slice C: CREDITS (not raw $) — the kernel keeps the $ server-side.
        self.tokens = tokens
        self.credits = credits
        self._nudge()

    # ---- dock bridge (read by tui.run_session's toolbar + Enter binding) ---
    def status(self) -> dict:
        """Live state for the dock toolbar. The bottom counter shows the SESSION
        TOTAL (not per-turn): the running session total, plus the in-flight
        turn's spend while busy (so it grows live), with no double-count at idle
        (end_turn has already folded the finished turn into the session)."""
        return {"busy": self._busy, "current": self._current,
                "elapsed": self._elapsed(), "tools": self._tools,
                "tokens": self.session_tokens + (self.tokens if self._busy else 0),
                "credits": self.session_credits + (self.credits if self._busy else 0),
                "consent": self.consent_pending(),
                "reconnecting": self._reconnecting,
                "turn_failed": self._turn_failed}

    def is_busy(self) -> bool:
        return self._busy

    def consent_pending(self) -> bool:
        return self._consent is not None and not self._consent.done()

    def resolve_consent(self, raw: str) -> None:
        """Called by the dock's Enter binding when a consent reply is awaited —
        hands the RAW reply verbatim to the awaiting ask_consent (ICNLI)."""
        if self.consent_pending():
            self._consent.set_result(raw)

    def cancel_consent(self, reason: str = "declined") -> None:
        """Cancel or decline a pending consent prompt safely (e.g. Esc key pressed,
        window closed, or cancelled by user). Prevents terminal freezes."""
        if self.consent_pending():
            self._consent.set_result(reason)

    # ---- internals ------------------------------------------------------
    def _arm_consent(self, label: str, summary: str):
        """Create the consent Future iff a dock is running; else None (caller
        falls back to sync input)."""
        try:
            from prompt_toolkit.application import get_app_or_none
            if get_app_or_none() is None:
                return None
            self._consent = asyncio.get_running_loop().create_future()
            self._consent_summary = summary or label
            return self._consent
        except Exception:
            return None

    def _elapsed(self) -> float:
        if self._started is None:
            return 0.0
        return self._clock() - self._started
