import asyncio
import contextlib
import glob as _glob
import mimetypes
import os
import sys
import time

from webbee import __version__, boot, home
from webbee.account import login_device_flow
from webbee.commands import CommandContext, dispatch
from webbee.session import AgentSession
from webbee.slots import (SessionSlot, SlotManager, WorkspaceResources,
                         auto_label, close_active, close_at, sanitize_label)
from webbee.tui import _MODES, _TIER_DISPLAY, next_mode, next_tier, previous_mode, previous_tier


async def run_marathon(cfg, mode: str, goal: str, *, sink=None, auth=None,
                       agent_factory=None) -> str:
    """ONE autonomous marathon toward `goal`, streamed to stdout (run_headless with marathon=True)."""
    return await run_headless(cfg, mode, goal, marathon=True, sink=sink, auth=auth, agent_factory=agent_factory)


async def run_headless(cfg, mode: str, goal: str, *, marathon: bool, sink=None, auth=None,
                       agent_factory=None) -> str:
    """ONE run toward `goal` without the dock -- a marathon, or one bounded coding turn (``webbee --once "task"``,
    owner 2026-11-15: the field gate drives Webbee end to end through the kernel this way) -- streamed to stdout.

    A marathon reuses the whole coding path — same AgentSession, same reconnecting
    stream reader — it just flags the request `marathon=True` (routing it to the
    kernel MarathonWorkflow) and lets AgentSession attach the CLIENT-detected
    verify_cmd. Non-dock (streams to a plain sink) so a headless / CI launch works;
    the coding REPL (run_repl) is untouched."""
    from webbee import loop_errors
    loop_errors.install()           # a server-reset socket is no error on screen (Windows Proactor, 2026-11-14)
    if auth is None:
        from imperal_mcp import auth as _auth
        auth = _auth
    if sink is None:
        from webbee.render import RichSink
        sink = RichSink()

    workspace = os.getcwd()

    from webbee.tokens import make_token_provider
    token_provider = make_token_provider(cfg, auth)

    headless_lock = None
    headless_slot_id = ""
    if agent_factory is None:
        try:
            from uuid import uuid4
            from webbee import instance_lock as _instance_lock
            from webbee.repo import compute_repo_key, find_repo_root
            repo_key = await asyncio.to_thread(lambda: compute_repo_key(find_repo_root(workspace)))
            headless_lock = _instance_lock.acquire(repo_key)
            if headless_lock.held:
                headless_slot_id = uuid4().hex[:6]
        except Exception:
            headless_lock = None
        agent_factory = lambda c, tp, ws, m: AgentSession(c, tp, ws, m, slot_id=headless_slot_id)  # noqa: E731
    agent = agent_factory(cfg, token_provider, workspace, mode)

    sink._active_mode = mode
    if getattr(agent, "model_tier", ""):
        sink._active_tier = str(agent.model_tier)
    sink.note(f"🏁 Marathon launched: {goal}" if marathon else f"▶ {goal}")
    sink.begin_turn()
    try:
        text = await (agent.run(goal, sink, marathon=True, goal=goal) if marathon else agent.run(goal, sink))
    except (KeyboardInterrupt, asyncio.CancelledError):
        await agent.stop()
        _emit_error_or_note(sink, "Interrupted.", severity="warning", glyph_key="pause")
        sink.end_turn("")   # clear busy (poller starvation guard)
        return ""
    except Exception as e:  # network/auth/etc — never crash
        if type(e).__name__ in ("StreamAuthError", "NotLoggedInError"):
            _emit_error_or_note(sink, "Session expired or access revoked — run /login to sign in again.",
                                severity="error", source="auth")
        else:
            _emit_error_or_note(sink, f"{type(e).__name__}: {e}",
                                severity="error", fallback=f"Error: {type(e).__name__}: {e}")
        sink.end_turn("")   # clear busy: a stuck 'working' also starves the idle-steer poller
        return ""
    finally:
        _rel = getattr(agent, "release_session_lock", None)
        if callable(_rel):
            try:
                _rel()
            except Exception:
                pass
        if headless_lock is not None:
            headless_lock.close()
    sink.end_turn(text)
    # one plain last line for whoever drives a headless run (the field gate reads only this and the files): how the
    # turn ended as the kernel said it -- nothing when the kernel did not say
    kind = str(getattr(agent, "last_end", "") or "")
    if kind:
        print(f"end: {kind}", flush=True)
    from webbee import proofs as _proofs
    proof_line = _proofs.headless_line(getattr(agent, "last_proof", None))
    if proof_line:
        print(proof_line, flush=True)          # K2: the proof the answer was checked under, after "end:"
    return text


def _emit_error_or_note(
    sink,
    message: str,
    *,
    severity: str = "error",
    source: str = "",
    title: str | None = None,
    glyph_key: str | None = None,
    fallback: str | None = None,
) -> None:
    """Route explicit runtime errors/warnings to ``RichSink.error_block`` while
    keeping minimal/test sinks (which only implement ``note(msg)``) unchanged."""
    err_fn = getattr(sink, "error_block", None)
    if err_fn is not None:
        err_fn(message, severity=severity, source=source, title=title, glyph_key=glyph_key)
    else:
        sink.note(fallback if fallback is not None else message)


async def _inject_via_gateway(cfg, token_provider, agent, sink,
                              text: str, steer_iid: str, client=None) -> bool:
    """The gateway leg of the dock's Enter-while-busy fly-in (mid-turn inject,
    0.3.15): POST the line straight into the agent's LIVE running session so
    the marathon absorbs it at the next brain step (seconds), instead of
    holding it client-side until the turn ends. On ok the line is kernel-owned
    — the ❯ echo records it as sent and the kernel's task_queued[terminal]
    echo drives the panel row. False on ANY failure (no live session yet,
    network, auth, gateway refusal) — the dock then falls back to today's
    local type-ahead queue (tui._inject_or_queue), carrying the same iid so
    the kernel ring dedups a twin. Module-level so tests drive it directly.
    `client=` (Task 12) reuses the repl's shared keep-alive AsyncClient; None
    keeps the per-call client (existing direct tests of this function)."""
    sid = getattr(agent, "session_id", "")
    if not sid:
        return False
    try:
        from webbee.thread import inject_to_session
        # Old-style test doubles for inject_to_session don't accept a client
        # kwarg -- only pass it when the repl actually gave us one.
        inject_kw = {"client": client} if client is not None else {}
        ok = await inject_to_session(cfg, token_provider, sid, text, steer_iid, **inject_kw)
    except Exception:
        return False
    if ok:
        if getattr(agent, "mode", ""):
            sink._active_mode = str(agent.mode)
        sink.user_echo(text)   # the transcript records the message as sent
    return ok


async def _inject_into_slot(cfg, token_provider, slot: SessionSlot, text: str,
                            steer_iid: str, client=None) -> bool:
    """FIX7a (W4a final review) — the dock's inject leg, slot-explicit: tui's
    `_launch_inject` captures `slot` SYNCHRONOUSLY at Enter keypress time and
    hands it straight through, so the gateway POST targets THAT slot's own
    agent/sink regardless of whatever tab becomes active before this
    coroutine's body actually runs (was: `slots.active()` resolved here, at
    call time — the same cross-tab hazard FIX1 closes for on_line). A Home
    slot (or, in principle, any slot mid-teardown) has no agent to post
    into — guarded here rather than relying on `_inject_via_gateway`'s own
    `getattr(agent, "session_id", "")` None-tolerance, so the "no agent"
    case is an explicit, obvious False rather than an incidental one."""
    if slot.agent is None:
        return False
    return await _inject_via_gateway(cfg, token_provider, slot.agent, slot.sink,
                                     text, steer_iid, client=client)


def _gate_busy(sink, turn_ref: dict) -> bool:
    """Pure predicate behind every per-slot idle-steer poller's `is_busy`
    seam (`_spawn_slot_poller`, module-level so tests drive it directly,
    unlike the run_repl closure) -- LOCKOUT-PROOF like tui._busy_live: busy
    counts only while the turn TASK recorded in
    `turn_ref` is genuinely alive. A BaseException-class escape (or a raise
    inside end_turn) that leaves the sink's _busy flag stuck must no longer
    starve the idle-steer poller. `turn_ref` is populated ONLY on the dock
    path (the SAME dict object shared into tui.run_session); the fallback
    loop leaves it at {"task": None} forever, so the raw flag governs there
    (its end_turn paths are deterministic)."""
    busy = bool(getattr(sink, "is_busy", None) and sink.is_busy())
    t = turn_ref.get("task")
    if busy and t is not None and t.done():
        busy = False
    if busy:
        return True
    cp = getattr(sink, "consent_pending", None)
    return bool(cp and cp())


def _slot_ctx(slot: SessionSlot, *, logged_in: bool, slots=None) -> CommandContext:
    """Pure extraction of the ACTIVE slot's fields into a CommandContext
    (W4a boot split, map §6): `state["mode"]`/`state["git_branch"]` are gone
    -- mode/git_branch/the type-ahead queue now live on the slot. Module-level
    so a test can drive slot-switching directly (build a SlotManager, flip
    active_idx, assert the fields follow) without running the whole REPL.

    0.3.36: `slots=` is optional and only matters for a SINK-LESS slot (Home).
    Home has no counters of its own, so `/cost` and `/status` used to report a
    flat 0 there; given the SlotManager they instead report the SESSION TOTAL
    across every open tab -- the same pair the Home toolbar/dashboard show, so
    the three can never disagree. Omitted (every existing caller/test) -> the
    previous per-slot behaviour, byte for byte."""
    sink = slot.sink
    tokens = getattr(sink, "session_tokens", 0)
    credits = getattr(sink, "session_credits", 0)
    if sink is None and slots is not None:
        try:
            from webbee.home_view import session_totals
            tokens, credits = session_totals(slots)
        except Exception:
            tokens, credits = 0, 0
    return CommandContext(mode=slot.mode, workspace=slot.workspace, version=__version__,
                          surface="terminal", logged_in=logged_in,
                          session_tokens=tokens,
                          session_credits=credits,
                          git_branch=slot.git_branch, queued=tuple(slot.pending),
                          model_tier=slot.model_tier)


# FIX4 (W4a final review — Home None-sink command crashes): actions that are
# genuinely SESSION-scoped (an agent's steps, a workspace's checkpoints, this
# session's queue/mode) — dispatched while Home is active, they reply with ONE
# consistent "open a tab" note instead of either crashing on `_sink.note`
# (sink is None) or quietly doing session-shaped work against Home's own
# placeholder fields. `/clear`/`/tabs`/`/tab N`/`/new`/`/close`/`/help`/
# `/exit` are deliberately NOT in this set — those are tab-bar/global actions
# and must keep working on Home (map §FIX4).
#
# 0.3.36 — ACCOUNT-scoped commands were un-gated: `/login`, `/logout`,
# `/sessions`, `/sessions revoke`, `/logout-others` and `/cost` act on the
# ACCOUNT or DEVICE, not on any one session, so requiring a session tab first
# was an artificial block (reported live: "/login only works in a new tab").
# They are safe on Home because `_say` already tolerates a None sink and the
# two handlers that used `_sink` directly now go through `_say`/`_sink_or_say`.
# `/cost` on Home reports the SESSION TOTAL across every open tab (the same
# number the Home toolbar and dashboard show) instead of Home's own zeros.
_HOME_GATED_ACTIONS = frozenset({
    "steps", "step_detail", "checkpoints", "rollback", "notify", "mode",
    "model_tier", "queue", "queue_clear", "queue_drop", "queue_edit",
    "rename", "attach", "takeover", "jobs", "job", "background", "room",
})

_HOME_GATE_NOTE = "open a session tab first — Ctrl+T or type a task"


class _SaySink:
    """Minimal sink-shaped adapter over `_say` for the Home slot (0.3.36).

    A few account-scoped handlers hand "the sink" to shared code that only
    ever calls `.note(...)` on it -- `login_device_flow`'s fallback prompt is
    the live example. On Home `slot.sink is None`, so passing it straight
    through raised AttributeError (which is exactly why /login used to be
    gated to session tabs). This shim routes those notes into Home's own
    pane via `_say`, so the device code and URL are actually readable.
    """

    __slots__ = ("_slot",)

    def __init__(self, slot: SessionSlot) -> None:
        self._slot = slot

    def note(self, msg: str) -> None:
        _say(self._slot, str(msg))

    def login_prompt(self, user_code: str, uri: str) -> None:
        _say(self._slot, f"Open {uri} in any browser (a phone is fine) and enter code: {user_code}")


def _format_sessions_plain(rows) -> str:
    """Active sessions as plain text -- Home's stand-in for the sink's rich
    table (0.3.36). Same fields, same order, no Rich table dependency; PII
    stays as the server sent it (the sink's table shows the same columns)."""
    rows = list(rows or [])
    if not rows:
        return "Active sessions: (none)"
    out = ["Active sessions:"]
    from webbee.render import _age_from_iso
    for i, s in enumerate(rows, 1):
        label = str(s.get("label") or s.get("surface") or "?")
        seen = str(s.get("last_seen_at") or "")[:16].replace("T", " ")
        age = _age_from_iso(str(s.get("created_at") or ""))
        here = "  ← this device" if s.get("current") else ""
        out.append(f"  {i}. {label}" + (f" · {seen}" if seen else "")
                   + (f" · {age} old" if age else "") + here)
    out.append("Revoke one with /sessions revoke <#>")
    return "\n".join(out)


def _show_remote_line(sink, surface: str, text: str, iid: str = "") -> None:
    """The line that starts a turn this terminal picked up while idle. A person's instruction from another surface
    is shown as theirs (``you [telegram]: ...``). An AGENT'S message -- or a fact of the kernel -- is not the
    person's: it gets the block every agent message gets, whole, under a head that says how long it is (the
    owner, 2026-11-27: it was printed as ``you [agent]: ...`` on one line, as if the person had written it)."""
    say = getattr(sink, "agent_message", None)
    if surface == "agent" and say is not None:
        say(" ".join(str(text).split())[:200], iid, whole=str(text), who="another session")
        return
    sink.foreign_turn(surface, "user", text)


def _say_job(slot: SessionSlot, raw_text: str = "", **kw) -> None:
    """Render a background job notice into `slot` using the unified card.
    Falls back cleanly for minimal sinks or sink-less slots (Home)."""
    fn = getattr(slot.sink, "job_notice", None) if slot.sink is not None else None
    if fn is not None:
        fn(raw_text, **kw)
        return
    console = getattr(slot.pane, "console", None) if slot.pane is not None else None
    if console is not None:
        from webbee import blocks
        if kw.get("job_id") or kw.get("status") or (kw.get("body") and not raw_text):
            card = blocks.job_card(
                job_id=str(kw.get("job_id") or "job"),
                title=str(kw.get("title") or ""),
                status=str(kw.get("status") or "info"),
                duration=str(kw.get("duration") or ""),
                body=str(kw.get("body") or ""),
                footer=str(kw.get("footer") or ""),
                raw_copy=str(kw.get("raw_copy") or ""),
            )
        else:
            card = blocks.job_card_from_text(str(raw_text or ""))
        console.print(card)
        notify = getattr(slot.pane, "notify", None)
        if notify is not None:
            notify()
        return
    _say(slot, "⚙ " + (raw_text or str(kw.get("title") or kw.get("job_id") or "job")))


def _say(slot: SessionSlot, msg: str) -> None:
    """Reply into `slot`'s own surface regardless of whether it has a live
    sink -- a REAL session slot's `sink.note(msg)`, unchanged; a sink-less
    slot (Home) prints the SAME message straight into its own pane console,
    styled like a note (the SAME dim/bee accent + gutter `render._pad`/
    `_clean` a sink's own `.note` uses), so a command dispatched while Home
    is active still gets an honest answer instead of an unguarded
    AttributeError crash on `None.note(...)`. Never raises: a pane with no
    console (shouldn't happen -- every slot gets one) is simply a no-op."""
    if slot.sink is not None:
        slot.sink.note(msg)
        return
    console = getattr(slot.pane, "console", None)
    if console is None:
        return
    from rich.text import Text

    from webbee.render import _BEE, _clean, _pad
    console.print(_pad(Text(_clean(msg), style=_BEE)))
    notify = getattr(slot.pane, "notify", None)
    if notify is not None:
        notify()


