#!/usr/bin/env bash
# Fail when HEAD is behind the sync base (default: origin/main).
# Ahead-of-base feature commits are expected and do not fail the check.
#
# SYNC_IGNORE_MERGE_COMMITS=1 counts only non-merge commits as "behind". The dev -> main
# promotion uses it: each promotion leaves a merge commit on main that dev never receives,
# and that commit carries no change dev lacks (ADR-070).
#
# Standalone: this repository does not source a shared shell-utils script.
#
# Usage:
#   /bin/bash .github/scripts/branch_sync_check.sh
#   BASE_REF=origin/main /bin/bash .github/scripts/branch_sync_check.sh
#   BASE_REF=origin/main HEAD_REF=origin/dev SYNC_IGNORE_MERGE_COMMITS=1 \
#     /bin/bash .github/scripts/branch_sync_check.sh
#
# SYNC_FIX_HINT replaces the default "merge the base into the head" advice, for checks where
# that is not how the fix is made (dev-drift: a main -> dev PR, since dev takes PRs only).
#
# SYNC_MISSING_HINT is added to the error when the base or head ref does not exist (dev-drift:
# dev was deleted, usually by the promotion merge, and has to be restored).

set -euo pipefail

BASE_REF="${BASE_REF:-origin/main}"
HEAD_REF="${HEAD_REF:-HEAD}"
SYNC_IGNORE_MERGE_COMMITS="${SYNC_IGNORE_MERGE_COMMITS:-}"
SYNC_FIX_HINT="${SYNC_FIX_HINT:-Merge ${BASE_REF} into ${HEAD_REF}, then push - e.g. git fetch origin && git merge ${BASE_REF}}"
SYNC_MISSING_HINT="${SYNC_MISSING_HINT:-}"

missing_ref() {
    local message="$1${SYNC_MISSING_HINT:+ ${SYNC_MISSING_HINT}}"
    echo "ERROR: ${message}" >&2
    if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then
        echo "::error::${message}"
        printf '## Branch sync\n\n%s\n' "${message}" >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
    fi
    exit 1
}

if ! git rev-parse --verify "${BASE_REF}" >/dev/null 2>&1; then
    missing_ref "Base ref not found: ${BASE_REF} (fetch it first, e.g. git fetch origin main)."
fi

if ! git rev-parse --verify "${HEAD_REF}" >/dev/null 2>&1; then
    missing_ref "Head ref not found: ${HEAD_REF}."
fi

if [[ "${SYNC_IGNORE_MERGE_COMMITS}" == "1" ]]; then
    behind="$(git rev-list --count --no-merges "${HEAD_REF}..${BASE_REF}")"
else
    behind="$(git rev-list --count "${HEAD_REF}..${BASE_REF}")"
fi
ahead="$(git rev-list --count "${BASE_REF}..${HEAD_REF}")"
merge_base="$(git merge-base "${HEAD_REF}" "${BASE_REF}")"

echo "sync check: head=${HEAD_REF} base=${BASE_REF}"
echo "merge-base=${merge_base}"
echo "behind=${behind} ahead=${ahead} ignore_merge_commits=${SYNC_IGNORE_MERGE_COMMITS:-0}"

if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then
    {
        echo "## Branch sync"
        echo ""
        echo "| | |"
        echo "| :--- | :--- |"
        echo "| Head | \`${HEAD_REF}\` |"
        echo "| Base | \`${BASE_REF}\` |"
        echo "| Merge-base | \`${merge_base}\` |"
        echo "| Behind base | ${behind} |"
        echo "| Ahead of base | ${ahead} |"
    } >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
fi

if [[ "${behind}" -gt 0 ]]; then
    echo "ERROR: ${HEAD_REF} is ${behind} commit(s) behind ${BASE_REF}." >&2
    echo "ERROR: ${SYNC_FIX_HINT}" >&2
    if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then
        echo "::error::${HEAD_REF} is ${behind} commit(s) behind ${BASE_REF}. ${SYNC_FIX_HINT}"
    fi
    exit 1
fi

echo "Branch is not behind ${BASE_REF} (in sync for merge purposes)."
exit 0
