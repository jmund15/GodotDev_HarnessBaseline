#!/usr/bin/env python3
"""`tools/deleted_origins.py` lists deleted and gutted files with their origin commits.

Cases call the tool in process on planted repositories: an empty-body origin, a deleted file of 20 or
more lines not listed again under Gutted, a rename that lists its old path with the full history, an
uncommitted deletion at the working-tree end over named paths, a delete then restore that lists
nothing, a root commit against the empty tree, the default root, and the CLI's 0 and 2 exits. Every case plants
`CLAUDE_PROJECT_DIR` on its repository, so a run under the runner and a direct run read the same root.
"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import deleted_origins  # noqa: E402

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=repo,
                          check=True, capture_output=True, text=True).stdout.strip()


def put(repo, name, n):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"line {i}\n" for i in range(n)), encoding="utf-8")


def commit(repo, message, body=None):
    git(repo, "add", "-A")
    args = ["commit", "-q", "-m", message]
    if body is not None:
        args += ["-m", body]
    git(repo, *args)
    return git(repo, "rev-parse", "HEAD")


class DeletedOrigins(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        self.before = os.getcwd()
        os.chdir(self.repo)
        # The tool's default root is `CLAUDE_PROJECT_DIR`, which the runner points at the live checkout.
        self.env = mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.chdir(self.before)
        self.tmp.cleanup()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = deleted_origins.main(["deleted_origins.py", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_deleted_and_gutted_print_origin_and_small_cuts_and_renames(self):
        put(self.repo, "pins.txt", 12)
        put(self.repo, "big.txt", 40)
        put(self.repo, "moved.txt", 30)
        put(self.repo, "small.txt", 10)
        base = commit(self.repo, "add pins table", "owner asked: keep the pin table")
        (self.repo / "pins.txt").unlink()
        put(self.repo, "big.txt", 5)
        put(self.repo, "small.txt", 1)
        git(self.repo, "mv", "moved.txt", "renamed.txt")
        commit(self.repo, "cut")
        out = deleted_origins.render(base, "HEAD", 0.5)
        deleted, gutted = out.split("## Gutted")
        self.assertIn("pins.txt", deleted)
        self.assertIn("add pins table", deleted)
        self.assertIn("owner asked: keep the pin table", deleted)
        self.assertIn("big.txt", gutted)
        self.assertIn("40 -> 5 lines", gutted)
        self.assertNotIn("small.txt", out)
        # a rename is a removal of its old path, with that path's creation commit as its origin
        self.assertIn("- moved.txt", deleted)
        self.assertIn("add pins table", deleted.split("- moved.txt", 1)[1])
        self.assertNotIn("renamed.txt", out)

    def test_empty_body_origin_prints_without_crash(self):
        put(self.repo, "a.txt", 12)
        commit(self.repo, "add a file")
        base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "a.txt").unlink()
        commit(self.repo, "delete a file")
        out = deleted_origins.render(base, "HEAD", 0.5)
        self.assertIn("- a.txt", out)
        self.assertIn("add a file", out)

    def test_a_deleted_file_of_20_lines_or_more_is_not_listed_again_as_gutted(self):
        put(self.repo, "gone.txt", 30)
        put(self.repo, "kept.txt", 30)
        base = commit(self.repo, "add both")
        (self.repo / "gone.txt").unlink()
        put(self.repo, "kept.txt", 2)
        commit(self.repo, "delete one, gut the other")
        out = deleted_origins.render(base, "HEAD", 0.5)
        deleted, gutted = out.split("## Gutted")
        self.assertIn("- gone.txt", deleted)
        self.assertIn("kept.txt", gutted)
        self.assertNotIn("gone.txt", gutted)

    def test_a_rename_in_range_lists_the_old_path_with_its_full_history(self):
        put(self.repo, "old.txt", 25)
        base = commit(self.repo, "add old", "why it exists")
        git(self.repo, "mv", "old.txt", "new.txt")
        commit(self.repo, "rename old to new")
        (self.repo / "new.txt").unlink()
        commit(self.repo, "delete new")
        out = deleted_origins.render(base, "HEAD", 0.5)
        self.assertIn("- old.txt", out)
        self.assertIn("add old", out)
        self.assertIn("why it exists", out)
        self.assertNotIn("- new.txt", out)

    def test_a_file_renamed_before_its_deletion_keeps_its_full_history(self):
        put(self.repo, "original.txt", 25)
        commit(self.repo, "add original", "its reason")
        git(self.repo, "mv", "original.txt", "later.txt")
        base = commit(self.repo, "rename to later")
        (self.repo / "later.txt").unlink()
        commit(self.repo, "delete later")
        out = deleted_origins.render(base, "HEAD", 0.5)
        self.assertIn("- later.txt", out)
        later = out.split("- later.txt", 1)[1]
        self.assertIn("add original", later)
        self.assertIn("its reason", later)
        self.assertIn("original.txt", later)

    def test_a_delete_then_restore_lists_nothing(self):
        put(self.repo, "keep.txt", 12)
        base = commit(self.repo, "add keep")
        (self.repo / "keep.txt").unlink()
        commit(self.repo, "delete keep")
        put(self.repo, "keep.txt", 12)
        commit(self.repo, "restore keep")
        self.assertEqual(deleted_origins.render(base, "HEAD", 0.5), "nothing removed")

    def test_an_uncommitted_deletion_is_listed_at_the_working_tree_end_over_named_paths(self):
        put(self.repo, "live.txt", 12)
        put(self.repo, "other.txt", 12)
        base = commit(self.repo, "add both")
        (self.repo / "live.txt").unlink()
        (self.repo / "other.txt").unlink()
        code, out, err = self.cli(f"{base}..", "--paths", "live.txt")
        self.assertEqual(code, 0, err)
        self.assertIn("- live.txt", out)
        self.assertIn("add both", out)
        self.assertNotIn("other.txt", out)

    def test_the_default_root_is_claude_project_dir_else_the_working_directory_root(self):
        self.assertEqual(deleted_origins.default_root(), self.repo)
        elsewhere = Path(self.tmp.name) / "elsewhere"
        elsewhere.mkdir()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(elsewhere)}):
            self.assertEqual(deleted_origins.default_root(), elsewhere)
        with mock.patch.dict(os.environ):
            del os.environ["CLAUDE_PROJECT_DIR"]
            self.assertEqual(deleted_origins.default_root().resolve(), self.repo.resolve())

    def test_the_working_tree_end_refuses_missing_named_paths(self):
        put(self.repo, "live.txt", 12)
        base = commit(self.repo, "add")
        code, out, err = self.cli(f"{base}..")
        self.assertEqual(code, 2)
        self.assertIn("accepts:", err)
        self.assertIn("example:", err)

    def test_a_range_against_the_empty_tree_lists_nothing_removed(self):
        put(self.repo, "root.txt", 12)
        commit(self.repo, "root commit")
        code, out, err = self.cli(f"{EMPTY_TREE}..HEAD", "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "nothing removed")

    def test_the_command_exits_0_on_a_range_and_2_on_an_unresolvable_one(self):
        put(self.repo, "x.txt", 12)
        base = commit(self.repo, "add")
        (self.repo / "x.txt").unlink()
        commit(self.repo, "cut")
        code, out, err = self.cli(f"{base}..HEAD", "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertIn("x.txt", out)
        code, out, err = self.cli("nope..HEAD", "--repo", str(self.repo))
        self.assertEqual(code, 2)
        self.assertIn("accepts:", err)
        self.assertIn("example:", err)


if __name__ == "__main__":
    unittest.main()
