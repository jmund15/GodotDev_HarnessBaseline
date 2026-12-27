#!/usr/bin/env python3
"""Proof for .claude/scripts/engine_import.py: when a checkout is imported again, and what a refused, failed, slow or
busy import says.

A planted git checkout; the engine is a callable or a planted script, and `dotnet` a planted script, so no case starts
Godot or builds.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude" / "scripts" / "engine_import.py"
sys.path[:0] = [str(SCRIPT.parent), str(ROOT / ".claude" / "hooks")]
import _file_lock  # noqa: E402
import engine_import  # noqa: E402

# One entry of `.godot/global_script_class_cache.cfg`, cut from a live 4.8 import.
CACHE_ENTRY = '{\n"base": &"Resource",\n"class": &"%s",\n"icon": "",\n"is_abstract": false,\n"is_tool": true,\n' \
              '"language": &"C#",\n"path": "res://%s.cs"\n}'
FAKE_ENGINE = """import os, sys, time
if "--version" in sys.argv:
    print("4.8.0.stable.mono.official")
    sys.exit(0)
root = sys.argv[sys.argv.index("--path") + 1]
with open(os.path.join(root, "engine.ran"), "a") as ran:
    ran.write("%d\\n" % os.getpid())
if os.environ.get("FAKE_ENGINE_HANG"):
    time.sleep(600)
os.makedirs(os.path.join(root, ".godot", "imported"), exist_ok=True)
"""
FAKE_DOTNET = """import os, sys
with open(os.environ["FAKE_CALLS"], "a") as calls:
    calls.write("dotnet %s\\n" % " ".join(sys.argv[1:]))
