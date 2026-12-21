#!/usr/bin/env python3
"""The code a shell command holds, read once: the one production every guard that reads shell code consumes.

    code(command, cwd=None, kind=None)   -> Piece  the command's own piece; its `children` are the bodies it runs
    pieces(command, cwd=None, kind=None) -> [Piece]  the command and every body it holds, depth first
    walk(command, cwd=None, kind=None)   -> (kind, text, segments, depth) for each shell piece, `_shell_lex.walk`'s shape

A `Piece` is one body of code: `kind` (`sh`, `pwsh`, `cmd`, or an interpreter family whose program it is: `py`,
`node`, `perl`, `ruby`), `text`, `depth` (0 for the command), `base` (the directory it starts in, None where the text
does not fix it), `values` (the walk's `LiteralValues` over a shell piece, started from the state it inherits),
`entry` (how it inherits the shell), `origin`, `at` (the offset of the segment that runs it in its parent's text),
`after` (it runs after that segment's program starts: git's code and hooks), `program` (it is the code the segment's
interpreter runs as its program: a script, stdin, a module, a `-c` operand; the write grammar reads it as that
program's code), `source` (where that program comes from), `place` (where git runs a body of git's), `chdir` (a
launcher's directory option the walk does not hold moved it, as an unread `env -C "$X"` does), `launcher` (a literal
`bash -c`/`eval` body's word reading, for a reader that rewrites the command) and `children`.

`entry`:
- `subshell`: a substitution, a heredoc a shell reads, what a shell reads on stdin: the parent's whole state.
- `child`: a `bash -c` body or a script a shell runs (`bash s.sh`, `./s.sh`), a command a Python program launches
  with no `env=`: the parent's exports plus the launcher's own environment edits.
- `current`: `eval`, `source` of a file the command wrote: the parent's state.
- `owned`: a program runs it as its own code: a `trap` action, `watch`, a shell `xargs` or `find` runs, `cmd /c`,
  `pwsh -Command`, git's code, a hook, each holding the exports the program inherits and the launcher's own edits, as
  `child` does; and a Python launch whose `env=` the program builds, which holds none.

The bodies a segment runs, each a child at the segment's offset:
- a substitution and a heredoc a shell reads (`_shell_lex.bodies`' first two parts);
- a launcher's program (`_shell_lex.literal_launcher_body`, else `_shell_lex.launched_bodies`), over the words as bash
  passes them (a word the walk does not hold keeps its source text, which a reader reads as code it cannot hold);
- the program an interpreter runs (`_program_source`): its `-c` operand, a script or module this command wrote, or
  its stdin (a heredoc, a here-string, a `<` file this command wrote, or what the pipe before it carries);
- a script this command wrote that `source`/`.` reads or that runs by its path, read as Python by its interpreter
  line;
- the code a git call runs (`_git_options.code`), each hook this command wrote that the call may run
  (`_git_options.hook_dirs`), and the configuration files this command wrote that git reads (`GIT_CONFIG_GLOBAL`,
  `GIT_CONFIG_SYSTEM`, `$HOME/.gitconfig`, the repository's `config`, and each `include.path`/`includeIf.*.path`
  they or a `-c` name): their code keys and hooks directories;
- the shell commands a Python program launches (`_shell_lex.python_launches`), each from its `cwd=` (a literal one
  places it, one the walk does not hold or an `os.chdir` leaves it `chdir`).

What the command writes is held by resolved path as it runs (redirects, `tee`, a copy of a file it wrote), with each
writer's output as the text: `echo` and `echo -e`, `printf` formatted, `cat` of a file it wrote, else what the writer
reads on stdin. The map is one for the whole command, so a body that writes a file a later body runs is read.

Where the reading stops: a file the command did not write (its text is not in the command), a value the walk does not
hold (`bash -c "$X"` is a piece whose text is `$X`), a relative file name from a directory the text does not fix,
code past `_shell_lex._MAX_DEPTH` bodies, a Python command the program computes, and an alias of git words in a
configuration file the command wrote (git reads it where the alias is named, `_git_commit.alias_expansion`). The
value engine (`_shell_walk.meaning`) reads `_shell_lex.walk`, the inline bodies only: it computes what the values
this walk stands on mean, and a written file reaches the current shell only through `source`, which it reads as code
it cannot hold. `may_set` and `bare_uses` read the same inline bodies as one list: a mention anywhere counts for
every shell, the side their readers (a floor's ownership and alias checks) fail closed on.
"""
import os
import posixpath
import re
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_options import (HERE, HOOKS, TOP, UNREAD, code as git_code, code_directory,  # noqa: E402
                          config_sets, hook_dirs, leading)
