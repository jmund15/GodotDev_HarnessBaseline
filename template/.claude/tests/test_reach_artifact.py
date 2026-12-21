"""Proof for the `artifact:` key kind of reference reach: `_reach_artifact.fields` reads a dispatch artifact's parse (never
a spelling), `task_brief_facts.py` injects the units those fields declare, and `launch_artifacts` reads the files a launch
names.

One table, `CASES`, holds a planted artifact, a clean one and a second planted shape for each field the design names
(`reference-reach-2026-11-29.md` §8.1); `PLANTED_KEYS` is derived from it, so the census cannot see a key the proofs do
not plant. Every artifact is parsed by the launch path's own readers (`sidecar_fanout.parse_jobs`,
`dispatch_result.task_block`, `tool_profiles`, `_wide_runs.classify`); a field never comes from words in prose.

    python3 .claude/tests/test_reach_artifact.py
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _reach_plant import HOOKS, TOOLS, Plant, reference  # noqa: E402

SCRATCH = ".claude/scratch/x/"
BASE = {"label": "a", "kind": "scout"}
WIDE_BRIEF = "# Brief\n\nRun the whole battery:\n\n```bash\npython3 .claude/scripts/harness_tests.py --close\n```\n"
WIDE_RUN = "python3 .claude/scripts/harness_tests.py --close"
NARROW_RUN = "python3 .claude/tests/test_x.py"
TASK_BRIEF = '# Brief\n\n```task\n{"check": ["python3 x.py"]%s}\n```\n'
LONG_REASON = "a same-task comparison of two rows, pinned on purpose"


def jobs(*rows, **top):
    """A jobs file's text: `rows` are job fields laid over BASE; `top` are keys of the object around the list."""
    listed = [dict(BASE, **row) for row in rows]
    return json.dumps(dict(top, jobs=listed) if top else listed)


# field: (artifact path, planted text, clean text, a second planted text, files planted beside it)
CASES = {
    "rows": (SCRATCH + "jobs.json", jobs({"rows": {"m1": "high"}}), jobs({}), jobs({"alias": "m1", "effort": "high"}), {}),
    "slice-rows": (SCRATCH + "jobs.json", jobs({"rows": {"m1": "high"}}), jobs({"kind": "reviewer", "rows": {"m1": "high"}}),
                   jobs({"alias": "m1"}), {}),
    "brief": (SCRATCH + "b.md", TASK_BRIEF % "", "# Brief\n\nNo fence here.\n", TASK_BRIEF % ', "note": "second"', {}),
    "plan": (SCRATCH + "jobs.json", jobs({"plan": "claude"}), jobs({}), jobs({"plan": "codex"}), {}),
    "workdir": (SCRATCH + "jobs.json", jobs({"workdir": "../other"}), jobs({"workdir": "."}),
                jobs({"workdir": ".claude/worktrees/w1"}), {}),
    "owner-pin": (SCRATCH + "jobs.json", jobs({"pick": "owner"}), jobs({"pick": "slice"}),
                  jobs({"pick": "owner", "alias": "m2"}), {}),
    "hand-effort": (SCRATCH + "jobs.json", jobs({"pick": "owner", "effort": "high"}), jobs({"pick": "slice", "effort": "high"}),
                    jobs({}, checker={"model": "m1"}), {}),
    "measurement": (SCRATCH + "args.json", jobs({}, measurement=LONG_REASON), jobs({}, measurement="x"),
                    jobs({}, measurement=LONG_REASON + " (second)"), {}),
    "long-context": (SCRATCH + "jobs.json", jobs({"longContext": True}), jobs({"longContext": False}),
                     jobs({"longContext": True, "alias": "m1"}), {}),
    "writer-kind": (SCRATCH + "b.md", TASK_BRIEF % ', "writeSet": ["x.py"]', TASK_BRIEF % "",
                    TASK_BRIEF % ', "writeSet": ["y.py"]', {}),
    "review": (SCRATCH + "spec.json", json.dumps({"mode": "plan-check", "seats": [{"key": "a"}]}),
               json.dumps({"mode": "plan-check"}), jobs({"kind": "reviewer"}), {}),
    # Declared `runs` decide; a brief's prose never does, so `b` in the clean shape names the wide runner in prose.
    "runtime-concurrent": (SCRATCH + "jobs.json",
                           jobs({"label": "a", "runs": [WIDE_RUN]}, {"label": "b", "runs": [WIDE_RUN]}),
                           jobs({"label": "a", "runs": [WIDE_RUN]},
                                {"label": "b", "runs": [NARROW_RUN], "promptFile": SCRATCH + "w1.md"}),
                           jobs({"label": "c", "runs": [WIDE_RUN]}, {"label": "d", "runs": [WIDE_RUN]}),
                           {SCRATCH + "w1.md": WIDE_BRIEF}),
    "workflow-script": (".claude/workflows/probe.js", "export default async function run() {}\n",
                        "export default async function run() {}\n", "// second script\n", {}),
}
# A field's second planted shape keeps the file name of its first, except where the shape lives in another kind of file.
SECOND_PATH = {"review": SCRATCH + "jobs.json", "workflow-script": ".claude/workflows/second.js"}
CLEAN_PATH = {"workflow-script": SCRATCH + "tool.js"}
# `lean` is no field of a file: `task_brief_facts` adds it to a write that carries `rows` while the owner's lean condition
# holds (`test_the_lean_unit_rides_a_rows_write_only_while_the_owners_lean_condition_holds`).
PLANTED_KEYS = tuple(("artifact", field) for field in CASES) + (("artifact", "lean"),)

