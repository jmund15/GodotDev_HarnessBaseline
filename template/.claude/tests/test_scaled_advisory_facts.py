"""S16/S30b-L5 proofs for hooks/_hook_state.py, hooks/run_call_router.py and hooks/skill_load_marker.py.
"""
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / 'hooks'
sys.path.insert(0, str(HOOKS))
import _hook_state as state
import foreground_wait_guard
import run_call_router as router
import skill_load_marker as marker


def test_delegate_foreground_run_advice_once_per_compaction(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.delenv('CLAUDE_CODE_PROMPT_CACHE_TTL', raising=False)
    payload = {'tool_name': 'Bash', 'agent_id': 'child', 'session_id': 'router',
               'tool_input': {'command': 'dotnet build'}}
    assert router.route(payload)[1]
    updated, notes = router.route(payload)
    assert not updated.get('run_in_background') and updated['timeout'] == foreground_wait_guard.SUBAGENT_WAIT_MS and notes == []
    state.clear_compaction_keys('router')
    assert router.route(payload)[1]


def test_ladder_once_per_compaction(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(marker, 'ladder_note', lambda: 'ladder')
    payload = {'tool_name': 'Skill', 'session_id': 'ladder', 'tool_input': {'skill': 'orchestration'}}
    assert marker.process(payload)[0] == 'ladder'
    assert marker.process(payload)[0] == ''
    state.clear_compaction_keys('ladder')
    assert marker.process(payload)[0] == 'ladder'


def test_bounded_read_uses_actual_coverage_not_requested_limit():
    path = str(HOOKS.parent / 'skills' / 'instruction_quality' / 'SKILL.md')
    def call(start, count, total, **inputs):
        return marker.read_skill_name({'tool_name': 'Read',
            'tool_input': {'file_path': path, 'limit': 2000, **inputs},
            'tool_response': {'type': 'text', 'file': {'startLine': start, 'numLines': count, 'totalLines': total}}})
    assert call(1, 104, 104) == 'instruction_quality'
    assert call(1, 104, 104, offset=0) == 'instruction_quality'
    assert call(1, 40, 104) == ''
    assert call(2, 104, 104) == ''
    assert call(1, True, 1) == ''


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-q', '-s']))
