#!/usr/bin/env bash
# sidecar_common.sh — the shared half of every sidecar launcher.
#
# Sourced, never executed. A launcher supplies what is PROVIDER-specific (credential
# discovery, endpoint, how the child is actually spawned) and calls into here for
# everything that must be identical across providers: the flag surface, validation,
# the gate ladder, the entrypoint scrub, and the run-record.
#
# The flag surface is uniform BY CONSTRUCTION rather than by convention. A launcher that
# re-implemented getopts would drift one flag at a time, and the drift is invisible until
# a dispatch silently ignores an option the caller passed.
#
# Contract for a launcher:
#   SC_TRANSPORT     required, before sourcing — registry transport name
#   SC_ROOT          set here — absolute path to .claude/
#   sc_parse_flags "$@" ; shift "$SC_SHIFT"    then read the SC_* variables
#   sc_resolve_model                            fills SC_MODEL/SC_ALIAS/gates from the registry
#   sc_gate_availability / sc_gate_band / sc_gate_capacity / sc_gate_price_window
#   sc_build_disclosure                         fills SC_RUN_CWD and SC_APPEND_ARGS
#   sc_scrub_env                                fills SC_SCRUB for the launcher's child
#   sc_write_record <raw-output> <exit-code>
#
# EXIT CODES are a shared contract, keyed on by several consumers — never renumber:
#   0 ok · 2 bad usage/unresolvable model/unusable registry/invalid launch-memory override ·
#   3 credential missing
#   4 child CLI missing · 5 band gate refusal (-A overrides) · 6 balance floor unmet
#   (-A does NOT override) · 7 model UNAVAILABLE in the registry (-U overrides)
#   8 provider capacity or dispatch band unreadable (sc_gate_capacity; no flag overrides it)
#   9 RETIRED — the stall watchdog used to kill a silent child. A silent run now appends a
#   `stalled` journal row and keeps running. Do not reuse the code: consumers carry the old mapping.
#   10 pre-spawn dispatch floor, spent allowance or live exhausted marker; after spawn, a provider
#   usage limit stopped work (neither -A nor -U overrides)
#   11 peak pricing window refused on a gate.peakPolicy=refuse row (-W overrides, on the user's
#   word only; -A does not)
#   12 memory headroom below its floor: foreground refuses at once; a detached job waits,
#   then exits 12 if its opt-in -T / SIDECAR_TIMEOUT wait bound expires. No flag overrides it.
#   13 launch refused: a live launcher or seat child already runs this job (this -f prompt file under the
#   same -l label or -R record) or resumes this -r session (sc_check_duplicate_launch); nothing started.
#   Stop the old run first with the printed tools/reap.py command; no flag overrides it
#   14 RETIRED (never reuse the code).
#   16 endpoint unavailable right now (a `--check` live probe with no answer, HTTP 429 or 5xx): nothing
#   started; a fan-out moves the job to its next listed row. No flag overrides it.
#   15 re-pay refused: the spend ledger already holds a FINISHED row for this work key, or exists but cannot be read (tools/work_key.py:
#   the brief's bytes, the harness revision, the pin and the label, or the key the starting tool declared in
#   SIDECAR_WORK_KEY); nothing started. A deliberate repeat is different work: give it its own label. A
#   resume (-r) and a --check are never refused. No flag overrides it
#
# 8 is NOT 7. "This provider's capacity cannot be read" and "this transport is not in the
# roster" have different fixes and different overrides; one code for both would send a
# reader to the wrong one.
#
# Every code is the LAUNCHER's verdict, never a child CLI's own status passed through: a provider
# may use any number for anything (agy exits 3 on a quota refusal). `sc_child_rc` folds a child status
# into 0/1, keeping the launcher's own timeout verdict (124); a recognized refusal
# sets its own code (sc_finish_usage_limit -> 10, an auth marker -> 3).

# ------------------------------------------------------------------ fork-free spellings
# A fork is a process start (about 50 ms under a busy pool, and a launch makes hundreds), so what a bash builtin does
# alike is not run through dirname, basename, cat, mktemp or date. Each helper sets the variable its first argument
# names and answers like the tool for the shapes it handles; a shape it does not handle (an empty path, `//`, a trailing
# slash on a bare name) runs the tool, so the answer never differs. tests/test_sidecar_common_start.py compares each
# against its tool.

# sc_dirname VAR path -- `dirname -- path`.
sc_dirname() {
  local _p="$2" _t
  _t="${_p%/}"
  case "$_p" in
    ''|/|*//*|*'\'*|[A-Za-z]:|[A-Za-z]:[!/]*) printf -v "$1" '%s' "$(dirname -- "$_p")"; return 0 ;;
  esac
  case "$_t" in
    */*) _t="${_t%/*}"; printf -v "$1" '%s' "${_t:-/}" ;;
    *) if [ "$_t" = "$_p" ]; then printf -v "$1" '.'; else printf -v "$1" '%s' "$(dirname -- "$_p")"; fi ;;
  esac
}

# sc_basename VAR path -- `basename -- path`.
sc_basename() {
  local _p="$2" _t
  _t="${_p%/}"
  case "$_p" in
    ''|/|*//*|*'\'*|[A-Za-z]:|[A-Za-z]:[!/]*) printf -v "$1" '%s' "$(basename -- "$_p")"; return 0 ;;
  esac
  printf -v "$1" '%s' "${_t##*/}"
}

# sc_abs_file VAR path -- `$(cd "$(dirname path)" && pwd)/$(basename path)`: the directory a launch resolves a relative
# path against, joined to the file name. The directory step runs in this shell and restores the caller's directory,
# directory stack and OLDPWD; a directory that cannot be entered gives an empty directory part, as the subshell did.
sc_abs_file() {
  local _d _b _r="" _had="${OLDPWD+x}" _old="${OLDPWD:-}"
  sc_dirname _d "$2"; sc_basename _b "$2"
  if pushd -- "$_d" >/dev/null 2>&1; then _r="$PWD"; popd >/dev/null 2>&1; fi
  if [ -n "$_had" ]; then OLDPWD="$_old"; else unset OLDPWD; fi
  printf -v "$1" '%s/%s' "$_r" "$_b"
}

# sc_dir_w VAR path -- `VAR="$(cd "$(dirname path)" 2>/dev/null && { pwd -W 2>/dev/null || pwd; })"`, rc 1 when the
# directory cannot be entered. Runs in this shell and restores the caller's directory, stack and OLDPWD.
sc_dir_w() {
  local _d _had="${OLDPWD+x}" _old="${OLDPWD:-}" _rc=1
  sc_dirname _d "$2"
  if pushd -- "$_d" >/dev/null 2>&1; then sc_pwd_w "$1"; popd >/dev/null 2>&1; _rc=0; fi
  if [ -n "$_had" ]; then OLDPWD="$_old"; else unset OLDPWD; fi
  return "$_rc"
}

# sc_cat file -- `cat file` for one readable file: its exact bytes; an unreadable one runs cat for its message.
sc_cat() {
  local _t=""
  [ -r "$1" ] && [ ! -d "$1" ] || { cat "$1"; return; }
  IFS= read -r -N 2147483647 _t < "$1" 2>/dev/null || :
  printf '%s' "$_t"
}

# sc_slurp [--no-cr] VAR file -- `VAR="$(cat file)"`: the text without its trailing newlines (and without CRs under
# --no-cr, as `tr -d '\r' < file` does); rc 1 for a file that is not readable. `-N` takes the whole file, NULs dropped as
# `$(cat)` drops them; `-d ''` stops at the first NUL and costs about 1.75 s per MB on msys bash (80 MB: 141 s, against 12 s).
sc_slurp() {
  local _nocr=0 _t="" _pair=0
  [ "$1" != --no-cr ] || { _nocr=1; shift; }
  [ -r "$2" ] && [ ! -d "$2" ] || { printf -v "$1" ''; return 1; }
  IFS= read -r -N 2147483647 _t < "$2" 2>/dev/null || :
  [ "$_nocr" = 0 ] || _t="${_t//$'\r'/}"
  # msys bash's `$(...)` drops trailing CRLF pairs as well as newlines; every other bash drops only newlines.
  case "$OSTYPE" in msys*|cygwin*) _pair=1 ;; esac
  while :; do
    case "$_t" in
      *$'\r\n') if [ "$_pair" = 1 ]; then _t="${_t%$'\r\n'}"; else _t="${_t%$'\n'}"; fi ;;
      *$'\n') _t="${_t%$'\n'}" ;;
      *) break ;;
    esac
  done
  printf -v "$1" '%s' "$_t"
}

# sc_mktemp VAR -- `VAR="$(mktemp)"`: a new empty file under ${TMPDIR:-/tmp}, created with noclobber so a name taken
# in the race is never reused. The name carries the shell's pid and two random draws.
sc_mktemp() {
  local _p _n=0 _c=0 _rc=1
  case "$-" in *C*) _c=1 ;; esac
  set -C
  while [ "$_n" -lt 50 ]; do
    _p="${TMPDIR:-/tmp}/tmp.${BASHPID}${RANDOM}${RANDOM}"
    if { : > "$_p"; } 2>/dev/null; then _rc=0; break; fi
    _n=$((_n + 1))
  done
  [ "$_c" = 1 ] || set +C
  [ "$_rc" = 0 ] || return 1
  printf -v "$1" '%s' "$_p"
}

# sc_utc_now VAR -- `VAR="$(date -u +%Y-%m-%dT%H:%M:%SZ)"`.
sc_utc_now() { TZ=UTC printf -v "$1" '%(%Y-%m-%dT%H:%M:%SZ)T' -1; }

