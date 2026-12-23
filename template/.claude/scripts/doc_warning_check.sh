#!/usr/bin/env bash
# Fails when the compile reports XML-documentation defects.
#
# These warnings ship in a green build: nothing fails on them, and a build that is up to date
# prints none. So this builds, then reads the diagnostics file the compile wrote.
# doc_defects.py owns which codes are defects and prints them.
#
# Usage: doc_warning_check.sh [--quiet]
# Exit 0 = no defects. Exit 1 = defects (list on stdout). Exit 2 = build failed, or no diagnostics file to read.

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJ="$REPO/{{PROJECT_NAME}}.csproj"
QUIET=0
[[ "${1:-}" == "--quiet" ]] && QUIET=1

LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT

if ! dotnet build "$PROJ" >"$LOG" 2>&1; then
    echo "doc_warning_check: BUILD FAILED — cannot assess doc warnings." >&2
    grep -E 'error [A-Z]+[0-9]+' "$LOG" | head -20 >&2
    exit 2
fi

OUT="$(python3 "$REPO/.claude/scripts/doc_defects.py" "$REPO")"
CODE=$?
[[ $CODE -eq 0 && $QUIET -eq 1 ]] || printf '%s\n' "$OUT"
exit $CODE
