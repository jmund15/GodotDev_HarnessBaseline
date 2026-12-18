#!/usr/bin/env bash
# opencode_sidecar.sh oc_proxy_start: wait while the proxy process lives, refuse as soon as it exits, and show only
# this launch's lines of the shared serve log. A cold litellm import took 83 s on a loaded machine (2026-10-05), so a
# fixed 90 s budget refused slow-but-healthy proxies and printed a shared log's stale tail as the cause.
# The litellm binary is a stub; no network call.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
R="$HERE/.."
. "$R/scripts/lib/sidecar_common.sh"
D="$(mktemp -d)"
trap 'rm -rf "$D"' EXIT
fail=0
eval "$(sed -n '/^OC_LITELLM_MIN_VERSION=/p;/^oc_litellm_bin() {/,/^}/p;/^oc_litellm_version() {/,/^}/p;/^oc_litellm_version_ok() {/,/^}/p;/^oc_proxy_start() {/,/^}/p' "$R/scripts/opencode_sidecar.sh")"
# The probe runs through a shim that logs each call (its start second and argv) and then runs the real probe, so a
# case reads which chunks the wait loop asked for and when its last chunk began.
winpath() { (cd "$1" && { pwd -W 2>/dev/null || pwd; }); }
export REAL_PROBE="$(winpath "$R/scripts/lib")/oc_proxy_probe.py" PROBE_LOG="$(winpath "$D")/probe.log"
cat > "$D/probe_shim.py" <<'PY'
import os, runpy, sys, time
with open(os.environ["PROBE_LOG"], "a", encoding="utf-8", newline="\n") as fh:
    fh.write("%d %s\n" % (int(time.time()), " ".join(sys.argv[1:])))
sys.argv = [os.environ["REAL_PROBE"]] + sys.argv[1:]
runpy.run_path(os.environ["REAL_PROBE"], run_name="__main__")
PY
OC_PROBE="$D/probe_shim.py"
OC_USER_HOME="$D"
SC_MODEL="probe"; OC_UPSTREAM_MODEL="probe-model"; SC_API_MODE="chat"; ZEN_BASE_URL="http://127.0.0.1:9"
SC_CREDENTIAL="stub"; SC_TRANSPORT="go"; OC_SESSION_ID="0123"

cat > "$D/litellm-dies" <<'SH'
#!/usr/bin/env bash
echo "boom: this launch's own failure"
exit 1
SH
cat > "$D/litellm-slow" <<'SH'
#!/usr/bin/env bash
port=""; cfg=""; while [ $# -gt 0 ]; do [ "$1" = "--port" ] && port="$2"; [ "$1" = "--config" ] && cfg="$2"; shift; done
[ -r "$cfg" ] || { echo "no readable --config: $cfg"; exit 3; }
sleep 12
exec python3 -c "
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'ok')
    def log_message(self, *a): pass
http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()" "$port"
SH
chmod +x "$D"/litellm-*

mkdir -p "$OC_USER_HOME/.local/state/litellm-opencode"
OC_LOG="$D/serve.log"
echo "OLD-LINE from an earlier launch" > "$OC_LOG"
OC_LITELLM_BIN="$D/litellm-dies"
: > "$D/probe.log"
out="$( (oc_proxy_start) 2>&1 )"; rc=$?
if [ "$rc" = 4 ] && [[ "$out" == *"exited before it became healthy"* ]] && [[ "$out" == *boom* ]] && [[ "$out" != *OLD-LINE* ]]; then
  echo "OK   a proxy that exits is refused as exited, naming this launch's own log lines"
else
  echo "FAIL dead proxy: rc=$rc out=${out: -300}"; fail=1
fi
# The loop re-checks the proxy between probe chunks, so the chunk it asks for is how long a dead proxy can go unseen.
chunks=""; seen=" "
while read -r _ts _kind _arg _chunk _rest; do
  if [ "$_kind" = wait ] && [[ "$seen" != *" $_chunk "* ]]; then chunks+="$_chunk "; seen+="$_chunk "; fi
done < "$D/probe.log"
if [ -z "$chunks" ] || [ "$chunks" = "2 " ]; then
  echo "OK   a dead proxy is re-checked after each 2 s probe chunk, not a 10 s one"
else
  echo "FAIL the wait loop asked for probe chunks of '${chunks}'s; a dead proxy goes unseen for a whole chunk"; fail=1
fi

OC_LITELLM_BIN="$D/litellm-slow"
OC_PROXY_WAIT_MAX=120
out="$( (oc_proxy_start && echo STARTED; kill "$OC_PID" 2>/dev/null) 2>&1 )"; rc=$?
if [[ "$out" == *STARTED* ]]; then
  echo "OK   a proxy still starting past one wait chunk is waited for while it lives"
else
  echo "FAIL slow proxy: rc=$rc out=${out: -300}"; fail=1
fi

