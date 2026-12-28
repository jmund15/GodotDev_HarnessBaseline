"""Vault edits carried from a cloud checkout to the live vault: open, land, merge, receipt, and the mirror's view.

One bare origin holds both the `main` branch a checkout lands on and the `vault` branch a machine syncs, as in use.
"""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from _git_fixture import built
from _hook_call import copy_repo
from _module_closure import copy_closure

# The vault's pre-commit hook runs the tool as its own process, so the staged copy carries the planted project's config.
_STAGE = tempfile.TemporaryDirectory()
copy_closure(_STAGE.name, 'tools/vault_sync.py', flat=True)
TOOL = Path(_STAGE.name) / 'vault_sync.py'
(TOOL.parent / 'vault_sync.project.json').write_text(
    json.dumps({'folders': ['Proj'], 'gitDirName': 'vault-git-test', 'taskName': 'VaultSyncTest'}), encoding='utf-8')
_HERE, _CWD = Path.cwd(), tempfile.mkdtemp(prefix='vault_outbox_cwd_')
os.chdir(_CWD)
atexit.register(lambda: (os.chdir(_HERE), shutil.rmtree(_CWD, ignore_errors=True)))
spec = importlib.util.spec_from_file_location('vault_sync', TOOL)
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)
PAGE = 'one\ntwo\nthree\nfour\nfive\nsix\nseven\n'


