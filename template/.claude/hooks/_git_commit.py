"""
Shared parser for commit guards; its PreToolUse entry folds tracked `add && commit` before guards.

A guard that matches the raw command string denies on text the shell never runs (a heredoc
commit message quoting the command), evaluates the wrong repo (`git -C <path>`, a preceding
`cd <path>`), and misses the shapes that widen a commit's content (`-a`, `--amend`, a
pathspec). Nine guards each parsed privately and each carried a different subset of those
holes; this module is the single home, so a fix lands in every guard at once.

    commit_invocations(command, cwd)    -> [CommitInvocation]  every executing commit-like segment
    staged_paths(rest, cwd, env)        -> (paths, None) | (None, failing-git-subcommand)
    commit_source(rest, cwd, env)       -> "index" | "worktree" | None  where the published content is read; None when `-i` mixes sources
    commit_message(rest, cwd)           -> str | None  the message a commit carries, None when unknowable
    common_dir(path, env)               -> str | None  the repo's git common dir
    memoized()                          context: run_git answers a repeated read-only query once, and the
                                        location facts (`rev-parse` top level, git dir, common dir) of a folder from one read
    fresh()                             context: a new memo even inside one, after the caller changed the repo
    invalidate()                        drop every memo answer; the caller changed the repository they read
    in_project(cwd, project_root, env)  -> bool  the commit targets this project's repo (worktrees included)
    incoming_paths(sub, rest, cwd, env) -> same shape, for merge / cherry-pick / revert
    resolve_index(git_env, cwd)         -> (git_env, None) | (None, reason the index is unreadable)
    bypass_declared(inline_env, VAR)    -> True when VAR=1 in the hook's env OR inline on the command

A commit publishes the index its GIT_* variables name (`GIT_INDEX_FILE=<f> git commit`, or an
earlier `export`). Each invocation carries them as `git_env`, and every git read made to judge that
commit passes it: reading the default index judges content the commit never had.

Fail posture belongs to the caller: this module reports git failure as `None`, and a guard
decides whether that denies (enforcement) or allows (advisory).

The shell state a commit's directory and environment are read from (`literal_values`, `resolve_cd`) is the command walk in
`_shell_walk.py`, which the delete floor and the own-worktree proof read as well.
"""
import json
import os
import re
import sys
import shlex
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

# `tools/` behind `hooks/`, as v1's parser left it: the v1 hooks that load this module import `tools/sidecar_argv.py`
# (the sidecar launcher readers) by name.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from _shell_lex import (literal_launcher_body, executable_index, lex, options,
                            executable_text, executable_spans, command_words, executable_word,
                            PowerShellText, command_prefix, command_parts, PROGRAM_WRAPPERS,
                            base as _program_name)
except Exception as _exc:  # each guard that needs the parser imports it itself and denies on its failure
    literal_launcher_body = executable_index = lex = options = command_prefix = None
    PROGRAM_WRAPPERS = ()
    command_parts = None
    PowerShellText = ()
    executable_spans = command_words = executable_word = None
    LEXER_ERROR = '%s: %s' % (type(_exc).__name__, _exc)

    def executable_text(command):
        return command
else:
    LEXER_ERROR = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_options import AWAY, GIT_OPTIONS, NO_OPTIONS, alias_words, leading  # noqa: E402
import _git_run  # noqa: E402
from _git_run import git_environ, soft_text  # noqa: E402,F401  git_environ: v1 importers until cutover
from _shell_walk import (_ENV, _UNPROVABLE, Arg, env_seed, _git_env_at, _head,  # noqa: E402
                         git_env_maybe, arguments, command_environment, is_git, lead_reading, literal_values,
                         moves_configuration, resolve_cd, resolve_path)
try:
    import _shell_code  # noqa: E402  the one production of the code a command holds
    _SHELL_PIECES = _shell_code._SHELL_KINDS
except Exception:  # each guard that needs the parser imports it itself and denies on its failure (LEXER_ERROR)
    _shell_code = None
    _SHELL_PIECES = ()

__all__ = [
    "CommitInvocation", "LauncherWord", "COMMIT_LIKE",
    "segments", "git_invocation", "base_rev", "git_invocations", "commit_invocations",
    "parse_commit_args", "run_git", "staged_paths", "incoming_paths", "bypass_declared",
    "commit_source", "commit_message",
    "resolve_index",
    "common_dir", "in_project", "memoized",
]

# Global flags that select the repository; git treats each as the GIT_* variable beside it, and the
# invocation's `git_env` carries them so every read made to judge the commit targets the same repo. Git's global
# options are `_git_options`'.
_REPO_FLAGS = (("--git-dir", "GIT_DIR"), ("--work-tree", "GIT_WORK_TREE"))

# Subcommands that create a commit whose content is not the index alone.
COMMIT_LIKE = {"commit", "merge", "cherry-pick", "revert"}


def commit_options(rest):
    """`git commit <rest>` (or a merge's, cherry-pick's or revert's arguments) parsed once through `_git_options`'s
    commit row: `_shell_lex.Options`."""
    return options(list(rest), *GIT_OPTIONS["commit"])


@dataclass(frozen=True)
class LauncherWord:
    """Enclosing body word's outermost source span and its shell quote delimiter."""
    start: int
    end: int
    quote: str


@dataclass
class CommitInvocation:
    sub: str                 # "commit" | "merge" | "cherry-pick" | "revert"
    rest: list               # args after the subcommand
    cwd: str                 # the repo the command targets (payload cwd + cd + -C)
    inline_env: dict = field(default_factory=dict)
    # The one environment the git process runs with (`invocation_env`), as an overlay on the hook process's: each name
    # `_shell_walk.git_environment_name` reads (GIT_*, the program names such as EDITOR, HOME, XDG_CONFIG_HOME) where it
    # differs from it. Every git read for the invocation takes it; None unsets.
    git_env: dict = field(default_factory=dict)
    assignments: dict = field(default_factory=dict)
    subcommand_end: int | None = field(default=None, compare=False)
    body_path: tuple[LauncherWord, ...] | None = field(default=None, compare=False)
    # Why `cwd` is None, the one reading of "wrapper" and the reasons beside it: "wrapper" (env, sudo or xargs, or a trap,
    # watch or launcher body, owns the call's directory, arguments and environment: no `git_env`, and `unwrapped` holds
    # the call as the wrapper places it), "chdir" (a `-C` value, or a wrapper's directory option such as `env -C "$D"`
    # on the `unwrapped` call, that is not a literal path: `git_env` is read) or "cwd" (the shell's own directory is
    # unknown at the call).
    opaque: str = field(default="", compare=False)
    # For each call with `opaque == "wrapper"`: the call as the shell and the wrapper's own literal options place it, as if the
    # wrapper only passed it through: the directory its `-C`/`-D`/`--chdir` option names, the `NAME=value` words it
    # carries, the repository its own `-C` then selects. What the wrapper does to the rest of the environment is not
    # proved, so the call itself stays opaque (cwd None, no `git_env`); a reader that asks where the call may land, not
    # what it publishes, reads this. None for every other call.
    unwrapped: "CommitInvocation | None" = field(default=None, compare=False)
    # Each name the call's `git_env` reads `_UNPROVABLE` from the shell (`_shell_walk.git_env_maybe`): what every path
    # to the call passes it (a literal, None for no entry, `_UNPROVABLE` for a value the walk does not hold), or None
    # where code the walk cannot read ran first. A name the call's own words or git's own flags set has no entry.
    git_env_maybe: dict = field(default_factory=dict, compare=False)
    # Each word of `rest` as the one word bash passes (`_shell_walk.literal_word`), None where it is not one.
    read_rest: list | None = field(default=None, compare=False)
    # The source spelling of each `rest` word, in the same order: the documented commit-pathspec exception reads it
    # only for an operand whose reading is None (F1).
    raw_rest: list | None = field(default=None, compare=False)
    # The words, as written, of the top-level segment that runs this call: for a call inside a launcher body or a
    # substitution, the outer segment's. It is the text the client's permission rules see.
    spelled: tuple = field(default=(), compare=False)


