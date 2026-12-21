#!/usr/bin/env python3
"""The paths a shell command writes, read from its text: one extractor for the guards that judge a write by where it lands.

`written_targets(command, tool, cwd)` returns `Write(path, source, base, verb, at, scope, held)` rows. `path` is the
operand as bash passes it there (`passed`: a name the walk holds is read through its value, and `held` is True for
such a path; a word it does not hold keeps its text, so the caller keeps its posture for it), `base` the directory the command runs in as the shell walk holds it there at that segment
(`_shell_walk.literal_values`, the one directory model): known only where the command text fixes the shell's
directory on every path the shell can take to the command, None where it admits another directory (a branch, loop or
condition that may not run, a move that may fail before the write, an expansion, a glob, `CDPATH` that may redirect a
relative move, an unread `eval` or `source`, a redefined command, an option that changes what a later `cd` runs). A
wrapper's own directory option (`env -C`, `sudo -D`/`--chdir`) moves only the wrapped command; a redirect on the
segment still lands in the shell's directory. A caller places an absolute `path` still and treats a relative one
against None as unplaced. So the caller
resolves `path` against `base` and applies its own predicate (a governed harness file, the main checkout). `source` is
the copied file of a `cp`/`mv`/`install`, or the blob path of a redirected `git show <rev>:<path>` /
`git cat-file -p <rev>:<path>`; `verb` is the command word. `at` is the offset of the writing segment in the text it
stands in, for a caller that reads the shell's values there: the command itself (`scope` None), or for a write inside
shell code the call runs, `scope` = (that code, the directory it starts in, None when unknown).

Forms `written_targets` reads: `>`/`>>` redirects, `tee`, `sed -i`/`perl -i`, `dd of=`, `truncate`, `touch`, `shred`,
`cp`/`mv`/`install`/`ln` (destination, `-t`, `--target-directory`, a bundle), behind a reserved word or a wrapper
(`then`, `do`, `timeout 60`, `env`, `sudo`, `builtin`: `_shell_lex.command_prefix`), an interpreter's code
(`open(<path>, 'w')`, `.write_text`, `shutil`/`os` copy and move, Node `writeFile*`, `[IO.File]::Write*`, the
PowerShell cmdlets), and, for the PowerShell tool, the same cmdlets and redirects. It reads them in every piece of code
the command holds (`_shell_code.pieces`, the one production): the command, each body it runs (a substitution, `eval`,
`bash -c`, a trap's action, a shell `xargs` or `find` runs, stdin a shell reads, the code a git call runs, a Python
launch), and each file the command writes that a program then runs as code (a script, a sourced file, a hook, the
configuration git reads). A body's rows carry its `scope` and the directory the walk holds there; an interpreter's own
program (its `-c` operand, a script or module the command wrote, its stdin) is read at the segment that runs it. It
reports no removal: neither a remover's operand (`rm .claude/rules/x.md` yields no row) nor a move's source. A path
computed at run time is not decidable from the text.

`deleted_targets(command, cwd)` returns the same rows for what an interpreter's code removes or moves away (os, shutil
and Path removals, a rename's or replace's source), in every piece `written_targets` reads.

`program_writes(words)` is the one utility-operand grammar under both readers: the floor's write report
(`segment_writes`, over the words as bash passes them, which reads the removers and a move's source too) and the text
readers above. It fails closed: a command counts as writing only the paths its rows name when a row models it and the
shell runs the program the row is named for (a bare name while the call sets no PATH, or an absolute path), or the
walk trusts it to leave every path in place (`_shell_walk.leaves_paths`); any other command, code it reads only in
part, and git run with an environment or a same-call configuration that names a program, may write a path its words
do not name.
"""
import os
import posixpath
import re
import sys
from collections import namedtuple
from itertools import takewhile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_options import NO_OPTIONS, code as git_code, expanded, form as git_form, leading  # noqa: E402
from _shell_lex import command_prefix, is_python, lex, literal_launcher_body, may_split, options  # noqa: E402
from _shell_walk import (_UNPROVABLE, _head, changed_environment, command_environment, command_readings,  # noqa: E402
                         is_stand_in, leaves_paths,
                         literal_word, moves_configuration, names_program, resolve_path,
                         writes_named_file)

# `held`: the path reads a value the walk holds (a name the command or its environment sets), so the text alone does
# not spell it.
Write = namedtuple("Write", "path source base verb at scope held", defaults=(None, None, False))

_UNRESOLVED = re.compile(r"[$`*?\[\]{}()~]")
_OTHER_INTERPRETERS = {"node", "perl", "ruby", "pwsh", "powershell", "bash", "sh"}
_INLINE_FLAGS = {"-c", "-e", "-Command", "-command", "-"}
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
    """Targets of the output redirects outside quoted data (`>`, `>>`, `>|`, `&>`; never an fd duplication), as typed:
    the PowerShell reader's, which holds no shell values."""
    for seg in lex(segment):
        for r in seg.redirects:
            if r.op in (">", ">>", ">|", "&>", "&>>") and r.target is not None:
                yield r.target.value


def passed(words, state, stand_ins=True):
    """Each lexed word of `words` as bash passes it at `state` (`_shell_walk.literal_word`), or its text where the walk
    does not hold it, so a caller keeps the posture it documents for a word it cannot read. A caller that keeps a word's
    string past the call (a record path) passes `stand_ins=False`: a reading that holds a stand-in path, whose place
    the walk knows and whose name it does not (`_shell_walk.is_stand_in`), keeps its text too."""
    return [word.value if reading is None or (not stand_ins and is_stand_in(reading)) else reading
            for word, reading in zip(words, (literal_word(word, state) for word in words))]


