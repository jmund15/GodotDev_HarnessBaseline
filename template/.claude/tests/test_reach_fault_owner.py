"""Proof for the three reach contracts the third review round redesigned (`hooks/_hook_parts.py` `join_contexts`,
`hooks/task_brief_facts.py`, `hooks/post_edit_dispatch.py`):

- One owner for a fault note. An emitter returns a fault as data beside its context and never spends the once-per-window
  `reach_fault` mark; only `join_contexts`, the one place a dispatcher fits contexts, tells it, where it fits, and then
  spends the mark. A fault that does not fit leaves the mark for a later event.
- A unit an emitter does not deliver past the dispatcher's deadline is recorded pending, never dropped, so a later,
  unrelated event delivers it through the carry.
- The `workflow.results.json` marker is written at PostToolUse of the Workflow call, from the artifact reader, so only a
  launch the client accepted is marked and the PreToolUse launch path writes nothing.

Planted checkouts (`_reach_plant.Plant`), dispatchers driven in process; the client is the stubbed boundary.

    python3 -m pytest -q .claude/tests/test_reach_fault_owner.py
"""
import ast
import json
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _reach_plant import (  # noqa: E402
    CHAIN, JOBS, REFS, added_context, Broken, carry_plant, Counted, fake_hook, fault_unspent, jobs_write, pending_units,
    PendingWritesFail, Plant, post_edit_context, reach_modules, read_event_context, reference, rule_edit, tight_plant,
    unit_names, unit_tokens)

HOOKS = os.path.join(os.path.dirname(HERE), "hooks")
REFS, JOBS = REFS, JOBS


def _fault_line(detail="planted fault"):
    import _reach
    return _reach.fault_text(OSError(detail), "the planted delivery was lost")


# --- join_contexts is the one owner of a fault note --------------------------------------------------------------

def test_join_tells_a_fault_only_where_it_fits_and_only_then_spends_the_mark():
    from _hook_parts import HOOK_TEXT_CAP, CONTEXT_SEP, join_contexts
    plant = Plant()
    plant.use()
    line, payload = _fault_line(), plant.payload("Read", {})
    full = "F" * (HOOK_TEXT_CAP - 10)
    text, notes = join_contexts([("full", full)], faults=[line], payload=payload)
    assert text == full, "a fault that does not fit never displaces a context"
    assert any("planted fault" in note for note in notes), "the user is told on the join's own stderr list"
    text, _ = join_contexts([("small", "SMALL")], faults=[line], payload=payload)
    assert text == "SMALL" + CONTEXT_SEP + line, "the next event with room tells it, behind the kept contexts"
    text, _ = join_contexts([("small", "SMALL")], faults=[line], payload=payload)
    assert text == "SMALL", "once per window"
    text, _ = join_contexts([], faults=[line], payload=dict(payload, agent_id="agent-a1"))
    assert text == line, "a subagent's window has its own mark"


def test_join_leaves_a_fault_that_fits_exactly_and_drops_one_a_character_over():
    from _hook_parts import CONTEXT_SEP, HOOK_TEXT_CAP, join_contexts
    plant = Plant()
    plant.use()
    line = _fault_line()
    room = len(line)
    kept = "K" * (HOOK_TEXT_CAP - len(CONTEXT_SEP) - room)
    text, _ = join_contexts([("a", kept)], faults=[line], payload=plant.payload("Read", {}))
    assert len(text) == HOOK_TEXT_CAP and text.endswith(line), "a fault that fills the cap exactly rides"
    other = Plant()
    other.use()
    text, _ = join_contexts([("a", kept + "K")], faults=[line], payload=other.payload("Read", {}))
    assert line not in text and len(text) <= HOOK_TEXT_CAP
    assert fault_unspent(other), "one character over: not told, mark unspent"


def test_a_fault_with_no_context_is_the_whole_value():
    from _hook_parts import join_contexts
    plant = Plant()
    plant.use()
    line = _fault_line()
    text, _ = join_contexts([], faults=[line], payload=plant.payload("Read", {}))
    assert text == line


