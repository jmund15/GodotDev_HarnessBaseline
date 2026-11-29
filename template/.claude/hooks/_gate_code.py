#!/usr/bin/env python3
"""The one owner of the code a gate run executes.

Two consumers read it, so the set is derived once, here, from the gate's own source:
- `hooks/run_call_router.py` imports `dependencies()` to decide whether a linked worktree's gate call runs the
  branch's own copy of the entrypoint;
- `scripts/TreeDigest.ps1`'s `Get-GateIdentity` runs this file as a CLI (`python3 _gate_code.py --root <checkout>
  [--project-root <repo>]`, one repo-relative path per line, exit 1 and no list when the set cannot be read) and hashes
  what it prints.

The set is every routed entrypoint, every code file their own `Join-Path` lines name (a dot-source or a launch,
`../hooks` and `../tools` included), a `.pin.ps1` folder filter, a `.claude/tools/` file's checkout-local imports
(transitively), the guards `StaticGuards.ps1` runs from its own table, the project's `gate_guards` guards, and this
file, which the gate launches to compute the set. Nothing here is a list of another layer's files: the graph is read
from the text at call time.

A file whose text the walk needs and cannot read answers `None`: the route then keeps main's copy and the identity is
unknown, which never matches. A file the set merely names (a guard, this module) is kept without a read, because a
branch that ADDS one holds it in its own tree while the reference tree used for the walk does not; a consumer that
hashes the set fails on it instead.
"""
import fnmatch
import json
import posixpath
import re
import sys
from pathlib import Path

SCRIPTS = '.claude/scripts/'
TOOLS = '.claude/tools/'
HOOKS = '.claude/hooks/'
SELF = HOOKS + '_gate_code.py'
ENTRYPOINTS = ('run_test_suite', 'verify', 'regression_gate', 'run_integration_batched')
CODE_SUFFIXES = ('.ps1', '.py', '.sh', '.js')
# A `Join-Path <$PSScriptRoot | a variable assigned it | (Split-Path that)> '<operand>'` load, a
# `Get-ChildItem -LiteralPath <that> -Filter '<pattern>'` folder load, and a Python file's imports.
JOIN = re.compile(r"Join-Path\s+(\([^)]*\)|\$[\w:]+)\s+'([^']+)'", re.I)
FILTER = re.compile(r"Get-ChildItem\s+-LiteralPath\s+(\$[\w:]+)[^\r\n]*-Filter\s+'([^']+)'", re.I)
ROOTED_VAR = re.compile(r"\$(\w+)\s*=\s*\$PSScriptRoot\b", re.I)
IMPORT = re.compile(r"^(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.M)
# A gate script's `[ordered]@{ name = '<file>.py' }` table (StaticGuards.ps1's guard table). Entries are joined to
# the hooks directory at run time, and only a bare `.py` name can be a guard file.
GUARD_TABLE = re.compile(r"\[ordered\]\s*@\{([^{}]*)\}", re.I | re.S)
GUARD_ENTRY = re.compile(r"(?m)^\s*[A-Za-z_]\w*\s*=\s*'([^'\\/:*?\"<>|\s]+\.py)'")
ADAPTATION = '.claude/skills/project_subsystems/adaptation.json'


def _dir(base, rooted):
    """The checkout-relative directory a path base names when it is the scripts directory's own form —
    `$PSScriptRoot`, a variable the text assigns it, or `(Split-Path <that>)` — else None."""
    if base.lower() == '$psscriptroot' or (base[:1] == '$' and ':' not in base and base[1:].lower() in rooted):
        return SCRIPTS
    parent = re.fullmatch(r"\(Split-Path\s+\$(\w+)\)", base, re.I)
    if parent and parent.group(1).lower() in rooted:
        return posixpath.dirname(SCRIPTS.rstrip('/')) + '/'
    return None


def _join(base, operand, rooted):
    """The checkout-relative path a `Join-Path <base> '<operand>'` names, else None."""
    directory = _dir(base, rooted)
    if directory is None:
        return None
    path = posixpath.normpath(directory + operand.replace('\\', '/'))
    return path if path.startswith('.claude/') else None


def static_guards(text):
    """The hook files a gate script's `[ordered]@{ name = '<file>.py' }` table runs (the guard table
    StaticGuards.ps1 hands to `Join-Path $Hooks`). Named, never read: see the module docstring."""
    return frozenset(HOOKS + name
                     for block in GUARD_TABLE.findall(text) for name in GUARD_ENTRY.findall(block))


def _project_guards(project_root):
    """The hook files the project's `gate_guards` table names, as StaticGuards.ps1 reads it (a bare `.py` name), or
    None when the table is present but cannot be read or parsed. An absent file or key names no guards."""
    path = Path(project_root) / ADAPTATION
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    try:
        table = json.loads(text).get('gate_guards') or {}
        if isinstance(table, str):
            table = json.loads(table)
    except (AttributeError, TypeError, ValueError):
        return None
    if not isinstance(table, dict):
        return None
    return tuple(HOOKS + name for name in table.values()
                 if isinstance(name, str) and name.endswith('.py') and posixpath.basename(name) == name)


def dependencies(root, project_root=None):
    """The checkout-relative paths of the gate code for the checkout at `root`, with the project guards named by
    `project_root`'s `gate_guards` table (default: `root`'s own). None when the walk cannot read a file it parses, or
    the table is unparseable."""
    root = Path(root)
    seen, todo = {SELF}, [SCRIPTS + name + '.ps1' for name in ENTRYPOINTS]
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        try:
            text = (root / rel).read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None
        seen.add(rel)
        if rel.endswith('.ps1'):
            rooted = {name.lower() for name in ROOTED_VAR.findall(text)} | {'psscriptroot'}
            for base, operand in JOIN.findall(text):
                joined = _join(base, operand, rooted)
                if joined and joined.endswith(CODE_SUFFIXES) and joined not in seen:
                    todo.append(joined)
            for base, pattern in FILTER.findall(text):
                directory = _dir(base, rooted)
                if directory is None:
                    continue
                for child in sorted((root / directory).glob('*')):
                    if child.is_file() and child.name.endswith(CODE_SUFFIXES) \
                            and fnmatch.fnmatch(child.name, pattern) and directory + child.name not in seen:
                        todo.append(directory + child.name)
            seen.update(static_guards(text))
        elif rel.startswith(TOOLS) and rel.endswith('.py'):
            for dotted in (first or second for first, second in IMPORT.findall(text)):
                name = dotted.split('.')[0] + '.py'
                for candidate in (posixpath.dirname(rel) + '/' + name, TOOLS + name, HOOKS + name):
                    if (root / candidate).is_file():
                        if candidate not in seen:
                            todo.append(candidate)
                        break
    guards = _project_guards(project_root if project_root is not None else root)
    if guards is None:
        return None
    return frozenset(seen | set(guards))


def _main(argv):
    options = {'--root': None, '--project-root': None}
    at = 0
    while at < len(argv):
        if argv[at] not in options or at + 1 >= len(argv):
            print('usage: _gate_code.py --root <checkout> [--project-root <repo>]', file=sys.stderr)
            return 2
        options[argv[at]] = argv[at + 1]
        at += 2
    if not options['--root']:
        print('usage: _gate_code.py --root <checkout> [--project-root <repo>]', file=sys.stderr)
        return 2
    deps = dependencies(options['--root'], options['--project-root'])
    if deps is None:
        print('gate code: a file the gate loads cannot be read, so the set is unknown', file=sys.stderr)
        return 1
    print('\n'.join(sorted(deps)))
    return 0


if __name__ == '__main__':
    sys.exit(_main(sys.argv[1:]))