def redirect_writes(seg, state):
    """[(target, op, spelled)] for the lexed `seg`'s output redirects (`>`, `>>`, `>|`, `&>`, `&>>`; never an fd
    duplication), each target as bash passes it at `state` (`passed`) and as the text spells it."""
    redirects = [r for r in seg.redirects if r.op in _OUTPUT_REDIRECTS and r.target is not None]
    return [(target, r.op, r.target.value) for r, target in zip(redirects, passed([r.target for r in redirects], state))]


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


def _string_spans(text):
    """(start, end) spans of the string literals in `text`, quotes included, so call-looking text a string merely
    names is data. A `#` comment skips to the line end; an unclosed single-line quote ends at the newline."""
    spans = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#" and (i == 0 or text[i - 1] in " \t\n;("):
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
        elif ch in "'\"`":
            triple = text[i:i + 3]
            if triple in ("'''", '"""'):
                end = text.find(triple, i + 3)
                end = n if end < 0 else end + 3
            else:
                j, end = i + 1, n
                while j < n:
                    if text[j] == "\\":
                        j += 2
                        continue
                    if text[j] == ch:
                        end = j + 1
                        break
                    if text[j] == "\n" and ch in "'\"":
                        end = j
                        break
                    j += 1
            spans.append((i, end))
            i = end
        else:
            i += 1
    return spans


def _in_string(pos, spans):
    return any(start <= pos < end for start, end in spans)


def _bound_targets(body, use_for, path_only=False, spans=()):
    """The literal each name in `body` is bound to at one of its uses; `use_for(name)` is the regex of those uses.
    `path_only` keeps the names bound as `Path(<literal>)`, for a method a plain string also has."""
    targets = []
    bindings = [(m.start(), m.group(1), m.group("p")) for m in _BINDING.finditer(body)
                if not _in_string(m.start(), spans) and (not path_only or re.search(r"=\s*Path\(", m.group(0)))]
    for name in dict.fromkeys(b[1] for b in bindings):
        for use in use_for(re.escape(name)).finditer(body):
            if _in_string(use.start(), spans):
                continue
            bound = [b for b in bindings if b[1] == name and b[0] < use.start()]
            if bound:
                targets.append(bound[-1][2])
    return targets


def _body_deletes(body):
    spans = _string_spans(body)
    targets = [m.group("p") for rx in _BODY_DELETES for m in rx.finditer(body) if not _in_string(m.start(), spans)]
    targets += _bound_targets(body, lambda name: re.compile(
        r"\b" + name + r"\.(?:unlink|rmdir|rename)\(|" + _DELETE_CALL + name + r"\s*[,)]"), spans=spans)
    return targets + _bound_targets(body, lambda name: re.compile(r"\b" + name + r"\.replace\("),
                                    path_only=True, spans=spans)


def _body_targets(body):
    spans = _string_spans(body)
    targets = [m.group("p") for rx in _BODY_WRITES for m in rx.finditer(body) if not _in_string(m.start(), spans)]
    targets += _bound_targets(body, lambda name: re.compile(
        r"\b" + name + r"\.write_(?:text|bytes)\(|open\(\s*" + name
        + r"\s*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]"), spans=spans)
    for m in _DEF.finditer(body):
        if _in_string(m.start(), spans):
            continue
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
                if _in_string(m.end() + call.start(), spans):
                    continue
                args = body[m.end() + call.end():].split(")", 1)[0].split(",")
                if index < len(args):
                    literal = re.match(r"\s*r?" + _Q + r"([^'\"`\n]+)\1\s*$", args[index])
                    if literal:
                        targets.append(literal.group(2))
    return targets + _ps_targets(body)


def _perl_inplace(args):
    """True when perl runs with `-i`, alone or after the switches perl bundles before it (`-pi`, `-0777pi`). Perl's
    switches are not GNU options, so `_shell_lex.options` does not read them."""
    return any(re.match(r"-[pnlaw0-9]*i", a) for a in args if a.startswith("-") and not a.startswith("--"))


def _git_blob_source(args):
    """The path of the one committed blob a `git [-C dir] show|cat-file [-p] <rev>:<path>` prints, else None."""
    words = args[leading(args)[1]:]
    if not words or words[0] not in ("show", "cat-file"):
        return None
    operands = [w for w in words[1:] if not w.startswith("-")]
    if len(operands) != 1 or ":" not in operands[0]:
        return None
    return operands[0].split(":", 1)[1].removeprefix("./") or None


# -- the one utility-operand grammar ----------------------------------------------------------------------------------
# A target: `path` as the words give it (None where a word it depends on is not one word the reader holds), `operand`
# the index into the words of the word that is the target's own path (None for a path composed from a directory and a
# source's name), `source` the copied file (provenance only, never where the copy lands), `removed` True for a removal
# or a move's source. A composed target the reader cannot hold keeps what its words fix of its destination: `name`,
# the file name it lands at, and `within`, the directory it lands in (each None when not held). `bound` is "multi"
# where a word the reader does not hold may split into several operands (an unquoted expansion or brace), so neither
# the target's directory nor its name is fixed, and "unknown" where the command may write a path its words do not
# name (`_UNREAD`). `subtree` is True where the effect reaches everything under the path
# as well as the path: a recursive remove, a directory removal, a move's source, a recursive copy's destination.
Target = namedtuple("Target", "path operand source removed name within bound subtree",
                    defaults=(None, None, False, None, None, None, False))
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# Each program's options as data for `_shell_lex.options`, the one reader of bundles, unique prefixes, values and `--`
# (GNU coreutils and sed `--help`): (short letters that take a value, long names, long names that take a value,
# aliases, short letters that take only an attached value). A long name that takes an optional value (`--backup`) is a
# plain long name, never a value one, so the next word stays an operand. A program with no row reads every word as an
# operand or a flag.
_COPY_LONG = ("archive", "attributes-only", "backup", "copy-contents", "debug", "dereference", "force", "interactive",
              "link", "no-clobber", "no-dereference", "no-preserve", "no-target-directory", "one-file-system",
              "parents", "preserve", "recursive", "reflink", "remove-destination", "sparse",
              "strip-trailing-slashes", "symbolic-link", "update", "verbose", "context", "help", "version")
