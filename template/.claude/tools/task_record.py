#!/usr/bin/env python3
"""One durable record per task: the drive state that must survive compaction and resume.

The record is the mechanism behind `orchestration` reference `checkpointing.md` ("keep a small task state"): requirements and
exclusions, decisions with hashed evidence, scope and owner, active phase, active jobs,
accepted artifacts and the next action. The parent writes it at phase boundaries and on each
consumed result; `hooks/compact_directive_anchor.py` re-injects a bounded block of it after a
compaction and `session_digest.py --brief` prints the same block.

Store: one JSON file per task at `<project>/.claude/logs/tasks/<task_id>.json`, a linked worktree's project being its main checkout (env override
`HARNESS_TASK_RECORD_DIR` for proofs). Every write goes through `_hook_state.update_json_locked`, so
concurrent writers from several hooks or sessions compose. A write adding a string longer than STRING_BYTES is
refused with its field named, never truncated; the record itself grows by rows with no total cap. Closed history
leaves the record under the same lock: an archived decision and a job in a finished state move to the append-only
`<task_id>.archive.jsonl` beside it, so the record holds only live state. Active jobs carry run ids attested by a
Workflow record, a sidecar `-R` record or the writing session's transcript, never a plan.

`slice` upserts one row of the plan's ordered slices; a resumed drive reads these rows, and the `TaskCreate`
board is only the owner's view of them.

No spec key carries the sizing: a drive states it in its first report (`drive_spine.md` §Sizing) and records the
same line as an `artifact` item `sizing: <line>` (`execution_depth.md` §Stating the sizing). A triage block a
record written before that still holds is read only by `triage_for_session`. Every write binds the
record to the writer's session (`CLAUDE_CODE_SESSION_ID`): the session writing a record is driving it, so a drive
picked up by a new session is re-injected at that session's compactions. A delegate's write (`in_delegate`) binds
nothing: a delegate works for the session driving the record, which keeps it.

`goal_block` is the goal alone (title, requirements, exclusions), which `hooks/task_goal_prompt.py` prints at each
prompt; `render_block` adds the drifting state (phase, next action, decisions, slices, jobs) for a compaction.

`add ... decision --evidence-item '<json>'` checks each repeatable four-kind item through
`verify_claims.check_claims` and refuses anything not VERIFIED. Items retain their add-time root and
session for later checks. `check` rehashes evidence paths; `--rerun` also checks stored items.
Decisions without premise checks read UNCHECKED, even with unchanged hashes. See
`reference/evidence_contract.md`. The retired reproduction flag refuses the write; legacy reproduction
commands are never executed.

    task_record.py open <task_id> --spec <spec.json> [--reset]
    task_record.py open <task_id> --session <sid> --title <t> [--reset]
    task_record.py set <task_id> [--phase P] [--next N] [--owner O] [--files PATH ...]
                       [--rigor light|normal|thorough] [--mode fix-now|attended|unattended]
    task_record.py add <task_id> requirement|exclusion|decision|artifact "<text>" [--evidence P ...] [--provenance owner|approved|agent]
    task_record.py add <task_id> requirement|exclusion "<text>" --supersedes <Rn|En>   (replaces that row in place)
    task_record.py add <task_id> decision "<text>" --evidence-item '<json>' [--evidence-item '<json>' ...] [--supersedes <Dn> ...]
    task_record.py supersede <task_id> <Dn> --by <Dm>
    task_record.py job <task_id> --run RID --label L --source workflow|sidecar|session --state launched|running|<a FINISHED_JOB_STATES word> [--log PATH]
                       [--role architect|drafter|transcriber|executor|fold] [--subject PATH]... [--input PATH]...
    task_record.py slice <task_id> --id S --state pending|in_progress|completed
    task_record.py condition <task_id> --kind urgency|request|spend --quote TEXT --effect TEXT [--until ISO]
    task_record.py show <task_id> | active --session <sid> | block <task_id> [--max-bytes N]
    task_record.py check <task_id> [--rerun]

**One-call open.** `open --spec <spec.json>` opens the record, its requirements and exclusions, and its scope in one
transaction; the spec's keys are `session`, `title`, `requirements[]`, `exclusions[]` and `scope{owner,files[]}`.
The same spec on an existing record is a no-op; a different spec is refused (edit through `add`/`set`). A bare
`open` on an existing record needs `--reset`.

Each requirement and exclusion carries its provenance: `owner` (a verbatim quote and the turn that holds it), `approved`
(the owner approved an agent's proposal; its wording is never the owner's), or `agent`. An `owner` quote is looked up
with the owner-turn lookup `condition` uses, across the record's source sessions, and stored with the turn's uuid,
session, transcript and timestamp; a quote no owner turn holds stores as `agent`. `check` re-verifies each stored owner
turn. A spec item is a string (provenance `agent`) or `{"text": "...", "provenance": "owner"|"approved"|"agent"}`.
The record's `source_sessions` lists every session that opened or wrote it, and every session an owner quote came from.

`task_for` and `acceptance_text` are the brief-building default: `lens_briefs` and `sidecar_fanout` write the session's
record's brief block (title, record path, requirements and exclusions with their provenance, and the owner turns of each
source session written into the run directory) into every brief they build, unless the caller passes `task: false` (or
`--no-task`) or an explicit id.

`condition` records an owner deadline or an owner request to add or drop process. The tool finds the last
owner turn of the caller's session (`CLAUDE_CODE_SESSION_ID`) whose text contains `--quote`, using
`_owner_text`'s classifier and prompt/answer projections plus typed command arguments. It stores that
turn's uuid and refuses when none does. A caller that `_prompt_provenance.in_delegate` reports (a launcher or `claude -p` child) is a delegate; its row is stored with `delegate` true, so
`check` reports DELEGATE. `check` re-reads each condition's transcript and reports fresh, UNRESOLVED (no owner
turn with the stored uuid still holds the quote), MISSING (transcript unreadable) or DELEGATE.
A `spend` condition is the owner's lean posture (`tools/spend_mode.py`): its effect is `lean` or `normal`, it
needs `--until` as an ISO time with a zone, and no delegate may record one.
"""
import argparse
import copy
import functools
import hashlib
import json
import ntpath
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
for _d in (os.path.join(HERE, "..", "hooks"), HERE):
    if _d not in sys.path:
        sys.path.insert(0, _d)
import _hook_state  # noqa: E402
import review_snapshot  # noqa: E402
from _prompt_provenance import in_delegate  # noqa: E402
from _checkout_root import harness_root, main_root  # noqa: E402
from _git_run import run as _run_git  # noqa: E402

_DEFAULT_BLOCK_BYTES = 2048
BLOCK_BYTES = int(os.environ.get("HARNESS_TASK_RECORD_BLOCK_BYTES") or _DEFAULT_BLOCK_BYTES)
# A string longer than the whole default injected block could never be re-injected, so it is pasted content.
STRING_BYTES = _DEFAULT_BLOCK_BYTES
ITEM_KINDS = {"requirement": "requirements", "exclusion": "exclusions", "decision": "decisions",
              "artifact": "accepted_artifacts"}
SHOW = "python3 .claude/tools/task_record.py show %s"
SLICE_STATES = ("pending", "in_progress", "completed")
FINISHED_JOB_STATES = {"done", "accepted", "failed", "discarded", "stopped", "cancelled", "rejected"}
JOB_STATES = ("launched", "running") + tuple(sorted(FINISHED_JOB_STATES))


