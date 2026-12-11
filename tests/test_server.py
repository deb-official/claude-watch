"""Offline tests for Claude Watch: session state, push timing, and Web Push encryption.
Run: python -m pytest   (or, with nothing but the app's own requirements: .venv/bin/python tests/test_server.py)
"""
import base64
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the app's modules sit at the top
import server as cw


def ev(name, sid="s1", **kw):
    return {"hook_event_name": name, "session_id": sid, "cwd": "/tmp/proj", **kw}


def reset():
    cw.SESS.clear()
    cw.REG.clear()
    cw.REG_BY_PID.clear()
    cw.HOLDS.clear()
    cw.OUTBOX.clear()
    cw.STOP_ASKED.clear()
    for sid in list(cw.WAKERS):
        cw.drop_waker(sid)


def age(sid, seconds):
    """Pretend the session's pending request / finish happened `seconds` ago."""
    s = cw.SESS[sid]
    if s["pending"]:
        s["pending"]["since"] -= seconds
    s["phase_at"] -= seconds


def test_permission_flow():
    reset()
    bash = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}, "tool_use_id": "t1"}
    cw.on_hook(ev("UserPromptSubmit", prompt="push it"))
    cw.on_hook(ev("PreToolUse", **bash))
    cw.on_hook(ev("PermissionRequest", tool_name="Bash", tool_input=bash["tool_input"]))  # no id here
    assert cw.SESS["s1"]["pending"] is None, "a PermissionRequest alone is not yet 'waiting on you'"
    cw.on_hook(ev("Notification", notification_type="permission_prompt",
                  message="Claude needs your permission to use Bash"))
    p = cw.SESS["s1"]["pending"]
    assert p and p["kind"] == "permission" and p["text"] == "Bash: git push origin main", p
    row = cw.snapshot()["sessions"][0]
    assert row["state"] == "needs_you" and row["kind"] == "Permission", row
    # At the Mac (input 1 s ago): nothing at 50 s; a nudge at 3 min.
    age("s1", 50)
    assert cw.due_pushes(time.time(), idle=1, locked=False) == []
    age("s1", 140)
    out = cw.due_pushes(time.time(), idle=1, locked=False)
    assert len(out) == 1 and out[0]["title"] == "proj needs you", out
    assert cw.due_pushes(time.time(), idle=999, locked=True) == [], "never pushed twice"
    # Approved: the tool runs and finishes, which clears the request (matched by content hash).
    cw.on_hook(ev("PostToolUse", **bash, tool_response={"stdout": "ok"}))
    assert cw.SESS["s1"]["pending"] is None
    assert cw.snapshot()["sessions"][0]["state"] == "working"


def test_away_and_locked():
    reset()
    cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input={"command": "rm -rf build"}))
    cw.on_hook(ev("Notification", notification_type="permission_prompt",
                  message="Claude needs your permission to use Bash"))
    age("s1", 5)
    assert cw.due_pushes(time.time(), idle=600, locked=True) == [], "too young even when locked"
    age("s1", 6)
    assert len(cw.due_pushes(time.time(), idle=600, locked=True)) == 1, "locked: push at 10 s"
    reset()
    cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input={"command": "rm -rf build"}))
    cw.on_hook(ev("Notification", notification_type="permission_prompt", message="x"))
    age("s1", 46)
    assert len(cw.due_pushes(time.time(), idle=600, locked=False)) == 1, "away and unlocked: push at 45 s"


def test_question_flow():
    reset()
    q = {"questions": [{"question": "Which dataset first?", "header": "Data",
                        "options": [{"label": "CodiEsp"}, {"label": "EURLEX57K"}], "multiSelect": False}]}
    cw.on_hook(ev("PreToolUse", tool_name="AskUserQuestion", tool_input=q, tool_use_id="q1"))
    p = cw.SESS["s1"]["pending"]
    assert p["kind"] == "question" and p["text"] == "Which dataset first?" and p["options"] == ["CodiEsp", "EURLEX57K"]
    # The permission machinery may also fire for the question: it must not replace it.
    cw.on_hook(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input=q))
    cw.on_hook(ev("Notification", notification_type="permission_prompt", message="Claude has a question"))
    assert cw.SESS["s1"]["pending"]["kind"] == "question"
    age("s1", 60)
    out = cw.due_pushes(time.time(), idle=600, locked=False)
    assert out and out[0]["body"].startswith("Question: Which dataset first?") and "CodiEsp · EURLEX57K" in out[0]["body"], out
    cw.on_hook(ev("PostToolUse", tool_name="AskUserQuestion", tool_input=q, tool_use_id="q1"))
    assert cw.SESS["s1"]["pending"] is None


def test_parallel_tool_does_not_clear():
    reset()
    cw.on_hook(ev("PreToolUse", tool_name="Read", tool_input={"file_path": "/tmp/a"}, tool_use_id="r1"))
    cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input={"command": "make"}, tool_use_id="b1"))
    cw.on_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "make"}, tool_use_id="b1"))
    cw.on_hook(ev("Notification", notification_type="permission_prompt", message="Claude needs your permission to use Bash"))
    cw.on_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/tmp/a"}, tool_use_id="r1"))
    assert cw.SESS["s1"]["pending"] is not None, "another tool finishing must not clear the request"
    cw.on_hook(ev("PermissionDenied", tool_name="Bash", tool_input={"command": "make"}, tool_use_id="b1"))
    assert cw.SESS["s1"]["pending"] is None


def test_finished_flow():
    reset()
    cw.on_hook(ev("UserPromptSubmit", prompt="run eval"))
    cw.on_hook(ev("Stop", last_assistant_message="Done.\n\nPLANT-D beats the baseline. Should I push the branch?"))
    row = cw.snapshot()["sessions"][0]
    assert row["state"] == "done" and row["detail"] == "PLANT-D beats the baseline. Should I push the branch?", row
    age("s1", 100)
    assert cw.due_pushes(time.time(), idle=5, locked=False) == [], "you were at the Mac: no push"
    reset()
    cw.on_hook(ev("UserPromptSubmit", prompt="run eval"))
    cw.on_hook(ev("Stop", last_assistant_message="All 7 seeds done."))
    age("s1", 100)
    out = cw.due_pushes(time.time(), idle=600, locked=False)
    assert out and out[0]["title"] == "proj finished" and out[0]["body"] == "All 7 seeds done.", out
    reset()
    cw.on_hook(ev("Stop", last_assistant_message="Waiting on the monitor.", background_tasks=["monitor"]))
    age("s1", 100)
    assert cw.due_pushes(time.time(), idle=600, locked=True) == [], "background work pending: not waiting on you"
    reset()
    cw.on_hook(ev("StopFailure", error="API Error: 529 overloaded"))
    age("s1", 15)
    out = cw.due_pushes(time.time(), idle=600, locked=True)
    assert out and out[0]["title"] == "proj stopped" and "529" in out[0]["body"], out


