#!/usr/bin/env bash
# Proof for the time-of-day price gate and declared effort vocabulary in lib/sidecar_common.sh:
#   1. -W parses as a bare flag and swallows no neighbour (-A -W -R -l, and the -AW cluster);
#   2. sc_gate_price_window refuses a peak dispatch on a peakPolicy:refuse row with exit 11,
#      unless -W; -A alone does not bypass it; off-peak and unscheduled transports pass;
#   3. check mode prints ONE stdout line naming the window and exits 11;
#   4. sc_validate_effort refuses a rung the transport does not serve, and only there;
#   5. the run record carries priceWindow, priceMultiplier, modelVersion and a window-priced costUSD;
#   6. every launcher calls the gate right after sc_gate_balance.
# Times are pinned with SC_PRICE_AT: 2026-09-16 02:00Z is a Wednesday peak, 05:00Z off-peak.
# Every case must produce output; a zero-match run is a failure, never a pass.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS="$HERE/../scripts"
LIB="$SCRIPTS/lib/sidecar_common.sh"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
SIDECAR_LEDGER_PATH="$WORK/ledger.jsonl"; export SIDECAR_LEDGER_PATH
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
PEAK="2026-09-16T02:00:00Z"
OFF="2026-09-16T05:00:00Z"
fail=0
ran=0

ok()   { ran=$((ran + 1)); echo "OK   $1"; }
bad()  { ran=$((ran + 1)); echo "FAIL $1"; fail=1; }
expect() { if [ "$2" = "$3" ]; then ok "$1 -> $3"; else bad "$1: expected '$2', got '$3'"; fi; }

# ---- 1. flag parsing ---------------------------------------------------------------------------
# A parsed -R arms the durable exit-file trap, which writes <record>.exit on subshell exit. The
# record here is relative, so the probe runs in its own scratch dir and never writes the caller's cwd.
parse_dir="$(mktemp -d)"
cwd_exit_before="$(ls -la rec.exit 2>/dev/null)"
parsed() {  # flags... -> "A W R l"
  ( cd "$parse_dir" || exit 99
    SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1
    sc_parse_flags "$@" >/dev/null 2>&1
    printf '%s %s %s %s' "$SC_AUTHORIZED" "${SC_PEAK_AUTHORIZED:-unset}" "${SC_RECORD:-none}" "${SC_LABEL:-none}" )
}
expect "-A -W -R rec -l lab parse independently" "1 1 rec lab" "$(parsed -A -W -R rec -l lab)"
expect "-AW cluster sets both"                   "1 1 none none" "$(parsed -AW)"
expect "no -W leaves peak authorization off"     "1 0 rec none" "$(parsed -A -R rec)"
expect "parse probes leave the caller's cwd untouched" "$cwd_exit_before" "$(ls -la rec.exit 2>/dev/null)"
rm -rf "$parse_dir"

# ---- 2/3. the gate -----------------------------------------------------------------------------
gate() {  # $1 transport, $2 model, $3 at, flags... -> "rc|window|mult" line, then the gate's stderr
  local transport="$1" model="$2" at="$3"; shift 3
  local errf="$WORK/.gate.err" line rc
  : > "$errf"
  # The gate runs in the subshell's own shell (not a command substitution) so its SC_PRICE_*
  # globals are readable after it returns; a refusal exits that subshell, which is the rc we read.
  line="$( ( SC_TRANSPORT="$transport"; . "$LIB" >/dev/null 2>&1
             sc_parse_flags -m "$model" "$@" >/dev/null 2>&1
             sc_resolve_model >/dev/null 2>&1
             SC_PRICE_AT="$at" sc_gate_price_window >/dev/null 2>"$errf"
             printf '0|%s|%s' "${SC_PRICE_WINDOW:-}" "${SC_PRICE_MULT:-}" ) )"
  rc=$?
  [ "$rc" -ne 0 ] && line="$rc|refused|"
  printf '%s\n%s' "$line" "$(<"$errf")"
}
first() { printf '%s' "${1%%$'\n'*}"; }

out="$(gate deepseek flash "$PEAK" 2>&1)"
case "$out" in *"11|refused|"*) ok "peak, no -W -> exit 11" ;; *) bad "peak, no -W: $out" ;; esac
case "$out" in *"-W"*) ok "refusal names the -W override" ;; *) bad "refusal does not name -W: $out" ;; esac

