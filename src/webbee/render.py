import asyncio
import re
import time

from rich.align import Align
from rich.console import Console, Group
from rich.markdown import Markdown
from rich.padding import Padding
from rich.text import Text

from webbee.proof_note import proof_note
from webbee.banner_art import WEBBEE_CODE
from webbee import i18n
from webbee.sizing import trunc
from webbee.pricing_constants import estimate_action_cost
from webbee.ui_tokens import (
    BODY_INDENT,
    GLYPHS,
    GridBlock,
    GridFooter,
    GridHeader,
    format_credits,
    is_narrow,
    mode_role,
    renders_block,
    style_for,
    tier_display_name,
    tier_role,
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


_SHELL_KIND_RU = MappingProxyType({"read": "Чтение (shell)", "check": "Проверка", "change": "Терминал"})
_KERNEL_TOOL_RU = MappingProxyType({
    "vault_log_read": "Чтение лога", "read_symbol": "Чтение кода",
    "outline": "Чтение кода", "recall": "Память", "recall_context": "Память",
    "state_lens": "Состояние", "search_history": "Поиск истории",
    "live_sessions": "Сессии", "message_session": "Сообщение",
})


def _tool_category(tool: str, args=None, *, lang: str = "en") -> str:
    """Localized 1-language category label for a tool call (no 2-col emoji)."""
    t = (tool or "").strip()
    if lang != "ru":
        return _tool_meta(t, args)[1]
    if t in ("bash", "shell", "run_command") and isinstance(args, dict):
        kind = str((args.get("effect") or {}).get("kind") or "") if isinstance(args.get("effect"), dict) else ""
        if kind in _SHELL_KIND_RU:
            return _SHELL_KIND_RU[kind]
    if t in _KERNEL_TOOL_RU:
        return _KERNEL_TOOL_RU[t]
    if t.startswith("conn-ssh"):
        return "SSH"
    if t in ("read_file", "read_document"):
        return "Чтение файла"
    if t in ("edit_file", "multi_edit"):
        return "Правка файла"
    if t == "write_file":
        return "Запись файла"
    if t in ("grep_code", "search_code"):
        return "Поиск кода"
    if t in ("glob", "list_dir"):
        return "Список файлов"
    if t in ("bash", "shell"):
        return "Терминал"
    if t in ("web_search", "read_url", "read_url_rendered"):
        return "Веб"
    if t in ("view_image", "inspect_page"):
        return "Зрение"
    if t.startswith("tasks"):
        return "Задачи"
    if t.startswith("notes"):
        return "Заметки"
    if t.startswith("mail"):
        return "Почта"
    return t


_BEE = "yellow"       # bee-yellow brand accent — logo / 🐝 / notes / busy dot ONLY
# 1-cell non-VS16 envelope glyph (U+2709) so header rules align to exact width W.
AGENT_MARK = f"{GLYPHS['external']} [agent] "
_ACCENT = "cyan"      # interactive chrome ONLY — live caret / mode / panel url


def _tier_thinking_style(tier: str, *, console=None) -> str:
    """Dual-contrast thinking style mapped to the active model tier hue (Smart teal / SuperSmart blue / UltraSmart magenta)."""
    base = style_for(tier_role(tier, bold=False), console=console)
    if not base:
        return ""
    # Strip bold so reasoning reads calmer than headers while keeping dual-contrast hue.
    parts = [p for p in base.split() if p != "bold"]
    return "italic " + " ".join(parts) if parts else "italic"


_SLOW_STEP_MS = 2000


class _StepLine:
    """Reflow-safe unified ``step`` summary line (width-aware across 60/80/120 cols, no 2-col emojis,
    colored by active model tier, showing elapsed time inline only for slow steps >= 2s)."""

    def __init__(
        self,
        *,
        idx: int,
        ok: bool,
        category: str,
        tool: str,
        arg: str,
        summary: str,
        expandable: bool,
        lang: str,
        tier: str = "",
        duration_ms: int = 0,
    ) -> None:
        self.idx = idx
        self.ok = ok
        self.category = category
        self.tool = tool
        self.arg = arg
        self.summary = summary
        self.expandable = expandable
        self.lang = lang
        self.tier = tier
        self.duration_ms = int(duration_ms or 0)

    def __rich_console__(self, console, options):
        from rich.cells import cell_len

        width = options.max_width
        narrow = is_narrow(width)
        inner_w = max(20, width - BODY_INDENT)

        mark = GLYPHS["ok"] if self.ok else GLYPHS["fail"]
        mark_s = style_for("success" if self.ok else "danger", console=console)
        muted_s = style_for("muted", console=console)
        text_s = style_for("text", console=console)
        tier_s = style_for(tier_role(self.tier, bold=False), console=console) if self.tier else style_for("info", console=console)
        label_s = tier_s if self.tier else text_s

        line = Text()
        line.append(f"{mark} ", style=mark_s)
        line.append(f"{self.idx}. ", style=muted_s)
        if self.category and self.category != self.tool:
            line.append(self.category, style=label_s)
            line.append(f" · {self.tool}", style=muted_s)
        else:
            line.append(self.tool, style=label_s)

        arg_clean = " ".join(self.arg.split())
        if arg_clean:
            hint_reserve = 3 if (self.expandable and narrow) else 0
            budget = inner_w - cell_len(line.plain) - 3 - hint_reserve
            max_arg = max(8, min(20 if narrow else (28 if width <= 96 else 48), budget))
            arg_disp = arg_clean if len(arg_clean) <= max_arg else arg_clean[: max_arg - 1].rstrip() + "…"
            line.append(f" ({arg_disp})", style=tier_s)

        if self.duration_ms >= _SLOW_STEP_MS:
            dur_s = i18n.fmt_duration(self.duration_ms / 1000.0, lang=self.lang)
            line.append(f" · {dur_s}", style=muted_s)

        hint_text = (
            GLYPHS["collapsed"]
            if narrow
            else f"{GLYPHS['collapsed']} {i18n.t('details', lang=self.lang)}"
        )

        if self.summary:
            flat_sum = " ".join(self.summary.split())
            hint_w = (2 + cell_len(hint_text)) if self.expandable else 0
            fits_one_line = (
                "\n" not in self.summary
                and cell_len(line.plain) + 4 + cell_len(flat_sum) + hint_w <= inner_w
            )
            if fits_one_line:
                line.append(" -> ", style=muted_s)
                line.append(flat_sum, style=muted_s)
            else:
                line.append("\n  -> ", style=muted_s)
                line.append(self.summary, style=muted_s)

        if self.expandable:
            line.append(f"  {hint_text}", style=muted_s)

        yield Padding(line, (0, 0, 0, BODY_INDENT))


class _DiffBody:
    """Reflow-safe dual-contrast unified diff body without vertical ``│`` borders."""

    def __init__(self, lines: list[str], *, hidden_count: int = 0, lang: str = "en") -> None:
        self.lines = lines
        self.hidden_count = hidden_count
        self.lang = lang

    def __rich_console__(self, console, options):
        narrow = is_narrow(options.max_width)
        add_s = style_for("success", console=console)
        del_s = style_for("danger", console=console)
        hunk_s = style_for("info", console=console)
        muted_s = style_for("muted", console=console)
        head_s = style_for("text", console=console)
        if head_s == "" and style_for("muted", console=console):
            head_s = "bold"

        body = Text()
        for i, raw in enumerate(self.lines):
            if i:
                body.append("\n")
            ln = _clean(raw)
            if raw.startswith("+++") or raw.startswith("---"):
                body.append(ln, style=head_s)
            elif raw.startswith("@@"):
                body.append(ln, style=hunk_s)
            elif raw.startswith("+"):
                body.append(ln, style=add_s)
            elif raw.startswith("-"):
                body.append(ln, style=del_s)
            else:
                body.append(ln, style=muted_s)
        if self.hidden_count > 0:
            more = i18n.t("diff_more_lines", lang=self.lang, count=self.hidden_count)
            hint = GLYPHS["collapsed"] if narrow else f"{GLYPHS['collapsed']} {i18n.t('details', lang=self.lang)}"
            body.append(f"\n… {more}  {hint}", style=muted_s)
        yield Padding(body, (0, 0, 0, BODY_INDENT))


class _StepDetailBody:
    """Reflow-safe borderless body for ``RichSink.step_detail``."""

    def __init__(self, *, head: str, args_text: str, res_text: str, lang: str) -> None:
        self.head = head
        self.args_text = args_text
        self.res_text = res_text
        self.lang = lang

    def __rich_console__(self, console, options):
        muted_s = style_for("muted", console=console)
        text_s = style_for("text", console=console)
        args_lbl = i18n.t("expand_args_label", lang=self.lang)
        res_lbl = i18n.t("expand_result_label", lang=self.lang)
        body = Text()
        body.append(self.head, style=muted_s)
        body.append(f"\n\n{args_lbl}:\n", style=muted_s)
        body.append(self.args_text, style=text_s)
        body.append(f"\n\n{res_lbl}:\n", style=muted_s)
        body.append(self.res_text, style=text_s)
        yield Padding(body, (0, 0, 0, BODY_INDENT))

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
        self._kernel_notes: list[str] = []  # structured final.kernel_notes lines for the kernel block
        self._pending_start = 0.0       # monotonic start of active tool call
        self._live_at = 0.0             # throttle clock for live line redraws
        self._active_tier = ""          # active model tier for step/thought/footer tinting
        self._active_mode = ""          # active execution mode for user_echo ❯ arrow tinting
        self._answered_by = ""          # final.answered_by ('guide' | tier name)
        self._final_model_tier = ""     # final.model_tier from kernel
        self._guide_lines_seen: list[str] = []  # dedup inline Guide remarks within a turn

    def _resolve_active_tier(self, explicit: str = "") -> str:
        val = (explicit or "").strip().lower()
        if val:
            return val
        active = (getattr(self, "_active_tier", "") or "").strip().lower()
        return active or "webbeesmart"

    def _resolve_active_mode(self, explicit: str = "") -> str:
        val = (explicit or "").strip().lower()
        if val:
            return val
        return (getattr(self, "_active_mode", "") or "default").strip().lower()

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
        self._kernel_checked = 0
        self._tools = 0
        self._started = self._clock()
        self._first_words_at: float | None = None
        self._last_first_words_s: float | None = None
        self._current = ""
        self._pending = ("", "")
        self.tokens = 0        # per-turn live counters (usage frames are per-turn cumulative)
        self.credits = 0
        self._breakdown: dict = {}   # the charged turn's split (billing spec K.3), when the kernel sends it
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
        self._kernel_notes = []
        self._answered_by = ""
        self._final_model_tier = ""
        self._guide_lines_seen = []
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

    def kernel_checked(self, tool: str) -> None:
        """A call the kernel issued itself (tool_request by="kernel": its before/after evidence, the reality index,
        the code map's sync) -- the kernel's measurement, never her step: counted, shown as ONE quiet line before her
        next step or the answer (live 2026-12-05: its probes read as her "Shell Exec" repeats)."""
        self._kernel_checked = int(getattr(self, "_kernel_checked", 0) or 0) + 1

    def _flush_kernel_checked(self) -> None:
        n = int(getattr(self, "_kernel_checked", 0) or 0)
        if not n:
            return
        self._kernel_checked = 0
        try:
            line = Text(i18n.t("kernel_checked", lang=self._ui_lang()).format(n=n), style=self._style("muted"))
            self.console.print(Padding(line, (0, 0, 0, BODY_INDENT)))
        except Exception:
            pass

    @renders_block("speech", "question")
    def end_turn(self, final_text: str) -> None:
        self._flush_kernel_checked()
        # I-VISIBLE-ASSISTANT-QUESTION: pop the fact session.py stashed on
        # THIS call (set-then-consumed, never lingers past one turn) --
        # getattr default False covers every sink that never sets it (a
        # bare test double, or a turn that never reached the kernel signal).
        _awaits_reply = bool(getattr(self, "_awaits_reply", False))
        self._awaits_reply = False
        _raw_kn = getattr(self, "_kernel_notes", None)
        _kernel_notes = (
            [str(x).strip() for x in _raw_kn if str(x or "").strip()]
            if isinstance(_raw_kn, list)
            else []
        )
        self._kernel_notes = []
        # K2: the proof the answer was checked under (set by session.py on this turn's final, consumed here)
        _final_proof = getattr(self, "_final_proof", None)
        _final_proof_mode = str(getattr(self, "_final_proof_mode", "") or getattr(self, "_proof_mode", "") or "")
        self._final_proof, self._final_proof_mode, self._proof_mode = None, "", ""
        _answered_by = str(getattr(self, "_answered_by", "") or "").strip().lower()
        self._answered_by = ""
        _final_tier = str(getattr(self, "_final_model_tier", "") or "").strip().lower()
        self._final_model_tier = ""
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
        _first_at = getattr(self, "_first_words_at", None)
        self._first_words_at = None
        _first_s: float | None = None
        if _first_at is not None and self._started is not None:
            _first_s = max(0.0, min(elapsed, float(_first_at) - float(self._started)))
        self._last_first_words_s = _first_s
        self.session_tokens += self.tokens
        self.session_credits += self.credits
        elapsed_str = i18n.fmt_elapsed(elapsed, lang=lang)
        actions_wide = i18n.fmt_actions(self._tools, lang=lang, narrow=False)
        actions_narrow = i18n.fmt_actions(self._tools, lang=lang, narrow=True)
        tok_str = i18n.t("footer_tokens", lang=lang, tokens=_fmt_tokens(self.tokens))
        cr_val = format_credits(self.credits)
        cr_str = i18n.t("footer_credits", lang=lang, credits=cr_val) if cr_val else ""
        # billing spec K.3: the charged turn's own numbers -- fresh input, cache read, cache write, output -- and
        # the service part (judges, checks, memory) apart; the narrow footer keeps the one token count
        _b = getattr(self, "_breakdown", None) or {}
        tok_wide = (i18n.t("footer_breakdown", lang=lang, fresh=_fmt_tokens(int(_b.get("fresh_in") or 0)),
                           cache=_fmt_tokens(int(_b.get("cache_read") or 0)),
                           write=_fmt_tokens(int(_b.get("cache_write") or 0)),
                           out=_fmt_tokens(int(_b.get("out") or 0))) if _b else tok_str)
        _svc = format_credits(int(_b.get("service_credits") or 0)) if _b else ""
        if cr_str and _svc:
            cr_str = cr_str + " · " + i18n.t("footer_service", lang=lang, credits=_svc)
        sess_str = (
            i18n.t("footer_session", lang=lang, tokens=_fmt_tokens(self.session_tokens))
            if self.session_tokens > 0
            else ""
        )

        if _first_s is not None:
            first_str = i18n.fmt_elapsed(_first_s, lang=lang)
            wide_parts = [i18n.t("footer_first_words", lang=lang, first=first_str), elapsed_str, actions_wide, tok_wide]
            narrow_parts = [f"{first_str}/{elapsed_str}", actions_narrow, tok_str]
        else:
            wide_parts = [elapsed_str, actions_wide, tok_wide]
            narrow_parts = [elapsed_str, actions_narrow, tok_str]
        if cr_str:
            wide_parts.append(cr_str)
            narrow_parts.append(cr_str)
        if sess_str and not _awaits_reply:
            wide_parts.append(sess_str)

        trailing = i18n.t("waiting_reply", lang=lang) if _awaits_reply else ""
        badge = None
        if _answered_by == "guide":
            badge = (i18n.t("speaker_guide", lang=lang), "brand")
        else:
            _known_tiers = ("webbeesmart", "supersmart", "ultrasmart")
            _speaker_tier = (
                _final_tier
                if _final_tier in _known_tiers
                else (
                    _answered_by
                    if _answered_by in _known_tiers
                    else (
                        str(getattr(self, "_active_tier", "") or "").strip().lower()
                        if str(getattr(self, "_active_tier", "") or "").strip().lower() in _known_tiers
                        else ""
                    )
                )
            )
            if _speaker_tier:
                badge = (tier_display_name(_speaker_tier), tier_role(_speaker_tier, bold=True))
        self.console.print(
            GridFooter(
                block_kind=block_kind,
                summary=" · ".join(wide_parts),
                summary_narrow=" · ".join(narrow_parts),
                trailing=trailing,
                badge=badge,
            )
        )
        self.proof_lines(_final_proof, mode=_final_proof_mode)
        if _kernel_notes:
            self.kernel_notes(_kernel_notes)
        self.console.print()   # breathing room before the next prompt
        self._nudge()

    @renders_block("kernel")
    def proof_lines(self, proof, *, mode: str = "") -> None:
        """K2: the closing proof line under an answer and the labels the kernel found wrong -- quiet, never a block."""
        from webbee import proofs
        for ln in proofs.proof_lines(proof, mode=mode):
            try:
                self.console.print(Padding(Text(_clean(ln), style=self._style("muted")), (0, 0, 0, BODY_INDENT)))
            except Exception:
                pass

    @renders_block("speech")
    def late_answer(self, item: dict) -> None:
        """K2 (late_final): an answer that came after its turn had ended -- shown as that turn's correction, with its
        proof, quietly; it starts nothing."""
        from webbee import proofs
        text = _clean(str((item or {}).get("text") or "")).strip()
        proof = proofs.parse_proof((item or {}).get("proof"))
        if not text and not proof:
            return
        try:
            head = Text(i18n.t("late_answer", lang=self._ui_lang()), style=self._style("muted"))
            self.console.print(Padding(head, (0, 0, 0, BODY_INDENT)))
            if text:
                self.console.print(Padding(Text(text), (0, 0, 0, BODY_INDENT)))
        except Exception:
            pass
        self.proof_lines(proof, mode=str((item or {}).get("proof_mode") or ""))
        self._nudge()

    @renders_block("kernel")
    def proof_mode_changed(self, mode: str, reason: str = "") -> None:
        """K2: the Guide set or raised this turn's proof mode. Stored for the footer line; said once, quietly, only
        when it is stricter than the plain one (fast and normal are the everyday shapes, not news)."""
        prev = str(getattr(self, "_proof_mode", "") or "")
        self._proof_mode = mode
        if mode != "strict" or prev == "strict":
            return
        try:
            line = i18n.t("proof_mode_strict", lang=self._ui_lang()) + (f" -- {_clean(reason)}" if reason else "")
            self.console.print(Padding(Text(line, style=self._style("muted")), (0, 0, 0, BODY_INDENT)))
        except Exception:
            pass

    @renders_block("kernel")
    def kernel_notes(self, notes: list[str], *, meta: str = "") -> None:
        """Render the unified ``kernel`` block for ``final.kernel_notes`` (``/facts`` or unverified claims)."""
        clean_notes = [_clean(str(x)).strip() for x in (notes or []) if _clean(str(x)).strip()]
        if not clean_notes:
            return
        from webbee import blocks
        card = blocks.kernel_card(clean_notes, lang=self._ui_lang(), meta=meta)
        self.console.print(card)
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

    @renders_block("step")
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
            row = {"content": content, "status": str(item.get("status", "") or "")}
            note = proof_note(item)
            if note:
                row["proof_note"] = note       # what the open item still needs (spec v1 §P)
            rows.append(row)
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

    @renders_block("step")
    def _todos_inline(self, items, total, done) -> None:
        """Inline checklist rendered on the unified borderless ``step`` grid:
        1-col glyphs (✓ done, ▸ active, · pending), dual-contrast semantic
        roles, single UI language, zero 2-col emojis or vertical borders."""
        lang = self._ui_lang()
        try:
            meta = i18n.t("plan_done", lang=lang, done=int(done), total=int(total))
        except (TypeError, ValueError):
            meta = ""
        header = GridHeader(
            block_kind="step",
            title=i18n.t("plan_title", lang=lang),
            glyph_key="collapsed",
            meta=meta,
        )
        ok_s = self._style("success")
        active_s = self._style("info_bold")
        muted_s = self._style("muted")
        text_s = self._style("text")
        done_text_s = f"{muted_s} strike".strip() if muted_s else ""
        active_text_s = f"bold {text_s}".strip() if muted_s else ""
        body = Text()
        first = True
        for item in (items if isinstance(items, (list, tuple)) else ()):
            if not isinstance(item, dict):
                continue                       # malformed entry — skip, never raise
            content = _clean(item.get("content", "")).strip()
            if not content:
                continue
            status = str(item.get("status", "") or "")
            if status == "completed":
                glyph, g_style, t_style = GLYPHS["ok"], ok_s, done_text_s
            elif status == "in_progress":
                glyph, g_style, t_style = GLYPHS["collapsed"], active_s, active_text_s
            else:                              # pending / unknown -> not started yet
                glyph, g_style, t_style = "·", muted_s, muted_s
            if not first:
                body.append("\n")
            first = False
            body.append(f"{glyph} ", style=g_style)
            body.append(content, style=t_style)
            note = proof_note(item)
            if note:
                body.append(f" · {_clean(note)}", style=muted_s)
        parts = [header]
        if body.plain:
            parts.append(Padding(body, (0, 0, 0, BODY_INDENT)))
        self.console.print(Group(*parts))
        self._nudge()

    @renders_block("speech")
    def user_echo(self, text: str, mode: str = "") -> None:
        """Commit the just-sent user message as a clean unboxed speech line
        using terminal-default text color (readable on dark and light themes)
        and coloring the leading ``❯`` arrow by the active execution mode."""
        t_now = self._wall_hms()
        arrow_style = self._style(mode_role(self._resolve_active_mode(mode)))
        line = Text()
        line.append(f"{GLYPHS['user']} ", style=arrow_style)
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

    @renders_block("external", "job")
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
        lang = self._ui_lang()
        raw = str(whole or "") if whole else str(text or "")
        if blocks.is_job_payload(raw, who=who):
            card = blocks.job_card_from_text(raw, lang=lang)
        else:
            card = blocks.agent_card(
                str(text or ""),
                whole=str(whole or ""),
                who=str(who or ""),
                session=str(session or ""),
                when=str(when or ""),
                lang=lang,
            )
        self.console.print(card)
        self._nudge()

    @renders_block("external")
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
            lang=self._ui_lang(),
        )
        self.console.print(card)
        self._nudge()

    @renders_block("job")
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
        lang = self._ui_lang()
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
                lang=lang,
            )
        else:
            card = blocks.job_card_from_text(str(raw_text or ""), fold_after=fold_after, lang=lang)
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

    @renders_block("step")
    def queued_run(self, remaining: int) -> None:
        """Lifecycle marker printed right before a drained queued line starts."""
        tail = f" · {remaining} still queued" if remaining else ""
        self.console.print(_pad(Text.assemble(
            (f"{GLYPHS['collapsed']} ", self._style("brand")),
            (f"running queued message{tail}", self._style("muted")))))
        self._nudge()

    @renders_block("speech", "external")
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

    @renders_block("question")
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

    def _promote_live_guide(self) -> None:
        """Promote any buffered Guide lead-in (from ``answer_delta`` on k82–k86) into
        an inline Guide remark in the transcript before the first step or thought."""
        lead = (getattr(self, "_live_answer", "") or "").strip()
        if not lead:
            return
        self.clear_answer_delta()
        self.guide_say(lead, phase="opening")

    @renders_block("speech")
    def guide_say(self, text: str, *, phase: str = "opening") -> None:
        """Render a live inline Guide remark directly inside the turn stream
        (``opening`` / ``beat`` / ``ack_steer``) using Webbee's signature gold
        accent and zero vertical borders, keeping the bottom tray uncluttered."""
        clean = _clean(text).strip()
        if not clean:
            return
        if getattr(self, "_first_words_at", None) is None and getattr(self, "_started", None) is not None:
            self._first_words_at = self._clock()
        seen = getattr(self, "_guide_lines_seen", None)
        if not isinstance(seen, list):
            seen = []
            self._guide_lines_seen = seen
        if clean in seen:
            return                       # the same remark once per turn (live 2026-12-05: a beat repeated every step)
        if (getattr(self, "_live_answer", "") or "").strip() == clean:
            self.clear_answer_delta()
        seen.append(clean)

        lang = self._ui_lang()
        t_now = self._wall_hms()
        brand_s = self._style("brand")
        muted_s = self._style("muted")
        text_s = self._style("text")

        if getattr(self, "_step_gap", False):
            self.console.print()
        head = Text()
        if phase == "beat":
            # a beat is the Guide's course remark, not Webbee's own words (owner 2026-12-05: "✦ Webbee: Снова
            # отвлеклась…" read as her voice): under the Guide's own name, star and colour, its words plain text --
            # never a log's gray (owner 2026-12-05, later: "рендерится серым ... путаешь с логом")
            guide_s = self._style("guide")
            head.append(f"{GLYPHS['guide']} ", style=guide_s)
            head.append(i18n.t("speaker_guide", lang=lang), style=guide_s)
        else:
            head.append(f"{GLYPHS['brand']} ", style=brand_s)
            head.append(i18n.t("speaker_webbee", lang=lang), style=brand_s)
        if phase == "ack_steer":
            head.append(f" · {i18n.t('guide_ack_steer', lang=lang)}", style=muted_s)
        head.append(f" · {t_now}", style=muted_s)
        self.console.print(_pad(head))
        self.console.print(Padding(Text(clean, style=text_s), (0, 0, 0, BODY_INDENT)))
        self._step_gap = True
        self._nudge()

    # ---- TurnSink -------------------------------------------------------
    @renders_block("step")
    def tool_start(self, tool: str, args: dict) -> None:
        self._flush_kernel_checked()
        self._promote_live_guide()
        self._tools += 1
        arg = call_subject(tool, args)
        self._pending = (tool, str(arg))
        self._pending_start = self._clock()
        w = self.console.width
        self._current = f"{tool} {str(arg)[:trunc(w, 0.3, 40)]}".strip()
        self._nudge()  # the completed line is printed in tool_result

    @renders_block("step")
    def thinking_live(self, say: str) -> None:
        """The words she is writing now, before the thought is finished: the newest of them on the live line. The
        finished thought is printed by ``thinking``; nothing is printed here."""
        now = self._clock()
        if now - getattr(self, "_live_at", 0.0) < 0.1:
            return
        self._live_at = now
        text = " ".join(_clean(say).split())
        room = trunc(self.console.width, 0.7, 70)
        self._current = f"{GLYPHS['thought']} " + (text if len(text) <= room else "…" + text[-(room - 1):])
        self._nudge()

    @renders_block("speech")
    def answer_delta(self, text: str) -> None:
        """Incremental live answer text (Guide lead-in / streaming answer):
        appended to OutputPane's transient live tail and replaced by the
        complete Markdown answer at end_turn without duplication."""
        clean = _clean(text)
        if not clean:
            return
        if clean.strip() and getattr(self, "_first_words_at", None) is None and getattr(self, "_started", None) is not None:
            self._first_words_at = self._clock()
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

    @renders_block("step")
    def tool_result(self, tool: str, ok: bool, summary: str, detail=None) -> None:
        # detail: {"args", "result"} of an action the client ran itself -- a click on the line opens it whole
        lang = self._ui_lang()
        _tool, arg = self._pending if self._pending[0] else (tool, "")
        category = _tool_category(_tool, detail.get("args") if isinstance(detail, dict) else None, lang=lang)
        duration_ms = 0
        if getattr(self, "_pending_start", 0.0) > 0:
            duration_ms = max(0, int(round((self._clock() - self._pending_start) * 1000)))
        self._pending = ("", "")
        self._pending_start = 0.0
        cost_cr = estimate_action_cost(_tool, arg)
        self._step_index += 1
        idx = self._step_index
        arg_clean = _clean(arg).strip()
        clean_summary = _clean(summary).strip()
        is_expandable = isinstance(detail, dict)
        shown = _StepLine(
            idx=idx,
            ok=ok,
            category=category,
            tool=_clean(_tool),
            arg=arg_clean,
            summary=clean_summary,
            expandable=is_expandable,
            lang=lang,
            tier=str(getattr(self, "_active_tier", "") or "").strip().lower(),
            duration_ms=duration_ms,
        )
        if is_expandable:
            from webbee.expand import Expandable, step_body
            _args, _res = detail.get("args"), detail.get("result")
            if callable(detail.get("remote")):      # the server ran it: its record is asked for at the first open
                from webbee.expand import RemoteStep
                _remote = RemoteStep(
                    _tool, _args, detail["remote"], _clean,
                    duration_ms=duration_ms, cost_cr=cost_cr, lang=lang,
                )
                _line = Expandable(shown, lambda: _remote.body(), _remote.text)
                _line.remote = _remote
                self.console.print(_line)
            else:
                from webbee.expand import step_text
                self.console.print(Expandable(
                    shown,
                    lambda: step_body(
                        _tool, _args, _res, _clean,
                        duration_ms=duration_ms, cost_cr=cost_cr, lang=lang,
                    ),
                    lambda: step_text(_args, _res, _clean),
                ))
        else:
            self.console.print(shown)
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

    @renders_block("question")
    async def ask_consent(self, app_id: str, tool: str, args: dict) -> str:
        """Ask for consent and return the user's RAW reply (trimmed only) —
        NEVER interpret (the kernel decides, ICNLI). When the dock is running
        the reply comes through the pinned box via an asyncio.Future (no
        blocking input on the event loop); otherwise fall back to the injected
        sync reader (tests / non-tty).

        Rendered on the unified borderless ``question`` block (warning role,
        ``!`` 1-cell glyph, zero vertical ``│``) so the request stands out on
        both dark and light terminals and copies cleanly."""
        lang = self._ui_lang()
        label = _clean(f"{app_id}·{tool}" if app_id else tool)
        sal = _clean(_salient_arg(args))[:500]
        s_info = style_for("info_bold", console=self.console)
        s_text = style_for("text", console=self.console)
        s_ok = style_for("success", console=self.console)
        s_fail = style_for("danger", console=self.console)
        s_muted = style_for("muted", console=self.console)

        body = Text()
        body.append(label, style=s_info)
        if sal:
            body.append("\n" + sal, style=s_text)
        body.append("\n\n")
        body.append(i18n.t("consent_yes_keys", lang=lang), style=s_ok)
        body.append(f"  ->  {i18n.t('consent_do_it', lang=lang)}     ", style=s_muted)
        body.append(i18n.t("consent_no_keys", lang=lang), style=s_fail)
        body.append(f"  ->  {i18n.t('consent_skip_it', lang=lang)}\n", style=s_muted)
        body.append(i18n.t("consent_freeform", lang=lang), style=s_muted)

        self.console.print(
            GridBlock(
                block_kind="question",
                title=i18n.t("consent_title", lang=lang),
                glyph_key="confirm",
                meta=self._wall_hms(),
                body=body,
                footer=i18n.t("consent_hint", lang=lang),
            )
        )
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
        echo = _clean(raw) if raw else i18n.t("consent_no_reply", lang=lang)
        self.console.print(Text(f"  {GLYPHS['thought']} {echo}", style=s_muted))
        self._nudge()
        return raw

    @renders_block("question")
    async def ask_yes_no(self, question: str, timeout: float = 60.0) -> bool:
        """Terminal-LOCAL one-tap confirm for a remotely-requested privilege
        upgrade (the autopilot safe-asymmetry): print the question and arm
        the SAME pinned-input future the consent prompt uses (the dock's
        Enter handler routes the raw reply here; the toolbar flips to the
        reply state). STRICT gate — True only on an explicit local yes
        (y/yes); n, an empty reply, no dock, a prompt error or the timeout
        all return False, so the caller keeps the current mode."""
        lang = self._ui_lang()
        s_warn = style_for("warning", console=self.console)
        s_ok = style_for("success", console=self.console)
        s_fail = style_for("danger", console=self.console)
        s_muted = style_for("muted", console=self.console)

        body = Text()
        body.append(_clean(question), style=s_warn)
        body.append("\n\n")
        body.append(i18n.t("consent_yes_keys", lang=lang), style=s_ok)
        body.append(f"  ->  {i18n.t('yes_no_allow', lang=lang)}     ", style=s_muted)
        body.append(i18n.t("consent_no_keys", lang=lang), style=s_fail)
        body.append(f"  ->  {i18n.t('yes_no_stay', lang=lang)}", style=s_muted)

        self.console.print(
            GridBlock(
                block_kind="question",
                title=i18n.t("yes_no_title", lang=lang),
                glyph_key="question",
                meta=self._wall_hms(),
                body=body,
                footer=i18n.t("yes_no_hint", lang=lang),
            )
        )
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
        echo = _clean(raw) if raw else i18n.t("consent_no_reply", lang=lang)
        self.console.print(Text(f"  {GLYPHS['thought']} {echo}", style=s_muted))
        self._nudge()
        return raw in ("y", "yes")

    @renders_block("question")
    def panel_release(self, panel_url: str, summary: str) -> None:
        from webbee.expand import HeaderCopyable

        lang = self._ui_lang()
        clean_summary = _clean(summary).strip()
        clean_url = _clean(panel_url).strip()
        s_text = style_for("text", console=self.console)
        s_info = style_for("info_bold", console=self.console)
        s_muted = style_for("muted", console=self.console)

        body = Text()
        if clean_summary:
            body.append(clean_summary + "\n\n", style=s_text)
        body.append(i18n.t("payment_open_browser", lang=lang) + "\n", style=s_text)
        body.append(f"  {clean_url}\n", style=s_info)
        body.append(i18n.t("payment_not_charged", lang=lang), style=s_muted)

        blk = GridBlock(
            block_kind="question",
            title=i18n.t("payment_title", lang=lang),
            glyph_key="billing",
            meta=self._wall_hms(),
            action=f"{GLYPHS['copy']} {i18n.t('copy', lang=lang)}",
            action_narrow=GLYPHS["copy"],
            body=body,
            footer=i18n.t("payment_hint", lang=lang),
        )
        self.console.print(HeaderCopyable(blk, clean_url or clean_summary))
        self._nudge()

    @renders_block("question")
    def login_prompt(self, user_code: str, url: str) -> None:
        """Device-code sign-in: show the URL to open + the code to enter, as a
        borderless question block. The terminal then polls silently until you
        authorize in the browser."""
        from webbee.expand import HeaderCopyable

        lang = self._ui_lang()
        clean_url = _clean(url).strip()
        clean_code = _clean(user_code).strip()
        s_text = style_for("text", console=self.console)
        s_info = style_for("info_bold", console=self.console)
        s_warn = style_for("warning", console=self.console)

        body = Text()
        body.append(i18n.t("login_open_browser", lang=lang) + "\n", style=s_text)
        body.append(f"  {clean_url}\n\n", style=s_info)
        body.append(i18n.t("login_enter_code", lang=lang) + "\n", style=s_text)
        body.append(f"  {clean_code}", style=s_warn)

        blk = GridBlock(
            block_kind="question",
            title=i18n.t("login_title", lang=lang),
            glyph_key="question",
            meta=self._wall_hms(),
            action=f"{GLYPHS['copy']} {i18n.t('copy', lang=lang)}",
            action_narrow=GLYPHS["copy"],
            body=body,
            footer_trailing=i18n.t("login_waiting", lang=lang),
        )
        copy_payload = f"{clean_url}\n{clean_code}".strip()
        self.console.print(HeaderCopyable(blk, copy_payload))
        self._nudge()

    @renders_block("kernel")
    def sessions_table(self, sessions) -> None:
        """Active sessions as a compact table: #, session, IP, last-seen,
        and a brand-accented 'this device' marker for the current one."""
        from rich.table import Table
        brand_s = self._style("brand")
        muted_s = self._style("muted")
        self.console.print(Text("  Active sessions", style=brand_s))
        if not sessions:
            self.console.print(Text("  (none)", style=muted_s))
            self._nudge()
            return
        t = Table(show_header=True, header_style=muted_s, box=None, padding=(0, 3, 0, 0))
        t.add_column("#", style=muted_s, justify="right")
        t.add_column("session")
        t.add_column("ip", style=muted_s)
        t.add_column("last seen", style=muted_s)
        t.add_column("age", style=muted_s)
        t.add_column("")
        for i, s in enumerate(sessions, 1):
            label = str(s.get("label") or s.get("surface") or "?")
            ip = str(s.get("ip_address") or "-")
            seen = str(s.get("last_seen_at") or "")[:16].replace("T", " ")
            # home-tab-durations-v1: how long this session has existed,
            # from the server's own created_at -- "" (blank cell) on an
            # older gateway that doesn't send it yet, never a fake age.
            age = _age_from_iso(str(s.get("created_at") or ""))
            here = Text("this device", style=brand_s) if s.get("current") else Text("")
            t.add_row(str(i), label, ip, seen, age, here)
        self.console.print(_pad(t))
        self.console.print(Text("  /sessions revoke <#>  ·  /logout-others", style=muted_s))
        self._nudge()

    @renders_block("step")
    def tool_diff(self, tool: str, diff: str) -> None:
        """Borderless unified diff on the ``step`` grid (zero vertical ``│``
        bars for clean drag-copy, dual-contrast diff colors, click-to-expand
        when > 60 lines)."""
        if not diff:
            return
        lang = self._ui_lang()
        lines = diff.splitlines()
        cap = 40 if len(lines) > 60 else 200
        shown_lines = lines[:cap]
        hidden = max(0, len(lines) - cap)
        clean_tool = _clean(tool).strip()
        title = (
            i18n.t("diff_title", lang=lang, tool=clean_tool)
            if clean_tool
            else ("изменения" if lang == "ru" else "diff")
        )
        header = GridHeader(
            block_kind="step",
            title=title,
            glyph_key="collapsed",
            action=f"{GLYPHS['copy']} {i18n.t('copy', lang=lang)}",
            action_narrow=GLYPHS["copy"],
        )
        body = _DiffBody(shown_lines, hidden_count=hidden, lang=lang)
        block = Group(header, body)
        _all = "\n".join(_clean(ln) for ln in lines)
        if hidden > 0:
            from webbee.expand import Expandable, diff_rest
            _rest = lines[cap:]
            self.console.print(Expandable(block, lambda: diff_rest(_rest, _clean, lang=lang), lambda: _all))
        else:
            from webbee.expand import HeaderCopyable
            self.console.print(HeaderCopyable(block, _all))
        self._nudge()

    @renders_block("step")
    def step_detail(self, detail: dict) -> None:
        """P1b drill-down on the borderless ``step`` grid (zero vertical ``│``)."""
        lang = self._ui_lang()

        def _prev(p):
            p = p or {}
            note = (
                f"  ({i18n.t('step_truncated_bytes', lang=lang, total=p.get('total_bytes', 0))})"
                if p.get("truncated")
                else ""
            )
            return (_clean(p.get("preview", ""))[:2000]) + note

        mark = GLYPHS["ok"] if detail.get("ok") else GLYPHS["fail"]
        dur_s = i18n.fmt_duration((detail.get("duration_ms", 0) or 0) / 1000.0, lang=lang)
        app_id = _clean(detail.get("app_id", ""))
        tool_name = _clean(detail.get("tool", ""))
        trace_id = _clean(detail.get("trace_id", ""))
        head = f"{mark} {app_id}·{tool_name} · {dur_s} · trace {trace_id}"
        args_text = _prev(detail.get("args"))
        res_text = _prev(detail.get("result"))
        header = GridHeader(
            block_kind="step",
            title=i18n.t("step_detail_title", lang=lang),
            glyph_key="collapsed",
            action=f"{GLYPHS['copy']} {i18n.t('copy', lang=lang)}",
            action_narrow=GLYPHS["copy"],
        )
        body = _StepDetailBody(head=head, args_text=args_text, res_text=res_text, lang=lang)
        from webbee.expand import Copyable
        raw_copy = f"{head}\n\n{args_text}\n\n{res_text}"
        self.console.print(Copyable(Group(header, body), raw_copy))
        self._nudge()

    @renders_block("step")
    def progress(self, text: str) -> None:
        if text:
            self.console.print(Padding(Text(_clean(text), style=self._style("muted")), (0, 0, 0, BODY_INDENT)))
            self._nudge()

    @renders_block("step")
    def thinking(self, text: str, tier: str = "", say: str = "", kind: str = "", lines=None) -> None:
        self._promote_live_guide()
        if self._current.startswith((f"{GLYPHS['thought']} ", "💭 ")):
            self._current = ""            # the thought is finished: its live line gives way to the printed block
        lang = self._ui_lang()
        muted_s = self._style("muted")
        if tier:
            self._active_tier = str(tier).strip().lower()
        if kind:
            if kind == "native":
                return
            proto = " · ".join(f"{_clean(str(k))}: {_clean(str(v))}" for k, v in (lines or {}).items()
                               if str(v or "").strip())
            if not (say or proto):
                return
            tier = self._resolve_active_tier(tier)
            t_now = self._wall_hms()
            if getattr(self, "_step_gap", False):
                self.console.print()
            self._step_gap = True
            if say:
                self.console.print(Padding(Text.assemble(
                    (f"{GLYPHS['thought']} ", muted_s),
                    (_clean(say), _tier_thinking_style(tier, console=self.console)),
                    (f" · {t_now}", muted_s),
                ), (0, 0, 0, BODY_INDENT)))
            if proto:
                from webbee.expand import Expandable, protocol_body
                shown = {_clean(str(k)): _clean(str(v)) for k, v in (lines or {}).items() if str(v or "").strip()}
                prefix = "  " if say else f"{GLYPHS['thought']} {t_now} · "
                small = Text.assemble((prefix, muted_s), (proto, muted_s))
                small.no_wrap, small.overflow = True, "ellipsis"
                self.console.print(Expandable(
                    Padding(small, (0, 0, 0, BODY_INDENT)),
                    lambda: protocol_body(shown, lang=lang),
                    lambda: "\n".join(f"{k}: {v}" for k, v in shown.items()),
                ))
            self._nudge()
            return
        if text:
            tier = self._resolve_active_tier(tier)
            style = _tier_thinking_style(tier, console=self.console)
            t_now = self._wall_hms()
            line = Text.assemble(
                (f"{GLYPHS['thought']} ", muted_s),
                (_clean(text), style),
                (f" · {t_now}", muted_s),
            )
            self.console.print(Padding(line, (0, 0, 0, BODY_INDENT)))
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

    def usage_breakdown(self, b: dict) -> None:
        """Billing spec K.3: the charged turn's split, sent by the kernel with the usage frame (fresh_in,
        cache_read, cache_write, out, service_credits). The footer shows it; older kernels send none."""
        self._breakdown = dict(b or {})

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
