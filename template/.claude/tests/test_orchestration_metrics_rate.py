"""Re-runnable proof for what orchestration_metrics.py writes about a dispatch.

`--rate` writes the job's archive row at once, `--archive` writes every dispatch not yet there (an unrated
completed one as `clean`), and the collector decides which records are this session's dispatches. Every case
points the module's path constants at a temp tree; the live archive is never touched.

    python3 .claude/tests/test_orchestration_metrics_rate.py
"""
import atexit
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _om_session_fixture as fixture  # noqa: E402
MODULE_PATH = os.path.join(HERE, "..", "tools", "orchestration_metrics.py")

spec = importlib.util.spec_from_file_location("orchestration_metrics", MODULE_PATH)
om = importlib.util.module_from_spec(spec)
spec.loader.exec_module(om)

# The task store and review ledger the collector reads are ambient project stores; plant absent ones
# under this proof's temp root so no case reads the live checkout's.
_ENV_ROOT = tempfile.mkdtemp(prefix="ommrate_env_")
atexit.register(shutil.rmtree, _ENV_ROOT, True)
os.makedirs(os.path.join(_ENV_ROOT, "tasks"))
os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(_ENV_ROOT, "tasks")
os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(_ENV_ROOT, "review_ledger.jsonl")
om.AI_WORKER_LEDGER = os.path.join(_ENV_ROOT, "ai_worker_calls.jsonl")

MODEL = "claude-opus-5-5"


def scratch(prefix):
    root = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, root, True)
    om.ARCHIVE = os.path.join(root, "orchestration_metrics.jsonl")
    return root


def write_run(session, run_id, agents, workflow_name=None, pins=True, args=None, phases=None):
    """agents: [(label, state)]; the effort is pinned through a PINS log line."""
    wdir = os.path.join(session, "workflows")
    os.makedirs(wdir, exist_ok=True)
    progress = [dict({"type": "workflow_agent", "agentId": f"{run_id}-a{i}", "label": label, "state": state,
                      "model": MODEL}, **({"phaseTitle": phases[label]} if phases and label in phases else {}))
                for i, (label, state) in enumerate(agents)]
    run = {"runId": run_id, "workflowProgress": progress,
           "logs": ["PINS " + json.dumps({label: "medium" for label, _ in agents})] if pins else []}
    if workflow_name:
        run["workflowName"] = workflow_name
    if args is not None:
        run["args"] = args
    with open(os.path.join(wdir, f"{run_id}.json"), "w", encoding="utf-8") as fh:
        json.dump(run, fh)


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(value, fh)


def archive():
    """{run:label: row} across every archive shard, and the line count (a duplicate key would raise it)."""
    rows = list(om._archive_records())
    return {f"{r.get('run')}:{r.get('label')}": r for r in rows}, len(rows)


def held(key):
    return archive()[0].get(key) or {}


def run_main(argv):
    real = sys.argv
    sys.argv = [MODULE_PATH] + argv
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = om.main()
    except SystemExit as exc:
        rc = exc.code
    finally:
        sys.argv = real
    return rc, out.getvalue() + err.getvalue()


