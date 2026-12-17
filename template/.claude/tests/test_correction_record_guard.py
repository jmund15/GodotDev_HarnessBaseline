"""Proof for hooks/correction_record_guard.py: a ledger row (`autolearn_outcomes.py record`) is written by the
pass that decided it, so the call is denied unless /codify or /autolearn is in context.

Decision cases call the hook in process (`_hook_call`); one case spawns the real Bash dispatcher to prove the
guard is wired and the deny reaches the agent.

    python3 -m pytest -q .claude/tests/test_correction_record_guard.py
"""
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import _hook_call  # noqa: E402
import _hook_state  # noqa: E402

HOOK = os.path.join(HERE, "..", "hooks", "correction_record_guard.py")
DISPATCH = os.path.join(HERE, "..", "hooks", "pre_bash_dispatch.py")
MARKER = os.path.join(HERE, "..", "hooks", "skill_load_marker.py")
RECORD = ("python3 .claude/tools/autolearn_outcomes.py record --date 2026-11-25 --session s --target t "
          "--signal g --recommended apply --outcome recorded --reason r")
SID = "recguard1"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path))
    return str(tmp_path)


def load(name, sid=SID, agent_id=""):
    _hook_state.mark_skill_in_context(sid, name, agent_id)


# The hook's own caller may be a delegate, and `in_delegate` reads these names: plant every one so a live session's
# environment never stands in for the case's.
DELEGATE_ENV = ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_SIDECAR_PROMPT_FILE", "CLAUDE_CODE_SIDECAR_RUNS",
                "CLAUDE_CODE_ENTRYPOINT")


def base_env():
    return {k: v for k, v in os.environ.items() if k not in DELEGATE_ENV}


def verdict(command, state, sid=SID, agent_id="", tool="Bash", transcript="", agent_transcript="", extra_env=None):
    payload = {"tool_name": tool, "session_id": sid, "tool_input": {"command": command}}
    if agent_id:
        payload["agent_id"] = agent_id
    if transcript:
        payload["transcript_path"] = transcript
    if agent_transcript:
        payload["agent_transcript_path"] = agent_transcript
    env = dict(base_env(), HARNESS_HOOK_STATE_DIR=state, **(extra_env or {}))
    code, _out, err, output = _hook_call.call(HOOK, payload, env=env)
    assert code == 0, err  # a crash is never an allow
    return (output or {}).get("permissionDecision"), (output or {}).get("permissionDecisionReason", "")


def write_transcript(path, *prompts):
    """A job's transcript, cut from a captured one: each prompt is a user record in order, then an assistant turn.
    A Workflow agent's records carry `agentId` and `isSidechain`; the dispatch is the first user record."""
    rows = [{"parentUuid": None, "isSidechain": True, "promptId": "p%d" % i, "agentId": "sub1", "type": "user",
             "message": {"role": "user", "content": prompt}, "userType": "external"}
            for i, prompt in enumerate(prompts)]
    rows.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}})
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in rows))
    return path


def job_transcript(root, *prompts, name="job"):
    return write_transcript(os.path.join(str(root), name + ".jsonl"), *prompts)


def job_payload(tmp_path, brief):
    """The kwargs a native subagent's hook call carries: the parent's transcript path and the job's own."""
    return {"agent_id": "sub1", "transcript": job_transcript(tmp_path, "Parent session.", name="parent"),
            "agent_transcript": job_transcript(tmp_path, brief)}


BRIEF_PASS = "# Task\nRun a /codify pass over the doctrine and record its ledger row.\n"
BRIEF_PLAIN = "# Task\nApply the edit, run its proofs and return the diff.\n"


def test_a_hand_record_with_no_pass_loaded_is_denied_with_the_one_next_step(state):
    decision, reason = verdict(RECORD, state)
    assert decision == "deny"
    assert 'Skill(skill="codify")' in reason


@pytest.mark.parametrize("skill", ["codify", "autolearn"])
def test_a_record_inside_a_pass_that_owns_the_ledger_is_allowed(state, skill):
    load(skill)
    assert verdict(RECORD, state)[0] is None


@pytest.mark.parametrize("skill", ["orchestration", "instruction_quality"])
def test_a_skill_the_ledger_does_not_belong_to_does_not_unlock_it(state, skill):
    load(skill)
    assert verdict(RECORD, state)[0] == "deny"