# sc_cmd_env_value VAR file NAME -- the value a CMD-format env file gives NAME, as
#   grep -iE '^[[:space:]]*set[[:space:]]+NAME=' file | head -1 | sed -E 's/^[[:space:]]*set[[:space:]]+NAME=//' \
#     | tr -d '\r' | sed -E 's/^"(.*)"$/\1/'
# printed it: the first line that names it (`set` and NAME matched without regard to case, the prefix stripped only
# in the case written), its CRs dropped, one pair of surrounding quotes dropped. An unreadable file or no such line
# gives an empty VAR. The value is never printed or logged here.
sc_cmd_env_value() {
  local _line _v="" _nc=0 _re="^[[:space:]]*set[[:space:]]+$3="
  [ -r "$2" ] && [ ! -d "$2" ] || { printf -v "$1" ''; return 0; }
  shopt -q nocasematch && _nc=1
  shopt -s nocasematch
  while IFS= read -r _line || [ -n "$_line" ]; do
    if [[ $_line =~ $_re ]]; then _v="$_line"; break; fi
  done < "$2"
  shopt -u nocasematch
  if [ -n "$_v" ]; then
    [[ $_v =~ $_re ]] && _v="${_v:${#BASH_REMATCH[0]}}"
    _v="${_v//$'\r'/}"
    [[ $_v =~ ^\"(.*)\"$ ]] && _v="${BASH_REMATCH[1]}"
  fi
  [ "$_nc" = 0 ] || shopt -s nocasematch
  printf -v "$1" '%s' "$_v"
}

# sc_pwd_w VAR -- `VAR="$(pwd -W 2>/dev/null || pwd)"` for the current directory: a drive mount (/c/x) is spelled C:/x
# here, and any other mount asks pwd.
sc_pwd_w() {
  case "$PWD" in
    /[A-Za-z]) local _d="${PWD:1:1}"; printf -v "$1" '%s:/' "${_d^^}" ;;
    /[A-Za-z]/*) local _d="${PWD:1:1}"; printf -v "$1" '%s:%s' "${_d^^}" "${PWD:2}" ;;
    *) printf -v "$1" '%s' "$(pwd -W 2>/dev/null || pwd)" ;;
  esac
}

# `pwd -W` gives the C:/ spelling Windows Python can open even when MSYS_NO_PATHCONV=1 stops argument conversion.
sc_dirname SC_ROOT "${BASH_SOURCE[0]}"
SC_ROOT="$(cd "$SC_ROOT/../.." && { pwd -W 2>/dev/null || pwd; })"

# A launcher runs for up to an hour, and bash reads a script INCREMENTALLY: editing the launcher file
# mid-run corrupts the live launcher at its next read (measured 2026-09-08: an edit to
# codex_proxy_sidecar.sh killed a running GPT curator's resume loop with "unexpected EOF", losing a
# resumable session). Every launcher re-execs itself from a snapshot copy before doing any work;
# SC_LAUNCHER_DIR keeps lib resolution on the real tree. This lib is sourced whole, so editing it is safe.
# sc_snapshot_sweep <dir> -- delete snapshot copies whose owning process is gone.
# Age alone is not evidence a snapshot is dead — a >24h run is still reading its own copy, and the
# owning pid is in the filename. Sweep only the ones whose process is gone: TWO batched `find`
# calls against the whole directory, never one per file. Measured 2026-09-15: 1021 accumulated
# snapshots had never been swept (Windows pid reuse makes `kill -0` false-positive "alive" for an
# arbitrary recycled number often enough that almost nothing got past the liveness check), and the
# old per-file `find "$_old" -mmin +1440` loop cost ~30s of pure subprocess-spawn overhead on
# EVERY single dispatch and --check, worse every day as the pile grew. A second, unconditional
# 10080-minute (7-day) ceiling — far beyond any real launcher run — bounds the pile even when
# `kill -0` keeps false-positiving: past that age, delete regardless of the liveness check.
sc_snapshot_sweep() {
  local snapdir="$1" _old _p _soft _hard
  _soft="$(find "$snapdir" -maxdepth 1 -type f -name '*.sh' -mmin +1440 2>/dev/null)"
  [ -n "$_soft" ] || return 0
  _hard="$(find "$snapdir" -maxdepth 1 -type f -name '*.sh' -mmin +10080 2>/dev/null)"
  while IFS= read -r _old; do
    [ -n "$_old" ] || continue
    case $'\n'"$_hard"$'\n' in
      *$'\n'"$_old"$'\n'*) rm -f "$_old" 2>/dev/null; continue ;;
    esac
    _p="${_old%.sh}"; _p="${_p##*.}"
    kill -0 "$_p" 2>/dev/null && continue
    rm -f "$_old" 2>/dev/null
  done <<< "$_soft"
}

sc_reexec_snapshot() {
  local launcher="${BASH_SOURCE[1]}" snapdir snap
  # A launcher invoked from inside another sidecar child inherits that child's machinery: its
  # SC_SNAPSHOT_OF and SIDECAR_DETACHED sit in the environment, and honoring them makes THIS launch
  # behave as if it were the outer job -- `-X` is never scanned and getopts rejects it, and
  # sc_write_record registers no durable writer because "the -X wrapper owns .out/.exit", so a
  # nested dispatch loses its record silently. Measured 2026-09-23 from a deepseek sidecar session:
  # every nested `-X` launch died `-X must be a standalone argument` (exit 2), 0 records written.
  # Only our OWN snapshot -- the copy under sidecar-snapshots/ that the detach and the re-exec both
  # run -- may honor them. SC_LAUNCHER_DIR is kept: the lib was just sourced through it, and the
  # re-exec below passes it to the snapshot so the snapshot resolves the real lib, not its own dir.
  case "$launcher" in
    *"/sidecar-snapshots/"*|*"\\sidecar-snapshots\\"*) ;;
    *) unset SC_SNAPSHOT_OF SIDECAR_DETACHED SC_INVOKED_LAUNCHER SC_DISPATCH_CHECKED ;;
  esac
  [ -n "${SC_SNAPSHOT_OF:-}" ] && return 0
  # The path the caller invoked, which a snapshot's own path no longer names: a launcher serving
  # several plans (anthropic_sidecar.sh) resolves its plan from it. It is carried like
  # SC_SNAPSHOT_OF, so only this launcher's own snapshot honors it.
  sc_abs_file SC_INVOKED_LAUNCHER "$0"

  # A check answers in seconds. The snapshot copy and the re-exec cost more than the check itself
  # and would push it past the preflight's timeout, so every launcher skips both for --check; the
  # lib decides it once rather than each launcher guarding its call.
  [ "${1:-}" = "--check" ] && return 0

  # -X: foreground->background detach (Design §1, sidecar-detach.md). Never re-entered once
  # SIDECAR_DETACHED is set — the detached job re-invokes the launcher WITHOUT -X, so it takes the
  # ordinary branch below.
  if [ -z "${SIDECAR_DETACHED:-}" ]; then
    sc_x_scan "$@"
    if [ "$SC_X_PRESENT" = 1 ]; then
      sc_detach_launch "$launcher" "$@"
      exit 0   # sc_detach_launch always exits itself; this is an unreachable safety net.
    fi
  fi

  snapdir="${TEMP:-${TMPDIR:-/tmp}}/sidecar-snapshots"
  [ -d "$snapdir" ] || mkdir -p "$snapdir" 2>/dev/null || return 0
  sc_snapshot_sweep "$snapdir"
  sc_basename snap "$launcher"
  snap="$snapdir/$snap.$$.sh"
  cp "$launcher" "$snap" 2>/dev/null || return 0   # cannot snapshot -> run live, as before
  # ${SC_LAUNCHER_DIR:-}, not "$SC_LAUNCHER_DIR": a launcher that sources this lib without first
  # setting SC_LAUNCHER_DIR (opencode_sidecar.sh, until D1) would otherwise hit "unbound
  # variable" under set -u on the very first re-exec -- measured 2026-09-14. Every launcher that
  # DOES set it (anthropic/codex_proxy/deepseek) is unaffected either way.
  SC_SNAPSHOT_OF="$launcher" SC_INVOKED_LAUNCHER="$SC_INVOKED_LAUNCHER" SC_LAUNCHER_DIR="${SC_LAUNCHER_DIR:-}" \
    SC_LAUNCHER_DIR_RUN="${SC_LAUNCHER_DIR:-}" exec bash "$snap" "$@"
}

# sc_x_takes_value <single letter> -> true if SC_OPTSTRING marks it as value-taking. A flag's own
# colon (if it has one) is always the character immediately after its own letter in the option
# string, so this substring check can never cross into a neighboring flag's colon.
sc_x_takes_value() {
  case "$SC_OPTSTRING" in *"${1}:"*) return 0 ;; *) return 1 ;; esac
}

# sc_x_scan "$@" -> sets SC_X_PRESENT (0/1) and SC_X_RECORD (the -R value, or empty). A "-X"
# token is only ever the TRIGGER when it is not itself the value a preceding value-taking option
# is about to consume (e.g. "-l -X" leaves -X as -l's label, not a detach request).
sc_x_scan() {
  SC_X_PRESENT=0
  SC_X_RECORD=""
  SC_X_PROMPT=""
  SC_X_RESUME=""
  SC_X_LABEL=""
  SC_X_WORKDIR="$(pwd)"
  local tok next_is_value=0 pending_letter="" letter
  for tok in "$@"; do
    if [ "$next_is_value" = 1 ]; then
      case "$pending_letter" in R) SC_X_RECORD="$tok" ;; f) SC_X_PROMPT="$tok" ;; r) SC_X_RESUME="$tok" ;; l) SC_X_LABEL="$tok" ;; d) SC_X_WORKDIR="$tok" ;; esac
      next_is_value=0
      continue
    fi
    if [ "$tok" = "-X" ]; then
      SC_X_PRESENT=1
      continue
    fi
    case "$tok" in
      -?)
        letter="${tok#-}"
        if sc_x_takes_value "$letter"; then
          next_is_value=1
          pending_letter="$letter"
        fi
        ;;
    esac
  done
}

# sc_detach_launch <launcher-path> <original-args...> -- called only when sc_x_scan found a
# standalone "-X". Owns every -X refusal and the whole claim/snapshot/spawn sequence; it always
# exits and never returns, matching sc_reexec_snapshot's own `exec` branch never returning.
sc_detach_launch() {
  local launcher="$1"; shift
  local record="$SC_X_RECORD"
  if [ -z "$record" ]; then
    sc_die 2 "-X needs -R"
  fi

  local out="${record}.out" err="${record}.err" exitf="${record}.exit" pidf="${record}.pid"
  local f recdir
  # A missing directory makes the noclobber claim below fail exactly like a taken path; name it.
  sc_dirname recdir "$record"
  if [ ! -d "$recdir" ]; then
    sc_die 1 "record directory does not exist: $recdir (a relative -R resolves against $PWD); create it or pass an absolute -R"
  fi
  for f in "$out" "$err" "$exitf" "$pidf"; do
    if [ -e "$f" ]; then
      sc_die 1 "record path already used; pass a new -R path ($f exists)"
    fi
  done

  # Once claimed below, the record path is this launch's: a refusal writes its .exit and finish row,
  # and a spawned job hands both to the detached run.
  SC_RECORD="$record"
  SC_LABEL="$SC_X_LABEL"
  sc_on_exit 'sc_write_durable_files "$rc"'
  sc_register_finish_row

  # Before the claim, so its .pid line names it: one id for every process of this launch.
  sc_ensure_launch_id

  # Claim the record path atomically: noclobber makes this fail if a concurrent -X launch won the
  # race between the existence check above and here, so exactly one of two simultaneous launches
  # on the same new -R path spawns.
  if ! ( set -o noclobber; sc_pid_line "$$" > "$pidf" ) 2>/dev/null; then
    SC_FINISH_HANDED_OFF=1   # the launch that won the claim owns this path's .exit and finish row
    sc_die 1 "record path already used; pass a new -R path ($pidf exists)"
  fi
  sc_claim_call
  sc_journal_started "$$"
  # After the claim, so a refusal writes only to a path this launch owns; before any spawn.
  sc_check_duplicate_launch "$SC_X_PROMPT" "$SC_X_RESUME" "$SC_X_LABEL" "$SC_X_RECORD"
  sc_dispatch_launch "$@"

  # Snapshot before any spawn -- the same "editing a running launcher corrupts it mid-read"
  # hazard sc_reexec_snapshot exists for applies here too, and a detached job can run for an hour.
  local snapdir claimcopy
  snapdir="${TEMP:-${TMPDIR:-/tmp}}/sidecar-snapshots"
  if ! mkdir -p "$snapdir" 2>/dev/null; then
    sc_die 1 "cannot snapshot; detach refused"
  fi
  sc_basename claimcopy "$launcher"
  claimcopy="$snapdir/$claimcopy.claim-$$.sh"
  if ! cp "$launcher" "$claimcopy" 2>/dev/null; then
    sc_die 1 "cannot snapshot; detach refused"
  fi

  # Strip exactly the "-X" token (per the same scan rule: a token consumed as another flag's
  # value is never touched), so the detached re-invocation can never re-trigger this branch.
  local pass_args=() tok skip_next=0 letter
  for tok in "$@"; do
    if [ "$skip_next" = 1 ]; then pass_args+=("$tok"); skip_next=0; continue; fi
    if [ "$tok" = "-X" ]; then continue; fi
    case "$tok" in
      -?) letter="${tok#-}"; sc_x_takes_value "$letter" && skip_next=1 ;;
    esac
    pass_args+=("$tok")
  done

  ( trap '' HUP
    sc_pid_line "$BASHPID" >> "$pidf"
    sc_basename renamed "$launcher"
    renamed="$snapdir/$renamed.$BASHPID.sh"
    if ! mv "$claimcopy" "$renamed" 2>>"$err"; then
      sc_journal ended "code=1"
      printf '%s\n' 1 > "${exitf}.tmp" && mv "${exitf}.tmp" "$exitf"
      echo "cannot rename detach snapshot claim" >> "$err"
      exit 0
    fi
    SIDECAR_DETACHED=1 SC_SNAPSHOT_OF="$launcher" SC_INVOKED_LAUNCHER="${SC_INVOKED_LAUNCHER:-}" \
      SC_DISPATCH_CHECKED="${SC_DISPATCH_CHECKED:-0}" SC_LAUNCHER_DIR="${SC_LAUNCHER_DIR:-}" \
      SC_LAUNCHER_DIR_RUN="${SC_LAUNCHER_DIR:-}" bash "$renamed" "${pass_args[@]}" >"$out" 2>>"$err"
    jrc=$?
    [ -f "${record}.post_check.json" ] || sc_check_completion "$record" "${SC_X_WORKDIR:-$(pwd)}"
    sc_journal ended "code=$jrc"  # the job's own end, after .out; ended precedes .exit (R1)
    printf '%s\n' "$jrc" > "${exitf}.tmp" && mv "${exitf}.tmp" "$exitf"
  # The job owns no caller descriptor: a subshell that kept fd 1 or 2 held the caller's pipe
  # open until the run ended, so `$(...)` and a harness Bash call waited out the whole run.
  ) </dev/null >/dev/null 2>>"$err" &
  disown
  local child=$!
  sc_journal_started "$child"  # the job's process, the one a reader checks for liveness
  SC_FINISH_HANDED_OFF=1   # A closed receipt pipe must not let the parent finish the live job.
  # The watcher reads the last pid= line; exiting before the job writes its own leaves the launcher's.
  local waited=0 line n
  while [ "$waited" -lt 100 ]; do
    n=0
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in *pid=*) n=$((n + 1)) ;; esac
    done 2>/dev/null < "$pidf"
    [ "$n" -ge 2 ] && break
    sleep 0.05; waited=$((waited + 1))
  done

  echo "DETACHED pid=$child"
  echo "OUT=$out"
  echo "ERR=$err"
  echo "EXIT=$exitf"
  echo "WAIT=Monitor until EXIT exists or the -P progress file goes stale; inspect the process and record before any kill"
  exit 0
}
SC_REGISTRY_CLI="$SC_ROOT/tools/model_registry.py"

# ------------------------------------------------------------------------ defaults
# Every launcher starts from the same values. A provider that needs a different default
# overrides the variable AFTER sourcing and BEFORE sc_parse_flags, so the flag still wins.
SC_MODEL="${SC_MODEL:-}"
# The paying plan and the calling session's plan, set after sourcing by a launcher that serves more
# than one plan of its route (anthropic_sidecar.sh); never inherited from the caller.
SC_PLAN=""
SC_SEAT_PLAN=""
SC_AUTHORIZED=0
SC_UNSUSPEND=0
SC_PEAK_AUTHORIZED=0   # -W: the user explicitly authorized a peak-window dispatch
SC_PRICE_WINDOW=""; SC_PRICE_MULT=""; SC_PRICE_CHANGES=""; SC_PRICE_AT_START=""; SC_PRICE_SUMMARY=""
SC_EFFORT=""
# 1: this launcher's child is the Claude client, so the one registry read adds its window contract.
SC_CLIENT_WINDOW=""
# Empty, loaded or failed: the one registry read (sc_load_facts) answers once per launcher process.
SC_FACTS_STATE=""
SC_FACTS_ERROR=""
# Empty means the caller asserted no tool change, so the kind's row in guards/tool_profiles.json
# applies (sc_resolve_tools). `-t` is a signed DELTA (`+Bash,-Grep,+mcp:godot`); an unsigned list
# refuses on every kind but `arm`, whose unsigned `-t` is its task row.
SC_TOOLS=""
# -B: the `arm` kind's task built-ins. The arm row carries no built-ins of its own
# (guards/tool_profiles.json), so its task row supplies them -- normally as the unsigned `-t`. An
# arm that also wants a DELTA (`+mcp:ai-worker`) cannot put both grammars in one CSV, and the
# resolver refuses a task-base `-t` beside a structured delta, so the base gets its own flag.
# Empty means "not asserted". Without a value and without a `-t` task row, kind `arm` refuses.
SC_BASE_BUILTINS=""
SC_MAX_TURNS=""   # empty = NO turn cap (user directive 2026-08-03: a cap discards completed
                  # work; -T wall-clock is the runaway guard). Pass -n N to cap explicitly.
SC_FORMAT="json"
SC_FORMAT_SET=""
SC_CALLER_JSON=""   # 1: the caller asked for `-o json` on a run that streams internally; sc_resume_loop converts its OUTPUT back
SC_WORKDIR="$PWD"
SC_PROMPT_FILE=""
# `timeout` really does kill the child (exit 124, `[ $rc -eq 124 ]` in every launcher), so it is
# OPT-IN and default OFF: the owner's directive is that no bound ends a paid run by itself, and a
# run silent for SC_STALL_SEC now appends the `stalled` row the session watches instead of dying.
# Pass -T <sec>, or SIDECAR_TIMEOUT=<sec>, only when the caller can name why it wants the kill.
SC_TIMEOUT="${SIDECAR_TIMEOUT-}"
SC_RECORD=""
SC_INVENTORY=""
SC_INVENTORY_STALE_SECONDS="${SIDECAR_INVENTORY_STALE_SECONDS:-604800}"
SC_INVENTORY_SWEEP_LIMIT="${SIDECAR_INVENTORY_SWEEP_LIMIT:-32}"
SC_PARENT_SESSION_ID="${CLAUDE_CODE_SESSION_ID:-}"
SC_LAUNCH_ID="${SIDECAR_LAUNCH_ID:-}"
# A seat child carries its launch's id (sc_scrub_env) and marks it SIDECAR_SEAT_LAUNCH_ID, so a launch
# nested inside that seat takes its own id; an id a fan-out assigned to this launch differs and is kept.
if [ -n "$SC_LAUNCH_ID" ] && [ "$SC_LAUNCH_ID" = "${SIDECAR_SEAT_LAUNCH_ID:-}" ]; then SC_LAUNCH_ID=""; fi
SC_DISALLOWED="Task,Agent,Workflow"
SC_PROGRESS=""
SC_SCHEMA_FILE=""
# PERSIST BY DEFAULT. This was 0, with `-s` opting in, and the opt-in is the wrong shape: losing a
# transcript costs a whole paid run, while writing one costs disk. A default nobody can forget beats
# a flag every caller must remember -- measured twice on 2026-08-20, once when a T8 cell died at
# turn 122 and once when a medium-effort GPT cell died at turn 42 (WebSocket os error 10054), both
# unrecoverable BY CONFIGURATION. The first was "fixed" by adding `-s` to one dispatcher; the
# sibling dispatcher still lacked it three hours later, which is what a per-caller fix buys you.
# `-s` remains accepted and is now a no-op, so every existing caller keeps working unchanged.
# `-N` opts out for a caller that genuinely wants no transcript on disk.
SC_PERSIST=1
SC_RESUME=""
SC_RESUMED_FROM=""
# -t pre-approves; it does not grant. Under auto, read-shaped MCP tools (ai-worker, semantic-search,
# godot, LSP) run off-list with no denial (measured 2026-09-03). Writes need the list: a write
# delegate whose Bash/Edit falls outside it hard-fails.
# Provider transports default to bypassPermissions, anthropic to auto; reference/sidecar_dispatch.md
# §Permission mode owns the reason and evidence. `-p` overrides either default.
case "${SC_TRANSPORT:-}" in
  codex|opencode|deepseek) SC_PERM_MODE="bypassPermissions" ;;
  *) SC_PERM_MODE="auto" ;;
esac
SC_LEDGER="__default__"
SC_LABEL=""
SC_SHAPE=""
SC_TIER=""   # -Q: the job's written tier; empty takes the -G kind row's tier
SC_PIN_BASIS=""
SC_ADD_DIRS=()
SC_DISCLOSURE=""
SC_CONTEXT_FILES=()
SC_PROMPT=""
SC_SHIFT=0
SC_DISPATCH_ARGS=()
SC_DISPATCH_PENDING=0

# One spend ledger across providers. A per-provider file would need a second reader in
# /orchestration_metrics, and the one that got forgotten would drop its runs silently;
# every record carries requestedModel and costBasis, so the rows stay separable.
# SIDECAR_LEDGER_PATH overrides this path here and in orchestration_metrics.py, so writer and
# delegation reader move together. Provider capacity is account-wide and uses a separate cache.
SC_LEDGER_DEFAULT="${SIDECAR_LEDGER_PATH:-$HOME/.claude/sidecar_ledger.jsonl}"

# One option string, defined once, so the -X pre-scan in sc_reexec_snapshot (which needs to know
# which single-letter flags consume the next token as their argument, e.g. "-l -X" is not a
# trigger) and sc_parse_flags's own getopts can never drift apart. Leading ':' is silent-error
# mode: an invalid or argument-missing option lands in OPTARG instead of bash printing its own
# message, which is what lets '?' distinguish a malformed "-X" cluster (OPTARG=X) from every
# other bad flag below.
SC_OPTSTRING=":m:e:t:n:o:d:f:T:R:x:P:S:sNr:p:L:l:a:G:B:AUWMD:C:Z:K:Y:Q:"

# The window the child declares (CLAUDE_CODE_MAX_CONTEXT_TOKENS): the registry's default window, or its
# max under -M, minus the output reserve (the provider enforces input + max_output <= its window). A launcher
# that passes a reserve (SC_OUTPUT_RESERVE: codex_proxy_sidecar.sh, from its transport's childOutputCap) lowers
# its child's compaction point by it; `model_registry.compaction_point` models the same subtraction.
# An unknown model prints nothing.
sc_declared_context_window() {
  local w
  sc_load_facts || return 0
  if [ -n "${SC_LONG_CONTEXT:-}" ]; then w="${SC_WINDOW_MAX:-}"; else w="${SC_WINDOW_DEFAULT:-}"; fi
  case "$w" in ''|*[!0-9]*) return 0 ;; esac
  [ "$w" -gt $(( ${SC_OUTPUT_RESERVE:-0} * 2 )) ] && w=$(( w - ${SC_OUTPUT_RESERVE:-0} ))
  printf '%s' "$w"
}

# The child's output cap (CLAUDE_CODE_MAX_OUTPUT_TOKENS): SIDECAR_MAX_OUTPUT_TOKENS when it is a positive number, else
# the launch fact `SC_MAX_OUTPUT_REGISTRY` (sc_load_facts, from `launch-fields`): the model's own maximum, bounded by a
# quarter of its window. $1, when given, is the window the launcher declares in place of the registry's, and bounds the
# registry cap at a quarter of it, as model_registry's OUTPUT_WINDOW_DIVISOR does. The client then compacts at its
# window less min(cap, 20000) less 13000 (`model_registry.client_reserve`, the one owner; `compaction_point` predicts
# it), so a cap past 20000 buys reply room, never a lower compaction point. The client's 32000 default discards a paid
# reply that outgrows it, reasoning included. An unknown model prints nothing.
# codex_proxy_sidecar.sh is the exception and does not call this: its cap also sets its output reserve, and
# its 16000 default comes from a measured compaction point.
sc_max_output() {
  if [ -n "${SIDECAR_MAX_OUTPUT_TOKENS:-}" ]; then
    case "$SIDECAR_MAX_OUTPUT_TOKENS" in
      ''|*[!0-9]*|0|00*) echo "[sidecar] SIDECAR_MAX_OUTPUT_TOKENS is not a positive number; using the registry cap" >&2 ;;
      *) printf '%s' "$SIDECAR_MAX_OUTPUT_TOKENS"; return 0 ;;
    esac
  fi
  local o
  sc_load_facts || return 0
  o="${SC_MAX_OUTPUT_REGISTRY:-}"
  case "$o" in ''|*[!0-9]*) return 0 ;; esac
  case "${1:-}" in ''|*[!0-9]*) ;; *) [ "$o" -gt $(( $1 / 4 )) ] && o=$(( $1 / 4 )) ;; esac
  printf '%s' "$o"
}

# ------------------------------------------------------------------- flag parsing
# Register as soon as -R is consumed, so a later parse refusal still terminates the watched job.
# Detached wrappers own their durable files; there must not be a second writer in the child.
sc_register_durable_files() {
  [ -n "$SC_RECORD" ] && [ -z "${SIDECAR_DETACHED:-}" ] || return 0
  sc_ensure_launch_id
  if [ "${SC_DURABLE_REGISTERED:-0}" != 1 ]; then
    SC_DURABLE_REGISTERED=1
    sc_on_exit 'sc_write_durable_files "$rc"'
  fi
  sc_pid_line "$$" > "${SC_RECORD}.pid" 2>/dev/null || :
  sc_claim_call
  sc_journal_started "$$"
}

# A record without a progress stream would run with the stall watchdog and the result grace off; `-R` watches
# `<record>.stream`, the path sidecar_fanout passes. A caller that asked for `-o json` parses one result
# object on stdout, so the child still streams and sc_resume_loop converts its OUTPUT back to that object.
# `-o text` is left for its refusal, and no `-R` stays unwatched.
sc_settle_format() {
  [ -n "$SC_RECORD" ] && [ -z "$SC_PROGRESS" ] || return 0
  case "$SC_FORMAT" in
    json) [ -z "${SC_FORMAT_SET:-}" ] || SC_CALLER_JSON=1 ;;
    stream-json) ;;
    *) return 0 ;;
  esac
  SC_PROGRESS="${SC_RECORD}.stream"; SC_FORMAT="stream-json"
}

# The json output contract is the CLI's one result object (scripts/lib/cli_envelope.py reads every shape).
# A stream with no result event is left as written: it is the evidence, and no result is invented.
sc_json_contract() {
  [ "${SC_CALLER_JSON:-}" = 1 ] || return 0
  local one
  one="$(printf '%s\n' "$OUTPUT" | python3 -c '
import json, sys
sys.path.insert(0, sys.argv[1])
import cli_envelope
row = cli_envelope.result_event(cli_envelope.events(sys.stdin.read()))
if isinstance(row, dict) and row.get("type") == "result":
    print(json.dumps(row))' "$(sc_to_native "$SC_ROOT/scripts/lib")" 2>/dev/null)"
  [ -z "$one" ] || OUTPUT="$one"
}

sc_parse_flags() {
  local opt
  sc_register_finish_row
  OPTIND=1
  while getopts "$SC_OPTSTRING" opt; do
    case "$opt" in
      m) SC_MODEL="$OPTARG" ;;
      A) SC_AUTHORIZED=1 ;;
      U) SC_UNSUSPEND=1 ;;
      W) SC_PEAK_AUTHORIZED=1 ;;
      M) SC_LONG_CONTEXT=1 ;;
      K) [ -n "$OPTARG" ] || sc_die 2 "-K needs a compact point in input tokens"
         export SIDECAR_COMPACT_AT_TOKENS="$OPTARG" ;;
      e) SC_EFFORT="$OPTARG" ;;
      t) SC_TOOLS="$OPTARG" ;;
      B) SC_BASE_BUILTINS="$OPTARG" ;;
      n) SC_MAX_TURNS="$OPTARG"
         # A cap does not bound cost, it DISCARDS work: the run stops mid-tool-use with every
         # token already spent and no deliverable. -T is the runaway guard. Warn at dispatch
         # because the failure otherwise surfaces only as a puzzling exit 1 much later.
         echo "[sidecar] WARNING: -n $OPTARG caps turns. Hitting it discards a paid, unfinished run (stopReason=tool_use, exit 1). Prefer -T for runaway protection." >&2 ;;
      o) SC_FORMAT="$OPTARG"; SC_FORMAT_SET=1 ;;
      d) SC_WORKDIR="$OPTARG" ;;
      f) SC_PROMPT_FILE="$OPTARG" ;;
      T) SC_TIMEOUT="$OPTARG" ;;
      R) SC_RECORD="$OPTARG"; sc_register_durable_files ;;
      x) SC_DISALLOWED="$OPTARG" ;;
      P) SC_PROGRESS="$OPTARG"; SC_FORMAT="stream-json" ;;
      S) SC_SCHEMA_FILE="$OPTARG" ;;
      s) SC_PERSIST=1 ;;   # retained for compatibility; persistence is now the default
      N) SC_PERSIST=0 ;;   # explicit opt-OUT of session persistence
      r) SC_RESUME="$OPTARG"; SC_RESUMED_FROM="$OPTARG"; SC_PERSIST=1 ;;   # SC_RESUME is consumed by the resume loop; the record keeps SC_RESUMED_FROM
      p) SC_PERM_MODE="$OPTARG" ;;
      L) SC_LEDGER="$OPTARG" ;;
      l) SC_LABEL="$OPTARG" ;;
      a) SC_ADD_DIRS+=(--add-dir "$OPTARG") ;;
      G) SC_SHAPE="$OPTARG" ;;
      Q) SC_TIER="$OPTARG" ;;
      Y) SC_PIN_BASIS="$OPTARG" ;;
      D) SC_DISCLOSURE="$OPTARG" ;;
      C) SC_CONTEXT_FILES+=("$OPTARG") ;;
      Z) SC_STALL_SEC="$OPTARG" ;;
      \?)
        # -X only ever reaches getopts glued into a cluster (e.g. "-AX") -- a standalone "-X" is
        # intercepted by sc_reexec_snapshot's scan before sc_parse_flags is ever called, and the
        # detached child never receives -X at all. So OPTARG=X here always means "not standalone".
        if [ "$OPTARG" = "X" ]; then
          sc_die 2 "-X must be a standalone argument"
        fi
        sc_die 2 "bad usage; see header" ;;
      :) sc_die 2 "bad usage; see header" ;;
    esac
  done
  SC_SHIFT=$((OPTIND - 1))
  sc_settle_format
  if [ -n "${SIDECAR_COMPACT_AT_TOKENS:-}" ]; then
    [[ "$SIDECAR_COMPACT_AT_TOKENS" =~ ^[1-9][0-9]{4,6}$ ]] ||
      sc_die 2 "-K / SIDECAR_COMPACT_AT_TOKENS needs an integer compact point in input tokens; the window it implies must be 100000..1000000"
    case "${SC_TRANSPORT:-}" in
      anthropic|anthropic-secondary) ;;
      *) sc_die 2 "-K / SIDECAR_COMPACT_AT_TOKENS is supported only by the Anthropic Claude-client launchers; ${SC_TRANSPORT:-unset} has no compact-point override contract" ;;
    esac
  fi
  # -G names the job's kind; the kind's row sets built-ins, MCP servers, disclosure and guard text.
  # A launch without -G refuses in sc_validate_common, not here, so a flag-only parse still answers.
  sc_apply_kind
  # The daemon driver's drift guard (sc_settings_with_bench_guard) rewrites its Workflow args; two hooks' updatedInput
  # never merge, so this marker tells hooks/workflow_provider_guard.py to inject nothing into that call.
  if sc_drift_guard_active; then
    export HARNESS_WORKFLOW_ARGS_OWNER=drift_guard
  fi
  sc_ensure_launch_id
  # A detached job's -X wrapper already checked, and this job is the one it cleared.
  [ -n "${SIDECAR_DETACHED:-}" ] || sc_check_duplicate_launch "$SC_PROMPT_FILE" "$SC_RESUME" "$SC_LABEL" "$SC_RECORD"
  SC_DISPATCH_ARGS=("$@")
  SC_DISPATCH_PENDING=1
}

sc_dispatch_launch() {
  [ "${SC_DISPATCH_CHECKED:-0}" = 1 ] && return 0
  [ -n "${SC_INVOKED_LAUNCHER:-}" ] || return 0
  local launcher_native
  sc_native launcher_native "$SC_INVOKED_LAUNCHER"
  SC_DISPATCH_DEFAULT_MODEL="$SC_MODEL" python3 "$SC_ROOT/hooks/sidecar_dispatch_context.py" \
    --launcher "$launcher_native" "$@" || { rc=$?; [ "$rc" = 1 ] && rc=2; exit "$rc"; }
  # The hook returns its --check's own refusal code, or 2 for a refusal it made itself; only its crash (python
  # exit 1) is mapped here.
  SC_DISPATCH_CHECKED=1
}

# sc_pid_line <bash pid> -> one `<UTC stamp> [launch=<id> ][winpid=<Windows pid> ]pid=<pid>` line for
# <record>.pid; tools/watch_records.py reads the launch id to find a seat that outlived its launcher.
# A reader rejects a reused pid by creation time (a process created after the stamp did not write
# it); winpid lets a Windows reader check liveness without bash. `pid=` stays last because
# sidecar_fanout._detached_pid reads the value after the last `pid=`.
sc_pid_line() {
  local win="" _w now
  if [ -r "/proc/$1/winpid" ]; then sc_slurp _w "/proc/$1/winpid"; win="winpid=$_w "; fi
  sc_utc_now now
  printf '%s %s%spid=%s\n' "$now" "${SC_LAUNCH_ID:+launch=$SC_LAUNCH_ID }" "$win" "$1"
}

sc_read_prompt() {
  if [ -n "$SC_PROMPT_FILE" ]; then
    [ -f "$SC_PROMPT_FILE" ] || sc_die 2 "prompt file not found: $SC_PROMPT_FILE"
    sc_slurp SC_PROMPT "$SC_PROMPT_FILE"
    # The key hooks/amend_delivery.py reads to deliver a parent's amendment; same text as dispatch.js.
    # Absolute: the job's cwd may be a worktree, where a relative brief path names a missing file.
    local brief_abs
    sc_abs_file brief_abs "$SC_PROMPT_FILE"
    sc_native brief_abs "$brief_abs"
    SC_PROMPT+=$'\n\n'"Amendments: the harness delivers $brief_abs.amend.md to you when your parent writes or changes it; a delivered amendment overrides the brief, and your report names what you applied."
    # The report file dispatch.js names for a native job: the record's directory is the spill dir. Absolute, because a
    # relative report path in a worktree job resolves inside the worktree, where the dispatcher never reads it.
    if [ "${SC_SHAPE:-}" = "author" ] && [ -n "${SC_RECORD:-}" ] && [ -n "${SC_LABEL:-}" ]; then
      local report_abs
      sc_abs_file report_abs "$SC_RECORD"
      sc_native report_abs "${report_abs%/*}/${SC_LABEL//[^A-Za-z0-9._-]/_}.md"
      SC_PROMPT+=$'\n\n'"Write your full report to $report_abs; that file is yours alone, and a report path the brief names elsewhere means this one."
    fi
  else
    SC_PROMPT="${*:-}"
  fi
  [ -n "$SC_PROMPT" ] || sc_die 2 "empty prompt"
}

# ------------------------------------------------------------------ shared validation
# Ordered to fail on the cheapest, most-likely-wrong input first, and to fail BEFORE any
# dispatch: an arm that runs and then discards its provenance is unscoreable.
# The enumerated flags (-p, -G, -D), shared by a dispatch and its `--check`, so a check never passes a
# value the launch refuses.
sc_validate_enums() {
  if [ -n "$SC_PERM_MODE" ]; then
    case "$SC_PERM_MODE" in
      auto|acceptEdits|dontAsk|manual|plan|bypassPermissions|default) ;;
      *) sc_die 2 "invalid permission mode '$SC_PERM_MODE' (auto|acceptEdits|dontAsk|manual|plan|bypassPermissions)" ;;
    esac
  fi
  sc_apply_kind
  if [ -n "$SC_DISCLOSURE" ]; then
    case "$SC_DISCLOSURE" in
      bare|pointer|full|none) ;;
      *) sc_die 2 "invalid disclosure tier '$SC_DISCLOSURE' (bare|pointer|full|none)" ;;
    esac
  fi
  if [ -n "${SC_TIER:-}" ]; then
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import model_registry; model_registry.canonical_tier(sys.argv[2])' \
      "$SC_ROOT/tools" "$SC_TIER" 2>/dev/null \
      || sc_die 2 "invalid tier '$SC_TIER' (a tier name from model_registry.py TIER_ORDER, or validation)"
  fi
  # -Y <pick>,<spec>: why this pin was chosen and whether the slice's test intent is clearly
  # defined (`orchestration` §5). An omitted -Y is valid -- the record then carries no pinBasis,
  # which the readouts count as unrecorded -- but a value outside the two enums is refused here,
  # before any spend, because a wrong reason recorded silently is worse than none.
  if [ -n "$SC_PIN_BASIS" ]; then
    case "$SC_PIN_BASIS" in
      cell,tight|cell,judged|room,tight|room,judged|owner,tight|owner,judged|default,tight|default,judged) ;;
      *) sc_die 2 "invalid pin basis '$SC_PIN_BASIS' (pick in cell|room|owner|default, spec in tight|judged; e.g. -Y cell,tight)" ;;
    esac
  fi
}

# The launcher's -G value is a kind in guards/tool_profiles.json whose routes include `launcher`.
# Its row sets the disclosure tier, so -D refuses; the one exception is `arm`, whose row carries none
# and whose caller states the experiment's disclosure. Idempotent: the parser and the shared enum check
# both call it.
sc_apply_kind() {
  [ -n "${SC_SHAPE:-}" ] || return 0
  [ "${SC_KIND_APPLIED:-}" = "$SC_SHAPE" ] && return 0
  local row
  row="$(python3 "$SC_ROOT/tools/tool_profiles.py" kind-row --kind="$SC_SHAPE" \
    --fields=disclosure,cacheTtl 2>&1)" || sc_die 2 "${row#tool_profiles: }"
  IFS=$'\x1f' read -r SC_KIND_DISCLOSURE SC_KIND_CACHE_TTL <<< "${row%$'\r'}"
  if [ -n "${SC_KIND_DISCLOSURE:-}" ]; then
    [ -z "$SC_DISCLOSURE" ] ||
      sc_die 2 "-D $SC_DISCLOSURE refused: disclosure follows the kind: pass -G <kind> and drop -D (only -G arm takes -D)"
    SC_DISCLOSURE="$SC_KIND_DISCLOSURE"
  else
    [ -n "$SC_DISCLOSURE" ] || sc_die 2 "-G $SC_SHAPE needs -D <bare|pointer|full|none>: its row carries no disclosure"
  fi
  SC_KIND_APPLIED="$SC_SHAPE"
}

sc_validate_common() {
  # -M opts past a long-context price step: codex rows, and any row whose registry --max window differs
  # from its default (model_registry.effective_window). Elsewhere it would change nothing, so it is refused.
  if [ -n "${SC_LONG_CONTEXT:-}" ] && [ "${SC_TRANSPORT:-}" != "codex" ]; then
    local def max
    sc_load_facts || :
    def="${SC_WINDOW_DEFAULT:-}"
    max="${SC_WINDOW_MAX:-}"
    if [ -z "$max" ] || [ "$max" = "$def" ]; then
      sc_die 2 "-M (long context) changes nothing for ${SC_MODEL:-this model} on ${SC_TRANSPORT:-unset}: it has no long-context price step (model_registry.py context-window <model> --max). Drop -M."
    fi
  fi
  # -o is a FORMAT, not a file path — the misuse every new caller makes. The payload goes to
  # stdout; capturing it is the caller's redirect. Validate the value before anything spends.
  case "$SC_FORMAT" in
    text|json|stream-json) ;;
    *) sc_die 2 "-o is the OUTPUT FORMAT (text|json|stream-json; default json), not a file path. The result payload lands in <record>.out when -R is set; do not redirect it. Got: -o $SC_FORMAT" ;;
  esac
  if [ -n "$SC_RECORD" ]; then
    if ! : >> "$SC_RECORD" 2>/dev/null; then
      sc_die 2 "run-record path not writable: $SC_RECORD"
    fi
    case "$SC_FORMAT" in
      json|stream-json) ;;
      *) sc_die 2 "-R requires -o json or stream-json (record is parsed from the result payload)" ;;
    esac
  fi
  if [ -n "$SC_SCHEMA_FILE" ] && [ ! -f "$SC_SCHEMA_FILE" ]; then
    sc_die 2 "schema file not found: $SC_SCHEMA_FILE"
  fi
  sc_validate_enums
  if [ -z "${SC_SHAPE:-}" ]; then
    local kinds_msg
    kinds_msg="$(python3 "$SC_ROOT/tools/tool_profiles.py" kind-row --kind= 2>&1)"
    sc_die 2 "-G <kind> is required: ${kinds_msg#tool_profiles: }"
  fi
  local _cf
  for _cf in ${SC_CONTEXT_FILES[@]+"${SC_CONTEXT_FILES[@]}"}; do
    [ -f "$_cf" ] || sc_die 2 "context file not found: $_cf"
  done
  sc_resolve_tools
}

# ----------------------------------------------------------------- tool profile resolution
# One resolved profile per job, before any model spend: the kind's row in
# guards/tool_profiles.json with `-t` applied, and every logical server name looked up in the
# active config. An unregistered server, an unknown kind, a removal the kind does not carry, an
# unsigned `-t` or a mixed signed/unsigned `-t` fails HERE with the resolver's own message: a strict
# config that quietly dropped a server would run the job on an inventory nobody chose. The launcher
# reads no brief.
#
# SC_RESOLVED_BUILTINS  -> `--tools` (the child's built-in availability list)
# SC_RESOLVED_TOOL_SPEC -> built-ins plus `mcp__<registered key>`, the form sc_mcp_config reads
# SC_DISALLOWED         -> gains the kind's `denyTools` (--disallowedTools)
# SC_TOOL_PROFILE       -> the record's toolProfile object (and the ledger row's)
# SC_GIT_INSTRUCTIONS   -> the profile's `gitInstructions` (`off` or `-`), read by sc_scrub_env
sc_resolve_tools() {
  local err out packed
  sc_mktemp err
  sc_on_exit "rm -f \"$err\" 2>/dev/null || :"
  # `--flag=value`, not `--flag value`: a delta starts with `-` and argparse would read it as the
  # next option.
  local base_arg=()
  [ -n "${SC_BASE_BUILTINS:-}" ] && base_arg=(--base-builtins="${SC_BASE_BUILTINS}")
  out="$(python3 "$SC_ROOT/tools/tool_profiles.py" resolve-kind \
      --kind="${SC_SHAPE:-}" --tier="${SC_TIER:-}" --tools="${SC_TOOLS:-}" --transport="${SC_TRANSPORT:-}" \
      ${base_arg[@]+"${base_arg[@]}"} \
      --config-dir="${SC_MCP_CONFIG_DIR:-${CLAUDE_CONFIG_DIR:-}}" \
      --workdir="${SC_WORKDIR:-}" --field=packed 2>"$err")" || {
    cat "$err" >&2
    sc_die 2 "[sidecar] refusing to dispatch: the tool profile is invalid (resolver text above)"
  }
  rm -f "$err" 2>/dev/null || :
  local deny=""
  IFS=$'\x1f' read -r SC_TOOL_PROFILE SC_RESOLVED_BUILTINS SC_RESOLVED_TOOL_SPEC deny SC_GIT_INSTRUCTIONS SC_MCP_CONFIG_JSON <<< "$out"
  _SC_MCP_CONFIG_JSON_SPEC="${SC_RESOLVED_TOOL_SPEC:-}"
  _SC_MCP_CONFIG_JSON_DIR="${SC_MCP_CONFIG_DIR:-${CLAUDE_CONFIG_DIR:-}}"
  _SC_MCP_CONFIG_JSON_WORKDIR="${SC_WORKDIR:-}"
  # The kind's withheld MCP tools (a read-only kind holds ai-worker minus write_doc) join the denial.
  [ -n "$deny" ] && SC_DISALLOWED="${SC_DISALLOWED:+$SC_DISALLOWED,}$deny"
  # `--allowedTools` pre-approves and never bounds, but it must still name what this child may
  # use: a delta `-t` (+mcp:godot) is not a tool list, and passing it verbatim would pre-approve
  # a tool by that literal name. SC_TOOLS stays the caller's raw input for anything else.
  SC_ALLOWED_TOOLS="$SC_RESOLVED_TOOL_SPEC"
}

sc_validate_effort() {
  [ "$SC_EFFORT" = none ] && return 0
  [ -n "$SC_EFFORT" ] || return 0
  case "$SC_EFFORT" in
    low|medium|high|xhigh|max) ;;
    *) sc_die 2 "invalid effort '$SC_EFFORT' (low|medium|high|xhigh|max)" ;;
  esac
  # A transport that declares effortValues serves only those rungs; any other request is served
  # as a different rung, so the run record would name a coordinate that never ran.
  # Fails CLOSED like sc_gate_price_window: an unreadable vocabulary is not "no restriction".
  sc_load_facts || sc_die 2 "[sidecar] cannot read effort values for $SC_MODEL: ${SC_FACTS_ERROR:-registry unreadable}"
  [ "${SC_FACTS_EFFORT:-}" = "$SC_EFFORT" ] ||
    sc_die 2 "[sidecar] cannot read effort values for $SC_MODEL: the launch's registry facts were read before its -e"
  if [ -n "${SC_EFFORT_ERROR:-}" ]; then
    sc_die 2 "[sidecar] cannot read effort values for $SC_MODEL: $SC_EFFORT_ERROR"
  fi
  case "${SC_EFFORT_VALUES_JSON:-}" in
    ""|"[]"|*"\"$SC_EFFORT\""*) ;;
    *)
      sc_die 2 "effort '$SC_EFFORT' is not served by $SC_TRANSPORT (${SC_EFFORT_LEGAL:-}); the provider would run another rung under this label" ;;
  esac
  # A rung the route serves can still be one this row's evidence marks wasteful (`effort.avoid`).
  # Only a driver-declared comparison pins it (`sidecar_fanout.py --compare` or a benchmark campaign sets
  # SC_COMPARISON); free text never does. The lookup fails closed like the vocabulary's.
  [ -n "${SC_EFFORT_AVOIDED:-}" ] || return 0
  if [ -n "${SC_COMPARISON:-}" ]; then
    echo "[sidecar] effort '$SC_EFFORT' on $SC_MODEL is a rung its row avoids; pinned inside a comparison (${SC_COMPARISON})" >&2
    return 0
  fi
  sc_die 2 "effort '$SC_EFFORT' is in $SC_MODEL's registry effort.avoid: $SC_EFFORT_AVOIDED Pin the ladder's rung."
}

# --------------------------------------------------------------- model resolution
# One registry process yields every fact a launch's gates read: the model row, the plan state, both
# context windows, the output cap, the effort vocabulary, the Anthropic client window and the calling
# session's plan. Python startup dominates on Windows. A fact whose gate can refuse on its own travels
# as a `*_ERROR` field, so the refusal still comes from that gate, at its own point in the order.
#
# Every model-registry and capacity fact read prints through its tool's `print_launch_facts`
# (`NAME='value'` lines). Sourcing runs every line the block holds, so sc_source_facts sources a block only
# when every line begins `NAME=` (one assignment per line, the printer's protocol), and reports any other
# line as malformed (rc 4; a tool's own exit codes pass through unchanged) instead of executing it.
# `--require NAME` (repeatable) names an assignment this call's consumers read: a block that exits 0 without it
# is a producer mismatch, reported through the same facts error (rc 4), never left to abort a later `set -u`
# expansion or to pick up a value the caller's environment already held.
# The tool-profile reads (`tool_profiles.py kind-row`/`resolve-kind`) are still positional and bypass this
# function. A tool that fails leaves its stderr in `${SC_FACTS_ERROR}` (CRs stripped) for the caller's own
# refusal. SC_FACTS_STATE keeps a failure sticky: the first gate that needs facts reports it.
sc_source_facts() {
  local f err rc=0 name line n=0 bad_n="" bad_line="" seen=$'\n'
  local require=()
  while [ "$#" -gt 0 ] && [ "$1" = "--require" ]; do
    [ "$#" -ge 2 ] || { SC_FACTS_ERROR="--require names no assignment"; return 4; }
    require+=("$2"); shift 2
  done
  sc_mktemp f || return 2
  sc_mktemp err || { rm -f "$f"; return 2; }
  "$@" >"$f" 2>"$err"; rc=$?
  if [ "$rc" -ne 0 ]; then
    sc_slurp --no-cr SC_FACTS_ERROR "$err"
    rm -f "$f" "$err"
    return "$rc"
  fi
  # One read of the block, in this shell: the first line that does not begin NAME=, and every name the block assigns.
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    if [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then
      seen+="${line%%=*}"$'\n'
    else
      bad_n="$n"; bad_line="$line"; break
    fi
  done < "$f"
  if [ -n "$bad_n" ]; then
    SC_FACTS_ERROR="the fact tool printed a line that does not begin NAME= (line ${bad_n}): ${bad_line}"
    rm -f "$f" "$err"
    return 4
  fi
  for name in ${require[@]+"${require[@]}"}; do
    case "$seen" in
      *$'\n'"$name"$'\n'*) ;;
      *)
        SC_FACTS_ERROR="the fact tool printed no ${name}= assignment"
        rm -f "$f" "$err"
        return 4 ;;
    esac
  done
  . "$f"
  rm -f "$f" "$err"
  return 0
}

sc_load_facts() {
  [ "${SC_FACTS_STATE:-}" = loaded ] && return 0
  [ "${SC_FACTS_STATE:-}" = failed ] && return 1
  sc_source_facts python3 "$SC_REGISTRY_CLI" launch-fields "$SC_MODEL" \
    ${SC_PLAN:+--plan "$SC_PLAN"} ${SC_EFFORT:+--effort "$SC_EFFORT"} \
    ${SC_LONG_CONTEXT:+--long} ${SC_CLIENT_WINDOW:+--client anthropic} \
    ${SC_SEAT_PLAN:+--seat "$SC_SEAT_PLAN"} || {
      SC_FACTS_STATE=failed
      return 1
    }
  SC_FACTS_STATE=loaded
  return 0
}

sc_resolve_model() {
  if ! sc_load_facts; then
    sc_die 2 \
      "[sidecar] cannot resolve -m '$SC_MODEL':" \
      "  ${SC_FACTS_ERROR:-the registry CLI printed nothing}" \
      "  registry: $SC_REGISTRY_CLI" \
      "  This is the SPENDING consumer, so it fails closed: no fallback to a" \
      "  hardcoded id, because dispatching at a tier nobody chose costs money."
  fi
}

# A launcher's --check reads the registry here, before its own route checks need a fact.
# SessionStart publishes this check line, so its roster answer must read the same field the
# dispatch gate reads.
sc_check_registry() {
  local first
  if ! sc_load_facts; then
    first="${SC_FACTS_ERROR%%$'\n'*}"
    echo "UNAVAILABLE (model registry unusable: ${first:-the registry CLI printed nothing})"
    exit 2
  fi
  if [ "$SC_TRANSPORT_STATE" = "unavailable" ]; then
    echo "UNAVAILABLE (excluded from the roster; see model_registry.py available)"
    exit 7
  fi
}

# ------------------------------------------------- gate 0: provider exhausted marker
# A usage-limit stop (sc_finish_usage_limit) writes <dir>/<transport>.json. The default dir sits under
# $HOME, not the repo, so every session, worktree and fan-out on this machine reads the same marker.
# Go included: no recorded Go error body scopes a limit to one model, so every limit marks the transport.
# sc_gate_availability runs this first, so every dispatch and every --check refuses with exit 10.
# Neither -A nor -U overrides it: -A authorizes spend past a band and -U lifts a registry suspension,
# and an exhausted allowance answers neither.
# A transport-wide marker is confirmed first (`exhausted_marker.py lift`): a reading observed after the marker's
# `writtenAt` that says the plan has room deletes it, so a manual quota reset needs no owner-side file delete.
# A member key (`sc_exhausted_marker <member>`) names one pool member of the transport: its marker lives under
# members/<transport>/ and holds the member's consecutive-failure count. A member marker never reads or writes
# the transport-wide one, so one cooled member never refuses the rest of its transport.
sc_exhausted_marker() {
  local dir="${SIDECAR_EXHAUSTED_DIR:-$HOME/.claude/sidecar-exhausted}"
  if [ -n "${1:-}" ]; then
    printf '%s/members/%s/%s.json' "$dir" "$SC_TRANSPORT" "$1"
    return 0
  fi
  printf '%s/%s.json' "$dir" "$SC_TRANSPORT"
}

sc_gate_exhausted() {
  [ -n "${SC_TRANSPORT:-}" ] || return 0
  local marker msg grc
  marker="$(sc_exhausted_marker ${1:+"$1"})"
  [ -f "$marker" ] || return 0
  # An owner's manual quota reset leaves the marker standing: a live reading taken after it decides first.
  if [ -z "${1:-}" ]; then
    python3 "$(sc_to_native "$SC_ROOT/tools/exhausted_marker.py")" lift "$SC_TRANSPORT" >/dev/null 2>&1 && return 0
  fi
  msg="$(MARKER_V="$(sc_to_native "$marker")" TRANSPORT_V="$SC_TRANSPORT" MEMBER_V="${1:-}" \
    TOOLS_V="$(sc_to_native "$SC_ROOT/tools")" python3 - <<'PY'
import json, os, sys, time
path = os.environ["MARKER_V"]
try:
    with open(path, encoding="utf-8") as fh:
        marker = json.load(fh)
    expires = float(marker["expiresAt"])
except (OSError, ValueError, KeyError, TypeError):
    marker, expires = {}, os.path.getmtime(path) + 1800   # unreadable: fail closed for the default window
if expires <= time.time():
    sys.exit(0)
transport, member = os.environ["TRANSPORT_V"], os.environ.get("MEMBER_V", "")
if not member:
    sys.path.insert(0, os.environ["TOOLS_V"])
    try:
        import exhausted_marker, provider_capacity
        if exhausted_marker.superseded(marker, provider_capacity.cached(transport)):
            os.remove(path)
            sys.exit(0)
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        pass
when = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(expires))
if member:
    basis = "the member cooldown"
elif marker.get("resetsAt"):
    basis = "the provider's reset time"
else:
    basis = "the 30-minute default; the stream named no reset time"
scope = "the %s member %s" % (transport, member) if member else "the %s provider" % transport
if marker.get("reason") == "auth":
    print("[sidecar] REFUSING: %s failed to authenticate (label %s). Its marker expires %s." % (scope, marker.get("label") or "?", when))
    print("  Route this work to another provider: python3 .claude/tools/model_registry.py available")
    print("  The owner re-logs in to this plan, then deletes %s" % path)
    sys.exit(10)
print("[sidecar] REFUSING: %s hit its usage limit. Its exhausted marker expires %s (%s)." % (scope, when, basis))
print("  Route this work to another provider: python3 .claude/tools/model_registry.py available")
print("  -A and -U do not override an exhausted provider. Owner override: delete %s" % path)
sys.exit(10)
PY
)"
  grc=$?
  [ "$grc" -eq 0 ] && return 0
  [ -n "$msg" ] || msg="[sidecar] REFUSING: exhausted marker $marker could not be evaluated (python exit $grc); route this work to another provider."
  sc_die 10 "$msg"
}

sc_mark_exhausted() {
  [ -n "${SC_TRANSPORT:-}" ] || return 0
  local marker
  marker="$(sc_exhausted_marker ${1:+"$1"})"
  mkdir -p "$(dirname "$marker")" 2>/dev/null || { echo "[sidecar] could not create $(dirname "$marker"); no exhausted marker written" >&2; return 0; }
  MARKER_V="$(sc_to_native "$marker")" TRANSPORT_V="$SC_TRANSPORT" RESET_V="${SC_USAGE_LIMIT_RESET:-}" \
    LABEL_V="${SC_LABEL:-}" SID_V="${SC_USAGE_LIMIT_SID:-}" MEMBER_V="${1:-}" HOOKS_V="$(sc_to_native "$SC_ROOT/hooks")" \
    REASON_V="${SC_EXHAUSTED_REASON:-}" \
    python3 - <<'PY' || echo "[sidecar] could not write the exhausted marker $marker" >&2
import json, os, sys, tempfile, time
sys.path.insert(0, os.environ["HOOKS_V"])
from _hook_state import replace_path
path, now = os.environ["MARKER_V"], time.time()
prior = {}
try:
    with open(path, encoding="utf-8") as fh:
        prior = json.load(fh)
        if float(prior["expiresAt"]) > now:
            raise SystemExit(0)   # the first stop's live marker stands
except (OSError, ValueError, KeyError, TypeError):
    pass
reset = os.environ.get("RESET_V", "")
reset = int(reset) if reset.isdigit() and int(reset) > now else None
data = {"schemaVersion": 1, "transport": os.environ["TRANSPORT_V"], "writtenAt": int(now),
        "expiresAt": reset or int(now + 1800), "resetsAt": reset,
        "label": os.environ.get("LABEL_V") or None, "sessionId": os.environ.get("SID_V") or None}
if os.environ.get("REASON_V"):
    data["reason"] = os.environ["REASON_V"]
member = os.environ.get("MEMBER_V", "")
if member:
    failures = prior.get("failures", 0) if isinstance(prior, dict) else 0
    data.update({"member": member, "failures": int(failures) + 1})
fd, temp_path = tempfile.mkstemp(prefix=".exhausted-", dir=os.path.dirname(path))
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    replace_path(temp_path, path)
except Exception:
    try:
        os.unlink(temp_path)
    except OSError:
        pass
    raise
PY
}

# A login that cannot authenticate fails every later job on its plan the same way; the marker moves
# them to another plan through the fan-out's exit-10 fallback.
sc_mark_auth_failure() { # <output> <rc>
  [ "${2:-0}" != 0 ] || return 0
  local _row
  if printf '%s\n' "$1" | grep -Eq '^\{"type": ?"'; then
    _row=$(printf '%s\n' "$1" | grep -E '^\{"type": ?"result"' | tail -n 1)
    printf '%s' "$_row" | grep -Eq '"result": ?"Failed to authenticate|"api_error_status": ?401' || return 0
  else
    printf '%s' "$1" | grep -Eq 'Failed to authenticate|"api_error_status": ?401' || return 0
  fi
  SC_EXHAUSTED_REASON=auth sc_mark_exhausted
}

# ------------------------------------------------------- gate 1: transport suspension
# Checked FIRST, ahead of every other gate, because it outranks them: a suspended transport
# must not be dispatched at any band or any balance. The band gate answers "is this transport
# the cheaper currency right now"; this answers "is it available at all", and a NO here makes
# the band question moot.
#
# -A does NOT override it. -A authorizes spending past a BAND floor, which is a judgement
# about relative currency cost that an agent may legitimately make. A suspension is a standing
# decision by the user about a provider, so overriding it takes its own flag (-U).
# Work already finished and paid for is not paid for again: the spend ledger is asked for a finished row under
# this launch's work key (tools/work_key.py owns the key and the message). A --check starts nothing, so it is
# not asked (it never parses launch flags, which is what sets SC_DISPATCH_PENDING). A resume continues an
# unfinished call, so it is not refused either, but it still carries the key, so the row it finishes under is
# found by a later launch of the same work. The key is exported once for sc_write_record. Class: floor (it
# protects the owner's paid quota; `orchestration` reference `integration.md` (a paid run stops only on an observed fact of waste)).
sc_gate_repay() {
  [ "${SC_DISPATCH_PENDING:-0}" = 1 ] || return 0
  local ledger="$SC_LEDGER" harness rc=0 prompt_arg=() check_arg=() text_file="" nat
  { [ -n "$ledger" ] && [ "$ledger" != "__default__" ]; } || ledger="$SC_LEDGER_DEFAULT"
  sc_harness_revision
  harness="$SC_HARNESS_REVISION"
  if [ -n "${SC_PROMPT_FILE:-}" ]; then
    sc_native nat "$SC_PROMPT_FILE"; prompt_arg=(--prompt-file "$nat")
  else
    sc_mktemp text_file
    printf '%s' "${SC_PROMPT:-}" > "$text_file"
    sc_native nat "$text_file"; prompt_arg=(--prompt-text-file "$nat")
  fi
  # The key and the re-pay read are one process: both read the same launch's identity, and a
  # resume needs the key without the check.
  if [ -n "${SC_RESUME:-}${SC_RESUMED_FROM:-}${SC_RESUME_SID:-}" ]; then
    check_arg=(--no-check)
  else
    sc_native nat "$ledger"; check_arg=(--ledger "$nat")
  fi
  SC_WORK_KEY="$(python3 "$SC_ROOT/tools/work_key.py" gate --model "$SC_MODEL" --effort "${SC_EFFORT:-}" \
    --label "${SC_LABEL:-}" --harness "$harness" "${prompt_arg[@]}" "${check_arg[@]}")" || rc=$?
  [ -z "$text_file" ] || rm -f "$text_file"
  if [ "$rc" -eq 15 ]; then
    sc_die 15 "[sidecar] REFUSED: the re-pay check found this work finished and paid, or could not read the spend ledger (line above); nothing started. Finished work repeats under its own label; an unreadable ledger is repaired first."
  fi
  if [ "$rc" -eq 2 ] || { [ "$rc" -eq 0 ] && [ -z "$SC_WORK_KEY" ]; }; then
    sc_die 2 "[sidecar] the work key could not be computed (exit $rc); nothing started"
  fi
  [ "$rc" -eq 0 ] || sc_die 2 "[sidecar] the re-pay check failed (exit $rc); nothing started"
  export SC_WORK_KEY
}

# The harness revision a launch runs under: the code HEAD sc_write_record records as harnessSession, plus the
# doctrineSha a benchmark overlay stamped when one is present.
# bench_overlay_doctrine (the bench plugin's benchmark_campaign/lib.sh) drops the .bench-doctrine-sha marker when it refreshes
# $SC_WORKDIR/.claude from BENCH_DOCTRINE_REF; absent on a root whose .claude/ is still the task tag's own
# frozen copy (BENCH_DOCTRINE_REF=none, or a non-benchmark dispatch entirely).
# sc_harness_head -> SC_HARNESS_HEAD: `rev-parse HEAD`, or unknown, read once per launcher process, since the
# re-pay key and the run record name the same revision.
sc_harness_head() {
  if [ "${SC_HARNESS_HEAD_SET:-0}" != 1 ]; then
    SC_HARNESS_HEAD="$(git -C "$SC_WORKDIR" rev-parse HEAD 2>/dev/null || echo unknown)"
    SC_HARNESS_HEAD_SET=1
  fi
}
sc_doctrine_sha() { sc_slurp "$1" "$SC_WORKDIR/.claude/.bench-doctrine-sha" || printf -v "$1" ''; }
# sc_harness_revision -> SC_HARNESS_REVISION: SC_HARNESS_HEAD plus the doctrineSha when one is stamped.
sc_harness_revision() {
  local dsha; sc_doctrine_sha dsha; sc_harness_head
  SC_HARNESS_REVISION="$SC_HARNESS_HEAD${dsha:+/$dsha}"
}

sc_gate_availability() {
  # --check never parses launch flags, so its gate call cannot re-enter the dispatch preflight.
  [ "${SC_DISPATCH_PENDING:-0}" != 1 ] || sc_dispatch_launch "${SC_DISPATCH_ARGS[@]}"
  sc_gate_repay
  sc_gate_exhausted
  [ "$SC_TRANSPORT_STATE" = "unavailable" ] || return 0
  if [ "$SC_UNSUSPEND" -eq 1 ]; then
    echo "[sidecar] -U: availability gate overridden for $SC_ALIAS ($SC_MODEL)." >&2
    return 0
  fi
  # States the exclusion and its reason. It does NOT name a replacement: which model to use
  # instead depends on the task's breadth, its complexity and the budget, none of which this
  # script knows, and a hardcoded redirect would make that call on the dispatcher's behalf.
  sc_die 7 \
    "[sidecar] $SC_ALIAS ($SC_MODEL) is UNAVAILABLE: ${SC_TRANSPORT_REASON:-no reason recorded}" \
    "  Not a band or balance refusal (5 and 6). Re-select from the available roster:" \
    "    python3 .claude/tools/model_registry.py available" \
    "  Re-enable: model_registry.py set-status $SC_TRANSPORT available   ·   override once: -U"
}

# ------------------------------------------------- benchmark-arm escape guard (settings merge)
# Every launcher passes its child settings through this: the ONE --settings value the child gets,
# because the CLI keeps only the last flag. The merge itself is scripts/lib/launch_settings.py --
# run directly so a proof reaches the decision in process; its docstring owns the plugin, brief,
# amendment and floor rules.
sc_drift_guard_active() { [ "${SC_SHAPE:-}" = "bench-score" ] && [ -n "${SC_PROMPT_FILE:-}" ]; }
sc_settings_with_bench_guard() { # <settings-json-or-empty> -> merged json on stdout ("" if nothing to pass)
  # A plugin's own values reach its rows through the environment (`{env:VAR}`, `when`), so this launcher passes none.
  python3 "$SC_ROOT/scripts/lib/launch_settings.py" "$1" "$SC_ROOT" "${SC_SHAPE:-}" "${SC_PROMPT_FILE:-}" \
    "${SC_WORKDIR:-}" "${SC_RECORD:-}" "${SC_PROGRESS:-}" \
    "${AC_AUTO_COMPACT_WINDOW:+${SC_MODEL:-}}" "${SC_RESOLVED_BUILTINS:-}"
}

# --------------------------------------------------------------- gate 2: our own band
# Band NAMES are ordered by QUOTA RISK, not by utilization: Surplus is the LOW-risk band
# ("plan quota going unused - spend it"), Ahead/Hot are HIGH-risk ones, and a band the projected
# run-out raised sits above what its burn rate alone would read. Every message prints the pressure
# NUMBER of the window whose band it printed (`quota.routingWindow`), because the name alone reads
# backwards and a pace from any other window is a different quantity.
# The seat is the calling session's PLAN (hooks/_session_transport.py --plan): a session on a second
# Anthropic login is gated on that login's band. The one facts read already carries it (SC_SEAT_PLAN),
# resolved in that process or passed through when a launcher that changes CLAUDE_CONFIG_DIR read it
# first; the spawn below is a fallback for a caller whose facts block lacked it. The read is
# `provider_capacity.py`'s: cache first, so the gates of one launch share a single usage-endpoint read per
# cache life.
# A refusal of a pay-per-token launch whose only next step is to pay or override also names the plan routes that
# serve the refused row's ladder row (the fan-out takes a plan with room before pay-per-token; a hand-picked
# launcher skips that). The refusals that call it: sc_gate_band (below floor, invalid band), sc_gate_capacity
# (insufficient balance, balance below the floor) and sc_gate_price_window (peak, in --check too). The rest are not
# in the class: an exhausted or dispatch-floor plan, an auth error and every unreadable-capacity or lookup failure
# are repaired or waited out, not paid or overridden. `model_registry.py route-hint` owns the facts and reads the
# cache only; a row with no plan route, or a registry that cannot answer, leaves the refusal as it was.
sc_route_hint() { # [<seat>] -> SC_ROUTE_HINT: the hint's lines, none when there is nothing to name
  SC_ROUTE_HINT=()
  local seat="${1:-${SC_SEAT_PLAN:-}}" out line
  [ -n "$seat" ] || seat="$(python3 "$SC_ROOT/hooks/_session_transport.py" --plan 2>/dev/null)" || return 0
  [ -n "$seat" ] || return 0
  out="$(python3 "$SC_REGISTRY_CLI" route-hint "$SC_MODEL" --from "$seat" 2>/dev/null)" || return 0
  while IFS= read -r line; do
    line="${line%$'\r'}"
    [ -z "$line" ] || SC_ROUTE_HINT+=("$line")
  done <<< "$out"
  return 0
}

sc_gate_band() {
  # A row with no floor is on a free route: nothing about the host's own plan bears on it.
  [ -n "${SC_MIN_BAND:-}" ] || return 0
  local runner="$SC_ROOT/tools/provider_capacity.py" seat="" satisfies="" rc=0 runner_rc=0 resolve_rc=0
  local status="" band="" pressure=""
  seat="${SC_SEAT_PLAN:-}"
  if [ -z "$seat" ]; then
    seat="$(python3 "$SC_ROOT/hooks/_session_transport.py" --plan 2>/dev/null)"
    resolve_rc=$?
  fi
  seat="${seat:-unknown}"
  if [ "$seat" = "unknown" ]; then
    # No seat to read is an unreadable band, not a broken reader: the reader refuses a name it does not know.
    rc=2
  else
    # One read answers the reading and the floor comparison: provider_capacity owns the schema, and
    # model_registry owns the band order, so neither reduction is restated here.
    sc_source_facts python3 "$runner" host-band "$seat" --min-band "$SC_MIN_BAND"; runner_rc=$?
    if [ "$runner_rc" -eq 3 ]; then
      # A reading the reducer cannot type is an unreadable band (the warning below), not a broken
      # runner: the runner answered, and that is the posture this gate had before the field read.
      runner_rc=0; rc=2
    elif [ "$runner_rc" -ne 0 ]; then
      rc=2
    fi
  fi
  if [ "$rc" -eq 0 ]; then
    # An empty comparison is the reducer's "no band to compare": an unreadable band.
    [ -n "$satisfies" ] || rc=2
    SC_BAND="$band"; SC_BAND_P="$pressure"
  fi

  if [ "$SC_AUTHORIZED" -eq 1 ]; then
    echo "[sidecar] -A: host-band floor bypassed for $SC_ALIAS ($SC_MODEL); seat=$seat band=${SC_BAND:-unknown} floor=$SC_MIN_BAND" >&2
    return 0
  fi
  if [ "$resolve_rc" -ne 0 ]; then
    # The seat resolver itself failed: an empty answer from a working resolver is a session with no
    # plan (warn below), but a crash is a failed check that must not disable the band floor.
    sc_die 5 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): the seat resolver failed (hooks/_session_transport.py --plan exited $resolve_rc); the host band cannot be read."
  fi
  if [ "$runner_rc" -ne 0 ]; then
    # The reader itself is broken (a crash, or a stray line in its fact block, rc 4): a failed check,
    # not an unreadable reading. -A above bypasses it as it bypasses every unread band.
    sc_die 5 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): the host capacity runner failed for $seat (exit $runner_rc)${SC_FACTS_ERROR:+: ${SC_FACTS_ERROR##*$'\n'}}."
  fi
  if [ "$rc" -ne 0 ]; then
    # An unreadable host band is unknown, never below the floor: this route launches with a warning,
    # as every route does, and a reading that states exhaustion (above) is the only band refusal.
    echo "[sidecar] host capacity for $seat is unavailable; floor $SC_MIN_BAND is uncertified, launching with an unknown band." >&2
    SC_BAND="unknown"; SC_BAND_P="?"
    return 0
  fi
  case "${satisfies:-2}" in
    0) return 0 ;;
    1) sc_route_hint "$seat"
       sc_die 5 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): host band $SC_BAND (pressure ${SC_BAND_P:-?}) for seat $seat is below floor $SC_MIN_BAND." \
         "  Surplus < On pace < Ahead < Hot; spend expiring plan quota before marginal dollars." \
         ${SC_ROUTE_HINT[@]+"${SC_ROUTE_HINT[@]}"} \
         "  Override deliberate off-quota spend with -A." ;;
    *) sc_route_hint "$seat"
       sc_die 5 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): host band '$SC_BAND' for seat $seat is invalid." \
         ${SC_ROUTE_HINT[@]+"${SC_ROUTE_HINT[@]}"} \
         "  Override deliberate off-quota spend with -A." ;;
  esac
}

# --------------------------------------------------------- unified provider capacity gate
# Every transport delegates amount evidence to tools/provider_capacity.py. Expected provider
# outcomes are normalized JSON; a nonzero exit is a runner/schema fault and refuses before launch.
sc_gate_capacity() {
  local runner="$SC_ROOT/tools/provider_capacity.py" rc=0 status="" band="" amount="" source="" detail="" unreadable=""
  if [ ! -f "$runner" ]; then
    sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): provider capacity runner is missing."
  fi
  # provider_capacity reduces its own reading to the six facts this gate decides on.
  PROVIDER_CAPACITY_TOKEN="${SC_CREDENTIAL:-}" sc_source_facts python3 "$runner" "$SC_TRANSPORT" --fields; rc=$?
  # rc 3 is the runner's own "the reducer cannot type the reading"; rc 4 is a stray line in the fact
  # block. Either is a malformed input, and this gate fails closed on both.
  if [ "$rc" -eq 3 ] || [ "$rc" -eq 4 ]; then
    sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): provider capacity output is malformed."
  fi
  if [ "$rc" -ne 0 ]; then
    sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): provider capacity runner failed (exit $rc)."
  fi
  [ -n "$status" ] || sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): provider capacity output is malformed."
  SC_PROVIDER_BAND="$band"
  case "$status" in
    dispatch-floor)
      sc_die 10 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): $detail" ;;
    exhausted)
      sc_die 10 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): $SC_TRANSPORT plan allowance is exhausted." ;;
    insufficient)
      sc_route_hint
      sc_die 6 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): $SC_TRANSPORT balance is insufficient." \
        ${SC_ROUTE_HINT[@]+"${SC_ROUTE_HINT[@]}"} ;;
    auth-error)
      sc_die 3 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): $SC_TRANSPORT authentication failed." ;;
    unsupported)
      # A transport answers `unsupported` only when the registry declares capacityUnsupported. On a
      # plan-quota transport that is an unmetered plan: an allowance no reader can measure.
      if awk -v f="${SC_MIN_BALANCE:-0}" 'BEGIN{exit !(f+0 > 0)}'; then
        sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): required provider amount is unsupported."
      fi
      if [ "$SC_COST_MODEL" = "plan-quota" ]; then
        echo "[sidecar] $SC_ALIAS capacity: unmetered plan (no quota reader); launcher eligibility remains authoritative." >&2
      elif [ "$SC_COST_MODEL" = "free" ]; then
        echo "[sidecar] $SC_ALIAS capacity: free route, no amount to read; launcher eligibility remains authoritative." >&2
      else
        echo "[sidecar] $SC_ALIAS capacity: amount unsupported, no amount floor; launcher eligibility remains authoritative." >&2
      fi
      return 0 ;;
    available) ;;
    *)
      if [ "$unreadable" = "1" ]; then
        # An unreadable meter (provider_capacity.UNREADABLE) is unknown, never an exhausted plan: the
        # last good reading placed the job where it could, and with none the launch goes ahead with a
        # warning. Every route behaves this way.
        echo "[sidecar] $SC_ALIAS capacity: ${detail:-$SC_TRANSPORT capacity is $status}; launching with a warning (an unreadable meter is not an exhausted plan)." >&2
        return 0
      fi
      sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): unknown provider capacity status '$status'." ;;
  esac

  if [ "$SC_COST_MODEL" = "plan-quota" ]; then
    # ONE plan-quota rule for every window, whatever its vendor: refuse on exhaustion (exit 10,
    # above) or on a band this launcher cannot read -- never on a per-row ceiling. The retired
    # `gate.maxProviderBand` refused every codex dispatch at band Ahead while the native Anthropic
    # route kept taking work at the same pressure. Which plan-quota window takes a job is the
    # `orchestration` section 5b comparison between the windows, not a registry constant.
    [ -n "$band" ] || {
      echo "[sidecar] $SC_ALIAS capacity: $SC_TRANSPORT quota names no routing band; launching with a warning." >&2
      return 0
    }
    return 0
  fi

  if awk -v f="${SC_MIN_BALANCE:-0}" 'BEGIN{exit !(f+0 > 0)}'; then
    [ -n "$amount" ] || {
      sc_die 8 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): provider capacity has no required balance."
    }
    if ! awk -v b="$amount" -v f="$SC_MIN_BALANCE" 'BEGIN{exit !(b+0 >= f+0)}'; then
      sc_route_hint
      sc_die 6 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): balance \$$amount is below the \$$SC_MIN_BALANCE floor." \
        ${SC_ROUTE_HINT[@]+"${SC_ROUTE_HINT[@]}"}
    fi
  fi
  return 0
}

# ---------------------------------------------------------------- gate 5: price window
# Every launcher calls this after sc_gate_capacity. The registry owns the schedule
# (transports.<t>.pricingSchedule) and the policy (gate.peakPolicy), so a future time-priced
# provider is a registry edit; on a transport with no schedule this is a no-op. It also records
# the dispatch START instant, which is the moment the run record prices at.
# Refuses a peak dispatch on a peakPolicy:refuse row unless -W. -A and -U do NOT bypass it:
# -W exists because peak pricing is the user's call, not an agent's (reference/sidecar_dispatch.md).
# SC_CHECK_MODE=1 (from sc_check_gates) prints the one-line --check answer instead.
sc_gate_price_window() {
  local window="" multiplier="" changes="" hhmm="" policy="" out_rate=""
  if ! sc_source_facts python3 "$SC_REGISTRY_CLI" price-window "$SC_MODEL" --fields; then
    sc_die 2 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): price-window lookup failed: ${SC_FACTS_ERROR:-the registry CLI printed nothing}"
  fi
  SC_PRICE_WINDOW="$window"; SC_PRICE_MULT="$multiplier"; SC_PRICE_CHANGES="$changes"
  [ -n "$SC_PRICE_WINDOW" ] ||
    sc_die 2 "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): price-window output unparsable"
  if [ -n "${SC_PRICE_AT:-}" ]; then SC_PRICE_AT_START="$SC_PRICE_AT"; else sc_utc_now SC_PRICE_AT_START; fi
  if [ "$SC_PRICE_WINDOW" = "flat" ]; then
    SC_PRICE_SUMMARY=""
    return 0
  fi
  SC_PRICE_SUMMARY="window=$SC_PRICE_WINDOW until $hhmm UTC, output \$$out_rate/1M"
  if [ "$SC_PRICE_WINDOW" = "peak" ] && [ "$policy" = "refuse" ] && [ "$SC_PEAK_AUTHORIZED" -ne 1 ]; then
    sc_route_hint
    if [ "${SC_CHECK_MODE:-0}" = 1 ]; then
      echo "UNAVAILABLE (peak pricing window until $hhmm UTC; -W only on the user's word)"
      [ "${#SC_ROUTE_HINT[@]}" -eq 0 ] || printf '%s\n' "${SC_ROUTE_HINT[@]}" >&2
      exit 11
    fi
    sc_die 11 \
      "[sidecar] REFUSING $SC_ALIAS ($SC_MODEL): peak pricing window until $hhmm UTC ($SC_PRICE_SUMMARY)." \
      ${SC_ROUTE_HINT[@]+"${SC_ROUTE_HINT[@]}"} \
      "  The registry sets gate.peakPolicy=refuse for this model. Wait for off-peak, or re-run with -W" \
      "  ONLY if the user explicitly authorized peak pricing for this dispatch. -A does not override this."
  fi
  if [ "$SC_PRICE_WINDOW" = "peak" ]; then
    echo "[sidecar] $SC_ALIAS $SC_PRICE_SUMMARY (peak rates${SC_PEAK_AUTHORIZED:+; -W given})" >&2
  else
    echo "[sidecar] $SC_ALIAS $SC_PRICE_SUMMARY" >&2
  fi
  return 0
}

# ----------------------------------------------------------------- cleanup registry
# One EXIT trap, many cleanups. A bare `trap ... EXIT` REPLACES whatever is installed, with no
# error and no warning, so a launcher that installed its own would silently disable the
# disclosure tier's scratch-dir removal -- leaking a directory per run with nothing pointing at
# the cause. Every cleanup registers here instead.
SC_CLEANUP=()
sc_run_cleanups() {
  # `local rc=$?` captures the exit status BEFORE any other command runs — `local i` alone (the
  # next line) is itself a command and overwrites $? with its own (0), which is the standard trap
  # gotcha this guards against. A registered cleanup that needs the exiting status (durable-file
  # writing, below) reads $rc, never $?.
  local rc=$? i
  # Reverse order: a later registration may depend on an earlier one's resource, so it unwinds
  # first.
  for (( i=${#SC_CLEANUP[@]}-1; i>=0; i-- )); do eval "${SC_CLEANUP[$i]}"; done
}

# ------------------------------------------------------------- durable exit/output files (E1)
# Registered once -R is parsed (sc_parse_flags, below) and only outside a detached job — the -X
# wrapper (sc_detach_launch) already owns .out/.exit there, and registering a second writer would
# race it. This is what makes a killed harness task a solved problem instead of a caller-side
# retry: the launcher process itself, on EVERY exit path including a gate refusal that never
# reaches sc_write_record, writes the last word on the run before it exits. Design:
# .claude/plans/sidecar-detach.md §1.
sc_check_completion() {
  if [ -n "${SIDECAR_CHECK_OWNER:-}" ] && [ "$SIDECAR_CHECK_OWNER" = "${SC_LAUNCH_ID:-}" ]; then return 0; fi
  [ "${SC_CHECKED_RECORD:-}" != "$1" ] || return 0
  local check_args nat_a nat_b nat_c
  sc_native nat_a "$1"; sc_native nat_b "$2"
  check_args=(--record "$nat_a" --root "$nat_b")
  [ -z "${3:-}" ] || { sc_native nat_c "$3"; check_args+=(--capture "$nat_c"); }
  python3 "$SC_ROOT/tools/sidecar_completion.py" "${check_args[@]}" >&2 || :
  SC_CHECKED_RECORD="$1"
}

# sc_journal <event> [key=value ...] -- append one row to <record>.journal.jsonl (X1 S2 D1). Every row
# carries the launch identity (D2); the caller's key=value pairs add the event's own fields. Numeric
# values become numbers. A failed append never fails the launch: the record falls back to .exit.
sc_journal() {
  [ -n "${SC_RECORD:-}" ] || return 0
  local event="$1"; shift
  local rec
  sc_native rec "$SC_RECORD" || return 0
  JOURNAL_EVENT="$event" JOURNAL_PATH="$rec.journal.jsonl" JOURNAL_LAUNCH="${SC_LAUNCH_ID:-}" \
    JOURNAL_SESSION="${SC_PARENT_SESSION_ID:-${CLAUDE_CODE_SESSION_ID:-}}" JOURNAL_LABEL="${SC_LABEL:-}" \
    JOURNAL_CALL="${SC_CALL:-}" JOURNAL_RECORD="$rec" JOURNAL_FIELDS="$(printf '%s\n' "$@")" python3 - <<'PY' 2>/dev/null || :
import json, os, time
row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "schema": 1, "event": os.environ["JOURNAL_EVENT"],
       "launchId": os.environ["JOURNAL_LAUNCH"] or None, "record": os.environ["JOURNAL_RECORD"],
       "session": os.environ["JOURNAL_SESSION"] or None, "label": os.environ["JOURNAL_LABEL"] or None,
       "call": os.environ["JOURNAL_CALL"] or None}
for line in os.environ["JOURNAL_FIELDS"].splitlines():
    key, _, value = line.partition("=")
    if key:
        row[key] = int(value) if value.isdigit() else value
with open(os.environ["JOURNAL_PATH"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(row) + "\n")
PY
}

# sc_journal_started <pid> -- the started row names the process a reader checks for liveness, with its
# Windows pid where /proc exposes one. Written at each `.pid` line that names a process.
sc_journal_started() {
  local win=""
  [ -r "/proc/$1/winpid" ] && sc_slurp win "/proc/$1/winpid"
  if [ -n "$win" ]; then sc_journal started "pid=$1" "winpid=$win"; else sc_journal started "pid=$1"; fi
}

# sc_claim_call -- a direct launch takes the call its hook intent names (X1 S1 D3): the newest unclaimed
# `<record>.launch-intent-<call>.json`, claimed by an atomic rename to `.claimed`. Sets SC_CALL; a launch
# with no intent keeps SC_CALL empty and its journal row reads call: null.
sc_claim_call() {
  [ -n "${SC_RECORD:-}" ] || return 0
  local rec found
  sc_native rec "$SC_RECORD" || return 0
  found="$(RECORD_V="$rec" python3 - <<'PY' 2>/dev/null
import glob, json, os
record = os.environ["RECORD_V"]
dated = []
for path in glob.glob(glob.escape(record) + ".launch-intent-*.json"):
    try:
        dated.append((os.path.getmtime(path), path))
    except OSError:
        continue  # another launch claimed it between the listing and the stat
for _, path in sorted(dated, reverse=True):
    try:
        os.rename(path, path + ".claimed")
    except OSError:
        continue
    try:
        with open(path + ".claimed", encoding="utf-8") as fh:
            print(json.load(fh).get("call") or "")
    except (OSError, ValueError):
        print("")
    break
PY
)" || return 0
  SC_CALL="$found"
}

sc_write_durable_files() {
  local rc="$1" exitf outf
  [ -n "$SC_RECORD" ] || return 0
  [ "$SC_FINISH_HANDED_OFF" = 1 ] && return 0
  exitf="${SC_RECORD}.exit"
  # Output must land first: publishing .exit promises that a successful .out write is readable.
  # Temp file + mv prevents partial results, and write failures keep the launcher exit status.
  if [ -n "${OUTPUT:-}" ]; then
    outf="${SC_RECORD}.out"
    if printf '%s' "$OUTPUT" > "${outf}.tmp" 2>/dev/null && mv "${outf}.tmp" "$outf" 2>/dev/null; then
      :
    else
      echo "[sidecar] could not write $outf" >&2
      rm -f "${outf}.tmp" 2>/dev/null
      return 0
    fi
  fi
  sc_check_completion "$SC_RECORD" "${SC_WORKDIR:-$(pwd)}"
  sc_journal ended "code=$rc"  # before .exit: ended is authoritative when both exist (R1)
  if printf '%s\n' "$rc" > "${exitf}.tmp" 2>/dev/null && mv "${exitf}.tmp" "$exitf" 2>/dev/null; then
    :
  else
    echo "[sidecar] could not write $exitf" >&2
    rm -f "${exitf}.tmp" 2>/dev/null
  fi
  return 0
}
# ---------------------------------------------------------------- resume (universal)
# Re-invoke a child whose run ended on a rescuable ending, keeping the turns already paid for.
# RESUME IS NOT RETRY: --resume continues the same session; a fresh dispatch re-buys it. That is
# what keeps this inside the rule against auto-retrying a billed call rather than in breach of it.
# Policy and the two endings: reference/sidecar_runs.md §Resume. Classifier:
# tools/sidecar_resume_check.py (deterministic faults are rejected there, never resumed here).
#
# The launcher owns flag assembly, so it passes its own run function in; this owns the policy.
# Usage, after `rc=$?` and BEFORE the final `printf '%s\n' "$OUTPUT"`:
#     sc_resume_loop run_claude "$SC_PROGRESS"
# Reads and rewrites OUTPUT and rc in the caller's scope; exports SC_RESUME_SID for run_claude.
# ------------------------------------------------------------------ stall watchdog
# A paid run with no work events and no CPU work in its process tree for SC_STALL_SEC seconds is
# suspected dead (an upstream that never answers, a classifier that never returns, a child wedged
# on a socket). A session dispatch appends a `stalled` journal row (idle seconds) and keeps running;
# the next work event appends `resumed`, and the session decides — inspect the progress stream and
# the process, then re-arm the watcher or stop the job through tools/reap.py. A bench arm (BENCH_ARM)
# runs unattended, so its stall ends the child tree with rc 124 and a STALLED line the grid voids as a
# resumable timeout. Duration alone never ends a run. The watch is on the
# -P progress stream (stream-json only: `-o json` emits nothing until the end, so there is nothing
# to watch and the watchdog stays off with a notice). Silence counts from the last WORK event:
# api_retry and other system lines are not progress (measured 2026-09-14: ten 429 retries kept six
# lanes "live"). -Z <sec> / SIDECAR_STALL_SEC override; 0 disables.
SC_STALL_SEC="${SIDECAR_STALL_SEC:-900}"
SC_WATCH_POLL_SEC="${SIDECAR_WATCH_POLL_SEC:-10}"
# Stream silence alone is not a stall: a child whose process tree used SC_CPU_ALIVE_SEC CPU seconds in the last
# SC_CPU_WINDOW_SEC is working (a tool running tests). An idle Claude tree with its MCP servers uses about
# 1.5 CPU s/min; a below-normal index build starved by a full test gate still used about 24. 6 s/min sits 4x from each.
SC_CPU_WINDOW_SEC="${SIDECAR_CPU_WINDOW_SEC:-60}"
SC_CPU_ALIVE_SEC="${SIDECAR_CPU_ALIVE_SEC:-6}"

# Also sets the caller's _sc_cpu_note to what this reading established: working, idle, unreadable (the read failed)
# or unmeasured (no earlier reading to compare). Only `idle` says the tree did no CPU work.
sc_tree_working() { # msys-pid -> 0 iff its process tree used SC_CPU_ALIVE_SEC CPU seconds since the last reading
  local winpid now
  sc_slurp winpid "/proc/$1/winpid" || winpid="$1"
  now="$(python3 "$SC_ROOT/tools/tree_cpu.py" "$winpid" 2>/dev/null)" || { _sc_cpu_note=unreadable; return 1; }
  local prev="${_sc_cpu:-}"
  _sc_cpu="$now"
  [ -n "$prev" ] || { _sc_cpu_note=unmeasured; return 1; }
  # A descendant that exited drops out of the sum; a falling total is a process finishing, which is work.
  if awk -v a="$prev" -v b="$now" -v t="$SC_CPU_ALIVE_SEC" 'BEGIN { exit !((b - a) >= t || b < a) }'; then
    _sc_cpu_note=working
  else
    _sc_cpu_note=idle
    return 1
  fi
}
# What the last reading says about the current silence: idle, unreadable or unmeasured. A reading taken before the
# last work event, or one that found work, says nothing about it.
sc_cpu_observed() {
  if [ "${_sc_cpu_at:-0}" -ge "${_sc_last:-0}" ] && [ "${_sc_cpu_note:-}" != working ]; then
    printf '%s' "${_sc_cpu_note:-unmeasured}"
  else
    printf 'unmeasured'
  fi
}
# Consecutive 429 api_retry lines, with no work between them, that end a run as a provider usage
# limit. 10 is the CLI's own max_retries (both 2026-09-14 streams), so a 429 the child could still
# clear inside its own retry budget is never cut short; a child retrying past it is stopped.
SC_USAGE_LIMIT_RETRIES="${SIDECAR_USAGE_LIMIT_RETRIES:-10}"
# Seconds a child may stay alive after its terminal result before the launcher ends its tree. claude -p
# keeps running after its result while a background task it started runs (a run_in_background call, or a
# foreground Bash call the CLI moved to the background at its timeout), and each task's end re-wakes it
# for another billed turn. A child with nothing pending exits within seconds of its result, so the grace
# only bounds the bookkeeping after it; the run keeps the first result's code (0 success, 1 error).
# watch_records.py and sidecar_fanout --status read a child alive well past this as lingering.
# SIDECAR_RESULT_GRACE_SEC overrides; 0 leaves the child to its own exit.
SC_RESULT_GRACE_SEC="${SIDECAR_RESULT_GRACE_SEC:-30}"
SC_USAGE_LIMITED=0
SC_USAGE_LIMIT_RESET=""
SC_USAGE_LIMIT_SID=""
SC_USAGE_MARKED=0

sc_kill_descendants() {
  # On POSIX the pipeline's run and tee children outlive a kill of their subshell parent, and the Windows tree
  # walk is absent: collect the whole tree first, then end each parent before its children, since a shell whose child
  # died first runs its next command before its own kill lands.
  local pids="" queue="$1" next p
  while [ -n "$queue" ]; do
    next=""
    for p in $queue; do
      pids="$pids $p"
      next="$next $(pgrep -P "$p" 2>/dev/null)"
    done
    queue="$(echo $next)"
  done
  for p in $pids; do kill "$p" 2>/dev/null; done
}

# Ends the verified tree under a Windows pid (hooks/_win_processes.py), never `taskkill /T`, which follows parent pids
# Windows has reused. With no list, only the root is named; sc_end_seat then ends what carries the seat tag.
sc_end_winpid_tree() {
  local p args=()
  for p in $(python3 "$SC_ROOT/hooks/_win_processes.py" "$1" | tr -d '\r'); do args+=(/PID "$p"); done
  [ "${#args[@]}" -gt 0 ] || args=(/PID "$1")
  MSYS_NO_PATHCONV=1 taskkill "${args[@]}" /F >/dev/null 2>&1
}

sc_kill_tree() {
  # $1 = the bash pid of the watched subshell; the tree walk needs its Windows pid.
  local w
  w="$(ps -W 2>/dev/null | awk -v p="$1" '$1==p{print $4}')"
  if [ -n "$w" ]; then
    sc_end_winpid_tree "$w"
  elif command -v pgrep >/dev/null 2>&1; then
    sc_kill_descendants "$1"
  fi
  kill "$1" 2>/dev/null
  # The seat and all it started carry SIDECAR_SEAT_LAUNCH_ID. One whose Windows parent exited (claude.exe once the
  # subshell that ran env is gone) is outside that tree, and lives on; its tag still names it.
  sc_end_seat
  return 0
}

# Every seat end stops what the seat left behind, a clean exit included: a tool's pool worker or loop whose parent died
# carries the seat tag and would otherwise outlive the launch while its session lives. end-seat spares a job the seat
# detached under its own job id (a bench roster, a nested launch).
sc_end_seat() {
  [ -n "${SC_LAUNCH_ID:-}" ] && python3 "$SC_ROOT/tools/reap.py" end-seat "$SC_LAUNCH_ID" >&2
  return 0
}

# sc_run_watched <run_fn> [<progress-file>] -> sets OUTPUT and rc, appends to the progress file.
sc_prepare_record() {
  [ -n "$SC_RECORD" ] || return 0
  [ "${SC_LAUNCH_PREPARED:-0}" = 1 ] && return 0
  local launch record prepared
  sc_ensure_launch_id || return 1
  sc_native record "$SC_RECORD" || return 1
  [ -n "$record" ] || return 1
  prepared="$(RECORD_V="$record" PARENT_V="$SC_PARENT_SESSION_ID" \
    LAUNCH_V="$SC_LAUNCH_ID" LABEL_V="$SC_LABEL" \
    STALE_V="$SC_INVENTORY_STALE_SECONDS" LIMIT_V="$SC_INVENTORY_SWEEP_LIMIT" python3 - <<'PY'
import json, os, pathlib, tempfile, time, uuid
record = pathlib.Path(os.environ["RECORD_V"]).absolute()
launch = os.environ["LAUNCH_V"]
if str(uuid.UUID(launch)) != launch:
    raise ValueError("invalid launch identity")
try:
    stale_seconds = max(0, int(os.environ["STALE_V"]))
    sweep_limit = max(0, int(os.environ["LIMIT_V"]))
except (KeyError, ValueError):
    stale_seconds, sweep_limit = 604800, 32
cutoff = time.time() - stale_seconds
stale = []
for pattern in ("fanout-*.inventory.json", ".sidecar-inventory-*"):
    for candidate in record.parent.glob(pattern):
        try:
            mtime = candidate.stat().st_mtime
            if mtime < cutoff:
                stale.append((mtime, candidate))
        except OSError:
            pass
for _, candidate in sorted(stale)[:sweep_limit]:
    try:
        candidate.unlink()
    except OSError:
        pass
path = record.parent / ("fanout-" + launch + ".inventory.json")
data = {"schemaVersion": 1, "fanoutId": launch,
        "parentSessionId": os.environ["PARENT_V"] or None,
        "jobs": [{"label": os.environ["LABEL_V"] or "(unlabeled)",
                  "launchId": launch, "recordPath": str(record)}]}
fd, temp_path = tempfile.mkstemp(prefix=".sidecar-inventory-", dir=record.parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
        fh.flush()
        os.fsync(fh.fileno())
    os.link(temp_path, path)
    os.unlink(temp_path)
except Exception:
    try:
        os.unlink(temp_path)
    except OSError:
        pass
    raise
print(launch + "\t" + str(path))
PY
)" || return 1
  SC_LAUNCH_ID="${prepared%%$'\t'*}"
  SC_INVENTORY="${prepared#*$'\t'}"
  SC_LAUNCH_PREPARED=1
  SC_USAGE_MARKED=0
}

sc_cleanup_published_inventory() {
  local publish_rc="$1"
  [ "$publish_rc" = 0 ] && [ -n "$SC_INVENTORY" ] && rm -f -- "$SC_INVENTORY"
  return "$publish_rc"
}

# sc_watch_step <progress-file|-> — fold the stream bytes after the caller's _sc_off through
# tools/sidecar_resume_check.py --watch ("-" reads stdin). Updates the caller's _sc_off, _sc_run and
# _sc_last (the last work event), _sc_result_at / _sc_result_err (when the first terminal result was
# seen, and its code), and SC_USAGE_LIMITED / SC_USAGE_LIMIT_RESET / SC_USAGE_LIMIT_SID.
sc_watch_step() {
  local src="$1" out o work lim reset sid ended
  [ "$src" = "-" ] || sc_native src "$src"
  out="$(python3 "$SC_ROOT/tools/sidecar_resume_check.py" --watch "$src" "${_sc_off:-0}" "${_sc_run:-0}" "${SC_USAGE_LIMIT_RETRIES:-10}" 2>/dev/null)" || return 0
  # A tab is IFS whitespace, so `read` would merge an empty field into the next; split on a non-blank byte.
  IFS=$'\x1f' read -r o work _sc_run lim reset sid ended <<< "${out//$'\t'/$'\x1f'}"
  case "$_sc_run" in ''|*[!0-9]*) _sc_run=0 ;; esac
  case "$o" in ''|*[!0-9]*) ;; *) _sc_off="$o" ;; esac
  [ "$work" = 1 ] && _sc_last=$EPOCHSECONDS
  case "$ended" in 0|1) [ -n "${_sc_result_at:-}" ] || { _sc_result_at=$EPOCHSECONDS; _sc_result_err="$ended"; } ;; esac
  [ -n "$reset" ] && SC_USAGE_LIMIT_RESET="$reset"
  [ -n "$sid" ] && SC_USAGE_LIMIT_SID="$sid"
  [ "$lim" = 1 ] && SC_USAGE_LIMITED=1
  { [ "$_sc_run" -gt 0 ] || [ "$lim" = 1 ]; } && sc_mark_usage
  return 0
}

# sc_mark_usage -- on the FIRST usage-limit retry (or terminal usage-limit result) the watch step
# sees, append one `usage-limit` journal row per launch. The session watcher (watch_records.py --wake)
# wakes on it while the run keeps retrying, so a blocked seat is known at its first 429, not its tenth.
# A 429 run that clears inside one poll (SC_WATCH_POLL_SEC) folds back to 0 and is not marked.
sc_mark_usage() {
  [ "${SC_USAGE_MARKED:-0}" = 1 ] && return 0
  SC_USAGE_MARKED=1
  [ -n "${SC_RECORD:-}" ] || return 0
  if [ -n "${SC_USAGE_LIMIT_RESET:-}" ]; then
    sc_journal usage-limit "transport=${SC_TRANSPORT:-unknown}" "retries=${_sc_run:-0}" "resetsAt=$SC_USAGE_LIMIT_RESET"
  else
    sc_journal usage-limit "transport=${SC_TRANSPORT:-unknown}" "retries=${_sc_run:-0}"
  fi
  echo "[sidecar] usage-limit retry on ${SC_TRANSPORT:-unknown}: recorded; the run keeps retrying" >&2
}

# A usage-limit stop: synthetic result event, exit 10, exhausted marker. Never resumed (sc_resume_loop).
sc_finish_usage_limit() { # [<progress-file>]
  [ "${SC_USAGE_LIMITED:-0}" = 1 ] || return 0
  local line sid_json="null"
  [ -n "${SC_USAGE_LIMIT_SID:-}" ] && sid_json="\"$SC_USAGE_LIMIT_SID\""
  line="$(printf '{"type":"result","subtype":"provider_usage_limit","is_error":true,"synthetic":true,"terminal_reason":"provider-usage-limit","session_id":%s,"resets_at":%s,"num_turns":0,"result":"PROVIDER USAGE LIMIT: the %s provider rejected this run (HTTP 429, usage limit). The launcher stopped the child and did not resume it. Salvage from the -P stream; resume deliberately with -r <session_id> after the limit resets."}' \
    "$sid_json" "${SC_USAGE_LIMIT_RESET:-null}" "${SC_TRANSPORT:-unknown}")"
  OUTPUT="${OUTPUT}"$'\n'"${line}"
  [ -n "${1:-}" ] && printf '%s\n' "$line" >> "$1"
  rc=10
  SC_FINISH_REASON="[sidecar] PROVIDER USAGE LIMIT: ${SC_TRANSPORT:-unknown} rejected the run; stopped with exit 10, not resumed. Launches on this provider are refused until $(sc_exhausted_marker) expires."
  printf '%s\n' "$SC_FINISH_REASON" >&2
  sc_mark_exhausted
}

# ------------------------------------------------------- launch memory admission (A5)
# Foreground checks once and refuses at once (exit 12). Detached jobs wait through launch_memory.py,
# recording one `waiting-memory` journal row for the session watcher and fan-out status.
# -T / SIDECAR_TIMEOUT bounds that admission wait when supplied; expiry is exit 12, with no child run.
# Once per launch: codex calls this before its proxy, so sc_run_watched and resumes do not recheck.
# The brief file and shape pick the job's floors (launch_memory.py); an inline prompt is heavy.
# Unreadable samples warn and launch; broken overrides exit 2. `--check` never reaches here.
sc_check_launch_memory() {
  [ "${SC_MEMORY_CHECKED:-0}" = 1 ] && return 0
  SC_MEMORY_CHECKED=1
  local said mem_rc class_args=()
  if [ -n "${SC_PROMPT_FILE:-}" ]; then local brief_native; sc_native brief_native "$SC_PROMPT_FILE"; class_args=(--brief "$brief_native" --shape "${SC_SHAPE:-}"); fi
  # A resolved profile with no shell built-in takes the light floor (launch_memory.py classify_job).
  [ -z "${SC_TOOL_PROFILE:-}" ] || class_args+=(--builtins "${SC_RESOLVED_BUILTINS:-}")
  if [ -n "${SIDECAR_DETACHED:-}" ]; then
    local lastf line _sc_mem_row=0
    sc_mktemp lastf  # the latest reading, for the refusal text only; the journal row is the published state
    local memory_cmd=(python3 "$SC_ROOT/tools/launch_memory.py" wait --label "${SC_LABEL:-sidecar}" "${class_args[@]}")
    [ -z "${SC_TIMEOUT:-}" ] || memory_cmd=(timeout "$SC_TIMEOUT" "${memory_cmd[@]}")
    "${memory_cmd[@]}" 2>&1 | while IFS= read -r line; do
      printf '%s\n' "$line" >&2
      case "$line" in
        "WAIT memory headroom"*|"STILL WAITING"*)
          printf '%s\n' "$line" > "$lastf"
          if [ "$_sc_mem_row" = 0 ]; then sc_journal waiting-memory "message=$line"; _sc_mem_row=1; fi ;;
      esac
    done
    mem_rc=${PIPESTATUS[0]}
    sc_slurp said "$lastf" || said=""
    rm -f "$lastf"
    [ -z "$said" ] || SC_ADMIT_WAITED=1
    case $mem_rc in
      0) return 0 ;;
      124) sc_die 12 "REFUSED memory headroom for ${SC_LABEL:-sidecar}: wait bound ${SC_TIMEOUT}s reached; ${said:-no reading emitted}" ;;
      *) sc_die 2 "[sidecar] memory wait failed (exit $mem_rc; its error above)" ;;
    esac
  fi
  said="$(python3 "$SC_ROOT/tools/launch_memory.py" check --label "${SC_LABEL:-sidecar}" "${class_args[@]}" 2>&1)"
  mem_rc=$?
  [ -z "$said" ] || printf '%s\n' "$said" >&2
  case $mem_rc in
    0) return 0 ;;
    3) rc=12; sc_finish_reason_from "$said"; exit 12 ;;
    *) rc=2; sc_finish_reason_from "$said"; exit 2 ;;
  esac
}

# ------------------------------------------------------- launch quota-window fit
# Whether a job's plan windows hold its expected drain is tools/quota_fit.py's test. A caller that says it can wait (SIDECAR_CAN_WAIT=1 from an
# unattended script such as the bench grid) sleeps toward the binding window's reset, re-asking every
# SC_FIT_RECHECK_S since running jobs end, and records one `waiting-quota` journal row. Every other launch,
# a session's detached dispatch included, prints the forecast and runs: a forecast is an estimate, a session job
# cut by a limit resumes from its record, and the observed-capacity gate still stops a spent plan. A waiting caller whose
# job no window holds before a long reset, or whose -T / SIDECAR_TIMEOUT bound passes, exits 10, nothing started.
# A fit the check cannot read decides nothing: the observed-capacity gate (sc_gate_capacity) still runs.
SC_FIT_RECHECK_S="${SC_FIT_RECHECK_S:-300}"  # a running job's end frees room well inside one window
sc_check_quota_fit() {
  [ "${SC_FIT_CHECKED:-0}" = 1 ] && return 0
  SC_FIT_CHECKED=1
  [ -n "${SC_MODEL:-}" ] || return 0
  # The asking launcher is excluded by its -R record's file name: a process table shows the path in whichever
  # form (Git Bash or Windows) the launch was given, and the name is the same in both.
  local said fit_rc wait nap started _sc_fit_row=0 self="${SC_RECORD:-${SC_LABEL:-}}"
  self="${self##*/}"; self="${self##*\\}"
  local can_wait=0
  [ "${SIDECAR_CAN_WAIT:-0}" = 1 ] && can_wait=1
  started=$EPOCHSECONDS
  while :; do
    said="$(python3 "$SC_ROOT/tools/quota_fit.py" "$SC_MODEL" "${SC_EFFORT:--}" "${SC_SHAPE:--}" \
      ${SC_TRANSPORT:+--plan "$SC_TRANSPORT"} ${self:+--exclude "$self"} 2>/dev/null)"
    fit_rc=$?
    case $fit_rc in 10|4) ;; *) return 0 ;; esac
    if [ "$can_wait" = 0 ]; then
      printf '[sidecar] WARN quota window: %s; running anyway (a detached launch would wait)\n' \
        "$([ $fit_rc -eq 10 ] && printf '%s' "${said#* }" || printf '%s' "$said")" >&2
      return 0
    fi
    [ $fit_rc -eq 4 ] && sc_die 10 "[sidecar] REFUSING $SC_MODEL: $said"
    wait="${said%% *}"
    printf 'WAIT quota window: %s, resets in %ss\n' "${said#* }" "$wait" >&2
    if [ "$_sc_fit_row" = 0 ]; then sc_journal waiting-quota "message=${said#* }"; _sc_fit_row=1; SC_ADMIT_WAITED=1; fi
    if [ -n "${SC_TIMEOUT:-}" ] && [ $(( EPOCHSECONDS - started + 1 )) -gt "$SC_TIMEOUT" ]; then
      sc_die 10 "[sidecar] REFUSING $SC_MODEL: wait bound ${SC_TIMEOUT}s reached; ${said#* }"
    fi
    nap=$(( wait + 60 < SC_FIT_RECHECK_S ? wait + 60 : SC_FIT_RECHECK_S ))
    sleep "$nap"
  done
}

