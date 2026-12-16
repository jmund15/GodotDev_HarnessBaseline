#!/usr/bin/env python3
"""Rule-text units, read by `tools/restate_scan.py`.

A unit is a sentence or table row of rule text (`units`), hashed over its normalised text. The scope (`paths` globs
and the row directory `restate_scan` writes) comes from the `instruction_scope` key of the project adaptation file,
read through `tools/adaptation.py`.

The behavior-claim ledger (`check`, `stub`, `add`, `list`) is retired: a tool-behavior claim is checked against the
code it names (`instruction_quality` §17), and the command refuses and says so.
"""
from __future__ import annotations

import bisect
import functools
import hashlib
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adaptation  # noqa: E402
from triage import glob_regex  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
import _git_run  # noqa: E402

_JS_CODE = re.compile(r"(?:[<>]=?|===?|!==?)\s*\d|[A-Z_]{3,}\s*[:=]\s*\d|\b\d+\s*\*\s*\d+")

# ---- units ---------------------------------------------------------------------------------------
_SPLIT = re.compile(r"(?<=[.;?!])\s+(?=[A-Z`*(\[])")
_HEADING = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")
_LIST_START = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_HRULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_LEAD = re.compile(r"^\s*(?:(?:>\s*)+|(?:[-*+]|\d+[.)])\s+)+")


@dataclass
class Unit:
    path: str
    line_start: int
    line_end: int
    heading: str
    raw: str
    norm: str
    hash: str
    kind: str


@dataclass
class Scope:
    paths: list
    rows_dir: str | None
    invalid: list = field(default_factory=list)


def norm(text: str) -> str:
    t = unicodedata.normalize("NFC", text)
    t = t.replace("`", "").replace("*", "")
    t = _LEAD.sub("", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def sentence_hash(normed: str) -> str:
    return hashlib.sha256(normed.encode("utf-8")).hexdigest()[:16]


def _unit(path, ls, le, heading, raw, kind):
    raw = re.sub(r"\s*\n\s*", " ", raw.strip())
    n = norm(raw)
    return Unit(path, ls, le, heading, raw, n, sentence_hash(n), kind)


class _Parsed:
    def __init__(self, path, text):
        self.path = path
        self.units: list[Unit] = []
        self.lines = text.splitlines()
        (self._parse_js if path.endswith(".js") else self._parse_md)()

    def _parse_js(self):
        for i, raw in enumerate(self.lines):
            s = raw.strip()
            if s.startswith(("//", "*", "/*")) or _JS_CODE.search(s):
                self.units.append(_unit(self.path, i + 1, i + 1, "", raw, "js"))

    def _parse_md(self):
        lines = self.lines
        i, n = 0, len(lines)
        if n and lines[0].strip() == "---":
            j = 1
            while j < n and lines[j].strip() != "---":
                j += 1
            i = j + 1 if j < n else 0
        heading, fence, cur = "", False, []

        def flush():
            nonlocal cur
            if cur:
                self._flush_md(cur, heading)
                cur = []

        while i < n:
            raw = lines[i]
            s = raw.strip()
            if s.startswith("```"):
                flush()
                fence = not fence
            elif fence:
                pass  # a fenced line makes no unit
            elif not s:
                flush()
            elif _HEADING.match(raw):
                flush()
                heading = s.lstrip("#").strip()
            elif _HRULE.match(raw):
                flush()
            elif s.startswith("|"):
                flush()
                if not _TABLE_SEP.match(raw):
                    self.units.append(_unit(self.path, i + 1, i + 1, heading, raw, "table"))
            elif _LIST_START.match(raw):
                flush()
                cur = [i]
            else:
                cur.append(i)
            i += 1
        flush()

    def _flush_md(self, idxs, heading):
        lines = [self.lines[i] for i in idxs]
        offs, pos = [], 0
        for l in lines:
            offs.append(pos)
            pos += len(l) + 1
        joined = "\n".join(lines)
        cuts = [(m.start(), m.end()) for m in _SPLIT.finditer(joined)]
        starts = [0] + [c[1] for c in cuts]
        ends = [c[0] for c in cuts] + [len(joined)]
        for st, en_ in zip(starts, ends):
            seg = joined[st:en_]
            if not seg.strip():
                continue
            st += len(seg) - len(seg.lstrip())
            ls = idxs[bisect.bisect_right(offs, st) - 1] + 1
            le = idxs[bisect.bisect_right(offs, max(st, en_ - 1)) - 1] + 1
            self.units.append(_unit(self.path, ls, le, heading, joined[st:en_], "prose"))


_PARSE_CACHE: dict = {}


def _parsed(path, text):
    key = (path, hash(text), len(text))
    p = _PARSE_CACHE.get(key)
    if p is None:
        if len(_PARSE_CACHE) > 64:
            _PARSE_CACHE.clear()
        p = _PARSE_CACHE[key] = _Parsed(path, text)
    return p


def units(path: str, text: str) -> list:
    """Sentence and table-row units of `text`; headings, frontmatter, fences and rules make none."""
    return list(_parsed(path, text).units)


# ---- scope and git -------------------------------------------------------------------------------
def load_scope(claude_dir) -> Scope:
    raw = adaptation.get(claude_dir, "instruction_scope")
    paths = raw.get("paths") if isinstance(raw, dict) else None
    rows_dir = raw.get("rows_dir") if isinstance(raw, dict) else None
    invalid = []
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
        invalid.append("instruction_scope.paths is empty or not a list of globs")
        paths = []
    if not isinstance(rows_dir, str) or not rows_dir:
        invalid.append("instruction_scope.rows_dir is missing")
        rows_dir = None
    return Scope(paths, rows_dir, invalid)


_glob_re = functools.lru_cache(maxsize=None)(glob_regex)


def _matches(globs, path):
    return any(_glob_re(g).match(path) for g in globs)


def in_scope(scope: Scope, path: str) -> bool:
    return _matches(scope.paths, path)


def narrow(paths, path):
    for p in paths:
        p = p.replace("\\", "/")
        p = p[2:] if p.startswith("./") else p
        if path == p or path.startswith(p.rstrip("/") + "/") or _glob_re(p).match(path):
            return True
    return False


def git(repo, *args):
    r = _git_run.run(args, prefix=("-C", str(repo), "-c", "core.quotepath=off"), timeout=None)
    if r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.err_text.strip()))
    return r.text


