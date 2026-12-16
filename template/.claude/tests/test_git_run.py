#!/usr/bin/env python3
"""Proof for hooks/_git_run.py, the one git subprocess every hook and tool spawns through.

    python3 .claude/tests/test_git_run.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
import _git_run as gr  # noqa: E402


def _fake(returncode=0, stdout=b"", stderr=b""):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = list(argv)
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    return run, seen


def _no_git_on_path():
    """PATH holding no git, so a case about argv and env meets no launcher whatever the caller's PATH."""
    return mock.patch.dict(os.environ, {"PATH": tempfile.mkdtemp(prefix="gitrun_nopath_")})


def _plant_install(root):
    """A Git for Windows layout: the `cmd` launcher, the `mingw64/bin` binary it runs, and `usr/bin`."""
    name = "git.exe" if os.name == "nt" else "git"
    for parts in (("cmd", name), ("bin", name), ("mingw64", "bin", "git.exe"), ("mingw64", "bin", name)):
        path = os.path.join(root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb"):
            pass
        os.chmod(path, 0o755)
    os.makedirs(os.path.join(root, "usr", "bin"), exist_ok=True)


def case_argv_prefix_order_and_optional_locks_flag():
    fake, seen = _fake()
    with mock.patch.object(subprocess, "run", fake), _no_git_on_path():
        gr.run(["status"], prefix=("-C", "x", "-c", "a=b"), optional_locks=False)
        assert seen["argv"] == ["git", "--no-optional-locks", "-C", "x", "-c", "a=b", "status"], seen["argv"]
        gr.run(["log"])
        assert seen["argv"] == ["git", "log"], seen["argv"]


def case_env_overlay_unsets_a_none_value():
    fake, seen = _fake()
    with mock.patch.object(subprocess, "run", fake), mock.patch.dict(os.environ, {"GIT_DIR": "/x", "KEEP": "1"}), \
            _no_git_on_path():
        gr.run(["log"], env={"GIT_DIR": None, "GIT_INDEX_FILE": "idx"})
        env = seen["env"]
        assert "GIT_DIR" not in env and env["GIT_INDEX_FILE"] == "idx" and env["KEEP"] == "1"


def case_empty_overlay_inherits_the_environment():
    fake, seen = _fake()
    with mock.patch.object(subprocess, "run", fake), _no_git_on_path():
        gr.run(["log"])
        assert seen["env"] is None
        gr.run(["log"], env={})
        assert seen["env"] is None


def case_bytes_in_bytes_out_keep_crlf_and_binary():
    payload = b"a\r\nb\x00c\r\n"
    repo = tempfile.mkdtemp(prefix="gitrun_")
    try:
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        blob = gr.run(["hash-object", "-w", "--stdin"], cwd=repo, input=payload)
        assert blob.returncode == 0
        oid = blob.stdout.decode().strip()
        out = gr.run(["cat-file", "blob", oid], cwd=repo)
        assert out.stdout == payload, out.stdout
        assert isinstance(out.stdout, bytes) and isinstance(out.stderr, bytes)
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def case_empty_success_is_returncode_0_not_none():
    fake, _ = _fake(0, b"")
    with mock.patch.object(subprocess, "run", fake):
        res = gr.run(["tag", "-l"])
    assert res is not None and res.returncode == 0 and res.stdout == b""
    assert gr.soft_text(res) == ""


def case_nonzero_returns_the_code_and_stderr():
    fake, _ = _fake(128, b"", b"fatal: nope")
    with mock.patch.object(subprocess, "run", fake):
        res = gr.run(["log"])
    assert (res.returncode, res.stderr) == (128, b"fatal: nope")


def case_missing_git_raises_oserror():
    def boom(*a, **k):
        raise FileNotFoundError("git")
    with mock.patch.object(subprocess, "run", boom):
        try:
            gr.run(["log"])
        except OSError:
            return
    raise AssertionError("a missing git must raise OSError")


def case_timeout_raises_timeoutexpired():
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 1)
    with mock.patch.object(subprocess, "run", boom):
        try:
            gr.run(["log"], timeout=1)
        except subprocess.TimeoutExpired:
            return
    raise AssertionError("a timeout must raise TimeoutExpired")


