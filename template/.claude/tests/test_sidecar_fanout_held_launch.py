#!/usr/bin/env python3
"""Proof: four sidecar_fanout launch defects around a held wave, a long hold, a review fold and a closed window.

1. A held fan-out's pending launch is cancelled when the launch is stopped: a newer launch of the same jobs
   file supersedes it, and an interrupted driver abandons a job it is still holding instead of firing it at the
   reset. Observed 2026-11-27 (a live session): a J5 driver held for a reset launched a sidecar hours after
   the session had stopped waiting for it, and a native launch of the same brief then found the live seat.
2. A hold for a plan reset over a plan that HOLDS the job now is a judgment about how soon the result is
   needed; the tool starts now and reports the facts (hold length, the fit's pace, the other plan's room, the
   machine's heavy lanes) instead of deciding a long wait alone. Observed: J5 was held ~9h against a go plan
   at 97% left.
3. A review fold places through the capacity check: its author job is not named onto a plan at its dispatch
   floor, and it carries fallback plans so a capacity-refused launch is re-placed.
4. A plan whose short window is closed is waited for at its reset, never launched on; a job named onto the
   plan waits for that plan's own reset instead of stopping. Observed 2026-11-26 (a live session, round 27):
   13 jobs launched on anthropic-secondary while its 5h window was closed until 03:00Z and all exited 10.

Run: python3 .claude/tests/test_sidecar_fanout_held_launch.py
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import job_runner
import review_panel
import sidecar_fanout as sf

TMP = Path(tempfile.mkdtemp(prefix='sf_held_'))
PROMPT = TMP / 'brief.md'
PROMPT.write_text('body\n', encoding='utf-8')
DATA = {
    'transports': {
        'anthropic': {'costModel': 'plan-quota', 'launcher': '.claude/scripts/anthropic_sidecar.sh'},
        'anthropic-secondary': {'costModel': 'plan-quota', 'planOf': 'anthropic',
                                'launcher': '.claude/scripts/anthropic_secondary_sidecar.sh',
                                'status': {'state': 'available'}},
    },
    'models': [{'transport': 'anthropic', 'id': 'host-exec-1', 'alias': 'h-exec', 'roles': ['executor']}],
}
NOW = time.time()
FIT, FLOOR = 'anthropic', 'anthropic-secondary'
SID = '00000000-0000-4000-8000-00000000d21f'


def reading(plan, used, resets_in=3 * 3600, long_used=None, long_left=None, floor=None):
    """A plan reading: a five_hour routing window `used`% spent resetting `resets_in` seconds on (`floor` sets
    its dispatch floor), plus a seven_day window `long_used`% spent (`long_left` its share of the window still
    ahead)."""
    five = {'name': 'five_hour', 'usedPercent': used, 'resetsAt': NOW + resets_in,
            'windowDurationMins': 300, 'pressure': 1.0, 'band': 'Hot'}
    if floor is not None:
        five['dispatchFloorPercent'] = floor
    windows = [five]
    if long_used is not None:
        left = 6.0 / 7.0 if long_left is None else long_left
        windows.append({'name': 'seven_day', 'usedPercent': long_used,
                        'resetsAt': NOW + left * 7 * 86400, 'windowDurationMins': 10080,
                        'pressure': 1.0, 'band': 'Hot'})
    return {'schemaVersion': 1, 'transport': plan, 'costModel': 'plan-quota', 'sourceKind': 'live',
            'observedAt': '2027-01-15T08:00:00Z', 'status': 'available',
            'quota': {'windows': windows, 'routingWindow': 'five_hour', 'bindingWindow': 'five_hour',
                      'routingBand': 'Hot', 'dispatchBand': 'Hot'}}


def reader(readings):
    def read(plan, _data=None):
        value = readings.get(plan)
        if isinstance(value, Exception):
            raise value
        return value
    return read


def job(**extra):
    return dict({'label': 'j', 'alias': 'h-exec', 'effort': 'high', 'kind': 'scout',
                 'promptFile': str(PROMPT)}, **extra)


def fanout_into(out, ident, labels):
    """The inventory another fan-out writes into `out` when it starts `labels`: all a held one has to read."""
    (Path(out) / ('fanout-%s.inventory.json' % ident)).write_text(json.dumps(
        {'schemaVersion': 1, 'fanoutId': ident, 'fanoutProcess': '2026-12-22T00:00:00Z pid=1',
         'jobs': [{'label': label, 'recordPath': str(Path(out) / (label + '.record.json'))} for label in labels]}),
        encoding='utf-8')


class LaunchCancelled(unittest.TestCase):
    """A held wave's pending launch dies with the launch it belongs to."""

    def run_job(self, inject=None, argv_extra=('-X',), before=None):
        out = Path(tempfile.mkdtemp(prefix='held_', dir=TMP))
        if before is not None:
            before(out)
        marker = out / 'launched'
        argv = [sys.executable, 'launcher.sh', '-l', 'fb', '-R', str(out / 'fb.record.json'),
                '-P', str(out / 'fb.stream'), *argv_extra]
        seen = []

        def call(a, **_kw):
            seen.append(list(a))
            marker.write_text('x', encoding='utf-8')
            return 0

        def held(*_args):  # the fingerprint taken before the launch: the last point a newer call can land before it
            if inject is not None:
                inject(out)

        with patch.object(sf.subprocess, 'call', side_effect=call), \
                patch.object(sf, '_wait_detached', return_value=(0, False)), \
                patch.object(sf, 'freeze_fingerprint', side_effect=held), \
                contextlib.redirect_stderr(io.StringIO()):
            result = sf.run_jobs([('fb', argv, str(out / 'fb.out.json'))], 1, out)
        own = [p for p in out.glob('fanout-*.inventory.json') if p.name != 'fanout-newer.inventory.json'
               and p.name != 'fanout-older.inventory.json']
        self.row = json.loads(own[0].read_text(encoding='utf-8'))['jobs'][0]
        return result['fb'], marker.exists(), seen

    def test_a_newer_fan_out_naming_the_job_cancels_the_held_launch(self):
        result, launched, _seen = self.run_job(inject=lambda out: fanout_into(out, 'newer', ['fb']))
        self.assertFalse(launched, "a newer fan-out of this job must cancel the held launch")
        self.assertEqual(result.get('exit'), None)
        self.assertEqual(result.get('supersededBy'), 'newer')
        self.assertIn('newer', str(result.get('error') or ''))
        self.assertIn('newer', self.row.get('refused', ''), "the caller that waits for admission reads why from the row")

    def test_an_older_fan_out_or_another_label_cancels_nothing(self):
        result, launched, _seen = self.run_job(before=lambda out: fanout_into(out, 'older', ['fb']))
        self.assertTrue(launched, "a fan-out that was here first is the one this launch replaces")
        self.assertEqual(result.get('exit'), 0)
        _result, launched, _seen = self.run_job(inject=lambda out: fanout_into(out, 'newer', ['other']))
        self.assertTrue(launched, "a newer fan-out of other labels cancels nothing")

    def test_an_interrupted_driver_abandons_a_job_it_is_still_holding(self):
        """A stop reaches the driver as an interrupt; the held worker must not wake at the reset and launch."""
        out = Path(tempfile.mkdtemp(prefix='stop_', dir=TMP))
        marker = out / 'launched'
        argv = [sys.executable, 'launcher.sh', '-l', 'fb', '-R', str(out / 'fb.record.json'),
                '-P', str(out / 'fb.stream'), '-X']

        class Waiting:
            """Holds the job until its reset, then launches it; a fixed driver stops before that verdict, and an
            unfixed one fires (and then ends its worker) so the proof process always finishes."""
            data = DATA
            until = time.time() + 1.5
            launched = False

            def round(self):
                pass

            def decide(self, label):
                if time.time() < self.until:
                    return sf.Verdict('wait', until=self.until)
                if not self.launched:
                    self.launched = True
                    return sf.LAUNCH
                return sf.Verdict('stop', 'probe deadline reached')

            def ended(self, label, result):
                pass

            def plan_of(self, label):
                return FIT

            def row_of(self, label):
                return None

        def call(_a, **_kw):
            marker.write_text('x', encoding='utf-8')
            return 0

        real_join = threading.Thread.join
        calls = {'n': 0}

        def join(thread, timeout=None):
            calls['n'] += 1
            if calls['n'] == 1:
                raise KeyboardInterrupt
            return real_join(thread, timeout)

        with patch.object(sf.subprocess, 'call', side_effect=call), \
                patch.object(sf, '_wait_detached', return_value=(0, False)), \
                patch.object(sf, 'freeze_fingerprint', return_value=None), \
                patch.object(threading.Thread, 'join', join), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                sf.run_jobs([('fb', argv, str(out / 'fb.out.json'))], 1, out, waves=Waiting())
            time.sleep(2.5)  # the unfixed worker would wake at its own reset and fire here
        self.assertFalse(marker.exists(), "an interrupted driver must not fire its held launch")


