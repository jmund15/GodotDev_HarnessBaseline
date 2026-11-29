"""
The command walk: the literal values a shell certainly holds at each point of a command, read before it runs.

    literal_values(command, cwd, inherit_environment, known) -> LiteralValues
        .at(offset)       -> {name: literal} the shell holds when it reaches the segment at `offset` (PWD included)
        .certain(offset)  -> (a success outcome is reachable, a failure outcome is): what a command there can do
    expand_literal(token, assignments) -> str | None  `$NAME` and `${NAME}` read from a state, None when one stays
    resolve_cd(cwd, moved)             -> the directory after a `cd`, Git Bash's `/c/...` and `/tmp` forms read
    _git_env_at(state)                 -> the GIT_* variables the shell certainly exports at `state`

The loss floor (`dangerous_shell_guard`, `_delete_rule`), the own-worktree proof (`_own_worktree`) and the commit seam
(`_git_commit`) read shell state before execution through this module; `_own_worktree` still reads `errexit` and the
program word itself. Git-call parsing stays in
`_git_commit.py`; the grammar stays in `_shell_lex.py`.
"""
import bisect
import os
import re
import sys
from dataclasses import dataclass, field, replace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from _shell_lex import (lex, parse, Simple, Group, If, Loop, Case, Function, _RESERVED, simples, nodes, walk)
except Exception:  # `_git_commit` reports the cause (LEXER_ERROR); a guard that needs the parser denies on its failure
    lex = parse = simples = nodes = walk = None
    Simple = Group = If = Loop = Case = Function = None
    _RESERVED = frozenset()

_MSYS_DRIVE = re.compile(r"^/([A-Za-z])(/|$)")
_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_EXPANSION = re.compile(r"\$\{(" + _NAME + r")\}|\$(" + _NAME + r")")


def resolve_cd(cwd, moved):
    """`cwd` after a `cd <moved>`, understanding Git Bash's `/c/...` drive form.

    The Bash tool runs Git Bash, so an operand is routinely MSYS-absolute. `os.path.join` on
    Windows treats a leading `/` as root-relative to the CURRENT drive and produces
    `C:\\repo\\c\\Users\\...`, a path that does not exist. `/tmp` maps to the system temp directory,
    as Git Bash mounts it."""
    moved = os.path.expanduser(moved)
    posix = moved.replace("\\", "/")
    m = _MSYS_DRIVE.match(posix)
    if m:
        moved = "%s:\\%s" % (m.group(1).upper(), posix[3:].replace("/", os.sep))
    elif (posix == "/tmp" or posix.startswith("/tmp/")) and os.name == "nt":
        import tempfile
        moved = os.path.join(tempfile.gettempdir(), posix[5:])
    return moved if os.path.isabs(moved) else os.path.join(cwd, moved)


def _body_inert(text, functions):
    """True when every command the substitution body `text` runs is one the walk models as leaving a path in place.
    A body that does not parse may run anything, so it counts as a remover; so does a head in `functions`, the names
    the call defines, which runs that function's body, never the command it spells."""
    parsed = parse(text) if parse is not None else None
    if parsed is None or parsed.tree is None or not _substitutions_inert(parsed.segments, functions):
        return False
    for simple in simples(parsed.tree):
        effect = classify(simple, {}, functions, text)
        if effect.removes or effect.eval_body is not None:  # a body's own `eval` is read as a remover
            return False
    return True


def _defined_names(command):
    """Every function name `command` defines, in itself or any body it runs (`walk`: a substitution, a literal
    `eval`, `bash -c`)."""
    names = set()
    for kind, text, _segments, _depth in walk(command) if walk is not None else ():
        tree = parse(text).tree if kind == "sh" else None
        names |= {node.name for node in nodes(tree) if isinstance(node, Function)} if tree is not None else set()
    return names


def _holds_current_body(command):
    """True when `command`, or a body it runs, holds a current-shell substitution (`${ cmd; }`, `${| cmd; }`). Its
    body runs in the parent shell: a `cd` moves it, a remover or a function it defines acts on the rest of the call."""
    if walk is None:
        return True  # no lexer: the call cannot be read, so it reads as unread
    return any(sub.current for _kind, _text, segments, _depth in walk(command)
               for segment in segments for sub in segment.substitutions)


def _substitutions_inert(segments, functions):
    """True when every substitution body the lexer read in `segments`, whatever node holds it (a `for` word list, a
    `case` subject, `(( ))`, `[[ ]]`, an array, a redirect target, a closer), leaves every path in place: an inert body
    runs no remover; any other body, an unparseable one included, may have removed a directory a `cd` names."""
    return all(_body_inert(sub.body, functions) for segment in segments for sub in segment.substitutions)