ADAPTATION = {"gate_cadence": {"slice": [], "merge": [], "close": [], "wide": [
    {"runner": r"(?i)(?:python3?\s+)?(?:\S*/)?harness_tests\.py\b", "exempt": [], "narrow": None}]}}


def _modules():
    import _reach
    import _reach_artifact
    import task_brief_facts
    return _reach, _reach_artifact, task_brief_facts


def _planted_tree():
    plant = Plant()
    plant.write(".claude/skills/project_subsystems/adaptation.json", json.dumps(ADAPTATION))
    for field in CASES:
        plant.write(".claude/skills/orchestration/reference/f_%s.md" % field,
                    reference("Decision of %s" % field, [("artifact", field)], field, "UNIT-ARTIFACT-" + field.upper()))
    plant.write(".claude/skills/orchestration/reference/other.md",
                reference("Not artifact", [("companion", "orchestration")], "Other", "UNIT-COMPANION-ONLY"))
    plant.use()
    return plant


def _put(plant, rel, text, beside=None):
    for name, body in (beside or {}).items():
        plant.write(name, body)
    return plant.write(rel, text).replace("\\", "/")


def _fields(plant, rel, text, beside=None):
    _, artifact, _ = _modules()
    path = _put(plant, rel, text, beside)
    return artifact.fields(path, text)


def _write(plant, path, sid=None, merged_size=0, tool="Write"):
    _, _, brief_facts = _modules()
    return brief_facts.process({"tool_name": tool, "session_id": sid or plant.sid, "cwd": plant.root,
                                "tool_input": {"file_path": path, "content": "x"}}, merged_size)


def _context(result):
    return (result or {}).get("context") or ""


def test_every_field_is_derived_from_its_planted_artifact_and_never_from_a_clean_one():
    plant = _planted_tree()
    for field, (path, planted, clean, second, beside) in CASES.items():
        assert field in _fields(plant, path, planted, beside), ("planted", field)
        assert field not in _fields(plant, CLEAN_PATH.get(field, path), clean, beside), ("clean", field)
        assert field in _fields(plant, SECOND_PATH.get(field, path), second, beside), ("second shape", field)


def test_a_job_whose_kind_is_no_name_is_still_read_for_its_other_fields():
    plant = _planted_tree()
    for kind in (["reviewer"], {"k": 1}):
        assert "rows" in _fields(plant, SCRATCH + "jobs.json", jobs({"kind": kind, "rows": {"m1": "high"}}), {}), kind