def set_slot_mode(slot: SessionSlot, mode: str) -> None:
    """The ONE place a slot's mode is ever assigned (T6.1, mode persistence
    per-repo) -- mutates `slot.mode` + the live `agent.mode` together
    (exactly the pair every mutation site duplicated before this helper),
    then remembers the choice for THIS repo via mode_store.save_mode so the
    next process boot in it resumes here (autopilot itself is downgraded to
    'default' inside save_mode -- never persisted, see its own docstring).
    Replaces the three inline mutation sites: Shift-Tab `_cycle`, the /mode
    command action, and the remote `_on_mode` flip (including
    `_confirm_autopilot`'s approval branch). Module-level so tests drive it
    directly, same testing philosophy as `_slot_ctx`/`_gate_busy`."""
    slot.mode = mode
    _iid = ""
    if slot.agent is not None:
        slot.agent.mode = mode
        _iid = str(getattr(slot.agent, "_imperal_id", "") or "")
        _notify_switch(slot.agent, "post_mode", mode)
    from webbee.mode_store import save_mode
    if _iid:
        save_mode(slot.workspace, mode, imperal_id=_iid)
    else:
        save_mode(slot.workspace, mode)


_SWITCH_POSTS: set = set()    # in-flight switch notices (a task kept alive until it is done)


def _notify_switch(agent, post_name: str, value: str) -> None:
    """The running session hears a switch at once -- the mode (``AgentSession.post_mode``) and the model tier
    (``post_tier``) by this one path: fire and forget on the running loop; outside a loop (tests, boot) nothing is
    sent -- the next turn's coding_context carries the value."""
    post = getattr(agent, post_name, None)
    if post is None or not value or not getattr(agent, "session_id", ""):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(post(value))
    _SWITCH_POSTS.add(task)
    task.add_done_callback(_SWITCH_POSTS.discard)


def set_slot_tier(slot: SessionSlot, tier: str) -> None:
    """The ONE place a slot's model tier is ever assigned (webbee-code-
    model-tier-slash-command-v1) -- mutates `slot.model_tier` + the live
    `agent.model_tier` together, then remembers the choice for THIS repo via
    tier_store.save_tier so the next process boot in it resumes here.
    `tier=""` means \"forget my choice, use the server admin default\" --
    the SAME semantics /model with no recognised value falls back to.
    Mirrors set_slot_mode exactly (see its own docstring for the shared
    rationale); kept as a SEPARATE function rather than folded into it
    because tier and mode are two fully independent per-repo choices with
    different valid-value sets."""
    slot.model_tier = tier
    if slot.agent is not None:
        slot.agent.model_tier = tier
        _notify_switch(slot.agent, "post_tier", tier)   # the session that is running hears it, as it hears a mode
    from webbee.tier_store import save_tier
    save_tier(slot.workspace, tier)


# Strong refs for in-flight autopilot confirms (see _on_mode). A module-level
# set is safe here: entries are removed by their own done-callback, and it is
# never read as state -- purely GC ballast.
_CONFIRM_TASKS: set = set()


def _on_mode(slot: SessionSlot, mode: str, surface: str) -> None:
    """Remote coding-mode request (TG/panel → gateway one-shot req_mode →
    the pending-steer poll). AUTOPILOT SAFE ASYMMETRY (Valentin-chosen): a
    downgrade or lateral move (→ default/plan) applies INSTANTLY with a
    visible audited note; the upgrade → autopilot NEVER applies silently —
    a terminal-local y/n confirm must approve it (the person physically at
    the terminal is the risk bearer; a remote surface must not disarm the
    consent prompt it is about to exploit). Unknown modes and no-ops are
    dropped. Sync + non-blocking by contract (the poller calls it): the
    confirm runs as its own background task.

    W4b T5: `slot` is now the EXPLICIT slot the calling poller is bound to
    (every session slot has its own poller — see `_spawn_slot_poller`), not
    a shared `first_session_slot` nonlocal — module-level so a test drives
    it directly, same testing philosophy as `set_slot_mode`/`_say`. Fixes
    the SAME class of bug the old single-poller design had with land-on-
    Home (that slot was routinely the sink-less Home tab) by construction:
    a per-slot poller can only ever be bound to an actual session slot."""
    surface = surface or "remote"
    if slot is None or mode not in _MODES or mode == slot.mode:
        return
    if mode != "autopilot":
        set_slot_mode(slot, mode)
        _say(slot, f"mode → {mode} [{surface}]")
        return
    # Keep a STRONG reference until the confirm finishes: asyncio only holds a
    # weak one, so a bare ensure_future() can be garbage-collected mid-await
    # and the autopilot prompt would vanish silently, leaving the user's remote
    # upgrade request unanswered with no trace in the transcript.
    #
    # Deliberately NOT slot.bg_tasks: everything parked there is cancelled by
    # the slot-close/exit teardown, and this confirm must be allowed to COMPLETE
    # (the local yes/no is the security gate for the whole upgrade -- see
    # _confirm_autopilot). The task removes itself via the done callback, so the
    # set cannot grow without bound.
    _t = asyncio.ensure_future(_confirm_autopilot(slot, surface))
    _CONFIRM_TASKS.add(_t)
    _t.add_done_callback(_CONFIRM_TASKS.discard)


async def _confirm_autopilot(slot: SessionSlot, surface: str) -> None:
    """The terminal-local one-tap confirm for a remote autopilot upgrade.
    Fail-safe in every direction: no confirm affordance, a turn/prompt
    already live, anything but an explicit local yes, or the prompt timeout
    all KEEP the current mode — and both outcomes leave an audited note in
    the transcript. While the prompt is armed the OWNING poller holds off
    (`_gate_busy` on this same slot gates it), so it can never collide with
    a real kernel consent (those only exist mid-turn, when the poller does
    not fetch at all). `slot` is the EXPLICIT slot `_on_mode` was bound to
    (W4b T5) — the confirm lands in that same slot's own pane, never
    whatever tab happens to be visible."""
    if slot is None:
        return
    ask = getattr(slot.sink, "ask_yes_no", None)
    if ask is None or _gate_busy(slot.sink, slot.turn):
        _say(slot, f"autopilot request from {surface} not applied — mode stays {slot.mode}")
        return
    ok = await ask(f"{surface} asks to switch to autopilot "
                   f"(auto-approve everything) — allow? [y/n]")
    if ok:
        set_slot_mode(slot, "autopilot")
        _say(slot, f"mode → autopilot [{surface}] — approved at this terminal")
    else:
        _say(slot, f"autopilot request from {surface} declined — mode stays {slot.mode}")


def _exit_dump(slots: SlotManager) -> str:
    """The dock's post-exit scrollback dump (Task 7, map contract item 2):
    EVERY session slot's pane, in index order — the transcript keeps
    everything, not just whichever tab happened to be visible when the dock
    quit. Home is skipped outright (a live dashboard, not a conversation --
    dumping it would just print stale UI chrome to real stdout). A
    `── tab N: {label} ──` separator (N = the slot's own SlotManager index,
    the same number `/tab N` and the tab bar use) lands BETWEEN panes, never
    before the first or after the last -- one session slot degrades to a
    bare `pane.dump()` with no separator at all, byte-identical to the
    single-tab world this replaces. Pure (no I/O) so a test drives it
    directly instead of needing a real dock + real stdout."""
    sessions = [(i, s) for i, s in enumerate(slots.slots) if s.kind == "session"]
    parts = []
    for n, (i, s) in enumerate(sessions):
        if n > 0:
            parts.append(f"── tab {i}: {s.label} ──\n")
        parts.append(s.pane.dump())
    return "".join(parts)


def _cancel_all_background(steer_task, slots: SlotManager, resources: WorkspaceResources) -> None:
    """Exit-time teardown, final shape (Task 7, map contract item 4): an
    optional standalone `steer_task` (kept for generality/back-compat --
    W4b T5 gave every session slot its OWN idle-steer poller, folded into
    that same slot's `bg_tasks` below, so run_repl itself always passes
    `None` here now) + EVERY slot's own bg_tasks (Home's fill_home, every
    session slot's poller, any later per-slot background piece -- all swept
    here for free) + every distinct-repo-root WorkspaceResources bundle's
    watcher_task -- via the PUBLIC `resources.bundles()` accessor (never the
    private `_by_root` dict this file used to poke directly). `.done()`-
    guarded throughout (same discipline as `_cancel_slot`): an already-
    finished task is never double-cancelled. Module-level so a test drives it
    directly with fake tasks, instead of needing a live run_repl exit."""
    if steer_task is not None:
        steer_task.cancel()
    for s in slots.slots:
        for t in s.bg_tasks:
            if t is not None and not t.done():
                t.cancel()
    for bundle in resources.bundles():
        wt = bundle.get("watcher_task")
        if wt is not None and not wt.done():
            wt.cancel()


def _cancel_slot(slot: SessionSlot) -> None:
    """The tab-close flow's CLIENT-side teardown (Task 5) — the `cancel_slot`
    callable `webbee.slots.close_active` invokes on the slot it just removed
    from the SlotManager. Cancels this slot's own running turn (if any --
    the actual `_run_turn` background task tui.py started, tracked in
    `slot.turn["task"]`) plus anything parked in `slot.bg_tasks`, each guarded
    by `.done()` so an already-finished task is never double-cancelled.
    Does NOT touch the server-side run at all -- browser-tab model, per the
    wiring map: the kernel's MarathonWorkflow keeps going: only the local
    await/stream-read this PROCESS was doing for the tab dies here, so `/new`
    against the same repo later re-attaches to a run that never stopped.

    FIX2 (W4a final review — ghost drain on close): `turn["stopped"] = True`
    is set BEFORE the cancel, mirroring `_escape_action`/`_interrupt_action`
    (the SAME "user is taking control" flag a Esc/Ctrl-C stop sets). Without
    it, tui's `_run_turn` catches the CancelledError inside `agent.run` and
    returns normally -- `done=True`, `stopped` absent -- so its finally block
    happily DRAINS whatever was still queued into a brand-new turn on a slot
    that no longer exists anywhere in the SlotManager: a ghost turn, invisible
    to any tab, spending against a closed session. Setting the flag here
    makes closing indistinguishable from any other user stop -- the queue is
    preserved on the (now-detached) slot and simply goes away with it, never
    drained."""
    slot.turn["stopped"] = True
    task = slot.turn.get("task")
    if task is not None and not task.done():
        task.cancel()
    for t in slot.bg_tasks:
        if t is not None and not t.done():
            t.cancel()
    _rel = getattr(slot.agent, "release_session_lock", None) if slot.agent is not None else None
    if callable(_rel):
        try:
            _rel()
        except Exception:
            pass


async def _resources_bundle(cfg, workspace: str, resources: WorkspaceResources,
                            intel_factory, shadow_factory) -> dict:
    """Per-WORKSPACE boot phase (map §6): a cache hit means another slot on
    this SAME repo root already booted intel/shadow/git_branch -- share that
    bundle verbatim (same intel instance -- one watcher, one index, one
    reversibility shadow per repo). A miss boots it once (webbee.boot.
    boot_workspace) and caches the result for every later slot on this root."""
    bundle = resources.get(workspace)
    if bundle is None:
        bundle = await boot.boot_workspace(cfg, workspace, intel_factory, shadow_factory)
        resources.put(workspace, bundle)
    return bundle


def _resolve_agent_factory(agent_factory, bundle: dict):
    """The DEFAULT AgentSession factory must capture THIS bundle's intel/
    shadow (map §1 -- no more nonlocal intel/shadow singletons shared by every
    slot regardless of workspace). A caller-supplied factory (every existing
    test in this file) is used verbatim and simply ignores the bundle, same
    as before the split."""
    if agent_factory is not None:
        return agent_factory
    return lambda c, tp, ws, m: AgentSession(c, tp, ws, m, intel=bundle["intel"], shadow=bundle["shadow"])


async def restore_tabs(workspace: str, slots, make_slot, *, sessions_fn=None,
                       note=None, spawn_poller=None, limit: int = 0,
                       imperal_id: str = "") -> int:
    """Reopen the tabs remembered from the last run (0.3.37).

    Closing the terminal used to be silently destructive: three tabs of live
    work became one empty tab, and the still-Running Temporal workflows behind
    them were reachable only by remembering what you had been doing. Now the
    layout is remembered (`tab_store`), reconciled against what Temporal
    actually still has Running (`active_sessions.plan_tab_restore`) and rebuilt
    through the SAME `_make_session_slot` factory `/new` uses -- so a restored
    tab is a completely ordinary tab, not a special second kind.

    The FIRST session tab already exists when this runs (the boot builds it),
    so the first remembered record is skipped: it is that tab. Each further
    record becomes a real tab, labelled as it was, and told honestly whether it
    re-attached to a live run or restored state only.

    Best-effort by construction: a missing layout file, a gateway that cannot
    list sessions, or a single tab that fails to build all degrade to "fewer
    tabs restored", never to a failed boot. Returns how many tabs it opened.
    """
    from webbee.active_sessions import plan_tab_restore
    from webbee.instance_lock import is_session_held
    from webbee.tab_store import load_tabs
    opened = 0
    try:
        saved = load_tabs(workspace, imperal_id)
    except Exception:
        return 0
    if len(saved) <= 1:
        return 0            # nothing beyond the tab the boot already made
    try:
        sessions = await sessions_fn() if sessions_fn is not None else []
    except Exception:
        sessions = []       # no listing -> every tab restores state-only
    plan = plan_tab_restore(saved[1:], sessions)
    live_n = 0
    for rec in plan:
        if limit and opened >= limit:
            break
        rec_sid = str(rec.get("session_id") or "")
        if rec_sid and is_session_held(rec_sid):
            continue        # another running Webbee window already owns this conversation
        try:
            slot = await make_slot(rec)
        except Exception:
            continue        # one bad tab must not cost the whole layout
        if slot is None:
            continue
        label = str(rec.get("label") or "")
        if label:
            slot.label = label
            slot.label_pinned = True
        draft = str(rec.get("draft") or "")
        if draft:
            slot.draft = draft
            slot.draft_cursor = len(draft)
        # home-tab-durations-v1: a restored tab keeps its TRUE original age --
        # convert the persisted WALL-CLOCK created_at back into THIS process's
        # monotonic clock (age = now_wall - created_at; started_at = now_mono
        # - age) instead of resetting to "just now" on every restart.
        created_at = float(rec.get("created_at", 0.0) or 0.0)
        if created_at:
            age = max(0.0, time.time() - created_at)
            slot.started_at = time.monotonic() - age
        slots.add(slot)
        if spawn_poller is not None:
            try:
                spawn_poller(slot)
            except Exception:
                pass
        opened += 1
        if rec.get("attach"):
            live_n += 1
    if note is not None and opened:
        try:
            if live_n:
                note(f"restored {opened} tab(s) — {live_n} still running server-side")
            else:
                note(f"restored {opened} tab(s) — their earlier runs have finished")
        except Exception:
            pass
    return opened


def snapshot_tabs(slots) -> list:
    """Build the persistable tab layout from the LIVE slots (0.3.37).

    SESSION tabs only -- Home is a fixture the dock always builds itself, so
    persisting it would duplicate it on restore. The re-attach handle is the
    agent's own `session_id` (the gateway id it streamed under); a tab that
    never ran anything has none and restores as state-only. Reads defensively
    (getattr with defaults) so a half-built slot during shutdown can never
    turn saving the layout into a crash on exit.
    """
    from webbee.tab_store import tab_record
    out = []
    now_mono = time.monotonic()
    now_wall = time.time()
    for slot in list(getattr(slots, "slots", []) or []):
        if getattr(slot, "kind", "") == "home":
            continue
        agent = getattr(slot, "agent", None)
        # home-tab-durations-v1: convert the slot's MONOTONIC started_at into
        # a WALL-CLOCK created_at (the only kind that survives a process
        # restart) -- age = now_mono - started_at, so created_at = now_wall - age.
        started_at = float(getattr(slot, "started_at", 0.0) or 0.0)
        created_at = (now_wall - (now_mono - started_at)) if started_at else 0.0
        out.append(tab_record(
            session_id=str(getattr(agent, "session_id", "") or ""),
            label=str(getattr(slot, "label", "") or ""),
            mode=str(getattr(slot, "mode", "default") or "default"),
            workspace=str(getattr(slot, "workspace", "") or ""),
            draft=str(getattr(slot, "draft", "") or ""),
            created_at=created_at,
        ))
    return out