out="$(gate deepseek flash "$PEAK" -A 2>&1)"
case "$out" in *"11|refused|"*) ok "peak, -A only -> still exit 11" ;; *) bad "peak, -A only: $out" ;; esac

expect "peak, -W -> passes at full price" "0|peak|1.0" "$(first "$(gate deepseek flash "$PEAK" -W 2>&1)")"
expect "off-peak -> passes at the multiplier" "0|off-peak|0.5" "$(first "$(gate deepseek flash "$OFF" 2>&1)")"
expect "unscheduled transport at a peak hour -> flat no-op" "0|flat|1.0" "$(first "$(gate anthropic sonnet "$PEAK" 2>&1)")"

chk="$( ( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1
         sc_parse_flags -m flash >/dev/null 2>&1; sc_resolve_model >/dev/null 2>&1
         SC_CHECK_MODE=1 SC_PRICE_AT="$PEAK" sc_gate_price_window 2>/dev/null ); echo "rc=$?" )"
case "$chk" in
  "UNAVAILABLE (peak pricing window"*"rc=11") ok "check mode: one UNAVAILABLE line, exit 11" ;;
  *) bad "check mode: $chk" ;;
esac

# ---- 4. declared effort vocabulary -------------------------------------------------------------
effort() {  # $1 transport, $2 model, $3 effort -> "0 <last message line>"
  local msg
  ( SC_TRANSPORT="$1"; . "$LIB" >/dev/null 2>&1
    sc_parse_flags -m "$2" -e "$3" >/dev/null 2>&1; sc_resolve_model >/dev/null 2>&1
    msg="$(sc_validate_effort 2>&1)"; printf '0 %s' "${msg##*$'\n'}" ) 2>&1
}
out="$( ( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1
         sc_parse_flags -m flash -e medium >/dev/null 2>&1; sc_resolve_model >/dev/null 2>&1
         sc_validate_effort ) 2>&1; echo "rc=$?")"
case "$out" in *"low|high|max"*"rc=2") ok "deepseek -e medium refused naming low|high|max" ;; *) bad "deepseek -e medium: $out" ;; esac
expect "deepseek -e max accepted" "0 " "$(effort deepseek flash max)"
expect "opencode -e medium still accepted (no declared vocabulary on the row's transport is narrower)" "0 " "$(effort opencode muse medium)"

# ---- 5. record fields --------------------------------------------------------------------------
tmpd="$(mktemp -d)"
rec="$tmpd/probe.record.json"
payload='{"type":"result","session_id":"s","num_turns":1,"result":"ok","modelUsage":{"deepseek-flash":{"inputTokens":1000000,"cacheReadInputTokens":0,"outputTokens":1000000,"canonicalModel":"deepseek-flash"}}}'
( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1
  sc_parse_flags -m flash -R "$rec" -L "" -l "probe:price-window" >/dev/null 2>&1
  sc_resolve_model >/dev/null 2>&1
  SC_WORKDIR="$tmpd"
  SC_PRICE_AT="$OFF" sc_gate_price_window >/dev/null 2>&1
  unset SC_PRICE_AT
  sc_write_record "$payload" 0 >/dev/null 2>&1 )
fields="$(python3 -c 'import json,sys
r=json.load(open(sys.argv[1],encoding="utf-8"))
print(r.get("priceWindow"), r.get("priceMultiplier"), r.get("modelVersion"), r.get("costUSD"))' "$(cygpath -w "$rec" 2>/dev/null || echo "$rec")" 2>&1)"
flash_version="$(python3 "$SCRIPTS/../tools/model_registry.py" resolve flash --field version 2>&1)"
expect "record: window, multiplier, version, off-peak cost" "off-peak 0.5 $flash_version 0.75" "$fields"
rm -rf "$tmpd"

# ---- 6. call sites -----------------------------------------------------------------------------
# anthropic_sidecar.sh is consumer-local, so the baseline template ships no such file. Assert the
# call-site order for every launcher THIS tree ships and count those cases, rather than fixing a
# launcher list that is only correct in a consumer.
_launchers=0
gate_calls_in() { # <script> -> the sc_gate_capacity / sc_gate_price_window calls, in file order
  local line order="" out=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      sc_gate_capacity*) order+="sc_gate_capacity " ;;
      sc_gate_price_window*) order+="sc_gate_price_window " ;;
    esac
  done < "$1"
  printf '%s' "$order"
}
for launcher in anthropic_sidecar.sh codex_proxy_sidecar.sh deepseek_sidecar.sh opencode_sidecar.sh; do
  [ -f "$SCRIPTS/$launcher" ] || continue
  _launchers=$((_launchers + 1))
  order="$(gate_calls_in "$SCRIPTS/$launcher")"
  expect "$launcher calls price-window after the unified capacity gate" "sc_gate_capacity sc_gate_price_window " "$order"
