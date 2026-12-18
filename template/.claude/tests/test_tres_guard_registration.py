"""The .tres loss guards are registered with the arguments that make them scan and repair the working tree.

Bare, `tres_script_strip_guard.py` checks only a commit range (`standalone`), so a stripped script binding in the
working tree goes unseen. The harness v2 cutover registered both guards bare (cb08c9e55); v1 carries the arguments in
the composed `settings.json`. Each guard must run at SessionStart and before each MCP tool that runs the project's
game (`mcp__godot__run_project`, `mcp__godot__render_movie`) with its working-tree arguments. The settings read are
the composed file, or in the template (which ships only the inputs) their composition.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _settings_probe  # noqa: E402

SETTINGS = Path(_settings_probe.settings_path(Path(__file__).resolve().parents[1]))
REQUIRED = {
    "tres_script_strip_guard.py": ("--worktree", "--editor-check", "--repair-inplace"),
    "tres_nullstrip_guard.py": ("--worktree",),
}
EVENTS = (("SessionStart", None), ("PreToolUse", "mcp__godot__run_project|mcp__godot__render_movie"))
PAIRS = [(guard, arg) for guard, args in sorted(REQUIRED.items()) for arg in args]


def registrations(settings_text):
    found = {}
    for event, blocks in json.loads(settings_text).get("hooks", {}).items():
        for block in blocks:
            for hook in block.get("hooks", []):
                for guard in REQUIRED:
                    if guard in hook.get("command", ""):
                        found.setdefault((event, block.get("matcher"), guard), []).append(hook["command"])
    return found


def missing_arguments(settings_text):
    found = registrations(settings_text)
    gaps = []
    for event, matcher in EVENTS:
        for guard, args in REQUIRED.items():
            commands = found.get((event, matcher, guard))
            if not commands:
                gaps.append((event, guard, "not registered"))
                continue
            for command in commands:
                tokens = command.split()
                gaps.extend((event, guard, a) for a in args if a not in tokens)
    return gaps


def without_argument(settings_text, guard, argument):
    """The settings with `argument` removed from every command that runs `guard`."""
    settings = json.loads(settings_text)
    for blocks in settings["hooks"].values():
        for block in blocks:
            for hook in block["hooks"]:
                if guard in hook.get("command", ""):
                    hook["command"] = " ".join(t for t in hook["command"].split() if t != argument)
    return json.dumps(settings)


def test_live_settings_register_each_guard_with_its_worktree_arguments():
    gaps = missing_arguments(SETTINGS.read_text(encoding="utf-8"))
    assert gaps == [], gaps


@pytest.mark.parametrize(("guard", "argument"), PAIRS)
def test_dropping_one_argument_from_the_live_settings_is_caught(guard, argument):
    gaps = missing_arguments(without_argument(SETTINGS.read_text(encoding="utf-8"), guard, argument))
    assert {g[1:] for g in gaps} == {(guard, argument)}
    assert {g[0] for g in gaps} == {event for event, _ in EVENTS}


@pytest.mark.parametrize("guard", sorted(REQUIRED))
def test_a_bare_registration_is_caught(guard):
    bare = {"hooks": {event: [{"matcher": m, "hooks": [{"type": "command",
            "command": f'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/{g}"' + ("" if g == guard else " " + " ".join(a))}]}
            for g, a in REQUIRED.items()] for event, m in EVENTS}}
    gaps = missing_arguments(json.dumps(bare))
    assert gaps and all(g[1] == guard for g in gaps)
