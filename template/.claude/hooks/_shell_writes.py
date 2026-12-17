#!/usr/bin/env python3
"""The paths a shell command writes, read from its text: one extractor for the guards that judge a write by where it lands.

`written_targets(command, tool, cwd)` returns `Write(path, source, base, verb, at, scope)` rows. `path` is the operand as
typed, `base` the directory the command runs in after any earlier `cd`, so the caller resolves `path` against `base` and
applies its own predicate (a governed harness file, the main checkout). `source` is the copied file of a
`cp`/`mv`/`install`, or the blob path of a redirected `git show <rev>:<path>` / `git cat-file -p <rev>:<path>`; `verb` is
the command word. `at` is the offset of the writing segment in the text it stands in, for a caller that reads the shell's
values there: the command itself (`scope` None), or for a write inside shell code the call runs, `scope` = (that code, the
directory it starts in).

Forms `written_targets` reads: `>`/`>>` redirects, `tee`, `sed -i`/`perl -i`, `dd of=`, `truncate`, `touch`, `shred`,
`cp`/`mv`/`install`/`ln` (destination, `-t`, `--target-directory`, a bundle), behind a reserved word or a wrapper
(`then`, `do`, `timeout 60`, `env`, `sudo`: `_shell_lex.command_index`), an interpreter's inline code (heredoc body,
`-c`/`-e`/`-Command`: `open(<path>, 'w')`, `.write_text`, `shutil`/`os` copy and move, Node `writeFile*`,
`[IO.File]::Write*`, the PowerShell cmdlets), and, for the PowerShell tool, the same cmdlets and redirects. An
interpreter's code is its inline argument, else the script it names when this call wrote that script (flags skipped;
`source`, a script run by its path and a copy of one too), else its stdin: its heredoc, here-string, `<` file or the
pipe that feeds it. A shell's code is read as commands. It reports no removal: neither a remover's operand (`rm
.claude/rules/x.md` yields no row) nor a move's source. A path computed at run time is not decidable from the text.

`deleted_targets(command, cwd)` returns the same rows for what an inline python body deletes or moves away (os, shutil
and Path removals, a rename's or replace's source), and for nothing else.

`program_writes(words)` is the one utility-operand grammar under both readers: the floor's write report
(`segment_writes`, over the words as bash passes them, which reads the removers and a move's source too) and the text
readers above. It fails closed: a command counts as writing only the paths its rows name when a row models it and the
shell runs the program the row is named for (a bare name while the call sets no PATH, or an absolute path), or the
walk trusts it to leave every path in place (`_shell_walk.leaves_paths`); any other command, code it reads only in
part, and git run with an environment or a same-call configuration that names a program, may write a path its words
do not name.

`segment_states(command, cwd)` yields `(base, segment, words)` per simple command with `cd` tracked, for a caller that
reads a form this module does not own (a `git -C` writer).
"""
import os
import posixpath
import re
import sys
from collections import namedtuple
from itertools import takewhile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_options import (CONFIG_READ_FLAGS, CONFIG_WRITE_FLAGS, GIT_OPTIONS, GLOBAL_FLAG, GLOBAL_VALUE,  # noqa: E402
                          NO_OPTIONS, RISKY, WORKTREE_OPTIONS, leading)
from _shell_lex import (command_index, executable_spans, is_python, lex, literal_launcher_body,  # noqa: E402
                        options)
from _shell_walk import (_UNPROVABLE, _head, changed_environment, command_environment, leaves_paths,  # noqa: E402
                         literal_word, moves_configuration, names_program, resolve_cd, resolve_path, writes_named_file)

Write = namedtuple("Write", "path source base verb at scope", defaults=(None, None))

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
    while i < len(words) and (_ASSIGNMENT.match(words[i]) or _base(words[i]) in _WRAPPERS):
        i += 1
    return (_base(words[i]), words[i + 1:]) if i < len(words) else ("", [])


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
    for name in {b[1] for b in bindings}:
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

# The `-c` keys whose value never names a program git runs (git's global options are `_git_options`'). Any other
# global option, `-c` key, `--config-env` or `--exec-path` may run a program, so no path is proved.
_GIT_INERT_KEYS = ("user.name", "user.email", "core.quotepath", "core.autocrlf", "safe.directory",
                   "init.defaultbranch")
