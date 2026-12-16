"""Proof for `instruction_quality`'s reach: `principles.md` rides the skill's load as a companion unit, the four class
references reach a Read of a file of their class by `path:` keys, and the edit gate's class map is those declarations.

The real hook entries run by subprocess over this checkout's real `.claude` tree, with a private hook-state directory
and a transcript planted the way the client writes it after a compaction. The client is the stubbed boundary; the
slice's live `claude -p` run crosses it. Class-map cases call `harness_edit_skill_reminder` in process. Tie and
specificity cases use a planted checkout (`_reach_plant.Plant`), since the real tree declares no tie.

    python3 .claude/tests/test_reach_instruction_quality.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
from _reach_plant import HOOKS, Plant, reference  # noqa: E402
from _transport_fixture import hook_env  # noqa: E402

REPO = os.path.dirname(os.path.dirname(HERE)).replace("\\", "/")
# A case that calls the units in process outside a `Tree` (the class map) writes the declaration cache and fault marks
# to the ambient hook-state directory, which a run direct from a shell would make the real one: plant it.
os.environ["HARNESS_HOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="reach_iq_ambient_state_")
IQ_REF = ".claude/skills/instruction_quality/reference/"
PRINCIPLES = IQ_REF + "principles.md"
SKILLS_AND_COMMANDS = IQ_REF + "skills_and_commands.md"
ORCHESTRATION = IQ_REF + "orchestration.md"
HOOKS_MD = IQ_REF + "hooks.md"
CLAIMS = IQ_REF + "claims_and_wording.md"
CLASS_REFS = (SKILLS_AND_COMMANDS, ORCHESTRATION, HOOKS_MD, CLAIMS)
# The units the layer table, the move at the cap and a reference's delivery ride, each at the Read that precedes its
# decision: (unit, a Read that delivers it, a Read that does not).
LAYERS = IQ_REF + "layers.md"
SPLITTING = IQ_REF + "splitting_a_body.md"
REACH_DECLARATIONS = IQ_REF + "reach_declarations.md"
SPLIT_UNITS = (
    (LAYERS, (".claude/CLAUDE.core.md", ".claude/guards/common.md", ".claude/commands/reference/codify_route.md"),
     ".claude/rules/harness_tooling.md"),
    (SPLITTING, (".claude/commands/codify.md", ".claude/commands/checklists/code_quality.md",
                 ".claude/skills/orchestration/SKILL.md"), ".claude/commands/reference/codify_route.md"),
    (REACH_DECLARATIONS, (".claude/reference/semantic_search.md", ".claude/skills/orchestration/reference/rigor.md"),
     ".claude/commands/codify.md"),
)

PLANTED_KEYS = (("companion", "instruction_quality"),
                ("path", ".claude/commands/**/*.md"), ("path", ".claude/skills/**/*.md"),
                ("path", ".claude/workflows/**/*.md"), ("path", ".claude/skills/orchestration/**/*.md"),
                ("path", ".claude/hooks/*.py"), ("path", ".claude/reference/**/*.md"),
                ("path", ".claude/CLAUDE*.md"), ("path", ".claude/guards/common*.md"),
                ("path", ".claude/commands/reference/codify_route.md"), ("path", ".claude/commands/*.md"),
                ("path", ".claude/commands/checklists/*.md"), ("path", ".claude/skills/*/SKILL.md"),
                ("path", ".claude/skills/*/reference/*.md"))

# The files and section ranges the hook's class map named before the fold (`REFERENCE_FILES`, removed by this slice).
# The read-when text each names is its declaration's `decision:`; the fold's commit records that it equals the old text.
OLD_CLASSES = (("skills_and_commands.md", "§7-§11"), ("orchestration.md", "§12"), ("hooks.md", "§13-§16"),
               ("claims_and_wording.md", "§17-§18"))
# Every branch of the old map, a defensive line among them: (path below the checkout, the class file or None).
OLD_BRANCHES = (
    (".claude/workflows/worklog_relevance.prompt.md", "orchestration.md"),
    (".claude/skills/orchestration/SKILL.md", "orchestration.md"),
    (".claude/skills/orchestration/reference/rows.md", "orchestration.md"),
    (".claude/commands/codify.md", "skills_and_commands.md"),
    (".claude/commands/agents/session_audit_agents.md", "skills_and_commands.md"),
    (".claude/skills/testing/SKILL.md", "skills_and_commands.md"),
    (".claude/skills/orchestration.md", "skills_and_commands.md"),
    (".claude/reference/source_trust.md", "claims_and_wording.md"),
    (".claude/rules/harness_tooling.md", None),
    (".claude/CLAUDE.md", None),
    (".claude/guards/common.md", None),
    (".claude/agents/x.md", None),
    (".claude/hooks/reach_observer.py", None),          # harness code: is_harness_file admits no hook
    (".claude/skills/project_subsystems/adaptation.json", None),
    (".claude/workflows/dispatch.js", None),
    ("Spells/Fire/FireSpell.cs", None),
)


class Tree:
    """This checkout's real `.claude` tree with a private hook-state directory and a fresh session id. Nothing is
    written into the tree: the state and the transcript live in the state directory."""

    def __init__(self):
        self.root = REPO
        self.hook_state = tempfile.mkdtemp(prefix="reach_iq_state_")
        self.sid = str(uuid.uuid4())

    def path(self, rel):
        return "%s/%s" % (self.root, rel)

    def env(self):
        env = hook_env(HARNESS_HOOK_STATE_DIR=self.hook_state, CLAUDE_PROJECT_DIR=self.root,
                       CC_CACHESTAT_DIR=self.hook_state)
        env.pop("CLAUDE_CODE_SIDECAR_PROMPT_FILE", None)
        return env

    def use(self):
        os.environ["HARNESS_HOOK_STATE_DIR"] = self.hook_state
        os.environ["CLAUDE_PROJECT_DIR"] = self.root

    def payload(self, tool, tool_input, **extra):
        return dict({"session_id": self.sid, "cwd": self.root, "tool_name": tool, "tool_input": tool_input}, **extra)

    def run(self, script, payload, spawned=False):
        """`(exit code, the hook's text, stderr)`: `additionalContext`, a deny's reason, or raw stdout. The hook's
        `main()` runs in this process (`_hook_call.call`); `spawned` starts it as a command."""
        if spawned:
            done = subprocess.run([sys.executable, os.path.join(HOOKS, script)], env=self.env(), input=json.dumps(payload),
                                  capture_output=True, text=True, timeout=60, encoding="utf-8")
        else:
            code, out, err, _ = _hook_call.call(os.path.join(HOOKS, script), payload, env=self.env())
            done = subprocess.CompletedProcess([script], code, out, err)
        text = done.stdout
        if done.stdout.strip().startswith("{"):
            out = json.loads(done.stdout).get("hookSpecificOutput", {})
            text = out.get("additionalContext") or out.get("permissionDecisionReason") or ""
            if out.get("permissionDecision") == "deny":
                text = "DENY " + text
        return done.returncode, text, done.stderr

    def read(self, rel, agent_id="", spawned=False):
        extra = {"agent_id": agent_id} if agent_id else {}
        code, text, err = self.run("post_read_dispatch.py", self.payload("Read", {"file_path": self.path(rel)}, **extra),
                                   spawned=spawned)
        assert code == 0, err
        return text

    def log_rows(self):
        path = os.path.join(self.hook_state, "reach_log.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def transcript_after_compaction(self):
        """The client's rows after a compaction (`_reach_plant.Plant.transcript_after_compaction`), the boundary a
        minute ahead, then the real `instruction_quality` body re-attached whole."""
        rows = {}
        with open(os.path.join(HERE, "fixtures", "compaction_state", "rows.jsonl"), encoding="utf-8") as fh:
            for line in fh:
                item = json.loads(line)
                rows[item["label"]] = item["row"]
        stamp = datetime.fromtimestamp(time.time() + 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        with open(self.path(".claude/skills/instruction_quality/SKILL.md"), encoding="utf-8") as fh:
            body = fh.read().split("\n---\n", 1)[1].lstrip("\n")
        skill = {"name": "instruction_quality", "path": "projectSettings:instruction_quality",
                 "content": "Base directory for this skill: %s\n\n%s" % (
                     self.path(".claude/skills/instruction_quality"), body)}
        attachment = {"parentUuid": "00000000-0000-4000-8000-000000000000", "isSidechain": False,
                      "type": "attachment", "attachment": {"type": "invoked_skills", "skills": [skill]}}
        path = os.path.join(self.hook_state, "_transcript.jsonl")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for item in (dict(rows["boundary_manual"], timestamp=stamp), rows["compact_summary"],
                         rows["api_request_blob"], attachment):
                fh.write(json.dumps(item, separators=(",", ":")) + "\n")
        return path.replace("\\", "/")


def _hook():
    import harness_edit_skill_reminder
    return harness_edit_skill_reminder


def _reach():
    import _reach
    return _reach


def _body(rel):
    """A reference's body as its injected unit delivers it: the real `_reach._unit`, below its head, stripped."""
    unit = _reach()._unit(REPO, _declared()[rel])
    return unit.text.split("\n\n", 1)[1].strip()