# Once per launch, before any process starts: memory admission, then the quota-window fit. A launch that waited
# journals `started` again once admitted, which ends its wait row's run for status and the watcher.
sc_admit_launch() {
  sc_check_launch_memory
  sc_check_quota_fit
  if [ "${SC_ADMIT_WAITED:-0}" = 1 ]; then sc_journal_started "$$"; fi
}

# ------------------------------------------------------- duplicate launch guard
# Before any process starts, `tools/reap.py live-launch` scans for a live launcher or seat child
# already running this job (this -f prompt file under the same -l label or -R record; a launch with
# neither is keyed by the prompt alone) or resuming this -r session and prints each PID, launch id and
# age with the reap command that stops it; the launch then exits 13. No flag overrides it: stop the
# old run first. Jobs that share a brief under their own label and record (an A/B's arms, a fan-out's
# jobs) are different jobs. An unreadable process table warns and launches; any other check failure exits 13.
sc_check_duplicate_launch() { # <prompt-file> <resume-sid> [label] [record]
  local prompt="$1" resume="$2" label="${3:-}" record="${4:-}" native="" nrecord="" self="" dup_rc said
  [ -n "$prompt" ] || [ -n "$resume" ] || return 0
  if [ -n "$prompt" ]; then
    sc_abs_file native "$prompt"
    sc_native native "$native"
  fi
  if [ -n "$record" ]; then
    sc_abs_file nrecord "$record"
    sc_native nrecord "$nrecord"
  fi
  [ -r "/proc/$$/winpid" ] && sc_slurp self "/proc/$$/winpid"
  said="$(python3 "$SC_ROOT/tools/reap.py" live-launch ${native:+--prompt "$native"} ${resume:+--resume "$resume"} \
    ${label:+--label "$label"} ${nrecord:+--record "$nrecord"} \
    ${self:+--self "$self"} ${SC_LAUNCH_ID:+--launch "$SC_LAUNCH_ID"} \
    ${SIDECAR_FANOUT_ID:+--fanout "$SIDECAR_FANOUT_ID"} 2>&1)"
  dup_rc=$?
  [ -z "$said" ] || printf '%s\n' "$said" >&2
  case "$dup_rc" in
    0|4) return 0 ;;
    3) rc=13; sc_finish_reason_from "$said"; exit 13 ;;
    *) rc=13; sc_die 13 "[sidecar] REFUSED: the duplicate-launch check failed (exit $dup_rc, its error above); nothing started" ;;
  esac
}