_CONTINUATION = re.compile(r"\\\r?\n")


def join_continuations(command):
    """`command` with each backslash-newline blanked to spaces of the same length, so every offset still reads the
    source (`bash_backslash_fidelity` finds a wrapped segment's place in the command this way)."""
    return _CONTINUATION.sub(lambda match: " " * len(match.group(0)), command)


def segments(command):
    """The source text of each simple command `command` runs at its top level (`_shell_lex.lex`): split at `||`,
    `&&`, `;`, `|`, `&`, `(`, `)` and newlines outside quotes and substitutions, heredoc bodies and comments
    excluded."""
    command = command or ""
    for seg in lex(command):
        yield command[seg.start:seg.end]


def _tokens(segment):
    """The word values of a segment, redirections and comments excluded."""
    return [w.value for seg in lex(segment) for w in seg.words]


def git_invocation(segment, state=None):
    """(args, chdirs, inline_env) for a git segment, or None if not a git invocation. `chdirs` is the `-C` operands
    in order (None when there are none). `inline_env` holds the segment's `VAR=value` prefix plus
    `--git-dir`/`--work-tree` as GIT_DIR/GIT_WORK_TREE. The program sits where `_head` reads it, so reserved words,
    `time [-p]`, `NAME=value` and `builtin`/`command` all step aside.

    With `state`, every word is read once through `literal_word` and the program, subcommand, selection flags and
    operands are assigned on those readings (F1): `args` are then the readings (`_UNPROVABLE` where a word is opaque)
    and `chdirs` the source words with their readings. Without it the words are read as their own text."""
    parts = _git_invocation_parts(segment, state)
    return parts[:3] if parts is not None else None


def _git_invocation_parts(segment, state=None, at=None, edits=None):
    """`git_invocation`'s (args, chdirs, inline_env) plus the environment git's own flags set alone (`flag_env`: `-c`
    as GIT_CONFIG_PARAMETERS, `--git-dir`, `--work-tree`), each built once: `inline_env` is the segment's `NAME=value`
    prefix with `flag_env` on top, so a reader asking whether the call sets anything reads one dictionary. `at` is the
    program's index and `edits` the environment edits before it, where the caller has read past wrappers (`_program`,
    the one reading of a prefix); the default is `_head`'s, the program this shell runs itself, and its assignments."""
    words = [word for seg in lex(segment) for word in seg.words]
    at = _head(words) if at is None else at
    if at >= len(words):
        return None
    if edits is None:
        edits = [("set", index) for index in range(at) if _ASSIGNMENT_WORD.match(words[index].value)]
    view = arguments(words, state) if state is not None else None
    readings = [arg.value for arg in view] if view is not None else [word.value for word in words]
    args_text = [value if value is not None else _UNPROVABLE for value in readings]
    prefix_env = {}
    for index in (edit[1] for edit in edits if edit[0] == "set"):
        token = words[index].value  # a prefix assignment is `NAME=` in the source, whatever its value reads as
        if "=" in token:
            key, _, raw = token.partition("=")
            reading = readings[index]
            prefix_env[key] = (reading.split("=", 1)[1]
                               if reading is not None and "=" in reading else raw)
    # The program the shell runs: any case and `.exe` reach git on Windows (`_shell_walk.is_git`, the one test).
    if not is_git(args_text[at]):
        return None
    args = args_text[at + 1:]
    chdirs, flag_env = [], {}
    # roles on the readings, never on a word's spelling (F1): a word the walk cannot read is the option its own literal
    # text names, or an unread word (`_shell_walk.lead_reading`)
    given, j = leading([lead_reading(arg.word, arg.value) for arg in view[at + 1:]] if view is not None else args)
    for option in given:
        if option.name == "-C" and option.takes:
            chdirs.append(view[at + 2 + option.at] if view is not None else words[at + 2 + option.at])
        for flag, var in _REPO_FLAGS:
            if option.name == flag and option.value is not None:
                flag_env[var] = option.value
    flag_env.update(config_env(given))
    return args[j:], tuple(chdirs) or None, {**prefix_env, **flag_env}, flag_env


def config_env(given):
    """{GIT_CONFIG_PARAMETERS: ...} for the `-c` and `--config-env` options of `given` (`_git_options.leading`'s
    options), or {} when there are none. A `-c key=value` reaches the judging reads as git's own env form, so
    `git config --get` sees it; a value the shell does not hold, and `--config-env` (its value comes from an
    environment variable when git runs), make the configuration one the guard does not hold (`_UNPROVABLE`)."""
    entries = ""
    for option in given:
        if option.name == "--config-env":
            return {"GIT_CONFIG_PARAMETERS": _UNPROVABLE}
        if option.name == "-c" and option.takes:
            if option.value == _UNPROVABLE:
                return {"GIT_CONFIG_PARAMETERS": _UNPROVABLE}
            entries = (entries + " '%s'" % option.value.replace("'", "'\\''")).strip()
    return {"GIT_CONFIG_PARAMETERS": entries} if entries else {}


