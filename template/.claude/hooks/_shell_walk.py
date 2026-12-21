"""
The command walk: the literal values a shell certainly holds at each point of a command, read before it runs.

    literal_values(command, cwd, inherit_environment, known, meaning) -> LiteralValues
        .at(offset)       -> {name: literal} the shell holds when it reaches the segment at `offset` (PWD included;
                             a compound's closer reads its entry)
        .certain(offset)  -> (a success outcome is reachable, a failure outcome is): what a command there can do
        .entry(offset)    -> the offset bash performs a segment's redirections from (a compound's closer: its entry)
        .effect(offset)   -> the `Effect` `classify` read for the segment there
        .crosses(offset)  -> (every success outcome of the call ran the command there, every failure outcome did)
    literal_word(word, state, glob)    -> str | None  the one word bash passes for a lexed word, None when not one
    expand_literal(token, assignments) -> str | None  an assignment or environment value read from a state, unsplit
    resolve_cd(cwd, moved)             -> the directory after a raw-text `cd`, `~` read as HOME
    resolve_path(cwd, moved)           -> the directory after a path `literal_word` read (no `~` reinterpretation)
    moved_directory(head, operands, pwd, cdpath) -> the directory a `cd`/`pushd` moves the shell to, else None
    _git_env_at(state)                 -> what a command at `state` receives for each name the text may have changed
    git_env_maybe(state)               -> each path's value of a name `_git_env_at` reads unprovable (None: unread)
    command_environment(state, words, at) -> the overlay on the walk's baseline a command runs with: its own prefix,
                                          the exports, and an inherited name the shell changed (the one owner, with
                                          the table of the names git reads or runs)
    meaning(command)                   -> Meaning  the names the call redefines, and whether it may set PATH
    may_set(command, name)             -> bool  whether a resolved word of the call may set the variable `name`
    bare_uses(command, name)           -> [str | None]  each bare mention of `name`, an assignment's source value or None
    classify(node, state, meaning, text) -> Effect  what one simple or opaque command does to the shell

The loss floor (`dangerous_shell_guard`, `_delete_rule`) reads the values the shell holds at a point (`at`); the commit
seam (`_git_commit`) also reads where bash performs a segment's redirections (`entry`), the effect the walk read there
(`effect`) and the environment a command runs with (`command_environment`); the own-worktree proof (`_own_worktree`)
asks which outcomes of the call ran a command (`crosses`, for the offsets it names in `literal_values(crossing=)`).
Git-call parsing stays in `_git_commit.py`; the grammar stays in `_shell_lex.py`.
"""
import bisect
import os
import re
import sys
from dataclasses import dataclass, field, replace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_options import PROGRAM_ENV, config_env_names, leading as _leading_options  # noqa: E402
try:
    from _shell_lex import (PROGRAM_WRAPPERS, lex, parse, Simple, Group, If, Loop, Case, Function, _RESERVED,
                            simples, nodes, walk,
                            bodies, command_parts)
except Exception:  # `_git_commit` reports the cause (LEXER_ERROR); a guard that needs the parser denies on its failure
    lex = parse = simples = nodes = walk = bodies = command_parts = None
    PROGRAM_WRAPPERS = ()
    Simple = Group = If = Loop = Case = Function = None
    _RESERVED = frozenset()

_MSYS_DRIVE = re.compile(r"^/([A-Za-z])(/|$)")
_NAME = r"[A-Za-z_][A-Za-z0-9_]*"


def resolve_path(cwd, moved):
    """`moved` after `cwd`, understanding Git Bash's `/c/...` drive form, without reinterpreting shell syntax.

    The Bash tool runs Git Bash, so an operand is routinely MSYS-absolute. `os.path.join` on
    Windows treats a leading `/` as root-relative to the CURRENT drive and produces
    `C:\\repo\\c\\Users\\...`, a path that does not exist. `/tmp` maps to the system temp directory,
    as Git Bash mounts it. `moved` is already the one path bash passes (`literal_word`), so a `~` it
    still carries is a literal directory name, never HOME again (F2)."""
    posix = moved.replace("\\", "/")
    m = _MSYS_DRIVE.match(posix)
    if m:
        moved = "%s:\\%s" % (m.group(1).upper(), posix[3:].replace("/", os.sep))
    elif (posix == "/tmp" or posix.startswith("/tmp/")) and os.name == "nt":
        import tempfile
        moved = os.path.join(tempfile.gettempdir(), posix[5:])
    return moved if os.path.isabs(moved) else os.path.join(cwd, moved)


def _bash_pwd(path):
    """The string bash's `pwd` prints for the directory `path`. Git Bash prints a native drive path as `/c/...` and
    the system temp directory as `/tmp`; elsewhere bash prints the path as it is (observed in this checkout's bash
    5.3.9, F14)."""
    if os.name != "nt" or not isinstance(path, str):
        return path
    import tempfile
    posix = path.replace("\\", "/")
    bare, temp = posix.rstrip("/"), tempfile.gettempdir().replace("\\", "/").rstrip("/")
    if bare.lower() == temp.lower():
        return "/tmp"
    if bare.lower().startswith(temp.lower() + "/"):
        return "/tmp" + bare[len(temp):]
    drive = re.match(r"^([A-Za-z]):/(.*)$", posix, re.S)
    return "/%s/%s" % (drive.group(1).lower(), drive.group(2)) if drive else posix


def resolve_cd(cwd, moved):
    """`cwd` after a `cd <moved>` read from raw text: a leading `~` is HOME's expansion, as the shell applies it to
    its own words before the builtin reads the path. A path already read by `literal_word` goes to `resolve_path`."""
    return resolve_path(cwd, os.path.expanduser(moved))


def moved_directory(head, operands, pwd, cdpath=""):
    """The directory `head` (`cd`, `pushd` or `popd`) moves the shell to, over its operand values `operands` (each
    the shell's word, or None when it does not hold one), from directory `pwd` (None when that is unknown) with
    `CDPATH` `cdpath` ('' when unset; any other value, None included, may send a relative name elsewhere): the one
    literal path its words name, or None when they fix none (`popd` restores a stacked directory; no operand, `-`,
    an expansion, an invalid option, a `pushd +N`/`-N` stack index). `cd` options `-L`, `-P`, `-e`, `-@`, split or
    bundled, and `--` are skipped; `pushd -n` changes no directory, so the shell stays in `pwd`."""
    operands = list(operands)
    dashdash = no_move = False
    options = "n" if head == "pushd" else "LPe@" if head == "cd" else ""
    while operands and not dashdash:
        word = operands[0]
        if word is None:
            return None
        if word == "--":
            dashdash = True
            operands = operands[1:]
            continue
        if head == "pushd" and re.fullmatch(r"[+-]\d+", word):
            break  # a stack index
        if word == "-" or not word.startswith("-") or len(word) == 1:
            break
        if not options or any(letter not in options for letter in word[1:]):
            return None  # an option this model does not read, or an invalid one: never a directory
        if head == "pushd" and "n" in word[1:]:
            no_move = True
        operands = operands[1:]
    if head == "popd":
        return None
    if no_move:
        return pwd
    if len(operands) != 1:
        return None
    value = operands[0]
    if value is None or value == "-" or (head == "pushd" and not dashdash and re.fullmatch(r"[+-]\d+", value)):
        return None
    if cdpath != "" and not re.match(r"(?:[A-Za-z]:)?[/\\]|\.\.?(?:[/\\]|$)", value):
        return None  # a CDPATH set, or unknown, here may send a relative name elsewhere
    if pwd is not None:
        return resolve_path(pwd, value)
    resolved = resolve_path("", value)  # from an unknown directory only an absolute path is known
    return resolved if os.path.isabs(resolved) else None


def _known_integers(state):
    """The names `state` holds as a literal integer (`5`, `-3`): the one value class an arithmetic expression may read
    and stay inert."""
    return frozenset(name for name, value in state.items()
                     if isinstance(value, str) and _INTEGER.fullmatch(value))


def _holds_current_body(command):
    """True when `command`, or a body it runs, holds a current-shell substitution (`${ cmd; }`, `${| cmd; }`). Its
    body runs in the parent shell: a `cd` moves it, a remover or a function it defines acts on the rest of the call."""
    if walk is None:
        return True  # no lexer: the call cannot be read, so it reads as unread
    return any(sub.current for _kind, _text, segments, _depth in walk(command)
               for segment in segments for sub in segment.substitutions)


# A name has a value and an export attribute, each set by its own builtins and options (an assignment, `export`,
# `export -n`, `declare`/`typeset`/`local` with `-x`/`+x`, `readonly`, `unset`, allexport). `_ENV` keeps, for each name
# whose environment entry the text may have changed, what every path to here holds of it: a frozenset of
# `(value, exported)` pairs. `value` is a literal, None (unset) or `_UNPROVABLE` (a value the walk does not hold: a
# variable, a read, a substitution); `exported` is True, False (the text removed the attribute) or None (never
# exported, as the shell started). A join unions the pairs, so each path's entry survives where the paths disagree. A
# git-environment name (`git_environment_name`) is kept from its first value change, so a later bare `export` reads
# what each path assigned; any other name is kept once the text sets its export attribute or assigns it under
# allexport. A name with no entry holds what the shell started with (`_start_pair`). Under `_STICKY` (code the walk
# cannot read ran on some path to here) no entry is trusted.
_ENV = "\0env"
# Whether allexport is on, per path: a frozenset of True/False. Absent is off, as a shell starts.
_ALLEXPORT = "\0allexport"
_OFF = frozenset((False,))
_SAME = object()
# True where an unmentioned name holds the hook process's value: the walk was seeded from this process's environment,
# directly or through the parent state it continues. A walk of a shell that ran elsewhere has no such baseline.
_INHERITS = "\0inherits"
# The state's three flags, beside the values and exports. Each joins by OR, and `unknown()` sets every one.
_REMOVED = "\0removed"    # the filesystem may have changed on some path to here (a path moved, removed or replaced)
_STICKY = "\0sticky"      # an effect the walk cannot read ran on some path to here, so no later value is trusted
_ERREXIT = "\0errexit"    # errexit may be on here
_FLAG_KEYS = (_REMOVED, _STICKY, _ERREXIT)
# The status a shell ends on when a command ends it: "ok" or "fail" when a literal `exit` code names it, else "both".
# A child shell's parent sees it, so this one key is how a `( )` group's exit becomes a status, never an end (F6).
_STATUS = "\0status"
# The simple commands every path to here ran, by segment start: a path's history, so a join keeps only the commands
# both sides ran. `crosses` reads it from the call's outcomes to tell whether every run of an outcome ran a command.
_CROSSED = "\0crossed"
# The names whose value is known to be an integer: a held literal integer, or one an arithmetic expansion produced
# (bash prints a decimal integer from `$((...))`). Only this class is inert inside an arithmetic expression; any other
# value is itself an expression, and a subscript in it runs a substitution (N10, F10).
_INTEGERS = "\0integers"
_INTEGER = re.compile(r"[+-]?[0-9]+")
# The call-wide `Meaning` a state's words are read under: `$(pwd)` runs the program `pwd`, so the shortcut holds only
# where this proves no function, alias or PATH write can reach it (F6).
_MEANING = "\0meaning"
# Set for a reader that places paths (`literal_values(places=True)`): a value only its location is known for reads as a
# stand-in path there. A reader that keeps a value's string past the call leaves it unset, so that value stays unread.
_PLACES = "\0places"
# A GIT_* value the call exports on only some paths, or whose value it does not hold: the guard cannot read the
# index or repository this commit publishes, so it refuses it rather than read the default one.
_UNPROVABLE = "$unprovable"


def _start_pair(state, name):
    """`(value, exported)` of `name` where the text has not changed its entry: the value the state holds, else unset
    for a git-environment name the baseline lacks (every change to one is kept in `_ENV`), else a value the walk does
    not hold; exported where the baseline holds it."""
    base = baseline(state)
    if name in state:
        value = state[name]
    elif name not in base and git_environment_name(name):
        value = None
    else:
        value = _UNPROVABLE
    return value, (True if name in base else None)


def _env_pairs(state, name):
    """The `(value, exported)` pairs the paths to `state` hold for `name`."""
    env = state.get(_ENV)
    if env is not None and name in env:
        return env[name]
    return frozenset((_start_pair(state, name),))


def _env_set(state, name, value=_SAME, exported=_SAME):
    """In place: `state` with every path's value and/or export attribute of `name` replaced."""
    pairs = _env_pairs(state, name)
    env = dict(state.get(_ENV, {}))
    env[name] = frozenset((old if value is _SAME else value, flag if exported is _SAME else exported)
                          for old, flag in pairs)
    state[_ENV] = env


def _env_set_each(state, name, values):
    """In place: `state` where each path to it holds `name` at one of `values`, export attribute unchanged."""
    env = dict(state.get(_ENV, {}))
    env[name] = frozenset((value, exported) for _old, exported in _env_pairs(state, name) for value in values)
    state[_ENV] = env


def _passed(pairs):
    """What each path passes a command for one name: its value where exported, None where not."""
    return frozenset(value if exported else None for value, exported in pairs)


def env_seed(env, parent=None, edited=None):
    """The `_ENV` a child shell starts with from the environment `env` ({name: value | None}) its launcher hands it:
    each name in it exported with its value, each None one absent. A name the launcher does not edit (`edited`, a set
    of names, None when it may edit every one) starts with what each path to the `parent` state passes it."""
    out = {}
    for name, value in env.items():
        if edited is not None and name not in edited and parent is not None and name in parent.get(_ENV, ()):
            values = _passed(parent[_ENV][name])
        else:
            values = (value,)
        out[name] = frozenset(((each, True) if each is not None else (None, False)) for each in values)
    return out


def _git_env_at(state):
    """{name: literal | None | _UNPROVABLE}: what a command at `state` receives for each name whose environment entry
    the text may have changed, where any path exported it: the one value every path passes (None: no entry), else
    `_UNPROVABLE`. Under `_STICKY` every name the text touched and every repository-selecting name is `_UNPROVABLE`."""
    env = state.get(_ENV, {})
    if state.get(_STICKY):
        return {name: _UNPROVABLE for name in _GIT_SELECTION | set(env)}
    out = {}
    for name, pairs in env.items():
        if all(exported is None for _value, exported in pairs):
            continue  # never exported on any path: the entry the shell started with
        values = _passed(pairs)
        out[name] = next(iter(values)) if len(values) == 1 else _UNPROVABLE
    return out


