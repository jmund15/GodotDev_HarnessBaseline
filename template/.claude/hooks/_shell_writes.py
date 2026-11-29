#!/usr/bin/env python3
"""The paths a shell command writes, read from its text: one extractor for the guards that judge a write by where it lands.

`written_targets(command, tool, cwd)` returns `Write(path, source, base, verb)` rows. `path` is the operand as typed,
`base` the directory the command runs in after any earlier `cd`, so the caller resolves `path` against `base` and applies
its own predicate (a governed harness file, the main checkout). `source` is the copied file of a `cp`/`mv`/`install`,
or the blob path of a redirected `git show <rev>:<path>` / `git cat-file -p <rev>:<path>`; `verb` is the command word.

Forms read: `>`/`>>` redirects, `tee`, `sed -i`/`perl -i`, `dd of=`, `cp`/`mv`/`install` (destination, `-t`,
`--target-directory`), an interpreter's inline code (heredoc body, `-c`/`-e`/`-Command`: `open(<path>, 'w')`,
`.write_text`, `shutil`/`os` copy and move, Node `writeFile*`, `[IO.File]::Write*`, the PowerShell cmdlets), and, for the
PowerShell tool, the same cmdlets and redirects. A path computed at run time is not decidable from the text.

`deleted_targets(command, cwd)` returns the same rows for what an inline python body deletes or moves away (os, shutil
and Path removals, a rename's or replace's source); `written_targets` never reports them.

`segment_states(command, cwd)` yields `(base, segment, words)` per simple command with `cd` tracked, for a caller that
reads a form this module does not own (a `git -C` writer).
"""
import os
import posixpath
import re
import sys
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _shell_lex import executable_spans, lex  # noqa: E402
from _shell_walk import resolve_cd  # noqa: E402

Write = namedtuple("Write", "path source base verb")

_UNRESOLVED = re.compile(r"[$`*?\[\]{}()~]")
_INTERPRETERS = {"python", "python3", "py", "node", "perl", "ruby", "pwsh", "powershell", "bash", "sh"}
_INLINE_FLAGS = {"-c", "-e", "-Command", "-command", "-"}
_COPIERS = {"cp", "mv", "install"}
_WRAPPERS = {"env", "command", "sudo", "nice", "time", "exec"}
_Q = r"(['\"`])"
_LIT = r"(?P<p>[^'\"`\n]+)"
_BODY_WRITES = [
    re.compile(r"open\(\s*" + _Q + _LIT + r"\1\s*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]"),
    re.compile(r"Path\(\s*" + _Q + _LIT + r"\1\s*\)\s*\.write_(?:text|bytes)\("),
    re.compile(r"Path\(\s*" + _Q + _LIT + r"\1\s*\)\s*\.open\(\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]"),
    re.compile(r"shutil\.(?:copy\w*|move)\([^,\n]+,\s*" + _Q + _LIT + r"\1"),
    re.compile(r"os\.(?:replace|rename)\([^,\n]+,\s*" + _Q + _LIT + r"\1"),
    re.compile(r"(?:writeFileSync|appendFileSync|writeFile)\(\s*" + _Q + _LIT + r"\1"),
    re.compile(r"\[(?:System\.)?IO\.File\]::(?:Write|Append)\w*\(\s*" + _Q + _LIT + r"\1"),
]
# A name bound to a path literal, at a line start or after `;`: the whole right-hand side is the literal, bare or in
# Path(...).
_BINDING = re.compile(r"(?:^|;)[ \t]*(\w+)\s*=\s*(?:Path\(\s*)?r?" + _Q + r"(?P<p>[^'\"`\n]+)\2\s*\)?[ \t]*(?=;|$)",
                      re.MULTILINE)
_DELETE_LIT = r"(?P<p>[^'\"`\n]*\w[^'\"`\n]*)"
_BODY_DELETES = [
    re.compile(r"shutil\.(?:move|rmtree)\(\s*" + _Q + _DELETE_LIT + r"\1"),
    re.compile(r"os\.(?:rename|replace|remove|unlink|rmdir|removedirs)\(\s*" + _Q + _DELETE_LIT + r"\1"),
    re.compile(r"Path\(\s*" + _Q + _DELETE_LIT + r"\1\s*\)\s*\.\s*(?:unlink|rmdir|rename|replace)\("),
]
_DELETE_CALL = r"(?:os\.(?:rename|replace|remove|unlink|rmdir|removedirs)|shutil\.(?:move|rmtree))\(\s*"
_DEF = re.compile(r"^[ \t]*def\s+(\w+)\(([^)]*)\)", re.MULTILINE)
_PS_TOKEN = re.compile(r"""'[^']*'|"[^"]*"|[^\s'"]+""")
_PS_CMDLETS = {"set-content", "add-content", "out-file", "new-item", "copy-item", "move-item"}
_PS_DESTINATION_ONLY = {"copy-item", "move-item"}
_PS_PATH_PARAMS = ("-path", "-literalpath", "-filepath", "-pspath")
_PS_SWITCHES = {"-append", "-force", "-nonewline", "-noclobber", "-whatif", "-confirm", "-passthru", "-recurse",
                "-asbytestream", "-usingtransaction"}


