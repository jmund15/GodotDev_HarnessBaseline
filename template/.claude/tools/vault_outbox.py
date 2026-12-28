"""Vault edits made where the vault cannot be written, carried to it through git.

A cloud session edits a copy of a vault page in `.claude/vault-outbox/` and lands it like any other file. The sync on a
machine that holds the vault (`vault_sync.py sync`) then merges each landed copy into the live page.

  pages/<path>       the page's new text, at its path under the vault's DevProjects folder
  base/<path>.sha    the vault text it was edited from: a blob id of the `vault` branch, or `new`; `<id> delete` asks for
                     the page to go, and then there is no file under pages/

The live page may have changed since, so an edit lands by a three-way merge against its base, and one that cannot merge
leaves the live page alone. An edit that goes on after its page was delivered starts from the delivered text, not from
its base, so it never clashes with its own earlier version. The vault commit that carries an edit names it in an
`Outbox:` line. That line is the one record of what is delivered, because every machine and every cloud session reads
the same `vault` branch.

This module holds the work; `vault_sync.py` holds the commands. `git` below is a callable `git(*args, data=None)` that
returns the finished process with its bytes.
"""
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'hooks'))
try:
    from _hook_state import replace_path  # noqa: E402
except ImportError:  # staged without hooks/, as `vault_sync.py` allows
    replace_path = os.replace

OUTBOX = '.claude/vault-outbox'
RECEIPT = 'Outbox: '
NEW = 'new'


class Entry(NamedTuple):
    path: str
    base: str
    text: Optional[bytes]  # None asks for the page to be deleted

    @property
    def receipt(self) -> str:
        return f'{self.base} {"delete" if self.text is None else blob_id(self.text)} {self.path}'


def lf(data: bytes) -> bytes:
    return data.replace(b'\r\n', b'\n')


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def _base(data: bytes) -> str:
    """A base file's text. One that is no text reads as empty, so its page counts as broken and the rest go on."""
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return ''


def _entries(bases: dict, pages: dict) -> tuple[list[Entry], list[str]]:
    """({path: base text}, {path: bytes}) as entries, and the paths whose two files do not fit together."""
    entries, broken = [], sorted(set(pages) - set(bases))
    for path, base in sorted(bases.items()):
        sha, _, verb = base.strip().partition(' ')
        if not sha or verb not in ('', 'delete') or (verb == 'delete') == (path in pages):
            broken.append(path)
        else:
            entries.append(Entry(path, sha, lf(pages[path]) if path in pages else None))
    return entries, broken


def in_checkout(repo) -> tuple[list[Entry], list[str]]:
    """The entries as this checkout's files hold them, unlanded edits included."""
    root = Path(repo) / OUTBOX

    def files(kind):
        return {p.relative_to(root / kind).as_posix(): p for p in (root / kind).rglob('*') if p.is_file()}
    return _entries({k.removesuffix('.sha'): _base(p.read_bytes()) for k, p in files('base').items()},
                    {k: p.read_bytes() for k, p in files('pages').items()})


def default_branch(git) -> Optional[str]:
    """The default branch as last fetched, so a branch checked out for a look delivers nothing."""
    refs = ('refs/remotes/origin/HEAD', 'refs/remotes/origin/main', 'refs/remotes/origin/master')
    return next((ref for ref in refs if git('rev-parse', '-q', '--verify', f'{ref}^{{commit}}').returncode == 0), None)


def landed(git, ref: str) -> tuple[list[Entry], list[str]]:
    """The entries on `ref`."""
    listed = git('ls-tree', '-r', '-z', '--full-tree', ref, '--', OUTBOX)
    bases, pages = {}, {}
    for row in listed.stdout.decode('utf-8').split('\0'):
        if not row:
            continue
        meta, name = row.split('\t', 1)
        kind, _, path = name[len(OUTBOX) + 1:].partition('/')
        if kind in ('base', 'pages'):
            data = git('cat-file', 'blob', meta.split()[2]).stdout
            if kind == 'base':
                bases[path.removesuffix('.sha')] = _base(data)
            else:
                pages[path] = data
    return _entries(bases, pages)