def git_env_maybe(state):
    """{name: frozenset | None} for each name `_git_env_at` reads `_UNPROVABLE` at `state`: what each path to it
    passes a command (a literal, None for no entry, `_UNPROVABLE` for a value the walk does not hold), or None where
    code the walk cannot read ran (`_STICKY`), so any value may reach it."""
    if state.get(_STICKY):
        return {name: None for name in _git_env_at(state)}
    env = state.get(_ENV, {})
    return {name: _passed(env[name]) for name, value in _git_env_at(state).items() if value == _UNPROVABLE}


# -- the environment a command runs with -------------------------------------------------------------------------------
# The one table of the names that decide what a git process reads or runs, and the one owner of the overlay a command
# sees on them (`command_environment`); each reader keeps only its own filter on it. A name that names a program git
# runs (`_git_options.PROGRAM_ENV`, the owner of the code a git call runs), and a name that moves where git finds its
# configuration or its subcommands, so any program a configuration names, and a name that holds a file git writes
# (`writes_named_file`). Every other `GIT_*` name selects a repository, an index or an object store: git writes there
# only objects named by their content (`GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES` is read-only), refs
# and the index, which the git rows already judge.
GIT_PROGRAM_ENV = PROGRAM_ENV
GIT_CONFIG_ENV = ("GIT_EXEC_PATH", "GIT_ALLOW_PROTOCOL", "HOME", "XDG_CONFIG_HOME")
_ASSIGNMENT_PREFIX = re.compile(r"([A-Za-z_]\w*)=")
_TILDE = re.compile(r"(^|:)~")  # bash expands a tilde at the start of an assignment's value and after a `:`


def names_program(name):
    """True when the environment name `name` names a program git runs."""
    return name in GIT_PROGRAM_ENV


# git(1): each `GIT_TRACE*` name (`GIT_TRACE`, `GIT_TRACE2_EVENT`, `GIT_TRACE_PACKFILE`, ...) and, on Windows,
# `GIT_REDIRECT_STDOUT` and `GIT_REDIRECT_STDERR` name where git writes its output. These values write to stderr, to
# nothing, or (`2>&1`, `off`) to a handle the call already holds; any other value is a file path, a directory, a socket
# or a file descriptor.
_OUTPUT_NAMES = ("GIT_TRACE", "GIT_REDIRECT_STDOUT", "GIT_REDIRECT_STDERR")
_QUIET_OUTPUT = frozenset(("", "0", "1", "2", "true", "false", "off", "2>&1"))


def writes_named_file(name, value):
    """True when the environment name `name` set to `value` makes git write to a file it names: a trace or redirect name
    (`_OUTPUT_NAMES`) holding anything but a value that prints to stderr or disables it. An unset name (None) writes
    nothing; a value the shell does not hold (`_UNPROVABLE`) may name any file."""
    return (value is not None and name.startswith(_OUTPUT_NAMES) and value.strip().lower() not in _QUIET_OUTPUT)


def moves_configuration(name):
    """True when the environment name `name` moves where git finds its configuration or its subcommands: `GIT_CONFIG*`
    (`GIT_CONFIG_GLOBAL`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_KEY_<n>`, ...), `GIT_EXEC_PATH`, HOME and
    XDG_CONFIG_HOME."""
    return name.startswith("GIT_CONFIG") or name in GIT_CONFIG_ENV


def git_environment_name(name):
    """True when the environment name `name` is one a git process reads: the names above and every `GIT_*` name."""
    return name.startswith("GIT_") or name in GIT_CONFIG_ENV or name in GIT_PROGRAM_ENV


def baseline(state):
    """The environment the walk behind `state` started with: this process's when it inherits it (the shell is one this
    hook's call runs, or a child of one), else empty, since the environment of a shell that ran elsewhere is no fact
    about this process."""
    return os.environ if state.get(_INHERITS) else {}


def command_environment(state, words=(), at=0):
    """{name: value | None | _UNPROVABLE}: the overlay on `baseline(state)` the program at the lexed `words[at]` runs
    with, for each name of `git_environment_name` (None is unset, `_UNPROVABLE` a value the shell does not hold). It
    holds each name the shell exports at `state` (`_git_env_at`) and each name the baseline holds whose value the walk
    lost (code it cannot read ran), then the edits the command's own prefix `words[:at]` makes in order
    (`_shell_lex.command_parts`): a `NAME=value` word, read by the assignment rule (never split or globbed, and a `~` or
    substitution the walk cannot read is `_UNPROVABLE`), an `env -u NAME` (a name the walk cannot read leaves every
    name `_UNPROVABLE`) and an `env -i`. Every explicit entry is in it; `changed_environment` leaves out those whose
    value is the baseline's, for a reader asking whether the environment differs from it. Where the program is git,
    each name its own `--config-env` names (`_git_options.config_env_names`) is one it reads too."""
    named = frozenset()
    if at < len(words):
        readings = command_readings(words[at:], state)
        if is_git(readings[0]):
            named = config_env_names(readings[1:])

    def reads(name):
        return git_environment_name(name) or name in named

    env = {name: value for name, value in _git_env_at(state).items() if reads(name)}
    base = baseline(state)
    for name, value in base.items():
        if reads(name) and name not in env and state.get(name, _UNPROVABLE) != value:
            env[name] = state.get(name, _UNPROVABLE)
    prefix = words[:at]
    for edit in (command_parts([word.value for word in prefix], through=PROGRAM_WRAPPERS)[2]
                 if command_parts is not None else ()):
        if edit[0] == "clear":
            env = {name: None for name in set(env) | set(base) if reads(name)}
        elif edit[0] == "unset":
            _kind, index, start = edit
            reading = None if index is None else literal_word(prefix[index], state)
            if reading is None:  # a name the walk does not read: any name may be gone
                env = {name: _UNPROVABLE for name in set(env) | set(base) if reads(name)}
            elif reads(reading[start:]):
                env[reading[start:]] = None
        else:
            word = prefix[edit[1]]
            match = _ASSIGNMENT_PREFIX.match(word.value)
            if match and reads(match.group(1)):
                reading = expand_literal(word.value, state, word.parts)
                value = reading.split("=", 1)[1] if reading is not None and "=" in reading else None
                env[match.group(1)] = _UNPROVABLE if value is None or _TILDE.search(value) else value
    return env


def changed_environment(env, state):
    """`env` (an overlay `command_environment` made) without the names whose value is the baseline's: what differs from
    the environment the walk behind `state` started with. An unset name the baseline does not hold is no change."""
    base = baseline(state)
    return {name: value for name, value in env.items() if value != base.get(name)}


_GIT_SELECTION = frozenset(("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"))


def _unknown(state):
    """The one constructor for a point the walk cannot read: none of the values is certain and the three flags are set
    (the filesystem may have changed, code the walk cannot read ran, errexit may be on), so `_git_env_at` reads a later
    git call's environment as unprovable and `git_env_maybe` as unread, never as empty: the names the text touched and
    the names that select a repository and index. A sourced file's own export is the same unknown, and an absent
    GIT_INDEX_FILE reads as the default index, which judges content the commit never had."""
    out = {_REMOVED: True, _STICKY: True, _ERREXIT: True}
    if state.get(_ENV):
        out[_ENV] = state[_ENV]  # the names the text touched: `_git_env_at` reads each unprovable under `_STICKY`
    if state.get(_INHERITS):
        out[_INHERITS] = True
    if state.get(_CROSSED):
        out[_CROSSED] = state[_CROSSED]  # what a path ran is history, never a value unread code can change
    return out


def _same_directory(a, b):
    """True when the directory values `a` and `b` name the same directory, alike in case, separator and trailing slash
    (`C:/x` and `c:\\x\\`). Non-strings and other names compare by equality."""
    if not isinstance(a, str) or not isinstance(b, str):
        return a == b
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _join(a, b):
    """What the shell certainly holds after one of two paths: None is a path no run takes. A value stays only where
    both sides agree; `PWD` agrees where both spellings name one directory; each flag is true where either side has it;
    each name's environment entries and allexport keep both sides'."""
    if a is None:
        return b
    if b is None:
        return a
    out = {}
    for name, value in a.items():
        if name in (_ENV, _ALLEXPORT, _INTEGERS, _CROSSED) or name in _FLAG_KEYS or name not in b:
            continue
        if (_same_directory(value, b[name]) if name == "PWD" else b[name] == value):
            out[name] = value
    crossed = a.get(_CROSSED, frozenset()) & b.get(_CROSSED, frozenset())
    if crossed:
        out[_CROSSED] = crossed  # a command counts as run only where every path ran it
    names = set(a.get(_ENV, ())) | set(b.get(_ENV, ()))
    if names:
        out[_ENV] = {name: _env_pairs(a, name) | _env_pairs(b, name) for name in names}  # each path's entry
    allexport = a.get(_ALLEXPORT, _OFF) | b.get(_ALLEXPORT, _OFF)
    if allexport != _OFF:
        out[_ALLEXPORT] = allexport
    integers = a.get(_INTEGERS, frozenset()) & b.get(_INTEGERS, frozenset())
    if integers:
        out[_INTEGERS] = integers  # a name is an integer only where every path holds one
    for key in _FLAG_KEYS:
        if a.get(key) or b.get(key):
            out[key] = True
    return out


def _crossed(states):
    """The commands every one of `states` ran."""
    sets = [state.get(_CROSSED, frozenset()) for state in states]
    return frozenset.intersection(*sets) if sets else frozenset()


def _forget(state, names):
    """`state` after the shell may have set `names` to values the walk does not hold: a name's literal value and its
    integer fact are one binding (F2), so every transfer that drops the value drops the type fact with it, and each
    path's environment entry holds a value the walk does not hold, exported where allexport is on."""
    names = set(names)
    out = {name: value for name, value in state.items() if name not in names}
    allexport = state.get(_ALLEXPORT, _OFF)
    kept = [name for name in names
            if git_environment_name(name) or name in state.get(_ENV, ()) or True in allexport]
    if kept:
        env = dict(state.get(_ENV, {}))
        for name in kept:  # a value the walk does not hold, exported where allexport is on
            env[name] = frozenset((_UNPROVABLE, True if on else exported)
                                  for _value, exported in _env_pairs(state, name) for on in allexport)
        out[_ENV] = env
    integers = out.get(_INTEGERS, frozenset()) - names
    if integers:
        out[_INTEGERS] = frozenset(integers)
    else:
        out.pop(_INTEGERS, None)
    return out


def _assigned(state, name, value, integer):
    """`state` after one assignment of `value` to `name`: the value and the integer fact are one binding (F2), so
    the assignment writes this value's own fact alone. `PWD` is the shell's directory, and `PWD=` never moves the
    shell, so an assignment to it binds no directory the walk reads (F3)."""
    state = _forget(state, (name,))
    if name == "PWD":
        return state
    if value is not None:
        state[name] = value
        if name in state.get(_ENV, ()):
            _env_set(state, name, value=value)
    if integer:
        state[_INTEGERS] = state.get(_INTEGERS, frozenset()) | {name}
    return state


def _node_segments(node):
    """Every source segment a parsed node itself holds: a `Simple`'s one segment, an opaque or compound node's span,
    a `case`'s subject. A job node with no `Simple` inside still ends at one of these (F17/F21)."""
    segment = getattr(node, "segment", None)
    if segment is not None:
        yield segment
    yield from getattr(node, "segments", ()) or ()
    subject = getattr(node, "subject", None)
    if subject is not None:
        yield subject


def _head(words):
    """Index of the program a simple command's words run in this shell: past reserved words, `time [-p]`,
    assignment words (`NAME=value`, `a[i]=v`, `NAME+=v`) and `builtin`/`command`. A reserved word counts only unquoted, as the parser reads one; `builtin`
    and `command` run their operand whatever options precede it (`command -p cd`), except `-v`/`-V`, which print it.
    The one program-position reader for word lists."""
    at = 0
    while at < len(words):
        word = words[at]
        if word.raw != word.value:
            break
        if word.value in _RESERVED:
            at += 1
        elif word.value == "time":
            at += 1
            if at < len(words) and words[at].raw == "-p":
                at += 1
        else:
            break
    while at < len(words) and _ASSIGNMENT_WORD.match(words[at].raw):
        at += 1
    while at + 1 < len(words) and words[at].value in ("builtin", "command"):
        nxt = at + 1
        while nxt < len(words) and words[nxt].value in ("-p", "--"):
            nxt += 1
        if nxt >= len(words) or words[nxt].value[:1] == "-":
            break
        at = nxt
    return at

# -- what one simple command does to the shell -------------------------------------------------------------------------


@dataclass(frozen=True)
class Effect:
    """What one simple command does to the shell, decided by `classify` and applied by the walk in one place.

    `removes`: it may have moved, removed or replaced a path, so a later `cd` may fail. `unread`: the cause when it runs
    code the walk does not read, so both outcomes leave every value unknown, and every later point too (every unread
    effect also `removes`). `sticky`: it installs code that runs around later commands, so every later point is
    unknown. `outcome`: `both`, `ok`, `fail` or `none` (it ends the shell). `status`: the status `none` ends the
    shell with (`ok`, `fail`, or `both` when no literal code names it), which a child shell's parent sees.
    `mentions`: the names it may set to a value the walk does not hold, which leave the state. `assigns`: each value
    it sets, in order, `(name, literal | None, integer)`: None is a value the walk does not hold, and `integer` a value
    known to be an integer (an arithmetic expansion's output, which bash prints in decimal). `unsets`: the names it
    unsets, value and export attribute. `exports`: the names whose export attribute it sets (True) or removes (False).
    `move`: `(builtin, operand words)` of a `cd`. `eval_body`: the literal text of an `eval`, which the walk reads
    inline. `errexit` and `allexport`: a `set` that turns the option on (True) or off (False); None leaves it.
    `move_env`: the `CDPATH` a prefix assignment gives that one move (`{"CDPATH": value}`, None for a value the walk
    does not hold). `fallible`: its assigns hold a value a program printed (`$(mktemp -d)`); the program may fail,
    which the assignment's status reports, so the values hold on the success path and the failure path leaves each
    name unknown."""
    removes: bool = False
    unread: str | None = None
    sticky: bool = False
    outcome: str = "both"
    status: str = "both"
    fallible: bool = False
    mentions: frozenset = frozenset()
    assigns: tuple = ()
    unsets: frozenset = frozenset()
    exports: dict = field(default_factory=dict)
    move: tuple | None = None
    eval_body: str | None = None
    errexit: bool | None = None
    allexport: bool | None = None
    move_env: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Row:
    """One builtin the walk models. `removes`: it may move, remove or replace a path. `read(head, operands, state)`
    returns the `Effect` fields its operands decide (`mentions`: the names it sets), or nothing."""
    removes: bool
    read: object = None


