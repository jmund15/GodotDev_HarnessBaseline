#!/usr/bin/env bash
# test_sidecar_detach.sh — RED/GREEN proof for the -X foreground->background detach path added
# to sc_reexec_snapshot() in lib/sidecar_common.sh (plan: .claude/plans/sidecar-detach.md, D1).
#
# RED RECORD (run once against HEAD's lib before implementing; see d1_report.md for the full
# transcript). Controls are cases that ALREADY pass against the pre-D1 lib because they never
# touch the new -X trigger at all — a case is a genuine red/green distinguisher only when it
# fails old and passes new.
#   1  -X, no -R                                 RED  (old: exit 2, generic "bad usage" message,
#                                                       not "-X needs -R" — message asserted)
#   2  -AX -R <rec> (malformed cluster)           RED  (old: exit 2, generic message, not
#                                                       "-X must be a standalone argument")
#   3  -l -X -R <rec> (X is -l's VALUE)          CONTROL (old lib has no -X awareness at all,
#                                                       so -l simply consumes the next token
#                                                       exactly as it does today)
#   4  -X -R <rec>, unwritable snapshot dir       RED  (old: exit 2 via invalid option, not the
#                                                       required exit 1 "cannot snapshot")
#   5  -A -X -R <rec> -P <prog> -l <label>        RED  (old: exit 2, no DETACHED lines at all)
#   6  sleeping/exiting detached child             RED  (old: never spawns; no .exit ever appears)
#   7  live snapshot pid while child runs          RED  (old: no snapshot claim/rename exists)
#   8  parent killed right after the launch returns RED (old: nothing survives — there is
#                                                       nothing to survive)
#   9  reused record (.exit pre-exists)            RED  (old: exit 2 via invalid option, not the
#                                                       required exit 1; files untouched by
#                                                       accident, not by the reuse guard)
#  10  two concurrent -X launches, one record      RED  (old: zero spawns, not exactly one)
#  11  resume through the detach path              RED  (old: never spawns; sc_resume_loop never
#                                                       runs inside a detached job)
#  12  no -X, ordinary foreground dispatch         CONTROL (path is untouched by this change)
#  13  every lib launcher calls sc_reexec_snapshot CONTROL until opencode_sidecar.sh is edited,
#      "$@" right after sourcing the lib                then RED->GREEN on that one file
#  14  detached launch releases the caller's pipe RED  (D1 first build: a 12 s child held
#                                                       $(...) for the whole run, because the
#                                                       job subshell kept fd 1 and 2)
#  18  --check takes no snapshot copy                      RED before the lib's --check skip
#  19  a dispatch still takes one                          CONTROL (unchanged path)
#
# Proof contract: exit 0 pass, 1 fail, 2 only when the proof cannot bind its target (lib/launcher
# missing, scratch dir uncreatable). Fixtures and the fake launcher are written under the system
# temp directory at run time, never inside the repo. Kill only a pid this proof itself recorded.
#
# Override SC_LIB_UNDER_TEST to point at a different lib copy (used for the RED run against
# HEAD's pre-D1 lib); it defaults to the real lib next to this test.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
LIB="${SC_LIB_UNDER_TEST:-$ROOT/scripts/lib/sidecar_common.sh}"
[ -f "$LIB" ] || { echo "CANNOT RUN: lib not found at $LIB"; exit 2; }

TMPBASE="${TEMP:-${TMPDIR:-/tmp}}"
[ -d "$TMPBASE" ] || { echo "CANNOT RUN: no usable temp dir (TEMP/TMPDIR unset and /tmp missing)"; exit 2; }
WORK="$(mktemp -d "$TMPBASE/sidecar-detach-test.XXXXXX" 2>/dev/null)" || { echo "CANNOT RUN: mktemp -d failed under $TMPBASE"; exit 2; }
export SIDECAR_LEDGER_PATH="$WORK/ledger.jsonl"
. "$HERE/lib/tick.sh"
# One give-up budget for every wait in this proof, read against wall time so a saturated host's stretched
# ticks never trip a guard that waits for a marker. It sits below the runner's 300 s bound for this proof
# (its adaptation.pure.defaults.json proof_timeouts entry), so a wait that never ends fails its named case before the runner ends the proof.
HANG_SEC=240
read_file() { [ -f "$1" ] && printf '%s' "$(<"$1")"; }
KILLED_PIDS_FILE="$WORK/.owned_pids"
: > "$KILLED_PIDS_FILE"

