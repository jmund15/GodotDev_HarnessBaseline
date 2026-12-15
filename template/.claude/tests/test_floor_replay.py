"""`tools/floor_replay.py`: transcript extraction, the two-tree judge and the revision extraction, on planted inputs.

Most cases plant a `pre_bash_dispatch` per tree: the tool's subject is which calls it reads, how it pairs two trees'
verdicts and what it reports. The `real_floor` cases drive this checkout's own `pre_bash_dispatch.decide` through
`judge_tree`, with the payload the tool builds.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import floor_replay  # noqa: E402

REAL_TREE = Path(__file__).resolve().parents[1]


def add_git_run(hooks):
    """Give a planted tree the real `_git_run.py`: the seam the replay substitutes the run-start index at, which every
    revision it can judge carries."""
    shutil.copyfile(REAL_TREE / "hooks" / "_git_run.py", Path(hooks) / "_git_run.py")


def row(command, cwd, session="s1", tool="Bash"):
    return {"type": "assistant", "cwd": cwd, "sessionId": session,
            "message": {"content": [{"type": "tool_use", "name": tool, "input": {"command": command}}]}}


def blob_row(command, session="s1"):
    """An `api-request-blob` row: the history one API request sent. Real rows carry no `cwd`."""
    return {"type": "api-request-blob", "hash": "h1", "sessionId": session,
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command, "description": "d"}}]}}


def test_extract_reads_each_bash_call_with_its_evidence(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    rows = [row("echo hi", "/repo"), row("/read", "/repo", tool="Read"), row("echo hi", "/repo"),
            row("git status", "/repo", session="s2")]
    (store / "a.jsonl").write_text("".join(json.dumps(one) + "\n" for one in rows) + "not json\n", encoding="utf-8")
    calls = floor_replay.extract([store]).calls
    assert [(call.command, call.cwd, call.session) for call in calls] == [
        ("echo hi", "/repo", "s1"), ("git status", "/repo", "s2")]
    assert all(call.transcript.endswith("a.jsonl") for call in calls)


def test_extract_reads_only_assistant_rows(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    rows = [row("echo hi", "/repo"), blob_row("echo blob"),
            {"type": "user", "message": {"role": "user", "content": "a prompt"}}]
    (store / "a.jsonl").write_text("".join(json.dumps(one) + "\n" for one in rows), encoding="utf-8")
    extraction = floor_replay.extract([store])
    assert [call.command for call in extraction.calls] == ["echo hi"]
    assert extraction.skipped["non_assistant"] == 2


def test_discovery_finds_every_logins_stores_whichever_login_runs_it(tmp_path, monkeypatch):
    """The corpus is the machine's, not the caller's login's: run under the secondary login's `CLAUDE_CONFIG_DIR`,
    discovery still reads the primary login's store of the same project, and the extraction names every store it
    read."""
    import re
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    home, second = tmp_path / "home", tmp_path / "second"
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    primary_store, secondary_store = home / ".claude" / "projects" / slug, second / "projects" / slug
    for store, command in ((primary_store, "primary call"), (secondary_store, "secondary call")):
        store.mkdir(parents=True)
        (store / "s.jsonl").write_text(json.dumps(row(command, "/repo")) + "\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(second))
    stores = floor_replay.transcript_stores(root)
    assert primary_store in stores and secondary_store in stores
    extraction = floor_replay.extract(stores)
    assert sorted(call.command for call in extraction.calls) == ["primary call", "secondary call"]
    assert extraction.read == [str(store) for store in stores]


def test_extract_reads_nested_subagent_transcripts(tmp_path):
    store = tmp_path / "store"
    (store / "sess" / "subagents").mkdir(parents=True)
    (store / "top.jsonl").write_text(json.dumps(row("top", "/repo")) + "\n", encoding="utf-8")
    (store / "sess" / "subagents" / "agent.jsonl").write_text(json.dumps(row("nested", "/repo")) + "\n",
                                                              encoding="utf-8")
    extraction = floor_replay.extract([store])
    assert sorted(call.command for call in extraction.calls) == ["nested", "top"]
    assert extraction.stores_read == 1


def test_extract_counts_the_rows_and_files_it_skips(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    (store / "a.jsonl").write_text(json.dumps(row("echo hi", "/repo")) + "\nnot json\n", encoding="utf-8")
    (store / "broken.jsonl").mkdir()
    extraction = floor_replay.extract([store])
    assert [call.command for call in extraction.calls] == ["echo hi"]
    assert extraction.skipped["non_json"] == 1 and extraction.skipped["unreadable"] == 1


def test_until_drops_rows_newer_than_it_and_reports_the_newest_row_read(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    stamped = []
    for command, when in (("old", "2026-11-27T10:00:00.000Z"), ("kept", "2026-11-28T08:00:00.000Z"),
                          ("newer", "2026-11-28T09:30:00.000Z")):
        one = row(command, "/repo")
        one["timestamp"] = when
        stamped.append(one)
    (store / "a.jsonl").write_text("".join(json.dumps(one) + "\n" for one in stamped), encoding="utf-8")
    extraction = floor_replay.extract([store], until="2026-11-28T09:00:00Z")
    assert [call.command for call in extraction.calls] == ["old", "kept"]
    assert extraction.newest == "2026-11-28T08:00:00.000Z"
    assert extraction.skipped["after_until"] == 1
    assert [call.command for call in floor_replay.extract([store]).calls] == ["old", "kept", "newer"]


def test_extract_keeps_only_transcripts_written_since_a_time(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    (store / "old.jsonl").write_text(json.dumps(row("old", "/repo")) + "\n", encoding="utf-8")
    (store / "new.jsonl").write_text(json.dumps(row("new", "/repo")) + "\n", encoding="utf-8")
    cutoff = (store / "new.jsonl").stat().st_mtime
    os.utime(store / "old.jsonl", (cutoff - 100, cutoff - 100))
    assert [call.command for call in floor_replay.extract([store], since=cutoff).calls] == ["new"]


def planted_tree(root, verdicts):
    """A `.claude`-shaped directory whose `pre_bash_dispatch.decide` answers `verdicts` for a command."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(
        "VERDICTS = %r\n"
        "def decide(payload):\n"
        "    kind, reason = VERDICTS.get(payload['tool_input']['command'], ('allow', ''))\n"
        "    if kind == 'allow':\n"
        "        return {}\n"
        "    return {'hookSpecificOutput': {'permissionDecision': kind, 'permissionDecisionReason': reason}}\n"
        % verdicts, encoding="utf-8")
    return root


def planted_rewrite_tree(root, rewrites):
    """A `.claude`-shaped directory whose `pre_bash_dispatch.decide` rewrites each command to `rewrites[command]`."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(
        "REWRITES = %r\n"
        "def decide(payload):\n"
        "    command = payload['tool_input']['command']\n"
        "    if command not in REWRITES:\n"
        "        return {}\n"
        "    return {'hookSpecificOutput': {'updatedInput': {'command': REWRITES[command]}}}\n"
        % rewrites, encoding="utf-8")
    return root


def planted_code_tree(root, reason):
    """A `.claude`-shaped directory whose `pre_bash_dispatch.decide` denies every call with the reason the Python
    expression `reason` computes in the judge (`os` and `json` imported)."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(
        "import json, os\n"
        "def decide(payload):\n"
        "    return {'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': %s}}\n"
        % reason, encoding="utf-8")
    return root


HOME_REASON = ("'preflight: Project directory `%s/.config/ai-worker` does not exist (%s) ' % ("
               "os.path.expanduser('~').replace(chr(92), '/'), os.path.expanduser('~')) + {}")


