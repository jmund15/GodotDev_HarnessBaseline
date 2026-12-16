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


class SessionCheckoutTests(unittest.TestCase):
    """`session_checkout` is the superproject's work tree when the cwd is in a submodule, else the cwd's own top
    level, from one `rev-parse`; a git that rejects the combined call is asked the two single questions."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)

    def repo(self, path):
        path.mkdir(parents=True)
        git(path, "init", "-q")
        git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        return path

    def checkout(self, folder):
        """(session_checkout's answer for `folder`, how many git processes it started)."""
        import _checkout_root
        import _git_run
        from unittest import mock
        with mock.patch.object(_git_run, "run", wraps=_git_run.run) as spy:
            return _checkout_root.session_checkout({"cwd": str(folder)}), spy.call_count

    def test_a_folder_below_a_top_level_answers_that_top_level_in_one_start(self):
        main = self.repo(self.base / "main")
        (main / "sub").mkdir()
        got, starts = self.checkout(main / "sub")
        self.assertEqual((Path(got), starts), (main, 1))

    def test_a_linked_worktree_is_its_own_root_in_one_start(self):
        main = self.repo(self.base / "main")
        linked = self.base / "linked"
        git(main, "worktree", "add", "-q", str(linked), "-b", "side")
        got, starts = self.checkout(linked)
        self.assertEqual((Path(got), starts), (linked, 1))

    def test_a_folder_inside_a_submodule_answers_the_superproject_in_one_start(self):
        outer = self.repo(self.base / "outer")
        inner = self.repo(outer / "inner")
        git(outer, "add", "inner")
        got, starts = self.checkout(inner)
        self.assertEqual((Path(got), starts), (outer, 1))

    def test_a_folder_in_no_repository_answers_nothing_in_one_start(self):
        plain = self.base / "plain"
        plain.mkdir()
        self.assertEqual(self.checkout(plain), ("", 1))

    def test_a_bare_repository_answers_nothing_in_one_start(self):
        bare = self.base / "bare.git"
        bare.mkdir()
        git(bare, "init", "-q", "--bare")
        self.assertEqual(self.checkout(bare), ("", 1))

    def test_a_git_that_rejects_the_combined_call_is_asked_the_two_single_questions(self):
        import _checkout_root
        import _git_run
        from unittest import mock
        asked = []

        def run(args, **_kw):
            asked.append(args[2:])
            flags = args[3:]
            if len(flags) > 1:
                return _git_run.GitResult(129, b"", b"usage")
            return _git_run.GitResult(0, b"" if flags == ["--show-superproject-working-tree"] else b"C:\\top\n", b"")

        with mock.patch.object(_git_run, "run", run):
            got = _checkout_root.session_checkout({"cwd": "/work/x"})
        self.assertEqual(got, "C:/top")
        self.assertEqual([a[1:] for a in asked], [["--show-toplevel", "--show-superproject-working-tree"],
                                                  ["--show-superproject-working-tree"], ["--show-toplevel"]])

    def test_a_git_that_cannot_run_answers_nothing(self):
        import _checkout_root
        import _git_run
        from unittest import mock
        with mock.patch.object(_git_run, "run", side_effect=OSError("no git")):
            self.assertEqual(_checkout_root.session_checkout({"cwd": "/work/x"}), "")


class LayoutMemoTests(unittest.TestCase):
    """`layout` asks git once per folder while the repository holding the folder stays as it was, and asks again the
    moment it does not: a process that plants a repository, moves a worktree or changes directory reads no stale answer."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)

    def repo(self, name):
        path = self.base / name
        path.mkdir()
        git(path, "init", "-q")
        git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        return path

    def asked(self, fn):
        """(fn's result, how many git processes it started)."""
        import _git_run
        from unittest import mock
        with mock.patch.object(_git_run, "run", wraps=_git_run.run) as spy:
            return fn(), spy.call_count

    def test_a_repeated_ask_for_one_folder_starts_git_once(self):
        import _checkout_root
        main = self.repo("main")
        linked = self.base / "linked"
        git(main, "worktree", "add", "-q", str(linked), "-b", "side")
        got, starts = self.asked(lambda: [_checkout_root.layout(f) for f in (main, main, linked, main, linked)])
        self.assertEqual(starts, 2)
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0], got[3])
        self.assertNotEqual(got[0].git_dir, got[2].git_dir)
        self.assertEqual(got[0].git_dir, got[0].common_dir)

    def test_a_subfolder_keeps_its_own_prefix(self):
        import _checkout_root
        main = self.repo("main")
        (main / "sub").mkdir()
        top, below = _checkout_root.layout(main), _checkout_root.layout(main / "sub")
        self.assertEqual((top.prefix, below.prefix), ("", "sub/"))
        self.assertEqual(_checkout_root.layout(main / "sub").prefix, "sub/")

    def test_a_folder_in_no_repository_is_asked_once_and_found_once_a_repository_is_planted(self):
        import _checkout_root
        plain = self.base / "plain"
        plain.mkdir()
        got, starts = self.asked(lambda: [_checkout_root.layout(plain) for _ in range(3)])
        self.assertEqual((got, starts), ([None, None, None], 1))
        git(plain, "init", "-q")
        self.assertTrue(_checkout_root.layout(plain).git_dir.replace("\\", "/").endswith("plain/.git"))

    def test_a_repository_planted_above_a_remembered_non_repository_is_found(self):
        import _checkout_root
        deep = self.base / "a" / "b"
        deep.mkdir(parents=True)
        self.assertIsNone(_checkout_root.layout(deep))
        git(self.base, "init", "-q")
        self.assertEqual(Path(_checkout_root.layout(deep).git_dir), self.base / ".git")
        self.assertEqual(_checkout_root.layout(deep).prefix, "a/b/")

    def test_a_bare_repository_is_asked_every_time(self):
        import _checkout_root
        bare = self.base / "bare.git"
        bare.mkdir()
        git(bare, "init", "-q", "--bare")
        got, starts = self.asked(lambda: [_checkout_root.layout(bare) for _ in range(2)])
        self.assertEqual(starts, 2)
        self.assertIsNotNone(got[0])

    def test_a_removed_worktree_replaced_by_a_plain_folder_is_no_repository(self):
        import _checkout_root
        main = self.repo("main")
        linked = self.base / "linked"
        git(main, "worktree", "add", "-q", str(linked), "-b", "side")
        self.assertNotEqual(_checkout_root.layout(linked).git_dir, _checkout_root.layout(linked).common_dir)
        git(main, "worktree", "remove", "--force", str(linked))
        linked.mkdir()
        self.assertIsNone(_checkout_root.layout(linked))

    def test_a_git_dir_moved_out_of_the_folder_is_read_again(self):
        import _checkout_root
        main = self.repo("main")
        before = _checkout_root.layout(main)
        self.assertEqual(before.git_dir, before.common_dir)
        moved = self.base / "elsewhere.git"
        git(main, "init", "-q", "--separate-git-dir", str(moved))
        after = _checkout_root.layout(main)
        self.assertEqual(Path(after.git_dir), moved)

    def test_a_nested_repository_the_parent_then_stages_reports_its_superproject(self):
        import _checkout_root
        outer = self.repo("outer")
        inner = self.repo("outer/inner")
        self.assertEqual(_checkout_root.layout(inner).superproject, "")
        git(outer, "add", "inner")
        self.assertEqual(Path(_checkout_root.layout(inner).superproject), outer)

    def test_a_relative_start_follows_the_working_directory(self):
        import os
        import _checkout_root
        one, two = self.repo("one"), self.repo("two")
        here = os.getcwd()
        try:
            os.chdir(one)
            first = _checkout_root.layout(".")
            os.chdir(two)
            second = _checkout_root.layout(".")
        finally:
            os.chdir(here)
        self.assertEqual((Path(first.git_dir), Path(second.git_dir)), (one / ".git", two / ".git"))

    def test_a_git_dir_set_in_the_environment_is_never_answered_from_the_folder(self):
        import os
        from unittest import mock
        import _checkout_root
        one, two = self.repo("one"), self.repo("two")
        self.assertEqual(Path(_checkout_root.layout(one).git_dir), one / ".git")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(two / ".git")}):
            self.assertEqual(Path(_checkout_root.layout(one).git_dir), two / ".git")
        self.assertEqual(Path(_checkout_root.layout(one).git_dir), one / ".git")

    def test_a_folder_removed_after_it_was_asked_raises_as_git_does(self):
        import shutil
        import _checkout_root
        main = self.repo("main")
        (main / "sub").mkdir()
        self.assertIsNotNone(_checkout_root.layout(main / "sub"))
        shutil.rmtree(main / "sub")
        with self.assertRaises(OSError):
            _checkout_root.layout(main / "sub")


if __name__ == "__main__":
    unittest.main()
