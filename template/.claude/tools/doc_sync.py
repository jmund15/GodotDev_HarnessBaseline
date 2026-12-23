#!/usr/bin/env python3
"""List where the vault docs and the code have drifted apart. It prints facts and changes nothing.

usage: python3 .claude/tools/doc_sync.py [<text> ...]      every list, or only the rows whose path holds a <text>
       python3 .claude/tools/doc_sync.py --folders         each docs folder and the source it covers
       python3 .claude/tools/doc_sync.py --page <file>...  a page's dead links, and the files it names that do not exist,
                                                           wherever the page is kept
       python3 .claude/tools/doc_sync.py --line            one line of counts, for a close report
       ... --vault <dir>                                   read the docs under another vault root

The lists:
- behind: commits since the page's `checked_at` that touched its `sources`, a submodule's commits included.
- unread: pages with no `checked_at` or `sources`, whose commit or submodule history this clone does not hold, or whose
  file is not on this machine (`vault_read.py`). While a file is not here, every other list misses what that page says.
- gone: a page's source that git no longer lists.
- no page: a code folder no page lists as a source. A hub, an index and a collection's overview cover nothing, because
  they describe other pages, and neither does a retrospective, because it describes the past.
- listed, never named: a code folder a page lists, though no page names one of its files. The page may cover it in its
  own words, so a row here asks for nothing by itself.
- dead links, and pages the index (`Start Here.md`) does not link.
- not there: a docs folder `adaptation.json` names that the vault does not hold.

`adaptation.json` `documentation` holds the project's part, every key optional:
  folders   [{"docs": "<path under the vault root>", "source": "<a submodule's path, '' for the whole project>"}].
            Default: `Documentation` in the project's vault folder, for the whole project. A submodule's pages serve
            every project that uses it, so their `checked_at` is a commit of the submodule and their `sources` start
            at its root.
  code      the extensions that count as code. Default: `source_extensions`.
  no_page   {"<path prefix>": "<why it needs no page>"}. `tests_root` and `.claude/` never need one.

Exit 0 with the lists printed, whatever they hold; 2 when no docs folder can be read or the settings name no submodule.
"""
import argparse
import collections
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adaptation  # noqa: E402
import vault_read  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
INDEX = "Start Here.md"
GUIDES = (INDEX, "_Hub.md", "_Overview.md")
LINK = re.compile(r"\[\[([^\]]+)\]\]")


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.stdout if done.returncode == 0 else None


def default_vault(repo):
    """The vault the lock names, else the usual place, where a machine without that folder keeps its mirror."""
    try:
        named = adaptation.vault_root(repo)
    except ValueError:
        return vault_read.DEFAULT_VAULT
    return named if named.is_dir() else vault_read.DEFAULT_VAULT


def config(repo):
    claude = Path(repo) / ".claude"
    mine = adaptation.get(claude, "documentation")
    skip = dict(mine.get("no_page") or {})
    skip.update({adaptation.get(claude, "tests_root").rstrip("/") + "/": "tests", ".claude/": "the harness"})
    return {
        "folders": mine.get("folders") or [{"docs": (adaptation.vault_project_rel(repo) / "Documentation").as_posix(), "source": ""}],
        "code": tuple(mine.get("code") or adaptation.get(claude, "source_extensions")),
        "no_page": skip,
    }


def holds(source, path):
    source = source.rstrip("/")
    return path == source or path.startswith(source + "/")


