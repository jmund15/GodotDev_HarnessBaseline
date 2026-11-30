"""Proof for tools/reach_census.py (S2a: windows, denies, edit-reads; S2b: precursors, misses, report, manifest), over
fixtures/reach_census/.

The fixtures are cut with the row skeletons of captured transcript rows (a real `compact_boundary` row, real
deny result texts, scrubbed of paths and names) and arranged so each rule has a planted and a clean case:
  windows.jsonl      two main boundaries, one sidechain boundary and a tool output quoting the subtype -> 3 windows
  denies_main.jsonl  re-issue with a changed command, quote in a non-error result, the 30/31-use edge, an opening DENIED
  denies_sub.jsonl   a subagent transcript with one deny in range and one dated outside the window
  denies_clean.jsonl no deny text
  denies_edit_only.jsonl, denies_classifier_only.jsonl  one deny of a single class and no other class's text
  edit_reads.jsonl   five windows around the first harness-doc edit
  precursors.jsonl   four main windows (two launches with a brief or none, a quoted fence, a harness edit with and
                     without a same-class Read) and a sidechain launch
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


def denies(*names, since=SINCE, until=UNTIL):
    return rc.deny_report(fixture(*names), since, until)


def test_windows_count_only_real_boundaries_once_per_window():
    report = rc.window_report(fixture('windows.jsonl'))
    S.check(report['windows'] == 3, 'windows: two boundaries, a sidechain boundary and a quoted subtype give 3',
            repr(report['windows']))
    S.check(report['sessions'] == 1, 'windows: one session', repr(report['sessions']))


def test_windows_count_orchestration_loads_and_reference_reads():
    report = rc.window_report(fixture('windows.jsonl'))
    S.check(report['skill_loads'] == 1 and report['reference_reads'] == {'brief_checks.md': 1},
            'windows: a SKILL.md Read with backslashes and a reference Read are counted', repr(report))


def test_windows_share_the_hooks_boundary_definition():
    import _compaction_record
    state = _compaction_record.SCANNER.initial()
    lines = open(fixture('windows.jsonl')[0], encoding='utf-8').readlines()
    for index, line in enumerate(lines, 1):
        _compaction_record.SCANNER.feed(state, index, line)
    S.check(rc.window_report(fixture('windows.jsonl'))['windows'] == 1 + state['count'],
            'windows: equal to one plus the shared reader\'s boundary count', repr(state['count']))


def test_deny_is_an_error_result_or_one_opening_denied():
    got = denies('denies_main.jsonl')['classes']
    S.check(got['dispatch-doctrine']['denies'] == 2 and got['dispatch-doctrine']['matched'] == 3,
            'denies: the quoted mention in a non-error result is matched, not a deny',
            repr(got['dispatch-doctrine']))
    S.check(got['harness-edit']['denies'] == 4 and got['harness-edit']['matched'] == 4,
            'denies: a non-error result opening with DENIED is a deny', repr(got['harness-edit']))
    S.check(got['classifier-no-verdict']['denies'] == 1, 'denies: an error result naming no verdict is a deny',
            repr(got['classifier-no-verdict']))


def test_identical_reissue_needs_the_same_call():
    got = denies('denies_main.jsonl')['classes']['dispatch-doctrine']
    S.check(got['identical'] == 1, 'denies: of two denies, the changed-command re-issue is not identical',
            repr(got))


def test_identical_reissue_counts_within_30_tool_uses_only():
    got = denies('denies_main.jsonl')['classes']['harness-edit']
    S.check(got['identical'] == 1, 'denies: the 30th use is in time, the 31st is not, and an edit with changed text is not identical', repr(got))


def test_median_uses_to_reissue_is_reported():
    got = denies('denies_main.jsonl')['classes']
    S.check(got['dispatch-doctrine']['median_uses'] == 1 and got['harness-edit']['median_uses'] == 30,
            'denies: median tool uses from a deny to its identical re-issue',
            repr((got['dispatch-doctrine']['median_uses'], got['harness-edit']['median_uses'])))


def test_a_transcript_holding_only_a_later_class_text_is_still_read():
    edit = denies('denies_edit_only.jsonl')['classes']['harness-edit']
    S.check(edit['denies'] == 1, 'denies: a transcript holding only a harness-edit deny is counted', repr(edit))
    verdict = denies('denies_classifier_only.jsonl')['classes']['classifier-no-verdict']
    S.check(verdict['denies'] == 1, 'denies: a transcript holding only a classifier no-verdict is counted', repr(verdict))


def test_clean_transcript_counts_nothing():
    got = denies('denies_clean.jsonl')
    S.check(all(c['denies'] == 0 and c['matched'] == 0 for c in got['classes'].values()),
            'denies: a transcript with no deny text counts 0', repr(got['classes']))


def test_days_outside_the_window_are_excluded():
    got = denies('denies_sub.jsonl')['classes']['dispatch-doctrine']
    S.check(got['denies'] == 1 and got['subagent'] == 1 and got['main'] == 0,
            'denies: the 2026-12-01 row is outside the window; a sidechain deny counts as subagent', repr(got))
    wide = denies('denies_sub.jsonl', until='2026-12-31')['classes']['dispatch-doctrine']
    S.check(wide['denies'] == 2, 'denies: a wider window takes the later row', repr(wide))


def test_sessions_and_tools_are_counted_per_class():
    got = denies('denies_main.jsonl', 'denies_sub.jsonl')['classes']
    S.check(got['dispatch-doctrine']['sessions'] == 2 and got['dispatch-doctrine']['by_tool'] == {'Bash': 3},
            'denies: sessions and by-tool counts', repr(got['dispatch-doctrine']))
    S.check(got['harness-edit']['by_tool'] == {'Edit': 3, 'Write': 1}, 'denies: by-tool for edits',
            repr(got['harness-edit']['by_tool']))


def test_edit_reads_counts_first_harness_doc_edit_per_window():
    got = rc.edit_read_report(fixture('edit_reads.jsonl'))
    want = {'windows': 5, 'faced': 4, 'principles_first': 1, 'class_first': 1, 'embed_first': 1}
    S.check({key: got[key] for key in want} == want, 'edit-reads: five windows, four first edits, one of each precursor',
            repr(got))


def _tree(tmp, *, orphan=False, garbage=False, history=False):
    """tmp/projects/proj/{S1.jsonl, S2.jsonl, S2/subagents/agent-x.jsonl, ...}: the shape the client writes."""
    base = os.path.join(tmp, 'projects', 'proj')
    os.makedirs(os.path.join(base, 'S2', 'subagents'))
    shutil.copy(fixture('denies_main.jsonl')[0], os.path.join(base, 'S1.jsonl'))
    shutil.copy(fixture('denies_sub.jsonl')[0], os.path.join(base, 'S2', 'subagents', 'agent-x.jsonl'))
    shutil.copy(fixture('denies_clean.jsonl')[0], os.path.join(base, 'S2.jsonl'))
    if orphan:
        os.makedirs(os.path.join(base, 'S4', 'tool-results'))
    if garbage:
        with open(os.path.join(base, 'S5.jsonl'), 'w', encoding='utf-8') as handle:
            handle.write('not json\n')
    if history:  # the login's prompt log sits beside `projects`
        rows = [('H1', '2026-10-20T12:00:00Z'), ('H2', '2026-12-01T12:00:00Z'), ('S1', '2026-10-20T12:00:00Z')]
        with open(os.path.join(tmp, 'history.jsonl'), 'w', encoding='utf-8', newline='\n') as handle:
            for session, stamp in rows:
                moment = rc.datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
                handle.write(json.dumps({'display': 'x', 'timestamp': int(moment.timestamp() * 1000),
                                         'project': 'C:/work/sample', 'sessionId': session}) + '\n')
    return os.path.join(tmp, 'projects')


def test_coverage_names_gaps_unparseable_and_missing_transcripts():
    with tempfile.TemporaryDirectory() as tmp:
        root = _tree(tmp, orphan=True, garbage=True, history=True)
        got = rc.run_denies([root, os.path.join(tmp, 'absent')], SINCE, UNTIL)
    cov = got['coverage']
    S.check(cov['gaps'] and cov['unparseable'] == 1 and cov['files'] == 4,
            'coverage: a missing root, one unparseable file and four read files', repr(cov))
    missing = {item['session']: item['source'] for item in got['missing']}
    S.check(missing == {'S4': 'folder', 'H1': 'history'},
            'coverage: a folder with no transcript and an in-window prompt row with none are missing; an '
            'out-of-window row and a session with a transcript are not', repr(missing))
    S.check(got['sessions_denominator'] == 3, 'coverage: the denominator counts top-level transcripts only',
            repr(got['sessions_denominator']))


def test_denies_per_day_sum_to_the_denies():
    got = denies('denies_main.jsonl', 'denies_sub.jsonl')
    total = sum(entry['denies'] for entry in got['classes'].values())
    S.check(sum(got['denies_by_day'].values()) == total and set(got['denies_by_day']) == {'2026-10-20', '2026-10-21'},
            'denies: per-day counts cover every deny in the window and no day outside it', repr(got['denies_by_day']))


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
    for label, call, good, keys in (
            ('windows', rc.window_report, 'windows.jsonl', ('windows', 'skill_loads', 'reference_reads')),
            ('edit-reads', rc.edit_read_report, 'edit_reads.jsonl', ('windows', 'faced', 'principles_first'))):
        cov = rc.new_coverage()
        rc.lines_of = _read_then_fail(real, 8)
        try:
            got = call(fixture(good), cov)
        finally:
            rc.lines_of = real
        S.check(cov['unreadable'] == 1 and cov['files'] == 0 and got['sessions'] == 0
                and all(not got[key] for key in keys),
                '%s: a file that fails part way adds no window, count or session and is one unreadable' % label,
                repr((got, cov)))


def test_a_failed_denies_file_is_unreadable_and_counts_nothing():
    real = rc.lines_of
    cov = rc.new_coverage()
    rc.lines_of = _read_then_fail(real, 20)
    try:
        got = rc.deny_report(fixture('denies_main.jsonl'), SINCE, UNTIL, cov)
    finally:
        rc.lines_of = real
    S.check(cov['unreadable'] == 1 and all(c['matched'] == 0 for c in got['classes'].values()),
            'denies: a file that fails part way counts nothing', repr((cov, got['classes'])))


def test_needle_search_finds_a_needle_across_a_chunk_edge_and_none_in_a_clean_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'a.jsonl')
        with open(path, 'wb') as handle:
            handle.write(b'x' * 13 + b'gave no verdict' + b'y' * 9)
        for chunk in (1, 4, 7, 13, 14, 20, 1 << 20):
            S.check(rc.holds_needle(path, [b'zzz', b'gave no verdict'], chunk), 'needle: found with chunk %d' % chunk)
        S.check(not rc.holds_needle(path, [b'zzz', b'gave no verdicT'], 5), 'needle: a near miss is not found')
        open(path, 'wb').close()
        S.check(not rc.holds_needle(path, [b'zzz']), 'needle: an empty file holds none')


def test_a_deny_fingerprint_is_kept_as_a_short_digest():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'a.jsonl')
        big = 'B' * 100000
        rows = [{'type': 'assistant', 'sessionId': 'S', 'timestamp': '2026-10-20T12:00:00Z', 'message': {'content': [
                    {'type': 'tool_use', 'id': 'u%d' % n, 'name': 'Write', 'input': {'file_path': 'f', 'content': big}}]}}
                for n in range(2)]
        rows.insert(1, {'type': 'user', 'sessionId': 'S', 'timestamp': '2026-10-20T12:00:01Z', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'u0', 'is_error': True,
             'content': 'Harness edit to `x` DENIED'}]}})
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('\n'.join(json.dumps(row) for row in rows) + '\n')
        got = rc.file_denies(path, SINCE, UNTIL)
    S.check(len(got) == 1 and got[0]['gap'] == 1 and len(got[0]['fp']) <= 32,
            'denies: an identical Write is matched by digest and the key is short',
            repr(got and (got[0]['gap'], len(got[0]['fp']))))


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


def test_denies_walks_once_and_names_what_it_cannot_list():
    walks, real_walk = [], rc.guard_denials.transcript_paths

    def counting(roots, coverage):
        walks.append(1)
        return real_walk(roots, coverage)
    real_list, real_lines = rc.os.listdir, rc.lines_of
    with tempfile.TemporaryDirectory() as tmp:
        root = _tree(tmp, history=True)
        locked = os.path.join(root, 'locked')
        os.makedirs(locked)

        def listdir(path):
            if os.path.abspath(path) == os.path.abspath(locked):
                raise PermissionError('denied')
            return real_list(path)

        def lines(path):
            if os.path.basename(path) == 'history.jsonl':
                raise PermissionError('denied')
            return real_lines(path)
        rc.guard_denials.transcript_paths, rc.os.listdir, rc.lines_of = counting, listdir, lines
        try:
            got = rc.run_denies([root], SINCE, UNTIL)
        finally:
            rc.guard_denials.transcript_paths, rc.os.listdir, rc.lines_of = real_walk, real_list, real_lines
    gaps = ' '.join(got['coverage']['gaps'])
    S.check(len(walks) == 1, 'denies: the transcript folders are walked once', repr(len(walks)))
    S.check('locked' in gaps and 'history.jsonl' in gaps,
            'coverage: an unlistable project folder and an unreadable history.jsonl are named', gaps)


def _cli(*args):
    return subprocess.run([sys.executable, os.path.join(TOOLS, 'reach_census.py'), *args], capture_output=True,
                          text=True, encoding='utf-8', errors='replace')


def test_cli_denies_json_runs_from_its_command():
    with tempfile.TemporaryDirectory() as tmp:
        root = _tree(tmp)
        done = _cli('denies', '--roots', root, '--since', SINCE, '--until', UNTIL, '--json')
    ok = done.returncode == 0
    got = json.loads(done.stdout) if ok else {}
    S.check(ok and got['classes']['dispatch-doctrine']['denies'] == 3 and 'coverage' in got,
            'cli: denies --json exits 0 and prints the table with coverage', done.stderr[-300:] or done.stdout[:300])


def test_cli_windows_and_edit_reads_run():
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, 'projects', 'proj')
        os.makedirs(root)
        shutil.copy(fixture('windows.jsonl')[0], os.path.join(root, 'a.jsonl'))
        shutil.copy(fixture('edit_reads.jsonl')[0], os.path.join(root, 'b.jsonl'))
        win = _cli('windows', '--roots', os.path.join(tmp, 'projects'), '--json')
        edit = _cli('edit-reads', '--roots', os.path.join(tmp, 'projects'), '--json')
    S.check(win.returncode == 0 and json.loads(win.stdout)['windows'] == 8 and edit.returncode == 0
            and json.loads(edit.stdout)['faced'] == 4,
            'cli: windows and edit-reads exit 0 over a planted tree', (win.stderr + edit.stderr)[-300:])


def test_cli_unknown_flag_and_missing_subcommand_exit_nonzero():
    S.check(_cli('denies', '--no-such-flag').returncode != 0 and _cli().returncode != 0,
            'cli: an unknown flag and no subcommand exit nonzero')


# ---- S2b: precursors, misses, report, manifest -----------------------------------------------------------------------

def test_precursors_count_a_launching_window_with_an_earlier_artifact_write():
    got = rc.precursor_report(fixture('precursors.jsonl'))
    S.check(got['windows'] == 4 and got['launch_windows'] == 3 and got['artifact_before'] == 1,
            'precursors: three windows launch, one wrote a brief first', repr(got))


def test_precursors_tell_a_parsed_jobs_file_from_an_artifact_that_declares_a_field():
    got = rc.precursor_report(fixture('precursors.jsonl'))
    S.check(got['artifact_file_before'] == 2 and got['artifact_before'] == 1,
            'precursors: a jobs file that parses but declares no field is an artifact file, not one that can inject',
            repr(got))


def test_precursors_read_the_artifact_by_its_parse_not_a_spelling():
    got = rc.precursor_report(fixture('precursors.jsonl'))
    S.check(got['no_artifact_before'] == 2,
            'precursors: a scratch script quoting a task fence is no artifact, so its launch has none before', repr(got))


def test_precursors_skip_sidechain_rows():
    got = rc.precursor_report(fixture('precursors.jsonl'))
    S.check(got['launch_windows'] == 3, 'precursors: the sidechain launch in the last window is not counted', repr(got))


def test_precursors_count_harness_edit_windows_and_the_reads_before_the_first_edit():
    got = rc.precursor_report(fixture('precursors.jsonl'))
    S.check(got['edit_windows'] == 2 and got['same_class_read_before'] == 1 and got['any_harness_read_before'] == 2,
            'precursors: a plan edit is no harness edit; same-class and any harness Read before the first edit', repr(got))


def test_precursors_name_an_unreadable_transcript_and_count_nothing_from_it():
    cov = rc.new_coverage()
    got = rc.precursor_report(fixture('precursors.jsonl') + [os.path.join(FIXTURES, 'absent.jsonl')], cov)
    S.check(got['windows'] == 4 and cov['unreadable'] == 1, 'precursors: a missing file shows under unreadable',
            repr((got['windows'], cov)))


def _bash_transcript(tmp):
    """A transcript cut from the precursors fixture's row skeleton: four main windows of Bash writes before a launch.
    The fourth launch names a jobs file an earlier window wrote, so only the launch itself names its artifact."""
    with open(fixture('precursors.jsonl')[0], encoding='utf-8') as handle:
        skeleton, boundary = [json.loads(line) for line in handle][0:5:4]
    root = tmp.replace(os.sep, '/')
    os.makedirs(os.path.join(tmp, '.claude', 'scratch'))
    rows_jobs = json.dumps([{'label': 'a', 'kind': 'scout', 'rows': {'m1': 'high'}}])
    for name in ('old.json', 'jobs.json'):  # jobs.json as the first window's heredoc left it
        with open(os.path.join(tmp, '.claude', 'scratch', name), 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(rows_jobs)
    fanout = 'python3 .claude/tools/sidecar_fanout.py .claude/scratch/%s --detach'

    def call(n, command):
        row = json.loads(json.dumps(skeleton))
        row['cwd'] = root
        row['message']['content'] = [{'type': 'tool_use', 'id': 'b%d' % n, 'name': 'Bash', 'input': {'command': command}}]
        return row
    rows = [call(1, "cat > .claude/scratch/jobs.json <<'EOF'\n%s\nEOF" % rows_jobs), call(2, fanout % 'jobs.json'),
            boundary, call(3, 'cat .claude/scratch/jobs.json'), call(4, fanout % 'jobs.json'),
            boundary, call(5, "cat > .claude/scratch/notes.json <<'EOF'\n{\"hello\": 1}\nEOF"), call(6, fanout % 'notes.json'),
            boundary, call(7, 'ls'), call(8, fanout % 'old.json')]
    path = os.path.join(tmp, 'bash.jsonl')
    with open(path, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(''.join(json.dumps(row) + '\n' for row in rows))
    return path


def test_precursors_count_a_bash_heredoc_write_and_never_a_read_or_a_non_artifact():
    with tempfile.TemporaryDirectory() as tmp:
        got = rc.precursor_report([_bash_transcript(tmp)])
    S.check(got['launch_windows'] == 4 and got['artifact_before'] == 1 and got['no_artifact_before'] == 3,
            'precursors: a Bash heredoc that writes a jobs file counts; a cat of it and a non-artifact write do not',
            repr(got))


def test_precursors_count_a_launch_whose_artifact_no_write_in_its_window_made():
    with tempfile.TemporaryDirectory() as tmp:
        got = rc.precursor_report([_bash_transcript(tmp)])
    S.check(got['launch_artifact_unwritten'] == 2,
            'precursors: a launch naming a field-carrying file no write of its window made (the cat window and the '
            'old file) is the class only a launch-time delivery reaches', repr(got))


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


def test_cli_precursors_misses_and_report_run():
    with tempfile.TemporaryDirectory() as tmp:
        roots = _report_tree(tmp)
        listed = os.path.join(tmp, 'sessions.txt')
        with open(listed, 'w', encoding='utf-8') as handle:
            handle.write(fixture('precursors.jsonl')[0] + '\n')
        log = os.path.join(FIXTURES, 'reach_log.jsonl')
        pre = _cli('precursors', '--sessions', listed, '--json')
        mis = _cli('misses', '--log', log, '--json')
        rep = _cli('report', '--log', log, '--roots', roots, '--json')
    S.check(pre.returncode == 0 and json.loads(pre.stdout)['launch_windows'] == 3 and mis.returncode == 0
            and json.loads(mis.stdout)['keys']['companion:orchestration']['misses'] == 1 and rep.returncode == 0
            and json.loads(rep.stdout)['keys']['companion:orchestration']['late'] == 1,
            'cli: precursors, misses and report exit 0 over the fixtures', (pre.stderr + mis.stderr + rep.stderr)[-300:])


def _subagent_copy(tmp, source, *layout):
    """`source` copied to `tmp/<layout...>` with every row marked sidechain, as a subagent's own transcript holds them."""
    target = os.path.join(tmp, *layout)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(source, encoding='utf-8') as src, open(target, 'w', encoding='utf-8', newline='\n') as out:
        for line in src:
            row = json.loads(line)
            row['isSidechain'] = True
            out.write(json.dumps(row) + '\n')
    return target