def case_soft_text_maps_nonzero_timeout_and_missing_to_none():
    fake, _ = _fake(1, b"out")
    with mock.patch.object(subprocess, "run", fake):
        assert gr.soft_text(gr.run(["log"])) is None
        assert gr.soft_text(["log"]) is None
    for exc in (FileNotFoundError("git"), subprocess.TimeoutExpired("git", 1)):
        def boom(*a, _e=exc, **k):
            raise _e
        with mock.patch.object(subprocess, "run", boom):
            assert gr.soft_text(["log"]) is None, exc
    fake, _ = _fake(0, "é\n".encode("utf-8") + b"\xff")
    with mock.patch.object(subprocess, "run", fake):
        assert gr.soft_text(["log"]).startswith("é\n")


def case_text_and_err_text_decode_utf8_with_replace():
    res = gr.GitResult(0, "héllo\n".encode("utf-8") + b"\xff\n", b"bad \x80 bytes")
    assert res.text == "héllo\n�\n", res.text
    assert res.err_text == "bad � bytes", res.err_text


def case_check_returns_self_on_zero_and_raises_with_argv_and_streams():
    ok = gr.GitResult(0, b"out", b"")
    assert ok.check(["status"]) is ok
    bad = gr.GitResult(3, b"stdout-bytes", b"stderr-bytes")
    try:
        bad.check(["rev-parse", "HEAD"])
    except subprocess.CalledProcessError as exc:
        assert exc.returncode == 3
        assert exc.cmd == ["git", "rev-parse", "HEAD"], exc.cmd
        assert exc.stdout == b"stdout-bytes" and exc.stderr == b"stderr-bytes", (exc.stdout, exc.stderr)
        return
    raise AssertionError("check must raise on a nonzero exit")


def case_stdin_reaches_git():
    fake, seen = _fake()
    with mock.patch.object(subprocess, "run", fake):
        gr.run(["cat-file", "--batch-check"], input=b"HEAD\n", timeout=60)
    assert seen["input"] == b"HEAD\n" and seen["timeout"] == 60


READS = (["rev-parse", "HEAD"], ["--no-optional-locks", "status", "--porcelain"], ["-C", "x", "log", "-1"],
         ["-c", "core.quotepath=off", "diff", "--name-only"], ["--git-dir=.git", "cat-file", "-t", "HEAD"],
         ["hash-object", "--stdin"], ["ls-files"], ["for-each-ref"], ["merge-base", "a", "b"], ["rev-list", "HEAD"],
         ["show", "HEAD"], ["worktree", "list", "--porcelain"], ["remote"], ["remote", "get-url", "origin"],
         ["blame", "f"])
WRITES = (["commit", "-m", "x"], ["worktree", "add", "w"], ["worktree"], ["remote", "add", "o", "u"], ["push"],
          ["update-ref", "r", "h"], ["fetch", "origin"], ["st"], ["--exec-path=x", "log"], ["-C", "x"],
          ["checkout", "--", "f"], [])


