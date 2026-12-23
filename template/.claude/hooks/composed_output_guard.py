#!/usr/bin/env python3
"""Hook: PreToolUse Write|Edit, run by pre_edit_dispatch.py — block a direct edit of a composed file.

`baseline_sync.py compose` regenerates each composed file from its inputs, so a direct edit is
silently dropped by the next compose. The block
names the inputs to edit instead. The composed set has one home: `WATCH_COMPOSED_INPUTS` in
`.claude/tools/baseline_sync.py`. The `settings.json` block also names each shipped
`settings.<layer>.json` overlay (`_hook_state.settings_files()`, listed only when a `settings.json` edit
is blocked), since compose merges those too.

Contract: `process(payload)` returns {"block": message} or None (pre_edit_dispatch.py).
"""
import json
import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _claude_scope import harness_tail  # noqa: E402
from _hook_state import settings_files  # noqa: E402
from _win_path import native_path  # noqa: E402

_TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")


# Basenames of the composed files, checked before importing baseline_sync on every edit. A proof
# pins this set to WATCH_COMPOSED_INPUTS, so the composed set keeps one home.
COMPOSED_NAMES = {"settings.json", "memory_domains.md"}


def _composed_inputs():
    sys.path.insert(0, _TOOLS)
    from baseline_sync import WATCH_COMPOSED_INPUTS
    return {rel[len(".claude/"):]: inputs for rel, inputs in WATCH_COMPOSED_INPUTS.items()}


def _in_user_claude(path):
    """The user-level ~/.claude holds the user's own settings; compose never writes it."""
    def norm(p):
        return os.path.normcase(os.path.abspath(native_path(p))).replace("\\", "/").rstrip("/") + "/"
    return norm(path).startswith(norm(os.path.expanduser("~/.claude")))


def _lists(source, rel):
    """True when `source` (a composer's text) assigns `WATCH_COMPOSED_INPUTS` a literal mapping with the key `rel`.
    A composer that does not parse, or builds the mapping at run time, lists nothing the guard can read."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "WATCH_COMPOSED_INPUTS"
                                                for t in node.targets):
            try:
                listed = ast.literal_eval(node.value)
            except ValueError:
                return False
            return isinstance(listed, dict) and rel in listed
    return False


def _composes(path, tail):
    """True when the composer of the harness root holding `path` lists `tail`. The root is
    `_checkout_root.harness_root` of the path's directory: the nearest ancestor whose `.claude/` is a harness root (a
    checkout root, or a nested root the repository tracks), so a stray `.claude/` is passed over and the walk ends at
    `.git`. Its composer is `.claude/tools/baseline_sync.py` below that root; a root with none composes nothing."""
    from _checkout_root import harness_root
    root = harness_root(os.path.dirname(os.path.abspath(native_path(path))))
    try:
        with open(os.path.join(root, ".claude", "tools", "baseline_sync.py"), encoding="utf-8", errors="replace") as fh:
            return _lists(fh.read(), ".claude/" + tail)
    except OSError:
        return False


def process(payload):
    if payload.get("tool_name") not in ("Write", "Edit"):
        return None
    path = (payload.get("tool_input") or {}).get("file_path") or ""
    if _in_user_claude(path):
        return None
    tail = harness_tail(path.replace("\\", "/"))
    if not tail or os.path.basename(tail) not in COMPOSED_NAMES:
        return None
    if not _composes(path, tail):
        return None
    inputs = _composed_inputs().get(tail)
    if not inputs:
        return None
    if tail == "settings.json":
        overlays = [f for f in settings_files() if f != ".claude/" + tail and f not in inputs]
        inputs = [inputs[0], *overlays, *inputs[1:]]
    home = ("rules/harness_tooling.md" if tail == "settings.json"
            else "reference/memory_domains.base.md header")
    return {"block": "BLOCKED: .claude/%s (%s) is composed; `compose` overwrites a direct edit. Edit %s "
                     "(a project override goes in the local input; `$disable` removes a base entry), then "
                     "run `python3 .claude/tools/baseline_sync.py compose`." % (tail, home, " or ".join(inputs))}


if __name__ == "__main__":
    try:
        result = process(json.load(sys.stdin))
    except (ValueError, OSError):
        sys.exit(0)
    if result:
        sys.stderr.write(result["block"] + "\n")
        sys.exit(2)
    sys.exit(0)
