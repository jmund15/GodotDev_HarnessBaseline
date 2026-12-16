"""Proof for the injection core (`hooks/_reach.py`) and its `companion:` kind: `skill_load_marker.py` injects the units
a loaded skill declares, `subagent_compaction_rail.py` re-injects them at SessionStart(compact), and `_hook_state`
keeps the delivery record both write.

Each key kind adds its rows to `PLANTED_KEYS`, the table the census reads to ask "every declared key has a planted
proof". Decision cases call the units in process against a planted checkout (`_reach_plant.Plant`); each hook keeps
one spawned case driving its real entry.

    python3 .claude/tests/test_reach_injection.py
"""
import importlib
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hook_call import run_main  # noqa: E402
from _reach_plant import IQ_UNIT, ORCH_UNIT, Plant, reference  # noqa: E402

RULE_GLOB = ".claude/rules/*.md"
PLANTED_KEYS = (("companion", "instruction_quality"), ("companion", "architecture_philosophy"),
                ("companion", "idea_brainstorm"), ("path", RULE_GLOB), ("read", "job-output"),
                ("read", "workflow-result"), ("read", "main-check-report"), ("event", "compact-with-record"),
                ("companion", "debugging"), ("companion", "sprite_authoring"), ("companion", "worklog_reference"),
                ("path", ".claude/skills/debugging/reference/phase1-loop.md"),
                ("path", ".claude/skills/debugging/reference/phase2-reproduce.md"),
                ("path", ".claude/skills/jmodot/squad_formations.md"),
                ("path", ".claude/commands/reference/workstation_setup_land_runner.md"))

IQ_HOOKS = ".claude/skills/instruction_quality/reference/hooks.md"
IQ_PRINCIPLES = ".claude/skills/instruction_quality/reference/principles.md"
ORCH_ROWS = ".claude/skills/orchestration/reference/rows.md"
ARCH_REF = ".claude/skills/architecture_philosophy/reference/behaviour_per_situation.md"
ARCH_UNIT = "UNITBODY-ARCH-BEHAVIOUR"
IDEA_REF = ".claude/skills/idea_brainstorm/reference/idea_bank_doc.md"
IDEA_UNIT = "UNITBODY-IDEA-BANK-DOC"


def _modules():
    import _hook_state
    import _reach
    import skill_load_marker
    return _hook_state, _reach, skill_load_marker


def _context(out):
    return out.get("additionalContext", "")


def test_a_skill_call_injects_its_companion_and_records_the_digest():
    plant = Plant()
    code, out, err = plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"), spawn=True)
    assert code == 0, err
    assert IQ_UNIT in _context(out) and "What a hook edit must hold" in _context(out) and IQ_HOOKS in _context(out), out
    assert "NO-REACH-BODY" not in _context(out) and "decision:" not in _context(out), out  # the declaration is routing data
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root)
    record = hs.read_json_salvage(hs.state_path(plant.sid))
    assert hs.doc_digest(plant.path(IQ_HOOKS)) in json.dumps(record), "the record holds the delivered file's digest"


def test_architecture_philosophys_companion_unit_rides_its_skill_load():
    plant = Plant()
    plant.write(".claude/skills/architecture_philosophy/SKILL.md",
                "---\nname: architecture_philosophy\ndescription: planted\n---\n\n# architecture_philosophy\n\nBody.\n")
    plant.write(ARCH_REF, reference("When a design derives a value", [("companion", "architecture_philosophy")],
                                    "Behaviour per situation", ARCH_UNIT))
    code, out, err = plant.run_hook("skill_load_marker.py", plant.skill_call("architecture_philosophy"))
    assert code == 0, err
    assert ARCH_UNIT in _context(out) and ARCH_REF in _context(out), out
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, ARCH_REF, "", plant.root)


def test_idea_brainstorms_step5_unit_rides_its_skill_load():
    plant = Plant()
    plant.write(".claude/skills/idea_brainstorm/SKILL.md",
                "---\nname: idea_brainstorm\ndescription: planted\n---\n\n# idea_brainstorm\n\nBody.\n")
    plant.write(IDEA_REF, reference("It saves an idea-bank doc", [("companion", "idea_brainstorm")],
                                    "Step 5: Save the idea-bank doc", IDEA_UNIT))
    code, out, err = plant.run_hook("skill_load_marker.py", plant.skill_call("idea_brainstorm"))
    assert code == 0, err
    assert IDEA_UNIT in _context(out) and IDEA_REF in _context(out), out
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, IDEA_REF, "", plant.root)


