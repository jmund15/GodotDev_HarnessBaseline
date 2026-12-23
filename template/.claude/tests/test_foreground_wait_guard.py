#!/usr/bin/env python3
"""Proof for hooks/foreground_wait_guard.py: its two token rules as allow and deny rows.

    python3 -m pytest -p no:xdist -q .claude/tests/test_foreground_wait_guard.py
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
GUARD = HERE.parent / "hooks" / "foreground_wait_guard.py"
sys.path[:0] = [str(HERE), str(GUARD.parent)]

import _hook_call  # noqa: E402
import foreground_wait_guard as guard  # noqa: E402


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    for name in ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_PROMPT_CACHE_TTL"):
        monkeypatch.delenv(name, raising=False)


def reason(command, tool="Bash", background=False, session="wait0001", **payload):
    """The deny reason, or None when the call passes. The guard emits nothing else."""
    tool_input = {"command": command}
    if background:
        tool_input["run_in_background"] = True
    code, out, err, output = _hook_call.call(str(GUARD), dict(payload, tool_name=tool, tool_input=tool_input,
                                                              session_id=session))
    assert code == 0 and not err, err
    if not out.strip():
        return None
    assert set(output) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}
    assert output["permissionDecision"] == "deny" and "Waits and wakes" in output["permissionDecisionReason"]
    return output["permissionDecisionReason"]


@pytest.mark.parametrize("command,consumer", [
    ("python3 build.py | tail -5", "tail"),
    ("python3 build.py 2>&1 | head -20", "head"),
    ("cd x && timeout 600 make |& tail -n 3", "tail"),
    ("make | tee build.log | tail", "tail"),
    ("make 2>&1 | grep FAIL | head", "head"),
    ("make |\n  tail -5", "tail"),
    ("make | tail -5; echo done", "tail"),
    ("make | /usr/bin/tail -5", "tail"),
])
def test_a_background_pipe_into_tail_or_head_is_denied(command, consumer):
    assert "| %s`" % consumer in reason(command, background=True)


@pytest.mark.parametrize("command,background", [
    ("python3 build.py | tail -5", False),
    ("make > build.log 2>&1", True),
    ("tail -f app.log | grep ERROR", True),
    ("make | tail -f", True),
    ("make || tail -5 build.log", True),
    ("make; tail -5 build.log", True),
    ("echo 'make | tail'", True),
    ("git commit -m \"never pipe | head\"", True),
    ("x=$(ls | head -1); make $x", True),
    ("make > build.log 2>&1; grep FAIL build.log | head -5", True),
    ("cd repo && git log --oneline | head -5", True),
    ("du -s * | sort -rn | head", True),
])
def test_other_pipes_pass(command, background):
    assert reason(command, background=background) is None


@pytest.mark.parametrize("tool,command", [
    ("Bash", "sleep 61"),
    ("Bash", "sleep 300 && tail -5 x.log"),
    ("Bash", "sleep 2m"),
    ("Bash", "sleep 40 40"),
    ("Bash", "until [ -f x ]; do sleep 120; done"),
    ("Bash", "timeout 900 sleep 600"),
    ("PowerShell", "Start-Sleep -Seconds 300"),
    ("PowerShell", "Start-Sleep 90; Get-Content x.log"),
])
def test_a_long_foreground_sleep_is_denied(tool, command):
    assert "run_in_background: true" in reason(command, tool)


@pytest.mark.parametrize("tool,command,background", [
    ("Bash", "sleep 60", False),
    ("Bash", "until grep -q DONE x.log; do sleep 30; done", False),
    ("Bash", "sleep 600", True),
    ("Bash", "sleep 600 &", False),
    ("Bash", "echo 'sleep 600'", False),
    ("Bash", "grep -n 'sleep 600' script.sh", False),
    ("Bash", "sleep $DELAY", False),
    ("PowerShell", "Start-Sleep -Milliseconds 500", False),
    ("Monitor", "while true; do sleep 600; done", False),
    ("Bash", "git commit -m x && git merge --continue", False),
])
def test_other_sleeps_pass(tool, command, background):
    assert reason(command, tool, background=background) is None


@pytest.mark.parametrize("env,agent_type,meta,unwoken", [
    ({}, None, None, False),
    ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, None, None, True),
    ({"CLAUDE_CODE_SIDECAR": "1"}, None, None, True),
    ({}, "general-purpose", "subagents", False),
    ({}, "lane-author", "subagents/workflows/run1", True),
    ({}, "workflow-subagent", "subagents", True),
    ({}, "", "subagents", True),
])
def test_never_woken_picks_the_denys_next_step(tmp_path, monkeypatch, env, agent_type, meta, unwoken):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    payload = {}
    if agent_type is not None:
        (tmp_path / "s" / meta).mkdir(parents=True)
        (tmp_path / "s" / meta / "agent-a1.meta.json").write_text("{}")
        payload = {"agent_id": "a1", "agent_type": agent_type, "transcript_path": str(tmp_path / "s.jsonl")}
    assert guard.never_woken(payload) is unwoken
    assert ("run_wait.py" in reason("sleep 600", **payload)) is unwoken


@pytest.mark.parametrize("ttl,clamp", [(None, guard.SUBAGENT_WAIT_MS), ("5m", guard.SUBAGENT_WAIT_MS),
                                       ("1h", guard.BASH_CEILING_MS)])
def test_the_wait_clamp_follows_the_cache_lifetime(monkeypatch, ttl, clamp):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    if ttl:
        monkeypatch.setenv("CLAUDE_CODE_PROMPT_CACHE_TTL", ttl)
    assert guard.wait_clamp_ms() == clamp


@pytest.mark.parametrize("stdin,denied", [
    (json.dumps({"tool_name": "Bash", "tool_input": {"command": "sleep 600"}, "session_id": "spawned1"}), True),
    ("not json", False),
])
def test_the_hook_runs_as_a_program(stdin, denied):
    proc = subprocess.run([sys.executable, str(GUARD)], input=stdin, capture_output=True, text=True)
    assert proc.returncode == 0 and "Traceback" not in proc.stderr, proc.stderr
    assert ('"deny"' in proc.stdout) is denied
