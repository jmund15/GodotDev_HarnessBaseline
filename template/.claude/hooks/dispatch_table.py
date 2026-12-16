#!/usr/bin/env python3
"""Hook: show dispatch pins to the user; audit completed evidence on the model's Stop channel.

Evidence audit: process guard, blocking from its first commit by the explicit owner request:
"Shouldn't it be run automatically within the workflow itself?" and
"I need you to give me full confidence and fix this comprehensively."
Plan egr-a-in-run-verification.md D1 / Seam 7 owns this backstop. Every checked engine,
and every other dispatch with claims/findings, gets a recomputed verification_audit.json.
A match is silent. Missing/unavailable verification, unapplied verdicts or a mismatch
defers Stop once through decision:block / reason, naming the report and the duty to
read non-VERIFIED sources (orchestrator_action_protocol.md Step 1.5).
A VERIFIED file quote downgraded to UNVERIFIED is drift only when each refuted file's
current blob differs from its in-run fingerprint. Unchanged bytes and missing fingerprints
block. Audited outcomes live on the existing table entry, atomically claimed
before checking; the next Stop prunes it. Command checks share the registered Stop timeout,
less elapsed time and the measured report/state-write reserve. Exhausted commands are
unattempted, retain applied verdicts, and never alone cause a block. Audit crashes are advisory.

--launch   PostToolUse on Workflow | Agent | Bash (sidecar launcher or sidecar_fanout.py). The moment
           the dispatch starts: `▶ N agents · model effort plan: label, label` for the first model/effort/plan
           group, then one indented `model effort plan: label, label` line per further group (`N sidecars`
           for a sidecar launch, `N started` for a script that computes its pins). The plan is the one the
           job pays on: a sidecar's inventory or record plan, else its launcher's; a Workflow or Agent job's
           is the session's. A job whose plan is not known yet prints none, and jobs on different plans never
           share a group. A job is named by
           model, effort, plan and task only: Claude Code prefixes every line of the message on the owner's
           screen, so the agent type, an engine script or launcher name and the tool profile never
           print. Lines describe what RUNS: the hook waits up to
           DISPATCH_TABLE_LAUNCH_WAIT (3 s) for started agents' first API response and reads served
           model + applied effort from their transcripts in the run dir (the per-run
           workflows/<runId>.json is only written when the run ends). Args-enumerated jobs not
           started yet show their exact pins. A started agent whose label the script computes
           waits up to DISPATCH_TABLE_UNRESOLVED_WAIT (12 s) for its first answer, else shows the
           script's declared efforts (`low|medium`). Such rows, and agents a script starts later,
           print at the next Stop as `▶ update · model effort: label` while the run is going. A run that has ended by
           that Stop prints no update: it reports contradictions only. An effort nothing declares shows `?`.
           Sidecars show the registry version of the pinned alias.
           Registers the dispatch as pending. The shared launcher also registers before spending,
           through the same sidecar_entries builder; record path and label dedupe both observations.
           A fan-out needs a background task id, its detached-driver launch line, or an owned inventory.
           Missing jobs files defer only for a background task; unresolved shell paths never register.
--complete Stop. Checks each finished pending dispatch against what actually served it and prints a
           line ONLY for a contradiction: `⚠ lens ran sonnet-5 · medium, asked opus · high`. A
           dispatch that ran as requested finishes silently. A sidecar whose launcher process, named
           in `<record>.pid`, is gone with no record or exit file prints `⚠ sidecar <label> ended
           without an exit file` and leaves. A sidecar whose spend-ledger finish row says
           `ended-before-result` prints `⚠ sidecar <label> ended before a result (exit <n>): <reason>`
           once and leaves. A fan-out job that never started prints `<label>: never started (<why>)`: its
           fan-out process ended before launching it, or its call wrote no inventory within FANOUT_PREFLIGHT_S,
           or wrote launch-refused.txt after its issue and no inventory naming the label.
           A job the fan-out handed to a Workflow call (`<out-dir>/native.args.json`) is a pending `handoff`,
           never a sidecar: the Workflow launch whose `args.jobsFile` names that file (or whose jobs carry
           its labels) clears it; one still pending after FANOUT_PREFLIGHT_S prints the same
           `<labels>: never started (...)` line. A `handoff` is never uncovered, so it blocks no Stop.
           A detached or background fan-out call registers its jobs as sidecars before its driver writes
           `native.args.json`; the next read (`read_table`) or Workflow launch that finds the file listing a
           record-less job's label turns that job into the same `handoff` (`_adopt_native`), so the inventory
           check never judges a native job. A `handoff` label that a later-issued run of the same label has a
           record for, or whose clean spend-ledger row (`watch_records.clean_launch_rows`) is stamped after
           the hand-off's issue, is superseded (`watch_records.taken_over`, the test a superseded sidecar
           uses): it leaves with no line, and a `handoff` prints only the labels no later run took over.
           A fan-out job's model and effort are its `alias` + `effort`, else its only listed row, else the
           placement the fan-out printed for its label, else its listed rows as candidates (`a|b`), which no
           finished run contradicts (`orchestration_metrics.fanout_job_pin`).
           No event fires when background work ends, but its
           completion notification gives the main model a turn and every turn ends in Stop.
           Last, while any registered dispatch is unfinished: `⏳ still running · N · ctx 250k (25%)`
           (the session's context size, from the status line's `cc-cachestat-<sid>.json` in
           CC_CACHESTAT_DIR or the temp dir; omitted when that file is absent or unreadable), then one line
           each (`model · effort · plan · label · elapsed · ctx 376k · 2 compactions`; the plan is the one the job
           pays on, no engine or launcher name, and a Workflow shows its agent count and pins ×count, and only the agents' summed compactions: the Workflow panel already shows each agent's context). The ctx and compactions come from the
           child's own transcript (`_dispatch_gauge`), and every optional clause is omitted when unread or zero.
           Nothing unfinished, no block.
           A running sidecar that no live watcher covers ALSO blocks the Stop: nothing would wake
           this session when that sidecar needs a decision, so the reason names
           `python3 .claude/tools/watch_records.py --session --wake` to arm. Coverage is
           `watch_records._covered`, or an in-flight wake mark (`watch_records.wake_inflight`) from a
           session watcher that exited to deliver a wake and has not had it delivered; a payload with
           `stop_hook_active` true never blocks. A live bench
           roster this session started blocks the same way unless the session is covered
           (`watch_records.session_covered`): it registers no sidecar entry, so `watch_records.session_rosters`
           finds it. Gated on one `ps -e`
           over the roster pid files. A running Bash background task blocks the same way: the payload's
           `background_tasks` ids, kept to those `watch_records.session_running_shells` names (the watcher's own
           test of live shell work), gated on a non-empty list and no session coverage. That read parses the
           whole transcript (0.7 s at 230 MB), so it runs only in that case.

CHANNEL: `systemMessage` — "Warning message shown to the user" (hooks.md, JSON output) — carries only what
the owner reads: the pin table, a running block, and a one-line ⚠ when something dispatched failed or
went untracked. Text that addresses the model rides a model channel: `--launch` puts the native fan-out
hand-off line (the Workflow call to issue and its `args.jobsFile`) on PostToolUse `additionalContext`,
and `--complete` puts the Stop-blocking instructions on `decision: block` with `reason`. A hand-off-only
launch emits no `systemMessage`.
A sidecar that ended without a result (`ended before a result`, `ended without an exit file`, `never started`)
also rides the block `reason` once, as it leaves the table, so a session with no watcher armed learns of it.
Must stay a SYNCHRONOUS hook: an async hook's systemMessage is delivered to Claude instead.

EVIDENCE for the finish check, strongest first:
  codex sidecar      attestedModel / attestedEffort — the proxy's server-side record
  Anthropic agents   message.model from each API response; top-level `effort` as sent each turn
                     (orchestration_metrics.run_rows / transcript_identity). A model that takes no
                     effort parameter records none, which is not a contradiction.
  other sidecars     servedModel from the -R record. Effort only for the native anthropic
                     transport, from the child's own transcript (record sessionId): a proxied child
                     (codex, deepseek, opencode) records its client setting, not what the upstream
                     served. Unreported evidence is never a contradiction.
Requested pins: _dispatch_pins.dispatch_jobs, else (a Workflow whose args declare no job) the script's literal
pins from _dispatch_pins.script_jobs; sidecar launches:
orchestration_metrics.sidecar_launches (argv read by tools/sidecar_argv.py). Inherited effort: the payload's `effort.level`.

STATE: `dispatch_table_pending`, `dispatch_table_launched`, `dispatch_table_gone` and `dispatch_table_unknown` in
_hook_state.state_path(sid), written only via update_json_locked. Pending entries carry `writes`,
classified by _dispatch_pins.writes for close's author/fold wait.
Entries leave pending on completion while `dispatch_table_launched` keeps every non-adopted sidecar's
resolved record path and launch timestamp so metrics attribution survives pruning; an audited entry
keeps its outcome until the following Stop prunes it.
Older than 24 h they print once as stale and leave. Capped at 50. A
sidecar entry carries `issued_at`, its call's transcript time; a fan-out job's record is found by
`resolve_sidecar_record`'s identity rule, the one resolver the Stop table, the session watcher and
the re-arm hook share.

FAIL POSTURE: advisory. A crash prints nothing, no block, writes its traceback to stderr (debug log
only) and exits 0; each dispatch is checked in its own try, so one unreadable entry cannot hide the
others. The no-watcher block fails open with it: a missing decision lets the turn end, never traps
the session. Proof: tests/test_dispatch_table.py.
"""
import functools
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE_DIR = os.path.dirname(HERE)
TOOLS = os.path.join(CLAUDE_DIR, "tools")
sys.path.insert(0, HERE)
import _hook_state  # noqa: E402
import _msys  # noqa: E402
from _win_path import native_path  # noqa: E402
sys.path.insert(0, TOOLS)
import adaptation  # noqa: E402
import model_registry  # noqa: E402
import sidecar_argv  # noqa: E402
import spend_ledger  # noqa: E402
from sidecar_argv import _SHELL_VAR  # noqa: E402
import watch_records  # noqa: E402
from watch_records import (ENDED, _covered, _launcher_gone, _process_line_gone, epoch as _epoch,  # noqa: E402
                           inventory_written, ledger_path, read_journal, writer_launcher_running)
from _dispatch_pins import (  # noqa: E402
    STRICT, agent_profile_request, dispatch_jobs, profile_line, profile_request, resolve_request,
    script_blobs, script_jobs, writes, author_writes, _call_args, _project_dir)

STATE_KEY = "dispatch_table_pending"
LAUNCHED_KEY = "dispatch_table_launched"  # {session_id: {norm_record: {path, at}}}; survives complete() pruning for metrics
GONE_KEY = "dispatch_table_gone"  # expand_deferred's report lines (dropped or revived fan-outs) for complete
ROSTER_OWNER_KEY = "dispatch_table_roster_owner"  # "<roster>:<pid>" -> whether this session started it; a pid's environment never changes
UNKNOWN_KEY = "dispatch_table_unknown"  # deferred fan-outs expired with no checkable producer, revived if the file appears
# The step every no-watcher block ends on: arm the watcher (its one home is the sidecar_dispatch reference).
_ARM_STEP = (" Run `" + watch_records.ARM_COMMAND + "` " + watch_records.ARM_CALL + " (reference/sidecar_dispatch.md "
             "§Procedure step 6), then do the next step that needs no wake; end the turn only when none remains.")
NO_WATCHER_REASON = ("%d sidecar(s) running with no live watcher, so nothing wakes you when one needs you." + _ARM_STEP)
NO_WATCHER_ROSTER_REASON = ("Bench roster(s) this session started are running with no live watcher (%s), so nothing "
                            "wakes you when one ends or fails." + _ARM_STEP)
NO_WATCHER_SHELL_REASON = ("%d background shell(s) this session started are running with no live watcher, so "
                           "nothing checks on them inside your prompt cache." + _ARM_STEP)
STALE_SECONDS = 24 * 3600
MAX_PENDING = 50
MAX_LAUNCHED = 500
# A child's stream opens with its SessionStart hook rows, then `init`: 21 rows deep in a measured opencode stream.
INIT_SCAN_LINES = 200
DONE_STATES = model_registry.WORKFLOW_TERMINAL_STATES
UNKNOWN = "?"
DEFAULT = "default"      # a sidecar flag left to the launcher
NO_EFFORT = "none"       # the served model takes no effort parameter
NOT_A_PIN = (UNKNOWN, DEFAULT, "inherit")
UNLABELED = "(unlabeled)"
QUIET_AGENT_SECONDS = 300  # a background agent gone from background_tasks and silent this long has ended
DIED = {"died": True}      # a sidecar whose launcher is gone without an exit file
GONE = {"gone": True}      # a sidecar whose record directory was deleted: nothing can write its record again
_ISSUED = {}               # (session id, tool_use id) -> issue epoch or None, per process
_STOP_STARTED = time.monotonic()
# test_dispatch_table_verification.py --measure: 12 fixed-cost Stops, max 0.127 s.
# Twice that maximum, rounded up, reserves startup/source/report/state costs after commands.
AUDIT_RESERVE = 0.26
CHECKED_ENGINES = {"explore_fanout", "review_fanout", "key_reachability", "worklog_relevance"}
# A row carrying none of these is a result table row, never a claim or finding (evidence_contract.md).
CLAIM_FIELDS = frozenset({"evidence", "claim", "subject", "quote", "polarity", "bearing", "description", "verdict"})


def _stop_deadline():
    settings = _read_json(os.path.join(os.path.dirname(HERE), "settings.json"))
    timeouts = [hook["timeout"] for group in (settings.get("hooks") or {}).get("Stop", [])
                for hook in group.get("hooks", [])
                if "dispatch_table.py" in hook.get("command", "") and "--complete" in hook["command"]]
    return _STOP_STARTED + min(timeouts or [10]) - AUDIT_RESERVE


def _audit_check(rows, root, session_id, deadline):
    import verify_claims as vc

    class Expired(Exception):
        pass

    class Context(vc._Context):
        @property
        def timeout(self):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Expired()
            return remaining

        @timeout.setter
        def timeout(self, value):
            pass

    ctx = Context(root, session_id, None, None)
    report = {"status": "pass", "counts": {v: 0 for v in (vc.VERIFIED, vc.UNVERIFIED, vc.UNCHECKED)},
              "verdicts": {}, "errors": [], "unattempted": []}
    for row in rows:
        key = row.get("id")
        if not key or key in report["verdicts"]:
            report["errors"].append("missing or duplicate source key: %s" % key)
            continue
        if row.get("root"):
            ctx.root = vc.Path(row["root"])
        else:
            ctx.root = vc.Path(root)
        items = []
        for evidence in row.get("evidence") or []:
            try:
                item = vc.check_item(evidence, ctx)
            except Expired:
                item = {"kind": "command", "verdict": vc.UNCHECKED, "reason": "unattempted"}
            if item.get("reason") == "timeout" and vc.kind_of(evidence) == "command":
                item["reason"] = "unattempted"
            if item["reason"] == "unattempted" and key not in report["unattempted"]:
                report["unattempted"].append(key)
            items.append(item)
        verdict = vc.claim_verdict([i["verdict"] for i in items], row.get("polarity"))
        report["verdicts"][key] = {"verdict": verdict, "items": items}
        report["counts"][verdict] += 1
    if report["counts"][vc.UNVERIFIED] or report['counts'][vc.UNCHECKED] or report["errors"]:
        report["status"] = "fail"
    return report