def _redirect_targets(segment):
    """Targets of the output redirects outside quoted data (`>`, `>>`, `>|`, `&>`; never an fd duplication)."""
    for seg in lex(segment):
        for r in seg.redirects:
            if r.op in (">", ">>", ">|", "&>", "&>>") and r.target is not None:
                yield r.target.value


def _args(segment):
    """The segment's words with redirects and leading `NAME=value` assignments removed."""
    words = [w.value for seg in lex(segment) for w in seg.words]
    while words and re.match(r"[A-Za-z_]\w*=", words[0]):
        words.pop(0)
    return words


def _verb(words):
    i = 0
    while i < len(words) and (re.match(r"^[A-Za-z_]\w*=", words[i]) or posixpath.basename(words[i]) in _WRAPPERS):
        i += 1
    return (posixpath.basename(words[i]).lower().removesuffix(".exe"), words[i + 1:]) if i < len(words) else ("", [])


def _lines(text):
    """The simple commands of PowerShell `text`, cut at `;`, newline and `|` outside quotes."""
    return [text[seg.start:seg.end] for seg in lex(text)]


def _ps_targets(text):
    found = []
    for line in _lines(text):
        tokens = [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in "'\"" else t for t in _PS_TOKEN.findall(line)]
        start = next((i for i, t in enumerate(tokens) if t.lower().lstrip("{(&") in _PS_CMDLETS), None)
        if start is None:
            continue
        cmdlet = tokens[start].lower().lstrip("{(&")
        named, positional, i = {}, [], start + 1
        while i < len(tokens):
            token, low = tokens[i], tokens[i].lower()
            if token.startswith("-") and len(token) > 1 and not token[1].isdigit():
                if low not in _PS_SWITCHES and i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
                    named[low] = tokens[i + 1]
                    i += 1
            else:
                positional.append(token)
            i += 1
        if cmdlet in _PS_DESTINATION_ONLY:
            target = named.get("-destination")
        else:
            target = next((named[p] for p in _PS_PATH_PARAMS if p in named), positional[0] if positional else None)
        if target:
            found.append(target)
    return found


def _bound_targets(body, use_for, path_only=False):
    """The literal each name in `body` is bound to at one of its uses; `use_for(name)` is the regex of those uses.
    `path_only` keeps the names bound as `Path(<literal>)`, for a method a plain string also has."""
    targets = []
    bindings = [(m.start(), m.group(1), m.group("p")) for m in _BINDING.finditer(body)
                if not path_only or re.search(r"=\s*Path\(", m.group(0))]
    for name in {b[1] for b in bindings}:
        for use in use_for(re.escape(name)).finditer(body):
            bound = [b for b in bindings if b[1] == name and b[0] < use.start()]
            if bound:
                targets.append(bound[-1][2])
    return targets


def _body_deletes(body):
    targets = [m.group("p") for rx in _BODY_DELETES for m in rx.finditer(body)]
    targets += _bound_targets(body, lambda name: re.compile(
        r"\b" + name + r"\.(?:unlink|rmdir|rename)\(|" + _DELETE_CALL + name + r"\s*[,)]"))
    return targets + _bound_targets(body, lambda name: re.compile(r"\b" + name + r"\.replace\("), path_only=True)


def _body_targets(body):
    targets = [m.group("p") for rx in _BODY_WRITES for m in rx.finditer(body)]
    targets += _bound_targets(body, lambda name: re.compile(
        r"\b" + name + r"\.write_(?:text|bytes)\(|open\(\s*" + name + r"\s*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]"))
    for m in _DEF.finditer(body):
        func, params = m.group(1), [p.split("=")[0].strip() for p in m.group(2).split(",")]
        for index, name in enumerate(params):
            if not name:
                continue
            aliases = [name] + re.findall(r"(?:^|;)[ \t]*(\w+)\s*=\s*(?:Path\(\s*)?" + re.escape(name)
                                          + r"\s*\)?[ \t]*(?=;|$)", body[m.end():], re.MULTILINE)
            names = "(?:" + "|".join(re.escape(a) for a in aliases) + ")"
            use = re.compile(r"\b" + names + r"\.write_(?:text|bytes)\(|open\(\s*" + names
                             + r"\s*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]")
            if not use.search(body, m.end()):
                continue
            for call in re.finditer(r"(?<![\w.])" + re.escape(func) + r"\(", body[m.end():]):
                args = body[m.end() + call.end():].split(")", 1)[0].split(",")
                if index < len(args):
                    literal = re.match(r"\s*r?" + _Q + r"([^'\"`\n]+)\1\s*$", args[index])
                    if literal:
                        targets.append(literal.group(2))
    return targets + _ps_targets(body)