class Page:
    def __init__(self, path, text, root, vault, module=""):
        self.path, self.root, self.module = path, root, module
        self.key = path.relative_to(root).as_posix().removesuffix(".md")
        self.shown = path.relative_to(vault).as_posix()
        text = text.replace("\r\n", "\n")
        head = re.match(r"---\n(.*?)\n---\n?", text, re.S)
        self.body = text[head.end():] if head else text
        head = head[1] + "\n" if head else ""
        stamp = re.search(r"^checked_at:\s*([0-9a-f]+)", head, re.M)
        listed = re.search(r"^sources:[^\n]*\n((?:\s+- .*\n)+)", head, re.M)
        self.stamp = stamp and stamp[1]
        self.sources = [re.sub(r"\s+#.*", "", line.strip()[2:]).strip().strip("\"'") for line in listed[1].splitlines()] if listed else []
        self.sources = [f"{module}/{s}" if module else s for s in self.sources]
        self.guide = path.name in GUIDES
        self.past = path.name == "Retrospective.md"

    def links(self):
        """The target of each link in the prose, without its label or heading."""
        prose = re.sub(r"```.*?```|`[^`\n]*`", "", self.body, flags=re.S)
        for raw in LINK.findall(prose):
            target = re.split(r"\\?\||#", raw)[0].strip()
            if target:
                yield target.removesuffix(".md")


