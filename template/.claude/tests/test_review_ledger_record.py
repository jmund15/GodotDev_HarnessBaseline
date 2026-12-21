#!/usr/bin/env python3
"""`review_ledger.py record`: the rows a seat, a fold and an inline check write, and what the write refuses.

    python3 .claude/tests/test_review_ledger_record.py

Every case builds a throwaway repo by writing git objects directly, a planted `.claude` directory (mandate catalog
and rule files) and a planted ledger, then calls the tool's `main` in-process. The fixtures are
`test_review_ledger`'s: one repo builder and one catalog serve both files.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_review_ledger as fixtures  # noqa: E402
from test_review_ledger import (  # noqa: E402
    BuiltOnce, RecordBase, REVIEW_SCOPE, Repo, TOOL, TOOLS, load_module, section_text,
)

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class DerivedRecordTests(RecordBase):
    def test_fold_requires_exact_origin_map(self):
        args = ("--inline", "fold", "--mandate", "cq.C", "--outcome", "clean", "--files", "src/a.cs")
        missing = self.record(*args)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("--from", missing.stderr.decode())
        wrong = self.record(*args, "--from", str(self.save({"other": None})))
        self.assertEqual(wrong.returncode, 2)
        self.assertIn("--files", wrong.stderr.decode())

    def test_inline_origin_and_recorded_blob_are_readable_objects(self):
        old = self.blob("src/a.cs")
        self.plant_rows(self.row())
        self._write("src/a.cs", "uncommitted fix\n")
        result = self.record("--inline", "fold", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "--from", str(self.save({"src/a.cs": old})))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = self.rows()[-1]
        self.assertEqual(row["from"], {"src/a.cs": old})
        obj = subprocess.run(["git", "cat-file", "blob", row["files"]["src/a.cs"]], cwd=self.repo,
                             capture_output=True)
        self.assertEqual(obj.returncode, 0, obj.stderr.decode())
        self.assertEqual(obj.stdout, b"uncommitted fix\n")

    def test_recorded_override_blob_is_written_even_when_not_yet_an_object(self):
        self._write("src/a.cs", "override bytes\n")
        blob = self.blob("src/a.cs")
        result = self.record("--inline", "check", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "--blobs", str(self.save({"src/a.cs": blob})))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        obj = subprocess.run(["git", "cat-file", "blob", blob], cwd=self.repo, capture_output=True)
        self.assertEqual(obj.returncode, 0, obj.stderr.decode())
        self.assertEqual(obj.stdout, b"override bytes\n")

class RecordTests(RecordBase):
    def test_live_seats_source_records_without_a_completed_run_record(self):
        directory = self.root / 'sessions/sess1/subagents/workflows/wf_live'
        directory.mkdir(parents=True)
        body = {'checked': {'toolsUsed': ['Read:src/a.cs'], 'stoppedAt': 'nothing-in-scope',
                            'basis': 'cq.C: clean', 'mandates': {'cq.C': 'clean'}}, 'findings': [], 'gaps': []}
        events = [{'type': 'started', 'agentId': 'a1', 'label': 'review:seat-code-reviewer', 'phase': 'Review'},
                  {'type': 'result', 'agentId': 'a1', 'result': body}]
        (directory / 'journal.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))
        (directory / 'agent-a1.meta.json').write_text(json.dumps({'model': 'served-live', 'agentType': 'workflow-subagent'}))
        seats = self.save({'review:seat-code-reviewer': {'model': 'requested-live', 'effort': 'high',
                           'tier': 'executor', 'mandates': ['cq.C'], 'mustRead': []}}, 'seats.json')
        self.assertFalse((directory.parents[2] / 'workflows/wf_live.json').exists())
        result = self.record('--seats-file', str(seats), '--workflow-dir', str(directory), '--files', 'src/a.cs')
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = self.rows()[0]
        self.assertEqual((row['seat'], row['model'], row['modelObserved'], row['effort'], row['tier']),
                         ('seat-code-reviewer', 'served-live', True, 'high', 'executor'))
        self.assertEqual(row['outcome'], 'clean')
        self.assertEqual(row['files'], {'src/a.cs': self.blob('src/a.cs')})

    def test_a_split_seat_records_its_roster_mandates(self):
        # Captured live: wf_58595384-a21 split one lens into seats sa-harness-quality-a..e; the seats file named no
        # mandate, so each seat recorded under its own key, which no catalog holds, and the panel wrote no row.
        directory = self.root / 'sessions/sess1/subagents/workflows/wf_split'
        directory.mkdir(parents=True)
        body = {'checked': {'toolsUsed': ['Read:src/a.cs'], 'stoppedAt': 'nothing-in-scope', 'basis': 'read src/a.cs',
                            'mandates': {'seat-split-b': 'clean'}}, 'findings': [], 'gaps': []}
        events = [{'type': 'started', 'agentId': 'a1', 'label': 'review:seat-split-b', 'phase': 'Review'},
                  {'type': 'result', 'agentId': 'a1', 'result': body}]
        (directory / 'journal.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))
        (directory / 'agent-a1.meta.json').write_text(json.dumps({'model': 'served-live', 'agentType': 'workflow-subagent'}))
        seats = self.save({'review:seat-split-b': {'model': 'requested-live', 'effort': 'high',
                           'tier': 'executor', 'mandates': [], 'mustRead': []}}, 'seats.json')
        result = self.record('--seats-file', str(seats), '--workflow-dir', str(directory), '--files', 'src/a.cs',
                             '--roster', str(self.roster(self.seat('seat-split-b'))))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertNotIn('not in the catalog', result.stderr.decode())
        self.assertEqual([(r['seat'], r['mandate'], r['outcome']) for r in self.rows()], [('seat-split-b', 'cq.C', 'clean')])

    def test_record_deleted_subject_writes_commit_keyed_tombstone(self):
        self.r.files.pop("src/a.cs")
        (self.repo / "src/a.cs").unlink()
        deleted = self._commit("delete subject")
        self._write("src/b.cs", "later\n")
        self._commit("later unrelated change")
        result = self.record("--inline", "check", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "never-existed.cs")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self.rows()[0]["files"], {"src/a.cs": "deleted:" + deleted})
        self.assertIn("never-existed.cs", result.stderr.decode())

    def test_record_whose_every_named_file_fails_to_resolve_refuses(self):
        # A row whose every named path is absent covers nothing; recording it silently reads as coverage.
        result = self.record("--inline", "check", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "gone/src/a.cs", "never-existed.cs")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("2", result.stderr.decode())
        self.assertEqual(self.rows(), [])

    def test_a_contended_ledger_record_waits_for_the_lock_and_writes_its_row(self):
        sys.path.insert(0, str(TOOLS.parent / "hooks"))
        try:
            import _hook_state
        finally:
            sys.path.remove(str(TOOLS.parent / "hooks"))
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        lock_module = _hook_state._file_lock
        held = lock_module.acquire(str(self.ledger) + ".lock", 2.0)
        self.assertIsNotNone(held)
        released = []
        real_sleep = time.sleep

        def release_on_poll(_seconds):
            if not released:
                released.append(True)
                lock_module.release(held)
            real_sleep(0)

        saved_time, saved_wait = lock_module.time, _hook_state._LOCK_WAIT_SECONDS
        lock_module.time = types.SimpleNamespace(monotonic=time.monotonic, sleep=release_on_poll)
        _hook_state._LOCK_WAIT_SECONDS = 0
        try:
            result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                                 "--files", "src/a.cs")
        finally:
            lock_module.time, _hook_state._LOCK_WAIT_SECONDS = saved_time, saved_wait
            if not released:
                lock_module.release(held)
        self.assertEqual(result.returncode, 0, result.stdout.decode() + result.stderr.decode())
        self.assertEqual(released, [True])
        self.assertEqual(len(self.rows()), 1)

    def test_head_records_the_reviewed_commit_blob_not_the_live_worktree(self):
        reviewed = self.head()
        reviewed_blob = self.blob("src/a.cs")
        self._write("src/a.cs", "two\n")
        self._commit("C")
        self._write("src/a.cs", "three\n")
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "src/gone.cs", "--head", reviewed)
        self.assertEqual(result.returncode, 0, result.stdout.decode() + result.stderr.decode())
        row = self.rows()[0]
        self.assertEqual(row["head"], reviewed)
        self.assertEqual(row["files"], {"src/a.cs": reviewed_blob})
        self.assertIn("src/gone.cs", result.stderr.decode())

    def test_a_head_that_names_no_commit_exits_2(self):
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "--head", "deadbeef")
        self.assertEqual(result.returncode, 2, result.stdout.decode() + result.stderr.decode())
        self.assertEqual(self.rows(), [])

    def test_blobs_records_the_bytes_the_review_read_not_the_folded_worktree(self):
        reviewed_blob = self.blob("src/a.cs")
        self._write("src/a.cs", "folded\n")
        blobs = self.save({"src/a.cs": reviewed_blob}, name="blobs.json")
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "--blobs", str(blobs))
        self.assertEqual(result.returncode, 0, result.stdout.decode() + result.stderr.decode())
        self.assertEqual(self.rows()[0]["files"], {"src/a.cs": reviewed_blob})

    def test_blobs_that_is_not_a_path_to_sha_map_exits_2(self):
        blobs = self.save({"src/a.cs": None}, name="blobs.json")
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                             "--files", "src/a.cs", "--blobs", str(blobs))
        self.assertEqual(result.returncode, 2, result.stdout.decode() + result.stderr.decode())
        self.assertEqual(self.rows(), [])

    def test_engaged_owns_every_engagement_clause(self):
        engaged = load_module(TOOL)._engaged
        names = ["src/a.cs", "src", ".claude/tests/test_x.py"]
        cases = (("a target names it, no transcript, no gap", "src/a.cs", None, [], True),
                 ("a directory target engages nothing beneath it", "src/b.cs", None, [], False),
                 ("the bound clipped the gaps", "src/a.cs", None, None, False),
                 ("the transcript shows a call on it", "src/a.cs", ["src/a.cs"], [], True),
                 ("the transcript shows no call on it", "src/a.cs", ["src/b.cs"], [], False),
                 ("a gap names it", "src/a.cs", None, ["skimmed src/a.cs"], False),
                 ("a gap names another file", "src/a.cs", None, ["skimmed src/b.cs"], True),
                 ("a gap names it by basename", ".claude/tests/test_x.py", None,
                  ["test_x.py and close_predicates.py were not read"], False),
                 ("a gap names an unrelated basename", ".claude/tests/test_x.py", None,
                  ["close_predicates.py and my_test_x.pyc were not read"], True))
        for name, path, called, gaps, expected in cases:
            with self.subTest(name):
                self.assertIs(engaged(path, names, called, gaps), expected)

    def test_a_sidecar_seat_gap_naming_a_file_leaves_it_unengaged(self):
        coverage = {"label": "sa-seat", "mandates": ["cq.C", "cq.D"], "uncoveredMandates": [], "status": "completed",
                    "valid": 0, "gaps": ["src/a.cs was only skimmed"],
                    "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads"}}
        self.assertEqual(self._sidecar(coverage), {"cq.C": "incomplete", "cq.D": "incomplete"})

    def test_a_sidecar_seat_that_read_every_line_of_a_must_read_file_engages_it(self):
        lines = len((self.repo / "src/a.cs").read_text(encoding="utf-8").splitlines())
        for name, read, expected in (("whole", [[1, lines]], "clean"), ("short", [[1, lines - 1]], "incomplete")):
            with self.subTest(name):
                self.reset_ledger()
                coverage = {"label": "sa-seat", "mandates": ["cq.C"], "uncoveredMandates": [], "status": "completed",
                            "valid": 0, "gaps": [], "mustReadEvidence": "observed",
                            "mustReadSpans": [{"path": "src/a.cs", "lines": lines, "read": read}],
                            "checked": {"toolsUsed": ["Read"], "stoppedAt": "exhausted-leads"}}
                self.assertEqual(self._sidecar(coverage), {"cq.C": expected})

    # Cut from a real seat transcript (run wf_a7849ac0-4e0, an architecture sweep): one must-read diff as its Bash `cat`
    # returned it. The blank last line is the diff's own, and the job's line count stops before it.
    SHELL_SUBJECT = ".claude/scripts/_proof_runner/catalog.py"
    SHELL_DIFF = (
        ".claude/scripts/_proof_runner/catalog.py\n"
        "diff --git a/.claude/scripts/_proof_runner/catalog.py b/.claude/scripts/_proof_runner/catalog.py\n"
        "index d2173534e..18680dc21 100644\n"
        "--- a/.claude/scripts/_proof_runner/catalog.py\n"
        "+++ b/.claude/scripts/_proof_runner/catalog.py\n"
        "@@ -611,6 +611,11 @@ class Catalog:\n"
        "     def proofs_set(self):\n"
        "         return set(self.proofs)\n"
        " \n"
        "+    def named(self, name):\n"
        '+        """The repository paths of the proofs whose file name is `name`, excluded ones too."""\n'
        "+        return sorted(p for p in dict.fromkeys(self.view.discover() + self.proofs + self.floor)\n"
        "+                      if posixpath.basename(p) == name)\n"
        "+\n"
        " \n"
        " def build_parser(repo_root):\n"
        '     parser = argparse.ArgumentParser(description="Run harness proofs and stamp unchanged passing inputs.",\n'
        "\n")

    def test_a_seat_shown_a_must_read_diff_to_its_last_content_line_engages_its_file(self):
        inputs, name = ".claude/scratch/pr1/inputs", "subject-3.diff"
        self._write(self.SHELL_SUBJECT, "x\n")
        self._write(inputs + "/" + name, self.SHELL_DIFF)
        self._commit("C")
        review_result = load_module(TOOLS / "review_result.py")
        counted = load_module(TOOLS / "lens_briefs.py").line_count((self.repo / inputs / name).as_posix())
        must_read = [{"path": inputs + "/" + name, "lines": counted}]
        cd = "cd %s && " % (self.repo / inputs).as_posix()
        head = "".join(self.SHELL_DIFF.splitlines(True)[:10])
        for case, command, output, expected in (
                ("cat", cd + "cat " + name, self.SHELL_DIFF, "clean"),
                ("a chain the command parser cannot read", cd + "ls && cat " + name,
                 name + "\n" + self.SHELL_DIFF, "clean"),
                ("only the top of the diff", cd + "head -n 10 " + name, head, "incomplete")):
            with self.subTest(case):
                self.reset_ledger()
                transcript = self.root / "seat.jsonl"
                transcript.write_text("".join(json.dumps({"message": {"content": [block]}}) + "\n" for block in (
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}},
                    {"type": "tool_result", "tool_use_id": "t1", "content": output})), encoding="utf-8")
                reads = review_result.called_reads(transcript, self.repo, must_read)
                coverage = {"label": "sa-seat", "mandates": ["cq.C"], "uncoveredMandates": [], "status": "completed",
                            "valid": 0, "gaps": [], "mustReadEvidence": "observed",
                            "mustReadSpans": review_result.must_read_spans(must_read, reads, self.repo),
                            "checked": {"toolsUsed": ["Bash"], "stoppedAt": "exhausted-leads"}}
                prepared = self.save({"counts": {}, "sources": [], "coverage": [coverage]}, "prepared.json")
                result = self.record("--sidecar-result", str(prepared), "--files", self.SHELL_SUBJECT,
                                     "--roster", str(self.roster(self.seat("sa-seat", ("cq.C",)))))
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual([(r["outcome"], list(r["files"])) for r in self.rows()],
                                 [(expected, [self.SHELL_SUBJECT] if expected == "clean" else [])])

    def test_a_mandate_outside_the_catalog_is_refused_naming_it(self):
        for args in (("--inline", "pr_scripted_checks", "--mandate", "nope-key"),
                     ("--inline", "session_audit", "--mandate", "nope-key")):
            with self.subTest(args=args):
                result = self.record(*args, "--outcome", "clean", "--files", "src/a.cs")
                self.assertEqual(result.returncode, 2, result.stderr.decode())
                self.assertIn("nope-key", result.stderr.decode())
                self.assertEqual(self.rows(), [])

    def _ingested(self, reply, mandates=("cq.C", "cq.D"), must_read=None):
        """A prepared sidecar review built by `review_result.ingest` from one `sa-seat` return."""
        sys.path.insert(0, str(TOOLS))
        try:
            import review_result
        finally:
            sys.path.remove(str(TOOLS))
        record = {"exitCode": 0, "schemaValid": True, "engagement": "proven"}
        seat = {"label": "sa-seat", "mandates": list(mandates), "payload": {"structured_output": reply},
                "record": record}
        if must_read is not None:
            seat["mustRead"] = must_read
        return self.save(review_result.ingest([seat]), "prepared.json")

    def test_a_capability_partial_seat_leaves_an_unopened_file_incomplete_and_covers_a_named_one(self):
        self._write("src/b.cs", "b\n")
        self._commit("C")
        roster = self.roster(self.seat("sa-seat", ("cq.C", "cq.D")))
        finding = {"agent": "cq.D", "action": "FIX", "category": "bug", "file": "src/a.cs:1",
                   "description": "defect", "rationale": "reason"}
        cases = (("gap names the unopened file", ["Read:src/a.cs"], {"item": "src/b.cs", "reason": "capability"},
                  {("cq.C", "clean", ("src/a.cs",)), ("cq.D", "findings", ("src/a.cs",))}),
                 ("a target names the file", ["Read:src/a.cs", "Read:src/b.cs"],
                  {"item": "caller trace", "reason": "capability"},
                  {("cq.C", "clean", ("src/a.cs", "src/b.cs")), ("cq.D", "findings", ("src/a.cs", "src/b.cs"))}))
        for name, targets, gap, expected in cases:
            with self.subTest(name):
                self.reset_ledger()
                reply = {"findings": [finding], "gaps": [gap],
                         "checked": {"toolsUsed": targets, "stoppedAt": "exhausted-leads", "basis": "read the diff",
                                     "mandates": {"cq.C": "clean", "cq.D": "findings"}}}
                result = self.record("--sidecar-result", str(self._ingested(reply)), "--files", "src/a.cs",
                                     "src/b.cs", "--roster", str(roster))
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual({(r["mandate"], r["outcome"], tuple(r["files"])) for r in self.rows()}, expected)

    def test_a_recorded_capability_partial_seat_return_covers_the_file_its_targets_name(self):
        """End to end: the committed seat return is ingested, `record --sidecar-result` saves its rows, and
        `uncovered` reads them."""
        self._write("src/b.cs", "b\n")
        self._commit("C")
        reply = json.loads((Path(__file__).resolve().parent / "fixtures" / "review_gap_only_seat_return.json")
                           .read_text(encoding="utf-8"))
        must_read = [{"path": "src/a.cs", "lines": 1}, {"path": "callers outside this diff", "lines": 0}]
        ret = self._ingested(reply, must_read=must_read)
        roster = self.roster(self.seat("sa-seat", ("cq.C", "cq.D")))
        result = self.record("--sidecar-result", str(ret), "--files", "src/a.cs", "src/b.cs", "--roster", str(roster))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self.pairs(self.uncovered(("src/a.cs",), "cq.C")), [])
        self.assertEqual(self.pairs(self.uncovered(("src/b.cs",), "cq.C")),
                         [self.pair("cq.C", "src/b.cs")])

    def _dispatch_run(self, name, deliverable, spilled=True, must_read=None):
        """A dispatch.js run: one lens job naming its seat (and its `mustRead` when given), plus a non-review job,
        as the session journals it."""
        # The ledger expands this seat through the live review registry, which each consumer forks (keep-local): a
        # checkout whose registry carries no such lens never ships this project's lens, so there is nothing to run.
        if "cq.C" not in (load_module(TOOLS / "lens.py").seat_mandates("sa-design-semantics") or []):
            self.skipTest("this checkout's review registry has no sa-design-semantics lens")
        session = self.root / "sessions" / "sess1"
        (session / "workflows").mkdir(parents=True, exist_ok=True)
        spill = ".claude/scratch/pr1/spill"
        lens_job = {"label": "pr1-sa-design-semantics", "seat": "sa-design-semantics", "mandates": ["sa-design-semantics"],
                    "promptPath": "p.md", "model": "m", "effort": "high", "tier": "executor"}
        if must_read is not None:
            lens_job["mustRead"] = must_read
        jobs = [lens_job,
                {"label": "conflicts", "promptPath": "c.md", "model": "m", "effort": "low", "tier": "fanout"}]
        pins = {"pr1-sa-design-semantics": "m/high/general-purpose tier:executor", "conflicts": "m/low tier:fanout"}
        text = json.dumps(deliverable)
        digest = ("digest\ncouldNotSatisfy: none\nFULL: %s/pr1-sa-design-semantics.md" % spill) if spilled else text
        journal = {"runId": name, "workflowName": "dispatch", "args": json.dumps({"jobs": jobs, "spillDir": spill}),
                   "logs": ["PINS " + json.dumps(pins)],
                   "result": {"spillDir": spill, "digests": {"pr1-sa-design-semantics": digest, "conflicts": "none"}},
                   "workflowProgress": [{"type": "workflow_agent", "agentId": "a1", "label": "pr1-sa-design-semantics",
                                         "model": "claude-x", "state": "completed"}]}
        (session / "workflows" / (name + ".json")).write_text(json.dumps(journal), encoding="utf-8")
        sub = session / "subagents" / "workflows" / name
        sub.mkdir(parents=True, exist_ok=True)
        events = [{"type": "started", "agentId": "a1", "label": "pr1-sa-design-semantics"},
                  {"type": "result", "agentId": "a1", "result": digest},
                  {"type": "started", "agentId": "a2", "label": "conflicts"},
                  {"type": "result", "agentId": "a2", "result": "none"}]
        (sub / "journal.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        if spilled:
            path = self.repo / spill / "pr1-sa-design-semantics.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("```json\n" + text + "\n```\n", encoding="utf-8")

    DISPATCH_FINDING = {"agent": "sa-design-semantics", "action": "FIX", "category": "bug", "file": "src/a.cs:1",
                        "description": "d", "rationale": "r", "evidence": []}

    def test_a_dispatch_run_enters_the_ledger_through_its_journal_one_seat_per_lens_job(self):
        self._dispatch_run("wf_dispatch", {"findings": [self.DISPATCH_FINDING], "checked": {
            "toolsUsed": ["Read:src/a.cs"], "basis": "read every changed file", "stoppedAt": "exhausted-leads"}})
        result = self.record("--run", "wf_dispatch", "--files", "src/a.cs", stage="pre-merge", subject="pr:1")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        rows = {r["mandate"]: r for r in self.rows()}
        self.assertTrue({"cq.C", "cq.D"} <= set(rows), sorted(rows))
        self.assertEqual({r["seat"] for r in rows.values()}, {"sa-design-semantics"})
        self.assertEqual({r["outcome"] for r in rows.values()}, {"findings"})
        self.assertEqual({(r["tier"], r["effort"]) for r in rows.values()}, {("executor", "high")})
        self.assertTrue(all(r["id"].startswith("wf_dispatch:") for r in rows.values()))

    def test_a_dispatch_job_deliverable_held_inline_in_the_journal_records_the_same(self):
        self._dispatch_run("wf_inline", {"findings": [], "checked": {
            "toolsUsed": ["Read:src/a.cs"], "basis": "read every changed file", "stoppedAt": "exhausted-leads"}},
            spilled=False)
        result = self.record("--run", "wf_inline", "--files", "src/a.cs")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual({(r["mandate"], r["outcome"], tuple(r["files"])) for r in self.rows()
                          if r["mandate"] == "cq.C"}, {("cq.C", "clean", ("src/a.cs",))})

    def test_a_dispatch_run_keeps_its_seats_own_targets_beside_a_transcript(self):
        self._dispatch_run("wf_dtrace", {"findings": [], "checked": {
            "toolsUsed": ["Read:src/a.cs"], "basis": "read every changed file", "stoppedAt": "exhausted-leads"}},
            spilled=False)
        sub = self.root / "sessions" / "sess1" / "subagents" / "workflows" / "wf_dtrace"
        (sub / "agent-a1.jsonl").write_text(json.dumps({"type": "assistant", "agentId": "a1", "message": {
            "role": "assistant", "content": [{"type": "text", "text": "no calls"}]}}) + "\n", encoding="utf-8")
        result = self.record("--run", "wf_dtrace", "--files", "src/a.cs")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual({(r["outcome"], tuple(r["files"])) for r in self.rows() if r["mandate"] == "cq.C"},
                         {("clean", ("src/a.cs",))})

    def test_a_dispatch_seat_whose_own_entries_leave_a_must_read_entry_unread_records_no_mandate_covering(self):
        # No transcript: the seat's own entries credit reads but prove nothing, so an uncovered entry leaves the
        # seat unproven (partial) and every mandate non-covering; observed reads that leave an entry unread fail it.
        self._write("src/b.cs", "b\nb\nb\n")
        self._commit("C")
        read_a = {"toolsUsed": ["Read:src/a.cs"], "basis": "read a.cs", "stoppedAt": "exhausted-leads"}
        read_part = {"toolsUsed": ["Read:src/a.cs", "Read:src/b.cs:1-2"], "basis": "read a.cs and part of b.cs",
                     "stoppedAt": "exhausted-leads"}
        for name, gaps, checked, outcomes in (
                ("wf_unread", [], read_a, {"not-reached"}),
                ("wf_part", [], read_part, {"not-reached"}),
                ("wf_outside", [{"item": "src/b.cs", "reason": "outside-lens"}], read_a, {"clean"})):
            with self.subTest(name):
                self.reset_ledger()
                self._dispatch_run(name, {"findings": [], "gaps": gaps, "checked": checked},
                                   must_read=[{"path": "src/a.cs", "lines": 1}, {"path": "src/b.cs", "lines": 3}])
                result = self.record("--run", name, "--files", "src/a.cs", "src/b.cs")
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual({r["outcome"] for r in self.rows()}, outcomes)

    def _transcript(self, name, reads):
        """Seat agent a1's transcript for run `name`: one successful Read per `(file_path, offset, limit)`."""
        lines = []
        for n, (path, offset, limit) in enumerate(reads):
            given = {"file_path": path, "offset": offset, "limit": limit}
            lines.append({"type": "assistant", "agentId": "a1", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_%d" % n, "name": "Read", "input": given}]}})
            lines.append({"type": "user", "agentId": "a1", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_%d" % n, "content": "ok", "is_error": False}]}})
        sub = self.root / "sessions" / "sess1" / "subagents" / "workflows" / name
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "agent-a1.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")

    MUST_READ = [{"path": "src/a.cs", "lines": 1}, {"path": "src/b.cs", "lines": 3}]
    CLAIMED = ["Read:src/a.cs", "Read:src/b.cs:1-3"]

    def test_a_dispatch_seat_whose_transcript_never_read_its_claimed_range_records_failed(self):
        self._write("src/b.cs", "b\nb\nb\n")
        self._commit("C")
        checked = {"toolsUsed": self.CLAIMED, "basis": "read a.cs and b.cs", "stoppedAt": "exhausted-leads"}
        for name, reads, outcomes, evidence in (
                ("wf_dmr_short", [("src/a.cs", 1, 40), ("src/b.cs", 1, 2)], {"failed"}, {"observed"}),
                ("wf_dmr_whole", [("src/a.cs", 1, 40), ("src/b.cs", 1, 3)], {"clean"}, {"observed"}),
                ("wf_dmr_none", None, {"clean"}, {"self-reported"})):
            with self.subTest(name):
                self.reset_ledger()
                self._dispatch_run(name, {"findings": [], "gaps": [], "checked": checked}, must_read=self.MUST_READ)
                if reads is not None:
                    self._transcript(name, reads)
                result = self.record("--run", name, "--files", "src/a.cs", "src/b.cs")
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual({r["outcome"] for r in self.rows()}, outcomes, self.rows())

    DIFF = ".claude/scratch/pr1/d.diff"
    DIFF_TEXT = ("diff --git a/src/a.cs b/src/a.cs\n--- a/src/a.cs\n+++ b/src/a.cs\n@@ -1 +1 @@\n-x\n+a\n"
                 "diff --git a/src/b.cs b/src/b.cs\n--- /dev/null\n+++ b/src/b.cs\n@@ -0,0 +1,3 @@\n+b\n+b\n+b\n")

    def _diff_cases(self):
        """(name, last line read, gaps, expected cq.C outcome -> files): the whole diff, then lines 1-6 (src/a.cs's
        section) with a capability gap naming the diff so the seat stays partial."""
        self._write("src/b.cs", "b\nb\nb\n")
        self._write(self.DIFF, self.DIFF_TEXT)
        self._commit("C")
        gap = [{"item": self.DIFF, "reason": "capability"}]
        return (("whole", 13, [], {"clean": ("src/a.cs", "src/b.cs")}),
                ("part", 6, gap, {"clean": ("src/a.cs",)}))

    def test_a_dispatch_seat_that_read_a_must_read_diff_engages_the_files_its_read_lines_cover(self):
        for name, last, gaps, expected in self._diff_cases():
            with self.subTest(name):
                self.reset_ledger()
                checked = {"toolsUsed": ["Read:%s:1-%d" % (self.DIFF, last)], "basis": "read the diff",
                           "stoppedAt": "exhausted-leads", "mandates": {"sa-design-semantics": "clean"}}
                self._dispatch_run("wf_ddiff_" + name, {"findings": [], "gaps": gaps, "checked": checked},
                                   must_read=[{"path": self.DIFF, "lines": 13}])
                self._transcript("wf_ddiff_" + name, [(self.DIFF, 1, last)])
                result = self.record("--run", "wf_ddiff_" + name, "--files", "src/a.cs", "src/b.cs")
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                cq_c = {r["outcome"]: tuple(r["files"]) for r in self.rows() if r["mandate"] == "cq.C"}
                self.assertEqual(cq_c, expected)

    def test_a_dispatch_job_whose_spill_is_missing_records_its_seat_as_not_reached(self):
        self._dispatch_run("wf_lost", {"findings": [], "checked": {}})
        (self.repo / ".claude/scratch/pr1/spill/pr1-sa-design-semantics.md").unlink()
        result = self.record("--run", "wf_lost", "--files", "src/a.cs")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertTrue(self.rows())
        self.assertEqual({r["outcome"] for r in self.rows()}, {"not-reached"})

    def test_sidecar_result_maps_coverage_status_and_uncovered_mandates(self):
        prepared = {"counts": {}, "sources": [{"id": "F1", "seat": "sa-seat", "index": 0,
                                               "finding": {"agent": "cq.D"}}],
                    "coverage": [{"label": "sa-seat", "mandates": ["cq.C", "cq.D", "parity"],
                                  "uncoveredMandates": ["parity"], "status": "completed",
                                  "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads"}}]}
        path = self.save(prepared, "prepared.json")
        roster = self.roster(self.seat("sa-seat", ("cq.C", "cq.D", "parity")))
        result = self.record("--sidecar-result", str(path), "--files", "src/a.cs", "--roster", str(roster))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        outcomes = {r["mandate"]: r["outcome"] for r in self.rows()}
        self.assertEqual(outcomes, {"cq.C": "clean", "cq.D": "findings", "parity": "not-reached"})

    def test_an_inline_source_takes_an_outcome_and_a_mandate(self):
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean", "--files", "src/a.cs")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = self.rows()[-1]
        self.assertEqual((row["reviewer"], row["mandate"], row["outcome"]),
                         ("inline:worklog-status", "cq.C", "clean"))
        self.assertEqual(self.record("--inline", "session_audit", "--outcome", "clean", "--mandate", "parity",
                                     "--files", "src/a.cs").returncode, 0)
        row = self.rows()[-1]
        self.assertEqual((row["reviewer"], row["mandate"]), ("inline:session_audit", "parity"))
        self.assertEqual(self.pairs(self.uncovered(mandates="parity")), [])
        self.assertEqual(self.record("--inline", "x", "--mandate", "cq.C").returncode, 2, "an outcome is required")
        self.assertEqual(self.record("--inline", "session_audit", "--outcome", "clean").returncode, 2,
                         "an inline row names its mandate")

    def test_an_unreadable_ledger_exits_2_naming_the_path_and_records_nothing(self):
        self.ledger.mkdir(parents=True)
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean", "--files", "src/a.cs")
        self.assertEqual(result.returncode, 2)
        self.assertIn(str(self.ledger), result.stderr.decode())

    def test_bad_stage_and_subject_exit_2(self):
        bad_stage = self.run_tool("record", "--stage", "nope", "--subject", "session:s", "--inline", "x", "--mandate", "cq.C",
                                  "--outcome", "clean")
        self.assertEqual(bad_stage.returncode, 2)
        bad_subject = self.run_tool("record", "--stage", "candidate", "--subject", "nowhere", "--inline", "x", "--mandate", "cq.C",
                                    "--outcome", "clean")
        self.assertEqual(bad_subject.returncode, 2)

    def test_author_model_defaults_to_the_session_transcript_model(self):
        project = self.root / "config" / "projects" / "proj"
        project.mkdir(parents=True)
        lines = [json.dumps({"type": "assistant", "message": {"model": "model-old"}}),
                 json.dumps({"type": "user", "message": {"content": "hi"}}),
                 json.dumps({"type": "assistant", "message": {"model": "model-new"}})]
        (project / "sess-42.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                             extra_env={"CLAUDE_CODE_SESSION_ID": "sess-42"})
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = self.rows()[-1]
        self.assertEqual((row["authorModel"], row["session"]), ("model-new", "sess-42"))

    def test_author_model_reads_a_config_dir_named_with_a_tilde(self):
        home = self.root / "home"
        project = home / "cfg" / "projects" / "proj"
        project.mkdir(parents=True)
        (project / "sess-7.jsonl").write_text(
            json.dumps({"type": "assistant", "message": {"model": "model-t"}}) + "\n", encoding="utf-8")
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean",
                             extra_env={"CLAUDE_CODE_SESSION_ID": "sess-7", "CLAUDE_CONFIG_DIR": "~/cfg",
                                        "HOME": str(home), "USERPROFILE": str(home)})
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self.rows()[-1]["authorModel"], "model-t")

    def _sidecar(self, coverage, sources=(), attrs=None):
        path = self.save({"counts": {}, "sources": list(sources), "coverage": [coverage]}, "prepared.json")
        roster = self.roster(self.seat(coverage["label"], ("cq.C", "cq.D")))
        result = self.run_tool("record", "--stage", "candidate", "--subject", "session:s1", "--sidecar-result", str(path), "--files", "src/a.cs", "--roster", str(roster),
                               attrs=attrs)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return {r["mandate"]: r["outcome"] for r in self.rows()}

    def test_a_lens_keyed_sidecar_result_writes_catalog_keyed_rows(self):
        lens = {"_seat_mandates": lambda key: ["cq.C", "cq.D"] if key == "sa-lens" else None}
        coverage = {"label": "sa-seat", "mandates": ["sa-lens"], "uncoveredMandates": [], "status": "completed",
                    "valid": 0, "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads"}}
        self.assertEqual(self._sidecar(coverage, attrs=lens), {"cq.C": "clean", "cq.D": "clean"})

    def test_a_sidecar_seat_typed_mandate_map_sets_each_token(self):
        coverage = {"label": "sa-seat", "mandates": ["cq.C", "cq.D"], "uncoveredMandates": [], "status": "completed",
                    "valid": 0, "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads",
                                            "mandates": {"cq.C": "not-reached", "cq.D": "findings"}}}
        self.assertEqual(self._sidecar(coverage), {"cq.C": "not-reached", "cq.D": "findings"})

    def test_a_partial_sidecar_seat_bounds_its_map_tokens_as_the_engine_does(self):
        coverage = {"label": "sa-seat", "mandates": ["cq.C", "cq.D"], "uncoveredMandates": [], "status": "partial",
                    "valid": 1, "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads",
                                            "mandates": {"cq.C": "clean", "cq.D": "findings"}}}
        self.assertEqual(self._sidecar(coverage), {"cq.C": "incomplete", "cq.D": "incomplete"})

    def test_a_wrong_typed_catalog_reads_as_adaptation_reads_it(self):
        adaptation = self.claude / "skills" / "project_subsystems" / "adaptation.json"
        adaptation.write_text(json.dumps({"review_mandates": ["cq.C"], "review_scope": REVIEW_SCOPE}),
                              encoding="utf-8")
        result = self.run_tool("keys")
        self.assertEqual((result.returncode, result.stdout.decode().strip()), (0, ""), result.stderr.decode())
        self.assertIn("review_mandates", result.stderr.decode())

    def test_unreadable_author_model_is_unknown_and_says_so(self):
        result = self.record("--inline", "worklog-status", "--mandate", "cq.C", "--outcome", "clean")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self.rows()[-1]["authorModel"], "unknown")
        self.assertIn("unknown", result.stderr.decode())

    def test_rows_filters_and_json(self):
        self.plant_rows(self.row("cq.C", subject="pr:5", task="t9", model="mX"),
                        self.row("cq.D", subject="session:s", task="t1", model="mY"))
        by_subject = self.run_tool("rows", "--subject", "pr:5", "--json")
        self.assertEqual([r["mandate"] for r in json.loads(by_subject.stdout)], ["cq.C"])
        by_task = self.run_tool("rows", "--task", "t1", "--json")
        self.assertEqual([r["mandate"] for r in json.loads(by_task.stdout)], ["cq.D"])
        by_model = self.run_tool("rows", "--model", "mY")
        self.assertEqual(by_model.returncode, 0)
        self.assertIn("cq.D", by_model.stdout.decode())
        self.assertNotIn("cq.C", by_model.stdout.decode())
        missing = self.run_tool("rows", "--subject", "pr:404")
        self.assertEqual((missing.returncode, missing.stdout.decode().strip()), (0, ""))

    def test_rows_with_no_ledger_prints_nothing_and_says_why(self):
        result = self.run_tool("rows", "--task", "t1")
        self.assertEqual((result.returncode, result.stdout.decode().strip()), (0, ""))
        self.assertIn("ledger", result.stderr.decode())