def git(*args, git_dir=None):
    base = ['git', '-c', 'user.email=t@t', '-c', 'user.name=t'] + (['--git-dir', str(git_dir)] if git_dir else [])
    return subprocess.run(base + [str(a) for a in args], check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def _build(folder):
    remote, vault, git_dir = folder / 'remote.git', folder / 'pc' / 'DevProjects', folder / 'pc' / 'gitdir'
    git('init', '-q', '--bare', '-b', 'main', remote)
    vault.mkdir(parents=True)
    vs.init(vault, git_dir, str(remote))
    write(vault / 'Proj/a.md', PAGE)
    write(vault / 'Proj/b.md', 'other\n')
    assert vs.sync(vault, git_dir, first_push=True)[0] == 0
    cloud = folder / 'cloud'
    git('init', '-q', '-b', 'main', cloud)
    git('-C', cloud, 'remote', 'add', 'origin', remote)
    write(cloud / 'readme', 'x')
    git('-C', cloud, 'add', '-A')
    git('-C', cloud, 'commit', '-qm', 'start')
    git('-C', cloud, 'push', '-q', 'origin', 'main')


TEMPLATE = built('vault_outbox.template', _build)


class Outbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        for name in ('remote.git', 'pc', 'cloud'):
            copy_repo(TEMPLATE / name, self.base / name)
        self.vault, self.git_dir = self.base / 'pc' / 'DevProjects', self.base / 'pc' / 'gitdir'
        self.cloud, self.mirror = self.base / 'cloud', self.base / 'home' / 'DevProjects'
        git('config', 'core.worktree', self.vault.as_posix(), git_dir=self.git_dir)
        for repo in (['--git-dir', self.git_dir], ['-C', self.cloud]):
            git(*repo, 'remote', 'set-url', 'origin', self.base / 'remote.git')
        self.live = self.vault / 'Proj/a.md'

    def tool(self, cmd, *paths):
        return vs._outbox_cmd(types.SimpleNamespace(cmd=cmd, paths=paths, repo=str(self.cloud), root=str(self.mirror)))

    def edit(self, old, new, path='Proj/a.md'):
        self.assertEqual(self.tool('edit', path), 0)
        page = self.cloud / '.claude/vault-outbox/pages' / path
        page.write_bytes(page.read_bytes().replace(old.encode(), new.encode()) if old else new.encode())

    def land(self, branch='main'):
        git('-C', self.cloud, 'add', '-A')
        git('-C', self.cloud, 'commit', '-qm', 'edits')
        git('-C', self.cloud, 'push', '-q', 'origin', f'HEAD:{branch}')

    def sync(self):
        git('-C', self.cloud, 'fetch', '-q', 'origin')  # stands for the checkout on the vault's machine, as last fetched
        code, report = vs.sync(self.vault, self.git_dir, repo=self.cloud)
        self.assertEqual(code, 0, report)
        return report

    def show(self):
        line = vs.mirror(self.mirror, self.cloud)
        self.assertTrue(line.startswith('vault mirror: '), line)
        return (self.mirror / 'Proj/a.md').read_text(encoding='utf-8')

    def test_a_landed_edit_reaches_the_live_page_and_the_branch(self):
        self.edit('two', 'TWO')
        self.edit('', 'fresh\n', 'Proj/new/n.md')
        self.land()
        self.assertEqual(sorted(self.sync()['deliveredEdits']), ['Proj/a.md', 'Proj/new/n.md'])
        self.assertEqual(self.live.read_text(), PAGE.replace('two', 'TWO'))
        self.assertIn('TWO', git('show', 'refs/heads/vault:Proj/a.md', git_dir=self.base / 'remote.git'))
        self.assertEqual((self.vault / 'Proj/new/n.md').read_text(), 'fresh\n')

    def test_a_new_page_written_before_it_was_opened_keeps_its_text(self):
        write(self.cloud / '.claude/vault-outbox/pages/Proj/n.md', 'fresh\n')
        self.edit('fresh', 'FRESH', 'Proj/n.md')
        self.land()
        self.sync()
        self.assertEqual((self.vault / 'Proj/n.md').read_text(), 'FRESH\n')

    def test_an_edit_that_is_not_on_the_default_branch_waits(self):
        self.edit('two', 'TWO')
        self.land('side')
        self.assertEqual(self.sync()['deliveredEdits'], [])
        self.assertEqual(self.live.read_text(), PAGE)

    def test_a_vault_edit_elsewhere_on_the_page_and_its_line_endings_stay(self):
        self.edit('two', 'TWO')
        self.land()
        self.live.write_bytes(PAGE.replace('six', 'SIX').replace('\n', '\r\n').encode())
        self.sync()
        self.assertEqual(self.live.read_bytes(),
                         PAGE.replace('six', 'SIX').replace('two', 'TWO').replace('\n', '\r\n').encode())

    def test_the_same_line_changed_twice_leaves_the_page_and_delivers_the_rest(self):
        self.edit('two', 'TWO')
        self.edit('other', 'OTHER', 'Proj/b.md')
        self.land()
        write(self.live, PAGE.replace('two', 'mine'))
        report = self.sync()
        self.assertEqual([row['path'] for row in report['heldEdits']], ['Proj/a.md'])
        self.assertEqual(report['deliveredEdits'], ['Proj/b.md'])
        self.assertEqual(self.live.read_text(), PAGE.replace('two', 'mine'))

    def test_an_entry_that_cannot_be_read_or_written_is_held_and_the_rest_go_through(self):
        self.edit('two', 'TWO')
        self.edit('other', 'OTHER', 'Proj/b.md')
        self.edit('', 'fresh\n', 'Proj/sub/n.md')
        (self.cloud / '.claude/vault-outbox/base/Proj/a.md.sha').write_bytes(b'\xff\xfe')
        self.land()
        write(self.vault / 'Proj/sub', 'a file where the new page needs a folder\n')
        report = self.sync()
        self.assertEqual(sorted(row['path'] for row in report['heldEdits']), ['Proj/a.md', 'Proj/sub/n.md'])
        self.assertEqual(report['deliveredEdits'], ['Proj/b.md'])

    def test_a_delivered_edit_never_comes_back_over_a_later_one(self):
        self.edit('two', 'TWO')
        self.land()
        self.sync()
        write(self.live, PAGE.replace('two', 'mine now'))
        report = self.sync()
        self.assertEqual((report['deliveredEdits'], report['heldEdits']), ([], []))
        self.assertIn('mine now', self.live.read_text())

    def test_an_edit_the_vault_already_holds_is_receipted_once(self):
        self.edit('two', 'TWO')
        self.land()
        write(self.live, PAGE.replace('two', 'TWO'))
        vs.sync(self.vault, self.git_dir)
        self.assertEqual(self.sync()['deliveredEdits'], ['Proj/a.md'])
        self.assertEqual(self.sync()['deliveredEdits'], [])

    def test_a_delete_goes_through_unless_the_page_changed(self):
        self.assertEqual(self.tool('delete', 'Proj/a.md', 'Proj/b.md'), 0)
        self.land()
        write(self.vault / 'Proj/b.md', 'other, and more\n')
        report = self.sync()
        self.assertFalse(self.live.exists())
        self.assertEqual([row['path'] for row in report['heldEdits']], ['Proj/b.md'])
        self.assertTrue((self.vault / 'Proj/b.md').exists())

    def test_a_key_in_an_edit_never_reaches_the_vault(self):
        self.edit('two', 'ghp_' + 'a1B2c3' * 6)
        self.land()
        self.assertEqual([row['path'] for row in self.sync()['heldEdits']], ['Proj/a.md'])
        self.assertEqual(self.live.read_text(), PAGE)

    @unittest.skipIf(os.name == 'nt', 'the mirror is a cloud VM extract, and links need a privilege on Windows')
    def test_the_mirror_shows_an_edit_until_the_vault_holds_it(self):
        self.show()
        self.edit('two', 'TWO')
        page = self.mirror / 'Proj/a.md'
        self.assertIn('TWO', page.read_text())  # at once, in the extract already here
        self.assertIn('TWO', self.show())       # and in a fresh one
        self.assertTrue(page.is_symlink())
        self.land()
        self.sync()
        self.assertIn('TWO', self.show())
        self.assertFalse(page.is_symlink())

    def test_reopening_starts_from_what_the_vault_holds_now(self):
        self.edit('two', 'TWO')
        self.land()
        self.sync()
        write(self.live, PAGE.replace('two', 'mine now'))
        self.sync()
        self.edit('six', 'SIX')
        self.land()
        self.sync()
        self.assertEqual(self.live.read_text(), PAGE.replace('two', 'mine now').replace('six', 'SIX'))

    def test_reopening_a_waiting_edit_takes_in_the_vaults_change(self):
        self.edit('two', 'TWO')
        write(self.live, PAGE.replace('six', 'SIX'))
        self.sync()
        self.edit('four', 'FOUR')
        page = self.cloud / '.claude/vault-outbox/pages/Proj/a.md'
        self.assertEqual(page.read_text(), PAGE.replace('two', 'TWO').replace('four', 'FOUR').replace('six', 'SIX'))

    def page(self, text=None):
        page = self.cloud / '.claude/vault-outbox/pages/Proj/a.md'
        if text is not None:
            page.write_bytes(text.encode())
        return page.read_text()

    def test_an_edit_that_goes_on_after_its_delivery_lands_on_the_same_line(self):
        self.edit('two', 'TWO')
        self.land()
        self.sync()
        write(self.live, self.live.read_text().replace('six', 'mine'))
        self.sync()
        self.page(self.page().replace('TWO', 'TWICE'))
        self.land()
        self.assertEqual(self.sync()['heldEdits'], [])
        self.assertEqual(self.live.read_text(), PAGE.replace('two', 'TWICE').replace('six', 'mine'))

    def test_an_edit_goes_on_from_a_version_the_vault_got_without_a_receipt(self):
        self.edit('two', 'TWO')
        self.land()
        write(self.live, PAGE.replace('two', 'TWO'))  # another machine's sync, which delivers nothing
        self.assertEqual(vs.sync(self.vault, self.git_dir)[0], 0)
        self.page(self.page().replace('TWO', 'TWICE'))
        self.edit('four', 'FOUR')
        self.assertEqual(self.page(), PAGE.replace('two', 'TWICE').replace('four', 'FOUR'))
        self.page(self.page().replace('TWICE', 'THRICE'))
        self.land()
        self.assertEqual(self.sync()['heldEdits'], [])
        self.assertEqual(self.live.read_text(), PAGE.replace('two', 'THRICE').replace('four', 'FOUR'))

    def test_an_edit_merged_by_hand_lands_over_a_page_changed_since_its_delivery(self):
        self.edit('two', 'TWO')
        self.land()
        self.sync()
        write(self.live, PAGE.replace('two', 'mine'))
        self.sync()
        self.page(self.page().replace('TWO', 'TWICE'))
        self.assertEqual(self.tool('edit', 'Proj/a.md'), 1)
        self.page(PAGE.replace('two', 'mine, twice'))
        base = git('-C', self.cloud, 'rev-parse', 'origin/vault:Proj/a.md')
        write(self.cloud / '.claude/vault-outbox/base/Proj/a.md.sha', base + '\n')
        self.land()
        self.assertEqual(self.sync()['heldEdits'], [])
        self.assertEqual(self.live.read_text(), PAGE.replace('two', 'mine, twice'))

    def test_an_edit_that_never_held_the_delivered_text_still_waits(self):
        self.edit('two', 'TWO')
        write(self.live, PAGE.replace('two', 'theirs'))
        self.sync()
        self.assertEqual(self.tool('edit', 'Proj/a.md'), 1)
        self.assertIn('TWO', self.page())

    def test_opening_a_page_clears_what_is_delivered(self):
        self.edit('two', 'TWO')
        self.land()
        self.sync()
        self.assertEqual(self.tool('edit', 'Proj/b.md'), 0)
        outbox = self.cloud / '.claude/vault-outbox'
        self.assertEqual(sorted(p.name for p in outbox.rglob('*') if p.is_file()), ['b.md', 'b.md.sha'])

    def test_a_path_the_vault_never_carries_is_refused(self):
        for path in ('AI/keys.md', 'Proj/../x.md', 'Proj/.obsidian/a.json'):
            self.assertEqual(self.tool('edit', path), 2, path)

    def test_the_command_runs(self):
        done = subprocess.run([sys.executable, str(TOOL), 'pending', '--repo', str(self.cloud)], capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == '__main__':
    unittest.main()
