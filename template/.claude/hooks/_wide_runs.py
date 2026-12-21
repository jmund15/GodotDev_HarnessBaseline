#!/usr/bin/env python3
"""One classifier for wide test runs, shared by the dispatch check and the Bash guard.

`gate_cadence.wide` in the adaptation files holds one row per wide runner: an invocation regex, the
arguments that exempt it, an optional narrow rule, and an optional `hint` the deny prints as the form
to write instead (the data contract is `tools/gate_cadence.py`). This module reads
that table and answers two questions:

    classify(command, cwd, root) -> [{"runner": matched invocation, "reason": why wide}]
    gate_caller(payload, environ, table) -> bool

`classify` matches the INVOCATION, never the noun (`rules/harness_tooling.md`): a row's regex is
anchored at a shell segment's executable word, so `grep`, `cat`, `git show` or a bare name in prose
never match. Its reach: the code the command holds (`_shell_code`: shell segments, every body they run, a script the
command writes and runs, Python launches), each body from its own directory, each word as bash passes it where the
walk holds its value, a `for` loop over held words once per word, Python `-c` and `.py` files (literal
`subprocess`/`os` process-call arguments only), and scripts on disk the command launches, to depth 2, each line read
by the lexer. A launched script is scanned only when no row matched its invocation: a row that matched owns the
verdict, so a runner script's own variable filter never reads as built at run time. Not seen: a command built at run
time, or a script chain deeper than the scan.

A malformed `wide` row fails `classify` closed: the rows' validation errors become the one wide result, so
the guard refuses every command until the data is fixed. A fault in another `gate_cadence` key is its own
reader's to report (`adaptation.py get gate_cadence`), so it never refuses a command here. A placeholder in the invocation (`<spec>:<line>`,
`<Class>`) satisfies a row's narrow form: a brief that prints the form for the reader to fill is not
ordering the wide run, while a row declaring no narrow form stays wide whatever its placeholders say.
A row's `operands` narrowing judges the arguments after the runner's own words: an operand is an argument that is
no flag, no lone `--` and no value of a flag in the row's `value_flags`; each operand must match the row's `allow`
regex, so a whole-spec operand written beside a narrow one is wide, unless an argument matches `free_under` (a grep
filter), which narrows the run whatever its operands. A flag outside `value_flags` takes no value, so the word after
an unlisted value flag reads as an operand and the run is refused. A row's `declared` narrowing reads one filter grammar, `FullyQualifiedName~<term>` or a bare term (a runner
with another filter syntax narrows by `requires`): the
filter argument named by `arg` is narrow when every included filter term names a unit a `decl` regex
finds in the files `glob` matches under the root, or matches an `admit` pattern. A
term that is a namespace prefix, ends in a trailing dot, or whose text is built at run time is wide, as
is a run with no filter argument.

`gate_caller` admits the root session (`in_delegate` false), a native job whose
payload `agent_type` is the gate kind's `agentType`, and a sidecar whose `CLAUDE_CODE_SIDECAR_KIND` is
`gate`. That `agentType` is read from `guards/tool_profiles.json`'s gate row; a native job is refused
when the table or the row is absent, never admitted on a copy of the name. Every other caller, an unknown
type included, is refused.
"""
import glob as globmod
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, ".claude", "tools"))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import adaptation  # noqa: E402
import gate_cadence  # noqa: E402
from _checkout_root import nearest_checkout  # noqa: E402
from _shell_walk import resolve_cd  # noqa: E402
from _shell_lex import (OPAQUE_WRAPPERS, Loop, command_index, is_python, lex, nodes, parse,  # noqa: E402
                        python_commands, walk)
from _shell_walk import literal_word  # noqa: E402
import _shell_code  # noqa: E402
import _shell_writes  # noqa: E402
from _prompt_provenance import in_delegate  # noqa: E402

CHDIRS = {"cd", "pushd", "set-location", "sl"}

SCAN_DEPTH, MAX_SCRIPT_BYTES = 2, 300_000
POWERSHELLS = ("pwsh", "powershell")
INTERPRETERS = ("bash", "sh", "zsh", "node")  # a Python spelling is `is_python`'s
LAUNCHER_RE = re.compile(r"\b(pwsh|powershell|python3?|bash|Start-Process|subprocess|Popen)\b|&\s|^\s*\.?[/\\]", re.I)
PRINTED_OPEN = re.compile(r"(?:=|\b(?:write-host|write-output|write-warning|write-error|echo|printf))\s*$", re.I)
RUNTIME_FILTER_RE = re.compile(r"[$`{%]")
# A placeholder is one word in angle brackets (`<spec>`, `<desktop|phone>`); a shell redirect
# (`< in > out`) has spaces inside and must still classify as the run it is.
PLACEHOLDER_RE = re.compile(r"<[A-Za-z][^<>\s]{0,119}>")
FILTER_TERM_RE = re.compile(r"([A-Za-z]+)\s*(!~|!=|~|=)\s*([^|&()]+)")
DECLARED_CACHE: dict = {}
GATE_KIND = "gate"


