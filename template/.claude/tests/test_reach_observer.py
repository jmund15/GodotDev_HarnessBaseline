"""Proof for the reach observer (`hooks/reach_observer.py`): one silent PreToolUse member per committing-call family
logs which declared units were in context, and never adds text or a deny.

The Edit-first case drives the real entries by subprocess against a planted checkout: a skill load, the
SessionStart(compact) rail, a transcript the way the client writes it after a compaction, then a harness `Edit`
through `pre_edit_dispatch.py`. The client is the stubbed boundary; its first live crossing is the class-reference
slice's run.

    python3 .claude/tests/test_reach_observer.py
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _reach_plant import HOOKS, IQ_UNIT, Plant  # noqa: E402

ORCH_ROWS = ".claude/skills/orchestration/reference/rows.md"

IQ_HOOKS = ".claude/skills/instruction_quality/reference/hooks.md"
RULE = ".claude/rules/planted_rule.md"
START = "SessionStart"


def _edit(plant, **extra):
    return plant.payload("Edit", {"file_path": plant.path(RULE), "old_string": "Text.", "new_string": "More."}, **extra)


def _compact(plant):
    start = {"hook_event_name": START, "source": "compact", "session_id": plant.sid, "cwd": plant.root}
    done = subprocess.run([sys.executable, os.path.join(HOOKS, "subagent_compaction_rail.py")], env=plant.env(),
                          input=json.dumps(start), capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout


def _loaded(plant):
    """A window holding the instruction_quality skill (the edit gate's requirement) and its delivered companion."""
    code, out, err = plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    assert code == 0 and IQ_UNIT in out.get("additionalContext", ""), (out, err)


def test_an_edit_after_the_delivery_logs_in_context_true_and_adds_no_text():
    plant = Plant()
    _loaded(plant)
    code, out, err = plant.run_hook("pre_edit_dispatch.py", _edit(plant))
    assert code == 0, err
    assert "permissionDecision" not in out, "the observer never denies"
    assert IQ_UNIT not in json.dumps(out), "and never re-delivers"
    rows = plant.log_rows()
    assert len(rows) == 1 and rows[0]["family"] == "harness-edit" and rows[0]["session"] == plant.sid, rows
    assert rows[0]["keys"] == [["companion", "instruction_quality"]]
    assert rows[0]["units"] == [{"path": IQ_HOOKS, "in_context": True, "keys": [["companion", "instruction_quality"]]}], rows
    assert set(rows[0]) >= {"session", "window", "call", "family", "keys", "units"}


def test_an_edit_with_the_skill_in_context_and_no_delivery_logs_false_and_still_allows():
    plant = Plant()
    plant.use()
    import _hook_state
    import _compaction_record
    _hook_state.mark_skill_in_context(plant.sid, "instruction_quality", "",
                                      digest=_compaction_record.skill_file_digest("instruction_quality", plant.root))
    code, out, err = plant.run_hook("pre_edit_dispatch.py", _edit(plant))
    assert code == 0 and "permissionDecision" not in out, (out, err)
    rows = plant.log_rows()
    assert [u["in_context"] for u in rows[0]["units"]] == [False], rows
    assert "additionalContext" not in out or "reach" not in out["additionalContext"].lower(), "the observer adds no text"


def test_a_delivery_written_after_the_edit_leaves_that_edits_row_false():
    plant = Plant()
    plant.use()
    import _hook_state
    import _compaction_record
    _hook_state.mark_skill_in_context(plant.sid, "instruction_quality", "",
                                      digest=_compaction_record.skill_file_digest("instruction_quality", plant.root))
    plant.run_hook("pre_edit_dispatch.py", _edit(plant))
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    plant.run_hook("pre_edit_dispatch.py", _edit(plant))
    rows = plant.log_rows()
    assert [r["units"][0]["in_context"] for r in rows] == [False, True], "a late delivery is a miss for the call it trailed"


def test_a_denied_edit_is_not_logged_as_committing():
    plant = Plant()
    code, out, err = plant.run_hook("pre_edit_dispatch.py", _edit(plant))
    assert code == 0 and out.get("permissionDecision") == "deny", (out, err)
    assert plant.log_rows() == [], "the gate denied: the call never committed"


def test_an_edit_outside_the_harness_logs_nothing():
    plant = Plant()
    _loaded(plant)
    plant.write("notes.txt", "x")
    code, out, err = plant.run_hook("pre_edit_dispatch.py", plant.payload(
        "Edit", {"file_path": plant.path("notes.txt"), "old_string": "x", "new_string": "y"}))
    assert code == 0 and plant.log_rows() == [], (out, err)


def test_the_first_edit_after_a_compaction_finds_the_companion_re_injected_before_it():
    plant = Plant()
    _loaded(plant)
    emitted = _compact(plant)
    assert IQ_UNIT in emitted, "the rail re-injects before any tool call of the new window"
    transcript = plant.transcript_after_compaction(["instruction_quality"])
    code, out, err = plant.run_hook("pre_edit_dispatch.py", _edit(plant, transcript_path=transcript))
    assert code == 0 and out.get("permissionDecision") != "deny", (out, err)
    rows = plant.log_rows()
    assert len(rows) == 1 and [(u["path"], u["in_context"]) for u in rows[0]["units"]] == [(IQ_HOOKS, True)], rows


def test_without_the_rail_the_first_edit_after_a_compaction_is_a_miss():
    plant = Plant()
    _loaded(plant)
    plant.use()
    import _hook_state
    _hook_state.clear_compaction_keys(plant.sid)  # a compaction no rail re-injected for
    transcript = plant.transcript_after_compaction(["instruction_quality"])
    code, out, err = plant.run_hook("pre_edit_dispatch.py", _edit(plant, transcript_path=transcript))
    assert code == 0 and out.get("permissionDecision") != "deny", (out, err)
    assert [u["in_context"] for u in plant.log_rows()[0]["units"]] == [False]


def test_the_window_id_is_the_compaction_stamp_no_second_marker():
    plant = Plant()
    _loaded(plant)
    plant.run_hook("pre_edit_dispatch.py", _edit(plant))
    _compact(plant)
    plant.run_hook("pre_edit_dispatch.py", _edit(plant, transcript_path=plant.transcript_after_compaction(["instruction_quality"])))
    first, second = plant.log_rows()
    assert first["window"] != second["window"], (first["window"], second["window"])
    plant.use()
    import _hook_state
    assert second["window"] == _hook_state.compaction_window(plant.sid)


def _obs():
    import reach_observer
    return reach_observer


def test_the_family_is_read_from_the_call_not_from_its_words():
    obs = _obs()
    plant = Plant()

    def bash(command):
        return plant.payload("Bash", {"command": command})

    assert obs.family_of(bash("git worktree remove ../wt")) == "worktree-retire"
    assert obs.family_of(bash("cd x && git -C ../repo worktree remove --force ../wt")) == "worktree-retire"
    assert obs.family_of(bash("git worktree list")) is None
    assert obs.family_of(bash("echo git worktree remove")) is None, "a mention is no call"
    assert obs.family_of(bash("git status")) is None
    assert obs.family_of(bash("python3 .claude/tools/sidecar_fanout.py --jobs j.json")) == "launch"
    assert obs.family_of(bash("cd /tmp && bash a/x_sidecar.sh -m flash")) == "launch"
    assert obs.family_of(bash("echo 'bash a/x_sidecar.sh -m f'")) is None, "a quoted launch line is no call"
    assert obs.family_of(plant.payload("Workflow", {"name": "x"})) == "launch"
    assert obs.family_of(plant.payload("Edit", {"file_path": plant.path(RULE)})) == "harness-edit"
    assert obs.family_of(plant.payload("Write", {"file_path": plant.path("notes.txt")})) is None
    assert obs.family_of(plant.payload("Read", {"file_path": plant.path(RULE)})) is None


def test_a_worktree_retire_through_the_bash_dispatcher_logs_a_row_and_a_denied_command_does_not():
    plant = Plant()
    _loaded(plant)
    code, out, err = plant.run_hook("pre_bash.py", plant.payload("Bash", {"command": "git worktree remove ../gone"}))
    assert code == 0 and out.get("permissionDecision") != "deny", (out, err)
    rows = plant.log_rows()
    assert len(rows) == 1 and rows[0]["family"] == "worktree-retire", rows
    assert [(u["path"], u["in_context"]) for u in rows[0]["units"]] == [(ORCH_ROWS, False)], "the retire's gated skill is orchestration"
    before = len(plant.log_rows())
    code, out, err = plant.run_hook("pre_bash.py", plant.payload(
        "Bash", {"command": "git worktree remove ../gone && grep -r foo ."}))
    assert code == 2 or out.get("permissionDecision") == "deny", (code, out, err)
    assert len(plant.log_rows()) == before, "a call a guard denied is never logged as committing"


ART_ROWS = ".claude/skills/orchestration/reference/art_rows.md"


def test_a_launch_row_lists_the_artifact_keys_its_named_files_carry_and_their_units():
    from _reach_plant import reference
    plant = Plant()
    plant.write(ART_ROWS, reference("Which row a job names", [("artifact", "rows")], "Art rows", "UNIT-ART-ROWS"))
    plant.write(".claude/scratch/jobs.json", json.dumps([{"label": "a", "kind": "scout", "rows": {"m1": "high"}}]))
    plant.write(".claude/scratch/plain.json", json.dumps([{"label": "a", "kind": "scout"}]))
    plant.use()
    import _reach
    row = _reach.observe("launch", plant.payload("Workflow", {"script": "x", "args": {"jobsFile": ".claude/scratch/jobs.json"}}))
    assert row["keys"] == [["companion", "orchestration"], ["artifact", "rows"], ["artifact", "slice-rows"]], row
    assert {u["path"]: u["keys"] for u in row["units"]} == {
        ORCH_ROWS: [["companion", "orchestration"]], ART_ROWS: [["artifact", "rows"]]}, row
    assert not any(u["in_context"] for u in row["units"]), row
    plain = _reach.observe("launch", plant.payload("Workflow", {"script": "x", "args": {"jobsFile": ".claude/scratch/plain.json"}}))
    assert plain["keys"] == [["companion", "orchestration"]] and [u["path"] for u in plain["units"]] == [ORCH_ROWS], plain
    edit = _reach.observe("harness-edit", _edit(plant))
    assert ["artifact", "rows"] not in edit["keys"], "only a launch names artifacts"


def test_a_rows_launch_keys_the_lean_field_only_while_the_session_is_lean():
    from _reach_plant import reference
    plant = Plant()
    plant.write(ART_ROWS, reference("Which row a job names", [("artifact", "rows")], "Art rows", "UNIT-ART-ROWS"))
    plant.write(".claude/scratch/jobs.json", json.dumps([{"label": "a", "kind": "scout", "rows": {"m1": "high"}}]))
    plant.write(".claude/scratch/plain.json", json.dumps([{"label": "a", "kind": "scout"}]))
    plant.use()
    import _reach
    import _reach_artifact
    launch = lambda jobs: _reach.observe("launch", plant.payload("Workflow", {"script": "x", "args": {"jobsFile": jobs}}))
    assert ["artifact", "lean"] not in launch(".claude/scratch/jobs.json")["keys"], "a normal session keys no lean"
    asked = []
    real = _reach_artifact.session_is_lean
    _reach_artifact.session_is_lean = lambda session_id: asked.append(session_id) or True
    try:
        assert ["artifact", "lean"] in launch(".claude/scratch/jobs.json")["keys"], "a lean rows launch keys lean"
        asked.clear()
        assert ["artifact", "lean"] not in launch(".claude/scratch/plain.json")["keys"], "lean alone is no rows launch"
        assert asked == [], "a launch with no rows field never reads the posture"
    finally:
        _reach_artifact.session_is_lean = real


def test_the_dispatcher_member_lists_place_the_observer_after_every_deny_and_before_every_rewrite():
    import pre_bash_dispatch
    import pre_edit_dispatch
    import pre_workflow_dispatch
    bash = [(getattr(m, "__name__", ""), tuple(argv)) for m, argv in pre_bash_dispatch.HOOKS]
    at = bash.index(("reach_observer", ()))
    assert bash[at + 1:] == [("bash_backslash_fidelity", ("--rewrite",))], "only the rewrite follows the observer"
    assert ("bash_backslash_fidelity", ("--deny",)) in bash[:at] and at > bash.index(("approving_gates", ()))
    edit = [name for name, _ in pre_edit_dispatch.CHAIN]
    assert edit.index("reach_observer") == edit.index("harness_edit_skill_reminder") + 1, edit
    flow = [getattr(m, "__name__", "") for m, _ in pre_workflow_dispatch.HOOKS]
    assert flow[-1] == "reach_observer", flow


def test_the_workflow_dispatcher_runs_the_observer_only_when_no_member_denied():
    import pre_workflow_dispatch as pwd
    plant = Plant()
    plant.use()
    import reach_observer

    class Stub:
        def __init__(self, name, verdict):
            self.__name__, self.__file__, self.verdict = name, name + ".py", verdict

        def main(self):
            sys.stdin.read()
            if self.verdict == "deny":
                sys.stdout.write(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "no"}}))
            return 0

    payload = json.dumps(plant.payload("Workflow", {"name": "planted"}))
    code, out, _ = pwd.dispatch(payload, ((Stub("deny_stub", "deny"), ()), (reach_observer, ())))
    assert code == 0 and "deny" in out and plant.log_rows() == [], "a denied launch is not logged"
    code, out, _ = pwd.dispatch(payload, ((Stub("allow_stub", "allow"), ()), (reach_observer, ())))
    assert code == 0 and out == "" and [r["family"] for r in plant.log_rows()] == ["launch"], (out, plant.log_rows())