class Docs:
    def __init__(self, repo, vault):
        self.repo, self.vault, self.config = Path(repo), Path(vault), config(repo)
        self.modules = [line.split("\t", 1)[1] for line in (git(repo, "ls-files", "-s") or "").splitlines() if line.startswith("160000 ")]
        self.pages, self.away, self.absent = [], [], []
        for row in self.config["folders"]:
            root = self.vault / row["docs"]
            module = row["source"].rstrip("/")
            if module and module not in self.modules:
                raise ValueError(f"documentation.folders names the source {row['source']}, which is no submodule here")
            texts, counts = vault_read.read_vault(self.vault, row["docs"])
            self.absent += [row["docs"]] if counts["absent"] else []
            self.away += [Path(p).relative_to(self.vault).as_posix() for p in counts["unreadPaths"]]
            self.pages += [Page(Path(p), text, root, self.vault, module) for p, text in texts if "Archived" not in Path(p).relative_to(root).as_posix()]
        self.files = [f for f in (git(repo, "ls-files", "--recurse-submodules", "-z") or "").split("\0") if f]
        self.empty = {m for m in self.modules if not any(f.startswith(m + "/") for f in self.files)}
        self.histories = {}
        self._notes = None

    # What changed since a commit

    def history(self, stamp, inside=""):
        """([(commit, [path])] from `stamp` to HEAD, {submodule whose part this clone cannot read}). A submodule's part
        runs between the two commits it is recorded at. The rows are None when the clone does not hold `stamp`. With
        `inside`, `stamp` is a commit of that submodule."""
        if (inside, stamp) not in self.histories:
            self.histories[inside, stamp] = self._history(stamp, inside)
        return self.histories[inside, stamp]

    def _history(self, stamp, inside):
        rows, blind = [] if inside else self._log(self.repo, stamp, "HEAD", ""), set()
        for module in ([inside] if inside else self.modules) if rows is not None else ():
            then = stamp if inside else (git(self.repo, "rev-parse", f"{stamp}:./{module}") or "").strip()
            now = (git(self.repo, "rev-parse", f"HEAD:./{module}") or "").strip()
            more = [] if then and then == now else self._log(self.repo / module, then, now, module + "/") if then and now else None
            if more is None:
                blind.add(module)
            else:
                rows += more
        return (None if inside and blind else rows), blind

    @staticmethod
    def _log(repo, old, new, prefix):
        out = git(repo, "log", "--no-merges", "--format=%x01%h", "--name-only", "--no-renames", "--relative", f"{old}..{new}")
        if out is None:
            return None
        rows = []
        for block in out.split("\x01")[1:]:
            commit, *paths = block.split()[:1] + [p for p in block.split("\n")[1:] if p]
            rows.append((commit, [prefix + p for p in paths]))
        return rows

    def behind(self):
        """([(page, commits, files)] most commits first, [(page's path, why it cannot be compared)])."""
        old, unread = [], [(path, "its file is not on this machine") for path in self.away]
        for page in self.pages:
            if page.past or page.path.name == INDEX:
                continue
            if not page.stamp or not page.sources:
                unread.append((page.shown, "no `checked_at`" if not page.stamp else "no `sources`"))
                continue
            inside = {m for m in self.modules if any(holds(m, s) for s in page.sources)}
            if inside & self.empty:
                unread.append((page.shown, f"{min(inside & self.empty)} is not checked out here"))
                continue
            rows, blind = self.history(page.stamp, page.module)
            if rows is None or inside & blind:
                unread.append((page.shown, f"commit {page.stamp} is not in this clone" if rows is None else
                               f"this clone lacks the history of {min(inside & blind)} since {page.stamp}"))
                continue
            hits = [(c, [p for p in paths if any(holds(s, p) for s in page.sources)]) for c, paths in rows]
            hits = [(c, paths) for c, paths in hits if paths]
            if hits:
                old.append((page, len(hits), len({p for _, paths in hits for p in paths})))
        return sorted(old, key=lambda row: (-row[1], row[0].shown)), unread

    # What a page covers

    def gone(self):
        have = set(self.files) | set(self.modules)
        have |= {"/".join(f.split("/")[:i]) for f in self.files for i in range(1, f.count("/") + 1)}
        return [(page, s) for page in self.pages if not page.past for s in page.sources
                if s.rstrip("/") not in have and not any(holds(m, s) for m in self.empty)]

    def uncovered(self):
        """[(folder, lines, listed, lines in files no page names, [unnamed file])], largest first, for each code folder
        no page lists and each one that is listed while no page names a file of it."""
        about = [p for p in self.pages if not (p.guide or p.past)]
        words = set()
        for page in about:
            words.update(re.findall(r"\w+", page.body))
        sources = {s for p in about for s in p.sources}
        folders = collections.defaultdict(list)
        for f in self.files:
            if f.endswith(self.config["code"]) and not any(holds(s, f) for s in self.config["no_page"]):
                folders[f.rpartition("/")[0]].append(f)
        rows = []
        for folder, files in folders.items():
            size = {f: self._lines(f) for f in files}
            unnamed = sorted((f for f in files if f.rpartition("/")[2].partition(".")[0] not in words), key=lambda f: -size[f])
            listed = all(any(holds(s, f) for s in sources) for f in files)
            if not listed or len(unnamed) == len(files):
                rows.append((folder or ".", sum(size.values()), listed, sum(size[f] for f in unnamed), [f.rpartition("/")[2] for f in unnamed]))
        return sorted(rows, key=lambda row: -row[1])

    def _lines(self, path):
        try:
            return (self.repo / path).read_bytes().count(b"\n")
        except OSError:
            return 0

    # Links and names

    def notes(self):
        """Every file a link can reach under the vault root, by its path (a note's without `.md`), lower case, and by
        each tail of that path."""
        if self._notes is None:
            self._notes = set()
            for folder, inner, names in os.walk(self.vault):
                inner[:] = [d for d in inner if not d.startswith(".")]
                above = Path(folder).relative_to(self.vault).parts
                for name in names:
                    parts = [part.lower() for part in (*above, name.removesuffix(".md"))]
                    self._notes.update("/".join(parts[i:]) for i in range(len(parts)))
        return self._notes

    def dead_links(self, page):
        dead = []
        for target in page.links():
            beside = Path(*page.path.parent.parts, *target.split("/"))
            near = (beside.resolve().with_name(beside.name + ".md"), beside)
            if not (any(p.is_file() for p in near) or target.lower() in self.notes()):
                dead.append(target)
        return sorted(set(dead))

    def unlisted(self):
        """Pages their folder's index does not link. A collection's own overview lists what is in the collection."""
        rows = []
        for root in {p.root for p in self.pages}:
            mine = [p for p in self.pages if p.root == root]
            index = next((p for p in mine if p.key == INDEX.removesuffix(".md")), None)
            top = root.relative_to(self.vault).as_posix()
            linked = {path for t in (index.links() if index else ()) for path in (t, posixpath.normpath(f"{top}/{t}"))}
            collections_ = {p.path.parent for p in mine if p.path.name == "_Overview.md"}
            rows += [p for p in mine if p is not index and not p.past and p.shown.removesuffix(".md") not in linked
                     and (p.path.name == "_Overview.md" or p.path.parent not in collections_)]
        return sorted(rows, key=lambda p: p.shown)

    def missing_names(self, page):
        """Names in backticks that look like a file or a folder and match nothing git lists."""
        have = {p.lower() for f in self.files for p in ("/".join(f.split("/")[:i]) for i in range(1, f.count("/") + 2))}
        tails = {"/".join(p.split("/")[i:]) for p in have for i in range(p.count("/") + 1)}
        names = re.findall(r"`([^`\n]*(?:[^`]\.[a-z_0-9]+|[^`/ ]/))`", re.sub(r"```.*?```", "", page.body, flags=re.S))
        return sorted({n for n in names if re.sub(r"^[a-z]+://", "", n).rstrip("/").lower() not in tails})


