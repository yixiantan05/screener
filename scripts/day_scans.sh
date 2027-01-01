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

if [ "${1:-}" = "workflow_dispatch" ]; then
  python scripts/build_day.py && save
  exit $?
fi

ok=1
for at in 08:00 08:45 09:15; do
  now=$(date +%s); then=$(date -d "$at" +%s)
  # a scan time that has passed by more than 20 minutes is skipped, unless it is the last one
  if [ $((now - then)) -gt 1200 ] && [ "$at" != "09:15" ]; then continue; fi
  if [ "$then" -gt "$now" ]; then echo "Waiting until $at New York"; sleep $((then - now)); fi
  if python scripts/build_day.py && save; then ok=0; fi
done
exit $ok
