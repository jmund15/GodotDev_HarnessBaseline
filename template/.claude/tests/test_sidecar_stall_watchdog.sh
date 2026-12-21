#!/usr/bin/env bash
# Proof that the sidecar stall watchdog (lib/sidecar_common.sh sc_run_watched) judges liveness by work events and tree CPU:
#   1. a child silent for longer than SC_STALL_SEC gets a `stalled` journal row and is still alive; the next
#      work event writes `resumed` and the run reaches its own end with rc=0 (never 9);
#   2. SC_STALL_SEC=0 writes no row and no marker;
#   3. SIDECAR_TIMEOUT unset leaves the wall-clock kill OFF (SC_TIMEOUT empty); the opt-in still reaches
#      the launcher's `timeout` guard.
#   4. `-R` without `-P` defaults the progress stream to <record>.stream so the watchdog runs; an
#      explicit `-P` is kept and neither flag keeps the unwatched run;
#   5. a stream-silent child burning CPU is alive: no marker, rc 0;
#   6. a bench arm (BENCH_ARM=1) silent and idle for the stall window ends rc 124 with the STALLED marker;
#   7. a CPU reading that failed, or never happened inside the silence, is named as that in the STALLED line and
#      the stalled row, never as "no CPU work";
#   8. the tree kill names each verified pid and never walks the OS parent pids;
#   9. a child that already ended during its CPU reading writes no `stalled` row.
# Every case must produce output; a zero-match run is a failure, never a pass.
#
# The cases share nothing but the sourced lib, and each one's time is a wait on its own watcher, so they run at once,
# each in its own subshell with its own files, and report in order once all have ended.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib/sidecar_common.sh"
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
# Source only the function bodies: the lib has no top-level side effects beyond variable defaults.
# shellcheck source=../scripts/lib/sidecar_common.sh
. "$LIB"
sc_check_launch_memory() { :; }
SC_FORMAT="stream-json"
say() { echo "$*"; }
d="$(mktemp -d)"
. "$HERE/lib/tick.sh"
# One give-up budget for every wait in this proof, read against wall time so a saturated host's stretched
# ticks never trip a guard that waits for a marker. It sits below the runner's 120 s bound for this proof
# (the default), so a wait that never ends fails its named case before the runner ends the proof.
HANG_SEC=90

# journal_event <record> <event>: 0 when the record's journal holds that row
journal_event() { local f="$1.journal.jsonl" c; [ -f "$f" ] || return 1; c="$(<"$f")"; [[ "$c" == *"\"event\": \"$2\""* ]]; }

# held_child <record>: silent after init until the watcher wrote its `stalled` row (a give-up budget ends the wait,
# so an unwatched run still ends), then its own end.
held_child() {
  printf '{"type":"system","subtype":"init"}\n'
  local dl=$((SECONDS + HANG_SEC))
  while ! journal_event "$1" stalled && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
  printf '{"type":"assistant","n":1}\n'; printf '{"type":"result","subtype":"success","result":"held"}\n'
}

