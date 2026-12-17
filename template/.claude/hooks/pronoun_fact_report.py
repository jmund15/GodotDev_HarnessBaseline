#!/usr/bin/env python3
"""PostToolUse(Write|Edit) advisory, run by `post_edit_dispatch.py`: report a gendered pronoun an edit adds to a
`.claude/` text file. Class: process; it never blocks.

The fact it reports is that a word in `PRONOUNS` is new in the text. Whether the word refers to the owner, to a
person who gave their pronouns, or to a quoted source is judgment, so the hook decides none of it: it lists the added
lines and states the rule the writer applies. Text the edit leaves unchanged never reports: the comparison is by
word count over the lines the edit added against the lines it removed, so a line that grows around a retained "he"
stays silent. `.json` and `.jsonl` files are data and are skipped.
"""
import collections
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _win_path  # noqa: E402
from _hook_parts import pre_edit_text  # noqa: E402

PRONOUNS = ("he", "him", "his", "himself", "she", "her", "hers", "herself")
WORD = re.compile(r"(?<!\w)(" + "|".join(PRONOUNS) + r")(?!\w)", re.IGNORECASE)
DATA_SUFFIXES = (".json", ".jsonl")
SHOWN = 5
WIDTH = 140
RULE = ('Your system prompt\'s pronoun rule applies: refer to the owner, and anyone whose own pronouns were not '
        'given, as "they" or by role, and keep quotes as they are.')


def _net_lines(before, after):
    """`(added, removed)`: the lines of `after` that `before` lacks, and the lines of `before` that `after` lacks."""
    old = collections.Counter(before.splitlines())
    new = collections.Counter(after.splitlines())
    return list((new - old).elements()), list((old - new).elements())


def _counts(lines):
    return collections.Counter(match.lower() for line in lines for match in WORD.findall(line))


def flagged_lines(before, after):
    """The added lines that hold a pronoun whose count the edit raised, in text order of `after`."""
    added, removed = _net_lines(before, after)
    gained = _counts(added) - _counts(removed)
    if not gained:
        return []
    pending = collections.Counter(added)
    found = []
    for line in after.splitlines():
        if pending[line] and any(word in gained for word in map(str.lower, WORD.findall(line))):
            found.append(line)
        if pending[line]:
            pending[line] -= 1
    return found


def _under_claude(file_path, payload):
    root = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()
    rel = _win_path.identity(file_path, root)[1]
    if not rel.lower().startswith(".claude/") or rel.lower().endswith(DATA_SUFFIXES):
        return None
    return rel


def process(payload):
    """`{"context": report}` when the edit adds a gendered pronoun to a `.claude/` text file, else None."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in ("Write", "Edit"):
        return None
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path")
    if not isinstance(file_path, str):
        return None
    rel = _under_claude(file_path, payload)
    if rel is None:
        return None
    if payload["tool_name"] == "Write":
        after = tool_input.get("content")
        if not isinstance(after, str):
            return None
        before = pre_edit_text(payload, after)
    else:
        after, before = tool_input.get("new_string"), tool_input.get("old_string")
    if not isinstance(after, str) or not isinstance(before, str):
        return None
    found = flagged_lines(before, after)
    if not found:
        return None
    lines = [f"[pronoun_fact] {rel}: the edit adds a gendered pronoun on {len(found)} line(s):"]
    for line in found[:SHOWN]:
        shown = line.strip()
        lines.append("  · " + (shown if len(shown) <= WIDTH else shown[:WIDTH - 3] + "..."))
    if len(found) > SHOWN:
        lines.append(f"  · (+{len(found) - SHOWN} more)")
    lines.append(RULE)
    return {"context": "\n".join(lines)}
