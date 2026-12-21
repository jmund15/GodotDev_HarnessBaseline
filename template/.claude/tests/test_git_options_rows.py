"""Each option row `hooks/_git_options.py` holds (`GIT_OPTIONS`, `_WORKTREE_ACTIONS`) is typed by hand, so each is
checked against the installed git's own `git <sub> -h`: a long name or short letter git says takes a required value is
a value option, and one that takes none or an optional attached value is not, or the row swallows the word after it.

Its subject is the rows and the installed git, so the file loads `_git_options` alone (no reader of a call) and asks
git for every row's help at once, in parallel; a change to another hook module does not reach it.

    python3 -m pytest -q .claude/tests/test_git_options_rows.py -p no:cacheprovider
"""
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import _git_options as table  # noqa: E402

_HELP_ARG = re.compile(r"^(?P<name>--?(?:\[no-\])?[A-Za-z0-9][A-Za-z0-9-]*)"
                       r"(?P<arg>\[=?<[^>]*>\]|\[=?[^\]]*\]|=<[^>]*>|<[^>]*>| <[^>]*>| \([^)]*\))?$")
# Each row: (the words after `git` that print its help, the row's (short values, long, long values, aliases,
# short optional)).
ROWS = {**{sub: ([sub], row) for sub, row in table.GIT_OPTIONS.items()},
        **{"worktree " + action: (["worktree", action], row) for action, row in table._WORKTREE_ACTIONS.items()}}


def _kinds(text):
    """{"-x" or "--name": "none" | "optional" | "required"} for each option a `-h` text describes, or None where it
    prints no option help. A `--[no-]name <arg>` takes its value; `--no-name` takes none."""
    if "usage:" not in text:
        return None
    kinds = {}
    for line in text.splitlines():
        if not re.match(r"^\s{2,}-", line):
            continue
        parts = [_HELP_ARG.match(part.strip()) for part in re.split(r"\s{2,}|\t", line.strip(), maxsplit=1)[0].split(", ")]
        if not all(parts):
            continue
        shared = (parts[-1].group("arg") or "").strip()  # `-o, --output <file>`: the pair takes one value
        for part in parts:
            arg = (part.group("arg") or "").strip() or shared
            kind = "none" if not arg else "optional" if arg.startswith("[") else "required"
            name = part.group("name")
            kinds[name.replace("[no-]", "")] = kind
            if "[no-]" in name:
                kinds[name.replace("[no-]", "no-")] = "none"
    return kinds


def _help(words):
    out = subprocess.run(["git", *words, "-h"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return out.stdout + out.stderr


@lru_cache(maxsize=None)
def _described():
    """{row: kinds} for every row, from one parallel batch of `git ... -h` calls."""
    with ThreadPoolExecutor(max_workers=16) as pool:
        texts = dict(zip(ROWS, pool.map(_help, [words for words, _row in ROWS.values()])))
    return {name: _kinds(text) for name, text in texts.items()}


@pytest.mark.parametrize("name", sorted(ROWS))
def test_each_row_reads_the_options_it_lists_as_the_installed_git_describes_them(name):
    kinds = _described()[name]
    if kinds is None:
        pytest.skip("git prints no option help for %s" % name)
    short_values, long, long_values, _aliases, optional = (list(ROWS[name][1]) + [None, ""])[:5]
    wrong = [("--" + each, kinds["--" + each]) for each in set(long) | set(long_values)
             if "--" + each in kinds and (kinds["--" + each] == "required") != (each in long_values)]
    wrong += [("-" + letter, kinds["-" + letter]) for letter in short_values
              if kinds.get("-" + letter, "required") != "required"]
    wrong += [("-" + letter, kinds["-" + letter]) for letter in optional or ""
              if kinds.get("-" + letter, "optional") == "required"]
    assert not wrong, (name, sorted(wrong))
    assert len(long_values) == len(set(long_values)), name
