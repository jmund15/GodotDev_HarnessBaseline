#!/usr/bin/env python3
"""Triage admits no stage; the harness path predicates; rigor and mode read and recorded per task and session."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'tools'))
import triage
import task_record

RIGORS = ('light', 'normal', 'thorough')


def test_no_table_admits_a_stage():
    """Sizing is the drive's stated judgment (drive_spine.md §Sizing): triage prints facts and admits nothing."""
    cli = subprocess.run([sys.executable, str(HERE.parent / 'tools/triage.py'), 'admits', 'candidate-lenses',
                          '--staged'], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8')
    assert cli.returncode == 2 and 'invalid choice' in cli.stderr, (cli.returncode, cli.stderr)
    assert not hasattr(triage, 'admits') and not hasattr(triage, 'current')


def test_harness_path_predicates_name_the_split():
    import _claude_scope as scope
    for path in ('.claude/rules/x.md', 'CLAUDE.md', 'Jmodot/CLAUDE.md', 'docs/claude.md', 'MEMORY.md',
                 '.claude/worktrees/x4/.claude/tools/t.py'):
        assert scope.is_harness_path(path), path
    for path in ('src/a.cs', 'README.md', 'Combat/Demo.cs'):
        assert not scope.is_harness_path(path), path
    for path in ('.claude/tools/t.py', '.claude/hooks/h.json', '.claude/settings.project.json', '.claude/tests/t.js',
                 '.claude/tools/proxy.mjs', '.claude/tools/launch.cjs',
                 # data a tool reads changes what runs: a schema, the adaptation seam, a registry
                 '.claude/skills/project_subsystems/adaptation.json', '.claude/schemas/evidence.json',
                 '.claude/reference/external_models.json'):
        assert scope.is_executable_harness_path(path), path
    for path in ('.claude/rules/x.md', 'CLAUDE.md', 'src/a.py', '.claude/plans/p.json', '.claude/scratch/s.json',
                 '.claude/logs/l.json', '.claude/orchestration_metrics.jsonl'):
        assert not scope.is_executable_harness_path(path), path
    assert scope.is_prose_harness_scope([".claude/commands/x.md", ".claude/plans/p.json"])
    assert not scope.is_prose_harness_scope([".claude/commands/x.md", ".claude/tools/x.py"])
    assert not scope.is_prose_harness_scope([])


def _rigor_cli(args, env):
    return subprocess.run([sys.executable, str(HERE.parent / 'tools/triage.py'), 'rigor'] + args,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', env=env)


def _rigor_env(tmp_path, session=None):
    env = dict(os.environ, HARNESS_TASK_RECORD_DIR=str(tmp_path / 'records'),
               CLAUDE_PROJECT_DIR=str(tmp_path))
    env.pop('CLAUDE_CODE_SESSION_ID', None)
    if session:
        env['CLAUDE_CODE_SESSION_ID'] = session
    return env


def test_rigor_cli_prints_recorded_then_default(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    task_record.open_record('cli-recorded', 'cli-session-one', 'Recorded')
    task_record.set_fields('cli-recorded', rigor='thorough')
    task_record.open_record('cli-plain', 'cli-session-one', 'Plain')
    task_record.set_fields('cli-plain', files=['docs/unmatched.md'])
    env = _rigor_env(tmp_path)
    recorded = _rigor_cli(['--task', 'cli-recorded'], env)
    assert recorded.returncode == 0 and recorded.stdout.strip() == 'thorough', recorded.stderr
    default = _rigor_cli(['--task', 'cli-plain'], env)
    assert default.returncode == 0 and default.stdout.strip() == 'normal', default.stderr


def test_rigor_default_reads_the_record_scope_files_never_a_legacy_triage_block(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)
    adaptation = tmp_path / '.claude/skills/project_subsystems/adaptation.json'
    adaptation.parent.mkdir(parents=True)
    adaptation.write_text(json.dumps({'rigor_defaults': {
        'side': {'paths': ['side/**'], 'level': 'light'},
        'core': {'paths': ['core/**'], 'level': 'thorough'}}}), encoding='utf-8')
    task_record.open_record('scoped', 'scope-session', 'Scoped')
    task_record.set_fields('scoped', files=['core/engine.py'])
    task_record._mutate('scoped', lambda state: state.update(triage={
        'fields': {'reach': 'local'}, 'paths': ['side/helper.py']}))
    assert triage.rigor('scoped', tmp_path) == 'thorough'


def test_rigor_set_with_task_writes_that_record(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    task_record.open_record('set-named', 'set-session-one', 'Named')
    env = _rigor_env(tmp_path, session='set-session-one')
    done = _rigor_cli(['--set', 'light', '--task', 'set-named'], env)
    assert done.returncode == 0, done.stderr
    assert task_record.load('set-named')['rigor'] == 'light'


def test_rigor_set_without_task_writes_the_latest_session_record(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    task_record.open_record('set-older', 'set-session-two', 'Older')
    task_record._mutate('set-older', lambda state: state.update(updated='2026-01-01T00:00:00'))
    task_record.open_record('set-newer', 'set-session-two', 'Newer')
    task_record._mutate('set-newer', lambda state: state.update(updated='2026-02-01T00:00:00'))
    env = _rigor_env(tmp_path, session='set-session-two')
    done = _rigor_cli(['--set', 'light'], env)
    assert done.returncode == 0, done.stderr
    assert task_record.load('set-newer')['rigor'] == 'light'
    assert task_record.load('set-older').get('rigor') is None


def test_rigor_set_without_any_record_opens_a_session_record(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    env = _rigor_env(tmp_path, session='abcdef1234567890')
    done = _rigor_cli(['--set', 'light'], env)
    assert done.returncode == 0, done.stderr
    record = task_record.load('session-abcdef12')
    assert record['rigor'] == 'light' and record['title'] == 'session rigor', record


def test_rigor_read_prefers_the_session_level_over_a_later_record(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'readfirst-session')
    task_record.open_record('read-level', 'readfirst-session', 'Level')
    task_record.set_fields('read-level', rigor='light')
    task_record._mutate('read-level', lambda state: state.update(updated='2026-01-01T00:00:00'))
    task_record.open_record('read-later', 'readfirst-session', 'Later')
    task_record._mutate('read-later', lambda state: state.update(updated='2026-02-01T00:00:00'))
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'readsecond-session')
    task_record.open_record('read-other', 'readsecond-session', 'Other session')
    task_record.set_fields('read-other', rigor='thorough')
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'readfirst-session')
    assert triage.rigor(root=tmp_path) == 'light'
    assert triage.rigor(root=tmp_path, session_id='readsecond-session') == 'thorough'


def test_rigor_read_keeps_the_last_named_level_when_an_older_level_record_is_written(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    task_record.open_record('named-first', 'named-session', 'First')
    task_record.set_fields('named-first', rigor='light')
    task_record._mutate('named-first', lambda state: state.update(rigorAt='2026-01-01T00:00:00'))
    task_record.open_record('named-last', 'named-session', 'Last')
    task_record.set_fields('named-last', rigor='normal')
    task_record.set_fields('named-first', next_action='unrelated write')
    assert triage.rigor(root=tmp_path, session_id='named-session') == 'normal'


def test_rigor_read_survives_a_write_to_another_record(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    task_record.open_record('survive-level', 'survive-session', 'Level')
    task_record.set_fields('survive-level', rigor='light')
    task_record.open_record('survive-other', 'survive-session', 'Other')
    task_record.set_fields('survive-other', next_action='unrelated write')
    assert triage.rigor(root=tmp_path, session_id='survive-session') == 'light'


def _mode_cli(args, env):
    return subprocess.run([sys.executable, str(HERE.parent / 'tools/triage.py'), 'mode'] + args,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', env=env)


def _mode_env(tmp_path, session=None):
    return _rigor_env(tmp_path, session)


def _plant_marker(root, session):
    path = Path(root) / '.claude' / 'scratch' / 'overnight' / ('active-' + session + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'goal': 'drive', 'session_id': session, 'armed_at': __import__('time').time()}),
                    encoding='utf-8')


def test_mode_reads_the_record_then_the_marker(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'mode-session')
    task_record.open_record('mode-task', 'mode-session', 'Mode')
    for value in triage.MODES:
        task_record.set_fields('mode-task', mode=value)
        record = task_record.load('mode-task')
        assert record['mode'] == value and record.get('modeAt'), record
        assert triage.mode(task_id='mode-task', root=tmp_path) == value
    env = _mode_env(tmp_path, session='mode-session')
    printed = _mode_cli(['--task', 'mode-task'], env)
    assert printed.returncode == 0 and printed.stdout.strip() == 'unattended', printed.stderr
    assert _mode_cli(['--set', 'fix-now', '--task', 'mode-task'], env).returncode == 0
    assert task_record.load('mode-task')['mode'] == 'fix-now'
    assert _mode_cli(['--task', 'mode-task'], env).stdout.strip() == 'fix-now'
    # No recorded mode: a live /overnight marker for this session reads unattended, its absence attended.
    assert triage.mode(root=tmp_path, session_id='fresh-session') == 'attended'
    _plant_marker(tmp_path, 'fresh-session')
    assert triage.mode(root=tmp_path, session_id='fresh-session') == 'unattended'
    assert triage.mode(root=tmp_path, session_id='other-session') == 'attended'
    # The run stays armed until the owner stops it, however old its marker.
    (tmp_path / '.claude' / 'scratch' / 'overnight' / 'active-fresh-session.json').write_text(
        json.dumps({'goal': 'drive', 'session_id': 'fresh-session', 'armed_at': time.time() - 17 * 3600}),
        encoding='utf-8')
    assert triage.mode(root=tmp_path, session_id='fresh-session') == 'unattended'


def test_mode_refuses_an_unknown_recorded_value(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_TASK_RECORD_DIR', str(tmp_path / 'records'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    task_record.open_record('bad-mode', 'mode-session', 'Bad mode')
    task_record._mutate('bad-mode', lambda state: state.update(mode='sometimes'))
    try:
        triage.mode(task_id='bad-mode', root=tmp_path)
    except ValueError as exc:
        assert 'sometimes' in str(exc)
    else:
        raise AssertionError('an unknown recorded mode was accepted')


def main():
    return 1 if pytest.main(['-q', str(Path(__file__).resolve())]) != 0 else 0


if __name__ == '__main__':
    sys.exit(main())
