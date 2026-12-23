"""Name the broken doc comments the last compile of a checkout reported.

usage: python3 .claude/scripts/doc_defects.py <checkout>

The one owner of which doc-comment warnings are defects: the gate, verify.ps1 and doc_warning_check.sh all read it.
It reads the diagnostics file the compiler writes beside its output, so a build that compiled nothing still answers from
the compile that made the assembly. The root csproj declares that file: `ErrorLog` names it (SARIF 2.1) and
`CustomAdditionalCompileOutputs` lists it, so a missing file makes the next build compile again. Run it after a build.

Prints DOCS=OK (exit 0); or DOCS=FAIL n=<defects>, one `FAILED_TEST=DocComment:<file>:<code>` per file and code, then
each defect's line (exit 1); or DOCS=UNREAD reason=<text> when the file is absent, unreadable or from a compile that
failed (exit 2).
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import url2pathname

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from cli_usage import usage  # noqa: E402

# Codes that mean "this doc comment is broken", not "this doc comment is missing". CS1591 (no doc on a public member) is
# deliberately absent: it would demand a /// on every public member.
CODES = frozenset(('CS1587', 'CS1574', 'CS1734', 'CS1570', 'CS1572', 'CS1711', 'CS0419'))
# Third-party source we do not author, and generated source whose edits are erased.
EXCLUDE = re.compile(r'examples_dd3d|debug_draw_3d')
# Where the compile writes, for a Godot project and for a plain .NET one.
DIAGNOSTICS = ('.godot/mono/temp/obj/Debug/doc_diagnostics.sarif', 'obj/Debug/doc_diagnostics.sarif')


class Unread(Exception):
    pass


def defects(checkout):
    """Sorted (relative path, line, column, code, message) of each defect the last compile reported."""
    checkout = Path(checkout).resolve()
    found = next((checkout / name for name in DIAGNOSTICS if (checkout / name).is_file()), None)
    if found is None:
        raise Unread('no compile wrote %s: build the checkout (dotnet build); a build that leaves none means its csproj '
                     'does not declare it (usage: doc_defects.py --help)' % (checkout / DIAGNOSTICS[0]).as_posix())
    try:
        results = [row for run in json.loads(found.read_text(encoding='utf-8-sig'))['runs'] for row in run['results']]
        # A compile that stopped on an error reported nothing for the code it never reached.
        if any(row.get('level') == 'error' and not row.get('suppressions') for row in results):
            raise Unread('the last compile failed (%s): fix the build, then read again' % found.as_posix())
        hits = set()
        for row in results:
            # A `#pragma warning disable` row stays in the file, marked suppressed; the build prints no such warning.
            if row.get('ruleId') not in CODES or row.get('suppressions'):
                continue
            place = row['locations'][0]['physicalLocation']
            path = url2pathname(urlsplit(place['artifactLocation']['uri']).path)
            path = os.path.relpath(path, checkout).replace('\\', '/')
            if not EXCLUDE.search(path):
                region = place['region']
                hits.add((path, region['startLine'], region['startColumn'], row['ruleId'], row['message']['text']))
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise Unread('%s is unreadable (%s: %s)' % (found.as_posix(), type(error).__name__, error)) from error
    return sorted(hits)


def main():
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('checkout')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        hits = defects(args.checkout)
    except Unread as error:
        print('DOCS=UNREAD reason=%s' % error)
        return 2
    if not hits:
        print('DOCS=OK')
        return 0
    print('DOCS=FAIL n=%d' % len(hits))
    for name in sorted({'DocComment:%s:%s' % (path, code) for path, _, _, code, _ in hits}):
        print('FAILED_TEST=' + name)
    for path, line, column, code, message in hits:
        print('%s(%d,%d): warning %s: %s' % (path, line, column, code, message))
    return 1


if __name__ == '__main__':
    sys.exit(main())
