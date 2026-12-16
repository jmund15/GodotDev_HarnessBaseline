#!/usr/bin/env python3
"""Proof for the seat outcome rule, whose one home is `review_result.seat_outcome` (the reducer every ingress
shares). Each `ROWS` row hands its per-key token to the reducer and its per-mandate outcomes must equal `EXPECTED`
(the outcomes the retired `review_fanout.js` engine's twin rule gave the same rows, held to this reducer by this
proof's former engine comparison). `ROUTE_ROWS` feeds each seat return, the capability-partial one and its negative
controls, and the must-read coverage cases, through `review_result.ingest` plus `review_ledger._sidecar_seats`, so
the capability-partial fact and must-read verdict are computed from the return rather than handed in.
`ingress_rows` records one seat through each of the three source flags that read a seat (`--seats-file`,
`--run`, `--sidecar-result`) and requires one coverage decision from all three.

    python3 .claude/tests/test_seat_outcome_parity.py
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
LEDGER = os.path.join(TOOLS, "review_ledger.py")
sys.path.insert(0, TOOLS)
import review_ledger  # noqa: E402
import review_result  # noqa: E402

# name, status, keys, tokens (the per-key token the seat carries), stoppedAt, capabilityPartial (the route's fact)
ROWS = [
    ("clean one-key", "ok", ["a"], {"a": "clean"}, "exhausted-leads", False),
    ("findings one-key", "ok", ["a"], {"a": "findings"}, "exhausted-leads", False),
    ("mixed across mandates", "ok", ["a", "b", "c"],
     {"a": "findings", "b": "clean", "c": "not-reached"}, "exhausted-leads", False),
    ("partial covers nothing", "partial", ["a", "b"], {"a": "clean", "b": "findings"}, "budget", False),
    ("partial keeps a not-reached token", "partial", ["a", "b"], {"a": "clean", "b": "not-reached"}, "budget", False),
    ("not-reached token stopped blocked", "ok", ["a", "b"], {"a": "clean", "b": "not-reached"}, "blocked", False),
    ("uncovered seat reaches nothing", "uncovered", ["a", "b"],
     {"a": "clean", "b": "findings"}, "exhausted-leads", False),
    ("uncovered seat stopped blocked", "uncovered", ["a"], {"a": "clean"}, "blocked", False),
    ("failed seat fails every mandate", "failed", ["a", "b"], {"a": "clean", "b": "findings"}, None, False),
    ("partial one-key seat covers nothing", "partial", ["a"], {"a": "clean"}, "budget", False),
    ("uncovered seat, every key not-reached, stopped blocked", "uncovered", ["a", "b"],
     {"a": "not-reached", "b": "not-reached"}, "blocked", False),
    ("capability-partial seat keeps its map tokens", "partial", ["a", "b", "c"],
     {"a": "clean", "b": "findings", "c": "not-reached"}, "exhausted-leads", True),
    ("capability-partial one-key seat keeps its token", "partial", ["a"], {"a": "clean"}, "exhausted-leads", True),
    ("rejected partial covers nothing", "partial", ["a", "b"],
     {"a": "clean", "b": "findings"}, "exhausted-leads", False),
]

EXPECTED = [
    {"a": "clean"},
    {"a": "findings"},
    {"a": "findings", "b": "clean", "c": "not-reached"},
    {"a": "incomplete", "b": "incomplete"},
    {"a": "incomplete", "b": "not-reached"},
    {"a": "clean", "b": "blocked"},
    {"a": "not-reached", "b": "not-reached"},
    {"a": "blocked"},
    {"a": "failed", "b": "failed"},
    {"a": "incomplete"},
    {"a": "blocked", "b": "blocked"},
    {"a": "clean", "b": "findings", "c": "not-reached"},
    {"a": "clean"},
    {"a": "incomplete", "b": "incomplete"},
]


def py_outcomes():
    return [{key: review_result.seat_outcome(status, tokens[key], stopped, partial) for key in keys}
            for _, status, keys, tokens, stopped, partial in ROWS]


# One seat return: a valid map with a `not-reached` key, one legal `capability` gap, zero findings.
A_CS = {"path": "src/a.cs", "lines": 40}
CAPABILITY_GAP = {"item": "src/scene.tscn", "reason": "capability"}
CAPABILITY_PARTIAL_RETURN = {"findings": [], "gaps": [CAPABILITY_GAP],
                   "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads", "basis": "read a.cs",
                               "mandates": {"a": "clean", "b": "not-reached"}}}


def _seat_return(findings=(), map=None, gaps=(CAPABILITY_GAP,), **checked):
    """A two-key seat return: one legal gap by default, `checked` fields overriding a valid provenance."""
    provenance = dict({"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads", "basis": "read a.cs"},
                      **checked)
    if map is not None:
        provenance["mandates"] = map
    return {"findings": list(findings), "gaps": list(gaps), "checked": provenance}


def _finding(agent):
    return {"agent": agent, "action": "FIX", "category": "bug", "file": "src/a.cs:1", "description": "defect",
            "rationale": "reason"}


def _replay():
    """The plan-check seat `plc-doctrine-consistency`'s spilled return: 14 findings, three free-text gaps and a
    one-key map. It never read the row's must-read entry, so both routes fail the seat; its free-text gaps are notes."""
    text = open(os.path.join(HERE, "fixtures", "plan_check_doctrine_consistency_replay.spill.md"),
                encoding="utf-8").read()
    return review_ledger._import("review_result").text_body(text)


