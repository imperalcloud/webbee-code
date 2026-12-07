"""Idle-steer pickup (terminal liveness v2 §B): the background poller that
drains queued Telegram/panel instructions while the REPL sits idle at the
prompt and runs them through the normal turn path. Unit level -- the repl
wiring is covered in test_repl.py; the fetcher in test_thread.py."""
import asyncio
import contextlib

import webbee.steer as SP


class _Cfg:
    api_url = "http://x"


async def _tp():
    return "tok"


class _FakeImperalClient:
    """House pattern (test_session.py/test_repl.py) for the whoami call."""
    def __init__(self, cfg, token_provider):
        pass

    async def whoami(self):
        return "user-1"


def _patch_identity(monkeypatch):
    import imperal_mcp.client as ic

    import webbee.repo as R
    monkeypatch.setattr(ic, "ImperalClient", _FakeImperalClient)
    monkeypatch.setattr(R, "find_repo_root", lambda start: "/repo")
    monkeypatch.setattr(R, "compute_repo_key", lambda root: "ab12cd34ef56")


def _drive(poller_coro, until, timeout=2.0):
    """Run the poller as a background task until `until()` (or timeout), then
    cancel + drain it -- mirrors the repl lifecycle (boot-start, exit-cancel)."""
    async def main():
        task = asyncio.ensure_future(poller_coro)
        try:
            deadline = asyncio.get_running_loop().time() + timeout
            while not until() and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.005)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    asyncio.run(main())


# ── session-id derivation ─────────────────────────────────────────────────────

def test_derive_session_id_is_real_repo_session_not_boot_placeholder(monkeypatch):
    # The gateway keys coding sessions stable-per-user+repo:
    # marathon-{imperal_id}-r{repo_key} (agent_sessions/router.py builds it from
    # the repo_key the CLIENT sends in coding_context). The boot-replay
    # placeholder (-rboot) passes the ownership prefix check but MISSES the
    # per-session remote-control state key (resolve_state reads
    # k_state(session_id)), so pending-steer would never fire with it.
    _patch_identity(monkeypatch)
    sid = asyncio.run(SP.derive_session_id(_Cfg(), _tp, "/repo/sub"))
    assert sid == "marathon-user-1-rab12cd34ef56"
    assert not sid.endswith("-rboot")


def test_derive_session_id_is_the_gateways_one_form_for_every_slot_shape(monkeypatch):
    # the gateway mints only marathon- ids (router.py marathon-only cut): a --once slot's poller and attach must
    # address that same id, or idle pickup and attach miss the session
    _patch_identity(monkeypatch)
    sid = asyncio.run(SP.derive_session_id(_Cfg(), _tp, "/repo"))
    assert sid == "marathon-user-1-rab12cd34ef56"
    import inspect
    assert "marathon" not in inspect.signature(SP.derive_session_id).parameters


def test_derive_session_id_appends_slot_suffix_when_given(monkeypatch):
    # W4b T5: a later tab's poller derives ITS OWN id -- the SAME -s{slot}
    # suffix the gateway mints server-side from StartRequest.slot.
    _patch_identity(monkeypatch)
    sid = asyncio.run(SP.derive_session_id(_Cfg(), _tp, "/repo", slot_id="ab12cd"))
    assert sid == "marathon-user-1-rab12cd34ef56-sab12cd"


def test_derive_session_id_omits_slot_suffix_when_empty(monkeypatch):
    # Legacy/tab-1 contract: slot_id="" (the default) keeps today's id
    # byte-identical -- no trailing "-s" of any kind.
    _patch_identity(monkeypatch)
    sid = asyncio.run(SP.derive_session_id(_Cfg(), _tp, "/repo"))
    assert sid == "marathon-user-1-rab12cd34ef56"


# ── poll loop ─────────────────────────────────────────────────────────────────

