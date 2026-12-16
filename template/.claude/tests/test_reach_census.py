"""Proof for tools/reach_census.py (misses, report, manifest, and the retired study subcommands' refusal), over
fixtures/reach_census/.

  reach_log.jsonl    observer rows: two delivered launches and one miss; reach_report.jsonl is their transcript (a
                     brief edited after the injection, and a window with an injection and no launch)
Each case calls the tool's functions in process; the CLI cases spawn it because the process is what they decide.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), 'tools')
FIXTURES = os.path.join(HERE, 'fixtures', 'reach_census')
sys.path.insert(0, TOOLS)
import reach_census as rc  # noqa: E402

SINCE, UNTIL = '2026-10-06', '2026-11-05'


class Suite:
    def __init__(self):
        self.failures, self.count = [], 0

    def check(self, ok, label, detail=''):
        self.count += 1
        print('%-4s %s' % ('ok' if ok else 'FAIL', label))
        if not ok:
            self.failures.append(label + (': ' + detail if detail else ''))

    def guard(self, name, fn):
        try:
            fn()
        except Exception:
            self.check(False, name + ' raised', traceback.format_exc(limit=2).strip().splitlines()[-1])


S = Suite()


def fixture(*names):
    return [os.path.join(FIXTURES, name) for name in names]


def test_project_filter_keeps_the_project_and_its_worktrees():
    base = os.path.join(os.sep, 'p', 'projects')
    keep = [os.path.join(base, name, 's.jsonl') for name in ('C--w-App', 'C--w-App--claude-worktrees-x')]
    drop = [os.path.join(base, name, 's.jsonl') for name in ('C--w-App2', 'C--w-Other')]
    got = rc.in_project(keep + drop, [base], 'C--w-App')
    S.check(got == keep, 'project: its folder and `--` worktree folders stay, a longer sibling name does not',
            repr(got))


def _read_then_fail(real, keep):
    """A `lines_of` that yields the first `keep` lines of every file and then raises, as a read that dies half way."""
    def lines(path):
        for index, line in enumerate(real(path)):
            if index >= keep:
                raise OSError('read failed')
            yield line
    return lines


def test_a_transcript_that_fails_part_way_contributes_nothing():
    real = rc.lines_of
    cov = rc.new_coverage()
    rc.lines_of = _read_then_fail(real, 8)
    try:
        got = rc.reach_report(_log(), fixture('reach_report.jsonl'), cov)['keys']['companion:orchestration']
    finally:
        rc.lines_of = real
    S.check(cov['unreadable'] == 1 and got['late'] == 0 and got['over_match_windows'] == 0,
            'report: a transcript that fails part way adds no late or over-match count and is one unreadable',
            repr((got, cov)))


def test_project_filter_survives_another_drive_and_judges_a_path_under_its_own_root_only():
    base_a, base_b = os.path.join(os.sep, 'a', 'projects'), os.path.join(os.sep, 'b', 'projects')
    inside = os.path.join(base_a, 'C--w-Other', 's.jsonl')  # under root A, not the project
    wanted = os.path.join(base_b, 'C--w-App', 's.jsonl')
    real = rc.os.path.relpath

    def relpath(path, root):
        if root == 'D:/elsewhere':
            raise ValueError('path is on mount different from start')
        return real(path, root)
    rc.os.path.relpath = relpath
    try:
        got = rc.in_project([inside, wanted], ['D:/elsewhere', base_a, base_b], 'C--w-App')
    finally:
        rc.os.path.relpath = real
    S.check(got == [wanted], 'project: a cross-drive root is skipped, not fatal', repr(got))
    nested = os.path.join(base_a, 'C--w-Other', 'C--w-App', 's.jsonl')
    S.check(rc.in_project([nested], [base_a, os.path.join(base_a, 'C--w-Other')], 'C--w-App') == [],
            'project: a path under a root takes that root\'s verdict, not a later nested root\'s')


def _cli(*args):
    return subprocess.run([sys.executable, os.path.join(TOOLS, 'reach_census.py'), *args], capture_output=True,
                          text=True, encoding='utf-8', errors='replace')


def test_cli_unknown_flag_and_missing_subcommand_exit_nonzero():
    S.check(_cli('misses', '--no-such-flag').returncode != 0 and _cli().returncode != 0,
            'cli: an unknown flag and no subcommand exit nonzero')


def test_a_retired_study_subcommand_is_refused_and_names_the_stand_in():
    for name in ('windows', 'denies', 'edit-reads', 'precursors'):
        done = _cli(name, '--json')
        S.check(done.returncode == 2 and name in done.stderr and 'misses' in done.stderr
                and 'Traceback' not in done.stderr,
                'cli: retired %s exits 2 and names the commands that remain' % name, done.stderr[-300:])


# ---- misses, report, manifest -----------------------------------------------------------------------

def test_misses_attribute_a_unit_only_to_the_keys_it_declares():
    rows = [{'session': 's', 'window': 0, 'agent': '', 'call': {'id': 'c'}, 'family': 'launch',
             'keys': [['companion', 'orchestration'], ['artifact', 'rows']],
             'units': [{'path': 'a.md', 'in_context': True, 'keys': [['companion', 'orchestration']]},
                       {'path': 'b.md', 'in_context': False, 'keys': [['artifact', 'rows']]}]}]
    got = rc.miss_report(rows)
    S.check(got['companion:orchestration']['delivered'] == 1 and got['artifact:rows']['misses'] == 1
            and got['artifact:rows']['miss_calls'][0]['missing'] == ['b.md'],
            'misses: an artifact unit missing at a launch is a miss of its artifact key, not of the companion',
            repr(got))


def _log():
    return rc.read_log(os.path.join(FIXTURES, 'reach_log.jsonl'))


def test_misses_count_each_committing_call_once_per_key():
    got = rc.miss_report(_log())['companion:orchestration']
    S.check(got['calls'] == 3 and got['delivered'] == 2 and got['misses'] == 1 and got['windows'] == 2,
            'misses: three launches in two windows, two delivered before effect, one a miss', repr(got))
    S.check([m['call'] for m in got['miss_calls']] == ['t105'], 'misses: the miss is named by its call', repr(got))


def test_a_row_with_no_declared_unit_is_neither_delivered_nor_a_miss():
    rows = [{'session': 's', 'window': 0, 'agent': '', 'call': {'id': 'c'}, 'family': 'launch',
             'keys': [['companion', 'k']], 'units': []}]
    got = rc.miss_report(rows)['companion:k']
    S.check(got['calls'] == 1 and got['delivered'] == 0 and got['misses'] == 0 and got['no_units'] == 1,
            'misses: a row whose key declares no unit is counted apart', repr(got))


def _report_tree(tmp):
    root = os.path.join(tmp, 'projects', 'proj')
    os.makedirs(root)
    shutil.copy(os.path.join(FIXTURES, 'reach_report.jsonl'),
                os.path.join(root, 'aaaaaaaa-0000-4000-8000-000000000001.jsonl'))
    return os.path.join(tmp, 'projects')


def test_report_counts_a_late_delivery_and_an_over_match_once():
    with tempfile.TemporaryDirectory() as tmp:
        roots = _report_tree(tmp)
        paths, _ = rc.select([roots], None)
        got = rc.reach_report(_log(), paths)['keys']['companion:orchestration']
    S.check(got['late'] == 1, 'report: the launch after a brief edit that followed the injection is late once', repr(got))
    S.check(got['over_match_windows'] == 1,
            'report: the window with an injection and no committing call is one over-match', repr(got))
    S.check(got['calls'] == 3 and got['delivered'] == 2 and got['misses'] == 1,
            'report: the log counts carry into the joined report', repr(got))


def test_report_names_rows_whose_transcript_is_gone():
    got = rc.reach_report(_log(), [])
    S.check(got['unjoined'] == 3 and got['keys']['companion:orchestration']['late'] == 0,
            'report: rows with no transcript on disk are unjoined and add no late count', repr(got['unjoined']))


def _git(repo, *args):
    done = subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], capture_output=True,
                          text=True)
    if done.returncode:
        raise RuntimeError(done.stderr)
    return done.stdout.strip()


GOOD_DEST = '---\ndecision: pick a row\nreach:\n  - companion: instruction_quality\n  - artifact: rows\n---\nbody\n'
GOOD_TEST = 'def test_rows_plant():\n    check("a planted skill load injects the unit")\n'
DEST = '.claude/skills/iq/reference/dest.md'
PROOF = '.claude/tests/test_x.py::a planted skill load injects the unit'


def _commit(rows, files=None):
    """A temp repo whose one commit holds a destination, a proof file and a `reach` block of `rows`; (repo, sha)."""
    tmp = tempfile.mkdtemp(prefix='reach_manifest_')
    _git(tmp, 'init', '-q')
    tree = {DEST: GOOD_DEST, '.claude/tests/test_x.py': GOOD_TEST}
    tree.update(files or {})
    for rel, text in tree.items():
        full = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(text)
    _git(tmp, 'add', '-A')
    if rows is None:
        body = 'feat: x\n'
    else:
        body = 'feat: x\n\n```reach\n%s\n```\n' % '\n'.join(json.dumps(r) for r in rows)
    msg = os.path.join(tmp, 'msg.txt')
    with open(msg, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(body)
    _git(tmp, 'commit', '-q', '-F', msg)
    return tmp, _git(tmp, 'rev-parse', 'HEAD')


def _row(**over):
    row = {'line': '.claude/skills/iq/SKILL.md §5', 'to': DEST + ' §1', 'delivery': 'companion:instruction_quality',
           'proof': PROOF}
    row.update(over)
    return {k: v for k, v in row.items() if v is not None}


def _defects(rows, files=None):
    repo, sha = _commit(rows, files)
    try:
        return rc.manifest_report(repo, sha)
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def test_manifest_passes_a_clean_block():
    got = _defects([_row(), _row(delivery='artifact:rows'), _row(delivery='body', proof=None),
                    _row(to='-', delivery='deleted:stale', proof=None, copy='splitting_a_body.md §Splitting a body step 3')])
    S.check(got['rows'] == 4 and got['defects'] == [], 'manifest: companion, artifact, body and deleted rows pass',
            repr(got))


def test_manifest_passes_an_empty_block_and_notes_a_missing_one():
    empty, none = _defects([]), _defects(None)
    S.check(empty['block'] and empty['rows'] == 0 and empty['defects'] == [], 'manifest: an empty block passes',
            repr(empty))
    S.check(not none['block'] and none['defects'] == [], 'manifest: a commit with no block says so and passes',
            repr(none))


def test_manifest_reports_a_destination_that_does_not_exist():
    got = _defects([_row(to='.claude/skills/iq/reference/gone.md §1')])
    S.check([d['defect'] for d in got['defects']] == ['destination-missing'], 'manifest: a missing destination',
            repr(got))


def test_manifest_reports_a_key_the_destination_does_not_declare():
    got = _defects([_row(delivery='path:.claude/rules/*.md'), _row(delivery='companion:orchestration')])
    S.check([d['defect'] for d in got['defects']] == ['key-undeclared', 'key-undeclared'],
            'manifest: a path key and a companion the destination does not declare', repr(got))


def test_manifest_reports_a_proof_that_is_not_found():
    got = _defects([_row(proof='.claude/tests/test_gone.py::case'), _row(proof='.claude/tests/test_x.py::no such case'),
                    _row(proof=None)])
    S.check([d['defect'] for d in got['defects']] == ['proof-file-missing', 'proof-case-missing', 'proof-missing'],
            'manifest: a missing proof file, a case not in the file and a keyed row with no proof', repr(got))


TEMPLATE_TEST = ('check("SKILL.md fits the client\'s re-attach cap (%d chars)" % CAP)\n'
                 "check('{} rows of {}'.format(a, b))\n")


def test_manifest_matches_a_label_rendered_from_a_template_literal_and_no_other():
    files = {'.claude/tests/test_t.py': TEMPLATE_TEST}
    proof = '.claude/tests/test_t.py::'
    good = _defects([_row(proof=proof + "SKILL.md fits the client's re-attach cap (20000 chars)"),
                     _row(proof=proof + '3 rows of 4')], files)
    S.check(good['defects'] == [], 'manifest: a label rendered from a %d or {} literal in the proof file passes',
            repr(good))
    bad = _defects([_row(proof=proof + "SKILL.md fits the client's re-attach cap (many chars)"),
                    _row(proof=proof + "SKILL.md fits the server's re-attach cap (20000 chars)"),
                    _row(proof=proof + 'rows of 4')], files)
    S.check([d['defect'] for d in bad['defects']] == ['proof-case-missing'] * 3,
            'manifest: a %d slot takes digits only, the literal text must match, and the whole label must match',
            repr(bad))


def test_manifest_reports_a_deleted_row_with_no_copy_and_an_unknown_delivery():
    got = _defects([_row(to='-', delivery='deleted:stale', proof=None), _row(delivery='telepathy')])
    S.check([d['defect'] for d in got['defects']] == ['deleted-without-copy', 'delivery-unknown'],
            'manifest: a deleted row without a copy and a delivery outside the vocabulary', repr(got))


def test_manifest_reports_a_row_that_is_no_json_object():
    repo, _ = _commit(None)
    try:
        _git(repo, 'commit', '-q', '--allow-empty', '-m', 'feat: y\n\n```reach\nnot json\n```')
        got = rc.manifest_report(repo, _git(repo, 'rev-parse', 'HEAD'))
    finally:
        shutil.rmtree(repo, ignore_errors=True)
    S.check([d['defect'] for d in got['defects']] == ['row-unparseable'], 'manifest: a non-JSON line', repr(got))


def test_cli_manifest_exits_nonzero_on_a_defect_and_zero_on_a_clean_block():
    clean, sha = _commit([_row()])
    dirty, bad = _commit([_row(to='.claude/skills/iq/reference/gone.md')])
    try:
        ok = _cli('manifest', '--repo', clean, '--commit', sha, '--json')
        fail = _cli('manifest', '--repo', dirty, '--commit', bad, '--json')
    finally:
        shutil.rmtree(clean, ignore_errors=True)
        shutil.rmtree(dirty, ignore_errors=True)
    S.check(ok.returncode == 0 and json.loads(ok.stdout)['defects'] == [] and fail.returncode == 1
            and len(json.loads(fail.stdout)['defects']) == 1, 'cli: manifest exits 0 clean and 1 with a defect',
            (ok.stderr + fail.stderr)[-300:])


def test_cli_misses_and_report_run():
    with tempfile.TemporaryDirectory() as tmp:
        roots = _report_tree(tmp)
        log = os.path.join(FIXTURES, 'reach_log.jsonl')
        mis = _cli('misses', '--log', log, '--json')
        rep = _cli('report', '--log', log, '--roots', roots, '--json')
    S.check(mis.returncode == 0 and json.loads(mis.stdout)['keys']['companion:orchestration']['misses'] == 1
            and rep.returncode == 0 and json.loads(rep.stdout)['keys']['companion:orchestration']['late'] == 1,
            'cli: misses and report exit 0 over the fixtures', (mis.stderr + rep.stderr)[-300:])


def _workflow_log(session, agent):
    return [dict(row, session=session, agent=agent) for row in _log()]


def test_a_workflow_agents_transcript_is_indexed_as_that_agent():
    session = 'aaaaaaaa-0000-4000-8000-000000000001'
    got = rc._transcript_index([
        '/p/%s.jsonl' % session,
        '/p/%s/subagents/agent-direct.jsonl' % session,
        '/p/%s/subagents/workflows/wf_1-2fe/agent-nested.jsonl' % session,
        '/p/%s/subagents/workflows/wf_1-2fe/loose.jsonl' % session])
    want = {(session, ''): '/p/%s.jsonl' % session,
            (session, 'direct'): '/p/%s/subagents/agent-direct.jsonl' % session,
            (session, 'nested'): '/p/%s/subagents/workflows/wf_1-2fe/agent-nested.jsonl' % session,
            (session, 'loose'): '/p/%s/subagents/workflows/wf_1-2fe/loose.jsonl' % session}
    S.check(got == want, 'index: main, direct subagent and Workflow agent transcripts each join their own (session, agent)',
            repr(got))


def test_report_joins_the_rows_of_a_workflow_agent_through_its_nested_transcript():
    session, agent = 'aaaaaaaa-0000-4000-8000-000000000001', 'a115b6ecde'
    with tempfile.TemporaryDirectory() as tmp:
        nested = os.path.join(tmp, 'projects', 'proj', session, 'subagents', 'workflows', 'wf_1-2fe',
                              'agent-%s.jsonl' % agent)
        os.makedirs(os.path.dirname(nested))
        shutil.copy(os.path.join(FIXTURES, 'reach_report.jsonl'), nested)
        got = rc.reach_report(_workflow_log(session, agent), [nested])
        wrong_agent = rc.reach_report(_workflow_log(session, 'someoneelse'), [nested])
    entry = got['keys']['companion:orchestration']
    S.check(got['unjoined'] == 0 and entry['late'] == 1 and entry['over_match_windows'] == 1,
            'report: a Workflow agent\'s rows join its nested transcript, with its late and over-match counts', repr(got))
    S.check(wrong_agent['unjoined'] == 3, 'report: rows of another agent do not join the nested transcript',
            repr(wrong_agent['unjoined']))


def test_a_unit_head_renders_and_parses_through_one_definition():
    import _reach
    import _reach_unit
    with tempfile.TemporaryDirectory() as tmp:
        ref = os.path.join(tmp, '.claude', 'skills', 's', 'reference', 'a.md')
        os.makedirs(os.path.dirname(ref))
        with open(ref, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write('---\ndecision: pick a row: carefully\nreach:\n  - companion: s\n---\nbody line\n')
        decl = _reach.declared(tmp)[0]
        unit = _reach._unit(tmp, decl)
    S.check(rc.unit_paths(unit.text) == [decl.path] == _reach_unit.unit_paths(unit.text),
            'unit head: the census parses back the path the hook rendered, though the decision holds a colon',
            repr(rc.unit_paths(unit.text)))
    S.check(_reach_unit.unit_paths('no head here\n[reference] x: a.md\nmore') == ['a.md'] and rc.unit_paths('') == [],
            'unit head: a head line is found among other lines and plain text holds none')


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn):
            S.guard(name, fn)
    for failure in S.failures:
        print('FAIL detail: ' + failure)
    print('%d checks, %d failures' % (S.count, len(S.failures)))
    sys.exit(bool(S.failures))
