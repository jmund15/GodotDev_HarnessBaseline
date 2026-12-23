"""Proof for `hooks/reach_carry.py`, the PreToolUse member that carries pending reference units: its place in each
dispatcher, the Workflow results marker the launch path leaves to PostToolUse, and its registered entry.

    python3 .claude/tests/test_reach_carry_pre.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _reach_plant import RULE, Plant, post_launch_workflow, rule_edit  # noqa: E402


def test_the_dispatcher_member_lists_place_the_carry_after_every_deny():
    import pre_bash_dispatch
    import pre_edit_dispatch
    import pre_workflow_dispatch
    bash = [(getattr(m, "__name__", ""), tuple(argv)) for m, argv in pre_bash_dispatch.HOOKS]
    at = bash.index(("reach_carry", ()))
    assert bash[at + 1:] == [], "nothing that can refuse a call follows the carry"
    assert at > bash.index(("approving_gates", ()))
    edit = [name for name, _ in pre_edit_dispatch.CHAIN]
    assert edit.index("reach_carry") == edit.index("harness_edit_skill_reminder") + 1, edit
    flow = [getattr(m, "__name__", "") for m, _ in pre_workflow_dispatch.HOOKS]
    assert flow[-1] == "reach_carry", flow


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
    code, _out, _err = post_launch_workflow(plant, {"jobsFile": ".claude/scratch/run1/native.args.json"})
    assert code == 0
    kind = lambda name: " ".join(_reach.read_artifact_kinds(spill + "/" + name))  # noqa: E731
    assert kind("scout_one.md") == "workflow-result" and kind("author.md") == "workflow-result"
    assert kind("author.reply.md") == "workflow-result", "a job's trailing reply is its deliverable's"
    assert kind("context.md") == "" and kind("scout_one.json") == "", "a file the run does not deliver is no result"


def test_a_launch_with_inline_args_and_a_relative_spill_dir_marks_the_run_under_its_checkout():
    plant = Plant()
    plant.use()
    import _reach
    post_launch_workflow(plant, {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": ".claude/scratch/run2/spill",
                    "__repoRoot": plant.root})
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/solo.md"))) == "workflow-result"
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/other.md"))) == ""
    post_launch_workflow(plant, {"jobs": [{"label": "second", "kind": "scout"}], "spillDir": ".claude/scratch/run2/spill",
                    "__repoRoot": plant.root})
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/solo.md"))) == "workflow-result",         "a second launch into the folder adds its labels and keeps the first's"
    assert " ".join(_reach.read_artifact_kinds(plant.path(".claude/scratch/run2/spill/second.md"))) == "workflow-result"


def test_the_carry_entry_runs_standalone_and_prints_nothing_with_nothing_pending():
    plant = Plant()
    code, out, err = plant.run_hook("reach_carry.py", plant.payload("Read", {"file_path": plant.path(RULE)}),
                                    spawn=True)
    assert code == 0 and out == {} and err == "", (out, err)
    code, out, err = plant.run_hook("reach_carry.py", rule_edit(plant))
    assert code == 0 and out == {}, (out, err)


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