def _audit_rows(value, label="", *, mode="claims"):
    """Keep engine source keys, not consolidated display ids or output positions."""
    import post_check
    if isinstance(value, str):
        # Like the in-run reader, a text result holds claims only in fenced blocks; JSON text such as a
        # fold digest's `applied` and `deferred` rows is never a claim.
        return post_check.result_claims(label, value, preserve=True)
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        # The host's list of agents' text returns: each holds claims only in fenced blocks, like one text result.
        rows, errors = [], []
        for index, item in enumerate(value, 1):
            found, bad = _audit_rows(item, "%s#%d" % (label, index), mode=mode)
            rows.extend(found)
            errors.extend(bad)
        return rows, errors
    if isinstance(value, list):
        values = value
    elif isinstance(value, dict):
        # An item the engine stamped (its key fields and applied verdict) is one row, never a container.
        stamped = value.get("lens") is not None and value.get("index") is not None and "verdict" in value
        values = [value] if stamped else value.get("claims", value.get("findings"))
        if not isinstance(values, list):
            rows, errors = [], []
            children = value.get("digests", value)
            for name, child in children.items():
                if name in ("verification", "perLens", "counts", "perAgent", "perTask"):
                    continue
                if isinstance(child, list) and child and all(
                        isinstance(item, dict) and not CLAIM_FIELDS.intersection(item) for item in child):
                    continue  # a result table (a probe's cells), not claims or findings
                if isinstance(child, (dict, str, list)):
                    found, bad = _audit_rows(child, name, mode=mode)
                    rows.extend(found)
                    errors.extend(bad)
            return rows, errors
    else:
        return [], []
    rows, errors = post_check.result_claims(label, values, preserve=True)
    for row in rows:
        if mode == "review":
            key = row.get("id")
        elif row.get("lens") is not None and row.get("index") is not None:
            key = "%s#%s" % (row["lens"], row["index"])
        else:
            key = row.get("__key") or row.get("id")
        row["id"] = key
    return rows, errors


def _in_run_report(verification, payload):
    """The complete report the run's close check wrote, or {}."""
    from pathlib import Path
    if not (verification and verification.get("report")):
        return {}
    record = Path(native_path(verification["report"]))
    if not record.is_absolute():
        record = Path(_session_base(payload)) / record
    return _read_json(str(record))


_BASES = {}


def _session_base(payload):
    """The root a repository-relative path in a run's record resolves against when the run recorded none: the
    checkout the payload's cwd lies in (the shell may sit in a subdirectory), else that cwd, else this checkout."""
    cwd = payload.get("cwd")
    if cwd not in _BASES:
        from _checkout_root import session_checkout
        _BASES[cwd] = session_checkout(payload) or cwd or os.path.dirname(os.path.dirname(HERE))
    return _BASES[cwd]


def _fold_subjects(specs, payload, repo_root=None):
    """Fold subjects from `{root, snapshot, files, newPaths?}` specs: a sidecar's fold_jobs.json or a native
    review's args.fold.subjects. A relative root or snapshot resolves against `repo_root` (a native review's
    args.fold.repoRoot, recorded at dispatch), else the session's checkout when Stop fires."""
    from pathlib import Path
    import fold_check
    base = Path(repo_root or _session_base(payload))

    def absolute(value):
        path = Path(str(value))
        return str(path if path.is_absolute() else base / path)

    return [fold_check.load_subject(absolute(spec["root"]), absolute(spec["snapshot"]), spec["files"],
                                   spec.get("newPaths") or []) for spec in specs]


_ABSENT = object()


def _audit_artifacts(rows, report_path, replay):
    """`rows` with each replayed evidence item's `artifact` set to a file holding the bytes the close checked, so
    the checker reads them instead of the file on disk. `replay(row, index, item)` answers `(key, data)`: `data`
    bytes, `_ABSENT` for a path the snapshot did not hold, or None when this item has no stored bytes. One file
    per key, however many items cite it."""
    from pathlib import Path
    artifacts, copied = {}, []
    for row in rows:
        evidence = row.get("evidence")
        if not isinstance(evidence, list):
            copied.append(row)
            continue
        rebuilt = []
        for index, item in enumerate(evidence):
            found = replay(row, index, item) if isinstance(item, dict) else None
            if found is None:
                rebuilt.append(item)
                continue
            key, data = found
            if key not in artifacts:
                target = Path(str(report_path) + ".snap") / str(len(artifacts))
                target.parent.mkdir(parents=True, exist_ok=True)
                if data is _ABSENT:
                    target = target.with_suffix(".absent")
                else:
                    target.write_bytes(data)
                artifacts[key] = str(target)
            rebuilt.append(dict(item, artifact=artifacts[key]))
        copied.append(dict(row, evidence=rebuilt))
    return copied


def _audit_snapshot_rows(rows, subjects, report_path):
    """Replay a folded review's file evidence against the subjects' pre-fold bytes, as post_check read them."""

    def replay(_row, _index, item):
        for index, subject in enumerate(subjects if isinstance(item.get("file"), str) else []):
            hits = subject.exact_hits(item["file"])
            if len(hits) == 1:
                data = subject.pre_bytes(hits[0])
                return (index, hits[0]), (_ABSENT if data is None else data)
        return None

    return _audit_artifacts(rows, report_path, replay)


def _row_key(row):
    """The key a close's report carries this row under: its source key where it has one (a sidecar's report is
    keyed by `sourceKey`), else the id `_audit_rows` gave it."""
    return row.get("sourceKey") or row.get("id")


def _audit_blob_rows(rows, report, report_path):
    """Replay file evidence against the blobs the close's check stored for it, so a fold or hand edit after the
    close does not read as a changed source. An item is matched to the close's checked item by row key and
    evidence position; a blob the store lacks leaves that item on the path, as before."""
    verdicts = (report or {}).get("verdicts") or {}
    wanted, paths = {}, {}
    for row in rows:
        entry = verdicts.get(_row_key(row))
        evidence, checked = row.get("evidence"), (entry or {}).get("items")
        if not isinstance(evidence, list) or not isinstance(checked, list) or len(checked) != len(evidence):
            continue
        for index, item in enumerate(checked):
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item.get("blobHash"):
                wanted[(_row_key(row), index)] = item["blobHash"]
                paths[item["blobHash"]] = item["path"]
    if not wanted:
        return rows
    import _checkout_root
    import session_audit_inputs
    by_repo = {}
    for sha, path in paths.items():
        repo = _checkout_root.nearest_checkout(path)
        if repo:
            by_repo.setdefault(repo, []).append(sha)
    bodies = {}
    for repo, shas in by_repo.items():
        found = session_audit_inputs.cat_file(repo, sorted(set(shas)), content=True)
        for sha, entry in zip(sorted(set(shas)), found):
            if entry is not None and entry[2] is not None:
                bodies[sha] = entry[2]

    def replay(row, index, _item):
        sha = wanted.get((_row_key(row), index))
        return (sha, bodies[sha]) if sha in bodies else None

    return _audit_artifacts(rows, report_path, replay)


def _sidecar_fold_specs(verification, payload):
    """The sidecar's recorded fold jobs, or [] when its close check read no sidecar directory."""
    from pathlib import Path
    flags = _in_run_report(verification, payload).get("source") or []
    if "--sidecar-dir" not in flags:
        return []
    directory = Path(flags[flags.index("--sidecar-dir") + 1])
    if not directory.is_absolute():
        directory = Path(_session_base(payload)) / directory
    jobs_path = directory / "fold_jobs.json"
    return json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.is_file() else []


def _rerun_verification(directory):
    """The verification a run's `verification_rerun.json` stands for, in the in-run block's shape, or None.
    The file is the report of a rerun of the close check over the run's directory (`_verifier_gap` names the
    command), so its status, counts and verdicts are the run's own."""
    path = directory / "verification_rerun.json"
    rerun = _read_json(str(path))
    verdicts = rerun.get("verdicts")
    if not isinstance(rerun.get("status"), str) or not isinstance(verdicts, dict):
        return None
    return {"status": rerun["status"], "counts": rerun.get("counts"), "report": str(path),
            "verdicts": {key: (item.get("verdict") if isinstance(item, dict) else item)
                         for key, item in verdicts.items()}}


def _audit_source(entry, session, payload):
    """(rows, applied rows, verification, report path, source errors), or None for no claims."""
    from pathlib import Path
    import post_check
    kind = entry.get("kind")
    args = entry.get("audit_args") or {}
    errors, original, specs = [], [], []
    if kind == "workflow":
        host = _read_json(os.path.join(session or "", "workflows", str(entry["id"]) + ".json"))
        value = host.get("result")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        # The host names a run by its engine's meta.name, which hyphenates the script basename.
        name = (entry.get("name") or host.get("workflowName") or "").replace("-", "_")
        directory = Path(entry.get("run_dir") or os.path.join(session, "subagents/workflows", entry["id"]))
        if isinstance(value, dict) and "error" in value and "verification" not in value:
            try:
                returned = post_check._journal_results(directory)
            except (post_check.Unusable, OSError, ValueError):
                returned = None
            if returned == []:
                return None  # the engine refused its args before any agent ran: nothing came back to check
        verification = value.get("verification") if isinstance(value, dict) else None
        if verification is None:
            # A split review's native seats return no verdict: its `--review-close` left the close's own claims and
            # verdict in this run's directory, and a run with none there never closed.
            closed = _read_json(str(directory / "review_close.json"))
            if isinstance(closed.get("verification"), dict):
                value, verification = closed, closed["verification"]
        rerun = None
        if verification is None:
            # The rerun this audit's own message names writes `verification_rerun.json` into the run directory.
            rerun = _rerun_verification(directory)
            verification = rerun
        # The close check records the mode and source it read; replaying them keeps the recompute on the
        # same rows and keys. A report from before that record falls back to what the engines' checks read.
        in_run = _in_run_report(verification, payload) if isinstance(verification, dict) else {}
        recorded = in_run.get("source")
        mode = "review" if name == "review_fanout" or in_run.get("mode") == "review" else "claims"
        applied, bad = _audit_rows(value, mode=mode)
        errors.extend(bad)
        if isinstance(verification, dict):
            verification = dict(verification, __previewIncomplete=(value.get('delivery') or {}).get('payloadComplete') is False,
                                __nonVerifiedInline=((value.get('delivery') or {}).get('processedState') or {}).get('nonVerifiedInline'),
                                __ownSource=not (recorded and "--findings" in recorded))
        required = (name in CHECKED_ENGINES or entry.get("verification_expected") or verification is not None
                    or bool(applied) or bool(bad))
        if not required:
            return None
        try:
            flags = list(recorded or ["--workflow-dir", str(directory)])
            if "--workflow-dir" in flags:
                named = Path(flags[flags.index("--workflow-dir") + 1])
                if named.resolve() != directory.resolve():
                    raise ValueError("in-run source names another run: %s" % named)
            if mode == "review":
                source_args = post_check.build_parser().parse_args([
                    "review", *flags, "--out", str(directory / "unused.json")])
                src = post_check.read_source(source_args)
                original = src.rows
                errors.extend(str(e) for e in src.errors)
                for job in src.jobs:
                    for row in job.get("rows") or []:
                        for candidate in original:
                            if candidate.get("id") == row.get("id"):
                                candidate["root"] = str(job["subject"].root)
            else:
                if not recorded and args.get("spillDir"):
                    spill = Path(args["spillDir"])
                    if not spill.is_absolute():
                        spill = Path(args.get("root") or _session_base(payload)) / spill
                    flags += ["--spill-dir", str(spill)]
                found, bad, _ = post_check.claims_rows(post_check.build_parser().parse_args([
                    "claims", *flags, "--out", str(directory / "unused.json")]))
                original.extend(found)
                errors.extend(bad)
        except (post_check.Unusable, OSError, ValueError) as exc:
            errors.append(str(exc))
        except SystemExit:
            errors.append("in-run source flags do not parse: %s" % flags)
        if not original and applied:
            # Structured engines may consolidate directly; check every returned item, and keep
            # the source-read error rather than pretending the original set was recovered.
            original = applied
        if rerun is not None:
            # The result applied no verdicts: the rerun is the verdict of record for every source row.
            stored = rerun["verdicts"]
            applied = [dict(row, verdict=stored.get(row.get("id")),
                            confidence="verified" if stored.get(row.get("id")) == "VERIFIED" else "unverified")
                       for row in original]
        if mode == "review" and isinstance(value, dict):
            counts = value.get("counts") or {}
            # `raw` counts the host's valid source findings; `total` counts consolidated views, fewer after a merge.
            # The journal also holds the findings the engine rejected, so recovery reads `raw` plus `rejected`.
            raw = counts.get("raw", counts.get("total"))
            if raw is not None:
                raw += counts.get("rejected") or 0
                if raw != len(original):
                    errors.append("host source count %s differs from %s recovered source findings" % (raw, len(original)))
        report_path = directory / "verification_audit.json"
        specs = ((args.get("fold") or {}).get("subjects") or []) if mode == "review" else []
        if "--sidecar-dir" in (recorded or []):
            try:
                specs = _sidecar_fold_specs(verification, payload)
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                errors.append("fold snapshot audit unavailable: %s" % exc)
    elif kind == "sidecar":
        record = entry.get("record")
        if not record:
            return None
        checked = Path(record + ".claims.json")
        if not checked.is_file():
            # Raw capture is only a presence detector; never a checked deliverable.
            import dispatch_result
            raw = Path(record + ".out")
            if not raw.is_file():
                return None
            capture = raw.read_text(encoding="utf-8", errors="replace")
            text = dispatch_result.final_message(capture) or capture
            if not post_check._BLOCK.search(text):
                return None
            import watch_records
            driver = watch_records.inventory_process(record, entry.get("inventory"))
            if driver and watch_records._process_line_gone(driver) is False:
                return None  # its fan-out driver writes the checked file after the seat exits
            value = {}
            errors.append("claims block exists but checked deliverable is absent: %s" % checked)
        else:
            value = json.loads(checked.read_text(encoding="utf-8"))
        applied, bad = _audit_rows(value)
        original = applied
        errors.extend(bad)
        verification = value.get("verification") if isinstance(value, dict) else None
        report_path = Path(record + ".verification_audit.json")
        try:
            specs = _sidecar_fold_specs(verification, payload)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            errors.append("fold snapshot audit unavailable: %s" % exc)
    elif kind == "agent":
        transcript = Path(session) / "subagents" / ("agent-%s.jsonl" % entry["id"])
        text = ""
        with transcript.open(encoding="utf-8") as fh:
            for line in fh:
                row = json.loads(line)
                if row.get("type") == "assistant":
                    content = (row.get("message") or {}).get("content") or []
                    if isinstance(content, list):
                        last = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                        if last:
                            text = last
        applied, bad = _audit_rows(text, _label(entry) or "agent")
        if not applied and not bad:
            return None
        original, errors, verification = applied, bad, None
        report_path = transcript.with_suffix(".verification_audit.json")
    else:
        return None
    if specs:
        import fold_check
        try:
            fold_root = (args.get("fold") or {}).get("repoRoot") if kind not in ("sidecar", "agent") else None
            original = _audit_snapshot_rows(original, _fold_subjects(specs, payload, fold_root), report_path)
        except (OSError, ValueError, KeyError, TypeError, IndexError, fold_check.Unusable) as exc:
            errors.append("fold snapshot audit unavailable: %s" % exc)
    elif isinstance(verification, dict) and verification.get("report"):
        # Any close whose check stored the blobs it read names its report here, a sidecar's close as much as a
        # run's; replaying them keeps a later hand edit from reading as a changed source. An older close stored
        # none, and its items stay on the path.
        try:
            original = _audit_blob_rows(original, _in_run_report(verification, payload), report_path)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            errors.append("close blob replay unavailable: %s" % exc)
    return original, applied, verification, report_path, errors


def _command_moved(old, new):
    before, now = old.get('inputs'), new.get('inputs')
    return (old.get('kind') == 'command' and old.get('verdict') == 'VERIFIED'
            and new.get('reason') == 'output-differs' and bool(before) and isinstance(now, dict)
            and before.keys() == now.keys() and before != now)


