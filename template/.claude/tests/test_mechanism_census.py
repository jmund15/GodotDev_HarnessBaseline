"""Re-runnable proof for `.claude/tools/mechanism_census.py` (its own docstring owns the census contract).

Each case copies the skeleton repository `_git_fixture` built once, plants its commits in process (dated histories
take one fast-import), runs the tool's `main` in process, and reads the JSON it writes; one case spawns the CLI. No
case reads the machine's real logs.

    python3 .claude/tests/test_mechanism_census.py
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _git_fixture  # noqa: E402
TOOL = os.path.normpath(os.path.join(HERE, "..", "tools", "mechanism_census.py"))
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _git(repo, *args, date=None):
    env = dict(os.environ)
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                          "-C", repo] + list(args), capture_output=True, text=True, env=env)
    if out.returncode != 0:
        raise AssertionError("git %s: %s" % (" ".join(args), out.stderr.strip()))
    return out.stdout.strip()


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


def _checkout_logs(root, runs, flaky=()):
    """A checkout's own log folder: `.claude/logs/harness_runs.json` and `harness_flaky.jsonl`."""
    logs = os.path.join(root, ".claude", "logs")
    os.makedirs(logs, exist_ok=True)
    with open(os.path.join(logs, "harness_runs.json"), "w", encoding="utf-8") as fh:
        json.dump({"runs": list(runs)}, fh)
    with open(os.path.join(logs, "harness_flaky.jsonl"), "w", encoding="utf-8") as fh:
        for row in flaky:
            fh.write(json.dumps(row) + "\n")
    return root


def _run(ts, mode, head, proofs):
    return {"ts": ts, "mode": mode, "head": head, "session": "s1", "proofs": [
        {"proof": name, "status": status, "run_s": 10.0, "wait_s": 0.0, "reused": False} for name, status in proofs]}


_MODULE = None


def _module():
    global _MODULE
    if _MODULE is None:
        spec = importlib.util.spec_from_file_location("mechanism_census", TOOL)
        _MODULE = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_MODULE)
    return _MODULE


def _main(*argv):
    """The tool's `main` in process, shaped like a finished child: `returncode`, `stdout`, `stderr`. A decision case
    runs here; only `case_the_cli_runs_from_its_command_line` spawns the tool."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = _module().main(list(argv))
        except SystemExit as exc:
            rc = exc.code or 0
    return types.SimpleNamespace(returncode=rc, stdout=out.getvalue(), stderr=err.getvalue())


def _tool(repo, *args):
    empty = os.path.join(repo, "no-transcripts")
    os.makedirs(empty, exist_ok=True)
    return _main("--repo", repo, "--ref", "HEAD", "--days", "30", "--transcripts", empty, *args)


def _census(repo, *args):
    out = os.path.join(repo, "census.json")
    res = _tool(repo, "--out", out, *args)
    if res.returncode != 0:
        raise AssertionError("tool exit %d: %s" % (res.returncode, (res.stderr or res.stdout).strip()[-400:]))
    with open(out, encoding="utf-8") as fh:
        return json.load(fh), res


def _census_inproc(repo, *args):
    return _census(repo, *args)[0]


def _proof(census, name):
    for row in census["proofs"]:
        if row["name"] == name:
            return row
    raise AssertionError("no proof row for %s" % name)


def _hook(census, name):
    for row in census["hooks"]:
        if row["name"] == name:
            return row
    raise AssertionError("no hook row for %s" % name)


def case_a_proof_copy_inside_a_fixture_tree_is_no_proof_row():
    """The runner collects proofs directly under `.claude/tests/` only; a copy under a fixture tree is data."""
    repo = _repo()
    _commit(repo, {".claude/tests/test_live.py": "x",
                   ".claude/tests/fixtures/tree/.claude/tests/test_live.py": "copy",
                   ".claude/tests/fixtures/tree/.claude/tests/test_copy_only.py": "copy"}, "base")
    census, _ = _census(repo, "--transcripts", os.path.join(repo, "none"))
    paths = sorted(row["path"] for row in census["proofs"])
    assert paths == [".claude/tests/test_live.py"], paths


def case_clearing_kinds_land_in_their_buckets():
    repo = _repo()
    base, c_test, c_code, c_both = _steps(
        repo,
        ({".claude/tests/test_a.py": "a1", ".claude/tests/test_b.py": "b1", ".claude/tests/test_c.py": "c1",
          ".claude/tests/test_d.py": "d1", ".claude/tests/test_e.py": "e1", ".claude/hooks/h.py": "h1"}, "base"),
        ({".claude/tests/test_a.py": "a2"}, "fix(tests): a proof edit"),
        ({".claude/hooks/h.py": "h2"}, "fix(hooks): a code edit"),
        ({".claude/tests/test_c.py": "c2", ".claude/hooks/h.py": "h3"}, "fix(hooks): both edits"))
    runs = [
        _run(1.0, "close", base, [("test_a.py", "fail"), ("test_b.py", "fail"), ("test_c.py", "fail"),
                                  ("test_d.py", "fail"), ("test_e.py", "fail")]),
        _run(2.0, "close", c_test, [("test_a.py", "pass")]),
        _run(3.0, "close", c_code, [("test_b.py", "pass")]),
        _run(4.0, "close", c_both, [("test_c.py", "pass")]),
        _run(5.0, "close", base, [("test_d.py", "pass")]),
    ]
    logs = _checkout_logs(repo, runs)
    census, _ = _census(repo, "--checkout", logs, "--transcripts", os.path.join(repo, "none"))
    want = {"test_a.py": "proof-only", "test_b.py": "other-only", "test_c.py": "both"}
    for name, kind in want.items():
        got = _proof(census, name)["clearing"]
        assert got.get(kind) == 1, "%s clearing %s: %s" % (name, kind, got)
    assert _proof(census, "test_d.py")["clearing"].get("same-head") == 1, "same-head bucket"
    assert _proof(census, "test_e.py")["clearing"].get("unpaired") == 1, "unpaired bucket"


def case_proof_red_and_flaky_in_two_checkouts_count_both():
    repo = _repo()
    head = _commit(repo, {".claude/tests/test_x.py": "x"}, "base")
    now_ts = NOW.timestamp()
    main_logs = _checkout_logs(repo, [_run(now_ts, "close", head, [("test_x.py", "fail")])])
    other = _checkout_logs(_repo(), [], flaky=[{"ts": now_ts, "proof": "test_x.py", "first": "FAIL", "failures": [],
                                                "retry_seconds": 3.0}])
    census, _ = _census(repo, "--checkout", main_logs, "--checkout", other)
    row = _proof(census, "test_x.py")
    assert row["fails"] == 1, "red in one checkout: %s" % row
    assert row["closeReds"] == 1, "close red: %s" % row
    assert row["flaky"] == 1, "flaky in the other checkout: %s" % row


def case_every_fix_commit_counts_whatever_its_scope_text():
    repo = _repo()
    _steps(repo, *[({".claude/hooks/h.py": str(n)}, subject) for n, subject in enumerate((
        "base", "fix(hooks): a real fix", "fix(review): a review artifact", "fix(audit): an audit artifact",
        "fix(review-fold): a fold artifact", "fix(fold): a fold artifact"), 1)])
    census, _ = _census(repo, "--checkout", _checkout_logs(repo, []))
    assert _hook(census, "h.py")["fixCommits"] == 5, "fix count: %s" % _hook(census, "h.py")["fixCommits"]


def case_cleared_row_lists_files_and_names_no_cause():
    repo = _repo()
    c1, c2 = _steps(repo, ({".claude/tests/test_a.py": "a1", "other.py": "p1"}, "base"),
                    ({".claude/tests/test_a.py": "a2", "other.py": "p2"}, "a fix and an unrelated peer edit"))
    state = os.path.join(repo, "main_check.json")
    row = {"name": "test_a.py", "kind": "proof", "platform": "windows", "commit": c1, "session": None,
           "firstSeen": _iso(NOW), "clearedAt": _iso(NOW), "clearedBy": c2}
    with open(state, "w", encoding="utf-8") as fh:
        json.dump({"checkedTo": c2, "rows": [row]}, fh)
    census, _ = _census(repo, "--checkout", _checkout_logs(repo, []), "--main-check", state)
    cleared = census["mainCheck"]["cleared"]
    assert len(cleared) == 1, "cleared rows: %s" % cleared
    files = cleared[0]["files"]
    assert ".claude/tests/test_a.py" in files and "other.py" in files, "files: %s" % files
    assert not any(k in cleared[0] for k in ("cause", "verdict")), "cause key: %s" % sorted(cleared[0])


def case_doc_refs_count_files_under_a_line_number_git_config():
    """`docRefs` counts the files naming a tool, never the hit lines: a user's `grep.lineNumber`/`grep.column`
    config must not turn a hit into its own path, and the tool's own file is excluded either way."""
    repo = _repo()
    _commit(repo, {".claude/tools/probe_tool.py": "probe_tool.py\n",
                   "CLAUDE.md": "run probe_tool.py to read a panel\n",
                   ".claude/reference/guide.md": "- probe_tool.py prints the panel\n"}, "base")
    _git(repo, "config", "grep.lineNumber", "true")
    _git(repo, "config", "grep.column", "true")
    rows = {row["name"]: row for row in _census_inproc(repo)["tools"]}
    assert rows["probe_tool.py"]["docRefs"] == 2, rows["probe_tool.py"]


