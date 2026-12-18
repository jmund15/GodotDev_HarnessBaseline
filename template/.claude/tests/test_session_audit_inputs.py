"""B3: materialize the trigger's immutable input packet in a planted repository."""
import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import lens
import restate_scan
import session_audit_inputs as inputs

import _hook_call
import test_review_ledger as fixtures
from _ledger_rows import ledger_row

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule
TOOL = Path(__file__).resolve().parents[1] / "tools/session_audit_inputs.py"
DOCTRINE = ".claude/rules/example.md"
RULE = "Read premises.\n"
# The seat's tier is the registry's own: a consumer's session-audit registry may hold it at another tier.
SEAT_TIER = lens.seat_tier("sa-harness-quality")
ROSTER = [{"key": "sa-harness-quality", "mandates": ["harness-quality"], "tier": SEAT_TIER, "effort": "none"}]


needs_harness_seat = unittest.skipIf(SEAT_TIER is None, "the session_audit registry (coding layer) is not installed")


class DoctrineFixture(fixtures.LedgerFixture):
    def _plant_claude(self):
        super()._plant_claude()
        path = self.claude / "skills/project_subsystems/adaptation.json"
        data = json.loads(path.read_text())
        data["review_mandates"]["harness-quality"] = {
            "home": "commands/agents/session_audit_agents.md#sa-harness-quality", "interaction": False}
        path.write_text(json.dumps(data), encoding="utf-8")
        path = self.claude / "commands/agents/session_audit_agents.md"
        path.write_text(path.read_text() + "\n### sa-harness-quality\n\n" + RULE, encoding="utf-8")

    def _commit(self, message):
        return super()._commit(message + "\n\nTriage: reach=shared reversibility=clean design=settled grounding=verified "
                                         "oracle=new-test size=milestones kind=decision")

    def audit(self, paths=(DOCTRINE,), **over):
        fields = dict(head=self.head(), files=over.get("files", {p: self.blob(p) for p in paths
                                                                 if (self.repo / p).is_file()}),
                      tier=SEAT_TIER, effort="high", seat="sa-harness-quality")
        fields.update(over)
        # Independent hash of the fixture's complete section, not the production rule_hash function.
        text = "### sa-harness-quality\n\n" + RULE.rstrip("\n")
        row = ledger_row("harness-quality", "sha256:" + hashlib.sha256(text.encode()).hexdigest(), **fields)
        previous = [json.loads(line) for line in self.ledger.read_text().splitlines()] if self.ledger.is_file() else []
        self.plant_rows(*previous, row)

    def delete_doctrine(self):
        self.r.files.pop(DOCTRINE)
        (self.repo / DOCTRINE).unlink()
        return self._commit("delete doctrine only")

    def deletion_base(self):
        self._write(DOCTRINE, "existing doctrine\n")
        self.base_sha = self._commit("existing doctrine")
        self.r.set_upstream(self.base_sha)
        return self.base_sha

    def cli(self, *argv, drop_env=()):
        """`session_audit_inputs.main` in process on `argv`, as the completed-process stand-in with its exit code and
        text streams. Only `freeze_nested(from_subdir=True)` spawns the CLI: its default root is a read of the
        process's working directory."""
        env = {**os.environ, **self.env()}
        for name in drop_env:
            env.pop(name, None)
        return _hook_call.run_main(inputs, argv, env=env)