from _shell_lex import (_MAX_DEPTH, _NOEXEC, _SHELL_WORDS, POWERSHELLS, PROGRAM_WRAPPERS, PowerShellText,  # noqa: E402
                        base as program_name, command_parts, command_words, executable_index, is_python, launched_bodies, lex,
                        literal_launcher_body, python_launches)
from _shell_walk import (_ALLEXPORT, _ENV, _STICKY, _UNPROVABLE, _git_env_at, _head, body_meaning,  # noqa: E402
                         changed_environment, command_environment, command_readings, env_seed, expand_literal,
                         git_environment_name, is_git, literal_values, literal_word, resolve_path)
import _shell_writes as _writes  # noqa: E402

_SHELL_KINDS = ("sh", "pwsh", "cmd")
_SHELLS = {"bash", "sh"}
_SOURCERS = {"source", "."}
_MOVERS = ("cd", "pushd", "popd")
_CLOSERS = {"", "}", "done", "fi", "esac"}  # a segment that closes a compound: it pipes on what the compound printed
_GROUP_PIPE = re.compile(r"\s*\)\s*\|(?!\|)")  # a `( )` whose output is piped on; the pipe is no segment's `op`
_PYTHON_LINE = re.compile(r"#!.*python")
_ASSIGNMENT_WORD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# A directory no call names: the walk of a command whose directory is unknown starts here, so a file it writes and a
# file it runs by the same relative name meet; a reader sees every directory under it as None.
_NOWHERE = os.path.join(os.path.abspath(os.sep), "shell-code-unknown-directory-5c1e")
_INCLUDE_DEPTH = 10  # git follows includes this deep


@dataclass(eq=False)
class Piece:
    kind: str
    text: str
    depth: int
    base: object
    entry: str
    origin: str
    at: object = None
    after: bool = False
    program: bool = False
    source: object = None
    place: object = None
    launcher: object = None
    known: object = None
    inherit: bool = True
    chdir: bool = False
    meaning: object = None
    values: object = None
    parent: object = None
    children: list = field(default_factory=list)

    def bodies_at(self, offset):
        """The children the segment at `offset` of this piece's text runs, in the order the walk read them."""
        return [child for child in self.children if child.at == offset]

    def program_at(self, offset):
        """The child that is the program the segment at `offset` runs as an interpreter's code, else None."""
        return next((child for child in self.children if child.at == offset and child.program), None)


def code(command, cwd=None, kind=None):
    """The command's own `Piece`, every body it holds below it. `cwd` None is an unknown directory. Inside a
    `_git_commit.memoized` block (one payload) a command text, kind and directory is read once, and a reading with no
    directory takes the one the block already made at a known directory: it holds every body the unknown start holds,
    and places them, so the payload's readers share one production."""
    kind = kind or ("pwsh" if isinstance(command, PowerShellText) else "sh")
    text = str(command or "")
    memo = sys.modules.get("_git_commit")
    if memo is None or not hasattr(memo, "cached"):
        return _produce(text, cwd or None, kind)
    shared = ("shell_code", kind, text)
    if not cwd:
        return memo.cached(shared, lambda: _produce(text, None, kind))
    made = memo.cached(shared + (cwd,), lambda: _produce(text, cwd, kind))
    memo.cached(shared, lambda: made)
    return made


def pieces(command, cwd=None, kind=None):
    """The command's piece and every body it holds, depth first in the order the walk read them."""
    out, stack = [], [code(command, cwd, kind)]
    while stack:
        piece = stack.pop()
        out.append(piece)
        stack.extend(reversed(piece.children))
    return out


def walk(command, cwd=None, kind=None):
    """(kind, text, segments, depth) for the command and every shell body it holds (`_shell_lex.walk`'s shape): a
    piece of an interpreter's own language is no shell text, so it is passed over and the commands it launches are
    yielded."""
    for piece in pieces(command, cwd, kind):
        if piece.kind in _SHELL_KINDS:
            yield piece.kind, piece.text, lex(piece.text, piece.kind), piece.depth


def placed(directory):
    """`directory` as a reader sees it: None where it lies under the walk's unknown start."""
    if not isinstance(directory, str):
        return None
    here = os.path.normcase(os.path.abspath(resolve_path("", directory)))
    root = os.path.normcase(_NOWHERE)
    return None if here == root or here.startswith(root + os.sep) else directory


