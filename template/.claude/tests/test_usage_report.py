"""Proof for tools/usage_report.py. Fixtures are real transcript records (2026-10-12), trimmed:
thinking and long text dropped, usage kept as captured. The Bash commands are cut from this
week's main-session transcripts."""

import contextlib
import copy
import datetime
import io
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_model_pricing import OPUS, SOL, planted  # noqa: E402  planted rates: OPUS 4/0.2/5(5m)/8(1h)/20, never a live price
_spec = importlib.util.spec_from_file_location("usage_report", os.path.join(HERE, "..", "tools", "usage_report.py"))
ur = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ur)
# `ur.MAIN_DIR` is the project slug of the checkout's own path, and a close proves a private checkout under
# Temp, whose slug reads as a probe. Cases run against a planted main-checkout slug; one case checks the derivation.
DERIVED_MAIN_DIR = ur.MAIN_DIR
MAIN_ROOT = "C:/Users/alice/Projects/App"
ur.MAIN_DIR = ur.project_slug(MAIN_ROOT)
BENCH_MARKERS = ("BenchArmA", "BenchArmB")

SID = "52bd4225-c7fd-4ed0-b9e2-708f32733e50"
PRICER = ur.make_pricer(planted())
CUT = datetime.datetime(2026, 10, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp()

ASSISTANT_READ = json.loads(
    '{"type": "assistant", "timestamp": "2026-10-12T13:13:38.923Z", "sessionId": "%s", "message": {"id": "msg_011CfxQJC9x8E3JvJEmkxRSb", '
    '"model": "claude-opus-5-5", "role": "assistant", "usage": {"input_tokens": 2, "cache_creation_input_tokens": 735, '
    '"cache_read_input_tokens": 95052, "output_tokens": 235}, "content": [{"type": "tool_use", "id": "toolu_012WzGmNcZRXJeND59SkWNe8", '
    '"name": "Read", "input": {"file_path": "C:\\\\Users\\\\alice\\\\Projects\\\\App\\\\.claude\\\\reference\\\\model_lad"}}]}}' % SID)
ASSISTANT_BASH = json.loads(
    '{"type": "assistant", "timestamp": "2026-10-12T13:00:09.098Z", "sessionId": "%s", "message": {"id": "msg_011CfxPGJJ7qagX7DCbh3MHb", '
    '"model": "claude-opus-5-5", "role": "assistant", "usage": {"input_tokens": 2, "cache_creation_input_tokens": 23230, '
    '"cache_read_input_tokens": 12622, "output_tokens": 566}, "content": [{"type": "tool_use", "id": "toolu_01VsJ5YVHC4ipq4EDyB8AZeT", '
    '"name": "Bash", "input": {"command": "git status --short", "description": "Inspect"}}]}}' % SID)
TOOL_RESULT = json.loads(
    '{"type": "user", "timestamp": "2026-10-12T13:00:15.254Z", "sessionId": "%s", "message": {"role": "user", "content": '
    '[{"type": "tool_result", "tool_use_id": "toolu_01VsJ5YVHC4ipq4EDyB8AZeT", "content": "{\\"baseRefName\\":\\"main\\",\\"body\\":\\""}]}}' % SID)
OWNER = json.loads(
    '{"type": "user", "timestamp": "2026-10-12T12:59:36.732Z", "sessionId": "%s", "message": {"role": "user", '
    '"content": "<local-command-caveat>The command below was run directly in "}}' % SID)
WAKE = json.loads(
    '{"type": "user", "timestamp": "2026-10-12T13:21:01.396Z", "sessionId": "%s", "message": {"role": "user", '
    '"content": "<task-notification>\\n<task-id>b99qdqruq</task-id>\\n<tool-use-i"}}' % SID)

# (command cut from a real transcript, read-only?, purpose when read-only)
REAL_COMMANDS = [
    ('cd "C:/Users/alice/Projects/App" && grep -n "def cmd_classify" .claude/tools/baseline_sync.py', True, "code or doc reading"),
    ("sed -n 1,60p .claude/commands/plan_check.md; echo ====; sed -n 1,45p .claude/commands/pin_ab.md", True, "code or doc reading"),
    ("git diff --stat -- .claude/auto-memory", True, "git history"),
    ("git -C Lib grep -n \"enum DamageKind\" -A 30 | head -40", True, "git history"),
    ("git status --short | wc -l && git submodule status && git branch --show-current", True, "git history"),
    ('grep -c "already off the roster" TestResults/godot_test.log', True, "log or transcript digging"),
    ("python3 .claude/tools/lens.py get exp-memory exp-prior-art", True, "other"),
    ("python3 - <<'EOF'\nimport json\np='.claude/orchestration_verdicts.json'\nd=json.load(open(p,encoding='utf-8'))\nprint(len(d))\nEOF", True, "other"),
    ("N=$(python3 -c \"import time;print(time.time())\") && grep -n x .claude/tools/a.py", True, "code or doc reading"),
    ('cd "C:/Users/alice/Projects/App" && cat > .claude/scratch/egr/show_claims.py <<\'EOF\'\nimport json,sys\nEOF', False, None),
    ("cd C:/Users/alice/Projects/App && python3 .claude/scripts/harness_tests.py --close > .claude/scratch/c.log", False, None),
    ("git commit -q -F .claude/scratch/egr/verify/msg_rounds.txt 2>&1 | tail -2", False, None),
    ("git -C .claude/worktrees/sr-t rebase main 2>&1 | tail -2", False, None),
    ("sed -i 's/a/b/' .claude/tests/test_workflow_tool_prof.py", False, None),
    ("python3 - <<'PY'\nfrom pathlib import Path\nPath('x.txt').write_text('a')\nPY", False, None),
    ("cp .claude/rules/csharp_patterns.md .claude/scratch/pr_playtest/", False, None),
    ("python3 .claude/tools/watch_records.py --session --wake", False, None),
    ("find . -name '*.tmp' -delete", False, None),
]


def line(rec, **over):
    r = copy.deepcopy(rec)
    r["message"]["model"] = over.pop("model", OPUS)
    for k, v in over.items():
        if k == "mid":
            r["message"]["id"] = v
        elif k == "model":
            r["message"]["model"] = v
        elif k == "ts":
            r["timestamp"] = v
        elif k == "cmd":
            r["message"]["content"][0]["input"] = {"command": v}
        elif k == "read":
            r["message"]["content"][0]["input"] = {"file_path": v}
    return json.dumps(r)


class Root:
    """A scratch ~/.claude/projects tree."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = self.tmp.name

    def write(self, project, name, lines, sub=False):
        d = os.path.join(self.path, project, *([name.split(".")[0], "subagents"] if sub else []))
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "agent-1.jsonl" if sub else name)
        with open(f, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        os.utime(f, (CUT + 86400, CUT + 86400))
        return f


class ClassifierTests(unittest.TestCase):
    def test_real_commands(self):
        for cmd, read, purpose in REAL_COMMANDS:
            with self.subTest(cmd=cmd[:60]):
                got = ur.bash_class(cmd)
                self.assertEqual(got[0], read, got)
                if read:
                    self.assertEqual(got[1], purpose)

    def test_a_versioned_python_is_classified_as_python_is(self):
        for program in ("python3.12", "/usr/bin/python3.12", "py"):
            with self.subTest(program=program):
                for cmd in ("%s -c 'print(1)'", "%s .claude/tools/x.py --write"):
                    self.assertEqual(ur.bash_class(cmd % program), ur.bash_class(cmd % "python3"), cmd)

    def test_a_git_call_is_read_where_the_owner_says_its_form_writes_nothing(self):
        """`_git_options.form` owns what a git call writes; the report reads it, never a list of its own."""
        for cmd, read in (("git branch fx/new", False), ("git branch -u origin/x", False),
                          ("git branch --set-upstream-to=origin/x", False), ("git branch -a", True),
                          ("git branch --show-current", True), ("git worktree list", True),
                          ("git worktree add ../x", False), ("git stash list", True), ("git stash", False),
                          ("git cherry -v", True), ("git sparse-checkout list", True), ("git -C x log -3", True),
                          ("git commit -m x", False), ("git $X", False)):
            with self.subTest(cmd=cmd):
                self.assertEqual(ur.bash_class(cmd)[0], read)

    def test_background_run_is_not_read(self):
        self.assertFalse(ur.bash_class("git status --short", background=True)[0])

    def test_tool_calls(self):
        self.assertEqual(ur.call_class("Read", {"file_path": "C:/x/a.cs"}), (True, "code or doc reading"))
        self.assertEqual(ur.call_class("Read", {"file_path": "C:/x/session.jsonl"}), (True, "log or transcript digging"))
        self.assertEqual(ur.call_class("ListAgents", {}), (True, "status trail"))
        self.assertEqual(ur.call_class("Edit", {"file_path": "a"})[0], False)
        self.assertEqual(ur.call_class("Workflow", {})[0], False)


class PricingTests(unittest.TestCase):
    def test_cost_of_captured_usage(self):
        parts, extra = PRICER(OPUS, ASSISTANT_BASH["message"]["usage"])
        self.assertAlmostEqual(sum(parts.values()), (2 * 4 + 12622 * 0.2 + 23230 * 5 + 566 * 20) / 1e6)
        self.assertEqual(extra, 0.0)
        self.assertAlmostEqual(parts["cache_read"], 12622 * 0.2 / 1e6)

    def test_one_hour_cache_writes_bill_at_the_one_hour_rate(self):
        usage = dict(ASSISTANT_READ["message"]["usage"], cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 735})
        parts, extra = PRICER(OPUS, usage)
        self.assertAlmostEqual(parts["cache_write"], 735 * 8 / 1e6)
        self.assertAlmostEqual(extra, 735 * (8 - 5) / 1e6)

    def test_models_off_the_anthropic_transport_are_unpriced(self):
        usage = ASSISTANT_READ["message"]["usage"]
        self.assertIsNone(PRICER(SOL, usage))
        self.assertIsNone(PRICER("not-a-model", usage))


class WindowTests(unittest.TestCase):
    def test_last_reset(self):
        d = datetime.datetime
        self.assertEqual(ur.last_reset(d(2026, 10, 12, 11, 34)), d(2026, 10, 11, 13, 0))
        self.assertEqual(ur.last_reset(d(2026, 10, 11, 12, 59)), d(2026, 10, 4, 13, 0))
        self.assertEqual(ur.last_reset(d(2026, 10, 11, 13, 0)), d(2026, 10, 11, 13, 0))
        self.assertEqual(ur.last_reset(d(2026, 10, 17, 23, 0)), d(2026, 10, 11, 13, 0))


    def test_last_reset_takes_the_owners_weekday_and_hour(self):
        d = datetime.datetime
        self.assertEqual(ur.last_reset(d(2026, 10, 12, 11, 34), window=(2, 9)), d(2026, 10, 7, 9, 0))
        self.assertEqual(ur.last_reset(d(2026, 10, 7, 8, 0), window=(2, 9)), d(2026, 9, 30, 9, 0))

    def test_reset_comes_from_adaptation_json_else_sunday_13(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            claude = os.path.join(td, ".claude")
            self.assertEqual(ur.reset_window(claude), (6, 13))
            path = os.path.join(claude, "skills", "project_subsystems", "adaptation.json")
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"usage_reset": {"weekday": "Wednesday", "hour": 9}}, fh)
            self.assertEqual(ur.reset_window(claude), (2, 9))
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"usage_reset": {"weekday": "someday", "hour": 99}}, fh)
            self.assertEqual(ur.reset_window(claude), (6, 13))


class SourceTests(unittest.TestCase):
    def test_main_dir_is_the_checkouts_project_slug(self):
        self.assertEqual(ur.project_slug(r"C:\Users\alice\Projects\App"),
                         "C--Users-alice-Projects-App")
        self.assertEqual(ur.project_slug("/home/a.b/My Game"), "-home-a-b-My-Game")
        self.assertEqual(DERIVED_MAIN_DIR, ur.project_slug(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(ur.__file__))))))

    def test_source_of_real_dirs(self):
        main = ur.MAIN_DIR
        cases = [(main, False, "main"), (main, True, "subagent of main"),
                 ("C--Users-alice-AppData-Local-Temp-tmp-gwtXSGHqHu", True, "subagent of sidecar"),
                 (main + "--claude-worktrees-sync-pr120", False, "sidecar"),
                 ("C--Users-alice-AppData-Local-Temp-tmp-gwtXSGHqHu", False, "sidecar"),
                 ("C--Users-alice-AppData-Local-Temp-tmp0-h9ykch", False, "probe"),
                 ("C--Users-alice-AppData-Local-Temp-harness-proof--bvl9-ol-tmp5gdrskue", False, "probe"),
                 ("C--Users-alice-Work-BenchArmA-t1-flash-r1", False, "bench"),
                 ("C--Users-alice-Work-BenchArmB-t1", False, "bench"),
                 ("C--Users-alice-Work-Projects-color-blind-mode", False, "other"),
                 ("C--Users-alice-Work-Projects-OtherApp", False, "other")]
        for project, sub, want in cases:
            self.assertEqual(ur.source_of(project, sub, bench_markers=BENCH_MARKERS), want, project)

    def test_ledger_sidecar_flag_beats_the_folder_but_not_bench(self):
        self.assertEqual(ur.source_of(ur.MAIN_DIR, False, True), "sidecar")
        self.assertEqual(ur.source_of(ur.MAIN_DIR, True, True), "subagent of sidecar")
        self.assertEqual(ur.source_of("C--Users-alice-Work-BenchArmA-t1", False, True,
                                      bench_markers=BENCH_MARKERS), "bench")

    def test_bench_markers_come_from_each_ready_plugins_registration_else_none(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import _plugin_plant as plug
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(ur.source_of("C--Users-alice-Work-BenchArmA-t1", False, bench_markers=()), "other")
            ready = plug.plant(td + "/ready", usage_markers=["BenchArmA"])
            self.assertEqual(ur._bench_markers(str(ready)), ("BenchArmA",))
            self.assertEqual(ur.source_of("C--Users-alice-Work-BenchArmA-t1", False, bench_markers=ur._bench_markers(str(ready))),
                             "bench")
            self.assertEqual(ur._bench_markers(str(plug.plant_absent(td + "/absent"))), ())
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                broken = ur._bench_markers(str(plug.plant_unreadable(td + "/broken")))
            self.assertEqual(broken, ())
            self.assertIn("bench", err.getvalue())


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.root = Root()
        self.addCleanup(self.root.tmp.cleanup)
        self.main = ur.MAIN_DIR

    def run_scan(self):
        calls, streams, bad = ur.scan([self.root.path], CUT, PRICER)
        return calls, streams, bad

    def test_dedupe_streamed_rows_and_window_cut(self):
        dup = line(ASSISTANT_READ, read="C:/x/b.cs")
        old = line(ASSISTANT_READ, mid="msg_old", ts="2026-10-11T12:00:00.000Z")
        self.root.write(self.main, SID + ".jsonl", [line(ASSISTANT_READ), dup, old])
        calls, streams, bad = self.run_scan()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0]["uses"]), 2)
        self.assertEqual(calls[0]["source"], "main")
        want = (2 * 4 + 95052 * 0.2 + 735 * 5 + 235 * 20) / 1e6
        self.assertAlmostEqual(calls[0]["usd"], want)
        self.assertEqual(calls[0]["model"], OPUS)

    def test_malformed_line_is_counted_and_scan_continues(self):
        broken = line(ASSISTANT_READ, mid="msg_b")[:60]
        f = self.root.write(self.main, SID + ".jsonl", [line(ASSISTANT_READ), broken, '"usage" bare', line(ASSISTANT_BASH)])
        calls, streams, bad = self.run_scan()
        self.assertEqual(len(calls), 2)
        self.assertEqual(bad["bad_lines"], 2)
        self.assertEqual(bad["bad_files"][f], 2)

    def test_unreadable_file_is_reported(self):
        self.root.write(self.main, SID + ".jsonl", [line(ASSISTANT_READ)])
        self.root.write(self.main, "locked.jsonl", [line(ASSISTANT_READ, mid="msg_locked")])
        real_open = open

        def deny(path, *a, **k):
            if str(path).endswith("locked.jsonl"):
                raise PermissionError(path)
            return real_open(path, *a, **k)
        with mock.patch("builtins.open", deny):
            calls, streams, bad = self.run_scan()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(bad["unreadable"]), 1)

    def test_sources_and_unpriced(self):
        ds = json.loads(line(ASSISTANT_READ, mid="msg_ds", model=SOL))
        self.root.write(self.main, SID + ".jsonl", [line(ASSISTANT_READ)])
        self.root.write(self.main, SID + ".jsonl", [line(ASSISTANT_BASH, mid="msg_sub")], sub=True)
        self.root.write("C--Users-alice-AppData-Local-Temp-tmp-gwtXSGHqHu", "s1.jsonl", [json.dumps(ds)])
        calls, streams, bad = self.run_scan()
        by = {c["source"]: c for c in calls}
        self.assertEqual(set(by), {"main", "subagent of main", "sidecar"})
        self.assertFalse(by["sidecar"]["priced"])
        self.assertEqual(by["sidecar"]["usd"], 0.0)

    def test_chains_break_on_owner_wake_and_write(self):
        reads = [line(ASSISTANT_READ, mid="m%d" % i, read="C:/x/f%d.cs" % i) for i in range(3)]
        rows = (reads + [json.dumps(OWNER)]
                + [line(ASSISTANT_READ, mid="n%d" % i) for i in range(2)] + [json.dumps(WAKE)]
                + [line(ASSISTANT_BASH, mid="g%d" % i, cmd="git log --oneline -3") for i in range(4)]
                + [line(ASSISTANT_BASH, mid="w", cmd="git commit -F .claude/scratch/m.txt")]
                + [line(ASSISTANT_BASH, mid="s%d" % i, cmd="sleep 30; python3 .claude/scripts/benchmark_campaign/bench.py status") for i in range(3)])
        self.root.write(self.main, SID + ".jsonl", rows)
        calls, streams, bad = self.run_scan()
        chains = ur.chains_of(streams)
        got = sorted((c["calls"], c["purpose"]) for c in chains)
        self.assertEqual(got, [(3, "code or doc reading"), (3, "status trail"), (4, "git history")])

    def test_tool_results_do_not_break_chains(self):
        rows = []
        for i in range(3):
            rows += [line(ASSISTANT_READ, mid="m%d" % i), json.dumps(TOOL_RESULT)]
        self.root.write(self.main, SID + ".jsonl", rows)
        calls, streams, bad = self.run_scan()
        self.assertEqual([c["calls"] for c in ur.chains_of(streams)], [3])

    def test_triggers(self):
        rows = [json.dumps(OWNER), line(ASSISTANT_READ, mid="a"), json.dumps(WAKE), line(ASSISTANT_READ, mid="b"),
                line(ASSISTANT_BASH, mid="c")]
        self.root.write(self.main, SID + ".jsonl", rows)
        calls, streams, bad = self.run_scan()
        trig = ur.triggers_of(streams)
        self.assertEqual(trig["owner message"][:2], [1, 1])
        self.assertEqual(trig["background-task wake"][:2], [1, 2])


BOUNDARY = json.loads(
    '{"type": "system", "subtype": "compact_boundary", "timestamp": "2026-10-12T13:30:00.000Z", "sessionId": "%s", '
    '"content": "Conversation compacted", "level": "info", "compactMetadata": {"trigger": "manual", "preTokens": 428087, "postTokens": 13622}}' % SID)


def result_of(rec, text):
    r = copy.deepcopy(TOOL_RESULT)
    r["message"]["content"][0]["tool_use_id"] = rec["message"]["content"][0]["id"]
    r["message"]["content"][0]["content"] = text
    return json.dumps(r)


class CarriedTests(unittest.TestCase):
    def setUp(self):
        self.root = Root()
        self.addCleanup(self.root.tmp.cleanup)
        self.main = ur.MAIN_DIR

    def carried(self, rows, sub_rows=None):
        self.root.write(self.main, SID + ".jsonl", rows)
        if sub_rows:
            self.root.write(self.main, SID + ".jsonl", sub_rows, sub=True)
        calls, streams, bad = ur.scan([self.root.path], CUT, PRICER)
        return ur.carried_of(streams)

    def test_result_is_carried_across_later_requests(self):
        later = [line(ASSISTANT_READ, mid="r%d" % i) for i in range(3)]
        rows = self.carried([line(ASSISTANT_BASH, cmd="git status --short"), result_of(ASSISTANT_BASH, "x" * 400)] + later)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["class"], r["tokens"], r["requests"]), ("Bash: git history", 100, 3))
        self.assertAlmostEqual(r["usd"], 100 * 3 * 0.2 / 1e6)
        self.assertEqual(r["subject"], "git status --short")

    def test_compaction_boundary_cuts_the_count(self):
        rows = self.carried([line(ASSISTANT_BASH, cmd="git status --short"), result_of(ASSISTANT_BASH, "x" * 400),
                             line(ASSISTANT_READ, mid="a"), line(ASSISTANT_READ, mid="b"), json.dumps(BOUNDARY)]
                            + [line(ASSISTANT_READ, mid="c%d" % i) for i in range(5)])
        self.assertEqual([r["requests"] for r in rows], [2])

    def test_subagent_results_and_non_read_results_are_excluded(self):
        sub = [line(ASSISTANT_BASH, mid="msg_sub", cmd="git status --short"), result_of(ASSISTANT_BASH, "x" * 400),
               line(ASSISTANT_READ, mid="msg_sub2")]
        write = [line(ASSISTANT_BASH, mid="w", cmd="git commit -F .claude/scratch/m.txt"), result_of(ASSISTANT_BASH, "y" * 400),
                 line(ASSISTANT_READ, mid="after")]
        self.assertEqual(self.carried(write, sub_rows=sub), [])

    def test_task_notification_is_a_delegated_row(self):
        rows = self.carried([json.dumps(WAKE), line(ASSISTANT_READ, mid="a")])
        self.assertEqual([(r["class"], r["requests"]) for r in rows], [("delegated: task-notification", 1)])

    def test_report_splits_big_results_and_delegated(self):
        big = "z" * (4 * 12000)
        rep = ur.carried_report(self._streams([line(ASSISTANT_BASH, cmd="cat a.md"), result_of(ASSISTANT_BASH, big),
                                               line(ASSISTANT_READ, mid="a"), json.dumps(WAKE), line(ASSISTANT_READ, mid="b")]), 1.0, 10)
        self.assertEqual(rep["over_10k"]["results"], 1)
        self.assertEqual(rep["read"]["histogram"][3]["results"], 1)
        self.assertEqual(rep["delegated"]["results"], 1)
        self.assertEqual(rep["top"][0]["tokens"], 12000)

    def _streams(self, rows):
        self.root.write(self.main, SID + ".jsonl", rows)
        return ur.scan([self.root.path], CUT, PRICER)[1]


def use_of(rec, mid, name, **inp):
    r = copy.deepcopy(rec)
    r["message"]["id"] = mid
    r["message"]["model"] = OPUS
    r["message"]["content"][0].update(id="toolu_" + mid, name=name, input=inp)
    return json.dumps(r)


def result_for(mid, text):
    r = copy.deepcopy(TOOL_RESULT)
    r["message"]["content"][0].update(tool_use_id="toolu_" + mid, content=text)
    return json.dumps(r)


def owner_says(text):
    r = copy.deepcopy(OWNER)
    r["message"]["content"] = text
    return json.dumps(r)


GREP_OUT = "5:[Omitted long matching line]\n228:      {\"id\": \"deepseek-v4-flash\"}\n.claude/reference/external_models.json:228:"
REF = "C:\\Users\\alice\\Projects\\App\\.claude\\reference\\external_models.json"


class BatchableTests(unittest.TestCase):
    def setUp(self):
        self.root = Root()
        self.addCleanup(self.root.tmp.cleanup)
        self.main = ur.MAIN_DIR

    def chains(self, rows):
        self.root.write(self.main, SID + ".jsonl", rows)
        return ur.chains_of(ur.scan([self.root.path], CUT, PRICER)[1])

    def flags(self, rows):
        out = self.chains(rows)
        self.assertEqual(len(out), 1)
        return [r["indep"] for r in out[0]["reqs"]]

    def test_token_rule(self):
        t = ur.text_tokens(r"C:\x\App\.claude\tools\usage_report.py:123: see git status, 12 lines, a1b2c3d4e")
        self.assertTrue({"tools/usage_report.py", "usage_report.py", "123", "a1b2c3d4e"} <= t)
        self.assertFalse({"git", "status", "lines", "12", "see"} & t)

    def test_dependent_read_of_path_the_previous_grep_printed(self):
        rows = [owner_says("find where the flash model is set"),
                use_of(ASSISTANT_READ, "g1", "Grep", pattern="deepseek.*flash", path=".claude/reference"), result_for("g1", GREP_OUT),
                use_of(ASSISTANT_READ, "r1", "Read", file_path=REF), result_for("r1", "{}"),
                use_of(ASSISTANT_READ, "r2", "Read", file_path="C:/x/other/Unrelated.cs"), result_for("r2", "class A {}")]
        self.assertEqual(self.flags(rows), [None, False, True])

    def test_independent_reads_of_files_the_owner_named(self):
        rows = [owner_says("compare .claude/tools/usage_report.py with .claude/tools/model_registry.py and .claude/tests/test_usage_report.py"),
                use_of(ASSISTANT_READ, "a", "Read", file_path="C:/p/.claude/tools/usage_report.py"), result_for("a", "import model_registry"),
                use_of(ASSISTANT_READ, "b", "Read", file_path="C:/p/.claude/tools/model_registry.py"), result_for("b", "def list_price"),
                use_of(ASSISTANT_READ, "c", "Read", file_path="C:/p/.claude/tests/test_usage_report.py"), result_for("c", "x")]
        self.assertEqual(self.flags(rows), [None, True, True])

    def test_token_known_two_requests_back_is_not_new(self):
        rows = [use_of(ASSISTANT_READ, "a", "Grep", pattern="x", path="src"), result_for("a", "src/Wizard/Brain.cs:9:"),
                use_of(ASSISTANT_READ, "b", "Read", file_path="src/Wizard/Brain.cs"), result_for("b", "ok"),
                use_of(ASSISTANT_READ, "c", "Read", file_path="src/Wizard/Brain.cs", offset=1)]
        self.assertEqual(self.flags(rows), [None, False, True])

    def test_report_counts_independent_cost_by_class(self):
        rows = [owner_says("read a_file.py b_file.py c_file.py")] + sum(
            [[use_of(ASSISTANT_READ, m, "Read", file_path="%s_file.py" % m), result_for(m, "x")] for m in "abc"], [])
        b = ur.batchable_report(self.chains(rows))
        self.assertEqual((b["all"]["chains"], b["all"]["requests"], b["all"]["eligible"], b["all"]["independent"]), (1, 3, 2, 2))
        self.assertAlmostEqual(b["all"]["independent_usd"], 2 * (2 * 4 + 735 * 5 + 95052 * 0.2 + 235 * 20) / 1e6)
        self.assertEqual(b["by_class"]["code or doc reading"]["independent"], 2)
        self.assertEqual(len(b["examples"][0]["calls"]), 3)


class GitShapeTests(unittest.TestCase):
    def test_shapes_from_real_commands(self):
        shape = lambda c: ur.call_shape("Bash", {"command": c})
        self.assertEqual(shape("git diff --stat -- .claude/auto-memory"), "git diff --stat -- .claude")
        self.assertEqual(shape("git log --oneline -20 -- .claude/tools/usage_report.py | head -5"), "git log --oneline -N -- .claude")
        self.assertEqual(shape("git log --oneline -3 -- Lib/Core"), "git log --oneline -N -- Lib")
        self.assertEqual(shape("git -C Lib grep -n \"enum DamageKind\" -A 30 | head -40"), "git -C Lib grep -n <s> -A")
        self.assertEqual(shape("git show 56b4cfa7 --stat"), "git show --stat")
        self.assertEqual(shape("git status --short | wc -l && git submodule status"), "git status --short | git submodule status")
        self.assertEqual(ur.call_shape("Read", {"file_path": "C:/Users/alice/Projects/{{PROJECT_NAME}}/.claude/x.md"}),
                         "Read .claude")

    def test_recurring_windows_count_once_per_chain_across_sessions(self):
        def chain(sid, n, hashes):
            reqs = [{"t": 1e9 + i, "sid": sid, "usd": 1.0, "ctx_usd": 0.9, "indep": None,
                     "uses": [("Bash", {"command": c})]} for i, c in enumerate(
                         ["git status --short", "git log --oneline -%d" % n, "git show %s --stat" % hashes, "git diff --stat"])]
            return {"calls": 4, "tool_calls": 4, "usd": 4.0, "reqs": reqs, "purpose": "git history"}
        rep = ur.recurring_git_report([chain("s1", 5, "abc1234"), chain("s2", 9, "def5678"),
                                       {"calls": 3, "tool_calls": 3, "usd": 3.0, "purpose": "code or doc reading", "reqs": []}], 3)
        self.assertEqual((rep["git_chains"], rep["distinct_windows"], rep["recurring_windows"]), (2, 2, 2))
        top = rep["top"][0]
        self.assertEqual((top["chains"], top["sessions"]), (2, 2))
        self.assertAlmostEqual(top["usd"], 6.0)
        self.assertEqual(top["example"]["calls"][0], "Bash git status --short")


class CliTests(unittest.TestCase):
    def test_json_and_text_outputs(self):
        root = Root()
        self.addCleanup(root.tmp.cleanup)
        root.write(ur.MAIN_DIR, SID + ".jsonl",
                   [line(ASSISTANT_READ, mid="a"), line(ASSISTANT_READ, mid="b"), line(ASSISTANT_READ, mid="c"), "{not json"])
        since = "2026-10-12T00:00:00"
        import contextlib
        import io
        for extra in ([], ["--json"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), mock.patch.object(ur, "make_pricer", lambda: PRICER):
                ur.main(["--root", root.path, "--since", since] + extra)
            out = buf.getvalue()
            if extra:
                rep = json.loads(out)
                self.assertEqual(rep["unreadable"]["bad_lines"], 1)
                self.assertEqual(rep["chains"]["total"]["chains"], 1)
            else:
                self.assertIn("lines unparseable: 1 in 1 files", out)


class TurnsTests(unittest.TestCase):
    """`turns` over tests/fixtures/usage_turns: one turn cut from a captured live transcript (2026-09-24
    12:00-12:15 UTC), trimmed by keeping only its user and assistant records, dropping thinking blocks and cutting
    long strings to 200 characters, then scrubbed: its session id, home path and project folder are authored
    stand-ins. Its usage fields are as captured."""
    FIXTURE = os.path.join(HERE, "fixtures", "usage_turns")
    SESSION = "00000000-0000-4000-8000-0000000000a1"

    def test_a_parallel_message_counts_once_per_request(self):
        import contextlib
        import io
        buf = io.StringIO()
        project = os.listdir(self.FIXTURE)[0]  # the captured transcript's project folder
        with contextlib.redirect_stdout(buf), mock.patch.object(ur, "make_pricer", lambda: PRICER), \
                mock.patch.object(ur, "MAIN_DIR", project):
            ur.main(["turns", "--root", self.FIXTURE, "--session", self.SESSION, "--since", "2026-09-24T00:00:00"])
        out = buf.getvalue()
        row = next(line for line in out.splitlines() if "background-task wake" in line)
        self.assertEqual(re.findall(r"\b\d+\b", row)[-3:], ["3", "4", "4"], out)


class RootTests(unittest.TestCase):
    def test_default_roots_are_each_login_projects_dir_that_exists(self):
        with tempfile.TemporaryDirectory() as home:
            for d in (".claude/projects", ".claude-secondary/projects", ".claude-console-primary", ".claude-x/other"):
                os.makedirs(os.path.join(home, d))
            self.assertEqual(sorted(ur.default_roots(home)),
                             sorted([os.path.join(home, ".claude", "projects"), os.path.join(home, ".claude-secondary", "projects")]))

    def test_sessions_under_two_logins_both_count_and_a_shared_call_counts_once(self):
        a, b = Root(), Root()
        self.addCleanup(a.tmp.cleanup)
        self.addCleanup(b.tmp.cleanup)
        a.write(ur.MAIN_DIR, SID + ".jsonl", [line(ASSISTANT_READ, mid="x1")])
        b.write(ur.MAIN_DIR, SID + ".jsonl", [line(ASSISTANT_BASH, mid="y1"), line(ASSISTANT_READ, mid="x1")])
        calls, streams, bad = ur.scan([a.path, b.path], CUT, PRICER)
        self.assertEqual(sorted(c["mid"] for c in calls), ["x1", "y1"])
        self.assertEqual({c["source"] for c in calls}, {"main"})


class SidecarTests(unittest.TestCase):
    def setUp(self):
        self.root = Root()
        self.addCleanup(self.root.tmp.cleanup)
        self.root.write(ur.MAIN_DIR, SID + ".jsonl", [line(ASSISTANT_READ, mid="s1")])
        self.root.write(ur.MAIN_DIR, SID + ".jsonl", [line(ASSISTANT_BASH, mid="s2")], sub=True)
        self.ledger = [{"sessionId": SID, "transport": "anthropic-secondary", "costUSD": 1.0, "timestamp": "2026-10-13T09:00:00Z"}]

    def test_session_in_main_folder_is_sidecar_when_the_ledger_names_it(self):
        calls, streams, bad = ur.scan([self.root.path], CUT, PRICER, self.ledger)
        self.assertEqual({c["mid"]: c["source"] for c in calls}, {"s1": "sidecar", "s2": "subagent of sidecar"})
        self.assertEqual(streams, [])

    def test_without_a_ledger_row_the_same_files_are_main(self):
        calls, streams, bad = ur.scan([self.root.path], CUT, PRICER, [])
        self.assertEqual({c["mid"]: c["source"] for c in calls}, {"s1": "main", "s2": "subagent of main"})


class UnloggedRunTests(unittest.TestCase):
    def test_transcript_ids_are_main_session_files_only(self):
        root = Root()
        self.addCleanup(root.tmp.cleanup)
        root.write(ur.MAIN_DIR, SID + ".jsonl", [line(ASSISTANT_READ, mid="a")])
        root.write(ur.MAIN_DIR, SID + ".jsonl", [line(ASSISTANT_BASH, mid="b")], sub=True)
        self.assertEqual(ur.transcript_session_ids([root.path]), {SID})

    def test_runs_without_a_transcript_are_summed_by_transport_inside_the_window(self):
        ledger = [
            {"sessionId": "c1", "transport": "codex", "costUSD": 0.25, "timestamp": "2026-10-13T09:00:00Z"},
            {"sessionId": "c2", "transport": "codex", "costUSD": 0.5, "timestamp": "2026-10-01T09:00:00Z"},
            {"sessionId": "s1", "transport": "anthropic-secondary", "costUSD": 9.0, "timestamp": "2026-10-13T09:00:00Z"},
            {"sessionId": "d1", "transport": "deepseek", "costUSD": 0.1, "timestamp": "2026-10-13T10:00:00Z"},
        ]
        self.assertEqual(ur.unlogged_runs(ledger, CUT, {"s1"}),
                         {"codex": {"runs": 1, "usd": 0.25}, "deepseek": {"runs": 1, "usd": 0.1}})

    def test_unpriced_calls_by_model(self):
        calls = [{"model": "x", "priced": False}, {"model": "x", "priced": False}, {"model": "y", "priced": True},
                 {"model": "z", "priced": False}]
        self.assertEqual(ur.unpriced_by_model(calls), [{"model": "x", "calls": 2}, {"model": "z", "calls": 1}])


class GitReadClassTests(unittest.TestCase):
    def test_a_git_call_it_counts_as_a_read_is_one_the_owner_says_reads(self):
        """`bash_class` counts no git form as a read that `_git_options.form` (the owner of what a call writes) reads as
        a write, and counts a plain read. The shared proof's battery (`test_git_options._FORM_BATTERY`) is the forms;
        this tool is local, so its row lives here."""
        sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
        import _git_options
        from test_git_options import _FORM_BATTERY
        self.assertTrue(ur.bash_class("git status")[0])
        for args in _FORM_BATTERY:
            self.assertFalse(ur.bash_class("git " + " ".join(args))[0] and _git_options.form(args[0], args[1:]).kinds,
                             args)


if __name__ == "__main__":
    unittest.main()
