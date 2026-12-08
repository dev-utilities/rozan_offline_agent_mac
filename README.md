# Rozan — a private, on-device AI agent for macOS

*Rozan* (روزن) is Urdu for a small window: it sees your Mac, and nothing leaves it.

Rozan is a desktop agent that can work with your files, apps, browser and mail **using only local
models** (llama.cpp on your Mac, started and stopped by Rozan itself; no Ollama app). No prompt, page, email or file is ever sent to a third-party AI. It is
built so that **prompt injection cannot turn into an action**, following the CaMeL design
(Google DeepMind): a planner that never sees untrusted content, a quarantined reader that cannot act,
and a policy enforced in code.

> Status: **beta**. It works, it is careful, and it is still learning. macOS only.

## What it does

- A floating bubble on every Space. Click it (or ⌃⌥Space) to chat; hover for 🎤 dictate and × quit.
- Plain questions get a direct answer. Follow-ups ("can you do this?") understand the earlier chat.
- Tasks become a plan. Plans that only read or show things run at once; anything risky
  (shell, send, click, type, trash, write) shows each step and its exact command first, and every risky
  step asks again while it runs.
- Tools: files (read, write with backup, move to Trash), read-only shell, Gmail (IMAP), your **real
  Chrome** through the Rozan Bridge extension (open, read, snapshot, screenshot, click/type with real input in
  its own "Rozan" tab group, with a visible cursor and a Stop bar), any app on screen through
  the macOS **Accessibility** API (read windows, press buttons, type into fields), Mac info (memory, disk,
  battery, busiest apps), keyboards / input languages.
- Safety: per-task scope from your words only, provenance tags on every value, approval cards, a
  never-control list of apps and never-visit list of sites, standby on low memory, emergency stop, a
  hash-chained audit log, encrypted memory, isolated and incognito chats.
- Voice input with Apple's on-device recognition only.

## How it stays safe

```
 you ──request──▶ PLANNER (local model) ──static JSON plan──▶ EXECUTOR (Python)
                  sees: your request, this chat's            │
                  earlier requests/replies, tool list        ├─ scope check (what this request may do)
                  never sees: email, web, files, screens     ├─ policy check per step (data-flow + control-flow taint)
                                                             ├─ approval card for anything risky
                                                             ├─ audit log
                                                             ▼
                              READER (quarantined model) ◀── untrusted content
                              no tools; returns ONE typed schema (bool/enum/capped string)
```

1. **The plan is fixed before anything untrusted is read.** Nothing an email or web page says reaches the planner.
2. **The reader cannot act.** It only fills small typed answers; anything else fails closed.
3. **Every value carries provenance.** `policy.yaml` says which sources may reach which tool, as arguments and as
   conditions. Text read from a page can be shown to you, but it can never become a shell command, a URL, a
   recipient, a click target or typed text, unless you picked it yourself from a list.
4. **Risky tools ask you first**, showing the exact arguments.
5. **Some things are never controlled**: terminals, password managers, System Settings, and Rozan itself
   (`desktop.blocked_apps`), and sites on `browser.blocked_hosts`.
6. **Secrets never enter a prompt.** Tools read credentials at call time from `~/.personal_agent/secrets.json`.
7. **Everything is logged** to `~/.personal_agent/audit.jsonl` (hash-chained; `GET /audit/verify`).

The worst case of a fully fooled reader is a *wrong verdict on the item it read*
(`tests/test_executor.py::test_injected_email_can_only_flip_its_own_verdict`).

## Install