def test_poll_submits_first_item_with_surface(monkeypatch):
    polled = []
    submitted = []

    async def fake_fetch(cfg, tp, session_id):
        polled.append(session_id)
        return {"items": [{"text": "push the fix", "surface": "telegram", "ts": 1}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface))

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-user-1-rlive",
                              interval=0.01),
           until=lambda: submitted)
    assert submitted[0] == ("push the fix", "telegram")
    # a live agent session id wins over derivation (it IS the gateway truth)
    assert polled[0] == "marathon-user-1-rlive"


def test_poll_passes_item_iid_to_submit(monkeypatch):
    # steer-iid-dedup pickup path: /pending-steer items carry the queue entry's
    # `iid`; the poller must hand it to submit so the turn POST carries
    # steer_iid and the kernel's dedup ring can drop an at-least-once twin.
    submitted = []

    async def fake_fetch(cfg, tp, session_id):
        return {"items": [{"text": "push the fix", "surface": "telegram", "ts": 1,
                           "iid": "iid-42"}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface, steer_iid))

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: submitted)
    assert submitted[0] == ("push the fix", "telegram", "iid-42")


def test_poll_item_without_iid_submits_empty_iid(monkeypatch):
    # An older gateway's items carry no `iid` -- submit gets "" (the turn POST
    # then omits steer_iid entirely), never a crash.
    submitted = []

    async def fake_fetch(cfg, tp, session_id):
        return {"items": [{"text": "resume", "surface": "telegram", "ts": 2}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface, steer_iid))

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: submitted)
    assert submitted[0] == ("resume", "telegram", "")


def test_poll_no_items_never_submits(monkeypatch):
    polled = []
    submitted = []

    async def fake_fetch(cfg, tp, session_id):
        polled.append(session_id)
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface))

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: len(polled) >= 3)
    assert len(polled) >= 3          # kept polling
    assert submitted == []           # nothing happened


def test_poll_silent_on_network_error_and_recovers(monkeypatch):
    calls = []
    submitted = []

    async def flaky_fetch(cfg, tp, session_id):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("connection refused")
        return {"items": [{"text": "resume", "surface": "telegram", "ts": 2}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", flaky_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface))

    # No exception escapes the poller; the tick after the blip succeeds.
    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: submitted)
    assert submitted == [("resume", "telegram")]
    assert len(calls) >= 3


def test_poll_never_fetches_while_busy(monkeypatch):
    fetched = []
    submitted = []
    busy = {"on": True}

    async def fake_fetch(cfg, tp, session_id):
        fetched.append(1)
        return {"items": [{"text": "steer", "surface": "telegram", "ts": 3}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface))

    ticks = {"n": 0}

    def is_busy():
        ticks["n"] += 1
        if ticks["n"] >= 5:      # a running turn ends after a few ticks
            busy["on"] = False
        return busy["on"]

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=is_busy,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: submitted)
    # During the busy ticks (1..4) the gateway was NEVER polled -- the drain is
    # destructive, so polling mid-turn would strand items client-side.
    assert fetched != [] and submitted == [("steer", "telegram")]
    assert ticks["n"] >= 5


def test_multi_item_drain_runs_in_order_one_per_tick_nothing_lost(monkeypatch):
    fetches = []
    submitted = []

    async def fake_fetch(cfg, tp, session_id):
        fetches.append(1)
        if len(fetches) == 1:
            return {"items": [{"text": "first", "surface": "telegram", "ts": 1},
                              {"text": "second", "surface": "panel", "ts": 2},
                              {"text": "third", "surface": "telegram", "ts": 3}]}
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface))

    # The gateway drain returns each item exactly ONCE -- items 2..n of a batch
    # must be buffered locally and run on the FOLLOWING idle ticks, in order.
    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: len(submitted) >= 3)
    assert submitted == [("first", "telegram"), ("second", "panel"),
                         ("third", "telegram")]