class TriggerInputsTests(DoctrineFixture):
    def freeze(self, *args):
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        out = self.repo / ".claude/scratch/audit/inputs.json"
        result = self.cli("--root", str(self.repo), "--base-ref", self.base_sha,
                          "--session-base", self.base_sha, "--roster", str(roster), "--out", str(out), *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        # A repeat freeze writes the first free `_rN` folder, so the packet is the one the tool printed.
        return json.loads(result.stdout.strip().splitlines()[-1]), out

    def read_input(self, path):
        return (self.repo / path).read_text(encoding="utf-8")

    def test_doctrine_commits_uses_shared_enumeration_without_mutating_it(self):
        commits = [
            {"sha": "first", "subject": "mixed", "files": ["src/a.cs", DOCTRINE]},
            {"sha": "second", "subject": "memory", "files": [".claude/auto-memory/note.md"]},
            {"sha": "third", "subject": "empty merge", "files": []},
            {"sha": "fourth", "subject": "deleted", "files": [DOCTRINE]},
        ]
        original = json.loads(json.dumps(commits))
        with patch.object(inputs.review_snapshot, "range_commits", return_value=commits) as enumerate_range:
            actual = inputs.doctrine_commits(self.repo, self.base_sha, self.head())
            enumerate_range.assert_called_once_with(self.repo, self.base_sha, self.head())
        self.assertEqual(actual, [
            {"sha": "first", "subject": "mixed", "files": [DOCTRINE]},
            {"sha": "fourth", "subject": "deleted", "files": [DOCTRINE]},
        ])
        self.assertEqual(commits, original)

    def test_explicit_base_ref_freezes_a_pushed_range(self):
        self._write(DOCTRINE, "A\n")
        pushed = self._commit("pushed doctrine")
        git = ["git", "-C", str(self.repo)]
        branch = subprocess.check_output(git + ["rev-parse", "--abbrev-ref", "HEAD"], text=True).strip()
        subprocess.run(git + ["branch", "-q", "up", pushed], check=True)
        subprocess.run(git + ["config", "branch.%s.remote" % branch, "."], check=True)
        subprocess.run(git + ["config", "branch.%s.merge" % branch, "refs/heads/up"], check=True)
        data, _ = self.freeze("--widen")
        self.assertEqual([c["sha"] for c in data["commits"]], [pushed])

    def test_a_subject_with_no_change_anywhere_refuses_to_freeze(self):
        # Every named file is unchanged between the session base, HEAD and the working tree: a seat over
        # this freeze would read empty diffs and its coverage could never hold (run r8 of a live session).
        self._write(DOCTRINE, "A\n")
        self.base_sha = self._commit("landed doctrine")
        self.r.set_upstream(self.base_sha)
        # The fixture commits without an index; track the file so it reads as committed, not as a new file.
        subprocess.run(["git", "-C", str(self.repo), "add", "--", DOCTRINE], check=True)
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        out = self.repo / ".claude/scratch/audit/inputs.json"
        result = self.cli("--root", str(self.repo), "--base-ref", self.base_sha,
                          "--session-base", self.base_sha, "--roster", str(roster), "--out", str(out),
                          "--files", DOCTRINE)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("no change", result.stderr)
        self.assertIn(DOCTRINE, result.stderr)
        self.assertFalse(out.exists())

    def test_existing_run_folder_takes_the_next_free_path(self):
        # A second freeze into the same run path keeps the first packet and writes the next `_r2` folder,
        # instead of refusing the call whose only problem is a folder the first freeze left behind.
        self._write(DOCTRINE, "A\n")
        self._commit("landed doctrine")
        subprocess.run(["git", "-C", str(self.repo), "add", "--", DOCTRINE], check=True)
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        run = self.repo / ".claude/scratch/audit"
        command = ["--root", str(self.repo), "--base-ref", self.base_sha,
                   "--session-base", self.base_sha, "--roster", str(roster),
                   "--out", str(run / "inputs.json"), "--files", DOCTRINE]
        first = self.cli(*command)
        self.assertEqual(first.returncode, 0, first.stderr)
        before = (run / "inputs.json").read_text(encoding="utf-8")
        second = self.cli(*command)
        self.assertEqual(second.returncode, 0, second.stderr)
        packet = json.loads(second.stdout)
        self.assertTrue(packet["doctrineCommits"].startswith(".claude/scratch/audit_r2/"),
                        packet["doctrineCommits"])
        self.assertEqual(packet["sessionBase"], self.base_sha)
        self.assertEqual((run / "inputs.json").read_text(encoding="utf-8"), before,
                         "the first run's packet is rewritten")
        self.assertTrue((self.repo / packet["doctrineCommits"]).is_file())

    def test_without_base_ref_the_range_is_upstream_to_head(self):
        self._write(DOCTRINE, "A\n")
        pushed = self._commit("pushed doctrine")
        git = ["git", "-C", str(self.repo)]
        branch = subprocess.check_output(git + ["rev-parse", "--abbrev-ref", "HEAD"], text=True).strip()
        subprocess.run(git + ["branch", "-q", "up", pushed], check=True)
        subprocess.run(git + ["config", "branch.%s.remote" % branch, "."], check=True)
        subprocess.run(git + ["config", "branch.%s.merge" % branch, "refs/heads/up"], check=True)
        self._write(DOCTRINE, "B\n")
        unpushed = self._commit("unpushed doctrine")
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        out = self.repo / ".claude/scratch/audit/inputs.json"
        result = self.cli("--root", str(self.repo), "--session-base", self.base_sha,
                          "--roster", str(roster), "--out", str(out), "--widen")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(out.read_text())
        self.assertEqual([c["sha"] for c in data["commits"]], [unpushed])

    def test_named_files_freeze_only_the_doctrine_commits_that_touch_them(self):
        # A batch of an audit names its files; a doctrine commit touching none of them belongs to the batch that
        # names its files, so it never rides in this batch's view.
        other = ".claude/rules/other.md"
        self._write(DOCTRINE, "A\n")
        mine = self._commit("touches the named file")
        self._write(other, "B\n")
        theirs = self._commit("touches another batch's file")
        data, _ = self.freeze("--files", DOCTRINE)
        self.assertEqual([c["sha"] for c in data["commits"]], [mine])
        self.assertNotIn(theirs, self.read_input(data["doctrineCommits"]))

    def test_prior_session_and_both_changes_materialize_messages(self):
        self._write(DOCTRINE, "A\n")
        first = self._commit('prior session\n\n```premises\n{"claim":"all items","evidence":[]}\n```')
        self._write(DOCTRINE, "B\n")
        second = self._commit("current session")
        data, _ = self.freeze("--widen")
        self.assertEqual(data["files"], [DOCTRINE])
        self.assertEqual([c["sha"] for c in data["commits"]], [first, second])
        prompt = self.read_input(data["doctrineCommits"])
        for text in (first, second, "prior session", "```premises", '"claim":"all items"'):
            self.assertIn(text, prompt)
        self.assertTrue(data["needsAudit"])

    @needs_harness_seat
    def test_text_covered_doctrine_commits_do_not_seat_audit(self):
        self._write(DOCTRINE, "A\n")
        first = self._commit("A")
        self.audit()
        self._write(DOCTRINE, "B\n")
        second = self._commit("B")
        self._write(DOCTRINE, "A\n")
        third = self._commit("A again")
        data, _ = self.freeze("--widen")
        self.assertEqual(data["uncoveredText"], [])
        self.assertNotIn("uncoveredPremises", data)
        self.assertFalse(data["needsAudit"])

    def test_deletion_and_rename_source_have_must_read_diffs(self):
        self.deletion_base()
        deleted = self.delete_doctrine()
        data, _ = self.freeze("--widen")
        self.assertIn(DOCTRINE, data["files"])
        diffs = "\n".join(self.read_input(p) for p in data["mustRead"])
        self.assertIn("deleted file mode", diffs)
        self.assertIn("-existing doctrine", diffs)
        self.assertIn(deleted, self.read_input(data["doctrineCommits"]))

    def test_rename_out_retains_doctrine_source(self):
        self.deletion_base()
        content = (self.repo / DOCTRINE).read_text()
        self.r.files.pop(DOCTRINE)
        (self.repo / DOCTRINE).unlink()
        self._write("notes/moved.md", content)
        renamed = self._commit("rename out")
        data, _ = self.freeze("--widen")
        self.assertIn(DOCTRINE, data["files"])
        self.assertEqual([c["sha"] for c in data["commits"]], [renamed])
        self.assertIn("deleted file mode", "\n".join(self.read_input(p) for p in data["mustRead"]))

    def test_transient_path_keeps_both_commits_and_deletion_diff(self):
        self._write(DOCTRINE, "temporary\n")
        created = self._commit("create")
        deleted = self.delete_doctrine()
        data, _ = self.freeze("--widen")
        self.assertEqual([c["sha"] for c in data["commits"]], [created, deleted])
        self.assertIn(DOCTRINE, data["files"])
        self.assertIn("-temporary", "\n".join(self.read_input(p) for p in data["mustRead"]))

    def test_record_route_boundary_only_records_frozen_inputs(self):
        self.deletion_base()
        frozen = self.delete_doctrine()
        data, _ = self.freeze("--widen")
        self._write(DOCTRINE, "restored\n")
        self._commit("restore")
        later = self.delete_doctrine()
        result = self.run_tool(
            "record", "--stage", "candidate", "--subject", "session:frozen-trigger",
            "--inline", "audit", "--mandate", "harness-quality", "--outcome", "clean",
            "--files", *data["files"], "--head", data["head"],
            "--blobs", str(self.repo / data["blobs"]),
            "--inputs", str(self.repo / data["inputs"]))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = json.loads(self.ledger.read_text().splitlines()[-1])
        self.assertEqual(row["files"][DOCTRINE], "deleted:" + frozen)
        self.assertNotEqual(later, frozen)

    def test_session_decisions_include_evidence_items(self):
        path = self.repo / ".claude/logs/tasks/test.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"task_id": "test", "session_id": "abcdefgh-full",
            "decisions": [{"id": "D1", "text": "cause", "evidence_items": [{"owner": "yes"}],
                           "evidence_session": "abcdefgh-full"}]}), encoding="utf-8")
        data, _ = self.freeze("--widen", "--session", "abcdefgh-full")
        prompt = self.read_input(next(p for p in data["mustRead"] if p.endswith("decisions.json")))
        for text in ("D1", "cause", "evidence_items", '"owner": "yes"'):
            self.assertIn(text, prompt)
        self.assertTrue(data["needsAudit"])

    SESSION = "abcdefgh-full"

    def plant_decisions(self, *decisions):
        path = self.repo / ".claude/logs/tasks/test.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"task_id": "test", "session_id": self.SESSION, "decisions": list(decisions)}),
                        encoding="utf-8")

    def frozen_decisions(self, data):
        name = next(p for p in data["mustRead"] if p.endswith("decisions.json"))
        return [row["decision"]["id"] for row in json.loads(self.read_input(name))]

    def record_harness_seat(self, data, outcome="clean", *extra):
        result = self.run_tool(
            "record", "--stage", "candidate", "--subject", "session:" + self.SESSION,
            "--inline", "audit", "--mandate", "harness-quality", "--outcome", outcome,
            "--head", data["head"], "--blobs", str(self.repo / data["blobs"]),
            "--inputs", str(self.repo / data["inputs"]), *extra)
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_a_decision_a_harness_seat_judged_is_not_handed_again_unless_it_changed(self):
        one = {"id": "D1", "text": "first cause", "evidence_items": [{"owner": "yes"}]}
        two = {"id": "D2", "text": "second cause", "evidence_items": [{"owner": "yes"}]}
        self.plant_decisions(one, two)
        first, _ = self.freeze("--session", self.SESSION)
        self.assertEqual(self.frozen_decisions(first), ["D1", "D2"])
        self.record_panel_seat(first, self.frozen_spans(first))
        self.plant_decisions(one, dict(two, text="second cause, revised"), {"id": "D3", "text": "new cause"})
        second, _ = self.freeze("--session", self.SESSION)
        self.assertEqual(self.frozen_decisions(second), ["D2", "D3"])
        self.assertEqual(second["decisionsJudged"], 1)

    def test_an_unchanged_judged_decision_alone_owes_no_decision_audit(self):
        self.plant_decisions({"id": "D1", "text": "first cause"})
        first, _ = self.freeze("--session", self.SESSION)
        self.record_panel_seat(first, self.frozen_spans(first))
        second, _ = self.freeze("--session", self.SESSION)
        self.assertEqual(self.frozen_decisions(second), [])
        self.assertFalse(second["needsAudit"])

    def test_a_row_that_did_not_judge_hands_its_decisions_again(self):
        self.plant_decisions({"id": "D1", "text": "first cause"})
        first, _ = self.freeze("--session", self.SESSION)
        self.record_harness_seat(first, "incomplete")
        self.assertEqual(self.frozen_decisions(self.freeze("--session", self.SESSION)[0]), ["D1"])
        self.record_harness_seat(first, "failed")
        self.assertEqual(self.frozen_decisions(self.freeze("--session", self.SESSION)[0]), ["D1"])

    def test_a_seat_of_another_mandate_judges_no_decision(self):
        self.plant_decisions({"id": "D1", "text": "first cause"})
        first, _ = self.freeze("--session", self.SESSION)
        result = self.run_tool(
            "record", "--stage", "candidate", "--subject", "session:" + self.SESSION,
            "--inline", "audit", "--mandate", "cq.C", "--outcome", "clean",
            "--head", first["head"], "--inputs", str(self.repo / first["inputs"]))
        self.assertEqual(self.frozen_decisions(self.freeze("--session", self.SESSION)[0]), ["D1"])

    def test_a_decision_reaches_one_seat_once(self):
        self.plant_decisions({"id": "D1", "text": "a very particular cause"})
        data, _ = self.freeze("--session", self.SESSION)
        packet = "\n".join(self.read_input(p) for p in data["mustRead"])
        self.assertEqual(packet.count("a very particular cause"), 1)

    def test_archived_decisions_are_frozen_and_live_duplicate_wins(self):
        path = self.repo / ".claude/logs/tasks/test.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        archived = {"id": "D1", "kind": "decision", "text": "archived cause", "evidence": []}
        old = {"id": "D2", "kind": "decision", "text": "old cause"}
        live = {"id": "D2", "text": "current cause", "evidence_items": [{"owner": "now"}],
                "evidence_root": str(self.repo), "evidence_session": "abcdefgh-full"}
        path.write_text(json.dumps({"task_id": "test", "session_id": "abcdefgh-full",
                                    "decisions": [live]}), encoding="utf-8")
        path.with_suffix(".archive.jsonl").write_text(
            "\n".join(json.dumps(row) for row in (archived, old)) + "\n", encoding="utf-8")
        data, _ = self.freeze("--session", "abcdefgh-full")
        rows = json.loads(self.read_input(next(p for p in data["mustRead"] if p.endswith("decisions.json"))))
        self.assertEqual([r["decision"] for r in rows],
                         [dict(archived, premise_check="UNCHECKED"), dict(live, premise_check="stored")])
        self.assertTrue(data["needsAudit"])
        self.assertIn("archived cause", "\n".join(self.read_input(p) for p in data["mustRead"]))

    def test_archive_only_decision_admits_seat_from_selected_root(self):
        path = self.repo / ".claude/logs/tasks/test.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"task_id": "test", "session_id": "abcdefgh-full",
                                    "decisions": []}), encoding="utf-8")
        archived = {"id": "D1", "kind": "decision", "text": "closed cause",
                    "evidence_items": [{"owner": "yes"}]}
        path.with_suffix(".archive.jsonl").write_text(json.dumps(archived) + "\n", encoding="utf-8")
        data, _ = self.freeze("--session", "abcdefgh-full")
        self.assertTrue(data["needsAudit"])
        self.assertIn("closed cause", "\n".join(self.read_input(p) for p in data["mustRead"]))

    def test_task_and_plan_are_frozen_without_harness_text(self):
        path = self.repo / ".claude/logs/tasks/game.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        plan = ".claude/plans/game.md"
        self._write(plan, "# Game plan\nKeep the contract.\n")
        record = {"task_id": "game", "session_id": "earlier-session", "rigor": "thorough",
                  "triage": {"kind": "decision"}, "decisions": [],
                  "scope": {"files": [plan]}}
        path.write_text(json.dumps(record), encoding="utf-8")
        data, _ = self.freeze("--task", "game")
        packet = "\n".join(self.read_input(p) for p in data["mustRead"])
        self.assertIn('"rigor": "thorough"', packet)
        self.assertIn("Keep the contract.", packet)
        self.assertEqual(data["files"], [])
        self.assertTrue(data["needsAudit"])
        path.write_text('{}', encoding="utf-8")
        (self.repo / plan).write_text("Changed later.", encoding="utf-8")
        self.assertEqual(packet, "\n".join(self.read_input(p) for p in data["mustRead"]))

    PLAN = ".claude/plans/judged.md"

    def plant_task(self, plan_text="# Plan\nKeep the contract.\n", **over):
        path = self.repo / ".claude/logs/tasks/test.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write(self.PLAN, plan_text)
        record = {"task_id": "test", "session_id": self.SESSION, "rigor": "thorough", "updated": "t1",
                  "decisions": [{"id": "D1", "text": "a very particular cause"}], "scope": {"files": [self.PLAN]}}
        path.write_text(json.dumps(dict(record, **over)), encoding="utf-8")

    def handed(self, data):
        return sorted(a["kind"] for a in data["artifacts"] if a["kind"] in ("task-record", "plan"))

    def test_a_task_record_and_plan_a_seat_judged_are_not_handed_again(self):
        self.plant_task()
        first, _ = self.freeze("--task", "test")
        self.assertEqual(self.handed(first), ["plan", "task-record"])
        self.record_panel_seat(first, self.frozen_spans(first))
        self.plant_task(updated="t2")
        second, _ = self.freeze("--task", "test")
        self.assertEqual(self.handed(second), [])
        self.assertFalse(second["needsAudit"])

    def test_a_changed_plan_is_handed_whole_and_the_record_stays_skipped(self):
        self.plant_task()
        first, _ = self.freeze("--task", "test")
        self.record_panel_seat(first, self.frozen_spans(first))
        self.plant_task("# Plan\nKeep the contract.\nAnd one new seam.\n")
        second, _ = self.freeze("--task", "test")
        self.assertEqual(self.handed(second), ["plan"])
        plan = next(a["artifact"] for a in second["artifacts"] if a["kind"] == "plan")
        self.assertEqual(self.read_input(plan), "# Plan\nKeep the contract.\nAnd one new seam.\n")
        self.assertTrue(second["needsAudit"])

    def test_a_changed_task_record_is_handed_and_the_plan_stays_skipped(self):
        self.plant_task()
        first, _ = self.freeze("--task", "test")
        self.record_panel_seat(first, self.frozen_spans(first))
        self.plant_task(rigor="light")
        second, _ = self.freeze("--task", "test")
        self.assertEqual(self.handed(second), ["task-record"])

    def test_a_row_that_did_not_judge_hands_the_task_record_and_plan_again(self):
        self.plant_task()
        first, _ = self.freeze("--task", "test")
        self.record_harness_seat(first, "incomplete")
        self.assertEqual(self.handed(self.freeze("--task", "test")[0]), ["plan", "task-record"])

    def test_the_task_record_carries_no_decision_the_decisions_file_holds(self):
        self.plant_task()
        data, _ = self.freeze("--task", "test")
        packet = "\n".join(self.read_input(p) for p in data["mustRead"])
        self.assertEqual(packet.count("a very particular cause"), 1)

    def _span_for(self, artifact_rel, end_line=None):
        lines = len((self.repo / artifact_rel).read_text(encoding="utf-8").splitlines())
        read = [] if end_line == 0 else [[1, lines if end_line is None else end_line]]
        return {"path": artifact_rel, "lines": lines, "read": read}

    def frozen_spans(self, data):
        """Whole-file read spans over every frozen input artifact a freeze handed the seat."""
        return [self._span_for(a["artifact"]) for a in data["artifacts"]
                if a["kind"] in ("decisions", "task-record", "plan")]

    def record_panel_seat(self, data, spans, *, files=(), gaps=(), mandate="harness-quality"):
        coverage = {"label": "sa-harness-quality", "mandates": [mandate], "uncoveredMandates": [],
                    "status": "completed", "valid": 0, "gaps": list(gaps),
                    "model": "gpt-5.4", "modelObserved": True, "tier": SEAT_TIER or "deep", "effort": "high",
                    "mustReadEvidence": "observed", "mustReadSpans": spans,
                    "checked": {"toolsUsed": ["Read"], "stoppedAt": "exhausted-leads"}}
        prepared = self.root / "prepared.json"
        prepared.write_text(json.dumps({"counts": {}, "sources": [], "coverage": [coverage]}), encoding="utf-8")
        roster = self.root / "panel_roster.json"
        roster.write_text(json.dumps([{"key": "sa-harness-quality", "mandates": [mandate],
                                       "tier": SEAT_TIER or "deep", "effort": "high"}]), encoding="utf-8")
        cmd = ["record", "--stage", "candidate", "--subject", "session:" + self.SESSION,
               "--sidecar-result", str(prepared), "--roster", str(roster),
               "--author-model", "claude-opus-4-6",
               "--head", data["head"], "--blobs", str(self.repo / data["blobs"]),
               "--inputs", str(self.repo / data["inputs"])]
        if files:
            cmd += ["--files", *files]
        result = self.run_tool(*cmd)
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_an_inline_harness_row_credits_no_frozen_artifact(self):
        """The inline route carries no read spans, so it holds no coverage fact for a decision or an input."""
        self.plant_task()
        first, _ = self.freeze("--task", "test")
        self.record_harness_seat(first)
        row = json.loads(self.ledger.read_text().splitlines()[-1])
        self.assertNotIn("decision_hashes", row)
        self.assertNotIn("input_hashes", row)
        second, _ = self.freeze("--task", "test")
        self.assertEqual(self.frozen_decisions(second), ["D1"])
        self.assertEqual(self.handed(second), ["plan", "task-record"])
        self.assertTrue(second["needsAudit"])

    def test_a_seat_reporting_a_shorter_line_count_than_the_file_holds_is_not_credited(self):
        self.plant_decisions({"id": "D1", "text": "first cause"}, {"id": "D2", "text": "second cause"})
        first, _ = self.freeze("--session", self.SESSION)
        artifact = next(a["artifact"] for a in first["artifacts"] if a["kind"] == "decisions")
        held = len((self.repo / artifact).read_text(encoding="utf-8").splitlines())
        self.assertGreater(held, 1)
        self.record_panel_seat(first, [{"path": artifact, "lines": 1, "read": [[1, 1]]}])
        second, _ = self.freeze("--session", self.SESSION)
        self.assertEqual(self.frozen_decisions(second), ["D1", "D2"])
        self.assertEqual(second["decisionsJudged"], 0)

    def test_panel_input_only_audit_credits_fully_read_frozen_inputs(self):
        self.plant_task("# Plan\nLine two.\nLine three.\n")
        first, _ = self.freeze("--task", "test")
        self.assertEqual(first["files"], [])
        self.assertEqual(self.handed(first), ["plan", "task-record"])
        self.assertEqual(self.frozen_decisions(first), ["D1"])
        spans = [self._span_for(a["artifact"]) for a in first["artifacts"]
                 if a["kind"] in ("decisions", "task-record", "plan")]
        self.record_panel_seat(first, spans)
        second, _ = self.freeze("--task", "test")
        self.assertEqual(self.handed(second), [])
        self.assertEqual(self.frozen_decisions(second), [])
        self.assertFalse(second["needsAudit"])

    @needs_harness_seat
    def test_panel_partial_or_unread_frozen_inputs_are_not_credited_even_when_a_file_is_covered(self):
        self._write(DOCTRINE, "rule\n")
        self._commit("rule")
        self.plant_task("# Plan\nLine two.\nLine three.\n")
        first, _ = self.freeze("--widen", "--task", "test")
        by_kind = {a["kind"]: a["artifact"] for a in first["artifacts"]}
        spans = [
            self._span_for(by_kind["subject-diff"]),
            self._span_for(by_kind["task-record"]),
            self._span_for(by_kind["plan"], end_line=1),        # partial read: 1 of 3 lines
            self._span_for(by_kind["decisions"], end_line=0),   # unread
        ]
        self.record_panel_seat(first, spans, files=first["files"])
        second, _ = self.freeze("--widen", "--task", "test")
        self.assertEqual(second["uncoveredText"], [], "the doctrine file itself was covered")
        self.assertEqual(self.handed(second), ["plan"], "task-record was read whole; partial plan stays unjudged")
        self.assertEqual(self.frozen_decisions(second), ["D1"], "unread decisions stay unjudged")
        self.assertTrue(second["needsAudit"])

    def test_panel_gap_naming_a_frozen_input_withholds_its_receipt(self):
        self.plant_task("# Plan\nLine two.\nLine three.\n")
        first, _ = self.freeze("--task", "test")
        spans = [self._span_for(a["artifact"]) for a in first["artifacts"]
                 if a["kind"] in ("decisions", "task-record", "plan")]
        self.record_panel_seat(first, spans, gaps=["could not finish auditing plan.md"])
        second, _ = self.freeze("--task", "test")
        self.assertEqual(self.handed(second), ["plan"])
        self.assertEqual(self.frozen_decisions(second), [])
        self.assertTrue(second["needsAudit"])

    def test_a_linked_worktree_freezes_the_main_checkouts_task_and_untracked_plan(self):
        plan = ".claude/plans/lane.md"
        (self.repo / plan).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / plan).write_text("# Lane plan\nOnly the main checkout holds me.\n", encoding="utf-8")
        record = self.repo / ".claude/logs/tasks/lane.json"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({"task_id": "lane", "session_id": "s", "decisions": [],
                                      "scope": {"files": [plan]}}), encoding="utf-8")
        lane = self.root / "lane-wt"
        subprocess.run(["git", "worktree", "add", "-q", "--detach", str(lane)], cwd=self.repo,
                       env={**os.environ, **self.env()}, check=True, capture_output=True)
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        out = lane / ".claude/scratch/audit/inputs.json"
        result = self.cli("--root", str(lane), "--base-ref", self.base_sha,
                          "--session-base", self.base_sha, "--roster", str(roster), "--out", str(out),
                          "--task", "lane", drop_env=("HARNESS_TASK_RECORD_DIR",))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(out.read_text())
        self.assertIn("Only the main checkout holds me.",
                      "\n".join((lane / p).read_text(encoding="utf-8") for p in data["mustRead"]))

    def test_explicit_plan_is_frozen_without_task(self):
        self._write("short_plan.md", "# Plan\nChoose composition.\n")
        data, _ = self.freeze("--plan", "short_plan.md")
        self.assertIn("Choose composition.", "\n".join(self.read_input(p) for p in data["mustRead"]))
        self.assertTrue(data["needsAudit"])

    def test_missing_selected_task_refuses_freeze(self):
        with self.assertRaisesRegex(AssertionError, "game"):
            self.freeze("--task", "game")

    def test_peer_dirty_widened_path_reads_only_committed_input(self):
        self._write(DOCTRINE, "committed\n")
        sha = self._commit("committed")
        blob = self.blob(DOCTRINE)
        (self.repo / DOCTRINE).write_text("peer dirty\n", encoding="utf-8")
        data, _ = self.freeze("--widen", "--committed-only", DOCTRINE)
        self.assertEqual(json.loads(self.read_input(data["blobs"]))[DOCTRINE], blob)
        inputs = "\n".join(self.read_input(p) for p in data["mustRead"])
        self.assertNotIn("peer dirty", inputs)
        self.assertIn("committed", inputs)
        self.assertEqual([c["sha"] for c in data["commits"]], [sha])

    def test_packet_carries_the_restate_scan_for_the_subject_files(self):
        self._write(DOCTRINE, "committed\n")
        self._commit("committed")
        data, _ = self.freeze("--widen")
        self.assertIn(data["restateGroups"], data["mustRead"])
        self.assertIsInstance(data["restateScanExit"], int)
        self.assertIn("restate_scan", self.read_input(data["restateGroups"]))

    def test_restate_scan_takes_a_subject_list_longer_than_a_command_line(self):
        self._write(DOCTRINE, "committed\n")
        self._commit("committed")
        files = [DOCTRINE] + [f".claude/commands/subject_list_case_{i:05d}.md" for i in range(1500)]
        self.assertGreater(sum(len(f) + 1 for f in files), 32767)
        code, text = inputs.restate_groups(self.repo, self.base_sha, files)
        self.assertIsInstance(code, int)
        self.assertIn("restate_scan", text)

    def test_restate_scan_asks_for_strong_pairs_only(self):
        seen = []

        def fake_main(argv):
            seen.append(argv)
            print("restate_scan: planted strong scan")
            return 3
        with patch.object(restate_scan, "main", side_effect=fake_main):
            code, text = inputs.restate_groups(self.repo, self.base_sha, [DOCTRINE])
        self.assertEqual((code, text), (3, "restate_scan: planted strong scan\n"))
        self.assertEqual(len(seen), 1)
        self.assertIn("--strong", seen[0], "a single-channel pair is the scan's recall tail, not a second home")

    def test_a_commit_touching_more_files_than_a_command_line_freezes(self):
        names = [f".claude/commands/subject_list_case_{i:05d}.md" for i in range(800)]
        self.assertGreater(sum(len(n) + 1 for n in names), 32767)
        commits = [{"sha": "big", "subject": "wide", "files": names}]
        calls = []

        def fake_git(root, *args):
            calls.append(args)
            if sum(len(a) + 1 for a in args) > 32767:
                raise FileNotFoundError(206, "The filename or extension is too long")
            return "diff for " + " ".join(a for a in args if a.endswith(".md"))
        with patch.object(inputs, "git", side_effect=fake_git):
            text = inputs.commit_diff_text(self.repo, commits[0])
        self.assertIn("subject_list_case_00799.md", text)
        self.assertIn("subject_list_case_00000.md", text)

    def test_peer_dirty_path_stays_out_of_the_restate_scan(self):
        self._write(DOCTRINE, "committed\n")
        self._commit("committed")
        (self.repo / DOCTRINE).write_text("peer dirty\n", encoding="utf-8")
        data, _ = self.freeze("--widen", "--committed-only", DOCTRINE)
        self.assertEqual(data["restateScanExit"], 2)
        self.assertTrue(self.read_input(data["restateGroups"]).strip())

    def test_frozen_dirty_blob_resolves_after_the_file_moves_on(self):
        # The packet's blob ids are recorded later by review_ledger, which accepts only an object git holds or
        # bytes still on disk; a working-tree file edited after the freeze must not strand its frozen id.
        self._write(DOCTRINE, "committed\n")
        self._commit("committed")
        (self.repo / DOCTRINE).write_text("reviewed while uncommitted\n", encoding="utf-8")
        data, _ = self.freeze("--files", DOCTRINE)
        blob = json.loads(self.read_input(data["blobs"]))[DOCTRINE]
        (self.repo / DOCTRINE).write_text("edited after the freeze\n", encoding="utf-8")
        held = subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", blob + "^{blob}"],
                              env={**os.environ, **self.env()}, capture_output=True)
        self.assertEqual(held.returncode, 0, "frozen blob %s is not in the object store" % blob)

    def test_dirty_input_drift_refuses_packet_before_dispatch(self):
        self._write(DOCTRINE, "first\n")
        self._commit("first")
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        out = self.repo / ".claude/scratch/drift/inputs.json"
        actual_hash = inputs.review_snapshot.hash_objects
        changed = False

        def hash_with_drift(root, paths, **kwargs):
            nonlocal changed
            answer = actual_hash(root, paths, **kwargs)
            if not changed:
                changed = True
                (self.repo / DOCTRINE).write_text("changed during freeze\n", encoding="utf-8")
            return answer

        with patch.dict(os.environ, self.env()), patch.object(
                inputs.review_snapshot, "hash_objects", side_effect=hash_with_drift):
            with self.assertRaisesRegex(inputs.ledger.ToolError, "changed while freezing"):
                inputs.freeze(root=str(self.repo), out=str(out), base_ref=self.base_sha,
                              session_base=self.base_sha, widen=True, roster=str(roster))
        self.assertFalse(out.exists())

    @needs_harness_seat
    def test_fully_covered_commit_allows_skip(self):
        self._write(DOCTRINE, "A\n")
        self._commit("A")
        self.audit()
        data, _ = self.freeze("--widen")
        self.assertFalse(data["needsAudit"])
        self.assertNotIn("uncoveredPremises", data)

    def test_no_upstream_uses_base_ref_and_excludes_memory(self):
        self._write(".claude/auto-memory/note.md", "note\n")
        self._commit("memory")
        self._write(DOCTRINE, "rule\n")
        sha = self._commit("rule")
        data, _ = self.freeze("--widen")
        self.assertEqual(data["files"], [DOCTRINE])
        self.assertEqual([c["sha"] for c in data["commits"]], [sha])

    def test_frozen_evidence_is_typed_and_the_mandate_view_drops_full_source(self):
        self._write(DOCTRINE, "first\n")
        self._commit("first")
        self._write(DOCTRINE, "second\n")
        self._commit("second")
        data, _ = self.freeze("--widen")
        kinds = {artifact["kind"] for artifact in data["artifacts"]}
        self.assertTrue({"doctrine", "decisions", "restate", "commit-diff", "subject-diff", "source"} <= kinds, kinds)
        view = data["views"]["harness-quality"]
        diff = next(a for a in data["artifacts"] if a["kind"] == "subject-diff" and a.get("file") == DOCTRINE)
        source = next(a for a in data["artifacts"] if a["kind"] == "source" and a.get("file") == DOCTRINE)
        self.assertIn(diff["artifact"], view["mustRead"])
        self.assertNotIn(source["artifact"], view["mustRead"])
        self.assertEqual(diff["source"], source["artifact"])
        self.assertTrue((self.repo / source["artifact"]).is_file(), "complete frozen evidence stays on disk")
        self.assertEqual(data["mustRead"], view["mustRead"])
        self.assertEqual(data["sizes"]["views"]["harness-quality"]["bytes"],
                         sum(a["bytes"] for a in view["artifacts"]))

    def test_every_admitted_pair_names_an_artifact_in_its_view(self):
        self._write(DOCTRINE, "first\n")
        self._commit("first")
        data, _ = self.freeze("--widen")
        self.assertTrue(data["uncoveredText"])
        for pair in data["uncoveredText"]:
            path, mandate = pair[0], pair[1]
            named = set()
            for artifact in data["views"][mandate]["artifacts"]:
                if artifact.get("file"):
                    named.add(artifact["file"])
                named.update(artifact.get("files") or [])
            self.assertIn(path, named, f"{path} / {mandate} lost its evidence")

    def test_an_unknown_mandate_keeps_full_source(self):
        self.assertFalse(inputs.source_required("harness-quality"))
        self.assertTrue(inputs.source_required("cq.C"))