cleanup() {
  # Only ever kill a pid THIS proof recorded as its own — never a path substring, never a group.
  local p
  if [ -f "$KILLED_PIDS_FILE" ]; then
    while IFS= read -r p; do
      [ -n "$p" ] && kill -0 "$p" 2>/dev/null && kill -KILL "$p" 2>/dev/null
    done < "$KILLED_PIDS_FILE"
  fi
  rm -rf "$WORK" 2>/dev/null || :
}
trap cleanup EXIT

LAUNCHER="$WORK/fake_launcher.sh"
cat > "$LAUNCHER" <<'FAKE_LAUNCHER_EOF'
#!/usr/bin/env bash
# fake_launcher.sh — D1 test double for a real *_sidecar.sh launcher: source the lib, call
# sc_reexec_snapshot "$@" immediately (the one line every real launcher adds), then behave
# exactly as test_sidecar_detach.sh's env vars direct.
set -uo pipefail
SC_TRANSPORT="faketest"
# Every real launcher sets this before sourcing (anthropic_sidecar.sh:51 etc.) — the lib's
# snapshot re-exec passes it through, and an unset value is an unbound-variable crash under -u.
SC_LAUNCHER_DIR="${SC_LAUNCHER_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
# shellcheck disable=SC1090
. "${SC_LIB_UNDER_TEST:?SC_LIB_UNDER_TEST must point at the lib to test}"
sc_reexec_snapshot "$@"
if [ "${1:-}" = "--check" ]; then echo "CHECK_OK"; exit 0; fi
sc_check_launch_memory() { :; }; sc_check_quota_fit() { :; }

sc_parse_flags "$@"
shift "$SC_SHIFT"

if [ "${FAKE_MODE:-}" = "resume" ]; then
  : "${FAKE_CNT:?FAKE_CNT required for FAKE_MODE=resume}"
  : "${FAKE_FIXTURE:?FAKE_FIXTURE required for FAKE_MODE=resume}"
  SC_FORMAT=stream-json
  EXTRA_ARGS=()
  run_fn() {
    if [ ! -s "$FAKE_CNT" ]; then
      echo x >> "$FAKE_CNT"
      cat "$FAKE_FIXTURE"
    else
      printf '%s\n' '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read","input":{}}]}}' \
        '{"type":"result","subtype":"success","num_turns":9,"terminal_reason":"completed","session_id":"sid-resumed","result":"[{\"finding\":\"real\"}]"}'
    fi
  }
  OUTPUT="$(run_fn)"; rc=0
  sc_resume_loop run_fn ""
  printf '%s\n' "$OUTPUT"
  exit "${rc:-0}"
fi

echo "PARSED_MODEL=$SC_MODEL"
echo "PARSED_AUTHORIZED=$SC_AUTHORIZED"
echo "PARSED_LABEL=$SC_LABEL"
echo "PARSED_RECORD=$SC_RECORD"
echo "PARSED_PROGRESS=$SC_PROGRESS"
echo "PARSED_REST=$*"

[ -n "${FAKE_SLEEP:-}" ] && sleep "$FAKE_SLEEP"
[ -n "${FAKE_CHECK:-}" ] && sc_check_completion "$SC_RECORD" "$(pwd)"
[ -n "${FAKE_JSON:-}" ] && printf '%s\n' "$FAKE_JSON"
exit "${FAKE_EXIT:-0}"
FAKE_LAUNCHER_EOF

