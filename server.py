#!/usr/bin/env python3
"""Claude Watch: watch the Claude Code sessions on this Mac from your phone.

Two small web servers, both bound to 127.0.0.1:
  hook port 8788  Claude Code hooks POST their event JSON here (hook.sh, decide.sh, wake.sh).
                  Never exposed.
  app port  8787  The phone web app, its JSON state and Web Push sign-up. Reach it from your
                  own devices only, through `tailscale serve`.
It watches by default. Answering from the phone (approve, answer, message, stop) works only after
a phone is set up with a passkey (`./ctl.sh pair`) and needs Face ID for every action. Requests
wait for the phone only while the Mac's screen is locked; see "Answering from the phone" below.
The phone can also open the files a session works on (files.py: what is allowed, and how) and see
the agents and background commands it started (agents.py).
Both servers answer only requests addressed to 127.0.0.1 / localhost (and the app server also to
your *.ts.net name), so a web page open on this Mac can't reach them by pointing a name of its own
at 127.0.0.1 (DNS rebinding).
"""

import base64
import glob
import hashlib
import json
import os
import plistlib
import re
import secrets
import select
import socket
import socketserver
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import agents
import control
import files

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
DATA = os.path.join(ROOT, "data")
HOME = os.path.expanduser("~")
SESSIONS_DIR = os.path.join(HOME, ".claude", "sessions")

APP_PORT = int(os.environ.get("CW_APP_PORT", "8787"))
HOOK_PORT = int(os.environ.get("CW_HOOK_PORT", "8788"))

# ---- When to send a push (seconds) ---------------------------------------------------------
LOCKED_AFTER = 10            # Mac screen locked: push once a request is this old
UNSEEN_AFTER = 45            # nobody touched the Mac since the request: push at this age
NAG_AFTER = 180              # push anyway once a request has waited this long
PUSH_FINISHED = True         # also push when a session finishes while you are away
FINISHED_UNSEEN_AFTER = 90   # ...once nobody has touched the Mac for this long since it finished
FINISHED_MAX_AGE = 900       # never push a "finished" older than this
VAPID_SUB = os.environ.get("CW_VAPID_SUB", "mailto:claude-watch@example.com")

VAPID_PEM = os.path.join(DATA, "vapid_private.pem")
SUBS_FILE = os.path.join(DATA, "subscriptions.json")

KIND_LABEL = {"permission": "Permission", "question": "Question", "plan": "Plan approval",
              "input": "Input needed"}
WHERE_LABEL = {"claude-vscode": "VS Code", "cli": "Terminal", "claude-desktop": "Desktop"}
REG_WAITING = {"waiting", "blocked", "needs_input", "awaiting_input"}
REG_WORKING = {"busy", "working", "running"}

LOCK = threading.RLock()
SESS = {}         # session_id -> state built from hook events
REG = {}          # session_id -> live entry of ~/.claude/sessions/<pid>.json
REG_BY_PID = {}   # pid -> the same entries
PID_OF_PPID = {}  # parent pid seen by hook.sh -> registry pid
PARENT_OF = {}    # pid -> its parent pid (cached)
PROC_OK = {}      # (pid, procStart) -> bool: the pid still belongs to that session
REG_PENDING = {}  # pid -> {"since", "pushed"}: Claude Code itself says the session is waiting on you
RECENT = []       # last hook events (names only), for GET /debug on the hook port
VAPID_PUBLIC = ""


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def one_line(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip().replace(HOME, "~")
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def tail_text(s, n):
    """The end of a message, where a closing question usually sits: its last whole sentences, at most n chars."""
    s = str(s or "").strip()
    if not s:
        return ""
    paras = [p for p in re.split(r"\n\s*\n", s) if p.strip()]
    last = re.sub(r"\s+", " ", paras[-1] if paras else s).strip().replace(HOME, "~")
    if len(last) <= n:
        return last
    out = ""
    for sentence in reversed(re.split(r"(?<=[.!?])\s+", last)):
        candidate = sentence + (" " + out if out else "")
        if len(candidate) > n:
            break
        out = candidate
    return out or "…" + last[-(n - 1):].lstrip()


def closing_question(text):
    """The question a message ends with ("…Should I push the branch?"), or None."""
    last = tail_text(text, 600).rstrip(" *_`)\"'”’")
    if not last.endswith("?"):
        return None
    sentences = re.split(r"(?<=[.!?])\s+", last)
    q = sentences[-1]
    if len(q) < 40 and len(sentences) > 1:  # a short question reads better with the sentence before it
        q = sentences[-2] + " " + q
    return one_line(q, 220)


# ---- Hook events -> per-session state -------------------------------------------------------

def tool_keys(ev):
    """Ways to recognise the same tool call across events: its id, and a hash of name + input."""
    keys = set()
    if ev.get("tool_use_id"):
        keys.add("id:" + str(ev["tool_use_id"]))
    try:
        blob = json.dumps(ev.get("tool_input"), sort_keys=True, default=str)
    except Exception:
        blob = str(ev.get("tool_input"))
    keys.add("h:" + hashlib.sha1(((ev.get("tool_name") or "") + "\0" + blob).encode(), usedforsecurity=False).hexdigest()[:16])
    return keys


def tool_summary(name, inp):
    if isinstance(inp, dict):
        for k in ("command", "file_path", "notebook_path", "path", "url", "pattern", "query",
                  "description", "skill", "prompt"):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return f"{name}: {one_line(v, 150)}" if name else one_line(v, 150)
    return name or ""


def question_of(inp):
    qs = inp.get("questions") if isinstance(inp, dict) else None
    if isinstance(qs, list) and qs and isinstance(qs[0], dict):
        q = qs[0]
        text = one_line(q.get("question") or q.get("header") or "Claude has a question", 300)
        opts = [one_line(o.get("label"), 60) for o in (q.get("options") or [])
                if isinstance(o, dict) and o.get("label")]
        if len(qs) > 1:
            text += f" (+{len(qs) - 1} more)"
        return text, opts
    return "Claude has a question", []


def new_pending(kind, text, keys=(), options=None, agent=None):
    return {"kind": kind, "text": text, "options": options or [], "keys": set(keys),
            "agent": agent, "since": time.time(), "pushed": False}


def new_session(sid, t):
    return {"sid": sid, "cwd": "", "ppid": None, "phase": "idle", "phase_at": t, "pending": None,
            "perm_req": None, "inflight": {}, "activity": "", "last_msg": "", "last_prompt": "",
            "error": "", "last_event_at": t, "finished_pushed": True, "background": False}


def guess_waiting_tool(s, msg):
    """For a permission_prompt notification: the call it is about, if we can tell."""
    pr = s.get("perm_req")
    if pr and time.time() - pr["t"] < 3600:
        return pr
    m = re.search(r"to use (\S+)", msg or "")
    calls = sorted(s["inflight"].values(), key=lambda c: c["t"], reverse=True)
    for c in calls:
        if m and c["tool"] == m.group(1).strip(".,"):
            return c
    return calls[0] if calls else None


def on_hook(ev, ppid=None):
    sid = ev.get("session_id")
    if not sid:
        return
    if str(ev.get("cwd") or "").startswith(REFRESH_DIR):
        return  # our own hidden /usage helper, not one of your sessions
    name = ev.get("hook_event_name") or ""
    t = time.time()
    tool = ev.get("tool_name") or ""
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    agent = ev.get("agent_id")
    with LOCK:
        RECENT.append({"t": round(t, 3), "event": name, "sid": sid[:8], "tool": tool or None,
                       "type": ev.get("notification_type")})
        del RECENT[:-300]
        if name == "SessionEnd":
            SESS.pop(sid, None)
            OUTBOX.pop(sid, None)
            STOP_ASKED.pop(sid, None)
            settle(sid, "the session ended")
    if name == "SessionEnd":
        drop_waker(sid)  # let wake.sh exit now, so Claude Code isn't kept waiting for it
        return
    with LOCK:
        s = SESS.get(sid)
        if s is None:
            s = SESS[sid] = new_session(sid, t)
        if ev.get("cwd"):
            s["cwd"] = ev["cwd"]
        if ev.get("transcript_path"):
            s["transcript"] = ev["transcript_path"]
        eff = ev.get("effort")
        if isinstance(eff, dict):
            eff = eff.get("level") or eff.get("effort")
        if isinstance(eff, str) and eff:
            s["effort"] = eff
        if ppid:
            s["ppid"] = ppid
        s["last_event_at"] = t

        if name == "SessionStart":
            s.update(phase="idle", phase_at=t, pending=None, perm_req=None, inflight={}, error="")
            settle(sid, "the session started again", agent=None)

        elif name == "UserPromptSubmit":
            s.update(phase="working", phase_at=t, pending=None, perm_req=None, inflight={},
                     error="", finished_pushed=False, last_prompt=one_line(ev.get("prompt"), 300))
            # Output tokens so far, so the phone can count this turn's tokens like the Mac's spinner.
            st = STATS.get(transcript_path(sid, search=False) or "")
            s["turn_out_base"] = st["out"] if st else None
            settle(sid, "a new turn started", agent=None)

        elif name == "PreToolUse":
            ks = tool_keys(ev)
            summary = tool_summary(tool, inp)
            s["inflight"][min(ks)] = {"keys": ks, "tool": tool, "summary": summary, "agent": agent, "t": t}
            s["activity"] = summary
            if s["phase"] != "working":
                s.update(phase="working", phase_at=t, finished_pushed=False, error="")
            if tool == "AskUserQuestion":
                q, opts = question_of(inp)
                s["pending"] = new_pending("question", q, ks, opts, agent)
            elif tool == "ExitPlanMode":
                plan = one_line(inp.get("plan"), 220)
                s["pending"] = new_pending("plan", "Plan ready for approval" + (f": {plan}" if plan else ""),
                                           ks, None, agent)

        elif name == "PermissionRequest":
            # Fires as a permission dialog is about to show. Kept as detail; the dialog counts as
            # waiting on you once Claude Code's permission_prompt notification confirms it.
            ks = tool_keys(ev)
            p = s["pending"]
            if p and p["keys"] & ks:
                pass
            elif tool == "AskUserQuestion":
                q, opts = question_of(inp)
                s["pending"] = new_pending("question", q, ks, opts, agent)
            elif tool == "ExitPlanMode":
                s["pending"] = new_pending("plan", "Plan ready for approval", ks, None, agent)
            else:
                s["perm_req"] = {"keys": ks, "tool": tool, "summary": tool_summary(tool, inp) or tool,
                                 "agent": agent, "t": t}

        elif name in ("PostToolUse", "PostToolUseFailure", "PermissionDenied"):
            ks = tool_keys(ev)
            for k in [k for k, c in s["inflight"].items() if c["keys"] & ks]:
                del s["inflight"][k]
            if s["perm_req"] and s["perm_req"]["keys"] & ks:
                s["perm_req"] = None
            p = s["pending"]
            if p and (p["keys"] & ks or (not p["keys"] and p["agent"] == agent)):
                s["pending"] = None
            settle(sid, "it was answered on the Mac", keys=ks, agent=agent)

        elif name == "Notification":
            nt = ev.get("notification_type") or ""
            msg = one_line(ev.get("message"), 200)
            if nt == "permission_prompt" and not s["pending"]:
                c = guess_waiting_tool(s, msg)
                s["pending"] = new_pending("permission", (c or {}).get("summary") or msg or "Claude needs your permission",
                                           (c or {}).get("keys", ()), None, (c or {}).get("agent"))
            elif nt in ("elicitation_dialog", "elicitation_url_dialog", "agent_needs_input") and not s["pending"]:
                s["pending"] = new_pending("input", msg or "Claude needs your input")
            elif nt == "idle_prompt" and s["phase"] == "working" and not s["pending"] and not s["inflight"]:
                s.update(phase="done", phase_at=t)  # a missed Stop

        elif name == "Elicitation":
            if not s["pending"]:
                text = ev.get("message") or ev.get("server_name") or "An MCP server is asking for input"
                s["pending"] = new_pending("input", one_line(text, 200), {"elicitation"})

        elif name == "ElicitationResult":
            if s["pending"] and "elicitation" in s["pending"]["keys"]:
                s["pending"] = None

        elif name in ("Stop", "StopFailure"):
            msg = ev.get("last_assistant_message")
            if isinstance(msg, str) and msg.strip():
                s["last_msg"] = msg[-2000:]
            err = ""
            if name == "StopFailure":
                for k in ("error", "error_message", "message", "reason"):
                    if ev.get(k):
                        v = ev[k]
                        err = one_line(v if isinstance(v, str) else json.dumps(v, default=str), 200)
                        break
                err = err or "Stopped with an error"
            s.update(phase="done", phase_at=t, pending=None, perm_req=None, inflight={}, error=err,
                     finished_pushed=False,
                     background=bool(ev.get("background_tasks") or ev.get("session_crons")))
            note_inflight(sid, ev, t)
            settle(sid, "the turn ended", agent=None)

        elif name == "SubagentStop":
            note_inflight(sid, ev, t)
            if agent:
                settle(sid, "the agent finished", agent=agent)


# ---- Live sessions from Claude Code's own registry ------------------------------------------

def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def same_process(pid, proc_start):
    """True if pid is still the process the registry file describes (pids get reused)."""
    if not proc_start:
        return True
    key = (pid, proc_start)
    if key not in PROC_OK:
        try:
            # Claude Code records procStart as `ps -o lstart` in UTC.
            out = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=3, env={"TZ": "UTC", "LC_ALL": "C", "PATH": "/bin:/usr/bin"}).stdout
            PROC_OK[key] = " ".join(out.split()) == " ".join(str(proc_start).split())
        except Exception:
            PROC_OK[key] = True
    return PROC_OK[key]