def _save_tab_layout(workspace: str, slots, imperal_id: str = "") -> None:
    """Persist the tab layout, best-effort (0.3.37, scoped by imperal_id #3514).
    Called on the way out of the dock: losing the memory is a far smaller
    problem than failing to exit cleanly, so EVERY error is swallowed -- same
    posture as mode_store."""
    try:
        from webbee.tab_store import save_tabs
        save_tabs(workspace, snapshot_tabs(slots), imperal_id)
    except Exception:
        pass


async def _note_reattach(cfg, token_provider, workspace, sink) -> None:
    """Boot reattach notice (T6.3, coding-remote flow perfection): best-
    effort, entirely swallowed on any failure -- same division of labor as
    `boot.replay_thread` right above its call site: a session listing is a
    nice-to-have, never a boot blocker (a gateway that hasn't shipped the
    route yet, a network blip, or a bad token all just mean silence).
    Computes THIS repo's key off-loop (a git subprocess), fetches the user's
    own active-session listing, and renders whatever
    `active_sessions.boot_reattach_notice` decides -- 0-2 plain sink.note
    lines, never raw session ids or other internals."""
    try:
        from webbee.active_sessions import boot_reattach_notice, fetch_active_sessions
        from webbee.repo import compute_repo_key, find_repo_root

        def _repo_key() -> str:  # git subprocess -- keep off the event loop
            return compute_repo_key(find_repo_root(workspace))
        repo_key = await asyncio.to_thread(_repo_key)
        sessions = await fetch_active_sessions(cfg, token_provider)
        for line in boot_reattach_notice(sessions, repo_key):
            sink.note(line)
    except Exception:
        pass


async def _live_session_watch(cfg, token_provider, workspace, live: dict,
                              invalidate=None, interval: float = 30.0,
                              sessions_fn=None, sleep=None) -> None:
    """Keep the toolbar's PERSISTENT live-session indicator honest (0.3.37).

    The boot note fires once and scrolls away; this refreshes the indicator on
    a slow cadence (default 30s -- it answers "is a workflow running", which
    does not need per-second polling) so an accidental exit + reopen, or a
    session that ends while you watch, is always reflected.

    Writes ONLY into `live["text"]`, which `tui`'s toolbar reads every redraw:
    no new UI ownership, no second source of truth. Fail-soft like every other
    background poller here -- ANY error just leaves the previous value and
    tries again next tick, and a gateway without the route means the indicator
    stays empty (today's behaviour). `sessions_fn`/`sleep` are test seams.
    """
    from webbee.active_sessions import fetch_active_sessions, session_indicator
    from webbee.repo import compute_repo_key, find_repo_root
    _sleep = sleep or asyncio.sleep
    fetch = sessions_fn or (lambda: fetch_active_sessions(cfg, token_provider))
    try:
        repo_key = await asyncio.to_thread(
            lambda: compute_repo_key(find_repo_root(workspace)))
    except Exception:
        repo_key = ""
    while True:
        try:
            sessions = await fetch()
            text = session_indicator(sessions, repo_key)
            if text != live.get("text"):
                live["text"] = text
                if invalidate is not None:
                    invalidate()
        except Exception:
            pass
        await _sleep(interval)


async def _installed_watch(update_state: dict, *, invalidate=None, every: float = 300.0, read=None,
                           sleep=None) -> None:
    """Every few minutes: the webbee on disk against the one running -- an upgrade during the session (pipx, uv, another
    terminal's start) is said in the toolbar until the restart (field report 06.11 #3). Never raises."""
    from webbee import __version__
    from webbee.update import installed_version, restart_notice
    read = read or installed_version
    sleep = sleep or asyncio.sleep
    while True:
        try:
            await sleep(every)
            on_disk = await asyncio.to_thread(read)
            notice = restart_notice(__version__, on_disk)
            if notice and update_state.get("notice") != notice:
                update_state["notice"] = notice
                update_state["installed"] = str(on_disk or "")     # the fact the badge is built from
                if invalidate is not None:
                    invalidate()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


async def _check_update_bg(update_state: dict, *, invalidate=None,
                           fetch=None, cache_path=None) -> None:
    """One-shot background PyPI freshness check for the toolbar's version
    badge (0.3.40) -- runs ONCE at startup, off the event loop (the real
    HTTP call is sync `httpx`, via `webbee.update.default_fetch`), same 24h
    file cache `home.py`'s own Home-only check already uses -- so wiring the
    SAME badge into every tab's toolbar costs no extra PyPI traffic when
    Home already warmed the cache, and costs exactly one request when it
    didn't. Writes ONLY `update_state["notice"]`/`["checked"]`, which
    `tui`'s toolbar reads every redraw (mirrors `_live_session_watch`'s
    `live["text"]` pattern) -- fail-soft: any error leaves `checked=None`,
    the toolbar's honest "haven't resolved yet" state, never a false claim.
    """
    import os
    import time
    from pathlib import Path

    from webbee import __version__
    from webbee.update import default_fetch, update_facts
    try:
        cache = cache_path or Path(os.path.expanduser("~/.cache/webbee/update.json"))
        facts = await asyncio.to_thread(
            update_facts, __version__, cache_path=cache, now=time.time(),
            fetch=fetch or default_fetch)
        update_state["notice"] = facts["notice"]
        update_state["checked"] = facts["checked"]
        update_state["latest"] = facts["latest"]
        if invalidate is not None:
            invalidate()
    except Exception:
        pass


async def _finish_slot(cfg, token_provider, workspace, mode, *, resources: WorkspaceResources,
                       agent_factory, intel_factory, shadow_factory, pane, sink, first: bool,
                       account, slot_id: str = "", label: "str | None" = None,
                       shared_client=None) -> "tuple[SessionSlot, int]":
    """Shared tail of slot construction -- the dock's `_make_session_slot` AND
    the headless fallback loop both fall into this once they have their own
    pane (or None, fallback has no dock) + sink: resolve/boot the per-
    WORKSPACE resources bundle, build the agent, wire the sink's local queue
    to THIS slot's own deque, and -- gated by `first` (map §6 replay
    landmine) -- show the welcome banner, replay the durable thread, and
    (T6.3) note any OTHER running/parked session. ONLY the very first
    session slot the process ever creates does any of that; every later tab
    (first=False) skips all three. Returns `(slot, replayed)` (FIX7e) --
    `replayed` is `boot.replay_thread`'s own display-message count (0 when
    `first=False`, or the replay itself skipped/failed/found nothing).

    `slot_id` (W4b T5) rides onto the SessionSlot AND the agent (post-
    construction attribute -- works whether `agent_factory` is the DEFAULT
    one or a caller-supplied test double, since neither has to know about
    slot_id to still carry it correctly). `label` (T5 item 4, auto-worktree)
    overrides the tab title computed from `workspace` -- a slot isolated
    into its own worktree directory must still show the ORIGINAL repo's
    name, not the worktree cache path's basename; omitted (every existing
    caller) keeps today's `basename(workspace)` derivation exactly."""
    bundle = await _resources_bundle(cfg, workspace, resources, intel_factory, shadow_factory)
    factory = _resolve_agent_factory(agent_factory, bundle)
    agent = factory(cfg, token_provider, workspace, mode)
    if shared_client is not None and getattr(agent, "_client", None) is None:
        agent._client = shared_client
    agent.slot_id = slot_id
    _acct_iid = str(getattr(account, "imperal_id", "") or "")
    if _acct_iid and not getattr(agent, "_imperal_id", ""):
        agent._imperal_id = _acct_iid
    if _acct_iid and bundle.get("intel") is not None:
        try:
            bundle["intel"].imperal_id = _acct_iid
        except Exception:
            pass
    # webbee-code-model-tier-slash-command-v1: resume this repo's remembered
    # tier (git-remote-keyed, same cache dir/convention as mode_store) --
    # "" (no file / never chosen) means "server admin default", same as
    # every pre-existing session before this feature shipped.
    from webbee.tier_store import load_tier
    tier = await asyncio.to_thread(load_tier, workspace) or ""
    agent.model_tier = tier
    if label is None:
        label = os.path.basename(os.path.normpath(workspace)) or workspace
    slot = SessionSlot(kind="session", workspace=workspace, label=label, pane=pane,
                       sink=sink, agent=agent, mode=mode, git_branch=bundle["git_branch"],
                       slot_id=slot_id, started_at=time.monotonic(), model_tier=tier)
    # Queue-panel single-source dedup (0.3.16): hand the sink the SAME
    # type-ahead deque tui mutates for THIS slot, so a kernel task_queued
    # echo can promote a landed local twin (matched by steer_iid) into the
    # one kernel-owned row. Reference share — never a copy.
    sink.local_pending = slot.pending
    replayed = 0
    if not first:
        # Every NEW tab opens with the Webbee Code logo (0.3.29) — the brand
        # block the launch splash carries — since the boot `welcome` (below)
        # only runs for the first tab.
        sink.banner()
    if first:
        if account is not None:
            sink.welcome(account, workspace, "terminal")
        # Boot replay of the durable per-user thread (Task 9) — best-effort,
        # never a boot blocker (webbee.boot.replay_thread swallows
        # everything). Landmine (map §6): replay is keyed by a per-USER
        # placeholder, not per-workspace -- a second slot replaying it would
        # show the wrong (or duplicate) history, so only the first session
        # slot the process ever creates gets it.
        replayed = await boot.replay_thread(cfg, token_provider, sink)
        # T6.3: after replay, tell the user about any session already
        # running elsewhere -- same "first slot only" guard as replay above.
        await _note_reattach(cfg, token_provider, workspace, sink)
    return slot, replayed


async def _isolate_workspace(workspace: str, resources: WorkspaceResources, *,
                             first: bool, slot_id: str) -> "tuple[str, str]":
    """W4b T5 item 4 — auto-worktree for a same-repo SECOND tab. `first=True`
    (tab 1 — nothing can be "already open" yet) always skips this outright.
    Otherwise: `resources.get(workspace)` is non-None iff some OTHER session
    slot already booted a WorkspaceResources bundle for this exact repo root
    (booted ONLY by `_finish_slot`, i.e. only by an actual SESSION slot, never
    Home) -- the recon's "an EXISTING session slot's repo root" check, for
    free, with no need to walk the live SlotManager at all. A worktree's OWN
    root is a DIFFERENT realpath (its own `.git` file), so a worktree is
    never mistaken for "the same repo" a second time.

    Returns `(effective_workspace, note)` -- `effective_workspace` is the new
    worktree path on success, or `workspace` UNCHANGED on a skip/failure;
    `note` is the honest one-line status for the slot's own sink, or "" when
    nothing happened (first tab, or a different repo)."""
    if first or resources.get(workspace) is None:
        return workspace, ""
    from webbee.repo import find_repo_root
    from webbee.worktrees import create_worktree
    root = await asyncio.to_thread(find_repo_root, workspace)
    wt_path = await asyncio.to_thread(create_worktree, root, slot_id or "0")
    if wt_path:
        return wt_path, "⎇ isolated worktree — your edits land here; the main checkout is untouched"
    return workspace, "⚠ shared checkout — parallel edits may conflict"


async def _make_session_slot(cfg, token_provider, workspace, mode, *, resources: WorkspaceResources,
                             shared_client, agent_factory, intel_factory, shadow_factory,
                             first: bool, account=None, _with_replayed: bool = False,
                             slot_id: "str | None" = None, mode_pinned: bool = False):
    """Builds ONE dock tab's atomic {agent, sink, pane} triple (map §6 —
    created together, a sink must never point at another slot's pane/
    console). `shared_client` isn't consumed here yet — reserved for Task 3's
    per-slot inject/steer wiring; accepted here for interface parity with the
    seams this factory feeds. Returns the bare `SessionSlot` (every existing
    caller — `/new`, `_home_input`, every direct test) unless
    `_with_replayed=True` (FIX7e — the dock boot's OWN first-slot call,
    the only caller that needs `boot.replay_thread`'s count to decide
    `slots.active_idx`), which returns `(slot, replayed)` instead.

    T6.1 (mode persistence per-repo): `mode` is only the PROCESS baseline —
    a repo this terminal remembered a mode for (mode_store.save_mode, via
    `set_slot_mode`) overrides it here, off-loop (a git subprocess sits
    behind it). Never autopilot: `save_mode` itself downgrades that to
    'default' before it's ever written, so a loaded mode is always safe to
    resume silently.

    W4b T5: `slot_id=None` (every existing caller) auto-mints a short hex id
    for every tab EXCEPT the very first (`first=True` keeps "" — the legacy
    id, preserving reattach-to-parked semantics); pass an explicit value only
    for deterministic tests. When a SECOND tab targets a repo root some other
    slot already has open, its workspace is auto-isolated into its own `git
    worktree` (`_isolate_workspace`) -- the tab's LABEL still reflects the
    original repo name (computed here, before the swap), never the worktree
    cache path's basename.

    0.3.25 Part C (per-repo instance lock): `first=True` is also the ONE
    moment this process tries to become the primary Webbee for this repo
    (`instance_lock.acquire`) — a SECOND process opening the same repo finds
    the lock already held and is told so (`lock.held`); when `slot_id` was
    auto-minted (the caller didn't pass one — real production boot, never a
    deterministic test) this instance then mints a short hex id for what
    would otherwise be its own legacy tab-1 id, exactly like every LATER tab
    already does, and an honest note lands in this slot's own transcript.
    The `InstanceLock` itself rides on `slot.instance_lock` (a dynamic
    attribute, same pattern as `agent.slot_id` below it) — `run_repl`'s own
    teardown closes it at process exit, releasing the flock for a future
    process on this repo.

    Perf note: the lock's own `git remote get-url` (via `compute_repo_key`)
    is kicked off as a background thread task immediately, RIGHT AWAY --
    never awaited until `_finish_slot` actually needs `slot_id` further
    down -- so it runs CONCURRENTLY with `load_mode`'s own git subprocess
    call (and `_isolate_workspace`, a no-op for `first=True` anyway)
    instead of adding a second sequential git round-trip on top of boot's
    existing one. A dock-boot test with a fixed sleep-then-assert margin
    (several exist in test_repl.py) must never see this as new added
    latency."""
    from uuid import uuid4

    from webbee import instance_lock as _instance_lock
    from webbee import tui
    from webbee.mode_store import load_mode
    from webbee.render import RichSink
    from webbee.repo import compute_repo_key, find_repo_root
    from webbee.sizing import get_size

    auto_slot_id = slot_id is None
    if auto_slot_id:
        # Every terminal session receives a unique slot_id (hex[:6]) so its
        # session ID is isolated and never collides with or leaks into old tasks.
        slot_id = uuid4().hex[:6]

    repo_key_task = None
    if first:
        def _repo_key() -> str:   # runs `git remote get-url` -- keep off the event loop
            return compute_repo_key(find_repo_root(workspace))
        repo_key_task = asyncio.ensure_future(asyncio.to_thread(_repo_key))

    # `mode_pinned` = the caller's mode is an EXPLICIT user choice (Home's
    # "new-tab mode" setting, threaded through _open_new_tab/_home_input) and
    # MUST win over this repo's remembered mode — otherwise a new tab opened
    # from Home silently ignores the mode you just picked. Only the boot
    # first-tab (mode_pinned=False) resumes the per-repo remembered mode.
    _acct_iid = str(getattr(account, "imperal_id", "") or "")
    if mode_pinned:
        effective_mode = mode
    elif _acct_iid:
        effective_mode = await asyncio.to_thread(load_mode, workspace, _acct_iid) or mode
    else:
        effective_mode = await asyncio.to_thread(load_mode, workspace) or mode
    width, _height = get_size(None)   # pre-app: same fallback tui.run_session's own sizing uses
    pane = tui.OutputPane(width=width)
    sink = RichSink(console=pane.console, on_output=pane.notify)
    label = os.path.basename(os.path.normpath(workspace)) or workspace
    effective_workspace, wt_note = await _isolate_workspace(
        workspace, resources, first=first, slot_id=slot_id)

    lock = None
    lock_note = ""
    if repo_key_task is not None:
        lock = _instance_lock.acquire(await repo_key_task)
        if lock.held:
            lock_note = ("another Webbee is already running in this repo — "
                        "this window is a separate parallel session")
            if auto_slot_id:
                slot_id = uuid4().hex[:6]

    slot, replayed = await _finish_slot(cfg, token_provider, effective_workspace, effective_mode,
                                        resources=resources, agent_factory=agent_factory,
                                        intel_factory=intel_factory, shadow_factory=shadow_factory,
                                        pane=pane, sink=sink, first=first, account=account,
                                        slot_id=slot_id, label=label,
                                        shared_client=shared_client)
    slot.instance_lock = lock
    if lock_note:
        sink.note(lock_note)
    if wt_note:
        sink.note(wt_note)
    return (slot, replayed) if _with_replayed else slot


