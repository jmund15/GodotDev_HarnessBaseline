"""S18 proofs for hooks/budget_posture.py, hooks/shell_census.py,
hooks/run_call_router.py and hooks/running_script_edit_guard.py.
"""
import io
import json
import os
import sys
import time
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / 'hooks'
sys.path.insert(0, str(HOOKS))
import budget_posture as budget
import shell_census as shells
import run_call_router as router
import running_script_edit_guard as running
from _checkout_root import main_checkout_root


def test_main_background_run_has_no_started_line(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.setenv('CLAUDE_CODE_ENTRYPOINT', 'cli')
    # main's own script, named absolutely: a run from a worktree is routed and carries its route line, which is
    # not the started line this case is about. The name is one of the router's own long entrypoints, and the path is assembled
    # as the router assembles it, so this pure proof cites no gate layer's script.
    gate_name = min(router.ENTRYPOINTS & router.LONG_RUNS)
    gate = (Path(main_checkout_root(str(HOOKS.parents[1]))) / '.claude' / 'scripts' / (gate_name + '.ps1')).as_posix()
    payload = {'tool_name': 'Bash', 'session_id': 'main', 'tool_input': {'command': 'pwsh -File ' + gate}}
    changed, notes = router.route(payload)
    assert changed['run_in_background'] is True and notes == []


def test_unknown_owner_peers_and_watchers_are_silent_and_own_shells_render():
    def row(pid, owner, watcher=False):
        return {'pid': pid, 'age': 90, 'stream': None, 'tail': 'private command',
                'owner': owner, 'watcher': watcher}
    # no action follows from an owner nobody can prove, so it renders nothing and never re-arms
    assert shells.render([row(111, 'unknown')]) == ''
    assert shells.render([row(222, 'other'), row(333, 'own', True)]) == ''
    assert shells.emission_key([row(111, 'unknown')]) == shells.emission_key([row(444, 'unknown')])
    assert shells.emission_key([row(222, 'other')]) == shells.emission_key([])
    assert shells.emission_key([row(555, 'own')]) != shells.emission_key([])
    assert 'pid 555' in shells.render([row(555, 'own')])


def _budget_input(tmp_path, monkeypatch, **payload_extra):
    now = time.time()
    capture = tmp_path / 'capture.json'
    capture.write_text(json.dumps({'rate_limits': {'captured_at': now,
        'seven_day': {'used_percentage': 1, 'resets_at': now + 604800},
        'five_hour': {'used_percentage': 1, 'resets_at': now + 18000}}}))
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.setenv('CLAUDE_CODE_ENTRYPOINT', 'cli')
    monkeypatch.setattr(budget, 'find_state', lambda _: str(capture))
    monkeypatch.setattr(budget, 'dedupe_path', lambda _: str(tmp_path / 'dedupe.json'))
    monkeypatch.setattr(budget, 'prune_stale', lambda: None)
    monkeypatch.setattr(budget, 'seat_transport', lambda: 'anthropic')
    monkeypatch.setattr(budget, 'seat_plan', lambda: 'anthropic')
    monkeypatch.setattr(budget, 'cold_plans', lambda: [])
    monkeypatch.setattr(budget, 'other_quota_bits', lambda _: [])
    monkeypatch.setattr(budget, 'warming', lambda *args: [])
    monkeypatch.setattr(budget, 'provider_entry', lambda *args, **kw: 'spendable')
    monkeypatch.setattr(budget, 'sample_usage', lambda *args: None)
    payload = {'session_id': 'budget', **payload_extra}
    out = io.StringIO()
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, 'stdout', out)
    budget.main()
    return out.getvalue(), capture


def test_the_dispatcher_skips_the_budget_member_for_a_delegate(tmp_path, monkeypatch):
    # The audience decision is the dispatcher's alone (`prompt_dispatch.AUDIENCE`); budget_posture.main() holds none.
    import prompt_dispatch as pd
    timing = tmp_path / 'timing.jsonl'

    def ran(extra, **env):
        for key in ('CLAUDE_CODE_SIDECAR', 'CLAUDE_CODE_ENTRYPOINT'):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        payload = {'session_id': 'aud', 'hook_event_name': 'UserPromptSubmit', 'prompt': 'plan the fan-out', **extra}
        pd.dispatch(json.dumps(payload), chain=(('budget_posture', 15),), timing_path=str(timing))
        rows = [json.loads(line) for line in timing.read_text(encoding='utf-8').splitlines() if line.strip()]
        timing.unlink()
        return set(rows[-1].get('hooks', {}))
    assert ran({'agent_id': 'executor'}) == set()
    assert ran({}, CLAUDE_CODE_ENTRYPOINT='sdk-cli') == set()
    assert ran({}, CLAUDE_CODE_SIDECAR='1') == set()
    assert ran({}, CLAUDE_CODE_ENTRYPOINT='cli') == {'budget_posture'}


def test_spendable_first_turn_speaks_before_any_dispatch(tmp_path, monkeypatch):
    text, _ = _budget_input(tmp_path, monkeypatch)
    assert '[budget-posture] spendable' in text


def test_nonspendable_band_emits_without_dispatch(tmp_path, monkeypatch):
    _budget_input(tmp_path, monkeypatch)
    monkeypatch.setattr(budget.quota_bands, 'compute_band', lambda *args: (1, 'Exhausted'))
    monkeypatch.setattr(budget.quota_bands, 'is_exhausted', lambda *args: True)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{"session_id":"budget"}'))
    out = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', out)
    budget.main()
    assert '[budget-posture]' in out.getvalue()


def test_powershell_scripts_are_not_corruptible_edit_targets():
    payload = {'tool_name': 'Edit', 'tool_input': {'file_path': '.claude/scripts/example.ps1'}}
    assert running.process(payload, scan=lambda: '123|1|pwsh -File example.ps1', alive=lambda ids: set(ids)) is None
    assert running.is_guarded_script('.claude/scripts/example.sh')


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-q', '-s']))