def _sets_name(command, name):
    """True when a word of `command`, or of any body it runs, may set `name` (PATH, CDPATH): `NAME=`, `NAME+=`,
    `${NAME:=v}`, or a bare `NAME` operand (`export`, `read`, `declare`). Prose in a quoted word or a heredoc body is
    no such word."""
    if name not in command or walk is None:
        return False
    write = re.compile(r"%s\+?=|.*\$\{%s:?[=]" % (name, name))
    return any(word.value == name or write.match(word.raw)
               for _kind, _text, segments, _depth in walk(command) for segment in segments for word in segment.words)


# The state's export map: `(may, certain)`. `may` is the set of names any path exports as set; `certain` maps each
# name every path agrees on to True (exported) or False (unset). A name in `may` but not `certain` is not provable.
_EXPORTS = "\0exports"
# A GIT_* value the call exports on only some paths, or whose value it does not hold: the guard cannot read the
# index or repository this commit publishes, so it refuses it rather than read the default one.
_UNPROVABLE = "$unprovable"


def _mark_export(state, name, status):
    """Record in `state` that the shell exports `name` (`status` True) or no longer does (False)."""
    may, certain = state.get(_EXPORTS, (frozenset(), {}))
    certain = dict(certain)
    certain[name] = status
    state[_EXPORTS] = ((may | {name}) if status else (may - {name}), certain)


def _export_pair(env):
    """The export map a child shell inherits from the environment `env` ({name: value | None})."""
    certain = {name: value is not None for name, value in env.items()}
    return frozenset(name for name, status in certain.items() if status), certain


def _git_env_at(state):
    """The GIT_* variables the shell certainly has exported at `state`: {name: literal value | None | _UNPROVABLE}."""
    may, certain = state.get(_EXPORTS, (frozenset(), {}))
    env = {}
    for name in may:
        if certain.get(name) and name in state:
            env[name] = state[name]
        else:
            env[name] = _UNPROVABLE  # exported on some paths only, or its value is not one the shell holds
    for name, status in certain.items():
        if status is False:
            env[name] = None
    return env


_GIT_SELECTION = frozenset(("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"))


def _unknown(state):
    """The values after a point the walk cannot read: none is certain, and the names any path may have exported stay
    unprovable, so `_git_env_at` reads a later git call's GIT_* environment as unprovable, never as empty. The names
    that select a repository and index are always among them: a sourced file's own export is the same unknown, and
    an absent GIT_INDEX_FILE reads as the default index, which judges content the commit never had."""
    may, _certain = state.get(_EXPORTS, (frozenset(), {}))
    return {_EXPORTS: (may | _GIT_SELECTION, {})}


def _join(a, b):
    """What the shell certainly holds after one of two paths: None is a path no run takes."""
    if a is None:
        return b
    if b is None:
        return a
    out = {name: value for name, value in a.items() if name != _EXPORTS and name in b and b[name] == value}
    a_may, a_certain = a.get(_EXPORTS, (frozenset(), {}))
    b_may, b_certain = b.get(_EXPORTS, (frozenset(), {}))
    if _EXPORTS in a or _EXPORTS in b:
        out[_EXPORTS] = (a_may | b_may, {name: status for name, status in a_certain.items()
                                        if name in b_certain and b_certain[name] == status})
    return out


def _head(words):
    """Index of the program a simple command's words run in this shell: past reserved words, `time [-p]`,
    `NAME=value` and `builtin`/`command`. A reserved word counts only unquoted, as the parser reads one; `builtin`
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
    while at < len(words) and re.match(_NAME + r"=", words[at].raw):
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
    code the walk does not read, so both outcomes leave every value unknown (every unread effect also `removes`).
    `sticky`: it installs code that runs around later commands. `outcome`: `both`, `ok`, `fail` or `none` (it ends the
    shell). `mentions`: the names its text mentions bare, which leave the state and are remembered for the prior rule.
    `assign`: the one literal it assigns, `(name, value)`. `exports`: names it exports (True) or un-exports (False), in
    order; `exports_unknown`: an operand of it the walk cannot read. `move`: `(builtin, operand words)` of a `cd`.
    `eval_body`: the literal text of an `eval`, which the walk reads inline."""
    removes: bool = False
    unread: str | None = None
    sticky: bool = False
    outcome: str = "both"
    mentions: frozenset = frozenset()
    assign: tuple | None = None
    exports: dict = field(default_factory=dict)
    exports_unknown: bool = False
    move: tuple | None = None
    eval_body: str | None = None


