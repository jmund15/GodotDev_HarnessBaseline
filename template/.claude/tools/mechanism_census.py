"""Harness size by area with its change, and the redesign population, both read from git.

    python3 .claude/tools/mechanism_census.py [--ref main] [--days 30] [--repo DIR]

Definitions:
- size by area: code lines are the `CODE_EXT` files under `.claude/` at `--ref` outside `.claude/tests/` and
  `.claude/scratch/`; test lines are those under `.claude/tests/`. A file takes the `areas` row (`adaptation.json`,
  read through `adaptation.get`) whose prefix is longest among those that start its path; a file no row matches is
  `unassigned`. A test file's area is the area of the code file its name binds to by `named_for`; when it binds more
  than one code file, the one with the longest stem decides; a test file that binds no code file takes the longest
  `areas` prefix that starts its own path. `change` is the delta against the newest commit on `--ref` older than
  `--days`, absent when there is none.
- fix commit: a commit with subject `fix(` or `fix:` on the ref, no merges. Every one counts, whatever its scope text.
- redesign population (`most_fixed`): tracked mechanism files (`mechanism_path`: code, doctrine, workflows, git
  hooks) with a counted fix since `FIX_SINCE`, or since the file's last redesign (`--days` does not move it); data
  files (settings, locks, registries), project files, records, tests and scratch are excluded. `runtime_harness_path`
  owns the broader scope for plan-review evidence.
"""
import argparse
import collections
import datetime
import math
import os
import re
import sys

_SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _SCRIPTS_DIR)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
import adaptation  # noqa: E402
from _checkout_root import harness_root  # noqa: E402
from _git_run import run as git_run  # noqa: E402
from _proof_runner.catalog import named_for  # noqa: E402

CODE_EXT = (".py", ".ps1", ".sh", ".js", ".mjs")
CODE_EXT_PATTERN = "(?:%s)" % "|".join(re.escape(e) for e in CODE_EXT)
CODE_FILE_RE = re.compile(CODE_EXT_PATTERN + "$")
MECHANISM_EXT = (".md", ".cjs", ".yml")  # beside CODE_EXT: the files whose text or code decides something
FIX_RE = re.compile(r"^fix(\(|:)")
TRAILER_RE = re.compile(r"^(Redesigns|Plan):[ \t]*(\S+)[ \t]*$", re.M)
TOP_SHARE = 0.05
MIN_REPEAT_FIXES = 2  # counted fixes that make a file a repeat: the floor for listing it and for the edit notice
FIX_SINCE = "2026-09-21"  # counted fixes start here, never a rolling window; a file's redesign restarts its own
DEFAULT_DAYS = 30  # how far back size `change` compares
HARNESS_ROOTS = (".claude", "template/.claude")
# The GitHub workflows are runtime, and the set is the tracked files under this directory, never a hand list:
# a workflow added after the list was written (main_check_full) would otherwise lose its fixes.
RUNTIME_WORKFLOW_DIR = ".github/workflows"
RUNTIME_OUTSIDE_HARNESS_ROOTS = frozenset({
    ".github/ruleset-main.json",
    "bootstrap.sh", "publish.sh", "baseline.manifest.json", "tools/audit_baseline.py", "tools/gen_manifest.py",
    "tools/identity_digests.json", "tools/layer_entries.json",
})
RUNTIME_DIRS = frozenset({
    "agents", "auto-memory", "commands", "generated", "githooks", "guards", "hooks", "output-styles", "reference",
    "rules", "schemas", "scripts", "skills", "templates", "tools", "user_scope", "workflows",
})
NON_RUNTIME_DIRS = frozenset({"logs", "plans", "records", "scratch", "sessions", "tests"})
RUNTIME_ROOT_FILE = re.compile(r"(?:CLAUDE(?:\.[^/]+)?\.md|settings(?:\.[^/]+)?\.json|"
                               r"cloud-setup\.sh|gitignore\.harness|searchignore\.harness|prototype_registry\.md|"
                               r"harness-goal\.md|baseline\.lock\.json)")