# -- the walk -------------------------------------------------------------------------------------------------------
def _produce(text, cwd, kind):
    top = Piece(kind, text, 0, cwd if cwd is not None else _NOWHERE, "top", "command")
    _read(top, ({}, []))
    for piece in pieces_of(top):
        piece.base = placed(piece.base)
    return top


def pieces_of(top):
    out, stack = [], [top]
    while stack:
        piece = stack.pop()
        out.append(piece)
        stack.extend(reversed(piece.children))
    return out


def _add(parent, child):
    child.parent = parent
    child.depth = parent.depth + 1
    parent.children.append(child)
    return child


def _repeats(parent, kind, text, base):
    """True when `parent` or a piece above it is the same code from the same directory: a hook that runs git, which
    runs that hook again, holds nothing a second reading adds."""
    node = parent
    while node is not None:
        if node.kind == kind and node.text == text and node.base == base:
            return True
        node = node.parent
    return False


def _read(piece, shared):
    """Fill `piece`'s values and children; `shared` is ({resolved path: text the command wrote there}, [the `git
    config` settings the command wrote]), one for the whole command."""
    if piece.kind not in _SHELL_KINDS:
        if piece.kind == "py" and piece.depth < _MAX_DEPTH:
            for launched in python_launches(piece.text):
                where, moved = piece.base, False
                if launched.cwd is None:
                    where, moved = None, True
                elif launched.cwd:
                    absolute = os.path.isabs(launched.cwd) or launched.cwd.startswith("/")
                    where = resolve_path(piece.base or "", launched.cwd) if absolute or piece.base else None
                scope = dict(known=piece.known, inherit=piece.inherit) if not launched.env else {}
                _read(_add(piece, Piece("sh", launched.command, 0, where, "owned" if launched.env else "child",
                                        "python", piece.at, chdir=moved, **scope)), shared)
        return
    text = piece.text
    body = PowerShellText(text) if piece.kind == "pwsh" else text
    # Every reader of the production decides at the call, so a directory `d=$(mktemp -d)` makes reads as its stand-in
    # path; a reader that keeps a word's string past the call refuses it (`_shell_writes.passed(stand_ins=False)`).
    values = literal_values(body, piece.base, inherit_environment=piece.inherit, known=piece.known,
                            meaning=piece.meaning, places=True)
    piece.values = values
    if piece.depth >= _MAX_DEPTH:
        return
    files = shared[0]
    piped, printed, group_end = "", [], None
    for seg in values.segments:
        if group_end is not None and _GROUP_PIPE.match(text, group_end):
            piped = "\n".join(printed)
        group_end = seg.end if seg.op == ")" else None
        entry = values.entry(seg.start)
        state = values.at(seg.start if entry is None else entry)  # a compound's closer runs from its entry
        here = state.get("PWD")
        _at, cmd_base, argv = _writes.command_at(seg.words, state, here)
        trap = bool(argv) and program_name(argv[0]) == "trap"
        if argv and is_python(argv[0]):
            argv = ["python3", *argv[1:]]
        verb, args = (_writes._base(argv[0]), argv[1:]) if argv else ("", [])
        segment = text[seg.start:seg.end]
        stdin = _stdin_text(seg, state, files, piped)
        meaning = values.meaning
        def child(kind, body, where, entry, origin, **kw):
            if not _repeats(piece, kind, body, where):
                _read(_add(piece, Piece(kind, body, 0, where, entry, origin, seg.start, **kw)), shared)

        for sub in seg.substitutions:
            child("sh", sub.body, here, "subshell", "inline", known=state, inherit=False,
                  meaning=body_meaning(meaning, sub.body))
        reads_only = verb in _NOEXEC and _writes._reads_only(args)  # `bash -n` reads its program and runs nothing
        interpreter = _writes.is_interpreter(verb) and not reads_only
        source, value = _writes._program_source(verb, args) if interpreter else (None, None)
        for heredoc in seg.heredocs:
            if source == "stdin" or reads_only:
                break  # the program the interpreter reads on stdin holds it, or no shell runs it
            if heredoc.reader in POWERSHELLS:
                child("pwsh", heredoc.body, here, "owned", "inline", meaning=body_meaning(meaning, heredoc.body))
            elif heredoc.reader in _SHELL_WORDS:
                child("sh", heredoc.body, here, "subshell", "inline", known=state, inherit=False,
                      meaning=body_meaning(meaning, heredoc.body))

        launcher = _launcher(segment, here, state)
        if launcher is not None:
            body, where, known, inherit, word = launcher
            child("sh", body.body, where, "child" if body.scoped else "current", "inline", known=known,
                  inherit=inherit, meaning=body_meaning(meaning, body.body), launcher=(body,) + word,
                  program=verb in _SHELLS, source="inline")
        else:
            readings = [literal_word(word, state) for word in seg.words]
            read = seg._replace(words=[word if reading is None else word._replace(value=reading)
                                       for word, reading in zip(seg.words, readings)])
            for kind, body in launched_bodies(read):
                child(kind, body, None if trap else cmd_base, "owned", "inline",
                      meaning=body_meaning(meaning, body), **_child_scope(segment, here, state))

        if interpreter:
            family = "py" if is_python(verb) else _writes._FAMILY[verb]
            family = "sh" if family == "shell" else family
            text_of = None
            if source == "script":
                text_of = files.get(_body_key(cmd_base, value))
            elif source == "module":
                text_of = files.get(_body_key(cmd_base, value.replace(".", "/") + ".py"))
            elif source == "stdin":
                text_of = stdin or None
            elif source == "inline" and family == "py":
                text_of = value
            if text_of is not None and not (family == "pwsh" and source == "inline"):
                if family == "sh":
                    entry, kw = ("subshell", dict(known=state, inherit=False)) if source == "stdin" else (
                        "child", _child_scope(segment, here, state))
                    child("sh", text_of, cmd_base, entry, "file" if source in ("script", "module") else "inline",
                          program=True, source=source, meaning=body_meaning(meaning, text_of), **kw)
                else:
                    owned = "owned" if family == "pwsh" else "child"
                    child(family, text_of, cmd_base, owned, "file" if source in ("script", "module") else "inline",
                          program=True, source=source, **_child_scope(segment, here, state))
        elif verb == "eval" or launcher is not None:
            pass
        else:
            program = argv[0] if argv else ""
            script = args[0] if verb in _SOURCERS and args else program if "/" in program else None
            written = files.get(_body_key(cmd_base, script)) if script else None
            if written:
                if _PYTHON_LINE.match(written):
                    child("py", written, cmd_base, "child", "file", **_child_scope(segment, here, state))
                elif verb in _SOURCERS:
                    child("sh", written, cmd_base, "current", "file", known=state, inherit=False,
                          meaning=body_meaning(meaning, written))
                else:
                    child("sh", written, cmd_base, "child", "file", meaning=body_meaning(meaning, written),
                          **_child_scope(segment, here, state))

        git_at = _git_program(seg.words, state)
        if git_at is not None:
            git_args = [_UNPROVABLE if word is None else word
                        for word in command_readings(seg.words[git_at:], state)[1:]]
            for kind, body, where, origin, place in _git_bodies(git_args, seg, state, git_at, cmd_base, shared):
                child(kind, body, where, "owned", origin, after=True, place=place,
                      meaning=None if kind != "sh" else body_meaning(meaning, body),
                      **_child_scope(segment, here, state))
            shared[1].extend(config_sets(git_args, unread=_UNPROVABLE))

        rows = []
        if verb in _writes._COPIERS or verb == "tee":
            _program, targets = _writes.program_writes(argv)
            rows = [t for t in targets or () if not t.removed and t.path is not None]
        if verb in _writes._COPIERS:  # a file this command wrote keeps its text under its new name
            for row in rows:
                source_key = _body_key(cmd_base, row.source) if row.source else None
                dest_key = _body_key(cmd_base, row.path)
                if dest_key is not None and source_key in files:
                    files[dest_key] = files[source_key]
        output = _output_text(verb, args, stdin, cmd_base, files)
        if output:
            written_to = [(dest, here, op in (">>", "&>>")) for dest, op, _typed in _writes.redirect_writes(seg, state)]
            written_to += [(row.path, cmd_base, False) for row in rows if verb == "tee"]
            for dest, dest_base, appends in written_to:
                key = _body_key(dest_base, dest)
                if key is not None:
                    files[key] = "%s\n%s" % (files.get(key, ""), output) if appends else output
        printed.append(output)
        piped = ""
        if seg.op in ("|", "|&"):
            piped = "\n".join(printed) if verb in _CLOSERS else output