class NestedRootTests(DoctrineFixture):
    """The harness root is `template/`, one level below the git toplevel: every path the freeze names is
    harness-root-relative (`.claude/...`), so each git form it feeds must resolve from the root, not the toplevel."""

    def freeze_nested(self, from_subdir=False):
        nested = self.repo / "template"
        self.r.write("template/" + DOCTRINE, "A\n")
        sha = self._commit("nested doctrine")
        # The fixture commits as objects and leaves the index empty; a checkout's index holds what HEAD does, and a nested
        # root is the one whose `.claude/` the repo tracks (`_checkout_root.declares_harness`).
        subprocess.run(["git", "-C", str(self.repo), "read-tree", "HEAD"], check=True, capture_output=True)
        (nested / DOCTRINE).write_bytes(b"A\nedited\n")
        roster = self.root / "roster.json"
        roster.write_text(json.dumps(ROSTER), encoding="utf-8")
        out = nested / ".claude/scratch/audit/inputs.json"
        cwd = nested / ".claude/scratch/x"
        cwd.mkdir(parents=True, exist_ok=True)
        # A drifted cwd with no `--root`: the root is the nearest ancestor holding `.claude/`.
        rest = ["--base-ref", self.base_sha, "--session-base", self.base_sha, "--roster", str(roster),
                "--out", str(out), "--files", DOCTRINE]
        if from_subdir:
            result = subprocess.run([sys.executable, str(TOOL), *rest], cwd=cwd, env={**os.environ, **self.env()},
                                    capture_output=True, text=True)
        else:
            result = self.cli("--root", str(nested), *rest)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(out.read_text()), sha, nested

    def test_freeze_hashes_a_worktree_file_under_a_nested_root(self):
        data, sha, nested = self.freeze_nested()
        self.assertEqual(data["files"], [DOCTRINE])
        blob = fixtures.Repo.blob_sha((nested / DOCTRINE).read_bytes())
        self.assertEqual(json.loads((nested / data["blobs"]).read_text(encoding="utf-8"))[DOCTRINE], blob)
        self.assertEqual([c["sha"] for c in data["commits"]], [sha])

    def test_freeze_from_a_subdirectory_takes_the_harness_root_as_its_root(self):
        data, sha, nested = self.freeze_nested(from_subdir=True)
        self.assertEqual(data["files"], [DOCTRINE])


