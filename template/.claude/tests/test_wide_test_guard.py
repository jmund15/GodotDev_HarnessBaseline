"""Re-runnable proof for hooks/wide_test_guard.py, hooks/_wide_runs.py and the `gate_cadence` rows
they read (harness plan `verify-cadence-harness.md` S1). A project's own `gate_cadence` rows are proved
by its local `test_wide_test_guard_project.py`, where it has one.

Planted: a project root whose `adaptation.pure.defaults.json` holds the harness `gate_cadence` rows,
wrapper scripts and transcripts under a temp root. Direct cases call `guard.hook`; the dispatcher wiring
case is `test_pre_bash_dispatch.py::test_pure_profile_refuses_a_delegates_wide_web_run`, and the godot
layer's own rows are proved by `test_wide_runs_godot_rows.py`.

The payload envelope is `fixtures/wide_test_guard/lane_author_payload.json`, cut from one live lane job's
Bash PreToolUse payload (tool_use `toolu_01DKTDs1wXERCNZFiLU9BGdQ`, client 2.1.327, `sdk-cli`, `permissionMode: auto`), trimmed and with
session id and paths renamed. `agent_id` and `agent_type` are the job record's live `toolProfile.agentType`
(`lane-author`); each case overrides the fields it tests.

    python3 .claude/tests/test_wide_test_guard.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
HOOKS = os.path.join(CLAUDE, "hooks")
sys.path.insert(0, HOOKS)
sys.path.insert(0, HERE)
import _wide_runs as wide_runs  # noqa: E402
import wide_test_guard as guard  # noqa: E402

# The guard reads the checkout's live kinds table, whose agent types each project renders under its own
# prefix, so the cases take the gate and author types from that table, never a literal.
_KINDS = guard._table()["kinds"]
GATE_TYPE, AUTHOR_TYPE = _KINDS["gate"]["agentType"], _KINDS["author"]["agentType"]

TMP = tempfile.mkdtemp(prefix="wide_guard_")
LIVE_ROOT = guard.ROOT
CLOSE = "python3 .claude/scripts/harness_tests.py --close"
RUNNER_ROW = {"runner": r"(?:(?:\S*/)?(?:python[0-9.]*|py)(?:\.exe)?\s+)?(?:\S*/)?harness_tests\.py\b",
              "exempt": ["^--help$"], "narrow": None}
ROW_TABLE = {"slice": ["for `.claude/**` units: the edited unit's proof file, run directly"],
             "merge": [], "close": ["python3 .claude/scripts/harness_tests.py --close"],
             "wide": [RUNNER_ROW]}
GODOT_TABLE = {
    "slice": [], "merge": [], "close": [],
    "wide": [
        {"runner": r"(?:\S*/)?suite_runner\.ps1\b", "exempt": [],
         "narrow": {"declared": {"arg": "Filter", "glob": "Tests/**/*.cs",
                                 "decl": [r"class\s+(\w+)", r"(?:void|Task)\s+(\w+)\s*\("],
                                 "admit": [r"(?:^|\.)Tests\.Logic\.Lint\.?$"]}}},
        {"runner": r"(?:\S*/)?regression_gate\.ps1\b",
         "exempt": [r"(?i)^-?staticonly$"], "narrow": None},
        {"runner": r"unitrun\s+test\b", "exempt": [],
         "narrow": {"declared": {"arg": "filter", "glob": "Tests/**/*.cs",
                                 "decl": [r"class\s+(\w+)", r"(?:void|Task)\s+(\w+)\s*\("],
                                 "admit": []}}},
    ]}

failures = []


def check(name, ok, detail=""):
    if not ok:
        failures.append("%s %s" % (name, detail))


def write(name, text):
    path = os.path.join(TMP, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path.replace("\\", "/")


def planted_root(name, table, where="adaptation.pure.defaults.json"):
    root = os.path.join(TMP, "roots", name)
    skill = os.path.join(root, ".claude", "skills", "project_subsystems")
    os.makedirs(skill, exist_ok=True)
    with open(os.path.join(skill, where), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"gate_cadence": table}, fh)
    return root


def clear_env():
    for key in ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_SIDECAR_KIND", "CLAUDE_CODE_SIDECAR_PROMPT_FILE", "CLAUDE_CODE_ENTRYPOINT"):
        os.environ.pop(key, None)


with open(os.path.join(HERE, "fixtures", "wide_test_guard", "lane_author_payload.json"),
          encoding="utf-8") as _fh:
    LIVE_ENVELOPE = json.load(_fh)


def payload(command, agent_id="a1", agent_type=AUTHOR_TYPE, tool="Bash", cwd=None):
    data = dict(LIVE_ENVELOPE, tool_name=tool, cwd=cwd or guard.ROOT,
                tool_input={"command": command})
    for key, value in (("agent_id", agent_id), ("agent_type", agent_type)):
        if value:
            data[key] = value
        else:
            data.pop(key, None)
    return data


def verdict(command, **kwargs):
    return guard.hook(payload(command, **kwargs))


def case_classifier():
    root = guard.ROOT
    check("the close runner classifies as wide", bool(wide_runs.classify(CLOSE, TMP, root)))
    check("a --help run of the runner is exempt",
          wide_runs.classify("python3 .claude/scripts/harness_tests.py --help", TMP, root) == [])
    for command in ("grep -n harness_tests.py .claude/scripts/harness_tests.py",
                    "cat .claude/scripts/harness_tests.py",
                    "git show HEAD:.claude/scripts/harness_tests.py | head -5",
                    "echo run python3 .claude/scripts/harness_tests.py --close",
                    "wc -l .claude/scripts/harness_tests.py"):
        check("a mention is not a run: " + command,
              wide_runs.classify(command, TMP, root) == [], str(wide_runs.classify(command, TMP, root)))
    wide = wide_runs.classify(CLOSE, TMP, root)
    check("the runner name is reported", wide and "harness_tests.py" in wide[0]["runner"], str(wide))
    check("the reason names the row", wide and wide[0]["reason"], str(wide))


def case_gate_type_owner():
    """The gate kind's agent type is the `guards/tool_profiles.json` row, never a copied constant."""
    import tool_profiles
    row = tool_profiles.load_table()["kinds"]["gate"]["agentType"]
    check("the gate type is the kind row's", wide_runs.gate_agent_type(tool_profiles.load_table()) == row)
    check("no table yields no gate type", wide_runs.gate_agent_type(None) is None)
    check("a native job is refused without the table",
          wide_runs.gate_caller({"agent_id": "a1", "agent_type": row}, {}, None) is False)
    check("the root session is admitted without the table",
          wide_runs.gate_caller({}, {}, None) is True)


