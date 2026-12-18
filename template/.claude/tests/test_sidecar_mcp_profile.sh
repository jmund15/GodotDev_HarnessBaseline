#!/usr/bin/env bash
# Proof for the sidecar settings merge (sc_settings_with_bench_guard).
#
# The merge adds no plugin switch. A plugin's own hook rows come from its registration
# (test_sidecar_common_adaptation.py). The former T1 fragment — enabledPlugins.semantic-search@dreb=false
# for a non-arm child whose -t named no search tool — is gone: every launcher passes
# --strict-mcp-config with the resolved profile's own config, so a server the profile does not name
# is not loaded on any transport. A plugin switch beside a strict config would be a second,
# silently disagreeing answer to "which servers does this child have", and its cases below assert
# its ABSENCE, so a revert of that removal fails here.
#
#   A. the merge's shape/plugin/floor decisions: test_launch_settings.py `ShapeMergeProof`, in process;
#   B. each launcher's own `--settings` wiring: the launcher's settings lines are extracted, run, and the
#      child argv captured by a stub CLI. The EFFECTIVE child inventory is asserted in
#      test_sidecar_tool_profiles.sh against a real child's own init report.
# Every case must produce output; a zero-match run is a failure, never a pass.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS="$HERE/../scripts"
LIB="$SCRIPTS/lib/sidecar_common.sh"
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
LAUNCHERS=(anthropic_sidecar.sh codex_proxy_sidecar.sh opencode_sidecar.sh deepseek_sidecar.sh)
PLUGIN_KEY="semantic-search@dreb"
fail=0
ran=0
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

check() {  # $1 label, $2 expected, $3 actual
  ran=$((ran + 1))
  if [ "$3" = "$2" ]; then echo "OK   $1 -> '$3'"; else echo "FAIL $1: expected '$2', got '$3'"; fail=1; fi
}

# One Python read per distinct settings JSON answers every shape check below.
declare -A FACTS_READY FACTS_KEY FACTS_FLOOR FACTS_WITHOUT FACTS_HOOK FACTS_SESSION
load_facts() {  # $1 settings json
  local raw="${1:-}" key="x${1:-}" keyv floorv withoutv hookv sessionv
  [ -n "${FACTS_READY["$key"]+x}" ] && return 0
  IFS=$'\x1f' read -r keyv floorv withoutv hookv sessionv < <(python3 - "$raw" "$PLUGIN_KEY" <<'PY'
import json,sys
raw, plugin = sys.argv[1], sys.argv[2]
try:
    d = json.loads(raw if raw.strip() else "{}")
    bad = False
except Exception:
    bad = True; d = None
if bad:
    keyv, floorv, withoutv, hookv, sessionv = "bad-json", "0", raw, "<bad-json>", "bad-json"
else:
    v = (d.get("enabledPlugins") or {}).get(plugin, "absent")
    keyv = str(v).lower() if v != "absent" else "absent"
    hooks = d.get("hooks") or {}
    pre = hooks.get("PreToolUse") or []
    floorv = str(sum(any("hooks/pre_bash.py" in h.get("command", "") for h in g.get("hooks", [])) for g in pre))
    rows = [g for g in pre if not any("hooks/pre_bash.py" in h.get("command", "") for h in g.get("hooks", []))]
    d2 = dict(d); h2 = dict(hooks)
    if rows: h2["PreToolUse"] = rows
    else: h2.pop("PreToolUse", None)
    if not h2: d2.pop("hooks", None)
    else: d2["hooks"] = h2
    withoutv = json.dumps(d2) if d2 else ""
    try:
        d3 = json.loads(withoutv if withoutv.strip() else "{}")
        hookv = d3["hooks"]["PreToolUse"][0]["matcher"]
    except Exception as e:
        hookv = "<%s>" % type(e).__name__
    m = next((h.get("matcher") for h in (d.get("hooks") or {}).get("SessionStart") or []), None)
    sessionv = m or "absent"
print("\x1f".join([keyv, floorv, withoutv, hookv, sessionv]))
PY
  )
  FACTS_READY["$key"]=1; FACTS_KEY["$key"]="$keyv"; FACTS_FLOOR["$key"]="$floorv"
  FACTS_WITHOUT["$key"]="$withoutv"; FACTS_HOOK["$key"]="$hookv"; FACTS_SESSION["$key"]="$sessionv"
}
key_of() { local raw="${1:-}"; load_facts "$raw"; printf '%s' "${FACTS_KEY["x$raw"]}"; }
hook_matcher() { local raw="${1:-}"; load_facts "$raw"; printf '%s' "${FACTS_HOOK["x$raw"]}"; }
valid_json() { local raw="${1:-}"; load_facts "$raw"; if [ "${FACTS_KEY["x$raw"]}" = bad-json ]; then printf bad; else printf ok; fi; }

