"""Required inputs need captured, successfully paired reads, not mentions or adjacent results.

Non-reads and not-found attempts are VOID; genuine reads and retries survive unrelated errors.
The captured blocks and their provenance live in test_review_result.
"""
import json
import os
import sys
import tempfile
from unittest.mock import patch

# Resolve tools/ from THIS file, not from an absolute path: a committed test pinned to one
# machine's checkout passes only there, which is the same class of defect it is testing for.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), 'tools'))
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

import void_check

TMP = tempfile.mkdtemp(prefix='void_check_engagement_')

from test_review_result import captured_events, captured_mention

ROOT = os.path.join(TMP, 't1-luna-max').replace('\\', '/')
REQ = ['.claude/stress-test/T1-addon-survey.md']
BASE = 'T1-addon-survey.md'
TARGET = f'{ROOT}/{REQ[0]}'


def w(name, records):
    p = os.path.join(TMP, name)
    with open(p, 'w', encoding='utf-8') as fh:
        for r in records:
            fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
    return p


def call_result(tool='Read', *, error=False, cid='s0'):
    given = {'file_path': TARGET} if tool == 'Read' else {
        'command': f"{'cat' if tool == 'Bash' else 'Get-Content'} '{TARGET}'"}
    return captured_events(tool, given, error=error, cid=cid)


def nearby_error():
    return captured_events('Read', {'file_path': f'{ROOT}/other.md'}, error=True, cid='unrelated')


CASES = []
for label, tool, given in (
        ('Write is not a read', 'Write', {'file_path': TARGET, 'content': 'x'}),
        ('Edit is not a read', 'Edit', {'file_path': TARGET, 'old_string': 'a', 'new_string': 'b'}),
        ('shell redirect is not a read', 'Bash', {'command': f"echo x > '{TARGET}'"}),
        ('printf path mention is not a read', 'Bash', {'command': f"printf '%s' '{TARGET}'"}),
        ('test -f is not a read', 'Bash', {'command': f"test -f '{TARGET}'"}),
        ('unknown shell form is not a read', 'Bash', {'command': f"unknown-reader '{TARGET}'"})):
    CASES.append((label, 'VOID', w(f'{len(CASES)}.jsonl', captured_events(tool, given)), 'no successful read'))
CASES.append(('prose-only mention', 'VOID',
              w('prose.jsonl', [captured_mention(TARGET)]), 'no parseable call record'))
CASES.append(('no parseable call record', 'VOID',
              w('flat.txt', [f'{ROOT} Read {TARGET} -> source']), 'no parseable call record'))
CASES.append(('never referenced', 'VOID',
              w('never.jsonl', [captured_mention(f'continuing in {ROOT}')]), 'no parseable call record'))
for tool in ('Read', 'Bash', 'PowerShell'):
    CASES.append((f'{tool}: every read not-found', 'VOID',
                  w(f'failed-{tool}.jsonl', call_result(tool, error=True) + [captured_mention(TARGET)]),
                  'no successful read'))
    failed = call_result(tool, error=True, cid='failed')
    ok = call_result(tool, cid='ok')
    other = nearby_error()
    # Unrelated failed result is adjacent to the successful call, not paired to it.
    for label, events in ((f'{tool}: successful read', [other[0]] + ok + [other[1]]),
                          (f'{tool}: failed then retry', failed + [other[0]] + ok + [other[1]])):
        CASES.append((label, 'VALID', w(f'{len(CASES)}.jsonl', events), 'successful reads'))
# Naming a same-basename file elsewhere must not satisfy the full required path.
CASES.append(('wrong same-basename path', 'VOID',
              w('wrong.jsonl', captured_events('Read', {'file_path': f'{ROOT}/other/{BASE}'})),
              'no successful read'))

EXTERNAL = os.path.join(TMP, 'input.md').replace('\\', '/')
MSYS_EXTERNAL = '/' + EXTERNAL[0] + EXTERNAL[2:] if EXTERNAL[1:2] == ':' else EXTERNAL
for tool, given in (('Read', {'file_path': EXTERNAL}),
                    ('Bash', {'command': f"cat '{EXTERNAL}'"})):
    CASES.append((f'{tool}: external MSYS required path', 'VALID',
                  w(f'external-{tool}.jsonl', captured_events(tool, given) + [captured_mention(ROOT)]),
                  'successful reads', [MSYS_EXTERNAL]))
