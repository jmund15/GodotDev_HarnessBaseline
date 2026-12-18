#!/usr/bin/env python3
"""Commit-detection proof for hooks/prototype_containment_guard.py.

The shared commit-guard tables run over this guard on the one built template repository: `_commit_guard_cases.run_for`
(common and planted staged-index detection) and `_merge_guard_cases.merge_run_for` (merge-scope arms and must-allow
cases) decide in process on copies of the template, with one spawned CLI run (`cli_case`). The guard's own both-checks
decision follows: one commit planting both violations is denied naming both, and each check still fires when the
other raises.

    python3 .claude/tests/test_prototype_containment_guard_commit_detection.py
"""
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(os.path.dirname(HERE), "hooks")
sys.path.insert(0, HERE)
sys.path.insert(0, HOOKS)
import _hook_call  # noqa: E402
from _commit_guard_cases import _write_files, cli_case, fresh_copy, run_for  # noqa: E402
from _merge_guard_cases import _git, _write, merge_run_for  # noqa: E402

import prototype_containment_guard as pcg  # noqa: E402

GUARD = "prototype_containment_guard.py"


# --- Both checks: one commit that breaks both prototype_containment_guard rules --------------------------------
PROTO_PATH = "prototypes/planted/scene.tscn"
MARKER_PATH = "Game/Planted.cs"
SLUG = "planted-slug"


def _both_violations_repo():
    repo = fresh_copy()
    _write_files(repo, {PROTO_PATH: "[gd_scene format=3]\n",
                        MARKER_PATH: "// PROVISIONAL(%s)\nclass Planted {}\n" % SLUG})
    _git(repo, ["add", "-A"])
    return repo


def _payload(repo):
    return {"tool_name": "Bash", "session_id": "s1", "cwd": repo,
            "tool_input": {"command": "git commit -q -F m"}}


def _in_process(repo, raising=None):
    """Run the guard's hook() on one commit payload; `raising` names a check forced to raise. Returns stdout, stderr."""
    originals = {name: getattr(pcg, name) for name in ("_containment", "_totality")}

    def boom(_commit):
        raise RuntimeError("forced failure")

    if raising:
        boom.__name__ = raising
        setattr(pcg, raising, boom)
    stdin, out, err = sys.stdin, io.StringIO(), io.StringIO()
    try:
        sys.stdin = io.StringIO(json.dumps(_payload(repo)))
        with redirect_stdout(out), redirect_stderr(err):
            pcg.hook()
    finally:
        sys.stdin = stdin
        for name, fn in originals.items():
            setattr(pcg, name, fn)
    return out.getvalue(), err.getvalue()


def _reason(stdout):
    if not stdout.strip():
        return None
    out = json.loads(stdout).get("hookSpecificOutput", {})
    return out.get("permissionDecisionReason") if out.get("permissionDecision") == "deny" else None


def both_checks_proof():
    results = []
    repo = _both_violations_repo()
    code, stdout, stderr, out = _hook_call.call(os.path.join(HOOKS, "prototype_containment_guard.py"),
                                                json.dumps(_payload(repo)), cwd=repo, argv=["--hook"])
    verdict = "crash" if code not in (0, 2) or "Traceback (most recent call last)" in stderr else (
        "deny" if code == 2 or out.get("permissionDecision") == "deny" else "allow")
    reason = out.get("permissionDecisionReason") or _reason(_in_process(repo)[0]) or ""
    results.append(("one commit planting both violations denies", verdict == "deny", stderr[-200:]))
    results.append(("that one deny names the unregistered prototypes path",
                    PROTO_PATH in reason, reason[-200:]))
    results.append(("that one deny names the unregistered PROVISIONAL slug", SLUG in reason, reason[-200:]))

    for raising, other, expected in (("_containment", "totality", SLUG),
                                     ("_totality", "containment", PROTO_PATH)):
        stdout, stderr = _in_process(repo, raising)
        reason = _reason(stdout) or ""
        results.append(("with %s forced to raise, the %s deny still fires" % (raising, other),
                        expected in reason, (stdout + stderr)[-200:]))
        results.append(("with %s forced to raise, the miss is named on stderr" % raising,
                        raising in stderr, stderr[-200:]))

    failures = [(label, tail) for label, ok, tail in results if not ok]
    for label, ok, _tail in results:
        print("%-4s prototype_containment_guard.py: %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d both-checks cases pass" % (len(results) - len(failures), len(results)))
    for label, tail in failures:
        print("  FAIL %s -> %r" % (label, tail))
    return 1 if failures else 0


def main():
    failures = 0
    failures += run_for(GUARD)
    failures += merge_run_for(GUARD)
    failures += cli_case(GUARD)
    failures += both_checks_proof()
    if failures:
        print("\nFAILED: %d proof groups failed" % failures)
        return 1
    print("all ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