# The resume fixture is EXECUTED, not retyped, from the existing resume proof's own compaction
# ending — .claude/tests/sidecar_resume_loop_test.sh, function summary_ending() (its three
# printf'd JSON lines, cited in d1_report.md by line number). The function's exact source lines
# are sliced out and sourced, then called, so the fixture text can never drift from what that
# proof actually exercises.
RESUME_FIXTURE_SRC="$HERE/sidecar_resume_loop_test.sh"
FAKE_FIXTURE="$WORK/compaction_fixture.jsonl"
if [ -f "$RESUME_FIXTURE_SRC" ]; then
  start_ln="$(grep -n '^summary_ending() {' "$RESUME_FIXTURE_SRC" | head -1 | cut -d: -f1)"
  if [ -n "$start_ln" ]; then
    end_ln="$(awk -v s="$start_ln" 'NR>=s && /^}/{print NR; exit}' "$RESUME_FIXTURE_SRC")"
    if [ -n "$end_ln" ]; then
      sed -n "${start_ln},${end_ln}p" "$RESUME_FIXTURE_SRC" > "$WORK/.summary_ending_fn.sh"
      # shellcheck disable=SC1090
      ( source "$WORK/.summary_ending_fn.sh"; summary_ending ) > "$FAKE_FIXTURE" 2>/dev/null || true
    fi
  fi
fi
if [ ! -s "$FAKE_FIXTURE" ]; then
  echo "CANNOT RUN: could not extract the compaction fixture from $RESUME_FIXTURE_SRC (function summary_ending)"
  exit 2
fi

PASS=0; FAIL=0
declare -a FAILED_CASES=()

pass() { PASS=$((PASS+1)); echo "  PASS  $1"; }
fail() { FAIL=$((FAIL+1)); FAILED_CASES+=("$1"); echo "  FAIL  $1"; shift; for m in "$@"; do echo "        $m"; done; }

poll_until() { # <path>
  local p="$1" dl=$((SECONDS + HANG_SEC))
  while [ ! -e "$p" ] && [ "$SECONDS" -lt "$dl" ]; do tick 0.2; done
  [ -e "$p" ]
}

win_pid_of() { # <bash pid> -> Windows pid, if this is a Windows/MSYS bash
  ps -W 2>/dev/null | awk -v p="$1" '$1==p{print $4}'
}

record_owned_pid() { echo "$1" >> "$KILLED_PIDS_FILE"; }

run_launcher() { # runs the fake launcher with the given args, foreground, capturing stdout/stderr/rc
  local outv="$1" errv="$2" rcv="$3"; shift 3
  local o e r
  o="$(SC_LIB_UNDER_TEST="$LIB" bash "$LAUNCHER" "$@" 2>"$WORK/.stderr_tmp")"; r=$?
  e="$(<"$WORK/.stderr_tmp")"
  printf -v "$outv" '%s' "$o"
  printf -v "$errv" '%s' "$e"
  printf -v "$rcv" '%s' "$r"
}

echo "test_sidecar_detach — lib under test: $LIB"
echo

# --- 1. -X without -R: exit 2, spawns nothing -------------------------------------------------
REC1="$WORK/case1.record.json"
run_launcher out1 err1 rc1 -X
if [ "$rc1" = "2" ] && [[ "$err1" == *"-X needs -R"* ]] && [ ! -e "${REC1}.pid" ]; then
  pass "1 -X without -R exits 2 with '-X needs -R', spawns nothing"
else
  fail "1 -X without -R" "rc=$rc1 (want 2)" "stderr=$err1 (want '-X needs -R')"
fi

# --- 2. -AX -R <rec>: malformed cluster, exit 2, spawns nothing -------------------------------
REC2="$WORK/case2.record.json"
run_launcher out2 err2 rc2 -AX -R "$REC2"
if [ "$rc2" = "2" ] && [[ "$err2" == *"-X must be a standalone argument"* ]] && [ ! -e "${REC2}.pid" ]; then
  pass "2 -AX -R <rec> exits 2 with '-X must be a standalone argument', spawns nothing"
else
  fail "2 -AX -R <rec>" "rc=$rc2 (want 2)" "stderr=$err2 (want '-X must be a standalone argument')" "pid file exists=$( [ -e "${REC2}.pid" ] && echo yes || echo no )"
fi

# --- 3. -l -X -R <rec>: -X is -l's VALUE, foreground writer records its own exit -----------
REC3="$WORK/case3.record.json"
run_launcher out3 err3 rc3 -l -X -R "$REC3"
if [ "$rc3" = "0" ] && [[ "$out3" == *"PARSED_LABEL=-X"* ]] \
   && [ -s "${REC3}.pid" ] && [ "$(read_file "${REC3}.exit")" = "0" ] && [ ! -e "${REC3}.out" ]; then
  pass "3 -l -X -R <rec> treats -X as -l's value, foreground writer records exit 0 (CONTROL)"
