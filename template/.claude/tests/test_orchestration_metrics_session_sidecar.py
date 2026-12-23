"""Proof cases for the sidecar rows of a session's metrics: which runs are its dispatches, and what each row carries.

A session's runs are the lines its launches wrote into its job index (`job_state.launches`). The index lines and
journals are written by the launcher's own code (`_job_plant.py`); the transcripts are trimmed captures.
"""
import importlib.util
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import ROOT, SID, JobPlant, stamp  # noqa: E402
import job_state  # noqa: E402

spec = importlib.util.spec_from_file_location("om_session_sidecar", os.path.join(ROOT, "tools", "orchestration_metrics.py"))
om = importlib.util.module_from_spec(spec)
spec.loader.exec_module(om)

AUTHORITY = {"label": "identity-probe", "transport": "codex", "attestedModel": "proxy-runtime",
             "servedModel": "client-claim", "requestedModel": "requested-pin", "exitCode": 0}


class Base(unittest.TestCase):
    def setUp(self):
        self.plant = JobPlant()
        self.plant.__enter__()
        self.addCleanup(self.plant.__exit__)
        os.makedirs(os.path.join(self.plant.root, "tasks"))
        os.environ.update(HARNESS_TASK_RECORD_DIR=os.path.join(self.plant.root, "tasks"),
                          HARNESS_REVIEW_LEDGER=os.path.join(self.plant.root, "review_ledger.jsonl"))
        self.session = os.path.join(self.plant.root, SID)

    def dump(self, path, value):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(value, fh)
        return path

    def recorded(self, label, attempt=1, parent=SID, ago=10, **fields):
        self.dump(self.plant.record(label, attempt), {
            "timestamp": stamp(ago), "parentSessionId": parent, "label": label, "transport": "opencode",
            "costModel": "marginal-usd", "servedModel": "muse-spark", "requestedModel": "muse", "effort": "low",
            "inputTokens": 11, "outputTokens": 7, "cacheReadTokens": 3, "numTurns": 1, "durationMs": 250,
            "costUSD": 0.0, "exitCode": 0, **fields})

    def rows(self, session=None, diagnostics=None):
        return {row["label"]: row for row in om.collect_session_sidecar(session or self.session, diagnostics)}


class TheSessionsRuns(Base):
    def test_a_run_is_the_sessions_by_its_line_and_its_record(self):
        for label in ("mine", "stale", "foreign", "again", "same-second"):
            self.plant.direct(label, ago=60)
        self.recorded("mine")
        self.recorded("same-second", ago=60)
        self.recorded("stale", ago=4000)
        self.recorded("foreign", parent="another-session")
        self.recorded("again", ago=50)
        self.plant.direct("again", ago=5)
        self.recorded("no-line")
        self.assertEqual(set(self.rows()), {"mine", "same-second"},
                         "a record older than its launch, another session's, one a relaunch will replace, and one with no line")
        self.assertEqual(set(self.rows(self.session + ".jsonl")), {"mine", "same-second"})
        self.assertEqual(self.rows(os.path.join(self.plant.root, "absent")), {})

    def test_a_job_taken_over_is_rated_by_the_session_that_launched_it(self):
        job_state.append(SID, {"open": "run", "id": "b", "at": 1.0, "record": self.plant.record("b"), "adopted": "gone"})
        self.recorded("b")
        self.assertEqual(self.rows(), {})

    def test_a_run_that_left_no_record_is_a_row_only_when_a_dispatch_ran(self):
        for label, act in (("running", lambda: self.plant.start("running")), ("clean", lambda: self.plant.end("clean")),
                           ("died", lambda: self.plant.start("died", alive=False)), ("refused", lambda: self.plant.end("refused", 2))):
            self.plant.direct(label)
            open(self.plant.record(label), "w").close()  # a launcher creates its record empty and fills it at exit
            act()
        self.plant.direct("preflight")
        self.plant.end("preflight", 12)
        diagnostics = []
        rows = self.rows(diagnostics=diagnostics)
        self.assertEqual(set(rows), {"clean", "died"})
        self.assertEqual([rows["died"][key] for key in ("state", "inp", "cost_usd", "run")],
                         ["no-record", None, None, "sidecar-L-died"])
        self.assertEqual({os.path.basename(d["path"]): d["status"] for d in diagnostics},
                         {"refused.record.json": "launch-failed", "preflight.record.json": "launch-failed"})

    def test_a_record_that_is_no_object_is_no_row(self):
        self.plant.direct("bad")
        self.dump(self.plant.record("bad"), [])
        self.assertEqual(self.rows(), {})

    def test_a_probe_fanouts_row_is_an_instrument(self):
        self.plant.fanout({"label": "a"}, index=False)
        self.plant.direct("a")
        self.recorded("a")
        self.assertIsNone(self.rows()["a"].get("instrument"))
        with open(self.plant.inventory, encoding="utf-8") as fh:
            document = json.load(fh)
        self.dump(self.plant.inventory, dict(document, probe=True))
        self.assertTrue(self.rows()["a"]["instrument"])


class WhatARowCarries(Base):
    def row(self, **fields):
        return om._sidecar_record_row(self.dump(self.plant.record("probe"), dict(AUTHORITY, **fields)))

    def test_the_attested_model_is_the_served_one(self):
        spend = self.dump(os.path.join(self.plant.root, "ledger.jsonl"), AUTHORITY)
        for row in (self.row(), om.collect_sidecar(spend)[0]):
            self.assertEqual((row["model"], row["identity_basis"]), ("proxy-runtime", "attestedModel"))
        self.assertTrue(self.row()["model_observed"])
        self.assertEqual(om._sidecar_record_row(self.dump(self.plant.record("x"), {"label": "x", "requestedModel": "asked",
                                                                                 "exitCode": 0}))["model"], "?")

    def test_a_pin_basis_is_kept_only_when_legal(self):
        self.assertEqual([self.row(pinBasis="cell,tight").get(key) for key in ("pick", "spec")], ["cell", "tight"])
        for value in (None, "cell", "vibes,tight", "cell,vague", ",tight", "cell,tight,extra"):
            with self.subTest(value):
                self.assertFalse({"pick", "spec"} & set(self.row(pinBasis=value)))


class TheTranscriptsIdentity(Base):
    def turns(self, *turns):
        path = os.path.join(self.plant.root, "identity.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for sidechain, model, effort in turns:
                fh.write(json.dumps({"type": "assistant", "isSidechain": sidechain, "effort": effort, "message": {
                    "role": "assistant", "model": model, "content": [{"type": "text", "text": "a turn"}]}}) + "\n")
        return om.transcript_identity(path)

    def test_a_session_drops_its_synthetic_and_sidechain_rows_and_a_subagent_reads_its_own(self):
        self.assertEqual(self.turns((False, "<synthetic>", None), (True, "claude-haiku-5-5", "medium"),
                                    (False, "claude-sonnet-5-5", "xhigh")), ("claude-sonnet-5-5", "xhigh"))
        self.assertEqual(self.turns((True, "claude-haiku-5-5", "medium"), (True, "claude-haiku-5-5", "medium")),
                         ("claude-haiku-5-5", "medium"))


if __name__ == "__main__":
    unittest.main()
