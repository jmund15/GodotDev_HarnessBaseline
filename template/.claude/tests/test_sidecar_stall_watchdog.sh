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
#   6. a bench arm (BENCH_ARM=1) silent and idle for the stall window ends rc 124 with the STALLED marker.
# Every case must produce output; a zero-match run is a failure, never a pass.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib/sidecar_common.sh"
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
# Source only the function bodies: the lib has no top-level side effects beyond variable defaults.
# shellcheck source=../scripts/lib/sidecar_common.sh
. "$LIB"
sc_check_launch_memory() { :; }
SC_FORMAT="stream-json"
fail=0
say() { echo "$*"; }
d="$(mktemp -d)"
. "$HERE/lib/tick.sh"
# One give-up budget for every wait in this proof, read against wall time so a saturated host's stretched
# ticks never trip a guard that waits for a marker. It sits below the runner's 120 s bound for this proof
# (the default), so a wait that never ends fails its named case before the runner ends the proof.
HANG_SEC=90

# init is not a work event; the assistant line is, so the marker must appear and then be deleted.
stalling_child() { printf '{"type":"system","subtype":"init"}\n'; tick 6; printf '{"type":"assistant","n":1}\n'; tick 1; printf '{"type":"result","subtype":"success","result":"recovered"}\n'; }

# journal_event <record> <event>: 0 when the record's journal holds that row
journal_event() { local f="$1.journal.jsonl" c; [ -f "$f" ] || return 1; c="$(<"$f")"; [[ "$c" == *"\"event\": \"$2\""* ]]; }

# Case 1's child: silent after init until the proof has seen the `stalled` row and opened $GATE; the assistant line is the
# work event, and the run ends only once the watcher wrote `resumed`. The order decides the case, not seconds, so machine
# load that delays a poll cannot fail it. Each wait has a give-up budget, so a broken watcher fails the case and never hangs it.
gated_child() {
  printf '{"type":"system","subtype":"init"}\n'
  local dl=$((SECONDS + HANG_SEC))
  while [ ! -f "$GATE" ] && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
  printf '{"type":"assistant","n":1}\n'
  dl=$((SECONDS + HANG_SEC))
  while ! journal_event "$REC" resumed && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
  printf '{"type":"result","subtype":"success","result":"recovered"}\n'
}

# --- case 1: the stall writes a journal row, kills nothing, and the next work event writes resumed
P="$d/progress.jsonl"; : > "$P"
REC="$d/stall.record.json"; GATE="$d/gate"
rcfile="$d/rc"; outfile="$d/out"
(
  SC_RECORD="$REC" SC_STALL_SEC=3 SC_WATCH_POLL_SEC=2 OUTPUT="" rc=""
  sc_run_watched gated_child "$P"
  printf '%s' "$rc" > "$rcfile"; printf '%s' "$OUTPUT" > "$outfile"
) &
bg=$!
alive_when_marked=0; _c1_start=$SECONDS; _c1_seen=none; _c1_dl=$((SECONDS + HANG_SEC))
while [ "$SECONDS" -lt "$_c1_dl" ]; do
  if journal_event "$REC" stalled; then
    kill -0 "$bg" 2>/dev/null && alive_when_marked=1
    _c1_seen=$((SECONDS - _c1_start))
    break
  fi
  tick 1
done
: > "$GATE"
if wait "$bg" 2>/dev/null; then :; fi
rc="$(<"$rcfile")"
if [ "$alive_when_marked" = 1 ] && [ "$rc" = 0 ] && journal_event "$REC" resumed \
   && [ ! -f "$REC.stall" ] && [[ "$(<"$REC.journal.jsonl")" == *'"idle": '*[0-9]* ]] \
   && [[ "$(<"$outfile")" == *recovered* ]] && [[ "$(<"$P")" != *'"terminal_reason":"stall"'* ]]; then
  say "OK   stall signals: stalled row seen at ${_c1_seen}s with the child alive, resumed by the next work event, rc=0"
else
  say "FAIL stall: marked=$alive_when_marked seen_at=${_c1_seen}s rc=${rc:-none} marker_now=$( [ -f "$REC.stall" ] && echo present || echo gone ) out=$(tail -c 120 "$outfile" 2>/dev/null)"
  [ -f "$REC.journal.jsonl" ] && say "     journal: $(<"$REC.journal.jsonl")"
  fail=1
fi

# --- case 2: SC_STALL_SEC=0 disables the signal entirely
P2="$d/progress0.jsonl"; : > "$P2"
REC2="$d/off.record.json"
RC2="$d/rc0" OUT2="$d/out0"
(
  SC_RECORD="$REC2" SC_STALL_SEC=0 SC_WATCH_POLL_SEC=2 OUTPUT="" rc=""
  sc_run_watched stalling_child "$P2"
  printf '%s' "$rc" > "$RC2"; printf '%s' "$OUTPUT" > "$OUT2"
) &
bg2=$!
# The journal keeps every row the run wrote, so reading it after the child's own end covers the whole silence.
wait "$bg2" 2>/dev/null
if [ -f "$REC2.stall" ] || journal_event "$REC2" stalled; then
  say "FAIL disabled: SC_STALL_SEC=0 still wrote a marker or a row"; fail=1