sys.exit(int(os.environ.get("FAKE_DOTNET_EXIT", "0")))
"""


def script_command(folder, name, body):
    """A command that runs `body` as Python: what `dotnet` and the engine are to the importer."""
    (folder / (name + ".py")).write_text(body, encoding="utf-8")
    if os.name == "nt":
        command = folder / (name + ".cmd")
        command.write_bytes(('@"%s" "%%~dp0%s.py" %%*\r\n' % (sys.executable, name)).encode())
    else:
        command = folder / name
        command.write_bytes(('#!/bin/sh\nexec "%s" "$(dirname "$0")/%s.py" "$@"\n' % (sys.executable, name)).encode())
        command.chmod(0o755)
    return str(command)


class EngineImport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="engine-import-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.repo, self.bin = base / "repo", base / "bin"
        self.bin.mkdir(parents=True)
        self.calls = base / "calls.log"
        self.fake_engine = script_command(self.bin, "fake_godot", FAKE_ENGINE)
        script_command(self.bin, "dotnet", FAKE_DOTNET)
        env = mock.patch.dict(os.environ, {
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""), "FAKE_CALLS": str(self.calls),
            "HARNESS_LIVE_EDITOR_CHECKOUTS": "", "LOCALAPPDATA": str(base / "local"), "HOME": str(base / "home"),
            "GODOT_BIN": self.fake_engine})
        env.start()
        self.addCleanup(env.stop)
        self.runs = 0
        self.cached = []
        for name, text in (("project.godot", "[application]\n"), (".gitignore", ".godot/\nengine.ran\n"), ("art/a.png", "a"),
                           ("art/a.png.import", "[remap]\n"), ("Code/A.cs", "class A {}\n")):
            self.write(name, text)
        self.git("init", "-q")
        self.commit()

    def write(self, name, text, repo=None):
        path = (repo or self.repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def git(self, *args, repo=None):
        subprocess.run(["git", "-C", str(repo or self.repo), "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "core.autocrlf=false", *args], check=True, capture_output=True)

    def commit(self, repo=None):
        self.git("add", "-A", repo=repo)
        self.git("commit", "-qm", "x", repo=repo)

    def engine(self, repo, _log, code=0):
        self.runs += 1
        (Path(repo) / ".godot" / "imported").mkdir(parents=True, exist_ok=True)
        entries = ", ".join(CACHE_ENTRY % (name, name) for name in self.cached)
        (Path(repo) / ".godot" / "global_script_class_cache.cfg").write_bytes(("list=[%s]\n" % entries).encode())
        return code

    def line(self, **kw):
        return engine_import.ensure(self.repo, **{"engine": self.engine, "wait_s": 5, "timeout_s": 120, **kw})

    def outcome(self, **kw):
        return self.line(**kw).split(" ")[0]

    def command(self, *args):
        done = subprocess.run([sys.executable, str(SCRIPT), str(self.repo), *args], capture_output=True, text=True)
        self.assertNotIn("Traceback", done.stderr)
        return done.returncode, done.stdout.split(" ")[0].strip()

    def assert_imports_once(self, why):
        self.assertEqual([self.outcome(), self.outcome()], ["IMPORT=RAN", "IMPORT=CURRENT"], why)

    def test_a_checkout_is_imported_once_until_a_file_the_import_reads_changes(self):
        self.assert_imports_once("first import")
        self.write("Code/A.cs", "class A { int x; }\n")
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "code is not imported")
        for name, text in (("art/a.png", "b"), ("art/a.png.import", "[remap]\nx=1\n"), ("art/new.png", "n"),
                           ("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.8.0">\n'), ("Code/A.cs.uid", "uid://abc\n"),
                           ("tools/plugin.gd", "class_name Plugin\n")):
            self.write(name, text)
            self.assert_imports_once(name)
        self.write("art/new.png.import", "[remap]\n")
        self.outcome()
        self.commit()
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a commit changes no content")

    def test_a_new_asset_with_no_import_file_imports_wherever_git_has_it(self):
        self.write("art/.gdignore", "")
        self.write("pics/b.png.import", "[remap]\n")
        self.outcome()
        self.write("pics/c.png", "c")
        self.git("add", "-A")
        self.assert_imports_once("staged")
        self.write("pics/d.png", "d")
        self.commit()
        self.assert_imports_once("committed")
        self.write("art/unread.png", "u")
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "the engine skips a .gdignore folder")

    def test_a_new_script_imports_once_because_the_engine_writes_its_uid(self):
        self.write("Code/A.cs.uid", "uid://abc\n")
        self.outcome()
        self.write("Code/New.cs", "class New { }\n")

        def writes_the_uid(repo, log):
            self.write("Code/New.cs.uid", "uid://new\n")
            return self.engine(repo, log)
        self.assertEqual([self.outcome(engine=writes_the_uid), self.outcome()], ["IMPORT=RAN", "IMPORT=CURRENT"])
        self.write("Code/New.cs", "class New { int x; }\n")
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "an edit of a script the engine knows")
        self.commit()
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a commit changes no content")
        os.remove(self.repo / "Code/New.cs")
        os.remove(self.repo / "Code/New.cs.uid")
        self.outcome()
        self.commit()
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a deletion reads the same once committed")
        self.write("art/.gdignore", "")
        self.outcome()
        self.write("art/Tool.cs", "class Tool { }\n")
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "the engine skips a .gdignore folder")

    def test_an_autoload_edit_keeps_the_import_and_any_other_project_setting_does_not(self):
        project = '[application]\n\n[autoload]\n\nGame="*res://g.gd"\n%s\n[input]\n%s'
        self.write("project.godot", project % ("", ""))
        self.outcome()
        # What the Godot MCP bridge does to a checkout it attaches to, and undoes when it leaves.
        self.write("project.godot", project % ('McpBridge="*res://b.gd"\n', ""))
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "an autoload is not imported")
        self.write("project.godot", project % ("", "x=1\n"))
        self.assert_imports_once("another project setting")
        self.commit()
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a commit changes no content")

    def test_a_resource_rename_that_keeps_its_uid_imports_again_and_a_value_edit_does_not(self):
        header = '[gd_resource type="Resource" format=3 uid="uid://c6k7yrber3rrf"]\n'
        self.write("data/drain.tres", header + "value = 1\n")
        self.write("data/room.tscn", '[gd_scene format=3 uid="uid://b0000000000000"]\n')
        self.commit()
        self.assert_imports_once("first import")
        self.write("data/drain.tres", header + "value = 2\n")
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a value edit")
        self.git("mv", "data/drain.tres", "data/drain_rate.tres")
        self.assert_imports_once("renamed, uncommitted")
        os.rename(self.repo / "data/room.tscn", self.repo / "data/hall.tscn")
        self.assert_imports_once("a scene renamed outside git")

    def test_a_new_resource_in_an_initialized_submodule_imports_again(self):
        sub = self.repo / "Lib"
        self.write("x.tres", "[gd_resource format=3]\n", repo=sub)
        self.git("init", "-q", repo=sub)
        self.commit(repo=sub)
        self.commit()
        self.assert_imports_once("first import")
        self.write("y.tres", "[gd_resource format=3]\n", repo=sub)
        self.assert_imports_once("a new resource in the submodule")
        self.commit(repo=sub)
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a submodule commit changes no content")

    def test_a_global_class_declaration_imports_again_and_a_method_edit_does_not(self):
        declare = "using Godot;\n\n[GlobalClass, Tool]\npublic partial class %s : Resource\n{\n%s}\n"
        self.write("Code/Heat.cs", declare % ("Heat", "    int Get() => 1;\n"))
        self.cached = ["Heat"]
        self.assert_imports_once("first import")
        self.write("Code/Heat.cs", declare % ("Heat", "    int Get() => 2;\n"))
        self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a method edit")
        self.write("Code/Heat.cs", declare.replace("Resource", "Node") % ("Heat", ""))
        self.assert_imports_once("a changed base class")
        self.write("Code/Heat.cs", declare % ("Warmth", ""))
        self.cached = []
        self.assert_imports_once("a renamed class")

    def test_an_import_whose_cache_lacks_a_declared_class_fails_and_is_not_stamped(self):
        for name in ("Heat", "Frost"):
            self.write("Code/%s.cs" % name, "[Tool]\n[GlobalClass] // why\npublic partial class %s : Resource {}\n" % name)
        # Neither is scanned by Godot, so neither is owed to the cache.
        self.write("Code/Other.cs", "[GlobalClass]\npublic partial class Elsewhere : Resource {}\n")
        self.write("Ignored/.gdignore", "")
        self.write("Ignored/Hidden.cs", "[GlobalClass]\npublic partial class Hidden : Resource {}\n")
        self.cached = ["Heat"]
        line = self.line()
        self.assertEqual((line.split(" ")[0], "Frost" in line, "Hidden" in line, "Elsewhere" in line),
                         ("IMPORT=FAILED", True, False, False), line)
        self.assertFalse((self.repo / engine_import.STAMP).exists())
        self.cached = ["Heat", "Frost"]
        self.assert_imports_once("the cache holds every declared class")

    def test_a_deleted_cache_or_a_failed_import_never_reads_as_current(self):
        self.outcome()
        (self.repo / engine_import.STAMP).unlink()
        failing = lambda repo, log: self.engine(repo, log, code=7)  # noqa: E731
        self.assertEqual(self.line(engine=failing).split(" ")[:2], ["IMPORT=FAILED", "exit=7"])
        self.assertEqual(self.outcome(), "IMPORT=RAN")

    def test_a_stale_checkout_with_a_csproj_builds_before_the_engine_starts(self):
        self.write("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.8.0">\n')
        with mock.patch.dict(os.environ, {"FAKE_DOTNET_EXIT": "1"}):
            self.assertEqual((self.outcome(), self.runs), ("IMPORT=BUILD_FAILED", 0))
        seen = []

        def engine(repo, log):
            seen.append(self.calls.read_text(encoding="utf-8").splitlines())
            return self.engine(repo, log)

        self.calls.unlink()
        self.assertEqual(self.outcome(engine=engine), "IMPORT=RAN")
        self.assertEqual(len(seen[0]), 1, seen)
        self.assertEqual(seen[0][0].split(" ")[:2], ["dotnet", "build"])
        self.assertIn("Game.csproj", seen[0][0])
        self.assertIn("-nodeReuse:false", seen[0][0])

    def test_without_a_build_a_csproj_with_no_assembly_starts_no_engine(self):
        self.write("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.8.0">\n')
        self.assertEqual((self.outcome(build=False), self.runs, self.calls.exists()), ("IMPORT=NOT_BUILT", 0, False))
        self.write(".godot/mono/temp/bin/Debug/Game.dll", "x")
        self.assertEqual((self.outcome(build=False), self.runs, self.calls.exists()), ("IMPORT=RAN", 1, False))

    def test_a_launch_never_runs_code_older_than_its_sources(self):
        # A method edit leaves the import as it was, so the launcher ran the old assembly and its film showed old code.
        self.write("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.8.0">\n')
        dll = self.repo / ".godot/mono/temp/bin/Debug/Game.dll"
        self.write(dll.relative_to(self.repo).as_posix(), "x")
        self.assertEqual(self.outcome(build=False), "IMPORT=RAN")

        def aged(path, seconds):
            stamp = time.time() - seconds
            os.utime(self.repo / path, (stamp, stamp))

        for path in ("Game.csproj", "Code/A.cs"):
            aged(path, 100)
        aged(dll, 50)
        self.assertEqual(self.command("--check"), (0, "IMPORT=CURRENT"))
        self.assertEqual(self.line(code_current=True), "IMPORT=CURRENT")
        self.assertFalse(self.calls.exists(), "nothing changed, so nothing is built")

        aged("Code/A.cs", 10)
        self.assertEqual(self.command("--check"), (1, "IMPORT=STALE"))
        self.assertEqual(self.line(), "IMPORT=CURRENT", "a test run builds for itself")
        self.assertFalse(self.calls.exists())
        with mock.patch.dict(os.environ, {"HARNESS_LIVE_EDITOR_CHECKOUTS": str(self.repo)}):
            self.assertEqual(self.outcome(code_current=True), "IMPORT=LIVE_EDITOR")
        with mock.patch.dict(os.environ, {"FAKE_DOTNET_EXIT": "1"}):
            self.assertEqual(self.outcome(code_current=True), "IMPORT=BUILD_FAILED")
        self.assertEqual(self.command("--check"), (1, "IMPORT=STALE"), "a failed build leaves the old assembly")
        self.assertEqual((self.outcome(code_current=True), self.runs), ("IMPORT=CURRENT", 1), "no second import")
        # The planted build writes no assembly, as a real one does not for a source its project leaves out.
        self.assertEqual(self.command("--check"), (0, "IMPORT=CURRENT"))
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), 2)

    def test_a_live_editor_keeps_its_cache_unless_told_to_ignore_it(self):
        self.git("status")
        with mock.patch.dict(os.environ, {"HARNESS_LIVE_EDITOR_CHECKOUTS": str(self.repo)}):
            self.assertEqual((self.outcome(), self.runs), ("IMPORT=LIVE_EDITOR", 0))
            self.assertEqual((self.outcome(ignore_editor=True), self.runs), ("IMPORT=RAN", 1))
            self.assertEqual(self.outcome(), "IMPORT=CURRENT", "a current cache needs no probe")

    def test_force_imports_a_current_checkout(self):
        self.outcome()
        self.assertEqual((self.outcome(force=True), self.runs), ("IMPORT=RAN", 2))

    def test_an_import_that_outruns_its_time_is_ended_with_its_processes(self):
        with mock.patch.dict(os.environ, {"FAKE_ENGINE_HANG": "1"}):
            self.assertEqual(self.outcome(engine=None, timeout_s=8), "IMPORT=TIMEOUT")
        pid = int((self.repo / "engine.ran").read_text().split()[0])
        self.assertFalse(alive(pid), "the engine outlived the timeout")
        self.assertFalse((self.repo / engine_import.STAMP).exists())

    def test_require_import_fails_every_answer_that_imported_nothing(self):
        flags = ("--timeout", "60", "--wait", "5")
        with mock.patch.dict(os.environ, {"HARNESS_LIVE_EDITOR_CHECKOUTS": str(self.repo)}):
            self.assertEqual(self.command(*flags), (0, "IMPORT=LIVE_EDITOR"))
            self.assertEqual(self.command(*flags, "--require-import"), (1, "IMPORT=LIVE_EDITOR"))
        self.write("Game.csproj", '<Project Sdk="Godot.NET.Sdk/4.8.0">\n')
        self.assertEqual(self.command(*flags, "--no-build"), (0, "IMPORT=NOT_BUILT"))
        self.assertEqual(self.command(*flags, "--no-build", "--require-import"), (1, "IMPORT=NOT_BUILT"))
        (self.repo / "Game.csproj").unlink()
        self.assertEqual(self.command(*flags, "--require-import"), (0, "IMPORT=RAN"))
        self.assertEqual(self.command(*flags, "--require-import"), (0, "IMPORT=CURRENT"))
        (self.repo / "project.godot").unlink()
        self.assertEqual(self.command(*flags), (0, "IMPORT=NO_PROJECT"))
        self.assertEqual(self.command(*flags, "--require-import"), (1, "IMPORT=NO_PROJECT"))

    def test_check_answers_without_writing(self):
        before = sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob("*") if ".git" not in p.parts)
        self.assertEqual(self.command("--check"), (1, "IMPORT=STALE"))
        after = sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob("*") if ".git" not in p.parts)
        self.assertEqual(before, after)
        self.assertEqual(self.command("--timeout", "60", "--wait", "5"), (0, "IMPORT=RAN"))
        self.assertEqual(self.command("--check"), (0, "IMPORT=CURRENT"))

    def test_an_import_without_its_time_limits_is_refused(self):
        done = subprocess.run([sys.executable, str(SCRIPT), str(self.repo)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn("--timeout", done.stderr)
        self.assertFalse((self.repo / "engine.ran").exists())

    def test_a_running_import_is_waited_for_and_never_doubled(self):
        (self.repo / ".godot").mkdir()
        holder = _file_lock.acquire(str(self.repo / ".godot" / "harness_import.lock"), 1)
        self.assertEqual((self.outcome(wait_s=0.2), self.runs), ("IMPORT=BUSY", 0))
        _file_lock.release(holder)
        self.assertEqual((self.outcome(wait_s=0.2), self.runs), ("IMPORT=RAN", 1))


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"], capture_output=True,
                         text=True).stdout
    return '"%d"' % pid in out


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