def test_a_fault_raised_once_with_no_room_is_told_by_an_unrelated_later_event_and_only_once():
    import _hook_state
    import _reach
    from _hook_parts import join_contexts
    plant = carry_plant(1)
    line, payload = _fault_line(), plant.payload("Read", {})
    text, notes = join_contexts([("full", _fill())], faults=[line], payload=payload)
    assert line not in text and any("planted fault" in note for note in notes)
    assert _hook_state.read_pending(plant.sid, "") == [], "a fault is not a unit"
    later = read_event_context(plant)
    assert "[reach]" in later and "planted fault" in later, "the later event, which raised no fault itself, tells it"
    assert "planted fault" not in read_event_context(plant), "told once"
    assert "planted fault" not in post_edit_context(plant), "told once, whichever event comes next"
    assert not fault_unspent(plant), "telling it spent the window's mark"


def test_a_kept_fault_belongs_to_the_agent_that_raised_it_and_waits_through_a_value_with_no_room():
    import post_edit_dispatch
    from _hook_parts import join_contexts
    plant = carry_plant(1)
    line = _fault_line()
    join_contexts([("full", _fill())], faults=[line], payload=plant.payload("Read", {}, agent_id="agent-a1"))
    assert "planted fault" not in read_event_context(plant), "another agent's window is not told it"
    full = ("filler", lambda payload: {"context": _fill()})
    _code, out, err = post_edit_dispatch.dispatch(jobs_write(plant, agent="agent-a1"), chain=(full, ("reach_carry", "emitter")))
    assert "[reach]" not in added_context(out), "a value with no room does not tell it"
    assert "planted fault" in err, "and says so on stderr"
    assert "planted fault" in read_event_context(plant, agent_id="agent-a1"), "the next event with room tells it"
    assert "planted fault" not in read_event_context(plant, agent_id="agent-a1")


def test_a_fault_that_cannot_be_kept_stays_a_stderr_note_only():
    from _hook_parts import join_contexts
    plant = carry_plant(1)
    with PendingWritesFail():
        text, notes = join_contexts([("full", _fill())], faults=[_fault_line()], payload=plant.payload("Read", {}))
    assert "planted fault" in "".join(notes)
    assert "planted fault" not in read_event_context(plant), "nothing was kept, so nothing is told later"


# --- every emitter hands its fault over as data and spends nothing ------------------------------------------------

def _is_fault(result):
    return isinstance(result, dict) and str(result.get("fault", "")).startswith("[reach]") and "planted fault" in result["fault"]


def test_the_carry_returns_its_fault_as_data_and_spends_no_mark():
    import _reach
    import reach_carry
    plant = carry_plant(1)
    with Broken(_reach, "drain"):
        out = reach_carry.process(jobs_write(plant), 0)
    assert _is_fault(out) and not out.get("context"), out
    assert fault_unspent(plant)


def test_the_observer_returns_its_log_fault_as_data_with_no_stderr_fallback():
    import _reach
    import reach_observer
    plant = Plant()
    plant.use()
    with Broken(_reach, "observe"):
        out = reach_observer.process(rule_edit(plant))
    assert _is_fault(out) and "stderr" not in out and not out.get("context"), out
    assert fault_unspent(plant)


def test_the_artifact_reader_returns_each_of_its_fault_paths_as_data():
    import _reach
    import _reach_artifact
    import task_brief_facts
    for module, name in ((_reach_artifact, "launch_artifacts"), (_reach_artifact, "fields"), (task_brief_facts, "_units")):
        plant = carry_plant(1)
        with Broken(module, name):
            out = task_brief_facts.process(jobs_write(plant), 0)
        assert _is_fault(out), (name, out)
        assert fault_unspent(plant), "%s spent the mark" % name


def test_an_artifact_fault_beside_a_value_the_carry_filled_is_not_told_and_is_told_on_the_next_event_with_room():
    import _reach_artifact
    import post_edit_dispatch
    from _hook_parts import HOOK_TEXT_CAP
    plant = carry_plant(1)
    big = "L" * (HOOK_TEXT_CAP - 10)
    chain = (("carry_stand_in", lambda payload: {"context": big}), ("task_brief_facts", "emitter"))
    with Broken(_reach_artifact, "fields"):
        _code, out, err = post_edit_dispatch.dispatch(jobs_write(plant), chain=chain)
        assert added_context(out) == big and "planted fault" in err, "not told: no room, so no mark either"
        _code, out, _err = post_edit_dispatch.dispatch(jobs_write(plant), chain=chain[1:])
    assert "[reach]" in added_context(out), "the next event with room tells the window"


