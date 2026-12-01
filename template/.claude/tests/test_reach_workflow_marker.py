"""Proof that the `workflow.results.json` marker is written at the PostToolUse of a Workflow launch
(`hooks/task_brief_facts.py`, through `_reach_artifact.launch_results`), not on the PreToolUse launch path
(`hooks/reach_observer.py`): only a launch the client accepted is marked, the launch path holds no lock, the call's files
are parsed once per event, and a marker fault is the marker's own.

Planted checkouts (`_reach_plant.Plant`), dispatchers driven in process; the client is the stubbed boundary.

    python3 -m pytest -q .claude/tests/test_reach_workflow_marker.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _reach_plant import (  # noqa: E402
    JOBS, added_context, Broken, carry_plant, Counted, fault_unspent, launch_workflow, marker_files, Plant,
    post_launch_workflow)

JOBS = JOBS


SPILL = ".claude/scratch/run9/spill"


def _kinds(plant, name):
    import _reach
    return " ".join(_reach.read_artifact_kinds(plant.path(SPILL + "/" + name)))


def test_the_post_tool_use_of_a_workflow_launch_writes_the_marker_from_the_args_the_engine_ran_with():
    plant = Plant()
    plant.use()
    # the shape `pre_workflow_dispatch` hands the engine: `jobsFile` expanded into the call, `__repoRoot` injected
    args = {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": SPILL, "__repoRoot": plant.root}
    code, _out, err = post_launch_workflow(plant, args)
    assert code == 0 and _kinds(plant, "solo.md") == "workflow-result", err
    assert _kinds(plant, "other.md") == ""


def test_the_pre_tool_use_launch_path_writes_no_marker_and_a_launch_never_run_is_never_marked():
    plant = Plant()
    plant.use()
    args = {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": SPILL, "__repoRoot": plant.root}
    code, _out, _err = launch_workflow(plant, args)
    assert code == 0 and marker_files(plant) == [], "PreToolUse is before the client's verdict on the call"
    launch_workflow(plant, args, deny=True)
    assert marker_files(plant) == []


def test_a_post_tool_use_launch_with_no_spill_dir_no_job_a_review_agents_spec_or_a_spill_dir_outside_scratch_writes_no_marker():
    plant = Plant()
    plant.use()
    jobs = [{"label": "solo", "kind": "scout"}]
    post_launch_workflow(plant, {"jobs": jobs, "__repoRoot": plant.root})
    post_launch_workflow(plant, {"spillDir": SPILL, "__repoRoot": plant.root})
    post_launch_workflow(plant, {"jobs": jobs, "spillDir": "docs/elsewhere", "__repoRoot": plant.root})
    post_launch_workflow(plant, {"agents": [{"label": "seat", "prompt": "x"}], "spillDir": SPILL, "__repoRoot": plant.root})
    assert marker_files(plant) == []


def test_a_launch_names_its_files_once_per_event_in_the_post_and_the_pre_path():
    import _reach_artifact
    plant = carry_plant(1)
    plant.write(".claude/scratch/run9/native.args.json", json.dumps(
        {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": plant.path(SPILL)}))
    args = {"jobsFile": ".claude/scratch/run9/native.args.json"}
    with Counted(_reach_artifact, "launch_artifacts") as post:
        post_launch_workflow(plant, args)
    assert post.calls == 1, post.calls
    assert _kinds(plant, "solo.md") == "workflow-result", "the jobs file the call names carries the spill dir"
    with Counted(_reach_artifact, "launch_artifacts") as pre:
        launch_workflow(plant, args)
    assert pre.calls == 1, pre.calls


def _expanded(plant, rel, jobs_file, inline=None):
    """The args a real PostToolUse carries: what `_dispatch_pins.expanded_args` returns for a call naming `jobs_file`,
    plus the `__repoRoot` the dispatcher injects."""
    import _dispatch_pins
    plant.write(rel, json.dumps(jobs_file))
    args = _dispatch_pins.expanded_args({"args": dict({"jobsFile": rel}, **(inline or {}))}, plant.root)
    assert args and "jobsFile" not in args and args["__jobsFile"] == rel, args
    return dict(args, __repoRoot=plant.root)


def _results(plant, args):
    """`launch_results` over a PostToolUse payload of `args`, with how many times it parsed a jobs object."""
    import _reach_artifact
    payload = plant.payload("Workflow", {"scriptPath": ".claude/workflows/dispatch.js", "args": args})
    with Counted(_reach_artifact, "_jobs") as parsed:
        found = _reach_artifact.launch_results(payload)
    return found, parsed.calls


def test_a_launch_the_dispatcher_expanded_is_parsed_once_and_still_marked():
    plant = carry_plant(1)
    rel = ".claude/scratch/run9/native.args.json"
    args = _expanded(plant, rel, {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": SPILL})
    found, parses = _results(plant, args)
    assert found == [(plant.path(SPILL), ["solo"])] and parses == 1, (found, parses)
    post_launch_workflow(plant, args)
    assert _kinds(plant, "solo.md") == "workflow-result"
    # unexpanded `jobsFile` (the PreToolUse shape) and inline args carry no `__` path: each source is read once
    other = Plant()
    other.use()
    other.write(rel, json.dumps({"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": SPILL}))
    assert _results(other, {"jobsFile": rel, "__repoRoot": other.root})[1] == 1
    assert _results(other, {"jobs": [{"label": "solo"}], "spillDir": SPILL, "__repoRoot": other.root})[1] == 1


def test_an_expanded_launch_keeps_an_inline_spill_dir_and_survives_a_missing_file():
    plant = carry_plant(1)
    rel = ".claude/scratch/run9/native.args.json"
    args = _expanded(plant, rel, {"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": ".claude/scratch/run9/file_spill"},
                     inline={"spillDir": SPILL})
    found, parses = _results(plant, args)
    assert found == [(plant.path(SPILL), ["solo"])] and parses == 1, "the engine ran with the inline spillDir: %r" % found
    os.remove(plant.path(rel))
    found, parses = _results(plant, args)
    assert found == [(plant.path(SPILL), ["solo"])] and parses == 1, "a file that is gone leaves the args to speak"
    stale = dict(args, __jobsFile=".claude/scratch/run9/other.json")
    plant.write(".claude/scratch/run9/other.json", json.dumps({"jobs": [{"label": "extra", "kind": "scout"}], "spillDir": SPILL}))
    found, _ = _results(plant, dict(stale, __jobsFile=".claude/scratch/run9/not_the_file.json"))
    assert found == [(plant.path(SPILL), ["solo"])], "a launch reads only the file its args name"


def test_an_expanded_args_file_launch_is_parsed_once_too():
    import pre_workflow_dispatch
    plant = carry_plant(1)
    given = ".claude/scratch/af/args.json"
    plant.write(given, json.dumps({"jobs": [{"label": "solo", "kind": "scout"}], "spillDir": SPILL}))
    args = pre_workflow_dispatch.expand_args_file(plant.payload("Workflow", {"args": {"argsFile": given}}),
                                                  plant.root)["updatedInput"]["args"]
    assert args["__argsFile"] == given, args
    found, parses = _results(plant, dict(args, __repoRoot=plant.root))
    assert found == [(plant.path(SPILL), ["solo"])] and parses == 1, (found, parses)


def test_launch_results_reads_no_file_when_it_is_handed_the_pairs():
    import _reach_artifact
    plant = Plant()
    plant.use()
    payload = plant.payload("Workflow", {"args": {"jobsFile": ".claude/scratch/never/read.json"}})
    pairs = [(plant.path(".claude/scratch/never/read.json"),
              json.dumps({"jobs": [{"label": "solo"}], "spillDir": plant.path(SPILL)}))]
    with Counted(_reach_artifact, "launch_artifacts") as spy:
        found = _reach_artifact.launch_results(payload, pairs)
    assert spy.calls == 0 and found == [(plant.path(SPILL), ["solo"])], (spy.calls, found)


def test_a_marker_fault_is_the_markers_own_and_hides_neither_the_units_nor_the_launch():
    import _reach_artifact
    plant = carry_plant(1)
    args = {"argsFile": JOBS, "jobs": [{"label": "solo", "kind": "scout"}], "spillDir": SPILL, "__repoRoot": plant.root}
    with Broken(_reach_artifact, "launch_results"):
        code, out, err = post_launch_workflow(plant, args)
    assert code == 0 and "TOKEN-car_a " in added_context(out), "the artifact's units still arrive"
    assert "marker" in err and "planted fault" in err and "[reach]" not in added_context(out), err
    assert fault_unspent(plant), "a marker fault is no lost delivery, so it never spends the window's fault mark"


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
