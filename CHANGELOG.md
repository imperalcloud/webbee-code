# Changelog

## 0.7.64

* Removed remaining `Guide` / `Гид` branding across terminal UI, i18n, and activity footers (Webbee only).
* Aligned background tasks (`/v1/tasks`) and agent rooms (`/v1/agents/rooms`) CLI clients with the canonical Auth Gateway contracts.

## 0.7.63

* Added rendering for steered `user_message` frames in terminal sessions and hardened code-index sync backoff on auth failures.
* Upgraded minimum dependencies to `imperal-sdk>=6.19.7` and `imperal-mcp>=0.9.39`.

## 0.7.62

* Hardened `webbee tools-serve` JSON-lines protocol stability for Desktop and Windows: added `{"ping": true}` liveness probe (advertised in `ready`), forced UTF-8 stdio, isolated protocol `stdout` from stray `print()` calls (routed to `stderr`), separated concurrent read and serialized write worker pools, bounded shadow git startup with async attach, and guarded writes against `BrokenPipeError`.
* Hardened Windows command execution in `LocalToolExecutor`: added `PYTHONUTF8=1`, `CREATE_NO_WINDOW`, and process-tree termination via `taskkill /F /T /PID` in `_stop_group`.
* Aligned terminal tool-result and ack delivery backoff (`_result_delays` ~85s, `_ack_delays`) with Desktop to survive gateway deploys and transient drops, and stopped retrying cleanly on HTTP `410` when a turn is already closed.

## 0.7.61

* Hardened terminal session refresh and SSE stream recovery on `imperal-sdk>=6.19.2` and `imperal-mcp>=0.9.38`: 401 retries now pass `stale_access_token` into single-flight token refresh to prevent double refresh and session revocation across concurrent processes.
* Unified explicit `webbee/<version>` `User-Agent` and canonical PoP/client headers across `active_sessions`, `session`, and `stream` requests.

## 0.7.60

* Unified zero-trust session refresh and cross-process token locking on canonical `imperal-sdk>=6.19.1` (`TokenManager`) and `imperal-mcp>=0.9.37`, eliminating duplicated refresh and retry logic in `webbee.tokens` and `webbee.stream`.
* Attached canonical `client_meta_headers` (`X-Imperal-*` device/surface/client/protocol identity) across token refresh and stream requests for consistent local/remote/cloud classification in unified live-agents views.

## 0.7.59

* Unified pending-steer and ack paths on canonical `imperal_sdk.steering` (`imperal-sdk>=6.19.0`) and raised `imperal-mcp>=0.9.36` for single-source PoP/PQ signing and 409/401 refresh taxonomy.
* Added canonical live-agents client metadata headers (`X-Surface`, `X-Client-Name`, `X-Device-Id`, `X-Device-Name`) on the single `webbee.http` transport so terminal sessions appear cleanly categorized across Panel, Desktop, and Mobile.
* Added canonical idle wake/poke attach handling (`kind="wake"`, `reason="agent_message"`) resuming from `AgentSession.last_stream_id` instead of `"0-0"` so waking a paused terminal never replays prior turns.

## 0.7.58

* Stabilized real-dock REPL tests on Windows CI: muted live `fetch_active_sessions` network lookup to dummy `http://x` in `_mute_dock_background_io` and added the missing `@_needs_posix_pipe_input` guard to `test_land_on_home_when_boot_replay_is_fresh_and_empty`.

## 0.7.57

* Unified zero-trust & post-quantum auth transport across all CLI HTTP calls: every gateway request goes through the single `webbee.http` client owner with automatic Ed25519 + ML-DSA-65 Proof-of-Possession (`X-Imperal-PoP`) and ML-KEM-768 binding via `imperal-mcp>=0.9.35`, eliminating duplicate `httpx.AsyncClient` and manual `Bearer` header logic.

## 0.7.56

* Unified lightweight `coding_context`: `repo_profile` sent in `coding_context` now carries only compact metadata (`languages`, counts, `repos`, `git_ref`, `test_hint_files`, `top_symbols`, `code_map`, `indexed_at`, `freshness`, `content_digest`) without heavy `endpoints` and `schemas` arrays (the full profile remains available on demand via `repo_profile` / `contract_slice` and vault sync).
* `webbee tools-serve` now advertises `"coding_context": true` and serves `{"coding_context": true}` over its JSONL RPC using the terminal's own `build_coding_context` + `detect_verify_cmd` and the runner's live code index, so Webbee Desktop shares the exact same context builder with zero logic duplication.

## 0.7.55

* `/login` says "Signed in" only when this attempt saved new credentials. Before, a code not approved in time with old credentials on disk said "Signed in as (signed in)." and nothing worked; now it says the real reason (for example "login expired") and to approve the code at the link within 10 minutes. A sign-in whose e-mail lookup failed says just "Signed in."

## 0.7.54

* Every call the executor runs carries its own facts by the same rule the shells' hooks use (`imperal_mcp.call_facts`): how long it took (`duration_ms`) and, for a write, whether it created the file (`created`). Needs imperal-mcp 0.9.34.

## 0.7.53

* Published by Trusted Publishing: no API token; every file on PyPI carries a PEP 740 attestation naming this repository and its publish workflow, so Webbee Desktop installs only a wheel proven to come from here.
* The release check runs macOS on its supported arm64 label, and its two macOS checks one after the other (a second one at the same time never got a machine and was dropped).

## 0.7.52

* `webbee tools-serve` also says which tools plan mode may run (`plan_safe`, the terminal's own read-only allowlist), so a client keeps plan mode closed: a tool that is not a read - a rollback included - is never run in plan mode.

## 0.7.51

* `webbee tools-serve`: this terminal's own tool executor for another client on the same computer (Webbee Desktop). The desktop starts it in the agent's folder and hands it every tool the cloud asks for, as JSON lines; the answers are the terminal's, and a tool added here is in the desktop at once. It runs the code index and graph, the time machine, page inspection, web search and reading and images like the terminal; a command that outlasts its wait becomes a job of the session, and the waited commands can be sent to the background - with the terminal session's own code. It says which tools change files and the path a write touched.

## 0.7.50

* Every turn names the local tools this terminal runs (`coding_context.client_tools`, from the one tool contract). The kernel ships the model only the local tools a client names and the ones it answers itself, so no client is ever asked for a tool it cannot run (live: the desktop agent was asked for `read_symbol`).

## 0.7.49

* The agent sees where the working repository is. Every turn now carries the map of the working folder's repositories and their git worktrees -- each main checkout with its branch, each copy (a `.scratch` lane, a branch tested apart from main) as a copy of its repository on its branch -- read with `git worktree list` on this machine. The kernel shows it to the model as one line, so a file and its copy in a worktree are one file on two branches, never "two objects", and the agent says plainly which checkout and branch it changes.

## 0.7.48

* Autopilot no longer approves a confirmation that needs the person. A request carrying a confirm code, a risk level of 2 or more, `requires_human`, `force_prompt` or a strict proof mode is asked of the person even in autopilot; everything the kernel left to autopilot is still approved without asking.
* A request waiting for the person is shown in the session, read-only, so it is visible before it is answered.
* The answer's footer shows the turn as charged: fresh input, cache read, cache write and output, the credits, and the service credits apart.

## 0.7.47

* Account isolation for local sessions and caches. Restored tabs (`tab_store`), remembered modes (`mode_store`), and synced code-index keys (`intel/service`) are now scoped by `imperal_id`; foreign or legacy account-blind entries are dropped, signing out or switching accounts clears in-memory identity and caches, and closed tabs without a saved draft are no longer resurrected on restart.
* Fixed duplicate `client_connected` attach loops. Remote/idle steer turns now run through the slot's single attach seam (`start_attach_in`) with unified `marathon-` session IDs and guaranteed SSE stream teardown, preventing parallel streams from fighting over the executor lease.
* Safe cross-drive and UNC paths on Windows. Tools, coding context, and code intelligence now use `imperal_sdk.paths.rel_within` so cross-mount paths or symlinks never crash with `ValueError: path is on mount ...`.
* Open plan items show what they still need (answer, waiter, or missing proof level) as sent by the kernel.
* Dependency bumps: requires `imperal-mcp>=0.9.31` and `imperal-sdk[universal-index]>=6.18.2`.

## 0.7.46

* The Guide is easy to tell apart. Its remark during the work now goes under its own star and colour (✧ Guide, violet) with its words in plain text; before, it was gray and read like a log line. Webbee's own words keep her gold ✦.

## 0.7.45

* Proof labels under the answer. Webbee names the capabilities `proof_labels` and `late_final`: the kernel teaches the labels (`[L1 read]`, `[L2 done]`, `[L3 checked]`, `[L4 live]`, `[unchecked]`) and checks them, and the answer ends with one quiet line, e.g. "proof: L3 checked 2 · L1 read 1", plus at most three labels it found wrong ("+N" for the rest). A headless run prints `proof: <line>` after `end:`. A turn the Guide checks strictly says so once, quietly.
* A late answer is never lost and never run. An answer that finished after Webbee had gone (window closed, network lost) waits in the session's inbox and is drawn on the next start as "a late answer to the earlier turn", with its proof; it is acknowledged and never started as a new task. Read from the stream instead, it is acknowledged there, so it is never shown twice.
* The turn no longer sends the `marathon` flag (the Guide picks the turn's shape); the project's own test command rides every turn.
* Tab worktrees are cleaned up. A second tab in the same repository gets its own worktree, locked by its Webbee; opening a tab removes the worktrees whose Webbee is gone, that hold no change and whose commit a branch keeps (a dirty one is never touched).
* Dependency bump: requires `imperal-mcp>=0.9.30`.

## 0.7.44

* The kernel's own calls fold into one quiet line. A call the kernel issues itself (its before/after evidence, the reality index, the code map's sync; marked `by: "kernel"`) is executed and answered like any call, but is never shown, priced or recorded as her step: one quiet "the kernel checked N" line comes before her next step or the answer. The list of probe markers in pricing is gone; the field is the one source.

## 0.7.43

* A Guide beat is the Guide's remark, not Webbee's own words: it is shown quietly under "Guide" instead of "✦ Webbee", and the same remark is shown once per turn.
* Dependency bump: requires `imperal-mcp>=0.9.29` -- the pre-call check sees every argument of a call (a sandbox switch or a masked secret is never silently allowed), plain reads come from the SDK's tool contract, the client's settings are served from the admin, and a stopped inbox watch releases its lease at once.

## 0.7.42

* The agents' inbox, exactly once: an idle Webbee takes a letter from another session with a lease and its own reader id, and acknowledges it as soon as the server accepted the turn. A letter not acknowledged is delivered again; one already accepted is never run twice. An older gateway ignores both and hands letters over as before.
* A picked-up letter says where it came from (the person's surface, another session, a room's assignment, or the system) and rides the turn with it; a letter with no surface is never dressed as the person's own words.
* Dependency bump: requires `imperal-mcp>=0.9.28`.

## 0.7.41

* One session, one executor: two Webbee windows in the same repository never run one session twice. Every process sends its own instance id (`X-Webbee-Instance`) on `/stream` and `/result`; the gateway keeps one executor per session, and a window that loses it gets a `superseded` notice, stops running tools and does not reconnect by itself. `/takeover` or Ctrl+R takes the session back explicitly.
* A second window in a repository no longer reopens the tabs another live window holds: each session is guarded by its own lock (`~/.cache/webbee/session-<id>.lock`), and the second window opens its own new tab and says why.
* Dependency bump: requires `imperal-mcp>=0.9.27`.

## 0.7.40

* Tandem rooms footer & modal (`/room`, `/tandem`): live room chip in the bottom toolbar (`не в тандеме` / `<Room> · <role>` / `комнаты недоступны`), interactive modal dialog with cached button widgets, clean hover highlights, mouse-tracking restoration on close, and full `-s<slot>` session synchronization with `/v1/agents/rooms`.
* Sleep/wake connection resilience: added `WakeDetector` (`wall - mono` drift), TCP keepalive socket options, and `close_idle_connections()` on wake across `http.py`, `stream.py`, `steer.py`, and `stallwatch.py` (ignoring OS sleep drift so wake never triggers a false stall dump), plus immediate reconnect without backoff penalty and raw SSE `: heartbeat` tracking (`_SILENCE_LIMIT_S = 75s`).
* Duplicate `tool_request` ack & retry: re-ack in-flight duplicate `tool_request` frames immediately in `AgentSession._serve_stream` and retry transient 5xx/401/network errors in `_post_ack` to support kernel `local-tool-ack-park-v1` across sleep/reconnects.
* Dependency bump: requires `imperal-mcp>=0.9.26` and `imperal-sdk[universal-index]>=6.17.1`.

## 0.7.39

* Direct turn start: send `"start_now": true` in `POST /v1/agent/sessions` so the gateway starts the workflow immediately instead of waiting for the first SSE connect (backward-compatible with older gateways).
* Shared keep-alive HTTP client in `AgentSession`: reuse the REPL's shared `httpx.AsyncClient` across `POST /v1/agent/sessions`, SSE streaming (with per-request `read=None` timeout), tool ack/result, mode switch, and stop to eliminate repeated TCP+TLS handshakes.

## 0.7.38

* First-words latency in turn footer: displays time to first visible words (`first X.Xs` / `отклик X.Xс`, compact `X.Xs/Y.Ys` on narrow terminals) alongside total turn duration, triggered by the first inline Guide remark or `answer_delta` chunk.
* Complete Guide & tier provenance on marathon turns: preserves `answered_by` and `model_tier` on `marathon_complete` and `marathon_paused` (including held milestone finals), adds localized `ack_steer` header badge (`got it` / `приняла`), and covers `k89`–`k92` flows with unit and golden tests across 60/80/120 columns.
* Faster turn start (~0.9s saved per turn): extracts `imperal_id` into `Account` from boot `/v1/auth/me`, caches it on `AgentSession`, passes it from slot creation, and clears/refreshes the cache on `/logout` and `/login` instead of issuing a fresh `whoami()` HTTP call on every turn.
* Dependency bump: requires `imperal-mcp>=0.9.25` and `imperal-sdk[universal-index]>=6.16.0` for structured agent thread parameters (`reply_to`, `about`, `expects`) in `message_session`.

## 0.7.37

* Inline Guide speech (`guide_inline`): renders live Guide remarks (`opening`, `beat`, `ack_steer`) directly inside the
  turn feed in Webbee's signature gold (`#bf8000`) instead of burying them in the bottom toolbar, with clean fallback
  promotion of live `answer_delta` lead-ins on older kernels.
* Brand gold & semantic tier/mode palette: restored Webbee gold (`#bf8000`) for brand headers and welcome banner while
  keeping orange (`#ea580c`) strictly for `warning` / waiting-on-you items; tinted thoughts, step lines, and turn footer
  provenance badges (`Guide` / `Smart` / `SuperSmart` / `UltraSmart`) by active model tier, tinted the user echo `❯`
  arrow by active execution mode (`default` / `plan` / `autopilot`), and surfaced inline elapsed time on slow steps (`>= 2s`).
* Parallel tool ack decoupling & faster `view_image`: decoupled tool execution from the SSE ack loop so concurrent
  read-tier calls never starve sibling acks, and skipped redundant `read_native` extraction in `view_image` when sending
  native vision images.
* Localization & timestamp polish: localized Russian footer credit units (`кр`) and preserved full `HH:MM:SS` timestamps
  in agent card headers.

## 0.7.36

* Unified terminal grid (`terminal-grid-v2`): every transcript message now renders on one borderless 7-block grid
  (`speech`, `question`, `error`, `step`, `external`, `job`, `kernel`) with zero vertical `│` box borders so drag-copy
  always copies clean text.
* Dual-contrast palette and color fallbacks: readable on both dark and light terminals (`brand` for Webbee speech,
  `warning` reserved exclusively for items waiting on you), with automatic 16-color ANSI and `NO_COLOR` fallbacks and
  strictly 1-cell-wide header glyphs that align cleanly at 60/80/120 columns.
* Single-language UI (`i18n`, `en` / `ru`): all chrome labels resolve consistently from `WEBBEE_LANG` -> saved
  preference -> account locale -> OS locale -> `en`, without mixing languages on one screen.
* Live answer streaming (`answer_delta`): interim answer deltas stream into a transient tail in the output pane and
  replace cleanly with the final block without duplication.
* Step details & cost/time hygiene: per-step duration and credit cost move into the expandable `▸ details` view and
  summarize in the turn footer; diffs, interactive consent/yes-no/payment cards, agent messages, background job cards,
  and kernel `/facts` blocks (`final.kernel_notes`, `client_version`, `client_capabilities`) all share the same grid.
* Browser & image vision upgrades: `view_image` fits images cleanly under the gateway/kernel size cap without broken
  placeholders, and `inspect_page` adds section maps plus focused `region`/`selector` and multi-width full-page capture.

## 0.7.35

* `/facts on|off`. The kernel's notes under an answer (what it checked and what it saw) are off by default and
  come back with `/facts on`; the choice is kept between runs. The line saying the kernel did not check an answer
  is always shown.
* Background jobs are at Webbee's hand from the first step, next to `bash`, and the session runs up to four of
  them at once (an admin setting): a long test run, a build or a wait goes to a job while she goes on.

## 0.7.34

* A command that outlasts its wait is no longer killed. When the time Webbee gave a command runs out, the command
  runs on as a background job of the session and she is told its number, so she goes on with other work and
  hears of its end. A test run cut a minute before its end used to start again from nothing. If the kernel cannot
  take the job, the command is stopped as before.

## 0.7.33

* The background strip. A narrow panel above the input shows the session's jobs on this machine: each running
  one with how long it has run, and one that ended in the last ten minutes. A click on a job prints its output
  so far, the ✕ of a running one ends it, a click on the head folds the strip to one line. It takes no room at
  all while the session has no job.
* The status line offers the background when it can really be done: a command Webbee has waited for longer than
  eight seconds shows "Ctrl+Z ⇢ run it in the background" in the hint's place.

## 0.7.32

* A step says what it is about. A call that names no file, pattern or command - a read of a stored output, a
  recall, a message, a job - shows its own short arguments instead of an empty line.
* A long command output read back in pages no longer looks like a loop: each page says which output it is and
  where it starts, and its result says which part came back ("chars 6000-12000 of 91234"). With the kernel
  release that shows these reads as steps.

## 0.7.31

* A message from another session that starts a turn on an idle terminal is shown as every agent message is:
  whole, under a head line with its length. It was printed on one line as `you [agent]: ...`, as if you had
  written it.

## 0.7.30

* You see what Webbee herself sends. A message she writes to another session is shown in her own terminal: to
  whom, the message as it was written, and - when the kernel did not let it through - that it was NOT sent and
  why (with the kernel release that tells the terminal of it).

## 0.7.29

* Background work on your machine, in full. A command Webbee is waiting for goes to the background with Ctrl+Z
  (or `/bg`): it is not restarted or touched - the wait ends, the command runs on as a job of the session and
  outlives the terminal. `/jobs` (Ctrl+O) lists the session's jobs, `/job N` shows a job's output so far,
  `/job N cancel` ends it. The status line counts what runs in the background.
* Webbee is told when a job ends, by the kernel itself - also for a job that ended while the terminal was closed:
  the next start reports it.
* Every shell command now writes its output to a file of its own folder instead of a pipe to the terminal, so a
  command that leaves a child running returns when it is done, not when the child closes its output.
* The version badge says "installed" or "is out" only of a version newer than the running one.
* Needs imperal-sdk 6.13.0.

## 0.7.28

* You see what she reads. A shell command that only reads is listed as "Read (shell)", a check as "Check" - by
  what the call itself says it does, not by the word "shell"; the kernel's own reads are named too ("Read Output",
  "Read Code", "Recall", "Read State").
