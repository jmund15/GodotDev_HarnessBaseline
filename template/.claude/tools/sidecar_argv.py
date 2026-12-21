"""The one reader of sidecar launch argv: which `*_sidecar.sh` and `sidecar_fanout.py` calls a shell
command executes, the launcher flags each call carries, and the launcher exit-code vocabulary those calls
share. The launches are read from the hooks' one production of the code a command holds (`launch_segments`);
the rest is stdlib only."""
import functools
import json
import os
import re
import shlex
import sys
from collections import namedtuple

_SHELL_VAR = re.compile(r"\$(?:\{[^}]*\}|\([^)]*\)|[A-Za-z_][A-Za-z0-9_]*)")

Invocation = namedtuple("Invocation", "kind script path args")

_FD_REDIRECTION = re.compile(r'(?<!\S)(?:\d*>\s*&\s*(?:\d+|-)|&>>?(?:[^\s;&|]+|\s+[^\s;&|]+))')
_REDIRECTION = re.compile(r'^\d*(?:>>?|<)(.*)$')
_ENV_ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
_PYTHON = re.compile(r'python(?:3(?:\.\d+)?)?|py')
# Reserved words that open a command position: the next word is the program the segment runs.
_RESERVED = frozenset({'!', '{', 'if', 'then', 'do', 'else', 'elif', 'while', 'until'})
_SEPARATORS = ';&|()'
# Prefix commands that execute their operand: name -> (value-taking options, positionals before it).
_WRAPPERS = {
    'command': (frozenset(), 0),
    'env': (frozenset({'-u', '-C', '--unset', '--chdir'}), 0),
    'exec': (frozenset({'-a'}), 0),
    'nice': (frozenset({'-n', '--adjustment'}), 0),
    'nohup': (frozenset(), 0),
    'stdbuf': (frozenset({'-i', '-o', '-e'}), 0),
    'time': (frozenset({'-f', '-o'}), 0),
    'timeout': (frozenset({'-k', '-s', '--kill-after', '--signal'}), 1),
}

_SHELL_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts', 'lib', 'sidecar_common.sh')


@functools.lru_cache(maxsize=None)
def _sidecar_value_letters():
    """The `:`-suffixed letters of lib/sidecar_common.sh's SC_OPTSTRING, read on first use. Raises when
    the line cannot be read: an empty set would parse every launch as flagless."""
    with open(_SHELL_LIB, encoding='utf-8') as fh:
        match = re.search(r'^SC_OPTSTRING="([^"]*)"', fh.read(), re.M)
    if match is None:
        raise RuntimeError('SC_OPTSTRING not found in %s' % _SHELL_LIB)
    return frozenset(re.findall(r'([A-Za-z]):', match.group(1)))


def __getattr__(name):
    if name == 'SIDECAR_VALUE_FLAGS':
        return _sidecar_value_letters()
    raise AttributeError(name)


