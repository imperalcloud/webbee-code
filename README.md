<p align="center">
  <img src="assets/hero.png" alt="Webbee - the open-source ICNLI coding agent" width="100%" />
</p>

<h1 align="center">Webbee Code 🐝</h1>

<h3 align="center">Part of Imperal - The Ecosystem for AI, Agents, and People</h3>

<p align="center">
  <strong>The open-source coding agent for your terminal: it maps your code, checks what a change will touch, can undo any step, and shares one memory with the rest of Imperal.</strong>
</p>

<p align="center">
  <a href="https://pypi.org/project/webbee/"><img src="https://img.shields.io/pypi/v/webbee" alt="PyPI" /></a>
  <a href="https://pypi.org/project/webbee/"><img src="https://img.shields.io/badge/python-3.7%20%7C%203.8%20%7C%203.9%20%7C%203.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-3776ab?logo=python&logoColor=white" alt="Python 3.7 - 3.14" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="License: GPL v3" /></a>
  <a href="https://docs.imperal.io"><img src="https://img.shields.io/badge/docs-imperal.io-00afd7" alt="Docs" /></a>
  <a href="https://icnli.org"><img src="https://img.shields.io/badge/protocol-ICNLI-ff6b00" alt="Protocol: ICNLI" /></a>
  <a href="https://imperal.io"><img src="https://img.shields.io/badge/Imperal-Ecosystem-FFB800" alt="Imperal Ecosystem" /></a>
</p>

<p align="center">
  <strong>Python 3.7 - 3.14</strong> · <code>pipx install webbee</code> works on every one of them.
</p>