def test_a_planted_artifact_draws_exactly_the_units_its_fields_declare():
    plant = _planted_tree()
    for field, (path, planted, _clean, _second, beside) in CASES.items():
        sid = "s-" + field
        written = _put(plant, path, planted, beside)
        text = _context(_write(plant, written, sid=sid))
        assert "UNIT-ARTIFACT-" + field.upper() in text, field
        assert "UNIT-COMPANION-ONLY" not in text, field
        carried = _fields(plant, path, planted, beside)
        for other in set(CASES) - carried:
            assert "UNIT-ARTIFACT-" + other.upper() not in text, (field, "drew the unit of a field it does not carry", other)


def test_a_clean_artifact_draws_no_unit_and_a_repeat_draws_none_again():
    plant = _planted_tree()
    path, planted, clean, _second, beside = CASES["plan"]
    assert "UNIT-ARTIFACT-" not in _context(_write(plant, _put(plant, path, clean, beside)))
    written = _put(plant, path, planted, beside)
    assert "UNIT-ARTIFACT-PLAN" in _context(_write(plant, written, sid="once"))
    assert "UNIT-ARTIFACT-PLAN" not in _context(_write(plant, written, sid="once")), "the window holds its delivery record"


def test_a_jobs_file_carries_the_brief_field_only_for_a_work_job_whose_brief_its_own_write_could_not_mark():
    """A fenced brief carried `brief` at its own write, and a writing job's `writeSet` is its brief's, so a jobs file
    naming one carries neither field. A brief with no `task` fence carried nothing at its write, so the jobs write that
    names it for a work job is the last moment before launch; a review seat's brief is its panel's."""
    plant = _planted_tree()
    _put(plant, SCRATCH + "fenced.md", TASK_BRIEF % "")
    _put(plant, SCRATCH + "bare.md", "# Brief\n\nNo fence here.\n")
    fenced = jobs({"promptFile": SCRATCH + "fenced.md", "kind": "author"})
    assert _fields(plant, SCRATCH + "jobs.json", fenced) == set()
    assert "UNIT-ARTIFACT" not in _context(_write(plant, _put(plant, SCRATCH + "jobs.json", fenced)))
    bare = jobs({"promptFile": SCRATCH + "bare.md", "kind": "author"})
    assert _fields(plant, SCRATCH + "bare_jobs.json", bare) == {"brief"}
    assert "UNIT-ARTIFACT-BRIEF" in _context(_write(plant, _put(plant, SCRATCH + "bare_jobs.json", bare), sid="bare"))
    seat = jobs({"promptFile": SCRATCH + "bare.md", "kind": "reviewer"})
    assert "brief" not in _fields(plant, SCRATCH + "seat_jobs.json", seat), "a review seat's brief is its panel's"
    absent = jobs({"promptFile": SCRATCH + "absent.md", "kind": "author"})
    assert _fields(plant, SCRATCH + "absent_jobs.json", absent) == set(), "a brief not on disk carries nothing to judge"


def test_the_lean_unit_rides_a_rows_write_only_while_the_owners_lean_condition_holds():
    plant = _planted_tree()
    plant.write(".claude/skills/orchestration/reference/f_lean.md",
                reference("Decision of lean", [("artifact", "lean")], "lean", "UNIT-ARTIFACT-LEAN"))
    _, artifact, _ = _modules()
    written = _put(plant, SCRATCH + "jobs.json", jobs({"rows": {"m1": "high"}}))
    assert artifact.session_is_lean(plant.sid) is False, "a fresh session is normal"
    assert "UNIT-ARTIFACT-LEAN" not in _context(_write(plant, written, sid="normal"))
    plain = _put(plant, SCRATCH + "plain.json", jobs({}))
    real, artifact.session_is_lean = artifact.session_is_lean, lambda session_id: True
    try:
        text = _context(_write(plant, plain, sid="lean-no-rows"))
        assert "UNIT-ARTIFACT-LEAN" not in text, "lean state alone is no rows write"
        text = _context(_write(plant, written, sid="lean"))
        assert "UNIT-ARTIFACT-LEAN" in text and "UNIT-ARTIFACT-ROWS" in text, text
    finally:
        artifact.session_is_lean = real


