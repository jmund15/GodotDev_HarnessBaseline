"""Proofs for godot_run_script_guard: `mcp__godot__run_script` is denied a script that starts or kills a process,
opens the host shell, or deletes or overwrites files, and nothing else.

Decision cases call the hook's `main()` in process with a PreToolUse payload cut from a recorded
`mcp__godot__run_script` call (`fixtures/godot_run_script_guard/recorded_payload.json`); one case spawns the
registered command.
"""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

import _hook_call

TESTS = Path(__file__).resolve().parent
HOOK = TESTS.parent / "hooks" / "godot_run_script_guard.py"
RECORDED = json.loads((TESTS / "fixtures" / "godot_run_script_guard" / "recorded_payload.json").read_text(encoding="utf-8"))
HOME = "rules/godot_files.md"

DENIED = ('OS.execute("cmd", ["/c", "echo"], [])', 'OS.execute_with_pipe("x", [])', 'OS.create_process("x", [])',
          "OS.create_instance([])", 'OS.shell_open("https://example.com")', "OS.kill(1234)",
          'OS.move_to_trash("C:/x")', 'DirAccess.remove_absolute("user://a")', 'dir.remove("a.txt")',
          'DirAccess.rename_absolute("user://a", "user://b")', 'FileAccess.open("res://a.cs", FileAccess.WRITE)',
          'FileAccess.open("res://a.cs", FileAccess.READ_WRITE)', 'ResourceSaver.save(res, "res://a.tres")',
          "ProjectSettings.save()")

# Nothing here loses what git cannot give back.
ALLOWED = ('var v = str_to_var("1")', 'ConfigFile.new().parse("[a]")', "var r = load(path)", "var e = Expression.new()",
           'var f = FileAccess.open("res://a.cs", FileAccess.READ)', "var n = OS.get_name()", "node.set_script(null)",
           "scene_tree.root.remove_child(node)", "items.remove_at(0)")


def script(body):
    return "extends RefCounted\nfunc execute(scene_tree: SceneTree) -> Variant:\n\t" + body + "\n\treturn null\n"


def payload(source=None, tool_input=None, tool_name="mcp__godot__run_script"):
    data = copy.deepcopy(RECORDED)
    data["tool_name"] = tool_name
    if tool_input is not None:
        data["tool_input"] = tool_input
    elif source is not None:
        data["tool_input"] = {"script": source}
    return data


class GodotRunScriptGuardTests(unittest.TestCase):
    def decide(self, data):
        code, _out, err, output = _hook_call.call(HOOK, data)
        self.assertNotIn("Traceback", err)
        self.assertIn(code, (0, 2), err)
        return output.get("permissionDecision", "allow"), output.get("permissionDecisionReason", "")

    def test_each_unrecoverable_call_is_denied_with_its_home(self):
        for body in DENIED:
            with self.subTest(body):
                decision, reason = self.decide(payload(script(body)))
                self.assertEqual("deny", decision)
                self.assertIn(HOME, reason)

    def test_the_rest_is_allowed(self):
        for body in ALLOWED:
            with self.subTest(body):
                self.assertEqual("allow", self.decide(payload(script(body)))[0])

    def test_recorded_scene_tree_script_is_allowed(self):
        self.assertEqual("allow", self.decide(payload())[0])

    def test_recorded_script_with_a_planted_exec_is_denied(self):
        source = RECORDED["tool_input"]["script"].replace("\treturn out", '\tOS.execute("calc", [])\n\treturn out')
        self.assertEqual("deny", self.decide(payload(source))[0])

    def test_adjacent_tool_passes(self):
        decision, _ = self.decide(payload(tool_input={"script": script('OS.execute("x", [])')},
                                          tool_name="mcp__godot__run_project"))
        self.assertEqual("allow", decision)

    def test_unreadable_call_is_denied(self):
        for name, data in (("no script", payload(tool_input={})),
                           ("script not a string", payload(tool_input={"script": ["OS.execute"]})),
                           ("not json", "{not json")):
            with self.subTest(name):
                self.assertEqual("deny", self.decide(data)[0])

    def test_registered_command_runs_and_denies(self):
        done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload(script('OS.kill(1)'))),
                              text=True, capture_output=True)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(0, done.returncode, done.stderr)
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual("deny", out["permissionDecision"])


if __name__ == "__main__":
    unittest.main()
