#!/usr/bin/env python3
"""Re-runnable S4 proof for hooks/baseline_classification_guard.py: which commits lose a baseline lock row.
tests/floor/test_floor_commit_msg.py proves that git's commit-msg hook asks it, so a case here calls its `judge`. Case 7
runs the commit-time entry (`--commit-msg`) as a child to cover a failed import, and case 26 the shared must-allow
cases. Cases that only read one built repository share it.

    python3 .claude/tests/test_baseline_classification_guard.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOKS_DIR = HERE.parent / "hooks"
TOOLS_DIR = HERE.parent / "tools"
REPO = HERE.parent.parent  # template/
DISPATCH = HOOKS_DIR / "pre_bash_dispatch.py"
GUARD_PATH = HOOKS_DIR / "baseline_classification_guard.py"

sys.path.insert(0, str(HERE))
from _hook_call import call as call_hook, copy_repo  # noqa: E402
import _git_fixture  # noqa: E402
from _must_allow_cases import must_allow_cases  # noqa: E402
sys.path.insert(0, str(TOOLS_DIR))
sys.path.insert(0, str(HOOKS_DIR))


def _env() -> dict:
    tmp = tempfile.mkdtemp(prefix="bcg_state_")
    return dict(os.environ, HARNESS_HOOK_STATE_DIR=os.path.join(tmp, "state"),
                CLAUDE_PROJECT_DIR=str(REPO), PYTHONIOENCODING="utf-8",
                GIT_TERMINAL_PROMPT="0")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_json(path: Path, value: object) -> None:
    _write(path, json.dumps(value, indent=2) + "\n")


def _consumer_seed(files: dict | None = None) -> dict:
    """A consumer's committed `.claude/` files: `baseline.lock.json`, whose `lock["files"]` rows
    `files` seeds, and a valid `project_subsystems` adaptation contract (Design §8), so this
    fixture's `classify` calls do not trip the new refusal incidentally. Baked into the seed commit
    (not a later staged add), so none counts as an unclassified new `.claude/` file for this
    guard's own per-case checks."""
    lock = {
        "schema": 2, "profile": "pure,coding,godot", "substitutions": {},
        "baseline_repo": "file:///nonexistent/harness-baseline.git",  # fails at once: no DNS, no retry sleeps
        "baseline_ref": "main", "synced_commit": "0" * 40,
        "identity": {"abbreviations": []},
        "files": dict(files or {}),
    }
    return {
        ".claude/baseline.lock.json": json.dumps(lock, indent=2) + "\n",
        ".claude/skills/project_subsystems/adaptation.json": "{}\n",
        ".claude/skills/project_subsystems/SKILL.md":
            "# project_subsystems\n\n```yaml\nsubsystems:\n  - id: fixture-subsystem\n    paths: [fixture]\n```\n",
    }


# A consumer whose merged branch adds an unclassified `.claude/` file.
CONSUMER_PLANTED = {"head": _consumer_seed(),
                    "offend": {".claude/commands/from_upstream.md": "# from the merged ref\n"}}


def _build_seed(root: Path) -> None:
    _git_fixture.init_repo(root)
    for rel, text in _consumer_seed().items():
        _write(root / rel, text)
    _write(root / "README.md", "seed\n")
    _git_fixture.commit_all(root, "seed")


def _seed_template() -> Path:
    return _git_fixture.built("baseline_classification_guard.seed", _build_seed)


def _make_consumer_repo(files: dict | None = None) -> Path:
    """A copy of the one built consumer seed, plus any extra committed lock rows."""
    root = Path(tempfile.mkdtemp(prefix="bcg_consumer_"))
    copy_repo(_seed_template(), root)
    if files:
        lock_path = root / ".claude" / "baseline.lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["files"].update(files)
        _write_json(lock_path, lock)
        _git_fixture.commit_all(root, "rows")
    return root


def _build_dropped_rows(root: Path) -> None:
    copy_repo(_seed_template(), root)
    names = [".claude/commands/kept.md", ".claude/commands/peer.md"]
    for name in names:
        _write(root / name, "# row\n")
    lock_path = root / ".claude" / "baseline.lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    for name in names:
        lock["files"][name] = {"status": "local", "layer": None, "judged": None}
    _write_json(lock_path, lock)
    _git_fixture.commit_all(root, "rows")
    del lock["files"][".claude/commands/peer.md"]
    _write_json(lock_path, lock)


def _add_row(repo: Path, rels: list[str]) -> None:
    lock_path = repo / ".claude" / "baseline.lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    for rel in rels:
        lock["files"][rel] = {"status": "local", "layer": None, "judged": None}
    _write_json(lock_path, lock)


