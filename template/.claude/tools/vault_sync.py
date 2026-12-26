"""Carry the Obsidian design vault to cloud sessions on the orphan branch `vault` of the repo's `origin`.

  scan --tree [--root DIR]
      Read every file under the allowlisted folders of DIR (default: the local vault) for key shapes.
      Prints JSON: scanned, hits [{path, pattern}], unreadable, forbidden; never matched text.
      Exit 0 clean, 1 hit or forbidden path, 2 unreadable file or absent DIR.

  precommit [--allow-deletions N]
      Judge staged changes, never working content. Prints JSON: refusals [{kind, path, ...}],
      deletions, caseRenames, conflictCopies. Exit 1 for forbidden/unlisted paths, staged secrets,
      a blank (a file of only zero bytes, whose text is lost),
      deletion of an existing path, or deletions above DELETION_CAP (or N); exit 2 for unreadable
      blobs. Renames are not deletions. Conflict copies are reported, not refused.
      VAULT_SYNC_ALLOW_DELETIONS=N equals the flag.

  init [--worktree DIR] [--git-dir DIR] [--remote URL]
      Create the git dir outside OneDrive (default: %LOCALAPPDATA%/<gitDirName>), set core.worktree
      at the vault, write info/exclude and hooks/pre-commit. No .git or .gitignore in the vault.
      Push nothing; safe to rerun. The remote defaults to this repo's origin.

  sync [--worktree DIR] [--git-dir DIR] [--allow-deletions N] [--first-push]
      Under a lock (taken over after LOCK_STALE_S), fetch origin/vault, point the branch at it, merge in
      the edits that cloud sessions landed (`vault_outbox.py`), add -A (working tree wins), precommit,
      commit, push fast-forward. An edit that cannot merge leaves its page alone and stays in the report. A refusal tied to one path
      (a secret hit, a blank, a forbidden or unlisted path) unstages that path and commits and pushes the rest;
      the refusals stay in the report and sync_status.json. Refusals that judge the whole change
      (deletions over the cap, an existing path deleted, an unreadable blob, a missing remote branch
      without --first-push) commit nothing. Exit 0 pushed (held paths included), no change, or busy;
      1 refused with nothing pushed; 3 git/network failure.
      Reading with add and scan hydrates OneDrive placeholders. Each locked run writes
      <git-dir>/sync_status.json; pushes and failures append sync_log.jsonl (newest LOG_ROWS kept).
      Neither holds matched text.

  mask [--root DIR] PATH...
      Rewrite each PATH (relative to DIR, default the local vault) with every key-shape match replaced
      by `[MASKED:<pattern>]`. Prints `<path>: <count> masked`, never matched text.

  mirror [--target DIR]
      Fetch origin/vault in the current clone; replace only the configured folders beneath DIR
      (default: the harness readers' home-relative root), read-only after extraction completes.
      A page with an undelivered edit in this checkout's outbox is a link to that edit.
      Peer folders and parent modes stay untouched. Reject unlisted archive entries or a missing
      allowlisted folder without replacing the old extract. Print
      `vault mirror: <sha>, last vault change <date> (<N> h ago), at <DIR>` or
      `vault mirror UNAVAILABLE: <reason>`; exit 0 either way. Age is the last vault change,
      not the fetch time, so a quiet vault reads old while in sync.

  edit PATH...
      Where the vault is a mirror: open each page (its path under DevProjects, or in the mirror) for editing.
      Prints the file to edit, under `.claude/vault-outbox/pages/`. A path the vault lacks starts an empty page.
      Edits already delivered are cleared from the outbox. Commit and land the folder; `sync` delivers it.

  delete PATH...
      Ask for each page to be deleted from the vault.

  drop PATH...
      Withdraw an edit, or clear one that was merged into the vault by hand.

  pending
      List each edit in this checkout that the vault does not hold yet. Exit 1 when an entry's files do not fit together.

  install-task [--pythonw PATH] [--dry-run]
      Windows: register the configured taskName with schtasks /Create /F, every SYNC_INTERVAL_MIN minutes,
      through pythonw.exe beside this interpreter. --dry-run prints JSON and registers nothing.

AI/ holds credential notes: no subcommand reads it; nothing outside the configured folders is tracked.

Per-project values live in vault_sync.project.json beside this file:
  {"folders": ["Proj"], "gitDirName": "vault-git-x", "taskName": "VaultSyncX"}
folders are the vault folders carried (single path segments, never AI); gitDirName names the git dir and
taskName the scheduled task. With the file absent or invalid, every subcommand except mirror prints
`vault sync NOT-CONFIGURED: <reason>` on stderr and exits 2; mirror prints
`vault mirror UNAVAILABLE: <reason>` on stdout and exits 2.
"""
import argparse
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

