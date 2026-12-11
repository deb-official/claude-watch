"""The two HTTP servers over real sockets: whom they answer, what they refuse, and the headers they send.

Both servers run in this process on free ports. Every file they keep is in a temporary folder, and the
/usage refresher is off, so nothing here touches the Mac's real Claude Watch or Claude Code.
"""
import http.client
import json

import pytest

import control
import server as cw

SID = "9a7c1f0e-5b2d-4c3e-8f61-2d4b7a9e0c13"
TAILNET_NAME = "mac.example.ts.net"


@pytest.fixture(scope="module")
def ports(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("claude-watch")
    names = ("SUBS_FILE", "CLAUDE_JSON", "LIMITS_FILE", "VAPID_PUBLIC", "USAGE_REFRESH")
    saved = {n: getattr(cw, n) for n in names}
    saved_control = (control.CONFIG_FILE, control.PASSKEYS_FILE, control.AUDIT_FILE)
    cw.SUBS_FILE, cw.CLAUDE_JSON, cw.LIMITS_FILE = (str(tmp / n) for n in ("subs.json", "claude.json", "limits.json"))
    cw.VAPID_PUBLIC, cw.USAGE_REFRESH = "BTestKey", False
    control.CONFIG_FILE, control.PASSKEYS_FILE, control.AUDIT_FILE = (str(tmp / n) for n in ("c.json", "p.json", "a.log"))
    control.update_config(rp_id=TAILNET_NAME)  # so nothing asks Tailscale
    app, hook = cw.serve(0, cw.AppHandler), cw.serve(0, cw.HookHandler)
    yield app.server_address[1], hook.server_address[1]
    for srv in (app, hook):
        srv.shutdown()
        srv.server_close()
    for n, v in saved.items():
        setattr(cw, n, v)
    control.CONFIG_FILE, control.PASSKEYS_FILE, control.AUDIT_FILE = saved_control
    control._cfg["mtime"] = None


@pytest.fixture(autouse=True)
def fresh_sessions():
    for state in (cw.SESS, cw.REG, cw.REG_BY_PID, cw.HOLDS, cw.OUTBOX, cw.STOP_ASKED):
        state.clear()


def request(port, method, path, body=None, headers=None):
    """(status, headers, body) of one request, addressed to 127.0.0.1 unless headers say otherwise."""
    hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=hdrs)
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def hook_event(hook_port, name, **fields):
    status, _, body = request(hook_port, "POST", "/hook?ppid=0",
                              body={"hook_event_name": name, "session_id": SID, "cwd": "/tmp/webshop", **fields})
    assert (status, body) == (204, b""), "hook.sh gets nothing back, so Claude Code carries on"


def state(app_port):
    status, _, body = request(app_port, "GET", "/api/state")
    assert status == 200
    return json.loads(body)


# ---- What the app server serves ----

def test_the_app_is_served_with_a_strict_content_security_policy(ports):
    status, headers, body = request(ports[0], "GET", "/")
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert b"<title>Claude Watch</title>" in body
    csp = headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert headers["x-content-type-options"] == "nosniff" and headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("path", ["/server.py", "/../server.py", "/%2e%2e/control.py", "/web/app.js",
                                  "/data/passkeys.json", "/data/vapid_private.pem", "/.git/config", "/README.md"])
def test_only_the_apps_own_files_are_served(ports, path):
    assert request(ports[0], "GET", path)[0] == 404


@pytest.mark.parametrize("path", ["/app.js", "/markdown.js", "/sw.js", "/app.css", "/manifest.webmanifest"])
def test_the_app_files_are_served_with_their_types(ports, path):
    status, headers, _ = request(ports[0], "GET", path)
    assert status == 200 and headers["content-type"] == cw.STATIC[path][1]


# ---- Whom the servers answer ----

@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example", "localhost.evil.example:8787",
                                  "ts.net.evil.example", ""])