MAP = {"a": "clean", "b": "findings"}
REPLAY = "plc-doctrine-consistency"
# name, seat return, its keys, the outcomes both routes must give, and the seat's must-read list when the row is
# about one; otherwise the list is src/a.cs, which every return reads whole, plus each item a typed gap names. Rows 2
# to 6 are negative controls.
MUST = [A_CS, {"path": "src/scene.tscn", "lines": 12}]
IMPACT = [{"path": "src/Core/ImpactPhysics.cs", "lines": 900}]
ROUTE_ROWS = [
    ("capability-partial return keeps its map", CAPABILITY_PARTIAL_RETURN, ["a", "b"], {"a": "clean", "b": "not-reached"}),
    ("rejected entry covers nothing", _seat_return([_finding("b"), None], MAP), ["a", "b"],
     {"a": "incomplete", "b": "incomplete"}),
    ("invalid checked covers nothing", _seat_return([_finding("b")], MAP, basis=""), ["a", "b"],
     {"a": "incomplete", "b": "incomplete"}),
    ("stoppedAt blocked covers nothing", _seat_return([_finding("b")], MAP, stoppedAt="blocked"), ["a", "b"],
     {"a": "incomplete", "b": "incomplete"}),
    ("stoppedAt blocked whose map names the block keeps its other tokens",
     _seat_return([_finding("b")], {"a": "not-reached", "b": "findings"}, gaps=(), stoppedAt="blocked"), ["a", "b"],
     {"a": "blocked", "b": "findings"}),
    ("stoppedAt blocked naming the block with a rejected entry covers nothing",
     _seat_return([_finding("b"), None], {"a": "not-reached", "b": "findings"}, gaps=(), stoppedAt="blocked"),
     ["a", "b"], {"a": "blocked", "b": "incomplete"}),
    ("a valid map's not-reached key, with no gap, leaves the other key's findings",
     _seat_return([_finding("b")], {"a": "not-reached", "b": "findings"}, gaps=()), ["a", "b"],
     {"a": "not-reached", "b": "findings"}),
    ("a valid map's not-reached key, with no gap or finding, leaves the other key's clean",
     _seat_return(map={"a": "clean", "b": "not-reached"}, gaps=()), ["a", "b"], {"a": "clean", "b": "not-reached"}),
    ("no map reaches nothing", _seat_return(), ["a", "b"], {"a": "not-reached", "b": "not-reached"}),
    ("a finding whose agent names the lens keeps the map", _seat_return([_finding("seat")], MAP), ["a", "b"], MAP),
    ("a no-gap finding whose agent names the lens keeps the map", _seat_return([_finding("seat")], MAP, gaps=()),
     ["a", "b"], MAP),
    ("plan-check replay's unread must-read entry, self-reported, leaves the seat unproven", _replay(), [REPLAY],
     {REPLAY: "incomplete"}),
    ("a free-text gap on a seat that read its list is a note", _seat_return(map=MAP, gaps=("did not read the generated scene",)),
     ["a", "b"], MAP),
    ("an unread must-read entry with no legal gap, self-reported, leaves the seat unproven", _seat_return(map=MAP, gaps=()),
     ["a", "b"], {"a": "incomplete", "b": "incomplete"}, MUST),
    ("an outside-lens gap on the unread entry keeps the seat complete",
     _seat_return(map=MAP, gaps=({"item": "src/scene.tscn", "reason": "outside-lens"},)), ["a", "b"], MAP, MUST),
    ("a capability gap on the unread entry keeps the seat's map", _seat_return(map=MAP), ["a", "b"], MAP, MUST),
    ("no map, one key, a finding", _seat_return([_finding("a")], gaps=()), ["a"], {"a": "findings"}),
    ("no map, one key, clean", _seat_return(gaps=()), ["a"], {"a": "clean"}),
    ("a must-read entry read only through line 437, self-reported, leaves the seat unproven",
     _seat_return(map=MAP, gaps=(), toolsUsed=["Read:src/Core/ImpactPhysics.cs:1-437"]), ["a", "b"],
     {"a": "incomplete", "b": "incomplete"}, IMPACT),
    ("Read ranges that together cover a must-read entry keep the map",
     _seat_return(map=MAP, gaps=(), toolsUsed=["Read:src/Core/ImpactPhysics.cs:438-900",
                                               "Read:src/Core/ImpactPhysics.cs:1-437"]), ["a", "b"], MAP, IMPACT),
]