# ------------------------------------------------------------------- B. the launcher's own wiring
cat > "$WORK/stub_claude" <<'STUB'
#!/usr/bin/env bash
: > "$STUB_ARGV"
for a in "$@"; do printf '%s\n' "$a" >> "$STUB_ARGV"; done
STUB
chmod +x "$WORK/stub_claude"

settings_block() {  # $1 launcher path -> its own two lines that build and pass --settings
  awk '/SC_SETTINGS_JSON="\$\(sc_settings_with_bench_guard/ { on = 1 } on { print } on && /EXTRA_ARGS\+=\(--settings/ { exit }' "$1"
}

argv_value() {  # $1 argv file, $2 flag -> the value following the flag, or <absent>
  local prev="" line
  while IFS= read -r line || [ -n "$line" ]; do
    if [ "$prev" = "$2" ]; then printf '%s' "$line"; return 0; fi
    prev="$line"
  done < "$1"
  printf '%s' "<absent>"
}

# One live run per launcher proves its own settings wiring (the merge's shape/arm decisions are section A's):
# the child receives the merged settings as --settings and the caller's --resume reaches its argv.
for launcher in "${LAUNCHERS[@]}"; do
  src="$SCRIPTS/$launcher"
  body="$(awk '/^run_claude\(\) \{/ { on = 1 } on { print } on && /^}/ { exit }' "$src")"
  block="$(settings_block "$src")"
  if [ -z "$body" ]; then
    ran=$((ran + 1)); echo "FAIL $launcher: run_claude not found"; fail=1; continue
  fi
  if [ -z "$block" ]; then
    ran=$((ran + 1)); echo "FAIL $launcher: it never passes sc_settings_with_bench_guard to --settings"; fail=1; continue
  fi
  argv="$WORK/argv.$launcher"
  ( . "$LIB" >/dev/null 2>&1
    set +u
    SC_CLAUDE="$WORK/stub_claude" SC_RUN_CWD="$WORK" SC_WORKDIR="$WORK" SC_TOOLS="Read,Glob,Grep"
    SC_MODEL=m SC_FORMAT=json SC_PROMPT=p SC_TIMEOUT="" SC_DISALLOWED="" SC_MAX_TURNS=""
    SC_SHAPE=review BENCH_ARM="" SC_RESUME_SID="sid-1234"
    SC_SCRUB=() SC_APPEND_ARGS=() EXTRA_ARGS=() VERBOSE_ARGS=() EFFORT_ARGS=() SC_ADD_DIRS=()
    export STUB_ARGV="$argv"
    eval "$block"
    eval "$body"
    run_claude </dev/null >/dev/null 2>&1 )
  if [ ! -s "$argv" ]; then
    ran=$((ran + 1)); echo "FAIL $launcher: stub CLI never ran"; fail=1; continue
  fi
  json="$(argv_value "$argv" --settings)"
  [ "$json" = "<absent>" ] && json=""
  check "$launcher: --settings is valid JSON" "ok" "$(valid_json "$json")"
  check "$launcher: no plugin override"  absent "$(key_of "$json")"
  check "$launcher: no arm escape hook"  '<KeyError>' "$(hook_matcher "$json")"
  check "$launcher: --resume passed through" "sid-1234" "$(argv_value "$argv" --resume)"
done

expected=$((${#LAUNCHERS[@]} * 4))
[ "$ran" -eq "$expected" ] || { echo "FAIL expected $expected cases, ran $ran"; fail=1; }
[ "$fail" = 0 ] && echo "PASS test_sidecar_mcp_profile" || echo "FAIL test_sidecar_mcp_profile"
exit "$fail"