def invocation_env(state, words, at, flag_env):
    """The one environment a git invocation runs with, as an overlay on the hook process's
    environment (`run_git`'s): what the command sees at `state` (`_shell_walk.command_environment`: the shell's
    exports, the command's own `NAME=value` prefix `words[:at]`), then the values git's own flags set (`flag_env`:
    `-c` as GIT_CONFIG_PARAMETERS, `--git-dir`, `--work-tree`; each `-c` entry appended to the GIT_CONFIG_PARAMETERS it
    inherits, as git does)."""
    env = command_environment(state, words, at)
    flags = dict(flag_env)
    entries = flags.get("GIT_CONFIG_PARAMETERS")
    if entries is not None:
        # git appends each `-c` entry to the GIT_CONFIG_PARAMETERS it inherits, never replaces it
        inherited = env.get("GIT_CONFIG_PARAMETERS", os.environ.get("GIT_CONFIG_PARAMETERS"))
        if _UNPROVABLE in (entries, inherited):
            flags["GIT_CONFIG_PARAMETERS"] = _UNPROVABLE
        elif inherited:
            flags["GIT_CONFIG_PARAMETERS"] = inherited + " " + entries
    env.update(flags)
    return env


def resolve_index(git_env, cwd):
    """(git_env with GIT_INDEX_FILE as a native path, None), or (None, reason) when the guard cannot
    read the index the commit will publish. Git reads a missing index as EMPTY, so an unreadable one
    would make every guard judge a phantom commit that deletes the whole tree."""
    value = (git_env or {}).get("GIT_INDEX_FILE")
    if value is None:
        return git_env, None
    if value == _UNPROVABLE:
        return None, ("GIT_INDEX_FILE may be exported here on only some paths, or set to a value the shell does not "
                      "hold (an unset or computed variable, or a command the guard cannot read ran first: `source`, "
                      "`eval`, an unresolved program word, a loop or function body that may set anything), so the "
                      "guard cannot prove which index the "
                      "commit publishes; put that export or command in its own call, then commit")
    if "$" in value or "`" in value:
        return None, ("GIT_INDEX_FILE=%s is not a literal path, so the guard cannot read the index "
                      "this commit publishes; name the index by its literal path" % value)
    path = resolve_path(cwd, value)  # a read value: a `~` left in it is the directory `~`, never HOME (F7)
    if not os.path.isfile(path):
        return None, ("GIT_INDEX_FILE=%s does not exist when the guard runs; build the index in an "
                      "earlier call, then commit it by its literal path" % value)
    return dict(git_env, GIT_INDEX_FILE=path), None


_ASSIGNMENT_WORD = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')


def _launcher_context(segment, cwd, exported, assignments):
    """`_shell_code.launcher_context`: the one reading of a literal launcher body's scope, for the rewrite below."""
    if executable_index is None or _shell_code is None:
        return None
    return _shell_code.launcher_context(segment, cwd, exported, assignments)


def _body_source(segment, body, parsed, tokens):
    """Safe literal body word and decoded-character boundaries in its segment."""
    if parsed is None:
        return None
    words = parsed[0]
    if body.end != body.start + 1 or len(tokens) != len(words):
        return None
    word = words[body.start]
    raw = segment[word.start:word.end]
    if word.value != body.body:
        return None
    if re.fullmatch(r"'[^']*'", raw):
        offsets = tuple(range(word.start + 1, word.end))
    elif re.fullmatch(r'"(?:[^"\\$`]|\\.)*"', raw):
        offsets, decoded, i = [word.start + 1], [], 1
        while i < len(raw) - 1:
            if raw[i] == '\\' and raw[i + 1] in '\\"':
                i += 1
            decoded.append(raw[i])
            i += 1
            offsets.append(word.start + i)
        if ''.join(decoded) != body.body:
            return None
        offsets = tuple(offsets)
    else:
        return None
    return word, raw[0], offsets


def _subcommand_end(segment, args):
    words = segment.words
    index = len(words) - len(args)
    return words[index].end if 0 <= index < len(words) else None


# Wrappers that own the environment or the arguments of the program they run: its repository and environment cannot be
# proved. Every other prefix (`timeout`, `nohup`, `nice`, `stdbuf`, `exec`, `command`, `time`) runs it where the shell is.
_OPAQUE_PROGRAMS = frozenset(("env", "sudo", "xargs"))


def _program(words):
    """(index of the program the lexed `words` run, the wrapper directory options before it as `(index, prefix)`,
    whether an opaque wrapper stands before it, the environment edits before it as `_shell_lex.command_parts` reads
    them, each index into `words`): the one reading of where a command's program sits past reserved words,
    assignments, `time`, `command`, `builtin` and the wrappers (`PROGRAM_WRAPPERS`), and of which words before it are
    wrapper options, their values and environment edits."""
    values = [word.value for word in words]
    at = _head(words)
    edits = [("set", index) for index in range(at) if _ASSIGNMENT_WORD.match(words[index].value)]
    index, chdirs, more = command_parts(values[at:], through=PROGRAM_WRAPPERS)
    opaque = any(_program_name(value) in _OPAQUE_PROGRAMS for value in values[at:at + index])
    dirs = [(None if where is None else at + where, prefix) for where, prefix in chdirs]
    edits += [edit if edit[0] == "clear" else (edit[0], None if edit[1] is None else at + edit[1]) + edit[2:]
              for edit in more]
    return at + index, dirs, opaque, edits


def _git_call(segment, state):
    """The `CommitInvocation` a literal git segment runs with the values `state`, or None when it runs no git call.
    The segment's cwd, `-C` operands and GIT_* environment are the shell's own values there. A call behind `env`, `sudo`
    or `xargs` is opaque (`unwrapped` holds the reading as if they only passed it through); a wrapper that only moves
    the process (`timeout`, `nohup`, `nice`, `exec`) is the bare call."""
    words = [word for seg in lex(segment) for word in seg.words]
    at, dirs, wrapped, edits = _program(words)
    parsed = _git_invocation_parts(segment, state, at, edits)  # every word read once; roles assigned on those readings (F1)
    if parsed is None or not parsed[0]:
        return None
    args, chdirs, inline_env, flag_env = parsed
    view = arguments(words, state)
    # A wrapper's directory option moves the wrapped call; each operand is the one word bash passes.
    moves = [Arg(view[index].word, None if view[index].value is None else view[index].value[prefix:])
             if index is not None and index < len(view) else Arg(None, None) for index, prefix in dirs]
    target, unread = state.get('PWD'), False
    for arg in moves + list(chdirs or ()):
        moved = arg.value
        unread |= moved is None
        # An absolute `-C` names its repository whatever directory the shell holds, in the spelling the shell takes
        # (`/c/x` under Git Bash is absolute; `resolve_path` reads it as the drive path it names).
        target = (resolve_path(target or '', moved)
                  if not unread and (target is not None or os.path.isabs(resolve_path('', moved))) else None)
    read_rest = [None if value == _UNPROVABLE else value for value in args[1:]]
    raw_rest = [word.value for word in words[len(words) - len(args) + 1:]]
    git_env = invocation_env(state, words, at, flag_env)
    if target is not None:
        for var in ('GIT_DIR', 'GIT_WORK_TREE'):
            if git_env.get(var) and '$' not in git_env[var]:
                git_env[var] = resolve_path(target, git_env[var])  # a read value: `~` stays the directory `~` (F7)
    # `chdir` only when the `-C` operand itself is unreadable; a literal relative one leaves the shell's directory the
    # reason the target is unknown, whichever command came before.
    why = "" if target is not None else ("chdir" if unread else "cwd")
    maybe = {name: values for name, values in git_env_maybe(state).items()
             if git_env.get(name) == _UNPROVABLE and name not in inline_env and name not in flag_env}
    call = CommitInvocation(args[0], args[1:], target, inline_env, git_env, dict(state), opaque=why,
                            read_rest=read_rest, raw_rest=raw_rest, git_env_maybe=maybe)
    if not wrapped:
        return call
    text = _git_invocation_parts(segment, None, at, edits) or parsed  # the words as written: the wrapper owns their reading
    return CommitInvocation(text[0][0], text[0][1:], None, {}, {}, {}, opaque="wrapper", unwrapped=call)


