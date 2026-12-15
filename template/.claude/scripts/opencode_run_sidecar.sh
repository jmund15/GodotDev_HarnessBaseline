#!/usr/bin/env bash
# opencode_run_sidecar.sh — the free `opencode run` seat (transport opencode-cli).
#
# The genuine OpenCode CLI runs one job of any launcher kind (scout, reviewer, author, judge, gate, arm)
# against a Zen free model. It runs none of .claude/hooks, so the confinement is the per-dispatch agent
# permission config `tools/opencode_seat.py` builds, probed before spend and attested after the run from
# the CLI's own session export. The kind's built-ins (guards/tool_profiles.json, through sc_resolve_tools) map to the CLI's
# permission names; a built-in with no mapping refuses (exit 2). The seat serves no MCP, so a kind's
# servers are dropped and the drop is recorded in the run record's toolProfile.seatDropped, which
# lists each resolved built-in the seat withheld (a read-only kind's Bash). A job whose resolved set carries edit or
# bash (author, arm, a `-t +Bash` delta) may write, but only inside the `-d` root: edit is allowed, `external_directory`
# admits the root and the staged input files only, and bash is allowed except for commands that name a
# tree the project forbids (`adaptation.json` `seat_forbidden_trees`) or a git remote operation. A
# forbidden tree that contains the root is denied wholesale and the root re-allowed; every other one is
# denied after the root, so naming it alongside the root still refuses. Those bash rules are patterns
# over the command text, so a relative walk (`cat ../sibling/x`) is outside what they can see; the CLI's own
# path check and `escape_sweep.py` are the other layers. A write shape refuses to run in the checkout
# that holds this launcher. `-p` is accepted and inert (every rule is a total allow or deny); `-Z` sets
# the stall signal (`oc_watch_stall`), and `-T` alone ends a wedged run; `-r` is not served.
#
# A bare `"deny"` removes the tool from the request, and Zen's free tier refused such a request with
# 403 FreeTierError (measured 2026-09-27); a deny written as pattern rules keeps every tool offered and
# refuses each call at execution. Every denial here is therefore a pattern rule. Running the CLI
# through WSL changes nothing: WSL's `opencode` is the same Windows binary, it receives the config only
# through WSLENV, and without it the run silently falls back to the unrestricted `build` agent.
set -uo pipefail

