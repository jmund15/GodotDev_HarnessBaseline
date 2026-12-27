"""Git for Windows' root and Git Bash, found once in `_msys` for every caller: the install is the one the `git` PATH
holds first names (the `cmd` launcher, or the binary in `mingw64/bin` that a Git Bash session's and a proof's PATH
hold), else the first default install present. Every tool, every bash and a proof's PATH come from that root."""
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

CLAUDE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLAUDE / "hooks"))
sys.path.insert(0, str(CLAUDE / "scripts"))
sys.path.insert(0, str(CLAUDE / "tools"))
import _msys  # noqa: E402

windows = pytest.mark.skipif(os.name != "nt", reason="Git for Windows' layout")


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_GIT_BASH_PATH", raising=False)
    monkeypatch.delenv("SIDECAR_BASH", raising=False)
    monkeypatch.setattr(_msys, "_GIT_ROOTS", (str(tmp_path / "absent"),))
    root = tmp_path / "Git"
    for rel in ("cmd/git.exe", "mingw64/bin/git.exe", "usr/bin/sh.exe", "usr/bin/ps.exe", "usr/bin/bash.exe",
                "bin/bash.exe"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"")
    return root


def path_holds(found):
    """A `shutil.which` whose PATH holds only the named files: {"git": <path>, "bash": <path>}."""
    return lambda name, *a, **k: str(found[name]) if name in found else None


@windows
@pytest.mark.parametrize("first", ["cmd/git.exe", "mingw64/bin/git.exe"])
def test_the_root_is_the_install_whichever_git_path_holds_first(install, first):
    with mock.patch.object(_msys.shutil, "which", path_holds({"git": install / first})):
        assert Path(_msys.git_root()) == install
        assert Path(_msys.tool("sh")) == install / "usr" / "bin" / "sh.exe"


@windows
def test_the_root_is_read_from_the_path_a_caller_passes(install):
    assert Path(_msys.git_root(str(install / "cmd"))) == install


@pytest.mark.parametrize("code, out, err, alive", [
    (0, "  PID PPID\n  41 1\n", "", True),
    (1, "  PID PPID\n", "", False),
    (1, "", "ps: unknown option", None),
    (0, "", "", None),
])
def test_one_msys_pid_reads_alive_gone_or_unanswered(code, out, err, alive):
    """The bench plugin asks this (`bench_lib._pid_alive`, `daemon_lib.msys_pid_alive`)."""
    reply = mock.Mock(returncode=code, stdout=out, stderr=err)
    with mock.patch.object(_msys.subprocess, "run", return_value=reply):
        assert _msys.ps_pid_alive(41) is alive


@windows
def test_no_git_on_path_falls_back_to_the_first_default_install_present(install, tmp_path):
    with mock.patch.object(_msys.shutil, "which", path_holds({})):
        assert _msys.git_root() is None
        with mock.patch.object(_msys, "_GIT_ROOTS", (str(tmp_path / "absent"), str(install))):
            assert Path(_msys.git_root()) == install


@windows
def test_bash_is_the_installs_wrapper_then_its_raw_binary(install):
    with mock.patch.object(_msys.shutil, "which", path_holds({"git": install / "mingw64" / "bin" / "git.exe"})):
        assert Path(_msys.bash()) == install / "bin" / "bash.exe"
        (install / "bin" / "bash.exe").unlink()
        assert Path(_msys.bash()) == install / "usr" / "bin" / "bash.exe"


@windows
def test_the_bash_claude_code_is_told_comes_first(install, tmp_path, monkeypatch):
    told = tmp_path / "elsewhere" / "bash.exe"
    told.parent.mkdir()
    told.write_bytes(b"")
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", str(told))
    with mock.patch.object(_msys.shutil, "which", path_holds({"git": install / "cmd" / "git.exe"})):
        assert Path(_msys.bash()) == told


