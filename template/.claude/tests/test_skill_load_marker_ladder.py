"""Proof cases for the ladder injection on Skill(orchestration) (hooks/skill_load_marker.py) and the
Workflow-time fallback it replaces (hooks/workflow_provider_guard.py): the rows arrive BEFORE a pin is
chosen, and only once per session."""
import json
import os
import re
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _planted_checkout import enter_planted_checkout  # noqa: E402
from _transport_fixture import hook_env  # noqa: E402

enter_planted_checkout()  # the hooks it runs ask git about the working directory

HOOKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
MARKER = os.path.join(HOOKS, "skill_load_marker.py")
GUARD = os.path.join(HOOKS, "workflow_provider_guard.py")
TIER = "(?:orchestrator|architect|executor|fanout|scout)"


def run(hook, payload):
    out = subprocess.run([sys.executable, hook], env=hook_env(), input=json.dumps(payload),
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout).get("hookSpecificOutput", {}) if out.stdout.strip() else {}


def test_orchestration_load_injects_ladder_and_workflow_then_stays_quiet():
    sid = uuid.uuid4().hex     # state files key on the first 8 chars of the id — a shared prefix collides
    h = run(MARKER, {"tool_name": "Skill", "session_id": sid, "tool_input": {"skill": "orchestration"}})
    ctx = h.get("additionalContext", "")
    assert h.get("hookEventName") == "PostToolUse" and "[role ladder" in ctx and "luna:" in ctx, h  # family names: a new version never churns them
    # compact rows `model: tier, cost N` in ladder order, plus the pointer to the full table; never a cut cell
    assert "model_ladder_evidence.md" in ctx and "in ladder order" in ctx and "your choice" in ctx, ctx
    # rows are asserted by family name and tier-token shape; an effort, a model id or a family's tier claims
    # change with the data and the owner's rulings
    for family in ("fable", "opus", "sonnet", "haiku"):
        # a supplementary tier prints in place (`architect (supplementary)/executor`) or after the plain
        # tiers (`executor +architect (supplementary)`)
        mark = r"%s(?: \(supplementary\))?" % TIER
        assert re.search(r"\b%s: %s(?:/%s)*(?: \+%s \(supplementary\))?," % (family, mark, mark, TIER), ctx), (family, ctx)
    assert not re.search(r"claude-[a-z]+-\d|gpt-\d", ctx), ctx
    # Compact per row, not a total: the ladder gains rows by design. A row is a name, a tier list or its role
    # cell's short phrase, and an effort; a pasted role or ± cell runs to hundreds of characters.
    rows = ctx.split("model_ladder_evidence.md. ", 1)[-1].split("; ")
    assert "(effort:" not in ctx and all(len(r) <= 80 for r in rows), [r for r in rows if len(r) > 80]
    # the same session's Workflow call no longer repeats the rows
    g = run(GUARD, {"tool_name": "Workflow", "session_id": sid, "tool_input": {"name": "review-fanout"}})
    assert "[role ladder" not in g.get("additionalContext", ""), g


def test_workflow_authoring_load_names_the_dispatch_engine_once():
    sid = uuid.uuid4().hex
    payload = {"tool_name": "Skill", "session_id": sid, "tool_input": {"skill": "workflow-authoring"}}
    ctx = run(MARKER, payload).get("additionalContext", "")
    assert "/delegate" in ctx and "orchestration" in ctx and "Workflow(name=" not in ctx, ctx
    assert run(MARKER, payload) == {}, "fires once per compaction"
    sub = dict(payload, session_id=uuid.uuid4().hex, agent_id="sub1")
    assert run(MARKER, sub) == {}, "a subagent's load never gets the parent's note"


def test_other_skills_inject_nothing():
    h = run(MARKER, {"tool_name": "Skill", "session_id": "ladder-proof-other", "tool_input": {"skill": "testing"}})
    assert h == {}, h


def test_workflow_without_the_skill_gets_no_ladder_fallback():
    sid = uuid.uuid4().hex     # state files key on the first 8 chars of the id — a shared prefix collides
    g = run(GUARD, {"tool_name": "Workflow", "session_id": sid, "tool_input": {"name": "review-fanout"}})
    # the doctrine gate denies a call without the ladder in context; an admitted call repeats no rows
    assert "[role ladder" not in g.get("additionalContext", ""), g


