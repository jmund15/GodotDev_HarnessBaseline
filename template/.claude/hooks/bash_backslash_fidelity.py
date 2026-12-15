#!/usr/bin/env python3
r"""pre_bash_dispatch sub-hook: repair Bash client-shell fidelity.

An executing git/gh segment with a ref:path operand whose text before the colon holds a slash
(`origin/main:f`) gains `MSYS_NO_PATHCONV=1` before that invocation, unless already present. Git Bash
(measured 2026-11-15) turns only such an operand into a path list (`origin\main;f`); `HEAD:f`, `main:f`
and `:f` arrive intact and are left alone, because each rewrite costs a turn under auto mode, whose
classifier gives no verdict on a call a hook changed. A drive-style POSIX path in that segment (`/c/...`)
is rewritten to its native `C:/...` spelling first (`_win_path.drive_path`), because the prefix would stop
MSYS converting it too (`git -C /c/... show origin/main:f` failed "cannot change to"). A `git push`
segment is left alone: its colon operands are refspecs, not ref:path operands, and need no prefix. Windows
drive paths, URLs and quoted mentions are excluded. This repair does not depend on the client-version
record and says nothing: the rewrite is already applied, so a note would change no action.

Measured on Claude Code 2.1.270, Git Bash, win32 (2026-09-14 and 2026-09-15), inside single quotes,
double quotes and quoted heredocs alike:
- a maximal backslash run NOT followed by `"` arrives as n - n//2 (a pair becomes one, three become
  two, a lone backslash survives), before every other ASCII punctuation mark, a letter, a digit,
  a space or a line end;
- a run followed by `"` arrives intact.
Doubling exactly the runs whose class collapses is the inverse. Doubling a run before `"` on that
client turns `\"` into `\\"`, which ends a double-quoted string early.

A later client may change either class, so the rewrite is gated on a per-client record rather than
applied unconditionally:

- The client version is the newest top-level `version` field in the last 64 KB of
  `transcript_path`. This hook is the only reader of it. The record lives at
  `.claude/cache/bash_backslash_fidelity.json` as `{"<version>|<sys.platform>": {"collapses": bool,
  "collapses_before_quote": bool, "observed": "YYYY-MM-DD"}}`, written only by
  `tools/bash_fidelity_probe.py`. A row missing either bool counts as unrecorded.
- A probe invocation is a command whose WHOLE text is `python3 <path>/bash_fidelity_probe.py <arg>
  <arg>`. It is never doubled (the probe must see what the client delivers). With a readable version
  it gains ` --client-version <version>`; without one it passes unchanged and the probe exits 2. A
  command that merely mentions the probe path is not a probe invocation. Executing the probe in any
  other command form is denied with its exact whole-command usage, before any rewrite.
  This floor guard protects the fidelity record.
- Any other Bash command containing `\\`:
    recorded -> `updatedInput` whose `command` doubles each run of a collapsing class; nothing when
                that changes no run;
    unrecorded key with a complete row on this platform -> the same repair from the row with the
                latest `observed` (client updates have kept the measured behavior), plus one advisory
                per client version and platform, machine-wide naming both versions and the probe command;
    unrecorded key with no such row, unreadable version or record -> no rewrite, one advisory per
                compaction window naming the version and the probe command.
- Any internal error: silent.

Scope: the `command` field of Bash only. Monitor's backslash behavior is unmeasured (an excluded
check, re-entered on the first Monitor command containing `\\`), and a `claude -p` child showed no
PreToolUse event on a Workflow call, so repair inside such a child is unverified.

Channel: hookSpecificOutput.updatedInput, permissionDecision: deny, or additionalContext.
Registered twice in pre_bash_dispatch.HOOKS: `--deny` (the probe deny alone) ahead of the reach observer, so no deny
follows the units the observer delivers, and `--rewrite` (the repair and its advisory) last, so an earlier deny wins
before it runs. With no flag it does both, for a standalone run.
Proofs: tests/test_bash_backslash_fidelity.py, tests/test_bash_fidelity_probe.py.
"""
import json
import os
import re
import sys

CLAUDE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECORD_ENV = "HARNESS_BASH_FIDELITY_RECORD"  # test-only override of the record path
TAIL_BYTES = 64 * 1024
BS = "\\"
PAIR = BS * 2
DQ = '"'
PROBE_COMMAND = "python3 .claude/tools/bash_fidelity_probe.py 'x" + PAIR + "y' 'x" + PAIR + DQ + "y'"
RUN_RE = re.compile(r"\\+")

# The version is appended to a shell command, so it must be a plain version token.
VERSION_RE = re.compile(r"[0-9A-Za-z._+-]{1,64}")

_PROBE_PATH = (r"(?:(?:[^\s'\"]*[/\\])?bash_fidelity_probe\.py"
               r"|'(?:[^']*[/\\])?bash_fidelity_probe\.py'"
               r"|\"(?:[^\"]*[/\\])?bash_fidelity_probe\.py\")")