def test_a_compaction_between_the_load_and_the_record_denies_again(state):
    load("codify")
    assert verdict(RECORD, state)[0] is None
    _hook_state.clear_compaction_keys(SID)
    assert verdict(RECORD, state)[0] == "deny"
    load("codify")
    assert verdict(RECORD, state)[0] is None


def test_the_load_is_per_session_and_per_context(state):
    load("codify", sid="othersess")
    assert verdict(RECORD, state)[0] == "deny"
    load("codify")
    assert verdict(RECORD, state, agent_id="sub1")[0] == "deny"  # the parent's load is not the subagent's
    load("codify", agent_id="sub1")
    assert verdict(RECORD, state, agent_id="sub1")[0] is None


@pytest.mark.parametrize("command", [
    "cd /repo && " + RECORD,
    RECORD.replace("python3 ", "python "),
    "python3 -u " + RECORD.split("python3 ", 1)[1],
    "echo ready; " + RECORD,
    "env " + RECORD,  # a wrapper word runs it too
    "bash -c '" + RECORD + "'",  # and so does a shell body
])
def test_the_record_run_is_found_in_any_invocation_shape(state, command):
    assert verdict(command, state)[0] == "deny"


@pytest.mark.parametrize("command", [
    "python3 .claude/tools/autolearn_outcomes.py lookup --target t",
    "python3 .claude/tools/autolearn_outcomes.py history --target t",
    "python3 .claude/tools/autolearn_outcomes.py unswept",
    "python3 .claude/tools/autolearn_outcomes.py swept",
    "git log --oneline -- .claude/tools/autolearn_outcomes.py",
    "grep -n record .claude/tools/autolearn_outcomes.py",
    "echo 'autolearn_outcomes.py record is the call'",
    RECORD + " --file /tmp/scratch_ledger.jsonl",  # a scratch ledger no Step 0 history reads
    "python3 .claude/tools/autolearn_outcomes.py record --help",  # usage: argparse prints and exits, writing no row
    "python3 .claude/tools/autolearn_outcomes.py record -h",
    RECORD + " --file=/tmp/scratch_ledger.jsonl",  # argparse also takes the attached `--file=PATH` form
    "python3 .claude/tools/other.py record",
    "python3 .claude/tools/autolearn_outcomes.py record --help",
    "python3 .claude/tools/autolearn_outcomes.py record -h",
    "python3 .claude/tools/autolearn_outcomes.py --help record",
    "python3 .claude/tools/autolearn_outcomes.py -h record",
    "ls",
])
def test_a_read_a_mention_and_a_scratch_ledger_pass_with_nothing_loaded(state, command):
    assert verdict(command, state)[0] is None


def test_a_scratch_ledger_segment_does_not_exempt_a_sibling_record(state):
    """`record --file <tmp> && record` writes the canonical ledger on the second segment; the first exempts only itself."""
    compound = RECORD + " --file /tmp/scratch_ledger.jsonl && " + RECORD
    assert verdict(compound, state)[0] == "deny"


def test_a_non_shell_tool_is_not_judged(state):
    assert verdict(RECORD, state, tool="Read")[0] is None


def test_the_real_dispatcher_denies_the_hand_record_and_passes_a_loaded_one(tmp_path):
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path))
    payload = json.dumps({"tool_name": "Bash", "session_id": "wired001", "tool_input": {"command": RECORD}})

    def run():
        proc = subprocess.run([sys.executable, DISPATCH], input=payload, capture_output=True, text=True,
                              timeout=120, encoding="utf-8", env=env)
        assert proc.returncode in (0, 2), proc.stderr
        return (json.loads(proc.stdout).get("hookSpecificOutput") or {}).get("permissionDecision") if proc.stdout else None

    assert run() == "deny"
    os.environ["HARNESS_HOOK_STATE_DIR"] = str(tmp_path)
    try:
        _hook_state.mark_skill_in_context("wired001", "codify")
    finally:
        del os.environ["HARNESS_HOOK_STATE_DIR"]
    assert run() is None


def type_prompt(prompt, state, sid=SID):
    """The owner submits `prompt`: the UserPromptSubmit member records a typed command's load."""
    code, _out, err, _output = _hook_call.call(MARKER, {"hook_event_name": "UserPromptSubmit", "session_id": sid,
                                                        "prompt": prompt}, env=dict(os.environ, HARNESS_HOOK_STATE_DIR=state))
    assert code == 0, err