def test_lean_is_added_to_the_fields_of_a_rows_write_by_one_owner_and_never_read_from_a_file():
    _, artifact, _ = _modules()
    assert artifact.due_fields({"rows", "plan"}, True) == {"rows", "plan", "lean"}
    assert artifact.due_fields({"rows", "plan"}, False) == {"rows", "plan"}, "normal state adds nothing"
    assert artifact.due_fields({"plan"}, True) == {"plan"}, "lean without rows adds nothing"
    assert artifact.due_fields(set(), True) == set()
    plant = _planted_tree()
    path, planted, _clean, _second, beside = CASES["rows"]
    assert "lean" not in _fields(plant, path, planted, beside), "a file never carries lean"


def test_fields_read_names_the_files_a_jobs_file_is_judged_on_and_nothing_for_any_other_file():
    _, artifact, _ = _modules()
    import tool_profiles
    plant = _planted_tree()
    named = _put(plant, SCRATCH + "named.json", jobs({"promptFile": SCRATCH + "b.md", "kind": "author"}))
    text = open(named, encoding="utf-8").read()
    table = os.path.normcase(os.path.abspath(tool_profiles.TABLE_PATH))
    got = [os.path.normcase(os.path.abspath(p)) for p in artifact.fields_read(named, text)[1]]
    assert table in got, got
    assert [os.path.basename(p) for p in got if p != table] == ["b.md"], got
    assert artifact.fields_read(named, "{not json")[1] == []
    listed = artifact.fields_read(named, jobs({"kind": "author"}))[1]
    assert [os.path.normcase(os.path.abspath(p)) for p in listed] == [table], \
        "a job naming no brief names only the kinds table it read"
    brief = _put(plant, SCRATCH + "brief.md", "# Brief\n")
    assert artifact.fields_read(brief, "# Brief\n")[1] == [], "a brief is no jobs file"
    assert artifact.fields_read(named, text)[0] == artifact.fields(named, text)


def test_fields_read_names_the_scripts_a_brief_orders_to_the_scan_depth():
    _, artifact, _ = _modules()
    plant = _planted_tree()
    inner = _put(plant, "scripts/inner.sh", "echo nothing\n")
    outer = _put(plant, "scripts/outer.sh", "bash scripts/inner.sh\n")
    _put(plant, SCRATCH + "wb.md", "# Brief\n\n```task\n{\"check\": [\"bash scripts/outer.sh\"]}\n```\n")
    named = _put(plant, SCRATCH + "wrap.json", jobs({"promptFile": SCRATCH + "wb.md", "kind": "author"}))
    got = {os.path.normpath(p) for p in artifact.fields_read(named, open(named, encoding="utf-8").read())[1]}
    assert {os.path.normpath(outer), os.path.normpath(inner)} <= got, got


def test_each_moved_orchestration_reference_declares_a_key_a_proof_plants_and_dispatch_rows_stays_on_every_rows_write():
    """The decision, not the placement: a moved reference reaches its reader only through the keys it declares, so each
    declares at least one, of a kind the hooks serve, that some `test_reach_*.py` proof plants (the census's `unplanted`
    rule, on the declarations the real tree carries). Which field a reference sits on is its author's to move."""
    import _reach
    sys.path.insert(0, TOOLS)
    import load_census
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    declared = {os.path.basename(d.path): set(d.keys) for d in _reach.declared(root)
                if d.path.startswith(".claude/skills/orchestration/reference/")}
    errors = []
    planted = load_census.planted_keys(pathlib.Path(root) / ".claude", errors)
    assert not errors, errors
    for name in ("later_rounds.md", "spend_lean.md", "slice_pins.md", "drive_dispatch.md", "dispatch_rows.md"):
        keys = declared.get(name)
        assert keys, name + " declares no key, so no hook delivers it"
        assert all(kind in _reach.KINDS for kind, _ in keys), (name, keys)
        assert keys <= planted, (name, sorted(keys - planted))
    assert ("artifact", "rows") in declared["dispatch_rows.md"], "the rows decision itself stays on every rows write"


