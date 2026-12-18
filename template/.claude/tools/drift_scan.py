#!/usr/bin/env python3
"""Lists the files that still name a string literal a change removed.

The literals a diff removes from files matching `drift_scan.sources`, minus those the same file's added lines
still hold, are searched for in every file matching `drift_scan.consumers`, where a line hits only when the literal is a
whole quoted string there or the whole body of a regex literal (`/Task/i`, `/^Task$/`); `Tasks` or `Task list`
in quotes do not hit `Task`. Each hit prints as
`drift: "<literal>" left <source file>; still in <consumer>:<line>`; the run exits 1 when any hit exists.

A literal that left one source file but is still rendered by another is moved, not removed, and does not hit. It
counts as moved when another source file's added lines in the same diff hold it, or when exactly one other source file
in the working tree holds it (a literal several files hold is a common word, and the spec may have targeted the screen
that lost it, so it still hits). A literal the same file still holds on another line was never removed. Test files
(`*.test.*`, `*.spec.*`) never count as holders. Each moved literal that consumer lines name prints as `held:
"<literal>" left <source file>; <holder> still holds it; <n> consumer line(s) not listed`, and does not change the
exit code, so the reader can rule on a literal the filter hid.

What holds a literal depends on how the consumer line matches it. A Playwright locator that takes text (`getByText`,
`getByLabel`, `getByPlaceholder`, `getByTitle`, `getByAltText`, `getByRole`'s `name`, `hasText`, `toContainText`) matches
by substring unless the call sets `exact: true`, and the `getBy*` forms and `hasText` ignore case and whitespace; a
regex with no anchor is a substring match too. A source string that contains the literal as words of its own
(`Look` is in `Look and feel`, not in `Looking`, `data-look` or `Avatar.look`), then holds it, where an exact use (a whole-text assertion, an anchored
regex, a call the scan does not know) needs an equal string. `getByLabel`,
`getByPlaceholder`, `getByTitle` and `getByAltText` read one attribute (`aria-label`, `placeholder`, `title`, `alt`),
so the one other source that holds the literal in that attribute holds it for them, however many hold the word as text.
A spec's link to the sources it exercises is not in what the scan reads, so the count of holders stands in for it.
It runs no test and starts nothing.

Config, key `drift_scan` of the project adaptation file (read through `tools/adaptation.py`):
  sources     list of globs ('**' crosses folders) whose removed literals count
  consumers   list of globs searched for those literals
  min_length  shortest literal kept (default 1)
  ignore      list of regexes; a literal matching one is dropped (re.search)
A literal is text in single quotes, double quotes or backticks, or JSX text. No `drift_scan` key: prints
`drift_scan: not configured` and exits 0.

Text inside a code comment (`/* */`, `//`, JSX `{/* */}`) renders nothing, so a removed line counts only for its code
part. A small lexer (strings, `/* */`, and `//` except in `.css`) blanks the comment text. Which old lines are comment
comes from the old file at the merge base (`--base`, the default), so a removed line inside a block comment whose
markers did not change is seen. With `--diff-file` only the diff is known: the lexer runs over each hunk's old side
(context plus removed lines) from code state, so a removed line sits in a comment only when the hunk shows the opening
marker; a `-U0` diff shows none, so a removed line in the middle of a block comment reads as code there. A regex
literal holding a quote or `//` can fool the lexer.

Input: `git diff <merge-base with main>` (committed plus uncommitted); `--base REF` replaces main,
`--diff-file FILE` replaces git, `--paths P...` keeps only those source files.
"""
import argparse
import os
import re
import sys
from collections import namedtuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import _git_run  # noqa: E402
import adaptation  # noqa: E402
from _checkout_root import harness_root  # noqa: E402

ACCEPTS = "drift_scan.py [--repo DIR] [--base REF | --diff-file FILE] [--paths PATH ...]"
EXAMPLE = "python3 .claude/tools/drift_scan.py --base main --paths src/Board.tsx"