def _file_drift(before, checked):
    if checked['verdict'] != 'UNVERIFIED':
        return False
    original = before.get('items') or []
    current = checked['items']
    if len(original) != len(current) or not current:
        return False
    changed = False
    for old, new in zip(original, current):
        if new['verdict'] == 'VERIFIED':
            continue
        if new['kind'] == 'command':
            if not _command_moved(old, new):
                return False
            changed = True
            continue
        if (new['kind'] not in ('file', 'url') or new['verdict'] != 'UNVERIFIED'
                or new.get('reason') not in ('quote-absent', 'missing-file')
                or old.get('verdict') != 'VERIFIED' or not old.get('blobHash') or not old.get('path')
                or old['path'] != new.get('path') or old['blobHash'] == new.get('blobHash')):
            return False
        changed = True
    return changed


def _compare_applied(report, applied, verification, in_run):
    """Add to `report["mismatches"]` each way the verdicts the run applied differ from the audit's recompute."""
    supplied = (verification or {}).get("verdicts") or {}
    bounded = verification is not None and 'nonVerified' in verification
    if bounded:
        stored = in_run.get('verdicts') or {}
        supplied = {key: value.get('verdict') for key, value in stored.items() if isinstance(value, dict)}
        expected_ids = [key for key, verdict in supplied.items() if verdict != 'VERIFIED']
        inline_ids = verification.get('nonVerified')
        ids_match = (isinstance(inline_ids, list) and inline_ids == expected_ids[:len(inline_ids)]
                     if verification.get('__nonVerifiedInline') is False else inline_ids == expected_ids)
        if (not in_run or in_run.get('status') != verification.get('status')
                or in_run.get('counts') != verification.get('counts') or not ids_match):
            report['mismatches'].append('bounded verification differs from complete report')
    # A merged review view (`M<n>`) names its source ids in `merged_from` and carries their worst verdict.
    keys = [(key, row) for row in applied
            for key in (row["merged_from"] if isinstance(row.get("merged_from"), list) and row["merged_from"]
                        else [row["id"]])]
    applied_by_key = dict(keys)
    if len(applied_by_key) != len(keys):
        report["mismatches"].append("duplicate applied source keys")
    if set(supplied) != set(report["verdicts"]):
        report["mismatches"].append("verification source keys differ")
    preview = bounded and verification.get('__previewIncomplete')
    # A fold job's items are its author's claims, not the findings file its check read: there every
    # applied key must still hold a verdict, but not every verdict is applied.
    partial = preview or (verification and verification.get('__ownSource') is False)
    if (set(applied_by_key) - set(report['verdicts']) if partial else set(applied_by_key) != set(report['verdicts'])):
        report["mismatches"].append("applied source keys differ")
    expected_counts = {v: list(supplied.values()).count(v) for v in report["counts"]}
    if verification and verification.get("counts") != expected_counts:
        report["mismatches"].append("verification counts differ")
    if verification and verification.get("status") == "pass" and (expected_counts["UNVERIFIED"] or expected_counts['UNCHECKED']):
        report["mismatches"].append("pass contains non-VERIFIED claims")
    for key, checked in report["verdicts"].items():
        before = supplied.get(key)
        row = applied_by_key.get(key)
        shown = before
        if row is not None and isinstance(row.get("merged_from"), list) and row["merged_from"]:
            members = [supplied.get(member) for member in row["merged_from"]]
            shown = next((v for v in ("UNVERIFIED", "UNCHECKED", "VERIFIED") if v in members), "UNCHECKED")
        if not (partial and row is None) and (row is None or row.get("verdict") != shown or row.get("confidence") != ("verified" if shown == "VERIFIED" else "unverified")):
            report["mismatches"].append("%s: verdict/confidence not applied" % key)
        items = checked["items"]
        if key in report["unattempted"]:
            # Preserve the applied item only where no completed item already refutes it.
            if before in report["counts"] and not any(i["verdict"] == "UNVERIFIED" for i in items):
                report["counts"][checked["verdict"]] -= 1
                checked["verdict"] = before
                report["counts"][before] += 1
        if checked["verdict"] != before:
            drift = before == "VERIFIED" and _file_drift((in_run.get('verdicts') or {}).get(key) or {}, checked)
            if drift:
                report["drift"].append(key)
            else:
                report["mismatches"].append("%s: applied %s, recomputed %s" % (key, before, checked["verdict"]))


def _verifier_gap(entry, verification, in_run, report_path, payload):
    """Why the run's close check produced no verdicts: its status, the error text its report carries (or
    that the report is unreadable), and the command that reruns the check over the run's directory."""
    status = (verification or {}).get("status")
    named = (verification or {}).get("report")
    errors = [str(error) for error in in_run.get("errors") or []]
    if named and not in_run:
        errors.append("its report is unreadable at %s (resolved against %s)"
                      % (named, _session_base(payload)))
    gap = {"status": status or "absent", "errors": errors}
    if entry.get("kind") == "workflow":
        mode = "review" if (entry.get("name") or "").replace("-", "_") == "review_fanout" else "claims"
        directory = os.path.dirname(str(report_path)).replace("\\", "/")
        # Forward slashes, quoted: the agent runs this line in bash, which strips an unquoted backslash.
        gap["rerun"] = "python3 .claude/tools/post_check.py %s --workflow-dir %s --out %s" % (
            mode, shlex.quote(directory), shlex.quote(directory + "/verification_rerun.json"))
    return gap


STOPPED_STATES = ("killed", "cancelled", "stopped")


def _stopped_run(entry, session):
    """True when a TaskStop ended the workflow: it never reaches its verifier, so a missing one is no fault."""
    if entry.get("kind") != "workflow":
        return False
    host = _read_json(os.path.join(session or "", "workflows", str(entry["id"]) + ".json"))
    return host.get("status") in STOPPED_STATES


def _verification_audit(entry, session, payload):
    """Recompute, persist, then defer Stop once when D1's comparison requires it. A stopped run's audit is
    written for whoever reads its finished agents, and never defers Stop."""
    source = _audit_source(entry, session, payload)
    if source is None:
        return None
    path = _hook_state.state_path(payload.get("session_id"))
    claimed, existing = [], []
    key = entry.get("kind"), entry.get("id")

    def claim(state):
        for current in state.get(STATE_KEY) or []:
            if (current.get("kind"), current.get("id")) != key:
                continue
            if current.get("verification_audit"):
                existing.append(current["verification_audit"])
            else:
                current["verification_audit"] = {"outcome": "running"}
                claimed.append(True)
            break
    _hook_state.update_json_locked(path, claim)
    if not claimed:
        if existing:
            entry["verification_audit"] = existing[0]
        return None
    rows, applied, verification, report_path, errors = source
    root = (entry.get("audit_args") or {}).get("root") or _session_base(payload)
    report = _audit_check(rows, root, payload.get("session_id"), payload.get("_audit_deadline", _stop_deadline()))
    report["errors"].extend(errors)
    report.update(drift=[], mismatches=[], dispatchId=entry["id"])
    in_run = _in_run_report(verification, payload)
    stopped = _stopped_run(entry, session)
    if stopped:
        pass
    elif not verification or verification.get("status") not in ("pass", "fail"):
        report["verifier"] = _verifier_gap(entry, verification, in_run, report_path, payload)
    else:
        _compare_applied(report, applied, verification, in_run)
    report["outcome"] = ("stopped" if stopped else
                         "block" if report["mismatches"] or report["errors"] or report.get("verifier") else "match")
    if report["errors"] or report["counts"]["UNVERIFIED"] or report['counts']['UNCHECKED']:
        report["status"] = "fail"
    from pathlib import Path
    Path(report_path).parent.mkdir(parents=True, exist_ok=True)
    _hook_state.write_json_atomic(str(report_path), report)
    outcome = {"outcome": report["outcome"], "report": str(report_path)}

    def finish(state):
        for current in state.get(STATE_KEY) or []:
            if (current.get("kind"), current.get("id")) == (entry.get("kind"), entry.get("id")):
                current["verification_audit"] = outcome
    _hook_state.update_json_locked(path, finish)
    entry["verification_audit"] = outcome
    if report["outcome"] != "block":
        return None
    counts = ", ".join("%s=%s" % (v, n) for v, n in report["counts"].items())
    gap = report.get("verifier")
    if gap:
        return ("Verification audit: the verifier did not run (%s), so no claim carries a verdict. %s%s Report: %s. "
                "Read the source of every claim before acting (commands/agents/orchestrator_action_protocol.md "
                "Step 1.5). Recomputed against the current text, which a fold may have rewritten: %s.%s" % (
                    "status: " + gap["status"] if verification else "no verification block",
                    "In-run error: %s." % "; ".join(gap["errors"]) if gap["errors"] else "No error text was recorded.",
                    # A clean recompute is the rerun; only a recompute that hit source errors gains from another.
                    " Rerun it: %s." % gap["rerun"] if gap.get("rerun") and report["errors"] else "",
                    report_path, counts,
                    " Source errors: %s." % "; ".join(report["errors"]) if report["errors"] else ""))
    return ("Verification audit: %s. %s. Report: %s. Read the source of every non-VERIFIED claim before acting "
            "(commands/agents/orchestrator_action_protocol.md Step 1.5).%s" % (
                counts, "%s mismatch(es), %s source error(s)" % (len(report["mismatches"]), len(report["errors"])), report_path,
                " Unattempted commands (applied verdict retained): " + ", ".join(report["unattempted"]) if report["unattempted"] else ""))


def _om():
    sys.path.insert(0, TOOLS)
    import orchestration_metrics
    return orchestration_metrics


def _mr():
    sys.path.insert(0, TOOLS)
    import model_registry
    return model_registry


def _session_dir(payload):
    t = str(payload.get("transcript_path") or "")
    return t[:-len(".jsonl")] if t.endswith(".jsonl") else None


def _effort_level(payload):
    e = payload.get("effort")
    return e.get("level") if isinstance(e, dict) else None


def short(model):
    """`claude-haiku-4-5-20251001` → `haiku-4-5`; `claude-opus-5-5[1m]` → `opus-5-5`."""
    if not model:
        return UNKNOWN
    m = re.sub(r"\[[^\]]*\]$", "", str(model))
    m = re.sub(r"-\d{8}$", "", m)
    return m[len("claude-"):] if m.startswith("claude-") else m


LABELS_SHOWN = 8


def _table(title, rows):
    """`▶ title · model effort plan: labels` for the first group, one indented `model effort plan: labels` line
    per further group. A group is one model, effort and plan: the plan is the one the jobs pay on, so the owner
    tells one plan's draw from another's, and a row with no known plan names none. A job is named by model,
    effort, plan and task only; Claude Code prefixes every line of this message on the owner's screen, so a
    one-group launch is one line. A row is (label, model, effort, agent type, plan)."""
    groups = {}
    for label, model, effort, _agent_type, *plan in rows:
        groups.setdefault((str(model), str(effort), plan[0] if plan and plan[0] else None), []).append(str(label))
    lines = []
    for (model, effort, plan), labels in groups.items():
        shown = ", ".join(labels[:LABELS_SHOWN]) + (" +%d" % (len(labels) - LABELS_SHOWN) if len(labels) > LABELS_SHOWN else "")
        lines.append("%s %s%s: %s" % (model, effort, " " + plan if plan else "", shown))
    return "\n".join(["▶ %s · %s" % (title, lines[0])] + ["  " + line for line in lines[1:]])


def _launch_wait():
    """Seconds the launch hook may block the tool call. Effort exists nowhere until an agent's
    first API response, and a slow model answers well after a fast one, so the table never waits
    for every response."""
    return float(os.environ.get("DISPATCH_TABLE_LAUNCH_WAIT") or 3)


def _read_transcript(path):
    """(served model, recorded effort, responded) from an agent transcript. `responded` is True once
    an assistant record exists; a responded transcript with no effort means the model takes none."""
    if not os.path.isfile(path):
        return None, None, False
    served, effort = _om().transcript_identity(path)
    return served, effort, bool(served)


def _live_agents(run_dir, skip=()):
    """Agents a running Workflow has STARTED, in start order: [{id, label, type, requested, served,
    effort, responded}], from the run dir Claude Code writes as each agent starts (the per-run
    workflows/<runId>.json only appears when the run ends)."""
    if not run_dir or not os.path.isdir(run_dir):
        return []
    order = []
    for e in read_journal(run_dir)["events"]:
        if e["type"] == "started" and e["agentId"] and e["agentId"] not in order:
            order.append(e["agentId"])
    metas = {os.path.basename(p)[len("agent-"):-len(".meta.json")]: p
             for p in glob.glob(os.path.join(glob.escape(run_dir), "agent-*.meta.json"))}
    order += [aid for aid in sorted(metas) if aid not in order]
    agents = []
    for aid in order:
        if aid in skip:
            continue
        try:
            with open(metas[aid], encoding="utf-8") as fh:
                meta = json.load(fh)
        except (KeyError, OSError, ValueError):
            continue
        served, effort, responded = _read_transcript(os.path.join(run_dir, "agent-%s.jsonl" % aid))
        agents.append({"id": aid, "label": meta.get("description") or aid, "type": meta.get("agentType") or "?",
                       "requested": meta.get("model"), "served": served, "effort": effort, "responded": responded})
    return agents


QUIET_SECONDS = 0.75


def _unresolved_wait():
    """Seconds the launch may wait for agents whose effort only their first answer can show."""
    return float(os.environ.get("DISPATCH_TABLE_UNRESOLVED_WAIT") or 12)


def launch_grace():
    """Seconds after a launch call before its table entry is surely written: the launch wait plus the unresolved wait.
    `tools/watch_records.py`'s bare `--await-launch` waits this long."""
    return _launch_wait() + _unresolved_wait()


def _wait_for(predicate, seconds=None):
    """The value of `predicate()` — a (done, value) pair — once done, or when the wait runs out."""
    deadline = time.time() + (_launch_wait() if seconds is None else seconds)
    while True:
        done, value = predicate()
        if done or time.time() >= deadline:
            return value
        time.sleep(0.25)


def _wait_for_agents(run_dir, expected):
    """The started agents once the set is complete — `expected` agents, or (count unknown) no new agent
    for QUIET_SECONDS — and every started agent has responded, or when the launch wait runs out."""
    seen = {"count": -1, "since": time.time()}

    def settled():
        agents = _live_agents(run_dir)
        now = time.time()
        if len(agents) != seen["count"]:
            seen["count"], seen["since"] = len(agents), now
        all_in = (len(agents) >= expected) if expected else (agents and now - seen["since"] >= QUIET_SECONDS)
        return bool(all_in and all(a["responded"] for a in agents)), agents

    return _wait_for(settled)


def _job_for(label, jobs):
    """The args job a started agent belongs to: same label, or an engine prefix (`review:<key>`)."""
    for j in jobs:
        if label == j["label"] or str(label).endswith(":" + j["label"]):
            return j
    return None


def _row(label, display_model, pin_effort, agent_type, recorded=None, responded=False, model_for_effort=None, plan=None):
    """One table row. Effort, first found: `recorded` → `none` once the agent responded without one, or
    for a model that takes no effort → `pin_effort` (a `?` pin stays `?`) → `?`. `plan` is the plan the job pays on."""
    if recorded:
        effort = recorded
    elif responded or not _mr().takes_effort(model_for_effort or display_model):
        effort = NO_EFFORT
    else:
        effort = pin_effort or UNKNOWN
    return (label, display_model, effort, agent_type, plan)


def _agent_row(agent, jobs, declared=None):
    """(row, settled) for a started agent. Settled: it has answered, or its effort is an exact pin, so
    the row will not change; an unsettled row is re-reported at the next Stop.

    Model: the served id, else what the same pin resolved to for another agent of this run that
    already answered (`declared["models"]`), else the pin. Effort per `_row`, the pin taken from the
    args job → the script's literal pin for this label → the script's only literal effort → every
    literal effort the script declares (`low|medium`), for labels the script computes at runtime."""
    declared = declared or {}
    job = _job_for(agent["label"], jobs) or {}
    pin = job.get("model") or agent["requested"]
    model = agent["served"] or (declared.get("models") or {}).get(pin) or _resolved_id(pin) or pin
    candidates = (job.get("effort"), (declared.get("by_label") or {}).get(agent["label"]), declared.get("only"))
    pin_effort = next((c for c in candidates if c not in (None, UNKNOWN)), None)
    exact = pin_effort is not None
    if not exact and declared.get("all"):
        pin_effort = "|".join(declared["all"])
    row = _row(agent["label"], short(model), pin_effort, agent["type"], recorded=agent["effort"],
               responded=agent["responded"], model_for_effort=model, plan=_session_plan_name())
    return row, bool(agent["responded"] or exact)