else
  fail "3 -l -X -R <rec>" "rc=$rc3 (want 0)" "stdout=$out3" "exit=$(read_file "${REC3}.exit")"
fi

# --- 4. -X -R <rec>, unwritable snapshot dir: exit 1, spawns nothing --------------------------
REC4="$WORK/case4.record.json"
BADTEMP="$WORK/case4.not_a_dir"
: > "$BADTEMP"   # a FILE, so mkdir -p "$BADTEMP/sidecar-snapshots" fails
out4="$(TEMP="$BADTEMP" SC_LIB_UNDER_TEST="$LIB" bash "$LAUNCHER" -X -R "$REC4" 2>"$WORK/.stderr_tmp")"; rc4=$?
err4="$(<"$WORK/.stderr_tmp")"
if [ "$rc4" = "1" ] && [[ "$err4" == *"cannot snapshot; detach refused"* ]] && [ ! -e "${REC4}.out" ]; then
  pass "4 unwritable snapshot dir exits 1 'cannot snapshot; detach refused', spawns nothing"
else
  fail "4 unwritable snapshot dir" "rc=$rc4 (want 1)" "stderr=$err4"
fi

# --- 5. -A -X -R <rec> -P <prog> -l <label>: prints paths, fields match ----------------------
# Whether the launch waits on its child is case 14's decision (a 12 s job still running at return).
REC5="$WORK/case5.record.json"
PROG5="$WORK/case5.progress"
run_launcher out5 err5 rc5 -A -X -R "$REC5" -P "$PROG5" -l case5label
if [ "$rc5" = "0" ] \
   && [[ "$out5" == *"DETACHED pid="* ]] && [[ "$out5" == *"OUT=${REC5}.out"* ]] \
   && [[ "$out5" == *"ERR=${REC5}.err"* ]] && [[ "$out5" == *"EXIT=${REC5}.exit"* ]] \
   && [[ "$out5" == *"WAIT="* ]]; then
  if poll_until "${REC5}.exit"; then
    child_out5="$(read_file "${REC5}.out")"
    if [[ "$child_out5" == *"PARSED_AUTHORIZED=1"* ]] && [[ "$child_out5" == *"PARSED_LABEL=case5label"* ]] \
       && [[ "$child_out5" == *"PARSED_RECORD=$REC5"* ]] && [[ "$child_out5" == *"PARSED_PROGRESS=$PROG5"* ]]; then
      pass "5 detach prints the 4 paths, child's echoed fields match every flag"
    else
      fail "5 detach child fields" "out=$child_out5"
    fi
  else
    fail "5 detach child never wrote ${REC5}.exit"
  fi
else
  fail "5 -A -X -R <rec> -P <prog> -l <label>" "rc=$rc5" "stdout=$out5"
fi

# --- 6/7. sleeping child: exit code + JSON captured, and the live snapshot pid is real --------
REC67="$WORK/case67.record.json"
OUT67F="$WORK/case67.parent.out"; ERR67F="$WORK/case67.parent.err"
: > "$OUT67F"
( SC_LIB_UNDER_TEST="$LIB" FAKE_SLEEP=4 FAKE_JSON='{"case":"six-seven"}' FAKE_EXIT=3 \
  bash "$LAUNCHER" -A -X -R "$REC67" -l case67 >"$OUT67F" 2>"$ERR67F" ) &
PARENT67_PID=$!
record_owned_pid "$PARENT67_PID"
wait "$PARENT67_PID" 2>/dev/null
out67="$(read_file "$OUT67F")"
if [[ "$out67" != *"DETACHED pid="* ]]; then
  fail "6/7 setup: detach launch itself failed" "out=$out67 err=$(read_file "$ERR67F")"