_ONE_ARG = r"(?:'[^']*'|\"[^\"]*\"|[^\s'\"]+)"
PROBE_INVOCATION = re.compile(r"\A[ \t]*python3?[ \t]+" + _PROBE_PATH
                              + r"[ \t]+" + _ONE_ARG + r"[ \t]+" + _ONE_ARG + r"[ \t]*\Z")


def record_path():
    return os.environ.get(RECORD_ENV) or os.path.join(CLAUDE_DIR, "cache", "bash_backslash_fidelity.json")


def client_version(transcript_path):
    """Newest top-level `version` in the transcript tail, or None."""
    if not transcript_path:
        return None
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - TAIL_BYTES)
            fh.seek(start)
            data = fh.read()
    except OSError:
        return None
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]  # the first line of a mid-file tail is partial
    for raw in reversed(lines):
        raw = raw.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(row, dict):
            continue
        version = row.get("version")
        if isinstance(version, str) and VERSION_RE.fullmatch(version.strip()):
            return version.strip()
    return None


def _load_record():
    try:
        with open(record_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _rule(row):
    if not isinstance(row, dict):
        return None
    collapses, before_quote = row.get("collapses"), row.get("collapses_before_quote")
    if isinstance(collapses, bool) and isinstance(before_quote, bool):
        return collapses, before_quote
    return None


def lookup(key):
    """(collapses, collapses_before_quote) for `key`, or None when unrecorded, partial or unreadable."""
    return _rule(_load_record().get(key))


def newest_on_platform():
    """(version, rule) of the complete row on this platform with the latest `observed`, or None."""
    best = None
    for key, row in _load_record().items():
        version, _, platform = str(key).rpartition("|")
        rule = _rule(row)
        if platform != sys.platform or rule is None:
            continue
        rank = (str(row.get("observed") or ""), version)
        if best is None or rank > best[0]:
            best = (rank, version, rule)
    return (best[1], best[2]) if best else None


def is_probe_invocation(command):
    return bool(PROBE_INVOCATION.match(command))


def executes_probe(command):
    from _git_commit import segments, executable_text, _tokens
    for segment in segments(executable_text(command)):
        words = _tokens(segment)
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            words.pop(0)
        if not words or not re.fullmatch(r"python(?:[0-9]+(?:\.[0-9]+)*)?(?:\.exe)?",
                                        words.pop(0).replace(BS, '/').rsplit('/', 1)[-1]):
            continue
        while words and words[0].startswith('-') and words[0] != '-':
            option = words.pop(0)
            if option in ('-c', '-m', '--help', '--version'):
                words = []
                break
            if option in ('-W', '-X') and words:
                words.pop(0)
        if words and words[0] == '--':
            words.pop(0)
        if words and re.fullmatch(_PROBE_PATH, words[0]):
            return True
    return False


def repair(command, collapses, before_quote):
    """Double each maximal backslash run whose class collapses on this client."""
    def sub(match):
        quoted = command[match.end():match.end() + 1] == DQ
        return match.group(0) * 2 if (before_quote if quoted else collapses) else match.group(0)
    return RUN_RE.sub(sub, command)


def _fire_once(payload, key):
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import _hook_state
        return _hook_state.fire_once_machine(key.replace("|", ":"))
    except Exception:
        return True


def advisory(version):
    return ("[bash-fidelity] This Bash command carries `%s`, but client %s on %s has no complete backslash-fidelity "
            "record, so it ran unrepaired and each `%s` may have reached bash as `%s`. Record this client once "
            "with the whole command: %s"
            % (PAIR, version or "(version unreadable)", sys.platform, PAIR, BS, PROBE_COMMAND))


def carried_advisory(version, from_version):
    return ("[bash-fidelity] Client %s on %s has no backslash-fidelity record, so this Bash command was repaired "
            "with the newest record on this platform (client %s). Record this client once with the whole "
            "command: %s" % (version, sys.platform, from_version, PROBE_COMMAND))


def _backslash_output(payload):
    """The hookSpecificOutput dict to emit, or None."""
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None

    if is_probe_invocation(command):
        version = client_version(payload.get("transcript_path"))
        if not version:
            return None
        return {"hookEventName": "PreToolUse",
                "updatedInput": dict(tool_input, command=command.rstrip() + " --client-version " + version)}

    if PAIR not in command:
        return None
    version = client_version(payload.get("transcript_path"))
    key = "%s|%s" % (version or "unknown", sys.platform)
    rule = lookup(key) if version else None
    if rule is not None:
        repaired = repair(command, *rule)
        if repaired == command:
            return None
        return {"hookEventName": "PreToolUse", "updatedInput": dict(tool_input, command=repaired)}
    carried = newest_on_platform() if version else None
    out = {"hookEventName": "PreToolUse"}
    if carried is not None:
        repaired = repair(command, *carried[1])
        if repaired != command:
            out["updatedInput"] = dict(tool_input, command=repaired)
    if _fire_once(payload, key):
        out["additionalContext"] = carried_advisory(version, carried[0]) if carried else advisory(version)
    return out if len(out) > 1 else None


_COLON_OPERAND = re.compile(r'^(?![A-Za-z]:[/\\])[^:\s]*/[^:\s]*:(?!//)[^\s]+$')
_DRIVE = re.compile(r'^/[A-Za-z](?:/|\Z)')


def _drive_start(value):
    """Where a Git Bash drive path begins in `value`, or -1: at its start, after an option's `=`, or after git's
    attached `-C`. A shell assignment (`FOO=/c/x`) is not passed to the program and is not converted."""
    if _DRIVE.match(value):
        return 0
    if value.startswith("-C") and _DRIVE.match(value[2:]):
        return 2
    eq = value.find("=")
    if value.startswith("-") and eq >= 0 and _DRIVE.match(value[eq + 1:]):
        return eq + 1
    return -1


def _drive_raw(raw, value, start):
    """`raw` with the drive path at `value[start:]` in its native `C:/...` spelling, quotes kept."""
    from _win_path import drive_path
    path = value[start:]
    native = drive_path(path)
    if native == path:
        return raw
    prefix = value[:start]
    at = raw.find(prefix) if prefix else 0
    if at < 0:
        return raw
    at += len(prefix)
    while at < len(raw) and raw[at] in "'\"":
        at += 1
    if raw.startswith(path, at):
        return raw[:at] + native + raw[at + len(path):]
    match = re.match(r"/([A-Za-z])(?=/|['\"]|\Z)", raw[at:])
    if match:
        return raw[:at] + match.group(1).upper() + ":" + raw[at + 2:]
    return raw


def evaluate(payload, part="all"):
    """Repair colon operands before applying the client-specific backslash repair. `part` is `"deny"` (only the probe
    deny), `"rewrite"` (everything but it) or `"all"`: the dispatcher runs the deny ahead of the reach observer, which
    records the units it delivers, and the rewrite after it."""
    from _git_commit import segments, executable_text, git_invocation, join_continuations, _tokens
    from _shell_lex import lex
    if not isinstance(payload, dict) or payload.get('tool_name') != 'Bash':
        return None
    tool_input = payload.get('tool_input') or {}
    command = tool_input.get('command')
    if not isinstance(command, str):
        return None
    if part != "rewrite" and not is_probe_invocation(command) and executes_probe(command):
        return {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                'permissionDecisionReason': '[bash-fidelity] The probe must be the whole command '
                '(tools/bash_fidelity_probe.py usage); otherwise the hook can corrupt its measurement. '
                'Run exactly: ' + PROBE_COMMAND}
    if part == "deny":
        return None
    replacements, edits, cursor = [], [], 0
    text = executable_text(command)
    joined = join_continuations(command)
    for segment in segments(text):
        at = joined.find(segment, cursor)
        if at < 0:
            continue
        cursor = at + len(segment)
        words = _tokens(segment)
        inline = []
        while words and '=' in words[0] and not words[0].startswith('-'):
            inline.append(words.pop(0))
        if not words or words[0].replace('\\', '/').rsplit('/', 1)[-1] not in ('git', 'git.exe', 'gh', 'gh.exe'):
            continue
        if not any(not word.startswith('-') and '=' not in word and _COLON_OPERAND.match(word)
                   for word in words[1:]):
            continue
        if 'MSYS_NO_PATHCONV=1' in inline or not (text == command or joined.count(segment) == 1):
            continue
        program = words[0].replace('\\', '/').rsplit('/', 1)[-1].lower().removesuffix('.exe')
        if program == 'git':
            parsed = git_invocation(segment)
            if parsed and parsed[0] and parsed[0][0] == 'push':
                continue  # push refspecs are not ref:path operands and need no prefix
        for word in (w for seg in lex(segment) for w in seg.words):
            pos = _drive_start(word.value)
            if pos < 0:
                continue
            new_raw = _drive_raw(word.raw, word.value, pos)
            if new_raw != word.raw:
                edits.append((at + word.start, at + word.end, new_raw))
        replacements.append(at)
    prefixed = bool(replacements)
    if prefixed:
        changes = edits + [(start, start, 'MSYS_NO_PATHCONV=1 ') for start in replacements]
        for start, end, raw in sorted(changes, key=lambda change: change[0], reverse=True):
            command = command[:start] + raw + command[end:]
        payload = dict(payload, tool_input=dict(tool_input, command=command))
    out = _backslash_output(payload)
    if not prefixed:
        return out
    out = out or {'hookEventName': 'PreToolUse'}
    out.setdefault('updatedInput', dict(tool_input, command=command))
    return out


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    try:
        out = evaluate(payload, {"--deny": "deny", "--rewrite": "rewrite"}.get(sys.argv[1] if sys.argv[1:] else "", "all"))
        if out:
            sys.stdout.write(json.dumps({"hookSpecificOutput": out}))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