# Launcher exit codes the launchers share (lib/sidecar_common.sh's header owns the shell side). Reported by name,
# never renumbered; 9 is retired with the stall kill (a silent run appends a `stalled` journal row and keeps
# running), 14 is retired. One vocabulary for both Python readers: sidecar_fanout.py reports them and moves a job
# past a pre-spawn refusal, hooks/sidecar_dispatch_context.py keeps its --check refusal's code and names the
# launcher's reason.
CAPACITY_EXIT = 8        # the capacity runner is missing, failed or malformed; no override
USAGE_LIMIT_EXIT = 10    # before spawn: dispatch floor, spent allowance or live exhausted marker; after spawn: provider usage limit
CAPACITY_REFUSAL_EXIT = USAGE_LIMIT_EXIT
PEAK_EXIT = 11           # peak pricing window on a peakPolicy=refuse row; only -W lifts it
DUPLICATE_LAUNCH_EXIT = 13
ENDPOINT_DOWN_EXIT = 16  # the row's endpoint is unavailable right now (live probe no answer, 429 or 5xx); nothing ran
LAUNCHER_EXITS = {
    0: "ok",
    1: "the child CLI failed or stopped early",
    2: "bad usage, unresolvable model, or unusable registry",
    3: "credential missing",
    4: "child CLI missing",
    5: "band gate refusal (pass --authorize to override)",
    6: "balance floor unmet (NOT overridable)",
    7: "model unavailable in the registry",
    8: "provider capacity/band-reading failure (NOT overridable; repair the capacity check)",
    10: "capacity admission refused before spawn (dispatch floor, spent allowance or usage-limit marker); "
        "after spawn, provider usage limit (NOT overridable; wait for reset)",
    11: "peak pricing window refused (-W only on the user's word)",
    12: "launch refused for Windows memory headroom; nothing started (NOT overridable)",
    13: "duplicate launch: a live launcher or seat child already runs this job (this prompt under the "
        "same label or record) or resumes this session; stop it first (NOT overridable)",
    15: "re-pay refused: the spend ledger holds a finished row for this work, or cannot be read; nothing started "
        "(finished work repeats under its own label, an unreadable ledger is repaired first; NOT overridable)",
    16: "endpoint unavailable right now: the live probe got no answer, HTTP 429 or a 5xx; nothing started "
        "(another row may serve it; NOT overridable)",
}
# Classification of a launcher refusal: a plan refusal (PLAN_REFUSAL_EXITS) ran nothing and billed nothing, so a
# fan-out moves the job to its next listed plan. 10, 11 and 16 are also pauses a wait clears (a spent allowance's
# reset, an off-peak window, an endpoint's recovery): 10 and 16 are in both classes, 11 is a pause alone (a fan-out
# does not move past a peak window), and 5, 6 and 8 need an override, a top-up or a repair.
PLAN_REFUSAL_EXITS = frozenset({5, 6, 8, USAGE_LIMIT_EXIT, ENDPOINT_DOWN_EXIT})


_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def strip_heredocs(command, quoted_only=False):
    """The command without heredoc bodies: each body is data fed to stdin, never a command the
    shell runs, and its free text (an apostrophe, a launch line) must not reach the tokenizer.
    The operator line stays; `<<-` also matches a delimiter indented with tabs. `quoted_only`
    keeps unquoted-delimiter bodies, whose `$(...)` and backticks the shell still expands."""
    out, pending = [], []
    for line in command.split('\n'):
        if pending:
            strip_tabs, delimiter, keep = pending[0]
            ends = (line.lstrip('\t') if strip_tabs else line) == delimiter
            if ends:
                pending.pop(0)
            if keep or (ends and quoted_only):
                out.append(line)
            continue
        out.append(line)
        pending.extend((bool(m.group(1)), m.group(3), quoted_only and not m.group(2))
                       for m in _HEREDOC.finditer(line))
    return '\n'.join(out)


def shell_segments(command):
    """Token lists of the segments a shell command runs, split on `;`, `&`, `|`, `(`, `)` and
    newlines, with heredoc bodies removed. Quoted text stays one token. [] when the command does
    not tokenize."""
    command = _FD_REDIRECTION.sub(' ', strip_heredocs(command))
    try:
        lexer = shlex.shlex(command.replace('\n', ' ; '), posix=True, punctuation_chars=_SEPARATORS)
        lexer.whitespace_split = True
        lexer.commenters = ''
        tokens = list(lexer)
    except ValueError:
        return []
    segments, current = [], []
    for token in tokens:
        if token and all(char in _SEPARATORS for char in token):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def shell_segments_with_comments(command):
    """(command tokens, trailing shell comment) per segment, including grouped commands.

    A `#` inside quotes or a word is data. A comment consumes the rest of its line,
    including separators that would otherwise create phantom executable segments.
    """
    result = []
    for line in strip_heredocs(command).split('\n'):
        quote = None
        escaped = False
        comment_at = None
        for index, char in enumerate(line):
            if escaped:
                escaped = False
            elif char == '\\' and quote != "'":
                escaped = True
            elif char == quote:
                quote = None
            elif char in "'\"" and quote is None:
                quote = char
            elif char == '#' and quote is None and (index == 0 or line[index - 1].isspace()
                                                  or line[index - 1] in _SEPARATORS):
                comment_at = index
                break
        code = line if comment_at is None else line[:comment_at]
        segments = shell_segments(code)
        if segments:
            result.extend((tokens, '') for tokens in segments[:-1])
            result.append((segments[-1], '' if comment_at is None else line[comment_at:]))
    return result