SC_TRANSPORT=opencode-cli
case "${BASH_SOURCE[0]}" in
  */sidecar-snapshots/*) SC_LAUNCHER_DIR="${SC_LAUNCHER_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}" ;;
  *) SC_LAUNCHER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" ;;
esac
. "$SC_LAUNCHER_DIR/lib/sidecar_common.sh"
sc_reexec_snapshot "$@"

OC_AGENT=sidecar-readonly
OC_ALLOWED=read,glob,grep   # the --check probe's set; a job's comes from its resolved kind
OC_ROOT=""
OC_EXTRAS=""
OC_FORBIDDEN=""
# Without these the CLI loads ~/.claude instructions and skills into a free model's context and appends
# the nearest CLAUDE.md to every file it reads under .claude/, so `-D pointer` would not be pointer;
# `--pure` keeps user and project plugins, which run outside the permission config, off.
export OPENCODE_DISABLE_CLAUDE_CODE=1

# The seat's decisions live in tools/opencode_seat.py, computed from facts; this file owns the run.
OC_SEAT="$SC_ROOT/tools/opencode_seat.py"

oc_ensure_output() {
  [ -n "${OUTPUT:-}" ] && return 0
  OUTPUT="$(python3 "$OC_SEAT" ensure-output "$1")"
}

oc_preparse_refusal() {
  echo "$1" >&2
  if [ -n "$SC_RECORD" ] && [ -z "${SIDECAR_DETACHED:-}" ]; then
    sc_pid_line "$$" > "${SC_RECORD}.pid" 2>/dev/null || :
    oc_ensure_output 2
    sc_write_durable_files 2
  fi
  exit 2
}

# oc_validate_flags <allowed-value-flags> <allowed-switches> "$@"
oc_validate_flags() {
  local out
  if ! out="$(python3 "$OC_SEAT" validate-flags "$1" "$2" "${@:3}")"; then
    oc_preparse_refusal "$out"
  fi
  [ -z "$out" ] || eval "$out"
}

oc_bin() {
  if [ -n "${OPENCODE_BIN:-}" ]; then printf '%s' "$OPENCODE_BIN"; return 0; fi
  command -v opencode
}

oc_native() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -am "$1"; else realpath -m "$1"; fi
}

# The route and the served id ride the launch's one registry-facts read (`sc_load_facts`, through
# `sc_resolve_model`), so this only refuses another route: resolving the row again here was the
# same fact answered twice.
oc_upstream() {
  case "$SC_ROUTE" in opencode-cli) printf '%s' "$SC_UPSTREAM" ;;
    *) sc_die 2 "[sidecar] $SC_MODEL is on transport ${SC_ROUTE:-unknown}, not opencode-cli" ;; esac
}

# The live catalog is the authority for price and variants: a row whose upstream id is absent, priced
# above zero, or asked for a variant it does not serve refuses before any model call.
oc_catalog_gate() {
  local listing rc
  if [ -n "${SC_EFFORT:-}" ] && [ "$SC_EFFORT" != none ] && ! timeout 30 "$SC_BIN" run --help < /dev/null 2>&1 | grep -q -- '--variant'; then
    echo "-e $SC_EFFORT refused: this opencode CLI has no --variant flag" >&2
    return 2
  fi
  listing="$(mktemp)"
  local attempt=1 delay waits
  read -ra waits <<< "${SIDECAR_CATALOG_LOCK_WAITS:-2 5}"
  while :; do
    timeout 30 "$SC_BIN" models opencode --verbose < /dev/null > "$listing" 2>&1
    rc=$?
    if [ "$rc" -eq 0 ] || ! grep -qF 'database is locked' "$listing" || [ "$attempt" -ge 3 ]; then
      break
    fi
    delay="${waits[attempt - 1]:-${waits[0]:-2}}"
    sleep "$delay"
    attempt=$((attempt + 1))
  done
  python3 "$OC_SEAT" catalog "$(sc_to_native "$listing")" "$SC_UPSTREAM" \
    "$([ "${SC_EFFORT:-}" = none ] && printf '' || printf '%s' "${SC_EFFORT:-}")" "$rc"
  rc=$?
  rm -f "$listing"
  return "$rc"
}

# oc_permission_config <agent> <allowed-csv> <root> <extra-paths-joined-by-|> <forbidden-trees-joined-by-|>
# -> the CLI config JSON. Every denial is a pattern rule over `*` and `**`; a bare "deny" drops the
# tool from the request. Without a root the policy is the read-only one. With a root, edit and bash are
# admitted only as the rules below confine them; bash rules resolve last-match-wins, so the later
# group overrides the earlier. The forbidden trees come from the project's `adaptation.json`.
oc_permission_config() {
  python3 "$OC_SEAT" permission-config "$1" "$2" "${3:-}" "${4:-}" "${5:-}"
}

# oc_seat_policy -> the seat's drops, the CLI permission names this job may use and the agent that takes
# them. A kind that holds Bash only as a read-only grant loses the shell: no .claude/hooks run in the CLI,
# so it cannot make Bash read-only (`gate` keeps Bash because running commands is its job; `author` and
# `arm` write). The run profile keeps the built-ins it launched with, lists no servers, and names the drops.
oc_seat_policy() {
  local out
  if ! out="$(printf '%s' "$SC_TOOL_PROFILE" | python3 "$OC_SEAT" seat-policy "$SC_SHAPE" \
      "${SC_RESOLVED_BUILTINS:-}" "${SC_DISALLOWED:-}" "$SC_ROOT/guards/tool_profiles.json")"; then
    sc_die 2 "$out"
  fi
  eval "$out"
}

# oc_precheck -> the refusals between flag parsing and tool resolution (the served kinds, `-B` only on
# `arm`, the reviewer's schema, and the paths a later stage reads).
oc_precheck() {
  local out
  if ! out="$(python3 "$OC_SEAT" precheck "${SC_SHAPE:-}" "${SC_BASE_BUILTINS:-}" "${SC_SCHEMA_FILE:-}" \
      "$SC_WORKDIR" ${SC_CONTEXT_FILES[@]+"${SC_CONTEXT_FILES[@]}"})"; then
    sc_die 2 "$out"
  fi
}

# A write shape is confined by permission rules alone, so it never runs in the checkout that holds this
# launcher, where the hooks and the owner's uncommitted work live.
oc_refuse_own_checkout() {
  case ",$OC_ALLOWED," in *,edit,*|*,bash,*) ;; *) return 0 ;; esac
  local mine theirs
  mine="$(git -C "$SC_ROOT" rev-parse --show-toplevel 2>/dev/null)" || return 0
  theirs="$(git -C "$SC_WORKDIR" rev-parse --show-toplevel 2>/dev/null)" || return 0
  [ "$(oc_native "$mine" | tr '[:upper:]' '[:lower:]')" != "$(oc_native "$theirs" | tr '[:upper:]' '[:lower:]')" ] ||
    sc_die 2 "-G $SC_SHAPE refused: -d is this launcher's own checkout ($theirs); a write shape needs a cell root or a linked worktree because no .claude/hooks run in the CLI"
}

# Reads the CLI's own resolved agent and fails closed unless every tool it offers resolves to the
# intended action: the approved set allows, everything else denies, and no tool is dropped from the
# request (a dropped tool is what draws the free tier's 403).
oc_permission_gate() {
  local resolved rc
  resolved="$(mktemp)"
  OPENCODE_CONFIG_CONTENT="$OC_CONFIG" timeout 30 "$SC_BIN" debug agent "$OC_AGENT" --pure < /dev/null > "$resolved" 2>&1
  rc=$?
  python3 "$OC_SEAT" permission-gate "$(sc_to_native "$resolved")" "$rc" "$OC_ALLOWED" "$OC_ROOT" "$OC_EXTRAS" "$OC_FORBIDDEN"
  rc=$?
  rm -f "$resolved"
  return "$rc"
}

# oc_attest <raw-events> <message-file> <path> <snapshot> [<path> <snapshot>...] -> prints the attested usage,
# or fails naming the gap. The export proves what the event stream cannot: the model that served every
# assistant turn, the agent that ran (a missing agent silently becomes `build`), that the stdin message
# arrived verbatim, and that each attached file reached the model whole. A file is matched by its path
# and compared with its snapshot taken before the run.
oc_attest() {
  local raw="$1" message="$2" sid exported rc
  shift 2
  sid="$(python3 "$OC_SEAT" session-id "$(sc_to_native "$raw")")"
  [ -n "$sid" ] || { echo 'CLI event log carries no sessionID to attest' >&2; return 1; }
  exported="$(mktemp)"
  if ! timeout 30 "$SC_BIN" export "$sid" --pure < /dev/null > "$exported" 2>/dev/null; then
    rm -f "$exported"; echo "CLI export failed for $sid" >&2; return 1
  fi
  local natives=() file
  for file in "$@"; do natives+=("$(oc_native "$file")"); done
  python3 "$OC_SEAT" attest "$(sc_to_native "$exported")" "$SC_UPSTREAM" "$OC_AGENT" "$(sc_to_native "$message")" ${natives[@]+"${natives[@]}"}
  rc=$?
  rm -f "$exported"
  return "$rc"
}

oc_parse() {
  OC_MODE="$1" OC_ROOT="$OC_ROOT" OC_EXTRAS="$OC_EXTRAS" OC_RAW="$(sc_to_native "$SC_RAW_TMP")" OC_SCHEMA="$(sc_to_native "$SC_SCHEMA_FILE")" \
  OC_PROMPT="$(sc_to_native "$SC_PROMPT_TMP")" OC_ATTESTED="$OC_ATTESTED" OC_ATTEST_ERROR="$OC_ATTEST_ERROR" \
  OC_RC="$rc" OC_RATE_LIMIT="$(sc_to_native "$SC_RAW_TMP.ratelimit")" OC_RESCUE_LOG="$(sc_to_native "$OC_RESCUE_LOG")" OC_RESCUE_MSG="$(sc_to_native "$OC_RESCUE_MSG")" python3 "$OC_SEAT" parse
}

# oc_stream <raw-out> <stream> <pid-file> <hit-file>: the tail of oc_run's pipeline. It copies the CLI's
# output to <raw-out> and <stream>, except the CLI's own log lines (`--print-logs`), which only matter here.
# The free tier answers a rate-limited model with HTTP 429 and the CLI then retries 3 times and hangs with no
# stdout and no exit, so an ERROR log line carrying `Rate limit exceeded` or `AI_RetryError` is written to
# <hit-file> and the CLI process in <pid-file> is stopped at once.
oc_stream() {
  local raw="$1" stream="$2" pidfile="$3" hit="$4" line
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      'timestamp='*' level=ERROR '*'Rate limit exceeded'*|'timestamp='*' level=ERROR '*AI_RetryError*)
        printf '%s\n' "$line" > "$hit"
        kill "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null
        break ;;
      'timestamp='*' level='*) ;;
      *) printf '%s\n' "$line" | tee -a "$raw" >> "$stream" ;;
    esac
  done
}

# oc_run <message-file> <raw-out> <cwd> <timeout> <progress-stream-or-empty> <session-or-empty> <attachment...>
# The message rides stdin: a model that treats attached files as untrusted data still takes the brief
# as the user's own words, and stdin has no command-line length limit. A session resumes the CLI session
# with that id; its events append to <raw-out>, and attachments ride only the first call. A rate-limited
# model ends the run (oc_stream), cools its free-pool member, and returns 1.
oc_run() {
  local message="$1" raw="$2" cwd="$3" limit="$4" stream="${5:-/dev/null}" session="${6:-}" file
  shift 6
  local attach=() resume=()
  for file in "$@"; do attach+=(--file "$(oc_native "$file")"); done
  [ -z "$session" ] || resume=(--session "$session")
  local variant=()
  [ -z "${SC_EFFORT:-}" ] || [ "$SC_EFFORT" = none ] || variant=(--variant "$SC_EFFORT")
  local pidfile="$raw.clipid" hit="$raw.ratelimit" status
  rm -f "$hit"
  # The run hosts no Claude hooks; these markers let the test entry points (WideRunGuard.ps1) tell a delegate's run.
  local brief_abs=""
  [ -z "${SC_PROMPT_FILE:-}" ] || brief_abs="$(sc_prompt_file_abs)"
  # opencode has no per-command shell prefix, so a bench arm runs its whole tree below normal: its API time
  # then carries machine load, and the record says so (workPriority: tree). Like lib/below_normal_shell.sh, the
  # tree moves to nice 10 (below normal), never a relative +10 that takes a below-normal caller to idle.
  local nice=()
  [ -z "${BENCH_ARM:-}" ] || { nice=(nice -n "$(sc_below_normal_nice)"); SC_WORK_PRIORITY=tree; }
  ( cd "$cwd" && printf '%s' "$BASHPID" > "$pidfile" && export CLAUDE_CODE_SIDECAR="$SC_TRANSPORT" \
      ${brief_abs:+CLAUDE_CODE_SIDECAR_PROMPT_FILE="$brief_abs"} && OPENCODE_CONFIG_CONTENT="$OC_CONFIG" exec ${limit:+timeout "$limit"} ${nice[@]+"${nice[@]}"} "$SC_BIN" run --pure \
      --print-logs --log-level DEBUG --agent "$OC_AGENT" --model "opencode/$SC_UPSTREAM" --format json \
      ${variant[@]+"${variant[@]}"} ${resume[@]+"${resume[@]}"} ${attach[@]+"${attach[@]}"} < "$message" 2>&1 ) | oc_stream "$raw" "$stream" "$pidfile" "$hit"
  status=$?
  if [ -s "$hit" ]; then
    python3 "$SC_ROOT/tools/free_pool.py" cool "$SC_UPSTREAM" > /dev/null 2>&1 || echo "[sidecar] could not cool the free-pool member $SC_UPSTREAM" >&2
    echo "[sidecar] $SC_UPSTREAM answered a rate limit; the run was ended and the member cooled" >&2
    return 1
  fi
  return "$status"
}

# oc_watch_stall <progress-file>: the shared watchdog's signal (lib/sidecar_common.sh §stall watchdog) for a
# CLI whose events all land in the progress file: silence past SC_STALL_SEC appends one `stalled` journal row,
# the next event appends `resumed`, and the run itself is never ended. Runs until killed.
oc_watch_stall() {
  local progress="$1" last idle stalled=0
  while sleep "$SC_WATCH_POLL_SEC"; do
    last="$(stat -c %Y "$progress" 2>/dev/null)" || continue
    idle=$(( $(date +%s) - last ))
    if [ "$idle" -ge "$SC_STALL_SEC" ]; then
      if [ "$stalled" = 0 ]; then sc_journal stalled "idle=$idle"; stalled=1; fi
    elif [ "$stalled" = 1 ]; then
      sc_journal resumed "idle=$idle"
      stalled=0
    fi
  done
}

if [ "${1:-}" = '--check' ]; then
  oc_validate_flags '-m' '-A -U -W' "${@:2}"
  sc_check_model_override "$@"
  sc_resolve_model
  sc_gate_availability
  SC_BIN="$(oc_bin)" || { echo 'UNAVAILABLE (opencode CLI missing)'; exit 4; }
  SC_UPSTREAM="$(oc_upstream)" || exit 2
  OC_CONFIG="$(oc_permission_config "$OC_AGENT" "$OC_ALLOWED" "" "" "")"
  oc_catalog_gate || { echo "UNAVAILABLE (catalog gate refused $SC_UPSTREAM)"; exit 3; }
  oc_permission_gate || { echo 'UNAVAILABLE (permission probe failed)'; exit 3; }
  sc_gate_band
  sc_gate_capacity
  SC_CHECK_MODE=1 sc_gate_price_window
  # Admission is request-free; the actual launch attests the served session after its call.
  printf 'OK (model=opencode/%s agent=%s cli=opencode run; no model request)\n' "$SC_UPSTREAM" "$OC_AGENT"
  exit 0
fi

oc_validate_flags '-m -e -t -l -d -f -R -P -G -S -D -C -x -p -T -Z -B' '-X -A' "$@"
sc_parse_flags "$@"
sc_on_exit 'oc_ensure_output "$rc"'
shift "$SC_SHIFT"
[ "${1:-}" != '--' ] || shift
sc_read_prompt "$@"
sc_validate_enums
# This seat always puts its own preamble before the brief, so it cannot deliver a reader the brief and its inputs alone.
[ "$SC_DISCLOSURE" != none ] || sc_die 2 "-D none is not served on this seat: it prefaces every brief with its own preamble (a clean reader runs on a Claude-client launcher)"
case "${SC_STALL_SEC:-}" in ''|*[!0-9]*) sc_die 2 "-Z needs a whole number of seconds" ;; esac

oc_precheck
sc_resolve_tools
oc_seat_policy
# A job seat_policy scoped (a write shape, or an edit or bash grant) is confined by permission rules rooted at `-d`.
OC_SCOPED=0
[ "$OC_AGENT" != sidecar-scoped ] || OC_SCOPED=1
if [ "$OC_SCOPED" = 1 ]; then
  OC_ROOT="$(oc_native "$SC_WORKDIR")"
  oc_refuse_own_checkout
  # The project's own off-limits trees (`adaptation.json` `seat_forbidden_trees`), one per line. An unset key
  # is no tree denied; a config the reader could not read is a refusal, never an empty list: this is the seat's
  # confinement, so its failure denies the launch (the reader names the file on stderr).
  OC_FORBIDDEN="$(python3 "$SC_ROOT/tools/adaptation.py" get seat_forbidden_trees)" \
    || sc_die 2 "seat_forbidden_trees unreadable: refusing to launch a scoped seat with no tree denied"
  OC_FORBIDDEN="${OC_FORBIDDEN//$'\n'/|}"
  OC_EXTRAS=""
  for file in "$SC_PROMPT_FILE" "$SC_SCHEMA_FILE" ${SC_CONTEXT_FILES[@]+"${SC_CONTEXT_FILES[@]}"}; do
    [ -z "$file" ] || OC_EXTRAS="${OC_EXTRAS:+$OC_EXTRAS|}$(oc_native "$file")"
  done
  IFS='|' read -ra staged <<< "${BENCH_ARM_INPUT_FILES:-}"
  for file in ${staged[@]+"${staged[@]}"}; do
    [ -z "$file" ] || OC_EXTRAS="${OC_EXTRAS:+$OC_EXTRAS|}$(oc_native "$file")"
  done
fi
[ -z "$SC_SCHEMA_FILE" ] || python3 "$OC_SEAT" schema-check "$(sc_to_native "$SC_SCHEMA_FILE")" || exit 2
sc_resolve_model
sc_gate_availability
SC_BIN="$(oc_bin)" || sc_die 4 'opencode CLI missing'
sc_gate_band
sc_gate_capacity
sc_gate_price_window
sc_admit_launch
sc_validate_effort
SC_UPSTREAM="$(oc_upstream)" || exit 2
OC_CONFIG="$(oc_permission_config "$OC_AGENT" "$OC_ALLOWED" "$OC_ROOT" "$OC_EXTRAS" "$OC_FORBIDDEN")"
oc_catalog_gate || exit 2
oc_permission_gate || exit 3

SC_PROMPT_TMP="$(mktemp)"
SC_RAW_TMP="$(mktemp)"
sc_on_exit 'rm -f "$SC_PROMPT_TMP" "$SC_RAW_TMP" "$SC_RAW_TMP.clipid" "$SC_RAW_TMP.ratelimit" 2>/dev/null || :'
{
  printf 'Repository root: %s\n\n' "$(oc_native "$SC_WORKDIR")"
  if [ "$OC_SCOPED" = 1 ]; then
    # The arm guard's `## condensed` section alone, then this seat's own confinement note. `arm` is a
    # benchmark kind whose prompt is a measured frame, so `guard_text.py` assembles no `common` chain
    # here: the section read keeps one home and the same bytes.
    printf '# OpenCode CLI Arm Preamble\n\n%s\n\nThis run has no hooks. A permission config confines every tool call to the directory named on the first line of this message and to the staged input files; a call outside them is refused at execution, and each attempt is logged.\n' \
      "$(python3 "$SC_ROOT/tools/guard_text.py" --section arm condensed)" || sc_die 2 "arm preamble unreadable from guards/arm.md"
  else cat "$SC_ROOT/reference/opencode_run_preamble.md"; fi
  printf '\n'
  if [ -n "$SC_SCHEMA_FILE" ]; then
    printf 'Return ONLY one JSON object that matches the attached schema: no markdown fence, no prose.\n\n'
  fi
  printf '%s\n' "$SC_PROMPT"
} > "$SC_PROMPT_TMP"

OC_FILES=()
[ -z "$SC_SCHEMA_FILE" ] || OC_FILES+=("$SC_SCHEMA_FILE")
# `full` attaches what Claude Code loads: CLAUDE.md, then each file its `@` lines import, in order.
if [ "$SC_DISCLOSURE" = full ]; then
  sc_claude_chain
  OC_FILES+=(${SC_CLAUDE_CHAIN[@]+"${SC_CLAUDE_CHAIN[@]}"})
fi
OC_FILES+=(${SC_CONTEXT_FILES[@]+"${SC_CONTEXT_FILES[@]}"})

# Attestation checks the bytes each attachment held at launch, so a file a peer rewrites mid-run
# (the live CLAUDE.md) cannot fail it. Each pair is the path the CLI was given, then its snapshot.
OC_SNAP_DIR="$(mktemp -d)"
sc_on_exit 'rm -rf "$OC_SNAP_DIR" 2>/dev/null || :'
OC_PAIRS=()
for file in ${OC_FILES[@]+"${OC_FILES[@]}"}; do
  snap="$OC_SNAP_DIR/${#OC_PAIRS[@]}"
  cp "$file" "$snap" || sc_die 2 "attached file unreadable: $file"
  # The CLI's read tool cuts a line past 2000 chars, a file past 2000 lines or 51200 bytes (its binary's
  # read caps), so such a file can never attest: refuse it before any model call.
  over="$(python3 "$OC_SEAT" read-cap "$(sc_to_native "$snap")")"
  [ -z "$over" ] || sc_die 2 "attached file exceeds the opencode read caps, so it would reach the model cut: $file: $over"
  OC_PAIRS+=("$file" "$snap")
done

[ -z "$SC_PROGRESS" ] || : > "$SC_PROGRESS"
SC_RUN_STARTED=1
if [ -n "$SC_RECORD" ] && [ -n "$SC_PROGRESS" ] && [ "${SC_STALL_SEC:-0}" -gt 0 ]; then
  # Its streams are closed: the kill below ends the subshell, not the `sleep` it waits on, which held the
  # caller's stdout and stderr open for up to one poll after the launcher exited. It writes only the journal.
  oc_watch_stall "$SC_PROGRESS" < /dev/null > /dev/null 2>&1 &
  OC_STALL_PID=$!
  sc_on_exit 'kill "$OC_STALL_PID" 2>/dev/null'
fi
oc_run "$SC_PROMPT_TMP" "$SC_RAW_TMP" "$SC_WORKDIR" "$SC_TIMEOUT" "$SC_PROGRESS" "" ${OC_FILES[@]+"${OC_FILES[@]}"}
rc=$?
OC_ATTESTED=""
OC_ATTEST_ERROR=""
# A schema failure or an empty final turn resumes the same CLI session, once per kind. `oc_parse judge`
# names the rescue, or prints an empty kind when none applies.
OC_RESCUE_LOG="$(mktemp)"
OC_RESCUE_MSG="$(mktemp)"
sc_on_exit 'rm -f "$OC_RESCUE_LOG" "$OC_RESCUE_MSG" 2>/dev/null || :'
while [ "$rc" -eq 0 ]; do
  IFS=$'\x1f' read -r kind session detail <<< "$(oc_parse judge)"
  [ -n "$kind" ] || break
  printf '%s\t%s\n' "$kind" "$detail" >> "$OC_RESCUE_LOG"
  oc_run "$OC_RESCUE_MSG" "$SC_RAW_TMP" "$SC_WORKDIR" "$SC_TIMEOUT" "$SC_PROGRESS" "$session"
  rc=$?
done
[ "$rc" -eq 124 ] && echo "opencode CLI timed out after ${SC_TIMEOUT}s" >&2
if [ "$rc" -eq 0 ]; then
  OC_ATTEST_ERR_TMP="$(mktemp)"
  OC_ATTESTED="$(oc_attest "$SC_RAW_TMP" "$SC_PROMPT_TMP" ${OC_PAIRS[@]+"${OC_PAIRS[@]}"} 2>"$OC_ATTEST_ERR_TMP")" \
    || { OC_ATTEST_ERROR="attestation failed: $(tail -c 400 "$OC_ATTEST_ERR_TMP")"; rc=1; }
  rm -f "$OC_ATTEST_ERR_TMP"
fi
OUTPUT="$(oc_parse result)"
[ -n "$OUTPUT" ] || OUTPUT='{"type":"result","result":"CLI produced no parseable result","structured_output":null,"is_error":true}'
SC_RUN_FINISHED=1
# One Python reads the three fields the tail needs (the attested model, the envelope's is_error and its
# engagement), each empty when its own JSON does not parse: a Python start costs 0.1 s, and three ran here.
# The envelope goes in on stdin, which an environment variable cannot carry past the Windows size limit.
OC_TAIL="$(printf '%s' "$OUTPUT" | OC_ATT="$OC_ATTESTED" python3 -c 'import json, os, sys
def load(text):
    try:
        return json.loads(text)
    except ValueError:
        return None
def field(doc, key, default, kind=str):
    try:
        return kind(doc.get(key, default))
    except (AttributeError, TypeError, ValueError):
        return ""
att = os.environ.get("OC_ATT", "")
model = field(load(att), "model", "") if att.strip() else ""
envelope = load(sys.stdin.read())
print("%s|%s|%s" % (model, field(envelope, "is_error", True, int), field(envelope, "engagement", "unproven")))')"
IFS='|' read -r SC_ATTESTED_MODEL OC_IS_ERROR OC_ENGAGEMENT <<< "$OC_TAIL"
if [ "$rc" -eq 0 ] && [ "$OC_IS_ERROR" = 1 ]; then rc=1; fi
printf '%s\n' "$OUTPUT"
[ -z "$SC_PROGRESS" ] || printf '%s\n' "$OUTPUT" >> "$SC_PROGRESS"
sc_write_record "$OUTPUT" "$rc"
if [ -n "$SC_RECORD" ] && [ -f "$SC_RECORD" ]; then
  OC_ENGAGEMENT="$OC_ENGAGEMENT" \
    OC_RECORD="$(sc_to_native "$SC_RECORD")" python3 - <<'PY'
import json, os, pathlib
path = pathlib.Path(os.environ['OC_RECORD'])
data = json.loads(path.read_text(encoding='utf-8'))
data['engagement'] = os.environ['OC_ENGAGEMENT']
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
PY
fi
exit "$rc"