done

# ---- 7. --check runs the unified gates in dispatch order --------------------------------------------
check_order() {
  local line in_fn=0 out="" ss m
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      sc_check_gates\(\)*) in_fn=1; continue ;;
      '}'*) [ "$in_fn" = 1 ] && break ;;
    esac
    [ "$in_fn" = 1 ] || continue
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    ss="$line"
    while [[ "$ss" =~ sc_gate_(band|capacity|price_window) ]]; do
      m="${BASH_REMATCH[0]}"; out+="$m "; ss="${ss#*"$m"}"
    done
  done < "$LIB"
  printf '%s' "$out"
}
check_order="$(check_order)"
expect "sc_check_gates runs host band, target capacity, then price window" \
  "sc_gate_band sc_gate_capacity sc_gate_price_window " "$check_order"

# ---- 8. --check sees the dispatch's own -m / -W (review F1) --------------------------------------
# hooks/sidecar_dispatch_context.py runs `<launcher> --check <dispatch args>` before every launch; a
# --check that ignores -W denies a user-authorized peak dispatch before the launcher ever runs.
expect "sc_check_model_override -W sets peak authorization" "1" \
  "$( ( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1; sc_check_model_override --check -m flash -W >/dev/null; printf '%s' "$SC_PEAK_AUTHORIZED" ) )"
chk_w="$( ( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1
           sc_check_model_override --check -m flash -W >/dev/null; sc_resolve_model >/dev/null 2>&1
           SC_CHECK_MODE=1 SC_PRICE_AT="$PEAK" sc_gate_price_window >/dev/null 2>&1 ); echo "rc=$?" )"
expect "check mode at peak WITH -W passes" "rc=0" "$chk_w"
ds_check() {
  local line in_fn=0 out="" ss m re='sc_check_model_override "\$@"|sc_check_gates'
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      'if [ "${1:-}" = "--check" ]; then'*) in_fn=1; continue ;;
      'fi'*) [ "$in_fn" = 1 ] && break ;;
    esac
    [ "$in_fn" = 1 ] || continue
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    ss="$line"
    while [[ "$ss" =~ $re ]]; do
      m="${BASH_REMATCH[0]}"; out+="$m "; ss="${ss#*"$m"}"
    done
  done < "$SCRIPTS/deepseek_sidecar.sh"
  printf '%s' "$out"
}
ds_check="$(ds_check)"
expect "deepseek --check applies the dispatch's flags before its gates" 'sc_check_model_override "$@" sc_check_gates ' "$ds_check"

# ---- 9. an unreadable effort vocabulary fails CLOSED (review F2) -----------------------------------
stubcli="$(mktemp --suffix=.py)"
printf 'import sys\nsys.exit(3)\n' > "$stubcli"
out="$( ( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1
         sc_parse_flags -m flash -e max >/dev/null 2>&1; SC_REGISTRY_CLI="$stubcli"
         sc_validate_effort ) 2>&1; echo "rc=$?")"
rm -f "$stubcli"
case "$out" in *"rc=2") ok "an unreadable registry refuses the effort check (exit 2), never reads as unrestricted" ;; *) bad "effort check registry failure: $out" ;; esac

# ---- 10. a rung the row's evidence marks wasteful (effort.avoid) is refused unless the driver declares a comparison (SC_COMPARISON); free-text SC_MEASUREMENT never lifts it ----
avoid_probe() {  # $1 model, $2 effort, $3 SC_COMPARISON (may be empty) -> "<output>rc=<n>"
  ( SC_TRANSPORT=anthropic; . "$LIB" >/dev/null 2>&1
    sc_parse_flags -m "$1" -e "$2" >/dev/null 2>&1; sc_resolve_model >/dev/null 2>&1
    SC_MEASUREMENT="a long free-text measurement declaration"; export SC_MEASUREMENT
    SC_COMPARISON="$3"; export SC_COMPARISON
    sc_validate_effort ) 2>&1; echo "rc=$?"
}
avoided="$(f="$(mktemp)"; python3 "$SCRIPTS/../tools/model_registry.py" launch-fields sonnet --effort max > "$f" 2>/dev/null
  . "$f"; rm -f "$f"; printf '%s' "$SC_EFFORT_AVOIDED")"
