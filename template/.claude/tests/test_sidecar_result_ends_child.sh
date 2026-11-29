#!/usr/bin/env bash
# Proof that a terminal result ends the child (lib/sidecar_common.sh sc_run_watched):
#   1. a child that wrote its success result and stays alive (a background task would re-wake it, each
#      wake a billed turn) is ended SC_RESULT_GRACE_SEC after that result: the run returns rc=0 with the
#      first result, the re-wake never reaches OUTPUT, and the stub's process is gone;
#   2. the same with an error result returns rc=1, the code claude -p exits with on an error result;
#   3. a child that exits by itself right after its result keeps its own rc and no end notice prints;
#   4. a child silent past the grace with NO result is never ended: it reaches its own late result;
#   5. SC_RESULT_GRACE_SEC=0 turns the end off: the lingering child runs to its own exit;
#   6. a usage-limit result with no reset time keeps the watch fields in place;
#   7. `-R` with an explicit `-o json` (and no `-P`) watches a stream like `-R` alone, and the caller still
#      gets the json contract: one result object, the first result, never the re-wake or stream rows;
#      `-o text` keeps its refusal and a run without `-R` stays unwatched;
#   8. a seat process outside the watched subshell's tree (its Windows parent exited) is ended by its seat tag.
# The child is a stub function; no model is launched. Every case must print OK or FAIL.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib/sidecar_common.sh"
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
# shellcheck source=../scripts/lib/sidecar_common.sh
. "$LIB"
sc_check_launch_memory() { :; }
SC_FORMAT="stream-json"
fail=0
d="$(mktemp -d)"
say() { echo "$*"; }

# A lingering stub waits for the case's release file, which ONLY bounded_run writes, and only after the run
# returned (or the case was read as held). It therefore cannot exit by itself while the run is watched, so a
# run that returns at all has proven the launcher ended the child at the grace -- that condition, never the
# seconds a loaded machine spent, is what cases 1 and 2 decide. 1800 s only keeps a killed proof from
# leaving the stub behind; it is never a pass condition.
wait_release() {
  local i=0
  while [ ! -e "${CASE_RELEASE:?}" ] && [ "$i" -lt 1800 ]; do sleep 1; i=$((i+1)); done
}
# A result, then the wait claude -p does while a background task runs, then the re-wake that task causes.
lingering_ok() {
  printf '%s' "$BASHPID" > "$d/stub.pid"
  printf '{"type":"system","subtype":"init","session_id":"s1"}\n{"type":"assistant","n":1}\n'
  printf '{"type":"result","subtype":"success","is_error":false,"result":"first","session_id":"s1"}\n'
  wait_release
  printf '{"type":"system","subtype":"init","session_id":"s1"}\n{"type":"assistant","n":2}\n'
  printf '{"type":"result","subtype":"success","is_error":false,"result":"rewake","session_id":"s1"}\n'
}
lingering_err() {
  printf '{"type":"assistant","n":1}\n'
  printf '{"type":"result","subtype":"success","is_error":true,"result":"Credit balance is too low","session_id":"s1"}\n'
  wait_release
  printf '{"type":"result","subtype":"success","is_error":true,"result":"rewake","session_id":"s1"}\n'
}
prompt_exit() { printf '{"type":"assistant","n":1}\n{"type":"result","is_error":false,"result":"done3"}\n'; return 0; }
late_result() { printf '{"type":"system","subtype":"init"}\n'; sleep 5; printf '{"type":"assistant","n":1}\n{"type":"result","is_error":false,"result":"late"}\n'; }
short_linger() { printf '{"type":"assistant","n":1}\n{"type":"result","is_error":false,"result":"first5"}\n'; sleep 5; printf '{"type":"result","is_error":false,"result":"rewake5"}\n'; }

# Seconds a case may run before the proof reads it as HELD. This bounds only a launcher that never ends its
# lingering child: wait_release then never returns (see above), so the case cannot finish on its own. The
# lingering cases measure 5-8 s here, and the worst loaded main check recorded before this fix read 34 s for
# one (main-check row, 2026-11-28; the old `secs < 20` turned that pace into a failure) -- ~5x margin, and
# no pass condition.
SC_CASE_HANG_SEC=180

