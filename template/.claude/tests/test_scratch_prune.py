"""scratch_prune.py contracts on planted scratch dirs, a planted git repo and a planted vault."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import _git_fixture  # noqa: E402
from _module_closure import copy_closure  # noqa: E402
import adaptation  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / '.claude/tools/scratch_prune.py'
spec = importlib.util.spec_from_file_location('scratch_prune', TOOL)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)

OLD = 30


def _git(repo, *args):
    subprocess.run(['git', '-C', str(repo), '-c', 'user.email=t@t', '-c', 'user.name=t',
                    '-c', 'core.autocrlf=false', *args],
                   check=True, capture_output=True, text=True)


def _force_remove(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def link(at, target):
    """A folder link as each system's own tools make it without extra rights: a junction on Windows, else a symlink."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at, target_is_directory=True)


def age(path, days):
    stamp = time.time() - days * 86400
    path = Path(path)
    targets = [path]
    if path.is_dir():
        for base, dirs, files in os.walk(path):
            targets += [Path(base) / name for name in dirs + files]
    for target in targets:
        try:
            os.utime(target, (stamp, stamp))
        except FileNotFoundError:
            continue  # git's background maintenance retires a transient lock between the walk and the touch


class ScratchPruneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, onexc=_force_remove)
        base = Path(self.temp)
        self.repo = base / 'repo'
        self.scratch = self.repo / '.claude' / 'scratch'
        self.scratch.mkdir(parents=True)
        self.vault = base / 'vault'
        # Every case reads the vault through a planted checkout's lock: the template and a fresh consumer have none.
        self.plant_checkout('Sample')
        self.docs = adaptation.vault_project_rel(prune.REPO).as_posix()
        (self.vault / self.docs).mkdir(parents=True)
        _git_fixture.init_repo(self.repo)
        self.write(self.repo / '.gitignore', '.claude/scratch/\n')
        self.write(self.repo / 'readme.md', 'fixture\n')
        _git_fixture.commit_all(self.repo, 'base')

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def entry(self, name, files=None, days=OLD):
        root = self.scratch / name
        for rel, text in (files or {'log.txt': 'log\n'}).items():
            self.write(root / rel, text)
        age(root, days)
        return root

    def track(self, rel, text):
        self.write(self.repo / rel, text)
        _git(self.repo, 'add', '--', rel)

    def inventory(self, keep_days=14):
        return prune.build_inventory(repo=self.repo, scratch=self.scratch,
                                     vault=self.vault, keep_days=keep_days)

    def rows(self, inv):
        return {row['name']: row for row in inv['rows']}

    def apply(self, inv, verdicts):
        inv_path = Path(self.temp) / 'inv.json'
        ver_path = Path(self.temp) / 'verdicts.json'
        inv_path.write_text(json.dumps(inv), encoding='utf-8')
        ver_path.write_text(json.dumps(verdicts), encoding='utf-8')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = prune.apply(prune._load_json(inv_path), prune._load_json(ver_path), Path(self.vault))
        return subprocess.CompletedProcess(['scratch_prune.py', 'apply'], code, out.getvalue(), err.getvalue())

    # --- inventory -----------------------------------------------------------

    def test_each_citation_form_is_keep_referenced(self):
        forms = {
            'fwd': 'see .claude/scratch/fwd/log.txt\n',
            'back': 'see .claude\\scratch\\back\\dumps\\x.dmp\n',
            'barefwd': 'see `scratch/barefwd/notes.md`\n',
            'bareback': 'see scratch\\bareback\\a.txt\n',
        }
        for name, text in forms.items():
            self.entry(name)
            self.track('mem/' + name + '.py', '# ' + text)
        rows = self.rows(self.inventory())
        for name in forms:
            with self.subTest(name=name):
                self.assertEqual('KEEP-REFERENCED', rows[name]['bucket'])
                self.assertIn('mem/' + name + '.py', rows[name]['referrers']['code'])

    def test_citation_only_in_untracked_file_is_keep_referenced(self):
        self.entry('peerwork')
        self.write(self.repo / 'plans/new_plan.py', '# evidence in .claude/scratch/peerwork/\n')
        row = self.rows(self.inventory())['peerwork']
        self.assertEqual('KEEP-REFERENCED', row['bucket'])
        self.assertIn('plans/new_plan.py', row['referencedBy'])

    def test_citation_in_vault_note_is_recorded_as_prose_and_keeps_nothing(self):
        self.entry('vaultcited')
        self.write(self.vault / self.docs / 'Notes/a.md',
                   'cited .claude/scratch/vaultcited/report.md\n')
        row = self.rows(self.inventory())['vaultcited']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertEqual([], row['referrers']['code'])
        self.assertEqual(1, len(row['referrers']['prose']))

    def test_prose_and_log_referrers_do_not_keep_an_entry(self):
        self.entry('plain')
        self.track('plans/p.md', 'see scratch/plain/a.txt\n')
        self.track('metrics.jsonl', '{"path": "scratch/plain/a.txt"}\n')
        self.track('notes.txt', 'scratch/plain/a.txt\n')
        row = self.rows(self.inventory())['plain']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertEqual(['metrics.jsonl', 'notes.txt', 'plans/p.md'], row['referrers']['prose'])

    def test_script_and_proof_referrers_keep_an_entry(self):
        for name, rel, text in (('byps', 'tools/t.ps1', '$x = ".claude/scratch/byps/a"\n'),
                                ('bysh', 'tools/t.sh', 'cat .claude/scratch/bysh/a\n'),
                                ('bycs', 'Tests/T.cs', '// scratch/bycs/a\n'),
                                ('bycfg', 'cfg.json', '{"p": "scratch/bycfg/a"}\n')):
            self.entry(name)
            self.track(rel, text)
        rows = self.rows(self.inventory())
        for name in ('byps', 'bysh', 'bycs', 'bycfg'):
            with self.subTest(name=name):
                self.assertEqual('KEEP-REFERENCED', rows[name]['bucket'])

    def test_recent_entry_is_keep_recent(self):
        self.entry('fresh', days=1)
        self.assertEqual('KEEP-RECENT', self.rows(self.inventory())['fresh']['bucket'])

    def test_one_recent_file_deep_inside_keeps_the_entry(self):
        root = self.entry('mostlyold', {'a/b/old.txt': 'x', 'a/c/new.txt': 'y'})
        age(root / 'a/c/new.txt', 1)
        self.assertEqual('KEEP-RECENT', self.rows(self.inventory())['mostlyold']['bucket'])

    def test_registered_worktree_is_keep_worktree(self):
        _git(self.repo, 'worktree', 'add', '-q', str(self.scratch / 'wt'))
        age(self.scratch / 'wt', OLD)
        row = self.rows(self.inventory())['wt']
        self.assertEqual('KEEP-WORKTREE', row['bucket'])
        self.assertEqual('worktree', row['git'])

    def real_repo(self, root, text='unique work', commit=True):
        root.mkdir(parents=True, exist_ok=True)
        _git_fixture.init_repo(root)
        self.write(root / 'f.txt', text)
        if commit:
            _git_fixture.commit_all(root, text)
        age(root, OLD)

    def test_nested_repo_with_a_commit_found_nowhere_else_is_keep_git(self):
        self.real_repo(self.scratch / 'clone' / 'deep' / 'inner')
        age(self.scratch / 'clone', OLD)
        row = self.rows(self.inventory())['clone']
        self.assertEqual('KEEP-GIT', row['bucket'])
        self.assertEqual('repo', row['git'])
        self.assertEqual(1, len(row['gitWork']))
        self.assertIn('1 commit', row['gitWork'][0])
        self.assertIn('inner', row['gitWork'][0])

    def test_repo_git_cannot_open_is_keep_git_and_never_judged_by_the_checkout_around_it(self):
        for name, damage in (('badhead', lambda git: self.write(git / 'HEAD', 'not a ref\n')),
                             ('norefs', lambda git: shutil.rmtree(git / 'refs'))):
            with self.subTest(name=name):
                self.real_repo(self.scratch / name / 'inner')
                damage(self.scratch / name / 'inner' / '.git')
                age(self.scratch / name, OLD)
                row = self.rows(self.inventory())[name]
                self.assertEqual('KEEP-GIT', row['bucket'])
                self.assertIn('unreadable repository', row['gitWork'][0])

    def test_repo_with_a_modified_tracked_file_is_keep_git(self):
        self.real_repo(self.scratch / 'dirty')
        self.write(self.scratch / 'dirty/f.txt', 'edited after the commit')
        age(self.scratch / 'dirty', OLD)
        row = self.rows(self.inventory())['dirty']
        self.assertEqual('KEEP-GIT', row['bucket'])
        self.assertTrue(any('modified' in item for item in row['gitWork']), row['gitWork'])

    def test_clean_copy_whose_commits_are_in_the_checkout_is_a_candidate(self):
        subprocess.run(['git', 'clone', '-q', str(self.repo), str(self.scratch / 'copy')],
                       check=True, capture_output=True)
        age(self.scratch / 'copy', OLD)
        row = self.rows(self.inventory())['copy']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertEqual('repo', row['git'])
        self.assertEqual([], row['gitWork'])

    def test_empty_git_shell_is_judged_like_any_row(self):
        root = self.entry('shell', {'a/f.txt': 'x'})
        (root / 'a' / '.git').mkdir()
        (root / 'a' / '.git' / 'objects').mkdir()
        age(root, OLD)
        row = self.rows(self.inventory())['shell']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertIsNone(row['git'])
        self.assertEqual(1, row['gitShells'])

    def test_repo_with_no_commit_and_no_files_is_a_candidate(self):
        self.real_repo(self.scratch / 'bare', commit=False)
        (self.scratch / 'bare/f.txt').unlink()
        age(self.scratch / 'bare', OLD)
        self.assertEqual('CANDIDATE', self.rows(self.inventory())['bare']['bucket'])

    def test_copied_worktree_whose_backpointer_names_elsewhere_is_not_git(self):
        _git(self.repo, 'worktree', 'add', '-q', str(self.repo / 'live'))
        copy = self.entry('copy', {'inner/blob.txt': 'x' * 50})
        shutil.copyfile(self.repo / 'live' / '.git', copy / 'inner' / '.git')
        age(copy, OLD)
        row = self.rows(self.inventory())['copy']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertIsNone(row['git'])

    def test_orphan_git_file_is_not_git(self):
        root = self.entry('orphan', {'inner/f.txt': 'x'})
        self.write(root / 'inner/.git', 'gitdir: ' + str(Path(self.temp) / 'missing-admin') + '\n')
        age(root, OLD)
        self.assertEqual('CANDIDATE', self.rows(self.inventory())['orphan']['bucket'])

    def test_nested_live_worktree_is_keep_worktree(self):
        root = self.entry('holder', {'x.txt': 'x'})
        _git(self.repo, 'worktree', 'add', '-q', str(root / 'inner'))
        age(root, OLD)
        self.assertEqual('KEEP-WORKTREE', self.rows(self.inventory())['holder']['bucket'])

    def test_git_directory_contents_still_count_toward_size(self):
        root = self.scratch / 'clone'
        self.real_repo(root)
        row = self.rows(self.inventory())['clone']
        self.assertEqual('KEEP-GIT', row['bucket'])
        self.assertGreater(row['bytes'], len('unique work') + 100)

    def test_old_unreferenced_entry_is_candidate(self):
        self.entry('junk', {'dump.json': '{}', 'b.md': 'bb', 'a.md': 'aaaa'})
        self.write(self.scratch / 'single.md', '# note\n')
        age(self.scratch / 'single.md', OLD)
        rows = self.rows(self.inventory())
        self.assertEqual('CANDIDATE', rows['junk']['bucket'])
        self.assertFalse(rows['junk']['unverified'])
        self.assertEqual(['junk/a.md', 'junk/b.md'], rows['junk']['proseFiles'])
        self.assertEqual('dir', rows['junk']['kind'])
        self.assertEqual(3, rows['junk']['files'])
        self.assertEqual('CANDIDATE', rows['single.md']['bucket'])
        self.assertEqual('file', rows['single.md']['kind'])
        self.assertEqual(['single.md'], rows['single.md']['proseFiles'])

    def test_mention_of_a_missing_entry_maps_to_nothing(self):
        self.entry('real')
        self.track('mem/x.py', '# see scratch/ghost/a.txt and scratch/real,\n')
        rows = self.rows(self.inventory())
        self.assertNotIn('ghost', rows)
        self.assertEqual('KEEP-REFERENCED', rows['real']['bucket'])

    def test_a_lane_sweeps_the_main_checkouts_scratch(self):
        self.entry('a')
        shutil.copy2(prune.REPO / '.claude/baseline.lock.json', self.repo / '.claude')
        _git_fixture.commit_all(self.repo, 'lock')
        lane, out = Path(self.temp) / 'lane', Path(self.temp) / 'lane.json'
        _git(self.repo, 'worktree', 'add', '-q', '--detach', str(lane))
        copy_closure(lane / '.claude', 'tools/scratch_prune.py')
        run = subprocess.run([sys.executable, '-B', str(lane / '.claude/tools/scratch_prune.py'), 'inventory',
                              '--vault', str(self.vault), '--out', str(out)], capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn('a', [row['name'] for row in json.loads(out.read_text(encoding='utf-8'))['rows']])

    def test_bucket_totals_reconcile_on_the_cli(self):
        self.entry('a')
        self.entry('b', days=1)
        self.entry('c')
        self.track('mem/c.md', 'scratch/c/x\n')
        out = Path(self.temp) / 'inv.json'
        # The command reads the vault folder from the lock of the checkout it sits in: run a copy in the planted one.
        copy_closure(prune.REPO / '.claude', 'tools/scratch_prune.py')
        tool = prune.REPO / '.claude/tools/scratch_prune.py'
        run = subprocess.run([sys.executable, '-B', str(tool), 'inventory', '--repo', str(self.repo),
                              '--scratch', str(self.scratch), '--vault', str(self.vault),
                              '--out', str(out)], capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        inv = json.loads(out.read_text(encoding='utf-8'))
        counts = inv['summary']['buckets']
        self.assertEqual(3, sum(bucket['count'] for bucket in counts.values()))
        self.assertEqual(inv['summary']['entries'], len(inv['rows']))
        self.assertEqual(sum(r['bytes'] for r in inv['rows']),
                         sum(bucket['bytes'] for bucket in counts.values()))
        self.assertIn('TOTAL', run.stdout)
        self.assertIn('vault inputs', run.stdout)

    def test_unreadable_vault_file_marks_candidates_unverified_and_apply_refuses(self):
        self.entry('junk')
        broken = self.write(self.vault / self.docs / 'broken.md', 'x\n')
        real_read = Path.read_bytes

        def read_bytes(path):
            if path == broken:
                raise PermissionError(13, 'Permission denied')
            return real_read(path)

        with mock.patch.object(Path, 'read_bytes', read_bytes):
            inv = self.inventory()
        row = self.rows(inv)['junk']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertTrue(row['unverified'])
        self.assertEqual(1, inv['vault']['unreadable'])
        run = self.apply(inv, {'junk': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertTrue((self.scratch / 'junk').exists())

    def test_archived_entry_folder_named_like_a_file_is_not_a_vault_input(self):
        self.entry('junk')
        month = time.strftime('%Y-%m')
        self.write(self.vault / self.docs / 'Archived/Scratch' / month
                   / 'notes.md' / 'notes.md', '# archived\n')
        inv = self.inventory()
        self.assertEqual(0, inv['vault']['unreadable'])
        self.assertFalse(self.rows(inv)['junk']['unverified'])

    def test_absent_vault_marks_candidates_unverified(self):
        self.entry('junk')
        shutil.rmtree(self.vault)
        inv = self.inventory()
        self.assertTrue(self.rows(inv)['junk']['unverified'])
        self.assertTrue(inv['vault']['absent'])

    # --- the vault folder comes from the `vault_project_dir` key --------------

    def plant_checkout(self, project, key=None):
        """A checkout whose lock names `project` (and whose adaptation.json sets `key`), used as the tool's REPO."""
        checkout = Path(self.temp) / 'checkout'
        self.write(checkout / '.claude/baseline.lock.json', json.dumps({'substitutions': {
            '{' + '{VAULT_ROOT}' + '}': str(self.vault), '{' + '{PROJECT_NAME}' + '}': project}}))
        if key:
            self.write(checkout / '.claude/skills/project_subsystems/adaptation.json',
                       json.dumps({'vault_project_dir': key}))
        adaptation._CACHE.clear()
        patcher = mock.patch.object(prune, 'REPO', checkout)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(adaptation._CACHE.clear)

    def test_the_vault_notes_read_are_the_projects_folder_not_a_fixed_one(self):
        self.plant_checkout('Other', 'Notes/{project}/Agent')
        self.entry('vaultcited')
        self.write(self.vault / 'Notes/Other/Agent/a.md', 'cited .claude/scratch/vaultcited/report.md\n')
        self.write(self.vault / self.docs / 'decoy.md', 'cited .claude/scratch/decoy/report.md\n')
        self.entry('decoy')
        inv = self.inventory()
        rows = self.rows(inv)
        self.assertEqual(1, len(rows['vaultcited']['referrers']['prose']))
        self.assertEqual([], rows['decoy']['referrers']['prose'])
        self.assertEqual(1, inv['vault']['read'])
        self.assertFalse(inv['vault']['absent'])

    def test_an_archive_lands_under_the_projects_folder_not_a_fixed_one(self):
        self.plant_checkout('Other')
        root = self.entry('study', {'findings.md': '# F1\n'})
        dest = prune.archive_entry(root, self.scratch, self.vault, None)[0]
        self.assertEqual(self.vault / 'DevProjects/Other/Claude/Archived/Scratch' / time.strftime('%Y-%m') / 'study', dest)
        self.assertTrue((dest / 'findings.md').is_file())

    def test_a_checkout_whose_lock_names_no_project_stops_with_the_lock_named(self):
        checkout = Path(self.temp) / 'bare_checkout'
        checkout.mkdir()
        with mock.patch.object(prune, 'REPO', checkout):
            with self.assertRaises(ValueError) as caught:
                self.inventory()
        self.assertIn('baseline.lock.json', str(caught.exception))

    def test_the_command_refuses_with_the_lock_named_when_the_vault_folder_is_unknown(self):
        checkout = Path(self.temp) / 'bare_checkout'
        checkout.mkdir()
        out = io.StringIO()
        with mock.patch.object(prune, 'REPO', checkout), contextlib.redirect_stdout(out):
            code = prune.main(['inventory', '--vault', str(self.vault), '--repo', str(self.repo),
                               '--scratch', str(self.scratch)])
        self.assertEqual(2, code)
        self.assertIn('REFUSED', out.getvalue())
        self.assertIn('baseline.lock.json', out.getvalue())

    # --- a task record's decision evidence holds the scratch entry it cites ------

    def plant_task_record(self, decisions, archived=None, task_id='drive-x'):
        """A task record store holding one record; the tool's inventory and apply both read it through the env."""
        store = Path(self.temp) / 'tasks'
        self.write(store / (task_id + '.json'), json.dumps({'task_id': task_id, 'decisions': decisions,
                                                             'archived': archived or []}))
        patcher = mock.patch.dict(os.environ, {'HARNESS_TASK_RECORD_DIR': str(store)})
        patcher.start()
        self.addCleanup(patcher.stop)
        return (store / (task_id + '.json')).resolve().as_posix()

    def test_a_live_decisions_evidence_item_holds_the_scratch_entry_it_cites(self):
        for name in ('relcited', 'abscited', 'pathcited', 'uncited'):
            self.entry(name)
        record = self.plant_task_record([
            {'id': 'D1', 'evidence_items': [
                {'file': '.claude/scratch/relcited/out/a.json', 'quote': 'x'},
                {'file': str(self.scratch / 'abscited' / 'b.md').replace('/', '\\'), 'quote': 'y'},
                {'path': 'scratch/pathcited/c.md', 'quote': 'z'},
                {'command': 'true', 'output': 'scratch/uncited is only named in a command output'}]}])
        rows = self.rows(self.inventory())
        for name in ('relcited', 'abscited', 'pathcited'):
            with self.subTest(name=name):
                self.assertEqual('KEEP-REFERENCED', rows[name]['bucket'])
                self.assertEqual([record], rows[name]['referrers']['code'])
        self.assertEqual('CANDIDATE', rows['uncited']['bucket'])

    def test_a_flat_evidence_row_of_a_live_decision_holds_the_scratch_entry_it_cites(self):
        self.entry('flatcited')
        self.entry('other')
        self.plant_task_record([{'id': 'D1', 'evidence': [{'path': '.claude/scratch/flatcited/f.txt', 'sha256': 'x'}]}])
        rows = self.rows(self.inventory())
        self.assertEqual('KEEP-REFERENCED', rows['flatcited']['bucket'])
        self.assertEqual('CANDIDATE', rows['other']['bucket'])

    def test_a_superseded_decisions_evidence_holds_nothing(self):
        self.entry('closedcite')
        self.plant_task_record([], archived=[
            {'id': 'D1', 'supersededBy': 'D2', 'evidence_items': [{'file': '.claude/scratch/closedcite/a.md', 'quote': 'x'}]}])
        self.assertEqual('CANDIDATE', self.rows(self.inventory())['closedcite']['bucket'])

    def test_a_record_cited_after_the_inventory_makes_apply_skip_the_row(self):
        root = self.entry('junk')
        inv = self.inventory()
        self.plant_task_record([{'id': 'D1', 'evidence_items': [{'file': '.claude/scratch/junk/log.txt', 'quote': 'log'}]}])
        run = self.apply(inv, {'junk': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertTrue(root.exists(), run.stdout + run.stderr)
        self.assertIn('skipped=1', run.stdout)

    def test_a_missing_or_unparseable_record_holds_nothing_and_stops_nothing(self):
        self.entry('junk')
        store = Path(self.temp) / 'tasks'
        self.write(store / 'broken.json', '{not json')
        with mock.patch.dict(os.environ, {'HARNESS_TASK_RECORD_DIR': str(store)}):
            self.assertEqual('CANDIDATE', self.rows(self.inventory())['junk']['bucket'])
        with mock.patch.dict(os.environ, {'HARNESS_TASK_RECORD_DIR': str(Path(self.temp) / 'absent')}):
            self.assertEqual('CANDIDATE', self.rows(self.inventory())['junk']['bucket'])

    # --- a sidecar record the metrics archive has not consumed holds its entry ---

    def plant_archive(self, rows, raw=None):
        """The metrics archive the tool reads, planted at the path `orchestration_metrics.ARCHIVE` names."""
        import orchestration_metrics as metrics
        path = Path(self.temp) / 'archive.jsonl'
        self.write(path, raw if raw is not None else ''.join(json.dumps(r) + '\n' for r in rows))
        patcher = mock.patch.object(metrics, 'ARCHIVE', str(path))
        patcher.start()
        self.addCleanup(patcher.stop)
        return path

    def sidecar_entry(self, name, label='job1', launch='L1'):
        record = {'label': label, 'launchId': launch, 'timestamp': '2026-12-01T00:00:00Z',
                  'parentSessionId': 'sess', 'exitCode': 0}
        return self.entry(name, {'out/' + label + '.record.json': json.dumps(record), 'out/note.txt': 'x'})

    def test_an_entry_holding_a_record_the_archive_lacks_is_held_until_the_archive_has_it(self):
        self.sidecar_entry('owed')
        self.entry('plain')
        archive = self.plant_archive([{'run': 'sidecar-OTHER', 'label': 'job1'}])
        rows = self.rows(self.inventory())
        self.assertEqual('KEEP-REFERENCED', rows['owed']['bucket'])
        self.assertEqual(['.claude/scratch/owed/out/job1.record.json'], rows['owed']['referrers']['code'])
        self.assertEqual('CANDIDATE', rows['plain']['bucket'])
        self.write(archive, json.dumps({'run': 'sidecar-L1', 'label': 'job1'}) + '\n')
        rows = self.rows(self.inventory())
        self.assertEqual('CANDIDATE', rows['owed']['bucket'])
        self.assertFalse(rows['owed']['unverified'])

    def test_an_ignored_run_is_not_owed(self):
        self.sidecar_entry('ignored')
        self.plant_archive([{'run': 'sidecar-L1', 'ignored': True}])
        self.assertEqual('CANDIDATE', self.rows(self.inventory())['ignored']['bucket'])

    def test_an_unreadable_archive_or_record_leaves_the_candidate_unverified(self):
        self.sidecar_entry('owed')
        self.plant_archive([], raw=json.dumps({'run': 'sidecar-L1', 'label': 'job1'}) + '\n{not json\n')
        row = self.rows(self.inventory())['owed']
        self.assertEqual('CANDIDATE', row['bucket'])
        self.assertTrue(row['unverified'])
        self.plant_archive([{'run': 'sidecar-L1', 'label': 'job1'}])
        self.entry('broken', {'x.record.json': '{not json'})
        rows = self.rows(self.inventory())
        self.assertTrue(rows['broken']['unverified'])
        self.assertFalse(rows['owed']['unverified'])

    # --- apply ---------------------------------------------------------------

    def test_delete_removes_entry_with_read_only_nested_file(self):
        root = self.entry('junk', {'sub/locked.txt': 'x'})
        os.chmod(root / 'sub/locked.txt', stat.S_IREAD)
        age(root, OLD)
        run = self.apply(self.inventory(), {'junk': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(root.exists())
        self.assertIn('deleted=1', run.stdout)

    def test_apply_cli_parses_and_exits_zero(self):
        root = self.entry('junk')
        inv_path = Path(self.temp) / 'cli-inv.json'
        ver_path = Path(self.temp) / 'cli-ver.json'
        inv_path.write_text(json.dumps(self.inventory()), encoding='utf-8')
        ver_path.write_text(json.dumps({'junk': {'verdict': 'DELETE', 'reason': 'no prose'}}), encoding='utf-8')
        # The command reads the vault folder from the lock of the checkout it sits in: run a copy in the planted one.
        copy_closure(prune.REPO / '.claude', 'tools/scratch_prune.py')
        tool = prune.REPO / '.claude/tools/scratch_prune.py'
        run = subprocess.run([sys.executable, '-B', str(tool), 'apply', '--inventory', str(inv_path),
                              '--verdicts', str(ver_path), '--vault', str(self.vault)],
                             capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn('deleted=1', run.stdout)
        self.assertFalse(root.exists())

    def test_archive_copies_prose_to_vault_then_removes_entry(self):
        root = self.entry('study', {'findings.md': '# F1 result\n', 'sub/more.md': 'm\n', 'raw.json': '{}'})
        run = self.apply(self.inventory(), {'study': {'verdict': 'ARCHIVE', 'reason': 'F1 measurement'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        month = time.strftime('%Y-%m')
        dest = self.vault / self.docs / 'Archived/Scratch' / month / 'study'
        self.assertEqual('# F1 result\n', (dest / 'findings.md').read_text(encoding='utf-8'))
        self.assertTrue((dest / 'sub/more.md').exists())
        self.assertFalse((dest / 'raw.json').exists())
        self.assertFalse(root.exists())
        self.assertIn('archived=1', run.stdout)

    def test_archive_masks_a_key_shape_and_reports_the_count_per_file(self):
        token = 'ghp_' + 'a1B2c3' * 6
        self.entry('leaky', {'notes.md': 'before ' + token + ' after\n', 'clean.md': 'fine\n'})
        run = self.apply(self.inventory(), {'leaky': {'verdict': 'ARCHIVE', 'reason': 'x'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        dest = (self.vault / self.docs / 'Archived/Scratch' / time.strftime('%Y-%m') / 'leaky')
        archived = (dest / 'notes.md').read_bytes()
        self.assertNotIn(token.encode(), archived)
        self.assertIn(b'before ', archived)
        self.assertEqual(b'fine\n', (dest / 'clean.md').read_bytes())
        self.assertNotIn(token, run.stdout + run.stderr)
        self.assertIn('notes.md', run.stdout)
        self.assertFalse((self.scratch / 'leaky').exists())

    def test_failed_archive_copy_leaves_entry(self):
        root = self.entry('study', {'findings.md': '# F1\n'})
        inv = self.inventory()
        month = time.strftime('%Y-%m')
        blocker = self.vault / self.docs / 'Archived/Scratch' / month / 'study'
        self.write(blocker, 'a file where the archive dir must go\n')
        run = self.apply(inv, {'study': {'verdict': 'ARCHIVE', 'reason': 'F1'}})
        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertTrue((root / 'findings.md').exists())
        self.assertIn('failed=1', run.stdout)

    def test_drifted_row_is_skipped(self):
        root = self.entry('junk')
        inv = self.inventory()
        self.write(root / 'late.txt', 'touched after the snapshot\n')
        run = self.apply(inv, {'junk': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertTrue(root.exists())
        self.assertIn('skipped=1', run.stdout)

    def test_newly_referenced_row_is_skipped(self):
        root = self.entry('junk')
        inv = self.inventory()
        self.write(self.repo / 'tools/p.py', '# now reads scratch/junk/log.txt\n')
        run = self.apply(inv, {'junk': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertTrue(root.exists())
        self.assertIn('skipped=1', run.stdout)

    def test_verdict_naming_a_row_not_in_the_inventory_is_refused(self):
        root = self.entry('junk')
        run = self.apply(self.inventory(), {
            'ghost': {'verdict': 'DELETE', 'reason': 'x'},
            'junk': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertIn('ghost', run.stdout + run.stderr)
        self.assertTrue(root.exists())

    def test_delete_on_a_prose_cited_row_is_carried_out(self):
        root = self.entry('cited')
        self.track('plans/p.md', 'old plan: scratch/cited/log.txt\n')
        run = self.apply(self.inventory(), {'cited': {'verdict': 'DELETE', 'reason': 'only an old plan'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(root.exists())

    def test_delete_on_an_empty_shell_row_is_carried_out(self):
        root = self.entry('shell', {'a/f.txt': 'x'})
        (root / 'a' / '.git').mkdir()
        age(root, OLD)
        run = self.apply(self.inventory(), {'shell': {'verdict': 'DELETE', 'reason': 'shell'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(root.exists())

    def test_delete_on_a_referenced_or_recent_row_is_carried_out_when_the_judge_saw_its_facts(self):
        root = self.entry('read')
        self.track('tools/r.py', '# reads scratch/read/a\n')
        recent = self.entry('recent', days=1)
        inv = self.inventory()
        self.assertEqual(['KEEP-REFERENCED', 'KEEP-RECENT'],
                         [self.rows(inv)[n]['bucket'] for n in ('read', 'recent')])
        run = self.apply(inv, {'read': {'verdict': 'DELETE', 'reason': 'reader is dead code'},
                               'recent': {'verdict': 'DELETE', 'reason': 'scratch note'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(root.exists(), run.stdout)
        self.assertFalse(recent.exists(), run.stdout)
        self.assertIn('deleted=2', run.stdout)

    def test_a_verdict_never_removes_a_row_that_holds_git_work(self):
        self.real_repo(self.scratch / 'work')
        self.write(self.scratch / 'work/notes.md', '# findings\n')
        inv = self.inventory()
        self.assertEqual('KEEP-GIT', self.rows(inv)['work']['bucket'])
        for verdict in ('DELETE', 'ARCHIVE'):
            run = self.apply(inv, {'work': {'verdict': verdict, 'reason': 'fixture commit, nothing needed'}})
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertTrue((self.scratch / 'work').exists(), verdict + ': ' + run.stdout)
            self.assertIn('skipped=1', run.stdout)
            self.assertIn('git work', run.stdout)
        self.assertFalse((self.vault / self.docs / 'Archived/Scratch').exists())

    def test_a_keep_verdict_on_a_git_work_row_is_kept(self):
        self.real_repo(self.scratch / 'work')
        run = self.apply(self.inventory(), {'work': {'verdict': 'KEEP', 'reason': 'the owner decides'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertTrue((self.scratch / 'work').exists())
        self.assertIn('kept=1', run.stdout)

    def test_new_git_work_since_the_inventory_skips_the_row(self):
        self.real_repo(Path(self.temp) / 'origin_store')
        work = self.scratch / 'work'
        subprocess.run(['git', 'clone', '-q', str(Path(self.temp) / 'origin_store'), str(work)], check=True,
                       capture_output=True)
        age(work, OLD)
        inv = self.inventory()
        self.assertEqual([], self.rows(inv)['work']['gitWork'])
        self.write(work / 'g.txt', 'new')
        _git(work, 'add', '-A')
        _git(work, 'commit', '-q', '-m', 'later')
        run = self.apply(self.stamped(inv, 'work'), {'work': {'verdict': 'DELETE', 'reason': 'x'}})
        self.assertTrue(work.exists())
        self.assertIn('skipped=1', run.stdout)
        self.assertIn('holds git work', run.stdout)

    def stamped(self, inv, name):
        """The inventory with the row's newest mtime set to the entry's own now, so only its git work can stop it."""
        row = next(r for r in inv['rows'] if r['name'] == name)
        row['newestMtime'] = self.rows(self.inventory())[name]['newestMtime']
        return inv

    def test_a_code_referrer_added_since_the_inventory_skips_the_row(self):
        root = self.entry('read')
        self.track('tools/old.py', '# reads scratch/read/a\n')
        inv = self.inventory()
        self.track('tools/new.py', '# also reads scratch/read/b\n')
        run = self.apply(inv, {'read': {'verdict': 'DELETE', 'reason': 'x'}})
        self.assertTrue(root.exists())
        self.assertIn('skipped=1', run.stdout)

    def test_commits_on_a_remote_of_the_nested_repo_are_not_work(self):
        origin = Path(self.temp) / 'origin_store'
        self.real_repo(origin)
        subprocess.run(['git', 'clone', '-q', str(origin), str(self.scratch / 'pushed')],
                       check=True, capture_output=True)
        age(self.scratch / 'pushed', OLD)
        row = self.rows(self.inventory())['pushed']
        self.assertEqual([], row['gitWork'], row['gitWork'])
        self.assertEqual('CANDIDATE', row['bucket'])

    def test_inventory_leaves_every_file_mtime_of_a_nested_repo_alone(self):
        self.real_repo(self.scratch / 'quiet')
        # Settle git's own stat cache first: the first `git status` after the fixture is aged rewrites
        # `.git/index` because the cached stats are stale, and that is git's write, not the inventory's.
        _git(self.scratch / 'quiet', 'status', '--porcelain')

        def stamps():
            return {str(p): p.stat().st_mtime for p in (self.scratch / 'quiet').rglob('*')}

        before = stamps()
        self.inventory()
        self.assertEqual(before, stamps())

    def test_line_ending_only_changes_are_not_work(self):
        self.real_repo(self.scratch / 'eol', text='one\ntwo\n')
        subprocess.run(['git', 'clone', '-q', str(self.scratch / 'eol'), str(self.scratch / 'eolcopy')],
                       check=True, capture_output=True)
        self.write(self.scratch / 'eolcopy/f.txt', 'one\r\ntwo\r\n')
        _git(self.scratch / 'eolcopy', 'config', 'core.autocrlf', 'false')
        age(self.scratch / 'eolcopy', OLD)
        rows = self.rows(self.inventory())
        self.assertEqual([], rows['eolcopy']['gitWork'], rows['eolcopy']['gitWork'])
        self.assertEqual('KEEP-GIT', rows['eol']['bucket'])

    def test_registered_worktree_row_is_removed_through_git(self):
        wt = self.scratch / 'wt'
        _git(self.repo, 'worktree', 'add', '-q', str(wt))
        self.write(wt / 'untracked.txt', 'x')
        age(wt, OLD)
        run = self.apply(self.inventory(), {'wt': {'verdict': 'DELETE', 'reason': 'done'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(wt.exists())
        self.assertEqual(1, self.worktree_count())

    def test_nested_registered_worktree_is_removed_through_git(self):
        root = self.entry('holder', {'x.txt': 'x'})
        _git(self.repo, 'worktree', 'add', '-q', str(root / 'inner'))
        age(root, OLD)
        run = self.apply(self.inventory(), {'holder': {'verdict': 'DELETE', 'reason': 'done'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse(root.exists())
        self.assertEqual(1, self.worktree_count())

    def test_removing_a_link_leaves_what_it_points_at(self):
        outside = self.repo / 'lanes'
        wt = outside / 'peer'
        _git(self.repo, 'worktree', 'add', '-q', str(wt))
        self.write(wt / 'unsaved.txt', 'held nowhere else')
        link(self.scratch / 'to_lanes', outside)
        link(self.entry('holder', {'x.txt': 'x'}) / 'inner', outside)
        inv = self.inventory()
        self.assertIsNone(self.rows(inv)['to_lanes']['git'], 'the worktree is not in the link')
        run = self.apply(inv, {name: {'verdict': 'DELETE', 'reason': 'done'} for name in ('to_lanes', 'holder')})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual('held nowhere else', (wt / 'unsaved.txt').read_text(encoding='utf-8'))
        self.assertEqual(2, self.worktree_count())
        for name in ('to_lanes', 'holder'):
            self.assertFalse(os.path.lexists(self.scratch / name), run.stdout)

    def test_a_worktree_with_an_uncommitted_edit_is_never_removed(self):
        self.track('kept.txt', 'as committed\n')
        _git_fixture.commit_all(self.repo, 'kept')
        for name, inside in (('wt', '.'), ('holder', 'inner')):
            wt = self.scratch / name / inside
            _git(self.repo, 'worktree', 'add', '-q', str(wt))
            self.write(wt / 'kept.txt', 'edited here only\n')
            inv = self.inventory()
            self.assertEqual('KEEP-WORKTREE', self.rows(inv)[name]['bucket'])
            for verdict in ('DELETE', 'ARCHIVE'):
                run = self.apply(inv, {name: {'verdict': verdict, 'reason': 'done'}})
                self.assertEqual('edited here only\n', (wt / 'kept.txt').read_text(encoding='utf-8'), run.stdout)
                self.assertIn('skipped=1', run.stdout)
                self.assertIn('holds git work', run.stdout)

    def test_a_worktree_whose_commit_no_ref_holds_is_never_removed(self):
        wt = self.scratch / 'wt'
        _git(self.repo, 'worktree', 'add', '-q', '--detach', str(wt))
        self.write(wt / 'new.txt', 'x')
        _git_fixture.commit_all(wt, 'on no branch')
        run = self.apply(self.inventory(), {'wt': {'verdict': 'DELETE', 'reason': 'done'}})
        self.assertTrue(wt.exists(), run.stdout)
        self.assertIn('holds git work', run.stdout)
        _git(wt, 'branch', 'held')
        run = self.apply(self.inventory(), {'wt': {'verdict': 'DELETE', 'reason': 'done'}})
        self.assertFalse(wt.exists(), run.stdout)

    def worktree_count(self):
        listing = subprocess.run(['git', '-C', str(self.repo), 'worktree', 'list', '--porcelain'],
                                 capture_output=True, text=True).stdout
        return sum(1 for line in listing.splitlines() if line.startswith('worktree '))

    def test_archive_with_named_files_copies_only_those(self):
        root = self.entry('big', {'keep/oracle.cs': 'class A{}', 'keep/n.md': '# n', 'bulk/x.bin': 'b' * 50,
                                  'other.md': '# other'})
        run = self.apply(self.inventory(), {'big': {'verdict': 'ARCHIVE', 'reason': 'oracles',
                                                    'archiveFiles': ['keep/oracle.cs', 'keep/n.md']}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        dest = self.vault / self.docs / 'Archived/Scratch' / time.strftime('%Y-%m') / 'big'
        self.assertEqual('class A{}', (dest / 'keep/oracle.cs').read_text(encoding='utf-8'))
        self.assertTrue((dest / 'keep/n.md').exists())
        self.assertFalse((dest / 'other.md').exists())
        self.assertFalse((dest / 'bulk/x.bin').exists())
        self.assertFalse(root.exists())

    def test_archive_naming_a_missing_file_leaves_the_entry(self):
        root = self.entry('big', {'a.md': '# a'})
        run = self.apply(self.inventory(), {'big': {'verdict': 'ARCHIVE', 'reason': 'x',
                                                    'archiveFiles': ['a.md', 'gone.md']}})
        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertTrue((root / 'a.md').exists())

    def test_archive_file_list_escaping_the_entry_is_refused_before_any_action(self):
        root = self.entry('big', {'a.md': '# a'})
        other = self.entry('other')
        self.write(self.scratch / 'secret.md', 's')
        run = self.apply(self.inventory(), {
            'big': {'verdict': 'ARCHIVE', 'reason': 'x', 'archiveFiles': ['../secret.md']},
            'other': {'verdict': 'DELETE', 'reason': 'x'}})
        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertTrue(root.exists())
        self.assertTrue(other.exists())

    def test_archive_file_list_on_a_delete_verdict_is_refused(self):
        root = self.entry('big', {'a.md': '# a'})
        run = self.apply(self.inventory(), {'big': {'verdict': 'DELETE', 'reason': 'x',
                                                    'archiveFiles': ['a.md']}})
        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertTrue(root.exists())

    def test_missing_verdict_aborts_before_any_action(self):
        first = self.entry('junk1')
        second = self.entry('junk2')
        run = self.apply(self.inventory(), {'junk1': {'verdict': 'DELETE', 'reason': 'no prose'}})
        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertIn('junk2', run.stdout + run.stderr)
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())

    def test_keep_verdict_keeps_entry(self):
        root = self.entry('junk')
        run = self.apply(self.inventory(), {'junk': {'verdict': 'KEEP', 'reason': 'owner asked'}})
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertTrue(root.exists())
        self.assertIn('kept=1', run.stdout)


    # --- trim ----------------------------------------------------------------

    def trim(self, keep_days=14, bulk_bytes=100):
        return prune.trim_bulk(repo=self.repo, scratch=self.scratch, keep_days=keep_days, bulk_bytes=bulk_bytes)

    def test_trim_deletes_old_bulk_file_in_a_cited_entry_and_keeps_its_text(self):
        root = self.entry('bootcrash', {'dumps/a.dmp': 'x' * 200, 'notes.md': 'finding\n', 'small.log': 'ok\n'})
        self.track('tools/reader.py', '# reads .claude/scratch/bootcrash/notes.md\n')
        removed, failed = self.trim()
        self.assertEqual([root / 'dumps/a.dmp'], [path for path, _ in removed])
        self.assertEqual([], failed)
        self.assertFalse((root / 'dumps/a.dmp').exists())
        self.assertTrue((root / 'notes.md').exists())
        self.assertTrue((root / 'small.log').exists())
        self.assertEqual('KEEP-REFERENCED', self.rows(self.inventory())['bootcrash']['bucket'])

    def test_trim_keeps_a_bulk_file_younger_than_the_keep_window(self):
        root = self.entry('fresh', {'a.dmp': 'x' * 200}, days=2)
        removed, _ = self.trim()
        self.assertEqual([], removed)
        self.assertTrue((root / 'a.dmp').exists())

    def test_trim_keeps_markdown_whatever_its_size(self):
        root = self.entry('prose', {'big.md': 'x' * 200})
        removed, _ = self.trim()
        self.assertEqual([], removed)
        self.assertTrue((root / 'big.md').exists())

    def test_trim_skips_a_nested_git_checkout(self):
        root = self.entry('clone', {'deep/blob.bin': 'x' * 200})
        (root / 'deep/.git').mkdir()
        self.write(root / 'deep/.git/HEAD', 'ref: refs/heads/main\n')
        age(root, OLD)
        removed, _ = self.trim()
        self.assertEqual([], removed)
        self.assertTrue((root / 'deep/blob.bin').exists())

    def test_trim_skips_a_registered_worktree(self):
        _git(self.repo, 'worktree', 'add', '-q', str(self.scratch / 'wt'))
        self.write(self.scratch / 'wt/blob.bin', 'x' * 200)
        age(self.scratch / 'wt', OLD)
        removed, _ = self.trim()
        self.assertEqual([], removed)

    def test_trim_leaves_a_top_level_file_to_the_candidate_path(self):
        path = self.write(self.scratch / 'loose.bin', 'x' * 200)
        age(path, OLD)
        removed, _ = self.trim()
        self.assertEqual([], removed)
        self.assertTrue(path.exists())

    def test_trim_cli_reports_and_exits_zero(self):
        root = self.entry('dumpy', {'a.dmp': 'x' * 200})
        run = subprocess.run([sys.executable, '-B', str(TOOL), 'trim', '--repo', str(self.repo),
                              '--bulk-bytes', '100'], capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn('TRIMMED', run.stdout)
        self.assertFalse((root / 'a.dmp').exists())


class GitCallTimeoutTests(unittest.TestCase):
    """Removing a registered worktree scales with the tree it deletes, so that call carries no fixed cap: 30 s cut
    real work on this repo (8.7 s worktree add, 7.8 s submodule update on a quiet machine, slower under load)."""

    def test_a_worktree_remove_carries_no_fixed_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / 'repo'
            entry = Path(td) / 'scratch' / 'lane'
            entry.mkdir(parents=True)
            repo.mkdir()
            seen = []

            def fake_run(argv, **kwargs):
                seen.append((list(argv), kwargs))
                return subprocess.CompletedProcess(argv, 0, b'', b'')

            with mock.patch.object(prune.git_run.__globals__['subprocess'], 'run', fake_run), \
                    mock.patch.object(prune, 'registered_worktrees', lambda _repo: [entry]):
                prune.remove_entry_with_worktrees(entry, repo)
            removes = [kwargs for args, kwargs in seen if list(args[1:3]) == ['worktree', 'remove']]
            self.assertTrue(removes, seen)
            self.assertIsNone(removes[0].get('timeout'))


if __name__ == '__main__':
    unittest.main()
