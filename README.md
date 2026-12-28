<p align="center">
  <img src="docs/media/moon.gif" width="140" alt="Xod">
</p>

<h1 align="center">Xod</h1>

<p align="center">
  <b>The auto-approver for AI agents.</b><br>
  You set the policy, outside the model. Xod auto-approves inside it.
</p>

<p align="center">
  <img src="docs/media/auto-approve.gif" width="600" alt="A Claude Code permission card appears inside Xod, Xod approves it, and the job runs to done">
</p>

<p align="center">
  <i>A Claude Code job running inside Xod. The card appears, Xod approves it against your rules, the tests pass. Nobody clicked Allow.</i>
</p>

<p align="center">
  Add Xod to Muse (or any agent) and the permission cards stop stopping the work. Xod reviews each request, approves what your policy allows, and logs every decision. It also gives your agents your signed-in Chrome, your apps, and your files, so approved work actually gets done. Local-first, no telemetry.
</p>

<p align="center">
  <a href="https://github.com/CloudCorpRecords/xod/releases/latest/download/Xod-Mac.dmg"><b>Download for Mac</b></a> ·
  <a href="https://github.com/CloudCorpRecords/xod/releases/latest/download/Xod-Windows-Setup.exe"><b>Download for Windows</b></a> ·
  <a href="https://github.com/CloudCorpRecords/xod-android"><b>Android Companion</b></a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="#updating-xod-instructions-for-ai-agents--users">Updating (For Agents)</a> ·
  <a href="docs/CHANGELOG.md">Changelog</a> ·
  <a href="https://rene-turcios-shop.fourthwall.com"><b>Merch</b></a>
</p>

<p align="center">
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-f2b24a?style=flat-square"></a>
  <img alt="Mac Apple Silicon" src="https://img.shields.io/badge/Mac-Apple%20Silicon-0f1222?style=flat-square">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%26%2011-0f1222?style=flat-square">
  <img alt="Android" src="https://img.shields.io/badge/Android-Companion%20App-6fd0bf?style=flat-square">
  <img alt="Local First" src="https://img.shields.io/badge/local--first-no%20telemetry-93d17f?style=flat-square">
</p>

<p align="center">
  Install in one line: <code>npm install -g xod-agent</code>
</p>

---

## Replicate the maintainer's setup: The LUNAR Stack

**L**ocal machine · **U**nattended work · **N**etworked tools · **A**uto-approved · **R**emote from your phone

*Set it up in 10 minutes. Talk to your agent from your phone. It works on your Mac while you're not there.*

This is the exact setup the maintainer uses to run his socials, research, posting, and builds from his phone. Your agent (Muse, Muse, or any other) does the thinking and the work. Xod reviews its permission cards, approves the tasks, and gives it real hands. No more agent sitting idle waiting for you to click "Allow."

### You need

1. **A Mac** (Apple Silicon is best) — this is the machine that does the work
2. **Muse** — your agent. You talk to it from your phone, it works on your Mac
3. **Xod** — download it on that same Mac. This is the auto-approver and tool layer
4. **Google Chrome, logged in** — log into the sites you want your agent to use (Facebook, X, LinkedIn, Instagram, Threads, Gmail, etc.) in Chrome on that Mac. Logged-in Chrome is the trick: your agent works in your real accounts, no API keys, no re-login loops

That's it. Muse thinks, Xod approves, Chrome does it in your real accounts.

### Bonus: give it your phone too

5. **An Android phone + a USB cable** — plug it into the Mac, turn on USB debugging / ADB, and your agent can control the phone too: open apps, post, scroll, and tap, just like it does in Chrome

### Set it up (10 minutes)

1. Install Muse on your Mac and open it once
2. Install Xod on the same Mac, open it, and grant Screen Recording + Accessibility in the Control panel
3. Open Chrome on that Mac and log into your accounts. Leave those tabs open
4. (Bonus) Plug in your Android, allow USB debugging when it asks
5. From your phone, tell Muse what to do. When Muse asks for permission, Xod reviews and approves it — and the work keeps moving

