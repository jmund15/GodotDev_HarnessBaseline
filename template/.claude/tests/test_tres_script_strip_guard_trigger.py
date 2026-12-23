#!/usr/bin/env python3
"""Proof for hooks/tres_script_strip_guard.py's two reports: each names the in-place repair and never a git restore,
which re-plants the old-format file. The pre-run form repairs the run's own project folder, not the caller's.

    python3 .claude/tests/test_tres_script_strip_guard_trigger.py
"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "tres_script_strip_guard.py")


SCRIPT = '[ext_resource type="Script" path="res://%s.cs" id="%s"]\n'
STRIP = 'resource_local_to_scene = ""'
BOUND = ('[gd_resource type="Resource" format=3]\n\n' + SCRIPT % ("P", 1) + SCRIPT % ("Q", 2) +
         '\n[sub_resource type="Resource" id="S"]\nscript = ExtResource("1")\n\n[resource]\nscript = ExtResource("2")\n')
STRIPPED = {
    "a sub-resource": BOUND.replace('script = ExtResource("1")', STRIP),
    "the resource itself": BOUND.replace('script = ExtResource("2")', STRIP),
    "both, their script rows gone": BOUND.replace('script = ExtResource("1")', STRIP).replace(
        'script = ExtResource("2")', STRIP).replace(SCRIPT % ("P", 1) + SCRIPT % ("Q", 2) + "\n", ""),
}


def run_target_repairs_the_run_folder(stripped):
    with tempfile.TemporaryDirectory() as tmp:
        run_tree, caller = os.path.join(tmp, "run"), os.path.join(tmp, "caller")
        os.mkdir(caller)
        subprocess.run(["git", "init", "-q", run_tree], check=True, stdin=subprocess.DEVNULL)
        probe = os.path.join(run_tree, "probe.tres")
        with open(probe, "w", newline="\n") as handle:
            handle.write(BOUND)
        for args in (["add", "."], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "base"]):
            subprocess.run(["git", "-C", run_tree, *args], check=True, stdin=subprocess.DEVNULL)
        with open(probe, "w", newline="\n") as handle:
            handle.write(stripped)
        proc = subprocess.run([sys.executable, HOOK, "--worktree", "--repair-inplace", "--run-target"], cwd=caller,
                              input=json.dumps({"tool_input": {"projectPath": run_tree}}),
                              capture_output=True, text=True, encoding="utf-8")
        with open(probe) as handle:
            text = handle.read()
        rows = [line for line in text.splitlines() if line]
        repaired = sorted(rows) == sorted(line for line in BOUND.splitlines() if line) and [
            line for line in rows if line.startswith(("[sub", "[res", "script"))] == [
            line for line in BOUND.splitlines() if line.startswith(("[sub", "[res", "script"))]
        try:
            said = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
        except (ValueError, KeyError):
            said = ""
        return proc.returncode == 0 and repaired and "Repaired 1 of 1" in said


def a_file_it_cannot_repair_is_not_counted():
    spec = importlib.util.spec_from_file_location('strip_repair', HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as tmp:
        probe = os.path.join(tmp, "probe.tres")
        with open(probe, "w", newline="\n") as handle:
            handle.write(STRIPPED["the resource itself"])
        module._git_run.run = lambda *_a, **_k: type("Out", (), {"text": BOUND.replace('script = ExtResource("2")\n', "")})
        return module.repair_inplace([(probe, 1, 0)])[1] == 0


def main():
    failures = []
    for what, stripped in STRIPPED.items():
        if not run_target_repairs_the_run_folder(stripped):
            failures.append("--run-target must repair %s in the run's folder and tell the agent" % what)
    if not a_file_it_cannot_repair_is_not_counted():
        failures.append("a file with no binding at HEAD must not count as repaired")
    spec = importlib.util.spec_from_file_location('strip_proof', HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    findings = [('Data/probe.tres', 1, 0)]
    module.find_strips = lambda *_a, **_k: findings
    for name, stream, action in [('report', 'stderr', lambda: module.report(findings)),
                                 ('worktree', 'stdout', lambda: module.worktree_scan())]:
        captured = io.StringIO()
        with getattr(contextlib, 'redirect_' + stream)(captured):
            action()
        message = captured.getvalue()
        if '--repair-inplace' not in message or 'git checkout' in message or 'git restore' in message:
            failures.append(name + ' must name only repair-inplace')
    for failure in failures:
        print("FAIL", failure)
    print(f"{'FAIL' if failures else 'OK'}: 2 reports and 4 repairs, {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