# bounded_run <name> <body-fn> [args] -> $d/<name>.{done,held,secs} and whatever the body wrote
bounded_run() {
  local name="$1" fn="$2" start deadline rp
  shift 2
  rm -f "$d/$name.done" "$d/$name.held" "$d/$name.release"
  start=$SECONDS; deadline=$((start + SC_CASE_HANG_SEC))
  ( export CASE_RELEASE="$d/$name.release"; "$fn" "$@"; printf done > "$d/$name.done" ) &
  rp=$!
  while [ ! -e "$d/$name.done" ] && [ "$SECONDS" -lt "$deadline" ]; do sleep 0.2; done
  if [ ! -e "$d/$name.done" ]; then
    printf 'held %ss, no end' "$(( SECONDS - start ))" > "$d/$name.held"
    : > "$d/$name.release"          # let the stub write its re-wake, so the held body can still be reaped
    deadline=$((SECONDS + 60))
    while [ ! -e "$d/$name.done" ] && [ "$SECONDS" -lt "$deadline" ]; do sleep 0.2; done
  fi
  [ -e "$d/$name.done" ] || kill "$rp" 2>/dev/null
  wait "$rp" 2>/dev/null
  : > "$d/$name.release"            # no stub is ever left waiting, whatever the case's verdict
  echo $(( SECONDS - start )) > "$d/$name.secs"
}

case_body() { # <name> <fn> <grace>
  SC_RECORD="$d/$1.record.json" SC_STALL_SEC=0 SC_WATCH_POLL_SEC=1 SC_RESULT_GRACE_SEC="$3" OUTPUT="" rc=""
  sc_run_watched "$2" "$d/$1.stream" 2> "$d/$1.err"
  printf '%s' "$rc" > "$d/$1.rc"; printf '%s' "$OUTPUT" > "$d/$1.out"
}

# run_case <name> <fn> <grace> -> $d/<name>.{rc,out,err,secs,held}
run_case() {
  : > "$d/$1.stream"
  bounded_run "$1" case_body "$1" "$2" "$3"
}
field() { cat "$d/$1.$2" 2>/dev/null; }

# --- case 1
run_case c1 lingering_ok 2
stub="$(cat "$d/stub.pid" 2>/dev/null)"
alive=no; [ -n "$stub" ] && kill -0 "$stub" 2>/dev/null && alive=yes
held1="$(cat "$d/c1.held" 2>/dev/null)"
if [ -z "$held1" ] && [ "$(field c1 rc)" = 0 ] && grep -q '"first"' "$d/c1.out" \
   && ! grep -q rewake "$d/c1.out" && [ "$alive" = no ] && grep -q 'terminal result' "$d/c1.err"; then
  say "OK   a child alive past its success result is ended after the grace: rc=0, first result kept, stub gone ($(field c1 secs)s)"
else
  say "FAIL lingering success: held=${held1:-no} rc=$(field c1 rc) secs=$(field c1 secs) stub_alive=$alive out=$(tail -c 160 "$d/c1.out" 2>/dev/null) err=$(cat "$d/c1.err" 2>/dev/null)"
  fail=1
fi
[ "$alive" = yes ] && kill "$stub" 2>/dev/null

# --- case 2
run_case c2 lingering_err 2
held2="$(cat "$d/c2.held" 2>/dev/null)"
if [ -z "$held2" ] && [ "$(field c2 rc)" = 1 ] && grep -q 'Credit balance is too low' "$d/c2.out" \
   && ! grep -q rewake "$d/c2.out" && grep -q 'terminal result' "$d/c2.err"; then
  say "OK   an error result lingering past the grace ends with rc=1, the error result kept"
else
  say "FAIL lingering error: held=${held2:-no} rc=$(field c2 rc) secs=$(field c2 secs) out=$(tail -c 160 "$d/c2.out" 2>/dev/null) err=$(cat "$d/c2.err" 2>/dev/null)"; fail=1
fi

# --- case 3
run_case c3 prompt_exit 2
if [ "$(field c3 rc)" = 0 ] && grep -q done3 "$d/c3.out" && ! grep -q 'terminal result' "$d/c3.err"; then
  say "OK   a child that exits after its result keeps its own rc and prints no end notice"
else
  say "FAIL prompt exit: rc=$(field c3 rc) err=$(cat "$d/c3.err" 2>/dev/null)"; fail=1
fi

# --- case 4
run_case c4 late_result 1
if [ "$(field c4 rc)" = 0 ] && grep -q '"late"' "$d/c4.out" && ! grep -q 'terminal result' "$d/c4.err"; then
  say "OK   a child silent past the grace with no result runs to its own result"
else
  say "FAIL no-result silence: rc=$(field c4 rc) out=$(tail -c 160 "$d/c4.out" 2>/dev/null) err=$(cat "$d/c4.err" 2>/dev/null)"; fail=1
fi

