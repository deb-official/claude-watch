#!/usr/bin/env python3
"""What must never be committed here: Claude Watch's own state (keys, passkeys, push subscriptions, logs), secrets,
large files, and names or addresses of the machines it runs on.

It reads every tracked file and prints file names and line numbers, never the matching text.

Usage: python scripts/ci/check_hygiene.py            (standard library only; reads `git ls-files`)
"""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIB = 1 << 20
MAX_SIZE = 2 * MIB  # the screenshots are about 1 MiB each
BINARY = (".png",)

FORBIDDEN_PATHS = [
    (re.compile(r"^data/"), "Claude Watch's private state (keys, passkeys, subscriptions, logs)"),
    (re.compile(r"^refresher/"), "the usage refresher's working folder"),
    (re.compile(r"(^|/)(\.venv|node_modules)/"), "an installed environment"),
    (re.compile(r"(^|/)[^/]*\.local(\.[^/]*)?$"), "a private local file"),
    (re.compile(r"(^|/)\.env(\.[^/]*)?$"), "an environment file"),
    (re.compile(r"\.(pem|key|p8|p12|pfx|cer|crt|mobileprovision)$"), "a key or certificate"),
]
FORBIDDEN_TEXT = [
    (re.compile("-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?" + "-----"), "a private key"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub" r"_pat_[A-Za-z0-9_]{60,}"), "a GitHub token"),
    (re.compile(r"\bsk-(?:ant|proj)-[A-Za-z0-9_-]{20,}"), "an API key"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "an AWS access key id"),
    (re.compile(r"\btskey-[a-z]+-[A-Za-z0-9-]{10,}"), "a Tailscale key"),
    (re.compile(r"/(?:Users|home)/(?!(?:runner|me)\b)[A-Za-z][\w.-]*"), "a personal home folder"),
    # a machine's MagicDNS name is <machine>.<tailnet>.ts.net; the docs and tests use mac.example.ts.net
    (re.compile(r"\b[a-z0-9-]+\.(?!example\b)[a-z0-9-]+\.ts\.net\b", re.I), "a tailnet name"),
    (re.compile(r"\btail[0-9a-f]{4,}\b"), "a tailnet id"),
    (re.compile(r"\b100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}\b"), "a Tailscale address"),
    (re.compile(r"\bfd7a:115c:a1e0:", re.I), "a Tailscale address"),
    (
        re.compile(
            r"web\.push\.apple\.com/[\w-]{20,}|fcm\.googleapis\.com/fcm/send/[\w:-]{20,}"
            r"|updates\.push\.services\.mozilla\.com/wpush/[\w/-]{20,}"
        ),
        "a push subscription",
    ),
    (
        re.compile(
            r"\b[\w.+-]+@(?!(?:users\.noreply\.github\.com|example\.(?:com|org|net))\b)[a-z][\w-]*(?:\.[a-z][\w-]*)*"
            r"\.(?:com|edu|org|net|io|dev|me)\b"
        ),
        "an e-mail address",
    ),
]


def tracked() -> list[str]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout
    return sorted(p for p in out.split("\0") if p)


def problems(path: str) -> list[tuple[int | None, str]]:
    found = [(None, f"{what} must not be committed") for pattern, what in FORBIDDEN_PATHS if pattern.search(path)]
    full = ROOT / path
    if full.is_symlink() or not full.is_file():
        return [*found, (None, "not a regular file")]
    data = full.read_bytes()
    if len(data) > MAX_SIZE:
        found.append((None, f"{len(data) / MIB:.1f} MiB is over the limit of {MAX_SIZE / MIB:.0f} MiB"))
    if path.endswith(BINARY):
        return found
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return [*found, (None, "neither text nor a picture")]
    return found + [
        (text.count("\n", 0, m.start()) + 1, what) for pattern, what in FORBIDDEN_TEXT for m in pattern.finditer(text)
    ]


def main() -> int:
    files, bad = tracked(), 0
    for path in files:
        for line, what in problems(path):
            bad += 1
            if os.environ.get("GITHUB_ACTIONS") == "true":
                print(f"::error file={path}{f',line={line}' if line else ''},title=Repository hygiene::{path}: {what}")
            else:
                print(f"{path}{f':{line}' if line else ''}: {what}")
    print(f"hygiene: {bad} problem(s) in {len(files)} tracked files")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