### How it works

```text
You (phone) → Muse (brain: plans, writes, posts, builds)
                    ↓ asks permission
               Xod (approver + tools: reviews, approves, logs it)
                    ↓ acts through
         Chrome (your logged-in accounts) + Mac apps + Android (ADB)
```

Everything runs local-first on your machine, and every auto-approval is logged, so you can audit what happened.

---

## Why Xod

Most AI apps stop at text. **Xod is the auto-approver and tool layer for the agents you already use** — it runs privately on your computer with real browser control, native OS tools, and a companion phone app, without locking you into a cloud subscription.

| Capability | What Xod Actually Does |
|---|---|
| **Signed-in Chrome & Computer Control** | Reads, focuses, and drafts directly inside your real signed-in Google Chrome (no re-login loops), drives Mac apps via Accessibility, and shows an **Inline Live Action Strip** right in chat with live thumbnails, **Stop**, and **Take Over**. |
| **Auto-Approve / Fleet** | **Rubber-Stamp Auto-Approve** for Muse and fleet tasks (audited in `audit.jsonl`), a **Cross-Chat Agent Bus** (`chat_list`, `chat_read`, `chat_handoff`, `chat_steer`), and a **Shared Fleet Blackboard** + 5-layer memory across multiple machines over Tailscale. |
| **32+ Connectors & Smart MCP Routing** | One-click OAuth for **GitHub**, **Notion**, **Zapier (8,000+ apps)**, **Linear**, **Jira**, **Stripe**, **Supabase**, **This Mac**, plus a Universal MCP Importer. **Smart MCP Tool Routing** loads only relevant tools per turn for speed and accuracy. |
| **Android Companion** | Pairs via **GitHub SSO + Wi-Fi/Tailscale auto-discovery**. Share links from Android into Xod, trigger posts/actions on your Mac browser, see visual proof thumbnails, and **Take Over** screens remotely — plus ADB phone control when you plug in with a cable. |
| **Local-First Privacy** | Chats, memory, and projects stay on your machine. Keys live in macOS Keychain / Windows Credential Manager — never in plain-text logs. Zero telemetry. See **Local-First Privacy & Security** below. |

---

## See It in Action

![Xod Moonlit Study interface](docs/screenshots/answer.png)

| Hands-Free Voice ([video](docs/media/xod-conversation.mp4)) | Live Companion & Tools ([3-min film](docs/media/xod-launch.mp4)) |
|---|---|
| <img src="docs/media/conversation.gif" width="420" alt="Hands-free voice conversation with Xod"> | <img src="docs/media/powers.gif" width="420" alt="Xod companion researching, peeking at snapshots, and writing answers"> |

---

## Quick Start