_ALIAS_DEPTH = 5  # aliases of aliases git follows before this reads the call as unread


def _aliases(cwd, env):
    """{name: value} of the `alias.*` entries git reads in `cwd` with `env`, or None when its configuration is not one
    the guard holds (a `-c`, `GIT_CONFIG_*` or HOME value the shell does not hold)."""
    if any(value == _UNPROVABLE for key, value in (env or {}).items() if moves_configuration(key)):
        return None

    def read():
        found = {}
        for line in (run_git(['config', '--get-regexp', r'^alias\.'], cwd, env) or '').splitlines():
            name, _, value = line.partition(' ')
            found[name[len('alias.'):]] = value
        return found
    return cached(('git-aliases', os.path.normcase(os.path.realpath(cwd or '.')), tuple(sorted((env or {}).items()))),
                  read)


def alias_expansion(sub, cwd, env=None):
    """`(subcommand, words)` git runs for `git <sub> <rest>`: the subcommand it expands to and the words that go before
    `rest`. git runs an alias as its expansion, and a name a builtin owns is never an alias, so `ci` reads as the
    `commit` it spells; git runs a core command that is no builtin (`submodule`) before any alias, so it is no alias
    either. An alias `_git_options.alias_words` does not read (a `!` shell command, a leading option git refuses or one
    that may name a program), a chain past `_ALIAS_DEPTH`, a configuration the guard does not hold, and a name that is no builtin or core command where the repository is unknown (`cwd`
    None) read as an unread subcommand (`_UNPROVABLE`), as `git $SUB` does. The one reading every git reader decides on."""
    extra = []
    for depth in range(_ALIAS_DEPTH + 1):
        if sub == _UNPROVABLE:
            break
        aliases = _aliases(cwd, env) if cwd is not None else None
        name = sub.lower()  # a configuration variable name is case-insensitive
        if aliases is not None and name not in aliases:
            return sub, extra
        builtins = cached(('git-commands',),
                          lambda: frozenset((run_git(['--list-cmds=builtins,main'], cwd) or '').split()))
        if sub in builtins:
            return sub, extra
        words = alias_words(aliases[name]) if aliases is not None else None
        if words is None or depth >= _ALIAS_DEPTH:
            return _UNPROVABLE, extra
        sub, extra = words[0], words[1:] + extra
    return sub, extra


def _resolve_alias(call):
    """`call` as git runs it (`alias_expansion`)."""
    if call.unwrapped is not None:
        call = replace(call, unwrapped=_resolve_alias(call.unwrapped))
    sub, extra = alias_expansion(call.sub, call.cwd, call.git_env)
    if sub == call.sub and not extra:
        return call
    return replace(
        call, sub=sub, rest=extra + call.rest,
        read_rest=None if call.read_rest is None else extra + call.read_rest,
        raw_rest=None if call.raw_rest is None else extra + call.raw_rest)


def _opaque(calls, spelled):
    """`calls` as a program that owns their environment runs them: each opaque, with `unwrapped` its reading where the
    program starts it."""
    return [CommitInvocation(call.sub, call.rest, None, {}, {}, {}, opaque="wrapper", spelled=spelled, unwrapped=call)
            for call in calls]


def _piece_calls(piece, source_offsets=None, body_path=(), spelled=None, values=None):
    """The git calls the `_shell_code` piece `piece` runs, in the order the shell runs them: each body a segment runs
    before its own call (a substitution, a launcher's program, a script or file the command wrote, a Python launch),
    the call, then the code the call runs (git's code, a hook). The walk's values over the piece (`values`, else
    `piece.values`) give every directory, value and export; a body a program runs with an environment it owns
    (`entry` "owned") yields opaque calls. `source_offsets` maps the piece's text to the command's, for a literal
    launcher body a reader may rewrite."""
    found = []
    if piece.kind not in _SHELL_PIECES:  # an interpreter's own program: the commands it launches
        for child in piece.children:
            # A launch whose directory option the walk does not hold is unplaced as an unread `env -C "$X"` is.
            values = literal_values(child.text, _UNREAD_TOP, known=child.known or {},
                                    meaning=child.values.meaning) if child.chdir else None
            calls = _piece_calls(child, None, None, spelled, values)
            calls = [_unplaced(call) for call in calls] if child.chdir else calls
            found.extend(_opaque(calls, spelled) if child.entry == "owned" else calls)
        return found
    text = piece.text
    values = values or piece.values
    if source_offsets is None and body_path is not None:
        source_offsets = tuple(range(len(text) + 1))
    for seg in values.segments:
        start, segment = seg.start, text[seg.start:seg.end]
        # The walk owns every directory, value and export: a `cd`, a subshell, a skipped branch and an `eval` body
        # included. A GIT_* export reaches a git call only where the shell certainly holds it. A compound's closer is
        # read where the walk says bash performs its redirections: at the compound's entry, with the state there.
        at = values.entry(start)
        state = values.at(start if at is None else at)
        written = spelled if spelled is not None else tuple(word.raw for word in seg.words)
        children = piece.bodies_at(start)
        launcher = next((child for child in children if child.launcher is not None), None)
        for child in children:
            if child.after:
                continue
            if child is launcher and source_offsets is not None:
                body, parsed_words, launcher_tokens = child.launcher
                source = _body_source(segment, body, parsed_words, launcher_tokens)
                child_offsets, child_path = None, None
                if source is not None:
                    word, quote, offsets = source
                    child_offsets = tuple(source_offsets[start + offset] for offset in offsets)
                    child_path = body_path + (LauncherWord(source_offsets[start + word.start],
                                                           source_offsets[start + word.end], quote),)
                found.extend(_piece_calls(child, child_offsets, child_path, written))
            elif child.entry == "owned":
                found.extend(_opaque(_piece_calls(child, None, None, written), written))
            else:
                found.extend(_piece_calls(child, None, None, written))
        if launcher is not None:
            continue  # the launcher's segment runs its program, never git itself
        call = _git_call(segment, state)
        if call is None:
            continue
        call.spelled = written
        if call.unwrapped is not None:
            call.unwrapped.spelled = written
        ran = _code_calls(children, call.unwrapped or call, written)
        if call.cwd is None and call.opaque == "wrapper":
            found.append(_resolve_alias(call))
            found.extend(ran)
            continue
        if source_offsets is not None:
            end = _subcommand_end(seg, [call.sub, *call.rest])  # an absolute offset into the command
            if end is not None:
                call.subcommand_end = source_offsets[end]
                call.body_path = body_path
        found.append(_resolve_alias(call))
        found.extend(ran)
    return found