def test_another_skills_load_and_an_undeclaring_reference_inject_nothing():
    plant = Plant()
    code, out, err = plant.run_hook("skill_load_marker.py", plant.skill_call("plain_skill"))
    assert code == 0 and not _context(out), (out, err)
    code, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    assert "NO-REACH-BODY" not in _context(out) and ORCH_UNIT not in _context(out), out
    plant.use()
    hs, _, _ = _modules()
    assert not hs.doc_in_context(plant.sid, IQ_PRINCIPLES, "", plant.root)
    assert not hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root)


def test_a_second_load_in_the_window_injects_nothing_and_an_edited_reference_redelivers():
    plant = Plant()
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    _, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    assert IQ_UNIT not in _context(out), out
    plant.write(IQ_HOOKS, reference("What a hook edit must hold", [("companion", "instruction_quality")], "Hooks",
                                    "EDITED-UNIT-BODY"))
    _, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    assert "EDITED-UNIT-BODY" in _context(out), out


def test_a_subagent_needs_its_own_delivery():
    plant = Plant()
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    _, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality", agent_id="agent-a1"))
    assert IQ_UNIT in _context(out), "the parent's delivery does not cover a subagent"
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, IQ_HOOKS, "agent-a1", plant.root)
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "agent-other", plant.root)


def test_a_whole_skill_read_injects_through_the_read_dispatcher():
    plant = Plant()
    skill = plant.path(".claude/skills/instruction_quality/SKILL.md")
    whole = {"file": {"startLine": 1, "numLines": 9, "totalLines": 9}}
    code, out, err = plant.run_hook("post_read_dispatch.py", plant.payload(
        "Read", {"file_path": skill}, tool_response=whole), spawn=True)
    assert code == 0 and IQ_UNIT in _context(out), (out, err)
    partial = plant.payload("Read", {"file_path": plant.path(".claude/skills/orchestration/SKILL.md"), "limit": 3},
                            tool_response={"file": {"startLine": 1, "numLines": 3, "totalLines": 9}})
    _, out, _ = plant.run_hook("post_read_dispatch.py", partial)
    assert ORCH_UNIT not in _context(out), "a partial Read is no load"


def test_the_delivery_record_is_per_digest_per_agent_and_cleared_at_compaction():
    plant = Plant()
    plant.use()
    hs, _, _ = _modules()
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root)
    hs.mark_doc_in_context(plant.sid, IQ_HOOKS, "", hs.doc_digest(plant.path(IQ_HOOKS)))
    assert hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root)
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "agent-a1", plant.root)
    plant.write(IQ_HOOKS, "changed")
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root), "an edited file counts as not delivered"
    plant.write(IQ_HOOKS, "back")
    hs.mark_doc_in_context(plant.sid, IQ_HOOKS, "", hs.doc_digest(plant.path(IQ_HOOKS)))
    hs.clear_compaction_keys(plant.sid)
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root)


def test_declared_reads_frontmatter_and_companion_skills_lists_only_companions():
    plant = Plant()
    plant.write(".claude/skills/orchestration/reference/art.md",
                reference("Rows", [("artifact", "rows"), ("path", ".claude/rules/*.md")], "Art", "x"))
    plant.write(".claude/skills/orchestration/reference/broken.md", "---\ndecision: x\nreach:\n  - nonsense\n---\nb\n")
    plant.write(".claude/skills/orchestration/reference/nofm.md", "# no frontmatter\n")
    _, reach, _ = _modules()
    by_path = {d.path: d for d in reach.declared(plant.root)}
    assert by_path[IQ_HOOKS].keys == (("companion", "instruction_quality"),), by_path
    assert by_path[IQ_HOOKS].decision == "What a hook edit must hold"
    assert by_path[".claude/skills/orchestration/reference/art.md"].keys == (
        ("artifact", "rows"), ("path", ".claude/rules/*.md"))
    assert IQ_PRINCIPLES not in by_path and ".claude/skills/orchestration/reference/nofm.md" not in by_path
    assert ".claude/skills/orchestration/reference/broken.md" not in by_path, "a declaration with no typed key declares nothing"
    assert reach.companion_skills(plant.root) == ["instruction_quality", "orchestration"]


