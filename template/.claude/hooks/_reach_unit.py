"""The head line of an injected reference unit: one writer and one parser, so a census that reads injections back from
a transcript cannot drift from the hook that wrote them.

`head(decision, path)` is the line a unit's text opens with (`_reach._unit`); `unit_paths(text)` returns the path of
every unit head a hook-added context holds (`reach_census.file_timeline`).
"""
import re

HEAD = "[reference] %s: %s"
_HEAD_LINE = re.compile(r"^\[reference\] .*: (\S+)\s*$", re.M)


def head(decision, path):
    return HEAD % (decision, path)


def unit_paths(text):
    """The path each unit head in `text` names, in order."""
    return _HEAD_LINE.findall(text)