EXCLUDED_DIRS = frozenset({'.obsidian', '.search-index'})
EXCLUDED_SUFFIXES = ('.db',)
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import vault_outbox
import vault_read
try:
    from _hook_state import replace_path  # noqa: E402
except ImportError:
    # The cloud mirror ships `vault_sync.py` alone, with no hooks/ beside it, and nothing there reads
    # the file concurrently, so the bare rename keeps its pre-helper behavior.
    replace_path = os.replace
try:
    from _git_run import run as git_run  # noqa: E402
except ImportError:  # the same mirror has no hooks/ and no transport: one local spawn keeps it working
    class _MirrorGitResult(subprocess.CompletedProcess):
        """`GitResult`'s read side for the mirror, which cannot import the transport."""
        text = property(lambda self: self.stdout.decode("utf-8", "replace"))
        err_text = property(lambda self: self.stderr.decode("utf-8", "replace"))

        def check(self, args):
            if self.returncode:
                raise subprocess.CalledProcessError(self.returncode, ["git", *args], self.stdout, self.stderr)
            return self

    def git_run(args, *, cwd=None, env=None, input=None, timeout=30, prefix=(), optional_locks=True,
                creationflags=0):
        child = dict(os.environ)
        for key, value in (env or {}).items():
            if value is None:
                child.pop(key, None)
            else:
                child[key] = value
        argv = ['git', *prefix, *args]
        done = subprocess.run(argv, cwd=cwd, input=input, capture_output=True, timeout=timeout, env=child,
                              creationflags=creationflags)
        return _MirrorGitResult(argv, done.returncode, done.stdout, done.stderr)

DEFAULT_ROOT = vault_read.DEFAULT_VAULT / 'DevProjects'
DELETION_CAP = 10
PATH_REFUSALS = frozenset({'secret', 'blank', 'forbidden'})
BRANCH = 'vault'
SYNC_INTERVAL_MIN = 15
LOCK_STALE_S = 600
GIT_TIMEOUT_S = LOCK_STALE_S
LOG_ROWS = 500
CONFIG_PATH = Path(__file__).with_name('vault_sync.project.json')
REPO = Path(__file__).resolve().parents[2] if len(Path(__file__).resolve().parents) > 2 else None
ALLOWLIST: tuple = ()
GIT_DIR_NAME = ''
TASK_NAME = ''
EXCLUDE = ''
CONFIG_STATE = 'absent'
CONFIG_REASON = '.claude/tools/vault_sync.project.json is absent'
PATTERNS = {
    'sk-ant': rb'sk-ant-[A-Za-z0-9_\-]{20,}',
    'sk': rb'\bsk-[A-Za-z0-9]{20,}',
    'ghp': rb'\bghp_[A-Za-z0-9]{20,}',
    'github_pat': rb'\bgithub_pat_[A-Za-z0-9_]{20,}',
    'AKIA': rb'\bAKIA[0-9A-Z]{16}\b',
    'AIza': rb'\bAIza[0-9A-Za-z_\-]{35}\b',
    'xox': rb'\bxox[abprs]-[A-Za-z0-9\-]{10,}',
    'hf': rb'\bhf_[A-Za-z0-9]{30,}',
    'private-key': rb'-----BEGIN [A-Z ]*PRIVATE KEY-----',
}
_COMPILED = {name: re.compile(rx) for name, rx in PATTERNS.items()}


def _segment_problem(value) -> str | None:
    if not isinstance(value, str) or value in ('', '.', '..') or '/' in value or '\\' in value:
        return f'{value!r} is not a single path segment'
    return None


def configure(folders, git_dir_name, task_name) -> None:
    """Set the per-project values every function reads; raises ValueError on a value that cannot be carried."""
    global ALLOWLIST, GIT_DIR_NAME, TASK_NAME, EXCLUDE, CONFIG_STATE, CONFIG_REASON
    if not isinstance(folders, (list, tuple)) or not folders:
        raise ValueError('folders must be a non-empty list')
    for folder in folders:
        problem = _segment_problem(folder)
        if problem:
            raise ValueError(f'folders: {problem}')
        if folder == 'AI':
            raise ValueError('folders: AI holds credential notes and is never carried')
    for key, value in (('gitDirName', git_dir_name), ('taskName', task_name)):
        if not isinstance(value, str) or not value or '/' in value or '\\' in value:
            raise ValueError(f'{key} must be a non-empty string without a path separator')
    ALLOWLIST, GIT_DIR_NAME, TASK_NAME = tuple(folders), git_dir_name, task_name
    EXCLUDE = '\n'.join(['/*', *(f'!/{d}/' for d in ALLOWLIST), *(f'{d}/' for d in sorted(EXCLUDED_DIRS)),
                         *(f'*{s}' for s in EXCLUDED_SUFFIXES)]) + '\n'
    CONFIG_STATE, CONFIG_REASON = 'configured', ''