def _reads_of(reach, call):
    """The reference files `call()` read, through `reach.read_text`."""
    seen, real = [], reach.read_text
    reach.read_text = lambda path, *args, **kwargs: (seen.append(path), real(path, *args, **kwargs))[1]
    try:
        result = call()
    finally:
        reach.read_text = real
    return result, seen


def test_declared_serves_an_unchanged_tree_from_its_cache_without_reading_a_file():
    plant = Plant()
    plant.use()
    _, reach, _ = _modules()
    first, cold = _reads_of(reach, lambda: reach.declared(plant.root))
    again, warm = _reads_of(reach, lambda: reach.declared(plant.root))
    assert cold and not warm, (cold, warm)
    assert again == first and [d.path for d in first] == [IQ_HOOKS, ORCH_ROWS], first


def test_a_changed_candidate_file_is_read_again_whatever_its_size():
    plant = Plant()
    plant.use()
    _, reach, _ = _modules()
    reach.declared(plant.root)
    plant.write(IQ_HOOKS, reference("A new decision here", [("companion", "instruction_quality")], "Hooks", IQ_UNIT))
    changed, read = _reads_of(reach, lambda: reach.declared(plant.root))
    assert read and {d.path: d.decision for d in changed}[IQ_HOOKS] == "A new decision here", changed
    same_size = reference("A new decision HERE", [("companion", "instruction_quality")], "Hooks", IQ_UNIT)
    path = plant.write(IQ_HOOKS, same_size)
    os.utime(path, ns=(os.stat(path).st_atime_ns, os.stat(path).st_mtime_ns + 5_000_000))
    changed, read = _reads_of(reach, lambda: reach.declared(plant.root))
    assert read and {d.path: d.decision for d in changed}[IQ_HOOKS] == "A new decision HERE", changed


def test_a_new_declaration_and_a_file_that_gains_one_are_found_through_the_cache():
    plant = Plant()
    plant.use()
    _, reach, _ = _modules()
    reach.declared(plant.root)
    plant.write(".claude/reference/fresh.md", reference("Fresh", [("path", ".claude/rules/*.md")], "Fresh", "x"))
    plant.write(IQ_PRINCIPLES, reference("Gained", [("artifact", "rows")], "Principles", "NO-REACH-BODY"))
    found = {d.path: d for d in reach.declared(plant.root)}
    assert ".claude/reference/fresh.md" in found and found[IQ_PRINCIPLES].keys == (("artifact", "rows"),), found


def test_a_corrupt_cache_and_a_second_checkout_each_fall_back_to_reading_the_tree():
    plant, other = Plant(), Plant()
    plant.use()
    _, reach, _ = _modules()
    reach.declared(plant.root)
    other.write(".claude/reference/only_here.md", reference("Other", [("companion", "orchestration")], "O", "x"))
    assert ".claude/reference/only_here.md" in [d.path for d in reach.declared(other.root)]
    assert ".claude/reference/only_here.md" not in [d.path for d in reach.declared(plant.root)]
    for name in (os.listdir(plant.hook_state) if os.path.isdir(plant.hook_state) else []):
        if name.startswith(reach.CACHE_NAME.split(".")[0]):
            with open(os.path.join(plant.hook_state, name), "w", encoding="utf-8") as fh:
                fh.write("{not json")
    again = [d.path for d in reach.declared(plant.root)]
    assert again == [IQ_HOOKS, ORCH_ROWS], again


def _unit_of_size(plant, rel, skill, size):
    """The planted reference grown so its unit text is exactly `size` characters; returns that unit."""
    _, reach, _ = _modules()
    plant.write(rel, reference("Sized", [("companion", skill)], "Sized", "x"))
    unit = reach.units_for(plant.root, "companion", skill, plant.sid, "")[0]
    plant.write(rel, reference("Sized", [("companion", skill)], "Sized", "x" * (1 + size - len(unit.text))))
    unit = reach.units_for(plant.root, "companion", skill, plant.sid, "")[0]
    assert len(unit.text) == size, (len(unit.text), size)
    return unit