# -- where a body starts ------------------------------------------------------------------------------------------------
def launcher_context(segment, cwd, exported, state):
    """(LauncherBody, directory, environment, parsed words, tokens, edited) for the literal `bash -c`/`eval` body the
    program of `segment` takes where the shell runs it itself, else None: `exported` is what the shell exports there,
    `state` its values. The environment is the exports, then the wrapper's own `NAME=value`, `env -u` and `env -i`
    edits ({name: value | None}); `edited` the names the wrapper edits (None: every one). A word before the body the
    walk does not hold leaves the directory unknown. The one reading of a launcher's scope (`_git_commit` rewrites
    through it)."""
    parsed = command_words(segment)
    words = parsed[0] if parsed is not None else [word for seg in lex(segment) for word in seg.words]
    readings = [literal_word(word, state) for word in words]
    tokens = [word.value if reading is None else reading for word, reading in zip(words, readings)]
    tokens, index = executable_index(tokens)
    body = literal_launcher_body(tokens, index)
    if body is None:
        return None
    if any(reading is None and not _ASSIGNMENT_WORD.match(token)  # a prefix value reads as an environment value
           for reading, token in zip(readings[:body.end], tokens)):
        cwd = None
    cwd, inherited, edited = _launch_env(tokens, index, readings, cwd, exported, state)
    return body, cwd, inherited, parsed, tokens, edited