@dataclass(frozen=True)
class Arg:
    """One argument word of a simple command as the shell passes it, with its source identity: `word` is the lexed
    `Word` (`raw`, `start` and `end` name its source), `value` is `literal_word`'s one word or None when the walk
    cannot read it. A floor parser assigns its roles (program, subcommand, selection flags, operands) on this view,
    so no role rests on a word's spelling (F1)."""
    word: object
    value: str | None


def arguments(words, state):
    """The one ordered view of `words`: each word read once, in order, with its source identity."""
    return tuple(Arg(word, literal_word(word, state)) for word in words)


@dataclass(frozen=True)
class Meaning:
    """What a name means across the whole call (`meaning`). `redefined`: the names a function, `alias` or `hash -p`
    gives other code; `every`: any program word may run other code (an `alias` or `hash -p` name the walk cannot read,
    a `command_not_found_handle`); `path_written`: a word of the call may set PATH."""
    redefined: frozenset = frozenset()
    every: bool = False
    path_written: bool = False

    def redefines(self, name):
        return self.every or name in self.redefined


_ASSIGN_SEGMENT = re.compile(r"^(" + _NAME + r")=(.*)$")
_BARE_NAMES = re.compile(r"(?<![A-Za-z0-9_$])(?<!\$\{)(" + _NAME + r")(?![A-Za-z0-9_])")
_DEFAULT_ASSIGN = re.compile(r"\$\{(" + _NAME + r"):?=")  # `${NAME:=value}` and `${NAME=value}` assign NAME
_ASSIGNMENT_WORD = re.compile(r"(" + _NAME + r")(\[[^\]]*\])?\+?=")
_VARIABLE_REDIRECT = re.compile(r"\{(" + _NAME + r")\}")
# A value the state holds: readers take a held value as text (`resolve_cd` reads a `~` as HOME, `expand_literal`
# expands a `$` again), so a value holding any of these stays unknown.
_NON_LITERAL = re.compile(r"[$`()*?\[\]{}~]")
# A plain assignment whose whole value is one arithmetic expansion; bash evaluates it and stores a decimal integer.
# Both spellings are one rule, and the transfer reads the group the alternative that matched filled (F8/F16).
_ARITHMETIC_WORD = re.compile(r"\$\(\((?P<modern>.+)\)\)\Z|\$\[(?P<legacy>.+)\]\Z", re.S)
_MAX_EVAL = 8
# bash 5.3's builtins (`compgen -b`): one with no `BUILTINS` row may set any name its text mentions bare.
_BASH_BUILTINS = frozenset((
    ".", ":", "[", "alias", "bg", "bind", "break", "builtin", "caller", "cd", "command", "compgen", "complete",
    "compopt", "continue", "declare", "dirs", "disown", "echo", "enable", "eval", "exec", "exit", "export", "false",
    "fc", "fg", "getopts", "hash", "help", "history", "jobs", "kill", "let", "local", "logout", "mapfile", "popd",
    "printf", "pushd", "pwd", "read", "readarray", "readonly", "return", "set", "shift", "shopt", "source", "suspend",
    "test", "times", "trap", "true", "type", "typeset", "ulimit", "umask", "unalias", "unset", "wait",
))


def _bare_names(text):
    """Every name `text` mentions bare: an assignment or a mutation (`read`, `unset`, `+=`, `${NAME:=v}`), never a
    `$NAME` use. The fallback mention source for a builtin with no row and a command that does not parse."""
    return set(_BARE_NAMES.findall(text)) | set(_DEFAULT_ASSIGN.findall(text))


def _may_set(words, name):
    """Whether a word of one segment may set `name`: the bare name (`read`, `export`, `unset`), an assignment to it
    (`NAME=`, `NAME+=`, a declaration builtin's or `env`'s operand) or a `${NAME:=v}` default. The builtin or program
    receives the word after quote removal, so the resolved word decides (`export N""AME=v` sets NAME)."""
    write = re.compile(re.escape(name) + r"\+?=|.*\$\{" + re.escape(name) + r":?=")
    return any(word.value == name or write.match(word.value) for word in words)


def may_set(command, name):
    """Whether `command`, or any body it runs (`walk`), may set the shell variable `name` (`_may_set`)."""
    if walk is None:
        return True
    return any(_may_set(segment.words, name) for _kind, _text, segments, _depth in walk(command)
               for segment in segments)


_DECLARATIONS = frozenset(("export", "declare", "typeset", "local", "readonly"))


def bare_uses(command, name):
    """One entry per bare mention of the shell variable `name` (never a `$NAME` or `${NAME}` use, never right after a
    `-`) in `command`'s resolved words, every body it runs (`walk`) and every heredoc body, or None without the parser.
    A mention is an assignment only where bash assigns: a word of a segment that is all assignments, or a declaration
    builtin's operand, whose name is unquoted (bash reads no quoted name as an assignment). An assignment's entry is
    its source text after `NAME=`; any other mention's is None. A quoted spelling (`read N""AME`) is the name bash
    reads. Every body's mentions join one list, and the word that carries a body (a launcher's operand, a
    substitution) counts as a mention too: a body's assignment never reads as the only assignment of a shell it does
    not run in."""
    if walk is None:
        return None
    bare = re.compile(r"(?<![A-Za-z0-9_$-])(?<!\$\{)" + re.escape(name) + r"(?![A-Za-z0-9_])")
    prefix, uses = name + "=", []
    for _kind, _text, segments, _depth in walk(command):
        for segment in segments:
            words = segment.words
            at = _head(words)
            declares = at < len(words) and words[at].value in _DECLARATIONS
            for k, word in enumerate(words):
                count = len(bare.findall(word.value))
                if count and word.raw.startswith(prefix) and (at == len(words) or (declares and k > at)):
                    uses.append(word.raw[len(prefix):])
                    count -= 1
                uses.extend([None] * count)
            for heredoc in segment.heredocs:
                uses.extend([None] * len(bare.findall(heredoc.body)))
    return uses


def meaning(command):
    """What a name means across `command` and every body it runs (`walk`): bodies run in no fixed order, so a name
    a function, `alias NAME=` or `hash -p PATH NAME` redefines anywhere runs other code wherever it is called."""
    if walk is None:
        return Meaning(every=True)
    names, every, path = set(), False, False
    for kind, text, segments, _depth in walk(command):
        tree = parse(text).tree if kind == "sh" else None
        for node in nodes(tree) if tree is not None else ():
            if isinstance(node, Function):
                names.add(node.name)
                every |= node.name == "command_not_found_handle"
        for segment in segments:
            words = segment.words
            path |= _may_set(words, "PATH")
            at = _head(words)
            if at < len(words) and words[at].value in ("alias", "hash"):
                found = _redefined_by(words[at].value, words[at + 1:])
                every |= found is None
                names |= found or set()
    return Meaning(frozenset(names), every, path)


def body_meaning(inherited, text):
    """The meaning a body the seam resolved runs under: the call-wide facts its parent proved plus the body's own
    redefinitions. The body's text after word resolution may differ from the parent's source spelling (`bash -c
    "$BODY"`), so the parent's summary alone misses what that code redefines (F5)."""
    own = meaning(text)
    return Meaning(inherited.redefined | own.redefined, inherited.every or own.every,
                   inherited.path_written or own.path_written)


def _redefined_by(head, operands):
    """The names `alias NAME=...` or `hash -p PATH NAME` gives other code, or None when one is not a literal word."""
    names, path_next, recording = set(), False, head == "alias"
    for word in operands:
        reading = literal_word(word, {})
        if path_next:
            path_next = False
            continue
        if reading is None:
            return None
        if head == "hash" and reading[:1] == "-":
            path_next, recording = "p" in reading, recording or "p" in reading
            continue
        if head == "alias" and reading[:1] == "-":
            continue
        name = reading.split("=", 1)[0] if head == "alias" else reading
        if recording and (head == "hash" or "=" in reading):
            names.add(name)
    return names


def _held(state, name):
    """True when `state` holds `name` as a literal that runs no code wherever bash reads a value as code."""
    return name in state and not re.search(r"[$`\[]", state[name])


def _integer(state, name):
    """True when `state` knows `name` holds an integer: a held literal integer, or one an arithmetic expansion
    produced (`_INTEGERS`). bash evaluates any other value as an expression, and a subscript in it runs its
    substitution (F4, F10), so only this class reads inert inside arithmetic."""
    value = state.get(name)
    return name in state.get(_INTEGERS, ()) or (isinstance(value, str) and _INTEGER.fullmatch(value) is not None)


_ARITH_NAME = re.compile(r"(?<![\w#.])(\+\+|--)?\s*\$?\{?(" + _NAME + r")\}?(\s*(?:\+\+|--|<<=|>>=|[-+*/%&|^]?=(?!=)))?")


def _without_bodies(text):
    """`text` with each `$( )` and backtick span blanked: a substitution body is judged as a body (ruling O1)."""
    out, i = [], 0
    while i < len(text):
        if text.startswith("$(", i) and not text.startswith("$((", i):
            depth, j = 0, i + 1
            while j < len(text):
                depth += (text[j] == "(") - (text[j] == ")")
                if depth == 0:
                    break
                j += 1
            out.append(" ")
            i = j + 1
        elif text[i] == "`":
            close = text.find("`", i + 1)
            out.append(" ")
            i = len(text) if close < 0 else close + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _arithmetic(expr, state, bodies=True):
    """(names the expression assigns, True when it reads a name the state does not hold): bash evaluates a held
    literal as a number, and any other value as an expression whose subscript may run a substitution (N10). `bodies`
    False: the text already had its quotes removed, so a `$(`, backtick or `$` left in it is code."""
    if not bodies and re.search(r"[$`]", expr):
        return set(), True
    assigned, unheld = set(), False
    for match in _ARITH_NAME.finditer(_without_bodies(expr)):
        before, name, after = match.group(1), match.group(2), (match.group(3) or "").strip()
        if after != "=" or before:  # a plain `NAME=` assigns without reading; every other form reads the name
            unheld |= not _integer(state, name)
        if before or after:
            assigned.add(name)
    return assigned, unheld


def _closing(text, start, opener, closer):
    """Index of the `closer` that balances the `opener` at `start`, or len."""
    depth = 0
    for i in range(start, len(text)):
        depth += (text[i] == opener) - (text[i] == closer)
        if depth == 0:
            return i
    return len(text)


def _word_code(word, state):
    """(names the word's expansions assign, True when one of them reads a value as code over a name the state does not
    hold): `$(( ))`, `$[ ]`, `${N:off:len}`, `${a[i]}`, `${!N}`, `${N@P}`, and `${N=v}`/`${N:=v}`. Each lexical part is
    read alone, so a `$` of one part is never joined with the text of another (F2)."""
    assigned, unheld = set(), False
    for text, kind in word.parts:
        if kind == "s":
            continue
        for i, char in enumerate(text):
            if char != "$":
                continue
            if text.startswith("$((", i):
                names, code = _arithmetic(text[i + 3:_closing(text, i + 1, "(", ")") - 1], state)
            elif text.startswith("$[", i):
                names, code = _arithmetic(text[i + 2:_closing(text, i + 1, "[", "]")], state)
            elif text.startswith("${", i):
                names, code = _expansion_code(text[i + 2:_closing(text, i + 1, "{", "}")], state)
            else:
                continue
            assigned |= names
            unheld |= code
    return assigned, unheld


def _expansion_code(body, state):
    """`_word_code` for the text inside one `${...}`."""
    match = re.match(r"([!#]?)(" + _NAME + r")(\[[^\]]*\])?(.?)(.?)", body)
    if match is None:
        return set(), False
    prefix, name, subscript, op, nxt = match.groups()
    assigned, unheld = set(), False
    if subscript:
        assigned, unheld = _arithmetic(subscript[1:-1], state)
    if prefix == "!" or (op == "@" and nxt == "P"):
        unheld |= not _held(state, name)
    if op == ":" and nxt not in ("-", "=", "?", "+"):
        names, code = _arithmetic(body[match.end(4):], state)
        assigned, unheld = assigned | names, unheld or code
    if op == "=" or (op == ":" and nxt == "="):
        assigned.add(name)
    return assigned, unheld


def _setter_name(word, state):
    """The name a setter's operand sets (`NAME`, `NAME=value`, `NAME+=value`), read as the one word bash passes, or
    None when it is not one literal identifier (`$n` the state does not hold, `H{OM,}E`, `a[$(cmd)]`)."""
    end = word.value.find("=")
    if end >= 0:
        word, _value = _split_word(word, end)
    name = literal_word(word, state)
    name = None if name is None else name.removesuffix("+") if end >= 0 else name
    return name if name is not None and re.fullmatch(_NAME, name) else None


def _may_be_option(word):
    """True when `word` may reach its builtin as an option: it starts with `-` or `+`, or with an expansion."""
    return word.value[:1] in ("-", "+") or (word.value[:1] in ("$", "`") and word.quoting[:1] != "s")