_PROGRAMS = {
    # `-t DIR` / `--target-directory=DIR` names the directory a copy lands in.
    "cp": ("St", _COPY_LONG, ("suffix", "target-directory", "no-preserve", "sparse"),
           {"target-directory": "t", "suffix": "S", "recursive": "r", "archive": "a"}),
    "mv": ("St", ("backup", "context", "debug", "exchange", "force", "interactive", "no-clobber", "no-copy",
                  "no-target-directory", "strip-trailing-slashes", "update", "verbose", "help", "version"),
           ("suffix", "target-directory"), {"target-directory": "t", "suffix": "S"}),
    "ln": ("St", ("backup", "directory", "force", "interactive", "logical", "no-dereference", "no-target-directory",
                  "physical", "relative", "symbolic", "verbose", "help", "version"),
           ("suffix", "target-directory"), {"target-directory": "t", "suffix": "S"}),
    "install": ("gmoSt", ("backup", "compare", "debug", "directory", "preserve-context", "preserve-timestamps", "strip",
                          "no-target-directory", "verbose", "context", "help", "version"),
                ("group", "mode", "owner", "strip-program", "suffix", "target-directory"),
                {"group": "g", "mode": "m", "owner": "o", "suffix": "S", "target-directory": "t"}),
    "rm": ("", ("force", "interactive", "one-file-system", "no-preserve-root", "preserve-root", "recursive", "dir",
                "verbose", "help", "version"), (), {"recursive": "r"}),
    "unlink": NO_OPTIONS,
    "rmdir": ("", ("ignore-fail-on-non-empty", "parents", "verbose", "help", "version"), ()),
    "tee": ("", ("append", "ignore-interrupts", "output-error", "help", "version"), ()),
    "touch": ("rtd", ("no-create", "no-dereference", "help", "version"), ("time", "reference", "date"),
              {"reference": "r", "date": "d"}),
    "truncate": ("rs", ("no-create", "io-blocks", "help", "version"), ("reference", "size"),
                 {"reference": "r", "size": "s"}),
    "shred": ("ns", ("force", "remove", "verbose", "exact", "zero", "help", "version"),
              ("iterations", "size", "random-source"), {"iterations": "n", "size": "s"}),
    # `-i[SUFFIX]` / `--in-place[=SUFFIX]` edits in place; `-e`, `-f` and `-l` take the next word.
    "sed": ("efl", ("quiet", "silent", "regexp-extended", "separate", "unbuffered", "null-data", "zero-terminated",
                    "binary", "posix", "follow-symlinks", "sandbox", "debug", "in-place", "help", "version"),
            ("expression", "file", "line-length"), {"expression": "e", "file": "f", "line-length": "l",
                                                    "in-place": "i"}, "i"),
    "sort": ("kSTto", ("check", "merge", "unique", "stable", "reverse", "ignore-case", "ignore-leading-blanks",
                       "ignore-nonprinting", "dictionary-order", "general-numeric-sort", "human-numeric-sort",
                       "month-sort", "numeric-sort", "random-sort", "version-sort", "zero-terminated", "debug",
                       "help", "version"),
             ("key", "buffer-size", "temporary-directory", "field-separator", "output", "batch-size", "files0-from",
              "parallel", "random-source", "sort", "compress-program"),
             {"key": "k", "buffer-size": "S", "temporary-directory": "T", "field-separator": "t", "output": "o"}),
}
_COPIERS = ("cp", "mv", "ln", "install")
# The flag keys that make a copier or remover recursive (an alias lands a long name on its letter).
_RECURSIVE = {"cp": {"r", "R", "a"}, "rm": {"r", "R"}}
_REMOVERS = {"rm", "unlink", "rmdir"}
# Builtins that change only the shell's control flow or its positional parameters, so they write no path. The walk
# still reads `break` and `continue` as possibly moving (it does not model which loop commands they skip); that is a
# directory fact, never a write.
_NO_WRITE_BUILTINS = {"break", "continue", "shift"}
_EACH_OPERAND = {"tee", "truncate", "touch", "shred"}


# A write to a path the words do not name, beside the targets a command's words do name (held inline code may call a
# writer its body readers do not list).
_UNREAD = Target(None, bound="unknown")
# A write of one file its words do not name, which creates or truncates it and removes or moves no path: an unread word of
# git call whose option names a file is at most that file (`_git_options.FILE_OPTIONS`). `segment_writes` reads it as `_UNREAD`;
# the walk (`_shell_walk._proved_by_grammar`) is the one reader that tells them apart.
_FILE = Target(None, bound="file")

def _runs_nothing(text, path_set=False):
    """True when the shell code `text` is one program word the walk trusts to leave every path in place (`true`, `:`,
    `cat`), so the code a git call runs writes no path."""
    return len(text.split()) == 1 and leaves_paths(text.strip(), path_set)


def _git_env_runs(env, path_set=False):
    """True when the environment `env` a git invocation runs with (`_shell_walk.command_environment`'s overlay, the
    names whose value differs from the baseline: None is unset, `_UNPROVABLE` a value the shell does not hold) may
    make git run a program its words do not name: a program name (`_git_options.PROGRAM_ENV`) other than one word the
    walk trusts (`_runs_nothing`), or any value that moves where git finds its configuration or subcommands; or write
    a file it names (`writes_named_file`). An unset name adds none."""
    for name, value in (env or {}).items():
        if value is None:
            continue
        if moves_configuration(name) or writes_named_file(name, value):
            return True
        if names_program(name) and (value == _UNPROVABLE or not _runs_nothing(value, path_set)):
            return True
    return False