def _head(rel):
    return "[reference] %s: %s" % (_declared()[rel].decision, rel)


def _declared():
    return {decl.path: decl for decl in _reach().declared(REPO)}


def _notice(text):
    return [line for line in text.splitlines() if line.startswith("Harness file")]


# --- the companion -------------------------------------------------------------------------------------------------

def test_principles_declares_the_companion_and_each_class_reference_its_class():
    decls = _declared()
    assert decls[PRINCIPLES].keys == (("companion", "instruction_quality"),), decls.get(PRINCIPLES)
    for rel in CLASS_REFS:
        assert decls[rel].cls == "edit" and decls[rel].sections and decls[rel].decision, decls.get(rel)
    declared_keys = {key for rel in (PRINCIPLES,) + CLASS_REFS + tuple(u[0] for u in SPLIT_UNITS)
                     for key in decls[rel].keys}
    assert declared_keys <= set(PLANTED_KEYS), declared_keys - set(PLANTED_KEYS)
    for rel, _, _ in SPLIT_UNITS:
        assert decls[rel].cls == "" and decls[rel].decision, decls.get(rel)


def test_each_declared_unit_fits_one_value():
    from _hook_parts import HOOK_TEXT_CAP
    for rel in (PRINCIPLES,) + CLASS_REFS + tuple(u[0] for u in SPLIT_UNITS):
        unit = _reach()._unit(REPO, _declared()[rel])
        assert len(unit.text) <= HOOK_TEXT_CAP, (rel, len(unit.text))


