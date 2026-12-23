"""Proof for the per-checkout declaration cache in hooks/_reach.py (F32). Each case plants a hook-state directory."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'hooks'))
import _reach  # noqa: E402

DECL = [_reach.Decl('a.md', 'x', (('path', 'y'),), 1, 'edit', '')]


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    return tmp_path


def test_an_entry_is_read_back_only_under_its_own_root_and_signature():
    assert _reach._cached('a', 's1') is None
    _reach._store('a', 's1', DECL)
    assert _reach._cached('a', 's1') == DECL
    assert _reach._cached('a', 's2') is None and _reach._cached('b', 's1') is None


def test_the_newest_checkouts_are_kept_and_a_restore_refreshes_its_key(monkeypatch):
    monkeypatch.setattr(_reach, 'CACHE_ROOTS', 3)
    for root in ('a', 'b', 'c', 'a', 'd'):
        _reach._store(root, 's', DECL)
    assert [root for root in 'abcd' if _reach._cached(root, 's')] == ['a', 'c', 'd']


def test_a_torn_old_shape_or_unwritable_cache_loses_only_the_speed_up(state, monkeypatch):
    cache = state / _reach.CACHE_NAME
    cache.write_text('{not json', encoding='utf-8')
    assert _reach._cached('a', 's') is None
    cache.write_text(json.dumps({'__fields_digest__': 'abc', _reach._cache_key('a'): {'f': [1]}}), encoding='utf-8')
    assert _reach._cached('a', 's') is None
    _reach._store('a', 's', DECL)
    assert list(json.loads(cache.read_text(encoding='utf-8'))) == [_reach._cache_key('a')]
    blocker = state / 'blocked'
    blocker.write_text('', encoding='utf-8')
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', os.path.join(str(blocker), 'sub'))
    _reach._store('a', 's', DECL)