def _read_marks(tool_input, tool="Read", tool_response=None):
    """skills_loaded after one PostToolUse payload, under a throwaway state dir."""
    import tempfile
    state = tempfile.mkdtemp()
    sid = uuid.uuid4().hex
    payload = {"tool_name": tool, "session_id": sid, "tool_input": tool_input}
    if tool_response is not None:
        payload["tool_response"] = tool_response
    out = subprocess.run([sys.executable, MARKER], env=hook_env(HARNESS_HOOK_STATE_DIR=state),
                         input=json.dumps(payload),
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    path = os.path.join(state, sid[:8] + ".json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return json.load(handle).get("skills_loaded") or []


SKILL_MD = os.path.join(os.path.dirname(HOOKS), "skills", "instruction_quality", "SKILL.md")


def test_full_skill_read_marks_the_skill_loaded():
    assert _read_marks({"file_path": SKILL_MD}) == ["instruction_quality"]


def test_partial_skill_read_marks_nothing():
    assert _read_marks({"file_path": SKILL_MD, "limit": 40}) == []
    assert _read_marks({"file_path": SKILL_MD, "offset": 10}) == []


def test_errored_full_skill_read_marks_nothing():
    assert _read_marks({"file_path": SKILL_MD}, tool_response={"is_error": True}) == []
    assert _read_marks({"file_path": SKILL_MD}, tool_response={"is_error": False}) == ["instruction_quality"]


def test_skill_read_records_the_body_of_the_file_it_read():
    """A Read of another checkout's SKILL.md (a worktree) delivered that file, so the load's digest is that
    file's: the dispatch gate, rooted in that checkout, then counts it as loaded."""
    import tempfile
    sys.path.insert(0, HOOKS)
    import _compaction_record
    import _hook_state
    other = tempfile.mkdtemp()
    path = os.path.join(other, ".claude", "skills", "instruction_quality", "SKILL.md")
    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("---\nname: instruction_quality\n---\n\nA worktree's edited copy.\n")
    state = tempfile.mkdtemp()
    sid = uuid.uuid4().hex
    payload = {"tool_name": "Read", "session_id": sid, "tool_input": {"file_path": path}}
    out = subprocess.run([sys.executable, MARKER], env=hook_env(HARNESS_HOOK_STATE_DIR=state),
                         input=json.dumps(payload), capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    with open(os.path.join(state, sid[:8] + ".json"), encoding="utf-8") as handle:
        held = json.load(handle)[_hook_state._COMPACTION_KEY][_hook_state._skill_keys("instruction_quality", "")[0]]
    assert held == [_compaction_record.skill_file_digest("instruction_quality", other)], held


def test_other_reads_mark_nothing():
    other = os.path.join(os.path.dirname(HOOKS), "skills", "instruction_quality", "reference", "x.md")
    assert _read_marks({"file_path": other}) == []
    assert _read_marks({"file_path": os.path.join(os.path.dirname(HOOKS), "CLAUDE.md")}) == []


def test_a_relative_skill_read_in_another_checkout_records_that_checkouts_copy():
    """A session started in P and run from B: a relative Read resolves in B, so the digest it records is B's
    `SKILL.md` -- the copy `skill_in_context(root=B)` later judges -- and P's differing copy is not credited."""
    import tempfile
    state = tempfile.mkdtemp(prefix="skillread_")
    sid = uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp:
        p, b = os.path.join(tmp, "P"), os.path.join(tmp, "B")
        for root, body in ((p, "P instruction body\n"), (b, "B instruction body\n")):
            skill = os.path.join(root, ".claude", "skills", "instruction_quality", "SKILL.md")
            os.makedirs(os.path.dirname(skill))
            with open(skill, "w", encoding="utf-8") as fh:
                fh.write(body)
        payload = {"tool_name": "Read", "session_id": sid, "cwd": b,
                   "tool_input": {"file_path": ".claude/skills/instruction_quality/SKILL.md"},
                   "tool_response": {"file": {"startLine": 1, "numLines": 2, "totalLines": 2}}}
        env = hook_env(HARNESS_HOOK_STATE_DIR=state)
        env["CLAUDE_PROJECT_DIR"] = p
        done = subprocess.run([sys.executable, MARKER], env=env, input=json.dumps(payload),
                              capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        sys.path.insert(0, HOOKS)
        import _hook_state
        saved = os.environ.get("HARNESS_HOOK_STATE_DIR")
        os.environ["HARNESS_HOOK_STATE_DIR"] = state
        try:
            assert _hook_state.skill_in_context(sid, "instruction_quality", root=b), \
                "the read records the call checkout's copy"
            assert not _hook_state.skill_in_context(sid, "instruction_quality", root=p), \
                "the session checkout's differing copy is not credited"
        finally:
            if saved is None:
                os.environ.pop("HARNESS_HOOK_STATE_DIR", None)
            else:
                os.environ["HARNESS_HOOK_STATE_DIR"] = saved


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
    print("OK")
