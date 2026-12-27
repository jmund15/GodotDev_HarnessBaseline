"""Proof: review-panel width reaches the metrics loop (orchestration §2 *Sizing the width*).

A merged seat records one verdict row with a per-mandate block; the yield window reads it, and a verdict dict
keeps its tier and mandates on the row. A review seat row joins the review ledger: joined rows carry the five
yield fields, and an absent or unreadable join says so. The report lines are `test_metrics_report_panel_yield.py`.

    python3 .claude/tests/test_orchestration_metrics_panel_yield.py
"""
import contextlib
import io
import json
import atexit
import os
import shutil
import sys
import tempfile

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
sys.path.insert(0, TOOLS)
import orchestration_metrics as om  # noqa: E402

SCRATCH = tempfile.mkdtemp(prefix="om_scratch_")
atexit.register(shutil.rmtree, SCRATCH, True)
os.makedirs(os.path.join(SCRATCH, "tasks"))
os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(SCRATCH, "tasks")
os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(SCRATCH, "review_ledger.jsonl")
om.ARCHIVE = os.path.join(SCRATCH, "archive.jsonl")
om.SIDECAR_LEDGER = os.path.join(SCRATCH, "sidecar_ledger.jsonl")
om.AI_WORKER_LEDGER = os.path.join(SCRATCH, "ai_worker_calls.jsonl")

KEY = "plc-memory-alignment"
PEER = "plc-evidence-grounding"


def seat(n, key_outcome="clean", unique=0, run="wf_r"):
    return {"run": "%s%d" % (run, n), "label": "review:grounding", "outcome": "clean",
            "mandates": {KEY: {"outcome": key_outcome, "unique": unique, "duplicate": 0},
                         PEER: {"outcome": "findings", "unique": 2, "duplicate": 0}}}


def test_five_zero_unique_rows_name_the_mandate():
    zero, _ = om.panel_yield([seat(i) for i in range(5)])
    assert zero == [KEY], zero


def test_a_later_unique_finding_clears_it():
    zero, _ = om.panel_yield([seat(i) for i in range(5)] + [seat(5, "findings", 1)])
    assert zero == [], zero


def test_not_reached_is_uncovered_and_not_a_zero():
    rows = [seat(i) for i in range(4)] + [seat(4, "not-reached")]
    zero, uncovered = om.panel_yield(rows)
    assert zero == [], zero
    assert uncovered == [(KEY, "wf_r4:review:grounding")], uncovered


def test_single_mandate_seats_count():
    # S42: "Single-mandate rows, uncovered entries beyond ten, and several report modes omit the promised signals."
    rows = [{"run": "r%d" % i, "label": "review:x", "mandates": {KEY: {"outcome": "clean", "unique": 0}}}
            for i in range(6)]
    assert om.panel_yield(rows) == ([KEY], []), om.panel_yield(rows)


def test_dict_verdict_keeps_tier_and_mandates_on_the_row():
    row = {"label": "review:grounding", "effort": "?"}
    rejected = om.apply_verdict(row, {"outcome": "clean", "effort": "high", "tier": "validation", "tokens": 1,
                                      "mandates": {KEY: {"outcome": "clean", "unique": 0, "duplicate": 0}}})
    assert row["outcome"] == "clean" and row["effort"] == "high", row
    assert row["tier"] == "fanout" and KEY in row["mandates"] and rejected is None, (row, rejected)


def test_dict_verdict_refuses_a_tier_that_is_not_a_role_tier():
    for legacy in ("Standard", "Wide", "gpt-5", 3):
        row = {"label": "review:grounding", "effort": "?"}
        rejected = om.apply_verdict(row, {"outcome": "clean", "tier": legacy})
        assert "tier" not in row and rejected == legacy and row["outcome"] == "clean", (legacy, row, rejected)


def test_list_and_string_verdicts_still_apply():
    row = {"label": "x", "effort": "?"}
    om.apply_verdict(row, ["clean", "low", "probe"])
    assert (row["outcome"], row["effort"], row.get("probe")) == ("clean", "low", True), row
    row = {"label": "x", "effort": "low"}
    om.apply_verdict(row, "clean")
    assert row["outcome"] == "clean" and "mandates" not in row, row
    row = {"label": "x", "effort": "low"}
    om.apply_verdict(row, None)
    assert row["outcome"] == "unrated", row


def _finding(desc, critical=None, file=None):
    f = {"agent": "a", "action": "FIX", "category": "bug", "description": desc, "rationale": "r"}
    if file:
        f["file"] = file
    if critical is not None:
        f["critical"] = critical
    return f


