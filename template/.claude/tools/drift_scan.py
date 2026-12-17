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
that lost it, so it still hits). Test files (`*.test.*`, `*.spec.*`) never count as holders. Each moved literal that
consumer lines name prints as `held: "<literal>" left <source file>; <holder> still holds it; <n> consumer line(s) not
listed`, and does not change the exit code, so the reader can rule on a literal the filter hid.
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


def whole_texts(line):
    """The trimmed texts a consumer line names whole: each quoted string and each regex literal's body."""
    found = {next(g for g in m.groups() if g is not None).strip() for m in _QUOTED.finditer(line)}
    for m in _REGEX.finditer(line):
        body = m.group(1)
        body = body[1:] if body.startswith("^") else body
        body = body[:-1] if body.endswith("$") and not body.endswith("\\$") else body
        found.add(re.sub(r"\\(.)", r"\1", body).strip())
    return found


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
    """[(literal, source path)] removed from a source file and not held by its added lines."""
    minlen = cfg.get("min_length", 1)
    ignore = [re.compile(p) for p in cfg.get("ignore", [])]
    out = []
    for path, (removed, added, hunks) in files.items():
        if not matches(path, cfg["sources"]) or (paths and not any(path == p or matches(path, [p]) for p in paths)):
            continue
        kept = {s for line in added_code(path, added, new_text(path)) for s in literals(line)}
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


def holders(repo, cfg, files, wanted):
    """{(literal, source path): [other non-test source files that hold it]} for the moved ones: another file's added
    lines in this diff hold it, or exactly one other working-tree source file does. Comment text holds nothing."""
    sources = [p for p in git(repo, "ls-files")[1].splitlines() if matches(p, cfg["sources"]) and not _TEST_FILE.search(p)]
    added = {p: {s for line in added_code(p, files[p][1], "\n".join(read_lines(repo, p) or [])) for s in literals(line)}
             for p in files if p in sources}
    found = {}
    by_text = {t for t, _ in wanted}
    seen = {t: set() for t in by_text}
    for path in sources:
        body = read_lines(repo, path)
        if body is None:
            continue
        text = "\n".join(body)
        near = [t for t in by_text if t in text]
        if not near:
            continue
        held = {s for line in mask_comments(body, has_line_comments(path)) for s in literals(line)}
        for t in near:
            if t in held:
                seen[t].add(path)
    for lit, src in wanted:
        moved = sorted(p for p, lits in added.items() if p != src and lit in lits)
        others = sorted(p for p in seen[lit] if p != src)
        if moved:
            found[(lit, src)] = moved
        elif len(others) == 1:
            found[(lit, src)] = others
    return found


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
        body = read_lines(repo, path)
        for n, line in enumerate(body or [], 1):
            for t in whole_texts(line):
                named.setdefault(t, []).append((path, n))
    moved = holders(repo, cfg, files, [d for d in drops if d[0] in named])
    lines, hit, notes = [], set(), []
    for lit, src in drops:
        if (lit, src) in moved:
            notes.append((lit, src, moved[(lit, src)], len(named.get(lit, ()))))
            continue
        for path, n in named.get(lit, ()):
            hit.add((lit, src))
            lines.append((lit, src, path, n))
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
