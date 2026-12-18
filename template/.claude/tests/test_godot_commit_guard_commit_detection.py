#!/usr/bin/env python3
"""Commit-detection proof for the two tres commit guards: hooks/tres_nullstrip_guard.py and
hooks/tres_script_strip_guard.py.

One proof over the two guards on one built repository: `_commit_guard_cases.run_for` (common and
planted staged-index detection) and `_merge_guard_cases.merge_run_for` (merge-scope arms and
must-allow cases) run in process on copies of the one template repository, with one spawned CLI
run per guard (`cli_case`). The guard-specific decisions the separate files carried stay here: the
two deny-text decisions, the incoming-removal merge decision and the one-blob-read decision.
`prototype_containment_guard.py`'s commit-detection cases live in its own named proof,
test_prototype_containment_guard_commit_detection.py.

    python3 .claude/tests/test_godot_commit_guard_commit_detection.py
"""
import io
import json
import os
import sys
from contextlib import ExitStack
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(os.path.dirname(HERE), "hooks")
sys.path.insert(0, HERE)
sys.path.insert(0, HOOKS)
from _commit_guard_cases import cli_case, fresh_copy, run_for  # noqa: E402
from _merge_guard_cases import (_git, _init_repo, _install_hooks, _run, _write, merge_run_for)  # noqa: E402

import tres_nullstrip_guard as nullstrip  # noqa: E402
import tres_script_strip_guard as scriptstrip  # noqa: E402

GUARDS = ("tres_nullstrip_guard.py", "tres_script_strip_guard.py")


def deny_text_proof():
    """Both tres guards' deny reasons cite the Godot file rules and name the fix token a reader acts on."""
    fails = 0
    payload = {"tool_name": "Bash", "cwd": os.getcwd(), "tool_input": {"command": "git commit -F msg"}}
    for guard, patches, token, label in (
            (nullstrip, (patch.object(nullstrip, "find_strips", return_value=([("Hub/hub.tscn", "CameraHeight")], [], [])),),
             "Set the explicit value", "null-strip deny cites Godot file rules and names the explicit value fix"),
            (scriptstrip, (patch.object(scriptstrip, "find_strips", return_value=[("Data/a.tres", 1, 0)]),),
             "Restore the binding", "script-strip deny cites Godot file rules and names the restore step")):
        output = io.StringIO()
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(patch.object(guard, "report"))
            stack.enter_context(patch.object(guard.sys, "stdin", io.StringIO(json.dumps(payload))))
            stack.enter_context(patch.object(guard.sys, "stdout", output))
            exit_code = guard.hook()
        try:
            result = json.loads(output.getvalue())["hookSpecificOutput"]
            reason = result["permissionDecisionReason"]
            decision = result["permissionDecision"]
        except (KeyError, ValueError):
            reason, decision = "", ""
        ok = exit_code == 0 and decision == "deny" and "rules/godot_files.md" in reason and token in reason
        fails += not ok
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    return 1 if fails else 0


def _removal_merge(resolution_removes):
    """A repo stopped mid-merge on a scene both parents changed. `resolution_removes=False`: the
    incoming parent deleted the authored `MaxSlots = 12` and the merge carries that deletion.
    True: neither parent deleted it; the merge resolution itself does."""
    pad = "".join('\n[node name="Pad%d" type="Node" parent="."]\n' % i for i in range(4))
    scene = '[gd_scene format=3]\n\n[node name="Inv" type="Node"]\nMaxSlots = %s\n' + pad + 'Extra = %s\n' + pad + 'Other = %s\n'
    repo = _init_repo()
    _write(repo, {"Game/Inv.cs": "public partial class Inv\n{\n    [Export] public int MaxSlots { get; set; } = 24;\n}\n",
                  "Game/inv.tscn": scene % (12, 1, 1)})
    _git(repo, ["add", "-A"])
    _git(repo, ["commit", "-q", "-m", "base"])
    _git(repo, ["checkout", "-q", "-b", "upstream"])
    upstream = scene % (12, 1, 2) if resolution_removes else scene.replace("MaxSlots = %s\n", "") % (1, 2)
    _write(repo, {"Game/inv.tscn": upstream})
    _git(repo, ["commit", "-q", "-am", "upstream"])
    _git(repo, ["checkout", "-q", "-"])
    _git(repo, ["checkout", "-q", "-b", "work"])
    _write(repo, {"Game/inv.tscn": scene % (12, 2, 1)})
    _git(repo, ["commit", "-q", "-am", "work"])
    _git(repo, ["merge", "--no-commit", "--no-ff", "upstream"], check=False)
    if resolution_removes:
        _write(repo, {"Game/inv.tscn": scene.replace("MaxSlots = %s\n", "") % (2, 2)})
        _git(repo, ["add", "-A"])
    _install_hooks(repo, "tres_nullstrip_guard.py")
    return repo


def incoming_removal_proof(states):
    fails = 0
    for resolution_removes, expected, label in (
            (False, "allow", "a merge carrying the incoming parent's own removal of an authored value is allowed"),
            (True, "deny", "a merge resolution that removes an authored value neither parent removed is denied")):
        repo = fresh_copy(states[resolution_removes])
        verdict, reason = _run(repo, "tres_nullstrip_guard.py", "git commit -q -F m")
        ok = verdict == expected
        fails += not ok
        print("%-4s %s%s" % ("ok" if ok else "FAIL", label, "" if ok else " (got %s: %s)" % (verdict, reason[-200:])))
    return 1 if fails else 0


def blob_read_proof(state):
    """One hook run reads each (ref, path) blob once, however many findings name the file."""
    repo = fresh_copy(state)
    rows = lambda tag: [("Game/inv.tscn", "%s%d" % (tag, i), "1") for i in range(4)]
    shows = []
    real = nullstrip.run_git

    def counting(args, cwd, env=None):
        if args and args[0] == "show":
            shows.append(args[1])
        return real(args, cwd, env)

    payload = {"tool_name": "Bash", "cwd": repo, "tool_input": {"command": "git commit -q -F m"}}
    previous = os.getcwd()
    try:
        with patch.object(nullstrip, "find_strips", return_value=(rows("N"), rows("L"), rows("U"))), \
                patch.object(nullstrip, "report"), patch.object(nullstrip, "run_git", counting), \
                patch.object(nullstrip.sys, "stdin", io.StringIO(json.dumps(payload))), \
                patch.object(nullstrip.sys, "stdout", io.StringIO()):
            nullstrip.hook()
    finally:
        os.chdir(previous)
    ok = bool(shows) and len(shows) == len(set(shows))
    print("%-4s a hook run reads each staged/incoming blob once across 12 findings on one file (%d reads, %d distinct)"
          % ("ok" if ok else "FAIL", len(shows), len(set(shows))))
    return 0 if ok else 1


def main():
    failures = 0
    for guard in GUARDS:
        failures += run_for(guard)
        failures += merge_run_for(guard)
        failures += cli_case(guard)
    failures += deny_text_proof()
    removal = {False: _removal_merge(False), True: _removal_merge(True)}
    failures += incoming_removal_proof(removal)
    failures += blob_read_proof(removal[True])
    if failures:
        print("\nFAILED: %d proof groups failed" % failures)
        return 1
    print("all ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