def _load_config() -> None:
    global CONFIG_STATE, CONFIG_REASON
    try:
        text = CONFIG_PATH.read_text(encoding='utf-8')
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        CONFIG_STATE, CONFIG_REASON = 'invalid', f'vault_sync.project.json is unreadable: {type(exc).__name__}'
        return
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError('top level must be an object')
        missing = [k for k in ('folders', 'gitDirName', 'taskName') if k not in data]
        if missing:
            raise ValueError(f'missing key {missing[0]}')
        configure(data['folders'], data['gitDirName'], data['taskName'])
    except json.JSONDecodeError as exc:
        CONFIG_STATE, CONFIG_REASON = 'invalid', f'vault_sync.project.json is not valid JSON ({exc.msg})'
    except ValueError as exc:
        CONFIG_STATE, CONFIG_REASON = 'invalid', f'vault_sync.project.json: {exc}'


_load_config()


def scan_bytes(data: bytes) -> list[str]:
    """Names of key shapes present in data, in PATTERNS order."""
    return [name for name, rx in _COMPILED.items() if rx.search(data)]


# A private key's secret is its body, which `scan_bytes` finds by its header alone: mask the block through its END line.
_MASKED = dict(_COMPILED, **{'private-key': re.compile(
    PATTERNS['private-key'] + rb'.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)', re.S)})


def mask_bytes(data: bytes) -> tuple[bytes, int]:
    """data with every key-shape match replaced by `[MASKED:<pattern>]`, and the number replaced."""
    total = 0
    for name, rx in _MASKED.items():
        data, count = rx.subn(b'[MASKED:' + name.encode() + b']', data)
        total += count
    return data, total


def _excluded(parts) -> bool:
    return any(part in EXCLUDED_DIRS for part in parts) or parts[-1].endswith(EXCLUDED_SUFFIXES)


def forbidden_path(rel: str) -> str | None:
    """Why a vault-relative POSIX path may never be tracked; unlisted folders fail closed."""
    parts = rel.split('/')
    if parts[0] == 'AI':
        return 'AI/ holds credential notes'
    if len(parts) < 2 or parts[0] not in ALLOWLIST:
        return 'outside the allowlisted folders'
    if _excluded(parts):
        return 'excluded name (.obsidian, .search-index, *.db)'
    return None


def scan_paths(root: Path, rels: list[str]) -> dict:
    report = {'scanned': 0, 'hits': [], 'unreadable': [], 'forbidden': []}
    for rel in rels:
        if forbidden_path(rel):
            report['forbidden'].append(rel)
            continue
        try:
            data = (Path(root) / rel).read_bytes()
        except OSError:
            report['unreadable'].append(rel)
            continue
        report['scanned'] += 1
        report['hits'] += [{'path': rel, 'pattern': name} for name in scan_bytes(data)]
    return report


def tree_files(root: Path) -> list[str]:
    rels = []
    for folder in ALLOWLIST:
        for base, dirs, files in os.walk(Path(root) / folder):
            dirs[:] = [d for d in dirs if d not in EXCLUDED_DIRS]
            for name in files:
                rel = (Path(base) / name).relative_to(root).as_posix()
                if not _excluded(rel.split('/')):
                    rels.append(rel)
    return sorted(rels)


def scan_tree(root: Path) -> dict:
    return scan_paths(root, tree_files(root))


def _conflict_copy(rel: str) -> bool:
    name = rel.rsplit('/', 1)[-1]
    host = re.escape(socket.gethostname().upper())
    return bool(re.search(rf'-(?:(?:DESKTOP|LAPTOP)-[A-Z0-9]{{5,}}|{host})\.[^/.]+$', name))


def check_changes(changes: list[dict], exists, cap: int = DELETION_CAP) -> dict:
    added = {c['path'].casefold(): c['path'] for c in changes if c['status'] in 'ARC'}
    out = {'refusals': [], 'deletions': 0, 'caseRenames': [], 'conflictCopies': []}
    for change in changes:
        status, rel = change['status'], change['path']
        if status == 'D':
            twin = added.get(rel.casefold())
            if twin and twin != rel:
                out['caseRenames'].append({'from': rel, 'to': twin})
                continue
            out['deletions'] += 1
            if exists(rel):
                out['refusals'].append({'kind': 'deletion-exists', 'path': rel})
            continue
        reason = forbidden_path(rel)
        if reason:
            out['refusals'].append({'kind': 'forbidden', 'path': rel, 'reason': reason})
        elif _conflict_copy(rel):
            out['conflictCopies'].append(rel)
    if out['deletions'] > cap:
        out['refusals'].append({'kind': 'deletion-cap', 'path': '*', 'count': out['deletions'], 'cap': cap})
    return out


CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def _git_run(repo, git_dir, *args, data: bytes | None = None, env=None):
    prefix = ('--git-dir', str(git_dir), '--work-tree', str(repo)) if git_dir else ()
    cwd = None if git_dir else (str(repo) if repo else None)
    return git_run(args, cwd=cwd, prefix=prefix, input=data, env=env, timeout=GIT_TIMEOUT_S,
                   creationflags=CREATE_NO_WINDOW)


def _git(repo, git_dir, *args, data: bytes | None = None) -> bytes:
    result = _git_run(repo, git_dir, *args, data=data)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, args, result.stdout, result.stderr)
    return result.stdout


def staged_changes(repo, git_dir) -> list[dict]:
    tokens = _git(repo, git_dir, 'diff', '--cached', '-M', '--name-status', '-z').decode('utf-8').split('\0')
    changes, i = [], 0
    while i + 1 < len(tokens):
        status = tokens[i][:1]
        if status in 'RC':
            changes.append({'status': status, 'old': tokens[i + 1], 'path': tokens[i + 2]})
            i += 3
        else:
            changes.append({'status': status, 'path': tokens[i + 1]})
            i += 2
    return changes


def staged_blobs(repo, git_dir, rels: list[str]) -> dict:
    if not rels:
        return {}
    out = _git(repo, git_dir, 'cat-file', '--batch', data=''.join(f':{rel}\n' for rel in rels).encode('utf-8'))
    blobs, pos = {}, 0
    for rel in rels:
        end = out.index(b'\n', pos)
        header = out[pos:end].split()
        pos = end + 1
        if header[-1] == b'missing':
            blobs[rel] = None
            continue
        size = int(header[2])
        blobs[rel] = out[pos:pos + size]
        pos += size + 1
    return blobs


def precommit(repo=None, git_dir=None, allow_deletions: int | None = None,
              changes: list[dict] | None = None) -> tuple[int, dict]:
    # Git runs a hook from the worktree top and passes the worktree path when known, so the top needs no read.
    top = Path(repo).resolve() if repo is not None else Path.cwd().resolve()
    if changes is None:
        changes = staged_changes(repo, git_dir)
    report = check_changes(changes, lambda rel: os.path.lexists(top / rel),
                           DELETION_CAP if allow_deletions is None else allow_deletions)
    refused = {r['path'] for r in report['refusals']}
    to_scan = [c['path'] for c in changes if c['status'] != 'D' and c['path'] not in refused]
    unreadable = False
    for rel, data in staged_blobs(repo, git_dir, to_scan).items():
        if data is None:
            report['refusals'].append({'kind': 'unreadable', 'path': rel})
            unreadable = True
        elif data and not data.strip(b'\0'):
            report['refusals'].append({'kind': 'blank', 'path': rel})
        else:
            report['refusals'] += [{'kind': 'secret', 'path': rel, 'pattern': name} for name in scan_bytes(data)]
    kinds = {r['kind'] for r in report['refusals']}
    return (1 if kinds - {'unreadable'} else 2 if unreadable else 0), report


def default_git_dir() -> Path | None:
    """The sync git dir, or None while the tool is unconfigured."""
    if CONFIG_STATE != 'configured':
        return None
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / '.local' / 'state')
    return Path(base) / GIT_DIR_NAME


def init(worktree, git_dir, remote_url: str) -> None:
    worktree, git_dir = Path(worktree), Path(git_dir)
    if not (git_dir / 'HEAD').exists():
        git_dir.mkdir(parents=True, exist_ok=True)
        argv = ['init', '-q', '--bare', str(git_dir)]
        git_run(argv, timeout=None, creationflags=CREATE_NO_WINDOW).check(argv)
    for key, value in (('core.bare', 'false'), ('core.worktree', worktree.as_posix()), ('core.autocrlf', 'false'),
                       ('core.longpaths', 'true'), ('user.name', 'vault-sync'), ('user.email', 'vault-sync@localhost')):
        _git(worktree, git_dir, 'config', key, value)
    _git(worktree, git_dir, 'symbolic-ref', 'HEAD', f'refs/heads/{BRANCH}')
    verb = 'set-url' if _git_run(worktree, git_dir, 'remote', 'get-url', 'origin').returncode == 0 else 'add'
    _git(worktree, git_dir, 'remote', verb, 'origin', remote_url)
    (git_dir / 'info').mkdir(exist_ok=True)
    (git_dir / 'info' / 'exclude').write_bytes(EXCLUDE.encode('utf-8'))
    hook = git_dir / 'hooks' / 'pre-commit'
    hook.parent.mkdir(exist_ok=True)
    script = f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{Path(__file__).resolve().as_posix()}" precommit\n'
    hook.write_bytes(script.encode('utf-8'))
    hook.chmod(0o755)


def _take_lock(lock: Path) -> bool:
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime < LOCK_STALE_S:
                    return False
                lock.unlink()
            except FileNotFoundError:
                pass
    return False