def _options(operands, state, flags, values):
    """(letters, {letter: operand word}, the remaining operands) for a builtin's options, or None when an option word
    is not one literal word or holds a letter its row does not list. `flags` and `values` list the letters; a `+`
    form reads as `+<letter>`."""
    letters, taken, at = [], {}, 0
    while at < len(operands):
        reading = literal_word(operands[at], state)
        if reading is None:
            if _may_be_option(operands[at]):
                return None
            break
        if reading == "--":
            at += 1
            break
        if reading[:1] not in ("-", "+") or reading in ("-", "+"):
            break
        sign = reading[0]
        for index, letter in enumerate(reading[1:]):
            if letter in values:
                rest = reading[2 + index:]
                if rest:
                    taken[letter] = operands[at]._replace(value=rest, quoting="s" * len(rest),
                                                          parts=((rest, "s"),))
                elif at + 1 < len(operands):
                    at += 1
                    taken[letter] = operands[at]
                letters.append(letter)
                break
            if letter not in flags:
                return None
            letters.append(letter if sign == "-" else "+" + letter)
        at += 1
    return letters, taken, operands[at:]


def _names(words, state, cause="setter operand"):
    """`{"mentions": the names}` for setter operands, or the unread effect when one is not a literal identifier."""
    names = [_setter_name(word, state) for word in words]
    if None in names:
        return {"unread": cause}
    return {"mentions": frozenset(names)}


def _read_move(head, operands, state):
    return {"move": (head, operands)}


def _moves(word):
    """True when `word` names a builtin that moves the shell's directory."""
    return word in BUILTINS and BUILTINS[word].read is _read_move


def _outcome(outcome):
    return lambda head, operands, state: {"outcome": outcome}


def _unread(cause):
    return lambda head, operands, state: {"unread": cause}


def _sticky(head, operands, state):
    """It installs code that runs between later commands (a trap action, a loaded builtin)."""
    return {"sticky": True}


# `declare`'s letters (bash 5.3 `help declare`): these set names and attributes no decision of the walk reads; the
# integer, nameref and case attributes change what a later assignment does, and `-t` what a later call does.
_DECLARE_INERT = "xgrapAfF"
_DECLARE_STICKY = "inlutc"


def _declared(word, state):
    """`(name, literal | None, integer)` for a declaration builtin's `NAME=value` operand: the value read as an
    assignment's (never split or globbed; a `~`, a substitution or `+=` is a value the walk does not hold)."""
    end = word.value.find("=")
    _name, value_word = _split_word(word, end + 1)
    value = None if word.value[end - 1:end] == "+" else _held_text(value_word.parts, state)
    return _setter_name(word, state), value, bool(value is not None and _INTEGER.fullmatch(value))


def _exports(initial, flags, x_flag=False, no_export=False, assigns_succeed=False):
    """The reader of a declaration builtin (`export`, `declare`, `typeset`, `local`, `readonly`): each `NAME=value`
    operand sets its value, and every name operand takes the export attribute `initial` gives it until a flag changes it
    (`-n` of `export`, `-x`/`+x` of a declaration; bash applies them in order); a bare `NAME` changes no value. A print
    form (`-p`, or no operand) and a function form (`-f`, `-F`) change nothing. A flag outside `flags`, or a name that
    is not one literal identifier, is unread. `assigns_succeed`: an operand that assigns makes the command succeed."""
    def read(head, operands, state):
        parsed = _options(operands, state, flags + (_DECLARE_STICKY if x_flag else ""), "")
        if parsed is None:
            return {"unread": "setter operand"}
        letters, _taken, words = parsed
        if x_flag and any(letter.lstrip("+") in _DECLARE_STICKY for letter in letters):
            return {"sticky": True}
        if any(letter.lstrip("+") in "fFp" for letter in letters) or not words:
            return {}  # function names, or a print form
        mode = initial
        for letter in letters:  # bash applies the flags in order: the last of `-x`/`+x` wins
            if no_export and letter == "n":
                mode = False
            elif x_flag and letter.lstrip("+") == "x":
                mode = not letter.startswith("+")
        found = _names(words, state)
        if "unread" in found:
            return found
        state = {name: value for name, value in state.items() if name not in found["mentions"]}
        assigns = tuple(_declared(word, state) for word in words if "=" in word.value)
        fields = {"mentions": frozenset(name for name, _value, _integer in assigns), "assigns": assigns,
                  "exports": {name: mode for name in found["mentions"]} if mode is not None else {}}
        if assigns and assigns_succeed:
            fields["outcome"] = "ok"
        return fields
    return read


def _read_unset(head, operands, state):
    """`unset` removes each named variable, its value and its export attribute; `-f` names functions."""
    parsed = _options(operands, state, "fvn", "")
    if parsed is None:
        return {"unread": "setter operand"}
    letters, _taken, words = parsed
    if "f" in letters:
        return {}
    found = _names(words, state)
    return found if "unread" in found else dict(found, unsets=found["mentions"])


def _read_read(head, operands, state):
    parsed = _options(operands, state, "ersE", "adinNptu")
    if parsed is None:
        return {"unread": "setter operand"}
    _letters, taken, names = parsed
    names = names + ([taken["a"]] if "a" in taken else [])
    return _names(names, state) if names else {"mentions": frozenset(("REPLY",))}


def _read_printf(head, operands, state):
    parsed = _options(operands, state, "", "v")
    if parsed is None:
        return {"unread": "setter operand"}
    return _names([parsed[1]["v"]], state) if "v" in parsed[1] else {}


def _read_getopts(head, operands, state):
    if len(operands) < 2:
        return {}
    found = _names([operands[1]], state)
    return found if "unread" in found else {"mentions": found["mentions"] | {"OPTARG", "OPTIND"}}


def _read_wait(head, operands, state):
    parsed = _options(operands, state, "nf", "p")
    if parsed is None:
        return {"unread": "setter operand"}
    return _names([parsed[1]["p"]], state) if "p" in parsed[1] else {}


def _read_mapfile(head, operands, state):
    """`-C` runs a callback the walk does not read."""
    parsed = _options(operands, state, "t", "dnOsuCc")
    if parsed is None:
        return {"unread": "setter operand"}
    letters, _taken, names = parsed
    if "C" in letters:
        return {"unread": "callback"}
    return _names(names[-1:], state) if names else {"mentions": frozenset(("MAPFILE",))}


def _read_let(head, operands, state):
    """Each operand is an arithmetic expression: it sets the names it assigns, and reads the rest as numbers. One it
    cannot read, or one over a name the state does not hold, may remove a path (`_body_removal`)."""
    assigned, removes = set(), False
    for word in operands:
        reading = literal_word(word, state)
        names, unheld = _arithmetic(reading or "$", state, bodies=False)
        assigned |= names
        removes |= unheld
    return {"mentions": frozenset(assigned), "removes": removes}


def _read_test(head, operands, state):
    """`-v` names a variable, and a subscript in that name runs its substitution (N15): a body the walk does not
    trust (`_body_removal`)."""
    for index, word in enumerate(operands[:-1]):
        if word.value == "-v":
            name = literal_word(operands[index + 1], state)
            if name is None or not re.fullmatch(_NAME, name):
                return {"removes": True}
    return {}


# `set`'s letters (bash 5.3 `help set`): errexit, allexport (the walk exports each later assignment) and these change
# no decision the walk makes; every other letter installs code (xtrace's PS4, noglob's words) and is sticky.
_SET_INERT = "euvBCHhm"
_SET_INERT_NAMES = frozenset(("errexit", "pipefail", "nounset", "verbose", "noclobber", "braceexpand", "histexpand",
                              "hashall", "monitor"))
# `shopt`'s glob options change only what an unquoted glob or a pattern yields; `literal_word` reads every unquoted
# glob as None, and the walk meets every `case` clause. Every other option is sticky.
_SHOPT_INERT = frozenset(("nullglob", "failglob", "dotglob", "globstar", "nocaseglob", "nocasematch", "globskipdots"))


def _read_set(head, operands, state):
    errexit = allexport = None
    at = 0
    while at < len(operands):
        reading = literal_word(operands[at], state)
        if reading is None:
            if _may_be_option(operands[at]):
                return {"unread": "set option"}
            break
        if reading in ("--", "-") or reading[:1] not in ("-", "+"):
            break
        sign = reading[0]
        for letter in reading[1:]:
            if letter == "o":
                at += 1
                if at < len(operands):  # `set -o` alone prints the options
                    name = literal_word(operands[at], state)
                    if name is None:
                        return {"unread": "set option"}
                    if name == "errexit":
                        errexit = sign == "-"
                    elif name == "allexport":
                        allexport = sign == "-"
                    elif name not in _SET_INERT_NAMES:
                        return {"sticky": True}
            elif letter == "e":
                errexit = sign == "-"
            elif letter == "a":
                allexport = sign == "-"
            elif letter not in _SET_INERT:
                return {"sticky": True}
        at += 1
    return {key: value for key, value in (("errexit", errexit), ("allexport", allexport)) if value is not None}


def _read_shopt(head, operands, state):
    """`-s`/`-u` set and unset the options named; `-q` and `-p` only suppress output, so they never cancel a set
    (bash 5.3.9: `shopt -q -s cdable_vars; shopt cdable_vars` prints `on`, and `shopt -p -s nullglob` sets it)."""
    parsed = _options(operands, state, "supqo", "")
    if parsed is None:
        return {"unread": "shopt option"}
    letters, _taken, names = parsed
    if not ({"s", "u"} & set(letters)) or not names:
        return {}  # it prints, queries or lists with nothing to set
    if "o" in letters:
        return {"sticky": True}
    for word in names:
        name = literal_word(word, state)
        if name is None:
            return {"unread": "shopt option"}
        if name not in _SHOPT_INERT:
            return {"sticky": True}
    return {}


def _read_exec(head, operands, state):
    """With a program word the shell becomes that program; with only redirections it goes on."""
    return {"outcome": "none"} if operands else {}


def _read_end(head, operands, state):
    """`exit`/`return`: the shell ends. A literal status operand names the status it ends with; a bare call uses the
    last command's status and any other operand names none, so both outcomes stay possible (F6)."""
    if len(operands) == 1:
        reading = literal_word(operands[0], state)
        if reading is not None and _INTEGER.fullmatch(reading):
            return {"outcome": "none", "status": "ok" if int(reading) % 256 == 0 else "fail"}
    return {"outcome": "none"}


def _read_eval(head, operands, state):
    """The operand is code the body's own walk reads: its names are no outer mention, and it runs on the values the
    shell holds at the `eval`, not on a state its own quoted text filtered."""
    parts = []
    for word in operands:
        value = literal_word(word, state)
        if value is None:  # code the walk cannot read may run a remover
            return {"unread": "eval"}
        parts.append(value)
    return {"eval_body": " ".join(parts)}


# The builtins the walk models, one row each (bash 5.3's `compgen -b` is the closed scope). A builtin with no row is a
# program that may remove a path and set any name its text mentions. `removes` is the set the floor trusts, never a
# list of removers: a row joins with False only when no argument form of it moves or removes a path or runs another
# program. A literal `eval` runs here, so its own body decides; `alias` and `hash -p` change only a later word of the
# names they define, which `meaning` holds.
_DECLARE = _exports(None, _DECLARE_INERT, x_flag=True)
# `readonly`'s own grammar (`help readonly`): `-a`, `-A`, `-f` and `-p`, and no export flag, so `-x`/`+x` is an
# option bash rejects. It sets values and never an export attribute (F11).
_READONLY = _exports(None, "apAf")
BUILTINS = {
    "cd": Row(False, _read_move), "pushd": Row(False, _read_move), "popd": Row(False, _read_move),
    "export": Row(False, _exports(True, "fnp", no_export=True, assigns_succeed=True)),
    "unset": Row(False, _read_unset),
    "declare": Row(False, _DECLARE), "typeset": Row(False, _DECLARE), "local": Row(False, _DECLARE),
    "readonly": Row(False, _READONLY),
    "read": Row(False, _read_read), "printf": Row(False, _read_printf), "echo": Row(False),
    "test": Row(False, _read_test), "[": Row(False, _read_test), "pwd": Row(False), "type": Row(False),
    "getopts": Row(False, _read_getopts), "wait": Row(False, _read_wait), "mapfile": Row(False, _read_mapfile),
    "readarray": Row(False, _read_mapfile), "let": Row(False, _read_let),
    "set": Row(False, _read_set), "shopt": Row(False, _read_shopt), "alias": Row(False), "hash": Row(False),
    "true": Row(False, _outcome("ok")), ":": Row(False, _outcome("ok")), "false": Row(False, _outcome("fail")),
    "exit": Row(False, _read_end), "return": Row(False, _read_end),
    "exec": Row(True, _read_exec),
    "eval": Row(False, _read_eval),
    "source": Row(True, _unread("source")), ".": Row(True, _unread("source")),  # run a file's code in this shell
    "trap": Row(True, _sticky), "enable": Row(True, _sticky),
}
# Programs that leave every path in place, at the top level and in a substitution body alike: any other program may
# have removed the directory a later `cd` names, so the walk reads that move as uncertain. A program joins only when
# no argument form of it moves or removes a path or runs another program; `sed -i`, `awk`'s `system`, `find -delete`,
# `sort -o`, `uniq`'s output operand, `tee`, `touch`, `diff -l` (runs `pr`), a pager, `env`/`xargs` and `git`
# (aliases and config run programs) each fail that. Creating a directory never removes or moves one, and no `mktemp`
# option does more than create one fresh directory or file (`mktemp --help`).
READERS = frozenset((
    "mkdir", "mktemp",
    # GNU coreutils, grep and which: each writes only to stdout and stderr, and no option of it writes a named file,
    # removes, moves or runs a program (each one's --help). A call that sets PATH trusts none of them by name.
    "cat", "tac", "head", "tail", "wc", "cut", "tr", "nl", "od", "base64", "cksum", "md5sum", "sha1sum", "sha256sum",
    "comm", "paste", "join", "fold", "grep", "cmp", "basename", "dirname", "realpath", "readlink", "ls", "stat",
    "du", "df", "uname", "date", "seq", "expr", "id", "whoami", "printenv", "nproc", "sleep", "which",
    # Cygwin and MSYS path conversion: it prints a converted path or a special folder (`cygpath --help`).
    "cygpath",
))


