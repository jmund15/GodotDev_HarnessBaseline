"""Re-runnable proof for hooks/harness_edit_skill_reminder.py cadence and advisory channel.

The reminder fires once per compaction, with or without a loaded skill. Cases feed real
PreToolUse payloads and assert on the emitted channel.

State is redirected with HARNESS_HOOK_STATE_DIR — this never touches ~/.claude/.routing_state/.

    python3 .claude/tests/test_harness_edit_skill_reminder.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
HOOKS = os.path.join(HERE, "..", "hooks")
sys.path.insert(0, HOOKS)
HOOK = os.path.join(HOOKS, "harness_edit_skill_reminder.py")
COMPACT_START = os.path.join(HOOKS, "subagent_compaction_rail.py")
MARKER = os.path.join(HOOKS, "skill_load_marker.py")
POST_READ = os.path.join(HOOKS, "post_read_dispatch.py")
SKILL_MD = "C:/repo/.claude/skills/instruction_quality/SKILL.md"

from _claude_scope import harness_tail, in_nested_checkout  # noqa: E402
from harness_edit_skill_reminder import is_harness_file  # noqa: E402

SID = "hesr0001"
HARNESS = "C:/repo/.claude/skills/testing/SKILL.md"
HOOKPY = "C:/repo/.claude/hooks/budget_posture.py"
COMMAND = "C:/repo/.claude/commands/explore.md"
UNMAPPED = "C:/repo/.claude/rules/harness_tooling.md"
NOT_HARNESS = "C:/repo/Spells/Fire/FireSpell.cs"
MEMORY = "C:/repo/.claude/auto-memory/gotcha_x.md"
LADDER = "C:/repo/.claude/reference/model_ladder_evidence.md"
TAGS = "C:/repo/.claude/skills/project_subsystems/adaptation.json"
LENSES = "C:/repo/.claude/commands/agents/session_audit_agents.md"
REFERENCE_DIR = os.path.join(HERE, "..", "skills", "instruction_quality", "reference")


def reference_line(name, prefix):
    """A line cut from the reference file itself, so the assertion cannot drift from its source."""
    with open(os.path.join(REFERENCE_DIR, name), encoding="utf-8") as fh:
        return next((line.strip() for line in fh if line.startswith(prefix)), "")


def owner_lines(rel, heading):
    """The non-empty lines of one `## ` section of an owner file under .claude/, cut here independently of the
    hook, so a case asserts the edit receives the owner's whole rule as it stands on disk."""
    with open(os.path.join(HERE, "..", *rel.split("/")), encoding="utf-8") as fh:
        text = fh.read()
    body = text.split("\n## " + heading + "\n", 1)[1].split("\n## ", 1)[0]
    return [line.strip() for line in body.splitlines() if line.strip()]


LADDER_RULE_LINES = owner_lines("commands/ladder_ingest.md", "What lands on the ladder")
assert LADDER_RULE_LINES
LAYERS_LINES = owner_lines("skills/instruction_quality/reference/layers.md", "Layers")
assert LAYERS_LINES
LAYER_FILES = ("CLAUDE.md", "CLAUDE.core.md", "CLAUDE.coding.md", "CLAUDE.godot.md", "CLAUDE.interactive.md",
               "guards/common.md", "guards/common.godot.md")
MEMORY_LANDING_LINES = [line for line in owner_lines("commands/reference/codify_memory.md", "Memory landing")[:3]]
assert MEMORY_LANDING_LINES
CMDS_REF_LINE = reference_line("skills_and_commands.md", "Read in full when the edit changes a skill")
assert CMDS_REF_LINE

# A checkout at <repo>/.claude/worktrees/<name>/ carries a `.claude` segment in
# EVERY path inside it, so these are the two cells that separate the worktree
# root from the harness surface. Distinct sessions give each one a fresh
# advisory window, so ALLOW/NUDGE reflects the classification, not the dedup.
WT = "C:/repo/.claude/worktrees/sync-pr110"
WT_UNLOADED = "hesr0002"   # nothing loaded — a misclassification would DENY
WT_LOADED = "hesr0003"     # loaded — a fresh window, so a NUDGE proves harness
WT_LOADED2 = "hesr0004"

ALLOW, DENY, NUDGE = "allow", "deny", "nudge"


def _spawn(hook, payload, env, spawned):
    """The hook's `main()` in this process (`_hook_call.call`); `spawned` starts it as a command."""
    if spawned:
        return subprocess.run([sys.executable, hook], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=60, env=env)
    code, out, err, _ = _hook_call.call(hook, payload, env=env)
    return subprocess.CompletedProcess([hook], code, out, err)


