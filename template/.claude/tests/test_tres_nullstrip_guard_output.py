#!/usr/bin/env python3
"""Output-cap proof for hooks/tres_nullstrip_guard.py: a mass value loss stays under HOOK_TEXT_CAP.

A planted repo commits a C# [Export] with a meaningful default and .tres files that set it, then each
file drops the line. The guard's report (worktree scan and commit judge) must hold the verdict,
the instruction and the count line, with the combined output at most HOOK_TEXT_CAP bytes. A small loss
prints every row and no count line.

Both `.tres` guards render through one `_hook_parts.bounded_report`, so the output-contract cases
(cap, LF-only bytes, an overflow file that cannot be written) are proven once here and the
script-strip twin imports them from this module; each guard supplies only its plant and the token a
reader acts on.

    python3 .claude/tests/test_tres_nullstrip_guard_output.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "tres_nullstrip_guard.py")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
from amend_delivery import HOOK_TEXT_CAP  # noqa: E402

CS = (
    "using Godot;\n"
    "public partial class Cfg : Resource\n{\n"
    "    [Export] public int MaxSlots { get; set; } = 24;\n}\n"
)
ENUM_CS = (
    "using Godot;\n"
    "public partial class Cfg : Resource\n{\n"
    "    [Export] public Mode MaxSlots { get; set; } = Mode.Wide;\n}\n"
)
LINE = "MaxSlots = 5"
BODY = '[gd_resource type="Resource" format=3]\n\n[resource]\n' + LINE + "\nValue = 1\n"


class Guard:
    """What differs between the two guards: the hook, its plant, and the token a reader acts on."""

    def __init__(self, hook, module, plant, instruction, row_ok, small_side, deny_row=None, absent=None):
        self.hook = hook
        self.module = module
        self.plant = plant
        self.instruction = instruction
        self.row_ok = row_ok
        self.small_side = small_side
        self.deny_row = deny_row
        self.absent = absent


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="proof", GIT_AUTHOR_EMAIL="proof@example.invalid",
               GIT_COMMITTER_NAME="proof", GIT_COMMITTER_EMAIL="proof@example.invalid")
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, env=env)


def planted_repo(root, count, cs=CS):
    """A repo whose HEAD holds `count` .tres files setting MaxSlots, with each line dropped in the worktree."""
    repo = os.path.join(root, "repo")
    os.makedirs(os.path.join(repo, "Data"))
    git(repo, "init", "-q")
    with open(os.path.join(repo, "Cfg.cs"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(cs)
    for i in range(count):
        with open(os.path.join(repo, "Data", "f%04d.tres" % i), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(BODY)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    for i in range(count):
        path = os.path.join(repo, "Data", "f%04d.tres" % i)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text.replace(LINE + "\n", ""))
    return repo


def planted_env(root):
    home = os.path.join(root, "home")
    os.makedirs(home, exist_ok=True)
    gitconfig = os.path.join(root, "gitconfig")
    open(gitconfig, "w").close()
    return dict(os.environ, HOME=home, USERPROFILE=home, GIT_CONFIG_GLOBAL=gitconfig,
                GIT_CONFIG_NOSYSTEM="1", CLAUDE_PROJECT_DIR=root)


class Raw:
    """A child's output decoded without newline folding, so a CR the guard writes stays visible."""

    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout.decode("utf-8")
        self.stderr = proc.stderr.decode("utf-8")


def run(guard, repo, env, args):
    return Raw(subprocess.run([sys.executable, guard.hook, *args], cwd=repo, capture_output=True, env=env))


def run_judge(guard, repo, env, scratch_dir):
    """The guard's `judge` on `repo`'s index in a child, with its whole-list folder planted: its refusal on stdout."""
    code = ("import sys; sys.path.insert(0, %r); import %s as g; g.SCRATCH_DIR = %r; "
            "sys.stdout.write(g.judge(%r) or '')" % (os.path.dirname(guard.hook), guard.module, scratch_dir, repo))
    return Raw(subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, env=env))


