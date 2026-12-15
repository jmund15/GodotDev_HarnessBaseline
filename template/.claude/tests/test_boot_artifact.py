"""Proof for tools/boot_artifact.py.

The tool's decisions run in process on planted facts: the tree digest, the checkout root and the log
groups are the reads of the world, planted per case, and every rule the tool owns (hit or miss, the
digest refusal, scene resolution, the slug, staleness, the advice) runs on them. The reads keep live
cases, one per boundary: the real pwsh tree digest, the real git source listing, the real log analyzer,
the real `main_checkout` on a non-repository, and one spawned run of the registered command.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOOL = ROOT / ".claude" / "tools" / "boot_artifact.py"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / ".claude" / "scripts"))
from _hook_call import run_main  # noqa: E402
from _git_fixture import commit_all, init_repo  # noqa: E402

_spec = importlib.util.spec_from_file_location("boot_artifact_under_test", TOOL)
boot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(boot)
REAL_MAIN_CHECKOUT = boot.main_checkout

MAIN_SCENE = "res://Global/Lifecycle/boot.tscn"
SCENE = "res://Playtest/Scenarios/halo_weaver.tscn"
LOG_TEXT = "ERROR: Missing resource x.tres\nERROR: Missing resource y.tres\n"
GROUPS = {"counts": {"errors": 2, "warnings": 0}, "rows": []}
SLUG = "Playtest_Scenarios_halo_weaver"


def run(*argv: str):
    """`boot_artifact.py <argv>` in this process: (exit code, stdout, stderr) as the spawned tool gives them."""
    done = run_main(boot, list(argv), script=True)
    return done.returncode, done.stdout, done.stderr


class Base(unittest.TestCase):
    """A checkout folder and an artifact root, with the three world reads planted per case."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="boot_artifact_")
        self.addCleanup(self._tmp.cleanup)
        self.d = Path(self._tmp.name)
        self.repo = self.d / "repo"
        self.repo.mkdir()
        self.main = self.d / "main"
        self.main.mkdir()
        self.digest = "a" * 40
        self.head = "b" * 40
        self.sources = ["Game.cs"]
        self.groups = GROUPS
        self.write_project()
        self.write("Game.cs", "class Game {}\n")
        self.build()
        self.log = self.d / "boot.log"
        self.log.write_text(LOG_TEXT, encoding="utf-8")
        after_build = self.assembly().stat().st_mtime + 5
        os.utime(self.log, (after_build, after_build))
        self.addCleanup(patch.stopall)
        patch.object(boot, "tree_digest", lambda _checkout: (self.digest, self.head)).start()
        patch.object(boot, "main_checkout", lambda _checkout: self.main).start()
        patch.object(boot, "log_groups", lambda _log: self.groups).start()
        patch.object(boot, "source_files", lambda _checkout: list(self.sources)).start()

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def write_project(self, assembly="Game", main_scene=MAIN_SCENE):
        text = '[application]\nrun/main_scene="%s"\n' % main_scene
        if assembly:
            text += '\n[dotnet]\nproject/assembly_name="%s"\n' % assembly
        (self.repo / "project.godot").write_text(text, encoding="utf-8")

    def assembly(self) -> Path:
        return self.repo / ".godot" / "mono" / "temp" / "bin" / "Debug" / "Game.dll"

    def build(self, offset=10.0):
        dll = self.assembly()
        dll.parent.mkdir(parents=True, exist_ok=True)
        dll.write_bytes(b"dll")
        stamp = (self.repo / "Game.cs").stat().st_mtime + offset
        os.utime(dll, (stamp, stamp))

    def stamp(self, rel, when: float):
        os.utime(self.repo / rel, (when, when))

    def record(self, *extra, scene=SCENE, verdict="BOOTED", log=None):
        return run("record", "--path", str(self.repo), "--scene", scene, "--log", str(log or self.log),
                   "--verdict", verdict, *extra)

    def lookup(self, scene=SCENE):
        return run("lookup", "--path", str(self.repo), "--scene", scene)

    def artifacts(self):
        root = self.main / ".claude" / "scratch" / "boot"
        return sorted(p for p in root.rglob("*.json")) if root.exists() else []


