"""Real hook-payload proofs for runtime_mcp_worktree_guard: the MCP bridge only targets a linked worktree."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks/runtime_mcp_worktree_guard.py"


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


class RuntimeMcpWorktreeGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        cls.main = root / "main"
        cls.main.mkdir()
        _git(cls.main, "init", "-q")
        _git(cls.main, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "seed")
        cls.linked = root / "linked"
        _git(cls.main, "worktree", "add", "-q", "--detach", str(cls.linked))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def decide(self, tool, tool_input, cwd=None):
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.main)}
        result = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True,
                                capture_output=True)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(0, result.returncode, result.stderr)
        data = json.loads(result.stdout) if result.stdout.strip() else {}
        out = data.get("hookSpecificOutput", {})
        return out.get("permissionDecision", "allow"), out.get("permissionDecisionReason", "")

    def test_main_checkout_is_denied_with_the_fix(self):
        decision, reason = self.decide("mcp__godot__run_project", {"projectPath": str(self.main)})
        self.assertEqual("deny", decision)
        self.assertIn("linked worktree", reason)
        self.assertIn(".claude/worktrees/", reason)
        self.assertIn("rules/godot_files.md", reason)
        self.assertNotIn("whole session", reason)

    def test_attach_mode_on_main_checkout_is_denied(self):
        decision, _ = self.decide("mcp__godot__run_project", {"projectPath": str(self.main), "attach": True})
        self.assertEqual("deny", decision)

    def test_render_movie_on_main_checkout_is_denied(self):
        decision, _ = self.decide("mcp__godot__render_movie", {"projectPath": str(self.main)})
        self.assertEqual("deny", decision)
        decision, _ = self.decide("mcp__godot__render_movie", {"projectPath": str(self.linked)})
        self.assertEqual("allow", decision)

    def test_linked_worktree_is_allowed(self):
        decision, _ = self.decide("mcp__godot__run_project", {"projectPath": str(self.linked)})
        self.assertEqual("allow", decision)

    def test_relative_path_resolves_against_payload_cwd(self):
        decision, _ = self.decide("mcp__godot__run_project", {"projectPath": "."}, cwd=self.main)
        self.assertEqual("deny", decision)
        decision, _ = self.decide("mcp__godot__run_project", {"projectPath": "."}, cwd=self.linked)
        self.assertEqual("allow", decision)

    def test_missing_or_unreadable_path_is_denied(self):
        decision, _ = self.decide("mcp__godot__run_project", {"projectPath": str(self.main / "nope")})
        self.assertEqual("deny", decision)
        decision, _ = self.decide("mcp__godot__run_project", {})
        self.assertEqual("deny", decision)

    def test_directory_outside_git_is_denied(self):
        plain = Path(self.temp.name) / "plain"
        plain.mkdir(exist_ok=True)
        decision, reason = self.decide("mcp__godot__run_project", {"projectPath": str(plain)})
        self.assertEqual("deny", decision)
        self.assertIn("not inside a git worktree", reason)

    def project(self, name, linked=True, stamped=False):
        """A worktree (or a main checkout) holding a project.godot, imported when `stamped`."""
        folder = Path(tempfile.mkdtemp(prefix=name, dir=self.temp.name)) / name
        if linked:
            _git(self.main, "worktree", "add", "-q", "--detach", str(folder))
        else:
            folder.mkdir()
            _git(folder, "init", "-q")
        (folder / "project.godot").write_text("", encoding="utf-8")
        (folder / ".gitignore").write_text(".godot/\n", encoding="utf-8")
        if stamped:
            self.stamp(folder)
        return folder

    @staticmethod
    def stamp(folder):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import engine_import as e; "
                "from pathlib import Path; stamp = Path(sys.argv[2]) / e.STAMP; "
                "stamp.parent.mkdir(parents=True); stamp.write_text(e._scan(sys.argv[2])[0])")
        subprocess.run([sys.executable, "-c", code, str(HOOK.parents[1] / "scripts"), str(folder)], check=True)

    def test_a_stale_project_is_denied_with_the_import_command(self):
        stale = self.project("stale")
        for tool in ("mcp__godot__run_project", "mcp__godot__render_movie", "mcp__godot__get_scene_tree",
                     "mcp__godot__get_node_properties", "mcp__godot__get_node_signals", "mcp__godot__validate"):
            decision, reason = self.decide(tool, {"projectPath": str(stale)})
            self.assertEqual("deny", decision, tool)
            for token in ("engine_run.ps1", "-Exec", "engine_import.py", "--require-import", stale.as_posix()):
                self.assertIn(token, reason)
        self.assertFalse((stale / ".godot").exists(), "the guard imports nothing")

    def test_an_imported_project_passes(self):
        ready = self.project("ready", stamped=True)
        for tool in ("mcp__godot__run_project", "mcp__godot__get_scene_tree"):
            self.assertEqual("allow", self.decide(tool, {"projectPath": str(ready)})[0], tool)

    def test_code_newer_than_its_build_stops_a_run_and_not_a_scene_read(self):
        ready = self.project("edited")
        (ready / "Game.csproj").write_text("<Project/>", encoding="utf-8")
        self.stamp(ready)
        decision, reason = self.decide("mcp__godot__run_project", {"projectPath": str(ready)})
        self.assertEqual("deny", decision, "no assembly holds the code yet")
        self.assertIn("--code-current", reason)
        self.assertEqual("allow", self.decide("mcp__godot__get_scene_tree", {"projectPath": str(ready)})[0])

    def test_a_scene_read_is_not_held_to_the_linked_worktree_rule(self):
        ready = self.project("own", linked=False, stamped=True)
        self.assertEqual("allow", self.decide("mcp__godot__get_scene_tree", {"projectPath": str(ready)})[0])
        self.assertEqual("deny", self.decide("mcp__godot__run_project", {"projectPath": str(ready)})[0])

    def test_the_settings_route_every_engine_starting_tool_here(self):
        for name in ("settings.json", "settings.godot.json"):
            if name == "settings.json" and not (HOOK.parents[1] / name).exists():
                continue  # the shared template ships only the layer file it is composed from
            settings = json.loads((HOOK.parents[1] / name).read_text(encoding="utf-8"))
            matched = [tool for entry in settings["hooks"]["PreToolUse"]
                       if "runtime_mcp_worktree_guard" in json.dumps(entry["hooks"])
                       for tool in entry["matcher"].split("|")]
            self.assertEqual(sorted("mcp__godot__" + t for t in ("get_node_properties", "get_node_signals",
                             "get_scene_tree", "render_movie", "run_project", "validate")), sorted(matched), name)

    def test_an_importer_that_cannot_load_denies(self):
        hooks = Path(self.temp.name) / "lone" / "hooks"
        hooks.mkdir(parents=True)
        for module in HOOK.parent.glob("*.py"):  # the hooks alone: no scripts folder, so no importer
            shutil.copy(module, hooks / module.name)
        payload = {"tool_name": "mcp__godot__get_scene_tree", "tool_input": {"projectPath": str(self.linked)}}
        done = subprocess.run([sys.executable, str(hooks / HOOK.name)], input=json.dumps(payload), text=True,
                              capture_output=True)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual("deny", json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"])

    def test_other_tools_pass(self):
        decision, _ = self.decide("mcp__godot__check_project", {"projectPath": str(self.main)})
        self.assertEqual("allow", decision)


if __name__ == "__main__":
    unittest.main()