def case_output_carries_no_verdict_column():
    repo = _repo()
    _commit(repo, {".claude/tests/test_a.py": "a1"}, "base")
    logs = _checkout_logs(repo, [_run(NOW.timestamp(), "close", "x", [("test_a.py", "pass")])])
    census, res = _census(repo, "--checkout", logs)
    table = _tool(repo, "--checkout", logs, "--table", "proofs", "--sort", "runs")
    assert table.returncode == 0, table.stderr
    header = table.stdout.splitlines()[0].lower()
    for word in ("verdict", "keep", "cut", "ruling"):
        assert word not in header.split(), "header has %r: %s" % (word, header)
    for row in census["proofs"]:
        assert "verdict" not in row, "json row has a verdict key"


def case_items_changed_since_a_ruling_are_listed_and_unchanged_are_not():
    repo = _repo()
    old = NOW - datetime.timedelta(days=10)
    _git_fixture.history(repo, ({".claude/hooks/k.py": "k1"}, "fix(hooks): an old fix", old),
             ({".claude/hooks/h.py": "h1"}, "fix(hooks): an earlier fix", old),
             ({".claude/hooks/h.py": "h2"}, "fix(hooks): a fix after the ruling"))
    rulings = os.path.join(repo, "census_reviews.jsonl")
    day = (NOW - datetime.timedelta(days=2)).date().isoformat()
    with open(rulings, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"date": day, "item": ".claude/hooks/h.py", "kind": "hook", "proposal": "keep",
                             "status": "standing"}) + "\n")
        fh.write(json.dumps({"date": day, "item": ".claude/hooks/k.py", "kind": "hook", "proposal": "keep",
                             "status": "standing"}) + "\n")
    census, _ = _census(repo, "--checkout", _checkout_logs(repo, []), "--rulings", rulings)
    changed = [row["item"] for row in census["changedSinceRuling"]]
    assert ".claude/hooks/h.py" in changed, "changed item missing: %s" % changed
    assert ".claude/hooks/k.py" not in changed, "unchanged item listed: %s" % changed


