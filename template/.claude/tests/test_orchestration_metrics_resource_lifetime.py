#!/usr/bin/env python3
"""Regression proof that orchestration metrics closes every opened input file."""
import ast
import builtins
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
import sys
sys.path.insert(0, HERE)
import _metrics_pair  # noqa: E402
MODULE_PATHS = [os.path.join(HERE, "..", "tools", name) for name in ("orchestration_metrics.py", "metrics_report.py")]
om, mr = _metrics_pair.load("resource_lifetime")


class TrackedFile:
    opened = []

    def __init__(self, real):
        self.real = real
        self.closed = False
        type(self).opened.append(self)

    def __enter__(self):
        self.real.__enter__()
        return self

    def __exit__(self, *args):
        self.real.__exit__(*args)
        self.closed = True

    def close(self):
        self.real.close()
        self.closed = True

    def __iter__(self):
        return iter(self.real)

    def __getattr__(self, name):
        return getattr(self.real, name)


class OpenTracker:
    def __init__(self):
        self.original = builtins.open

    def __enter__(self):
        def tracked(*args, **kwargs):
            return TrackedFile(self.original(*args, **kwargs))
        builtins.open = tracked
        TrackedFile.opened = []
        return self

    def __exit__(self, *args):
        builtins.open = self.original

    @property
    def all_closed(self):
        return all(handle.closed or handle.real.closed for handle in TrackedFile.opened)


