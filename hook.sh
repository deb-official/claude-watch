#!/bin/sh
# Claude Watch: forward this hook event (JSON on stdin) to the local Claude Watch server.
# It prints nothing, except when you asked from your phone to stop the session or sent it a
# message: then it prints the server's hook decision. Always exits 0, so it never blocks Claude.
/usr/bin/curl -s -f -X POST -H 'Content-Type: application/json' -H 'Expect:' \
  --connect-timeout 0.3 -m 1 --data-binary @- "http://127.0.0.1:8788/hook?ppid=$PPID" 2>/dev/null
exit 0
