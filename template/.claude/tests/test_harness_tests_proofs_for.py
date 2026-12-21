#!/usr/bin/env python3
"""Tests the no-stamp `harness_tests.py --proofs-for` runner mode."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _git_fixture import scratch  # noqa: E402
from _runner_fixture import copy_runner_deps  # noqa: E402

RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "harness_tests.py"


def _run(root: Path, row: str):
    return subprocess.run(
        [sys.executable, str(root / ".claude/scripts/harness_tests.py"), "--proofs-for", row],
        cwd=root, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )


def _case(label, body, row, code, needle=None, extra=None):
    with scratch("harness_proofs_for_") as root:
        scripts = root / ".claude/scripts"
        tests = root / ".claude/tests"
        scripts.mkdir(parents=True)
        tests.mkdir(parents=True)
        (scripts / "harness_tests.py").write_bytes(RUNNER.read_bytes())
        copy_runner_deps(root / ".claude")
        (root / ".claude/skills/project_subsystems").mkdir(parents=True)
        proof = tests / "test_bound.py"
        proof.write_text(body, encoding="utf-8")
        for rel, text in (extra or {}).items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        result = _run(root, row)
        assert result.returncode == code, "%s: exit %d\n%s" % (label, result.returncode, result.stdout)
        if needle:
            assert needle in result.stdout, "%s: missing %r\n%s" % (label, needle, result.stdout)
        assert not (root / ".claude/logs/harness_tests_stamp.json").exists(), "proofs-for wrote stamp"


def _also_case():
    """`--also` takes the same bare names a row stores: a floor proof's lives under `tests/floor`."""
    with scratch("harness_also_") as root:
        (root / ".claude/scripts").mkdir(parents=True)
        (root / ".claude/tests/floor").mkdir(parents=True)
        (root / ".claude/scripts/harness_tests.py").write_bytes(RUNNER.read_bytes())
        copy_runner_deps(root / ".claude")
        (root / ".claude/skills/project_subsystems").mkdir(parents=True)
        (root / ".claude/tests/floor/test_floor_row.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        code = ("import sys; sys.path.insert(0, '.claude/scripts'); import harness_tests as h; "
                "print(h._also_paths('.', ['test_floor_row.py']))")
        out = subprocess.run([sys.executable, "-c", code], cwd=root, text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT).stdout
        assert "test_floor_row.py" in out and "names no proof" not in out, out


def _also_twin_case():
    """`--also` and `--proofs-for` resolve a bare name through one function, so two proofs sharing a name read the
    same on both routes: the several-proofs reason, never the none-held one."""
    with scratch("harness_also_twin_") as root:
        (root / ".claude/scripts").mkdir(parents=True)
        (root / ".claude/tests/floor").mkdir(parents=True)
        (root / ".claude/scripts/harness_tests.py").write_bytes(RUNNER.read_bytes())
        copy_runner_deps(root / ".claude")
        (root / ".claude/skills/project_subsystems").mkdir(parents=True)
        for rel in (".claude/tests/test_twin.py", ".claude/tests/floor/test_twin.py"):
            (root / rel).write_text("raise SystemExit(0)\n", encoding="utf-8")
        code = ("import sys; sys.path.insert(0, '.claude/scripts'); import harness_tests as h; "
                "print(h._also_paths('.', ['test_twin.py', 'test_gone.py']))")
        out = subprocess.run([sys.executable, "-c", code], cwd=root, text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT).stdout
        assert "test_twin.py names several proofs" in out, out
        assert "no proof named test_gone.py" in out, out
        assert "names no proof" not in out, out


