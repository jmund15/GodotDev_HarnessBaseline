#!/usr/bin/env python3
"""Proof for `model_registry.fill_job_efforts`: the one fill both routes call before placement.

The fan-out (`sidecar_fanout.py`) and the Workflow hook (`pre_workflow_dispatch.py`) hand their jobs to this function,
so a job gets the same effort on either route. Cases run on the planted ladder and roster of `test_effort_for.py`,
with the ladder planted beside a registry path named by HARNESS_MODEL_REGISTRY (never the live ladder).

Every job's line names its case (`computed`, `capped`, `pinned`, `owner`, `measurement`, `unchecked`), and each job
records the effort it requested beside the effort that ran (`effort_record`).

    python3 .claude/tests/test_effort_fill.py
"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))
import model_registry  # noqa: E402
from test_effort_for import PLANT, planted_registry, plant_ladder  # noqa: E402

CASE = re.compile(r"\((\w+), reading")


def case_of(line):
    return CASE.search(line).group(1)


class FillJobEfforts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="effort_fill_")
        reference = Path(self.tmp) / ".claude" / "reference"
        reference.mkdir(parents=True)
        # Only the path is used: the data comes in memory, and the ladder sits beside the path.
        self.env_before = os.environ.get("HARNESS_MODEL_REGISTRY")
        os.environ["HARNESS_MODEL_REGISTRY"] = str(reference / "external_models.json")
        plant_ladder(reference, PLANT).rename(reference / "model_ladder_evidence.md")
        self.data = planted_registry()

    def tearDown(self):
        if self.env_before is None:
            os.environ.pop("HARNESS_MODEL_REGISTRY", None)
        else:
            os.environ["HARNESS_MODEL_REGISTRY"] = self.env_before
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fill(self, jobs, measured=False):
        lines = model_registry.fill_job_efforts(jobs, self.data, measured)
        return jobs, lines

    def test_an_alias_job_with_a_reading_and_no_effort_gets_the_computed_one(self):
        [job], _ = self.fill([{"label": "a", "alias": "beta", "kind": "author", "spec": "tight"}])
        self.assertEqual(job["effort"], "medium")
        self.assertEqual(job["pick"], "cell")

    def test_a_workflow_job_names_its_model_and_gets_the_same_effort(self):
        [job], _ = self.fill([{"label": "a", "model": "beta", "kind": "author", "spec": "tight"}])
        self.assertEqual(job["effort"], "medium")

    def test_every_listed_row_gets_its_computed_effort(self):
        [job], _ = self.fill([{"label": "a", "kind": "author", "spec": "tight", "rows": {"alpha": None, "beta": None}}])
        self.assertEqual(job["rows"], {"alpha": "medium", "beta": "medium"})

    def test_an_explicit_effort_above_the_computed_one_is_capped_and_named(self):
        [job], lines = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max",
                                   "justification": "hard"}])
        self.assertEqual(job["effort"], "medium")
        self.assertTrue(any("medium" in line and "capped" in line for line in lines), lines)

    def test_an_owner_pin_keeps_an_explicit_effort_above(self):
        [job], _ = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max",
                               "pick": "owner"}])
        self.assertEqual(job["effort"], "max")

    def test_a_measurement_run_keeps_every_explicit_effort(self):
        [job], _ = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max"}],
                             measured=True)
        self.assertEqual(job["effort"], "max")

    def test_each_case_names_itself_on_its_line(self):
        cases = [
            ("computed", {"effort": None}, False),
            ("capped", {"effort": "max"}, False),
            ("pinned", {"effort": "low"}, False),
            ("owner", {"effort": "max", "pick": "owner"}, False),
            ("measurement", {"effort": "max"}, True),
            ("unchecked", {"effort": "max", "spec": "judged"}, False),
        ]
        for expected, extra, measured in cases:
            with self.subTest(case=expected):
                job = {"label": "a", "alias": "alpha", "kind": "author", "spec": "tight"}
                job.update(extra)
                job.setdefault("alias", "alpha")
                [done], lines = self.fill([job], measured=measured)
                self.assertEqual(len(lines), 1, lines)
                self.assertEqual(case_of(lines[0]), expected, lines)

    def test_a_judged_job_keeps_its_written_effort_unchecked(self):
        # No check scores judged work, so its written effort runs uncapped (failures design X8).
        [job], lines = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "judged", "effort": "xhigh"}])
        self.assertEqual(job["effort"], "xhigh")
        self.assertEqual([case_of(line) for line in lines], ["unchecked"])

    def test_an_unchecked_job_keeps_its_effort_and_names_unchecked(self):
        [job], lines = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "effort": "max"}])
        self.assertEqual(job["effort"], "max")
        self.assertEqual([case_of(line) for line in lines], ["unchecked"])

    def test_justification_never_changes_the_effort(self):
        bare, _ = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max"}])
        argued, _ = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max",
                                "justification": "the brief is hard"}])
        self.assertEqual(bare[0]["effort"], argued[0]["effort"])
        self.assertEqual(bare[0]["effort"], "medium")

    def test_rows_name_a_case_per_row(self):
        _, lines = self.fill([{"label": "a", "kind": "author", "spec": "tight",
                               "rows": {"alpha": "max", "beta": None}}])
        by_row = {re.search(r"row (\w+)", line).group(1): case_of(line) for line in lines}
        self.assertEqual(by_row, {"alpha": "capped", "beta": "computed"})

    def test_effort_record_keeps_the_requested_and_ran_effort_with_the_case(self):
        [job], _ = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "spec": "tight", "effort": "max",
                               "justification": "hard"}])
        self.assertEqual(model_registry.effort_record(job, "alpha"), {
            "requestedEffort": "max", "effort": "medium", "effortCase": "capped",
            "justification": "hard", "pick": "cell"})

    def test_effort_record_of_an_unchecked_job_names_no_pick_and_no_justification(self):
        [job], _ = self.fill([{"label": "a", "alias": "alpha", "kind": "author", "effort": "max"}])
        self.assertEqual(model_registry.effort_record(job, "alpha"), {
            "requestedEffort": "max", "effort": "max", "effortCase": "unchecked",
            "justification": None, "pick": None})


if __name__ == "__main__":
    unittest.main()