def _launch_env(tokens, index, readings, cwd, exported, state):
    """(directory, environment, edited) of the program at `tokens[index]`: the wrapper's directory options move it,
    and the wrapper's environment edits (`command_parts`) apply to `exported`."""
    inherited, edited = dict(exported), set()
    _at, chdirs, edits = command_parts(tokens[:index])
    for where, start in chdirs:
        cwd = None if where is None or cwd is None else resolve_path(cwd, tokens[where][start:])
    for edit in edits:
        if edit[0] == "set":
            key, value = tokens[edit[1]].split("=", 1)
            reading = expand_literal(value, state)
            inherited[key] = _UNPROVABLE if reading is None else reading
            if edited is not None:
                edited.add(key)
        elif edit[0] == "clear":
            inherited = {key: None for key in set(inherited) | set(os.environ) if git_environment_name(key)}
            edited = None
        elif edit[1] is None or readings[edit[1]] is None:  # an `env -u` name the walk does not read
            inherited = {key: _UNPROVABLE for key in set(inherited) | set(os.environ) if git_environment_name(key)}
            edited = None
        else:
            inherited[tokens[edit[1]][edit[2]:]] = None
            if edited is not None:
                edited.add(tokens[edit[1]][edit[2]:])
    return cwd, inherited, edited


def _child_known(inherited, state, edited, allexport=False):
    """The state a child shell starts with from the environment its launcher hands it: each set name, and the export
    record (`_shell_walk.env_seed`); under code the parent could not read, anything may be exported."""
    known = {key: value for key, value in inherited.items() if value is not None}
    known[_ENV] = env_seed(inherited, state, edited)
    if state.get(_STICKY):
        known[_STICKY] = True
    if allexport:
        known[_ALLEXPORT] = frozenset((True,))
    return known


def _exported(state):
    return {**_git_env_at(state), **command_environment(state)}


def _launcher(segment, cwd, state):
    """(LauncherBody, directory, known state, inherit, (parsed words, tokens)) for `launcher_context`'s body: a scoped
    body (`bash -c`) holds its launcher's environment; `eval` holds the parent's state."""
    context = launcher_context(segment, cwd, _exported(state), state)
    if context is None:
        return None
    body, cwd, inherited, parsed, tokens, edited = context
    if not body.scoped:
        return body, cwd, state, False, (parsed, tokens)
    return body, cwd, _child_known(inherited, state, edited, body.allexport), True, (parsed, tokens)


def _child_scope(segment, cwd, state):
    """{known, inherit} for a script a shell runs from `segment` (`bash s.sh`, `./s.sh`): a child process, which holds
    the exports and the wrapper's edits, never the parent's unexported names."""
    parsed = command_words(segment)
    words = parsed[0] if parsed is not None else [word for seg in lex(segment) for word in seg.words]
    readings = [literal_word(word, state) for word in words]
    tokens = [word.value if reading is None else reading for word, reading in zip(words, readings)]
    tokens, index = executable_index(tokens)
    _cwd, inherited, edited = _launch_env(tokens, index, readings, cwd, _exported(state), state)
    return {"known": _child_known(inherited, state, edited), "inherit": True}