# A work-tree write: its paths are not named, and its repository's work tree outside the git directory holds them.
_WORKTREE = Target(None, bound="worktree", subtree=True)


def _git_writes(args, env=None, path_set=False, splits=None):
    """The targets of the git call over `args`, run with `env` (`_git_env_runs`); `splits` marks each word that may be
    several. [] when it writes no path outside its git directory, [`_WORKTREE`] for a work-tree writer, and a target
    per file its words name, as `_git_options.form` (the one reader of what a call writes) places each; else None: an
    environment that names a program or a configuration, an unread global word, a global option or `-c` key that may
    run a program, shell code the call runs (`_git_options.code`: a code option's value, the words after `bisect run`
    or `submodule foreach`, a `-c` or `git config` value of a key that names a command) unless every body is one word
    the walk trusts (`_runs_nothing`), code the words do not hold (an unread value, a key that may name a command,
    `--config-env`, an unread global word), a form that runs a program its words do not name, a file its words leave
    unnamed (a clone into the directory git runs in), a relative file once a global option moved the directory git
    resolves it from, or a subcommand no row holds (an alias, an extension). A configuration git already holds when
    the hook runs is the state the floor reads, as it reads an installed program."""
    if _git_env_runs(env, path_set):
        return None
    ran = git_code(args)
    if ran.unheld or not all(_runs_nothing(body.text, path_set) for body in ran.bodies):
        return None
    called, args = args, expanded(args)  # an alias the call sets for itself is the subcommand git runs
    if args is None:
        return None
    globals_, i = leading(args)
    if splits is not None and len(args) != len(called):
        splits = list(splits[:i]) + [False] * (len(args) - len(called) + 1) + list(splits[i + 1:])
    moved = any(option.name in ("-C", "--git-dir", "--work-tree") for option in globals_)
    if i >= len(args):
        return []
    sub, rest = args[i], args[i + 1:]
    form = git_form(sub, rest, splits=None if splits is None else splits[i + 1:])
    if form.extra == "any":
        return None
    targets = [_WORKTREE] if "tree" in form.kinds else []
    for file in form.files:
        if file.at is None and sub in ("init", "init-db"):
            continue  # the git directory `init` makes in the directory it runs in: no path outside its git directory
        if file.path is None or (moved and not (os.path.isabs(file.path) or file.path.startswith("/"))):
            return None  # the grammar does not know the directory git resolves the path from
        targets.append(Target(file.path, i + 1 + file.at, None, file.removed, subtree=file.subtree))
    return targets + [_FILE] if form.extra == "file" else targets


def _sed_runs_or_writes(script):
    """True when the GNU sed `script` may write a file or run a program: a `w`, `W` or `e` command, an `s` command
    whose flags hold `w` or `e`, or text the reader does not parse as a sed command."""
    i, n = 0, len(script)

    def past(at, delim):
        while at < n and script[at] != delim:
            at += 2 if script[at] == "\\" else 1
        return at + 1

    def line_end(at, stops="\n"):
        while at < n and script[at] not in stops:
            at += 1
        return at
    while i < n:
        c = script[i]
        if c in " \t\n;{}!,0123456789$~+":
            i += 1
        elif c == "/" or c == "\\":
            i = past(i + 1, "/") if c == "/" else past(i + 2, script[i + 1] if i + 1 < n else "")
            while i < n and script[i] in "IM":
                i += 1
        elif c in "wWe":
            return True
        elif c in "sy":
            if i + 1 >= n or script[i + 1] in "\\\n":
                return True
            delim = script[i + 1]
            i = past(past(i + 2, delim), delim)
            if c == "s":
                end = line_end(i, ";}\n")
                if set(script[i:end]) & {"w", "e"}:
                    return True
                i = end
        elif c in "aic":
            # its text runs to a newline no backslash escapes (`a\` then the text on the next lines)
            while i < n and script[i] != "\n":
                i += 2 if script[i] == "\\" else 1
        elif c in "#rR":
            i = line_end(i)
        elif c in ":bTtvqQlLz=dDgGhHnNpPxF":
            i = line_end(i + 1, ";}\n")
        else:
            return True
    return False


def _sed_targets(args):
    """(scripts, in_place, file operands) of a GNU sed call over `args`, or None when a script is not one the reader
    holds: an unread word, `-f`/`--file`, or no script at all."""
    if None in args:
        return None
    parsed = options(list(args), *_PROGRAMS["sed"])
    if "f" in parsed.flags:
        return None  # `-f`, or `--file` by any prefix: the script is a file the reader does not hold
    scripts, operands = list(parsed.values.get("e", ())), list(parsed.operand_at)
    if not scripts:
        if not operands:
            return None
        scripts, operands = [args[operands[0]]], operands[1:]
    return scripts, bool(parsed.flags & {"i", "in-place"}), operands


# `find`'s actions that write a named file, delete, or run a program (GNU findutils); any other expression prints.
_FIND_ACTIONS = ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls")


def _find_writes(args):
    """[] for a `find` that only prints, else None: an action that writes, deletes or runs a program, or an unread
    word that may be one."""
    return None if any(arg is None or arg in _FIND_ACTIONS for arg in args) else []


def _sort_targets(args):
    """The targets of a GNU `sort` over `args`: its `-o`/`--output` file (any unique prefix, a bundle), [] when it
    names none, else None: `--compress-program` (by any prefix it shares) runs a program, and an unread word may be
    either."""
    if None in args:
        return None
    parsed = options(list(args), *_PROGRAMS["sort"])
    if "compress-program" in parsed.flags:
        return None
    # A value of its own word is the target's operand; an attached one is part of an option word. A missing or empty
    # value names no file (sort refuses it and writes nothing).
    return [Target(value, at if at is not None and args[at] == value else None)
            for value, at in zip(parsed.values.get("o", ()), parsed.where.get("o", ())) if value]