class TheRowSaysWhatTheDriverWillStillDo(unittest.TestCase):
    """The real driver writes it and the real reader reads it, at each point a job is between two launches."""

    def test_a_job_held_twice_for_a_reset_stays_live_until_the_driver_is_done_with_it(self):
        out = Path(tempfile.mkdtemp(prefix='row_', dir=TMP))
        record = out / 'a.record.json'
        argv = [sys.executable, 'launcher.sh', '-l', 'a', '-f', str(PROMPT), '-R', str(record), '-P', str(out / 'a.stream')]
        seen, launches = [], []

        def look(point):
            doc = sf.job_state.load_inventory(str(next(out.glob('fanout-*.inventory.json'))))
            row = doc['jobs'][0]
            job = sf.job_state.inventory_jobs(str(next(out.glob('fanout-*.inventory.json'))), doc)[0]
            seen.append((point, job.state, bool(row.get('hold')), bool(row.get('final'))))

        class Held:
            """A plan that is closed once before the job starts and once after each usage limit."""
            def __init__(self):
                self.closed = 1

            def round(self):
                pass

            def decide(self, _label):
                if self.closed:
                    self.closed -= 1
                    return sf.Verdict('wait', until=time.time() + 0.01)
                if seen or launches:
                    look('held')
                return sf.LAUNCH

            def plan_of(self, _label):
                return 'plan-one'

            def row_of(self, _label):
                return None

            def ended(self, _label, _result):
                look('ended')

            def requeue(self, _label):
                self.closed = 1

        def call(a, **_kw):
            path = a[a.index('-R') + 1]
            code = 10 if len(launches) < 2 else 0
            launches.append(path)
            job = SimpleNamespace(record=path, label='a', launch_id='L', parent_session=SID, detach=False,
                                  claimed=True)
            job_runner.Files(job).journal('ended', code=code, ran=True)
            return code

        with patch.dict(os.environ, {'HARNESS_HOOK_STATE_DIR': str(out / 'state'), 'CLAUDE_CODE_SESSION_ID': SID}), \
                patch.object(sf.subprocess, 'call', side_effect=call), \
                patch.object(sf, 'freeze_fingerprint', return_value=None), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            sf.run_jobs([('a', argv, str(out / 'a.out.json'))], 1, out, waves=Held())
            doc = sf.job_state.load_inventory(str(next(out.glob('fanout-*.inventory.json'))))
        self.assertEqual(len(launches), 3)
        row = doc['jobs'][0]
        self.assertEqual((row.get('final'), row.get('hold')), (True, None))
        held = [(state, hold, final) for point, state, hold, final in seen if point == 'held']
        self.assertEqual(held[-2:], [('waiting', True, False)] * 2, "while the reset is waited for")
        self.assertEqual({(state, final) for point, state, _, final in seen if point == 'ended'}, {('running', False)},
                         "between a job's end and the driver's next word on it")