HISTORY_PATHS = (*HARNESS_ROOTS, RUNTIME_WORKFLOW_DIR, *sorted(RUNTIME_OUTSIDE_HARNESS_ROOTS))


def runtime_harness_path(path: str) -> bool:
    """Whether this repo-relative path belongs to the authored runtime, not its records or proofs."""
    if path in RUNTIME_OUTSIDE_HARNESS_ROOTS:
        return True
    if path.startswith(RUNTIME_WORKFLOW_DIR + "/") and path.endswith(".yml"):
        return True
    for root in HARNESS_ROOTS:
        if path.startswith(root + "/"):
            relative = path[len(root) + 1:]
            break
    else:
        return False
    parts = relative.split("/")
    if re.search(r"[{}*?\[\]]", relative) or any(p in {"", ".", ".."} for p in parts):
        return False
    if len(parts) == 1:
        return RUNTIME_ROOT_FILE.fullmatch(relative) is not None
    return (parts[0] in RUNTIME_DIRS and not NON_RUNTIME_DIRS.intersection(parts[:-1])
            and not parts[-1].endswith((".jsonl", ".log")))


def git(repo, *args):
    out = git_run(args, cwd=repo)
    return out.text if out.returncode == 0 else ""


def list_items(files, prefix, pattern):
    return [f for f in files if f.startswith(prefix + "/") and pattern.search(f)]


def ref_line_counts(repo, ref):
    """{path: line count} of every text file under `.claude/` at `ref`, from one `git grep -c`: the working tree
    never enters, so a dirty checkout or a worktree on another branch reads the same as the ref's `head`. A file
    with no line (empty, or binary) is absent and counts 0."""
    counts = {}
    for line in git(repo, "grep", "-c", "-I", "-e", "", ref, "--", ".claude").splitlines():
        path, sep, count = line.partition(":")[2].rpartition(":")
        if sep and count.isdigit():
            counts[path] = int(count)
    return counts


def area_rows(repo):
    """This project's `[area, prefix]` rows from `adaptation.json` `areas`; a row that is not two non-empty strings
    is skipped."""
    rows = []
    for row in adaptation.get(os.path.join(repo, ".claude"), "areas") or []:
        if isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) and x for x in row):
            rows.append((row[0], row[1]))
    return rows


def assign_area(path, rows):
    """The area of the row whose prefix is longest among those that start `path`; None when no row matches."""
    best = None
    for name, prefix in rows:
        if path.startswith(prefix) and (best is None or len(prefix) > len(best[1])):
            best = (name, prefix)
    return best[0] if best else None


def _existing(repo, pairs):
    """The `(rev, path)` pairs that name a file, from one `git cat-file --batch-check`: a spawn per pair made the
    history read take seconds longer."""
    if not pairs:
        return set()
    asked = "".join("%s:./%s\n" % pair for pair in pairs).encode("utf-8")
    answers = git_run(["cat-file", "--batch-check"], cwd=repo, input=asked).text.splitlines()
    return {pair for pair, answer in zip(pairs, answers) if not answer.endswith(" missing")}


def _midnight(since):
    """A bare `YYYY-MM-DD` as that day's start: git reads a bare date as that day at the current clock time."""
    return since + " 00:00:00" if len(since) == 10 else since


def _log_commits(repo, ref, since, paths=HISTORY_PATHS):
    """Commits on `ref` since a date touching `paths` (a harness root by default), newest first, merges excluded."""
    raw = git(repo, "log", ref, "--no-merges", "--since=" + _midnight(since), "--date=short",
              "--format=%x1e%H%x09%ad%x1f%B%x1d", "--name-only", "--relative", "--", *paths)
    commits = []
    for block in raw.split("\x1e")[1:]:
        meta, _, files = block.partition("\x1d")
        head, _, message = meta.partition("\x1f")
        sha, _, date = head.partition("\t")
        message = message.strip()
        commits.append({"sha": sha, "date": date, "subject": message.split("\n", 1)[0], "message": message,
                        "files": [f.strip() for f in files.splitlines() if f.strip()]})
    return commits


