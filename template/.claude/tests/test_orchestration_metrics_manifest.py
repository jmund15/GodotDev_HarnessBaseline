#!/usr/bin/env python3
"""Re-runnable proof for orchestration_metrics.py's collectors and archive.

Synthetic Workflow and sidecar records assert what each row carries, how malformed input is isolated and how
the archive writes.

    python3 .claude/tests/test_orchestration_metrics_manifest.py
"""
import importlib.util
import json
import multiprocessing
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_PATH = os.path.join(HERE, "..", "tools", "orchestration_metrics.py")
sys.path.insert(0, HERE)
import _metrics_pair  # noqa: E402
om, mr = _metrics_pair.load("manifest")


def dump(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(value, fh)


def write_workflow(session, run_id, label, model="opus", state="done", served=None):
    workflow_dir = os.path.join(session, "workflows")
    transcript_dir = os.path.join(session, "subagents", "workflows", run_id)
    os.makedirs(workflow_dir, exist_ok=True)
    os.makedirs(transcript_dir, exist_ok=True)
    dump(os.path.join(workflow_dir, run_id + ".json"), {
        "runId": run_id,
        "workflowName": "dispatch",
        "logs": ['PINS {"%s":"%s/low/general-purpose"}' % (label, model)],
        "workflowProgress": [{
            "type": "workflow_agent", "agentId": "a1", "label": label,
            "model": model, "state": state, "phaseTitle": "Dispatch",
        }],
    })
    with open(os.path.join(transcript_dir, "agent-a1.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({
            "type": "assistant", "timestamp": "2026-09-09T10:00:00Z",
            "message": {
                "id": "m1",
                **({"model": served} if served else {}),
                "usage": {"input_tokens": 11, "output_tokens": 7,
                          "cache_creation_input_tokens": 3, "cache_read_input_tokens": 13},
                "content": [{"type": "tool_use"}],
            },
        }) + "\n")


def write_sidecar(record_dir, label, exit_code=0):
    path = os.path.join(record_dir, label + ".record.json")
    dump(path, {
        "label": label, "transport": "anthropic", "costModel": "plan-quota",
        "servedModel": "claude-sonnet-5", "requestedModel": "claude-sonnet-5",
        "effort": "medium", "inputTokens": 17, "outputTokens": 9,
        "cacheReadTokens": 19, "numTurns": 2, "durationMs": 321,
        "costUSD": None, "exitCode": exit_code,
    })
    return path


def sidecar_rows(record_dir, diagnostics=None):
    rows = (om._sidecar_record_row(os.path.join(record_dir, name), diagnostics=diagnostics)
            for name in sorted(os.listdir(record_dir)) if name.endswith(".record.json"))
    return [row for row in rows if row]


def archive_worker(module_path, archive, rows, start, results):
    worker_spec = importlib.util.spec_from_file_location(
        "orchestration_metrics_archive_worker", module_path)
    worker = importlib.util.module_from_spec(worker_spec)
    worker_spec.loader.exec_module(worker)
    worker.ARCHIVE = archive
    worker.ARCHIVE_LOCK_TIMEOUT_SECONDS = 5.0
    start.wait()
    try:
        fresh, skipped, conflicts = worker._archive_rows_atomic(rows)
        results.put((len(fresh), skipped, conflicts))
    except Exception as exc:
        results.put(("error", repr(exc)))


