#!/usr/bin/env python3
"""The executable-text readers v1 hooks import by this name, served by the one shell lexer (`_shell_lex.py`) and the
one production of the code a command holds (`_shell_code.py`).

A PreToolUse hook receives one string holding both the command and any data it carries; a matcher run over the
whole string denies on text the shell never runs (a heredoc body, a quoted argument, a comment). `_shell_lex` reads
segments, words and heredocs once for every hook; this module keeps the v1 import names so a caller migrates to
`_shell_lex` when it is next edited, and holds no parser of its own.

    executable_text(command)          -> command without heredoc bodies (match content against this)
    executable_spans(command)         -> (start, end, text) per top-level segment
    script_runs(command, script)      -> the words of each segment that executes `script`
    command_words(segment)            -> ([_shell_lex.Word], insertion offset) for a simple literal command, else None
    executable_word(words, segment)   -> index of the first word after `NAME=value` prefixes
    runs_script(command, script)      -> True when a segment executes `script`

Use `executable_text()` before matching. Do NOT use it for allow-decisions that must inspect everything the command
could run -- a PreToolUse `allow` approves the entire string, so an allow-path matcher wants the raw text
(`instruction_quality` §13).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _shell_lex import (OPAQUE_WRAPPERS, command_index, command_words, executable_spans, executable_text,  # noqa: E402,F401
                        executable_word, is_python)
from _shell_code import walk  # noqa: E402

_PYTHON_VALUE_OPTIONS = frozenset({"-X", "-W", "-Q"})
_THROUGH = tuple(OPAQUE_WRAPPERS)


def _base(word):
    return word.replace("\\", "/").rsplit("/", 1)[-1]


def runs_script(command, script, *, flag=None):
    """True when a segment of `command`, or of any body it holds, executes `script` (`script_runs`), with `flag` among
    its words when given: a long flag also counts in its `--flag=value` form."""
    return any(not flag or has_flag(words, flag) for words in script_runs(command, script))


def script_runs(command, script):
    """The words of each segment of `command`, or of any body it holds (`_shell_code.walk`: `bash -c`, `eval`, a
    substitution, a script it writes and runs), that executes `script` (a basename), directly or as python's script,
    behind any wrapper word (`env`, `time`, `nohup`, `sudo`), from the program word on. A mention (a path argument,
    quoted data, a heredoc body) is not a run."""
    found = []
    for _kind, _text, segments, _depth in walk(command):
        for segment in segments:
            tokens = [word.value for word in segment.words]
            words = tokens[command_index(tokens, _THROUGH):]
            if not words:
                continue
            target = _python_script(words[1:]) if is_python(words[0]) else words[0]
            if target and _base(target) == script:
                found.append(words)
    return found


def has_flag(words, flag):
    """True when `flag` is one of `words`; a long flag also counts in its `--flag=value` form."""
    return flag in words or (flag.startswith("--") and any(word.startswith(flag + "=") for word in words))


def _python_script(args):
    """The script python runs from its arguments: the first word past its options. None for `-c`/`-m`, which run
    no script file."""
    skip = False
    for word in args:
        if skip:
            skip = False
        elif word in ("-c", "-m"):
            return None
        elif word in _PYTHON_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("-") or word == "-":
            return word
    return None
