"""The one reader of a fan-out call: which `sidecar_fanout.py` and `review_panel.py` calls a shell command
executes, the jobs file and out dir each names, the inputs that jobs file asks for, and the exit codes a job ends
with. The calls are read from the hooks' one production of the code a command holds (`launch_segments`); the rest is
stdlib only."""
import functools
import json
import os
import re
import shlex
import sys
from collections import namedtuple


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



# Launcher exit codes, one vocabulary for every route. Reported by name,
# never renumbered; 9 is retired with the stall kill (a silent run appends a `stalled` journal row and keeps
# running), 5 and 14 are retired; a retired code is never reused. tools/job_runner.py returns them; sidecar_fanout.py reports them and moves a job past a
# pre-spawn refusal. A child's own status never passes through: a client may use any number for anything.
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
# does not move past a peak window), and 3, 4, 6, 7 and 8 need an override, a top-up, an install, a login or a
# repair on this row's route, which another listed row's route does not share.
PLAN_REFUSAL_EXITS = frozenset({3, 4, 6, 7, 8, USAGE_LIMIT_EXIT, ENDPOINT_DOWN_EXIT})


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


# The tools whose call is a fan-out over a jobs file.
FANOUT_SCRIPTS = ("sidecar_fanout.py", "review_panel.py")


def _hooks():
    """Make the hooks directory importable: the launches are read from its one production of a command's code."""
    hooks = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hooks')
    if hooks not in sys.path:
        sys.path.insert(0, hooks)


def launch_segments(command, cwd=None):
    """(body text, lexed segment, tokens, index) for each segment that runs a program or script word, in every shell
    body `command` runs (`hooks/_shell_lex.py` `walk`: the command, a substitution, `eval`, `bash -c`, a heredoc a
    shell reads). `tokens` are the segment's words as spelled and `index` the program or script word
    (`program_index`)."""
    _hooks()
    import _shell_lex
    for kind, text, segments, _depth in _shell_lex.walk(command or ""):
        if kind not in ("sh", "pwsh"):
            continue
        for seg in segments:
            tokens = [word.value for word in seg.words]
            index = program_index(tokens)
            if index is not None:
                yield text, seg, tokens, index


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


def fanout_calls(command, cwd=None):
    """[(script, args)] for each segment that runs a fan-out, in every body of the code `command` holds
    (`launch_segments`): script the tool's lowercase basename, args its own arguments as bash passes them (a word the
    walk does not hold keeps its text). Segments inside subshells, brace groups and if/while/until/for bodies count;
    reserved words, `NAME=value` and wrapper prefixes are stepped over. `bash -n` runs nothing. `cwd` is the directory
    the command runs in, for a `prepare` call's relative `--spec`/`--out`."""
    calls = []
    for _piece, _seg, segment, script_index in launch_segments(command, cwd):
        script = os.path.basename(segment[script_index].replace('\\', '/')).lower()
        if script in FANOUT_SCRIPTS:
            calls.append((script, segment[script_index + 1:]))
        elif _prepares(segment, script_index):
            launch = prepare_fanout_args(segment[script_index + 2:], cwd)
            if launch:
                calls.append(launch)
    return calls


def _prepares(segment, script_index):
    return (os.path.basename(segment[script_index].replace('\\', '/')).lower() == 'lens_briefs.py'
            and segment[script_index + 1:script_index + 2] == ['prepare'])


def prepare_fanout_args(args, cwd=None):
    """(tool, argv) of the fan-out a `lens_briefs.py prepare <args>` call launches, or None when it launches nothing:
    `--no-launch`, the native target, or a spec this reader cannot read. Its jobs file is the one `prepare` writes
    (`<out>/jobs_<prefix>.json`, or `<out>/jobs.json` for delegate mode), so every reader of a fan-out call reads
    the prepare call as the launch it makes; the `--fold-*` and `--ledger-*` flags the spec adds are not here.
    Explore and delegate runs are `sidecar_fanout.py` calls; every other mode is a `review_panel.py` run over the out
    dir.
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
        return 'sidecar_fanout.py', ['%s/jobs.json' % out.rstrip('/\\'), '--wait']
    jobs = '%s/jobs_%s.json' % (out.rstrip('/\\'), spec.get('prefix') or mode)
    if mode == 'explore':
        return 'sidecar_fanout.py', [jobs, '--wait']
    return 'review_panel.py', [jobs, '--out-dir', out, '--wait']


@functools.lru_cache(maxsize=None)
def _fanout_options():
    """(value options, flag options, every option) of the fan-out tools' parsers, read on first use. Non-launch
    options are in `every` only. Raises when the parser cannot be built: empty sets would parse every
    launch as no launch."""
    import review_panel  # lazy: a command that names no fan-out never loads the parsers
    import sidecar_fanout
    values, flags, every = set(), set(), set()
    for action in sidecar_fanout.build_parser()._actions + review_panel.build_parser()._actions:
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
    """(jobs value, --out-dir value or None) as written in a fan-out tool's argv, or None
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
