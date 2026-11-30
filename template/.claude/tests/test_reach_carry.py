"""Proof for the carry of reference reach (`hooks/reach_carry.py`, `_reach.emit` and `_reach.drain`): one event's due units
that do not fit one value are not dropped. The value carries the whole units that fit; the rest wait as pending in the
agent's hook state, and the agent's next hook events drain them first, one value per event, each whole and once per
window. No registered command is added: the Post dispatchers run the drain as a member, and the Pre dispatchers run it
inside the observer that every launch, retire and harness edit already passes.

The units are planted references over a planted checkout (`_reach_plant.Plant`); the dispatchers are driven in process
or by subprocess as each case needs. The client is the stubbed boundary: its live crossing is the run recorded in
`work/overhaul/reference-reach-s0-probe.md`.

    python3 .claude/tests/test_reach_carry.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _reach_plant import Plant, reference  # noqa: E402

REFS = ".claude/skills/orchestration/reference/"
JOBS = ".claude/scratch/x/jobs.json"
JOBS_TEXT = json.dumps([{"label": "a", "kind": "scout", "rows": {"m1": "high"}}])
BODY = 4000


def _names(count):
    return ["car_%s" % chr(ord("a") + i) for i in range(count)]


def _plant(count=3, body=BODY, key=("artifact", "rows")):
    """A planted checkout with `count` references keyed `key`, each unit about `body` characters, tokened `TOKEN-<name>`."""
    plant = Plant()
    for name in _names(count):
        text = "TOKEN-%s " % name + "x" * body
        plant.write(REFS + name + ".md", reference("Decision of " + name, [key], name, text))
    plant.write(JOBS, JOBS_TEXT)
    plant.use()
    return plant


def _modules():
    import _hook_state
    import _reach
    import post_edit_dispatch
    import reach_carry
    return _hook_state, _reach, post_edit_dispatch, reach_carry


def _write(plant, sid=None, agent=""):
    return plant.payload("Write", {"file_path": plant.path(JOBS), "content": JOBS_TEXT}, **(
        {"session_id": sid} if sid else {}), **({"agent_id": agent} if agent else {}))


CHAIN = (("reach_carry", "emitter"), ("task_brief_facts", "emitter"))


def _post_edit(plant, payload=None):
    """The additionalContext value one PostToolUse write event delivers."""
    _, _, post_edit_dispatch, _ = _modules()
    code, out, _err = post_edit_dispatch.dispatch(payload or _write(plant), chain=CHAIN)
    assert code == 0
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def _read_event(plant, **extra):
    """The additionalContext value one PostToolUse Read of an unrelated file delivers, through the real entry."""
    code, out, err = plant.run_hook("post_read_dispatch.py", plant.payload(
        "Read", {"file_path": plant.path(".claude/rules/planted_rule.md")}, **extra))
    assert code == 0, err
    return out.get("additionalContext", "")


def _tokens(text):
    return [name for name in _names(8) if "TOKEN-%s " % name in text]


def _pending(plant, agent=""):
    hs, _, _, _ = _modules()
    return [entry["path"].rsplit("/", 1)[-1][:-3] for entry in hs.read_pending(plant.sid, agent)]


def test_a_write_whose_units_exceed_one_value_delivers_the_fitting_ones_and_carries_the_rest():
    from _hook_parts import HOOK_TEXT_CAP
    plant = _plant(3)
    first = _post_edit(plant)
    assert _tokens(first) == ["car_a", "car_b"] and len(first) <= HOOK_TEXT_CAP, (_tokens(first), len(first))
    assert _pending(plant) == ["car_c"]
    hs, _, _, _ = _modules()
    assert not hs.doc_in_context(plant.sid, REFS + "car_c.md", "", plant.root), "a carried unit has no record yet"


def test_the_next_events_deliver_the_remainder_whole_once_and_then_nothing_is_pending():
    plant = _plant(3)
    _post_edit(plant)
    second = _read_event(plant)
    assert _tokens(second) == ["car_c"] and "x" * BODY in second, "the carried unit arrives whole"
    assert _pending(plant) == []
    assert _tokens(_read_event(plant)) == [], "a delivered unit is never repeated"
    assert _tokens(_post_edit(plant)) == [], "the same write finds every unit already in context"


def test_one_value_per_event_and_each_unit_arrives_whole_exactly_once():
    from _hook_parts import HOOK_TEXT_CAP
    plant = _plant(5)
    seen = [_post_edit(plant)] + [_read_event(plant) for _ in range(3)]
    assert [_tokens(v) for v in seen] == [["car_a", "car_b"], ["car_c", "car_d"], ["car_e"], []], [_tokens(v) for v in seen]
    assert all(len(v) <= HOOK_TEXT_CAP for v in seen)
    assert _pending(plant) == []


def test_a_pending_unit_comes_before_the_units_of_the_event_that_drains_it():
    plant = _plant(3)
    _post_edit(plant)
    plant.write(REFS + "car_z.md", reference("Own unit", [("artifact", "rows")], "z", "TOKEN-car_z " + "z" * 100))
    value = _post_edit(plant)
    assert value.index("TOKEN-car_c ") < value.index("TOKEN-car_z "), "the carried unit leads"


def test_a_launch_pre_event_carries_the_remainder_before_the_launch_and_the_observer_logs_it_late_not_missed():
    plant = _plant(3)
    plant.use()
    _post_edit(plant)
    code, out, err = plant.run_hook("pre_bash.py", plant.payload("Bash", {"command": "git worktree remove ../gone"}))
    assert code == 0 and out.get("permissionDecision") != "deny", (out, err)
    assert _tokens(out.get("additionalContext", "")) == ["car_c"], out
    assert _pending(plant) == []
    assert plant.log_rows()[-1]["family"] == "worktree-retire"


def test_the_observer_row_of_a_launch_marks_a_carried_unit_in_context_and_late():
    plant = _plant(3)
    _post_edit(plant)
    import reach_observer
    payload = plant.payload("Workflow", {"script": "x", "args": {"jobsFile": JOBS}})
    reach_observer.process(payload)
    rows = plant.log_rows()
    unit = {u["path"].rsplit("/", 1)[-1][:-3]: u for u in rows[-1]["units"]}
    assert unit["car_c"]["in_context"] is True and unit["car_c"]["late"] is True, unit
    assert unit["car_a"]["in_context"] is True and not unit["car_a"].get("late"), unit
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import reach_census
    entry = reach_census.miss_report(rows)["artifact:rows"]
    assert (entry["delivered"], entry["misses"], entry["carried"]) == (1, 0, 1), entry


def test_a_launch_that_comes_before_the_carry_finishes_logs_the_still_pending_unit_as_a_miss():
    plant = _plant(5)
    _post_edit(plant)
    import reach_observer
    reach_observer.process(plant.payload("Workflow", {"script": "x", "args": {"jobsFile": JOBS}}))
    unit = {u["path"].rsplit("/", 1)[-1][:-3]: u for u in plant.log_rows()[-1]["units"]}
    assert [n for n in unit if n.startswith("car_") and not unit[n]["in_context"]] == ["car_e"], unit
    assert _pending(plant) == ["car_e"]


def test_the_pre_dispatchers_size_the_drain_by_the_context_their_members_already_hold():
    from _hook_parts import HOOK_TEXT_CAP, merged_size
    plant = _plant(3)
    _post_edit(plant)
    import reach_observer
    held = merged_size(["h" * (HOOK_TEXT_CAP - 5000)])
    note = reach_observer.process(dict(plant.payload("Workflow", {"script": "x", "args": {"jobsFile": JOBS}}),
                                       reach_held_chars=held))
    assert note is not None and _tokens(note["context"]) == ["car_c"] and len(note["context"]) + held <= HOOK_TEXT_CAP, note
    plant2 = _plant(5)
    _post_edit(plant2)
    note = reach_observer.process(dict(plant2.payload("Workflow", {"script": "x", "args": {"jobsFile": JOBS}}),
                                       reach_held_chars=HOOK_TEXT_CAP - 100))
    assert note is None and _pending(plant2) == ["car_c", "car_d", "car_e"], "no room: nothing delivered, nothing lost"


def test_a_compaction_clears_the_pending_units_and_a_subagent_keeps_its_own():
    plant = _plant(3)
    _post_edit(plant)
    hs, _, _, _ = _modules()
    assert _tokens(_read_event(plant, agent_id="agent-a1")) == [], "a subagent drains only its own pending units"
    assert _pending(plant) == ["car_c"]
    hs.clear_compaction_keys(plant.sid)
    assert _pending(plant) == [] and _tokens(_read_event(plant)) == []


def test_a_subagents_overflow_is_its_own_pending_and_the_main_agent_never_drains_it():
    plant = _plant(3)
    _post_edit(plant, _write(plant, agent="agent-a1"))
    assert _pending(plant, "agent-a1") == ["car_c"] and _pending(plant) == []
    assert _tokens(_read_event(plant)) == []
    assert _tokens(_read_event(plant, agent_id="agent-a1")) == ["car_c"]


def test_a_pending_unit_a_whole_read_delivered_meanwhile_is_not_sent_again():
    plant = _plant(3)
    _post_edit(plant)
    code, out, err = plant.run_hook("post_read_dispatch.py", plant.payload(
        "Read", {"file_path": plant.path(REFS + "car_c.md")}))
    assert code == 0, err
    assert _tokens(_read_event(plant)) == [], "its delivery record exists: it is dropped from pending, not repeated"
    assert _pending(plant) == []


def test_a_unit_wider_than_a_whole_value_is_dropped_never_carried_forever():
    from _hook_parts import HOOK_TEXT_CAP
    plant = _plant(1, body=HOOK_TEXT_CAP + 10)
    assert _tokens(_post_edit(plant)) == []
    assert _pending(plant) == [], "no value could ever hold it: carrying it would pin a pending entry for the window"


def test_a_pending_unit_edited_past_a_whole_value_is_dropped_by_the_drain_as_emit_drops_it():
    from _hook_parts import HOOK_TEXT_CAP
    plant = _plant(3)
    _post_edit(plant)
    assert _pending(plant) == ["car_c"]
    plant.write(REFS + "car_c.md", reference("Decision of car_c", [("artifact", "rows")], "car_c",
                                             "TOKEN-car_c " + "x" * (HOOK_TEXT_CAP + 10)))
    assert _tokens(_read_event(plant)) == []
    assert _pending(plant) == [], "a unit no value can hold stays pending for the window, re-read at every event"
    assert _tokens(_read_event(plant)) == []


def test_a_pending_unit_whose_file_is_gone_is_dropped_quietly():
    plant = _plant(3)
    _post_edit(plant)
    os.remove(plant.path(REFS + "car_c.md"))
    assert _tokens(_read_event(plant)) == [] and _pending(plant) == []


def test_the_dispatchers_name_the_carry_before_their_own_emitters():
    import post_edit_dispatch
    names = [name for name, _ in post_edit_dispatch.CHAIN]
    assert names.index("reach_carry") < names.index("task_brief_facts"), names


def test_fit_is_the_one_packing_the_emitter_and_the_census_share():
    _, reach, _, _ = _modules()
    assert reach.fit([6000, 5000, 3000, 8000], 10000) == [0, 2], "first fit in order, a later smaller unit that fits is kept"
    assert reach.values_needed([6000, 5000, 3000, 8000], 10000) == 3
    assert reach.values_needed([10001], 10000) == 0, "a unit no value holds needs no value: it is over the cap"
    assert reach.values_needed([], 10000) == 0


# --- a recorded delivery reaches the agent: no later member, deny or timeout takes it away (F10, F16, F17) ----------

def _tight_plant(count=3):
    """A planted checkout whose first two units fill a value to within 20 characters, so any extra text overflows it."""
    from _hook_parts import CONTEXT_SEP, HOOK_TEXT_CAP
    plant = _plant(count, body=0)
    _, reach, _, _ = _modules()
    each = len(reach._unit(plant.root, reach.declared(plant.root)[0]).text)
    body = (HOOK_TEXT_CAP - 20 - len(CONTEXT_SEP)) // 2 - each
    for name in _names(count):
        plant.write(REFS + name + ".md", reference("Decision of " + name, [("artifact", "rows")], name,
                                                   "TOKEN-%s " % name + "x" * body))
    return plant


def _plain_write(plant):
    return plant.payload("Write", {"file_path": plant.path(".claude/rules/planted_rule.md"), "content": "x"})


def _bash_raw(plant, command="echo hi"):
    return json.dumps(plant.payload("Bash", {"command": command}))


def _fake_hook(name, output):
    import types
    module = types.ModuleType(name)
    module.__file__ = name + ".py"

    def main():
        sys.stdin.read()
        sys.stdout.write(json.dumps({"hookSpecificOutput": dict(output, hookEventName="PreToolUse")}))
        return 0
    module.main = main
    return module


def _context(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def test_a_pre_edit_member_after_the_observer_never_displaces_a_carried_unit():
    import pre_edit_dispatch
    from _hook_parts import HOOK_TEXT_CAP
    plant = _plant(3)
    _post_edit(plant)
    big = "L" * (HOOK_TEXT_CAP - 2000)
    chain = (("reach_observer", "advisory"), ("late_big", lambda payload: {"context": big}))
    code, out, err = pre_edit_dispatch.dispatch(_plain_write(plant), chain=chain)
    value = _context(out)
    assert code == 0 and "TOKEN-car_c " in value and len(value) <= HOOK_TEXT_CAP, (len(value), err)
    assert big not in value and "late_big" in err, "the later member drops whole and names its hook"
    plant = _plant(3)
    _post_edit(plant)
    chain = (("reach_observer", "advisory"), ("late_small", lambda payload: {"context": "SMALL-NOTE"}))
    _code, out, _err = pre_edit_dispatch.dispatch(_plain_write(plant), chain=chain)
    value = _context(out)
    assert "TOKEN-car_c " in value and "SMALL-NOTE" in value, "a later context that fits still rides behind the unit"


def test_a_pre_bash_member_or_reaper_line_after_the_observer_never_displaces_a_carried_unit():
    import pre_bash_dispatch
    import types
    from _hook_parts import HOOK_TEXT_CAP
    big = "L" * (HOOK_TEXT_CAP - 2000)
    plant = _plant(3)
    _post_edit(plant)
    late = _fake_hook("late_big", {"additionalContext": big})
    code, out, err = pre_bash_dispatch.dispatch(_bash_raw(plant),
                                                hooks=((pre_bash_dispatch.reach_observer, ()), (late, ())))
    value = _context(out)
    assert "TOKEN-car_c " in value and len(value) <= HOOK_TEXT_CAP and big not in value, (len(value), err)
    plant = _plant(3)
    _post_edit(plant)
    reaper = types.ModuleType("runaway_scan_reaper")
    reaper.check = lambda payload=None: [big]
    saved = sys.modules.get("runaway_scan_reaper")
    sys.modules["runaway_scan_reaper"] = reaper
    try:
        _code, out, _err = pre_bash_dispatch.dispatch(_bash_raw(plant), hooks=((pre_bash_dispatch.reach_observer, ()),))
    finally:
        if saved is None:
            del sys.modules["runaway_scan_reaper"]
        else:
            sys.modules["runaway_scan_reaper"] = saved
    value = _context(out)
    assert "TOKEN-car_c " in value and len(value) <= HOOK_TEXT_CAP and big not in value, len(value)


def test_the_join_cuts_an_oversized_first_context_in_characters_the_unit_of_the_cap():
    from _hook_parts import HOOK_TEXT_CAP, join_contexts
    line = "é" * 99 + "\n"  # 100 characters, 199 bytes
    text, faults = join_contexts([("wide_member", line * 150)])
    assert len(text) == HOOK_TEXT_CAP, (len(text), "a cut in bytes keeps half the lines the cap holds")
    assert len(faults) == 1 and "wide_member" in faults[0]


def test_the_pre_workflow_dispatcher_bounds_its_join_as_the_other_dispatchers_do():
    import pre_workflow_dispatch
    from _hook_parts import HOOK_TEXT_CAP
    plant = _plant(3)
    _post_edit(plant)
    raw = json.dumps(plant.payload("Agent", {"prompt": "x"}))
    big = _fake_hook("late_big", {"additionalContext": "L" * (HOOK_TEXT_CAP - 2000)})
    _code, out, err = pre_workflow_dispatch.dispatch(raw, hooks=((pre_workflow_dispatch.reach_observer, ()), (big, ())))
    value = _context(out)
    assert "TOKEN-car_c " in value and len(value) <= HOOK_TEXT_CAP, (len(value), err)


def test_a_deny_that_can_follow_the_observer_in_pre_bash_leaves_the_carried_units_pending():
    import pre_bash_dispatch
    plant = _plant(3)
    _post_edit(plant)
    names = ("reach_observer", "bash_backslash_fidelity")
    chain = tuple((module, argv) for module, argv in pre_bash_dispatch.HOOKS if module.__name__ in names)
    command = "python3 .claude/tools/bash_fidelity_probe.py 'a' 'b'; echo done"
    code, out, _err = pre_bash_dispatch.dispatch(_bash_raw(plant, command), hooks=chain)
    hso = json.loads(out)["hookSpecificOutput"]
    assert hso.get("permissionDecision") == "deny", hso
    hs, _, _, _ = _modules()
    assert _pending(plant) == ["car_c"], "a denied call delivers nothing, so the unit is still carried"
    assert not hs.doc_in_context(plant.sid, REFS + "car_c.md", "", plant.root), "and is not recorded as delivered"
    _code, out, _err = pre_bash_dispatch.dispatch(_bash_raw(plant), hooks=chain)
    assert "TOKEN-car_c " in _context(out), "an allowed call carries it"


def test_an_emitter_that_outlasts_the_advisory_timeout_still_delivers_what_it_recorded():
    import time
    hs, reach, post_edit_dispatch, _ = _modules()
    plant = _plant(3)
    _post_edit(plant)
    real_drain, real_timeout = reach.drain, post_edit_dispatch.SUBHOOK_TIMEOUT

    def slow(*args, **kwargs):
        time.sleep(0.6)
        return real_drain(*args, **kwargs)
    reach.drain, post_edit_dispatch.SUBHOOK_TIMEOUT = slow, 0.2
    try:
        code, out, err = post_edit_dispatch.dispatch(_write(plant), chain=(("reach_carry", "emitter"),))
        time.sleep(0.8)
    finally:
        reach.drain, post_edit_dispatch.SUBHOOK_TIMEOUT = real_drain, real_timeout
    value = _context(out)
    recorded = hs.doc_in_context(plant.sid, REFS + "car_c.md", "", plant.root)
    assert recorded and "TOKEN-car_c " in value, "a delivery is recorded only for text that arrives: %r %s" % (value[:60], err)


# --- once per window for a directly emitted unit is a claim, not a check then a write (F11) -------------------------

def test_an_emitter_that_starts_past_the_chains_budget_claims_nothing_and_an_unrelated_next_event_delivers():
    import time
    hs, reach, post_edit_dispatch, _ = _modules()
    plant = _plant(1)
    real_drain, real_budget = reach.drain, post_edit_dispatch.EMIT_BUDGET_S

    def slow(*args, **kwargs):
        time.sleep(0.5)
        return real_drain(*args, **kwargs)
    reach.drain, post_edit_dispatch.EMIT_BUDGET_S = slow, 0.2
    try:
        code, out, err = post_edit_dispatch.dispatch(_write(plant), chain=CHAIN)
    finally:
        reach.drain, post_edit_dispatch.EMIT_BUDGET_S = real_drain, real_budget
    assert code == 0 and "TOKEN-car_a " not in _context(out), (err, _context(out)[:60])
    assert not hs.doc_in_context(plant.sid, REFS + "car_a.md", "", plant.root), "a unit that was not delivered has no record"
    assert _pending(plant) == ["car_a"], "the artifact's unit is carried, not dropped"
    assert _tokens(_read_event(plant)) == ["car_a"], "an unrelated next event delivers it"


def test_task_brief_facts_claims_no_unit_for_an_artifact_it_starts_past_its_deadline():
    import time
    import task_brief_facts
    hs, _, _, _ = _modules()
    plant = _plant(1)
    late = task_brief_facts.process(_write(plant), 0, time.monotonic() - 1)
    assert "TOKEN-car_a " not in ((late or {}).get("context") or "")
    assert not hs.doc_in_context(plant.sid, REFS + "car_a.md", "", plant.root), "nothing is claimed after the deadline"
    assert "TOKEN-car_a " in task_brief_facts.process(_write(plant), 0, time.monotonic() + 60)["context"]


def test_two_events_that_both_found_a_unit_undelivered_deliver_it_once():
    _, reach, _, _ = _modules()
    plant = _plant(1)
    found = [reach.units_for(plant.root, "artifact", ["rows"], plant.sid, "") for _ in range(2)]
    assert [len(units) for units in found] == [1, 1], "both events saw no record: the race's precondition"
    texts = [reach.emit(plant.sid, "", units, plant.root, 0)[0] for units in found]
    assert [("TOKEN-car_a " in text) for text in texts] == [True, False], [len(text) for text in texts]


def test_concurrent_events_of_one_agent_deliver_a_unit_once():
    import threading
    _, reach, _, _ = _modules()
    plant = _plant(2)
    count = 4
    gate, texts = threading.Barrier(count), []

    def event():
        units = reach.units_for(plant.root, "artifact", ["rows"], plant.sid, "")
        gate.wait()  # every event has read the record before any writes it
        texts.append(reach.emit(plant.sid, "", units, plant.root, 0)[0])
    threads = [threading.Thread(target=event) for _ in range(count)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert len(texts) == count
    for name in ("car_a", "car_b"):
        assert sum("TOKEN-%s " % name in text for text in texts) == 1, (name, [_tokens(text) for text in texts])


def test_a_unit_whose_bytes_changed_since_its_record_is_claimed_again():
    _, reach, _, _ = _modules()
    plant = _plant(1)
    units = reach.units_for(plant.root, "artifact", ["rows"], plant.sid, "")
    assert "TOKEN-car_a " in reach.emit(plant.sid, "", units, plant.root, 0)[0]
    plant.write(REFS + "car_a.md", reference("Decision of car_a", [("artifact", "rows")], "a", "TOKEN-car_a edited"))
    again = reach.units_for(plant.root, "artifact", ["rows"], plant.sid, "")
    assert "edited" in reach.emit(plant.sid, "", again, plant.root, 0)[0], "an edited reference is delivered afresh"


# --- a carry that cannot be written is told, never dropped silently (F13) ----------------------------------------

class _PendingWritesFail:
    """Makes `add_pending`'s locked update fail, as a lock timeout does, and nothing else."""

    def __enter__(self):
        import _hook_state
        self.module, self.real = _hook_state, _hook_state.update_json_locked

        def flaky(path, updater, *args, **kwargs):
            if "add_pending" in getattr(updater, "__qualname__", ""):
                return False, None
            return self.real(path, updater, *args, **kwargs)
        _hook_state.update_json_locked = flaky
        return self

    def __exit__(self, *exc):
        self.module.update_json_locked = self.real


