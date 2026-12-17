#!/usr/bin/env bash
# worklog_relevance_sidecar.sh — the DeepSeek path of the worklog-relevance check.
#
# Sibling of .claude/workflows/worklog_relevance.js (the Anthropic path). BOTH read the same
# mandate, .claude/workflows/worklog_relevance.prompt.md — neither inlines its own copy. This
# wrapper only substitutes {{SCOPE}} and hands the file to deepseek_sidecar.sh (see that script's
# header for every flag below).
#
# The schema exists twice by necessity (JS object for the Workflow sandbox, .json file for
# --json-schema). Keep them in sync mechanically:
#     node .claude/scripts/schema_parity.js
#
# Usage:
#   worklog_relevance_sidecar.sh [-e EFFORT] [-m MODEL] [-D DOMAINS] [-R RECORD] [-T SECS] -- "SCOPE"
#   worklog_relevance_sidecar.sh -F scope.txt
#
#   -e  effort requested of the sidecar (default: low — the mandate is a converged spec)
#   -m  model                (default: flash, pinned EXPLICITLY rather than inherited —
#       this is a bounded classification task against a converged mandate, so the
#       expensive tier buys nothing and would cost ~3.1x on fresh tokens. Stating
#       it here makes the choice visible at the call site instead of implied.)
#   -D  comma-separated worklog domains to start the index scan from (advisory, not exhaustive)
#   -F  read the scope from a file instead of argv
#   -R  run-record path      (default: a temp file; -R is required for spend-ledger attribution)
#   -T  timeout seconds      (default: unset, per the sidecar)
#   -r  raw: print the sidecar's full JSON envelope instead of just the structured result
#
# Prints the structured `{"overlaps":[...]}` JSON on stdout; served model + cost on stderr.
# Exit codes: 0 ok · 2 bad usage · anything else propagated from deepseek_sidecar.sh.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"
MANDATE="$REPO/.claude/workflows/worklog_relevance.prompt.md"
SCHEMA="$REPO/.claude/workflows/worklog_relevance.schema.json"
SIDECAR="$SCRIPT_DIR/deepseek_sidecar.sh"

EFFORT="low"
MODEL="flash"   # explicit, not inherited — see -m in the header
DOMAINS=""
SCOPE_FILE=""
RECORD=""
TIMEOUT=""
RAW=0

# The dispatch preflight probes every *_sidecar.sh with --check; the launcher this wraps answers it.
if [ "${1:-}" = "--check" ]; then
  shift
  exec bash "$SIDECAR" --check -m "$MODEL" "$@"
fi

while getopts "e:m:D:F:R:T:r" opt; do
  case "$opt" in
    e) EFFORT="$OPTARG" ;;
    m) MODEL="$OPTARG" ;;
    D) DOMAINS="$OPTARG" ;;
    F) SCOPE_FILE="$OPTARG" ;;
    R) RECORD="$OPTARG" ;;
    T) TIMEOUT="$OPTARG" ;;
    r) RAW=1 ;;
    *) echo "bad usage; see header" >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[ "$EFFORT" != none ] || {
  echo 'effort none refused: worklog-relevance requires an effort rung' >&2
  exit 2
}
[ "${1:-}" = "--" ] && shift

if [ -n "$SCOPE_FILE" ]; then
  [ -f "$SCOPE_FILE" ] || { echo "scope file not found: $SCOPE_FILE" >&2; exit 2; }
  SCOPE="$(cat "$SCOPE_FILE")"
else
  SCOPE="${*:-}"
fi
[ -n "$SCOPE" ] || { echo "empty scope" >&2; exit 2; }
[ -f "$MANDATE" ] || { echo "mandate missing: $MANDATE" >&2; exit 2; }
[ -f "$SCHEMA" ]  || { echo "schema missing: $SCHEMA" >&2; exit 2; }

PROMPT_TMP="$(mktemp)"
RECORD_TMP=""
if [ -z "$RECORD" ]; then RECORD_TMP="$(mktemp)"; RECORD="$RECORD_TMP"; fi
cleanup() { rm -f "$PROMPT_TMP"; [ -n "$RECORD_TMP" ] && rm -f "$RECORD_TMP"; }
trap cleanup EXIT

# Substitute via python3, not sed — a scope containing / & \ or newlines would corrupt a sed script.
MANDATE_V="$MANDATE" SCOPE_V="$SCOPE" DOMAINS_V="$DOMAINS" OUT_V="$PROMPT_TMP" python3 - <<'PYEOF'
import os
text = open(os.environ["MANDATE_V"], encoding="utf-8").read()
scope = os.environ["SCOPE_V"].strip()
domains = os.environ.get("DOMAINS_V", "").strip()
if domains:
    scope += ("\n\nStart the index scan from these worklog domains, but do not treat them as "
              "exhaustive: " + domains)
if "{{SCOPE}}" not in text:
    raise SystemExit("mandate has no {{SCOPE}} placeholder — the two paths would diverge")
open(os.environ["OUT_V"], "w", encoding="utf-8").write(text.replace("{{SCOPE}}", scope))
PYEOF
[ $? -eq 0 ] || exit 2