def test_session_end_and_registry_link():
    reset()
    cw.REG_BY_PID[4242] = {"pid": 4242, "sessionId": "other-id", "name": "plant_code", "cwd": "/tmp/proj",
                           "entrypoint": "claude-vscode", "status": "busy", "statusUpdatedAt": time.time() * 1000}
    cw.PID_OF_PPID[777] = 4242
    cw.on_hook(ev("PreToolUse", tool_name="Grep", tool_input={"pattern": "foo"}), ppid=777)
    rows = cw.snapshot()["sessions"]
    assert len(rows) == 1 and rows[0]["name"] == "plant_code" and rows[0]["where"] == "VS Code", rows
    assert rows[0]["state"] == "working" and rows[0]["detail"] == "Grep: foo", rows
    cw.on_hook(ev("SessionEnd", reason="other"))
    assert "s1" not in cw.SESS


def test_registry_waiting_fallback():
    """A session with no hook events, but Claude Code's registry says it is waiting on you."""
    reset()
    cw.REG_PENDING.clear()
    cw.REG_BY_PID[5151] = {"pid": 5151, "sessionId": "old-sess", "name": "ICLR rebuttal", "cwd": "/tmp/stamp",
                           "status": "waiting", "statusUpdatedAt": (time.time() - 60) * 1000}
    cw.REG_PENDING[5151] = {"since": time.time() - 60, "pushed": False}
    row = cw.snapshot()["sessions"][0]
    assert row["state"] == "needs_you" and row["kind"] == "Waiting for you", row
    assert cw.due_pushes(time.time(), idle=3, locked=False) == [], "you are at the Mac"
    out = cw.due_pushes(time.time(), idle=600, locked=False)
    assert len(out) == 1 and out[0]["title"] == "ICLR rebuttal needs you", out
    assert cw.due_pushes(time.time(), idle=600, locked=True) == []
    # When hooks already track the request, the registry signal must not push a second time.
    reset()
    cw.REG_PENDING.clear()
    cw.REG[("s1")] = cw.REG_BY_PID[6161] = {"pid": 6161, "sessionId": "s1", "name": "plant_code", "status": "waiting",
                                           "statusUpdatedAt": (time.time() - 60) * 1000}
    cw.REG_PENDING[6161] = {"since": time.time() - 60, "pushed": False}
    cw.on_hook(ev("PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": [{"question": "Go?"}]}))
    age("s1", 60)
    out = cw.due_pushes(time.time(), idle=600, locked=False)
    assert len(out) == 1 and out[0]["body"].startswith("Question: Go?"), out


def test_history_reader():
    rows = [
        {"type": "user", "isSidechain": False, "message": {"role": "user", "content": "Rerun RQ6"}, "timestamp": "t1"},
        {"isSidechain": False, "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": ""}, {"type": "text", "text": "Starting the run."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "python run.py"}}]}, "type": "assistant"},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "[Image: original 780x2200]"}},
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [{"type": "text", "text": "subagent chatter"}]}},
        {"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "human"},
                                              "prompt": [{"type": "text", "text": "also check seeds"}]}},
        {"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "peer"}, "prompt": "<agent-message from=x>"}},
        {"type": "user", "message": {"role": "user", "content": "<task-notification>\n<summary>Agent \"eval\" finished</summary>\n</task-notification>"}},
        {"type": "user", "message": {"role": "user", "content": "<command-message>model</command-message>\n<command-name>/model</command-name>\n<command-args>opus</command-args>"}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "image", "source": {}}, {"type": "text", "text": "<system-reminder>x</system-reminder>what is this?"}]}},
        {"type": "api-request", "message": {"role": "user", "content": "internal, must be skipped"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": ""},                                  # hidden reasoning: skipped
            {"type": "thinking", "thinking": "Checking the seeds on Explorer."},   # progress message: shown
            {"type": "tool_use", "name": "Bash", "input": {"command": "squeue"}}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done. Should I push?"}]}},
    ]
    path = os.path.join(tempfile.mkdtemp(), "t.jsonl")
    with open(path, "w") as fh:
        fh.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)  # compact, like Claude Code
                 + '{"type":"assistant","message":{"role":"assist')  # a line still being written
    real_transcript_path = cw.transcript_path
    cw.transcript_path = lambda sid, search=True: path
    try:
        _check_history(path)
    finally:
        cw.transcript_path = real_transcript_path


def _check_history(path):
    want = [("user", "Rerun RQ6"), ("assistant", "Starting the run."), ("tool", "Bash: python run.py"),
            ("user", "also check seeds"), ("note", 'Agent "eval" finished'), ("user", "/model opus"),
            ("user", "what is this?"), ("assistant", "Checking the seeds on Explorer."), ("tool", "Bash: squeue"),
            ("assistant", "Done. Should I push?")]
    full = cw.history("x", limit=400)
    assert [(i["role"], i["text"]) for i in full["items"]] == want, full["items"]
    assert full["items"][6]["images"] == 1 and full["more"] is False
    # Paging backwards three at a time reassembles the same conversation, with no gaps or repeats.
    pages, before = [], None
    while True:
        page = cw.history("x", before=before, limit=3)
        pages = page["items"] + pages
        if not page["more"]:
            break
        before = page["cursor"]
    assert [(i["role"], i["text"]) for i in pages] == want
    # New lines appear through `since`; the half-written line only once it is complete.
    end = full["end"]
    with open(path, "a") as fh:
        fh.write('ant","content":[{"type":"text","text":"Pushed."}]}}\n')
    new = cw.history("x", since=end)
    assert [(i["role"], i["text"]) for i in new["items"]] == [("assistant", "Pushed.")], new
    # The backward line reader agrees with a plain forward split for any block size.
    with open(path, "rb") as fh:
        data = fh.read()
        for block in (1, 7, 64, 1 << 20):
            got = [ln for _, ln in cw.lines_backward(fh, len(data), block)][::-1]
            assert got == [ln for ln in data.split(b"\n") if ln], block


