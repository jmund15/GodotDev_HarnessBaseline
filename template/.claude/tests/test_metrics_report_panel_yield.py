"""Proof: the report tool prints the review panel's yield, overlap and ledger-join lines.

The yield line names a mandate with zero unique findings across its last 5 reached merged-seat rows, a later
unique finding clears it, and a `not-reached` mandate is reported UNCOVERED. `--run <runId>` prints per-seat usage
with the merge agent on its own row, and the seat-overlap line says unreadable or unmeasured, never zero.

    python3 .claude/tests/test_metrics_report_panel_yield.py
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
import metrics_report as mr  # noqa: E402

SCRATCH = tempfile.mkdtemp(prefix="om_scratch_")
atexit.register(shutil.rmtree, SCRATCH, True)
os.makedirs(os.path.join(SCRATCH, "tasks"))
os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(SCRATCH, "tasks")
os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(SCRATCH, "review_ledger.jsonl")
om.ARCHIVE = os.path.join(SCRATCH, "archive.jsonl")
om.PENDING_VERDICTS = os.path.join(SCRATCH, "orchestration_verdicts.json")
om.LEGACY_PENDING_VERDICTS = os.path.join(SCRATCH, "legacy_verdicts.json")
mr.CANDIDATES_FILE = os.path.join(SCRATCH, "candidates.json")
om.SIDECAR_LEDGER = os.path.join(SCRATCH, "sidecar_ledger.jsonl")
om.AI_WORKER_LEDGER = os.path.join(SCRATCH, "ai_worker_calls.jsonl")

KEY = "plc-memory-alignment"
PEER = "plc-evidence-grounding"


def seat(n, key_outcome="clean", unique=0, run="wf_r"):
    return {"run": "%s%d" % (run, n), "label": "review:grounding", "outcome": "clean",
            "mandates": {KEY: {"outcome": key_outcome, "unique": unique, "duplicate": 0},
                         PEER: {"outcome": "findings", "unique": 2, "duplicate": 0}}}


def test_report_prints_the_yield_line():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_panel_yield([seat(i) for i in range(4)] + [seat(4, "not-reached")] + [seat(i + 5) for i in range(1)])
    text = out.getvalue()
    assert "UNCOVERED %s" % KEY in text, text
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_panel_yield([seat(i) for i in range(5)])
    assert "zero unique findings" in out.getvalue() and KEY in out.getvalue(), out.getvalue()


def plant_run(merge_label="review:merge", merge_phase="Merge"):
    session = tempfile.mkdtemp(prefix="om_panel_", dir=SCRATCH)
    rid = "wf_panel-1"
    run_dir = os.path.join(session, "subagents", "workflows", rid)
    os.makedirs(run_dir)
    os.makedirs(os.path.join(session, "workflows"))
    usage = {"a1": (10, 100, 1000, 20000), "a2": (5, 50, 800, 10000), "c1": (1, 20, 300, 4000)}
    for aid, (inp, out, cw, cr) in usage.items():
        rec = {"type": "assistant", "uuid": aid, "timestamp": "2026-09-22T10:00:00Z",
               "message": {"id": "m-" + aid, "model": "claude-opus-5-5", "content": [],
                           "usage": {"input_tokens": inp, "output_tokens": out,
                                     "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}}}
        with open(os.path.join(run_dir, "agent-%s.jsonl" % aid), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
    progress = [
        {"type": "workflow_agent", "label": "review:plc-memory-alignment+plc-evidence-grounding",
         "agentId": "a1", "model": "opus", "phase": "Review", "phaseTitle": "Review", "state": "done"},
        {"type": "workflow_agent", "label": "review:plc-instruction-quality", "agentId": "a2",
         "model": "opus", "phase": "Review", "phaseTitle": "Review", "state": "done"},
        {"type": "workflow_agent", "label": merge_label, "agentId": "c1", "model": "opus",
         "phase": merge_phase, "phaseTitle": merge_phase, "state": "done"},
    ]
    journal = {"runId": rid, "workflowName": "review-fanout", "script": "",
               "logs": ['PINS {"review:plc-memory-alignment+plc-evidence-grounding": "opus/high", '
                        '"review:plc-instruction-quality": "opus/high", "%s": "opus/low"}' % merge_label],
               "workflowProgress": progress}
    with open(os.path.join(session, "workflows", rid + ".json"), "w", encoding="utf-8") as fh:
        json.dump(journal, fh)
    return session, rid


def run_main(argv):
    out = io.StringIO()
    old = sys.argv
    sys.argv = ["metrics_report.py"] + argv
    try:
        with contextlib.redirect_stdout(out):
            code = mr.main()
    finally:
        sys.argv = old
    return code, out.getvalue()


def test_run_prints_per_seat_usage_and_merge_row():
    session, rid = plant_run()
    code, text = run_main(["--session", session, "--run", rid])
    assert code == 0, text
    seat_line = next(l for l in text.splitlines() if "plc-memory-alignment+plc-evidence-grounding" in l)
    # input-equivalent = 10 + 100*5 + 1000*1.25 + 20000*0.1 = 3760
    assert "1.0k" in seat_line and "20.0k" in seat_line and "3.8k" in seat_line, seat_line
    lines = text.splitlines()
    merge = [i for i, l in enumerate(lines) if "review:merge" in l]
    seats_total = [i for i, l in enumerate(lines) if l.startswith("seats:")]
    assert merge and seats_total and merge[0] > seats_total[0], text
    assert " merge " in lines[merge[0]], lines[merge[0]]


def test_run_finds_the_merge_row_by_label_when_phase_is_missing():
    for label in ("review:merge", "review:consolidate"):  # archived runs carry the old label
        session, rid = plant_run(merge_label=label, merge_phase=None)
        code, text = run_main(["--session", session, "--run", rid])
        assert code == 0, text
        seats_total = text.index("seats:")
        assert text.index(label) > seats_total and "seats: 2 " in text, (label, text)


def test_unknown_run_is_refused():
    session, _ = plant_run()
    code, text = run_main(["--session", session, "--run", "wf_missing"])
    assert code == 1 and "wf_missing" in text, text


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


def test_session_report_prints_one_seat_overlap_line_per_review_run():
    session, rid = plant_review_run()
    overlaps = om.session_seat_overlaps(session)
    assert list(overlaps) == [rid], overlaps
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_seat_overlap(overlaps)
    assert out.getvalue().strip() == ("Seat overlap %s: 3 seats, 4 distinct findings, 2 (50%%) found by "
                                      "2+ seats; zero-unique seats: B" % rid), out.getvalue()


def test_unreadable_workflow_dir_is_reported_unreadable_not_zero():
    missing = os.path.join(tempfile.mkdtemp(prefix="om_seat_", dir=SCRATCH), "wf_gone")
    got = om.seat_overlap(missing)
    assert "unreadable" in got and "seats" not in got, got
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_seat_overlap({"wf_gone": got})
    assert "Seat overlap wf_gone: unreadable" in out.getvalue(), out.getvalue()


def test_run_without_a_consolidator_is_unmeasured_not_zero_overlap():
    session, rid = plant_review_run(consolidate=False)
    got = om.seat_overlap(os.path.join(session, "subagents", "workflows", rid))
    assert "unmeasured" in got and "seats" not in got, got
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_seat_overlap({rid: got})
    assert out.getvalue().startswith("Seat overlap %s: unmeasured -- " % rid), out.getvalue()
    rows = [{"run": rid, "label": "review:A"}]
    om.attach_seat_overlap(rows, {rid: got})
    assert "seat_overlap" not in rows[0], rows


def test_skipped_merge_with_disjoint_seats_reports_zero_overlap():
    session, rid = plant_review_run(disjoint=True)
    got = om.seat_overlap(os.path.join(session, "subagents", "workflows", rid))
    assert (got.get("distinct"), got.get("shared")) == (6, 0), got
    assert all(seat["unique"] == seat["found"] for seat in got["seats"].values()), got
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_seat_overlap({rid: got})
    assert "0 (0%) found by 2+ seats" in out.getvalue(), out.getvalue()
    rows = [{"run": rid, "label": "review:A"}]
    om.attach_seat_overlap(rows, {rid: got})
    assert rows[0]["seat_overlap"]["unique"] == 3, rows


def seat_row(n, key="B", unique=0):
    return {"run": "wf_s%d" % n, "label": "review:" + key,
            "seat_overlap": {"key": key, "found": 2, "unique": unique, "duplicate": 2 - unique,
                             "unique_critical": 0}}


def _yield_text(rows):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_panel_yield(rows)
    return out.getvalue()


def test_five_zero_unique_seat_runs_flag_the_key():
    text = _yield_text([seat_row(i) for i in range(5)])
    assert ("Panel yield: B added no unique finding in its last 5 runs -- merge it into another seat "
            "next time.") in text, text


def test_four_zero_unique_seat_runs_do_not_flag():
    assert "Panel yield" not in _yield_text([seat_row(i) for i in range(4)])


def test_one_unique_seat_run_in_the_window_clears_the_flag():
    rows = [seat_row(i) for i in range(4)] + [seat_row(4, unique=1)]
    assert "Panel yield" not in _yield_text(rows)


def test_history_rows_extend_the_seat_window_across_sessions():
    history = [seat_row(i) for i in range(3)]
    current = [seat_row(i + 3) for i in range(2)] + [seat_row(4)]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_panel_yield(current, history=history)
    assert out.getvalue().count("Panel yield: B added no unique finding") == 1, out.getvalue()


REVIEWED = ".claude/tools/orchestration_metrics.py"


def workflow_seat(rid="wf_r1", label="review:grounding", phase="Review"):
    return {"source": "workflow", "run": rid, "label": label, "workflow": "review-fanout", "phase": phase}


def sidecar_seat(label="s7-plc", shape="review", session="S1", launch="L1"):
    path = os.path.join(tempfile.mkdtemp(prefix="om_join_", dir=SCRATCH), label + ".record.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"label": label, "toolProfile": {"shape": shape}}, fh)
    return {"source": "sidecar", "workflow": "sidecar", "run": "sidecar-" + launch, "label": label,
            "session_id": session, "record_path": path}


def test_the_report_prints_one_join_count_line():
    rows = [dict(workflow_seat(), ledger_join="joined"), dict(workflow_seat(), ledger_join="absent"),
            dict(sidecar_seat(), ledger_join="unreadable"), {"label": "impl:a"}]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mr.report_review_join(rows)
    assert out.getvalue().strip() == "Review ledger join: 1 joined, 1 absent, 1 unreadable", out.getvalue()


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