def rating_cases(cases):
    root = scratch("ommrate_")
    session = os.path.join(root, "session")
    write_run(session, "wf_1", [("review:x", "completed"), ("review:solo", "completed")])
    write_run(session, "wf_2", [("review:x", "completed"), ("author:run", "running"), ("author:fail", "failed")])
    common = ["--session", session]

    rc, out = run_main(common + ["--rate", "review:x", "defects", "--note", "n"])
    cases.append(("an ambiguous bare label is refused and names each exact key",
                  rc == 1 and "wf_1:review:x" in out and "wf_2:review:x" in out and archive()[1] == 0))
    for name, argv in (("an unknown label", ["review:nope", "defects", "--note", "n"]),
                       ("an unknown outcome", ["review:solo", "bogus"]),
                       ("a non-clean outcome with no note", ["review:solo", "defects"]),
                       ("a running job", ["author:run", "discarded", "--note", "n"]),
                       ("an unknown shape", ["review:solo", "clean", "--shape", "oversized"])):
        rc, out = run_main(common + ["--rate"] + argv)
        cases.append((f"{name} is refused and writes nothing", rc != 0 and archive()[1] == 0))

    for flag in ("--pending", "--accept-rest"):
        rc, out = run_main(common + [flag])
        cases.append((f"the retired {flag} names --rate and writes nothing",
                      rc == 2 and "--rate" in out and archive()[1] == 0))

    rc, _ = run_main(common + ["--rate", "review:solo", "defects", "--note", "see D13", "--probe",
                               "--shape", "under"])
    row = held("wf_1:review:solo")
    cases.append(("a rating writes the job's archive row at once, with its facts and the judgment",
                  rc == 0 and archive()[1] == 1 and row.get("outcome") == "defects" and row.get("note") == "see D13"
                  and row.get("probe") is True and row.get("shape") == "under" and row.get("shape_model") == MODEL
                  and row.get("effort") == "medium" and row.get("model") == MODEL and row.get("archived_date")))

    rc, _ = run_main(common + ["--rate", "review:solo", "clean"])
    row = held("wf_1:review:solo")
    cases.append(("rating again replaces the whole judgment on the one row",
                  rc == 0 and archive()[1] == 1 and row.get("outcome") == "clean"
                  and "note" not in row and "shape" not in row and row.get("probe") is True))

    om._rotate_archive()
    rc, _ = run_main(common + ["--rate", "review:solo", "rework", "--note", "redone"])
    cases.append(("rating a row in a rotated shard rewrites it there",
                  rc == 0 and archive()[1] == 1 and held("wf_1:review:solo").get("outcome") == "rework"
                  and not os.path.exists(om.ARCHIVE)))

    shutil.copyfile(om.ARCHIVE + ".1", om.ARCHIVE)
    rc, _ = run_main(common + ["--rate", "review:solo", "defects", "--note", "n"])
    cases.append(("a job the archive holds twice takes the new judgment on both lines",
                  rc == 0 and [r["outcome"] for r in om._archive_records()] == ["defects", "defects"]))
    os.remove(om.ARCHIVE)
    run_main(common + ["--rate", "review:solo", "rework", "--note", "redone"])

    write_run(session, "wf_2", [("review:x", "completed"), ("author:run", "completed"), ("author:fail", "failed")])
    rc, out = run_main(common + ["--archive"])
    rows, count = archive()
    cases.append(("--archive writes each dispatch once: the rated one keeps its rating",
                  rc == 0 and count == 5 and rows["wf_1:review:solo"]["outcome"] == "rework"))
    cases.append(("a completed job nobody rated archives as clean, with no remark",
                  rows["wf_1:review:x"]["outcome"] == "clean" and rows["wf_2:author:run"]["outcome"] == "clean"
                  and "note" not in rows["wf_1:review:x"]))
    cases.append(("a job that did not complete archives as unrated",
                  rows["wf_2:author:fail"]["outcome"] == "unrated"))
    rc, _ = run_main(common + ["--rate", "wf_1:review:x", "discarded", "--note", "superseded"])
    cases.append(("a fault found after the archive still reaches the row",
                  rc == 0 and archive()[1] == 5 and held("wf_1:review:x")["outcome"] == "discarded"))

    write_run(session, "wf_nopin", [("exec:np", "completed")], pins=False)
    rc, out = run_main(common + ["--archive"])
    cases.append(("--archive refuses an unresolved effort pin and writes nothing",
                  rc == 1 and "exec:np" in out and archive()[1] == 5))
    rc, out = run_main(common + ["--rate", "exec:np", "clean"])
    cases.append(("rating it without --effort is refused", rc == 1 and "--effort" in out))
    rc, _ = run_main(common + ["--rate", "exec:np", "clean", "--effort", "opus/high"])
    cases.append(("--effort is stored as its bare pin",
                  rc == 0 and held("wf_nopin:exec:np").get("effort") == "high"))

    rc, _ = run_main(common + ["--ignore-run", "wf_bench", "--reason", "bench"])
    write_run(session, "wf_bench", [("cell:1", "completed")])
    rc, out = run_main(common + ["--rate", "cell:1", "defects", "--note", "n"])
    cases.append(("an ignored run cannot be rated", rc == 1 and "wf_bench:cell:1" not in archive()[0]))

    write_run(session, "wf_probe", [("p:1", "completed")], args={"probe": True})
    write_run(session, "wf_sc", [("judge:1", "completed")], workflow_name="harness-bloat-probe")
    rc_probe, _ = run_main(common + ["--rate", "p:1", "defects", "--note", "n"])
    rc_bench, _ = run_main(common + ["--rate", "judge:1", "defects", "--note", "n"])
    run_main(common + ["--archive"])
    rows, _count = archive()
    cases.append(("a probe or instrument job is neither ratable nor archived",
                  rc_probe == 1 and rc_bench == 1 and "wf_probe:p:1" not in rows and "wf_sc:judge:1" not in rows))