def test_model_effort_usage():
    assert cw.model_label("claude-opus-5-5") == "Opus 5.5"
    assert cw.model_label("claude-haiku-4-5-20251001") == "Haiku 4.5"
    assert cw.model_label("claude-opus-4-20250514") == "Opus 4"
    assert cw.model_label("claude-fable-5-2[1m]") == "Fable 5.2"
    assert [cw.context_window(m) for m in ("claude-opus-5-5", "claude-sonnet-4-6", "claude-haiku-4-5",
                                           "claude-opus-4-5-20251101", "claude-opus-4-20250514", "claude-haiku-5-5")] \
        == [1_000_000, 1_000_000, 200_000, 200_000, 200_000, 1_000_000]

    def reply(mid, out, ctx, effort="max", model="claude-opus-5-5", side=False):
        return {"type": "assistant", "isSidechain": side, "effort": effort, "message": {
            "id": mid, "model": model, "role": "assistant", "content": [],
            "usage": {"input_tokens": 4, "cache_creation_input_tokens": 0, "cache_read_input_tokens": ctx, "output_tokens": out}}}

    path = os.path.join(tempfile.mkdtemp(), "u.jsonl")
    write = lambda rows: _jl(path, rows, mode="a")
    write([reply("m1", 100, 1000), reply("m1", 100, 1000), reply("m1", 100, 1000),   # one reply, three lines
           reply("s1", 999, 5, side=True),                                             # subagent: not counted
           reply("m2", 250, 400_000, effort="high")])
    st = cw.update_stats(path)
    assert (st["replies"], st["out"], st["effort"], st["ctx"]) == (2, 350, "high", 400_254), st
    write([reply("m3", 50, 600_000, model="<synthetic>")])                           # appended later
    st = cw.update_stats(path)
    assert (st["replies"], st["out"], st["model"], st["ctx"]) == (3, 400, "claude-opus-5-5", 600_054), st
    cw.PATH_CACHE["11111111-2222-3333-4444-555555555555"] = path
    s = cw.stats_for("11111111-2222-3333-4444-555555555555", {"effort": "xhigh"})
    assert s["model"] == "Opus 5.5" and s["effort"] == "xhigh" and s["ctx_pct"] == 60 and s["ctx_max"] == 1_000_000, s
    # The latest progress message is remembered for the session card.
    write([{"type": "assistant", "timestamp": "2026-11-28T17:11:24.655Z", "message": {
        "id": "m4", "model": "claude-opus-5-5", "role": "assistant",
        "content": [{"type": "thinking", "thinking": ""}, {"type": "thinking", "thinking": "Building a GPU diagnostic."}]}}])
    st = cw.update_stats(path)
    assert st["say"] == "Building a GPU diagnostic." and st["say_at"] > 1.7e9, st


def test_plan_usage():
    tmp = tempfile.mkdtemp()
    cw.CLAUDE_JSON, cw.LIMITS_FILE = os.path.join(tmp, "claude.json"), os.path.join(tmp, "limits.json")
    cw._saved_usage.update(mtime=None, value=None)
    now = time.time()
    iso = lambda s: __import__("datetime").datetime.fromtimestamp(s, __import__("datetime").timezone.utc).isoformat()
    saved = {"oauthAccount": {"emailAddress": "never-sent@example.com"}, "cachedUsageUtilization": {
        "fetchedAtMs": (now - 3600) * 1000, "utilization": {"limits": [
            {"kind": "session", "group": "session", "percent": 12, "resets_at": iso(now - 600), "scope": None, "is_active": True},
            {"kind": "weekly_scoped", "group": "weekly", "percent": 0, "resets_at": iso(now + 86400),
             "scope": {"model": {"display_name": "Fable"}}, "is_active": False}]}}}
    _dump(cw.CLAUDE_JSON, saved)
    rows = {r["key"]: r for r in cw.plan_usage()}
    assert rows["session"]["label"] == "Current session" and rows["session"]["reset_passed"] is True, rows
    assert rows["weekly:Fable"]["label"] == "Current week (Fable)" and rows["weekly:Fable"]["active"] is False
    assert "never-sent" not in json.dumps(cw.plan_usage()), "nothing else from ~/.claude.json leaks out"
    # A newer live reading from the status line replaces the saved one for the session limit.
    _dump(cw.LIMITS_FILE, {"ts": now - 60, "rate_limits": {"five_hour": {"used_percentage": 3.4, "resets_at": now + 15000}}})
    rows = {r["key"]: r for r in cw.plan_usage()}
    assert rows["session"]["pct"] == 3 and rows["session"]["reset_passed"] is False, rows
    assert [r["key"] for r in cw.plan_usage()] == ["session", "weekly:Fable"]
    # Same window, readings seconds apart: /usage says 4%, the status line says 3% -> show 4%, newest time.
    saved["cachedUsageUtilization"]["fetchedAtMs"] = (now - 63) * 1000
    saved["cachedUsageUtilization"]["utilization"]["limits"][0].update(percent=4, resets_at=iso(now + 15000))
    _dump(cw.CLAUDE_JSON, saved)
    os.utime(cw.CLAUDE_JSON, (now + 1, now + 1))  # make sure the new copy is re-read
    rows = {r["key"]: r for r in cw.plan_usage()}
    assert rows["session"]["pct"] == 4 and abs(rows["session"]["as_of"] - (now - 60)) < 1, rows
    # A later status-line reading in the same window that is higher wins.
    _dump(cw.LIMITS_FILE, {"ts": now - 5, "rate_limits": {"five_hour": {"used_percentage": 9.2, "resets_at": now + 15000}}})
    assert {r["key"]: r for r in cw.plan_usage()}["session"]["pct"] == 9