_IMPORT_FAILURE_RUNNER = (
    "import runpy, sys\n"
    "class _Plant:\n"
    "    def find_spec(self, name, path=None, target=None):\n"
    "        if name == 'baseline_classification_guard':\n"
    "            raise ImportError('planted S4 import failure')\n"
    "sys.meta_path.insert(0, _Plant())\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


def _load_guard():
    spec = importlib.util.spec_from_file_location("bcg_under_test", GUARD_PATH)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard


def main() -> int:
    cases = []
    env = _env()

    guard = _load_guard()

    def check(label, why, expected, *named):
        """One case: the commit is allowed (`why` is None) or refused, and a refusal's text holds each of `named`."""
        ok = (why is None) == (expected == "ALLOW") and all(token in (why or "") for token in named)
        cases.append((label, ok, "" if ok else "got %r" % why))

    def judge(repo):
        return guard.judge(str(repo))

    def judge_lock(repo):
        """The judgment of a commit that stages the working lock."""
        _git(repo, "add", ".claude/baseline.lock.json")
        return judge(repo)

    # --- adding is never judged: a new `.claude/` file with no row, and rows alone ---------------
    repo = _make_consumer_repo()
    rel = ".claude/commands/new_thing.md"
    _write(repo / rel, "# new command\n")
    _git(repo, "add", "--", rel)
    check("1: a commit adding an unclassified .claude/ file -> allow, no row demanded",
          judge(repo), "ALLOW")
    _add_row(repo, [rel])
    check("15: a lock commit that only adds rows -> allow", judge_lock(repo), "ALLOW")

    # --- a guard import failure refuses every commit (the guard's one spawned case). The failure is
    # planted in the child's import system, never in the live hook file every session's Bash runs.
    message = repo / ".git" / "COMMIT_EDITMSG"
    _write(message, "x\n")
    proc = subprocess.run([sys.executable, "-c", _IMPORT_FAILURE_RUNNER, str(DISPATCH), "--commit-msg",
                           str(message)],
                          capture_output=True, text=True, env=env, encoding="utf-8", cwd=str(repo))
    cases.append(("7: a guard import failure refuses a git commit at commit time and names the import error",
                  proc.returncode == 1 and "baseline_classification_guard" in proc.stderr
                  and "planted S4 import failure" in proc.stderr, proc.stderr[:500]))

    # --- a lock the commit would publish that cannot be read denies ------------------------------
    broken = _make_consumer_repo()
    lock_path = broken / ".claude" / "baseline.lock.json"
    good = lock_path.read_text(encoding="utf-8")
    _write(lock_path, "{not json")
    check("9: an unparseable working lock denies the commit", judge(broken), "DENY")
    for label, text in (("not JSON", "<<<<<<< ours\n"), ("an array", "[1]\n"),
                        ("rows that are no table", '{"files": [1]}\n')):
        _write(lock_path, text)
        _git(broken, "add", "-A")
        _write(lock_path, good.replace('"main"', '"other"'))  # not HEAD's text, which reads as a peer revert
        check("30: a staged lock that is %s denies" % label, judge(broken), "DENY",
              "baseline.lock.json")
    _git_fixture.commit_all(broken, "a broken lock reached HEAD")
    _write(lock_path, good)
    check("31: repairing a HEAD lock that does not parse -> allow", judge_lock(broken), "ALLOW")

    # --- a commit must not drop a row HEAD holds while its file still exists. A peer's temp-index
    # commit updates HEAD but not the shared working-tree lock, so the next commit of the lock
    # silently reverts the peer's rows.
    peer = ".claude/commands/peer.md"

    def dropped_row_repo():
        copy = Path(tempfile.mkdtemp(prefix="bcg_dropped_"))
        copy_repo(_git_fixture.built("baseline_classification_guard.dropped_rows", _build_dropped_rows), copy)
        return copy

    dropped = dropped_row_repo()
    _write(dropped / "other.txt", "x\n")
    _git(dropped, "add", "other.txt")
    check("14: an unstaged lock edit is not in the commit -> allow", judge(dropped), "ALLOW")
    check("11: a staged lock dropping a HEAD row whose file exists -> deny, naming it",
          judge_lock(dropped), "DENY", peer)
    _git(dropped, "add", ".claude/baseline.lock.json")
    _git(dropped, "rm", "-q", peer)
    check("12: the row leaves with its deleted file -> allow",
          judge(dropped), "ALLOW")

    # --- a declined row (`absent`) has no file by design, so a missing file is no evidence it left;
    # a commit that also moves the pin is the engine consuming the publication that deleted it.
    declined = ".claude/commands/declined.md"
    repo16 = _make_consumer_repo({declined: {
        "status": "local", "layer": None, "absent": True,
        "judged": {"sha": "0" * 64, "verdict": "keep-local", "at": "2026-01-01T00:00:00Z",
                   "borderline": False, "confirmed_at": None}}})
    lock16 = repo16 / ".claude" / "baseline.lock.json"
    body = json.loads(lock16.read_text(encoding="utf-8"))
    del body["files"][declined]
    _write_json(lock16, body)
    check("16: dropping a declined row -> deny", judge_lock(repo16), "DENY", declined)
    body["synced_commit"] = "1" * 40
    _write_json(lock16, body)
    check("16b: dropping a declined row while the pin moves -> allow", judge_lock(repo16), "ALLOW")

    # --- a lock whose text repeats a row key: json.loads keeps the last copy silently, so a merge
    # that re-adds a row a peer already committed elsewhere passes every parsed check.
    dup = ".claude/commands/dup.md"
    repo19 = _make_consumer_repo({dup: {"status": "local", "layer": None, "judged": None}})
    lock19 = repo19 / ".claude" / "baseline.lock.json"
    text = lock19.read_text(encoding="utf-8")
    start = text.index('"%s": {' % dup)
    end = text.index("}", start) + 1
    lock19.write_text(text[:end] + ",\n    " + text[start:end] + text[end:], encoding="utf-8")
    check("19: a lock commit that repeats a row key -> deny, naming it", judge_lock(repo19), "DENY", dup)

    # --- the S1 migration drops `local` rows under the lock's `never_ship` prefixes while their
    # files exist; a `local` row outside them is a real revert.
    note = ".claude/auto-memory/note.md"
    ship = _make_consumer_repo({note: {"status": "local", "judged": None}, peer: {"status": "local", "judged": None}})
    for name in (note, peer):
        _write(ship / name, "# row\n")
    lock28 = ship / ".claude" / "baseline.lock.json"
    full = json.loads(lock28.read_text(encoding="utf-8"))
    for label, gone, expected in (("28: dropping a local row under never_ship -> allow", note, "ALLOW"),
                                  ("28b: dropping a local row outside never_ship -> deny", peer, "DENY")):
        less = dict(full, never_ship=[".claude/auto-memory/"],
                    files={k: v for k, v in full["files"].items() if k != gone})
        _write_json(lock28, less)
        check(label, judge_lock(ship), expected)

    # --- the row check reads the lock the commit publishes, through the index it names -----------
    private = _make_consumer_repo()
    mine = ".claude/commands/private.md"
    _write(private / mine, "# private\n")
    lock = json.loads((private / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
    lock["files"][mine] = {"status": "local"}
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=private, input=json.dumps(lock, indent=2) + "\n",
                          capture_output=True, text=True, check=True).stdout.strip()
    idx = Path(tempfile.mkdtemp(prefix="bcg_idx_")) / "private.index"
    ienv = dict(os.environ, GIT_INDEX_FILE=str(idx))
    for args in (["read-tree", "HEAD"], ["add", "--", mine],
                 ["update-index", "--cacheinfo", "100644,%s,.claude/baseline.lock.json" % blob]):
        subprocess.run(["git", *args], cwd=private, env=ienv, check=True)
    named = str(idx).replace("\\", "/")
    if len(named) > 1 and named[1] == ":":
        named = "/" + named[0].lower() + named[2:]  # the MSYS /c/... spelling a Git Bash call carries
    verdict = guard.judge(str(private), {"GIT_INDEX_FILE": named})
    cases.append(("21: a private-index commit whose committed lock carries the row the working lock lacks -> allow",
                  verdict is None, repr(verdict)))

    # --- HEAD without a lock drops nothing; a HEAD lock that cannot be read is never an allow ------
    lock_rel = ".claude/baseline.lock.json"
    real_run_git = guard.run_git
    for label, hidden, expected in (
        ("17b: HEAD without a lock: adding the lock drops nothing", ("show", "ls-tree"), ([], None)),
        ("18: HEAD lists the lock but its read fails -> a failing step", ("show",), (None, "show HEAD:" + lock_rel)),
    ):
        guard.run_git = lambda args, cwd, env=None, hidden=hidden: (
            None if args[0] in hidden and any("HEAD" in a for a in args) else real_run_git(args, cwd, env))
        try:
            result = guard._dropped_lock_rows(str(dropped), str(dropped))
        finally:
            guard.run_git = real_run_git
        cases.append((label, result == expected, repr(result)))

    # --- must-allow (`_must_allow_cases`): a merge of an unclassified `.claude/` file in a fresh
    # worktree, the commit closing it, and a commit in a fresh clone lacking the gitignored inputs.
    import pre_bash_dispatch
    allow_cases, cleanup = must_allow_cases("baseline_classification_guard.py", planted=CONSUMER_PLANTED)
    try:
        for label, payload, cwd, _expected in allow_cases:
            if payload["tool_input"]["command"].startswith("git commit"):
                message = Path(tempfile.mkdtemp(prefix="bcg_msg_")) / "m"
                _write(message, "x\n")
                check("26 " + label, pre_bash_dispatch.commit_time(str(message), {}, cwd), "ALLOW")
            else:
                code, out, err, hso = call_hook(str(HOOKS_DIR / "pre_bash.py"), json.dumps(payload), env=env, cwd=str(REPO))
                ok = code == 0 and hso.get("permissionDecision") != "deny" and "Traceback" not in err
                cases.append(("26 " + label, ok, "" if ok else "%s %r %r" % (code, out[:300], err[:300])))
    finally:
        cleanup()

    failures = [(label, detail) for label, ok, detail in cases if not ok]
    for label, ok, detail in cases:
        print("%-4s %s%s" % ("ok" if ok else "FAIL", label, ("  -- " + detail) if detail and not ok else ""))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
