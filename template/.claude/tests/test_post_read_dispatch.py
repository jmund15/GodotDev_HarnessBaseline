#!/usr/bin/env python3
"""Re-runnable proof for hooks/post_read_dispatch.py — the PostToolUse reader dispatcher.

Feeds real PostToolUse payloads through the dispatcher and checks the compaction-scoped model-ladder marker.
A malformed payload still exits 0 because advisory readers fail open.

    python3 .claude/tests/test_post_read_dispatch.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.join(HERE, "..", "hooks", "post_read_dispatch.py")
sys.path.insert(0, os.path.dirname(DISPATCH))


def run(payload_text, env):
    return subprocess.run([sys.executable, DISPATCH], input=payload_text, capture_output=True,
                          text=True, timeout=90, env=env, encoding="utf-8")


def valid_hook_output(stdout):
    if not stdout.strip():
        return True
    try:
        payload = json.loads(stdout)
    except (TypeError, ValueError):
        return False
    hook = payload.get("hookSpecificOutput") if isinstance(payload, dict) else None
    return (isinstance(hook, dict)
            and hook.get("hookEventName") == "PostToolUse"
            and isinstance(hook.get("additionalContext"), str))


def main():
    failures = []
    tmp = tempfile.mkdtemp(prefix="prd_")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=os.path.join(tmp, "state"), CLAUDE_PROJECT_DIR=tmp)

    def check(label, cond, detail=""):
        check.calls += 1
        print("%-4s %s" % ("ok" if cond else "FAIL", label))
        if not cond:
            failures.append(label + (": " + detail if detail else ""))
    check.calls = 0

    with open(DISPATCH, encoding="utf-8") as fh:
        dispatch_source = fh.read()
    check("dispatcher no longer imports the retired cumulative counter",
          "tool_routing_cumulative" not in dispatch_source)
    check("dispatcher no longer loads or calls the retired post-Grep fallback",
          "tool_routing_post_grep" not in dispatch_source)

    # 1. A Read of an auto-memory file exits 0 with an empty or valid payload.
    r = run(json.dumps({"tool_name": "Read", "session_id": "prd00001", "agent_id": "",
                        "tool_input": {"file_path": os.path.join(tmp, ".claude", "auto-memory", "g.md")},
                        "tool_response": {"content": "x"}}), env)
    check("dispatcher exits 0 on a memory Read", r.returncode == 0, r.stderr[:200])
    check("stdout is empty or a valid PostToolUse JSON object",
          valid_hook_output(r.stdout) and "Traceback" not in (r.stderr or ""),
          r.stdout[:200])

    # 2. A successful full ladder Read arms exactly the model-selection marker.
    state_dir = os.path.join(tmp, "state")
    os.makedirs(state_dir, exist_ok=True)
    ladder = os.path.join(tmp, ".claude", "reference", "model_ladder_evidence.md")
    os.makedirs(os.path.dirname(ladder), exist_ok=True)
    with open(ladder, "w", encoding="utf-8") as fh:
        fh.write("# Model Ladder\n")
    r = run(json.dumps({"tool_name": "Read", "session_id": "prd00004",
                        "tool_input": {"file_path": ladder},
                        "tool_response": {"content": "# Model Ladder"}}), env)
    marker_path = os.path.join(state_dir, "prd00004.json")
    marker = json.load(open(marker_path, encoding="utf-8")) if os.path.exists(marker_path) else {}
    import model_ladder_gate
    check("full ladder Read arms the compaction-scoped dispatch marker",
          r.returncode == 0 and model_ladder_gate.ladder_credit(root=tmp, state=marker).full, repr(marker))
    r = run(json.dumps({"tool_name": "Read", "session_id": "prd00005",
                        "tool_input": {"file_path": ladder, "limit": 20},
                        "tool_response": {"content": "# Model Ladder"}}), env)
    bounded_path = os.path.join(state_dir, "prd00005.json")
    bounded = json.load(open(bounded_path, encoding="utf-8")) if os.path.exists(bounded_path) else {}
    check("bounded ladder Read does not arm the marker",
          r.returncode == 0 and model_ladder_gate.ladder_credit(root=tmp, state=bounded).status
          == model_ladder_gate.NONE, repr(bounded))

    # 3b. A full SKILL.md Read records that skill as loaded; a bounded one does not.
    skill_md = os.path.join(tmp, ".claude", "skills", "instruction_quality", "SKILL.md")
    os.makedirs(os.path.dirname(skill_md), exist_ok=True)
    with open(skill_md, "w", encoding="utf-8") as fh:
        fh.write("# Instruction Quality\n")
    r = run(json.dumps({"tool_name": "Read", "session_id": "prd00006", "tool_input": {"file_path": skill_md},
                        "tool_response": {"content": "# Instruction Quality"}}), env)
    loaded_path = os.path.join(state_dir, "prd00006.json")
    loaded = json.load(open(loaded_path, encoding="utf-8")) if os.path.exists(loaded_path) else {}
    check("a full SKILL.md Read records the skill as loaded",
          r.returncode == 0 and "instruction_quality" in (loaded.get("skills_loaded") or []), repr(loaded))
    r = run(json.dumps({"tool_name": "Read", "session_id": "prd00007",
                        "tool_input": {"file_path": skill_md, "limit": 5},
                        "tool_response": {"content": "# Instruction Quality"}}), env)
    partial_path = os.path.join(state_dir, "prd00007.json")
    partial = json.load(open(partial_path, encoding="utf-8")) if os.path.exists(partial_path) else {}
    check("a bounded SKILL.md Read records nothing",
          r.returncode == 0 and not (partial.get("skills_loaded") or []), repr(partial))

    # 3c. Advance notice at the first Read of a harness-edit-governed file, once per window.
    marker_hook = os.path.join(HERE, "..", "hooks", "skill_load_marker.py")

    def read_ctx(session, path, agent=""):
        payload = {"tool_name": "Read", "session_id": session, "tool_input": {"file_path": path},
                   "tool_response": {"content": "x"}}
        if agent:
            payload["agent_id"] = agent
        r = run(json.dumps(payload), env)
        ctx = ""
        if r.stdout.strip():
            doc = json.loads(r.stdout)
            ctx = (doc.get("hookSpecificOutput") or {}).get("additionalContext") or ""
        return r, [ln for ln in ctx.splitlines() if ln.startswith("Harness file")]

    def load_skill(session, agent=""):
        payload = {"tool_name": "Skill", "session_id": session,
                   "tool_input": {"skill": "instruction_quality"}}
        if agent:
            payload["agent_id"] = agent
        subprocess.run([sys.executable, marker_hook], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=60, env=env)

    hook_doc = os.path.join(tmp, ".claude", "rules", "practice.md")
    r, notes = read_ctx("prd0010", hook_doc)
    check("the first Read of a governed rule names the edit gate",
          r.returncode == 0 and len(notes) == 1 and "instruction_quality" in notes[0]
          and "denies any edit" in notes[0], repr(notes))
    check("the notice is one line", bool(notes) and "\n" not in notes[0], repr(notes))
    r, notes = read_ctx("prd0017", os.path.join(tmp, ".claude", "CLAUDE.md"))
    check("an unmapped class's notice names the reference directory",
          r.returncode == 0 and len(notes) == 1 and "instruction_quality/reference/" in notes[0],
          repr(notes))
    r, notes = read_ctx("prd0010", os.path.join(tmp, ".claude", "commands", "practice.md"))
    check("a second governed Read in the same window is silent", r.returncode == 0 and not notes,
          repr(notes))
    r, notes = read_ctx("prd0013", os.path.join(tmp, ".claude", "commands", "practice.md"))
    check("a command Read names reference/skills_and_commands.md",
          len(notes) == 1 and "skills_and_commands.md" in notes[0], repr(notes))
    load_skill("prd0011")
    r, notes = read_ctx("prd0011", hook_doc)
    check("a Read with instruction_quality already loaded is silent", r.returncode == 0 and not notes,
          repr(notes))
    for session, rel in (("prd0012", ("plans", "x.md")), ("prd0015", ("auto-memory", "x.md")),
                         ("prd0016", ("hooks", "practice.py")),
                         ("prd0018", ("hooks", "README.md")), ("prd0019", ("work", "findings.md"))):
        r, notes = read_ctx(session, os.path.join(tmp, ".claude", *rel))
        check("a %s Read emits no notice" % "/".join(rel), r.returncode == 0 and not notes, repr(notes))
    r, notes = read_ctx("prd0014", hook_doc, agent="agent9")
    check("a subagent's first governed Read gets its own notice",
          len(notes) == 1 and "instruction_quality" in notes[0], repr(notes))
    r, notes = read_ctx("prd0014", hook_doc)
    check("the parent thread's first governed Read still fires after the subagent's",
          len(notes) == 1, repr(notes))

    # 2b. A relative harness Read in another checkout: the load held is that checkout's copy, so the
    # first-Read notice stays silent instead of judging the checkout the session started in.
    pair = os.path.join(tmp, "pair")
    p_root, b_root = os.path.join(pair, "P"), os.path.join(pair, "B")
    for root, body in ((p_root, "P instruction body\n"), (b_root, "B instruction body\n")):
        skill = os.path.join(root, ".claude", "skills", "instruction_quality", "SKILL.md")
        os.makedirs(os.path.dirname(skill), exist_ok=True)
        with open(skill, "w", encoding="utf-8") as fh:
            fh.write(body)
    rule = os.path.join(b_root, ".claude", "rules", "x.md")
    os.makedirs(os.path.dirname(rule), exist_ok=True)
    with open(rule, "w", encoding="utf-8") as fh:
        fh.write("A rule.\n")
    import _compaction_record
    import _hook_state
    os.environ["HARNESS_HOOK_STATE_DIR"] = state_dir
    try:
        _hook_state.mark_skill_in_context(
            "prd0015", "instruction_quality",
            digest=_compaction_record.skill_file_digest("instruction_quality", b_root))
    finally:
        os.environ.pop("HARNESS_HOOK_STATE_DIR", None)
    pair_env = dict(env, CLAUDE_PROJECT_DIR=p_root)
    r = subprocess.run([sys.executable, DISPATCH], input=json.dumps({
        "tool_name": "Read", "session_id": "prd0015", "cwd": b_root,
        "tool_input": {"file_path": ".claude/rules/x.md"}, "tool_response": {"content": "A rule."}}),
        capture_output=True, text=True, timeout=90, env=pair_env, cwd=b_root, encoding="utf-8")
    check("a relative harness Read in the call's checkout meets that checkout's held skill (no notice)",
          r.returncode == 0 and "Harness file" not in (r.stdout or ""), r.stdout[:300] + r.stderr[:200])

    # 2c. One bounded join: the client cuts one value at HOOK_TEXT_CAP, so a member appended after an emitting
    # member can never cut a unit that member already recorded as delivered.
    import post_read_dispatch
    from _hook_parts import HOOK_TEXT_CAP, merged_size
    reaper_text = "[reaper] reaped pid 1"
    room = HOOK_TEXT_CAP - merged_size([reaper_text])
    unit = "U" * (room - 3) + "END"
    stdout, stderr = post_read_dispatch.render([("reaper", reaper_text), ("skill_load_marker", unit),
                                                ("harness_read_notice", "Harness file notice. " * 20)])
    sent = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
    check("a unit sized to exactly HOOK_TEXT_CAP - merged_size behind a reaper line arrives whole",
          sent.endswith("U" * 10 + "END") and len(sent) == HOOK_TEXT_CAP, "%d" % len(sent))
    check("a member appended after the emitting member drops whole and the fault names it",
          "Harness file notice" not in sent and "harness_read_notice" in stderr, stderr[:200])
    stdout, stderr = post_read_dispatch.render([("reaper", reaper_text), ("harness_read_notice", "short note")])
    check("contexts that fit are joined by a blank line with no fault",
          json.loads(stdout)["hookSpecificOutput"]["additionalContext"] == reaper_text + "\n\nshort note"
          and stderr == "")
    check("no context prints nothing", post_read_dispatch.render([]) == ("", ""))

    # 3b. The reach member answers only a Read, reads the declarations once per Read, and a fault in it is one
    # advisory line, never a failure. In-process: a planted checkout and state directory, so no real state is written.
    import uuid
    import _reach
    import _reach_plant
    plant = _reach_plant.Plant()
    plant.use()
    check("a non-Read tool draws no reach text",
          post_read_dispatch.read_reach({"tool_name": "Grep", "session_id": "prd00040", "tool_input": {}}, 0) == ("", (), ""))
    inside = plant.payload("Read", {"file_path": plant.path(".claude/rules/planted_rule.md")},
                           tool_response={"content": "x"})
    outside = plant.payload("Read", {"file_path": os.path.join(tmp, "elsewhere.txt")}, tool_response={"content": "x"})
    report = plant.payload("Read", {"file_path": plant.write(".claude/scratch/main_check/r1/report.md", "report")},
                           tool_response={"content": "x"})
    calls = []
    real_declared = _reach.declared
    _reach.declared = lambda root: calls.append(root) or real_declared(root)
    try:
        post_read_dispatch.read_reach(inside, 0)
        inside_calls, calls[:] = len(calls), []
        post_read_dispatch.read_reach(report, 0)
        report_calls, calls[:] = len(calls), []
        post_read_dispatch.read_reach(outside, 0)
        outside_calls = len(calls)
    finally:
        _reach.declared = real_declared
    check("a Read inside the checkout reads the declarations once", inside_calls == 1, str(inside_calls))
    check("a Read of a harness-written artifact reads them once for both of its key kinds, path and read",
          report_calls == 1, str(report_calls))
    check("a Read outside the checkout that names no artifact reads none", outside_calls == 0, str(outside_calls))
    real_units = _reach.units_for

    def planted_fault(*args, **kwargs):
        raise RuntimeError("planted reach fault")
    _reach.units_for = planted_fault
    try:
        first = post_read_dispatch.read_reach(inside, 0)
        other_payload = dict(inside, session_id=str(uuid.uuid4()))
    finally:
        _reach.units_for = real_units
    check("a fault in the reach member is one data line naming the cause, delivered nothing, and the Read is allowed",
          first[0] == "" and first[2].startswith("[reach]") and "RuntimeError" in first[2] and "_reach.py" in first[2],
          repr(first))
    told, _err = post_read_dispatch.render([], [first[2]], inside)
    again, _err = post_read_dispatch.render([], [first[2]], inside)
    other, _err = post_read_dispatch.render([], [first[2]], other_payload)
    check("the dispatcher's join tells the fault line once per window", "[reach]" in told and again == "", again)
    check("another session is told again", "[reach]" in other, other)

    # 3. Malformed payload: the dispatcher fails open.
    r = run("{not json", env)
    check("malformed payload exits 0 with an empty or valid hook payload",
          r.returncode == 0 and valid_hook_output(r.stdout)
          and "Traceback" not in (r.stderr or ""),
          "stdout=%r stderr=%r" % (r.stdout[:200], r.stderr[:200]))

    total = check.calls
    print("\n%d/%d cases pass" % (total - len(failures), total))
    for f in failures:
        print("  FAIL " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