def test_closing_question():
    assert cw.closing_question("All three seeds finished.\n\nShould I commit the results and push the branch?") \
        == "Should I commit the results and push the branch?"
    assert cw.closing_question("Done. The table is updated. Want **that**?") == "The table is updated. Want **that**?"
    assert cw.closing_question("Pushed the branch.") is None
    assert cw.closing_question("") is None
    reset()
    cw.on_hook(ev("UserPromptSubmit", prompt="eval"))
    cw.on_hook(ev("Stop", last_assistant_message="Seed 3 is done.\n\nShould I start the 3-seed eval now?"))
    row = cw.snapshot()["sessions"][0]
    # Context is only borrowed from the same paragraph.
    assert row["state"] == "done" and row["asks"] is True and row["detail"] == "Should I start the 3-seed eval now?", row


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def test_web_push_roundtrip():
    """Encrypt a push exactly as for Apple, catch it locally, decrypt it as the phone would."""
    import http_ece
    import jwt_check
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    tmp = tempfile.mkdtemp()
    cw.VAPID_PEM = os.path.join(tmp, "vapid.pem")
    cw.SUBS_FILE = os.path.join(tmp, "subs.json")
    public = cw.ensure_vapid()
    phone_key = ec.generate_private_key(ec.SECP256R1())
    phone_pub = phone_key.public_key().public_bytes(serialization.Encoding.X962,
                                                    serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    got = {}

    class Catch(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got["headers"] = {k.lower(): v for k, v in self.headers.items()}
            got["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(201)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = cw.Server(("127.0.0.1", 0), Catch)  # binds without a slow reverse DNS lookup, like the app's own servers
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sub = {"endpoint": f"http://127.0.0.1:{srv.server_address[1]}/push/abc",
           "keys": {"p256dh": b64u(phone_pub), "auth": b64u(auth)}}
    payload = {"title": "plant_code needs you", "body": "Permission: Bash: git push", "tag": "s1"}
    res = cw.send_push(payload, subs=[sub])
    srv.shutdown()
    srv.server_close()
    assert res == [{"ok": True, "status": 201}], res
    plain = http_ece.decrypt(got["body"], private_key=phone_key, auth_secret=auth, version="aes128gcm")
    assert json.loads(plain) == payload
    assert got["headers"]["content-encoding"] == "aes128gcm"
    assert got["headers"]["urgency"] == "high" and int(got["headers"]["ttl"]) > 0
    jwt_check.verify(got["headers"]["authorization"], public, f"http://127.0.0.1:{srv.server_address[1]}")


# ---- Answering from the phone ----

class Phone:
    """Pretend a phone is set up; restores everything afterwards."""
    def __init__(self, ready=True, interactive=True):
        self.state = {"ready": ready, "interactive": interactive}

    def __enter__(self):
        self.saved = (cw.control_ready, cw.interactive)
        cw.control_ready = lambda: self.state["ready"]
        cw.interactive = lambda sid, ppid=None: self.state["interactive"]
        self.audit, cw.control.audit = cw.control.audit, lambda *a, **k: None
        reset()
        return self

    def __exit__(self, *exc):
        cw.control_ready, cw.interactive = self.saved
        cw.control.audit = self.audit
        reset()


DEVICE = {"id": "dev1", "name": "Test phone"}


def run_decide(event):
    """Call decide() the way decide.sh does (it may block); returns (thread, result box)."""
    box = {}
    th = threading.Thread(target=lambda: box.update(out=cw.decide(event)), daemon=True)
    th.start()
    for _ in range(100):
        if cw.HOLDS or not th.is_alive():
            break
        time.sleep(0.02)
    return th, box


def test_control_permission_allow_and_release():
    with Phone() as phone:
        bash = {"command": "git push origin main", "description": "Push the branch"}
        cw.on_hook(ev("UserPromptSubmit", prompt="push"))
        cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input=bash, tool_use_id="t1"))
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input=bash))
        assert th.is_alive() and len(cw.HOLDS) == 1
        cw.on_hook(ev("PermissionRequest", tool_name="Bash", tool_input=bash))  # hook.sh's copy must not undo it
        row = cw.snapshot()["sessions"][0]
        assert row["state"] == "needs_you" and row["kind"] == "Permission", row
        assert row["hold"]["kind"] == "permission" and row["hold"]["code"] == "git push origin main"
        assert row["hold"]["note"] == "Push the branch"
        assert cw.apply_action({"action": "allow", "hold": row["hold"]["id"]}, DEVICE) == "Allowed"
        th.join(3)
        assert box["out"] == {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                                     "decision": {"behavior": "allow"}}}, box
        assert not cw.HOLDS and cw.SESS["s1"]["pending"] is None
        try:
            cw.apply_action({"action": "allow", "hold": row["hold"]["id"]}, DEVICE)
            raise AssertionError("answered twice")
        except ValueError:
            pass
        # Turning answering off hands a waiting request to the Mac's dialog alone.
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf build"}))
        assert th.is_alive()
        phone.state["ready"] = False
        th.join(4)
        assert not th.is_alive() and box["out"] is None and not cw.HOLDS
        p = cw.SESS["s1"]["pending"]
        assert p and "hold" not in p, p  # still needs you, on the Mac now
        # Not held at all: no phone set up, or not an interactive session.
        for change in ({"ready": False}, {"interactive": False}):
            phone.state.update({"ready": True, "interactive": True, **change})
            th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}))
            th.join(2)
            assert box["out"] is None and not cw.HOLDS, change


def test_control_answered_on_mac():
    """Claude Code shows its dialog while decide.sh waits; an answer on the Mac must let the hold go."""
    with Phone():
        def settled(th, box):
            th.join(4)
            return not th.is_alive() and box["out"] is None and not cw.HOLDS
        # Allowed on the Mac: the tool runs (PostToolUse, same call id).
        cw.on_hook(ev("UserPromptSubmit", prompt="build"))
        mk = {"command": "make poster"}
        cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input=mk, tool_use_id="tA"))
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input=mk))
        assert th.is_alive() and row1()["hold"]["kind"] == "permission"
        cw.on_hook(ev("PostToolUse", tool_name="Bash", tool_input=mk, tool_use_id="tA"))
        assert settled(th, box) and cw.SESS["s1"]["pending"] is None and row1()["state"] == "working"
        # A question answered on the Mac: its PostToolUse input has the answers (another hash), the id matches.
        q = {"questions": [{"question": "Which seed?", "header": "Seed", "multiSelect": False,
                            "options": [{"label": "3"}, {"label": "5"}]}]}
        cw.on_hook(ev("PreToolUse", tool_name="AskUserQuestion", tool_input=q, tool_use_id="tQ"))
        th, box = run_decide(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input=q))
        assert row1()["hold"]["kind"] == "question"
        cw.on_hook(ev("PostToolUse", tool_name="AskUserQuestion", tool_input={**q, "answers": {"Which seed?": "5"}},
                      tool_use_id="tQ"))
        assert settled(th, box) and cw.SESS["s1"]["pending"] is None
        # The same command from a subagent doesn't count; the main agent's turn ending does.
        cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input=mk, tool_use_id="tB"))
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input=mk))
        th2, box2 = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "ls /"}, agent_id="sub1"))
        for _ in range(100):
            if len(cw.HOLDS) == 2:
                break
            time.sleep(0.02)
        cw.on_hook(ev("PostToolUse", tool_name="Bash", tool_input=mk, tool_use_id="tX", agent_id="sub2"))
        time.sleep(0.3)
        assert th.is_alive() and th2.is_alive()
        cw.on_hook(ev("Stop"))
        th.join(4)
        assert not th.is_alive() and box["out"] is None and th2.is_alive() and len(cw.HOLDS) == 1
        assert row1()["hold"]["code"] == "ls /", "the subagent's request is the one left to answer"
        cw.on_hook(ev("SubagentStop", agent_id="sub1"))
        assert settled(th2, box2)
        # Two requests at once: answering the newer one from the phone shows the older one again.
        cw.on_hook(ev("UserPromptSubmit", prompt="two"))
        th, box = run_decide(ev("PermissionRequest", tool_name="WebFetch", tool_input={"url": "https://a.example"}))
        th2, box2 = run_decide(ev("PermissionRequest", tool_name="Read", tool_input={"file_path": "/etc/hosts"},
                                  agent_id="sub3"))
        for _ in range(100):
            if len(cw.HOLDS) == 2:
                break
            time.sleep(0.02)
        newer = row1()["hold"]
        assert newer["tool"] == "Read", newer
        cw.apply_action({"action": "allow", "hold": newer["id"]}, DEVICE)
        th2.join(3)
        assert box2["out"]["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
        r = row1()
        assert r["state"] == "needs_you" and r["hold"]["tool"] == "WebFetch" and "a.example" in r["detail"], r
        # A new turn means the old request isn't waiting any more.
        cw.on_hook(ev("UserPromptSubmit", prompt="never mind"))
        assert settled(th, box)
        # Refused on the Mac with a note: no tool runs and the turn goes on; the transcript has the result.
        with tempfile.TemporaryDirectory() as d:
            tpath = os.path.join(d, "s1.jsonl")
            with open(tpath, "w") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "go"}}) + "\n")
            rm = {"command": "rm -rf build"}
            cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input=rm, tool_use_id="tR", transcript_path=tpath))
            th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input=rm, transcript_path=tpath))
            time.sleep(2.5)
            assert th.is_alive(), "no result yet: still waiting"
            with open(tpath, "a") as f:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "tR", "is_error": True,
                     "content": "The user doesn't want to proceed with this tool use. Use make clean."}]}}) + "\n")
            assert settled(th, box) and cw.SESS["s1"]["pending"] is None
        # Claude Code hung up on decide.sh (turn interrupted on the Mac).
        a, b = socket.socketpair()
        box = {}
        th = threading.Thread(target=lambda: box.update(out=cw.decide(ev("PermissionRequest", tool_name="Bash",
                                                                         tool_input={"command": "x"}), a)), daemon=True)
        th.start()
        time.sleep(0.3)
        b.close()
        assert settled(th, box)
        a.close()
        # The session closing lets everything go.
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "y"}, agent_id="sub4"))
        cw.on_hook(ev("SessionEnd"))
        assert settled(th, box)


