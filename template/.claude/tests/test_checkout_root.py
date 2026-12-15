"""Proof of hooks/_checkout_root.py: one answer to "where is the main checkout, and is this a linked worktree"."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
sys.path.insert(0, str(HOOKS))


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


class CheckoutRootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name).resolve()
        cls.main = base / "main"
        cls.main.mkdir()
        git(cls.main, "init", "-q")
        git(cls.main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        cls.linked = base / "linked"
        git(cls.main, "worktree", "add", "-q", str(cls.linked), "-b", "side")
        (cls.linked / "sub").mkdir()
        cls.plain = base / "plain"
        cls.plain.mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_main_checkout_resolves_to_itself(self):
        import _checkout_root
        self.assertEqual(Path(_checkout_root.main_checkout_root(self.main)), self.main)

    def test_linked_worktree_resolves_to_main(self):
        import _checkout_root
        self.assertEqual(Path(_checkout_root.main_checkout_root(self.linked)), self.main)
        self.assertEqual(Path(_checkout_root.main_checkout_root(self.linked / "sub")), self.main)

    def test_non_repo_falls_back_to_start(self):
        import _checkout_root
        self.assertEqual(Path(_checkout_root.main_checkout_root(self.plain)), self.plain)

    def test_linked_main_root_is_empty_outside_a_linked_worktree(self):
        import _checkout_root
        self.assertEqual(_checkout_root.linked_main_root(self.main), "")
        self.assertEqual(_checkout_root.linked_main_root(self.plain), "")
        self.assertEqual(Path(_checkout_root.linked_main_root(self.linked)), self.main)

    def test_linked_main_copy_keeps_the_roots_depth(self):
        """A lane's `tpl/` reads the main checkout's `tpl/`, never its toplevel."""
        import _checkout_root
        lane_nested = self.linked / "tpl"
        lane_nested.mkdir()
        (self.main / "tpl").mkdir(exist_ok=True)
        self.assertEqual(Path(_checkout_root.linked_main_copy(str(lane_nested))), self.main / "tpl")
        self.assertEqual(_checkout_root.linked_main_copy(str(self.main / "tpl")), "")
        self.assertEqual(_checkout_root.main_homes(str(lane_nested)),
                         [str(lane_nested), str(self.main / "tpl")])
        self.assertEqual(_checkout_root.main_homes(str(self.main)), [str(self.main)])

    def test_git_dirs_tells_main_linked_and_non_repo_apart(self):
        import _checkout_root
        git_dir, common = _checkout_root.git_dirs(self.main)
        self.assertEqual(git_dir, common)
        git_dir, common = _checkout_root.git_dirs(self.linked)
        self.assertNotEqual(git_dir, common)
        self.assertIsNone(_checkout_root.git_dirs(self.plain))

    def test_session_loader_is_worktree_follows_the_linked_root(self):
        import os
        import session_context_loader
        here = os.getcwd()
        try:
            answers = []
            for path in (self.main, self.linked, self.plain):
                os.chdir(path)
                answers.append(session_context_loader.is_worktree())
        finally:
            os.chdir(here)
        self.assertEqual(answers, [False, True, False])

    def test_worktree_chain_yields_the_nearest_root_first(self):
        import _checkout_root

        def rev_parse(flag, cwd):
            out = subprocess.run(["git", "-C", str(cwd), "rev-parse", flag], capture_output=True, text=True)
            return out.stdout if out.returncode == 0 else None

        self.assertEqual([Path(p) for p in _checkout_root.worktree_chain(self.linked / "sub", rev_parse)],
                         [self.linked])
        self.assertEqual([Path(p) for p in _checkout_root.worktree_chain(self.main, rev_parse)], [self.main])
        self.assertEqual(list(_checkout_root.worktree_chain(self.plain, rev_parse)), [])

    def test_nearest_checkout_is_the_closest_folder_a_git_file_or_folder_marks(self):
        import _checkout_root
        (self.linked / "sub" / "f.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(Path(_checkout_root.nearest_checkout(self.main)), self.main)
        for inside in (self.linked, self.linked / "sub", self.linked / "sub" / "f.txt"):
            self.assertEqual(Path(_checkout_root.nearest_checkout(inside)), self.linked, inside)
        self.assertEqual(_checkout_root.nearest_checkout(self.plain), _checkout_root.nearest_checkout(self.plain.parent))

    def test_repo_arg_pops_the_flag_and_returns_the_resolved_checkout(self):
        import _checkout_root
        argv = ["guard.py", "--repo", str(self.linked / "sub" / ".."), "--quiet"]
        self.assertEqual(_checkout_root.repo_arg(argv), self.linked.resolve())
        self.assertEqual(argv, ["guard.py", "--quiet"])

    def test_call_root_or_env_prefers_the_calls_root_then_the_environment(self):
        import os
        from unittest import mock
        import _checkout_root
        (self.main / ".claude").mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.plain)}):
            self.assertEqual(Path(_checkout_root.call_root_or_env({"cwd": str(self.main)})), self.main)
            for payload in ({}, {"cwd": ""}, None):
                self.assertEqual(_checkout_root.call_root_or_env(payload), str(self.plain), payload)
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": ""}):
            self.assertIsNone(_checkout_root.call_root_or_env({}))

    def test_repo_arg_is_none_without_the_flag(self):
        import _checkout_root
        argv = ["guard.py", "--quiet"]
        self.assertIsNone(_checkout_root.repo_arg(argv))
        self.assertEqual(argv, ["guard.py", "--quiet"])

    def test_in_checkout_holds_the_checkout_and_its_registered_worktrees(self):
        import _checkout_root
        outside = Path(self.temp.name) / "elsewhere"
        self.assertTrue(_checkout_root.in_checkout(self.main / ".claude" / "rules" / "x.md", self.main))
        self.assertTrue(_checkout_root.in_checkout(".claude/rules/x.md", self.main))
        self.assertTrue(_checkout_root.in_checkout(self.linked / ".claude" / "rules" / "x.md", self.main))
        self.assertTrue(_checkout_root.in_checkout(self.main / ".claude" / "rules" / "x.md", self.linked))
        self.assertFalse(_checkout_root.in_checkout(outside / ".claude" / "rules" / "x.md", self.main))
        self.assertFalse(_checkout_root.in_checkout(self.main / ".." / "elsewhere" / "CLAUDE.md", self.main))
        self.assertFalse(_checkout_root.in_checkout("$T/.claude/rules/x.md", self.main))
        self.assertFalse(_checkout_root.in_checkout("~/.claude/CLAUDE.md", self.main))

    def test_cli_prints_the_linked_main_root_in_posix_form(self):
        out = subprocess.run([sys.executable, str(HOOKS / "_checkout_root.py"), str(self.linked)],
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, self.main.as_posix())
        out = subprocess.run([sys.executable, str(HOOKS / "_checkout_root.py"), str(self.main)],
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