def _marker_files(plant):
    found = []
    for base, _dirs, names in os.walk(plant.root):
        found += [os.path.join(base, n) for n in names if n == "workflow.results.json"]
    return found


def _launch(plant, args, deny=False, **extra):
    """One Workflow launch through the real dispatcher with the observer as its last member."""
    import pre_workflow_dispatch as pwd
    import reach_observer

    class Deny:
        __name__, __file__ = "deny_stub", "deny_stub.py"

        def main(self):
            sys.stdin.read()
            sys.stdout.write(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "no"}}))
            return 0

    members = ((Deny(), ()), (reach_observer, ())) if deny else ((reach_observer, ()),)
    return pwd.dispatch(json.dumps(plant.payload("Workflow", {"scriptPath": ".claude/workflows/dispatch.js",
                                                              "args": args}, **extra)), members)


def _post_launch(plant, args, **extra):
    """One Workflow PostToolUse through the real post dispatcher, whose artifact reader writes the results marker."""
    import post_edit_dispatch
    payload = plant.payload("Workflow", {"scriptPath": ".claude/workflows/dispatch.js", "args": args}, **extra)
    return post_edit_dispatch.dispatch(payload, chain=(("task_brief_facts", "emitter"),))


def test_a_workflow_launch_marks_the_deliverables_its_run_will_spill():
    plant = Plant()
    plant.use()
    import _reach
    spill = plant.path(".claude/scratch/run1/out")
    # the shape the fan-out writes and the client records: `args.jobsFile` names a file holding `{jobs, spillDir}`
    plant.write(".claude/scratch/run1/native.args.json", json.dumps({"jobs": [
        {"label": "scout one", "kind": "scout"}, {"label": "author", "kind": "author"}], "spillDir": spill}))
    os.makedirs(spill)
    plant.write(".claude/scratch/run1/out/context.md", "a brief")
    code, _out, _err = _post_launch(plant, {"jobsFile": ".claude/scratch/run1/native.args.json"})
    assert code == 0
    kind = lambda name: " ".join(_reach.read_artifact_kinds(spill + "/" + name))  # noqa: E731
    assert kind("scout_one.md") == "workflow-result" and kind("author.md") == "workflow-result"
    assert kind("author.reply.md") == "workflow-result", "a job's trailing reply is its deliverable's"
    assert kind("context.md") == "" and kind("scout_one.json") == "", "a file the run does not deliver is no result"