@dataclass(frozen=True)
class Row:
    """One builtin the walk models. `removes`: it may move, remove or replace a path. `read(head, operands, state)`
    returns the `Effect` fields its operands decide, or nothing."""
    removes: bool
    read: object = None


_ASSIGN_SEGMENT = re.compile(r"^(?:export\s+)?(" + _NAME + r")=(.*)$")
_BARE_NAMES = re.compile(r"(?<![A-Za-z0-9_$])(?<!\$\{)(" + _NAME + r")(?![A-Za-z0-9_])")
_DEFAULT_ASSIGN = re.compile(r"\$\{(" + _NAME + r"):?=")  # `${NAME:=value}` assigns NAME
_NON_LITERAL = re.compile(r"[$`()*?\[\]{}~]")
# A `cd` to a glob names several directories (or none), so the one the shell takes is unknown.
_GLOB_CHARS = re.compile(r"[*?\[\]]")
_MAX_EVAL = 8
# A segment that closes a compound command is no command the walk runs; the parser attaches no Simple to it, so a
# substitution in it runs at the compound's own start, never at the point its text stands.
_CLOSERS = frozenset(("}", "fi", "done", "esac", ")"))


def _drop_pwd(state):
    """`state` without the shell's directory: a directory a body the walk does not trust may have removed or replaced
    is not one the shell certainly holds."""
    return {name: value for name, value in state.items() if name != "PWD"}


def _bare_names(text):
    """Every name `text` mentions bare: an assignment or a mutation (`read`, `unset`, `+=`, `${NAME:=v}`), never a
    `$NAME` use."""
    return set(_BARE_NAMES.findall(text)) | set(_DEFAULT_ASSIGN.findall(text))


def _read_move(head, operands, state):
    return {"move": (head, operands)}


def _moves(word):
    """True when `word` names a builtin that moves the shell's directory."""
    return word in BUILTINS and BUILTINS[word].read is _read_move


def _outcome(outcome):
    return lambda head, operands, state: {"outcome": outcome}


def _unread(cause):
    return lambda head, operands, state: {"removes": True, "unread": cause}


def _exports(initial, no_export=False, x_flag=False):
    """The reader of an export-capable builtin: each name operand is exported (or no longer) as `initial` says until
    a flag changes it (`-n` of `export`, `-x`/`+x` of a declaration), so a later git call reads the GIT_* variables the
    shell certainly exports there. A flag or name the walk cannot read (`$f`, `-$g`, `$n=v`) may be any of them."""
    def read(head, operands, state):
        mode, exports, unreadable = initial, {}, False
        for word in operands:
            value = word.value
            if value[:1] in ("-", "+") and value not in ("-", "+", "--"):
                unreadable |= not re.fullmatch(r"[-+][-A-Za-z]*", value)
                if no_export and (value == "--no-export" or "n" in value[1:]):
                    mode = False
                elif x_flag and "x" in value[1:]:
                    mode = value[0] == "-"
                continue
            name = value.split("=", 1)[0]
            if not re.fullmatch(_NAME, name):
                unreadable = True
            elif mode is not None:
                exports[name] = mode
        return {"exports": exports, "exports_unknown": unreadable}
    return read


def _read_eval(head, operands, state):
    """The operand is code the body's own walk reads: its names are no outer mention, and it runs on the values the
    shell holds at the `eval`, not on a state its own quoted text filtered."""
    parts = []
    for word in operands:
        value = word.value if re.fullmatch(r"'[^']*'", word.raw) else expand_literal(word.value, state)
        if value is None:  # code the walk cannot read may run a remover
            return {"mentions": frozenset(), "removes": True, "unread": "eval"}
        parts.append(value)
    return {"mentions": frozenset(), "eval_body": " ".join(parts)}


def _read_trap(head, operands, state):
    """Its action may run around every later command when it is on DEBUG, ERR or RETURN."""
    return {"sticky": any(word.value.upper() in ("DEBUG", "ERR", "RETURN") for word in operands)}