class HoldReported(unittest.TestCase):
    """A hold over a fit is reported, not taken; a wait with no fit is still taken."""

    LANES = 'the machine\'s heavy lanes: 4 of 4 free'

    def facts(self):
        """The shared-resource fact patched where the tool has one; on the unfixed tool the case still reaches
        the decision it is about and fails there."""
        return (patch.object(sf, 'shared_resource_fact', return_value=self.LANES)
                if hasattr(sf, 'shared_resource_fact') else contextlib.nullcontext())

    def pick(self, readings, plans=(FIT, FLOOR), rest=None, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                got = sf.pick_plan('j', 'anthropic', list(plans), DATA, read=reader(readings),
                                   load={}, job=job(), rest=rest, **kw)
            except sf.JobError as exc:
                got = 'REFUSED: ' + str(exc)
        return got, err.getvalue()

    def test_a_j5_shaped_hold_starts_on_the_fit_and_reports_the_facts(self):
        # go: 97% left of its 30-day window, room 0.985 (spent faster than time); the floor plan reopens with
        # long room 1.05. Holding hours to save 0.015 of a month is the judgment the tool must not take.
        readings = {FIT: reading(FIT, 20, long_used=3, long_left=0.985),
                    FLOOR: reading(FLOOR, 99, floor=98, long_used=10)}
        with self.facts():
            got, err = self.pick(readings)
        self.assertEqual(got, FIT, err)
        self.assertNotIn('waits for the reset', err)
        self.assertIn('reopens', err)
        self.assertIn('heavy lanes', err)

    def test_a_wait_with_no_plan_holding_now_is_still_taken(self):
        spent = {'schemaVersion': 1, 'transport': FIT, 'costModel': 'plan-quota', 'status': 'exhausted'}
        readings = {FLOOR: reading(FLOOR, 99, floor=98, long_used=10), FIT: spent}
        got, err = self.pick(readings)
        self.assertEqual(got, FLOOR, err)
        self.assertIn('reopens', err)

    def test_waves_moves_a_held_job_to_the_plan_that_holds_it_now_and_says_so(self):
        readings = {FIT: reading(FIT, 20, long_used=3, long_left=0.985),
                    FLOOR: reading(FLOOR, 99, floor=98, long_used=10)}
        said = []
        slots = {'j0': sf.Slot(FLOOR, ('host-exec-1', 'high', 'scout'), (FIT, FLOOR))}
        sf._LIVE.clear()
        sf._LIVE['load'] = {}
        with self.facts():
            waves = sf.Waves(slots, DATA, reader(readings), say=said.append)
            waves.pace()
            verdict = waves.decide('j0')
        self.assertEqual(verdict.kind, 'launch', said)
        self.assertEqual(waves.plan_of('j0'), FIT)
        self.assertTrue(any('heavy lanes' in line for line in said), said)

    def test_the_shared_resource_fact_reads_the_machines_lane_pool(self):
        slot_dir = tempfile.mkdtemp(prefix='slots_', dir=TMP)
        with patch.dict(os.environ, {'HARNESS_SLOT_DIR': slot_dir, 'HARNESS_MACHINE_SLOTS': '4'}):
            fact = sf.shared_resource_fact()
        self.assertTrue(fact and '0 of 4' in fact and 'lanes' in fact, fact)


class ClosedWindowAdmission(unittest.TestCase):
    """A plan whose short window is closed is waited for at its reset, never launched on.

    Observed 2026-11-26 (a live session, round 27 driver log): 13 jobs were placed on anthropic-secondary
    while its 5h window was closed until 03:00Z, the placement line said "this job waits for the reset", and
    the driver launched them all; every one exited 10 on turn 1. A reading at a dispatch floor states the
    closed window only in its windows' headroom, which the wave's spent check did not read; and a job named
    onto the plan stopped instead of waiting for that plan's own reset, which needs no move.
    """
    CLOSED = NOW + 3 * 3600
    SIG = ('host-exec-1', 'high', 'scout')

    def closed(self, plan, five=100, long_used=10, resets_in=3 * 3600, floor=None, status="available"):
        value = reading(plan, five, resets_in=resets_in, long_used=long_used, floor=floor)
        value["status"] = status
        return value

    def waves(self, slots, readings):
        said = []
        waves = sf.Waves(slots, DATA, reader(readings), say=said.append)
        waves.pace()
        return waves, said

    def test_a_dispatch_floor_reading_waits_for_its_reset_instead_of_launching(self):
        floor = self.closed(FLOOR, five=98, resets_in=3 * 3600, floor=98, status="dispatch-floor")
        slots = {"j0": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR)), "j1": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR))}
        waves, said = self.waves(slots, {FIT: floor, FLOOR: floor})
        verdict = waves.decide("j0")
        self.assertEqual(verdict.kind, "wait", said)
        self.assertEqual(verdict.until, self.CLOSED)
        self.assertEqual(waves.decide("j1").kind, "wait", said)

    def test_a_named_plan_waits_for_its_own_reset_instead_of_stopping(self):
        waves, said = self.waves({"j0": sf.Slot(FLOOR, self.SIG, ())}, {FLOOR: self.closed(FLOOR)})
        verdict = waves.decide("j0")
        self.assertEqual(verdict.kind, "wait", said)
        self.assertEqual(verdict.until, self.CLOSED)

    def test_a_named_plan_waits_for_a_usage_limit_reset(self):
        # Both windows read spent, so the row names no reopen time; the result's usage-limit reset is the one fact.
        spent = self.closed(FLOOR, long_used=100)
        waves, said = self.waves({"j0": sf.Slot(FLOOR, self.SIG, ()), "j1": sf.Slot(FLOOR, self.SIG, ())}, {FLOOR: spent})
        waves.ended("j0", {"exit": sf.USAGE_LIMIT_EXIT, "plan": FLOOR, "limitResetsAt": NOW + 900})
        verdict = waves.decide("j1")
        self.assertEqual(verdict.kind, "wait", said)
        self.assertEqual(verdict.until, NOW + 900)

    def test_a_closed_plan_moves_the_job_to_a_sibling_that_holds_it(self):
        slots = {"j0": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR))}
        waves, said = self.waves(slots, {FIT: reading(FIT, 20, long_used=0), FLOOR: self.closed(FLOOR)})
        verdict = waves.decide("j0")
        self.assertEqual(verdict.kind, "launch", said)
        self.assertEqual(waves.plan_of("j0"), FIT)

    def test_a_job_moved_off_a_refusing_plan_is_charged_to_its_new_one(self):
        """No job of the fan-out was placed on the new plan, so nothing had read it before the move."""
        waves, said = self.waves({"j0": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR))},
                                 {FIT: reading(FIT, 20, long_used=0), FLOOR: reading(FLOOR, 20, long_used=0)})
        waves.pace()
        self.assertEqual((waves.decide("j0").kind, waves.plan_of("j0")), ("launch", FLOOR), said)
        waves.moved("j0", FIT)
        self.assertEqual(waves.states[FLOOR].flying, {})
        reserve = waves.states[FIT].reserve()
        self.assertTrue(reserve and all(points > 0 for points in reserve.values()), reserve)

    def test_a_closed_plan_with_no_future_reset_still_stops_a_named_job(self):
        waves, said = self.waves({"j0": sf.Slot(FLOOR, self.SIG, ())},
                                 {FLOOR: self.closed(FLOOR, resets_in=-60)})
        self.assertEqual(waves.decide("j0").kind, "stop", said)

    def test_a_placement_wait_survives_a_reading_that_cannot_be_taken(self):
        # The placement read a closed 5h window; a meter rate limit at the start returns no windows, and the
        # wave must still wait for the reset the placement named.
        slots = {"j0": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR), None, self.CLOSED)}
        said = []
        waves = sf.Waves(slots, DATA, lambda plan, table=None: None, say=said.append)
        waves.pace()
        verdict = waves.decide("j0")
        self.assertEqual(verdict.kind, "wait", said)
        self.assertEqual(verdict.until, self.CLOSED)

    def test_a_placement_wait_gives_way_when_the_reading_comes_back_with_room(self):
        readings = {FIT: None, FLOOR: None}
        slots = {"j0": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR), None, self.CLOSED)}
        waves, said = self.waves(slots, readings)
        readings[FLOOR] = reading(FLOOR, 20, long_used=0)
        self.assertEqual(waves.decide("j0").kind, "launch", said)

    def test_an_unreadable_plan_with_no_placement_wait_still_launches(self):
        waves, said = self.waves({"j0": sf.Slot(FLOOR, self.SIG, (FIT, FLOOR))}, {FIT: None, FLOOR: None})
        self.assertEqual(waves.decide("j0").kind, "launch", said)

    def test_fanout_waves_keeps_a_placement_wait_even_when_no_plan_reads(self):
        saved = dict(sf.SLOTS)
        sf.SLOTS.clear()
        sf.SLOTS["j0"] = sf.Slot(FLOOR, self.SIG, (FIT, FLOOR), None, self.CLOSED)
        try:
            with patch.object(sf.provider_bands, "read_capacity", lambda *a, **k: None):
                waves = sf.fanout_waves([("j0", [], "out")], DATA)
        finally:
            sf.SLOTS.clear()
            sf.SLOTS.update(saved)
        self.assertIsNotNone(waves)
        self.assertEqual(waves.decide("j0").kind, "wait")