def panel_cases(cases):
    root = scratch("ommpanel_")
    session = os.path.join(root, "session")
    write_run(session, "wf_p", [("review:seat", "completed")], workflow_name="review-fanout",
              phases={"review:seat": "Review"})
    common = ["--session", session, "--rate", "review:seat"]
    key = "wf_p:review:seat"

    def seat(mandates, outcome="clean", extra=()):
        if os.path.exists(om.ARCHIVE):
            os.remove(om.ARCHIVE)
        return run_main(common + [outcome, "--mandates", json.dumps(mandates)] + list(extra))

    nine = {"lens-a": {"outcome": "findings", "unique": 20, "duplicate": 5, "invalid": 9}}
    rc, out = seat(nine, extra=["--tier", "validation"])
    row = held(key)
    cases.append(("over a quarter invalid records defects with a precision note, on a fanout tier",
                  rc == 0 and row.get("outcome") == "defects" and row.get("mandates") == nine
                  and row.get("tier") == "fanout" and "9 of 25" in row.get("note", "")
                  and "passed clean" in out))
    rc, _ = seat({"lens-a": {"outcome": "findings", "unique": 1, "duplicate": 0, "fabricated": 1}})
    cases.append(("one fabricated finding records defects", rc == 0 and held(key).get("outcome") == "defects"))
    rc, _ = seat({"lens-a": {"outcome": "findings", "unique": 15, "duplicate": 5, "invalid": 5}}, outcome="defects",
                 extra=["--note", "n"])
    cases.append(("exactly a quarter invalid computes clean", rc == 0 and held(key).get("outcome") == "clean"))
    for bad in ({"lens-a": {"outcome": "findings", "unique": 2, "duplicate": 1, "invalid": 4}},
                {"lens-a": {"outcome": "findings", "unique": 4, "invalid": -1}},
                {"m": {"outcome": "not_reached"}}, ["plc-a"]):
        rc, _ = seat(bad)
        cases.append((f"mandates {json.dumps(bad)[:48]} is refused and writes nothing",
                      rc == 1 and not held(key)))
    rc, _ = seat({"lens-a": {"outcome": "clean"}}, extra=["--tier", "Standard"])
    cases.append(("a tier that is no role tier is refused", rc == 1 and not held(key)))

    ledger = os.environ["HARNESS_REVIEW_LEDGER"]
    stamp = "2026-12-16T10:00:00+00:00"
    with open(ledger, "w", encoding="utf-8", newline="\n") as fh:
        for mandate, outcome in (("lens-a", "findings"), ("lens-c", "incomplete")):
            fh.write(json.dumps({"id": f"wf_p:seat:{mandate}", "seat": "seat", "mandate": mandate,
                                 "outcome": outcome, "ts": stamp}) + "\n")
    rc, _ = seat({"lens-a": {"unique": 2}})
    cases.append(("an entry with no outcome takes the review ledger's token",
                  rc == 0 and held(key)["mandates"] == {"lens-a": {"outcome": "findings", "unique": 2}}))
    rc, out = seat({"lens-c": {"unique": 1}})
    cases.append(("a ledger token that is no mandate outcome is refused and named",
                  rc == 1 and "incomplete" in out and not held(key)))
    rc, out = seat({"lens-z": {"unique": 1}})
    cases.append(("an entry no ledger row covers is refused", rc == 1 and "lens-z" in out and not held(key)))
    os.remove(ledger)


def real_session_cases(cases):
    """Launches and records cut from session 00000000: a stopped run, an ambiguous label, a batch."""
    def fresh():
        root = scratch("ommrate_real_")
        return root, fixture.materialize(root)

    def side_rows(session, diagnostics=None):
        return {r["label"]: r for r in om.collect_session_sidecar(session, [] if diagnostics is None else diagnostics)}

    root, session = fresh()
    gate = side_rows(session).get("exec-gatefix") or {}
    cases.append(("a stopped run (empty record, launcher gone) is a row with no invented tokens, cost or model",
                  gate.get("run") == "sidecar-" + fixture.GATEFIX_LAUNCH and gate.get("inp") is None
                  and gate.get("cost_usd") is None and gate.get("model") == "?" and gate.get("state") == "no-record"))
    fixture.gatefix(root).journal("ended", code=8)
    diagnostics = []
    cases.append(("an empty record after a nonzero end is a failed launch, not a dispatch",
                  "exec-gatefix" not in side_rows(session, diagnostics)
                  and any(d.get("status") == "launch-failed" for d in diagnostics)))
    fixture.start_gatefix(root, os.getpid())
    cases.append(("a run whose launcher is alive is not yet a dispatch", "exec-gatefix" not in side_rows(session)))

    root, session = fresh()
    common = ["--session", session]
    keys = {label: f"{r['run']}:{label}" for label, r in side_rows(session).items()}
    rc, out = run_main(common + ["--rate", "codify", "defects", "--note", "n"])
    cases.append(("a refusal lists the dispatches that match the request",
                  rc == 1 and all(keys[n] in out for n in ("codify-4", "codify-5", "codify-exec-watch"))))

    priced = []
    real_price = om.model_registry.reprice_record

    def counting(record, path):
        priced.append(os.path.basename(path))
        return real_price(record, path)

    batch = os.path.join(root, "batch.json")
    seat = {"plc-a": {"outcome": "findings", "unique": 2, "duplicate": 0}}
    write_json(batch, [
        {"label": "codify-4", "outcome": "defects", "note": "n", "mandates": json.dumps(seat)},
        {"label": "no-such-dispatch", "outcome": "defects", "note": "n"},
        {"label": "codify-4", "outcome": "rework", "note": "later entry"},
        {"label": fixture.record_path(root, "exec_out", "exec-gatefix"), "outcome": "discarded", "note": "stopped",
         "effort": "high"}])
    with mock.patch.object(om.model_registry, "reprice_record", counting):
        rc, out = run_main(common + ["--rate-batch", batch])
    cases.append(("--rate-batch writes every valid entry, the later of two on one job winning",
                  held(keys["codify-4"]).get("outcome") == "rework" and archive()[1] == 2))
    cases.append(("a record path names the one dispatch that wrote it",
                  held(keys["exec-gatefix"]).get("outcome") == "discarded"
                  and held(keys["exec-gatefix"]).get("effort") == "high"))
    cases.append(("a refused entry is named and the call exits 1", rc == 1 and "no-such-dispatch" in out))
    cases.append(("rating prices only the records it rates", priced == ["codify-4.record.json"]))