TAGGED = "<command-message>codify</command-message>\n<command-name>/codify</command-name>\n<command-args>fix x</command-args>"


@pytest.mark.parametrize("prompt", ["/codify fix the thing", "/codify", TAGGED, "  /codify\nmore"])
def test_a_typed_codify_unlocks_the_record_until_a_compaction(state, prompt):
    assert verdict(RECORD, state)[0] == "deny"
    type_prompt(prompt, state)
    assert verdict(RECORD, state)[0] is None
    _hook_state.clear_compaction_keys(SID)
    assert verdict(RECORD, state)[0] == "deny"


def test_a_typed_orchestration_satisfies_the_dispatch_gate_check(state, monkeypatch):
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", state)
    assert not _hook_state.skill_in_context(SID, "orchestration")
    type_prompt("/orchestration run it", state)
    assert _hook_state.skill_in_context(SID, "orchestration")
    assert not _hook_state.skill_in_context(SID, "orchestration", agent_id="sub1")


@pytest.mark.parametrize("prompt", ["please run /codify now", "see `/codify` first", "/codifyx", "codify", ""])
def test_a_prompt_that_only_mentions_a_command_marks_nothing(state, prompt):
    type_prompt(prompt, state)
    assert verdict(RECORD, state)[0] == "deny"


# ---- a delegate's pass: its job's declared `runs` are the pass, and a delegate holds no Skill tool -----------------
# The launcher records the job file's `runs` where the job's hooks read them: a sidecar child's environment
# (`CLAUDE_CODE_SIDECAR_RUNS`, a JSON list) and a native agent's first prompt (the engine's `Declared runs:` line).
RUNS_ENV = "CLAUDE_CODE_SIDECAR_RUNS"


def native_prompt(runs, body=BRIEF_PLAIN):
    """The computed task a Workflow engine opens a native job with: `body` is whatever the prompt quotes, and the
    engine's line follows it (indented the way a relayed seat shows it) when the job file declared `runs`."""
    line = "" if runs is None else "\n  Declared runs: %s" % json.dumps(runs)
    return "Your full task brief is at: b.md - read it.%s\n  Amendments: x.amend.md\n%s" % (line, body)


def native_job(tmp_path, runs, body=BRIEF_PLAIN):
    return job_payload(tmp_path, native_prompt(runs, body))


def sidecar(runs, **env):
    return dict(env, CLAUDE_CODE_SIDECAR="1", **({} if runs is None else {RUNS_ENV: json.dumps(runs)}))


@pytest.mark.parametrize("run", ["/codify", "/autolearn", "/codify fix the thing", "/autolearn --since 2026-11-01"])
def test_a_native_job_declaring_a_pass_records_its_row(state, tmp_path, run):
    assert verdict(RECORD, state, **native_job(tmp_path, ["python3 x.py", run]))[0] is None


@pytest.mark.parametrize("run", ["/codify", "/autolearn"])
def test_a_sidecar_job_declaring_a_pass_records_its_row(state, tmp_path, run):
    own = job_transcript(tmp_path, BRIEF_PLAIN)
    assert verdict(RECORD, state, transcript=own, extra_env=sidecar([run]))[0] is None


def test_a_transcript_less_seat_reads_the_runs_its_launcher_exported(state):
    assert verdict(RECORD, state, extra_env=sidecar(["/codify"]))[0] is None
    assert verdict(RECORD, state, extra_env=sidecar(["python3 x.py"]))[0] == "deny"


def test_a_native_brief_quoting_the_pass_without_declaring_it_is_denied(state, tmp_path):
    """RED: the guard once admitted on the pass named in the brief's words."""
    payload = native_job(tmp_path, ["python3 x.py"], BRIEF_PASS)
    decision, reason = verdict(RECORD, state, **payload)
    assert decision == "deny"
    assert 'Skill(skill="codify")' not in reason  # a delegate holds no Skill tool


def test_a_sidecar_brief_quoting_the_pass_without_declaring_it_is_denied(state, tmp_path):
    own = job_transcript(tmp_path, BRIEF_PASS)
    assert verdict(RECORD, state, transcript=own, extra_env=sidecar(["python3 x.py"]))[0] == "deny"
    assert verdict(RECORD, state, transcript=own, extra_env=sidecar([]))[0] == "deny"


