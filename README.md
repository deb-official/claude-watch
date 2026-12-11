<div align="center">

<img src="web/icon-512.png" width="104" alt="Claude Watch app icon">

# Claude Watch

**See and answer the Claude Code sessions on your Mac from your iPhone.**

[![CI](https://github.com/deb-official/claude-watch/actions/workflows/ci.yml/badge.svg)](https://github.com/deb-official/claude-watch/actions/workflows/ci.yml)
[![CodeQL](https://github.com/deb-official/claude-watch/actions/workflows/codeql.yml/badge.svg)](https://github.com/deb-official/claude-watch/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/deb-official/claude-watch/badge)](https://scorecard.dev/viewer/?uri=github.com/deb-official/claude-watch)
[![Python 3.11–3.14](https://img.shields.io/badge/python-3.11%E2%80%933.14-3776ab)](pyproject.toml)
[![macOS · iOS](https://img.shields.io/badge/platform-macOS_·_iOS-555555)](#requirements)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-555555)](LICENSE)

</div>

Claude Code often stops to ask: may I run this command, which option do you want, is this plan right? If you have stepped away, the
session waits until you are back. Claude Watch puts those moments on your phone.

Hooks in Claude Code report what every session does to a small server on your Mac. An iPhone Home Screen app shows the sessions live,
over your own [Tailscale](https://tailscale.com) network, and sends a notification when one needs you or finishes while you are away.
Pair the phone with a passkey and you can answer from it too, with Face ID, whether or not the Mac is locked.

There is no cloud service and no account: one Python server, plain JavaScript with no build step, and nothing reachable from the
internet.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots-dark.png">
  <img src="docs/screenshots-light.png" alt="Three iPhone screens. The session list: one session needs a permission decision, one asked a question, one is working, with plan usage. A conversation that ends in a permission request with Allow and Deny. A Markdown document with a table, math and code.">
</picture>

<sub>The real app, running against made-up sessions (<code>scripts/demo.py</code>, photographed by <code>scripts/screenshots.py</code>).</sub>

**[Features](#features)** · **[How it works](#how-it-works)** · **[Requirements](#requirements)** · **[Setup](#setup)** ·
**[Everyday use](#everyday-use)** · **[Configuration](#configuration)** · **[Security](#security)** ·
**[Troubleshooting](#troubleshooting)** · **[Development](#development)**

## Features

**Watch every session**

- **One live list** of the interactive Claude Code sessions on the Mac, in the terminal or VS Code, grouped into *Needs you*,
  *Working*, *Finished* and *Idle*. Each card shows the project, the model and effort, how much context is used, where the session
  runs, and what Claude is doing right now.
- **The conversation**, as Claude Code shows it: your prompts, Claude's replies rendered as Markdown, and every tool call. Earlier
  messages load on demand.
- **Agents and background work**: every subagent a session started, with its type, model, tool calls and latest step (tap one to read
  its own conversation), and background commands with the end of their output.
- **Plan usage**: your current session and weekly limits, with their reset times, kept fresh from Claude Code's own `/usage` reading.
- **Light, dark or automatic** appearance.

**Get notified when it matters, not before**

- **Push notifications** when a session waits on you: after 10 seconds if the Mac is locked, after 45 seconds if nobody has touched it
  since the session started waiting, and after 3 minutes in any case.
- **A notification when a session finishes** while you are away, unless it still has background work running.
- Pushes are end-to-end encrypted. Apple's push service carries them but can't read them.

**Answer from the phone** (optional; each action needs Face ID)

- **Allow or deny** a permission request, optionally with a note for Claude.
- **Answer Claude's questions**: pick an option, or write your own answer.
- **Approve a plan**, or send it back with a note.
- **Message any session.** An idle one starts a new turn at once. A working one gets your message when its turn ends, and you can
  cancel it until then.
- **Stop a session.** The step that is running finishes, and nothing after it runs.
- **The first answer wins.** The Mac shows its usual dialog at the same time: answer on either device and the other one moves on.
  Background agents, which can't show a dialog on the Mac, wait for the phone.

**Read what Claude wrote**

- **The conversation's files**: documents Claude wrote, edited or pointed you to, and the files most recently changed in the project.
  Any path in the conversation opens with a tap.
- **A viewer made for the phone**:
  - Markdown with tables, task lists, footnotes, math, collapsible sections and a table of contents
  - PDFs as pages the Mac draws, with pinch to zoom
  - pictures, and CSV files as tables
  - Word and RTF files as text, and code as is
  - Office files and HTML pages shown by iOS itself, with HTML scripts turned off
  - *Share…* to send a file to another app

  An open file updates when it changes on the Mac.
- **Feedback on a document**: quote a passage, add your comments, and send them to the session.

## How it works

```mermaid
flowchart LR
    subgraph mac["Your Mac"]
        cc["Claude Code<br/>terminal · VS Code"]
        hooks["hooks<br/>hook.sh · decide.sh · wake.sh"]
        server["server.py<br/>hooks on 127.0.0.1:8788<br/>app on 127.0.0.1:8787"]
        state[("session list,<br/>transcripts, files")]
        cc <--> hooks <--> server
        state -.-> server
    end
    ts{{"Tailscale Serve<br/>HTTPS, your devices only"}}
    apns["Apple Push service"]
    phone["iPhone<br/>Home Screen app"]
    server <--> ts <--> phone
    server -- "Web Push, encrypted" --> apns --> phone
```

- **hook.sh** passes each session event (start, prompt, tool use, notification, stop, …) to the server and returns at once. It never
  blocks Claude.
- **decide.sh** runs on permission requests, questions and plan approvals. When a phone is set up, the server holds the request until
  you answer, for up to 12 hours. Claude Code shows its own dialog at the same time and takes whichever answer comes first. If no phone
  is set up, or the server is down, it returns nothing at once and Claude Code carries on as usual.
- **wake.sh** waits in the background after each turn (an `asyncRewake` Stop hook) for a message you send from the phone. When one
  comes, it exits with code 2 and the message, and Claude Code starts a new turn with it.
- **server.py** runs as a login service. It combines the hook events with Claude Code's own session list (`~/.claude/sessions`),
  decides when to notify you, and serves the app and its API on 127.0.0.1. Hook events arrive on a second port, which is never exposed.
- **control.py** handles answering: pairing, passkeys (WebAuthn), one-time challenges and the audit log. **files.py** decides which
  files the phone may open and prepares them. **pdfpage.js** draws PDF pages with the Mac's PDFKit. **agents.py** reads a session's
  agents and background commands.
- **statusline.sh** is Claude Code's status line (`model · context · 5-hour · weekly`). It also saves the plan limits that Claude Code
  hands it, for the app.
- **web/** is the iPhone app: HTML, CSS and JavaScript with no framework, a service worker for notifications, and **markdown.js**, a
  Markdown renderer written for this app. It builds the page itself and never parses HTML, so nothing in a file can run code or load
  anything from the web.

<details>
<summary><b>Under the hood: how an answer from the phone reaches Claude</b></summary>

<br>

This was checked with Claude Code 2.1.332.

**Permission requests.** Claude Code runs the PermissionRequest hook alongside its own dialog. In VS Code it sends the dialog to the
extension and races the two; in the terminal it shows the dialog while the hook runs. It takes the first answer and drops the slower
one, and it doesn't stop the hook when the dialog wins. When you answer on the Mac, the server sees the result: the tool runs, the turn
ends, or the answer appears in the conversation. Then it lets the hook go with nothing.

**Answers.** The hook's reply allows or denies. Questions are answered with `updatedInput.answers`, and a plan approval echoes the plan
in `updatedInput`. `"continue": false` stops a session.

**Messages.** wake.sh exits with code 2 (`asyncRewake`), which starts a turn with your message. Claude treats text inside hook or tool
output as possibly not from you. It declined messages passed as PostToolUse `additionalContext`, as a Stop hook's
`"decision": "block"` reason, or as the message of a denial. So messages, including a note added to *Deny*, only ever arrive as a new
turn, which Claude follows. This was checked with Haiku 5.5 and Opus 5.5.

**What the Mac shows.** Claude Code and VS Code show such a turn as a one-line "Message from your phone". hook.sh adds the words under
it, as `UserPromptSubmit says: <your message>`. That line is shown to you only, not to Claude.

</details>

## Requirements

| | |
| :--- | :--- |
| **Mac** | macOS 15 Sequoia or later. Claude Watch uses the `curl` and `jq` that come with macOS, launchd and PDFKit. |
| **Python** | 3.11 or later, for example `brew install python` |
| **Claude Code** | A recent version, in the terminal or VS Code. Checked with 2.1.332. |
| **Tailscale** | On the Mac and the iPhone, signed in to the same tailnet, with [MagicDNS and HTTPS certificates](https://tailscale.com/kb/1153/enabling-https) turned on |
| **iPhone** | iOS 16.4 or later, for notifications from Home Screen apps. Face ID or Touch ID to answer. |
| **tmux** | Optional, to refresh the plan-usage reading: `brew install tmux` |

## Setup

This takes about ten minutes. Steps 1 to 5 run on the Mac.

### 1. Get Claude Watch

```sh
git clone https://github.com/deb-official/claude-watch.git ~/claude-watch
cd ~/claude-watch
```

Claude Watch has to live in `~/claude-watch`, because the hooks and the status line point there.

### 2. Install its Python packages

```sh
python3 --version            # must be 3.11 or later
python3 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r requirements.lock.txt
```

Every package is pinned with its sha256, so you get exactly the versions that CI tests.

### 3. Start the server

```sh
./ctl.sh install
./ctl.sh status              # the service's state, and the sessions it sees
```

This installs a login service (`local.claude-watch`) that starts the server now and again at every login. On its first start, the
server makes its Web Push key in `data/`. That folder holds everything private to Claude Watch, and only your user can read it.

### 4. Connect Claude Code

```sh
./ctl.sh hooks
```

This adds Claude Watch's hooks ([hooks.json](hooks.json)) and its status line to `~/.claude/settings.json`, after keeping a copy of
the file. Your other settings and hooks stay as they are, and so does your own status line if you have one. Running it again changes
nothing. Claude Code sessions report to Claude Watch from their next start, so restart any that are running.

### 5. Share the app with your iPhone

```sh
./ctl.sh phone
```

This runs [`tailscale serve`](https://tailscale.com/kb/1312/serve), which serves the app at `https://<your-mac>.<your-tailnet>.ts.net`
to the devices on your tailnet, with a real HTTPS certificate. It is never on the public internet. If Tailscale says HTTPS or Serve
isn't enabled yet, open the link it prints, turn it on, and run the command again.

### 6. Add the app to the iPhone's Home Screen

1. With Tailscale connected on the iPhone, open the address from step 5 in **Safari**.
2. Tap **Share**, then **Add to Home Screen**, then **Add**.
3. Open **Claude Watch** from the Home Screen. Notifications work only there, not in a Safari tab.
4. Tap **Turn on notifications** and allow them. **Send a test** checks the whole path.

From now on, the phone shows your sessions and gets notified. To answer from it as well, do step 7.

### 7. Let the iPhone answer (optional)

```sh
./ctl.sh pair
```

This prints a 6-digit code that works once, for 10 minutes. In the app, scroll to **Answer from this iPhone**, tap **Set up**, enter
the code, and confirm with Face ID. That creates a passkey for the app's address. The Mac keeps only its public key, and every answer
from the phone is signed with it after Face ID.

### 8. Try it

Start a Claude Code session and ask for something that needs your permission, such as *"create a file named hello.txt"*. Lock the Mac.
About 10 seconds later, the phone gets a notification. Tap it, then tap **Allow**.

## Everyday use

| Command | What it does |
| :--- | :--- |
| `./ctl.sh status` | The sessions as the server sees them |
| `./ctl.sh logs` | Follow the server log |
| `./ctl.sh restart` | Restart the server, after an update or a change to `server.py` |
| `./ctl.sh install` | Install and start the login service |
| `./ctl.sh hooks` | Add the hooks and status line to Claude Code's settings (safe to run again) |
| `./ctl.sh phone` | Share the app with your devices over Tailscale (HTTPS) |
| `./ctl.sh pair` | A one-time code to set up a phone to answer |
| `./ctl.sh control` | Whether answering is on, the phones set up, and recent actions; `control on` or `control off` |
| `./ctl.sh unpair` | Remove every phone's passkey, so phones can only watch |
| `./ctl.sh uninstall` | Remove the service, the Tailscale share, and the hooks and status line |

<details>
<summary><b>Answering from the phone</b></summary>

<br>

- **When it applies:** always, whether or not the Mac is locked. A request (permission, question or plan) shows on the phone and in the
  Mac's usual dialog at the same time, and the first answer counts. Answer on the phone and the Mac's dialog closes. Answer on the Mac
  and the phone's card goes away.
- **Where it applies:** interactive sessions in VS Code or the terminal, never scripts or `claude -p`. Input forms of MCP servers
  (elicitations) are answered on the Mac only.
- **Messages:** you can message any session that has finished a turn since `wake.sh` was installed. An idle or finished session starts
  again right away. A working one shows your message under its spinner, where you can cancel it, and starts its next turn with it.
- **Not possible:** changing a session's model or effort. A running session takes those only from the window it runs in.
- **Every action needs Face ID.** The phone signs a one-time challenge with its passkey, and the Mac checks the signature before it does
  anything. Every action is written to `data/control.log`.
- **To turn it off,** run `./ctl.sh control off` (phones can only watch again), or `./ctl.sh unpair` to remove every phone's passkey.

</details>

<details>
<summary><b>Files and agents</b></summary>

<br>

- **Files**, the page icon at the top of a conversation, lists the documents Claude wrote, edited or pointed you to in that conversation,
  and the documents most recently changed in the session's folder. On request it also shows code and files that Claude only read.
- **What the phone can open:** files in the session's folder (when that folder is inside your home folder but isn't the home folder
  itself), files that the conversation or its agents used or mentioned, and files that an opened Markdown file links to or shows. It
  can never open:
  - hidden files or folders, except `.claude` Markdown (plans, memory) and `.github`
  - `~/Library`, or Claude Watch's own `data/`
  - files whose names suggest keys or passwords (`credential`, `secret`, `password`, `id_rsa`, …; the rule is `SECRET_NAME` in
    [files.py](files.py))
- **Agents**, the branching icon, whose badge counts what is running, lists every agent the session started and the background
  commands it ran. Claude Code doesn't log when a background command ends, so the Mac checks whether the command's output file is still
  open (`lsof`). It also uses the list of running work that Claude Code reports at the end of each turn.

</details>

## Configuration

**When it notifies you.** The timings are at the top of [server.py](server.py). Run `./ctl.sh restart` after changing them.

| Setting | Default | Meaning |
| :--- | ---: | :--- |
| `LOCKED_AFTER` | 10 s | The Mac is locked: notify once a request is this old |
| `UNSEEN_AFTER` | 45 s | Nobody has touched the Mac since the request: notify at this age |
| `NAG_AFTER` | 3 min | Notify anyway once a request has waited this long |
| `PUSH_FINISHED` | on | Also notify when a session finishes while you are away… |
| `FINISHED_UNSEEN_AFTER` | 90 s | …once nobody has touched the Mac for this long since it finished |

**Environment.** Set these in the `EnvironmentVariables` of [launchd.plist](launchd.plist), then run `./ctl.sh install` again.

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `CW_USAGE_REFRESH` | `1` | `0`: never start Claude Code in the background to refresh the plan-usage reading |
| `CW_VAPID_SUB` | `mailto:claude-watch@example.com` | The contact that push services see with each notification |
| `CW_APP_PORT`, `CW_HOOK_PORT` | `8787`, `8788` | The two ports. The hook scripts and `ctl.sh` expect the defaults; the tests and the demo use others. |

**Plan usage.** The app reads plan usage from two places. One is the live limits that Claude Code hands the status line in terminal
sessions. The other is Claude Code's saved `/usage` reading in `~/.claude.json`. When the phone is looking and that reading is more
than 5 minutes old, or you tap refresh, the server starts Claude Code in a hidden tmux session for a few seconds. It opens `/usage`, so
that Claude Code saves a fresh reading, and closes it. No message is sent and no tokens are used.

## Security

Claude Watch can act on your sessions, so it is built to be safe even on a network you share with your own devices. The details,
and how to report a problem, are in [SECURITY.md](SECURITY.md).

- **Reachable only from your devices.** Both servers listen on 127.0.0.1. The phone reaches the app only through Tailscale Serve, over
  HTTPS. The hook port is never exposed.
- **No DNS rebinding.** Both servers check the `Host` of every request. Only `127.0.0.1` and `localhost` are allowed, plus your
  `*.ts.net` name on the app port. So a web page open on the Mac can't reach them by pointing a name of its own at 127.0.0.1.
- **No cross-site requests.** Every request that changes something must be JSON and must come from the app's own origin. The hook
  port refuses web pages altogether.
- **A strict Content Security Policy.** Only the app's own scripts run. HTML files are shown in a sandbox with scripts off.
  Markdown is rendered without ever parsing HTML.
- **Answers need a passkey and Face ID.** Each action signs a one-time challenge that expires after 2 minutes, and the Mac checks the
  signature (WebAuthn) before it acts. Setting up a phone takes a one-time code from the Mac: it lasts 10 minutes and allows 5 tries.
  The Mac keeps only public keys, and every action is written to an audit log.
- **Encrypted notifications.** Pushes are signed (VAPID) and encrypted end to end (RFC 8291).
- **Private state stays private.** Keys, passkeys, subscriptions and logs stay in `data/`, readable only by you, and are never
  committed. A CI check enforces this.

The HTTP tests ([tests/test_http.py](tests/test_http.py)) start both servers and check these rules from the outside.

## Troubleshooting

<details>
<summary><b>The phone can't connect, or shows no sessions</b></summary>

<br>

Check that Tailscale is connected on both devices, in the same tailnet. On the Mac, `./ctl.sh status` should list your sessions, and
`tailscale serve status` should show the app's address. A session started before `./ctl.sh hooks` reports nothing until you restart
it. Scripts and `claude -p` are never shown.

</details>

<details>
<summary><b>No notifications</b></summary>

<br>

- Open the app from the Home Screen, not from Safari.
- Check *Settings → Notifications → Claude Watch* on the iPhone, and any Focus that is on.
- Tap **Send a test**. If the test arrives, everything works: Claude Watch only notifies when you are away from the Mac (see
  [Configuration](#configuration)).
- Look at `./ctl.sh logs` for push errors.

</details>

<details>
<summary><b><code>./ctl.sh pair</code> can't read the Mac's Tailscale name, or the code is refused</b></summary>

<br>

Tailscale must be running and signed in on the Mac. A code works once, for 10 minutes, and allows 5 tries. Run `./ctl.sh pair` again
for a new one.

</details>

<details>
<summary><b>No plan usage</b></summary>

<br>

Terminal sessions provide it through the status line. Otherwise the server refreshes Claude Code's `/usage` reading, which needs tmux
(`brew install tmux`). If you'd rather it never did that, set `CW_USAGE_REFRESH=0`.

</details>

## Updating and removing

**Update:**

```sh
cd ~/claude-watch
git pull
.venv/bin/pip install --require-hashes --only-binary :all: -r requirements.lock.txt
./ctl.sh hooks               # brings in any change to the hooks
./ctl.sh restart
```

**Remove completely:**

```sh
cd ~/claude-watch
./ctl.sh uninstall           # the service, the Tailscale share, the hooks and the status line
rm -rf ~/claude-watch
```

`./ctl.sh uninstall` keeps a copy of your settings file before it changes it. To finish, delete the app from the iPhone's Home Screen,
and delete its passkey in the iPhone's Passwords app.

## Development

```sh
source .venv/bin/activate
pip install --require-hashes --only-binary :all: -r requirements.test.txt -r requirements.dev.txt
npm ci                       # ESLint, for the app's JavaScript (Node.js 22 or later)
python -m pytest             # unit and HTTP tests, about 10 seconds
pre-commit run --all-files   # every check that CI runs (and brew install actionlint)
python scripts/demo.py       # the real server with four made-up sessions, at http://127.0.0.1:9787
```

Every push and pull request runs these checks:

- **[CI](.github/workflows/ci.yml)**:
  - lint with ruff, ESLint and shellcheck
  - checks of the workflows themselves with actionlint and [zizmor](https://github.com/zizmorcore/zizmor)
  - a hygiene check for secrets, tailnet names and private files
  - the tests on macOS with Python 3.11 to 3.14, with coverage
  - the demo, run and checked end to end
- **[CodeQL](.github/workflows/codeql.yml)**: analysis of the Python, the JavaScript and the workflows.
- **[OpenSSF Scorecard](.github/workflows/scorecard.yml)**: a review of the repository's security practices.

Actions are pinned to commit SHAs, Python packages are pinned with hashes, and every workflow token is read-only unless a job needs
more. [CONTRIBUTING.md](CONTRIBUTING.md) has the details.

<details>
<summary><b>Project layout</b></summary>

<br>

```text
server.py          the server: hook events → session state, the app's API, notifications
control.py         answering from the phone: pairing, passkeys (WebAuthn), challenges, audit log
files.py           which files the phone may open, and preparing them for it
agents.py          a session's agents and background commands
pdfpage.js         draws PDF pages with the Mac's PDFKit (JavaScript for Automation)
hook.sh            Claude Code hooks: every event…
decide.sh          …permission requests, questions and plans…
wake.sh            …and messages from the phone
statusline.sh      Claude Code's status line, which also saves the plan limits
hooks.json         the hooks, as ./ctl.sh hooks adds them to Claude Code's settings
ctl.sh             install, hooks, pair, logs, uninstall, …
launchd.plist      the login service
web/               the iPhone app: HTML, CSS, JavaScript, a service worker; no framework, no build step
tests/             unit tests, and HTTP tests against the running servers
scripts/           the demo, the screenshots, the settings helper, the icons, and CI's own checks
```

</details>

## Limitations

- **macOS only.** The server relies on launchd, PDFKit and `ioreg` (to tell whether you're at the Mac).
- **Interactive sessions only**, in the terminal or VS Code. Scripts and `claude -p` are not shown.
- **Claude Code's interface can change.** Claude Watch reads Claude Code's hook events and its files under `~/.claude` (the session
  list and transcripts). A future version of Claude Code could change them. It was checked with 2.1.332.

## License

[Apache-2.0](LICENSE). Claude Watch is an independent project, not made, endorsed or supported by Anthropic. Claude and Claude Code are
trademarks of Anthropic, PBC. If you use Claude Code through an organization, check that its policies allow a tool like this before you
connect it.
