#!/usr/bin/env python3
"""Adds Claude Watch's hooks (hooks.json) and status line to Claude Code's user settings, or takes them out again.

Usage: python scripts/claude_settings.py add | remove  [--settings PATH]     (standard library only; `./ctl.sh hooks` runs `add`)

`add` first takes out whatever an earlier `add` put in, so running it again changes nothing, and after an update it brings in
the hooks of the new hooks.json. Every other setting, and every hook that isn't Claude Watch's, stays as it was. The status
line is set only when there is none yet: a status line of your own is kept, and the phone then reads plan usage from Claude
Code's /usage alone. Before it changes the file, it keeps a copy next to it (settings.json.bak-claude-watch-<date>-<time>).
"""

from __future__ import annotations  # `uninstall` may run this with macOS's own Python 3.9

import argparse
import copy
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOKS_FILE = ROOT / "hooks.json"
SETTINGS = Path.home() / ".claude" / "settings.json"
INSTALL_DIR = Path.home() / "claude-watch"  # hooks.json and statusline.sh name this folder
MARK = "/claude-watch/"  # every command of Claude Watch runs a script in it
STATUS_LINE = {"type": "command", "command": "$HOME/claude-watch/statusline.sh"}


def ours(entry) -> bool:
    return isinstance(entry, dict) and MARK in str(entry.get("command", ""))


def without_ours(settings: dict) -> dict:
    """A copy of `settings` without any hook or status line of Claude Watch."""
    out = copy.deepcopy(settings)
    hooks = out.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks):
            if not isinstance(hooks[event], list):
                continue
            kept = []
            for group in hooks[event]:
                entries = group.get("hooks") if isinstance(group, dict) else None
                if not isinstance(entries, list) or not any(ours(h) for h in entries):
                    kept.append(group)
                elif rest := [h for h in entries if not ours(h)]:
                    kept.append({**group, "hooks": rest})
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not hooks:
            del out["hooks"]
    if ours(out.get("statusLine")):
        del out["statusLine"]
    return out


def with_ours(settings: dict, claude_watch: dict) -> dict:
    """A copy of `settings` with Claude Watch's hooks after any others, and its status line if there is none."""
    out = without_ours(settings)
    hooks = out.setdefault("hooks", {})
    for event, groups in claude_watch["hooks"].items():
        hooks.setdefault(event, []).extend(copy.deepcopy(groups))
    out.setdefault("statusLine", dict(STATUS_LINE))
    return out


def shown(path: Path) -> str:
    home = str(Path.home())
    return "~" + str(path)[len(home) :] if str(path).startswith(home + os.sep) else str(path)


def load(path: Path) -> dict:
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    settings = json.loads(text) if text.strip() else {}
    if not isinstance(settings, dict):
        raise ValueError("it holds no JSON object")
    return settings


def save(path: Path, settings: dict) -> Path | None:
    """Writes `settings` to `path` in one step, after keeping a copy of the old file. Returns the copy's path."""
    path = path.resolve()  # a settings file that links to a dotfiles folder stays a link
    path.parent.mkdir(parents=True, exist_ok=True)
    backup, mode = None, 0o600
    if path.exists():
        mode = path.stat().st_mode & 0o777
        stamp, n = time.strftime("%Y%m%d-%H%M%S"), 1
        backup = path.with_name(f"{path.name}.bak-claude-watch-{stamp}")
        while backup.exists():
            n += 1
            backup = path.with_name(f"{path.name}.bak-claude-watch-{stamp}-{n}")
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return backup


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Add Claude Watch's hooks and status line to Claude Code's settings, or remove them")
    ap.add_argument("action", choices=["add", "remove"])
    ap.add_argument("--settings", type=Path, default=SETTINGS, help="the settings file (default: ~/.claude/settings.json)")
    args = ap.parse_args(argv)
    path, adding = args.settings.expanduser(), args.action == "add"
    if adding and INSTALL_DIR.resolve() != ROOT:
        print(f"Claude Watch's hooks run the scripts in ~/claude-watch, but this copy is in {shown(ROOT)}. "
              "Move it there first.", file=sys.stderr)
        return 1
    try:
        before = load(path)
        after = with_ours(before, json.loads(HOOKS_FILE.read_text())) if adding else without_ours(before)
    except (OSError, ValueError) as e:
        print(f"Couldn't read {shown(path)} ({e}). Nothing was changed.", file=sys.stderr)
        return 1
    if after == before:
        print(f"{shown(path)} is already set up." if adding else f"{shown(path)} has nothing of Claude Watch's.")
        return 0
    backup = save(path, after)
    if adding:
        events = len(json.loads(HOOKS_FILE.read_text())["hooks"])
        line = "and its status line " if ours(after.get("statusLine")) else ""
        print(f"Added Claude Watch's hooks ({events} events) {line}to {shown(path)}.")
        if not line:
            print("Your own status line is kept: the phone reads plan usage from Claude Code's /usage alone.")
        print("New Claude Code sessions use them; restart a running session to include it.")
    else:
        print(f"Removed Claude Watch's hooks and status line from {shown(path)}.")
    if backup:
        print(f"The file as it was: {shown(backup)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