# The builtins the walk models, one row each. A builtin with no row is a program that may remove a path. `removes`
# is the set the floor trusts, never a list of removers: a row joins with False only when no argument form of it moves
# or removes a path or runs another program. A literal `eval` runs here, so its own body decides.
_DECLARE = _exports(None, x_flag=True)
BUILTINS = {
    "cd": Row(False, _read_move), "pushd": Row(False, _read_move), "popd": Row(False, _read_move),
    "export": Row(False, _exports(True, no_export=True)), "unset": Row(False, _exports(False)),
    # `readonly` exports nothing, but a name it sets may change an exported value.
    "declare": Row(True, _DECLARE), "typeset": Row(True, _DECLARE), "local": Row(True, _DECLARE),
    "readonly": Row(True, _DECLARE),
    "read": Row(False), "printf": Row(False), "echo": Row(False), "test": Row(False), "[": Row(False),
    "pwd": Row(False), "type": Row(False),
    "true": Row(False, _outcome("ok")), ":": Row(False, _outcome("ok")), "false": Row(False, _outcome("fail")),
    "exit": Row(True, _outcome("none")),
    "eval": Row(False, _read_eval),
    "source": Row(True, _unread("source")), ".": Row(True, _unread("source")),  # run a file's code in this shell
    "trap": Row(True, _read_trap),
}
# Programs that leave every path in place, at the top level and in a substitution body alike: any other program may
# have removed the directory a later `cd` names, so the walk reads that move as uncertain. A program joins only when
# no argument form of it moves or removes a path or runs another program; `sed -i`, `awk`'s `system`, `find -delete`,
# `sort -o`, `uniq`'s output operand, `tee`, `touch`, `diff -l` (runs `pr`), a pager, `env`/`xargs`, `hash -p` and
# `git` (aliases and config run programs) each fail that. Creating a directory never removes or moves one.
READERS = frozenset((
    "mkdir",
    # GNU coreutils, grep and which: each writes only to stdout and stderr, and no option of it writes a named file,
    # removes, moves or runs a program (each one's --help). A call that sets PATH trusts none of them by name.
    "cat", "tac", "head", "tail", "wc", "cut", "tr", "nl", "od", "base64", "cksum", "md5sum", "sha1sum", "sha256sum",
    "comm", "paste", "join", "fold", "grep", "cmp", "basename", "dirname", "realpath", "readlink", "ls", "stat",
    "du", "df", "uname", "date", "seq", "expr", "id", "whoami", "printenv", "nproc", "sleep", "which",
))


def classify(node, state, redefined, text):
    """The `Effect` of the simple command `node` read in `text`, on the values `state` holds there. `redefined` names
    the functions the call defines: a call of one runs a body the walk does not read. Pure: it reads nothing but its
    arguments (and the environment's home, for a `~` value)."""
    segment = node.segment
    words = segment.words[node.at:]
    mentions = frozenset(_bare_names(text[words[0].start if words else segment.start:segment.end]))
    at = _head(words)
    head = words[at].value if at < len(words) else ""
    removes = False
    if head:
        resolved = expand_literal(head, state)
        if resolved is None:
            removes = True  # the program may be any builtin, a remover included
            if "/" not in head and "\\" not in head:
                return Effect(removes=True, unread="program word", mentions=mentions)  # a value the shell holds
        else:
            head = resolved
    if head in redefined:
        return Effect(removes=True, unread="defined name", mentions=mentions)
    row = BUILTINS.get(head)
    fields = {"mentions": mentions}
    if row is not None and row.read is not None:
        fields.update(row.read(head, words[at + 1:], state))
    fields["removes"] = fields.get("removes", False) or removes or bool(
        head and head not in READERS and (row is None or row.removes))
    effect = Effect(**fields)
    if effect.outcome != "both" or effect.unread or effect.move or effect.eval_body is not None:
        return effect
    return replace(effect, assign=_assignment(words, state, effect.mentions))


