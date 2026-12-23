"""Proof for `tools/mechanism_census.py`: size by area with its change, the redesign population (`most_fixed`)
and the counted fix history the plan check reads."""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _git_fixture  # noqa: E402
TOOL = os.path.normpath(os.path.join(HERE, "..", "tools", "mechanism_census.py"))
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
ADAPTATION = ".claude/skills/project_subsystems/adaptation.json"
_MODULE = None


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _repo():
    """An initialized empty repository in a new folder: a copy of the skeleton `_git_fixture` holds, no spawn."""
    d = tempfile.mkdtemp(prefix="census_case_")
    _git_fixture.init_repo(d)
    return d


def _write_tree(repo, files):
    for rel, text in files.items():
        path = os.path.join(repo, rel)
        if text is None:
            if os.path.exists(path):
                os.remove(path)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)


def _steps(repo, *steps):
    """Commit each `(files, subject[, when])` step: undated steps commit in process through `_git_fixture.commit_all`
    (no spawn); dated steps take the fast-import path `history` owns."""
    if any(len(step) > 2 and step[2] is not None for step in steps):
        return _git_fixture.history(repo, *steps)
    ids = []
    for step in steps:
        _write_tree(repo, step[0])
        ids.append(_git_fixture.commit_all(repo, step[1]))
    return ids


def _commit(repo, files, subject, when=None):
    return _steps(repo, (files, subject, when))[0]


def _module():
    global _MODULE
    if _MODULE is None:
        spec = importlib.util.spec_from_file_location("mechanism_census", TOOL)
        _MODULE = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_MODULE)
    return _MODULE


def _at(*ymd):
    return datetime.datetime(*ymd, 10, tzinfo=datetime.timezone.utc)


def _build(repo, days=30):
    return _module().build(repo, "HEAD", days, NOW)


def _fixed_history(repo, targets):
    """Each path gets as many fix commits as its target: one base commit, then round i touches every path whose target
    is at least i."""
    _steps(repo, ({p: "base\n" for p in targets}, "chore: base"),
           *[({p: "round %d\n" % i for p, t in targets.items() if t >= i}, "fix(hooks): round %d" % i)
             for i in range(1, max(targets.values()) + 1)])


def _most_fixed(repo):
    return {r["path"]: r["fixes"] for r in _module().most_fixed(repo, "HEAD")}


def _fix_hist(repo, paths):
    return _module().fix_history(repo, paths, "HEAD")


def case_top_five_percent_of_fixed_code_files():
    targets = {".claude/hooks/f%02d.py" % i: 3 for i in range(40)}
    targets[".claude/hooks/f00.py"] = 10
    targets[".claude/hooks/f01.py"] = 9
    repo = _repo()
    _fixed_history(repo, targets)
    got = _most_fixed(repo)
    assert got == {".claude/hooks/f00.py": 10, ".claude/hooks/f01.py": 9}, got
    tied = dict(targets)
    tied[".claude/hooks/f02.py"] = 9
    repo = _repo()
    _fixed_history(repo, tied)
    got = _most_fixed(repo)
    assert set(got) == {".claude/hooks/f00.py", ".claude/hooks/f01.py", ".claude/hooks/f02.py"}, got


def case_runtime_files_share_the_redesign_population_but_records_do_not():
    runtime = (".claude/CLAUDE.core.md", ".claude/commands/codify.md", ".claude/skills/example/SKILL.md",
               ".claude/rules/example.md", ".claude/reference/example.md", ".claude/agents/example.md",
               ".claude/tools/example.py", "template/.claude/guards/common.md", ".claude/githooks/pre-commit",
               ".claude/auto-memory/MEMORY.md", ".claude/auto-memory/archive/feedback_active.md",
               ".claude/harness-goal.md", ".claude/generated/abstraction_families.md",
               ".github/workflows/main_check.yml", "publish.sh")
    # Authored data: its fixes change a value, so no decision of a mechanism repeats (`repeat_fix_notice` is silent too).
    data = (".claude/settings.project.json", ".claude/tools/config.json", ".claude/baseline.lock.json",
            ".claude/census_like.json", "baseline.manifest.json", "tools/layer_entries.json")
    excluded = (".claude/tests/test_example.py", ".claude/scratch/bench.py", ".claude/records/history.md",
                ".claude/plans/old.md", ".claude/commands/log.jsonl", ".claude/autolearn_outcomes.jsonl", "src/game.py")
    repo = _repo()
    _fixed_history(repo, {p: 2 for p in runtime + data + excluded})
    assert _most_fixed(repo) == dict.fromkeys(runtime, 2), _most_fixed(repo)
    removed = runtime[0]
    _commit(repo, {removed: None}, "chore: retire an old file")
    assert _most_fixed(repo) == dict.fromkeys(runtime[1:], 2), _most_fixed(repo)