def _base(word):
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _compile_rows(wide):
    rows = []
    for row in wide:
        try:
            runner = re.compile(row["runner"])
        except (re.error, KeyError, TypeError):
            continue
        narrow = row.get("narrow")
        requires, declared, operands = None, None, None
        if isinstance(narrow, dict):
            if "requires" in narrow:
                requires = [re.compile(pattern) for pattern in narrow["requires"]]
            if "operands" in narrow:
                operands = _compile_operands(narrow["operands"])
            if "declared" in narrow:
                declared = _compile_declared(narrow["declared"])
        rows.append({"runner": runner,
                     "exempt": [re.compile(pattern) for pattern in row.get("exempt") or []],
                     "requires": requires,
                     "operands": operands,
                     "declared": declared,
                     "narrowed": isinstance(narrow, dict),
                     "hint": row.get("hint") or ""})
    return rows


def _compile_operands(operands):
    try:
        free = operands.get("free_under")
        return {"value_flags": set(operands["value_flags"]),
                "allow": re.compile(operands["allow"]),
                "free": re.compile(free) if free else None}
    except (re.error, KeyError, TypeError, AttributeError):
        return None


def _compile_declared(declared):
    try:
        return {"arg": declared["arg"],
                "glob": declared["glob"],
                "decl": [re.compile(pattern) for pattern in declared["decl"]],
                "admit": [re.compile(pattern) for pattern in declared.get("admit") or []]}
    except (re.error, KeyError, TypeError):
        return None


def _declared_names(root, pattern, decl, reads=None):
    """Every unit name the `decl` regexes capture across the files `pattern` matches under `root`. The matched file
    paths are appended to `reads` when one is passed, so a caller that caches the verdict stamps the files it read."""
    key = (root, pattern, tuple(regex.pattern for regex in decl))
    if key in DECLARED_CACHE:
        names, paths = DECLARED_CACHE[key]
    else:
        names, paths = set(), []
        for path in globmod.glob(os.path.join(root, pattern), recursive=True):
            if not os.path.isfile(path):
                continue
            paths.append(path)
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            for regex in decl:
                names.update(match.group(1) for match in regex.finditer(text) if match.group(1))
        DECLARED_CACHE[key] = (names, paths)
    if reads is not None:
        reads.extend(paths)
    return names


def _arg_values(args, flag):
    """The values given to the parameter `flag` (`-Filter x`, `-Filter:x`, `--filter x`, `--filter=x`)."""
    target = flag.lstrip("-/").lower()
    values, index = [], 0
    while index < len(args):
        word = args[index]
        token = word.lstrip("-/")
        if word[:1] in "-/" and token:
            name, sep, inline = token.partition(":")
            if not sep:
                name, sep, inline = token.partition("=")
            if name.lower() == target:
                if sep:
                    values.append(inline.strip())
                    index += 1
                    continue
                following = args[index + 1].strip() if index + 1 < len(args) else ""
                if following[:1] in "-/" and following:
                    values.append("")
                else:
                    values.append(following)
                index += 2
                continue
        index += 1
    return values


def _filter_value_reason(value, names, admit):
    """Why this filter value is wide, or None when every included term names a declared unit."""
    if RUNTIME_FILTER_RE.search(value):
        return "its text is built at run time"
    terms = [(prop, value_) for prop, op, value_ in FILTER_TERM_RE.findall(value) if op in ("~", "=")]
    bare = value.strip().strip("'\"")
    if not terms and bare and not re.search(r"[~=!|&()\s]", bare):
        # A bare value is the runner's shorthand for `FullyQualifiedName~<value>`.
        terms = [("FullyQualifiedName", bare)]
    if not terms:
        return "it has no `FullyQualifiedName` filter term"
    for prop, raw in terms:
        term = raw.strip().strip("'\"")
        if prop.lower() != "fullyqualifiedname":
            return "`%s` selects by member name, not by test class" % prop
        if any(regex.search(term) for regex in admit):
            continue
        if term.endswith("."):
            return "`%s` ends in a trailing dot" % term
        parts = term.split(".")
        if len(parts) == 1 and term in names:
            continue
        if len(parts) > 1 and (parts[-1] in names or parts[-2] in names):
            continue
        return "`%s` is a namespace or tier, not a test class or method" % term
    return None