else
  CHILD_PID=""
  while IFS= read -r _line; do [[ "$_line" == "DETACHED pid="* ]] && { CHILD_PID="${_line#DETACHED pid=}"; break; }; done <<< "$out67"
  SNAPDIR="${TEMP:-${TMPDIR:-/tmp}}/sidecar-snapshots"
  CLAIM_FILE="$SNAPDIR/$(basename "$LAUNCHER").claim-${PARENT67_PID}.sh"
  LIVE_SNAP="$SNAPDIR/$(basename "$LAUNCHER").${CHILD_PID}.sh"
  # Wait for the job's own rename mark, not a fixed second: case 7 checks it WHILE still sleeping.
  renamed=0; _rn_dl=$((SECONDS + HANG_SEC))
  while [ "$SECONDS" -lt "$_rn_dl" ]; do
    [ -e "$LIVE_SNAP" ] && [ ! -e "$CLAIM_FILE" ] && { renamed=1; break; }
    tick 0.2
  done
  if [ -e "$LIVE_SNAP" ] && kill -0 "$CHILD_PID" 2>/dev/null && [ ! -e "$CLAIM_FILE" ]; then
    pass "7 live snapshot names the running job's pid (kill -0 OK), and its claim copy is gone"
  else
    fail "7 live snapshot pid" \
      "renamed=$renamed" \
      "live_snap_exists=$([ -e "$LIVE_SNAP" ] && echo yes || echo no)" \
      "kill0=$(kill -0 "$CHILD_PID" 2>/dev/null && echo alive || echo dead)" \
      "claim_left=$([ -e "$CLAIM_FILE" ] && echo yes || echo no)"
  fi
  if poll_until "${REC67}.exit"; then
    ex="$(read_file "${REC67}.exit")"; outj="$(read_file "${REC67}.out")"
    if [ "$ex" = "3" ] && [[ "$outj" == *'{"case":"six-seven"}'* ]]; then
      pass "6 detached child: exit file holds 3, out file holds the JSON line"
    else
      fail "6 detached child result" "exit=$ex out=$outj"
    fi
  else
    fail "6 detached child never finished (no ${REC67}.exit within ${HANG_SEC}s)"
  fi
fi

# --- 8. parent killed right after the launch returns: exit file still appears ----------------
REC8="$WORK/case8.record.json"
PARENT_OUT8="$WORK/case8.parent.out"
: > "$PARENT_OUT8"
( SC_LIB_UNDER_TEST="$LIB" FAKE_SLEEP=2 FAKE_EXIT=0 FAKE_JSON='{"case":"eight"}' \
  bash "$LAUNCHER" -A -X -R "$REC8" -l case8 > "$PARENT_OUT8" 2>"$WORK/case8.parent.err" ) &
PARENT_PID=$!
record_owned_pid "$PARENT_PID"
# Wait for the parent to have printed DETACHED (it exits ~immediately after), then kill it -
# whether it is still alive at that instant or has already exited on its own is the point: the
# detached job (already forked, still 2s from finishing) must survive either way.
_c8_dl=$((SECONDS + HANG_SEC))
while [[ "$(read_file "$PARENT_OUT8")" != *"DETACHED pid="* ]] && [ "$SECONDS" -lt "$_c8_dl" ]; do
  tick 0.1
done
if [[ "$(uname -s 2>/dev/null)" == MINGW* || "$(uname -s 2>/dev/null)" == MSYS* ]]; then
  WIN_PARENT_PID="$(win_pid_of "$PARENT_PID")"
  if [ -n "$WIN_PARENT_PID" ]; then
    MSYS_NO_PATHCONV=1 taskkill /PID "$WIN_PARENT_PID" /T /F >/dev/null 2>&1
  fi
else
  kill -KILL "$PARENT_PID" 2>/dev/null
fi
wait "$PARENT_PID" 2>/dev/null
if poll_until "${REC8}.exit"; then
  pass "8 the detached job's exit file appears even though the parent was killed right after launch"
else
  fail "8 parent-killed survival" "no ${REC8}.exit within ${HANG_SEC}s of killing pid $PARENT_PID"
fi

# --- 9. reused record (.exit pre-exists): exit 1, every existing file byte-identical ----------
REC9="$WORK/case9.record.json"
printf 'PRE-EXISTING\n' > "${REC9}.exit"
SUM_BEFORE="$(sha1sum "${REC9}.exit" 2>/dev/null || cksum "${REC9}.exit")"
out9="$(SC_LIB_UNDER_TEST="$LIB" bash "$LAUNCHER" -A -X -R "$REC9" -l case9 2>"$WORK/.stderr_tmp")"; rc9=$?
err9="$(<"$WORK/.stderr_tmp")"
SUM_AFTER="$(sha1sum "${REC9}.exit" 2>/dev/null || cksum "${REC9}.exit")"
if [ "$rc9" = "1" ] && [[ "$err9" == *"record path already used"* ]] && [ "$SUM_BEFORE" = "$SUM_AFTER" ] \
   && [ ! -e "${REC9}.out" ] && [ ! -e "${REC9}.pid" ]; then
  pass "9 reused record (.exit pre-exists) exits 1, files left byte-identical"
