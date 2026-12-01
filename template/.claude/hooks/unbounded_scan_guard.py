#!/usr/bin/env python3
"""
Hook: PreToolUse on Bash|PowerShell|Monitor — deny recursive grep, nudge other unbounded scans.

DENY — any recursive grep that walks a tree, whatever its output bound:
- A recursive grep that reaches a giant single-line or special file buffers without bound, and on
  Git Bash it keeps running after its parent shell, or a downstream `head`, exits. Measured
  2026-09-14: orphaned `grep -rln ProjectSuite .` and `grep -rn noclobber .claude/` reached
  14.3 GB and 21.5 GB private memory; available memory fell to 1 MB and the client killed
  background shells in several sessions. Output was small; execution was the problem, so neither
  `-l` nor a path operand nor a pipe to `head` makes the command safe.
- Matched shapes: `grep`/`egrep`/`fgrep` with `-r`, `-R`, `--recursive`,
  `--dereference-recursive`, `-d recurse` or `--directories=recurse` (combined short flags
  included), as any segment of a pipeline or list, under `xargs`, inside `bash -c`, and every
  grep run by `find -exec` or by `xargs` downstream of `find`. On PowerShell, `Get-ChildItem`
  (`gci`/`ls`/`dir`) `-Recurse` in the same statement as `Select-String` (`sls`).
- Not denied: a recursive grep whose every path operand is a named file or a one-level file glob
  (`*.py`), with no operand appended by `xargs`; `-r` then reads those files as plain grep does.
- The match is on the invocation: heredoc bodies, quoted arguments and comments are data, so
  `echo "grep -r"` and a commit message naming it are allowed.
- Routes named in the deny: the Grep tool, `rg`, `git grep`. Canon: CLAUDE.core.md §9.
- The reaper `runaway_scan_reaper.py` contains what slips past this parse.

ADVISE — volume: a recursive `rg`/`find`/`ls -R` with no bounding token lands its full match set
in context (measured 2026-08-04: two ~70KB returns). Advice names `--max-count`, `-l`/`-c` and
the Grep tool's `head_limit`, never a pipe to `head`, which bounds output but not execution. An `rg`
whose path operands are all named files or one-level file globs, or that reads a pipe with no path
operand, walks no tree and is not flagged.

ADVISE — scope: `find` is blind to .gitignore and sweeps `.claude/worktrees/` (measured
2026-08-09: 261 worktree hits where the Grep tool returned 0). Not flagged when a flag or a
narrowing path operand scopes the walk, or when cwd is inside a nested checkout
(`.claude/worktrees/<checkout>/` or `.claude/.cache/<name>-worktrees/<checkout>/`).

Both advisory axes read each scan from the shell walk (`_tree_scans`): its verb, its own argument words and the
commands its pipeline runs, so a quoted spelling (`f""ind`) runs the same walk, heredoc data neither triggers advice
nor bounds a real scan, and a word in another command never bounds, scopes or narrows this one.
Advisories are full on the first fire per axis and one line afterwards, re-armed by a compaction
(`_hook_state.fire_once_since_compaction`). The deny is emitted as `permissionDecision: deny`
through `pre_bash_dispatch.py`. Any internal error exits 0 silent.
"""

import json
import os
import re
import sys
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _claude_scope import in_nested_checkout
from _shell_lex import OPAQUE_WRAPPERS, XARGS_VALUES, base, command_index, options, walk  # noqa: E402
from _hook_state import fire_once_since_compaction

# ---------------------------------------------------------------------------------------------
# Recursive grep: shell parse (words and bodies from `_shell_lex`)
# ---------------------------------------------------------------------------------------------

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


def _image(token):
    return base(token.lstrip("`"))


def grep_is_recursive(args):
    """True when grep's own arguments select directory recursion."""
    parsed = options(list(args), **_GREP)
    return bool(parsed.flags & {"r", "R"}) or "recurse" in parsed.values.get("d", [])