def run(hook, payload, env, spawned=False):
    r = _spawn(hook, payload, env, spawned)
    assert r.returncode == 0, r.stderr
    assert "Traceback" not in r.stderr, r.stderr
    out = (r.stdout or "").strip()
    if not out or out == "{}":
        return ALLOW, ""
    doc = json.loads(out)
    hook_out = doc.get("hookSpecificOutput") or {}
    if hook_out.get("permissionDecision") == "deny":
        return DENY, hook_out.get("permissionDecisionReason", "")
    if hook_out.get("additionalContext"):
        return NUDGE, hook_out["additionalContext"]
    return ALLOW, out


def compact_start(env, session=SID):
    """Fire the real SessionStart(compact) hook that clears the compaction-scoped state."""
    _hook_call.compact_start(COMPACT_START, env, session)


def edit(path, env, session=SID, tool="Edit", agent=""):
    payload = {"tool_name": tool, "session_id": session, "tool_input": {"file_path": path}}
    if agent:
        payload["agent_id"] = agent
    return run(HOOK, payload, env)


def read(path, env, session, tool_input=None):
    """The real PostToolUse Read dispatcher, fed the Read payload shape of test_post_read_dispatch.py; its stdout."""
    payload = {"tool_name": "Read", "session_id": session,
               "tool_input": dict(tool_input or {}, file_path=path),
               "tool_response": {"content": "# Instruction Quality"}}
    r = _spawn(POST_READ, payload, env, False)
    assert r.returncode == 0, r.stderr
    assert "Traceback" not in r.stderr, r.stderr
    return r.stdout or ""


def mark_skill_loaded(state_dir, session, agent="", env=None):
    """The real skill_load_marker, fed the PostToolUse payload of a Skill(instruction_quality) call."""
    payload = {"tool_name": "Skill", "session_id": session, "tool_input": {"skill": "instruction_quality"}}
    if agent:
        payload["agent_id"] = agent
    r = _spawn(MARKER, payload, dict(env or os.environ, HARNESS_HOOK_STATE_DIR=state_dir, PYTHONIOENCODING="utf-8"), False)
    assert r.returncode == 0, r.stderr