def default_must_read(reply):
    """src/a.cs plus each item a typed gap of `reply` names, for a row whose subject is not the must-read list."""
    gaps = reply.get("gaps") if isinstance(reply, dict) and isinstance(reply.get("gaps"), list) else []
    return [A_CS] + [{"path": gap["item"], "lines": 12} for gap in gaps
                     if isinstance(gap, dict) and isinstance(gap.get("item"), str)]


def route_outcomes(reply, keys, must_read):
    """(sidecar mandates, kept findings) for one seat return fed through the sidecar ingest."""
    review_result = review_ledger._import("review_result")
    prepared = review_result.ingest([{"label": "seat", "mandates": keys, "payload": {"structured_output": reply},
                                      "record": {"exitCode": 0, "schemaValid": True, "engagement": "proven"},
                                      "mustRead": must_read}])
    sidecar = review_ledger._sidecar_seats(prepared, {key: {} for key in keys})[0]["mandates"]
    return sidecar, len(prepared["sources"])


# A merged catalog seat: the seat names its lens keys while its map keys catalog keys. Each catalog key keeps its
# own token; a lens never lends one key's `not-reached` to its siblings.
LENSES = ["sa-design-semantics", "sa-intuitiveness-testability"]
# The catalog keys come from the lens registry, so a lens that gains or loses a key changes the map, not the proof.
_CATALOG_KEYS = __import__("lens").seat_mandates("+".join(LENSES))
LENS_MAP = {key: ("clean", "findings", "not-reached")[index % 3] for index, key in enumerate(_CATALOG_KEYS)}


def lens_route_outcomes():
    reply = _seat_return([_finding("seat")], LENS_MAP, gaps=())
    review_result = review_ledger._import("review_result")
    prepared = review_result.ingest([{"label": "seat", "mandates": LENSES, "payload": {"structured_output": reply},
                                      "record": {"exitCode": 0, "schemaValid": True, "engagement": "proven"},
                                      "mustRead": [A_CS]}])
    sidecar = review_ledger._sidecar_seats(prepared, {key: {} for key in LENS_MAP})[0]["mandates"]
    return sidecar


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout


def _record(root, env, *argv):
    return subprocess.run([sys.executable, LEDGER, *argv], cwd=str(root), capture_output=True, text=True, env=env)


# The row's coverage decision: what the ingest forms must agree on. Provenance the transport physically carries
# (`model`, `tier`, `identityBasis`, `mustReadEvidence`) is excluded: a saved return holds no launcher pins, so
# its absence there is explicit, not a different decision.
DECISION = ("mandate", "outcome", "files", "findings", "seatMandates", "reviewer")


