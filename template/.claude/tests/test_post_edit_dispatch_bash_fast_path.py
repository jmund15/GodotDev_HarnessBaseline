"""Proof for `post_edit_dispatch.may_write_artifact`: a Bash call that cannot write or launch a dispatch artifact returns
before any member imports, and the cheap decision never drops a call the write grammar (`_reach_artifact.shell_writes`)
or the launch reader (`_reach_artifact._named_paths`) finds an artifact in.

The grammar is the oracle. Planted shapes cover each way a command reaches an artifact path (a redirect, `tee`, a
heredoc, an interpreter's inline write, a relative path from a cwd inside the artifact folder, a quote-split word, a
launch naming a jobs file); a sample of the machine's recorded Bash calls (`tools/floor_replay.extract`) is judged by
both and must show zero calls the grammar finds an artifact in that the fast path drops. The sample is a scrubbed capture
under `fixtures/`; `--live` runs the same judgment over this machine's own transcripts, as an observation.

    python3 .claude/tests/test_post_edit_dispatch_bash_fast_path.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
for _path in (os.path.join(CLAUDE, "hooks"), os.path.join(CLAUDE, "tools"), HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import post_edit_dispatch as ped  # noqa: E402

CWD = "C:/repo"
SCRATCH_CWD = "C:/repo/.claude/scratch/job1"
WRITES = (
    ("echo '{}' > .claude/scratch/jobs.json", CWD),
    ("cat > .claude/scratch/brief.md <<'EOF'\n```task\n{}\n```\nEOF", CWD),
    ("printf x | tee .claude/scratch/a.json", CWD),
    ("python3 -c \"open('.claude/scratch/a.json','w').write('{}')\"", CWD),
    ("cd .claude && echo x > scratch/jobs.json", CWD),
    ("echo x > jobs.json", SCRATCH_CWD),
    ("echo x > .claude/scr\"\"atch/a.json", CWD),
    ("echo x > .claude/scr\\atch/a.json", CWD),
    ("cp a.js .claude/workflows/new.js", CWD),
    ("python3 .claude/tools/sidecar_fanout.py .claude/scratch/jobs.json", CWD),
    ("python3 .claude/tools/sidecar_fanout.py jobs.json", SCRATCH_CWD),
    ("echo x > .claude/SCRATCH/a.json", CWD),
)
NO_WRITES = (
    "git status --short",
    "ls -la .claude/hooks",
    "python3 .claude/tests/test_load_census.py",
    "git commit -F msg.txt -- .claude/hooks/_reach.py",
    "echo done > out.txt",
    "grep -n foo .claude/hooks/*.py | head",
)


def payload(command, cwd=CWD, tool="Bash"):
    return {"tool_name": tool, "session_id": "fastpath1", "cwd": cwd, "tool_input": {"command": command}}


def grammar_finds_an_artifact(command, cwd):
    """The oracle: the write grammar or the launch reader names a candidate artifact for this call."""
    import _reach_artifact
    return bool(_reach_artifact.shell_writes(command, cwd) or _reach_artifact._named_paths(payload(command, cwd)))


def test_every_planted_write_or_launch_keeps_the_chain():
    for command, cwd in WRITES:
        assert ped.may_write_artifact(payload(command, cwd)), (command, cwd)


def test_the_grammar_finds_an_artifact_in_the_shapes_the_plants_stand_for():
    found = [command for command, cwd in WRITES if grammar_finds_an_artifact(command, cwd)]
    assert len(found) >= 8, found


def test_a_bash_call_that_cannot_reach_an_artifact_path_runs_no_member_but_the_shell_members():
    called = []
    real = ped._invoke
    ped._invoke = lambda *args, **kwargs: called.append(args[0]) or ("ok", {})
    try:
        for command in NO_WRITES:
            assert not ped.may_write_artifact(payload(command)), command
            assert ped.dispatch(payload(command)) == (0, "", ""), command
        assert set(called) <= set(ped.SHELL_MEMBERS), called
        ped.dispatch(payload(WRITES[0][0]))
        assert called, "a write to the artifact folder still runs the chain"
    finally:
        ped._invoke = real


POWERSHELL_WRITES = (
    "Set-Content -Path .claude/scratch/jobs.json -Value '{}'",
    "'{}' | Out-File .claude\\scratch\\a.json",
    "Set-Content .claude/scr`atch/a.json x",
)
POWERSHELL_NO_WRITES = (
    "git status --short",
    "Get-ChildItem .claude/hooks | Select-Object -First 3",
    "Set-Content -Path out.txt -Value done",
)


def test_a_powershell_call_takes_the_same_decision_as_a_bash_call():
    called = []
    real = ped._invoke
    ped._invoke = lambda *args, **kwargs: called.append(args[0]) or ("ok", {})
    try:
        for command in POWERSHELL_NO_WRITES:
            assert not ped.may_write_artifact(payload(command, tool="PowerShell")), command
            assert ped.dispatch(payload(command, tool="PowerShell")) == (0, "", ""), command
        assert set(called) <= set(ped.SHELL_MEMBERS), called
        for command in POWERSHELL_WRITES:
            assert ped.may_write_artifact(payload(command, tool="PowerShell")), command
    finally:
        ped._invoke = real


def test_other_tools_and_unreadable_commands_keep_the_chain():
    assert ped.may_write_artifact(payload("x", tool="Write"))
    assert ped.may_write_artifact(payload("x", tool="Workflow"))
    assert ped.may_write_artifact({"tool_name": "Bash", "tool_input": {"command": None}})
    assert ped.may_write_artifact({"tool_name": "Bash", "tool_input": {}})
    assert ped.may_write_artifact("not a payload")


def test_a_project_root_inside_the_artifact_folder_keeps_the_chain():
    saved = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = "C:/clones/.claude/scratch/clone1"
    try:
        assert ped.may_write_artifact({"tool_name": "Bash", "tool_input": {"command": "echo x > jobs.json"}})
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = saved


CORPUS = os.path.join(HERE, "fixtures", "fast_path_corpus.jsonl")


def _judged(calls, raised=None):
    """`(kept, missed, found)`: for `(command, cwd)` calls, how many the fast path keeps, the commands the write grammar
    finds an artifact in that it drops, and how many the grammar finds one in. A call the grammar raises on fails the
    judgment, unless `raised` (a list) is given to collect those commands: an unread call is not a clean one."""
    kept, missed, found = 0, [], 0
    for command, cwd in calls:
        try:
            finds = grammar_finds_an_artifact(command, cwd)
        except Exception:
            if raised is None:
                raise
            raised.append(command[:200])
            continue
        keeps = ped.may_write_artifact(payload(command, cwd))
        kept += keeps
        found += bool(finds)
        if finds and not keeps:
            missed.append(command[:160])
    return kept, missed, found


def test_no_captured_bash_call_the_grammar_finds_an_artifact_in_is_dropped():
    """A scrubbed slice of recorded Bash calls (`fixtures/fast_path_corpus.jsonl`, cut from the machine's transcripts by
    `tools/floor_replay.extract`: paths, names and project terms replaced): the fast path drops none the grammar finds
    an artifact in, and the slice holds both kinds of call, so the case reaches the decision."""
    with open(CORPUS, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    calls = [(row["command"], row["cwd"]) for row in rows]
    kept, missed, found = _judged(calls)
    assert found >= 5 and len(calls) - kept >= 10, "the slice must hold calls the grammar finds and calls the path drops"
    assert not missed, missed[:5]


def observe_live_corpus():
    """On demand (`--live`): the same judgment over the newest recorded Bash calls of this machine. An observation for a
    commit message, never part of the routine proof: it reads state outside the proof's own plant."""
    import floor_replay
    stores = floor_replay.transcript_stores(os.path.dirname(CLAUDE))
    calls = floor_replay.extract(stores, newest=int(os.environ.get("FASTPATH_CORPUS_TRANSCRIPTS", "60"))).calls
    raised = []
    kept, missed, found = _judged([(call.command, call.cwd or CWD) for call in calls], raised)
    print("corpus: %d calls, chain kept for %d, skipped %d, grammar found an artifact in %d, missed %d, grammar raised on %d"
          % (len(calls), kept, len(calls) - kept, found, len(missed), len(raised)))
    for command in raised[:3]:
        print("  raised on: " + command)
    return 1 if missed or raised or not calls else 0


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
    if "--live" in sys.argv[1:]:
        sys.exit(observe_live_corpus())
    main()