def parent_pid(pid):
    try:
        out = subprocess.run(["/bin/ps", "-o", "ppid=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=3).stdout.strip()
        return int(out) if out else None
    except Exception:
        return None


def scan_registry():
    reg, by_pid = {}, {}
    for f in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(f) as fh:
                d = json.load(fh)
            pid = int(d.get("pid") or 0)
            if not pid or not d.get("sessionId") or not pid_alive(pid):
                continue
            if str(d.get("cwd") or "").startswith(REFRESH_DIR):
                continue  # our own hidden /usage helper
            if not same_process(pid, d.get("procStart")):
                continue
            reg[d["sessionId"]] = d
            by_pid[pid] = d
        except Exception:
            continue
    # Link hook senders to registry processes (hook.sh's parent is Claude, or a shell under it).
    with LOCK:
        ppids = {s["ppid"] for s in SESS.values() if s.get("ppid")}
    links = {}
    for pp in ppids:
        if pp in by_pid:
            links[pp] = pp
            continue
        if pp not in PARENT_OF:
            PARENT_OF[pp] = parent_pid(pp)
        if PARENT_OF[pp] in by_pid:
            links[pp] = PARENT_OF[pp]
    with LOCK:
        REG.clear()
        REG.update(reg)
        REG_BY_PID.clear()
        REG_BY_PID.update(by_pid)
        PID_OF_PPID.clear()
        PID_OF_PPID.update(links)
        # Backup signal: the registry's own "waiting" status (covers sessions without our hooks).
        t = time.time()
        for pid, r in by_pid.items():
            if r.get("status") in REG_WAITING:
                since = (r.get("statusUpdatedAt") or 0) / 1000 or t
                if pid not in REG_PENDING or REG_PENDING[pid]["since"] != since:
                    REG_PENDING[pid] = {"since": since, "pushed": False}
            else:
                REG_PENDING.pop(pid, None)
        for pid in [pid for pid in REG_PENDING if pid not in by_pid]:
            del REG_PENDING[pid]
        # Forget sessions that have gone quiet and whose process is gone.
        for sid in [sid for sid, s in SESS.items()
                    if (t - s["last_event_at"] > 3600 and s.get("ppid") and not pid_alive(s["ppid"]))
                    or t - s["last_event_at"] > 7 * 86400]:
            del SESS[sid]
        for s in SESS.values():
            for k in [k for k, c in s["inflight"].items() if t - c["t"] > 4 * 3600]:
                del s["inflight"][k]


# ---- What the phone sees ---------------------------------------------------------------------

def display_name(r, s):
    cwd = (r or {}).get("cwd") or (s or {}).get("cwd") or ""
    return (r or {}).get("name") or os.path.basename(cwd.rstrip("/")) or "Claude session"


def make_row(r, s, t):
    r = r or {}
    cwd = r.get("cwd") or (s or {}).get("cwd") or ""
    reg_status = r.get("status") or ""
    reg_since = (r.get("statusUpdatedAt") or r.get("updatedAt") or 0) / 1000
    row = {"id": r.get("sessionId") or (s or {}).get("sid"), "name": display_name(r, s),
           "hid": (s or {}).get("sid") or r.get("sessionId"),  # whose transcript to show
           "cwd": cwd.replace(HOME, "~"), "where": WHERE_LABEL.get(r.get("entrypoint"), ""),
           "kind": "", "detail": "", "options": [],
           "last_msg": tail_text((s or {}).get("last_msg"), 700),
           "last_prompt": (s or {}).get("last_prompt", "")}
    row["stats"] = stats_for(row["hid"], s)
    # The request to show, and the hold that lets the phone answer it: the request's own, else the
    # oldest one of this session still waiting.
    p = s and s["pending"]
    hold = HOLDS.get(p["hold"]) if p and p.get("hold") else None
    if not (hold and hold["state"] == "waiting"):
        hold = first_hold(s["sid"]) if s else None
        if hold:
            p = hold["pending"]
    if p:
        row.update(state="needs_you", since=p["since"], kind=KIND_LABEL.get(p["kind"], "Waiting"),
                   detail=p["text"], options=p["options"])
    elif reg_status in REG_WAITING:
        row.update(state="needs_you", since=reg_since or t, kind="Waiting for you")
    elif reg_status in REG_WORKING or (not r and s and s["phase"] == "working"):
        since = s["phase_at"] if s and s["phase"] == "working" else (reg_since or t)
        current = sorted(s["inflight"].values(), key=lambda c: c["t"])[-1]["summary"] if s and s["inflight"] else ""
        row.update(state="working", since=since, detail=current or (s or {}).get("activity", ""))
    elif s and s["phase"] == "done" and t - s["phase_at"] < 12 * 3600:
        row.update(state="done", since=s["phase_at"], detail=s["error"] or tail_text(s["last_msg"], 220))
    else:
        since = max(reg_since, (s or {}).get("last_event_at", 0)) or t
        row.update(state="idle", since=since, detail=tail_text((s or {}).get("last_msg"), 220))
    say = row["stats"].pop("say", "") if row["stats"] else ""
    say_at = row["stats"].pop("say_at", 0) if row["stats"] else 0
    if row["state"] == "working" and say and say_at >= row["since"] - 2:
        # Working: show what Claude last said in this turn, with the command it's running under it.
        row["doing"] = row["detail"]
        row["detail"] = tail_text(say, 260)
    if row["state"] in ("done", "idle"):
        # Finished its turn with a question for you: that's a decision waiting on you too.
        question = closing_question((s or {}).get("last_msg") or say)
        if question:
            row["asks"] = True
            row["detail"] = question
    base = (s or {}).get("turn_out_base")
    if row["state"] == "working" and base is not None and row["stats"]:
        row["turn_tokens"] = max(0, row["stats"]["out"] - base)
    if hold:
        row["hold"] = hold_view(hold)
    # wake: a message from the phone would start it again now (wake.sh is waiting)
    # queued: messages from the phone that Claude gets when its turn ends
    row["wake"] = row["hid"] in WAKERS
    row["queued"] = [{"id": x["id"], "text": x["text"][:2000], "at": x["at"]} for x in OUTBOX.get(row["hid"], [])]
    # agents: running agents and background commands (agents.py), refreshed by the loop
    if row["hid"] in AGENT_SUMMARY:
        row["agents"] = AGENT_SUMMARY[row["hid"]]
    return row


def snapshot():
    t = time.time()
    with LOCK:
        by_pid = dict(REG_BY_PID)
        hook_for_pid, orphans = {}, []
        for sid, s in SESS.items():
            r = REG.get(sid)
            pid = int(r["pid"]) if r else PID_OF_PPID.get(s.get("ppid"))
            if pid in by_pid:
                cur = hook_for_pid.get(pid)
                if cur is None or s["last_event_at"] > cur["last_event_at"]:
                    hook_for_pid[pid] = s
            else:
                orphans.append(s)
        rows = [make_row(r, hook_for_pid.get(pid), t) for pid, r in by_pid.items()]
        rows += [make_row(None, s, t) for s in orphans
                 if t - s["last_event_at"] < 6 * 3600 and (not s.get("ppid") or pid_alive(s["ppid"]))]
    order = {"needs_you": 0, "working": 1, "done": 2, "idle": 3}
    rows.sort(key=lambda row: (order[row["state"]], -row["since"]))
    return {"now": t, "sessions": rows, "needs_you": sum(row["state"] == "needs_you" for row in rows),
            "subscribers": len(load_subs()), "plan": plan_usage(), "version": app_version(),
            "control": {"ready": control_ready(), "enabled": control.enabled(), "paired": control.paired()}}


def app_version():
    """Changes whenever a file of the phone app changes, so open apps can reload themselves."""
    try:
        return str(int(max(os.path.getmtime(os.path.join(WEB, name)) for name, _ in STATIC.values())))
    except Exception:
        return "0"


# ---- Conversation history (read from Claude Code's transcript files) -------------------------

UUID_RE = re.compile(r"^[0-9A-Fa-f-]{8,64}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # session and agent ids, as Claude Code makes them: they name folders and files
WORTH_PARSING = re.compile(rb'"role":\s*"(?:user|assistant)"|"queued_command"|'
                           rb'"hook_blocking_error"|"hook_additional_context"')  # cheap check before json.loads
NOISE_TAGS = re.compile(r"<(system-reminder|ide_[a-z_]+|local-command-[a-z]+|command-message)>.*?</\1>", re.S)
MAX_ITEM_CHARS = 20000
MAX_FORWARD_BYTES = 8 * 1024 * 1024


PATH_CACHE = {}  # session id -> transcript path


def transcript_path(sid, search=True):
    if not UUID_RE.match(sid or ""):
        return None
    with LOCK:
        p = (SESS.get(sid) or {}).get("transcript") or PATH_CACHE.get(sid)
    if p and os.path.isfile(p):
        PATH_CACHE[sid] = p
        return p
    if not search:
        return None
    found = glob.glob(os.path.join(HOME, ".claude", "projects", "*", sid + ".jsonl"))
    if found:
        PATH_CACHE[sid] = max(found, key=os.path.getmtime)
        return PATH_CACHE[sid]
    return None


# ---- Model, effort and token usage per session (from the transcript) -------------------------

ASSISTANT_LINE = re.compile(rb'"role":\s*"assistant"')
STATS = {}  # transcript path -> running totals, extended as the file grows


def model_label(model_id):
    """claude-opus-5-5 -> Opus 5.5, claude-haiku-4-5-20251001 -> Haiku 4.5."""
    m = re.match(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?=$|-\d{8}|\[)", model_id or "")
    if not m:
        return model_id or ""
    return f"{m.group(1).capitalize()} {m.group(2)}" + (f".{m.group(3)}" if m.group(3) else "")


def context_window(model_id):
    """Tokens of context: 1M for current models; 200K for Haiku 4.5 and models before Opus/Sonnet 4.6."""
    m = (model_id or "").lower()
    if "[1m]" in m:
        return 1_000_000
    if re.search(r"haiku-[34]|claude-3|(opus|sonnet)-4-([0-5](?!\d)|\d{8})", m):
        return 200_000
    return 1_000_000


def update_stats(path):
    """Fold the transcript lines appended since the last call into the running totals."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    st = STATS.get(path)
    if st is None or size < st["offset"]:
        st = {"offset": 0, "model": "", "effort": "", "ctx": 0, "out": 0, "replies": 0,
              "last_id": None, "last_out": 0, "fast": False}
    if size > st["offset"]:
        with open(path, "rb") as f:
            end = last_line_end(f, size)
            f.seek(st["offset"])
            pos = st["offset"]
            while pos < end:
                line = f.readline()
                if not line:
                    break
                pos += len(line)
                if not ASSISTANT_LINE.search(line[:800]):
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") != "assistant" or d.get("isSidechain"):
                    continue
                msg = d.get("message") or {}
                if msg.get("model") and not str(msg["model"]).startswith("<"):
                    st["model"] = msg["model"]
                if isinstance(d.get("effort"), str):
                    st["effort"] = d["effort"]
                for c in msg.get("content") or []:  # the latest thing Claude said (progress or reply)
                    said = (c.get("text") if c.get("type") == "text" else
                            c.get("thinking") if c.get("type") == "thinking" else "") if isinstance(c, dict) else ""
                    if said and said.strip():
                        st["say"], st["say_at"] = said.strip(), _epoch(d.get("timestamp")) or time.time()
                u = msg.get("usage") or {}
                if not u:
                    continue
                out = int(u.get("output_tokens") or 0)
                # One reply is written as several lines that repeat its usage: count it once.
                if msg.get("id") != st["last_id"]:
                    st.update(last_id=msg.get("id"), last_out=0)
                    st["replies"] += 1
                if out > st["last_out"]:
                    st["out"] += out - st["last_out"]
                    st["last_out"] = out
                st["ctx"] = sum(int(u.get(k) or 0) for k in
                                ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
                st["fast"] = u.get("speed") == "fast"
            st["offset"] = pos
    STATS[path] = st
    return st


def refresh_stats():
    with LOCK:
        sids = set(REG) | set(SESS)
    for sid in sids:
        p = transcript_path(sid)
        if p:
            try:
                update_stats(p)
            except Exception:
                log("stats error: " + traceback.format_exc(limit=2))


def stats_for(sid, s=None):
    st = STATS.get(transcript_path(sid, search=False) or "")
    if not st or not st["model"]:
        return None
    window = context_window(st["model"])
    effort = (s or {}).get("effort") or st["effort"]
    return {"model": model_label(st["model"]), "model_id": st["model"], "effort": effort,
            "ctx": st["ctx"], "ctx_max": window, "ctx_pct": round(100 * st["ctx"] / window) if window else None,
            "out": st["out"], "replies": st["replies"], "fast": st["fast"],
            "say": st.get("say", ""), "say_at": st.get("say_at", 0)}


def blocks_text(content):
    if isinstance(content, str):
        return content, 0
    texts, images = [], 0
    for c in content if isinstance(content, list) else []:
        if isinstance(c, dict) and c.get("type") == "text":
            texts.append(c.get("text") or "")
        elif isinstance(c, dict) and c.get("type") == "image":
            images += 1
    return "\n".join(texts), images


def user_items(text, images, ts):
    text = text or ""
    if "<task-notification>" in text and MSG_PREFIX in text:
        said = "\n\n".join(split_phone(text))  # a message from the phone that started Claude (wake.sh)
        if said:
            return [{"role": "user", "text": said[:MAX_ITEM_CHARS], "via": "phone", "ts": ts}]
    m = re.search(r"<task-notification>.*?<summary>(.*?)</summary>", text, re.S)
    if m:
        return [{"role": "note", "text": one_line(m.group(1), 200), "ts": ts}]
    if text.lstrip().startswith(("<agent-message", "<cross-session-message", "<task-notification")):
        return []
    cmd = re.search(r"<command-name>(.*?)</command-name>", text, re.S)
    if cmd:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        text = (cmd.group(1).strip() + " " + (args.group(1).strip() if args else "")).strip()
    text = NOISE_TAGS.sub("", text).strip()
    if text.startswith("[Request interrupted"):
        return [{"role": "note", "text": "Interrupted", "ts": ts}]
    if not text and not images:
        return []
    return [{"role": "user", "text": text[:MAX_ITEM_CHARS], "images": images, "ts": ts}]


def split_phone(x):
    """The messages from the phone in a piece of hook text, each after its "Message from the user..." label."""
    parts = re.split(re.escape(MSG_PREFIX) + r"[^:\n]{0,200}: ", str(x or ""))
    return [p for p in (q.split("</system-reminder>", 1)[0].strip() for q in parts[1:]) if p]


def phone_text(a):
    """A message you sent from the phone, as Claude Code recorded it (Stop hook feedback or hook context)."""
    if a.get("type") == "hook_blocking_error" and a.get("hookEvent") == "Stop":
        texts = [(a.get("blockingError") or {}).get("blockingError")]
    elif a.get("type") == "hook_additional_context":
        texts = a.get("content") if isinstance(a.get("content"), list) else [a.get("content")]
    else:
        return ""
    return "\n\n".join(m for x in texts for m in split_phone(x))


def tool_item(c, ts):
    """A tool call: one line, plus the file it worked on (the phone can open it) or the agent it started."""
    name, inp = c.get("name") or "", c.get("input") if isinstance(c.get("input"), dict) else {}
    if name == "SubagentHandback" and isinstance(inp.get("message"), str):
        return {"role": "assistant", "text": inp["message"][:MAX_ITEM_CHARS].replace(HOME, "~"), "ts": ts}  # an agent's report
    it = {"role": "tool", "text": tool_summary(name, inp), "ts": ts}
    fp = inp.get("file_path") or inp.get("notebook_path")
    if isinstance(fp, str) and files.kind_of(fp):
        it["file"] = files.show(fp)
    if name in ("Agent", "Task") and c.get("id"):
        it["agent"] = c["id"]
    return it


def line_items(d, side=False):
    """What to show for one transcript line: main-thread prompts, replies and tool calls only
    (side=True: an agent's own transcript, where every line is marked as a side thread)."""
    if not isinstance(d, dict) or (d.get("isSidechain") and not side):
        return []
    kind, ts = d.get("type"), d.get("timestamp")
    if kind == "attachment":
        a = d.get("attachment") or {}
        if a.get("type") == "queued_command" and (a.get("origin") or {}).get("kind") == "human":
            return user_items(*blocks_text(a.get("prompt")), ts)   # a message typed while Claude was busy
        text = phone_text(a)
        return [{"role": "user", "text": text[:MAX_ITEM_CHARS], "via": "phone", "ts": ts}] if text else []
    if kind not in ("user", "assistant") or d.get("isMeta"):
        return []
    if d.get("isCompactSummary"):
        return [{"role": "note", "text": "Earlier conversation was compacted", "ts": ts}]
    content = (d.get("message") or {}).get("content")
    if kind == "user":
        if isinstance(content, list) and any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return []
        return user_items(*blocks_text(content), ts)
    out = []
    for c in content if isinstance(content, list) else [{"type": "text", "text": content or ""}]:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text" and (c.get("text") or "").strip():
            out.append({"role": "assistant", "text": c["text"][:MAX_ITEM_CHARS].replace(HOME, "~"), "ts": ts})
        elif c.get("type") == "thinking" and (c.get("thinking") or "").strip():
            # Progress messages between tool calls are stored as thinking blocks with text
            # (the model's actual reasoning is stored empty); VS Code shows them, so do we.
            out.append({"role": "assistant", "text": c["thinking"][:MAX_ITEM_CHARS].replace(HOME, "~"), "ts": ts})
        elif c.get("type") == "tool_use":
            out.append(tool_item(c, ts))
    return out


def parse_line(raw, side=False):
    if not WORTH_PARSING.search(raw[:800]):
        return []
    try:
        return line_items(json.loads(raw), side)
    except Exception:
        return []


def last_line_end(f, size):
    """Offset just past the last complete line (a line still being written is left for later)."""
    pos = size
    while pos > 0:
        step = min(65536, pos)
        f.seek(pos - step)
        i = f.read(step).rfind(b"\n")
        if i >= 0:
            return pos - step + i + 1
        pos -= step
    return 0


def lines_backward(f, end, block=1 << 20):
    """(offset, line) for the complete lines in [0, end), newest first."""
    pos, tail = end, b""
    while pos > 0:
        step = min(block, pos)
        pos -= step
        f.seek(pos)
        parts = (f.read(step) + tail).split(b"\n")
        tail = parts[0]
        off = pos + len(parts[0]) + 1
        found = []
        for ln in parts[1:]:
            found.append((off, ln))
            off += len(ln) + 1
        for off_ln in reversed(found):
            if off_ln[1]:
                yield off_ln
    if tail:
        yield 0, tail


def history(sid, before=None, since=None, limit=120, agent=None):
    """Newest `limit` items (or older ones before byte offset `before`, or newer ones from `since`).
    With `agent` (its id, or the id of the tool call that started it): that agent's own conversation."""
    path = transcript_path(sid)
    if path and agent:
        path = agents.agent_file(path, sid, agent)
    if not path:
        return None
    side = bool(agent)
    with open(path, "rb") as f:
        end = last_line_end(f, os.path.getsize(path))
        if since is not None:
            since = max(0, min(int(since), end))
            if end - since > MAX_FORWARD_BYTES:
                return {"reset": True}
            f.seek(since)
            items = [it for ln in f.read(end - since).split(b"\n") if ln for it in parse_line(ln, side)]
            return {"items": items, "end": end}
        stop = end if before is None else max(0, min(int(before), end))
        newest_first, cursor = [], stop
        for off, ln in lines_backward(f, stop):
            cursor = off
            newest_first.extend(reversed(parse_line(ln, side)))
            if len(newest_first) >= limit:
                break
        else:
            cursor = 0
        return {"items": newest_first[::-1], "cursor": cursor, "more": cursor > 0, "end": end}


# ---- Files, agents and background commands of a session (files.py, agents.py) ----------------

AGENT_SUMMARY = {}  # session id -> {"agents": running agents, "tasks": running commands, "label": newest agent}
INFLIGHT_FILE = os.path.join(DATA, "inflight.json")
INFLIGHT = {}       # session id -> {"at", "ids"}: what Claude Code said was in flight when its last turn ended


def load_inflight():
    try:
        with open(INFLIGHT_FILE) as fh:
            INFLIGHT.update(json.load(fh))
    except (OSError, ValueError):
        pass


def note_inflight(sid, ev, t):
    """Stop and SubagentStop carry background_tasks: the agents and commands still running."""
    bg = ev.get("background_tasks")
    if not isinstance(bg, list):
        return
    INFLIGHT[sid] = {"at": t, "ids": [str(x.get("id")) for x in bg if isinstance(x, dict) and x.get("id")]}
    for k in [k for k, v in INFLIGHT.items() if t - v["at"] > 14 * 86400]:
        del INFLIGHT[k]
    try:
        tmp = INFLIGHT_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(INFLIGHT, fh)
        os.replace(tmp, INFLIGHT_FILE)
    except OSError:
        pass


def session_refs(sid, tpath):
    """The files a session and its agents used or mentioned."""
    extra = [m["file"] for m in agents.metas(tpath, sid).values() if os.path.isfile(m["file"])]
    return files.merged_refs([tpath, *extra])


def session_cwd(sid):
    """The folder a session works in: from the registry or its hooks, else from its transcript."""
    with LOCK:
        cwd = (REG.get(sid) or {}).get("cwd") or (SESS.get(sid) or {}).get("cwd")
    if cwd:
        return cwd
    path = transcript_path(sid)
    if path:
        try:
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - 262144))
                found = re.findall(rb'"cwd":\s*"((?:[^"\\]|\\.)*)"', f.read())
            if found:
                return json.loads(b'"' + found[-1] + b'"')
        except (OSError, ValueError):
            pass
    return ""


def refresh_agents():
    """Keep a count of each live session's running agents and background commands for its card."""
    with LOCK:
        sids = set(REG) | set(SESS)
    seen = {}
    for sid in sids:
        path = transcript_path(sid, search=False)
        if not path:
            continue
        try:
            n, m, label = agents.counts(path, sid, session_alive(sid), INFLIGHT.get(sid))
        except Exception:
            log("agents error: " + traceback.format_exc(limit=2))
            continue
        if n or m:
            seen[sid] = {"agents": n, "tasks": m, "label": label}
    AGENT_SUMMARY.clear()
    AGENT_SUMMARY.update(seen)


def file_meta(sid, raw):
    """Checks a path from the phone against what the session may show; (path, real, kind, stat, root)."""
    tpath = transcript_path(sid)
    if not tpath:
        raise files.Refused("This session has no conversation on the Mac.", 404)
    return files.check(sid, raw, session_refs(sid, tpath), session_cwd(sid))


def file_view(sid, raw, known=None):
    """What the phone's viewer needs to show a file: its text, or how to fetch its pictures."""
    p, real, kind, st, root = file_meta(sid, raw)
    v = files.version(st)
    if known and known == v:
        return {"unchanged": True, "v": v}
    out = {"path": files.show(p), "name": os.path.basename(p), "dir": files.place(p, root), "kind": kind,
           "v": v, "mtime": st.st_mtime, "size": st.st_size,
           "raw": f"/api/raw?id={quote(sid)}&path={quote(files.show(p))}&v={quote(v)}"}
    if kind in files.TEXT_KINDS or kind == "doc":
        out["text"] = files.read_text(real, kind)
        if kind == "md":
            files.grant_links(sid, p, out["text"])
    elif kind == "pdf":
        out.update(files.pdf_info(real, st))
    return out


def files_list(sid):
    tpath = transcript_path(sid)
    if not tpath:
        return None
    root = files.project_root(session_cwd(sid))
    return {"root": files.show(root) if root else "",
            "conversation": files.conversation_files(session_refs(sid, tpath), root),
            "folder": files.folder_files(root) if root else []}


# ---- Plan usage limits (5-hour session, weekly) -----------------------------------------------
# Two sources, both written by Claude Code itself (no login token involved here):
#  * data/limits.json: live readings that statusline.sh saves whenever a terminal session refreshes
#    its status line;
#  * ~/.claude.json "cachedUsageUtilization": Claude Code's saved copy of /usage (refreshed when
#    /usage is opened, and now and then otherwise).

CLAUDE_JSON = os.path.join(HOME, ".claude.json")
LIMITS_FILE = os.path.join(DATA, "limits.json")
_saved_usage = {"mtime": None, "value": None}


def _epoch(v):
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return __import__("datetime").datetime.fromisoformat(str(v)).timestamp()
    except Exception:
        return None


def _limit_label(lim):
    kind = lim.get("kind") or ""
    model = (((lim.get("scope") or {}).get("model") or {}).get("display_name")) or ""
    if kind == "session":
        return "session", "Current session"
    if kind in ("weekly", "weekly_all") or (lim.get("group") == "weekly" and not model):
        return "weekly", "Current week (all models)"
    if model:
        return "weekly:" + model, f"Current week ({model})"
    return kind, kind.replace("_", " ").capitalize()


# ---- Refreshing the saved /usage copy ---------------------------------------------------------
# VS Code doesn't save its usage readings, so when the phone wants fresh numbers we let Claude Code
# do it: start it briefly in a hidden terminal, open /usage (a local screen: no message, no tokens),
# wait until it has saved the new reading, then close it.

REFRESH_DIR = os.path.join(ROOT, "refresher")
REFRESH_TMUX = "claude-watch-usage"
USAGE_REFRESH = os.environ.get("CW_USAGE_REFRESH", "1") != "0"  # CW_USAGE_REFRESH=0: never start Claude Code for this
_refresh = {"running": False, "last": 0.0, "lock": threading.Lock()}


def _tool(*candidates):
    for c in candidates:
        for p in glob.glob(os.path.expanduser(c)):
            if os.access(p, os.X_OK):
                return p
    return None


def _saved_fetched_at():
    try:
        with open(CLAUDE_JSON) as fh:
            return (json.load(fh).get("cachedUsageUtilization") or {}).get("fetchedAtMs") or 0
    except Exception:
        return 0


def request_usage_refresh(min_gap):
    """Start a background refresh unless one ran within `min_gap` seconds. True if started."""
    with _refresh["lock"]:
        if not USAGE_REFRESH or _refresh["running"] or time.time() - _refresh["last"] < min_gap:
            return False
        _refresh.update(running=True, last=time.time())
    threading.Thread(target=_refresh_usage, daemon=True).start()
    return True


def _refresh_usage():
    tmux = _tool("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux")
    claude = _tool("~/.local/bin/claude", "/opt/homebrew/bin/claude",
                   "~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude")
    env = dict(os.environ, PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" +
               os.path.expanduser("~/.local/bin"))
    run = lambda *a: subprocess.run([tmux, *a], capture_output=True, text=True, timeout=10, env=env)
    pane = lambda: run("capture-pane", "-p", "-t", REFRESH_TMUX).stdout
    try:
        if not (tmux and claude):
            log("usage refresh skipped: tmux or claude not found")
            return
        os.makedirs(REFRESH_DIR, exist_ok=True)
        before = _saved_fetched_at()
        run("kill-session", "-t", REFRESH_TMUX)
        run("new-session", "-d", "-s", REFRESH_TMUX, "-x", "120", "-y", "40", "-c", REFRESH_DIR, claude)
        for _ in range(60):  # wait for the prompt (and trust our own empty folder the first time)
            time.sleep(0.5)
            text = pane()
            if "trust this folder" in text:
                run("send-keys", "-t", REFRESH_TMUX, "Down")
                time.sleep(0.3)
                run("send-keys", "-t", REFRESH_TMUX, "Enter")
            elif "shortcuts" in text or "auto mode" in text:
                break
        run("send-keys", "-t", REFRESH_TMUX, "-l", "/usage")
        time.sleep(0.8)
        run("send-keys", "-t", REFRESH_TMUX, "Enter")
        for _ in range(40):
            time.sleep(0.5)
            if _saved_fetched_at() != before:
                log("usage refreshed through Claude Code")
                break
        else:
            log("usage refresh: Claude Code did not save a new reading")
    except Exception:
        log("usage refresh error: " + traceback.format_exc(limit=2))
    finally:
        try:
            run("send-keys", "-t", REFRESH_TMUX, "Escape")
            time.sleep(0.3)
            run("send-keys", "-t", REFRESH_TMUX, "-l", "/exit")
            time.sleep(0.3)
            run("send-keys", "-t", REFRESH_TMUX, "Enter")
            time.sleep(1.5)
            run("kill-session", "-t", REFRESH_TMUX)
        except Exception:
            pass
        with _refresh["lock"]:
            _refresh["running"] = False


def plan_usage():
    rows = {}
    try:
        mtime = os.path.getmtime(CLAUDE_JSON)
        if mtime != _saved_usage["mtime"]:
            with open(CLAUDE_JSON) as fh:
                _saved_usage["value"] = json.load(fh).get("cachedUsageUtilization")
            _saved_usage["mtime"] = mtime
    except Exception:
        pass  # mid-write or unreadable: keep the last good copy
    saved = _saved_usage["value"] or {}
    as_of = (saved.get("fetchedAtMs") or 0) / 1000
    for lim in (saved.get("utilization") or {}).get("limits") or []:
        if not isinstance(lim, dict) or lim.get("percent") is None:
            continue
        key, label = _limit_label(lim)
        rows[key] = {"key": key, "label": label, "pct": round(lim["percent"]), "resets_at": _epoch(lim.get("resets_at")),
                     "as_of": as_of, "active": lim.get("is_active") is not False}
    try:
        with open(LIMITS_FILE) as fh:
            live = json.load(fh)
        for src, key, label in (("five_hour", "session", "Current session"),
                                ("seven_day", "weekly", "Current week (all models)")):
            v = (live.get("rate_limits") or {}).get(src)
            if not (isinstance(v, dict) and v.get("used_percentage") is not None):
                continue
            new = {"key": key, "label": label, "pct": round(v["used_percentage"]),
                   "resets_at": _epoch(v.get("resets_at")), "as_of": float(live.get("ts", 0)), "active": True}
            old = rows.get(key)
            if old and old["resets_at"] and new["resets_at"] and abs(old["resets_at"] - new["resets_at"]) < 300:
                # Same window: usage only goes up within it, so the higher reading is the right one
                # (the two sources also round differently).
                old["pct"] = max(old["pct"], new["pct"])
                old["as_of"] = max(old["as_of"], new["as_of"])
            elif not old or (new["resets_at"] or 0) > (old["resets_at"] or 0) or \
                    (not (new["resets_at"] and old["resets_at"]) and new["as_of"] > old["as_of"]):
                rows[key] = new  # a newer window, or nothing better to compare by
    except Exception:
        pass
    t = time.time()
    for r in rows.values():
        # A reading taken before the window reset says nothing about the new window.
        r["reset_passed"] = bool(r["resets_at"] and r["resets_at"] < t and r["as_of"] < r["resets_at"])
    order = lambda r: (r["key"] != "session", r["key"] != "weekly", not r["active"], r["label"])
    return sorted(rows.values(), key=order)


# ---- Deciding when to push --------------------------------------------------------------------

def mac_presence():
    """(seconds since the last keyboard/mouse input, screen locked?)"""
    idle, locked = 0.0, False
    try:
        out = subprocess.run(["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True,
                             text=True, timeout=3).stdout
        m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
        if m:
            idle = int(m.group(1)) / 1e9
    except Exception:
        pass
    try:
        out = subprocess.run(["/usr/sbin/ioreg", "-n", "Root", "-d1", "-a"], capture_output=True,
                             timeout=3).stdout
        for u in plistlib.loads(out).get("IOConsoleUsers", []):
            if u.get("CGSSessionScreenIsLocked"):
                locked = True
    except Exception:
        pass
    return idle, locked


def quiet(cwd):
    """Test aid: sessions in the folders listed as test_quiet_dirs in data/control.json never push."""
    return bool(cwd) and any(d and cwd.startswith(d) for d in control.config().get("test_quiet_dirs") or [])


def due_pushes(t, idle, locked):
    """Payloads to send now; marks them sent. idle = seconds since the Mac last saw input."""
    out = []
    with LOCK:
        name_of = {}
        for sid, s in SESS.items():
            r = REG.get(sid) or REG_BY_PID.get(PID_OF_PPID.get(s.get("ppid")))
            name_of[sid] = display_name(r, s)
            if quiet((r or {}).get("cwd") or s.get("cwd")):
                s["finished_pushed"] = True
                if s["pending"]:
                    s["pending"]["pushed"] = True
        for pid, rp in REG_PENDING.items():
            if quiet((REG_BY_PID.get(pid) or {}).get("cwd")):
                rp["pushed"] = True
        waiting = sum(1 for s in SESS.values() if s["pending"])
        for sid, s in SESS.items():
            p = s["pending"]
            if p and not p["pushed"]:
                age = t - p["since"]
                unseen = idle >= age - 2
                if (locked and age >= LOCKED_AFTER) or (unseen and age >= UNSEEN_AFTER) or age >= NAG_AFTER:
                    p["pushed"] = True
                    body = f"{KIND_LABEL.get(p['kind'], 'Waiting')}: {p['text']}"
                    if p["options"]:
                        body += "\n" + " · ".join(p["options"][:4])
                    if p.get("hold"):
                        body += "\nTap to answer from your phone."
                    out.append({"title": f"{name_of[sid]} needs you", "body": body[:300], "tag": sid,
                                "badge": waiting, "ts": int(p["since"])})
            elif s["phase"] == "done" and not s["finished_pushed"]:
                age = t - s["phase_at"]
                if not PUSH_FINISHED or s["background"] or age > FINISHED_MAX_AGE:
                    s["finished_pushed"] = True
                elif (locked and age >= LOCKED_AFTER) or (idle >= age - 2 and age >= FINISHED_UNSEEN_AFTER):
                    s["finished_pushed"] = True
                    if s["error"]:
                        title, body = f"{name_of[sid]} stopped", s["error"]
                    else:
                        title = f"{name_of[sid]} finished"
                        body = tail_text(s["last_msg"], 220) or "Waiting for your next message"
                        if sid in WAKERS:
                            body += "\nTap to reply from your phone."
                    out.append({"title": title, "body": body, "tag": sid, "badge": waiting,
                                "ts": int(s["phase_at"])})
        # Sessions Claude Code marks "waiting" that our hooks know nothing about.
        hooked = set()
        for sid, s in SESS.items():
            if s["pending"]:
                r = REG.get(sid)
                hooked.add(int(r["pid"]) if r else PID_OF_PPID.get(s.get("ppid")))
        for pid, rp in REG_PENDING.items():
            if rp["pushed"]:
                continue
            if pid in hooked:
                rp["pushed"] = True
                continue
            age = t - rp["since"]
            if (locked and age >= LOCKED_AFTER) or (idle >= age - 2 and age >= UNSEEN_AFTER) or age >= NAG_AFTER:
                rp["pushed"] = True
                r = REG_BY_PID.get(pid) or {}
                out.append({"title": f"{display_name(r, None)} needs you",
                            "body": "Waiting for your answer (a permission prompt or a question)",
                            "tag": r.get("sessionId") or str(pid), "badge": max(waiting, 1), "ts": int(rp["since"])})
    return out


def check_pushes():
    with LOCK:
        maybe = any((s["pending"] and not s["pending"]["pushed"]) or
                    (s["phase"] == "done" and not s["finished_pushed"]) for s in SESS.values()) \
                or any(not rp["pushed"] for rp in REG_PENDING.values())
    if not maybe:
        return
    idle, locked = presence(2.0)
    for payload in due_pushes(time.time(), idle, locked):
        send_push(payload)


def loop():
    while True:
        try:
            scan_registry()
            presence(2.5)  # also tells the phone whether requests wait for it (Mac locked) or not
            with LOCK:
                for sid in [k for k, v in STOP_ASKED.items() if time.time() - v > STOP_TTL]:
                    del STOP_ASKED[sid]
                waiting = list(OUTBOX)
            for sid in waiting:
                flush_outbox(sid)
            check_pushes()
            refresh_stats()
            refresh_agents()
            if time.time() - _pruned[0] > 3600:
                _pruned[0] = time.time()
                files.prune_cache()
        except Exception:
            log("loop error: " + traceback.format_exc(limit=3))
        time.sleep(3)


_pruned = [0.0]


# ---- Answering from the phone -------------------------------------------------------------------
# Everything here needs a phone set up with a passkey, and Face ID for each action.
# decide.sh holds Claude Code's permission requests, questions and plan approvals until you answer
# from the phone, whether or not the Mac is locked. Claude Code runs that hook alongside its own
# dialog (VS Code and the terminal alike) and goes with whichever answers first, so the Mac's dialog
# works as usual, and an answer from the phone closes it. Claude Code doesn't stop the hook when you
# answer on the Mac, so the server lets the request go once it sees that answer: the tool ran
# (PostToolUse), the turn or agent ended, Claude Code hung up, or the transcript has the call's
# result (a refusal with a note shows nowhere else). A background agent that can't show a dialog
# waits for the phone (Claude Code refuses its request at once when no hook answers). Messages
# work any time: after every turn, wake.sh waits in the background for one (an asyncRewake hook).
# Only interactive sessions take part, never scripts or `claude -p`. Checked against Claude Code 2.1.332:
#   permission   PermissionRequest decision allow / deny (a deny's message isn't taken as yours,
#                so a note you add goes through the outbox below)
#   question     allow with updatedInput.answers = {question text: answer}
#   plan         allow with the plan echoed back as updatedInput (a bare allow is ignored)
#   message      wake.sh exits 2 with it, which starts a new turn with it (asyncRewake). Claude
#                follows that. A working session keeps your messages queued until its turn ends.
#                Not used: PostToolUse additionalContext or a Stop hook "block" reason. Claude
#                (Haiku 5.5 in tests) declined both: it reads them as hook or tool output, not
#                as your words, and so as a possible prompt injection.
#   stop         PreToolUse deny + {"continue": false}; PostToolUse {"continue": false}
# Model, effort and Ultracode can't be changed from here: a running session takes those only from
# the window it runs in (VS Code sends them over its own connection to the session), and edits to
# the settings files reach new sessions only.

HOLD_MAX = 12 * 3600 - 120      # decide.sh gives up after 12 h; let requests go a little before that
WAKE_MAX = 7 * 86400 - 300      # wake.sh gives up after 7 days
STOP_TTL = 1800                 # a stop request nobody picked up within 30 min is dropped
MSG_PREFIX = "Message from the user, sent from their phone"
STOPPED_MSG = "The user stopped this session from their phone."
HOLDS = {}       # hold id -> a request waiting for an answer from the phone
OUTBOX = {}      # session id -> [{"id", "text", "at"}]: your messages waiting for Claude's turn to end
WAKERS = {}      # session id -> wake.sh waiting in the background, ready to start Claude with a message
STOP_ASKED = {}  # session id -> when you asked (from the phone) to stop it
PRESENCE = {"t": 0.0, "idle": 0.0, "locked": False}
PRESENCE_LOCK = threading.Lock()


def presence(max_age=2.0):
    """(seconds since the last keyboard/mouse input, screen locked?), at most max_age old."""
    with PRESENCE_LOCK:
        if time.time() - PRESENCE["t"] > max_age:
            idle, locked = mac_presence()
            PRESENCE.update(t=time.time(), idle=idle, locked=locked)
        return PRESENCE["idle"], PRESENCE["locked"]


def control_ready():
    return control.enabled() and control.paired() > 0


def interactive(sid, ppid=None):
    """A session you'd answer yourself (VS Code, terminal, desktop app), not a script."""
    with LOCK:
        r = REG.get(sid) or REG_BY_PID.get(PID_OF_PPID.get(ppid)) or REG_BY_PID.get(ppid)
    return bool(r) and r.get("kind", "interactive") == "interactive" and r.get("entrypoint") in WHERE_LABEL


def first_hold(sid):
    with LOCK:
        hs = [h for h in HOLDS.values() if h["sid"] == sid and h["state"] == "waiting"]
    return min(hs, key=lambda h: h["since"]) if hs else None


ANY = object()


def call_id(s, keys, agent):
    """The tool_use_id of the call a PermissionRequest is about (that event doesn't carry one): the
    latest call this agent started with the same tool and input."""
    calls = [c for c in s["inflight"].values() if c["keys"] & keys and c.get("agent") == agent]
    for c in sorted(calls, key=lambda c: c["t"], reverse=True):
        for k in c["keys"]:
            if k.startswith("id:"):
                return k[3:]
    return None


def result_file(tpath, sid, agent):
    """Where the result of an agent's tool call gets written: its own transcript, or the session's."""
    if not tpath or not agent:
        return tpath
    f = os.path.join(os.path.splitext(tpath)[0], "subagents", f"agent-{agent}.jsonl")
    return f if os.path.isfile(f) else agents.agent_file(tpath, sid, agent) or f


def file_size(path):
    try:
        return os.path.getsize(path)
    except (OSError, TypeError):
        return 0


def start_hold(sid, kind, ev):
    t = time.time()
    tool = ev.get("tool_name") or ""
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    agent = ev.get("agent_id")
    keys = tool_keys(ev)
    h = {"id": secrets.token_urlsafe(12), "sid": sid, "kind": kind, "tool": tool, "input": inp,
         "agent": agent, "since": t, "state": "waiting", "result": None, "event": threading.Event()}
    with LOCK:
        s = SESS.get(sid)
        if s is None:
            s = SESS[sid] = new_session(sid, t)
        # How to tell it was answered on the Mac: the call's id (from its PreToolUse) and where its
        # result will be written.
        tid = call_id(s, keys, agent)
        if tid:
            keys.add("id:" + tid)
        tpath = result_file(ev.get("transcript_path") or s.get("transcript"), sid, agent)
        h.update(keys=keys, tid=tid, tpath=tpath, tpos=file_size(tpath))
        HOLDS[h["id"]] = h
        if kind == "question":
            text, opts = question_of(inp)
        elif kind == "plan":
            plan = one_line(inp.get("plan"), 220)
            text, opts = "Plan ready for approval" + (f": {plan}" if plan else ""), []
        else:
            text, opts = tool_summary(tool, inp) or tool or "Claude needs your permission", []
        # Same keys as the tool call, so the usual PostToolUse / PermissionDenied clears it.
        p = new_pending(kind, text, keys | {"hold:" + h["id"]}, opts, agent)
        p["hold"] = h["id"]
        h["pending"] = p
        s["pending"] = p
        s["perm_req"] = None
    log(f"waiting for the phone: {kind} in {session_label(sid)}")
    return h


def settle(sid, why, keys=None, agent=ANY):
    """Let go of held requests that were answered on the Mac or can't be waiting any more (the
    phone's card goes away; decide.sh ends with nothing). Call with LOCK held."""
    for h in HOLDS.values():
        if h["sid"] != sid or h["state"] != "waiting":
            continue
        if (keys is not None and not h["keys"] & keys) or (agent is not ANY and h["agent"] != agent):
            continue
        h["state"], h["why"], h["gone"] = "released", why, True
        h["event"].set()


def answered_in_transcript(h):
    """True once the transcript has the held call's result, i.e. it was answered on the Mac. A
    refusal with a note runs no tool and ends no turn, so this is the only sign of one."""
    tid, path = h.get("tid"), h.get("tpath")
    if not tid or not path:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(h["tpos"])
            chunk = f.read(8 * 1024 * 1024)
    except OSError:
        return False
    end = chunk.rfind(b"\n") + 1  # whole lines only; the rest is read next time
    if not end and len(chunk) == 8 * 1024 * 1024:
        end = len(chunk)  # a line longer than this can't be the short result line we want
    h["tpos"] += end
    pat = h.setdefault("tid_re", re.compile(rb'"tool_use_id":\s*"' + re.escape(tid.encode()) + rb'"'))
    return any(pat.search(line) and b'"tool_result"' in line for line in chunk[:end].split(b"\n"))


def _hook_gone(conn):
    """decide.sh hung up: Claude Code stopped waiting for it (turn interrupted, session closed)."""
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        return bool(readable) and conn.recv(1, socket.MSG_PEEK) == b""
    except Exception:
        return True


def wait_hold(h, conn=None):
    """Block until the phone answers (returns the hook output), or until the request was answered on
    the Mac or can't wait any longer (None: Claude Code goes on with the Mac's answer or dialog)."""
    try:
        ticks = 0
        while not h["event"].wait(1.0):
            ticks += 1
            reason = ("it waited 12 hours" if time.time() - h["since"] > HOLD_MAX else
                      "answering from the phone is off" if not control_ready() else
                      "Claude Code stopped waiting" if conn is not None and _hook_gone(conn) else
                      "it was answered on the Mac" if ticks % 2 == 0 and answered_in_transcript(h) else None)
            if reason:
                with LOCK:
                    if h["state"] == "waiting":
                        h["state"], h["why"] = "released", reason
                        # Over (no card), or still waiting on the Mac's dialog only (a read-only card)
                        h["gone"] = reason in ("Claude Code stopped waiting", "it was answered on the Mac")
                break
        if h["state"] == "answered":
            return h["result"]
        log(f"{h['kind']} in {session_label(h['sid'])} stopped waiting for the phone: {h.get('why')}")
        return None
    finally:
        with LOCK:
            HOLDS.pop(h["id"], None)
            s = SESS.get(h["sid"])
            p = s and s["pending"]
            if p and p.get("hold") == h["id"]:
                if h["state"] == "answered" or h.get("gone"):
                    s["pending"] = None
                else:
                    p.pop("hold", None)  # only the Mac's dialog now
            if s and s["pending"] is None:
                nxt = first_hold(h["sid"])  # another request of this session still waiting
                if nxt:
                    s["pending"] = nxt["pending"]


def resolve(hid, result):
    """Answer a held request. Returns the hold, or None if it isn't waiting any more."""
    with LOCK:
        h = HOLDS.get(hid)
        if not h or h["state"] != "waiting":
            return None
        h["state"], h["result"] = "answered", result
    h["event"].set()
    return h


def perm_out(decision):
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}


def decide(ev, conn=None, ppid=None):
    """decide.sh (PermissionRequest): the phone's answer as hook output, or None to carry on as usual."""
    sid = ev.get("session_id")
    cwd = str(ev.get("cwd") or "")
    if not sid or cwd.startswith(REFRESH_DIR) or ev.get("hook_event_name") != "PermissionRequest":
        return None
    with LOCK:
        asked = STOP_ASKED.pop(sid, None)
    if asked:
        return perm_out({"behavior": "deny", "message": STOPPED_MSG, "interrupt": True})
    if not (control_ready() and interactive(sid, ppid)):
        return None
    h = start_hold(sid, {"AskUserQuestion": "question", "ExitPlanMode": "plan"}.get(ev.get("tool_name"), "permission"), ev)
    return wait_hold(h, conn)


def queue_message(sid, text):
    """A message for a working session: wake.sh starts the next turn with it once this one ends."""
    with LOCK:
        OUTBOX.setdefault(sid, []).append({"id": secrets.token_urlsafe(6), "text": text, "at": time.time()})


def phone_words(texts, prefix=True):
    """Your messages as Claude reads them. Without `prefix`, the first one leaves its label to the hook
    (wake.sh's rewakeMessage puts it in front)."""
    out = "\n\n".join(f"{MSG_PREFIX}: {x}" for x in texts)
    return out if prefix else out[len(MSG_PREFIX) + 2:]


def quick_decision(ev):
    """hook.sh: stop the session if you asked to from the phone (PreToolUse, PostToolUse), and show
    your message where you can see it on the Mac (UserPromptSubmit)."""
    sid = ev.get("session_id")
    name = ev.get("hook_event_name")
    if not sid or name not in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit"):
        return None
    if name == "UserPromptSubmit":
        # A turn wake.sh started: Claude Code shows only the notification's summary line ("Message
        # from your phone"), and VS Code can't open it, so show the words themselves too. A
        # systemMessage is shown to you and is not added to what Claude reads. Claude Code puts
        # "UserPromptSubmit says: " before every line of it, so it goes on one line.
        prompt = str(ev.get("prompt") or "")
        said = split_phone(prompt) if prompt.lstrip().startswith("<task-notification>") else []
        return {"systemMessage": " · ".join(one_line(x, 600) for x in said)} if said else None
    if name == "Stop":
        with LOCK:
            STOP_ASKED.pop(sid, None)  # the turn is over anyway
        return None
    sub = bool(ev.get("agent_id"))  # inside a subagent: deny its tools, but leave the stop for the main thread
    with LOCK:
        asked = STOP_ASKED.get(sid) if sub else STOP_ASKED.pop(sid, None)
    if not asked:
        return None
    out = {"continue": False, "stopReason": "Stopped from your phone"}
    if name == "PreToolUse":
        out["hookSpecificOutput"] = {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                     "permissionDecisionReason": STOPPED_MSG}
    return out


def session_alive(sid, ppid=None):
    """True while the session's Claude Code process is running."""
    with LOCK:
        r = REG.get(sid)
        ppid = ppid or (SESS.get(sid) or {}).get("ppid")
    if r:
        return pid_alive(int(r["pid"]))
    return bool(ppid) and pid_alive(ppid)


def wake(ev, conn=None, ppid=None):
    """wake.sh (Stop, asyncRewake): wait in the background for a message from the phone. Returns
    what to start Claude with, or None to exit quietly (another turn ended since, the session closed,
    answering from the phone is off, or 7 days passed)."""
    sid = ev.get("session_id")
    cwd = str(ev.get("cwd") or "")
    if not sid or cwd.startswith(REFRESH_DIR) or not control_ready():
        return None
    if not interactive(sid, ppid):
        scan_registry()  # a session that started a moment ago may not be in our copy of the registry yet
        if not interactive(sid, ppid):
            return None
    w = {"sid": sid, "since": time.time(), "text": None, "closed": False, "event": threading.Event()}
    with LOCK:
        old = WAKERS.get(sid)
        WAKERS[sid] = w
        if old:
            old["closed"] = True  # a newer turn ended: that one's wait is over
    if old:
        old["event"].set()
    flush_outbox(sid)  # messages that missed the turn they were sent during
    try:
        while not w["event"].wait(1.0):
            if (time.time() - w["since"] > WAKE_MAX or not control_ready()
                    or (conn is not None and _hook_gone(conn)) or not session_alive(sid, ppid)):
                with LOCK:
                    if w["text"] is None:
                        w["closed"] = True
                break
        return w["text"]
    finally:
        with LOCK:
            if WAKERS.get(sid) is w:
                del WAKERS[sid]


def wake_with(sid, texts):
    """Start a finished or idle session with your messages. False if nothing is waiting for one."""
    with LOCK:
        w = WAKERS.get(sid)
        if not w or w["closed"] or w["text"] is not None:
            return False
        w["text"] = phone_words(texts, prefix=False)
        del WAKERS[sid]
        s = SESS.get(sid)
        if s:
            s.update(phase="working", phase_at=time.time(), pending=None, inflight={}, error="",
                     finished_pushed=False, turn_out_base=None)
    w["event"].set()
    return True


def drop_waker(sid):
    with LOCK:
        w = WAKERS.pop(sid, None)
        if w and w["text"] is None:
            w["closed"] = True
    if w:
        w["event"].set()


def flush_outbox(sid):
    """Queued messages for a session that is no longer working (its turn ended without taking them,
    e.g. it was interrupted): start it with them."""
    with LOCK:
        s, r = SESS.get(sid), REG.get(sid)
        if not OUTBOX.get(sid) or sid not in WAKERS or not s or s["pending"]:
            return
        status = (r or {}).get("status")  # Claude Code's own word first: an interrupted turn has no Stop
        if status in REG_WORKING | REG_WAITING or (not status and s["phase"] == "working"):
            return
        items = OUTBOX.pop(sid)
    if not wake_with(sid, [x["text"] for x in items]):
        with LOCK:
            OUTBOX[sid] = items + OUTBOX.get(sid, [])


def session_label(sid):
    with LOCK:
        return display_name(REG.get(sid), SESS.get(sid))


def session_row(sid):
    return next((r for r in snapshot()["sessions"] if sid and sid in (r["id"], r["hid"])), None)


def hold_summary(h):
    if h["kind"] == "question":
        return question_of(h["input"])[0]
    if h["kind"] == "plan":
        return "Plan: " + one_line(h["input"].get("plan"), 200)
    return tool_summary(h["tool"], h["input"]) or h["tool"]


def hold_view(h):
    """What the phone needs to answer a held request."""
    v = {"id": h["id"], "kind": h["kind"]}
    inp = h["input"]
    if h["kind"] == "question":
        v["questions"] = [{"question": str(q.get("question") or ""), "header": str(q.get("header") or ""),
                           "multiSelect": bool(q.get("multiSelect")),
                           "options": [{"label": str(o.get("label") or ""), "description": str(o.get("description") or "")}
                                       for o in q.get("options") or [] if isinstance(o, dict)]}
                          for q in inp.get("questions") or [] if isinstance(q, dict)]
    elif h["kind"] == "plan":
        v["plan"] = str(inp.get("plan") or "")[:30000].replace(HOME, "~")
    elif h["kind"] == "permission":
        if isinstance(inp.get("command"), str):
            code = inp["command"]
        elif isinstance(inp.get("file_path"), str):
            code = inp["file_path"]
            if isinstance(inp.get("old_string"), str) or isinstance(inp.get("new_string"), str):
                code += "\n\n- " + str(inp.get("old_string") or "")[:1500] + "\n+ " + str(inp.get("new_string") or "")[:1500]
            elif isinstance(inp.get("content"), str):
                code += "\n\n" + inp["content"][:3000]
        else:
            code = json.dumps(inp, indent=1, ensure_ascii=False)[:4000]
        v.update(tool=h["tool"], code=code[:6000].replace(HOME, "~"),
                 note=one_line(inp.get("description"), 300) if isinstance(inp.get("description"), str) else "")
    return v


def clean_answers(raw, inp):
    if not isinstance(raw, dict):
        raise ValueError("Pick an answer first.")
    out = {}
    for q in inp.get("questions") or []:
        if not isinstance(q, dict):
            continue
        key = str(q.get("question") or "")
        v = raw.get(key)
        if isinstance(v, list):  # multiple choice: Claude Code joins the picks with commas
            v = ", ".join(str(x).strip() for x in v if str(x).strip())
        v = str(v or "").strip()
        if not v:
            raise ValueError("Answer every question first.")
        out[key] = v[:2000]
    if not out:
        raise ValueError("There's no question to answer.")
    return out


def apply_action(b, device):
    """Do what the phone asked; Face ID was already checked. Returns a short message for the phone."""
    act = b.get("action")
    who = device.get("name") or "phone"
    text = str(b.get("text") or "").strip()[:12000]  # feedback on a file may quote parts of it
    if act == "forget":
        control.remove_passkeys(device["id"])
        control.audit("phone removed", device=who)
        return "This phone can no longer answer."
    if act in ("allow", "deny", "answer"):
        with LOCK:
            h = HOLDS.get(str(b.get("hold") or ""))
        if not h or h["state"] != "waiting":
            raise ValueError("That request isn't waiting any more.")
        if act == "allow":
            if h["kind"] == "question":
                raise ValueError("Pick an answer instead.")
            dec = {"behavior": "allow"}
            if h["kind"] == "plan":
                dec["updatedInput"] = h["input"]  # a plan approval only counts with the plan echoed back
            out, msg = perm_out(dec), "Plan approved" if h["kind"] == "plan" else "Allowed"
        elif act == "answer":
            if h["kind"] != "question":
                raise ValueError("This request isn't a question.")
            answers = clean_answers(b.get("answers"), h["input"])
            out, msg = perm_out({"behavior": "allow", "updatedInput": {**h["input"], "answers": answers}}), "Answer sent"
            text = "; ".join(f"{k} → {v}" for k, v in answers.items())
        else:
            out, msg = perm_out({"behavior": "deny", "message": "The user said no, from their phone."}), "Denied"
        if not resolve(h["id"], out):
            raise ValueError("That request isn't waiting any more.")
        if act == "deny" and text:
            queue_message(h["sid"], text)  # Claude takes a deny's own message as untrusted
            msg = "Denied. Claude gets your note when this turn ends."
        control.audit(act, session=session_label(h["sid"]), request=hold_summary(h), note=text[:300], device=who)
        return msg
    row = session_row(str(b.get("session") or ""))
    if not row:
        raise ValueError("That session isn't running.")
    sid = row["hid"]
    if act == "send":
        if not text:
            raise ValueError("Type a message first.")
        if not interactive(sid):
            raise ValueError("Messages from the phone go to interactive sessions only, not scripts.")
        if row["state"] == "working":
            queue_message(sid, text)
            msg = "Queued. Claude reads it when it finishes what it's doing."
        elif row["state"] == "needs_you":
            raise ValueError("Claude is waiting for your answer to a request first.")
        elif wake_with(sid, [text]):
            msg = "Sent. Claude is on it."
        else:
            raise ValueError("This session can't take a message from the phone yet. It can once its next reply finishes.")
        control.audit("message", session=row["name"], note=text[:300], device=who)
        return msg
    if act == "unqueue":
        qid = str(b.get("item") or "")
        with LOCK:
            items = OUTBOX.get(sid) or []
            keep = [x for x in items if x["id"] != qid]
            if len(keep) == len(items):
                raise ValueError("Claude already has that message.")
            if keep:
                OUTBOX[sid] = keep
            else:
                OUTBOX.pop(sid, None)
        control.audit("message withdrawn", session=row["name"], device=who)
        return "Removed from the queue"
    if act == "stop":
        with LOCK:
            hs = [x for x in HOLDS.values() if x["sid"] == sid and x["state"] == "waiting"]
            dropped = len(OUTBOX.pop(sid, None) or [])
            if not hs:
                if row["state"] != "working":
                    raise ValueError("This session isn't working.")
                STOP_ASKED[sid] = time.time()
        for x in hs:
            resolve(x["id"], perm_out({"behavior": "deny", "message": STOPPED_MSG, "interrupt": True}))
        control.audit("stop", session=row["name"], device=who)
        msg = "Stopped" if hs else "Stopping at its next step"
        return msg + (f". Your {'queued message was' if dropped == 1 else 'queued messages were'} dropped." if dropped else "")
    raise ValueError("Unknown action.")


# ---- Web Push ----------------------------------------------------------------------------------

def ensure_vapid():
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from py_vapid import Vapid01
    if not os.path.exists(VAPID_PEM):
        v = Vapid01()
        v.generate_keys()
        v.save_key(VAPID_PEM)
        os.chmod(VAPID_PEM, 0o600)
        log("created a new VAPID key")
    v = Vapid01.from_file(VAPID_PEM)
    raw = v.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


SUBS_LOCK = threading.Lock()


def load_subs():
    try:
        with open(SUBS_FILE) as fh:
            subs = json.load(fh)
        return subs if isinstance(subs, list) else []
    except Exception:
        return []


def save_subs(subs):
    tmp = SUBS_FILE + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(subs, fh, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SUBS_FILE)


def add_sub(sub):
    if not (isinstance(sub, dict) and str(sub.get("endpoint", "")).startswith("https://")
            and isinstance(sub.get("keys"), dict) and sub["keys"].get("p256dh") and sub["keys"].get("auth")):
        raise ValueError("not a push subscription")
    clean = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}}
    with SUBS_LOCK:
        subs = [s for s in load_subs() if s.get("endpoint") != clean["endpoint"]]
        subs.append(clean)
        save_subs(subs[-10:])


def remove_subs(endpoints):
    with SUBS_LOCK:
        save_subs([s for s in load_subs() if s.get("endpoint") not in set(endpoints)])


def send_push(payload, subs=None):
    try:
        from pywebpush import WebPushException, webpush
    except Exception as e:
        log(f"push skipped, pywebpush missing: {e}")
        return [{"ok": False, "error": "pywebpush is not installed"}]
    subs = load_subs() if subs is None else subs
    results, dead = [], []
    for sub in subs:
        try:
            r = webpush(subscription_info=sub, data=json.dumps(payload), vapid_private_key=VAPID_PEM,
                        vapid_claims={"sub": VAPID_SUB}, ttl=6 * 3600, headers={"Urgency": "high"},
                        timeout=15)
            results.append({"ok": True, "status": getattr(r, "status_code", None)})
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            text = (getattr(e.response, "text", "") or "")[:200]
            if code in (404, 410):
                dead.append(sub.get("endpoint"))
            results.append({"ok": False, "status": code, "error": (text or str(e))[:200]})
        except Exception as e:
            results.append({"ok": False, "error": repr(e)[:200]})
    if dead:
        remove_subs(dead)
    log(f"push {payload.get('title')!r}: {results or 'no subscribers'}")
    return results


# ---- HTTP ---------------------------------------------------------------------------------------

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon-180.png": ("icon-180.png", "image/png"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "/doc.css": ("doc.css", "text/css; charset=utf-8"),
}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
# A file opened as is (an HTML page, an SVG, text): shown with nothing able to run or load.
SANDBOX_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:"


