#!/usr/bin/env bash
# Proof that disclosure follows the kind in lib/sidecar_common.sh (guards/tool_profiles.json `kinds`):
#   1. scout, reviewer, author and judge are full: the parser leaves the row's tier;
#   2. -D refuses on every kind ("disclosure follows the kind: pass -G <kind>"), the row's own tier included;
#   3. the one exception is -G arm, whose row has no disclosure: the caller's -D is required and kept;
#   4. what reaches the child: tier `none` appends the named context files and nothing else (no autonomy rail, no
#      guard text) and turns the client's auto-memory off; every other tier keeps its rails.
# Each case sources the lib in a fresh subshell so one case's flags cannot leak into the next.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib/sidecar_common.sh"
[ -f "$LIB" ] || { echo "FAIL: lib missing at $LIB"; exit 1; }
fail=0
ran=0

tier_for() {  # flags -> the disclosure tier the parser leaves, or the refusal text
  ( # shellcheck source=../scripts/lib/sidecar_common.sh
    . "$LIB" >/dev/null 2>&1
    sc_parse_flags "$@" >/dev/null 2>&1
    printf '%s' "$SC_DISCLOSURE" )
}

check() {  # $1 label, $2 expected, $3 actual
  ran=$((ran + 1))
  if [ "$3" = "$2" ]; then echo "OK   $1 -> $3"; else echo "FAIL $1: expected $2, got '${3}'"; fail=1; fi
}

refuses() {  # $1 label, rest: flags -> the parser exits 2 naming the kind
  local label="$1" out; shift
  out="$( ( . "$LIB" >/dev/null 2>&1; sc_parse_flags "$@" ) 2>&1; echo "rc=$?" )"
  ran=$((ran + 1))
  case "$out" in
    *"disclosure follows the kind: pass -G <kind>"*"rc=2") echo "OK   $label" ;;
    *) echo "FAIL $label: got '$out'"; fail=1 ;;
  esac
}

cwd_for() {  # flags -> "same" when sc_build_disclosure leaves the run cwd at the checkout, "scratch" otherwise
  local wd; wd="$(mktemp -d)"
  ( . "$LIB" >/dev/null 2>&1
    sc_parse_flags "$@" -m sonnet >/dev/null 2>&1
    SC_WORKDIR="$wd"; SC_MODEL="${SC_MODEL:-claude-sonnet-4-5}"
    sc_build_disclosure >/dev/null 2>&1
    if [ "$SC_RUN_CWD" = "$SC_WORKDIR" ]; then printf same; else printf scratch; fi )
  rm -rf "$wd" 2>/dev/null || :
}

delivered_for() {  # flags -> what sc_build_disclosure appends for one context file: input, autonomy, rails counts
  local wd; wd="$(mktemp -d)"; printf 'Codeword PROBE-INPUT-7731.\n' > "$wd/input.md"
  ( . "$LIB" >/dev/null 2>&1
    sc_parse_flags "$@" -m sonnet -C "$wd/input.md" >/dev/null 2>&1
    SC_WORKDIR="$wd"; SC_MODEL="${SC_MODEL:-claude-sonnet-4-5}"
    sc_build_disclosure >/dev/null 2>&1
    text="$(cat "$SC_APPEND_FILE" 2>/dev/null)"
    printf 'input=%s autonomy=%s rails=%s' "$(printf '%s' "$text" | grep -c 'PROBE-INPUT-7731')" \
      "$(printf '%s' "$text" | grep -c 'You run UNATTENDED')" "$(printf '%s' "$text" | grep -c 'delegate rails')" )
  rm -rf "$wd" 2>/dev/null || :
}

accepts_for() {  # flags -> "accepted" when the launcher's enum check passes them, else "refused"
  ( . "$LIB" >/dev/null 2>&1
    sc_parse_flags "$@" -m sonnet >/dev/null 2>&1
    ( sc_validate_enums ) >/dev/null 2>&1 && printf accepted || printf refused )
}

client_loads_off_for() {  # flags -> the client's own loads the child's environment turns off: auto-memory, CLAUDE.md files
  ( . "$LIB" >/dev/null 2>&1
    sc_parse_flags "$@" -m sonnet >/dev/null 2>&1
    sc_scrub_env >/dev/null 2>&1
    off=""
    case " ${SC_SCRUB[*]} " in *" CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 "*) off="memory" ;; esac
    case " ${SC_SCRUB[*]} " in *" CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 "*) off="$off claude_md" ;; esac
    printf 'off=[%s]' "${off# }" )
}

check "scout is full"            full    "$(tier_for -G scout)"
check "reviewer is full"         full    "$(tier_for -G reviewer)"
check "author is full"           full    "$(tier_for -G author)"
check "judge is full"            full    "$(tier_for -G judge)"
check "bench-score is pointer"   pointer "$(tier_for -G bench-score)"
check "bench-review is bare"     bare    "$(tier_for -G bench-review)"
check "arm keeps the caller's -D" pointer "$(tier_for -G arm -D pointer)"
check "a scout child runs in the checkout"  same    "$(cwd_for -G scout)"
check "bench-review stays in a scratch cwd" scratch "$(cwd_for -G bench-review)"
check "arm with -D bare stays in a scratch cwd" scratch "$(cwd_for -G arm -D bare)"
refuses "scout -D full refuses"       -G scout -D full
refuses "reviewer -D full refuses"    -G reviewer -D full
refuses "author -D pointer refuses"   -G author -D pointer
refuses "judge -D bare refuses"       -G judge -D bare
check "arm keeps -D none through the parser" none "$(tier_for -G arm -D none)"
check "the launcher accepts -D none on an arm" accepted "$(accepts_for -G arm -D none)"
check "the launcher still refuses a tier outside the family" refused "$(accepts_for -G arm -D nothing)"
check "arm with -D none stays in a scratch cwd" scratch "$(cwd_for -G arm -D none)"
check "none delivers the input file alone"   "input=1 autonomy=0 rails=0" "$(delivered_for -G arm -D none)"
check "bare keeps the autonomy rail and the guard text" "input=1 autonomy=1 rails=1" "$(delivered_for -G arm -D bare)"
check "full keeps the autonomy rail, its guards come from the hook" "input=1 autonomy=1 rails=0" "$(delivered_for -G scout)"
check "none turns the client's auto-memory and CLAUDE.md loads off" "off=[memory claude_md]" "$(client_loads_off_for -G arm -D none)"
check "bare leaves the client's loads on" "off=[]" "$(client_loads_off_for -G arm -D bare)"
check "scout leaves the client's loads on" "off=[]" "$(client_loads_off_for -G scout)"
refuses "scout -D none refuses"       -G scout -D none

[ "$ran" -eq 25 ] || { echo "FAIL expected 25 cases, ran $ran"; fail=1; }
[ "$fail" = 0 ] && echo "PASS test_sidecar_disclosure_default" || echo "FAIL test_sidecar_disclosure_default"
exit "$fail"
