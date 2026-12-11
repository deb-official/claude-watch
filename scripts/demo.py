#!/usr/bin/env python3
"""Claude Watch on made-up sessions: the phone app without Claude Code, an iPhone or Tailscale.

Usage: python scripts/demo.py [--port 9787] [--check]

It runs the real server.py on a pretend home folder with four Claude Code sessions: one waiting for
your permission (with Allow and Deny, as on a phone that is set up to answer), one working with an
agent in the background, one that finished on a question, and one idle. Open the address it prints at
phone width (your browser's device mode). Ctrl-C stops it.

Everything lives in a temporary folder that is removed afterwards: a copy of the app with its own
data/, and the pretend home folder. Nothing outside it is read or written, no push is sent, Claude
Code is never started, and the buttons change nothing (Face ID can't be given in a desktop browser).

  --port N   the app's port; the hook port is the next one (default 9787; 0 picks free ports)
  --check    start, check that the app shows the four sessions as described, stop (CI's smoke test)

Needs the app's requirements (pip install -r requirements.lock.txt); made for macOS, like the app.
"""

import argparse
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP_FILES = ("server.py", "control.py", "files.py", "agents.py", "pdfpage.js")
PASSKEY = "demo-passkey"
# Runs first in the demo's copy of the app (web/theme.js): this browser plays a phone that is set up to
# answer, and ?theme=light|dark|auto picks the look.
THEME_SEED = """// Claude Watch demo (scripts/demo.py): this browser plays a phone that is set up to answer.
try {
  localStorage.setItem('cw-passkey', 'PASSKEY');
  var demoTheme = /[?&]theme=(light|dark|auto)\\b/.exec(location.search);
  if (demoTheme) {
    if (demoTheme[1] === 'auto') localStorage.removeItem('cw-theme');
    else localStorage.setItem('cw-theme', demoTheme[1]);
  }
} catch (e) { /* no storage */ }
""".replace("PASSKEY", PASSKEY)

WEBSHOP, API, PAPER, DOTFILES = (
    "5f0c8a1e-2b7d-4e39-9c61-7a3d2e8b4f10", "b81e4c27-9d3a-4f5b-8e12-6c0a7d9e3b54",
    "3c9a7e15-6f2b-4d80-a4e3-1b8c5d7f9e26", "e2d4b6a8-1c3f-4e57-9a0b-8d6f2c4e7a91")
AGENT_ID = "a3f9c2d1e7b4"
PUSH = "git push -u origin fix/checkout-rounding"
QUESTION = "Should I also export them as vector PDFs for the publisher?"

TOTAL_TS = """import { roundHalfEven } from "./money";

export interface Line {
  sku: string;
  qty: number;
  unitCents: number;
}

/** The amount to charge, in integer cents. */
export function cartTotal(lines: Line[], discountCents = 0): number {
  const cents = lines.reduce((sum, l) => sum + roundHalfEven(l.qty * l.unitCents), 0);
  return Math.max(0, cents - discountCents);
}
"""
TOTAL_TEST = """import { cartTotal } from "../src/cart/total";

test("three-for-two carts are not a cent off", () => {
  expect(cartTotal([{ sku: "tea", qty: 3, unitCents: 333 }], 333)).toBe(666);
});

test("no discount, many lines", () => {
  const lines = Array.from({ length: 10 }, (_, i) => ({ sku: `s${i}`, qty: 1, unitCents: 10 }));
  expect(cartTotal(lines)).toBe(100);
});
"""
NOTE_MD = r"""# Checkout rounding

Some carts were charged one cent too much. Line prices were added as floating-point numbers and
rounded once, at the end, so carts with a three-for-two discount could drift by a cent.

## What changed

| | Before | After |
|---|---|---|
| Money | float dollars | **integer cents** |
| Rounding | at the end | per line |
| 3-for-2 carts | up to 1¢ off | exact |

The total is now

$$\text{total} = \sum_i \operatorname{round}(q_i \cdot p_i) - d$$

where $q_i$ and $p_i$ are a line's quantity and unit price in cents, and $d$ is the discount.

```ts
export function cartTotal(
  lines: Line[],
  discountCents = 0,
): number {
  const cents = lines
    .map(lineCents)
    .reduce((a, b) => a + b, 0);
  return Math.max(0, cents - discountCents);
}
```

## Checklist

- [x] Reproduce with the cart from the support ticket
- [x] Keep money in integer cents from end to end
- [x] Two new tests for discounted carts
- [ ] Push `fix/checkout-rounding` and open a pull request
"""


def iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def free_ports(n):
    socks = [socket.socket() for _ in range(n)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


class Transcript:
    """A Claude Code transcript (.jsonl), as the server reads it."""

    def __init__(self, path, sid, cwd, model, effort=""):
        self.path, self.sid, self.cwd, self.model, self.effort = Path(path), sid, cwd, model, effort
        self.lines = []

    def _add(self, kind, message, t, **extra):
        n = len(self.lines) + 1
        self.lines.append({"type": kind, "uuid": f"{self.sid[:8]}-{n:04d}", "sessionId": self.sid, "cwd": self.cwd,
                           "timestamp": iso(t), "message": message, **extra})

    def user(self, text, t, **extra):
        self._add("user", {"role": "user", "content": text}, t, **extra)

    def say(self, t, text="", tools=(), ctx=40_000, out=300, **extra):
        """One reply of Claude's: some text, then tool calls given as (id, name, input)."""
        content = ([{"type": "text", "text": text}] if text else []) + [
            {"type": "tool_use", "id": tid, "name": name, "input": inp} for tid, name, inp in tools]
        usage = {"input_tokens": 6, "cache_creation_input_tokens": 900,
                 "cache_read_input_tokens": ctx - 906 - out, "output_tokens": out}
        msg_id = f"msg_{self.sid[:6]}{len(self.lines):03d}"
        self._add("assistant", {"role": "assistant", "id": msg_id, "model": self.model, "content": content,
                                "usage": usage}, t, **({"effort": self.effort} if self.effort else {}), **extra)

    def result(self, tid, text, t, **tool_use_result):
        self._add("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}, t,
                  **({"toolUseResult": tool_use_result} if tool_use_result else {}))

    def write(self, append=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a" if append else "w") as fh:
            fh.writelines(json.dumps(x) + "\n" for x in self.lines)
        self.lines = []


class Demo:
    """The app on made-up sessions, in a temporary folder; a context manager."""

    def __init__(self, port=9787, quiet=False):
        self.port, self.hook_port = (port, port + 1) if port else free_ports(2)
        self.quiet = quiet
        self.tmp = Path(tempfile.mkdtemp(prefix="claude-watch-demo-"))
        self.app, self.home = self.tmp / "app", self.tmp / "home"
        self.procs, self.holds = [], []
        self.server = None
        self.now = time.time()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        try:
            self._build_app()
            self._build_home()
            self._start_server()
            self._wait(lambda s: len(s["sessions"]) == 4, "the four sessions to appear")
            self._play_hooks()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        for conn in self.holds:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
        for p in [*self.procs, self.server]:
            if p and p.poll() is None:
                p.terminate()
                try:
                    p.wait(5)
                except subprocess.TimeoutExpired:
                    p.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- The app's copy, with its own data/ ----

    def _build_app(self):
        self.app.mkdir()
        for name in APP_FILES:
            shutil.copy2(REPO / name, self.app / name)
        shutil.copytree(REPO / "web", self.app / "web")
        theme = self.app / "web" / "theme.js"
        theme.write_text(THEME_SEED + theme.read_text())
        data = self.app / "data"
        data.mkdir(mode=0o700)
        (data / "control.json").write_text(json.dumps({"enabled": True, "rp_id": "localhost"}))
        (data / "passkeys.json").write_text(json.dumps([{"id": PASSKEY, "public_key": "", "sign_count": 0,
                                                          "name": "Demo iPhone", "created": "2026-12-01 09:00 EST"}]))

    # ---- The pretend home folder: projects, transcripts, Claude Code's session list ----

    def _project(self, name, files):
        root = self.home / "code" / name
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return str(root)

    def _transcript(self, sid, cwd, model, effort=""):
        return Transcript(self.home / ".claude" / "projects" / ("-" + cwd.strip("/").replace("/", "-")) / f"{sid}.jsonl",
                          sid, cwd, model, effort)

    def _register(self, sid, cwd, entrypoint, status, since):
        """A live entry in Claude Code's session list, kept alive by a placeholder process."""
        p = subprocess.Popen(["/bin/sleep", "86400"], start_new_session=True)
        self.procs.append(p)
        ms = lambda t: int(t * 1000)
        entry = {"pid": p.pid, "sessionId": sid, "cwd": cwd, "startedAt": ms(since - 600), "kind": "interactive",
                 "entrypoint": entrypoint, "status": status, "statusUpdatedAt": ms(since), "updatedAt": ms(since)}
        sessions = self.home / ".claude" / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / f"{p.pid}.json").write_text(json.dumps(entry))
        return p.pid

    def _build_home(self):
        t = self.now
        ago = lambda minutes: t - 60 * minutes

        # webshop (VS Code): fixed a bug, ran the tests, now asks to push
        shop = self._project("webshop", {"src/cart/total.ts": TOTAL_TS, "test/cart-total.test.ts": TOTAL_TEST,
                                         "docs/checkout-rounding.md": NOTE_MD,
                                         "README.md": "# webshop\n\nThe shop's storefront and checkout.\n"})
        tr = self._transcript(WEBSHOP, shop, "claude-opus-5-5", "high")
        tr.user("Some carts are charged one cent too much at checkout. Find out why, fix it, run the tests, "
                "then push a branch.", ago(9))
        tr.say(ago(8.8), "I'll start with how the cart total is computed.",
               [("toolu_w1", "Grep", {"pattern": "function cartTotal", "path": shop + "/src"})], ctx=61_000, out=120)
        tr.result("toolu_w1", "src/cart/total.ts:9", ago(8.7))
        tr.say(ago(8.6), tools=[("toolu_w2", "Read", {"file_path": shop + "/src/cart/total.ts"})], ctx=64_000, out=60)
        tr.result("toolu_w2", TOTAL_TS, ago(8.5))
        tr.say(ago(7.4), "Found it: line prices are added as floats and rounded once, at the end, so carts with a "
               "three-for-two discount drift by a cent. I'll keep money in integer cents throughout.",
               [("toolu_w3", "Edit", {"file_path": shop + "/src/cart/total.ts", "old_string": "price", "new_string": "cents"})],
               ctx=97_000, out=900)
        tr.result("toolu_w3", "The file was updated.", ago(7.3))
        tr.say(ago(6.1), tools=[("toolu_w4", "Write", {"file_path": shop + "/test/cart-total.test.ts", "content": TOTAL_TEST})],
               ctx=121_000, out=700)
        tr.result("toolu_w4", "File created.", ago(6.0))
        tr.say(ago(5.2), tools=[("toolu_w5", "Bash", {"command": "npm test", "description": "Run the test suite"})],
               ctx=133_000, out=90)
        tr.result("toolu_w5", "Tests: 214 passed, 214 total", ago(3.9))
        tr.say(ago(3.1), "I've written up the cause and the fix in docs/checkout-rounding.md.",
               [("toolu_w6", "Write", {"file_path": shop + "/docs/checkout-rounding.md", "content": NOTE_MD})],
               ctx=168_000, out=1400)
        tr.result("toolu_w6", "File created.", ago(3.0))
        tr.say(ago(0.4), "All 214 tests pass, including two new ones for discounted carts. Pushing the branch now.",
               [("toolu_w7", "Bash", {"command": PUSH, "description": "Push the fix branch"})], ctx=186_000, out=140)
        tr.write()
        self.shop, self.shop_tr = shop, str(tr.path)
        self.shop_pid = self._register(WEBSHOP, shop, "claude-vscode", "waiting", ago(0.4))

        # api-server (terminal): working, with a reviewer agent in the background
        api = self._project("api-server", {"src/auth/routes.py": "# login routes\n", "src/auth/ratelimit.py": "# token bucket\n",
                                           "tests/test_ratelimit.py": "# rate limit tests\n"})
        tr = self._transcript(API, api, "claude-sonnet-5-5")
        tr.user("Add rate limiting to POST /login: at most 5 attempts a minute per IP address, with tests.", ago(4))
        tr.say(ago(3.9), "I'll put a token bucket in front of /login, keyed by client IP, and have a reviewer look over it "
               "while I write the tests.", [("toolu_a1", "Read", {"file_path": api + "/src/auth/routes.py"})], ctx=48_000)
        tr.result("toolu_a1", "# login routes", ago(3.8))
        tr.say(ago(3.2), tools=[("toolu_a2", "Write", {"file_path": api + "/src/auth/ratelimit.py", "content": "..."})],
               ctx=63_000, out=1100)
        tr.result("toolu_a2", "File created.", ago(3.1))
        edit = {"file_path": api + "/src/auth/routes.py", "old_string": "@app.post", "new_string": "@limited\n@app.post"}
        tr.say(ago(2.6), tools=[("toolu_a3", "Edit", edit)], ctx=71_000, out=400)
        tr.result("toolu_a3", "The file was updated.", ago(2.5))
        tr.say(ago(2.2), tools=[("toolu_a4", "Agent", {"description": "Review the rate limiter", "subagent_type": "code-reviewer",
                                                         "prompt": "Review src/auth/ratelimit.py and its use in routes.py.",
                                                         "run_in_background": True})], ctx=74_000, out=200)
        tr.result("toolu_a4", "Agent started in the background.", ago(2.2), status="async_launched", agentId=AGENT_ID)
        tr.write()
        sub = Path(tr.path).with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        (sub / f"agent-{AGENT_ID}.meta.json").write_text(json.dumps(
            {"agentType": "code-reviewer", "description": "Review the rate limiter", "toolUseId": "toolu_a4",
             "model": "claude-sonnet-5-5"}))
        agent = Transcript(sub / f"agent-{AGENT_ID}.jsonl", API, api, "claude-sonnet-5-5")
        agent.user("Review src/auth/ratelimit.py and its use in routes.py.", ago(2.1), isSidechain=True)
        for i, (name, inp) in enumerate([("Read", {"file_path": api + "/src/auth/ratelimit.py"}),
                                         ("Grep", {"pattern": "X-Forwarded-For", "path": api + "/src"}),
                                         ("Read", {"file_path": api + "/src/auth/routes.py"})]):
            agent.say(ago(2 - 0.5 * i), tools=[(f"toolu_r{i}", name, inp)], isSidechain=True)
        agent.write()
        self.api, self.api_tr = api, str(tr.path)
        self.api_pid = self._register(API, api, "cli", "busy", ago(4))

        # paper-figures (VS Code): finished, on a question
        paper = self._project("paper-figures", {"results/final.csv": "model,f1\nbase,0.711\nours,0.755\n",
                                                "plots/make_figures.py": "# draws figures/fig1.pdf ... fig6.pdf\n"})
        tr = self._transcript(PAPER, paper, "claude-opus-5-5")
        tr.user("Regenerate the figures for the camera-ready from results/final.csv, and check every number against "
                "Table 2.", ago(14))
        tr.say(ago(13.8), tools=[("toolu_p1", "Read", {"file_path": paper + "/results/final.csv"})], ctx=52_000)
        tr.result("toolu_p1", "model,f1 ...", ago(13.7))
        tr.say(ago(13), tools=[("toolu_p2", "Bash", {"command": "python plots/make_figures.py --all",
                                                     "description": "Draw all six figures"})], ctx=58_000)
        tr.result("toolu_p2", "wrote figures/fig1.pdf ... figures/fig6.pdf", ago(11))
        self.paper_msg = ("Regenerated all six figures from results/final.csv and checked them against Table 2: every "
                          "number matches. Figure 4 now uses a colour-blind-safe palette, and its legend no longer "
                          "covers the bars.\n\n" + QUESTION)
        tr.say(ago(0.2), self.paper_msg, ctx=93_000, out=600)
        tr.write()
        self.paper, self.paper_tr = paper, str(tr.path)
        self.paper_pid = self._register(PAPER, paper, "claude-vscode", "idle", ago(0.2))

        # dotfiles (terminal): idle for two hours
        dots = self._project("dotfiles", {"gitconfig": "[alias]\n  lg = log --graph --oneline -10\n"})
        tr = self._transcript(DOTFILES, dots, "claude-haiku-5-5")
        tr.user("Add a git alias that shows the last ten commits as a graph.", ago(125))
        tr.say(ago(124), "Added `git lg` to gitconfig: the last ten commits, one line each, as a graph.", ctx=21_000)
        tr.write()
        self._register(DOTFILES, dots, "cli", "idle", ago(124))

        # The plan's usage, as Claude Code saves its /usage screen in ~/.claude.json
        limits = [{"kind": "session", "group": "session", "percent": 38, "resets_at": iso(t + 8040), "is_active": True},
                  {"kind": "weekly_all", "group": "weekly", "percent": 57, "resets_at": iso(t + 277200), "is_active": True}]
        saved = {"fetchedAtMs": int(t * 1000), "utilization": {"limits": limits}}
        (self.home / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": saved}))

    # ---- The server, and the hook events Claude Code would send it ----

    def _start_server(self):
        env = {**os.environ, "HOME": str(self.home), "CW_APP_PORT": str(self.port), "CW_HOOK_PORT": str(self.hook_port),
               "CW_USAGE_REFRESH": "0", "PYTHONUNBUFFERED": "1"}
        self.log = self.tmp / "server.log"
        with open(self.log, "w") as out:
            self.server = subprocess.Popen([sys.executable, str(self.app / "server.py")], cwd=self.app, env=env,
                                           stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        self._wait(lambda s: True, "the server to start")

    def state(self):
        status, body = self.get(f"/api/state?key={PASSKEY}")
        if status != 200:
            raise RuntimeError(f"/api/state answered {status}")
        return json.loads(body)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path)
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def _wait(self, ok, what, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if self.server.poll() is not None:
                raise RuntimeError(f"the server stopped:\n{self.log.read_text()[-2000:]}")
            try:
                if ok(self.state()):
                    return
            except (OSError, RuntimeError, ValueError):
                pass
            time.sleep(0.25)
        raise RuntimeError(f"timed out waiting for {what}:\n{self.log.read_text()[-2000:]}")

    def _hook(self, sid, pid, cwd, transcript, name, **fields):
        ev = {"hook_event_name": name, "session_id": sid, "cwd": cwd, "transcript_path": transcript, **fields}
        conn = http.client.HTTPConnection("127.0.0.1", self.hook_port, timeout=10)
        try:
            conn.request("POST", f"/hook?ppid={pid}", body=json.dumps(ev), headers={"Content-Type": "application/json"})
            conn.getresponse().read()
        finally:
            conn.close()

    def _tool(self, hook, tid, name, inp, done=True):
        hook("PreToolUse", tool_name=name, tool_input=inp, tool_use_id=tid)
        if done:
            hook("PostToolUse", tool_name=name, tool_input=inp, tool_use_id=tid, tool_response={"ok": True})

    def _hold(self, ev, pid):
        """decide.sh, waiting for the phone to answer (it never does: the demo ends first)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.hook_port, timeout=None)
        conn.request("POST", f"/decide?ppid={pid}", body=json.dumps(ev), headers={"Content-Type": "application/json"})
        self.holds.append(conn)
        try:
            conn.getresponse().read()
        except Exception:
            pass

    def _play_hooks(self):
        shop = lambda name, **f: self._hook(WEBSHOP, self.shop_pid, self.shop, self.shop_tr, name, **f)
        shop("UserPromptSubmit", prompt="Some carts are charged one cent too much at checkout.")
        for tid, name, inp in (("toolu_w1", "Grep", {"pattern": "function cartTotal"}),
                               ("toolu_w2", "Read", {"file_path": self.shop + "/src/cart/total.ts"}),
                               ("toolu_w3", "Edit", {"file_path": self.shop + "/src/cart/total.ts"}),
                               ("toolu_w5", "Bash", {"command": "npm test", "description": "Run the test suite"})):
            self._tool(shop, tid, name, inp)
        push = {"command": PUSH, "description": "Push the fix branch"}
        self._tool(shop, "toolu_w7", "Bash", push, done=False)
        ask = {"hook_event_name": "PermissionRequest", "session_id": WEBSHOP, "cwd": self.shop,
               "transcript_path": self.shop_tr, "tool_name": "Bash", "tool_input": push}
        threading.Thread(target=self._hold, args=(ask, self.shop_pid), daemon=True).start()

        api = lambda name, **f: self._hook(API, self.api_pid, self.api, self.api_tr, name, **f)
        api("UserPromptSubmit", prompt="Add rate limiting to POST /login.")
        # What Claude says and runs in this turn, written as it happens (the app shows it under the spinner)
        tr = Transcript(self.api_tr, API, self.api, "claude-sonnet-5-5")
        test = {"command": "pytest tests/test_ratelimit.py -q", "description": "Run the new tests"}
        tr.say(time.time(), "Writing the tests now: five quick logins pass, a sixth within the minute gets 429, and "
               "the limit resets after a minute.", [("toolu_a6", "Bash", test)], ctx=112_000, out=2100)
        tr.write(append=True)
        self._tool(api, "toolu_a6", "Bash", test, done=False)

        paper = lambda name, **f: self._hook(PAPER, self.paper_pid, self.paper, self.paper_tr, name, **f)
        paper("UserPromptSubmit", prompt="Regenerate the figures for the camera-ready.")
        paper("Stop", last_assistant_message=self.paper_msg)

        def ready(s):
            rows = {r["id"]: r for r in s["sessions"]}
            return (rows.get(WEBSHOP, {}).get("hold") and (rows.get(API, {}).get("agents") or {}).get("agents")
                    and rows.get(API, {}).get("stats"))
        self._wait(ready, "the permission request, the agent and the token counts")


def need(ok, what, got):
    if not ok:
        raise SystemExit(f"demo check failed: {what}\n  got: {json.dumps(got, default=str)[:600]}")


def check(demo):
    """What --check expects the app to show; exits with what differs."""
    s = demo.state()
    rows = {r["name"]: r for r in s["sessions"]}
    states = {n: r["state"] for n, r in rows.items()}
    need(states == {"webshop": "needs_you", "api-server": "working", "paper-figures": "done", "dotfiles": "idle"},
         "each session in its state", states)
    shop, api, paper = rows["webshop"], rows["api-server"], rows["paper-figures"]
    need((shop["kind"], shop["where"]) == ("Permission", "VS Code"), "webshop asks for a permission, in VS Code", shop)
    need(shop.get("hold", {}).get("code") == PUSH, "the phone can answer webshop's request", shop.get("hold"))
    need((shop["stats"]["model"], shop["stats"]["ctx_pct"]) == ("Opus 5.5", 19), "webshop's model and context", shop["stats"])
    need((api.get("agents") or {}).get("agents") == 1 and api["where"] == "Terminal", "api-server runs one agent", api)
    need(paper.get("asks") and paper["detail"] == QUESTION, "paper-figures ends on its question", paper)
    need(s["control"]["ready"] and s["control"]["mine"], "this browser can answer", s["control"])
    labels = [p["label"] for p in s["plan"]]
    need(labels == ["Current session", "Current week (all models)"], "the plan's usage", labels)
    status, page = demo.get("/")
    need(status == 200 and b"<title>Claude Watch</title>" in page, "the app's page", status)
    status, body = demo.get(f"/api/history?id={WEBSHOP}")
    items = json.loads(body)["items"] if status == 200 else []
    need(items and items[0]["role"] == "user" and items[-1]["text"] == f"Bash: {PUSH}", "webshop's conversation", items[-2:])
    status, body = demo.get(f"/api/files?id={WEBSHOP}")
    need(status == 200 and b"checkout-rounding.md" in body, "webshop's files", body[:300].decode(errors="replace"))
    status, body = demo.get(f"/api/agents?id={API}")
    agents = json.loads(body)["agents"] if status == 200 else []
    need(agents and (agents[0]["status"], agents[0]["tools"]) == ("running", 3), "the reviewer agent's progress", agents)
    return len(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=9787, help="the app's port; the hook port is the next (0: any free ports)")
    ap.add_argument("--check", action="store_true", help="check what the app shows, then stop")
    args = ap.parse_args()
    with Demo(0 if args.check else args.port) as demo:
        if args.check:
            print(f"demo check passed: {check(demo)} sessions, as described")
            return
        print(f"Claude Watch demo: {demo.url}   (at phone width: your browser's device mode)")
        print("  webshop needs your permission, api-server is working, paper-figures asks a question, dotfiles is idle.")
        print(f"  Light or dark: {demo.url}/?theme=light or ?theme=dark.  Ctrl-C stops it.")
        try:
            while demo.server.poll() is None:
                time.sleep(0.5)
            print(demo.log.read_text()[-2000:])
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