def ai_worker_cases(cases):
    """The ai-worker server's calls are dispatches of the session; a skipped or foreign call is not."""
    root = scratch("ommrate_aiw_")
    session = os.path.join(root, "aiw-session-0001")
    os.makedirs(session)
    # Cut from a live row of the server's call ledger and trimmed; the session id is a placeholder.
    base = {"ts": "2026-11-24T17:06:14.392953+00:00", "tool": "read_files",
            "model": "llama_server/local-model", "tokens": 7866, "prompt_tokens": 4690,
            "total_latency_ms": 135752, "cost": 0.0, "outcome": "served", "caller_session": "aiw-session-0001",
            "call_id": "a1b2c3d4e5f60718"}
    rows = [base, dict(base, outcome="skipped", call_id="s"), dict(base, caller_session="someone-else", call_id="e")]
    with open(om.AI_WORKER_LEDGER, "w", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
    try:
        dispatches, error = om.session_dispatches(session)
        cases.append(("a served call of this session is its one dispatch",
                      error is None and [r["label"] for r in dispatches] == ["a1b2c3d4e5f60718"]))
        rc, _ = run_main(["--session", session, "--rate", "a1b2c3d4e5f60718", "defects", "--note", "n",
                          "--effort", "high"])
        cases.append(("an ai-worker call rates by its id",
                      rc == 0 and held("ai-worker-a1b2c3d4e5f60718:a1b2c3d4e5f60718").get("outcome") == "defects"))
    finally:
        os.remove(om.AI_WORKER_LEDGER)


def session_lookup_cases(cases):
    """An explicit session id never falls through to the newest peer."""
    home = scratch("ommhome_")
    write_run(os.path.join(home, ".claude", "projects", "proj", "peer-session"), "wf_p", [("review:peer", "completed")])
    current = os.path.join(home, ".claude", "projects", "proj", "current-session")
    with open(current + ".jsonl", "w", encoding="utf-8") as fh:
        fh.write("{}\n")
    real_expand = os.path.expanduser
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR")}
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(os.path, "expanduser", lambda p: p.replace("~", home, 1) if p.startswith("~")
                              else real_expand(p)):
        cases.append(("an explicit id with no dispatch is None, not the peer's dir",
                      om.find_session_dir("this-session") is None))
        cases.append(("an explicit id that exists is its own dir",
                      (om.find_session_dir("peer-session") or "").endswith("peer-session")))
        os.environ["CLAUDE_CODE_SESSION_ID"] = "current-session"
        cases.append(("the environment id resolves a transcript-only session",
                      os.path.normpath(om.find_session_dir() or "") == os.path.normpath(current)))
        os.environ["CLAUDE_CODE_SESSION_ID"] = "missing-session"
        cases.append(("a missing environment id never falls through to a peer", om.find_session_dir() is None))
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        cases.append(("with no id at all the scan answers",
                      (om.find_session_dir() or "").endswith("peer-session")))


def main():
    cases = []
    rating_cases(cases)
    panel_cases(cases)
    real_session_cases(cases)
    ai_worker_cases(cases)
    session_lookup_cases(cases)
    failed = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print(("PASS " if ok else "FAIL ") + name)
    print(f"{len(cases) - len(failed)}/{len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
