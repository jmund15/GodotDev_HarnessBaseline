#!/usr/bin/env python3
"""A fan-out returns a capacity refusal it can already see in the launch call itself.

`sidecar_fanout.admission_refusal` decides, from the capacity readers `pick_plan` uses, whether each job of
a jobs file can be admitted now. `plan_job` and `main` call that one function: a named plan
without room refuses (a pinned plan never falls back), an unpinned job refuses only when no plan of its
route has room, and an unreadable or stale reading decides nothing (the launcher's own gate still runs).
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / '.claude' / part) for part in ('tools', 'scripts', 'hooks')]
import anthropic_capacity_probe as probe
import model_registry
import provider_bands
import provider_capacity
import sidecar_fanout as sf

TMP = Path(tempfile.mkdtemp(prefix='sf_admission_'))
PROMPT = TMP / 'p.md'
PROMPT.write_text('body\n', encoding='utf-8')
DATA = model_registry.load()
PLANS = model_registry.plans_of('anthropic', DATA)
PAID = PLANS[0]
OTHER = PLANS[1]
ALIAS = next(m['alias'] for m in model_registry.available_models(DATA) if m['transport'] == 'anthropic')


def reading(plan, five=4, seven=10, now=None):
    now = time.time() if now is None else now
    value = probe.summarize({
        'five_hour': {'utilization': five, 'resets_at': now + 13030},
        'seven_day': {'utilization': seven, 'resets_at': now + 2830},
        'extra_usage': {'is_enabled': False}, 'limits': [],
    }, now=now)
    value['transport'] = plan
    return value


def planted(table):
    """A capacity reader answering `table[plan]`: a reading, None (no fresh reading) or an exception to raise."""
    def read(transport, data=None, live=True):
        value = table.get(transport)
        if isinstance(value, Exception):
            raise value
        return value
    return read


def job(label='fix-r3', plan=None, alias=ALIAS):
    out = {'label': label, 'alias': alias, 'promptFile': str(PROMPT), 'kind': 'scout', 'effort': 'medium'}
    if plan:
        out['plan'] = plan
    return out


FLOOR = reading(PAID, seven=99)
SPENT = reading(PAID, seven=100)
ROOMY = reading(PAID, seven=10)


def everyone(value):
    return {name: dict(value, transport=name) for name in PLANS}


def plan(entry, table):
    with patch.object(provider_bands, 'read_capacity', planted(table)), \
            patch.object(sf, 'plan_load', lambda data: {}), \
            contextlib.redirect_stderr(io.StringIO()):
        return sf.plan_job(dict(entry), DATA, TMP)


class Admission(unittest.TestCase):
    def test_a_named_plan_without_room_raises_naming_the_job_before_any_process(self):
        with patch('subprocess.Popen', side_effect=AssertionError('process started')), \
                self.assertRaises(sf.JobError) as caught:
            plan(job(plan=PAID), {PAID: FLOOR, OTHER: dict(ROOMY, transport=OTHER)})
        text = str(caught.exception)
        for bit in ('fix-r3', '99% dispatch floor', 'seven_day', 'resets', 'plan with room'):
            self.assertIn(bit, text)

    def test_a_spent_named_plan_raises_with_its_window_and_reset(self):
        with self.assertRaises(sf.JobError) as caught:
            plan(job(plan=PAID), {PAID: SPENT})
        text = str(caught.exception)
        self.assertIn('Exhausted', text)
        self.assertIn('resets', text)

    def test_a_named_plan_with_room_plans(self):
        label, argv, _out = plan(job(plan=PAID), {PAID: ROOMY})
        self.assertEqual(label, 'fix-r3')

    def test_an_unreadable_or_stale_named_plan_decides_nothing(self):
        for value in (None, RuntimeError('probe failed')):
            label, _argv, _out = plan(job(plan=PAID), {PAID: value})
            self.assertEqual(label, 'fix-r3')

    def test_a_named_plan_on_a_closed_short_window_records_the_reset_it_waits_for(self):
        closed = reading(PAID, five=100, seven=10)
        sf.SLOTS.pop('fix-r3', None)
        plan(job(plan=PAID), {PAID: closed})
        self.assertGreater(sf.SLOTS['fix-r3'].reopens_at, time.time(),
                           "a pinned placement's wait must reach the wave, which may read no window later")

    def test_an_unpinned_job_moves_to_the_plan_with_room(self):
        table = {PAID: FLOOR, OTHER: dict(ROOMY, transport=OTHER)}
        _label, argv, _out = plan(job(), table)
        self.assertEqual(sf.plan_of(argv), OTHER, argv)

    def test_an_unpinned_job_with_no_plan_in_room_is_refused_naming_each_plan(self):
        with self.assertRaises(sf.JobError) as caught:
            plan(job(), everyone(FLOOR))
        text = str(caught.exception)
        self.assertIn('no plan of anthropic has room', text)
        self.assertIn(PAID, text)
        self.assertIn(OTHER, text)

    def test_an_unpinned_job_with_an_unreadable_plan_is_not_refused_here(self):
        table = everyone(FLOOR)
        table[OTHER] = None
        self.assertIsNone(sf.admission_refusal([job()], DATA, read=planted(table)))

    def test_an_unpinned_job_with_every_plan_unreadable_launches_with_a_warning(self):
        err = io.StringIO()
        with patch.object(provider_bands, 'read_capacity', planted({name: None for name in PLANS})), \
                patch.object(sf, 'plan_load', lambda data: {}), contextlib.redirect_stderr(err):
            label, argv, _out = sf.plan_job(job(), DATA, TMP)
        self.assertEqual(label, 'fix-r3')
        self.assertTrue(any(PAID in str(arg) or OTHER in str(arg) for arg in argv), argv)
        self.assertIn('can be read', err.getvalue())

    def test_a_rate_limited_meter_with_a_fresh_good_reading_places_the_job(self):
        fallback = dict(ROOMY, sourceKind='cache',
                        liveFailure={'kind': 'rate-limit', 'message': 'meter rate limited'})
        label, _argv, _out = plan(job(), {PAID: fallback})
        self.assertEqual(label, 'fix-r3')

    def test_an_exhausted_reading_still_refuses(self):
        with self.assertRaises(sf.JobError) as caught:
            plan(job(), everyone(SPENT))
        self.assertIn('has room', str(caught.exception))

    def test_one_message_names_every_refused_job_and_leaves_the_rest(self):
        jobs = [job('a', plan=PAID), job('b', plan=PAID), job('c', plan=OTHER), job('d')]
        table = {PAID: FLOOR, OTHER: dict(ROOMY, transport=OTHER)}
        text = sf.admission_refusal(jobs, DATA, read=planted(table))
        self.assertIn('a, b', text)
        for label in ('c', 'd'):
            self.assertNotIn('job %s' % label, text)
        self.assertEqual(text.count('99% dispatch floor'), 1)

    def test_an_unpinned_job_on_a_route_with_one_plan_reads_no_capacity(self):
        single = next(m for m in model_registry.available_models(DATA)
                      if len(model_registry.plans_of(m['transport'], DATA)) == 1)

        def read(*args, **kwargs):
            raise AssertionError('capacity read')
        self.assertIsNone(sf.admission_refusal([job(alias=single['alias'])], DATA, read=read))

    def test_a_job_naming_a_plan_the_route_does_not_have_is_left_to_plan_job(self):
        self.assertIsNone(sf.admission_refusal([job(plan='no-such-plan')], DATA, read=planted(everyone(FLOOR))))

    def test_main_returns_the_refusal_before_the_detached_driver_starts(self):
        jobs = TMP / 'jobs.json'
        jobs.write_text(json.dumps([job(plan=PAID)]), encoding='utf-8')
        err = io.StringIO()
        with patch.object(provider_bands, 'read_capacity', planted({PAID: FLOOR})), \
                patch.object(sf, 'detach_driver', side_effect=AssertionError('driver started')), \
                patch.object(sf, 'run_jobs', side_effect=AssertionError('jobs ran')), \
                contextlib.redirect_stderr(err):
            code = sf.main([str(jobs), '--out-dir', str(TMP / 'out'), '--detach'])
        self.assertEqual(code, 2)
        self.assertIn('99% dispatch floor', err.getvalue())


class NoRoomAdmission(unittest.TestCase):
    """`sidecar_fanout.py` refuses a no-room job in its own call; `provider_capacity.reading` re-reads a blocking
    cached reading live, so a plan the owner reset by hand is not refused on the old one."""

    def call(self, table, jobs, flags=()):
        path = TMP / 'admit_jobs.json'
        path.write_text(json.dumps(jobs), encoding='utf-8')
        err = io.StringIO()
        admitted = AssertionError('admitted')
        with patch.object(provider_bands, 'read_capacity', lambda t, d=None, **k: planted(table)(t)), \
                patch.object(sf, 'plan_job', side_effect=admitted), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = sf.main([str(path), '--out-dir', str(TMP / 'admit_out'), *flags])
            except AssertionError as exc:
                if exc is not admitted:
                    raise
                return ''
        self.assertEqual(code, 2, err.getvalue())
        return err.getvalue()

    def test_a_fanout_with_a_named_no_room_plan_is_refused(self):
        for flags in ((), ('--detach',)):
            reason = self.call({PAID: FLOOR}, [job(plan=PAID)], flags)
            for bit in ('fix-r3', '99% dispatch floor', 'resets'):
                self.assertIn(bit, reason)

    def test_an_unpinned_job_with_another_plan_in_room_is_allowed(self):
        self.assertEqual(self.call({PAID: FLOOR, OTHER: dict(ROOMY, transport=OTHER)}, [job()]), '')

    def test_every_job_on_a_refused_plan_is_named(self):
        self.assertIn('fix-r3', self.call(everyone(FLOOR), [job()]))
        self.assertIn('fix-r3, b', self.call({PAID: FLOOR}, [job(plan=PAID), job('b', plan=PAID)]))

    def test_an_exhausted_plan_is_refused(self):
        self.assertIn('Exhausted', self.call({PAID: SPENT}, [job(plan=PAID)]))

    def test_confirmation_uses_the_real_reader_and_obeys_its_cooldown(self):
        cache = TMP / 'confirmation_cache.json'
        for status in ('full', 'reset', 'cooldown'):
            now = time.time()
            old = reading(PAID, seven=99, now=now - 10)
            old['observedAt'] = provider_capacity._utc(now - 10)
            blob = {PAID: old}
            if status == 'cooldown':
                blob[provider_capacity.RATE_LIMIT_KEY] = {PAID: now + 100}
            cache.write_text(json.dumps(blob), encoding='utf-8')
            answer = reading(PAID, seven=99 if status == 'full' else 10)
            with patch.dict(os.environ, {'PROVIDER_CAPACITY_CACHE': str(cache)}), \
                    patch.object(provider_capacity, '_run_probe', return_value=answer) as probe_call, \
                    contextlib.redirect_stderr(io.StringIO()):
                refusal = sf.admission_refusal([job(plan=PAID)], DATA)
            self.assertEqual(bool(refusal), status == 'full', (status, refusal))
            self.assertEqual(probe_call.call_count, 0 if status == 'cooldown' else 1, status)


class WinnerWithNoReadableRoom(unittest.TestCase):
    """A plan can win with no readable room reading (a reopening or headroom-only row), so `place_job` built no
    load; admission still charges the winner and admits the job."""

    def test_a_winner_without_a_built_load_is_charged_and_admitted(self):
        placed = sf.Placement([], {}, {}, [{'transport': PAID}], False, None, [])
        with patch.object(sf, 'place_job', lambda *a, **k: placed), \
                patch.object(sf, 'plan_load', lambda data: {}), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(sf.admission_refusal([job(plan=PAID)], DATA))


if __name__ == '__main__':
    unittest.main()