def case_a_call_through_a_launcher_spawns_the_binary_it_runs_with_its_environment():
    """`cmd/git.exe` respawns `mingw64/bin/git.exe` after prepending its `mingw64/bin`, `usr/bin` and `$HOME/bin` to
    PATH and setting MSYSTEM; every call, read or write, skips that spawn and hands git the same environment. A PATH
    whose git is no launcher, or a non-Windows host, changes nothing."""
    root = tempfile.mkdtemp(prefix="gitrun_install_")
    _plant_install(root)
    direct = os.path.join(root, "mingw64", "bin", "git.exe")
    home = os.path.join(root, "home")
    fake, seen = _fake()
    try:
        with mock.patch.object(subprocess, "run", fake), mock.patch.object(gr, "_WINDOWS", True), \
                mock.patch.dict(os.environ, {"PATH": os.path.join(root, "cmd"), "HOME": home, "KEEP": "1"}):
            for args in READS + WRITES:
                gr.run(args, env={"GIT_DIR": None, "OVERLAY": "1"})
                assert seen["argv"] == ["git"] + args and seen["executable"] == direct, (args, seen)
                env = seen["env"]
                head = env["PATH"].split(os.pathsep)[:4]
                assert head == [os.path.join(root, "mingw64", "bin"), os.path.join(root, "usr", "bin"),
                                os.path.join(home, "bin"), os.path.join(root, "cmd")], (args, head)
                assert env["MSYSTEM"] == "MINGW64" and env["KEEP"] == "1" and env["OVERLAY"] == "1", args
                assert "GIT_DIR" not in env, args
            gr.run(["rev-parse"], prefix=("-C", "x"), optional_locks=False)
            assert seen["executable"] == direct, seen
        with mock.patch.object(subprocess, "run", fake), mock.patch.object(gr, "_WINDOWS", True), \
                mock.patch.dict(os.environ, {"PATH": os.path.join(root, "mingw64", "bin")}):
            gr.run(["log"])
            assert seen["executable"] is None and seen["env"] is None, ("direct binary already first", seen)
        with mock.patch.object(subprocess, "run", fake), mock.patch.object(gr, "_WINDOWS", False), \
                mock.patch.dict(os.environ, {"PATH": os.path.join(root, "cmd")}):
            gr.run(["log"])
            assert seen["executable"] is None and seen["env"] is None, ("not Windows", seen)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _git_for_windows_launcher():
    for root in (r"C:\Program Files\Git", r"C:\Program Files (x86)\Git"):
        if all(os.path.isfile(os.path.join(root, *p)) for p in (("cmd", "git.exe"), ("mingw64", "bin", "git.exe"))):
            return root
    return None


