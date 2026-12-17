#!/usr/bin/env python3
"""Proof for the Workflow hook's effort fill (`pre_workflow_dispatch.fill_efforts`): the route that fills a Workflow
call's `args.jobs` and every `args.chains[].jobs` before the engine reads them.

The fill is `model_registry.fill_job_efforts`, the fill the fan-out runs, so a job gets one effort on either route. The
ladder is planted beside a registry copy named by HARNESS_MODEL_REGISTRY; the cells this proof chooses are the only
ladder it reads.

    python3 .claude/tests/test_pre_workflow_effort_fill.py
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
sys.path.insert(0, str(HERE.parent / "hooks"))
import pre_workflow_dispatch  # noqa: E402
from test_effort_for import plant_ladder  # noqa: E402

LIVE_REGISTRY = Path(__file__).resolve().parents[1] / "reference" / "external_models.json"
# The planted cells name live rows: `sonnet` and `haiku` tight-spec at medium. Judged work and review seats
# have no computed effort (failures design X8), so only a tight segment fills.
CELLS = {
    "sonnet": "`medium` tight-spec execution · `high` plan review",
    "haiku": "`medium` converged and tight-spec execution · `low` copyable extraction",
}


class WorkflowEffortFill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="workflow_effort_")
        reference = Path(self.tmp) / ".claude" / "reference"
        reference.mkdir(parents=True)
        shutil.copy(LIVE_REGISTRY, reference / "external_models.json")
        plant_ladder(reference, CELLS).rename(reference / "model_ladder_evidence.md")
        self.env_before = os.environ.get("HARNESS_MODEL_REGISTRY")
        os.environ["HARNESS_MODEL_REGISTRY"] = str(reference / "external_models.json")

    def tearDown(self):
        if self.env_before is None:
            os.environ.pop("HARNESS_MODEL_REGISTRY", None)
        else:
            os.environ["HARNESS_MODEL_REGISTRY"] = self.env_before
        shutil.rmtree(self.tmp, ignore_errors=True)

    def payload(self, args):
        return {"tool_name": "Workflow", "tool_input": {"args": args}}

    def test_a_job_with_a_reading_and_no_effort_gets_the_computed_one_in_args_jobs(self):
        result = pre_workflow_dispatch.fill_efforts(self.payload(
            {"jobs": [{"label": "a", "model": "sonnet", "kind": "author", "spec": "tight"}]}))
        self.assertEqual(result["updatedInput"]["args"]["jobs"][0]["effort"], "medium")
        self.assertIn("runs effort medium", result["additionalContext"])

    def test_a_judged_job_keeps_its_written_effort_unchecked(self):
        # No check scores judged work, so its written effort runs uncapped (failures design X8).
        result = pre_workflow_dispatch.fill_efforts(self.payload(
            {"jobs": [{"label": "a", "model": "sonnet", "kind": "author", "spec": "judged", "effort": "xhigh"}]}))
        job = result["updatedInput"]["args"]["jobs"][0] if result else None
        self.assertEqual((job or {}).get("effort", "xhigh"), "xhigh")
        self.assertNotIn("capped", (result or {}).get("additionalContext", ""))

    def test_every_chain_job_gets_its_effort_too(self):
        result = pre_workflow_dispatch.fill_efforts(self.payload(
            {"chains": [{"name": "c", "jobs": [{"label": "b", "model": "haiku", "kind": "scout", "spec": "tight"}]}]}))
        self.assertEqual(result["updatedInput"]["args"]["chains"][0]["jobs"][0]["effort"], "low")
        self.assertEqual(result["updatedInput"]["args"]["chains"][0]["jobs"][0]["effortCases"]["haiku"],
                         {"requestedEffort": None, "effortCase": "computed"})

    def test_an_args_string_comes_back_as_a_string(self):
        args = json.dumps({"jobs": [{"label": "a", "model": "sonnet", "kind": "author", "spec": "tight"}]})
        result = pre_workflow_dispatch.fill_efforts(self.payload(args))
        self.assertIsInstance(result["updatedInput"]["args"], str)
        self.assertEqual(json.loads(result["updatedInput"]["args"])["jobs"][0]["effort"], "medium")

    def test_a_job_with_no_reading_keeps_its_effort_and_names_unchecked(self):
        result = pre_workflow_dispatch.fill_efforts(self.payload(
            {"jobs": [{"label": "a", "model": "sonnet", "kind": "author", "effort": "high"}]}))
        job = result["updatedInput"]["args"]["jobs"][0]
        self.assertEqual(job["effort"], "high")
        self.assertIn("(unchecked,", result["additionalContext"])

    def test_both_routes_fill_one_job_the_same_way(self):
        job = {"label": "a", "alias": "sonnet", "kind": "author", "spec": "tight", "effort": "max"}
        import model_registry
        fan_out = [dict(job)]
        model_registry.fill_job_efforts(fan_out, model_registry.load(), False)
        workflow = pre_workflow_dispatch.fill_efforts(self.payload({"jobs": [dict(job)]}))
        hook_job = workflow["updatedInput"]["args"]["jobs"][0]
        self.assertEqual(hook_job["effort"], fan_out[0]["effort"])
        self.assertEqual(hook_job["effortCases"], fan_out[0]["effortCases"])
        self.assertEqual(hook_job["effortCases"]["sonnet"]["effortCase"], "capped")

    def test_a_call_justification_fills_each_job_that_names_none(self):
        result = pre_workflow_dispatch.fill_efforts(self.payload(
            {"justification": "the brief is long",
             "jobs": [{"label": "a", "model": "sonnet", "kind": "author", "spec": "tight"},
                      {"label": "b", "model": "sonnet", "kind": "author", "spec": "tight",
                       "justification": "own reason"}]}))
        jobs = result["updatedInput"]["args"]["jobs"]
        self.assertEqual(jobs[0]["justification"], "the brief is long")
        self.assertEqual(jobs[1]["justification"], "own reason")
        self.assertEqual(jobs[0]["effort"], "medium")

    def test_a_non_workflow_call_is_untouched(self):
        self.assertIsNone(pre_workflow_dispatch.fill_efforts(
            {"tool_name": "Agent", "tool_input": {"args": {"jobs": [{"label": "a", "model": "sonnet",
                                                                    "kind": "author", "spec": "tight"}]}}}))


if __name__ == "__main__":
    unittest.main()