else
  if [ "$(<"$RC2")" = 0 ] && [[ "$(<"$OUT2")" == *recovered* ]]; then
    say "OK   disabled: SC_STALL_SEC=0 writes no row and runs the child to its own end"
  else
    say "FAIL disabled: rc=$(<"$RC2")"; fail=1
  fi
fi

# --- case 3: the wall-clock kill is OFF unless a caller asks for it
default="$(unset SIDECAR_TIMEOUT; . "$LIB"; printf '%s' "${SC_TIMEOUT-UNSET}")"
opted="$(SIDECAR_TIMEOUT=1800; . "$LIB"; printf '%s' "$SC_TIMEOUT")"
if [ -z "$default" ] && [ "$opted" = 1800 ]; then
  say "OK   timeout: default is OFF (SC_TIMEOUT empty); SIDECAR_TIMEOUT/-T still reaches the launcher's kill guard"
else
  say "FAIL timeout: default='${default}' (want empty) opted='${opted}' (want 1800)"; fail=1
fi

# --- case 4: -R alone watches <record>.stream, and so does -R with -o json (which converts back at the end); an explicit -P and the no-flag run are unchanged
parsed() {  # $1.. launcher flags -> "<SC_PROGRESS>|<SC_FORMAT>"
  ( sc_check_duplicate_launch() { :; }
    sc_parse_flags "$@" >/dev/null 2>&1; printf '%s|%s' "$SC_PROGRESS" "$SC_FORMAT"; [ -z "$SC_CALLER_JSON" ] || printf '|json' )
}
REC4="$d/r4.json"
got_r="$(parsed -R "$REC4" prompt)"
got_p="$(parsed -R "$REC4" -P "$d/explicit.stream" prompt)"
got_n="$(parsed prompt)"
got_o="$(parsed -R "$REC4" -o json prompt)"
if [ "$got_r" = "$REC4.stream|stream-json" ] && [ "$got_p" = "$d/explicit.stream|stream-json" ]    && [ "${got_n%%|*}" = "" ] && [ "$got_o" = "$REC4.stream|stream-json|json" ]; then
  say "OK   -R defaults -P to <record>.stream, with -o json too; explicit -P kept; no flags leave it empty"
else
  say "FAIL progress default: -R='$got_r' -R+-P='$got_p' -R+-o='$got_o' none='$got_n'"; fail=1
fi
P4="${got_r%%|*}"; : > "$P4"
# Silent after init until the watcher writes its `stalled` row (a ceiling ends the wait, so an unwatched run still ends).
short_stall_child() {
  printf '{"type":"system","subtype":"init"}\n'
  local dl=$((SECONDS + HANG_SEC))
  while ! journal_event "$REC4" stalled && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
  printf '{"type":"assistant","n":1}\n'; printf '{"type":"result","subtype":"success","result":"done4"}\n'
}
err4="$d/err4"; seen4=0
(
  SC_RECORD="$REC4" SC_STALL_SEC=2 SC_WATCH_POLL_SEC=2 OUTPUT="" rc=""
  sc_run_watched short_stall_child "$P4" 2> "$err4"
) &
bg4=$!
wait "$bg4" 2>/dev/null || :
journal_event "$REC4" stalled && seen4=1
if [ "$seen4" = 1 ] && [[ "$(<"$err4")" != *'watchdog is OFF'* ]]; then
  say "OK   a -R run with no -P is watched: the stall row appears and no OFF notice prints"
else
  say "FAIL -R without -P unwatched: marker_seen=$seen4 stderr=$(<"$err4")"; fail=1
fi

# --- case 5: a child silent on the stream but burning CPU (a long test run inside a tool) is alive: no marker
# The burn is the child shell itself, not a spawned interpreter: a python start on a loaded host costs the
# first CPU window, so the watchdog could read the child idle before its CPU showed and mark it stalled.
busy_child() { printf '{"type":"system","subtype":"init"}\n'
  local end=$((SECONDS + 16))
  while [ "$SECONDS" -lt "$end" ]; do :; done
  printf '{"type":"result","subtype":"success","result":"busy-done"}\n'; }