def test_item_deferred_not_lost_when_turn_starts_mid_tick(monkeypatch):
    # is_busy is re-checked right before submit: a locally-typed line can win
    # the race between the fetch and the submit; the drained item must go back
    # to the local backlog (drain is destructive -- dropping it loses it).
    submitted = []
    busy_answers = [False, True, False, False]   # gate, pre-submit(busy!), gate, pre-submit

    async def fake_fetch(cfg, tp, session_id):
        return {"items": [{"text": "later", "surface": "telegram", "ts": 4}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    def is_busy():
        return busy_answers.pop(0) if busy_answers else False

    async def submit(text, surface, steer_iid=""):
        submitted.append((text, surface))

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=is_busy,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: submitted)
    assert submitted[0] == ("later", "telegram")


def test_poller_exits_when_submitted_turn_absorbs_the_cancel(monkeypatch):
    # Exit hygiene: /exit while a picked-up turn is in flight cancels the
    # poller task, but the turn path (repl._run_turn) treats CancelledError as
    # a user interrupt and swallows it. The poller must notice the absorbed
    # cancel and stop -- otherwise asyncio.run's shutdown hangs on a task that
    # ignored cancellation.
    in_submit = asyncio.Event()

    async def fake_fetch(cfg, tp, session_id):
        return {"items": [{"text": "long job", "surface": "telegram", "ts": 5}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def swallowing_submit(text, surface, steer_iid=""):
        in_submit.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass                     # mirrors _run_turn's Interrupted handling

    async def main():
        task = asyncio.ensure_future(SP.poll_idle_steer(
            _Cfg(), _tp, workspace=".", is_busy=lambda: False,
            submit=swallowing_submit, live_session_id=lambda: "marathon-u-r1",
            interval=0.01))
        await asyncio.wait_for(in_submit.wait(), timeout=2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)   # must END, not loop on
        assert task.done()

    asyncio.run(main())


# ── requested_mode → on_mode seam (full-queue-layer mode adoption) ────────────
# The SAME pending-steer fetch carries the gateway's one-shot requested_mode
# (GETDEL server-side). The poller hands it to the injected on_mode(mode,
# surface) seam BEFORE any fetched item submits (the flip governs the turn it
# rode in with) and stays alive whatever the seam or the payload does.

def test_requested_mode_handed_to_on_mode_before_items_submit(monkeypatch):
    events = []

    async def fake_fetch(cfg, tp, session_id):
        return {"items": [{"text": "do it", "surface": "telegram", "ts": 1}],
                "requested_mode": {"mode": "plan", "surface": "telegram"}}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        events.append(("submit", text))

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              on_mode=lambda m, s: events.append(("mode", m, s)),
                              interval=0.01),
           until=lambda: ("submit", "do it") in events)
    assert events[0] == ("mode", "plan", "telegram")   # mode first, then the turn
    assert events[1] == ("submit", "do it")


def test_requested_mode_absent_or_malformed_never_calls_on_mode(monkeypatch):
    fetches = []
    modes = []
    payloads = [{"items": []},                                   # old gateway shape
                {"items": [], "requested_mode": None},           # explicit null
                {"items": [], "requested_mode": "autopilot"},    # not a dict
                {"items": [], "requested_mode": {"surface": "telegram"}},  # no mode
                {"items": [{"text": "go", "surface": "telegram", "ts": 1}]}]

    async def fake_fetch(cfg, tp, session_id):
        fetches.append(1)
        return payloads[min(len(fetches), len(payloads)) - 1]

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    submitted = []

    async def submit(text, surface, steer_iid=""):
        submitted.append(text)

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              on_mode=lambda m, s: modes.append((m, s)),
                              interval=0.01),
           until=lambda: submitted)
    assert modes == []                                 # nothing well-formed arrived
    assert submitted == ["go"]                         # items still flow


def test_on_mode_error_never_kills_the_poller(monkeypatch):
    fetches = []

    async def fake_fetch(cfg, tp, session_id):
        fetches.append(1)
        if len(fetches) == 1:
            return {"items": [], "requested_mode": {"mode": "plan", "surface": "telegram"}}
        return {"items": [{"text": "still alive", "surface": "telegram", "ts": 2}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    submitted = []

    async def submit(text, surface, steer_iid=""):
        submitted.append(text)

    def bad_on_mode(mode, surface):
        raise RuntimeError("ui bug")

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              on_mode=bad_on_mode, interval=0.01),
           until=lambda: submitted)
    assert submitted == ["still alive"]                # the seam error cost one tick, not the poller