* A message from another session is shown whole during a run: a head line with who wrote and how long it is, then
  the message as it was written (with the kernel release that carries it whole; an older kernel shows the first
  words as before).
* The envelope of such a message keeps a clear gap before the text in every terminal.
* Messages between sessions arrive whole in other shells too (imperal-mcp 0.9.23, raised here).

## 0.7.27

* The links of a big folder are resolved in seconds (imperal-sdk 6.10.1, raised here): the table was built in time
  that grew with files x references - measured on a synthetic folder of 12000 files, 52.81 s before and 0.14 s now.
  With 0.7.26 a read no longer waited for it; now `graph_slice` and `impact_of_change` answer in a big workspace too.

## 0.7.26

* A read never waits for the whole repository. The header of a read file ("used by ...") asked for the table of
  every resolved use of every file, built on the reading thread and built again after each change of the index: in
  a big workspace (a home folder) `read_file` stood for minutes, and the terminal - which runs one request at a
  time - answered nothing else. The table is now built on its own thread, one build at a time; a read takes what
  is ready. `graph_slice` and `impact_of_change` wait for it up to 40 s and then say that it is still being built.

## 0.7.25

* An image file is decoded through one guarded door: raster formats only (PNG, JPEG, GIF, WEBP, BMP) - never EPS,
  PS or PDF, which the image library hands to an interpreter - and never a canvas over 40 million pixels. Both
  places that read an image (showing it to the model, drawing it in the terminal) go through it.

## 0.7.24

* A result fits the door that takes it. The gateway takes a body of 1 MB while a result was cut at 4 MB, so a
  bigger one (an image of 860 KB as base64) came back 413 and never reached the model. The bound is now the door's
  (960 KB), and `view_image` sends an image over 600 KB smaller - whole, as JPEG, with its shown size named.
  Pillow is a dependency now.

## 0.7.23

* The terminal writes down where it stands when it stops answering. A watch outside its event loop notes two facts -
  the loop has not turned for 15 s, or one stage of a turn (running a tool, posting its result) has lasted 300 s -
  and then writes every thread's stack once to `~/.cache/webbee/stalls/stall-<time>-<pid>.txt` and says so in the
  terminal. `kill -USR1 <pid>` writes the same file on demand. Nothing is sent anywhere.

## 0.7.22

* Signing out by itself is closed in the shell (imperal-mcp 0.9.22, raised here): one token refresh at a time on a
  machine - the terminal, the MCP server, the watch and the hooks share one credentials file and no longer race
  each other into a revoked session; a token the gateway refused is asked for once, then you are told to sign in.
* The terminal says it took a command before it runs it. A request the kernel asks an acknowledgement for is
  answered at once; a request of another turn is neither run nor acknowledged. This becomes visible with the kernel
  release that asks: a command the terminal never took is then said in seconds instead of holding the session.

## 0.7.21

* The row under the input keeps one order whether a turn runs or not: who works (mode and model, both clickable),
  what happens now, what it cost, one hint. A count has its unit (`5 actions`), a long turn shows minutes, the spend
  is seen while she works. A narrow terminal drops whole parts in order and the row never runs past its width.
* One hint at a time, a new one every few seconds - never a list of them.
* The version badge is built from facts, not from a sentence (it said `v0.7.18 → 0.7.18 available`), and plays
  short phrases in turn: `v0.7.21` / `up to date`, `0.7.22 is out` / `click to upgrade`, `0.7.22 installed` /
  `restart to use it`. A new release is noticed within the hour, not the next day.
* Opening or closing an action never moves the page: the clicked line stays on its screen row.
* The notes line of a step (`learned` / `expect` / `need`) is cut to the width and opens whole on a click.
* Steps stand one empty line apart.

## 0.7.20

* A click on an action's line opens the whole of it in place - the full command or arguments and all of the result,
  on one grid between a head line and a closing rule; a second click closes it, line for line as it was. A long
  diff shows its head and opens the rest the same way.
* An action the server ran (an app's tool, a connection's command) opens with the kernel's record of it, asked for
  at the first open. It needs the kernel of 2026-11-26 or later; the kernel keeps a record for 24 hours, bounded.
* Copying gives the text, not the layout: a drag copies the selected piece without the gutter, the padding to the
  right and empty lines at either end, and keeps the indent that belongs to the text; a click on the head line of
  an opened block copies the whole action as plain text; a click on an answer's `Webbee` head copies the answer as
  it was written.

## 0.7.19

* Needs the kernel of 2026-11-26; imperal-mcp 0.9.21.
* She comments her actions: of each step you read the words written for you; the step's protocol lines
  (`learned` / `expect` / `need`) are one small line under them, a provider's own reasoning is not shown.
* A thought is shown on the live line while it is being written, once the kernel sends it so.
* A running local command is seen live: the newest line of its output is on the live line until it ends.
* The model tier has one path: `/model` and Ctrl+B both reach the session that is already running, as a mode
  switch does (the next step runs on the new model). Before, a switch made mid-run changed only the label.
* Voice: the request carries your live login (an expired token was sent and its refusal hidden); a recording that
  gave no words is not sent as a message, and you are told why - no microphone access, no credits, voice not
  enabled, the service could not recognise it.
* The field gate: a statement holds as far as its observation reaches.

## 0.7.18

* Needs the kernel of 2026-11-20 (the work that can wait); imperal-mcp 0.9.20 and imperal-sdk 6.7.1 as before.
* A run says how it ended - an answer, a question to you, or a stop by the kernel - and shows each its own way; a
  headless run prints `end: answer | question | brake` as its last line.
* A stop is never one line: it shows why in plain words, what is proven, the item the work stands on with what was
  tried there, and what waits on you. A question shows the same facts under its text.
* The answer that precedes a stop is shown (the interactive terminal skipped it).
* The result of a write or a command says what snapshot stands behind it: its number and what it does not cover, or
  that there is none and why.
* A stopped run holds nothing: your next message in the same folder continues the same task.

## 0.7.17

* Needs imperal-mcp 0.9.20 and imperal-sdk 6.7.1 (the truth architecture, spec 2026-11-14).
* `webbee --once "task"`: one headless turn -- the result and its events on stdout, an exit code.
* Tools under the one contract's names (`checkpoint_diff`, `checkpoint_rollback`, `grep_code`, `check_syntax`); `root`
  works for every code tool (a subfolder's own index); a checkpoint belongs to its folder.
* read_file honours offset/limit on any file; a secret file is shown by its form -- keys with every value masked, key
  material as its line count.
* grep_code: a bad pattern is a clear error; one local search with imperal-mcp.
* bash runs in bash where there is one (on Debian/Ubuntu /bin/sh is dash: `${PIPESTATUS[0]}` failed); on Windows
  in Git for Windows' bash when it is installed (never WSL's), else cmd.exe as before.
* Checkpoints are the files' bytes: no line-ending conversion whatever `core.autocrlf` says (a rolled-back file
  came back with CRLF on Windows).
* A checkpoint id of digits only (a short commit id with no letter, ~4% of them) is found, never read as cp-N.
* Lines counted by the SDK (`wc -l`).
* No embedder on the client (model2vec and numpy left): the vault embeds with one multilingual model.
* The index cache: one folder per repository (`~/.cache/webbee/index`); the old `~/.cache/webbee/intel` is removed
  once and each repository indexed again once.
* On exit the code-sync thread stops.

## 0.7.16

* Needs imperal-mcp 0.9.19 (Windows sign-in fixes).
* Windows: a connection the server closed no longer stops the terminal on "Unhandled exception in event loop ...
  [WinError 10054] ... Press ENTER to continue" -- the dock runs without prompt_toolkit's own loop handler; a reset,
  aborted or broken connection is dropped, any other loop exception goes to webbee.log, never over the screen.
* /login: an error inside the sign-in is said ("Sign-in failed: ... run /login again"), never an unhandled exception; a
  sign-in whose tokens were saved counts as signed in even when a later call broke; Home's account, wallet and
  sessions are filled again right after it -- no restart needed.
* Versions said right on every system ("a newer webbee is out" to someone on the newest):
  - "vX is installed, restart webbee" read the version from the package metadata -- a left-over older install ahead
    of the real one on sys.path (a user site-packages on Windows) named its version for good; it reads the running
    package's own file now.
  - the "available" notice reads the newest release where the start's self-upgrade and `pipx`/`uv tool upgrade`
    install from (the `stable` branch; PyPI only without git), so the two never disagree.
  - the upgrade command shown is the one for this install (uv, pipx, or `"<python>" -m pip install -U webbee`).
  - a version with a suffix (rc, dev, +local) is read by its numbers, never as "older than everything".
  - Windows: the self-upgrade of a pip / pipx install moves the running webbee.exe aside first (it cannot be
    overwritten while it runs) and puts it back if the install fails; launchers left aside are removed at a later
    start.
  - a uv receipt on the release branch is read however that uv writes the ref (`?rev=`, `@`, `#`).

## 0.7.15

* Needs imperal-sdk 6.6.1 and imperal-mcp 0.9.16 (the imperal-mcp 0.9.15 field test, report 2, fixed in every layer).
* read_file: a window asked of a small file that is returned whole says so (`window_applied`, `asked_window`).
* bash: a failed command's exit code is in its text (`[exit 128]`).
* rollback: refused, with the list, when it would overwrite files in nested repositories or files this session did not
  write; `paths=[...]` restores only those files, `allow_nested=true` the nested ones too.
* Code tools honour `root` (search narrowed to it, other answers say what they cover) or refuse one that is not there.

## 0.7.14

* Needs imperal-sdk 6.6.0 and imperal-mcp 0.9.15 (the imperal-mcp 0.9.14 field test, fixed in every layer).
* Search answers carry each symbol's doc; a symbol also matches when every word of the query is in its doc, in any
  language, so a Russian docstring is found by a Russian query.
* A query mostly in a script the English-only embedding cannot read gets no vector arm: any two Russian texts scored
  about 0.88 alike, and unrelated code came back first.
* Cache schema 6: symbols carry their doc, and arrow functions inside components are symbols (sdk EXTRACTOR_VERSION 5).

## 0.7.13