def test_a_read_delivery_and_a_companion_load_return_their_faults_as_data():
    import _reach
    import post_read_dispatch
    import skill_load_marker
    plant = carry_plant(1, key=("path", ".claude/rules/**"))
    read = plant.payload("Read", {"file_path": plant.path(".claude/rules/planted_rule.md")})
    with Broken(_reach, "emit"):
        text, delivered, fault = post_read_dispatch.read_reach(read, 0)
    assert text == "" and delivered == () and "planted fault" in fault
    plant2 = Plant()
    plant2.use()
    with Broken(_reach, "emit"):
        note, fault = skill_load_marker.process(plant2.skill_call("instruction_quality"), 0)
    assert "planted fault" in fault and "[reach]" not in note
    assert fault_unspent(plant) and fault_unspent(plant2)


def test_a_lost_carry_is_data_beside_the_units_that_fit_and_never_displaces_one():
    import _reach
    from _hook_parts import HOOK_TEXT_CAP
    hs, reach, _, _ = reach_modules()
    plant = tight_plant(3)
    units = reach.units_for(plant.root, "artifact", ["rows"], plant.sid, "")
    with PendingWritesFail():
        text, kept, fault = reach.emit(plant.sid, "", units, plant.root, 0)
    assert "[reach]" not in text and unit_tokens(text) == ["car_a", "car_b"] and len(text) <= HOOK_TEXT_CAP
    assert "lost" in fault and [u.path for u in kept] == [REFS + "car_a.md", REFS + "car_b.md"]
    assert fault_unspent(plant)
    plant = tight_plant(5)
    hs.add_pending(plant.sid, "", [{"path": REFS + name + ".md", "root": plant.root} for name in unit_names(5)])
    with PendingWritesFail():
        text, kept, fault = _reach.drain(plant.sid, "", 0)
    assert "lost" in fault and "[reach]" not in text and unit_tokens(text) == ["car_a", "car_b"]


def test_the_compaction_rail_hands_its_fault_over_as_data():
    import subagent_compaction_rail
    plant = Plant()
    plant.use()
    text, fault = subagent_compaction_rail._companions(plant.root, [], plant.sid, OSError("planted fault"))
    assert text == "" and "planted fault" in fault
    assert fault_unspent(plant)


def _calls(tree, owner, names):
    return {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == owner and node.func.attr in names}


def test_census_every_member_that_delivers_reference_units_builds_fault_data_and_only_the_join_spends_the_mark():
    delivering, building, spending = set(), set(), set()
    for name in sorted(os.listdir(HOOKS)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(HOOKS, name), encoding="utf-8") as fh:
            source = fh.read()
        tree = ast.parse(source)
        if _calls(tree, "_reach", {"emit", "drain"}):
            delivering.add(name)
        if _calls(tree, "_reach", {"fault_text"}):
            building.add(name)
        if name != "_hook_parts.py" and ("fault_note" in source or '"reach_fault"' in source):
            spending.add(name)
    assert delivering, "the census found no delivering member: it reads nothing"
    assert delivering <= building, sorted(delivering - building)
    assert not spending, sorted(spending)


# --- each dispatcher fits its fault through the join -------------------------------------------------------------

def _fill():
    from _hook_parts import HOOK_TEXT_CAP
    return "B" * (HOOK_TEXT_CAP - 10)


def test_post_read_dispatch_tells_a_carry_fault_only_where_it_fits():
    import _inprocess_hook
    import _reach
    import post_read_dispatch
    plant = carry_plant(1)
    raw = json.dumps(plant.payload("Read", {"file_path": plant.path(".claude/rules/planted_rule.md")}))
    real = post_read_dispatch.harness_read_notice
    try:
        with Broken(_reach, "drain"):
            post_read_dispatch.harness_read_notice = lambda *a, **k: _fill()
            code, out, err = _inprocess_hook.run_hook(post_read_dispatch, (), raw)
            assert code == 0 and "[reach]" not in out and "planted fault" in err, (out[:80], err)
            post_read_dispatch.harness_read_notice = lambda *a, **k: ""
            code, out, err = _inprocess_hook.run_hook(post_read_dispatch, (), raw)
    finally:
        post_read_dispatch.harness_read_notice = real
    assert "[reach]" in out and "planted fault" in out, "told on the next event with room"


