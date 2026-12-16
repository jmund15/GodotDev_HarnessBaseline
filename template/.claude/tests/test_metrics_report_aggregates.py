#!/usr/bin/env python3
"""Re-runnable proof for metrics_report.py's aggregate tables over synthetic rows.

Null usage, unknown counts, the per-effort table, per-served-model sidecar tables, the archive summary's
priced-row averages and the candidates file's atomic write.

    python3 .claude/tests/test_metrics_report_aggregates.py
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _metrics_pair  # noqa: E402
om, mr = _metrics_pair.load("aggregates")
MODULE_PATH = mr.__file__


def captured_report(rows):
    stream = io.StringIO()
    try:
        with contextlib.redirect_stdout(stream):
            mr.report(rows)
        return True, stream.getvalue()
    except Exception as exc:
        return False, repr(exc)


def main():
    root = tempfile.mkdtemp(prefix="mr_aggregates_")
    mr.CANDIDATES_FILE = os.path.join(root, "candidates.json")
    cases = []
    replace_calls = []
    original_replace = om.os.replace

    def track_replace(source, destination):
        replace_calls.append((source, destination))
        return original_replace(source, destination)

    zero_row = {
        "run": "zero", "workflow": "dispatch", "phase": "", "label": "zero",
        "effort": "low", "model": "sonnet", "state": "completed",
        "cost": None, "qcost": None, "inp": None, "out": None, "cw": None,
        "cr": None, "turns": None, "tools": None, "secs": None,
    }
    report_ok, report_detail = captured_report([zero_row])
    cases.append(("report handles null usage and zero normalized total",
                  report_ok and "cost share" in report_detail,
                  report_detail))

    known_row = dict(zero_row, run="known", label="known", cost=100.0,
                     qcost=100.0, out=7, cr=3, turns=2, tools=1, secs=1.0)
    unknown_row = dict(zero_row, run="unknown", label="unknown")
    aggregate_ok, aggregate_detail = captured_report([known_row, unknown_row])
    low_line = next((line for line in aggregate_detail.splitlines()
                     if re.match(r"^low\s+2\s+", line)), "")
    max_row = dict(known_row, run="ceiling", label="ceiling", effort="max", requested_effort="max")
    max_ok, max_detail = captured_report([max_row])
    cases.append(("the per-effort table lists a max-effort agent the route now serves",
                  max_ok and re.search(r"^max\s+1\s+", max_detail, re.M) is not None, max_detail))
    cases.append(("Workflow aggregates divide by known rows only",
                  aggregate_ok and re.match(r"^low\s+2\s+100\b", low_line) is not None,
                  aggregate_detail))
    cases.append(("Workflow aggregates report unknown counts",
                  "unknown: cost 1, turns 1, out/turn 1" in aggregate_detail,
                  aggregate_detail))

    sidecar_known = {
        "source": "sidecar", "run": "side-known", "label": "side-known",
        "model": "served", "effort": "low", "state": "completed",
        "cost_usd": 1.0, "cost_basis": "", "out": 7, "cr": 3,
        "turns": 2, "secs": 1.0,
    }
    sidecar_unknown = dict(sidecar_known, run="side-unknown", label="side-unknown",
                           cost_usd=None, out=None, cr=None, turns=None, secs=None)
    side_stream = io.StringIO()
    with contextlib.redirect_stdout(side_stream):
        mr.report_sidecar([sidecar_known, sidecar_unknown])
    side_detail = side_stream.getvalue()
    cases.append(("sidecar aggregates skip unknown usage and report its count",
                  "out 7 (1 unknown)" in side_detail
                  and "turns 2 (1 unknown)" in side_detail
                  and "1 unpriced" in side_detail,
                  side_detail))

    summary_archive = os.path.join(root, "summary-archive.jsonl")
    with open(summary_archive, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({
            "run": "summary-known", "label": "summary-known", "effort": "low",
            "outcome": "clean", "cost": 100.0, "qcost": 100.0, "turns": 2,
        }) + "\n")
        fh.write(json.dumps({
            "run": "summary-unknown", "label": "summary-unknown", "effort": "low",
            "outcome": "clean", "cost": None, "qcost": None, "turns": None,
        }) + "\n")
    old_archive = om.ARCHIVE
    old_candidates = mr.CANDIDATES_FILE
    old_argv = sys.argv
    om.ARCHIVE = summary_archive
    mr.CANDIDATES_FILE = os.path.join(root, "summary-candidates.json")
    sys.argv = [MODULE_PATH, "--archive-summary"]
    summary_stream = io.StringIO()
    try:
        with contextlib.redirect_stdout(summary_stream):
            summary_rc = mr.main()
    finally:
        sys.argv = old_argv
        om.ARCHIVE = old_archive
        mr.CANDIDATES_FILE = old_candidates
    summary_detail = summary_stream.getvalue()
    cases.append(("archive summary divides quota cost by the rows that carry it and reports that priced count",
                  summary_rc == 0
                  and re.search(r"^\?\s+low\s+wf:2\s+2\s+2\s+0\s+0\s+0\s+0\s+0\s+100\s+1$",
                                summary_detail, re.MULTILINE) is not None,
                  summary_detail))

    per_model_archive = os.path.join(root, "per-model-archive.jsonl")
    with open(per_model_archive, "w", encoding="utf-8", newline="\n") as fh:
        for run_id, model, usd in (("side-one", "m-one", 1.0), ("side-two", "m-two", 3.0)):
            fh.write(json.dumps({
                "source": "sidecar", "run": run_id, "label": run_id, "model": model,
                "effort": "low", "outcome": "clean", "cost_usd": usd, "state": "completed",
            }) + "\n")
    old_archive, old_candidates, old_argv = om.ARCHIVE, mr.CANDIDATES_FILE, sys.argv
    om.ARCHIVE = per_model_archive
    mr.CANDIDATES_FILE = os.path.join(root, "per-model-candidates.json")
    sys.argv = [MODULE_PATH, "--archive-summary"]
    per_model_stream = io.StringIO()
    try:
        with contextlib.redirect_stdout(per_model_stream):
            per_model_rc = mr.main()
    finally:
        sys.argv, om.ARCHIVE, mr.CANDIDATES_FILE = old_argv, old_archive, old_candidates
    per_model_detail = per_model_stream.getvalue()
    cases.append(("archive summary prints one row per served model and effort with its own USD, never blended",
                  per_model_rc == 0
                  and re.search(r"^m-one\s+low\s+sc:1\s+1\s+1\s+0\s+0\s+0\s+0\s+0\s+1\.0000\s+1$", per_model_detail, re.MULTILINE) is not None
                  and re.search(r"^m-two\s+low\s+sc:1\s+1\s+1\s+0\s+0\s+0\s+0\s+0\s+3\.0000\s+1$", per_model_detail, re.MULTILINE) is not None
                  and "-- sidecar [" not in per_model_detail
                  and "DeepSeek" not in per_model_detail,
                  per_model_detail))

    candidate_path = os.path.join(root, "candidates.json")
    old_candidates = mr.CANDIDATES_FILE
    mr.CANDIDATES_FILE = candidate_path
    replace_calls.clear()
    om.os.replace = track_replace
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            mr._report_candidates([])
    finally:
        om.os.replace = original_replace
        mr.CANDIDATES_FILE = old_candidates
    candidate_replaces = [pair for pair in replace_calls if pair[1] == candidate_path]
    candidate_tmp = candidate_replaces[0][0] if candidate_replaces else ""
    cases.append(("candidate writes use PID-specific temp files",
                  len(candidate_replaces) == 1
                  and str(os.getpid()) in os.path.basename(candidate_tmp),
                  repr(candidate_replaces)))

    passed = failed = 0
    for label, ok, detail in cases:
        print(("ok   " if ok else "FAIL ") + label)
        if ok:
            passed += 1
        else:
            failed += 1
            print("     " + detail)
    print(f"metrics report aggregates: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
