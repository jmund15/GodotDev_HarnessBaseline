#!/usr/bin/env python3
"""
Hook: PreToolUse on Bash|PowerShell|Monitor — deny a recursive grep over a main checkout or more.

DENY — a recursive grep whose target holds a main checkout or more, whatever its output bound: a grep that reaches a
giant file buffers without bound, and on Git Bash it outlives its parent shell or a downstream `head`. Measured
2026-09-14: orphaned `grep -rln ProjectSuite .` and `grep -rn noclobber .claude/` reached 14.3 GB and 21.5 GB.
- A target is a literal path operand, else the folder the command runs in. It is wide when it is a main checkout (its
  `.git` is a folder), the `.claude` of one or of home, a `.claude/worktrees` folder, the home folder, a filesystem
  root, or a folder above the home folder or the project.
- A worktree, a submodule and a named folder inside pass, logs and scratch included, and so does a target the words do not settle (a variable,
  a substitution, operands `xargs` appends).
- Matched: `grep`/`egrep`/`fgrep` recursive by flag; grep under `find -exec` or `find | xargs`, judged on find's start
  folder; on PowerShell, `Get-ChildItem -Recurse` piped to `Select-String`, judged on its path.
- The match is on the invocation: heredoc bodies, quoted arguments and comments are data.
- The reaper `runaway_scan_reaper.py` contains what slips past.

The hook only denies: guidance for bounding and scoping scans is instruction at the decision point
(CLAUDE.core.md §9), not a note on a call the hook admits. Any internal error exits 0 silent.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _shell_lex import OPAQUE_WRAPPERS, XARGS_VALUES, base, command_index, options  # noqa: E402
from _shell_place import literal, places, resolve_path  # noqa: E402

GREP_IMAGES = {"grep", "egrep", "fgrep"}
_THROUGH = tuple(OPAQUE_WRAPPERS)
# grep's options as GNU grep reads them (`_shell_lex.options`), so `-rn`, `-d recurse`, `--dir=recurse`, `--recur`
# and a flag after the operands all read as written.
_GREP = dict(
    short_values="efmABCdD",
    long=("recursive", "dereference-recursive", "extended-regexp", "fixed-strings", "basic-regexp", "perl-regexp",
          "ignore-case", "no-ignore-case", "word-regexp", "line-regexp", "no-messages", "invert-match", "version",
          "help", "byte-offset", "line-number", "with-filename", "no-filename", "only-matching", "quiet", "silent",
          "text", "count", "files-with-matches", "files-without-match", "initial-tab", "null", "null-data", "color",
          "colour", "line-buffered", "binary", "unix-byte-offsets"),
    long_values=("regexp", "file", "max-count", "after-context", "before-context", "context", "directories",
                 "devices", "include", "exclude", "exclude-dir", "exclude-from", "label", "binary-files"),
    aliases={"regexp": "e", "file": "f", "directories": "d", "recursive": "r", "dereference-recursive": "R",
             "max-count": "m", "after-context": "A", "before-context": "B", "context": "C", "devices": "D"})


def grep_is_recursive(args):
    """True when grep's own arguments select directory recursion."""
    parsed = options(list(args), **_GREP)
    return bool(parsed.flags & {"r", "R"}) or "recurse" in parsed.values.get("d", [])


def _grep_paths(args):
    """grep's path operands: every operand, minus the leading pattern unless `-e`/`-f` (`--regexp`/`--file`)
    supplied it."""
    parsed = options(list(args), **_GREP)
    return parsed.operands if ("e" in parsed.values or "f" in parsed.values) else parsed.operands[1:]


GCI = ("get-childitem", "gci", "ls", "dir")
GCI_VALUES = ("-filter", "-include", "-exclude", "-depth")


def _image(token):
    return base(token.lstrip("`"))


def _within(child, parent):
    try:
        return os.path.commonpath([os.path.normcase(child), os.path.normcase(parent)]) == os.path.normcase(parent)
    except ValueError:  # two drives
        return False