def case_the_environment_matches_the_live_launchers_for_every_spawn_git_makes():
    """Live: on a PATH without Git's own folders (the land runner's), what a write hands the hook it runs (its
    environment, PATH and the `sh` and `git` that PATH finds; a hook stands in for a filter, textconv or alias) is
    the same through the launcher and through the direct binary with `_launcher_env`. Not Windows or no Git for
    Windows install: nothing to compare."""
    root = _git_for_windows_launcher() if os.name == "nt" else None
    if root is None:
        print("     (no Git for Windows launcher on this host: the live comparison has no subject)")
        return
    own = {os.path.normcase(os.path.join(root, *p)) for p in (("usr", "bin"), ("usr", "local", "bin"),
                                                              ("mingw64", "bin"), ("bin",))}
    own.add(os.path.normcase(os.path.join(os.path.expanduser("~"), "bin")))
    base = {k: v for k, v in os.environ.items() if k not in ("MSYSTEM", "PLINK_PROTOCOL", "EXEPATH", "SHLVL")}
    base["PATH"] = os.pathsep.join(e for e in base.get("PATH", "").split(os.pathsep)
                                   if e and os.path.normcase(os.path.normpath(e)) not in own)
    base.update(GIT_AUTHOR_NAME="p", GIT_AUTHOR_EMAIL="p@p", GIT_COMMITTER_NAME="p", GIT_COMMITTER_EMAIL="p@p",
                GIT_AUTHOR_DATE="@1 +0000", GIT_COMMITTER_DATE="@1 +0000")
    direct_exe = os.path.join(root, "mingw64", "bin", "git.exe")
    repo = tempfile.mkdtemp(prefix="gitrun_hook_")
    dump = os.path.join(repo, ".git", "hook.env")
    subprocess.run([direct_exe, "init", "-q", repo], check=True, capture_output=True, timeout=60)
    with open(os.path.join(repo, ".git", "hooks", "pre-commit"), "w", newline="\n") as hook:
        hook.write('#!/bin/sh\n{ echo "SH=$(command -v sh)"; echo "GIT=$(command -v git)"; env; } > .git/hook.env\n')

    def hook_env(exe, env):
        subprocess.run([exe, "commit", "-q", "--allow-empty", "-m", "x"], cwd=repo, capture_output=True, env=env,
                       timeout=60, check=True)
        with open(dump, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        os.remove(dump)
        return {k: v for k, v in (line.split("=", 1) for line in lines if "=" in line) if k != "_"}

    try:
        for label, mod in (("as given", {}), ("HOME unset", {"HOME": None}), ("MSYSTEM preset", {"MSYSTEM": "MSYS"})):
            env = {k: v for k, v in dict(base, **mod).items() if v is not None}
            via_launcher = hook_env(os.path.join(root, "cmd", "git.exe"), env)
            direct = hook_env(direct_exe, gr._launcher_env(env, root))
            differs = sorted(k for k in set(via_launcher) | set(direct) if via_launcher.get(k) != direct.get(k))
            assert via_launcher.get("SH") and not differs, \
                (label, {k: (via_launcher.get(k), direct.get(k)) for k in differs})
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def case_an_uncapped_call_ends_when_its_http_transfer_stalls():
    """A `timeout=None` call to a remote that accepts and then sends nothing (a stalled connection) exits nonzero
    once the stall outlasts `STALL_SECONDS`, instead of hanging; a capped call keeps its own bound and no stall env."""
    import socket
    import threading
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = server.getsockname()[1]
    held = []

    def accept():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            held.append(conn)

    threading.Thread(target=accept, daemon=True).start()
    box = {}
    tmp = tempfile.mkdtemp(prefix="gitrun_stall_")
    no_proxy = {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", "HTTP_PROXY": None, "http_proxy": None,
                "GIT_TERMINAL_PROMPT": "0"}

    def call():
        try:
            box["res"] = gr.run(["ls-remote", "http://127.0.0.1:%d/r.git" % port], cwd=tmp, env=no_proxy, timeout=None)
        except Exception as exc:  # noqa: BLE001
            box["exc"] = exc

    try:
        with mock.patch.object(gr, "STALL_SECONDS", 2, create=True):
            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            worker.join(30)
            hung = worker.is_alive()
    finally:
        server.close()
        for conn in held:
            conn.close()
        worker.join(10)
    assert not hung, "an uncapped git call to a silent remote was still running after 30 s"
    assert "exc" not in box, box.get("exc")
    assert box["res"].returncode != 0, box["res"].returncode

    run, seen = _fake()
    with _no_git_on_path(), mock.patch.object(gr.subprocess, "run", run):
        gr.run(["status"])
    assert seen.get("env") is None or "GIT_HTTP_LOW_SPEED_TIME" not in seen["env"], seen.get("env")


def _plant_git(size):
    """A folder holding one `git` binary of `size` bytes, never run (every spawn here is faked); its PATH entry."""
    folder = tempfile.mkdtemp(prefix="gitrun_bin_")
    path = os.path.join(folder, "git.exe" if os.name == "nt" else "git")
    with open(path, "wb") as fh:
        fh.write(b"x" * size)
    os.chmod(path, 0o755)
    return folder, path


def _local_env_world(folder):
    """A process that has never asked git for its local variables, whose `git` is the one in `folder`."""
    return (mock.patch.dict(os.environ, {"PATH": folder}), mock.patch.dict(gr._local_env_names, clear=True),
            mock.patch.object(gr, "_WINDOWS", False))


def _spawns(stdout=b"GIT_DIR\nGIT_INDEX_FILE\n", returncode=0):
    count = []

    def run(argv, **kwargs):
        count.append(list(argv))
        return subprocess.CompletedProcess(argv, returncode, stdout, b"")

    return run, count


def case_local_env_vars_are_asked_of_git_once_per_binary():
    folder, _ = _plant_git(10)
    fake, count = _spawns()
    worlds = _local_env_world(folder)
    try:
        with worlds[0], worlds[1], worlds[2], mock.patch.object(subprocess, "run", fake):
            os.environ.pop(gr.LOCAL_ENV_KEY, None)
            first, second = gr.local_env_vars(), gr.local_env_vars()
        assert first == second == ("GIT_DIR", "GIT_INDEX_FILE"), (first, second)
        assert count == [["git", "rev-parse", "--local-env-vars"]], count
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def case_a_child_process_reads_the_answer_its_parent_exported():
    """A process starts with no memory of its own: the answer travels in the environment, keyed on the binary."""
    folder, _ = _plant_git(10)
    fake, count = _spawns()
    worlds = _local_env_world(folder)
    try:
        with worlds[0], worlds[1], worlds[2], mock.patch.object(subprocess, "run", fake):
            os.environ.pop(gr.LOCAL_ENV_KEY, None)
            gr.local_env_vars()
            handed_down = os.environ.get(gr.LOCAL_ENV_KEY)
            assert handed_down, "the answer was not exported for child processes"
            gr._local_env_names.clear()  # the child: a fresh memo, the parent's environment
            child = gr.local_env_vars()
        assert child == ("GIT_DIR", "GIT_INDEX_FILE") and len(count) == 1, (child, count)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def case_local_env_vars_are_asked_again_when_the_git_binary_changes():
    """An upgraded git (the same path, other bytes) or another git on PATH is not the git the answer came from."""
    folder, exe = _plant_git(10)
    other, _ = _plant_git(20)
    fake, count = _spawns()
    worlds = _local_env_world(folder)
    try:
        with worlds[0], worlds[1], worlds[2], mock.patch.object(subprocess, "run", fake):
            os.environ.pop(gr.LOCAL_ENV_KEY, None)
            gr.local_env_vars()
            with open(exe, "ab") as fh:
                fh.write(b"upgraded")
            gr.local_env_vars()
            assert len(count) == 2, ("same path, new size", count)
            gr._local_env_names.clear()
            gr.local_env_vars()
            assert len(count) == 2, ("the exported answer names the upgraded binary", count)
            os.environ["PATH"] = other
            gr.local_env_vars()
            assert len(count) == 3, ("another git on PATH", count)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        shutil.rmtree(other, ignore_errors=True)


def case_a_git_that_cannot_answer_is_none_and_never_kept():
    folder, _ = _plant_git(10)
    worlds = _local_env_world(folder)

    def boom(*_a, **_k):
        raise OSError("no git")

    try:
        with worlds[0], worlds[1], worlds[2]:
            os.environ.pop(gr.LOCAL_ENV_KEY, None)
            with mock.patch.object(subprocess, "run", boom):
                assert gr.local_env_vars() is None
            for stdout, code in ((b"", 0), (b"GIT_DIR\n", 1)):
                fake, _count = _spawns(stdout, code)
                with mock.patch.object(subprocess, "run", fake):
                    assert gr.local_env_vars() is None, (stdout, code)
            assert gr.LOCAL_ENV_KEY not in os.environ and not gr._local_env_names
            fake, count = _spawns()
            with mock.patch.object(subprocess, "run", fake):
                assert gr.local_env_vars() == ("GIT_DIR", "GIT_INDEX_FILE") and len(count) == 1
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def case_a_damaged_exported_answer_is_asked_again():
    folder, _ = _plant_git(10)
    fake, count = _spawns()
    worlds = _local_env_world(folder)
    try:
        with worlds[0], worlds[1], worlds[2], mock.patch.object(subprocess, "run", fake):
            for damaged in ("", "not json", "[]", '["x"]', '[1, ["A"]]', '["x", "A"]', '["x", []]'):
                os.environ[gr.LOCAL_ENV_KEY] = damaged
                gr._local_env_names.clear()
                assert gr.local_env_vars() == ("GIT_DIR", "GIT_INDEX_FILE"), damaged
        assert len(count) == 7, count
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("case_"):
            try:
                fn()
                print("ok   %s" % name)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print("FAIL %s: %s: %s" % (name, type(exc).__name__, exc))
    print("\n%s" % ("all cases pass" if not failed else "%d failed" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