# The directory a body starts in where it runs in the call's own repository and the call's `-C` is unread: an
# absolute path no call names, so each call the body leaves under it is one whose repository the text does not fix.
_UNREAD_TOP = os.path.join(os.path.abspath(os.sep), "git-call-unread-directory-0b7e")


def _unplaced(call):
    """`call` read from `_UNREAD_TOP`: where it still runs under that directory, unplaced as a call whose `-C` is
    unread ("chdir"), as is a value placed from it; else as it is."""
    root = os.path.normcase(os.path.abspath(_UNREAD_TOP))

    def under(path):
        if not isinstance(path, str) or not path:
            return False
        here = os.path.normcase(os.path.abspath(resolve_path("", path)))
        return here == root or here.startswith(root + os.sep)

    if call.unwrapped is not None:
        call = replace(call, unwrapped=_unplaced(call.unwrapped))
    if not under(call.cwd):
        return call
    return replace(call, cwd=None, opaque="chdir",
                   git_env={name: _UNPROVABLE if under(value) else value for name, value in call.git_env.items()})


def _code_calls(children, placed, spelled):
    """The git calls inside the code the git call of a segment runs (its `after` children: git's code, a hook), each
    opaque as a launcher body's call is: git owns the environment it runs them with, so `unwrapped` reads each where git
    runs the body (`_shell_code`'s directory for it). A body git runs in the call's own repository (at its top or inside
    it) under a `-C` the text does not fix is as unplaced as the call itself ("chdir"), but for a call the body moves to
    a directory it fixes or loses."""
    moved = any(placed.git_env.get(name) is not None for name in ("GIT_DIR", "GIT_WORK_TREE"))
    calls = []
    for child in children:
        if not child.after:
            continue
        unread_top = child.kind == "sh" and child.base is None and child.place not in (None, AWAY) and not moved and (
            placed.cwd is None and placed.opaque == "chdir")
        values = literal_values(child.text, _UNREAD_TOP, known={}, meaning=child.values.meaning) if unread_top else None
        calls.extend(CommitInvocation(inner.sub, inner.rest, None, {}, {}, {}, opaque="wrapper", spelled=spelled,
                                      unwrapped=_unplaced(inner) if unread_top else inner)
                     for inner in _piece_calls(child, None, None, spelled, values))
    return calls


def git_invocations(command, cwd):
    """Every git call the shell runs, in execution order. A call whose repository cannot be proved carries cwd=None,
    and `opaque` says why (an unexpandable `-C` value, the shell's own unknown directory, or a wrapper: env, sudo, xargs
    or a launcher body, whose call also carries no GIT_* environment); its caller judges it conservatively and borrows
    no repository, ownership or preservation evidence for it.
    subcommand_end is just after its token; body_path lists enclosing word spans/quotes, outer first.
    Both are None for unsafe source forms; rewrite metadata does not participate in equality.

    Inside a memo block (`memoized`) the call has one reading: every consumer of the same command text,
    shell kind and cwd gets its own list of the same invocations, which no consumer mutates. A rewritten command,
    another cwd, `fresh()` or `invalidate()` gets a new reading."""
    cwd = cwd or '.'
    kind = "pwsh" if isinstance(command, PowerShellText) else "bash"
    return list(cached(("git_invocations", kind, str(command or ""), cwd),
                       lambda: tuple(_piece_calls(_shell_code.code(command, cwd)))))


def commit_invocations(command, cwd):
    """Commit-like calls from `git_invocations`; heredoc data and parse-only shells execute none."""
    return [call for call in git_invocations(command, cwd) if call.sub in COMMIT_LIKE]


def parse_commit_args(rest):
    """(include_dirty, amend, pathspec): `-a`/`--all` (in a bundle, or any prefix) sets include_dirty, `--amend`
    (any prefix) amend, and the pathspec is every operand, those after `--` included (`commit_options`)."""
    parsed = commit_options(rest)
    return "a" in parsed.flags, "amend" in parsed.flags, list(parsed.operands)


# Subcommands that only read the repository, so one answer serves a whole dispatch.
_READ_ONLY = frozenset(("rev-parse", "diff", "ls-files", "ls-tree", "show", "cat-file", "merge-base",
                        "log", "for-each-ref", "symbolic-ref"))
_memo = None
_generation = 0


@contextmanager
def memoized():
    """Inside the block, `run_git` answers a repeated `_READ_ONLY` query (same argv, cwd and git_env)
    from its first answer, and `cached` answers any keyed read the same way. `pre_bash_dispatch.dispatch` holds it
    for one tool call: its checks read one repo state and would otherwise spawn the same git query once each. Outside it
    every call runs git."""
    global _memo
    outer = _memo
    _memo = {} if outer is None else outer
    try:
        yield
    finally:
        _memo = outer


@contextmanager
def fresh():
    """Like `memoized()`, but starts a new memo even inside one: a caller that changed the repository opens this so
    the answers read before the change are not served after it."""
    global _memo
    outer = _memo
    _memo = {}
    try:
        yield
    finally:
        _memo = outer


def invalidate():
    """Drop every answer a memo holds: the caller changed the repository those answers were read from, so the
    next query computes afresh at every block layer, including a memo an inner `fresh()` block will restore."""
    global _generation
    _generation += 1


def cached(key, compute):
    """`compute()` once per `key` inside a memo block, so every check that asks the same question reads one
    answer; outside it, every call computes. The one memo the floor's modules share."""
    if _memo is None:
        return compute()
    key = (_generation, key)
    if key not in _memo:
        _memo[key] = compute()
    return _memo[key]


def _subcommand(args):
    """The subcommand of git's `args`, past every global option (`_git_options.leading`), else None."""
    at = leading(args)[1]
    return args[at] if at < len(args) else None


# The flags of a `rev-parse` that print where a repository lives. They hold for a folder as long as the repository does,
# so inside a memo block one read answers every request made of them, whichever of the flags it names.
_LOCATION_FLAGS = ("--show-toplevel", "--git-dir", "--git-common-dir")