# --- case 1: the stall writes a journal row, kills nothing, and the next work event writes resumed
# The child is silent after init until the proof has seen the `stalled` row and opened $GATE; the assistant line is the
# work event, and the run ends only once the watcher wrote `resumed`. The order decides the case, not seconds, so machine
# load that delays a poll cannot fail it. Each wait has a give-up budget, so a broken watcher fails the case and never hangs it.
case1() {
  local P="$d/progress.jsonl" REC="$d/stall.record.json" GATE="$d/gate" rcfile="$d/rc" outfile="$d/out"
  : > "$P"
  gated_child() {
    printf '{"type":"system","subtype":"init"}\n'
    local dl=$((SECONDS + HANG_SEC))
    while [ ! -f "$GATE" ] && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
    printf '{"type":"assistant","n":1}\n'
    dl=$((SECONDS + HANG_SEC))
    while ! journal_event "$REC" resumed && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
    printf '{"type":"result","subtype":"success","result":"recovered"}\n'
  }
  (
    SC_RECORD="$REC" SC_STALL_SEC=2 SC_WATCH_POLL_SEC=1 OUTPUT="" rc=""
    sc_run_watched gated_child "$P"
    printf '%s' "$rc" > "$rcfile"; printf '%s' "$OUTPUT" > "$outfile"
  ) &
  local bg=$! alive_when_marked=0 start=$SECONDS seen=none dl=$((SECONDS + HANG_SEC)) code
  while [ "$SECONDS" -lt "$dl" ]; do
    if journal_event "$REC" stalled; then
      kill -0 "$bg" 2>/dev/null && alive_when_marked=1
      seen=$((SECONDS - start))
      break
    fi
    tick 1
  done
  : > "$GATE"
  wait "$bg" 2>/dev/null || :
  code="$(<"$rcfile")"
  if [ "$alive_when_marked" = 1 ] && [ "$code" = 0 ] && journal_event "$REC" resumed \
     && [ ! -f "$REC.stall" ] && [[ "$(<"$REC.journal.jsonl")" == *'"idle": '*[0-9]* ]] \
     && [[ "$(<"$outfile")" == *recovered* ]] && [[ "$(<"$P")" != *'"terminal_reason":"stall"'* ]]; then
    say "OK   stall signals: stalled row seen at ${seen}s with the child alive, resumed by the next work event, rc=0"
  else
    say "FAIL stall: marked=$alive_when_marked seen_at=${seen}s rc=${code:-none} marker_now=$( [ -f "$REC.stall" ] && echo present || echo gone ) out=$(tail -c 120 "$outfile" 2>/dev/null)"
    [ -f "$REC.journal.jsonl" ] && say "     journal: $(<"$REC.journal.jsonl")"
  fi
}

# --- case 2: SC_STALL_SEC=0 disables the signal entirely
case2() {
  local P="$d/progress0.jsonl" REC="$d/off.record.json" RC="$d/rc0" OUT="$d/out0"
  : > "$P"
  # Silent past several polls, then a work event: an enabled watcher writes its row inside that silence.
  silent_child() { printf '{"type":"system","subtype":"init"}\n'; tick 3; printf '{"type":"assistant","n":1}\n'; tick 1; printf '{"type":"result","subtype":"success","result":"recovered"}\n'; }
  (
    SC_RECORD="$REC" SC_STALL_SEC=0 SC_WATCH_POLL_SEC=1 OUTPUT="" rc=""
    sc_run_watched silent_child "$P"
    printf '%s' "$rc" > "$RC"; printf '%s' "$OUTPUT" > "$OUT"
  ) &
  # The journal keeps every row the run wrote, so reading it after the child's own end covers the whole silence.
  wait "$!" 2>/dev/null
  if [ -f "$REC.stall" ] || journal_event "$REC" stalled; then
    say "FAIL disabled: SC_STALL_SEC=0 still wrote a marker or a row"
  elif [ "$(<"$RC")" = 0 ] && [[ "$(<"$OUT")" == *recovered* ]]; then
    say "OK   disabled: SC_STALL_SEC=0 writes no row and runs the child to its own end"
  else
    say "FAIL disabled: rc=$(<"$RC")"
  fi
}

# --- case 3: the wall-clock kill is OFF unless a caller asks for it
case3() {
  local default opted
  default="$(unset SIDECAR_TIMEOUT; . "$LIB"; printf '%s' "${SC_TIMEOUT-UNSET}")"
  opted="$(SIDECAR_TIMEOUT=1800; . "$LIB"; printf '%s' "$SC_TIMEOUT")"
  if [ -z "$default" ] && [ "$opted" = 1800 ]; then
    say "OK   timeout: default is OFF (SC_TIMEOUT empty); SIDECAR_TIMEOUT/-T still reaches the launcher's kill guard"
  else
    say "FAIL timeout: default='${default}' (want empty) opted='${opted}' (want 1800)"
  fi
}