def test_requested_mode_without_on_mode_seam_is_ignored(monkeypatch):
    # Old wiring (no on_mode kwarg) against a new gateway: the request is
    # dropped silently — items keep flowing exactly as before.
    async def fake_fetch(cfg, tp, session_id):
        return {"items": [{"text": "go", "surface": "telegram", "ts": 1}],
                "requested_mode": {"mode": "autopilot", "surface": "telegram"}}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    submitted = []

    async def submit(text, surface, steer_iid=""):
        submitted.append(text)

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: submitted)
    assert submitted == ["go"]


# ── adaptive idle cadence (Task 12: 4s→30s after 5 quiet minutes) ────────────
# poll_idle_steer's sleep is the FIRST statement of the loop, so a fake
# asyncio.sleep both records the requested duration and drives a fake
# monotonic clock -- no real waiting, fully deterministic.

def test_adaptive_interval_relaxes_after_idle_and_resets_on_activity(monkeypatch):
    """Drive poll_idle_steer with a fake clock/sleep recorder: first ticks use
    4s; after 300 fake-idle seconds the recorded sleep is 30s; a submitted
    item resets the next sleep to 4s."""
    sleeps = []
    clock = {"t": 0.0}

    def fake_monotonic():
        return clock["t"]

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            clock["t"] = 301.0   # simulate 300+s of wall-clock idle between ticks
        if len(sleeps) >= 5:
            raise asyncio.CancelledError()

    monkeypatch.setattr(SP.asyncio, "sleep", fake_sleep)

    calls = {"n": 0}

    async def fake_fetch(cfg, tp, session_id):
        calls["n"] += 1
        if calls["n"] == 4:
            return {"items": [{"text": "resume", "surface": "telegram", "ts": 1}]}
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(SP.poll_idle_steer(
            _Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
            live_session_id=lambda: "marathon-u-r1", _monotonic=fake_monotonic))

    assert sleeps[:2] == [4.0, 4.0]      # idle-fresh cadence (_POLL_INTERVAL default)
    assert sleeps[2:4] == [30.0, 30.0]   # relaxed after 300 idle seconds
    assert sleeps[4] == 4.0              # a submitted item resets the cadence


# ── applied-mode report (T6.2): mode_getter → fetch_pending_steer(mode=) ─────

def test_mode_getter_threads_mode_into_fetch(monkeypatch):
    seen_modes = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_modes.append(kw.get("mode"))
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              mode_getter=lambda: "plan", interval=0.01),
           until=lambda: len(seen_modes) >= 2)
    assert seen_modes[0] == "plan"


def test_mode_getter_absent_never_passes_mode_kwarg(monkeypatch):
    # Old-style test doubles (and any real gateway call before this feature)
    # accept no `mode` kwarg at all -- omitted entirely with no mode_getter,
    # exactly like `client` when the repl doesn't own one.
    calls = {"n": 0}

    async def fake_fetch(cfg, tp, session_id):   # no **kw -- would TypeError if a kwarg leaked
        calls["n"] += 1
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: calls["n"] >= 2)
    assert calls["n"] >= 2   # ran clean -- no TypeError from a stray kwarg


def test_mode_getter_returning_empty_string_omits_mode_kwarg(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch(cfg, tp, session_id):   # no **kw
        calls["n"] += 1
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              mode_getter=lambda: "", interval=0.01),
           until=lambda: calls["n"] >= 2)
    assert calls["n"] >= 2