def _fixture_dir_is_removed_once_its_child_exits_case():
    """A fixture folder a child still holds (Windows WinError 32) is removed once the child exits, not left with a
    failed cleanup. The cleanup's own first retry wait releases the holder, so no clock orders the two."""
    real_sleep, holders = time.sleep, []

    def release_on_retry(_seconds):
        for holder in holders:
            if holder.poll() is None:
                holder.stdin.close()
                holder.wait(timeout=60)

    try:
        time.sleep = release_on_retry
        with scratch("harness_held_") as root:
            holders.append(subprocess.Popen(
                [sys.executable, "-c", "import os, sys\nos.chdir(sys.argv[1])\nprint('held', flush=True)\n"
                                       "sys.stdin.read()", str(root)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
            assert holders[0].stdout.readline().strip() == "held", "the holder never reached the fixture folder"
    finally:
        time.sleep = real_sleep
        for holder in holders:
            if holder.poll() is None:
                holder.stdin.close()
                holder.wait(timeout=60)
            holder.stdout.close()
    assert not root.exists(), "a fixture folder its holder released was left behind"


def _held_fixture_dir_is_tolerated_case():
    """A fixture folder still held after the retries is left behind rather than failing the proof from cleanup."""
    real_rmtree, real_sleep = shutil.rmtree, time.sleep

    def still_held(path, **kwargs):
        if kwargs.get("ignore_errors"):
            return
        raise PermissionError(32, "The process cannot access the file because it is being used by another "
                                  "process", str(path))

    root = None
    try:
        shutil.rmtree = still_held
        time.sleep = lambda seconds: None
        with scratch("harness_held_forever_") as root:
            (root / "input.txt").write_text("held\n", encoding="utf-8")
    finally:
        shutil.rmtree, time.sleep = real_rmtree, real_sleep
    try:
        assert root is not None and root.exists(), "the fixture folder was removed while it was still held"
    finally:
        real_rmtree(root, ignore_errors=True)


def main():
    _case("failing proof", "DOC = 'fail.md'\nraise SystemExit(1)\n", ".claude/commands/fail.md", 1, "test_bound.py")
    _case("cannot-run proof", "DOC = 'missing.md'\nraise SystemExit(2)\n", ".claude/commands/missing.md", 2,
          "test_bound.py")
    _case("empty selection", "raise SystemExit(0)\n", ".claude/commands/unbound.md", 1, "no proof selected for")
    _case("mentioned proof", "DOC = '.claude/commands/mentioned.md'\nraise SystemExit(0)\n",
          ".claude/commands/mentioned.md", 0, "scoped")
    # A main-check row stores the proof's bare file name; the printed rerun must run that proof. A bare name once
    # matched no path, so the run selected only the proofs that mention it and exited 0 over a red proof that never ran.
    mention = {".claude/tests/test_mentions.py": "NOTE = 'test_bound.py'\nraise SystemExit(0)\n"}
    _case("bare name runs its proof", "raise SystemExit(1)\n", "test_bound.py", 1, "test_bound.py", extra=mention)
    _case("bare name of a floor proof", "raise SystemExit(0)\n", "test_floor_row.py", 1, "test_floor_row.py",
          extra={".claude/tests/floor/test_floor_row.py": "raise SystemExit(1)\n",
                 ".claude/tests/test_mentions.py": "NOTE = 'test_floor_row.py'\nraise SystemExit(0)\n"})
    _case("bare name no proof holds", "raise SystemExit(0)\n", "test_gone.py", 2, "no proof named test_gone.py",
          extra={".claude/tests/test_mentions.py": "NOTE = 'test_gone.py'\nraise SystemExit(0)\n"})
    _case("bare name two proofs hold", "raise SystemExit(0)\n", "test_twin.py", 2, "names several proofs",
          extra={".claude/tests/test_twin.py": "raise SystemExit(0)\n",
                 ".claude/tests/floor/test_twin.py": "raise SystemExit(0)\n"})
    _also_case()
    _also_twin_case()
    _fixture_dir_is_removed_once_its_child_exits_case()
    _held_fixture_dir_is_tolerated_case()
    print("12/12 cases pass")


if __name__ == "__main__":
    main()