_GIT_INERT_SECTIONS = ("color.", "advice.")
# The git subcommands that write no path outside the repository's git directory, whose index, refs and configuration
# the floor's git checks own (its same-call rule reads `_commit_scope.writes_git_state`); `init` creates a git
# directory and overwrites no file.
_GIT_INSIDE = frozenset((
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "cat-file", "merge-base", "blame", "describe",
    "shortlog", "grep", "branch", "tag", "rev-list", "for-each-ref", "show-ref", "symbolic-ref", "update-ref",
    "update-index", "add", "commit", "fetch", "push", "ls-remote", "remote", "config", "check-ignore", "check-attr",
    "check-ref-format", "name-rev", "reflog", "hash-object", "write-tree", "commit-tree", "mktree", "count-objects",
    "fsck", "gc", "prune", "repack", "pack-refs", "var", "version", "help", "cherry", "range-diff", "diff-tree",
    "diff-files", "diff-index", "whatchanged", "show-branch", "verify-commit", "verify-tag", "archive", "init",
))
# The git subcommands that write paths of their repository's work tree, never one outside it or in its git directory
# (`_WORKTREE`), but in the index-only and report-only forms `_git_some` proves.
_GIT_WORKTREE = frozenset((
    "checkout", "switch", "restore", "reset", "rm", "mv", "clean", "stash", "merge", "pull", "rebase", "cherry-pick",
    "revert", "am", "apply", "read-tree", "sparse-checkout", "submodule", "bisect",
))
# A subcommand's first operand that runs a command line.
_GIT_RUNS = (("bisect", "run"), ("submodule", "foreach"))
# `git config`'s subcommand words with whether each writes (its option keys are `_git_options`').
CONFIG_SUBCOMMANDS = {"get": False, "list": False, "set": True, "unset": True, "rename-section": True,
                      "remove-section": True, "edit": True}


def git_config_form(rest, unread=None):
    """(sub, writes, operands, flags, scope_file) of `git config` over `rest`, its words after `config`, where a word
    equal to `unread` is one the shell does not hold: `sub` its subcommand word (`set`, `get`, ...) or None, `writes`
    whether it may change a setting (an unread word may make it a write), `operands` its key and value words after
    any subcommand word, `flags` its option keys (`options`: a long name a typed prefix can mean, every candidate when
    it is ambiguous, and a short letter), and `scope_file` its `-f`/`--file` value (None when absent). A `--blob`
    reads."""
    parsed = options(list(rest), *GIT_OPTIONS["config"])
    flags, operands = parsed.flags, list(parsed.operands)
    scope_file = (parsed.values.get("f") or [None])[-1] or None
    sub = operands[0] if operands and operands[0] in CONFIG_SUBCOMMANDS else None
    if "blob" in flags:
        writes = False
    elif sub is not None:
        writes, operands = CONFIG_SUBCOMMANDS[sub], operands[1:]
    elif flags & set(CONFIG_WRITE_FLAGS):
        writes = True
    elif flags & set(CONFIG_READ_FLAGS):
        writes = False
    else:
        writes = len(operands) != 1 or operands[0] == unread
    return sub, writes, operands, flags, scope_file


def _inert_key(key):
    """True when the configuration key `key` never names a program git runs (`_GIT_INERT_KEYS`, by git's case rule
    for section and key names); an unread key may be any."""
    key = None if key is None else key.lower()
    return key is not None and (key in _GIT_INERT_KEYS or key.startswith(_GIT_INERT_SECTIONS))


def _git_env_runs(env, path_set=False):
    """True when the environment `env` a git invocation runs with (`_shell_walk.command_environment`'s overlay, the
    names whose value differs from the baseline: None is unset, `_UNPROVABLE` a value the shell does not hold) may
    make git run a program its words do not name: a program name other than one word the walk trusts to leave every
    path in place (`true`, `cat`), or any value that moves where git finds its configuration or subcommands; or write
    a file it names (`writes_named_file`). An unset name adds none."""
    for name, value in (env or {}).items():
        if value is None:
            continue
        if moves_configuration(name) or writes_named_file(name, value):
            return True
        if names_program(name) and (value == _UNPROVABLE or len(value.split()) != 1
                                    or not leaves_paths(value.strip(), path_set)):
            return True
    return False


# A work-tree write: its paths are not named, and its repository's work tree outside the git directory holds them.
_WORKTREE = Target(None, bound="worktree", subtree=True)