def test_mode_getter_read_fresh_every_tick_no_extra_poke_needed(monkeypatch):
    # T6.2 contract: a LOCAL mode change (Shift-Tab, /mode, a remote flip)
    # needs no immediate poke -- mode_getter is called fresh each tick, so
    # the very next poll (within one `interval`) reports the new value.
    current = {"mode": "default"}
    seen_modes = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_modes.append(kw.get("mode"))
        if len(seen_modes) == 2:
            current["mode"] = "autopilot"   # a mode change lands between ticks
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              mode_getter=lambda: current["mode"], interval=0.01),
           until=lambda: len(seen_modes) >= 3)
    assert seen_modes[:2] == ["default", "default"]
    assert seen_modes[2] == "autopilot"   # the very next tick already reports it


# ── W4c T3: label sync -- label_getter → fetch_pending_steer(label=) ────────

def test_label_getter_threads_label_into_fetch(monkeypatch):
    seen_labels = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_labels.append(kw.get("label"))
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              label_getter=lambda: "billing fix", interval=0.01),
           until=lambda: len(seen_labels) >= 2)
    assert seen_labels[0] == "billing fix"


def test_label_getter_absent_never_passes_label_kwarg(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch(cfg, tp, session_id):   # no **kw -- would TypeError if a kwarg leaked
        calls["n"] += 1
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: calls["n"] >= 2)
    assert calls["n"] >= 2   # ran clean -- no TypeError from a stray kwarg


def test_label_getter_returning_empty_string_omits_label_kwarg(monkeypatch):
    calls = {"n": 0}

    async def fake_fetch(cfg, tp, session_id):   # no **kw
        calls["n"] += 1
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              label_getter=lambda: "", interval=0.01),
           until=lambda: calls["n"] >= 2)
    assert calls["n"] >= 2


def test_label_getter_read_fresh_every_tick(monkeypatch):
    # Same contract as mode_getter: a rename lands within one poll tick,
    # no extra poke needed.
    current = {"label": "webbee"}
    seen_labels = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_labels.append(kw.get("label"))
        if len(seen_labels) == 2:
            current["label"] = "billing"   # a rename lands between ticks
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              label_getter=lambda: current["label"], interval=0.01),
           until=lambda: len(seen_labels) >= 3)
    assert seen_labels[:2] == ["webbee", "webbee"]
    assert seen_labels[2] == "billing"


def test_mode_and_label_getters_both_thread_independently(monkeypatch):
    seen = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen.append((kw.get("mode"), kw.get("label")))
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              mode_getter=lambda: "plan", label_getter=lambda: "billing",
                              interval=0.01),
           until=lambda: len(seen) >= 2)
    assert seen[0] == ("plan", "billing")


# ── per-slot stagger + slot_id threading (W4b T5) ────────────────────────────

def test_initial_delay_sleeps_once_before_the_first_tick(monkeypatch):
    # The repl staggers each new per-slot poller's start so several tabs
    # opened back-to-back don't all hit the gateway in the same instant --
    # `initial_delay` is slept EXACTLY once, before the loop's own cadence
    # sleep ever runs.
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError()

    monkeypatch.setattr(SP.asyncio, "sleep", fake_sleep)

    async def submit(text, surface, steer_iid=""):
        pass

    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(SP.poll_idle_steer(
            _Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
            live_session_id=lambda: "marathon-u-r1", initial_delay=2.0))

    assert sleeps[0] == 2.0                # the stagger, first
    assert sleeps[1] == SP._POLL_INTERVAL  # then the ordinary fast-cadence tick


def test_initial_delay_zero_never_sleeps_extra(monkeypatch):
    # Default (0.0, every existing caller) must stay byte-identical -- no
    # extra asyncio.sleep(0.0) call at all.
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 1:
            raise asyncio.CancelledError()

    monkeypatch.setattr(SP.asyncio, "sleep", fake_sleep)

    async def submit(text, surface, steer_iid=""):
        pass

    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(SP.poll_idle_steer(
            _Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
            live_session_id=lambda: "marathon-u-r1"))

    assert sleeps == [SP._POLL_INTERVAL]   # ONE sleep total, the ordinary tick


# ── attach-on-poll: the gateway's `attach` field → attach_turn seam ──────────
# The drain found NO items, but the polled session's stream tail holds an
# unanswered tool_request/confirm_request a marathon turn (woken elsewhere)
# already dispatched -- the poller hands it to `attach_turn`, same discipline
# as `submit` (runs inside this task, is_busy re-checked right before).