def host_ok(handler, app):
    """Only requests addressed to this Mac by name: 127.0.0.1 / localhost, and for the app server
    also your Tailscale name (*.ts.net, through `tailscale serve`). A web page on this Mac that
    points a name of its own at 127.0.0.1 (DNS rebinding) is refused."""
    host = (handler.headers.get("Host") or "").strip().lower()
    name = host[1:host.find("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
    return name in ("127.0.0.1", "localhost", "::1") or (app and name.endswith(".ts.net"))


def from_browser(handler):
    """A request that a web page made: browsers send these headers, and the hook scripts' curl never does. The hook
    port refuses them, so that no page open on this Mac can send it hook events, even ones that need no preflight."""
    return any(handler.headers.get(h) for h in ("Origin", "Sec-Fetch-Site", "Sec-Fetch-Mode"))


def ids_ok(ev):
    """A hook event's session and agent ids are safe to use in paths."""
    return all(v is None or (isinstance(v, str) and ID_RE.match(v)) for v in (ev.get("session_id"), ev.get("agent_id")))


def drain(handler, limit=65536):
    """Read the body of a request that is refused (up to `limit` bytes), so the client gets the
    answer: closing the connection with its body unread would reset it instead."""
    try:
        n = int(handler.headers.get("Content-Length") or 0)
        if 0 < n <= limit:
            handler.rfile.read(n)
    except (ValueError, OSError):
        pass


class AppHandler(BaseHTTPRequestHandler):
    server_version = "ClaudeWatch"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def send_body(self, code, body, ctype, cache="no-cache", csp=CSP, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200):
        self.send_body(code, json.dumps(obj).encode(), "application/json", "no-store")

    def send_file(self, real, kind):
        """A file as is, streamed: pictures for the viewer, or a document for iOS's own viewer."""
        size = os.path.getsize(real)
        ctype = files.mime(real)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Disposition", "inline; filename*=UTF-8''" + quote(os.path.basename(real)))
        if kind in files.TEXT_KINDS or real.lower().endswith(".svg"):
            self.send_header("Content-Security-Policy", SANDBOX_CSP)
        self.end_headers()
        with open(real, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def do_GET(self):
        if not host_ok(self, app=True):
            return self.send_json({"error": "forbidden"}, 403)
        path = urlparse(self.path).path
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        try:
            if path == "/api/files":  # the files a session used or mentioned, and recent documents in its folder
                res = files_list(q.get("id", ""))
                return self.send_json(res) if res is not None else self.send_json({"error": "no transcript"}, 404)
            if path == "/api/file":  # one file for the viewer (or "unchanged" when v= still matches)
                return self.send_json(file_view(q.get("id", ""), q.get("path"), q.get("v")))
            if path == "/api/raw":  # a file as is (pictures, or a document to open in iOS's own viewer)
                _, real, kind, _, _ = file_meta(q.get("id", ""), q.get("path"))
                return self.send_file(real, kind)
            if path == "/api/pdf":  # one PDF page as a picture
                _, real, kind, st, _ = file_meta(q.get("id", ""), q.get("path"))
                if kind != "pdf":
                    raise files.Refused("That isn't a PDF.", 415)
                body, ctype = files.pdf_page(real, st, int(q.get("page") or 0), int(q.get("w") or 1200))
                return self.send_body(200, body, ctype, "private, max-age=86400", csp=None)
            if path == "/api/agents":  # agents and background commands the session started
                sid = q.get("id", "")
                tpath = transcript_path(sid)
                if not tpath:
                    return self.send_json({"error": "no transcript"}, 404)
                return self.send_json(agents.view(tpath, sid, session_alive(sid), INFLIGHT.get(sid)))
            if path == "/api/task":  # the end of a background command's output
                sid = q.get("id", "")
                tpath = transcript_path(sid)
                text = agents.task_output(tpath, sid, q.get("task", "")) if tpath else None
                return self.send_json({"text": text}) if text is not None else self.send_json({"error": "no such command"}, 404)
        except files.Refused as e:
            return self.send_json({"error": str(e)}, e.code)
        except (ValueError, OSError) as e:
            return self.send_json({"error": "Couldn't read that: " + str(e)[:200]}, 400)
        if path == "/api/state":
            snap = snapshot()
            key = (parse_qs(urlparse(self.path).query).get("key") or [""])[0]
            if key:  # is the passkey this phone remembers still set up here?
                snap["control"]["mine"] = any(k.get("id") == key for k in control.passkeys())
            # Someone is looking: keep the plan numbers within ~5 minutes.
            if snap["plan"] and time.time() - max(r["as_of"] for r in snap["plan"]) > 300:
                request_usage_refresh(min_gap=300)
            snap["plan_refreshing"] = _refresh["running"]
            return self.send_json(snap)
        if path == "/api/vapid-public-key":
            return self.send_json({"key": VAPID_PUBLIC})
        if path == "/api/history":
            try:
                res = history(q.get("id", ""), before=q.get("before"), since=q.get("since"),
                              limit=max(10, min(int(q.get("limit") or 120), 400)), agent=q.get("agent"))
            except ValueError:
                return self.send_json({"error": "bad request"}, 400)
            return self.send_json(res) if res is not None else self.send_json({"error": "no transcript"}, 404)
        if path in STATIC:
            name, ctype = STATIC[path]
            try:
                with open(os.path.join(WEB, name), "rb") as fh:
                    body = fh.read()
            except OSError:
                return self.send_json({"error": "missing file"}, 404)
            return self.send_body(200, body, ctype, "max-age=86400" if name.endswith(".png") else "no-cache")
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if not host_ok(self, app=True) or not (self.headers.get("Content-Type", "").startswith("application/json")
                and (not origin or urlparse(origin).netloc == host)):
            drain(self)
            return self.send_json({"error": "forbidden"}, 403)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 65536)) or b"{}") if n else {}
        except Exception:
            return self.send_json({"error": "bad json"}, 400)
        try:
            if path == "/api/subscribe":
                add_sub(body)
                return self.send_json({"ok": True})
            if path == "/api/unsubscribe":
                remove_subs([body.get("endpoint")])
                return self.send_json({"ok": True})
            if path == "/api/refresh-usage":
                return self.send_json({"started": request_usage_refresh(min_gap=60)})
            if path == "/api/test":
                res = send_push({"title": "Claude Watch", "body": "Test notification. You're all set.",
                                 "tag": "test", "ts": int(time.time())})
                return self.send_json({"results": res})
            # Answering from the phone. Setup needs a one-time code from the Mac (./ctl.sh pair);
            # every action needs a fresh Face ID confirmation with the passkey made at setup.
            if path == "/api/control/setup/begin":
                token, options = control.begin_setup(body.get("code"))
                return self.send_json({"token": token, "options": options})
            if path == "/api/control/setup/finish":
                key = control.finish_setup(body.get("token"), body.get("credential"), body.get("name"))
                return self.send_json({"ok": True, "id": key["id"], "name": key["name"]})
            if path in ("/api/control/challenge", "/api/control/act"):
                if not control.enabled():
                    raise control.Refused("Answering from the phone is turned off on the Mac (./ctl.sh control on).")
                if path == "/api/control/challenge":
                    cid, options = control.new_challenge()
                    return self.send_json({"id": cid, "options": options})
                device = control.verify(body.get("challenge"), body.get("credential"))
                return self.send_json({"ok": True, "message": apply_action(body, device)})
        except control.Refused as e:
            return self.send_json({"error": str(e)}, 403)
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        except Exception:
            log(f"POST {path} failed: " + traceback.format_exc(limit=3))
            return self.send_json({"error": "Something went wrong on the Mac. See ./ctl.sh logs."}, 500)
        self.send_json({"error": "not found"}, 404)


class HookHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        if not host_ok(self, app=False) or from_browser(self):
            drain(self)
            self.send_response(403)
            self.end_headers()
            return
        url = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if 0 < n <= 64 * 1024 * 1024 else b""
        out = None
        try:
            ppid = int((parse_qs(url.query).get("ppid") or ["0"])[0] or 0) or None
            if url.path == "/pair":  # ./ctl.sh pair: a one-time code for setting up a phone
                out = {"code": control.new_pairing_code(), "minutes": control.PAIR_TTL // 60}
            elif not ids_ok(ev := json.loads(raw or b"{}")):
                log("hook event ignored: a session or agent id of an unexpected form")
            elif url.path == "/decide":  # decide.sh: may wait (hours) for the phone's answer
                out = decide(ev, self.connection, ppid)
            elif url.path == "/wake":  # wake.sh: waits (days) in the background for a message from the phone
                out = wake(ev, self.connection, ppid)
            else:  # hook.sh: every event; answers only to stop a session or hand it your messages
                on_hook(ev, ppid)
                out = quick_decision(ev)
        except Exception:
            log("bad hook event: " + traceback.format_exc(limit=2))
        try:
            if out is None:
                self.send_response(204)
                self.end_headers()
            else:
                # wake.sh gets plain text (it hands it to Claude as is); the others get hook JSON.
                body = out.encode() if isinstance(out, str) else json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8" if isinstance(out, str) else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        except OSError:
            if isinstance(out, str):  # wake.sh went away just as your message came: keep it for later
                log("a message from the phone missed its session; it is queued again")
                with LOCK:
                    OUTBOX.setdefault(ev["session_id"], []).insert(0, {"id": secrets.token_urlsafe(6),
                                                                      "text": out, "at": time.time()})

    def do_GET(self):
        if not host_ok(self, app=False) or from_browser(self) or urlparse(self.path).path != "/debug":
            self.send_response(404)
            self.end_headers()
            return
        with LOCK:
            data = {"recent": RECENT[-60:], "sessions": {
                sid: {k: v for k, v in s.items() if k not in ("inflight", "last_msg")}
                | {"inflight": [c["summary"] for c in s["inflight"].values()]}
                for sid, s in SESS.items()},
                "waiting_for_a_message": {sid: round(w["since"]) for sid, w in WAKERS.items()},
                "queued": {sid: len(items) for sid, items in OUTBOX.items()}}
        body = json.dumps(data, indent=1, default=lambda o: sorted(o) if isinstance(o, set) else str(o)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        """Bind without HTTPServer's reverse DNS lookup of 127.0.0.1 (socket.getfqdn), which nothing here uses
        and which can stall for many seconds when DNS is slow or the Mac is offline at login."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def serve(port, handler):
    srv = Server(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    global VAPID_PUBLIC
    os.makedirs(DATA, exist_ok=True)
    VAPID_PUBLIC = ensure_vapid()
    load_inflight()
    serve(HOOK_PORT, HookHandler)
    serve(APP_PORT, AppHandler)
    log(f"Claude Watch up: app http://127.0.0.1:{APP_PORT}  hooks http://127.0.0.1:{HOOK_PORT}")
    loop()


if __name__ == "__main__":
    main()
