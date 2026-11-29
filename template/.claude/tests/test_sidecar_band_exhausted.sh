#!/usr/bin/env bash
# Migration proof: provider quota and balance now have one normalized capacity gate.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
R="$HERE/.."
FAIL=0; PASS=0
ok() { echo "OK   $1"; PASS=$((PASS+1)); }
bad() { echo "FAIL $1"; FAIL=$((FAIL+1)); }

legacy='^sc_gate_provider_band\(\)|^sc_gate_balance\(\)|(^|[^A-Z_])SC_BALANCE_URL([^A-Z_]|$)'
if grep -E "$legacy" "$R/scripts/lib/sidecar_common.sh" >/dev/null; then
  bad "legacy provider/balance gates are absent from sidecar_common"
else
  ok "legacy provider/balance gates are absent from sidecar_common"
fi
if grep -E '^sc_gate_(provider_band|balance)' "$R/scripts/"*_sidecar.sh >/dev/null; then
  bad "every launcher uses the unified capacity gate"
else
  ok "every launcher uses the unified capacity gate"
fi
if grep -E '"(quotaProbe|balanceUrl)"' "$R/reference/external_models.json" >/dev/null; then
  bad "registry retired quotaProbe and balanceUrl"
else
  ok "registry retired quotaProbe and balanceUrl"
fi
if grep -E 'def quota_probe_for' "$R/tools/model_registry.py" >/dev/null; then
  bad "registry API retired quota_probe_for"
else
  ok "registry API retired quota_probe_for"
fi

LIB="$R/scripts/lib/sidecar_common.sh"
SC_TRANSPORT=go
. "$LIB"
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT
# The seat resolver a real SC_ROOT carries; a band case with no plan to read would refuse.
mkdir -p "$TMPD/hooks"
printf 'print("go")\n' > "$TMPD/hooks/_session_transport.py"
export SIDECAR_EXHAUSTED_DIR="$TMPD/markers"
# A marker is confirmed against a live reading first (`exhausted_marker.py lift`). The planted cache holds a
# rate-limit cooldown for each transport named here, so the confirmation fails closed without probing.
export PROVIDER_CAPACITY_CACHE="$TMPD/capacity.json"
python3 - "$PROVIDER_CAPACITY_CACHE" <<'PY'
import json, sys, time
until = time.time() + 3000
json.dump({"_rateLimitedUntil": {"codex": until, "go": until}}, open(sys.argv[1], "w"))
PY
SC_TRANSPORT_STATE=available
SC_ALIAS=go-kimi
SC_MODEL=go-alpha
SC_USAGE_LIMIT_RESET="$(( $(date +%s) + 900 ))"
SC_USAGE_LIMIT_SID=""
SC_USAGE_LIMITED=1
SC_LAUNCH_ID=""
OUTPUT='{"type":"result","is_error":true,"error":{"type":"UsageLimitError","scope":"model","model":"go-alpha"}}'
rc=1
sc_finish_usage_limit 2>/dev/null
[ "$rc" = 10 ] && [ -f "$SIDECAR_EXHAUSTED_DIR/go.json" ] \
  && [ -z "$(ls "$SIDECAR_EXHAUSTED_DIR" | grep -v '^go\.json$')" ] \
  && ok "a Go limit naming one model still marks the whole transport" \
  || bad "a Go limit naming one model still marks the whole transport"
_out="$( (SC_MODEL=go-beta; sc_gate_exhausted; printf 'allowed') 2>&1 )"; _rc=$?
[ "$_rc" = 10 ] && ok "a Go limit naming one model refuses every Go model" \
  || bad "a Go limit naming one model refuses every Go model"
rm -f "$SIDECAR_EXHAUSTED_DIR/go.json"

OUTPUT='{"type":"result","is_error":true,"error":{"type":"UsageLimitError","scope":"account","model":"go-alpha"}}'
rc=1
sc_finish_usage_limit 2>/dev/null
[ -f "$SIDECAR_EXHAUSTED_DIR/go.json" ] && ok "account-wide error marks the whole Go transport" \
  || bad "account-wide error marks the whole Go transport"
_out="$( (SC_MODEL=go-beta; sc_gate_exhausted; printf 'allowed') 2>&1 )"; _rc=$?
[ "$_rc" = 10 ] && ok "account-wide marker refuses another Go model" \
  || bad "account-wide marker refuses another Go model"
rm -f "$SIDECAR_EXHAUSTED_DIR/go.json"
OUTPUT='{"type":"result","is_error":true,"result":"limit with no scope"}'
rc=1
sc_finish_usage_limit 2>/dev/null
[ -f "$SIDECAR_EXHAUSTED_DIR/go.json" ] && ok "unclassifiable limit fails closed for the transport" \
  || bad "unclassifiable limit fails closed for the transport"