def _names_row(word, path_set):
    """True when the shell runs the program the program word `word`'s name says, so a grammar row may read its
    command: a bare name while the call sets no PATH (a PATH the call sets may resolve it to any program), or an
    absolute path. A relative path names a file below the shell's directory, which no row models."""
    posix = word.replace("\\", "/")
    if "/" not in posix:
        return not path_set
    return posix.startswith("/") or bool(re.match(r"[A-Za-z]:/", posix))


def _base(word):
    return posixpath.basename(word.replace("\\", "/")).lower().removesuffix(".exe")


base = _base  # the program a word names, as every row keys it


def is_interpreter(verb):
    """True when the program name `verb` (`base` of a word) is an interpreter whose code a body reader reads: any
    Python spelling (`_shell_lex.is_python`) or a name in `_OTHER_INTERPRETERS`."""
    return is_python(verb) or verb in _OTHER_INTERPRETERS


def _name(source):
    return posixpath.basename(source.replace("\\", "/")) or None


def _copy_targets(verb, args, splits=()):
    """The targets of a copy, move, link or install over its resolved `args`: the destination, or each source's place
    in a target directory (`-t`, `--target-directory` by any unique prefix, a bundle), and for a move each source,
    removed. A source the reader cannot hold leaves the file name in a target directory unknown, never the directory:
    the copy lands in the directory its destination names, wherever the source is. A destination that may be an
    existing directory also takes each source inside it, at the source's name. `splits` marks each arg that may split
    into several words: without a target directory such a word may carry options or shift the destination, so every
    target is "multi"."""
    parsed = _read_operands(args, _PROGRAMS[verb])
    operands = [(index, args[index]) for index in parsed.operand_at]
    directory = None
    if parsed.values.get("t"):
        # the last `-t`; a missing or empty value leaves the directory unknown, never the current one
        directory = (parsed.values["t"][-1] or None, parsed.where["t"][-1])
    split = [index for index, flag in enumerate(splits) if flag]
    if split and (directory is None or directory[1] in split):
        multi = [Target(None, None, None, False, None, None, "multi")]
        return multi + ([multi[0]._replace(removed=True)] if verb == "mv" else [])
    if directory is not None:
        place, at = directory
        sources = operands
        out = []
        for _index, source in sources:
            if place is None or source is None:
                out.append(Target(None, None, source, False, None if source is None else _name(source), place))
            else:
                out.append(Target(place.rstrip("/\\") + "/" + posixpath.basename(source.replace("\\", "/")), None,
                                  source))
        out = out or [Target(place, at if place is not None else None)]
    elif len(operands) < 2:
        out = [Target(None, index) for index, value in operands if value is None]
        sources = []
    else:
        *sources, (at, dest) = operands
        if dest is None:
            out = [Target(None, at)] + [Target(None, None, source, False, _name(source), None)
                                        for _index, source in sources if source is not None]
        elif dest.endswith(("/", "\\")):
            out = [Target(dest + posixpath.basename(source.replace("\\", "/")), None, source) if source is not None
                   else Target(None, None, None, False, None, dest) for _index, source in sources]
        else:
            out = [Target(dest, at, source) for _index, source in sources]
            # an existing directory takes each source inside it, at the source's name
            out += [Target(None, None, source, False, None if source is None else _name(source), dest)
                    for _index, source in sources]
    if _recursive(verb, args, parsed):
        out = [target._replace(subtree=True) for target in out]
    if verb == "mv":
        out += [Target(source, index, None, True, subtree=True) for index, source in sources]
    return out


def _read_operands(args, table):
    """`_shell_lex.options` over `args` under `table`, an unread (None) word read as an operand: a word the reader does
    not hold stands for one operand, and `splits` says where it may be more."""
    return options(["" if arg is None else arg for arg in args], *table)


def _recursive(verb, args, parsed=None):
    """True when `verb` (a `cp` or `rm`) runs recursively over `args`: one of its recursive options, a long name by any
    unique prefix (an ambiguous prefix counts), or an unread word before `--`, which may be one. `parsed` is
    `_read_operands`' reading of `args`, when the caller holds it."""
    letters = _RECURSIVE.get(verb)
    if not letters:
        return False
    before = args[:args.index("--")] if "--" in args else args
    if None in before:
        return True
    return bool((parsed or _read_operands(args, _PROGRAMS[verb])).flags & letters)