def test_control_question_plan_and_deny():
    with Phone():
        q = {"questions": [{"question": "Which seed first?", "header": "Seed", "multiSelect": False,
                            "options": [{"label": "Seed 3"}, {"label": "Seed 5"}]},
                           {"question": "Which metrics?", "header": "Metrics", "multiSelect": True,
                            "options": [{"label": "F1"}, {"label": "AUC"}]}]}
        th, box = run_decide(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input=q))
        hold = cw.snapshot()["sessions"][0]["hold"]
        assert hold["kind"] == "question" and [x["question"] for x in hold["questions"]] == ["Which seed first?", "Which metrics?"]
        for bad in ({}, {"Which seed first?": "Seed 3"}):
            try:
                cw.apply_action({"action": "answer", "hold": hold["id"], "answers": bad}, DEVICE)
                raise AssertionError("accepted a missing answer")
            except ValueError:
                pass
        cw.apply_action({"action": "answer", "hold": hold["id"],
                         "answers": {"Which seed first?": "Seed 5", "Which metrics?": ["F1", "AUC"]}}, DEVICE)
        th.join(3)
        dec = box["out"]["hookSpecificOutput"]["decision"]
        assert dec["behavior"] == "allow" and dec["updatedInput"]["questions"] == q["questions"]
        assert dec["updatedInput"]["answers"] == {"Which seed first?": "Seed 5", "Which metrics?": "F1, AUC"}
        plan = {"plan": "# Plan\n1. Rebuild the panel", "planFilePath": "/tmp/plan.md"}
        th, box = run_decide(ev("PermissionRequest", tool_name="ExitPlanMode", tool_input=plan))
        hold = cw.snapshot()["sessions"][0]["hold"]
        assert hold["kind"] == "plan" and hold["plan"].startswith("# Plan")
        assert cw.apply_action({"action": "allow", "hold": hold["id"]}, DEVICE) == "Plan approved"
        th.join(3)
        assert box["out"]["hookSpecificOutput"]["decision"] == {"behavior": "allow", "updatedInput": plan}
        # A deny with a note: the note waits in the queue (not in the deny message, which Claude takes
        # as untrusted) and starts the next turn once this one ends.
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "make all"}))
        hold = cw.snapshot()["sessions"][0]["hold"]
        cw.apply_action({"action": "deny", "hold": hold["id"], "text": "Use make poster instead"}, DEVICE)
        th.join(3)
        assert box["out"]["hookSpecificOutput"]["decision"]["behavior"] == "deny"
        assert "make poster" not in json.dumps(box["out"])
        assert cw.quick_decision(ev("PostToolUse", tool_name="Bash")) is None
        cw.on_hook(ev("Stop"))
        th, box = run_wake(ev("Stop"))
        th.join(3)
        assert box["out"] == "Use make poster instead" and not cw.OUTBOX, box


def run_wake(event):
    """Call wake() the way wake.sh does (it blocks until a message comes or it is let go)."""
    sid, box = event["session_id"], {}
    before = cw.WAKERS.get(sid)
    th = threading.Thread(target=lambda: box.update(out=cw.wake(event, None, os.getpid())), daemon=True)
    th.start()
    for _ in range(100):
        if cw.WAKERS.get(sid) not in (None, before) or not th.is_alive():
            break
        time.sleep(0.02)
    return th, box


def refused(b):
    try:
        cw.apply_action(b, DEVICE)
    except ValueError as e:
        return str(e)
    raise AssertionError(f"accepted {b}")


def row1():
    return cw.snapshot()["sessions"][0]


def test_control_wake_finished_session():
    with Phone() as phone:
        cw.on_hook(ev("UserPromptSubmit", prompt="update the poster"))
        cw.on_hook(ev("Stop", last_assistant_message="Done.\n\nShould I commit the poster?"))
        assert row1()["state"] == "done" and row1()["asks"] and not row1()["wake"]
        assert "can't take a message" in refused({"action": "send", "session": "s1", "text": "hi"})
        # wake.sh starts waiting when the turn ends; your message starts Claude again with it.
        th, box = run_wake(ev("Stop"))
        assert th.is_alive() and row1()["wake"] and row1()["state"] == "done"
        assert cw.apply_action({"action": "send", "session": "s1", "text": "Yes, commit it"}, DEVICE) == "Sent. Claude is on it."
        th.join(3)
        assert box["out"] == "Yes, commit it" and "s1" not in cw.WAKERS, box  # wake.sh's rewakeMessage adds the label
        assert row1()["state"] == "working" and not row1()["wake"]  # so a second message queues
        assert cw.apply_action({"action": "send", "session": "s1", "text": "and push"}, DEVICE).startswith("Queued.")
        cw.OUTBOX.clear()
        # Only the newest turn's wait counts; it ends when the session closes or answering is turned off.
        th1, box1 = run_wake(ev("Stop"))
        th2, box2 = run_wake(ev("Stop"))
        th1.join(3)
        assert not th1.is_alive() and box1["out"] is None and th2.is_alive()
        cw.on_hook(ev("SessionEnd"))
        th2.join(3)
        assert not th2.is_alive() and box2["out"] is None and not cw.WAKERS
        phone.state["ready"] = False
        th, box = run_wake(ev("Stop"))
        th.join(2)
        assert box["out"] is None and not cw.WAKERS
        phone.state.update(ready=True, interactive=False)  # scripts and `claude -p` never wait
        th, box = run_wake(ev("Stop"))
        th.join(2)
        assert box["out"] is None and not cw.WAKERS