def delivered(git, ref: str) -> set[str]:
    """The receipts the vault branch holds."""
    log = git('log', f'--grep=^{RECEIPT}', '--format=%B', ref).stdout.decode('utf-8', 'replace')
    return {line[len(RECEIPT):] for line in log.splitlines() if line.startswith(RECEIPT)}


def history(git, ref: str) -> dict[str, list[str]]:
    """{path: the blob ids its outbox page has had at `ref`, newest first}, from one read of the log."""
    log = git('log', '--format=', '--raw', '--no-abbrev', '--no-renames', '-m', '-z', ref, '--', f'{OUTBOX}/pages')
    fields = log.stdout.decode('utf-8', 'replace').split('\0')
    versions = {}
    for meta, name in zip(fields, fields[1:]):
        if meta.lstrip('\n').startswith(':'):
            versions.setdefault(name[len(OUTBOX) + len('/pages/'):], []).append(meta.split()[3])
    return versions


def earlier(git, versions: list[str], path: str, base: str, live: Optional[bytes],
            known: set[str]) -> Optional[bytes]:
    """The newest of the page's outbox `versions` that the vault already took from this `base`: one a receipt names, or
    the live text itself, since a machine can carry a page over without a receipt. A page opened again on newer vault
    text has a newer base, and what the vault took before that is behind it."""
    if live is None:
        return None
    taken = {blob for start, blob, page in (receipt.split(' ', 2) for receipt in known)
             if (start, page) == (base, path)} | {blob_id(lf(live))}
    newest = next((version for version in versions if version in taken), None)
    return lf(git('cat-file', 'blob', newest).stdout) if newest else None


def merge(git, base: str, live: bytes, text: bytes, before: Optional[bytes] = None) -> Optional[bytes]:
    """`live` with the edit from `base` to `text` applied, or None when both changed the same lines. `before` stands in
    for the base's text."""
    live = lf(live)
    if live == text:
        return live
    if before is None:
        old = git('cat-file', 'blob', base) if base != NEW else None
        if old is None or old.returncode:
            return None
        before = lf(old.stdout)
    if before == live:
        return text
    with tempfile.TemporaryDirectory() as tmp:
        names = []
        for name, data in (('vault', live), ('base', before), ('edit', text)):
            (Path(tmp) / name).write_bytes(data)
            names.append(str(Path(tmp) / name))
        done = git('merge-file', '-p', *names)
    return done.stdout if done.returncode == 0 else None


def _write(page: Path, text: bytes, live: Optional[bytes]) -> None:
    """Replace the page whole, in the line endings it has."""
    page.parent.mkdir(parents=True, exist_ok=True)
    tmp = page.with_name(f'.{page.name}.outbox')
    tmp.write_bytes(text.replace(b'\n', b'\r\n') if live and b'\r\n' in live else text)
    replace_path(tmp, page)  # Obsidian or OneDrive may hold the page for a moment


def _deliver_one(git, page: Path, entry: Entry, taken) -> Optional[str]:
    """Bring one page to its edit. `taken(entry, live)` is `earlier` for that page. Returns why it was left alone, if so."""
    live = page.read_bytes() if page.is_file() else None
    if entry.text is None:
        if live is not None:
            if merge(git, entry.base, live, b'') != b'':
                return 'its deletion was asked for, and it was edited in the vault since'
            page.unlink()
        return None
    if live is None and entry.base != NEW:
        return 'it is no longer in the vault'
    text = entry.text if live is None else merge(git, entry.base, live, entry.text, taken(entry, live))
    if text is None:
        return 'the same lines changed in the vault'
    if live is None or text != lf(live):
        _write(page, text, live)
    return None