@windows
def test_with_no_install_a_path_bash_serves_but_never_the_wsl_shim(install):
    with mock.patch.object(_msys.shutil, "which", path_holds({"bash": r"D:\tools\msys\bash.exe"})):
        assert _msys.bash() == r"D:\tools\msys\bash.exe"
    with mock.patch.object(_msys.shutil, "which", path_holds({"bash": r"C:\Windows\System32\bash.exe"})):
        assert _msys.bash() is None


def test_another_platform_trusts_path_bash_else_the_bare_name():
    with mock.patch.object(_msys.os, "name", "posix"):
        with mock.patch.object(_msys.shutil, "which", path_holds({"bash": "/usr/bin/bash"})):
            assert _msys.bash() == "/usr/bin/bash"
        with mock.patch.object(_msys.shutil, "which", path_holds({})):
            assert _msys.bash() == "bash"


def _proof_runner_bash():
    from _proof_runner import attempt
    return attempt._runner_cmd("probe.sh")[0]


def _sidecar_bash():
    import sidecar_launch
    return sidecar_launch.git_bash()


def _reap_bash():
    import reap
    return reap.git_bash()


@windows
@pytest.mark.parametrize("caller", [_proof_runner_bash, _sidecar_bash, _reap_bash])
def test_every_caller_runs_the_bash_of_the_install_path_names(install, caller):
    with mock.patch.object(_msys.shutil, "which", path_holds({"git": install / "mingw64" / "bin" / "git.exe"})):
        assert Path(caller()) == install / "bin" / "bash.exe"


@windows
def test_a_named_bash_resolves_to_the_install_not_the_wsl_shim(install):
    # A Windows-native PATH finds System32's WSL shim for a bare `bash`, which cannot read a checkout path.
    which = path_holds({"git": install / "mingw64" / "bin" / "git.exe",
                        "bash": r"C:\Windows\System32\bash.exe"})
    with mock.patch.object(_msys.shutil, "which", which):
        argv, problem = _msys.resolve_argv(["bash", "C:/repo/script.sh"])
        assert problem is None
        assert Path(argv[0]) == install / "bin" / "bash.exe"
        assert argv[1:] == ["C:/repo/script.sh"]
        explicit = r"C:\Windows\System32\bash.exe"
        argv, problem = _msys.resolve_argv([explicit, "script.sh"])
        assert argv == [explicit, "script.sh"] and problem is None, "a named path stays as given"


@windows
def test_a_named_bash_with_no_git_install_is_refused_not_sent_to_the_wsl_shim(install):
    which = path_holds({"bash": r"C:\Windows\System32\bash.exe"})
    with mock.patch.object(_msys.shutil, "which", which):
        argv, problem = _msys.resolve_argv(["bash", "script.sh"])
        assert argv == ["bash", "script.sh"] and problem, "no Git Bash must be an error line, not the shim"


@windows
def test_one_holder_serves_every_call_for_an_exe_and_a_dead_one_is_replaced():
    first = _msys.hold_user_region()
    try:
        assert first is not None and first.poll() is None
        assert _msys.hold_user_region() is first
        first.kill()
        first.wait()
        second = _msys.hold_user_region()
        assert second is not None and second is not first and second.poll() is None
    finally:
        _msys.release_user_regions()


@windows
def test_the_holder_never_keeps_the_callers_working_folder(tmp_path, monkeypatch):
    """The holder outlives its starter by a moment, and a process keeps its working folder until it ends: started in the
    caller's folder it kept it, and a caller that removed that folder right after it exited (a proof's temp root) met a
    sharing violation. Here the holder is alive while the caller's old folder is removed."""
    work = tmp_path / "work"
    work.mkdir()
    _msys.release_user_regions()
    monkeypatch.chdir(work)
    holder = _msys.hold_user_region()
    try:
        assert holder is not None and holder.poll() is None
        monkeypatch.chdir(tmp_path)
        work.rmdir()
    finally:
        _msys.release_user_regions()


def test_no_git_bash_means_no_holder():
    with mock.patch.object(_msys, "bash", return_value=None):
        assert _msys.hold_user_region() is None
