"""Shared fixtures for the loss-floor and stop-check tests: every row calls the chain the way the client does, in
process, through `case.decide`. One spawned case per entry point lives in `test_floor_entry.py`.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

CLAUDE = Path(__file__).resolve().parents[2]
HOOKS = CLAUDE / "hooks"
TOOLS = CLAUDE / "tools"
for _p in (str(HOOKS), str(TOOLS), str(CLAUDE / "tests"), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _git_commit
from _hook_call import copy_repo

_popen_init = subprocess.Popen.__init__


def _popen_console_safe(self, *args, **kwargs):
    if os.name == "nt" and len(args) < 5 and kwargs.get("stdin") is None:
        # A runner with no console stdin hands children an invalid handle; nothing here reads stdin it was not given.
        kwargs["stdin"] = subprocess.DEVNULL
    _popen_init(self, *args, **kwargs)


subprocess.Popen.__init__ = _popen_console_safe

GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]


def git(cwd, *args, check=True):
    """Run git in `cwd` with a fixed identity; returns stdout text. The read memo is dropped, so the next decision
    reads the state this run made."""
    done = subprocess.run(["git", *GIT_ID, *args], cwd=str(cwd), capture_output=True, text=True)
    _git_commit.invalidate()
    if check and done.returncode:
        raise AssertionError("git %s failed in %s: %s" % (" ".join(args), cwd, done.stderr))
    return done.stdout


def write(root, rel, text="x\n"):
    """Write one file under `root`; the read memo is dropped, as for `git`."""
    path = Path(root, *rel.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    _git_commit.invalidate()
    return path


@pytest.fixture(scope="session")
def _planted_template(tmp_path_factory):
    project = tmp_path_factory.mktemp("plant_template") / "project"
    (project / ".claude" / "scratch").mkdir(parents=True)
    git(project, "init", "-q")
    for name, value in (("user.email", "t@t.example"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(project, "config", name, value)
    write(project, "README.md", "seed\n")
    write(project, ".gitignore", ".claude/scratch/\n")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "seed")
    return project


@pytest.fixture
def plant(tmp_path, monkeypatch, _planted_template):
    """A planted project root with one commit and an ignored `.claude/scratch`, copied per case (`.git` included).
    The guard's temp dir sits beside it, so the project is never a throwaway temp repository. CLAUDE_PROJECT_DIR and
    the cwd point at the project."""
    project = tmp_path / "project"
    guard_temp = tmp_path / "guard_temp"
    copy_repo(_planted_template, project)
    guard_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(guard_temp))
    for var in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(var, str(guard_temp))
    import dangerous_shell_guard
    monkeypatch.setattr(dangerous_shell_guard, "TEMP_ROOTS", (str(guard_temp),))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.chdir(project)
    return project

