#!/usr/bin/env bash
set -euo pipefail

MESSAGE="${1:-chore(dayan): persist delivery self-heal state}"
STATE_FILE="scripts/dayan_test_publisher/state.json"

if [[ ! -f "$STATE_FILE" ]]; then
  echo "DAYAN_STATE_PERSIST_SKIPPED reason=state_file_missing"
  exit 0
fi

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add "$STATE_FILE"

if git diff --cached --quiet; then
  echo "DAYAN_STATE_PERSIST_NO_CHANGES"
  exit 0
fi

git commit -m "$MESSAGE"

for attempt in 1 2 3 4; do
  git fetch origin main
  if ! git rebase origin/main; then
    git rebase --abort || true
    echo "DAYAN_STATE_PERSIST_CONFLICT; refusing to discard state."
    exit 1
  fi
  if git push origin HEAD:main; then
    echo "DAYAN_STATE_PERSISTED"
    exit 0
  fi
  echo "DAYAN_STATE_PUSH_RETRY attempt=$attempt"
  sleep $((attempt * 5))
done

echo "DAYAN_STATE_PERSIST_FAILED"
exit 1
