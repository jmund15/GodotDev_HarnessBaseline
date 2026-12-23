"""PreToolUse floor guard: `mcp__godot__run_script` never loses what git cannot give back.

run_script runs agent-written GDScript inside the game with the user's permissions, beside the shell guards that
judge every Bash call. A few plain patterns over the script text refuse starting or killing a process, opening the
host shell, and deleting or overwriting files. A comment or string that names such a call is refused too, and an
alias (`var f = OS; f.execute(...)`) passes: an accident guard, not a sandbox (rules/harness_tooling.md).

Class: floor. A payload it cannot read is denied. Home: rules/godot_files.md §MCP tools.
Proof: tests/test_godot_run_script_guard.py.
"""
import json
import re
import sys

HOME = "rules/godot_files.md §MCP tools"
NEXT = ("Rewrite the script to act only through scene_tree (node properties and direct method calls), "
        "and run OS-level and file work through Bash, where the shell guards judge it.")
LOSS = re.compile(
    r"\bOS\s*\.\s*(?:execute\w*|create_process|create_instance|shell_open|kill|move_to_trash)\b"
    r"|\.\s*(?:remove|remove_absolute|rename|rename_absolute)\s*\("
    r"|\bFileAccess\s*\.\s*(?:WRITE|READ_WRITE|WRITE_READ)\b"
    r"|\b(?:ResourceSaver|ProjectSettings)\s*\.\s*save\w*")


def verdict(payload):
    if payload.get("tool_name") != "mcp__godot__run_script":
        return None
    source = (payload.get("tool_input") or {}).get("script")
    if not isinstance(source, str):
        return f"run_script carries no readable script, so this guard cannot scan it ({HOME}). {NEXT}"
    hits = [match.group().strip(".( ") for match in LOSS.finditer(source)]
    if not hits:
        return None
    return (f"run_script would start or kill a process, open the host shell, or delete or overwrite files ({HOME}): "
            + ", ".join(dict.fromkeys(hits)) + ". " + NEXT)


def main():
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("the payload is not a JSON object")
        reason = verdict(payload)
    except Exception as exc:
        reason = f"the run_script guard could not read the call ({exc}) ({HOME}). {NEXT}"
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