def _first_line(result) -> str:
    text = result.err_text.strip()
    return text.splitlines()[-1] if text else f'git exited {result.returncode}'


def _head_sha(worktree, git_dir) -> str:
    """The branch tip from its loose ref file (the commit just left it loose), else git's own answer."""
    try:
        sha = (Path(git_dir) / 'refs' / 'heads' / BRANCH).read_text(encoding='ascii').strip()
        if len(sha) == 40 and all(char in '0123456789abcdef' for char in sha):
            return sha
    except (OSError, UnicodeDecodeError):
        pass
    return _git(worktree, git_dir, 'rev-parse', 'HEAD').decode('utf-8').strip()


def _in_repo(repo):
    return lambda *args, data=None: _git_run(repo, None, *args, data=data)


def _refuse(path: str, data: bytes) -> str | None:
    hits = scan_bytes(data)
    return forbidden_path(path) or (f'key pattern {hits[0]}' if hits else None)


def _deliver(worktree, git_dir, repo, report) -> list[vault_outbox.Entry]:
    """Merge the landed outbox into the vault. Returns the edits the vault now holds and no vault commit names."""
    def in_vault(*args, data=None):
        return _git_run(worktree, git_dir, *args, data=data)
    in_repo = _in_repo(repo)
    ref = vault_outbox.default_branch(in_repo)
    entries, broken = vault_outbox.landed(in_repo, ref) if ref else ([], [])
    report['heldEdits'] = [{'path': path, 'why': 'its outbox files do not fit together'} for path in broken]
    if not entries:
        return []
    known = vault_outbox.delivered(in_vault, f'refs/heads/{BRANCH}')
    fresh = [entry for entry in entries if entry.receipt not in known]
    versions = vault_outbox.history(in_repo, ref) if fresh else {}
    done, held = vault_outbox.deliver(
        in_vault, worktree, fresh, _refuse,
        lambda entry, live: vault_outbox.earlier(
            in_repo, versions.get(entry.path, []), entry.path, entry.base, live, known))
    report['heldEdits'] += held
    return done


def _sync(worktree, git_dir, allow_deletions, first_push, report, repo=None) -> int:
    done = []
    probe = _git_run(worktree, git_dir, 'ls-remote', '--exit-code', '--heads', 'origin', BRANCH)
    if probe.returncode not in (0, 2):
        report['error'] = _first_line(probe)
        return 3
    if probe.returncode == 2:
        if not first_push:
            report['refusals'].append({'kind': 'first-push', 'path': '*'})
            return 1
    else:
        # Fetch straight into the branch ref, as `update-ref` did, so the tip and the ref move need no extra read.
        fetch = _git_run(worktree, git_dir, 'fetch', '-q', '--update-head-ok', 'origin',
                         f'+refs/heads/{BRANCH}:refs/heads/{BRANCH}')
        if fetch.returncode:
            report['error'] = _first_line(fetch)
            return 3
        done = _deliver(worktree, git_dir, repo, report) if repo else []
        removed = sum(entry.text is None for entry in done)
        if removed:
            allow_deletions = (DELETION_CAP if allow_deletions is None else allow_deletions) + removed
    add = _git_run(worktree, git_dir, 'add', '-A')
    if add.returncode:
        report['error'] = _first_line(add)
        return 3
    # One staged-change read serves the emptiness check, precommit's judgement and the held-path reset.
    changes = staged_changes(worktree, git_dir)
    if not changes and not done:
        return 0
    verdict, judged = precommit(worktree, git_dir, allow_deletions, changes=changes)
    report.update({k: judged[k] for k in ('deletions', 'caseRenames', 'conflictCopies')})
    report['refusals'] += judged['refusals']
    if verdict:
        if any(r['kind'] not in PATH_REFUSALS for r in judged['refusals']):
            return 1
        held = {r['path'] for r in judged['refusals']}
        held |= {c['old'] for c in changes if c['path'] in held and 'old' in c}
        reset = _git_run(worktree, git_dir, 'reset', '-q', '--', *sorted(held))
        if reset.returncode:
            report['error'] = _first_line(reset)
            return 3
        if not any(c['path'] not in held and c.get('old') not in held for c in changes):
            return 1
        done = [entry for entry in done if entry.path not in held]
    env = {'VAULT_SYNC_ALLOW_DELETIONS': str(allow_deletions)} if allow_deletions is not None else None
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    message = '\n'.join([f'vault sync {stamp}', '', *(vault_outbox.RECEIPT + entry.receipt for entry in done)])
    # An edit the vault already held changes nothing, and its receipt still needs a commit.
    commit = _git_run(worktree, git_dir, 'commit', '-q', '--allow-empty', '-F', '-', env=env,
                      data=message.encode('utf-8'))
    if commit.returncode:
        report['error'] = _first_line(commit)
        return 1 if b'vault_sync: refused' in (commit.stderr or b'') else 3
    report['commit'] = _head_sha(worktree, git_dir)
    push = _git_run(worktree, git_dir, 'push', '-q', 'origin', f'refs/heads/{BRANCH}:refs/heads/{BRANCH}')
    if push.returncode:
        report['error'] = _first_line(push)
        return 3
    report['pushed'] = True
    report['deliveredEdits'] = [entry.path for entry in done]
    return 0