class SubmoduleReviewTests(BuiltOnce, RecordBase):
    """A review rooted at a superproject records and covers files under its submodules like parent files."""
    live_reads = True

    GIT = ["git", "-c", "protocol.file.allow=always", "-c", "user.name=t", "-c", "user.email=t@t"]

    def sh(self, cwd, *args):
        done = subprocess.run(self.GIT + list(args), cwd=cwd, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def build(self):
        lib = self.root / "lib_origin"
        subprocess.run(["git", "init", "-q", "-b", "main", str(lib)], check=True)
        (lib / "core").mkdir()
        (lib / "core" / "g.cs").write_text("one\n", encoding="utf-8")
        self.sh(lib, "add", "-A")
        self.sh(lib, "commit", "-q", "-m", "L1")
        (lib / "core" / "g.cs").write_text("one\ntwo\n", encoding="utf-8")
        self.sh(lib, "commit", "-q", "-am", "L2")
        self.sh(self.repo, "submodule", "add", "-q", str(lib), "lib")
        self.sh(self.repo, "add", "-A")
        self.sh(self.repo, "commit", "-q", "-m", "S")
        self.sub = self.repo / "lib"
        self.tip = self.sh(self.repo, "rev-parse", "HEAD")
        self.sub_blob = self.sh(self.sub, "rev-parse", "HEAD:core/g.cs")
        return self.facts_of(self.sh(self.sub, "diff", "HEAD~1", "HEAD"))

    def facts_of(self, lib_diff):
        self.diffs = {"lib": self.save_text("lib.diff", lib_diff),
                      "app": self.save_text(
                          "app.diff", "diff --git a/src/a.cs b/src/a.cs\n--- a/src/a.cs\n+++ b/src/a.cs\n@@ -1 +1 @@\n-x\n+one\n")}
        return {"tip": self.tip, "sub_blob": self.sub_blob, "lib_diff": lib_diff}

    def restore(self, facts):
        self.sub = self.repo / "lib"
        self.tip, self.sub_blob = facts["tip"], facts["sub_blob"]
        self.facts_of(facts["lib_diff"])

    def save_text(self, name, text):
        path = self.root / name
        path.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
        return path

    def blobs(self):
        return self.save({"src/a.cs": self.blob("src/a.cs"), "lib/core/g.cs": self.sub_blob}, "blobs.json")

    def record_review(self, *extra):
        spans = [{"path": str(path), "lines": len(path.read_text(encoding="utf-8").splitlines()),
                  "read": [[1, len(path.read_text(encoding="utf-8").splitlines())]]} for path in self.diffs.values()]
        coverage = {"label": "sa-seat", "mandates": ["cq.C"], "uncoveredMandates": [], "status": "completed",
                    "valid": 0, "gaps": [], "mustReadEvidence": "observed", "mustReadSpans": spans,
                    "checked": {"toolsUsed": ["Read"], "stoppedAt": "exhausted-leads"}}
        prepared = self.save({"counts": {}, "sources": [], "coverage": [coverage]}, "prepared.json")
        roster = self.roster(self.seat("sa-seat", ("cq.C",)))
        return self.record("--sidecar-result", str(prepared), "--roster", str(roster), "--head", self.tip,
                           "--files", "src/a.cs", "lib/core/g.cs", *extra)

    def test_a_review_of_a_submodule_diff_records_a_covering_row_for_the_submodule_file(self):
        done = self.record_review("--blobs", str(self.blobs()))
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        covered = {path: row["outcome"] for row in self.rows() for path in row["files"]}
        self.assertEqual(covered, {"src/a.cs": "clean", "lib/core/g.cs": "clean"})

    def test_a_covered_submodule_file_is_not_uncovered(self):
        self.assertEqual(self.record_review("--blobs", str(self.blobs())).returncode, 0)
        self.assertEqual(self.pairs(self.uncovered(("src/a.cs", "lib/core/g.cs"))), [])

    def test_a_blob_only_the_submodule_holds_is_trusted_as_a_parent_blob_is(self):
        (self.sub / "core" / "g.cs").write_text("folded after the review\n", encoding="utf-8")
        done = self.record_review("--blobs", str(self.blobs()))
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        self.assertIn("lib/core/g.cs", {path for row in self.rows() for path in row["files"]})

    def test_no_blob_map_hashes_a_submodule_file_at_the_snapshot(self):
        done = self.record_review()
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        self.assertEqual({path: blob for row in self.rows() for path, blob in row["files"].items()}["lib/core/g.cs"],
                         self.sub_blob)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _case_pool import run_sharded
    sys.exit(run_sharded(__file__))
