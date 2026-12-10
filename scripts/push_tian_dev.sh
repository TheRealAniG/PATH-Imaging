#!/usr/bin/env bash
# Commit every change in this repo and push it to tian-dev on GitHub.
#   bash scripts/push_tian_dev.sh "What changed"
# Shows what it is about to commit first. Stops if you are not on tian-dev, or if there is nothing to commit.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ $# -ne 1 || -z "$1" ]]; then
    echo 'Usage: bash scripts/push_tian_dev.sh "What changed"' >&2
    exit 1
fi
branch=$(git rev-parse --abbrev-ref HEAD)
if [[ "$branch" != "tian-dev" ]]; then
    echo "On branch $branch, not tian-dev: git checkout tian-dev first." >&2
    exit 1
fi

git add -A
if git diff --cached --quiet; then
    echo "Nothing to commit."
else
    echo "Committing:"
    git diff --cached --stat
    git commit -m "$1"
fi
git pull --rebase origin tian-dev  # Takes in what teammates pushed, so the push is not refused
git push origin tian-dev