def _declared_wide_reason(declared, args, root, cwd=None, reads=None):
    """Why this declared-narrow invocation is wide, or None when every filter value narrows it. Units
    are read from the root and from the checkout the command runs in: a RED-first test class exists
    only in the worktree that wrote it."""
    values = _arg_values(args, declared["arg"])
    if not values:
        return "it carries no `%s` filter" % declared["arg"]
    names = set(_declared_names(root, declared["glob"], declared["decl"], reads))
    checkout = nearest_checkout(cwd) if cwd else None
    if checkout and os.path.normcase(checkout) != os.path.normcase(os.path.abspath(root)):
        names |= _declared_names(checkout, declared["glob"], declared["decl"], reads)
    for value in values:
        reason = _filter_value_reason(value, names, declared["admit"])
        if reason:
            return reason
    return None


def _operands(args, value_flags):
    """The operands among the arguments after the runner's own words: not a flag, not the value after a flag in
    `value_flags` (`--project desktop`), not a lone `--`. A flag outside `value_flags` takes no value, so the word after
    it is an operand and a runner with an unlisted value flag is refused, never admitted."""
    found, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--":
            continue
        elif arg.startswith("-") and len(arg) > 1:
            skip = arg in value_flags
        else:
            found.append(arg)
    return found


def _operand_wide_reason(operands, text, match, args):
    """Why these operands are wide, or None. `args` excludes the executable; the runner's own words (`npm run
    <script>`) come off its front first."""
    args = args[len(text[:match.end()].split()) - 1:]
    if operands["free"] is not None and any(operands["free"].search(arg) for arg in args):
        return None
    found = _operands(args, operands["value_flags"])
    if not found:
        return "it names no scenario to run"
    for operand in found:
        if not operands["allow"].search(operand):
            return "`%s` selects more than one scenario" % operand
    return None


def _wide(row, text, match, reason):
    """One wide result, carrying the row's `hint` when it authored one."""
    if row["hint"]:
        reason += ". Narrow it: %s" % row["hint"].rstrip(".")
    return {"runner": text[:match.end()].strip(), "reason": reason}


NARROW = {}


def _match(rows, text, args, root, written=None, cwd=None, reads=None):
    """The wide result of the first row this invocation matches; `NARROW` when that row judges it
    narrow or exempt; None when no row matches. `written` is the invocation as the brief wrote it,
    when `text` was rebuilt from shell tokens (which drop an unshellable `<...>`)."""
    for row in rows:
        match = row["runner"].match(text)
        if not match:
            continue
        if any(pattern.search(arg) for pattern in row["exempt"] for arg in args):
            return NARROW
        # A brief prints a narrow row's form with a placeholder standing for the value
        # (`<runner> <spec>:<line> --project=<name>`): the form to fill,
        # not an order. Only a row that declares a narrow form can be satisfied this way.
        if row["narrowed"] and PLACEHOLDER_RE.search(written if written is not None else text):
            return NARROW
        if row["requires"] is not None:
            if not all(any(pattern.search(arg) for arg in args) for pattern in row["requires"]):
                return _wide(row, text, match, "its arguments do not match the row's narrow `requires`")
            if row["operands"] is None:
                return NARROW
        if row["operands"] is not None:
            reason = _operand_wide_reason(row["operands"], text, match, args)
            if reason is None:
                return NARROW
            return _wide(row, text, match, reason)
        if row["declared"] is not None:
            reason = _declared_wide_reason(row["declared"], args, root, cwd, reads)
            if reason is None:
                return NARROW
            return _wide(row, text, match, reason)
        if row["narrowed"]:
            return _wide(row, text, match, "the row's narrow rule could not be read")
        return _wide(row, text, match, "the gate cadence declares no narrow form for it")
    return None


def _logical_lines(text):
    pending = ""
    for line in text.splitlines():
        stripped = line.rstrip()
        if stripped.endswith(("\\", "`")):
            pending += stripped[:-1] + " "
            continue
        yield pending + line
        pending = ""
    if pending:
        yield pending


def _words(line):
    return [word.strip("\"'") for word in re.findall(r"\"[^\"]*\"|'[^']*'|[^\s,\[\]()]+", line)]


def _in_printed_string(text):
    """True when `text` ends inside a quote that opened as a value or a print argument, so a runner
    name after it is printed text rather than a run."""
    quote, opened = None, 0
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote, opened = char, index
    return quote is not None and bool(PRINTED_OPEN.search(text[:opened]))


