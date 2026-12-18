#!/usr/bin/env python3
"""Run the checks a change's paths reach, never the whole suite.

    python3 .claude/tools/reach_run.py [--base REF] [--dry-run] [--paths PATH [PATH ...]]

The table is `gate_cadence` in the adaptation files (`tools/gate_cadence.py` owns its shape, and a table it rejects
is refused):
  - `reach`: [{"name", "paths": [glob...], "readers": [glob...], "cmd"}]. Each entry whose globs match a changed path runs
    once; `{paths}` in `cmd` becomes its matched paths, double-quoted and space-joined, and a `cmd`
    without it runs once as written. `readers` is optional: for each changed path the entry matches, every tracked file
    matching those globs whose text names that path joins the entry's matched paths. A file names a path when a quoted
    string literal in it is that path (repo-relative) or resolves to it from the reader's own folder (so a same-named
    file in another folder does not match), when a glob literal or template path pattern it contains matches the path
    (a directory prefix such as `src/ui` names files under it; a bare word counts when it is a folder that exists at
    the root or beside the reader and holds the path, in any call, so a label array naming such a word adds its reader
    for one extra run, and the run prints that reader with the word and the folder; a bare glob such as `*.css` matches only inside the reader's own folder), or when the quoted path
    resolves to the path's folder. Comments are masked. Collected
    paths that no longer exist are not passed; an entry whose matched
    paths were all deleted prints `skipped` rather than run a path-less form.
  - `reach_exempt`: globs for paths that owe no check.
  - `reach_fallback`: the project's full form. A changed path no entry matches and no exempt glob
    covers fails closed to it, and the run names those paths.
A glob with no `/` in the table matches a file name at any depth; `**` crosses folders, `*` and `?` do not.

Paths default to `git diff --name-only <merge-base with main>...HEAD` plus uncommitted and untracked
files; `--base` replaces the merge-base ref, `--paths` replaces collection and is passed as given. Commands run from the
repo root through the platform shell. Exit 0 on pass, 1 on any failed command, 2 when the table is absent or
malformed, or the arguments are refused.

A command `gate_cadence.wide` classifies as wide runs only where a wide run may start (`hooks/_wide_runs.py`
`gate_caller`: the session or a `gate` sidecar). In any other sidecar job it is printed as `owed to the gate` and not
run, and the verdict line names it: the wide guard reads the Bash command, never the table's commands this tool runs,
so the tool applies the same classifier itself (`orchestration` reference `brief_checks.md`).
"""
import os
import posixpath
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import adaptation  # noqa: E402
import cli_usage  # noqa: E402
import gate_cadence  # noqa: E402
from drift_scan import mask_comments as _mask_lines, template_parts  # noqa: E402  (the one comment masker and template scanner)

sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks"))
import _git_run  # noqa: E402
import _wide_runs  # noqa: E402

CLAUDE_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(CLAUDE_DIR)
ACCEPTS = "[--base <ref>] [--dry-run] [--paths <path> ...]; paths come from git when --paths is absent"
EXAMPLE = "python3 .claude/tools/reach_run.py --dry-run --paths src/ui/AddKeys.tsx shared/dates.ts"


def glob_regex(pattern, anywhere=True):
    """A regex for a glob; a pattern with no `/` matches a file name at any depth unless `anywhere` is false."""
    pattern = pattern.replace("\\", "/")
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    body = "".join(out)
    if anywhere and "/" not in pattern:
        body = "(?:.*/)?" + body
    return re.compile("^" + body + "$")


def matches(path, patterns):
    return any(glob_regex(p).match(path) for p in patterns)


def git_lines(*args):
    done = _git_run.run(args, prefix=("-C", str(ROOT)), timeout=None)
    return [line.strip().replace("\\", "/") for line in done.text.splitlines() if line.strip()]


def collect(base):
    point = base
    if not point:
        found = git_lines("merge-base", "main", "HEAD")
        point = found[0] if found else "HEAD"
    paths = git_lines("diff", "--relative", "--name-only", "%s...HEAD" % point)
    paths += git_lines("diff", "--relative", "--name-only", "HEAD")
    paths += git_lines("ls-files", "--others", "--exclude-standard")
    return list(dict.fromkeys(paths))


def quote(path):
    return '"%s"' % path.replace('"', '\\"')


# Commands run with shell=True, which on Windows is `cmd.exe /c <command>`: cmd.exe's line is 8191 characters, and a .cmd shim
# (npx) fails a little under 8100 (measured: 7990 ran, 8090 failed with "syntax of the command is incorrect"). A chunk past it
# fails and its paths never run.
CMD_LIMIT = 7500