def case_changed_since_ruling_reads_history_in_one_git_log_and_follows_renames():
    # One `git log --follow` per ruled item timed out on the live census (30 s, one item), and one timeout ended the
    # whole run; the commits since every ruling come from one log over the oldest ruling date, renames followed in it.
    repo = _repo()
    old = NOW - datetime.timedelta(days=10)
    _git_fixture.history(repo, ({".claude/hooks/a.py": "same body\n" * 20, ".claude/hooks/q.py": "q1"}, "base", old),
                         ({".claude/hooks/a.py": None, ".claude/hooks/b.py": "same body\n" * 20},
                          "refactor(hooks): rename a to b"),
                         ({".claude/hooks/b.py": "same body\n" * 20 + "fix\n"}, "fix(hooks): b after the ruling"))
    day = (NOW - datetime.timedelta(days=2)).date().isoformat()
    rulings = os.path.join(repo, "census_reviews.jsonl")
    with open(rulings, "w", encoding="utf-8") as fh:
        for item in (".claude/hooks/b.py", ".claude/hooks/q.py", ".claude/hooks/r.py"):
            fh.write(json.dumps({"date": day, "item": item, "proposal": "keep", "status": "standing"}) + "\n")
    mod = _module()
    real, logs = mod.git, []

    def counting(r, *args):
        if args and args[0] == "log":
            logs.append(args)
        return real(r, *args)
    mod.git = counting
    try:
        out = mod.changed_since_rulings(repo, types.SimpleNamespace(rulings=rulings), NOW, [], {}, {})
    finally:
        mod.git = real
    assert len(logs) == 1, "git log calls: %d (%s)" % (len(logs), logs)
    rows = {row["item"]: row for row in out}
    assert set(rows) == {".claude/hooks/b.py"}, "changed: %s" % sorted(rows)
    subjects = [c.split(" ", 1)[1] for c in rows[".claude/hooks/b.py"]["commits"]]
    assert subjects == ["fix(hooks): b after the ruling"], subjects


def case_a_ruling_follows_its_item_to_its_current_name_and_a_deleted_item_lists_nowhere():
    # A file renamed after its ruling kept listing under the old name, where no file is left to rule, and its fixes under
    # the new name were never counted; a deleted item listed on every census though nothing is left to rule.
    repo = _repo()
    body = "same body\n" * 20

    def at(days):
        return NOW - datetime.timedelta(days=days)
    _git_fixture.history(repo, ({".claude/hooks/a.py": body, ".claude/hooks/c.py": body.upper(),
                                 ".claude/hooks/d.py": "d1"}, "base", at(10)),
                         ({".claude/hooks/a.py": None, ".claude/hooks/b.py": body}, "refactor(hooks): rename a to b",
                          at(5)),
                         ({".claude/hooks/c.py": None, ".claude/hooks/e.py": body.upper()},
                          "refactor(hooks): rename c to e", at(5)),
                         ({".claude/hooks/d.py": "d2"}, "fix(hooks): d before its deletion", at(5)),
                         ({".claude/hooks/b.py": body + "fix\n"}, "fix(hooks): b after a's ruling", at(4)),
                         ({".claude/hooks/e.py": body.upper() + "1\n"}, "fix(hooks): e before its own ruling", at(4)),
                         ({".claude/hooks/d.py": None}, "chore(hooks): drop d", at(4)),
                         ({".claude/hooks/e.py": body.upper() + "2\n"}, "fix(hooks): e after its own ruling", at(1)))
    rulings = os.path.join(repo, "census_reviews.jsonl")
    with open(rulings, "w", encoding="utf-8") as fh:
        for item, days in ((".claude/hooks/a.py", 6), (".claude/hooks/c.py", 6), (".claude/hooks/d.py", 6),
                           (".claude/hooks/e.py", 3)):
            fh.write(json.dumps({"date": at(days).date().isoformat(), "item": item, "proposal": "keep",
                                 "status": "standing"}) + "\n")
    out = _module().changed_since_rulings(repo, types.SimpleNamespace(rulings=rulings), NOW, [], {}, {})
    rows = {row["item"]: [c.split(" ", 1)[1] for c in row["commits"]] for row in out}
    assert rows == {".claude/hooks/b.py": ["fix(hooks): b after a's ruling"],
                    ".claude/hooks/e.py": ["fix(hooks): e after its own ruling"]}, rows


def case_only_a_fix_commit_relists_a_ruled_item():
    # A bulk commit (a baseline pull, a cutover, a refactor) touches every item it carries; listing an item for it
    # re-listed nearly the whole harness after one pull, so only a fix commit, a red, a flaky row or a deny counts.
    repo = _repo()
    old = NOW - datetime.timedelta(days=10)
    _git_fixture.history(repo, ({".claude/tools/t.py": "1", ".claude/tools/u.py": "1"}, "chore: base", old),
                         ({".claude/tools/t.py": "2", ".claude/tools/u.py": "2"}, "chore(harness): pull baseline updates"),
                         ({".claude/tools/u.py": "3"}, "refactor(tools): u reads one file"),
                         ({".claude/tools/t.py": "3"}, "fix: t keeps its row"))
    day = (NOW - datetime.timedelta(days=2)).date().isoformat()
    rulings = os.path.join(repo, "census_reviews.jsonl")
    with open(rulings, "w", encoding="utf-8") as fh:
        for item in (".claude/tools/t.py", ".claude/tools/u.py"):
            fh.write(json.dumps({"date": day, "item": item, "proposal": "keep", "status": "standing"}) + "\n")
    out = _module().changed_since_rulings(repo, types.SimpleNamespace(rulings=rulings), NOW, [], {}, {})
    rows = {row["item"]: [c.split(" ", 1)[1] for c in row["commits"]] for row in out}
    assert rows == {".claude/tools/t.py": ["fix: t keeps its row"]}, rows