def test_the_units_one_read_delivers_together_fit_one_value():
    """Every file a declared `path:` glob matches delivers its units in one value, so their sizes sum under the cap. A
    unit past that value is not cut: `emit` records it pending, and `drain` delivers it late at the agent's next event
    when a whole value can hold it; only a unit wider than `HOOK_TEXT_CAP` is dropped and reaches no reader."""
    from pathlib import Path
    from _hook_parts import HOOK_TEXT_CAP
    import load_census
    reach, decls = _reach(), list(_declared().values())
    worst = (0, "")
    for rel in load_census._project_paths(Path(REPO)):
        held = [d for d in decls if reach._holds(d, "path", {rel})
                and (d.cls != "edit" or d is reach.class_reference(decls, rel))]
        total = sum(len(reach._unit(REPO, d).text) + len(reach.CONTEXT_SEP) for d in held)
        worst = max(worst, (total, rel))
    assert worst[0] <= HOOK_TEXT_CAP, worst


def test_each_split_unit_reaches_the_read_before_its_decision_and_not_a_read_elsewhere():
    for rel, precursors, elsewhere in SPLIT_UNITS:
        for precursor in precursors:
            tree = Tree()
            text = tree.read(precursor)
            assert _head(rel) in text, (rel, precursor)
            assert _head(rel) not in tree.read(precursor), ("once per window", rel, precursor)
        assert _head(rel) not in Tree().read(elsewhere), (rel, elsewhere)