class RecordTooLarge(Exception):
    pass


class TriageRefused(Exception):
    pass


class OpenRefused(Exception):
    pass


class ConditionRefused(Exception):
    pass


class EvidenceRefused(Exception):
    pass


class RecordMissing(Exception):
    pass


REPRODUCTION_REPLACEMENT = ('--reproduction is retired; use --evidence-item '
                            '\'{"command":"git ...","output":"expected output"}\' '
                            'and check <task_id> --rerun (reference/evidence_contract.md)')


CONDITION_KINDS = ("urgency", "request", "spend")
SPEND_EFFECTS = ("lean", "normal")
PROVENANCES = ("owner", "approved", "agent")
SPEC_KEYS = ("session", "title", "requirements", "exclusions", "scope")
SPEC_ACCEPTS = ("accepts: open <task_id> --spec <spec.json> [--reset], spec keys session, title, "
                "requirements[], exclusions[], scope{owner,files[]}; an item is a string or "
                "{\"text\": \"...\", \"provenance\": \"owner|approved|agent\"}")
SPEC_EXAMPLE = "example: python3 .claude/tools/task_record.py open my-task --spec .claude/scratch/my-task/spec.json"


def _spec_refusal(message):
    return OpenRefused("%s\n%s\n%s" % (message, SPEC_ACCEPTS, SPEC_EXAMPLE))


def record_dir(start=None):
    """The task record store: the env override, else `start`'s, where a linked worktree reads its main
    checkout's store, so a lane sees the records the session opened there."""
    override = os.environ.get("HARNESS_TASK_RECORD_DIR")
    if override:
        return override
    return os.path.join(_store_root(str(start or os.environ.get("CLAUDE_PROJECT_DIR") or harness_root())),
                        ".claude", "logs", "tasks")


@functools.lru_cache(maxsize=None)
def _store_root(start):
    """The main checkout's copy of `start`'s harness root, at the same depth below the git toplevel, so a harness
    root nested there (`template/`) keeps its segment; the main checkout itself is its own root."""
    try:
        found = review_snapshot.layout(start)
    except (OSError, subprocess.SubprocessError):
        return str(start)
    return main_root(found, start)


def path_for(task_id, *, directory=None):
    return os.path.join(record_dir() if directory is None else directory, task_id + ".json")


def archive_path(task_id, *, directory=None):
    return os.path.join(record_dir() if directory is None else directory, task_id + ".archive.jsonl")


def archived_rows(task_id, *, directory=None):
    try:
        with open(archive_path(task_id, directory=directory), encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError("task archive rows must be objects")
        return rows
    except OSError:
        return []


def all_jobs(task_id):
    """Effective jobs across live and archived rows; acceptance supersedes its dispatch/done row."""
    rec = load(task_id) or {}
    rows = [r for r in archived_rows(task_id) if r.get("kind") == "job"] + list(rec.get("active_jobs") or [])
    effective = []
    for row in rows:
        match = next((i for i, old in enumerate(effective) if _same_run(old.get("run_id"), row.get("run_id"))
                      and old.get("label") == row.get("label")), None)
        if match is None:
            effective.append(row)
        elif row.get("state") == "accepted" or effective[match].get("state") != "accepted":
            effective[match] = row
    return effective


def all_decisions(task_id, *, directory=None):
    """Live and archived decisions by stable id; directory defaults to the caller's task store."""
    rec = load(task_id, directory=directory) or {}
    rows = ([r for r in archived_rows(task_id, directory=directory) if r.get("kind") == "decision"]
            + list(rec.get("archived") or []) + list(rec.get("decisions") or []))
    return [_decision_view(r) for r in {r["id"]: r for r in rows if isinstance(r, dict) and r.get("id")}.values()]


def _spill_closed(task_id, working):
    """Move closed history out of `working` into the archive file. Runs inside the record's lock, before
    the record is written, so a failed record write can leave a duplicate archive row but never a lost one."""
    rows = [dict(r, kind="decision") for r in working.pop("archived", None) or []]
    jobs = working.get("active_jobs") or []
    rows += [dict(j, kind="job") for j in jobs if j.get("state") in FINISHED_JOB_STATES]
    if "active_jobs" in working:
        working["active_jobs"] = [j for j in jobs if j.get("state") not in FINISHED_JOB_STATES]
    if rows:
        # bare-append: runs inside _mutate's record lock, so one writer is here at a time.
        with open(archive_path(task_id), "a", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=True) + "\n")


def now():
    # Microseconds: `active` orders records by this stamp, and two writes within one second must not tie.
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def until_epoch(text):
    """The epoch an ISO-8601 `until` names (a `Z` or an offset is required), or None when it does not parse."""
    try:
        stamp = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.timestamp() if stamp.tzinfo is not None else None


def sha256(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def evidence_rows(paths):
    return [{"path": p, "sha256": sha256(p)} for p in (paths or [])]


def load(task_id, *, directory=None):
    rec = _hook_state.read_json_salvage(path_for(task_id, directory=directory))
    return rec or None


def _strings(value, field=""):
    """Every string in `value` with the top-level field that holds it."""
    if isinstance(value, str):
        yield field, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, field or key)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, field)


def _item_rows(items):
    """Normalized requirement/exclusion rows: a legacy plain string reads as an `agent` item."""
    rows = []
    for item in items or []:
        if isinstance(item, str):
            rows.append({"text": item, "provenance": "agent"})
        elif isinstance(item, dict):
            row = dict(item)
            row["text"] = item.get("text", "")
            row["provenance"] = item.get("provenance") or "agent"
            rows.append(row)
    return rows


def _item_line(label, item):
    prov = item.get("provenance") or "agent"
    described = "owner, %s" % str(item["said_at"])[:10] if prov == "owner" and item.get("said_at") else prov
    return "- %s (%s): %s" % (label, described, item.get("text", ""))


def _source_sessions(rec):
    seen = []
    for sid in list(rec.get("source_sessions") or []) + [rec.get("session_id")]:
        if isinstance(sid, str) and sid.strip() and sid not in seen:
            seen.append(sid)
    return seen


def _note_source(state, session_id):
    if isinstance(session_id, str) and session_id.strip():
        sources = state.setdefault("source_sessions", [])
        if isinstance(sources, list) and session_id not in sources:
            sources.append(session_id)


def _mutate(task_id, mutation, *, touch=True):
    """Apply `mutation(record)` under the lock; refuse (unchanged) when it adds a string over STRING_BYTES.
    `touch=False` is store maintenance: the write keeps the record's session binding and `updated` stamp.

    `update_json_locked` swallows every exception the updater raises and reports `written=False`, so a
    usage error (`_require`, an unknown decision id) is captured here and re-raised as itself; only a
    genuine write failure surfaces as OSError."""
    error = {}
    caught = {}

    def updater(state):
        working = copy.deepcopy(state)
        bound = working.get("session_id")
        try:
            result = mutation(working)
        except (KeyError, TriageRefused, OpenRefused) as exc:
            caught["exc"] = exc
            raise
        stored = {text for _, text in _strings(state)}
        long_new = [(field, text) for field, text in _strings(working)
                    if text not in stored and len(text.encode("utf-8")) > STRING_BYTES]
        if long_new:
            field, text = long_new[0]
            error["msg"] = ("record %s: a %d B string in %s is over the %d B entry cap. Write the content to a file "
                            "and record its path." % (task_id, len(text.encode("utf-8")), field, STRING_BYTES))
            return None
        writer = os.environ.get("CLAUDE_CODE_SESSION_ID")
        if touch and writer and working.get("session_id") == bound and not in_delegate({}, os.environ):
            if bound and bound != writer:
                _note_source(working, bound)
            working["session_id"] = writer
            _note_source(working, writer)
        if touch:
            working["updated"] = now()
        _spill_closed(task_id, working)
        state.clear()
        state.update(working)
        return result

    os.makedirs(record_dir(), exist_ok=True)
    written, result = _hook_state.update_json_locked(path_for(task_id), updater)
    if error:
        raise RecordTooLarge(error["msg"])
    if not written:
        if "exc" in caught:
            raise caught["exc"]
        raise OSError("could not write %s" % path_for(task_id))
    return result


