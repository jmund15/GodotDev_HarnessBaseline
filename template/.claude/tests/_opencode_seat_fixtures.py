"""Fixtures for the free OpenCode CLI seat's in-process decisions (`tools/opencode_seat.py`).

`test_opencode_seat.py` imports these; the seat's launcher script is gone, so nothing here spawns a CLI.
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude/tools"))
sys.path.insert(0, str(ROOT / ".claude/hooks"))
import tool_profiles  # noqa: E402
import _mcp_plant  # noqa: E402

# The resolver validates a tool profile against the MCP servers the caller's config registers; a runner has none.
MCP_REPO, MCP_LOGIN = _mcp_plant.plant()

def rules_from(config):
    """The `debug agent` rules the CLI answers for a config."""
    agents = config.get("agent") or {}
    permission = (next(iter(agents.values()), None) or {}).get("permission") or {}
    rules = [{"permission": "*", "action": "allow", "pattern": "*"}]
    for name, value in permission.items():
        if isinstance(value, str):
            rules.append({"permission": name, "action": value, "pattern": "*"})
        else:
            rules += [{"permission": name, "action": act, "pattern": pat} for pat, act in value.items()]
    return rules


def offered_tools(rules):
    """The `tools` map the CLI answers beside `rules`: a tool is offered unless its last matching rule denies `*`."""
    tools = {}
    for tool in ("bash", "read", "glob", "grep", "task", "webfetch", "websearch", "todowrite", "skill", "apply_patch"):
        perm = "edit" if tool == "apply_patch" else tool
        hit = [r for r in rules if r["permission"] in ("*", perm)]
        tools[tool] = not (hit and hit[-1]["pattern"] == "*" and hit[-1]["action"] == "deny")
    return tools


def native(path):
    return Path(path).as_posix()


CANDIDATES = tool_profiles.load_registrations(MCP_LOGIN, MCP_REPO)


def resolve(kind, tools="", base=None):
    """What `tool_profiles resolve-kind` decides for these flags."""
    profile, _spec, _keys = tool_profiles.resolve_kind(
        kind, route="launcher", tools_csv=tools, base_builtins=base, candidates=CANDIDATES)
    return profile


def profiles_table():
    return json.loads((ROOT / ".claude/guards/tool_profiles.json").read_text(encoding="utf-8"))["kinds"]


def export_for(message, files, *, model="test-free-cli", agent="sidecar-readonly", compaction=None, reminder=False):
    """An export in the shape the CLI writes (a genuine run's export is asserted by `LiveSeat`)."""
    parts = [{"type": "text", "text": message}]
    for path, text in files:
        lines = text.splitlines()
        shown = "\n".join("%d: %s" % (i + 1, line) for i, line in enumerate(lines))
        body = "<path>%s</path>\n<type>file</type>\n<content>\n%s\n\n(End of file - total %d lines)\n</content>" % (
            path.replace("/", "\\"), shown, len(lines))
        if reminder:
            body += "\n\n<system-reminder>\nnearest instruction file\n</system-reminder>"
        parts += [{"type": "text", "synthetic": True, "text": body}]
    turns = [{"info": {"role": "user", "agent": agent}, "parts": parts}]
    if compaction:
        turns.append({"info": {"role": "assistant", "providerID": "opencode", "modelID": model, "agent": compaction,
                               "cost": 0, "tokens": {"input": 5, "output": 2, "cache": {"read": 0, "write": 0}}},
                      "parts": []})
    turns.append({"info": {"role": "assistant", "providerID": "opencode", "modelID": model, "agent": agent,
                           "cost": 0, "tokens": {"input": 11, "output": 7, "cache": {"read": 3, "write": 0}}},
                  "parts": []})
    return json.dumps({"info": {"id": "ses_test"}, "messages": turns})