* Needs imperal-mcp 0.9.12: a subagent's calls go to their own kernel session, never the parent's task facts.
* A window asked of a file already read whole and unchanged is only that window: the whole file is already in FILES
  YOU READ (before, 14 windows of one 1605-line file came back whole 14 times).
* The same day's kernel: one general judge reads every claim of an answer beside the facts that hold it (shown,
  contradicted, not shown; any language), and a general step review tells the agent in DECISION whether its last
  steps lead on, which conclusion its own outputs do not support, which decision the work waits on and what it
  repeats.

## 0.7.12

* Needs imperal-mcp 0.9.9: impact answers list the code of every repository before tests, never cut the query echo,
  give the real totals and list one file once; command-line passwords are redacted.
* The time machine says when it stops (in the tool result and webbee.log) and tries again every 20 changes; a folder
  replaced by a symlink no longer breaks every snapshot after it.
* A command that sweeps, reads or writes ~/.ssh is not run: the agent is told to ask the user.
* New tool `append_file`: text added to the end of a file on a new line, no anchor (the kernel offers it from its
  next release).

## 0.7.11

* Needs imperal-mcp 0.9.8: `contract_slice` lists only the endpoints a symbol reaches, with no substring matches.
* The same day's vault and gateway: one file's callers are each a user (schema 12), the vault resolves links off its
  event loop, and the gateway waits for a code answer up to 30 s instead of 3 s. A restart that syncs many repos
  no longer leaves a folder's repos reading "no synced copy".

## 0.7.10

* Needs imperal-mcp 0.9.7: from a folder of repositories, the MCP's search and orient answers follow one order
  (an exact name, then the vault's score), and impact keeps the vault's `changed_together` list and count.

## 0.7.9

Field report 06.11 #3 (a folder of nine repositories on Kubuntu):
* A failed `checkpoint` says why: the 30 s budget of a big folder, or git's own error. Before, every failure read
  "checkpoint failed (shadow git error)".
* An upgrade while a session runs (pipx, uv, another terminal) is shown in the toolbar until you restart webbee.
  Before, the old process ran on and `webbee --version` read the new one from disk.
* Needs imperal-mcp 0.9.6 and imperal-sdk 6.5.3. With them, `contract_slice` reaches endpoints through their
  handlers' calls, and `graph_slice` / `contract_slice` work at a folder of repositories.
* The kernel side of the same report: co-changed files stand apart from real users in `impact_of_change`,
  `search_code` follows one score, `orient` shows matches first, repository rows are named, `contract_slice` is in
  the agent's tools, and `checkpoint` / `diff` / `rollback` come with the code tools.

## 0.7.8

* The webbee beside the shell's imperal-mcp (its code tools) follows webbee's releases. Live: webbee 0.7.7 was out,
  imperal-mcp had no new release, and its environment kept webbee 0.7.6 because only imperal-mcp's version was
  compared.

## 0.7.7

* `pipx reinstall webbee` brings the newest release for real (live check of 0.7.6: it still gave 0.7.5).
  * imperal-mcp is installed beside webbee without its code extra. The extra requires webbee, and on a reinstall
    pipx (uv backend) took that webbee from PyPI over the git one while PyPI's index still showed the release before.
    webbee's own dependencies already bring what the extra holds.
  * An install recorded with that extra is moved once onto the corrected record.

## 0.7.6

* **Always the newest release, from git** (06.11: `pipx reinstall webbee` put back 0.6.7 while 0.7.5 was out).
  * pipx and uv install again what they recorded. The upgrade at the start had recorded a release's own wheel
    address, so a reinstall went back to that release.
  * webbee, imperal-mcp and imperal-sdk now come from their repositories' `stable` branch, which each release's CI
    moves to its tag. The newest release is read from git itself (the tag `stable` stands on), never from an index
    that trails it.
  * What pipx / uv record is the branch: `pipx reinstall`, `pipx upgrade --include-injected` and `uv tool upgrade`
    bring the newest release. An install still recorded by a version is moved onto the branch once, even on the
    newest release.
  * `install.sh` installs from the branch too. No git, GitHub out of reach, or the light install of Python 3.7-3.9:
    PyPI, as before.

## 0.7.5

* Needs imperal-mcp 0.9.5:
  * a question from a folder of repositories asks them at once;
  * a repository that did not answer is named, never read as "not a definition".

## 0.7.4

* An impact's second step follows only the definition that uses the symbol (imperal-sdk 6.5.2): a module-level use
  is never "the whole file".
* Needs imperal-mcp 0.9.4 and imperal-sdk 6.5.2.

## 0.7.3

* **A folder of repositories is a folder** (second 06.11 report).
  * Repositories nested deeper (`core/<repo>`, `modules/<repo>`) are found, up to four levels.
  * Each repository syncs on its own, even when the folder's top holds loose scripts or a manifest. Before, the
    whole folder was one 670-file project.
  * Imports are resolved inside each repository first; a package another repository provides is linked to it.
* **The cloud graph answers from the first minute.**
  * While the session's first sync runs, the vault answers with the keys it confirmed last time, and the answer
    says so.
  * "pending" ends with that first run. Before, every tool call queued a sync and the kernel always met one running.
* **Facts, not names.**
  * The `read_file` header lists only the files whose references resolve to the file (it said "used by
    check-paths-agree.py, +50 more").
  * `graph_slice` callers are the real calls, with line and caller.
  * `impact_of_change` says in one sentence what it found, including name-only matches as unproven.
* Python members resolve through typed locals, `self` attributes and return annotations.
* Needs imperal-mcp 0.9.3 and imperal-sdk 6.5.1.

## 0.7.2

* **The code graph answers correctly** (06.11 report):
  * `impact_of_change` lists the files that really use a symbol, with the line, the user and the depth. A
    function nobody calls had answered 481 unrelated files.
  * Files that only share the name are listed apart under `by_name`.
  * An unknown symbol is reported as such, never as "0 users".
* **Every major language is linked**:
  * Go, Rust, Java, Kotlin, C#, PHP, Ruby;
  * TS/JS monorepos (workspace packages, tsconfig `extends`, default exports, CommonJS, `.mts/.cts`);
  * Vue, Svelte and Astro components;
  * members through typed fields, constructors and return types.
* **Projects of every ecosystem** are recognised (`Cargo.toml`, `go.mod`, `pom.xml`, `*.csproj`, `composer.json`,
  `Gemfile` ...), locally and on servers.
* `.gitignore` rules apply in folders without git and on machines without a git binary (Windows).
* Needs imperal-mcp 0.9.2 and imperal-sdk 6.5.0.

## 0.7.1

* **A missing code index says why**: when the index did not start (a failure while building it, or it is turned off),
  `impact_of_change`, `graph_slice` and the other code-map tools now name the real reason instead of the wrong
  "install webbee[intel]" -- the index has shipped in the base install since 0.7.0, there is nothing to install.
* Needs imperal-mcp 0.9.1 (install commands that work on Debian 12+, Ubuntu 23.04+ and Homebrew: `pipx` / `uv tool`).

## 0.7.0

* **The local index takes any folder and every file kind**: open webbee in a home folder, a folder of contracts or a
  Kotlin app - code in 20+ languages, documents (DOCX, PDF, ODT, legacy DOC, Markdown, HTML), sheets (XLSX, CSV),
  slides, mail (EML, MBOX) and image metadata are indexed. The folder you work in is indexed first, then what changed
  in the last 30 days, then the rest; a big folder builds in a process pool.
* **Only code leaves the machine**: what the vault may get is unchanged - code and resolution configs. Documents, mail
  and sheets stay in the local index.
* **Never read**: secrets by name, keychains, `.gnupg`, browser profiles, wallets, VPN and cloud credential files, iCloud
  placeholders (reading one would download it) and app packages (`.photoslibrary`, `.app`). A secret written later
  is never read either.
* **Changes found by checksums, not by rescanning**: every indexed folder has a checksum tree - one hash per directory
  over the size and time of what is inside (`webbee.intel.tree`). A start from the cache and every refresh compare the
  trees top down and skip an unchanged directory whole; a git repository is checked through git (HEAD, `git status`
  and the stats of the files it names) with no walk at all. Measured on a folder of 7 repositories (1862 files): a
  start from the cache 0.3 s, a refresh with nothing changed 0.17 s, one edited file found in 0.21 s comparing 19
  directories. `IntelService.load_or_build()`, `refresh()`, `checksum()`.
* **One listing** for the build, the cache check and every refresh (`_index_listing`): a `.gitignore`'d file of a
  repository is never read, links and anything but a regular file are skipped.
* The cache keeps each file's kind (a document was read back as code after a restart) and a folder without git is
  cached too (it was indexed from scratch at every start). Cache schema 5.
* A stuck file never stops a build: documents and big sets are built in a process pool of at most 4 processes; a job
  that runs past its time (or whose process dies) is killed and its files retried one by one, a file still stuck is
  skipped and counted as `timeout` in `progress()`.
* **A server's code is read on the server**: `remote_read` (a file's lines, at most 2 MB, never a secret by its
  name or where a link leads, never outside the repo) and `remote_grep` (`git grep` there, else `grep -r`; code files
  only) over your own ssh (`BatchMode`, never a prompt). The vault holds the code index, never the code.
* **Login survives a non-JSON answer**: the device login's token poll crashed on a balancer's page
  (`JSONDecodeError`); it now keeps polling (the fix lives in `imperal-mcp` 0.9.0, now the floor).
* Needs `imperal-sdk` 6.4.1 with its `universal-index` extra and `imperal-mcp` 0.9.0 (pulled in).

## 0.6.19

* **Another agent's message to a running session stays on screen**: it printed only as a queue-panel row that left the
  moment the turn took it (seconds) -- Claude's follow-ups to a running marathon were never seen. It now also prints
  one kept line, `✉ [agent] Claude (imperal-mcp): ...`, once per message.

## 0.6.18

* **A file is read whole -- up to 5000 lines**: a window asked of a file that fits answers with the whole file (the
  header names the window that was asked); only a code file over 5000 lines answers with its outline first. Before,
  a 592-line file was read ~40 times in 35-70 line windows and edited from a stale memory of it. The kernel keeps
  every file read whole in the step's cached head, so a file read once costs the cached rate on every later step.

## 0.6.17

* **The code map follows what changed and what the cloud confirmed -- never a clock**: every tool call compares each
  repository's files (path, size, time) with the listing the code map last confirmed, and only a repository that
  changed is sent. An unchanged repository costs a local listing, no cloud call (a folder of 7 repositories: 0.16 s
  instead of 18-25 s of cloud round trips with nothing changed).
* **intel_sync shows a cross only when the sync failed**: the kernel's sync request waits for its own sync to end and
  answers with what the cloud took -- no more "sync busy" after a fixed wait while the sync went on fine; the first
  sync of a big workspace answers "pending" (the local index answers meanwhile), not a failure.
* Tests never write into your `~/.cache/webbee/webbee.log`.

## 0.6.16

* **The time machine covers every repository you work in**: a checkpoint holds the files of nested repositories (a
  folder of repositories, a repository inside a repository, at any depth) and a rollback restores them -- it used to
  hold none of them and say "restored". Every checkpoint and rollback names what it did not cover and why
  (too large, a virtualenv, a repository git cannot list); the user's own `.git` is never touched; a snapshot has
  a time budget and leaves dependency and cache folders out.
* **Esc stops the command**: a stop ends the running command and every process it started, instead of letting a
  deploy or a migration run on for up to an hour.
* **A tool never runs twice after a reconnect**: each result is kept (the newest 64 per session, the user's own
  files) before it is sent; a request the kernel sends again after a crash or a reconnect gets the kept result, and
  a change cut off mid-run is answered "outcome unknown -- not run again".
* **A result is delivered or the turn is told**: only a 2xx counts as delivered; an expired token is refreshed and
  the result sent again; a refused result (too large, invalid) is replaced by a short honest one under the same
  request, so the turn never waits for the kernel's timeout; a result is capped at 4 MB.
* **A file keeps its line endings and is never left half-written**: a CRLF file stays CRLF, an LF file stays LF;
  every write goes to a temporary file and is renamed into place, keeping the file's mode.
* **The local index follows the disk**: after a restart the files changed while Webbee was closed are re-read (by
  their size and time), deleted ones dropped, new ones added; the cache is saved after changes and at exit; the
  index says when it is not fresh (the file watcher ended) and why. One sync worker merges pending changes instead
  of a thread per change; a sync request answers within 20 s.
* **A failed self-update is rolled back**: a new release that does not start is replaced by the previous one with
  the same installer; a dead updater's lock is taken at once, a live one is waited 2 minutes at most.
* **Plan mode runs only the tools that read**, on this side too; kernel silence is told after 10 minutes, and the
  stream backs off before reconnecting.

## 0.6.15

* **The cloud code map stays fresh while you work**: every tool call checks when the workspace last reached the code
  map, and past 5 minutes it syncs again in the background (a full listing; only what changed is sent) -- a shell
  edit, a `git pull` or a failed start sync no longer leaves the map days old (live: a repository's map was 5 days
  old while its sessions worked). A folder of repositories syncs each of them.
* **A failed sync says why**: the reason reaches the kernel's sync answer and the repo profile (`code_map`) instead
  of a stderr line that corrupted the screen; Webbee's own log goes to `~/.cache/webbee/webbee.log`.
* **What the code map is sent**: in a git repository the files git tracks or would track -- a `.gitignore`'d file
  (generated code, a local config with keys) never reaches the cloud; only code files count toward the 20 000-file
  bound, and a listing past it is sent as partial, so the map never drops the files it did not name.
* **An edit that misses shows where the text is now**: "old string not found" comes with the closest place in the
  file, its current lines numbered, how alike it is and the first line that differs (or "different whitespace").
* **Long command output keeps its end**: the head and the tail are shown, so a test run's summary is never cut off.
* **A command that times out stops whole**: the command and every process it started are stopped, and what it printed
  until then comes back; stderr is shown where it was printed; one stray byte no longer turns UTF-8 output into
  mojibake.
* `glob` stays inside the workspace and answers at most 2 000 paths; a file written from a sub-folder launch is
  re-indexed under the repository's root.
* imperal-mcp 0.8.12 at least.

## 0.6.14

* imperal-mcp 0.8.10 at least: an agent in another shell sees your running turn (state_lens(conversation=...)).

## 0.6.13

* imperal-mcp 0.8.9 at least: a connection id (a UUID) is never masked as a phone in what the shell's hooks record.

## 0.6.12

* **A message from another agent starts your turn**: with the terminal open and no turn running, a message another
  agent sends to this session (Claude through imperal-mcp, another Webbee) is picked up by the idle poll and starts a
  turn -- shown as the agent's words, journaled as theirs, never as yours and never as your task. Needs imperal-mcp
  0.8.8 (`imperal-mcp watch` brings your answers to the other agent the same way).

## 0.6.11

* **A checkpoint names its paths whole**: the first changed path no longer loses its first letter
  ("mperal_kernel/..." for "imperal_kernel/...") -- found by Webbee, fixed with Claude through message_session.

## 0.6.10

* **Webbee and an agent in another shell work together**: `message_session` writes to another session of yours that
  is working now (`live_sessions` names them) -- read there as an agent's words, never yours: it approves nothing and
  changes no task. A message reaches Webbee at the next step of a turn you run; it never starts a turn by itself.
* imperal-mcp 0.8.6 at least.

## 0.6.9

* imperal-mcp 0.8.5 at least: a server's repo that cannot be answered says why; parallel code questions never mix
  their freshness; a change's second-depth users are real ones.

## 0.6.8

* **Autopilot asks nothing**: the coding mode rides every turn, and a switch (Shift-Tab, /mode, a remote flip) reaches
  the running session at once -- in autopilot the kernel sends no consent request at all, so no turn waits for one.
  A production release still runs only on your own words.
* **A server's repo is synced only where it is**: a folder that does not exist, or is in no repository, is refused at
  once (a wrong path walked `/home` for half an hour), and the repo's HEAD is read in a few small reads.
* imperal-mcp 0.8.4 at least.

## 0.6.7

* **The OS's file-watch limit never crashes webbee**: on a large tree (Linux `fs.inotify.max_user_watches`, a repo with
  `node_modules`) the live re-index polls the tree every 3 s instead of dying, and the watcher's end is always
  collected -- no "Task exception was never retrieved" when webbee quits.