def changed_lines(repo, base, scope, paths=None, staged=False, rev=None) -> dict:
    """{path: set(line)}: the added side of `git diff -U0 <base>` (`--cached` when staged) for in-scope
    files, plus every line of an untracked in-scope file unless staged. `paths` narrows both."""
    def keep(p):
        return in_scope(scope, p) and (not paths or narrow(paths, p))

    args = ["diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff"]
    if staged:
        args.append("--cached")
    diff = git(repo, *args, base, *([rev] if rev else []))
    out, cur = {}, None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            cur = line[6:].split("\t")[0] if line.startswith("+++ b/") else None
            if cur is not None and not keep(cur):
                cur = None
            if cur is not None:
                out.setdefault(cur, set())
        elif line.startswith("@@") and cur is not None:
            m = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                out[cur].update(range(start, start + count))
    if not staged and not rev:
        for p in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            if p and keep(p):
                try:
                    n = len(Path(repo, p).read_text(encoding="utf-8").splitlines())
                except (OSError, UnicodeDecodeError):
                    out[p] = {1}
                    continue
                out[p] = set(range(1, n + 1))
    return {p: ls for p, ls in out.items() if ls}


# ---- rows ----------------------------------------------------------------------------------------
def read_jsonl(path):
    rows, bad = [], 0
    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return rows, bad
    with fh:
        for l in fh:
            if not l.strip():
                continue
            try:
                r = json.loads(l)
            except ValueError:
                bad += 1
                continue
            if isinstance(r, dict):
                rows.append(r)
            else:
                bad += 1
    return rows, bad

# ---- scope setup shared with tools/restate_scan.py ------------------------------------------------


def setup_scope(repo, rows_dir_arg, no_scope):
    """(scope, absolute rows_dir), or None after printing `no_scope` and the invalid keys."""
    scope = load_scope(repo / ".claude")
    if scope.invalid:
        print(no_scope + " [" + "; ".join(scope.invalid) + "]")
        return None
    rows_dir = rows_dir_arg or scope.rows_dir
    return scope, rows_dir if os.path.isabs(rows_dir) else str(repo / rows_dir)


RETIRED = ("check", "stub", "add", "list")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    words = [word for word in argv if word in RETIRED]
    print("rule_units.py has no command%s: the behavior-claim ledger is retired. Check a claim against the code it "
          "names (`instruction_quality` §17); `restate_scan.py` reads `units()`." %
          (" `%s`" % words[0] if words else ""), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