def test_pre_edit_dispatch_tells_an_observer_fault_only_where_it_fits():
    import _reach
    import pre_edit_dispatch
    plant = Plant()
    plant.use()
    full = ("filler", lambda payload: {"context": _fill()})
    with Broken(_reach, "observe"):
        _code, out, _err = pre_edit_dispatch.dispatch(rule_edit(plant), chain=(full, ("reach_observer", "advisory")))
        assert "[reach]" not in added_context(out)
        _code, out, _err = pre_edit_dispatch.dispatch(rule_edit(plant), chain=(("reach_observer", "advisory"),))
    assert "[reach]" in added_context(out) and "planted fault" in added_context(out)


def test_pre_bash_and_pre_workflow_tell_an_observer_fault_only_where_it_fits():
    import _reach
    import pre_bash_dispatch
    import pre_workflow_dispatch
    import reach_observer
    filler = fake_hook("filler", {"additionalContext": _fill()})
    for module, tool, tool_input in ((pre_bash_dispatch, "Bash", {"command": "git worktree remove ../gone"}),
                                     (pre_workflow_dispatch, "Workflow", {"name": "planted"})):
        plant = Plant()
        plant.use()
        raw = json.dumps(plant.payload(tool, tool_input))
        with Broken(_reach, "observe"):
            _code, out, err = module.dispatch(raw, hooks=((reach_observer, ()), (filler, ())))
            assert "[reach]" not in added_context(out) and "planted fault" in err, (module.__name__, err)
            _code, out, _err = module.dispatch(raw, hooks=((reach_observer, ()),))
        assert "[reach]" in added_context(out), module.__name__
        assert "reach_fault" not in out.replace("[reach]", ""), "the fault travels as data, never as a hook output field"


def _run_main(module, payload, **patches):
    """`module.main()` over `payload` as stdin, with `patches` set on the module: `(stdout, stderr)` it wrote."""
    import contextlib
    import io
    saved = {name: getattr(module, name) for name in patches}
    out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    err = io.StringIO()
    for name, value in patches.items():
        setattr(module, name, value)
    real_stdin = sys.stdin
    sys.stdin = io.StringIO(json.dumps(payload))
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                module.main()
            except SystemExit:
                pass
    finally:
        sys.stdin = real_stdin
        for name, value in saved.items():
            setattr(module, name, value)
    out.flush()
    return out.buffer.getvalue().decode("utf-8"), err.getvalue()


def test_the_standalone_members_write_the_joins_notes_to_stderr():
    import skill_load_marker
    import subagent_compaction_rail
    plant = carry_plant(1)
    line = _fault_line()
    call = plant.skill_call("instruction_quality")
    out, err = _run_main(skill_load_marker, call, process=lambda payload, merged_size=0: (_fill(), line))
    assert _fill() in out and "[reach]" not in out and "planted fault" in err, "no room: told on stderr, not the value"
    out, err = _run_main(skill_load_marker, call, process=lambda payload, merged_size=0: ("SMALL", ""))
    assert "SMALL" in out and err == "", "a join with nothing to say writes nothing"
    compact = {"hook_event_name": "SessionStart", "source": "compact", "session_id": plant.sid}
    out, err = _run_main(subagent_compaction_rail, compact, _skills_in_context=lambda payload, sid: (plant.root, [], None),
                         _companions=lambda root, skills, sid, fault: (_fill(), line))
    assert _fill() in out and "[reach]" not in out and "planted fault" in err
    out, err = _run_main(subagent_compaction_rail, compact, _skills_in_context=lambda payload, sid: (plant.root, [], None),
                         _companions=lambda root, skills, sid, fault: ("SMALL", ""))
    assert "SMALL" in out and err == ""


# --- the prompt dispatcher fits a typed command's units behind the other members ---------------------------------

BIG_UNIT = ".claude/skills/orchestration/reference/big_unit.md"