def _grep_paths(args):
    """grep's path operands: every operand, minus the leading pattern unless `-e`/`-f` (`--regexp`/`--file`)
    supplied it."""
    parsed = options(list(args), **_GREP)
    return parsed.operands if ("e" in parsed.values or "f" in parsed.values) else parsed.operands[1:]


def _xargs_command(tokens):
    i = 0
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 2 if tokens[i] in XARGS_VALUES else 1
    return tokens[i:]


def _find_exec_commands(tokens):
    out = []
    i = 0
    while i < len(tokens):
        if tokens[i] in ("-exec", "-execdir", "-ok", "-okdir"):
            j = i + 1
            while j < len(tokens) and tokens[j] not in (";", "+"):
                j += 1
            out.append(tokens[i + 1:j])
            i = j
        i += 1
    return out


def command_runs_recursive_grep(tokens, via=None, upstream_find=False):
    """True when one command's words run a recursive grep: directly, under `xargs`, or under `find -exec`. A shell or
    PowerShell body is a body of its own (`_shell_lex.walk`)."""
    tokens = tokens[command_index(tokens, through=_THROUGH):]
    if not tokens:
        return False
    image, rest = _image(tokens[0]), tokens[1:]
    if image in GREP_IMAGES:
        if via == "find" or (via == "xargs" and upstream_find):
            return True
        if not grep_is_recursive(rest):
            return False
        # Only named files and one-level file globs: -r walks no tree. Under xargs, stdin
        # appends operands the text cannot show.
        paths = _grep_paths(rest)
        return via == "xargs" or not paths or not all(_is_file_operand(path) for path in paths)
    if image == "xargs":
        return command_runs_recursive_grep(_xargs_command(rest), "xargs", upstream_find)
    if image == "find":
        return any(command_runs_recursive_grep(cmd, "find") for cmd in _find_exec_commands(rest))
    return False


def shell_runs_recursive_grep(text):
    """True when shell text, or a body it runs, executes a recursive grep in any segment; a PowerShell body is read as
    PowerShell too."""
    for kind, body, segments, _depth in walk(text):
        if kind == "pwsh" and _ps_statement_greps(body):
            return True
        upstream = False
        for seg in segments:
            words = [w.value for w in seg.words]
            if words and command_runs_recursive_grep(words, None, upstream):
                return True
            head = words[command_index(words, through=_THROUGH):]
            is_find = bool(head) and _image(head[0]) == "find"
            upstream = (upstream or is_find) if seg.op in ("|", "|&") else False
    return False


# ---------------------------------------------------------------------------------------------
# Recursive grep: PowerShell parse. Its own scrub, because PowerShell's grammar is not the shell's: `''` inside single
# quotes, backtick escapes, `@'...'@` here-strings and `<# #>` comments.
# ---------------------------------------------------------------------------------------------

_PS_HERESTRING = re.compile(r"@(['\"])\r?\n.*?\r?\n\1@", re.DOTALL)
_PS_BLOCK_COMMENT = re.compile(r"<#.*?#>", re.DOTALL)
_PS_SINGLE = re.compile(r"'(?:[^']|'')*'")
_PS_DOUBLE = re.compile(r'"(?:[^"`]|`.)*"', re.DOTALL)
_PS_LINE_COMMENT = re.compile(r"#[^\n]*")
_PS_GCI_RECURSE = re.compile(
    r"(?<![\w-])(?:Get-ChildItem|gci|ls|dir)(?![\w-])[^|;\n)}]*?"
    r"(?<![\w-])-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?(?![\w-])",
    re.IGNORECASE,
)
_PS_SELECT_STRING = re.compile(r"(?<![\w-])(?:Select-String|sls)(?![\w-])", re.IGNORECASE)


def _ps_scrub(text):
    text = _PS_HERESTRING.sub("''", text)
    text = _PS_BLOCK_COMMENT.sub(" ", text)
    text = _PS_SINGLE.sub("''", text)
    text = _PS_DOUBLE.sub("''", text)
    text = _PS_LINE_COMMENT.sub("", text)
    return re.sub(r"(\|\s*\r?\n)|(`\r?\n)", " | ", text).replace(" |  | ", " | ")


