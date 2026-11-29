"""The full-screen dock's scrollable, colored output region. Rich renders the
full transcript into a StringIO as ANSI; the pane VIRTUALIZES — the
FormattedTextControl is fed ONLY the currently-visible slice of lines, so
every frame costs O(viewport), not O(session). Wheel / PageUp move `_offset`;
left-drag copies to the local clipboard (`webbee.clipboard`), OSC 52 fallback."""

_MAX_RECORDS = 4000     # RecordingConsole ring bound (W2 front-2: replay material for reflow)


class OutputPane:
    def __init__(self, width: int = 100) -> None:
        import io
        from collections import deque

        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.layout.containers import Window
        from prompt_toolkit.layout.controls import FormattedTextControl
        from prompt_toolkit.mouse_events import MouseEventType, MouseButton
        from rich.console import Console

        self._io = io.StringIO()
        pane = self
        pane_records: deque = deque(maxlen=_MAX_RECORDS)

        class _RecordingConsole(Console):
            """Captures every printed renderable so a width change can REPLAY
            the transcript (old pane kept only baked ANSI, which can't
            re-wrap). Bounded ring: past 4000 records, only the tail replays."""

            def print(self, *objects, **kw):        # noqa: A003
                if getattr(pane, "_replaying", False):  # replay latch: never re-record
                    return super().print(*objects, **kw)
                evicting = len(pane_records) == pane_records.maxlen
                pane_records.append((objects, kw))
                pane._all_lines()                    # sync the W1 cache to the pre-write pos
                pos = pane._io.tell()
                result = super().print(*objects, **kw)
                pane._io.seek(pos)
                delta = pane._io.read()              # leaves position at EOF again
                if evicting and pane._record_lines:  # stay in lockstep with the deque's own drop
                    evicted_span = pane._record_lines[0]   # capture BEFORE deleting
                    del pane._record_lines[0]
                    pane._ring_base_lines += evicted_span  # the evicted lines don't vanish —
                                                            # they become pre-ring buffer content
                pane._record_lines.append(delta.count("\n"))
                return result

            def clear(self, *a, **kw):
                pane_records.clear()
                pane._live_tail = ""
                pane._live_tail_cache = ("", 0, [], [])
                pane._reset_buffer()                # StringIO + caches reset (Task 3 builds on it)

            def record_count(self) -> int:
                """webbee-code-click-to-expand-v1: how many print records exist so
                far -- RichSink.tool_result reads this RIGHT AFTER printing a step's
                line to tag that exact record as \"step N\", so a later mouse click
                on that line can look the step back up (see render.py's
                `_STEP_RECORDS` / tui.py's click handler)."""
                return len(pane_records)

        self._records = pane_records
        self._record_lines: list = []      # per-record NEW-line count, prefix-summable (reflow.py)
        self._ring_base_lines = 0          # buffer content lines BEFORE ring record 0 (deque
                                            # eviction + trims) — invariant: len(_all_lines()) ==
                                            # 1 + _ring_base_lines + sum(_record_lines)
        self._replaying = False            # True while a width-reflow replay is in flight
        self.console = _RecordingConsole(file=self._io, force_terminal=True,
                                         color_system="truecolor", width=width,
                                         highlight=False)
        self.console._pane = self
        self._live_tail = ""               # transient streaming answer tail (not in _io/_records)
        self._live_tail_cache = ("", 0, [], [])  # (text, width, ansi_lines, plain_lines)
        self._ANSI = ANSI
        self._lines_cache = (0, [""])      # (write-pos, split-lines) — memoize the split
        self._offset = 0                   # index of the top visible line
        self._view_h = 20                  # viewport height (updated from render_info)
        self._follow = True                # stick to the tail unless the user scrolled up
        self._sel = None                   # (abs_start, abs_end) during a drag → live highlight
        self._edge_drag = 0                # +1/-1 while dragging at the bottom/top edge, else 0
        self._resize_pending = 0           # width seen but not yet reflowed (tui._width_watch debounce)
        self._edge_ticks = 0                # consecutive edge_tick()s since the last drag MOUSE_MOVE
        self._plain_cache = (0, [""])      # (write-pos, ANSI-stripped lines) for select/highlight
        self.copy_flash = ""               # transient toolbar note after a copy
        self._flash_until = 0.0
        self._tier_glow_until = 0.0        # webbee-code-tier-shimmer-v1: short
                                            # fast-cadence window right after a
                                            # tier switch (see tier_glow/arm_tier_glow)

        # The mouse-selection control lives in selection.py (file-ceiling
        # headroom) — a factory closed over this pane, not a shared class.
        from webbee.selection import make_select_control
        _SelectControl = make_select_control(pane, FormattedTextControl, MouseEventType, MouseButton)
        self.control = _SelectControl(text=self._formatted, focusable=False, show_cursor=False)
        self.window = Window(content=self.control, wrap_lines=False, always_hide_cursor=True)

    # ---- virtualized render ---------------------------------------------
    def _all_lines(self):
        # Cache keyed on the stream WRITE POSITION (O(1)); a hit returns the
        # list as-is, a miss reads only the DELTA and extends it IN PLACE —
        # never a full getvalue()+re-split (that was O(session) per print).
        pos = self._io.tell()
        cpos, lines = self._lines_cache
        if cpos == pos:
            return lines
        if isinstance(cpos, int) and 0 <= cpos < pos:
            self._io.seek(cpos)
            delta = self._io.read()          # leaves position at EOF (== pos)
            parts = delta.split("\n")
            lines[-1] += parts[0]
            lines.extend(parts[1:])
        else:
            lines = self._io.getvalue().split("\n")
        self._lines_cache = (pos, lines)
        return lines

    def _plain_lines(self):
        import re
        pos = self._io.tell()
        cpos, lines = self._plain_cache
        if cpos == pos:
            return lines
        if isinstance(cpos, int) and 0 <= cpos < pos:
            self._io.seek(cpos)
            delta = re.sub(r"\x1b\[[0-9;]*m", "", self._io.read())
            parts = delta.split("\n")
            lines[-1] += parts[0]
            lines.extend(parts[1:])
        else:
            lines = re.sub(r"\x1b\[[0-9;]*m", "", self._io.getvalue()).split("\n")
        self._plain_cache = (pos, lines)
        return lines

    def _norm_sel(self):
        (a, b) = self._sel
        return (a, b) if a <= b else (b, a)

    # ---- live streaming answer tail -------------------------------------
    @property
    def live_tail(self) -> str:
        """Current transient streaming answer text, or '' when idle."""
        return self._live_tail

    def append_live_tail(self, text: str) -> None:
        """Append one incremental answer_delta chunk to the live tail and follow it."""
        if not text:
            return
        self._live_tail += text
        self.notify()

    def set_live_tail(self, text: str) -> None:
        """Replace the transient live tail text and redraw."""
        text = text or ""
        if text == self._live_tail:
            return
        self._live_tail = text
        self.notify()

    def clear_live_tail(self) -> None:
        """Clear the transient live tail (on end_turn, abort, or interrupted turn)."""
        if not self._live_tail:
            return
        self._live_tail = ""
        self._live_tail_cache = ("", 0, [], [])
        self.notify()

    def _render_live_tail(self) -> tuple[list[str], list[str]]:
        if not self._live_tail:
            return [], []
        from webbee import i18n
        from webbee.ui_tokens import GLYPHS, block_header, resolve_color_mode
        w = self.console.width
        lang = i18n.resolve_lang()
        mode = resolve_color_mode(console=self.console)
        cache_key = (self._live_tail, w, lang, mode)
        if len(self._live_tail_cache) == 4 and self._live_tail_cache[0] == cache_key:
            return self._live_tail_cache[2], self._live_tail_cache[3]
        import io
        import re
        from rich.console import Console
        from rich.padding import Padding
        from rich.text import Text
        buf = io.StringIO()
        tmp = Console(
            file=buf,
            force_terminal=(mode != "none"),
            no_color=(mode == "none"),
            color_system=None if mode == "none" else ("standard" if mode == "ansi16" else "truecolor"),
            width=w,
            highlight=False,
        )
        head = block_header(
            "speech",
            i18n.t("speaker_webbee", lang=lang),
            width=w,
            glyph_key="brand",
            meta=f"{GLYPHS['collapsed']} {i18n.t('streaming_badge', lang=lang)}",
            console=tmp,
            color_mode=mode,
        )
        tmp.print(head)
        tmp.print(Padding(Text(self._live_tail), (0, 0, 0, 4)))
        raw = buf.getvalue()
        if raw.endswith("\n"):
            raw = raw[:-1]
        ansi_lines = raw.split("\n")
        plain_lines = re.sub(r"\x1b\[[0-9;]*m", "", raw).split("\n")
        self._live_tail_cache = (cache_key, w, ansi_lines, plain_lines)
        return ansi_lines, plain_lines

    def _display_lines(self) -> list[str]:
        base = self._all_lines()
        if not self._live_tail:
            return base
        ansi_tail, _ = self._render_live_tail()
        return base + ansi_tail

    def _display_plain_lines(self) -> list[str]:
        base = self._plain_lines()
        if not self._live_tail:
            return base
        _, plain_tail = self._render_live_tail()
        return base + plain_tail

    def _formatted(self):
        ri = self.window.render_info
        if ri is not None and ri.window_height:
            self._view_h = ri.window_height
        lines = self._display_lines()
        h = max(1, self._view_h)
        off = max(0, min(self._offset, max(0, len(lines) - h)))
        self._offset = off
        visible = lines[off:off + h]
        if self._sel is None:
            return self._ANSI("\n".join(visible))
        # A drag is in progress — overlay reverse-video on the selected columns.
        (y1, x1), (y2, x2) = self._norm_sel()
        plain = self._display_plain_lines()
        out = []
        for vi, aln in enumerate(range(off, off + len(visible))):
            if y1 <= aln <= y2 and aln < len(plain):
                ln = plain[aln]
                a = max(0, min(x1 if aln == y1 else 0, len(ln)))
                b = max(-1, min(x2 if aln == y2 else len(ln) - 1, len(ln) - 1))
                out.append(ln[:a] + "\x1b[7m" + ln[a:b + 1] + "\x1b[0m" + ln[b + 1:]
                           if b >= a else ln)
            else:
                out.append(visible[vi])
        return self._ANSI("\n".join(out))

    def scroll(self, delta: int) -> None:
        lines = self._display_lines()
        max_off = max(0, len(lines) - max(1, self._view_h))
        self._offset = max(0, min(self._offset + delta, max_off))
        self._follow = self._offset >= max_off   # re-arm tail-follow once back at bottom
        self._invalidate()

    def edge_tick(self) -> None:
        """Called by tui's `_ticker` every 0.25s: while the pointer sits at a
        viewport edge during a drag, keep scrolling and keep growing the
        selection — no MOUSE_MOVE arrives while the mouse is stationary, so
        without this the drag would freeze at the edge instead of eating
        past the screen. No-op unless a drag is armed AND still active.

        Runaway guard: `_edge_ticks` counts consecutive ticks since the last
        fresh drag MOUSE_MOVE (reset there, in selection.py) — a pointer
        genuinely parked at the edge for ~10s (40 ticks) stops the auto-scroll
        (the selection itself STAYS armed; a MOUSE_DOWN or forward_mouse
        hygiene reset is what actually clears it) rather than eating the
        whole scrollback hands-free forever."""
        if self._edge_drag == 0 or self.control._down_abs is None:
            return
        self._edge_ticks += 1
        if self._edge_ticks > 40:
            self._edge_drag = 0
            return
        self.scroll(3 * self._edge_drag)
        start, end = self._sel
        end_x = end[1]                       # keep the column from the current _sel end
        row = self._offset + self._view_h - 1 if self._edge_drag > 0 else self._offset
        self._sel = (start, (row, end_x))
        self._invalidate()

    def notify(self) -> None:
        """After each sink print: follow the tail unless the user scrolled up."""
        self._trim()
        lines = self._display_lines()
        max_off = max(0, len(lines) - max(1, self._view_h))
        self._offset = max_off if self._follow else min(self._offset, max_off)
        self._invalidate()

    def _record_at_line(self, line: int) -> int:
        """Record owning absolute content line `line` (reflow.py prefix sum
        over the RING's own spans — `line` is offset by `_ring_base_lines`
        first, since the ring's record 0 starts only after the base)."""
        from webbee.reflow import record_at_line
        return record_at_line(self._record_lines, max(0, line - self._ring_base_lines))

    def reflow(self, new_width: int) -> None:
        """Replay the retained ring at a new width (true reflow — old ANSI
        can't re-wrap), anchored by RECORD not line index: a re-wrap changes
        how many lines a record spans, so only the record stays stable.
        Lines BEFORE the ring's first record (`_ring_base_lines` — deque
        eviction + trims) are never in the ring, so they can't be replayed:
        they're carried over VERBATIM at their OLD (already-baked) width —
        the one concession this makes — while the ring itself genuinely
        re-wraps at `new_width`."""
        if new_width == self.console.width or new_width < 10:
            return
        self._replay(new_width)

    def rerender(self, at_line: "int | None" = None) -> None:
        """Draw the retained records again at the same width WITHOUT moving the page: a record changed what it
        shows (it opened, closed, or the detail it asked for arrived). One line is held where it is on the screen
        -- the clicked one (``at_line``), else the top visible one: the same record, the same line inside it, the
        same screen row. Before, the view was put on the START of the top visible record, so a click while a long
        answer stood half scrolled at the top threw the reader to that answer's beginning (live 2026-11-26)."""
        base = self._ring_base_lines
        held = self._offset if at_line is None else at_line
        held = max(base, min(held, max(base, len(self._all_lines()) - 1)))
        screen_row = held - self._offset                    # where that line stands on the screen now
        rec = self._record_at_line(held)
        inside = (held - base) - sum(self._record_lines[:rec])
        follow, self._follow = self._follow, False
        self._replay(self.console.width)
        spans = self._record_lines
        if 0 <= rec < len(spans):
            inside = max(0, min(inside, spans[rec] - 1))    # the record may have grown or shrunk around the line
            max_off = max(0, len(self._display_lines()) - max(1, self._view_h))
            self._offset = max(0, min(base + sum(spans[:rec]) + inside - screen_row, max_off))
        at_tail = self._offset >= max(0, len(self._display_lines()) - max(1, self._view_h))
        self._follow = follow and at_tail
        self._invalidate()

    def toggle_at(self, line: int):
        """A click on absolute content line `line`: the record under it opens or closes in place when it is one
        that can (webbee.expand.Expandable -- an action's line, a long diff) and is returned. False: nothing there opens. The
        view stays on the clicked record: the ring is replayed at the same width, anchored by record as a reflow
        is; lines before the ring are no records any more and open nothing."""
        if line < self._ring_base_lines or line >= len(self._all_lines()) or not self._records:
            return False
        idx = self._record_at_line(line)
        if not 0 <= idx < len(self._records):
            return False
        row = max(0, line - self._ring_base_lines) - sum(self._record_lines[:idx])     # the line inside the record
        for obj in self._records[idx][0]:
            whole = getattr(obj, "copy_text", None)
            if callable(whole):
                whole = whole(row)                          # an opened block: only its head line copies it all
            if isinstance(whole, str) and whole:            # an answer's head, a block's head: the text itself
                import time as _t
                from webbee.clipboard import copy_to_clipboard
                self.copy_flash = copy_to_clipboard(whole)
                self._flash_until = _t.monotonic() + 1.8
                self.notify()
                return obj
            toggle = getattr(obj, "toggle", None)
            if callable(toggle):
                toggle()
                self.rerender(line)
                return obj
        return False

    def _replay(self, new_width: int) -> None:
        from rich.console import Console
        from webbee.reflow import anchor_offset
        follow = self._follow
        base = self._ring_base_lines
        old_offset = self._offset
        pre_ring = (not follow) and old_offset < base   # top-visible line was pre-ring content
        top_record = 0 if follow else self._record_at_line(old_offset)
        pre = self._all_lines()[:base] if base else []  # baked ANSI at the OLD width
        self._sel = None                     # a mid-drag resize aborts the drag honestly
        self._edge_drag = 0
        self.control._down = None
        self.control._down_abs = None
        self.console.width = new_width
        self._reset_buffer()
        if pre:
            self._io.write("\n".join(pre) + "\n")   # pre-ring scrollback survives, unwrapped
        self._ring_base_lines = base             # the COUNT never changes, only the ring re-wraps
        spans: list = []
        self._replaying = True
        try:
            for objects, kw in list(self._records):
                before = len(self._all_lines())
                Console.print(self.console, *objects, **kw)   # bypass the recording override
                spans.append(len(self._all_lines()) - before)
        finally:
            self._replaying = False
        self._record_lines = spans
        max_off = max(0, len(self._display_lines()) - max(1, self._view_h))
        if pre_ring:
            self._offset = min(old_offset, max_off)   # pre-ring lines don't re-wrap — no anchor math
        else:
            self._offset = anchor_offset(spans, top_record, max_off, follow, base)
        self._follow = follow and self._offset >= max_off
        self._invalidate()

    def _invalidate(self) -> None:
        try:
            from prompt_toolkit.application import get_app_or_none
            app = get_app_or_none()
            if app is not None:
                app.invalidate()
        except Exception:
            pass

    def _trim(self, max_lines: int = 20000, keep: int = 15000) -> None:
        # Hysteresis: only trim past max_lines, cut down to ~`keep`
        # (amortized) — but NEVER split a ring record. The cut consumes the
        # BASE (pre-ring content — already unreplayable, safe to drop
        # outright) first, then only WHOLE leading ring records; the actual
        # cut moves UP to the nearest record boundary, so a post-trim reflow
        # can never resurrect a partially-trimmed record from the ring.
        import io
        lines = self._all_lines()
        if len(lines) <= max_lines:
            return
        dropped = len(lines) - keep
        base = self._ring_base_lines
        take = min(base, dropped)                         # consume the base first
        from webbee.reflow import records_to_drop
        n_drop, lines_covered = records_to_drop(self._record_lines, dropped - take)
        actual_dropped = take + lines_covered              # the REAL cut — may be < dropped
        s = "\n".join(lines[actual_dropped:])
        self._io = io.StringIO()
        self._io.write(s)
        self.console.file = self._io
        self._lines_cache = (0, [""])
        self._plain_cache = (0, [""])
        self._ring_base_lines = base - take
        self._offset = max(0, self._offset - actual_dropped)   # viewport anchored to the same content
        if self.control._down_abs is not None:              # an armed drag stays on the same CONTENT
            y, x = self.control._down_abs
            self.control._down_abs = (max(0, y - actual_dropped), x)
        if self._sel is not None:
            (y1, x1), (y2, x2) = self._sel
            self._sel = ((max(0, y1 - actual_dropped), x1), (max(0, y2 - actual_dropped), x2))
        for _ in range(n_drop):
            self._records.popleft()
        del self._record_lines[:n_drop]

    def _reset_buffer(self) -> None:
        """`/clear` and `reflow()` both wipe the transcript to empty — the
        pane owns the alt screen, so an emptied buffer IS the cleared state.
        `reflow()` rebuilds `_record_lines` (and restores `_ring_base_lines`
        — the COUNT survives a reflow, only `/clear` truly zeroes it) right
        after calling this."""
        import io
        self._io = io.StringIO()
        self.console.file = self._io
        self._lines_cache = (0, [""])
        self._plain_cache = (0, [""])
        self._record_lines = []
        self._ring_base_lines = 0
        self._offset = 0

    def dump(self) -> str:
        """Full session transcript (ANSI), printed to real stdout on exit."""
        return self._io.getvalue()

    # ---- copy-on-select --------------------------------------------------
    def _selected_text(self, start, end) -> str:
        """Plain text (ANSI stripped) covered by a drag. start/end are
        ABSOLUTE (line, col) pairs already resolved by the caller — no offset conversion happens here."""
        lines = self._display_plain_lines()
        n = len(lines)
        if n == 0:
            return ""
        p1, p2 = (start, end) if start <= end else (end, start)
        (y1, x1), (y2, x2) = p1, p2
        # Clamp line bounds cleanly so dragging past top (y1 < 0) or bottom (y2 >= n)
        # seamlessly includes all lines up to the edge instead of returning empty.
        y1 = max(0, min(y1, n - 1))
        y2 = max(0, min(y2, n - 1))
        if y1 > y2:
            return ""
        if y1 == y2:
            return lines[y1][max(0, x1):min(len(lines[y1]), x2 + 1)]
        out = [lines[y1][max(0, x1):]]
        out.extend(lines[y1 + 1:y2])
        out.append(lines[y2][:min(len(lines[y2]), x2 + 1)])
        return "\n".join(out)

    @staticmethod
    def _tidy(text: str, first_col: int = 0) -> str:
        """What is copied is the text, not the transcript's layout: the padding drawn to the right of every line,
        the indent ALL the lines share (the gutter, an opened block's grid), and empty lines at either end are
        dropped -- an answer or an action's output pastes at column 0 with no trailing spaces. The indent that
        belongs to the text stays: ``first_col`` is the column the drag began at, so the first line is measured
        from the same edge as the others (code keeps its shape wherever in the line the drag started)."""
        rows = [ln.rstrip() for ln in text.split("\n")]
        if len(rows) == 1:
            return rows[0].strip()
        first_col = max(0, first_col)
        # each line's distance from the transcript's left edge; the first line began `first_col` columns in
        edges = [first_col + len(rows[0]) - len(rows[0].lstrip())] if rows[0].strip() else []
        edges += [len(r) - len(r.lstrip()) for r in rows[1:] if r.strip()]
        shared = min(edges) if edges else 0
        out = [rows[0][max(0, shared - first_col):]] + [r[shared:] for r in rows[1:]]
        return "\n".join(out).strip("\n")

    def _copy_selection(self, start_abs, end_abs) -> None:
        # start_abs/end_abs: ABSOLUTE (line, col) pairs — see _selected_text.
        import time as _t
        from webbee.clipboard import copy_to_clipboard
        text = self._selected_text(start_abs, end_abs)
        if not text.strip():
            return
        text = self._tidy(text, min(start_abs, end_abs)[1])
        self.copy_flash = copy_to_clipboard(text)  # local clipboard first, OSC 52 fallback
        self._flash_until = _t.monotonic() + 1.8
        self.notify()

    def flash(self) -> str:
        """The transient 'copied' note, while still fresh (else empty)."""
        import time as _t
        return self.copy_flash if _t.monotonic() < self._flash_until else ""

    def flash_note(self, msg: str, secs: float = 4.0) -> None:
        """Show a transient toolbar note (paste progress, hints) — same channel
        as the copy toast, reused so there's one flash mechanism."""
        import time as _t
        self.copy_flash = msg
        self._flash_until = _t.monotonic() + secs

    def arm_tier_glow(self, secs: float = 6.0) -> None:
        """webbee-code-tier-shimmer-v1 (Valentin, live 2026-07-31: "при смене
        модели в тулбаре... хочу чтобы... переливались или слегка светились"):
        called once, right when the model tier actually changes (Ctrl+B /
        `/model`) -- opens a short window where the ticker's FAST (0.25s)
        cadence runs so the tier segment's colour sweep (build_toolbar's
        `_tier_shimmer_fragments`) visibly animates smoothly. Deliberately
        TIME-BOUNDED (~6s, several full sweep periods) rather than
        permanent: an idle session tab must keep costing ~0 CPU
        (test_healthy_idle_ticker_does_not_repaint) -- the tier word still
        SHOWS its calm colour at idle cadence, it just stops being buttery-
        smooth once nobody is watching it change."""
        import time as _t
        self._tier_glow_until = _t.monotonic() + secs

    def tier_glow(self) -> bool:
        """Whether the tier-switch glow window (armed by arm_tier_glow) is
        still live -- the ticker's cue to keep the fast cadence running."""
        import time as _t
        return _t.monotonic() < self._tier_glow_until

    # ---- W2 Task 8: selection capture past the pane's own Window --------
    def forward_mouse(self, ev, clamp: str = "bottom") -> bool:
        """Public seam neighbor windows call FIRST (via `tui._forwarding` /
        the queue+todo panels' `forward=` param) so a drag armed inside this
        pane can still be extended/completed once the pointer — and thus
        prompt_toolkit's per-position mouse routing — has moved onto them.
        `clamp` (FIX6) picks WHICH edge of the pane the forwarded event is
        treated as: "bottom" (default — the queue/todo panels and toolbar,
        all BELOW the pane) or "top" (the tab bar, ABOVE the pane — a drag
        that scrolls up past the transcript into the tab row). True =
        consumed (a drag was armed); False = untouched, caller falls through
        to its own handling. Full behavior in selection.forward_mouse."""
        from webbee.selection import forward_mouse as _forward_mouse
        return _forward_mouse(self, ev, clamp=clamp)
