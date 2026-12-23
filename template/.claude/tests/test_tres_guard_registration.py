"""The script-strip guard is registered with the arguments that make it scan and repair the right tree.

Bare, `tres_script_strip_guard.py` checks only a commit range (`standalone`), so a stripped script binding in the
working tree goes unseen. The harness v2 cutover registered it bare (cb08c9e55). It runs at SessionStart on the
session's checkout, and before each MCP tool that runs the project's game (`mcp__godot__run_project`,
`mcp__godot__render_movie`) on the folder that call runs. The settings read are the composed file, or in the
template (which ships only the inputs) their composition.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _settings_probe  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _hook_entry  # noqa: E402

SETTINGS = Path(_settings_probe.settings_path(Path(__file__).resolve().parents[1]))
GUARD = "tres_script_strip_guard.py"
RUN = "mcp__godot__run_project|mcp__godot__render_movie"
EVENTS = {("SessionStart", None): ("--worktree", "--editor-check", "--repair-inplace"),
          ("PreToolUse", RUN): ("--worktree", "--repair-inplace", "--run-target")}
PAIRS = [(event, arg) for (event, _), args in EVENTS.items() for arg in args]


def registrations(settings_text):
    found = {}
    for event, blocks in json.loads(settings_text).get("hooks", {}).items():
        for block in blocks:
            for hook in block.get("hooks", []):
                if GUARD in _hook_entry.line(hook):
                    found.setdefault((event, block.get("matcher")), []).append(_hook_entry.line(hook))
    return found


def missing_arguments(settings_text):
    found = registrations(settings_text)
    gaps = []
    for (event, matcher), args in EVENTS.items():
        commands = found.get((event, matcher))
        if not commands:
            gaps.append((event, "not registered"))
            continue
        for command in commands:
            tokens = command.split()
            gaps.extend((event, a) for a in args if a not in tokens)
    return gaps


def without_argument(settings_text, event, argument):
    """The settings with `argument` removed from every command of `event` that runs the guard."""
    settings = json.loads(settings_text)
    for block in settings["hooks"][event]:
        for hook in block["hooks"]:
            if GUARD in _hook_entry.line(hook):
                hook["args"] = [a for a in hook["args"] if a != argument]
    return json.dumps(settings)


def test_live_settings_register_the_guard_with_its_arguments():
    gaps = missing_arguments(SETTINGS.read_text(encoding="utf-8"))
    assert gaps == [], gaps


@pytest.mark.parametrize(("event", "argument"), PAIRS)
def test_dropping_one_argument_from_the_live_settings_is_caught(event, argument):
    assert missing_arguments(without_argument(SETTINGS.read_text(encoding="utf-8"), event, argument)) == [
        (event, argument)]


def test_a_bare_registration_is_caught():
    bare = {"hooks": {event: [{"matcher": m, "hooks": [{"type": "command",
            "command": f'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/{GUARD}"'}]}] for event, m in EVENTS}}
    assert len(missing_arguments(json.dumps(bare))) == len(PAIRS)