def _ps_statements(text):
    out, depth, current = [], 0, []
    for ch in text:
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth = max(0, depth - 1)
        if ch in ";\n" and depth == 0:
            out.append("".join(current))
            current = []
        else:
            current.append(ch)
    out.append("".join(current))
    return out


def _ps_statement_greps(text):
    """True when one PowerShell statement of `text` runs `Get-ChildItem -Recurse` and `Select-String`."""
    return any(_PS_GCI_RECURSE.search(statement) and _PS_SELECT_STRING.search(statement)
               for statement in _ps_statements(_ps_scrub(text)))


def powershell_runs_recursive_grep(text):
    return _ps_statement_greps(text) or shell_runs_recursive_grep(_ps_scrub(text))


def runs_recursive_grep(tool, command):
    if not command:
        return False
    if tool == "PowerShell":
        return powershell_runs_recursive_grep(command)
    return shell_runs_recursive_grep(command)


DENY_REASON = (
    "RECURSIVE GREP DENIED: `grep -r`, `find -exec grep`, `find | xargs grep` and "
    "`Get-ChildItem -Recurse | Select-String` can run away without bound. Use the Grep tool "
    "(`path`/`glob`, `head_limit`), `rg -n <pat> <dir> --max-count N` (`-uu` for ignored trees), "
    "or `git grep -n <pat> -- <path>` (CLAUDE.core.md §9)."
)

# ---------------------------------------------------------------------------------------------
# Advisories
# ---------------------------------------------------------------------------------------------

PIPES = ("|", "|&")
# One scan the command runs: its verb, its own argument words, whether a pipe feeds it (never through `xargs`, which
# appends operands), and the word lists of the commands its output is piped through, in order.
Scan = namedtuple("Scan", "verb args piped_in downstream")


def _scan_verb(tokens):
    """(verb, argument words, through `xargs`) of the tree-walking scan one command's words run (`rg`, `find`,
    `ls -R`/`--recursive`, `dir /s`), through its wrappers and `xargs`, or None. `ls` recurses on an uppercase R;
    `-r` reverses the sort."""
    tokens = tokens[command_index(tokens, through=_THROUGH):]
    while tokens and _image(tokens[0]).lower() == "time":
        tokens = tokens[1 + command_index(tokens[1:], through=_THROUGH):]
    if not tokens:
        return None
    image, rest = _image(tokens[0]).lower(), tokens[1:]
    if image == "xargs":
        inner = _scan_verb(_xargs_command(rest))
        return (inner[0], inner[1], True) if inner else None
    if image in ("rg", "find"):
        return image, rest, False
    if image == "ls" and any(re.match(r"-[a-zA-Z]*R", w) or w == "--recursive" for w in rest):
        return "ls", rest, False
    if image == "dir" and any(w.lower() == "/s" for w in rest):
        return "dir", rest, False
    return None


def _tree_scans(command):
    """Every scan (`Scan`) an executed segment of `command`, or a body it runs, starts: read from the resolved words
    and the pipeline operators of the shell walk (`_shell_lex.walk`), so a quoted spelling (`f""ind`) runs the same
    walk, and heredoc data or a quoted argument starts none and bounds none."""
    scans = []
    for _kind, _body, segments, _depth in walk(command or ""):
        words = [[w.value for w in seg.words] for seg in segments]
        for k, seg in enumerate(segments):
            found = _scan_verb(words[k])
            if not found:
                continue
            verb, args, through_xargs = found
            downstream, j = [], k
            while segments[j].op in PIPES and j + 1 < len(segments):
                j += 1
                downstream.append(words[j])
            piped_in = k > 0 and segments[k - 1].op in PIPES and not through_xargs
            scans.append(Scan(verb, args, piped_in, downstream))
    return scans


# A scan's own option that bounds or reduces its output: a short bundle ending in l, c or q (`-l`, `-nc`), a count or
# quiet long form, a match cap (`-m 5`, `-m5`, `--max-count`), `-print0`, or the Grep tool's `head_limit`.
BOUND_FLAG = re.compile(r"-[a-z]*[lcq]|--files-with-matches.*|--count.*|--quiet.*|--max-count.*|-m\d+|-print0",
                        re.IGNORECASE)
