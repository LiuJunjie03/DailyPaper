#!/usr/bin/env bash
# Called at checkout and immediately before publishing the audited snapshot.
set -euo pipefail

current=$(git rev-parse HEAD)
if [[ -n "${DEPLOY_SOURCE_SHA:-}" && "$DEPLOY_SOURCE_SHA" != "$current" ]]; then
  echo "::error::Audited source SHA does not match the checked-out commit."
  exit 1
fi
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
latest=$(git rev-parse refs/remotes/origin/main)
superseded=false
if [[ "$current" != "$latest" ]]; then
  if ! git merge-base --is-ancestor "$current" "$latest"; then
    echo "Skipping $current because it is no longer in main history."
    superseded=true
  elif git diff --quiet "$current" "$latest" -- \
      scripts daily_paper data tests pyproject.toml requirements.lock config.yaml .github/workflows .github/actions; then
    echo "Later commits do not change site inputs. Keeping $current."
  else
    code=$?
    if [[ "$code" != 1 ]]; then exit "$code"; fi
    echo "Skipping $current because site inputs changed in $latest."
    superseded=true
  fi
fi
echo "superseded=$superseded" >> "$GITHUB_OUTPUT"