else
  fail "9 reused record" "rc=$rc9 (want 1)" "stderr=$err9" "before=$SUM_BEFORE after=$SUM_AFTER"
fi

# --- 9b. record directory missing: the refusal names the missing directory, not "already used" ----
REC9B="$WORK/no-such-dir/case9b.record.json"
SC_LIB_UNDER_TEST="$LIB" bash "$LAUNCHER" -A -X -R "$REC9B" -l case9b >/dev/null 2>"$WORK/.stderr_tmp"; rc9b=$?
err9b="$(<"$WORK/.stderr_tmp")"
if [ "$rc9b" != "0" ] && [[ "$err9b" == *"record directory does not exist"* ]] && [[ "$err9b" != *"already used"* ]]; then
  pass "9b a missing record directory is named as missing"
else
  fail "9b missing record directory" "rc=$rc9b" "stderr=$err9b"
fi

# --- 10. two concurrent -X launches, one new record: exactly one spawns ----------------------
REC10="$WORK/case10.record.json"
( SC_LIB_UNDER_TEST="$LIB" bash "$LAUNCHER" -A -X -R "$REC10" -l case10a >"$WORK/case10a.out" 2>"$WORK/case10a.err"; echo $? > "$WORK/case10a.rc" ) &
P10A=$!
( SC_LIB_UNDER_TEST="$LIB" bash "$LAUNCHER" -A -X -R "$REC10" -l case10b >"$WORK/case10b.out" 2>"$WORK/case10b.err"; echo $? > "$WORK/case10b.rc" ) &
P10B=$!
record_owned_pid "$P10A"; record_owned_pid "$P10B"
wait "$P10A" 2>/dev/null; wait "$P10B" 2>/dev/null
RC10A="$(read_file "$WORK/case10a.rc")"; RC10B="$(read_file "$WORK/case10b.rc")"
OUT10A="$(read_file "$WORK/case10a.out")"; OUT10B="$(read_file "$WORK/case10b.out")"
DETACHED_COUNT=0
[[ "$OUT10A" == *"DETACHED pid="* ]] && DETACHED_COUNT=$((DETACHED_COUNT+1))
[[ "$OUT10B" == *"DETACHED pid="* ]] && DETACHED_COUNT=$((DETACHED_COUNT+1))
REFUSED_COUNT=0
[ "$RC10A" = "1" ] && REFUSED_COUNT=$((REFUSED_COUNT+1))
[ "$RC10B" = "1" ] && REFUSED_COUNT=$((REFUSED_COUNT+1))
if [ "$DETACHED_COUNT" = "1" ] && [ "$REFUSED_COUNT" = "1" ]; then
  pass "10 two concurrent -X launches on one record: exactly one spawns, the other exits 1"
else
  fail "10 concurrent claim" "detached_count=$DETACHED_COUNT refused_count=$REFUSED_COUNT" "10a: rc=$RC10A out=$OUT10A" "10b: rc=$RC10B out=$OUT10B"
fi

# --- 11. resume through the detach path -------------------------------------------------------
REC11="$WORK/case11.record.json"
CNT11="$WORK/case11.cnt"
: > "$CNT11"
out11="$(SC_LIB_UNDER_TEST="$LIB" FAKE_MODE=resume FAKE_CNT="$CNT11" FAKE_FIXTURE="$FAKE_FIXTURE" \
  bash "$LAUNCHER" -A -X -R "$REC11" -l case11 2>"$WORK/.stderr_tmp")"; rc11=$?