def main():
    tmp = tempfile.mkdtemp(prefix="hesrstate_")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=tmp, PYTHONIOENCODING="utf-8")
    cases = []

    got, reason = edit(HARNESS, env)
    cases.append(("a harness edit before the skill is in context is denied, naming its one load route and the re-check",
                  got == DENY and "skills/instruction_quality/SKILL.md" in reason
                  and 'Skill(skill="instruction_quality")' in reason
                  and "reference/principles.md" not in reason.split("\n\n--- ", 1)[0]))
    spawned_got, _ = run(HOOK, {"tool_name": "Edit", "session_id": SID, "tool_input": {"file_path": HARNESS}}, env, spawned=True)
    cases.append(("the hook run as a command denies the same edit", spawned_got == DENY))
    got, reason = edit(HOOKPY, env)
    cases.append(("a hook .py edit with the skill absent is allowed (harness code is not agent-facing text)",
                  got == ALLOW))
    got, reason = edit("C:/repo/.claude/settings.json", env)
    cases.append(("settings.json with the skill absent is allowed (OF6 O1)",
                  got == ALLOW))
    got, reason = edit("C:/repo/.claude/hooks/README.md", env)
    cases.append(("a hooks/README.md edit with the skill absent is allowed (a maintainer doc, not agent-facing text)",
                  got == ALLOW))
    got, reason = edit("C:/repo/.claude/work/findings.md", env)
    cases.append(("a work/ findings log with the skill absent is allowed (state, not doctrine)", got == ALLOW))
    got, reason = edit(COMMAND, env)
    cases.append(("a command edit's deny embeds reference/skills_and_commands.md and keeps the requirement and next step",
                  got == DENY and CMDS_REF_LINE in reason
                  and 'Skill(skill="instruction_quality")' in reason))
    got, reason = edit(UNMAPPED, env)
    cases.append(("an unmapped governed path names all four class files and embeds none",
                  got == DENY and all(f in reason for f in (
                      "skills_and_commands.md", "orchestration.md", "hooks.md", "claims_and_wording.md"))
                  and CMDS_REF_LINE not in reason))
    got, _ = edit(HARNESS, env)
    cases.append(("a second edit is denied again: a denial consumes no latch", got == DENY))

    mark_skill_loaded(tmp, SID)
    got, reason = edit(HARNESS, env)
    cases.append(("once the skill is loaded the edit passes with the reminder",
                  got == NUDGE and "instruction_quality" in reason))
    got, _ = edit(HARNESS, env)
    cases.append(("a second harness edit in the same session is silent", got == ALLOW))
    got, _ = edit(HOOKPY, env)
    cases.append(("and so is a hook edit", got == ALLOW))

    # A dispatched subagent shares the parent's session_id; its payload carries `agent_id`. Two Haiku
    # delegates edited doctrine unloaded on 2026-10-12 because the parent's load passed them.
    got, _ = edit(HARNESS, env, agent="agentsub01")
    cases.append(("a subagent's edit is denied while only its parent has loaded the skill", got == DENY))
    mark_skill_loaded(tmp, SID, agent="agentsub01")
    got, reason = edit(HARNESS, env, agent="agentsub01")
    cases.append(("the subagent's own load passes its edit", got in (NUDGE, ALLOW)))
    got, _ = edit(HARNESS, env, agent="agentsub02")
    cases.append(("a sibling subagent's load does not pass another subagent", got == DENY))
    mark_skill_loaded(tmp, "hesr0009", agent="agentsub03")
    got, _ = edit(HARNESS, env, session="hesr0009")
    cases.append(("a subagent's load does not pass its parent", got == DENY))

    # The parent's reminder and notes are not in a subagent's context, so the once-per-window latches are its own.
    # The parent edits twice: a note cut to its home line for room is whole, and latched, on the second edit.
    mark_skill_loaded(tmp, "hesragt1")
    mark_skill_loaded(tmp, "hesragt1", agent="agentsub04")
    edit(LADDER, env, session="hesragt1")
    edit(LADDER, env, session="hesragt1")
    got, reason = edit(LADDER, env, session="hesragt1", agent="agentsub04")
    cases.append(("a subagent gets the reminder its parent already got", "`premises` block" in reason))
    cases.append(("a subagent gets the editing note its parent already got", "/ladder_ingest" in reason))
    edit(LADDER, env, session="hesragt1", agent="agentsub04")
    got, _ = edit(LADDER, env, session="hesragt1", agent="agentsub04")
    cases.append(("the subagent's later edit in its window is silent", got == ALLOW))

    compact_start(env)
    got, reason = edit(HARNESS, env)
    cases.append(("a compaction drops the skill from context, so the gate denies again", got == DENY))
    mark_skill_loaded(tmp, SID)
    got, reason = edit(HARNESS, env)
    cases.append(("reloading after the compaction re-arms the advisory",
                  got == NUDGE and "instruction_quality" in reason))

    # A maintained artifact's editing rules reach every direct edit, after the latch too.
    got, reason = edit(LADDER, env)
    cases.append(("a ladder edit gets its maintaining command's rules after the reminder latched",
                  got == NUDGE and "/ladder_ingest" in reason))
    missing = [line for line in LADDER_RULE_LINES if line not in reason]
    cases.append(("the ladder note is the owner's whole section as it stands on disk (missing: %d, first: %r)"
                  % (len(missing), (missing or [""])[0][:80]), got == NUDGE and not missing))
    got, reason = edit(LADDER, env)
    cases.append(("a later ladder edit in the same context window repeats no note", got == ALLOW))
    compact_start(env)
    mark_skill_loaded(tmp, SID)
    got, reason = edit(LADDER, env)
    cases.append(("a compaction drops the note from context, so the next ladder edit carries it again",
                  got == NUDGE and "/ladder_ingest" in reason))
    mark_skill_loaded(tmp, "hesr0007")
    got, reason = edit(HARNESS, env, session="hesr0007")
    cases.append(("another harness file gets no ladder note",
                  got == NUDGE and "/ladder_ingest" not in reason))
    mark_skill_loaded(tmp, "hesr0008")
    got, reason = edit(TAGS, env, session="hesr0008")
    cases.append(("a sensitivity-tag registry edit gets the tag-authoring rules",
                  got == NUDGE and "re-implements a guard" in reason and "§Sensitivity tags" in reason))
    mark_skill_loaded(tmp, "hesr0009")
    got, reason = edit(LENSES, env, session="hesr0009")
    cases.append(("a lens-registry edit gets the admission-label rule",
                  got == NUDGE and "admission: conditional" in reason and "§Mandate admission" in reason))

    # A Workflow delegate has no Skill tool: a full Read of SKILL.md is its load, a bounded Read is not.
    got, _ = edit(HARNESS, env, session="hesr0010")
    cases.append(("a delegate's harness edit is denied before any load", got == DENY))
    read(SKILL_MD, env, "hesr0010", {"offset": 60, "limit": 10})
    got, _ = edit(HARNESS, env, session="hesr0010")
    cases.append(("a bounded SKILL.md Read does not load the skill", got == DENY))
    read(SKILL_MD, env, "hesr0010")
    got, reason = edit(HARNESS, env, session="hesr0010")
    cases.append(("a full SKILL.md Read loads the skill: the edit passes", got == NUDGE))
    got, _ = edit(HOOKPY, env, session="hesr0010")
    cases.append(("and a hook edit passes too, since the marker is the same", got in (ALLOW, NUDGE)))
    read("C:/repo/.claude/rules/harness_tooling.md", env, "hesr0011")
    got, _ = edit(HARNESS, env, session="hesr0011")
    cases.append(("a full Read of another harness file does not load the skill", got == DENY))
    read("C:/repo/.claude/skills/testing/SKILL.md", env, "hesr0012")
    got, _ = edit(HARNESS, env, session="hesr0012")
    cases.append(("a full Read of another skill's SKILL.md does not load instruction_quality", got == DENY))
    got, reason = edit(HARNESS, env, session="hesr0013")
    cases.append(("the deny names the Read route as well as Skill, and the re-check",
                  got == DENY and 'Skill(skill="instruction_quality")' in reason
                  and "Read" in reason))

    # Two checkouts with differing skill text: the session's project P, and a base checkout B it also edits. A load
    # is credited for the copy it delivered, so an edit or a Read of a governed file is judged against the copy of
    # the checkout holding that file, and a deny names the Read that loads that copy.
    two = tempfile.mkdtemp(prefix="hesrtwo_", dir=tmp)
    checkouts = {}
    for name in ("P", "B"):
        root = os.path.join(two, name)
        os.makedirs(os.path.join(root, ".claude", "skills", "instruction_quality"))
        with open(os.path.join(root, ".claude", "skills", "instruction_quality", "SKILL.md"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("---\ndescription: x\n---\n\n# Instruction Quality %s\n" % name)
        checkouts[name] = Path(root).resolve()
    p_env = dict(env, CLAUDE_PROJECT_DIR=str(checkouts["P"]))
    rule = {name: (root / ".claude" / "rules" / "x.md").as_posix() for name, root in checkouts.items()}
    b_skill = (checkouts["B"] / ".claude" / "skills" / "instruction_quality" / "SKILL.md").as_posix()
    read(b_skill, p_env, "hesr0020")
    got, _ = edit(rule["B"], p_env, session="hesr0020")
    cases.append(("a full Read of B's SKILL.md passes an edit of B's governed file", got == NUDGE))
    got, _ = edit(rule["P"], p_env, session="hesr0020")
    cases.append(("and leaves an edit of P's governed file denied: B's copy is not P's", got == DENY))
    mark_skill_loaded(tmp, "hesr0021", env=p_env)
    got, _ = edit(rule["P"], p_env, session="hesr0021")
    cases.append(("a Skill call (P's copy) passes an edit of P's governed file", got == NUDGE))
    got, reason = edit(rule["B"], p_env, session="hesr0021")
    cases.append(("an edit of B's file after only P's load is denied, naming the Read of B's copy and no Skill call",
                  got == DENY and b_skill in reason and "Skill(" not in reason))
    notice = read(b_skill, p_env, "hesr0022") + read(rule["B"], p_env, "hesr0022")
    cases.append(("a full Read of B's SKILL.md, and a Read of B's governed file after it, draw no load notice",
                  "denies any edit" not in notice))
    notice = read(rule["B"], p_env, "hesr0023")
    cases.append(("before any load that Read's notice names the Read of B's copy",
                  "denies any edit" in notice and b_skill in notice))
    # A `.claude/` holding no skill copy (a user-global `~/.claude`) governs nothing: its file falls to the project's.
    bare = Path(two) / "H"
    (bare / ".claude" / "rules").mkdir(parents=True)
    bare_rule = (bare.resolve() / ".claude" / "rules" / "x.md").as_posix()
    got, reason = edit(bare_rule, p_env, session="hesr0024")
    cases.append(("an edit of a file under a .claude/ with no skill copy names the Skill call, not a missing copy",
                  got == DENY and 'Skill(skill="instruction_quality")' in reason
                  and bare.resolve().as_posix() + "/.claude/skills" not in reason))
    mark_skill_loaded(tmp, "hesr0024", env=p_env)
    got, _ = edit(bare_rule, p_env, session="hesr0024")
    cases.append(("and the project's Skill load credits that edit", got == NUDGE))

    # Negatives.
    got, _ = edit(NOT_HARNESS, env)
    cases.append(("a production .cs file is not a harness surface", got == ALLOW))
    # A write under auto-memory/ delivers the memory-landing reference whole, once per window; it is not a harness
    # surface, so the skill's absence denies nothing, and a Read of a memory file delivers nothing.
    mem_session = "hesrmem1"
    got, reason = edit(MEMORY, env, session=mem_session)
    cases.append(("a memory write with the skill absent is not denied and carries the memory-landing reference whole",
                  got == NUDGE and MEMORY_LANDING_LINES and all(line in reason for line in MEMORY_LANDING_LINES)))
    got, _ = edit(MEMORY, env, session=mem_session)
    cases.append(("a second memory write in the same window is silent", got == ALLOW))
    got, _ = edit("C:/repo/.claude/auto-memory/MEMORY.md", env, session=mem_session)
    cases.append(("and so is a MEMORY.md write: the reference arrives once", got == ALLOW))
    compact_start(env, mem_session)
    got, reason = edit(MEMORY, env, session=mem_session, tool="Write")
    cases.append(("a compaction re-arms the memory delivery for a Write", got == NUDGE and MEMORY_LANDING_LINES[0] in reason))
    got, reason = edit(MEMORY, env, session=mem_session, agent="sub1")
    cases.append(("a subagent's first memory write carries its own copy", got == NUDGE and MEMORY_LANDING_LINES[0] in reason))
    got, _ = edit("C:/repo/.claude/auto-memory/archive/evidence_x.md", env, session="hesrmem2")
    cases.append(("a cold archive/ evidence file is no memory landing: silent", got == ALLOW))
    cases.append(("a Read of a memory file delivers no memory-landing reference",
                  MEMORY_LANDING_LINES[0] not in read(MEMORY, env, "hesrmem3")))
    got, _ = run(HOOK, {"tool_name": "Bash", "session_id": SID,
                        "tool_input": {"command": "ls"}}, env)
    cases.append(("an adjacent tool is untouched", got == ALLOW))

    cases.append(("uppercase drive/backslash harness paths keep their tail spelling",
                  harness_tail(r"C:\\repo\\.CLAUDE\\worktrees\\SYNC-PR110\\.CLAUDE\\Hooks\\Rule.md")
                  == "Hooks/Rule.md"))
    cases.append(("dot segments are removed from an in-repo harness tail",
                  harness_tail("C:/repo/.claude/./skills/../rules/rule.md")
                  == "rules/rule.md"))
    cases.append(("dot segments that escape a worktree do not create a harness path",
                  harness_tail("C:/repo/.claude/worktrees/sync-pr110/./.claude/./hooks/../../Spells/FireSpell.cs")
                  is None))
    cases.append(("uppercase worktree game paths remain outside the harness",
                  harness_tail(r"C:\\repo\\.CLAUDE\\worktrees\\SYNC-PR110\\Spells\\FireSpell.cs")
                  is None))

    # Any .claude/.cache/<name>-worktrees/<checkout>/ layout re-bases the same way; other .cache dirs do not.
    cases.append(("a game file in a .claude/.cache/task-worktrees checkout is outside the harness",
                  harness_tail("C:/repo/.claude/.cache/task-worktrees/x/Visual/a.md") is None))
    cases.append(("a .cache dir not named *worktrees is not a checkout",
                  not in_nested_checkout("C:/repo/.claude/.cache/baseline-repo/x/Visual/a.md")))
    cases.append(("that checkout's own .claude/ tail is its harness surface",
                  harness_tail("C:/repo/.claude/.cache/task-worktrees/x/.claude/rules/r.md") == "rules/r.md"))

    # The third layout, .claude/.cache/baseline-worktrees/<name>/ (baseline_sync / baseline_publish).
    cases.append(("a game file in a .claude/.cache/baseline-worktrees checkout is outside the harness",
                  harness_tail("C:/repo/.claude/.cache/baseline-worktrees/x/Visual/a.md") is None))
    cases.append(("that checkout's own .claude/ tail is its harness surface too",
                  harness_tail("C:/repo/.claude/.cache/baseline-worktrees/x/.claude/rules/r.md") == "rules/r.md"))

    # A `.claude` folder inside the outer root's scratch/ or logs/ (a test fixture's fake home) is a record, never doctrine.
    cases.append(("a fake home's CLAUDE.md under scratch/ is a scratch record, not root doctrine",
                  harness_tail("C:/repo/.claude/scratch/x/home/.claude/CLAUDE.md") == "scratch/x/home/.claude/CLAUDE.md"))
    cases.append(("so is a nested .claude under logs/, in any spelling",
                  harness_tail(r"C:\repo\.CLAUDE\Logs\x\.claude\rules\r.md") == "Logs/x/.claude/rules/r.md"))
    cases.append(("a scratch fake home's CLAUDE.md is not gated doctrine",
                  not is_harness_file("C:/repo/.claude/scratch/x/home/.claude/CLAUDE.md")))
    cases.append(("a worktree's own scratch fake home is a record too",
                  harness_tail(WT + "/.claude/scratch/x/home/.claude/CLAUDE.md") == "scratch/x/home/.claude/CLAUDE.md"))
    cases.append(("a fixture tree under tests/ keeps its inner .claude tail",
                  harness_tail("C:/repo/.claude/tests/fixtures/r1/tree/.claude/hooks/h.py") == "hooks/h.py"))
    cases.append(("a nested .claude outside scratch/logs still takes the last segment",
                  harness_tail("C:/repo/.claude/.cache/baseline-repo/.claude/CLAUDE.md") == "CLAUDE.md"))
    cases.append(("root doctrine and a rules file stay gated",
                  is_harness_file("C:/repo/.claude/CLAUDE.md") and is_harness_file("C:/repo/.claude/rules/x.md")))

    # A cache mirror under .claude/.cache/ is not guidance this session authors.
    got, _ = edit("C:/repo/.claude/.cache/baseline-repo/skills/x/SKILL.md", env, session="hesr0005")
    cases.append(("a .claude/.cache/ mirror file is not gated", got == ALLOW))
    cache_surface = "C:/repo/.claude/.cache/task-worktrees/x/.claude/skills/x/SKILL.md"
    got, _ = edit(cache_surface, env, session="hesr0006")
    cases.append(("a cache-hosted checkout's own .claude/ surface is gated", got == DENY))
    mark_skill_loaded(tmp, "hesr0006")
    got, _ = edit(cache_surface, env, session="hesr0006")
    cases.append(("and advised once the skill is loaded", got == NUDGE))

    # A worktree nested under .claude/worktrees/ re-bases onto its own root.
    got, reason = edit(WT + "/Visual/CREDITS.md", env, session=WT_UNLOADED)
    cases.append(("a repo file inside a .claude/worktrees checkout is not gated",
                  got == ALLOW))

    mark_skill_loaded(tmp, WT_LOADED)
    got, reason = edit(WT + "/.claude/rules/x.md", env, session=WT_LOADED)
    cases.append(("that checkout's own .claude/ surface is still gated",
                  got == NUDGE))

    mark_skill_loaded(tmp, WT_LOADED2)
    got, reason = edit(WT + "/.claude/CLAUDE.md", env, session=WT_LOADED2)
    cases.append(("and so is its CLAUDE.md", got == NUDGE))

    # An owned note falls back to its home line, never a clipped section, when the section cannot reach the agent.
    import harness_edit_skill_reminder as hook  # noqa: E402
    cases.append(("advance_notice asks for the load and does not name the principles read the load delivers",
                  "reference/principles.md" not in hook.advance_notice(HARNESS)))
    cases.append(("build_reminder names reference/principles.md",
                  "reference/principles.md" in hook.build_reminder(HARNESS)))
    # The standing principles line names the read only while the window holds no delivery of the unit (the skill's load
    # delivers it), and a delivery to one agent leaves another agent's window unserved.
    import _hook_state  # noqa: E402
    repo = os.path.abspath(os.path.join(HERE, "..", ".."))
    saved = {key: os.environ.get(key) for key in ("HARNESS_HOOK_STATE_DIR", "CLAUDE_PROJECT_DIR")}
    os.environ["HARNESS_HOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="hesrheld_", dir=tmp)
    os.environ["CLAUDE_PROJECT_DIR"] = repo
    try:
        rel = ".claude/skills/instruction_quality/reference/principles.md"
        _hook_state.mark_doc_in_context("held-yes", rel, "", _hook_state.doc_digest(os.path.join(repo, rel)))
        surfaces = (lambda *who: hook.advance_notice(HARNESS, False, *who), lambda *who: hook.deny_text(HARNESS, *who),
                    lambda *who: hook.build_reminder(HARNESS, *who))
        pending, loaded = surfaces[:2], surfaces[2]
        cases.append(("with no delivery record and the load pending, the notice and the deny leave the read to the load",
                      not any("reference/principles.md" in surface("held-no", "") for surface in pending)))
        cases.append(("with no delivery record and the skill loaded, the reminder names reference/principles.md",
                      "reference/principles.md" in loaded("held-no", "")))
        cases.append(("with the unit delivered no surface sends the agent to read reference/principles.md again",
                      not any("reference/principles.md" in surface("held-yes", "") for surface in surfaces)))
        cases.append(("a delivery to the main session leaves a subagent's window unserved: the line names the read",
                      "reference/principles.md" in loaded("held-yes", "sub")))
        cases.append(("the harness goal file stays named when the unit is delivered",
                      all("harness goal file" in surface("held-yes", "") for surface in surfaces)))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    cases.append(("build_reminder carries the commit's premises duty to the editor who commits next",
                  "`premises` block" in hook.build_reminder(HARNESS)
                  and "reference/evidence_contract.md" in hook.build_reminder(HARNESS)))
    cases.append(("build_reminder tells a writer whose dispatcher commits to write the whole message to a file it names",
                  ".msg.txt" in hook.build_reminder(HARNESS) and "commitMessage:" in hook.build_reminder(HARNESS)))
    cases.append(("build_reminder carries the other half of the doctrine-commit rule: a thin or reasoned basis binds",
                  all(token in hook.build_reminder(HARNESS) for token in ("basis: thin", "basis: reasoned"))))

    # A file in another checkout: every path the notice and deny name, and the body the deny embeds, come
    # from that checkout, never the session project's copy.
    other = tempfile.mkdtemp(prefix="hesrother_", dir=tmp)
    iq = os.path.join(other, ".claude", "skills", "instruction_quality")
    os.makedirs(os.path.join(iq, "reference"))
    with open(os.path.join(iq, "SKILL.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Other checkout skill\n")
    for name in ("principles.md", "skills_and_commands.md"):
        with open(os.path.join(iq, "reference", name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("OTHER-CHECKOUT %s\n" % name)
    os.makedirs(os.path.join(other, ".claude", "commands"))
    other_file = os.path.join(other, ".claude", "commands", "own.md")
    with open(other_file, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Own\n")
    other_ref = os.path.join(iq, "reference").replace("\\", "/")
    notice = hook.advance_notice(other_file)
    deny = hook.deny_text(other_file)
    cases.append(("another checkout's edit names that checkout's reference files in the notice",
                  other_ref + "/skills_and_commands.md" in notice))
    cases.append(("another checkout's edit names and embeds that checkout's reference file in the deny",
                  other_ref + "/skills_and_commands.md" in deny
                  and "OTHER-CHECKOUT skills_and_commands.md" in deny))
    cases.append(("another checkout's build_reminder names that checkout's reference files",
                  other_ref + "/" in hook.build_reminder(other_file)))
    root = tempfile.mkdtemp(prefix="hesrowner_", dir=tmp)
    os.makedirs(os.path.join(root, "commands"))
    with open(os.path.join(root, "commands", "own.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Own\n\n## Rule\n\nPLANTED-RULE line.\n\n## Next\n\nOTHER-SECTION line.\n")
    fits = hook.owned_note("Own edit", "commands/own.md", "Rule", room=1000, root=root)
    cases.append(("an owned note carries its section and stops at the next heading",
                  "PLANTED-RULE" in fits and "OTHER-SECTION" not in fits))
    tight = hook.owned_note("Own edit", "commands/own.md", "Rule", room=len(fits) - 1, root=root)
    cases.append(("a section past the room left under the client's cap becomes the home line",
                  "PLANTED-RULE" not in tight and "commands/own.md" in tight))
    gone = hook.owned_note("Own edit", "commands/absent.md", "Rule", room=1000, root=root)
    cases.append(("an unreadable owner becomes the home line", "commands/absent.md" in gone))

    # An owned note the first edit's shared room cut to its home line is not spent: the next edit of the path, with
    # the whole cap to itself, still carries the section. One that never fits a whole cap is told once as its home line.
    latch_env = os.environ.get("HARNESS_HOOK_STATE_DIR")
    os.environ["HARNESS_HOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="hesrlatch_", dir=tmp)
    real_cap, real_in_context = hook.HOOK_TEXT_CAP, hook.skill_in_context
    hook.skill_in_context = lambda *args, **kwargs: True
    try:
        full = hook.owned_note(*hook.OWNED_NOTES["reference/model_ladder_evidence.md"])
        general = hook.build_reminder(LADDER)
        hook.HOOK_TEXT_CAP = len(general) + 1 + len(full) - 1
        call = lambda session: (hook.process({"tool_name": "Edit", "session_id": session,
                                              "tool_input": {"file_path": LADDER}}) or {}).get("context", "")
        first, second, third = call("latch-note"), call("latch-note"), call("latch-note")
        home = hook.OWNED_NOTES["reference/model_ladder_evidence.md"][1]
        cases.append(("L2: a note cut to its home line by the shared room is not spent",
                      home in first and full not in first))
        cases.append(("L2: the next edit of that path, with the whole cap, carries the whole note", full in second))
        cases.append(("L2: the delivered whole note is spent", third == ""))
        hook.HOOK_TEXT_CAP = len(full) - 1
        tight = [call("latch-tight"), call("latch-tight")]
        cases.append(("L2: a note that never fits a whole cap is told once as its home line",
                      home in tight[0] and tight[1] == ""))
        hook.HOOK_TEXT_CAP = real_cap
        whole = hook.memory_landing_note(MEMORY, "memcapwhole1")
        hook.HOOK_TEXT_CAP = len(whole) - 1
        cut = hook.memory_landing_note(MEMORY, "memcapcut2")
        cases.append(("a memory landing reference past the cap becomes its home line, which fits",
                      whole and cut and hook.MEMORY_LANDING_REL in cut and len(cut) <= hook.HOOK_TEXT_CAP
                      and cut != whole))
    finally:
        hook.HOOK_TEXT_CAP, hook.skill_in_context = real_cap, real_in_context
        if latch_env is None:
            os.environ.pop("HARNESS_HOOK_STATE_DIR", None)
        else:
            os.environ["HARNESS_HOOK_STATE_DIR"] = latch_env

    # A chain or delegate-overlay file is a layer file: its edit carries layers.md §Layers, once per section.
    for n, name in enumerate(LAYER_FILES):
        session = "hesrl%03d" % n
        mark_skill_loaded(tmp, session)
        got, reason = edit("C:/repo/.claude/" + name, env, session=session)
        missing = [line for line in LAYERS_LINES if line not in reason]
        cases.append(("a first edit of %s carries layers.md §Layers whole (missing: %d)" % (name, len(missing)),
                      got == NUDGE and "reference/layers.md" in reason and not missing))
    mark_skill_loaded(tmp, "hesrl100")
    got, reason = edit(WT + "/.claude/CLAUDE.md", env, session="hesrl100")
    cases.append(("a worktree checkout's own CLAUDE.md carries layers.md §Layers whole",
                  got == NUDGE and all(line in reason for line in LAYERS_LINES)))
    mark_skill_loaded(tmp, "hesrl101")
    got, reason = edit("C:/repo/CLAUDE.md", env, session="hesrl101")
    cases.append(("a repo-root CLAUDE.md (no .claude tail) is not governed and carries no §Layers",
                  got == ALLOW and not any(line in reason for line in LAYERS_LINES)))
    mark_skill_loaded(tmp, "hesrl102")
    got, reason = edit("C:/repo/.claude/guards/survey.md", env, session="hesrl102")
    cases.append(("a kind file under guards/ gets the general reminder and no §Layers",
                  got == NUDGE and "instruction_quality" in reason and not any(l in reason for l in LAYERS_LINES)))
    mark_skill_loaded(tmp, "hesrl103")
    got, reason = edit(HARNESS, env, session="hesrl103")
    cases.append(("a skill edit gets no §Layers", got == NUDGE and not any(l in reason for l in LAYERS_LINES)))
    got, reason = edit("C:/repo/.claude/CLAUDE.core.md", env, session="hesrl104")
    cases.append(("before the skill loads a chain edit is still denied, and the deny carries no §Layers note",
                  got == DENY and not any(l in reason for l in LAYERS_LINES)))

    # One §Layers section serves six paths, so one window holds it once: the latch is per section, not per path.
    mark_skill_loaded(tmp, "hesrl105")
    edit("C:/repo/.claude/CLAUDE.core.md", env, session="hesrl105")
    got, reason = edit("C:/repo/.claude/CLAUDE.coding.md", env, session="hesrl105")
    cases.append(("L3: a second chain file in the same window repeats no §Layers",
                  not any(line in reason for line in LAYERS_LINES)))
    compact_start(env, "hesrl105")
    mark_skill_loaded(tmp, "hesrl105")
    got, reason = edit("C:/repo/.claude/CLAUDE.godot.md", env, session="hesrl105")
    cases.append(("L3: after a compaction the next chain edit carries §Layers again",
                  got == NUDGE and all(line in reason for line in LAYERS_LINES)))

    # Room: when the general reminder plus the section pass the cap, the first chain edit names the home and the next
    # carries the whole section, the L2 pattern pointed at a layer row.
    latch_env = os.environ.get("HARNESS_HOOK_STATE_DIR")
    os.environ["HARNESS_HOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="hesrroom_", dir=tmp)
    real_cap, real_in_context = hook.HOOK_TEXT_CAP, hook.skill_in_context
    hook.skill_in_context = lambda *args, **kwargs: True
    try:
        core = "C:/repo/.claude/CLAUDE.core.md"
        row = hook.OWNED_NOTES.get("CLAUDE.core.md")
        cases.append(("a CLAUDE.core.md row exists in OWNED_NOTES", row is not None))
        if row:
            full = hook.owned_note(*row)
            hook.HOOK_TEXT_CAP = len(hook.build_reminder(core)) + 1 + len(full) - 1
            call = lambda session: (hook.process({"tool_name": "Edit", "session_id": session,
                                                  "tool_input": {"file_path": core}}) or {}).get("context", "")
            first, second = call("room-layers"), call("room-layers")
            cases.append(("room: the first chain edit carries the home line, not the section",
                          row[1] in first and full not in first))
            cases.append(("room: the next chain edit carries the whole section", full in second))
    finally:
        hook.HOOK_TEXT_CAP, hook.skill_in_context = real_cap, real_in_context
        if latch_env is None:
            os.environ.pop("HARNESS_HOOK_STATE_DIR", None)
        else:
            os.environ["HARNESS_HOOK_STATE_DIR"] = latch_env

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
