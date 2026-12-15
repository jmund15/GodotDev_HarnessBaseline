#!/usr/bin/env python3
"""Proof of `hooks/_win_home.py`: a planted USERPROFILE carries the AppData folders Windows PowerShell 5.1 needs, so
its module-analysis cache never lands in a spawn's cwd (a checkout's root).

Live parts spawn `powershell.exe` (the OS behaviour is the subject). The spawn-site cases stub `subprocess.run` and
read the env a site passes; the live leak case drives the real binary once.
Run: python3 .claude/tests/test_win_home.py
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "tools"))
import _platform_skip  # noqa: E402
import _win_home  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (" - %s" % detail if detail and not ok else ""))
    if not ok:
        failures.append(name)


def inside(path, root):
    return bool(path) and os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(root)) + os.sep)


FOLDER = "[Environment]::GetFolderPath('LocalApplicationData')"
# A module scan that outlives the cache's write delay (about 10 s) is what writes the cache.
LEAK = "Get-Module -ListAvailable | Out-Null; Start-Sleep 13"


def ps_start(script, env, cwd):
    return subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env, cwd=cwd,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)


def ps_folder(env, cwd):
    p = ps_start(FOLDER, env, cwd)
    return p.communicate(timeout=60)[0].strip()


def cache_files(work):
    return sorted(os.path.relpath(os.path.join(dp, f), work) for dp, _, fs in os.walk(work) for f in fs)


class Captured:
    """Records the env of every `subprocess.run` a spawn site makes; each call returns an empty success."""

    def __init__(self):
        self.envs = []

    def __enter__(self):
        self.real = subprocess.run

        def run(argv, *a, **kw):
            self.envs.append(kw.get("env"))
            return subprocess.CompletedProcess(argv, 0, "", "")
        subprocess.run = run
        return self

    def __exit__(self, *exc):
        subprocess.run = self.real


def layout_cases(tmp):
    home = os.path.join(tmp, "layout_home")
    os.makedirs(home)
    env = _win_home.layout(home)
    check("layout names the home for HOME and USERPROFILE", env["HOME"] == home and env["USERPROFILE"] == home)
    check("layout puts LOCALAPPDATA and APPDATA under the home", inside(env["LOCALAPPDATA"], home) and inside(env["APPDATA"], home))
    if os.name == "nt":
        check("layout makes the AppData folders", os.path.isdir(env["LOCALAPPDATA"]) and os.path.isdir(env["APPDATA"]))
        got = ps_folder(dict(os.environ, **env), tmp)
        check("Windows PowerShell resolves its local folder inside a laid-out home", inside(got, home), got)


def spawn_env_cases(tmp):
    home = os.path.join(tmp, "bare_home")
    os.makedirs(home)
    before = ps_folder(dict(os.environ, USERPROFILE=home), tmp) if os.name == "nt" else None
    if os.name == "nt":
        check("control: a bare planted USERPROFILE leaves Windows PowerShell with no local folder", before == "", before)
    out = _win_home.spawn_env(dict(os.environ, USERPROFILE=home))
    check("spawn_env keeps the caller's other variables", out.get("PATH") == os.environ.get("PATH"))
    if os.name == "nt":
        got = ps_folder(out, tmp)
        check("spawn_env gives Windows PowerShell a local folder inside the planted USERPROFILE", inside(got, home), got)
    plain = _win_home.spawn_env({"PATH": "x"})
    check("an env with no USERPROFILE is returned as it is", plain == {"PATH": "x"}, plain)


def live_leak_case(tmp):
    """The cause itself: the same 13 s module scan, once under a bare planted USERPROFILE (leaks into its cwd) and
    once under `spawn_env` (leaves the cwd empty). The two run side by side."""
    runs = {}
    for label, make in (("bare", lambda h: dict(os.environ, USERPROFILE=h)),
                        ("fixed", lambda h: _win_home.spawn_env(dict(os.environ, USERPROFILE=h)))):
        home, work = os.path.join(tmp, "live_" + label + "_home"), os.path.join(tmp, "live_" + label + "_work")
        os.makedirs(home)
        os.makedirs(work)
        runs[label] = (ps_start(LEAK, make(home), work), work)
    for p, _ in runs.values():
        p.communicate(timeout=120)
    bare, fixed = cache_files(runs["bare"][1]), cache_files(runs["fixed"][1])
    check("control: a bare planted USERPROFILE writes the module cache into the spawn's cwd",
          any(f.endswith("ModuleAnalysisCache") for f in bare), bare)
    check("under spawn_env the spawn leaves nothing in its cwd", fixed == [], fixed)


def site_cases(tmp):
    home = os.path.join(tmp, "site_home")
    os.makedirs(home)
    planted = dict(os.environ, USERPROFILE=home)
    saved = os.environ.copy()
    os.environ.clear()
    os.environ.update(planted)
    try:
        import launch_memory
        import reap
        import user_scope
        sites = (("launch_memory.top_holders", lambda: launch_memory.top_holders()),
                 ("user_scope.powershell", lambda: user_scope.powershell("1")),
                 ("reap._cim_table", lambda: reap._cim_table()))
        for name, call in sites:
            local = os.path.join(home, "AppData", "Local")
            if os.path.isdir(local):
                os.rmdir(local)
            with Captured() as cap:
                try:
                    call()
                except Exception:
                    pass
            envs = [e for e in cap.envs if e is not None]
            check("%s spawns PowerShell with an explicit env" % name, bool(envs))
            if os.name == "nt":
                check("%s leaves AppData\\Local under USERPROFILE" % name, os.path.isdir(local))
    finally:
        os.environ.clear()
        os.environ.update(saved)


def main():
    if os.name != "nt":
        _platform_skip.skip_proof("Windows PowerShell 5.1 known folders", "Windows only")
    with tempfile.TemporaryDirectory(prefix="win_home_") as tmp:
        layout_cases(tmp)
        spawn_env_cases(tmp)
        site_cases(tmp)
        live_leak_case(tmp)
    for f in failures:
        print("FAIL:", f)
    print("PASS" if not failures else "%d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