def test_the_compaction_event_the_rail_serves_has_a_reference_that_declares_it():
    """`subagent_compaction_rail` asks `units_for` for `event: compact-with-record` at every parent compaction while a
    task record is active; a kind nothing declares would cost that scan and deliver nothing."""
    import _reach
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    declaring = [d.path for d in _reach.declared(root) if ("event", "compact-with-record") in d.keys]
    assert declaring, "no reference declares the compaction event the rail builds"


def test_a_python_script_that_quotes_the_task_fence_draws_nothing():
    plant = _planted_tree()
    script = "SAMPLE = '''\n```task\n{\"check\": [\"python3 x.py\"], \"writeSet\": [\"x.py\"]}\n```\n'''\nprint(SAMPLE)\n"
    path = _put(plant, SCRATCH + "tool.py", script)
    _, artifact, _ = _modules()
    assert artifact.fields(path, script) == set()
    assert _write(plant, path) is None, "no unit, no malformed line and no dispatch-prep notice"


def test_a_jobs_file_with_no_fence_triggers():
    plant = _planted_tree()
    path = _put(plant, SCRATCH + "jobs.json", jobs({"alias": "m1"}))
    text = _context(_write(plant, path))
    assert "UNIT-ARTIFACT-ROWS" in text and "[dispatch-prep]" in text, text


def test_a_brief_with_a_task_fence_is_a_brief_and_a_malformed_one_still_gets_its_line():
    plant = _planted_tree()
    good = _put(plant, SCRATCH + "b.md", TASK_BRIEF % "")
    assert "UNIT-ARTIFACT-BRIEF" in _context(_write(plant, good))
    bad = _put(plant, SCRATCH + "bad.md", '# Brief\n\n```task\n{"check": []}\n```\n')
    text = _context(_write(plant, bad, sid="bad"))
    assert "[task-brief-facts]" in text and "empty check" in text and "UNIT-ARTIFACT-BRIEF" in text, text


def test_no_artifact_no_output():
    plant = _planted_tree()
    assert _write(plant, _put(plant, SCRATCH + "notes.md", "# Notes\n\nNothing dispatched.\n")) is None
    assert _write(plant, _put(plant, SCRATCH + "data.json", json.dumps({"hello": "world"}))) is None
    assert _write(plant, _put(plant, "notes.md", TASK_BRIEF % "")) is None, "a brief outside the scratch folder"
    assert _write(plant, os.path.join(plant.root, SCRATCH, "gone.json")) is None


def test_a_unit_over_what_the_cap_leaves_drops_whole_and_writes_no_record():
    plant = _planted_tree()
    _, _, brief_facts = _modules()
    from _hook_parts import HOOK_TEXT_CAP
    import _hook_state
    path, planted, _clean, _second, beside = CASES["plan"]
    written = _put(plant, path, planted, beside)
    result = _write(plant, written, sid="tight", merged_size=HOOK_TEXT_CAP - 20)
    assert "UNIT-ARTIFACT-PLAN" not in _context(result)
    assert not _hook_state.doc_in_context("tight", ".claude/skills/orchestration/reference/f_plan.md", "", plant.root)
    assert "UNIT-ARTIFACT-PLAN" in _context(_write(plant, written, sid="tight")), "a dropped unit is delivered later"