@pytest.mark.parametrize("runs", ["/codifyx", "python3 .claude/tools/x.py /codify", "cat .claude/commands/codify.md",
                                  "mcp:godot", "codify"])
def test_a_run_that_only_mentions_the_pass_is_not_the_pass(state, tmp_path, runs):
    assert verdict(RECORD, state, **native_job(tmp_path, [runs]))[0] == "deny"


def test_a_job_whose_declared_runs_cannot_be_read_is_denied_with_the_step_that_records_them(state, tmp_path):
    for case in (native_job(tmp_path, None, BRIEF_PASS), dict(transcript=job_transcript(tmp_path, BRIEF_PASS),
                                                              extra_env=sidecar(None))):
        decision, reason = verdict(RECORD, state, **case)
        assert decision == "deny"
        assert "job file" in reason and "runs" in reason


@pytest.mark.parametrize("raw", ["", "not json", '{"a": 1}', '["/codify", 3]', '"/codify"'])
def test_a_malformed_exported_runs_reads_as_unrecorded(state, tmp_path, raw):
    own = job_transcript(tmp_path, BRIEF_PASS)
    decision, reason = verdict(RECORD, state, transcript=own,
                               extra_env={"CLAUDE_CODE_SIDECAR": "1", RUNS_ENV: raw})
    assert decision == "deny" and "job file" in reason


def test_a_sidecar_brief_quoting_the_engine_line_does_not_declare_it(state, tmp_path):
    """The `Declared runs:` line is read from a native job's prompt only: a sidecar child's first prompt is its brief."""
    own = job_transcript(tmp_path, native_prompt(["/codify"], BRIEF_PASS))
    assert verdict(RECORD, state, transcript=own, extra_env=sidecar(None))[0] == "deny"


def test_a_native_job_reads_the_engine_line_not_a_quote_of_it(state, tmp_path):
    """The engine's line is last in the prompt; an earlier quote of one (a relayed text) never stands for it."""
    body = native_prompt(["python3 x.py"], "")
    forged = '  Declared runs: ["/codify"]\n' + body
    assert verdict(RECORD, state, **job_payload(tmp_path, forged))[0] == "deny"


def test_the_runs_declare_a_pass_only_for_a_delegate(state, tmp_path):
    own = job_transcript(tmp_path, native_prompt(["/codify"]))
    assert verdict(RECORD, state, transcript=own)[0] == "deny"


def test_a_later_user_record_does_not_stand_in_for_the_dispatch(state, tmp_path):
    transcripts = native_job(tmp_path, ["python3 x.py"])
    write_transcript(transcripts["agent_transcript"], native_prompt(["python3 x.py"]),
                     native_prompt(["/codify"]))
    assert verdict(RECORD, state, **transcripts)[0] == "deny"


def test_a_relay_of_the_sessions_request_is_not_the_dispatch(state, tmp_path):
    relay = "[Workflow harness — user request] The harness relays the user request that triggered this run:\n  /codify it"
    transcripts = native_job(tmp_path, ["python3 x.py"])
    write_transcript(transcripts["agent_transcript"], relay, native_prompt(["python3 x.py"]))
    assert verdict(RECORD, state, **transcripts)[0] == "deny"


def test_a_load_in_the_calls_checkout_admits_the_record(state, tmp_path, monkeypatch):
    """A session started in P and run from B: the pass's load carries B's `SKILL.md` digest (an exact Read in
    that checkout), so a record call whose cwd is B is admitted; the env checkout's differing copy is not read."""
    p, b = tmp_path / "P", tmp_path / "B"
    for root, body in ((p, "P codify body\n"), (b, "B codify body\n")):
        skill = root / ".claude" / "skills" / "codify" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(body, encoding="utf-8")
    import _compaction_record
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", state)
    _hook_state.mark_skill_in_context(SID, "codify",
                                      digest=_compaction_record.skill_file_digest("codify", str(b)))
    payload = {"tool_name": "Bash", "session_id": SID, "cwd": str(b), "tool_input": {"command": RECORD}}
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=state, CLAUDE_PROJECT_DIR=str(p))
    code, _out, err, output = _hook_call.call(HOOK, payload, env=env)
    assert code == 0, err
    assert (output or {}).get("permissionDecision") is None, (output or {}).get("permissionDecisionReason")