def test_attach_field_calls_attach_turn_once(monkeypatch):
    attached = []
    fetches = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        fetches.append(1)
        if len(fetches) == 1:
            return {"items": [], "attach": {"task_id": "t1", "last_id": "5-0", "kind": "tool"}}
        return {"items": []}  # served -- the gateway's tail is answered now

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        raise AssertionError("no items were fetched -- submit must not fire")

    async def attach_turn(attach):
        attached.append(attach)

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              attach_turn=attach_turn, interval=0.01),
           until=lambda: len(fetches) >= 3)
    assert attached == [{"task_id": "t1", "last_id": "5-0", "kind": "tool"}]


def test_attach_deferred_not_called_when_busy_right_before(monkeypatch):
    attached = []
    busy_answers = [False, True, False]  # top-gate, pre-attach(busy!), top-gate again

    async def fake_fetch(cfg, tp, session_id, **kw):
        return {"items": [], "attach": {"task_id": "t1", "last_id": "5-0", "kind": "tool"}}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    def is_busy():
        return busy_answers.pop(0) if busy_answers else False

    async def submit(text, surface, steer_iid=""):
        raise AssertionError("no items were fetched -- submit must not fire")

    async def attach_turn(attach):
        attached.append(attach)

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=is_busy,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              attach_turn=attach_turn, interval=0.01),
           until=lambda: attached)
    # Deferred on the FIRST tick (busy right before the call) -- called on
    # a LATER tick once idle again. Nothing lost, called exactly once.
    assert attached == [{"task_id": "t1", "last_id": "5-0", "kind": "tool"}]


def test_attach_field_ignored_without_attach_turn_seam(monkeypatch):
    # Old wiring (no attach_turn kwarg) against a new gateway: the field is
    # dropped silently, exactly like an unwired requested_mode -- no crash,
    # no attempt to call a None seam.
    fetches = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        fetches.append(1)
        return {"items": [], "attach": {"task_id": "t1", "last_id": "5-0", "kind": "tool"}}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        raise AssertionError("no items -- submit must not fire")

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              interval=0.01),
           until=lambda: len(fetches) >= 3)
    assert len(fetches) >= 3   # kept polling, never crashed on the unhandled field


def test_attach_absent_never_calls_attach_turn(monkeypatch):
    # Mutual exclusivity per the gateway contract (attach only set when the
    # drain found no items) -- but even if items ARE present, an absent
    # `attach` key must never call the seam.
    attached = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        return {"items": [{"text": "go", "surface": "telegram", "ts": 1}]}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    submitted = []

    async def submit(text, surface, steer_iid=""):
        submitted.append(text)

    async def attach_turn(attach):
        attached.append(attach)

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "marathon-u-r1",
                              attach_turn=attach_turn, interval=0.01),
           until=lambda: submitted)
    assert submitted == ["go"]
    assert attached == []


def test_slot_id_threaded_into_derivation_when_no_live_session_yet(monkeypatch):
    polled = []

    async def fake_fetch(cfg, tp, session_id):
        polled.append(session_id)
        return {"items": []}

    import webbee.thread as TH
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    _patch_identity(monkeypatch)

    async def submit(text, surface, steer_iid=""):
        pass

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace="/repo", is_busy=lambda: False,
                              submit=submit, live_session_id=lambda: "",
                              slot_id="ab12cd", interval=0.01),
           until=lambda: polled)
    assert polled[0] == "marathon-user-1-rab12cd34ef56-sab12cd"