# -- the files the command writes ---------------------------------------------------------------------------------------
def _body_key(base, path):
    """The normalized path the command's written text is held under: from an unknown directory (base None) only an
    absolute path names one, else None."""
    if not path:
        return None
    resolved = resolve_path(base or "", path)
    if base is None and not (os.path.isabs(resolved) or resolved.startswith("/")):
        return None
    return os.path.normcase(os.path.normpath(resolved))


def _stdin_text(seg, state, files, piped):
    """What the lexed `seg` reads on stdin at `state`, as far as the command's own text holds it: its heredocs, a
    here-string, a `<` file this command wrote, else what the pipe before it carries. A here-string and a `<` name are
    each read as bash passes them (`_shell_writes.passed`)."""
    own = [hd.body for hd in seg.heredocs]
    redirects = [r for r in seg.redirects if r.target is not None and r.op in ("<<<", "<")]
    for redirect, word in zip(redirects, _writes.passed([r.target for r in redirects], state)):
        own.append(word if redirect.op == "<<<" else files.get(_body_key(state.get("PWD"), word), ""))
    return "\n".join(own) if own else piped


_ESCAPES = {"\\": "\\", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
            "v": "\v", '"': '"', "'": "'", "?": "?"}


def _escapes(text, octal_zero=False):
    """`text` with the backslash escapes `printf`'s format, `%b` and `echo -e` read; a `\\c` ends the output, which the
    second value says. An octal escape is `\\NNN` in a format and `\\0NNN` in `%b` and `echo -e` (`octal_zero`)."""
    out, i = [], 0
    while i < len(text):
        char = text[i]
        if char != "\\" or i + 1 >= len(text):
            out.append(char)
            i += 1
            continue
        nxt = text[i + 1]
        if nxt == "c":
            return "".join(out), True
        if nxt in _ESCAPES:
            out.append(_ESCAPES[nxt])
            i += 2
            continue
        digits = re.match(r"0([0-7]{0,3})" if octal_zero else r"([0-7]{1,3})", text[i + 1:])
        if digits:
            out.append(chr(int(digits.group(1) or "0", 8)))
            i += 1 + len(digits.group(0))
            continue
        hexa = re.match(r"x([0-9A-Fa-f]{1,2})", text[i + 1:])
        if hexa:
            out.append(chr(int(hexa.group(1), 16)))
            i += 1 + len(hexa.group(0))
            continue
        out.append(char)
        i += 1
    return "".join(out), False


_CONVERSION = re.compile(r"%([-+ #0]*)(\d*|\*)(?:\.(\d*|\*))?([diouxXfFeEgGcsbq%])")


def _printf(args):
    """What `printf` over `args` prints: its format with each conversion filled from the arguments, the format reused
    while arguments remain (bash's `printf`). `-v NAME` prints nothing; it assigns."""
    if args and args[0] == "-v":
        return ""
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        return ""
    fmt, rest, out = args[0], list(args[1:]), []
    while True:
        used, pieces_, i, stop = 0, [], 0, False
        while i < len(fmt) and not stop:
            if fmt[i] == "%":
                match = _CONVERSION.match(fmt, i)
                if match is None:
                    pieces_.append(fmt[i])
                    i += 1
                    continue
                conversion = match.group(4)
                if conversion == "%":
                    pieces_.append("%")
                else:
                    value = rest[used] if used < len(rest) else ""
                    used += 1
                    if conversion == "b":
                        value, stop = _escapes(value, octal_zero=True)
                    elif conversion == "c":
                        value = value[:1]
                    elif conversion in "diouxX" and not re.fullmatch(r"[-+]?\d+", value):
                        value = "0"
                    pieces_.append(value)
                i = match.end()
                continue
            end = fmt.find("%", i)
            end = len(fmt) if end < 0 else end
            literal, stop = _escapes(fmt[i:end])
            pieces_.append(literal)
            i = end
        out.append("".join(pieces_))
        rest = rest[used:]
        if stop or not rest or not used:
            return "".join(out)


def _echo(args):
    """What `echo` over `args` prints: its leading `-n`/`-e`/`-E` words are options, and `-e` reads escapes."""
    escape, i = False, 0
    while i < len(args) and re.fullmatch(r"-[neE]+", args[i]):
        for letter in args[i][1:]:
            escape = True if letter == "e" else False if letter == "E" else escape
        i += 1
    text = " ".join(args[i:])
    return _escapes(text, octal_zero=True)[0] if escape else text