# A command that reduces what a pipeline lands in context.
REDUCERS = ("head", "tail", "wc", "uniq", "select-object")


def _reduces(words):
    words = words[command_index(words, through=_THROUGH):]
    if not words:
        return False
    image = _image(words[0]).lower()
    return image in REDUCERS or image.startswith("measure") or (image == "sort" and "-u" in words[1:])


def _bounded(scan):
    """True when the scan's own options bound its output, or a command its output is piped through reduces it."""
    args = scan.args
    return (any(BOUND_FLAG.fullmatch(word) or "head_limit" in word for word in args)
            or any(word.lower() == "-m" and nxt.isdigit() for word, nxt in zip(args, args[1:]))
            or any(_reduces(words) for words in scan.downstream))


# Operands that name the whole tree rather than narrowing it.
BROAD_OPERANDS = {".", "./", "/", "~", "~/", "$HOME", "$PWD", "*"}

# rg's options as ripgrep reads them (`_shell_lex.options`), so a `-g`/`--glob`/`-t`/`--type`/`-T` value is not
# read as a path operand.
_RG = dict(
    short_values="ABCdefgjmMrtT",
    long_values=("regexp", "file", "glob", "iglob", "type", "type-not", "type-add", "type-clear",
                 "max-count", "max-depth", "after-context", "before-context", "context", "context-separator",
                 "encoding", "engine", "threads", "max-columns", "max-filesize", "replace", "sort", "sortr",
                 "path-separator", "pre", "pre-glob", "ignore-file", "color", "colors", "hyperlink-format",
                 "regex-size-limit", "dfa-size-limit", "field-match-separator", "field-context-separator",
                 "generate"),
    aliases={"regexp": "e", "file": "f", "glob": "g", "type": "t", "type-not": "T", "max-count": "m",
             "max-depth": "d", "after-context": "A", "before-context": "B", "context": "C", "threads": "j",
             "max-columns": "M", "replace": "r", "encoding": "E"})


def _rg_paths(args):
    """rg's path operands: every operand, minus the leading pattern unless `-e`/`--regexp` or `-f`/`--file`
    supplied it."""
    parsed = options(list(args), **_RG)
    return parsed.operands if ("e" in parsed.values or "f" in parsed.values) else parsed.operands[1:]


# `find`, `ls` and `dir` options whose value is a separate word, so the value is not a path operand.
VALUE_FLAGS = {
    "-name", "-iname", "-type", "-path", "-ipath", "-wholename", "-regex", "-iregex",
    "-maxdepth", "-mindepth", "-newer", "-size", "-mtime", "-mmin", "-user", "-group", "-perm",
}


def _operands(args):
    """The scan's non-flag argument words, skipping the value of each VALUE_FLAGS option."""
    operands, skip_next = [], False
    for word in args:
        if skip_next:
            skip_next = False
        elif word.startswith("-"):
            skip_next = word in VALUE_FLAGS
        elif word:
            operands.append(word)
    return operands


def _paths(scan):
    """The scan's path operands: an `rg`'s operands after its pattern (`-g`/`--glob`/`-t`/`--type` values are
    options, not paths); every other verb's operands with each value-taking option's value skipped."""
    return _rg_paths(scan.args) if scan.verb == "rg" else _operands(scan.args)


# A named file: a stem that does not start with a dot, then an extension; no glob characters.
FILE_OPERAND = re.compile(r"^[^*?\[\]./][^*?\[\]]*\.[A-Za-z0-9]{1,8}$")
# A one-level file glob (`*.py`, `test_?.sh`): the shell expands it to files before rg runs.
FILE_GLOB_OPERAND = re.compile(r"^[^./\[\]][^\[\]]*\.[A-Za-z0-9]{1,8}$")


