#!/usr/bin/env python3
"""Proof for tools/task_record.py: one durable record per task, bounded, locked, checkable.

    python3 .claude/tests/test_task_record.py
"""
import importlib.util
import json
import multiprocessing
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "task_record.py")
sys.stdout.reconfigure(encoding="utf-8")
FAILURES = []


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append(label + (" :: " + str(detail)[:300] if detail else ""))


def load():
    spec = importlib.util.spec_from_file_location("task_record", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cli(*args, cwd, env=None):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, encoding="utf-8",
                          cwd=cwd, timeout=60, env=env)


def worker(args):
    root, i = args
    os.environ["HARNESS_TASK_RECORD_DIR"] = root
    mod = load()
    mod.add_item("t-lock", "requirement", "req %d" % i)
    return True


def test_condition_command_args(tmp_path, monkeypatch):
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    tr.open_record("command", "owner-session", "Command condition")
    transcript = tmp_path / "session.jsonl"
    # Trimmed from ffd4976e's live /session_digest owner row, UUID preserved.
    quote = "Please execute and /overnight this session to completion and /session_end."
    text = ("<command-message>session_digest</command-message>\n"
            "<command-name>/session_digest</command-name>\n"
            "<command-args>And handoff here. " + quote + "</command-args>")
    row = {"uuid": "59237639-d8c9-4fe2-abce-25896b568012", "type": "user",
           "message": {"role": "user", "content": text}}
    for content in (text, [{"type": "text", "text": text}]):
        row["message"]["content"] = content
        transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")
        condition = tr.record_condition("command", "request", quote, "execute unattended",
                                        session_id="owner-session", transcript=transcript)
        assert condition["message_id"] == row["uuid"]
        assert tr._condition_row(condition)["status"] == "fresh"
    row["message"]["content"] = text.replace(quote, "Different owner words")
    transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert tr._condition_row(condition)["status"] == "UNRESOLVED"


def test_condition_quote_restores_git_bash_path_rewrite(tmp_path, monkeypatch):
    """Git Bash rewrites an argv value that starts with `/` into `<Git root>/...` before Python reads it
    (measured 2026-11-21: `--quote "/feature_drive --lean"` arrived as `C:/Program Files/Git/feature_drive
    --lean`). The quote is restored only under MSYS and only for that root's prefix."""
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    tr.open_record("msys", "owner-session", "MSYS quote")
    transcript = tmp_path / "session.jsonl"
    row = {"uuid": "a625ae7a-b355-4d82-ace2-fb4da63cccab", "type": "user",
           "message": {"role": "user", "content": "That is good. /feature_drive --lean and my google account"}}
    transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")
    mangled = "C:/Program Files/Git/feature_drive --lean"
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", "C:\\Program Files\\Git\\bin")
    condition = tr.record_condition("msys", "request", mangled, "lean", session_id="owner-session",
                                    transcript=transcript)
    assert condition["quote"] == "/feature_drive --lean"
    assert tr._condition_row(condition)["status"] == "fresh"
    import pytest
    monkeypatch.delenv("MSYSTEM")
    with pytest.raises(tr.ConditionRefused):
        tr.record_condition("msys", "request", mangled, "lean", session_id="owner-session", transcript=transcript)


def test_condition_command_args_refuses_non_owner(tmp_path, monkeypatch):
    import pytest
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    tr.open_record("refuse", "owner-session", "Refusal")
    quote = "make it perfect"
    text = "<command-name>/session_digest</command-name><command-args>" + quote + "</command-args>"
    transcript = tmp_path / "session.jsonl"
    rows = [
        {"type": "assistant", "message": {"role": "assistant", "content": text}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": text}]}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": text}},
        {"type": "user", "isSidechain": True, "message": {"role": "user", "content": text}},
        {"type": "user", "message": {"role": "user", "content":
            "<cross-session-message>" + text + "</cross-session-message>"}},
        {"type": "user", "message": {"role": "user", "content":
            "<command-name>" + quote + "</command-name><command-args></command-args>"}},
    ]
    for row in rows:
        transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")
        with pytest.raises(tr.ConditionRefused, match="no owner turn"):
            tr.record_condition("refuse", "request", quote, "change rigor", transcript=transcript)
    assert not tr.load("refuse").get("conditions")


def test_spend_condition_binds_the_verified_turn_not_a_later_paste(tmp_path, monkeypatch):
    """A `spend` quote is the literal `--<mode>` token verified by the word-bounded, pasted-block-excluding
    rule `spend_mode` uses: a later turn that only pastes the token must not take the binding (the owner turn
    that spoke it does)."""
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    tr.open_record("spend-bind", "owner-session", "Spend bind")
    owner = {"uuid": "11111111-1111-4111-8111-111111111111", "type": "user",
             "message": {"role": "user", "content": "go --lean now for the plan"}}
    pasted = {"uuid": "22222222-2222-4222-8222-222222222222", "type": "user",
              "message": {"role": "user",
                          "content": 'see <pasted_content id="x1">run it with --lean</pasted_content>'}}
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(json.dumps(owner) + "\n" + json.dumps(pasted) + "\n", encoding="utf-8")
    condition = tr.record_condition("spend-bind", "spend", "--lean", "lean", session_id="owner-session",
                                    transcript=transcript, until="2031-01-01T00:00:00Z")
    assert condition["message_id"] == owner["uuid"], condition


def test_rigor_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
    assert cli("open", "rigor", "--session", "rigor-session", "--title", "Rigor", cwd=tmp_path, env=env).returncode == 0
    for level in ("light", "normal", "thorough"):
        r = cli("set", "rigor", "--rigor", level, cwd=tmp_path, env=env)
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout)["rigor"] == level
    r = cli("set", "rigor", "--rigor", "unknown", cwd=tmp_path, env=env)
    assert r.returncode != 0 and "invalid choice" in r.stderr
    assert load().load("rigor")["rigor"] == "thorough"


def test_mode_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
    assert cli("open", "mode", "--session", "mode-session", "--title", "Mode", cwd=tmp_path, env=env).returncode == 0
    for value in ("fix-now", "attended", "unattended"):
        r = cli("set", "mode", "--mode", value, cwd=tmp_path, env=env)
        assert r.returncode == 0, r.stderr
        record = json.loads(r.stdout)
        assert record["mode"] == value and record.get("modeAt"), record
    assert "mode: unattended" in load().render_block("mode")
    r = cli("set", "mode", "--mode", "unknown", cwd=tmp_path, env=env)
    assert r.returncode != 0 and "invalid choice" in r.stderr
    assert load().load("mode")["mode"] == "unattended"


def test_optional_kind_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
    assert cli("open", "kind", "--session", "kind-session", "--title", "Kind", cwd=tmp_path, env=env).returncode == 0
    args = ("triage", "kind", "--reach", "local", "--reversibility", "clean", "--design", "settled",
            "--grounding", "verified", "--oracle", "gate", "--size", "one-context", "--paths", "notes.txt")
    r = cli(*args, "--kind", "mechanical", cwd=tmp_path, env=env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["fields"]["kind"] == "mechanical"
    r = cli(*args, "--kind", "decision", "--reason", "new rule", cwd=tmp_path, env=env)
    assert r.returncode == 0, r.stderr
    tr = load()
    assert [(h["field"], h["before"], h["after"]) for h in tr.load("kind")["triage"]["history"]] == [
        ("kind", "mechanical", "decision")]
    assert "kind=decision" in tr.render_block("kind")
    r = cli(*tuple("standing" if a == "local" else a for a in args), cwd=tmp_path, env=env)
    assert r.returncode != 0 and "invalid choice" in r.stderr


def test_migrate_retriage_moves_legacy_rows_to_history(tmp_path, monkeypatch):
    """A record written before triage.history held re-triages as decisions. Rows cut from the live store
    (review-cadence D1, x4-self-review D4, navtools-1029 D17, trimmed)."""
    records = tmp_path / "records"
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(records))
    records.mkdir()
    legacy = {
        "task_id": "legacy", "session_id": "other-session", "updated": "2026-10-01T05:16:34.040926Z",
        "triage": {"fields": {"reach": "shared", "size": "milestones", "kind": "decision"}, "paths": ["a.md"],
                   "outward": [], "derived": {"reach": "local", "oracle": [], "matches": []},
                   "at": "2026-10-01T03:05:10.365635Z"},
        "decisions": [
            {"id": "D1", "evidence": [], "at": "2026-09-30T19:23:57.712905Z",
             "text": "re-triage: size one-context -> milestones; S12 now carries the routing-by-size change"},
            {"id": "D2", "text": "a premise", "evidence": [], "at": "2026-09-30T20:00:00.000000Z",
             "evidence_items": [{"file": "a.md", "quote": "x"}], "evidence_root": str(tmp_path)},
            {"id": "D3", "evidence": [], "at": "2026-09-30T21:00:00.000000Z",
             "text": "re-triage: kind None -> decision; plan drafted and verified: 12 files retired"},
            {"id": "D4", "text": "re-triage: kind decision -> None; the owner approved the plan.", "evidence": [],
             "at": "2026-09-30T22:00:00.000000Z", "evidence_items": [{"owner": "Approve", "task": "legacy"}],
             "evidence_root": str(tmp_path)},
            {"id": "D5", "evidence": [], "at": "2026-09-30T23:00:00.000000Z",
             "text": "re-triage: scope widened to the vault; no field changed"},
        ],
    }
    path = records / "legacy.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "migrating-session")
    tr = load()
    before = path.read_bytes()
    dry = tr.migrate_retriage("legacy")
    assert dry["moved"] == ["D1", "D3", "D4"], dry
    assert path.read_bytes() == before, "a dry run writes nothing"
    assert not (records / "legacy.archive.jsonl").exists()

    assert tr.migrate_retriage("legacy", apply=True)["moved"] == ["D1", "D3", "D4"]
    rec = tr.load("legacy")
    assert [d["id"] for d in rec["decisions"]] == ["D2", "D5"], "a premise and a non-format row stay decisions"
    assert [(h["field"], h["before"], h["after"], h["reason"], h["at"]) for h in rec["triage"]["history"]] == [
        ("size", "one-context", "milestones", "S12 now carries the routing-by-size change",
         "2026-09-30T19:23:57.712905Z"),
        ("kind", None, "decision", "plan drafted and verified: 12 files retired", "2026-09-30T21:00:00.000000Z"),
        ("kind", "decision", None, "the owner approved the plan.", "2026-09-30T22:00:00.000000Z")]
    assert rec["session_id"] == "other-session" and rec["updated"] == legacy["updated"], \
        "store maintenance neither rebinds nor re-stamps another session's record"
    archived = tr.archived_rows("legacy")
    assert [(r["id"], r.get("movedTo")) for r in archived] == [(i, "triage.history") for i in ("D1", "D3", "D4")]
    assert archived[2]["evidence_items"] == legacy["decisions"][3]["evidence_items"], "the archive keeps the items"
    assert tr.add_item("legacy", "decision", "next")["id"] == "D6", "a moved id stays taken"
    assert tr.migrate_retriage("legacy", apply=True)["moved"] == [], "a second run moves nothing"

    bare = {"task_id": "bare", "decisions": [dict(legacy["decisions"][0])]}
    (records / "bare.json").write_text(json.dumps(bare), encoding="utf-8")
    got = tr.migrate_retriage("bare", apply=True)
    assert got["moved"] == [] and got["no_triage"] == ["D1"], got
    assert tr.load("bare")["decisions"] == bare["decisions"]

    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
    r = cli("migrate-retriage", cwd=tmp_path, env=env)
    assert r.returncode == 0, r.stderr
    assert "bare" in r.stdout and "dry run" in r.stdout