def test_emit_keeps_a_unit_that_exactly_fits_and_drops_one_over_whole_with_no_record():
    from _hook_parts import HOOK_TEXT_CAP, merged_size
    plant = Plant()
    plant.use()
    hs, reach, _ = _modules()
    prior = merged_size(["a reaper line of known length"])
    room = HOOK_TEXT_CAP - prior
    unit = _unit_of_size(plant, ORCH_ROWS, "orchestration", room)
    text, kept, _fault = reach.emit(plant.sid, "", [unit], plant.root, prior)
    assert text == unit.text and kept == [unit] and len(text) + prior == HOOK_TEXT_CAP
    assert hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root)
    hs.clear_compaction_keys(plant.sid)
    over = _unit_of_size(plant, ORCH_ROWS, "orchestration", room + 1)
    text, kept, _fault = reach.emit(plant.sid, "", [over], plant.root, prior)
    assert text == "" and kept == [], "a unit over what the cap leaves is dropped whole, never cut"
    assert not hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root), "a dropped unit never gets a record"


def test_emit_keeps_whole_units_in_order_and_drops_the_one_that_no_longer_fits():
    from _hook_parts import CONTEXT_SEP, HOOK_TEXT_CAP
    plant = Plant()
    plant.use()
    hs, reach, _ = _modules()
    first = _unit_of_size(plant, ORCH_ROWS, "orchestration", HOOK_TEXT_CAP - 500)
    second = _unit_of_size(plant, IQ_HOOKS, "instruction_quality", 600)
    text, kept, _fault = reach.emit(plant.sid, "", [first, second], plant.root, 0)
    assert kept == [first] and text == first.text
    assert hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root)
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root)
    small = _unit_of_size(plant, IQ_HOOKS, "instruction_quality", 400)
    hs.clear_compaction_keys(plant.sid)
    text, kept, _fault = reach.emit(plant.sid, "", [first, small], plant.root, 0)
    assert kept == [first, small] and text == first.text + CONTEXT_SEP + small.text and len(text) <= HOOK_TEXT_CAP


def test_the_marker_bounds_its_units_behind_the_ladder_note_it_already_emits():
    from _hook_parts import HOOK_TEXT_CAP, merged_size
    plant = Plant()
    plant.use()
    hs, reach, marker = _modules()
    ladder = marker.ladder_note()
    assert ladder, "the planted run reads the harness's own registry"
    room = HOOK_TEXT_CAP - merged_size([ladder])
    _unit_of_size(plant, ORCH_ROWS, "orchestration", room)
    note = marker.process(plant.skill_call("orchestration"))[0]
    assert note.startswith(ladder) and len(note) == HOOK_TEXT_CAP, len(note)
    assert hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root)
    plant.sid = Plant().sid
    _unit_of_size(plant, ORCH_ROWS, "orchestration", room + 1)
    note = marker.process(plant.skill_call("orchestration"))[0]
    assert note == ladder, "an over-room unit drops whole and the ladder note it follows stays"
    assert not hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root)


def test_the_read_dispatcher_passes_the_size_of_the_contexts_before_the_marker():
    from _hook_parts import HOOK_TEXT_CAP, merged_size
    plant = Plant()
    plant.use()
    hs, _, _ = _modules()
    dispatcher = importlib.import_module("post_read_dispatch")
    reaper = importlib.import_module("runaway_scan_reaper")
    line = "reaped orphaned search pid 4242"
    saved = reaper.check
    reaper.check = lambda payload: [line]
    try:
        room = HOOK_TEXT_CAP - merged_size([line])
        skill = ".claude/skills/plain_skill/SKILL.md"
        rel = ".claude/skills/plain_skill/reference/unit.md"
        payload = plant.payload("Read", {"file_path": plant.path(skill)},
                                tool_response={"file": {"startLine": 1, "numLines": 9, "totalLines": 9}})
        _unit_of_size(plant, rel, "plain_skill", room)
        out = json.loads(run_main(dispatcher, payload=json.dumps(payload), env=plant.env()).stdout)
        text = out["hookSpecificOutput"]["additionalContext"]
        assert text.startswith(line) and len(text) == HOOK_TEXT_CAP, len(text)
        assert hs.doc_in_context(plant.sid, rel, "", plant.root)
        plant.sid = Plant().sid
        payload["session_id"] = plant.sid
        _unit_of_size(plant, rel, "plain_skill", room + 1)
        out = json.loads(run_main(dispatcher, payload=json.dumps(payload), env=plant.env()).stdout)
        text = out["hookSpecificOutput"]["additionalContext"]
        assert text.startswith(line) and "[reference] Sized" not in text, "the over-room unit drops; a shorter note may follow"
        assert not hs.doc_in_context(plant.sid, rel, "", plant.root)
    finally:
        reaper.check = saved