if [[ "$out11" == *"DETACHED pid="* ]] && poll_until "${REC11}.exit"; then
  ex11="$(read_file "${REC11}.exit")"; child_err11="$(read_file "${REC11}.err")"; child_out11="$(read_file "${REC11}.out")"
  if [ "$ex11" = "0" ] && [[ "$child_err11" == *"resuming session sid-compacted"* ]] && [[ "$child_out11" == *"sid-resumed"* ]]; then
    pass "11 detached run resumes once through sc_resume_loop and exits 0"
  else
    fail "11 resume through detach" "exit=$ex11" "child stderr=$child_err11" "child stdout=$child_out11"
  fi
else
  fail "11 resume through detach setup" "rc=$rc11 out=$out11" "child stderr=$(read_file "${REC11}.err")" "child out=$(read_file "${REC11}.out")" "pid=$(read_file "${REC11}.pid")"
fi

# --- 12. no -X: foreground exit code stays 7 and its durable writer records it (CONTROL) ----
REC12="$WORK/case12.record.json"
out12="$(SC_LIB_UNDER_TEST="$LIB" FAKE_EXIT=7 bash "$LAUNCHER" -R "$REC12" -l case12 2>"$WORK/.stderr_tmp")"; rc12=$?
if [ "$rc12" = "7" ] && [[ "$out12" == *"PARSED_RECORD=$REC12"* ]] \
   && [ -s "${REC12}.pid" ] && [ "$(read_file "${REC12}.exit")" = "7" ]; then
  pass "12 no -X returns exit 7 and the foreground writer records exit 7 (CONTROL)"
else
  fail "12 no -X foreground" "rc=$rc12 (want 7)" "out=$out12" "exit=$(read_file "${REC12}.exit")"
fi

