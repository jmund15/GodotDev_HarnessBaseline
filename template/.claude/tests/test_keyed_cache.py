"""Proof for hooks/_keyed_cache.py (F32): the one per-checkout JSON cache `_reach.declared` and the census's artifact
fields share. Each case plants a hook-state directory of its own."""
import json
import os
import subprocess
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(os.path.dirname(HERE), 'hooks')
sys.path.insert(0, HOOKS)
import _keyed_cache as cache  # noqa: E402

NAME = 'probe_cache.json'


class Suite:
    def __init__(self):
        self.failures, self.count = [], 0

    def check(self, ok, label, detail=''):
        self.count += 1
        print('%-4s %s' % ('ok' if ok else 'FAIL', label))
        if not ok:
            self.failures.append(label + (': ' + detail if detail else ''))

    def guard(self, name, fn):
        try:
            fn()
        except Exception:
            self.check(False, name + ' raised', traceback.format_exc(limit=2).strip().splitlines()[-1])


S = Suite()


def planted(fn):
    with tempfile.TemporaryDirectory() as state:
        previous = os.environ.get('HARNESS_HOOK_STATE_DIR')
        os.environ['HARNESS_HOOK_STATE_DIR'] = state
        try:
            return fn(state)
        finally:
            if previous is None:
                os.environ.pop('HARNESS_HOOK_STATE_DIR', None)
            else:
                os.environ['HARNESS_HOOK_STATE_DIR'] = previous


def test_an_entry_is_read_back_only_under_its_own_signature():
    def run(_state):
        S.check(cache.get(NAME, 'a', 's1') is None, 'keyed cache: no file is a miss')
        S.check(cache.put(NAME, 'a', 's1', {'x': [1]}, 8), 'keyed cache: a put reports it wrote')
        S.check(cache.get(NAME, 'a', 's1') == {'x': [1]}, 'keyed cache: the same signature reads the payload back')
        S.check(cache.get(NAME, 'a', 's2') is None, 'keyed cache: another signature is a miss')
        S.check(cache.get(NAME, 'b', 's1') is None, 'keyed cache: another key is a miss')
    planted(run)


def test_the_newest_stores_are_kept_and_a_restore_refreshes_its_key():
    def run(_state):
        for key in ('a', 'b', 'c'):
            cache.put(NAME, key, 's', key, 3)
        cache.put(NAME, 'a', 's', 'a2', 3)
        cache.put(NAME, 'd', 's', 'd', 3)
        got = {key: cache.get(NAME, key, 's') for key in 'abcd'}
        S.check(got == {'a': 'a2', 'b': None, 'c': 'c', 'd': 'd'},
                'keyed cache: the oldest store goes, a re-stored key counts as new', repr(got))
    planted(run)


def test_an_old_shape_file_reads_as_a_miss_and_is_replaced():
    def run(state):
        with open(os.path.join(state, NAME), 'w', encoding='utf-8') as fh:
            json.dump({'__fields_digest__': 'abc', 'root': {'f': [1, 2, ['x']]}}, fh)
        S.check(cache.get(NAME, 'root', 'abc') is None, 'keyed cache: an entry in the old shape is a miss')
        cache.put(NAME, 'root', 'abc', 1, 8)
        with open(os.path.join(state, NAME), encoding='utf-8') as fh:
            held = json.load(fh)
        S.check(sorted(held) == ['root'], 'keyed cache: the put drops the old-shape debris', repr(held))
    planted(run)


def test_a_torn_or_unwritable_cache_loses_only_the_speed_up():
    def run(state):
        with open(os.path.join(state, NAME), 'w', encoding='utf-8') as fh:
            fh.write('{not json')
        S.check(cache.get(NAME, 'a', 's') is None, 'keyed cache: a torn file is a miss, never a raise')
        blocker = os.path.join(state, 'blocked')
        open(blocker, 'w').close()
        os.environ['HARNESS_HOOK_STATE_DIR'] = os.path.join(blocker, 'sub')
        S.check(cache.put(NAME, 'a', 's', 1, 8) is False, 'keyed cache: a state dir that cannot exist is a False put')
    planted(run)


def test_concurrent_puts_from_other_processes_all_survive():
    def run(state):
        code = ('import sys; sys.path.insert(0, %r); import _keyed_cache as c; '
                'c.put(%r, sys.argv[1], "s", sys.argv[1], 8)' % (HOOKS, NAME))
        procs = [subprocess.Popen([sys.executable, '-c', code, key]) for key in 'abcdef']
        for proc in procs:
            proc.wait()
        got = {key: cache.get(NAME, key, 's') for key in 'abcdef'}
        S.check(all(got[key] == key for key in 'abcdef'),
                'keyed cache: six concurrent puts each keep their entry (the read-modify-write is locked)', repr(got))
    planted(run)


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn):
            S.guard(name, fn)
    for failure in S.failures:
        print('FAIL detail: ' + failure)
    print('%d checks, %d failures' % (S.count, len(S.failures)))
    sys.exit(bool(S.failures))
