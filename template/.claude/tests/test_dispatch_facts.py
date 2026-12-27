#!/usr/bin/env python3
"""dispatch_facts proof: the facts a launch's `--check` prints (pin, brief size, named files, tier, ladder row, shape
rating), over a planted roster and archive files."""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

CLAUDE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CLAUDE / folder) for folder in ('hooks', 'tools', 'tests')]
import dispatch_facts  # noqa: E402
import orchestration_metrics  # noqa: E402


class DispatchFacts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='dispatch-facts-')
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        registry = json.loads((CLAUDE / 'reference/external_models.json').read_text(encoding='utf-8'))
        row = next(row for row in registry['models'] if row.get('transport') == 'codex' and 'fanout' in row.get('roles', []))
        registry['aliasHistory'] = {}
        registry['models'] = [dict(row, alias='fixture-sol', id='fixture-model', version='fixture-model', roles=['fanout'])]
        for transport in registry['transports'].values():
            transport['imageRoute'] = {'state': 'unverified'}
        self.roster = self.work / 'registry.json'
        self.roster.write_text(json.dumps(registry), encoding='utf-8')
        self.brief = self.work / 'brief.md'
        self.brief.write_text('Reply READY.\n', encoding='utf-8')

    def facts(self, shape='scout'):
        """The facts of one launch. The verdict module reads its files from constants fixed at import, so they are pointed
        at this case's folder."""
        data = self.work / '.claude'
        planted = dict(ARCHIVE=str(data / 'orchestration_metrics.jsonl'))
        with contextlib.chdir(CLAUDE.parent), mock.patch.dict(os.environ, HARNESS_MODEL_REGISTRY=str(self.roster)), \
                mock.patch.multiple(orchestration_metrics, **planted):
            return '\n'.join(dispatch_facts.fact_lines(CLAUDE, 'fixture-sol', 'high', shape, '', str(self.brief)))

    def test_check_brief_size_and_requested_pin(self):
        self.brief.write_bytes('é文abc'.encode('utf-8'))
        facts = self.facts()
        self.assertIn('brief: 8 bytes; estimated tokens=2', facts)
        self.assertIn('requested pin: fixture-sol·high', facts)
        self.assertNotRegex(facts.lower(), r'recommend|right pin|wrong pin|use instead')

    def test_check_sizes_files_the_brief_names(self):
        named = self.work / 'big_reading.md'
        named.write_bytes(b'x' * 5000)
        self.brief.write_text('Read `%s` whole.\n' % named.as_posix(), encoding='utf-8')
        self.assertRegex(self.facts(), r'dispatch size: 1 job .*names 5 KB more')
        named.write_bytes(b'x' * 3000000)
        over = self.facts()
        # dispatch_size.format_line owns the sizing summary: a named file is reported as named, never as read.
        self.assertRegex(over, r'names \d{4} KB more')
        self.assertNotIn('OVER by', over)

    def test_check_ladder_row_and_unmapped_profile(self):
        facts = self.facts()
        self.assertIn('profile=scout; tier=fanout', facts)
        self.assertRegex(facts, r'ladder row: .*; rung: .+')
        unmapped = self.facts('arm')
        self.assertIn('profile=arm; no tier mapping exists', unmapped)
        self.assertNotRegex(unmapped.lower(), r'recommend|right pin|wrong pin|use instead')

    def test_check_latest_shape_rating_and_note(self):
        data = self.work / '.claude'
        data.mkdir(exist_ok=True)
        archived = {'shape': 'under', 'shape_model': 'fixture-model', 'shape_profile': 'survey',
                    'shape_rated_at': '2026-01-01T00:00:00Z', 'note': 'older archive'}
        (data / 'orchestration_metrics.jsonl.1').write_text(json.dumps(archived) + '\n', encoding='utf-8')
        current = [dict(archived, **extra) for extra in [
            {'shape': 'over', 'shape_rated_at': '2026-02-01T00:00:00Z', 'note': 'less width sufficed'},
            {'shape': 'right', 'shape_profile': 'author', 'shape_rated_at': '2026-03-01T00:00:00Z'},
            {'shape': 'right', 'shape_model': 'other-model', 'shape_rated_at': '2026-04-01T00:00:00Z'},
            {'shape': None, 'shape_rated_at': '2026-05-01T00:00:00Z'}]]
        live = data / 'orchestration_metrics.jsonl'
        live.write_text(''.join(json.dumps(row) + '\n' for row in current), encoding='utf-8')
        facts = self.facts()
        self.assertIn('shape rating: over; note: less width sufficed', facts)
        self.assertNotIn('older archive', facts)
        live.unlink()
        self.assertIn('shape rating: under; note: older archive', self.facts())

    def test_a_shape_rating_is_found_under_a_kind_and_its_retired_shape_name(self):
        data = self.work / '.claude'
        data.mkdir(exist_ok=True)
        live = data / 'orchestration_metrics.jsonl'
        for stored in ('reviewer', 'review'):
            live.write_text(json.dumps({'shape': 'over', 'shape_model': 'fixture-model', 'shape_profile': stored,
                                        'shape_rated_at': '2026-01-01T00:00:00Z'}) + '\n', encoding='utf-8')
            self.assertIn('shape rating: over', self.facts('reviewer'), stored)

    def test_check_no_shape_rating_and_unreadable_brief(self):
        self.assertIn('shape rating: none exists', self.facts())
        self.brief.unlink()
        missing = self.facts()
        self.assertIn('brief: unreadable', missing)
        self.assertNotIn('brief: 0 bytes', missing)


if __name__ == '__main__':
    unittest.main()
