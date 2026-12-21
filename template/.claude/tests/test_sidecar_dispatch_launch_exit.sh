#!/usr/bin/env bash
# sc_dispatch_launch passes the preflight hook's own exit code through: the hook returns its --check's refusal
# code (5 band, 10 capacity, 11 peak, 16 endpoint down, ...) or 2 for a refusal it made itself. Only a hook crash
# (python exit 1) becomes 2 here. Stubs the hook in a temp SC_ROOT; sources the real lib.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -W 2>/dev/null || pwd)"
LIB="$HERE/../scripts/lib/sidecar_common.sh"
pass=0; fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; pass=$((pass+1)); else echo "FAIL $1: got $2, want $3"; fail=$((fail+1)); fi; }

run_with_hook_exit() {
  local code="$1" root
  root="$(mktemp -d)"
  mkdir -p "$root/hooks"
  printf 'import sys\nsys.exit(%s)\n' "$code" > "$root/hooks/sidecar_dispatch_context.py"
  (
    # shellcheck disable=SC1090
    source "$LIB" >/dev/null 2>&1
    SC_ROOT="$root"; SC_INVOKED_LAUNCHER="$root/launcher.sh"; SC_MODEL=m; SC_DISPATCH_CHECKED=0
    sc_dispatch_launch >/dev/null 2>&1
    exit 0
  )
  local rc=$?
  rm -rf "$root"
  echo "$rc"
}

check "hook exit 0 passes" "$(run_with_hook_exit 0)" 0
check "capacity refusal keeps 10" "$(run_with_hook_exit 10)" 10
check "peak refusal keeps 11" "$(run_with_hook_exit 11)" 11
check "endpoint down keeps 16" "$(run_with_hook_exit 16)" 16
check "band refusal keeps 5" "$(run_with_hook_exit 5)" 5
check "hook's generic refusal keeps 2" "$(run_with_hook_exit 2)" 2
check "a hook crash becomes 2" "$(run_with_hook_exit 1)" 2

echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