def test_the_read_dispatcher_run_as_a_command_answers_what_the_in_process_call_answers():
    precursor = SPLIT_UNITS[0][1][0]
    assert Tree().read(precursor, spawned=True) == Tree().read(precursor)


def test_a_skill_call_injects_the_principles_unit_whole_and_records_it():
    tree = Tree()
    code, text, err = tree.run("skill_load_marker.py", tree.payload("Skill", {"skill": "instruction_quality"}))
    assert code == 0, err
    body = _body(PRINCIPLES)
    assert _head(PRINCIPLES) in text and body.splitlines()[0] in text and body.splitlines()[-1] in text, text[:300]
    tree.use()
    import _hook_state
    assert _hook_state.doc_in_context(tree.sid, PRINCIPLES, "", REPO)


def test_a_compaction_then_a_harness_edit_finds_the_companion_re_injected_and_logs_in_context():
    tree = Tree()
    tree.run("skill_load_marker.py", tree.payload("Skill", {"skill": "instruction_quality"}))
    start = {"hook_event_name": "SessionStart", "source": "compact", "session_id": tree.sid, "cwd": tree.root}
    code, text, err = tree.run("subagent_compaction_rail.py", start)
    assert code == 0 and _head(PRINCIPLES) in text, (text[:300], err)
    edit = tree.payload("Edit", {"file_path": tree.path(".claude/rules/harness_tooling.md"),
                                 "old_string": "RRS5-NOT-PRESENT", "new_string": "x"},
                        transcript_path=tree.transcript_after_compaction())
    code, text, err = tree.run("pre_edit_dispatch.py", edit)
    assert code == 0 and not text.startswith("DENY"), (text[:300], err)
    rows = [row for row in tree.log_rows() if row["family"] == "harness-edit"]
    assert len(rows) == 1 and rows[0]["units"] == [{"path": PRINCIPLES, "in_context": True, "keys": [["companion", "instruction_quality"]]}], rows


# --- the class references by path ----------------------------------------------------------------------------------

def test_a_read_of_a_hook_file_injects_hooks_md_once_per_window_and_again_after_a_compaction():
    tree = Tree()
    first = tree.read(".claude/hooks/reach_observer.py")
    assert _head(HOOKS_MD) in first and _body(HOOKS_MD).splitlines()[-1] in first, first[:300]
    assert _head(HOOKS_MD) not in tree.read(".claude/hooks/_reach.py"), "a window holds the unit once"
    tree.use()
    import _hook_state
    _hook_state.clear_compaction_keys(tree.sid)
    assert _head(HOOKS_MD) in tree.read(".claude/hooks/_reach.py"), "a compaction re-arms it"


def test_a_subagent_read_needs_its_own_class_delivery():
    tree = Tree()
    assert _head(HOOKS_MD) in tree.read(".claude/hooks/reach_observer.py")
    assert _head(HOOKS_MD) in tree.read(".claude/hooks/reach_observer.py", agent_id="agent-rrs5")


def test_each_class_reference_reaches_a_read_of_its_class_and_only_its_class():
    for rel, expected in OLD_BRANCHES:
        if not rel.startswith(".claude/") or not os.path.isfile(os.path.join(REPO, rel)):
            continue
        tree = Tree()
        text = tree.read(rel)
        injected = [ref for ref in CLASS_REFS if _head(ref) in text]
        if rel.endswith(".py"):
            assert injected == [HOOKS_MD], (rel, injected)
        else:
            assert injected == ([IQ_REF + expected] if expected else []), (rel, injected)