def test_a_fault_in_reach_allows_with_one_note_once_per_window():
    plant = Plant()
    plant.use()
    hs, reach, marker = _modules()
    saved = reach.declared

    def broken(root):
        raise OSError("planted fault")

    reach.declared = broken
    from _hook_parts import join_contexts
    call = plant.skill_call("instruction_quality")
    try:
        first = marker.process(call)
        second = marker.process(call)
    finally:
        reach.declared = saved
    assert first[0] == "" and "planted fault" in first[1] and "_reach" in first[1], first
    told = [join_contexts([], faults=[found[1]], payload=call)[0] for found in (first, second)]
    assert "planted fault" in told[0] and told[1] == "", "one note per window, told by the join"
    assert hs.skill_in_context(plant.sid, "instruction_quality", "", root=plant.root), "the load itself still records"


def test_a_compaction_re_injects_the_companions_of_loaded_skills_with_fresh_records():
    plant = Plant()
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    start = {"hook_event_name": "SessionStart", "source": "compact", "session_id": plant.sid, "cwd": plant.root}
    code, stdout, err = plant.run_hook_text("subagent_compaction_rail.py", start, spawn=True)
    assert code == 0, err
    assert IQ_UNIT in stdout and ORCH_UNIT not in stdout, stdout
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root), "the fresh record is written with the emission"
    assert not hs.doc_in_context(plant.sid, ORCH_ROWS, "", plant.root)


def _rail(plant, payload, **env_extra):
    code, stdout, err = plant.run_hook_text("subagent_compaction_rail.py", payload, **env_extra)
    assert code == 0, err
    return stdout


def test_a_compaction_with_no_loaded_skill_a_sidecar_and_a_subagent_inject_no_companion():
    plant = Plant()
    start = {"hook_event_name": "SessionStart", "source": "compact", "session_id": plant.sid, "cwd": plant.root}
    assert _rail(plant, start) == "", "no skill was in context: nothing to re-inject"
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    plant.use()
    hs, _, _ = _modules()
    assert _rail(plant, start, CLAUDE_CODE_SIDECAR_PROMPT_FILE=plant.path("prompt.md")) == "", "a sidecar child prints nothing"
    assert not hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root), "and the clear still ran"
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    out = _rail(plant, dict(start, agent_id="agent-a1"))
    assert IQ_UNIT not in out and out.strip(), "a subagent start keeps its resume line and no companion"
    assert hs.doc_in_context(plant.sid, IQ_HOOKS, "", plant.root), "a subagent start leaves the parent's records"


def test_the_prior_skill_check_runs_before_the_clear():
    plant = Plant()
    plant.use()
    hs, _, _ = _modules()
    hs.mark_skill_in_context(plant.sid, "orchestration", "")
    start = {"hook_event_name": "SessionStart", "source": "compact", "session_id": plant.sid, "cwd": plant.root}
    out = _rail(plant, start)
    assert ORCH_UNIT in out and IQ_UNIT not in out, "only a skill in context before the clear re-injects"


PATH_REF = ".claude/reference/rule_class.md"
PATH_UNIT = "UNITBODY-PATH"
EVENT_REF = ".claude/reference/compact_record.md"
EVENT_UNIT = "UNITBODY-EVENT"


def _whole(lines):
    return {"file": {"startLine": 1, "numLines": lines, "totalLines": lines}}


def _read(plant, path, **tool_input):
    """The context a Read of `path` draws through the real `post_read_dispatch.py`: a whole Read unless `tool_input`
    bounds it (`limit`), when the response shows the 5 lines of 40 that came back."""
    response = _whole(10) if not tool_input else {"file": {"startLine": 1, "numLines": 5, "totalLines": 40}}
    payload = plant.payload("Read", dict({"file_path": path}, **tool_input), tool_response=response)
    code, out, err = plant.run_hook("post_read_dispatch.py", payload)
    assert code == 0, err
    return _context(out)