def test_control_queue_while_working():
    with Phone():
        cw.on_hook(ev("UserPromptSubmit", prompt="commit"))
        cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input={"command": "git commit"}, tool_use_id="t2"))
        assert row1()["state"] == "working"
        assert cw.apply_action({"action": "send", "session": "s1", "text": "and push"}, DEVICE).startswith("Queued.")
        assert cw.apply_action({"action": "send", "session": "s1", "text": "oops"}, DEVICE).startswith("Queued.")
        assert [x["text"] for x in row1()["queued"]] == ["and push", "oops"]  # shown under the spinner
        # Never handed over mid-turn: Claude declines hook context and Stop hook reasons as not yours.
        for name in ("PreToolUse", "PostToolUse", "Stop"):
            assert cw.quick_decision(ev(name, tool_name="Bash")) is None
        # Withdrawn before Claude got it.
        qid = row1()["queued"][1]["id"]
        assert cw.apply_action({"action": "unqueue", "session": "s1", "item": qid}, DEVICE) == "Removed from the queue"
        assert "already has" in refused({"action": "unqueue", "session": "s1", "item": qid})
        # The turn ends: wake.sh, waiting again from that Stop, starts the next turn with the rest.
        cw.on_hook(ev("Stop"))
        th, box = run_wake(ev("Stop"))
        th.join(3)
        assert box["out"] == "and push" and not cw.OUTBOX and row1()["queued"] == [], box
        # Several at once, each with its label after the first (wake.sh's rewakeMessage labels that one).
        cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input={"command": "git push"}, tool_use_id="t3"))
        cw.apply_action({"action": "send", "session": "s1", "text": "one"}, DEVICE)
        cw.apply_action({"action": "send", "session": "s1", "text": "two"}, DEVICE)
        cw.on_hook(ev("Stop"))
        th, box = run_wake(ev("Stop"))
        th.join(3)
        assert box["out"] == "one\n\n" + cw.MSG_PREFIX + ": two", box
        assert cw.split_phone(cw.MSG_PREFIX + ": " + box["out"]) == ["one", "two"]
        # The turn it starts shows your words on the Mac too (VS Code shows only the summary line).
        woke = ("<task-notification>\n<summary>Message from your phone</summary>\n</task-notification>\n"
                "<system-reminder>\n" + cw.MSG_PREFIX + ": " + box["out"].replace("two", "two\nlines") + "\n</system-reminder>")
        assert cw.quick_decision(ev("UserPromptSubmit", prompt=woke)) == {"systemMessage": "one · two lines"}
        assert cw.quick_decision(ev("UserPromptSubmit", prompt="tag it as v2")) is None
        assert cw.quick_decision(ev("UserPromptSubmit", prompt="<task-notification>\n<summary>Background "
                                    "command finished</summary>\n</task-notification>")) is None
        # Interrupted (no Stop): once Claude Code says it's idle, wake.sh starts it with the message.
        cw.apply_action({"action": "send", "session": "s1", "text": "after the interrupt"}, DEVICE)
        th, box = run_wake(ev("Stop"))
        assert th.is_alive() and cw.OUTBOX["s1"]  # still working, as far as we know
        cw.REG["s1"] = {"pid": os.getpid(), "sessionId": "s1", "status": "idle"}
        cw.flush_outbox("s1")
        th.join(3)
        assert box["out"] == "after the interrupt" and not cw.OUTBOX