P5="$d/progress5.jsonl"; : > "$P5"; REC5="$d/busy.record.json"; seen5=0
# A saturated host can hold a busy loop under 0.3 s of CPU per 1 s window, so this case counts any measurable CPU
# as alive; the idle child (case 6) uses none. A tree_cpu.py reading takes 1-5 s on a saturated host, and the first
# live check needs the baseline reading plus a second one, so the stall window is 12 s, not 4.
(
  SC_RECORD="$REC5" SC_STALL_SEC=12 SC_WATCH_POLL_SEC=2 SC_CPU_WINDOW_SEC=1 SC_CPU_ALIVE_SEC=0.05 OUTPUT="" rc=""
  sc_run_watched busy_child "$P5"
  printf '%s' "$rc" > "$d/rc5"; printf '%s' "$OUTPUT" > "$d/out5"
) &
bg5=$!
_c5_dl=$((SECONDS + HANG_SEC))
while kill -0 "$bg5" 2>/dev/null && [ "$SECONDS" -lt "$_c5_dl" ]; do journal_event "$REC5" stalled && seen5=1; tick 1; done
wait "$bg5" 2>/dev/null || :
if [ "$seen5" = 0 ] && [ "$(<"$d/rc5")" = 0 ] && [[ "$(<"$d/out5")" == *busy-done* ]]; then
  say "OK   a stream-silent child burning CPU is alive: no stall row, rc=0"
else say "FAIL busy child: marker_seen=$seen5 rc=$(<"$d/rc5")"; fail=1; fi

# --- case 6: a bench arm (unattended) silent AND idle for the stall window ends as a resumable stall void
idle_child() { printf '{"type":"system","subtype":"init"}\n'; tick 40; printf '{"type":"result","subtype":"success","result":"late"}\n'; }
P6="$d/progress6.jsonl"; : > "$P6"; REC6="$d/idle.record.json"
# rc 124 is the stall ending the arm: the child's own end after its 40 s sleep answers 0 with its "late" result.
(
  BENCH_ARM=1 SC_RECORD="$REC6" SC_STALL_SEC=4 SC_WATCH_POLL_SEC=2 SC_CPU_WINDOW_SEC=1 SC_CPU_ALIVE_SEC=0.3 OUTPUT="" rc=""
  sc_run_watched idle_child "$P6" 2> "$d/err6"
  printf '%s' "$rc" > "$d/rc6"
) &
bg6=$!
wait "$bg6" 2>/dev/null || :
if [ "$(<"$d/rc6")" = 124 ] && [[ "$(<"$d/err6")" == *'STALLED: the sidecar watchdog'* && "$(<"$d/err6")" == *'no CPU work'* ]]; then
  say "OK   an idle silent bench arm ends after the stall window (rc 124, STALLED marker for the void)"
else say "FAIL idle arm: rc=$(<"$d/rc6") err=$(tail -c 200 "$d/err6" 2>/dev/null)"; fail=1; fi

# --- case 7: a CPU read that fails, or never happens inside the silence, is reported as that, never as "no CPU work"
quiet_child() { printf '{"type":"system","subtype":"init"}\n'; tick 30; printf '{"type":"result","subtype":"success","result":"late"}\n'; }
for shape in "unreadable:1:could not be read" "unmeasured:600:was not measured"; do
  IFS=: read -r note window words <<< "$shape"
  P7="$d/progress-$note.jsonl"; : > "$P7"; REC7="$d/$note.record.json"
  (
    [ "$note" = unreadable ] && python3() { case "$1" in */tree_cpu.py) return 1 ;; *) command python3 "$@" ;; esac; }
    BENCH_ARM=1 SC_RECORD="$REC7" SC_STALL_SEC=4 SC_WATCH_POLL_SEC=2 SC_CPU_WINDOW_SEC="$window" OUTPUT="" rc=""
    sc_run_watched quiet_child "$P7" 2> "$d/err-$note"
  )
  # The stalled journal row carries the same fact; a session dispatch reads only that row.
  (
    [ "$note" = unreadable ] && python3() { case "$1" in */tree_cpu.py) return 1 ;; *) command python3 "$@" ;; esac; }
    unset BENCH_ARM
    REC7="$d/$note-row.record.json"
    held_child() { printf '{"type":"system","subtype":"init"}\n'; local dl=$((SECONDS + HANG_SEC))
      while ! journal_event "$REC7" stalled && [ "$SECONDS" -lt "$dl" ]; do tick 0.1; done
      printf '{"type":"result","subtype":"success","result":"done7"}\n'; }
    : > "$P7"
    SC_RECORD="$REC7" SC_STALL_SEC=4 SC_WATCH_POLL_SEC=2 SC_CPU_WINDOW_SEC="$window" OUTPUT="" rc=""
    sc_run_watched held_child "$P7" 2>/dev/null
  )
  err7="$(<"$d/err-$note")"; row7="$(<"$d/$note-row.record.json.journal.jsonl")"
  if [[ "$err7" == *"$words"* && "$err7" != *'no CPU work'* && "$row7" == *"\"cpu\": \"$note\""* ]]; then
    say "OK   the $note CPU reading is named as such in the STALLED line and the stalled row"
  else say "FAIL $note CPU: err=$(tail -c 200 "$d/err-$note" 2>/dev/null) row=$row7"; fail=1; fi
done

# --- case 8: the tree kill names each verified pid and never walks the OS parent pids (`taskkill /T`)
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
  else say "FAIL sc_kill_tree ($kind tree): got '$got' want '$want'"; fail=1; fi
done

rm -rf "$d"
exit $fail