def _is_file_operand(path: str, cwd: str = "") -> bool:
    head, base = os.path.split(path)
    if any(ch in head for ch in "*?[]"):
        return False
    if FILE_OPERAND.match(base):
        # A directory can carry a file-shaped name (`config.d`); rg walks it.
        return not os.path.isdir(os.path.join(cwd, path) if cwd else path)
    return bool(FILE_GLOB_OPERAND.match(base))


def _walks_tree(scan, cwd):
    """False for an `rg` that reads a pipe (no path operand, fed by `|`) or names only files and one-level file
    globs; True for every other scan."""
    if scan.verb != "rg":
        return True
    paths = _paths(scan)
    if paths:
        return not all(_is_file_operand(p, cwd) for p in paths)
    return not scan.piped_in


# A `find` option that scopes the walk away from ignored trees.
SCOPE_FLAG = re.compile(r"--exclude.*|-prune|-i?path", re.IGNORECASE)


def _hands_to_git(command):
    """True when the command runs `git grep` or `git ls-files`, a gitignore-aware listing, in any segment."""
    return any(words[:1] == ["git"] and words[1:2] in (["grep"], ["ls-files"])
               for _kind, _body, segments, _depth in walk(command or "")
               for words in ([w.value for w in seg.words] for seg in segments))


def in_worktree(cwd: str) -> bool:
    """Inside a nested checkout (any layout `_claude_scope` rebases) the scope advisory would warn
    against the caller's own tree."""
    return in_nested_checkout(cwd or "")


SCOPE_ADVICE = (
    "⚠ GITIGNORE-BLIND SCAN — `find` sweeps `.claude/worktrees/`, whose duplicate hits look "
    "real; capping output does not fix that. Use the Grep or Glob tool, `git ls-files`, or "
    "`find` with `-path ./.claude -prune` or a narrower root (CLAUDE.core.md §9)."
)

ADVICE = (
    "⚠ UNBOUNDED RECURSIVE SCAN — output size is unknown, and every match stays in context. "
    "Bound it: `rg --max-count N`, `-l`/`-c`, a narrower path/glob, or the Grep tool's "
    "`head_limit` (CLAUDE.core.md §9)."
)

SCOPE_ADVICE_SHORT = (
    "⚠ GITIGNORE-BLIND SCAN — sweeps `.claude/worktrees/`. Use the Grep tool, `git ls-files`, "
    "or `find` with `-path ./.claude -prune`."
)
ADVICE_SHORT = (
    "⚠ UNBOUNDED RECURSIVE SCAN — cap it (`--max-count N`), reduce it (`-l`/`-c`), or use the "
    "Grep tool's `head_limit`."
)


def needs_bound(command: str, cwd: str = "") -> bool:
    """True when a scan walks a tree with neither its own bounding option nor a reducer on its own pipeline."""
    return any(_walks_tree(scan, cwd) and not _bounded(scan) for scan in _tree_scans(command))


def needs_scope(command: str, cwd: str = "") -> bool:
    """True when a `find` walks the whole tree, unscoped: `find` is blind to .gitignore; `rg` and `git grep` honour
    it."""
    finds = [scan for scan in _tree_scans(command) if scan.verb == "find"]
    if not finds or in_worktree(cwd) or _hands_to_git(command):
        return False
    return any(not any(SCOPE_FLAG.fullmatch(word) for word in scan.args)
               and all(path in BROAD_OPERANDS for path in _paths(scan)) for scan in finds)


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

    if runs_recursive_grep(tool, command):
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": DENY_REASON,
            }
        }))
        sys.exit(0)

    session_id = input_data.get("session_id") or ""
    advisories = []
    if needs_bound(command, input_data.get("cwd") or ""):
        first = fire_once_since_compaction(session_id, "unbounded_scan:bound")
        advisories.append(ADVICE if first else ADVICE_SHORT)
    if needs_scope(command, input_data.get("cwd") or ""):
        first = fire_once_since_compaction(session_id, "unbounded_scan:scope")
        advisories.append(SCOPE_ADVICE if first else SCOPE_ADVICE_SHORT)
    if not advisories:
        sys.exit(0)

    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": "\n\n".join(advisories),
        }
    }
    sys.stdout.write(json.dumps(payload))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