## 0.6.6

* **The upgrade's lock is the user's own**: it lives in webbee's data folder (only this user can write it), never in
  the shared temp folder where another user could hold every upgrade back; a lock another user made is ignored.

## 0.6.5

* **Two webbees started together never break the install**: the upgrade at the start runs one at a time (a lock per
  user); the second start waits for the first and starts on the release it installed. A pipx install is upgraded in
  place (`pipx runpip`), never deleted and built again; the new release must import before webbee starts on it, else
  it is installed once more (live 2026-10-25: a start in the middle of another's reinstall failed on
  `No module named 'pygments.styles'`).

## 0.6.4

* **imperal-mcp 0.8.3 at least**: the prompt hook's frame is composed by the kernel to the size the shell keeps.
  Works with the kernel's package 0.8.5 of 2026-10-25: a run started in the background is proven by the read of its
  log, every parallel call keeps its result, an expectation is checked on the whole answer, the conversation lens holds
  the request being worked on, WORLD takes the code map's commit and leaves old facts of a machine out.

## 0.6.3

* **imperal-mcp 0.8.2 at least**: a shell command reaches the kernel with the folder it ran in, so the frame places a
  `git` run without its own `cd` in the right repository. Works with the kernel of 2026-10-25 (package 0.8.4): memory
  lookups are reads, parallel calls each keep their part of the history, one step numbering, WORLD's HEAD checked
  against the code map.

## 0.6.2

* **The upgrade at the start installs a release the moment it is out**: by its wheel's address on PyPI's file host
  (the index pages trail a release by minutes), past every install cache.

## 0.6.1

* **The upgrade at the start finds a release minutes old**: it reads past pip's / uv's index cache (before, a fresh
  release stayed invisible until the cache expired).

## 0.6.0

* **The newest release before every start** (since 0.5.14) -- now never a needless reinstall: imperal-mcp's code extra
  is asked twice before it is reinstalled, and an install that does not answer is left as it is.

## 0.5.14

* **The newest release before the start**: webbee first upgrades itself (by the tool that installed it -- uv, pipx,
  pip, or the light install of an old Python) and starts again on the new release, then brings imperal-mcp, the server
  your other shells run, to its newest release with its code extra (installed when missing, from git when PyPI is out
  of reach). Offline it starts at once; `WEBBEE_NO_AUTOUPDATE=1` switches it off. `pip install -U webbee` brings
  imperal-mcp 0.8.1 or newer with it.
* **The kernel knows your system**: the coding context names it, so the kernel's probes fit it (macOS, Linux, Windows).
* **A folder of repositories names them**: the repo profile of a folder that is no repository itself carries its
  repositories; the kernel shows "this folder is not one repository -- it holds N: ..." instead of one profile mixed
  from all of them (an empty `git:` and symbols drawn from the whole folder).

## 0.5.13

* **The kernel's own probes are shown free**: the evidence and reality probes the kernel runs to keep its memory
  honest are its own work -- they no longer show an estimated cost in the step list (they were never charged).

## 0.5.12

* **A folder of repositories syncs each one**: webbee opened in a folder that is no repository itself (a folder of
  projects) syncs every sub-folder with its own `.git` into the code graph under its own key, and a change sends only
  the repository it touched. Folders without `.git` (photos, documents) are never sent; no more failed code sync on
  every step.

## 0.5.11

* **Only a repository reaches the code graph**: a folder with neither `.git` nor a project manifest at its root
  (`pyproject.toml`, `package.json`, `setup.py`, `requirements.txt`, `tsconfig.json` ...) is never synced whole --
  opening webbee in a home folder or a folder of projects no longer sends every file in it; the repositories inside
  are synced one by one when the work is in them.

## 0.5.10

* **One machine id per machine**: on macOS the id the code catalog keys a machine by is now the hardware UUID. Python
  3.12 there could not read the network address and returned a random one per process, so every start of webbee or
  imperal-mcp registered a new machine and synced the repo again. Linux keeps `/etc/machine-id`, Windows uses
  `MachineGuid`; a random address is never used.

## 0.5.9

* **Code questions about your local repo go to the exact code graph in your Imperal vault**: on the kernel's request
  webbee syncs the repo it works in (`intel_sync_local`) and the kernel asks the vault by that repo's key -- who
  calls what by scope rules, uses inside the same file, tests counted apart. When the vault cannot be reached the
  old local index answers and says so (`coarse`).
* **A remote repo is known by its real path** (a symlinked deploy folder is never synced as a second repo), and a
  code question never waits behind a repo's first sync.
* **Checkpoints name the paths they changed** -- what imperal-mcp's frame measures an agent's edits by.
* **Voice**: the recorder stops with its window -- no orphaned ffmpeg filling the disk.

## 0.5.8

* **README**: the supported Python versions (3.7 – 3.14) at the top of the page.

## 0.5.7

* **The one-time Python 3.12 setup cannot be steered by the folder it starts in**: uv now runs with
  `--no-config` from the launcher's own folder, so a `uv.toml`, `pyproject.toml` or `.python-version` in
  someone's repository can no longer pick the package index or the interpreter for the runtime.

## 0.5.6

