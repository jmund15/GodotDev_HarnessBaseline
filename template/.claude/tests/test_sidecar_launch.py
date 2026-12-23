#!/usr/bin/env python3
"""Proof for tools/sidecar_launch.py -- the shell choice every Python sidecar caller shares.

The load-bearing case is the refusal: on Windows a bare `bash` can resolve to the System32 WSL shim,
whose HOME is a different filesystem, so a launcher run through it misreports a logged-in account
as logged out. `git_bash()` must never hand that shim back: when `_msys.bash()` finds no Git Bash it
raises instead (tests/test_msys.py decides the search itself, with this caller's planted-install
case). The other cases pin the override and that `run_launcher` passes argv, cwd and merged env
through to a real bash.

Run: python3 .claude/tests/test_sidecar_launch.py
"""
import importlib.util
import os
import sys
import tempfile
from unittest.mock import patch

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'tools'))
import _supervised_launch

os.environ.update(LAUNCH_MIN_COMMIT_GIB='0', LAUNCH_MIN_PHYSICAL_GIB='0')
MOD = os.path.join(HERE, "..", "tools", "sidecar_launch.py")
spec = importlib.util.spec_from_file_location("sl", MOD)
sl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sl)

def with_env(sidecar_bash, found):
    """`git_bash()` with SIDECAR_BASH set or unset and `_msys.bash()` answering `found`."""
    with patch.dict(os.environ, {"SIDECAR_BASH": sidecar_bash} if sidecar_bash else {}), \
            patch.object(sl._msys, "bash", return_value=found):
        if not sidecar_bash:
            os.environ.pop("SIDECAR_BASH", None)
        return sl.git_bash()


def raises_when_no_git_bash():
    try:
        with_env(None, None)
    except RuntimeError as exc:
        return "SIDECAR_BASH" in str(exc)
    return False


def main():
    cases = []
    cases.append(("SIDECAR_BASH overrides every other rule",
                  with_env("/custom/bash", "C:/Git/bin/bash.exe") == "/custom/bash"))
    cases.append(("with no override the launch runs the Git Bash _msys finds",
                  with_env(None, "C:/Git/bin/bash.exe") == "C:/Git/bin/bash.exe"))
    cases.append(("NEGATIVE: no Git Bash (only the WSL shim) raises and names the override",
                  raises_when_no_git_bash()))

    tmp = tempfile.mkdtemp(prefix="sidecar_launch_")
    runner = os.path.join(tmp, "fake_runner.py")
    with open(runner, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import os, sys\n"
                 "sys.stdout.write('|'.join([sys.argv[1], sys.argv[2], os.path.basename(os.getcwd()),\n"
                 "                           os.environ.get('SL_PROBE', '')]))\n"
                 "sys.exit(3)\n")
    sl.RUNNER = runner
    work = os.path.join(tmp, "workdir")
    os.makedirs(work)
    proc = sl.run_launcher("probe-plan", ["alpha"], work, env={"SL_PROBE": "merged"})
    cases.append(("run_launcher passes plan, argv, cwd and merged env to the runner",
                  proc.stdout == "probe-plan|alpha|workdir|merged"))
    cases.append(("run_launcher returns the runner's own exit code", proc.returncode == 3))
    kept = sl.run_launcher("probe-plan", ["beta"], work)
    cases.append(("NEGATIVE: env=None keeps the inherited environment rather than emptying it",
                  kept.returncode == 3 and kept.stdout.startswith("probe-plan|beta|workdir|")))

    attempts = os.path.join(tmp, 'attempts')
    with open(runner, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write("import os, sys\n"
                 "path = os.environ['SL_ATTEMPTS']\n"
                 "n = int(open(path).read()) + 1 if os.path.exists(path) else 1\n"
                 "open(path, 'w').write(str(n))\n"
                 "if n == 1:\n"
                 "    sys.stderr.write('REFUSED memory headroom')\n"
                 "    sys.exit(12)\n"
                 "sys.stdout.write('normal:' + sys.argv[2])\n")
    events = []
    real_run = sl.subprocess.run

    def traced_run(cmd, **kwargs):
        events.append('wait' if 'wait' in cmd and str(cmd[1]).endswith('launch_memory.py') else 'child')
        return real_run(cmd, **kwargs)

    with patch.object(_supervised_launch.subprocess, 'run', side_effect=traced_run):
        retried = sl.run_launcher('probe-plan', ['same-cell'], work,
                                  env={'SL_ATTEMPTS': attempts, 'LAUNCH_MEMORY_POLL_SEC': '1'})
    cases.append(('memory refusal retries to a normal CompletedProcess',
                  retried.returncode == 0 and retried.stdout == 'normal:same-cell'
                  and retried.stderr == ''))
    cases.append(('real admission runs before each attempt', events == ['wait', 'child', 'wait', 'child']))
    with open(attempts, encoding='utf-8') as fh:
        cases.append(('exit 12 starts no failed job: same job runs twice', fh.read() == '2'))
    events.clear()
    try:
        with patch.object(_supervised_launch.subprocess, 'run', side_effect=traced_run):
            sl.run_launcher('probe-plan', [], work, env={'LAUNCH_MEMORY_POLL_SEC': '0'})
    except sl.subprocess.CalledProcessError:
        cases.append(('invalid admission config dispatches nothing', events == ['wait']))
    else:
        cases.append(('invalid admission config dispatches nothing', False))

    failures = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", name))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