def ingress_rows():
    """One seat's evidence recorded through each source flag -> {form: the row's coverage decision}.

    `--seats-file` reads a live journal, `--run` the completed session tree and `--sidecar-result` a prepared
    review.json. Each records one panel row; every row must carry the same decision."""
    mandate, subject = "plc-pattern-fit", "doc:plan.md"
    tmp = Path(tempfile.mkdtemp())
    try:
        root = tmp / "repo"
        root.mkdir()
        _git(root, "init", "-q")
        (root / "plan.md").write_text("# Plan\n\nStep 1.\n", encoding="utf-8")
        _git(root, "add", "plan.md")
        _git(root, "commit", "-qm", "init")
        env = dict(os.environ, HARNESS_REVIEW_LEDGER=str(root / "ledger.jsonl"),
                   HARNESS_ESCAPE_LOG=str(root / "escape.jsonl"), HARNESS_REVIEW_SESSIONS=str(tmp / "sessions"))
        (root / "roster.json").write_text(json.dumps([{"key": mandate, "mandates": [mandate], "tier": "executor",
                                                       "effort": "high"}]), encoding="utf-8")
        checked = {"toolsUsed": ["Read:plan.md"], "stoppedAt": "nothing-in-scope", "basis": mandate + ": clean",
                   "mandates": {mandate: "clean"}}
        payload = {"findings": [], "gaps": [], "checked": checked}
        must_read = [{"path": "plan.md", "lines": 3}]
        seat = {"model": "fixture-model", "effort": "high", "tier": "executor", "mandates": [mandate],
                "mustRead": must_read}
        directory = tmp / "sessions" / "s1" / "subagents" / "workflows" / "wf_one"
        directory.mkdir(parents=True)
        (directory.parents[1]).mkdir(exist_ok=True)
        (tmp / "sessions" / "s1" / "workflows").mkdir()
        events = [{"type": "started", "agentId": "a1", "label": "review:" + mandate, "phase": "Review"},
                  {"type": "result", "agentId": "a1", "result": payload}]
        (directory / "journal.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        jobs = [{"label": "review:" + mandate, "seat": mandate, "mandates": [mandate], "mustRead": must_read}]
        (tmp / "sessions" / "s1" / "workflows" / "wf_one.json").write_text(
            json.dumps({"runId": "wf_one", "workflowName": "dispatch", "args": {"jobs": jobs}, "result": {}}),
            encoding="utf-8")
        (root / "seats.json").write_text(json.dumps({"review:" + mandate: seat}), encoding="utf-8")
        prepared = review_result.ingest([{"label": mandate, "mandates": [mandate], "mustRead": must_read,
                                          "payload": {"structured_output": payload},
                                          "record": {"exitCode": 0, "schemaValid": True, "engagement": "proven"}}])
        prepared["findings"] = [source["finding"] for source in prepared["sources"]]
        (root / "review.json").write_text(json.dumps(prepared), encoding="utf-8")
        forms = {
            "seats-file": ["--workflow-dir", str(directory), "--seats-file", str(root / "seats.json")],
            "run": ["--run", "wf_one"],
            "sidecar-result": ["--sidecar-result", str(root / "review.json")],
        }
        rows = {}
        for name, source in forms.items():
            done = _record(root, env, "record", "--stage", "plan-check", "--subject", subject, *source,
                           "--roster", str(root / "roster.json"), "--files", "plan.md",
                           "--author-model", "fixture-model")
            if done.returncode != 0:
                raise SystemExit(f"{name} record failed: {done.stderr.strip()}")
            got = json.loads(_record(root, env, "rows", "--subject", subject, "--json").stdout)
            rows[name] = {key: got[-1].get(key) for key in DECISION}
        return rows
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    bad = 0
    got_all = py_outcomes()
    if not len(ROWS) == len(EXPECTED) == len(got_all):
        print("FAIL rows: %d ROWS, %d EXPECTED, %d reduced; a dropped row would pass the zip" % (len(ROWS), len(EXPECTED), len(got_all)))
        return 1
    for row, expected, got in zip(ROWS, EXPECTED, got_all):
        ok = got == expected
        bad += not ok
        print("%-4s %s" % ("ok" if ok else "FAIL", row[0]) + ("" if ok else "\n       got=%s expected=%s" % (got, expected)))
    print("\n%d/%d rows agree" % (len(ROWS) - bad, len(ROWS)))
    for name, reply, keys, expected, *must_read in ROUTE_ROWS:
        sidecar = route_outcomes(reply, keys, must_read[0] if must_read else default_must_read(reply))
        ok = sidecar[0] == expected
        bad += not ok
        print("%-4s seat return: %s" % ("ok" if ok else "FAIL", name)
              + ("" if ok else "\n       sidecar=%s expected=%s" % (sidecar, expected)))
    sidecar = lens_route_outcomes()
    ok = sidecar == LENS_MAP
    bad += not ok
    print("%-4s a lens-keyed seat keeps each catalog key's token" % ("ok" if ok else "FAIL")
          + ("" if ok else "\n       sidecar=%s expected=%s" % (sidecar, LENS_MAP)))
    rows = ingress_rows()
    first = next(iter(rows.values()))
    for name, row in rows.items():
        ok = row == first
        bad += not ok
        print("%-4s ingress forms: %s" % ("ok" if ok else "FAIL", name)
              + ("" if ok else "\n       %s != %s" % (row, first)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
