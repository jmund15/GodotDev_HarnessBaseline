"""PreToolUse guard: the runtime MCP tools start the engine only on an imported project, and the bridge only ever
targets a linked worktree.

The MCP server's own import builds nothing and takes no checkout lock, so `run_project`, `render_movie`, `validate`,
`get_scene_tree`, `get_node_properties` and `get_node_signals` are denied on a project changed since its last import
(`scripts/engine_import.py --check`), with the command that imports it. The guard imports nothing: a build and an
import do not fit a hook's time.

`mcp__godot__run_project` (godot-mcp-runtime; spawned or `attach: true`) writes an `[autoload] McpBridge` line
into the target's project.godot; the bridge removes it at `stop_project`, when the game exits or when its
connection drops. `mcp__godot__render_movie` runs the project's game in a second Godot process and may first
rewrite the target's project.godot (a stranded bridge line) and .gitignore. While such a write or run is in the
shared main checkout it reaches peer sessions' test runs and commits, so a call whose `projectPath` resolves to a
main worktree (git-dir equal to git-common-dir) is denied. A linked worktree passes. A missing or unreadable path, or a git probe that fails or times out,
is denied (fail closed). The headless reads meet the import check only. Home: rules/godot_files.md §MCP tools. Proof: tests/test_runtime_mcp_worktree_guard.py.
"""
import json
import os
import sys

HOOKS = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HOOKS, "..", "scripts"))
sys.path[:0] = [HOOKS, SCRIPTS]
from _checkout_root import git_dirs  # noqa: E402

BRIDGE = {"mcp__godot__run_project", "mcp__godot__render_movie"}
HEADLESS_READS = {"mcp__godot__get_scene_tree", "mcp__godot__get_node_properties", "mcp__godot__get_node_signals",
                  "mcp__godot__validate"}
FIX = ("run the MCP bridge in a linked worktree: create one under .claude/worktrees/ "
       "(git worktree add --detach .claude/worktrees/<name>) and pass its path as projectPath. "
       "The bridge or movie run writes into the target's project.godot while the game runs "
       "(rules/godot_files.md §MCP tools).")


def not_imported(path, runs_code):
    """The deny for a project the engine would open out of step with its files, else None."""
    import engine_import  # here, so an importer that cannot load denies through main() rather than crash open
    line = engine_import.current(path, code_current=runs_code)
    if line in ("IMPORT=CURRENT", "IMPORT=NO_PROJECT"):
        return None
    path, scripts = os.path.abspath(path).replace("\\", "/"), SCRIPTS.replace("\\", "/")
    return (f"'{path}' is not imported as it stands ({line}) and the MCP server's own import does not build it; run "
            f'pwsh -NoProfile -File "{scripts}/engine_run.ps1" -Exec -Repo "{path}" python3 "{scripts}/engine_import.py" '
            f'"{path}" --require-import --code-current --timeout 360 --wait 360, then retry this call (rules/godot_files.md §MCP tools).')


def verdict(payload):
    tool = payload.get("tool_name")
    if tool not in BRIDGE | HEADLESS_READS:
        return None
    raw = (payload.get("tool_input") or {}).get("projectPath")
    if not isinstance(raw, str) or not raw.strip():
        return "projectPath is missing; " + FIX
    base = payload.get("cwd") or os.getcwd()
    path = os.path.normpath(os.path.join(base, raw))
    if not os.path.isdir(path):
        return f"projectPath '{raw}' is not a readable directory; " + FIX
    if tool in HEADLESS_READS:
        return not_imported(path, runs_code=False)
    dirs = git_dirs(path)
    if dirs is None:
        return f"projectPath '{raw}' is not inside a git worktree; " + FIX
    if dirs[0] == dirs[1]:
        return f"projectPath '{raw}' is a main checkout that other sessions share; " + FIX
    return not_imported(path, runs_code=True)


def main():
    try:
        payload = json.load(sys.stdin)
        reason = verdict(payload) if isinstance(payload, dict) else None
    except Exception as exc:
        reason = f"guard could not read the call ({exc}); " + FIX
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