def executable_index(segment):
    """Index of the program run by a segment after reserved words, assignments and wrappers."""
    segment = strip_redirections(segment)
    index = 0
    while index < len(segment) and (segment[index] in _RESERVED
                                    or _ENV_ASSIGNMENT.match(segment[index])):
        index += 1
    return segment, _skip_wrappers(segment, index)


def strip_redirections(tokens):
    """Tokens without shell redirections such as `> log` and `2>/dev/null`. A quoted argument
    beginning with `>` is indistinguishable from a redirect after shlex removes its quotes."""
    out, skip_target = [], False
    for token in tokens:
        if skip_target:
            skip_target = False
            continue
        match = _REDIRECTION.match(token)
        if match:
            skip_target = not match.group(1)
            continue
        out.append(token)
    return out


def _closing_paren(command, index):
    """Index of the `)` that closes a `(` opened just before `index`, or len(command)."""
    depth, quote = 1, None
    while index < len(command):
        char = command[index]
        if quote == "'":
            quote = None if char == "'" else quote
        elif char == '\\':
            index += 1
        elif quote == '"':
            quote = None if char == '"' else quote
        elif char in '\'"':
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(command)


def command_substitutions(command, placeholder=''):
    """(command with its `$(...)`, backtick and unquoted `<(...)` / `>(...)` process substitutions replaced by
    `placeholder`, [each substitution's body]). Single-quoted text is literal, so a substitution inside it stays in
    the command; a process substitution inside double quotes is literal too."""
    out, bodies, quote, index = [], [], None, 0
    while index < len(command):
        char = command[index]
        if quote == "'":
            quote = None if char == "'" else quote
        elif char == '\\':
            out.append(command[index:index + 2])
            index += 2
            continue
        elif command.startswith('$(', index) or (quote is None and command.startswith(('<(', '>('), index)):
            end = _closing_paren(command, index + 2)
            bodies.append(command[index + 2:end])
            out.append(placeholder)
            index = end + 1
            continue
        elif char == '`':
            end = command.find('`', index + 1)
            end = len(command) if end < 0 else end
            bodies.append(command[index + 1:end])
            out.append(placeholder)
            index = end + 1
            continue
        elif char == '"':
            quote = None if quote == '"' else '"'
        elif char == "'" and quote is None:
            quote = "'"
        out.append(char)
        index += 1
    return ''.join(out), bodies


def _skip_wrappers(segment, index):
    """Index of the program a segment runs once prefix commands that execute their operand
    (`nohup`, `timeout 600`, `env -u X FOO=1`, ...) are stepped over."""
    while index < len(segment):
        name = os.path.basename(segment[index].replace('\\', '/')).lower()
        if name not in _WRAPPERS:
            return index
        value_options, positionals = _WRAPPERS[name]
        index += 1
        while index < len(segment) and segment[index].startswith('-') and segment[index] != '-':
            index += 2 if segment[index] in value_options else 1
        while name == 'env' and index < len(segment) and _ENV_ASSIGNMENT.match(segment[index]):
            index += 1
        index += positionals
    return index


def _shell_operand(tokens, index):
    index += 1
    command_string = False
    while index < len(tokens) and tokens[index][:1] in ('-', '+'):
        option = tokens[index]
        index += 1
        if option == '--':
            break
        if option.startswith('--'):
            if option in ('--rcfile', '--init-file'):
                index += 1
            continue
        letters = option[1:]
        if option[0] == '-' and 'n' in letters:
            return len(tokens), False
        command_string |= option[0] == '-' and 'c' in letters
        index += letters.count('o') + letters.count('O')
    return index, command_string


LauncherBody = namedtuple('LauncherBody', 'body start end scoped')