def plant_review_run(session=None, rid="wf_seat-1", consolidate=True, disjoint=False, single_seat=False,
                     fail_merge=False):
    """Seat A finds 3 (F1 unique critical), seat B finds 2 (both merged with A), seat C finds 1 unique.
    `consolidate=False` plants a run whose engine skipped the consolidate stage."""
    session = session or tempfile.mkdtemp(prefix="om_seat_", dir=SCRATCH)
    run_dir = os.path.join(session, "subagents", "workflows", rid)
    os.makedirs(run_dir)
    os.makedirs(os.path.join(session, "workflows"), exist_ok=True)
    seats = [("review:A", "aA", [_finding("a1", True), _finding("a2", file="src/shared-a.py:1"),
                                  _finding("a3", file="src/shared-b.py:1")]),
             ("review:B", "aB", [_finding("b1", file="src/shared-a.py:2"),
                                  _finding("b2", False, file="src/shared-b.py:2")]),
             ("review:C", "aC", [_finding("c1")])]
    if single_seat:
        seats = seats[:1]
    elif disjoint:
        seats[1][2][0]["file"] = "src/only-b1.py:1"
        seats[1][2][1]["file"] = "src/only-b2.py:1"
    rows = []
    for label, aid, findings in seats:
        rows.append({"type": "started", "agentId": aid, "key": "k" + aid, "label": label, "phase": "Review"})
    for label, aid, findings in seats:
        rows.append({"type": "result", "agentId": aid, "key": "k" + aid, "result": {"findings": findings}})
    groups = [["F2", "F4"], ["F3", "F5"]]
    if consolidate and not (disjoint or single_seat):
        rows.append({"type": "started", "agentId": "aM", "key": "kaM", "label": "review:consolidate",
                     "phase": "Merge"})
        rows.append({"type": "failed", "agentId": "aM", "key": "kaM"} if fail_merge else
                    {"type": "result", "agentId": "aM", "key": "kaM",
                     "result": {"findings": [{"merged_from": g} for g in groups]}})
    with open(os.path.join(run_dir, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(json.dumps(r) for r in rows) + "\n")
    with open(os.path.join(session, "workflows", rid + ".json"), "w", encoding="utf-8") as fh:
        json.dump({"runId": rid, "workflowName": "review-fanout", "workflowProgress": [],
                   "args": {"agents": [{"key": "k" + aid} for _, aid, _ in seats],
                            "consolidate": consolidate}}, fh)
    return session, rid


def test_seat_overlap_counts_each_seat_against_the_merge_groups():
    session, rid = plant_review_run()
    got = om.seat_overlap(os.path.join(session, "subagents", "workflows", rid))
    assert "unreadable" not in got, got
    seats = {k: {f: v[f] for f in ("found", "unique", "duplicate", "unique_critical")}
             for k, v in got["seats"].items()}
    assert seats == {"A": {"found": 3, "unique": 1, "duplicate": 2, "unique_critical": 1},
                     "B": {"found": 2, "unique": 0, "duplicate": 2, "unique_critical": 0},
                     "C": {"found": 1, "unique": 1, "duplicate": 0, "unique_critical": 0}}, seats
    assert (got["distinct"], got["shared"]) == (4, 2), got


def test_failed_merge_with_candidates_remains_unmeasured():
    session, rid = plant_review_run(fail_merge=True)
    got = om.seat_overlap(os.path.join(session, "subagents", "workflows", rid))
    assert "unmeasured" in got and "seats" not in got, got


def test_skipped_merge_with_one_seat_reports_zero_overlap():
    session, rid = plant_review_run(single_seat=True)
    got = om.seat_overlap(os.path.join(session, "subagents", "workflows", rid))
    assert (got.get("distinct"), got.get("shared")) == (3, 0), got
    assert got["seats"]["A"]["unique"] == 3, got


def test_seat_blocks_attach_to_the_rows_that_archive():
    session, rid = plant_review_run()
    overlaps = om.session_seat_overlaps(session)
    rows = [{"run": rid, "label": "review:B"}, {"run": rid, "label": "review:consolidate"},
            {"run": "wf_other", "label": "review:B"}]
    om.attach_seat_overlap(rows, overlaps)
    assert rows[0]["seat_overlap"]["key"] == "B" and rows[0]["seat_overlap"]["unique"] == 0, rows[0]
    assert "seat_overlap" not in rows[1] and "seat_overlap" not in rows[2], rows


REVIEWED = ".claude/tools/orchestration_metrics.py"


def ledger_row(rid, seat, mandate, **over):
    row = {"id": "%s:%s:%s" % (rid, seat, mandate), "ts": "2026-09-30T00:00:00Z", "stage": "pre-merge",
           "subject": "pr:1", "authorModel": "author-x", "reviewer": "panel", "seat": seat, "session": "S1",
           "files": {REVIEWED: "sha"}}
    row.update(over)
    return row


def workflow_seat(rid="wf_r1", label="review:grounding", phase="Review"):
    return {"source": "workflow", "run": rid, "label": label, "workflow": "review-fanout", "phase": phase}


def sidecar_seat(label="s7-plc", kind="reviewer", session="S1", launch="L1", key="kind"):
    path = os.path.join(tempfile.mkdtemp(prefix="om_join_", dir=SCRATCH), label + ".record.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"label": label, "toolProfile": {key: kind}}, fh)
    return {"source": "sidecar", "workflow": "sidecar", "run": "sidecar-" + launch, "label": label,
            "session_id": session, "record_path": path}


def test_a_joined_review_seat_row_carries_the_four_yield_fields():
    project = tempfile.mkdtemp(prefix="om_join_tags_", dir=SCRATCH)
    catalog = os.path.join(project, ".claude", "skills", "project_subsystems", "adaptation.json")
    os.makedirs(os.path.dirname(catalog))
    with open(catalog, "w", encoding="utf-8") as fh:
        json.dump({"sensitivity_tags": [{"id": "fixture-tool", "paths": [".claude/tools/*.py"],
                                         "sets": {"reach": "shared"}, "source": "fixture"}]}, fh)
    rows = [workflow_seat()]
    saved = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = project
    try:
        om.attach_review_ledger(rows, [ledger_row("wf_r1", "grounding", "cq.C"),
                                       ledger_row("wf_r1", "grounding", "cq.D"),
                                       ledger_row("wf_r10", "grounding", "cq.C", authorModel="other")])
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = saved
    row = rows[0]
    assert row["ledger_join"] == "joined", row
    assert (row["author_model"], row["review_stage"]) == ("author-x", "pre-merge"), row
    assert "ledger_new" not in row, row
    assert row["domain"] == ["fixture-tool"], row


def test_a_review_seat_with_no_ledger_rows_is_absent_and_other_rows_get_no_join():
    rows = [workflow_seat(), workflow_seat(label="review:consolidate", phase="Merge"),
            {"source": "workflow", "run": "wf_x", "label": "impl:a", "workflow": "impl"}]
    om.attach_review_ledger(rows, [ledger_row("wf_other", "grounding", "cq.C")])
    assert rows[0]["ledger_join"] == "absent" and "author_model" not in rows[0], rows[0]
    assert "ledger_join" not in rows[1] and "ledger_join" not in rows[2], rows


def test_an_unreadable_ledger_marks_every_review_seat_unreadable():
    rows = [workflow_seat(), sidecar_seat()]
    om.attach_review_ledger(rows, None)
    assert [r["ledger_join"] for r in rows] == ["unreadable", "unreadable"], rows


def test_a_sidecar_review_seat_joins_on_its_session_and_label():
    rows = [sidecar_seat(), sidecar_seat(label="impl-a", kind="author"),
            sidecar_seat(label="old-record", key="shape", kind="review")]
    om.attach_review_ledger(rows, [ledger_row("prepared", "s7-plc", "cq.C"),
                                   ledger_row("prepared", "old-record", "cq.C")])
    assert rows[0]["ledger_join"] == "joined" and "ledger_new" not in rows[0], rows[0]
    assert "ledger_join" not in rows[1], rows[1]
    assert rows[2]["ledger_join"] == "joined", rows[2]


def test_a_sidecar_label_another_session_or_launch_shares_is_absent():
    other_session = [sidecar_seat(session="S2")]
    om.attach_review_ledger(other_session, [ledger_row("prepared", "s7-plc", "cq.C")])
    assert other_session[0]["ledger_join"] == "absent", other_session
    twice = [sidecar_seat(launch="L1"), sidecar_seat(launch="L2")]
    om.attach_review_ledger(twice, [ledger_row("prepared", "s7-plc", "cq.C")])
    assert [r["ledger_join"] for r in twice] == ["absent", "absent"], twice
    two_records = [sidecar_seat()]
    om.attach_review_ledger(two_records, [ledger_row("prep1", "s7-plc", "cq.C"), ledger_row("prep2", "s7-plc", "cq.C")])
    assert two_records[0]["ledger_join"] == "absent", two_records


def test_the_ledger_loader_tells_an_absent_ledger_from_an_unreadable_one():
    tmp = tempfile.mkdtemp(prefix="om_ledger_", dir=SCRATCH)
    saved = os.environ.get("HARNESS_REVIEW_LEDGER")
    try:
        os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(tmp, "missing.jsonl")
        assert om.load_review_ledger() == [], "absent ledger"
        os.environ["HARNESS_REVIEW_LEDGER"] = tmp
        assert om.load_review_ledger() is None, "a directory cannot be read"
        path = os.path.join(tmp, "ledger.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(ledger_row("wf_r1", "grounding", "cq.C")) + "\nnot json\n")
        os.environ["HARNESS_REVIEW_LEDGER"] = path
        assert [r["id"] for r in om.load_review_ledger()] == ["wf_r1:grounding:cq.C"]
    finally:
        if saved is None:
            os.environ.pop("HARNESS_REVIEW_LEDGER", None)
        else:
            os.environ["HARNESS_REVIEW_LEDGER"] = saved


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:  # noqa: BLE001
                fails += 1
                print("FAIL", name, "-", repr(exc)[:300])
    sys.exit(1 if fails else 0)
