#!/usr/bin/env python3
"""`harness_tests.py` picks proofs and hands them to pytest: a red exits non-zero, a proof that did not run never
reads as green, and a picked proof runs once."""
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
CONFTEST = Path(__file__).resolve().parent / "conftest.py"


def _run(root: Path, *args, path=None):
    return subprocess.run(
        [sys.executable, str(root / ".claude/scripts/harness_tests.py"), *args],
        cwd=root, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=dict(os.environ, PATH=os.environ["PATH"] if path is None else path),
    )


def _path_without(program):
    """This process's PATH less every folder that holds `program`."""
    return os.pathsep.join(folder for folder in os.environ["PATH"].split(os.pathsep)
                           if not any(os.path.isfile(os.path.join(folder, program + ext)) for ext in ("", ".exe", ".cmd")))


def _case(label, body, row, code, needle=None, extra=None, mode="--proofs-for", path=None):
    with scratch("harness_proofs_for_") as root:
        scripts = root / ".claude/scripts"
        tests = root / ".claude/tests"
        scripts.mkdir(parents=True)
        tests.mkdir(parents=True)
        (scripts / "harness_tests.py").write_bytes(RUNNER.read_bytes())
        (tests / "conftest.py").write_bytes(CONFTEST.read_bytes())
        copy_runner_deps(root / ".claude")
        (root / ".claude/skills/project_subsystems").mkdir(parents=True)
        proof = tests / "test_bound.py"
        proof.write_text(body, encoding="utf-8")
        for rel, text in (extra or {}).items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        result = _run(root, mode, row, path=path)
        assert result.returncode == code, "%s: exit %d\n%s" % (label, result.returncode, result.stdout)
        if needle:
            assert needle in result.stdout, "%s: missing %r\n%s" % (label, needle, result.stdout)
        return result.stdout


def _fixture_dir_is_removed_once_its_child_exits_case():
    """A fixture folder a child still holds (Windows WinError 32) is removed once the child exits, not left with a
    failed cleanup. The cleanup's own first retry wait releases the holder, so no clock orders the two."""
    real_sleep, holders = time.sleep, []

    def release_on_retry(_seconds):
        for holder in holders:
            if holder.poll() is None:
                holder.stdin.close()
                holder.wait()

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
                holder.wait()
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


def _range_case():
    """`--range A..B` runs what the changed commits pick, and a retired flag names its replacement."""
    with scratch("harness_range_") as root:
        (root / ".claude/scripts").mkdir(parents=True)
        (root / ".claude/tests").mkdir(parents=True)
        (root / ".claude/scripts/harness_tests.py").write_bytes(RUNNER.read_bytes())
        (root / ".claude/tests/conftest.py").write_bytes(CONFTEST.read_bytes())
        copy_runner_deps(root / ".claude")
        (root / ".claude/tests/test_bound.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run([*git, *args], check=True)
        (root / ".claude/commands").mkdir()
        (root / ".claude/commands/bound.md").write_text("x\n", encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-qm", "change"]):
            subprocess.run([*git, *args], check=True)
        out = _run(root, "--range", "HEAD~1..HEAD")
        assert out.returncode == 1 and "test_bound.py" in out.stdout, (out.returncode, out.stdout)
        for flag, instead in (("--close", "--range"), ("--all", "python -m pytest")):
            out = _run(root, flag)
            assert out.returncode == 2 and instead in out.stdout, (flag, out.returncode, out.stdout)


def main():
    out = _case("failing proof", "raise SystemExit(1)\n", ".claude/commands/bound.md", 1, "test_bound.py")
    assert "harness_tests: red .claude/commands/bound.md: blocked by test_bound.py" in out, out
    _case("cannot-run proof", "raise SystemExit(2)\n", ".claude/commands/bound.md", 1, "cannot-run")
    _case("missing interpreter", "raise SystemExit(0)\n", ".claude/commands/shim.md", 1, "cannot-run",
          extra={".claude/tests/test_shim.js": "process.exit(0)\n"}, mode="--for", path=_path_without("node"))
    _case("empty selection", "raise SystemExit(0)\n", ".claude/commands/unbound.md", 1, "no proof is bound to")
    _case("passing proof", "raise SystemExit(0)\n", ".claude/commands/bound.md", 0, "1 passed", mode="--for")
    _case("a picked heavy proof runs", "raise SystemExit(1)\n", ".claude/commands/bound.md", 1, "1 failed",
          extra={".claude/skills/project_subsystems/adaptation.json": '{"proof_heavy": {"test_bound.py": "slow"}}'})
    # A main-check row stores the proof's bare file name; the printed rerun must run that proof.
    _case("bare name runs its proof", "raise SystemExit(1)\n", "test_bound.py", 1, "test_bound.py")
    _case("bare name of a floor proof", "raise SystemExit(0)\n", "test_floor_row.py", 1, "test_floor_row.py::test_row",
          extra={".claude/tests/floor/test_floor_row.py": "def test_row():\n    assert False\n"})
    _case("bare name no proof holds", "raise SystemExit(0)\n", "test_gone.py", 2, "no proof named test_gone.py")
    _case("bare name two proofs hold", "raise SystemExit(0)\n", "test_twin.py", 2, "names several proofs",
          extra={".claude/tests/test_twin.py": "raise SystemExit(0)\n",
                 ".claude/tests/floor/test_twin.py": "raise SystemExit(0)\n"})
    _range_case()
    _fixture_dir_is_removed_once_its_child_exits_case()
    _held_fixture_dir_is_tolerated_case()
    print("all cases pass")


if __name__ == "__main__":
    main()