def literal_launcher_body(tokens, index):
    """Literal eval/bash/sh command body and its argv slice. A shell scopes cwd/env; eval does not.
    `None` means no executable body, including `bash -n`. Callers own body recursion and state."""
    if index >= len(tokens):
        return None
    head = os.path.basename(tokens[index].replace('\\', '/')).lower()
    if head == 'eval':
        return LauncherBody(' '.join(tokens[index + 1:]), index + 1, len(tokens), False)
    if head not in ('bash', 'sh'):
        return None
    operand, command_string = _shell_operand(tokens, index)
    if command_string and operand < len(tokens):
        return LauncherBody(tokens[operand], operand, operand + 1, True)
    return None


_LAUNCHER_STEM = r"(?:sidecar_fanout\.py|_sidecar\.sh|lens_briefs\.py)"
_LAUNCHER_NAME = re.compile(_LAUNCHER_STEM + "$", re.IGNORECASE)
_LAUNCHER_TEXT = re.compile(_LAUNCHER_STEM, re.IGNORECASE)


def may_run_launcher(command):
    """False when no word of `command` spells a launcher name once its quotes, backslashes and whitespace are removed.
    A text prefilter for a transcript scan's rating attribution, which skips the reading of every call that fails it:
    it misses a launcher name the command assembles from a variable (`S=_sidecar.sh; bash a/x$S`), which
    `launch_segments` reads, so no guard decides on it."""
    return bool(_LAUNCHER_TEXT.search(re.sub(r"[\s\"'\\]+", "", command)))


def _hooks():
    """Make the hooks directory importable: the launches are read from its one production of a command's code."""
    hooks = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hooks')
    if hooks not in sys.path:
        sys.path.insert(0, hooks)


def launch_segments(command, cwd=None):
    """(piece, lexed segment, tokens, index) for each segment that runs a program or script word, in every shell body
    of the one production of the code `command` holds (`hooks/_shell_code.py`: the command, a substitution, `eval`,
    `bash -c`, a heredoc or stdin a shell reads, a script the command wrote and runs, a command a Python program
    launches, the code a git call runs). `tokens` are the segment's words as bash passes them there
    (`_shell_writes.passed`; a word the walk does not hold keeps its text) and `index` the program or script word
    (`program_index`). `cwd` None or '' is an unknown directory."""
    _hooks()
    import _shell_code
    from _shell_writes import passed
    for piece in _shell_code.pieces(command, cwd or None):
        if piece.values is None:
            continue  # an interpreter's program: the production holds what it launches
        for seg in piece.values.segments:
            tokens = passed(seg.words, piece.values.at(seg.start), stand_ins=False)  # a record path outlives the call
            index = program_index(tokens)
            if index is not None:
                yield piece, seg, tokens, index


def program_index(segment):
    """Index of the program or script word the token list `segment` runs, past reserved words, `NAME=value`, wrapper
    prefixes and an interpreter's options, or None: a segment that hands its code to another body (`eval`,
    `bash -c`, `python -c`), whose body the production reads, `python -m`, and `bash -n`, which runs nothing."""
    index = 0
    while index < len(segment) and (segment[index] in _RESERVED or _ENV_ASSIGNMENT.match(segment[index])):
        index += 1
    index = _skip_wrappers(segment, index)
    if index >= len(segment) or literal_launcher_body(segment, index) is not None:
        return None
    executable = os.path.basename(segment[index].replace('\\', '/')).lower()
    script_index = index
    if _PYTHON.fullmatch(executable):
        script_index += 1
        while script_index < len(segment) and segment[script_index].startswith('-'):
            if segment[script_index] in ('-c', '-m'):
                return None
            script_index += 1
    elif executable in ('bash', 'sh'):
        script_index, command_string = _shell_operand(segment, index)
        if command_string:
            return None
    return script_index if script_index < len(segment) else None


def launches(segment, index, kind):
    """True when the token list `segment` runs a launcher of `kind` ('sidecar', or 'fanout' with `prepare`) at its
    program or script word `index` (`program_index`)."""
    script = os.path.basename(segment[index].replace('\\', '/')).lower()
    if kind == 'sidecar':
        return script.endswith('_sidecar.sh')
    return script == 'sidecar_fanout.py' or _prepares(segment, index)