# sc_child_rc <status> -> 0, 1 or 124. A child CLI's status is not this contract's namespace; the
# launcher names a failure with its own code and its own reason line. 124 is the launcher's own
# verdict, not the child's: `timeout` returns it for the -T / SIDECAR_TIMEOUT kill, and every
# launcher answers it with its timed-out line, so it passes through.
sc_child_rc() {
  case "$1" in 0|1|124) printf '%s' "$1" ;; *) printf '1' ;; esac
}

# sc_poll_wait <pid> — return when the pid exits or SC_WATCH_POLL_SEC passes, whichever is first: a job that
# ends in a second is not held for a whole poll.
sc_poll_wait() {
  local nap
  sleep "${SC_WATCH_POLL_SEC:-10}" & nap=$!
  wait -n "$1" "$nap" 2>/dev/null
  kill "$nap" 2>/dev/null
  wait "$nap" 2>/dev/null
  return 0
}

sc_run_watched() {
  sc_admit_launch
  sc_prepare_record || { OUTPUT=""; rc=2; return 2; }
  SC_RUN_STARTED=1
  [ "${SC_END_SEAT_ARMED:-0}" = 1 ] || { SC_END_SEAT_ARMED=1; sc_on_exit 'sc_end_seat'; }
  local run_fn="$1" progress="${2:-}" tmp w now idle line _sc_off=0 _sc_run=0 _sc_last
  local _sc_result_at="" _sc_result_err="" _sc_ended=0
  case "${SC_STALL_SEC:-0}" in
    ''|*[!0-9]*) sc_die 2 "[sidecar] -Z/SIDECAR_STALL_SEC='${SC_STALL_SEC:-}' is not a whole number of seconds; refusing rather than running unwatched" ;;
  esac
  case "${SC_RESULT_GRACE_SEC:-0}" in
    ''|*[!0-9]*) sc_die 2 "[sidecar] SIDECAR_RESULT_GRACE_SEC='${SC_RESULT_GRACE_SEC:-}' is not a whole number of seconds" ;;
  esac
  if [ -z "$progress" ] || [ "$SC_FORMAT" != "stream-json" ]; then
    [ "${SC_STALL_SEC:-0}" -gt 0 ] && [ -z "$progress" ] && \
      echo "[sidecar] no -P progress stream: the stall watchdog is OFF for this run (nothing to watch)" >&2
    if [ -n "$progress" ]; then OUTPUT="$("$run_fn" | tee -a "$progress")"; else OUTPUT="$("$run_fn")"; fi
    rc="$(sc_child_rc "$?")"
    SC_RUN_FINISHED=1
    sc_watch_step - <<< "$OUTPUT"
    sc_finish_usage_limit "$progress"
    return 0
  fi
  sc_mktemp tmp
  _sc_last=$EPOCHSECONDS
  local _sc_cpu="" _sc_cpu_note="" _sc_cpu_at="$_sc_last" _sc_stalled=0 _sc_stall_row=0 _sc_final_watch=0 _sc_gone
  # Watch only this run's bytes: a resumed run appends to the previous segment's -P file.
  _sc_off=$(stat -c %s "$progress" 2>/dev/null || echo 0)
  ( "$run_fn" | tee -a "$progress" > "$tmp" ) &
  w=$!
  # The baseline reading is taken now, so the first CPU window already measures work: on a loaded host a reading
  # costs seconds, and a first reading that only set the baseline let a short stall window lapse before any check.
  sc_tree_working "$w" || :
  while kill -0 "$w" 2>/dev/null; do
    sc_poll_wait "$w"
    _sc_gone=0; kill -0 "$w" 2>/dev/null || _sc_gone=1
    sc_watch_step "$progress"
    if [ "$SC_USAGE_LIMITED" = 1 ]; then
      echo "[sidecar] usage-limit rejection in the -P stream — killing the child tree" >&2
      sc_kill_tree "$w"
      break
    fi
    # A child that already ended has no silence to judge: when the poll saw it gone, this watch read its last bytes
    # and no CPU reading or stalled row follows; one that ends during the watch also ends the loop without a row.
    if [ "$_sc_gone" = 1 ]; then _sc_final_watch=1; break; fi
    kill -0 "$w" 2>/dev/null || break
    now=$EPOCHSECONDS
    # A stream-silent child whose process tree burns CPU (a long test run inside a tool) is working.
    if [ $((now - _sc_last)) -ge "${SC_WATCH_POLL_SEC:-10}" ] && [ $((now - _sc_cpu_at)) -ge "$SC_CPU_WINDOW_SEC" ]; then
      sc_tree_working "$w" && _sc_last=$now
      _sc_cpu_at=$now
    fi
    # The CPU reading is slow enough for the child to end inside it; a gone tree is no stall.
    kill -0 "$w" 2>/dev/null || break
    idle=$((now - _sc_last))
    if [ -n "$_sc_result_at" ] && [ "${SC_RESULT_GRACE_SEC:-0}" -gt 0 ] \
        && [ $((now - _sc_result_at)) -ge "$SC_RESULT_GRACE_SEC" ] && kill -0 "$w" 2>/dev/null; then
      echo "[sidecar] the child wrote its terminal result $((now - _sc_result_at))s ago and is still running (a background task would re-wake it for another billed turn): ending the child tree" >&2
      sc_kill_tree "$w"
      _sc_ended=1
      break
    fi
    if [ -n "${BENCH_ARM:-}" ] && [ "${SC_STALL_SEC:-0}" -gt 0 ] && [ "$idle" -ge "$SC_STALL_SEC" ]; then
      # A bench arm runs unattended: no session reads a marker, so a stall ends the cell as a resumable void.
      local cause
      case "$(sc_cpu_observed)" in
        idle) cause="no work events and no CPU work for ${idle}s" ;;
        unreadable) cause="no work events for ${idle}s (the process tree's CPU could not be read)" ;;
        *) cause="no work events for ${idle}s (the process tree's CPU was not measured in that time)" ;;
      esac
      echo "[sidecar] STALLED: the sidecar watchdog saw $cause; ending the child tree" >&2
      sc_kill_tree "$w"
      _sc_stalled=1
      break
    fi
    if [ -n "$SC_RECORD" ] && [ "${SC_STALL_SEC:-0}" -gt 0 ]; then
      if [ "$idle" -ge "$SC_STALL_SEC" ]; then
        if [ "$_sc_stall_row" = 0 ]; then sc_journal stalled "idle=$idle" "cpu=$(sc_cpu_observed)"; _sc_stall_row=1; fi
      elif [ "$_sc_stall_row" = 1 ]; then
        sc_journal resumed "idle=$idle"
        _sc_stall_row=0
      fi
    fi
  done
  wait "$w" 2>/dev/null; rc="$(sc_child_rc "$?")"
  [ "$_sc_ended" = 1 ] && rc="$_sc_result_err"
  [ "$_sc_stalled" = 1 ] && rc=124
  SC_RUN_FINISHED=1
  # The child tree is gone. The reads below hold the child's whole output and take minutes on a long run, so the readers
  # (watch_records.result_lingering) learn here that a launcher alive past a result is finishing, not a child outliving it.
  sc_journal child-ended "code=$rc"
  sc_slurp OUTPUT "$tmp"; rm -f "$tmp"
  # The child can exit on its terminal usage-limit result between two polls. A watch taken after it was already
  # gone read every byte, so the extra read runs only when the child may have ended after the last watch.
  [ "$SC_USAGE_LIMITED" = 1 ] || [ "$_sc_final_watch" = 1 ] || sc_watch_step "$progress"
  sc_finish_usage_limit "$progress"
  return 0
}