def counted_fixes(repo, ref, since, paths=HISTORY_PATHS):
    """Counted fix commits per path since a date, newest first.
    `paths` narrows the log to the files asked about (a redesign commit changes the path it restarts, so it stays in view).
    Names are relative to `repo`, which may be a checkout root below the git root (the baseline's `template/`).
    Every fix commit counts. A redesign commit carrying `Redesigns: <path>`
    and a `Plan:` trailer whose file exists at that commit restarts the path: only fix commits newer than it count
    (D3). A `Redesigns:` with no valid `Plan:` restarts nothing."""
    commits = _log_commits(repo, ref, since, paths)
    redesigns = []  # (commit index, its sha and Plan: path, the paths it restarts)
    for i, c in enumerate(commits):
        trailers = TRAILER_RE.findall(c["message"])
        paths_named = [v for k, v in trailers if k == "Redesigns"]
        plans = [v for k, v in trailers if k == "Plan"]
        if paths_named and plans:
            redesigns.append((i, (c["sha"], plans[0]), paths_named))
    planned = _existing(repo, [plan for _i, plan, _paths in redesigns])
    restart = {}
    for i, plan, paths_named in redesigns:
        if plan in planned:
            for path in paths_named:
                restart.setdefault(path, i)
    fixes = {}
    for i, c in enumerate(commits):
        if not FIX_RE.match(c["subject"]):
            continue
        entry = {"sha": c["sha"][:9], "date": c["date"], "subject": c["subject"]}
        for path in c["files"]:
            if not runtime_harness_path(path) or (path in restart and i >= restart[path]):
                continue
            fixes.setdefault(path, []).append(entry)
    return fixes


def mechanism_path(path: str) -> bool:
    """Whether a runtime file's fixes repeat a decision: its code, doctrine text, workflow or git hook decides
    something. A data file (settings, a lock, a registry) changes a value, so it joins neither the census's
    most-fixed listing nor the edit notice (`hooks/repeat_fix_notice.py`)."""
    return runtime_harness_path(path) and (path.lower().endswith(MECHANISM_EXT + CODE_EXT)
                                           or "/githooks/" in "/" + path)

def _tracked_harness_files(repo, ref):
    return {p for p in git(repo, "ls-tree", "-rz", "--name-only", ref, "--", *HISTORY_PATHS).split("\0")
            if runtime_harness_path(p)}

def most_fixed(repo, ref):
    """Top `ceil(TOP_SHARE x population)` of tracked mechanism files (`mechanism_path`) with counted fixes; at least
    `MIN_REPEAT_FIXES`, ties at the cut included."""
    return _ranked(counted_fixes(repo, ref, FIX_SINCE), _tracked_harness_files(repo, ref))


def _ranked(fixes, tracked):
    counts = {p: len(v) for p, v in fixes.items() if p in tracked and mechanism_path(p)}
    cut = math.ceil(TOP_SHARE * len(counts))
    eligible = sorted((p for p in counts if counts[p] >= MIN_REPEAT_FIXES), key=lambda p: -counts[p])
    if not eligible or cut == 0:
        return []
    cutoff = counts[eligible[min(cut, len(eligible)) - 1]]
    top = sorted((p for p in eligible if counts[p] >= cutoff), key=lambda p: (-counts[p], p))
    return [{"path": p, "fixes": counts[p]} for p in top]


def fix_history(repo, paths, ref):
    """Counted fix history for runtime harness paths, `listed` when `most_fixed` holds the path; unresolved paths
    never get a count."""
    tracked = _tracked_harness_files(repo, ref)
    fixes = counted_fixes(repo, ref, FIX_SINCE)
    listed = {r["path"] for r in _ranked(fixes, tracked)}
    return {path: {"count": len(fixes.get(path, [])), "listed": path in listed, "fixes": fixes.get(path, [])}
            if path in tracked else {"unresolved": True} for path in paths}