def _python_runs(text, cwd, root, rows, depth, reads=None):
    """Inspect the commands the program launches (`_shell_lex.python_commands`), not its other strings."""
    for command in python_commands(text):
        yield from _command_runs(command, cwd, root, rows, depth + 1, reads)


def _file_runs(path, cwd, root, rows, depth, reads=None):
    """Wide runs inside a script file the command executes. Each place the script was looked for is appended to `reads`,
    found or not, so a caller that caches the verdict sees the script appear, change or go."""
    for base in (cwd, root):
        full = os.path.normpath(os.path.join(base, path))
        if reads is not None:
            reads.append(full)
        if os.path.isfile(full):
            break
    else:
        return
    rel = full.replace("\\", "/")
    if "/.claude/tests/" in rel or rel.endswith(".md") or os.path.getsize(full) > MAX_SCRIPT_BYTES:
        return
    try:
        with open(full, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return
    if full.lower().endswith(".py"):
        yield from _python_runs(text, cwd, root, rows, depth, reads)
        return
    if full.lower().endswith(".ps1"):
        text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    for line in _logical_lines(text):
        if line.lstrip().startswith(("#", "//", "REM ")):
            continue
        found = list(_command_runs(line, cwd, root, rows, depth + 1, reads, "pwsh" if full.lower().endswith(".ps1") else None))
        yield from found
        if found:
            continue
        for row in rows:
            match = row["runner"].search(line)
            if not match:
                continue
            prefix = line[:match.start()]
            if not LAUNCHER_RE.search(prefix) or _in_printed_string(prefix):
                continue
            hit = _match(rows, line[match.start():], _words(line[match.start():])[1:], root, cwd=cwd, reads=reads)
            if hit and hit is not NARROW:
                yield hit


def _loop_words(text, kind, values):
    """{segment start: [(name, [word, ...])]} for each segment inside a `for NAME in WORDS` loop of `text` whose words
    are each one word the walk holds (a loop over an unheld expansion, a glob or the positional parameters is no list
    here). A body with no `values` (`_bodies`) holds no list."""
    tree = parse(text, kind).tree if values is not None else None
    found = {}
    for node in nodes(tree) if tree is not None else ():
        if not isinstance(node, Loop) or node.kind != "for" or not node.segments:
            continue
        words = node.segments[0].words
        if len(words) < 3 or words[0].value != "for" or words[2].value != "in":
            continue
        state = values.at(node.segments[0].start)
        listed = [literal_word(word, state) for word in words[3:]]
        if None in listed:
            continue
        for seg in node.segments[1:]:
            found.setdefault(seg.start, []).append((words[1].value, listed))
    return found


def _readings(segment, values, bindings):
    """Each reading of `segment`'s words one pass of its enclosing literal loops gives: a word as bash passes it where
    the walk holds its value (the loop names bound to that pass's word), else as spelled. With no `values` every word
    is read as spelled."""
    if values is None:
        return [[word.value for word in segment.words]]
    state = values.at(segment.start)
    passes = [{}]
    for name, listed in bindings:
        passes = [dict(done, **{name: word}) for done in passes for word in listed]
    return [[word.value if (reading := literal_word(word, dict(state, **bound))) is None else reading
             for word in segment.words] for bound in passes]


def _bodies(command, cwd, kind, held):
    """(kind, text, directory, values) for each shell body `command` runs. With `held`, `command` is the call's own
    text, and its bodies are the code it holds (`_shell_code`), each from the directory it starts in with the values
    the walk holds there. Without it, `command` is a script's line read from disk or a command a Python program
    launches: no code the call holds, so its inline bodies are read by the lexer (`_shell_lex.walk`), from `cwd`, with
    no values, and a long script builds no reading per line."""
    if held:
        for piece in _shell_code.pieces(command, cwd, kind):
            if piece.kind in _shell_code._SHELL_KINDS:
                yield piece.kind, piece.text, piece.base or cwd, piece.values
        return
    for body_kind, text, _segments, _depth in walk(command, kind):
        yield body_kind, text, cwd, None


def _program(exe, word, args):
    """(source, program) the interpreter `word` (base name `exe`) runs over `args`: `_shell_writes._program_source`'s
    "inline", "script", "stdin" or "module", so `python3 - "$F"` runs stdin with `$F` as its argument and
    `python3 -X utf8 run.py` runs `run.py`. An interpreter that table does not list runs its first non-option word."""
    if is_python(word) or exe in _shell_writes._FAMILY:
        return _shell_writes._program_source("python3" if is_python(word) else exe, args)
    script = next((arg for arg in args if not arg.startswith("-")), None)
    return ("script", script) if script else ("stdin", None)


def _command_runs(command, cwd, root, rows, depth=0, reads=None, kind=None, held=False):
    """Wide runs a shell command (or script text) starts. The call is read once by the one production of the code it
    holds (`_shell_code.walk`): the command's own segments and every body it runs (`bash -c`, `pwsh -Command`, `eval`,
    a substitution, a here-doc or pipe fed to a shell, a script the command writes and runs, a Python launch), so no
    spelling of the same run escapes it. Each body is read from the directory it starts in, a move inside it moves
    only that body, each word is read as bash passes it where the walk holds its value, and a segment inside a `for`
    loop over held words is read once per word. `kind` "pwsh" reads PowerShell text. `held` marks the call's own text
    (`_bodies`)."""
    if depth > SCAN_DEPTH:
        return
    for body_kind, text, here, values in _bodies(command, cwd, kind, held):
        loops = _loop_words(text, body_kind, values)
        for segment in lex(text, body_kind):
            for tokens in _readings(segment, values, loops.get(segment.start, ())):
                words = tokens[command_index(tokens, tuple(OPAQUE_WRAPPERS)):]
                if words and words[0] == "&" and len(words) > 1:
                    words = words[1:]
                if not words:
                    continue
                exe, args = _base(words[0]), words[1:]
                if exe.lower() in CHDIRS and args:
                    here = resolve_cd(here or os.getcwd(), args[0].strip("'\""))
                    continue
                hit = _match(rows, " ".join(words), args, root, written=text[segment.start:segment.end], cwd=here,
                             reads=reads)
                if hit is NARROW:
                    # The row that matched the invocation owns its verdict; its script is not re-judged.
                    continue
                if hit:
                    yield hit
                    continue
                lowered = [arg.lower() for arg in args]
                if exe in POWERSHELLS:
                    if "-file" in lowered and lowered.index("-file") + 1 < len(args):
                        yield from _file_runs(args[lowered.index("-file") + 1], here, root, rows, depth, reads)
                    continue
                if exe in INTERPRETERS or is_python(words[0]):
                    source, program = _program(exe, words[0], args)
                    if source == "inline" and program and is_python(words[0]):
                        yield from _python_runs(program, here, root, rows, depth, reads)
                    elif source == "script" and program:
                        yield from _file_runs(program, here, root, rows, depth, reads)
                    continue
                if exe.endswith((".sh", ".ps1", ".bash", ".cmd", ".bat")):
                    yield from _file_runs(words[0], here, root, rows, depth, reads)


def classify(command, cwd="", root=None, reads=None):
    """The wide runs `command` starts: [{"runner": <matched invocation>, "reason": <why wide>}]. A list passed as `reads`
    gets every script path the scan looked for to its depth (`_file_runs`), so a caller can stamp the files a verdict
    rests on."""
    root = os.path.abspath(os.fspath(root)) if root else ROOT
    data = adaptation.get(os.path.join(root, ".claude"), "gate_cadence")
    errors = gate_cadence.errors({"wide": data["wide"]} if "wide" in data else {})
    if errors:
        return [{"runner": "<gate_cadence>", "reason": "; ".join(errors)}]
    rows = _compile_rows(data.get("wide") or [])
    if not rows:
        return []
    found = []
    for run in _command_runs(command or "", cwd or os.getcwd(), root, rows, 0, reads, held=True):
        if run not in found:
            found.append(run)
    return found


def gate_agent_type(table=None):
    """The gate kind's `agentType` from the kinds table (`guards/tool_profiles.json`), or None.

    None means no table or no gate row, so a native job cannot be shown to be the gate: the caller refuses."""
    row = ((table or {}).get("kinds") or {}).get(GATE_KIND) or {}
    return str(row.get("agentType") or "").strip() or None


def gate_caller(payload, environ, table=None):
    """Is this caller allowed to start a wide run? Fail closed: only the three gate callers pass."""
    environ = environ or {}
    payload = payload or {}
    if str(environ.get("CLAUDE_CODE_SIDECAR") or "").strip():
        return str(environ.get("CLAUDE_CODE_SIDECAR_KIND") or "").strip().lower() == GATE_KIND
    if not in_delegate(payload, environ):
        return True
    gate_type = gate_agent_type(table)
    if gate_type is None:
        return False
    return str(payload.get("agent_type") or "").strip().lower() == gate_type
