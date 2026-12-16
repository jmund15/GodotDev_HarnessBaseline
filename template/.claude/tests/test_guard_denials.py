"""Plain-script proof for guard_denials, reading `fixtures/guard_denials/denials.jsonl`.

The fixture holds the tool_use and tool_result lines cut from real project transcripts (sessions of
this project, trimmed to the fields the scanner reads, with project names neutral): one error tool result per denial signature,
one transient classifier outage, and two non-error results that quote deny text. The wait-loop and
heredoc-guard rows are carried from an earlier capture of the same shape, because no project transcript
holds those two denials now. Each result follows its own tool_use, so the denominator is the file's own.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), 'tools')
sys.path.insert(0, TOOLS)
import guard_denials as gd

DENIAL_CATEGORIES = ['index-write', 'commit-stamp', 'recursive-grep', 'sleep-wait', 'wait-loop', 'heredoc-guard',
                     'kill-denied', 'shape-guard', 'dispatch-denied', 'dispatch-doctrine', 'harness-edit',
                     'classifier-denied', 'classifier-no-verdict']

FIXTURE = os.path.join(HERE, 'fixtures', 'guard_denials', 'denials.jsonl')


def fixture_lines():
    with open(FIXTURE, encoding='utf-8') as handle:
        return [line for line in handle if line.strip()]


def fixture_results():
    """(row, tool_result item) for every tool result in the fixture."""
    out = []
    for line in fixture_lines():
        row = json.loads(line)
        content = row.get('message', {}).get('content')
        for item in content if isinstance(content, list) else []:
            if isinstance(item, dict) and item.get('type') == 'tool_result':
                out.append((row, item))
    return out


def _text(item):
    return gd.flatten(item.get('content'))


def outage_row():
    """The transient outage: an error result the scanner does not classify as a denial."""
    for row, item in fixture_results():
        if item.get('is_error') is True and 'gave no verdict' in _text(item) and gd.classify(_text(item)) is None:
            return row
    return None


def prose_sessions():
    """Sessions of the non-error results that quote a deny text."""
    return {row.get('sessionId') for row, item in fixture_results()
            if item.get('is_error') is not True and gd.classify(_text(item))}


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


def make_tree(root):
    """Copy the fixture into root/projects/proj/session.jsonl and return that file path."""
    folder = os.path.join(root, 'projects', 'proj')
    os.makedirs(folder)
    path = os.path.join(folder, 'session.jsonl')
    with open(path, 'w', encoding='utf-8', newline='\n') as handle:
        handle.writelines(fixture_lines())
    return path


def tool_result_count():
    bash_ids, results = set(), 0
    for line in fixture_lines():
        content = json.loads(line).get('message', {}).get('content')
        for item in content if isinstance(content, list) else []:
            if item.get('type') == 'tool_use' and item.get('id'):
                bash_ids.add(item.get('id'))
    for line in fixture_lines():
        content = json.loads(line).get('message', {}).get('content')
        for item in content if isinstance(content, list) else []:
            if item.get('type') == 'tool_result' and item.get('tool_use_id') in bash_ids:
                results += 1
    return results


def test_scan_counts_each_signature_once_and_the_tool_result_denominator():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        found = gd.scan([os.path.join(tmp, 'projects')])
    counts = {}
    for row in found['denials']:
        counts[row['cat']] = counts.get(row['cat'], 0) + 1
    S.check(counts == {cat: 1 for cat in DENIAL_CATEGORIES}, 'test_scan_counts_each_signature_once_and_the_tool_result_denominator: categories',
            repr(counts))
    S.check(sum(found['calls'].values()) == tool_result_count(),
            'test_scan_counts_each_signature_once_and_the_tool_result_denominator: calls equal tool results',
            '%d vs %d' % (sum(found['calls'].values()), tool_result_count()))


def test_transient_classifier_outage_is_not_a_denial():
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        found = gd.scan([os.path.join(tmp, 'projects')])
    row = outage_row()
    key = '%s|%s' % (gd.utc_day(row.get('timestamp')), row.get('sessionId'))
    outage = [d for d in found['denials'] if d['session'] == row.get('sessionId')]
    S.check(outage == [] and found['calls'].get(key) == 1,
            'test_transient_classifier_outage_is_not_a_denial', repr(outage))


def test_a_prose_quote_of_a_deny_text_is_not_a_denial():
    """The non-error results that quote a deny text (fixture rows) are not denials."""
    with tempfile.TemporaryDirectory() as tmp:
        make_tree(tmp)
        found = gd.scan([os.path.join(tmp, 'projects')])
    quoted = [row for row in found['denials'] if row['session'] in prose_sessions()]
    S.check(quoted == [], 'test_a_prose_quote_of_a_deny_text_is_not_a_denial', repr(quoted))


def test_rerun_reads_only_changed_files():
    with tempfile.TemporaryDirectory() as tmp:
        path = make_tree(tmp)
        roots = [os.path.join(tmp, 'projects')]
        cache = os.path.join(tmp, 'cache.json')
        first = gd.scan(roots, cache_path=cache)
        second = gd.scan(roots, cache_path=cache)
        S.check((first['coverage']['read'], first['coverage']['cached']) == (1, 0),
                'test_rerun_reads_only_changed_files: first scan reads the file', repr(first['coverage']))
        S.check((second['coverage']['read'], second['coverage']['cached']) == (0, 1),
                'test_rerun_reads_only_changed_files: second scan is cached', repr(second['coverage']))
        with open(path, 'a', encoding='utf-8', newline='\n') as handle:
            handle.write(json.dumps({'type': 'user', 'sessionId': 'extra', 'timestamp': '2026-10-09T00:00:00Z',
                                     'message': {'content': 'appended'}}) + '\n')
        third = gd.scan(roots, cache_path=cache)
        S.check(third['coverage']['read'] == 1, 'test_rerun_reads_only_changed_files: changed file is read again',
                repr(third['coverage']))


def test_unparseable_file_is_counted_not_dropped():
    with tempfile.TemporaryDirectory() as tmp:
        folder = os.path.join(tmp, 'projects')
        os.makedirs(folder)
        with open(os.path.join(folder, 'junk.jsonl'), 'w', encoding='utf-8', newline='\n') as handle:
            handle.write('not json at all\n{also not json\n')
        found = gd.scan([folder])
    S.check(found['coverage']['unparseable'] == 1 and found['coverage']['files'] == 1 and found['denials'] == [],
            'test_unparseable_file_is_counted_not_dropped', repr(found['coverage']))


def test_absent_root_is_counted():
    with tempfile.TemporaryDirectory() as tmp:
        found = gd.scan([os.path.join(tmp, 'missing')])
        missing = os.path.join(tmp, 'missing')
    S.check(found['coverage']['gaps'] == [missing] and found['coverage']['roots'] == 0 and found['coverage']['files'] == 0,
            'test_absent_root_is_counted', repr(found['coverage']))


def test_project_roots_names_a_missing_transcript_root():
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, 'projects')
        saved = gd.default_roots
        gd.default_roots = lambda: [base]
        try:
            roots = gd.project_roots(r'C:\x\proj')
            found = gd.scan(roots)
        finally:
            gd.default_roots = saved
    S.check(found['coverage']['gaps'] == [base] and found['coverage']['files'] == 0,
            'test_project_roots_names_a_missing_transcript_root', repr((roots, found['coverage'])))


def test_cache_entry_for_a_removed_file_is_dropped():
    with tempfile.TemporaryDirectory() as tmp:
        path = make_tree(tmp)
        roots = [os.path.join(tmp, 'projects')]
        cache = os.path.join(tmp, 'cache.json')
        gd.scan(roots, cache_path=cache)
        os.remove(path)
        gd.scan(roots, cache_path=cache)
        with open(cache, encoding='utf-8') as handle:
            entries = json.load(handle)
    S.check(entries == {}, 'test_cache_entry_for_a_removed_file_is_dropped', repr(entries))


def test_project_roots_keep_this_projects_directories():
    # A root real on this platform: a drive-letter path is relative on POSIX, so its slug would never match.
    root = os.path.abspath(os.path.join(os.sep, 'x', 'proj'))
    slug = re.sub(r'[^A-Za-z0-9]', '-', root)
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, 'projects')
        for name in [slug, slug + '--claude-worktrees-w1', slug + '2', slug + '-other']:
            os.makedirs(os.path.join(base, name))
        saved = gd.default_roots
        gd.default_roots = lambda: [base]
        try:
            found = gd.project_roots(root)
        finally:
            gd.default_roots = saved
    expected = [os.path.join(base, slug), os.path.join(base, slug + '--claude-worktrees-w1')]
    S.check(found == expected, 'test_project_roots_keep_this_projects_directories', repr(found))


def plant_hooks(folder, files):
    """A hooks folder holding `files` ({module name: source}), for `emitted_signatures` to read."""
    os.makedirs(folder, exist_ok=True)
    for name, source in files.items():
        with open(os.path.join(folder, name + '.py'), 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(source)
    return folder


def plant_transcript(root, session, calls):
    """root/projects/<session>.jsonl from `calls`: (timestamp, tool, input, result text, is_error) rows."""
    folder = os.path.join(root, 'projects')
    os.makedirs(folder, exist_ok=True)
    rows = []
    for index, (stamp, tool, tool_input, text, is_error) in enumerate(calls):
        rows.append({'type': 'assistant', 'sessionId': session, 'timestamp': stamp,
                     'message': {'content': [{'type': 'tool_use', 'id': '%s-%d' % (session, index), 'name': tool,
                                              'input': tool_input}]}})
        rows.append({'type': 'user', 'sessionId': session, 'timestamp': stamp,
                     'message': {'content': [{'type': 'tool_result', 'tool_use_id': '%s-%d' % (session, index),
                                              'is_error': is_error, 'content': text}]}})
    with open(os.path.join(folder, session + '.jsonl'), 'w', encoding='utf-8', newline='\n') as handle:
        handle.writelines(json.dumps(row) + '\n' for row in rows)
    return folder


DISPATCHED = 'PreToolUse:Bash hook error: [python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pre_bash_dispatch.py"]: '
WIDGET_GUARD = 'DENY = "BLOCKED widget %s (rules/x.md): put it down"\n'
WIDGET_DENY = DISPATCHED + 'BLOCKED widget a1 (rules/x.md): put it down'


def test_a_denial_is_attributed_to_the_hook_whose_source_emits_it():
    with tempfile.TemporaryDirectory() as tmp:
        hooks = plant_hooks(os.path.join(tmp, 'hooks'), {'widget_guard': WIDGET_GUARD,
                                                         'other_guard': 'DENY = "BLOCKED gadget %s (rules/y.md): no"\n'})
        plant_transcript(tmp, 's1', [('2026-11-20T10:00:00Z', 'Bash', {'command': 'x'}, WIDGET_DENY, True),
                                     ('2026-11-20T10:00:01Z', 'Bash', {'command': 'y'}, 'Exit code 1 BLOCKED widget', True)])
        found = gd.scan([os.path.join(tmp, 'projects')], hooks_dir=hooks)
    S.check([(row['hook'], row['tool']) for row in found['guards']] == [('widget_guard', 'Bash')],
            'test_a_denial_is_attributed_to_the_hook_whose_source_emits_it: one hook row, a plain error is none',
            repr(found['guards']))
    S.check(found['denials'] == [], 'test_a_denial_is_attributed_to_the_hook_whose_source_emits_it: no category row')


def test_a_reworded_deny_reclassifies_from_the_cache_without_a_reread():
    with tempfile.TemporaryDirectory() as tmp:
        old = plant_hooks(os.path.join(tmp, 'old'), {'widget_guard': WIDGET_GUARD})
        new = plant_hooks(os.path.join(tmp, 'new'), {'widget_guard': 'DENY = "BLOCKED sprocket %s (rules/x.md): no"\n',
                                                    'sprocket_guard': WIDGET_GUARD})
        plant_transcript(tmp, 's1', [('2026-11-20T10:00:00Z', 'Bash', {'command': 'x'}, WIDGET_DENY, True)])
        roots, cache = [os.path.join(tmp, 'projects')], os.path.join(tmp, 'cache.json')
        first = gd.scan(roots, cache_path=cache, hooks_dir=old)
        second = gd.scan(roots, cache_path=cache, hooks_dir=new)
    S.check([r['hook'] for r in first['guards']] == ['widget_guard'] and [r['hook'] for r in second['guards']] == ['sprocket_guard']
            and second['coverage']['read'] == 0 and second['coverage']['cached'] == 1,
            'test_a_reworded_deny_reclassifies_from_the_cache_without_a_reread', repr((first['guards'], second['guards'])))


def test_an_unknown_wording_is_unattributed_and_a_named_script_is_its_hook():
    with tempfile.TemporaryDirectory() as tmp:
        signatures = gd.emitted_signatures(plant_hooks(os.path.join(tmp, 'hooks'), {'widget_guard': WIDGET_GUARD}))
    named = 'PreToolUse:Bash hook error: [python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pattern_enforcer.py"]: BLOCKED: gone'
    S.check(gd.attribute(DISPATCHED + 'a wording no hook source holds', signatures) == 'unattributed'
            and gd.attribute(named, signatures) == 'pattern_enforcer'
            and gd.attribute('Exit code 1 plain failure', signatures) is None,
            'test_an_unknown_wording_is_unattributed_and_a_named_script_is_its_hook')


def test_repeat_and_identical_count_later_denials_of_a_hook_in_a_session():
    with tempfile.TemporaryDirectory() as tmp:
        hooks = plant_hooks(os.path.join(tmp, 'hooks'), {'widget_guard': WIDGET_GUARD})
        plant_transcript(tmp, 'sA', [('2026-11-20T10:00:00Z', 'Bash', {'command': 'one'}, WIDGET_DENY, True),
                                     ('2026-11-20T10:00:05Z', 'Bash', {'command': 'one'}, WIDGET_DENY, True),
                                     ('2026-11-20T10:00:09Z', 'Bash', {'command': 'two'}, WIDGET_DENY, True)])
        plant_transcript(tmp, 'sB', [('2026-11-21T10:00:00Z', 'Bash', {'command': 'one'}, WIDGET_DENY, True)])
        found = gd.scan([os.path.join(tmp, 'projects')], hooks_dir=hooks)
    report = gd.hook_report(found['guards'])
    S.check(report == [{'hook': 'widget_guard', 'tool': 'Bash', 'denials': 4, 'sessions': 2, 'repeat': 2, 'identical': 1}],
            'test_repeat_and_identical_count_later_denials_of_a_hook_in_a_session', repr(report))


def test_the_window_keeps_only_the_last_days():
    rows = [{'hook': 'h', 'tool': 'Bash', 'day': day, 'session': 's', 'ts': day, 'fp': 'f'}
            for day in ('2026-10-01', '2026-10-26', '2026-11-25')]
    since = gd.window_start(30, gd.datetime(2026, 11, 25, 12, 0, tzinfo=gd.timezone.utc))
    S.check(since == '2026-10-27' and gd.hook_report(rows, since)[0]['denials'] == 1 and gd.window_start(None) is None,
            'test_the_window_keeps_only_the_last_days', repr(since))


def test_a_captured_recursive_delete_deny_belongs_to_the_loss_floor_source():
    captured = ('PreToolUse:Bash hook error: [command hook 4]: BLOCKED: Dangerous recursive delete (rm -r / -R / -rf) '
                "(CLAUDE.core.md §Shell Discipline: a recursive delete passes when it loses no git work and no peer's "
                "work). /elsewhere/data holds files no repository holds, and no permission check runs after this "
                "guard in this session (mode: none reported): report the target to your dispatcher.")
    S.check(gd.attribute(captured, gd.emitted_signatures()) == 'dangerous_shell_guard',
            'test_a_captured_recursive_delete_deny_belongs_to_the_loss_floor_source')


def _cli(*args):
    return subprocess.run([sys.executable, os.path.join(TOOLS, 'guard_denials.py'), *args], capture_output=True,
                          text=True, encoding='utf-8', errors='replace')


def test_cli_unknown_flag_exits_nonzero():
    S.check(_cli('--no-such-flag').returncode != 0, 'test_cli_unknown_flag_exits_nonzero')


def test_cli_missing_root_is_reported_as_a_gap():
    with tempfile.TemporaryDirectory() as tmp:
        done = _cli('--roots', os.path.join(tmp, 'absent'))
        coverage = json.loads(done.stdout.splitlines()[-1])
    S.check(coverage['gaps'] and coverage['files'] == 0, 'test_cli_missing_root_is_reported_as_a_gap', done.stdout)


def test_the_days_window_excludes_unknown_day_rows():
    rows = [{'hook': 'h', 'tool': 'Bash', 'day': 'unknown', 'session': 's', 'ts': '', 'fp': 'f'},
            {'hook': 'h', 'tool': 'Bash', 'day': '2026-11-25', 'session': 't', 'ts': '2026-11-25', 'fp': 'g'}]
    since = gd.window_start(30, gd.datetime(2026, 11, 25, 12, 0, tzinfo=gd.timezone.utc))
    rep = gd.hook_report(rows, since)
    S.check(rep == [{'hook': 'h', 'tool': 'Bash', 'denials': 1, 'sessions': 1, 'repeat': 0, 'identical': 0}],
            'test_the_days_window_excludes_unknown_day_rows: hook_report drops unknown days', repr(rep))
    with tempfile.TemporaryDirectory() as tmp:
        folder = os.path.join(tmp, 'projects', 'p')
        os.makedirs(folder)
        rows = [
            {'type': 'assistant', 'sessionId': 'sU',
             'message': {'content': [{'type': 'tool_use', 'id': 'u1', 'name': 'Bash',
                                      'input': {'command': 'x'}}]}},
            {'type': 'user', 'sessionId': 'sU',
             'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'u1', 'is_error': True,
                                      'content': 'BLOCKED foreground wait loop: x'}]}},
        ]
        with open(os.path.join(folder, 'sU.jsonl'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.writelines(json.dumps(r) + '\n' for r in rows)
        done = _cli('--roots', os.path.join(tmp, 'projects'), '--days', '3')
    lines = done.stdout.splitlines()
    S.check('wait-loop 0' in lines and 'calls 0' in lines,
            'test_the_days_window_excludes_unknown_day_rows: cli counts no unknown day in --days',
            repr(lines[:3] + lines[-2:]))


def test_the_deny_word_filter_reads_refused_armed_blocked_and_denied_wordings():
    with tempfile.TemporaryDirectory() as tmp:
        hooks = plant_hooks(os.path.join(tmp, 'hooks'), {
            'wide_guard': 'DENY = "Wide test run refused: %s -- %s."\n',
            'armed_guard': 'DENY = "/overnight is armed — no one is here to answer."\n',
            'blocked_guard': 'DENY = "The loss floor blocked the call."\n',
            'denied_guard': 'DENY = "Denied: %s is in the main checkout"\n',
        })
        signatures = gd.emitted_signatures(hooks)
        cases = [
            ('Wide test run refused: python3 -m pytest -- x.', 'wide_guard'),
            ('/overnight is armed — no one is here to answer.', 'armed_guard'),
            ('The loss floor blocked the call.', 'blocked_guard'),
            ('Denied: x is in the main checkout', 'denied_guard'),
        ]
        got = [(text[:22], gd.attribute(text, signatures)) for text, _who in cases]
    S.check(got == [(text[:22], who) for text, who in cases],
            'test_the_deny_word_filter_reads_refused_armed_blocked_and_denied_wordings', repr(got))


def test_the_most_specific_signature_attributes_and_a_loose_leading_hole_does_not():
    loose = 'DENY = "BLOCKED %s (CLAUDE.core.md §Shell Discipline: unreachable commits would be lost) — "\n'
    with tempfile.TemporaryDirectory() as tmp:
        hooks = plant_hooks(os.path.join(tmp, 'hooks'), {
            'dangerous_shell_guard': loose,
            'kill_guard': 'DENY = "BLOCKED kill (CLAUDE.core.md §Shell Discipline) — the target is not what a '
                          'truncated shell list shows."\n',
            'pre_bash_dispatch': 'DENY = "BLOCKED call (CLAUDE.core.md §Shell Discipline) — the loss floor took '
                                 'too long."\n',
        })
        signatures = gd.emitted_signatures(hooks)
    kill = DISPATCHED + 'BLOCKED kill (CLAUDE.core.md §Shell Discipline) — the target is not what a truncated shell list shows.'
    floor = DISPATCHED + 'BLOCKED call (CLAUDE.core.md §Shell Discipline) — the loss floor took too long.'
    own = DISPATCHED + ('BLOCKED `git branch -D` (CLAUDE.core.md §Shell Discipline: unreachable commits would be '
                        'lost) — force-deleting `x` would lose commits: y.')
    other = DISPATCHED + 'BLOCKED other (CLAUDE.core.md §Shell Discipline) — some reason'
    got = (gd.attribute(kill, signatures), gd.attribute(floor, signatures),
           gd.attribute(own, signatures), gd.attribute(other, signatures))
    S.check(got == ('kill_guard', 'pre_bash_dispatch', 'dangerous_shell_guard', 'unattributed'),
            'test_the_most_specific_signature_attributes_and_a_loose_leading_hole_does_not', repr(got))


def test_a_headerless_permission_decision_deny_is_attributed_to_its_hook():
    with tempfile.TemporaryDirectory() as tmp:
        hooks = plant_hooks(os.path.join(tmp, 'hooks'), {'widget_guard': WIDGET_GUARD})
        plant_transcript(tmp, 'sH', [('2026-11-20T10:00:00Z', 'Bash', {'command': 'x'},
                                      'BLOCKED widget a1 (rules/x.md): put it down', True)])
        found = gd.scan([os.path.join(tmp, 'projects')], hooks_dir=hooks)
    S.check([(row['hook'], row['tool']) for row in found['guards']] == [('widget_guard', 'Bash')],
            'test_a_headerless_permission_decision_deny_is_attributed_to_its_hook', repr(found['guards']))


def test_an_older_deny_wording_is_attributed_to_its_hook():
    with tempfile.TemporaryDirectory() as tmp:
        signatures = gd.emitted_signatures(plant_hooks(os.path.join(tmp, 'hooks'), {}))
    cases = [
        (DISPATCHED + 'A brief orders a wide run, refused at launch — `x`: `pytest` is wide.',
         'sidecar_dispatch_context'),
        (DISPATCHED + "BLOCKED wait: this caller's foreground loop waits total 31 minutes.",
         'foreground_wait_guard'),
        ('PreToolUse:Read hook error: [python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pre_read_dispatch.py"]: '
         '[file-size-block] big', 'file_size_preblock'),
        ('PreToolUse:Bash hook error: [bash-fidelity] The probe must be the whole command.', 'bash_backslash_fidelity'),
        ('PreToolUse:Workflow hook error: The provider guard failed while checking this Workflow call',
         'pre_workflow_dispatch'),
        ('PreToolUse:Workflow hook error: argsFile ".claude/scratch/run/args.json" is outside this checkout.',
         'pre_workflow_dispatch'),
    ]
    got = [gd.attribute(text, signatures) for text, _who in cases]
    S.check(got == [who for _text, who in cases],
            'test_an_older_deny_wording_is_attributed_to_its_hook', repr(got))


def test_a_deny_on_a_hyphenated_mcp_tool_is_counted():
    text = ('PreToolUse:mcp__plugin_semantic-search_semantic-search__search hook error: '
            '[python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pre_read_dispatch.py"]: BLOCKED widget a1 (rules/x.md): put it down')
    tool = 'mcp__plugin_semantic-search_semantic-search__search'
    with tempfile.TemporaryDirectory() as tmp:
        plant_transcript(tmp, 'sM', [('2026-11-20T10:00:00Z', tool, {'query': 'x'}, text, True)])
        found = gd.scan([os.path.join(tmp, 'projects')],
                        hooks_dir=plant_hooks(os.path.join(tmp, 'hooks'), {'widget_guard': WIDGET_GUARD}))
    S.check([(row['hook'], row['tool']) for row in found['guards']] == [('widget_guard', tool)],
            'test_a_deny_on_a_hyphenated_mcp_tool_is_counted', repr(found['guards']))


def test_the_same_command_write_deny_is_an_index_write_in_both_wordings():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hooks'))
    import dangerous_shell_guard as floor
    current = floor.SAME_COMMAND_WRITE % ('`git add a.txt`', 'it reads the index', '`git add a.txt`')
    older = 'BLOCKED commit (CLAUDE.core.md §Shell Discipline: an index write runs in its own Bash call) — `git add`'
    S.check(gd.classify(current) == 'index-write' and gd.classify(older) == 'index-write',
            'test_the_same_command_write_deny_is_an_index_write_in_both_wordings',
            repr((gd.classify(current), gd.classify(older))))


def test_a_client_sleep_block_is_labelled_client():
    with tempfile.TemporaryDirectory() as tmp:
        plant_transcript(tmp, 'sC', [('2026-11-20T10:00:00Z', 'Bash', {'command': 'x'},
                                      '<tool_use_error>Blocked: sleep 60 followed by: ls', True)])
        found = gd.scan([os.path.join(tmp, 'projects')], hooks_dir=plant_hooks(os.path.join(tmp, 'hooks'), {}))
    S.check(any(row['hook'] == 'client' and row['tool'] == 'Bash' for row in found['guards'])
            and any(row['cat'] == 'sleep-wait' for row in found['denials']),
            'test_a_client_sleep_block_is_labelled_client', repr(found['guards']))


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn):
            S.guard(name, fn)
    for failure in S.failures:
        print('FAIL detail: ' + failure)
    print('%d checks, %d failures' % (S.count, len(S.failures)))
    sys.exit(bool(S.failures))
