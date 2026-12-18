#!/usr/bin/env python3
"""Proof: tests/lib/tick.sh gives a shell proof an idle wait whose writer never outlives the proof.

A tick that reads end-of-file returns at once, so every poll loop built on it spins; a writer that outlives its
proof leaks a process per run. Each case sources the helper in a real Git Bash, because the subject is that
process's lifetime.
Run: python3 .claude/tests/test_tick.py
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "hooks"))
import _msys  # noqa: E402

HELPER = (HERE / "lib" / "tick.sh").as_posix()
FAILS = []
# The proof shell: source the helper, read the writer's pid, then read fd 9 in the shell and in a child.
PROOF = ('[ -n "${2:-}" ] && PATH="$(cygpath -u "$2" 2>/dev/null || printf %s "$2"):$PATH"\n'
         '. "$1"; echo "writer=$!"\n'
         'read -t 0.2 -u 9; echo "rc=$?"\n( read -t 0.2 -u 9; echo "sub=$?" )\n')
# Waits for the writer to end, with a give-up budget far past the one-second check either writer makes; a
# writer still alive at the budget is ended here so a red run leaks nothing.
GONE = ('for _ in $(seq 1 120); do kill -0 "$1" 2>/dev/null || { echo gone; exit 0; }; sleep 0.25; done\n'
        'kill "$1" 2>/dev/null; echo alive\n')


def check(ok, label):
    print(("  PASS  " if ok else "  FAIL  ") + label)
    if not ok:
        FAILS.append(label)


def bash(script, *args):
    # Output goes to a file, never a pipe: a writer that outlived the shell would hold a pipe open, and the
    # case would wait on it instead of deciding.
    with tempfile.TemporaryFile() as out:
        subprocess.run([_msys.bash(), "-c", script, "proof", *args], stdout=out, stderr=subprocess.STDOUT,
                       stdin=subprocess.DEVNULL, timeout=120)
        out.seek(0)
        return out.read().decode("utf-8", "replace")


def run_case(name, stub_dir=""):
    out = bash(PROOF, HELPER, stub_dir)
    fields = dict(re.findall(r"^(writer|rc|sub)=(\S*)", out, re.M))
    # read -t answers above 128 on a timeout and 1 on end-of-file.
    idle = all(fields.get(k, "").isdigit() and int(fields[k]) > 128 for k in ("rc", "sub"))
    check(idle, "%s: a tick in the proof shell and in a child it starts waits out its time, never reading "
                "end-of-file (%s)" % (name, out.strip()[-200:]))
    writer = fields.get("writer", "")
    ended = writer.isdigit() and bash(GONE, writer).strip() == "gone"
    check(ended, "%s: the writer (pid %s) ends once the proof shell exits" % (name, writer or "none"))


# A child that outlives the proof shell waits until the writer is gone, then ticks twice and records how long
# that took in microseconds. Load only lengthens a wait, so the floor below is safe on a crowded machine.
OUTLIVED = ('. "$1"; w=$!\n'
            '( while kill -0 "$w" 2>/dev/null; do sleep 0.2; done\n'
            '  s=${EPOCHREALTIME//[.,]/}; tick 0.2; tick 0.2; e=${EPOCHREALTIME//[.,]/}\n'
            '  echo "$((e - s))" > "$2.tmp"; mv "$2.tmp" "$2" ) &\n')


def case_outlived_writer(raw):
    mark = Path(raw) / "late"
    bash(OUTLIVED, HELPER, mark.as_posix())
    waited = bash('for _ in $(seq 1 240); do [ -f "$1" ] && exit 0; sleep 0.25; done; exit 1', mark.as_posix())
    took = mark.read_text(encoding="utf-8").strip() if mark.exists() else ""
    check(took.isdigit() and int(took) >= 350000,
          "a process that outlived its proof, ticking after the writer ended, still waits out each tick instead of "
          "spinning (two 0.2 s ticks took %s us) %s" % (took or "no reading", waited.strip()[-120:]))


def main():
    run_case("tail --pid")
    with tempfile.TemporaryDirectory(prefix="tick ") as raw:
        stub = Path(raw) / "tail"
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        run_case("a tail without --pid", raw)
        case_outlived_writer(raw)
    print("\ntest_tick: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