# --- case 5
run_case c5 short_linger 0
if [ "$(field c5 rc)" = 0 ] && grep -q rewake5 "$d/c5.out" && ! grep -q 'terminal result' "$d/c5.err"; then
  say "OK   SC_RESULT_GRACE_SEC=0 leaves a lingering child to its own exit"
else
  say "FAIL grace off: rc=$(field c5 rc) out=$(tail -c 160 "$d/c5.out" 2>/dev/null) err=$(cat "$d/c5.err" 2>/dev/null)"; fail=1
fi

# --- case 6: an empty --watch field (no reset time) keeps every later field in place
printf '{"type":"assistant","session_id":"s1"}\n{"type":"result","is_error":true,"api_error_status":429,"result":"usage limit","session_id":"s1"}\n' > "$d/c6.stream"
got6="$(SC_RECORD="" _sc_off=0 _sc_run=0 SC_USAGE_LIMIT_RESET="" SC_USAGE_LIMIT_SID="" SC_USAGE_MARKED=1
        sc_watch_step "$d/c6.stream"; printf '%s|%s|%s' "$SC_USAGE_LIMITED" "$SC_USAGE_LIMIT_RESET" "$SC_USAGE_LIMIT_SID")"
if [ "$got6" = "1||s1" ]; then
  say "OK   a usage limit with no reset time keeps resets empty and the session id in its own field"
else
  say "FAIL empty field shifted the watch fields: limited|reset|sid='$got6' (want 1||s1)"; fail=1
fi

# --- case 7: -R with an explicit -o json is watched as a stream and still answers in the json contract
settle() { # <record> <format-set> <format> -> "<progress>|<format>|<caller_json>"
  ( SC_RECORD="$1" SC_PROGRESS="" SC_FORMAT_SET="$2" SC_FORMAT="$3" SC_CALLER_JSON=""
    sc_settle_format; printf '%s|%s|%s' "$SC_PROGRESS" "$SC_FORMAT" "$SC_CALLER_JSON" )
}
got="$(settle "$d/r7" 1 json)"
[ "$got" = "$d/r7.stream|stream-json|1" ] && say "OK   -R with an explicit -o json watches <record>.stream and remembers the json contract" \
  || { say "FAIL -R -o json: '$got' (want $d/r7.stream|stream-json|1)"; fail=1; }
got="$(settle "$d/r7" "" json)"
[ "$got" = "$d/r7.stream|stream-json|" ] && say "OK   -R alone streams with no json conversion owed" \
  || { say "FAIL -R alone: '$got'"; fail=1; }
got="$(settle "" 1 json)"
[ "$got" = "|json|" ] && say "OK   a run without -R stays unwatched in its own format" \
  || { say "FAIL no -R: '$got'"; fail=1; }
got="$(settle "$d/r7" 1 text)"
[ "$got" = "|text|" ] && say "OK   -R with -o text is left for its refusal" \
  || { say "FAIL -R -o text: '$got'"; fail=1; }

json_body() { # <caller-json>
  SC_RECORD="$d/j.record.json" SC_STALL_SEC=0 SC_WATCH_POLL_SEC=1 SC_RESULT_GRACE_SEC=2 OUTPUT="" rc="" \
  SC_CALLER_JSON="$1" SC_COMPACT_RESUMES=0
  sc_run_watched lingering_ok "$d/j.stream" 2> "$d/j.err"
  sc_resume_loop lingering_ok "$d/j.stream" 2>> "$d/j.err"
  printf '%s\n' "$OUTPUT" > "$d/j.out"
}
json_run() { # <caller-json> -> converted OUTPUT on stdout
  : > "$d/j.stream"
  bounded_run j json_body "$1"
  cat "$d/j.out" 2>/dev/null
}
out7="$(json_run 1)"
kind7="$(printf '%s' "$out7" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d.get("type"), d.get("result"))' 2>&1)"
if [ ! -e "$d/j.held" ] && [ "$kind7" = "result first" ] && ! grep -q rewake <<< "$out7" && grep -q 'terminal result' "$d/j.err"; then
  say "OK   a json-contract run ends at the grace and prints one result object, not stream rows"
else
  say "FAIL json contract: parsed='$kind7' out=$(printf '%s' "$out7" | tail -c 200) err=$(cat "$d/j.err" 2>/dev/null)"; fail=1
fi
out7b="$(json_run "")"
if [ "$(printf '%s\n' "$out7b" | grep -c '"type"')" -ge 3 ]; then
  say "OK   control: a stream run with no json contract keeps its stream rows"
else
  say "FAIL stream control converted: $(printf '%s' "$out7b" | tail -c 200)"; fail=1
