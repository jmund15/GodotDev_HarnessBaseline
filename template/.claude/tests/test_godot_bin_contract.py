#!/usr/bin/env python3
"""Contract proof for .claude/scripts/godot_bin.sh.

Refuses a missing engine path. Runs a planted engine stub (a copy of node, never Godot) and asserts it
receives the forwarded arguments and the isolated user data folder. Writes only under its temp root.
Requires a POSIX `bash` on PATH (Git Bash on Windows) and `node` on PATH.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude" / "tools"))
from sidecar_launch import git_bash  # noqa: E402
from _module_closure import copy_closure  # noqa: E402

BASH = git_bash()
NODE = shutil.which("node")
STUB = "const fs = require('fs');\nfs.writeFileSync(process.env.STUB_OUT, JSON.stringify({ argv: process.argv.slice(2), userdir: process.env.USERDIR }));\n"


class GodotBinContract(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="godot-bin-contract-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        scripts = self.temp / ".claude" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(ROOT / ".claude" / "scripts" / "godot_bin.sh", scripts / "godot_bin.sh")
        copy_closure(self.temp / ".claude", "scripts/engine_userdata.py", "scripts/engine_import.py", "scripts/hidden_display.py")
        (self.temp / "stub.js").write_text(STUB, encoding="utf-8")
        self.engine = self.temp / "fake_engine.exe"
        try:
            os.link(NODE, self.engine)
        except OSError:
            shutil.copy(NODE, self.engine)
        self.out = self.temp / "stub_out.json"
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "LOCALAPPDATA": (self.temp / "local").as_posix(),
            "STUB_OUT": self.out.as_posix(),
            "GODOT_BIN": self.engine.as_posix(),
        }

    def run_script(self, *args, env=None, cwd=None):
        return subprocess.run([BASH, (self.temp / ".claude" / "scripts" / "godot_bin.sh").as_posix(), *args],
                              cwd=cwd or self.temp, env=env or self.env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    def project(self, folder, stamped):
        """A git checkout with a project, imported when `stamped`."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "project.godot").write_text("", encoding="utf-8")
        (folder / ".gitignore").write_text(".godot/\n*\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        if stamped:
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import engine_import as e; "
                    "from pathlib import Path; stamp = Path(sys.argv[2]) / e.STAMP; "
                    "stamp.parent.mkdir(parents=True); stamp.write_text(e._scan(sys.argv[2])[0])")
            subprocess.run([sys.executable, "-c", code, str(ROOT / ".claude" / "scripts"), str(folder)], check=True)

    def test_missing_engine_is_refused(self):
        env = dict(self.env, GODOT_BIN=(self.temp / "missing.exe").as_posix())
        done = self.run_script("stub.js", "--headless", env=env)
        self.assertNotEqual(done.returncode, 0, done.stderr)
        self.assertIn("GODOT_BIN is unset or missing", done.stderr)
        self.assertFalse(self.out.exists())

    def test_an_engine_older_than_the_project_never_starts(self):
        (self.temp / "Game.csproj").write_text('<Project Sdk="Godot.NET.Sdk/4.8.0">', encoding="utf-8")
        done = self.run_script("stub.js", "--headless")
        self.assertNotEqual(done.returncode, 0, done.stderr)
        self.assertIn("4.8.0", done.stderr)
        self.assertFalse(self.out.exists())

    def test_a_stale_checkout_is_refused_and_nothing_is_written(self):
        self.project(self.temp / "proj", stamped=False)
        done = self.run_script("stub.js", "--headless", "--path", "proj")
        self.assertNotEqual(done.returncode, 0, done.stderr)
        self.assertIn("IMPORT=STALE", done.stderr)
        self.assertIn("engine_run.ps1", done.stderr)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.temp / "proj" / ".godot").exists())

    def test_an_imported_checkout_runs_once_with_the_given_arguments(self):
        self.project(self.temp / "proj", stamped=True)
        done = self.run_script("stub.js", "--headless", "--path", "proj")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["argv"], ["--headless", "--path", "proj"])

    def test_the_project_checked_is_the_one_the_engine_opens(self):
        self.project(self.temp / "proj", stamped=False)
        stub = (self.temp / "stub.js").as_posix()
        for args, cwd in ((["--path=proj"], self.temp), ([], self.temp / "proj")):
            done = self.run_script(stub, "--headless", *args, cwd=cwd)
            self.assertIn("IMPORT=STALE", done.stderr, args)
            self.assertFalse(self.out.exists(), args)

    def test_a_caller_that_has_just_imported_is_not_checked_again(self):
        self.project(self.temp / "proj", stamped=False)
        done = self.run_script("--harness-imported", "stub.js", "--headless", "--path", "proj")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["argv"], ["--headless", "--path", "proj"])

    def test_a_launch_that_imports_or_opens_no_project_is_not_checked(self):
        self.project(self.temp / "proj", stamped=False)
        for flag in ("--import", "--editor", "--build-solutions"):
            done = self.run_script("stub.js", flag, "--path", "proj")
            self.assertEqual(done.returncode, 0, flag + done.stderr)
        done = self.run_script("stub.js", "--headless", "--path", "proj", "--", "--import")
        self.assertIn("IMPORT=STALE", done.stderr, "a user argument is not the engine's")

    def test_engine_receives_forwarded_args_and_isolated_userdata(self):
        done = self.run_script("stub.js", "--headless", "--path", "proj")
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(seen["argv"], ["--headless", "--path", "proj"])
        self.assertIn("/agent-appdata/", seen["userdir"].replace("\\", "/"))
        self.assertRegex(seen["userdir"].replace("\\", "/"), r"/[Gg]odot/app_userdata/[^/]+$")
        self.assertIn("USERDIR=", done.stderr)

    def test_an_agents_windowed_run_is_muted_and_the_owners_is_not(self):
        mute = ["--audio-driver", "Dummy"]
        owner = {"ENGINE_OWNER_USERDATA": "1", "APPDATA": (self.temp / "roaming").as_posix()}
        for args, env, want in (
                (["res://a.tscn", "--", "--seed=1"], {}, ["res://a.tscn", *mute, "--", "--seed=1"]),
                (["res://a.tscn"], {}, ["res://a.tscn", *mute]),
                (["--audio-driver", "WASAPI"], {}, ["--audio-driver", "WASAPI"]),
                (["res://a.tscn"], owner, ["res://a.tscn"]),
                (["--editor"], {}, ["--editor"])):
            done = self.run_script("stub.js", *args, env={**self.env, **env})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["argv"], want)

    def test_each_project_has_its_own_userdata_whichever_checkout_holds_the_launcher(self):
        seen = {}
        for name in ("one", "two"):
            self.project(self.temp / name, stamped=True)
            done = self.run_script((self.temp / "stub.js").as_posix(), "--path", (self.temp / name).as_posix())
            self.assertEqual(done.returncode, 0, done.stderr)
            seen[name] = Path(json.loads(self.out.read_text(encoding="utf-8"))["userdir"])
        self.assertNotEqual(seen["one"], seen["two"])
        # The folder names the project it serves, so it goes when that project does.
        record = next(parent / "harness_checkouts.txt" for parent in seen["one"].parents
                      if (parent / "harness_checkouts.txt").is_file())
        self.assertTrue(os.path.samefile(record.read_text(encoding="utf-8").strip(), self.temp / "one"))


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
