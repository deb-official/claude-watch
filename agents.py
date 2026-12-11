"""Agents and background commands a session started, read from Claude Code's own files (Claude Watch).

Checked against Claude Code 2.1.332:
  * An agent starts as an Agent (formerly Task) tool call in the session's transcript. A foreground
    agent's tool result comes back when it ends; a background one's comes back at once with
    toolUseResult {status: "async_launched", agentId}, and Claude Code later adds a
    <task-notification> to the conversation when it ends.
  * Each agent's own conversation is <transcript dir>/<session id>/subagents/agent-<id>.jsonl, next
    to agent-<id>.meta.json {agentType, description, toolUseId, model, finished, ...}.
  * A background command is a Bash (or Monitor) call with run_in_background; its tool result has
    toolUseResult.backgroundTaskId, its output goes to <tmp>/claude-<uid>/<project>/<session id>/
    tasks/<id>.output, and a <task-notification> marks its end.
"""

import glob
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime

LOCK = threading.Lock()
INDEX = {}   # transcript path -> what its session started (read incrementally)
ACTIVITY = {}  # agent transcript path -> its tool count and latest step (read incrementally)
METAS = {}   # subagents dir -> (dir mtime, {agent id: meta})
HINT = re.compile(rb'"name":\s*"(?:Agent|Task|Monitor|TaskStop|KillShell|KillBash)"|run_in_background|'
                  rb'backgroundTaskId|<task-notification>|"agentId"')
NOTE_STATUS = {"completed": "done", "failed": "failed", "killed": "stopped", "stopped": "stopped",
               "cancelled": "stopped", "error": "failed"}
TASK_ID = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r(?!\n)")


def _epoch(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text") or "" for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def step(name, inp):
    """'Bash: pytest -q' — one line for a tool call."""
    if isinstance(inp, dict):
        for k in ("description", "command", "file_path", "notebook_path", "path", "url", "pattern",
                  "query", "skill", "prompt"):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return f"{name}: {' '.join(v.split())[:160]}"
    return name or ""


def _blank():
    return {"offset": 0, "agents": {}, "tasks": {}, "bg": {}, "out_dir": None}


def _note(d, st):
    kind, ts = d.get("type"), _epoch(d.get("timestamp"))
    content = (d.get("message") or {}).get("content")
    if kind == "assistant" and isinstance(content, list):
        for c in content:
            if not isinstance(c, dict) or c.get("type") != "tool_use":
                continue
            name, inp, tuid = c.get("name"), c.get("input") if isinstance(c.get("input"), dict) else {}, c.get("id")
            if name in ("Agent", "Task"):
                st["agents"][tuid] = {
                    "tuid": tuid, "id": None, "description": str(inp.get("description") or "Agent")[:200],
                    "type": str(inp.get("subagent_type") or "general-purpose")[:80], "model": str(inp.get("model") or "")[:60],
                    "background": bool(inp.get("run_in_background")), "prompt": str(inp.get("prompt") or "")[:6000],
                    "started": ts, "ended": None, "status": "running", "summary": ""}
            elif inp.get("run_in_background") or name == "Monitor":
                st["bg"][tuid] = {"tool": name, "description": str(inp.get("description") or "")[:200],
                                  "command": str(inp.get("command") or inp.get("script") or "")[:1000], "started": ts}
            elif name in ("TaskStop", "KillShell", "KillBash"):  # Claude stopped a background command or agent
                tid = str(inp.get("task_id") or inp.get("shell_id") or inp.get("id") or "")
                target = st["tasks"].get(tid) or next((a for a in st["agents"].values() if tid and a["id"] == tid), None)
                if target and target["status"] == "running":
                    target.update(status="stopped", ended=ts)
    elif kind == "user":
        tur = d.get("toolUseResult") if isinstance(d.get("toolUseResult"), dict) else {}
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict) or c.get("type") != "tool_result":
                continue
            tuid = c.get("tool_use_id")
            a = st["agents"].get(tuid)
            if a:
                a["id"] = tur.get("agentId") or a["id"]
                if tur.get("outputFile"):
                    st["out_dir"] = os.path.dirname(str(tur["outputFile"]))
                if tur.get("status") == "async_launched" or tur.get("isAsync"):
                    a["background"] = True
                else:  # a foreground agent ended
                    a.update(status="failed" if c.get("is_error") else "done", ended=ts,
                             summary=_text(c.get("content"))[:2000])
                continue
            b = st["bg"].pop(tuid, None)
            if b:
                tid = tur.get("backgroundTaskId") or tur.get("taskId") or tur.get("shellId")
                if tid:
                    st["tasks"][str(tid)] = {**b, "id": str(tid), "tuid": tuid, "ended": None, "summary": "",
                                             "status": "failed" if c.get("is_error") else "running"}
        text = _text(content)
        if "<task-notification>" in text:
            for blk in re.findall(r"<task-notification>(.*?)</task-notification>", text, re.S):
                def tag(k, blk=blk):
                    m = re.search(rf"<{k}>(.*?)</{k}>", blk, re.S)
                    return m.group(1).strip() if m else ""
                tid, out = tag("task-id"), tag("output-file")
                if out:
                    st["out_dir"] = os.path.dirname(out)
                target = st["tasks"].get(tid) or st["agents"].get(tag("tool-use-id")) or next(
                    (a for a in st["agents"].values() if tid and a["id"] == tid), None)
                if target and tag("status"):
                    target.update(status=NOTE_STATUS.get(tag("status").lower(), "done"), ended=ts,
                                  summary=(tag("result") or tag("summary"))[:2000])