CASES.append(('cd && cat reads both operands', 'VALID',
              w('chain.jsonl', captured_events('Bash', {'command': f"cd '{ROOT}' && cat '{REQ[0]}' && cat other.md"})),
              'successful reads'))

CASES.append(('no required files: parsed shell call', 'VALID',
              w('no-required.jsonl', captured_events('Bash', {'command': f"cd '{ROOT}'; sed -n '1,30p' src/a.cs"})),
              'engaged its own root', []))
CASES.append(('no required files: prose is not a call', 'VOID',
              w('no-required-prose.jsonl', [captured_mention(ROOT)]), 'no parseable call record', []))

# Sibling roots are whole hyphenated tokens: a model name with more hyphens (an engine alias) must not
# read its own root's prefix as a sibling, and a real sibling with such a name must still be caught.
def rooted(leaf):
    return os.path.join(TMP, leaf).replace('\\', '/')


def own_call(root):
    return captured_events('Bash', {'command': f"cd '{root}'; sed -n '1,30p' src/a.cs"})


ENGINE = rooted('t12-inkling-local-engine-192k-r1')
RERUN = rooted('t9-luna-low-r2')
SIBLING_CASES = [
    ('hyphenated model: own root only', 'VALID', ENGINE,
     w('sib-own.jsonl', own_call(ENGINE) + [captured_mention(f'{ENGINE}/notes.md')] * 3), 'engaged its own root'),
    ('hyphenated model: real sibling dominates', 'VOID', ENGINE,
     w('sib-real.jsonl', own_call(ENGINE) + [captured_mention(rooted('t12-inkling-local-engine-192k-r2'))] * 3),
     "'t12-inkling-local-engine-192k-r2'"),
    ('hyphenated model: shorter-named sibling dominates', 'VOID', ENGINE,
     w('sib-short.jsonl', own_call(ENGINE) + [captured_mention(rooted('t12-inkling-local-r1'))] * 3),
     "'t12-inkling-local-r1'"),
    ('rerun root: own root only', 'VALID', RERUN,
     w('sib-rerun.jsonl', own_call(RERUN) + [captured_mention(f'{RERUN}/a.md')] * 3), 'engaged its own root'),
]

fails = 0
for label, want, root, path, detail in SIBLING_CASES:
    got, reason = void_check.engagement(path, root, required=[])
    ok = got == want and detail in reason
    fails += not ok
    print("%-38s want=%-5s got=%-5s %s  | %s" % (label, want, got, "OK " if ok else "FAIL", reason))
CASES_RUN = len(SIBLING_CASES)

for case in CASES:
    label, want, path, detail = case[:4]
    got, reason = void_check.engagement(path, ROOT, required=case[4] if len(case) > 4 else REQ)
    ok = got == want and detail in reason
    fails += not ok
    print("%-38s want=%-5s got=%-5s %s  | %s"
          % (label, want, got, "OK " if ok else "FAIL", reason))

runner = os.path.join(TMP, 'fake_runner.py')
count = os.path.join(TMP, 'count')
with open(runner, 'w', encoding='utf-8', newline='\n') as fh:
    fh.write("import os, sys\n"
             "path = os.environ['VC_COUNT']\n"
             "n = int(open(path).read()) + 1 if os.path.exists(path) else 1\n"
             "open(path, 'w').write(str(n))\n"
             "if n == 1:\n"
             "    sys.stderr.write('REFUSED memory headroom')\n"
             "    sys.exit(12)\n"
             "open(sys.argv[sys.argv.index('-R') + 1], 'w').write(\n"
             "    '{\"exitCode\":0,\"servedModel\":\"probe-model\"}')\n")
with patch.dict(os.environ, {'LAUNCH_MIN_COMMIT_GIB': '0', 'LAUNCH_MIN_PHYSICAL_GIB': '0',
                             'VC_COUNT': count}), \
        patch.object(void_check.sidecar_launch, 'RUNNER', runner):
    got, reason = void_check.preflight('probe-plan', 'probe-model')
with open(count, encoding='utf-8') as fh:
    attempts = fh.read()
ok = got == 'VALID' and attempts == '2'
fails += not ok
print('memory refusal preflight retries: want=VALID/2 got=%s/%s %s | %s'
      % (got, attempts, 'OK' if ok else 'FAIL', reason))

print("\n%d/%d passed" % (len(CASES) + CASES_RUN + 1 - fails, len(CASES) + CASES_RUN + 1))
sys.exit(1 if fails else 0)