def _plant_path_unit(plant):
    plant.write(PATH_REF, reference("Which rule a rule edit follows", [("path", RULE_GLOB)], "Rule class", PATH_UNIT))
    return plant.path(".claude/rules/planted_rule.md")


def test_a_whole_read_of_a_path_matching_file_injects_its_unit_and_records_it():
    plant = Plant()
    rule = _plant_path_unit(plant)
    text = _read(plant, rule)
    assert PATH_UNIT in text and PATH_REF in text, text
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, PATH_REF, "", plant.root)
    assert PATH_UNIT not in _read(plant, rule), "a second matching Read in the window injects nothing"


def test_a_non_matching_read_injects_nothing_and_a_compaction_makes_the_next_matching_read_inject_again():
    plant = Plant()
    rule = _plant_path_unit(plant)
    assert PATH_UNIT not in _read(plant, plant.path(IQ_PRINCIPLES))
    plant.write(".claude/reference/other.md", "# Other\n")
    assert PATH_UNIT not in _read(plant, plant.path(".claude/reference/other.md")), "a path outside the glob"
    assert PATH_UNIT in _read(plant, rule)
    plant.use()
    hs, _, _ = _modules()
    hs.clear_compaction_keys(plant.sid)
    assert PATH_UNIT in _read(plant, rule), "a Read after a compaction injects again"


def test_a_whole_read_of_the_reference_suppresses_the_injection_and_a_partial_read_does_not():
    plant = Plant()
    rule = _plant_path_unit(plant)
    _read(plant, plant.path(PATH_REF), limit=5)
    plant.use()
    hs, reach, _ = _modules()
    assert not hs.doc_in_context(plant.sid, PATH_REF, "", plant.root), "offset or limit is not a whole Read"
    reach.record_read(plant.sid, "", plant.path(PATH_REF), False)
    assert not hs.doc_in_context(plant.sid, PATH_REF, "", plant.root)
    _read(plant, plant.path(PATH_REF))
    assert hs.doc_in_context(plant.sid, PATH_REF, "", plant.root), "a whole Read writes the delivery record"
    assert PATH_UNIT not in _read(plant, rule), "the unit is already in context"


def test_a_subagent_read_needs_its_own_path_delivery():
    plant = Plant()
    rule = _plant_path_unit(plant)
    _read(plant, rule)
    payload = plant.payload("Read", {"file_path": rule}, tool_response=_whole(10), agent_id="agent-a1")
    _, out, _ = plant.run_hook("post_read_dispatch.py", payload)
    assert PATH_UNIT in _context(out), out


READ_FILES = {
    "job-output": (".claude/scratch/out1/job.md", {".claude/scratch/out1/job.stream": "{}\n"},
                   ".claude/scratch/out2/job.md"),
    "workflow-result": ("_session/subagents/workflows/run1/result.json", {}, "_session/notes/result.json"),
    "main-check-report": (".claude/scratch/main_check/run1/gate_1.log", {}, ".claude/scratch/other_run/gate_1.log"),
}


def test_a_read_of_each_harness_artifact_injects_its_read_units_and_a_lookalike_injects_nothing():
    for value, (hit, siblings, miss) in READ_FILES.items():
        plant = Plant()
        ref = ".claude/reference/read_%s.md" % value
        unit = "UNITBODY-READ-" + value
        plant.write(ref, reference("What reading %s asks" % value, [("read", value)], "Read", unit))
        plant.write(hit, "artifact\n")
        plant.write(miss, "artifact\n")
        for rel, text in siblings.items():
            plant.write(rel, text)
        assert unit in _read(plant, plant.path(hit)), value
        assert unit not in _read(plant, plant.path(miss)), value + " lookalike"
        plant.use()
        hs, _, _ = _modules()
        assert hs.doc_in_context(plant.sid, ref, "", plant.root)
        assert unit not in _read(plant, plant.path(hit)), value + " second Read"
        hs.clear_compaction_keys(plant.sid)
        assert unit in _read(plant, plant.path(hit)), value + " after a compaction"