def case_a_workflow_added_after_the_old_list_is_counted_as_runtime():
    """The runtime set derives from the tracked `.github/workflows/*.yml`, not a hand list: a workflow added
    after the list was written (main_check_full) gets its fixes counted like any other runtime path."""
    path = ".github/workflows/main_check_full.yml"
    repo = _repo()
    _fixed_history(repo, {path: 2})
    got = _fix_hist(repo, [path])[path]
    assert got["count"] == 2, got


def case_single_fix_files_are_never_listed():
    repo = _repo()
    _fixed_history(repo, {".claude/hooks/f%02d.py" % i: 1 for i in range(40)})
    assert _most_fixed(repo) == {}, _most_fixed(repo)


def _redesign_repo(body):
    """One file with three fixes, then a commit with commit-message `body` that carries the redesign."""
    x = ".claude/hooks/x.py"
    repo = _repo()
    _steps(repo, ({x: "base\n"}, "chore: base"),
           *[({x: "fix %d\n" % i}, "fix(hooks): round %d" % i) for i in range(3)],
           ({x: "redesigned\n", ".claude/plans/x-plan.md": "plan\n"}, "refactor(hooks): x\n\n" + body))
    return repo, x


def case_redesign_commit_restarts_the_count():
    repo, x = _redesign_repo("Redesigns: .claude/hooks/x.py\nPlan: .claude/plans/x-plan.md")
    assert _fix_hist(repo, [x])[x]["count"] == 0, _fix_hist(repo, [x])[x]
    assert x not in _most_fixed(repo), _most_fixed(repo)


def case_redesigns_without_plan_trailer_restarts_nothing():
    repo, x = _redesign_repo("Redesigns: .claude/hooks/x.py")
    assert _fix_hist(repo, [x])[x]["count"] == 3, _fix_hist(repo, [x])[x]


def case_plan_trailer_naming_a_missing_file_restarts_nothing():
    repo, x = _redesign_repo("Redesigns: .claude/hooks/x.py\nPlan: .claude/plans/absent.md")
    assert _fix_hist(repo, [x])[x]["count"] == 3, _fix_hist(repo, [x])[x]


def case_review_audit_fold_fixes_count():
    x = ".claude/hooks/x.py"
    repo = _repo()
    _steps(repo, ({x: "1\n"}, "base"), ({x: "2\n"}, "fix(hooks): real"),
           *[({x: "%d\n" % (i + 3)}, subj)
             for i, subj in enumerate(("fix(review): a", "fix(audit): b", "fix(fold): c", "fix(review-fold): d"))])
    assert _fix_hist(repo, [x])[x]["count"] == 5, _fix_hist(repo, [x])[x]


def case_a_test_file_and_a_glob_get_no_count():
    x, t = ".claude/hooks/x.py", ".claude/tests/t.py"
    repo = _repo()
    _steps(repo, ({x: "0\n", t: "0\n"}, "chore: base"), ({x: "1\n", t: "1\n"}, "fix(hooks): one"),
           ({x: "2\n", t: "2\n"}, "fix(hooks): two"))
    both = _fix_hist(repo, [x, t, ".claude/hooks/*.py"])
    assert both[x]["count"] == 2 and both[t].get("count", 0) == 0 and both[".claude/hooks/*.py"].get("count", 0) == 0, both
    only_proof = _fix_hist(repo, [t])
    assert only_proof[t].get("count", 0) == 0 and not only_proof[t].get("fixes"), only_proof