python3 - "$SIDECAR_EXHAUSTED_DIR/go.json" <<'PY'
import json, sys, time
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
data["expiresAt"] = int(time.time()) - 1
with open(path, "w", encoding="utf-8") as fh:
    json.dump(data, fh)
PY
_out="$( (SC_MODEL=go-beta; sc_gate_exhausted; printf 'allowed') 2>&1 )"; _rc=$?
[ "$_rc" = 0 ] && [ "$_out" = allowed ] && ok "transport marker expires" \
  || bad "transport marker expires"

mkdir -p "$TMPD/tools"
# The planted boundary is the reading; the reduction to the gate's fields is the real tool's.
export REAL_TOOLS="$R/tools"
cat > "$TMPD/tools/provider_capacity.py" <<'PY'
import json, os, sys
sys.path.insert(0, os.environ["REAL_TOOLS"])
import provider_capacity as real
reading = {"status": "available", "quota": {
    "routingBand": "Hot", "routingWindow": "thirty_day", "bindingWindow": "thirty_day",
    "windows": [{"name": "seven_day", "pressure": 0.1},
                {"name": "thirty_day", "pressure": 1.9}],
}}
if sys.argv[1:2] == ["host-band"]:
    if os.environ.get("PLANT_MALFORMED") == "1":
        sys.exit(3)   # the reducer could not type the reading, as a broken meter's shape does
    if os.environ.get("PLANT_CRASH") == "1":
        sys.exit(1)   # the runner crashed outright
    if os.environ.get("PLANT_STRAY") == "1":
        print("not a fact")   # a stray print in the fact block, which the sourcing protocol refuses
    band = sys.argv[sys.argv.index("--min-band") + 1] if "--min-band" in sys.argv else None
    real.model_registry.print_launch_facts(real.host_band_fields(reading, band))
else:
    print(json.dumps(reading))
PY
_out="$( (SC_ROOT="$TMPD"; SC_REGISTRY_CLI="$R/tools/model_registry.py";
          SC_MIN_BAND=Hot; SC_AUTHORIZED=0; CLAUDE_CODE_TRANSPORT=go;
          sc_gate_band; printf '%s|%s' "$SC_BAND" "$SC_BAND_P") 2>&1 )"; _rc=$?
[ "$_rc" = 0 ] && [ "$_out" = 'Hot|1.9' ] && ok "host band shows its routing window's pressure" \
  || bad "host band shows its routing window's pressure"
_out="$( (export PLANT_MALFORMED=1; SC_ROOT="$TMPD"; SC_REGISTRY_CLI="$R/tools/model_registry.py";
          SC_MIN_BAND=Hot; SC_AUTHORIZED=0; CLAUDE_CODE_TRANSPORT=go;
          sc_gate_band; printf '%s|%s' "$SC_BAND" "$SC_BAND_P") 2>&1 )"; _rc=$?
case "$_out" in
  *"unknown|?"*) [ "$_rc" = 0 ] && ok "a reading the reducer cannot type launches with an unknown band" \
                   || bad "an untypeable reading refused: rc=$_rc $_out" ;;
  *) bad "an untypeable reading did not read as an unknown band: rc=$_rc $_out" ;;
esac
# A stray fact line and a crashed runner leave the same fact: the band could not be read. Both take one
# answer: refused with 5 by default, and bypassed by -A, which authorizes spend past the band floor.
for fault in PLANT_STRAY PLANT_CRASH; do
  _out="$( (export "$fault=1"; SC_ROOT="$TMPD"; SC_REGISTRY_CLI="$R/tools/model_registry.py";
            SC_MIN_BAND=Hot; SC_AUTHORIZED=0; CLAUDE_CODE_TRANSPORT=go;
            sc_gate_band; printf 'launched') 2>&1 )"; _rc=$?
  case "$_out" in
    *launched) bad "$fault launched without -A: rc=$_rc $_out" ;;
    *) [ "$_rc" = 5 ] && ok "$fault is refused with 5 without -A"          || bad "$fault did not refuse with 5: rc=$_rc $_out" ;;
  esac
  _out="$( (export "$fault=1"; SC_ROOT="$TMPD"; SC_REGISTRY_CLI="$R/tools/model_registry.py";
            SC_MIN_BAND=Hot; SC_AUTHORIZED=1; CLAUDE_CODE_TRANSPORT=go;
            sc_gate_band; printf 'launched') 2>&1 )"; _rc=$?
  case "$_out" in
    *"-A: host-band floor bypassed"*launched) [ "$_rc" = 0 ] && ok "$fault is bypassed by -A"                                                  || bad "$fault under -A: rc=$_rc $_out" ;;
    *) bad "$fault was not bypassed by -A: rc=$_rc $_out" ;;
  esac
done

echo
echo "capacity migration: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