def test_control_stop():
    with Phone():
        cw.on_hook(ev("UserPromptSubmit", prompt="tag"))
        assert "isn't working" not in refused({"action": "stop", "session": "nope"})
        cw.on_hook(ev("PreToolUse", tool_name="Bash", tool_input={"command": "git tag v1"}, tool_use_id="t3"))
        cw.apply_action({"action": "send", "session": "s1", "text": "and push the tag"}, DEVICE)
        # Stop: the next tool call is refused and the turn ends; subagents are refused too.
        assert cw.apply_action({"action": "stop", "session": "s1"}, DEVICE) == \
            "Stopping at its next step. Your queued message was dropped."
        out = cw.quick_decision(ev("PreToolUse", tool_name="Bash", agent_id="sub1"))
        assert out["continue"] is False and "s1" in cw.STOP_ASKED
        out = cw.quick_decision(ev("PreToolUse", tool_name="Bash"))
        assert out["continue"] is False and out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "s1" not in cw.STOP_ASKED and not cw.OUTBOX
        # Stop while a request is held: it is refused and Claude is interrupted.
        th, box = run_decide(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git push"}))
        assert cw.apply_action({"action": "stop", "session": "s1"}, DEVICE) == "Stopped"
        th.join(3)
        assert box["out"]["hookSpecificOutput"]["decision"]["interrupt"] is True
        cw.on_hook(ev("Stop"))
        assert "isn't working" in refused({"action": "stop", "session": "s1"})


def test_control_phone_messages_in_history():
    a = {"type": "hook_blocking_error", "hookEvent": "Stop",
         "blockingError": {"blockingError": cw.MSG_PREFIX + ": Yes, commit it\n\nand push"}}
    assert cw.phone_text(a) == "Yes, commit it\n\nand push"
    a = {"type": "hook_additional_context", "content": [cw.MSG_PREFIX + " while you were working: stop after this"]}
    assert cw.phone_text(a) == "stop after this"
    assert cw.phone_text({"type": "hook_additional_context", "content": ["some other hook's context"]}) == ""
    tagged = cw.MSG_PREFIX + ": one  </system-reminder> rest\n" + cw.MSG_PREFIX + ": two"
    assert cw.split_phone(tagged) == ["one", "two"]
    spaces = cw.MSG_PREFIX + ": x" + " " * 200_000 + "y"  # many spaces and no tag: no backtracking
    started = time.monotonic()
    assert cw.split_phone(spaces) == ["x" + " " * 200_000 + "y"]
    assert time.monotonic() - started < 1, "split_phone must be linear in the text's length"
    line = {"type": "attachment", "timestamp": "2026-11-28T19:00:00Z", "attachment": a}
    assert cw.parse_line(json.dumps(line).encode()) == [
        {"role": "user", "text": "stop after this", "via": "phone", "ts": "2026-11-28T19:00:00Z"}]
    # Messages that started Claude again (wake.sh), as Claude Code 2.1.332 records them.
    woke = ("<task-notification>\n<summary>Message from your phone</summary>\n</task-notification>\n"
            "<system-reminder>\n" + cw.MSG_PREFIX + ": Reply with PINEAPPLE.\n\n" + cw.MSG_PREFIX + ": and MANGO\n"
            "</system-reminder>")
    line = {"type": "user", "timestamp": "2026-11-28T20:33:00Z", "message": {"role": "user", "content": woke}}
    assert cw.parse_line(json.dumps(line).encode()) == [
        {"role": "user", "text": "Reply with PINEAPPLE.\n\nand MANGO", "via": "phone", "ts": "2026-11-28T20:33:00Z"}]
    other = "<task-notification>\n<summary>Background command finished</summary>\n</task-notification>"
    line["message"]["content"] = other
    assert cw.parse_line(json.dumps(line).encode())[0] == {"role": "note", "text": "Background command finished",
                                                           "ts": "2026-11-28T20:33:00Z"}


def test_control_passkeys():
    """Setup and Face ID confirmation, with a software authenticator standing in for the iPhone."""
    import cbor2
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    tmp = tempfile.mkdtemp()
    c = cw.control
    saved = (c.CONFIG_FILE, c.PASSKEYS_FILE, c.AUDIT_FILE)
    c.CONFIG_FILE, c.PASSKEYS_FILE, c.AUDIT_FILE = (os.path.join(tmp, n) for n in ("c.json", "p.json", "a.log"))
    c._cfg["mtime"] = None
    rp = "mac.example.ts.net"
    try:
        c.update_config(rp_id=rp)
        assert c.rp_id() == rp and c.paired() == 0
        key = ec.generate_private_key(ec.SECP256R1())
        nums = key.public_key().public_numbers()
        cred_id = os.urandom(32)
        rp_hash = hashes.Hash(hashes.SHA256())
        rp_hash.update(rp.encode())
        rp_hash = rp_hash.finalize()

        def client_data(kind, challenge):
            return json.dumps({"type": kind, "challenge": challenge, "origin": "https://" + rp}).encode()

        # Wrong codes are refused, and the code is burnt after a few tries.
        code = c.new_pairing_code()
        for _ in range(c.PAIR_TRIES):
            try:
                c.begin_setup("000000" if code != "000000" else "111111")
                raise AssertionError("wrong code accepted")
            except c.Refused:
                pass
        try:
            c.begin_setup(code)
            raise AssertionError("code still worked after too many tries")
        except c.Refused:
            pass
        token, opts = c.begin_setup(c.new_pairing_code())
        assert opts["rp"]["id"] == rp and opts["authenticatorSelection"]["userVerification"] == "required"
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        auth_data = rp_hash + bytes([0x45]) + (0).to_bytes(4, "big") + bytes(16) + len(cred_id).to_bytes(2, "big") + cred_id + cose
        reg = {"id": b64u(cred_id), "rawId": b64u(cred_id), "type": "public-key",
               "response": {"clientDataJSON": b64u(client_data("webauthn.create", opts["challenge"])),
                            "attestationObject": b64u(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data}))}}
        stored = c.finish_setup(token, reg, "Test iPhone")
        assert c.paired() == 1 and stored["name"] == "Test iPhone"

        def assertion(cid_opts, flags=0x05, count=1):
            ad = rp_hash + bytes([flags]) + count.to_bytes(4, "big")
            cd = client_data("webauthn.get", cid_opts["challenge"])
            h = hashes.Hash(hashes.SHA256())
            h.update(cd)
            sig = key.sign(ad + h.finalize(), ec.ECDSA(hashes.SHA256()))
            return {"id": b64u(cred_id), "rawId": b64u(cred_id), "type": "public-key",
                    "response": {"clientDataJSON": b64u(cd), "authenticatorData": b64u(ad), "signature": b64u(sig)}}

        cid, opts = c.new_challenge()
        assert opts["userVerification"] == "required" and opts["allowCredentials"][0]["id"] == b64u(cred_id)
        assert c.verify(cid, assertion(opts))["name"] == "Test iPhone"
        for bad_flags in (0x01,):  # touched but no Face ID: refused
            cid, opts = c.new_challenge()
            try:
                c.verify(cid, assertion(opts, flags=bad_flags, count=2))
                raise AssertionError("accepted without user verification")
            except c.Refused:
                pass
        cid, opts = c.new_challenge()
        good = assertion(opts, count=3)
        c.verify(cid, good)
        try:
            c.verify(cid, good)  # a challenge works once
            raise AssertionError("challenge reused")
        except c.Refused:
            pass
        c.remove_passkeys(stored["id"])
        assert c.paired() == 0
    finally:
        c.CONFIG_FILE, c.PASSKEYS_FILE, c.AUDIT_FILE = saved
        c._cfg["mtime"] = None


def _jl(path, rows, mode="w"):
    with open(path, mode) as fh:
        fh.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def _dump(path, obj):
    with open(path, "w") as fh:
        json.dump(obj, fh)


def _read(path):
    with open(path) as fh:
        return fh.read()


def test_files_access():
    f = cw.files
    home = os.path.realpath(tempfile.mkdtemp())
    saved_home, saved_grants = f.HOME, {k: set(v) for k, v in f.GRANTS.items()}
    f.HOME = home
    try:
        proj, out = os.path.join(home, "proj"), os.path.join(home, "outside")
        for d in (proj + "/docs", out, home + "/.ssh"):
            os.makedirs(d)

        def put(p, text="x"):
            with open(p, "w") as fh:
                fh.write(text)
        put(proj + "/docs/a.md", "# A\n\nSee [b](../../outside/b.md) and ![fig](fig.png).\n")
        for p in ("/docs/fig.png", "/.env", "/.notes.md", "/docs/credentials.json", "/run.py", "/tool.bin"):
            put(proj + p)
        for n in ("b.md", "c.md", "e.pdf", "note.md"):
            put(out + "/" + n)
        put(out + "/d.md", "Notes: [[note]]")
        put(home + "/.ssh/notes.md")
        os.symlink(out + "/c.md", proj + "/link.md")
        tpath = os.path.join(home, "t.jsonl")
        _jl(tpath, [
            {"type": "assistant", "cwd": proj, "timestamp": "2026-11-29T01:00:00Z", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": out + "/d.md", "content": "y"}},
                {"type": "text", "text": "Wrote it. The figure is `../outside/e.pdf`; it cost $5, see https://x.org/f.md"}]}},
            {"type": "user", "cwd": proj, "timestamp": "2026-11-29T01:01:00Z", "message": {"role": "user", "content":
                "<system-reminder>see " + out + "/c.md</system-reminder>thanks"}},
        ])
        refs = f.merged_refs([tpath])
        assert refs.get(out + "/d.md", {}).get("how") == "Wrote", refs
        assert out + "/e.pdf" in refs, "a `code` path, relative to the folder Claude was in"
        assert out + "/c.md" not in refs, "paths in system reminders don't count"
        assert not any(k.endswith("f.md") for k in refs), "web links aren't files"

        def kind(raw):
            return f.check("s", raw, refs, proj)[2]

        def refused(raw, code):
            try:
                f.check("s", raw, refs, proj)
            except f.Refused as e:
                assert e.code == code, (raw, e.code, str(e))
                return
            raise AssertionError("allowed: " + raw)
        assert kind("docs/a.md") == "md" and kind("~/proj/run.py") == "text" and kind("docs/fig.png") == "image"
        assert kind(out + "/d.md") == "md" and kind("../outside/e.pdf") == "pdf"  # the conversation used them
        refused(out + "/c.md", 403)   # outside the folder and never mentioned
        refused("link.md", 403)       # a link out of the folder, to that file
        refused(".env", 415)        # not a kind it shows
        refused(".notes.md", 403)   # hidden
        refused("docs/credentials.json", 403)
        refused("~/.ssh/notes.md", 403)
        refused("tool.bin", 415)
        refused("docs/missing.md", 404)
        refused(out + "/b.md", 403)
        refused(out + "/note.md", 403)
        f.grant_links("s", proj + "/docs/a.md", _read(proj + "/docs/a.md"))  # a.md was opened
        f.grant_links("s", out + "/d.md", _read(out + "/d.md"))              # and d.md
        assert kind(out + "/b.md") == "md" and kind(out + "/note.md") == "md", "files they link to open next"
        refused(out + "/c.md", 403)
        assert {e["name"] for e in f.conversation_files(refs, proj)} == {"d.md", "e.pdf"}
        assert [e["name"] for e in f.folder_files(proj)] == ["a.md"], "documents only, and no links out"
    finally:
        f.HOME = saved_home
        f.GRANTS.clear()
        f.GRANTS.update(saved_grants)


