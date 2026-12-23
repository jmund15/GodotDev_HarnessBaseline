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
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
from _case_pool import every_test, exit_with_parent  # noqa: E402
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


def cli(*args, cwd, env=None, spawned=False):
    """The tool's `main()` in this process (`_hook_call.call`); `spawned` starts the interpreter, for the one case whose
    subject is the process."""
    if spawned:
        return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, encoding="utf-8",
                              cwd=cwd, env=env)
    code, out, err, _ = _hook_call.call(TOOL, "", env=dict(os.environ) if env is None else env, cwd=str(cwd), argv=args,
                                        script=True)
    return subprocess.CompletedProcess([TOOL, *args], code, out, err)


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
    row = {"uuid": "00000000-0000-4000-8000-000000000401", "type": "user",
           "message": {"role": "user", "content": "Fine, go ahead. /feature_drive --lean and the other plan"}}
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


def _owner_row_tmp(uuid, text, stamp="2026-12-14T10:00:00Z"):
    return {"type": "user", "uuid": uuid, "timestamp": stamp,
            "message": {"role": "user", "content": text}}


def _plant_owner_transcript(cfg, proj, sid, rows):
    import session_digest
    path = Path(cfg) / "projects" / session_digest.slug(str(proj)) / (sid + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8", newline="\n")
    return path


def test_item_text_restores_git_bash_path_rewrite_before_matching_the_owner_turn(tmp_path, monkeypatch):
    """`add requirement "/codify the gate" --provenance owner` from Git Bash arrives as
    `C:/Program Files/Git/codify the gate`: it is restored like a condition quote, or the row stores the
    rewritten text as an `agent` row."""
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    proj, cfg, sid = tmp_path / "proj", tmp_path / "cfg", "msys-item-0001"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    _plant_owner_transcript(cfg, proj, sid, [_owner_row_tmp("u1", "Run /codify the gate first")])
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", "C:\\Program Files\\Git\\bin")
    tr.open_record("msysitem", sid, "MSYS item")
    row = tr.add_item("msysitem", "requirement", "C:/Program Files/Git/codify the gate", provenance="owner")
    assert row["provenance"] == "owner" and row["text"] == "/codify the gate", row


def test_requirement_provenance(tmp_path, monkeypatch):
    """An `owner` requirement stores the turn holding its quote; a quote no owner turn holds stores
    as `agent`; `check` re-verifies it; a spec carries the same provenance."""
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    proj, cfg, sid = tmp_path / "proj", tmp_path / "cfg", "prov-sess-0001"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    quote = "Keep the review beside execution"
    transcript = _plant_owner_transcript(cfg, proj, sid, [
        _owner_row_tmp("u0", "start the work"),
        _owner_row_tmp("u1", quote + ", please"),
    ])
    tr.open_record("prov", sid, "Provenance")
    owner = tr.add_item("prov", "requirement", quote, provenance="owner")
    assert owner["provenance"] == "owner", owner
    assert owner["message_id"] == "u1" and owner["session_id"] == sid, owner
    assert owner["said_at"] == "2026-12-14T10:00:00Z", owner
    assert owner["transcript"] == str(transcript), owner
    missing = tr.add_item("prov", "exclusion", "a quote no owner turn holds", provenance="owner")
    assert missing["provenance"] == "agent" and "message_id" not in missing, missing
    approved = tr.add_item("prov", "requirement", "an agent proposal the owner approved",
                           provenance="approved")
    assert approved == {"text": "an agent proposal the owner approved", "provenance": "approved"}, approved
    rows = {r["id"]: r for r in tr.check_record("prov")}
    assert rows.get("R1", {}).get("status") == "fresh" and "R2" not in rows, rows
    transcript.write_text(json.dumps(_owner_row_tmp("u1", "the words changed")) + "\n", encoding="utf-8")
    rows = {r["id"]: r for r in tr.check_record("prov")}
    assert rows["R1"]["status"] == "UNRESOLVED", rows
    transcript.unlink()
    rows = {r["id"]: r for r in tr.check_record("prov")}
    assert rows["R1"]["status"] == "MISSING", rows
    transcript = _plant_owner_transcript(cfg, proj, sid, [_owner_row_tmp("u2", "Ship it exactly")])
    spec = tmp_path / "spec-prov.json"
    spec.write_text(json.dumps({
        "session": sid, "title": "Spec provenance",
        "requirements": [{"text": "Ship it exactly", "provenance": "owner"},
                         {"text": "typed but never said", "provenance": "owner"},
                         "plain requirement",
                         {"text": "approved thing", "provenance": "approved"}],
        "exclusions": [{"text": "Ship it exactly", "provenance": "owner"}],
        "scope": {"owner": None, "files": []}}), encoding="utf-8")
    r = cli("open", "spec-prov", "--spec", str(spec), cwd=str(tmp_path), env=dict(os.environ))
    rec = tr.load("spec-prov") or {}
    reqs = rec.get("requirements") or []
    assert r.returncode == 0, r.stderr
    assert reqs[0].get("provenance") == "owner" and reqs[0].get("message_id") == "u2", reqs
    assert reqs[1].get("provenance") == "agent" and "message_id" not in reqs[1], reqs
    assert reqs[2].get("provenance") == "agent" and reqs[3].get("provenance") == "approved", reqs
    assert (rec.get("exclusions") or [{}])[0].get("provenance") == "owner", rec.get("exclusions")
    bad = tmp_path / "spec-bad.json"
    bad.write_text(json.dumps({"session": sid, "title": "Bad",
                               "requirements": [{"text": "x", "provenance": "made-up"}],
                               "exclusions": [], "scope": {"owner": None, "files": []}}), encoding="utf-8")
    r = cli("open", "spec-bad", "--spec", str(bad), cwd=str(tmp_path), env=dict(os.environ))
    assert r.returncode == 1 and tr.load("spec-bad") is None, (r.returncode, r.stderr)


def test_a_delegate_write_keeps_the_drive_binding(tmp_path, monkeypatch):
    """A delegate writes a record for the session driving it: its write leaves the drive's binding, so the drive's
    record still comes back to the driving session (2026-11-30: a repair delegate's write unbound `hsr`)."""
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    drive, child = "drive-sess-aaaa", "child-sess-bbbb"
    for marker, value in (("CLAUDE_CODE_SIDECAR", "1"), ("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")):
        task = "deleg-" + marker.lower()
        monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
        monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", drive)
        tr.open_record(task, drive, "a drive with a delegate")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", child)
        monkeypatch.setenv(marker, value)
        tr.add_item(task, "decision", "the delegate's repair")
        rec = tr.load(task)
        assert rec["session_id"] == drive and child not in rec.get("source_sessions", []), (marker, rec)
        assert (tr.active(drive) or {}).get("task_id") == task and tr.active(child) is None, marker


def test_goal_block_is_the_goal_only(tmp_path, monkeypatch):
    """The goal block carries the record's title, every requirement and every exclusion whole, and none of the
    state that drifts (phase, next action, decisions, jobs)."""
    tr = load()
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "goal-sess-aaaa")
    tr.open_record("goal-task", "goal-sess-aaaa", "Ship the export feature")
    reqs = ["Export writes every format " + "x" * 900, "Every suite stays fast", "Built surgically"]
    for text in reqs:
        tr.add_item("goal-task", "requirement", text)
    tr.add_item("goal-task", "exclusion", "No new guard")
    tr.add_item("goal-task", "decision", "DECISION-TEXT-MARK")
    tr.set_fields("goal-task", phase="PHASE-MARK", next_action="NEXT-MARK")
    block = tr.goal_block("goal-task")
    for text in ["Ship the export feature", "No new guard"] + reqs:
        assert text in block, (text, block)
    for mark in ("DECISION-TEXT-MARK", "PHASE-MARK", "NEXT-MARK"):
        assert mark not in block, (mark, block)
    ids = [row["id"] for row in tr.check_record("goal-task") if row["kind"] in ("requirement", "exclusion")] or \
        ["R1", "R2", "R3", "E1"]
    for ident, text in zip(ids, reqs + ["No new guard"]):
        line = next(l for l in block.splitlines() if text in l)
        assert re.match(r"- %s\b" % ident, line), (ident, line)
    assert tr.goal_block("no-such-task") == ""