def leaves_paths(name, path_written=False):
    """True when the program word `name` is one the walk models as leaving every path in place: a `BUILTINS` row that
    never removes, or a `READERS` program while the call sets no PATH (`path_written`), which may resolve the name to
    any program. The one trust set the walk and the write grammar (`_shell_writes`) read."""
    row = BUILTINS.get(name)
    return (name in READERS and not path_written) or (row is not None and not row.removes)


def classify(node, state, meaning, text):
    """The `Effect` of the simple or opaque command `node` read in `text`, on the values `state` holds there, under the
    call's `meaning`. It reads nothing but its arguments, and the hook process's environment for a git invocation
    (`_proved_by_grammar`). In order: prefix assignments and setters inside any word set their names; a value read
    as code over a name the state does not hold may remove a path; then the program word, a name the call redefines,
    the program's row, a trusted reader, a program a write-grammar row proves writes nothing, any other program."""
    if not isinstance(node, Simple):
        return _opaque(node, state, text)
    segment = node.segment
    words = [word for word in segment.words[node.at:]
             if not (_VARIABLE_REDIRECT.fullmatch(word.raw)
                     and any(redirect.start == word.end for redirect in segment.redirects))]
    mentions = {_VARIABLE_REDIRECT.fullmatch(word.raw).group(1) for word in segment.words[node.at:]
                if word not in words}
    unheld = False
    for word in (word for word in words if "$" in word.value):
        names, code = _word_code(word, state)
        mentions |= names
        unheld |= code
    at = _head(words)
    move_env = {}
    for word in words[:at + 1]:  # prefix assignments, and a head that is one (`P+=x`, `a[i]=v`)
        match = _ASSIGNMENT_WORD.match(word.value)
        if match:
            mentions.add(match.group(1))
            if match.group(2):
                names, code = _arithmetic(match.group(2)[1:-1], state)
                mentions |= names
                unheld |= code
            elif match.group(1) == "CDPATH":
                end = word.value.find("=")
                raw = word.value[end + 1:] if end >= 0 else ""
                plus = end > 0 and word.value[end - 1] == "+"
                if plus and raw == "":
                    pass  # `CDPATH+=` keeps the value the shell already holds
                elif raw == "":
                    move_env["CDPATH"] = ""
                elif plus or re.search(r"[$`~*?\[\]{}]", raw):
                    move_env["CDPATH"] = None  # a value the walk does not hold may name any directory
                else:
                    move_env["CDPATH"] = raw
    head = words[at].value if at < len(words) else ""
    removes = unheld  # a value read as code is a body the walk does not trust (`_body_removal`)
    if head:
        resolved = literal_word(words[at], state)
        if resolved is None:
            removes = True  # the program may be any builtin, a remover included
            if "/" not in head and "\\" not in head:
                return Effect(removes=True, unread="program word", mentions=frozenset(mentions))
        else:
            head = resolved
    if head and meaning.redefines(head):
        return Effect(removes=True, unread="defined name", mentions=frozenset(mentions))
    row = BUILTINS.get(head)
    fields = row.read(head, words[at + 1:], state) if row is not None and row.read is not None else {}
    if row is None and head in _BASH_BUILTINS:
        mentions |= _bare_names(text[words[0].start if words else segment.start:segment.end])
    fields["mentions"] = frozenset(mentions | set(fields.get("mentions", ())))
    if move_env:
        fields["move_env"] = move_env
    unread_or_sticky = bool(fields.get("unread") or fields.get("sticky"))
    fields["removes"] = fields.get("removes", False) or unread_or_sticky or removes or bool(
        head and not leaves_paths(head, meaning.path_written)
        and not (row is None and _proved_by_grammar(words, at, state, meaning)))
    effect = Effect(**fields)
    if effect.outcome != "both" or effect.unread or effect.sticky or effect.move or effect.eval_body is not None:
        return effect
    assigned = _assignment(words, state, effect.mentions)
    if assigned is None:
        return effect
    if _MADE.search(words[-1].value):
        return replace(effect, assigns=(assigned,), fallible=True)
    return replace(effect, assigns=(assigned,), outcome="ok")


def _proved_by_grammar(words, at, state, meaning):
    """True when a write-grammar row reads the command at `words[at]` in full and proves it writes no path
    (`_shell_writes.program_writes` returns no target, or only the one unnamed output file of a diff-family git call): a git invocation that writes nothing outside its git directory
    and runs no program its option, configuration or environment names, `sort` without `-o`, `find` without an
    action, a `sed` that edits nothing in place and runs nothing. It moves, removes and replaces nothing a later `cd`
    names. The program word itself is the row's: a wrapper and an interpreter, whose body readers read only part of
    what they run, are never proved here. It reads a git invocation's environment through `command_environment`, the one read beyond its
    arguments."""
    if _shell_writes is None:
        return False
    readings = command_readings(words[at:], state)
    if not readings or readings[0] is None or _shell_writes.is_interpreter(_shell_writes.base(readings[0])):
        return False
    splits = [reading is None and _shell_writes.may_split(word) for word, reading in zip(words[at:], readings)]
    verb, targets = _shell_writes.program_writes(readings, splits=splits, path_set=meaning.path_written,
                                                 env=changed_environment(command_environment(state, words, at), state))
    # A target of bound "file" (an unread word that is at most one `--output` file) creates or truncates a file: no
    # directory a later `cd` names is removed, moved or replaced by it.
    return verb == _shell_writes.base(readings[0]) and targets is not None and all(
        target.bound == "file" for target in targets)


def _opaque(node, state, text):
    """`(( ))`, `[[ ]]` or an array assignment: it sets only names it names (`_bare_names`), and may remove a path when
    it reads a value as code over a name the state does not hold (an arithmetic command, a numeric or `-v` test)."""
    span = text[node.segments[0].start:node.segments[-1].end] if node.segments else ""
    mentions = set().union(*(_bare_names(text[segment.start:segment.end]) for segment in node.segments))
    words = [word for segment in node.segments for word in segment.words]
    unheld = any(_word_code(word, state)[1] for word in words)
    if text[:node.segments[0].start].rstrip().endswith("((") if node.segments else False:
        unheld |= _arithmetic(span, state)[1]
    elif words and words[0].value == "[[":
        for index, word in enumerate(words[1:-1], 1):
            if word.value == "-v":
                name = _expanded(words[index + 1], state)
                unheld |= name is None or not re.fullmatch(_NAME, name)
            elif word.value in ("-eq", "-ne", "-lt", "-le", "-gt", "-ge"):
                for operand in (words[index - 1], words[index + 1]):
                    reading = _expanded(operand, state)
                    unheld |= reading is None or _arithmetic(reading, state, bodies=False)[1]
    return Effect(removes=unheld, mentions=frozenset(mentions))


def _expanded(word, state):
    """A word inside `[[ ]]` read as bash reads it there: expanded, never split or globbed; None when not readable."""
    pieces = _pieces(word.parts, state)
    return None if pieces is None else "".join(text for text, _kind, _expanded in pieces)


def _held_text(parts, state, made=False):
    """The literal text an assignment's right-hand side holds from its lexical `parts`, or None when the walk cannot
    hold it: expansion syntax stays unknown, and a `~` is held only where a quote kept it literal, because bash
    expands an unquoted tilde prefix before it stores the value (F7). `made`: a plain assignment, whose status is its
    substitution's, so a `$(mktemp -d)` value is held for its success path (`_pieces`)."""
    pieces = _pieces(parts, state, made=made)  # never split or globbed
    if pieces is None:
        return None
    value = "".join(text for text, _kind, _expanded in pieces)
    if _NON_LITERAL.search(value.replace("~", "")):
        return None
    if any(kind == "u" and "~" in text for text, kind, _expanded in pieces):
        return None
    return value


def _assignment(words, state, mentions):
    """`(name, value, integer)` when the command is one literal assignment, else None. The
    value reads on the state without the names the command mentions, as the state it leaves has none of them. A value
    that is one arithmetic expansion bash prints in decimal is an integer the walk cannot name (`value` None)."""
    values = [word.value for word in words]
    match = _ASSIGN_SEGMENT.match(values[0]) if len(values) == 1 else None
    if not match or match.group(1) == "PWD":  # `PWD=` never moves the shell
        return None
    state = {name: value for name, value in state.items() if name not in mentions}
    word, at = words[-1], len(match.group(1)) + 1
    _prefix, value_word = _split_word(word, at)
    arithmetic = (_ARITHMETIC_WORD.fullmatch(value_word.value)
                  if len(value_word.parts) == 1 and value_word.parts[0][1] in ("u", "d") else None)
    if arithmetic:
        if _arithmetic(arithmetic.group("modern") or arithmetic.group("legacy"), state)[1]:
            return None  # the name it reads is no integer: classify reads it as a body that may remove a path
        return match.group(1), None, True
    value = _held_text(value_word.parts, state, made=True)
    if value is None:
        return None
    return match.group(1), value, bool(_INTEGER.fullmatch(value))