1. Download **Rozan-…-arm64.dmg** from [Releases](https://github.com/dev-utilities/rozan_offline_agent_mac/releases).
2. Open it and drag **Rozan** to **Applications**, then open Rozan.
3. **Rozan Setup** opens on first launch and checks everything it needs, each with an **Install** button
   (Details shows every command and its output):
   - **llama.cpp**: runs the AI model on your Mac (`brew install llama.cpp`; one small program, no app).
   - **Python 3.11+**: installed with [uv](https://docs.astral.sh/uv/), no admin password.
   - **Rozan's Python packages**: a private environment in `~/Library/Application Support/Rozan`.
   - **The AI model** (`qwen3.5:4b`, about 2.7 GB, in `~/.personal_agent/models`). The optional Unfiltered
     model: `python -m agent.engine pull huihui_ai/qwen3.5-abliterated:4B-q4_K`.
   - **Chrome connection** (optional).
   When all are green, press **Start Rozan**. Setup is always available from the menu: *Rozan → Setup & Requirements…*
4. Ask Rozan *"install your chrome extension"* to connect your browser. It asks for Accessibility permission
   the first time it needs to see other apps.

Chrome extension permissions (since 0.5.0): `tabGroups` (Rozan's tabs live in an orange "Rozan" group; it clicks
and types only there; drag a tab into the group to hand it over) and `debugger` (clicks and typing are sent as real
input, so sites like Gmail respond; Chrome shows "Rozan Bridge started debugging this browser" while Rozan acts,
and Rozan detaches when the run ends). While a run is going, Rozan's tabs show a **Stop** bar; Stop or **Esc**
cancels the run. Since 0.5.7 the extension reloads itself when Rozan ships a newer version (on connect, never
mid-run). Older copies need one manual reload: `chrome://extensions` → Rozan Bridge → ↻.

The app is not notarized by Apple yet. The first time, macOS may say it can't verify the developer: open
**System Settings → Privacy & Security** and click **Open Anyway** next to Rozan.

Requirements: an Apple silicon Mac with macOS 14 or later, and about 6 GB of free disk space.

Optional Gmail over IMAP (Google Account → Security → 2-Step Verification → App passwords):

```sh
mkdir -p ~/.personal_agent && cat > ~/.personal_agent/secrets.json <<'J'
{"gmail": {"user": "you@gmail.com", "app_password": "xxxx xxxx xxxx xxxx"}}
J
chmod 600 ~/.personal_agent/secrets.json
```

## Build from source

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # or: uv venv && uv pip install -e ".[dev]"
.venv/bin/python scripts/install_chrome_bridge.py
scripts/build_mac_app.sh            # development build: runs the code in this folder
scripts/make_dmg.sh                 # self-contained app + dist/Rozan-<version>-arm64.dmg
```

Releases: pushing a tag like `v0.1.0` makes GitHub Actions build the DMG on an Apple-silicon runner and attach it
to the release (`.github/workflows/release.yml`).

## Use

- Click the bubble or press ⌃⌥Space; ⌃⌥D to dictate. Right-click the bubble or use the menu bar icon for
  New chat, Open full app, Standby, Watcher, Emergency stop, Open at login, Quit.
- Full app: chats, audit log, settings (memory, watcher, browsers, permissions).
- Without the Mac app: `python -m agent.server --open` (real) or `--fake --open` (scripted models, no setup).

## Develop

```sh
.venv/bin/python -m pytest                          # core, policy, API, desktop guard rails, web UI (headless)
swift scripts/pa_signal.swift toggle|fullapp|dictate   # drive the running app from scripts
```

- New tool: a function in `agent/tools/`, a `ToolSpec` with a `source` label, an entry in `policy.yaml`
  (`allow_sources`, `approval`, `risk`), and a capability in `agent/scope.py`. Unlisted tools are refused.
- Design notes and decisions: `HANDOFF.md`. Requirements and status: `REQUIREMENTS.md`.

## Known limits

- Small local models still make mistakes; the validator, scope check and approvals catch the dangerous
  ones, not the silly ones. Bigger models (Qwen 3.5 9B, Gemma 4 12B) are an option on Macs with more free memory.
- The reader can be fooled into a wrong verdict on one item; keep approvals on for trash and send.
- Desktop control depends on each app's accessibility labels; some apps expose very little.

## Credits

Icons: [Lucide](https://lucide.dev) (ISC License). Architecture: CaMeL, "Defeating Prompt Injections by
Design" (Debenedetti et al., Google DeepMind).