# The mandate reads the Obsidian worklog, which lives OUTSIDE the repo the sidecar uses as its
# working dir, and headless auto-denies out-of-grant paths. The grant is therefore the ONE vault
# subtree, via --add-dir (sidecar -a) — not `-p bypassPermissions`, which disarms the whole
# permission system to solve a single-path problem.
# The narrower grant is only safe if it actually lands: a silent miss makes the check return an
# empty overlap list, which reads as "nothing relevant" rather than as a failure. The mandate's
# `checked.obsidianOpened` field is the tripwire — treat false as a broken run, not a clean one.
# The folder is the project's `vault_project_dir`, resolved by adaptation.py from the lock: no layout is held here.
VAULT_DIR="$(python3 "$REPO/.claude/tools/adaptation.py" vault dir)" || { echo "vault dir unresolved — the grant would not land" >&2; exit 2; }
[ -d "$VAULT_DIR" ] || { echo "vault dir missing: $VAULT_DIR — the grant would not land and the check would return a false empty" >&2; exit 2; }
ARGS=(-f "$PROMPT_TMP" -S "$SCHEMA" -t "-mcp:semantic-search,-mcp:ai-worker" -a "$VAULT_DIR" -G scout
      -l worklog:relevance -R "$RECORD" -d "$REPO" -e "$EFFORT" -o json)
[ -n "$MODEL" ] && ARGS+=(-m "$MODEL")
[ -n "$TIMEOUT" ] && ARGS+=(-T "$TIMEOUT")

OUTPUT="$(bash "$SIDECAR" "${ARGS[@]}")"
rc=$?

# A result whose own fields contradict each other is a failed output step, never a clean sweep: the
# sidecar would otherwise print a self-contradicting placeholder as if it were a real overlap check.
# This is the twin of `contradictions()` in .claude/workflows/worklog_relevance.js; the Workflow
# sandbox has no require, so (like the schema) the two runtimes cannot share one copy.
# tests/test_worklog_relevance_sidecar.py runs both over one fixture list, so neither drifts alone.
# The routes part after a contradiction: the Workflow route still holds its agent, so it re-asks once
# with the contradiction named; this one-shot CLI has no agent to re-ask, so it exits 1 for a rerun.
# The five rules follow from the mandate's definition of `checked.stoppedAt` (worklog_relevance.prompt.md).
CHECK_RC=0
BROKEN="$(OUT_V="$OUTPUT" python3 - <<'PYEOF'
import json, os, sys
try:
    data = json.loads(os.environ["OUT_V"])
except Exception:
    raise SystemExit(0)  # not JSON: the print path surfaces the prose verbatim
result = data.get("result") if isinstance(data, dict) else None
if isinstance(result, str):
    try:
        res = json.loads(result)
    except Exception:
        raise SystemExit(0)  # a prose result is surfaced verbatim, not a self-contradiction
elif isinstance(result, dict):
    res = result
else:
    raise SystemExit(0)
c = res.get("checked") if isinstance(res, dict) else None
ov = res.get("overlaps") if isinstance(res, dict) else None
if not isinstance(c, dict) or not isinstance(ov, list):
    sys.stdout.write("the result holds no `checked` record or no `overlaps` array")
    raise SystemExit(1)
found = []
listed = c["shortlisted"] if isinstance(c.get("shortlisted"), list) else []
position = c.get("stoppedAt")
verified = position in ("verified-none", "verified-overlaps")
if ov and position != "verified-overlaps":
    found.append("stoppedAt '%s' with %d overlaps" % (position, len(ov)))
if not ov and position == "verified-overlaps":
    found.append("stoppedAt 'verified-overlaps' with no overlaps")
if verified and not c.get("obsidianOpened"):
    found.append("stoppedAt '%s' with obsidianOpened false" % position)
if verified and not listed:
    found.append("stoppedAt '%s' with an empty shortlisted" % position)
if position in ("empty-shortlist", "triviality-gate") and (listed or c.get("obsidianOpened")):
    found.append("stoppedAt '%s' with %s" % (position, "a non-empty shortlisted" if listed else "obsidianOpened true"))
if found:
    sys.stdout.write("; ".join(found))
    raise SystemExit(1)
raise SystemExit(0)
PYEOF
)"; CHECK_RC=$?
if [ "$CHECK_RC" -eq 1 ]; then
  MSG="worklog-relevance: the relevance agent returned a self-contradicting result, so no overlap check is on record (this is not a clean sweep): ${BROKEN}. Rerun the check."
  if [ "$RAW" -eq 1 ]; then
    printf '%s\n' "$OUTPUT"
    printf '%s\n' "$MSG" >&2
  else
    MSG_V="$MSG" python3 -c 'import json, os; print(json.dumps({"error": os.environ["MSG_V"]}))'
  fi
  exit 1
elif [ "$CHECK_RC" -ne 0 ]; then
  printf 'worklog-relevance: the contradiction check could not run (%s), so no overlap check is on record\n' "$BROKEN" >&2
  exit 2
fi

if [ "$RAW" -eq 1 ]; then
  printf '%s\n' "$OUTPUT"
else
  OUT_V="$OUTPUT" python3 - <<'PYEOF'
import json, os, sys
try:
    data = json.loads(os.environ["OUT_V"])
except Exception:
    sys.stdout.write(os.environ["OUT_V"]); raise SystemExit(0)
result = data.get("result")
try:
    print(json.dumps(json.loads(result), indent=2))
except Exception:
    # Prose instead of JSON is a mandate failure, not a transport failure — surface it verbatim.
    print(result if result is not None else json.dumps(data, indent=2))
PYEOF
fi

if [ -s "$RECORD" ]; then
  REC_V="$RECORD" python3 - >&2 <<'PYEOF'
import json, os
try:
    r = json.load(open(os.environ["REC_V"], encoding="utf-8"))
except Exception:
    raise SystemExit(0)
print("[worklog:relevance] served=%s effort=%s turns=%s cost=$%s (%s) schemaValid=%s" % (
    r.get("servedModel"), r.get("effort"), r.get("numTurns"), r.get("costUSD"), r.get("costBasis"),
    r.get("schemaValid")))
PYEOF
fi

exit $rc