def _prompt_run(plant, filler_chars, **hold):
    """`(stdout, stderr)` of `prompt_dispatch.dispatch` over a typed `/orchestration` prompt, with a planted member that
    prints `filler_chars` characters ahead of `skill_load_marker`. The dispatcher's own exit code is 0."""
    import tempfile
    import prompt_dispatch
    stubs = tempfile.mkdtemp(prefix="pd_fit_")
    filler = "pd_filler_%d" % filler_chars  # a module name per size: an imported stub stays in sys.modules
    with open(os.path.join(stubs, filler + ".py"), "w", encoding="utf-8") as fh:
        fh.write("import json\n\ndef main():\n    print(json.dumps({'hookSpecificOutput': {'additionalContext': 'B' * %d}}))\n"
                 % filler_chars)
    sys.path.insert(0, stubs)
    real = prompt_dispatch._optional_hooks.present
    prompt_dispatch._optional_hooks.present = lambda name: real(name) or os.path.isfile(os.path.join(stubs, name + ".py"))
    chain = ((filler, 5), ("skill_load_marker", 5)) if filler_chars else (("skill_load_marker", 5),)
    raw = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": plant.sid, "cwd": plant.root,
                      "prompt": "/orchestration go"})
    try:
        code, out, err = prompt_dispatch.dispatch(raw, chain=chain, timing_path=os.path.join(stubs, "timing.jsonl"))
    finally:
        prompt_dispatch._optional_hooks.present = real
        sys.path.remove(stubs)
    assert code == 0
    return out, err


def _big_unit_plant():
    plant = Plant()
    plant.write(BIG_UNIT, reference("A big companion unit", [("companion", "orchestration")], "Big", "TOKEN-big " + "U" * 3500))
    plant.use()
    return plant


def test_prompt_dispatch_fits_a_typed_commands_units_behind_the_members_before_it_and_carries_what_does_not_fit():
    import _hook_state
    from _hook_parts import HOOK_TEXT_CAP
    plant = _big_unit_plant()
    out, _err = _prompt_run(plant, 8000)
    assert len(out) <= HOOK_TEXT_CAP, "one value under the client's cap: %d" % len(out)
    assert out.startswith("B" * 8000) and "TOKEN-big" not in out
    assert not _hook_state.doc_in_context(plant.sid, BIG_UNIT, "", plant.root), "a unit that did not ride is not recorded"
    assert "TOKEN-big" in read_event_context(plant), "the agent's next event delivers it whole"
    alone = _big_unit_plant()
    out, _err = _prompt_run(alone, 0)
    assert "TOKEN-big" in out and "U" * 3500 in out and len(out) <= HOOK_TEXT_CAP, "with room, it rides the prompt's value"
    assert _hook_state.doc_in_context(alone.sid, BIG_UNIT, "", alone.root)


def test_prompt_dispatch_tells_a_typed_commands_fault_only_where_it_fits():
    import _reach
    plant = _big_unit_plant()
    with Broken(_reach, "emit"):
        out, err = _prompt_run(plant, 9990)
        assert "[reach]" not in out and "planted fault" in err, "no room: stderr only, mark kept"
        assert fault_unspent(plant) is True
    plant = _big_unit_plant()
    with Broken(_reach, "emit"):
        out, _err = _prompt_run(plant, 0)
    assert "[reach]" in out and "planted fault" in out, "with room the dispatcher's join tells it"


# --- past the deadline an emitter carries what it would have delivered ------------------------------------------

def test_an_artifact_started_past_the_deadline_is_carried_and_an_unrelated_event_delivers_it():
    import time
    import task_brief_facts
    hs, _, _, _ = reach_modules()
    plant = carry_plant(1)
    late = task_brief_facts.process(jobs_write(plant), 0, time.monotonic() - 1)
    assert "TOKEN-car_a " not in ((late or {}).get("context") or "")
    assert not hs.doc_in_context(plant.sid, REFS + "car_a.md", "", plant.root), "nothing is claimed past the deadline"
    assert pending_units(plant) == ["car_a"], "the unit the artifact called for is recorded pending"
    assert unit_tokens(read_event_context(plant)) == ["car_a"], "an unrelated Read delivers it"
    assert pending_units(plant) == [] and unit_tokens(read_event_context(plant)) == []


