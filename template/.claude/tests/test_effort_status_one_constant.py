#!/usr/bin/env python3
"""Proof for X2 D10: every caller that orders efforts reads `model_registry.EFFORT_ORDER`, and every caller
that reads a workflow host record's status reads `model_registry.WORKFLOW_TERMINAL_STATES`.

Each comparison is against the registry value, never a copied literal, so adding an effort rung or a
terminal status to the registry keeps the consumers in agreement without editing this proof. The status
half's behavior (a stopped run is finished) is proved in test_dispatch_result.py and the ultra candidate in
test_metrics_report_candidates.py; this file proves the consumers read the shared values.

Run: python3 .claude/tests/test_effort_status_one_constant.py
"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.abspath(os.path.join(HERE, ".."))
for path in (os.path.join(CLAUDE, "tools"), os.path.join(CLAUDE, "hooks")):
    if path not in sys.path:
        sys.path.insert(0, path)

import model_registry  # noqa: E402


def load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, os.path.join(CLAUDE, relpath))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OneLadderTests(unittest.TestCase):
    def test_metrics_report_orders_every_registry_rung_by_the_registry(self):
        om = load("metrics_report_one_ladder", os.path.join("tools", "metrics_report.py"))
        registry = tuple(model_registry.EFFORT_ORDER)
        self.assertEqual(sorted(registry, key=om._effort_rank), list(registry))
        self.assertLess(om._effort_rank(registry[-1])[0], om._effort_rank("not-a-rung")[0])
        self.assertLess(om._effort_rank("not-a-rung")[0], om._effort_rank("?")[0])

    def test_effort_rank_orders_a_rung_added_to_the_registry_map_above_an_unknown_effort(self):
        om = load("metrics_report_one_ladder_added", os.path.join("tools", "metrics_report.py"))
        saved = om.EFFORT_ORDER
        om.EFFORT_ORDER = dict(saved, beyond=max(saved.values()) + 1)
        try:
            self.assertLess(om._effort_rank("beyond")[0], om._effort_rank("not-a-rung")[0])
        finally:
            om.EFFORT_ORDER = saved

    def test_rung_order_extends_the_registry_ladder_with_none(self):
        self.assertEqual(model_registry.RUNG_ORDER, ("none",) + tuple(model_registry.EFFORT_ORDER))


class OneTerminalStatusTuple(unittest.TestCase):
    def test_dispatch_table_reads_the_registry_terminal_status_tuple(self):
        dt = load("dispatch_table_one_status", os.path.join("hooks", "dispatch_table.py"))
        import dispatch_result
        registry = model_registry.WORKFLOW_TERMINAL_STATES
        self.assertEqual(set(registry), set(dispatch_result.WORKFLOW_TERMINAL_STATES))
        for status in registry:
            self.assertTrue(dt.workflow_finished(status), status)
        self.assertEqual(set(dt.DONE_STATES), set(registry))
        self.assertTrue(set(dt.STOPPED_STATES) <= set(registry))


class SafeEffortsIsANamedSubset(unittest.TestCase):
    """SAFE_EFFORTS gates auto-approval of a fan-out job: ultra is outside it on purpose (it is the
    costliest rung, and a job outside the set falls through to owner approval)."""

    def test_safe_efforts_is_every_registry_rung_but_ultra(self):
        sidecar = load("sidecar_dispatch_context_one_ladder",
                       os.path.join("hooks", "sidecar_dispatch_context.py"))
        registry = tuple(model_registry.EFFORT_ORDER)
        self.assertIn("ultra", registry)
        self.assertEqual(sidecar.SAFE_EFFORTS, frozenset(registry) - {"ultra"})


if __name__ == "__main__":
    sys.exit(unittest.main(verbosity=1))