def _record(git_dir: Path, code: int, report: dict) -> None:
    row = {'at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'ok': code == 0, 'code': code,
           'pushed': report['pushed'], 'commit': report['commit'], 'deletions': report['deletions'],
           'caseRenames': report.get('caseRenames', []), 'conflictCopies': report.get('conflictCopies', []),
           'refusals': [{k: r[k] for k in ('kind', 'path', 'pattern') if k in r} for r in report['refusals']],
           'error': report['error'], 'heldEdits': report['heldEdits'], 'deliveredEdits': report['deliveredEdits']}
    tmp = git_dir / 'sync_status.json.tmp'
    tmp.write_text(json.dumps(row, indent=1), encoding='utf-8')
    replace_path(tmp, git_dir / 'sync_status.json')
    if code or report['pushed']:
        log = git_dir / 'sync_log.jsonl'
        old = log.read_text(encoding='utf-8').splitlines() if log.exists() else []
        log.write_text('\n'.join((old + [json.dumps(row)])[-LOG_ROWS:]) + '\n', encoding='utf-8')


def sync(worktree, git_dir, allow_deletions: int | None = None, first_push: bool = False,
         repo=None) -> tuple[int, dict]:
    """One locked run. `repo` is the checkout whose landed outbox it delivers; without one it delivers nothing."""
    worktree, git_dir = Path(worktree), Path(git_dir)
    report = {'busy': False, 'pushed': False, 'commit': None, 'deletions': 0, 'refusals': [], 'error': None,
              'heldEdits': [], 'deliveredEdits': []}
    lock = git_dir / 'sync.lock'
    if not _take_lock(lock):
        report['busy'] = True
        return 0, report
    try:
        try:
            code = _sync(worktree, git_dir, allow_deletions, first_push, report, repo)
        except subprocess.CalledProcessError as exc:
            report['error'] = f'git {exc.cmd[0]} exited {exc.returncode}'
            code = 3
        except subprocess.TimeoutExpired as exc:
            report['error'] = f'git {exc.cmd[-1] if exc.cmd else ""} timed out after {GIT_TIMEOUT_S} s'
            code = 3
        except (OSError, ValueError) as exc:
            report['error'] = f'{type(exc).__name__}: {exc}'
            code = 3
        _record(git_dir, code, report)
    finally:
        lock.unlink(missing_ok=True)
    return code, report


def _chmod_tree(root: Path, file_mode: int, dir_mode: int) -> None:
    for base, dirs, files in os.walk(root, topdown=False):
        for name in files:
            if not (Path(base) / name).is_symlink():  # a link's mode is its target's, the outbox page
                os.chmod(Path(base) / name, file_mode)
        for name in dirs:
            os.chmod(Path(base) / name, dir_mode)
    os.chmod(root, dir_mode)


def _writable_file(folder: Path) -> Path | None:
    """A file under folder whose mode has a write bit, or None. A mirror extract is wholly read-only; a live vault is
    not. The mode is read, never `os.access`, because root can write a read-only file."""
    if not folder.is_dir():
        return None
    for base, _dirs, files in os.walk(folder):
        for name in files:
            path = Path(base) / name
            try:
                mode = path.lstat().st_mode
            except OSError:
                continue
            if not stat.S_ISLNK(mode) and mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
                return path
    return None