def test_the_artifacts_after_a_mid_loop_deadline_are_carried_and_the_ones_before_it_delivered():
    import task_brief_facts
    plant = carry_plant(1)
    plant.write(".claude/workflows/s.js", "// a planted workflow script\n")
    plant.write(REFS + "car_s.md", reference("Decision of s", [("artifact", "workflow-script")], "s", "TOKEN-car_s " + "s" * 50))
    ticks = iter([0.0, 5.0, 5.0, 5.0])
    clock = types.SimpleNamespace(monotonic=lambda: next(ticks))
    real = task_brief_facts.time
    task_brief_facts.time = clock
    try:
        launch = plant.payload("Workflow", {"scriptPath": ".claude/workflows/s.js", "args": {"argsFile": JOBS}})
        out = task_brief_facts.process(launch, 0, 1.0)
    finally:
        task_brief_facts.time = real
    delivered = (out or {}).get("context") or ""
    both = {("TOKEN-car_a " in delivered), ("TOKEN-car_s " in delivered)}
    assert both == {True, False}, "one artifact before the deadline is delivered, the other is not: %r" % delivered[:80]
    waiting = {"car_a", "car_s"} - {n for n in ("car_a", "car_s") if ("TOKEN-%s " % n) in delivered}
    assert set(pending_units(plant)) == waiting, (pending_units(plant), waiting)
    after = read_event_context(plant)
    assert all(("TOKEN-%s " % n) in after for n in waiting), "the unrelated event delivers the carried artifact's unit"


def test_an_emitter_the_dispatcher_would_skip_whole_still_carries_its_units():
    hs, reach, post_edit_dispatch, _ = reach_modules()
    plant = carry_plant(1)
    real = post_edit_dispatch.EMIT_BUDGET_S
    post_edit_dispatch.EMIT_BUDGET_S = -1.0
    try:
        code, out, err = post_edit_dispatch.dispatch(jobs_write(plant), chain=CHAIN)
    finally:
        post_edit_dispatch.EMIT_BUDGET_S = real
    assert code == 0 and "TOKEN-car_a " not in added_context(out), (err, added_context(out)[:60])
    assert not hs.doc_in_context(plant.sid, REFS + "car_a.md", "", plant.root), "a unit that was not delivered has no record"
    assert pending_units(plant) == ["car_a"]
    assert unit_tokens(read_event_context(plant)) == ["car_a"], "an unrelated next event delivers it"


MALFORMED_BRIEF = '# Brief\n\n```task\n{"tier": "executor", "check": []}\n```\n'


def test_past_the_deadline_an_emitter_defers_without_its_advisory_side_writes_and_tells_them_on_the_next_write():
    import time
    import model_ladder_gate
    import task_brief_facts
    plant = carry_plant(1, key=("artifact", "brief"))
    payload = plant.payload("Write", {"file_path": plant.write(".claude/scratch/x/b.md", MALFORMED_BRIEF), "content": "x"})
    with Counted(task_brief_facts, "_malformed") as malformed, Counted(model_ladder_gate, "advance_notice") as notice:
        late = task_brief_facts.process(payload, 0, time.monotonic() - 1)
    assert (malformed.calls, notice.calls) == (0, 0), "no locked advisory write once the deadline has passed"
    assert task_brief_facts.TAG not in ((late or {}).get("context") or "")
    assert pending_units(plant) == ["car_a"], "the artifact's unit is deferred"
    with Counted(task_brief_facts, "_malformed") as malformed, Counted(model_ladder_gate, "advance_notice") as notice:
        told = task_brief_facts.process(payload, 0, None)
    assert (malformed.calls, notice.calls) == (1, 1) and task_brief_facts.TAG in told["context"], "the next write tells them"
    other = carry_plant(1, key=("artifact", "brief"))
    payload = other.payload("Write", {"file_path": other.write(".claude/scratch/x/b.md", MALFORMED_BRIEF), "content": "x"})
    with Counted(task_brief_facts, "_malformed") as malformed:
        ontime = task_brief_facts.process(payload, 0, time.monotonic() + 600)
    assert malformed.calls == 1 and task_brief_facts.TAG in ontime["context"], "inside the deadline nothing changes"


def test_a_carry_that_cannot_be_written_past_the_deadline_is_a_fault_not_silence():
    import time
    import task_brief_facts
    plant = carry_plant(1)
    with PendingWritesFail():
        out = task_brief_facts.process(jobs_write(plant), 0, time.monotonic() - 1)
    assert "lost" in (out or {}).get("fault", ""), out
    assert fault_unspent(plant)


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
