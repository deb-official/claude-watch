#!/bin/sh
# Claude Watch status line. Claude Code runs this with the session's status as JSON on stdin.
# 1) Saves the plan limits (5-hour and weekly use) for the phone app, when Claude Code provides them.
# 2) Prints a compact status line: model · context · 5-hour · weekly.
in=$(cat)
dir="$HOME/claude-watch/data"
if printf '%s' "$in" | /usr/bin/jq -e '.rate_limits | type == "object" and length > 0' >/dev/null 2>&1; then
  tmp="$dir/limits.$$.tmp"
  # Write to a temporary file, then move it into place; if either step fails, remove the temporary file.
  # shellcheck disable=SC2015
  printf '%s' "$in" | /usr/bin/jq -c --argjson ts "$(date +%s)" \
    '{ts: $ts, session_id: .session_id, rate_limits: .rate_limits}' > "$tmp" 2>/dev/null \
    && mv -f "$tmp" "$dir/limits.json" || rm -f "$tmp"
fi
printf '%s' "$in" | /usr/bin/jq -r '[
  .model.display_name,
  (if .context_window.used_percentage != null then "ctx \(.context_window.used_percentage | floor)%" else empty end),
  (if .rate_limits.five_hour then "5h \(.rate_limits.five_hour.used_percentage | floor)%" else empty end),
  (if .rate_limits.seven_day then "7d \(.rate_limits.seven_day.used_percentage | floor)%" else empty end)
] | map(select(. != null)) | join(" · ")' 2>/dev/null
exit 0
