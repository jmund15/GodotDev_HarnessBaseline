"""Sidecar review ingestion preserves sources and cannot turn missing work into clean."""
import copy
import json
import sys
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude/tools"))
import review_result


class ClaimedReadsTests(unittest.TestCase):
    def test_a_chained_shell_read_credits_each_file_its_own_spans(self):
        reads = review_result.claimed_reads(["Bash:cat src/a.cs && sed -n 1,5p src/b.cs"])
        by_path = {path: spans for path, spans in reads}
        self.assertEqual(by_path.get("src/a.cs"), [(1, review_result.math.inf)])
        self.assertEqual(by_path.get("src/b.cs"), [(1, 5)])

    def test_a_single_target_entry_keeps_one_pair(self):
        self.assertEqual(review_result.claimed_reads(["Read:src/a.cs:3-9"]), [("src/a.cs", [(3, 9)])])


class ReadCoverageCorpusTests(unittest.TestCase):
    def test_shell_reads_match_shared_corpus(self):
        corpus = json.loads((Path(__file__).with_name("read_coverage_corpus.json")).read_text(encoding="utf-8"))
        for row in corpus:
            with self.subTest(case=row["name"]):
                reads = review_result._shell_reads(row["command"], toplevel=".")
                actual = [[Path(path).as_posix().removeprefix("./"),
                           [[first, "end" if last == review_result.math.inf else last] for first, last in spans]]
                          for path, spans in reads]
                self.assertEqual(actual, row["reads"])


# Trimmed blocks from sr_runs/sr-D1.progress.jsonl: Read 20/21, Bash 18/19.
# Failed Read: sr-D6b.progress.jsonl 1969/1970. Only tool/input and ids are planted below.
_CAPTURED_READ = [
    {"type": "tool_use", "id": "call_ced555ac026348e4b3ea3c2e8f249c72", "name": "Read",
     "input": {"file_path": "/work/proj/.claude/worktrees/sr-d/.claude/plans/scaled-rigor.md", "limit": 92}},
    {"type": "tool_result", "tool_use_id": "call_ced555ac026348e4b3ea3c2e8f249c72",
     "content": "1\t# Scaled rigor: three inputs every scaled check reads, and no blanket checks", "is_error": False},
]
_CAPTURED_BASH = [
    {"type": "tool_use", "id": "call_1ede0e25d4fc4d0caf99338c6a9088fa", "name": "Bash",
     "input": {"command": "git status --short; git log --format=%B $(git merge-base HEAD main)..HEAD | grep '^Slice:'",
               "description": "Check worktree state and completed slices"}},
    {"type": "tool_result", "tool_use_id": "call_1ede0e25d4fc4d0caf99338c6a9088fa",
     "content": "(Bash completed with no output)", "is_error": False},
]
_CAPTURED_FAILED_READ = [
    {"type": "tool_use", "id": "call_aaa97b1b00e9447eaf2a1e854e0ec6f5", "name": "Read",
     "input": {"file_path": "/work/proj/.claude/worktrees/sr-d6b/.claude/scratch/sr_brief/D6b.md.amend.md"}},
    {"type": "tool_result", "tool_use_id": "call_aaa97b1b00e9447eaf2a1e854e0ec6f5",
     "content": "File does not exist.", "is_error": True},
]


def captured_events(tool, given, *, error=False, cid="s0"):
    """Plant an operation in a captured call/result pair, retaining the producer's fields."""
    call, result = copy.deepcopy(_CAPTURED_FAILED_READ if error else
                                 _CAPTURED_BASH if tool in ("Bash", "PowerShell") else _CAPTURED_READ)
    call.update(name=tool, input=given, id=cid)
    result["tool_use_id"] = cid
    return [{"message": {"content": [block]}} for block in (call, result)]


def captured_mention(text):
    # sr-D1.progress.jsonl 48, trimmed to its message/content; text is the planted mention.
    event = {"message": {"content": [{"text": "I’ll commit S29, S27, S21 and S5 in order.", "type": "text"}]}}
    event["message"]["content"][0]["text"] = text
    return event


def finding(**overrides):
    return {"agent": "plc-instruction-quality",
            "action": "FIX", "category": "bug", "critical": False,
            "file": ".claude/plans/p.md:3", "description": "defect", "rationale": "reason",
            "evidence": [{"file": ".claude/CLAUDE.md:1", "quote": "@CLAUDE.core.md"}],
            **overrides}


def seat(label, payload=None, *, mandates=None, record=None):
    return {"label": label, "mandates": mandates or ["plc-instruction-quality"],
            "payload": payload, "record": record if record is not None else {
                "exitCode": 0, "schemaValid": True, "engagement": "proven"}}


def reply(*findings, basis="plc-instruction-quality: checked source and found defects",
          tools=None, stopped="exhausted-leads"):
    return {"structured_output": {
        "checked": {"toolsUsed": tools if tools is not None else ["Read:.claude/plans/p.md"],
                    "stoppedAt": stopped, "basis": basis},
        "gaps": [], "findings": list(findings)}, "is_error": False}