def test_precursors_count_a_window_only_where_a_main_thread_row_can_hold_the_events():
    base = rc.precursor_report(fixture('precursors.jsonl'))
    with tempfile.TemporaryDirectory() as tmp:
        sub = _subagent_copy(tmp, fixture('precursors.jsonl')[0], 'S', 'subagents', 'agent-x.jsonl')
        both = rc.precursor_report(fixture('precursors.jsonl') + [sub])
        alone = rc.precursor_report([sub])
    S.check(both['windows'] == base['windows'] == 4,
            'precursors: a subagent transcript adds no window to the main transcript\'s four', repr((base['windows'], both['windows'])))
    S.check(alone['windows'] == 0 and alone['sessions'] == 1 and alone['launch_windows'] == 0,
            'precursors: a transcript of sidechain rows alone holds no window and is still a session', repr(alone))
    S.check(both['launch_windows'] == base['launch_windows'] and both['edit_windows'] == base['edit_windows'],
            'precursors: the subagent rows add no launch or edit', repr(both))


def test_precursors_count_the_window_a_compaction_opens_only_when_main_rows_follow():
    with tempfile.TemporaryDirectory() as tmp:
        lines = open(fixture('precursors.jsonl')[0], encoding='utf-8').read().splitlines()
        boundary = json.dumps({'type': 'system', 'subtype': 'compact_boundary', 'isSidechain': False,
                               'content': 'Conversation compacted', 'timestamp': '2026-11-20T12:59:00.000Z',
                               'compactMetadata': {'trigger': 'auto'}, 'sessionId': 's'})
        path = os.path.join(tmp, 'trailing.jsonl')
        with open(path, 'w', encoding='utf-8', newline='\n') as out:
            out.write('\n'.join(lines + [boundary]) + '\n')
        got = rc.precursor_report([path])
    S.check(got['windows'] == 4, 'precursors: a compaction with no main-thread row after it opens no counted window',
            repr(got['windows']))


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