# --- case 4: -R alone watches <record>.stream, and so does -R with -o json (which converts back at the end); an explicit -P and the no-flag run are unchanged
case4() {
  # $1.. launcher flags -> "<SC_PROGRESS>|<SC_FORMAT>"; the parse's own exit work (the finish row, the record's checks) is not what is decided.
  parsed() {
    ( sc_check_duplicate_launch() { :; }
      sc_parse_flags "$@" >/dev/null 2>&1; printf '%s|%s' "$SC_PROGRESS" "$SC_FORMAT"; [ -z "$SC_CALLER_JSON" ] || printf '|json'
      trap - EXIT )
  }
  local REC="$d/r4.json" got_r got_p got_n got_o
  got_r="$(parsed -R "$REC" prompt)"
  got_p="$(parsed -R "$REC" -P "$d/explicit.stream" prompt)"
  got_n="$(parsed prompt)"
  got_o="$(parsed -R "$REC" -o json prompt)"
  if [ "$got_r" = "$REC.stream|stream-json" ] && [ "$got_p" = "$d/explicit.stream|stream-json" ] \
     && [ "${got_n%%|*}" = "" ] && [ "$got_o" = "$REC.stream|stream-json|json" ]; then
    say "OK   -R defaults -P to <record>.stream, with -o json too; explicit -P kept; no flags leave it empty"
  else
    say "FAIL progress default: -R='$got_r' -R+-P='$got_p' -R+-o='$got_o' none='$got_n'"
  fi
  # The watcher runs on that stream: a stall row appears and no OFF notice prints.
  local P="${got_r%%|*}" err="$d/err4" seen=0
  : > "$P"
  short_stall_child() { held_child "$REC"; }
  (
    SC_RECORD="$REC" SC_STALL_SEC=2 SC_WATCH_POLL_SEC=1 OUTPUT="" rc=""
    sc_run_watched short_stall_child "$P" 2> "$err"
  ) &
  wait "$!" 2>/dev/null || :
  journal_event "$REC" stalled && seen=1
  if [ "$seen" = 1 ] && [[ "$(<"$err")" != *'watchdog is OFF'* ]]; then
    say "OK   a -R run with no -P is watched: the stall row appears and no OFF notice prints"
  else
    say "FAIL -R without -P unwatched: marker_seen=$seen stderr=$(<"$err")"
  fi
}

# --- case 5: a child silent on the stream but burning CPU (a long test run inside a tool) is alive: no stall row
# The burn is the child shell itself, spawning nothing: a python start on a loaded host costs the first CPU window, so
# the watchdog could read the child idle before its CPU showed and mark it stalled.
# The child burns until the stall window has passed in wall time and the watcher has finished three CPU readings
# (counted by a wrapper on its reader, after each returns), so a slow reading on a loaded host lengthens the burn,
# never the verdict, and no reading is left to find the child gone.
# Any measurable CPU counts as alive; the idle child (case 6) uses none.
case5() {
  eval "_real_$(declare -f sc_tree_working)"
  local P="$d/progress5.jsonl" REC="$d/busy.record.json" seen=0
  : > "$P"; : > "$d/cpu5.n"
  busy_child() { printf '{"type":"system","subtype":"init"}\n'
    local c="" i end=$((SECONDS + 5)) dl=$((SECONDS + HANG_SEC))
    while { [ "$SECONDS" -lt "$end" ] || [ "${#c}" -lt 3 ]; } && [ "$SECONDS" -lt "$dl" ]; do
      for ((i = 0; i < 20000; i++)); do :; done
      IFS= read -r c < "$d/cpu5.n" || :
    done
    printf '{"type":"result","subtype":"success","result":"busy-done"}\n'; }
  (
    sc_tree_working() { local r; _real_sc_tree_working "$@"; r=$?; printf x >> "$d/cpu5.n"; return $r; }
    SC_RECORD="$REC" SC_STALL_SEC=3 SC_WATCH_POLL_SEC=1 SC_CPU_WINDOW_SEC=1 SC_CPU_ALIVE_SEC=0.05 OUTPUT="" rc=""
    sc_run_watched busy_child "$P"
    printf '%s' "$rc" > "$d/rc5"; printf '%s' "$OUTPUT" > "$d/out5"
  ) &
  wait "$!" 2>/dev/null || :
  journal_event "$REC" stalled && seen=1
  if [ "$seen" = 0 ] && [ "$(<"$d/rc5")" = 0 ] && [[ "$(<"$d/out5")" == *busy-done* ]]; then
    say "OK   a stream-silent child burning CPU is alive: no stall row, rc=0"
  else
    say "FAIL busy child: marker_seen=$seen rc=$(<"$d/rc5") readings=$(<"$d/cpu5.n") rows=$(grep -o '"event": "[a-z]*"\|"idle.*' "$REC.journal.jsonl" | tr "\n" " ")"
  fi
}

