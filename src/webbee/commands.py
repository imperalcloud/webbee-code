from dataclasses import dataclass

_MODES = ("default", "plan", "autopilot")
_TIERS = ("webbeesmart", "supersmart", "ultrasmart")
# webbee-code-tier-colors-v1: wire/storage values stay lowercase everywhere
# (tier_store.py, the kernel's MODEL_TIERS, /model's own argument parsing);
# this is ONLY the human-facing label shown back to the user in messages.
_TIER_DISPLAY = {"webbeesmart": "Smart", "supersmart": "SuperSmart", "ultrasmart": "UltraSmart"}

_HELP = """Commands:
  /help              show this help
  /login             sign in to your Imperal account (browser)
  /logout            sign out and remove local credentials
  /clear             clear the screen + reset session counters
  /mode [default|plan|autopilot]   consent mode (no arg — show current)
  /model [webbeesmart|supersmart|ultrasmart]   coding brain tier (no arg — show current)
  /room  (=/tandem) [join <room> <role>|leave <room>|open <name> [goal]]   tandem rooms (no arg — open menu)
  /cost  (=/usage)   tokens + credits this session
  /facts [on|off]    show the kernel's line of facts under each answer (off by default; no arg — show current)
  /status            cwd · git · surface · tokens · version
  /new [path]        open a new tab — a session in path (default: cwd)
  /tab N             switch to tab N (see /tabs for the numbers)
  /close             close the active tab (the run keeps going server-side)
  /tabs              list open tabs
  /rename <name>     rename the active tab (sticks -- auto-naming won't override it)
  /attach <path>     attach a local file (or several, space-separated/glob) to the next message
  /takeover          reclaim control of a paused/superseded conversation
  /queue [clear]     messages queued while Webbee works (clear drops them all)
  /steps [N]         last turn's steps; N expands one (also: Up/Down + Enter)
  /jobs              background jobs of this session on this machine
  /job N [cancel]    the output of job N so far (cancel ends it)
  /bg                send the command Webbee is waiting for to the background (it runs on)
  /checkpoints       the reversibility time machine — list workspace checkpoints
  /rollback <ref>    restore the workspace to a checkpoint (id, cp-N or N)
  /sessions          list active sessions (this + other devices)
  /sessions revoke <#>   revoke a session by its number
  /logout-others     sign out every session except this one
  /notify [tg|panel|both|off]   mirror this session to Telegram/panel & steer it back
  /exit  (=/quit)    quit

Keys:
  Alt+↵ (or Shift+↵, or Ctrl+J)   new line in the prompt — Enter still sends
  Shift+TAB          switch mode        Ctrl+T   new tab
  Ctrl+B             cycle model tier
  Ctrl+Z             send the running command to the background       Ctrl+O   list jobs
  Alt+№              switch to tab №    Ctrl+W   close tab"""


@dataclass(frozen=True)
class CommandContext:
    mode: str
    workspace: str
    version: str
    surface: str
    logged_in: bool
    session_tokens: int
    session_credits: int
    git_branch: str
    queued: tuple = ()   # snapshot of the dock's type-ahead queue, oldest first
    model_tier: str = ""   # "" = server admin default; else webbeesmart|supersmart|ultrasmart


@dataclass(frozen=True)
class SlashResult:
    handled: bool
    exit: bool = False
    message: str = ""
    action: str = ""
    new_mode: "str | None" = None
    new_tier: "str | None" = None
    arg: str = ""