def test_a_marked_deliverable_in_a_native_out_dir_injects_the_units_of_both_kinds_once_each():
    """A native handoff's out dir holds `native.jobs.json`, and its launch marks the deliverables it will spill: a Read
    of one is both a job's output and a Workflow result, so it carries each kind's units, and a reference declaring
    both arrives once. A file the marker does not name stays a job output only."""
    plant = Plant()
    out = ".claude/scratch/nat1/"
    plant.write(out + "native.jobs.json", "{}\n")
    plant.write(out + "workflow.results.json", json.dumps({"labels": ["seat"]}))
    plant.write(out + "seat.md", "deliverable\n")
    plant.write(out + "notes.md", "not a deliverable\n")
    for value in ("job-output", "workflow-result"):
        plant.write(".claude/reference/only_%s.md" % value,
                    reference("What a %s read asks" % value, [("read", value)], "Read", "UNIT-ONLY-" + value))
    plant.write(".claude/reference/both.md", reference("What any result read asks",
                [("read", "job-output"), ("read", "workflow-result")], "Read", "UNIT-BOTH"))
    text = _read(plant, plant.path(out + "seat.md"))
    assert "UNIT-ONLY-job-output" in text and "UNIT-ONLY-workflow-result" in text, text
    assert text.count("UNIT-BOTH") == 1, text
    other = Plant()
    other.write(out + "native.jobs.json", "{}\n")
    other.write(out + "workflow.results.json", json.dumps({"labels": ["seat"]}))
    other.write(out + "notes.md", "not a deliverable\n")
    other.write(".claude/reference/only_workflow-result.md", reference(
        "What a workflow-result read asks", [("read", "workflow-result")], "Read", "UNIT-ONLY-workflow-result"))
    assert "UNIT-ONLY-workflow-result" not in _read(other, other.path(out + "notes.md"))


def _record(plant):
    directory = os.path.join(plant.root, "_tasks")
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "t1.json"), "w", encoding="utf-8") as fh:
        json.dump({"task_id": "t1", "session_id": plant.sid[:8], "updated": "2026-11-30T00:00:00Z"}, fh)
    return directory


def _compact(plant, **env):
    start = {"hook_event_name": "SessionStart", "source": "compact", "session_id": plant.sid, "cwd": plant.root}
    return _rail(plant, start, **env)


def test_a_compaction_injects_the_event_units_only_while_a_task_record_is_active():
    plant = Plant()
    plant.write(EVENT_REF, reference("What a compaction with a record asks", [("event", "compact-with-record")],
                                     "Event", EVENT_UNIT))
    records = os.path.join(plant.root, "_tasks")
    assert EVENT_UNIT not in _compact(plant, HARNESS_TASK_RECORD_DIR=records), "no task record: no injection"
    _record(plant)
    out = _compact(plant, HARNESS_TASK_RECORD_DIR=records)
    assert EVENT_UNIT in out and EVENT_REF in out, out
    plant.use()
    hs, _, _ = _modules()
    assert hs.doc_in_context(plant.sid, EVENT_REF, "", plant.root)
    assert EVENT_UNIT not in _compact(plant, HARNESS_TASK_RECORD_DIR=records, CLAUDE_CODE_SIDECAR_PROMPT_FILE="p.md")
    sub = {"hook_event_name": "SessionStart", "source": "compact", "cwd": plant.root, "session_id": plant.sid,
           "agent_id": "agent-a1"}
    assert EVENT_UNIT not in _rail(plant, sub, HARNESS_TASK_RECORD_DIR=records), "a subagent start injects no event unit"


def test_the_event_and_companion_units_share_one_value_and_the_one_that_does_not_fit_drops_whole():
    from _hook_parts import HOOK_TEXT_CAP
    plant = Plant()
    plant.write(EVENT_REF, reference("Sized event", [("event", "compact-with-record")], "Event", "e" * 100))
    records = _record(plant)
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    out = _compact(plant, HARNESS_TASK_RECORD_DIR=records)
    assert IQ_UNIT in out and "e" * 100 in out, "both fit: both arrive"
    assert out.index(IQ_UNIT) < out.index("e" * 100)
    plant = Plant()
    plant.write(EVENT_REF, reference("Sized event", [("event", "compact-with-record")], "Event", "e" * 100))
    plant.write(IQ_HOOKS, reference("Big companion", [("companion", "instruction_quality")], "Hooks",
                                    "c" * (HOOK_TEXT_CAP - 150)))
    records = _record(plant)
    plant.run_hook("skill_load_marker.py", plant.skill_call("instruction_quality"))
    out = _compact(plant, HARNESS_TASK_RECORD_DIR=records)
    assert "c" * 100 in out and "e" * 100 not in out, "the event unit shares the companion's room and drops whole"
    plant.use()
    hs, _, _ = _modules()
    assert not hs.doc_in_context(plant.sid, EVENT_REF, "", plant.root), "a dropped unit never gets a record"
    assert len(out.rstrip("\n")) <= HOOK_TEXT_CAP


