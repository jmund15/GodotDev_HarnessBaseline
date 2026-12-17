"""Final usage proofs cut from ctx1m r1 and rail2 r3, 2026-10-08.

The transcript rows for the two message IDs, the partial progress stream and two
compaction boundaries are that capture trimmed to the fields these proofs read
(type, ids, timestamp, usage, pre_tokens); its paths and tool content are dropped.
The proof plants the trimmed capture in its own temp folder, so it reads no fixture.
"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.claude/tools'))
import model_registry as mr
import run_cost

MODEL = 'claude-haiku-5-5'
FIXTURE = {
    'transcript': '''
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:20:30.685Z", "message": {"id": "msg_011CfqK3Kvk6CH7bYwgrBgpi", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 189, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 37696, "cache_creation": {"ephemeral_1h_input_tokens": 37696, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:20:30.848Z", "message": {"id": "msg_011CfqK3Kvk6CH7bYwgrBgpi", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 189, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 37696, "cache_creation": {"ephemeral_1h_input_tokens": 37696, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:20:31.256Z", "message": {"id": "msg_011CfqK3Kvk6CH7bYwgrBgpi", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 189, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 37696, "cache_creation": {"ephemeral_1h_input_tokens": 37696, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:15.915Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 11319, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_1h_input_tokens": 28927, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:16.429Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 11319, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_1h_input_tokens": 28927, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:16.959Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 11319, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_1h_input_tokens": 28927, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:17.550Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 11319, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_1h_input_tokens": 28927, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:18.203Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 11319, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_1h_input_tokens": 28927, "ephemeral_5m_input_tokens": 0}}}}
{"type": "assistant", "sessionId": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:18.954Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 11319, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_1h_input_tokens": 28927, "ephemeral_5m_input_tokens": 0}}}}
''',
    'progress': '''
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:20:30.685Z", "message": {"id": "msg_011CfqK3Kvk6CH7bYwgrBgpi", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 37696, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 37696}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:20:30.848Z", "message": {"id": "msg_011CfqK3Kvk6CH7bYwgrBgpi", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 37696, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 37696}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:20:31.256Z", "message": {"id": "msg_011CfqK3Kvk6CH7bYwgrBgpi", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 37696, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 37696}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:15.915Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 28927}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:16.429Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 28927}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:16.959Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 28927}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:17.550Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 28927}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:18.203Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 28927}}}}
{"type": "assistant", "session_id": "00000000-0000-4000-8000-000000000358", "timestamp": "2026-10-08T19:22:18.954Z", "message": {"id": "msg_011CfqK7x1m6GXmzuvuBPTYF", "model": "claude-haiku-5-5", "usage": {"input_tokens": 2, "output_tokens": 8, "cache_read_input_tokens": 97767, "cache_creation_input_tokens": 28927, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 28927}}}}
''',
    'compactions': '''
{"type": "system", "subtype": "compact_boundary", "uuid": "b1968f2a-1264-4301-a057-9100b128c50d", "compact_metadata": {"pre_tokens": 200643}}
{"type": "system", "subtype": "compact_boundary", "uuid": "3aa5286e-e438-4110-abfc-4f3ea327bd82", "compact_metadata": {"pre_tokens": 203070}}
''',
    'remainder': '{"sessionId": "00000000-0000-4000-8000-000000000369", "remainder": {"fresh": 7183, "output": 29443, "cache_read": 386643, "cache_write": 6123}}',
    'result': '{"type": "result", "usage": {"input_tokens": 64, "cache_creation_input_tokens": 300333, "cache_read_input_tokens": 5449021, "output_tokens": 145051, "output_tokens_details": {"thinking_tokens": 114551}, "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0}, "service_tier": "standard", "cache_creation": {"ephemeral_1h_input_tokens": 300333, "ephemeral_5m_input_tokens": 0}, "inference_geo": "not_available", "iterations": [{"input_tokens": 2, "output_tokens": 31181, "cache_read_input_tokens": 295638, "cache_creation_input_tokens": 4695, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 4695}, "type": "message"}], "speed": "standard", "fallback_credit": null}, "modelUsage": {"claude-haiku-5-5[1m]": {"inputTokens": 64, "outputTokens": 145051, "cacheReadInputTokens": 5449021, "cacheCreationInputTokens": 300333, "webSearchRequests": 0, "costUSD": 6.3937441999999995, "contextWindow": 1000000, "maxOutputTokens": 128000, "thinkingTokens": 114551, "canonicalModel": "claude-haiku-5-5", "provider": "firstParty", "costBasis": "unknown"}}, "session_id": "00000000-0000-4000-8000-000000000358"}',
}


def plant(root):
    """Write the trimmed capture under `root`; return the folder holding it."""
    folder = Path(root) / 'capture'
    folder.mkdir()
    for name in ('transcript', 'progress', 'compactions'):
        (folder / ('haiku55.%s.jsonl' % name)).write_text(FIXTURE[name], encoding='utf-8')
    (folder / 'haiku55.compaction_remainder.json').write_text(FIXTURE['remainder'], encoding='utf-8')
    (folder / 'haiku55.result.json').write_text(FIXTURE['result'], encoding='utf-8')
    return folder

FIELDS = dict(fresh='inputTokens', cache_read='cacheReadTokens',
              cache_write='cacheWriteTokens', output='outputTokens')


class FinalUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fix = plant(self.root)
        self.data = copy.deepcopy(mr.load())
        self.data['transports']['anthropic-secondary']['configDir'] = str(self.root / 'login')
        self.events = mr.usage_events((self.fix / 'haiku55.transcript.jsonl').read_text())
        self.calls = mr.request_usage(self.events)
        self.sid = self.events[0]['sessionId']
        self.record = dict(sessionId=self.sid, transport='anthropic-secondary',
                           requestedModel=MODEL, servedModel=MODEL, costModel='plan-quota',
                           costBasis=mr.LIST_PRICE_BASIS, priceMultiplier=1)
        for key, field in FIELDS.items():
            self.record[field] = sum(c[key] + (c['cache_write_1h'] if key == 'cache_write' else 0)
                                     for c in self.calls)
        self.record['cacheWrite1hTokens'] = sum(c['cache_write_1h'] for c in self.calls)
        self.path = self.root / 'cell.record.json'
        self.path.write_text(json.dumps(self.record))
        self.stream = self.root / 'cell.progress.jsonl'
        self.stream.write_text((self.fix /'haiku55.progress.jsonl').read_text())
        self.transcript = self.root / 'login/projects/project' / (self.sid + '.jsonl')
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text((self.fix /'haiku55.transcript.jsonl').read_text())
        self.expected = mr.price_requests(MODEL, self.calls, data=self.data, multiplier=1)

    def view(self):
        return mr.reprice_record(self.record, self.path, data=self.data)

    def add_remainder(self):
        self.remainder = json.loads((self.fix /'haiku55.compaction_remainder.json').read_text())['remainder']
        for key, field in FIELDS.items():
            self.record[field] += self.remainder[key]
        self.path.write_text(json.dumps(self.record))
        self.stream.write_text(self.stream.read_text() + (self.fix /'haiku55.compactions.jsonl').read_text())

    def test_transcript_output_beats_stream(self):
        self.assertGreater(sum(c['output'] for c in self.calls), 16)
        rec = self.view()
        self.assertAlmostEqual(rec['costUSD'], self.expected)
        self.assertEqual(rec['costUsageBasis'], 'transcript-final')
        self.assertEqual(rec['costUsageSource'], str(self.transcript))

    def test_tier_compaction_remainder_and_aggregate_equality(self):
        self.add_remainder()
        rec = self.view()
        rem = self.remainder
        tier_price = mr.price_run(MODEL, rem['fresh'], rem['cache_read'], rem['output'],
                                  cache_write=rem['cache_write'], request_input=200643,
                                  data=self.data, multiplier=1)
        self.assertAlmostEqual(rec['costUSD'], self.expected + tier_price)
        self.assertEqual(rec['costCompactionBasis'], 'tier')
        requests = mr.record_requests(self.record, self.path, data=self.data)['requests']
        for key, field in FIELDS.items():
            self.assertEqual(sum(c[key] + (c['cache_write_1h'] if key == 'cache_write' else 0)
                                 for c in requests), self.record[field])
        with patch.object(mr, 'load', return_value=self.data):
            run = run_cost.price(run_cost.load_runs(str(self.path))[0], self.data)
        self.assertAlmostEqual(run['usd'], rec['costUSD'])
        self.assertAlmostEqual(sum(run['usd_parts'].values()), rec['costUSD'])
        for key, field in FIELDS.items():
            self.assertEqual(run[key], self.record[field])

    def test_missing_transcript_falls_back_with_partial_label(self):
        self.transcript.unlink()
        rec = self.view()
        self.assertEqual(rec['costUsageBasis'], 'stream-partial-output')
        self.assertIn('partial-output', rec['costTierBasis'])
        self.assertGreater(rec['costUSD'], 0)
        requests = mr.record_requests(self.record, self.path, data=self.data)['requests']
        self.assertEqual(sum(c['output'] for c in requests), self.record['outputTokens'])

    def test_remainder_without_boundaries_is_labelled_unknown(self):
        self.add_remainder()
        self.stream.write_text((self.fix /'haiku55.progress.jsonl').read_text())
        rec = self.view()
        self.assertEqual(rec['costCompactionBasis'], 'mixed/unknown-base-estimate')
        self.assertIn('mixed/unknown', rec['costTierBasis'])
        self.assertGreater(rec['costUSD'], self.expected)

    def test_all_base_boundaries_and_mixed_or_invalid_boundaries(self):
        self.add_remainder()
        boundaries = mr.usage_events((self.fix /'haiku55.compactions.jsonl').read_text())
        for values, basis in [([99999, 100000], 'base'),
                              ([99999, 200643], 'mixed/unknown-base-estimate'),
                              ([None, 200643], 'mixed/unknown-base-estimate')]:
            with self.subTest(values=values):
                rows = copy.deepcopy(boundaries)
                for row, value in zip(rows, values):
                    row['compact_metadata']['pre_tokens'] = value
                self.stream.write_text((self.fix /'haiku55.progress.jsonl').read_text() +
                                       ''.join(json.dumps(row) + '\n' for row in rows))
                self.assertEqual(self.view()['costCompactionBasis'], basis)

    def test_boundary_only_stream_still_supplies_compaction_tier(self):
        self.add_remainder()
        self.stream.write_text((self.fix /'haiku55.compactions.jsonl').read_text())
        self.assertEqual(self.view()['costCompactionBasis'], 'tier')

    def test_negative_remainder_reports_defect(self):
        for field in FIELDS.values():
            with self.subTest(field=field):
                self.record[field] -= 1
                rec = self.view()
                self.assertIsNone(rec['costUSD'])
                self.assertIn('negative remainder', rec['costPricingProblem'])
                self.record[field] += 1

    def test_aggregate_missing_the_final_request_prices_the_transcript(self):
        # A stopped run's result totals can omit its last served request: the gap is
        # exactly that request, so the transcript prices the run and the basis says so.
        last = self.calls[-1]
        for key, field in FIELDS.items():
            self.record[field] -= last[key] + (last['cache_write_1h'] if key == 'cache_write' else 0)
        rec = self.view()
        self.assertAlmostEqual(rec['costUSD'], self.expected)
        self.assertIn('aggregate missed the final 1 request', rec['costTierBasis'])
        self.record['outputTokens'] += 1
        self.assertIn('negative remainder', self.view()['costPricingProblem'])

    def writer_run(self, registry_cli=None):
        """Run the record writer on the planted capture. `registry_cli` names the model_registry.py whose folder the writer imports from."""
        import os
        import subprocess
        import sidecar_launch
        self.add_remainder()
        result = json.loads((self.fix /'haiku55.result.json').read_text())
        result['session_id'] = self.sid
        result['usage']['cache_creation'] = dict(ephemeral_5m_input_tokens=self.remainder['cache_write'],
                                                ephemeral_1h_input_tokens=self.record['cacheWrite1hTokens'])
        for u in result['modelUsage'].values():
            u.update(inputTokens=self.record['inputTokens'], outputTokens=self.record['outputTokens'],
                     cacheReadInputTokens=self.record['cacheReadTokens'],
                     cacheCreationInputTokens=self.record['cacheWriteTokens'])
        (self.root / 'raw.json').write_text(self.stream.read_text() + json.dumps(result) + '\n')
        registry = self.root / 'registry.json'
        registry.write_text(json.dumps(self.data))
        script = self.root / 'writer.sh'
        script.write_text('''set -euo pipefail
source "$COMMON"
SC_RECORD="$FIXTURE/cell.record.json"
SC_LEDGER="$FIXTURE/ledger.jsonl"
SC_WORKDIR="$FIXTURE"
SC_MODEL="$MODEL"
SC_TRANSPORT="anthropic-secondary"
SC_COST_MODEL="plan-quota"
SC_RECORD_PARSER="claude"
SC_REGISTRY_CLI="$REGISTRY"
SC_PROGRESS="$FIXTURE/cell.progress.jsonl"
SC_PROMPT_FILE="$FIXTURE/brief.md"
sc_write_record "$(< "$FIXTURE/raw.json")" 0
''', newline='\n')
        env = dict(os.environ, COMMON=(ROOT / '.claude/scripts/lib/sidecar_common.sh').as_posix(),
                   FIXTURE=self.root.as_posix(), MODEL=MODEL,
                   REGISTRY=(registry_cli or ROOT / '.claude/tools/model_registry.py').as_posix(),
                   HARNESS_MODEL_REGISTRY=str(registry))
        return subprocess.Popen([sidecar_launch.git_bash(), str(script)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_record_writer_uses_final_transcript_and_keeps_compaction_fields(self):
        proc = self.writer_run()
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        rec = json.loads(self.path.read_text())
        self.assertEqual(rec['costUsageBasis'], 'transcript-final')
        self.assertEqual(rec['costCompactionBasis'], 'tier')
        self.assertEqual(rec['compactions'], 2)
        self.assertTrue(rec['compactionRail'])
        self.assertAlmostEqual(rec['costUSD'], self.view()['costUSD'], places=6)
        self.assertFalse(mr.is_spend(rec['costModel'], rec['costBasis']))

    def test_record_writer_waits_out_a_half_saved_registry(self):
        import shutil
        tools = self.root / 'tools'
        shutil.copytree(ROOT / '.claude/tools', tools, ignore=shutil.ignore_patterns('__pycache__'))
        live = tools / 'model_registry.py'
        # The first import finds the module half-saved; every later one finds it whole.
        live.write_text("""import pathlib