def test_launch_artifacts_reads_the_files_a_launch_names_though_they_were_written_in_an_earlier_window():
    plant = _planted_tree()
    _, artifact, _ = _modules()
    jobs_text = jobs({"alias": "m1", "plan": "claude", "promptFile": SCRATCH + "b.md"})
    jobs_path = _put(plant, SCRATCH + "jobs.json", jobs_text)
    _put(plant, SCRATCH + "args.json", json.dumps({"jobs": [dict(BASE, plan="codex")]}))
    script = _put(plant, ".claude/workflows/probe.js", "// probe\n")
    brief = _put(plant, SCRATCH + "b.md", TASK_BRIEF % "")

    def pairs(tool, tool_input):
        return dict(artifact.launch_artifacts(plant.payload(tool, tool_input)))

    fanout = pairs("Bash", {"command": "python3 .claude/tools/sidecar_fanout.py %s --detach" % (SCRATCH + "jobs.json")})
    assert fanout == {jobs_path: jobs_text}, fanout
    workflow = pairs("Workflow", {"scriptPath": script, "args": {"jobsFile": SCRATCH + "jobs.json"}})
    assert workflow == {script.replace("\\", "/"): "// probe\n", jobs_path: jobs_text}, workflow
    argsfile = pairs("Workflow", {"script": "x", "args": {"argsFile": SCRATCH + "args.json"}})
    assert list(argsfile) == [], "argsFile is retired: its path names no launch artifact"
    direct = pairs("Bash", {"command": "bash .claude/tools/claude_sidecar.sh -m m1 -l a -f %sb.md" % SCRATCH})
    assert direct == {brief: TASK_BRIEF % ""}, direct
    union = set().union(*(artifact.fields(path, text) for path, text in fanout.items()))
    assert {"rows", "plan"} <= union and "brief" not in union, union


def test_launch_artifacts_names_nothing_for_a_call_that_launches_nothing():
    plant = _planted_tree()
    _, artifact, _ = _modules()
    for tool, tool_input in (("Bash", {"command": "ls %s" % SCRATCH}), ("Bash", {"command": "echo sidecar_fanout.py x.json"}),
                             ("Workflow", {"script": "x", "args": {}}), ("Read", {"file_path": "x"}),
                             ("Bash", {"command": "python3 .claude/tools/sidecar_fanout.py %sgone.json" % SCRATCH})):
        assert artifact.launch_artifacts(plant.payload(tool, tool_input)) == [], (tool, tool_input)


def test_the_post_edit_dispatcher_delivers_a_unit_whole_through_the_real_entry():
    plant = _planted_tree()
    path = _put(plant, SCRATCH + "jobs.json", jobs({"plan": "claude"}))
    code, out, err = plant.run_hook("post_edit_dispatch.py", plant.payload("Write", {"file_path": path, "content": "x"}))
    assert code == 0, err
    assert out.get("hookEventName") == "PostToolUse" and "UNIT-ARTIFACT-PLAN" in out.get("additionalContext", ""), (out, err)


def _bash(plant, command, sid=None, cwd=None, merged_size=0):
    _, _, brief_facts = _modules()
    return brief_facts.process({"tool_name": "Bash", "session_id": sid or plant.sid, "cwd": cwd or plant.root,
                                "tool_input": {"command": command}}, merged_size)


def _heredoc(target, text):
    return "cat > %s <<'EOF'\n%s\nEOF" % (target, text)


def test_a_bash_heredoc_that_writes_a_jobs_file_draws_its_unit():
    plant = _planted_tree()
    text = jobs({"rows": {"m1": "high"}})
    _put(plant, SCRATCH + "jobs.json", text)
    got = _context(_bash(plant, _heredoc(SCRATCH + "jobs.json", text)))
    assert "UNIT-ARTIFACT-ROWS" in got and "UNIT-COMPANION-ONLY" not in got, got


def test_every_shell_write_form_the_floor_reads_draws_the_unit():
    plant = _planted_tree()
    text = jobs({"plan": "claude"})
    path = _put(plant, SCRATCH + "jobs.json", text)
    forms = {
        "absolute redirect": _heredoc(path, text),
        "tee after cd": "cd %s && tee jobs.json <<'EOF' >/dev/null\n%s\nEOF" % (SCRATCH, text),
        "a variable that holds the path": "f=%sjobs.json; cat > \"$f\" <<'EOF'\n%s\nEOF" % (SCRATCH, text),
        "an inline python writer": "python3 - <<'PY'\nopen('%sjobs.json', 'w').write('x')\nPY" % SCRATCH,
    }
    for form, command in forms.items():
        got = _context(_bash(plant, command, sid="form-" + form.replace(" ", "-")))
        assert "UNIT-ARTIFACT-PLAN" in got, (form, got)