sc_resume_loop() {
  _sc_resume_loop "$@"
  sc_json_contract
}

_sc_resume_loop() {
  local run_fn="$1" progress="${2:-}" det n=0 max="${SC_COMPACT_RESUMES:-3}" _r sid reason
  det="$SC_ROOT/tools/sidecar_resume_check.py"
  [ "${SC_USAGE_LIMITED:-0}" = 1 ] && return 0
  # stream-json only: `-o json` emits no compact_boundary and no per-event stream, so neither
  # ending is detectable. Say so once rather than failing silently.
  if [ "$SC_FORMAT" != "stream-json" ]; then
    echo "[sidecar] -o $SC_FORMAT: resume is unavailable (needs stream-json; -P sets it). A run that compacts or hits a transient upstream fault will end there and the record will store that ending as the deliverable." >&2
    return 0
  fi
  [ -f "$det" ] || { echo "[sidecar] resume classifier missing: $det — resume disabled this run" >&2; return 0; }

  [ "${SC_USAGE_LIMITED:-0}" = 1 ] && return 0
  while [ "$n" -lt "$max" ]; do
    _r="$(printf '%s\n' "$OUTPUT" | python3 "$det" 2>/dev/null)"
    [ -n "$_r" ] || return 0
    sid="${_r%%$'\t'*}"; reason="${_r#*$'\t'}"
    n=$((n + 1))
    # A caller-supplied -r already pushed its own --resume; drop it so the detected sid is the only one.
    if [ -n "${SC_RESUME:-}" ]; then
      local _keep=() _a
      for _a in ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}; do
        [ "$_a" = '--resume' ] || [ "$_a" = "$SC_RESUME" ] || _keep+=("$_a")
      done
      EXTRA_ARGS=(${_keep[@]+"${_keep[@]}"}); SC_RESUME=''
    fi
    echo "[sidecar] run ended on a $reason ending; resuming session $sid with the brief ($n/$max)" >&2
    SC_RESUME_SID="$sid"; export SC_RESUME_SID
    sc_run_watched "$run_fn" "$progress"
    [ "${SC_USAGE_LIMITED:-0}" = 1 ] && return 0
    # One boundary recovery is legitimate. Another summary-only ending without a new tool call
    # adds no work; don't spend the remaining budget answering continuation summaries again.
    _r="$(printf '%s\n' "$OUTPUT" | python3 "$det" 2>/dev/null)"
    if [ "${_r#*$'\t'}" = compaction ] && \
        [ "$(printf '%s\n' "$OUTPUT" | python3 "$det" --work 2>/dev/null)" = 0 ]; then
      SC_FINISH_REASON="[sidecar] NO PROGRESS after resume $n: another compaction summary with no new tool work; stopped recovery, NOT the deliverable. Inspect the session and reduce the read footprint before deliberate recovery."
      echo "$SC_FINISH_REASON" >&2
      [ "${rc:-0}" -ne 0 ] || rc=1
      return 0
    fi
  done

  # Budget spent and STILL rescuable. Without this line a run that burned its resumes records
  # exactly like one that finished, which is the failure this whole path exists to prevent.
  _r="$(printf '%s\n' "$OUTPUT" | python3 "$det" 2>/dev/null)"
  if [ -n "$_r" ]; then
    reason="${_r#*$'\t'}"
    echo "[sidecar] RESUME BUDGET EXHAUSTED after $n resumes: the run STILL ended on a $reason ending, so the result below is that ending, NOT the deliverable. Raise SC_COMPACT_RESUMES, or shrink the read footprint (-D pointer, bounded Reads)." >&2
  fi
  return 0
}