def test_a_governed_read_that_emits_its_class_unit_drops_the_notice_read_clause():
    tree = Tree()
    text = tree.read(".claude/commands/codify.md")
    notes = _notice(text)
    assert _head(SKILLS_AND_COMMANDS) in text and len(notes) == 1, text[:400]
    assert "skills_and_commands.md" not in notes[0] and "denies any edit" in notes[0], notes


def test_a_governed_read_whose_class_unit_is_already_held_keeps_the_read_clause():
    tree = Tree()
    tree.use()
    import _hook_state
    _hook_state.mark_doc_in_context(tree.sid, SKILLS_AND_COMMANDS, "", _hook_state.doc_digest(tree.path(SKILLS_AND_COMMANDS)))
    notes = _notice(tree.read(".claude/commands/codify.md"))
    assert len(notes) == 1 and "skills_and_commands.md" in notes[0], notes


def test_an_unmapped_governed_read_injects_no_class_unit_and_its_notice_names_all_four():
    tree = Tree()
    text = tree.read(".claude/rules/harness_tooling.md")
    assert not [ref for ref in CLASS_REFS if _head(ref) in text], text[:300]
    notes = _notice(text)
    assert len(notes) == 1 and all(name in notes[0] for name, _ in OLD_CLASSES), notes


def test_a_class_unit_that_does_not_fit_drops_whole_with_no_record_and_the_notice_keeps_its_clause():
    tree = Tree()
    tree.use()
    import post_read_dispatch
    import _hook_state
    from _hook_parts import HOOK_TEXT_CAP
    payload = tree.payload("Read", {"file_path": tree.path(".claude/commands/codify.md")})
    text, delivered, _fault = post_read_dispatch.read_reach(payload, HOOK_TEXT_CAP - 10)
    assert text == "" and delivered == (), (text[:200], delivered)
    assert not _hook_state.doc_in_context(tree.sid, SKILLS_AND_COMMANDS, "", REPO)
    notice = post_read_dispatch.harness_read_notice(payload, delivered)
    assert "skills_and_commands.md" in notice, notice


# --- the folded class map ------------------------------------------------------------------------------------------

def test_every_branch_of_the_old_class_map_maps_the_same():
    hook = _hook()
    for rel, expected in OLD_BRANCHES:
        assert hook.reference_for("C:/repo/" + rel) == expected, (rel, hook.reference_for("C:/repo/" + rel))
        assert hook.reference_for(REPO + "/" + rel) == expected, ("real checkout", rel)


def test_the_unmapped_deny_and_notice_name_every_class_file_with_its_range_and_decision_in_order():
    hook = _hook()
    unmapped = "C:/repo/.claude/rules/harness_tooling.md"
    decls = _declared()
    named = "; ".join("`%s` (%s) when %s" % (name, sections, decls[IQ_REF + name].decision)
                      for name, sections in OLD_CLASSES)
    old = "Read in full each `skills/instruction_quality/reference/` file your edit's content matches: " + named
    assert hook.read_class_files(unmapped) == old, hook.read_class_files(unmapped)
    assert old in hook.deny_text(unmapped) and old in hook.build_reminder(unmapped)
    assert ("read `skills/instruction_quality/reference/` (%s)" % ", ".join(n for n, _ in OLD_CLASSES)
            in hook.advance_notice(unmapped)), hook.advance_notice(unmapped)


def test_each_mapped_deny_names_its_file_and_section_range_and_embeds_the_unit_body():
    hook = _hook()
    for rel, expected in OLD_BRANCHES:
        if not expected:
            continue
        deny = hook.deny_text("C:/repo/" + rel)
        sections = dict(OLD_CLASSES)[expected]
        cited = "`skills/instruction_quality/reference/%s` (%s), included in full below" % (expected, sections)
        assert cited in deny, (rel, deny[:400])
        embed = deny.split("\n\n--- skills/instruction_quality/reference/%s ---\n" % expected, 1)[1]
        assert embed == _body(IQ_REF + expected), "the deny embeds the text the path unit delivers: " + rel
        assert "class: edit" not in deny, "the declaration is routing data"
        notice = hook.advance_notice("C:/repo/" + rel)
        assert "read `skills/instruction_quality/reference/%s`" % expected in notice, notice