def test_poll_wake_closes_idle_connections_and_resets_backoff(monkeypatch):
    """Points 2 & 3: poll_idle_steer closes idle connections on wake and resets failure backoff."""
    import webbee.http as H
    import webbee.thread as TH

    closed_idle = []
    sleeps = []
    clock = {"wall": 1000.0, "mono": 10.0}
    calls = {"n": 0}

    async def fake_close_idle(client):
        closed_idle.append(client)
        return 0

    monkeypatch.setattr(H, "close_idle_connections", fake_close_idle)

    async def fake_sleep(sec):
        sleeps.append(sec)
        if len(sleeps) == 3:
            # Simulate OS sleep before tick 3
            clock["wall"] += 120.0
            clock["mono"] += 1.0
        if len(sleeps) >= 4:
            raise asyncio.CancelledError()

    monkeypatch.setattr(SP.asyncio, "sleep", fake_sleep)

    async def fake_fetch(cfg, tp, session_id, **kw):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("transient")
        return {"items": []}

    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(text, surface, steer_iid=""):
        pass

    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(SP.poll_idle_steer(
            _Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
            live_session_id=lambda: "marathon-u-r1", client="shared-client",
            interval=4.0, _monotonic=lambda: clock["mono"], _wall=lambda: clock["wall"],
        ))

    assert closed_idle == ["shared-client"]
    # tick 1: 4.0 (fail -> failures=1), tick 2: 8.0 (fail -> failures=2),
    # tick 3: 16.0 (woke.check() -> failures=0, fetch ok), tick 4: 4.0 (backoff was reset)
    assert sleeps[:4] == [4.0, 8.0, 16.0, 4.0]


# ── inbox schema I v1: ack, redelivery ────────────────────────────────────────

def test_poll_with_ack_acks_when_the_kernel_accepts_the_turn_and_never_runs_a_redelivery_twice(monkeypatch):
    """Inbox schema I v1: the item stays in flight until acked; it is acked when the kernel accepted the turn (the
    start POST's 2xx), and a redelivered one (lost ack) is acked again but not run again."""
    import webbee.thread as TH
    queue = [{"items": [{"text": "push the fix", "surface": "telegram", "iid": "q.1"}]},
             {"items": [{"text": "push the fix", "surface": "telegram", "iid": "q.1", "redelivered": True,
                         "tries": 2}]},
             {"items": [{"text": "second", "surface": "panel", "iid": "q.2"}]}]
    seen_kw, acked, submitted = [], [], []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_kw.append(kw)
        return queue.pop(0) if queue else {"items": []}

    async def fake_ack(cfg, tp, session_id, iid, reader, **kw):
        acked.append((session_id, iid, reader.split(":")[0]))
        return True
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    monkeypatch.setattr(TH, "ack_pending_steer", fake_ack)

    async def submit(text, surface, steer_iid="", on_accepted=None):
        submitted.append((text, steer_iid))
        assert not any(a[1] == steer_iid for a in acked)       # nothing acked before the kernel took the turn
        await on_accepted()

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
                              live_session_id=lambda: "marathon-u-r1", interval=0.01, ack=True),
           until=lambda: len(submitted) >= 2)
    assert submitted == [("push the fix", "q.1"), ("second", "q.2")]
    assert acked == [("marathon-u-r1", "q.1", "webbee"), ("marathon-u-r1", "q.1", "webbee"),
                     ("marathon-u-r1", "q.2", "webbee")]
    assert seen_kw[0]["reader"].startswith("webbee:")


def test_a_turn_the_kernel_never_accepted_leaves_the_item_to_run_on_redelivery(monkeypatch):
    import webbee.thread as TH
    queue = [{"items": [{"text": "go", "surface": "telegram", "iid": "q.5"}]},
             {"items": [{"text": "go", "surface": "telegram", "iid": "q.5", "redelivered": True, "tries": 2}]}]
    acked, submitted = [], []

    async def fake_fetch(cfg, tp, session_id, **kw):
        return queue.pop(0) if queue else {"items": []}

    async def fake_ack(cfg, tp, session_id, iid, reader, **kw):
        acked.append(iid)
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    monkeypatch.setattr(TH, "ack_pending_steer", fake_ack)

    async def submit(text, surface, steer_iid="", on_accepted=None):
        submitted.append(steer_iid)
        if len(submitted) == 1:
            raise RuntimeError("start POST failed: 502")         # never accepted, never acked
        await on_accepted()
    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
                              live_session_id=lambda: "marathon-u-r1", interval=0.01, ack=True),
           until=lambda: len(submitted) >= 2)
    assert submitted == ["q.5", "q.5"] and acked == ["q.5"]