def update(tpath):
    """What the session started so far; reads only what was added to the transcript since last time."""
    with LOCK:
        try:
            size = os.path.getsize(tpath)
        except OSError:
            return _blank()
        st = INDEX.get(tpath)
        if st is None or size < st["offset"]:
            st = INDEX[tpath] = _blank()
        with open(tpath, "rb") as f:
            f.seek(st["offset"])
            carry = b""
            while st["offset"] + len(carry) < size:
                chunk = f.read(min(8 << 20, size - st["offset"] - len(carry)))
                if not chunk:
                    break
                data = carry + chunk
                end = data.rfind(b"\n") + 1
                for raw in data[:end].split(b"\n"):
                    if raw and HINT.search(raw):
                        try:
                            _note(json.loads(raw), st)
                        except Exception:
                            pass
                st["offset"] += end
                carry = data[end:]
        return {"agents": {k: dict(v) for k, v in st["agents"].items()},
                "tasks": {k: dict(v) for k, v in st["tasks"].items()}, "out_dir": st["out_dir"]}


def subagents_dir(tpath, sid):
    return os.path.join(os.path.dirname(tpath), sid, "subagents")


def metas(tpath, sid):
    """{agent id: meta (+ "file")} from the session's subagents folder."""
    d = subagents_dir(tpath, sid)
    try:
        mt = os.path.getmtime(d)
    except OSError:
        return {}
    hit = METAS.get(d)
    if hit and hit[0] == mt and not any(not m.get("finished") for m in hit[1].values()):
        return hit[1]
    out = {}
    for f in glob.glob(os.path.join(d, "agent-*.meta.json")):
        aid = os.path.basename(f)[len("agent-"):-len(".meta.json")]
        try:
            with open(f) as fh:
                m = json.load(fh)
        except (OSError, ValueError):
            m = {}
        m["file"] = os.path.join(d, f"agent-{aid}.jsonl")
        out[aid] = m
    METAS[d] = (mt, out)
    return out


def activity(path):
    """{tools, last, last_at, say} for an agent's own transcript (incremental)."""
    with LOCK:
        try:
            size, mt = os.path.getsize(path), os.path.getmtime(path)
        except OSError:
            return {}
        st = ACTIVITY.get(path)
        if st is None or size < st["offset"]:
            st = ACTIVITY[path] = {"offset": 0, "tools": 0, "last": "", "say": "", "report": ""}
        if size > st["offset"]:
            with open(path, "rb") as f:
                f.seek(st["offset"])
                data = f.read(size - st["offset"])
            end = data.rfind(b"\n") + 1
            for raw in data[:end].split(b"\n"):
                if b'"assistant"' not in raw[:600]:
                    continue
                try:
                    d = json.loads(raw)
                except Exception:
                    continue
                for c in (d.get("message") or {}).get("content") or []:
                    if not isinstance(c, dict):
                        continue
                    if c.get("type") == "tool_use":
                        st["tools"] += 1
                        st["last"] = step(c.get("name"), c.get("input"))
                        if c.get("name") == "SubagentHandback":
                            st["report"] = str((c.get("input") or {}).get("message") or "")[:2000]
                    elif c.get("type") in ("text", "thinking"):
                        said = (c.get("text") if c.get("type") == "text" else c.get("thinking")) or ""
                        if said.strip():
                            st["say"] = " ".join(said.split())[:400]
            st["offset"] += end
        return {"tools": st["tools"], "last": st["last"], "say": st["say"], "report": st["report"], "last_at": mt}


OPEN = {}  # tasks folder -> (when looked, ids of the commands whose output file is still open)