sc_on_exit() {
  SC_CLEANUP+=("$1")
  trap sc_run_cleanups EXIT
}

# ------------------------------------------------------------------ finish row
# Every launch that ends leaves one spend-ledger row, so no tracker shows it running forever. A run
# whose record publishes keeps that row. Any other exit, once a label or -R is parsed, writes
# {timestamp, parentSessionId, label, transport, exitCode, outcome, reason}: `ended-before-result`
# for a refusal or failure, with `reason` the line the launcher printed, and `finished-without-record`
# for a run without -R that finished. Readers: hooks/dispatch_table.py, tools/watch_records.py,
# tools/orchestration_metrics.py. A launch that ended before its provider run started spent nothing, so its
# row carries `costUSD: 0`: a credit plan's balance reads every row after its anchor, and an unpriced one
# refuses every later launch on that plan.
SC_FINISH_REASON=""
SC_FINISH_HANDED_OFF=0
SC_FINISH_REGISTERED=0
SC_RECORD_PUBLISHED=0
SC_RUN_FINISHED=0
SC_RUN_STARTED=0

# sc_die <exit code> <line> [<line>...] -- print the lines on stderr, keep the first as the finish
# row's reason, exit.
sc_die() {
  local code="$1"; shift
  printf '%s\n' "$@" >&2
  sc_finish_reason_from "$1"
  exit "$code"
}

sc_finish_reason_from() { # <text> -> SC_FINISH_REASON = its first non-blank line
  local line
  while IFS= read -r line; do
    case "$line" in *[![:space:]]*) SC_FINISH_REASON="$line"; return 0 ;; esac
  done <<< "${1:-}"
}

sc_register_finish_row() {
  [ "$SC_FINISH_REGISTERED" = 1 ] && return 0
  SC_FINISH_REGISTERED=1
  sc_on_exit 'sc_write_finish_row "$rc"'
}

sc_write_finish_row() {
  local rc="$1" ledger outcome reason=""
  [ "$SC_FINISH_HANDED_OFF" = 1 ] && return 0
  [ "$SC_RECORD_PUBLISHED" = 1 ] && return 0
  [ -n "$SC_LABEL" ] || [ -n "$SC_RECORD" ] || return 0
  ledger="$SC_LEDGER"
  [ "$ledger" = "__default__" ] && ledger="$SC_LEDGER_DEFAULT"
  [ -n "$ledger" ] || return 0
  if [ "$SC_RUN_FINISHED" = 1 ] && [ -z "$SC_RECORD" ] && [ -z "$SC_FINISH_REASON" ]; then
    outcome="finished-without-record"
  else
    outcome="ended-before-result"
    reason="$SC_FINISH_REASON"
    if [ -z "$reason" ] && [ "$SC_RUN_FINISHED" = 1 ]; then
      reason="the run ended (exit $rc) but its record did not publish"
    elif [ -z "$reason" ]; then
      reason="the launcher exited $rc before a result"
    fi
  fi
  local ledger_native; sc_native ledger_native "$ledger"
  LEDGER_V="$ledger_native" TOOLS_V="$SC_ROOT/tools" RC_V="$rc" OUTCOME_V="$outcome" REASON_V="$reason" \
    PARENT_V="$SC_PARENT_SESSION_ID" LABEL_V="$SC_LABEL" TRANSPORT_V="${SC_TRANSPORT:-}" STARTED_V="$SC_RUN_STARTED" \
    python3 - <<'PY' 2>/dev/null || :
import json, os, sys
from datetime import datetime, timezone
sys.path.insert(0, os.environ["TOOLS_V"])
import spend_ledger
row = {"timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
       "parentSessionId": os.environ.get("PARENT_V") or None, "label": os.environ.get("LABEL_V") or None,
       "transport": os.environ.get("TRANSPORT_V") or None, "exitCode": int(os.environ["RC_V"]),
       "outcome": os.environ["OUTCOME_V"]}
if os.environ.get("REASON_V"):
    row["reason"] = os.environ["REASON_V"]
if os.environ.get("STARTED_V") != "1":
    row["costUSD"] = 0
spend_ledger.append(os.environ["LEDGER_V"], row)
PY
}

# ------------------------------------------------------------------- disclosure tier
# Constructive disclosure: the child runs isolated and the tier appends exactly what it
# names. `full` = in-repo, no DISCLOSURE appends; `bare`/`pointer` = scratch run-cwd; `none` = scratch run-cwd and
# the -C files alone (a reader of a text probe, which gets its brief and its named inputs and nothing the harness
# adds). Which kind runs which tier is the kind table's (guards/tool_profiles.json `kinds`), with the repo grant
# unchanged so the child keeps Read access either way. One append rides every tier but `none`
# and every model: the autonomy rail below. It is transport, not disclosure — a sidecar child
# has no human on the other end, and a `-D full` child in a sealed arm root reads that root's
# frozen hooks, so no guard file in this repo can reach it. A `none` reader is the measurement itself: its
# final message is the answer, and a question in it is an answer.
# Every part is appended into ONE temp file passed once (the CLI keeps only the last
# --append-system-prompt-file); its path is absolute because the child resolves it against its
# own cwd, not this script's.
sc_build_disclosure() {
  SC_RUN_CWD="$SC_WORKDIR"
  SC_APPEND_ARGS=()
  SC_APPEND_FILE=""   # the append file this build writes; the record counts its characters
  # Autonomy rail (user ruling 2026-09-04): three GPT benchmark cells ended on "which should I
  # lock, A or B?" / "please choose: fix, commit or abort" after 47–99 turns and were scored as
  # delivered-nothing. Any model that halts on a question gets the same text; it names the
  # consequence rather than forbidding the behaviour.
  local auto_tmp auto_arg auto_text=""
  sc_mktemp auto_tmp
  if [ "$SC_DISCLOSURE" != none ]; then
    IFS= read -r -d '' auto_text <<'SC_AUTONOMY' || :
[sidecar] You run UNATTENDED. No human reads anything you write until you exit, so a question in your final message is answered by nobody and the run is recorded as having delivered nothing. Never end on a question or a request for direction. When a choice is yours to make, make it, state it in the deliverable as an assumption, and finish. When a gate, a failing suite or a missing input blocks a step, record the blocker in the deliverable and still return everything the brief asked for. Run every command whose result you need in the foreground and wait for it. This overrides any run_in_background default your instructions carry: nothing wakes you after your turn ends, so a background job you start dies with your turn. A run that outlasts the foreground Bash cap starts in the background and is waited on in foreground calls, as guards/common.md says.
SC_AUTONOMY
    printf '%s' "$auto_text" > "$auto_tmp"
  fi
  sc_on_exit "rm -f \"$auto_tmp\" 2>/dev/null || :"
  # The CLI keeps only the last --append-system-prompt-file, so every part below goes into this one file, passed once.
  _sc_append_part() { printf '\n' >> "$auto_tmp"; sc_cat "$1" >> "$auto_tmp"; }
  # A hookless seat (a vendor CLI: SC_HOOKLESS=1) gets the guards at full too, since no SessionStart hook injects them.
  local guard_tier="$SC_DISCLOSURE"
  [ "${SC_HOOKLESS:-}" != 1 ] || [ "$guard_tier" != full ] || guard_tier=hookless-full
  case "$guard_tier" in
    hookless-full)
      local hookless_guards
      sc_mktemp hookless_guards
      python3 "$SC_ROOT/tools/guard_text.py" "${SC_SHAPE:-}" auto "$SC_MODEL" > "$hookless_guards" || {
        rm -f "$hookless_guards" 2>/dev/null || :
        sc_die 2 "could not assemble guards for kind '${SC_SHAPE:-}' — refusing to dispatch unguarded"
      }
      _sc_append_part "$hookless_guards"
      rm -f "$hookless_guards" 2>/dev/null || :
      ;;
    bare|pointer|none)
      SC_RUN_CWD="$(mktemp -d)"
      # The child (a Windows process) may still hold SC_RUN_CWD when EXIT fires;
      # a busy-dir rm must not fail the script.
      sc_on_exit 'rm -rf "$SC_RUN_CWD" 2>/dev/null || :'
      if [ "$guard_tier" != none ]; then
        local shape="${SC_SHAPE:-}"
        # Assemble exactly what the SessionStart hook would inline — common.md plus the kind's guard
        # file at one tier, followed by this child model's registry driver notes. The raw
        # shape file ships BOTH tiers and omits common.md, and no hook fires in the isolated
        # tiers to correct it. SC_MODEL is already resolved by sc_resolve_model to the id
        # the launcher sends to the CLI/proxy; `auto` reads that model's registry railTier, as the hook does.
        local guard_tmp
        sc_mktemp guard_tmp
        python3 "$SC_ROOT/tools/guard_text.py" "$shape" auto "$SC_MODEL" > "$guard_tmp" || {
          rm -f "$guard_tmp" 2>/dev/null || :
          sc_die 2 "could not assemble guards for kind '$shape' — refusing to dispatch unguarded"
        }
        _sc_append_part "$guard_tmp"
        rm -f "$guard_tmp" 2>/dev/null || :
      fi
      ;;
  esac
  if [ "$SC_DISCLOSURE" = "pointer" ]; then
    local mem="$SC_ROOT/auto-memory/MEMORY.md"
    [ -f "$mem" ] || sc_die 2 "pointer disclosure requires $mem"
    _sc_append_part "$mem"
  fi
  local cf
  for cf in ${SC_CONTEXT_FILES[@]+"${SC_CONTEXT_FILES[@]}"}; do
    [ -f "$cf" ] || sc_die 2 "context file not found: $cf"
    _sc_append_part "$cf"
  done
  # mktemp hands back an MSYS path (/tmp/...). /tmp is Git Bash's own mount and does not exist for the
  # native child, which would read the flag as a missing file.
  auto_arg="$auto_tmp"
  command -v cygpath >/dev/null 2>&1 && sc_native_m auto_arg "$auto_tmp"
  SC_APPEND_ARGS=(--append-system-prompt-file "$auto_arg")
  SC_APPEND_FILE="$auto_tmp"
}

