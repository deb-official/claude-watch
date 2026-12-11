# Changelog

## 1.0.0 (2026-12-11)

The first public version.

- **Watch.** A live list of the Mac's Claude Code sessions, in the terminal or VS Code. It includes their conversations, agents,
  background commands and plan usage, in an iPhone Home Screen app served over Tailscale.
- **Notifications.** Web Push, encrypted end to end, when a session needs you or finishes while you are away. The timing depends on
  whether you are at the Mac.
- **Answer.** With a passkey and Face ID, you can allow or deny, answer questions, approve plans, and message and stop sessions. The
  Mac's own dialog works at the same time, and the first answer wins.
- **Read.** A viewer for the files a conversation wrote or used: Markdown with tables and math, PDFs drawn by the Mac, pictures, CSV,
  Office and HTML files. You can also send feedback on a document to its session.
- **Setup.** `./ctl.sh hooks` adds the hooks and status line to Claude Code's settings and keeps a copy of the old file.
  `./ctl.sh uninstall` takes them out again.
- **Quality.**
  - Unit tests and HTTP tests of the security rules, on macOS with Python 3.11 to 3.14.
  - A demo with made-up sessions, which also makes the README's screenshots.
  - CI with lint, workflow checks and a hygiene check.
  - CodeQL, OpenSSF Scorecard, hash-pinned packages and SHA-pinned actions.
