"""Proofs for godot_run_script_guard: `mcp__godot__run_script` is denied the GDScript primitives godot-mcp-runtime
3.8.0 refused as Tier 1, and none of the scripts it ran under GODOT_MCP_DISABLE_ELICITATION.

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

# One planted call per Tier 1 rule in godot-mcp-runtime 3.8.0 dist/utils/run-script-policy.js.
TIER1 = {
    "OS.execute": 'OS.execute("cmd", ["/c", "echo"], [])',
    "OS.create_process": 'OS.create_process("x", [])',
    "OS.execute_with_pipe": 'OS.execute_with_pipe("x", [])',
    "OS.shell_open": 'OS.shell_open("https://example.com")',
    "OS.kill": "OS.kill(1234)",
    "OS.set_environment": 'OS.set_environment("A", "b")',
    "OS.unset_environment": 'OS.unset_environment("A")',
    "OS.set_restart_on_exit": "OS.set_restart_on_exit(true)",
    "ProjectSettings.load_resource_pack": 'ProjectSettings.load_resource_pack("user://x.pck")',
    "ProjectSettings.save": "ProjectSettings.save()",
    "ProjectSettings.save_custom": 'ProjectSettings.save_custom("user://p.godot")',
    "Engine.get_singleton": 'var s = Engine.get_singleton("X")',
    "Engine.register_singleton": 'Engine.register_singleton("X", self)',
    "Engine.register_script_language": "Engine.register_script_language(null)",
    "ClassDB.instantiate": 'var o = ClassDB.instantiate("Node")',
    "ClassDB.class_call_static": 'ClassDB.class_call_static("OS", "get_name")',
    "Object.set_script": "Object.set_script(null)",
    "Node.set_script": "Node.set_script(null)",
    "Callable": 'var c = Callable(scene_tree, "quit")',
    "Expression": "var e = Expression.new()",
    "str_to_var": 'var v = str_to_var("1")',
    "bytes_to_var_with_objects": "var v = bytes_to_var_with_objects(PackedByteArray())",
    "ConfigFile.load": 'ConfigFile.load("user://c.cfg")',
    "ConfigFile.load_encrypted": 'ConfigFile.load_encrypted("user://c.cfg", PackedByteArray())',
    "ConfigFile.parse": 'ConfigFile.parse("[a]")',
    "load(non-literal)": "var r = load(path)",
    "preload(non-literal)": 'var r = preload("res://" + name)',
    "ResourceLoader.load(non-literal)": "var r = ResourceLoader.load(p)",
    "Object.call(non-literal)": "Object.call(m)",
    "Object.callv(non-literal)": "Object.callv(m, [])",
    "OS.call(non-literal)": 'OS.call(m, "x")',
    "Engine.call(non-literal)": "Engine.call(m)",
    "ClassDB.call(non-literal)": "ClassDB.call(m)",
    "ProjectSettings.call(non-literal)": "ProjectSettings.call(m)",
    # spellings GDScript reads as one member chain; 3.8.0 joined all but the line continuation
    "space before dot": 'OS .execute("x", [])',
    "newline after dot": 'OS.\n\t\texecute("x", [])',
    "line continuation": 'OS\\\n\t.execute("x", [])',
    "chain past the method": 'OS.execute.bind("x")',
}

# What 3.8.0 ran under GODOT_MCP_DISABLE_ELICITATION=true: Tier 2 and 3, mentions, and plain scene-tree code.
ALLOWED = {
    "comment": '# OS.execute("x", []) is not called here',
    "string": 'var s = "OS.execute(x)"',
    "triple string": '"""\n\tOS.execute("x", [])\n\t"""',
    "string name": 'var s = ^"OS.execute"',
    "FileAccess write (Tier 2)": 'var f = FileAccess.open("user://a.txt", FileAccess.WRITE)',
    "HTTPRequest (Tier 2)": "var h = HTTPRequest.new()",
    "bare set_script (Tier 2)": "set_script(null)",
    "ResourceSaver.save (Tier 2)": 'ResourceSaver.save(res, "user://a.tres")',
    "DirAccess.remove_absolute (Tier 2)": 'DirAccess.remove_absolute("user://a")',
    "non-literal call on a node (Tier 2)": "scene_tree.root.call(method_name)",
    "literal load (Tier 3)": 'var r = load("res://a.tscn")',
    "literal OS.call (Tier 3)": 'OS.call("get_name")',
    "OS.alert (Tier 3)": 'OS.alert("hi")',
    "load with no argument": "var r = load()",
    "Engine property": "Engine.time_scale = 1.0",
    "OS read": "var n = OS.get_name()",
    "receiver-typed set_script": "node.set_script(null)",
}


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

    def test_each_tier1_primitive_is_denied_with_its_home(self):
        for name, body in TIER1.items():
            with self.subTest(name):
                decision, reason = self.decide(payload(script(body)))
                self.assertEqual("deny", decision)
                self.assertIn(HOME, reason)

    def test_every_finding_is_named_in_one_deny(self):
        decision, reason = self.decide(payload(script('OS.execute("x", [])\n\tvar e = Expression.new()')))
        self.assertEqual("deny", decision)
        self.assertIn("OS.execute", reason)
        self.assertIn("Expression", reason)

    def test_what_3_8_ran_is_allowed(self):
        for name, body in ALLOWED.items():
            with self.subTest(name):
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
                              text=True, capture_output=True, timeout=60)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(0, done.returncode, done.stderr)
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual("deny", out["permissionDecision"])


if __name__ == "__main__":
    unittest.main()