def _git_worktree_targets(rest, moved, offset):
    """The targets of `git worktree` over `rest` (its words after the subcommand, at `offset` in the git words):
    none for `list` and `prune`, which touch only the git directory; the tree `add` creates and the tree `remove`
    deletes, each a subtree at its path operand; for `move`, the source removed and the destination written. None for
    any other form, an unread word, or a relative operand once a global option moved the directory git resolves it
    from."""
    if None in rest or not rest:
        return None
    action, words = rest[0], rest[1:]
    if action in ("list", "prune"):
        return []
    values = {"add": ("-b", "-B", "--reason")}.get(action, ())
    operands, k = [], 0
    while k < len(words):
        if words[k] == "--":
            operands += [(k, word) for word in words[k + 1:]]
            break
        if words[k] in values:
            k += 2
            continue
        if not words[k].startswith("-"):
            operands.append((k, words[k]))
        k += 1
    shape = {"add": 1, "remove": 1, "move": 2}.get(action)
    if shape is None or len(operands) < shape or (action != "add" and len(operands) != shape):
        return None
    paths = operands[:shape]
    if moved and not all(os.path.isabs(path) or path.startswith("/") for _k, path in paths):
        return None
    at = offset + 1
    if action == "move":
        (src_k, src), (dst_k, dst) = paths
        return [Target(src, at + src_k, None, True, subtree=True), Target(dst, at + dst_k, subtree=True)]
    (k0, path), = paths
    return [Target(path, at + k0, None, action == "remove", subtree=True)]


def _dry_run(sub, parsed):
    """True when `git clean`, `rm` or `mv` runs as a dry run over its parsed options (`_shell_lex.Options`): `--dry-run`
    spelled in full, or the letter `-n`, which a value option's word never supplies (`clean -e -n` names a pattern).
    Only these three: `-n` is `--no-commit` for `merge` and `revert`, which still write the work tree."""
    return sub in ("clean", "rm", "mv") and ("n" in parsed.flags or "dry-run" in parsed.exact)


def _git_some(sub, parsed):
    """True when the work-tree-writing `sub` runs, over its parsed options (`_shell_lex.Options` of its words before
    `--`), in a form that writes only the index or nothing: `rm --cached`, `apply --cached` or a report-only apply, a
    reset that keeps the work tree, `restore --staged`, `stash list|show`, `submodule status|summary`, `--quit` of a
    sequencer or merge, `merge --continue`, and a dry run of `clean`, `rm` or `mv` (`_dry_run`). A form proves itself
    by an option spelled in full; a prefix never does, and a prefix that could mean a `WORKTREE_OPTIONS` option
    voids it."""
    if _dry_run(sub, parsed):
        return True  # it lists what it would change and changes nothing
    if sub in ("merge", "cherry-pick", "revert", "rebase", "am") and "quit" in parsed.exact:
        return True  # it drops the operation's state and leaves the work tree as it is
    if sub == "merge" and "continue" in parsed.exact:
        return True  # it records the merge commit from the index
    if sub == "rm":
        return "cached" in parsed.exact
    wide = bool(parsed.flags & set(WORKTREE_OPTIONS.get(sub, ())))
    if sub == "apply":
        if parsed.exact & {"check", "stat", "numstat", "summary"} and "apply" not in parsed.flags:
            return True  # a report applies nothing
        return "cached" in parsed.exact and not wide
    if sub == "reset":
        return not wide
    if sub == "restore":
        return ("staged" in parsed.exact or "S" in parsed.flags) and not wide
    first = parsed.operands[0] if parsed.operands else None
    return first in {"stash": ("list", "show"), "submodule": ("status", "summary")}.get(sub, ())


