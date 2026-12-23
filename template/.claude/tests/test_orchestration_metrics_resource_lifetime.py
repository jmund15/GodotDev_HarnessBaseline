#!/usr/bin/env python3
"""Proof that the metrics readers report what they could not read as unknown, never as a result, and that
the archive keeps its byte cap."""
import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
import sys
sys.path.insert(0, HERE)
import _metrics_pair  # noqa: E402
om, mr = _metrics_pair.load("resource_lifetime")


def dump(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(value, fh)


class UnknownsAndArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="om_unknowns_")
        self.archive = os.path.join(self.root, "archive.jsonl")
        dump(self.archive, {"run": "other"})
        om.ARCHIVE = self.archive
        os.makedirs(os.path.join(self.root, "tasks"), exist_ok=True)
        os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(self.root, "tasks")
        os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(self.root, "review_ledger.jsonl")

    def test_a_malformed_record_is_no_row(self):
        bad = os.path.join(self.root, "bad.json")
        Path(bad).write_text("not json", encoding="utf-8")
        self.assertIsNone(om._sidecar_record_row(bad))

    def test_missing_exit_code_is_unknown_not_a_failed_exit(self):
        record = os.path.join(self.root, "missing-exit.record.json")
        for value in ({"label": "job"}, {"label": "job", "exitCode": None},
                      {"label": "job", "exitCode": False}):
            with self.subTest(value=value):
                dump(record, value)
                self.assertEqual("unknown", om._sidecar_record_row(record)["state"])
        for code, state in ((0, "completed"), (1, "exit-1")):
            dump(record, {"label": "job", "exitCode": code})
            self.assertEqual(state, om._sidecar_record_row(record)["state"])

    def test_global_sidecar_missing_exit_code_is_unknown(self):
        ledger = os.path.join(self.root, "missing-exit-ledger.jsonl")
        dump(ledger, {"label": "job", "timestamp": "2026-09-09T10:00:00Z"})
        self.assertEqual("unknown", om.collect_sidecar(ledger)[0]["state"])

    def test_empty_agent_transcript_keeps_usage_unknown(self):
        run_dir = os.path.join(self.root, "empty-run")
        os.makedirs(run_dir)
        Path(os.path.join(run_dir, "agent-empty.jsonl")).write_text("", encoding="utf-8")
        usage = om.agent_usage(run_dir)["empty"]
        self.assertEqual(0, usage["turns"])
        self.assertTrue(all(usage[key] is None for key in ("inp", "out", "cw", "cr")))
        self.assertIsNone(om.agent_cost(usage))

    def test_sidecar_run_identity_prefers_launch_id(self):
        first = os.path.join(self.root, "first.record.json")
        second = os.path.join(self.root, "second.record.json")
        common = {"label": "same", "timestamp": "2026-09-09T10:00:00Z", "exitCode": 0}
        dump(first, {**common, "launchId": "launch-one"})
        dump(second, {**common, "launchId": "launch-two"})
        self.assertEqual("sidecar-launch-one", om._sidecar_record_row(first)["run"])
        self.assertEqual("sidecar-launch-two", om._sidecar_record_row(second)["run"])

    @mock.patch.dict(os.environ, {"CLAUDE_CODE_REMOTE": ""})
    def test_archive_chunks_rows_and_rejects_an_impossible_row(self):
        old_max, old_rotations = om.ARCHIVE_MAX_BYTES, om.ARCHIVE_MAX_ROTATIONS
        om.ARCHIVE_MAX_BYTES, om.ARCHIVE_MAX_ROTATIONS = 80, 3
        try:
            rows = [{"run": f"r{i}", "value": "x" * 24} for i in range(3)]
            fresh, skipped, conflicts = om._archive_rows_atomic(rows)
            self.assertEqual((len(fresh), skipped, conflicts), (3, 0, []))
            paths = om._archive_paths()
            self.assertGreater(len(paths), 1)
            self.assertTrue(all(os.path.getsize(path) <= om.ARCHIVE_MAX_BYTES for path in paths))
            self.assertEqual({"other", "r0", "r1", "r2"},
                             {row["run"] for row in om._archive_records()})
            before = {path: Path(path).read_bytes() for path in paths}
            with self.assertRaisesRegex(ValueError, "exceeds archive byte cap"):
                om._archive_rows_atomic([{"run": "huge", "value": "z" * 200}])
            self.assertEqual(before, {path: Path(path).read_bytes() for path in paths})
        finally:
            om.ARCHIVE_MAX_BYTES, om.ARCHIVE_MAX_ROTATIONS = old_max, old_rotations



if __name__ == "__main__":
    unittest.main()
