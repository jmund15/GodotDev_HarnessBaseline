#!/usr/bin/env bash
# Proof that sc_scrub_env (lib/sidecar_common.sh) passes the print-mode background-wait ceiling
# THROUGH its CLAUDE*/ANTHROPIC* scrub:
#   1. a caller-set CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS survives (re-set after its own -u);
#   2. unset + Workflow in SC_TOOLS -> still absent (no sidecar child holds Workflow: tools/tool_profiles.py
#      refuses it, so no child has a background task to wait on);
#   3. unset + no Workflow -> not present (the scrub adds nothing it was not asked for);
#   4. the scrub itself still unsets a host CLAUDE_* var (the auth-isolation contract holds).
# Every case must produce output; a zero-match run is a failure, never a pass.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib/sidecar_common.sh"
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
# shellcheck source=../scripts/lib/sidecar_common.sh
. "$LIB"
fail=0
export CLAUDE_PROOF_HOST_VAR=host  # a runner with no CLAUDE*/ANTHROPIC* host variable leaves the scrub empty
joined() { local IFS=' '; printf '%s' "${SC_SCRUB[*]:-}"; }

# --- case 1: caller value survives, and is re-set AFTER its own unset
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 SC_TOOLS="Read,Glob"
sc_scrub_env; s="$(joined)"
if [[ "$s" == *"-u CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"*"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0"* ]]; then
  echo "OK   passthrough: caller ceiling 0 re-set after its unset"
else echo "FAIL passthrough: $s"; fail=1; fi

# --- case 2: unset + Workflow named -> still absent (the resolver refuses Workflow upstream)
unset CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS; export SC_TOOLS="Workflow,Read,Glob,Grep"
sc_scrub_env; s="$(joined)"
if [[ -n "$s" && "$s" != *"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS="* ]]; then
  echo "OK   no default: Workflow in SC_TOOLS adds no ceiling"
else echo "FAIL no default: $s"; fail=1; fi

# --- case 3: unset + no Workflow -> absent
export SC_TOOLS="Read,Glob"
sc_scrub_env; s="$(joined)"
if [[ "$s" != *"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS="* ]]; then
  echo "OK   absent: no Workflow, no ceiling override"
else echo "FAIL absent: $s"; fail=1; fi

# --- case 4: the scrub still unsets a host var
export CLAUDE_CODE_ENTRYPOINT=claude-desktop
sc_scrub_env; s="$(joined)"
if [[ "$s" == *"-u CLAUDE_CODE_ENTRYPOINT"* ]]; then
  echo "OK   scrub: host CLAUDE_CODE_ENTRYPOINT still unset"
else echo "FAIL scrub: $s"; fail=1; fi

# --- case 5: the parent-session tag rides through the scrub, so tools/reap.py can prove a detached
#     child is this session's after CLAUDE_CODE_SESSION_ID is unset and its wrapper has exited
export CLAUDE_CODE_SESSION_ID=parent-sid; SC_PARENT_SESSION_ID=parent-sid
sc_scrub_env; s="$(joined)"
if [[ "$s" == *"-u CLAUDE_CODE_SESSION_ID"*"SIDECAR_PARENT_SESSION_ID=parent-sid"* ]]; then
  echo "OK   parent tag: SIDECAR_PARENT_SESSION_ID set after the session id's unset"
else echo "FAIL parent tag: $s"; fail=1; fi

# --- case 6: no parent session -> no tag
SC_PARENT_SESSION_ID=""
sc_scrub_env; s="$(joined)"
if [[ "$s" != *"SIDECAR_PARENT_SESSION_ID="* ]]; then
  echo "OK   no parent: no tag"
else echo "FAIL no parent: $s"; fail=1; fi

# --- case 7: the scrub is every backend's; the 5-minute cache TTL is the Anthropic launcher's alone,
#     so a codex-proxy, deepseek or opencode child never carries it
export CLAUDE_CODE_PROMPT_CACHE_TTL=1h
sc_scrub_env; s="$(joined)"
if [[ "$s" == *"-u CLAUDE_CODE_PROMPT_CACHE_TTL"* && "$s" != *"CLAUDE_CODE_PROMPT_CACHE_TTL="* ]]; then
  echo "OK   non-Anthropic: the scrub drops a host cache TTL and sets none"
else echo "FAIL non-Anthropic ttl: $s"; fail=1; fi
for l in codex_proxy deepseek opencode; do
  if grep -q PROMPT_CACHE_TTL "$HERE/../scripts/${l}_sidecar.sh"; then
    echo "FAIL ${l}_sidecar.sh sets a cache TTL"; fail=1
  else echo "OK   ${l}_sidecar.sh leaves the cache TTL unset"; fi
done