def dump(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(value, fh)


def transcript_line(index, message_id=None):
    message = {"usage": {"input_tokens": 1, "output_tokens": 2}, "content": []}
    if message_id is not None:
        message["id"] = message_id
    return {"type": "assistant", "timestamp": f"2026-09-09T10:{index // 60:02d}:{index % 60:02d}Z", "message": message}


def _entered_after_its_try(call, parents):
    """True for `name = open(...)` as the last statement of a `try` whose every handler leaves the function, when the
    statement right after that `try` is `with name:`. A failed open is handled and nothing can raise between the open
    and the `with`, so the handle is always closed, and an error while reading still propagates."""
    assign = parents[call]
    if not (isinstance(assign, ast.Assign) and assign.value is call and len(assign.targets) == 1
            and isinstance(assign.targets[0], ast.Name)):
        return False
    guard = parents[assign]
    if not (isinstance(guard, ast.Try) and guard.body[-1] is assign and not guard.orelse and not guard.finalbody
            and all(isinstance(handler.body[-1], (ast.Return, ast.Raise)) for handler in guard.handlers)):
        return False
    block = parents[guard]
    for field in ("body", "orelse", "finalbody"):
        statements = getattr(block, field, None)
        if isinstance(statements, list) and guard in statements:
            following = statements[statements.index(guard) + 1:][:1]
            return bool(following) and isinstance(following[0], (ast.With, ast.AsyncWith)) and any(
                isinstance(item.context_expr, ast.Name) and item.context_expr.id == assign.targets[0].id
                for item in following[0].items)
    return False


def unmanaged_open_lines(source):
    """Line numbers of every `open()` call in `source` that no `with` enters: neither its own context expression nor
    a handle bound in a guarding `try` and entered by the next statement (`_entered_after_its_try`)."""
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    return [call.lineno for call in ast.walk(tree)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "open"
            and not isinstance(parents[call], ast.withitem) and not _entered_after_its_try(call, parents)]


class ResourceLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="om_handles_")
        self.session = os.path.join(self.root, "session")
        self.workflow = os.path.join(self.session, "workflows", "run.json")
        self.archive = os.path.join(self.root, "archive.jsonl")
        self.ledger = os.path.join(self.root, "ledger.jsonl")
        self.transcript = os.path.join(self.root, "chat.jsonl")
        dump(self.workflow, {"runId": "run", "workflowName": "dispatch",
                             "workflowProgress": [{"type": "workflow_agent", "agentId": "a", "label": "job"}]})
        dump(self.archive, {"run": "other"})
        dump(self.ledger, {"label": "job", "timestamp": "2026-09-09T10:00:00Z"})
        os.makedirs(os.path.join(self.session, "subagents", "workflows", "run"), exist_ok=True)
        with open(os.path.join(self.session, "subagents", "workflows", "run", "agent-a.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(transcript_line(0, "m")) + "\n")
        with open(self.transcript, "w", encoding="utf-8") as fh:
            for index in range(240):
                fh.write(json.dumps(transcript_line(index, f"m{index}")) + "\n")
            fh.write("{malformed\n")
        om.ARCHIVE = self.archive
        os.makedirs(os.path.join(self.root, "tasks"), exist_ok=True)
        os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(self.root, "tasks")
        os.environ["HARNESS_REVIEW_LEDGER"] = os.path.join(self.root, "review_ledger.jsonl")

    def test_success_and_malformed_paths_close_handles(self):
        with OpenTracker() as tracker:
            self.assertEqual(len(om.agent_usage(os.path.dirname(os.path.join(self.session, "subagents", "workflows", "run", "agent-a.jsonl")))), 1)
            om.collect(self.session)
            om.collect_sidecar(self.ledger)
            om._sidecar_record_row(self.ledger)  # malformed schema is still valid JSON
            om._sidecar_record_launches(self.transcript)
            om.load_run_ledger()
        self.assertTrue(tracker.all_closed)
        self.assertGreater(len(TrackedFile.opened), 0)

    def test_malformed_json_load_closes_before_error_return(self):
        bad = os.path.join(self.root, "bad.json")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("not json")
        with OpenTracker() as tracker:
            self.assertEqual(om._read_verdict_file(bad), {})
            self.assertIsNone(om._sidecar_record_row(bad))
        self.assertTrue(tracker.all_closed)

    def test_long_transcript_keeps_end_evidence_and_closes(self):
        final_record = os.path.join(self.root, "final.record.json")
        launch = transcript_line(240, "launch-at-end")
        launch["cwd"] = self.root
        launch["message"]["content"] = [{"type": "tool_use", "name": "Bash", "input": {
            "command": "bash .claude/scripts/opencode_sidecar.sh -R final.record.json"}}]
        with open(self.transcript, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(launch) + "\n")
        with OpenTracker() as tracker:
            launches = om._sidecar_record_launches(self.transcript)
        self.assertTrue(tracker.all_closed)
        self.assertEqual({om._resolve_session_path(final_record, self.root)}, set(launches))
        self.assertIsNotNone(next(iter(launches.values())))

    def test_missing_exit_code_is_unknown_not_a_failed_exit(self):
        record = os.path.join(self.root, "missing-exit.record.json")
        for value in ({"label": "job"}, {"label": "job", "exitCode": None},
                      {"label": "job", "exitCode": False}):
            with self.subTest(value=value):
                dump(record, value)
                self.assertEqual("unknown", om._sidecar_record_row(record)["state"])
        for code, state in ((0, "completed"), (1, "exit-1")):
            dump(record, {"label": "job", "exitCode": code})
            self.assertEqual(state, om._sidecar_record_row(record)["state"])

    def test_global_sidecar_missing_exit_code_is_unknown(self):
        ledger = os.path.join(self.root, "missing-exit-ledger.jsonl")
        dump(ledger, {"label": "job", "timestamp": "2026-09-09T10:00:00Z"})
        self.assertEqual("unknown", om.collect_sidecar(ledger)[0]["state"])

    def test_empty_agent_transcript_keeps_usage_unknown(self):
        run_dir = os.path.join(self.root, "empty-run")
        os.makedirs(run_dir)
        Path(os.path.join(run_dir, "agent-empty.jsonl")).write_text("", encoding="utf-8")
        usage = om.agent_usage(run_dir)["empty"]
        self.assertEqual(0, usage["turns"])
        self.assertTrue(all(usage[key] is None for key in ("inp", "out", "cw", "cr")))
        self.assertIsNone(om.agent_cost(usage))

    def test_sidecar_run_identity_prefers_launch_id(self):
        first = os.path.join(self.root, "first.record.json")
        second = os.path.join(self.root, "second.record.json")
        common = {"label": "same", "timestamp": "2026-09-09T10:00:00Z", "exitCode": 0}
        dump(first, {**common, "launchId": "launch-one"})
        dump(second, {**common, "launchId": "launch-two"})
        self.assertEqual("sidecar-launch-one", om._sidecar_record_row(first)["run"])
        self.assertEqual("sidecar-launch-two", om._sidecar_record_row(second)["run"])

    def test_archive_chunks_rows_and_rejects_an_impossible_row(self):
        old_max, old_rotations = om.ARCHIVE_MAX_BYTES, om.ARCHIVE_MAX_ROTATIONS
        om.ARCHIVE_MAX_BYTES, om.ARCHIVE_MAX_ROTATIONS = 80, 3
        try:
            rows = [{"run": f"r{i}", "value": "x" * 24} for i in range(3)]
            fresh, skipped, conflicts = om._archive_rows_atomic(rows)
            self.assertEqual((len(fresh), skipped, conflicts), (3, 0, []))
            paths = om._archive_paths()
            self.assertGreater(len(paths), 1)
            self.assertTrue(all(os.path.getsize(path) <= om.ARCHIVE_MAX_BYTES for path in paths))
            self.assertEqual({"other", "r0", "r1", "r2"},
                             {row["run"] for row in om._archive_records()})
            before = {path: Path(path).read_bytes() for path in paths}
            with self.assertRaisesRegex(ValueError, "exceeds archive byte cap"):
                om._archive_rows_atomic([{"run": "huge", "value": "z" * 200}])
            self.assertEqual(before, {path: Path(path).read_bytes() for path in paths})
        finally:
            om.ARCHIVE_MAX_BYTES, om.ARCHIVE_MAX_ROTATIONS = old_max, old_rotations

    def test_job_time_split_closes_its_stream_and_a_missing_stream_opens_nothing(self):
        with OpenTracker() as tracker:
            split = mr.job_time_split(self.transcript)  # 240 timestamped rows, then a malformed line
            missing = mr.job_time_split(os.path.join(self.root, "nope.jsonl"))
        self.assertGreater(split["span"], 0)
        self.assertIsNone(missing)
        self.assertGreater(len(TrackedFile.opened), 0)
        self.assertTrue(tracker.all_closed)

    def test_every_open_call_is_entered_by_a_with(self):
        for path in MODULE_PATHS:
            with open(path, encoding="utf-8") as source:
                violations = unmanaged_open_lines(source.read())
            self.assertEqual(violations, [], f"unmanaged open() calls in {path} at lines {violations}")

    def test_the_open_check_accepts_the_two_entered_forms_and_reports_every_leak(self):
        direct = "def f(p):\n    with open(p) as h:\n        return h.read()\n"
        guarded = ("def f(p):\n    try:\n        h = open(p)\n    except OSError:\n        return None\n"
                   "    with h:\n        return h.read()\n")
        self.assertEqual(unmanaged_open_lines(direct), [])
        self.assertEqual(unmanaged_open_lines(guarded), [])
        leaks = {
            "never entered": "def f(p):\n    h = open(p)\n    return h.read()\n",
            "an argument": "def f(p):\n    return list(open(p))\n",
            "guarded, then read without a with": guarded.replace("    with h:\n        return h.read()\n",
                                                                  "    return h.read()\n"),
            "guarded, another name entered": guarded.replace("with h:", "with g:"),
            "guarded, a statement between the open and the with": guarded.replace(
                "    with h:", "    x = 1\n    with h:"),
            "guarded, a statement after the open in the try": guarded.replace(
                "        h = open(p)\n", "        h = open(p)\n        h.seek(0)\n"),
            "guarded, a handler that falls through": guarded.replace("return None", "pass"),
            "guarded, a finally clause": guarded.replace("    with h:", "    finally:\n        pass\n    with h:"),
        }
        for name, source in leaks.items():
            with self.subTest(leak=name):
                ast.parse(source)  # a plant that does not parse proves nothing
                self.assertEqual(len(unmanaged_open_lines(source)), 1)


if __name__ == "__main__":
    unittest.main()
