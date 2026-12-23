"""Proof for hooks/run_call_router.py: which run it moves to the background, and that it changes nothing else.

    python3 -m pytest .claude/tests/test_run_call_router.py
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / 'hooks'
sys.path.insert(0, str(HOOKS))
import pre_bash_dispatch  # noqa: E402
import run_call_router as router  # noqa: E402

# Assembled from the router's own names, so this pure proof cites no gate layer's script.
SCRIPT = 'pwsh -NoProfile -File .claude/scripts/%s.ps1'
GATE = SCRIPT % 'regression_gate'
SCOPE = SCRIPT % 'verify' + ' -Scope AI'
SUITE = SCRIPT % 'run_test_suite' + ' -Filter X'
CEILING = router.BACKGROUND_TIMEOUT_MS
SUB = {'agent_id': 'agent-wf', 'agent_type': 'workflow-subagent'}
DENIED = json.dumps({'tool_name': 'Bash', 'session_id': 'rcr',
                     'tool_input': {'command': 'git commit --no-verify -m x'}})


@pytest.fixture(autouse=True)
def caller(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.setenv('CLAUDE_CODE_ENTRYPOINT', 'cli')
    monkeypatch.delenv('CLAUDE_CODE_SIDECAR', raising=False)


def route(command, tool='Bash', background=None, timeout=None, **payload):
    tool_input = {'command': command}
    if background is not None:
        tool_input['run_in_background'] = background
    if timeout is not None:
        tool_input['timeout'] = timeout
    return router.route(dict(payload, tool_name=tool, session_id='rcr', tool_input=tool_input))


@pytest.mark.parametrize('command,tool,payload', [
    (GATE, 'Bash', {}),
    ('timeout 60 ' + GATE, 'Bash', {}),
    ("& '.claude/scripts/regression_gate.ps1' -StaticOnly", 'PowerShell', {}),
    ('pwsh .claude/scripts/regression_gate.ps1', 'Bash', {}),
    ('pwsh -Command "%s"' % GATE.replace('pwsh -NoProfile -File', '&'), 'Bash', {}),
    (SCOPE, 'Bash', SUB),
    (SCRIPT % 'run_integration_batched', 'Bash', SUB),
])
def test_a_run_the_foreground_would_lose_moves_and_keeps_its_command(command, tool, payload):
    updated, _ = route(command, tool, timeout=600000, **payload)
    assert updated == {'command': command, 'run_in_background': True, 'timeout': CEILING}


@pytest.mark.parametrize('command,kwargs', [
    (GATE + ' -Detach', {}),
    (SCOPE, {}),
    ('dotnet build', {}),
    (SUITE, dict(SUB, timeout=600000)),
    (SUITE, SUB),
    ('dotnet test', dict(SUB, timeout=120000)),
    ('MSYS_NO_PATHCONV=1 dotnet build App.csproj', SUB),
    (SCRIPT % 'engine_run' + ' --path . --import', SUB),
    (SCRIPT % 'verify' + ' -SelfTest', SUB),
    ('dotnet --info', SUB),
    ('cat .claude/scripts/verify.ps1', SUB),
    ('grep -n "dotnet test" a.md', SUB),
    ('pwsh -Command "Get-Content .claude/scripts/verify.ps1"', SUB),
    ("python3 - <<'EOF'\nprint('%s')\nEOF" % GATE, {}),
    # A call the caller backgrounded keeps its own timeout where no client kills it there.
    (SUITE, dict(SUB, background=True, timeout=900000)),
    (GATE, {'background': True, 'timeout': 900000}),
])
def test_every_other_call_is_left_as_sent(command, kwargs):
    assert route(command, **kwargs) == ({}, [])


@pytest.mark.parametrize('command', [SUITE, SCOPE, 'dotnet test'])
def test_a_claude_p_childs_backgrounded_run_gets_the_ceiling(monkeypatch, command):
    monkeypatch.setenv('CLAUDE_CODE_ENTRYPOINT', 'sdk-cli')
    updated, notes = route(command, background=True, timeout=900000)
    assert updated == {'command': command, 'run_in_background': True, 'timeout': CEILING} and notes == []


def test_a_seat_launchers_child_is_a_delegate(monkeypatch):
    monkeypatch.setenv('CLAUDE_CODE_SIDECAR', 'deepseek')
    assert route(SCOPE)[0]['run_in_background'] is True


def test_a_moved_workflow_subagent_is_told_how_to_wait():
    assert 'run_wait.py' in route(SCOPE, **SUB)[1][0]


def denies(out):
    return json.loads(out)['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_a_router_fault_leaves_the_guard_chain_deciding(monkeypatch):
    def boom(payload):
        raise RuntimeError('planted router fault')
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', boom)
    assert denies(pre_bash_dispatch.dispatch(DENIED)[1])


@pytest.mark.parametrize('plant', [
    "original = _optional_hooks.present\n"
    "_optional_hooks.present = lambda name: name != 'run_call_router' and original(name)\n",
    "original = _optional_hooks.importlib.import_module\n"
    "def importing(name):\n"
    "    if name == 'run_call_router': raise RuntimeError('planted import fault')\n"
    "    return original(name)\n"
    "_optional_hooks.importlib.import_module = importing\n",
], ids=['absent', 'import fault'])
def test_a_router_that_cannot_load_leaves_the_guard_chain_deciding(plant):
    probe = ('import sys\nsys.path.insert(0, %r)\nimport _optional_hooks\n' % str(HOOKS) + plant
             + 'import pre_bash_dispatch\nprint(pre_bash_dispatch.dispatch(%r)[1])\n' % DENIED)
    run = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 0, run.stderr
    assert denies(run.stdout)