class RecordAndLookup(Base):
    def test_record_then_lookup_hits(self):
        code, _out, err = self.record()
        self.assertEqual(code, 0, err)
        art = json.loads(self.lookup()[1])
        self.assertEqual((art["scene"], art["verdict"]), (SCENE, "BOOTED"))
        self.assertEqual((art["digest"], art["head"]), (self.digest, self.head))
        self.assertEqual(Path(art["log"]).read_text(encoding="utf-8"), LOG_TEXT)
        self.assertEqual(Path(art["log"]).parent.name, self.digest)
        self.assertEqual(art["groups"], GROUPS)
        self.assertIsNone(art["base"])
        self.assertIsNone(art["correlated"])
        self.assertTrue(art["recordedAt"])

    def test_a_digest_the_tree_no_longer_has_is_a_miss(self):
        self.assertEqual(self.record()[0], 0)
        self.digest = "c" * 40
        miss = self.lookup()
        self.assertEqual(miss[0], 1, miss)
        self.assertTrue(miss[1].startswith("none: digest=" + "c" * 40 + " scene=" + SCENE), miss[1])

    def test_record_refuses_a_tree_that_changed_since_the_digest_the_boot_started_from(self):
        started = self.lookup()[1].split("digest=")[1].split()[0]
        self.digest = "d" * 40
        refused = self.record("--digest", started)
        self.assertEqual(refused[0], 2, refused)
        self.assertIn("changed since", refused[2])
        self.assertEqual(self.artifacts(), [])
        self.assertEqual(self.record("--digest", "d" * 40)[0], 0)
        self.assertEqual(self.lookup()[0], 0)

    def test_other_scene_misses(self):
        self.record()
        self.assertEqual(self.lookup("res://Playtest/Scenarios/other.tscn")[0], 1)

    def test_slug_colliding_scene_misses(self):
        self.assertEqual(self.record(scene="res://a/b_c.tscn")[0], 0)
        self.assertEqual(self.lookup("res://a/b_c.tscn")[0], 0)
        self.assertEqual(self.lookup("res://a_b/c.tscn")[0], 1)

    def test_deleted_log_misses(self):
        self.record()
        Path(json.loads(self.lookup()[1])["log"]).unlink()
        self.assertEqual(self.lookup()[0], 1)

    def test_main_spellings_share_one_key(self):
        self.assertEqual(self.record(scene="main")[0], 0)
        by_path = self.lookup(MAIN_SCENE)
        self.assertEqual(by_path[0], 0, by_path)
        self.assertEqual(json.loads(by_path[1])["scene"], MAIN_SCENE)
        self.assertEqual(self.lookup("main")[0], 0)

    def test_correlated_stores_base(self):
        corr = self.d / "corr.json"
        corr.write_text(json.dumps({"rows": [1, 2]}), encoding="utf-8")
        self.assertEqual(self.record("--base", "abc123", "--correlated", str(corr))[0], 0)
        art = json.loads(self.lookup()[1])
        self.assertEqual((art["base"], art["correlated"]), ("abc123", {"rows": [1, 2]}))

    def test_failed_verdicts_are_recorded_and_bad_verdict_rejected(self):
        self.assertEqual(self.record(verdict="LAUNCH_FAILED")[0], 0)
        self.assertEqual(json.loads(self.lookup()[1])["verdict"], "LAUNCH_FAILED")
        refused = self.record(verdict="MAYBE")
        self.assertEqual(refused[0], 2, refused)
        self.assertIn("--verdict", refused[2])

    def test_a_missing_log_is_refused(self):
        refused = self.record(log=self.d / "absent.log")
        self.assertEqual(refused[0], 2, refused)
        self.assertIn("log not found", refused[2])
        self.assertEqual(self.artifacts(), [])

    def test_a_record_with_an_unreadable_correlated_file_refuses_without_boot_advice(self):
        bad = self.record("--correlated", str(self.d / "missing.json"))
        self.assertEqual(bad[0], 2, bad)
        self.assertIn("--correlated", bad[2])
        self.assertNotIn("boot the scene", bad[2])