def commands(cmd, paths):
    """`cmd` with `{paths}` filled, split into as many commands as keep each line within CMD_LIMIT."""
    if "{paths}" not in cmd:
        return [cmd]
    room = CMD_LIMIT - len(cmd.replace("{paths}", ""))
    out, part, used = [], [], 0
    for p in (quote(p) for p in paths):
        if part and used + len(p) + 1 > room:
            out.append(cmd.replace("{paths}", " ".join(part)))
            part, used = [], 0
        part.append(p)
        used += len(p) + 1
    out.append(cmd.replace("{paths}", " ".join(part)))
    return out


QUOTED = [re.compile(p, re.S) for p in (
    r'"((?:\\.|[^"\\\n])*)"',
    r"'((?:\\.|[^'\\\n])*)'",
    r"`((?:\\[\s\S]|[^`\\])*)`",
)]

def mask_comments(text):
    """`text` with comment text blanked to spaces (columns kept); strings are kept whole, so a `//` in one stays."""
    return "\n".join(_mask_lines(text.splitlines()))


def _pure_dots(lit):
    return bool(lit) and set(lit) <= set("./")


def _template_regex(raw):
    """A template body with `${...}` holes as a regex over a path, when its static text names a folder; else None."""
    chunks = template_parts(raw)
    if chunks is None:
        return None
    text = "".join(body for kind, body in chunks if kind == "lit")
    if "/" not in text or not re.search(r"[A-Za-z0-9]", text):
        return None
    return re.compile("^" + "".join(re.escape(body) if kind == "lit" else "[^/]*" for kind, body in chunks) + "$")


def path_refs(reader, text):
    """Paths `text` names, from a reader in `reader`'s folder: (exact paths, directories it reads, path patterns, bare
    words), where the words map each folder a bare word names to that word and a folder a path names is not among them.

    A quoted literal names a path when it is that path (repo-relative or from the reader's folder), matches it as a glob
    (`*`, `?`, `**`) or template (`${...}` over a folder path), or is a directory that holds it. A bare word is read as
    a directory when it is a folder that exists at the root or beside the reader, whatever call it sits in; a bare glob
    is read from the reader's own folder only; a pure-dots literal (a root computed as `../..`) names no folder of its
    own."""
    here = posixpath.dirname(reader)
    masked = mask_comments(text)
    exact, dirs, patterns, words = set(), set(), [], {}
    for m in (mm for pattern in QUOTED for mm in pattern.finditer(masked)):
        raw = m.group(1).replace("\\", "/").strip()
        if not raw or "://" in raw:
            continue
        if "${" in raw:
            if _template_regex(posixpath.normpath(raw)) is None:
                continue
            for base in (posixpath.normpath(raw), posixpath.normpath(posixpath.join(here, raw))):
                rx = _template_regex(base)
                if rx is not None:
                    patterns.append(rx)
            continue
        if "*" in raw or ("?" in raw and "=" not in raw and ":" not in raw):
            pat = raw.split("#")[0]
            if _pure_dots(pat):
                continue
            patterns.append(glob_regex(posixpath.normpath(pat), anywhere=False))
            patterns.append(glob_regex(posixpath.normpath(posixpath.join(here, pat)), anywhere=False))
            continue
        lit = raw.split("?")[0].split("#")[0].strip()
        if not lit or _pure_dots(lit):
            continue
        for c in (posixpath.normpath(lit), posixpath.normpath(posixpath.join(here, lit))):
            if c == ".":
                continue
            c = c[:-1] if c.endswith("/") else c
            if not c:
                continue
            exact.add(c)
            if os.path.isdir(os.path.join(ROOT, c)):
                if "/" in lit:
                    dirs.add(c)
                else:
                    words.setdefault(c, lit)
    return exact, dirs, patterns, {c: w for c, w in words.items() if c not in dirs}