def deliver(git, vault, entries: list[Entry], refuse, taken) -> tuple[list[Entry], list[dict]]:
    """Write each entry into the live vault. Returns those the vault now holds, and those left alone with the reason.
    `refuse(path, bytes)` names why a page may not be carried, or None. `taken(entry, live)` is `earlier` for it."""
    done, held = [], []
    for entry in entries:
        try:
            why = refuse(entry.path, entry.text or b'') or _deliver_one(git, Path(vault) / entry.path, entry, taken)
        except (OSError, ValueError) as error:  # one page that cannot be written never stops the vault's own sync
            why = f'it could not be written: {error}'
        if why:
            held.append({'path': entry.path, 'why': why})
        else:
            done.append(entry)
    return done, held


def link(repo, root, entry: Entry) -> None:
    """Point a page of the mirror extract at `root` at its edit, so every reader of the mirror sees the edit and a write
    to the page lands in the outbox."""
    page = Path(root) / entry.path
    page.parent.mkdir(parents=True, exist_ok=True)
    page.unlink(missing_ok=True)
    if entry.text is not None:
        page.symlink_to((Path(repo) / OUTBOX / 'pages' / entry.path).resolve())


def overlay(repo, root, done: set[str]) -> int:
    """`link` each edit of this checkout that is not delivered. Returns the number."""
    waiting = [entry for entry in in_checkout(repo)[0] if entry.receipt not in done]
    for entry in waiting:
        link(repo, root, entry)
    return len(waiting)


def put(repo, entry: Entry) -> Path:
    """Write an entry's files, and return the page's path."""
    root = Path(repo) / OUTBOX
    page, base = root / 'pages' / entry.path, root / 'base' / f'{entry.path}.sha'
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_bytes(f'{entry.base}{" delete" if entry.text is None else ""}\n'.encode())
    if entry.text is None:
        page.unlink(missing_ok=True)
    else:
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_bytes(entry.text)
    return page


def drop(repo, path: str) -> bool:
    """Remove an entry's files and the folders they leave empty. False when there was none."""
    root, found = Path(repo) / OUTBOX, False
    for file in (root / 'pages' / path, root / 'base' / f'{path}.sha'):
        if file.is_file():
            found = True
            file.unlink()
            for folder in file.parents:
                if folder == root or any(folder.iterdir()):
                    break
                folder.rmdir()
    return found


def stage(git, repo, ref: str, path: str, delete: bool = False) -> tuple[Optional[Entry], str]:
    """Open `path` for editing: a fresh copy of the vault's page, or the undelivered edit already here, brought up to the
    vault's present text. Returns (entry, what it is); with no entry, why it cannot be opened."""
    now = git('rev-parse', '-q', '--verify', f'{ref}:{path}')
    sha = now.stdout.decode().strip() if now.returncode == 0 else NEW
    text = lf(git('cat-file', 'blob', sha).stdout) if sha != NEW else b''
    if delete:
        return (Entry(path, sha, None), 'delete') if sha != NEW else (None, 'the vault holds no such page')
    written = Path(repo) / OUTBOX / 'pages' / path
    if sha == NEW and written.is_file() and not (Path(repo) / OUTBOX / 'base' / f'{path}.sha').is_file():
        return Entry(path, NEW, lf(written.read_bytes())), 'a new page, already written'
    mine = next((e for e in in_checkout(repo)[0] if e.path == path), None)
    known = delivered(git, ref)
    if mine is None or mine.text is None or mine.receipt in known:
        return Entry(path, sha, text), 'a new page' if sha == NEW else "the vault's text"
    if mine.base == sha:
        return mine, 'an edit already waiting'
    before = earlier(git, history(git, 'HEAD').get(path, []), path, mine.base, text, known)
    merged = merge(git, mine.base, text, mine.text, before) if sha != NEW else None
    if merged is None:
        return None, (f'the waiting edit and the vault changed the same lines. Merge them by hand in '
                      f'{OUTBOX}/pages/{path}, then write {sha} into {OUTBOX}/base/{path}.sha')
    return Entry(path, sha, merged), 'an edit already waiting, merged with the vault'