def launch_offset(command):
    """The offset in `command` of the top-level segment whose code runs its first launcher, else None."""
    for piece, seg, tokens, index in launch_segments(command):
        if launches(tokens, index, 'sidecar') or launches(tokens, index, 'fanout'):
            offset = seg.start
            while piece.parent is not None:
                offset, piece = piece.at, piece.parent
            return offset
    return None


def launcher_invocations(command, cwd=None):
    """[Invocation(kind, script, path, args)] for each segment that runs a launcher, in every body of the code
    `command` holds (`launch_segments`). kind is 'sidecar' or 'fanout', script the lowercase basename, path the
    invoked word as bash passes it, args the launcher's own arguments as bash passes them (a word the walk does not
    hold keeps its text). Segments inside subshells, brace groups and if/while/until/for bodies count; reserved
    words, `NAME=value` and wrapper prefixes are stepped over. `bash -n` runs nothing. `cwd` is the directory the
    command runs in, for a `prepare` call's relative `--spec`/`--out`."""
    calls = []
    for _piece, _seg, segment, script_index in launch_segments(command, cwd):
        path = segment[script_index]
        script = os.path.basename(path.replace('\\', '/')).lower()
        if script == 'sidecar_fanout.py':
            calls.append(Invocation('fanout', script, path, segment[script_index + 1:]))
        elif _prepares(segment, script_index):
            launch = prepare_fanout_args(segment[script_index + 2:], cwd)
            if launch:
                fanout = os.path.join(os.path.dirname(path), 'sidecar_fanout.py')
                calls.append(Invocation('fanout', 'sidecar_fanout.py', fanout, launch))
        elif script.endswith('_sidecar.sh'):
            calls.append(Invocation('sidecar', script, path, segment[script_index + 1:]))
    return calls


def runs_prepare(command):
    """Whether `command` executes a `lens_briefs.py prepare` call, read as `launcher_invocations` reads a launch,
    whether or not its spec can be read from where the reader stands."""
    return any(_prepares(segment, index) for _piece, _seg, segment, index in launch_segments(command))


def _prepares(segment, script_index):
    return (os.path.basename(segment[script_index].replace('\\', '/')).lower() == 'lens_briefs.py'
            and segment[script_index + 1:script_index + 2] == ['prepare'])


def launch_count(command, kind):
    """How many places `command` runs a launcher of `kind`, in every body of the code it holds."""
    return sum(1 for _piece, _seg, segment, index in launch_segments(command) if launches(segment, index, kind))


def moves_directory(words):
    """True when a wrapper option among `words`, the tokens before a launch, moves its directory (`env -C`)."""
    return any(word.startswith(('-C', '--chdir')) for word in words)


def prepare_fanout_args(args, cwd=None):
    """The `sidecar_fanout.py` argv a `lens_briefs.py prepare <args>` call launches, or None when it launches nothing:
    `--no-launch`, the native target, or a spec this reader cannot read. Its jobs file is the one `prepare` writes
    (`<out>/jobs_<prefix>.json`, or `<out>/jobs.json` for delegate mode), so every reader of a fan-out call reads
    the prepare call as the launch it makes; the `--fold-*` and `--ledger-*` flags the spec adds are not here.
    Explore and delegate runs launch no `--review` pass; every other mode is a `--review` run over the out dir.
    A relative `--spec` or `--out` resolves against `cwd`, where the call runs; None is this process's directory, and
    '' an unknown one, from which only absolute paths can be read."""
    spec_path = out = None
    index = 0
    while index < len(args):
        arg, _, inline = args[index].partition('=')
        if arg == '--no-launch':
            return None
        if arg in ('--spec', '--out'):
            value = inline if inline else (args[index + 1] if index + 1 < len(args) else None)
            index += 1 if inline else 2
            if arg == '--spec':
                spec_path = value
            else:
                out = value
            continue
        index += 1
    if not spec_path or not out or (cwd == '' and not (os.path.isabs(spec_path) and os.path.isabs(out))):
        return None
    if cwd:
        join = lambda p: p if os.path.isabs(p) else os.path.join(cwd, p).replace('\\', '/')
        spec_path, out = join(spec_path), join(out)
    try:
        with open(spec_path, encoding='utf-8') as fh:
            spec = json.load(fh)
    except (OSError, ValueError):
        return None
    mode = spec.get('mode') if isinstance(spec, dict) else None
    if not mode or (mode != 'explore' and spec.get('target') == 'native'):
        return None
    if mode == 'delegate':
        return ['%s/jobs.json' % out.rstrip('/\\'), '--detach']
    jobs = '%s/jobs_%s.json' % (out.rstrip('/\\'), spec.get('prefix') or mode)
    if mode == 'explore':
        return [jobs, '--detach']
    return [jobs, '--review', '--out-dir', out, '--detach']