_seen = pathlib.Path(__file__).with_name('half_saved_seen')
if not _seen.exists():
    _seen.write_text('x')
    raise SyntaxError('half-saved')
""" + live.read_text(encoding='utf-8'), encoding='utf-8')
        proc = self.writer_run(registry_cli=live)
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn('SyntaxError', err)
        self.assertEqual(json.loads(self.path.read_text())['costUsageBasis'], 'transcript-final')

    def test_ledger_reader_uses_the_same_final_request_path(self):
        import orchestration_metrics as metrics
        ledger = self.root / 'ledger.jsonl'
        self.record['label'] = 'final-fixture'
        ledger.write_text(json.dumps(self.record) + '\n')
        with patch.object(mr, 'load', return_value=self.data), patch.object(metrics, '_task_claims', return_value={}):
            row = metrics.collect_sidecar(str(ledger))[0]
        self.assertAlmostEqual(row['list_usd'], self.expected)
        self.assertEqual(row['tier_basis'], 'per-request')
        self.assertIsNone(row['cost_usd'])

    def test_bad_record_hour_split_is_visible_not_negative_total(self):
        self.add_remainder()
        self.record['cacheWrite1hTokens'] = 0
        rec = self.view()
        self.assertGreater(rec['costUSD'], 0)
        self.assertIn('inconsistent', rec['costCacheWriteBasis'])

    def test_repeat_reprice_reuses_the_parse_until_a_source_changes(self):
        with patch.object(mr, 'record_requests', wraps=mr.record_requests) as parse:
            first = self.view()
            again = self.view()
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(first, again)
            self.stream.write_text(self.stream.read_text() + '\n')
            self.view()
            self.assertEqual(parse.call_count, 2)
            self.transcript.write_text(self.transcript.read_text() + '\n')
            self.view()
            self.assertEqual(parse.call_count, 3)

    def test_caller_events_are_never_cached(self):
        with patch.object(mr, 'record_requests', wraps=mr.record_requests) as parse:
            mr.reprice_record(self.record, self.path, data=self.data, events=[])
            mr.reprice_record(self.record, self.path, data=self.data, events=[])
            self.assertEqual(parse.call_count, 2)

    def test_a_changed_record_or_registry_is_not_served_from_cache(self):
        with patch.object(mr, 'record_requests', wraps=mr.record_requests) as parse:
            self.view()
            self.record['priceMultiplier'] = 2
            self.view()
            self.assertEqual(parse.call_count, 2)
            mr.reprice_record(self.record, self.path, data=copy.deepcopy(self.data))
            self.assertEqual(parse.call_count, 3)


if __name__ == '__main__':
    unittest.main()
