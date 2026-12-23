"""B3: materialize the trigger's immutable input packet in a planted repository."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import lens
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
        row = ledger_row("harness-quality", **fields)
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

    def test_an_outgoing_commit_from_before_the_session_brings_its_change(self):
        self._write(DOCTRINE, "changed before the session\n")
        self._commit("prior session")
        self._write("other.txt", "x\n")
        began = self._commit("this session's base")
        data, _ = self.freeze("--widen", "--session-base", began)
        diff = next(a for a in data["artifacts"] if a["kind"] == "subject-diff" and a["file"] == DOCTRINE)
        self.assertIn("+changed before the session", self.read_input(diff["artifact"]))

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

    def test_transient_path_keeps_both_commits_and_hands_over_no_text_that_never_ships(self):
        self._write(DOCTRINE, "temporary\n")
        created = self._commit("create")
        deleted = self.delete_doctrine()
        data, _ = self.freeze("--widen")
        self.assertEqual([c["sha"] for c in data["commits"]], [created, deleted])
        self.assertIn(DOCTRINE, data["files"])
        self.assertNotIn("temporary", "\n".join(self.read_input(p) for p in data["mustRead"]))

    def test_a_row_at_the_frozen_head_holds_the_frozen_tombstone(self):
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
            "--blobs", str(self.repo / data["blobs"]))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        row = json.loads(self.ledger.read_text().splitlines()[-1])
        self.assertEqual(row["files"][DOCTRINE], "deleted:" + frozen)
        self.assertNotEqual(later, frozen)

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
        actual_store = inputs._git_objects.store_paths
        changed = False

        def store_with_drift(root, paths, **kwargs):
            nonlocal changed
            answer = actual_store(root, paths, **kwargs)
            if not changed:
                changed = True
                (self.repo / DOCTRINE).write_text("changed during freeze\n", encoding="utf-8")
            return answer

        with patch.dict(os.environ, self.env()), patch.object(
                inputs._git_objects, "store_paths", side_effect=store_with_drift):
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
        self.assertEqual(data["uncoveredText"], [])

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
        self.assertEqual(kinds, {"doctrine", "subject-diff", "source"})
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