fi
printf '{"type":"system","session_id":"s9"}\n' > "$d/j2.out"
out7c="$( SC_CALLER_JSON=1 SC_FORMAT=stream-json OUTPUT="$(cat "$d/j2.out")" rc=0; sc_resume_loop true "" 2>/dev/null; printf '%s' "$OUTPUT" )"
[ "$out7c" = "$(cat "$d/j2.out")" ] && say "OK   a stream with no result is left as written, never invented into one" \
  || { say "FAIL no-result stream was rewritten: $out7c"; fail=1; }

# --- case 8: a seat process whose Windows parent exited sits outside the watched subshell's tree (claude.exe after
# the subshell that ran env is gone); the launch's seat tag still names it, so the grace ends it.
alive_win() { MSYS_NO_PATHCONV=1 tasklist /FI "PID eq $1" /NH 2>/dev/null | grep -qw "$1"; }
broken_chain() {
  env SIDECAR_SEAT_LAUNCH_ID="$SC_LAUNCH_ID" python3 -c "
import subprocess, sys
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
open(sys.argv[1], 'w').write(str(child.pid))
" "$(cygpath -w "$d/orphan.pid" 2>/dev/null || printf '%s' "$d/orphan.pid")"
  printf '{"type":"assistant","n":1}\n{"type":"result","is_error":false,"result":"first8"}\n'
  sleep 40
  printf '{"type":"result","is_error":false,"result":"rewake8"}\n'
}
run_case c8 broken_chain 2
orphan="$(cat "$d/orphan.pid" 2>/dev/null)"
gone8=no; [ -n "$orphan" ] && ! alive_win "$orphan" && gone8=yes
if [ "$(field c8 rc)" = 0 ] && grep -q first8 "$d/c8.out" && [ "$gone8" = yes ]; then
  say "OK   a seat process outside the watched tree is ended by its seat tag at the grace"
else
  say "FAIL seat outside the tree: rc=$(field c8 rc) orphan=$orphan gone=$gone8 err=$(cat "$d/c8.err" 2>/dev/null)"; fail=1
fi
[ -n "$orphan" ] && alive_win "$orphan" && MSYS_NO_PATHCONV=1 taskkill /PID "$orphan" /F >/dev/null 2>&1

# 9. The POSIX tree kill ends a parent before its children: a shell whose child dies first runs its next
#    command (the stub's re-wake) before its own kill lands. A planted process table records the kill order.
order="$(
  pgrep() { case "$2" in 10) echo 11 ;; 11) echo 12 ;; esac; }
  kill() { printf '%s ' "$1"; }
  sc_kill_descendants 10
)"
if [ "$order" = "10 11 12 " ]; then
  say "OK   the POSIX tree kill ends each parent before its children"
else
  say "FAIL POSIX tree kill order: got '$order', want '10 11 12 '"; fail=1
fi

# 10. A seat that exits by itself, with no grace kill, still has its tag swept once the launcher exits: a tool's pool
#     worker or loop whose parent died would otherwise run on for hours. Planted: the launcher's python3 call to
#     reap.py is recorded instead of run (what end-seat stops is test_reap.py's), so the case asserts the call itself.
clean_exit() { printf '{"type":"assistant","n":1}\n{"type":"result","is_error":false,"result":"done10"}\n'; return 0; }
(
  python3() { case "${1:-}" in */tools/reap.py) printf '%s\n' "$*" >> "$d/reap.calls" ;; *) command python3 "$@" ;; esac; }
  SC_RECORD="$d/c10.record.json" SC_STALL_SEC=0 SC_WATCH_POLL_SEC=1 SC_RESULT_GRACE_SEC=0 OUTPUT="" rc=""
  sc_run_watched clean_exit "$d/c10.stream" 2> "$d/c10.err"
  printf '%s' "$rc" > "$d/c10.rc"; printf '%s' "$SC_LAUNCH_ID" > "$d/c10.launch"
)
launch10="$(cat "$d/c10.launch" 2>/dev/null)"
if [ "$(field c10 rc)" = 0 ] && [ -n "$launch10" ] && grep -q "end-seat $launch10\$" "$d/reap.calls" 2>/dev/null \
    && [ "$(grep -c end-seat "$d/reap.calls")" = 1 ]; then
  say "OK   a clean seat exit runs end-seat for its launch once, at launcher exit"
else
  say "FAIL clean-exit sweep: rc=$(field c10 rc) launch=$launch10 calls=$(cat "$d/reap.calls" 2>/dev/null) err=$(cat "$d/c10.err" 2>/dev/null)"; fail=1
fi

rm -rf "$d"
exit $fail