def open_record(task_id, session_id, title, owner=None, reset=False):
    stamp = now()
    rec = {"task_id": task_id, "session_id": session_id, "title": title, "opened": stamp, "updated": stamp,
           "requirements": [], "exclusions": [], "decisions": [], "scope": {"owner": owner, "files": []},
           "phase": None, "active_jobs": [], "slices": [], "accepted_artifacts": [],
           "source_sessions": [session_id] if session_id else [], "next_action": None}

    def mutation(state):
        if state.get("task_id") and not reset:
            raise OpenRefused("record %s is already open; --reset replaces it, an existing record is edited with "
                              "`set` and `add`, and one call from a spec is `open --spec`.\n%s\n%s"
                              % (task_id, SPEC_ACCEPTS, SPEC_EXAMPLE))
        state.clear()
        state.update(rec)
        return rec

    return _mutate(task_id, mutation)


def _string_list(value, name):
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _spec_refusal("spec key %s must be a list of strings" % name)
    return list(value)


def _item_list(value, name):
    if not isinstance(value, list):
        raise _spec_refusal("spec key %s must be a list of strings or {text, provenance} objects" % name)
    rows = []
    for item in value:
        if isinstance(item, str):
            rows.append({"text": item, "provenance": "agent"})
        elif (isinstance(item, dict) and set(item) <= {"text", "provenance"}
              and isinstance(item.get("text"), str)
              and item.get("provenance", "agent") in PROVENANCES):
            rows.append({"text": item["text"], "provenance": item.get("provenance", "agent")})
        else:
            raise _spec_refusal("spec key %s: each entry is a string or "
                                "{\"text\": \"...\", \"provenance\": \"owner|approved|agent\"}" % name)
    return rows


def _spec_item(item):
    """The spec hash keeps plain-string hashes for agent items, so an older record's spec stays a no-op."""
    return item["text"] if item.get("provenance", "agent") == "agent" else {
        "text": item["text"], "provenance": item["provenance"]}


def _validate_spec(spec):
    """Normalize one spec object into the record fields it opens."""
    if not isinstance(spec, dict):
        raise _spec_refusal("the spec must be a JSON object")
    extra = sorted(set(spec) - set(SPEC_KEYS))
    missing = sorted(set(SPEC_KEYS) - set(spec))
    if "triage" in extra:
        raise _spec_refusal("spec key triage is retired: state the sizing in the drive's first report "
                            "(drive_spine.md §Sizing) and record it with `add <task_id> artifact \"sizing: <line>\"`")
    if extra:
        raise _spec_refusal("spec names unknown keys: %s" % ", ".join(extra))
    if missing:
        raise _spec_refusal("spec lacks keys: %s" % ", ".join(missing))
    if not isinstance(spec["session"], str) or not spec["session"].strip():
        raise _spec_refusal("spec session must be a non-empty string")
    if not isinstance(spec["title"], str) or not spec["title"].strip():
        raise _spec_refusal("spec title must be a non-empty string")
    scope = spec["scope"]
    if not isinstance(scope, dict) or set(scope) != {"owner", "files"}:
        raise _spec_refusal("spec scope must be an object with exactly owner and files")
    if scope["owner"] is not None and not isinstance(scope["owner"], str):
        raise _spec_refusal("spec scope.owner must be a string or null")
    return {"session": spec["session"], "title": spec["title"],
            "requirements": _item_list(spec["requirements"], "requirements"),
            "exclusions": _item_list(spec["exclusions"], "exclusions"),
            "owner": scope["owner"], "files": _string_list(scope["files"], "scope.files")}