# sc_claude_chain [dir] -> populates SC_CLAUDE_CHAIN with CLAUDE.md and each existing `@`-imported
# file in traversal order (up to 4 hops, skipping fenced code blocks and cycles). Without an
# argument, resolves the run's own root ($SC_WORKDIR/.claude if it holds CLAUDE.md, else
# $SC_WORKDIR if it holds CLAUDE.md, else $SC_ROOT).
_sc_claude_chain_walk() {
  local file="$1" depth="$2" dir canon line trimmed fence="" marker target
  [ -f "$file" ] || return 0
  sc_dir_w dir "$file" || return 0
  sc_basename canon "$file"
  canon="${dir%/}/$canon"
  case "$SC_CLAUDE_CHAIN_SEEN" in
    *$'\n'"$canon"$'\n'*) return 0 ;;
  esac
  SC_CLAUDE_CHAIN_SEEN+="$canon"$'\n'
  SC_CLAUDE_CHAIN+=("$canon")
  [ "$depth" -lt 4 ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    trimmed="${line#"${line%%[![:space:]]*}"}"
    case "$trimmed" in
      '```'*|'~~~'*)
        marker="${trimmed:0:3}"
        if [ -z "$fence" ]; then fence="$marker"
        elif [ "$fence" = "$marker" ]; then fence=""
        fi
        continue ;;
    esac
    [ -z "$fence" ] || continue
    case "$line" in
      @*)
        target="${line#@}"
        target="${target%"${target##*[![:space:]]}"}"
        case "$target" in ''|[[:space:]]*) continue ;; esac
        target="${target//\\ / }"
        case "$target" in
          '~/'*) target="$HOME/${target#\~/}" ;;
          /*|[A-Za-z]:/*|[A-Za-z]:\\*) ;;
          *) target="$dir/$target" ;;
        esac
        _sc_claude_chain_walk "$target" "$((depth + 1))"
        ;;
    esac
  done < "$canon"
  return 0
}

sc_claude_chain() {
  SC_CLAUDE_CHAIN=()
  local base="${1:-}"
  if [ -z "$base" ]; then
    if [ -n "${SC_WORKDIR:-}" ] && [ -f "$SC_WORKDIR/.claude/CLAUDE.md" ]; then
      base="$SC_WORKDIR/.claude"
    elif [ -n "${SC_WORKDIR:-}" ] && [ -f "$SC_WORKDIR/CLAUDE.md" ]; then
      base="$SC_WORKDIR"
    else
      base="$SC_ROOT"
    fi
  fi
  [ -f "$base/CLAUDE.md" ] || return 0
  base="$(cd "$base" 2>/dev/null && { pwd -W 2>/dev/null || pwd; })" || return 0
  local SC_CLAUDE_CHAIN_SEEN=$'\n'
  _sc_claude_chain_walk "$base/CLAUDE.md" 0
}

# ------------------------------------------------------------------ claude binary
# `claude` lives in ~/.local/bin on this machine, which is on the Git Bash profile PATH but NOT
# on the Windows PATH that a NON-LOGIN shell inherits. So a launcher invoked interactively finds
# it and the same launcher invoked BY A PROGRAM -- the void-check preflight, a benchmark
# harness, any subprocess that spawns `bash script.sh` -- exits 4 claiming the CLI is not
# installed. Resolve explicitly, so the launcher behaves the same whoever starts it.
#
# PATH order first, so a user who has placed their own `claude` ahead of these still wins.
sc_claude_bin() {
  if [ -n "${CLAUDE_BIN:-}" ]; then printf '%s' "$CLAUDE_BIN"; return 0; fi
  local c
  for c in claude claude.cmd claude.exe; do
    if command -v "$c" >/dev/null 2>&1; then printf '%s' "$(command -v "$c")"; return 0; fi
  done
  for c in "$HOME/.local/bin/claude" "$HOME/AppData/Roaming/npm/claude.cmd"; do
    [ -x "$c" ] && { printf '%s' "$c"; return 0; }
  done
  return 1
}

# ------------------------------------------------------------- --check model override
# `--check` is intercepted BEFORE getopts (it must answer with no prompt and no dispatch), so a
# `-m ALIAS` on a --check call never reaches flag parsing. Without this scan, `--check -m <alias>`
# silently probes the launcher's DEFAULT model and reports OK for a row it never touched -- the
# availability answer would be about the default while the caller asked about the alias.
sc_check_model_override() {
  local prev="" a
  for a in "$@"; do
    [ "$a" = "-A" ] && SC_AUTHORIZED=1
    [ "$a" = "-U" ] && SC_UNSUSPEND=1
    [ "$a" = "-W" ] && SC_PEAK_AUTHORIZED=1
    case "$prev" in
      -m) SC_MODEL="$a" ;;
      -p) SC_PERM_MODE="$a" ;;
      -G) SC_SHAPE="$a" ;;
      -Q) SC_TIER="$a" ;;
      -D) SC_DISCLOSURE="$a" ;;
      -Y) SC_PIN_BASIS="$a" ;;
    esac
    prev="$a"
  done
  sc_validate_enums
  sc_check_dispatch_facts "$@"
  return 0
}

sc_check_dispatch_facts() {
  python3 "$SC_ROOT/tools/dispatch_facts.py" "$SC_ROOT" "$SC_MODEL" "$@"
}

# `--check` runs the SAME refusal gates a dispatch runs (availability, host band, provider
# capacity, price window), so a refusal arrives synchronously before a model request.
sc_check_gates() {
  sc_resolve_model
  sc_gate_availability
  sc_gate_band
  sc_gate_capacity
  SC_CHECK_MODE=1 sc_gate_price_window
  return 0
}

# --------------------------------------------------------------- parent-env scrub
# PARENT-ENV SCRUB (measured 2026-08-04). A `claude` child inherits the parent session's
# CLAUDE_*/ANTHROPIC_* vars. `CLAUDE_CODE_ENTRYPOINT=claude-desktop` (exported by every Bash
# tool call inside a Claude Desktop session) makes the child authenticate through the HOST's
# subscription OAuth and ignore ANTHROPIC_AUTH_TOKEN entirely — the provider key is discarded,
# the host's rotating OAuth token goes to the provider, and the endpoint answers 401 naming a
# "key" that matches nothing in the env file. Launching from a terminal CLI never showed it,
# since that entrypoint is `cli`.
#
# This is what makes a proxy launcher's auth-isolation claim TRUE, not the placeholder token:
# without the scrub, real Anthropic credentials enter the request path regardless of what
# ANTHROPIC_AUTH_TOKEN says.
#
# Scrub is DYNAMIC, not a named blocklist: any future host var is caught too. Order matters —
# `env -u X X=v` unsets then re-sets, so a launcher's explicit assignments still win.
# The -f prompt file as an absolute native path (`C:/...`): a hook opens it from the child's cwd.
sc_prompt_file_abs() {
  local abs
  sc_abs_file abs "$SC_PROMPT_FILE"
  command -v cygpath >/dev/null 2>&1 && sc_native_m abs "$abs"
  printf '%s' "$abs"
}

sc_scrub_env() {
  SC_SCRUB=()
  local name _
  while IFS='=' read -r name _; do
    case "$name" in
      CLAUDE*|ANTHROPIC*|SIDECAR_LAUNCH_ID|SIDECAR_SEAT_LAUNCH_ID|SIDECAR_CHECK_OWNER)
        SC_SCRUB+=(-u "$name") ;;
      SC_*)
        # A launcher-input SC_ name is the launcher's own, never the child's: the child reads the launcher's
        # output as CLAUDE_CODE_* names, and a nested launch must not re-read this job's input as its own
        # (SC_JOB_RUNS would become its child's CLAUDE_CODE_SIDECAR_RUNS, SC_JOB_WRITES the next job's declared
        # writes, which launch_settings bakes into its workdir guard). SC_LABEL stays because
        # tools/machine_slots.py job_label falls back to it.
        [ "$name" = SC_LABEL ] || SC_SCRUB+=(-u "$name") ;;
    esac
  done < <(env)
  # PASS-THROUGH after the unsets (`env -u X X=v` re-sets): the print-mode background-wait
  # ceiling. `claude -p` kills a child whose background task is still running at 600 s and exits 0
  # with no deliverable. No sidecar child is granted `Workflow` -- the resolver refuses it and
  # `SC_DISALLOWED` names it (tools/tool_profiles.py) -- but a Bash background task still holds the
  # child after its result, which sc_run_watched ends (SC_RESULT_GRACE_SEC); the ceiling is passed
  # through only because a caller that sets it means it.
  # The resolved profile decides (tools/tool_profiles.py `gitInstructions`): a child with no Bash never commits or
  # opens a PR, so the client's commit-and-PR instructions (CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS) only cost it tokens.
  [ "${SC_GIT_INSTRUCTIONS:-}" = off ] && SC_SCRUB+=(CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1)
  # A `none` reader gets its brief and its -C files only. The client's own loads are ones the tier does not name:
  # auto-memory (a `# Memory` section in the system prompt and the memory index in the first turn) and every
  # CLAUDE.md the config dir or the working tree holds.
  [ "${SC_DISCLOSURE:-}" = none ] && SC_SCRUB+=(CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CODE_DISABLE_CLAUDE_MDS=1)
  local ceiling="${CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS:-}"
  [ -n "$ceiling" ] && SC_SCRUB+=(CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS="$ceiling")
  # The parent-session tag: the scrub drops CLAUDE_CODE_SESSION_ID and a detached child outlives its
  # wrapper, so tools/reap.py proves the child is this session's through this tag.
  [ -n "${SC_PARENT_SESSION_ID:-}" ] && SC_SCRUB+=(SIDECAR_PARENT_SESSION_ID="$SC_PARENT_SESSION_ID")
  # The brief's identity rides every launcher's child: the compaction rails read the dispatcher's prompt
  # through this (compact_directive_ledger, compact_directive_anchor, subagent_compaction_rail,
  # sidecar_recompact_reprompt).
  [ -n "${SC_PROMPT_FILE:-}" ] && SC_SCRUB+=(CLAUDE_CODE_SIDECAR_PROMPT_FILE="$(sc_prompt_file_abs)")
  [ -n "${SC_LABEL:-}" ] && SC_SCRUB+=(CLAUDE_CODE_SIDECAR_LABEL="$SC_LABEL")
  # The launch id rides the child too: tools/reap.py and watch_records.py find a seat that outlived its
  # launcher by it. The seat mark makes a launch nested in the child take its own id (see SC_LAUNCH_ID).
  [ -n "${SC_LAUNCH_ID:-}" ] && SC_SCRUB+=(SIDECAR_LAUNCH_ID="$SC_LAUNCH_ID" SIDECAR_SEAT_LAUNCH_ID="$SC_LAUNCH_ID")
  # A bench arm's work (tools, hooks, MCP servers) runs below normal; the CLI and proxy keep their priority.
  [ -n "${BENCH_ARM:-}" ] && { SC_SCRUB+=(CLAUDE_CODE_SHELL_PREFIX="$(sc_below_normal_prefix)"); SC_WORK_PRIORITY=tools; }
  return 0
}

sc_below_normal_prefix() {
  printf '%s' "$SC_ROOT/scripts/lib/below_normal_shell.sh"
}

# sc_below_normal_nice -> the `nice -n` value that lands a bench arm's tree on below normal from this
# process's own nice, never a relative step that takes a below-normal caller to idle: Git Bash reads a
# below-normal caller as nice 8, where +10 would land on idle. One owner for the composition `oc_run`
# and the proof of it read; lib/below_normal_shell.sh keeps its copy because it runs under the CLI.
sc_below_normal_nice() {
  local n
  n="$(nice)"
  printf '%s' "$(( n < 10 ? 10 - n : 0 ))"
}

# ------------------------------------------------------------------------ run record
# `python3` may be native Windows Python, which cannot resolve an MSYS path — /tmp and /c/...
# open as FileNotFoundError and the record is silently lost. Hand it native paths where
# cygpath exists; elsewhere this is the identity.
# A launch converts about thirty paths, and a `cygpath` exec costs 25 ms or more under load each. The common
# shapes (a drive path, a /c/ path, a /tmp path, one already native) convert in bash with the same answer;
# the one /tmp root is read once at source time, since a `$(sc_to_native ..)` subshell cannot cache it.
# Anything else (a `..`, a `.` segment, a doubled slash, any other mount, a relative path) still goes
# through cygpath, which normalizes them.
# The /tmp root is read once per machine session: the launcher re-execs itself from a snapshot, and the snapshot
# reads the exported answer instead of asking cygpath again.
if [ -z "${SC_TMP_NATIVE:-}" ] && command -v cygpath >/dev/null 2>&1; then SC_TMP_NATIVE="$(cygpath -w /tmp)"; fi
export SC_TMP_NATIVE="${SC_TMP_NATIVE:-}"

# _sc_native_fast VAR path -- the bash-only conversions; rc 1 when the shape needs cygpath. VAR gets the native spelling.
_sc_native_fast() {
  local p="$2" rest drive
  [ -n "$SC_TMP_NATIVE" ] || return 1
  case "$p" in
    *'/../'*|*'/./'*|*'//'*|*'/..'|*'/.'|*'\'*) ;;
    /tmp/*) rest="${p#/tmp/}"; printf -v "$1" '%s' "$SC_TMP_NATIVE\\${rest//\//\\}"; return 0 ;;
    [A-Za-z]:/*) drive="${p:0:1}"; rest="${p:2}"; printf -v "$1" '%s' "${drive^^}:${rest//\//\\}"; return 0 ;;
    /[A-Za-z]/*) drive="${p:1:1}"; rest="${p:2}"; printf -v "$1" '%s' "${drive^^}:${rest//\//\\}"; return 0 ;;
  esac
  case "$p" in
    [A-Z]:\\*) case "$p" in */*) ;; *) printf -v "$1" '%s' "$p"; return 0 ;; esac ;;
  esac
  return 1
}

# sc_native VAR path -- VAR gets what `$(sc_to_native path)` prints, with no subshell: callers on the launch path use
# this form, since each `$(...)` is a process start. rc is cygpath's when it ran.
sc_native() {
  local _rc=0 _r
  if [ -z "$2" ]; then printf -v "$1" ''; return 0; fi
  _sc_native_fast "$1" "$2" && return 0
  if command -v cygpath >/dev/null 2>&1; then _r="$(cygpath -w "$2")"; _rc=$?; else _r="$2"; fi
  printf -v "$1" '%s' "$_r"
  return "$_rc"
}

# sc_native_m VAR path -- `$(cygpath -m path)` for the same shapes: the native spelling with forward slashes.
sc_native_m() {
  local _rc=0 _r
  if [ -z "$2" ]; then printf -v "$1" ''; return 0; fi
  if _sc_native_fast _r "$2"; then printf -v "$1" '%s' "${_r//\\//}"; return 0; fi
  if command -v cygpath >/dev/null 2>&1; then _r="$(cygpath -m "$2")"; _rc=$?; else _r="$2"; fi
  printf -v "$1" '%s' "$_r"
  return "$_rc"
}