def _assignment(words, state, mentions):
    """`(name, value)` when the command is one literal assignment (or `export NAME=value`), else None. The value reads
    on the state without the names the command mentions, as the state it leaves has none of them."""
    values = [word.value for word in words]
    match = (_ASSIGN_SEGMENT.match(" ".join(values))
             if len(values) == 1 or (len(values) == 2 and values[0] == "export") else None)
    if not match or match.group(1) == "PWD":  # `PWD=` never moves the shell
        return None
    state = {name: value for name, value in state.items() if name not in mentions}
    raw, here = match.group(2), state.get("PWD")
    value = expand_literal(raw if here is None else raw.replace("$(pwd)", here), state)
    if value is None or _NON_LITERAL.search(value):
        return None
    return match.group(1), os.path.expanduser(value)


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
      definition on; a later call of any name the call defined runs that body, not the command the name spells, so
      the call is an unknown command: both outcomes are possible and every value is unknown;
    - an assignment counts when it is the command's only word (or `export NAME=value`), its value is literal and
      the call has not mentioned the name before it; any other mention (`read`, `unset`, `+=`, `${NAME:=v}`,
      `((NAME++))`) makes the name unknown, and so does the inherited value once the call mentions the name;
    - `PWD` is the directory. A `cd` or `pushd` to one literal path moves it when it succeeds and leaves it when it
      fails, which a missing target does; `popd`, `cd -`, a glob or an unknown operand leaves it unknown, and
      `PWD=` sets no directory. A move stays certain only where every earlier command of the same call is one the
      walk models as leaving a path in place (`BUILTINS` rows and `READERS`) and the call never sets PATH;
      any other command, an unresolved program word, `source` or `eval` of anything but literal words may have
      removed the directory it names, so the move is uncertain. A loop's repeating part runs again after its own
      last command, so such a command anywhere in it makes every move in it uncertain.
    - A substitution body the walk does not trust (`_body_inert`) may have removed or replaced any path, the shell's
      own directory included: from the segment that holds it on, `PWD` is unknown and a later `cd` may fail. A body
      reads order-free within its node (a closer's redirect is expanded before the block it closes runs), so a
      closer's body drops the directory from the start of its `&&`/`||`/`;` item; a body in an earlier item never
      touches a later one.
      `eval` of literal words runs them here; `source`, `eval` of anything else, or a `trap` on DEBUG, ERR or
      RETURN (its action may run around every later command) leaves every value unknown;
    - a command that does not parse knows only what nothing in it names; it keeps no `PWD` when a word is a move,
      and knows nothing at all when it holds `eval`, `source` or `.`;
    - every point where the values become unknown (`_unknown`) keeps the names any path may have exported as
      unprovable, so a later git call reads them as unknown, never as absent.
    `known` seeds values the caller already holds (a launcher's scoped environment). `PWD` starts at `cwd`; when
    that is unknown it is absent, and every relative `cd` or `$PWD` after it fails closed."""

    def __init__(self, command, cwd=None, inherit_environment=True, known=None):
        state = dict(known or {})
        if inherit_environment:
            # `PWD` is the call's own directory, never this process's: an unknown one stays absent.
            state.update({name: value for name, value in os.environ.items()
                          if re.fullmatch(r'[A-Za-z_]\w*', name) and '$' not in value and name != 'PWD'})
        if cwd is not None:
            state['PWD'] = cwd
        command = command or ""
        self._text, self._record, self._depth = command, True, 0
        self._snapshots, self._mentioned, self._poisoned, self._poison_all = {}, set(), set(), False
        self._functions = set()  # names the call defines: a later call of one runs a body the walk does not read
        self._certain = {}  # segment start -> (a success outcome is reachable, a failure outcome is)
        self._cdpath = 'CDPATH' in state or _sets_name(command, 'CDPATH')
        parsed = parse(command) if parse is not None else None
        self.segments = parsed.segments if parsed is not None else (lex(command) if lex is not None else [])
        self.tree = parsed.tree if parsed is not None else None
        # A PATH the call sets anywhere may resolve a later program word to any program. A body is read where it
        # stands, never call-wide: `_body_state` drops the directory at the segment that holds it.
        self._top, self._defined = command, None
        self._removal_unknown = _sets_name(command, "PATH")
        self._body_runs = 0  # how many untrusted bodies may have changed the filesystem by this point
        self._closer_items = (self._closer_body_items(parsed)
                              if parsed is not None and parsed.tree is not None else set())
        if _holds_current_body(command):
            # A current-shell body changes the parent where it stands, and a loop or a function may run the call's
            # commands after it: read the whole call as the walk reads code it cannot, from its first command.
            self._removal_unknown = self._poison_all = True
            state = _unknown(state)
        if parsed is None or parsed.tree is None:
            state = {name: value for name, value in state.items() if name not in _bare_names(command)}
            words = [w.value for seg in (parsed.segments if parsed else ()) for w in seg.words]
            if (parsed is None or any(w in ("eval", "source") for w in words)
                    or any(seg.words and seg.words[0].value == "." for seg in parsed.segments)):
                state = _unknown(state)
            elif any(_moves(w) for w in words) or not self._bodies_inert(self.segments):
                state.pop("PWD", None)  # a body the walk cannot place may have removed the directory
            end = state
        else:
            end = _join(*self._list(parsed.tree, state))
            # A header (`for`'s word list, a `case` subject) or a closer the walk never reaches records nothing: it
            # runs before the walk's body state, so the earlier segment's values are no map of what it sees.
            for segment in parsed.segments:
                self._snapshots.setdefault(segment.start, {})
        self._initial = state
        self._snapshots[len(command)] = {} if end is None else self._view(end)
        self._starts = sorted(self._snapshots)

    def _bodies_inert(self, segments):
        """`_substitutions_inert` for `segments`, with the names the whole call defines, read once and only when a
        substitution needs them."""
        if not any(segment.substitutions for segment in segments):
            return True
        if self._defined is None:
            self._defined = _defined_names(self._top)
        return _substitutions_inert(segments, self._defined)

    def _body_removal(self, state):
        """`state` after a body the walk does not trust may have run: the body may have removed or replaced any path,
        the shell's own directory included, so the directory is no longer certain and a later `cd` may fail."""
        self._removal_unknown = True
        self._body_runs += 1
        return _drop_pwd(state)

    def _body_state(self, segment, state):
        """`state` a compound's own header or closer is read at: a body there runs before the compound's body, so
        every later command's directory is already unknown."""
        if segment.substitutions and not self._bodies_inert((segment,)):
            return self._body_removal(state)
        return state

    def _apply_body(self, segment, outcome):
        """`outcome` after `segment` ran: the command's own word expansions run in subshells, so they leave its own
        directory certain (a body that took it makes the command fail, not move), but they may have taken any path a
        later command runs against."""
        if not (segment.substitutions and not self._bodies_inert((segment,))):
            return outcome
        self._removal_unknown = True
        self._body_runs += 1
        return tuple(None if side is None else _drop_pwd(side) for side in outcome)

    def _closer_body_items(self, parsed):
        """The ids of the top-level `&&`/`||`/`;` items whose own closing segment holds a body the walk does not
        trust. A closer is no command the walk reaches, and its redirect is expanded when the compound is reached,
        so the poison belongs at the item's start rather than at the closer's text."""
        owned = {simple.segment.start for simple in simples(parsed.tree)}
        items = [and_or for and_or, _terminator in parsed.tree.items]
        starts = [self._item_start(item) for item in items]
        found = set()
        for segment in parsed.segments:
            if segment.start in owned or not segment.substitutions:
                continue
            if segment.words and segment.words[0].value not in _CLOSERS:
                continue  # a header or subject starts its construct where its text stands
            if not self._bodies_inert((segment,)):
                index = max((k for k, start in enumerate(starts) if start <= segment.start), default=0)
                found.add(id(items[index]))
        return found

    @staticmethod
    def _item_start(item):
        """The source offset a top-level item starts at: the earliest segment any node of it holds."""
        starts = [simple.segment.start for simple in simples(item)]
        for node in nodes(item):
            starts.extend(segment.start for segment in getattr(node, "segments", ()) or ())
        return min(starts, default=0)

    def at(self, offset):
        """The values the shell holds when it reaches `offset`: the last point at or before it."""
        index = bisect.bisect_right(self._starts, offset)
        return dict(self._snapshots[self._starts[index - 1]] if index else self._initial)

    # -- the walk: each method returns (values on success, values on failure); None is an outcome no run reaches --
    def _view(self, state):
        return _unknown(state) if self._poison_all else {k: v for k, v in state.items() if k not in self._poisoned}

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

    def _list(self, node, state):
        outcome, dead = (state, None), False
        for and_or, terminator in node.items:
            if state is None:
                dead, state = True, _unknown({})  # no run reaches past an `exit`, so its readers know nothing
            if id(and_or) in self._closer_items:
                state = self._body_removal(state)  # its closing segment's body ran when the compound was reached
            if terminator == "&":
                runs = self._body_runs
                self._and_or(and_or, state)  # a background job runs in a subshell
                if self._body_runs > runs:
                    state = _drop_pwd(state)  # its body outlives the subshell on the filesystem
                outcome = (state, None)
                continue
            outcome = self._and_or(and_or, state)
            state = _join(*outcome)
        return (None, None) if dead else outcome

    def _reach(self, node, state, run):
        if state is None:
            run(node, {})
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
            runs = self._body_runs
            for command in node.commands:
                self._command(command, state)  # each stage runs in a subshell
            ok = failed = (_drop_pwd(state) if self._body_runs > runs else state)
        return (failed, ok) if node.negated else (ok, failed)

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
            runs = self._body_runs
            ok, failed = self._list(node.body, state)
            if node.kind == "brace":
                return ok, failed
            if self._body_runs > runs:
                state = _drop_pwd(state)  # a subshell's body outlives it on the filesystem
            if ok is None and failed is None:
                return state, state
            return (None if ok is None else state), (None if failed is None else state)
        if isinstance(node, If):
            outcomes, rest = [], state
            for condition, body in node.branches:
                ok, rest = self._reach(condition, rest, self._list)
                outcomes.append(self._reach(body, ok, self._list))
            outcomes.append((rest, None) if node.orelse is None else self._reach(node.orelse, rest, self._list))
            return self._meet(outcomes)
        if isinstance(node, Loop):
            for segment in node.segments:  # a body anywhere in it may run before a later pass or iteration
                state = self._body_state(segment, state)
            self._entry_span(node.segments, node.body, state)  # a `for`/`select` header reads the entry values
            writes = self._writes(node.segments, (node.head, node.body))
            entry = _unknown(state) if writes is None else {k: v for k, v in state.items() if k not in writes}
            if node.kind in ("while", "until"):
                def run():
                    ok, failed = self._list(node.head, entry)
                    self._reach(node.body, ok if node.kind == "while" else failed, self._list)
            else:
                if node.head is not None:
                    self._command(node.head, entry)

                def run():
                    self._list(node.body, entry)
            removal_unknown = self._removal_unknown
            run()
            if self._removal_unknown and not removal_unknown:
                run()  # the next pass runs after whatever this one may have removed
            return entry, entry
        if isinstance(node, Case):
            if node.subject is not None:  # the subject is expanded once at entry
                state = self._body_state(node.subject, state)
                self._snapshots.setdefault(node.subject.start, self._view(state))
            outcomes, previous, falls = [(state, None)], None, False
            for body, terminator in node.clauses:
                outcome = self._list(body, _join(state, previous) if falls else state)
                outcomes.append(outcome)
                previous, falls = _join(*outcome), terminator in (";&", ";;&")
            return self._meet(outcomes)
        if isinstance(node, Function):
            body_removal = any(segment.substitutions and not self._bodies_inert((segment,))
                               for segment in node.segments)  # a later call runs that body
            writes = self._writes(node.segments, node.body)
            self._functions.add(node.name)  # a later call of this name runs the body, not any builtin
            removal_unknown = self._removal_unknown  # a body read here never runs at its definition
            self._command(node.body, {})
            self._removal_unknown = removal_unknown
            if writes is None:
                self._poison_all = True  # an unknowable body: every later value is unknown
                return _unknown(state), None
            self._mentioned |= writes
            self._poisoned |= writes & {"PWD"}
            rest = {k: v for k, v in state.items() if k not in writes}
            if body_removal:
                rest = self._body_removal(rest)
            return rest, None
        names = set()  # an Opaque command
        body = False
        for segment in node.segments:
            self._snapshot(segment, state)
            body = body or bool(segment.substitutions and not self._bodies_inert((segment,)))
            names |= _bare_names(self._text[segment.start:segment.end])
        self._mentioned |= names
        if body:
            state = self._body_removal(state)
        rest = {k: v for k, v in state.items() if k not in names}
        return rest, rest

    def _writes(self, segments, nodes):
        """The names a span may set, with `PWD` when it may move; None when it may set anything."""
        names = set()
        for segment in segments:
            names |= _bare_names(self._text[segment.start:segment.end])
        for node in nodes:
            for simple in simples(node):
                effect = classify(simple, {}, frozenset(), self._text)  # no state: a `$` program word is unread
                if effect.unread or effect.eval_body is not None:
                    return None
                if effect.move is not None:
                    names.add("PWD")
        return names

    def _simple(self, node, state):
        outcome = self._simple_outcome(node, state)
        if self._record:  # an `eval` body's offsets are its own text, not this command's
            self._certain[node.segment.start] = (outcome[0] is not None, outcome[1] is not None)
        return outcome

    def certain(self, offset):
        """(a success outcome is reachable at `offset`, a failure outcome is): what a command at that point can do."""
        return self._certain.get(offset, (True, True))

    def _simple_outcome(self, node, state):
        self._snapshot(node.segment, state)
        return self._apply_body(node.segment,
                                self._apply(classify(node, state, self._functions, self._text), state))

    def _apply(self, effect, state):
        """The one place an effect changes the walk: the removal, poison and mention channels, the values and the
        exports, then the outcomes it leaves."""
        if effect.removes or effect.unread:
            self._removal_unknown = True
        if effect.eval_body is not None:
            return self._eval(effect.eval_body, state)
        if effect.unread:
            self._mentioned |= effect.mentions
            return _unknown(state), _unknown(state)
        if effect.move is not None:
            self._mentioned |= effect.mentions
            return self._move(*effect.move, state)
        state = {k: v for k, v in state.items() if k not in effect.mentions}
        prior = effect.mentions & self._mentioned
        self._mentioned |= effect.mentions
        for name, status in effect.exports.items():
            _mark_export(state, name, status)
        if effect.exports_unknown:
            state[_EXPORTS] = _unknown(state)[_EXPORTS]
        if effect.sticky:
            self._poison_all = True  # its action may run around every later command
        if effect.assign is not None and effect.assign[0] not in prior:
            state[effect.assign[0]] = effect.assign[1]
            return state, None
        return {"both": (state, state), "ok": (state, None), "fail": (None, state), "none": (None, None)}[effect.outcome]

    def _move(self, head, operands, state):
        moved = {k: v for k, v in state.items() if k != "PWD"}
        target = self._target(head, operands, state)
        if target is None:
            return moved, state
        moved["PWD"] = target
        # Existence is read when the guard runs, but an earlier command of the call may have removed the target:
        # then the cd fails and the shell stays where it was.
        if self._removal_unknown:
            return moved, state
        return moved, (None if os.path.isdir(target) else state)  # a cd that fails leaves the directory

    def _target(self, head, operands, state):
        """The directory a `cd`/`pushd` names, or None when it is not one literal path."""
        while operands and operands[0].value in ("-L", "-P", "-e", "-@"):
            operands = operands[1:]
        if operands and operands[0].value == "--":
            operands = operands[1:]
        if head == "popd" or "PWD" in self._poisoned or len(operands) != 1:
            return None
        word = operands[0]
        value = expand_literal(word.value, state)
        if value is None or value == "-" or _GLOB_CHARS.search(value) or (head == "pushd" and value[:1] == "+"):
            return None
        if value.startswith("~"):
            if word.raw[:1] != "~" or "HOME" not in state or not (value == "~" or value.startswith("~/")):
                return None
            value = state["HOME"] + value[1:]
        if self._cdpath and not re.match(r"(?:[A-Za-z]:)?[/\\]|\.\.?(?:[/\\]|$)", value):
            return None  # CDPATH may send a relative name elsewhere
        if "PWD" in state:
            return resolve_cd(state["PWD"], value)
        resolved = resolve_cd("", value)  # from an unknown directory only an absolute path is known
        return resolved if os.path.isabs(resolved) else None

    def _eval(self, body, state):
        parsed = parse(body) if body is not None and self._depth < _MAX_EVAL else None
        if parsed is None or parsed.tree is None:
            self._removal_unknown = True  # code the walk cannot read may run a remover
            return _unknown(state), _unknown(state)
        saved, saved_items = (self._text, self._record), self._closer_items
        self._closer_items = saved_items | self._closer_body_items(parsed)  # the body's own closers
        self._text, self._record, self._depth = body, False, self._depth + 1
        try:
            return self._list(parsed.tree, state)
        finally:
            (self._text, self._record), self._depth, self._closer_items = saved, self._depth - 1, saved_items


def literal_values(command, cwd=None, inherit_environment=True, known=None):
    """An order-aware view of `command`'s literal variables; `LiteralValues.at(offset)` reads them at a point.

    A reader proving what a call that already ran did passes `inherit_environment=False`: this process's
    environment is no fact about a shell that ran elsewhere. `PWD` and `$(pwd)` stay, because the call's own
    `cwd` supplies them."""
    return LiteralValues(command, cwd, inherit_environment, known)


class _GitChdir(str):
    """Keep -C operands until expansion, while preserving the parser's string contract."""
    def __new__(cls, paths):
        value = ''
        for path in paths:
            if path:
                value = resolve_cd(value, path)
        instance = str.__new__(cls, value)
        instance.paths = tuple(paths)
        return instance


def expand_literal(token, assignments):
    """`token` with `$NAME` / `${NAME}` replaced from `assignments`, or None when an unknown name,
    a substitution or any other `$` remains."""
    if isinstance(token, _GitChdir):
        paths = [expand_literal(path, assignments) for path in token.paths]
        return None if any(path is None for path in paths) else str(_GitChdir(paths))
    expanded = _EXPANSION.sub(lambda m: assignments.get(m.group(1) or m.group(2), "\0"), token)
    if "\0" in expanded or "$" in expanded or "`" in expanded:
        return None
    return expanded