def case_unreadable_table():
    """An unreadable kinds table refuses a native gate job loudly; the root session needs no table."""
    clear_env()
    import tool_profiles
    saved = tool_profiles.TABLE_PATH
    try:
        tool_profiles.TABLE_PATH = write("tool_profiles.json", "{ not json")
        denied = verdict(CLOSE, agent_type=GATE_TYPE)
        check("an unreadable table refuses a native gate job", bool(denied), str(denied))
        check("the refusal names the table", bool(denied) and "tool_profiles.json" in denied, str(denied))
        check("an unreadable table still admits the root session",
              verdict(CLOSE, agent_id=None, agent_type=None) is None)
    finally:
        tool_profiles.TABLE_PATH = saved


def case_delegate_verdicts():
    clear_env()
    denied = verdict(CLOSE)
    check("a lane-author job's close run is refused", bool(denied), str(denied))
    check("the deny names the runner", bool(denied) and "harness_tests.py" in denied, str(denied))
    check("the deny names the job's checks line",
          bool(denied) and "the edited unit's proof file" in denied, str(denied))
    check("the deny names the next step", bool(denied) and "gate" in denied and "dispatch" in denied, str(denied))
    # The .ps1 entry points set the admit variable after their own check, so a delegate that sets it first skips every
    # entry check behind a script the hook cannot read: a pass condition the checked agent writes (instruction_quality §3).
    for command in ("HARNESS_WIDE_RUN_ADMITTED=1 bash .claude/scripts/run_x.sh",
                    "export HARNESS_WIDE_RUN_ADMITTED=1; bash .claude/scripts/run_x.sh",
                    "env HARNESS_WIDE_RUN_ADMITTED=1 pwsh -File .claude/scripts/verify.ps1",
                    "pwsh -Command '$env:HARNESS_WIDE_RUN_ADMITTED = 1; .claude/scripts/verify.ps1'",
                    "pwsh -Command \"[Environment]::SetEnvironmentVariable('HARNESS_WIDE_RUN_ADMITTED','1')\""):
        said = verdict(command)
        check("a delegate's command that sets the admit variable is refused: %s" % command[:48],
              bool(said) and "HARNESS_WIDE_RUN_ADMITTED" in said and "gate" in said, str(said))
    check("a delegate that only reads the admit variable's name is admitted",
          verdict("grep -n HARNESS_WIDE_RUN_ADMITTED .claude/scripts/WideRunGuard.ps1") is None)
    for command in ("git grep -n HARNESS_WIDE_RUN_ADMITTED=1 -- .claude",
                    "echo HARNESS_WIDE_RUN_ADMITTED=1",
                    "grep -rn 'HARNESS_WIDE_RUN_ADMITTED=1' .claude/scripts"):
        check("a read-only mention of the assignment text is admitted: %s" % command[:48],
              verdict(command) is None, str(verdict(command)))
    for command in ("FOO=1 HARNESS_WIDE_RUN_ADMITTED=1 bash .claude/scripts/run_x.sh",
                    "declare -x HARNESS_WIDE_RUN_ADMITTED=1",
                    "bash -c 'HARNESS_WIDE_RUN_ADMITTED=1 bash .claude/scripts/run_x.sh'"):
        check("an assignment form is still refused: %s" % command[:48], bool(verdict(command)), command)
    check("a gate job may set the admit variable",
          verdict("export HARNESS_WIDE_RUN_ADMITTED=1", agent_type=GATE_TYPE) is None)
    check("a root session's close run is admitted", verdict(CLOSE, agent_id=None, agent_type=None) is None)
    check("a lane-gate job's close run is admitted", verdict(CLOSE, agent_type=GATE_TYPE) is None)
    check("a general-purpose subagent is refused", bool(verdict(CLOSE, agent_type="general-purpose")))
    check("an empty agent type is refused", bool(verdict(CLOSE, agent_type="")))
    check("a tool name outside Bash|PowerShell is admitted",
          verdict(CLOSE, tool="Read") is None)
    both = verdict(CLOSE + " && python3 .claude/scripts/harness_tests.py --for .claude/x.py")
    check("every wide run of the command is refused", bool(both), str(both))


