#!/usr/bin/env python3
"""Proof for the run record's effort fields (requested, ran, case, justification, pick) on both routes.

Fan-out: `sidecar_fanout._inventory_job` writes the fields from `EFFORT_FACTS`, which `plan_job` fills with
`model_registry.effort_record`. Workflow: dispatch.js logs them in its PINS line (`req:`, `case:`) and a JUSTIFICATION
line, and `orchestration_metrics.pin_tokens` reads them back. A record with none of them reads as unknown.

    python3 .claude/tests/test_effort_record_fields.py
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))
import model_registry  # noqa: E402
import metrics_report  # noqa: E402
import orchestration_metrics  # noqa: E402
import sidecar_fanout  # noqa: E402
from test_effort_for import PLANT, planted_registry, plant_ladder  # noqa: E402

ARGV = ["bash", "launcher.sh", "-m", "alpha", "-e", "high", "-R", "/out/a.record.json"]


class FanOutRecord(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="effort_record_")
        reference = Path(self.tmp) / ".claude" / "reference"
        reference.mkdir(parents=True)
        self.env_before = os.environ.get("HARNESS_MODEL_REGISTRY")
        os.environ["HARNESS_MODEL_REGISTRY"] = str(reference / "external_models.json")
        plant_ladder(reference, PLANT).rename(reference / "model_ladder_evidence.md")
        self.data = planted_registry()
        self.saved = dict(sidecar_fanout.EFFORT_FACTS)

    def tearDown(self):
        sidecar_fanout.EFFORT_FACTS.clear()
        sidecar_fanout.EFFORT_FACTS.update(self.saved)
        if self.env_before is None:
            os.environ.pop("HARNESS_MODEL_REGISTRY", None)
        else:
            os.environ["HARNESS_MODEL_REGISTRY"] = self.env_before
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_inventory_job_carries_the_requested_and_ran_effort_with_the_case(self):
        filled = {"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max",
                  "justification": "hard brief"}
        model_registry.fill_job_efforts([filled], self.data)
        sidecar_fanout.EFFORT_FACTS["a"] = model_registry.effort_record(filled, "alpha")
        row = sidecar_fanout._inventory_job("a", ARGV, "lid", "/out/a.record.json")
        self.assertEqual({k: row[k] for k in ("requestedEffort", "effort", "effortCase", "justification", "pick")},
                         {"requestedEffort": "max", "effort": "medium", "effortCase": "capped",
                          "justification": "hard brief", "pick": "cell"})

    def test_an_inventory_job_with_no_facts_names_them_unknown(self):
        row = sidecar_fanout._inventory_job("b", ARGV, "lid", "/out/b.record.json")
        self.assertEqual({k: row.get(k) for k in ("requestedEffort", "effort", "effortCase", "justification", "pick")},
                         {"requestedEffort": None, "effort": None, "effortCase": None, "justification": None,
                          "pick": None})


class WorkflowRecord(unittest.TestCase):
    def test_the_pins_line_carries_the_requested_effort_and_case(self):
        run = {"logs": ['PINS ' + json.dumps({"a": "planted/high/agent tier:fanout pick:cell req:max case:capped"}),
                        'JUSTIFICATION ' + json.dumps({"a": "the brief is long"})]}
        entry = orchestration_metrics.pin_tokens(run)["a"]
        self.assertEqual(entry["requestedEffort"], "max")
        self.assertEqual(entry["effortCase"], "capped")
        self.assertEqual(entry["justification"], "the brief is long")
        self.assertEqual(entry["pick"], "cell")

    def test_an_old_pins_line_names_none_of_them(self):
        run = {"logs": ['PINS ' + json.dumps({"a": "sonnet/high/agent tier:fanout"})]}
        entry = orchestration_metrics.pin_tokens(run)["a"]
        self.assertNotIn("requestedEffort", entry)
        self.assertNotIn("justification", entry)


class ReportCells(unittest.TestCase):
    def test_a_row_without_the_fields_prints_unknown_and_never_crashes(self):
        cells = metrics_report.effort_cells({"effort": "medium", "outcome": "clean"})
        self.assertEqual(cells["ran"], "medium")
        self.assertEqual(cells["requested"], "?")
        self.assertEqual(cells["case"], "?")
        self.assertEqual(cells["rating"], "clean")
        self.assertIsNone(cells["justification"])
        self.assertIsNone(cells["pick"])

    def test_a_row_with_the_fields_prints_them(self):
        cells = metrics_report.effort_cells({"effort": "high", "effort_requested": "max",
                                                    "effort_case": "capped", "justification": "why",
                                                    "pick": "owner", "outcome": "defects"})
        self.assertEqual((cells["requested"], cells["ran"], cells["case"], cells["rating"]),
                         ("max", "high", "capped", "defects"))
        self.assertEqual((cells["justification"], cells["pick"]), ("why", "owner"))


if __name__ == "__main__":
    unittest.main()