def program_writes(words, *, code="", splits=None, leaves=None, path_set=False, env=None):
    """(verb, targets) for one command's words from its program word on, each the one word bash passes, or None where
    it is not one: the paths it writes and removes, as `Target` rows whose `operand` indexes `words`. The one grammar
    the floor's write report and this module's guards read. `targets` is None when the command may write a path its
    words do not name: an unread program word, a wrapper option, code the reader does not hold (unread inline code, a
    script file), a git call `_git_writes` does not prove (an unread word it proves only as one output file is the `_FILE` target), and any program no row names that the walk does not trust
    to leave every path in place: `leaves`, the walk's verdict on this command, else `_shell_walk.leaves_paths` of its
    program word. A target with bound "unknown" (`_UNREAD`) marks such a write beside the targets the words do name:
    held inline code the walk does not read as commands (a literal `bash`/`sh` body is read there), perl code, a sed
    script that writes or runs a program; bound "worktree" (`_WORKTREE`) marks a git work-tree write. `code` is
    inline code it reads besides its words (a heredoc body). `splits`, beside
    `words`, marks each word bash may split into several (`may_split`); a copier then reads them (`_copy_targets`).
    A row models a program by its name, so it reads a command only where the shell runs that program (`_names_row`;
    `path_set`, the call may set PATH); elsewhere only the walk's own `leaves` proves no path. `env` is the
    environment the command runs with apart from its baseline's (`_git_env_runs`). Every option is keyword-only: the
    flags and the environment share no type a swap would fail on."""
    splits = list(splits) if splits is not None else [False] * len(words)
    at = 0
    while at < len(words):
        word = words[at]
        if word is None:
            return "", None
        if _ASSIGNMENT.match(word):
            at += 1
            continue
        name = _base(word)
        if name not in _WRAPPERS:
            break
        if not _names_row(word, path_set):
            return name, None
        at += 1
        while name == "env" and at < len(words) and words[at] is not None and _ASSIGNMENT.match(words[at]):
            key, _, value = words[at].partition("=")
            env = dict(env or {}, **{key: value})
            at += 1
        if at < len(words) and (words[at] is None or words[at].startswith("-")):
            return name, None  # a wrapper option may move the directory or the program: no place is proved
    if at >= len(words):
        return "", []
    verb, args, first = _base(words[at]), words[at + 1:], at + 1
    if words[at] in _NO_WRITE_BUILTINS:
        return verb, []
    if not _names_row(words[at], path_set):
        return verb, [] if leaves else None

    def rows(targets):
        return [t._replace(operand=None if t.operand is None else t.operand + first) for t in targets]

    def each(values, removed=False, subtree=False):
        return [Target(value, index, None, removed, subtree=subtree) for index, value in values]
    held = [arg for arg in args if arg is not None]
    if verb in _COPIERS:
        return verb, rows(_copy_targets(verb, args, splits[first:]))
    if verb in _EACH_OPERAND or verb in _REMOVERS:
        parsed = _read_operands(args, _PROGRAMS[verb])
        operands = [(index, args[index]) for index in parsed.operand_at]
        if verb in _EACH_OPERAND:
            return verb, rows(each(operands))
        return verb, rows(each(operands, True, verb == "rmdir" or _recursive(verb, args, parsed)))
    if verb == "dd":
        return verb, rows([Target(None if arg is None else arg[3:], i) for i, arg in enumerate(args)
                           if arg is None or arg.startswith("of=")])
    unread = len(held) < len(args)
    if verb in ("sed", "gsed"):
        parsed = _sed_targets(args)
        if parsed is None:  # a script the reader does not hold
            read = _read_operands(args, _PROGRAMS["sed"])
            edits = unread or bool(read.flags & {"i", "in-place"})
            return verb, rows(each([(i, args[i]) for i in read.operand_at]) if edits else []) + [_UNREAD]
        scripts, in_place, files = parsed
        return verb, rows(each([(i, args[i]) for i in files]) if in_place else []) + (
            [_UNREAD] if any(_sed_runs_or_writes(script) for script in scripts) else [])
    if verb == "perl":  # its code is never read, so it may write any path besides the files it edits in place
        if not unread and not _perl_inplace(held):
            return verb, [_UNREAD]
        operands = [(i, arg) for i, arg in enumerate(args) if arg is None or not arg.startswith("-") or arg == "-"]
        scripted = unread or any(a in ("-e", "-f") for a in held) or any(
            "e" in a for a in held if a.startswith("-") and not a.startswith("--"))
        return verb, rows(each(operands if scripted else operands[1:])) + [_UNREAD]
    if is_interpreter(verb):
        inline = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg in _INLINE_FLAGS]
        if any(body is None for body in inline) or (not inline and not code):
            return verb, None  # code the reader does not hold (unread inline code, a script file) may write any path
        body = "\n".join(inline) + "\n" + code
        # The body readers do not say which call matched (`copytree`, `move` and `rmtree` reach a subtree), so each
        # inline write and removal reaches its subtree. They read only the calls they list, so the body may also
        # write a path they do not name.
        # A literal `bash`/`sh` body, and a heredoc a shell reads, run as commands the walk reads one by one.
        walked = verb in ("bash", "sh") and (literal_launcher_body(
            [word if word is not None else "" for word in words[at:]], 0) is not None if inline else bool(code))
        return verb, [Target(path, subtree=True) for path in _body_targets(body)] + [
            Target(path, None, None, True, subtree=True) for path in _body_deletes(body)] + ([] if walked else [_UNREAD])
    if verb == "git":
        targets = _git_writes(args, env, path_set, splits[first:])
        return verb, None if targets is None else rows(targets)
    if verb == "find":
        return verb, _find_writes(args)
    if verb == "sort":
        targets = _sort_targets(args)
        return verb, None if targets is None else rows(targets)
    return verb, [] if (leaves if leaves is not None else leaves_paths(words[at], path_set)) else None


def _chdir_target(base, value):
    """The directory a wrapper's directory option value names from `base`, None when the value names none: an
    empty or unheld value names no directory, and from an unknown base only an absolute path names one."""
    if not value:
        return None
    if base is None:
        resolved = resolve_path("", value)
        return resolved if (os.path.isabs(resolved) or resolved.startswith("/")) else None
    return resolve_path(base, value)


def _wrapper_directory(base, chdirs, words, state):
    """`base` after the wrapper directory options `chdirs` (`command_prefix`) over the lexed `words` at `state`:
    each operand is the one word bash passes (`literal_word`); one the state does not hold leaves the directory
    unknown."""
    for index, prefix in chdirs:
        if index is None or index >= len(words):
            return None
        reading = literal_word(words[index], state)
        if reading is None:
            return None
        base = _chdir_target(base, reading[prefix:] if prefix else reading)
        if base is None:
            return None
    return base


def command_at(words, state, base=None):
    """(program index, directory the wrapped program runs in, argv) for the lexed `words` at `state`, `base` the
    shell's directory. Each word is read as bash passes it (`passed`): the program sits where `command_prefix` reads
    it, a wrapper directory option moves only that program and its children, and `argv` is the words from the program
    on, a git call's words before its subcommand as `_shell_walk.command_readings` reads them. The one reading of a
    segment's command for the path reader and the production's file map."""
    state = state or {}
    at, chdirs = command_prefix(passed(words, state), through=("sudo", "builtin"))
    argv = [word.value if reading is None else reading
            for word, reading in zip(words[at:], command_readings(words[at:], state))]
    return at, _wrapper_directory(base, chdirs, words, state), argv