def launcher_calls(command, cwd=None):
    """(kind, script basename, args) per executed launcher call."""
    return [(c.kind, c.script, c.args) for c in launcher_invocations(command, cwd)]


def sidecar_flag_pairs(args):
    """([(letter, value), ...], first operand index) read like getopts reads SC_OPTSTRING.
    Repeated flags remain visible. Parsing stops at `--`, a `--long` option, or the first operand;
    a value-taking flag without a value is represented with None for the caller to reject."""
    pairs, index = [], 0
    value_letters = _sidecar_value_letters()
    while index < len(args):
        token = args[index]
        if not token.startswith('-') or token == '-' or token.startswith('--'):
            return pairs, index
        for pos, letter in enumerate(token[1:], 1):
            if letter in value_letters:
                rest = token[pos + 1:]
                if rest:
                    pairs.append((letter, rest))
                elif index + 1 < len(args):
                    index += 1
                    pairs.append((letter, args[index]))
                else:
                    pairs.append((letter, None))
                break
            pairs.append((letter, True))
        index += 1
    return pairs, len(args)


def sidecar_flags(args):
    """{flag letter: value, or True for a bare flag}, retaining the last repeated value."""
    pairs, _operand_index = sidecar_flag_pairs(args)
    return dict(pairs)


@functools.lru_cache(maxsize=None)
def _fanout_options():
    """(value options, flag options, every option) of sidecar_fanout's parser, read on first use. Non-launch
    options are in `every` only. Raises when the parser cannot be built: empty sets would parse every
    launch as no launch."""
    import sidecar_fanout  # lazy: a command that names no fan-out never loads the parser
    values, flags, every = set(), set(), set()
    for action in sidecar_fanout.build_parser()._actions:
        for option in action.option_strings:
            every.add(option)
            if option not in sidecar_fanout.NON_LAUNCH_OPTIONS:
                (values if action.nargs != 0 else flags).add(option)
    return frozenset(values), frozenset(flags), frozenset(every)


def fanout_out_dir(jobs_path, out_value, spill_value, repo):
    """The directory `sidecar_fanout.py` writes to: `--out-dir`, else the jobs file's `spillDir`
    (relative to `repo`), else `<jobs parent>/fanout`. `out_value` arrives resolved by the caller.

    A jobs file inside another checkout (a linked worktree whose briefs the launch reads) writes under `repo`'s
    `.claude/scratch/fanout-<checkout name>/` instead: the run's records and dispatch rows belong to the launching
    checkout, and beside the jobs file they die when that worktree retires."""
    if out_value:
        return out_value
    if spill_value:
        return spill_value if os.path.isabs(spill_value) else os.path.join(repo, spill_value)
    parent = os.path.dirname(os.path.abspath(jobs_path))
    home = _nearest_checkout(parent)
    if home and repo and not _within(os.path.abspath(repo), home):
        return os.path.join(repo, ".claude", "scratch", "fanout-" + os.path.basename(home),
                            os.path.relpath(parent, home), "fanout")
    return os.path.join(parent, "fanout")


