"""Executable regressions for the report tool: mandate lines in every report form and the `--job-time` split."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import orchestration_metrics as om
import metrics_report as mr

_ENV_ROOT = tempfile.mkdtemp(prefix="metrics_report_env_")
om.ARCHIVE = os.path.join(_ENV_ROOT, "archive.jsonl")
om.PENDING_VERDICTS = os.path.join(_ENV_ROOT, "orchestration_verdicts.json")
om.LEGACY_PENDING_VERDICTS = os.path.join(_ENV_ROOT, "legacy_verdicts.json")
mr.CANDIDATES_FILE = os.path.join(_ENV_ROOT, "candidates.json")


class MetricsReportMandates(unittest.TestCase):
    def test_all_uncovered_are_visible(self):
        rows = [dict(run='run', label='seat', mandates={f'm{i}': {'outcome': 'not-reached'}
                                                     for i in range(15)})]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            mr.report_panel_yield(rows)
        for i in range(15):
            self.assertIn(f'UNCOVERED m{i} in run:seat', output.getvalue())

    def test_run_reports_journal_or_unavailable(self):
        row = dict(run='run', workflow='review-fanout', phase='Review', label='review:one', effort='medium')
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch.object(om, 'run_rows', return_value=[row]), \
                patch.object(mr, 'superseded_line', return_value=None), contextlib.redirect_stdout(output):
            self.assertEqual(mr.report_run(root, 'run'), 0)
        self.assertIn('Seat overlap run:', output.getvalue())
        self.assertRegex(output.getvalue(), 'unavailable|unreadable|unmeasured')

    def test_sidecar_only_mandates_are_reported(self):
        row = dict(source='sidecar', run='sidecar-run', label='one', mandates={'one': {'outcome': 'not-reached'}})
        output = io.StringIO()
        with patch.object(mr, 'report_sidecar'), contextlib.redirect_stdout(output):
            mr.report([row])
        self.assertIn('UNCOVERED one in sidecar-run:one', output.getvalue())

    def test_report_modes_preserve_complete_yield(self):
        row = dict(run='run', workflow='review-fanout', phase='Review', label='review:one',
                   effort='medium', model='sonnet', mandates={f'm{i}': {'outcome': 'not-reached'} for i in range(15)})
        for args in [['--all-time'], ['--archive-summary'],
                     ['--session', 'fixture', '--sidecar-all']]:
            with self.subTest(args=args), tempfile.TemporaryDirectory() as root:
                output = io.StringIO()
                with patch.object(sys, 'argv', ['metrics'] + args), \
                        patch.object(mr, 'collect_all_workflows', return_value=[dict(row)]), \
                        patch.object(om, 'collect', return_value=[dict(row)]), \
                        patch.object(om, 'collect_sidecar', return_value=[]), \
                        patch.object(om, 'find_session_dir', return_value=root), \
                        patch.object(om, 'session_seat_overlaps', return_value={'run': {'unmeasured': 'fixture'}}), \
                        patch.object(om, '_archive_paths', return_value=['fixture']), \
                        patch.object(om, 'archive_rows', return_value=([dict(row)], [], 0)), \
                        patch.object(om, '_archive_records', return_value=iter([])), \
                        patch.object(om, 'load_pending_verdicts', return_value={}), \
                        patch.object(om, 'load_review_ledger', return_value=[]), \
                        patch.object(om, '_session_of_run', return_value={}), \
                        patch.object(mr, '_report_candidates'), \
                        patch.object(mr, '_report_pending_candidates'), contextlib.redirect_stdout(output):
                    self.assertEqual(mr.main(), 0)
                self.assertIn('UNCOVERED m14 in run:review:one', output.getvalue())
                self.assertIn('Seat overlap run:', output.getvalue())


FIXTURE_A = r"""{"type":"assistant","timestamp":"2026-11-29T17:05:56.928Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01E9SHoiBnYj5aHnAzariJW7","name":"Bash","input":{"command":"python3 \"C:/repo/.claude/worktrees/floorfx2/.claude/tools/run_wait.py\" \"C:/repo/.claude/worktrees/floorfx2/.claude/scratch/fx3/replay_primary.log\" 2>&1 | tail -1 | cut -c1-120"}}]}}
{"type":"user","timestamp":"2026-11-29T17:08:45.243Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01E9SHoiBnYj5aHnAzariJW7","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:08:54.861Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01FpNCF1BcdjUdefCsWaPyiG","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && sed -n '3,40p' scratch/fx3/replay_primary.log | cut -c1-260 | head -40"}}]}}
{"type":"user","timestamp":"2026-11-29T17:08:55.328Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01FpNCF1BcdjUdefCsWaPyiG","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:12.351Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:12.353Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:16.108Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_018BQ8P6ajc1dcZgBGmo6r6r","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && python3 - <<'EOF'\nimport re, collections\nlog = open(\"scratch/fx3/replay_primary.log\", encoding=\"utf-8\", errors=\"replace\").read()\nrows = re.split(r\"\\n--- (\\d+) (\\S+)  \", "}}]}}
{"type":"user","timestamp":"2026-11-29T17:09:17.033Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_018BQ8P6ajc1dcZgBGmo6r6r","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:27.425Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:29.926Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01UuAgURMQP3KtE3Qsz5TGkK","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && python3 - <<'EOF'\nimport json\nd = json.load(open(\"scratch/fx3/replay_primary.json\", encoding=\"utf-8\"))\nrows = d.get(\"changed\") or d.get(\"rows\") or []\nprint(type(d), list"}}]}}
{"type":"user","timestamp":"2026-11-29T17:09:30.892Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01UuAgURMQP3KtE3Qsz5TGkK","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:44.353Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:44.355Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:09:45.647Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01Gz65S1KPasPmt2Prd1tiFR","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2\" && python3 .claude/tools/machine_slots.py run -- python3 .claude/tools/floor_time.py measure .claude/scratch/floorfx2/corpus-10k.jsonl 9bf76fa9f HEAD > .claude/scratch/fx3/timing.l"}}]}}
{"type":"user","timestamp":"2026-11-29T17:09:46.164Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01Gz65S1KPasPmt2Prd1tiFR","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:00.646Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:00.647Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:02.101Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01Br7AqZY4xnDMGAxadZaeFA","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && grep -n \"^| VC42\" plans/floor-walk-redesign.md | cut -c1-20; grep -n \"^An earlier pass at \\`776e84edc\\`\" plans/floor-walk-redesign.md | cut -c1-40"}}]}}
{"type":"user","timestamp":"2026-11-29T17:10:04.445Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01Br7AqZY4xnDMGAxadZaeFA","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:08.487Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01GiKvLt8J8vom3VG51EeRNF","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && grep -n \"commit: a false block, which VC40's file-name confinement removed.\" plans/floor-walk-redesign.md | cut -c1-12"}}]}}
{"type":"user","timestamp":"2026-11-29T17:10:09.089Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01GiKvLt8J8vom3VG51EeRNF","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:22.054Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_019eMef89He8YsH6hNSQbbzc","name":"Write","input":{"file_path":"C:/repo/.claude/worktrees/floorfx2/.claude/scratch/fx3/edit_plan2.py"}}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:23.104Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_016rLg8yiGSbQejxSFijELpZ","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && python3 scratch/fx3/edit_plan2.py && git diff --stat -- plans/"}}]}}
{"type":"user","timestamp":"2026-11-29T17:10:23.937Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_019eMef89He8YsH6hNSQbbzc","content":""}]}}
{"type":"user","timestamp":"2026-11-29T17:10:26.286Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_016rLg8yiGSbQejxSFijELpZ","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:43.157Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:43.159Z","message":{"role":"assistant","content":[{"type":"text","text":""}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:45.504Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_019MrVfw5njLM61FqwHt1ujQ","name":"Edit","input":{"file_path":"C:/repo/.claude/worktrees/floorfx2/.claude/tests/floor/test_floor_commit_index.py"}}]}}
{"type":"assistant","timestamp":"2026-11-29T17:10:47.006Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01C9rnsWfrFbPQdCd6PW6nea","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && python3 tools/machine_slots.py run -- python3 -m pytest -q -p no:cacheprovider tests/floor/test_floor_commit_index.py -k \"own_index_cannot_be_named\" 2>&1 | grep -E \"^E  "}}]}}
{"type":"user","timestamp":"2026-11-29T17:10:47.505Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_019MrVfw5njLM61FqwHt1ujQ","content":""}]}}
{"type":"user","timestamp":"2026-11-29T17:10:52.284Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_01C9rnsWfrFbPQdCd6PW6nea","content":""}]}}
"""

# Two real tool rounds (Bash:replay then Bash:timing) from the same capture.
FIXTURE_B = r"""{"type":"assistant","timestamp":"2026-11-29T15:24:56.911Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_012HVFcnzeXqUWcbcDnCBXwm","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && python3 tools/floor_time.py --help 2>&1 | head -25; python3 tools/floor_replay.py --help 2>&1 | head -30"}}]}}
{"type":"user","timestamp":"2026-11-29T15:24:57.994Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_012HVFcnzeXqUWcbcDnCBXwm","content":""}]}}
{"type":"assistant","timestamp":"2026-11-29T15:25:01.746Z","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_011HTtiHTuRFuaq3eg1RX5AH","name":"Bash","input":{"command":"cd \"C:/repo/.claude/worktrees/floorfx2/.claude\" && python3 tools/floor_time.py measure --help 2>&1 | tail -15; grep -n \"floor_time\" plans/floor-walk-redesign.md | head -5"}}]}}
{"type":"user","timestamp":"2026-11-29T15:25:02.889Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_011HTtiHTuRFuaq3eg1RX5AH","content":""}]}}
"""


class JobTimeSplitTests(unittest.TestCase):
    """The run-versus-model split of one job's wall time: moved from the scratch job_time_split.py
    into metrics_report.py's `--job-time` mode, keeping its method and figures."""

    def plant(self, text):
        tmp = tempfile.NamedTemporaryFile('w', suffix='.jsonl', delete=False, encoding='utf-8', newline='\n')
        tmp.write(text)
        tmp.close()
        self.addCleanup(os.unlink, tmp.name)
        return tmp.name

    def test_each_gap_goes_to_the_later_rows_kind_and_sums_to_the_span(self):
        got = mr.job_time_split(self.plant(FIXTURE_A))
        self.assertAlmostEqual(got['span'], 295.356, places=2)
        self.assertAlmostEqual(sum(got['buckets'].values()), got['span'], places=6)
        expected = {'Bash:wait': 168.315, 'model': 112.760, 'Bash:other': 5.304, 'Bash:tests': 4.779,
                    'Bash:git': 2.349, 'Write': 0.833, 'Bash:timing': 0.517, 'Edit': 0.499}
        self.assertEqual(set(got['buckets']), set(expected))
        for name, secs in expected.items():
            self.assertAlmostEqual(got['buckets'][name], secs, places=2, msg=name)
        self.assertEqual(got['counts'], {'Bash:wait': 1, 'Bash:other': 5, 'Bash:tests': 1, 'Bash:git': 1,
                                         'Write': 1, 'Bash:timing': 1, 'Edit': 1})

    def test_bash_classes_are_read_from_the_command_the_call_ran(self):
        got = mr.job_time_split(self.plant(FIXTURE_B))
        self.assertAlmostEqual(got['buckets']['Bash:replay'], 1.083, places=2)
        self.assertAlmostEqual(got['buckets']['Bash:timing'], 1.143, places=2)
        self.assertAlmostEqual(got['buckets']['model'], 3.752, places=2)
        self.assertEqual(got['counts'], {'Bash:replay': 1, 'Bash:timing': 1})

    def test_the_cli_mode_prints_the_split_and_the_longest_calls(self):
        path = self.plant(FIXTURE_A)
        out = io.StringIO()
        with patch.object(sys, 'argv', ['metrics_report', '--job-time', path]), contextlib.redirect_stdout(out):
            self.assertEqual(mr.main(), 0)
        text = out.getvalue()
        self.assertIn('== ' + path, text)
        self.assertIn('span 5 min', text)
        wait_line = next(line for line in text.splitlines() if line.strip().startswith('Bash:wait'))
        self.assertIn('2.8 min', wait_line)
        self.assertIn('57.0%', wait_line)
        self.assertIn('n=1', wait_line)
        model_line = next(line for line in text.splitlines() if line.strip().startswith('model'))
        self.assertIn('38.2%', model_line)
        self.assertIn('longest calls:', text)
        self.assertIn('run_wait.py', text)

    def test_a_missing_stream_is_refused_and_a_single_row_is_not_a_division_by_zero(self):
        out = io.StringIO()
        with patch.object(sys, 'argv', ['metrics_report', '--job-time', self.plant(FIXTURE_A) + '.absent']), \
                contextlib.redirect_stdout(out):
            self.assertEqual(mr.main(), 1)
        self.assertIn('REFUSED', out.getvalue())
        one = self.plant(FIXTURE_A.splitlines()[0] + '\nnot json\n')
        got = mr.job_time_split(one)
        self.assertEqual(got['span'], 0.0)
        self.assertEqual(got['buckets'], {})
        out = io.StringIO()
        with patch.object(sys, 'argv', ['metrics_report', '--job-time', one]), contextlib.redirect_stdout(out):
            self.assertEqual(mr.main(), 0)
        self.assertIn('span 0 min', out.getvalue())


if __name__ == '__main__':
    unittest.main(verbosity=2)