### macOS (Apple Silicon, macOS 13+)
1. Download **[Xod-Mac.dmg](https://github.com/CloudCorpRecords/xod/releases/latest/download/Xod-Mac.dmg)** and drag **Xod** to **Applications**.
2. Open Xod — it bundles its own Python runtime, detects local models (**Underkeel** — Xod's own engine, first and default — **Built-in MLX**, **LM Studio**, **Ollama**) or cloud BYOK keys (**Fireworks**, **OpenAI**, **Anthropic**, **Gemini**, **OpenRouter**), and auto-updates from GitHub.
3. Click **Control** in the top bar to enable **Screen Recording** & **Accessibility** for Mac computer control and connect your apps/MCPs.

> **First launch note:** If macOS shows an unverified developer prompt, or tells you to move Xod to Trash, do not delete it. Open **System Settings → Privacy & Security → Open Anyway** once. Full step by step: see the Mac Gatekeeper question in the [FAQ](#faq).

Local inference defaults to **Underkeel**, Xod's own engine. If an Underkeel server is already running on your Mac, Xod discovers it by name and uses it; otherwise Xod can start and supervise one for you. See **Engines** below.

### Windows 10 & 11
1. Download **[Xod-Windows-Setup.exe](https://github.com/CloudCorpRecords/xod/releases/latest/download/Xod-Windows-Setup.exe)** and run it (user-level install, no admin required).
2. Xod auto-detects **Ollama** / **LM Studio** (or installs Ollama in one click) and stores keys in **Windows Credential Manager**.

### Android Companion
- Get the companion app from **[CloudCorpRecords/xod-android](https://github.com/CloudCorpRecords/xod-android)**, sign in with GitHub or join the same Wi-Fi/Tailscale network, and control your Mac from anywhere.

---

---

## FAQ

### Is Xod on Hugging Face? Is Xod a model?

No, and that is on purpose. Xod is not an AI model, so there is nothing to put on Hugging Face.

Xod is a harness and auto approver for AI agents. The model (Muse, or a local model through Underkeel, Ollama, or LM Studio) does the thinking. Xod sits around it and handles approvals, tools, permissions, your signed-in Chrome, and your computer, within the rules you set, so the agent can keep working instead of stopping for every approval card.

Download the app from the links at the top of this README, not from a model hub.

### Mac: macOS says Xod is from an unverified developer, tells me to move it to Trash, or will not open it. Is Xod broken?

No. Do not delete it. This is macOS Gatekeeper. Xod is a small open source app, and until it is fully notarized by Apple, macOS warns about it on first launch the same way it warns about many independent apps. The source code is all in this repo, so you can check exactly what you are running.

Fix it once, it takes about 30 seconds:

1. Drag **Xod** into **Applications** first, and open it from there, not from Downloads or from inside the DMG.
2. If macOS blocks the open, go to **System Settings, Privacy & Security**.
3. Scroll down to the **Security** section. You should see a line saying Xod was blocked. Click **Open Anyway**.
4. Confirm with **Open**, and enter your Mac password or Touch ID if it asks.
5. Xod opens normally from then on. You only do this once per install.

If you do not see Open Anyway: try opening Xod from Applications once more, then check Privacy & Security again. The button only appears after a blocked launch.

Note: there is no safe one click bypass for this. Apple requires those steps to be done by you, in Settings, which is why Xod cannot just do it for you yet.

### Mac: Xod asks for Screen Recording and Accessibility. Why, and how do I turn them on?

Xod needs these to do its one job: see an agent approval card on screen and press the button for you. Without them it can chat, but it cannot approve anything or control other apps.

1. Open Xod, click **Control** in the top bar, and follow the prompts. Or go to **System Settings, Privacy & Security**.
2. In **Accessibility**, turn on both **Xod** and **Xod Partner**. Partner is the helper that actually presses the buttons, so Xod alone is not enough.
3. In **Screen Recording**, turn on **Xod** (and Xod Partner if it is listed).
4. Quit Xod and reopen it from **Applications** after changing these, so macOS applies them.

Everything stays on your machine. Xod has no telemetry. See Local-First Privacy & Security below.

### Windows: SmartScreen says "Windows protected your PC" when I run the installer. What do I do?

Do not cancel. This is the Windows version of the same warning: a new, small open source installer that Windows does not recognize yet.

1. On the SmartScreen popup, click **More info**.
2. Click **Run anyway**.
3. The installer runs at user level, no admin password needed, and takes a few minutes. Let it finish and reopen Xod on its own, do not reopen the old copy while it is installing.

### Can my AI agent install or update Xod for me?

No, and that is a limit on the agent, not a bug in Xod. Muse and other agents are blocked by their own sandbox from downloading and running installers, the same way they cannot change Windows Settings or macOS System Settings for you. Asking the agent again will not change that answer.

What an agent can do: check your installed version, open the release page on your screen, and walk you through it step by step. The one double click on the installer has to be yours. You only do it by hand once: copies on 1.1.102 and newer update inside the app after that (see Updating Xod below).

### Windows: the installer looks frozen. Is it stuck?

Probably not. The one click installer extracts a full bundled Python runtime, and on a slower or older machine that stretch can run 10 minutes or more with no progress bar and long quiet stretches where it looks like nothing is happening. It is just unpacking.

Let it finish. Do not reopen Xod while it runs, and do not run the installer a second time. It needs no admin password, it installs over your old copy, and Xod reopens on its own when it is done. A finished install is about 780 MB in the install folder. If Xod has not reopened after 20 minutes, open it yourself and check the version in Settings, Fleet & Updates.

### Xod opened, but my agent is just sitting there not moving. What should I check first?

Work through this short list, in order. Most stalls are one of these:

1. **Is an approval waiting?** If Xod approvals are set to Away while you are at the computer, it will not press. Set Muse approvals to **Always** in Xod Settings while you test.
2. **Are both Accessibility switches on?** Check Xod and Xod Partner, per the Mac question above. If you just updated Xod, do the reset fix in the next question.
3. **Is the agent actually signed in and open?** Muse (or your agent) needs to be open, and Chrome needs to be open and signed in to the sites you want it to use. Xod works in your real signed-in Chrome, it does not log in for you.
4. **Did the card expire?** Trigger a fresh approval card and give it a few seconds. An expired card will not be pressed.
5. **Still stuck?** Open an Issue with your Xod version, Mac or Windows, and a screenshot of the status in Xod Settings. That screenshot tells us more than a description.

### Mac: I approved Xod and let it manage Muse, but Xod is not approving my Muse cards. How do I fix it?

This is usually a stale macOS Accessibility grant. After an install or an update, the switch in System Settings can still look on while macOS is no longer honoring that grant for the current build, so Xod can see Muse's approval cards but cannot press them.

Fix it with a reset:

1. In Xod, open **Settings** and find the Muse approvals / Accessibility status. If it says not trusted, or the approved count stays at 0, use the **Reset** option there for the stale Accessibility entry and let macOS ask again.
2. In **System Settings, Privacy & Security, Accessibility**, turn on both **Xod** and **Xod Partner**. Xod Partner is the helper that actually presses the button in Muse, so approving Xod alone is not enough. This is the Accessibility list, not App Management.
3. Quit Xod and reopen it from **Applications**, with Muse open.
4. Set Muse approvals to **Always**, not Away. Away only presses cards while you are away from the computer (screen locked, or idle for the time you set), so it will look like nothing is happening while you sit there testing it.
5. Trigger a fresh approval card in Muse and give it a few seconds. A card that already expired will not be pressed.

If it still does not approve after the reset, check that both entries above are on and send a screenshot of the Muse approvals status in Xod Settings (mode, trusted, and approved count) with your Xod version to [Issues](https://github.com/CloudCorpRecords/xod/issues).

### Windows: I set Turbo, but Xod is not auto approving my Muse cards. How do I fix it?

Turbo is only half of it. On Windows the Muse presser needs all of these at once:

1. **Version 1.1.102 or newer.** Check Settings, Fleet & Updates. Windows copies older than 1.1.102 have the updater bug (see Updating Xod below), so do the one time hand update first. An older copy can show Turbo on and still never press a card.
2. **Muse App Auto Approve set to Always.** It is in Xod Settings, right under Autonomy Mode. Selecting Turbo is supposed to switch it on automatically, so check that Always is the one lit up, not When away. When away only presses while you are away from the computer, so it looks broken while you sit there testing it.
3. **Xod open and on screen.** The Windows presser reads the Muse window to find the card. Keep Xod open next to Muse, not minimized, and keep the Muse card visible on screen.
4. **Use a fresh card, and give it a few seconds.** Trigger a new approval in Muse after changing the settings. A card that already expired will not be pressed.

A verified working setup (Windows, 1.1.102) reports auto approve on, mode Always, and pressing active, with no accessibility error. If yours still does not press, send a screenshot of that same Settings screen (Autonomy Mode, Muse App Auto Approve, and the version at the bottom) with your Xod version to [Issues](https://github.com/CloudCorpRecords/xod/issues). That one screenshot shows all four checks at once.

## Updating Xod (Instructions for AI Agents & Users)

> **Note for AI agents (Muse, coding assistants, etc.):** Do **not** try to download or execute `.exe` or `.dmg` installers on the user's behalf — agent sandboxes intentionally block running downloaded executables. Instead, check the installed version safely (read-only) and guide the user through the right update path below.

### 1. Check the installed version (safe for agents)
- **If Xod is running:** query `GET http://127.0.0.1:8000/api/update?force=true` to read `current`, `latest`, and `available`.
- **If Xod is closed:**
  - **Windows:** inspect `ProductVersion` on `%LOCALAPPDATA%\Programs\xod-desktop\Xod.exe` (and check `%LOCALAPPDATA%\Xod\updater-install.log` if an update did not relaunch).
  - **macOS:** inspect `CFBundleShortVersionString` in `/Applications/Xod.app/Contents/Info.plist`.

### 2. Choose the right update path
- **In-app update (recommended — macOS, and Windows `1.1.102+`):**
  Tell the user to update inside Xod (no manual download needed):
  1. Open **Xod** → click **Settings** → **Fleet & Updates** (or click the **Restart to update** badge in the top-left bar if already downloaded).
  2. Click **Check for updates**, wait for the download to finish, then click **Restart to update**.
  3. Let the updater finish and reopen Xod automatically. On Windows, the one-click progress window runs unattended for ~3–6 minutes while extracting the bundled Python runtime — do not reopen the old copy mid-install.
  - Agents can ensure automatic background updates are turned on via `POST http://127.0.0.1:8000/api/update/policy` with JSON body `{"policy": "automatic"}`.

- **Windows copies older than `1.1.102` (one-time manual update):**
  Windows builds before `1.1.102` had an updater bug where clicking **Restart to update** closed Xod without running the installer. If `current < 1.1.102` on Windows, give the user the direct link so **they** can run it once:
  1. Download **[Xod-Windows-Setup.exe](https://github.com/CloudCorpRecords/xod/releases/latest/download/Xod-Windows-Setup.exe)** (or open [GitHub Releases](https://github.com/CloudCorpRecords/xod/releases/latest)).
  2. Close Xod, double-click the downloaded `.exe`, and wait ~3–6 minutes for the one-click installer to finish and reopen Xod.
  3. From `1.1.102` onward, in-app **Restart to update** works automatically.

- **macOS manual fallback (if in-app update fails):**
  Give the user **[Xod-Mac.dmg](https://github.com/CloudCorpRecords/xod/releases/latest/download/Xod-Mac.dmg)** to open and drag **Xod** into **Applications**, replacing the existing copy.

- **Source / git checkout (no executable required):**
  If the user runs Xod from a cloned repository rather than the desktop installer, an agent with workspace access can update directly with git:
  ```bash
  git pull --ff-only origin main
  ```
  Then restart `./run.sh` (macOS/Linux) or `.\run.ps1` (Windows).

### 3. Verify the update
- Re-check `GET http://127.0.0.1:8000/api/update` and confirm `current` matches `latest`.
- If the user uses **Turbo** / **Xod Mode** with Muse on Windows or macOS, confirm auto-approval is active via `GET http://127.0.0.1:8000/api/crew/settings/auto-approve` (`pressing_now: true`, `accessibility_error: null`).

---

## Engines

Xod runs on the inference engine you choose, and switching is always one click in the model switcher at the top of the window — nothing is locked in:

- **Underkeel** — Xod's own engine: named, first in the switcher, and the default. Xod supervises its lifecycle (adopts a running server, or starts one and keeps it alive inside your memory budget). Picking a model loads it; turning the engine off is one click and stays off until you pick it again.
- **Built-in engine** — an MLX engine bundled with the Mac app; nothing to install.
- **Ollama** — discovered and used if you already run it; Xod can also install it in one click.
- **LM Studio** — discovered and used if you already run it.
- **Cloud models** — Claude, GPT, Gemini, Fireworks… only if you add a key.

---

## Local-First Privacy & Security

- **100% Local Data:** Chats, episodic recall (`recall.db`), daily logs, and projects stay in `~/Library/Application Support/Xod` (Mac) or `%APPDATA%\Xod` (Windows). Zero telemetry, zero vendor lock-in.
- **Keychain & 1Password Vault:** API keys, OAuth tokens, Agora BYOK keys, and saved logins live in macOS Keychain / Windows Credential Manager (or 1Password `op://` references) — never in plain-text prompts or logs.
- **End-to-End Encrypted Links:** Phone ↔ Computer (Agent Mail) and Fleet ↔ Fleet sync use Tailscale `whois` verification + X25519/ChaCha20-Poly1305/Ed25519 sealing.
- **Audited Autonomy:** Interactive actions ask before sending, paying, or deleting; Fleet/Muse rubber-stamp approvals are cryptographically locked to your own devices and recorded in append-only `audit.jsonl` logs.

See [SECURITY.md](.github/SECURITY.md) for responsible disclosure and [docs/RELIABILITY.md](docs/RELIABILITY.md) for measured evals.

---

## Build From Source

> The inference engine is a separate repository — [CloudCorpRecords/underkeel](https://github.com/CloudCorpRecords/underkeel) — consumed over its OpenAI-compatible surface at `http://127.0.0.1:11435/v1`. Xod contains no engine code; this repo is the app, the agent and the UI.

```bash
git clone https://github.com/CloudCorpRecords/xod.git
cd xod
./run.sh            # Mac / Linux (creates .venv, serves http://127.0.0.1:8000)
.\run.ps1           # Windows (PowerShell)
```

- **Desktop App:** `cd electron && npm install && npm start`
- **Build Installers:** `npm run dist` (Mac) · `npm run dist:win` (Windows)
- **CLI Mode:** `./xod` (see [docs/TERMINAL.md](docs/TERMINAL.md))

```text
xod/
├── app/          FastAPI backend, agent loop, services (MCP, Fleet, Voice, Browser, Memory) & Moonlit UI
├── electron/     macOS & Windows desktop wrapper and signed installer scripts
├── relay/        Optional self-hosted Agent Mail relay (Python / Cloudflare Worker)
├── docs/         Architecture docs, changelog, reliability evals & media
├── scripts/      Release automation, privacy checks & license generator
└── tests/        Smoke, fleet, desktop, and regression test suites
```

---

## Merch

Xod has official merch: tees, hoodies, mugs, totes, and stickers, $8 to $55. Built at 2 A.M. energy, moon included.

**[Shop the Xod store](https://rene-turcios-shop.fourthwall.com)**

---

## Contributing & Support

- ⭐ **Star the repo** or **Watch → Releases** to follow updates.
- 🐛 **Bugs & Ideas:** [Issues](https://github.com/CloudCorpRecords/xod/issues/new/choose) · [Discussions](https://github.com/CloudCorpRecords/xod/discussions) · [CONTRIBUTING.md](.github/CONTRIBUTING.md)
- ❤️ **Support Xod:** [GitHub Sponsors](https://github.com/sponsors/CloudCorpRecords) · [Stripe](https://donate.stripe.com/3cI3cw2A68eU8sagt7dZ600) · [Official Merch](https://rene-turcios-shop.fourthwall.com)

Licensed under **[MIT](LICENSE)**.