_QUOTED = re.compile(r"""'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`""")
_REGEX = re.compile(r"/((?:[^/\\\n*]|\\.)(?:[^/\\\n]|\\.)*)/[a-z]*")
_JSX_TEXT = re.compile(r"(?<![=\-])>([^<>{}]+)(?=<|$)")
_TEST_FILE = re.compile(r"\.(?:test|spec)\.[^/]+$")
_ATTR = re.compile(r"""["']?(aria-label|placeholder|title|alt)["']?\s*[=:]\s*\{?\s*(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`)""")
_CODE_CHARS = re.compile(r"[<>{}();=\[\]]|^\s*(//|/\*|\*|import |export |const |let |return )")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        print("drift_scan: %s\naccepts: %s\nexample: %s" % (message, ACCEPTS, EXAMPLE), file=sys.stderr)
        sys.exit(2)


def glob_re(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile("^" + out + "$")


def matches(path, globs):
    return any(glob_re(g).match(path) for g in globs)


def literals(line):
    found = []
    for m in _QUOTED.finditer(line):
        found.append(next(g for g in m.groups() if g is not None))
    for m in _JSX_TEXT.finditer(line):
        found.append(m.group(1))
    if not found and line.strip() and not _CODE_CHARS.search(line):
        found.append(line)
    return [s.strip() for s in found if s.strip()]


# How a consumer line matches the text it names: `mode` 'exact' (an equal string) or 'sub' (a string that contains
# it), `fold` (case and whitespace ignored), `attr` (the one attribute the call reads, or None).
Use = namedtuple("Use", "mode fold attr")
EXACT = Use("exact", False, None)

# Locators that take their text as argument 0, and the attribute each reads alone. `getByRole` takes it as `name`.
_TEXT_CALLS = {"getByText": (True, None), "getByLabel": (True, "aria-label"), "getByPlaceholder": (True, "placeholder"),
               "getByTitle": (True, "title"), "getByAltText": (True, "alt"), "toContainText": (False, None)}
_ATTRS = ("aria-label", "placeholder", "title", "alt")
_KEY = re.compile(r"""(?:([A-Za-z_$][\w$]*)|"([^"\n]+)"|'([^'\n]+)')\s*:\s*$""")
_NAME = re.compile(r"([A-Za-z_$][\w$]*)\s*$")
_CLOSE = {")": "(", "]": "[", "}": "{"}


class _Frame:
    __slots__ = ("kind", "name", "open", "close", "commas", "parent")

    def __init__(self, kind, name, open_, parent):
        self.kind, self.name, self.open, self.close, self.commas, self.parent = kind, name, open_, None, [], parent


def string_frames(text):
    """{offset of a string's opening quote: the innermost bracket frame holding it (or None)}. Strings and comments
    are skipped whole, so a bracket inside one opens nothing; an unmatched closer is ignored. A regex literal holding
    an unmatched bracket or a quote can fool it, which leaves a string read as an exact use."""
    out, stack, i, n = {}, [], 0, len(text)
    while i < n:
        c, two = text[i], text[i:i + 2]
        if two == "//":
            i = text.find("\n", i)
            i = n if i < 0 else i
        elif two == "/*":
            i = text.find("*/", i + 2)
            i = n if i < 0 else i + 2
        elif c in "'\"`":
            start, i = i, i + 1
            while i < n and text[i] != c and (c == "`" or text[i] != "\n"):
                i += 2 if text[i] == "\\" else 1
            out[start] = stack[-1] if stack else None
            i += 1
        elif c == "\\":
            i += 2
        else:
            if c in "([{":
                m = _NAME.search(text[max(0, i - 60):i]) if c == "(" else None
                stack.append(_Frame(c, m.group(1) if m else None, i, stack[-1] if stack else None))
            elif c in _CLOSE and stack and stack[-1].kind == _CLOSE[c]:
                stack.pop().close = i
            elif c == "," and stack:
                stack[-1].commas.append(i)
            i += 1
    return out


def use_at(text, frames, offset):
    """The `Use` of the string whose opening quote sits at `offset`, from the call it is an argument of."""
    frame = frames.get(offset)
    if frame is None:
        return EXACT
    call, fold, attr, sub = None, True, None, False
    if frame.kind == "(" and frame.name in _TEXT_CALLS and not [c for c in frame.commas if c < offset]:
        call, (fold, attr), sub = frame, _TEXT_CALLS[frame.name], True
    elif frame.kind == "{":
        key = _KEY.search(text[max(0, offset - 60):offset])
        key = next((g for g in key.groups() if g), None) if key else None
        parent = frame.parent if frame.parent and frame.parent.kind == "(" else None
        if key == "name" and parent is not None and parent.name == "getByRole":
            call, sub = parent, True
        elif key in ("hasText", "hasNotText"):
            return Use("sub", True, None)
    if not sub:
        return EXACT
    span = text[call.open:call.close if call.close is not None else len(text)]
    if re.search(r"\bexact\s*:\s*true\b", span):
        return Use("exact", False, attr)
    return Use("sub", fold or bool(re.search(r"\bignoreCase\s*:\s*true\b", span)), attr)


def named_uses(body):
    """[(text, line number, Use)]: each trimmed whole quoted string and regex-literal body a consumer file names, and
    how the call around it matches it."""
    text = "\n".join(body)
    frames, out, base = string_frames(text), [], 0
    for n, line in enumerate(body, 1):
        found = {}
        for m in _QUOTED.finditer(line):
            found[(next(g for g in m.groups() if g is not None).strip(), use_at(text, frames, base + m.start()))] = 1
        for m in _REGEX.finditer(line):
            raw = m.group(1)
            whole = raw.startswith("^") or (raw.endswith("$") and not raw.endswith("\\$"))  # an anchor ties it to a string's edge
            raw = raw[1:] if raw.startswith("^") else raw
            raw = raw[:-1] if raw.endswith("$") and not raw.endswith("\\$") else raw
            found[(re.sub(r"\\(.)", r"\1", raw).strip(), EXACT if whole else Use("sub", "i" in m.group(0).rsplit("/", 1)[1], None))] = 1
        out += [(t, n, u) for t, u in found]
        base += len(line) + 1
    return out


def norm(s, fold):
    """`s` as a locator reads it: whitespace collapsed, and case ignored when `fold`."""
    s = " ".join(s.split())
    return s.casefold() if fold else s


def mask_comments(lines, line_comments=True):
    """The lines with comment text blanked to spaces (columns kept); strings are kept whole, so a `//` in one stays."""
    out, in_block, quote = [], False, None
    for line in lines:
        res, i, n = [], 0, len(line)
        while i < n:
            c, two = line[i], line[i:i + 2]
            if in_block:
                in_block = two != "*/"
                res.append(" " if in_block else "  ")
                i += 1 if in_block else 2
            elif quote:
                res.append(c)
                if c == "\\" and i + 1 < n:
                    res.append(line[i + 1])
                    i += 2
                    continue
                quote = None if c == quote else quote
                i += 1
            elif two == "/*":
                in_block = True
                res.append("  ")
                i += 2
            elif line_comments and two == "//":
                res.append(" " * (n - i))
                break
            else:
                quote = c if c in "'\"`" else None
                res.append(c)
                i += 1
        quote = quote if quote == "`" else None
        out.append("".join(res))
    return out


def has_line_comments(path):
    return not path.endswith(".css")


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)")


