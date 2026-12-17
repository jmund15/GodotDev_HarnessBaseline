#!/usr/bin/env python3
"""Behavioral repairs for the J2 review-ledger dispositions that the redesigned ledger keeps: what a seat's saved
targets and observed calls engage."""
import unittest

import test_review_ledger as fixtures

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class EngagementTests(fixtures.RecordBase):
    def test_observed_calls_cover_and_gaps_still_revoke(self):
        module = fixtures.load_module(fixtures.TOOL)
        self.assertTrue(module._engaged("src/a.cs", ["src/a.cs"], {"src/a.cs"}, []))
        self.assertTrue(module._engaged("src/a.cs", ["src/a.cs"], None, []))
        self.assertFalse(module._engaged("src/a.cs", ["src/a.cs"], set(), []))
        self.assertFalse(module._engaged("src/a.cs", ["src/a.cs"], {"src/a.cs"}, ["a.cs unread"]))

    def test_saved_sidecar_targets_keep_landed_fallback(self):
        prepared = {"coverage": [{"label": "seat", "mandates": ["cq.C"],
            "status": "complete", "checked": {"toolsUsed": ["Read:src/a.cs"],
            "mandates": {"cq.C": "clean"}}, "gaps": [], "valid": 0,
            "tier": "executor", "effort": "high"}]}
        result = self.record("--sidecar-result", str(self.save(prepared)), "--files", "src/a.cs")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual({r["outcome"] for r in self.rows()}, {"clean"})
        self.assertEqual(self.pairs(self.uncovered()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