def _size_bound_record(tmp_path, monkeypatch, task_id):
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("HARNESS_TASK_RECORD_BLOCK_BYTES", raising=False)
    tr = load()
    tr.open_record(task_id, "size-session", "Size")
    return tr


def test_a_string_past_the_block_is_refused_naming_its_field(tmp_path, monkeypatch):
    tr = _size_bound_record(tmp_path, monkeypatch, "dump")
    tr.add_item("dump", "requirement", "kept")
    try:
        tr.add_item("dump", "requirement", "x" * (tr.BLOCK_BYTES + 1))
        refusal = None
    except tr.RecordTooLarge as exc:
        refusal = str(exc)
    assert refusal and "requirements" in refusal, refusal
    assert tr.load("dump")["requirements"] == ["kept"]


def test_a_record_grows_by_rows_without_a_total_cap(tmp_path, monkeypatch):
    tr = _size_bound_record(tmp_path, monkeypatch, "long")
    for i in range(100):
        tr.add_item("long", "decision", "decision %d " % i + "y" * 900)
    assert len(tr.load("long")["decisions"]) == 100


def test_a_stored_long_string_does_not_block_later_writes(tmp_path, monkeypatch):
    tr = _size_bound_record(tmp_path, monkeypatch, "legacy")
    path = tr.path_for("legacy")
    with open(path, encoding="utf-8") as fh:
        rec = json.load(fh)
    rec["requirements"] = ["x" * (tr.BLOCK_BYTES * 2)]
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(rec, fh)
    tr.add_item("legacy", "decision", "short")
    assert [d["text"] for d in tr.load("legacy")["decisions"]] == ["short"]


TASK_SID = "76ed7baa-8baf-4db4-b89f-6f971ca2d5c0"


def task_for_checks():
    """`task_for` resolves an explicit id, the opt-out, or the session's active record; `acceptance_text`
    renders that record's requirements and exclusions for a brief."""
    tr = load()
    saved = {k: os.environ.get(k) for k in ("HARNESS_TASK_RECORD_DIR", "CLAUDE_CODE_SESSION_ID")}
    with tempfile.TemporaryDirectory() as fixture:
        os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(fixture, "tasks")
        os.environ["CLAUDE_CODE_SESSION_ID"] = TASK_SID
        try:
            tr.open_record("hsr", TASK_SID, "carry the record")
            tr.add_item("hsr", "requirement", "ships the carry")
            tr.add_item("hsr", "exclusion", "no new guard")
            check("task_for: no id resolves the env session's active record", tr.task_for(None) == "hsr",
                  tr.task_for(None))
            check("task_for: a session argument picks that session's record",
                  tr.task_for(None, session=TASK_SID[:8]) == "hsr")
            check("task_for: a session with no record resolves no task",
                  tr.task_for(None, session="00000000-0000") is None)
            check("task_for: an explicit id wins over the active record", tr.task_for("other") == "other")
            check("task_for: False opts out", tr.task_for(False) is None)
            text = tr.acceptance_text("hsr")
            check("acceptance_text: heads the section with the task id", "## Acceptance test (task hsr)" in text, text)
            check("acceptance_text: lists each requirement and exclusion",
                  "- Requirement: ships the carry" in text and "- Exclusion: no new guard" in text, text)
            try:
                tr.acceptance_text("no-such-task")
                refused = False
            except tr.RecordMissing:
                refused = True
            check("acceptance_text: a missing record raises RecordMissing", refused)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def rebind_checks():
    """A session that writes a record is driving it: any write binds the record to the writer's
    CLAUDE_CODE_SESSION_ID, so a picked-up drive's record comes back at the new session's compactions."""
    tr = load()
    saved = {k: os.environ.get(k) for k in ("HARNESS_TASK_RECORD_DIR", "CLAUDE_CODE_SESSION_ID")}
    old_sid, new_sid = "aaaaaaaa-0000-0000-0000-000000000001", "bbbbbbbb-0000-0000-0000-000000000002"
    with tempfile.TemporaryDirectory() as fixture:
        os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(fixture, "tasks")
        try:
            os.environ["CLAUDE_CODE_SESSION_ID"] = old_sid
            tr.open_record("drive", old_sid, "a drive picked up by a new session")
            os.environ["CLAUDE_CODE_SESSION_ID"] = new_sid
            tr.set_fields("drive", next_action="continue")
            got = tr.active(new_sid)
            check("rebind: a set from a new session makes the record that session's active one",
                  bool(got) and got.get("task_id") == "drive", got)
            check("rebind: the old session no longer holds it", tr.active(old_sid) is None)
            os.environ["CLAUDE_CODE_SESSION_ID"] = old_sid
            tr.add_item("drive", "requirement", "the old session writes again")
            check("rebind: an add binds too", (tr.active(old_sid) or {}).get("task_id") == "drive")
            os.environ.pop("CLAUDE_CODE_SESSION_ID")
            tr.set_fields("drive", next_action="no session in env")
            check("rebind: a write with no session id keeps the binding",
                  (tr.active(old_sid) or {}).get("task_id") == "drive")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def test_nested_root_worktree_reads_the_main_nested_store(fixture, fake):
    """A harness root below the git toplevel (a nested `template/`) keeps that segment in the main checkout's
    store: a linked worktree reads there, not at the toplevel's own `.claude/logs/tasks`."""
    from pathlib import Path
    fake.delenv("HARNESS_TASK_RECORD_DIR", raising=False)
    tr = load()
    repo = Path(fixture) / "repo"
    repo.mkdir()

    def git(*args):
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise AssertionError(done.stderr)

    git("init", "-q")
    git("config", "user.name", "proof")
    git("config", "user.email", "proof@example.test")
    (repo / "nested" / ".claude").mkdir(parents=True)
    (repo / "nested" / ".claude" / "probe.txt").write_text("probe\n", encoding="utf-8")
    git("add", "nested/.claude/probe.txt")
    git("commit", "-qm", "base")
    worktree = Path(fixture) / "wt"
    git("worktree", "add", "-q", "--detach", str(worktree))
    assert Path(tr.record_dir(str(worktree / "nested"))) == repo / "nested" / ".claude" / "logs" / "tasks"