def _declared(payload, agents):
    """What the dispatch declared beyond args: literal efforts in the script, and each model pin's
    resolved id. A pin resolves the same way for every agent of a run, so one answered agent settles
    it for all."""
    try:
        text = "\n".join(t for _, t in script_blobs(payload)[0])
    except Exception:
        text = ""
    by_label = _om().efforts_for({"script": text, "logs": []}) if text else {}
    literals = set(re.findall(r"\beffort\s*:\s*['\"`](\w+)['\"`]", text))
    models = {}
    for a in agents:
        if a["served"] and a["requested"]:
            models.setdefault(a["requested"], a["served"])
    return {"by_label": by_label, "only": next(iter(literals)) if len(literals) == 1 else None,
            "all": sorted(literals), "models": models}


def _resolved_id(pin):
    """The registry id `pin` (alias or id) names, or None when it names none (`inherit`, `?`, a typo)."""
    try:
        return _mr().resolve(pin)["id"]
    except Exception:
        return None


def _shown(pin):
    """The table's model cell for a pin no agent has answered yet: its registry version, shortened,
    so every row of a run shows one version per model (`opus` → `opus-5-5`); an unknown pin as written."""
    return short(_resolved_id(pin) or pin)


def shown_model(pin):
    """`_shown` for a caller outside this module."""
    return _shown(pin)


def workflow_pins(jobs):
    """`<model> · <effort> ×<count>, ...` for a Workflow's jobs, in first-seen order; empty with no jobs."""
    pins = {}
    for j in jobs or []:
        key = "%s · %s" % (_shown(j.get("model")), j.get("effort") or UNKNOWN)
        pins[key] = pins.get(key, 0) + 1
    return ", ".join("%s ×%d" % item for item in pins.items())


def workflow_finished(status):
    """True when a Workflow host record's `status` is a terminal state."""
    return status in DONE_STATES


def _registry_version(alias):
    """The registry's `version` (else id) for a sidecar alias: the model the launcher sends."""
    rid = _resolved_id(alias)
    if not rid:
        return alias
    try:
        return (_mr().row_by_id(rid) or {}).get("version") or rid
    except Exception:
        return rid


def _sidecar_shown(model):
    """A sidecar row's model cell: the launcher default as written, else the registry version."""
    return model if model == DEFAULT else short(_registry_version(model))


# ---------------------------------------------------------------- launch

def _launch_plan(launch):
    """The plan a direct sidecar launch pays, from the registry's launcher map; None when the script is
    shared or unregistered. A fan-out job's plan comes from its inventory row, not from here."""
    if launch.get("kind") != "sidecar" or not launch.get("launcher"):
        return None
    return _mr().plan_for_launcher(".claude/scripts/%s_sidecar.sh" % launch["launcher"])


def _jobs(payload):
    """[{label, model, effort, record?}] — `effort` is the value the job runs at: its pin, the engine
    default, the inherited session level, or UNKNOWN."""
    tool = payload.get("tool_name")
    if tool == "Bash":
        resp = payload.get("tool_response")
        output = "\n".join(str(resp.get(k) or "") for k in ("stdout", "stderr")) if isinstance(resp, dict) else str(resp or "")
        launches = _om().sidecar_launches(str((payload.get("tool_input") or {}).get("command") or ""),
                                         payload.get("cwd"), output=output)
        handoffs = [{"kind": "handoff", "label": s.get("label"), "labels": s.get("labels"),
                     "jobs_file": s.get("jobs_file")} for s in launches if s.get("kind") == "handoff"]
        launches = [s for s in launches if s.get("kind") != "handoff"]
        return handoffs + [{"label": s.get("label") or UNLABELED, "model": s.get("model") or DEFAULT,
                 "effort": s.get("effort") or DEFAULT, "launcher": s.get("launcher"),
                 "plan": _launch_plan(s),
                 "record": s.get("record") if s.get("kind") != "fanout" else None,
                 "fanout_dir": os.path.dirname(s["record"]) if s.get("kind") == "fanout" and s.get("record") else None,
                 "kind": s.get("kind"), "jobs_path": s.get("jobs_path"), "out_dir": s.get("out_dir"),
                 "repo": s.get("repo"),
                 "missing": s.get("missing")} for s in launches]
    level = _effort_level(payload) or UNKNOWN
    raw = dispatch_jobs(payload) or (script_jobs(payload) if tool == "Workflow" else [])
    out = []
    for j in raw:
        effort = j.get("effort")
        agent_type = j.get("agentType")
        out.append({"label": j["label"],
                    "model": j.get("model") if j.get("model") not in (None, "unresolved") else
                    ("inherit" if tool == "Agent" else UNKNOWN),
                    # A Workflow engine fills no omitted effort (it refuses the job); an Agent inherits the session's.
                    "effort": UNKNOWN if effort == "unresolved" else (effort or (level if tool == "Agent" else UNKNOWN)),
                    "agentType": UNKNOWN if agent_type == "unresolved" else (agent_type or "general-purpose")})
    return out


def _workflow_name(payload):
    resp = payload.get("tool_response") if isinstance(payload.get("tool_response"), dict) else {}
    ti = payload.get("tool_input") or {}
    path = str(ti.get("scriptPath") or ti.get("name") or "")
    return resp.get("workflowName") or (os.path.splitext(os.path.basename(path))[0] if path else "Workflow")


def _profile_lines(payload):
    """One `tools <label>:` line per dispatch that DECLARED a tool profile, or [] when none did.

    Silence is the honest reading of a call that named no kind, and it is not a default:
    `_dispatch_pins.profile_request` returns None there, and a recorded dispatch whose profile cannot
    be read is reported `unknown` rather than assumed. Native rows are `inherited` — the runtime
    restricts no per-child MCP — while a sidecar's `-G <kind>`/`-t` on the command line is the same
    strict profile its record carries, so the two are reconciled once the record exists.
    """
    out = []
    tool = payload.get("tool_name")
    if tool in ("Workflow", "Agent"):
        try:
            if tool == "Agent":
                # A standalone Agent declares its profile in the PROMPT header; the row carries no
                # args to read it from. An absent header declares nothing, so no line: a headerless
                # Agent call is the parent session's own subagent. A malformed header raises into the
                # caller's handler rather than being read as "no profile".
                ti = payload.get("tool_input") or {}
                request = agent_profile_request(ti)
                if request:
                    out.append(profile_line(str(ti.get("description") or "agent"),
                                            resolve_request(request, route="agent")))
                return out
            for job in dispatch_jobs(payload):
                # Per JOB, not per call: one job whose profile cannot resolve must not erase the
                # lines of the jobs beside it, which reads exactly like a call that declared none.
                try:
                    request = profile_request(job)
                    if request:
                        out.append(profile_line(job["label"], resolve_request(request)))
                except Exception as exc:
                    out.append("  tools %s: unresolved (%s)" % (job.get("label"), exc))
        except Exception as exc:
            out.append("  tools: unreadable (%s)" % exc)
        return out
    if payload.get("tool_name") != "Bash":
        return out
    command = str((payload.get("tool_input") or {}).get("command") or "")
    try:
        invocations = sidecar_argv.launcher_invocations(command)
    except Exception as exc:
        return ["  tools: unreadable (%s)" % exc]
    for inv in invocations:
        flags = sidecar_argv.sidecar_flags(inv.args)
        kind = flags.get("G") if isinstance(flags.get("G"), str) else None
        tools = flags.get("t") if isinstance(flags.get("t"), str) else ""
        if not kind and not tools:
            continue
        label = flags.get("l") if isinstance(flags.get("l"), str) else UNLABELED
        try:
            out.append(profile_line(label, resolve_request(
                {"kind": kind, "toolsCsv": tools}, enforcement=STRICT, route="launcher")))
        except Exception as exc:
            out.append("  tools %s: unresolved (%s)" % (label, exc))
    return out


def sidecar_entries(payload, jobs=None, now=None):
    """The entry builder shared by PostToolUse and the launcher's actual argv path."""
    entries, untracked, _ = _admit_sidecars(payload, jobs, now)
    return entries, untracked


def _admit_sidecars(payload, jobs=None, now=None):
    """(entries, untracked lines, unlaunched jobs): `unlaunched` are the jobs the call is known not to have
    started (a fan-out with no launch evidence, or a jobs file it refuses), which a launch line must not name."""
    jobs = _jobs(payload) if jobs is None else jobs
    now = time.time() if now is None else now
    resp = payload.get("tool_response") or {}
    unresolved = [j for j in jobs if any(_SHELL_VAR.search(str(j.get(k) or ""))
                  for k in ("record", "label", "jobs_path", "out_dir", "fanout_dir"))]
    jobs = [j for j in jobs if j not in unresolved]
    unreadable = [j for j in jobs if j.get("kind") == "fanout" and not j.get("fanout_dir") and not j.get("missing")]
    deferred = [j for j in jobs if j.get("kind") == "fanout" and not j.get("fanout_dir") and j.get("missing")]
    trackable = [j for j in jobs if (j.get("record") or j["label"] != UNLABELED)
                 and j not in unreadable and j not in deferred]
    call = payload.get("tool_use_id") or str(now)
    issued = _call_issued_at(payload.get("session_id"), call, payload.get("transcript_path"))
    if issued is None and payload.get("tool_use_id"):
        from sidecar_dispatch_context import CHECKS_KEY
        state = _hook_state.read_json_salvage(_hook_state.state_path(payload.get("session_id"))) or {}
        issued = next((r["entry"].get("issued_at") for r in state.get(CHECKS_KEY) or []
                       if r.get("call") == call), None)
    entries = [{"kind": "sidecar", "id": _fanout_entry_id(j["fanout_dir"], j["label"], call)
                if j.get("fanout_dir") else (j.get("record") or j["label"]),
                "record": j.get("record"), "fanout_dir": j.get("fanout_dir"),
                "task_id": None, "launched_at": now, "jobs": [j],
                "call": payload.get("tool_use_id")} for j in trackable]
    entries += [{"kind": "sidecar", "id": "deferred:%s:%s" % (j["jobs_path"], call), "record": None,
                 "fanout_dir": None, "task_id": resp.get("backgroundTaskId"), "launched_at": now, "jobs": [j],
                 "deferred": {"jobs_path": j["jobs_path"], "out_dir": j["out_dir"], "repo": j.get("repo"),
                              "call": call}}
                for j in deferred]
    for entry in entries:
        entry["writes"] = writes("Bash", payload.get("tool_input") or {}, _project_dir(payload))
        if issued is not None:
            entry["issued_at"] = issued
    output = str(resp.get("stdout") or "")
    driver_started = bool(re.search(r"(?m)^fan-out detached: driver pid \d+;", output))
    admitted = []
    for entry in entries:
        job = entry["jobs"][0]
        if (payload.get("hook_event_name") != "PostToolUse" or job.get("kind") != "fanout"
                or resp.get("backgroundTaskId")
                or (not entry.get("deferred") and (driver_started or
                    (issued is not None and _owned_records(entry, payload.get("session_id"), entries))))):
            admitted.append(entry)
    unlaunched = [j for entry in entries if entry not in admitted for j in entry["jobs"]] + unreadable
    untracked = ["⚠ %s: not tracked — its job path names a shell variable the hook cannot expand"
                 % j["label"] for j in unresolved]
    untracked += ["⚠ %s: not tracked — no fan-out launch was observed" % _label(entry)
                  for entry in entries if entry not in admitted]
    entries = admitted
    untracked += ["⚠ %s: not tracked — sidecar_fanout cannot read this jobs file, so it launches nothing"
                  % j["label"] for j in unreadable]
    untracked += ["%s: not written yet when this call returned; its jobs are tracked once it appears" % _label(entry)
                  for entry in entries if entry.get("deferred")]
    return entries, untracked, unlaunched


def _same_file(left, right, cwd=None):
    def norm(path):
        return os.path.normcase(os.path.abspath(os.path.join(cwd or _om()._PROJECT_DIR, str(path))))
    return bool(left and right) and norm(left) == norm(right)


def _handoff_entry(jobs_file, labels, call, launched_at, issued_at, writes=False):
    """The one pending `handoff` shape: `labels` the fan-out left for a Workflow call whose `args.jobsFile` is `jobs_file`."""
    return {"kind": "handoff", "id": "handoff:" + os.path.normcase(os.path.abspath(jobs_file)),
            "jobs_file": jobs_file, "labels": list(labels), "task_id": None, "launched_at": launched_at,
            "issued_at": issued_at, "call": call, "writes": bool(writes),
            "jobs": [{"label": label, "launcher": "native", "kind": "handoff"} for label in labels]}


def _handoff_entries(payload, handoffs, now):
    """One pending `handoff` entry per native args file: the jobs the fan-out left for a Workflow call. The
    matching Workflow launch clears it; a Stop past FANOUT_PREFLIGHT_S without one reports the jobs never started."""
    call = payload.get("tool_use_id") or str(now)
    issued = _call_issued_at(payload.get("session_id"), call, payload.get("transcript_path"))
    return [_handoff_entry(h["jobs_file"], h["labels"], call, now, issued if issued is not None else now)
            for h in handoffs]


def _adopt_native(pending):
    """(pending, changed): each fan-out sidecar entry that allocated no record and whose out dir's `native.args.json`
    now lists its label joins a `handoff` entry for that file. A detached or background call registers its jobs
    before the driver places any of them, so the file lands after the entry; left a sidecar, the job would be
    judged by an inventory a native job never writes."""
    groups, rest = {}, []
    for entry in pending:
        native = None
        if (isinstance(entry, dict) and entry.get("kind") == "sidecar" and entry.get("fanout_dir")
                and not entry.get("record") and _label(entry)):
            native, _labels = _om().native_handoff(entry["fanout_dir"], {_label(entry)})
        if native:
            groups.setdefault(native, []).append(entry)
        else:
            rest.append(entry)
    for jobs_file, entries in groups.items():
        same = next((e for e in rest if e.get("kind") == "handoff" and _same_file(e.get("jobs_file"), jobs_file)), None)
        labels = list(same.get("labels") or []) if same else []
        labels += [_label(e) for e in entries if _label(e) not in labels]
        first = min(entries, key=lambda e: float(e.get("issued_at") or e.get("launched_at") or 0))
        adopted = _handoff_entry(
            jobs_file, labels, first.get("call"), first.get("launched_at"),
            first.get("issued_at") or first.get("launched_at"), any(e.get("writes") for e in entries))
        if same:
            rest[rest.index(same)] = dict(same, labels=labels, jobs=adopted["jobs"])
        else:
            rest.append(adopted)
    return (rest, True) if groups else (pending, False)


def _handoff_line(entry):
    return "↪ %s: native, not a sidecar. Issue the NATIVE line's Workflow call as printed, args.jobsFile %s" % (
        ", ".join(entry["labels"]), str(entry["jobs_file"]).replace("\\", "/"))


def _register_handoffs(payload, entries):
    """Add `entries` to the pending table, one per id. True when every one was already there from this call."""
    repeat = []

    def merge(pending):
        for entry in entries:
            same = next((old for old in pending if old.get("kind") == "handoff" and old.get("id") == entry["id"]), None)
            repeat.append(bool(same and same.get("call") == entry["call"]))
            if same is None:
                pending.append(entry)
            else:
                pending[pending.index(same)] = entry
        return pending
    _update_pending(payload, merge, raising=True)
    return bool(repeat) and all(repeat)