def test_a_bash_write_of_a_non_artifact_draws_nothing():
    plant = _planted_tree()
    _put(plant, SCRATCH + "data.json", json.dumps({"hello": "world"}))
    _put(plant, "notes.json", jobs({"rows": {"m1": "high"}}))
    assert _bash(plant, _heredoc(SCRATCH + "data.json", "{}")) is None
    assert _bash(plant, _heredoc("notes.json", "{}")) is None, "a jobs file outside the scratch folder"
    assert _bash(plant, _heredoc(SCRATCH + "gone.json", "{}")) is None, "a write that left no file"


def test_a_second_bash_write_in_the_window_draws_nothing():
    plant = _planted_tree()
    text = jobs({"rows": {"m1": "high"}})
    _put(plant, SCRATCH + "jobs.json", text)
    assert "UNIT-ARTIFACT-ROWS" in _context(_bash(plant, _heredoc(SCRATCH + "jobs.json", text), sid="twice"))
    assert "UNIT-ARTIFACT-ROWS" not in _context(_bash(plant, _heredoc(SCRATCH + "jobs.json", text), sid="twice"))


def test_a_bash_command_that_only_reads_a_jobs_file_draws_nothing():
    plant = _planted_tree()
    _put(plant, SCRATCH + "jobs.json", jobs({"rows": {"m1": "high"}}))
    for command in ("cat %sjobs.json" % SCRATCH, "grep rows %sjobs.json > /dev/null" % SCRATCH,
                    "echo '> %sjobs.json'" % SCRATCH):
        assert _bash(plant, command) is None, command


def test_a_bash_unit_over_what_the_cap_leaves_drops_whole_and_writes_no_record():
    plant = _planted_tree()
    from _hook_parts import HOOK_TEXT_CAP
    import _hook_state
    text = jobs({"plan": "claude"})
    _put(plant, SCRATCH + "jobs.json", text)
    command = _heredoc(SCRATCH + "jobs.json", text)
    assert "UNIT-ARTIFACT-PLAN" not in _context(_bash(plant, command, sid="btight", merged_size=HOOK_TEXT_CAP - 20))
    assert not _hook_state.doc_in_context("btight", ".claude/skills/orchestration/reference/f_plan.md", "", plant.root)
    assert "UNIT-ARTIFACT-PLAN" in _context(_bash(plant, command, sid="btight"))


def test_the_post_edit_dispatcher_delivers_a_bash_written_unit_through_the_real_entry():
    plant = _planted_tree()
    text = jobs({"rows": {"m1": "high"}})
    _put(plant, SCRATCH + "jobs.json", text)
    code, out, err = plant.run_hook("post_edit_dispatch.py",
                                    plant.payload("Bash", {"command": _heredoc(SCRATCH + "jobs.json", text)}))
    assert code == 0, err
    assert out.get("hookEventName") == "PostToolUse" and "UNIT-ARTIFACT-ROWS" in out.get("additionalContext", ""), (out, err)


def _launched(plant, tool, tool_input, sid):
    _, _, brief_facts = _modules()
    return brief_facts.process(plant.payload(tool, tool_input, session_id=sid), 0)


def test_a_launch_delivers_the_units_of_an_artifact_no_write_of_its_window_delivered():
    plant = _planted_tree()
    _put(plant, SCRATCH + "jobs.json", jobs({"rows": {"m1": "high"}}))
    script = _put(plant, ".claude/workflows/probe.js", "// probe\n")
    fanout = {"command": "python3 .claude/tools/sidecar_fanout.py %sjobs.json --detach" % SCRATCH}
    got = _context(_launched(plant, "Bash", fanout, "late"))
    assert "UNIT-ARTIFACT-ROWS" in got and "[dispatch-prep]" not in got, got
    assert _launched(plant, "Bash", fanout, "late") is None, "a second launch in the window draws nothing"
    workflow = _context(_launched(plant, "Workflow", {"scriptPath": script, "args": {}}, "wf"))
    assert "UNIT-ARTIFACT-WORKFLOW-SCRIPT" in workflow, workflow


