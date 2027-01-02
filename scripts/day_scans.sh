#!/usr/bin/env bash
# Runs the pre-market scan at set New York times and saves each one. Used by .github/workflows/day.yml.
set -u
export TZ=America/New_York
git config user.name "screener-bot"
git config user.email "screener-bot@users.noreply.github.com"

save() {
  git add docs/data/day.json
  git diff --cached --quiet && return 0
  git commit -qm "Day scan $(date -u '+%F %H:%M')"
  for i in 1 2 3 4 5; do
    if git pull --rebase -X theirs && git push; then return 0; fi
    echo "Push failed (try $i of 5), retrying in 10 seconds"
    git rebase --abort 2>/dev/null || true
    sleep 10
  done
  return 1
}

# The pre-market brief goes to Telegram once a day. The date it was last sent is kept on its own small branch.
sent() { git fetch -q --depth 1 origin brief-state 2>/dev/null && [ "$(git show FETCH_HEAD:sent.txt 2>/dev/null)" = "$(date +%F)" ]; }
mark_sent() {
  local d; d=$(mktemp -d); date +%F > "$d/sent.txt"
  local b; b=$(git hash-object -w "$d/sent.txt")
  local t; t=$(printf '100644 blob %s\tsent.txt\n' "$b" | git mktree)
  git push -qf origin "$(git commit-tree "$t" -m 'Brief sent')":refs/heads/brief-state || echo "Could not save that the brief was sent"
}
brief() {
  [ "$(date +%H%M)" -lt 1000 ] || return 0
  if sent; then return 0; fi
  git pull -q --rebase -X theirs || git rebase --abort 2>/dev/null || true
  for i in 1 2; do
    if python scripts/telegram_brief.py; then mark_sent; return 0; fi
    sleep 20
  done
}

if [ "${1:-}" = "workflow_dispatch" ]; then
  python scripts/build_day.py && save
  r=$?
  python scripts/telegram_brief.py --test || r=1
  exit $r
fi

ok=1
briefed=0
for at in 08:10 08:50 09:15; do
  now=$(date +%s); then=$(date -d "$at" +%s)
  # the brief goes out at 8:30, after the first scan. If this run started late, it goes out straight away
  if [ "$at" != "08:10" ] && [ $briefed -eq 0 ]; then
    b=$(date -d 08:30 +%s)
    if [ "$b" -gt "$now" ]; then echo "Waiting until 08:30 New York for the brief"; sleep $((b - now)); fi
    brief; briefed=1; now=$(date +%s)
  fi
  # a scan time that has passed by more than 20 minutes is skipped, unless it is the last one
  if [ $((now - then)) -gt 1200 ] && [ "$at" != "09:15" ]; then continue; fi
  if [ "$then" -gt "$now" ]; then echo "Waiting until $at New York"; sleep $((then - now)); fi
  if python scripts/build_day.py && save; then ok=0; fi
done
exit $ok