def test_a_deny_embeds_no_class_reference_this_window_already_holds():
    import _hook_state
    hook = _hook()
    sid = "reach-iq-held-" + uuid.uuid4().hex[:8]
    rel = ".claude/commands/codify.md"
    _hook_state.claim_docs(sid, "", [(SKILLS_AND_COMMANDS, _hook_state.doc_digest(os.path.join(REPO,
                                                                                               SKILLS_AND_COMMANDS)))])
    deny = hook.deny_text("C:/repo/" + rel, sid)
    assert "DENIED" in deny and "instruction_quality" in deny, deny[:300]
    assert "skills/instruction_quality/reference/skills_and_commands.md` (§7-§11)" in deny, deny[:400]
    assert "\n\n--- " not in deny, "the window holds the reference, so the deny carries no second copy"
    assert "\n\n--- " in hook.deny_text("C:/repo/" + rel, sid, "other-agent"), "another agent holds no copy"


def test_the_deny_still_denies_and_names_the_reference_directory_when_the_declarations_fault():
    hook, reach = _hook(), _reach()
    real = reach.declared

    def broken(root):
        raise RuntimeError("planted")
    reach.declared = broken
    try:
        assert hook.reference_for("C:/repo/.claude/commands/codify.md") is None
        deny = hook.deny_text("C:/repo/.claude/commands/codify.md")
        assert "DENIED" in deny and "skills/instruction_quality/reference/" in deny, deny[:300]
    finally:
        reach.declared = real


