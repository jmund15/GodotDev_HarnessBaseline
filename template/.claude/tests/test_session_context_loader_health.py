#!/usr/bin/env python3
"""Startup probes preserve unknowns and never overwrite an existing checkout."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import session_context_loader as scl
import session_context_loader_godot as scg
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _git_run  # noqa: E402


def _git_result(returncode=0, out=""):
    """A GitResult the stubbed transport seam returns; `out` is its decoded stdout."""
    return _git_run.GitResult(returncode, out.encode(), b"")


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # a killed check's shell releases the dir a moment late
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        # A delegate's launcher exports CLAUDE_CODE_SIDECAR, which silences the owner-facing banners these cases read.
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SIDECAR", None)
        os.environ.pop("CLAUDE_CODE_ENTRYPOINT", None)

    def test_failed_submodule_probe_is_unknown(self):
        (self.root / ".gitmodules").write_text('[submodule "Jmodot"]\n\tpath = Jmodot\n', encoding="utf-8")
        for answer in ({"return_value": _git_result(128)}, {"side_effect": OSError("unavailable")}):
            with self.subTest(answer=answer), patch.object(scl._git_run, "run", **answer):
                self.assertIsNone(scl.submodule_status(self.root))

    def test_a_project_with_no_submodules_starts_no_git(self):
        with patch.object(scl._git_run, "run") as run:
            self.assertEqual([], scl.submodule_status(self.root))
            run.assert_not_called()

    def test_unknown_status_never_reports_ok_or_updates(self):
        with patch.object(scl, "submodule_status", return_value=None), patch.object(scl._git_run, "run") as run:
            self.assertTrue(scl.setup_submodule(self.root).startswith("UNKNOWN"))
            run.assert_not_called()

    def test_divergent_checkout_is_preserved_even_when_clean(self):
        with patch.object(scl, "submodule_status", return_value=[("+", "a" * 40, "Jmodot")]), \
                patch.object(scl, "_advance_behind_pin", return_value=False), \
                patch.object(scl._git_run, "run", return_value=_git_result()) as run:
            self.assertTrue(scl.setup_submodule(self.root).startswith("BROKEN"))
            run.assert_not_called()

    def test_safe_initialization_is_independent_of_preserved_divergence(self):
        before = [("+", "a" * 40, "Jmodot"), ("-", "b" * 40, "Empty")]
        after = [("+", "a" * 40, "Jmodot"), (" ", "b" * 40, "Empty")]
        with patch.object(scl, "submodule_status", side_effect=[before, after]), \
                patch.object(scl._git_run, "run", return_value=_git_result()) as run:
            result = scl.setup_submodule(self.root)
        self.assertEqual(["submodule", "update", "--init", "--recursive", "--", "Empty"], run.call_args.args[0])
        self.assertTrue(result.startswith("BROKEN"))
        self.assertIn("initialized Empty", result)
        self.assertIn("Jmodot", result)
        self.assertIn("preserved", result)

    def test_dirty_probe_failure_is_unknown(self):
        with patch.object(scl._git_run, "run", return_value=_git_result(1)):
            self.assertIsNone(scl._submodule_is_dirty(self.root, "Jmodot"))

    def test_uninitialized_nonempty_directory_is_preserved(self):
        target = self.root / "Jmodot"
        target.mkdir()
        (target / "unsaved.txt").write_text("work", encoding="utf-8")
        with patch.object(scl, "submodule_status", return_value=[("-", "a" * 40, "Jmodot")]), \
                patch.object(scl._git_run, "run") as run:
            self.assertTrue(scl.setup_submodule(self.root).startswith("BROKEN"))
            run.assert_not_called()

    def test_successful_init_requires_a_successful_followup_probe(self):
        for after in (None, [("-", "a" * 40, "Jmodot")]):
            with self.subTest(after=after), \
                    patch.object(scl, "submodule_status", side_effect=[[("-", "a" * 40, "Jmodot")], after]), \
                    patch.object(scl._git_run, "run", return_value=_git_result()):
                self.assertFalse(scl.setup_submodule(self.root).startswith("FIXED"))

    def test_git_probe_failure_does_not_report_clean(self):
        with patch.object(scl._git_run, "run", return_value=_git_result(1)):
            self.assertIsNone(scl.get_uncommitted_count())

    def test_empty_import_output_is_not_success(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, stdin=subprocess.DEVNULL)
        (self.root / "project.godot").touch()
        sys.path.insert(0, str(Path(scg.__file__).resolve().parents[1] / "scripts"))
        import engine_import
        with patch.object(scg, "get_godot_bin", return_value="fake-godot"), \
                patch.dict(os.environ, {"HARNESS_LIVE_EDITOR_CHECKOUTS": ""}), \
                patch.object(engine_import, "_run", return_value=0):  # the engine exits 0 and writes nothing
            self.assertTrue(scg.setup_import_cache(self.root).startswith("FAILED"))

    def test_clean_initialization_is_verified(self):
        entries = [("-", "a" * 40, "Jmodot")]
        after = [(" ", "a" * 40, "Jmodot")]
        with patch.object(scl, "submodule_status", side_effect=[entries, after]), \
                patch.object(scl._git_run, "run", return_value=_git_result()) as run:
            self.assertEqual("FIXED (initialized Jmodot)", scl.setup_submodule(self.root))
            self.assertEqual(["submodule", "update", "--init", "--recursive", "--", "Jmodot"], run.call_args.args[0])

    def test_main_does_not_import_when_submodule_is_not_ready(self):
        (self.root / "project.godot").write_text("; planted\n", encoding="utf-8")
        with contextlib.ExitStack() as stack:
            values = {"get_project_root": self.root, "is_worktree": False, "is_cloud": False,
                      "setup_submodule": "BROKEN (not auto-fixed)",
                      "get_git_branch": "main", "get_uncommitted_count": None,
                      "get_recent_commits": []}
            for name, value in values.items():
                stack.enter_context(patch.object(scl, name, return_value=value))
            for name, value in {"get_jmodot_commits": [], "get_godot_bin": "", "godot_docs_cache_issue": None}.items():
                stack.enter_context(patch.object(scg, name, return_value=value))
            stack.enter_context(patch.object(scl, "_STEP_MODULES", (scg,)))
            imports = stack.enter_context(patch.object(scg, "setup_import_cache", return_value="FIXED"))
            stack.enter_context(patch.object(sys, "stdin", io.StringIO(json.dumps({"source": "compact"}))))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            with self.assertRaises(SystemExit) as exited:
                scl.main()
            self.assertEqual(0, exited.exception.code)
            imports.assert_not_called()
            self.assertIn("working tree UNKNOWN", out.getvalue())
            self.assertNotIn("Ready to develop", out.getvalue())


    def test_skill_listing_banner_reads_the_transcript_folder_the_payload_names(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".claude" / "reference").mkdir(parents=True)
            (root / ".claude" / "reference" / "skill_listing_kept.json").write_text('{"kept": {}}', encoding="utf-8")
            folder = root / "projects"
            folder.mkdir()
            row = {"type": "attachment", "attachment": {"type": "skill_listing", "names": ["dataviz"]}}
            (folder / "old.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
            payload = {"transcript_path": str(folder / "current.jsonl")}
            # the planted root holds no tools folder: the real tool reads the planted listing
            with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "tools")] + sys.path):
                self.assertIn("dataviz", scl.skill_listing_banner(root, payload))
            self.assertEqual("", scl.skill_listing_banner(root, {}))


class RealSubmoduleTests(unittest.TestCase):
    """setup_submodule against real git: a parent whose Jmodot gitlink names the newest commit."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        template = self.template()
        self.upstream = base / "upstream"
        self.parent = base / "parent"
        shutil.copytree(template / "upstream", self.upstream)
        shutil.copytree(template / "parent", self.parent)
        self.commits = (template / "commits").read_text(encoding="utf-8").split()
        self.sub = self.parent / "Jmodot"
        # Each case decides on git's answer, never on the hook's session-start bounds, which a loaded machine outruns
        # (HealthTests prove the bounds); the runner's proof deadline still ends a real hang.
        git_run = scl._git_run.run
        self.enterContext(patch.object(scl._git_run, "run", lambda args, **kw: git_run(args, **dict(kw, timeout=600))))

    @classmethod
    def template(cls):
        """The fixture every case starts from, built once per temp root and copied per case: `git submodule add`
        alone costs most of a second, and cases run in separate processes, so each would build it again. Its name
        carries this file's stamp, so an edit to the builder never reuses an older fixture."""
        stat = Path(__file__).stat()
        ready = Path(tempfile.gettempdir()) / ("scl_health_submodule_%d_%d" % (stat.st_mtime_ns, stat.st_size))
        if ready.exists():
            return ready
        build = Path(tempfile.mkdtemp(prefix="scl_health_build_"))
        (build / "upstream").mkdir()
        (build / "parent").mkdir()
        cls.git(build / "upstream", "init", "-q", "-b", "master")
        commits = [cls.commit(build / "upstream", "f.txt", str(n)) for n in range(3)]
        cls.git(build / "parent", "init", "-q", "-b", "main")
        cls.git(build / "parent", "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                str(build / "upstream"), "Jmodot")
        cls.git(build / "parent", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                "commit", "-q", "-m", "pin")
        (build / "commits").write_text("\n".join(commits), encoding="utf-8")
        try:
            os.rename(build, ready)  # bare-rename: a name no process holds; the case that loses the race drops its build
        except OSError:
            if not ready.exists():  # a scanner held the folder: this case keeps its own build
                return build
            shutil.rmtree(build, ignore_errors=True)
        return ready

    @staticmethod
    def git(cwd, *args):
        result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
        return result.stdout.strip()

    @classmethod
    def commit(cls, cwd, name, text):
        (Path(cwd) / name).write_text(text, encoding="utf-8")
        cls.git(cwd, "add", name)
        cls.git(cwd, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                "commit", "-q", "-m", text)
        return cls.git(cwd, "rev-parse", "HEAD")

    def head(self):
        return self.git(self.sub, "rev-parse", "HEAD")

    def test_each_state_reads_as_git_submodule_status_prints_it(self):
        pin = self.commits[2]
        self.assertEqual([(" ", pin, "Jmodot")], scl.submodule_status(self.parent))
        self.git(self.sub, "checkout", "-q", "--detach", self.commits[0])
        self.assertEqual([("+", self.commits[0], "Jmodot")], scl.submodule_status(self.parent))
        stages = "".join("160000 %s %d\tJmodot\n" % (sha, n) for n, sha in enumerate(self.commits, 1))
        subprocess.run(["git", "-C", str(self.parent), "update-index", "--index-info"], check=True,
                       input=("0 %s\tJmodot\n%s" % ("0" * 40, stages)).encode())
        self.assertEqual("U", scl.submodule_status(self.parent)[0][0])
        self.git(self.parent, "reset", "-q")
        (self.sub / ".git").rename(self.parent / "aside")
        self.assertEqual([("-", pin, "Jmodot")], scl.submodule_status(self.parent))

    def test_detached_checkout_behind_the_pin_moves_to_it(self):
        self.git(self.sub, "checkout", "-q", "--detach", self.commits[0])
        self.assertEqual("FIXED (advanced Jmodot)", scl.setup_submodule(self.parent))
        self.assertEqual(self.commits[2], self.head())

    def test_branch_checkout_behind_the_pin_fast_forwards_the_branch(self):
        self.git(self.sub, "checkout", "-q", "-B", "master", self.commits[0])
        self.assertEqual("FIXED (advanced Jmodot)", scl.setup_submodule(self.parent))
        self.assertEqual(self.commits[2], self.head())
        self.assertEqual("master", self.git(self.sub, "symbolic-ref", "--short", "HEAD"))

    def test_checkout_that_holds_independent_work_is_preserved(self):
        self.git(self.sub, "checkout", "-q", "--detach", self.commits[0])
        own = self.commit(self.sub, "own.txt", "own")
        self.assertTrue(scl.setup_submodule(self.parent).startswith("BROKEN"))
        self.assertEqual(own, self.head())

    def test_checkout_ahead_of_the_pin_is_preserved(self):
        own = self.commit(self.sub, "own.txt", "own")
        self.assertTrue(scl.setup_submodule(self.parent).startswith("BROKEN"))
        self.assertEqual(own, self.head())

    def test_dirty_checkout_behind_the_pin_is_preserved(self):
        self.git(self.sub, "checkout", "-q", "--detach", self.commits[0])
        (self.sub / "f.txt").write_text("unsaved", encoding="utf-8")
        self.assertTrue(scl.setup_submodule(self.parent).startswith("BROKEN"))
        self.assertEqual(self.commits[0], self.head())
        self.assertEqual("unsaved", (self.sub / "f.txt").read_text(encoding="utf-8"))

    def test_untracked_file_in_a_checkout_behind_the_pin_is_preserved(self):
        self.git(self.sub, "checkout", "-q", "--detach", self.commits[0])
        (self.sub / "scratch.txt").write_text("keep", encoding="utf-8")
        self.assertTrue(scl.setup_submodule(self.parent).startswith("BROKEN"))
        self.assertEqual(self.commits[0], self.head())


class _Group:
    """Methods each cheaper than the process a pool case starts (0.3 s), run in order in one process."""

    def __init__(self, name, methods):
        self.__name__, self.methods = name, methods

    def __call__(self):
        failed = []
        for method in self.methods:
            try:
                method()
            except AssertionError as exc:
                failed.append("%s: %s" % (method.__name__, exc))
        if failed:
            raise AssertionError("; ".join(failed))


if __name__ == "__main__":
    # The methods that spend seconds in git or a deadline are pool cases beside each other; the rest share one case each per class.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _case_pool import run_cases, unittest_cases
    slow = [case for case in unittest_cases(HealthTests, RealSubmoduleTests)
            if "RealSubmoduleTests" in case.__name__]
    cheap = [case for case in unittest_cases(HealthTests) if case not in slow]
    sys.exit(run_cases([_Group("HealthTests.cheap", cheap)] + slow))