def test_goal_block_holds_the_owners_words_over_an_agents(tmp_path, monkeypatch):
    """Once the record names the owner's goal messages or holds a row they said or approved, an agent's row is named,
    never quoted: its wording set work without end while it was printed at every prompt."""
    tr = load()
    records = tmp_path / "proj" / ".claude" / "logs" / "tasks"
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(records))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "goal-sess-bbbb")
    tr.open_record("words", "goal-sess-bbbb", "A lean harness")
    tr.add_item("words", "requirement", "every hole found is closed")
    tr.add_item("words", "requirement", "guards shrink to losses git cannot undo", provenance="approved")
    tr.add_item("words", "exclusion", "no new guard")
    block = tr.goal_block("words")
    assert "guards shrink to losses git cannot undo" in block and "every hole found" not in block, block
    assert "R1, E1" in block, block
    tr.set_fields("words", goal=["U16", "U40"])
    assert "U16, U40" in tr.goal_block("words") and "--show" not in tr.goal_block("words")
    words = tmp_path / "proj" / "logs" / "compact_directives_goal-ses.md"
    words.parent.mkdir(parents=True)
    words.write_text("## U16", encoding="utf-8")
    assert "--show %s U16 U40" % words.as_posix() in tr.goal_block("words")


def test_source_sessions_and_brief_block(tmp_path, monkeypatch):
    """Every session that opens or writes a record is a source session; the brief block names the
    title, the record path and the owner-turns pages written into the run directory, never a raw
    transcript path."""
    tr = load()
    records = tmp_path / "records"
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(records))
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    proj, cfg = tmp_path / "proj", tmp_path / "cfg"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    sid_a, sid_b = "source-sess-aaaa", "source-sess-bbbb"
    t_a = _plant_owner_transcript(cfg, proj, sid_a, [_owner_row_tmp("u1", "Owner said this goal in session A")])
    _plant_owner_transcript(cfg, proj, sid_b, [_owner_row_tmp("u2", "Owner said more in session B")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid_a)
    tr.open_record("brief-task", sid_a, "Owner words drive the goal")
    assert tr.load("brief-task").get("source_sessions") == [sid_a]
    row = tr.add_item("brief-task", "requirement", "Owner said this goal in session A", provenance="owner")
    assert row["provenance"] == "owner", row
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid_b)
    tr.set_fields("brief-task", next_action="continue in B")
    rec = tr.load("brief-task")
    assert rec.get("source_sessions") == [sid_a, sid_b] and rec.get("session_id") == sid_b, rec
    tr.add_item("brief-task", "exclusion", "no new guard")
    out = tmp_path / "run"
    text = tr.acceptance_text("brief-task", out_dir=out)
    assert "## Acceptance test (task brief-task)" in text, text
    assert "Title: Owner words drive the goal" in text, text
    assert "Record: " in text and Path(tr.path_for("brief-task")).resolve().as_posix() in text, text
    assert "- Requirement (owner, 2026-12-14): Owner said this goal in session A" in text, text
    assert "- Exclusion (agent): no new guard" in text, text
    pages = sorted(out.glob("owner_turns_*.md"))
    assert len(pages) == 2 and any("session A" in p.read_text(encoding="utf-8") for p in pages) \
        and any("session B" in p.read_text(encoding="utf-8") for p in pages), [p.name for p in pages]
    for page in pages:
        assert page.resolve().as_posix() in text, (page, text)
    assert str(t_a) not in text and str(t_a.parent) not in text and str(cfg) not in text, text