def main():
    root = tempfile.mkdtemp(prefix="om_manifest_")
    os.makedirs(os.path.join(root, "tasks"))
    os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(root, "tasks")
    os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(root, "review_ledger.jsonl")
    session = os.path.join(root, "session")
    records = os.path.join(root, "records")
    os.makedirs(records)
    archive = os.path.join(root, "archive.jsonl")
    with open(archive, "w", encoding="utf-8", newline="\n") as fh:
        fh.write('{"sentinel":true}\n')
    om.ARCHIVE = archive

    native_label = "rk-native"
    side_label = "rk-side"
    write_workflow(session, "wf_native", native_label)
    write_sidecar(records, side_label)

    cases = []
    traced = {"source": "workflow", "workflow": "review-fanout", "run": "wf_trace", "label": "review:seat"}
    om.attach_review_ledger([traced], [{"id": "wf_trace:seat:cq", "seat": "seat", "reviewer": "panel",
        "stage": "candidate", "files": {}, "authorModel": "recorder-not-author", "model": "runtime-reviewer",
        "modelObserved": True, "identityBasis": "attestedModel"}])
    cases.append(("E1 metrics joins the runtime reviewer, not the recorder",
                  traced.get("reviewer_model") == "runtime-reviewer"
                  and traced.get("reviewer_identity_basis") == "attestedModel", repr(traced)))


    workflow_evidence = om.collect(session)
    sidecar_evidence = sidecar_rows(records)
    cases.append(("collector rows separate requested from observed effort",
                  all(row.get("requested_effort") in ("low", "medium")
                      and row.get("observed_effort") is None
                      for row in workflow_evidence + sidecar_evidence),
                  json.dumps(workflow_evidence + sidecar_evidence)))

    # C11: a Workflow row attests the served model from its transcript; a pin that names a family
    # (sonnet) is honored by any id in that family, a full-id pin must match exactly.
    write_workflow(session, "wf_served_ok", "rk-served-ok", model="sonnet", served="claude-sonnet-5")
    write_workflow(session, "wf_served_bad", "rk-served-bad", model="sonnet", served="claude-opus-5")
    write_workflow(session, "wf_served_full", "rk-served-full", model="claude-sonnet-5", served="claude-opus-5")
    write_workflow(session, "wf_served_ctx", "rk-served-ctx", model="claude-opus-5[1m]", served="claude-opus-5")
    served_rows = {row["label"]: row for row in om.collect(session)}
    mixed_row = dict(served_rows["rk-served-ok"], label="rk-served-mixed", model="claude-opus-5",
                     served_model="mixed:claude-opus-4-8,claude-opus-5")
    served_rows["rk-served-mixed"] = mixed_row
    mismatch_fn = getattr(om, "model_mismatches", None)
    mismatches = mismatch_fn(list(served_rows.values())) if mismatch_fn else []
    cases.append(("a Workflow row records the served model from its transcript",
                  served_rows["rk-served-ok"].get("served_model") == "claude-sonnet-5",
                  json.dumps(served_rows["rk-served-ok"])))
    cases.append(("a Workflow row without message.model reads served_model None, key present",
                  "served_model" in served_rows[native_label] and served_rows[native_label]["served_model"] is None,
                  json.dumps(served_rows[native_label])))
    cases.append(("an alias pin served by its own family raises no mismatch",
                  mismatch_fn is not None and not any("rk-served-ok" in line for line in mismatches),
                  json.dumps(mismatches)))
    cases.append(("an alias pin served another family is a mismatch naming both models",
                  any("rk-served-bad" in line and "sonnet" in line and "claude-opus-5" in line for line in mismatches),
                  json.dumps(mismatches)))
    cases.append(("a full-id pin served a different id is a mismatch",
                  any("rk-served-full" in line for line in mismatches),
                  json.dumps(mismatches)))
    cases.append(("a full-id pin with a context-window suffix ([1m]) is honored by the bare id",
                  mismatch_fn is not None and not any("rk-served-ctx" in line for line in mismatches),
                  json.dumps(mismatches)))
    cases.append(("a mixed served set is a mismatch when any member fails the pin",
                  any("rk-served-mixed" in line and "claude-opus-4-8" in line for line in mismatches),
                  json.dumps(mismatches)))
    cases.append(("a row with no served model is never a mismatch",
                  not any(native_label in line for line in mismatches),
                  json.dumps(mismatches)))
    cases.append(("sidecar rows never carry served_model (regression guard)",
                  all("served_model" not in row for row in sidecar_rows(records)),
                  json.dumps(sidecar_rows(records))))
    # C20: a row claimed by a task record's active_jobs carries that task_id; an unclaimed row reads None;
    # the archive summary prints per-task totals with explicit denominators.
    tasks_dir = os.path.join(root, "claim-tasks")
    os.environ["HARNESS_TASK_RECORD_DIR"] = tasks_dir
    tr_spec = importlib.util.spec_from_file_location("task_record", os.path.join(os.path.dirname(om.__file__), "task_record.py"))
    tr = importlib.util.module_from_spec(tr_spec)
    tr_spec.loader.exec_module(tr)
    tr.open_record("sess-task", session_id="sess", title="Task")
    tr.add_job("sess-task", run_id="wf_native", label=native_label, source="workflow", state="done")
    tr.add_job("sess-task", run_id=side_label, label=side_label, source="sidecar", state="done")
    joined = {row["label"]: row for row in om.collect(session)}
    side_joined = {row["label"]: row for row in sidecar_rows(records)}
    cases.append(("a Workflow row claimed by a record's active_jobs carries its task_id",
                  joined[native_label].get("task_id") == "sess-task", json.dumps(joined[native_label])))
    cases.append(("a sidecar row claimed by label carries its task_id",
                  side_joined[side_label].get("task_id") == "sess-task", json.dumps(side_joined[side_label])))
    cases.append(("an unclaimed row reads task_id None, key present",
                  "task_id" in joined["rk-served-ok"] and joined["rk-served-ok"]["task_id"] is None,
                  json.dumps(joined["rk-served-ok"])))
    totals_fn = getattr(mr, "task_totals", None)
    totals = totals_fn(list(joined.values()) + list(side_joined.values())) if totals_fn else None
    cases.append(("task totals report rows joined per task and the two denominators",
                  isinstance(totals, dict) and totals.get("tasks", {}).get("sess-task", {}).get("rows") == 2
                  and "rows_without_task" in totals and "rows_without_cost" in totals
                  and totals["rows_without_task"] == len(joined) + len(side_joined) - 2,
                  json.dumps(totals)))
    os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(root, "tasks")

    sparse_label = "rk-sparse"
    dump(os.path.join(records, sparse_label + ".record.json"), {
        "label": sparse_label, "timestamp": "2026-09-09T11:00:00Z",
        "requestedModel": "requested-only", "exitCode": 0,
    })
    sparse_row = next((row for row in sidecar_rows(records) if row.get("label") == sparse_label), {})
    cases.append(("missing servedModel remains unknown", sparse_row.get("model") == "?", json.dumps(sparse_row)))
    cases.append(("missing usage remains null on the row",
                  "inp" in sparse_row and sparse_row["inp"] is None and sparse_row["secs"] is None,
                  json.dumps(sparse_row)))

    dump(os.path.join(records, "array.record.json"), [])
    with open(os.path.join(records, "broken.record.json"), "w", encoding="utf-8") as fh:
        fh.write("{")
    try:
        sidecar_diagnostics = []
        isolated_sidecar = sidecar_rows(records, sidecar_diagnostics)
        sidecar_isolated = any(row.get("label") == side_label for row in isolated_sidecar)
    except Exception as exc:
        sidecar_isolated = False
        sidecar_detail = repr(exc)
        sidecar_diagnostics = []
    else:
        sidecar_detail = json.dumps(isolated_sidecar)
    cases.append(("sidecar record reader isolates malformed and non-object JSON",
                  sidecar_isolated
                  and {os.path.basename(row["path"]) for row in sidecar_diagnostics}
                  == {"array.record.json", "broken.record.json"}
                  and {row["status"] for row in sidecar_diagnostics} == {"malformed", "non-object"},
                  sidecar_detail + " diagnostics=" + json.dumps(sidecar_diagnostics)))

    sidecar_ledger = os.path.join(root, "sidecar-ledger.jsonl")
    with open(sidecar_ledger, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("[]\n{\n")
        fh.write(json.dumps({
            "label": "ledger-good", "timestamp": "2026-09-09T12:00:00Z",
            "requestedModel": "requested-only", "exitCode": 0,
        }) + "\n")
    try:
        ledger_diagnostics = []
        ledger_rows = om.collect_sidecar(sidecar_ledger, diagnostics=ledger_diagnostics)
        ledger_isolated = (len(ledger_rows) == 1
                           and ledger_rows[0]["model"] == "?"
                           and ledger_rows[0]["inp"] is None
                           and {row["status"] for row in ledger_diagnostics} == {"malformed", "non-object"})
    except Exception as exc:
        ledger_isolated = False
        ledger_detail = repr(exc)
        ledger_diagnostics = []
    else:
        ledger_detail = json.dumps(ledger_rows)
    cases.append(("sidecar ledger isolates malformed/non-object JSON and preserves null usage",
                  ledger_isolated,
                  ledger_detail + " diagnostics=" + json.dumps(ledger_diagnostics)))
    missing_ledger_diagnostics = []
    missing_ledger_rows = om.collect_sidecar(
        os.path.join(root, "missing-sidecar.jsonl"), diagnostics=missing_ledger_diagnostics)
    cases.append(("missing sidecar ledger is named as a diagnostic",
                  missing_ledger_rows == []
                  and len(missing_ledger_diagnostics) == 1
                  and missing_ledger_diagnostics[0]["status"] == "missing",
                  json.dumps(missing_ledger_diagnostics)))

    dump(os.path.join(session, "workflows", "array.json"), [])
    with open(os.path.join(session, "workflows", "broken.json"), "w", encoding="utf-8") as fh:
        fh.write("{")
    try:
        workflow_diagnostics = []
        isolated_workflows = om.collect(session, diagnostics=workflow_diagnostics)
        workflow_isolated = any(row.get("label") == native_label for row in isolated_workflows)
    except Exception as exc:
        workflow_isolated = False
        workflow_detail = repr(exc)
        workflow_diagnostics = []
    else:
        workflow_detail = json.dumps(isolated_workflows)
    cases.append(("workflow collector isolates malformed and non-object JSON",
                  workflow_isolated
                  and {os.path.basename(row["path"]) for row in workflow_diagnostics}
                  == {"array.json", "broken.json"}
                  and {row["status"] for row in workflow_diagnostics} == {"malformed", "non-object"},
                  workflow_detail + " diagnostics=" + json.dumps(workflow_diagnostics)))

    malformed_archive = os.path.join(root, "malformed-archive.jsonl")
    with open(malformed_archive, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("[]\n{\n")
        fh.write(json.dumps({"run": "archive-good", "label": "good"}) + "\n")
    old_archive = om.ARCHIVE
    om.ARCHIVE = malformed_archive
    try:
        archive_diagnostics = []
        archived_runs, ignored_runs = om.load_run_ledger(diagnostics=archive_diagnostics)
        archive_isolated = (archived_runs == {"archive-good"} and ignored_runs == set()
                            and {row["status"] for row in archive_diagnostics} == {"malformed", "non-object"})
    except Exception as exc:
        archive_isolated = False
        archive_detail = repr(exc)
        archive_diagnostics = []
    else:
        archive_detail = repr((archived_runs, ignored_runs))
    cases.append(("archive reader isolates malformed and non-object JSON",
                  archive_isolated,
                  archive_detail + " diagnostics=" + json.dumps(archive_diagnostics)))
    om.ARCHIVE = old_archive

    archive_api_exists = hasattr(om, "_archive_rows_atomic")
    cases.append(("archive writes expose one locked idempotent transaction",
                  archive_api_exists, "_archive_rows_atomic missing"))
    if archive_api_exists:
        concurrent_archive = os.path.join(root, "concurrent.jsonl")
        ctx = multiprocessing.get_context("spawn")
        start = ctx.Event()
        results = ctx.Queue()
        rows_to_archive = [{"run": "same-run", "label": "same", "effort": "low"}]
        workers = [ctx.Process(target=archive_worker,
                               args=(MODULE_PATH, concurrent_archive, rows_to_archive,
                                     start, results)) for _ in range(2)]
        for process in workers:
            process.start()
        start.set()
        outcomes = [results.get(timeout=10) for _ in workers]
        for process in workers:
            process.join(10)
        with open(concurrent_archive, encoding="utf-8") as fh:
            archived_objects = [json.loads(line) for line in fh if line.strip()]
        cases.append(("concurrent archive attempts append one run once",
                      len(archived_objects) == 1
                      and sum(outcome[0] for outcome in outcomes) == 1,
                      repr(outcomes)))

        partial_archive = os.path.join(root, "partial-run.jsonl")
        with open(partial_archive, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"run": "partial", "label": "first", "effort": "low"}) + "\n")
        old_archive = om.ARCHIVE
        om.ARCHIVE = partial_archive
        try:
            partial_fresh, partial_skipped, partial_conflicts = om._archive_rows_atomic([
                {"run": "partial", "label": "first", "effort": "low"},
                {"run": "partial", "label": "second", "effort": "low"},
            ])
            partial_rows = list(om._archive_records())
        finally:
            om.ARCHIVE = old_archive
        cases.append(("idempotent archive resume fills a partial run population",
                      [row.get("label") for row in partial_fresh] == ["second"]
                      and partial_skipped == 1 and partial_conflicts == []
                      and {row.get("label") for row in partial_rows} == {"first", "second"},
                      repr((partial_fresh, partial_skipped, partial_conflicts, partial_rows))))

        retention_archive = os.path.join(root, "retention.jsonl")
        old_archive = om.ARCHIVE
        old_max = om.ARCHIVE_MAX_BYTES
        old_rotations = om.ARCHIVE_MAX_ROTATIONS
        om.ARCHIVE = retention_archive
        om.ARCHIVE_MAX_BYTES = 128
        om.ARCHIVE_MAX_ROTATIONS = 2
        remote = os.environ.pop("CLAUDE_CODE_REMOTE", None)
        try:
            for index in range(4):
                om._archive_rows_atomic([{
                    "run": "retained-%d" % index,
                    "label": "x" * 40,
                    "effort": "low",
                }])
            archived_runs, _ = om.load_run_ledger()
            os.environ["CLAUDE_CODE_REMOTE"] = "true"
            om.ARCHIVE = os.path.join(root, "cloud.jsonl")
            for index in range(4):
                om._archive_rows_atomic([{"run": "cloud-%d" % index, "label": "x" * 40, "effort": "low"}])
            with open(om.ARCHIVE, encoding="utf-8") as fh:
                cloud_runs = [json.loads(line)["run"] for line in fh]
        finally:
            om.ARCHIVE = old_archive
            om.ARCHIVE_MAX_BYTES = old_max
            om.ARCHIVE_MAX_ROTATIONS = old_rotations
            os.environ.pop("CLAUDE_CODE_REMOTE", None)
            if remote is not None:
                os.environ["CLAUDE_CODE_REMOTE"] = remote
        cases.append(("a cloud session keeps every row in the committed file: git ignores a rotated one",
                      cloud_runs == ["cloud-%d" % index for index in range(4)], repr(cloud_runs)))
        cases.append(("archive retention uses bounded safe rotation",
                      os.path.exists(retention_archive + ".1")
                      and os.path.exists(retention_archive + ".2")
                      and not os.path.exists(retention_archive + ".3")
                      and "retained-1" in archived_runs,
                      repr(sorted(archived_runs))))

    # review_fanout logs a second PINS line for its consolidate step; a first-line-only read left it `?`.
    two_pins = om.efforts_for({"logs": ['PINS {"review:a":"opus/high/general-purpose"}', "other log line",
                                        'PINS {"review:consolidate":"opus/low/general-purpose"}']})
    cases.append(("every PINS line in a run resolves its labels",
                  two_pins == {"review:a": "high", "review:consolidate": "low"}, repr(two_pins)))

    pins = om.tiers_for({"logs": ['PINS ' + json.dumps({
        "a": "opus/high/general-purpose tier:executor", "b": "opus/low tier:-", "c": "opus/low tier:bogus",
        "d": "opus/low tier:validation", "e": "opus/low", "f": "opus/low tier:Standard"})]})
    cases.append(("tiers_for reads the tier suffix: role tier, validation folds, '-' and a missing suffix are absent, "
                  "any other token is kept raw for the readout to bucket",
                  pins == {"a": "executor", "c": "bogus", "d": "fanout", "f": "Standard"}, repr(pins)))
    cases.append(("tiers_for does not disturb effort resolution",
                  om.efforts_for({"logs": ['PINS {"a":"opus/high/general-purpose tier:executor"}']}) == {"a": "high"}, ""))

    tier_session = os.path.join(root, "tier_session")
    write_workflow(tier_session, "wf_tier", "rk-tier", model="opus")
    with open(os.path.join(tier_session, "workflows", "wf_tier.json"), encoding="utf-8") as fh:
        journal = json.load(fh)
    journal["logs"] = ['PINS {"rk-tier":"opus/low/general-purpose tier:executor"}']
    dump(os.path.join(tier_session, "workflows", "wf_tier.json"), journal)
    tier_rows = om.collect(tier_session)
    cases.append(("a Workflow row carries the PINS tier and the session directory's name",
                  len(tier_rows) == 1 and tier_rows[0].get("tier") == "executor"
                  and tier_rows[0].get("session_id") == "tier_session", json.dumps(tier_rows)))
    cases.append(("a Workflow row with no PINS tier has no tier key",
                  "tier" not in om.collect(session)[0], json.dumps(om.collect(session)[0])))

    tier_records = os.path.join(root, "tier_records")
    dump(os.path.join(tier_records, "rk-prof.record.json"), {
        "label": "rk-prof", "transport": "anthropic", "costModel": "plan-quota", "servedModel": "claude-sonnet-5",
        "effort": "medium", "exitCode": 0, "parentSessionId": "parent-abc",
        "toolProfile": {"shape": "review", "tier": "executor", "builtins": ["Read"]}})
    dump(os.path.join(tier_records, "rk-old.record.json"), {
        "label": "rk-old", "transport": "anthropic", "servedModel": "claude-sonnet-5", "effort": "medium",
        "exitCode": 0, "toolProfile": {"shape": "any", "builtins": ["Read"]}})
    dump(os.path.join(tier_records, "rk-bare.record.json"), {
        "label": "rk-bare", "transport": "anthropic", "servedModel": "claude-sonnet-5", "effort": "medium",
        "exitCode": 0})
    side_rows = {r["label"]: r for r in sidecar_rows(tier_records)}
    cases.append(("a sidecar record's toolProfile.tier and parentSessionId reach the row",
                  side_rows["rk-prof"].get("tier") == "executor" and side_rows["rk-prof"].get("session_id") == "parent-abc",
                  json.dumps(side_rows["rk-prof"])))
    cases.append(("a sidecar record with no tier or parent adds neither key",
                  all("tier" not in side_rows[k] and "session_id" not in side_rows[k]
                      for k in ("rk-old", "rk-bare")), json.dumps(side_rows)))

    passed = failed = 0
    for label, ok, detail in cases:
        print(("ok   " if ok else "FAIL ") + label)
        if ok:
            passed += 1
        else:
            failed += 1
            print("     " + detail)
    print(f"orchestration collectors: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