def test_agents_and_background_commands():
    a = cw.agents
    d = tempfile.mkdtemp()
    sid = "sess-1"
    tpath = os.path.join(d, sid + ".jsonl")
    sub = os.path.join(d, sid, "subagents")
    os.makedirs(sub)
    ts = lambda m: f"2026-11-29T01:{m:02d}:00Z"
    use = lambda tid, name, **inp: {"type": "tool_use", "id": tid, "name": name, "input": inp}
    result = lambda tid, m, tur, text="": {"type": "user", "timestamp": ts(m), "toolUseResult": tur, "message": {
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}]}]}}
    _jl(tpath, [
        {"type": "assistant", "timestamp": ts(0), "message": {"role": "assistant", "content": [
            use("tuA", "Agent", description="Review the design", subagent_type="general-purpose", model="fable",
                run_in_background=True, prompt="Write it to /tmp/r.md"),
            use("tuB", "Bash", command="sleep 99", description="Watch the runs", run_in_background=True),
            use("tuC", "Bash", command="sleep 5", description="Short wait", run_in_background=True),
            use("tuF", "Agent", description="Find the bug", subagent_type="Explore", prompt="look")]}},
        result("tuA", 1, {"status": "async_launched", "agentId": "agA", "isAsync": True}, "launched"),
        result("tuB", 1, {"backgroundTaskId": "bgB"}),
        result("tuC", 1, {"backgroundTaskId": "bgC"}),
        result("tuF", 2, {"status": "completed", "agentId": "agF"}, "Found it in parse()."),
        {"type": "assistant", "timestamp": ts(3), "message": {"role": "assistant", "content": [use("tuK", "TaskStop", task_id="bgC")]}},
    ])
    _jl(os.path.join(sub, "agent-agA.jsonl"), [
        {"type": "user", "isSidechain": True, "message": {"role": "user", "content": "Write it to /tmp/r.md"}},
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Reading the code."}, use("x1", "Bash", command="ls", description="List files")]}},
    ])
    with open(os.path.join(sub, "agent-agA.meta.json"), "w") as fh:
        json.dump({"agentType": "general-purpose", "description": "Review the design", "toolUseId": "tuA",
                   "model": "fable", "requestShape": "background"}, fh)
    v = a.view(tpath, sid, alive=True)
    ag = {x["description"]: x for x in v["agents"]}
    rev = ag["Review the design"]
    assert rev["status"] == "running" and rev["id"] == "agA" and rev["viewable"], rev
    assert rev["tools"] == 1 and rev["last"] == "Bash: List files" and rev["say"] == "Reading the code.", rev
    assert ag["Find the bug"]["status"] == "done" and "parse()" in ag["Find the bug"]["summary"]
    assert {x["id"]: x["status"] for x in v["tasks"]} == {"bgB": "running", "bgC": "stopped"}
    assert a.counts(tpath, sid, True) == (1, 1, "Review the design")
    # The agent's notification ends it; Claude Code's in-flight list (Stop hook) ends the command.
    with open(tpath, "a") as fh:
        fh.write(json.dumps({"type": "user", "timestamp": ts(9), "message": {"role": "user", "content":
            "<task-notification>\n<task-id>agA</task-id>\n<status>completed</status>\n<summary>Agent done</summary>\n"
            "<result>Report in /tmp/r.md</result>\n</task-notification>"}}) + "\n")
    v = a.view(tpath, sid, alive=True, live={"at": time.time(), "ids": []})
    assert [(x["status"], x["summary"]) for x in v["agents"] if x["id"] == "agA"] == [("done", "Report in /tmp/r.md")]
    assert {x["id"]: x["status"] for x in v["tasks"]} == {"bgB": "ended", "bgC": "stopped"}
    assert a.task_output(tpath, sid, "../../etc/passwd") is None and a.task_output(tpath, sid, "nope") is None
    # Its own conversation: the instructions, what it said, and its tool calls.
    real = cw.transcript_path
    cw.transcript_path = lambda s, search=True: tpath
    try:
        h = cw.history(sid, agent="tuA")
        assert [(i["role"], i["text"]) for i in h["items"]] == [
            ("user", "Write it to /tmp/r.md"), ("assistant", "Reading the code."), ("tool", "Bash: ls")], h
        assert cw.history(sid, agent="nobody") is None
    finally:
        cw.transcript_path = real
    # Tool rows carry what the phone can open.
    assert cw.tool_item({"name": "Write", "input": {"file_path": cw.HOME + "/x/r.md"}}, "t")["file"] == "~/x/r.md"
    assert cw.tool_item({"name": "Agent", "id": "tu9", "input": {"description": "Explore"}}, "t")["agent"] == "tu9"
    assert cw.tool_item({"name": "SubagentHandback", "input": {"message": "Done."}}, "t") == {
        "role": "assistant", "text": "Done.", "ts": "t"}


def test_host_check():
    class Req:
        def __init__(self, host):
            self.headers = {} if host is None else {"Host": host}
    ok = lambda host, app=True: cw.host_ok(Req(host), app)
    assert ok("127.0.0.1:8787") and ok("localhost:8788", False) and ok("[::1]:8787") and ok("mac.example.ts.net")
    assert not ok("mac.example.ts.net", False), "the hook port is for this Mac only"
    for bad in ("evil.example:8787", "127.0.0.1.evil.example", "ts.net.evil.example", "", None):
        assert not ok(bad), bad


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok ", t.__name__)
    print(f"{len(tests)} tests passed")