def mirror(target, repo=None, now: datetime | None = None) -> str:
    """Replace only ALLOWLIST folders under target; other projects and parent modes stay untouched."""
    target = Path(target)
    staging = target.with_name(f'.{GIT_DIR_NAME}-mirror.new')
    for folder in ALLOWLIST:
        live = _writable_file(target / folder)
        if live:
            return (f'vault mirror UNAVAILABLE: {target / folder} holds a writable file ({live.name}), so it is a '
                    'live vault, not a mirror extract; the mirror never replaces it')
    try:
        fetch = _git_run(repo, None, 'fetch', '-q', 'origin', BRANCH)
        if fetch.returncode:
            return f'vault mirror UNAVAILABLE: {_first_line(fetch)}'
        sha, date = _git(repo, None, 'log', '-1', '--format=%H%n%cI', 'FETCH_HEAD').decode('utf-8').split()
        archive = _git(repo, None, 'archive', '--format=tar', 'FETCH_HEAD')
        if staging.exists():
            _chmod_tree(staging, 0o644, 0o755)
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for member in tar.getmembers():
                parts = member.name.rstrip('/').split('/')
                if (not parts or parts[0] not in ALLOWLIST or any(p in ('', '.', '..') for p in parts)
                        or '\\' in member.name or not (member.isdir() or member.isfile())
                        or (member.isfile() and forbidden_path(member.name))):
                    raise ValueError('archive contains a forbidden path or entry type')
            tar.extractall(staging, **({'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}))
        for folder in ALLOWLIST:
            if not (staging / folder).is_dir():
                raise ValueError(f'archive is missing {folder}')
        waiting = vault_outbox.overlay(repo or REPO, staging, vault_outbox.delivered(_in_repo(repo), 'FETCH_HEAD'))
        target.mkdir(parents=True, exist_ok=True)
        for folder in ALLOWLIST:
            dest = target / folder
            backup = staging.with_name(f'{staging.name}.{folder}.old')
            if backup.exists():
                _chmod_tree(backup, 0o644, 0o755)
                shutil.rmtree(backup)
            if dest.exists():
                # Linux moves a directory to another parent only while the directory itself is writable.
                _chmod_tree(dest, 0o644, 0o755)
                replace_path(dest, backup)
            try:
                replace_path(staging / folder, dest)
            except OSError:
                if backup.exists():
                    replace_path(backup, dest)
                    _chmod_tree(dest, 0o444, 0o555)
                raise
            _chmod_tree(dest, 0o444, 0o555)
            if backup.exists():
                _chmod_tree(backup, 0o644, 0o755)
                shutil.rmtree(backup, ignore_errors=True)
        staging.chmod(0o755)
        staging.rmdir()
    except (OSError, tarfile.TarError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        return f'vault mirror UNAVAILABLE: {type(exc).__name__}: {exc}'
    hours = int(((now or datetime.now(timezone.utc)) - datetime.fromisoformat(date)).total_seconds() // 3600)
    return f'vault mirror: {sha[:7]}, last vault change {date[:10]} ({hours} h ago), at {target}' + (
        f', {waiting} page(s) showing an edit the vault does not hold yet' if waiting else '')


def _mirror_cmd(args) -> int:
    if CONFIG_STATE != 'configured':
        print(f'vault mirror UNAVAILABLE: {CONFIG_REASON}')
        return 2
    print(mirror(args.target))
    return 0


def _outbox_path(raw: str, root) -> str:
    """A page's path under DevProjects, from that path or one inside the mirror. Never resolved: a mirror page may link
    into the outbox."""
    path = Path(raw)
    rel = (path.relative_to(Path(root)) if path.is_absolute() else path).as_posix().removeprefix('DevProjects/')
    problem = forbidden_path(rel) or ('it leaves its folder' if '..' in rel.split('/') else None)
    if problem:
        raise ValueError(f'{rel}: {problem}')
    return rel


def _relink(root, repo, entry: vault_outbox.Entry) -> None:
    """Show an edit in the mirror extract already on this machine."""
    folder = Path(root) / entry.path.split('/')[0]
    if folder.is_dir() and not _writable_file(folder):
        _chmod_tree(folder, 0o444, 0o755)
        try:
            vault_outbox.link(repo, root, entry)
        finally:
            _chmod_tree(folder, 0o444, 0o555)


def _outbox_cmd(args) -> int:
    git, ref = _in_repo(args.repo), f'refs/remotes/origin/{BRANCH}'
    fetch = git('fetch', '-q', 'origin', f'+refs/heads/{BRANCH}:{ref}')
    if fetch.returncode:
        print(f'the vault branch could not be fetched, so this uses its last copy: {_first_line(fetch)}', file=sys.stderr)
    known = vault_outbox.delivered(git, ref)
    entries, broken = vault_outbox.in_checkout(args.repo)
    if args.cmd == 'pending':
        for entry in entries:
            if entry.receipt not in known:
                print(f'{"delete" if entry.text is None else "edit"}  {entry.path}')
        for path in broken:
            print(f'broken  {path}: pages/ and base/ do not fit together')
        return 1 if broken else 0
    try:
        paths = [_outbox_path(raw, args.root) for raw in args.paths]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.cmd == 'drop':
        for path in paths:
            print(f'{path}: {"dropped" if vault_outbox.drop(args.repo, path) else "no edit here"}')
        return 0
    code = 0
    for path in paths:
        entry, state = vault_outbox.stage(git, args.repo, ref, path, delete=args.cmd == 'delete')
        if entry is None:
            print(f'{path}: {state}', file=sys.stderr)
            code = 1
            continue
        page = vault_outbox.put(args.repo, entry)
        _relink(args.root, args.repo, entry)
        print(f'{path}: will be deleted' if entry.text is None else f'{page}  ({state})')
    for entry in entries:
        if entry.receipt in known and entry.path not in paths:
            vault_outbox.drop(args.repo, entry.path)
    return code


def pythonw_path() -> Path | None:
    candidate = Path(sys.executable).with_name('pythonw.exe')
    return candidate if candidate.is_file() else None


def task_args(pythonw, tool, minutes: int = SYNC_INTERVAL_MIN) -> list[str]:
    run = f'"{pythonw}" "{tool}" sync'
    return ['schtasks', '/Create', '/F', '/SC', 'MINUTE', '/MO', str(minutes), '/TN', TASK_NAME, '/TR', run]


def _install_task(args) -> int:
    pythonw = args.pythonw or pythonw_path()
    if not pythonw:
        print('no pythonw.exe beside the running python; pass --pythonw', file=sys.stderr)
        return 2
    command = task_args(Path(pythonw).as_posix(), Path(__file__).resolve().as_posix())
    if args.dry_run:
        print(json.dumps(command))
        return 0
    done = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    print((done.stdout or done.stderr).strip())
    return done.returncode


def _repo_origin() -> str:
    argv = ['remote', 'get-url', 'origin']
    return git_run(argv, cwd=str(Path(__file__).resolve().parent), timeout=None, creationflags=CREATE_NO_WINDOW) \
        .check(argv).text.strip()


def _init(args) -> int:
    init(args.worktree, args.git_dir, args.remote or _repo_origin())
    print(json.dumps({'gitDir': str(args.git_dir), 'worktree': str(args.worktree)}))
    return 0


def _sync_cmd(args) -> int:
    code, report = sync(args.worktree, args.git_dir, args.allow_deletions, args.first_push, REPO)
    print(json.dumps(report, indent=1))
    return code


def _precommit(args) -> int:
    env = os.environ.get('VAULT_SYNC_ALLOW_DELETIONS')
    allow = args.allow_deletions if args.allow_deletions is not None else int(env) if env else None
    code, report = precommit(allow_deletions=allow)
    print(json.dumps(report, indent=1))
    for refusal in report['refusals']:
        print(f"vault_sync: refused {refusal['kind']} {refusal['path']}", file=sys.stderr)
    return code


def _scan(args) -> int:
    root = Path(args.root)
    if not root.is_dir():
        print(json.dumps({'error': f'vault root not found: {root}'}))
        return 2
    report = scan_tree(root)
    print(json.dumps(report, indent=1))
    if report['hits'] or report['forbidden']:
        return 1
    return 2 if report['unreadable'] else 0


def _mask(args) -> int:
    root = Path(args.root)
    code = 0
    for rel in args.paths:
        target = root / rel
        try:
            masked, count = mask_bytes(target.read_bytes())
            if count:
                target.write_bytes(masked)
        except OSError as exc:
            print(f'{rel}: unreadable ({type(exc).__name__})')
            code = 2
            continue
        print(f'{rel}: {count} masked')
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='cmd', required=True)
    mask = sub.add_parser('mask')
    mask.add_argument('--root', default=str(DEFAULT_ROOT))
    mask.add_argument('paths', nargs='+')
    mask.set_defaults(func=_mask)
    scan = sub.add_parser('scan')
    scan.add_argument('--tree', action='store_true', required=True)
    scan.add_argument('--root', default=str(DEFAULT_ROOT))
    scan.set_defaults(func=_scan)
    commit = sub.add_parser('precommit')
    commit.add_argument('--allow-deletions', type=int, default=None)
    commit.set_defaults(func=_precommit)
    task_cmd = sub.add_parser('install-task')
    task_cmd.add_argument('--pythonw')
    task_cmd.add_argument('--dry-run', action='store_true')
    task_cmd.set_defaults(func=_install_task)
    mirror_cmd = sub.add_parser('mirror')
    mirror_cmd.add_argument('--target', default=str(DEFAULT_ROOT))
    mirror_cmd.set_defaults(func=_mirror_cmd)
    for name in ('edit', 'delete', 'drop', 'pending'):
        cmd = sub.add_parser(name)
        cmd.add_argument('--root', default=str(DEFAULT_ROOT))
        cmd.add_argument('--repo', default=str(REPO))
        if name != 'pending':
            cmd.add_argument('paths', nargs='+')
        cmd.set_defaults(func=_outbox_cmd)
    for name, func in (('init', _init), ('sync', _sync_cmd)):
        cmd = sub.add_parser(name)
        cmd.add_argument('--worktree', default=str(DEFAULT_ROOT))
        cmd.add_argument('--git-dir', default=str(default_git_dir() or ''))
        if name == 'init':
            cmd.add_argument('--remote')
        else:
            cmd.add_argument('--allow-deletions', type=int, default=None)
            cmd.add_argument('--first-push', action='store_true')
        cmd.set_defaults(func=func)
    args = parser.parse_args(argv)
    if CONFIG_STATE != 'configured' and args.func is not _mirror_cmd:
        print(f'vault sync NOT-CONFIGURED: {CONFIG_REASON}', file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