def test_a_launch_whose_artifact_a_write_already_delivered_draws_nothing():
    plant = _planted_tree()
    text = jobs({"rows": {"m1": "high"}})
    _put(plant, SCRATCH + "jobs.json", text)
    assert "UNIT-ARTIFACT-ROWS" in _context(_bash(plant, _heredoc(SCRATCH + "jobs.json", text), sid="early"))
    fanout = {"command": "python3 .claude/tools/sidecar_fanout.py %sjobs.json --detach" % SCRATCH}
    assert _launched(plant, "Bash", fanout, "early") is None


def test_a_launch_naming_no_artifact_draws_nothing():
    plant = _planted_tree()
    _put(plant, SCRATCH + "plain.json", jobs({}))
    for tool, tool_input in (("Bash", {"command": "python3 .claude/tools/sidecar_fanout.py %splain.json" % SCRATCH}),
                             ("Workflow", {"script": "x", "args": {}}),
                             ("Bash", {"command": "echo sidecar_fanout.py %sjobs.json" % SCRATCH})):
        assert _launched(plant, tool, tool_input, "none") is None, (tool, tool_input)


def test_the_dispatcher_hands_its_member_the_size_of_what_it_already_holds():
    plant = _planted_tree()
    import _hook_state
    import post_edit_dispatch
    from _hook_parts import HOOK_TEXT_CAP, merged_size
    path = _put(plant, SCRATCH + "jobs.json", jobs({"plan": "claude"}))
    unit = ".claude/skills/orchestration/reference/f_plan.md"

    def run(pad_chars, sid):
        pad = ("pad", lambda payload: {"context": "P" * pad_chars})
        payload = {"tool_name": "Write", "session_id": sid, "cwd": plant.root,
                   "tool_input": {"file_path": path, "content": "x"}}
        _code, out, _err = post_edit_dispatch.dispatch(payload, chain=(pad, ("task_brief_facts", "emitter")))
        return out

    tight = run(HOOK_TEXT_CAP - merged_size(["x"]) - 40, "tight")
    assert "UNIT-ARTIFACT-PLAN" not in tight, "the unit does not fit behind the padding"
    assert not _hook_state.doc_in_context("tight", unit, "", plant.root), "a dropped unit leaves no record"
    roomy = run(10, "roomy")
    assert "UNIT-ARTIFACT-PLAN" in roomy and _hook_state.doc_in_context("roomy", unit, "", plant.root)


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


def test_a_launch_names_its_jobs_file_after_the_dispatcher_expands_it():
    """The Workflow dispatcher replaces `args.jobsFile` with the file's contents before the launch's readers run, so
    the expansion keeps the path as a hook-injected key and the launch still names its file: its `artifact:` fields
    fire at the launch. A launch whose args were inline names no file."""
    plant = _planted_tree()
    _, artifact, _ = _modules()
    import _dispatch_pins
    rel = ".claude/scratch/jf/native.args.json"
    plant.write(rel, json.dumps({"jobs": [{"label": "a", "kind": "scout", "rows": {"m1": "high"}}],
                                 "spillDir": ".claude/scratch/jf/out"}))
    expanded = _dispatch_pins.expanded_args({"args": {"jobsFile": rel}}, plant.root)
    assert expanded and "jobsFile" not in expanded, expanded
    named = [p.replace("\\", "/") for p, _ in artifact.launch_artifacts(plant.payload("Workflow", {"args": expanded}))]
    assert any(p.endswith(rel) for p in named), named
    inline = plant.payload("Workflow", {"args": {"jobs": [{"label": "c", "kind": "scout"}]}})
    assert artifact.launch_artifacts(inline) == [], "inline args name no file"


if __name__ == "__main__":
    main()