def parse_diff(text):
    """{source path: (removed lines, added [(new line number, text)], hunks)} from a unified diff. A hunk is
    [(old line number, text, removed?)]: the old side, context lines included."""
    files, old, new, hunk, no, nno = {}, None, None, None, 0, 0
    for line in text.splitlines():
        m = _HUNK.match(line)
        if m and (new or old):
            hunk, no, nno = [], int(m.group(1)) + (1 if m.group(2) == "0" else 0), int(m.group(3))
            files[new or old][2].append(hunk)
        elif line.startswith("--- "):
            old = line[4:].strip()
            old = old[2:] if old.startswith("a/") else None
        elif line.startswith("+++ "):
            new = line[4:].strip()
            new = new[2:] if new.startswith("b/") else None
            path = new or old
            if path:
                files.setdefault(path, ([], [], []))
            hunk = None
        elif hunk is not None and line[:1] in ("-", "+", " "):
            path = new or old
            if line[0] == "+":
                files[path][1].append((nno, line[1:]))
                nno += 1
                continue
            hunk.append((no, line[1:], line[0] == "-"))
            no += 1
            nno += line[0] == " "
            if line[0] == "-":
                files[path][0].append(line[1:])
    return files


def git(repo, *args):
    r = _git_run.run(args, prefix=("-C", repo), timeout=None)
    return r.returncode, r.text


def read_diff(repo, base):
    """(diff text, merge-base sha)."""
    code, mb = git(repo, "merge-base", "HEAD", base)
    if code != 0:
        sys.exit("drift_scan: no merge-base between HEAD and %s" % base)
    _, text = git(repo, "diff", "-U0", "--relative", "--no-color", "--no-ext-diff", mb.strip())
    return text, mb.strip()