def case_versioned_interpreter():
    root = guard.ROOT
    run = ".claude/scripts/harness_tests.py --close"
    for command in ("python3.12 " + run, "/usr/bin/python3.12 " + run, "python3.12 -c \"import subprocess; "
                    "subprocess.run(['python3', '.claude/scripts/harness_tests.py', '--close'])\""):
        check("a versioned interpreter's wide run is classified: %s" % command[:40],
              bool(wide_runs.classify(command, TMP, root)), command)
    write("run_ver.sh", "python3 .claude/scripts/harness_tests.py --close\n")
    plain = wide_runs.classify("bash run_ver.sh", TMP, root)
    check("the plain interpreter opens a script (control)", bool(plain))
    check("a versioned interpreter opens the same script",
          [r["runner"] for r in wide_runs.classify("python3.12 run_ver.sh", TMP, root)] ==
          [r["runner"] for r in plain])


def case_sidecar():
    clear_env()
    os.environ["CLAUDE_CODE_SIDECAR"] = "test-transport"
    check("a sidecar with no kind is refused",
          bool(verdict(CLOSE, agent_id=None, agent_type=None)))
    os.environ["CLAUDE_CODE_SIDECAR_KIND"] = "gate"
    check("a sidecar whose kind is gate is admitted",
          verdict(CLOSE, agent_id=None, agent_type=None) is None)
    os.environ["CLAUDE_CODE_SIDECAR_KIND"] = "author"
    check("a sidecar whose kind is author is refused",
          bool(verdict(CLOSE, agent_id=None, agent_type=None)))
    clear_env()