# --- 13. every lib launcher calls sc_reexec_snapshot "$@" right after sourcing the lib --------
SCRIPTS_DIR="$ROOT/scripts"
CASE13_OK=1
CASE13_DETAIL=()
# One in-process read per script: a sed and a grep per line spawned hundreds of processes for a text scan.
for s in "$SCRIPTS_DIR"/*.sh; do
  [ -f "$s" ] || continue
  mapfile -t s_lines < "$s"
  src_line=0
  for ((i = 0; i < ${#s_lines[@]}; i++)); do
    [[ "${s_lines[i]}" == *'lib/sidecar_common.sh"'* ]] && src_line=$((i + 1))
  done
  [ "$src_line" -gt 0 ] || continue
  next_line=""
  for ((i = src_line; i < ${#s_lines[@]}; i++)); do
    trimmed="${s_lines[i]#"${s_lines[i]%%[![:space:]]*}"}"
    case "$trimmed" in
      ""|"#"*) continue ;;
      "set "*) continue ;;
      [A-Za-z_]*=*) continue ;;
      *) next_line="$trimmed"; break ;;
    esac
  done
  case "$next_line" in
    'sc_reexec_snapshot "$@"'*) : ;;
    *) CASE13_OK=0; CASE13_DETAIL+=("$s: next substantive line after sourcing the lib was: $next_line") ;;
  esac
done
if [ "$CASE13_OK" = 1 ]; then
  pass "13 every scripts/*.sh that sources the lib calls sc_reexec_snapshot \"\$@\" immediately after"
else
  fail "13 sc_reexec_snapshot placement" "${CASE13_DETAIL[@]}"
fi

echo
# --- 14. a detached launch releases the caller's output pipe ----------------------------------
# A held pipe returns only once the 12 s job has ended and written its exit file; the order, not the
# seconds, is the proof, so machine load cannot fail it. The job is alive at the return (a spawn that never
# ran has no exit file either); that it then runs to its exit file is case 6's decision, so the cleanup
# stops it here instead of waiting out its sleep.
REC14="$WORK/case14.record.json"
FAKE_SLEEP=12 run_launcher out14 err14 rc14 -X -R "$REC14"
c14_done_at_return=$( [ -e "${REC14}.exit" ] && echo yes || echo no )
c14_pid=""
while IFS= read -r _line; do [[ "$_line" == "DETACHED pid="* ]] && { c14_pid="${_line#DETACHED pid=}"; break; }; done <<< "$out14"
[ -n "$c14_pid" ] && record_owned_pid "$c14_pid"
c14_alive=$( [ -n "$c14_pid" ] && kill -0 "$c14_pid" 2>/dev/null && echo yes || echo no )
if [ "$rc14" = "0" ] && [ -n "$c14_pid" ] && [ "$c14_done_at_return" = no ] && [ "$c14_alive" = yes ]; then
  pass "14 detached launch returned while its 12 s job still ran"
else
  fail "14 detached launch releases the caller's pipe" "rc=$rc14 (want 0)" "job ended before the launch returned=$c14_done_at_return (want no)" "DETACHED pid=${c14_pid:-none}" "job alive at the return=$c14_alive (want yes)"
fi

# --- 15. the atomic detached claim has a Windows identity on its first line ------------------
if [ -r "/proc/$$/winpid" ]; then
  first_claim="$(<"${REC5}.pid")"; first_claim="${first_claim%%$'\n'*}"
  if [[ "$first_claim" == *"winpid="* ]]; then
    pass "15 detached first claim carries winpid"
  else
    fail "15 detached first claim carries winpid" "first line=$first_claim"
  fi
else
  pass "15 winpid unavailable on this host (POSIX control)"
fi

# --- 16. the detached host check skips on post_check.json, the file the host always writes ----
REC16="$WORK/case16.record.json"
printf '%s
' '{"claims":[],"verification":{}}' > "${REC16}.claims.json"
run_launcher out16 err16 rc16 -X -R "$REC16"
poll_until "${REC16}.exit"
if [ "$rc16" = "0" ] && [ -f "${REC16}.post_check.json" ]; then
  pass "16 a foreign claims.json does not suppress the detached host check"
else
  fail "16 foreign claims.json suppresses the host check" "rc=$rc16" "post_check.json present=$( [ -e "${REC16}.post_check.json" ] && echo yes || echo no )"
fi

# --- 17. a detached no-claims run is checked exactly once --------------------------------------
REC17="$WORK/case17.record.json"
FAKE_CHECK=1 run_launcher out17 err17 rc17 -X -R "$REC17"
poll_until "${REC17}.exit"
c17_n=0
if [ -f "${REC17}.err" ]; then while IFS= read -r _line; do [[ "$_line" == *'sidecar check:'* ]] && c17_n=$((c17_n+1)); done < "${REC17}.err"; fi
if [ "$rc17" = "0" ] && [ "$c17_n" = "1" ]; then
  pass "17 a detached run is checked exactly once"
else
  fail "17 detached run checked once" "rc=$rc17" "sidecar check lines=$c17_n (want 1)"
fi

# --- 18. --check takes no snapshot copy -------------------------------------------------------
# A check answers in seconds; the lib returns before the copy for --check. The temp base is this
# proof's own so the global sidecar-snapshots pile cannot answer the count.
CK18="$WORK/case18temp"; mkdir -p "$CK18"
out18="$(SC_LIB_UNDER_TEST="$LIB" TEMP="$CK18" bash "$LAUNCHER" --check 2>&1)"; rc18=$?
n18=0; for _f in "$CK18/sidecar-snapshots"/*.sh; do [ -f "$_f" ] && n18=$((n18+1)); done
if [ "$rc18" = "0" ] && [[ "$out18" == *CHECK_OK* ]] && [ "$n18" = "0" ]; then
  pass "18 --check made no snapshot copy"
else
  fail "18 --check made no snapshot copy" "rc=$rc18 (want 0)" "out=$out18" "snapshots=$n18 (want 0)"
fi

# --- 19. a dispatch still takes one ------------------------------------------------------------
CK19="$WORK/case19temp"; mkdir -p "$CK19"
out19="$(SC_LIB_UNDER_TEST="$LIB" TEMP="$CK19" FAKE_EXIT=0 bash "$LAUNCHER" -l case19 2>&1)"; rc19=$?
n19=0; for _f in "$CK19/sidecar-snapshots"/*.sh; do [ -f "$_f" ] && n19=$((n19+1)); done
if [ "$rc19" = "0" ] && [ "$n19" -ge 1 ]; then
  pass "19 a dispatch still takes a snapshot copy"
else
  fail "19 a dispatch still takes a snapshot copy" "rc=$rc19 (want 0)" "out=$out19" "snapshots=$n19 (want >=1)"
fi

echo "test_sidecar_detach: $PASS passed, $FAIL failed"
if [ "$FAIL" -gt 0 ]; then
  echo "failed: ${FAILED_CASES[*]}"
  exit 1
fi
exit 0