def test_poll_without_ack_sends_no_reader_and_acks_nothing(monkeypatch):
    import webbee.thread as TH
    seen_kw, submitted = [], []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_kw.append(kw)
        return {"items": [{"text": "x", "surface": "telegram", "iid": "q.9"}]}

    async def fake_ack(*a, **kw):
        raise AssertionError("acked without ack=True")
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    monkeypatch.setattr(TH, "ack_pending_steer", fake_ack)

    async def submit(text, surface, steer_iid=""):
        submitted.append(steer_iid)
    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
                              live_session_id=lambda: "marathon-u-r1", interval=0.01),
           until=lambda: submitted)
    assert submitted[0] == "q.9" and "reader" not in seen_kw[0]


def test_an_item_carries_its_channel_origin_and_no_surface_never_reads_as_telegram(monkeypatch):
    """G4: the origin is the channel's (person / peer / assignment / kernel), carried into the turn POST; an item with
    no surface is "remote", never dressed as the person's Telegram words."""
    import webbee.thread as TH
    queue = [{"items": [{"text": "check this", "iid": "q.11", "origin": "peer:mcp-u-abc"}]}]
    submitted = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        return queue.pop(0) if queue else {"items": []}

    async def fake_ack(*a, **kw):
        return True
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    monkeypatch.setattr(TH, "ack_pending_steer", fake_ack)

    async def submit(text, surface, steer_iid="", on_accepted=None, origin=""):
        submitted.append((surface, steer_iid, origin))
    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
                              live_session_id=lambda: "marathon-u-r1", interval=0.01, ack=True),
           until=lambda: submitted)
    assert submitted[0] == ("remote", "q.11", "peer:mcp-u-abc")


def test_a_late_answer_is_shown_and_acked_and_never_run_as_a_task(monkeypatch):
    """K2 (late_final): an item of kind "answered" is the late answer of an earlier turn -- shown as its correction,
    acked, never submitted; the poller asks for it with caps=late_final only when it can show it."""
    import webbee.thread as TH
    queue = [{"items": [{"kind": "answered", "text": "late words", "iid": "a.1", "turn_id": "t1"}]},
             {"items": [{"text": "next task", "surface": "panel", "iid": "q.9"}]}]
    seen_kw, acked, submitted, shown = [], [], [], []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_kw.append(kw)
        return queue.pop(0) if queue else {"items": []}

    async def fake_ack(cfg, tp, session_id, iid, reader, **kw):
        acked.append(iid)
        return True
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)
    monkeypatch.setattr(TH, "ack_pending_steer", fake_ack)

    async def submit(text, surface, steer_iid="", on_accepted=None):
        submitted.append(text)
        await on_accepted()

    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
                              live_session_id=lambda: "marathon-u-r1", interval=0.01, ack=True,
                              on_late_answer=lambda item: shown.append(item["text"])),
           until=lambda: len(submitted) >= 1)
    assert shown == ["late words"] and submitted == ["next task"] and acked == ["a.1", "q.9"]
    assert seen_kw[0]["caps"] == "late_final"


def test_a_poller_that_cannot_show_late_answers_does_not_ask_for_them(monkeypatch):
    import webbee.thread as TH
    seen_kw = []

    async def fake_fetch(cfg, tp, session_id, **kw):
        seen_kw.append(kw)
        return {"items": []}
    monkeypatch.setattr(TH, "fetch_pending_steer", fake_fetch)

    async def submit(*a, **kw): ...
    _drive(SP.poll_idle_steer(_Cfg(), _tp, workspace=".", is_busy=lambda: False, submit=submit,
                              live_session_id=lambda: "marathon-u-r1", interval=0.01, ack=True),
           until=lambda: len(seen_kw) >= 1)
    assert "caps" not in seen_kw[0]