def _inplace(verb, args):
    short = [a for a in args if a.startswith("-") and not a.startswith("--")]
    if verb == "perl":
        return any(re.match(r"-[pnlaw0-9]*i", a) for a in short)
    return "--in-place" in args or any(re.match(r"-[A-Za-z]*i", a) for a in short)


def _copy_writes(args, ops):
    for i, a in enumerate(args):
        directory = args[i + 1] if a in ("-t", "--target-directory") and i + 1 < len(args) else None
        if a.startswith("--target-directory="):
            directory = a.split("=", 1)[1]
        if directory is not None:
            sources = [o for o in ops if o != directory]
            return [(directory.rstrip("/\\") + "/" + posixpath.basename(s), s) for s in sources] or [(directory, None)]
    if len(ops) < 2:
        return []
    *sources, dest = ops
    if dest.endswith(("/", "\\")):
        return [(dest + posixpath.basename(s), s) for s in sources]
    return [(dest, s) for s in sources]


def _git_blob_source(args):
    """The path of the one committed blob a `git [-C dir] show|cat-file [-p] <rev>:<path>` prints, else None."""
    words, i = [], 0
    while i < len(args):
        if args[i] in ("-C", "-c") and i + 1 < len(args):
            i += 2
            continue
        words.append(args[i])
        i += 1
    if not words or words[0] not in ("show", "cat-file"):
        return None
    operands = [w for w in words[1:] if not w.startswith("-")]
    if len(operands) != 1 or ":" not in operands[0]:
        return None
    return operands[0].split(":", 1)[1].removeprefix("./") or None


def _segment_writes(verb, args, command):
    ops = [a for a in args if not a.startswith("-") or a == "-"]
    if verb == "tee":
        return [(p, None) for p in ops]
    if verb in ("sed", "gsed", "perl") and _inplace("perl" if verb == "perl" else "sed", args):
        scripted = any(a in ("-e", "-f") for a in args) or (
            verb == "perl" and any("e" in a for a in args if a.startswith("-") and not a.startswith("--")))
        return [(p, None) for p in (ops if scripted else ops[1:])]
    if verb == "dd":
        return [(a[3:], None) for a in args if a.startswith("of=")]
    if verb in _COPIERS:
        return _copy_writes(args, ops)
    if verb in _INTERPRETERS and (set(args) & _INLINE_FLAGS or "<<" in command):
        inline = [args[i + 1] for i, a in enumerate(args[:-1]) if a in _INLINE_FLAGS]
        return [(p, None) for p in _body_targets("\n".join(inline) + "\n" + command)]
    return []


def segment_states(command, cwd=""):
    """(base, segment, words) for each simple command outside quoted data; `cd <path>` moves `base` and yields nothing."""
    base = cwd
    for _start, _end, segment in executable_spans(command):
        words = _args(segment)
        verb, args = _verb(words)
        if verb == "cd" and args:
            if not _UNRESOLVED.search(args[-1]):
                base = resolve_cd(base, args[-1])
            continue
        yield base, segment, words


def deleted_targets(command, cwd=""):
    """The `Write` rows (verb = the interpreter) for each path an inline python body removes or moves away: os remove,
    unlink, rmdir, removedirs and a rename's or replace's source; shutil move's source and rmtree; Path unlink, rmdir and
    a rename's or replace's source. A name bound to a literal resolves as it does for `written_targets`."""
    found = []
    for base, _segment, words in segment_states(command, cwd):
        verb, args = _verb(words)
        if verb in _INTERPRETERS and (set(args) & _INLINE_FLAGS or "<<" in command):
            inline = [args[i + 1] for i, a in enumerate(args[:-1]) if a in _INLINE_FLAGS]
            found += [Write(p, None, base, verb) for p in _body_deletes("\n".join(inline) + "\n" + command)]
    return found


def written_targets(command, tool="Bash", cwd=""):
    """The `Write` rows for `command`, in the forms the module docstring lists."""
    if tool == "PowerShell":
        return [Write(p, None, cwd, "") for line in _lines(command)
                for p in _ps_targets(line) + list(_redirect_targets(line))]
    found = []
    for base, segment, words in segment_states(command, cwd):
        verb, args = _verb(words)
        blob = _git_blob_source(args) if verb == "git" else None
        found += [Write(p, blob, base, verb) for p in _redirect_targets(segment)]
        found += [Write(p, source, base, verb) for p, source in _segment_writes(verb, args, command)]
    return found