def case_unresolved_path_returns_unresolved_flag():
    repo = _repo()
    _commit(repo, {".claude/hooks/x.py": "1\n"}, "base")
    hist = _fix_hist(repo, [".claude/hooks/missing.py"])
    assert hist[".claude/hooks/missing.py"] == {"unresolved": True}, hist


def case_fixes_before_the_since_date_are_not_counted():
    x = ".claude/hooks/x.py"
    repo = _repo()
    _steps(repo, ({x: "0\n"}, "chore: base", _at(2026, 8, 1)),
           ({x: "1\n"}, "fix(hooks): old", _at(2026, 8, 2)),
           ({x: "2\n"}, "fix(hooks): new", _at(2026, 9, 22)))
    assert _fix_hist(repo, [x])[x]["count"] == 1, _fix_hist(repo, [x])[x]


def case_listed_is_read_from_the_live_most_fixed_list():
    targets = {".claude/hooks/f%02d.py" % i: 2 for i in range(40)}
    targets[".claude/hooks/f00.py"] = 10
    targets[".claude/hooks/f01.py"] = 9
    repo = _repo()
    _fixed_history(repo, targets)
    got = _fix_hist(repo, [".claude/hooks/f00.py", ".claude/hooks/f02.py"])
    assert got[".claude/hooks/f00.py"]["listed"] is True, got
    assert got[".claude/hooks/f02.py"]["listed"] is False, got


def case_size_change_is_against_the_commit_days_ago():
    """`change` compares the ref with the newest commit older than `days`; a ref with no such commit has none."""
    rows = [["Tools", ".claude/tools/"]]
    old, new = NOW - datetime.timedelta(days=60), NOW - datetime.timedelta(days=1)
    repo = _repo()
    _steps(repo, ({ADAPTATION: json.dumps({"areas": rows}), ".claude/tools/a.py": "1\n2\n3\n"}, "base", old),
           ({".claude/tools/a.py": "1\n", ".claude/tools/b.py": "1\n2\n3\n4\n",
             ".claude/tests/test_a.py": "1\n2\n"}, "change", new))
    size = _build(repo)["size"]
    assert size["areas"]["Tools"] == {"code": 5, "tests": 2, "change": {"code": 2, "tests": 2}}, size
    assert size["totals"] == {"code": 5, "tests": 2, "change": {"code": 2, "tests": 2}}, size
    assert _build(repo, days=90)["size"]["areas"]["Tools"]["change"] is None, _build(repo, days=90)["size"]


def case_line_totals_read_the_ref_never_the_working_tree():
    repo = _repo()
    _commit(repo, {".claude/tools/a.py": "1\n2\n"}, "base")
    _write_tree(repo, {".claude/tools/a.py": "1\n2\n3\n4\n", ".claude/tools/new.py": "1\n"})
    got = _build(repo)["size"]["totals"]
    assert (got["code"], got["tests"]) == (2, 0), got


def case_absent_areas_key_puts_every_file_in_unassigned():
    repo = _repo()
    _commit(repo, {".claude/tools/a.py": "1\n", ".claude/tests/test_a.py": "1\n2\n"}, "base")
    size = _build(repo)["size"]
    assert size["areas"] == {}, size
    assert (size["unassigned"]["code"], size["unassigned"]["tests"]) == (1, 2), size


def case_longest_prefix_wins():
    rows = [["Tools", ".claude/tools/"], ["Core", ".claude/tools/core"]]
    repo = _repo()
    _commit(repo, {ADAPTATION: json.dumps({"areas": rows}), ".claude/tools/core_a.py": "1\n2\n",
                   ".claude/tools/b.py": "1\n"}, "base")
    got = {name: a["code"] for name, a in _build(repo)["size"]["areas"].items()}
    assert got == {"Tools": 1, "Core": 2}, got