def size(text):
    return len(text.encode("utf-8"))


def worktree_case(guard, root):
    repo = guard.plant(root, 200)
    proc = run(guard, repo, planted_env(root), ["--worktree"])
    out = proc.stdout + proc.stderr
    ok = (proc.returncode == 0 and size(out) <= HOOK_TEXT_CAP and guard.instruction in out
          and "full list:" in out and "\r" not in out
          and (guard.absent is None or guard.absent not in out))
    print("%-4s worktree scan of 200 stripped files: %d bytes (cap %d), exit %d"
          % ("ok" if ok else "FAIL", size(out), HOOK_TEXT_CAP, proc.returncode))
    return 0 if ok else 1


def judge_case(guard, root):
    repo = guard.plant(os.path.join(root, "hook"), 200)
    git(repo, "add", "-A")
    proc = run_judge(guard, repo, planted_env(root), os.path.join(root, "lists"))
    out = proc.stdout
    ok = (proc.returncode == 0 and size(out) <= HOOK_TEXT_CAP and proc.stderr == ""
          and "\r" not in out and guard.instruction in out and "full list:" in out
          and (guard.deny_row is None or guard.deny_row in out))
    print("%-4s a commit of 200 stripped files is refused with the report: %d bytes (cap %d)"
          % ("ok" if ok else "FAIL", size(out), HOOK_TEXT_CAP))
    return 0 if ok else 1


def unwritable_case(guard, root):
    repo = guard.plant(os.path.join(root, "unwritable"), 200)
    git(repo, "add", "-A")
    blocker = os.path.join(root, "blocker")
    open(blocker, "w").close()
    proc = run_judge(guard, repo, planted_env(root), blocker)
    ok = proc.returncode == 0 and guard.instruction in proc.stdout
    print("%-4s an unwritable overflow file still refuses the commit: exit %d" % ("ok" if ok else "FAIL", proc.returncode))
    return 0 if ok else 1


def small_case(guard, root):
    repo = guard.plant(os.path.join(root, "small"), 3)
    proc = run(guard, repo, planted_env(root), ["--worktree"])
    side = proc.stderr if guard.small_side == "stderr" else proc.stdout
    rows = [line for line in side.splitlines() if guard.row_ok(line)]
    ok = (len(rows) == 3 and "full list:" not in side and guard.instruction in side)
    print("%-4s worktree scan of 3 stripped files prints every row, no count line" % ("ok" if ok else "FAIL"))
    return 0 if ok else 1


def run_guard_cases(guard, prefix):
    root = tempfile.mkdtemp(prefix=prefix)
    try:
        results = [worktree_case(guard, root), judge_case(guard, root), unwritable_case(guard, root),
                   small_case(guard, root)]
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return 1 if any(results) else 0


GUARD = Guard(HOOK, "tres_nullstrip_guard", planted_repo, "HARNESS_ALLOW_TRES_NULLSTRIP",
              lambda line: line.startswith("  Data/f") and "-MaxSlots" in line, "stderr",
              deny_row="Data/f0000.tres")


def advisory_case(root):
    repo = planted_repo(os.path.join(root, "advisory"), 3, cs=ENUM_CS)
    git(repo, "add", "-A")
    proc = run_judge(GUARD, repo, planted_env(root), os.path.join(root, "lists"))
    ok = proc.returncode == 0 and proc.stdout == "" and "Data/f0000.tres" in proc.stderr
    print("%-4s a commit whose lines could not be compared passes, with those rows on stderr" % ("ok" if ok else "FAIL"))
    return 0 if ok else 1


def main():
    root = tempfile.mkdtemp(prefix="tres_nullstrip_output_")
    try:
        results = [worktree_case(GUARD, root), judge_case(GUARD, root), unwritable_case(GUARD, root),
                   advisory_case(root), small_case(GUARD, root)]
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return 1 if any(results) else 0


if __name__ == "__main__":
    sys.exit(main())