def main():
    import io
    from contextlib import redirect_stdout
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    for case in (test_optional_kind_cli, test_migrate_retriage_moves_legacy_rows_to_history, test_rigor_cli, test_mode_cli, test_condition_command_args,
                 test_condition_quote_restores_git_bash_path_rewrite,
                 test_condition_command_args_refuses_non_owner,
                 test_spend_condition_binds_the_verified_turn_not_a_later_paste,
                 test_nested_root_worktree_reads_the_main_nested_store):
        with tempfile.TemporaryDirectory() as fixture, patch.dict(os.environ):
            try:
                case(Path(fixture), SimpleNamespace(
                    setenv=lambda k, v: os.environ.__setitem__(k, v),
                    delenv=lambda k, raising=False: os.environ.pop(k, None)))
                check(case.__name__, True)
            except Exception as exc:
                check(case.__name__, False, repr(exc))
    root = tempfile.mkdtemp(prefix="task_record_")
    os.environ["HARNESS_TASK_RECORD_DIR"] = root
    ledger = os.path.join(root, "review_ledger.jsonl")
    os.environ["HARNESS_REVIEW_LEDGER"] = ledger
    try:
        tr = load()
    except Exception as exc:
        check("tools/task_record.py imports", False, repr(exc))
        print("\n%d failure(s)" % len(FAILURES))
        return 1
    check("tools/task_record.py imports", True)

    with tempfile.TemporaryDirectory(prefix="accepted_executor_") as repo:
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.name", "proof"], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.email", "proof@example.test"], check=True)
        subject = os.path.join(repo, "subject.txt")
        with open(subject, "w", encoding="utf-8") as fh:
            fh.write("base\n")
        subprocess.run(["git", "-C", repo, "add", "subject.txt"], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-qm", "base"], check=True)
        base = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD:subject.txt"], text=True).strip()
        env = dict(os.environ, CLAUDE_PROJECT_DIR=repo)
        cli("open", "executor", "--session", "s1", "--title", "tracer", cwd=repo, env=env)
        launched = cli("job", "executor", "--run", "run.record.json", "--label", "exec", "--source", "sidecar",
                       "--state", "launched", "--subject", "subject.txt", cwd=repo, env=env)
        check("dispatch captures subject bases", launched.returncode == 0, launched.stderr)
        cli("job", "executor", "--run", "run.record.json", "--label", "exec", "--source", "sidecar",
            "--state", "done", cwd=repo, env=env)
        with open(subject, "w", encoding="utf-8") as fh:
            fh.write("accepted\n")
        accepted = cli("job", "executor", "--run", "run.record.json", "--label", "exec", "--source", "sidecar",
                       "--state", "accepted", "--role", "executor", "--subject", "subject.txt", cwd=repo, env=env)
        check("archive acceptance stores role and retained dispatch base", accepted.returncode == 0
              and json.loads(accepted.stdout).get("baseFiles") == {"subject.txt": base}, accepted.stderr)
        jobs = tr.all_jobs("executor")
        check("launched done accepted has one effective archived job", len(jobs) == 1
              and jobs[0].get("role") == "executor" and jobs[0].get("files", {}).get("subject.txt") != base, jobs)
        actor = os.path.join(repo, "missing-attestation.json")
        with open(actor, "w", encoding="utf-8") as fh:
            json.dump({"transport": "codex", "modelVersion": "gpt-6.1-sol", "servedModel": "client"}, fh)
        missing = cli("job", "executor", "--run", actor, "--label", "missing", "--source", "sidecar",
                      "--state", "accepted", "--role", "executor", "--subject", "subject.txt", cwd=repo, env=env)
        check("an accepted proxy job without attestation retains unknown actor", missing.returncode == 0
              and not json.loads(missing.stdout).get("modelObserved"), missing.stderr)
        with open(actor, "w", encoding="utf-8") as fh:
            json.dump([], fh)
        malformed = cli("job", "executor", "--run", actor, "--label", "malformed", "--source", "sidecar",
                        "--state", "accepted", "--role", "executor", "--subject", "subject.txt", cwd=repo, env=env)
        check("a malformed runtime record retains unknown actor rather than crashing", malformed.returncode == 0
              and not json.loads(malformed.stdout).get("modelObserved"), malformed.stderr)
        with open(subject, "w", encoding="utf-8") as fh:
            fh.write("staged\n")
        subprocess.run(["git", "-C", repo, "add", "subject.txt"], check=True)
        staged = subprocess.check_output(["git", "-C", repo, "rev-parse", ":subject.txt"], text=True).strip()
        with open(subject, "w", encoding="utf-8") as fh:
            fh.write("peer disk\n")
        indexed = cli("job", "executor", "--run", "index", "--label", "index", "--source", "workflow",
                      "--state", "accepted", "--role", "executor", "--subject", "subject.txt", cwd=repo, env=env)
        check("acceptance binds the staged blob rather than peer disk bytes", indexed.returncode == 0
              and json.loads(indexed.stdout).get("files") == {"subject.txt": staged}, indexed.stderr)
        subprocess.run(["git", "-C", repo, "rm", "-qf", "subject.txt"], check=True)
        deleted = cli("job", "executor", "--run", "delete", "--label", "delete", "--source", "workflow",
                     "--state", "accepted", "--role", "executor", "--subject", "subject.txt", cwd=repo, env=env)
        check("acceptance stores a staged deletion as null", deleted.returncode == 0
              and json.loads(deleted.stdout).get("files") == {"subject.txt": None}, deleted.stderr)
        absent = cli("job", "executor", "--run", "absent", "--label", "absent", "--source", "workflow",
                    "--state", "accepted", "--role", "executor", "--subject", "never-present.txt", cwd=repo, env=env)
        check("acceptance refuses a neither-present-nor-tracked subject", absent.returncode != 0
              and absent.stderr.strip(), absent.stderr)

    with tempfile.TemporaryDirectory(prefix="lineage_roles_") as repo:
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.name", "proof"], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.email", "proof@example.test"], check=True)
        from pathlib import Path
        from unittest.mock import patch
        import review_ledger
        Path(repo, "subject.txt").write_text("base\n", encoding="utf-8")
        Path(repo, "design.txt").write_text("design\n", encoding="utf-8")
        subprocess.run(["git", "-C", repo, "add", "."], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-qm", "base"], check=True)
        projects = Path(repo, "projects", "project")
        projects.mkdir(parents=True)
        (projects / "inline-author.jsonl").write_text(json.dumps({"type": "assistant",
            "message": {"model": "claude-opus-5-5"}}) + "\n", encoding="utf-8")
        import _logins
        with patch.dict(os.environ, CLAUDE_PROJECT_DIR=repo, CLAUDE_CODE_SESSION_ID="inline-author"), \
                patch.object(_logins, "session_projects_dir", return_value=str(projects.parent)):
            tr.open_record("roles", "inline-author", "role chain")
            tr.add_job("roles", "inline-author", "design", "session", "launched", subject=["subject.txt"])
            Path(repo, "subject.txt").write_text("draft\n", encoding="utf-8")
            import review_snapshot
            readers, real_reader = [], review_snapshot._batch_process

            def reader(root):
                readers.append(root)
                return real_reader(root)
            with patch.object(review_snapshot, "_batch_process", reader):
                architect = tr.add_job("roles", "inline-author", "design", "session", "accepted",
                                      role="architect", subject=["subject.txt"])
            check("one job's subject reads (HEAD, its blobs' types) share one object reader", len(readers) == 1,
                  readers)
            check("inline architect has a transcript-observed actor", architect.get("modelObserved") is True
                  and architect.get("identityBasis") == "sessionTranscript", architect)
            try:
                tr.add_job("roles", "other-session", "fake", "session", "accepted", role="architect",
                           subject=["subject.txt"])
                check("inline authorship refuses another session", False)
            except KeyError:
                check("inline authorship refuses another session", True)
            try:
                reviewed = review_ledger.Ctx(Path(repo), "HEAD").hash_files(["subject.txt"])
                fold = tr.add_job("roles", "fold-record", "fold", "workflow", "accepted", role="fold",
                                  subject=["subject.txt"], base_files=reviewed, inputs=["design.txt"])
                check("checked fold keeps reviewed base and hashed inputs", fold.get("baseFiles") == reviewed
                      and fold.get("inputFiles", {}).get("design.txt") == review_ledger.Ctx(Path(repo), "HEAD").hash("design.txt"), fold)
            except TypeError as exc:
                check("checked fold keeps reviewed base and hashed inputs", False, str(exc))
            d = tr.add_item("roles", "decision", "accepted recommendation", evidence=[str(Path(repo, "design.txt"))])
            tr._mutate("roles", lambda state: state.setdefault("archived", []).append(state["decisions"].pop()))
            archived = [r for r in tr.archived_rows("roles") if r.get("kind") == "decision"]
            check("archive preserves decision evidence for lineage joins", archived[0].get("evidence") == d["evidence"], archived)
            check("all decisions deduplicate archive references", len(tr.all_decisions("roles")) == 1)
            with patch.object(review_ledger, "_journal_source", return_value=({}, {}, {},
                    {"fold": {"served_model": "gpt-6.1-sol"}}, {})):
                native = tr.add_job("roles", "native-fold", "fold", "workflow", "accepted", role="fold",
                                    subject=["subject.txt"])
            check("native accepted actor comes from its runtime row", native.get("model") == "gpt-6.1-sol"
                  and native.get("modelObserved") is True and native.get("identityBasis") == "workflowTranscript", native)
            lineage = review_ledger.subject_lineage(Path(repo), "roles", "plan:subject.txt", ["subject.txt"], "plan-check")
            check("inline architect joins the accepted blob chain", any(r.get("role") == "architect"
                  and r.get("group") == "anthropic" for r in lineage["primary"]), lineage)
            runtime = Path(repo, "legacy.record.json")
            runtime.write_text(json.dumps({"transport": "anthropic", "modelVersion": "claude-opus-5-5"}), encoding="utf-8")
            tr.add_job("roles", str(runtime), "legacy", "sidecar", "done")
            before = review_ledger.subject_lineage(Path(repo), "roles", "plan:subject.txt", ["subject.txt"], "design")
            backfill = tr.add_job("roles", str(runtime), "legacy", "sidecar", "accepted", role="architect", subject=["subject.txt"])
            after = review_ledger.subject_lineage(Path(repo), "roles", "plan:subject.txt", ["subject.txt"], "design")
            check("legacy backfill needs explicit role revision and runtime evidence", any("legacy" in r["reason"]
                  for r in before["unknown"]) and not any(r.get("run") == str(runtime) for r in after["unknown"])
                  and backfill.get("modelObserved") is True, (before, after))
            input_cli = cli("job", "roles", "--run", str(runtime), "--label", "input-cli", "--source", "sidecar",
                            "--state", "accepted", "--role", "drafter", "--subject", "subject.txt",
                            "--input", "design.txt", cwd=repo,
                            env=dict(os.environ, CLAUDE_PROJECT_DIR=repo))
            check("job CLI stores inherited input blobs through the hashing owner", input_cli.returncode == 0
                  and json.loads(input_cli.stdout).get("inputFiles") == {"design.txt": review_ledger.Ctx(Path(repo), "HEAD").hash("design.txt")},
                  input_cli.stderr)
            jobs = tr.all_jobs("roles")
            check("adopted architect survives archive with role actor and hashes", any(j.get("role") == "architect"
                  and j.get("model") == "claude-opus-5-5" and j.get("files") == architect["files"] for j in jobs), jobs)

    rec = tr.open_record("s1-drive", session_id="s1", title="Drive")
    check("open writes a record with every field present", all(k in rec for k in (
        "task_id", "session_id", "title", "opened", "updated", "requirements", "exclusions", "decisions", "scope",
        "phase", "active_jobs", "accepted_artifacts", "next_action")), sorted(rec))
    tr.set_fields("s1-drive", phase="build", next_action="run proofs")
    check("set updates phase and next action", tr.load("s1-drive")["phase"] == "build"
          and tr.load("s1-drive")["next_action"] == "run proofs")

    evidence = os.path.join(root, "evidence.txt")
    with open(evidence, "w", encoding="utf-8") as fh:
        fh.write("v1\n")
    d = tr.add_item("s1-drive", "decision", "keep the hook", evidence=[evidence])
    check("a decision gets an id and hashed evidence", d["id"] == "D1" and d["evidence"][0]["sha256"]
          and d["evidence"][0]["path"] == evidence, d)
    tr.add_item("s1-drive", "requirement", "no push")
    tr.add_item("s1-drive", "exclusion", "no .cs edits")
    tr.add_job("s1-drive", run_id="wf_1", label="review:a", source="workflow", state="running")
    check("a job row lands", tr.load("s1-drive")["active_jobs"][0]["run_id"] == "wf_1")
    # A sidecar record named relative to another directory, then by its longer path, is one job.
    tr.add_job("s1-drive", run_id="side/m1.record.json", label="m1", source="sidecar", state="running")
    tr.add_job("s1-drive", run_id=".claude/scratch/x/exec\\side/m1.record.json", label="m1", source="sidecar",
               state="done")
    m1 = [j for j in tr.all_jobs("s1-drive") if j.get("label") == "m1"]
    check("a path-suffix run id with the same label updates the one job row",
          len(m1) == 1 and m1[0]["state"] == "done", m1)
    tr.add_job("s1-drive", run_id="other/m1.record.json", label="m1", source="sidecar", state="running")
    check("a different path with the same basename and label is a second job",
          len([j for j in tr.all_jobs("s1-drive") if j.get("label") == "m1"]) == 2)

    # A superseding decision moves the decision it replaces out of the live record into the archive file.
    old = tr.add_item("s1-drive", "decision", "first ruling")
    new = tr.add_item("s1-drive", "decision", "corrected ruling", supersedes=[old["id"]])
    live = [d["id"] for d in tr.load("s1-drive")["decisions"]]
    archived = [r for r in tr.archived_rows("s1-drive") if r.get("id") == old["id"]]
    check("--supersedes moves the old decision to the archive with the id that replaced it",
          old["id"] not in live and new["id"] in live and archived and archived[0].get("supersededBy") == new["id"],
          (live, archived))
    check("an archived decision still resolves by id",
          {d["id"]: d["text"] for d in tr.all_decisions("s1-drive")}.get(old["id"]) == "first ruling")
    try:
        tr.add_item("s1-drive", "decision", "replaces nothing", supersedes=["D999"])
        check("--supersedes of an unknown live decision is refused", False, "no refusal")
    except KeyError as exc:
        check("--supersedes of an unknown live decision is refused", "D999" in str(exc), str(exc))
    check("the refused supersede wrote nothing", "replaces nothing" not in [d["text"] for d in tr.load("s1-drive")["decisions"]])
    earlier = tr.add_item("s1-drive", "decision", "ruling recorded before its correction")
    later = tr.add_item("s1-drive", "decision", "the correction, recorded first")
    tr.supersede("s1-drive", earlier["id"], by=later["id"])
    moved = [r for r in tr.archived_rows("s1-drive") if r.get("id") == earlier["id"]]
    check("supersede moves an existing decision to the archive under a live replacement",
          earlier["id"] not in [d["id"] for d in tr.load("s1-drive")["decisions"]]
          and moved and moved[0].get("supersededBy") == later["id"], moved)
    try:
        tr.supersede("s1-drive", later["id"], by="D998")
        check("supersede by a decision that is not live is refused", False, "no refusal")
    except KeyError as exc:
        check("supersede by a decision that is not live is refused", "D998" in str(exc), str(exc))
    try:
        tr.supersede("s1-drive", later["id"], by=later["id"])
        check("supersede of a decision by itself is refused", False, "no refusal")
    except KeyError as exc:
        check("supersede of a decision by itself is refused", later["id"] in str(exc), str(exc))
    check("the self-supersede refusal left the decision live",
          later["id"] in [d["id"] for d in tr.load("s1-drive")["decisions"]])

    for rerun in (False, True):
        rows = {r["id"]: r for r in tr.check_record("s1-drive", rerun=rerun)}
        check(f"check reports no premise verdict for hashes or no evidence (rerun={rerun})",
              all(rows[k]["status"] == "UNCHECKED" for k in (d["id"], new["id"])), rows)
    projected = {d["id"]: d for d in tr.all_decisions("s1-drive")}
    check("audit and lineage reads do not turn an archived empty decision into evidence",
          projected[old["id"]].get("premise_check") == "UNCHECKED")
    with open(evidence, "w", encoding="utf-8") as fh:
        fh.write("v2\n")
    rows = tr.check_record("s1-drive")
    check("a changed evidence file reads STALE", any(r["status"] == "STALE" for r in rows), rows)
    os.remove(evidence)
    rows = tr.check_record("s1-drive")
    check("a removed evidence file reads MISSING", any(r["status"] == "MISSING" for r in rows), rows)
    # A legacy record's `archived` list and its finished jobs leave the record on the next write.
    tr.open_record("s1-legacy", session_id="s1l", title="Legacy")
    path = os.path.join(root, "s1-legacy.json")
    legacy = json.load(open(path, encoding="utf-8"))
    legacy["archived"] = [{"id": "D%d" % i, "text": "x" * 900, "at": "t"} for i in range(1, 30)]
    legacy["verification"] = [{"check": "proof", "result": "pass", "evidence": [], "at": "t"}]
    legacy["active_jobs"] = [{"run_id": "r%d" % i, "label": "j", "source": "workflow", "state": "done", "at": "t"}
                             for i in range(40)] + [{"run_id": "live", "label": "j", "source": "workflow",
                                                     "state": "running", "at": "t"}]
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(legacy, fh)
    tr.set_fields("s1-legacy", phase="P2")
    after = tr.load("s1-legacy")
    side = os.path.join(root, "s1-legacy.archive.jsonl")
    side_rows = [json.loads(l) for l in open(side, encoding="utf-8")] if os.path.exists(side) else []
    check("the next write moves a legacy archived list to the archive file",
          "archived" not in after and sum(r.get("kind") == "decision" for r in side_rows) == 29,
          (list(after), len(side_rows)))
    check("the next write moves finished jobs to the archive file and keeps running ones",
          [j["run_id"] for j in after["active_jobs"]] == ["live"]
          and sum(r.get("kind") == "job" for r in side_rows) == 40, after["active_jobs"])
    check("a new decision id skips ids held only in the archive file",
          tr.add_item("s1-legacy", "decision", "fresh")["id"] == "D30")
    check("a legacy record's verification rows still load, check and render",
          tr.check_record("s1-legacy") is not None and tr.render_block("s1-legacy").startswith("[task-record]"))

    # usage errors surface as KeyError (the CLI's REFUSED path), never as a substitute OSError
    try:
        tr.add_item("never-opened", "requirement", "x")
        check("a mutator on a record that was never opened raises KeyError naming the task", False, "no error")
    except KeyError as exc:
        check("a mutator on a record that was never opened raises KeyError naming the task",
              "never-opened" in str(exc), str(exc))
    except Exception as exc:  # noqa: BLE001
        check("a mutator on a record that was never opened raises KeyError naming the task", False, repr(exc))
    r = cli("add", "never-opened", "requirement", "x", cwd=root)
    check("the CLI reports a usage error as REFUSED with exit 1, not a traceback",
          r.returncode == 1 and r.stderr.startswith("REFUSED:") and "Traceback" not in r.stderr,
          (r.returncode, r.stderr[:200]))

    tr.open_record("s1-later", session_id="s1", title="Later")
    check("active picks the newest record of the session", tr.active("s1")["task_id"] == "s1-later")
    check("active is None for an unknown session", tr.active("nope") is None)
    # A record opened with the 8-char sid the hooks print must re-inject for the full session id the
    # compaction hook passes, and the reverse (2026-09-22: bench-ready-0922 opened as `fd4ff546`
    # was reported as "No task record" after compaction).
    full = "fd4ff546-999d-4ad3-add7-12dfa2498b7c"
    tr.open_record("sid8-drive", session_id=full[:8], title="Opened with sid8")
    got = tr.active(full)
    check("a record opened with the 8-char sid is active for the full session id",
          bool(got) and got["task_id"] == "sid8-drive", got and got.get("task_id"))
    other = "0a1b2c3d-1111-2222-3333-444455556666"
    tr.open_record("full-drive", session_id=other, title="Opened with the full id")
    got = tr.active(other[:8])
    check("a record opened with the full session id is active for its 8-char sid",
          bool(got) and got["task_id"] == "full-drive", got and got.get("task_id"))
    check("a 7-char prefix matches no session", tr.active(full[:7]) is None)

    # bounded block: requirements and exclusions whole, decisions water-filled, omissions named
    tr.open_record("s1-block", session_id="s1b", title="Block")
    for i in range(3):
        tr.add_item("s1-block", "requirement", "requirement %d" % i)
    for i in range(18):
        tr.add_item("s1-block", "decision", "decision %d " % i + "y" * 60)
    blk = tr.render_block("s1-block", max_bytes=700)
    check("the block fits its byte cap", len(blk.encode("utf-8")) <= 700, len(blk.encode("utf-8")))
    check("requirements stay whole in a tight block", all(("requirement %d" % i) in blk for i in range(3)), blk)
    check("omitted decisions are named with the show command", "omitted" in blk and "task_record.py show s1-block" in blk, blk)
    check("an empty session renders no block", tr.render_block("missing-task", max_bytes=700) == "")
    # The 30-compaction audit (2026-10-01): a resumed session re-searched for the design doc, plan and
    # worklog item a task reads. The record's scope files ride in its block.
    tr.open_record("s1-files", session_id="s1f", title="Files")
    tr.set_fields("s1-files", files=["vault:Claude/Meta/DOC-MARKER.md", ".claude/plans/PLAN-MARKER.md"])
    fblk = tr.render_block("s1-files", max_bytes=700)
    check("a record's scope files ride in its block", "DOC-MARKER" in fblk and "PLAN-MARKER" in fblk, fblk)
    check("a record without files renders no files line", "files:" not in tr.render_block("s1-block", max_bytes=700))

    # CLI round trip and locking under concurrent writers
    r = cli("open", "c-1", "--session", "c", "--title", "CLI", cwd=root)
    r2 = cli("show", "c-1", cwd=root)
    check("CLI open then show round-trips", r.returncode == 0 and r2.returncode == 0
          and json.loads(r2.stdout)["task_id"] == "c-1", (r.stderr, r2.stdout[:200]))
    tr.open_record("t-lock", session_id="l", title="Lock")
    with multiprocessing.Pool(4) as pool:
        pool.map(worker, [(root, i) for i in range(12)])
    check("12 concurrent adds through the lock all survive", len(tr.load("t-lock")["requirements"]) == 12,
          len(tr.load("t-lock")["requirements"]))

    # triage: six fields plus the registry-derived block, refused when lowered, rebound per session
    proj = os.path.join(root, "proj")
    skill = os.path.join(proj, ".claude", "skills", "project_subsystems")
    os.makedirs(skill)
    with open(os.path.join(skill, "adaptation.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"sensitivity_tags": [
            {"id": "guard", "paths": ["hooks/**"], "sets": {"reach": "shared", "oracle": "new-test"}, "source": "t:1"},
            {"id": "wire", "paths": ["**/*.tscn"], "hunk": "^\\[node", "sets": {"oracle": "runtime"},
             "probe": "launch it", "source": "t:2"}]}, fh)

    def tri_env(session):
        return dict(os.environ, CLAUDE_PROJECT_DIR=proj, CLAUDE_CODE_SESSION_ID=session)

    def triage_cli(task, session, reach="shared", oracle="gate+new-test", size="one-context",
                   paths=("hooks/a.py", "a.tscn"), extra=()):
        return cli("triage", task, "--reach", reach, "--reversibility", "clean", "--design", "settled",
                   "--grounding", "verified", "--oracle", oracle, "--size", size, "--paths", *paths, *extra,
                   cwd=root, env=tri_env(session))

    def for_session(session):
        return tr.triage_for_session(session)

    def stored(name):
        return (((tr.load("tri-1") or {}).get("triage") or {}).get("fields") or {}).get(name)

    tr.open_record("tri-1", session_id="sess-one-aaaa", title="Triage")
    r = triage_cli("tri-1", "sess-one-aaaa", extra=("--outward", "edit the PR body"))
    got = (tr.load("tri-1") or {}).get("triage") or {}
    check("triage stores the six fields", r.returncode == 0 and got.get("fields", {}).get("reach") == "shared"
          and got["fields"].get("size") == "one-context"
          and sorted(got["fields"].get("oracle", [])) == ["gate", "new-test"]
          and got["fields"].get("reversibility") == "clean", (r.stderr, got))
    derived = got.get("derived") or {}
    check("triage stores the derived block: reach, oracle and the matches, a conditional one marked",
          derived.get("reach") == "shared" and derived.get("oracle") == ["new-test"]
          and any(m.get("tag") == "guard" and not m.get("conditional") for m in derived.get("matches", []))
          and any(m.get("tag") == "wire" and m.get("conditional") for m in derived.get("matches", [])), derived)
    check("triage stores the planned paths, the outward actions and a stamp",
          got.get("paths") == ["hooks/a.py", "a.tscn"] and got.get("outward") == ["edit the PR body"]
          and got.get("at"), got)
    r = triage_cli("tri-1", "sess-one-aaaa", reach="local")
    check("a recorded reach below the derived reach is refused, naming field and tag",
          r.returncode == 1 and "reach" in r.stderr and "guard" in r.stderr and "Traceback" not in r.stderr, r.stderr)
    r = triage_cli("tri-1", "sess-one-aaaa", oracle="gate", extra=("--reason", "x"))
    check("an oracle set missing a derived value is refused, naming the value and the tag",
          r.returncode == 1 and "new-test" in r.stderr and "guard" in r.stderr, r.stderr)
    check("a refused triage leaves the stored fields unchanged",
          stored("reach") == "shared")
    r = triage_cli("tri-1", "sess-one-aaaa", size="milestones")
    check("a re-triage without --reason exits non-zero and changes nothing",
          r.returncode != 0 and stored("size") == "one-context",
          (r.returncode, r.stderr))
    r = triage_cli("tri-1", "sess-one-aaaa", size="milestones", extra=("--reason", "the diff grew"))
    hist = ((tr.load("tri-1") or {}).get("triage") or {}).get("history") or []
    check("a re-triage records the field, old, new and reason in the triage history",
          r.returncode == 0 and [(h.get("field"), h.get("before"), h.get("after"), h.get("reason")) for h in hist]
          == [("size", "one-context", "milestones", "the diff grew")], (r.stderr, hist))
    rows = tr.check_record("tri-1")
    check("a re-triage writes no decision, so check leaves every row fresh",
          not tr.load("tri-1").get("decisions") and all(r["status"] == "fresh" for r in rows), rows)
    check("the re-triage stored the new field", stored("size") == "milestones")
    check("triage_for_session returns the fields of the session's record",
          (for_session("sess-one-aaaa") or {}).get("reach") == "shared",
          for_session("sess-one-aaaa"))
    r = triage_cli("tri-1", "sess-two-bbbb", size="milestones", extra=("--reason", "resumed in a new session"))
    check("a triage from a second session rebinds the record to it",
          r.returncode == 0 and (tr.load("tri-1") or {}).get("session_id") == "sess-two-bbbb"
          and (for_session("sess-two-bbbb") or {}).get("size") == "milestones"
          and for_session("sess-one-aaaa") is None, (r.stderr, tr.load("tri-1").get("session_id")))
    tr.open_record("tri-none", session_id="sess-three-cccc", title="No triage")
    check("triage_for_session is None when the session's record holds no triage",
          for_session("sess-three-cccc") is None and for_session("nobody") is None)
    blk = tr.render_block("tri-1")
    lines = [l for l in blk.splitlines() if l.startswith("triage:")]
    check("block prints one triage: line with the six values", len(lines) == 1 and all(
        k in lines[0] for k in ("reach=shared", "reversibility=clean", "design=settled", "grounding=verified",
                                "oracle=gate+new-test", "size=milestones")), blk)
    tr.open_record("tri-empty", session_id="empty-oracle", title="Empty oracle")
    r = triage_cli("tri-empty", "empty-oracle", reach="local", oracle="none", paths=("notes.txt",))
    check("task preview prints oracle=none for an empty oracle",
          r.returncode == 0 and "oracle=none" in tr.render_block("tri-empty"), (r.stderr, tr.render_block("tri-empty")))
    r = triage_cli("tri-empty", "empty-oracle", reach="local", oracle="gate", paths=("notes.txt",),
                   extra=("--reason", "add gate"))
    check("re-triage names the empty oracle as none",
          r.returncode == 0 and any(h["field"] == "oracle" and h["before"] == "none" and h["after"] == "gate"
                                    for h in tr.load("tri-empty")["triage"]["history"]), r.stderr)

    tr.open_record("tri-retired", session_id="sess-four-dddd", title="Retired size")
    r = triage_cli("tri-retired", "sess-four-dddd", size="multi-part")
    got_size = (((tr.load("tri-retired") or {}).get("triage") or {}).get("fields") or {}).get("size")
    check("a retired --size value records as its replacement, the reading triage.py gives old trailers",
          r.returncode == 0 and got_size == "milestones", (r.returncode, r.stderr[-300:], got_size))
    tr.open_record("tri-nopaths", session_id="sess-one-aaaa", title="No paths")
    r = cli("triage", "tri-nopaths", "--reach", "local", "--reversibility", "clean", "--design", "settled",
            "--grounding", "verified", "--oracle", "gate", "--size", "one-context", cwd=root, env=tri_env("sess-one-aaaa"))
    check("a triage with no --paths is refused, not recorded against an empty floor",
          r.returncode == 1 and r.stderr.startswith("REFUSED:") and "paths" in r.stderr
          and not (tr.load("tri-nopaths") or {}).get("triage"), (r.returncode, r.stderr))
    try:
        tr.record_triage("tri-1", {"reach": "shared", "reversibility": "clean", "design": "settled",
                                   "grounding": "verified", "oracle": ["gate", "new-test"], "size": "milestones"},
                         ["hooks/a.py"])
        kind = "no error"
    except tr.TriageRefused:
        kind = "TriageRefused"
    except KeyError:
        kind = "KeyError"
    check("a re-triage without a reason raises TriageRefused, not KeyError", kind == "TriageRefused", kind)
    r = triage_cli("tri-1", "sess-one-aaaa", reach="local")
    check("the floor refusal says the derived floor, not the previous record",
          "below the derived" in r.stderr, r.stderr)
    r = triage_cli("never-opened", "sess-one-aaaa")
    check("triage on a task never opened is refused, not a traceback",
          r.returncode == 1 and r.stderr.startswith("REFUSED:") and "Traceback" not in r.stderr, r.stderr)

    # conditions: an owner deadline or request, bound to the owner turn whose text holds the quote
    cfg = os.path.join(root, "cfg")
    sid = "cond-sess-0001"
    quote = "I need this by tonight"
    transcript = os.path.join(cfg, "projects", re.sub(r"[^A-Za-z0-9]", "-", proj), sid + ".jsonl")
    os.makedirs(os.path.dirname(transcript))

    def cond_env(**extra):
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_ENTRYPOINT")}
        env.update(CLAUDE_PROJECT_DIR=proj, CLAUDE_CONFIG_DIR=cfg, CLAUDE_CODE_SESSION_ID=sid, **extra)
        return env

    def plant(rows):
        with open(transcript, "w", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")

    def owner_row(uuid, text, **extra):
        return dict({"type": "user", "uuid": uuid, "message": {"role": "user", "content": text}}, **extra)

    def cond_cli(kind="urgency", q=quote, extra_env=None, task="cond-1"):
        return cli("condition", task, "--kind", kind, "--quote", q, "--effect", "review runs beside execution",
                   cwd=root, env=cond_env(**(extra_env or {})))

    def check_cli(task="cond-1"):
        return cli("check", task, cwd=root, env=cond_env())

    def stored_conditions(task="cond-1"):
        return (tr.load(task) or {}).get("conditions")

    tr.open_record("cond-1", session_id=sid, title="Conditions")
    plant([owner_row("u0", "start the work"), owner_row("u1", quote + ", please")])
    r = cond_cli()
    row = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    check("condition stores C1 with the uuid of the owner turn holding the quote",
          r.returncode == 0 and row.get("id") == "C1" and row.get("kind") == "urgency"
          and row.get("message_id") == "u1" and row.get("session_id") == sid and row.get("delegate") is False
          and row.get("effect") == "review runs beside execution" and row.get("transcript")
          and (stored_conditions() or [{}])[0].get("id") == "C1", (r.returncode, r.stdout[:300], r.stderr[:300]))
    r = check_cli()
    check("check prints a fresh condition row and exits 0",
          r.returncode == 0 and re.search(r"^fresh\s+C1\s+condition", r.stdout, re.M) is not None,
          (r.returncode, r.stdout, r.stderr[:200]))
    plant([owner_row("u0", "start the work"), owner_row("u1", quote + ", please"),
           owner_row("u2", "drop the plan check")])
    r = cond_cli(kind="request", q="drop the plan check")
    check("a later condition is C2 and binds its own turn",
          r.returncode == 0 and json.loads(r.stdout).get("id") == "C2"
          and json.loads(r.stdout).get("message_id") == "u2", (r.returncode, r.stdout[:200], r.stderr[:200]))

    ask = "Run the review beside execution?"
    plant([owner_row("u0", "start the work"),
           {"type": "user", "uuid": "a1", "message": {"role": "user", "content": [
               {"type": "tool_result", "tool_use_id": "q1", "content": 'User has answered: "%s"="Yes, beside it"' % ask}]},
            "toolUseResult": {"questions": [{"question": ask}], "answers": {ask: "Yes, beside it"}}}])
    r = cond_cli(kind="request", q="Yes, beside it")
    check("a ruling the owner made by AskUserQuestion answer is stored against the answer's turn",
          r.returncode == 0 and json.loads(r.stdout).get("message_id") == "a1", (r.returncode, r.stdout[:200], r.stderr[:200]))
    r = cond_cli(kind="request", q=ask)
    check("the assistant's question beside an answer is not the owner's words",
          r.returncode == 1 and r.stderr.startswith("REFUSED:"), (r.returncode, r.stdout[:200], r.stderr[:200]))

    tr.open_record("cond-2", session_id=sid, title="Refusals")
    for label, rows in (
            ("a sidechain row", [owner_row("s1", quote, isSidechain=True)]),
            ("a tool-result row", [{"type": "user", "uuid": "t1", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "x", "content": quote}]}}]),
            ("a cross-session envelope row", [owner_row(
                "e1", '<cross-session-message from="peer">%s</cross-session-message>' % quote)]),
            ("no row at all", [owner_row("n1", "something else")])):
        plant(rows)
        r = cond_cli(task="cond-2")
        check("condition is refused when the quote sits only in %s" % label,
              r.returncode == 1 and r.stderr.startswith("REFUSED:") and "owner turn" in r.stderr
              and not stored_conditions("cond-2"), (r.returncode, r.stderr[:200]))

    tr.open_record("cond-3", session_id=sid, title="Check statuses")
    plant([owner_row("u1", quote)])
    cond_cli(task="cond-3")
    plant([owner_row("u1", "the words changed")])
    r = check_cli("cond-3")
    check("check prints UNRESOLVED when the turn no longer holds the quote",
          r.returncode == 1 and re.search(r"^UNRESOLVED\s+C1", r.stdout, re.M) is not None, (r.returncode, r.stdout))
    plant([owner_row("u9", "another turn")])
    r = check_cli("cond-3")
    check("check prints UNRESOLVED when no row carries the stored uuid",
          r.returncode == 1 and "UNRESOLVED" in r.stdout, (r.returncode, r.stdout))
    os.remove(transcript)
    r = check_cli("cond-3")
    check("check prints MISSING when the transcript is gone",
          r.returncode == 1 and re.search(r"^MISSING\s+C1", r.stdout, re.M) is not None, (r.returncode, r.stdout))

    tr.open_record("cond-4", session_id=sid, title="Delegate")
    plant([owner_row("u1", quote)])
    r = cond_cli(task="cond-4", extra_env={"CLAUDE_CODE_SIDECAR": "1"})
    check("a delegate's condition is stored with delegate true, not refused",
          r.returncode == 0 and json.loads(r.stdout).get("delegate") is True
          and (stored_conditions("cond-4") or [{}])[0].get("delegate") is True, (r.returncode, r.stderr[:200]))
    r = check_cli("cond-4")
    check("check prints DELEGATE and exits 1",
          r.returncode == 1 and re.search(r"^DELEGATE\s+C1", r.stdout, re.M) is not None, (r.returncode, r.stdout))

    tr.open_record("cond-5", session_id=sid, title="Retriage")
    plant([owner_row("u1", quote)])
    triage_cli("cond-5", sid)
    cond_cli(task="cond-5")
    r = triage_cli("cond-5", sid, size="milestones", extra=("--reason", "the diff grew"))
    kept = stored_conditions("cond-5")
    check("a re-triage keeps the recorded conditions",
          r.returncode == 0 and bool(kept) and kept[0].get("id") == "C1", (r.stderr[:200], kept))
    blk_lines = tr.render_block("cond-5").splitlines()
    idx = [i for i, line in enumerate(blk_lines) if line.startswith("triage:")]
    check("block prints the condition line right after the triage: line",
          bool(idx) and idx[0] + 1 < len(blk_lines)
          and blk_lines[idx[0] + 1] == '- condition C1 urgency: review runs beside execution (owner: "%s")' % quote,
          blk_lines)
    check("a record with no condition renders no condition line",
          "condition" not in tr.render_block("tri-1"))
    r = cond_cli(kind="deadline", task="cond-5")
    check("an unknown kind is refused by the CLI", r.returncode != 0)

    # spend conditions (the owner's lean posture): effect lean or normal, never a delegate, always an until
    tr.open_record("cond-6", session_id=sid, title="Spend")
    plant([owner_row("u1", quote)])
    spend_until = "2031-01-01T00:00:00Z"

    def spend_cli(effect="lean", until=spend_until, extra_env=None):
        args = ["condition", "cond-6", "--kind", "spend", "--quote", quote, "--effect", effect]
        if until is not None:
            args += ["--until", until]
        return cli(*args, cwd=root, env=cond_env(**(extra_env or {})))

    refusals = (
        ("an effect other than lean or normal", spend_cli(effect="fast")),
        ("a delegate's CLAUDE_CODE_SIDECAR", spend_cli(extra_env={"CLAUDE_CODE_SIDECAR": "1"})),
        ("a claude -p child's sdk-cli entrypoint", spend_cli(extra_env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})),
        ("no until", spend_cli(until=None)),
        ("an until that is not an ISO time with a zone", spend_cli(until="next tuesday")))
    for label, r in refusals:
        check("a spend condition is refused for %s" % label,
              r.returncode == 1 and r.stderr.startswith("REFUSED:") and "Traceback" not in r.stderr,
              (r.returncode, r.stderr[:200]))
    check("the refused spend conditions store nothing", not stored_conditions("cond-6"), stored_conditions("cond-6"))
    r = spend_cli()
    row = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    check("a spend condition with the owner's quote and an until stores C1 with effect lean and the until",
          r.returncode == 0 and row.get("id") == "C1" and row.get("kind") == "spend" and row.get("effect") == "lean"
          and row.get("until") == spend_until and row.get("message_id") == "u1" and row.get("delegate") is False,
          (r.returncode, r.stdout[:300], r.stderr[:200]))
    r = check_cli("cond-6")
    check("task_record check re-resolves a spend condition as fresh",
          r.returncode == 0 and re.search(r"^fresh\s+C1\s+condition", r.stdout, re.M) is not None,
          (r.returncode, r.stdout, r.stderr[:200]))

    # Decisions use the four-kind evidence contract, not an exit-code-only shell command.
    tr.open_record("ev-1", session_id=sid, title="Evidence items")
    tr.open_record("ev-empty", session_id=sid, title="No premise items")
    plant([owner_row("u1", quote)])

    def evidence_cli(*items, task="ev-1", extra=()):
        flags = [part for item in items for part in ("--evidence-item", json.dumps(item))]
        return cli("add", task, "decision", "keep the premise", *flags, *extra,
                   cwd=root, env=cond_env())

    def decision_readout(*args):
        with patch.dict(os.environ, cond_env()), io.TextIOWrapper(io.BytesIO()) as out, redirect_stdout(out):
            rc = tr.main(args)
            out.seek(0)
            return rc, out.read()

    add_rc, written = decision_readout("add", "ev-empty", "decision", "run the dependent step last")
    show_rc, shown = decision_readout("show", "ev-empty")
    row = json.loads(shown)["decisions"][0]
    check("add and show report an empty decision as unchecked, without storing a verdict",
          add_rc == show_rc == 0 and json.loads(written).get("premise_check") == row.get("premise_check") == "UNCHECKED"
          and "premise_check" not in tr.load("ev-empty")["decisions"][0])
    rc, checked = decision_readout("check", "ev-empty", "--rerun")
    check("an empty decision cannot make rerun exit clean",
          rc == 1 and checked.split()[:3] == ["UNCHECKED", "D1", "decision"], (rc, checked))

    r = evidence_cli({"owner": "the owner never said this"})
    check("a decision with an unheld owner quote is refused at add",
          r.returncode == 1 and "REFUSED:" in r.stderr and "quote-absent" in r.stderr
          and tr.load("ev-1")["decisions"] == [], (r.returncode, r.stderr))
    cited = os.path.join(root, "cited.txt")
    with open(cited, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("the full cited evidence\n")
    items = [{"owner": quote}, {"file": cited, "quote": "full cited evidence"},
             {"url": "https://example.test/source", "quote": "full cited evidence", "artifact": cited},
             {"command": "git rev-parse --is-inside-work-tree", "output": "true"}]
    subprocess.run(["git", "init", proj], capture_output=True, check=True)
    r = evidence_cli(*items)
    d = json.loads(r.stdout) if r.returncode == 0 else {}
    check("repeatable --evidence-item accepts and stores all four kinds",
          r.returncode == 0 and d.get("evidence_items") == items, (r.stderr, d))
    r = cli("check", "ev-1", "--rerun", cwd=root, env=cond_env())
    check("check --rerun verifies stored evidence items through the checker",
          r.returncode == 0 and "VERIFIED" in r.stdout, (r.stdout, r.stderr))
    subprocess.run(["git", "config", "core.bare", "true"], cwd=proj, check=True)
    r = cli("check", "ev-1", cwd=root, env=cond_env())
    check("check without --rerun does not execute a stored command item",
          r.returncode == 0 and "stored" in r.stdout, (r.stdout, r.stderr))
    r = cli("check", "ev-1", "--rerun", cwd=root, env=cond_env())
    check("check --rerun detects changed command output, not just its exit code",
          r.returncode == 1 and "UNVERIFIED" in r.stdout and "output-absent" in r.stdout,
          (r.stdout, r.stderr))
    for item in ({"url": "https://example.test/unfetched", "quote": "words"},
                 {"command": "python3 -c 'print(1)'", "output": "1"}, {"file": cited}):
        r = evidence_cli(item)
        check("unchecked or malformed evidence is refused: " + next(iter(item)),
              r.returncode == 1 and "REFUSED:" in r.stderr and "Traceback" not in r.stderr, r.stderr)
    r = cli("add", "ev-1", "decision", "bad JSON", "--evidence-item", "{bad", cwd=root, env=cond_env())
    check("malformed evidence JSON is refused without a traceback",
          r.returncode == 1 and "REFUSED:" in r.stderr and "Traceback" not in r.stderr, r.stderr)
    r = evidence_cli(extra=("--reproduction", "must-not-run"))
    check("retired --reproduction parses, refuses and prints --evidence-item replacement",
          r.returncode == 1 and "retired" in r.stderr and "--evidence-item" in r.stderr
          and "unrecognized arguments" not in r.stderr and len(tr.load("ev-1")["decisions"]) == 1,
          (r.returncode, r.stderr))
    r = cli("add", "ev-1", "requirement", "wrong kind", "--evidence-item", json.dumps(items[0]),
            cwd=root, env=cond_env())
    check("evidence items on a non-decision are refused, not silently lost",
          r.returncode == 1 and "decision" in r.stderr, r.stderr)
    legacy_path = os.path.join(root, "ev-legacy.json")
    tr.open_record("ev-legacy", session_id=sid, title="Old reproduction")
    legacy = tr.load("ev-legacy")
    legacy["decisions"] = [{"id": "D1", "text": "old", "evidence": [], "reproduction": "must-not-run"}]
    with open(legacy_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(legacy, fh)
    r = cli("check", "ev-legacy", "--rerun", cwd=root, env=cond_env())
    check("a legacy reproduction is not run and names its replacement",
          r.returncode == 1 and "--evidence-item" in r.stdout and "retired" in r.stdout
          and "Traceback" not in r.stderr, (r.stdout, r.stderr))

    # review-ledger pointer: one line when the ledger holds rows naming the task
    def ledger_rows(*rows, raw=()):
        with open(ledger, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join([json.dumps(r) for r in rows] + list(raw)) + "\n")

    def led(task, outcome):
        return {"v": 1, "id": "run:seat:m", "mandate": "tq", "outcome": outcome, "task": task}

    tr.open_record("led-1", session_id="sled", title="Ledger")
    tr.add_item("led-1", "requirement", "keep it small")
    check("no ledger file renders no review line", "review:" not in tr.render_block("led-1"))
    ledger_rows(led("other", "clean"))
    check("rows naming another task render no review line", "review:" not in tr.render_block("led-1"))
    ledger_rows(led("led-1", "clean"), led("led-1", "findings"), led("led-1", "incomplete"), led("other", "clean"),
                raw=("{not json",))
    blk = tr.render_block("led-1")
    want = "review: 3 ledger rows, 1 non-covering outcomes (review_ledger.py rows --task led-1)"
    check("a planted ledger renders one review line counting rows and non-covering rows",
          blk.splitlines().count(want) == 1, blk)
    cli_out = cli("block", "led-1", cwd=root, env=dict(os.environ)).stdout
    check("the block CLI prints the review line", want in cli_out, cli_out)
    ledger_rows(led("led-1", "clean"), led("led-1", "failed"), led("led-1", "not-reached"), led("led-1", "blocked"))
    check("failed, not-reached and blocked rows count as non-covering outcomes",
          "review: 4 ledger rows, 3 non-covering outcomes" in tr.render_block("led-1"))
    tight = tr.render_block("led-1", max_bytes=tr.BLOCK_BYTES)
    check("the block with the review line stays under BLOCK_BYTES", len(tight.encode("utf-8")) <= tr.BLOCK_BYTES,
          len(tight.encode("utf-8")))
    for i in range(18):
        tr.add_item("led-1", "decision", "decision %d " % i + "y" * 60)
    fat = tr.render_block("led-1")
    check("a record with many decisions keeps the review line and the byte cap",
          "review: 4 ledger rows" in fat and len(fat.encode("utf-8")) <= tr.BLOCK_BYTES, len(fat.encode("utf-8")))
    os.environ["HARNESS_REVIEW_LEDGER"] = root
    check("an unreadable ledger path drops the line and keeps the block", "review:" not in tr.render_block("led-1")
          and "[task-record] led-1" in tr.render_block("led-1"))
    os.environ["HARNESS_REVIEW_LEDGER"] = ledger

    tr.open_record("sl-1", session_id="s1", title="Slices")
    check("open writes an empty slices list", tr.load("sl-1").get("slices") == [])
    tr.add_slice("sl-1", "S1", "in_progress")
    tr.add_slice("sl-1", "S2", "pending")
    tr.add_slice("sl-1", "S1", "completed")
    rows = tr.load("sl-1")["slices"]
    check("a slice row upserts by id and keeps order",
          [(r["id"], r["state"]) for r in rows] == [("S1", "completed"), ("S2", "pending")], rows)
    check("the block lists each slice with its state",
          "- slice S1 completed" in tr.render_block("sl-1") and "- slice S2 pending" in tr.render_block("sl-1"))
    out = cli("slice", "sl-1", "--id", "S2", "--state", "in_progress", cwd=root, env=dict(os.environ))
    check("the slice CLI updates a row", out.returncode == 0 and tr.load("sl-1")["slices"][1]["state"] == "in_progress",
          out.stderr)
    bad = cli("slice", "sl-1", "--id", "S3", "--state", "bogus", cwd=root, env=dict(os.environ))
    check("the slice CLI refuses an unknown state", bad.returncode != 0)

    tr.open_record("adm-1", session_id="s1", title="Admissions")
    planted = dict(check="candidate-lenses", admitted=True, width="sized", rigor="normal", reach="local",
                   kind="decision", size="x" * (tr.STRING_BYTES + 200))
    refusal = None
    try:
        tr.record_admission("adm-1", planted)
    except tr.RecordTooLarge as exc:
        refusal = str(exc)
    check("an oversized admission is recorded, not refused", refusal is None, refusal)
    check("the record keeps an oversized admission field cut to ADMISSION_FIELD_CHARS",
          len(tr.load("adm-1")["admissions"][0]["size"]) == tr.ADMISSION_FIELD_CHARS)
    spill = os.path.join(root, "adm-1.admissions.jsonl")
    spilled = []
    if os.path.exists(spill):
        with open(spill, encoding="utf-8") as fh:
            spilled = [json.loads(line) for line in fh if line.strip()]
    check("the spill file holds the full oversized admission", spilled == [planted], spilled[:1])
    refused_at = []
    for i in range(300):
        try:
            tr.record_admission("adm-1", dict(check="iq-audit", admitted=bool(i % 2), width=None, rigor="normal",
                                              reach="local", kind="decision", size="one-context"))
        except tr.RecordTooLarge:
            refused_at.append(i)
    check("300 admissions are never refused", not refused_at, refused_at[:3])
    stored = tr.load("adm-1")
    check("the record keeps only the newest 20 admission summaries", len(stored["admissions"]) == 20,
          len(stored["admissions"]))
    spilled_count = sum(1 for line in open(spill, encoding="utf-8") if line.strip()) if os.path.exists(spill) else 0
    check("the spill file keeps every admission", spilled_count == 301, spilled_count)

    # one-call open: the whole record, its requirements, scope and triage land in one transaction
    repo_root = Path(__file__).resolve().parents[2]
    spec_proj = os.path.join(root, "spec_proj")
    spec_skill = os.path.join(spec_proj, ".claude", "skills", "project_subsystems")
    os.makedirs(spec_skill)
    with open(os.path.join(spec_skill, "adaptation.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"sensitivity_tags": [
            {"id": "tool", "paths": [".claude/tools/**"], "sets": {"reach": "shared", "oracle": "new-test"},
             "source": "t:3"}]}, fh)
    repo_env = dict(os.environ, CLAUDE_PROJECT_DIR=spec_proj)

    def spec_file(name, **over):
        spec = {"session": "s-spec", "title": "Spec-opened task",
                "requirements": ["ship the one-call open"], "exclusions": ["no six-call shell batch"],
                "scope": {"owner": None, "files": [".claude/tools/example.py"]},
                "triage": {"fields": {"reach": "shared", "reversibility": "clean", "design": "settled",
                                      "grounding": "verified", "oracle": ["new-test"], "size": "milestones"},
                           "paths": [".claude/tools/example.py"], "outward": []}}
        spec.update(over)
        path = os.path.join(root, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(spec, fh)
        return path

    good = spec_file("spec-good.json")
    out = cli("open", "spec-1", "--spec", good, cwd=root, env=repo_env)
    rec = tr.load("spec-1") or {}
    check("open --spec opens, records requirements, exclusions and scope in one call",
          out.returncode == 0 and rec.get("session_id") == "s-spec" and rec.get("title") == "Spec-opened task"
          and rec.get("requirements") == ["ship the one-call open"]
          and rec.get("exclusions") == ["no six-call shell batch"]
          and rec.get("scope", {}).get("files") == [".claude/tools/example.py"], out.stderr)
    tri = rec.get("triage") or {}
    check("open --spec records the triage block with its derived floor",
          tri.get("fields", {}).get("oracle") == ["new-test"] and tri.get("paths") == [".claude/tools/example.py"]
          and (tri.get("derived") or {}).get("reach") == "shared", tri)

    malformed = os.path.join(root, "spec-malformed.json")
    with open(malformed, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("{not json")
    out = cli("open", "spec-broken", "--spec", malformed, cwd=root, env=repo_env)
    check("a malformed spec is refused and writes nothing",
          out.returncode != 0 and out.stderr.strip() and tr.load("spec-broken") is None, out.stderr)
    partial = os.path.join(root, "spec-partial.json")
    with open(partial, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"session": "s", "title": "t"}, fh)
    out = cli("open", "spec-missing", "--spec", partial, cwd=root, env=repo_env)
    check("a spec missing required keys is refused and writes nothing",
          out.returncode != 0 and "scope" in out.stderr and tr.load("spec-missing") is None, out.stderr)

    low = spec_file("spec-low.json", triage={"fields": {
        "reach": "local", "reversibility": "clean", "design": "settled", "grounding": "verified",
        "oracle": ["new-test"], "size": "milestones"},
        "paths": [".claude/tools/example.py"], "outward": []})
    out = cli("open", "spec-floor", "--spec", low, cwd=root, env=repo_env)
    check("an invalid derived floor is refused and writes nothing",
          out.returncode != 0 and "floor" in out.stderr and tr.load("spec-floor") is None, out.stderr)

    before = json.dumps(tr.load("spec-1"), sort_keys=True)
    out = cli("open", "spec-1", "--spec", good, cwd=root, env=repo_env)
    check("an identical retry is a no-op",
          out.returncode == 0 and json.dumps(tr.load("spec-1"), sort_keys=True) == before, out.stderr)

    if tr.load("spec-1"):
        tr.add_item("spec-1", "decision", "keep the single entry")
    other = spec_file("spec-other.json", title="A different spec")
    out = cli("open", "spec-1", "--spec", other, cwd=root, env=repo_env)
    rec = tr.load("spec-1") or {}
    check("a conflicting retry is refused with prior decisions intact",
          out.returncode != 0 and "triage" in out.stderr and "add" in out.stderr
          and [d.get("text") for d in rec.get("decisions", [])] == ["keep the single entry"], (out.stderr, rec))

    out = cli("open", "spec-1", "--session", "s-new", "--title", "Plain", cwd=root, env=repo_env)
    check("bare open on an existing record is refused without --reset",
          out.returncode != 0 and "reset" in out.stderr
          and [d.get("text") for d in (tr.load("spec-1") or {}).get("decisions", [])] == ["keep the single entry"],
          out.stderr)
    out = cli("open", "spec-1", "--reset", "--session", "s-new", "--title", "Plain", cwd=root, env=repo_env)
    rec = tr.load("spec-1") or {}
    check("--reset replaces the record",
          out.returncode == 0 and rec.get("session_id") == "s-new" and rec.get("requirements") == []
          and "triage" not in rec, rec)

    out = cli("open", "spec-flags", "--spec", good, "--session", "s", "--title", "t", cwd=root, env=repo_env)
    check("--spec refuses alongside --session and --title",
          out.returncode != 0 and tr.load("spec-flags") is None, out.stderr)

    spine_path = repo_root / ".claude" / "skills" / "_brainstorm_shared" / "drive_spine.md"
    body = spine_path.read_text(encoding="utf-8") if spine_path.is_file() else ""
    example = re.search(r"```json\n(.*?)```", body, re.S)
    if spine_path.is_file():  # a pure-only install ships no drive_spine.md (coding layer): skip its example cases
        check("drive_spine.md carries a fenced spec example", example is not None)
    if example:
        text = example.group(1)
        example_path = os.path.join(root, "spec-example.json")
        with open(example_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        out = cli("open", "spec-from-example", "--spec", example_path, cwd=root, env=repo_env)
        check("the drive_spine.md spec example opens a record without a triage spec",
              out.returncode == 0 and tr.load("spec-from-example") is not None, out.stderr)

    main_repo = os.path.join(root, "linked-main")
    os.makedirs(main_repo)
    git_env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    for argv in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "base"],
                 ["worktree", "add", "-q", "-b", "lane", os.path.join(main_repo, "lane")]):
        subprocess.run(["git", *argv], cwd=main_repo, env=git_env, check=True, capture_output=True)
    probe = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('task_record', sys.argv[1]); "
             "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.record_dir())")
    bare_env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_TASK_RECORD_DIR", "CLAUDE_PROJECT_DIR")}
    out = subprocess.run([sys.executable, "-c", probe, TOOL], cwd=os.path.join(main_repo, "lane"), env=bare_env,
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    want = os.path.join(main_repo, ".claude", "logs", "tasks")
    check("a linked worktree reads the main checkout's task records",
          out.returncode == 0 and os.path.normcase(os.path.realpath(out.stdout.strip()))
          == os.path.normcase(os.path.realpath(want)), (out.stdout, out.stderr))
    copies = subprocess.run(["git", "grep", "-n", "logs/tasks", "--", ".claude/tools/*.py", ":!.claude/tools/task_record.py"],
                            cwd=str(repo_root), capture_output=True, text=True, encoding="utf-8").stdout
    check("no other tool resolves the task record directory itself", not copies.strip(), copies)

    try:
        task_for_checks()
    except Exception as exc:
        check("task_for_checks ran", False, repr(exc))
    try:
        rebind_checks()
    except Exception as exc:
        check("rebind_checks ran", False, repr(exc))

    print("\n%d failure(s)" % len(FAILURES) if FAILURES else "\nall ok")
    for f in FAILURES:
        print("  " + f)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