def open_from_spec(task_id, spec_path, reset=False):
    """Open and record a task record from a JSON spec.

    The same spec on an existing record is a no-op; a different spec is refused, because the record
    already exists and `add`/`set` are its edit routes. `--reset` replaces it."""
    try:
        with open(spec_path, encoding="utf-8") as fh:
            spec = json.load(fh)
    except OSError as exc:
        raise _spec_refusal("cannot read spec %s: %s" % (spec_path, exc))
    except json.JSONDecodeError as exc:
        raise _spec_refusal("spec %s is not JSON: %s" % (spec_path, exc))
    fields = _validate_spec(spec)
    spec_shape = {"session": fields["session"], "title": fields["title"],
                  "requirements": [_spec_item(item) for item in fields["requirements"]],
                  "exclusions": [_spec_item(item) for item in fields["exclusions"]],
                  "scope": {"owner": fields["owner"], "files": fields["files"]}}
    digest = hashlib.sha256(json.dumps(spec_shape, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()

    def conflict():
        raise _spec_refusal("record %s is already open with a different spec; edit it with `task_record.py add` "
                            "and `task_record.py set`, or replace it with --reset" % task_id)

    existing = load(task_id)
    if existing and not reset:
        if existing.get("spec_sha256") == digest:
            return existing
        conflict()
    resolved, found = _resolve_items(fields["requirements"] + fields["exclusions"],
                                     rec={"session_id": fields["session"]}, session_id=fields["session"])
    requirements = resolved[:len(fields["requirements"])]
    exclusions = resolved[len(fields["requirements"]):]
    sources = [fields["session"]] + [sid for sid in found if sid != fields["session"]]
    stamp = now()
    rec = {"task_id": task_id, "session_id": fields["session"], "title": fields["title"],
           "opened": stamp, "updated": stamp, "requirements": requirements,
           "exclusions": exclusions, "decisions": [],
           "scope": {"owner": fields["owner"], "files": fields["files"]},
           "phase": None, "active_jobs": [], "slices": [], "accepted_artifacts": [],
           "source_sessions": sources, "next_action": None, "spec_sha256": digest}

    def mutation(state):
        if state.get("task_id") and not reset:
            if state.get("spec_sha256") == digest:
                return state
            conflict()
        state.clear()
        state.update(copy.deepcopy(rec))
        return state

    return _mutate(task_id, mutation)


def _require(state, task_id):
    if not state.get("task_id"):
        raise KeyError("no record for %s; open it first" % task_id)


def set_fields(task_id, phase=None, next_action=None, owner=None, files=None, rigor=None, mode=None):
    if rigor is not None:
        import triage
        if rigor not in triage.RIGORS:
            raise TriageRefused("rigor must be one of %s" % ", ".join(triage.RIGORS))
    if mode is not None:
        import triage
        if mode not in triage.MODES:
            raise TriageRefused("mode must be one of %s" % ", ".join(triage.MODES))

    def mutation(state):
        _require(state, task_id)
        if phase is not None:
            state["phase"] = phase
        if next_action is not None:
            state["next_action"] = next_action
        if owner is not None:
            state.setdefault("scope", {})["owner"] = owner
        if files is not None:
            state.setdefault("scope", {})["files"] = list(files)
        if rigor is not None:
            state["rigor"] = rigor
            state["rigorAt"] = now()
        if mode is not None:
            state["mode"] = mode
            state["modeAt"] = now()
        return state["phase"]

    return _mutate(task_id, mutation)


def _next_decision_id(task_id, state):
    used = ([d.get("id") for d in state.get("decisions", [])] + [d.get("id") for d in state.get("archived", [])]
            + [r.get("id") for r in archived_rows(task_id) if r.get("kind") == "decision"])
    n = 1
    while "D%d" % n in used:
        n += 1
    return "D%d" % n


def _premise_gap(decision):
    if decision.get("reproduction") is not None:
        return REPRODUCTION_REPLACEMENT
    items = decision.get("evidence_items")
    if items is None or items == []:
        return "no evidence items"
    if not isinstance(items, list):
        return "evidence_items is not a list"
    if not isinstance(decision.get("evidence_root"), str) or not decision["evidence_root"]:
        return "no evidence root"
    return None


def _decision_view(decision):
    return dict(decision, premise_check="UNCHECKED" if _premise_gap(decision) else "stored")


def _record_view(record):
    return dict(record, **{key: [_decision_view(d) if isinstance(d, dict) else d for d in record[key]]
                           for key in ("decisions", "archived") if isinstance(record.get(key), list)})


def _check_evidence_items(decision):
    import verify_claims
    result = verify_claims.check_claims(
        [{"id": decision["id"], "evidence": decision["evidence_items"]}],
        root=decision["evidence_root"], session_id=decision.get("evidence_session"))
    return result["verdicts"][decision["id"]]


def _evidence_detail(verdict):
    return "; ".join("%s: %s%s" % (item["kind"], item["reason"],
                                  " " + item["detail"] if item.get("detail") else "")
                     for item in verdict["items"] if item["verdict"] != "VERIFIED")


def _archive_superseded(state, task_id, old_id, by):
    """Move live decision `old_id` to `archived`, marked with the decision that replaces it."""
    live = state.setdefault("decisions", [])
    old = next((d for d in live if d.get("id") == old_id), None)
    if old is None:
        raise KeyError("%s names no live decision in %s" % (old_id, task_id))
    live.remove(old)
    state.setdefault("archived", []).append(dict(old, supersededBy=by))


def supersede(task_id, old_id, by):
    """Archive an existing decision under a live replacement recorded before it."""
    def mutation(state):
        _require(state, task_id)
        if old_id == by:
            raise KeyError("%s cannot supersede itself in %s" % (by, task_id))
        if not any(d.get("id") == by for d in state.get("decisions", [])):
            raise KeyError("%s names no live decision in %s" % (by, task_id))
        _archive_superseded(state, task_id, old_id, by)
        return {"archived": old_id, "supersededBy": by}

    return _mutate(task_id, mutation)


def add_item(task_id, kind, text, evidence=None, reproduction=None, evidence_items=None, supersedes=None,
             provenance="agent", session_id=None):
    field = ITEM_KINDS[kind]
    text = _msys_restored(text)
    if reproduction is not None:
        raise EvidenceRefused(REPRODUCTION_REPLACEMENT)
    if supersedes and kind not in ("decision", "requirement", "exclusion"):
        raise EvidenceRefused("--supersedes is only for a decision, requirement or exclusion")
    if supersedes and kind != "decision" and len(supersedes) != 1:
        raise EvidenceRefused("a %s supersedes exactly one row, which it replaces in place" % kind)
    if provenance not in PROVENANCES:
        raise KeyError("provenance must be one of %s" % ", ".join(PROVENANCES))
    if provenance != "agent" and kind not in ("requirement", "exclusion"):
        raise EvidenceRefused("--provenance is only for a requirement or exclusion")
    context = None
    if evidence_items is not None:
        if kind != "decision":
            raise EvidenceRefused("--evidence-item is only for a decision")
        context = {"evidence_items": copy.deepcopy(evidence_items),
                   "evidence_root": str(Path(os.environ.get("CLAUDE_PROJECT_DIR") or harness_root()).resolve()),
                   "evidence_session": os.environ.get("CLAUDE_CODE_SESSION_ID") or None}
        verdict = _check_evidence_items(dict(context, id="decision"))
        if verdict["verdict"] != "VERIFIED":
            raise EvidenceRefused("decision evidence %s: %s (reference/evidence_contract.md)"
                                  % (verdict["verdict"], _evidence_detail(verdict)))
    resolved = None
    if kind in ("requirement", "exclusion"):
        resolved = _resolve_items([{"text": text, "provenance": provenance}], rec=load(task_id) or {},
                                  session_id=session_id)[0][0]

    def mutation(state):
        _require(state, task_id)
        if kind == "decision":
            row = {"id": _next_decision_id(task_id, state), "text": text, "evidence": evidence_rows(evidence),
                   "at": now()}
            if context is not None:
                row.update(context)
            for old_id in supersedes or []:
                _archive_superseded(state, task_id, old_id, row["id"])
            state.setdefault("decisions", []).append(row)
            return _decision_view(row)
        if kind in ("requirement", "exclusion"):
            rows = state.setdefault(field, [])
            if supersedes:
                old_id = supersedes[0]
                prefix = "R" if kind == "requirement" else "E"
                index = int(old_id[1:]) - 1 if old_id[:1] == prefix and old_id[1:].isdigit() else -1
                if not 0 <= index < len(rows):
                    raise KeyError("%s names no %s in %s" % (old_id, kind, task_id))
                state.setdefault("superseded_items", []).append(
                    {"id": old_id, "kind": kind, "item": rows[index], "supersededAt": now()})
                rows[index] = resolved
            else:
                rows.append(resolved)
            if resolved["provenance"] == "owner":
                _note_source(state, resolved["session_id"])
            return resolved
        state.setdefault(field, []).append(text)
        return text

    return _mutate(task_id, mutation)


def _same_run(a, b):
    """One run named from two directories: equal, or one path ends in the other at a path boundary."""
    a, b = str(a or "").replace("\\", "/"), str(b or "").replace("\\", "/")
    a, b = (p[2:] if p.startswith("./") else p for p in (a, b))
    short, long_ = sorted((a, b), key=len)
    return a == b or (bool(short) and long_.endswith("/" + short))


JOB_ROLES = ("architect", "drafter", "transcriber", "executor", "fold")


def _job_blobs(repo, state, subject, inputs):
    """(files, bases, input_files) for a job's subject and input paths, each None when not given."""
    files = bases = None

    def hashes(source, paths):
        result = review_snapshot.open(repo, source).blobs(paths)
        return {path: value.sha if isinstance(value, review_snapshot.Blob) else None
                for path, value in result.items()}

    if subject is not None:
        top = review_snapshot.open(repo).toplevel
        paths = review_snapshot.normalize_files(top, subject)
        if any(Path(p).is_absolute() or ".." in Path(p).parts for p in paths):
            raise KeyError("job subjects must be inside the repository")
        head = hashes(review_snapshot.Commit("HEAD"), paths)
        files = hashes(review_snapshot.Disk(), paths)
        for path in paths:
            if files[path] is None and head[path] is None:
                staged = hashes(review_snapshot.Index(), [path])[path]
                if staged is None:
                    raise KeyError("subject %s is neither present nor tracked" % path)
        bases = head if state == "accepted" else dict(files)
        if state == "accepted":
            result = _run_git(["diff", "--cached", "--relative", "--name-only", "-z", "--", *paths], cwd=str(repo))
            if result.returncode:
                raise KeyError("cannot read staged subject paths")
            staged = [p for p in result.stdout.decode("utf-8").split("\0") if p]
            files.update(hashes(review_snapshot.Index(), staged))
    input_files = None
    if inputs is not None:
        top = review_snapshot.open(repo).toplevel
        paths = review_snapshot.normalize_files(top, inputs)
        if any(Path(p).is_absolute() or ".." in Path(p).parts for p in paths):
            raise KeyError("job inputs must be inside the repository")
        input_files = hashes(review_snapshot.Disk(), paths)
        if any(blob is None for blob in input_files.values()):
            raise KeyError("job inputs must name readable files")
    return files, bases, input_files


def add_job(task_id, run_id, label, source, state, role=None, subject=None, *, base_files=None,
            inputs=None, units=None, origins=None, log=None):
    """Upsert acceptance on the dispatch row, retaining bases even across the append-only archive.

    Subjects use review_snapshot's blob owner; acceptance reads the index for staged paths, disk otherwise.
    Inline session authorship is bound to the writing session's transcript, never a caller-supplied model.
    inputs (CLI --input) captures consumed blobs through that same owner. units and origins carry only
    the checker's per-path unit names and digest source/ledger references; omitted fields retain earlier
    values. log is the path of a log or record file the job writes, which the per-prompt goal hook reads for the job's
    terminal line; omitted, an earlier path stays. base_files is the checked fold's reviewed snapshot, not HEAD or caller-supplied output hashes.
    Explicit acceptance with role, subjects and runtime evidence also backfills a legacy done row.
    """
    if role is not None and role not in JOB_ROLES:
        raise KeyError("unknown job role %r" % role)
    import model_registry
    import review_ledger
    import review_snapshot
    repo = Path(os.environ.get("CLAUDE_PROJECT_DIR") or harness_root()).resolve()
    with review_snapshot.repo_facts():  # one command: nothing below moves the repository it reads
        files, bases, input_files = _job_blobs(repo, state, subject, inputs)
    if base_files is not None:
        if role != "fold" or state != "accepted" or files is None or set(base_files) != set(files):
            raise KeyError("reviewed bases require an accepted fold and exactly its subject paths")
        if any(blob is not None and (not isinstance(blob, str) or
                _run_git(["cat-file", "-e", blob + "^{blob}"], cwd=str(repo)).returncode)
                for blob in base_files.values()):
            raise KeyError("reviewed fold bases must be repository blobs or null")
        bases = dict(base_files)
    if units is not None and (files is None or not isinstance(units, dict) or set(units) - set(files)
            or any(not isinstance(v, list) or any(not isinstance(u, str) or not u for u in v)
                   for v in units.values())):
        raise KeyError("units must map subject paths to named units")
    if origins is not None and (not isinstance(origins, list) or any(not isinstance(o, dict)
            or o.get("source") not in ("finding", "adapted", "fold") or not o.get("row")
            or not isinstance(o.get("files"), dict) or files is None
            or any(p not in files or files[p] != b for p, b in o["files"].items()) for o in origins)):
        raise KeyError("origins require source, ledger row and matching accepted subject blobs")
    identity = None
    if source == "session":
        session = os.environ.get("CLAUDE_CODE_SESSION_ID")
        if not session or run_id != session:
            raise KeyError("--source session --run must name the writing CLAUDE_CODE_SESSION_ID")
        model = review_ledger.served_model()
        identity = model_registry.record_identity({"modelVersion": model})
        if model:
            identity["basis"] = "sessionTranscript"
    elif source == "workflow" and state == "accepted":
        try:
            _, _, _, served, _ = review_ledger._journal_source(run_id, repo)
            actor = (served.get(label) or {}).get("served_model")
        except (review_ledger.ToolError, OSError, ValueError, TypeError, KeyError):
            actor = None
        identity = model_registry.record_identity({"modelVersion": actor})
        if actor:
            identity["basis"] = "workflowTranscript"
    elif source == "sidecar" and state == "accepted":
        path = Path(run_id)
        try:
            record = json.loads((path if path.is_absolute() else repo / path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if not isinstance(record, dict):
            record = {}
        identity = model_registry.record_identity(record, token=record.get("requestedModel"))
        data = model_registry.load()
        if record.get("transport") in data["transports"] and model_registry.attestation_for(record["transport"], data) and not record.get("attestedModel"):
            identity = {"model": None, "basis": None, "modelObserved": False}

    def mutation(rec):
        _require(rec, task_id)
        jobs = rec.setdefault("active_jobs", [])
        matched = next((j for j in jobs if _same_run(j.get("run_id"), run_id) and j.get("label") == label), None)
        if matched is None:
            old = next((j for j in reversed(archived_rows(task_id)) if j.get("kind") == "job"
                        and _same_run(j.get("run_id"), run_id) and j.get("label") == label), None)
            matched = dict(old or {}, run_id=run_id, label=label, source=source)
            matched.pop("kind", None)
            jobs.append(matched)
        matched.update(state=state, at=now())
        if role is not None:
            matched["role"] = role
        if files is not None:
            matched["files"] = files
            matched["baseFiles"] = (dict(bases) if base_files is not None else
                {p: (matched.get("baseFiles") or {}).get(p, bases[p]) for p in files})
        for field, value in (("inputFiles", input_files), ("units", units), ("origins", origins)):
            if value is not None:
                matched[field] = copy.deepcopy(value)
        if log is not None:
            matched["log"] = log
        if identity is not None:
            matched.update(model=identity["model"], identityBasis=identity["basis"], modelObserved=identity["modelObserved"])
        return matched

    return _mutate(task_id, mutation)


def add_slice(task_id, slice_id, state):
    if state not in SLICE_STATES:
        raise KeyError("slice state %r is not one of %s" % (state, ", ".join(SLICE_STATES)))

    def mutation(rec):
        _require(rec, task_id)
        rows = rec.setdefault("slices", [])
        for row in rows:
            if row.get("id") == slice_id:
                row["state"] = state
                row["at"] = now()
                return row
        row = {"id": slice_id, "state": state, "at": now()}
        rows.append(row)
        return row

    return _mutate(task_id, mutation)


def _session_key(session_id):
    """Records are opened with either the full session id or the 8-char sid the hooks print; both name one session."""
    return (session_id or "")[:8].lower()


def active(session_id, require=None, *, directory=None):
    """The newest record opened or bound for the session; with `require`, the newest that holds that key.

    A key whose write stamps `<key>At` (rigor) orders by that stamp, so an unrelated write to an older record
    never makes its value the newest."""
    directory = record_dir() if directory is None else directory
    key = _session_key(session_id)
    newest = None
    stamp = lambda rec: (rec.get(require + "At") if require else None) or rec.get("updated") or ""
    try:
        names = os.listdir(directory)
    except OSError:
        return None
    for name in names:
        if not name.endswith(".json"):
            continue
        rec = _hook_state.read_json_salvage(os.path.join(directory, name))
        if not key or _session_key(rec.get("session_id")) != key or (require and not rec.get(require)):
            continue
        if newest is None or stamp(rec) > stamp(newest):
            newest = rec
    return newest


def triage_for_session(session_id):
    """The triage fields of the session's newest record that still holds a triage block (one written before the
    record stopped holding sizing), else None."""
    rec = active(session_id, require="triage")
    return (rec.get("triage") or {}).get("fields") if rec else None


def task_for(explicit, session=None):
    """The task a brief-building tool judges against: an explicit id wins, an explicit False opts out, and
    otherwise the session's newest record (`session`, else CLAUDE_CODE_SESSION_ID) names it, or None."""
    if explicit is False:
        return None
    if explicit:
        return str(explicit)
    rec = active(session or os.environ.get("CLAUDE_CODE_SESSION_ID") or "")
    return rec.get("task_id") if rec else None


def _write_owner_turns(session_id, out_dir):
    import session_digest
    project = os.environ.get("CLAUDE_PROJECT_DIR") or harness_root()
    return session_digest.write_owner_turn_pages(session_id, out_dir, project)


def acceptance_text(task_id, out_dir=None):
    """The record's brief block, under the heading every brief-building tool writes (`lens_briefs`,
    `sidecar_fanout`): its title, record path, requirements and exclusions with their provenance, and,
    when `out_dir` is given, the owner turns of each source session written there and named. Every
    path it names is in the checkout or run directory, never a raw transcript. Raises RecordMissing
    when the record does not exist."""
    rec = load(task_id)
    if not rec:
        raise RecordMissing("no task record %s under %s" % (task_id, record_dir()))
    lines = ["", "## Acceptance test (task %s)" % task_id,
             "Title: %s" % (rec.get("title") or "(no title)"),
             "Record: `%s`" % Path(path_for(task_id)).resolve().as_posix()]
    if out_dir is not None:
        for sid in _source_sessions(rec):
            pages = _write_owner_turns(sid, out_dir)
            label = "Owner turns (session %s)" % sid[:8]
            lines.append(label + (": " + ", ".join("`%s`" % path for path in pages) if pages else ": none readable"))
    lines.append("Each item below is the dispatcher's reading of the owner's goal. Judge the subject against your mandate "
                 "and against the aim the owner's words behind each item state: a subject that misses that aim has a "
                 "finding, and an item whose wording asks for more or other than that aim is a finding against the item.")
    items = [_item_line("Requirement", row) for row in _item_rows(rec.get("requirements"))]
    items += [_item_line("Exclusion", row) for row in _item_rows(rec.get("exclusions"))]
    lines += items or ["- The record holds no requirement or exclusion yet."]
    return "\n".join(lines) + "\n"


def _owner_turn_rows(transcript):
    """(uuid, text, timestamp) for each owner turn of `transcript`, in order; None when unreadable."""
    import _owner_text
    try:
        with open(transcript, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return None
    turns = []
    for index, line in enumerate(lines):
        try:
            entry = json.loads(line)
            row = _owner_text.classify(entry, index + 1, raw=line)
            text = _owner_text.owner_turn_text(row)
        except Exception:
            continue
        if text:
            stamp = entry.get("timestamp") if isinstance(entry, dict) else None
            turns.append((row.uuid, text, stamp if isinstance(stamp, str) else None))
    return turns


def _owner_turns(transcript):
    """Condition projection: spoken prompts, picked answers and typed command arguments."""
    turns = _owner_turn_rows(transcript)
    return None if turns is None else [(uuid, text) for uuid, text, _stamp in turns]


def _owner_transcript(session_id, project=None):
    import session_digest
    project = str(project or os.environ.get("CLAUDE_PROJECT_DIR") or harness_root())
    return session_digest.owner_turn_transcript(project, session_id)


def _resolve_items(items, rec=None, session_id=None):
    """Resolve each requirement/exclusion row's provenance. An `owner` item stores the owner turn whose
    turn text holds its quote (uuid, session, transcript and timestamp); a quote no owner turn holds
    stores as `agent`. Returns (rows, sessions the quotes came from)."""
    rec = rec or {}
    ordered = []
    for sid in [session_id, *(rec.get("source_sessions") or []), rec.get("session_id"),
                os.environ.get("CLAUDE_CODE_SESSION_ID")]:
        if isinstance(sid, str) and sid.strip() and sid not in ordered:
            ordered.append(sid)
    cache = {}
    found = []

    def lookup(text):
        for sid in ordered:
            if sid not in cache:
                path = _owner_transcript(sid)
                cache[sid] = (path, _owner_turn_rows(path) if path else None)
            path, turns = cache[sid]
            if not turns:
                continue
            for uuid, turn_text, stamp in reversed(turns):
                if text in turn_text:
                    return {"text": text, "provenance": "owner", "message_id": uuid, "session_id": sid,
                            "transcript": str(path), "said_at": stamp}
        return None

    rows = []
    for item in items:
        text = item["text"] if isinstance(item, dict) else item
        prov = item.get("provenance", "agent") if isinstance(item, dict) else "agent"
        if prov == "owner":
            hit = lookup(text)
            if hit:
                if hit["session_id"] not in found:
                    found.append(hit["session_id"])
                rows.append(hit)
                continue
            prov = "agent"
        rows.append({"text": text, "provenance": prov})
    return rows, found


def _session_transcript(session_id):
    import session_digest
    return str(session_digest.session_store(os.environ.get("CLAUDE_PROJECT_DIR") or harness_root(), session_id)
               / (session_id + ".jsonl"))


def _msys_restored(quote):
    """Git Bash rewrites an argv value starting with `/` (an owner's `/command`) into `<Git root>/...` before
    Python reads it; undo exactly that prefix, and only under MSYS, whose root is EXEPATH's parent. EXEPATH is a
    Windows path wherever it is read, so it is split as one."""
    exepath = os.environ.get("EXEPATH")
    if not os.environ.get("MSYSTEM") or not exepath:
        return quote
    root = ntpath.dirname(exepath.rstrip("\\/")).replace("\\", "/").rstrip("/") + "/"
    if quote.lower().startswith(root.lower()):
        return "/" + quote[len(root):]
    return quote


def _condition_holders(turns, kind, quote):
    """The owner turns that hold `quote`. A `spend` quote is the literal `--<mode>` token, verified by the same
    word-bounded, pasted-block-excluding rule `spend_mode` reads (`_owner_text.holds_token`), so a turn that only
    pastes the token never binds the condition. Any other quote is the owner's words, matched in their turn."""
    if kind == "spend" and quote.startswith("--"):
        import _owner_text
        return [uuid for uuid, text in turns if _owner_text.holds_token(text, quote[2:])]
    return [uuid for uuid, text in turns if quote in text]


def record_condition(task_id, kind, quote, effect, session_id=None, transcript=None, until=None):
    """Store a run condition against the owner turn that holds `quote`. Refuses an unknown kind, an empty
    quote, an unreadable transcript, or a quote no owner turn of the session holds. A delegate
    (`in_delegate`: a launcher or `claude -p` child) is stored with `delegate` true, never refused, except for a `spend`
    condition: that is the owner's lean posture, so a delegate cannot record one. A `spend` condition
    also needs an effect of lean or normal and an `until` ISO time with a zone."""
    if kind not in CONDITION_KINDS:
        raise ConditionRefused("condition kind must be one of %s" % ", ".join(CONDITION_KINDS))
    if kind == "spend":
        if in_delegate({}, os.environ):
            raise ConditionRefused("a delegate cannot record a spend condition; the owner sets lean or normal")
        if effect not in SPEND_EFFECTS:
            raise ConditionRefused("a spend condition's effect must be one of %s" % ", ".join(SPEND_EFFECTS))
        if not until:
            raise ConditionRefused("a spend condition needs --until: an ISO time with a zone")
        if until_epoch(until) is None:
            raise ConditionRefused("--until must be an ISO time with a zone, e.g. 2031-01-01T00:00:00Z")
    quote = _msys_restored((quote or "").strip())
    if not quote:
        raise ConditionRefused("condition needs the owner's words in --quote")
    session_id = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    if not transcript:
        if not session_id:
            raise ConditionRefused("no session id: set CLAUDE_CODE_SESSION_ID or pass the transcript")
        transcript = _session_transcript(session_id)
    turns = _owner_turns(transcript)
    if turns is None:
        raise ConditionRefused("cannot read the session transcript %s" % transcript)
    holders = _condition_holders(turns, kind, quote)
    if not holders:
        raise ConditionRefused("no owner turn in this session holds the quote")

    def mutation(state):
        _require(state, task_id)
        rows = state.setdefault("conditions", [])
        row = {"id": "C%d" % (len(rows) + 1), "kind": kind, "quote": quote, "effect": effect,
               "message_id": holders[-1], "session_id": session_id, "transcript": str(transcript),
               "delegate": in_delegate({}, os.environ), "at": now()}
        if until is not None:
            row["until"] = until
        rows.append(row)
        return row

    return _mutate(task_id, mutation)


def _condition_row(condition):
    row = {"id": condition.get("id"), "kind": "condition", "status": "fresh", "detail": None}
    turns = _owner_turns(condition.get("transcript") or "")
    if turns is None:
        row.update(status="MISSING", detail=condition.get("transcript"))
    elif not any(uuid == condition.get("message_id") and (condition.get("quote") or "\0") in text
                 for uuid, text in turns):
        row.update(status="UNRESOLVED", detail=condition.get("message_id"))
    elif condition.get("delegate"):
        row.update(status="DELEGATE", detail="recorded by a delegate")
    return row


def _apply_evidence_status(row, evidence):
    """MISSING when a path cannot be read, STALE when its hash moved; the first MISSING wins."""
    for ev in evidence:
        current = sha256(ev.get("path", ""))
        if current is None:
            row.update(status="MISSING", detail=ev.get("path"))
            return
        if current != ev.get("sha256"):
            row.update(status="STALE", detail=ev.get("path"))


def _item_provenance_row(row_id, kind, item):
    """MISSING when the stored transcript cannot be read, UNRESOLVED when its turn no longer holds the
    stored quote or uuid."""
    row = {"id": row_id, "kind": kind, "status": "fresh", "detail": None}
    turns = _owner_turns(item.get("transcript") or "")
    if turns is None:
        row.update(status="MISSING", detail=item.get("transcript"))
    elif not any(uuid == item.get("message_id") and (item.get("text") or "\0") in text
                 for uuid, text in turns):
        row.update(status="UNRESOLVED", detail=item.get("message_id"))
    return row


def check_record(task_id, rerun=False):
    rec = load(task_id)
    if not rec:
        raise KeyError("no record for %s" % task_id)
    rows = []
    for d in rec.get("decisions", []):
        row = {"id": d.get("id"), "kind": "decision", "status": "fresh", "detail": None}
        _apply_evidence_status(row, d.get("evidence") or [])
        gap = _premise_gap(d)
        if gap:
            if row["status"] == "fresh":
                row["status"] = "UNCHECKED"
            row["detail"] = "; ".join(filter(None, (row["detail"], gap)))
        elif rerun:
            verdict = _check_evidence_items(d)
            row["repro"] = verdict["verdict"]
            row["evidence_verdict"] = verdict
            if verdict["verdict"] != "VERIFIED":
                row["detail"] = "; ".join(filter(None, (row["detail"], _evidence_detail(verdict))))
        else:
            row["repro"] = "stored"
        rows.append(row)
    for prefix, field, kind in (("R", "requirements", "requirement"), ("E", "exclusions", "exclusion")):
        for index, item in enumerate(_item_rows(rec.get(field)), 1):
            if item.get("provenance") == "owner":
                rows.append(_item_provenance_row("%s%d" % (prefix, index), kind, item))
    rows += [_condition_row(c) for c in rec.get("conditions", [])]
    return rows


def _clip(text, limit):
    return text if len(text) <= limit else text[:max(0, limit - 1)].rstrip() + "…"


def _review_line(task_id):
    """`review: <rows> ledger rows, <n> non-covering outcomes (...)` over the review-ledger rows that name the task, or
    None when it has none or the ledger cannot be read: the pointer is advisory and never fails the block."""
    try:
        import review_ledger
        rows = review_ledger.read_rows(review_ledger.ledger_path(Path(harness_root())))[0]
        mine = [row for row in rows if row.get("task") == task_id]
        if not mine:
            return None
        bad = sum(row.get("outcome") not in review_ledger.COVERING_OUTCOMES for row in mine)
        return "review: %d ledger rows, %d non-covering outcomes (review_ledger.py rows --task %s)" % (len(mine), bad, task_id)
    except Exception:
        return None


def _goal_lines(rec):
    """One line per requirement and exclusion, each led by its `check_record` id (R1.., E1..), so a report can name
    every one and a reader can see which it left out."""
    return ([_item_line("R%d requirement" % i, row) for i, row in enumerate(_item_rows(rec.get("requirements")), 1)]
            + [_item_line("E%d exclusion" % i, row) for i, row in enumerate(_item_rows(rec.get("exclusions")), 1)])


def goal_block(task_id):
    """The record's goal, whole: its title, then every requirement and exclusion with its provenance; '' when the
    record is missing or states no goal."""
    rec = load(task_id)
    lines = _goal_lines(rec) if rec else []
    if not lines:
        return ""
    return "\n".join(["[task-goal] %s: %s" % (task_id, rec.get("title") or "")] + lines)


def render_block(task_id, max_bytes=BLOCK_BYTES):
    """The bounded injection text. Requirements and exclusions stay whole; decisions, slices and jobs
    are water-filled in that order; anything left out is named with the show command.
    One `review:` line follows the conditions when the review ledger holds rows naming the task."""
    rec = load(task_id)
    if not rec:
        return ""
    size = lambda lines: len("\n".join(lines).encode("utf-8"))  # noqa: E731
    head = ["[task-record] %s phase=%s next=%s" % (task_id, rec.get("phase"), rec.get("next_action"))]
    if rec.get("rigor"):
        head.append("rigor: " + rec["rigor"])
    if rec.get("mode"):
        head.append("mode: " + rec["mode"])
    head += [_clip('- condition %s %s: %s (owner: "%s")' % (c.get("id"), c.get("kind"), c.get("effect"), c.get("quote")),
                   200) for c in rec.get("conditions", [])]
    review = _review_line(task_id)
    if review:
        head.append(review)
    files = (rec.get("scope") or {}).get("files") or []
    if files:
        head.append(_clip("- files: " + ", ".join(files), 400))
    head += _goal_lines(rec)
    footer_worst = "omitted: 9999 decisions, 9999 slices, 9999 jobs. Full record: " + SHOW % task_id
    budget = max_bytes - size(head) - len(footer_worst.encode("utf-8")) - 2
    decisions = ["- %s [%s]: %s" % (d.get("id"), d["premise_check"], d.get("text", ""))
                 for d in map(_decision_view, rec.get("decisions", []))]
    jobs = ["- job %s %s %s" % (j.get("run_id"), j.get("label"), j.get("state")) for j in rec.get("active_jobs", [])]
    slices = ["- slice %s %s" % (r.get("id"), r.get("state")) for r in rec.get("slices", [])]
    kept, omitted = [], {"decisions": 0, "slices": 0, "jobs": 0}
    for name, rows in (("decisions", decisions), ("slices", slices), ("jobs", jobs)):
        for row in rows:
            candidate = _clip(row, 200)
            cost = len(candidate.encode("utf-8")) + 1
            if cost <= budget:
                kept.append(candidate)
                budget -= cost
            else:
                omitted[name] += 1
    lines = head + kept
    if any(omitted.values()):
        lines.append("omitted: %d decisions, %d slices, %d jobs. Full record: %s"
                     % (omitted["decisions"], omitted["slices"], omitted["jobs"], SHOW % task_id))
    return "\n".join(lines)


def main(argv=None):
    import triage
    ap = argparse.ArgumentParser(description="One durable record per task.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("open"); p.add_argument("task_id"); p.add_argument("--session")
    p.add_argument("--title"); p.add_argument("--owner")
    p.add_argument("--spec", help="JSON spec for a one-call open"); p.add_argument("--reset", action="store_true")
    p = sub.add_parser("set"); p.add_argument("task_id"); p.add_argument("--phase"); p.add_argument("--next")
    p.add_argument("--owner"); p.add_argument("--files", nargs="*"); p.add_argument("--rigor", choices=triage.RIGORS)
    p.add_argument("--mode", choices=triage.MODES)
    p = sub.add_parser("add"); p.add_argument("task_id"); p.add_argument("kind", choices=sorted(ITEM_KINDS))
    p.add_argument("text"); p.add_argument("--evidence", nargs="*")
    p.add_argument("--provenance", choices=PROVENANCES, default="agent",
                   help="requirement or exclusion: owner (quote found in an owner turn), approved, or agent")
    p.add_argument("--evidence-item", action="append", help="decision evidence JSON; repeat for each item")
    p.add_argument("--supersedes", action="append",
                   help="a live decision id this decision replaces (it moves to the archive), or the one R<n>/E<n> "
                        "row a requirement or exclusion replaces in place")
    p.add_argument("--reproduction", help=argparse.SUPPRESS)
    p = sub.add_parser("supersede"); p.add_argument("task_id"); p.add_argument("old_id")
    p.add_argument("--by", required=True, help="the live decision that replaces old_id")
    p = sub.add_parser("job"); p.add_argument("task_id"); p.add_argument("--run", required=True)
    p.add_argument("--label", required=True); p.add_argument("--source", choices=("workflow", "sidecar", "session"), required=True)
    p.add_argument("--role", choices=JOB_ROLES)
    p.add_argument("--subject", action="append")
    p.add_argument("--input", action="append", dest="inputs")
    p.add_argument("--log", help="a log or record file the job writes; the per-prompt goal line reports its end")
    p.add_argument("--state", required=True, choices=JOB_STATES,
                   help="a finished state leaves the active jobs; launched and running stay active")
    p = sub.add_parser("slice"); p.add_argument("task_id"); p.add_argument("--id", required=True)
    p.add_argument("--state", required=True)
    p = sub.add_parser("show"); p.add_argument("task_id")
    p = sub.add_parser("condition"); p.add_argument("task_id")
    p.add_argument("--kind", required=True, choices=CONDITION_KINDS)
    p.add_argument("--quote", required=True); p.add_argument("--effect", required=True)
    p.add_argument("--until", help="spend conditions: the ISO time the posture ends, with a zone")
    p = sub.add_parser("active"); p.add_argument("--session", required=True)
    p = sub.add_parser("block"); p.add_argument("task_id"); p.add_argument("--max-bytes", type=int, default=BLOCK_BYTES)
    p = sub.add_parser("check"); p.add_argument("task_id"); p.add_argument("--rerun", action="store_true")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    try:
        if a.cmd == "open":
            if a.spec:
                if a.session or a.title or a.owner:
                    raise _spec_refusal("--spec supplies session, title and scope.owner; drop --session, --title "
                                        "and --owner")
                print(json.dumps(_record_view(open_from_spec(a.task_id, a.spec, reset=a.reset)), indent=1))
            else:
                if not a.session or not a.title:
                    raise _spec_refusal("open needs --session and --title, or --spec <spec.json>")
                print(json.dumps(open_record(a.task_id, a.session, a.title, a.owner, reset=a.reset), indent=1))
        elif a.cmd == "set":
            set_fields(a.task_id, phase=a.phase, next_action=a.next, owner=a.owner, files=a.files, rigor=a.rigor,
                       mode=a.mode)
            print(json.dumps(_record_view(load(a.task_id)), indent=1))
        elif a.cmd == "supersede":
            print(json.dumps(supersede(a.task_id, a.old_id, a.by), indent=1))
        elif a.cmd == "add":
            if a.reproduction is not None:
                raise EvidenceRefused(REPRODUCTION_REPLACEMENT)
            try:
                items = [json.loads(item) for item in a.evidence_item] if a.evidence_item is not None else None
            except json.JSONDecodeError as exc:
                raise EvidenceRefused("--evidence-item needs JSON: %s" % exc.msg)
            print(json.dumps(add_item(a.task_id, a.kind, a.text, evidence=a.evidence,
                                      evidence_items=items, supersedes=a.supersedes,
                                      provenance=a.provenance), indent=1))
        elif a.cmd == "job":
            print(json.dumps(add_job(a.task_id, a.run, a.label, a.source, a.state, role=a.role,
                                     subject=a.subject, inputs=a.inputs, log=a.log), indent=1))
        elif a.cmd == "slice":
            print(json.dumps(add_slice(a.task_id, a.id, a.state), indent=1))
        elif a.cmd == "show":
            rec = load(a.task_id)
            if not rec:
                print("no record for %s" % a.task_id, file=sys.stderr)
                return 1
            print(json.dumps(_record_view(rec), indent=1))
        elif a.cmd == "condition":
            print(json.dumps(record_condition(a.task_id, a.kind, a.quote, a.effect, until=a.until), indent=1))
        elif a.cmd == "active":
            rec = active(a.session)
            print(json.dumps(_record_view(rec), indent=1) if rec else "")
        elif a.cmd == "block":
            print(render_block(a.task_id, a.max_bytes))
        elif a.cmd == "check":
            rows = check_record(a.task_id, rerun=a.rerun)
            for r in rows:
                print("%-8s %-4s %-12s %s%s" % (r["status"], r["id"], r["kind"], r.get("repro") or "",
                                               (" " + r["detail"]) if r.get("detail") else ""))
            bad = [r for r in rows if r["status"] != "fresh" or r.get("repro") in ("UNVERIFIED", "UNCHECKED")]
            return 1 if bad else 0
    except RecordTooLarge as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return 1
    except KeyError as exc:
        print("REFUSED: %s" % exc.args[0], file=sys.stderr)
        return 1
    except (TriageRefused, ConditionRefused, EvidenceRefused, OpenRefused) as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