def _git_writes(args, env=None, path_set=False):
    """The targets of the git call over `args`, run with `env` (`_git_env_runs`): [] when it writes no path outside
    its git directory (`_GIT_INSIDE`, or a `_GIT_WORKTREE` form `_git_some` proves), [`_WORKTREE`] for a work-tree
    writer, else None: an environment that names a program or a configuration, an unread global word, a global
    option or `-c` key that may run a program, a `_git_options.RISKY` option or an unread word that may be one, a
    command line it runs, a `git config` write of a key that may name a program (a later git command of the call may
    run it), or a subcommand neither row holds (an alias, an extension, `worktree`, `clone`). A configuration git
    already holds when the hook runs is the state the floor reads, as it reads an installed program."""
    if _git_env_runs(env, path_set):
        return None
    moved = False
    globals_, i = leading(args)
    for option in globals_:
        if option.name == "-c":
            if not option.takes or option.value is None or not _inert_key(option.value.partition("=")[0]):
                return None
        elif option.name in GLOBAL_VALUE and option.name != "--config-env":
            moved |= option.name in ("-C", "--git-dir", "--work-tree")
        elif option.name not in GLOBAL_FLAG:
            return None  # an unread word, `--exec-path`, `--config-env` or an option git may read as one
    if i >= len(args):
        return []
    sub, rest = args[i], args[i + 1:]
    if sub not in _GIT_INSIDE and sub not in _GIT_WORKTREE and sub != "worktree":
        return None
    head = rest[:rest.index("--")] if "--" in rest else rest
    risky = RISKY.get(sub, ())
    if None in head and (risky or sub in dict(_GIT_RUNS)):
        return None
    parsed = options([word for word in head if word is not None], *GIT_OPTIONS.get(sub, NO_OPTIONS))
    if parsed.flags & set(risky):
        return None
    first = parsed.operands[0] if parsed.operands else None
    if (sub, first) in _GIT_RUNS:
        return None
    if sub == "worktree":
        return _git_worktree_targets(rest, moved, i + 1)
    if sub == "config":
        config, writes, operands, flags, _scope = git_config_form(rest)
        if writes and not (operands and _inert_key(operands[0])
                           and not (config == "rename-section" or "rename-section" in flags)):
            return None  # a setting that may name a program, which a later git command of the call runs
    if sub in _GIT_INSIDE:
        return []
    return [] if None not in head and _git_some(sub, parsed) else [_WORKTREE]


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
    script file), a git call `_git_writes` does not prove, and any program no row names that the walk does not trust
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
        targets = _git_writes(args, env, path_set)
        return verb, None if targets is None else rows(targets)
    if verb == "find":
        return verb, _find_writes(args)
    if verb == "sort":
        targets = _sort_targets(args)
        return verb, None if targets is None else rows(targets)
    return verb, [] if (leaves if leaves is not None else leaves_paths(words[at], path_set)) else None


def _segment_entries(command, cwd=""):
    """(base, lexed segment, source text, words) for each simple command outside quoted data with `cd` tracked."""
    base = cwd
    text = str(command or "")
    for seg in lex(text):
        segment = text[seg.start:seg.end]
        words = _args(segment)
        verb, args = _verb(words)
        if verb == "cd" and args:
            if not _UNRESOLVED.search(args[-1]):
                base = resolve_cd(base, args[-1])
            continue
        yield base, seg, segment, words


def segment_states(command, cwd=""):
    """(base, segment, words) for each simple command outside quoted data; `cd <path>` moves `base` and yields nothing."""
    for base, _seg, segment, words in _segment_entries(command, cwd):
        yield base, segment, words


def deleted_targets(command, cwd=""):
    """The `Write` rows (verb = the interpreter) for each path an inline python body removes or moves away: os remove,
    unlink, rmdir, removedirs and a rename's or replace's source; shutil move's source and rmtree; Path unlink, rmdir and
    a rename's or replace's source. A name bound to a literal resolves as it does for `written_targets`."""
    found = []
    for base, _segment, words in segment_states(command, cwd):
        verb, targets = program_writes(words, code=command if "<<" in command else "")
        if is_interpreter(verb):
            found += [Write(t.path, None, base, verb) for t in targets or () if t.removed and t.path is not None]
    return found


# -- the code an interpreter runs ---------------------------------------------------------------------------------------
_SHELLS = {"bash", "sh"}
_SOURCERS = {"source", "."}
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
# A segment that closes a compound: what it pipes on is what the commands inside it printed.
_CLOSERS = {"", "}", "done", "fi", "esac"}
_GROUP_PIPE = re.compile(r"\s*\)\s*\|(?!\|)")  # a `( )` whose output is piped on; the pipe is no segment's `op`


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


def _body_key(base, path):
    return os.path.normcase(os.path.normpath(resolve_path(base, path)))


def _stdin_text(seg, base, bodies, piped):
    """What the lexed `seg` reads on stdin, as far as the call's own text holds it: its heredocs, a here-string, a `<`
    file this call wrote, else what the pipe before it carries."""
    own = [hd.body for hd in seg.heredocs]
    for redirect in seg.redirects:
        if redirect.target is None:
            continue
        if redirect.op == "<<<":
            own.append(redirect.target.value)
        elif redirect.op == "<":
            own.append(bodies.get(_body_key(base, redirect.target.value), ""))
    return "\n".join(own) if own else piped


def _output_text(verb, args, stdin, base, bodies):
    """What a command prints, as far as the call's own text holds it: `echo`/`printf` their words, `cat` the files it
    names that this call wrote, an interpreter nothing the text holds, and any other command what it reads."""
    if verb in ("echo", "printf"):
        return " ".join(a for a in args if not re.match(r"-[neE]+$", a))
    if verb == "cat":
        files = [a for a in args if not a.startswith("-")]
        if files:
            return "\n".join(bodies.get(_body_key(base, a), "") for a in files)
    return "" if is_interpreter(verb) else stdin