def case_a_red_or_deny_after_the_ruling_lists_an_item_and_one_before_does_not():
    repo = _repo()
    old = NOW - datetime.timedelta(days=10)
    _commit(repo, {".claude/tests/test_new.py": "n", ".claude/tests/test_old.py": "o",
                   ".claude/hooks/denynew.py": "dn", ".claude/hooks/denyold.py": "do"}, "base", when=old)
    proofs = _checkout_logs(repo, [_run((NOW - datetime.timedelta(days=5)).timestamp(), "close", "h1",
                                        [("test_old.py", "fail")]),
                                    _run(NOW.timestamp(), "close", "h1", [("test_new.py", "fail")])])
    tdir = os.path.join(repo, "transcripts")
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, "sess1.jsonl"), "w", encoding="utf-8") as fh:
        for when, hook in ((NOW - datetime.timedelta(days=5), "denyold.py"), (NOW, "denynew.py")):
            fh.write(json.dumps({"timestamp": _iso(when), "message": {"content": [
                {"type": "tool_result", "content": "PreToolUse:hooks/%s DENIED command blocked" % hook}]}}) + "\n")
    day = (NOW - datetime.timedelta(days=2)).date().isoformat()
    rulings = os.path.join(repo, "census_reviews.jsonl")
    with open(rulings, "w", encoding="utf-8") as fh:
        for item in (".claude/tests/test_new.py", ".claude/tests/test_old.py", ".claude/hooks/denynew.py",
                     ".claude/hooks/denyold.py"):
            fh.write(json.dumps({"date": day, "item": item, "proposal": "keep", "status": "standing"}) + "\n")
    census, _ = _census(repo, "--checkout", proofs, "--transcripts", tdir, "--rulings", rulings)
    changed = {row["item"]: row for row in census["changedSinceRuling"]}
    assert set(changed) == {".claude/tests/test_new.py", ".claude/hooks/denynew.py"}, "changed: %s" % sorted(changed)
    assert changed[".claude/tests/test_new.py"]["reds"] == 1, "red count: %s" % changed[".claude/tests/test_new.py"]
    assert changed[".claude/hooks/denynew.py"]["denies"] == 1, "deny count: %s" % changed[".claude/hooks/denynew.py"]


def case_census_older_than_32_days_gives_the_stale_form():
    tmp = tempfile.mkdtemp(prefix="census_line_")
    state = os.path.join(tmp, "main_check.json")
    with open(state, "w", encoding="utf-8") as fh:
        json.dump({"checkedTo": "a", "run": {"end": None, "wall": {"close": 60, "gate": None, "finalize": None}}}, fh)
    def line_for(generated):
        path = os.path.join(tmp, "census_%s.json" % generated[:10])
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"generatedAt": generated, "changedSinceRuling": [{"item": "x"}]}, fh)
        res = _main("--line", path, "--main-check", state, "--now", _iso(NOW), "--repo", tmp)
        assert res.returncode == 0, res.stderr
        return res.stdout.strip()
    old_day = (NOW - datetime.timedelta(days=33)).date().isoformat()
    fresh_day = (NOW - datetime.timedelta(days=2)).date().isoformat()
    stale = line_for(old_day + "T00:00:00+00:00")
    assert stale.startswith("census stale (%s)" % old_day), "stale line: %r" % stale
    fresh = line_for(fresh_day + "T00:00:00+00:00")
    assert "stale" not in fresh and "1 item" in fresh, "fresh line: %r" % fresh


def case_census_line_names_the_last_finished_main_check_wall():
    tmp = tempfile.mkdtemp(prefix="census_wall_")
    census = os.path.join(tmp, "census.json")
    with open(census, "w", encoding="utf-8") as fh:
        json.dump({"generatedAt": _iso(NOW - datetime.timedelta(days=1)),
                   "changedSinceRuling": [{"item": "x"}]}, fh)
    state = os.path.join(tmp, "main_check.json")
    finished = {"checkedTo": "a", "run": {"id": "r", "end": _iso(NOW),
                                          "wall": {"close": 600, "gate": 210, "finalize": 0}}}
    with open(state, "w", encoding="utf-8") as fh:
        json.dump(finished, fh)
    res = _main("--line", census, "--main-check", state, "--now", _iso(NOW), "--repo", tmp)
    assert res.returncode == 0, res.stderr
    line = res.stdout.strip()
    assert "1 item" in line and "main check wall 13.5 min" in line, "wall line: %r" % line
    with open(state, "w", encoding="utf-8") as fh:
        json.dump({"checkedTo": "a", "run": {"id": "r", "end": None, "wall": {"close": 600, "gate": None,
                                                                              "finalize": None}}}, fh)
    res = _main("--line", census, "--main-check", state, "--now", _iso(NOW), "--repo", tmp)
    assert "main check: no record" in res.stdout and "13.5" not in res.stdout, "unfinished wall: %r" % res.stdout
    repo = _repo()
    sha = _commit(repo, {"mechanism_census.json": json.dumps({"generatedAt": _iso(NOW - datetime.timedelta(days=1)),
                                                               "changedSinceRuling": [{"item": "x"}]}),
                         "main_check.json": json.dumps(finished)}, "state")
    _git(repo, "update-ref", "refs/remotes/origin/main-check-state", sha)
    res = _tool(repo, "--line", "--now", _iso(NOW))
    assert res.returncode == 0, res.stderr
    assert "1 item" in res.stdout and "main check wall 13.5 min" in res.stdout, "ref line: %r" % (res.stdout, res.stderr)


WALL_SUITES = ("main check", "harness proofs", "publish", "C# gate")
WALL_SIZE = {"totals": {"code": 1234, "tests": 567, "codeFiles": 3, "testsFiles": 2},
             "areas": {"Alpha": {"code": 1000, "tests": 500, "change": {"code": 5, "tests": 0}}},
             "unassigned": {"code": 234, "tests": 67, "change": {"code": 0, "tests": 0}}}


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh)


def _wall_row(when, mode, wall_s):
    """A `harness_runs.json` row with the keys the real log holds (`ts`, `mode`, `wall_s`, `proofs`)."""
    return {"ts": when.timestamp(), "session": "s1", "mode": mode, "head": "h", "wall_s": wall_s, "selected": 1,
            "reused": 0, "queue_s": 0, "proofs": [{"proof": "test_a.py", "status": "pass", "run_s": 1.0,
                                                   "wait_s": 0.0, "reused": False}]}


