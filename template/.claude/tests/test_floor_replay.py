"""`tools/floor_replay.py`: transcript extraction, the two-tree judge and the revision extraction, on planted inputs.

Most cases plant a `pre_bash_dispatch` per tree: the tool's subject is which calls it reads, how it pairs two trees'
verdicts and what it reports. The `real_floor` cases drive this checkout's own `pre_bash_dispatch.decide` through
`judge_tree`, with the payload the tool builds.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import floor_replay  # noqa: E402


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


CAPACITY_REASON = (
    "json.dumps({'statuses': sorted({entry.get('status') for name, entry in "
    "json.load(open(os.environ['PROVIDER_CAPACITY_CACHE'], encoding='utf-8')).items()}) "
    "if os.environ.get('PROVIDER_CAPACITY_CACHE') else [], "
    "'in_home': os.path.abspath(os.environ.get('PROVIDER_CAPACITY_CACHE') or '/')"
    ".startswith(os.path.abspath(os.path.expanduser('~')))})")


def test_both_judges_read_one_planted_capacity_state(tmp_path):
    """Provider capacity is the machine's live state: each judge reads the same planted `available` readings from
    its own home, never the account's cache or a live probe."""
    before = planted_code_tree(tmp_path / "before", CAPACITY_REASON)
    after = planted_code_tree(tmp_path / "after", CAPACITY_REASON)
    calls = [floor_replay.Call("bash sidecar_fanout.sh jobs.json", "/repo", None, None)]
    old, new = floor_replay.judge_trees([before, after], calls)
    assert old == new
    assert json.loads(old[0].reason) == {"statuses": ["available"], "in_home": True}


def test_the_replay_plants_capacity_through_the_tool_that_owns_the_cache(tmp_path, monkeypatch):
    """`floor_replay` is a production tool, so it plants capacity through the cache format's owner
    (`provider_capacity`), never a test helper: the template is written by that tool, and each reading it writes is
    one the owner's own validator accepts."""
    import provider_capacity
    calls = []
    real = provider_capacity.write_capacity_cache

    def counting(path, data=None):
        calls.append(path)
        return real(path, data)
    monkeypatch.setattr(provider_capacity, "write_capacity_cache", counting)
    template = floor_replay.capacity_template(tmp_path)
    assert template == str(tmp_path / "capacity_template.json")
    assert calls == [template]
    blob = json.loads(Path(template).read_text(encoding="utf-8"))
    assert blob, "the project's registry probes at least one transport"
    for transport, entry in blob.items():
        assert provider_capacity.validate_reading(entry, transport, entry["costModel"]) == [], transport


def test_the_planted_capacity_is_restamped_before_it_goes_stale(tmp_path):
    template, target = tmp_path / "template.json", tmp_path / "home" / "capacity.json"
    target.parent.mkdir()
    template.write_text(json.dumps({"go": {"status": "available", "observedAt": "2020-01-01T00:00:00Z"}}),
                        encoding="utf-8")
    plant = floor_replay.CapacityPlant(template, target)
    stamped = lambda: json.loads(target.read_text(encoding="utf-8"))["go"]["observedAt"]
    plant.refresh(1_800_000_000)
    assert stamped() == "2027-01-15T08:00:00Z"
    plant.refresh(1_800_000_010)
    assert stamped() == "2027-01-15T08:00:00Z"
    plant.refresh(1_800_000_000 + floor_replay.CapacityPlant.REFRESH_S)
    assert stamped() != "2027-01-15T08:00:00Z"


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


def test_the_judge_rows_omit_the_session_by_default():
    call = floor_replay.Call("echo hi", "/repo", "/t.jsonl", "s1")
    assert json.loads(floor_replay._judge_rows([call], False)) == {"command": "echo hi", "cwd": "/repo"}
    row = json.loads(floor_replay._judge_rows([call], True))
    assert (row["transcript_path"], row["session_id"]) == ("/t.jsonl", "s1")


REAL_TREE = Path(__file__).resolve().parents[1]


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