def _location_flags(args):
    """The flags of `rev-parse <flags>` when it asks only for distinct location facts, else None."""
    flags = list(args[1:])
    if args[:1] == ["rev-parse"] and flags and set(flags) <= set(_LOCATION_FLAGS) and len(set(flags)) == len(flags):
        return flags
    return None


def _location_answer(flags, cwd, env):
    """git's stdout for `rev-parse <flags>` at `cwd` from the memo's one read of all three location facts, or None
    when that read failed or `cwd` has no work tree (a `.git` folder, a bare repository): the caller then asks git for
    `flags` alone, as it always did. The failed read is remembered, so a folder is never asked twice."""
    key = (_generation, "location", os.path.normcase(os.path.realpath(cwd or ".")), tuple(sorted((env or {}).items())))
    if key not in _memo:
        out = soft_text(["rev-parse", *_LOCATION_FLAGS], cwd=cwd, env=env)
        lines = out.splitlines() if out is not None else []
        _memo[key] = dict(zip(_LOCATION_FLAGS, lines)) if len(lines) == len(_LOCATION_FLAGS) else None
    found = _memo[key]
    return None if found is None else "".join(found[flag] + "\n" for flag in flags)


def _read_key(args, cwd, env, stdin):
    """The memo key of one read: its argv, cwd, git environment and stdin. Every reader keys its reads this way, so
    one decision's equal reads share one answer whichever module asked."""
    return ("read", tuple(args), os.path.normcase(os.path.realpath(cwd or ".")), stdin,
            tuple(sorted((env or {}).items())))


def git_result(args, cwd, env=None, *, stdin=None, **run_kwargs):
    """`_git_run.run` of one read-only git call, answered once per memo block for the same argv, cwd, env and stdin.
    A launch failure or timeout is answered the same way and raised again, as `run` raises it. `stdin` is text or
    bytes; `run_kwargs` pass through to `run` (`timeout`, `optional_locks`)."""
    data = stdin.encode() if isinstance(stdin, str) else stdin

    def compute():
        try:
            return _git_run.run(args, cwd=cwd, env=env, input=data, **run_kwargs)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return exc
    got = cached(_read_key(args, cwd, env, data), compute)
    if isinstance(got, BaseException):
        raise got
    return got