def _named_for():
    """The runner's binding rule, imported from its one home (`_proof_runner.catalog`)."""
    root = os.path.normpath(os.path.join(HERE, ".."))
    for sub in ("scripts", "tools", "hooks"):
        path = os.path.join(root, sub)
        if path not in sys.path:
            sys.path.insert(0, path)
    from _proof_runner.catalog import named_for
    return named_for


def case_test_area_derives_from_its_bound_code_file_and_the_longest_stem_wins():
    """A test's area is its bound code file's area, even where a test-prefix row also matches it; two bound code files
    take the longest stem; a test binding no code file keeps the area its own path matches."""
    named_for = _named_for()
    rows = [["Tools", ".claude/tools/"], ["Core", ".claude/tools/widget_core"],
            ["Specs", ".claude/tests/test_"], ["Other", ".claude/tests/"]]
    files = {
        ".claude/tools/widget.py": "1\n",
        ".claude/tools/widget_core.py": "1\n2\n",
        ".claude/tools/plain.py": "1\n2\n3\n",
        ".claude/tests/test_widget.py": "1\n2\n3\n4\n",
        ".claude/tests/test_widget_core.py": "1\n2\n3\n4\n5\n",
        ".claude/tests/test_orphan.py": "1\n2\n",
    }
    repo = _repo()
    _commit(repo, dict(files, **{ADAPTATION: json.dumps({"areas": rows})}), "base")

    def prefix_area(path):
        best = None
        for name, prefix in rows:
            if path.startswith(prefix) and (best is None or len(prefix) > len(best[1])):
                best = (name, prefix)
        return best[0] if best else None

    code = [p for p in files if p.startswith(".claude/tools/")]
    expected = {name: 0 for name, _prefix in rows}
    for path, body in files.items():
        if not path.startswith(".claude/tests/"):
            continue
        name = os.path.basename(path)
        bound = sorted((c for c in code if named_for(name, os.path.splitext(os.path.basename(c))[0])),
                       key=lambda c: -len(os.path.splitext(os.path.basename(c))[0]))
        area = prefix_area(bound[0]) if bound else prefix_area(path)
        expected[area] += body.count("\n")
    got = {name: a["tests"] for name, a in _build(repo)["size"]["areas"].items()}
    assert got == expected, "areas %s, expected %s" % (got, expected)
    assert got == {"Tools": 4, "Core": 5, "Specs": 2, "Other": 0}, got


def case_the_cli_runs_from_its_command_line():
    repo = _repo()
    _fixed_history(repo, {".claude/hooks/x.py": 2})
    res = subprocess.run([sys.executable, TOOL, "--repo", repo, "--ref", "HEAD"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert ".claude/hooks/x.py" in res.stdout, res.stdout


CASES = [case_top_five_percent_of_fixed_code_files,
         case_runtime_files_share_the_redesign_population_but_records_do_not,
         case_a_workflow_added_after_the_old_list_is_counted_as_runtime,
         case_single_fix_files_are_never_listed,
         case_redesign_commit_restarts_the_count,
         case_redesigns_without_plan_trailer_restarts_nothing,
         case_plan_trailer_naming_a_missing_file_restarts_nothing,
         case_review_audit_fold_fixes_count,
         case_a_test_file_and_a_glob_get_no_count,
         case_unresolved_path_returns_unresolved_flag,
         case_fixes_before_the_since_date_are_not_counted,
         case_listed_is_read_from_the_live_most_fixed_list,
         case_size_change_is_against_the_commit_days_ago,
         case_line_totals_read_the_ref_never_the_working_tree,
         case_absent_areas_key_puts_every_file_in_unassigned,
         case_longest_prefix_wins,
         case_test_area_derives_from_its_bound_code_file_and_the_longest_stem_wins,
         case_the_cli_runs_from_its_command_line]


def main():
    """Every case in its own process through the case pool (each builds its own repository and reads only it), so the
    runner's `HARNESS_CASE_JOBS` set how many run at once."""
    from _case_pool import run_cases
    _git_fixture.warm()  # one layout for every case process to copy
    return run_cases(CASES)


if __name__ == "__main__":
    sys.exit(main())