def test_rigor_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(tmp_path / "records"))
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
    assert cli("open", "rigor", "--session", "rigor-session", "--title", "Rigor", cwd=tmp_path, env=env,
               spawned=True).returncode == 0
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


def test_the_record_holds_no_sizing_and_nothing_refuses_one(tmp_path, monkeypatch):
    """The sizing is stated in the drive's first report (drive_spine.md §Sizing), never recorded: no triage
    command, no triage spec key, no derived floor that refuses, and a legacy triage block is not re-injected."""
    records = tmp_path / "records"
    monkeypatch.setenv("HARNESS_TASK_RECORD_DIR", str(records))
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path))
    assert cli("open", "sized", "--session", "sized-session", "--title", "Sized", cwd=tmp_path, env=env).returncode == 0
    r = cli("triage", "sized", "--reach", "local", "--reversibility", "clean", "--design", "settled",
            "--grounding", "verified", "--oracle", "gate", "--size", "one-context", "--paths", "notes.txt",
            cwd=tmp_path, env=env)
    assert r.returncode != 0 and "invalid choice" in r.stderr, (r.returncode, r.stderr)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"session": "s", "title": "t", "requirements": [], "exclusions": [],
                                "scope": {"owner": None, "files": ["a.py"]},
                                "triage": {"fields": {"reach": "local"}, "paths": ["a.py"]}}), encoding="utf-8")
    r = cli("open", "spec-sized", "--spec", str(spec), cwd=tmp_path, env=env)
    assert r.returncode != 0 and "triage" in r.stderr, (r.returncode, r.stderr)
    tr = load()
    assert tr.load("spec-sized") is None
    tr._mutate("sized", lambda state: state.update(triage={"fields": {"reach": "shared"}, "paths": ["a.py"]}))
    assert "triage:" not in tr.render_block("sized")
    assert cli("migrate-retriage", cwd=tmp_path, env=env).returncode != 0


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
    assert tr.load("dump")["requirements"] == [{"text": "kept", "provenance": "agent"}]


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