def _checkout(prefix, declare):
    """A planted checkout holding an `instruction_quality` copy; `declare` gives its skills_and_commands.md a class
    declaration whose section range differs from the session project's."""
    other = tempfile.mkdtemp(prefix=prefix).replace("\\", "/")
    iq = os.path.join(other, ".claude", "skills", "instruction_quality")
    os.makedirs(os.path.join(iq, "reference"))
    os.makedirs(os.path.join(other, ".claude", "commands"))
    with open(os.path.join(iq, "SKILL.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Other checkout skill\n")
    head = ("---\ndecision: it changes a command here\nclass: edit\nsections: §70\nreach:\n"
            "  - path: .claude/commands/**/*.md\n---\n" if declare else "")
    with open(os.path.join(iq, "reference", "skills_and_commands.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(head + "OTHER-CHECKOUT BODY\n")
    target = os.path.join(other, ".claude", "commands", "own.md").replace("\\", "/")
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Own\n")
    return other, target


def test_a_foreign_checkout_maps_by_its_own_declarations_and_one_with_none_by_this_checkouts():
    hook = _hook()
    other, target = _checkout("reach_iq_declares_", True)
    deny = hook.deny_text(target)
    assert other + "/.claude/skills/instruction_quality/reference/skills_and_commands.md` (§70)" in deny, deny[:400]
    assert deny.endswith("OTHER-CHECKOUT BODY") and "class: edit" not in deny, deny[-200:]
    assert "when it changes a command here" in hook.read_class_files(other + "/.claude/rules/x.md")
    bare, target = _checkout("reach_iq_bare_", False)
    deny = hook.deny_text(target)
    assert bare + "/.claude/skills/instruction_quality/reference/skills_and_commands.md` (§7-§11)" in deny, deny[:400]
    assert deny.endswith("OTHER-CHECKOUT BODY"), deny[-200:]
    os.makedirs(os.path.join(bare, ".claude", "workflows"))
    deny = hook.deny_text(bare + "/.claude/workflows/w.md")   # this checkout holds no orchestration.md
    assert "DENIED" in deny and "orchestration.md` (§12), then" in deny and "included in full" not in deny, deny[:400]


def test_the_most_specific_glob_wins_and_a_tie_is_unmapped():
    plant = Plant()
    wide = ".claude/skills/instruction_quality/reference/wide.md"
    narrow = ".claude/skills/instruction_quality/reference/narrow.md"
    plain = ".claude/skills/instruction_quality/reference/plain.md"

    def klass(decision, glob):
        return ("---\ndecision: %s\nclass: edit\nsections: §1\nreach:\n  - path: %s\n---\n\n# %s\n\nbody\n"
                % (decision, glob, decision))
    plant.write(wide, klass("wide", ".claude/skills/**/*.md"))
    plant.write(narrow, klass("narrow", ".claude/skills/orchestration/**/*.md"))
    plant.write(plain, reference("not a class", [("path", ".claude/skills/**/*.md")], "Plain", "body"))
    plant.use()
    reach = _reach()
    decls = reach.declared(plant.root)
    assert reach.class_reference(decls, ".claude/skills/orchestration/x.md").path == narrow
    assert reach.class_reference(decls, ".claude/skills/testing/SKILL.md").path == wide
    assert reach.class_reference(decls, ".claude/rules/x.md") is None
    units = [u.path for u in reach.units_for(plant.root, "path", ".claude/skills/orchestration/x.md", plant.sid, "")]
    assert units == [narrow, plain], "the class unit is the most specific one; a non-class path unit still rides"
    plant.write(".claude/skills/instruction_quality/reference/tie.md", klass("tie", ".claude/skills/orchestration/*.md"))
    decls = reach.declared(plant.root)
    assert reach.class_reference(decls, ".claude/skills/orchestration/x.md") is None, "a tie is unmapped"
    units = [u.path for u in reach.units_for(plant.root, "path", ".claude/skills/orchestration/x.md", plant.sid, "")]
    assert units == [plain], units


def test_the_deny_embed_strips_a_declaration_exactly_as_the_injected_unit_does():
    plant = Plant()
    plant.use()
    iq = ".claude/skills/instruction_quality/reference/"
    declaration = "decision: d\nreach:\n  - companion: instruction_quality\n"
    plant.write(iq + "trail.md", "---  \n" + declaration + "---  \n\nBODY-TRAIL\n")
    plant.write(iq + "crlf.md", "---\r\n" + declaration.replace("\n", "\r\n") + "---\r\n\r\nBODY-CRLF\r\n")
    plant.write(iq + "bare.md", "---\n" + declaration + "---")
    hook, reach = _hook(), _reach()
    file_path = plant.path(".claude/rules/planted_rule.md")
    by_path = {decl.path: decl for decl in reach.declared(plant.root)}
    for name in ("trail.md", "crlf.md", "bare.md"):
        unit = reach._unit(plant.root, by_path[iq + name])
        embed = hook.reference_text(name, file_path)
        assert embed == unit.text.split("\n\n", 1)[1].strip(), (name, embed)
        assert "decision:" not in embed, name


def test_a_case_that_calls_the_units_in_process_writes_no_hook_state_outside_its_plant():
    import _hook_state
    assert _hook_state.state_dir() != _hook_state._DEFAULT_STATE_DIR, "the ambient state directory is planted"
    _declared()
    assert os.path.exists(os.path.join(_hook_state.state_dir(), _reach().CACHE_NAME)), "the cache landed in the plant"


def main():
    names = [name for name in globals() if name.startswith("test_")]
    failed = []
    saved = dict(os.environ)
    for name in names:
        try:
            globals()[name]()
            print("ok   ", name)
        except Exception as exc:  # noqa: BLE001 - report every case
            import traceback
            traceback.print_exc()
            print("FAIL ", name, "-", type(exc).__name__, exc)
            failed.append(name)
        finally:
            os.environ.clear()
            os.environ.update(saved)
    if failed:
        print("\n%d FAILED" % len(failed))
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