class GitlinkCatFile(unittest.TestCase):
    """A gitlink (a submodule pointer) is a present entry: `git cat-file` prints `<oid> submodule` with no size."""

    def test_a_gitlink_spec_reads_as_a_present_submodule_entry(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": tmp}
            run = lambda *a: subprocess.run(["git", "-C", tmp, *a], check=True, capture_output=True, env=env)
            run("init", "-q")
            run("config", "user.email", "t@t"); run("config", "user.name", "t")
            (root / "f.txt").write_bytes(b"x\n")
            run("add", "f.txt")
            run("update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,sub")
            run("commit", "-q", "-m", "c")
            found = inputs.cat_file(root, ["HEAD:./sub", "HEAD:./f.txt", "HEAD:./absent"])
            self.assertEqual(found[0][1], "submodule")
            self.assertEqual(found[1][1], "blob")
            self.assertIsNone(found[2])
            bodies = inputs.cat_file(root, ["HEAD:./sub", "HEAD:./f.txt"], content=True)
            self.assertEqual(bodies[1][2], b"x\n")

    def test_committed_objects_leave_a_gitlink_unfrozen_like_a_working_tree_directory(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": tmp}
            run = lambda *a: subprocess.run(["git", "-C", tmp, *a], check=True, capture_output=True, env=env)
            run("init", "-q")
            run("config", "user.email", "t@t"); run("config", "user.name", "t")
            (root / "f.txt").write_bytes(b"x\n")
            run("add", "f.txt")
            run("update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,sub")
            run("update-index", "--add", "--cacheinfo", "160000,2222222222222222222222222222222222222222,s\u00fcb")
            run("commit", "-q", "-m", "c")
            found = inputs.committed_objects(root, "HEAD", ["f.txt", "sub", "s\u00fcb"])
            self.assertEqual(sorted(found), ["f.txt"])
            self.assertEqual(found["f.txt"][1], "x\n")


if __name__ == "__main__":
    unittest.main()