cat > "$D/litellm-hang" <<'SH'
#!/usr/bin/env bash
[ "${1:-}" = "--version" ] && { echo "LiteLLM: Current Version = 1.99.0"; exit 0; }
date +%s > "$HANG_STAMP"
exec sleep 15
SH
chmod +x "$D/litellm-hang"
OC_LITELLM_BIN="$D/litellm-hang"
OC_PROXY_WAIT_MAX=5
export HANG_STAMP="$D/hang-started"
: > "$D/probe.log"
out="$( (oc_proxy_start; r=$?; kill "$OC_PID" 2>/dev/null; exit "$r") 2>&1 )"; rc=$?
# The message's count is read after the last probe chunk began, so a wall count is at least the span from the proxy's
# start to that chunk's start; a nominal 2 s per chunk falls short of it when chunks run long. Both ends are read
# before the message is taken, so the load on the message's own printing does not enter the comparison.
loop_start=""; [ -f "$HANG_STAMP" ] && loop_start="$(<"$HANG_STAMP")"
last_chunk=""
while read -r _ts _kind _rest; do [ "$_kind" = wait ] && last_chunk="$_ts"; done < "$D/probe.log"
secs=$(( ${last_chunk:-0} - ${loop_start:-0} ))
reported=""
if [[ "$out" =~ not\ healthy\ on\ :[0-9]+\ after\ ([0-9]+)s ]]; then reported="${BASH_REMATCH[1]}"; fi
if [ "$rc" = 4 ] && [ -n "$reported" ] && [ -n "$last_chunk" ] && [ "$reported" -ge $((secs - 1)) ]; then
  echo "OK   the wait cap and its message count wall time, not a nominal 2 s per probe chunk (${reported}s, last chunk at ${secs}s)"
else
  echo "FAIL hung proxy: rc=$rc reported=${reported:-none} last chunk at ${secs}s out=${out: -200}"; fail=1
fi
OC_PROXY_WAIT_MAX=120

cat > "$D/litellm-cfg" <<'SH'
#!/usr/bin/env bash
[ "${1:-}" = "--version" ] && { echo "LiteLLM: Current Version = 1.99.0"; exit 0; }
while [ $# -gt 0 ]; do [ "$1" = "--config" ] && cp "$2" "$CFG_COPY"; shift; done
exit 1
SH
chmod +x "$D/litellm-cfg"
OC_LITELLM_BIN="$D/litellm-cfg"
flag="use_chat_completions_url_for_anthropic_messages: true"
for mode in chat responses; do
  export CFG_COPY="$D/cfg-$mode"
  (SC_API_MODE="$mode"; oc_proxy_start) >/dev/null 2>&1
  cfg_text=""; [ -f "$CFG_COPY" ] && cfg_text="$(<"$CFG_COPY")"
  if [ ! -f "$CFG_COPY" ]; then
    echo "FAIL $mode: the stub never received a --config"; fail=1
  elif [ "$mode" = chat ] && [[ "$cfg_text" != *"$flag"* ]]; then
    echo "FAIL chat: config lets litellm bridge /v1/messages to /responses, which a chat-only Zen model rejects"; fail=1
  elif [ "$mode" = responses ] && [[ "$cfg_text" == *"$flag"* ]]; then
    echo "FAIL responses: config forces chat/completions on a responses-only model"; fail=1
  else
    echo "OK   $mode: the proxy config routes /v1/messages to the registry's surface"
  fi
done

# LiteLLM 1.110+ refuses to start without a master key, and older versions drop Go's chat usage: each launch writes a
# fresh key into its config and keeps it for the child, so the proxy is never keyless.
keys=""
for n in 1 2; do
  export CFG_COPY="$D/cfg-key-$n"
  key="$( (SC_API_MODE=chat; oc_proxy_start >/dev/null 2>&1; printf '%s' "${OC_PROXY_KEY:-}") )"
  in_cfg=""
  if [ -f "$CFG_COPY" ]; then
    while IFS= read -r _line; do
      [[ "$_line" == '  master_key: '* ]] && { in_cfg="${_line#  master_key: }"; in_cfg="${in_cfg# }"; break; }
    done < "$CFG_COPY"
  fi
  if [ -z "$key" ] || [ "$key" != "$in_cfg" ] || [[ "$key" != sk-* ]]; then
    echo "FAIL launch $n: the proxy key the child gets ('$key') is not the config's master_key ('$in_cfg')"; fail=1
  fi
  keys="$keys $key"
done
set -- $keys
if [ -n "${1:-}" ] && [ "${1:-}" != "${2:-}" ]; then
  echo "OK   each launch writes its own master key into the proxy config and keeps it for the child"
else
  echo "FAIL two launches did not get two distinct keys:$keys"; fail=1
fi

echo; [ "$fail" -eq 0 ] && echo "opencode proxy start: all passed" || echo "opencode proxy start: FAILED"
exit "$fail"