# --- case 6: a bench arm (unattended) silent AND idle for the stall window ends as a resumable stall void
# The window is wide enough for the watcher's first CPU reading to land inside it when the case shares the host with its siblings.
case6() {
  idle_child() { printf '{"type":"system","subtype":"init"}\n'; tick 40; printf '{"type":"result","subtype":"success","result":"late"}\n'; }
  local P="$d/progress6.jsonl" REC="$d/idle.record.json" err="$d/err6"
  : > "$P"
  # rc 124 is the stall ending the arm: the child's own end after its 40 s sleep answers 0 with its "late" result.
  (
    BENCH_ARM=1 SC_RECORD="$REC" SC_STALL_SEC=6 SC_WATCH_POLL_SEC=1 SC_CPU_WINDOW_SEC=1 SC_CPU_ALIVE_SEC=0.3 OUTPUT="" rc=""
    sc_run_watched idle_child "$P" 2> "$err"
    printf '%s' "$rc" > "$d/rc6"
  ) &
  wait "$!" 2>/dev/null || :
  if [ "$(<"$d/rc6")" = 124 ] && [[ "$(<"$err")" == *'STALLED: the sidecar watchdog'* && "$(<"$err")" == *'no CPU work'* ]]; then
    say "OK   an idle silent bench arm ends after the stall window (rc 124, STALLED marker for the void)"
  else
    say "FAIL idle arm: rc=$(<"$d/rc6") err=$(tail -c 200 "$err" 2>/dev/null)"
  fi
}

# --- case 7: a CPU read that fails, or never happens inside the silence, is reported as that, never as "no CPU work"
# $1 = "<note>:<cpu window>:<words the STALLED line names>". The STALLED line (a bench arm) and the stalled journal row
# (a session dispatch reads only that row) are two surfaces of one reading, so each gets its own run.
case7() {
  local note window words
  IFS=: read -r note window words <<< "$1"
  quiet_child() { printf '{"type":"system","subtype":"init"}\n'; tick 30; printf '{"type":"result","subtype":"success","result":"late"}\n'; }
  local Pa="$d/progress-$note.jsonl" Pb="$d/progress-$note-row.jsonl" RECa="$d/$note.record.json" RECb="$d/$note-row.record.json"
  row_child() { held_child "$RECb"; }
  : > "$Pa"; : > "$Pb"
  (
    [ "$note" = unreadable ] && python3() { case "$1" in */tree_cpu.py) return 1 ;; *) command python3 "$@" ;; esac; }
    BENCH_ARM=1 SC_RECORD="$RECa" SC_STALL_SEC=3 SC_WATCH_POLL_SEC=1 SC_CPU_WINDOW_SEC="$window" OUTPUT="" rc=""
    sc_run_watched quiet_child "$Pa" 2> "$d/err-$note"
  ) &
  local bga=$!
  (
    [ "$note" = unreadable ] && python3() { case "$1" in */tree_cpu.py) return 1 ;; *) command python3 "$@" ;; esac; }
    unset BENCH_ARM
    SC_RECORD="$RECb" SC_STALL_SEC=3 SC_WATCH_POLL_SEC=1 SC_CPU_WINDOW_SEC="$window" OUTPUT="" rc=""
    sc_run_watched row_child "$Pb" 2>/dev/null
  ) &
  wait "$bga" "$!" 2>/dev/null || :
  local err row
  err="$(<"$d/err-$note")"; row="$(<"$RECb.journal.jsonl")"
  if [[ "$err" == *"$words"* && "$err" != *'no CPU work'* && "$row" == *"\"cpu\": \"$note\""* ]]; then
    say "OK   the $note CPU reading is named as such in the STALLED line and the stalled row"
  else
    say "FAIL $note CPU: err=$(tail -c 200 "$d/err-$note" 2>/dev/null) row=$row"
  fi
}

# --- case 8: the tree kill names each verified pid and never walks the OS parent pids (`taskkill /T`)
case8() {
  local shape kind want got
  for shape in "listed:/PID 111 /PID 222 /F" "unlisted:/PID 999 /F"; do
    IFS=: read -r kind want <<< "$shape"
    got="$(
      ps() { printf 'PID PPID PGID WINPID\n4242 1 1 999\n'; }
      python3() { case "$1" in */_win_processes.py) [ "$kind" = listed ] && printf '111\r\n222\r\n' ;; *) command python3 "$@" ;; esac; }
      taskkill() { printf '%s\n' "$*" >> "$d/killed-$kind"; }
      kill() { :; }
      sc_end_seat() { :; }
      : > "$d/killed-$kind"
      sc_kill_tree 4242 2>/dev/null
      printf '%s' "$(<"$d/killed-$kind")"
    )"
    if [ "$got" = "$want" ]; then say "OK   sc_kill_tree ($kind tree): taskkill $got"
    else say "FAIL sc_kill_tree ($kind tree): got '$got' want '$want'"; fi
  done
}