def _nearest_checkout(path):
    hooks = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import _checkout_root  # lazy: a command that names no fan-out never loads it
    return _checkout_root.nearest_checkout(path)


def _within(path, root):
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def fanout_repo(cwd, default):
    """The checkout whose `sidecar_fanout.py` a launch run in `cwd` executes (a launch names it repo-relative):
    the nearest ancestor of `cwd` holding `.claude/tools/sidecar_fanout.py`, else `default`. A relative
    spillDir resolves against it, since the launcher resolves it against its own checkout."""
    here = os.path.abspath(cwd) if cwd else None
    while here:
        if os.path.isfile(os.path.join(here, ".claude", "tools", "sidecar_fanout.py")):
            return here
        parent = os.path.dirname(here)
        here = None if parent == here else parent
    return default


LAUNCHER_PATH_FIELDS = ("promptFile", "promptPath", "schemaFile", "contextPath")
LAUNCHER_PATH_LISTS = ("contextFiles",)


def launcher_inputs(job, shared=None):
    """[(field, path as written)] for every file the launcher opens for `job`: its brief, schema, context files
    and the jobs file's shared `contextPath`. A path a brief merely names is not one."""
    out = []
    if isinstance(shared, str) and shared.strip():
        out.append(("contextPath", shared))
    for field in LAUNCHER_PATH_FIELDS:
        value = job.get(field)
        if isinstance(value, str) and value.strip():
            out.append((field, value))
    for field in LAUNCHER_PATH_LISTS:
        for value in job.get(field) if isinstance(job.get(field), list) else []:
            if isinstance(value, str) and value.strip():
                out.append((field, value))
    return out


def unresolved_inputs(jobs, shared, base):
    """One line per launcher input of `jobs` that is no file under `base`, the checkout a relative path resolves
    against: `job <label>: <field> <path as written> not found (resolved against <base>)`. The fan-out refuses on
    these lines and the dispatch preflight lists them, so both read the same resolution."""
    base = os.path.abspath(base)
    lines = []
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            continue
        label = job.get("label") or "job%d" % (index + 1)
        for field, written in launcher_inputs(job, shared):
            if not os.path.isfile(os.path.join(base, written)):
                lines.append("job %s: %s %s not found (resolved against %s)"
                             % (label, field, written, base.replace("\\", "/")))
    return lines


def _full_fanout_option(token, known):
    """`token` with its option name spelled in full the way argparse resolves it (its default
    abbreviation rule: an exact name, else the one option the prefix starts); unchanged when it names
    none or several, which no launch is. A `=value` suffix stays."""
    name, equals, value = token.partition('=')
    if not name.startswith('--') or name in known:
        return token
    matches = [option for option in known if option.startswith(name)]
    return matches[0] + equals + value if len(matches) == 1 else token


def parse_fanout_args(args):
    """(jobs value, --out-dir value or None) as written in a `sidecar_fanout.py` argv, or None
    when the argv is not one jobs file plus known options. Option names may be abbreviated as
    argparse allows (`--out` for `--out-dir`). Paths are not resolved."""
    values, flags, every = _fanout_options()
    jobs_value = out_value = None
    index = 0
    positional_only = False
    while index < len(args):
        token = args[index] if positional_only else _full_fanout_option(args[index], every)
        if token == '':
            # An unquoted variable that expanded to nothing leaves no argument in the shell.
            index += 1
            continue
        if not positional_only and token == '--':
            positional_only = True
            index += 1
            continue
        if not positional_only and token in flags:
            index += 1
            continue
        if not positional_only and token in values:
            if index + 1 >= len(args):
                return None
            if token == '--out-dir':
                out_value = args[index + 1]
            index += 2
            continue
        if not positional_only and token.startswith('--out-dir='):
            out_value = token.split('=', 1)[1]
            index += 1
            continue
        if not positional_only and token.split('=', 1)[0] in values and '=' in token:
            index += 1
            continue
        if not positional_only and token.startswith('-'):
            return None
        if jobs_value is not None:
            return None
        jobs_value = token
        index += 1
    if jobs_value is None:
        return None
    return jobs_value, out_value