def _walls_repo(drop=()):
    """A planted repo with one record per wall suite, each shaped like the real record; a suite in `drop` has none."""
    repo = _repo()
    _commit(repo, {"README.md": "x\n"}, "init")
    state = os.path.join(repo, "main_check.json")
    if "main check" not in drop:
        _write_json(state, {"checkedTo": "a", "run": {"id": "r", "end": _iso(NOW),
                                                      "wall": {"close": 600, "gate": 210, "finalize": 0}}})
    if "harness proofs" not in drop:
        rows = [_wall_row(NOW - datetime.timedelta(hours=2), "close", 90.0),
                _wall_row(NOW - datetime.timedelta(hours=1), "close", 200.0),
                _wall_row(NOW - datetime.timedelta(minutes=1), "for", 999.0)]
        _write_json(os.path.join(repo, ".claude", "logs", "harness_runs.json"), {"runs": rows})
    if "publish" not in drop:
        base = os.path.join(repo, ".claude", ".cache", "baseline-publish")
        _write_json(os.path.join(base, "20261120T021057Z-6e0fe2ed.json"),
                    {"id": "20261120T021057Z-6e0fe2ed", "dry_run": False, "ci_wait_s": 341.726,
                     "started_at": "2026-11-20T02:10:57.418440Z", "finished_at": "2026-11-20T02:31:42.845090Z",
                     "steps": []})
        _write_json(os.path.join(base, "20261121T090000Z-dryrun00.json"),
                    {"id": "20261121T090000Z-dryrun00", "dry_run": True, "ci_wait_s": 0,
                     "started_at": "2026-11-21T09:00:00.000000Z", "finished_at": "2026-11-21T09:01:00.000000Z",
                     "steps": []})
    if "C# gate" not in drop:
        ledger = os.path.join(repo, ".git", "harness", "gate_ledger")
        _write_json(os.path.join(ledger, "20261119-123015-29992.result.json"),
                    {"id": "20261119-123015-29992", "mode": "full", "status": "PASS", "exitCode": 0,
                     "startedAt": "2026-11-19T18:30:15Z", "finishedAt": "2026-11-19T18:34:37.1864288Z",
                     "reusedFrom": None})
        _write_json(os.path.join(ledger, "20261121-090000-1.result.json"),
                    {"id": "20261121-090000-1", "mode": "full", "status": "PASS", "exitCode": 0,
                     "startedAt": "2026-11-21T09:00:00Z", "finishedAt": "2026-11-21T09:01:00.0000000Z",
                     "reusedFrom": "8a24e26a14ecee6d1de9aa0d2decde66e2e85392"})
    return repo, state


def case_census_line_prints_totals_and_each_suite_wall():
    mod = _module()
    repo, state = _walls_repo()
    census = {"generatedAt": _iso(NOW - datetime.timedelta(days=1)), "changedSinceRuling": [], "size": WALL_SIZE}
    line = mod.census_line(census, NOW, mod.last_walls(repo, state))
    for part in ("code 1,234 lines (+5)", "tests 567 lines (+0)", "main check wall 13.5 min",
                 "harness proofs wall 3.3 min (close)", "publish wall 20.8 min", "C# gate wall 4.4 min (full)"):
        assert part in line, "%r missing from %r" % (part, line)


def case_a_suite_with_no_record_says_so():
    mod = _module()
    census = {"generatedAt": _iso(NOW - datetime.timedelta(days=1)), "changedSinceRuling": [], "size": WALL_SIZE}
    for suite in WALL_SUITES:
        repo, state = _walls_repo(drop=(suite,))
        line = mod.census_line(census, NOW, mod.last_walls(repo, state))
        assert "%s: no record" % suite in line, "%s: %r" % (suite, line)
        assert line.count("no record") == 1 and line.count(" wall ") == 3, "%s: %r" % (suite, line)


def case_dry_run_and_reused_records_are_skipped():
    mod = _module()
    repo, state = _walls_repo()
    walls = {suite: (sec, label) for suite, sec, label in mod.last_walls(repo, state)}
    assert walls["harness proofs"] == (200.0, "close"), walls
    assert walls["main check"][0] == 810.0, walls
    assert walls["publish"][1] is None and abs(walls["publish"][0] - 1245.4) < 0.5, "dry run read: %r" % (walls,)
    assert walls["C# gate"][1] == "full" and abs(walls["C# gate"][0] - 262.2) < 0.5, "reused read: %r" % (walls,)


def case_a_helper_or_sibling_edit_is_not_the_proofs_own():
    """The proof file is the exact file: a fix touching a `tests/_*` helper or a sibling proof beside it is another
    file, so the clearing kind is `both`, never `proof-only`."""
    repo = _repo()
    base, c_helper, c_sibling = _steps(
        repo,
        ({".claude/tests/test_a.py": "a1", ".claude/tests/_helper.py": "h1", ".claude/tests/test_ab.py": "x1"}, "base"),
        ({".claude/tests/test_a.py": "a2", ".claude/tests/_helper.py": "h2"}, "fix(tests): proof and helper"),
        ({".claude/tests/test_a.py": "a3", ".claude/tests/test_ab.py": "x2"}, "fix(tests): proof and sibling"))
    runs = [
        _run(1.0, "close", base, [("test_a.py", "fail")]),
        _run(2.0, "close", c_helper, [("test_a.py", "pass")]),
        _run(3.0, "close", base, [("test_a.py", "fail")]),
        _run(4.0, "close", c_sibling, [("test_a.py", "pass")]),
    ]
    logs = _checkout_logs(repo, runs)
    census, _ = _census(repo, "--checkout", logs, "--transcripts", os.path.join(repo, "none"))
    got = _proof(census, "test_a.py")["clearing"]
    assert got.get("both") == 2 and got.get("proof-only") == 0, "helper or sibling counted as the proof's own: %s" % got