class LiteralValues:
    """The literal variables a shell certainly holds as it runs `command`, read at any point of its execution.

    `at(offset)` is the map the shell has when it runs the segment starting at `offset` (the last segment at or
    before it; `len(command)` reads the end). The command's structure (`_shell_lex.parse`) decides it, never a head
    word or the operator beside a segment:
    - a value counts only when every path the shell can take to the point sets it. Each command has a success and a
      failure outcome; `&&` and `||` run on one of them; a branch, a case clause or a loop body may be skipped and a
      loop may repeat; where paths meet, only the values they agree on remain;
    - a subshell (a pipeline stage, a `&` job, a `( )` group) starts from its parent's values and hands none back;
    - a function body runs where it is called, so its readers know nothing, and what it may set is unknown from its
      definition on; a call of any name the call redefines anywhere (`meaning`: a function, `alias`, `hash -p`) runs
      other code, not the command the name spells, so the call is an unread command;
    - an assignment counts when it is the command's only word or a declaration builtin's `NAME=value` operand and its
      value is literal; any other setter (`read`, `+=`, `${NAME:=v}`, `((NAME++))`, a row's name operand) makes the
      name unknown;
    - a name's value and its export attribute are separate: `export`, `declare -x`/`+x`, `export -n`, `unset` and
      allexport (`set -a`, `bash -a`) set the attribute, and each path's `(value, exported)` survives a join
      (`_ENV`), so the environment a command runs with is each exported name's value on every path to it;
    - a value read as code (arithmetic, a `-v` operand, `${!N}`, `${N@P}`) over a name the state does not hold runs
      code only through a subscript's substitution, which is a body the walk does not trust (below). An honest value is
      a number or a word; only a planted one runs code, so that is no more than a body's reading;
    - `PWD` is the directory. A `cd` or `pushd` to one literal path moves it when it succeeds and leaves it when it
      fails, which a missing target does; `popd`, `cd -`, a glob or an unknown operand leaves it unknown, and
      `PWD=` sets no directory. A move stays certain only where every earlier command of the same call is one the
      walk models as leaving a path in place (`BUILTINS` rows and `READERS`) and the call never sets PATH;
      any other command, an unresolved program word, `source` or `eval` of anything but literal words may have
      removed the directory it names, so the move is uncertain. A loop's repeating part runs from the entry state
      until the entry stops changing, so a value the body sets, and a path its commands may remove, hold for every
      point of it.
    - A substitution body the walk does not trust runs in a child shell: it moves no directory and sets no value of
      this one, and acts here only through the filesystem, as a command the walk does not model does. It may have
      removed any path, so from the segment that holds it on a later `cd` may fail; `PWD` stays, because a removed or
      replaced directory makes a relative path under it fail, never land elsewhere. A body in a closer's redirect is
      expanded when the compound is reached, so it counts from the start of its `&&`/`||`/`;` item; a body in a loop
      header or a `case` subject or pattern counts at that construct's entry; and a body in a subshell, a pipeline
      stage or a background job reaches the parent the same way. A body in an earlier item never touches a later one.
      `eval` of literal words runs them here. An unread command (`source`, `eval` of anything else, an unresolved
      program word, a redefined name) may install code, and so does a sticky one (every `trap`, `set -x`, an option or
      attribute its row does not list, `enable`): every value at every later point is unknown;
    - a compound's closer is no command: `at` on it reads the compound's entry, where bash opens its redirections;
    - a command that does not parse knows only what nothing in it names; it keeps no `PWD` when a word is a move,
      and knows nothing at all when it holds `eval`, `source` or `.`;
    - at every point where the values become unknown (`_unknown`) a later git call reads every name the text touched
      and every repository-selecting name as unread, never as absent.
    A `gone` list answers "where does this command run" for a reader that is no loss floor: a `cd` to a directory
    that exists is taken after an unmodeled command or a substitution body too, unless a command of the call names
    that directory or a parent of it as removed or moved away (the write grammar, `_shell_writes`). The walk appends
    each such directory to the list, and a caller walking a body of the call passes the same list on. A script that
    removes a directory unnamed goes unseen, so a floor never passes one. A missing target stays as strict.
    `known` seeds values the caller already holds (a launcher's scoped environment), ahead of this process's
    environment. `PWD` starts at `cwd`; when
    that is unknown it is absent, and every relative `cd` or `$PWD` after it fails closed."""

    def __init__(self, command, cwd=None, inherit_environment=True, known=None, call_meaning=None, crossing=(),
                 gone=None, places=False):
        self._gone = gone  # None: strict. A list: the directories named as removed, None for one it cannot name
        self._crossing = frozenset(crossing or ())  # the offsets whose crossing a caller asks about (`crosses`)
        state = dict(known or {})
        state.pop(_CROSSED, None)  # a parent's history names the parent's offsets, never this text's
        if inherit_environment:
            state[_INHERITS] = True
            # `PWD` is the call's own directory, never this process's: an unknown one stays absent. A value the caller
            # already holds (a launcher's own environment) is the one the shell starts with, ahead of this process's.
            state.update({name: value for name, value in os.environ.items()
                          if re.fullmatch(r'[A-Za-z_]\w*', name) and '$' not in value and name != 'PWD'
                          and name not in (known or {})})
        if cwd is not None:
            state['PWD'] = cwd
        if places:
            state[_PLACES] = True
        if 'IFS' not in (known or {}):
            state['IFS'] = ' \t\n'  # bash never imports IFS: every shell starts with its default
        if 'CDPATH' not in state and not (inherit_environment and 'CDPATH' in os.environ):
            state['CDPATH'] = ''  # unset: a relative `cd` names its own directory
        integers = _known_integers(state)  # an inherited value that is a literal integer; one scan per walk (F25)
        if integers:
            state[_INTEGERS] = integers
        command = command or ""
        self.meaning = call_meaning if call_meaning is not None else meaning(command)
        state[_MEANING] = self.meaning
        self._text, self._record, self._depth = command, True, 0
        self._snapshots, self._ends = {}, []
        # The end-of-shell states of this scope (an `exit`, a `return`, an `exec` with a program, a failure errexit
        # may end on), each with the status it ends on; a child shell's are dropped at its boundary, where they become
        # a status (F4). `_dead` counts the walks of a path no run takes, whose ends end nothing.
        self._exits, self._dead, self._outcome = [], 0, None
        self._certain = {}  # segment start -> (a success outcome is reachable, a failure outcome is)
        self._effects = {}  # segment start -> the `Effect` `classify` read there (the last pass's, in a loop)
        self.passes, self.bounds = {}, {}  # loop start -> the passes it took, and the bound it computed there
        parsed = parse(command) if parse is not None else None
        self.segments = parsed.segments if parsed is not None else (lex(command) if lex is not None else [])
        self.tree = parsed.tree if parsed is not None else None
        self._closers = (parsed.closers or {}) if parsed is not None else {}
        # A PATH the call sets may resolve a trusted name to any program, so it is the same removal wherever it
        # stands. A substitution body is read where it stands, never call-wide: `_body_state` and `_apply_body`
        # install its removal at the segment that holds it.
        if self.meaning.path_written:
            state[_REMOVED] = True
        self._body_runs = 0  # how many untrusted bodies may have changed the filesystem by this point
        self._closer_items, self._case_items = set(), {}  # a body walk below reads them before they are filled
        if parsed is not None and parsed.tree is not None:
            self._closer_items = self._closer_body_items(parsed, state)
            self._case_items = self._case_body_segments(parsed)
        if _holds_current_body(command):
            # A current-shell body changes the parent where it stands, and a loop or a function may run the call's
            # commands after it: read the whole call as the walk reads code it cannot, from its first command.
            state = _unknown(state)
        if parsed is None or parsed.tree is None:
            state = _forget(state, _bare_names(command))
            words = [w.value for seg in (parsed.segments if parsed else ()) for w in seg.words]
            if (parsed is None or any(w in ("eval", "source") for w in words)
                    or any(seg.words and seg.words[0].value == "." for seg in parsed.segments)):
                state = _unknown(state)
            elif any(_moves(w) for w in words):
                state.pop("PWD", None)
            elif self._bodies_remove(self.segments, self._unremoved(state), 0):
                state = self._body_removal(state)
            end = state
        else:
            self._outcome = self._list(parsed.tree, state)
            end = _join(*self._outcome)
            # A header (`for`'s word list, a `case` subject) or a closer the walk never reaches records nothing: it
            # runs before the walk's body state, so the earlier segment's values are no map of what it sees.
            for segment in parsed.segments:
                self._snapshots.setdefault(segment.start, {})
        self._initial = state
        self._snapshots[len(command)] = {} if end is None else self._view(end)
        self._starts = sorted(self._snapshots)

    @staticmethod
    def _unremoved(state):
        """`state` without the removal flag: a body is judged by what it adds, never by what an earlier command left,
        or every body after any removal would read as one and the loop back edge would cascade it."""
        return {key: value for key, value in state.items() if key != _REMOVED}

    def _body_removes_here(self, segment, state):
        """True when the substitution bodies this segment holds may remove a path, judged by the same walk from
        `state`. A body that does not parse may run anything, so it counts as one."""
        return bool(segment.substitutions) and self._bodies_remove((segment,), self._unremoved(state), self._depth)

    def _body_removal(self, state):
        """`state` after a body the walk does not trust may have run. The body runs in a child shell, so it moves no
        directory and sets no value of this one; it acts here only through the filesystem, as a command the walk does
        not model does: it may have removed any path, so a later `cd` may fail. A removed or replaced directory makes a
        relative path under it fail, never land elsewhere, so the shell's directory stays the one it was."""
        self._body_runs += 1
        out = dict(state)
        out[_REMOVED] = True
        return out

    def _body_state(self, segment, state):
        """`state` a compound's own header or closer is read at: a body there runs before the compound's body, so
        every later command keeps the directory it stood in and carries the removal a later `cd` may fail on."""
        return self._body_removal(state) if self._body_removes_here(segment, state) else state

    def _apply_body(self, segment, state, outcome):
        """`outcome` after `segment` ran: the command's own word expansions run in subshells, so they leave its own
        directory certain (a body that took it makes the command fail, not move); a later command keeps that
        directory and carries the removal, and the body may have taken any path a later command runs against."""
        if not self._body_removes_here(segment, state):
            return outcome
        return tuple(None if side is None else self._body_removal(side) for side in outcome)

    def _closer_body_items(self, parsed, state):
        """The ids of the top-level `&&`/`||`/`;` items whose own closing segment holds a body the walk does not
        trust. A closer is no command the walk reaches, and its redirect is expanded when the compound is reached,
        so the poison belongs at the item's start rather than at the closer's text."""
        items = [and_or for and_or, _terminator in parsed.tree.items]
        starts = [self._item_start(item) for item in items]
        found = set()
        for segment in parsed.segments:
            if segment.start not in parsed.closers or not segment.substitutions:
                continue
            if self._body_removes_here(segment, state):
                index = max((k for k, start in enumerate(starts) if start <= segment.start), default=0)
                found.add(id(items[index]))
        return found

    def _case_body_segments(self, parsed):
        """For each `case` in `parsed`, the segments it expands at its entry: its subject and every clause pattern.
        A pattern sits between the subject and the first clause body, and the parser attaches no Simple to it."""
        owned = {simple.segment.start for simple in simples(parsed.tree)}
        found = {}
        for node in nodes(parsed.tree):
            if not isinstance(node, Case):
                continue
            segments = [node.subject] if node.subject is not None and node.subject.substitutions else []
            firsts = [next(iter(simples(body)), None) for body, _terminator in node.clauses]
            limit = min((one.segment.start for one in firsts if one is not None), default=None)
            for segment in parsed.segments:
                if segment.start in owned or not segment.substitutions:
                    continue
                if node.subject is not None and segment.start <= node.subject.start:
                    continue
                if limit is not None and segment.start >= limit:
                    continue
                segments.append(segment)
            found[id(node)] = segments
        return found

    @staticmethod
    def _item_start(item):
        """The source offset a top-level item starts at: the earliest segment any node of it holds."""
        starts = [simple.segment.start for simple in simples(item)]
        for node in nodes(item):
            starts.extend(segment.start for segment in getattr(node, "segments", ()) or ())
        return min(starts, default=0)

    def at(self, offset):
        """The values the shell holds when it reaches `offset`: the last point at or before it. A compound's closer is
        no command the walk reaches; bash opens its redirections at the compound's entry (`entry`), so it reads
        there."""
        index = bisect.bisect_right(self._starts, offset)
        if not index:
            return dict(self._initial)
        start = self._starts[index - 1]
        entry = self._closers.get(start, start)
        return self.at(entry) if entry < start else dict(self._snapshots[start])

    # -- the walk: each method returns (values on success, values on failure); None is an outcome no run reaches --
    def _view(self, state):
        """The values a point records: while an unread effect has run, none of them is certain."""
        return _unknown(state) if state.get(_STICKY) else dict(state)

    def _visible(self, state):
        """The state a command reads: code the walk cannot read ran on some path to here, so no value is trusted."""
        return _unknown(state) if state.get(_STICKY) else state

    def _meaning_at(self, state):
        """The one meaning fact the state carries: an inline `eval`'s resolved definitions reach the parent's later
        commands here, for dispatch and word resolution alike (`_pwd_proven` reads the same key), and a child
        shell's effects never enter this state (F4)."""
        return state.get(_MEANING) or self.meaning

    def _removed_here(self, mark, *states):
        """True when a path may have changed on some state a child shell ends in, its end-of-shell states included."""
        return any(state is not None and state.get(_REMOVED) for state in states) or any(
            state.get(_REMOVED) for state in self._ends[mark:])

    def _end_status(self, mark):
        """The status a child shell's parent sees when every path through it ended that shell: the one a literal
        code names on every path, else both (F6)."""
        statuses = {state.get(_STATUS, "both") for state in self._ends[mark:]}
        return statuses.pop() if len(statuses) == 1 else "both"

    def _bodies_remove(self, segments, state, depth):
        """True when any substitution body the lexer read in `segments` may remove a path. A body may run at any point
        of its segment (ruling O1), so one remover anywhere leaves every move of the call uncertain."""
        for segment in segments:
            for sub in segment.substitutions:
                if sub.current or self._body_removes(sub.body, state, depth):
                    return True
        return False

    def _body_removes(self, body, state, depth):
        """True when the substitution body `body` may remove a path, judged by the same walk, from `state`, with
        recording off. A body that does not parse may run anything, so it counts as one."""
        parsed = parse(body) if body is not None and depth < _MAX_EVAL else None
        if parsed is None or parsed.tree is None:
            return True
        if self._bodies_remove(parsed.segments, state, depth + 1):
            return True
        saved_ends, saved_exits = len(self._ends), len(self._exits)
        saved = self._text, self._record, self._depth
        self._text, self._record, self._depth = body, False, depth + 1
        try:
            ok, failed = self._list(parsed.tree, dict(state))
            end = _join(ok, failed)
            removed = any(one.get(_REMOVED) for one in self._ends[saved_ends:])
        finally:
            self._text, self._record, self._depth = saved
            self._ends = self._ends[:saved_ends]
            del self._exits[saved_exits:]
        return removed or bool(end and end.get(_REMOVED))

    def _snapshot(self, segment, state):
        if self._record:
            old, view = self._snapshots.get(segment.start), self._view(state)
            self._snapshots[segment.start] = view if old is None else _join(old, view)

    def _entry_span(self, segments, body, state):
        """Record the values a loop's own header and closers see: everything in `segments` before the body's first
        command runs at entry, with the values the shell holds there."""
        first = next(iter(simples(body)), None)
        limit = first.segment.start if first is not None else None
        for segment in segments:
            if limit is None or segment.start < limit:
                self._snapshots.setdefault(segment.start, self._view(state))

    def _loop(self, node, state):
        """The repeating part runs from the entry state until the entry stops changing (§4.4). Every component moves
        one way only (a value to absent, an export to unprovable, a flag to True), so the entries form a falling chain
        and the loop settles within the bound `_loop_bound` computes. A loop that reaches it reads unknown: its
        monotone premise broke. The snapshots already join across passes, so each point records the join of them."""
        self._entry_span(node.segments, node.body, state)  # a `for`/`select` header reads the entry values
        start = node.segments[0].start if node.segments else id(node)
        writes = self._loop_writes(node, state)
        bound = self._loop_bound(node, state, writes)
        self.bounds[start] = bound
        entry = dict(state)  # the first pass runs on the values the shell holds at the loop's entry
        mark = len(self._ends)
        for passes in range(1, bound + 1):
            self.passes[start] = passes
            ok, failed = self._loop_pass(node, entry)
            joined = _join(ok, failed)
            settled = entry if joined is None else _join(entry, joined)
            if settled == entry:
                return entry, entry
            entry = settled
        # The bound was reached, so the monotone premise broke and the loop may change anything: every fact the
        # passes published inside the loop is provisional, so it becomes unknown with the successor's state (F10).
        unknown = _unknown(entry)
        for segment in node.segments:
            self._snapshots[segment.start] = unknown
        for index in range(mark, len(self._ends)):
            self._ends[index] = unknown
        return unknown, unknown

    def _for_header(self, node, state):
        """`(name, value, every value is an integer, listed)` for the variable a `for`/`select` header binds before
        every pass, or None when the node is no `for`/`select` header or names no plain variable. `value` is the one
        literal every listed word reads, or None when the list is empty, lists several different words, or lists
        one the walk cannot read: the variable then holds no one literal the walk knows. `listed` is each literal a
        pass may bind (a `select` may bind none, the empty value), or None where a word is not one the walk reads."""
        if node.kind not in ("for", "select") or not node.segments:
            return None
        words = node.segments[0].words
        if len(words) < 3 or words[0].value not in ("for", "select") or not re.fullmatch(_NAME, words[1].value):
            return None
        if len(words) < 4 or words[2].value != "in":
            return words[1].value, None, False, None  # `for NAME` iterates the positional parameters
        readings = [literal_word(word, state) for word in words[3:]]
        if not readings or None in readings:
            return words[1].value, None, False, None
        listed = frozenset(readings) | (frozenset(("",)) if words[0].value == "select" else frozenset())
        return (words[1].value, readings[0] if len(listed) == 1 else None,
                all(_INTEGER.fullmatch(reading) for reading in listed), listed)

    def _loop_pass(self, node, entry):
        """(the state on success, on failure) after one run of the repeating part from `entry`."""
        if node.kind in ("for", "select"):
            header = self._for_header(node, entry)
            # The header binds its variable before the body, on every pass, through the simple assignment's own
            # transfer: `PWD=` never moves the shell, so a header that binds `PWD` binds no directory (F3).
            body_entry = entry if header is None else _assigned(entry, *header[:3])
            if header is not None and header[1] is None and header[3] and header[0] in body_entry.get(_ENV, ()):
                _env_set_each(body_entry, header[0], header[3])  # each pass binds one listed literal: one path each
            if node.head is not None:
                body_entry = self._for_arith(node.head, body_entry)  # the `for (( init; cond; step ))` header (F13)
            return self._list(node.body, body_entry)
        if node.kind == "while":
            ok, failed = self._list(node.head, entry)
            if ok is None:  # the head never succeeds, so the body never runs and the loop is over
                return None, failed
            body_ok, body_failed = self._list(node.body, ok)
            return body_ok, _join(body_failed, failed)
        if node.kind == "until":
            ok, failed = self._list(node.head, entry)
            if failed is None:  # the head never fails, so the body never runs and the loop is over
                return ok, None
            body_ok, body_failed = self._list(node.body, failed)
            return _join(body_ok, ok), body_failed
        if node.head is not None:
            self._command(node.head, entry)
        return self._list(node.body, entry)

    def _for_arith(self, header, state):
        """The state after a `for (( init; condition; step ))` header: the lexer's segments split the header at its
        own `;`s, and bash evaluates them on one arithmetic context in order, so the condition and the step read
        what the init wrote. Each part goes through the same arithmetic transfer as any other expression: a name it
        reads as code the state does not hold makes the header unread, and a name it assigns loses its binding and
        carries the integer fact an arithmetic result has (F13)."""
        body = state
        for segment in header.segments:
            assigned, unheld = _arithmetic(self._text[segment.start:segment.end], body)
            if unheld:
                return _unknown(body)  # header semantics the walk does not model stay unread
            body = _forget(body, assigned)
            if assigned:
                body[_INTEGERS] = body.get(_INTEGERS, frozenset()) | assigned
        return body

    def _loop_bound(self, node, state, writes):
        """One pass per component the repeating part may change, plus one: the names the entry holds or the part may
        set, each such name's environment entries (a value and an export attribute, either of which may grow to
        unprovable or both), allexport and the three flags."""
        env = state.get(_ENV, {})
        return len(state) + len(writes) + 4 * (len(env) + len(writes)) + len(_FLAG_KEYS) + 2

    def _loop_writes(self, node, state):
        """The names the repeating part's commands may set, with `PWD` when one may move, a `for`/`select` loop's
        own variable (its header assigns it before every pass), and a `for ((...))` header's own names (F13)."""
        names = set()
        if node.kind == "for" and node.segments:
            words = node.segments[0].words
            if len(words) > 1 and words[0].value in ("for", "select") and re.fullmatch(_NAME, words[1].value):
                names.add(words[1].value)
        for part in [node.body] + ([node.head] if node.head is not None else []):
            for simple in simples(part):
                effect = classify(simple, {}, self._meaning_at(state), self._text)
                names |= effect.mentions | set(effect.exports)
                if effect.move is not None:
                    names.add("PWD")
        if node.kind == "for" and node.head is not None:
            for segment in node.head.segments:  # a `for (( ))` header's own names
                names |= _arithmetic(self._text[segment.start:segment.end], {})[0]
        return names

    def _list(self, node, state):
        outcome, dead, jobs = (state, None), False, []
        for and_or, terminator in node.items:
            if state is None and not dead:
                dead, state = True, _unknown({})  # no run reaches past an `exit`, so its readers know nothing
                self._dead += 1
            elif state is None:
                state = _unknown({})
            if id(and_or) in self._closer_items:
                state = self._body_removal(state)  # its closing segment's body ran when the compound was reached
            if terminator == "&":
                jobs.append(self._job(and_or, state))
                mark, runs, exits = len(self._ends), self._body_runs, len(self._exits)
                ok, failed = self._and_or(and_or, state)  # a background job runs in a subshell, alongside what follows
                del self._exits[exits:]  # its exit ends the job, never this shell, and no outcome waits for it
                if self._removed_here(mark, ok, failed):
                    state = dict(state)
                    state[_REMOVED] = True  # the job runs at once: a later command sees what it may remove
                if self._body_runs > runs:
                    state = self._body_removal(state)  # its body outlives the subshell on the filesystem
                outcome = (state, None)
                continue
            outcome = self._and_or(and_or, state)
            state = _join(*outcome)
        if dead:
            self._dead -= 1
        result = (None, None) if dead else outcome
        return self._replay_jobs(jobs, result)

    def _job(self, and_or, state):
        """What a `&` job's later re-walk needs: its structure, its entry state, where it ends, and the point in the
        end-of-shell record its own walk begins at. A job holding no `Simple` (`((i++)) &`, `[[ -f x ]] &`, an array
        assignment, an empty `case`) ends at its own last source segment instead of over an empty sequence (F17/F21)."""
        ends = [segment.end for node in nodes(and_or) for segment in _node_segments(node)]
        return (and_or, dict(state), max(ends, default=0), len(self._ends))

    def _replay_jobs(self, jobs, result):
        """A `&` job runs alongside everything after it and outlives the shell that started it: when a later point
        (the call's end state and its end-of-shell states included) may have removed a path, the job is walked again
        from its entry with the removal set (N8). What the job sets or moves stays inside it."""
        for and_or, entry, end, mark in jobs:
            later = [one for offset, one in self._snapshots.items() if offset > end]
            later += self._ends[mark:] + [one for one in result if one is not None]
            if entry.get(_REMOVED) or not any(one.get(_REMOVED) for one in later):
                continue
            retry = dict(entry)
            retry[_REMOVED] = True
            exits = len(self._exits)
            self._and_or(and_or, retry)
            del self._exits[exits:]
        return result

    def _reach(self, node, state, run):
        if state is None:
            self._dead += 1  # a path no run takes: its snapshots are recorded, its ends end nothing
            try:
                run(node, {})
            finally:
                self._dead -= 1
            return None, None
        return run(node, state)

    def _and_or(self, node, state):
        ok, failed = self._pipeline(node.first, state)
        for op, pipeline in node.rest:
            if op == "&&":
                then_ok, then_failed = self._reach(pipeline, ok, self._pipeline)
                ok, failed = then_ok, _join(failed, then_failed)
            else:
                then_ok, then_failed = self._reach(pipeline, failed, self._pipeline)
                ok, failed = _join(ok, then_ok), then_failed
        return ok, failed

    def _pipeline(self, node, state):
        if len(node.commands) == 1:
            ok, failed = self._command(node.commands[0], state)
        else:
            ok = failed = self._parallel(node.commands, state)
        ok, failed = (failed, ok) if node.negated else (ok, failed)
        if failed is not None and not self._dead and (state.get(_ERREXIT) or state.get(_STICKY)):
            # errexit, on where the pipeline starts, may end this shell at its failure; read conservatively about
            # `&&`/`||` and condition positions, where bash carries the failure (fail closed).
            self._exits.append(dict(failed, **{_STATUS: "fail"}))
        return ok, failed

    def _parallel(self, commands, state):
        """The stages of a pipeline each run in a child shell, at the same time: each hands back only its removals,
        and a removal in any stage reaches every other, so the stages are walked again with it set. A body in a
        stage counts as a removal too (`_body_removal`)."""
        removed, runs, crossed = False, self._body_runs, set(state.get(_CROSSED, ()))
        for command in commands:
            mark, exits = len(self._ends), len(self._exits)
            ok, failed = self._command(command, state)
            removed |= self._removed_here(mark, ok, failed)
            # Every stage runs whatever the pipeline's status, so what a stage ran on all of its paths ran.
            crossed |= _crossed([one for one in (ok, failed) if one is not None] + self._exits[exits:])
            del self._exits[exits:]  # a stage's exit ends that stage
        body = self._body_runs > runs
        if (removed or body) and not state.get(_REMOVED):
            together = dict(state)
            together[_REMOVED] = True
            # A stage reads its own directory: the re-walk hands a sibling's removal over as `_REMOVED`, which makes
            # a later `cd` of that stage uncertain, and never as a lost directory at its own point.
            exits = len(self._exits)
            for command in commands:
                self._command(command, together)
            del self._exits[exits:]
        merged = dict(state)
        if crossed:
            merged[_CROSSED] = frozenset(crossed)
        if removed or body:
            merged[_REMOVED] = True  # a body in a stage outlives the subshell on the filesystem
        return merged

    @staticmethod
    def _meet(outcomes):
        ok = failed = None
        for one, other in outcomes:
            ok, failed = _join(ok, one), _join(failed, other)
        return ok, failed

    def _command(self, node, state):
        if isinstance(node, Simple):
            return self._simple(node, state)
        if isinstance(node, Group):
            mark, runs, exits = len(self._ends), self._body_runs, len(self._exits)
            ok, failed = self._list(node.body, state)
            if node.kind == "brace":
                return ok, failed
            ended = self._exits[exits:]
            del self._exits[exits:]  # the child's ends end the child: below they become the status its parent sees
            # A `( )` group is a child shell: the filesystem outlives it and its removals reach the parent, and its
            # values, moves and options die with it, and a body in it is a removal (`_body_removal`). An `exit` in it
            # ends the child, never the call: at the boundary it is the status the parent sees (F6).
            if self._body_runs > runs:
                state = self._body_removal(state)
            merged = dict(state)
            if self._removed_here(mark, ok, failed):
                merged[_REMOVED] = True
            # Each outcome the child reaches, by finishing or by an end whose status names it, is that outcome of the
            # group, and what every run of it ran is what the parent's matching path ran (F4, F6).
            succeeded = ([ok] if ok is not None else []) + [one for one in ended if one[_STATUS] in ("ok", "both")]
            failing = ([failed] if failed is not None else []) + [one for one in ended
                                                                  if one[_STATUS] in ("fail", "both")]
            if not succeeded and not failing:  # every end was on a path no run takes
                status = self._end_status(mark)
                return (merged if status != "fail" else None), (merged if status != "ok" else None)

            def side(states):
                if not states:
                    return None
                out = dict(merged)
                out.pop(_CROSSED, None)
                crossed = _crossed(states)
                if crossed:
                    out[_CROSSED] = crossed
                return out
            return side(succeeded), side(failing)
        if isinstance(node, If):
            outcomes, rest = [], state
            for condition, body in node.branches:
                ok, rest = self._reach(condition, rest, self._list)
                outcomes.append(self._reach(body, ok, self._list))
            outcomes.append((rest, None) if node.orelse is None else self._reach(node.orelse, rest, self._list))
            return self._meet(outcomes)
        if isinstance(node, Loop):
            owned = {simple.segment.start for simple in simples(node)}
            for segment in node.segments:  # a header or closer body runs before the loop's body, on every pass
                if segment.start not in owned:
                    state = self._body_state(segment, state)
            return self._loop(node, state)
        if isinstance(node, Case):
            for segment in self._case_items.get(id(node), ()):  # a subject or pattern is expanded once at entry
                state = self._body_state(segment, state)
            if node.subject is not None:
                self._snapshots.setdefault(node.subject.start, self._view(state))
            outcomes, previous, falls = [(state, None)], None, False
            for body, terminator in node.clauses:
                outcome = self._list(body, _join(state, previous) if falls else state)
                outcomes.append(outcome)
                previous, falls = _join(*outcome), terminator in (";&", ";;&")
            return self._meet(outcomes)
        if isinstance(node, Function):
            # A definition runs nothing and changes no state. A call of its name is unread through `meaning`, so a
            # body a later call runs is read there, with every value after it.
            return state, None
        state = self._visible(state)
        body = any(self._body_removes_here(segment, state) for segment in node.segments)
        for segment in node.segments:  # an Opaque command
            self._snapshot(segment, state)
        if body:
            state = self._body_removal(state)  # its own expansions run here, before any later command
        effect = classify(node, state, self._meaning_at(state), self._text)
        if self._record:
            self._effects.update((segment.start, effect) for segment in node.segments)
        if effect.unread:
            return self._apply(effect, state)
        rest = _forget(state, effect.mentions)
        if effect.removes:
            rest[_REMOVED] = True  # a value read as code is a body the walk does not trust (`_body_removal`)
        return rest, rest

    def _simple(self, node, state):
        outcome = self._simple_outcome(node, state)
        if self._record:  # an `eval` body's offsets are its own text, not this command's
            start = node.segment.start
            self._certain[start] = (outcome[0] is not None, outcome[1] is not None)
            if start in self._crossing:  # history only for an offset a caller asks about: no list grows it per command
                outcome = tuple(None if side is None else dict(side, **{_CROSSED: side.get(_CROSSED, frozenset())
                                                                        | {start}}) for side in outcome)
        return outcome

    def effect(self, offset):
        """The `Effect` of the command whose segment starts at `offset`, or None where the walk classified none (a
        closer, a header, a command that does not parse)."""
        return self._effects.get(offset)

    def entry(self, offset):
        """The offset bash performs the redirections of the segment at `offset` from: for a `}`, `fi`, `done`, `esac`
        or the redirect after a `( )`, the start of the first segment of the compound it closes (`Parsed.closers`), whose
        redirections bash opens before the compound's body runs; else `offset` itself. None when the command does not
        parse, so no segment's order is known."""
        if self.tree is None:
            return None
        return self._closers.get(offset, offset)

    def certain(self, offset):
        """(a success outcome is reachable at `offset`, a failure outcome is): what a command at that point can do."""
        return self._certain.get(offset, (True, True))

    def crosses(self, offset):
        """(every run that ends the call in success ran the simple command at `offset`, every run that ends it in
        failure did). The call's outcomes are its two end states and the end-of-shell states of its own scope, each
        under the status it ends with: an `exit` in a child shell ends the child, whose status its parent reads, and a
        failure errexit may end the shell at is one (F4, F5). An outcome no run reaches proves nothing, so it reads
        False, and so do a command that does not parse and an offset the walk was not asked about (`crossing`)."""
        if self._outcome is None or offset not in self._crossing:
            return False, False
        ok, failed = self._outcome

        def every(end, statuses):
            states = ([end] if end is not None else []) + [one for one in self._exits if one[_STATUS] in statuses]
            return bool(states) and all(offset in state.get(_CROSSED, ()) for state in states)
        return every(ok, ("ok", "both")), every(failed, ("fail", "both"))

    def _simple_outcome(self, node, state):
        state = self._visible(state)
        self._snapshot(node.segment, state)
        effect = classify(node, state, self._meaning_at(state), self._text)
        if self._record:
            self._effects[node.segment.start] = effect
        if self._gone is not None and effect.removes:
            self._note_removed(node, state)
        outcome = self._apply(effect, state)
        return self._apply_body(node.segment, state, outcome)

    def _apply(self, effect, state):
        """The one place an effect changes the state: the values and exports, the three flags, the move, the inline
        eval, and the outcomes it leaves. A path that ends the shell keeps the state it ends on as the scope's
        end-of-shell state, which a child shell's parents read."""
        if effect.eval_body is not None:
            return self._eval(effect.eval_body, state)
        if effect.unread:
            return _unknown(state), _unknown(state)  # it may install code: no later value is certain (_STICKY)
        if effect.removes or effect.sticky:
            state = dict(state)
        if effect.removes:
            state[_REMOVED] = True
        if effect.sticky:
            state[_STICKY] = True  # installed code may run around every later command
        if effect.move is not None:
            return self._move(*effect.move, state, effect.move_env)
        state = _forget(state, effect.mentions)
        for name in effect.unsets:
            _env_set(state, name, value=None, exported=False)
        for name, value, integer in effect.assigns:
            state = _assigned(state, name, value, integer)
        for name, exported in effect.exports.items():
            _env_set(state, name, exported=exported)
        if effect.errexit is not None:
            state[_ERREXIT] = effect.errexit
        if effect.allexport is not None:
            state[_ALLEXPORT] = frozenset((effect.allexport,))
        if effect.outcome == "none":
            ended = dict(state)
            ended[_STATUS] = effect.status  # the status a child shell's parent sees, "both" when no code names it
            self._ends.append(ended)
            if not self._dead:
                self._exits.append(ended)
            return None, None
        if effect.fallible:
            return state, _forget(state, [name for name, _value, _integer in effect.assigns])
        return {"both": (state, state), "ok": (state, None), "fail": (None, state)}[effect.outcome]

    def _move(self, head, operands, state, move_env=None):
        moved = _forget(state, ("PWD",))
        target = self._target(head, operands, state, move_env)
        if target is None:
            return moved, state
        moved["PWD"] = target
        # Existence is read when the guard runs, but an earlier command of the call may have removed the target:
        # then the cd fails and the shell stays where it was.
        if state.get(_REMOVED) and (self._gone is None or self._named_gone(target)):
            return moved, state
        return moved, (None if os.path.isdir(target) else state)  # a cd that fails leaves the directory

    def _note_removed(self, node, state):
        """Record each directory this command's own words name as removed or moved away."""
        if _shell_writes is None:
            return
        readings = [literal_word(word, state) for word in node.segment.words[node.at:]]
        _verb, targets = _shell_writes.program_writes(readings)
        for target in targets or ():
            if target.removed and target.subtree:  # a plain `rm` removes no directory
                self._gone.append(None if target.path is None
                                  else os.path.normcase(os.path.abspath(resolve_path(state.get("PWD", ""),
                                                                                     target.path))))

    def _named_gone(self, directory):
        directory = os.path.normcase(os.path.abspath(directory))
        return any(gone is None or directory == gone or directory.startswith(gone.rstrip("\\/") + os.sep)
                   for gone in self._gone)

    def _target(self, head, operands, state, move_env=None):
        """The directory a `cd`/`pushd` names, or None when it is not one literal path (`moved_directory`). A
        prefix `CDPATH` assignment changes the lookup for this move only (`move_env`)."""
        cdpath = move_env.get("CDPATH", state.get("CDPATH")) if move_env else state.get("CDPATH")
        return moved_directory(head, [literal_word(word, state) for word in operands],
                               state.get("PWD"), cdpath)

    def _eval(self, body, state):
        parsed = parse(body) if body is not None and self._depth < _MAX_EVAL else None
        if parsed is None or parsed.tree is None:
            return _unknown(state), _unknown(state)  # code the walk cannot read may run a remover
        saved_text, saved_record, saved_meaning = self._text, self._record, self.meaning
        saved_items, saved_cases = self._closer_items, self._case_items
        self.meaning = body_meaning(saved_meaning, body)  # the resolved body's own redefinitions count too (F5)
        state = dict(state, **{_MEANING: self.meaning})
        self._closer_items = saved_items | self._closer_body_items(parsed, state)  # the body's own closers
        self._case_items = dict(saved_cases)
        self._case_items.update(self._case_body_segments(parsed))
        self._text, self._record, self._depth = body, False, self._depth + 1
        try:
            return self._list(parsed.tree, state)
        finally:
            self._text, self._record, self.meaning = saved_text, saved_record, saved_meaning
            self._closer_items, self._case_items = saved_items, saved_cases
            self._depth -= 1