* **`pip install webbee` works on Python 3.7, 3.8 and 3.9** (macOS ships 3.9): webbee's dependencies need
  3.10+, so on an older Python the install is light and the `webbee` command (`webbee/_launch.py`, standard
  library only, 3.7 syntax) sets up the same release on its own Python 3.12 once with uv, then hands over.
  It is the full webbee -- code index and search by meaning included. uv comes as a wheel on 3.8+; on 3.7
  the launcher downloads uv's release build from GitHub and checks its published SHA-256. On 3.10+ nothing
  changes. Checked on clean Python 3.7 (arm64, x86_64), 3.8, 3.9 (incl. macOS's own with pip 21) and 3.12.
* **README**: one install section for every Python, and the errors people actually hit.

## 0.5.5

* **Installs on Python 3.10 again**: pip and pipx stopped with "conflicting dependencies / ResolutionImpossible"
  because imperal-mcp up to 0.5.6 required Python 3.11 -- Ubuntu 22.04 and Pop!_OS 22.04 ship 3.10. webbee now
  needs imperal-mcp >= 0.5.7, which runs on 3.10.
* **`/exit` no longer hangs on Python 3.10**: the steer poller asked `Task.cancelling()` (3.11+) whether a
  turn had swallowed its cancel; on 3.10 the call failed, the poller kept looping and the terminal never
  closed. A submitted turn now runs as its own task the poller waits on, so the cancel always reaches the
  poller -- one path for every Python.
* **Python 3.10 is the stated floor** (was 3.9, which no dependency set could satisfy): an older Python now gets
  pip's plain "requires a different Python" instead of a dependency conflict.
* **README installs through uv first** (it brings its own Python) and lists the install errors people hit.

## 0.5.4

* **Code search by meaning for repos synced before**: imperal-sdk >= 6.3.6 tells the code map this client
  embeds, so the map asks once for the files it holds without vectors -- a repo first synced without them stayed
  "semantic: off" and only matched names.

## 0.5.3

* **grep finds lines in a single file**: a grep whose path is one file searched nothing and answered
  "(no matches)" -- the agent concluded things were missing that were there.
* **The connection survives sleep and network changes**: sockets carry TCP keepalive (a connection that died
  while the laptop slept is found dead in about a minute instead of hanging the stream), idle pooled
  connections expire after 30s, and the stream reconnects at once after a wake.
* **The tab bar never vanishes**: it is one fixed row that never wraps or scrolls; a broken terminal size
  falls back to sane bounds.
* **A UI that fails to start says why** on the real terminal, not only in `/tmp/dock_boot_error.log`.

## 0.5.2

* **One server, one machine**: a repo synced over your own `ssh` reports every host key of that server your
  `known_hosts` trusts (RSA, ECDSA, ed25519), so the panel and your terminal see one machine, not two.
* Requires `imperal-sdk >= 6.3.4` (10 MB a file, batched syncs).

## 0.5.1

**Security fixes for the remote and local code sync.**

* The system-`sftp` fallback refuses a remote path with a control character: a file name from a server can
  no longer start a second batch command (sftp's `!` runs a local shell).
* The local sync never reads a symlink or a path that resolves outside the workspace.

## 0.5.0

**Webbee v0.5.0: one code graph for every source.**

* **The code index feeds the Tenant Vault**: the workspace's files, definitions and links go into the vault's
  code graph, so the panel, Telegram and the kernel answer code questions about your repos from the same graph.
* **`intel_sync_remote`**: a repo on a server you reach with your own `ssh` is synced over SFTP (no remote
  commands, nothing written, symlinks never followed, never a password prompt) -- code questions about it are
  answered from the vault; a key that needs interactive login is said plainly.
* **Shared extractor**: parsing, chunks and embeddings come from `imperal-sdk` (`imperal_sdk.code_index`, >= 6.3.2).
* Requires `asyncssh` for direct SFTP (falls back to the system `sftp` through an open master connection).

## 0.4.4

**Webbee v0.4.4: Clean Tool Rendering, Real-Time Action Cost Estimation & Terminal Robustness.**

This release streamlines the Terminal Coding Experience (TUI) with modernized action indicators, integrates real-time credit cost previews for system and connector actions, passes rich tool invocation arguments directly to stream frames, and polishes CLI/REPL startup and execution ergonomics.

### Highlights & New Capabilities

* **Streamlined Tool & Action Rendering (`webbee.render`)**:
  - Replaced legacy multi-step badges with unified, high-contrast action indicators (`SSH Exec`, `Read File`, `Edit File`, `Run Shell`, `Web Search`, etc.).
  - Added dedicated styling and icons for remote connector calls (`conn-ssh`, `wordpress-hub`, `stripe-connector`, `mail`, `tasks`, etc.).
  - Clean tool start/finish status feedback without redundant UI step wrappers.

* **Real-Time Action Cost Transparency (`webbee.pricing_constants`)**:
  - Introduced transparent action cost estimation for external and cloud operations directly in the terminal interface.
  - Zero-credit badge display for local disk and memory operations (`0.00 cr`), with accurate pricing for remote server execution and marketplace connectors.

* **Rich Frame Argument Propagation (`webbee.frames`)**:
  - Enhanced `handle_step_started` to forward invocation parameters (`args`) into tool lifecycle hooks, providing instant visibility into file paths, target hosts, and search queries.

* **CLI & Module Execution Polish (`webbee.cli`, `webbee.__main__`)**:
  - Added native `python -m webbee` execution entry point via `__main__.py`.
  - Added direct execution guard to `cli.py` for streamlined standalone launches.

## 0.4.3

**Webbee v0.4.3: Non-Blocking Voice STT, Cross-Event-Loop Token Bridge, Dynamic Composer Geometry & Config Hardening.**

This release makes voice notes truly seamless by decoupling modal teardown from transcription (zero TUI freezes), adds a thread-safe cross-event-loop token bridge for worker-thread file reading across Python 3.6 - 3.14+, accurately aligns multi-line composer wrap bounds to prevent prompt overflow, and eliminates filesystem path hardcoding.

### Highlights & New Capabilities

* **Non-Blocking Background Voice STT (`webbee.modals`)**:
  - The voice recording dialog now dismisses immediately upon clicking `[▶ Send]`, releasing the UI modal lock with zero delay.
  - Displays a clean transient status note (`🎙️ transcribing voice note…`) in the output pane while background audio decoding executes.
  - Audio transcription via `/v1/voice/stt` runs asynchronously in a worker thread and safely schedules its result back to prompt_toolkit via `loop.call_soon_threadsafe`.

* **Cross-Event-Loop Token Bridge for Native File Reads (`webbee.session`, `webbee.native_read`)**:
  - Resolved `RuntimeError: Task attached to a different loop` when background worker threads invoke `read_native` with the session client.
  - Implemented an `asyncio.run_coroutine_threadsafe` bridge for token provider acquisition across thread boundaries.
  - Universal `_run_sync` helper supporting Python 3.6 through 3.14+ seamlessly.

* **Accurate Composer Geometry & Proactive Wrap Calculation (`webbee.tui`)**:
  - Refactored `input_rows` to strictly account for `BeforeInput` prefix buttons (`📎 🎤 ⋮ ❯ `, 16 display columns) and line continuation gutters (`┊ `, 2 display columns).
  - Uses true display-cell widths (`get_cwidth` / `wcwidth`) for Unicode and emojis, ensuring the multi-line input box dynamically grows the exact moment text reaches the frame border rather than hiding behind a 2-4 word scroll lag.

* **Configuration & Credential Storage Hardening (`webbee.config`)**:
  - Added dedicated `voice_dir` and `credentials_file` configuration hooks to `Config` with environment overrides (`IMPERAL_VOICE_DIR`, `IMPERAL_CREDENTIALS_FILE`).
  - Removed hardcoded filesystem paths across modals and voice components, respecting session configuration and OS cache directories.

## 0.4.2

**Webbee v0.4.2: Universal `shell` Action Across Windows/macOS/Linux, Interactive TUI Modals, Cloud Voice STT & Complete Hover Engine.**

This release introduces the cross-platform `shell` tool (replacing the platform-specific `bash` terminology for complete Windows, macOS, and Linux clarity), brings responsive modal dialogs (`Attach File`, `Voice Note`, `Session Menu`) with fluid mouse hover highlights and keyboard navigation, integrates zero-dependency cloud speech-to-text (STT) via `/v1/voice/stt`, and guarantees zero mouse escape garbage in the prompt.

### Highlights & New Capabilities

* **Universal Cross-Platform `shell` Tool**:
  - Renamed the core command execution tool from `bash` to `shell` to accurately reflect universal execution across Windows (`cmd`/`PowerShell`), macOS (`zsh`), and Linux (`bash`/`sh`).
  - Retains transparent backward compatibility for existing scripts, tests, and model tool calls with aliased dispatch.
  - Automatic UTF-8 environment forcing, path resolution for Homebrew (Apple Silicon + Intel) and Linuxbrew, and fail-soft non-interactive safeguards against password prompt deadlocks.

* **Interactive TUI Modals & Dialog System (`webbee.modals`)**:
  - Responsive, centered modal dialogs for **File Attachment** (`📎`), **Voice Recording** (`🎤`), and **Session / Remote Routing** (`⋮`).
  - Adaptive layout dynamically scaling to terminal dimensions (compact on 80-column terminals, comfortably expansive on ultra-wide screens).
  - Native OS File Picker integration (macOS Finder, Linux Zenity/Kdialog, Windows PowerShell file dialog) with terminal list fallback.

* **Fluid Mouse Hover Engine & Keyboard Navigation**:
  - Full support for `?1003h` any-event mouse tracking during active interactive sessions.
  - Distinct 3-tier visual hierarchy: idle controls (`class:button`), crisp white hover highlight on pointer hover (`class:button.hover`), and signature Imperal yellow keyboard focus (`class:button.focused`).
  - Interactive hover support enabled across tabs, tab close buttons (`✕`), new tab button (`+`), prompt action icons (`📎`, `🎤`, `⋮`), and footer mode/tier chips.

* **Cloud-Native Speech-To-Text (STT) Voice Notes**:
  - In-terminal audio recording directly from default system microphones (Apple Silicon / Intel AVFoundation, Linux ALSA/PulseAudio, Windows DirectShow).
  - Audio payloads sent to Imperal Core STT endpoint `/v1/voice/stt` and transcribed directly into clean conversational text in the input buffer before turn dispatch.

* **Zero-Garbage Prompt Protection (`scrub_mouse_residue`)**:
  - Hardened input buffer against stray VT100 / DEC escape sequence leaks (`[<...` mouse coordinates or `[I` / `[O` focus reports).
  - Reactive `on_text_changed` filter and modal-close buffer sanitizer instantly scrub residue before rendering.

---

## 0.4.1

**Webbee v0.4.1: Cross-Platform Clipboard Resilience, Icon Gutter Alignment & Refined Terminal UX.**

This release delivers critical fixes for cross-platform clipboard interaction across macOS and Linux (including Pop!_OS and Wayland/X11 sessions), perfect visual spacing for action icons, and smooth non-intrusive toolbar rotation.

### Highlights & Improvements

* **Icon Spacing & Gutter Alignment (`glob` & `web_search`)**:
  - Fixed trailing spacing for `glob` (`🗂️ `) and `web_search` (`🌐 `) action icons in `render.py`.
  - Action labels and status indicators no longer collide or display irregular gaps across diverse terminal font renderers.
  - Consistent visual alignment verified across Apple Terminal, iTerm2, Pop!_OS terminal, Kitty, Alacritty, and GNOME Console.

* **macOS Clipboard Screenshot & Image Paste Recovery**:
  - Solved clipboard image reading failure where native macOS screenshots (`Cmd+Shift+4` / `Cmd+Ctrl+Shift+4`) store image data exclusively as `public.tiff` (`«class TIFF»`) rather than `«class PNGf»`.
  - Added an automatic conversion bridge via native macOS `/usr/bin/sips` to transparently extract and convert TIFF to PNG byte streams without external dependencies.
  - Direct paste of captured screenshots directly into the input buffer now functions reliably out of the box.

* **Linux & Pop!_OS Clipboard Synchronization**:
  - Unified session-type awareness between `clipboard.py` (copy out) and `clipboard_read.py` (read in) to eliminate selection mismatches between Wayland (`wl-clipboard`) and X11 (`xclip`/`xsel`).
  - Added full fallback hierarchy preventing clipboard content isolation when multiple display protocols coexist.

* **Calm Rotating Tips & Badge Stability**:
  - Restructured rotating dock tips with unique leading key combinations (`Alt+↵`, `Ctrl+T`, `Ctrl+B`, `Esc`) on a calm 8-second cycle, ensuring tips remain visibly dynamic even on narrower terminal windows.
  - Eliminated distracting strobing effects on the version freshness badge while retaining clean state transitions.

## 0.4.0

**Webbee v0.4.0: GPLv3 Open-Source Milestone, Native Multimodal Vision & Integrated Web Search.**

This major milestone relicenses Webbee under the **GNU General Public License v3.0 (GPLv3)**, firmly anchoring Webbee as an open-source, community-driven coding agent within the Imperal Cloud ecosystem.

### Highlights & New Capabilities

* **GPLv3 Open Source**:
  - Relicensed under GNU General Public License v3.0 (`GPL-3.0-or-later`).
  - Your environment, your infrastructure, your code. Webbee protects user sovereignty: the model proposes, the kernel enforces, and the tool remains free and open for everyone.

* **Native Multimodal Vision (`view_image`)**:
  - Direct visual payload transmission (Base64 + MIME metadata) for vision-capable LLMs.
  - Multimodal models inspect UI mockups, diagrams, screenshots, graphs, and app layouts with direct visual perception rather than blind text.
  - Truthful fallback: automatically engages the platform's File Reader OCR and document context when operating with text-only models or offline sessions.

* **Integrated Web Search in Terminal (`web_search` & `read_url`)**:
  - First-class research tools directly within the terminal agent, powered by Imperal Cloud's system `web-search` extension.
  - Zero API keys required on the local machine; results are token-budgeted and candidate-ranked.
  - Clean web reader (`read_url`) renders external documentation and web pages into clean Markdown on demand.

* **Universal Terminal Icon Alignment & Spacing**:
  - Mathematically normalized 2-cell display width for all action and status icons (`📖`, `🔎`, `🗂️`, `✏️`, `🔧`, `⚡`, `🌐`, `📄`, `🖼️`).
  - Perfect gutter and status indentation across macOS Terminal, iTerm2, Alacritty, Kitty, WezTerm, Linux console, and Windows Terminal.

* **Enterprise Performance & Memory Management**:
  - Configurable RAM limits in the Home view (256MB to 8GB) with intelligent LRU cache eviction.
  - Zero-overhead granular lazy imports across all CLI and TUI subsystems for instant startup times.
  - Non-blocking sudo and credentials prompts with seamless cross-platform clipboard support.

## 0.3.53

**Documents and images are now readable — natively, on every OS.**

`read_file` opened every path as UTF-8. A `.docx`, `.pdf`, `.xlsx` or a
screenshot therefore did not read *badly* — it raised `UnicodeDecodeError` and
the agent got **nothing at all**, on macOS, Windows and Linux alike. The
workaround was a detour through `bash` (`strings`, a converter, an OCR tool)
that burned a turn and produced garbage.

Meanwhile the platform already reads those formats: the document service on
the API server, reached through the **system File Reader extension**, handles
pdf/docx/doc/odt/rtf/xlsx/ods/csv/pptx/odp and images (OCR + vision). The
capability existed; the bridge from a *local* path to it did not.

That bridge is what this release adds — and nothing else:

* **No parsers on the client.** Extraction stays the service's job, reached
  only through the file-reader extension. Vendoring `pdfplumber` here would
  have created a second, drifting source of truth.
* **Bytes never enter the model's context.** They ride base64 in the extension
  call — the same door the panel dropzone, Telegram and clipboard paste
  already use — and the brain gets back a compact **text window** plus a
  `file_id` it pages through with `offset`/`limit`. A 300-page PDF costs a
  window, not a fortune in tokens.
* **Source files are untouched.** They keep the byte-exact text path that
  `edit_file`'s exact-match contract depends on. `.svg` stays text: it is
  markup an agent edits, not a picture to OCR.
* **Honest degradation.** Offline, no plan, service down, still extracting —
  each is one readable sentence, never a traceback, never a silently empty
  read.
* **A binary that hides its type** (no extension, an odd one, a mislabelled
  export) is caught on the decode error and routed the same way, instead of
  failing with an error the agent can do nothing about.

Two bugs found by reading real files end-to-end rather than trusting the
schema: the extracted text arrives as `body` (reading only `text` returned a
confident, completely empty answer), and a not-yet-extracted file answers with
a human placeholder sentence — treating that as content made the wait exit on
its first tick and declare a perfectly readable image empty.

## 0.3.52

Tool-honesty pass. An audit of the local tools against live behaviour found
three ways a tool could hand back a **partial answer that looked complete** —
the worst failure mode for an agent, because it reasons confidently from a
half-truth instead of narrowing its query.

**`bash` had no output cap at all.** A command printing 200,000 characters
returned all 200,000 (measured), so a single `cat` of a log could swallow the
context window. Output is now capped and the cap says exactly what it hid:
`TRUNCATED: showing first 30,000 of 200,001 chars`.

**`grep` silently truncated.** With 500 real matches it returned exactly 200
and said nothing — the agent concluded "200 matches exist". It now reports
`showing 200 of 500 matches (300 hidden)` and returns `match_count` /
`truncated` as structured fields.

**`read_file` was all-or-nothing.** Inspecting lines 400-450 of a 3,000-line
file dragged the whole file through the context, which is why the agent kept
reaching for `sed -n` over SSH. It now takes `offset`/`limit` for windowed
reads and auto-caps very large files (stating the cap). A full read stays
**byte-exact**, including the trailing newline — a regression caught by the
existing edit-contract tests during this change.

**New `list_dir`** — structured listing with per-file line counts and
dependency dirs pruned, so sizing a file before reading a window no longer
requires shelling out.

All four are pinned by tests, including "under the cap, say nothing" cases so
the markers can never become noise.

## 0.3.51

Live finding from Valentin's own terminal session: the code-intelligence index
(CPC) was shipping **switched off by default**. `repo_profile` reported 3025
files indexed but `symbol_kinds={}` — every `graph_slice` / `search_code` /
`impact_of_change` answered "nothing found" on a perfectly healthy repo, so the
agent fell back to blind `grep` over SSH.

Root cause: the tree-sitter parsers lived in the OPTIONAL `[intel]` extra, and
`boot.py` is deliberately fail-soft (`degrades to intel=None` rather than
crashing). A base `pip install webbee` therefore produced a permanently
symbol-less index — silently, with no error and no warning.

- **The code index and its semantic arm are now BASE dependencies, not extras.**
  `tree-sitter`, `tree-sitter-{python,typescript,javascript}`, `watchfiles`,
  `model2vec` and `numpy` install with `pip install webbee` on every platform
  that has wheels. A fresh install now yields a real symbol graph AND semantic
  search out of the box (measured on a 3025-file repo: 11,592 symbols across
  9,271 functions + 2,321 classes, 1,296 files with graph edges, 34,978
  embedded chunks).
- **Platform carve-out via PEP 508 markers, verified against PyPI:** macOS on
  Intel with CPython >= 3.13 has no upstream wheels (tree-sitter's last
  `macosx_x86_64` wheel is cp312; numpy stops there too). On that single
  platform the new deps are skipped so `pip install` still succeeds and intel
  fails soft, exactly as `tests/test_intel_no_numpy.py` already guaranteed.
  Confirmed installing FULL on macOS arm64 (3.11-3.14), macOS x86_64 (<=3.12),
  Linux x86_64 + aarch64, and Windows AMD64.
- **`[intel]` and `[intel-embed]` are kept as empty aliases** so existing
  installs, scripts and docs that say `pip install webbee[intel]` keep working
  instead of failing on an unknown extra.
- **`[intel-embed-faiss]` documented as inert:** `faiss` is not imported
  anywhere in the client — vector search is exact, pure-numpy `argpartition` in
  `intel/vectors.py` — so installing it changes nothing today. `[intel-embed-onnx]`
  stays opt-in: `embed.load_backend()` prefers model2vec, so fastembed/ONNX is
  only reached when model2vec is unavailable.
- **Note for existing installs:** the on-disk cache is keyed by `git_ref` and
  does NOT know it was built without parsers, so upgrading alone will not
  refill a stale symbol-less index. Delete
  `~/.cache/webbee/intel/<repo_key>/index.json` once (or make any commit) and
  the next boot rebuilds it with symbols.

## 0.3.50

Round 3, live feedback from Valentin after 0.3.49: the client-side tier id
picked in that release (`webismart`) was ITSELF wrong — the correct name is
`webbeesmart` everywhere, no exceptions, client AND admin panel. Also: a
right-click paste dead zone over the toolbar/queue/todo/tab-bar, and a
genuinely janky tier-switch toolbar animation.

- **Renamed the tier id `webismart` -> `webbeesmart` everywhere, client AND
  server:** the 0.3.49 release already fixed the tier-name MISMATCH bug but
  picked the wrong replacement name itself. Every occurrence across
  `commands.py`, `tier_store.py`, `tui.py`, `session.py`, `slots.py`, their
  tests, and this changelog is now `webbeesmart` — matching the server's
  canonical Model Tiers panel (`imperal-ext-admin/panels_llm_form_tiers.py`,
  also renamed to match). **Known issue (server-side, out of reach from this
  client repo):** if any user's per-repo tier choice was already persisted
  server-side under the old `webismart_model`-style Redis key from 0.3.49,
  it will silently fall through to the default cascade until re-picked via
  `/model` or Ctrl+B — no data loss, just a one-time silent reset to the
  default tier for anyone who explicitly chose a non-default tier in that
  narrow window.
- **Right-click paste now works EVERYWHERE in the dock, not just the
  transcript/input box:** `forward_mouse` (used by the toolbar, queue panel,
  todo panel, and tab bar) only reacted to mouse events while a drag was
  already armed — a plain right-click over any of those areas, with no drag
  in progress, silently did nothing. Right-click-to-paste is now checked
  FIRST, unconditionally, so it fires the same way no matter where the
  pointer happens to be sitting in the dock (`selection.py`).
- **Tier-switch toolbar animation replaced — no more "broken-looking"
  snap:** switching model tier (Ctrl+B or `/model`) used to swap the ENTIRE
  toolbar for a static "tier -> X" string for 1.5s (mode, spend, hints all
  vanished), then snap back — the reported jank. Replaced with a permanent,
  gentle per-character colour sweep on the tier name ONLY — nothing else in
  the toolbar ever changes because of it — plus a brief (~6s) smooth-cadence
  window right after an actual switch so the sweep visibly animates instead
  of stepping once a second (`tui.py`, `output_pane.py`, `repl.py`). Kept
  fully compatible with the dock's idle-CPU-~0 discipline: the fast redraw
  cadence only runs during that short post-switch window, never at rest.

## 0.3.49

Round 2 of real-hardware fixes reported live by Valentin after testing
0.3.48 on Pop!_OS: clipboard still totally dead on Linux, a genuine
recursion crash on mouse input, Alt+number tab-switching not reaching
webbee on Linux terminals, slow/silent startup, and `/model` switches that
"succeeded" but never actually changed anything server-side.

- **Fixed a real infinite-recursion crash on Linux ("maximum recursion
  depth exceeded", 981 repeated frames):** `input_win.content` IS
  `_input_control` — the SAME object — so `input_win.content.mouse_handler
  = _input_mouse_handler` was silently overwriting `_input_control`'s own
  handler with itself. Any non-consumed mouse event on the prompt input
  (not just right-click) then called the wrapper from inside the wrapper,
  forever. GNOME Terminal/VTE fires continuous mouse-move tracking, so
  almost any mouse activity near the input could trigger this — very
  likely the real cause behind "copy doesn't work at all" too, since a
  crash mid-interaction leaves no time for a copy to land. Fixed by
  capturing the ORIGINAL handler before reassignment (`tui.py`).
- **Clipboard failure on Linux now says what to actually do, AND a third
  tool (xsel) is now supported:** a bare "✗ copy failed" left zero next
  step on a fresh/minimal Linux desktop where neither a clipboard tool nor
  OSC 52 can be assumed available. `copy_to_clipboard` now names the exact
  package for the detected session type — `sudo apt install xclip` (X11)
  or `sudo apt install wl-clipboard` (Wayland) — instead of a dead end.
  Separately, some minimal Linux setups (reported live on Pop!_OS) ship
  `xsel` instead of xclip/wl-clipboard — it was never tried at all, so a
  box with only xsel installed had zero working copy path either way. Both
  the write side (`clipboard.py`) and the read/paste side
  (`clipboard_read.py`) now try `xsel` as a last X11 fallback, always
  targeting the SAME `--clipboard` buffer (never the separate PRIMARY
  selection) so copy and paste never land in two different stores.
- **Alt+1..9 tab switching didn't work on Linux:** not a webbee bug — most
  Linux terminal emulators (GNOME Terminal, Terminator, other VTE-based
  ones) bind Alt+1..9 THEMSELVES as their own "jump to terminal tab N"
  shortcut, so the keypress never reached webbee at all. macOS's
  Terminal.app/iTerm2 ship with no such default, which is why it "just
  worked" there. Added F1..F9 as a second, independent path to the same
  tab switch — real escape sequences every terminal forwards untouched
  (`tui.py`).
- **Slow, silent startup on Linux ("не использует вообще многопоточность,
  просто висит"):** `boot_workspace` ran intel indexing, the shadow-git
  init, and the git-branch read one after another with blocking `await`s —
  even though each was already its own background thread — paying their
  full cost added together instead of the cost of the slowest one alone.
  Now runs all three concurrently via `asyncio.gather` (`boot.py`). Also
  added a one-line "🐝 checking for updates... / booting workspace..."
  progress note on the plain terminal before the dock takes over, so a
  slow network check or a big-repo index no longer looks like a frozen
  process (`cli.py`).
- **`/model` switch reported success but never actually changed the
  model:** the client's tier names (`smart`/`supersmart`/`ultrasmart`)
  didn't match the server's canonical tier keys
  (`webbeesmart`/`supersmart`/`ultrasmart` — imperal-ext-admin's Model Tiers
  panel / the kernel's MODEL_TIERS). An unrecognised tier name silently
  falls through to the existing default cascade server-side, so `/model
  smart` always "succeeded" client-side while the server quietly ignored
  it. Renamed the client's tier id to `webbeesmart` everywhere it's sent,
  stored, or matched (`commands.py`, `tier_store.py`, `tui.py`,
  `session.py`, `slots.py`) — now wire-compatible with the server.
- **Model name now always shown as a real name, never "system default":**
  an unset tier used to render nothing, then a vague "server default"
  placeholder. It now shows "Smart" — the actual, documented default tier
  (`webbeesmart` is genuinely what runs when none is chosen) — a grounded
  fact about what's active, never an invented tier name (`tui.py`,
  `commands.py`).

## 0.3.48

A cluster of real-hardware fixes reported live by Valentin in one session:
clipboard reliability on Linux, a text-overflow bug, click-to-expand not
firing on actual mice/trackpads, right-click not working in the prompt
input, a static version badge, and the model indicator being invisible
until you explicitly changed it.

- **Linux clipboard (Wayland vs X11):** copy/paste could desync across tabs
  because the wrong clipboard tool was picked for the running session type.
  Added `clipboard_session.is_wayland_session()` and wired it into both the
  copy path (`clipboard.py`) and the image/text read path
  (`clipboard_read.py`) so the correct tool (wl-copy/wl-paste vs
  xclip/xsel) is used every time, not guessed once at import time.
- **Text overflow at the terminal edge:** `tool_result()` output could glue
  itself to the left edge on narrow terminals instead of respecting the
  panel's padding. Fixed in `render.py`'s `_pad()` wrapping.
- **Click-to-expand silently never fired on real hardware:** the
  click-vs-drag detector compared mouse-down/mouse-up coordinates with
  EXACT equality -- but a real mouse or trackpad almost always drifts at
  least one cell between press and release, so every genuine click was
  being treated as a (near-empty) drag and the transcript's click-to-expand
  never triggered outside of scripted tests with perfect coordinates. Fixed
  with a small jitter tolerance (`selection.py`): releases within 1 cell of
  the press now count as a click; anything bigger is still a real drag/copy.
- **Right-click in the prompt input field didn't paste:** the input box's
  own mouse handling swallowed right-click before it reached the paste
  hook. `tui.py` now intercepts RIGHT MOUSE_DOWN on the input control first
  and pastes, delegating everything else through unchanged.
- **The version badge now genuinely lives:** in the one honest state where
  you're confirmed up to date, the bottom-right badge alternates between
  "v0.X.Y" and "up to date" every ~5 seconds (on top of the existing colour
  pulse) -- visible proof the freshness check is a real, ongoing thing, not
  a static line printed once at boot.
- **The model indicator is now visible in every tab, not just after you
  change it:** an unset (server-default) tier used to render nothing at
  all in the toolbar, so a fresh tab gave no hint the feature (Ctrl+B /
  `/model`) even existed. It now always shows "model: <tier>" or "model:
  server default" -- never a guessed tier name, just an honest state.

## 0.3.47

The cloud brain now sees BOTH your machine's real clock and your configured
Imperal profile timezone on every turn -- never just one blindly trusted.

- **What changed:** every coding-context snapshot now carries `client_now`
  (this machine's actual wall-clock reading, ISO 8601 with UTC offset) and
  `client_tz_label` (the OS/IANA timezone name) alongside the existing
  cwd/git/tree/repo_key. The kernel renders both facts side by side and
  flags a drift explicitly (wrong system clock, a VM in a different zone, a
  stale profile setting) instead of silently trusting either source.
- **Why:** the brain previously only knew the CONFIGURED profile timezone
  server-side -- it had no way to tell if the machine actually running the
  agent disagreed with that (e.g. a VM parked in UTC, a laptop with a wrong
  system clock). Now it always has ground truth from both ends.
- Best-effort: any clock-read failure just omits the fields -- never blocks
  a turn.

## 0.3.46

Fixed a real jitter bug in text selection: dragging to select past the
bottom (or top) of the visible output no longer makes the pane "jump
around" instead of scrolling smoothly.

- **Root cause:** a real terminal fires MOUSE_MOVE far more often than
  once while the pointer sits at the viewport edge (every pixel of hand
  tremor counts as a new event) -- and EVERY one of those was scrolling
  the pane immediately, at the same time the dock's own ticker
  (`edge_tick`) was ALSO scrolling the same pane every 0.25s to keep the
  drag going while the mouse holds still. Two independent scroll sources
  racing each other on the same viewport is exactly what looked like
  "the window runs back and forth" while trying to select a big chunk of
  text (Valentin, live 2026-07-31).
- **Fix:** the immediate scroll now fires ONLY on the actual edge
  transition (the moment the drag first reaches the edge); every
  following MOUSE_MOVE at the same edge just keeps the selection armed
  and leaves ALL the ongoing scrolling to the ticker's one steady 0.25s
  cadence -- the exact same one-source-of-truth contract the queue/todo
  panels and tab bar already use for their own edge-forwarded drags, now
  applied consistently everywhere in the terminal so no two panes/panels
  ever fight over the same scroll.

## 0.3.45

Consent prompts stop being an easy-to-miss detail:

- **Both the kernel consent (`? approve ...`) and the local remote-control
  yes/no ask now print as a bordered card, right in the conversation, the
  moment they're asked** -- the same proven Panel this terminal already
  uses for the billing and login prompts, so it reflows correctly to
  whatever width the terminal actually has (a phone's SSH client, a narrow
  tmux pane, a full window). The question and the "how to answer"
  instructions (`y/yes -> do it`, `n/no -> skip it`, or type your own
  reply) now live in the SAME box -- nothing to go hunting for in a
  toolbar hint several rows away. The underlying protocol is unchanged:
  still a bare raw string relayed verbatim for the kernel to interpret
  (ICNLI, safe-by-default) -- this is a display-only change.

## 0.3.44

Three real Home-dashboard bugs, found and fixed:

- **Each open tab's elapsed time now actually ticks live, per tab.** The
  numbers themselves were always computed correctly per-tab, but Home only
  ever redrew while a turn was busy or a toast was fresh -- sitting idle on
  Home (the normal way to look at your tabs) froze every age at whatever it
  was the moment you switched there, which looked exactly like "one shared
  time for all tabs" even though it wasn't. Home now redraws on the plain
  1s idle tick too, so every tab's own age genuinely counts up in place.
- **"Your devices" no longer lists dead terminal sessions.** A crashed
  terminal or a laptop that lost network never calls the gateway's revoke
  endpoint on its way out, so the raw session listing accumulated stale
  entries forever. The list now hides a row only once its own last-activity
  timestamp proves it's actually gone (>24h) -- your current device always
  shows, and a row with no timestamp at all (older data) still shows rather
  than risk hiding something real.
- **The notification toggle now reflects what the server actually
  confirmed, not just what you clicked.** The old code echoed the click's
  raw argument straight into the display the instant the request was sent,
  so a write the server silently rejected or normalized still looked like
  it had taken effect. It now reads back the server's own state after the
  write, and clicking with no session tab open tells you plainly instead of
  doing nothing silently.

## 0.3.43

Honest fix-up of three things 0.3.42 got wrong or left unfinished:

- **Tier colours were an actual bug, now fixed.** 0.3.42 accidentally gave
  Smart/SuperSmart/UltraSmart the EXACT same hex codes as the
  default/plan/autopilot MODE colours, so the two looked visually identical
  in the toolbar despite the code claiming otherwise. Tiers now have a
  genuinely distinct palette (teal-green / soft blue-violet / bold magenta)
  that shares no colour with any mode -- with a regression test that would
  have caught this the first time.
- **The bottom-right version badge now actually breathes** when you're
  confirmed up to date -- it alternates between dim-green and a brighter
  green about once a second, in place, with zero change to its text or
  width (the row never grows or shifts). 0.3.42 never actually wired this
  up despite describing it in the release notes -- that was wrong to claim
  and is now genuinely built and tested.
- **Switching model tiers (Ctrl+B) now also flashes the toolbar itself**
  (`🎛️ tier → SuperSmart`, 1.5s), the same confirmation mechanism the ✓
  copied-to-clipboard toast already uses -- on top of the transcript note
  0.3.42 added, which can scroll out of view fast on a busy pane. The
  toolbar flash sits pinned at the bottom, so it can't be missed.

## 0.3.42

The model tier now looks and feels like a real setting, not a hidden flag:
proper names, its own colour per tier, a visible confirmation when you
switch, and a keyboard hint you can actually see. Expanding a tool step in
the transcript can now be collapsed again too.

- **Model tier names are now shown properly-cased**: `Smart`, `SuperSmart`,
  `UltraSmart` -- everywhere a tier is displayed (the toolbar, `/model`,
  the switch confirmation). The underlying value stored/sent to the server
  is unchanged (`smart`/`supersmart`/`ultrasmart`), this is purely how it
  reads back to you.
- **Each model tier has its own colour** in the toolbar, the same way
  `default`/`plan`/`autopilot` modes already do: Smart is cyan, SuperSmart
  is purple, UltraSmart is bold bee-yellow (the top tier, meant to pop).
- **Switching tiers (Ctrl+B) now drops a visible confirmation line into the
  transcript** -- `🎛️ model tier → SuperSmart` -- the same "something just
  changed" signal opening a new tab already gives you, so a tier switch is
  never silent or easy to miss.
- **A keyboard hint for changing the model tier** (`Ctrl+B: model tier`) now
  shows in the toolbar next to the mode-switch hint, and stays documented in
  `/help`.
- **Clicking an already-expanded tool step now collapses it back** instead
  of only ever expanding -- click once to open the detail card, click the
  same line again to fold it away, with a small `▸ step N collapsed` toast
  confirming it. Works identically for every tool (bash, read/write file,
  anything else) since it keys off the step index, not the tool name.

## 0.3.41

The model tier is always visible now (not just via `/model`), and clicking a
tool line in the transcript expands it right there -- no keyboard needed.

- **The active model tier is now shown right in the toolbar**, next to
  `mode:`, both idle and mid-turn -- it used to be visible only by running
  `/model` with no argument or catching the flash right after a Ctrl+B
  cycle. Silent (nothing shown) when no tier has been chosen, so it never
  claims a value you didn't pick.
- **Click any finished tool line (bash, write_file, read_file, ...) in the
  transcript to expand it** -- the exact same compact, bordered detail card
  `/steps N` (or Up/Down + Enter) already gave you, one gesture shorter.
  Clicking a banner, a progress line, or blank space is a harmless no-op --
  nothing to expand there. Busy mid-turn is also a no-op (there's no
  finished-turn detail to show yet). This reuses the existing `/steps`
  machinery end to end -- it is not a new UI surface, never covers the
  screen, and nothing needed to be kept in sync twice.
- Right-click paste (from 0.3.39) is confirmed working end-to-end on the
  underlying mouse-report protocol; if it doesn't react in your terminal,
  check that terminal's own mouse-reporting setting -- some terminal
  emulators (notably macOS Terminal.app) never forward a right-click to the
  program running inside them at all, by design, regardless of what an app
  requests.

## 0.3.40

The bottom-right version badge is now real everywhere, and Home stopped
repeating itself.

- **The version badge actually checks for updates now — on every tab, not
  just Home.** One background PyPI check runs at startup (same 24h-cached
  check Home already had), and the toolbar badge in the bottom-right corner
  of every session tab reflects the real verdict: dim grey while unchecked,
  a calm green "vX.Y.Z · up to date" once confirmed current, or a bee-yellow
  "vX.Y.Z → X.Y.W available" the moment a newer release is found — offline
  never claims to be "up to date" (see the exact wording in
  `home_view.version_badge`).
- **The badge is now clickable.** When an update is available, clicking it
  flashes the upgrade command into the toolbar (`pipx upgrade webbee` / `uv
  tool upgrade webbee`) — no need to dig through the CHANGELOG to find it.
- **Home no longer shows the version at all.** It used to appear three
  times at once (the Settings tile, Home's own footer badge, and the global
  toolbar badge) — now there's exactly one place to check it: the toolbar,
  always visible, always live. Home's Settings tile keeps only what's
  actually Home-specific (code intel status + which gateway you're on).
- **`write_file`/`edit_file`/`multi_edit` now show what actually changed.**
  Every successful write/edit computes a real unified diff (`git diff`
  style: `+`/`-`/`@@` lines, colored the same way) and prints it right after
  the tool's result line in a compact bordered block — no need to re-open
  the file to see what an edit did. Computed locally from the two strings
  already in memory (no subprocess, no extra disk I/O), capped so a huge
  rewrite can never flood the transcript, and silent on a true no-op edit.
  `/steps N` (and Up/Down + Enter) already let you expand any step of the
  last turn to see its full args/result — clicking a transcript line
  directly to do the same is the natural next step and is being scoped
  next.

## 0.3.39

Right-click now pastes too, so copy/paste works fully with the mouse alone
(scroll, select-to-copy, middle-click, and now right-click), plus two small
fixes.

- **Right-click paste.** Mirrors Ctrl+V: pastes the OS clipboard (text or an
  image, uploaded the same way as Ctrl+V/middle-click). Combined with the
  existing wheel-scroll and click-drag-to-copy, the mouse alone now covers
  the full copy/paste loop, no keyboard required.
- **`/login` on a browser-less machine** now says outright that any device
  works ("open this URL in any browser (a phone is fine)") on the plain
  (non-Rich) fallback path too, matching the rich client's own wording.
- Fixed the version badge reporting `0.3.37` after the 0.3.38 release
  (`webbee.__version__` wasn't bumped alongside `pyproject.toml`).

## 0.3.38

Attach files by path, paste with the middle mouse button, see how long a
session has been running, and never miss a question Webbee asks you.

- **`/attach <path> [more paths...]` (globs work).** You no longer need a
  file on your clipboard to hand it to Webbee — point at it directly from
  the terminal and it goes through the exact same upload path as a paste.
- **Middle-click paste on Linux/X11.** Pastes your PRIMARY selection (falls
  back to the regular clipboard where PRIMARY doesn't exist, e.g.
  macOS/Windows) — mouse and keyboard paste are now fully symmetric.
- **Session durations, everywhere.** Home now shows how long each tab has
  been running next to its token count ("1204 tok · 14m"), and `/sessions`
  gained an age column — both survive a restart.
- **You can no longer miss a question.** When Webbee is waiting on your
  reply, the terminal now renders it as a visually distinct block (the same
  weight as a yes/no confirmation) instead of blending into the scrollback.

## 0.3.37

Your tabs come back, the queue does what you tell it, and the version sits
where you asked for it.

- **Closing the terminal no longer throws your work away.** Three tabs of live
  work used to become one empty tab on the next start. Your layout is
  remembered per repo and restored on boot — and it is reconciled against what
  is *actually* still running, so a tab that really ended comes back as a
  labelled tab rather than a dead one pretending to be alive. An accidental
  exit, Ctrl-D and a crash all remember equally. Autopilot is deliberately
  never remembered: a mode that acts on its own has to be turned on each time.
- **A queue you can actually manage.** Every queued line now has its own **✕**,
  so you can remove *any* item — previously the only way out was ↑, which
  hijacked your input and could only ever reach the newest row, leaving item 1
  of 3 stuck. `/queue drop N` and `/queue edit N` do the same from the keyboard
  when your terminal reports no mouse. Editing an item *removes* it from the
  queue as it moves into your input, so a line can never both sit in the queue
  and still fire.
- **Version badge, bottom-right of the window.** Pinned to the corner of the
  whole window rather than floating inside the toolbar's content. On a narrow
  terminal the badge is dropped instead of truncating real information.
- **A live-session indicator that keeps telling you the truth.** The old boot
  note fired once and scrolled away. The toolbar now shows "● live",
  "● live · needs approval" or "○ N elsewhere", refreshed every 30 seconds from
  what the server actually reports — and it stays empty when nothing is
  running, so an idle dock gains no permanent noise.
- **✕, Ctrl+W and `/close` all really do close a tab** — they always shared one
  teardown path; what was missing was saying so, and the busy-close note now
  names all three ways out.
- Fixed two latent crashes that would only have fired on a click (a queue panel
  and a row renderer were each used without being imported).

## 0.3.36

Write on more than one line, and see what a session actually costs.

- **New line inside your prompt.** Press **Alt+Enter** — or **Shift+Enter** on
  a modern terminal, or **Ctrl+J** anywhere at all — to add a line without
  sending. Enter still sends, exactly as before. Three chords because no single
  one is available in every terminal: whichever your setup supports, one of
  them works. Continuation lines are marked with a dim ┊ gutter, so a
  half-written message never looks like something already sent. Pasting
  multi-line text now keeps its line breaks instead of firing off each line.
- **Spend is visible from every tab.** The status line at the bottom shows the
  tokens and credits used in this session, in every tab. Home — which has no
  session of its own — shows the running TOTAL across all your open tabs, both
  in its status line and in the Wallet tile ("spent this session").
- **Version and freshness, bottom right of Home.** Your Webbee version sits in
  the bottom-right corner. It says "up to date" only when we actually managed
  to check; when we could not reach the release server it shows the plain
  version rather than a reassurance we cannot back up. A newer release is
  called out in bee-yellow with the version to upgrade to.
- **`/login` now works on Home.** Previously `/login`, `/logout`, `/sessions`,
  `/logout-others` and `/cost` only worked in a session tab, which made no
  sense — they act on your account, not on a session. They all work on Home
  now, and Home shows a "Sign in to Imperal" button when you are signed out
  instead of a blank space. `/cost` on Home reports the whole session's total.
- `/help` lists the keyboard shortcuts, including the new-line chords.

## 0.3.35

Reliability and speed of the terminal itself.

- Code intelligence no longer dies silently at startup. On many repositories it
  failed while building its index and the terminal simply said "code intel off"
  with no reason — semantic search and the code graph were quietly unavailable
  for the whole session. It now builds correctly (and old broken caches are
  rebuilt automatically).
- Resizing the window is smooth again: dragging a split no longer re-wraps the
  text on every intermediate width, so the terminal stops freezing mid-drag.
- Ctrl+V no longer blocks the terminal while reading the clipboard, so pasting
  a large image can't lock up the interface.
- Switching tabs with Shift+TAB is instant again — it no longer runs a `git`
  command each time (which could stall if git itself hung).
- Building the project index skips virtualenvs and dependency caches, so a
  large in-tree environment can no longer crowd out your own source files.
  On this repository the full pass went from ~31s to ~1s.
- Fixed a rare case where a remote approval prompt could vanish before you
  answered it.

## 0.3.34

Paste images with Ctrl+V. Copy a screenshot (or any image) and press Ctrl+V in
a session tab — Webbee Code uploads it and drops a reference into your prompt,
so the next thing you ask can be about that image. Text on the clipboard
pastes inline. Nothing is sent until you send your message; if image upload
isn't available the image is saved locally and referenced by path.

## 0.3.33

Performance.

- When nothing is happening, the terminal now wakes about once a second
  instead of four times a second — easier on the CPU and the battery — while
  staying instant the moment a task runs or you're drag-scrolling.
- The agent's file search and per-task project snapshot no longer crawl
  `node_modules`, `vendor`, `dist`, `build`, and friends, so both stay fast on
  large repositories.

## 0.3.32

- Fixed the screen getting scrambled by stray output from background helper
  programs (a git credential helper on macOS, a browser on Linux, and the
  like). Their output is now fully redirected to a log for the whole session,
  so nothing but Webbee Code can draw on your terminal.

## 0.3.31

- Fixed a Linux bug where "Top up credits" / "Read our security" could dump a
  browser's startup logs into the terminal and scramble the screen. The
  browser now launches fully detached and silent; on a headless/SSH session
  we simply show the link to copy.

## 0.3.30

- Removed the stray "◆ Home" title from the top of the Home screen — Home now
  opens straight into your tiles.

## 0.3.29

- The Home screen scrolls for real now — mouse wheel and PageUp/PageDown move
  through the whole page, however tall it gets.
- The Webbee Code logo now opens every new tab you start, and Home itself is
  kept clean (the logo is no longer on Home).

## 0.3.28

The Home screen scrolls now. When Home has more than fills the window — a tall
stack of tabs, or command output — scroll it with the mouse wheel or
PageUp/PageDown, like any other view. Output from a command run on Home (for
example `/help`) shows inline at the bottom and the view jumps to it.

## 0.3.27

Home dashboard polish.

- The Webbee Code logo is back at the top of Home.
- Home now shows when your plan renews (or expires).
- "Top up credits" opens the right billing page.
- The new-tab mode you pick on Home is now honored no matter how you open
  the tab — typing, the "+" button, and Ctrl+T all agree.

## 0.3.26

The Home tab is now an interactive dashboard — a little website inside your
terminal. Everything is clickable and keyboard-navigable, with a highlight
that follows your focus and the mouse.

- Home shows your account and plan, your credits balance, your open tabs
  (with each tab's mode, a close button, and how much that session has
  spent), your recent repositories (one click reopens one in a new tab),
  the devices you're signed in on, and a small Settings panel.
- Settings you can change right from Home: the mode new tabs open in,
  where a running session sends notifications, and a Top-up credits button.
- A Trust & security panel explains, in plain terms, how your data is
  handled — with a link to the full security and privacy docs.
- The new-tab "+" button is now bee-yellow and easy to spot.
- Ctrl+T now opens a new tab, like a browser (it used to jump to Home).
  Home is still one click away on its own tab (or Alt+0).

## 0.3.25

Tabs name themselves after your first message, a + button opens a tab like
a browser, the tab bar got breathing room and a proper bar background, and
stray terminal codes can't pollute the input anymore.

- A session tab now renames itself from your first message — like a
  browser page title — so you can tell tabs apart at a glance instead of
  seeing the same folder name everywhere. `/rename <name>` sets your own
  title any time and it sticks (auto-naming never overrides it).
- A new + button at the end of the tab bar opens a new tab, just like a
  browser — no more remembering the keyboard shortcut.
- The tab bar now sits on its own subtle bar background with a blank row of
  breathing room below it, separating it clearly from your conversation.
- Clicking the ✕ or the + button now only reacts to a precise click on the
  glyph itself — a near-miss next to it no longer accidentally closes a tab.
- Closing a tab that's still busy now asks you to confirm first (click ✕
  again) — the server-side run keeps going either way, this just protects
  against an accidental close.
- Opening the same project in two separate windows no longer makes them
  freeze each other — the second window notices and starts its own
  parallel session automatically.
- Stray terminal focus-tracking codes (from switching windows or tmux
  panes) can no longer leak into what you're typing.

## 0.3.24

The tab bar got a real design: the active tab is a solid highlighted chip,
tabs are clearly separated, and spacing is uniform — plus a message typed
on Home no longer shows up twice in the new tab.

- Tabs now render as padded chips with uniform spacing, a clear dim
  separator between every pair, and the active tab as a solid
  bee-yellow block — unmistakable at a glance, no more squinting to find
  which tab you're on.
- Typing a task on Home and landing in the new session tab no longer
  double-prints your first message in that tab's transcript.
- Each tab now keeps its own input draft — switch away and back, your
  unsent text is right where you left it.

## 0.3.23

If a task on your session is waiting for your terminal — sent from the panel
or Telegram while the terminal was idle — the terminal now picks it up
within seconds instead of the task stalling.

- An idle terminal now notices when a running task on its own session is
  waiting for a tool approval or result, and reconnects to it automatically
  — no more silent stalls that eventually get marked "unresponsive".

## 0.3.22

Open the same project in two tabs and they truly run in parallel — each tab
gets its own isolated working copy automatically; remote messages land in the
right tab.

- Two tabs on the same repo no longer share one working copy: the second tab
  gets its own isolated checkout automatically, so edits from one tab never
  collide with the other. A note in that tab tells you it happened (or, on
  the rare case it couldn't, that the checkout is shared so you know to be
  careful).
- Telegram/panel messages and remote mode switches now reach the RIGHT tab —
  every open tab is independently steerable, not just whichever one a single
  shared listener happened to be watching.
- `/tabs` now shows each tab's short id for reference.

## 0.3.21

- A mode change sent from the panel or Telegram now reliably reaches your
  coding session — whichever tab is on screen. Previously the request could
  land on the Home tab and vanish silently; the terminal kept its old mode
  while the panel claimed the switch happened.

## 0.3.20

Webbee remembers your mode per project (autopilot always asks again),
reports it so the panel shows the truth, and tells you at start when a
session is already running or waiting for an approval.

- Each repo remembers its own coding mode across restarts — open Webbee
  again in the same project and it picks up right where you left it.
  Autopilot is the one exception: it always asks again, every time, at this
  terminal — never silently resumed from a previous run.
- Your terminal now reports its real coding mode back, so the panel and
  Telegram stop guessing and show the truth.
- On start, if a session is already running in this repo, Webbee tells you
  it reattached — and if it's waiting on an approval, that the prompt will
  re-show (or that you can approve it from the panel). If a DIFFERENT repo
  has a session parked on an approval, you get a one-line heads-up too.

## 0.3.19

The browser wave: Webbee Code becomes a browser inside your terminal.

- A tab bar lives at the top: ◆ Home first, your sessions after it, each with
  a live status glyph (▶ working · ⚠ waiting for your approval · ○ idle).
  Click a tab or press Alt+0..9 to switch; Ctrl+T jumps to Home; Ctrl+W or
  /close closes a tab (the run keeps living server-side); the ✕ on a tab
  closes exactly that tab.
- Home is a new-tab page: your identity and plan, every open tab, the current
  repo's intelligence and checkpoints, remote-control state and updates —
  filled live, resize-aware. Start typing on Home and a new session tab opens
  with your message. A fresh install lands on Home; an ongoing conversation
  lands back in its session tab.
- Every tab is its own world: transcript, queue, todos, approvals, mode and
  input history never leak between tabs. Background tabs keep streaming; a
  tab waiting for your approval shows a ⚠ badge from anywhere; a running
  background turn is protected from a stray Ctrl+D.

## 0.3.18

The adaptive wave: the terminal finally behaves like a real app.

- Stretch or shrink the window and the WHOLE transcript re-wraps live to the
  new size — history included, splash re-centered, nothing clipped, no dead
  margins. Panels, the input box and text truncations now scale as
  proportions of your screen, not fixed character counts.
- Select text with the mouse and drag past the edge — the transcript
  auto-scrolls under your selection, keeps selecting while you hold at the
  edge, and finishes the copy even if you release outside the pane. Scrolling
  mid-selection no longer corrupts what you copy, and a lost release can
  never hijack your next click or your clipboard.

## 0.3.17

Bulletproof core (W1): a marathon can no longer be killed by transport, the
queue survives every error class, and the client stops leaking memory.

- A gateway blip mid-run (502, deploy, network drop) no longer kills the turn:
  the stream patiently reconnects and resumes exactly where it left off, the
  toolbar shows an honest `⟳ reconnecting` state, and only a real sign-out
  ends the run — with a clear "run /login" message instead of a raw error.
- A stream 401 gets ONE forced token refresh before it counts as a sign-out,
  and a refresh that fails because the gateway was mid-deploy no longer burns
  that chance.
- Every message now carries a dedup key end-to-end, so a retried send after an
  ambiguous network failure can never execute the same instruction twice.
- The turn-start and result posts retry transient failures too — outage
  recovery drops from minutes to seconds.
- A turn that ends in an error HOLDS the queued messages (with an honest note)
  instead of burning them one failing turn at a time; a parked marathon keeps
  its queued rows visible, tagged ⏸.
- A stuck busy flag can no longer starve remote-message pickup; a message the
  kernel deduplicated ends its wait honestly instead of spinning forever.
- Pull a queued message to edit and resubmit it unchanged — it keeps its dedup
  identity.
- Click the queue or todo panel header to collapse it to one row (▸/▾).
- Performance: one keep-alive connection replaces a TLS handshake every 4s;
  the idle poll relaxes to 30s after 5 quiet minutes; hours-long marathons no
  longer grow memory without bound; transcript rendering is O(new output) per
  print; embedding vectors load memory-mapped.
- Windows groundwork: `.git` filters now match Windows paths (no reindex
  storms).

Companion release: imperal-mcp 0.5.2 — only a real 401 means "signed out";
gateway 5xx/network errors during a token refresh are retryable.

## 0.3.16

- A message typed while Webbee is working now shows in the queue panel
  exactly once: the queue reconciles every entry by its id, so a retried
  delivery or a send that only looked failed no longer produces a duplicate
  row.

## 0.3.15

- Type a follow-up while Webbee is working and it now flies into the current
  run within seconds (not after it finishes), shown in the queue tagged by
  where it came from. The task list is now a pinned panel that stays visible
  and updates live.

## 0.3.14

- See queued messages from Telegram/panel right in the terminal queue
  (tagged by origin), and set the coding mode from Telegram — switching to
  autopilot asks you to confirm in the terminal first.
- Reading a file now shows its size and freshness up front — line count,
  when it was last modified, what it defines, and what depends on it — so
  Webbee reads big files smartly and never edits a stale one; an edit to a
  file that changed on disk since it was read gets a re-read nudge.
- The code-intelligence graph now installs by default (`webbee[intel]`) —
  symbol awareness + repo relationships are on out of the box, not opt-in.

## 0.3.13

- The message queue is now a live panel above the input — you see exactly
  what's waiting, press ↑ to pull the last one back for editing (it leaves
  the queue and returns when you resend), or click one to edit it. The
  transcript stays clean.
- Cleaner welcome screen — just the essentials (who you are, your plan, how
  to start) plus a clear word on privacy: your work is never sold and never
  used to train models, and PII is masked before it reaches the model.

## 0.3.12

- Queued messages are now visible — when you type while Webbee is working,
  your message shows as `⋯ queued: …` right away, the toolbar shows the count,
  and it runs (clearly) after the current turn. New `/queue` and `/queue clear`
  to see and manage what's waiting — they work even mid-turn.
- Stopping a turn (Esc/Ctrl-C) no longer auto-runs the queue: it stays put,
  visible, until you clear it or a next turn finishes naturally.
- Task lists now render in full — every to-do with its status (✓ done ·
  ▶ doing · ○ next), redrawn on each update, so you always see the whole plan
  and where Webbee is in it.

## 0.3.11

- Type-ahead queue: send follow-ups while Webbee is working — they queue and
  run after the current turn; the toolbar shows how many are waiting.
- Up-arrow recalls your last message to edit and resend.

## 0.3.10

- Remote instructions picked up by an idle terminal now carry a dedup id, so
  an at-least-once delivery can never run — or bill — the same instruction
  twice.

## 0.3.9

- Internal restructure: the session engine was split into focused modules
  (consent handling, coding context, boot) — no behavior change.


## 0.3.8

- No more sign-in races: token refresh is serialized and retries once after
  a sibling terminal rotates the session — multiple open terminals no longer
  knock each other out with "session expired".
- No more dock lockup: a turn that fails (for example, an expired session)
  now clears the "working" state, and every key keeps responding even if the
  turn state ever goes stale. The idle pickup poller also backs off instead
  of hammering a signed-out session.

## 0.3.7

- Terminal liveness: a consent answered from Telegram/panel no longer
  freezes the terminal — the `approve? y/n` prompt dismisses itself
  ("answered from another surface") and the turn keeps rendering live.
- Idle pickup: an open, idle terminal now picks up instructions sent from
  Telegram/panel within seconds and runs them as normal turns, tagged with
  their origin. If no terminal is open, the instruction waits (up to an
  hour) and Telegram says so instead of failing.

## 0.3.6

- Boot replay shows only the conversation: flattened tool traffic
  (`[tool_use …]` / `[tool_result] …` blocks the agent keeps as its own
  working memory) no longer floods the boot screen — each replayed message
  shows its human-readable part, pure tool messages are skipped.

## 0.3.5

- Surface-aware conversation: turns steered from Telegram/the panel render
  live in the terminal tagged by origin (`[telegram]` / `[web-panel]`) —
  the terminal stays the session's sole executor, foreign turns are
  display-only and are never executed locally.
- Boot replay: opening the terminal replays the recent conversation
  (including cross-surface turns) with origin tags, then a "— live —"
  divider. Best-effort — a network failure never blocks boot.

## 0.3.4

- `/notify [tg|panel|both|off]` — mirror this coding session to Telegram
  and/or the panel, and let either surface steer it back (approve/deny
  prompts, follow-up turns). No argument shows the current routing. Talks to
  the gateway's per-session remote-control state; a network hiccup notes
  cleanly instead of crashing the dock.

## 0.3.3

- Mouse-garbage / dead-keyboard fix (Linux, occasionally macOS): the dock now
  uses button-event mouse tracking instead of any-event — bare mouse movement
  no longer floods the terminal with reports that desynced the input parser,
  typed `35;6;42M…` fragments into the input box and fired phantom Escape
  presses that silently stopped the running turn. Scroll, click and
  drag-to-copy work as before. Leftover report fragments are scrubbed from
  the input, and a phantom Escape during a flood cleans the input instead of
  killing the turn.
- Untrusted text (tool output, relayed notes/summaries) is stripped of raw
  escape/control bytes before rendering, so it can never flip terminal modes.

## 0.3.2

- Wrapped lines keep their left gutter: a long note / progress / thinking /
  echoed-message line used to continue flush against the screen edge; every
  visual line now aligns to the same 2-column transcript gutter.

## 0.3.1

- Auto-checkpointing no longer disables itself after a single transient
  shadow-git error — it only pauses after repeated failures, and
  `/checkpoints` shows when it's paused.

## 0.3.0

- **The agent plans in the open.** A live todo checklist (📋) rendered from the
  kernel's todo facts — you see what Webbee intends and how far it's got.
- **Precise editing.** `edit_file` requires a unique match (or an explicit
  `replace_all`), and a new atomic `multi_edit` applies coordinated changes
  across files all-or-nothing.
- **The time machine.** Every change auto-checkpoints into a shadow git — your
  own `.git` is never touched; `/checkpoints` lists them and `/rollback`
  restores, and the agent can checkpoint/diff/rollback too. A wrong step is
  now undoable.

## 0.2.3

- **Readable big numbers.** Token and credit counts in the toolbar now scale
  (`1.5M tok`, `2M credits`) instead of an awkward `1500.0k`.
- **Esc really stops a turn now.** Previously only Ctrl-C worked; Esc now cancels
  the running turn too, matching the "Esc/Ctrl-C to stop" hint.
- **The `❯` prompt takes your mode's colour** — cyan (default), purple (plan),
  yellow (autopilot) — so the current mode is obvious from the input line.

## 0.2.2

- **See Webbee's reasoning as a distinct 💭 block.** Before each step, Webbee now
  shows a genuine line of thinking — what it's weighing and why — rendered as its
  own 💭 block, separate from status lines. Works on every model.
- **SSH steps are visible.** When Webbee runs a command on one of your connected
  servers, the terminal now shows that step (command + result), like any other.

## 0.2.1

- **Fixes a marathon that could hang on "working" and quietly burn credits.** A
  marathon works through milestones and streams a result at each one; the
  terminal used to stop at the first milestone, abandoning the rest of the run —
  the agent kept going server-side with nobody to run its tools, spinning until
  your balance drained. The terminal now follows a marathon to the end: it keeps
  working across milestones and stops only when the whole goal is done, it
  pauses (low credits / awaiting approval), or you stop it. Requires the current
  cloud; older milestones are unaffected.

## 0.2.0

- **Marathon is now the default.** A task you type runs to completion on its own
  — it plans, edits, runs, and verifies across as many steps as it needs, and
  only stops when the goal is done, you stop it, or your credits run low (it
  pauses, it doesn't fail — top up and it resumes). No more fixed per-run step
  limit on the default path.
- **`--once` (alias `--no-marathon`)** runs a single bounded coding turn instead,
  for a quick one-shot.

## 0.1.14

- **Esc/Ctrl-C now actually stops the turn — server-side, not just locally.**
  Previously Ctrl-C only cancelled the LOCAL asyncio task; the cloud brain kept
  running the turn server-side regardless (burning tokens/credits and still
  landing writes) — Esc did nothing while a turn was running. Both keys now
  also post a cancel to the gateway for the in-flight session (fail-soft: a
  network hiccup here never blocks the local teardown). The busy toolbar hint
  now reads "Esc/Ctrl-C to stop".

## 0.1.13

- **Fixes lag in long sessions.** The scrollable output pane re-read and
  re-scanned the ENTIRE transcript (a full-buffer copy + compare) on every
  redraw — so in a big session every keystroke, spinner tick and scroll cost
  O(session). It now keys its line cache on the stream write position and
  re-reads only when new output actually arrives, so redraws are O(viewport).

## 0.1.12

- **Fixes the dock freezing / lagging.** Building the per-turn coding context
  (`git status` + a file-tree walk) and reading the git branch ran
  synchronously on the UI event loop, freezing the whole terminal at every turn
  start (and on keystrokes that triggered the branch read) — worst on large or
  slow repos. Both now run on a worker thread, so the dock stays responsive.

## 0.1.11

- Pin `imperal-sdk>=5.9.3` (resolve the current SDK).

## 0.1.10

- **Terminal shows credits + tokens, not raw dollars.** The status toolbar and
  `/cost` / `/status` report the session's credits + token count; the
  underlying LLM dollar cost stays server-side.

## 0.1.9

- **Copy-on-select actually copies.** Drag-to-select now writes to the real
  local clipboard first (`pbcopy` on macOS, `xclip`/`wl-copy` on Linux) — OSC
  52 is only a fallback (useful over SSH). The confirmation is now honest: it
  only says "copied" once a local tool actually succeeded; otherwise it says
  the reply was sent via OSC 52, or that the copy failed. Previously it always
  flashed "✓ copied" via OSC 52 alone, which most terminals (Terminal.app
  entirely, iTerm2 without a permission toggle) silently ignore.
- **`/steps` — see what the last turn actually did.** Lists every tool/action
  from the last turn with a ✓/✗ mark; `/steps N` (or Up/Down + Enter in the
  dock, when the input is empty and idle) fetches and shows the full detail
  for one step — args/result previews, duration, trace id — from the gateway.

## 0.1.8

- **More robust file tools.** The local file tools now find the path under any
  reasonable argument name (and any key that mentions path/file), parse args
  delivered as a JSON string, and — if a path really is missing — report which
  keys the model DID send instead of a bare error. Pairs with a server-side fix
  that stops large file writes from being truncated.

## 0.1.7

- **Fix: editing files failed with `KeyError: 'path'`.** The local file tools now
  accept the Claude-Code argument names the model naturally emits
  (`file_path`, `old_string`, `new_string`, `content`) in addition to the short
  ones, and a genuinely missing path returns a clear message instead of crashing
  the tool. `write_file` / `edit_file` work reliably again.

## 0.1.6

- **Input height is truly dynamic.** The box is one line and grows only as far
  as your (wrapped) text needs — up to 10 rows — then shrinks back, instead of a
  fixed tall block.
- **Selection is visible.** Dragging highlights the text as you go (and copies
  it on release); the highlight clears when you let go.

## 0.1.5

- **No lag on large sessions + never-truncated answers.** The output pane now
  renders only the visible slice (virtualized), so scrolling and streaming stay
  instant no matter how long the session grows, and a long answer is shown in
  full — scroll to read all of it.
- **Input wraps.** Long input wraps and the box grows (up to 10 rows) so
  everything you type stays visible instead of scrolling off the side.

## 0.1.4

- **Copy on select.** Drag to select text in the dock and it's copied to your
  clipboard automatically (via OSC 52 — works locally and over SSH), with a
  brief “✓ copied” confirmation. Mouse-wheel scrolling still works.

## 0.1.3

- **Sessions & security.** `/sessions` lists everywhere your Imperal account is
  signed in — terminal (webbee), API, and web — with the current terminal
  marked. `/sessions revoke <#>` signs out one; `/logout-others` signs out
  every session except this one. Manage the same sessions from the panel
  (Settings → Security). Backed by a single gateway-owned session store.

## 0.1.2

- **Device-code login (RFC 8628).** `/login` and `webbee login` now use the
  device-authorization flow (via `imperal-mcp` 0.5.0): the terminal shows a
  short code + `https://panel.imperal.io/device`; you approve in any browser
  (even a phone), and the terminal polls until it's signed in. Works
  identically on a local machine, over SSH, in WSL, or headless — no
  `127.0.0.1` callback that a remote browser can never reach. Replaces the
  loopback browser-login and the 0.1.1 executor workaround.
- The dock renders the sign-in code + URL into the action feed (a bare print is
  invisible in the full-screen UI).
- Fix `__version__` so it tracks `pyproject.toml` (was pinned at 0.1.0).

## 0.1.1

- Fix `/login` inside the REPL: it now runs the shared `imperal_mcp` auth flow
  off the event loop, so the browser sign-in completes instead of failing with
  "asyncio.run() cannot be called from a running event loop". (`webbee login`
  from the shell already worked; this fixes the in-REPL command too — one auth
  mechanism for every surface.)

## 0.1.0

First public release.

- `webbee` — a coding agent in your terminal: reads, writes, and runs code in
  the current directory; the brain runs in the Imperal Cloud on ICNLI. No model
  keys on the machine.
- Full-screen dock: a scrollable, colored output pane with the input box and
  toolbar pinned at the bottom.
- Consent modes — **default** (asks before anything it can't undo), **plan**
  (read-only), **autopilot** (acts without asking); cycle with **Shift + TAB**.
  Spending money always needs a browser approval.
- Reaches your connected Imperal apps (mail, notes, tasks, …) alongside the
  local code tools.
- Slash commands: `/login` `/logout` `/mode` `/cost` `/status` `/clear` `/exit`.
- Live token/cost meter (session total) and update check.
