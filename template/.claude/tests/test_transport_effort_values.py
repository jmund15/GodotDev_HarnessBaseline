import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('transport_effort_subject', ROOT / '.claude/hooks/_session_transport.py')
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


class TransportEffortTests(unittest.TestCase):
    def test_non_forcing_transport_can_declare_request_vocabulary(self):
        data = {'transports': {'test': {'effortValues': ['low', 'max']}}}
        self.assertEqual(subject.legal_effort_values('test', data), ['low', 'max'])

    def test_existing_server_pin_vocabulary_remains_supported(self):
        data = {'transports': {'test': {'serverSidePins': {'effortValues': ['low', 'max']}}}}
        self.assertEqual(subject.legal_effort_values('test', data), ['low', 'max'])

    def test_invalid_explicit_vocabulary_does_not_fall_back_or_split_characters(self):
        for values in ('max', [], None):
            data = {'transports': {'test': {'effortValues': values, 'serverSidePins': {'effortValues': ['low']}}}}
            self.assertEqual(subject.legal_effort_values('test', data), [])

    def test_live_opencode_descriptor_includes_requested_max(self):
        data = json.loads((ROOT / '.claude/reference/external_models.json').read_text(encoding='utf-8'))
        self.assertIn('max', subject.legal_effort_values('opencode', data))

    def test_missing_availability_dependency_cannot_re_admit_excluded_models(self):
        data = {'transports': {'opencode': {}}, 'models': [
            {'id': 'forbidden', 'alias': 'bad', 'transport': 'opencode', 'status': {'state': 'unavailable'}}]}
        with patch.dict(sys.modules, {'model_registry': None}):
            self.assertEqual(subject.legal_model_ids('opencode', data, seat='opencode'), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