TASK_SID = "00000000-0000-4000-8000-000000000041"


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
                  tr.task_for(None, session="ffffffff-0000") is None)
            check("task_for: an explicit id wins over the active record", tr.task_for("other") == "other")
            check("task_for: False opts out", tr.task_for(False) is None)
            tr.set_fields("hsr", goal=[7, 9])
            text = tr.acceptance_text("hsr")
            check("acceptance_text: names the owner messages that set the goal", "U7, U9" in text, text)
            check("acceptance_text: heads the section with the task id", "## Acceptance test (task hsr)" in text, text)
            check("acceptance_text: lists each requirement and exclusion",
                  "- Requirement (agent): ships the carry" in text and "- Exclusion (agent): no new guard" in text, text)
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
    markers = ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_ENTRYPOINT")
    saved = {k: os.environ.get(k) for k in ("HARNESS_TASK_RECORD_DIR", "CLAUDE_CODE_SESSION_ID") + markers}
    old_sid, new_sid = "aaaaaaaa-0000-0000-0000-000000000001", "bbbbbbbb-0000-0000-0000-000000000002"
    with tempfile.TemporaryDirectory() as fixture:
        os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(fixture, "tasks")
        for marker in markers:
            os.environ.pop(marker, None)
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
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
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
    for case in every_test(globals()):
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
                reviewed = review_ledger.Ctx(Path(repo)).hash_files(["subject.txt"])
                fold = tr.add_job("roles", "fold-record", "fold", "workflow", "accepted", role="fold",
                                  subject=["subject.txt"], base_files=reviewed, inputs=["design.txt"])
                check("checked fold keeps reviewed base and hashed inputs", fold.get("baseFiles") == reviewed
                      and fold.get("inputFiles", {}).get("design.txt") == review_ledger.Ctx(Path(repo)).hash_files(["design.txt"])["design.txt"], fold)
            except TypeError as exc:
                check("checked fold keeps reviewed base and hashed inputs", False, str(exc))
            d = tr.add_item("roles", "decision", "accepted recommendation", evidence=[str(Path(repo, "design.txt"))])
            tr._mutate("roles", lambda state: state.setdefault("archived", []).append(state["decisions"].pop()))
            archived = [r for r in tr.archived_rows("roles") if r.get("kind") == "decision"]
            check("archive preserves decision evidence for lineage joins", archived[0].get("evidence") == d["evidence"], archived)
            with patch.object(review_ledger, "_journal_source", return_value=({}, {}, {},
                    {"fold": {"served_model": "gpt-6.1-sol"}}, {})):
                native = tr.add_job("roles", "native-fold", "fold", "workflow", "accepted", role="fold",
                                    subject=["subject.txt"])
            check("native accepted actor comes from its runtime row", native.get("model") == "gpt-6.1-sol"
                  and native.get("modelObserved") is True and native.get("identityBasis") == "workflowTranscript", native)
            runtime = Path(repo, "legacy.record.json")
            runtime.write_text(json.dumps({"transport": "anthropic", "modelVersion": "claude-opus-5-5"}), encoding="utf-8")
            tr.add_job("roles", str(runtime), "legacy", "sidecar", "done")
            backfill = tr.add_job("roles", str(runtime), "legacy", "sidecar", "accepted", role="architect", subject=["subject.txt"])
            check("legacy backfill takes the explicit role revision and the runtime evidence",
                  backfill.get("modelObserved") is True and backfill.get("role") == "architect", backfill)
            input_cli = cli("job", "roles", "--run", str(runtime), "--label", "input-cli", "--source", "sidecar",
                            "--state", "accepted", "--role", "drafter", "--subject", "subject.txt",
                            "--input", "design.txt", cwd=repo,
                            env=dict(os.environ, CLAUDE_PROJECT_DIR=repo))
            check("job CLI stores inherited input blobs through the hashing owner", input_cli.returncode == 0
                  and json.loads(input_cli.stdout).get("inputFiles") == {"design.txt": review_ledger.Ctx(Path(repo)).hash_files(["design.txt"])["design.txt"]},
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
    check("a job row names no log unless given", "log" not in tr.load("s1-drive")["active_jobs"][0])
    row = tr.add_job("s1-drive", run_id="det_2", label="bench", source="workflow", state="running",
                     log="logs/bench.log")
    check("a job row stores the log it names", row.get("log") == "logs/bench.log", row)
    row = tr.add_job("s1-drive", run_id="det_2", label="bench", source="workflow", state="running")
    check("a later update without a log keeps it", row.get("log") == "logs/bench.log", row)
    check("the job CLI takes --log", "--log" in subprocess.run([sys.executable, TOOL, "job", "-h"], capture_output=True,
                                                               text=True, encoding="utf-8").stdout)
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
    try:
        tr.add_item("s1-drive", "decision", "replaces nothing", supersedes=["D999"])
        check("--supersedes of an unknown live decision is refused", False, "no refusal")
    except KeyError as exc:
        check("--supersedes of an unknown live decision is refused", "D999" in str(exc), str(exc))
    check("the refused supersede wrote nothing", "replaces nothing" not in [d["text"] for d in tr.load("s1-drive")["decisions"]])

    # A requirement supersedes one row in place: the id keeps its slot and the old row is kept.
    text_of = lambda r: r["text"] if isinstance(r, dict) else r
    tr.add_item("s1-drive", "requirement", "a reading that turned a passing remark into a limit")
    slot = "R%d" % len(tr.load("s1-drive")["requirements"])
    tr.add_item("s1-drive", "requirement", "the owner's aim, read with its reason", supersedes=[slot])
    reqs = tr.load("s1-drive")["requirements"]
    kept = [r for r in tr.load("s1-drive").get("superseded_items") or [] if r.get("id") == slot]
    check("a superseding requirement replaces its row in place and keeps the old row",
          len(reqs) == int(slot[1:]) and text_of(reqs[-1]) == "the owner's aim, read with its reason"
          and kept and text_of(kept[-1]["item"]) == "a reading that turned a passing remark into a limit", (reqs, kept))
    for bad, label in ((["R999"], "a row that does not exist"), (["D1"], "a decision id"), ([slot, slot], "two rows")):
        try:
            tr.add_item("s1-drive", "requirement", "replaces nothing", supersedes=bad)
            check("a requirement supersede of %s is refused" % label, False, "no refusal")
        except (KeyError, tr.EvidenceRefused):
            check("a requirement supersede of %s is refused" % label, True)
    check("a refused requirement supersede wrote nothing",
          "replaces nothing" not in [text_of(r) for r in tr.load("s1-drive")["requirements"]])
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
        check(f"a decision with only hashed paths or no evidence checks fresh (rerun={rerun})",
              all(rows[k]["status"] == "fresh" for k in (d["id"], new["id"])), rows)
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
    with multiprocessing.Pool(4, initializer=exit_with_parent) as pool:
        pool.map(worker, [(root, i) for i in range(12)])
    check("12 concurrent adds through the lock all survive", len(tr.load("t-lock")["requirements"]) == 12,
          len(tr.load("t-lock")["requirements"]))

    # a record written before the record stopped holding sizing: triage_for_session still reads its block
    proj = os.path.join(root, "proj")
    os.makedirs(proj)
    tr.open_record("legacy-tri", session_id="sess-one-aaaa", title="Legacy triage")
    tr._mutate("legacy-tri", lambda state: state.update(triage={"fields": {"reach": "shared", "size": "milestones"},
                                                                 "paths": ["hooks/a.py"]}), touch=False)
    check("triage_for_session returns a legacy block's fields for its session",
          (tr.triage_for_session("sess-one-aaaa") or {}).get("reach") == "shared",
          tr.triage_for_session("sess-one-aaaa"))
    tr.open_record("tri-none", session_id="sess-three-cccc", title="No triage")
    check("triage_for_session is None when the session's record holds no triage",
          tr.triage_for_session("sess-three-cccc") is None and tr.triage_for_session("nobody") is None)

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

    tr.open_record("cond-5", session_id=sid, title="Block")
    plant([owner_row("u1", quote)])
    cond_cli(task="cond-5")
    tr.set_fields("cond-5", phase="execute")
    kept = stored_conditions("cond-5")
    check("a later write keeps the recorded conditions", bool(kept) and kept[0].get("id") == "C1", kept)
    blk_lines = tr.render_block("cond-5").splitlines()
    check("block prints the condition line in its head",
          '- condition C1 urgency: review runs beside execution (owner: "%s")' % quote in blk_lines[:3], blk_lines)
    check("a record with no condition renders no condition line",
          "condition" not in tr.render_block("tri-none"))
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
    check("a decision with no evidence item carries no mark",
          add_rc == show_rc == 0 and "premise_check" not in json.loads(written) and "premise_check" not in row,
          (written, shown))
    rc, checked = decision_readout("check", "ev-empty", "--rerun")
    check("a decision with no evidence item checks clean",
          rc == 0 and checked.split()[:3] == ["fresh", "D1", "decision"], (rc, checked))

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
    check("a legacy reproduction is a decision with no evidence item and checks clean",
          r.returncode == 0 and r.stdout.split()[:3] == ["fresh", "D1", "decision"]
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
    bad_job = cli("job", "sl-1", "--run", "jr-1", "--label", "jl-1", "--source", "sidecar", "--state", "completed",
                  cwd=root, env=dict(os.environ))
    check("the job CLI refuses a state outside the job vocabulary, naming the accepted words",
          bad_job.returncode != 0 and "done" in bad_job.stderr and "running" in bad_job.stderr
          and not any(j.get("label") == "jl-1" for j in tr.load("sl-1").get("active_jobs", [])), bad_job.stderr)
    good_job = cli("job", "sl-1", "--run", "jr-2", "--label", "jl-2", "--source", "sidecar", "--state", "done",
                   cwd=root, env=dict(os.environ))
    check("the job CLI takes a finished-state word", good_job.returncode == 0, good_job.stderr)

    # one-call open: the whole record, its requirements and scope land in one transaction
    repo_root = Path(__file__).resolve().parents[2]
    spec_proj = os.path.join(root, "spec_proj")
    spec_skill = os.path.join(spec_proj, ".claude", "skills", "project_subsystems")
    os.makedirs(spec_skill)
    repo_env = dict(os.environ, CLAUDE_PROJECT_DIR=spec_proj)

    def spec_file(name, **over):
        spec = {"session": "s-spec", "title": "Spec-opened task",
                "requirements": ["ship the one-call open"], "exclusions": ["no six-call shell batch"],
                "scope": {"owner": None, "files": [".claude/tools/example.py"]}}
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
          and rec.get("requirements") == [{"text": "ship the one-call open", "provenance": "agent"}]
          and rec.get("exclusions") == [{"text": "no six-call shell batch", "provenance": "agent"}]
          and rec.get("scope", {}).get("files") == [".claude/tools/example.py"], out.stderr)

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
          out.returncode != 0 and "set" in out.stderr and "add" in out.stderr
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
        check("the drive_spine.md spec example opens a record",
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
                         capture_output=True, text=True, encoding="utf-8")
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