def removed_code(path, hunks, old_text):
    """The removed lines of one file with comment text blanked. The old file (when known) says which old lines are
    comment; a removed line the old file does not match, or no old file, falls back to lexing each hunk's old side."""
    marks = has_line_comments(path)
    whole = mask_comments(old_text.splitlines(), marks) if old_text is not None else None
    raw = old_text.splitlines() if old_text is not None else []
    out = []
    for hunk in hunks:
        side = mask_comments([t for _, t, _ in hunk], marks)
        for (n, text, gone), masked in zip(hunk, side):
            if not gone:
                continue
            out.append(whole[n - 1] if whole is not None and 0 < n <= len(raw) and raw[n - 1] == text else masked)
    return out


def added_code(path, added, new_text):
    """The added lines of one file with comment text blanked. The new file (when known) says which new lines are
    comment; an added line it does not match, or no new file, falls back to lexing each run of added lines."""
    marks = has_line_comments(path)
    raw = new_text.splitlines() if new_text is not None else []
    whole = mask_comments(raw, marks) if raw else None
    runs, out = [], []
    for n, text in added:
        if runs and runs[-1][-1][0] == n - 1:
            runs[-1].append((n, text))
        else:
            runs.append([(n, text)])
    for run in runs:
        side = mask_comments([t for _, t in run], marks)
        for (n, text), masked in zip(run, side):
            out.append(whole[n - 1] if whole is not None and 0 < n <= len(raw) and raw[n - 1] == text else masked)
    return out


def dropped(files, cfg, paths, old_text=lambda path: None, new_text=lambda path: None):
    """[(literal, source path)] removed from a source file and not held by it any more: its added lines and its other
    lines hold none."""
    minlen = cfg.get("min_length", 1)
    ignore = [re.compile(p) for p in cfg.get("ignore", [])]
    out = []
    for path, (removed, added, hunks) in files.items():
        if not matches(path, cfg["sources"]) or (paths and not any(path == p or matches(path, [p]) for p in paths)):
            continue
        kept = {s for line in added_code(path, added, new_text(path)) for s in literals(line)}
        now = new_text(path)
        if now is not None:
            kept |= {s for line in mask_comments(now.splitlines(), has_line_comments(path)) for s in literals(line)}
        seen = set()
        for line in removed_code(path, hunks, old_text(path)):
            for s in literals(line):
                if s in kept or s in seen or len(s) < minlen or any(p.search(s) for p in ignore):
                    continue
                seen.add(s)
                out.append((s, path))
    return out


def consumer_files(repo, cfg):
    _, listing = git(repo, "ls-files")
    return [p for p in listing.splitlines() if matches(p, cfg["consumers"])]