def show(title, rows):
    print(f"\n{title}: {len(rows)}")
    for row in rows:
        print("  " + row)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("only", nargs="*", metavar="text")
    parser.add_argument("--vault", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--folders", action="store_true")
    mode.add_argument("--line", action="store_true")
    mode.add_argument("--page", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        docs = Docs(REPO, args.vault or default_vault(REPO))
    except ValueError as error:
        print(f"docs: unknown ({error})")
        return 2

    if args.folders:
        for row in docs.config["folders"]:
            state = "" if (docs.vault / row["docs"]).is_dir() else "  (not there yet)"
            print(f"{row['source'] or 'the whole project'}  ->  {(docs.vault / row['docs']).as_posix()}{state}")
        return 0
    if args.page:
        for path in args.page:
            page = Page(path, path.read_text(encoding="utf-8", errors="replace"), path.parent, path.parent)
            show(f"{path}: links that go nowhere", docs.dead_links(page))
            show(f"{path}: names that match no file", docs.missing_names(page))
        return 0
    if not docs.pages:
        print(f"docs: unknown (no page under {docs.vault.as_posix()})")
        return 2

    behind, unread = docs.behind()
    uncovered = docs.uncovered()
    if args.line:
        folders = sum(not listed for _, _, listed, _, _ in uncovered)
        print(f"docs: {len(behind)} of {len(docs.pages)} pages behind the code, {len(unread)} that cannot be compared, "
              f"{folders} code folders no page lists" + "".join(f", {folder} not there" for folder in docs.absent))
        return 0

    def keep(text):
        return not args.only or any(word.lower() in text.lower() for word in args.only)

    print(f"{len(docs.pages)} pages")
    show("behind (page: commits, files changed, checked at)",
         [f"{p.shown}: {c} commits, {f} files, {p.stamp}" for p, c, f in behind if keep(p.shown)])
    show("unread (page: why)", [f"{path}: {why}" for path, why in unread if keep(path)])
    show("gone (page: source)", [f"{p.shown}: {s}" for p, s in docs.gone() if keep(p.shown)])
    show("no page (folder: lines, lines in files no page names, largest of those)",
         [f"{folder}: {lines}, {free}, {' '.join(names[:5])}" for folder, lines, listed, free, names in uncovered if not listed and keep(folder)])
    show("listed, never named (folder: lines, largest files)",
         [f"{folder}: {lines}, {' '.join(names[:5])}" for folder, lines, listed, _, names in uncovered if listed and keep(folder)])
    show("dead links (page: target)", [f"{p.shown}: {t}" for p in docs.pages for t in docs.dead_links(p) if keep(p.shown)])
    show("not linked from " + INDEX, [p.shown for p in docs.unlisted() if keep(p.shown)])
    show("not there (docs folder)", docs.absent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
