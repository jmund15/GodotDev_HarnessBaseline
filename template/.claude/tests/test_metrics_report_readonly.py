"""Re-runnable proof: the report tool changes nothing, and the record tool refuses a report flag.

A planted archive, rotation shard and pending-verdicts file stay byte-identical after each report
form of `metrics_report.py` (session report, --rollup, --run, --all-time, --sidecar-all,
--archive-summary). The recording tool names this tool for each retired report flag and exits 2.

    python3 .claude/tests/test_metrics_report_readonly.py
"""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, TOOLS)
import metrics_report as mr  # noqa: E402
import orchestration_metrics as om  # noqa: E402

NL = chr(10)
ROWS = [{"run": "wf_1", "label": "review:x", "effort": "low", "state": "completed"},
        {"run": "wf_1", "label": "review:y", "effort": "low", "state": "completed"}]
RETIRED = ["--rollup", "--job-time", "--run", "--archive-summary", "--all-time", "--sidecar-all",
           "--pricier-pins", "--json"]


def snapshot(paths):
    out = {}
    for path in paths:
        out[path] = open(path, "rb").read() if os.path.exists(path) else None
    return out


def run(tool, argv):
    real_argv, out, err = sys.argv, io.StringIO(), io.StringIO()
    sys.argv = [tool.__file__] + argv
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = tool.main()
    except SystemExit as exc:
        rc = exc.code
    finally:
        sys.argv = real_argv
    return rc, out.getvalue() + err.getvalue()


def main():
    root = tempfile.mkdtemp(prefix="mrreadonly_")
    session = os.path.join(root, "session")
    os.makedirs(os.path.join(session, "workflows"))
    om.PENDING_VERDICTS = os.path.join(root, "orchestration_verdicts.json")
    om.LEGACY_PENDING_VERDICTS = os.path.join(root, "scratch_verdicts.json")
    om.ARCHIVE = os.path.join(root, "orchestration_metrics.jsonl")
    om.SIDECAR_LEDGER = os.path.join(root, "no_ledger.jsonl")
    mr.CANDIDATES_FILE = os.path.join(root, "orchestration_candidates.json")
    shard = om.ARCHIVE + ".1"
    planted = {"run": "wf_old", "label": "old", "effort": "low", "state": "completed",
               "outcome": "clean", "archived_date": "2026-01-01", "date": "2026-01-01"}
    watched = [om.ARCHIVE, shard, om.PENDING_VERDICTS, om.LEGACY_PENDING_VERDICTS]

    def plant():
        with open(om.ARCHIVE, "w", encoding="utf-8", newline=NL) as fh:
            fh.write(json.dumps(planted) + NL)
        with open(shard, "w", encoding="utf-8", newline=NL) as fh:
            fh.write(json.dumps(dict(planted, run="wf_older")) + NL)
        with open(om.PENDING_VERDICTS, "w", encoding="utf-8", newline=NL) as fh:
            json.dump({"wf_1:review:x": "clean", "wf_1:review:y": "defects"}, fh)

    om.collect = lambda *_: [dict(r) for r in ROWS]
    om.collect_session_sidecar = lambda *_: []
    om.collect_sidecar = lambda *_, **__: []
    mr.collect_all_workflows = lambda *_: []
    om.load_record_ledger = lambda *_: (set(), set())
    mr.report = lambda *_, **__: None

    cases = []
    forms = {
        "session report": ["--session", session],
        "--rollup": ["--session", session, "--rollup"],
        "--run": ["--session", session, "--run", "wf_1"],
        "--all-time": ["--all-time"],
        "--sidecar-all": ["--session", session, "--sidecar-all"],
        "--archive-summary": ["--archive-summary"],
    }
    for name, argv in forms.items():
        plant()
        before = snapshot(watched)
        try:
            run(mr, argv)
        except (Exception, SystemExit) as exc:  # a crash is not a pass; the bytes check below still decides
            print("  (%s raised %s)" % (name, type(exc).__name__))
        cases.append(("%s leaves archive, shard and verdicts byte-identical" % name,
                      snapshot(watched) == before))

    plant()
    before = snapshot(watched)
    rc, out = run(mr, ["--session", session, "--archive"])
    cases.append(("the report tool has no recording flag: --archive is refused and writes nothing",
                  rc == 2 and snapshot(watched) == before))

    for flag in RETIRED:
        plant()
        before = snapshot(watched)
        rc, out = run(om, [flag] if flag not in ("--run", "--job-time") else [flag, "x"])
        cases.append(("the record tool refuses %s, names metrics_report.py and writes nothing" % flag,
                      rc == 2 and "moved: python3 .claude/tools/metrics_report.py" in out
                      and snapshot(watched) == before))
    rc, out = run(om, [])
    cases.append(("the record tool with no flag exits 2 with accepts, example and the moved line",
                  rc == 2 and "accepts:" in out and "example:" in out and "metrics_report.py" in out))

    bad = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print("%s %s" % ("PASS" if ok else "FAIL", name))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
