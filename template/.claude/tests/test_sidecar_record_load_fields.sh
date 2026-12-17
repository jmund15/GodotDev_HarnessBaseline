#!/usr/bin/env bash
# Proof for the run record's turn-1 load facts (lib/sidecar_common.sh `sc_write_record`): briefChars,
# appendChars and hookChars sit beside turn1ContextTokens so a record explains its own turn-1 load. A
# launcher that cannot see a fact writes the key absent, never 0. Registry, home and transcripts are planted.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$ROOT/.claude/scripts/lib/sidecar_common.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home" USERPROFILE="$TMP/home"
mkdir -p "$HOME"
SC_LEDGER=""
SC_LEDGER_DEFAULT="$TMP/default.jsonl"
SC_WORKDIR="$ROOT"
SC_EFFORT="low"
SC_MODEL="sonnet"
SC_SCHEMA_FILE=""
SC_LABEL="load-fields-proof"
SC_DISCLOSURE="full"
SC_COST_MODEL="plan-quota"
SC_REGISTRY_CLI="$ROOT/.claude/tools/model_registry.py"
SC_RECORD_PARSER="claude"
SC_TRANSPORT="anthropic"

RESULT='{"type":"result","subtype":"success","result":"ok","session_id":"load-fields-sid","usage":{"input_tokens":1,"output_tokens":1}}'
hook() { printf '{"type":"system","subtype":"hook_response","hook_event":"SessionStart","stdout":"%s","output":"%s"}\n' "$1" "$1"; }

# Run A: a stream that carries SessionStart hook output, a brief and an append file.
printf '%s' "0123456" > "$TMP/append.txt"
SC_APPEND_FILE="$TMP/append.txt"
SC_PROMPT="a brief of 18 chars"
SC_RECORD="$TMP/seen.record.json"
sc_write_record "$(hook aaaaaaaaaa; hook bbbbb; hook ""; printf '%s' "$RESULT")" 0 2>/dev/null

# Run B: the same launcher seeing none of it (a json envelope, no append file built, no prompt in scope).
unset SC_APPEND_FILE SC_PROMPT
SC_RECORD="$TMP/unseen.record.json"
sc_write_record "$RESULT" 0 2>/dev/null

# Run C: hook events present, every one empty: a real zero.
SC_RECORD="$TMP/zero.record.json"
sc_write_record "$(hook ""; printf '%s' "$RESULT")" 0 2>/dev/null

python3 - "$TMP/seen.record.json" "$TMP/unseen.record.json" "$TMP/zero.record.json" <<'PY'
import json, sys
seen, unseen, zero = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:4])
keys = ("briefChars", "appendChars", "hookChars")
checks = [
    ("a stream's SessionStart hook output is summed into hookChars", seen.get("hookChars") == 15),
    ("the append file's characters are recorded", seen.get("appendChars") == 7),
    ("the prompt sent is recorded in characters", seen.get("briefChars") == 19),
    ("a launcher that sees none of them writes the keys absent, never 0",
     not any(k in unseen for k in keys)),
    ("hook events that all printed nothing record a real 0", zero.get("hookChars") == 0),
]
bad = 0
for name, ok in checks:
    print(("ok   " if ok else "FAIL ") + name)
    bad += not ok
print("\n%d/%d passed" % (len(checks) - bad, len(checks)))
sys.exit(1 if bad else 0)
PY