def _home_target_workspace(slots: SlotManager, cwd: str) -> str:
    """Home's own workspace pick (Task 6 `home_input`): the most recently
    OPENED session tab's own directory — continue wherever you're already
    working instead of a bare process cwd — falling back to `cwd` only when
    no session tab exists at all yet. Deliberately NOT `slots.active()`:
    this is only ever called while Home itself is the active slot (that's
    the only way `home_input` fires at all), so `active()` would just be
    Home's own (uninteresting) workspace field."""
    for slot in reversed(slots.slots):
        if slot.kind == "session":
            return slot.workspace
    return cwd


async def _home_input(text: str, *, slots: SlotManager, cfg, token_provider, mode: str,
                      resources: WorkspaceResources, shared_client, agent_factory,
                      intel_factory, shadow_factory, workspace: str,
                      ui_hooks: dict, run_turn, spawn_poller=None) -> None:
    """Home's Enter path (Task 6, wired into `tui.run_session` as
    `home_input=`): typing a task on Home opens a session tab in one motion
    — the SAME `_make_session_slot`/switch path the `/new` command uses
    (always `first=False`; the `mode` passed in is Home's explicit "new-tab
    mode" setting and is PINNED — `mode_pinned=True` — so it wins over this
    repo's remembered mode, exactly like the Ctrl+T / + / `/new` path, and a
    new tab honors the mode you picked on Home instead of silently resuming a
    stale per-repo default) — then runs the typed text as that NEW
    slot's own first turn, explicitly against `new_slot` (FIX1: `run_turn` --
    repl's `_run_turn` -- is slot-explicit now, never resolves
    `slots.active()` internally). FIX3: the turn is started through
    `ui_hooks["start_turn_in"]` (tui's own `_start_turn_in`, the SAME seam a
    normal Enter-idle submit uses) when a dock is running, so
    `new_slot.turn["task"]` is actually populated -- without this the
    dock-spawned first turn ran invisibly: no busy glyph, no Esc/Ctrl-C
    cancel, since nothing ever recorded it as "this slot's live turn". No
    dock (`ui_hooks` has no `start_turn_in` -- fallback loop / direct tests)
    falls back to a plain blocking `await run_turn(new_slot, text)`, same as
    before this fix, since there is no turn-visibility contract to satisfy
    outside a dock. No "tab opened" note (unlike `/new`): starting to type IS
    the deliberate action here: announcing it too would just repeat the ❯
    echo that follows immediately after. Module-level + fully parameterized
    (not a closure) so a test can drive it directly, same testing philosophy
    as `_finish_slot`/`_make_session_slot`.

    `spawn_poller` (W4b T5, optional) — run_repl's own per-slot idle-steer
    poller starter (`_spawn_slot_poller`), a SEPARATE param rather than
    threaded into the `_make_session_slot` call above: that call's signature
    is depended on verbatim by several tests that stand in a bare fake for
    the whole function, so a new REQUIRED kwarg there would break them for
    no benefit -- None (those same tests, and every direct caller that
    doesn't care) is a plain no-op."""
    ws = _home_target_workspace(slots, workspace)
    new_slot = await _make_session_slot(
        cfg, token_provider, ws, mode, resources=resources,
        shared_client=shared_client, agent_factory=agent_factory,
        intel_factory=intel_factory, shadow_factory=shadow_factory, first=False,
        mode_pinned=True)
    idx = slots.add(new_slot)
    ui_hooks.get("switch", slots.switch)(idx)
    if spawn_poller is not None:
        spawn_poller(new_slot)
    start_turn_in = ui_hooks.get("start_turn_in")
    if start_turn_in is not None:
        # 0.3.24 fix: the dock's start-turn seam threads through on_line ->
        # `_handle`, which ALREADY echoes the typed line itself for every
        # non-command line (the SAME canonical echo every other typed line
        # in the dock gets) -- echoing here too doubled it up in the new
        # tab's transcript (Valentin, live on 0.3.22/0.3.23).
        start_turn_in(new_slot, text)
    else:
        # No dock: `run_turn` (repl's `_run_turn`) never echoes on its own
        # (it only runs the agent turn), so this IS the one echo the typed
        # line gets.
        new_slot.sink._active_mode = new_slot.mode
        new_slot.sink.user_echo(text)
        await run_turn(new_slot, text)


def _schedule_home_refill(slots: SlotManager, idx: int, fill_kwargs: dict, *,
                          now: float | None = None, fill_home=None) -> bool:
    """The switch-to-Home refill hook (Task 6, wired as `tui.run_session`'s
    `on_switch`): fires on EVERY tab switch (click, Ctrl-T, Alt+N, or a
    `/tab`/`/new` command via `ui_hooks["switch"]` — they all resolve to the
    same `tui._switch_to`), but only actually schedules work when `idx` is
    Home (0) AND its content is stale (`home.is_stale`) — a fresh Home
    (just booted, or refilled within the last `ttl`) is a no-op on every
    other switch. `fill_home` itself is the REAL concurrency guard against a
    genuine double-fill (its own `_filling` flag, checked first thing,
    before any await) — this wrapper's own job is only to avoid spawning a
    throwaway task when nothing is stale at all. `fill_home=`/`now=` are DI
    seams for tests; production always resolves `webbee.home.fill_home` +
    `time.monotonic()`. Returns True iff a bg task was appended (test-
    visible signal), never raises."""
    if idx != 0 or not slots.slots:
        return False
    if fill_home is None:
        fill_home = home.fill_home
    slot = slots.slots[0]
    if not home.is_stale(slot, now if now is not None else time.monotonic()):
        return False
    slot.bg_tasks.append(asyncio.ensure_future(fill_home(slot, **fill_kwargs)))
    return True


