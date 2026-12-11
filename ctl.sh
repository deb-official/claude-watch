#!/bin/sh
# Claude Watch control.  ./ctl.sh install | hooks | restart | status | logs | phone | pair | control [on|off] | unpair | uninstall
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL=local.claude-watch
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
TS=$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)

case "$1" in
  install)
    mkdir -p "$DIR/data" "$HOME/Library/LaunchAgents" && chmod 700 "$DIR/data"
    sed "s#__DIR__#$DIR#g" "$DIR/launchd.plist" > "$PLIST"
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
    launchctl bootstrap "$DOMAIN" "$PLIST" && echo "Service installed and started. It starts again at every login."
    ;;
  hooks)
    # Add Claude Watch's hooks and status line to ~/.claude/settings.json (it keeps a copy of the old file; safe to run again).
    "$DIR/.venv/bin/python" "$DIR/scripts/claude_settings.py" add
    ;;
  restart)
    launchctl kickstart -k "$DOMAIN/$LABEL" && echo "Restarted."
    ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "^\s+(state|pid) =" || echo "Service not loaded."
    /usr/bin/python3 -c '
import json, urllib.request
local = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
d = json.load(local.open("http://127.0.0.1:8787/api/state", timeout=2))
print(len(d["sessions"]), "sessions,", d["needs_you"], "need you,", d["subscribers"], "phone(s) signed up for pushes")
for r in d["sessions"]:
    print("  %-9s %-28s %s" % (r["state"], r["name"][:28], r["detail"][:70]))' 2>/dev/null || echo "Server not answering on 127.0.0.1:8787."
    ;;
  logs)
    tail -n 40 -f "$DIR/data/server.log"
    ;;
  phone)
    # Share the app with your own devices on your tailnet (HTTPS, never the public internet).
    "$TS" serve --bg --https=443 http://127.0.0.1:8787 && "$TS" serve status
    ;;
  pair)
    # A one-time code (10 minutes) to set up a phone to answer. In the app: Answer from this iPhone > Set up.
    # Passkeys belong to the app's web address, this Mac's Tailscale name. Read it here: the Tailscale
    # command only works from a terminal, not from the background service.
    RP=$("$TS" status --json 2>/dev/null | /usr/bin/python3 -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null)
    [ -n "$RP" ] || { echo "Couldn't read this Mac's Tailscale name. Is Tailscale running and signed in?"; exit 1; }
    (cd "$DIR" && .venv/bin/python -c 'import sys, control; control.rp_id() == sys.argv[1] or control.update_config(rp_id=sys.argv[1])' "$RP") || exit 1
    /usr/bin/python3 -c '
import json, sys, urllib.request
local = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
try:
    d = json.load(local.open(urllib.request.Request("http://127.0.0.1:8788/pair", data=b"{}", method="POST"), timeout=3))
except Exception:
    sys.exit("Server not answering on 127.0.0.1:8788. Try ./ctl.sh restart.")
print("Pairing code:  %s   (works once, for %d minutes)" % (d["code"], d["minutes"]))
print("On the iPhone: open Claude Watch, scroll to Answer from this iPhone, tap Set up, enter the code.")'
    ;;
  control)
    # on | off: let set-up phones answer (alongside the Mac's own dialogs), or make them watch only.
    case "$2" in
      on|off)
        cd "$DIR" && .venv/bin/python -c 'import sys, control; control.update_config(enabled=sys.argv[1] == "on"); control.audit("answering turned " + sys.argv[1])' "$2" \
          && echo "Answering from the phone is $2."
        ;;
      *)
        cd "$DIR" && .venv/bin/python - <<'PY'
import json, control
print("Answering from the phone:", "on" if control.enabled() else "off (./ctl.sh control on)")
keys = control.passkeys()
print("Phones set up:", len(keys) or "none (./ctl.sh pair)")
for k in keys:
    print("  %s, set up %s%s" % (k.get("name"), k.get("created"), ", last used " + k["last_used"] if k.get("last_used") else ""))
try:
    lines = open(control.AUDIT_FILE).read().splitlines()[-10:]
except OSError:
    lines = []
if lines:
    print("Recent (data/control.log):")
    for line in lines:
        d = json.loads(line)
        print("  %s  %s  %s" % (d.pop("time"), d.pop("action"), ", ".join("%s: %s" % kv for kv in d.items())))
PY
        ;;
    esac
    ;;
  unpair)
    # Remove every phone's passkey: phones can only watch until set up again.
    rm -f "$DIR/data/passkeys.json"
    cd "$DIR" && .venv/bin/python -c 'import control; control.audit("all phones removed")'
    echo "All phones removed; they can only watch now. You can also delete the Claude Watch passkey in the iPhone's Passwords app."
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null; rm -f "$PLIST"
    "$TS" serve --https=443 off 2>/dev/null
    echo "Service removed."
    PY=/usr/bin/python3; [ -x "$DIR/.venv/bin/python" ] && PY="$DIR/.venv/bin/python"
    "$PY" "$DIR/scripts/claude_settings.py" remove
    ;;
  *)
    echo "usage: $0 install | hooks | restart | status | logs | phone | pair | control [on|off] | unpair | uninstall"; exit 1
    ;;
esac