def deleted_targets(command, cwd=""):
    """The `Write` rows (verb = the interpreter) for each path an interpreter's code removes or moves away: os remove,
    unlink, rmdir, removedirs and a rename's or replace's source; shutil move's source and rmtree; Path unlink, rmdir and
    a rename's or replace's source. A name bound to a literal resolves as it does for `written_targets`; `base` is
    None where the command text admits more than one directory. The same reading finds them as finds the writes
    (`_targets` over `_shell_code.pieces`): a delete in any code the command holds is found where its write would be."""
    return _targets(command, "Bash", cwd)[1]


# -- the code an interpreter runs ---------------------------------------------------------------------------------------
_SHELLS = {"bash", "sh"}
# Per interpreter family: the options whose value is the next word, and the option that takes inline code.
_VALUE_OPTIONS = {
    "python": {"-W", "-X", "--check-hash-based-pycs"},
    "node": {"-r", "--require", "--import", "--loader", "-C", "--conditions"},
    "shell": {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"},
    "perl": {"-I", "-M"},
    "ruby": {"-I", "-r", "-C"},
    "pwsh": {"-executionpolicy", "-ep", "-ex", "-version", "-workingdirectory", "-wd", "-outputformat", "-inputformat",
             "-windowstyle"},
}
_CODE_OPTION = {
    "python": re.compile(r"-[bBdEhiIOPqRsSuvx]*c$"),
    "node": re.compile(r"(?:-e|-p|--eval|--print)$"),
    "shell": re.compile(r"-[a-zA-Z]*c$"),
    "perl": re.compile(r"-[a-zA-Z0-9]*[eE]$"),
    "ruby": re.compile(r"-e$"),
    "pwsh": re.compile(r"-(?:c|command)$", re.IGNORECASE),
}
_FAMILY = {"node": "node", "bash": "shell", "sh": "shell", "perl": "perl", "ruby": "ruby", "pwsh": "pwsh",
           "powershell": "pwsh"}


def _reads_only(args):
    """True when a shell's leading options carry `-n`: it reads the program and runs nothing. An option that takes a
    value (`-o pipefail`, `-O extglob`, `--rcfile r`) is read with it; `-c` ends the options at its command string."""
    i = 0
    while i < len(args) and args[i][:1] in ("-", "+") and args[i] not in ("-", "--"):
        arg = args[i]
        if re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", arg):
            return True
        if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", arg):
            return False
        i += 2 if arg in _VALUE_OPTIONS["shell"] else 1
    return False


def _program_source(verb, args):
    """Where the interpreter `verb` takes its program from over `args`: ("inline", code), ("script", path),
    ("stdin", None), or ("module", name) for `python -m`, whose stdin is data."""
    family = "python" if is_python(verb) else _FAMILY[verb]
    i = 0
    while i < len(args):
        arg = args[i]
        following = args[i + 1] if i + 1 < len(args) else ""
        option = arg.lower() if family == "pwsh" else arg
        if arg == "-":
            return "stdin", None
        if arg == "--":
            return ("script", following) if following else ("stdin", None)
        if family == "pwsh" and option in ("-file", "-f"):
            return ("stdin", None) if following in ("", "-") else ("script", following)
        if _CODE_OPTION[family].match(arg):
            return ("stdin", None) if family == "pwsh" and following == "-" else ("inline", following)
        module = re.match(r"-[bBdEhiIOPqRsSuvx]*m(.*)", arg) if family == "python" else None
        if module:
            return "module", module.group(1) or following
        if family == "shell" and re.match(r"-[a-bd-zA-Z]*s[a-bd-zA-Z]*$", arg):
            return "stdin", None
        if option in _VALUE_OPTIONS[family]:
            i += 2
        elif arg.startswith("-") or (family == "shell" and arg.startswith("+")):
            i += 1
        else:
            return "script", arg
    return "stdin", None


def written_targets(command, tool="Bash", cwd=""):
    """The `Write` rows for `command`, in the forms the module docstring lists. `cwd` None is an unknown directory:
    only an absolute target is then placeable, and a relative one is still reported with `base` None."""
    return _targets(command, tool, cwd)[0]


def _targets(command, tool, cwd):
    """`(writes, deletes)`: the `Write` rows for what `command` writes and for what an inline interpreter body in it
    removes or moves away (`deleted_targets`), over every piece of code it holds (`_shell_code.pieces`, the one
    production: the command, each body it runs, and each file it writes that a program then runs as code). A shell
    piece is read segment by segment from the directory and values the walk holds there, and a row inside a body
    carries that body's `scope`. A Python piece a program runs by its interpreter line (a script, a hook) is read by
    its patterns; an interpreter's own program is read at its segment (`program_writes`' `code`)."""
    if tool == "PowerShell":
        return [Write(p, None, cwd, "") for line in _lines(command)
                for p in _ps_targets(line) + list(_redirect_targets(line))], []
    import _shell_code  # the production reads this module's grammar, so it loads after it

    found, deleted = [], []
    for piece in _shell_code.pieces(command, cwd or None):
        if piece.kind == "py" and not piece.program:
            outer = piece.parent
            scope = None if outer is None or outer.depth == 0 else (outer.text, outer.base)
            found += [Write(p, None, piece.base, "python3", piece.at, scope) for p in _body_targets(piece.text)]
            deleted += [Write(p, None, piece.base, "python3", piece.at, scope) for p in _body_deletes(piece.text)]
            continue
        if piece.kind != "sh":
            continue  # another language's program is read by its interpreter's row, at the segment that runs it
        scope = None if piece.depth == 0 else (piece.text, piece.base)
        values = piece.values
        for seg in values.segments:
            state = values.at(seg.start)
            base = _shell_code.placed(state.get("PWD"))
            at, cmd_base, argv = command_at(seg.words, state, base)  # past `then`, `do`, `timeout 60`, `env X=1`
            spelled = [word.value for word in seg.words[at:]]
            if argv and is_python(argv[0]):
                argv = ["python3", *argv[1:]]
            verb, args = (_base(argv[0]), argv[1:]) if argv else ("", [])
            blob = _git_blob_source(args) if verb == "git" else None
            found += [Write(p, blob, base, verb, seg.start, scope, p != typed)
                      for p, _op, typed in redirect_writes(seg, state)]
            code = "\n".join(hd.body for hd in seg.heredocs)
            if is_interpreter(verb):
                source, value = _program_source(verb, args)
                program = piece.program_at(seg.start)
                if source in ("script", "module", "stdin"):
                    code = program.text if program is not None and program.source == source else ""
                elif source == "inline" and not any(a in _INLINE_FLAGS for a in args):
                    code = value  # a bundled flag (`-lc`); `program_writes` reads the word after an exact one itself
            _program, targets = program_writes(argv, code=code)

            def held(target):
                """True when the target's own word, or for a path composed from several words any word, reads a
                held value."""
                if target.operand is None:
                    return argv[1:] != spelled[1:]
                return argv[target.operand] != spelled[target.operand]
            found += [Write(t.path, t.source, cmd_base, verb, seg.start, scope, held(t)) for t in targets or ()
                      if not t.removed and t.path is not None]
            if is_interpreter(verb):
                deleted += [Write(t.path, None, cmd_base, verb, seg.start, scope, held(t)) for t in targets or ()
                            if t.removed and t.path is not None]
    return found, deleted


_OUTPUT_REDIRECTS = (">", ">>", ">|", "&>", "&>>")
# One destination of a segment's write, with its constraint resolved once: `bound` "held" (`reading` is the path as
# bash passes it), "fixed" (`name`, the file name it lands at, and `within`, the directory it lands in, are what facts
# about the destination fix, each None when nothing does), "multi" (a word that may split into several operands: no
# constraint) or "unknown" (no constraint). `word` is the lexed word that is the destination itself (a redirection
# target, a `tee` operand, a copy's destination), else None; it places a redirection, never a constraint. `subtree`
# says the write is exact (False: the one path) or reaches everything under it too (True, `Target.subtree`).
Dest = namedtuple("Dest", "reading word removed name within bound subtree",
                  defaults=(False, None, None, "held", False))
# The write a command may make to a path its words do not name (an unread program word, a wrapper option, inline code
# the reader does not hold): compared by identity.
UNNAMED = Dest(None, None, bound="unknown")


def _word_bound(word, split_ok):
    """(name, within, bound) a destination word the reader does not hold fixes: its last path component when that holds
    no expansion or glob, and its directory part when that is literal and nothing after it can add a path component.
    Arity and containment are separate facts: an expansion after the literal head, quoted or not, may carry `/` and
    `..`, so it fixes no directory; a glob in the last part stays under it (the rule `_delete_targets` applies). A
    word that may split fixes nothing ("multi"), unless the shell refuses the split (`split_ok` False: a redirection
    target)."""
    if split_ok and may_split(word):
        return None, None, "multi"
    head, _, tail = word.value.replace("\\", "/").rpartition("/")
    name = tail if tail not in ("", ".", "..") and not re.search(r"[$`*?\[~]", tail) else None
    within = (head if head and not head.startswith("~") and not re.search(r"[$`%*?]", head)
              and not re.search(r"[$`]", tail) else None)
    return name, within, "fixed"


def _dest(reading, word, removed=False, split_ok=True, subtree=False):
    if reading is not None:
        return Dest(reading, word, removed, subtree=subtree)
    if word is None:
        return Dest(None, None, removed, bound="unknown", subtree=subtree)
    return Dest(None, word, removed, *_word_bound(word, split_ok), subtree=subtree)


def segment_writes(seg, state, *, leaves=None, path_set=False):
    """[Dest] for each path the lexed `seg` may write or remove where the walk holds `state`: each output
    redirection's target and the program's targets (`program_writes`) over its words as bash passes them, each with
    its destination constraint apart from any source it copies. `UNNAMED` is a write the words do not name. `leaves`
    is the walk's verdict that the command leaves every path in place, and `path_set` whether the call may set PATH
    (`program_writes`)."""
    out = [_dest(literal_word(r.target, state) if r.target is not None else None, r.target, split_ok=False)
           for r in seg.redirects if r.op in _OUTPUT_REDIRECTS]
    words = list(seg.words)
    at = _head(words)
    readings = command_readings(words[at:], state)
    splits = [reading is None and may_split(word) for word, reading in zip(words[at:], readings)]
    _program, targets = program_writes(readings, code="\n".join(hd.body for hd in seg.heredocs), splits=splits,
                                       leaves=leaves, path_set=path_set,
                                       env=changed_environment(command_environment(state, words, at), state))
    if targets is None:
        return out + [UNNAMED]
    for t in targets:
        if t.bound in ("unknown", "file"):
            out.append(UNNAMED)
        elif t.bound == "worktree":
            out.append(Dest(None, None, t.removed, bound="worktree", subtree=True))
        elif t.bound == "multi":
            out.append(Dest(None, None, t.removed, bound="multi", subtree=t.subtree))
        elif t.path is not None or t.operand is not None:
            out.append(_dest(t.path, None if t.operand is None else words[at + t.operand], t.removed,
                             subtree=t.subtree))
        else:  # composed from a held directory
            out.append(Dest(None, None, t.removed, t.name, t.within, "fixed", t.subtree))
    return out
