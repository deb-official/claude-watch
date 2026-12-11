#!/bin/sh
# Claude Watch: lets your phone answer this request (a permission, question or plan approval). Once
# a phone is set up (./ctl.sh pair), the server holds the request until the phone answers. Claude
# Code shows its own dialog on the Mac at the same time and takes whichever answer comes first; when
# you answer on the Mac, the server lets this hook go with nothing. Prints the hook decision JSON,
# or nothing. Always exits 0: if the server is down, nothing changes.
/usr/bin/curl -s -f -X POST -H 'Content-Type: application/json' -H 'Expect:' \
  --connect-timeout 0.5 -m 43200 --data-binary @- "http://127.0.0.1:8788/decide?ppid=$PPID" 2>/dev/null
exit 0
