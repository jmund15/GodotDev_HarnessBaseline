"""Proof for hooks/sidecar_workdir_guard.py: a job in a linked worktree may not Edit or Write a path tracked in the main
checkout, nor move its shell there; an ignored path, a path in its workdir and a main-checkout job pass; a fault denies.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
import sidecar_workdir_guard as guard  # noqa: E402

GUARD = Path(guard.__file__)


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
                   cwd=str(cwd), check=True, capture_output=True)


@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    main = tmp_path_factory.mktemp("guard") / "main"
    (main / "src").mkdir(parents=True)
    (main / "src" / "a.cs").write_text("a\n", encoding="utf-8")
    (main / ".gitignore").write_text(".claude/scratch/\n.claude/worktrees/\n", encoding="utf-8")
    _git(main, "init", "-q")
    _git(main, "add", "-A")
    _git(main, "commit", "-qm", "seed")
    work = main / ".claude" / "worktrees" / "job"
    _git(main, "worktree", "add", "-q", "-b", "job", str(work))
    return main, work


def _payload(tool, path, cwd):
    field = "notebook_path" if tool == "NotebookEdit" else "file_path"
    return {"tool_name": tool, "tool_input": {field: str(path)}, "cwd": str(cwd)}


@pytest.mark.parametrize("tool,where,expected", [
    ("Write", "main/src/a.cs", "deny"),
    ("Edit", "main/src/a.cs", "deny"),
    ("NotebookEdit", "main/src/a.cs", "deny"),
    ("Write", "main/src/new.cs", "deny"),             # new source in the main checkout
    ("Edit", "main/newdir/unsaved.py", "deny"),
    ("Write", "main/.claude/worktrees/peer/src/a.cs", "deny"),   # another job's worktree
    ("Edit", "main/.claude/worktrees/peer/.claude/scratch/n.md", "deny"),
    ("Write", "main/.claude/scratch/out.md", "allow"),
    ("Edit", "work/src/a.cs", "allow"),               # the job's own copy
    ("Write", "outside", "allow"),
    ("Read", "main/src/a.cs", "allow"),
])
def test_write_paths(checkout, tmp_path, tool, where, expected):
    main, work = checkout
    path = {"main": main, "work": work, "outside": tmp_path}[where.split("/")[0]].joinpath(*where.split("/")[1:])
    if where == "outside":
        path = tmp_path / "x.txt"
    why = guard.violation(_payload(tool, path, work), str(work), str(main))
    assert ("deny" if why else "allow") == expected


def test_a_relative_path_resolves_from_the_payload_cwd(checkout):
    main, work = checkout
    assert guard.violation(_payload("Edit", "src/a.cs", main), str(work), str(main))
    assert not guard.violation(_payload("Edit", "src/a.cs", work), str(work), str(main))


def test_a_main_checkout_job_passes(checkout):
    main, _work = checkout
    assert not guard.violation(_payload("Write", main / "src" / "a.cs", main), str(main), str(main))


@pytest.mark.parametrize("command,expected", [
    ("cd {main} && python3 edit.py", "deny"),
    ("cd {main}/src && cat > e.py <<'EOF'\nx = 1\nEOF\npython3 e.py", "deny"),
    ("cd {main}", "deny"),                             # the next call would start there
    ("cd {main}/.claude/worktrees/peer && ls", "deny"),
    ("cd {main}/.claude/scratch && ls", "allow"),
    ("cd {work}/src && python3 edit.py", "allow"),
    ("git -C {main} log -1; cat {main}/src/a.cs", "allow"),
    ("echo 'cd {main} && ls'", "allow"),
])
def test_a_shell_that_moves_into_the_main_checkout(checkout, command, expected):
    main, work = checkout
    (main / ".claude" / "scratch").mkdir(exist_ok=True)
    text = command.replace("{main}", main.as_posix()).replace("{work}", work.as_posix())
    why = guard.violation({"tool_name": "Bash", "tool_input": {"command": text}, "cwd": str(work)}, str(work), str(main))
    assert ("deny" if why else "allow") == expected


def test_the_registered_command_denies_with_exit_2_and_a_fault_denies(checkout):
    main, work = checkout
    payload = json.dumps(_payload("Write", main / "src" / "a.cs", work))
    done = subprocess.run([sys.executable, str(GUARD), str(work), str(main)], input=payload, capture_output=True,
                          text=True)
    assert done.returncode == 2 and "src" in done.stderr
    done = subprocess.run([sys.executable, str(GUARD), str(work), str(main)], input="{not json", capture_output=True,
                          text=True)
    assert done.returncode == 2