def dispatch(line: str, ctx: CommandContext) -> SlashResult:
    """Parse one input line. Non-slash lines return handled=False (the REPL
    then sends them to the agent). Slash lines are fully handled here."""
    text = line.strip()
    if not text.startswith("/"):
        return SlashResult(handled=False)

    parts = text.split()
    cmd, args = parts[0].lower(), parts[1:]

    if cmd in ("/exit", "/quit"):
        return SlashResult(handled=True, exit=True)
    if cmd == "/help":
        return SlashResult(handled=True, action="help", message=_HELP)
    if cmd == "/login":
        return SlashResult(handled=True, action="login")
    if cmd == "/logout":
        return SlashResult(handled=True, action="logout")
    if cmd == "/clear":
        return SlashResult(handled=True, action="clear", message="Screen cleared, counters reset.")
    if cmd in ("/cost", "/usage"):
        return SlashResult(handled=True, action="cost",
                           message=f"This session: {ctx.session_tokens} tokens · {ctx.session_credits} credits.")
    if cmd == "/status":
        auth = "signed in" if ctx.logged_in else "not signed in (/login)"
        msg = (f"surface: {ctx.surface}   mode: {ctx.mode}   {auth}\n"
               f"cwd: {ctx.workspace}   git: {ctx.git_branch}\n"
               f"tokens: {ctx.session_tokens} · {ctx.session_credits} credits   webbee v{ctx.version}")
        return SlashResult(handled=True, action="status", message=msg)
    if cmd == "/sessions":
        if args and args[0].lower() == "revoke":
            return SlashResult(handled=True, action="sessions_revoke",
                               arg=(args[1] if len(args) > 1 else ""))
        return SlashResult(handled=True, action="sessions")
    if cmd == "/logout-others":
        return SlashResult(handled=True, action="logout_others")
    if cmd == "/attach":
        return SlashResult(handled=True, action="attach",
                           arg=(" ".join(args) if args else ""))
    if cmd == "/takeover":
        return SlashResult(handled=True, action="takeover")
    if cmd == "/new":
        return SlashResult(handled=True, action="new_tab", arg=(" ".join(args) if args else ""))
    if cmd == "/tab":
        # N's validity depends on how many tabs are OPEN right now — CommandContext
        # doesn't carry the slot list (same split as /sessions revoke <#>, which
        # forwards the raw index and lets the repl validate against its own
        # live state); the repl reports "no such tab" for a bad/missing N.
        return SlashResult(handled=True, action="tab_switch", arg=(args[0] if args else ""))
    if cmd == "/close":
        return SlashResult(handled=True, action="tab_close")
    if cmd == "/tabs":
        return SlashResult(handled=True, action="tabs_list")
    if cmd == "/rename":
        # repl reports "Usage: /rename <name>" on an empty arg -- same split
        # as /rollback (this file never crafts the usage message itself).
        return SlashResult(handled=True, action="rename", arg=" ".join(args))
    if cmd == "/queue":
        # ctx.queued is the live deque's snapshot (threaded by the repl the
        # same way /status reads session state); the repl clears the actual
        # deque on action="queue_clear" — the message here already carries
        # the honest drop count.
        # 0.3.37: drop/edit ONE queued item by its 1-based /queue number --
        # the KEYBOARD twin of the panel's per-row ✕ and click-to-edit, so
        # managing a 3-deep queue works on terminals with no mouse reporting
        # (tmux without mouse on, restrictive SSH clients) too. The repl owns
        # the actual deque mutation; this layer only validates + routes.
        if args and args[0].lower() in ("drop", "remove", "rm", "edit"):
            verb = "queue_drop" if args[0].lower() != "edit" else "queue_edit"
            if len(args) < 2:
                return SlashResult(handled=True, action="queue",
                                   message=f"Usage: /queue {args[0].lower()} <number> "
                                           f"(see /queue for the numbers).")
            raw = args[1]
            if not raw.isdigit() or int(raw) < 1 or int(raw) > len(ctx.queued):
                return SlashResult(handled=True, action="queue",
                                   message=(f"No queued item #{raw}. "
                                            f"Queue holds {len(ctx.queued)}."))
            return SlashResult(handled=True, action=verb, arg=str(int(raw)))
        if args and args[0].lower() == "clear":
            n = len(ctx.queued)
            return SlashResult(handled=True, action="queue_clear",
                               message=(f"Queue cleared ({n} dropped)." if n
                                        else "Queue is already empty."))
        if not ctx.queued:
            return SlashResult(handled=True, action="queue",
                               message="Queue is empty — press Enter while Webbee is working to queue a message.")
        lines = "\n".join(f"  {i}. {t}" for i, t in enumerate(ctx.queued, 1))
        return SlashResult(handled=True, action="queue",
                           message=(f"Queued ({len(ctx.queued)}) — runs in order, "
                                    f"one per finished turn:\n{lines}\n"
                                    f"  /queue drop <n> · /queue edit <n> · /queue clear"))
    if cmd == "/facts":
        want = args[0].lower() if args else ""
        if want not in ("", "on", "off"):
            return SlashResult(handled=True, action="facts", arg="?",
                               message="Usage: /facts on | off  (no argument shows the current choice)")
        return SlashResult(handled=True, action="facts", arg=want)
    if cmd == "/jobs":
        return SlashResult(handled=True, action="jobs")
    if cmd == "/job":
        if not args:
            return SlashResult(handled=True, action="jobs")
        return SlashResult(handled=True, action="job", arg=" ".join(a.lower() for a in args[:2]))
    if cmd == "/bg":
        return SlashResult(handled=True, action="background")
    if cmd == "/steps":
        if args:
            return SlashResult(handled=True, action="step_detail", arg=args[0])
        return SlashResult(handled=True, action="steps")
    if cmd == "/checkpoints":
        return SlashResult(handled=True, action="checkpoints")
    if cmd == "/rollback":
        return SlashResult(handled=True, action="rollback", arg=" ".join(args))
    if cmd == "/notify":
        return SlashResult(handled=True, action="notify", arg=(args[0].lower() if args else ""))
    if cmd == "/mode":
        if not args:
            return SlashResult(handled=True, action="mode", new_mode=None,
                               message=f"Current mode: {ctx.mode}. Available: {', '.join(_MODES)}.")
        want = args[0].lower()
        if want not in _MODES:
            return SlashResult(handled=True, action="mode", new_mode=None,
                               message=f"Unknown mode '{want}'. Available: {', '.join(_MODES)}.")
        return SlashResult(handled=True, action="mode", new_mode=want,
                           message=f"Mode → {want}.")
    if cmd in ("/room", "/tandem"):
        return SlashResult(handled=True, action="room", arg=" ".join(args))
    if cmd == "/model":
        pretty = ", ".join(_TIER_DISPLAY[t] for t in _TIERS)
        if not args:
            # webbee-code-model-selector-always-visible-v1 (Valentin, live
            # 2026-07-31): report the REAL running tier even when unset --
            # "webbeesmart" IS the documented default tier, never a vague
            # "(server default)" placeholder the user can't act on.
            current = _TIER_DISPLAY.get(ctx.model_tier or _TIERS[0], ctx.model_tier or _TIERS[0])
            return SlashResult(handled=True, action="model_tier", new_tier=None,
                               message=f"Current tier: {current}. Available: {pretty}.")
        want = args[0].lower()
        if want not in _TIERS:
            return SlashResult(handled=True, action="model_tier", new_tier=None,
                               message=f"Unknown tier '{want}'. Available: {pretty}.")
        return SlashResult(handled=True, action="model_tier", new_tier=want,
                           message=f"Model tier → {_TIER_DISPLAY[want]}.")
    return SlashResult(handled=True, message=f"Unknown command '{cmd}'. /help for the list.")
