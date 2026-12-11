# Contributing

Bug reports, ideas and pull requests are welcome. For a security problem, please follow [SECURITY.md](SECURITY.md) instead of opening an
issue.

## Set-up

You need a Mac with Python 3.11 or later and, for ESLint, Node.js 22 or later.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install --require-hashes --only-binary :all: -r requirements.lock.txt -r requirements.test.txt -r requirements.dev.txt
npm ci                        # ESLint, from package-lock.json
brew install actionlint       # the one checker that isn't a Python package
pre-commit install            # the repository's checks, on every commit
```

## Checks

```bash
python -m pytest              # about 10 seconds; add --cov for coverage
pre-commit run --all-files    # what CI's Checks job runs
python scripts/demo.py        # the real server with four made-up sessions, at http://127.0.0.1:9787
python scripts/demo.py --check
```

- **The tests don't need your setup.** They don't need Claude Code, Tailscale or a phone. `tests/test_server.py` drives the session
  logic with made-up hook events, and runs without pytest too (`python tests/test_server.py`). `tests/test_http.py` starts both
  servers on free ports and checks them from the outside. `tests/test_settings.py` covers `./ctl.sh hooks`.
- **The demo** runs the real `server.py` from a temporary copy, with a made-up home folder, four sessions and a passkey. It never
  touches your own `data/` or `~/.claude`. In a desktop browser, use the developer tools' device mode to see it at phone width.
- **The screenshots** in the README come from `python scripts/screenshots.py` (it needs Google Chrome). Make them again when the app's
  look changes.

## Conventions

- The server uses the standard library, plus the four packages in `pyproject.toml`. The app uses plain JavaScript with no framework and
  no build step. Please keep it that way.
- Anything that widens what the phone can see or do needs a test in `tests/test_http.py` and a line in [SECURITY.md](SECURITY.md).
- Python packages are moved by `scripts/ci/lock_requirements.sh` (it needs `pip install uv==0.13.13`), never by hand: it rewrites all
  three hash-pinned files together.
- Never commit anything from `data/`, a tailnet name, or a path of your own machine. The hygiene check (`scripts/ci/check_hygiene.py`)
  fails if you do.

## Where things are

| | |
| :--- | :--- |
| `server.py` | the server: hook events, session state, notifications, the app's API |
| `control.py` | answering from the phone: pairing, passkeys, challenges, audit log |
| `files.py`, `pdfpage.js` | what the phone may open, and how it is prepared |
| `agents.py` | a session's agents and background commands |
| `*.sh`, `hooks.json` | Claude Code's hooks and status line, and `ctl.sh` |
| `web/` | the iPhone app |
| `tests/` | the tests |
| `scripts/` | the demo, screenshots, the settings helper, the icons, and CI's checks (`scripts/ci/`) |