def test_area(path, rows, code_stems):
    """The area of a test file: its bound code file's area (the longest stem when several bind), or the longest
    `rows` prefix starting the test's own path when it binds no code file; None when neither matches."""
    name = os.path.basename(path)
    bound = [(len(stem), code) for stem, paths in code_stems.items() if named_for(name, stem) for code in paths]
    if bound:
        longest = max(size for size, _code in bound)
        return assign_area(sorted(code for size, code in bound if size == longest)[0], rows)
    return assign_area(path, rows)

def size_by_area(repo, rev, rows):
    """{area: {code, tests}} over `rev`'s `CODE_EXT` files under `.claude/` outside scratch; key None holds the files
    no `rows` prefix matches."""
    lines_at_rev = ref_line_counts(repo, rev)
    files = list_items(git(repo, "ls-tree", "-r", "--name-only", rev, "--", ".claude").splitlines(),
                       ".claude", CODE_FILE_RE)
    files = [f for f in files if not f.startswith(".claude/scratch/")]
    code_stems = collections.defaultdict(list)
    for code in files:
        if not code.startswith(".claude/tests/"):
            code_stems[os.path.splitext(os.path.basename(code))[0]].append(code)
    sizes = {name: {"code": 0, "tests": 0} for name, _ in rows}
    sizes[None] = {"code": 0, "tests": 0}
    for path in files:
        tests = path.startswith(".claude/tests/")
        area = test_area(path, rows, code_stems) if tests else assign_area(path, rows)
        sizes[area]["tests" if tests else "code"] += lines_at_rev.get(path, 0)
    return sizes


def build(repo, ref, days, now):
    """The report: `size` (per area, unassigned and totals, each with `change` or None) and `mostFixed`."""
    rows = area_rows(repo)
    cur = size_by_area(repo, ref, rows)
    before = (now - datetime.timedelta(days=days)).isoformat()
    base = git(repo, "rev-list", "-1", "--before=" + before, ref).strip()
    old = size_by_area(repo, base, rows) if base else None

    def total(sizes):
        return {k: sum(v[k] for v in sizes.values()) for k in ("code", "tests")}

    def with_change(now_row, old_row):
        change = None if old_row is None else {k: now_row[k] - old_row[k] for k in ("code", "tests")}
        return dict(now_row, change=change)

    return {"head": git(repo, "rev-parse", "--short", ref).strip(), "base": base[:9],
            "size": {"areas": {name: with_change(v, old and old[name]) for name, v in cur.items() if name is not None},
                     "unassigned": with_change(cur[None], old and old[None]),
                     "totals": with_change(total(cur), old and total(old))},
            "mostFixed": most_fixed(repo, ref)}


def render(report, ref, days):
    size = report["size"]
    against = ("change against %s, %d days back" % (report["base"], days) if report["base"] else
               "no commit older than %d days to compare" % days)
    out = ["size at %s %s, %s" % (ref, report["head"], against),
           "%-24s %8s %8s %8s %8s" % ("area", "code", "change", "tests", "change")]
    for name, row in [*size["areas"].items(), ("unassigned", size["unassigned"]), ("total", size["totals"])]:
        change = row["change"]
        out.append("%-24s %8d %8s %8d %8s" % (name, row["code"], "%+d" % change["code"] if change else "-",
                                              row["tests"], "%+d" % change["tests"] if change else "-"))
    out += ["", "most fixed since %s (fix commits)" % FIX_SINCE]
    out += ["%4d  %s" % (row["fixes"], row["path"]) for row in report["mostFixed"]] or ["none"]
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", default=None, help="default: the harness root the cwd lies in")
    p.add_argument("--ref", default="main")
    p.add_argument("--days", type=int, default=DEFAULT_DAYS,
                   help="size change window; the most-fixed list counts from %s whatever this says" % FIX_SINCE)
    args = p.parse_args(argv)
    repo = args.repo or harness_root()
    if not git(repo, "rev-parse", "--verify", "--quiet", args.ref + "^{commit}").strip():
        p.error("no commit at ref %r in %s" % (args.ref, repo))
    print(render(build(repo, args.ref, args.days, datetime.datetime.now(datetime.timezone.utc)), args.ref, args.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
