"""Proof cases for the launch's kind in the dispatch log: each route's row holds the kind its launch recorded.

The native run record and the sidecar record are trimmed captures (`fixtures/launch_kind/`); the index lines and
journals are written by the launcher's own code (`_job_plant.py`).

    python3 .claude/tests/test_orchestration_metrics_kind.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _job_plant import ROOT, SID, JobPlant, stamp  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "launch_kind")
spec = importlib.util.spec_from_file_location("om_launch_kind", os.path.join(ROOT, "tools", "orchestration_metrics.py"))
om = importlib.util.module_from_spec(spec)
spec.loader.exec_module(om)


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return json.load(fh)


class Base(unittest.TestCase):
    def setUp(self):
        self.plant = JobPlant()
        self.plant.__enter__()
        self.addCleanup(self.plant.__exit__)
        os.makedirs(os.path.join(self.plant.root, "tasks"))
        os.environ.update(HARNESS_TASK_RECORD_DIR=os.path.join(self.plant.root, "tasks"),
                          HARNESS_REVIEW_LEDGER=os.path.join(self.plant.root, "review_ledger.jsonl"))
        self.session = os.path.join(self.plant.root, SID)
        planted = mock.patch.multiple(om, ARCHIVE=os.path.join(self.plant.root, "archive.jsonl"),
                                      AI_WORKER_LEDGER=os.path.join(self.plant.root, "ai_worker_calls.jsonl"))
        planted.start()
        self.addCleanup(planted.stop)

    def dump(self, path, value):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(value, fh)

    def native(self):
        run = fixture("native_run.json")
        self.dump(os.path.join(self.session, "workflows", run["runId"] + ".json"), run)

    def sidecar(self, label, kind="author"):
        record = fixture("sidecar.record.json")
        record.update(label=label, launchId="L-" + label, timestamp=stamp(10))
        record["toolProfile"]["kind"] = kind
        self.plant.direct(label, kind=kind)
        self.dump(self.plant.record(label), record)

    def run_main(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["orchestration_metrics.py", "--session", self.session, *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = om.main()
        self.assertEqual(rc, 0, out.getvalue())

    def archived(self):
        return {row["label"]: row for row in om._archive_records()}


class TheLaunchsKind(Base):
    def test_launch_kind_reaches_the_log_from_a_native_and_a_sidecar_job(self):
        self.native()
        self.sidecar("job-sidecar")
        self.run_main("--archive")
        self.assertEqual({label: row.get("kind") for label, row in self.archived().items()},
                         {"job-native": "reviewer", "job-sidecar": "author"})

    def test_a_stopped_run_takes_its_kind_from_its_launch_line(self):
        self.plant.direct("job-stopped", kind="judge")
        os.makedirs(os.path.dirname(self.plant.record("job-stopped")), exist_ok=True)
        open(self.plant.record("job-stopped"), "w").close()  # a launcher creates its record empty and fills it at exit
        self.plant.start("job-stopped", alive=False)
        rows = om.collect_session_sidecar(self.session)
        self.assertEqual([(row["state"], row.get("kind")) for row in rows], [("no-record", "judge")])

    def test_a_ledger_row_carries_its_profiles_kind(self):
        ledger = os.path.join(self.plant.root, "ledger.jsonl")
        profiled = fixture("sidecar.record.json")  # a spend-ledger row is the launch record's own line
        bare = {key: value for key, value in profiled.items() if key != "toolProfile"}
        with open(ledger, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(row) + "\n" for row in (profiled, dict(bare, label="job-bare")))
        rows = {row["label"]: row for row in om.collect_sidecar(ledger)}
        self.assertEqual(rows["job-sidecar"].get("kind"), "author")
        self.assertNotIn("kind", rows["job-bare"])

    def test_a_shape_rating_names_the_kind_it_was_given_for_on_both_routes(self):
        self.native()
        self.sidecar("job-sidecar")
        for label in ("job-native", "job-sidecar"):
            self.run_main("--rate", label, "clean", "--shape", "right")
        self.assertEqual({label: row["shape_profile"] for label, row in self.archived().items()},
                         {"job-native": "reviewer", "job-sidecar": "author"})

    def test_a_rated_clean_row_and_a_stored_clean_row_are_told_apart(self):
        run = fixture("native_run.json")
        labels = ["job-first", "job-second", "job-third"]
        pins = {label: "sonnet/low/lane-review tier:executor" for label in labels}
        run["logs"] = ["PINS " + json.dumps(pins)]
        run["workflowProgress"] = [dict(run["workflowProgress"][0], label=label, agentId="a%d" % n)
                                   for n, label in enumerate(labels)]
        self.dump(os.path.join(self.session, "workflows", run["runId"] + ".json"), run)
        self.run_main("--rate", "job-first", "clean")
        self.run_main("--archive")
        self.run_main("--rate", "job-second", "clean")
        self.assertEqual({label: (row["outcome"], row.get("outcome_basis")) for label, row in self.archived().items()},
                         {"job-first": ("clean", "rated"), "job-second": ("clean", "rated"),
                          "job-third": ("clean", "unmarked")})


if __name__ == "__main__":
    unittest.main()