def test_a_launch_with_inline_args_and_a_relative_spill_dir_marks_the_run_under_its_checkout():
    plant = Plant()
    plant.use()
    import _reach
    _post_launch(plant, {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": ".claude/scratch/run2/spill",
                    "__repoRoot": plant.root})
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/solo.md"))) == "workflow-result"
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/other.md"))) == ""
    _post_launch(plant, {"jobs": [{"label": "second", "kind": "scout"}], "spillDir": ".claude/scratch/run2/spill",
                    "__repoRoot": plant.root})
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/solo.md"))) == "workflow-result",         "a second launch into the folder adds its labels and keeps the first's"
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/second.md"))) == "workflow-result"


def test_a_fault_in_observe_is_returned_as_data_and_the_dispatchers_join_tells_it_once_per_window():
    plant = Plant()
    plant.use()
    import _reach
    import pre_edit_dispatch
    import reach_observer
    saved = _reach.observe

    def broken(family, payload):
        raise OSError("planted observer fault")

    _reach.observe = broken
    try:
        first = reach_observer.process(_edit(plant))
        assert "planted observer fault" in first["fault"] and "deny" not in first and "context" not in first, first
        told = [pre_edit_dispatch.dispatch(_edit(plant), chain=(("reach_observer", "advisory"),))[1] for _ in range(2)]
    finally:
        _reach.observe = saved
    assert "planted observer fault" in told[0] and told[1] == "", "one note per window, told by the join"


def test_the_observer_entry_runs_standalone_and_prints_nothing_for_an_unwatched_call():
    plant = Plant()
    code, out, err = plant.run_hook("reach_observer.py", plant.payload("Read", {"file_path": plant.path(RULE)}))
    assert code == 0 and out == {} and err == "", (out, err)
    code, out, err = plant.run_hook("reach_observer.py", _edit(plant))
    assert code == 0 and out == {} and [r["family"] for r in plant.log_rows()] == ["harness-edit"], (out, err)


def main():
    names = sorted(name for name in globals() if name.startswith("test_"))
    failed = []
    for name in names:
        try:
            globals()[name]()
            print("ok   ", name)
        except Exception as exc:  # noqa: BLE001 - report every case
            import traceback
            traceback.print_exc()
            print("FAIL ", name, "-", type(exc).__name__, exc)
            failed.append(name)
    if failed:
        print("\n%d FAILED" % len(failed))
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