def _output_text(verb, args, stdin, base, files):
    """What a command prints, as far as the command's own text holds it: `echo` and `printf` their words formatted,
    `cat` the files it names that this command wrote, an interpreter or a moving builtin nothing the text holds, and
    any other command what it reads."""
    if verb in _MOVERS:
        return ""
    if verb == "echo":
        return _echo(args)
    if verb == "printf":
        return _printf(args)
    if verb == "cat":
        names = [a for a in args if not a.startswith("-")]
        if names:
            return "\n".join(files.get(_body_key(base, a), "") for a in names)
    return "" if _writes.is_interpreter(verb) else stdin


# -- what a git call runs -----------------------------------------------------------------------------------------------
def _git_program(words, state):
    """The index of the lexed `words`' program where it is git, else None: past reserved words, `NAME=value`, `time`,
    `builtin`, `command` and the wrappers (`PROGRAM_WRAPPERS`), each word read as bash passes it. A `git` another
    program takes as an argument (`echo git ...`) is data."""
    head = _head(words)
    readings = [literal_word(word, state) for word in words]
    values = [word.value if reading is None else reading for word, reading in zip(words, readings)]
    index, _chdirs, _edits = command_parts(values[head:], through=PROGRAM_WRAPPERS)
    at = head + index
    return at if at < len(words) and is_git(readings[at]) else None


def _git_bodies(args, seg, state, at, base, shared):
    """[(kind, text, directory, origin, place)] for each piece of code the git call over `args` runs: its code
    (`_git_options.code`, with the configuration it reads from files this command wrote), then each hook it may run
    that this command wrote. A body runs where git runs it (`_git_options.code_directory`): the call's directory after a
    literal `-C`, unknown after an unread one or where `--git-dir`, `--work-tree`, `GIT_DIR` or `GIT_WORK_TREE` move
    the repository."""
    env = command_environment(state, seg.words, at) if state is not None else {}
    changed = changed_environment(env, state)
    globals_ = leading(args)[0]
    here = base
    for option in globals_:
        if option.name == "-C":
            here = None if here is None or option.value in (None, _UNPROVABLE) else resolve_path(here, option.value)
    moved = any(option.name in ("--git-dir", "--work-tree") for option in globals_) or any(
        env.get(name, os.environ.get(name)) is not None for name in ("GIT_DIR", "GIT_WORK_TREE"))
    files, persisted = shared
    config = _written_config(args, changed, state, here, files)
    out = [("sh", body.text, code_directory(body.place, here, moved), "git", body.place)
           for body in git_code(args, changed, unread=_UNPROVABLE, config=config).bodies]
    settings = list(persisted) + [tuple(item.partition("=")[::2]) for item in config if item != UNREAD]
    for text, where in _hook_bodies(args, changed, here, files, settings):
        out.append(("py" if _PYTHON_LINE.match(text) else "sh", text, where, "file", TOP))
    return out


def _ancestors(path):
    """`path` and each directory above it, nearest first."""
    out = [path]
    while True:
        parent = os.path.dirname(out[-1].rstrip("/\\") or out[-1])
        if not parent or parent == out[-1]:
            return out
        out.append(parent)


def _hook_bodies(args, env, here, files, persisted):
    """[(text, directory)] for each hook file this command wrote before the git call over `args` that the call may run
    (`_git_options.hook_dirs`, with each `core.hooksPath` an earlier `git config` of the command or a configuration
    file it wrote sets). A hook directory read from the top is looked up from each directory at or above the call's
    own, one of which is its top, and the hook runs at the top that holds it; an absolute one runs at the call's
    directory where that is the top. A `--git-dir` or template directory is read from the call's directory, and its
    hook runs where the text does not fix. A `-C` the text does not fix places the call nowhere, so no relative hook
    directory is read; a moved work tree leaves the hook's directory unfixed."""
    if not files:
        return []
    found, seen = [], set()
    moved = any(option.name == "--work-tree" for option in leading(args)[0]) or (
        env.get("GIT_WORK_TREE") is not None)
    for each in hook_dirs(args, env, persisted, unread=_UNPROVABLE):
        if each.path is None:
            continue
        absolute = os.path.isabs(each.path) or each.path.startswith("/")
        starts = [here] if each.base == HERE or absolute else ([] if here is None else _ancestors(here))
        for start in starts:
            for name in HOOKS:
                key = _body_key(start, posixpath.join(each.path, name))
                if key is None or key in seen or not files.get(key):
                    continue
                seen.add(key)
                top = (code_directory(TOP, start, False) if absolute else start) if each.place == TOP else None
                found.append((files[key], None if moved else top))
    return found