def _save_pasted(workspace: str, name: str, data: bytes) -> str:
    """Save a pasted image into `<workspace>/.webbee/pasted/<name>` (that dir
    ships a `.gitignore` of `*` so pasted files never pollute the repo or its
    shadow-git). Returns the saved path, or "" on any failure. Never raises."""
    try:
        base = os.path.join(workspace, ".webbee")
        pdir = os.path.join(base, "pasted")
        os.makedirs(pdir, exist_ok=True)
        gi = os.path.join(base, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w", encoding="utf-8") as f:
                f.write("*\n")
        path = os.path.join(pdir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path
    except Exception:
        return ""


def _extract_file_id(resp) -> str:
    """Pull `file_id` from a file-reader `receive_files` response. Canon: it
    lives at `data.items[].file_id` (== `.id`), NOT `data.received` (the panel's
    Round-3 lesson). Handles dict + object shapes; "" if absent."""
    try:
        data = resp.get("data") if isinstance(resp, dict) else getattr(resp, "data", None)
        items = data.get("items") if isinstance(data, dict) else getattr(data, "items", None)
        if items:
            it = items[0]
            if isinstance(it, dict):
                return str(it.get("file_id") or it.get("id") or "")
            return str(getattr(it, "file_id", "") or getattr(it, "id", "") or "")
    except Exception:
        pass
    return ""


async def run_repl(cfg, mode: str = "default", *, once: bool = False, sink=None, read_line=input,
                   agent_factory=None, auth=None, account_fetcher=None,
                   sessions_client=None, intel_factory=None, shadow_factory=None) -> None:
    """Interactive coding REPL. Production (a real tty, no injected sink) runs
    the persistent prompt_toolkit dock (`tui.run_session`): the bordered input
    box is pinned at the bottom, turn output scrolls above it (patch_stdout →
    native scrollback), and turns run as background tasks. Tests / non-tty use
    the injected sync `read_line` fallback loop. Both share `_handle`.

    W4a boot split (map §6): three phases. PROCESS-wide (once, regardless of
    how many slots ever exist) — the shared keep-alive client, the account
    fetch. Per-WORKSPACE (shared by same-repo slots, cached in
    `WorkspaceResources`) — intel + its watcher, the reversibility shadow,
    the cached git branch. Per-SLOT (`_make_session_slot`/`_finish_slot`) —
    the agent, the sink/pane, and — ONLY for the very first session slot —
    the welcome banner + thread replay. The dock path runs a Home slot
    (pane-only; Task 6 fills its content) alongside the first session slot;
    the fallback (non-dock) path stays single-slot with NO Home, so every
    existing fallback-path test keeps its world unchanged."""
    from webbee import loop_errors
    loop_errors.install()           # a server-reset socket is no error on screen (Windows Proactor, 2026-11-14)
    if auth is None:
        from imperal_mcp import auth as _auth
        auth = _auth
    if account_fetcher is None:
        from webbee.account import fetch_account as account_fetcher
    if sessions_client is None:
        from webbee import sessions as sessions_client

    workspace = os.getcwd()

    from webbee.tokens import make_token_provider
    token_provider = make_token_provider(cfg, auth)

    from webbee import http as _http
    # Task 12: the repl-lifetime keep-alive client — ONE AsyncClient for the
    # poller/inject/thread-replay calls instead of a fresh TCP+TLS handshake
    # per call. Process-wide (map §6): created once regardless of how many
    # slots the run ever has.
    shared_client = _http.make_client(cfg)

    # Prod dock path = the default reader + a real tty + no injected sink; tests
    # inject sink/read_line and take the plain fallback loop.
    use_dock = sink is None and read_line is input and sys.stdin.isatty()
    # W4a: `state` keeps only what is genuinely process-wide -- mode,
    # git_branch and the type-ahead queue now live on the SessionSlot
    # (map §6). `sessions` (the last /sessions listing) is added lazily.
    state = {"logged_in": False}
    slots = SlotManager()
    resources = WorkspaceResources()   # per-workspace boot cache (map §6)
    # W4b T5: EVERY session slot gets its OWN idle-steer poller now (was: one
    # process-wide poller chasing a shared `first_session_slot`) -- each
    # poller lives in its own slot's `bg_tasks`, cancelled by the ordinary
    # slot-close/exit teardown with no new plumbing (see `_spawn_slot_poller`
    # below). `_poller_seq` is the stagger counter (item 3): each new
    # poller's FIRST tick carries a small incrementing offset so several tabs
    # opened back-to-back don't all hit the gateway in the same instant.
    _poller_seq = 0
    # Task 5 (map contract item 5): the dock fills this at construction time
    # with `switch`/`close` -- the SAME `_switch_to`/`_close_flow` a click or
    # a key goes through (history swap, close note) -- so /tab, /new and
    # /close route through it too instead of mutating `slots` blind. Stays
    # `{}` forever on the fallback (non-dock) path -- `.get(..., default)`
    # below then falls back to a plain SlotManager call with no history/UI
    # side effects, which is exactly right where there is no dock at all.
    ui_hooks: dict = {}

    # Process-wide boot phase: ONE account fetch regardless of which slot(s)
    # end up existing.
    account = await account_fetcher(cfg, token_provider)
    state["logged_in"] = account.signed_in
    state["imperal_id"] = str(getattr(account, "imperal_id", "") or "")

    # Task 6: the exact kwargs `home.fill_home` needs, minted once and
    # reused for both the boot fill and every later stale-switch refill
    # (`_schedule_home_refill`) — `account_fetcher` is threaded through
    # verbatim so Home's OWN identity-tile fetch is independent of the
    # process-wide `account` above (best-effort, may re-fetch — Home is
    # filled in the background regardless of whether it ever becomes
    # visible, so it never blocks boot on a second network round-trip).
    from webbee.wallet import fetch_wallet as _wallet_fetcher
    home_fill_kwargs = dict(cfg=cfg, token_provider=token_provider, slots=slots,
                            account_fetcher=account_fetcher, sessions_client=sessions_client,
                            resources=resources, version=__version__,
                            wallet_fetcher=_wallet_fetcher)

    def _resources_for(ws: str) -> dict:
        return resources.get(ws) or {}

    def _cycle() -> None:
        slot = slots.active()
        set_slot_mode(slot, next_mode(slot.mode))

    def _cycle_prev() -> None:
        slot = slots.active()
        set_slot_mode(slot, previous_mode(slot.mode))

    def _tier_cycle_prev() -> None:
        slot = slots.active()
        new_tier = previous_tier(slot.model_tier)
        set_slot_tier(slot, new_tier)
        label = _TIER_DISPLAY.get(new_tier, new_tier)
        _say(slot, f"🎛️ model tier → {label}")
        pane = getattr(slot, "pane", None)
        arm_glow = getattr(pane, "arm_tier_glow", None) if pane is not None else None
        if arm_glow is not None:
            arm_glow(new_tier)

    def _tier_cycle() -> None:
        # webbee-code-model-tier-slash-command-v1: Ctrl+B's keyboard sibling
        # of Shift+TAB's _cycle above -- same pattern, different store.
        # webbee-code-tier-colors-v1: also drops a one-line confirmation note
        # into the transcript -- the SAME "something really changed" signal
        # /new's tab-open note already gives (`_say`, printed straight into
        # the pane) -- a silent toolbar-only change was too easy to miss.
        # webbee-code-tier-shimmer-v1 (Valentin, live 2026-07-31: "при смене
        # модели в тулбаре никакой анимации нету, он как-то поломанно
        # выглядит"): the OLD "v2" flash here replaced with flash_note
        # briefly SWAPPED THE WHOLE TOOLBAR for a static string, then
        # snapped back to normal -- exactly the reported jank. The tier
        # segment now shimmers PERMANENTLY in build_toolbar itself (see
        # _tier_shimmer_fragments), so nothing extra is needed here beyond
        # the transcript note -- the toolbar's own next redraw already shows
        # the new tier's name and colour family, alive, with no snap.
        slot = slots.active()
        new_tier = next_tier(slot.model_tier)
        set_slot_tier(slot, new_tier)
        label = _TIER_DISPLAY.get(new_tier, new_tier)
        _say(slot, f"🎛️ model tier → {label}")
        pane = getattr(slot, "pane", None)
        arm_glow = getattr(pane, "arm_tier_glow", None) if pane is not None else None
        if arm_glow is not None:
            arm_glow()

    async def _handle(line: str, slot: SessionSlot) -> str:
        """Process one input line AGAINST an EXPLICIT slot (FIX1, W4a final
        review) -- every caller pins the slot the line actually belongs to
        (the dock's `_on_line(text, slot)`, the fallback loop's own
        `slots.active()`, `steps_nav["expand"]`) instead of this function
        re-resolving `slots.active()` internally, which used to let a drain
        (or the turn itself) land in whatever tab happened to be VISIBLE by
        the time its background task's body actually ran -- cross-tab
        execution, never the tab the line was typed into. Returns 'exit' or
        'continue'."""
        if not line.strip():
            return "continue"
        res = dispatch(line, _slot_ctx(slot, logged_in=state["logged_in"], slots=slots))
        if res.handled:
            _sink = slot.sink
            if res.exit:
                return "exit"
            if _sink is None and res.action in _HOME_GATED_ACTIONS:
                # FIX4: Home has no sink/agent/workspace-scoped session to
                # act against -- a consistent redirect beats either crashing
                # on `_sink.note` (sink is None) or quietly running
                # session-shaped logic against Home's own placeholder
                # fields. Global/tab actions (help/clear/tabs/tab/new/close/
                # exit) are NOT in `_HOME_GATED_ACTIONS` and fall through
                # to their own handlers below, unaffected.
                _say(slot, _HOME_GATE_NOTE)
                return "continue"
            if res.action == "login":
                # Device-code flow (RFC 8628) — rendering + polling in webbee.account.
                # 0.3.36: on Home `_sink` is None and login_device_flow's
                # prompt path calls `.note(...)` -- `_SaySink` puts the device
                # code + URL into Home's own pane instead of crashing.
                # live 2026-11-14 (Windows): an error inside the sign-in -- a reset connection on the e-mail lookup
                # after the tokens were already saved -- escaped as an unhandled loop exception ("Press ENTER"), the
                # dock still said signed out, and only a restart showed the user signed in
                # live 2026-12-18: an expired code with OLD credentials on disk said "Signed in as (signed in)." --
                # only credentials THIS attempt wrote count as a sign-in
                _load = getattr(auth, "load_creds", None)
                _creds_before = _load() if _load else None
                try:
                    email = await login_device_flow(
                        cfg, auth, _sink if _sink is not None else _SaySink(slot))
                except Exception as e:
                    _creds_after = _load() if _load else None
                    if not _creds_after or _creds_after == _creds_before:
                        _say(slot, f"Sign-in failed: {type(e).__name__}: {e} -- run /login again "
                                   "and approve the code at the link within 10 minutes.")
                        return "continue"
                    email = ""                     # the tokens are saved: only what came after them failed
                if email == "(unknown)":
                    email = ""
                state["logged_in"] = True
                try:
                    _new_acct = await account_fetcher(cfg, token_provider)
                    state["imperal_id"] = str(getattr(_new_acct, "imperal_id", "") or "")
                except Exception:
                    state["imperal_id"] = ""
                for _s in slots.slots:
                    _ag = getattr(_s, "agent", None)
                    if _ag is not None and hasattr(_ag, "clear_identity"):
                        _ag.clear_identity()
                    if _ag is not None and state["imperal_id"]:
                        _ag._imperal_id = state["imperal_id"]
                    _intel = _resources_for(getattr(_s, "workspace", "")).get("intel")
                    if _intel is not None:
                        _intel.imperal_id = state["imperal_id"]
                _say(slot, f"Signed in as {email}." if email else "Signed in.")
                # what boot filled while signed out (Home's account, wallet, sessions) is filled again now, not after
                # its 5-minute staleness
                if slots.slots and getattr(slots.slots[0], "kind", "") == "home":
                    _home = slots.slots[0]
                    _home.bg_tasks.append(asyncio.ensure_future(home.fill_home(_home, **home_fill_kwargs)))
                return "continue"
            if res.action == "logout":
                await auth.logout(cfg)
                state["logged_in"] = False
                state["imperal_id"] = ""
                for _s in slots.slots:
                    _ag = getattr(_s, "agent", None)
                    if _ag is not None and hasattr(_ag, "clear_identity"):
                        _ag.clear_identity()
                    _intel = _resources_for(getattr(_s, "workspace", "")).get("intel")
                    if _intel is not None:
                        _intel.imperal_id = ""
                _say(slot, "Signed out, local credentials removed.")
                return "continue"
            if res.action == "sessions":
                rows = await sessions_client.list_sessions(cfg, token_provider)
                state["sessions"] = rows
                if _sink is not None:
                    _sink.sessions_table(rows)
                else:
                    _say(slot, _format_sessions_plain(rows))   # Home: no rich table
                return "continue"
            if res.action == "sessions_revoke":
                rows = state.get("sessions") or []
                try:
                    idx = int(res.arg) - 1
                except ValueError:
                    idx = -1
                if idx < 0 or idx >= len(rows):
                    _say(slot, "Usage: /sessions revoke <#> — run /sessions first to see the list.")
                    return "continue"
                s = rows[idx]
                if s.get("current"):
                    _say(slot, "That's this terminal — use /logout to sign out here.")
                    return "continue"
                ok = await sessions_client.revoke_session(cfg, token_provider, s["session_id"])
                _say(slot, f"Revoked {s.get('label') or s.get('surface')}." if ok else "Failed to revoke session.")
                return "continue"
            if res.action == "logout_others":
                n = await sessions_client.revoke_others(cfg, token_provider)
                _say(slot, f"Signed out {n} other session(s)." if n >= 0 else "Failed to sign out other sessions.")
                return "continue"
            if res.action == "steps":
                from webbee.details import format_steps
                _say(slot, format_steps(getattr(slot.agent, "steps", [])))
                return "continue"
            if res.action == "step_detail":
                from webbee.details import build_step_ref, fetch_step_detail, format_steps
                _steps = getattr(slot.agent, "steps", [])
                try:
                    _idx = int(res.arg) - 1
                    _step = _steps[_idx]
                except (ValueError, IndexError):
                    _say(slot, f"No such step. {format_steps(_steps)}")
                    return "continue"
                if not _step.get("step_id") or not getattr(slot.agent, "session_id", ""):
                    _say(slot, "No detail ref for this step.")
                    return "continue"
                _detail = await fetch_step_detail(
                    cfg, token_provider, build_step_ref(slot.agent.session_id, _step["step_id"]))
                if _detail:
                    _sink.step_detail(_detail)
                else:
                    _say(slot, "Detail unavailable (expired or not recorded).")
                return "continue"
            if res.action == "facts":
                from webbee import prefs
                if res.arg == "?":
                    _say(slot, res.message)
                elif res.arg in ("on", "off"):
                    kept = await asyncio.to_thread(prefs.set_kernel_notes, res.arg == "on")
                    _say(slot, ("Kernel facts under each answer: " + res.arg + " — from the next turn."
                                + ("" if kept else " (could not be saved: it holds for this run only if set again)")))
                else:
                    on = await asyncio.to_thread(prefs.kernel_notes)
                    _say(slot, "Kernel facts under each answer: " + ("on" if on else "off")
                         + " — /facts on shows the kernel's own line of what it saw; the check runs either way.")
                return "continue"
            if res.action == "jobs":
                _say(slot, await _jobs_text(slot))
                return "continue"
            if res.action == "job":
                await _show_job(slot, res.arg)
                return "continue"
            if res.action == "background":
                await _to_background(slot)
                return "continue"
            if res.action == "checkpoints":
                shadow = _resources_for(slot.workspace).get("shadow")
                if shadow is None:
                    _say(slot, "Reversibility is off (git unavailable).")
                else:
                    _say(slot, await asyncio.to_thread(shadow.describe))
                return "continue"
            if res.action == "rollback":
                shadow = _resources_for(slot.workspace).get("shadow")
                if shadow is None:
                    _say(slot, "Reversibility is off (git unavailable).")
                elif not res.arg:
                    _say(slot, "Usage: /rollback <id|cp-N|N>  (see /checkpoints)")
                else:
                    _r = await asyncio.to_thread(shadow.rollback, res.arg)
                    _say(slot, str(_r.get("content", "")))
                return "continue"
            if res.action == "notify":
                from webbee import remote as _remote
                sid = getattr(slot.agent, "session_id", "")
                if not sid:
                    _say(slot, "Start a coding turn first, then /notify to route it.")
                    return "continue"
                try:
                    if res.arg in ("tg", "panel", "both", "off"):
                        st = await _remote.set_remote(cfg, token_provider, sid, res.arg)
                    elif res.arg:
                        _say(slot, "Usage: /notify [tg|panel|both|off]")
                        return "continue"
                    else:
                        st = await _remote.get_remote(cfg, token_provider, sid)
                    _say(slot, _remote.describe(st))
                except Exception as e:
                    _say(slot, f"Remote control unavailable: {type(e).__name__}")
                return "continue"
            if res.action == "new_tab":
                # `_open_new_tab` (shared with the tab bar's + chip, W4c Part
                # B item 5) resolves the SAME "no path -> clone whatever's
                # active" / "a given path is process-cwd-relative" contract
                # this action always had. Always `first=False` (map §6
                # replay landmine): only the process's very first session
                # slot ever gets the welcome banner + thread replay.
                await _open_new_tab(res.arg)
                return "continue"
            if res.action == "tab_switch":
                try:
                    idx = int(res.arg)
                except (TypeError, ValueError):
                    idx = -1
                if idx < 0 or idx >= len(slots.slots):
                    _say(slot, f"No such tab '{res.arg}'. /tabs lists the open ones.")
                    return "continue"
                ui_hooks.get("switch", slots.switch)(idx)
                return "continue"
            if res.action == "tab_close":
                # Share the EXACT close flow the dock's Ctrl-W/✕ use
                # (`ui_hooks["close"]` == tui's `_close_flow`) when a dock is
                # actually running; the fallback (headless/no-dock) calls
                # webbee.slots.close_active directly with the SAME
                # `_cancel_slot` -- no UI to invalidate, but identical
                # Home-guard/cancel/note semantics either way.
                close_fn = ui_hooks.get("close")
                closed = close_fn() if close_fn is not None else close_active(slots, _cancel_slot)
                if not closed:
                    # Guarded by SlotManager.close's own idx<=0 invariant --
                    # the dock's Home tab, or (fallback loop) the only slot
                    # there is, since it always sits at index 0 too.
                    _say(slot, "Nothing to close.")
                return "continue"
            if res.action == "tabs_list":
                # FIX4: works fully on Home (a global/tab action, never
                # gated) -- unconditional _say instead of the old
                # `if _sink is not None:` guard, which silently swallowed
                # the listing instead of showing it.
                # W4b T5 item 5: the tab BAR stays clean (no slot_id there,
                # ever) -- this verbose /tabs note is the one place a tab's
                # own short slot_id shows, so it's discoverable without
                # cluttering the always-visible bar.
                lines = [f"{'●' if i == slots.active_idx else '○'}{i} {s.label} {s.status_glyph()}"
                         f"{' ·s' + s.slot_id if getattr(s, 'slot_id', '') else ''}"
                         for i, s in enumerate(slots.slots)]
                _say(slot, "Open tabs:\n" + "\n".join(lines))
                return "continue"
            if res.action == "rename":
                # W4c T3: a manual rename ALWAYS wins -- `label_pinned = True`
                # locks the title against the one-shot auto-label in
                # `_run_turn_on` (and against any future /rename overwriting
                # THIS one accidentally). Gated by _HOME_GATED_ACTIONS (Home
                # has no title of its own to rename), so `slot` here is
                # always a real session slot.
                name = sanitize_label(res.arg) if res.arg else ""
                if not name:
                    _say(slot, "Usage: /rename <name>")
                else:
                    slot.label = name
                    slot.label_pinned = True
                    _say(slot, f"tab renamed → {name}")
                return "continue"
            if res.action == "queue_clear":
                # dispatch built the message (with the drop count) from the
                # ctx snapshot; here we drop the live deque — the toolbar
                # count follows on the sink's redraw below. (Home never
                # reaches here -- "queue_clear" is in _HOME_GATED_ACTIONS.)
                slot.pending.clear()
            if res.action in ("queue_drop", "queue_edit"):
                # 0.3.37 keyboard queue management. dispatch already validated
                # the number against the SAME snapshot, but re-check here: the
                # running turn can drain an item between the command and this
                # line, and a stale index must never delete the wrong message.
                idx = int(res.arg) - 1
                if not (0 <= idx < len(slot.pending)):
                    _say(slot, "that queued item just ran — nothing removed.")
                    return "continue"
                if res.action == "queue_drop":
                    from webbee.queue_panel import drop_item as _drop_item
                    item = _drop_item(slot.pending, idx)
                    _say(slot, f"removed from queue: {item}")
                else:
                    # edit = move it OUT of the queue and INTO the input, so it
                    # can never both sit in the queue AND still fire (the exact
                    # bug ↑ had). Reuses the dock's own `_pull_at` -- the SAME
                    # code the panel's click-to-edit runs -- so the live buffer
                    # is filled correctly and `pulled` carries the steer_iid
                    # for dedup. No dock (headless/tests) = honest no-op note.
                    pull_fn = ui_hooks.get("pull_queued")
                    if pull_fn is None:
                        _say(slot, "editing a queued item needs the interactive dock.")
                        return "continue"
                    pull_fn(idx)
                    _say(slot, "queued item moved into the input — edit it and press Enter.")
                return "continue"
            if res.action == "attach":
                # terminal-file-attach-by-path-v1: attach a local file (or a
                # space-separated list / glob) WITHOUT needing it on the
                # clipboard first. Reuses the EXACT upload door _on_paste
                # already uses (file-reader::receive_files, base64) -- same
                # size/type behavior, same honest degrade on failure. Each
                # attach drops its own "📎 name (file_id=...)" ref into the
                # LIVE input via ui_hooks["insert_text"] (dock) or is simply
                # reported back (no-dock fallback loop -- can't touch a
                # buffer that doesn't exist there).
                if not res.arg:
                    _say(slot, "Usage: /attach <path> [more paths...] (globs ok)")
                    return "continue"
                paths: list = []
                for token in res.arg.split():
                    matches = _glob.glob(os.path.expanduser(token))
                    paths.extend(matches if matches else [token])
                if not paths:
                    _say(slot, f"no file matches: {res.arg}")
                    return "continue"
                insert_fn = ui_hooks.get("insert_text")
                refs, failed = [], []
                for p in paths:
                    ap = p if os.path.isabs(p) else os.path.join(slot.workspace, p)
                    if not os.path.isfile(ap):
                        failed.append(p)
                        continue
                    try:
                        with open(ap, "rb") as f:
                            data = f.read()
                    except Exception:
                        failed.append(p)
                        continue
                    name = os.path.basename(ap)
                    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
                    try:
                        import base64
                        from imperal_mcp.client import ImperalClient
                        client = ImperalClient(cfg, token_provider)
                        b64 = base64.b64encode(data).decode("ascii")
                        resp = await client.run_tool(
                            "file-reader", "receive_files",
                            {"files": [{"name": name, "mime_type": mime,
                                        "data_base64": b64}]})
                        fid = _extract_file_id(resp)
                        if fid:
                            refs.append(f"📎 {name} (file_id={fid})")
                        else:
                            failed.append(p)
                    except Exception:
                        failed.append(p)
                if refs:
                    joined = " ".join(refs)
                    if insert_fn is not None:
                        insert_fn(joined)
                    else:
                        _say(slot, f"attached (paste into your next message): {joined}")
                if failed:
                    _say(slot, f"could not attach: {', '.join(failed)}")
                elif refs:
                    _say(slot, f"attached {len(refs)} file(s).")
                return "continue"
            if res.action == "clear":
                # FIX4: works fully on Home too -- clears Home's OWN pane
                # (there are no session counters to reset there, so only the
                # sink branch resets them, exactly like before this fix).
                if _sink is not None:
                    _sink.clear()
                else:
                    slot.pane.console.clear()
                _say(slot, res.message)
                return "continue"
            if res.action == "mode" and res.new_mode:
                # Home never reaches here -- "mode" is in _HOME_GATED_ACTIONS,
                # so Home's own slot.mode is never mutated by a remote /mode.
                set_slot_mode(slot, res.new_mode)
            if res.action == "model_tier" and res.new_tier:
                set_slot_tier(slot, res.new_tier)
                # webbee-code-tier-shimmer-v1: /model <tier> gets the exact
                # same brief animated-glow window Ctrl+B's cycle already
                # arms, so the toolbar visibly celebrates the change no
                # matter which of the two ways the user picked it.
                pane = getattr(slot, "pane", None)
                arm_glow = getattr(pane, "arm_tier_glow", None) if pane is not None else None
                if arm_glow is not None:
                    arm_glow()
            if res.action == "room":
                from webbee.rooms import ROOM_ROLES, role_label
                raw_arg = (res.arg or "").strip()
                if not raw_arg:
                    open_room_fn = ui_hooks.get("open_room")
                    if callable(open_room_fn):
                        open_room_fn()
                        return "continue"
                    st = await _room_refresh_slot(slot)
                    _say(slot, _format_room_status_text(st))
                    return "continue"
                rparts = raw_arg.split(None, 2)
                sub = rparts[0].lower()
                if sub in ("list", "status"):
                    st = await _room_refresh_slot(slot)
                    _say(slot, _format_room_status_text(st))
                elif sub == "open":
                    if len(rparts) < 2 or not rparts[1].strip():
                        _say(slot, "Usage: /room open <name> [goal]")
                    else:
                        r_name = rparts[1].strip()
                        r_goal = rparts[2].strip() if len(rparts) > 2 else ""
                        await _room_open_slot(slot, r_name, r_goal)
                elif sub == "join":
                    jparts = raw_arg.split()
                    if len(jparts) < 3 or jparts[2].lower() not in ROOM_ROLES:
                        roles_txt = "|".join(ROOM_ROLES)
                        _say(slot, f"Usage: /room join <room> <{roles_txt}>")
                    else:
                        await _room_join_slot(slot, jparts[1], jparts[2].lower())
                elif sub == "leave":
                    lparts = raw_arg.split()
                    if len(lparts) < 2:
                        _say(slot, "Usage: /room leave <room>")
                    else:
                        await _room_leave_slot(slot, lparts[1])
                else:
                    _say(slot, "Usage: /room [open <name> [goal]|join <room> <role>|leave <room>|list]")
                return "continue"
            if res.action == "takeover":
                await _takeover_turn_on(slot)
                return "continue"
            if res.message:
                _say(slot, res.message)
            return "continue"

        if getattr(slot.agent, "superseded", False):
            _say(slot, "⏸ this conversation is paused because another Webbee window took over — "
                       "run /takeover (or Ctrl+R) to reclaim it, or Ctrl+T to open a new tab")
            return "continue"

        # A task for the agent. A drained type-ahead line minted for a
        # failed mid-turn inject still carries its steer_iid (tui.QueuedLine)
        # -- thread it so the kernel's dedup ring drops the twin if the
        # inject actually landed server-side (a plain typed line has none).
        slot.sink._active_mode = slot.mode
        slot.sink.user_echo(line)
        await _run_turn(slot, line, steer_iid=getattr(line, "iid", ""))
        return "continue"

    async def _run_turn_on(slot: SessionSlot, line: str, surface: str = "", steer_iid: str = "",
                           on_accepted=None, origin: str = "") -> None:
        """ONE agent turn against an EXPLICIT slot (Task 7 split -- was:
        always `slots.active()` internally, which broke a steer submit that
        deliberately targets a DIFFERENT slot than whatever's on screen --
        W4b T5's `_steer_submit_on` is the poller's own caller now, each
        bound to its OWN slot). `_run_turn` below is the thin active()-
        resolving wrapper every typed-line call site keeps using unchanged.

        W4c T3 (self-naming tabs): every call here is a genuine task line
        (never a slash command -- `_handle` handles those itself and returns
        before reaching this function), so the FIRST one a not-yet-labeled
        slot ever runs doubles as the browser-tab-title moment -- `label_
        pinned` is the ONE flag guarding this (see its own field comment on
        SessionSlot): still False means neither a manual `/rename` nor an
        earlier auto-label has claimed this slot's title yet. `auto_label`
        returning "" (blank/pure-noise text) leaves today's default label
        untouched rather than blanking it."""
        if not slot.label_pinned:
            label = auto_label(line)
            if label:
                slot.label = label
                slot.label_pinned = True
        _sink = slot.sink
        _sink._active_mode = slot.mode
        _tier = getattr(slot.agent, "model_tier", "") or ""
        if _tier:
            _sink._active_tier = str(_tier)
        _sink.begin_turn()
        kw = {"surface": surface} if surface else {}
        if steer_iid:
            kw["steer_iid"] = steer_iid
        if on_accepted is not None:
            kw["on_accepted"] = on_accepted     # inbox schema I v1: the poller acks once the kernel took the turn
        if origin:
            kw["origin"] = origin               # G4: who put the item (the gateway checks it against its record)
        try:
            text = await slot.agent.run(line, _sink, marathon=not once,
                                   goal=(line if not once else ""), **kw)
        except (KeyboardInterrupt, asyncio.CancelledError):
            _sink.abort()
            _sink.note("Interrupted.")
            _sink.end_turn("")   # clear busy (poller starvation guard)
            return
        except Exception as e:  # network/auth/etc — never crash the REPL
            # W1 task 6: flag the sink so the dock's drain rule HOLDS the
            # type-ahead queue instead of burning one queued line into this
            # failing turn (getattr-guarded — minimal sinks in tests/headless
            # callers may not implement it).
            _mark = getattr(_sink, "mark_turn_failed", None)
            if _mark is not None:
                _mark()
            if type(e).__name__ in ("StreamAuthError", "NotLoggedInError"):
                _emit_error_or_note(
                    _sink,
                    "Session expired or access revoked — run /login to sign in again.",
                    severity="error",
                    source="auth",
                )
            else:
                _emit_error_or_note(
                    _sink,
                    f"{type(e).__name__}: {e}",
                    severity="error",
                    fallback=f"Error: {type(e).__name__}: {e}",
                )
            _sink.end_turn("")   # clear busy: a stuck 'working' also starves the idle-steer poller
            if slot.pending:
                _emit_error_or_note(
                    _sink,
                    f"queue held: {len(slot.pending)} queued message(s) wait "
                    "— ↑ pulls the next into the input, /queue clear drops them",
                    severity="warning",
                    glyph_key="pause",
                    fallback=f"⏸ queue held: {len(slot.pending)} queued message(s) wait "
                             "— ↑ pulls the next into the input, /queue clear drops them",
                )
            return
        _sink.end_turn(text)

    async def _slot_session_id(slot: SessionSlot) -> str:
        """The session id of a slot: the one its turns got from the gateway, else the one they will get (derived
        the way the idle poll derives it) -- a job of the session is found before its first turn here too."""
        sid = getattr(slot.agent, "session_id", "") or ""
        if sid:
            return sid
        from webbee.steer import derive_session_id
        try:
            return await derive_session_id(cfg, token_provider, slot.workspace,
                                           slot_id=slot.slot_id)
        except Exception:
            return ""

    async def _jobs_text(slot: SessionSlot) -> str:
        """`/jobs`: the session's jobs on this machine, each read now."""
        from webbee import jobs
        if not jobs.supported():
            return "Background jobs are not available on this system."
        sid = await _slot_session_id(slot)
        mine = await asyncio.to_thread(jobs.mine, sid) if sid else []
        if not mine:
            return ("No background jobs in this session. Ctrl+Z (or /bg) sends the command Webbee is waiting for "
                    "to the background; she can start one herself too.")
        rows = []
        for job in mine:
            got = await asyncio.to_thread(jobs.state_of, sid, job["n"])
            rows.append("  " + jobs.line_of(job, got))
        return "Background jobs:\n" + "\n".join(rows) + "\n  /job N shows a job's output · /job N cancel ends it"

    async def _job_text(slot: SessionSlot, arg: str) -> str:
        """`/job N [cancel]`: one job's state and the end of its output, read now -- or its end."""
        from webbee import jobs
        if not jobs.supported():
            return "Background jobs are not available on this system."
        parts = arg.split()
        sid = await _slot_session_id(slot)
        job = await asyncio.to_thread(jobs.find, sid, parts[0]) if sid and parts else None
        if job is None:
            return f"No job {parts[0] if parts else ''} in this session (see /jobs)."
        if len(parts) > 1 and parts[1] == "cancel":
            sent, said = await asyncio.to_thread(jobs.cancel, sid, job["n"])
            return (f"{job['id']}: told to end -- Webbee is told when it has ended." if sent
                    else f"{job['id']} was not ended: it is not running (see /job {job['n']}).")
        if len(parts) > 1:
            return f"Usage: /job {job['n']}  or  /job {job['n']} cancel"
        got = await asyncio.to_thread(jobs.state_of, sid, job["n"])
        tail = (await asyncio.to_thread(jobs.log_tail, job["path"])).rstrip()
        return (jobs.line_of(job, got) + "\n" + (tail if tail else "(no output yet)")
                + f"\nlog: {job['path']}/log")

    async def _show_job(slot: SessionSlot, arg: str) -> None:
        """`/job N [cancel]`: render a job's status/duration/output as a unified
        card (folding long logs), or run `/job N cancel` / usage notes."""
        from webbee import jobs
        from webbee.blocks import format_duration
        if not jobs.supported():
            _say(slot, "Background jobs are not available on this system.")
            return
        parts = arg.split()
        sid = await _slot_session_id(slot)
        job = await asyncio.to_thread(jobs.find, sid, parts[0]) if sid and parts else None
        if job is None:
            _say(slot, f"No job {parts[0] if parts else ''} in this session (see /jobs).")
            return
        if len(parts) > 1 and parts[1] == "cancel":
            sent, _said = await asyncio.to_thread(jobs.cancel, sid, job["n"])
            if sent:
                _wake = getattr(slot, "_jobs_wake", None)
                if _wake is not None:
                    _wake.set()
                _say_job(slot, job_id=job["id"], title=job.get("title") or job.get("command") or "",
                         status="cancelling",
                         body="Sent stop signal - Webbee will be notified once it ends.",
                         footer=f"log: {job['path']}/log")
            else:
                _say(slot, f"{job['id']} was not ended: it is not running (see /job {job['n']}).")
            return
        if len(parts) > 1:
            _say(slot, f"Usage: /job {job['n']}  or  /job {job['n']} cancel")
            return
        got = await asyncio.to_thread(jobs.state_of, sid, job["n"])
        tail = (await asyncio.to_thread(jobs.log_tail, job["path"])).rstrip()
        state = str(got.get("state") or "unknown")
        code = got.get("exit_code")
        status = f"{state} (exit {code})" if code is not None and state in ("done", "failed") else state
        started = float(job.get("started") or 0.0)
        end_ts = float(job.get("reported_at") or 0.0) if state != "running" else 0.0
        dur = format_duration((end_ts or time.time()) - started) if started > 0 else ""
        _say_job(
            slot,
            job_id=job["id"],
            title=job.get("title") or job.get("command") or "",
            status=status,
            duration=dur,
            body=tail,
            footer=f"log: {job['path']}/log",
        )

    async def _to_background(slot: SessionSlot) -> None:
        """Ctrl+Z / `/bg`: what this tab's turn is waiting for goes to the background."""
        fn = getattr(slot.agent, "background_running", None)
        said = (await fn()) if fn is not None else []
        if not said:
            _say(slot, "⚙ Nothing is running in front: there is no command to send to the background.")
            return
        for line in said:
            _say_job(slot, line)
        _wake = getattr(slot, "_jobs_wake", None)
        if _wake is not None:
            _wake.set()

    def _waited_s(slot: SessionSlot) -> float:
        """How long the oldest command this tab's turn waits for has run; 0 when it waits for none."""
        executor = getattr(slot.agent, "_executor", None)
        held = executor.held_running() if executor is not None and hasattr(executor, "held_running") else []
        return max(0.0, time.time() - held[0].started) if held else 0.0

    job_keys = {
        "waited_s": _waited_s,
        "background": lambda slot: asyncio.ensure_future(_to_background(slot)),
        "jobs": lambda slot: asyncio.ensure_future(_handle("/jobs", slot)),
        "open": lambda slot, n: asyncio.ensure_future(_handle(f"/job {int(n)}", slot)),
        "end": lambda slot, n: asyncio.ensure_future(_handle(f"/job {int(n)} cancel", slot)),
    }

    def _show_jobs(slot: SessionSlot, rows: list) -> None:
        """The watch's newest look at the slot's jobs goes to the background strip; the screen is redrawn when
        what the strip shows changed (a job began, ended, or left it)."""
        seen = [(r.get("n"), r.get("state")) for r in slot.jobs_rows]
        slot.jobs_rows = list(rows)
        if seen != [(r.get("n"), r.get("state")) for r in rows]:
            try:
                from prompt_toolkit.application import get_app_or_none
                app = get_app_or_none()
                if app is not None:
                    app.invalidate()
            except Exception:
                pass

    def _spawn_slot_jobwatch(slot: SessionSlot) -> None:
        """One watch per session slot over its jobs on this machine (webbee.jobwatch): it tells the kernel what
        each job's poll line prints, and shows the job's unified card when the kernel took its end. In `slot.bg_tasks`,
        so the slot's own teardown cancels it."""
        from webbee import jobwatch
        from webbee.blocks import format_duration
        if not hasattr(slot.agent, "report_job"):
            return

        def _on_job_event(ev: dict) -> None:
            state = str(ev.get("state") or "done")
            code = ev.get("exit_code")
            status = f"{state} (exit {code})" if code is not None and state in ("done", "failed") else state
            dur = format_duration(ev.get("duration_s") or 0.0)
            _say_job(
                slot,
                job_id=str(ev.get("job_id") or "job"),
                title=str(ev.get("title") or ev.get("command") or ""),
                status=status,
                duration=dur,
                body=str(ev.get("tail") or "").rstrip(),
                footer=f"log: {ev['log']}" if ev.get("log") else "",
                raw_copy=str(ev.get("tail") or ev.get("line") or "").rstrip(),
            )

        wake = asyncio.Event()
        setattr(slot, "_jobs_wake", wake)
        slot.bg_tasks.append(asyncio.ensure_future(jobwatch.watch(
            session_id=lambda: _slot_session_id(slot),
            post=lambda sid, n, out: slot.agent.report_job(sid, n, out),
            on_event=_on_job_event,
            on_count=lambda n: setattr(slot, "jobs_running", int(n)),
            on_rows=lambda rows: _show_jobs(slot, rows),
            wake=wake)))

    async def _run_turn(slot: SessionSlot, line: str, surface: str = "", steer_iid: str = "") -> None:
        """ONE agent turn -- the typed-line path (FIX1: slot-explicit
        end-to-end, was: resolved `slots.active()` internally, map §1's
        original design). The caller (`_handle`, `_home_input`) always hands
        the slot the line actually belongs to, pinned at the moment the turn
        started -- never whatever tab happens to be active when this
        coroutine's body actually runs. `_steer_submit_on` below bypasses
        this entirely and calls `_run_turn_on` directly against a specific
        poller's OWN bound slot (W4b T5 -- every session slot has its own
        poller now, so there's no more Home-routing ambiguity to resolve)."""
        await _run_turn_on(slot, line, surface=surface, steer_iid=steer_iid)

    async def _steer_submit_on(slot: SessionSlot, text: str, surface: str,
                               steer_iid: str = "", on_accepted=None, origin: str = "") -> None:
        """webbee.steer hands a drained remote instruction here: render it as
        the remote user's own line, then run it as a normal turn (carrying the
        item's dedup iid so the kernel can drop an at-least-once twin). W4b
        T5: `slot` is EXPLICIT now -- each per-slot poller (`_spawn_slot_
        poller`) closes over its OWN slot, so there's no more "which session
        slot should this remote instruction land in" question to answer
        (was: `_steer_target(slots)`'s active-or-first-session guess, needed
        only because one process-wide poller had to pick SOME slot)."""
        _show_remote_line(slot.sink, surface, text, steer_iid)
        coro = _run_turn_on(slot, text, surface=surface, steer_iid=steer_iid,
                            on_accepted=on_accepted, origin=origin)
        start_attach_in = ui_hooks.get("start_attach_in")
        if start_attach_in is not None:
            await start_attach_in(slot, coro)
        else:
            await coro

    def _late_answer_on(slot: SessionSlot, item: dict) -> None:
        """K2 (late_final): the kernel's late answer of an earlier turn, taken from the idle inbox. Drawn as that
        turn's correction in this slot's feed -- never run as a task (steer.py acks it)."""
        hook = getattr(slot.sink, "late_answer", None)
        if callable(hook):
            hook(item)

    async def _attach_turn_on(slot: SessionSlot, attach_info: dict) -> None:
        """poll_idle_steer's `attach_turn` seam (attach-on-poll, URGENT
        live-user-pain fix): a kernel-side marathon turn woken by a panel/
        Telegram message dispatched a local tool_request/confirm_request
        while THIS terminal sat idle-but-online -- nothing attached the
        stream, so the dispatch just burned tool_wait (5-65min) before the
        kernel parked it "unresponsive". `attach_info` is the gateway's
        {task_id, last_id, kind} (GET /pending-steer's additive `attach`
        field); `slot.agent.attach()` opens the SSE with NO start POST at
        all -- doing so alone fires client_connected server-side, which is
        what makes the kernel re-dispatch the pending request. `marathon=not
        once` sets only the window's end rule; the session id is the same for
        every slot shape (the gateway mints only marathon- ids).

        Runs through the SAME slot-explicit start seam `_home_input` uses
        (`ui_hooks["start_attach_in"]`, tui's own `_start_attach_in`) so
        `slot.turn["task"]` is genuinely set under a dock -- Esc/Ctrl-C can
        cancel it locally exactly like a typed turn, and begin_turn/
        end_turn/busy-gate/queue-drain semantics are identical to any other
        turn (mirrors `_run_turn_on`'s own shape). The fallback loop (no
        dock, no ui_hooks entry) just awaits the coroutine directly -- no
        Esc/Ctrl-C key handling exists there to satisfy. Either way this
        BLOCKS for the whole turn: poll_idle_steer's `attach_turn` contract
        requires pausing polling for its duration, same discipline as
        `submit`/`_steer_submit_on` above."""
        async def _drive() -> None:
            _sink = slot.sink
            _sink._active_mode = slot.mode
            _tier = getattr(slot.agent, "model_tier", "") or ""
            if _tier:
                _sink._active_tier = str(_tier)
            _sink.begin_turn()
            _note = getattr(_sink, "note", None)
            kind = str(attach_info.get("kind") or "").strip().lower()
            reason = str(attach_info.get("reason") or "").strip().lower()
            if _note is not None:
                if kind == "wake":
                    if reason == "agent_message":
                        _note("⚡ waking — a message from another agent arrived on this session")
                    else:
                        _note("⚡ waking — a background event woke this session")
                else:
                    _note("⚡ attaching — a running task on this session needs this terminal")
            task_id = str(attach_info.get("task_id") or "")
            raw_last_id = str(attach_info.get("last_id") or "").strip()
            if raw_last_id:
                start_id = raw_last_id
            elif kind == "wake":
                start_id = str(getattr(slot.agent, "last_stream_id", "") or "").strip() or "0-0"
            else:
                start_id = "0-0"
            try:
                text = await slot.agent.attach(_sink, task_id=task_id, start_id=start_id,
                                               marathon=not once)
            except (KeyboardInterrupt, asyncio.CancelledError):
                _sink.abort()
                _emit_error_or_note(_sink, "Interrupted.", severity="warning", glyph_key="pause")
                _sink.end_turn("")   # clear busy (poller starvation guard)
                return
            except Exception as e:  # network/auth/etc — never crash the poller
                _mark = getattr(_sink, "mark_turn_failed", None)
                if _mark is not None:
                    _mark()
                if type(e).__name__ in ("StreamAuthError", "NotLoggedInError"):
                    _emit_error_or_note(
                        _sink,
                        "Session expired or access revoked — run /login to sign in again.",
                        severity="error",
                        source="auth",
                    )
                else:
                    _emit_error_or_note(
                        _sink,
                        f"{type(e).__name__}: {e}",
                        severity="error",
                        fallback=f"Error: {type(e).__name__}: {e}",
                    )
                _sink.end_turn("")
                if slot.pending:
                    _emit_error_or_note(
                        _sink,
                        f"queue held: {len(slot.pending)} queued message(s) wait "
                        "— ↑ pulls the next into the input, /queue clear drops them",
                        severity="warning",
                        glyph_key="pause",
                        fallback=f"⏸ queue held: {len(slot.pending)} queued message(s) wait "
                                 "— ↑ pulls the next into the input, /queue clear drops them",
                    )
                return
            _sink.end_turn(text)

        coro = _drive()
        start_attach_in = ui_hooks.get("start_attach_in")
        if start_attach_in is not None:
            await start_attach_in(slot, coro)
        else:
            await coro

    async def _takeover_turn_on(slot: SessionSlot) -> None:
        """Explicit user-requested takeover (`/takeover` or Ctrl+R): reclaims
        sole-executor control of `slot`'s conversation via the gateway lease,
        causing any other window still streaming that session to receive
        `superseded` and pause cleanly."""
        if slot.agent is None:
            _say(slot, _HOME_GATE_NOTE)
            return
        sid = str(getattr(slot.agent, "session_id", "") or "").strip()
        if not sid:
            _say(slot, "nothing to take over in this tab yet — send a task or open a new tab")
            return
        takeover_fn = getattr(slot.agent, "takeover", None)
        if not callable(takeover_fn):
            _say(slot, "takeover is not supported by this session")
            return

        async def _drive() -> None:
            _sink = slot.sink
            _sink._active_mode = slot.mode
            _tier = getattr(slot.agent, "model_tier", "") or ""
            if _tier:
                _sink._active_tier = str(_tier)
            _sink.begin_turn()
            _note = getattr(_sink, "note", None)
            if _note is not None:
                _note("⚡ reclaiming control of this conversation...")
            try:
                text = await takeover_fn(_sink, session_id=sid, marathon=not once)
            except (KeyboardInterrupt, asyncio.CancelledError):
                _sink.abort()
                _emit_error_or_note(_sink, "Interrupted.", severity="warning", glyph_key="pause")
                _sink.end_turn("")
                return
            except Exception as e:
                _mark = getattr(_sink, "mark_turn_failed", None)
                if _mark is not None:
                    _mark()
                if type(e).__name__ in ("StreamAuthError", "NotLoggedInError"):
                    _emit_error_or_note(
                        _sink,
                        "Session expired or access revoked — run /login to sign in again.",
                        severity="error",
                        source="auth",
                    )
                else:
                    _emit_error_or_note(
                        _sink,
                        f"{type(e).__name__}: {e}",
                        severity="error",
                        fallback=f"Error: {type(e).__name__}: {e}",
                    )
                _sink.end_turn("")
                return
            _sink.end_turn(text)

        coro = _drive()
        start_attach_in = ui_hooks.get("start_attach_in")
        if start_attach_in is not None:
            await start_attach_in(slot, coro)
        else:
            await coro

    async def _stop_active_turn() -> None:
        """tui.run_session's `stop_turn` leg (Esc/Ctrl-C) -- resolves the
        ACTIVE slot's agent AT CALL TIME (W4a Task 3: the injected callable
        itself stays fixed for the whole dock lifetime; only what it reads
        is slot-aware). A Home slot has no agent -- a no-op, matching
        _busy_live's is_busy=False default there (nothing to stop)."""
        agent = slots.active().agent
        if agent is not None:
            await agent.stop()

    def _invalidate_dock() -> None:
        """Ask the dock to redraw (0.3.37 live-session indicator). Fail-soft:
        before the Application exists -- or in the headless fallback loop that
        has no dock at all -- there is simply nothing to invalidate, and a
        background poller must never die over a missing UI."""
        try:
            from prompt_toolkit.application.current import get_app_or_none
            app = get_app_or_none()
            if app is not None:
                app.invalidate()
        except Exception:
            pass

    def _cancel_background() -> None:
        # Task 7: the actual walk moved to the module-level, directly-tested
        # `_cancel_all_background` (every slot's bg_tasks, .done()-guarded --
        # W4b T5 folded the steer poller(s) into that same per-slot list, so
        # there's no separate global steer_task to pass anymore -- + every
        # WorkspaceResources bundle's watcher_task via the PUBLIC
        # `resources.bundles()`, never `_by_root` poked directly).
        _cancel_all_background(None, slots, resources)

    def _format_room_status_text(st) -> str:
        from webbee.rooms import role_label
        if getattr(st, "available", None) is False:
            err = f" ({st.error})" if getattr(st, "error", "") else ""
            return f"Tandem rooms unavailable{err}."
        lines = []
        if st.in_rooms:
            joined = ", ".join(
                f"{r.get('name') or r.get('room')} ({role_label(str(r.get('role') or ''))})"
                for r in st.in_rooms
            )
            lines.append(f"In tandem: {joined}")
        else:
            lines.append("Not in a tandem room.")
        if st.rooms:
            avail = ", ".join(f"{r.get('name') or r.get('id')} [{r.get('id')}]" for r in st.rooms)
            lines.append(f"Rooms: {avail}")
        else:
            lines.append("No rooms yet.")
        lines.append("Usage: /room [open <name> [goal]|join <room> <role>|leave <room>]")
        return "\n".join(lines)

    async def _room_refresh_slot(slot: SessionSlot):
        from webbee.rooms import RoomState, refresh_room_state
        if getattr(slot, "room_state", None) is None:
            slot.room_state = RoomState()
        sid = await _slot_session_id(slot)
        st = await refresh_room_state(cfg, token_provider, sid, slot.room_state, client=shared_client)
        _invalidate_dock()
        return st

    async def _room_open_slot(slot: SessionSlot, name: str, goal: str = "") -> None:
        from webbee.rooms import RoomError, RoomState, act_room_with_retry, sanitize_room_id
        if getattr(slot, "room_state", None) is None:
            slot.room_state = RoomState()
        rid = sanitize_room_id(name)
        if not rid:
            _say(slot, "Invalid room name (use letters, digits, hyphens).")
            return
        if slot.room_state.available is not True:
            await _room_refresh_slot(slot)
        if slot.room_state.available is False:
            _say(slot, f"Rooms unavailable: {slot.room_state.error or 'gateway unreachable'}")
            return
        try:
            await act_room_with_retry(
                cfg, token_provider, op="open", room=rid,
                version=int(slot.room_state.version or 0),
                name=name.strip(), goal=(goal.strip() or None),
                client=shared_client,
            )
            await _room_refresh_slot(slot)
            _say(slot, f"room opened: {name.strip()} ({rid})")
        except RoomError as exc:
            if exc.status_code in (0, 502, 503, 504):
                slot.room_state.available = False
            slot.room_state.error = str(exc)
            _say(slot, f"Room error: {exc}")
            _invalidate_dock()

    async def _room_join_slot(slot: SessionSlot, room_id: str, role: str) -> None:
        from webbee.rooms import ROOM_ROLES, RoomError, RoomState, act_room_with_retry, resolve_room_id, role_label
        if role not in ROOM_ROLES:
            _say(slot, f"Unknown role '{role}'. Available: {', '.join(ROOM_ROLES)}")
            return
        if getattr(slot, "room_state", None) is None:
            slot.room_state = RoomState()
        if slot.room_state.available is not True:
            await _room_refresh_slot(slot)
        if slot.room_state.available is False:
            _say(slot, f"Rooms unavailable: {slot.room_state.error or 'gateway unreachable'}")
            return
        target_room = resolve_room_id(slot.room_state.rooms, room_id)
        sid = await _slot_session_id(slot)
        if not sid:
            _say(slot, "Room error: session id unavailable.")
            return
        try:
            await act_room_with_retry(
                cfg, token_provider, op="join", room=target_room,
                version=int(slot.room_state.version or 0),
                session=sid, role=role, client=shared_client,
            )
            await _room_refresh_slot(slot)
            _say(slot, f"room → {target_room} · {role_label(role)}")
        except RoomError as exc:
            if exc.status_code in (0, 502, 503, 504):
                slot.room_state.available = False
            slot.room_state.error = str(exc)
            _say(slot, f"Room error: {exc}")
            _invalidate_dock()

    async def _room_leave_slot(slot: SessionSlot, room_id: str) -> None:
        from webbee.rooms import RoomError, RoomState, act_room_with_retry, resolve_room_id
        if getattr(slot, "room_state", None) is None:
            slot.room_state = RoomState()
        if slot.room_state.available is not True:
            await _room_refresh_slot(slot)
        if slot.room_state.available is False:
            _say(slot, f"Rooms unavailable: {slot.room_state.error or 'gateway unreachable'}")
            return
        target_room = resolve_room_id(slot.room_state.rooms, room_id)
        sid = await _slot_session_id(slot)
        if not sid:
            _say(slot, "Room error: session id unavailable.")
            return
        try:
            await act_room_with_retry(
                cfg, token_provider, op="leave", room=target_room,
                version=int(slot.room_state.version or 0),
                session=sid, client=shared_client,
            )
            await _room_refresh_slot(slot)
            _say(slot, f"left room {target_room}")
        except RoomError as exc:
            if exc.status_code in (0, 502, 503, 504):
                slot.room_state.available = False
            slot.room_state.error = str(exc)
            _say(slot, f"Room error: {exc}")
            _invalidate_dock()

    def _schedule_room_task(slot: SessionSlot, coro) -> None:
        task = asyncio.ensure_future(coro)
        slot.bg_tasks.append(task)
        task.add_done_callback(lambda t: slot.bg_tasks.remove(t) if t in slot.bg_tasks else None)

    def _spawn_slot_poller(slot: SessionSlot) -> None:
        """W4b T5: EVERY session slot gets its OWN idle-steer poller against
        ITS OWN gateway session id -- the gateway now keys pending_steer per
        session (T2), so N tabs are genuinely independent remote-steerable
        sessions instead of one process-wide poller chasing whichever tab
        happened to be active (W4a's model, which starved every OTHER tab).
        Targets THIS slot exclusively, never `slots.active()`, never a
        shared `first_session_slot`: `is_busy`/`mode_getter` read its OWN
        sink/turn/mode, `live_session_id` its OWN agent, `submit` renders the
        remote line into its OWN pane and runs the turn through
        `_run_turn_on(slot, ...)`, and `attach_turn` (attach-on-poll) runs
        `_attach_turn_on(slot, ...)` against this SAME slot when the
        gateway's drain reports an unanswered request already dispatched on
        this session. Staggered (item 3): each poller's FIRST
        tick carries a small incrementing offset (0, 1, 2, 0, 1, 2... seconds
        -- `poll_idle_steer`'s own `initial_delay`) so several tabs opened
        back-to-back don't all hit the gateway in the same instant. Appended
        to `slot.bg_tasks` -- the ordinary slot-close/exit teardown
        (`_cancel_slot`/`_cancel_all_background`) already walks every slot's
        own bg_tasks, so cancellation needs no new plumbing at all."""
        nonlocal _poller_seq
        offset = float(_poller_seq % 3)
        _poller_seq += 1
        from webbee import steer as _steer
        task = asyncio.ensure_future(_steer.poll_idle_steer(
            cfg, token_provider, workspace=slot.workspace, marathon=not once,
            is_busy=lambda: _gate_busy(slot.sink, slot.turn),
            live_session_id=lambda: getattr(slot.agent, "session_id", "") or "",
            submit=lambda text, surface, steer_iid="", on_accepted=None, origin="": _steer_submit_on(
                slot, text, surface, steer_iid, on_accepted, origin),
            on_mode=lambda mode, surface: _on_mode(slot, mode, surface),
            mode_getter=lambda: slot.mode,
            label_getter=lambda: slot.label,
            attach_turn=lambda attach_info: _attach_turn_on(slot, attach_info),
            is_superseded=lambda: bool(getattr(slot.agent, "superseded", False)),
            on_late_answer=lambda item: _late_answer_on(slot, item),
            client=shared_client, slot_id=slot.slot_id, initial_delay=offset, ack=True))
        slot.bg_tasks.append(task)
        _spawn_slot_jobwatch(slot)
        if use_dock:
            _schedule_room_task(slot, _room_refresh_slot(slot))

    async def _open_new_tab(path: str = "") -> SessionSlot:
        """The shared "open a new tab" flow (Task 5's `/new` action; W4c
        Part B item 5 generalizes it for the tab bar's + chip): builds a
        session slot exactly like `/new` always has (`_make_session_slot`,
        `first=False`, the process's BASELINE `mode` — an autopilot tab must
        never spawn another autopilot tab silently), adds it, and switches
        through `ui_hooks.get("switch", slots.switch)` — the SAME
        `_switch_to` a click, Ctrl-T or a repl command already goes through,
        so the history/draft swap always runs, never bypassed.

        `path=""` (the + chip's own call — tui's `on_new` always calls this
        with no args — and `/new` with no argument) clones the CURRENTLY
        ACTIVE slot's own workspace, falling back to the process cwd only if
        that's somehow empty too; a GIVEN path is resolved against the
        process's cwd (`os.path.abspath`, the SAME anchor `workspace` itself
        uses everywhere else in this file), not the active slot's own
        directory — so `/new ../sibling` means the same thing no matter
        which tab you typed it from."""
        active = slots.active()
        ws = os.path.abspath(path) if path else (active.workspace or workspace)
        new_slot = await _make_session_slot(
            cfg, token_provider, ws, state.get("new_tab_mode") or mode, resources=resources,
            shared_client=shared_client, agent_factory=agent_factory,
            intel_factory=intel_factory, shadow_factory=shadow_factory,
            first=False, mode_pinned=True)
        idx = slots.add(new_slot)
        ui_hooks.get("switch", slots.switch)(idx)
        _spawn_slot_poller(new_slot)
        new_slot.sink.note(f"tab {idx} opened — {new_slot.label}")
        return new_slot

    if use_dock:
        ok = False
        # Route stderr to a log file for the dock's ENTIRE lifetime (boot's
        # model-download included) so no stray write can corrupt the full-screen
        # renderer. Restored the instant the dock exits (the transcript dump
        # below writes to the REAL stdout).
        _errlog = boot._open_dock_stderr_log()
        # OS-LEVEL redirect of fd 2, not just Python's sys.stderr object:
        # SUBPROCESSES inherit the real fd 2, so a `contextlib.redirect_stderr`
        # alone (Python-level) does NOT stop a child's stderr from hitting the
        # terminal and scrambling the diff-based renderer — a Linux browser's
        # MESA/GCM logs, a macOS `Python … MallocStackLogging` git-helper, etc.
        # dup2 sends ALL of it (children + C libs + fd-2 writes) to the same
        # log; the contextlib redirect below additionally covers Python-level
        # sys.stderr writers. Fail-soft: on any failure leave fd 2 untouched.
        _saved_stderr_fd = None
        _boot_error = ""
        try:
            _saved_stderr_fd = os.dup(2)
            os.dup2(_errlog.fileno(), 2)
        except (OSError, ValueError, AttributeError):
            _saved_stderr_fd = None
        try:
            with contextlib.redirect_stderr(_errlog):
                from webbee import tui
                from webbee.sizing import get_size
                width, _height = get_size(None)   # pre-app: same fallback, one code path

                from prompt_toolkit.application import get_app
                from webbee import newtab_mode, urlopen
                from webbee import remote as _remote_mod
                from webbee.home import _pick_session_slot
                from webbee.home_view import HomeActions, HomeView, SECURITY_DOCS_URL

                state["new_tab_mode"] = newtab_mode.load_newtab_mode() or mode

                def _home_set_notify(arg: str) -> None:
                    # webbee-code-home-live-notify-v1: resolve the TARGET
                    # session ONCE, up front, and thread that SAME sid through
                    # to the write below -- the old code re-resolved
                    # "whichever session Home currently points at" only inside
                    # the click handler, which is fine, but never told the
                    # user anything when there was no session tab to apply it
                    # to (silent no-op looked exactly like "did nothing" --
                    # Valentin, live 2026-07-31: "doesn't show real values").
                    picked = _pick_session_slot(slots)
                    sid = getattr(getattr(picked, "agent", None), "session_id", "") if picked else ""
                    if not sid:
                        home_view.data.notice = "open a session tab first — notifications are per-session"
                        home_view.notify()
                        return
                    async def _do():
                        try:
                            st = await _remote_mod.set_remote(cfg, token_provider, sid, arg)
                            # webbee-code-home-live-notify-v1: show what the
                            # SERVER actually confirmed (from_notify_state_from
                            # its own state), never the raw click argument --
                            # the old code trusted `arg` unconditionally, so a
                            # write the server silently rejected/normalized
                            # still displayed as if it had taken effect.
                            home_view.data.notify_state = home._notify_state_from(st)
                            home_view.data.remote_desc = _remote_mod.describe(st)
                        except Exception:
                            home_view.data.notice = "couldn't update notifications — try again"
                        home_view.notify()
                    get_app().create_background_task(_do())

                def _set_new_tab_mode(m: str) -> None:
                    state["new_tab_mode"] = m
                    newtab_mode.save_newtab_mode(m)
                    home_view.data.new_tab_mode = m
                    home_view.notify()

                def _set_ram_limit(val: str) -> None:
                    state["ram_limit"] = val
                    home_view.data.ram_limit = val
                    home_view.notify()

                def _set_tab_mode(idx: int, m: str) -> None:
                    if 0 <= idx < len(slots.slots):
                        set_slot_mode(slots.slots[idx], m)
                        get_app().invalidate()

                def _home_close_tab(idx: int) -> None:
                    if close_at(slots, idx, _cancel_slot):
                        get_app().invalidate()

                def _home_switch(idx: int) -> None:
                    ui_hooks.get("switch", slots.switch)(idx)

                def _home_top_up() -> None:
                    url = urlopen.open_url(f"{cfg.panel_url}/ext/billing")
                    home_view.data.notice = f"top up at {url}"
                    home_view.notify()

                def _home_security_docs() -> None:
                    url = urlopen.open_url(SECURITY_DOCS_URL)
                    home_view.data.notice = f"security & privacy: {url}"
                    home_view.notify()

                def _home_sign_in() -> None:
                    # 0.3.36: /login is no longer gated on Home, so the
                    # dashboard's "Sign in" item just runs the SAME command
                    # path (device-code flow, output via `_SaySink` into
                    # Home's own pane) as typing /login here would.
                    get_app().create_background_task(
                        _handle("/login", slots.slots[0] if slots.slots else slots.active()))

                # Home's command/output region — built FIRST via tui.OutputPane
                # so it is the dock's first OutputPane (the spy's created[0] =
                # Home) and `_say`/slash output on Home stays visible.
                home_out = tui.OutputPane(width=width)
                home_view = HomeView(slots=slots, width=width, out_pane=home_out, actions=HomeActions(
                    new_session=lambda: get_app().create_background_task(_open_new_tab()),
                    open_recent=lambda p: get_app().create_background_task(_open_new_tab(p)),
                    switch_tab=_home_switch,
                    close_tab=_home_close_tab,
                    set_tab_mode=_set_tab_mode,
                    set_notify=_home_set_notify,
                    set_new_tab_mode=_set_new_tab_mode,
                    set_ram_limit=_set_ram_limit,
                    top_up=_home_top_up,
                    open_security_docs=_home_security_docs,
                    sign_in=_home_sign_in,
                ))
                home_view.data.new_tab_mode = state["new_tab_mode"]
                # Home slot at index 0; the first session slot (cwd
                # workspace) at index 1.
                home_slot = SessionSlot(kind="home", workspace=workspace, label="Home",
                                        pane=home_view, sink=None, agent=None)
                slots.add(home_slot)

                session_slot, replayed = await _make_session_slot(
                    cfg, token_provider, workspace, mode, resources=resources,
                    shared_client=shared_client, agent_factory=agent_factory,
                    intel_factory=intel_factory, shadow_factory=shadow_factory,
                    first=True, account=account, _with_replayed=True)
                slots.add(session_slot)
                # FIX7e (W4a final review — land-on-Home): the session tab
                # is only the more useful FIRST screen when the boot replay
                # actually showed something -- a fresh/empty thread lands on
                # Home instead (the new-tab dashboard), one Alt+1 away.
                slots.active_idx = 1 if replayed else 0
                _spawn_slot_poller(session_slot)
                # Task 6: fill Home in the background from the moment it
                # exists -- never blocks reaching the session tab above, and
                # is very likely already done (or well under way) by the
                # time anyone actually switches to it.
                home_slot.bg_tasks.append(asyncio.ensure_future(home.fill_home(home_slot, **home_fill_kwargs)))
                # 0.3.37: keep the toolbar's live-session indicator fresh. Parked
                # in Home's bg_tasks so the EXISTING teardown
                # (_cancel_all_background) cancels it -- no new lifecycle to get
                # wrong, and Home outlives every session tab.
                # 0.3.37: reopen the tabs remembered from the last run, through
                # the SAME factory /new uses. Awaited (not fire-and-forget) so
                # the tab bar is already complete on the first frame instead of
                # visibly popping in; every failure mode degrades to fewer tabs.
                # 0.3.37 + one-executor: reopen remembered tabs ONLY for the
                # PRIMARY window of this repo. A secondary window opened in the
                # same repo (`lock.held == True`) starts clean with its own
                # parallel session tab and never steals or overwrites the
                # primary window's `tabs-<repo>.jsonl`.
                _is_secondary_window = bool(
                    getattr(getattr(session_slot, "instance_lock", None), "held", False)
                )
                if not _is_secondary_window:
                    try:
                        await restore_tabs(
                            workspace, slots,
                            lambda rec: _make_session_slot(
                                cfg, token_provider,
                                str(rec.get("workspace") or workspace),
                                str(rec.get("mode") or mode), resources=resources,
                                shared_client=shared_client, agent_factory=agent_factory,
                                intel_factory=intel_factory, shadow_factory=shadow_factory,
                                first=False, account=account),
                            sessions_fn=lambda: __import__(
                                "webbee.active_sessions", fromlist=["x"]
                            ).fetch_active_sessions(cfg, token_provider),
                            note=session_slot.sink.note if session_slot.sink else None,
                            spawn_poller=_spawn_slot_poller,
                            imperal_id=state.get("imperal_id", ""))
                    except Exception:
                        pass

                _live_state: dict = {"text": ""}
                home_slot.bg_tasks.append(asyncio.ensure_future(
                    _live_session_watch(cfg, token_provider, workspace, _live_state,
                                        invalidate=_invalidate_dock)))

                # 0.3.40: the toolbar's bottom-right version badge now checks
                # for real on EVERY tab (not just Home) -- one background
                # fetch at startup, same cache file `home.py`'s own check
                # already uses (~/.cache/webbee/update.json, 24h TTL), so
                # this adds no extra PyPI traffic beyond what already ran.
                _update_state: dict = {"notice": "", "checked": None}
                home_slot.bg_tasks.append(asyncio.ensure_future(
                    _check_update_bg(_update_state, invalidate=_invalidate_dock)))
                home_slot.bg_tasks.append(asyncio.ensure_future(
                    _installed_watch(_update_state, invalidate=_invalidate_dock)))

                async def _on_line(text: str, slot: SessionSlot) -> None:
                    if await _handle(text, slot) == "exit":
                        from prompt_toolkit.application import get_app
                        get_app().exit()

                async def _on_paste(ws: str, name: str, data: bytes) -> str:
                    # W3 Wave A: save the pasted image into the tab's workspace
                    # then upload it through the SAME file-reader door the panel
                    # and Telegram use; return the reference to drop into the
                    # task. Degrades honestly on 402 / no cloud (local path +
                    # note). Never raises.
                    import base64
                    saved = _save_pasted(ws, name, data)
                    try:
                        from imperal_mcp.client import ImperalClient
                        client = ImperalClient(cfg, token_provider)
                        b64 = base64.b64encode(data).decode("ascii")
                        resp = await client.run_tool(
                            "file-reader", "receive_files",
                            {"files": [{"name": name, "mime_type": "image/png",
                                        "data_base64": b64}]})
                        fid = _extract_file_id(resp)
                        if fid:
                            return f"📎 {name} (file_id={fid})"
                    except Exception:
                        pass
                    if saved:
                        return (f"📎 {name} — saved to {saved}; a file-reader "
                                "plan is needed to send it to the model")
                    return f"📎 {name} — could not upload"

                try:
                    ok = await tui.run_session(
                        slots=slots, on_line=_on_line, on_cycle=_cycle,
                        on_tier_cycle=_tier_cycle,
                        on_cycle_prev=_cycle_prev,
                        on_tier_cycle_prev=_tier_cycle_prev,
                        steps_nav={
                            "count": lambda: len(getattr(slots.active().agent, "steps", [])),
                            "expand": lambda i, slot: _handle(f"/steps {i + 1}", slot),
                        },
                        stop_turn=_stop_active_turn,
                        queued_run=lambda n: (slots.active().sink.queued_run(n)
                                              if slots.active().sink is not None else None),
                        inject=lambda text, iid, slot: _inject_into_slot(
                            cfg, token_provider, slot, text, iid, client=shared_client),
                        cancel_slot=_cancel_slot, ui_hooks=ui_hooks,
                        home_input=lambda text: _home_input(
                            text, slots=slots, cfg=cfg, token_provider=token_provider,
                            mode=(state.get("new_tab_mode") or mode),
                            resources=resources, shared_client=shared_client, agent_factory=agent_factory,
                            intel_factory=intel_factory, shadow_factory=shadow_factory,
                            workspace=workspace, ui_hooks=ui_hooks, run_turn=_run_turn,
                            spawn_poller=_spawn_slot_poller),
                        on_switch=lambda idx: _schedule_home_refill(slots, idx, home_fill_kwargs),
                        on_new=lambda: _open_new_tab(),
                        on_paste=_on_paste,
                        live=_live_state,
                        update_state=_update_state,
                        job_keys=job_keys,
                        room_actions={
                            "refresh": lambda s: _schedule_room_task(s, _room_refresh_slot(s)),
                            "join": lambda s, rid, role: _schedule_room_task(s, _room_join_slot(s, rid, role)),
                            "leave": lambda s, rid: _schedule_room_task(s, _room_leave_slot(s, rid)),
                            "open": lambda s, name, goal: _schedule_room_task(s, _room_open_slot(s, name, goal)),
                        },
                        on_takeover=_takeover_turn_on,
                    )
                finally:
                    # 0.3.37 + one-executor: remember the tab layout BEFORE
                    # teardown ONLY for the primary window (a secondary window
                    # must not overwrite the primary window's tabs.jsonl).
                    if not _is_secondary_window:
                        _save_tab_layout(workspace, slots, state.get("imperal_id", ""))
                    _cancel_background()
                    for _s in list(slots.slots):
                        _rel = getattr(getattr(_s, "agent", None), "release_session_lock", None)
                        if callable(_rel):
                            try:
                                _rel()
                            except Exception:
                                pass
                    # Part C: release the per-repo instance lock (if this
                    # process actually acquired one -- None on a secondary
                    # instance or a lock-unavailable filesystem) so a FUTURE
                    # process opening this same repo can become primary.
                    _lock = getattr(session_slot, "instance_lock", None)
                    if _lock is not None:
                        _lock.close()
                    if shared_client is not None:
                        try:
                            await shared_client.aclose()
                        except Exception:
                            pass
        except Exception as e:
            import traceback
            with open("/tmp/dock_boot_error.log", "w") as f:
                traceback.print_exc(file=f)
            _boot_error = f"{type(e).__name__}: {e}"
            ok = False
        finally:
            # Restore the real fd 2 BEFORE the transcript dump / any later
            # console output, then close the log.
            if _saved_stderr_fd is not None:
                try:
                    os.dup2(_saved_stderr_fd, 2)
                    os.close(_saved_stderr_fd)
                except OSError:
                    pass
            try:
                _errlog.close()
            except Exception:
                pass
            if _boot_error:     # said on the REAL stderr (fd 2 is restored): never a silent fallback
                sys.stderr.write(f"\r\n[webbee] the terminal UI failed to start: {_boot_error[:300]}\r\n"
                                 "         details: /tmp/dock_boot_error.log\r\n")
                sys.stderr.flush()
        if ok:
            # the alt screen is gone — reprint EVERY session tab's own
            # scrollback to real stdout (Task 7: was just the one slot that
            # happened to be visible on exit -- `_exit_dump` walks all of
            # them, Home skipped, a separator between panes when there's
            # more than one).
            dump = _exit_dump(slots)
            if dump:
                sys.stdout.write(dump)
                sys.stdout.flush()
            return
        # dock unavailable/failed → fall through to the plain fallback loop

    # Fallback loop (tests / non-tty / dock unavailable) -- ONE session slot,
    # NO Home tab: every existing fallback-path test keeps its world exactly
    # as before. `session_count() == 0` also covers a dock attempt that blew
    # up before it ever built a session slot (a stray Home is discarded);
    # a dock attempt that built ITS session slot but failed later (e.g.
    # tui.run_session itself unavailable) reuses that same slot here instead
    # of re-booting (double account fetch / double replay).
    if slots.session_count() == 0:
        slots.slots.clear()
        slots.active_idx = 0
        if sink is None:
            from webbee.render import RichSink
            sink = RichSink()
        fallback_slot, _replayed = await _finish_slot(
            cfg, token_provider, workspace, mode, resources=resources,
            agent_factory=agent_factory, intel_factory=intel_factory,
            shadow_factory=shadow_factory, pane=None, sink=sink,
            first=True, account=account, shared_client=shared_client)
        slots.add(fallback_slot)
        _spawn_slot_poller(fallback_slot)
    try:
        while True:
            try:
                line = read_line("❯ ")
            except (EOFError, KeyboardInterrupt):
                return
            if line is None:
                return
            if await _handle(line, slots.active()) == "exit":
                return
    finally:
        _save_tab_layout(workspace, slots, state.get("imperal_id", ""))   # 0.3.37, see the dock path above
        _cancel_background()
        for _s in list(slots.slots):
            _rel = getattr(getattr(_s, "agent", None), "release_session_lock", None)
            if callable(_rel):
                try:
                    _rel()
                except Exception:
                    pass
        if shared_client is not None:
            try:
                await shared_client.aclose()
            except Exception:
                pass
