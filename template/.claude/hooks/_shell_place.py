"""Library (not a hook): each simple command a shell call runs, with its words and the directory it runs in.

    places(command, cwd, kind=None) -> [Place]   every simple command in `_shell_lex.walk` order (the call and each
                                                 body it runs: `bash -c`, `eval`, a substitution, `pwsh -Command`)
    program(words) -> (index, env)               the program word's index past `NAME=value` and wrapper prefixes, and
                                                 the `NAME=value` words before it
    literal(value) -> bool                       the shell passes `value` as written: no expansion, substitution or glob
    resolve_path(base, path) -> str              `path` from `base`, reading Git Bash's `/c/...` and `/tmp` forms

The directory rule is the only one any shell reader uses: a simple command runs in the call's cwd, or where a literal
`cd <dir>` earlier in the same piece of code moved; a `cd` whose operand is not literal returns to the call's cwd.
Variables, loops, `pushd`/`popd` and the directory a substitution runs in are not tracked, so a reader that needs a
directory accepts that a rare spelling reads as the call's cwd. A command the lexer cannot read is split on shell
separators and whitespace.
"""
import os
import re
import tempfile
from collections import namedtuple

import _shell_lex

Place = namedtuple("Place", "kind words here depth segment")
_EXPANDS = re.compile(r"[$`*?\[]")
_MSYS_DRIVE = re.compile(r"^/([a-zA-Z])(?:/|$)")
_SEPARATORS = re.compile(r"&&|\|\||[;|&\n]")


def literal(value):
    return isinstance(value, str) and bool(value) and not _EXPANDS.search(value)


def resolve_path(base, path):
    posix = os.path.expanduser(path).replace("\\", "/")
    match = _MSYS_DRIVE.match(posix)
    if match:
        posix = "%s:/%s" % (match.group(1).upper(), posix[3:])
    elif os.name == "nt" and (posix == "/tmp" or posix.startswith("/tmp/")):
        posix = os.path.join(tempfile.gettempdir(), posix[5:])
    return os.path.normpath(posix if os.path.isabs(posix) else os.path.join(base or ".", posix))


def program(words):
    try:
        at = _shell_lex.command_index(list(words))
    except Exception:  # noqa: BLE001 - a prefix the lexer cannot read: the first word that is no assignment
        at = 0
        while at < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[at]):
            at += 1
    env = dict(w.partition("=")[::2] for w in words[:at] if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w))
    return at, env


def _pieces(command, kind):
    text = _shell_lex.PowerShellText(command) if kind == "pwsh" else command
    try:
        return [(k, [[w.value for w in seg.words] for seg in segs], depth, segs)
                for k, _text, segs, depth in _shell_lex.walk(text)]
    except Exception:  # noqa: BLE001 - an unreadable command still splits on its separators
        rows = [part.split() for part in _SEPARATORS.split(str(command))]
        return [(kind or "sh", rows, 0, [None] * len(rows))]


def writes(command, cwd, kind=None):
    """[(path, place)] for each file `command` writes through an output redirect or a `tee` operand whose word is
    literal, resolved from the place's directory, in command order."""
    out = []
    for place in places(command, cwd, kind):
        targets = [r.target.value for r in getattr(place.segment, "redirects", ()) if ">" in r.op and r.target]
        at, _env = program(place.words)
        if at < len(place.words) and os.path.basename(place.words[at]).lower() in ("tee", "tee.exe"):
            targets += [w for w in place.words[at + 1:] if not w.startswith("-")]
        out += [(resolve_path(place.here, t), place) for t in targets if literal(t) and t not in ("/dev/null", "nul")]
    return out


def places(command, cwd, kind=None):
    out = []
    for piece_kind, rows, depth, segs in _pieces(command, kind):
        here = cwd
        for words, seg in zip(rows, segs):
            if not words:
                continue
            at, _env = program(words)
            name = os.path.basename(words[at]).lower() if at < len(words) else ""
            out.append(Place(piece_kind, words, here, depth, seg))
            if name in ("cd", "set-location", "sl", "chdir"):
                operands = [w for w in words[at + 1:] if not w.startswith("-")]
                here = resolve_path(here, operands[0]) if len(operands) == 1 and literal(operands[0]) else cwd
    return out