def _written_config(args, env, state, here, files):
    """The configuration items (`key=value`, or `UNREAD`) the git call over `args`, run with `env`, reads from files
    this command wrote: `GIT_CONFIG_GLOBAL` (else `$HOME/.gitconfig` and `$XDG_CONFIG_HOME/git/config`),
    `GIT_CONFIG_SYSTEM`, the repository's `config` (`--git-dir`/`GIT_DIR`, else `.git/config` at the top: each directory
    at or above the call's), and each file an `include.path` or `includeIf.*.path` in them or in a `-c` names (from
    the including file's directory)."""
    if not files:
        return []

    def held(name):
        value = env.get(name)
        if value is None and name not in env:
            value = state.get(name) if state is not None else None
        return None if value in (None, _UNPROVABLE) else value

    candidates = []  # (path, directory it is read from)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        if held(name):
            candidates.append((held(name), here))
    if not held("GIT_CONFIG_GLOBAL"):
        home, xdg = held("HOME"), held("XDG_CONFIG_HOME")
        if home:
            candidates.append((posixpath.join(home, ".gitconfig"), None))
        if xdg or home:
            candidates.append((posixpath.join(xdg or posixpath.join(home, ".config"), "git/config"), None))
    git_dir = [option.value for option in leading(args)[0] if option.name == "--git-dir"] or (
        [held("GIT_DIR")] if held("GIT_DIR") else [])
    if git_dir:
        if git_dir[-1] not in (None, _UNPROVABLE):
            candidates.append((posixpath.join(git_dir[-1], "config"), here))
    elif here is not None:
        candidates += [(".git/config", start) for start in _ancestors(here)]
    for option in leading(args)[0]:
        if option.name == "-c" and option.takes and option.value not in (None, _UNPROVABLE):
            key, _, value = option.value.partition("=")
            if key.lower() == "include.path" or (key.lower().startswith("includeif.") and key.lower().endswith(".path")):
                candidates.append((value, here))
    items, seen = [], set()

    def read(path, directory, depth):
        key = _body_key(directory, path)
        if key is None or key in seen or key not in files or depth > _INCLUDE_DEPTH:
            return
        seen.add(key)
        for item in config_items(files[key]):
            items.append(item)
            name, _, value = item.partition("=")
            if item != UNREAD and (name == "include.path" or (name.startswith("includeif.") and name.endswith(".path"))):
                read(value, os.path.dirname(key), depth + 1)

    for path, directory in candidates:
        read(path, directory, 0)
    return items


_SECTION = re.compile(r'\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\]|\\.)*)")?\s*\]')


def config_items(text):
    """Each item (`section[.subsection].key=value`, lowercase but the subsection) a git configuration file's `text`
    sets, `UNREAD` for a line it does not read: a bare key is `true`; a value is trimmed, its quotes and escapes read
    and its comment cut (git-config(1) CONFIGURATION FILE)."""
    items, section = [], None
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        while line.endswith("\\") and not line.endswith("\\\\") and i + 1 < len(lines):
            i += 1
            line = line[:-1] + lines[i]
        i += 1
        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue
        if stripped.startswith("["):
            match = _SECTION.match(stripped)
            if match is None:
                items.append(UNREAD)
                section = None
                continue
            name, sub = match.group(1), match.group(2)
            if sub is not None:
                section = name.lower() + "." + re.sub(r"\\(.)", r"\1", sub)
            elif "." in name:
                head, _, rest = name.partition(".")
                section = head.lower() + "." + rest
            else:
                section = name.lower()
            stripped = stripped[match.end():].strip()
            if not stripped or stripped[0] in "#;":
                continue
        key, eq, value = stripped.partition("=")
        key = key.strip()
        if section is None or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", key):
            items.append(UNREAD)
            continue
        items.append("%s.%s=%s" % (section, key.lower(), _config_value(value) if eq else "true"))
    return items


def _config_value(raw):
    out, quoted, i, pending = [], False, 0, ""
    raw = raw.strip()
    while i < len(raw):
        char = raw[i]
        if char == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            out.append(pending + {"n": "\n", "t": "\t", "b": "\b"}.get(nxt, nxt))
            pending = ""
            i += 2
            continue
        if char == '"':
            out.append(pending)
            pending = ""
            quoted = not quoted
        elif not quoted and char in "#;":
            break
        elif not quoted and char in " \t":
            pending += char
        else:
            out.append(pending + char)
            pending = ""
        i += 1
    return "".join(out)