def test_a_reason_naming_its_judge_home_is_not_a_changed_row(tmp_path):
    """Each judge runs with a home of its own, so a reason that names it differs on every run."""
    before = planted_code_tree(tmp_path / "before", HOME_REASON.replace("{}", "'same'"))
    after = planted_code_tree(tmp_path / "after", HOME_REASON.replace("{}", "'same'"))
    calls = [floor_replay.Call("bash sidecar.sh", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert floor_replay.changed_rows(calls, old, new) == []
    assert "<home>/.config/ai-worker" in old[0].reason


def test_a_changed_reason_that_names_the_judge_home_still_reports(tmp_path):
    before = planted_code_tree(tmp_path / "before", HOME_REASON.replace("{}", "'old'"))
    after = planted_code_tree(tmp_path / "after", HOME_REASON.replace("{}", "'new'"))
    calls = [floor_replay.Call("bash sidecar.sh", "/repo", None, None)]
    rows = floor_replay.changed_rows(calls, *floor_replay.judge_trees([before, after], calls))
    assert len(rows) == 1
    assert rows[0]["old"].reason.endswith("old") and rows[0]["new"].reason.endswith("new")


def test_a_relative_tree_still_reads_as_tree(tmp_path):
    """A `--tree` spelled relative to the caller is resolved once, so the judged tree's own path reads as <tree>."""
    before_root, after_root = tmp_path / "before", tmp_path / "after"
    before = planted_code_tree(before_root, repr(before_root.as_posix() + "/hooks"))
    after = planted_code_tree(after_root, repr(after_root.as_posix() + "/hooks"))
    calls = [floor_replay.Call("echo hi", "/repo", None, None)]
    old, new = floor_replay.judge_trees([os.path.relpath(before), os.path.relpath(after)], calls)
    assert floor_replay.changed_rows(calls, old, new) == []
    assert old[0].reason == "<tree>/hooks"


def test_a_stock_replay_prints_no_capacity_claim(tmp_path, monkeypatch):
    """A project with no provider-capacity area ships no plant hook, so its replay plants nothing and the report
    claims nothing about capacity."""
    monkeypatch.setattr(floor_replay, "plant_entry", lambda claude_dir=None: None)  # a project that names no hook
    before = planted_tree(tmp_path / "before", {"echo hi": ("deny", "same")})
    after = planted_tree(tmp_path / "after", {"echo hi": ("deny", "same")})
    calls = [floor_replay.Call("echo hi", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert "capacity" not in floor_replay.replay_report(calls, old, new).lower()


def planted_plant_tree(root):
    """A `.claude`-shaped directory whose floor reads the file its environment names and denies with its text."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(
        "import os\n"
        "def decide(payload):\n"
        "    with open(os.environ['FLOOR_TEST_PLANT'], encoding='utf-8') as handle:\n"
        "        answer = handle.read()\n"
        "    return {'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': answer}}\n",
        encoding="utf-8")
    return root


JUDGED_ADAPTATION = '''\
DEFAULTS = {}


def load(claude_dir):
    return {}
'''


def planted_claude(tmp_path, entry, plant_source=None):
    """A `.claude`-shaped directory carrying the adaptation data a plant entry is read from."""
    claude = tmp_path / "claude"
    skills = claude / "skills" / "project_subsystems"
    skills.mkdir(parents=True)
    (skills / "adaptation.json").write_text(json.dumps({"floor_replay_plant": entry}), encoding="utf-8")
    if plant_source is not None:
        (claude / "tools").mkdir()
        (claude / "tools" / "plant.py").write_text(plant_source, encoding="utf-8")
    return claude


def test_the_plant_entry_comes_from_the_live_adaptation_module(tmp_path, monkeypatch):
    """A judge imports the judged revision's `adaptation` module before it resolves the plant, so the entry must be
    read by the live tool's own `adaptation.py`, never by the module already imported. This is the `--base
    a18ef1ce3` shape: that revision's adaptation.py has no `floor_replay_plant` key."""
    claude = planted_claude(tmp_path, "tools/plant.py", "def replay_plant(home):\n    return None\n")
    judged = tmp_path / "judged"
    judged.mkdir()
    (judged / "adaptation.py").write_text(JUDGED_ADAPTATION, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("adaptation", str(judged / "adaptation.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "adaptation", module)  # what pre_bash_dispatch's import chain leaves behind
    assert floor_replay.plant_entry(claude) == claude / "tools" / "plant.py"


def test_a_configured_plant_that_is_missing_or_broken_fails_at_setup(tmp_path):
    """A project that opts in with a stale path, a module that cannot load or one without the plant contract gets a
    diagnosis before any judge runs; a project that names no hook stays quiet."""
    quiet = tmp_path / "quiet"
    (quiet / "skills" / "project_subsystems").mkdir(parents=True)
    (quiet / "skills" / "project_subsystems" / "adaptation.json").write_text("{}", encoding="utf-8")
    assert floor_replay.plant_hook(quiet) is None

    missing = planted_claude(tmp_path / "missing", "tools/gone.py")
    with pytest.raises(SystemExit) as failure:
        floor_replay.plant_hook(missing)
    assert "gone.py" in str(failure.value)

    broken = planted_claude(tmp_path / "broken", "tools/plant.py", "raise RuntimeError('broken plant')\n")
    with pytest.raises(SystemExit) as failure:
        floor_replay.plant_hook(broken)
    assert "broken plant" in str(failure.value)

    ready = planted_claude(tmp_path / "ready", "tools/plant.py", "def replay_plant(home):\n    return Plant()\n"
                           "class Plant:\n    facts = []\n    def env(self, home):\n        return {}\n")
    assert floor_replay.plant_hook(ready) is not None


def test_a_plant_entry_the_loader_reports_as_invalid_fails_at_setup(tmp_path):
    """Adaptation data that carries the plant key but does not read (a wrong-typed value, an unparseable file) is a
    configured plant the replay cannot find: setup refuses with the loader's reason instead of running unplanted."""
    wrong = planted_claude(tmp_path / "wrong", 5)
    with pytest.raises(SystemExit) as failure:
        floor_replay.plant_hook(wrong)
    assert "floor_replay_plant" in str(failure.value)

    broken = planted_claude(tmp_path / "broken", "tools/plant.py")
    (broken / "skills" / "project_subsystems" / "adaptation.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit) as failure:
        floor_replay.plant_hook(broken)
    assert "adaptation.json" in str(failure.value)


MARKING_PLANT = '''\
import os


class Plant:
    facts = []

    def env(self, home):
        return {}


def replay_plant(home):
    return Plant()


def replay_refresh():
    with open(os.environ["FLOOR_TEST_MARK"], "a", encoding="utf-8") as handle:
        handle.write("x")
'''


def test_the_workers_run_the_plant_the_parent_resolved_even_after_the_setting_changes(tmp_path, monkeypatch):
    """The parent resolves the plant once, at fixture setup, and hands that resolution to each worker: a setting that
    changes after it (here the override moves to a plant that refreshes nothing) never reaches a worker."""
    hook = tmp_path / "plant.py"
    hook.write_text(MARKING_PLANT, encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text(MARKING_PLANT.replace('handle.write("x")', 'handle.write("other")'), encoding="utf-8")
    monkeypatch.setenv("FLOOR_TEST_MARK", str(tmp_path / "mark.txt"))
    reason = "open(os.environ['FLOOR_TEST_MARK'], encoding='utf-8').read()"
    before = planted_code_tree(tmp_path / "before", reason)
    after = planted_code_tree(tmp_path / "after", reason)
    calls = [floor_replay.Call("echo hi", "/repo", None, None)]
    monkeypatch.setattr(floor_replay, "PLANT_HOOK", hook)
    with floor_replay.run_fixture(2) as fixture:
        monkeypatch.setattr(floor_replay, "PLANT_HOOK", other)
        old, new = floor_replay.judge_trees([before, after], calls, fixture=fixture)
    assert old[0].reason.startswith("x") and "other" not in old[0].reason + new[0].reason


def test_timing_runs_the_plant_the_parent_resolved(tmp_path, monkeypatch):
    hook = tmp_path / "plant.py"
    hook.write_text(MARKING_PLANT, encoding="utf-8")
    mark = tmp_path / "mark.txt"
    monkeypatch.setenv("FLOOR_TEST_MARK", str(mark))
    monkeypatch.setenv("FLOOR_TIME_SENTINEL", str(tmp_path / "sentinel.txt"))
    monkeypatch.setattr(floor_replay, "PLANT_HOOK", hook)
    calls = [floor_replay.Call("ls", str(tmp_path), None, None)]
    floor_replay.time_trees([planted_time_tree(tmp_path / "tree")], calls)
    assert mark.read_text(encoding="utf-8") == "x"


NO_CONTRACT_PLANT = '''\
class Plant:
    def env(self, home):
        return {}


def replay_plant(home):
    return Plant()
'''


FIXTURE_FACT_PLANT = '''\
class Plant:
    facts = ["the fixture built this fact"]

    def env(self, home):
        return {}


def replay_plant(home):
    return Plant()


def replay_facts():
    return ["a later read states this instead"]
'''


def test_a_plant_that_breaks_its_contract_fails_at_fixture_setup(tmp_path, monkeypatch):
    hook = tmp_path / "plant.py"
    hook.write_text(NO_CONTRACT_PLANT, encoding="utf-8")
    monkeypatch.setattr(floor_replay, "PLANT_HOOK", hook)
    with pytest.raises(SystemExit) as failure:
        with floor_replay.run_fixture(1):
            pass
    assert str(hook) in str(failure.value)


def test_the_report_carries_the_facts_the_fixture_built(tmp_path, monkeypatch):
    """The run fixture reports what its plant wrote, never a later read of the same source that a concurrent change
    could make disagree with the environment the judges actually ran in."""
    hook = tmp_path / "plant.py"
    hook.write_text(FIXTURE_FACT_PLANT, encoding="utf-8")
    monkeypatch.setattr(floor_replay, "PLANT_HOOK", hook)
    with floor_replay.run_fixture(1) as fixture:
        normalised = floor_replay.normalised_facts(fixture=fixture)
    assert "the fixture built this fact" in " ".join(normalised)
    assert "a later read states this instead" not in " ".join(normalised)


def test_an_optional_plant_hook_supplies_the_environment_and_its_facts(tmp_path, monkeypatch):
    """A project's plant hook plants one template that every judge's home is copied from, supplies each judge's
    environment, and states the facts the report carries. The generic seam only: this file names no project's
    module, and a stock checkout runs these cases with no plant at all."""
    hook = tmp_path / "plant_hook.py"
    hook.write_text(
        "from pathlib import Path\n"
        "FACT = 'the fake plant held its marker fixed'\n"
        "class Plant:\n"
        "    facts = [FACT]\n"
        "    def env(self, home):\n"
        "        return {'FLOOR_TEST_PLANT': str(Path(home) / 'planted.txt')}\n"
        "def replay_plant(home):\n"
        "    (Path(home) / 'planted.txt').write_text('planted', encoding='utf-8')\n"
        "    return Plant()\n"
        "def replay_facts():\n"
        "    return [FACT]\n"
        "def replay_refresh():\n"
        "    pass\n", encoding="utf-8")
    monkeypatch.setattr(floor_replay, "PLANT_HOOK", hook)
    before = planted_plant_tree(tmp_path / "before")
    after = planted_plant_tree(tmp_path / "after")
    calls = [floor_replay.Call("echo hi", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert old == new and old[0].reason == "planted"
    assert "the fake plant held its marker fixed" in floor_replay.replay_report(calls, old, new)


STATE_TREE = '''\
import os
import time
from pathlib import Path

SELF = Path(__file__).resolve().parents[1].name
STATE = Path(os.environ["FLOOR_REPLAY_TEST_STATE"])
MARKERS = Path(os.environ["FLOOR_REPLAY_TEST_MARKERS"])


def decide(payload):
    row = int(payload["tool_input"]["command"].rsplit("-", 1)[1])
    if SELF == "after" and row == 1:
        time.sleep(0.8)  # a batch-mode judge races ahead of this one; a lockstep judge waits for it
    state = STATE.read_text(encoding="utf-8").strip()
    if row == 2:  # the second judge to finish this row flips the state, after both read it
        (MARKERS / SELF).write_text("", encoding="utf-8")
        if all((MARKERS / name).exists() for name in ("before", "after")) and not (MARKERS / "flipped").exists():
            (MARKERS / "flipped").write_text("", encoding="utf-8")
            STATE.write_text("new\\n", encoding="utf-8")
    if state == "old":
        return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "state old"}}
    return {}
'''


def planted_state_tree(root):
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(STATE_TREE, encoding="utf-8")
    return root


def test_a_live_state_read_agrees_when_the_judges_answer_in_lockstep(tmp_path, monkeypatch):
    """A row whose verdict reads live state changes between two parallel passes: the fast judge answers every row
    before the slow one reaches the second. Both judges answer a row before either takes the next, so both read
    the state the row was sent with, and the row agrees."""
    state = tmp_path / "state.txt"
    state.write_text("old\n", encoding="utf-8")
    markers = tmp_path / "markers"
    markers.mkdir()
    monkeypatch.setenv("FLOOR_REPLAY_TEST_STATE", str(state))
    monkeypatch.setenv("FLOOR_REPLAY_TEST_MARKERS", str(markers))
    before = planted_state_tree(tmp_path / "before")
    after = planted_state_tree(tmp_path / "after")
    calls = [floor_replay.Call("row-%d" % row, "/repo", None, None) for row in (1, 2, 3)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert [result.kind for result in new] == ["deny", "deny", "allow"]
    assert floor_replay.changed_rows(calls, old, new) == []


INDEX_TREE = '''\
import os
import subprocess
import time
from pathlib import Path

import _git_run

SELF = Path(__file__).resolve().parents[1].name
ROOT = os.environ["CLAUDE_PROJECT_DIR"]


def listing():
    return _git_run.run(["ls-files", "--stage"], cwd=ROOT).text


def decide(payload):
    if SELF == "after":
        time.sleep(0.3)  # a batch-mode judge reads the live index before this write lands
        if not (Path(ROOT) / "late.txt").exists():
            (Path(ROOT) / "late.txt").write_text("late\\n", encoding="utf-8")
            env = {name: value for name, value in os.environ.items() if name != "GIT_INDEX_FILE"}
            subprocess.run(["git", "-C", ROOT, "add", "late.txt"], env=env, check=True)
    return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": listing()}}
'''


def planted_index_tree(root):
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(INDEX_TREE, encoding="utf-8")
    return root


def test_both_judges_read_the_index_as_it_stood_at_start(tmp_path, monkeypatch):
    """A commit-index verdict reads the index: both judges read one copy of it, taken when the run started, so a
    write that lands while the run is in flight cannot make the two sides differ."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git("init", "-q")
    (repo / "seed.txt").write_text("seed\n", encoding="utf-8")
    git("add", "-A")
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    before = planted_index_tree(tmp_path / "before")
    after = planted_index_tree(tmp_path / "after")
    calls = [floor_replay.Call("git add late.txt && git commit -m late", str(repo), None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert floor_replay.changed_rows(calls, old, new) == []
    assert "late.txt" in git("ls-files").stdout.decode()  # the live index did move while the run was in flight


OTHER_INDEX_TREE = '''import os

import _git_run


def decide(payload):
    cwd = payload.get("cwd") or os.environ["CLAUDE_PROJECT_DIR"]
    done = _git_run.run(["ls-files", "--stage"], cwd=cwd)
    return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": done.text}}
'''


def planted_other_index_tree(root):
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(OTHER_INDEX_TREE, encoding="utf-8")
    return root


def test_a_call_in_another_checkout_reads_its_own_index(tmp_path, monkeypatch):
    """The fixed index is this checkout's: a call recorded in another checkout reads that repository's own index,
    which the replay cannot hold still, rather than this checkout's snapshot."""
    repos = {"checkout": "checkout.txt", "other": "other.txt"}
    for name, staged in repos.items():
        repo = tmp_path / name
        repo.mkdir()
        git = lambda *args, repo=repo: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        git("init", "-q")
        (repo / staged).write_text("staged\n", encoding="utf-8")
        git("add", "-A")
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(tmp_path / "checkout"))
    before = planted_other_index_tree(tmp_path / "before")
    after = planted_other_index_tree(tmp_path / "after")
    calls = [floor_replay.Call("git status", str(tmp_path / "other"), None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert old == new
    assert "other.txt" in old[0].reason and "checkout.txt" not in old[0].reason


def test_a_call_in_a_linked_worktree_reads_that_worktrees_own_index(tmp_path, monkeypatch):
    """A row recorded in a linked worktree under the checkout is inside it by path, but its index is the worktree's
    own: both judges read the worktree's staged entries, never the checkout's run-start snapshot."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)
    (repo / "checkout.txt").write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed"],
                   check=True, capture_output=True)
    worktree = repo / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(worktree), "-b", "linked"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(worktree), "rm", "-q", "--cached", "checkout.txt"], check=True,
                   capture_output=True)
    (worktree / "linked.txt").write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(worktree), "add", "linked.txt"], check=True, capture_output=True)
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    before = planted_other_index_tree(tmp_path / "before")
    after = planted_other_index_tree(tmp_path / "after")
    calls = [floor_replay.Call("git status", str(worktree), None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert old == new
    assert "linked.txt" in old[0].reason and "checkout.txt" not in old[0].reason


SELECT_TREE = '''import _git_run


def decide(payload):
    _git_run.run(["ls-files"], cwd=payload.get("cwd"))
    return {}
'''


def planted_select_tree(root):
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(SELECT_TREE, encoding="utf-8")
    return root


def test_each_read_resolves_its_index_against_the_checkout_whatever_an_earlier_row_read(tmp_path, monkeypatch):
    """Each git read decides its own index from its target: the checkout root, then a subdirectory of the same
    checkout, then a linked worktree, each resolved correctly whatever the previous read set. A subdirectory after
    the root used to inherit the planted override Git then reported for it, and read the live index instead of the
    run-start copy. The report counts the rows by the index each read recorded."""
    repo = committed_repo(tmp_path / "checkout")
    subdir = repo / "sub"
    subdir.mkdir()
    worktree = repo / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(worktree), "-b", "linked"],
                   check=True, capture_output=True)
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    tree = planted_select_tree(tmp_path / "tree")
    calls = [floor_replay.Call("echo root", str(repo), None, None),
             floor_replay.Call("echo sub", str(subdir), None, None),
             floor_replay.Call("echo linked", str(worktree), None, None)]
    results = floor_replay.judge_trees([tree], calls)[0]
    assert [result.reads[0].index for result in results] == ["snapshot", "snapshot", "live"]
    totals = floor_replay.replay_totals(calls, results, results)
    assert (totals["snapshot_index_rows"], totals["live_index_rows"]) == (2, 1), totals


def test_the_replay_refuses_a_tree_without_the_git_run_seam(tmp_path):
    """The index a judge reads is substituted at each `_git_run.run` read, so a revision without that seam cannot read
    the run-start copy: the run stops naming it rather than reading the live index unannounced."""
    bare = tmp_path / "bare" / "hooks"
    bare.mkdir(parents=True)
    (bare / "pre_bash_dispatch.py").write_text("def decide(payload):\n    return {}\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="_git_run"):
        floor_replay.judge_trees([tmp_path / "bare"], [floor_replay.Call("echo hi", str(tmp_path), None, None)])


def planted_reading_tree(root, target, rewrite=None):
    """A `.claude`-shaped directory whose floor reads `target` through its own `_git_run.run` and denies with the
    answer; `rewrite` makes it write that text to `target` once the other judge has read it (each leaves
    `<target>.read`), so the two answers differ whatever the load."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "_git_run.py").write_text(
        "from types import SimpleNamespace\n"
        "def run(args, **kwargs):\n"
        "    with open(args[0], 'rb') as handle:\n"
        "        data = handle.read()\n"
        "    return SimpleNamespace(returncode=0, stdout=data, stderr=b'')\n", encoding="utf-8")
    mutate = ""
    if rewrite is not None:
        mutate = ("    import os, time\n"
                  "    for _ in range(300):\n"
                  "        if os.path.exists(%r):\n"
                  "            break\n"
                  "        time.sleep(0.05)\n"
                  "    with open(%r, 'w', encoding='utf-8') as handle:\n"
                  "        handle.write(%r)\n" % (str(target) + ".read", str(target), rewrite))
    (hooks / "pre_bash_dispatch.py").write_text(
        "import _git_run\n"
        "def decide(payload):\n"
        + mutate +
        "    answer = _git_run.run([%r]).stdout.decode()\n" % str(target) +
        "    open(%r, 'w').close()\n" % (str(target) + ".read") +
        "    return {'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': answer}}\n",
        encoding="utf-8")
    return root


def test_a_changed_row_names_the_read_only_one_side_made(tmp_path):
    """A read one judge made and the other did not is a code difference, and the report names it."""
    old_state, new_state = tmp_path / "old.txt", tmp_path / "new.txt"
    old_state.write_text("old\n", encoding="utf-8")
    new_state.write_text("new\n", encoding="utf-8")
    before = planted_reading_tree(tmp_path / "before", old_state)
    after = planted_reading_tree(tmp_path / "after", new_state)
    calls = [floor_replay.Call("judge", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    report = floor_replay.replay_report(calls, old, new)
    assert "read only before: %s" % old_state in report
    assert "read only after: %s" % new_state in report


def test_a_read_whose_answer_differed_is_named(tmp_path):
    """A read both judges made whose answer differed is the live state that carried the difference, and the report
    names it with both answers."""
    state = tmp_path / "state.txt"
    state.write_text("before\n", encoding="utf-8")
    before = planted_reading_tree(tmp_path / "before", state)
    after = planted_reading_tree(tmp_path / "after", state, rewrite="after\n")
    calls = [floor_replay.Call("judge", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    evidence = floor_replay.read_evidence(old[0], new[0])
    assert [item["read"] for item in evidence["differing"]] == [str(state)]
    assert not evidence["shared"] and not evidence["only_before"] and not evidence["only_after"]
    report = floor_replay.replay_report(calls, old, new)
    assert "read differs: %s (before 0 " % state in report


def test_a_rewrite_that_moves_its_command_text_is_a_changed_row(tmp_path):
    command = "git add x && git commit -m m"
    before = planted_rewrite_tree(tmp_path / "before", {command: "git commit -m m -- x"})
    after = planted_rewrite_tree(tmp_path / "after", {command: "git commit -m m -- x y"})
    calls = [floor_replay.Call(command, "/repo", None, None)]
    rows = floor_replay.changed_rows(calls, floor_replay.judge_tree(before, calls),
                                     floor_replay.judge_tree(after, calls))
    assert len(rows) == 1
    assert "git commit -m m -- x" in rows[0]["old"].reason and "git commit -m m -- x y" in rows[0]["new"].reason


def test_a_rewrite_naming_its_own_tree_path_is_not_a_changed_row(tmp_path):
    """Each tree's rewrite names the tree it runs from; the same rewrite from two locations is no change."""
    before_root, after_root = tmp_path / "before", tmp_path / "after"
    command = "python3 tools/run_wait.py x"
    before = planted_rewrite_tree(before_root, {command: "python3 %s/tools/run_wait.py x" % before_root.as_posix()})
    after = planted_rewrite_tree(after_root, {command: "python3 %s/tools/run_wait.py x" % after_root.as_posix()})
    calls = [floor_replay.Call(command, "/repo", None, None)]
    assert floor_replay.changed_rows(calls, floor_replay.judge_tree(before, calls),
                                     floor_replay.judge_tree(after, calls)) == []


def test_a_rewrite_naming_the_checkout_harness_is_the_same_decision_as_its_own_tree(tmp_path):
    """A judge names the checkout's `.claude` (CLAUDE_PROJECT_DIR) as well as its own tree: a base copy naming its own
    tree and the current tree naming the checkout are one decision."""
    checkout_claude = (Path(floor_replay.harness_root()) / ".claude").as_posix()
    command = "python3 tools/run_wait.py x"
    before_root = (tmp_path / "before").as_posix()
    before = planted_rewrite_tree(tmp_path / "before", {command: "python3 %s/tools/run_wait.py x" % before_root})
    after = planted_rewrite_tree(tmp_path / "after", {command: "python3 %s/tools/run_wait.py x" % checkout_claude})
    calls = [floor_replay.Call(command, "/repo", None, None)]
    assert floor_replay.changed_rows(calls, floor_replay.judge_tree(before, calls),
                                     floor_replay.judge_tree(after, calls)) == []


def test_replay_pairs_both_trees_verdicts_and_reasons(tmp_path):
    before = planted_tree(tmp_path / "before", {"echo hi": ("deny", "reason before"),
                                                "ls": ("allow", "")})
    after = planted_tree(tmp_path / "after", {"echo hi": ("deny", "reason after"),
                                              "ls": ("deny", "blocked after")})
    calls = [floor_replay.Call("echo hi", "/repo", None, None), floor_replay.Call("ls", "/repo", None, None),
             floor_replay.Call("true", "/repo", None, None)]
    old, new = floor_replay.judge_tree(before, calls), floor_replay.judge_tree(after, calls)
    assert [result.kind for result in old] == ["deny", "allow", "allow"]
    totals = floor_replay.replay_totals(calls, old, new)
    assert (totals["calls"], totals["unchanged"], totals["changed"]) == (3, 1, 2)
    assert totals["before"] == {"allow": 2, "deny": 1} and totals["after"] == {"allow": 1, "deny": 2}
    assert totals["moves"] == {"allow->deny": 1, "reason-only": 1}
    assert "allow->deny" in floor_replay.replay_report(calls, old, new)


def test_a_literal_cd_or_git_C_target_missing_on_disk_is_named(tmp_path):
    present, gone = tmp_path.as_posix(), (tmp_path / "gone").as_posix()
    assert floor_replay.absent_targets(floor_replay.Call(f'cd "{gone}" && git status', present, None, None)) == [gone]
    assert floor_replay.absent_targets(floor_replay.Call(f"git -C {gone} status", present, None, None)) == [gone]
    assert floor_replay.absent_targets(floor_replay.Call(f"cd {present} && ls", "/x", None, None)) == []
    assert floor_replay.absent_targets(floor_replay.Call("ls", present, None, None)) == []
    assert floor_replay.absent_targets(floor_replay.Call(f'cd /d "{gone}" && ls', present, None, None)) == [gone]
    assert floor_replay.absent_targets(floor_replay.Call(f"cd /d {present} && ls", "/x", None, None)) == []
    assert floor_replay.absent_targets(floor_replay.Call("cd %~dp0 && ls", present, None, None)) == []


def test_a_changed_row_carries_its_absent_targets(tmp_path):
    present, gone = tmp_path.as_posix(), (tmp_path / "gone").as_posix()
    gone_call = f'cd "{gone}" && ls'
    before = planted_tree(tmp_path / "before", {gone_call: ("deny", "old"), "ls": ("deny", "old")})
    after = planted_tree(tmp_path / "after", {gone_call: ("deny", "new"), "ls": ("deny", "new")})
    calls = [floor_replay.Call(gone_call, present, None, None), floor_replay.Call("ls", present, None, None)]
    rows = floor_replay.changed_rows(calls, floor_replay.judge_tree(before, calls),
                                     floor_replay.judge_tree(after, calls))
    assert [(row["call"].command, row["absent"]) for row in rows] == [(gone_call, [gone]), ("ls", [])]


def test_an_advisory_on_an_allow_is_not_a_changed_row():
    assert not floor_replay._changed(floor_replay.Result("allow", ""),
                                     floor_replay.Result("allow", "[note] context"))
    assert floor_replay._changed(floor_replay.Result("deny", "a"), floor_replay.Result("deny", "b"))
    assert floor_replay._changed(floor_replay.Result("allow", ""), floor_replay.Result("deny", "b"))


def test_the_judge_row_names_the_call_and_omits_the_session_by_default():
    call = floor_replay.Call("echo hi", "/repo", "/t.jsonl", "s1")
    assert json.loads(floor_replay._judge_row(call, False)) == {"command": "echo hi", "cwd": "/repo",
                                                                "permission_mode": "auto"}
    row = json.loads(floor_replay._judge_row(call, True))
    assert (row["transcript_path"], row["session_id"]) == ("/t.jsonl", "s1")
    assert "index" not in row


def test_the_real_floor_denies_a_delete_outside_the_project(tmp_path):
    results = floor_replay.judge_tree(REAL_TREE, [floor_replay.Call("rm -rf /", tmp_path.as_posix(), None, None)])
    assert [result.kind for result in results] == ["deny"]


def test_the_real_floor_allows_a_read_only_command(tmp_path):
    results = floor_replay.judge_tree(REAL_TREE, [floor_replay.Call("git status", tmp_path.as_posix(), None, None)])
    assert [result.kind for result in results] == ["allow"]


def test_a_tree_without_the_floor_memo_still_judges(tmp_path):
    tree = planted_tree(tmp_path / "tree", {"echo hi": ("deny", "blocked")})
    assert floor_replay.judge_tree(tree, [floor_replay.Call("echo hi", "/repo", None, None)]) == [
        floor_replay.Result("deny", "blocked")]


def test_a_revision_resolves_to_its_full_sha(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                                       text=True).stdout.strip()
    git("init", "-q")
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed")
    full = git("rev-parse", "HEAD")
    assert floor_replay.resolve_rev(repo, "HEAD") == full
    assert floor_replay.resolve_rev(repo, full[:9]) == full


def test_revision_tree_carries_the_committed_harness(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude" / "hooks").mkdir(parents=True)
    (repo / ".claude" / "hooks" / "marker.py").write_text("MARK = 1\n", encoding="utf-8")
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed")
    tree = floor_replay.revision_tree(repo, "HEAD", scratch=tmp_path / "scratch")
    assert (tree / "hooks" / "marker.py").read_text(encoding="utf-8") == "MARK = 1\n"


def test_a_revision_tree_sits_outside_the_checkout_so_a_killed_run_leaves_no_pointer_in_its_scratch(tmp_path,
                                                                                                    monkeypatch):
    """The tree carries a `.git` pointer at its root. A run killed before its cleanup left that tree in the
    checkout's scratch, where the delete floor read it as a nested worktree. The default root is the OS temp dir."""
    repo = tmp_path / "repo"
    (repo / ".claude" / "hooks").mkdir(parents=True)
    (repo / ".claude" / "hooks" / "marker.py").write_text("MARK = 1\n", encoding="utf-8")
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed")
    (tmp_path / "os_temp").mkdir()
    monkeypatch.setattr(floor_replay.tempfile, "tempdir", str(tmp_path / "os_temp"))
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    tree = floor_replay.revision_tree(repo, "HEAD")
    try:
        assert (tree / "hooks" / "marker.py").is_file() and (tree.parent / ".git").is_file()
        assert repo.resolve() not in tree.resolve().parents
        assert not list((repo / ".claude").glob("scratch/floor_replay_*"))
    finally:
        shutil.rmtree(tree.parent, ignore_errors=True)


def test_a_revision_tree_that_cannot_name_the_git_dir_refuses(tmp_path, monkeypatch):
    """The archived tree carries the live checkout's identity, so a run that cannot name its git directory refuses
    with the reason, as it refuses an archive it cannot build, instead of judging without the identity."""
    repo = tmp_path / "repo"
    (repo / ".claude" / "hooks").mkdir(parents=True)
    (repo / ".claude" / "hooks" / "marker.py").write_text("MARK = 1\n", encoding="utf-8")
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed")
    monkeypatch.setattr(floor_replay, "checkout_pointer", lambda repo, root: False)
    with pytest.raises(SystemExit) as failure:
        floor_replay.revision_tree(repo, "HEAD", scratch=tmp_path / "scratch")
    assert str(repo) in str(failure.value)


def test_an_archived_tree_resolves_the_live_checkouts_identity(tmp_path):
    """An archived revision's router must derive the same checkout identity as the live router. `revision_tree`
    gives the archive the live checkout's `.git`, so `run_call_router._main_root` (which defers to
    `_checkout_root.main_checkout_root` whenever `MAIN/.git` is a file) answers the same for the archive, the
    checkout and a linked worktree of it."""
    hooks = Path(__file__).resolve().parents[1] / "hooks"
    sys.path.insert(0, str(hooks))
    import run_call_router
    repo = tmp_path / "repo"
    (repo / ".claude" / "hooks").mkdir(parents=True)
    (repo / ".claude" / "hooks" / "marker.py").write_text("MARK = 1\n", encoding="utf-8")
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed")
    worktree = tmp_path / "linked"
    git("worktree", "add", "-q", str(worktree), "-b", "linked")
    archive = floor_replay.revision_tree(repo, "HEAD", scratch=tmp_path / "scratch")
    archive_root = archive.parent

    def main_root(where):
        run_call_router.MAIN = Path(where)
        run_call_router._MAIN_ROOT = None
        return Path(run_call_router._main_root()).resolve()
    live = main_root(repo)
    assert main_root(worktree) == live
    assert main_root(archive_root) == live


TIME_GUARD = '''import os
import subprocess
import time

import _git_run


def check(payload):
    cwd = payload.get("cwd")
    staged = _git_run.run(["ls-files"], cwd=cwd).text.split()
    live = {name: value for name, value in os.environ.items() if name != "GIT_INDEX_FILE"}
    flag = os.environ.get("FLOOR_TIME_LATE")
    if flag and not os.path.exists(flag):  # one write to the live index, after the first read
        open(flag, "w").close()
        subprocess.run(["git", "-C", cwd, "add", "-A"], env=live, check=False, capture_output=True)
    with open(os.environ["FLOOR_TIME_SENTINEL"], "a", encoding="utf-8") as handle:
        handle.write("%s\\t%s\\n" % (cwd or "", ",".join(sorted(staged))))
    check_bash_command(payload["tool_input"]["command"], payload.get("cwd"))
    _names_git(payload["tool_input"]["command"], payload.get("cwd"))  # the Git phase's entry gate
    return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "timed"}}


def check_bash_command(command, cwd=None):
    time.sleep(0.02)
    return False, ""


def _names_git(command, cwd=None):
    return "git" in command
'''


def planted_time_tree(root):
    """A `.claude`-shaped directory whose guard entry records its environment and the delete slice it runs."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "dangerous_shell_guard.py").write_text(TIME_GUARD, encoding="utf-8")
    return root


def test_timing_drives_the_floor_entry_with_the_replay_fixture(tmp_path, monkeypatch):
    """Timing calls the guard entry the hook runs, with the fixture the judges get: a read in the checkout answers
    from the run-start index copy even after the live index moved, and a call in another repository reads its own
    index."""
    repo, other = tmp_path / "repo", tmp_path / "other"
    for name, staged in ((repo, "checkout.txt"), (other, "other.txt")):
        name.mkdir()
        subprocess.run(["git", "-C", str(name), "init", "-q"], check=True, capture_output=True)
        (name / staged).write_text("staged\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(name), "add", "-A"], check=True, capture_output=True)
    (repo / "late.txt").write_text("late\n", encoding="utf-8")  # the guard entry stages it live after its first read
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    sentinel = tmp_path / "sentinel.txt"
    monkeypatch.setenv("FLOOR_TIME_SENTINEL", str(sentinel))
    monkeypatch.setenv("FLOOR_TIME_LATE", str(tmp_path / "late.flag"))
    tree = planted_time_tree(tmp_path / "tree")
    calls = [floor_replay.Call("git status", str(repo), None, None),
             floor_replay.Call("git status", str(other), None, None),
             floor_replay.Call("ls", str(repo), None, None)]
    timings = floor_replay.time_trees([tree], calls)[0]
    staged = [line.split("\t") for line in sentinel.read_text(encoding="utf-8").splitlines()]
    assert staged == [[str(repo), "checkout.txt"], [str(other), "other.txt"], [str(repo), "checkout.txt"]]
    assert timings[0]["git"] is True and timings[1]["git"] is True
    assert timings[2]["git"] is False                     # the gate's answer decides, not that it ran
    assert timings[0]["delete_ms"] >= 15 and timings[0]["full_ms"] >= timings[0]["delete_ms"]


def committed_repo(path, name="checkout.txt"):
    """A git repository at `path` holding one staged, committed file, so it has an index."""
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True, capture_output=True)
    (path / name).write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed"],
                   check=True, capture_output=True)
    return path


def test_the_report_describes_the_snapshot_the_run_judged_not_the_index_on_disk_later(tmp_path, monkeypatch):
    """Presence is stored on the fixture at setup: an index that disappears after the run still reads
    as the run-start copy it judged with, and one that appears after a run with none still reads as absent."""
    repo = committed_repo(tmp_path / "with")
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    calls = [floor_replay.Call("git status", str(repo), None, None)]
    with floor_replay.run_fixture(1) as fixture:
        pass
    (repo / ".git" / "index").unlink()
    facts = floor_replay.normalised_facts(repo, fixture=fixture)
    assert floor_replay.INDEX_FACT in facts, facts
    assert floor_replay.NO_INDEX_FACT not in facts

    bare = tmp_path / "bare"
    bare.mkdir()
    subprocess.run(["git", "-C", str(bare), "init", "-q"], check=True, capture_output=True)
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(bare))
    with floor_replay.run_fixture(1) as empty:
        pass
    (bare / "late.txt").write_text("late\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(bare), "add", "-A"], check=True, capture_output=True)
    facts = floor_replay.normalised_facts(bare, fixture=empty)
    assert floor_replay.NO_INDEX_FACT in facts, facts




def two_login_stores(tmp_path):
    """One project's transcript store under two logins, each holding calls the other lacks."""
    import re
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    home, second = tmp_path / "home", tmp_path / "second"
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    for store, tag in ((home / ".claude" / "projects" / slug, "primary"), (second / "projects" / slug, "secondary")):
        store.mkdir(parents=True)
        (store / "s.jsonl").write_text(
            "".join(json.dumps(row("%s call %d" % (tag, n), "/repo")) + "\n" for n in range(3)), encoding="utf-8")
    return root, home, second


def test_a_bounded_replay_selects_the_same_rows_under_both_login_orders(tmp_path, monkeypatch):
    """Both logins are declared, so each session finds both stores; the session's own login only changes which one the
    lookup lists first."""
    root, home, second = two_login_stores(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    import model_registry
    monkeypatch.setattr(model_registry, "login_dirs", lambda data=None: [str(home / ".claude"), str(second)])
    picked = []
    for config in (None, str(second)):
        if config is None:
            monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", config)
        extraction = floor_replay.extract(floor_replay.transcript_stores(root))
        picked.append(([call.command for call in extraction.calls[:2]], extraction.read))
    assert len(extraction.calls) == 6
    assert picked[0] == picked[1], picked


def test_stdout_and_json_name_the_stores_the_extraction_requested_and_scanned(tmp_path, monkeypatch, capsys):
    """Both outputs read one extraction record: a store that cannot be listed is requested and never scanned, and the
    JSON keeps those apart where stdout names only what was scanned."""
    repo = committed_repo(tmp_path / "repo")
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    (good / "s.jsonl").write_text(json.dumps(row("echo hi", str(repo))) + "\n", encoding="utf-8")
    listed = Path.rglob

    def rglob(self, pattern, *args, **kwargs):
        if self == bad:
            raise OSError("unlistable")
        return listed(self, pattern, *args, **kwargs)
    monkeypatch.setattr(Path, "rglob", rglob)
    tree = planted_tree(tmp_path / "tree", {})
    out = tmp_path / "out.json"
    floor_replay.main(["--store", str(bad), "--store", str(good), "--base-tree", str(tree), "--tree", str(tree),
                       "--json", str(out)])
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["stores_requested"] == sorted([str(bad), str(good)], key=os.path.normcase)
    assert data["stores_scanned"] == [str(good)]
    assert "stores" not in data
    stdout = capsys.readouterr().out
    assert "from 1 stores read (%s)" % good in stdout




def test_transcript_discovery_runs_with_the_provider_registry_absent(tmp_path, monkeypatch):
    """Replay and timing find the transcript stores through the core login seam: with `model_registry` and
    `session_digest` unimportable, the checkout's store under each core login is still found."""
    import re
    root, home, second = two_login_stores(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(second))
    for name in ("model_registry", "session_digest"):
        monkeypatch.setitem(sys.modules, name, None)
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    stores = floor_replay.transcript_stores(root)
    assert set(stores) == {home / ".claude" / "projects" / slug, second / "projects" / slug}


def test_replay_discovers_declared_logins_deterministically_with_provider_registry_absent(tmp_path, monkeypatch):
    """With the provider registry plugin absent, core's declared login inventory still yields the same stores and
    bounded replay selection whichever login runs the replay (CLAUDE_CONFIG_DIR unset vs set to the alternate login)."""
    root, home, second = two_login_stores(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HARNESS_DECLARED_LOGINS", os.pathsep.join([str(home / ".claude"), str(second)]))
    monkeypatch.setitem(sys.modules, "model_registry", None)
    picked = []
    for config in (None, str(second)):
        if config is None:
            monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", config)
        extraction = floor_replay.extract(floor_replay.transcript_stores(root))
        picked.append((len(extraction.calls), [call.command for call in extraction.calls[:2]], extraction.read))
    assert picked[0][0] == 6 and picked[1][0] == 6, picked
    assert picked[0] == picked[1], picked




def test_time_stream_gets_each_rows_readings_from_the_per_row_memo(tmp_path, monkeypatch):
    """Per-row freshness is the memo the timer opens for every row, not a cache the guard module holds: the guard's
    git layer is entered once per row."""
    hooks = tmp_path / "tree" / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "_git_commit.py").write_text(
        "import contextlib, os\n"
        "@contextlib.contextmanager\n"
        "def memoized():\n"
        "    with open(os.environ['FLOOR_MEMO_SENTINEL'], 'a') as handle:\n"
        "        handle.write('row\\n')\n"
        "    yield\n", encoding="utf-8")
    (hooks / "dangerous_shell_guard.py").write_text("import _git_commit\n" + TIME_GUARD, encoding="utf-8")
    sentinel = tmp_path / "memo.txt"
    monkeypatch.setenv("FLOOR_MEMO_SENTINEL", str(sentinel))
    monkeypatch.setenv("FLOOR_TIME_SENTINEL", str(tmp_path / "time.txt"))
    monkeypatch.setenv("FLOOR_TIME_LATE", str(tmp_path / "late.flag"))
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(tmp_path))
    calls = [floor_replay.Call("ls", str(tmp_path), None, None)] * 3
    floor_replay.time_trees([tmp_path / "tree"], calls)
    assert sentinel.read_text(encoding="utf-8").splitlines() == ["row"] * 3


def planted_git_run_index_tree(root, targets):
    """A `.claude`-shaped directory carrying the real `_git_run.py` whose `pre_bash_dispatch.decide` queries git
    through `_git_run.run` for each named scenario."""
    import shutil
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    shutil.copyfile(REAL_TREE / "hooks" / "_git_run.py", hooks / "_git_run.py")
    (hooks / "pre_bash_dispatch.py").write_text(
        "import _git_run\n"
        "TARGETS = %r\n"
        "def decide(payload):\n"
        "    spec = TARGETS[payload['tool_input']['command']]\n"
        "    args = spec['args']\n"
        "    kwargs = {}\n"
        "    if 'cwd' in spec:\n"
        "        kwargs['cwd'] = spec['cwd']\n"
        "    if 'prefix' in spec:\n"
        "        kwargs['prefix'] = tuple(spec['prefix'])\n"
        "    if 'env' in spec:\n"
        "        kwargs['env'] = dict(spec['env'])\n"
        "    res = _git_run.run(args, **kwargs)\n"
        "    return {'hookSpecificOutput': {'permissionDecision': 'deny',\n"
        "                                   'permissionDecisionReason': res.text.strip()}}\n"
        % targets, encoding="utf-8")
    return root


def test_git_read_targeting_another_worktree_reads_that_worktrees_index_and_reports_live_state(tmp_path, monkeypatch):
    """Index snapshot substitution happens at the `_git_run.run` boundary by the git read's resolved index, not by the
    shell's starting cwd:
    - a git read targeting a linked worktree from the main checkout reads the worktree's live index and is reported;
    - a git read targeting the main checkout from a linked worktree reads the run-start snapshot;
    - an explicit `GIT_INDEX_FILE` override in `env` stays intact;
    - `rev-parse --git-path index` returns the repo's real index path, not the snapshot copy."""
    repo = committed_repo(tmp_path / "checkout")
    worktree = tmp_path / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(worktree), "-b", "linked"],
                   check=True, capture_output=True)
    (repo / "main_staged.txt").write_text("main\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "main_staged.txt"], check=True, capture_output=True)
    (worktree / "linked_staged.txt").write_text("linked\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(worktree), "add", "linked_staged.txt"], check=True, capture_output=True)
    custom_idx = tmp_path / "custom.idx"
    (repo / "custom_staged.txt").write_text("custom\n", encoding="utf-8")
    custom_env = dict(os.environ, GIT_INDEX_FILE=str(custom_idx))
    subprocess.run(["git", "-C", str(repo), "read-tree", "HEAD"], check=True, capture_output=True, env=custom_env)
    subprocess.run(["git", "-C", str(repo), "add", "custom_staged.txt"], check=True, capture_output=True, env=custom_env)

    targets = {
        "from-main-to-linked-cwd": {"args": ["diff", "--cached", "--name-only"], "cwd": str(worktree)},
        "from-main-to-linked-dash-C": {"args": ["diff", "--cached", "--name-only"], "cwd": str(repo),
                                       "prefix": ["-C", str(worktree)]},
        "from-linked-to-main": {"args": ["diff", "--cached", "--name-only"], "cwd": str(repo)},
        "explicit-index": {"args": ["diff", "--cached", "--name-only"], "cwd": str(repo),
                           "env": {"GIT_INDEX_FILE": str(custom_idx)}},
        "git-path-index": {"args": ["rev-parse", "--git-path", "index"], "cwd": str(repo)},
    }
    calls = [
        floor_replay.Call("from-main-to-linked-cwd", str(repo), None, None),
        floor_replay.Call("from-main-to-linked-dash-C", str(repo), None, None),
        floor_replay.Call("from-linked-to-main", str(worktree), None, None),
        floor_replay.Call("explicit-index", str(repo), None, None),
        floor_replay.Call("git-path-index", str(repo), None, None),
    ]
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    before = planted_git_run_index_tree(tmp_path / "before", targets)
    after = planted_git_run_index_tree(tmp_path / "after", targets)
    with floor_replay.run_fixture(2) as fixture:
        # Mutate main's live index AFTER run_fixture took the snapshot: `from-linked-to-main` must still see snapshot.
        (repo / "late.txt").write_text("late\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "late.txt"], check=True, capture_output=True)
        old, new = floor_replay.judge_trees([before, after], calls, fixture=fixture)
    assert old[0].reason == "linked_staged.txt", f"expected linked_staged.txt, got {old[0].reason!r}"
    assert old[1].reason == "linked_staged.txt", f"expected linked_staged.txt via -C, got {old[1].reason!r}"
    assert old[2].reason == "main_staged.txt", f"expected snapshot main_staged.txt, got {old[2].reason!r}"
    assert old[3].reason == "custom_staged.txt", f"expected explicit custom_staged.txt, got {old[3].reason!r}"
    assert Path(old[4].reason).name == "index" and ".claude" not in old[4].reason.replace("\\", "/"), old[4].reason
    assert old == new
    totals = floor_replay.replay_totals(calls, old, new)
    assert totals["live_index_rows"] == 2, totals
    assert totals["snapshot_index_rows"] == 1, totals
    report = floor_replay.replay_report(calls, old, new, floor_replay.normalised_facts(repo, fixture=fixture))
    assert "calls reading a live index: 2" in report, report
    assert "calls reading the run-start index: 1" in report, report


def planted_mode_tree(root, verdicts):
    """A `.claude`-shaped directory whose `pre_bash_dispatch.decide` answers by the payload's `permission_mode`:
    `verdicts[mode]` is the kind a call gets in that mode (a payload with no mode takes `none`)."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    add_git_run(hooks)
    (hooks / "pre_bash_dispatch.py").write_text(
        "VERDICTS = %r\n"
        "def decide(payload):\n"
        "    kind = VERDICTS.get(payload.get('permission_mode') or 'none', 'allow')\n"
        "    if kind == 'allow':\n"
        "        return {}\n"
        "    return {'hookSpecificOutput': {'permissionDecision': kind, 'permissionDecisionReason': 'in ' + str(payload.get('permission_mode'))}}\n"
        % verdicts, encoding="utf-8")
    return root


def mode_row(mode):
    return {"type": "user", "permissionMode": mode, "message": {"role": "user", "content": "a prompt"}}


def test_extract_reads_each_calls_recorded_mode_from_its_own_transcript(tmp_path):
    """A transcript's `permissionMode` rows set the mode of the calls after them (a later row changes it), and none
    recorded yet leaves the call with no mode: another transcript's mode never reaches it."""
    store = tmp_path / "store"
    store.mkdir()
    first = [row("echo before", "/repo"), mode_row("default"), row("echo default", "/repo"), mode_row("plan"),
             row("echo plan", "/repo")]
    (store / "a.jsonl").write_text("".join(json.dumps(one) + "\n" for one in first), encoding="utf-8")
    (store / "b.jsonl").write_text(json.dumps(row("echo other", "/repo")) + "\n", encoding="utf-8")
    modes = {call.command: call.mode for call in floor_replay.extract([store]).calls}
    assert modes == {"echo before": None, "echo default": "default", "echo plan": "plan", "echo other": None}


def test_the_same_command_in_two_modes_is_two_calls(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    rows = [row("rm -rf x", "/repo"), mode_row("default"), row("rm -rf x", "/repo")]
    (store / "a.jsonl").write_text("".join(json.dumps(one) + "\n" for one in rows), encoding="utf-8")
    assert [call.mode for call in floor_replay.extract([store]).calls] == [None, "default"]


def test_each_call_is_judged_in_the_mode_it_ran_in_and_in_auto_when_none_is_recorded(tmp_path):
    """The verdict depends on the mode (the floor's consent route does), so a replay that sent no mode judged every
    call on the no-mode branch and never showed what `auto` decides."""
    before = planted_mode_tree(tmp_path / "before", {"auto": "ask", "default": "deny"})
    after = planted_mode_tree(tmp_path / "after", {"auto": "deny", "default": "deny"})
    calls = [floor_replay.Call("rm -rf x", "/repo", None, None, "default"), floor_replay.Call("rm -rf y", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert [(result.kind, result.reason) for result in old] == [("deny", "in default"), ("ask", "in auto")]
    assert [(result.kind, result.reason) for result in new] == [("deny", "in default"), ("deny", "in auto")]
    assert [row["call"].command for row in floor_replay.changed_rows(calls, old, new)] == ["rm -rf y"]


def test_the_report_header_states_the_modes_judged_and_the_allow_rules_no_judge_reads(tmp_path):
    tree = planted_mode_tree(tmp_path / "tree", {})
    calls = [floor_replay.Call("a", "/repo", None, None, "default"), floor_replay.Call("b", "/repo", None, None),
             floor_replay.Call("c", "/repo", None, None, "auto")]
    results = floor_replay.judge_tree(tree, calls)
    report = floor_replay.replay_report(calls, results, results, [])
    assert "permission_mode: recorded for 2 of 3 calls (auto 1, default 1); the other 1 judge in auto" in report
    assert "coverage: allow rules in the user's settings" in report and "are not read by either judge" in report
    header = report.split("\ncalls ", 1)[0]
    assert "coverage: launcher-side gates" in header and "are not replayed" in header