def test_add_pending_reports_whether_it_wrote():
    hs, _, _, _ = _modules()
    plant = _plant(1)
    assert hs.add_pending(plant.sid, "", [{"path": REFS + "car_a.md", "root": plant.root}]) is True
    with _PendingWritesFail():
        assert hs.add_pending(plant.sid, "", [{"path": REFS + "car_b.md", "root": plant.root}]) is False


def test_pre_edit_dispatch_forwards_a_members_stderr_note_to_the_user():
    import pre_edit_dispatch
    plant = _plant(1)
    chain = (("noting_member", lambda payload: {"stderr": "PLANTED-STDERR-LINE"}),)
    assert "PLANTED-STDERR-LINE" in pre_edit_dispatch.dispatch(_plain_write(plant), chain=chain)[2]


# --- the hot paths read each fact once per event, not once per unit (F6, F15, F19) ------------------------------------

class _Counted:
    """Counts calls of `module.name` while it stays in place."""

    def __init__(self, module, name):
        self.module, self.name, self.real, self.calls = module, name, getattr(module, name), 0

    def __enter__(self):
        def spy(*args, **kwargs):
            self.calls += 1
            return self.real(*args, **kwargs)
        setattr(self.module, self.name, spy)
        return self

    def __exit__(self, *exc):
        setattr(self.module, self.name, self.real)