def literal_values(command, cwd=None, inherit_environment=True, known=None, meaning=None, crossing=(),
                   gone=None, places=False):
    """An order-aware view of `command`'s literal variables; `LiteralValues.at(offset)` reads them at a point.

    A reader proving what a call that already ran did passes `inherit_environment=False`: this process's
    environment is no fact about a shell that ran elsewhere. `PWD` and `$(pwd)` stay, because the call's own
    `cwd` supplies them. `meaning` is the call-wide `Meaning` of the call `command` is a body of, so a body reads the
    names its parent redefines; None reads `command`'s own. `crossing` names the simple commands' offsets whose
    `crosses` a caller will ask; the walk keeps path history for those only. `places`: the reader decides only where
    a path lies (a write's or a git call's place), so a directory `d=$(mktemp -d)` makes reads as a stand-in path
    under its parent; a reader that keeps a value's string (a record path, an ownership row) leaves it off."""
    return LiteralValues(command, cwd, inherit_environment, known, meaning, crossing, gone, places)


# -- what one word becomes ----------------------------------------------------------------------------------------------
_REFERENCE = re.compile(r"\$(?:\{(" + _NAME + r")\}|(" + _NAME + r")|\(pwd\)|(\(\s*mktemp\s+-d(?:\s+-t\s+[\w.]+)?\s*\)))")
_MADE = re.compile(r"\$\(\s*mktemp\b")  # an assignment value a program prints, which may fail
# The name of a directory the walk places and cannot name (`_mktemp_directory`): a reader that keeps a string past the
# call refuses a value holding it (`is_stand_in`).
STAND_IN = "mktemp-d.walk-stand-in"


