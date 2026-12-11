#!/bin/sh
# Claude Watch: runs in the background after each of Claude's turns (an asyncRewake Stop hook) and
# waits for a message you send from the phone. When one comes, it prints it on stderr and exits 2,
# which starts Claude again with it. It exits 0, doing nothing, when the server lets it go (another
# turn ended since, the session closed, answering from the phone is off) or is gone for 10 minutes.
ev=$(cat)
fails=0
while :; do
  out=$(printf '%s' "$ev" | /usr/bin/curl -s -X POST -H 'Content-Type: application/json' -H 'Expect:' \
    --connect-timeout 1 -m 604800 -w '\n%{http_code}' --data-binary @- \
    "http://127.0.0.1:8788/wake?ppid=$PPID" 2>/dev/null)
  case $(printf '%s' "$out" | tail -n 1) in
    200) printf '%s' "$out" | sed '$d' >&2; exit 2 ;;
    204|4??) exit 0 ;;
  esac
  # No answer: the server is restarting or stopped. Try again for a while.
  fails=$((fails + 1))
  [ "$fails" -ge 120 ] && exit 0
  sleep 5
done