# sc_posix VAR path -- `VAR="$(cygpath -u path)"`: a drive path (C:/x) becomes /c/x in bash; any other shape (a
# backslash, a `..`, a doubled slash, a relative path) asks cygpath, which normalizes it.
sc_posix() {
  local _p="$2" _r _d
  case "$_p" in
    *'/../'*|*'/./'*|*'//'*|*'/..'|*'/.'|*'\'*) ;;
    [A-Za-z]:/*) _d="${_p:0:1}"; printf -v "$1" '%s' "/${_d,,}${_p:2}"; return 0 ;;
  esac
  _r="$(cygpath -u "$_p")"; local _rc=$?
  printf -v "$1" '%s' "$_r"
  return "$_rc"
}

sc_to_native() {
  local _v
  [ -z "$1" ] && return 0
  if _sc_native_fast _v "$1"; then printf '%s' "$_v"; return 0; fi
  if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi
}

# The one launch-id generator: sc_prepare_record accepts only the canonical hyphenated UUID. Exported,
# so every process the launch starts (proxy, shim, child) carries it.
sc_ensure_launch_id() {
  if [ -z "$SC_LAUNCH_ID" ]; then
    # Built in bash: a Python start costs 0.1 s, and the id needs only to be unique per launch, which the
    # microsecond clock and the pid give; $RANDOM fills the rest. Version-4 and variant nibbles keep it canonical.
    local us hex variant
    us="${EPOCHREALTIME/./}"
    printf -v hex '%013x%07x%04x%04x%04x' "$us" "$BASHPID" "$RANDOM" "$RANDOM" "$RANDOM"
    printf -v variant '%x' $(( 0x${hex:16:1} & 3 | 8 ))
    SC_LAUNCH_ID="${hex:0:8}-${hex:8:4}-4${hex:13:3}-${variant}${hex:17:3}-${hex:20:12}"
  fi
  [ -n "$SC_LAUNCH_ID" ] || return 1
  export SIDECAR_LAUNCH_ID="$SC_LAUNCH_ID"
}

# sc_write_record <raw-output> <exit-code>
sc_write_record() {
  local output="$1" rc="$2"
  sc_mark_auth_failure "$output" "$rc"
  [ -n "$SC_RECORD" ] || return 0
  sc_ensure_launch_id || return 1
  local hb hs dsha raw_tmp ledger_default publish_rc=0
  hb="$(git -C "$SC_WORKDIR" describe --tags --exact-match HEAD 2>/dev/null || echo unknown)"
  sc_harness_head
  hs="$SC_HARNESS_HEAD"
  sc_doctrine_sha dsha
  # Payload goes via temp file: `python3 -` reads its PROGRAM from stdin, so a heredoc and a
  # data pipe cannot share the channel.
  sc_mktemp raw_tmp
  printf '%s' "$output" > "$raw_tmp"
  # The prompt the child was sent, counted as characters in Python (bash counts bytes in a C locale). Unset
  # SC_PROMPT means this launcher never read one: the record leaves briefChars absent.
  local brief_tmp=""
  if [ -n "${SC_PROMPT+x}" ]; then
    sc_mktemp brief_tmp
    printf '%s' "$SC_PROMPT" > "$brief_tmp"
  fi
  ledger_default="$SC_LEDGER_DEFAULT"
  sc_check_completion "$SC_RECORD" "$SC_WORKDIR" "$raw_tmp"

  local n_lib n_raw n_rec n_schema n_progress n_brief n_append
  sc_native n_lib "$SC_ROOT/scripts/lib"; sc_native n_raw "$raw_tmp"; sc_native n_rec "$SC_RECORD"
  sc_native n_schema "$SC_SCHEMA_FILE"; sc_native n_progress "${SC_PROGRESS:-}"
  sc_native n_brief "$brief_tmp"; sc_native n_append "${SC_APPEND_FILE:-}"
  # The publisher imports live harness modules, which a peer's edit can leave half-saved for a minute or two. The run
  # is paid for and its output is on disk, so an import failure (exit 75, below) runs the publish again until the
  # module reads whole, up to 150 tries 2 s apart; the record is written last, so a rerun repeats nothing.
  local publish_try=0
  while :; do
  LIBDIR_V="$n_lib" RAW_V="$n_raw" EFFORT_V="$SC_EFFORT" MODEL_V="$SC_MODEL" RC_V="$rc" \
    PARENT_SESSION_V="$SC_PARENT_SESSION_ID" LAUNCH_ID_V="$SC_LAUNCH_ID" \
    HB_V="$hb" HS_V="$hs" DSHA_V="$dsha" REC_V="$n_rec" \
    SCHEMA_V="$n_schema" LEDGER_V="$SC_LEDGER" LABEL_V="$SC_LABEL" \
    DISCLOSURE_V="$SC_DISCLOSURE" LEDGER_DEFAULT_V="$ledger_default" \
    TRANSPORT_V="$SC_TRANSPORT" COSTMODEL_V="$SC_COST_MODEL" PROXYVER_V="${SC_PROXY_VERSION:-}" \
    ATTEST_V="${SC_ATTESTED_MODEL:-}" PARSER_V="${SC_RECORD_PARSER:-claude}" \
    REGCLI_V="$SC_REGISTRY_CLI" PROGRESS_V="$n_progress" CTXWIN_V="${SC_CONTEXT_TOKENS:-}" CTXSOURCE_V="${SC_CONTEXT_WINDOW_SOURCE:-}" CTXOVERRIDE_V="${SIDECAR_COMPACT_AT_TOKENS:+${AC_AUTO_COMPACT_WINDOW:-}}" PRICE_AT_V="${SC_PRICE_AT_START:-}" \
    USAGE_LIMIT_V="${SC_USAGE_LIMITED:-0}" RESET_V="${SC_USAGE_LIMIT_RESET:-}" \
    PERM_V="${SC_PERM_MODE:-}" MAXOUT_V="${SC_MAX_OUTPUT:-}" STALL_V="${SC_STALL_SEC:-}" WORKPRI_V="${SC_WORK_PRIORITY:-}" \
    PINBASIS_V="${SC_PIN_BASIS:-}" \
    RESUMED_V="${SC_RESUMED_FROM:-}" PROF_V="${SC_TOOL_PROFILE:-}" PROMPT_V="${SC_PROMPT_FILE:-}"     BRIEFTXT_V="$n_brief" APPENDTXT_V="$n_append" \
    python3 - <<'PYEOF' && { publish_rc=0; break; }
import json, os, sys, tempfile, time


def _retryable_import_failure(kind, exc, tb):
    import traceback
    traceback.print_exception(kind, exc, tb)
    sys.stderr.flush()
    while exc is not None:
        if isinstance(exc, (SyntaxError, ImportError)):
            os._exit(75)
        exc = exc.__cause__ or exc.__context__


sys.excepthook = _retryable_import_failure
raw = open(os.environ["RAW_V"], encoding="utf-8", errors="replace").read()
parser = os.environ.get("PARSER_V") or "claude"
sys.path.insert(0, os.path.join(os.path.dirname(os.environ["REGCLI_V"])))
sys.path.insert(0, os.environ["LIBDIR_V"])
sys.path.insert(0, os.path.join(os.environ["LIBDIR_V"], "..", "..", "hooks"))
import model_registry as _reg
import plugin_registry as _plugin_registry
import spend_ledger
from _hook_state import replace_path

if parser == "codex":
    # `codex exec --json` emits a different stream from Claude Code's: JSONL of
    # thread.started / turn.started / item.completed / turn.completed, with the totals on
    # the terminal turn.completed event. Measured 2026-08-20 against codex-cli 0.148.0.
    # thread_id is tracked separately, not on `data`: turn.completed REPLACES data wholesale,
    # so anything stashed there by an earlier event is lost when the terminal event arrives.
    data, items, err, thread_id = {}, [], None, None
    for line in raw.splitlines():
        try:
            o = json.loads(line)
        except Exception:
            continue          # the CLI interleaves plain-text log lines on stdout
        if not isinstance(o, dict):
            continue
        t = o.get("type")
        if t == "turn.completed":
            data = o
        elif t == "item.completed":
            items.append(o.get("item") or {})
        elif t in ("turn.failed", "error"):
            err = o.get("error") or {"message": o.get("message")}
        elif t == "thread.started":
            thread_id = o.get("thread_id")
    usage = data.get("usage") or {}
    # input_tokens is the TOTAL; cached_input_tokens is the subset served from cache. Fresh is
    # the difference, so a cache hit is not double-counted as fresh (measured: 14241 total /
    # 6912 cached on one run, 14251/0 on the next with the same prompt shape).
    total_in = usage.get("input_tokens") or 0
    cache_read = usage.get("cached_input_tokens") or 0
    fresh = max(0, total_in - cache_read)
    cache_write, cache_write_1h = 0, 0
    # output_tokens ALREADY includes reasoning_output_tokens (measured: 39 total with 31
    # reasoning and a 4-token answer). Summing them would inflate the count.
    out_tok = usage.get("output_tokens") or 0
    # codex exec never echoes the served model, so there is no servedModel to read — the
    # only identity evidence is that the requested id was accepted (a wrong or unsupported
    # id 400s rather than falling back silently).
    served = []
    _msg = next((i.get("text") for i in reversed(items)
                 if i.get("type") == "agent_message" and i.get("text")), None)
    data = {
        "result": _msg,
        "num_turns": None,
        "duration_ms": None,
        "stop_reason": "error" if err else "completed",
        "api_error_status": None,
        "permission_denials": [],
        "thread_id": thread_id,
        "reasoningOutputTokens": usage.get("reasoning_output_tokens"),
        "error": err,
    }
else:
    import cli_envelope
    _evts = cli_envelope.events(raw)
    data = cli_envelope.result_event(_evts) or {}
    if not data.get("session_id"):
        # A run that ended before its result event (killed, stalled, crashed) still names its session in every
        # other event; the record keeps it so the run can be resumed.
        _sid = cli_envelope.session_id(_evts)
        if _sid:
            data = dict(data, session_id=_sid)
    usage = data.get("usage") or {}
    mu = {k: v for k, v in (data.get("modelUsage") or {}).items() if isinstance(v, dict)}
    served = sorted({v.get("canonicalModel") for v in mu.values() if v.get("canonicalModel")})
    # Token totals from modelUsage sums, NOT the top-level usage block — the latter covers the
    # main loop only and undercounts any session with nested loops (measured 2026-08-03: a
    # spawned-subagent session's usage block omitted the subagent's ~1M tokens).
    if mu:
        fresh = sum(v.get("inputTokens") or 0 for v in mu.values())
        cache_read = sum(v.get("cacheReadInputTokens") or 0 for v in mu.values())
        out_tok = sum(v.get("outputTokens") or 0 for v in mu.values())
        cache_write = sum(v.get("cacheCreationInputTokens") or 0 for v in mu.values())
    else:
        fresh = usage.get("input_tokens") or 0
        cache_read = usage.get("cache_read_input_tokens") or 0
        out_tok = usage.get("output_tokens") or 0
        cache_write = usage.get("cache_creation_input_tokens") or 0
    cache_write, cache_write_1h = _reg.cache_write_split(cache_write, usage.get("cache_creation"))
rate_limit_info = None
if parser != "codex":
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except Exception:
            continue
        if (isinstance(event, dict) and event.get("type") == "rate_limit_event"
                and isinstance(event.get("rate_limit_info"), dict)):
            rate_limit_info = event["rate_limit_info"]
# costUSD is COMPUTED from raw token counts at the per-model LIST rates in
# .claude/reference/external_models.json (the ONE price home - never re-author a rate here,
# in code or in a comment). NEVER read total_cost_usd: Claude Code prices non-Anthropic tokens
# on its Anthropic table, so that field is inflated by the rate ratio - ~39x on flash.
#
# Keyed on servedModel, falling back to requestedModel when modelUsage is absent.
# TRANSPORT_V is the paying plan; a plan owns no rows, so the served row is looked up on its route.
_route = _reg.route_of(os.environ["TRANSPORT_V"]) if os.environ.get("TRANSPORT_V") else None
_served_row = _reg.row_by_id(served[0], transport=_route) if len(served) == 1 else None
_cost_model = (_served_row or {}).get("id") or os.environ["MODEL_V"]
cost_tier_basis = 'untiered'
_unmeasured = _reg.usage_unmeasured(dict(transport=os.environ.get("TRANSPORT_V"), servedModel=(served or [None])[0],
                                         requestedModel=os.environ["MODEL_V"], proxyVersion=os.environ.get("PROXYVER_V") or None))
if _unmeasured:
    print(f'[sidecar] {_unmeasured}', file=sys.stderr)
try:
    if _unmeasured:
        raise ValueError(_unmeasured)
    cost = _reg.price_run(_cost_model, fresh, cache_read, out_tok,
                          at=os.environ.get("PRICE_AT_V") or None,
                          cache_write=cache_write, cache_write_1h=cache_write_1h)
    cost_basis = _cost_model
    if os.environ.get("COSTMODEL_V") == "plan-quota":
        # A plan-quota run spends no dollars, but its list-price cost is the figure two models'
        # runs compare on. The basis marks it: consumers that total SPEND branch on costModel and
        # skip it, and a null would leave a run that has a price unpriced.
        cost_basis = _reg.LIST_PRICE_BASIS
except Exception as exc:
    # Never lose the record over pricing: keep the tokens, flag the gap.
    cost = None
    cost_basis = ("plan-quota (no list price: %s)" if os.environ.get("COSTMODEL_V") == "plan-quota"
                  else "UNPRICED (%s)") % exc
# The billing window the run STARTED in (sc_gate_price_window captured that instant; a run that
# crosses a boundary is priced at its start), and the registry version of the requested model, so
# board rows can separate versions served behind one versionless vendor name.
try:
    _price_win = _reg.price_window(_reg.resolve(os.environ["MODEL_V"])["transport"],
                                   at=os.environ.get("PRICE_AT_V") or None)
except Exception:
    _price_win = {}
try:
    _model_version = _reg.resolve(os.environ["MODEL_V"]).get("version")
except Exception:
    _model_version = None
def _projects_root(plan):
    return _reg.transport_projects_root(plan)
def _turn1_context(sid):
    try:
        path = _reg.session_transcript(sid, os.environ.get("TRANSPORT_V") or None)
        if path:
            with open(path, encoding='utf-8') as fh:
                for line in fh:
                    row = json.loads(line)
                    if row.get('type') == 'assistant':
                        u = (row.get('message') or {}).get('usage') or {}
                        return sum(u.get(k) or 0 for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
    except Exception:
        return None
    return None
turn1 = _turn1_context(data.get('session_id'))
def _chars(path):
    # None = this launcher never produced the file; a file it produced and left empty is a real 0.
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8', errors='replace') as fh:
        return len(fh.read())
def _load_facts(parser, raw):
    """What the launcher put in the child's turn 1 besides the client's own system prompt and the CLAUDE-file chain.
    briefChars: the prompt sent. appendChars: the --append-system-prompt-file the launcher passed. hookChars:
    SessionStart hook stdout, read from the stream's hook_response events (a json envelope or a non-Claude
    parser carries none). A fact the launcher could not see is left out of the record, never written as 0."""
    facts = {"briefChars": _chars(os.environ.get("BRIEFTXT_V")),
             "appendChars": _chars(os.environ.get("APPENDTXT_V"))}
    if parser == "claude":
        seen, total = False, 0
        for line in raw.splitlines():
            try:
                o = json.loads(line)
            except Exception:
                continue
            if isinstance(o, dict) and o.get("subtype") == "hook_response" and o.get("hook_event") == "SessionStart":
                seen = True
                total += len(o.get("stdout") or "")
        if seen:
            facts["hookChars"] = total
    return {k: v for k, v in facts.items() if v is not None}
def _tool_versions(plan):
    # The search tooling the child's login ran, so a board can tell arms or judges on different plugin
    # builds apart (the revision, not the version label): the user-scope semantic-search@dreb in
    # <login>/plugins/installed_plugins.json, null when that login lacks it or the child is not Claude Code (codex runs no Claude plugin).
    version = None
    if parser == "claude":
        try:
            login = os.path.dirname(_projects_root(plan))
            version = _plugin_registry.build_identity(_plugin_registry.user_row(login, "semantic-search@dreb"))
        except Exception:
            version = None
    return {"semanticSearch": version}
def _context_window(model):
    enforced_source = os.environ.get("CTXSOURCE_V")
    if enforced_source:
        return int(os.environ.get("CTXWIN_V") or 0) or None, enforced_source
    # Other launchers retain their existing window contract.
    if model.lower().endswith("[1m]"):
        return 1000000, "model-suffix"
    declared = int(os.environ.get("CTXWIN_V") or 0) or None
    if declared:
        return declared, "launcher-declared"
    try:
        listed = (_reg.resolve(model).get("limits") or {}).get("contextTokens")
    except Exception:
        listed = None
    return (int(listed), "registry") if listed else (None, "unknown")
ctxwin, ctxwin_source = _context_window(os.environ["MODEL_V"])
# A -f brief registers hooks/sidecar_recompact_reprompt.py on a Claude client (sc_settings_with_bench_guard);
# its selected rail names what the child's compactions keep, so a board never pools two rails.
# A stamp that cannot be read is null, never a lost record: the run is already paid for.
compaction_rail = None
rail_applies = bool(os.environ.get("PROMPT_V")) and parser == "claude"
if rail_applies:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.environ["REGCLI_V"])), "hooks"))
    try:
        from sidecar_recompact_reprompt import selected_rail
        compaction_rail = selected_rail(os.environ)
    except Exception as exc:
        print(f'[sidecar] WARN: compactionRail unreadable ({type(exc).__name__}: {exc}); recorded null', file=sys.stderr)
if turn1:
    pct = f' ({100.0 * turn1 / ctxwin:.0f}% of {ctxwin})' if ctxwin else ' (window unknown)'
    print(f'[sidecar] turn-1 context {turn1} tokens{pct}', file=sys.stderr)
record = {
    "launchId": os.environ.get("LAUNCH_ID_V") or None,
    "parentSessionId": os.environ.get("PARENT_SESSION_V") or None,
    "workKey": os.environ.get("SC_WORK_KEY") or None,
    "sessionId": data.get("session_id"),
    "label": os.environ.get("LABEL_V") or None,
    "transport": os.environ.get("TRANSPORT_V") or None,
    "costModel": os.environ.get("COSTMODEL_V") or None,
    "servedModel": served[0] if len(served) == 1 else (served or None),
    "requestedModel": os.environ["MODEL_V"],
    "effort": os.environ["EFFORT_V"] or None,
    # Why this pin was chosen and whether the slice's test intent is clearly defined, as the caller
    # wrote it (`-Y <pick>,<spec>`). Absent means the launch recorded none -- a real answer the
    # readouts count (`pins.spec-unrecorded.all`), never a value to guess at.
    "pinBasis": os.environ.get("PINBASIS_V") or None,
    "disclosureTier": os.environ.get("DISCLOSURE_V") or None,
    "harnessBase": os.environ["HB_V"],
    "harnessSession": os.environ["HS_V"],
    # The .claude/ actually loaded, distinct from harnessBase/harnessSession (which are the
    # CODE tag) -- absent means the root's .claude/ is that tag's own frozen native copy.
    "doctrineSha": os.environ.get("DSHA_V") or None,
    "proxyVersion": os.environ.get("PROXYVER_V") or None,
    "usageUnmeasured": _unmeasured,
    "inputTokens": None if _unmeasured else fresh,
    "cacheReadTokens": None if _unmeasured else cache_read,
    "cacheWriteTokens": None if _unmeasured else cache_write + cache_write_1h,
    "cacheWrite1hTokens": None if _unmeasured else cache_write_1h,
    "outputTokens": None if _unmeasured else out_tok,
    "costUSD": round(cost, 6) if cost is not None else None,
    "costBasis": cost_basis,
    "costTierBasis": cost_tier_basis,
    "priceWindow": _price_win.get("window"),
    "priceMultiplier": _price_win.get("multiplier"),
    "modelVersion": _model_version,
    "numTurns": data.get("num_turns"),
    # Wall clock, then the share of it spent waiting on the MODEL. The gap is local tooling --
    # MCP servers, searches, builds -- and it dominates: measured 63-89% across arms, so
    # durationMs alone rates a fast model as slow whenever it routes work to a slow local tool.
    # Any speed comparison between arms uses apiDurationMs; durationMs answers "how long until
    # I get my answer", which is a different question.
    "durationMs": data.get("duration_ms"),
    "apiDurationMs": data.get("duration_api_ms"),
    "ttftMs": data.get("ttft_ms"),
    "stopReason": data.get("stop_reason") or data.get("subtype"),
    "apiErrorStatus": data.get("api_error_status"),
    "permissionDenials": data.get("permission_denials") or [],
    "exitCode": int(os.environ["RC_V"]),
    # Turn-1 context = system prompt + hooks + brief, read from the child's own transcript (its
    # first assistant usage). Measured per run so the -D cost is never a stale constant.
    "turn1ContextTokens": turn1,
    **_load_facts(parser, raw),
    "contextWindow": ctxwin,
    **({"contextOverride": int(os.environ["CTXOVERRIDE_V"])} if os.environ.get("CTXOVERRIDE_V") else {}),
    **({"compactionRail": compaction_rail} if rail_applies else {}),
    "contextWindowSource": ctxwin_source,
    "turn1ContextPct": (round(100.0 * turn1 / ctxwin, 1) if (turn1 and ctxwin) else None),
    # The child's configuration, on every transport, so a board row can state it (F148): the permission
    # mode, the output cap passed to the child (null = the client's own default, nothing passed), the
    # stall watchdog limit (-Z), and the session a -r run resumed (F144).
    "permissionMode": os.environ.get("PERM_V") or None,
    "maxOutputTokens": int(os.environ["MAXOUT_V"]) if (os.environ.get("MAXOUT_V") or "").isdigit() else None,
    "stallSec": int(os.environ["STALL_V"]) if (os.environ.get("STALL_V") or "").isdigit() else None,
    # Which processes ran below normal: "tools" (the model loop kept its priority, so apiDurationMs carries no
    # machine load), "tree" (the whole child, API time included), null (nothing lowered).
    "workPriority": os.environ.get("WORKPRI_V") or None,
    "resumedFrom": os.environ.get("RESUMED_V") or None,
    "toolVersions": _tool_versions(os.environ.get("TRANSPORT_V") or None),
    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
}
# The tool profile this child was LAUNCHED with, resolved before spend by sc_resolve_tools and
# carried through -r unchanged (a resumed run keeps its original inventory; a profile change is a
# new dispatch, not a resume). `enforcement: strict` means the four flags that bound it were all
# passed -- --tools, --strict-mcp-config and --mcp-config from this profile, with --allowedTools
# kept only as permission preapproval. A record with no toolProfile predates the resolver: a
# reader reports it `unknown`, never as the default.
_prof = os.environ.get("PROF_V") or ""
if _prof.strip():
    try:
        record["toolProfile"] = json.loads(_prof)
    except Exception:
        record["toolProfile"] = {"error": "unparseable profile", "raw": _prof[:400]}
if rate_limit_info is not None:
    record["rateLimitInfo"] = rate_limit_info
if os.environ.get("USAGE_LIMIT_V") == "1":
    record["stopReason"] = "provider-usage-limit"
    _reset = os.environ.get("RESET_V") or ""
    record["usageLimitResetsAt"] = int(_reset) if _reset.isdigit() else None
if parser == "codex":
    # Reasoning tokens are a BREAKDOWN of outputTokens, never an addition — recorded so a
    # reader can see how much of the output was thinking without re-deriving it wrongly.
    record["reasoningOutputTokens"] = data.get("reasoningOutputTokens")
    record["threadId"] = data.get("thread_id")
    if data.get("error"):
        record["providerError"] = (data["error"] or {}).get("message")
# Under a translating proxy the child CANNOT report which model served it: Claude Code's
# system prompt asserts a Claude identity, and a forced upstream model still leaves the
# child's own pin in modelUsage. When the launcher captured the proxy's server-side truth,
# it wins over servedModel, and the disagreement is kept rather than smoothed away.
_attested = os.environ.get("ATTEST_V") or ""
if _attested:
    record["attestedModel"] = _attested
    record["attestationAgrees"] = (record["servedModel"] == _attested)
# DNF early-warning. MUST come from PER-REQUEST usage. `fresh`/`cache_read` above are session
# CUMULATIVE sums -- they are the cost basis -- so comparing them to a context window fires on
# any long run and means nothing. Measured 2026-08-20: a cell whose true peak request was 64,114
# reported a cumulative 414,662 and warned, against a window it never approached.
#
# Only `type: assistant` events carry a per-request usage block; the terminal `result` event
# carries the session total, which is what made the two look interchangeable. Without a
# stream (`-P`) there is no per-request data, so no warning is emitted rather than a wrong one.
peak_req = 0
compactions = 0
compaction_ms = 0
for _line in raw.splitlines():
    try:
        _o = json.loads(_line)
    except Exception:
        continue
    if isinstance(_o, dict) and _o.get("subtype") == "compact_boundary":
        compactions += 1
        compaction_ms += ((_o.get("compact_metadata") or {}).get("duration_ms") or 0)
    if not isinstance(_o, dict) or _o.get("type") != "assistant":
        continue
    _u = (_o.get("message") or {}).get("usage") or {}
    peak_req = max(peak_req, (_u.get("input_tokens") or 0)
                   + (_u.get("cache_read_input_tokens") or 0)
                   + (_u.get("cache_creation_input_tokens") or 0))
if peak_req:
    record["peakRequestTokens"] = peak_req
    record["compactions"] = compactions  # a board ranks compactionRail only for a cell that compacted
    record["compactionMs"] = compaction_ms  # client wall time inside the summary requests
    if ctxwin and peak_req > 0.8 * ctxwin:  # the recorded window, one source (_context_window)
        record["contextCeilingWarning"] = True
# schemaValid: with -S, the result text must parse as JSON. (Key-level conformance is the
# caller's check; this catches the prose-instead-of-JSON failure mode cheaply.)
if os.environ.get("SCHEMA_V"):
    try:
        json.loads(data.get("result") or "")
        record["schemaValid"] = True
    except Exception:
        record["schemaValid"] = False
# The opencode launcher's rescues (D8): one resume per empty final turn or schema failure, copied unchanged. A
# launcher that reports no list leaves no key, so a reader counts the run unmeasured, never as zero rescues.
if "rescues" in data:
    record["rescues"] = data["rescues"]
pricing_events = _reg.usage_events(raw)
_progress = os.environ.get('PROGRESS_V')
if _progress and os.path.isfile(_progress):
    with open(_progress, encoding='utf-8', errors='replace') as fh:
        pricing_events.extend(_reg.usage_events(fh.read()))
record = _reg.reprice_record(record, os.environ['REC_V'], events=pricing_events)
if record.get('costUSD') is not None:
    record['costUSD'] = round(record['costUSD'], 6)
record_path = os.path.abspath(os.environ["REC_V"])
record_dir = os.path.dirname(record_path) or "."
fd, temp_path = tempfile.mkstemp(prefix=".sidecar-record-", dir=record_dir)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    replace_path(temp_path, record_path)
except Exception:
    try:
        os.unlink(temp_path)
    except OSError:
        pass
    raise
ledger = os.environ.get("LEDGER_V", "")
if ledger == "__default__":
    ledger = os.environ["LEDGER_DEFAULT_V"]
if ledger:
    try:
        spend_ledger.append(ledger, record)
    except Exception:
        pass  # spend ledger is advisory; never fail the run over it
PYEOF
    publish_rc=$?
    [ "$publish_rc" -eq 75 ] && [ "$publish_try" -lt 150 ] || break
    publish_try=$((publish_try + 1)); sleep 2
  done
  rm -f "$raw_tmp" ${brief_tmp:+"$brief_tmp"}
  [ "$publish_rc" -eq 0 ] && SC_RECORD_PUBLISHED=1
  sc_cleanup_published_inventory "$publish_rc"
}


# -t names built-in tools, MCP tools (mcp__*) and permission rules (`Bash(git *)`). `--allowedTools`
# takes all three but only pre-approves, so under bypassPermissions it limits nothing; `--tools` is
# the child's actual built-in set. This prints the built-in names for `--tools`: MCP names dropped
# (they stay in --allowedTools), each rule reduced to its tool. An empty result is `--tools ""`,
# which disables every built-in.
sc_builtin_tools() {
  local -a parts; local out="" t
  IFS=, read -ra parts <<< "$1"
  for t in ${parts[@]+"${parts[@]}"}; do
    t="${t%%(*}"
    t="${t#"${t%%[![:space:]]*}"}"; t="${t%"${t##*[![:space:]]}"}"
    case "$t" in ""|mcp__*) continue ;; esac
    out="${out:+$out,}$t"
  done
  printf '%s' "$out"
}

# `--tools` filters built-ins only; a child otherwise loads every MCP server the parent has (user, project,
# local and plugin), write-capable ones included. Every launcher passes `--strict-mcp-config --mcp-config
# "$(sc_mcp_config ...)"`, so the child's servers follow -t: a server loads only when an mcp__<server>
# name in -t names it, resolved from the same config the parent reads (local > project .mcp.json > user
# > installed plugin, whose server is named plugin:<plugin>:<server>). No mcp__ name, or a name nothing
# defines, loads no server. $2 overrides CLAUDE_CONFIG_DIR for a launcher that gives its child another one.
# The config walk itself lives in tools/tool_profiles.py, so a server name resolves identically
# whether the launcher is building this config or the resolver is validating a profile before
# spend. This function is the mechanism; `sc_resolve_tools` is the fail-closed validation.
sc_mcp_config() { # <-t csv> [config-dir] -> {"mcpServers":{...}} on stdout
  local cfg="${2:-${CLAUDE_CONFIG_DIR:-}}"
  # sc_resolve_tools already built this strict config from the same resolved spec and inputs in its one process.
  if [ -n "${SC_MCP_CONFIG_JSON+x}" ] && [ "${1:-}" = "${_SC_MCP_CONFIG_JSON_SPEC:-}" ] \
     && [ "$cfg" = "${_SC_MCP_CONFIG_JSON_DIR:-}" ] && [ "${SC_WORKDIR:-}" = "${_SC_MCP_CONFIG_JSON_WORKDIR:-}" ]; then
    printf '%s' "$SC_MCP_CONFIG_JSON"; return 0
  fi
  # The child is a native process: an MSYS /tmp path would reach it as a missing file.
  if command -v cygpath >/dev/null 2>&1 && [ -n "$cfg" ]; then
    cfg="$(cygpath -m "$cfg")"
  fi
  SC_WORKDIR="$SC_WORKDIR" python3 "$SC_ROOT/tools/tool_profiles.py" mcp-config "$1" "$cfg"
}