def _clear_handoffs(payload, jobs):
    """Drop the pending hand-offs a Workflow launch took: the call's `args.jobsFile` names the native args file, or
    the call's jobs carry the labels (a hand-off keeps only the labels the call did not take)."""
    named = _call_args(payload.get("tool_input") or {}).get("jobsFile")
    labels = {j.get("label") for j in jobs}

    def drop(pending):
        kept = []
        for entry in _adopt_native(pending)[0]:
            if entry.get("kind") == "handoff":
                if _same_file(named, entry.get("jobs_file"), payload.get("cwd")):
                    continue
                left = [label for label in entry.get("labels") or [] if label not in labels]
                if len(left) < len(entry.get("labels") or []):
                    if not left:
                        continue
                    entry = dict(entry, labels=left, jobs=[j for j in entry.get("jobs") or [] if j.get("label") in left])
            kept.append(entry)
        return kept
    _update_pending(payload, drop)


def _handoff_since(entry, now):
    return float(entry.get("issued_at") or entry.get("launched_at") or now)


def _handoff_labels_left(entry, payload):
    """The hand-off's labels no later fan-out run of the same label took over (`watch_records.taken_over`): a
    label whose later run is launched is answered by it, as a superseded sidecar is."""
    pending = payload.get("_pending_sidecars") or []
    session_id = payload.get("session_id")
    since = _handoff_since(entry, time.time())
    launches = watch_records.clean_launch_rows(session_id)
    return [label for label in entry.get("labels") or []
            if not watch_records.taken_over(label, since, pending,
                                            lambda other: resolve_sidecar_record(other, session_id, pending),
                                            skip=entry, launches=launches)]