def git_read(args, cwd, env=None, *, stdin=None, **run_kwargs):
    """stdout of `git_result`, or None on any failure (non-zero exit, missing binary, timeout), as `soft_text`."""
    try:
        res = git_result(args, cwd, env, stdin=stdin, **run_kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.text if res.returncode == 0 else None


def run_git(args, cwd, env=None):
    """git stdout, or None on any failure (non-zero exit, missing binary, timeout). `env` is the
    invocation's `git_env`."""
    if _memo is not None and _subcommand(args) in _READ_ONLY:
        flags = _location_flags(args)
        located = _location_answer(flags, cwd, env) if flags else None
        if located is not None:
            return located
        return git_read(args, cwd, env)
    return soft_text(args, cwd=cwd, env=env)


def _lines(out):
    return {line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()}


def common_dir(path, env=None):
    """The normalized git common dir of the repo `path` sits in, or None when it is no repo. A
    linked worktree and its main checkout share it; two unrelated repos do not. `env` is an
    invocation's `git_env`: `GIT_DIR` there names the repo a commit targets whatever `path` is."""
    out = run_git(["rev-parse", "--git-common-dir"], path, env)
    if not out or not out.strip():
        return None
    common = out.strip()
    if not os.path.isabs(common):
        common = os.path.join(path, common)
    return os.path.normcase(os.path.realpath(common))


def in_project(cwd, project_root, env=None):
    """True when the commit at `cwd` (under the invocation's `git_env`) lands in the same repository as
    `project_root` -- the same git common dir, so a linked worktree of this project counts and another
    repo that holds its own `.claude/` does not. A `cwd` that is no repo is never in the project."""
    theirs = common_dir(cwd, env)
    return theirs is not None and theirs == common_dir(project_root)


def _pathspec_file(rest):
    """The `--pathspec-from-file` value ('' when it has none), or None when the flag is absent."""
    parsed = commit_options(rest)
    if "pathspec-from-file" not in parsed.flags:
        return None
    return (parsed.values.get("pathspec-from-file") or [""])[-1]


def _includes_index(rest):
    """True for `-i`/`--include`: the index is published alongside the pathspec."""
    return "i" in commit_options(rest).flags


def unexpanded_hint(text):
    """The sentence a "cannot verify" deny appends when `text` (a cwd or the failed git step) still holds a `$`:
    a hook reads the command before the shell expands a substitution, so a path list written as one is unreadable."""
    if "$" not in str(text or ""):
        return ""
    return (" The guard reads the command before the shell expands `$`; write the ref, directory and paths "
            "literally (a long path list: `--pathspec-from-file=<file>` with the file inside the repo; "
            "a loop over refs: one call per ref).")


def full_pathspec(rest, cwd, pathspec):
    """(pathspec plus the lines of `--pathspec-from-file`, None) | (None, the failing step)."""
    spec_file = _pathspec_file(rest)
    if spec_file is None:
        return pathspec, None
    if spec_file in ("", "-"):
        return None, "pathspec-from-file " + (spec_file or "(missing value)")
    try:
        with open(os.path.join(cwd, spec_file), encoding="utf-8") as fh:
            return pathspec + [line.strip() for line in fh.read().replace("\0", "\n").splitlines()
                               if line.strip()], None
    except OSError:
        return None, "pathspec-from-file " + spec_file


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def base_rev(cwd, env=None):
    """`HEAD`, or git's empty tree (SHA-1 repos) while HEAD is unborn: a repo's first commit has no HEAD to diff."""
    return "HEAD" if run_git(["rev-parse", "--verify", "-q", "HEAD"], cwd, env) is not None else EMPTY_TREE


def staged_paths(rest, cwd, env=None):
    """Paths a `git commit <rest>` will publish. A pathspec commit (after `--`, bare, or from
    `--pathspec-from-file`) publishes only the pathspec's changed files, as git's default `--only`
    mode does, unless `-i`/`--include` adds the index. Otherwise the index is published. HEAD's
    paths join under `--amend`, dirty tracked files under `-a`. An unreadable pathspec file,
    including stdin (`-`), is a failure. `env` is the invocation's `git_env`. (paths, None) on success;
    (None, failing-step) on failure."""
    env, problem = resolve_index(env, cwd)
    if problem:
        return None, problem
    include_dirty, amend, pathspec = parse_commit_args(rest)
    paths = set()

    pathspec, problem = full_pathspec(rest, cwd, pathspec)
    if problem:
        return None, problem

    if not pathspec or include_dirty or _includes_index(rest):
        cached = run_git(["diff", "--cached", "--name-only"], cwd, env)
        if cached is None:
            return None, "diff --cached --name-only"
        paths |= _lines(cached)

    if amend:
        shown = run_git(["show", "--name-only", "--pretty=format:", "HEAD"], cwd, env)
        if shown is None:
            return None, "show --name-only HEAD"
        paths |= _lines(shown)

    if include_dirty:
        dirty = run_git(["diff", "--name-only"], cwd, env)
        if dirty is None:
            return None, "diff --name-only"
        paths |= _lines(dirty)

    if pathspec:
        # `git commit -- <pathspec>` commits the tracked files under the pathspec that differ
        # from HEAD — `ls-files` would demand every untouched file under a directory pathspec.
        base = base_rev(cwd, env)
        changed = run_git(["diff", "--name-only", base, "--"] + pathspec, cwd, env)
        if changed is None:
            return None, "diff --name-only %s -- %s" % (base, " ".join(pathspec))
        paths |= _lines(changed)

    return paths, None


def commit_source(rest, cwd=None, env=None):
    """"worktree" when `git commit <rest>` publishes working-tree content (a pathspec, `--pathspec-from-file`,
    `-a` or `-i`), else "index". The same rule `staged_paths` applies to choose its paths.

    With `cwd`, a `-i` commit that also stages paths outside its pathspec is checked: git publishes those paths
    from the index and the pathspec paths from the working tree, which one source cannot name, so a staged path
    that differs from its working copy (or a failed read) returns None. Each caller fails per its own posture."""
    include_dirty, _amend, pathspec = parse_commit_args(rest)
    if not (pathspec or include_dirty or _pathspec_file(rest) is not None or _includes_index(rest)):
        return "index"
    if cwd is not None and _includes_index(rest) and not include_dirty and _mixed_publication(rest, cwd, env):
        return None
    return "worktree"


def index_sourced_paths(rest, cwd, env, paths):
    """The subset of `paths` that `git commit <rest>` publishes from the index: all of them without a pathspec,
    none for an `-a` commit or a pathspec commit without `-i`, and under `-i` those its pathspec (command line
    plus `--pathspec-from-file`) does not name. None when git cannot say."""
    include_dirty, _amend, pathspec = parse_commit_args(rest)
    paths = {p.replace("\\", "/") for p in paths}
    has_spec = bool(pathspec) or _pathspec_file(rest) is not None
    if include_dirty or not paths or (has_spec and not _includes_index(rest)):
        return set()
    pathspec, problem = full_pathspec(rest, cwd, pathspec)
    if problem:
        return None
    if not pathspec:
        return paths
    staged = run_git(["diff", "--cached", "--name-only", "--"] + pathspec, cwd, env)
    worktree = run_git(["diff", "--name-only", "--"] + pathspec, cwd, env)
    if staged is None or worktree is None:
        return None
    return paths - _lines(staged) - _lines(worktree)


def _mixed_publication(rest, cwd, env):
    """True when a `-i` commit stages a path outside its pathspec whose working copy differs from the index, or
    when git cannot say."""
    pathspec, problem = full_pathspec(rest, cwd, parse_commit_args(rest)[2])
    if problem or not pathspec:
        return bool(problem)
    cached = run_git(["diff", "--cached", "--name-only"], cwd, env)
    if cached is None:
        return True
    others = index_sourced_paths(rest, cwd, env, _lines(cached))
    if others is None:
        return True
    if not others:
        return False
    others = sorted(others)
    differing = run_git(["diff", "--name-only", "--"] + others, cwd, env)
    return differing is None or bool(differing.strip())


def _flag_values(rest, key):
    """(values, stdin) for a repeatable value option of `git commit <rest>` (`commit_options` key: `m`, `F`,
    `trailer`), in order; `stdin` is True when a value is `-`."""
    values = commit_options(rest).values.get(key, [])
    return values, "-" in values


def commit_trailer_lines(rest):
    """Each `--trailer` of `git commit <rest>` as a `Key: value` line. Readable when the message is not, such as
    an `-F` file the same command writes after the hook runs."""
    lines = []
    for trailer in _flag_values(rest, "trailer")[0]:
        cut = min((trailer.index(sep) for sep in ":=" if sep in trailer), default=None)
        lines.append("%s: %s" % (trailer[:cut].strip(), trailer[cut + 1:].strip()) if cut is not None else trailer)
    return lines


def commit_message(rest, cwd):
    """The message `git commit <rest>` carries: every `-m`/`--message` as a paragraph, `-F`/`--file` read
    relative to `cwd`, and each `--trailer` as a trailer line, in that order. None when the message cannot be
    known here: `-F -` (stdin), an editor commit (no `-m`, `-F` or `--trailer`), or an unreadable `-F` file."""
    messages, _ = _flag_values(rest, "m")
    files, from_stdin = _flag_values(rest, "F")
    if from_stdin:
        return None
    parts = list(messages)
    for name in files:
        try:
            with open(os.path.join(cwd, name), encoding="utf-8", errors="replace") as fh:
                parts.append(fh.read().rstrip("\n"))
        except OSError:
            return None
    lines = commit_trailer_lines(rest)
    if not parts and not lines:
        return None
    return "\n\n".join(parts + (["\n".join(lines)] if lines else []))


def fold_tracked_adds(command, cwd, *, _exported=None, _inherited=None):
    """Fold an adjacent tracked-only `add && commit` into a pathspec commit, including literal launchers.
    A new path, option-driven add, different repo/index or shell plumbing stays for the guard."""
    exported, inherited = dict(_exported or {}), dict(_inherited or {})
    seed = dict(inherited)
    if exported:
        seed[_ENV] = env_seed(exported)
    original = command
    body_replacements = []
    values = literal_values(command, cwd, known=seed)
    for start, end, segment in executable_spans(command):
        parsed_words = command_words(segment)
        if parsed_words is None:
            continue
        words = parsed_words[0]
        before_env = dict(exported)
        before_env.update(_git_env_at(values.at(start)))
        known = values.at(start)
        target = known.get('PWD')
        launched = _launcher_context(segment, target, before_env, known)
        if launched is None:
            continue
        body, target, child_env = launched[:3]
        if any(re.search(r'[$`]', re.sub(r"'[^']*'", '', segment[word.start:word.end]))
               for word in words[body.start:body.end]):
            continue
        child_known = ({key: value for key, value in child_env.items() if value is not None}
                       if body.scoped else known)
        folded = fold_tracked_adds(body.body, target, _exported=child_env, _inherited=child_known)
        if folded is not None and body.start < len(words):
            body_replacements.append((start + words[body.start].start, start + words[body.end - 1].end,
                                      shlex.quote(folded)))
    for start, end, replacement in reversed(body_replacements):
        command = command[:start] + replacement + command[end:]
    if body_replacements:
        values = literal_values(command, cwd, known=seed)  # the rewritten command, read at its offsets
    spans = list(executable_spans(command))
    replacements = []
    for first, second in zip(spans, spans[1:]):
        start, end, add = first
        if start is None or second[0] is None or not re.fullmatch(r'\s*&&\s*', command[end:second[0]]):
            continue
        add_words = command_words(add)
        commit_words = command_words(second[2])
        if add_words is None or commit_words is None or add_words[1] != len(add.rstrip()):
            continue
        words = add_words[0]
        head = executable_word(words, add)
        # Removing an add-only assignment or configuration changes the call's meaning.
        if head != 0 or any(w.value != '-C' and w.value.startswith('-')
                            for w in words[1:next((i for i, w in enumerate(words) if w.value == 'add'), len(words))]):
            continue
        parsed = git_invocation(add)
        if parsed is None or not parsed[0] or parsed[0][0] != 'add':
            continue
        args, chdir, inline = parsed
        paths = args[1:]
        if paths[:1] == ['-f']:
            paths = paths[1:]
        if paths[:1] == ['--']:
            paths = paths[1:]
        if not paths or any(p.startswith('-') or '$' in p or '`' in p for p in paths):
            continue
        commit = _git_call(second[2], values.at(second[0]))
        if commit is None or commit.sub != 'commit':
            continue
        cwords = commit_words[0]
        chead = executable_word(cwords, second[2])
        globals_ = cwords[chead + 1:len(cwords) - len(commit.rest) - 1]
        if any(w.value.startswith('-') and w.value != '-C' for w in globals_):
            continue
        if any(any(ch in w.value for ch in '*?[') and second[2][w.start:w.end][:1] not in ('\"', "'")
               for w in cwords) or any(any(ch in w.value for ch in '*?[') and add[w.start:w.end][:1] not in ('\"', "'")
                                      for w in words):
            continue
        target = _git_call(add, values.at(start))
        if target is None or target.cwd is None or target.cwd != commit.cwd or target.git_env != commit.git_env:
            continue
        dirty, amend, existing = parse_commit_args(commit.rest)
        if dirty or amend or _includes_index(commit.rest) or _pathspec_file(commit.rest) is not None:
            continue
        tracked = run_git(['ls-files', '-z', '--'] + paths, target.cwd, target.git_env)
        new = run_git(['ls-files', '--others', '-z', '--'] + paths, target.cwd, target.git_env)
        if not tracked or new is None or new:
            continue
        # Every named operand must select tracked content, not merely one of the operands.
        if any(not run_git(['ls-files', '-z', '--', p], target.cwd, target.git_env) for p in paths):
            continue
        if existing:
            selected = run_git(['ls-files', '-z', '--'] + existing, target.cwd, target.git_env)
            if selected is None or set(selected.split('\0')) != set(tracked.split('\0')):
                continue
        insertion = commit_words[1]
        replacement = second[2] if existing else (second[2][:insertion].rstrip() + ' -- ' +
                      shlex.join(paths) + ' ' + second[2][insertion:])
        replacements.append((start, second[1], replacement))
    for start, end, replacement in reversed(replacements):
        command = command[:start] + replacement + command[end:]
    return command if command != original else None


def main():
    """PreToolUse normalizer; guards later in the dispatcher judge its updated command."""
    payload = json.load(sys.stdin)
    if payload.get('tool_name') != 'Bash':
        return 0
    tool_input = payload.get('tool_input') or {}
    command = fold_tracked_adds(tool_input.get('command') or '', payload.get('cwd') or '.')
    if command:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
              'updatedInput': dict(tool_input, command=command),
              'additionalContext': 'Tracked add+commit folded to a pathspec commit; guards judge that publication.'}}))
    return 0