class FoldPlaced(unittest.TestCase):
    """The fold author is placed by capacity, never onto a floor plan, and carries a spare."""

    def fold_args(self, **extra):
        import types
        args = types.SimpleNamespace(fold_alias='h-exec', fold_effort='high',
                                     fold='.claude/commands/agents/review_fold.md')
        for key, value in extra.items():
            setattr(args, key, value)
        return args

    def test_a_fold_is_not_named_onto_the_plan_its_seats_paid(self):
        spec = review_panel.fold_probe(self.fold_args(), [{'plan': FIT}, {'plan': FIT}], DATA)
        self.assertNotIn('plan', spec, "the fold's payer is a preference the capacity check must place")
        self.assertEqual(review_panel.fold_payer(self.fold_args(), [{'plan': FIT}, {'plan': FIT}], DATA), FIT)

    def test_a_preferred_plan_that_fits_is_picked_and_the_others_remain_spares(self):
        readings = {FIT: reading(FIT, 20), FLOOR: reading(FLOOR, 40)}
        rest = []
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = sf.pick_plan('fold', 'anthropic', [FIT, FLOOR], DATA, read=reader(readings),
                               load={}, job=job(), rest=rest, prefer=FLOOR)
        self.assertEqual(got, FLOOR, err.getvalue())
        self.assertIn(FIT, rest, "a refused launch must have a spare to re-place to")

    def test_a_fold_placed_on_its_payer_is_never_taken_at_the_payers_floor(self):
        readings = {FIT: reading(FIT, 20), FLOOR: reading(FLOOR, 99, floor=98, long_used=10)}
        got, err = HoldReported.pick(self, readings)
        self.assertEqual(got, FIT, err)

    def test_a_fold_with_no_fitting_plan_refuses_with_the_reset(self):
        readings = {FLOOR: reading(FLOOR, 99, floor=98, long_used=10)}
        got, _err = HoldReported.pick(self, readings, plans=(FLOOR,), wait=False)
        self.assertTrue(got.startswith('REFUSED:'), got)
        self.assertIn('reopens', got)

    def test_the_fold_job_carries_its_other_fitting_plans_as_fallbacks(self):
        readings = {FIT: reading(FIT, 20), FLOOR: reading(FLOOR, 40)}
        sf.FALLBACKS.clear()
        sf.PLACED.clear()
        with patch.object(sf.provider_bands, 'read_capacity', reader(readings)):
            sf.plan_job(dict(job(), label='review-fold-0', alias='h-exec'),
                        DATA, TMP, prefer=FLOOR)
        self.assertTrue(sf.FALLBACKS.get('review-fold-0'), "a capacity-refused fold launch needs a spare")


if __name__ == '__main__':
    unittest.main()
