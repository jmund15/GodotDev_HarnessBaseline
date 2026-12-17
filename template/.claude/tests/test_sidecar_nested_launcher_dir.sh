#!/usr/bin/env bash
# A launcher resolves its own lib from its own file, not from an inherited SC_LAUNCHER_DIR.
#
# A sidecar child inherits its parent launcher's environment. The parent's own run exports
# SC_LAUNCHER_DIR, so a nested launch from that child used to source the PARENT's lib: the
# main checkout's tool table and guards, while the child worked in its own `-d` worktree.
# The parent's own export now carries SC_LAUNCHER_DIR_RUN (the same value). A launcher treats
# SC_LAUNCHER_DIR as inherited when it equals SC_LAUNCHER_DIR_RUN, and as a deliberate caller
# override otherwise. Snapshot runs (under sidecar-snapshots/) keep the value the re-exec passes.
#
# Each case runs the REAL launcher file through the REAL lib with `-X` and no `-R`, so the
# run stops in sc_reexec_snapshot before any spawn. `bash -x` prints the first `. <file>` the
# launcher sources, which names the lib or entry it resolved from: that is the observable.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS="$(cd "$HERE/../scripts" && pwd)"
[ -f "$SCRIPTS/lib/sidecar_common.sh" ] || { echo "FAIL: lib missing"; exit 1; }
fail=0
ran=0
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

LAUNCHERS="deepseek_sidecar.sh codex_proxy_sidecar.sh opencode_sidecar.sh anthropic_sidecar.sh anthropic_console_sidecar.sh anthropic_console_secondary_sidecar.sh anthropic_secondary_sidecar.sh"

# A parent tree: copies of the launchers and lib stand in for the main checkout.
PARENT="$WORK/parent/scripts"
mkdir -p "$PARENT/lib" && cp "$SCRIPTS/lib/sidecar_common.sh" "$PARENT/lib/"
for n in $LAUNCHERS; do cp "$SCRIPTS/$n" "$PARENT/"; done
PARENT="$(cd "$PARENT" && pwd)"

# The directory of the first file the launcher sources, from its xtrace.
sourced_dir() {  # $1 = launcher, rest = env assignments
  local launcher="$1"; shift
  # Start from a clean launcher environment: this proof's own shell may be a sidecar child that
  # carries a parent's SC_* values, and a case must set exactly the environment it names.
  env -u SC_LAUNCHER_DIR -u SC_LAUNCHER_DIR_RUN -u SC_SNAPSHOT_OF -u SC_INVOKED_LAUNCHER \
      -u SIDECAR_DETACHED -u SC_DISPATCH_CHECKED "$@" \
      bash -x "$launcher" -l nested -X -D pointer -G arm > "$WORK/trace.txt" 2>&1
  local src
  src="$(grep -m1 '^+ \. ' "$WORK/trace.txt" | sed 's/^+ \. //' | tr -d "'\"")"
  # A lib source reports its scripts dir (lib/ is one level down); an entry reports its own dir.
  src="${src%/*}"
  [ "${src##*/}" = lib ] && src="${src%/*}"
  printf '%s' "$src"
}

check() {  # name expected actual
  ran=$((ran + 1))
  if [ "$3" = "$2" ]; then echo "OK   $1 -> '$3'"; else echo "FAIL $1: expected '$2', got '$3'"; fail=1; fi
}

# RED on the real input: the parent's own run exports what it exports (SC_LAUNCHER_DIR and its
# run marker, SC_SNAPSHOT_OF, SIDECAR_DETACHED), then each real launcher runs from inside it.
for n in $LAUNCHERS; do
  check "nested $n inherits parent env: resolves its OWN dir" "$SCRIPTS" \
    "$(sourced_dir "$SCRIPTS/$n" SC_LAUNCHER_DIR="$PARENT" SC_LAUNCHER_DIR_RUN="$PARENT" \
        SC_SNAPSHOT_OF="$PARENT/$n" SC_INVOKED_LAUNCHER="$PARENT/$n" SIDECAR_DETACHED=1)"
done

# Same inherited dir without the run marker: a launcher must not guess, so the value is honored
# as a caller override. This is the shape a proof uses to point a launcher copy at a lib.
check "caller override SC_LAUNCHER_DIR (no run marker) is honored" "$PARENT" \
  "$(sourced_dir "$SCRIPTS/deepseek_sidecar.sh" SC_LAUNCHER_DIR="$PARENT")"

# A snapshot run: the re-exec runs the copy under sidecar-snapshots/ and passes SC_LAUNCHER_DIR.
mkdir -p "$WORK/sidecar-snapshots" && cp "$SCRIPTS/deepseek_sidecar.sh" "$WORK/sidecar-snapshots/deepseek_sidecar.$$.sh"
check "snapshot run honors the lib dir its re-exec passed" "$SCRIPTS" \
  "$(sourced_dir "$WORK/sidecar-snapshots/deepseek_sidecar.$$.sh" SC_LAUNCHER_DIR="$SCRIPTS" \
      SC_SNAPSHOT_OF="$SCRIPTS/deepseek_sidecar.sh" SIDECAR_DETACHED=1)"

# A clean environment: the launcher resolves its own dir.
check "clean environment resolves its own dir" "$SCRIPTS" "$(sourced_dir "$SCRIPTS/deepseek_sidecar.sh")"

[ "$ran" -ge 4 ] || { echo "FAIL expected >= 4 cases, ran $ran"; fail=1; }
[ "$fail" = 0 ] && echo "PASS test_sidecar_nested_launcher_dir" || echo "FAIL test_sidecar_nested_launcher_dir"
exit "$fail"