def test_an_empty_wanted_value_reads_no_declaration():
    _, reach, _, _ = _modules()
    plant = _plant(2)
    with _Counted(reach, "declared") as spy:
        assert reach.units_for(plant.root, "read", "", plant.sid, "") == []
        assert reach.units_for(plant.root, "path", "", plant.sid, "") == []
        assert reach.units_for(plant.root, "path", [], plant.sid, "") == []
    assert spy.calls == 0, "an empty value matches nothing, so no declaration is read for it"
    with _Counted(reach, "declared") as spy:
        assert [u.path for u in reach.units_for(plant.root, "artifact", "rows", plant.sid, "")] == [
            REFS + "car_a.md", REFS + "car_b.md"]
    assert spy.calls == 1


def test_a_read_no_declaration_matches_reads_no_session_state():
    import _hook_state
    _, reach, _, _ = _modules()
    plant = _plant(2, key=("path", ".claude/rules/**"))
    with _Counted(_hook_state, "doc_records") as spy:
        assert reach.units_for(plant.root, "path", "src/unrelated.py", plant.sid, "") == []
    assert spy.calls == 0, "no `path:` glob matched, so the state file is not read"
    with _Counted(_hook_state, "doc_records") as spy:
        found = reach.units_for(plant.root, "path", ".claude/rules/planted_rule.md", plant.sid, "")
    assert [u.path for u in found] == [REFS + "car_a.md", REFS + "car_b.md"] and spy.calls == 1


def test_a_drain_reads_each_checkouts_declarations_once_however_many_units_are_pending():
    hs, reach, _, _ = _modules()
    plant = _plant(4)
    hs.add_pending(plant.sid, "", [{"path": REFS + name + ".md", "root": plant.root} for name in _names(2)])
    with _Counted(reach, "declared") as few:
        reach.drain(plant.sid, "", 0)
    hs.clear_compaction_keys(plant.sid)
    hs.add_pending(plant.sid, "", [{"path": REFS + name + ".md", "root": plant.root} for name in _names(4)])
    with _Counted(reach, "declared") as many:
        reach.drain(plant.sid, "", 0)
    assert few.calls == many.calls == 1, (few.calls, many.calls)


def test_the_observer_row_reads_the_state_file_a_fixed_number_of_times_however_many_units_are_declared():
    import _hook_state
    _, reach, _, _ = _modules()
    reads = []
    for count in (1, 4):
        plant = _plant(count, key=("companion", "orchestration"))
        with _Counted(_hook_state, "read_json_salvage") as spy:
            reach.observe("launch", plant.payload("Workflow", {"script": "x", "args": {}}))
        reads.append(spy.calls)
    assert reads[0] == reads[1], "state reads grew with the declared units: %s" % reads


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
