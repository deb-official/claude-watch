# Security policy

## Reporting a vulnerability

Please report security problems privately, through GitHub's private vulnerability reporting: the repository's **Security** tab, then
**Report a vulnerability** (https://github.com/deb-official/claude-watch/security/advisories/new). Please don't open a public issue.
Reports are acknowledged within a week where possible.

A useful report names what an attacker needs, for example a web page open on the Mac or a device on the tailnet, and what they get.

The code on `main` and the latest release are in scope.

## What Claude Watch protects

Claude Watch can act on your Claude Code sessions: it can allow or deny tools, answer questions, approve plans, send messages and stop
sessions. It also shows their conversations and some of the files they work with. The design below keeps the first power behind a
passkey and Face ID, and keeps the second inside your own devices.

| Who | What they can do |
| :--- | :--- |
| **A web page open on the Mac**, in any browser | Nothing. Both servers refuse any request that isn't addressed to `127.0.0.1`, `localhost` or `::1`, which defeats DNS rebinding. The app server also accepts names under `ts.net`, which only Tailscale hands out. A request that changes something must be JSON. A browser has to ask before sending that cross-site, and the server never says yes. If the request carries an `Origin`, it must be the app's own. The hook port refuses every request a browser makes (one with an `Origin` or `Sec-Fetch-*` header), even a plain-text POST that needs no preflight. |
| **Anyone on the internet** | Nothing. Both servers listen on 127.0.0.1 only, and the app is shared through Tailscale Serve, never Funnel. |
| **A device on your tailnet** | It can **watch**: the session list, conversations, and the files the policy below allows. It can't **act**: every action needs a passkey made on a phone you set up with a code that only the Mac shows. Keep the tailnet to your own devices, or limit who can reach the Mac with Tailscale's access controls. |
| **Someone holding your unlocked iPhone** | The same as a device on your tailnet. Each action still needs Face ID (user verification is required). |
| **A file in one of your projects** | It is shown, never run. Markdown is rendered without parsing HTML. HTML, SVG and text files are served with `sandbox` and a policy that loads nothing. The app's own pages run only the app's own scripts (`script-src 'self'`, `frame-ancestors 'none'`). |
| **The push service, or the network** | Nothing readable. Notifications are signed (VAPID, RFC 8292) and encrypted end to end (RFC 8291), and traffic to the app is HTTPS inside Tailscale's WireGuard tunnel. |
| **A program running as you on the Mac** | Out of scope: it can already read `~/.claude` and drive Claude Code itself. |

## How it is built

- **Two servers, both on 127.0.0.1.** The app (port 8787) is shared with your devices by `tailscale serve`. The hook port (8788)
  takes Claude Code's hook events and gives out pairing codes. It is never shared, and it ignores events whose session or agent
  ids could reach outside their folders.
- **Answering needs a passkey and Face ID** ([control.py](control.py)):
  - A phone is set up with WebAuthn, which needs a 6-digit code from `./ctl.sh pair`. The code works once, for 10 minutes, and
    allows 5 tries.
  - Each action fetches a one-time challenge that expires after 2 minutes. The phone signs it with its passkey after Face ID, and the
    Mac checks the signature against the public key it stored.
  - Every action is written to `data/control.log`.
  - `./ctl.sh control off` turns answering off, and `./ctl.sh unpair` removes every passkey.
- **When anything fails, the Mac's own dialog wins.** If the server is down, or no phone is set up, the hooks return nothing at once,
  and Claude Code asks on the Mac as usual. Nothing is ever allowed by default.
- **The phone opens only the files the policy allows** ([files.py](files.py)):
  - It can open files in the session's folder (inside your home folder, but not the home folder itself), files the conversation used
    or mentioned, and files that an opened Markdown file links to.
  - It never opens hidden files and folders (except `.claude` Markdown and `.github`), `~/Library`, Claude Watch's own `data/`, or
    files whose names suggest keys or passwords.
- **Only listed files are served.** The app's static files come from a fixed list, so no other path is ever read.
- **Private state stays on the Mac.** The VAPID key, passkeys, push subscriptions and logs are in `data/`. The folder can be opened
  only by you (0700), and the files can be read only by you (0600). The folder is ignored by git, and a CI check fails if anything
  like it is ever committed.
- **Plan usage.** To refresh the plan-usage reading, the server may start Claude Code for a few seconds in a hidden tmux session,
  open `/usage`, and close it. It sends no prompt. Set `CW_USAGE_REFRESH=0` to turn this off.

[tests/test_http.py](tests/test_http.py) starts both servers and checks these rules from the outside. It covers the Host and Origin
checks, the static file list, path traversal, pairing codes and the passkey gate.

## Supply chain

- Python packages are installed from hash-pinned files, as wheels only.
- GitHub Actions are pinned to commit SHAs. Dependabot keeps them current, and zizmor and actionlint check the workflows.
- Every workflow starts with no permissions, and each job asks only for what it needs.
- CodeQL analyzes the code on every change, and OpenSSF Scorecard reviews the repository's practices every week.