def open_outputs(out_dir, max_age=30):
    """Commands still running: a running command's output file is held open (by the shell writing it
    and by Claude Code). Asked of lsof at most every max_age seconds; None if that can't be told."""
    hit = OPEN.get(out_dir)
    if hit and time.time() - hit[0] < max_age:
        return hit
    if not os.path.isdir(out_dir):
        return None
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-Fn", "+D", out_dir], capture_output=True,
                             text=True, timeout=10).stdout
    except Exception:
        return None
    ids = {os.path.basename(ln[1:])[:-len(".output")] for ln in out.splitlines()
           if ln.startswith("n") and ln.endswith(".output")}
    OPEN[out_dir] = (time.time(), ids)
    return OPEN[out_dir]


def view(tpath, sid, alive, live=None):
    """Agents and background commands for the phone: running ones first, then newest first.
    `live` is what Claude Code said was still in flight when the session's last turn ended (the
    Stop hook's background_tasks): anything started before then and not in that list has ended,
    even if no notice of it reached the transcript."""
    st = update(tpath)
    live_ids = set(live["ids"]) if live else None

    def ended(x):
        return live_ids is not None and x["status"] == "running" and (x.get("started") or 0) < live["at"] - 2 \
            and (x.get("id") or "") not in live_ids
    ms = metas(tpath, sid)
    by_tuid = {m.get("toolUseId"): aid for aid, m in ms.items() if m.get("toolUseId")}
    agents = []
    for a in st["agents"].values():
        a["id"] = a["id"] or by_tuid.get(a["tuid"])
        m = ms.get(a["id"]) or {}
        if m:
            a["type"] = m.get("agentType") or a["type"]
            a["model"] = a["model"] or m.get("model") or ""
            if m.get("requestShape") == "background":
                a["background"] = True
            if m.get("finished") and a["status"] == "running":
                a["status"] = "done"
            if os.path.exists(m["file"]):
                act = activity(m["file"])
                a.update(tools=act.get("tools", 0), last=act.get("last", ""), say=act.get("say", ""),
                         last_at=act.get("last_at"))
                if act.get("report") and not a["summary"]:
                    a["summary"] = act["report"]
        if a["status"] == "running" and not alive:
            a["status"] = "stopped"
        if a["background"] and ended(a):
            a["status"] = "done"
        a["viewable"] = bool(m and os.path.exists(m["file"]))
        agents.append(a)
    tasks = []
    out_dir = st["out_dir"] or default_out_dir(tpath, sid)
    running = [t for t in st["tasks"].values() if t["status"] == "running"]
    seen = open_outputs(out_dir) if alive and running else None
    for t in st["tasks"].values():
        if t["status"] == "running" and not alive:
            t["status"] = "stopped"
        if ended(t):
            t["status"] = "ended"
        if t["status"] == "running" and seen and (t.get("started") or 0) < seen[0] - 2 and t["id"] not in seen[1]:
            t["status"] = "ended"  # its output file is closed: the command is over
        try:  # when it last wrote output: a command that went quiet long ago shows that
            t["out_at"] = os.path.getmtime(os.path.join(out_dir, t["id"] + ".output"))
        except OSError:
            pass
        tasks.append(t)
    order = lambda x: (x["status"] != "running", -(x.get("started") or 0))
    agents.sort(key=order)
    tasks.sort(key=order)
    return {"agents": agents, "tasks": tasks}


def default_out_dir(tpath, sid):
    return os.path.join("/private/tmp", f"claude-{os.getuid()}", os.path.basename(os.path.dirname(tpath)), sid, "tasks")


def counts(tpath, sid, alive, live=None):
    """(running agents, running background commands, what the newest running agent is doing)."""
    v = view(tpath, sid, alive, live)
    run = [a for a in v["agents"] if a["status"] == "running"]
    return len(run), sum(t["status"] == "running" for t in v["tasks"]), (run[0]["description"] if run else "")


def agent_file(tpath, sid, key):
    """An agent's own transcript, by agent id or by the tool call that started it."""
    ms = metas(tpath, sid)
    m = ms.get(key) or next((m for m in ms.values() if m.get("toolUseId") == key), None)
    if m and os.path.isfile(m["file"]):
        return m["file"]
    return None


def task_output(tpath, sid, task_id, limit=48 * 1024):
    """The end of a background command's output file, as text (an agent's is its whole transcript;
    the phone shows that through the agent's own conversation instead)."""
    st = update(tpath)
    if not TASK_ID.match(task_id or "") or task_id not in st["tasks"]:
        return None
    f = os.path.join(st["out_dir"] or default_out_dir(tpath, sid), task_id + ".output")
    if not os.path.basename(os.path.dirname(f)) == "tasks" or not os.path.isfile(f):
        return ""
    with open(f, "rb") as fh:
        size = os.path.getsize(f)
        fh.seek(max(0, size - limit))
        data = fh.read()
    text = ANSI.sub("", data.decode("utf-8", errors="replace"))
    if size > limit:
        text = "…\n" + text.split("\n", 1)[-1]
    return text
