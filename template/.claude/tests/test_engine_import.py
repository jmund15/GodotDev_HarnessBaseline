#!/usr/bin/env python3
"""Proof for .claude/scripts/engine_import.py: when a checkout is imported again, and what a failed or busy import says.

A planted git checkout; the engine is a stub that writes the cache folder, so no case starts Godot.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude" / "scripts" / "engine_import.py"
sys.path[:0] = [str(SCRIPT.parent), str(ROOT / ".claude" / "hooks")]
import _file_lock  # noqa: E402
import engine_import  # noqa: E402


class EngineImport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="engine-import-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        self.runs = 0
        for name, text in (("project.godot", "[application]\n"), ("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.8.0">\n'),
                           (".gitignore", ".godot/\n"), ("art/a.png", "a"), ("art/a.png.import", "[remap]\n"),
                           ("Code/A.cs", "class A {}\n")):
            self.write(name, text)
        self.git("init", "-q")
        self.commit()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                       capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def engine(self, repo, _log, code=0):
        self.runs += 1
        (Path(repo) / ".godot" / "imported").mkdir(parents=True, exist_ok=True)
        return code

    def outcome(self, **kw):
        return engine_import.ensure(self.repo, **{"engine": self.engine, **kw}).split(" ")[0]

    def test_a_checkout_is_imported_once_until_a_file_the_import_reads_changes(self):
        self.assertEqual([self.outcome(), self.outcome()], ["IMPORT=RAN", "IMPORT=CURRENT"])
        self.write("Code/A.cs", "class A { int x; }\n")
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "code is not imported")
        for name, text in (("art/a.png", "b"), ("art/a.png.import", "[remap]\nx=1\n"), ("art/new.png", "n"),
                           ("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.9.0">\n')):
            self.write(name, text)
            self.assertEqual([self.outcome(), self.outcome()], ["IMPORT=RAN", "IMPORT=CURRENT"], name)
        self.write("art/new.png.import", "[remap]\n")
        self.outcome()
        self.commit()
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a commit changes no content")

    def test_a_deleted_cache_or_a_failed_import_never_reads_as_current(self):
        self.outcome()
        (self.repo / engine_import.STAMP).unlink()
        failing = lambda repo, log: self.engine(repo, log, code=1)  # noqa: E731
        self.assertEqual([self.outcome(engine=failing), self.outcome()], ["IMPORT=FAILED", "IMPORT=RAN"])

    def test_a_running_import_is_waited_for_and_never_doubled(self):
        (self.repo / ".godot").mkdir()
        holder = _file_lock.acquire(str(self.repo / ".godot" / "harness_import.lock"), 1)
        self.assertEqual((self.outcome(wait_s=0.2), self.runs), ("IMPORT=BUSY", 0))
        _file_lock.release(holder)
        self.assertEqual((self.outcome(wait_s=0.2), self.runs), ("IMPORT=RAN", 1))

    def test_a_folder_with_no_project_is_skipped_by_the_command(self):
        (self.repo / "project.godot").unlink()
        done = subprocess.run([sys.executable, str(SCRIPT), str(self.repo)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout.split(" ")[0]), (0, "IMPORT=SKIPPED"), done.stderr)


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