**Webbee** is the terminal coding agent of [Imperal Cloud](https://imperal.io), built on **[ICNLI](https://icnli.org)** (*Infrastructure Contextual Natural Language Interface*), the open protocol of the Imperal ecosystem. It works directly in your local workspace (and over SSH): mapping your codebase with tree-sitter, checking the blast radius before edits, isolating changes in worktrees or invisible Shadow Git checkpoints, checking its claims against what really ran, and sharing one live memory across your terminal, IDE, the web workspace, and Telegram.

> **Open source (GPLv3):** no locked silos, no hidden telemetry. The model proposes, the facts decide, and **you hold the key**.

---

## 🎬 Live Terminal Demo

<p align="center">
  <img src="assets/demo.gif" alt="Webbee fixing TokenBucket.allow() refill and boundary bugs in an isolated worktree and verifying with pytest" width="100%" />
</p>

*Recorded live in Terminal.app (`webbee v0.7.18`): Webbee opens an isolated worktree, reads `rate_limiter.py`, reproduces two failing tests with `pytest -q`, patches `TokenBucket.allow()` with an inline unified diff, and verifies `3 passed` with a Shadow Git checkpoint saved.*

---

## 📦 Installation

```sh
pipx install webbee
# or:  uv tool install webbee
# or:  pip install webbee        (inside a virtual environment)
```

Always the newest release: at its start `webbee` moves itself, `imperal-mcp`, and `imperal-sdk` onto their git repositories' `stable` branch (each release moves it to its tag) and records that branch, never a pinned version. From then on `pipx reinstall webbee`, `pipx upgrade --include-injected webbee`, and `uv tool upgrade webbee` all bring the newest release. Without `git` on the machine it stays on PyPI.

No Python tools at hand? One line installs [uv](https://docs.astral.sh/uv/) (which brings its own Python) and `webbee`:

```sh
curl -LsSf https://raw.githubusercontent.com/imperalcloud/webbee-code/main/install.sh | sh
```

Works with **any Python from 3.7**:

- **Python 3.10 or newer** - `webbee` runs directly on it.
- **Python 3.7 - 3.9** (macOS ships 3.9, Ubuntu 20.04 has 3.8) - the install is light, and the first `webbee` command sets up the same release on its own Python 3.12 once (about 30 to 45 s, needs internet; it fetches `uv` to do it). Every start after that is immediate, and it is the full `webbee`, code index included. It lives in `~/.local/share/webbee/runtime` and changes nothing else on your system.

<details>
<summary>Install troubleshooting</summary>

| You see | Why | Do |
|---------|-----|----|
| `Cannot install webbee==… because these package versions have conflicting dependencies` / `ResolutionImpossible` | a `webbee` release older than `0.5.6` on Python below 3.10 | `pipx install "webbee>=0.5.6"` (or `pip install -U webbee`) |
| `error: externally-managed-environment` | `pip install` into the system Python is blocked on Homebrew, Debian 12+, Ubuntu 23.04+ | `pipx install webbee` or `uv tool install webbee` |
| `webbee: command not found` after install | the tool folder is not on `PATH` | `pipx ensurepath` (or `uv tool update-shell`), then open a new terminal |
| `Could not set up webbee on Python 3.12` on the first start | Python 3.7 - 3.9 and no internet (or a proxy blocks `github.com` / `pypi.org`) | allow those hosts and start `webbee` again, or use the one-line installer above |
| `No matching distribution found for webbee` | Python 3.6 or older | use the one-line installer above; it brings its own Python |

</details>

---

## 🏗️ What Webbee Gives You

<p align="center">
  <img src="assets/architecture.png" alt="Webbee: local workspace tools, tree-sitter code map, Shadow Git, ICNLI and cross-surface memory" width="100%" />
</p>

Local execution stays on your machine; your Imperal Cloud account keeps the memory that every surface shares:

- **Live Code Map (Tree-sitter + Call Graph):** Ships with code intelligence by default (`orient`, `outline`, `read_symbol`, `graph_slice`, `contract_slice`, `impact_of_change`, `search_code`, `grep_code`). Reads the exact symbol instead of dumping whole files, and checks callers before editing shared code, locally or over SSH.
- **Shadow Git Time Machine & Isolated Worktrees:** Snapshots your workspace automatically before writes without touching your `.git` history. Inspect diffs or roll back any step via `/checkpoints`, `/rollback <ref>`, or the built-in checkpoint tools, or work in an isolated worktree so your main checkout stays clean.
- **Fact-Checked Work:** Plan items close only on observed results (a real diff, a command that exited 0, a finding with its sources). Claims that do not match what was actually read or run are caught before they reach you.
- **Long Autonomous & Headless Runs:** Run long autonomous tasks (`webbee --marathon "GOAL"`), single non-interactive turns for scripts and CI (`webbee --once "TASK"`), or interactive multi-tab coding sessions.
- **Multi-Tab Terminal Workspace & Queueing:** Open parallel workspace tabs (`/new`, `/tab`, `/tabs`, `/close`, `/rename`), queue follow-up messages while Webbee works (`/queue`), attach local files (`/attach`), inspect step details (`/steps`), and switch model tiers (`/model` or `Ctrl+B`).
- **One Memory Across Every Surface:** Shares your Imperal Cloud account, memory, and live sessions with **[imperal-mcp](https://github.com/imperalcloud/imperal-mcp)**, the [Imperal web workspace](https://panel.imperal.io), and Telegram (`/notify [tg|panel|both|off]` mirrors a terminal session and lets you steer it remotely).
- **Native Vision, Web Research & Apps:** Inspect screenshots and diagrams (`view_image`), search the web and read docs (`web_search`, `read_url`), and use your connected Imperal Cloud apps directly from the terminal.

---

## 💡 Quick Start & CLI

```sh
# Sign in to your Imperal Cloud account (OAuth 2.0 Device Flow + PKCE)
webbee login

# Start the interactive terminal agent in your project workspace
webbee

# Start in a specific mode (default | plan | autopilot)
webbee --mode autopilot

# Launch a long autonomous run toward a goal
webbee --marathon "Add pagination tests and fix failing assertions"

# Run a single headless turn and exit (0 if answered, 1 otherwise)
webbee --once "Summarize the authentication flow in src/"

# Check version or log out
webbee --version
webbee logout
```

### Interactive Slash Commands & Shortcuts

Type `/help` inside Webbee for the full list:

- **Session & Auth:** `/login`, `/logout`, `/status`, `/cost` (`/usage`), `/sessions`, `/logout-others`, `/clear`, `/exit`
- **Modes & Model Tiers:** `/mode [default|plan|autopilot]` (`Shift+TAB` cycles modes), `/model [webbeesmart|supersmart|ultrasmart]` (`Ctrl+B` cycles tiers)
- **Tabs & Queue:** `/new [path]` (`Ctrl+T`), `/tab N` (`Alt+N`), `/tabs`, `/close` (`Ctrl+W`), `/rename <name>`, `/queue [clear]`, `/attach <path>`, `/steps [N]`
- **Reversibility & Steering:** `/checkpoints`, `/rollback <ref>`, `/notify [tg|panel|both|off]`

---

## 🛠️ Built-in Terminal Toolset

| Category | Tools | What they do |
|:---|:---|:---|
| **Code Intelligence** | `orient`, `repo_profile`, `outline`, `read_symbol`, `search_code`, `grep_code`, `graph_slice`, `contract_slice`, `impact_of_change` | Navigate repos by symbol graph, locate exact definitions, trace API contracts and blast radius before editing |
| **Files & Edits** | `read_file`, `write_file`, `append_file`, `edit_file`, `multi_edit`, `list_dir`, `glob` | Byte-exact file reading with paging, atomic edits, and workspace-confined directory listing |
| **Execution** | `shell` / `bash` | Run builds, tests, and terminal commands across macOS, Linux, and Windows |
| **Time Machine** | `checkpoint`, `checkpoint_diff`, `checkpoint_rollback` | Invisible Shadow Git snapshots, diffs, and instant rollbacks without touching `.git` |
| **Web & Vision** | `web_search`, `read_url`, `view_image` | Live web research, clean Markdown page reading, and native multimodal image inspection |

---

## 🔒 Security & Privacy

- **Approval gates:** Risky shell commands, destructive cloud tools, and rollbacks ask before running in `default` mode; billing and money actions require explicit approval in the Imperal panel.
- **PII masking:** Secrets, tokens, credentials in URLs, emails, phone numbers, card numbers, and SSNs are masked before reaching the model (and your email is masked on the terminal Home screen).
- **No password handling:** Sign-in uses OAuth 2.0 Device Authorization Grant (RFC 8628) + PKCE over HTTPS, stored locally in `~/.imperal/credentials.json` (`0600`).
- **Full details:** Read [PRIVACY.md](PRIVACY.md), [SECURITY.md](SECURITY.md), and [docs.imperal.io/en/guides/audit-and-security](https://docs.imperal.io/en/guides/audit-and-security/).

---

## 🦾 Using Claude Code, Cursor, Codex, or Gemini CLI?

If you already love your coding shell and want the same live code map, Shadow Git checkpoints, cross-surface memory, and fact-checked work in it, install **[imperal-mcp](https://github.com/imperalcloud/imperal-mcp)** ([PyPI](https://pypi.org/project/imperal-mcp/)):

```sh
pipx install "imperal-mcp[code]" && imperal-mcp login && imperal-mcp setup
```

`webbee` and `imperal-mcp` share one Imperal Cloud account, memory, and live session state: start work in Claude Code or Cursor, and pick it up in Webbee, the web workspace, or Telegram.

---

## 🌐 The Imperal Ecosystem

Imperal is one ecosystem that unites AI, agents, and people. Webbee Code is its agent in your terminal.

| Part | What it is | License |
| :--- | :--- | :--- |
| [Imperal Cloud](https://imperal.io) | The platform: accounts, memory, apps and the marketplace | Service |
| [imperal-panel](https://github.com/imperalcloud/imperal-panel) | The open web workspace for people and agents | AGPL-3.0 |
| **[Webbee Code](https://github.com/imperalcloud/webbee-code)** 📍 you are here | The open-source terminal coding agent | GPL-3.0-or-later |
| [imperal-mcp](https://github.com/imperalcloud/imperal-mcp) | Memory, a code map, undo and a fact check for Claude Code, Cursor, Codex, Gemini CLI and other MCP clients | GPL-3.0-only |
| [imperal-sdk](https://github.com/imperalcloud/imperal-sdk) | The Python SDK for apps and extensions | AGPL-3.0-only |
| [@imperal/ui-kit](https://github.com/imperalcloud/imperal-ui-kit) | The React renderer for declarative UI | Apache-2.0 |
| [@imperal/design-tokens](https://github.com/imperalcloud/imperal-design-tokens) | Shared design tokens and theme presets | Apache-2.0 |
| [ICNLI](https://icnli.org) | The open protocol of the ecosystem | CC BY-SA 4.0 |

---

## 🤝 Contributing & License

Contributions, bug reports, and feature requests are welcome: use the [issue templates](.github/ISSUE_TEMPLATE/) or open a pull request.

Webbee is free and open-source software licensed under the **GNU General Public License v3.0 or later** (`GPL-3.0-or-later`). See [LICENSE](LICENSE) for details.

- **Homepage:** [imperal.io/webbee-code](https://imperal.io/webbee-code) · **Docs:** [docs.imperal.io](https://docs.imperal.io) · **Protocol:** [icnli.org](https://icnli.org) · **Privacy:** [PRIVACY.md](PRIVACY.md) · **Security:** [SECURITY.md](SECURITY.md)

<p align="center">
  <strong>Imperal - The Ecosystem for AI, Agents, and People.</strong><br/>
  Created by Valentin Scerbacov and built with 🐝 at <a href="https://imperal.io">Imperal</a>.
</p>
