"""Re-runnable proof: the record tool's `--pending` changes nothing; only `--archive` or `--verdicts` writes.

A planted archive, rotation shard and pending-verdicts file stay byte-identical after `--pending`,
and `--archive` is the explicit form that archives and prunes the verdicts it consumed. The report
forms are `metrics_report.py`'s (`test_metrics_report_readonly.py`).

    python3 .claude/tests/test_orchestration_metrics_readonly.py
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_PATH = os.path.join(HERE, "..", "tools", "orchestration_metrics.py")
spec = importlib.util.spec_from_file_location("orchestration_metrics", MODULE_PATH)
om = importlib.util.module_from_spec(spec)
spec.loader.exec_module(om)

NL = chr(10)
ROWS = [{"run": "wf_1", "label": "review:x", "effort": "low", "state": "completed"},
        {"run": "wf_1", "label": "review:y", "effort": "low", "state": "completed"}]


def snapshot(paths):
    out = {}
    for path in paths:
        out[path] = open(path, "rb").read() if os.path.exists(path) else None
    return out


def run(argv):
    real_argv, out = sys.argv, io.StringIO()
    sys.argv = [MODULE_PATH] + argv
    try:
        with redirect_stdout(out):
            rc = om.main()
    finally:
        sys.argv = real_argv
    return rc, out.getvalue()


def main():
    root = tempfile.mkdtemp(prefix="omreadonly_")
    session = os.path.join(root, "session")
    os.makedirs(os.path.join(session, "workflows"))
    om.PENDING_VERDICTS = os.path.join(root, "orchestration_verdicts.json")
    om.LEGACY_PENDING_VERDICTS = os.path.join(root, "scratch_verdicts.json")
    om.ARCHIVE = os.path.join(root, "orchestration_metrics.jsonl")
    om.SIDECAR_LEDGER = os.path.join(root, "no_ledger.jsonl")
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
            json.dump({"wf_1:review:x": "clean", "wf_1:review:y": "defects", "wf_old:old": "clean",
                       "wf_never_archived:z": "clean"}, fh)

    om.collect = lambda *_: [dict(r) for r in ROWS]
    om.collect_session_sidecar = lambda *_: []
    om.collect_sidecar = lambda *_, **__: []

    cases = []
    forms = {"--pending": ["--session", session, "--pending"]}
    for name, argv in forms.items():
        plant()
        before = snapshot(watched)
        try:
            run(argv)
        except (Exception, SystemExit) as exc:  # a crash is not a pass; the bytes check below still decides
            print("  (%s raised %s)" % (name, type(exc).__name__))
        cases.append(("%s leaves archive, shard and verdicts byte-identical" % name,
                      snapshot(watched) == before))

    plant()
    before = snapshot(watched)
    try:
        rc, _ = run(["--session", session, "--archive"])
    except SystemExit:
        rc = 2
    after = snapshot(watched)
    archived = [json.loads(l) for l in open(om.ARCHIVE, encoding="utf-8") if l.strip()]
    cases.append(("--archive appends the session's rows",
                  rc == 0 and {r["run"] for r in archived} >= {"wf_1"}))
    kept = json.loads(after[om.PENDING_VERDICTS] or b"{}")
    cases.append(("--archive prunes the verdicts it consumed", "wf_1:review:x" not in kept and "wf_1:review:y" not in kept))
    cases.append(("--archive also drops a verdict whose row an earlier archive already holds", "wf_old:old" not in kept))
    cases.append(("--archive keeps a verdict no archive row names (its session may archive later)",
                  kept == {"wf_never_archived:z": "clean"}))
    cases.append(("--archive leaves the older shard alone", after[shard] == before[shard]))

    bad = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print("%s %s" % ("PASS" if ok else "FAIL", name))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
