"""Rescue turns for the free OpenCode CLI seat, `scripts/opencode_run_sidecar.sh`.

A schema failure resumes the same CLI session once with a repair message; an empty final turn resumes
it once with a continue message. Each kind has its own one-rescue budget, and the judge that picks the
kind is `tools/opencode_seat.py`'s `rescue_plan`, whose decision table runs in
`test_opencode_run_sidecar.py`; the cases here are the real ones a table cannot buy: the CLI spawn, the
resumed session, and the launch-time attachment snapshot. The stub replays event streams cut from the
2026-10-13 bench voids (`tests/opencode_rescue`, shipped beside this proof), so a scripted turn is real
output and only the resumed turns are written here. Spends nothing: the CLI is the stub from
`test_opencode_run_sidecar`, extended to read attached files at call time and to answer `--session`.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_opencode_run_sidecar as base  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "opencode_rescue"
SCHEMA = '{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}'

# The base stub answers `models`, `debug agent` and `run --help`; this tail replaces its `run`
# and `export`. A turn names the events it emits, an optional file it rewrites after reading its
# attachments (a peer commit landing mid-run), and the model that served it.
RESCUE_TAIL = r'''
if args[:1] == ["export"]:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    print(json.dumps({"info": {"id": state["session"]}, "messages": state["messages"]}))
    sys.exit(0)
if args[:1] != ["run"]:
    sys.exit(2)
script = json.loads(pathlib.Path(os.environ["TEST_RESCUE_SCRIPT"]).read_text(encoding="utf-8"))
if "--session" in args:
    session = args[args.index("--session") + 1]
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"session": None}
    if session != state["session"]:
        print("session not found: " + session, file=sys.stderr)
        sys.exit(1)
else:
    state = {"session": "ses_rescue", "messages": [], "calls": 0}
agent = args[args.index("--agent") + 1]
message = sys.stdin.buffer.read().decode("utf-8")
attached = [args[i + 1] for i, value in enumerate(args) if value == "--file"]
parts = [{"type": "text", "text": message}]
for path in attached:
    lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    shown = "\n".join("%d: %s" % (i + 1, line) for i, line in enumerate(lines))
    parts.append({"type": "text", "synthetic": True, "text": "<path>%s</path>\n<type>file</type>\n<content>\n%s\n\n"
                  "(End of file - total %d lines)\n</content>" % (path, shown, len(lines))})
if state["calls"] >= len(script["turns"]):
    print("no scripted turn for call %d" % (state["calls"] + 1), file=sys.stderr)
    sys.exit(3)
turn = script["turns"][state["calls"]]
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": args, "stdin": message, "files": attached, "config": config}) + "\n")
if "mutate" in turn:
    pathlib.Path(turn["mutate"]["path"]).write_text(turn["mutate"]["text"], encoding="utf-8")
for event in turn["events"]:
    print(json.dumps(dict(event, sessionID=state["session"])), flush=True)
state["messages"] += [
    {"info": {"role": "user", "agent": agent}, "parts": parts},
    {"info": {"role": "assistant", "providerID": "opencode", "modelID": turn.get("model", "test-free-cli"),
              "agent": agent, "cost": 0, "tokens": {"input": 11, "output": 7, "cache": {"read": 0, "write": 0}}},
     "parts": []},
]
state["calls"] += 1
state_path.write_text(json.dumps(state), encoding="utf-8")
sys.exit(0)
'''

RESCUE_STUB = base.STUB.split('if args[:1] == ["export"]:')[0] + RESCUE_TAIL


def fixture_events(name):
    return [json.loads(line) for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines()]


def text_turn(text, message_id="msg_answer"):
    return [
        {"type": "step_start", "part": {"type": "step-start", "messageID": message_id}},
        {"type": "text", "part": {"type": "text", "messageID": message_id, "text": text}},
        {"type": "step_finish", "part": {"type": "step-finish", "messageID": message_id, "reason": "stop",
                                         "tokens": {"input": 9, "output": 5, "cache": {"read": 0, "write": 0}}}},
    ]


def native(path):
    return Path(path).as_posix()


class RescueSeat(unittest.TestCase):
    # Not a subclass of base.StubSeat: inheriting it would run that file's whole suite again here.
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        catalog = json.loads((base.ROOT / ".claude/reference/external_models.json").read_text(encoding="utf-8"))
        catalog["transports"].setdefault("opencode-cli", {
            "launcher": base.LAUNCHER, "costModel": "marginal-usd",
            "capacityUnsupported": {"reason": "fixture"}, "effortValues": ["low", "medium", "high", "xhigh", "max"]})
        catalog["transports"]["opencode-cli"]["status"] = {"state": "available"}
        catalog["models"].append({
            "id": "opencode-cli/test-free-cli", "upstreamId": "test-free-cli", "alias": "test-cli", "input": ["text"],
            "transport": "opencode-cli", "label": "Test CLI", "family": "test-cli-family", "version": "test-free-cli",
            "lifecycle": "current", "order": 9998, "costRank": 0, "prior": "small", "status": {"state": "available"},
            "roles": ["fanout", "executor"], "limits": {"contextTokens": 1000, "maxOutputTokens": 100, "concurrency": None},
            "_limitsSource": "fixture",
            "price": {"cacheHitPer1M": 0.0, "cacheMissPer1M": 0.0, "outputPer1M": 0.0, "currency": "USD",
                      "asOf": "2026-09-27", "source": "fixture"},
            "effort": {"evidence": "measured", "measuredVersion": "test-free-cli"}, "effortValues": ["low", "medium", "high"],
            "authTier": "open", "gate": {}})
        self.registry = self.work / "models.json"
        self.registry.write_text(json.dumps(catalog), encoding="utf-8")
        self.log = self.work / "calls.jsonl"
        self.bin = self.work / "opencode"
        self.bin.write_bytes(RESCUE_STUB.encode("utf-8"))
        self.bin.chmod(0o755)  # the launcher execs it, and a POSIX checkout only execs a file with the execute bit
        self.env = dict(os.environ, OPENCODE_BIN=native(self.bin), HARNESS_MODEL_REGISTRY=str(self.registry),
                        TEST_CLI_LOG=str(self.log), TEST_CLI_STATE=str(self.work / "state.json"),
                        SIDECAR_LEDGER_PATH=str(self.work / "ledger.jsonl"),
                        SIDECAR_EXHAUSTED_DIR=str(self.work / "exhausted"), PYTHONIOENCODING="utf-8")
        for key in ("CLAUDE_CODE_SESSION_ID", "SC_LAUNCHER_DIR", "SC_SNAPSHOT_OF", "SIDECAR_DETACHED"):
            self.env.pop(key, None)
        self.brief = self.work / "brief.md"
        self.brief.write_text("Read first: .claude/CLAUDE.md\nReport one citation.\n", encoding="utf-8")
        self.script = self.work / "script.json"
        self.env["TEST_RESCUE_SCRIPT"] = native(self.script)
        self.schema = self.work / "ok_schema.json"
        self.schema.write_text(SCHEMA, encoding="utf-8")

    def run_sidecar(self, *args):
        # Wait for the launcher to exit. A pool run beside the publish battery hit the old 120 s budget
        # on a case that takes 19 s alone, so the budget reported a false error instead of load; the
        # process ending is the fact a case needs, and a truly wedged launcher is the runner's timeout
        # to name, not this case's.
        runtime_env = dict(self.env, HARNESS_SIDECAR_PREFLIGHT="0")
        return subprocess.run([base.BASH, base.LAUNCHER, "-m", "test-cli", "-d", native(base.ROOT), *args],
                              cwd=base.ROOT, env=runtime_env, text=True, encoding="utf-8", errors="replace",
                              input="", stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def record(self, name):
        return native(self.work / name)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def turns(self, *turns):
        self.script.write_text(json.dumps({"turns": list(turns)}), encoding="utf-8")

    def launch(self, *extra):
        record = self.record("rescue.record.json")
        result = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", record, *extra)
        lines = result.stdout.strip().splitlines()
        envelope = json.loads(lines[-1]) if lines else {}
        return result, envelope

    def test_a_clean_run_makes_one_call_and_attests_a_file_a_peer_rewrote(self):
        """The CLI spawn, one call, no rescue, and the snapshot attestation: a context file a peer edits
        after launch still attests because the seat compares the bytes it attached at launch."""
        context = self.work / "CLAUDE.core.md"
        context.write_bytes((FIXTURES / "attached_context.md").read_bytes())
        self.turns({"events": text_turn("Done: .claude/CLAUDE.md:1"),
                    "mutate": {"path": native(context), "text": "edited after launch\n"}})
        result, envelope = self.launch("-C", native(context))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(envelope["is_error"], envelope["result"])
        self.assertEqual(envelope["rescues"], [])
        self.assertEqual(len(self.calls()), 1)

    def test_a_bad_schema_answer_resumes_once_with_a_repair_and_succeeds(self):
        self.turns({"events": fixture_events("t2_extra_data_answer.jsonl")}, {"events": text_turn('{"ok": true}')})
        result, envelope = self.launch("-S", native(self.schema))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(envelope["is_error"], envelope["result"])
        self.assertEqual(envelope["structured_output"], {"ok": True})
        self.assertEqual([r["kind"] for r in envelope["rescues"]], ["schema-repair"])
        self.assertIn("Extra data", envelope["rescues"][0]["detail"])
        first, resume = self.calls()
        argv = resume["argv"]
        self.assertEqual(argv[argv.index("--session") + 1], "ses_rescue")
        self.assertNotIn("--file", argv, "the resume re-attaches nothing: the session already holds the files")
        self.assertIn("Extra data", resume["stdin"])

    def test_an_empty_last_turn_resumes_once_with_a_continue(self):
        self.turns({"events": fixture_events("t1d_empty_last_turn.jsonl")},
                   {"events": text_turn("Done: .claude/CLAUDE.md:1")})
        result, envelope = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(envelope["is_error"], envelope["result"])
        self.assertEqual(envelope["result"], "Done: .claude/CLAUDE.md:1")
        self.assertEqual([r["kind"] for r in envelope["rescues"]], ["empty-turn"])
        self.assertIn("0 output tokens", envelope["rescues"][0]["detail"])
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["argv"][calls[1]["argv"].index("--session") + 1], "ses_rescue")
        self.assertIn("Continue the task", calls[1]["stdin"])

    def test_empty_turn_and_schema_repair_have_separate_budgets(self):
        self.turns({"events": fixture_events("t1d_empty_last_turn.jsonl")},
                   {"events": fixture_events("t2_extra_data_answer.jsonl")},
                   {"events": text_turn('{"ok": true}')})
        result, envelope = self.launch("-S", native(self.schema))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(envelope["is_error"], envelope["result"])
        self.assertEqual(envelope["structured_output"], {"ok": True})
        self.assertEqual([r["kind"] for r in envelope["rescues"]], ["empty-turn", "schema-repair"])
        self.assertEqual(len(self.calls()), 3)

    def test_an_attachment_past_the_read_cap_refuses_before_any_call(self):
        context = self.work / "CLAUDE.core.md"
        context.write_text("short\n" + "x" * 2001 + "\n", encoding="utf-8")
        self.turns({"events": text_turn("Done.")})
        result, _ = self.launch("-C", native(context))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("line 2 is 2001 chars", result.stderr)
        self.assertEqual(self.calls(), [], "a file the CLI would cut must refuse before any model call")


if __name__ == "__main__":
    if os.environ.get("OPENCODE_CLI_LIVE") == "1":
        unittest.main()
    from _case_pool import run_cases, unittest_cases
    sys.exit(run_cases(unittest_cases(RescueSeat)))
