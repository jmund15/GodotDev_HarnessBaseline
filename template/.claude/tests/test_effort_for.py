#!/usr/bin/env python3
"""Proof for `model_registry.effort_for(alias, kind, reading)`: the computed effort of a job.

The ladder's `effort` cell is the only source. Each case plants its own ladder table (the cells this proof
chooses) and an in-memory copy of the live registry, so an owner's cell edit never reds these cases.

    python3 .claude/tests/test_effort_for.py
"""
import copy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import model_registry  # noqa: E402

HEADER = "| model | strengths | evidence | cost | effort | ± |\n|---|---|---|---|---|---|\n"


def plant_ladder(tmp, cells):
    """A ladder file holding one Role guidance row per {model: effort cell}."""
    rows = "".join("| %s | s | use | 5 | %s | + |\n" % (model, cell) for model, cell in cells.items())
    path = Path(tmp) / "ladder.md"
    path.write_text("## Role guidance\n\n" + HEADER + rows + "\n## Compaction\n", encoding="utf-8")
    return path


PLANT = {
    # tight-spec spelled with a hyphen; converged and ambiguous in their own segments
    "beta": "`medium` checklist audit lenses (a verdict per item), tight-spec execution · `medium` ambiguous execution · "
              "`high`–`xhigh` plan review and design-review lenses, higher as the subject grows · `low` ledger",
    # tight spelled with a space; the scout terms sit in a range segment
    "alpha": "`medium` converged and tight spec execution · `high` ambiguous execution (unmeasured) · "
             "`low` copyable extraction · `high`–`max` surveys",
    # locate, enumerate, extract as the scout segment; an author judged job has no segment here
    "gamma": "`low` converged execution under an oracle, locate, mechanical fan-out (unmeasured) · `high` anchored review lenses",
}


def planted_registry():
    """A synthetic roster: each planted alias is one row of its own family on one transport."""
    models = [{"id": "%s-model" % a, "alias": a, "family": a, "transport": "anthropic", "lifecycle": "current",
               "roles": ["executor"], "effort": {"evidence": "see-ladder", "avoid": avoid}}
              for a, avoid in (("alpha", []), ("beta", ["low", "max"]), ("gamma", []))]
    return {"models": models, "transports": {"anthropic": {"effortValues": ["low", "medium", "high", "xhigh", "max"]}}}


class EffortFor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="effort_for_")
        self.data = planted_registry()
        self.ladder = plant_ladder(self.tmp, PLANT)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def effort(self, alias, kind, reading, data=None):
        return model_registry.effort_for(alias, kind, reading, data=data or self.data, path=self.ladder)

    def test_a_tight_author_job_computes_the_tight_or_converged_segment(self):
        self.assertEqual(self.effort("beta", "author", "tight"), ("medium", "computed"))
        self.assertEqual(self.effort("alpha", "author", "tight"), ("medium", "computed"))
        self.assertEqual(self.effort("gamma", "author", "tight"), ("low", "computed"))

    def test_a_judged_author_job_is_unchecked(self):
        # No check scores judged work, so no tool computes its effort (failures design X8).
        self.assertEqual(self.effort("alpha", "author", "judged"), (None, "unchecked"))
        self.assertEqual(self.effort("beta", "author", "judged"), (None, "unchecked"))

    def test_a_tight_scout_job_computes_the_extraction_segment(self):
        self.assertEqual(self.effort("alpha", "scout", "tight"), ("low", "computed"))
        self.assertEqual(self.effort("gamma", "scout", "tight"), ("low", "computed"))

    def test_a_judged_scout_job_and_a_row_with_no_matching_segment_are_unchecked(self):
        self.assertEqual(self.effort("gamma", "scout", "judged"), (None, "unchecked"))
        self.assertEqual(self.effort("gamma", "author", "judged"), (None, "unchecked"))

    def test_a_range_computes_its_low_end(self):
        self.assertEqual(self.effort("beta", "reviewer", "review"), (None, "unchecked"))
        self.assertEqual(self.effort("alpha", "scout", "tight"), ("low", "computed"))

    def test_a_checklist_lens_and_a_review_lens_get_different_efforts_on_sonnet(self):
        self.assertEqual(self.effort("beta", "reviewer", "checklist"), ("medium", "computed"))
        self.assertEqual(self.effort("beta", "reviewer", "review"), (None, "unchecked"))

    def test_an_avoided_level_is_unchecked(self):
        data = copy.deepcopy(self.data)
        model_registry.resolve("beta", data)["effort"]["avoid"] = ["medium"]
        self.assertEqual(self.effort("beta", "author", "tight", data=data), (None, "unchecked"))

    def test_an_unknown_reading_is_unchecked(self):
        self.assertEqual(self.effort("beta", "author", None), (None, "unchecked"))

    def pin(self, alias, kind, reading, explicit=None, owner=False, measured=False):
        return model_registry.pin_effort(alias, kind, reading, explicit, owner, measured,
                                         data=self.data, path=self.ladder)

    def test_a_job_with_no_effort_runs_the_computed_one(self):
        self.assertEqual(self.pin("beta", "author", "tight"), ("medium", "computed"))

    def test_an_explicit_effort_above_the_computed_one_is_capped(self):
        self.assertEqual(self.pin("alpha", "author", "tight", "max"), ("medium", "capped"))

    def test_an_explicit_effort_at_or_below_the_computed_one_runs(self):
        self.assertEqual(self.pin("alpha", "author", "tight", "low"), ("low", "pinned"))
        self.assertEqual(self.pin("alpha", "author", "tight", "medium"), ("medium", "pinned"))
        self.assertEqual(self.pin("alpha", "author", "tight", "high"), ("medium", "capped"))

    def test_an_owner_pin_or_a_measurement_run_keeps_an_explicit_effort_above(self):
        self.assertEqual(self.pin("alpha", "author", "tight", "max", owner=True), ("max", "owner"))
        self.assertEqual(self.pin("alpha", "author", "tight", "max", measured=True), ("max", "measurement"))

    def test_a_job_with_no_matching_reading_keeps_its_own_effort(self):
        for alias in ("gamma", "alpha"):
            self.assertEqual(self.pin(alias, "author", "judged", "max"), ("max", "unchecked"))
            self.assertEqual(self.pin(alias, "author", "judged"), (None, "unchecked"))

    def test_no_registry_row_keeps_a_byshape_block(self):
        # The ladder is the only source of an effort: a registry `byShape` block would be a second home.
        text = model_registry.find_registry().read_text(encoding="utf-8")
        self.assertNotIn('"byShape"', text)


if __name__ == "__main__":
    unittest.main()