def written_targets(command, tool="Bash", cwd=""):
    """The `Write` rows for `command`, in the forms the module docstring lists."""
    if tool == "PowerShell":
        return [Write(p, None, cwd, "") for line in _lines(command)
                for p in _ps_targets(line) + list(_redirect_targets(line))]

    found = []
    bodies = {}  # resolved path -> the text this command writes there, for a script it runs later
    piped, printed = "", []  # what the pipe into the next segment carries, and everything printed so far
    group_end = None  # where the last segment ended, when a `)` closed it
    for base, seg, segment, words in _segment_entries(command, cwd):
        if group_end is not None and _GROUP_PIPE.match(str(command), group_end):
            piped = "\n".join(printed)
        group_end = seg.end if seg.op == ")" else None
        argv = words[command_index(words, through=("sudo",)):]  # past `then`, `do`, `timeout 60`, `env X=1`
        if argv and is_python(argv[0]):
            argv = ["python3", *argv[1:]]
        verb, args = (_base(argv[0]), argv[1:]) if argv else ("", [])
        blob = _git_blob_source(args) if verb == "git" else None
        redirects = list(_redirect_targets(segment))
        found += [Write(p, blob, base, verb, seg.start) for p in redirects]
        stdin = _stdin_text(seg, base, bodies, piped)
        code = "\n".join(hd.body for hd in seg.heredocs)
        shell_code = None  # code this segment runs as shell commands
        if is_interpreter(verb):
            kind, value = _program_source(verb, args)
            if kind == "script":
                code = bodies.get(_body_key(base, value), "")
            elif kind == "stdin":
                code = stdin
            elif kind == "module":  # its code when this call wrote it; what it reads is data
                code = bodies.get(_body_key(base, value.replace(".", "/") + ".py"), "")
            elif kind == "inline" and not any(a in _INLINE_FLAGS for a in args):
                code = value  # a bundled flag (`-lc`); `program_writes` reads the word after an exact one itself
            dry = any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", a) for a in takewhile(lambda a: a.startswith("-"), args))
            if verb in _SHELLS and not dry:  # `-n` reads the program and runs nothing
                shell_code = value if kind == "inline" else code
        else:
            program = argv[0] if argv else ""
            script = args[0] if verb in _SOURCERS and args else program if "/" in program else None
            body = bodies.get(_body_key(base, script), "") if script else ""
            if re.match(r"#!.*python", body):
                found += [Write(p, None, base, verb, seg.start) for p in _body_targets(body)]
            else:
                shell_code = body
        _program, targets = program_writes(argv, code=code)
        rows = [Write(t.path, t.source, base, verb, seg.start) for t in targets or ()
                if not t.removed and t.path is not None]
        found += rows
        if verb in _COPIERS:  # a script this call wrote keeps its text under its new name
            bodies.update({_body_key(base, row.path): bodies[_body_key(base, row.source)] for row in rows
                           if row.source and _body_key(base, row.source) in bodies})
        if shell_code:
            found += [w if w.scope else w._replace(scope=(shell_code, base))
                      for w in written_targets(shell_code, "Bash", base)]
        output = _output_text(verb, args, stdin, base, bodies)
        if output:
            appended = {r.target.value for r in seg.redirects if r.op in (">>", "&>>") and r.target is not None}
            for dest in redirects + [w.path for w in rows if verb == "tee"]:
                key = _body_key(base, dest)
                bodies[key] = "%s\n%s" % (bodies.get(key, ""), output) if dest in appended else output
        printed.append(output)
        piped = ""
        if seg.op in ("|", "|&"):
            piped = "\n".join(printed) if verb in _CLOSERS else output
    return found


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


def may_split(word):
    """True when bash may turn the lexed `word` into several words: an unquoted expansion splits on IFS, and an
    unquoted brace makes one word per alternative."""
    return any(kind == "u" and re.search(r"[$`{]", text) for text, kind in word.parts)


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
    readings = [literal_word(word, state) for word in words[at:]]
    splits = [reading is None and may_split(word) for word, reading in zip(words[at:], readings)]
    _program, targets = program_writes(readings, code="\n".join(hd.body for hd in seg.heredocs), splits=splits,
                                       leaves=leaves, path_set=path_set,
                                       env=changed_environment(command_environment(state, words, at), state))
    if targets is None:
        return out + [UNNAMED]
    for t in targets:
        if t.bound == "unknown":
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