# --- case 9: a child that already ended during its CPU reading writes no `stalled` row
# The child ends inside the watcher's second CPU reading (the one after the baseline): a wrapper on sc_tree_working
# opens the child's end gate, waits until the watched shell is gone, then calls the real reader, so the reading finds
# its tree gone. The order decides the case -- the gate opens only inside that reading and the real reader runs only
# after the end -- so no sleep race decides it. A bench-free run must end rc 0 with its result and no row.
case9() {
  eval "_real_$(declare -f sc_tree_working)"
  local P="$d/progress9.jsonl" REC="$d/ended.record.json" ENDGATE="$d/end9.gate" nfile="$d/cpu9.n" rcfile="$d/rc9" outfile="$d/out9"
  : > "$P"; : > "$nfile"
  ending_child() {
    printf '{"type":"system","subtype":"init"}\n'
    local dl=$((SECONDS + HANG_SEC))
    while [ ! -f "$ENDGATE" ] && [ "$SECONDS" -lt "$dl" ]; do tick 0.05; done
    printf '{"type":"result","subtype":"success","result":"ended-early"}\n'
  }
  (
    sc_tree_working() {
      local n
      printf x >> "$nfile"
      IFS= read -r n < "$nfile"
      if [ "${#n}" -ge 2 ] && [ ! -f "$ENDGATE" ]; then
        : > "$ENDGATE"
        local wdl=$((SECONDS + HANG_SEC))
        while kill -0 "$1" 2>/dev/null && [ "$SECONDS" -lt "$wdl" ]; do tick 0.05; done
      fi
      _real_sc_tree_working "$@"
    }
    SC_RECORD="$REC" SC_STALL_SEC=1 SC_WATCH_POLL_SEC=1 SC_CPU_WINDOW_SEC=1 SC_CPU_ALIVE_SEC=0.05 OUTPUT="" rc=""
    sc_run_watched ending_child "$P"
    printf '%s' "$rc" > "$rcfile"; printf '%s' "$OUTPUT" > "$outfile"
  ) &
  wait "$!" 2>/dev/null || :
  local readings; readings="$(<"$nfile")"
  if [ "${#readings}" -ge 2 ] && [ "$(<"$rcfile")" = 0 ] && [[ "$(<"$outfile")" == *ended-early* ]] \
     && ! journal_event "$REC" stalled && [ ! -f "$REC.stall" ]; then
    say "OK   a child that ended during its CPU reading writes no stalled row: rc=0, readings=${#readings}"
  else
    say "FAIL ended child: readings=${#readings} rc=$(<"$rcfile") rows=$( [ -f "$REC.journal.jsonl" ] && tr '\n' ' ' < "$REC.journal.jsonl" ) out=$(tail -c 120 "$outfile" 2>/dev/null)"
  fi
}

# Start every case, then print each one's lines in the order above.
pids=(); labels=()
run_case() {
  local i="${#pids[@]}"
  labels[i]="$1"
  ( "$@" ) > "$d/res.$i" 2> "$d/res.$i.err" &
  pids+=($!)
}
run_case case1; run_case case2; run_case case3; run_case case4; run_case case5; run_case case6
run_case case7 "unreadable:1:could not be read"; run_case case7 "unmeasured:600:was not measured"; run_case case8
run_case case9
wait "${pids[@]}" 2>/dev/null || :
fail=0
for i in "${!pids[@]}"; do
  [ -s "$d/res.$i" ] || { echo "FAIL ${labels[$i]}: no output ($(tail -c 300 "$d/res.$i.err" 2>/dev/null))"; fail=1; continue; }
  cat "$d/res.$i"
  if grep -q '^FAIL' "$d/res.$i"; then fail=1; sed 's/^/     stderr: /' "$d/res.$i.err" | tail -n 8; fi
done

rm -rf "$d"
exit $fail