class ReviewIngestionTests(unittest.TestCase):
    def test_runtime_identity_survives_ingestion_outside_findings(self):
        record = {"exitCode": 0, "schemaValid": True, "engagement": "proven", "transport": "codex",
                  "attestedModel": "runtime-reviewer", "servedModel": "client-claim", "tier": "architect",
                  "effort": "high"}
        result = review_result.ingest([seat("runtime", reply(), record=record)])
        coverage = result["coverage"][0]
        self.assertEqual(coverage["model"], "runtime-reviewer")
        self.assertTrue(coverage["modelObserved"])
        self.assertEqual(coverage["identityBasis"], "attestedModel")
        self.assertEqual((coverage["tier"], coverage["effort"]), ("architect", "high"))
        unknown = review_result.ingest([seat("unknown", reply())])["coverage"][0]
        self.assertFalse(unknown["modelObserved"])
        self.assertIsNone(unknown["model"])

    def test_missing_required_attestation_and_unread_seat_never_become_clean(self):
        missing = {"exitCode": 0, "schemaValid": True, "engagement": "proven", "transport": "codex",
                   "servedModel": "child-claim", "modelVersion": "client-version"}
        result = review_result.ingest([seat("missing", reply(), record=missing)])
        coverage = result["coverage"][0]
        self.assertFalse(coverage["modelObserved"])
        self.assertIsNone(coverage["model"])
        self.assertEqual(coverage["status"], "uncovered")
        unread = seat("unread", reply(), record=dict(missing, attestedModel="runtime"))
        unread["mustRead"] = [{"path": "src/a.cs", "lines": 4}]
        coverage = review_result.ingest([unread])["coverage"][0]
        self.assertEqual(coverage["status"], "partial")
        self.assertEqual(coverage["uncoveredMandates"], ["plc-instruction-quality"])

    def test_valid_neighbor_is_retained_when_one_finding_is_invalid(self):
        bad = finding()
        bad.pop("rationale")
        result = review_result.ingest([seat("valid", reply(finding(), bad))])
        self.assertEqual(result["counts"], {"seats": 1, "completed": 0, "partial": 1, "failed": 0,
                                             "uncovered": 0, "received": 2, "valid": 1,
                                             "rejected": 1})
        self.assertEqual([row["id"] for row in result["sources"]], ["F1"])
        self.assertEqual(result["coverage"][0]["status"], "partial")

    def test_missing_malformed_blocked_and_unengaged_are_uncovered(self):
        rows = [seat("ok", reply(finding())),
                seat("missing", None),
                seat("malformed", {"structured_output": {"findings": "wrong"}}),
                seat("blocked", reply(basis="plc-instruction-quality: blocked", stopped="blocked")),
                seat("tool-less", reply(tools=[])),
                seat("unengaged", reply(), record={"exitCode": 0, "schemaValid": True,
                                                    "engagement": "unproven"})]
        result = review_result.ingest(rows)
        self.assertEqual(result["counts"]["seats"], 6)
        self.assertEqual(result["counts"]["completed"], 1)
        self.assertEqual(result["counts"]["uncovered"], 5)
        self.assertEqual(result["counts"]["valid"], 1)
        self.assertEqual([row["id"] for row in result["sources"]], ["F1"])
        self.assertEqual({r["label"] for r in result["coverage"] if r["status"] == "uncovered"},
                         {"missing", "malformed", "blocked", "tool-less", "unengaged"})

    def test_honest_capability_gaps_without_findings_are_partial_not_uncovered(self):
        gapped = reply()
        gapped["structured_output"]["gaps"] = [{"item": "scene.tscn", "reason": "capability"}]
        tool_less = reply(tools=[])
        tool_less["structured_output"]["gaps"] = [{"item": "scene.tscn", "reason": "capability"}]
        result = review_result.ingest([seat("gapped", gapped), seat("tool-less", tool_less)])
        by = {row["label"]: row for row in result["coverage"]}
        self.assertEqual(by["gapped"]["status"], "partial")
        self.assertIn("seat reported capability gaps", by["gapped"]["issues"])
        self.assertEqual(by["tool-less"]["status"], "uncovered")
        self.assertEqual(result["counts"]["partial"], 1)
        self.assertEqual(result["counts"]["uncovered"], 1)

    def test_each_coverage_entry_carries_its_seats_legal_gaps(self):
        gap = {"item": "src/a.cs", "reason": "capability"}
        gapped = reply()
        gapped["structured_output"]["gaps"] = [gap]
        malformed = reply()
        malformed["structured_output"]["gaps"] = "not a list"
        result = review_result.ingest([seat("gapped", gapped), seat("clean", reply()), seat("malformed", malformed),
                                       seat("missing", None)])
        by = {row["label"]: (row.get("gaps", "absent"), row["status"]) for row in result["coverage"]}
        self.assertEqual(by, {"gapped": ([gap], "partial"), "clean": ([], "completed"),
                              "malformed": (None, "failed"), "missing": (None, "uncovered")})

    def test_a_capability_partial_seat_carries_its_fact_and_is_partial_with_no_finding(self):
        keys = ["plc-instruction-quality", "plc-doctrine-consistency"]

        def gapped(mapping, *findings):
            body = reply(*findings, basis="read every changed file")
            body["structured_output"]["gaps"] = [{"item": "scene.tscn", "reason": "capability"}]
            body["structured_output"]["checked"]["mandates"] = mapping
            return body
        rejected = gapped({keys[0]: "clean", keys[1]: "findings"}, finding(agent=keys[1]), {"agent": keys[1]})
        blocked = gapped({keys[0]: "clean", keys[1]: "clean"})
        blocked["structured_output"]["checked"]["stoppedAt"] = "blocked"
        result = review_result.ingest([
            seat("both", gapped({keys[0]: "clean", keys[1]: "clean"}), mandates=keys),
            seat("not-reached", gapped({keys[0]: "clean", keys[1]: "not-reached"}), mandates=keys),
            seat("rejected", rejected, mandates=keys),
            seat("blocked", blocked, mandates=keys),
            seat("no-map", gapped(None), mandates=keys),
            seat("clean", reply(), mandates=["plc-instruction-quality"])])
        by = {row["label"]: (row.get("capabilityPartial", "absent"), row["status"]) for row in result["coverage"]}
        self.assertEqual(by, {"both": (True, "partial"), "not-reached": (True, "partial"),
                              "rejected": (False, "partial"), "blocked": (False, "uncovered"),
                              "no-map": (False, "uncovered"), "clean": (False, "completed")})

    def test_seat_status_survives_reworded_issue_messages(self):
        keys = ["plc-instruction-quality", "plc-doctrine-consistency"]
        body = reply(basis="read every changed file")
        body["structured_output"]["gaps"] = [{"item": "scene.tscn", "reason": "capability"}]
        body["structured_output"]["checked"]["mandates"] = {keys[0]: "clean", keys[1]: "not-reached"}
        real = review_result._coverage

        def reworded(*args):
            checked, errors, missing = real(*args)
            return checked, ["reworded: " + error for error in errors], missing

        review_result._coverage = reworded
        try:
            row = review_result.ingest([seat("not-reached", body, mandates=keys)])["coverage"][0]
        finally:
            review_result._coverage = real
        self.assertEqual((row["capabilityPartial"], row["status"]), (True, "partial"), row["issues"])
        self.assertEqual(row["uncoveredMandates"], [keys[1]])

    def test_merged_seat_must_account_for_each_mandate(self):
        body = reply(finding())
        body["structured_output"]["checked"]["mandates"] = {"plc-instruction-quality": "findings",
                                                            "plc-doctrine-consistency": "not-reached"}
        merged = seat("merged", body, mandates=["plc-instruction-quality", "plc-doctrine-consistency"])
        result = review_result.ingest([merged])
        self.assertEqual(result["coverage"][0]["status"], "completed", "a typed not-reached is the mandate's own outcome")
        self.assertEqual(result["coverage"][0]["uncoveredMandates"], ["plc-doctrine-consistency"])
        self.assertEqual(result["counts"]["valid"], 1)
        self.assertEqual(result["sources"][0]["finding"]["description"], "defect")

    def test_merged_seat_finding_names_its_mandate_in_the_schema_agent_field(self):
        # review_findings.json has no `mandate` field; `agent` is the schema's producer key, and an
        # extra `mandate` key neither admits a finding nor rejects one.
        rows = [finding(agent="plc-instruction-quality"), finding(agent="plc-doctrine-consistency"),
                finding(agent="plc-pattern-fit")]
        body = reply(*rows)
        body["structured_output"]["checked"]["mandates"] = {"plc-instruction-quality": "findings",
                                                            "plc-doctrine-consistency": "findings"}
        result = review_result.ingest([seat(
            "merged", body, mandates=["plc-instruction-quality", "plc-doctrine-consistency"])])
        self.assertEqual(result["counts"]["valid"], 3)
        self.assertEqual(result["counts"]["rejected"], 0)
        self.assertEqual(result["coverage"][0]["uncoveredMandates"], [])
        self.assertEqual(result["coverage"][0]["status"], "completed")
        self.assertEqual(result["coverage"][0]["issues"], ["finding 2 names no mandate of its seat"])

    def test_a_stray_mandate_key_does_not_decide_a_finding(self):
        rows = [seat("merged", reply(finding(agent="plc-instruction-quality",
                                             mandate="plc-elsewhere"),
                                     basis="plc-instruction-quality: findings; "
                                            "plc-doctrine-consistency: findings"),
                     mandates=["plc-instruction-quality", "plc-doctrine-consistency"])]
        result = review_result.ingest(rows)
        self.assertEqual(result["counts"]["valid"], 1)

    def test_a_padded_file_location_is_read_the_same_way_as_a_bare_one(self):
        result = review_result.ingest([seat("padded", reply(finding(file="  .claude/plans/p.md:3  ")))])
        self.assertEqual(result["counts"]["valid"], 1)
        self.assertEqual(result["sources"][0]["finding"]["file"], "  .claude/plans/p.md:3  ")

    def test_single_mandate_seat_basis_needs_no_key_clause(self):
        # orchestration §2 asks a MERGED seat to name each mandate; a solo seat's basis is its mandate's.
        solo = review_result.ingest([seat("solo", reply(finding(), basis="read all 37 hunks"))])
        self.assertEqual(solo["coverage"][0]["status"], "completed")
        self.assertEqual(solo["coverage"][0]["uncoveredMandates"], [])
        blocked = review_result.ingest([seat("solo", reply(finding(), basis="timeout", stopped="blocked"))])
        self.assertEqual(blocked["coverage"][0]["uncoveredMandates"], ["plc-instruction-quality"])

    def test_coverage_never_reads_basis_prose(self):
        # A solo seat with no typed map is covered unless it stopped blocked; its basis words decide nothing.
        prose = "the second grep was blocked by the wide-run guard"
        solo = review_result.ingest([seat("solo", reply(finding(), basis=prose))])["coverage"][0]
        self.assertEqual((solo["status"], solo["uncoveredMandates"]), ("completed", []))
        stopped = review_result.ingest([seat("solo", reply(finding(), basis="read all 37 hunks", stopped="blocked"))])
        self.assertEqual(stopped["coverage"][0]["uncoveredMandates"], ["plc-instruction-quality"])

    def test_a_merged_seat_without_a_typed_map_reaches_no_mandate(self):
        keys = ["plc-instruction-quality", "plc-doctrine-consistency"]
        clauses = "plc-instruction-quality: findings; plc-doctrine-consistency: findings"
        row = review_result.ingest([seat("merged", reply(finding(), basis=clauses), mandates=keys)])["coverage"][0]
        self.assertEqual(row["uncoveredMandates"], keys)

    def test_a_typed_mandate_map_decides_each_mandate_before_the_basis_text(self):
        keys = ["plc-instruction-quality", "plc-doctrine-consistency"]
        body = reply(finding(), basis="read every changed file")
        checked = body["structured_output"]["checked"]
        checked["mandates"] = {keys[0]: "findings", keys[1]: "clean"}
        both = review_result.ingest([seat("merged", body, mandates=keys)])["coverage"][0]
        self.assertEqual((both["status"], both["uncoveredMandates"]), ("completed", []))
        checked["mandates"] = {keys[0]: "findings", keys[1]: "not-reached"}
        one = review_result.ingest([seat("merged", body, mandates=keys)])["coverage"][0]
        self.assertEqual(one["uncoveredMandates"], [keys[1]])
        checked["mandates"] = {keys[0]: "findings"}
        void = review_result.ingest([seat("merged", body, mandates=keys)])["coverage"][0]
        self.assertEqual(void["uncoveredMandates"], keys, "a map missing a key is void")

    def test_a_map_naming_none_of_the_seats_keys_ranks_no_worse_than_no_map_and_names_the_mismatch(self):
        basis = "read every changed file"
        keys = ["plc-instruction-quality", "plc-doctrine-consistency"]
        bare = review_result.ingest([seat("merged", reply(finding(), basis=basis), mandates=keys)])["coverage"][0]
        body = reply(finding(), basis=basis)
        body["structured_output"]["checked"]["mandates"] = {"dup-scan-3": "clean"}
        foreign = review_result.ingest([seat("merged", body, mandates=keys)])["coverage"][0]
        self.assertEqual((foreign["status"], foreign["uncoveredMandates"]),
                         (bare["status"], bare["uncoveredMandates"]))
        said = " ".join(foreign["issues"])
        self.assertIn("dup-scan-3", said)
        self.assertIn("plc-instruction-quality", said)
        self.assertNotIn("dup-scan-3", " ".join(bare["issues"]))

    def test_a_map_keyed_by_catalog_mandates_decides_a_seat_listed_by_lens_keys(self):
        # The engine scores a map keyed by catalog mandates; a job lists its seat's lens keys. One map serves both.
        lenses = ["lens-a", "lens-b"]
        expand = {"lens-a": ["m.A1", "m.A2"], "lens-b": ["m.B"]}
        saved = getattr(review_result, "_catalog_keys_of", None)
        review_result._catalog_keys_of = lambda key: expand.get(key, [key])
        try:
            body = reply(finding(), basis="read every changed file")
            checked = body["structured_output"]["checked"]
            checked["mandates"] = {"m.A1": "clean", "m.A2": "findings", "m.B": "clean"}
            both = review_result.ingest([seat("merged", body, mandates=lenses)])["coverage"][0]
            self.assertEqual((both["status"], both["uncoveredMandates"]), ("completed", []))
            checked["mandates"] = {"m.A1": "clean", "m.A2": "not-reached", "m.B": "clean"}
            part = review_result.ingest([seat("merged", body, mandates=lenses)])["coverage"][0]
            self.assertEqual(part["uncoveredMandates"], ["lens-a"], "a lens with any not-reached catalog key is uncovered")
            self.assertEqual(review_result.mandate_map(checked, lenses), {"lens-a": "not-reached", "lens-b": "clean"})
            checked["mandates"] = {"lens-a": "clean", "lens-b": "clean", "m.A1": "clean", "m.A2": "findings",
                                   "m.B": "clean"}
            mixed = review_result.ingest([seat("merged", body, mandates=lenses)])["coverage"][0]
            self.assertEqual((mixed["status"], mixed["uncoveredMandates"]), ("completed", []),
                             "a map naming both a lens and its catalog keys covers the lens")
            self.assertEqual(review_result.mandate_map(checked, lenses), {"lens-a": "findings", "lens-b": "clean"})
            checked["mandates"] = {'"m.A1"': "clean", "`m.A2`": "findings", '"m.B"': "clean"}
            quoted = review_result.ingest([seat("merged", body, mandates=lenses)])["coverage"][0]
            self.assertEqual((quoted["status"], quoted["uncoveredMandates"]), ("completed", []),
                             "a key the seat wrote with its quote marks names the same mandate")
            self.assertEqual(quoted["checked"]["mandates"], {"m.A1": "clean", "m.A2": "findings", "m.B": "clean"},
                             "every later reader gets the bare keys")
            checked["mandates"] = {"lens-a": "clean", "m.A1": "clean", "m.B": "clean", "dup-scan-3": "clean"}
            self.assertIsNone(review_result.mandate_map(checked, lenses), "an unknown key still voids the map")
            checked["mandates"] = {"m.A1": "clean", "m.B": "clean"}
            self.assertIsNone(review_result.mandate_map(checked, lenses), "a lens with neither its key nor all its "
                              "catalog keys is unaccounted")
        finally:
            review_result._catalog_keys_of = saved

    def test_explicit_not_reached_mandate_is_uncovered(self):
        body = reply(finding())
        body["structured_output"]["checked"]["mandates"] = {"plc-instruction-quality": "findings",
                                                            "plc-doctrine-consistency": "not-reached"}
        result = review_result.ingest([seat(
            "merged", body, mandates=["plc-instruction-quality", "plc-doctrine-consistency"])])
        self.assertEqual(result["coverage"][0]["status"], "completed")
        self.assertEqual(result["coverage"][0]["uncoveredMandates"], ["plc-doctrine-consistency"])

    def test_failed_or_unengaged_record_cannot_launder_findings(self):
        rows = [seat("failed", reply(finding()), record={
                    "exitCode": 1, "schemaValid": False, "engagement": "proven"}),
                seat("no-schema", reply(finding()), record={"exitCode": 0}),
                seat("unengaged", reply(finding()), record={
                    "exitCode": 0, "schemaValid": True, "engagement": "unproven"})]
        result = review_result.ingest(rows)
        self.assertEqual(result["counts"]["uncovered"], 3)
        self.assertEqual(result["counts"]["received"], 3)
        self.assertEqual(result["counts"]["valid"], 0)
        self.assertEqual(result["counts"]["rejected"], 3)
        self.assertEqual(result["sources"], [])

    def test_jsonl_loader_uses_only_the_terminal_result(self):
        self.assertTrue(hasattr(review_result, "read_payload"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seat.json.out"
            path.write_text("\n".join(json.dumps(row) for row in (
                {"type": "system", "subtype": "hook_started"},
                {"type": "result", "is_error": False, "structured_output": reply(finding())["structured_output"]},
            )) + "\n", encoding="utf-8")
            payload = review_result.read_payload(path)
            self.assertEqual(payload["structured_output"]["findings"][0]["description"], "defect")

    def test_s0_non_reads_never_receive_read_or_review_engagement_credit(self):
        with tempfile.TemporaryDirectory() as directory:
            stream = Path(directory) / "progress.jsonl"
            target = Path(directory) / "context.md"
            target.write_text("source", encoding="utf-8")
            cases = [
                ("Write", {"file_path": str(target), "content": "x"}),
                ("Edit", {"file_path": str(target), "old_string": "source", "new_string": "x"}),
                ("Bash", {"command": f"echo x > '{target}'"}),
                ("Bash", {"command": f"printf '%s' '{target}'"}),
                ("Bash", {"command": f"test -f '{target}'"}),
                ("Bash", {"command": f"unknown-reader '{target}'"}),
                ("Bash", {"command": f"cat '{target}' > /dev/null"}),
                ("Bash", {"command": f"printf 'cat {target}'"}),
                ("Grep", {"path": str(target), "pattern": "source"}),
                ("Glob", {"path": str(target), "pattern": "*"}),
            ]
            for tool, given in cases:
                with self.subTest(tool=tool, given=given):
                    stream.write_text("".join(json.dumps(e) + "\n" for e in captured_events(tool, given)),
                                      encoding="utf-8")
                    self.assertEqual(review_result.called_reads(stream), [])
                    self.assertFalse(review_result.prove_engagement(stream, [str(target)]))
                    if "command" in given:
                        self.assertEqual(review_result.target_spans(f"{tool}:{given['command']}"), [])
            stream.write_text(json.dumps(captured_mention(str(target))) + "\n", encoding="utf-8")
            self.assertFalse(review_result.prove_engagement(stream, [str(target)]))

    def test_s0_reads_use_the_paired_result_not_nearby_errors_or_mentions(self):
        with tempfile.TemporaryDirectory() as directory:
            stream = Path(directory) / "progress.jsonl"
            target = Path(directory) / "context.md"
            target.write_text("source", encoding="utf-8")
            for tool, given in (("Read", {"file_path": str(target)}),
                                ("Bash", {"command": f"cat '{target}'"}),
                                ("PowerShell", {"command": f"Get-Content '{target}'"})):
                with self.subTest(tool=tool):
                    failed = captured_events(tool, given, error=True, cid="failed")
                    ok = captured_events(tool, given, cid="ok")
                    unrelated = captured_events("Read", {"file_path": "elsewhere.md"}, error=True, cid="other")
                    events = failed + [captured_mention(str(target))]
                    stream.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
                    self.assertEqual(review_result.called_reads(stream), [])
                    self.assertFalse(review_result.prove_engagement(stream, [str(target)]))
                    for events in (ok + unrelated, failed + ok + unrelated):
                        stream.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
                        self.assertEqual([p for p, _ in review_result.called_reads(stream)], [str(target).replace('\\', '/')])
                        self.assertTrue(review_result.prove_engagement(stream, [str(target)]))

    def test_s0_external_msys_paths_are_the_same_required_file(self):
        top = 'C:/arms/t2-opus-r1'
        required = 'C:/vault/task_input.md'
        self.assertEqual(review_result.target_path('Read:/c/vault/task_input.md', top), required)

    def test_s0_shell_escaping_preserves_the_read_operand(self):
        with tempfile.TemporaryDirectory() as directory:
            stream = Path(directory) / 'progress.jsonl'
            stream.write_text(''.join(json.dumps(e) + '\n' for e in captured_events(
                'Bash', {'command': r'cat src/file\ name.md'})), encoding='utf-8')
            self.assertEqual(review_result.called_reads(stream), [('src/file name.md', [review_result.WHOLE])])

    def test_s0_successful_and_chains_are_reads(self):
        top = 'C:/arms/t2-opus-r1'
        with tempfile.TemporaryDirectory() as directory:
            stream = Path(directory) / 'progress.jsonl'
            command = f'cd "{top}" && cat NPCs/Enemy.cs && echo "=== next ===" && cat NPCs/Entity.cs'
            stream.write_text(''.join(json.dumps(e) + '\n' for e in captured_events('Bash', {'command': command})),
                              encoding='utf-8')
            self.assertEqual(review_result.called_reads(stream, toplevel=top),
                             [('NPCs/Enemy.cs', [review_result.WHOLE]), ('NPCs/Entity.cs', [review_result.WHOLE])])
            self.assertEqual(review_result.target_path(f'Bash:{command}', top), 'NPCs/Entity.cs')
            self.assertEqual(review_result.target_spans(f'Bash:{command}'), [review_result.WHOLE])
            self.assertEqual([Path(path).name for path, _ in review_result.claimed_reads([f'Bash:{command}'])],
                             ['Enemy.cs', 'Entity.cs'])

    def test_sed_line_ranges_and_head_counts_are_reads_of_their_lines_only(self):
        with tempfile.TemporaryDirectory() as directory:
            stream = Path(directory) / 'progress.jsonl'
            target = Path(directory) / 'context.md'
            target.write_text('source', encoding='utf-8')
            path = str(target).replace('\\', '/')
            reads = {
                f"sed -n '2,4p' '{target}'": [(2, 4)],
                f"sed -n 7p '{target}'": [(7, 7)],
                f"head -n 3 '{target}'": [(1, 3)],
                f"head -3 '{target}'": [(1, 3)],
            }
            for command, spans in reads.items():
                with self.subTest(command=command):
                    stream.write_text(''.join(json.dumps(e) + '\n' for e in captured_events(
                        'Bash', {'command': command})), encoding='utf-8')
                    self.assertEqual(review_result.called_reads(stream), [(path, spans)])
                    self.assertTrue(review_result.prove_engagement(stream, [str(target)]))
            refused = [f"sed -i 's/a/b/' '{target}'", f"sed 's/a/b/' '{target}'",
                       f"sed -n '1,3p' '{target}' | cat", f"sed -n '1,3p' '{target}' > out.md",
                       f"head -n 3 '{target}' other.md", f"head -c 3 '{target}'", f"head -n 0 '{target}'"]
            for command in refused:
                with self.subTest(command=command):
                    stream.write_text(''.join(json.dumps(e) + '\n' for e in captured_events(
                        'Bash', {'command': command})), encoding='utf-8')
                    self.assertEqual(review_result.called_reads(stream), [])
                    self.assertFalse(review_result.prove_engagement(stream, [str(target)]))

    def test_engagement_requires_successful_read_of_each_context_file(self):
        self.assertTrue(hasattr(review_result, "prove_engagement"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.jsonl"
            target = Path(directory) / "context.md"
            target.write_text("source", encoding="utf-8")
            started, success = captured_events("Read", {"file_path": str(target)}, cid="call_1")
            path.write_text(json.dumps(started) + "\n" + json.dumps(success) + "\n",
                            encoding="utf-8")
            self.assertTrue(review_result.prove_engagement(path, [str(target)]))
            self.assertFalse(review_result.prove_engagement(path, [str(target), "other.md"]))
            failed = dict(success)
            failed["message"] = {"content": [{"type": "tool_result", "tool_use_id": "call_1",
                                              "content": "File does not exist", "is_error": True}]}
            path.write_text(json.dumps(started) + "\n" + json.dumps(failed) + "\n",
                            encoding="utf-8")
            self.assertFalse(review_result.prove_engagement(path, [str(target)]))
            self.assertFalse(review_result.prove_engagement(path, []))

    def test_engagement_counts_each_successful_call_the_ledger_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.jsonl"
            target = Path(directory) / "context.md"
            target.write_text("source", encoding="utf-8")
            for tool, given, is_error, proven in (
                    ("Bash", {"command": f"cat '{target}'"}, False, True),
                    ("PowerShell", {"command": f"Get-Content '{target}'"}, False, True),
                    ("Bash", {"command": f"cat '{target}'"}, True, False),
                    ("Write", {"file_path": str(target)}, False, False)):
                with self.subTest(tool=tool, is_error=is_error):
                    events = captured_events(tool, given, error=is_error, cid="call_1")
                    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
                    self.assertIs(review_result.prove_engagement(path, [str(target)]), proven)

    def test_engagement_follows_a_bounded_stream_pointer_to_its_sibling(self):
        # sidecar_fanout.bound_finished_stream replaces a finished stream with a seeAlso pointer.
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "context.md"
            target.write_text("source", encoding="utf-8")
            events = captured_events("Read", {"file_path": str(target)}, cid="call_1")
            (Path(directory) / "seat.out.json").write_text(
                "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
            stream = Path(directory) / "seat.stream"
            stream.write_text(json.dumps({"seeAlso": "seat.out.json", "note": "bounded"}),
                              encoding="utf-8")
            self.assertTrue(review_result.prove_engagement(stream, [str(target)]))
            stream.write_text(json.dumps({"seeAlso": "../outside.json"}), encoding="utf-8")
            self.assertFalse(review_result.prove_engagement(stream, [str(target)]))

    def test_engagement_needs_the_exact_repo_anchored_path_not_a_basename(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.jsonl"
            required = str(ROOT / ".claude/CLAUDE.md")

            def stream(read_path):
                started, success = captured_events("Read", {"file_path": read_path}, cid="call_1")
                path.write_text(json.dumps(started) + "\n" + json.dumps(success) + "\n",
                                encoding="utf-8")
                return review_result.prove_engagement(path, [required])

            self.assertFalse(stream("CLAUDE.md"))
            self.assertFalse(stream(str(ROOT / "CLAUDE.md")))
            self.assertFalse(stream("other/.claude/CLAUDE.md"))
            self.assertTrue(stream(".claude/CLAUDE.md"))
            self.assertTrue(stream("./.claude/../.claude/CLAUDE.md"))
            self.assertTrue(stream(required.replace("\\", "/")))

    def test_review_jobs_require_explicit_mandates(self):
        self.assertTrue(hasattr(review_result, "validate_review_jobs"))
        with self.assertRaises(ValueError):
            review_result.validate_review_jobs([{"label": "one", "kind": "reviewer"}])
        with self.assertRaises(ValueError):
            review_result.validate_review_jobs([{"label": "one", "kind": "scout",
                                                "mandates": ["plc-instruction-quality"]}])
        with self.assertRaises(ValueError):
            review_result.validate_review_jobs([{"label": "one", "kind": "reviewer",
                                                "mandates": ["plc-instruction-quality"]}])
        review_result.validate_review_jobs([{"label": "one", "kind": "reviewer",
                                            "mandates": ["plc-instruction-quality"],
                                            "mustRead": [{"path": str(Path(__file__)), "lines": 1}],
                                            "contextFiles": [str(Path(__file__))]}])

    def test_consolidation_cannot_trust_self_reported_tools_without_read_event(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            context = ROOT / ".claude/CLAUDE.md"
            output = root / "one.out.json"
            output.write_text(json.dumps({"type": "result", "is_error": False,
                                          "structured_output": reply(finding())["structured_output"]}) + "\n",
                              encoding="utf-8")
            record = root / "one.record.json"
            record.write_text(json.dumps({"exitCode": 0, "schemaValid": True}), encoding="utf-8")
            stream = root / "one.stream"
            stream.write_text(json.dumps({"type": "result"}) + "\n", encoding="utf-8")
            jobs = [{"label": "one", "kind": "reviewer", "mandates": ["plc-instruction-quality"],
                     "mustRead": [{"path": ".claude/plans/p.md", "lines": 3}],
                     "contextFiles": [str(context)]}]
            results = {"one": {"exit": 0, "stdout": str(output), "record": str(record),
                               "stream": str(stream)}}
            review = review_result.consolidate(jobs, results, root)
            self.assertEqual(review["status"], "partial")
            self.assertEqual(review["counts"]["uncovered"], 1)
            self.assertEqual(review["sources"], [])

    MUST = [{"path": "src/a.cs", "lines": 437}, {"path": "src/Core/ImpactPhysics.cs", "lines": 900}]

    def _listed(self, label, gaps=(), tools=("Read:src/a.cs:1-437",), must=None, **more):
        body = reply(finding(), tools=list(tools))
        body["structured_output"]["gaps"] = list(gaps)
        row = seat(label, body)
        row["mustRead"] = [dict(entry) for entry in (self.MUST if must is None else must)]
        row.update(more)
        return row

    def test_an_unread_must_read_entry_with_no_legal_gap_leaves_the_seat_unproven(self):
        result = review_result.ingest([self._listed("skipped")])
        entry = result["coverage"][0]
        self.assertEqual(entry["status"], "partial")
        self.assertEqual(entry["unread"], ["src/Core/ImpactPhysics.cs"])
        self.assertEqual(entry["uncoveredMandates"], ["plc-instruction-quality"])
        self.assertTrue(any("ImpactPhysics.cs" in issue and "exhausted-leads" in issue for issue in entry["issues"]),
                        entry["issues"])
        self.assertEqual(result["counts"]["partial"], 1)
        self.assertEqual(result["counts"]["valid"], 1, "the unproven seat's findings stay sources")

    def test_a_must_read_entry_read_only_in_part_leaves_the_seat_unproven(self):
        part = self._listed("part", tools=("Read:src/a.cs:1-437", "Read:src/Core/ImpactPhysics.cs:1-437"))
        entry = review_result.ingest([part])["coverage"][0]
        self.assertEqual((entry["status"], entry["unread"]), ("partial", ["src/Core/ImpactPhysics.cs"]))
        self.assertTrue(any("ImpactPhysics.cs" in issue and "1-437 of 900" in issue for issue in entry["issues"]),
                        entry["issues"])

    def test_ranges_that_together_cover_a_must_read_entry_pass_the_seat(self):
        big = [{"path": "src/a.cs", "lines": 437}, {"path": "src/Big.cs", "lines": 2600}]
        rows = [self._listed("halves", tools=("Read:src/a.cs:1-437", "Read:src/Core/ImpactPhysics.cs:438-900",
                                               "Read:src/Core/ImpactPhysics.cs:1-437")),
                self._listed("comma", tools=("Read:src/a.cs:1-437", "Read:src/Core/ImpactPhysics.cs:1-500,450-900")),
                self._listed("absolute", tools=("Read:" + review_result.REPO.as_posix() + "/src/a.cs:1-200", "Read:src/a.cs:201-437",
                                                 "Read:src/Core/ImpactPhysics.cs")),
                self._listed("paged", tools=("Read:src/a.cs", "Read:src/Big.cs:1-2000", "Read:src/Big.cs:2001-2600"),
                             must=big),
                self._listed("window", tools=("Read:src/a.cs", "Read:src/Big.cs"), must=big),
                self._listed("hole", tools=("Read:src/a.cs:1-437", "Read:src/Core/ImpactPhysics.cs:1-400",
                                             "Read:src/Core/ImpactPhysics.cs:402-900"))]
        by = {row["label"]: row["status"] for row in review_result.ingest(rows)["coverage"]}
        self.assertEqual(by, {"halves": "completed", "comma": "completed", "absolute": "completed",
                              "paged": "completed", "window": "partial", "hole": "partial"})

    def test_a_shell_read_covers_an_entry_and_a_search_does_not(self):
        rows = [self._listed("shell", tools=("Read:src/a.cs:1-437", "Bash:cat src/Core/ImpactPhysics.cs")),
                self._listed("diff", tools=("Read:src/a.cs:1-437", "Bash:git diff -- src/Core/ImpactPhysics.cs")),
                self._listed("search", tools=("Read:src/a.cs:1-437", "Grep:src/Core/ImpactPhysics.cs"))]
        by = {row["label"]: row["status"] for row in review_result.ingest(rows)["coverage"]}
        self.assertEqual(by, {"shell": "completed", "diff": "partial", "search": "partial"})

    def test_an_empty_or_absent_must_read_file_needs_one_read_or_a_gap(self):
        empty = [{"path": "src/a.cs", "lines": 437}, {"path": "src/empty.cs", "lines": 0}]
        rows = [self._listed("opened", tools=("Read:src/a.cs:1-437", "Read:src/empty.cs"), must=empty),
                self._listed("never", must=empty)]
        by = {row["label"]: row["status"] for row in review_result.ingest(rows)["coverage"]}
        self.assertEqual(by, {"opened": "completed", "never": "partial"})

    def test_observed_reads_decide_a_must_read_entry_over_the_seats_own_tool_list(self):
        claimed = self._listed("claimed", tools=("Read:src/a.cs", "Read:src/Core/ImpactPhysics.cs"),
                               reads=[("src/a.cs", [(1, 2000)]), ("src/Core/ImpactPhysics.cs", [(1, 437)])])
        observed = self._listed("observed", tools=("Read:src/a.cs:1-10",),
                                reads=[("src/a.cs", [(1, 2000)]), ("src/Core/ImpactPhysics.cs", [(1, 2000)])])
        by = {row["label"]: row for row in review_result.ingest([claimed, observed])["coverage"]}
        self.assertEqual((by["claimed"]["status"], by["claimed"]["unread"]), ("failed", ["src/Core/ImpactPhysics.cs"]))
        self.assertEqual(by["observed"]["status"], "completed")

    def test_outside_lens_missing_and_capability_gaps_keep_the_seat_ok(self):
        rows = [self._listed(reason, gaps=[{"item": "src/Core/ImpactPhysics.cs", "reason": reason}])
                for reason in ("outside-lens", "missing", "capability")]
        by = {row["label"]: row for row in review_result.ingest(rows)["coverage"]}
        self.assertEqual(by["outside-lens"]["status"], "completed")
        self.assertEqual(by["missing"]["status"], "completed")
        self.assertEqual(by["capability"]["status"], "partial")
        self.assertEqual(by["outside-lens"]["unread"], [])
        self.assertEqual(by["outside-lens"]["gaps"], [{"item": "src/Core/ImpactPhysics.cs", "reason": "outside-lens"}])

    def test_a_gap_that_excuses_no_listed_entry_is_a_note_on_a_seat_that_read_its_list(self):
        read_both = ("Read:src/a.cs", "Read:src/Core/ImpactPhysics.cs")
        rows = [self._listed("text", gaps=["could not trace callers"], tools=read_both),
                self._listed("unlisted", gaps=[{"item": "src/other.cs", "reason": "capability"}], tools=read_both),
                self._listed("reason", gaps=[{"item": "src/a.cs", "reason": "ran out of time"}], tools=read_both),
                self._listed("extra", gaps=[{"item": "src/a.cs", "reason": "capability", "note": "x"}], tools=read_both),
                self._listed("malformed", gaps="not a list", tools=read_both)]
        by = {row["label"]: row for row in review_result.ingest(rows)["coverage"]}
        self.assertEqual({label: row["status"] for label, row in by.items()}, {label: "completed" for label in by})
        self.assertEqual(by["unlisted"]["gapNotes"], [{"item": "src/other.cs", "reason": "capability"}])
        self.assertEqual(by["unlisted"]["gaps"], [])

    def test_a_gap_that_excuses_nothing_leaves_an_unread_entry_unproven_and_fails_a_seat_with_no_list(self):
        rows = [self._listed("unread", gaps=[{"item": "src/other.cs", "reason": "outside-lens"}],
                             tools=("Read:src/a.cs",))]
        bare = reply(finding())
        bare["structured_output"]["gaps"] = ["skimmed the rest"]
        rows.append(seat("bare", bare))
        by = {row["label"]: row["status"] for row in review_result.ingest(rows)["coverage"]}
        self.assertEqual(by, {"unread": "partial", "bare": "failed"})

    def _stream_review(self, root, reads):
        """`prepare_review` over one job whose stream shows `reads`: (file_path, offset, limit) Read calls, None
        for an omitted field."""
        context = ROOT / ".claude/CLAUDE.md"
        calls = [("c0", {"file_path": str(context)})]
        for n, (path, offset, limit) in enumerate(reads, 1):
            given = {"file_path": path}
            if offset is not None:
                given["offset"] = offset
            if limit is not None:
                given["limit"] = limit
            calls.append((f"c{n}", given))
        pairs = [captured_events("Read", given, cid=cid) for cid, given in calls]
        events = [pair[0] for pair in pairs] + [pair[1] for pair in pairs]
        stream = root / "one.stream"
        stream.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        body = reply(finding(), tools=["Read:src/a.cs", "Read:src/Core/ImpactPhysics.cs"])["structured_output"]
        output = root / "one.out.json"
        output.write_text(json.dumps({"type": "result", "is_error": False, "structured_output": body}) + "\n",
                          encoding="utf-8")
        record = root / "one.record.json"
        record.write_text(json.dumps({"exitCode": 0, "schemaValid": True}), encoding="utf-8")
        jobs = [{"label": "one", "kind": "reviewer", "mandates": ["plc-instruction-quality"],
                 "contextFiles": [str(context)], "mustRead": [dict(entry) for entry in self.MUST]}]
        results = {"one": {"exit": 0, "stdout": str(output), "record": str(record), "stream": str(stream)}}
        return review_result.prepare_review(jobs, results)["coverage"][0]

    def test_prepare_review_judges_a_jobs_must_read_list_against_its_streams_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            entry = self._stream_review(Path(directory), [("src/a.cs", None, None)])
            self.assertEqual((entry["status"], entry["unread"]), ("failed", ["src/Core/ImpactPhysics.cs"]))

    def test_prepare_review_judges_observed_read_offsets_against_the_entrys_line_count(self):
        cases = (("a read through line 437 only", [("src/a.cs", None, None), ("src/Core/ImpactPhysics.cs", 1, 437)],
                  "failed"),
                 ("two reads that together cover the file", [("src/a.cs", None, None),
                                                            ("src/Core/ImpactPhysics.cs", 1, 437),
                                                            ("src/Core/ImpactPhysics.cs", 438, 463)], "completed"),
                 ("one read with no limit takes the default window", [("src/a.cs", None, None),
                                                                     ("src/Core/ImpactPhysics.cs", None, None)],
                  "completed"),
                 ("an offset read with no limit runs the default window from its offset",
                  [("src/a.cs", None, None), ("src/Core/ImpactPhysics.cs", None, 437),
                   ("src/Core/ImpactPhysics.cs", 438, None)], "completed"))
        for name, reads, status in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                self.assertEqual(self._stream_review(Path(directory), reads)["status"], status)

    def test_prepare_review_credits_a_must_read_a_shell_call_shows_whole(self):
        """A loop the parser cannot follow, whose result shows a must-read file whole, engages the seat and covers
        its entry in the fan-out's ingress, as the ledger's transcript reading judges it."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            context = ROOT / ".claude/CLAUDE.md"
            target = ROOT / ".claude/CLAUDE.core.md"
            loop = 'for i in 0 1; do cat "%s"; done' % target.as_posix()
            rows = captured_events("Read", {"file_path": str(context)}) + [
                {"message": {"content": [
                    {"type": "tool_use", "id": "s1", "name": "Bash", "input": {"command": loop}}]}},
                {"message": {"content": [
                    {"type": "tool_result", "tool_use_id": "s1",
                     "content": target.read_text(encoding="utf-8")}]}}]
            stream = root / "one.stream"
            stream.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            output = root / "one.out.json"
            output.write_text(json.dumps({"type": "result", "is_error": False,
                                          "structured_output": reply(finding())["structured_output"]}) + "\n",
                              encoding="utf-8")
            record = root / "one.record.json"
            record.write_text(json.dumps({"exitCode": 0, "schemaValid": True}), encoding="utf-8")
            jobs = [{"label": "one", "kind": "reviewer", "mandates": ["plc-instruction-quality"],
                     "contextFiles": [str(context)],
                     "mustRead": [{"path": ".claude/CLAUDE.core.md", "lines": 1}]}]
            results = {"one": {"exit": 0, "stdout": str(output), "record": str(record), "stream": str(stream)}}
            entry = review_result.prepare_review(jobs, results)["coverage"][0]
            self.assertEqual((entry["status"], entry["unread"]), ("completed", []))

    def test_review_jobs_refuse_a_malformed_must_read_list(self):
        job = {"label": "one", "kind": "reviewer", "mandates": ["plc-instruction-quality"],
               "contextFiles": [str(Path(__file__))]}
        review_result.validate_review_jobs([dict(job, mustRead=[{"path": "src/a.cs", "lines": 3}])])
        review_result.validate_review_jobs([dict(job, mustRead=[{"path": "src/new.cs", "lines": 0}])])
        for bad in ("src/a.cs", [], ["src/a.cs"], [{"path": " ", "lines": 3}], [{"path": "src/a.cs"}],
                    [{"path": "src/a.cs", "lines": -1}], [{"path": "src/a.cs", "lines": True}],
                    [{"path": "src/a.cs", "lines": "3"}], [{"path": "src/a.cs", "lines": 3, "note": "x"}], [7]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                review_result.validate_review_jobs([dict(job, mustRead=bad)])

    def test_merge_groups_only_same_file_same_claim_and_keeps_originals(self):
        self.assertTrue(hasattr(review_result, "merge_view"))
        one = finding(description="same defect", file="src/shared.py:1",
                      evidence=[{"file": "src/a.py:1", "quote": "first quote"}])
        two = finding(description="same defect", file="src/shared.py:9",
                      evidence=[{"file": "src/b.py:2", "quote": "second quote"}])
        other = finding(description="different defect", file="src/shared.py:14")
        sources = [{"id": "F1", "seat": "one", "finding": one},
                   {"id": "F2", "seat": "two", "finding": two},
                   {"id": "F3", "seat": "two", "finding": other}]
        original = json.loads(json.dumps(sources))
        grouped = review_result.merge_view(sources, {"findings": [
            {"merged_from": ["F1", "F2"]}, {"merged_from": ["F3"]}]})
        self.assertEqual(sources, original)
        self.assertEqual(grouped["issues"], [])
        self.assertEqual([item["id"] for item in grouped["view"]], ["M1", "F3"])
        self.assertEqual(grouped["view"][0]["merged_from"], ["F1", "F2"])
        self.assertEqual(len(grouped["view"][0]["evidence"]), 2)
        self.assertEqual(grouped["view"][1]["description"], "different defect")

    def test_invalid_merge_partition_returns_every_source_unmerged(self):
        self.assertTrue(hasattr(review_result, "merge_view"))
        sources = [{"id": "F1", "seat": "one", "finding": finding(file="src/x.py:1",
                                                                      description="one")},
                   {"id": "F2", "seat": "two", "finding": finding(file="src/x.py:2",
                                                                      description="two")}]
        for bad in ({"findings": [{"merged_from": ["F1", "F2"]}]},
                    {"findings": [{"merged_from": ["F1"]}]},
                    {"findings": [{"merged_from": ["F1", "F1"]}, {"merged_from": ["F2"]}]}):
            with self.subTest(bad=bad):
                result = review_result.merge_view(sources, bad)
                self.assertTrue(result["issues"])
                self.assertEqual([row["id"] for row in result["view"]], ["F1", "F2"])

    def test_a_merge_group_never_crosses_file_anchors(self):
        """Same claim on different files: only the file rule refuses it, so a merge cannot hide a defect in the second file."""
        sources = [{"id": "F1", "seat": "one", "finding": finding(description="same defect", file="src/one.py:1")},
                   {"id": "F2", "seat": "one", "finding": finding(description="same defect", file="src/two.py:3")},
                   {"id": "F3", "seat": "two", "finding": finding(description="same defect", file="src/two.py:2")},
                   {"id": "F4", "seat": "two", "finding": finding(description="same defect", file="src/one.py:4")}]
        merged = review_result.merge_view(sources, {"findings": [
            {"merged_from": ["F1", "F2"]}, {"merged_from": ["F3", "F4"]}]})
        self.assertEqual(merged["issues"], ["merge combines different files"])
        self.assertEqual([row["id"] for row in merged["view"]], ["F1", "F2", "F3", "F4"])

    def test_merged_view_keeps_the_strongest_minrigor(self):
        sources = [{"id": "F1", "seat": "one", "finding": finding(description="same defect", file="src/m.py:1",
                                                                  minRigor="thorough")},
                   {"id": "F2", "seat": "two", "finding": finding(description="same defect", file="src/m.py:2",
                                                                  minRigor="normal")}]
        merged = review_result.merge_view(sources, {"findings": [{"merged_from": ["F1", "F2"]}]})
        self.assertEqual(merged["issues"], [])
        self.assertEqual(merged["view"][0]["minRigor"], "normal")

    def test_merged_view_drops_minrigor_when_a_member_lacks_it(self):
        sources = [{"id": "F1", "seat": "one", "finding": finding(description="same defect", file="src/m.py:1",
                                                                  minRigor="light")},
                   {"id": "F2", "seat": "two", "finding": finding(description="same defect", file="src/m.py:2")}]
        merged = review_result.merge_view(sources, {"findings": [{"merged_from": ["F1", "F2"]}]})
        self.assertEqual(merged["issues"], [])
        self.assertNotIn("minRigor", merged["view"][0])

    def test_exact_groups_join_only_same_file_and_normalized_claim(self):
        self.assertTrue(hasattr(review_result, "exact_groups"))
        sources = [{"id": "F1", "seat": "one", "finding": finding(description="Same  defect",
                                                                      file="src/s.py:1")},
                   {"id": "F2", "seat": "two", "finding": finding(description="same defect",
                                                                      file="src/s.py:9")},
                   {"id": "F3", "seat": "two", "finding": finding(description="reworded defect",
                                                                      file="src/s.py:4")},
                   {"id": "F4", "seat": "two", "finding": finding(description="same defect",
                                                                      file="src/other.py:1")}]
        groups = review_result.exact_groups(sources)
        self.assertEqual(groups, {"findings": [{"merged_from": ["F1", "F2"]},
                                               {"merged_from": ["F3"]}]})
        merged = review_result.merge_view(sources, groups)
        self.assertEqual(merged["issues"], [])
        self.assertEqual(sorted(row["id"] for row in merged["view"]), ["F3", "F4", "M1"])

    def test_consolidation_without_supplied_groups_marks_exact_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs, results = [], {}
            for label, text in (("one", "same claim"), ("two", "Same claim")):
                output = root / f"{label}.out.json"
                output.write_text(json.dumps({"type": "result", "is_error": False,
                                              "structured_output": reply(finding(
                                                  description=text))["structured_output"]}) + "\n",
                                  encoding="utf-8")
                record = root / f"{label}.record.json"
                record.write_text(json.dumps({"exitCode": 0, "schemaValid": True,
                                              "engagement": "proven"}), encoding="utf-8")
                jobs.append({"label": label, "kind": "reviewer",
                             "mandates": ["plc-instruction-quality"],
                             "mustRead": [{"path": ".claude/plans/p.md", "lines": 3}],
                             "contextFiles": [str(ROOT / ".claude/CLAUDE.md")]})
                results[label] = {"exit": 0, "stdout": str(output), "record": str(record)}
            review = review_result.consolidate(jobs, results, root)
            self.assertEqual(review["status"], "complete")
            self.assertEqual(review["merge"]["mode"], "exact")
            self.assertEqual([row["id"] for row in review["view"]], ["M1"])
            self.assertEqual([row["id"] for row in review["sources"]], ["F1", "F2"])

    def test_a_merged_group_takes_its_most_restrictive_decider(self):
        for actions, expected in ((("FIX", "ASK"), "ASK"), (("FIX", "PLAN"), "PLAN"),
                                  (("PLAN", "ASK"), "ASK"), (("FIX", "FIX"), "FIX")):
            with self.subTest(actions=actions):
                sources = [{"id": f"F{i}", "seat": seat_name, "finding": finding(
                    description="same defect", file=f"src/s.py:{i}", action=action)}
                           for i, (seat_name, action) in enumerate(zip(("one", "two"), actions), 1)]
                merged = review_result.merge_view(sources, {"findings": [{"merged_from": ["F1", "F2"]}]})
                self.assertEqual(merged["issues"], [])
                self.assertEqual(merged["view"][0]["action"], expected)

    def test_a_merged_ask_keeps_every_member_question_and_its_ask_options(self):
        rows = [("one", finding(action="FIX", old="a", new="b")),
                ("two", finding(action="ASK", question="Keep the file?",
                                options=["Keep it", "Retire it; wins when unused"])),
                ("two", finding(action="PLAN", question=" ", scope=["a.py"],
                                options=["Plan only; wins when never"])),
                ("one", finding(action="ASK", question="Who owns it?",
                                options=["Retire it; wins when unused", "Move it; wins when shared"])),
                ("two", finding(action="ASK", question="Keep the file?", options=["Keep it"]))]
        sources = [{"id": f"F{i}", "seat": seat_name,
                    "finding": dict(row, description="same defect", file=f"src/s.py:{i}")}
                   for i, (seat_name, row) in enumerate(rows, 1)]
        merged = review_result.merge_view(
            sources, {"findings": [{"merged_from": ["F1", "F2", "F3", "F4", "F5"]}]})
        self.assertEqual(merged["issues"], [])
        row = merged["view"][0]
        self.assertEqual(row["action"], "ASK")
        self.assertEqual(row["question"], "Keep the file? / Who owns it?")
        self.assertEqual(row["options"], ["Keep it", "Retire it; wins when unused",
                                          "Move it; wins when shared"])

    def test_a_merged_open_plan_outranks_a_resolved_plan_and_carries_its_decision(self):
        open_plan = finding(action="PLAN", question="Which design?",
                            options=["Design A", "Design B; wins when shared"], scope=["open.py"])
        resolved = finding(action="PLAN", question=None, options=["Resolved plan"], scope=["resolved.py"])
        for rows, expected in (
                ([("one", finding(action="FIX", old="a", new="b")), ("one", resolved), ("two", open_plan)],
                 ("PLAN", "Which design?", ["Design A", "Design B; wins when shared"], ["open.py"])),
                ([("one", finding(action="FIX", old="a", new="b")), ("two", resolved)],
                 ("PLAN", None, ["Resolved plan"], ["resolved.py"]))):
            with self.subTest(actions=[row["action"] for _, row in rows]):
                sources = [{"id": f"F{i}", "seat": seat_name,
                            "finding": dict(row, description="same defect", file=f"src/s.py:{i}")}
                           for i, (seat_name, row) in enumerate(rows, 1)]
                merged = review_result.merge_view(
                    sources, {"findings": [{"merged_from": [source["id"] for source in sources]}]})
                self.assertEqual(merged["issues"], [])
                row = merged["view"][0]
                self.assertEqual((row["action"], row.get("question"), row.get("options"), row.get("scope")),
                                 expected)

    def test_tier_shape_names_each_violated_predicate_with_its_ids(self):
        rows = [finding(action="ASK", question=None, options=["A"]),
                finding(action="ASK", question="Owner intent?", options=["A (Recommended)"]),
                finding(action="PLAN", options=["A", "B"], scope=["a.py"]),
                finding(action="PLAN", options=["A"], scope=None),
                finding(action="FIX", old=None, new=None)]
        sources = [{"id": f"F{i}", "seat": "one", "finding": row} for i, row in enumerate(rows, 1)]
        self.assertEqual(review_result.tier_shape(sources), {
            "ask-null-question": ["F1"], "ask-recommended": ["F2"],
            "alternative-without-wins-when": ["F3"], "plan-no-scope": ["F4"], "fix-null-edit": ["F5"]})

    def test_tier_shape_is_silent_on_compliant_findings(self):
        rows = [finding(action="FIX", old="before", new="after"),
                finding(action="ASK", question="Is this still the owner's file?",
                        options=["Keep it", "Retire it; wins when the owner stopped authoring it"]),
                finding(action="PLAN", question=None, options=["Do A", "Alternative: B; wins when C"],
                        scope=["a.py"])]
        sources = [{"id": f"F{i}", "seat": "one", "finding": row} for i, row in enumerate(rows, 1)]
        self.assertEqual(review_result.tier_shape(sources), {})

    def test_consolidation_reports_tier_shape_as_an_advisory_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "one.out.json"
            output.write_text(json.dumps({"type": "result", "is_error": False, "structured_output": reply(
                finding(old=None, new=None, evidence=[]))["structured_output"]}) + "\n", encoding="utf-8")
            record = root / "one.record.json"
            record.write_text(json.dumps({"exitCode": 0, "schemaValid": True, "engagement": "proven"}),
                              encoding="utf-8")
            jobs = [{"label": "one", "kind": "reviewer", "mandates": ["plc-instruction-quality"],
                     "mustRead": [{"path": ".claude/plans/p.md", "lines": 3}],
                     "contextFiles": [str(ROOT / ".claude/CLAUDE.md")]}]
            review = review_result.consolidate(jobs, {"one": {"exit": 0, "stdout": str(output),
                                                              "record": str(record)}}, root)
            self.assertEqual(review["status"], "complete")
            self.assertEqual(review["errors"], [])
            self.assertEqual(review["flags"], [{"kind": "tier-shape",
                                                "detail": "fix-null-edit: 1 finding (F1)"}])

    def test_valid_two_seats_keep_distinct_source_ids_at_one_location(self):
        rows = [seat("one", reply(finding(description="A"))),
                seat("two", reply(finding(description="B", agent="plc-doctrine-consistency",
                                          mandate="plc-doctrine-consistency")),
                     mandates=["plc-doctrine-consistency"])]
        result = review_result.ingest(rows)
        self.assertEqual(result["counts"]["received"], 2)
        self.assertEqual(result["counts"]["valid"], 2)
        self.assertEqual([r["id"] for r in result["sources"]], ["F1", "F2"])
        self.assertEqual([r["finding"]["description"] for r in result["sources"]], ["A", "B"])


class EngagementPathTests(unittest.TestCase):
    """The launcher embeds a review job's contextFiles in its prompt, so a seat never Reads them; a job with a
    must-read list proves engagement by reading those entries instead."""

    def _stream(self, root, paths):
        stream = root / "s.stream"
        rows = []
        for n, path in enumerate(paths):
            rows.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t%d" % n, "name": "Read", "input": {"file_path": path}}]}})
            rows.append({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t%d" % n, "content": "1\tx"}]}})
        stream.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return stream

    def test_a_seat_that_read_its_must_read_diff_but_not_the_embedded_index_engaged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index = root / "index.md"
            index.write_text("x", encoding="utf-8")
            job = {"contextFiles": [str(index)], "mustRead": [{"path": "a.diff", "lines": 9}]}
            self.assertTrue(review_result.engaged(job, self._stream(root, ["a.diff"])))
            self.assertFalse(review_result.engaged(job, self._stream(root, [])))

    def test_without_a_must_read_list_every_context_file_must_be_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            context = root / "c.md"
            context.write_text("x", encoding="utf-8")
            job = {"contextFiles": [str(context)]}
            self.assertFalse(review_result.engaged(job, self._stream(root, ["other.md"])))


class ContentReadsTests(unittest.TestCase):
    """A shell call the command parser cannot read (a loop, a pipe) still credits a must-read file whose whole
    content its result shows. Cut from a Workflow seat that read 24 diffs in five `for` loops (wf_23ead844)."""

    DIFFS = {"subject-0.diff": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n",
             "subject-1.diff": "--- a/y.py\n+++ b/y.py\n@@ -2 +2 @@\n-two\n+deux\n"}

    def _stream(self, root, command, output):
        stream = root / "s.stream"
        rows = [{"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "t0", "name": "Bash", "input": {"command": command}}]}},
                {"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "t0", "content": output}]}}]
        stream.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return stream

    def _numbered(self, names):
        out = []
        for name in names:
            out.append("=== " + name)
            out.extend("%6d\t%s" % (n + 1, line) for n, line in enumerate(self.DIFFS[name].splitlines()))
        return "\n".join(out) + "\n"

    def test_a_loop_whose_result_shows_each_file_whole_credits_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in self.DIFFS.items():
                (root / name).write_text(text, encoding="utf-8")
            must = [{"path": str(root / name), "lines": 5} for name in self.DIFFS]
            loop = 'cd "%s" && for i in 0 1; do echo "=== subject-$i.diff"; cat -n subject-$i.diff; done' % root
            both = review_result.called_reads(self._stream(root, loop, self._numbered(self.DIFFS)), root, must_read=must)
            self.assertEqual(sorted(path for path, _ in both), sorted(review_result.target_path("Read:" + e["path"], root) for e in must))
            self.assertTrue(all(review_result.covers(spans, 5) for _, spans in both))
            one = review_result.called_reads(self._stream(root, loop, self._numbered(["subject-0.diff"])), root, must_read=must)
            self.assertEqual([path for path, _ in one], [review_result.target_path("Read:" + must[0]["path"], root)])
            partial = self._numbered(["subject-1.diff"]).replace("+deux", "+trois")
            self.assertEqual(review_result.called_reads(self._stream(root, loop, partial), root, must_read=must), [])
            self.assertEqual(review_result.called_reads(self._stream(root, loop, self._numbered(self.DIFFS)), root), [])

    def test_one_shell_call_that_reads_several_files_names_every_one(self):
        """The command a sweep seat ran (wf_a7849ac0-4e0): one `cat` of three diffs behind a `cd`, paths scrubbed."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = ["subject-2.diff", "subject-3.diff", "subject-4.diff"]
            command = 'cd %s && cat %s' % (root.as_posix(), " ".join(names))
            stream = self._stream(root, command, "".join(self.DIFFS["subject-0.diff"] for _ in names))
            self.assertEqual(sorted(review_result.called_paths(stream, root)), names)

    def test_a_blank_file_is_credited_by_a_call_that_names_it(self):
        """A file of blank lines leaves no content to match, so the call naming it is the fact its read leaves. Cut
        from a review seat that ran `cd inputs; wc -c doctrine-commits.md ...; cat doctrine-commits.md ...`
        (wf_dd3d7ca2) over a one-newline doctrine-commits.md."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "doctrine-commits.md").write_text("\n", encoding="utf-8")
            (root / "subject-0.diff").write_text(self.DIFFS["subject-0.diff"], encoding="utf-8")
            must = [{"path": str(root / "doctrine-commits.md"), "lines": 1},
                    {"path": str(root / "subject-0.diff"), "lines": 5}]
            named = 'cd "%s"; wc -c doctrine-commits.md; cat doctrine-commits.md subject-0.diff' % root
            reads = review_result.called_reads(self._stream(root, named, "\n" + self.DIFFS["subject-0.diff"]), root,
                                               must_read=must)
            self.assertEqual(sorted(path for path, _ in reads),
                             sorted(review_result.target_path("Read:" + e["path"], root) for e in must))
            unnamed = 'cd "%s"; cat subject-0.diff' % root
            reads = review_result.called_reads(self._stream(root, unnamed, self.DIFFS["subject-0.diff"]), root,
                                               must_read=must)
            self.assertEqual([path for path, _ in reads], [review_result.target_path("Read:" + must[1]["path"], root)])

    def test_a_parsed_shell_read_keeps_its_own_spans_and_a_failed_call_credits_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "subject-0.diff").write_text(self.DIFFS["subject-0.diff"], encoding="utf-8")
            must = [{"path": str(root / "subject-0.diff"), "lines": 5}]
            stream = self._stream(root, "sed -n 1,2p %s" % (root / "subject-0.diff"), self._numbered(["subject-0.diff"]))
            self.assertEqual([spans for _, spans in review_result.called_reads(stream, root, must_read=must)], [[(1, 2)]])
            failed = json.loads(stream.read_text(encoding="utf-8").splitlines()[1])
            failed["message"]["content"][0]["is_error"] = True
            lines = stream.read_text(encoding="utf-8").splitlines()
            stream.write_text(lines[0] + "\n" + json.dumps(failed) + "\n", encoding="utf-8")
            self.assertEqual(review_result.called_reads(stream, root, must_read=must), [])


class AntigravityStreamTests(unittest.TestCase):
    """An Antigravity seat's stream (`agy_seat.py`) records each call as `step_update` rows, ACTIVE then DONE or
    ERROR, and its writer adds the harness's own `call` to a DONE tool row. Rows cut from a captured review seat
    (2026-11-30), paths moved under the temp root."""

    def _rows(self, root):
        def step(index, state, tool, params, **extra):
            info = {"name": tool, "parameters": params, **extra}
            row = {"event": "step_update", "step_update": {"conversation_id": "c0", "step_index": index,
                   "state": state, "step_type": "tool", "tool_name": tool, "tool_info": info}}
            if state == "DONE" and tool == "read_file":
                given = {"file_path": params["Path"]}
                if "StartLine" in params:
                    given.update(offset=params["StartLine"], limit=params["EndLine"] - params["StartLine"] + 1)
                row["call"] = {"name": "Read", "input": given, "output": extra.get("output", "")}
            elif state == "DONE" and tool == "run_command":
                row["call"] = {"name": "Bash", "input": {"command": params["CommandLine"]},
                               "output": extra.get("output", "")}
            return row
        whole = {"Path": (root / "context.md").as_posix()}
        ranged = {"EndLine": 600, "Path": (root / "decisions.json").as_posix(), "StartLine": 1}
        missing = {"Path": (root / "absent.md").as_posix()}
        shell = {"CommandLine": "cat %s" % (root / "notes.md").as_posix()}
        return [{"event": "init", "init": {"model": "m0"}},
                step(3, "ACTIVE", "read_file", whole), step(3, "DONE", "read_file", whole, output="5 lines, 679 bytes"),
                step(21, "ACTIVE", "read_file", ranged),
                step(21, "DONE", "read_file", ranged, output="3199 lines, 152166 bytes"),
                step(167, "ACTIVE", "read_file", missing),
                step(167, "ERROR", "read_file", missing, error={"type": "TOOL_ERROR", "message": "file does not exist"}),
                step(150, "ACTIVE", "run_command", shell), step(150, "DONE", "run_command", shell, output="x\n"),
                step(269, "DONE", "manage_task", {"Action": "status"}, output="Status: DONE")]

    def _stream(self, root, rows):
        stream = root / "s.stream"
        stream.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return stream

    def test_a_finished_read_step_is_a_read_and_an_errored_or_unfinished_one_is_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reads = dict(review_result.called_reads(self._stream(root, self._rows(root)), root))
            self.assertEqual(reads, {"context.md": [(1, review_result.READ_WINDOW)], "decisions.json": [(1, 600)],
                                     "notes.md": reads.get("notes.md")})
            self.assertTrue(reads["notes.md"])
            active_only = [r for r in self._rows(root) if r["event"] != "step_update" or r["step_update"]["state"] == "ACTIVE"]
            self.assertEqual(review_result.called_reads(self._stream(root, active_only), root), [])

    def test_the_call_on_the_row_is_read_whatever_the_client_calls_its_tool(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            row = {"event": "step_update", "step_update": {"state": "DONE", "step_type": "tool", "tool_name": "new_name"},
                   "call": {"name": "Read", "input": {"file_path": (root / "a.md").as_posix()}, "output": "1 line"}}
            self.assertEqual([path for path, _ in review_result.called_reads(self._stream(root, [row]), root)], ["a.md"])

    def test_a_seat_whose_steps_read_its_must_read_entry_engaged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = {"mustRead": [{"path": (root / "decisions.json").as_posix(), "lines": 600}]}
            self.assertTrue(review_result.engaged(job, self._stream(root, self._rows(root))))
            self.assertFalse(review_result.engaged(job, self._stream(root, self._rows(root)[:2])))


if __name__ == "__main__":
    unittest.main()