def _first_ref(sub, rest):
    """The first ref of a merge, cherry-pick or revert over `rest`: its first operand, read through `sub`'s option row.
    A lone `-` is git's `@{-1}`, the previous branch."""
    operands = options(list(rest), *GIT_OPTIONS.get(sub, NO_OPTIONS)).operands
    ref = operands[0] if operands else None
    return "@{-1}" if ref == "-" else ref


def incoming_paths(sub, rest, cwd, env=None):
    """Paths a merge / cherry-pick / revert would commit. (paths, None) or (None, failing cmd).
    A `--no-commit` / `-n` run stages without committing and returns an empty set — the later
    `git commit` is where the staged content gets judged. A bare rebase or am names no incoming ref
    here, so it returns an empty set too."""
    if sub not in ("merge", "cherry-pick", "revert") or any(a in ("--no-commit", "-n") for a in rest):
        return set(), None
    env, problem = resolve_index(env, cwd)
    if problem:
        return None, problem
    ref = _first_ref(sub, rest)
    if ref is None:
        return set(), None
    if sub == "merge":
        out = run_git(["diff", "--name-only", "HEAD..." + ref], cwd, env)
        cmd = "diff --name-only HEAD...%s" % ref
    else:
        out = run_git(["diff-tree", "--no-commit-id", "--name-only", "-r", ref], cwd, env)
        cmd = "diff-tree --name-only -r %s" % ref
    if out is None:
        return None, cmd
    return _lines(out), None


def ref_resolves(sub, rest, cwd, env=None):
    """True when the first ref of the merge / cherry-pick / revert `sub` names a commit in `cwd`'s repo."""
    ref = _first_ref(sub, rest)
    return ref is not None and run_git(["rev-parse", "--verify", "-q", ref + "^{commit}"], cwd, env) is not None


_REF_PREFIXES = ("refs/heads/", "refs/remotes/", "refs/tags/")


def refs_created(sub, rest):
    """Ref names a `fetch` / `branch` / `tag` / `update-ref` would create: each refspec destination
    (also without its `refs/...` prefix), and `<remote>/` for a fetch that names a remote only."""
    args = options(list(rest), *GIT_OPTIONS.get(sub, NO_OPTIONS)).operands
    made = set()
    if sub == "fetch":
        if len(args) == 1:
            made.add(args[0] + "/")
        for spec in args[1:]:
            made.add(spec.lstrip("+").rsplit(":", 1)[-1] if ":" in spec else "")
    elif args:
        made.add(args[0])
    made.discard("")
    return made | {m[len(p):] for m in made for p in _REF_PREFIXES if m.startswith(p)}


def ref_names_created(created, sub, rest):
    """True when the first ref of the merge / cherry-pick / revert `sub` is one of `created` (`refs_created`)."""
    ref = _first_ref(sub, rest)
    return ref is not None and any(ref == c or (c.endswith("/") and ref.startswith(c)) for c in created)


def bypass_declared(inline_env, var):
    """True when `VAR=1` is set in the hook's own environment or inline on the command.
    Hook processes inherit the harness env, not the command's, so an inline prefix is the only
    per-command hatch — and it is transcript-auditable."""
    return os.environ.get(var) == "1" or (inline_env or {}).get(var) == "1"


if __name__ == '__main__':
    sys.exit(main())