out="$(avoid_probe sonnet max "")"
case "$out" in
  *"effort.avoid"*"$avoided"*"rc=2") ok "an avoided rung without a comparison exits 2 (free-text SC_MEASUREMENT set) naming effort.avoid and the row's evidence" ;;
  *) bad "avoided rung without a comparison: $out" ;;
esac
case "$(avoid_probe sonnet max "1")" in *"rc=0") ok "... and a driver-declared comparison lets it through" ;; *) bad "avoided rung under a comparison" ;; esac
case "$(avoid_probe haiku max "")" in *"rc=0") ok "a row that does not avoid the route's rung passes without one" ;; *) bad "unavoided rung refused" ;; esac
case "$(avoid_probe sonnet xhigh "")" in *"rc=0") ok "an avoiding row's other rungs pass" ;; *) bad "other rung refused" ;; esac
stubcli="$(mktemp --suffix=.py)"
cat > "$stubcli" <<'PY'
import sys
if sys.argv[1] == "launch-fields":
    # The launch's read answered, but its own vocabulary question failed: the fact travels and
    # the effort gate refuses on it, as it did when effort-values exited nonzero.
    print("SC_FACTS_EFFORT=max")
    print("SC_EFFORT_ERROR='planted: no effort rung its transport can forward'")
    sys.exit(0)
sys.exit(3)
PY
out="$( ( SC_TRANSPORT=anthropic; . "$LIB" >/dev/null 2>&1
         sc_parse_flags -m sonnet -e max >/dev/null 2>&1; SC_REGISTRY_CLI="$stubcli"
         sc_validate_effort ) 2>&1; echo "rc=$?")"
rm -f "$stubcli"
case "$out" in
  *"planted: no effort rung"*"rc=2") ok "an effort read that reports its own failure refuses (exit 2), never reads as nothing avoided" ;;
  *) bad "effort read failure: $out" ;;
esac

# ---- 11. every launcher's --check reads the registry through one function ------------------------
# An unusable registry is exit 2 naming the first error line; a row the roster excludes is exit 7.
stubcli="$(mktemp --suffix=.py)"
cat > "$stubcli" <<'PY2'
import os, sys
if os.environ.get("PLANT_STATE") == "broken":
    sys.stderr.write("planted: registry unreadable\nsecond line\n"); sys.exit(2)
print("SC_TRANSPORT_STATE=%s" % os.environ["PLANT_STATE"])
PY2
reg_check() {  # $1 planted state -> "<stdout>rc=<n>"
  ( SC_TRANSPORT=deepseek; . "$LIB" >/dev/null 2>&1; SC_MODEL=flash; SC_REGISTRY_CLI="$stubcli"
    PLANT_STATE="$1" sc_check_registry 2>/dev/null; echo "after" ); echo "rc=$?"
}
expect "an unusable registry exits 2 naming its first error line" \
  "UNAVAILABLE (model registry unusable: planted: registry unreadable)
rc=2" "$(reg_check broken)"
expect "a row the roster excludes exits 7" "UNAVAILABLE (excluded from the roster; see model_registry.py available)
rc=7" "$(reg_check unavailable)"
expect "an available row passes on" "after
rc=0" "$(reg_check available)"
rm -f "$stubcli"
_reg_calls=0
for launcher in anthropic_sidecar.sh codex_proxy_sidecar.sh deepseek_sidecar.sh opencode_sidecar.sh; do
  _f="$SCRIPTS/$launcher"; [ -f "$_f" ] || continue
  while IFS= read -r _line || [ -n "$_line" ]; do
    if [[ "$_line" =~ ^[[:space:]]*sc_check_registry$ ]]; then _reg_calls=$((_reg_calls + 1)); break; fi
  done < "$_f"
done
expect "every launcher's --check calls sc_check_registry" "$_launchers" "$_reg_calls"

# 29 fixed cases plus one per launcher this tree ships (4 in a consumer, 3 upstream).
_expected=$((29 + _launchers))
[ "$ran" -eq "$_expected" ] || { echo "FAIL expected $_expected cases, ran $ran"; fail=1; }
[ "$fail" = 0 ] && echo "PASS test_sidecar_price_window" || echo "FAIL test_sidecar_price_window"
exit "$fail"