class BuildState(Base):
    def test_record_refuses_a_build_older_than_the_newest_source(self):
        self.write("Game.cs", "class Game {}\n")
        self.stamp("Game.cs", self.assembly().stat().st_mtime + 10)
        refused = self.record()
        self.assertNotEqual(refused[0], 0, refused)
        self.assertIn("stale build", refused[2])
        self.assertEqual(self.artifacts(), [])

    def test_record_refuses_a_build_rebuilt_after_the_boot_wrote_its_log(self):
        os.utime(self.log, (self.assembly().stat().st_mtime - 1e6, self.assembly().stat().st_mtime - 1e6))
        refused = self.record()
        self.assertNotEqual(refused[0], 0, refused)
        self.assertIn("rebuilt after", refused[2])
        self.assertEqual(self.artifacts(), [])

    def test_record_refuses_an_untracked_source_newer_than_the_build(self):
        self.sources = ["Game.cs", "New.cs"]
        self.write("New.cs", "class New {}\n")
        self.stamp("New.cs", self.assembly().stat().st_mtime + 10)
        refused = self.record()
        self.assertNotEqual(refused[0], 0, refused)
        self.assertIn("stale build", refused[2])

    def test_record_refuses_when_no_assembly_is_built(self):
        self.assembly().unlink()
        refused = self.record()
        self.assertNotEqual(refused[0], 0, refused)
        self.assertIn("no built assembly", refused[2])

    def test_record_refuses_a_project_that_names_no_assembly(self):
        self.write_project(assembly=None)
        refused = self.record()
        self.assertEqual(refused[0], 2, refused)
        self.assertIn("assembly_name", refused[2])

    def test_lookup_treats_a_stale_build_record_as_absent(self):
        self.assertEqual(self.record()[0], 0)
        art = json.loads(self.lookup()[1])
        json_path = Path(art["log"]).with_suffix(".json")
        art["build"]["assemblyMtime"] = art["build"]["newestSourceMtime"] - 1
        json_path.write_text(json.dumps(art), encoding="utf-8")
        self.assertEqual(self.lookup()[0], 1)
        del art["build"]
        json_path.write_text(json.dumps(art), encoding="utf-8")
        self.assertEqual(self.lookup()[0], 1)

    def test_a_non_repository_is_refused_and_writes_nothing(self):
        plain = self.d / "plain"
        plain.mkdir()
        patch.object(boot, "main_checkout", REAL_MAIN_CHECKOUT).start()
        miss = run("lookup", "--path", str(plain), "--scene", SCENE)
        rec = run("record", "--path", str(plain), "--scene", SCENE, "--log", str(self.log), "--verdict", "BOOTED")
        self.assertEqual(miss[0], 2, miss)
        self.assertIn("boot the scene", miss[2])
        self.assertEqual(rec[0], 2, rec)
        self.assertNotIn("boot the scene", rec[2])
        self.assertFalse((plain / ".claude").exists())


class RealBoundaries(unittest.TestCase):
    """The reads of the world, driven for real: pwsh TreeDigest, git ls-files, the log analyzer, and the
    registered command as a spawned process."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="boot_artifact_live_")
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        init_repo(self.repo)
        (self.repo / "project.godot").write_text(
            '[application]\nrun/main_scene="%s"\n\n[dotnet]\nproject/assembly_name="Game"\n' % MAIN_SCENE,
            encoding="utf-8")
        (self.repo / ".gitignore").write_text(".godot/\n", encoding="utf-8")
        (self.repo / "Game.cs").write_text("class Game {}\n", encoding="utf-8")
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "note.md").write_text("a\n", encoding="utf-8")
        commit_all(self.repo, "init")
        dll = self.repo / ".godot" / "mono" / "temp" / "bin" / "Debug" / "Game.dll"
        dll.parent.mkdir(parents=True)
        dll.write_bytes(b"dll")
        stamp = (self.repo / "Game.cs").stat().st_mtime + 10.0
        os.utime(dll, (stamp, stamp))

    def test_the_real_tree_digest_reads_the_tree_and_excludes_claude_edits(self):
        digest, head = boot.tree_digest(self.repo)
        self.assertEqual(len(digest), 40, digest)
        self.assertEqual(len(head), 40, head)
        (self.repo / ".claude" / "note.md").write_text("b\n", encoding="utf-8")
        self.assertEqual(boot.tree_digest(self.repo), (digest, head))
        (self.repo / "Game.cs").write_text("class Game { int x; }\n", encoding="utf-8")
        self.assertNotEqual(boot.tree_digest(self.repo)[0], digest)

    def test_the_real_source_listing_and_log_analyzer(self):
        self.assertIn("Game.cs", boot.source_files(self.repo))
        log = Path(self._tmp.name) / "boot.log"
        log.write_text(LOG_TEXT, encoding="utf-8")
        self.assertEqual(boot.log_groups(log)["counts"]["errors"], 2)

    def test_the_registered_command_records_and_looks_up(self):
        log = Path(self._tmp.name) / "boot.log"
        log.write_text(LOG_TEXT, encoding="utf-8")
        dll = self.repo / ".godot" / "mono" / "temp" / "bin" / "Debug" / "Game.dll"
        os.utime(log, (dll.stat().st_mtime + 5, dll.stat().st_mtime + 5))
        rec = subprocess.run([sys.executable, str(TOOL), "record", "--path", str(self.repo), "--scene", SCENE,
                              "--log", str(log), "--verdict", "BOOTED"], capture_output=True, text=True)
        self.assertEqual(rec.returncode, 0, rec.stderr)
        hit = subprocess.run([sys.executable, str(TOOL), "lookup", "--path", str(self.repo), "--scene", SCENE],
                             capture_output=True, text=True)
        self.assertEqual(hit.returncode, 0, hit.stdout + hit.stderr)
        self.assertEqual(json.loads(hit.stdout)["scene"], SCENE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