def readers_for(globs, targets):
    """(readers, why): tracked files matching `globs` whose text names one of `targets`, and for each reader added only
    by a bare word the (word, folder) pairs that reached a target. A word is the one reach that is over-inclusive on
    data (a label array naming a folder), so the plan states it."""
    found, why = [], {}
    for reader in (p for p in git_lines("ls-files") if matches(p, globs)):
        try:
            with open(os.path.join(ROOT, reader), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        exact, dirs, patterns, words = path_refs(reader, text)
        if any(target in exact or any(target.startswith(d + "/") for d in dirs)
               or any(rx.match(target) for rx in patterns) for target in targets):
            found.append(reader)
            continue
        by_word = sorted({(w, c) for c, w in words.items() if any(target.startswith(c + "/") for target in targets)})
        if by_word:
            found.append(reader)
            why[reader] = by_word
    return sorted(found), why


def plan(table, paths):
    """Entries that run (name, cmd template, matched paths), and the paths no entry or exemption covers."""
    steps, covered = [], set()
    for entry in table["reach"]:
        hit = [p for p in paths if matches(p, entry["paths"])]
        if hit:
            extra, why = readers_for(entry["readers"], hit) if entry.get("readers") else ([], {})
            steps.append((entry["name"], entry["cmd"], hit + [p for p in extra if p not in hit], why))
            covered.update(hit)
    exempt = table.get("reach_exempt") or []
    loose = [p for p in paths if p not in covered and not matches(p, exempt)]
    return steps, loose


def owed(cmd):
    """The wide runs `cmd` starts when this process may not start one (a dispatched job that is not a gate), else []."""
    if _wide_runs.gate_caller({}, os.environ):
        return []
    return _wide_runs.classify(cmd, ROOT, ROOT)


def execute(name, cmd, count):
    started = time.time()
    sys.stdout.flush()
    code = subprocess.run(cmd, shell=True, cwd=ROOT).returncode
    print("reach: %s %d path(s) -> exit %d in %.0fs" % (name, count, code, time.time() - started))
    sys.stdout.flush()
    return code


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = cli_usage.ShapeParser(prog="reach_run.py", add_help=False)
    parser.accepts, parser.example = ACCEPTS, EXAMPLE
    parser.add_argument("--base")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--paths", nargs="*")
    args = parser.parse_args(argv)
    table = adaptation.get(CLAUDE_DIR, "gate_cadence")
    if not isinstance(table, dict) or "reach" not in table:
        print("reach: not configured")
        sys.stdout.write(cli_usage.refusal("a `gate_cadence.reach` list in adaptation.json",
                                           'gate_cadence.reach: [{"name": "app", "paths": ["src/**"], "cmd": "npx vitest related --run {paths}"}]'))
        return 2
    errors = gate_cadence.errors(table)
    if errors:
        print("reach: not configured (gate_cadence %s)" % "; ".join(errors))
        return 2
    given = args.paths is not None
    paths = [p.replace("\\", "/") for p in (args.paths if given else collect(args.base))]
    gone = set() if given else {p for p in paths if not os.path.exists(os.path.join(ROOT, p))}
    steps, loose = plan(table, paths)
    fallback = table.get("reach_fallback") or ""
    if loose and not fallback:
        print("reach: not configured (%d path(s) match no entry and no reach_fallback is set: %s)"
              % (len(loose), ", ".join(loose)))
        return 2
    failed, left = [], []
    for name, cmd, hit, why in steps:
        for reader, pairs in sorted(why.items()):
            for word, folder in pairs:
                print('reach: %s adds %s: the bare word "%s" names folder %s, which holds a changed path' % (name, reader, word, folder))
        live = [p for p in hit if p not in gone]
        if "{paths}" in cmd and not live:
            print("reach: %s %d path(s) -> skipped (all deleted)" % (name, len(hit)))
            continue
        run_cmds = commands(cmd, live)
        if any(owed(run_cmd) for run_cmd in run_cmds):
            print("reach: %s %d path(s) -> owed to the gate (a wide run; this job is not a gate)" % (name, len(hit)))
            left.append(name)
        elif args.dry_run:
            for run_cmd in run_cmds:
                print("reach: plan %s %d path(s): %s" % (name, len(hit), run_cmd))
        elif any([execute(name, run_cmd, len(hit)) != 0 for run_cmd in run_cmds]):
            failed.append(name)
    if loose:
        print("reach: %d path(s) match no entry: %s -> fallback" % (len(loose), ", ".join(loose)))
        if owed(fallback):
            print("reach: fallback %d path(s) -> owed to the gate (a wide run; this job is not a gate)" % len(loose))
            left.append("fallback")
        elif args.dry_run:
            print("reach: plan fallback %d path(s): %s" % (len(loose), fallback))
        elif execute("fallback", fallback, len(loose)) != 0:
            failed.append("fallback")
    if args.dry_run:
        print("reach: dry run, nothing ran")
        return 0
    due = " (owed to the gate: %s)" % ", ".join(left) if left else ""
    print("reach: fail (%s)%s" % (", ".join(failed), due) if failed else "reach: pass" + due)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