def read_lines(repo, path):
    try:
        with open(os.path.join(repo, path), encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


class Holders:
    """Which other source files hold a removed literal for a consumer line's `Use`. A source file's literals are read
    once, with comment text blanked (it holds nothing), and so are its `aria-label`/`placeholder`/`title`/`alt` values."""

    def __init__(self, repo, cfg, files):
        self.repo, self.files = repo, files
        self.sources = [p for p in git(repo, "ls-files")[1].splitlines() if matches(p, cfg["sources"]) and not _TEST_FILE.search(p)]
        self._text, self._lits, self._attrs, self._added = {}, {}, {}, {}

    def text(self, path):
        if path not in self._text:
            body = read_lines(self.repo, path)
            self._text[path] = None if body is None else "\n".join(body)
        return self._text[path]

    def lits(self, path):
        """The literals of a source file's working tree, comments blanked."""
        if path not in self._lits:
            body = (self.text(path) or "").splitlines()
            self._lits[path] = [s for line in mask_comments(body, has_line_comments(path)) for s in literals(line)]
        return self._lits[path]

    def attrs(self, path, attr):
        """The values a source file gives `attr`, comments blanked."""
        if path not in self._attrs:
            body = (self.text(path) or "").splitlines()
            found = {}
            for line in mask_comments(body, has_line_comments(path)):
                for m in _ATTR.finditer(line):
                    found.setdefault(m.group(1), []).append(next(g for g in m.groups()[1:] if g is not None).strip())
            self._attrs[path] = found
        return self._attrs[path].get(attr, [])

    def added(self, path):
        """The literals a diff's added lines put in a source file."""
        if path not in self._added:
            self._added[path] = [s for line in added_code(path, self.files[path][1], self.text(path)) for s in literals(line)]
        return self._added[path]

    def of(self, lit, src, use):
        """The source files that hold `lit` for `use`, `[src]` when only `src` itself still does (a longer string of
        its own), else `[]`. A literal is held when another source's added lines hold it or exactly one other source
        does (several make it a common word); for an attribute call the one other source that has it in that
        attribute holds it, however many hold it as text."""
        fold, needle = use.fold, norm(lit, use.fold)
        if use.mode == "sub":
            edges = re.compile(r"(?<![\w/-])(?<!\w\.)" + re.escape(needle) + r"(?![\w/-])(?!\.\w)")

            def has(s):
                return edges.search(norm(s, fold)) is not None
        else:
            def has(s):
                return s == lit
        near = [p for p in self.sources if p != src and self.text(p) is not None
                and (needle in norm(self.text(p), fold) if use.mode == "sub" else lit in self.text(p))]
        moved = sorted(p for p in self.files if p in near and any(has(s) for s in self.added(p)))
        if moved:
            return moved
        others = sorted(p for p in near if any(has(s) for s in self.lits(p)))
        if len(others) == 1:
            return others
        if use.mode == "sub" and self.text(src) is not None and any(has(s) for s in self.lits(src)):
            return [src]
        if use.attr:
            by_attr = sorted(p for p in near if any(has(s) for s in self.attrs(p, use.attr)))
            if len(by_attr) == 1:
                return by_attr
        return []


def main(argv=None):
    ap = _Parser(prog="drift_scan.py", add_help=False)
    ap.add_argument("--repo", default=None)
    ap.add_argument("--base", default="main")
    ap.add_argument("--diff-file", default=None)
    ap.add_argument("--paths", nargs="+", default=[])
    args = ap.parse_args(argv)
    repo = args.repo or harness_root()
    cfg = adaptation.get(os.path.join(repo, ".claude"), "drift_scan")
    if not cfg:
        print("drift_scan: not configured")
        return 0
    if not (isinstance(cfg.get("sources"), list) and isinstance(cfg.get("consumers"), list)):
        print("drift_scan: drift_scan needs `sources` and `consumers` lists\naccepts: %s\nexample: %s" % (ACCEPTS, EXAMPLE),
              file=sys.stderr)
        return 2
    mb = None
    if args.diff_file:
        with open(args.diff_file, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    else:
        text, mb = read_diff(repo, args.base)
    files = parse_diff(text)
    drops = dropped(files, cfg, args.paths,
                    lambda path: (lambda r: r[1] if r[0] == 0 else None)(git(repo, "show", "%s:./%s" % (mb, path))) if mb else None,
                    lambda path: "\n".join(read_lines(repo, path) or []) or None)
    named = {}
    consumers = consumer_files(repo, cfg)
    for path in consumers:
        for text, n, use in named_uses(read_lines(repo, path) or []):
            named.setdefault(text, []).append((path, n, use))
    holders = Holders(repo, cfg, files)
    lines, hit, notes = [], set(), []
    for lit, src in drops:
        held, count = set(), 0
        for path, n, use in named.get(lit, ()):
            by = holders.of(lit, src, use)
            if by == [src]:
                continue
            if by:
                held.update(by)
                count += 1
                continue
            hit.add((lit, src))
            lines.append((lit, src, path, n))
        if held:
            notes.append((lit, src, sorted(held), count))
    order = {d: i for i, d in enumerate(drops)}
    for lit, src, path, n in sorted(lines, key=lambda r: (order[(r[0], r[1])], r[2], r[3])):
        print('drift: "%s" left %s; still in %s:%d' % (lit, src, path, n))
    for lit, src, where, count in notes:
        print('held: "%s" left %s; %s still holds it%s; %d consumer line(s) not listed'
              % (lit, src, where[0], " (+%d more)" % (len(where) - 1) if len(where) > 1 else "", count))
    print("drift_scan: %d literal(s) removed from sources, %d still named in %d consumer line(s), %d consumer file(s) scanned%s"
          % (len(drops), len(hit), len(lines), len(consumers),
             ", %d moved to another source file" % len(notes) if notes else ""))
    return 1 if lines else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