# --- case 8: a bench arm's work runs below normal. CLAUDE_CODE_SHELL_PREFIX receives each command the CLI
#     spawns (Bash tool, hooks, MCP servers) as ONE shell string; the CLI itself keeps its priority.
unset CLAUDE_CODE_SHELL_PREFIX
BENCH_ARM=1 sc_scrub_env; s="$(joined)"
prefix="$(printf '%s\n' "${SC_SCRUB[@]}" | sed -n 's/^CLAUDE_CODE_SHELL_PREFIX=//p')"
if [ -n "$prefix" ] && [ -f "$prefix" ]; then
  echo "OK   arm prefix: $prefix"
  out="$("$prefix" "printf 'a b' && echo ' c'; exit 3")"; rc=$?
  if [ "$out" = "a b c" ] && [ "$rc" = 3 ]; then echo "OK   arm prefix runs its one string through bash and keeps the exit code"
  else echo "FAIL arm prefix ran <$out> rc=$rc"; fail=1; fi
  if [ "${OS:-}" = Windows_NT ]; then
    pri="$("$prefix" "python3 -c 'import ctypes as c; k=c.windll.kernel32; k.GetCurrentProcess.restype=c.c_void_p; k.GetPriorityClass.argtypes=[c.c_void_p]; print(hex(k.GetPriorityClass(k.GetCurrentProcess())))'")"
    [ "$pri" = 0x4000 ] && echo "OK   arm prefix child runs below normal" || { echo "FAIL arm prefix child priority $pri"; fail=1; }
    # A caller already below normal (a lowered runner reads as nice 8) must not push the arm's work to idle.
    # The plant sets nice 8 itself, since this proof may already run under that runner.
    n=$(nice)
    pri="$(nice -n $(( n < 8 ? 8 - n : 0 )) "$prefix" "python3 -c 'import ctypes as c; k=c.windll.kernel32; k.GetCurrentProcess.restype=c.c_void_p; k.GetPriorityClass.argtypes=[c.c_void_p]; print(hex(k.GetPriorityClass(k.GetCurrentProcess())))'")"
    [ "$pri" = 0x4000 ] && echo "OK   arm prefix child under a below-normal caller stays below normal" || { echo "FAIL arm prefix child under a below-normal caller priority $pri"; fail=1; }
  fi
else echo "FAIL arm prefix: none in <$s>"; fail=1; fi

# --- case 9: a non-arm dispatch keeps its tools at the caller's priority
BENCH_ARM="" sc_scrub_env; s="$(joined)"
if [[ "$s" != *"CLAUDE_CODE_SHELL_PREFIX="* ]]; then echo "OK   non-arm: no shell prefix"
else echo "FAIL non-arm prefix: $s"; fail=1; fi

# --- case 10: launcher-input SC_ names do not reach the child. They are the launcher's own inputs (declared runs
#     and writes, stall/clock/comparison settings, keys); the child reads the launcher's output as CLAUDE_CODE_*
#     names. A child that carried SC_JOB_RUNS would hand a nested launch the outer job's declared runs as its own.
export SC_JOB_RUNS='["/codify"]' SC_JOB_WRITES='["/declared.md"]' SC_STALL_SEC=12 SC_COMPARISON=1 \
       SC_WORK_KEY=k SC_UPSTREAM_KEY=local SC_MEMORY_CHECKED=1 SC_LABEL=job-a
sc_scrub_env; s="$(joined)"
missing=""
for n in SC_JOB_RUNS SC_JOB_WRITES SC_STALL_SEC SC_COMPARISON SC_WORK_KEY SC_UPSTREAM_KEY SC_MEMORY_CHECKED; do
  case " $s " in *" -u $n "*) ;; *) missing="$missing $n" ;; esac
done
if [ -z "$missing" ]; then echo "OK   sc-names: launcher-input SC_ names are unset for the child"
else echo "FAIL sc-names: not unset:$missing ($s)"; fail=1; fi
child="$(env "${SC_SCRUB[@]}" bash -c 'printf "runs=%s|writes=%s|stall=%s|label=%s|clabel=%s" \
  "${SC_JOB_RUNS-<unset>}" "${SC_JOB_WRITES-<unset>}" "${SC_STALL_SEC-<unset>}" "${SC_LABEL-<unset>}" \
  "${CLAUDE_CODE_SIDECAR_LABEL-<unset>}"')"
if [ "$child" = "runs=<unset>|writes=<unset>|stall=<unset>|label=job-a|clabel=job-a" ]; then
  echo "OK   sc-names: the child env drops the launcher inputs and keeps SC_LABEL beside CLAUDE_CODE_SIDECAR_LABEL"
else echo "FAIL sc-names child env: $child"; fail=1; fi
# The nested-launch seam: the forwarding expression every launcher's run_claude runs reads SC_JOB_RUNS from the
# env it is handed. In the child's env it names no runs, so a nested child cannot inherit this job's declaration.
nested="$(env "${SC_SCRUB[@]}" bash -c 'printf "%s" "${SC_JOB_RUNS:+CLAUDE_CODE_SIDECAR_RUNS=$SC_JOB_RUNS}"')"
if [ -z "$nested" ]; then echo "OK   sc-names: a nested launch forwards no inherited declared runs"
else echo "FAIL sc-names: nested launch forwarded $nested"; fail=1; fi
unset SC_JOB_RUNS SC_JOB_WRITES SC_STALL_SEC SC_COMPARISON SC_WORK_KEY SC_UPSTREAM_KEY SC_MEMORY_CHECKED SC_LABEL

[ "$fail" = 0 ] && echo "PASS test_sidecar_scrub_passthrough" || echo "FAIL test_sidecar_scrub_passthrough"
exit "$fail"