def _handoff_unissued(entry, now):
    """Why this hand-off's jobs will never start, or None while the session may still issue its Workflow call."""
    if now - _handoff_since(entry, now) < FANOUT_PREFLIGHT_S:
        return None
    return ("the fan-out handed them to a Workflow call with args.jobsFile %s, and none was issued within %d min"
            % (str(entry.get("jobs_file")).replace("\\", "/"), FANOUT_PREFLIGHT_S // 60))


def same_sidecar(left, right, session_id, pending):
    """Use the resolver's record path and label, including fan-out inventory ownership."""
    if left.get("kind") != "sidecar" or right.get("kind") != "sidecar":
        return False
    a = resolve_sidecar_record(left, session_id, pending)
    b = resolve_sidecar_record(right, session_id, pending)
    if a and b:
        return (os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
                and _label(left) == _label(right))
    return left.get("id") == right.get("id")


def register_sidecars(payload, entries, actual=False):
    """Merge hook and launcher observations under the state lock; keep one row per run. Returns True when
    every entry was already registered by this same tool call (a second hook run for it)."""
    repeat = []

    def merge(pending):
        for entry in entries:
            existing = next((old for old in pending if same_sidecar(old, entry, payload.get("session_id"),
                                                                   pending + entries)), None)
            if actual:
                entry["actual"] = True
                entry["call"] = existing.get("call") if existing else None
            repeat.append(bool(existing and entry.get("call") and existing.get("call") == entry["call"]))
            if existing is None:
                pending.append(entry)
                continue
            if not actual and entry.get("call"):
                existing["call"] = entry["call"]
            if actual:
                if existing.get("fanout_dir"):
                    existing.update(record=entry["record"], jobs=entry["jobs"], writes=entry["writes"], actual=True)
                else:
                    pending[pending.index(existing)] = entry
            elif entry.get("fanout_dir") and not existing.get("fanout_dir"):
                entry["launched_at"] = existing["launched_at"]
                if existing.get("actual"):
                    entry.update(record=existing["record"], jobs=existing["jobs"], writes=existing["writes"],
                                 actual=True)
                pending[pending.index(existing)] = entry
        return pending
    _update_pending(payload, merge, raising=True, launched=entries, actual=actual)
    return bool(repeat) and all(repeat)


def launch(payload):
    tool = payload.get("tool_name")
    if tool not in ("Workflow", "Agent", "Bash"):
        return None
    resp = payload.get("tool_response") if isinstance(payload.get("tool_response"), dict) else {}
    jobs = _jobs(payload)
    now = time.time()
    session = _session_dir(payload)
    if tool == "Workflow":
        _clear_handoffs(payload, jobs)
        run_id = resp.get("runId")
        run_dir = resp.get("transcriptDir") or os.path.join(session or "", "subagents", "workflows", str(run_id))
        agents = _wait_for_agents(run_dir, len(jobs) or None) if run_id else []
        declared = _declared(payload, agents)
        if any(not _agent_row(a, jobs, declared)[1] for a in agents):
            # An agent with no exact pin shows its real effort only once it answers: wait for it.
            agents = _wait_for(lambda: (all(x["responded"] for x in _live_agents(run_dir)),
                                        _live_agents(run_dir)), _unresolved_wait())
            declared = _declared(payload, agents)
        rows, reported = [], []
        for agent in agents:
            row, settled = _agent_row(agent, jobs, declared)
            rows.append(row)
            if settled:  # an unsettled row is re-reported at the next Stop
                reported.append(agent["id"])
        started = {_job_for(a["label"], jobs)["label"] for a in agents if _job_for(a["label"], jobs)}
        # Enumerated jobs not started yet: their pins are exactly what the engine will send.
        rows += [_row(j["label"], _shown(j["model"]), j["effort"], j["agentType"], model_for_effort=j["model"],
                      plan=_session_plan_name())
                 for j in jobs if j["label"] not in started and j["effort"] != UNKNOWN]
        reported += ["label:" + j["label"] for j in jobs]
        total = max(len(jobs), len(agents))
        title = "%d agent%s" % (total, "" if total == 1 else "s")
        if not jobs:
            title = "%d started" % len(agents)
        raw_args = (payload.get("tool_input") or {}).get("args") or {}
        if isinstance(raw_args, str):
            raw_args = json.loads(raw_args)
        if isinstance(raw_args, dict) and "argsFile" in raw_args:
            import pre_workflow_dispatch  # the engine runs the args this expansion yields
            raw_args = ((pre_workflow_dispatch.expand_args_file(payload) or {}).get("updatedInput") or {}).get(
                "args") or raw_args
        audit_args = {k: raw_args[k] for k in ("root", "spillDir", "fold") if k in raw_args}
        fold_args = raw_args.get("fold") if isinstance(raw_args.get("fold"), dict) else {}
        # The root the run's relative paths were written against, as its args name it.
        root = raw_args.get("root") or fold_args.get("repoRoot") or raw_args.get("__repoRoot")
        if root:
            audit_args["root"] = root
        entries = [{"kind": "workflow", "id": run_id, "task_id": resp.get("taskId"), "launched_at": now,
                    "name": _workflow_name(payload), "run_dir": run_dir, "reported": reported,
                    "declared": declared, "jobs": jobs, "audit_args": audit_args,
                    "verification_expected": bool(raw_args.get("__returns")) or any(
                        isinstance(job, dict) and (job.get("fold") or job.get("ledger"))
                        for job in raw_args.get("jobs") or [])}] if run_id else []
    elif tool == "Agent":
        title = "1 agent"
        entries = [{"kind": "agent", "id": resp.get("agentId"), "task_id": None, "launched_at": now,
                    "jobs": jobs}] if resp.get("agentId") else []
        transcript = os.path.join(session or "", "subagents", "agent-%s.jsonl" % resp.get("agentId"))

        def responded_yet():
            read = _read_transcript(transcript)
            return read[2] or not resp.get("agentId"), read

        served, effort, responded = _wait_for(responded_yet)
        served = served or resp.get("resolvedModel")
        rows = [_row(j["label"], short(served) if served else _shown(j["model"]), j["effort"], j["agentType"],
                     recorded=effort, responded=responded, model_for_effort=served or j["model"],
                     plan=_session_plan_name()) for j in jobs]
    else:
        handoffs = [j for j in jobs if j.get("kind") == "handoff"]
        jobs = [j for j in jobs if j.get("kind") != "handoff"]
        if not jobs and not handoffs:
            return None
        entries, untracked, unlaunched = _admit_sidecars(payload, jobs, now) if jobs else ([], [], [])
        jobs = [j for j in jobs if not any(j is u for u in unlaunched)]
        title = "%d sidecar%s" % (len(jobs), "" if len(jobs) == 1 else "s")
        entries += _handoff_entries(payload, handoffs, now)
        owner = {id(e["jobs"][0]): e for e in entries if e.get("jobs")}
        rows = [_row(j["label"], _sidecar_shown(j["model"]), j["effort"], "sidecar", model_for_effort=j["model"],
                     plan=_job_plan(owner.get(id(j)) or {"jobs": [j]}, payload.get("session_id"), entries))
                for j in jobs]
    for entry in entries:
        entry["writes"] = writes(tool, payload.get("tool_input") or {}, _project_dir(payload))
    handoff_only = bool(entries) and all(e["kind"] == "handoff" for e in entries)
    shown = [_table(title, rows) if rows else
             "▶ %s — the script computes its pins; each agent's row prints when it starts" % title]
    lines = [] if handoff_only or (tool == "Bash" and not jobs) else shown
    context = [_handoff_line(e) for e in entries if e["kind"] == "handoff"]
    lines.extend(untracked if tool == "Bash" else [])
    still_pending = []
    for entry in entries:
        # Workflows always launch async, and a background agent's transcript exists from its first
        # turn, so only a foreground result or a finished sidecar record can be complete here.
        if entry["kind"] == "workflow" or (entry["kind"] == "agent" and resp.get("status") != "completed"):
            still_pending.append(entry)
            continue
        found = _contradictions(entry, session, payload, foreground=True)
        if found is None:
            still_pending.append(entry)
        else:
            lines.extend(found)
            if _audit_source(entry, session, payload) is not None:
                still_pending.append(entry)
    handed = [e for e in still_pending if e["kind"] == "handoff"]
    still_pending = [e for e in still_pending if e["kind"] != "handoff"]
    if handed:
        again = _register_handoffs(payload, handed)
        if again and not still_pending and len(handed) == len(entries):
            return None
    if still_pending:
        if tool == "Bash":
            if register_sidecars(payload, still_pending) and len(still_pending) == len(entries) - len(handed):
                return None
        else:
            fresh = {(e["kind"], e["id"]) for e in still_pending}
            _update_pending(payload, lambda pending: [e for e in pending if (e.get("kind"), e.get("id")) not in fresh]
                            + still_pending)
    return "\n".join(lines), "\n".join(context)


# ---------------------------------------------------------------- completion

def _model_ok(requested, resolved, served, transport=None):
    """True / False, or None when there is nothing to compare."""
    if not served or requested in NOT_A_PIN or _candidates(requested):
        return None
    strip = lambda m: re.sub(r"\[[^\]]*\]$", "", str(m or ""))
    if resolved and strip(resolved) == strip(served):
        return True
    requested_id = _resolved_id(requested)
    if requested_id:
        try:
            if (_mr().row_by_id(served, transport=transport) or {}).get("id") == requested_id:
                return True
        except Exception:
            pass
    if str(requested).lower() in re.split(r"[-.:/_]", str(served).lower()):
        return True
    return not _om().model_mismatches([{"model": requested, "served_model": served}])


def _candidates(pin):
    """True for a pin that lists a fan-out job's candidate rows (`a|b`): no placement was printed, so nothing is asked."""
    return "|" in str(pin)


def _effort_ok(requested, served):
    if not served or requested in NOT_A_PIN or _candidates(requested):
        return None
    return served == requested


def _contradiction(job, resolved, served_model, served_effort, recorded, transport=None):
    """The ⚠ line for one job, or None when it ran as requested (or nothing contradicts it).
    `recorded`: the effort came from a transcript, so its absence means the model takes none."""
    model, effort = job.get("model") or UNKNOWN, job.get("effort") or UNKNOWN
    if _model_ok(model, resolved, served_model, transport=transport) is not False and _effort_ok(effort, served_effort) is not False:
        return None
    ran_effort = served_effort or (NO_EFFORT if recorded else UNKNOWN)
    return "⚠ %s ran %s · %s, asked %s · %s" % (job.get("label"), short(served_model), ran_effort,
                                               short(model) if model not in NOT_A_PIN else model, effort)


def _background_ids(payload, kind):
    ids = set()
    for t in payload.get("background_tasks") or []:
        if isinstance(t, dict) and (kind is None or t.get("type") == kind):
            ids.add(str(t.get("id")))
            if t.get("description"):
                ids.add(str(t.get("description")))
    return ids


def _contradictions(entry, session, payload, foreground=False, failed=None):
    """None while the dispatch is still running; once finished, its ⚠ lines ([] when it ran as asked). A sidecar
    that ended without a result adds its line to `failed` too, when one is passed."""
    kind = entry.get("kind")
    job = (entry.get("jobs") or [{}])[0]
    if kind == "workflow":
        return _workflow_contradictions(entry, session, payload)
    if kind == "agent":
        if not session:
            return None
        transcript = os.path.join(session, "subagents", "agent-%s.jsonl" % entry["id"])
        if not os.path.isfile(transcript):
            return None
        if not foreground and not _agent_finished(transcript, payload, {entry["id"], job.get("label")}):
            return None
        served, effort = _om().transcript_identity(transcript)
        line = _contradiction(job, None, served, effort, recorded=True)
        return [line] if line else []
    if kind == "sidecar":
        data = _sidecar_record(entry, payload)
        if data is None:
            return None
        if data is GONE:
            ended = ["⚠ " + watch_records.gone_text(job.get("label") or UNLABELED)]
            if failed is not None:
                failed.extend(ended)
            return ended
        if data is DIED or data.get("outcome") == ENDED:
            ended = ["⚠ sidecar %s ended without an exit file: its launcher was killed, so no record will "
                     "be written" % (job.get("label") or UNLABELED)] if data is DIED else [
                "⚠ sidecar %s ended before a result (exit %s): %s" % (
                    job.get("label") or UNLABELED, data.get("exitCode"), data.get("reason") or "no reason recorded")]
            if failed is not None:
                failed.extend(ended)
            return ended
        if data.get("attestedModel") or data.get("attestedEffort"):
            served, effort, recorded = data.get("attestedModel") or data.get("servedModel"), data.get("attestedEffort"), False
        else:
            served = data.get("servedModel")
            served = served if isinstance(served, str) or not served else "mixed:" + ",".join(served)
            effort, recorded = None, False
            # Only a native anthropic child talks to the model itself. A proxied child (codex,
            # deepseek, opencode) records its own client setting, not what the upstream served.
            # The record's transport is the paying plan; any plan of the anthropic route is native.
            plan = data.get("transport") or job.get("plan")
            native = _route_of(plan) == "anthropic"
            child = _transcript(data.get("sessionId"), plan) if native else None
            if child:
                child_model, effort = _om().transcript_identity(child)
                served, recorded = served or child_model, True
        line = _contradiction(job, data.get("requestedModel"), served, effort, recorded, transport=data.get("transport"))
        return [line] if line else []
    return None


def _workflow_contradictions(entry, session, payload):
    if not session:
        return None
    journal = os.path.join(session, "workflows", "%s.json" % entry["id"])
    if not os.path.isfile(journal):
        return None
    try:
        with open(journal, encoding="utf-8", errors="replace") as fh:
            run = json.load(fh)
    except ValueError:
        return None  # still being written at run end; the next Stop reads it whole
    status = (run if isinstance(run, dict) else {}).get("status")
    if status:
        if not workflow_finished(status):
            return None
    elif entry.get("task_id") in _background_ids(payload, "workflow"):
        return None
    requested = {j["label"]: j for j in entry.get("jobs") or []}
    lines = []
    for r in _om().run_rows(session, entry["id"]):
        job = dict(requested.get(r["label"]) or {"label": r["label"]})
        job.setdefault("model", r.get("model") or UNKNOWN)
        if job.get("effort") in (None, UNKNOWN) and r.get("requested_effort") not in (None, "?"):
            job["effort"] = r["requested_effort"]
        line = _contradiction(job, r.get("model"), r.get("served_model"), r.get("served_effort"), recorded=True)
        if line:
            lines.append(line)
    return lines


def resolve_sidecar_record(entry, session_id, pending=None):
    """A fan-out job's record: the `recordPath` its label has in the inventory its own launch wrote.

    Identity rule: an inventory belongs to the latest call issued before it was written, among this
    session's calls for its out dir and label, and a job's record is its label's path in the
    earliest inventory that belongs to its call. A call's issue time is its tool_use row in the
    session transcript, written before any PreToolUse hook or the command runs, so a launch never
    writes its inventory before its own call, and an inventory written earlier is an earlier
    launch's. An inventory whose job names its launching call (`call`) belongs to that call alone.
    `launched_at` plays no part: PostToolUse stamps it after a foreground call has
    finished or timed out, minutes after the fan-out wrote its inventory.

    A job whose record ended (its journal has an `ended` row) and whose call owns a later inventory naming its
    label resolves to that inventory's record: relaunching the same jobs file into the same out dir
    is the re-plan path (`sidecar_fanout.attempt_record_path`), and a process no hook saw may run it.

    `pending` supplies the other calls that can own an inventory. An entry whose issue time cannot
    be read stays unresolved. The answer is kept on the entry as `record` and `inventory`.
    """
    if not entry.get("fanout_dir"):
        return entry.get("record")
    session_id = owner_of(entry, session_id)
    record = entry.get("record")
    if record and watch_records.ended_code(record) is None:
        return record
    after = inventory_written(entry) if record else None
    if record and after is None:
        return record
    for written, path, found, launcher in _owned_records(entry, session_id, pending):
        if after is not None and written <= after:
            continue
        entry["record"], entry["inventory"] = found, path
        if launcher:
            for job in entry.get("jobs") or []:
                job["launcher"] = launcher
        if watch_records.ended_code(found) is None:
            break
        after = written
    return entry.get("record")


def _owned_records(entry, session_id, pending):
    """[(written, inventory, record, launcher)] for each inventory owned by `entry`'s call that names its
    label, oldest first (`resolve_sidecar_record`'s identity rule). `launcher` is None for an inventory
    written before jobs named one."""
    issued = _issued_at(entry, session_id)
    call = _call_of(entry)
    label, fanout_dir = _label(entry), os.path.normcase(os.path.abspath(entry["fanout_dir"]))
    rivals = [other for other in pending or ()
              if other is not entry and other.get("fanout_dir") and _label(other) == label
              and os.path.normcase(os.path.abspath(other["fanout_dir"])) == fanout_dir]
    if issued is None:
        # A launch whose hook payload carried no call id has no issue time. Alone for its out dir and
        # label, every inventory naming the label belongs to it; with a rival the owner is unknowable.
        if rivals:
            return []
        issued = 0.0
    later = [t for t in (_issued_at(other, session_id) for other in rivals) if t is not None and t > issued]
    owned = []
    for written, path in sorted(_inventories(entry["fanout_dir"])):
        if written < issued or any(t <= written for t in later):
            continue
        inventory = _read_json(path)
        if inventory.get("parentSessionId") != session_id:
            continue
        for job in inventory.get("jobs") or []:
            if job.get("label") == label and isinstance(job.get("recordPath"), str):
                if call and isinstance(job.get("call"), str) and job["call"] != call:
                    break  # the inventory names another call's launch: it is not this entry's
                record = job["recordPath"]
                if not os.path.isabs(record):
                    # An older inventory holds the path relative to the fan-out's cwd, not this
                    # hook's; the fan-out writes every record beside its inventory.
                    record = os.path.join(os.path.dirname(os.path.abspath(path)), os.path.basename(record))
                launcher = job.get("launcher")
                owned.append((written, path, record, launcher if isinstance(launcher, str) else None))
                break
    return owned


FANOUT_PREFLIGHT_S = watch_records.FANOUT_PREFLIGHT_S  # the window's basis lives with its definition
# A refused call whose label a later call launched is answered by that launch: the entry leaves without a line.
SUPERSEDED = "superseded"
# The command that writes the jobs file runs before the fan-out in the same call, so the file lands inside the
# same window the fan-out has to write its inventory: one bound, not a second guess. Past it, the producing
# call's liveness decides (`expand_deferred`), so a late file costs a keep, never a drop.
DEFERRED_GIVE_UP_S = FANOUT_PREFLIGHT_S


def _deferred_jobs(jobs_path):
    """(jobs, why): the parsed jobs list, or None with why it is missing (absent, or refused)."""
    try:
        with open(jobs_path, encoding="utf-8") as fh:
            return _om().fanout_spec_jobs(json.load(fh), jobs_path), "its jobs file was refused"
    except OSError:
        return None, "its jobs file never appeared"
    except ValueError:
        return None, "its jobs file was refused"


def _spill_dir(jobs_path):
    try:
        with open(jobs_path, encoding="utf-8") as fh:
            spill = json.load(fh).get("spillDir")
    except (OSError, ValueError, AttributeError):
        return None
    return spill if isinstance(spill, str) and spill else None


def _expanded(entry, labeled):
    d = entry["deferred"]
    # The launch read no spillDir from a file not yet written; sidecar_fanout refuses an --out-dir that differs from it.
    spill = _spill_dir(d["jobs_path"])
    out_dir = (sidecar_argv.fanout_out_dir(d["jobs_path"], None, spill, d.get("repo") or _om()._PROJECT_DIR)
               if spill else d["out_dir"])
    native_file, native = _om().native_handoff(out_dir, {job.get("label") for job in labeled})
    handoff = [_handoff_entry(native_file, native, d["call"], entry.get("launched_at"),
                              entry.get("issued_at") or entry.get("launched_at"), entry.get("writes"))] if native else []
    return handoff + [{"kind": "sidecar", "id": _fanout_entry_id(out_dir, job.get("label"), d["call"]),
             "record": None, "fanout_dir": out_dir, "task_id": None,
             "writes": bool(entry.get("writes") or author_writes(job)),
             "launched_at": entry.get("launched_at"), "issued_at": entry.get("issued_at"),
             "jobs": [dict(zip(("model", "effort"), (p or DEFAULT for p in _om().fanout_job_pin(job))),
                           label=job.get("label"), launcher=str(job.get("transport") or "sidecar_fanout"),
                           record=None, fanout_dir=out_dir, kind="fanout")]}
            for job in labeled if job.get("label") not in native]


def expand_deferred(session_id, now=None, live=None):
    """Replace each deferred fan-out entry whose jobs file now parses with one entry per job (the shape a
    readable launch registers); drop one whose file lists no labeled job. A file still absent or refused after
    DEFERRED_GIVE_UP_S (a writer may be mid-write until then) is judged by its producing call, the background
    task `task_id`, against `live` (the ids a Stop payload's `background_tasks` lists; None for a reader
    without them, which keeps the entry for one that has them): still running keeps the entry until
    STALE_SECONDS; ended means the fan-out launched nothing. With no task id, or past STALE_SECONDS, the
    outcome is unknown and the entry moves to UNKNOWN_KEY, where it expands if its file appears before
    STALE_SECONDS. Each outcome is queued under GONE_KEY as a report line for the next
    `complete`, whichever reader decided it. Readers go through `read_table`, which calls this first."""
    now = time.time() if now is None else now
    notes = []

    def change(entries, unknown):
        notes.clear()
        out, parked = [], []
        for e in entries:
            d = e.get("deferred") if isinstance(e, dict) else None
            if not d:
                out.append(e)
                continue
            name = os.path.basename(d["jobs_path"])
            jobs, why = _deferred_jobs(d["jobs_path"])
            labeled = [job for job in jobs or [] if job.get("label")]
            if jobs is not None:
                out += _expanded(e, labeled)
                if not labeled:
                    notes.append("%s: its jobs file lists no labeled job, so the fan-out launched nothing" % name)
                continue
            age = now - float(e.get("launched_at") or now)
            task = e.get("task_id")
            if age <= DEFERRED_GIVE_UP_S or (task and (live is None or str(task) in live) and age <= STALE_SECONDS):
                out.append(e)
            elif task and live is not None and str(task) not in live:
                notes.append("%s: %s, so the fan-out launched nothing" % (name, why))
            else:
                parked.append(e)
                notes.append("%s: %s after %d min, and its producing call cannot be checked, so whether the "
                             "fan-out launched is unknown; its jobs are tracked if the file appears"
                             % (name, why, DEFERRED_GIVE_UP_S // 60))
        for e in unknown:
            name = os.path.basename(e["deferred"]["jobs_path"])
            jobs, _why = _deferred_jobs(e["deferred"]["jobs_path"])
            labeled = [job for job in jobs or [] if job.get("label")]
            if labeled:
                out += _expanded(e, labeled)
                notes.append("%s: its jobs file appeared late; its %d job(s) are tracked now" % (name, len(labeled)))
            elif jobs is None and now - float(e.get("launched_at") or now) <= STALE_SECONDS:
                parked.append(e)
        return out, parked

    state = _hook_state.read_json_salvage(_hook_state.state_path(session_id)) or {}
    if state.get(UNKNOWN_KEY) or any(isinstance(e, dict) and e.get("deferred") for e in state.get(STATE_KEY) or []):
        def updater(state):
            pending, parked = change(state.get(STATE_KEY) or [], state.get(UNKNOWN_KEY) or [])
            state[STATE_KEY] = pending[-MAX_PENDING:]
            if parked:
                state[UNKNOWN_KEY] = parked[-MAX_PENDING:]
            else:
                state.pop(UNKNOWN_KEY, None)
            if notes:
                state[GONE_KEY] = (state.get(GONE_KEY) or []) + notes
        _hook_state.update_json_locked(_hook_state.state_path(session_id), updater)


ADOPTED_KEY = "adopted_from"  # on an adopted entry: the session whose call launched it


def owner_of(entry, session_id):
    """The session whose call launched `entry`. An adopted entry sits in the picking-up session's table, but its
    inventories and ledger rows carry the launching session's id, so every lookup by session reads this."""
    return entry.get(ADOPTED_KEY) or session_id


def _host_gone(session_id):
    """`reap.host_gone`: True only when a readable process table proves no live host serves the session."""
    try:
        import reap
        return reap.host_gone(session_id)
    except Exception:
        return False


def adopt_sidecars(from_session, to_session, host_gone=None):
    """Move `from_session`'s running sidecar entries into `to_session`'s table, so the watcher the picking-up
    session arms wakes on each end. Returns the entries moved.

    Only a session with no live host is taken from: a live one still receives its own wakes. Only a job whose
    record is still running moves; an ended one has nothing left to wake for, and its result is the digest's to
    report. Each moved entry names its launcher in `adopted_from`. The entry lands in the new state before it
    leaves the old, so a crash between the two writes duplicates a job and never loses one. `host_gone(sid)`
    replaces the process-table test for a proof."""
    if not from_session or not to_session or from_session == to_session:
        return []
    if not (host_gone or _host_gone)(from_session):
        return []
    old_path = _hook_state.state_path(from_session)
    held = [e for e in _hook_state.read_json_salvage(old_path).get(STATE_KEY) or []
            if isinstance(e, dict) and e.get("kind") == "sidecar" and not e.get("deferred")]
    moving = []
    for entry in held:
        record = resolve_sidecar_record(entry, from_session, held)
        if record and watch_records.record_state(record, entry.get("inventory"))[0] == "WATCH":
            moving.append(dict(entry, **{ADOPTED_KEY: owner_of(entry, from_session)}))
    if not moving:
        return []
    ids = {e.get("id") for e in moving}

    def take(state):
        have = {e.get("id") for e in state.get(STATE_KEY) or [] if isinstance(e, dict)}
        state[STATE_KEY] = ((state.get(STATE_KEY) or []) + [e for e in moving if e.get("id") not in have])[-MAX_PENDING:]

    def leave(state):
        state[STATE_KEY] = [e for e in state.get(STATE_KEY) or [] if not (isinstance(e, dict) and e.get("id") in ids)]

    _hook_state.update_json_locked(_hook_state.state_path(to_session), take, raising=True)
    _hook_state.update_json_locked(old_path, leave, raising=True)
    return moving


def read_table(session_id, live=None):
    """This session's hook state with every deferred fan-out entry expanded or dropped: the one way to
    read the pending table, so no reader sees a deferred entry that can never resolve. `live` is
    expand_deferred's set of running background task ids, when the caller has one."""
    expand_deferred(session_id, live=live)
    path = _hook_state.state_path(session_id)
    state = _hook_state.read_json_salvage(path) or {}
    if _adopt_native(state.get(STATE_KEY) or [])[1]:
        _hook_state.update_json_locked(
            path, lambda st: st.__setitem__(STATE_KEY, _adopt_native(st.get(STATE_KEY) or [])[0]))
        state = _hook_state.read_json_salvage(path) or {}
    return state


def _take_gone(path):
    gone = []

    def updater(state):
        gone[:] = state.pop(GONE_KEY, None) or []
    _hook_state.update_json_locked(path, updater)
    return gone


def _label(entry):
    return (entry.get("jobs") or [{}])[0].get("label")


def _inventories(fanout_dir):
    """[(mtime, path)] for every fan-out inventory in `fanout_dir`."""
    found = []
    for path in glob.glob(os.path.join(glob.escape(fanout_dir), "fanout-*.inventory.json")):
        try:
            found.append((os.path.getmtime(path), path))
        except OSError:
            continue
    return found


def _read_json(path):
    """The JSON object at `path`, or {} when it is absent, unreadable or not an object. A fan-out saves its
    inventory by renaming a temp file over it, and Windows refuses a read in that instant: a refused read is
    tried three times, like `watch_records.inventory_written`, before the file counts as unreadable."""
    data = None
    for attempt in range(3):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            break
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError):
            if attempt < 2:
                time.sleep(0.005)
    return data if isinstance(data, dict) else {}


def _fanout_entry_id(fanout_dir, label, call):
    return "%s:%s:%s" % (fanout_dir, label, call)


def _call_of(entry):
    """The tool_use id that registered a fan-out `entry` (its id's suffix), or None."""
    prefix = _fanout_entry_id(entry.get("fanout_dir"), _label(entry), "")
    ident = str(entry.get("id") or "")
    if not entry.get("fanout_dir") or not ident.startswith(prefix) or len(ident) == len(prefix):
        return None
    return ident[len(prefix):]


def _issued_at(entry, session_id):
    """Epoch seconds at which the call that registered `entry` was issued, or None.

    Launch stamps `issued_at`. A fan-out entry without it (registered before the stamp existed)
    is looked up by the call its id names."""
    if entry.get("issued_at") is not None:
        return float(entry["issued_at"])
    prefix = _fanout_entry_id(entry.get("fanout_dir"), _label(entry), "")
    ident = str(entry.get("id") or "")
    if not entry.get("fanout_dir") or not ident.startswith(prefix):
        return None
    issued = _call_issued_at(session_id, ident[len(prefix):])
    if issued is not None:
        entry["issued_at"] = issued
    return issued


def _call_issued_at(session_id, call, transcript=None):
    """The timestamp of the assistant row whose tool_use block has id `call`, or None when the
    transcript (`transcript`, else the session's own under the projects root) has no such row."""
    key = (session_id, call)
    if key not in _ISSUED:
        path = transcript if transcript and os.path.isfile(transcript) else _transcript(session_id)
        _ISSUED[key] = _tool_use_time(path, call) if path and call else None
    return _ISSUED[key]


def _tool_use_time(path, call):
    needle = call.encode("utf-8")
    try:
        with open(path, "rb") as fh:
            for line in fh:
                if needle not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                content = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
                if row.get("type") == "assistant" and isinstance(content, list) and any(
                        isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") == call
                        for b in content):
                    return _epoch(row.get("timestamp")) or None
    except OSError:
        return None
    return None


def _never_started(entry, payload):
    """Why this job will never start, or None: its record has no launcher pid and the fan-out process
    whose inventory allocated it is gone, or its fan-out call ended without writing an inventory."""
    record = resolve_sidecar_record(entry, payload.get("session_id"), payload.get("_pending_sidecars"))
    if not record and entry.get("fanout_dir"):
        return _launched_nothing(entry, payload)
    if not record or not entry.get("inventory") or os.path.isfile(record + ".pid"):
        return None
    inventory = _read_json(entry["inventory"])
    if _process_line_gone(inventory.get("fanoutProcess")) is not True:
        return None
    fanout = inventory.get("fanoutId") or os.path.basename(entry["inventory"])[len("fanout-"):-len(".inventory.json")]
    return "fan-out %s ended before launching it" % fanout


def _launched_nothing(entry, payload):
    """The reason when the fan-out call that registered `entry` ended and nothing it launched names the
    job's label: the fan-out refused in preflight. None while that call may still write an inventory: a live
    background task, or inside FANOUT_PREFLIGHT_S of its issue with no launch-refused.txt written since. That file
    is the observed refusal, so it ends the window early. SUPERSEDED when `watch_records.superseded` answers for
    it: a refusal file in its out dir names its label, or a later-issued run of the same label allocated a record
    in any out dir."""
    pending = payload.get("_pending_sidecars") or []
    issued = _issued_at(entry, payload.get("session_id"))
    if issued is not None:
        entry["issued_at"] = issued
    since = issued if issued is not None else float(entry.get("launched_at") or time.time())
    refused = os.path.join(entry["fanout_dir"], "launch-refused.txt")
    live = _background_ids(payload, None)
    if watch_records.superseded(
            entry, pending, live_ids=live,
            resolve=lambda other: resolve_sidecar_record(other, payload.get("session_id"), pending)):
        return SUPERSEDED
    if entry.get("task_id") and str(entry["task_id"]) in live:
        return None
    if watch_records.call_open(entry, live) and not _refusal_since(refused, since):
        return None
    label = _label(entry)
    for written, path in _inventories(entry["fanout_dir"]):
        if (issued is None or written >= issued) and any(
                job.get("label") == label for job in _read_json(path).get("jobs") or []):
            return None
    left_refusal = _refusal_since(refused, since)
    where = ("%s names the refusal" % refused.replace("\\", "/") if left_refusal
             else "the call's output names the refusal")
    if left_refusal:
        return "its fan-out call wrote no inventory and left a refusal, so it launched nothing; %s" % where
    return ("its fan-out call wrote no inventory within %d min, so it launched nothing; %s"
            % (FANOUT_PREFLIGHT_S // 60, where))


def _refusal_since(path, since):
    try:
        return os.path.getmtime(path) >= since
    except OSError:
        return False


def _sidecar_record(entry, payload):
    """The finished run's record (or its ledger row), {} when only the end is recorded, None while
    running, DIED when its launcher is gone without having written either, GONE when its record's directory
    was deleted and no ledger row answers for it. A finished writer seat waits for a live fan-out only while it runs a stage after its seats
    (a review's post-check or fold), or its legacy inventory does not say."""
    resolve_sidecar_record(entry, payload.get("session_id"), payload.get("_pending_sidecars"))
    if writer_launcher_running(entry):
        return None
    found = _sidecar_evidence(entry, payload)
    record = entry.get("record")
    launched = entry.get("issued_at") or entry.get("launched_at")
    if found is None and record and watch_records.record_state(record, entry.get("inventory"), launched)[0] == "GONE":
        return GONE
    if found is None and _launcher_gone(record):
        # Re-read once: a launcher that wrote its exit file and then exited is finished, not killed.
        found = _sidecar_evidence(entry, payload)
        return DIED if found is None else found
    return found


def _sidecar_evidence(entry, payload):
    record = entry.get("record")
    if record and os.path.isfile(record):
        try:
            with open(record, encoding="utf-8") as fh:
                return json.load(fh)
        except ValueError:
            pass
    exited = bool(record) and watch_records.ended_code(record) is not None
    if entry.get("fanout_dir") and not exited:
        return None
    since = _issued_at(entry, payload.get("session_id"))
    if since is None:  # no readable issue time: fall back to the later, stricter bound
        since = entry.get("launched_at")
    written = inventory_written(entry)
    if written is not None and (since is None or written > float(since)):
        since = written  # a relaunched attempt's row follows its own inventory, never the earlier attempt's
    row = _ledger_row(payload.get("session_id"), _label(entry), since)
    if entry.get("fanout_dir"):
        return row if row is not None and row.get("outcome") == ENDED else {}
    if row is not None:
        return row
    return {} if exited else None


def _route_of(plan):
    try:
        return _mr().route_of(plan)
    except Exception:
        return plan


def _projects_root(plan=None):
    """The projects root holding a transcript: `plan`'s login (a sidecar child's paying plan), else
    this session's own (CLAUDE_CONFIG_DIR). CLAUDE_PROJECTS_ROOT overrides this session's root and
    the default login's; a child on another plan's login always reads that login's."""
    override = os.environ.get("CLAUDE_PROJECTS_ROOT")
    if not plan and override:
        return override
    try:
        import _logins
        config_dir = ((_mr().transport_meta(plan) or {}).get("configDir") if plan
                      else os.environ.get("CLAUDE_CONFIG_DIR"))
        if config_dir and not _logins.is_default_login(config_dir):
            return _logins.projects_dir(config_dir)
    except Exception:
        pass
    return override or os.path.expanduser("~/.claude/projects")


def _transcript(session_id, plan=None):
    """A session's transcript path through `_logins.find_session_transcript`, current login first. An
    explicit paying plan or root stays scoped to that root."""
    if not session_id:
        return None
    import _logins
    scoped = [_projects_root(plan)] if plan or os.environ.get("CLAUDE_PROJECTS_ROOT") else None
    found = _logins.find_session_transcript(session_id, scoped)
    return str(found) if found else None


def _agent_finished(transcript, payload, ids):
    """True when the agent has left `background_tasks` and either its last assistant record ended
    its turn (`stop_reason: end_turn`), an assistant record called SubagentHandback (this client's final
    report, recorded with no end_turn row), or its transcript has been silent QUIET_AGENT_SECONDS: an
    agent killed, errored or cut off at max_tokens never records end_turn."""
    if ids & _background_ids(payload, "subagent"):
        return False
    try:
        if time.time() - os.path.getmtime(transcript) > QUIET_AGENT_SECONDS:
            return True
    except OSError:
        return False
    last = None
    with open(transcript, encoding="utf-8") as fh:
        for line in fh:
            if '"assistant"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") == "assistant":
                last = row
                if _handed_back(row):
                    return True
    return bool(last) and (last.get("message") or {}).get("stop_reason") == "end_turn"


def _handed_back(row):
    """True when an assistant record calls SubagentHandback, the report that ends a subagent's job."""
    content = (row.get("message") or {}).get("content")
    return isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "SubagentHandback"
        for block in content)


def _ledger_row(session_id, label, since=None):
    """The last ledger row for this session and label written at or after `since` (epoch seconds):
    a reused label must not answer for a new launch with the previous run's row."""
    if not session_id or not label:
        return None
    found = None
    try:
        for line in spend_ledger.iter_lines(ledger_path(), since=since, needle=json.dumps(session_id)):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (isinstance(row, dict) and row.get("parentSessionId") == session_id and row.get("label") == label
                    and (since is None or _epoch(row.get("timestamp")) >= float(since))):
                found = row
    except OSError:
        return None
    return found


def _uncovered_sidecars(running, session_id):
    """The running sidecar entries no live watcher covers (`watch_records._covered`).

    An entry whose record is not resolved yet is uncovered too: it is running, and no watcher names
    it. A fan-out job is resolved here the same way completion resolves it, once per entry.
    """
    state = _hook_state.read_json_salvage(_hook_state.state_path(session_id)) or {}
    watchers = state.get("sidecar_watchers") or []
    inflight = watch_records.wake_inflight(state)
    uncovered = []
    for entry in running:
        if entry.get("kind") != "sidecar":
            continue
        resolve_sidecar_record(entry, session_id, running)
        if not inflight and not _covered(entry.get("record"), watchers):
            uncovered.append(entry)
    return uncovered


@functools.lru_cache(maxsize=1)
def _ps_pids():
    """The pids `ps -e` lists, or None when it cannot run: a roster writes its Git Bash (MSYS) pid, which `ps` lists.
    Cached once per process: each Stop runs this hook as a fresh process, so the one snapshot is that Stop's.
    A long-lived importer must call `_ps_pids.cache_clear()` before each check."""
    try:
        out = subprocess.run([_msys.tool("ps"), "-e"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {int(line.split()[0]) for line in out.splitlines()[1:] if line.split() and line.split()[0].isdigit()}


def _ps_alive():
    """`roster_states`'s pid_alive over one `ps -e` set, or None to let it probe each pid itself."""
    pids = _ps_pids()
    return None if pids is None else (lambda pid: pid in pids)


def _any_roster_pid_alive():
    """True when some roster is LIVE by its `<logs>/<name>.pid`: the cheap gate before the ownership read.
    False where no bench plugin is configured, since only that plugin starts rosters. An unreadable plugin
    raises `adaptation.PluginUnreadable`, which `_unwatched_rosters_reason` reports as a lost check."""
    bench = adaptation.plugin_entry(CLAUDE_DIR, "bench")
    if bench is None or not bench.has_rosters():
        return False
    pid_alive = _ps_alive()
    return pid_alive is None or any(row["state"] == "LIVE" for row in bench.rosters(pid_alive))


def _unwatched_rosters_reason(payload):
    """(block reason, note). The reason is set when a bench roster this session started is live and no
    session-wide watcher runs. A roster registers no sidecar entry (its seats run as
    SIDECAR_DISPATCH_OWNER=bench), so only the session watcher's own roster poll
    (`watch_records.session_rosters`) sees it. A failed roster read never blocks the stop: it returns no
    reason and a note naming the lost check, which `complete` shows the owner."""
    session_id = payload.get("session_id")
    if payload.get("stop_hook_active") or not session_id:
        return None, None
    try:
        state = _hook_state.read_json_salvage(_hook_state.state_path(session_id)) or {}
        if watch_records.session_covered(state) or not _any_roster_pid_alive():
            return None, None
        verdicts = dict(state.get(ROSTER_OWNER_KEY) or {})
        known = dict(verdicts)
        units = watch_records.session_rosters(session_id, pid_alive=_ps_alive(), verdicts=verdicts)()
        if verdicts != known:
            _hook_state.update_json_locked(_hook_state.state_path(session_id),
                                           lambda st: st.setdefault(ROSTER_OWNER_KEY, {}).update(verdicts))
        live = sorted(name[len("roster:"):] for name, unit in units.items()
                      if (unit.get("roster") or {}).get("state") == "LIVE")
    except Exception as exc:
        return None, ("⚠ the bench roster check did not run (%s: %s); a live roster this session started "
                      "would go unwatched. If one is live, arm `%s` %s." % (type(exc).__name__, exc, watch_records.ARM_COMMAND, watch_records.ARM_CALL))
    return (NO_WATCHER_ROSTER_REASON % ", ".join(live) if live else None), None


def _unwatched_shells_reason(payload):
    """(block reason, note). The reason is set when a Bash background task of this session runs and no session-wide
    watcher is armed. The watcher counts such a task as live work and checks in on it inside the prompt cache; its end
    is the client's own notification, which the watcher never repeats, so only the arm is missing. A payload carrying a
    background task list first records its ids (`watch_records.record_client_live`) for the watcher and the pane, which
    get no payload; a payload with none records and names nothing. A failed read never blocks the stop: it returns no
    reason and a note naming the lost check, and a failed recording adds its own note beside the block decision."""
    session_id = payload.get("session_id")
    if payload.get("stop_hook_active") or not session_id:
        return None, None
    live = {str(t.get("id")) for t in payload.get("background_tasks") or [] if isinstance(t, dict) and t.get("id")}
    recorded = None
    if "background_tasks" in payload:
        try:
            watch_records.record_client_live(session_id, live)
        except Exception as exc:
            recorded = ("⚠ the client's running-task list was not recorded (%s: %s); the watcher and the pane may "
                        "miss a shell past its age bound." % (type(exc).__name__, exc))
    if not live:
        return None, recorded
    try:
        state = _hook_state.read_json_salvage(_hook_state.state_path(session_id)) or {}
        if watch_records.session_covered(state):
            return None, recorded
        running = watch_records.session_running_shells(session_id, payload.get("transcript_path"), live)
    except Exception as exc:
        lost = ("⚠ the background shell check did not run (%s: %s); a running shell would go unwatched. "
                "If one runs, arm `%s` %s." % (type(exc).__name__, exc, watch_records.ARM_COMMAND, watch_records.ARM_CALL))
        return None, "\n".join(note for note in (recorded, lost) if note)
    return (NO_WATCHER_SHELL_REASON % len(running) if running else None), recorded


def _unwatched_reason(payload):
    """(block reason, note) for every kind of live work the Stop hook holds the turn for with no watcher armed that
    the dispatch table does not list: bench rosters and background shells."""
    parts = [check(payload) for check in (_unwatched_rosters_reason, _unwatched_shells_reason)]
    return ("\n\n".join(reason for reason, _ in parts if reason) or None,
            "\n\n".join(note for _, note in parts if note) or None)


FAILED_END_REASON = ("A dispatched job ended without a result, and the dispatch table dropped it. The user's Stop "
                     "message shows these lines; you do not see it:\n%s")


def complete(payload):
    path = _hook_state.state_path(payload.get("session_id"))
    live = _background_ids(payload, None) if "background_tasks" in payload else None
    state = read_table(payload.get("session_id"), live)
    lines = list(_take_gone(path)) if state.get(GONE_KEY) else []
    pending = state.get(STATE_KEY) or []
    if not pending:
        unwatched_reason, unwatched_note = _unwatched_reason(payload)
        return "\n\n".join(lines + [unwatched_note] if unwatched_note else lines) or None, unwatched_reason
    payload = dict(payload, _pending_sidecars=pending, _audit_deadline=_stop_deadline())
    session = _session_dir(payload)
    now = time.time()
    done, reported, audited, reasons, failed = set(), {}, set(), [], []
    delivered, ledger_rows = [], None
    for entry in pending:
        if entry.get("deferred"):
            continue
        key = (entry.get("kind"), entry.get("id"))
        name = "%s %s" % (key[0], os.path.basename(str(key[1])))
        if entry.get("verification_audit"):
            if entry["verification_audit"].get("outcome") != "running":
                done.add(key)
            else:
                audited.add(key)
            continue
        if key[0] == "handoff":
            left = _handoff_labels_left(entry, payload)
            if not left:
                done.add(key)
                continue
            unissued = _handoff_unissued(entry, now)
            if unissued:
                lines.append("%s: never started (%s)" % (", ".join(left), unissued))
                failed.append(lines[-1])
                done.add(key)
            continue
        try:
            never_started = _never_started(entry, payload) if key[0] == "sidecar" else None
            if never_started == SUPERSEDED:
                done.add(key)
                continue
            if never_started:
                label = (entry.get("jobs") or [{}])[0].get("label") or UNLABELED
                lines.append("%s: never started (%s)" % (label, never_started))
                failed.append(lines[-1])
                done.add(key)
                continue
            failed_before = len(failed)
            found = _contradictions(entry, session, payload, failed=failed)
            if len(failed) > failed_before and key[0] == "sidecar":
                if ledger_rows is None:
                    ledger_rows = watch_records.finish_rows(payload.get("session_id"), pending)
                row = watch_records.finish_row(entry, ledger_rows)
                if row and watch_records.failed_finish(row):
                    delivered.append(watch_records.ended_identity(watch_records._entry_label(entry), row))
            if key[0] == "workflow" and found is None:  # a run that ended has nothing left to announce as started
                table, ids = _newly_started(entry)
                if table:
                    lines.append(table)
                    reported[key] = list(entry.get("reported") or []) + ids
            if found is not None:
                block_reason = _verification_audit(entry, session, payload)
                if block_reason:
                    reasons.append(block_reason)
                if entry.get("verification_audit"):
                    audited.add(key)
        except Exception as exc:  # one bad entry must not hide the others
            lines.append("⚠ %s: unreadable (%s)" % (name, type(exc).__name__))
            done.add(key)
            continue
        if found is not None:
            lines.extend(found)
            if key not in audited:
                done.add(key)
        elif now - float(entry.get("launched_at") or now) > STALE_SECONDS:
            lines.append("⚠ %s: no completion after 24 h" % name)
            done.add(key)
    watch_records._acknowledge(path, delivered)
    if done or reported or any(e.get("fanout_dir") and e.get("record") for e in pending):
        def change(entries):
            kept = [e for e in entries if (e.get("kind"), e.get("id")) not in done]
            for e in kept:
                key = (e.get("kind"), e.get("id"))
                if key in reported:
                    e["reported"] = reported[key]
                resolved = next((p for p in pending if (p.get("kind"), p.get("id")) == key
                                 and p.get("fanout_dir") and p.get("record")), None)
                if resolved:
                    e["record"] = resolved["record"]
                    e["inventory"] = resolved["inventory"]
                    e["jobs"] = resolved["jobs"]
            return kept
        _update_pending(payload, change,
                        launched=[p for p in pending if p.get("kind") == "sidecar" and p.get("record")])
    running = [e for e in pending if (e.get("kind"), e.get("id")) not in done | audited]
    reason = "\n\n".join(reasons + ([FAILED_END_REASON % "\n".join(failed)] if failed else [])) or None
    if running:
        lines.append(_running_block(running, now, payload.get("session_id"), _session_dir(payload)))
        if not payload.get("stop_hook_active"):
            uncovered = _uncovered_sidecars(running, payload.get("session_id"))
            if uncovered:
                reason = "\n\n".join(filter(None, (reason, NO_WATCHER_REASON % len(uncovered))))
    unwatched_reason, unwatched_note = _unwatched_reason(payload)
    if unwatched_note:
        lines.append(unwatched_note)
    reason = "\n\n".join(filter(None, (reason, unwatched_reason))) or None
    return "\n\n".join(lines) or None, reason  # each entry is a table or a ⚠ line; blank line between


def _elapsed(seconds):
    minutes = int(max(seconds, 0) // 60)
    if minutes < 1:
        return "<1m"
    return "%dm" % minutes if minutes < 60 else "%dh%02dm" % (minutes // 60, minutes % 60)


def _awaiting_launch(entry):
    """A planned fan-out job whose launcher has not started: its inventory names the record, and the
    record has neither the pid file a launch writes (`_never_started`'s test) nor an exit file."""
    record = entry.get("record")
    return bool(entry.get("fanout_dir") and record and not os.path.isfile(record + ".pid")
                and watch_records.ended_code(record) is None)


def _session_plan_name():
    """The plan this session pays on, which every Workflow agent shares; None when it cannot be read."""
    try:
        import _session_transport
        plan = _session_transport.session_plan()
    except Exception:  # the line still prints without its plan
        return None
    return plan if isinstance(plan, str) and plan and plan != _session_transport.UNKNOWN else None


def _job_plan(entry, session_id=None, pending=None):
    """The plan a sidecar job pays on, first found: its own `plan`, its fan-out inventory row's `plan`, its record's
    `transport`; None while none of them is written (never a guess)."""
    job = (entry.get("jobs") or [{}])[0]
    if isinstance(job.get("plan"), str) and job["plan"]:
        return job["plan"]
    inventory = entry.get("inventory")
    if not inventory and entry.get("fanout_dir") and session_id:
        owned = _owned_records(entry, session_id, pending)
        inventory = owned[-1][1] if owned else None
    for row in (_read_json(inventory).get("jobs") or []) if inventory else []:
        if isinstance(row, dict) and row.get("label") == job.get("label") and isinstance(row.get("plan"), str) and row["plan"]:
            return row["plan"]
    transport = _read_json(entry["record"]).get("transport") if entry.get("record") else None
    return transport if isinstance(transport, str) and transport else None


def _child_transcript(stream, transport):
    """A sidecar child's own transcript, `<transport projects root>/<cwd, each non-alphanumeric as '-'>/<session
    id>.jsonl`, named by the stream's `init` row; None when the stream names no session or the file is absent. A
    proxied child's stream reports zero usage while its transcript holds the real counts."""
    sid = cwd = None
    with open(stream, encoding="utf-8", errors="replace") as fh:
        for _ in range(INIT_SCAN_LINES):
            line = fh.readline()
            if not line:
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("subtype") == "init":
                sid, cwd = row.get("session_id"), row.get("cwd")
                break
    if not (isinstance(sid, str) and isinstance(cwd, str)) or os.path.basename(sid) != sid:
        return None
    folder = re.sub(r"[^A-Za-z0-9]", "-", cwd)
    path = os.path.join(str(model_registry.transport_projects_root(transport)), folder, sid + ".jsonl")
    return path if os.path.isfile(path) else None


def _gauge(path):
    """(prompt tokens of the latest main-thread request or None, compactions) of one transcript or stream."""
    import agent_progress
    progress = agent_progress.read(path)
    tokens = progress.contexts[-1][1] if progress is not None and progress.contexts else None
    return tokens, watch_records.agent_compaction(path)["count"]


def _dispatch_gauge(entry, session_dir):
    """(context tokens, compactions) for one running dispatch, read from its child's transcript: a sidecar's own
    transcript (`_child_transcript`), else its -P stream; an Agent's `<session>/subagents/agent-<id>.jsonl`; a
    Workflow's live agents, summed compactions and no tokens (its panel shows each agent's context). (None, 0)
    when nothing is readable."""
    kind = entry.get("kind")
    if kind == "workflow":
        run_dir = entry.get("run_dir") or (session_dir and os.path.join(session_dir, "subagents", "workflows",
                                                                         str(entry.get("id"))))
        if not run_dir:
            return None, 0
        agents = watch_records.workflow_agents(dict(entry, run_dir=run_dir))
        return None, sum(watch_records.agent_compaction(os.path.join(run_dir, "agent-%s.jsonl" % a["agentId"]))["count"]
                         for a in agents)
    if kind == "agent":
        if not session_dir:
            return None, 0
        path = os.path.join(session_dir, "subagents", "agent-%s.jsonl" % entry.get("id"))
        return _gauge(path) if os.path.isfile(path) else (None, 0)
    if kind == "sidecar" and entry.get("record"):
        stream = watch_records.record_stream(entry["record"])
        if not stream:
            return None, 0
        job = (entry.get("jobs") or [{}])[0]
        try:
            transport = model_registry.resolve(job.get("model"))["transport"]
        except Exception:
            transport = None
        transcript = _child_transcript(stream, transport) if transport else None
        tokens, compactions = _gauge(transcript) if transcript else (None, 0)
        if tokens is None:
            tokens, compactions = _gauge(stream)
        return tokens, compactions
    return None, 0


def _gauge_text(entry, session_dir):
    """[`ctx 376k`, `2 compactions`] for a running dispatch; a clause is absent when unread or zero (a Workflow has no
    ctx clause). An unreadable dispatch shows neither: the gauge never hides the line."""
    try:
        tokens, compactions = _dispatch_gauge(entry, session_dir)
    except Exception:
        return []
    out = []
    if tokens:
        out.append("ctx %dk" % round(tokens / 1000))
    if compactions:
        out.append("%d compaction%s" % (compactions, "" if compactions == 1 else "s"))
    return out


def _running_line(entry, now, session_id=None, session_dir=None):
    """`model · effort · plan · label · elapsed · ctx · compactions` for one unfinished dispatch; the plan is the
    one the job pays on, so the owner tells one plan's draw from another's, and a job whose plan is not known yet
    prints none. No engine script, launcher or agent-type name. A Workflow shows its agent count and pins ×count.
    A gauge clause is absent when unread or zero."""
    jobs = entry.get("jobs") or []
    kind = entry.get("kind")
    age = _elapsed(now - float(entry.get("launched_at") or now))
    gauge = _gauge_text(entry, session_dir)
    if kind == "workflow":
        parts = ["%d agent%s" % (len(jobs), "" if len(jobs) == 1 else "s"), workflow_pins(jobs)] if jobs else ["Workflow"]
        return "  " + " · ".join(parts + [_session_plan_name() or "this session's plan", age] + gauge)
    if kind == "handoff":
        return "  " + " · ".join(["native hand-off", ", ".join(entry.get("labels") or []), "Workflow call not issued", age])
    job = jobs[0] if jobs else {}
    if kind == "sidecar":
        shown = _sidecar_shown(job.get("model") or UNKNOWN)
        if _awaiting_launch(entry):
            age = "queued"
        else:
            # `launched_at` is the fan-out call's time, which a chain job started later also carries.
            began = watch_records.attempt_start(entry)
            if began is not None:
                age = _elapsed(now - began)
    else:
        shown = _shown(job.get("model"))
    plan = _job_plan(entry, session_id) if kind == "sidecar" else _session_plan_name()
    paid = [plan] if isinstance(plan, str) and plan else []
    return "  " + " · ".join([shown, str(job.get("effort") or UNKNOWN)] + paid + [str(job.get("label") or UNLABELED), age] + gauge)


def _context_size(session_id):
    """`ctx 250k (25%)` from the status line's per-session gauge, or None when it is absent or
    unreadable. Its `last` field is the latest API call's cache-write:cache-read:input tokens, whose
    sum is the context that call sent."""
    safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")[:64]
    path = os.path.join(os.environ.get("CC_CACHESTAT_DIR") or tempfile.gettempdir(),
                        "cc-cachestat-%s.json" % (safe or "unknown"))
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        tokens = sum(int(part) for part in str(state["last"]).split(":"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    pct = state.get("context_pct")
    return "ctx %dk" % round(tokens / 1000) + (" (%d%%)" % pct if isinstance(pct, (int, float)) else "")


def _running_block(entries, now, session_id=None, session_dir=None):
    """The Stop message's last block: every dispatch still running, one line each. The header
    carries the session's context size, so the user can judge a /compact while work runs."""
    ctx = _context_size(session_id)
    lines = ["⏳ still running · %d" % len(entries) + (" · " + ctx if ctx else "")]
    for e in entries:
        try:
            lines.append(_running_line(e, now, session_id, session_dir))
        except Exception as exc:  # one bad entry must not hide the others
            lines.append("  %s %s: unreadable (%s)" % (e.get("kind"), e.get("id"), type(exc).__name__))
    return "\n".join(lines)


def _newly_started(entry):
    """(table, agent ids) for a Workflow's agents not fully reported yet — started after the last
    report, or shown with an unsettled effort — that have now responded; (None, []) when none have."""
    seen = set(entry.get("reported") or [])
    jobs = entry.get("jobs") or []
    rows, ids = [], []
    agents = _live_agents(entry.get("run_dir"), skip=seen)
    declared = dict(entry.get("declared") or {})
    models = dict(declared.get("models") or {})
    for a in agents:
        if a["served"] and a["requested"]:
            models.setdefault(a["requested"], a["served"])
    declared["models"] = models
    for agent in agents:
        job = _job_for(agent["label"], jobs)
        if agent["id"] in seen or (job and "label:" + job["label"] in seen):
            continue
        row, complete = _agent_row(agent, jobs, declared)
        if complete:
            rows.append(row)
            ids.append(agent["id"])
    if not rows:
        return None, []
    return _table("update", rows), ids


def _record_launched(state, session_id, entries, actual=False):
    """Persist each non-adopted sidecar entry's resolved record path for `session_id` under `LAUNCHED_KEY`
    so metrics attribution survives `complete()` pruning `dispatch_table_pending`."""
    if not session_id or not entries:
        return
    raw = state.get(LAUNCHED_KEY)
    by_session = raw if isinstance(raw, dict) else {}
    bucket = by_session.get(session_id)
    bucket = dict(bucket) if isinstance(bucket, dict) else {}
    changed = False
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("kind") != "sidecar" or entry.get(ADOPTED_KEY):
            continue
        record = entry.get("record")
        if not isinstance(record, str) or not record or _SHELL_VAR.search(record):
            continue
        abs_path = os.path.abspath(record)
        key = os.path.normcase(abs_path)
        stamp = entry.get("launched_at") if actual else entry.get("issued_at")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            stamp = None
        prior = bucket.get(key)
        prior_at = prior.get("at") if isinstance(prior, dict) else None
        if prior is None:
            bucket[key] = {"path": abs_path, "at": stamp}
            changed = True
        elif stamp is not None and (prior_at is None or (actual and stamp > prior_at)):
            bucket[key] = {"path": abs_path, "at": stamp}
            changed = True
    if not changed:
        return
    if len(bucket) > MAX_LAUNCHED:
        ordered = sorted(bucket.items(), key=lambda kv: (kv[1].get("at") or 0.0, kv[0]))
        bucket = dict(ordered[-MAX_LAUNCHED:])
    by_session = dict(by_session)
    by_session[session_id] = bucket
    state[LAUNCHED_KEY] = by_session


def launched_sidecars(session_id):
    """{record_path: epoch_or_None} for every sidecar record this session launched, from its hook state
    (`LAUNCHED_KEY`, plus any live non-adopted `STATE_KEY` entry whose record is already known)."""
    if not session_id:
        return {}
    state = _hook_state.read_json_salvage(_hook_state.state_path(session_id)) or {}
    out, by_norm = {}, {}

    def put(path, at, prefer_newer=False):
        if not isinstance(path, str) or not path or _SHELL_VAR.search(path):
            return
        abs_path = os.path.abspath(path)
        key = os.path.normcase(abs_path)
        stamp = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None
        if key not in by_norm:
            by_norm[key] = abs_path
            out[abs_path] = stamp
        elif prefer_newer and stamp is not None and (out[by_norm[key]] is None or stamp > out[by_norm[key]]):
            out[by_norm[key]] = stamp

    recorded = state.get(LAUNCHED_KEY)
    bucket = recorded.get(session_id) if isinstance(recorded, dict) else None
    if isinstance(bucket, dict):
        for item in bucket.values():
            if isinstance(item, dict):
                put(item.get("path"), item.get("at"), prefer_newer=True)
    for entry in state.get(STATE_KEY) or []:
        if not isinstance(entry, dict) or entry.get("kind") != "sidecar" or entry.get(ADOPTED_KEY):
            continue
        at = entry.get("issued_at")
        if at is None and entry.get("actual"):
            at = entry.get("launched_at")
        put(entry.get("record"), at, prefer_newer=False)
    return out


def _update_pending(payload, change, raising=False, launched=None, actual=False):
    sid = payload.get("session_id")
    path = _hook_state.state_path(sid)

    def updater(state):
        state[STATE_KEY] = change(state.get(STATE_KEY) or [])[-MAX_PENDING:]
        if launched:
            _record_launched(state, sid, launched, actual=actual)

    _hook_state.update_json_locked(path, updater, raising=raising)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Show dispatch pins and audit completed evidence.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--launch", action="store_true", help="register a PostToolUse dispatch")
    modes.add_argument("--complete", action="store_true", help="audit pending dispatches at Stop")
    args = parser.parse_args()
    mode = "--complete" if args.complete else "--launch" if args.launch else None
    payload = json.load(sys.stdin)
    if mode == "--complete":
        text, reason = complete(payload)
        if reason is None and payload.get("session_id"):
            # This Stop ends the turn the in-flight wake was bridging; the next one needs a watcher.
            watch_records.clear_inflight(_hook_state.state_path(payload["session_id"]))
        body = {"systemMessage": text} if text else {}
        if reason:
            body.update({"decision": "block", "reason": reason})
        if body:
            sys.stdout.write(json.dumps(body, ensure_ascii=False))
        return
    text, context = (launch(payload) or ("", "")) if mode == "--launch" else ("", "")
    body = {"systemMessage": text} if text else {}
    if context:
        body["hookSpecificOutput"] = {"hookEventName": "PostToolUse", "additionalContext": context}
    if body:
        sys.stdout.write(json.dumps(body, ensure_ascii=False))


if __name__ == "__main__":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        main()
    except Exception:
        # Advisory: a lost line never costs the tool call or the turn. The traceback goes to stderr,
        # which exit 0 routes to the debug log only, so the proof can tell a crash from a clean no-op.
        import traceback
        traceback.print_exc()
    sys.exit(0)
