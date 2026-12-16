#!/usr/bin/env python3
"""Both-checks proof for hooks/prototype_containment_guard.py: one commit that breaks both its rules.

The shared cases plant one violation at a time. These two cover what the merge added:
  1. A commit with an unregistered `prototypes/` path AND an unregistered `// PROVISIONAL(<slug>)` marker
     gets one deny whose reason names both.
  2. Each check raising on its own leaves the other check's deny in force (each check fails open alone).

    python3 .claude/tests/test_prototype_containment_guard_both_checks.py
"""
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
from _commit_guard_cases import _git, _make_repo, _run, _write_files  # noqa: E402

import prototype_containment_guard as guard  # noqa: E402

PROTO_PATH = "prototypes/planted/scene.tscn"
MARKER_PATH = "Game/Planted.cs"
SLUG = "planted-slug"


def _both_violations_repo():
    repo = _make_repo()
    _write_files(repo, {PROTO_PATH: "[gd_scene format=3]\n",
                        MARKER_PATH: "// PROVISIONAL(%s)\nclass Planted {}\n" % SLUG})
    _git(repo, "add", "-A")
    return repo


def _payload(repo):
    return {"tool_name": "Bash", "session_id": "s1", "cwd": repo,
            "tool_input": {"command": "git commit -q -F m"}}


def _in_process(repo, raising=None):
    """Run the guard's hook() on one commit payload; `raising` names a check forced to raise. Returns stdout, stderr."""
    originals = {name: getattr(guard, name) for name in ("_containment", "_totality")}

    def boom(_commit):
        raise RuntimeError("forced failure")

    if raising:
        boom.__name__ = raising
        setattr(guard, raising, boom)
    stdin, out, err = sys.stdin, io.StringIO(), io.StringIO()
    try:
        sys.stdin = io.StringIO(json.dumps(_payload(repo)))
        with redirect_stdout(out), redirect_stderr(err):
            guard.hook()
    finally:
        sys.stdin = stdin
        for name, fn in originals.items():
            setattr(guard, name, fn)
    return out.getvalue(), err.getvalue()


def _reason(stdout):
    if not stdout.strip():
        return None
    out = json.loads(stdout).get("hookSpecificOutput", {})
    return out.get("permissionDecisionReason") if out.get("permissionDecision") == "deny" else None


def main():
    repo = _both_violations_repo()
    results = []

    verdict, tail = _run("prototype_containment_guard.py", _payload(repo), repo)
    reason = _reason(_in_process(repo)[0]) or ""
    results.append(("one commit planting both violations denies", verdict == "deny", tail))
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
    print("\n%d/%d cases pass" % (len(results) - len(failures), len(results)))
    for label, tail in failures:
        print("  FAIL %s -> %r" % (label, tail))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