def is_stand_in(text):
    """True when `text` holds a stand-in path the walk placed without its name."""
    return isinstance(text, str) and STAND_IN in text


def _mktemp_directory(state):
    """The directory a bare `$(mktemp -d)` makes, or None when the walk cannot place it: `mktemp` makes a fresh one
    under the TMPDIR its environment passes (`/tmp` when none or empty), so the value is that parent with a stand-in
    name, as no reader decides on the name, only on where it lies. The call-wide `Meaning` must prove the program is
    the system `mktemp`, as `_pwd_proven` does for `pwd`, and every path must pass one TMPDIR the walk holds. Only
    a reader that places paths reads it (`_PLACES`)."""
    call = state.get(_MEANING)
    if not state.get(_PLACES) or call is None or call.redefines("mktemp") or call.path_written:
        return None
    passed = _passed(_env_pairs(state, "TMPDIR"))
    if len(passed) != 1:
        return None
    parent = next(iter(passed))
    if parent == _UNPROVABLE:
        return None
    return (parent or "/tmp").rstrip("/\\") + "/" + STAND_IN
# Characters bash globs in an unquoted word or an unquoted expansion's value.
GLOB = re.compile(r"[*?\[\]]")
_BRACE = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")


def _pwd_proven(state):
    """True when the call-wide `Meaning` proves `$(pwd)` runs the shell's `pwd`: no function, alias or PATH write in
    the call can reach it. The substitution executes a program, so a shortcut without that proof is no reading (F6)."""
    call = state.get(_MEANING)
    return call is not None and not call.redefines("pwd") and not call.path_written


def _parts_from(parts, start=0):
    """`parts` from character `start` on, each part cut where `start` falls inside it."""
    out = []
    for text, kind in parts:
        if start >= len(text):
            start -= len(text)
            continue
        out.append((text[start:], kind))
        start = 0
    return out


def _split_word(word, at):
    """`word` cut at character `at` into its prefix and tail, each carrying the lexical parts that cover it."""
    head, tail, left = [], [], at
    for text, kind in word.parts:
        if left >= len(text):
            head.append((text, kind))
            left -= len(text)
        elif left:
            head.append((text[:left], kind))
            tail.append((text[left:], kind))
            left = 0
        else:
            tail.append((text, kind))
    return (word._replace(value=word.value[:at], quoting=word.quoting[:at], parts=tuple(head)),
            word._replace(value=word.value[at:], quoting=word.quoting[at:], parts=tuple(tail)))


def _pieces(parts, state, start=0, made=False):
    """The expansion core over a word's lexical `parts`: `(text, quoting, expanded)` for each character that stays
    literal and for each `$NAME`, `${NAME}` or a proven `$(pwd)` read from `state`, or None when an unknown name,
    another substitution or any other `$` or backtick the shell expands remains. A reference is read inside one part
    only, so a `$` of one part is never joined with the text of another (F2). With `made` (a plain assignment's value,
    whose status the walk splits), a proven bare `$(mktemp -d)` reads as the directory it makes; anywhere else its
    failure prints nothing and the word changes shape (an unquoted `cd $(mktemp -d)` becomes a bare `cd` to HOME), so
    it stays unread."""
    out = []
    for text, kind in _parts_from(parts, start):
        i = 0
        while i < len(text):
            char = text[i]
            if char in "$`" and kind != "s":
                match = _REFERENCE.match(text, i)
                if match is None:
                    return None
                name = match.group(1) or match.group(2)
                if match.group(3):  # `$(mktemp -d)` runs the program `mktemp`, which the call may redefine
                    directory = _mktemp_directory(state) if made else None
                    if directory is None:
                        return None
                    out.append((directory, kind, True))
                elif name is None:  # `$(pwd)` runs the program `pwd`, which the call may redefine
                    if not _pwd_proven(state) or state.get("PWD") is None:
                        return None
                    out.append((_bash_pwd(state["PWD"]), kind, True))  # the string bash prints, not the native cwd
                elif state.get(name) is None:
                    return None
                else:
                    out.append((state[name], kind, True))
                i = match.end()
                continue
            out.append((char, kind, False))
            i += 1
    return out


def expand_literal(token, assignments, parts=None):
    """`token` read as an assignment or environment value: `$NAME`, `${NAME}` and a proven `$(pwd)` replaced from
    `assignments`, never split or globbed; None when an unknown name, another substitution or any other `$` remains.
    `parts` are the word's lexical parts when the token came from a lexed word."""
    pieces = _pieces(parts if parts is not None else [(token, "u")], assignments)
    return None if pieces is None else "".join(text for text, _kind, _expanded in pieces)


def literal_word(word, state, glob=False):
    """The one word bash passes for the lexed `word` at `state`, or None when it is not one literal word: an unknown
    name, a substitution other than a proven `$(pwd)`, an unquoted expansion whose value holds an IFS or glob
    character (or while IFS is unknown), an unquoted glob or brace expansion, a `~` the reader cannot name, or an
    unquoted empty expansion with no quoted fragment that is no word at all. With `glob`, an unquoted glob character
    of the word's own text stays in the reading as the pattern bash matches."""
    pieces = _pieces(word.parts, state)
    if pieces is None:
        return None
    ifs = state.get("IFS")
    for text, kind, expanded in pieces:
        if kind == "u" and expanded and (ifs is None or any(c in ifs for c in text) or GLOB.search(text)):
            return None
    bare = "".join(text if kind == "u" and not expanded else " " for text, kind, expanded in pieces)
    if _BRACE.search(bare) or (not glob and (re.search(r"[*?]|\[.*\]", bare))):
        return None
    reading = "".join(text for text, _kind, _expanded in pieces)
    if not reading and not any(kind in ("s", "d") for _text, kind in word.parts):
        return None  # an unquoted empty expansion with no quoted fragment is no word
    if re.search(r"[=:]~", bare):
        return None  # an assignment-shaped argument's `~` is expanded too, from a HOME the reader does not apply
    if bare[:1] == "~":  # the tilde prefix runs to the first unquoted `/`; only a bare `~` names HOME
        if bare[:2] not in ("~", "~/") or state.get("HOME") is None:
            return None
        return state["HOME"] + reading[1:]
    return reading  # a `~` left in the reading was quoted or escaped: bash passes it literally (F2)


_OPTION_NAME = re.compile(r"--[A-Za-z][A-Za-z-]*")


def lead_reading(word, reading):
    """The reading of the git word `word` (`reading` its `literal_word`) for `_git_options.leading`, the options before
    the subcommand: its value, or for a word the walk cannot read whose own text names a long option
    (`--git-dir="$X"`) that option with an unread value, else `_UNPROVABLE`. The option's name and the `=` are literal
    text that no expansion changes, so the word is that option, and the next word is the subcommand, where no unquoted
    expansion may split the word into several."""
    if reading is not None:
        return reading
    parts = word.parts
    if any(kind == "u" and re.search(r"[$`]", text) for text, kind in parts):
        return _UNPROVABLE
    prefix = ""
    for text, kind in parts:
        stop = re.search(r"[$`]", text) if kind != "s" else None
        prefix += text[:stop.start()] if stop else text
        if stop:
            break
    name, equals, _value = prefix.partition("=")
    return name + "=" + _UNPROVABLE if equals and _OPTION_NAME.fullmatch(name) else _UNPROVABLE


def is_git(program):
    """True when the program word that reads as `program` (None: unread) runs git."""
    return program is not None and os.path.basename(program.replace("\\", "/")).lower().removesuffix(".exe") == "git"


def command_readings(words, state):
    """`literal_word` of each of `words`, a simple command's words from its program word on (None where a word is not
    one), except that where the program is `git` each word before its subcommand reads as `lead_reading` says: an
    option whose own text names it keeps its name and an unread value, so a reader of the words (the write grammar,
    `_git_commit`) finds the subcommand where git finds it."""
    readings = [literal_word(word, state) for word in words]
    if not readings or not is_git(readings[0]):
        return readings
    lead = [lead_reading(word, reading) for word, reading in zip(words[1:], readings[1:])]
    _options, at = _leading_options(lead)
    readings[1:1 + at] = lead[:at]
    return readings


# The write grammar reads this module's names, so it loads after them: `classify` asks it back at call time
# (`_proved_by_grammar`). A module-level import, so a planted copy of a guard carries it with this module. Without the
# lexer the grammar cannot import, and nothing classifies (`_git_commit` reports LEXER_ERROR).
try:
    import _shell_writes  # noqa: E402
except Exception:
    _shell_writes = None