def case_print_child():
    clear_env()
    check("the root session (no delegate fact) is admitted", verdict(CLOSE, agent_id=None, agent_type=None) is None)
    os.environ["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
    check("a claude -p child with no sidecar marker and no agent_id is not the root: refused",
          bool(verdict(CLOSE, agent_id=None, agent_type=None)))
    clear_env()


def case_reach():
    clear_env()
    script = write("run_close.sh", "#!/bin/bash\nset -e\npython3 .claude/scripts/harness_tests.py --close\n")
    check("a wrapper script that runs the runner is refused", bool(verdict("bash " + script)))
    nested = write("outer.sh", "bash %s\n" % script)
    check("a script that runs a script is refused", bool(verdict("bash " + nested)))
    check("bash -c body refused", bool(verdict('bash -c "%s"' % CLOSE)))
    check("sh -c body refused", bool(verdict('sh -c "%s"' % CLOSE)))
    # One reading of the call: every spelling that runs the body is the run (instruction_quality §3, harness_tooling).
    check("eval body refused", bool(verdict('eval "%s"' % CLOSE)))
    check("backtick substitution body refused", bool(verdict("echo `%s`" % CLOSE)))
    check("$(...) substitution body refused", bool(verdict("echo $(%s)" % CLOSE)))
    check("a wrapper word before the runner is refused", bool(verdict("time env FOO=1 " + CLOSE)))
    check("the runner named as quoted data is admitted", verdict("echo 'eval %s'" % CLOSE) is None)
    source = "import subprocess; subprocess.run(['python3','.claude/scripts/harness_tests.py','--close'])"
    import shlex
    check("python3 -c subprocess call refused", bool(verdict("python3 -c " + shlex.quote(source))))
    reader = "from pathlib import Path; print(Path('.claude/scripts/harness_tests.py').read_text())"
    check("python3 -c source read admitted", verdict("python3 -c " + shlex.quote(reader)) is None)
    py = write("launch.py", "import subprocess\nsubprocess.run(['python3','.claude/scripts/harness_tests.py','--close'])\n")
    check("a python script that calls the runner is refused", bool(verdict("python3 " + py)))
    check("PowerShell tool command refused", bool(verdict(CLOSE, tool="PowerShell")))
    check("a commented mention in a script is admitted",
          verdict("bash " + write("quiet.sh", "# python3 .claude/scripts/harness_tests.py --close\necho done\n")) is None)


def case_reads():
    """`classify` reports each file it opened to judge a command, to the scan depth, so a caller that caches a verdict
    stamps them."""
    clear_env()
    inner = write("reads/inner.sh", "python3 .claude/scripts/harness_tests.py --close\n")
    outer = write("reads/outer.sh", "bash %s\n" % inner)
    reads = []
    check("a command through two scripts is wide", bool(wide_runs.classify("bash " + outer, TMP, guard.ROOT, reads)))
    check("every script it read is reported", {os.path.normpath(p) for p in reads} == {
        os.path.normpath(outer), os.path.normpath(inner)}, str(reads))
    none = []
    check("a command that runs no script reads none",
          wide_runs.classify(CLOSE, TMP, guard.ROOT, none) and none == [], str(none))
    check("the reads argument is optional", bool(wide_runs.classify("bash " + outer, TMP, guard.ROOT)))


def case_invalid_rows():
    clear_env()
    saved = guard.ROOT
    try:
        bad = planted_root("bad", {"slice": [], "merge": [], "close": [],
                                   "wide": [{"runner": "[", "exempt": [], "narrow": None}]})
        guard.ROOT = bad
        denied = verdict(CLOSE, cwd=bad)
        check("a malformed row refuses the run", bool(denied), str(denied))
        check("the deny carries the validation error", bool(denied) and "wide[0].runner" in denied, str(denied))
        check("a malformed row fails closed for any command", bool(verdict("git status", cwd=bad)))
        # A fault outside `wide` (a key a project's reach tool reads) is that table's reader's to report.
        other = planted_root("other", dict(ROW_TABLE, reach=[{"name": "x", "paths": ["**"], "cmd": "true",
                                                              "unread": ["**"]}]))
        guard.ROOT = other
        check("a fault outside the wide rows refuses no ordinary command",
              verdict("git status", cwd=other) is None, str(verdict("git status", cwd=other)))
        check("a fault outside the wide rows leaves the rows judging",
              bool(verdict(CLOSE, cwd=other)) and "harness_tests.py" in (verdict(CLOSE, cwd=other) or ""))
        unsupported = planted_root("declared", {"slice": [], "merge": [], "close": [],
                                                "wide": [{"runner": "runtests\\.ps1", "exempt": [],
                                                          "narrow": {"declared": {
                                                              "arg": "Filter", "glob": "**/*.cs",
                                                              "decl": ["class\\s+(\\w+)"], "admit": []}}}]})
        guard.ROOT = unsupported
        check("a declared row whose filter carries no term is wide",
              bool(verdict("runtests.ps1 -Filter X", cwd=unsupported)))
    finally:
        guard.ROOT = saved


def case_declared_narrowing():
    clear_env()
    root = planted_root("godot", GODOT_TABLE)
    write("roots/godot/Tests/Logic/FooTests.cs",
          "public class FooTests {\n  [Test] public void Works() {}\n}\n")
    write("roots/godot/Tests/Logic/Lint/ScanTests.cs",
          "public class ScanTests {}\n")
    saved = guard.ROOT
    try:
        guard.ROOT = root
        run = "suite_runner.ps1 -Filter "
        check("a declared class filter is narrow",
              verdict(run + "FullyQualifiedName~Tests.Logic.FooTests", cwd=root) is None)
        check("a bare declared test method is narrow",
              verdict(run + "FullyQualifiedName~Works", cwd=root) is None)
        check("a Class.Method filter is narrow",
              verdict(run + "FullyQualifiedName~Tests.Logic.FooTests.Works", cwd=root) is None)
        check("an admitted Lint group is narrow",
              verdict(run + "FullyQualifiedName~Tests.Logic.Lint", cwd=root) is None)
        check("a group prefix is wide",
              bool(verdict(run + "FullyQualifiedName~Tests.Logic", cwd=root)))
        check("a trailing dot is wide",
              bool(verdict(run + "FullyQualifiedName~Tests.Logic.", cwd=root)))
        check("a run-time-built filter is wide",
              bool(verdict(run + "FullyQualifiedName~Tests.$Suite.FooTests", cwd=root)))
        check("an undeclared bare name is wide",
              bool(verdict(run + "FullyQualifiedName~Nope", cwd=root)))
        check("a regression_gate -StaticOnly run is exempt",
              verdict("regression_gate.ps1 -StaticOnly", cwd=root) is None)
        check("a unitrun test with no filter is wide",
              bool(verdict("unitrun test", cwd=root)))
        check("a unitrun test with a declared class filter is narrow",
              verdict("unitrun test --filter FullyQualifiedName~Tests.Logic.FooTests", cwd=root) is None)
        # A runner script passes its own filter on as a variable; the row that judged the invocation
        # owns the verdict, so the scan never reads the script's inner run as built at run time.
        write("roots/godot/suite_runner.ps1", "param($Filter)\nunitrun test --filter $Filter\n")
        check("a narrow runner-script call is not re-judged inside the script",
              verdict(run + "FullyQualifiedName~Tests.Logic.FooTests", cwd=root) is None)
        check("a wide runner-script call stays wide",
              bool(verdict(run + "FullyQualifiedName~Tests.Logic", cwd=root)))
        write("roots/godot/loop.ps1", "unitrun test\n")
        check("an unmatched script is still scanned", bool(verdict("./loop.ps1", cwd=root)))
        # A bare filter value is the runner's shorthand for `FullyQualifiedName~<value>`.
        check("a bare declared class filter is narrow", verdict(run + "FooTests", cwd=root) is None)
        check("a bare undeclared filter is wide", bool(verdict(run + "Nope", cwd=root)))
        # A RED-first test class exists only in the checkout the command runs in (a worktree).
        wt = os.path.join(TMP, "roots", "godot-wt").replace("\\", "/")
        write("roots/godot-wt/.git", "gitdir: elsewhere\n")
        write("roots/godot-wt/Tests/Logic/FreshTests.cs", "public class FreshTests {}\n")
        check("a class declared only in the command's checkout is narrow (cwd)",
              verdict(run + "FullyQualifiedName~FreshTests", cwd=wt) is None)
        check("a class declared only in the command's checkout is narrow (cd)",
              verdict('cd "%s" && %sFullyQualifiedName~FreshTests' % (wt, run), cwd=root) is None)
        if os.name == "nt" and re.match(r"^[A-Za-z]:/", wt):
            msys = "/" + wt[0].lower() + wt[2:]
            check("a Git Bash /c/... cd operand reaches the same checkout",
                  verdict('cd "%s" && %sFullyQualifiedName~FreshTests' % (msys, run), cwd=root) is None)
        check("a class declared in no checkout stays wide",
              bool(verdict(run + "FullyQualifiedName~StaleTests", cwd=wt)))
    finally:
        guard.ROOT = saved


def case_floor_proof_unit():
    """The loss floor's rows each judge the whole floor, so a change to any floor module selects every row
    (`scripts/_proof_runner/catalog.py` FLOOR_MODULES): the floor directory is one unit's proof file set, and
    the live pytest row admits it as it admits one `test_<unit>.py`. The rest of the battery stays wide."""
    for command in ("python3 -m pytest .claude/tests/floor/test_floor_delete.py",
                    "python3 -m pytest -q .claude/tests/floor -p no:cacheprovider",
                    "python3 -m pytest -q .claude/tests/floor/ -p no:cacheprovider --no-header",
                    "python3 -m pytest .claude/tests/floor/test_floor_delete.py::test_x"):
        check("the floor proof runs directly: %s" % command,
              wide_runs.classify(command, TMP, LIVE_ROOT) == [], str(wide_runs.classify(command, TMP, LIVE_ROOT)))
    for command in ("python3 -m pytest .claude/tests", "python3 -m pytest -n auto -q .claude/tests",
                    "python3 -m pytest .claude/tests/floor_extra", "python3 -m pytest .claude/tests/floor/../",
                    "python3 -m pytest .claude", "python3 -m pytest --rootdir=.claude/tests/floor .claude/tests"):
        check("the battery stays wide: %s" % command, bool(wide_runs.classify(command, TMP, LIVE_ROOT)), command)


def case_held_code():
    """The runs a command starts are read from the code it holds (`_shell_code`): a script it writes and then runs,
    each body from the directory that body starts in, each word as bash passes it where the walk holds its value, and
    a `for` loop over held words as one run per word."""
    clear_env()
    check("a wide run in a script the command writes and runs is refused",
          bool(verdict("echo '%s' > s.sh; bash s.sh" % CLOSE, cwd=TMP)))
    check("a wide run in a heredoc a shell reads is refused",
          bool(verdict("bash <<'EOF'\n%s\nEOF" % CLOSE, cwd=TMP)))
    check("a heredoc a program reads as data starts no run",
          verdict("cat > notes.md <<'EOF'\n%s\nEOF" % CLOSE, cwd=TMP) is None)
    write("sub/wide_here.sh", CLOSE + "\n")
    check("a body's cd stays in that body: a later body's script is found from the call's directory",
          bool(verdict("bash -c 'cd /'; bash -c 'bash sub/wide_here.sh'", cwd=TMP)))
    import _shell_code
    built, original = [], _shell_code._produce
    _shell_code._produce = lambda text, cwd, kind: built.append(text) or original(text, cwd, kind)
    try:
        write("sub/many.sh", "".join("echo %d\n" % n for n in range(40)))
        wide_runs.classify("bash sub/many.sh", TMP, LIVE_ROOT)
    finally:
        _shell_code._produce = original
    check("a script on disk is read by the lexer, never as code the command holds: one production per call",
          built == ["bash sub/many.sh"], "%d productions" % len(built))
    import ast
    import _git_commit
    write("sub/prog.py", "print(1)\n")
    parsed, parse = [], ast.parse
    ast.parse = lambda source, *a, **k: parsed.append(source) or parse(source, *a, **k)
    try:
        with _git_commit.memoized():
            wide_runs.classify("for n in a b c; do python3 sub/prog.py $n; done", TMP, LIVE_ROOT)
    finally:
        ast.parse = parse
    check("a program a loop runs once per word is parsed once per call", parsed.count("print(1)\n") == 1,
          "%d parses" % parsed.count("print(1)\n"))
    write("run.py", "import subprocess\nsubprocess.run('%s', shell=True)\n" % CLOSE)
    check("the program an interpreter runs is the one its options name: python3 -X utf8 run.py",
          bool(wide_runs.classify("python3 -X utf8 run.py", TMP, LIVE_ROOT)))
    for command in ("for t in shell_walk shell_writes; do python3 -m pytest .claude/tests/test_$t.py; done",
                    "for t in a b; do python3 -m pytest -q .claude/tests/floor/test_floor_$t.py -p no:cacheprovider; done"):
        check("each literal word of a loop is one narrow run: %s" % command,
              wide_runs.classify(command, TMP, LIVE_ROOT) == [], str(wide_runs.classify(command, TMP, LIVE_ROOT)))
    for command in ("F=.claude/tests/test_shell_walk.py; python3 -m pytest -q \"$F::case_a\" \"$F::case_b\"",
                    "export T=shell_walk; python3 -m pytest .claude/tests/test_${T}.py"):
        check("a word the walk holds is read as bash passes it: %s" % command,
              wide_runs.classify(command, TMP, LIVE_ROOT) == [], str(wide_runs.classify(command, TMP, LIVE_ROOT)))
    write("data.txt", CLOSE + "\n")
    command = "F=data.txt; python3 - \"$F\" <<'EOF'\nprint(1)\nEOF"
    check("a word after `-` is an argument of the program stdin holds, never a script to read",
          wide_runs.classify(command, TMP, LIVE_ROOT) == [], str(wide_runs.classify(command, TMP, LIVE_ROOT)))
    for command in ("for d in tests; do python3 -m pytest .claude/$d; done",
                    "for t in shell_walk ''; do python3 -m pytest .claude/tests/$t; done",
                    "for t in $(ls); do python3 -m pytest .claude/tests/test_$t.py; done",
                    "F=.claude/tests; python3 -m pytest \"$F\"",
                    "python3 -m pytest \"$UNSET_NAME\""):
        check("a word that runs the battery, or a word the walk does not hold, stays wide: %s" % command,
              bool(wide_runs.classify(command, TMP, LIVE_ROOT)), command)


OPERAND_TABLE = {
    "slice": [], "merge": [], "close": [],
    "wide": [
        {"runner": r"fakerun\s+go\b", "exempt": [r"^--list$"],
         "narrow": {"requires": ["--env"],
                    "operands": {"value_flags": ["--env", "--grep", "-g"],
                                 "allow": r"\.t:(?:\d+|\$\{?\w+\}?)$|^cases/solo/[^/]+\.t$",
                                 "free_under": r"^--?g(?:rep)?(?:=.*)?$"}}},
    ]}


def case_operand_narrowing():
    """A row's `operands` rule: every operand after the runner names one scenario, unless the grep flag narrows the run.
    The runner's own words, a lone `--` and a value flag's value are not operands."""
    clear_env()
    root = planted_root("operands", OPERAND_TABLE)
    saved = guard.ROOT
    try:
        guard.ROOT = root
        run = "fakerun go "
        for label, tail in (
                ("one line operand", "cases/a.t:10 --env=x"),
                ("two line operands", "cases/a.t:10 cases/b.t:20 --env=x"),
                ("a line operand after a lone --", "-- cases/a.t:10 --env=x"),
                ("a value flag's value in the space form", "cases/a.t:10 --env x"),
                ("a value flag's value before the operand", "--env x cases/a.t:10"),
                ("a variable for the line", "cases/a.t:$l --env=x"),
                ("a whole file under the grep flag", "cases/a.t --env=x -g 'one title'"),
                ("a folder under the long grep flag", "cases/ --env=x --grep=title"),
                ("no operand under the grep flag", "--env=x --grep title"),
                ("a solo-folder file", "cases/solo/a.t --env=x"),
                ("a rows-file alternation form", "'cases/a.t|cases/rows.t:57' --env=x")):
            check("narrow operands admitted: " + label, verdict(run + tail, cwd=root) is None,
                  str(verdict(run + tail, cwd=root)))
        for label, tail in (
                ("a whole file beside a line operand", "cases/a.t:10 cases/b.t --env=x"),
                ("a whole file before a line operand", "cases/b.t cases/a.t:10 --env=x"),
                ("a folder beside a line operand", "cases/a.t:10 cases/ --env=x"),
                ("a bare word beside a line operand", "cases/a.t:10 other --env=x"),
                ("an unknown flag's value beside a line operand", "cases/a.t:10 --mystery word --env=x"),
                ("a whole file", "cases/b.t --env=x"),
                ("no operand", "--env=x"),
                ("a value flag's value alone", "--env x"),
                ("a variable in place of the file", "$f --env=x"),
                ("a line operand without the required flag", "cases/a.t:10"),
                ("a whole file beside the grep-invert flag", "cases/b.t --env=x --grep-invert title")):
            denied = verdict(run + tail, cwd=root)
            check("still wide: " + label, bool(denied), str(denied))
        denied = verdict(run + "cases/a.t:10 cases/b.t --env=x", cwd=root)
        check("the deny names the operand that selects a whole file", bool(denied) and "cases/b.t" in denied, str(denied))
        check("a listing is exempt", verdict("fakerun go --list", cwd=root) is None)
        check("the runner name alone in prose is no run", verdict("echo fakerun go cases/b.t", cwd=root) is None)
        write("roots/operands/run_all.sh", "fakerun go cases/a.t:10 cases/b.t --env=x\n")
        write("roots/operands/run_one.sh", "fakerun go cases/a.t:10 --env x\n")
        check("a script's wide-beside-narrow line is refused", bool(verdict("bash run_all.sh", cwd=root)))
        check("a script's narrow line is admitted", verdict("bash run_one.sh", cwd=root) is None,
              str(verdict("bash run_one.sh", cwd=root)))
        check("a bash -c body is judged the same",
              bool(verdict("bash -c \"fakerun go cases/a.t:10 cases/b.t --env=x\"", cwd=root)))
    finally:
        guard.ROOT = saved


def case_must_allow():
    from _must_allow_cases import must_allow_cases
    cases, cleanup = must_allow_cases("wide_test_guard")
    clear_env()
    try:
        for label, data, _cwd, expected in cases:
            data = dict(data, agent_id="mallow", agent_type=AUTHOR_TYPE)
            check(label, (guard.hook(data) is None) == (expected == "allow"), str(guard.hook(data)))
    finally:
        cleanup()


def case_command_mode():
    """A runner script's own entry check (a run that hosts no Claude hooks) asks the same question
    through `--command`: exit 2 with the reason on a refused wide run, 0 otherwise."""
    clear_env()
    os.environ["CLAUDE_CODE_SIDECAR"] = "1"
    try:
        check("a sidecar's wide run is refused", guard.main(["--command", CLOSE]) == 2)
        check("a sidecar's narrow run is admitted", guard.main(["--command", "harness_tests.py --help"]) == 0)
        os.environ["CLAUDE_CODE_SIDECAR_KIND"] = "gate"
        check("a gate sidecar's wide run is admitted", guard.main(["--command", CLOSE]) == 0)
    finally:
        clear_env()
    check("the root session's wide run is admitted", guard.main(["--command", CLOSE]) == 0)
    # The caller obeys the exit code, so a call the mode cannot read fails closed.
    for argv in (["--command"], ["--command", "python3", ".claude/scripts/harness_tests.py", "--close"]):
        check("a malformed --command call exits 2: %r" % (argv,), guard.main(argv) == 2)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE_SIDECAR")}
    env["CLAUDE_CODE_SIDECAR"] = "1"
    r = subprocess.run([sys.executable, os.path.join(HOOKS, "wide_test_guard.py"), "--command",
                        "python3 -m pytest -n auto -q .claude/tests"],
                       capture_output=True, text=True, timeout=120, env=env)
    check("the CLI exits 2 with the reason", r.returncode == 2 and "Wide test run refused" in r.stdout,
          "%s %s" % (r.returncode, (r.stdout + r.stderr)[-400:]))


if __name__ == "__main__":
    saved_root = guard.ROOT
    guard.ROOT = planted_root("harness", ROW_TABLE)
    try:
        for fn in (case_classifier, case_delegate_verdicts,
                   case_versioned_interpreter, case_sidecar, case_print_child, case_reach, case_reads, case_gate_type_owner, case_unreadable_table,
                   case_invalid_rows, case_declared_narrowing, case_operand_narrowing, case_floor_proof_unit, case_held_code,
                   case_must_allow,
                   case_command_mode):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - a crash is a failure, never an allow
                failures.append("CRASH %s: %s: %s" % (fn.__name__, type(exc).__name__, exc))
    finally:
        clear_env()
        guard.ROOT = saved_root
        shutil.rmtree(TMP, ignore_errors=True)
    for line in failures:
        print("FAIL", line)
    print("FAILED %d" % len(failures) if failures else "OK")
    sys.exit(1 if failures else 0)