def test_requests_for_other_names_are_refused(ports, host):
    """DNS rebinding: a web page can point a name of its own at 127.0.0.1, but not change the Host it sends."""
    app, hook = ports
    assert request(app, "GET", "/api/state", headers={"Host": host})[0] == 403
    assert request(app, "POST", "/api/unsubscribe", body={"endpoint": "x"}, headers={"Host": host})[0] == 403
    assert request(hook, "POST", "/hook", body={"session_id": SID}, headers={"Host": host})[0] == 403


def test_the_tailnet_name_reaches_the_app_but_not_the_hook_port(ports):
    app, hook = ports
    assert request(app, "GET", "/api/state", headers={"Host": TAILNET_NAME})[0] == 200
    assert request(hook, "POST", "/hook", body={"session_id": SID}, headers={"Host": TAILNET_NAME})[0] == 403
    assert request(hook, "POST", "/pair", headers={"Host": TAILNET_NAME})[0] == 403


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"Origin": "null"},
                                     {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Mode": "no-cors"}])
def test_the_hook_port_refuses_web_pages(ports, headers):
    """A page open on the Mac can send a plain-text POST to 127.0.0.1 without asking first. Browsers mark such
    requests, and the hook scripts' curl never sends these headers, so the hook port refuses all of them."""
    app, hook = ports
    assert request(hook, "POST", "/pair", headers=headers)[0] == 403
    event = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": SID, "cwd": "/tmp/webshop"})
    assert request(hook, "POST", "/hook", body=event.encode(), headers={"Content-Type": "text/plain", **headers})[0] == 403
    assert request(hook, "GET", "/debug", headers=headers)[0] == 404
    assert all(r["id"] != SID for r in state(app)["sessions"])


@pytest.mark.parametrize("ids", [{"session_id": "../../../tmp/x"}, {"session_id": "a/b"},
                                 {"agent_id": "../agent"}, {"session_id": ["not", "a", "string"]}])
def test_hook_events_with_unsafe_ids_are_ignored(ports, ids):
    """Session and agent ids name folders and files, so ids that could reach outside them are never used."""
    app, hook = ports
    event = {"hook_event_name": "UserPromptSubmit", "session_id": SID, "cwd": "/tmp/webshop", "prompt": "hi", **ids}
    assert request(hook, "POST", "/hook", body=event)[0] == 204
    assert all(r["id"] != event["session_id"] for r in state(app)["sessions"] if isinstance(event["session_id"], str))
    assert all(r["id"] != SID for r in state(app)["sessions"])


@pytest.mark.parametrize(("headers", "what"), [
    ({"Content-Type": "text/plain"}, "a request a plain HTML form could send"),
    ({"Content-Type": "application/x-www-form-urlencoded"}, "a form post"),
    ({"Origin": "https://evil.example"}, "a request from another site"),
    ({"Origin": "http://localhost:1"}, "a request from another local page"),
])
def test_posts_need_json_from_the_apps_own_origin(ports, headers, what):
    assert request(ports[0], "POST", "/api/unsubscribe", body={"endpoint": "x"}, headers=headers)[0] == 403, what


def test_a_push_subscription_round_trip(ports):
    app = ports[0]
    origin = {"Origin": f"http://127.0.0.1:{app}"}
    sub = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": "BKey", "auth": "secret"}}
    assert request(app, "POST", "/api/subscribe", body=sub, headers=origin)[0] == 200
    assert state(app)["subscribers"] == 1
    assert request(app, "POST", "/api/unsubscribe", body={"endpoint": sub["endpoint"]}, headers=origin)[0] == 200
    assert state(app)["subscribers"] == 0
    bad = {"endpoint": "http://not-https.example/abc", "keys": {"p256dh": "BKey", "auth": "secret"}}
    assert request(app, "POST", "/api/subscribe", body=bad)[0] == 400
    assert request(app, "GET", "/api/vapid-public-key")[2] == b'{"key": "BTestKey"}'


# ---- Hook events reach the phone ----

def test_a_permission_prompt_shows_as_needing_you(ports):
    app, hook = ports
    hook_event(hook, "UserPromptSubmit", prompt="Run the tests, then push the branch")
    assert next(r for r in state(app)["sessions"] if r["id"] == SID)["state"] == "working"
    hook_event(hook, "PreToolUse", tool_name="Bash", tool_input={"command": "git push origin main"}, tool_use_id="t1")
    hook_event(hook, "Notification", notification_type="permission_prompt",
               message="Claude needs your permission to use Bash")
    s = state(app)
    row = next(r for r in s["sessions"] if r["id"] == SID)
    assert (row["state"], row["kind"], row["detail"]) == ("needs_you", "Permission", "Bash: git push origin main"), row
    assert row["name"] == "webshop" and s["needs_you"] == 1
    assert s["control"] == {"ready": False, "enabled": True, "paired": 0}, "no phone is set up to answer"
    hook_event(hook, "PostToolUse", tool_name="Bash", tool_input={"command": "git push origin main"}, tool_use_id="t1")
    assert next(r for r in state(app)["sessions"] if r["id"] == SID)["state"] == "working", "answered on the Mac"
    hook_event(hook, "SessionEnd")
    assert all(r["id"] != SID for r in state(app)["sessions"])


def test_the_hook_port_answers_nothing_but_hooks_and_debug(ports):
    hook = ports[1]
    assert request(hook, "GET", "/")[0] == 404
    assert request(hook, "GET", "/api/state")[0] == 404
    status, _, body = request(hook, "GET", "/debug")
    assert status == 200 and set(json.loads(body)) >= {"recent", "sessions"}
    status, _, body = request(hook, "POST", "/hook", body=b"{broken", headers={"Content-Type": "application/json"})
    assert status == 204, "a bad event is logged and ignored, never an error for Claude Code"


# ---- Answering needs a passkey ----

def test_answering_needs_a_phone_that_is_set_up(ports):
    app = ports[0]
    status, _, body = request(app, "POST", "/api/control/challenge", body={})
    assert status == 403 and "Set up" in json.loads(body)["error"]
    status, _, _ = request(app, "POST", "/api/control/act",
                           body={"challenge": "made-up", "credential": {"id": "x"}, "action": "allow", "hold": "h"})
    assert status == 403


def test_a_pairing_code_comes_from_the_mac_and_works_once(ports):
    app, hook = ports
    assert request(app, "POST", "/api/control/setup/begin", body={"code": "000000"})[0] == 403, "no code issued yet"
    status, _, body = request(hook, "POST", "/pair")
    code = json.loads(body)["code"]
    assert status == 200 and len(code) == 6 and code.isdigit()
    status, _, body = request(app, "POST", "/api/control/setup/begin", body={"code": code})
    options = json.loads(body)["options"]
    assert status == 200 and options["rp"]["id"] == TAILNET_NAME
    assert options["authenticatorSelection"]["userVerification"] == "required", "Face ID, not just a tap"
    assert request(app, "POST", "/api/control/setup/begin", body={"code": code})[0] == 403, "a code works once"


def test_wrong_codes_use_up_the_code(ports):
    app, hook = ports
    code = json.loads(request(hook, "POST", "/pair")[2])["code"]
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    for _ in range(control.PAIR_TRIES):
        assert request(app, "POST", "/api/control/setup/begin", body={"code": wrong})[0] == 403
    assert request(app, "POST", "/api/control/setup/begin", body={"code": code})[0] == 403, "guessing is capped"


# ---- Bad input is refused, never crashed on ----

def test_bad_input_gets_a_clear_refusal(ports):
    app = ports[0]
    assert request(app, "GET", "/api/history?id=../../etc/passwd")[0] == 404
    assert request(app, "GET", f"/api/history?id={SID}&limit=lots")[0] == 400
    assert request(app, "GET", "/api/file?id=nope&path=/etc/passwd")[0] == 404
    assert request(app, "GET", "/api/raw?id=nope&path=~/.ssh/id_ed25519")[0] == 404
    assert request(app, "GET", "/api/agents?id=nope")[0] == 404
    status, _, body = request(app, "POST", "/api/subscribe", body=b"{not json", headers={"Content-Type": "application/json"})
    assert (status, json.loads(body)) == (400, {"error": "bad json"})
    assert request(app, "POST", "/api/no-such-thing", body={})[0] == 404