def holds_checkout(folder):
    """True when walking `folder` walks a main checkout or more. A worktree's or submodule's `.git` is a file."""
    folder = os.path.realpath(folder)
    if not os.path.isdir(folder):
        return False
    here = os.path.normcase(folder)
    home = os.path.realpath(os.path.expanduser("~"))
    project = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or folder)
    name, above = os.path.basename(here), os.path.dirname(folder)
    main = os.path.isdir(os.path.join(folder, ".git"))
    harness = name == ".claude" and (os.path.isdir(os.path.join(above, ".git"))
                                     or os.path.normcase(above) == os.path.normcase(home))
    worktrees = (name, os.path.basename(os.path.dirname(here))) == ("worktrees", ".claude")
    return (main or harness or worktrees or above == folder or _within(home, folder)
            or (here != os.path.normcase(project) and _within(project, folder)))


def _wide(targets, here):
    """True when a literal target, or `here` when there is none, holds a checkout or more. A bare `*` or `**`
    last component names its folder."""
    for target in targets or ["."]:
        head, tail = os.path.split(target.rstrip("/\\") or "/")
        if tail in ("*", "**"):
            target = head or "."
        if literal(target) and holds_checkout(resolve_path(here, target)):
            return True
    return False


def _find_starts(args):
    """find's start folders: the operands before its first expression word."""
    starts = []
    for word in args:
        if word.startswith("-") and word not in ("-H", "-L", "-P"):
            break
        if word in ("(", "!"):
            break
        if not word.startswith("-"):
            starts.append(word)
    return starts


def _command(words):
    words = words[command_index(words, through=_THROUGH):]
    return (_image(words[0]), words[1:]) if words else ("", [])


def _greps_under(args):
    """True when the command `xargs` or `find -exec` runs, as words, is a grep."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in XARGS_VALUES else 1
    return _command(args[i:])[0] in GREP_IMAGES


def _gci_paths(args):
    """(recursive, path operands) of one `Get-ChildItem`."""
    recursive, named, positional, take = False, [], [], None
    for word in args:
        low = word.lower()
        if take is not None:
            take.extend(word.split(",")) if take is not False else None
            take = None
        elif low.startswith("-") and len(low) > 1:
            if "-recurse".startswith(low):
                recursive = True
            elif low in ("-path", "-literalpath"):
                take = named
            elif low in GCI_VALUES:
                take = []
        else:
            positional.extend(word.split(","))
    return recursive, named or positional[:1]


def runs_wide_grep(tool, command, cwd):
    """True when a command of `command`, or of a body it runs, greps a main checkout or more."""
    starts, walked = None, []  # find's start folders and gci's recursed paths, while their pipeline lasts
    for place in places(command, cwd, "pwsh" if tool == "PowerShell" else None):
        image, rest = _command(place.words)
        piped = getattr(place.segment, "op", "") in ("|", "|&")
        if image in GREP_IMAGES:
            paths = _grep_paths(rest)
            if grep_is_recursive(rest) and _wide(paths, place.here):
                return True
        elif image == "xargs" and starts is not None and _greps_under(rest):
            if _wide(*starts):
                return True
        elif image == "find":
            starts = (_find_starts(rest), place.here)
            if any(word in ("-exec", "-execdir", "-ok", "-okdir") and _command(rest[i + 1:])[0] in GREP_IMAGES
                   for i, word in enumerate(rest)) and _wide(*starts):
                return True
        elif image.lower() in GCI and place.kind == "pwsh":
            recursive, paths = _gci_paths(rest)
            if recursive:
                walked.append((paths, place.here))
        elif image.lower() in ("select-string", "sls") and any(_wide(*walk) for walk in walked):
            return True
        if not piped:
            starts, walked = None, []
    return False


DENY_REASON = (
    "RECURSIVE GREP DENIED: this walks a main checkout or more (`grep -r`, `find -exec grep`, `find | xargs grep` or "
    "`Get-ChildItem -Recurse | Select-String`), and it can run away without bound. Use the Grep tool "
    "(`path`/`glob`, `head_limit`), `rg -n <pat> <dir> --max-count N` (`-uu` for ignored trees), "
    "or `git grep -n <pat> -- <path>` (CLAUDE.core.md §9). A grep of a worktree, a submodule or a named folder "
    "inside passes."
)


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    tool = input_data.get("tool_name")
    if tool not in ("Bash", "PowerShell", "Monitor"):
        sys.exit(0)

    tool_input = input_data.get("tool_input") or {}
    command = tool_input.get("command") or ""

    if runs_wide_grep(tool, command, input_data.get("cwd") or os.getcwd()):
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": DENY_REASON,
            }
        }))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