def case_fix_commit_sampling_rule():
    spec = importlib.util.spec_from_file_location("mechanism_census", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    index = {}
    for i in range(8):
        index[".claude/hooks/hot%d.py" % i] = [{"sha": "h%d_%02d" % (i, j), "date": "2026-11-01", "subject": "fix(x): y",
                                               "files": 1} for j in range(20)]
    index[".claude/hooks/warm.py"] = [{"sha": "w_%02d" % j, "date": "2026-11-01", "subject": "fix(x): y", "files": 1}
                                      for j in range(6)]
    index[".claude/hooks/cold.py"] = [{"sha": "c_%02d" % j, "date": "2026-11-01", "subject": "fix(x): y", "files": 1}
                                      for j in range(5)]
    index[".claude/tests/test_big.py"] = [{"sha": "t_%02d" % j, "date": "2026-11-01", "subject": "fix(x): y", "files": 1}
                                          for j in range(10)]
    picked = mod.sample_fix_commits(index)
    shas = [p["sha"] for p in picked]
    assert len(shas) == len(set(shas)), "a commit sampled twice"
    assert len([s for s in shas if s.startswith("h")]) == 8 * 15, "hot files take 15 each"
    assert len([s for s in shas if s.startswith("w_")]) == 2, "other files take 2 each"
    assert not any(s.startswith(("c_", "t_")) for s in shas), "under 6 fixes or a test file is sampled"


AREA_ROWS = [["Alpha", ".claude/tools/alpha"], ["Beta", ".claude/tests/test_beta"]]
ADAPTATION = ".claude/skills/project_subsystems/adaptation.json"


def case_area_totals_reconcile_with_an_unassigned_row():
    repo = _repo()
    _commit(repo, {ADAPTATION: json.dumps({"areas": AREA_ROWS}), ".claude/tools/alpha_a.py": "1\n2\n3\n",
                   ".claude/tools/stray.py": "1\n2\n", ".claude/tests/test_beta.py": "1\n2\n3\n4\n",
                   ".claude/tests/test_none.py": "1\n"}, "base")
    size = _census_inproc(repo)["size"]
    areas, un, totals = size["areas"], size["unassigned"], size["totals"]
    assert areas["Alpha"]["code"] == 3 and areas["Alpha"]["tests"] == 0, areas
    assert areas["Beta"]["tests"] == 4 and areas["Beta"]["code"] == 0, areas
    assert un["code"] == 2 and un["tests"] == 1, un
    assert sorted(un["files"]) == [".claude/tests/test_none.py", ".claude/tools/stray.py"], un["files"]
    assert totals["code"] == areas["Alpha"]["code"] + areas["Beta"]["code"] + un["code"], totals
    assert totals["tests"] == areas["Alpha"]["tests"] + areas["Beta"]["tests"] + un["tests"], totals


def case_line_totals_read_the_ref_never_the_working_tree():
    repo = _repo()
    _commit(repo, {ADAPTATION: json.dumps({"areas": AREA_ROWS}), ".claude/tools/alpha_a.py": "1\n2\n3\n",
                   ".claude/tests/test_beta.py": "1\n2\n"}, "base")
    clean = _census_inproc(repo)
    with open(os.path.join(repo, ".claude/tools/alpha_a.py"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write("4\n5\n6\n7\n")
    os.remove(os.path.join(repo, ".claude/tests/test_beta.py"))
    with open(os.path.join(repo, ".claude/tools/untracked.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("1\n2\n")
    dirty = _census_inproc(repo)
    assert dirty["size"] == clean["size"], (clean["size"], dirty["size"])
    assert [r["lines"] for r in dirty["tools"] if r["path"] == ".claude/tools/alpha_a.py"] == [3], dirty["tools"]


def case_absent_areas_key_puts_every_file_in_unassigned():
    repo = _repo()
    _commit(repo, {".claude/tools/a.py": "1\n2\n", ".claude/tests/test_a.py": "1\n"}, "base")
    size = _census_inproc(repo)["size"]
    assert size["areas"] == {}, size["areas"]
    assert size["unassigned"]["code"] == 2 and size["unassigned"]["tests"] == 1, size["unassigned"]


def case_longest_prefix_wins():
    repo = _repo()
    rows = [["Outer", ".claude/tools/"], ["Inner", ".claude/tools/alpha"]]
    _commit(repo, {ADAPTATION: json.dumps({"areas": rows}), ".claude/tools/alpha_x.py": "1\n",
                   ".claude/tools/beta.py": "1\n2\n"}, "base")
    size = _census_inproc(repo)["size"]
    assert size["areas"]["Inner"]["code"] == 1, size["areas"]
    assert size["areas"]["Outer"]["code"] == 2, size["areas"]
    assert size["unassigned"]["code"] == 0, size["unassigned"]


def case_change_since_last_reading():
    repo = _repo()
    _commit(repo, {ADAPTATION: json.dumps({"areas": AREA_ROWS}), ".claude/tools/alpha_a.py": "1\n2\n3\n",
                   ".claude/tools/stray.py": "1\n2\n", ".claude/tests/test_beta.py": "1\n2\n3\n4\n"}, "base")
    readings = os.path.join(repo, "census_readings.jsonl")
    prior = {"date": "2026-11-01", "ref": "HEAD", "head": "0" * 40, "windowDays": 30,
             "totals": {"code": 3, "tests": 4},
             "areas": {"Alpha": {"code": 1, "tests": 0}, "Beta": {"code": 0, "tests": 4},
                       "unassigned": {"code": 2, "tests": 0}}, "mostFixed": []}
    with open(readings, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(prior) + "\n")
    size = _census_inproc(repo, "--readings", readings)["size"]
    assert size["areas"]["Alpha"]["change"] == {"code": 2, "tests": 0}, size["areas"]["Alpha"]
    assert size["areas"]["Beta"]["change"] == {"code": 0, "tests": 0}, size["areas"]["Beta"]
    assert size["unassigned"]["change"] == {"code": 0, "tests": 0}, size["unassigned"]
    size = _census_inproc(repo, "--readings", os.path.join(repo, "absent.jsonl"))["size"]
    assert size["areas"]["Alpha"]["change"] is None and size["unassigned"]["change"] is None, size


def case_record_appends_once():
    import contextlib
    import io
    repo = _repo()
    _commit(repo, {ADAPTATION: json.dumps({"areas": AREA_ROWS}), ".claude/tools/alpha_a.py": "1\n"}, "base")
    census = _census_inproc(repo)
    census_path = os.path.join(repo, "census.json")
    readings = os.path.join(repo, "census_readings.jsonl")
    mod = _module()
    assert mod.main(["--record", census_path, "--repo", repo, "--readings", readings]) == 0
    with open(readings, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    assert len(rows) == 1 and rows[0]["head"] == census["reading"]["head"], rows
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert mod.main(["--record", census_path, "--repo", repo, "--readings", readings]) == 0
    with open(readings, encoding="utf-8") as fh:
        again = [line for line in fh if line.strip()]
    assert len(again) == 1, "second record wrote a row: %d rows" % len(again)
    assert "already recorded" in buf.getvalue(), buf.getvalue()


def case_the_cli_runs_from_its_command_line():
    """The one spawned case: the script imports, takes its flags and exits 0 from a child. Its second run's
    `already recorded` text is `case_record_appends_once`'s."""
    repo = _repo()
    _commit(repo, {ADAPTATION: json.dumps({"areas": AREA_ROWS}), ".claude/tools/alpha_a.py": "1\n"}, "base")
    _census(repo)
    census_path = os.path.join(repo, "census.json")
    readings = os.path.join(repo, "census_readings.jsonl")
    done = subprocess.run([sys.executable, TOOL, "--record", census_path, "--repo", repo, "--readings", readings],
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    with open(readings, encoding="utf-8") as fh:
        assert len([line for line in fh if line.strip()]) == 1, "the child wrote no reading"


def _fixed_history(repo, targets):
    """Each path gets as many fix commits as its target: one base commit, then round i touches every path whose target
    is at least i."""
    _steps(repo, ({p: "base\n" for p in targets}, "chore: base"),
           *[({p: "round %d\n" % i for p, t in targets.items() if t >= i}, "fix(hooks): round %d" % i)
             for i in range(1, max(targets.values()) + 1)])


def _most_fixed(repo):
    return {r["path"]: r["fixes"] for r in _census_inproc(repo)["reading"]["mostFixed"]}


def _fix_hist(repo, paths, reading=None):
    return _module().fix_history(repo, paths, "HEAD", reading)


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
            ".claude/index_composition_baseline.json", "baseline.manifest.json", "tools/layer_entries.json")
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


def case_plan_cited_share_since_listing():
    x = ".claude/hooks/x.py"
    repo = _repo()
    listed_day = (NOW - datetime.timedelta(days=3)).date().isoformat()
    _steps(repo, ({x: "base\n"}, "chore: base"), ({x: "1\n"}, "fix(hooks): one"),
           ({x: "2\n"}, "fix(hooks): [abc S1] two"), ({x: "3\n"}, "fix(hooks): three"))
    reading = {"date": listed_day, "head": "0" * 40,
               "mostFixed": [{"path": x, "fixes": 3, "listedSince": listed_day, "sinceListing": {"fixes": 0, "cited": 0}}]}
    hist = _fix_hist(repo, [x], reading)[x]
    assert hist["listed"] is True and hist["sinceListing"] == {"fixes": 3, "cited": 1}, hist


def case_share_since_listing_is_counted_from_the_listing_date_not_the_since_date():
    x = ".claude/hooks/x.py"
    repo = _repo()
    _git_fixture.history(repo, ({x: "base\n"}, "chore: base", datetime.datetime(2026, 8, 1, 12)),
             ({x: "a\n"}, "fix(hooks): old", datetime.datetime(2026, 9, 1, 12)),
             ({x: "b\n"}, "fix(hooks): newer", datetime.datetime(2026, 10, 1, 12)))
    reading = {"date": "2026-08-15", "head": "0" * 40,
               "mostFixed": [{"path": x, "fixes": 2, "listedSince": "2026-08-15", "sinceListing": {"fixes": 0, "cited": 0}}]}
    hist = _fix_hist(repo, [x], reading)[x]
    assert hist["count"] == 1 and hist["sinceListing"]["fixes"] == 2, hist


def case_repeat_fixes_count_from_the_since_date_whatever_the_activity_window():
    """The census runs here with `--days 30`; the counted fixes are dated by the since-date alone (D3)."""
    x = ".claude/hooks/x.py"
    repo = _repo()
    _git_fixture.history(repo, ({x: "base\n"}, "chore: base", datetime.datetime(2026, 8, 1, 12)),
             ({x: "a\n"}, "fix(hooks): before", datetime.datetime(2026, 9, 20, 23, 59)),
             ({x: "b\n"}, "fix(hooks): first minute", datetime.datetime(2026, 9, 21, 0, 1)),
             ({x: "c\n"}, "fix(hooks): later", datetime.datetime(2026, 10, 1, 12)))
    assert _fix_hist(repo, [x])[x]["count"] == 2, _fix_hist(repo, [x])[x]
    assert _most_fixed(repo) == {x: 2}, _most_fixed(repo)


def case_a_fix_early_on_the_listing_day_counts_since_listing():
    x = ".claude/hooks/x.py"
    repo = _repo()
    _git_fixture.history(repo, ({x: "base\n"}, "chore: base", datetime.datetime(2026, 10, 1, 12)),
             ({x: "a\n"}, "fix(hooks): listing day", datetime.datetime(2026, 10, 2, 0, 0, 1)))
    reading = {"date": "2026-10-02", "mostFixed": [{"path": x, "listedSince": "2026-10-02"}]}
    hist = _fix_hist(repo, [x], reading)[x]
    assert hist["sinceListing"]["fixes"] == 1, hist


def case_a_commit_early_on_the_ruling_day_lists_the_item():
    x = ".claude/hooks/x.py"
    repo = _repo()
    _git_fixture.history(repo, ({x: "base\n"}, "chore: base", datetime.datetime(2026, 10, 1, 12)),
             ({x: "a\n"}, "fix(hooks): ruling day", datetime.datetime(2026, 10, 2, 0, 0, 1)))
    name, found = _module().commits_since(repo, {x: "2026-10-02"})[x]
    assert name == x and len(found) == 1, (name, found)


def case_review_audit_fold_fixes_count():
    x = ".claude/hooks/x.py"
    repo = _repo()
    _steps(repo, ({x: "1\n"}, "base"), ({x: "2\n"}, "fix(hooks): real"),
           *[({x: "%d\n" % (i + 3)}, subj)
             for i, subj in enumerate(("fix(review): a", "fix(audit): b", "fix(fold): c", "fix(review-fold): d"))])
    assert _fix_hist(repo, [x])[x]["count"] == 5, _fix_hist(repo, [x])[x]


def case_fix_history_reads_only_the_runtime_paths_it_is_asked_about():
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


def case_transcript_gone_before_its_stat_is_skipped():
    mod = _module()
    tdir = tempfile.mkdtemp(prefix="census_tx_")
    try:
        kept = os.path.join(tdir, "kept.jsonl")
        with open(kept, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        gone = os.path.join(tdir, "gone.jsonl")
        listed = mod.glob.glob
        mod.glob.glob = lambda pattern, **kw: listed(pattern, **kw) + ([gone] if not kw else [])
        try:
            got = mod.transcript_files([tdir], 0)
        finally:
            mod.glob.glob = listed
    finally:
        shutil.rmtree(tdir, ignore_errors=True)
    assert got == [kept], got


def case_no_reading_leaves_listing_unknown():
    repo = _repo()
    _commit(repo, {".claude/hooks/x.py": "1\n"}, "base")
    hist = _fix_hist(repo, [".claude/hooks/x.py"], reading=None)
    assert hist[".claude/hooks/x.py"]["listed"] is None, hist
    hist = _fix_hist(repo, [".claude/hooks/x.py"], reading={"date": "2026-11-21", "mostFixed": []})
    assert hist[".claude/hooks/x.py"]["listed"] is False, hist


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
    got = {name: a["tests"] for name, a in _census_inproc(repo)["size"]["areas"].items()}
    assert got == expected, "areas %s, expected %s" % (got, expected)
    assert got == {"Tools": 4, "Core": 5, "Specs": 2, "Other": 0}, got


def case_load_rulings_returns_dates_and_statuses_with_the_last_same_date_row_winning():
    mod = _module()
    tmp = tempfile.mkdtemp(prefix="census_rulings_")
    path = os.path.join(tmp, "census_reviews.jsonl")
    day = (NOW - datetime.timedelta(days=3)).date().isoformat()
    older = (NOW - datetime.timedelta(days=9)).date().isoformat()
    rows = [
        {"date": older, "item": ".claude/tools/a.py", "status": "awaiting-owner"},
        {"date": day, "item": ".claude/tools/a.py", "status": "approved"},
        {"date": day, "item": ".claude/tools/a.py", "status": "rejected"},
        {"date": older, "item": ".claude/tools/b.py", "status": "standing"},
        {"date": day, "item": ".claude/tools/b.py", "status": "standing"},
    ]
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    dates, statuses = mod.load_rulings(path)
    assert dates == {".claude/tools/a.py": day, ".claude/tools/b.py": day}, dates
    assert statuses == {".claude/tools/a.py": "rejected", ".claude/tools/b.py": "standing"}, statuses

    repo = _repo()
    _git_fixture.history(repo, ({".claude/tools/a.py": "1\n"}, "chore: base", NOW - datetime.timedelta(days=10)),
                         ({".claude/tools/a.py": "2\n"}, "fix(tools): after the ruling",
                          NOW - datetime.timedelta(days=1)))
    out = mod.changed_since_rulings(repo, types.SimpleNamespace(rulings=path), NOW, [], {}, {})
    changed = {row["item"]: row for row in out}
    assert changed[".claude/tools/a.py"]["date"] == day, changed


def case_zero_use_kept_lists_standing_zero_call_items_ruled_before_the_window():
    repo = _repo()
    old_day = (NOW - datetime.timedelta(days=60)).date().isoformat()
    recent_day = (NOW - datetime.timedelta(days=2)).date().isoformat()
    _commit(repo, {".claude/tools/idle_standing.py": "1\n", ".claude/tools/idle_nonstanding.py": "1\n",
                   ".claude/tools/idle_recent.py": "1\n", ".claude/scripts/helper_standing.py": "1\n"}, "base")
    rulings = os.path.join(repo, "census_reviews.jsonl")
    rows = [
        {"date": old_day, "item": ".claude/tools/idle_standing.py", "kind": "tool", "proposal": "keep",
         "status": "standing"},
        {"date": old_day, "item": ".claude/tools/idle_nonstanding.py", "kind": "tool", "proposal": "cut",
         "status": "approved"},
        {"date": recent_day, "item": ".claude/tools/idle_recent.py", "kind": "tool", "proposal": "keep",
         "status": "standing"},
        {"date": old_day, "item": ".claude/scripts/helper_standing.py", "kind": "script", "proposal": "keep",
         "status": "standing"},
    ]
    with open(rulings, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    census = _census_inproc(repo, "--rulings", rulings)
    kept = {row["item"]: row for row in census["zeroUseKept"]}
    assert set(kept) == {".claude/tools/idle_standing.py", ".claude/scripts/helper_standing.py"}, sorted(kept)
    assert kept[".claude/tools/idle_standing.py"]["date"] == old_day, kept
    assert kept[".claude/tools/idle_standing.py"]["calls"] == 0, kept


def case_tool_own_proofs_count_matches_named_for_with_the_third_arm():
    named_for = _named_for()
    repo = _repo()
    proofs = ["test_widget.py", "widget_test.py", "widget_alpha_test.js", "other_test.py"]
    files = {".claude/tools/widget.py": "1\n"}
    files.update({".claude/tests/" + name: "x\n" for name in proofs})
    _commit(repo, files, "base")
    row = next(r for r in _census_inproc(repo)["tools"] if r["path"] == ".claude/tools/widget.py")
    expected = sum(1 for name in proofs if named_for(name, "widget"))
    assert expected == 3, expected
    assert row["proofs"] == expected, row


CASES = [v for k, v in sorted(globals().items()) if k.startswith("case_") and callable(v)]


def main():
    """Every case in its own process through the case pool (each builds its own repository and reads only it), so the
    runner's `HARNESS_CASE_JOBS` set how many run at once."""
    from _case_pool import run_cases
    _git_fixture.warm()  # one layout for every case process to copy
    return run_cases(CASES)


if __name__ == "__main__":
    sys.exit(main())