# The shipped project references that ride a key (`PLANTED_KEYS` above holds each value): reference -> its keys.
LAND_RUNNER = ".claude/commands/reference/workstation_setup_land_runner.md"
SHIPPED = {
    ".claude/skills/debugging/reference/symptom_router.md": (("companion", "debugging"),),
    ".claude/skills/debugging/reference/project_notes.md": (
        ("path", ".claude/skills/debugging/reference/phase1-loop.md"),
        ("path", ".claude/skills/debugging/reference/phase2-reproduce.md")),
    ".claude/skills/jmodot/reference/squad_formations_project.md": (("path", ".claude/skills/jmodot/squad_formations.md"),),
    ".claude/skills/sprite_authoring/reference/project_style.md": (("companion", "sprite_authoring"),),
    ".claude/skills/worklog_reference/reference/project_domains.md": (("companion", "worklog_reference"),),
    ".claude/reference/project_stack.md": (("path", LAND_RUNNER),),
}
CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _shipped_text(rel):
    with open(os.path.join(CHECKOUT, rel), encoding="utf-8", newline="") as fh:
        return fh.read()


def _title(rel):
    return next(line for line in _shipped_text(rel).splitlines() if line.startswith("# "))


def test_each_shipped_reference_declares_exactly_the_keys_this_proof_plants():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
    import _reach
    for rel, keys in SHIPPED.items():
        parsed = _reach.parse_declaration(_shipped_text(rel))
        assert parsed and parsed[0], rel
        assert parsed[1] == keys, (rel, parsed[1])
        assert set(keys) <= set(PLANTED_KEYS), (rel, keys)


def test_a_shipped_companion_reaches_its_skills_load_after_it_is_planted_and_no_other_skills():
    for rel, keys in SHIPPED.items():
        for kind, skill in keys:
            if kind != "companion":
                continue
            plant = Plant()
            plant.write(".claude/skills/%s/SKILL.md" % skill,
                        "---\nname: %s\ndescription: planted\n---\n\n# %s\n\nBody.\n" % (skill, skill))
            _, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call(skill))
            assert _title(rel) not in _context(out), ("clean: the reference is absent", rel)
            plant.write(rel, _shipped_text(rel))
            plant.sid = str(uuid.uuid4())
            _, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call(skill))
            assert _title(rel) in _context(out) and rel in _context(out), ("planted", rel, _context(out)[:200])
            plant.use()
            hs, _, _ = _modules()
            assert hs.doc_in_context(plant.sid, rel, "", plant.root), rel
            plant.sid = str(uuid.uuid4())
            _, out, _ = plant.run_hook("skill_load_marker.py", plant.skill_call("plain_skill"))
            assert _title(rel) not in _context(out), ("clean: another skill's load", rel)


def test_a_shipped_path_key_reaches_a_read_of_its_file_after_it_is_planted_and_no_lookalike():
    for rel, keys in SHIPPED.items():
        for kind, hit in keys:
            if kind != "path":
                continue
            miss = hit[:-len(".md")] + ".txt"
            plant = Plant()
            for name in (hit, miss):
                plant.write(name, "planted\n")
            assert _title(rel) not in _read(plant, plant.path(hit)), ("clean: the reference is absent", rel, hit)
            plant.write(rel, _shipped_text(rel))
            plant.sid = str(uuid.uuid4())
            text = _read(plant, plant.path(hit))
            assert _title(rel) in text and rel in text, ("planted", rel, hit, text[:200])
            assert _title(rel) not in _read(plant, plant.path(hit)), ("clean: the window holds it", rel, hit)
            plant.sid = str(uuid.uuid4())
            assert _title(rel) not in _read(plant, plant.path(miss)), ("clean: a lookalike", rel, miss)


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
