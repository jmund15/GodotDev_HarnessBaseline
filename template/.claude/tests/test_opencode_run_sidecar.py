"""Contract proofs for the free OpenCode CLI seat, `scripts/opencode_run_sidecar.sh`.

The seat's own decisions from facts are proved in process by `test_opencode_seat.py`, which imports
this file's fixtures. The spawned cases here run the launcher through Git Bash against a stub CLI, one
per real boundary: the CLI spawn, the catalog lock retry, the event stream and its stall watchdog,
detach and its watcher, the timeout kill, the memory floor, the own-checkout refusal, the usage-limit
stop (`test_opencode_run_sidecar_campaign.py`) and the rescue loop (`test_opencode_run_rescue.py`).
Every spawned case spends nothing.

`OPENCODE_CLI_LIVE=1` adds the live cases (`LiveSeat`), which call the genuine CLI against a Zen free model named
by the registry alias in `OPENCODE_CLI_LIVE_MODEL`.
"""
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ".claude/scripts/opencode_run_sidecar.sh"
sys.path.insert(0, str(ROOT / ".claude/tools"))
sys.path.insert(0, str(ROOT / ".claude/hooks"))
import guard_text  # noqa: E402
import sidecar_launch  # noqa: E402
import tool_profiles  # noqa: E402
import _bounded_run  # noqa: E402
import _mcp_plant  # noqa: E402
import _transport_fixture  # noqa: E402

# The launcher validates its tool profile against the MCP servers the caller's config registers; a runner has none.
# The sibling proofs import this module, so each of them reads the planted four.
MCP_REPO, MCP_LOGIN = _mcp_plant.plant()

BASH = sidecar_launch.git_bash()
APPROVED = {"read", "glob", "grep"}
SEARCH_TOOL = "mcp__plugin_semantic-search_semantic-search__search"
GRID_DENY = ("Task,Agent,Workflow,mcp__ai-worker__read_files,mcp__obsidian,mcp__godot,WebSearch,WebFetch,"
             "SendMessage,ListAgents,RemoteTrigger,CronCreate")
WRITE_TOOLS = f"Read,Glob,Grep,Edit,Write,Bash,TodoWrite,{SEARCH_TOOL}"
DENY_ALL = {"*": "deny", "**": "deny"}

STUB = r'''#!/usr/bin/env python3
import json, os, pathlib, re, sys, time
args = sys.argv[1:]
state_path = pathlib.Path(os.environ["TEST_CLI_STATE"])
log = pathlib.Path(os.environ["TEST_CLI_LOG"])

def rules_from(config):
    agents = config.get("agent") or {}
    permission = (next(iter(agents.values()), None) or {}).get("permission") or {}
    rules = [{"permission": "*", "action": "allow", "pattern": "*"}]
    for name, value in permission.items():
        if isinstance(value, str):
            rules.append({"permission": name, "action": value, "pattern": "*"})
        else:
            rules += [{"permission": name, "action": act, "pattern": pat} for pat, act in value.items()]
    return rules

def offered(rules):
    tools = {}
    for tool in ("bash", "read", "glob", "grep", "task", "webfetch", "websearch", "todowrite", "skill", "apply_patch"):
        perm = "edit" if tool == "apply_patch" else tool
        hit = [r for r in rules if r["permission"] in ("*", perm)]
        tools[tool] = not (hit and hit[-1]["pattern"] == "*" and hit[-1]["action"] == "deny")
    return tools

config = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT") or "{}")
if args[:3] == ["models", "opencode", "--verbose"]:
    if os.environ.get("TEST_CLI_LOCK_CATALOG"):
        count_path = pathlib.Path(os.environ["TEST_CLI_STATE"] + ".catalog-count")
        count = int(count_path.read_text()) if count_path.exists() else 0
        count_path.write_text(str(count + 1))
        with open(str(count_path) + ".times", "a") as fh:
            fh.write(repr(time.time()) + chr(10))
        if not os.environ.get("TEST_CLI_LOCK_THEN_SUCCEED") or count == 0:
            print("Error: Unexpected error\\n\\ndatabase is locked", file=sys.stderr)
            sys.exit(1)
    cost = 0.5 if os.environ.get("TEST_CLI_PRICED") else 0
    print("opencode/test-free-cli")
    print(json.dumps({"id": "test-free-cli", "cost": {"input": cost, "output": cost, "cache": {"read": 0, "write": 0}},
                      "limit": {"context": 1000, "output": 100},
                      "variants": {"low": {}, "medium": {}, "high": {}}}, indent=2))
    sys.exit(0)
if args[:2] == ["debug", "agent"]:
    if not config:
        print("Agent %s not found" % args[2])
        sys.exit(1)
    rules = rules_from(config)
    tools = offered(rules)
    if os.environ.get("TEST_CLI_DROP_TOOL"):
        tools["bash"] = False
    print(json.dumps({"name": args[2], "mode": "primary", "permission": rules, "tools": tools}))
    sys.exit(0)
if args[:2] == ["run", "--help"]:
    print("  -f, --file   file(s) to attach to message")
    if not os.environ.get("TEST_CLI_NO_VARIANT"):
        print("      --variant   model variant (provider-specific reasoning effort)")
    sys.exit(0)
if args[:1] == ["export"]:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    message = state["message"] + ("mangled" if os.environ.get("TEST_CLI_MANGLE_MESSAGE") else "")
    parts = [{"type": "text", "text": message}]
    for path in state["files"]:
        lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
        if os.environ.get("TEST_CLI_TRUNCATE"):
            lines = lines[:1]
        shown = "\n".join("%d: %s" % (i + 1, line) for i, line in enumerate(lines))
        body = "<path>%s</path>\n<type>file</type>\n<content>\n%s\n\n(End of file - total %d lines)\n</content>" % (
            path.replace("/", "\\"), shown, len(lines))
        if os.environ.get("TEST_CLI_REMINDER"):
            body += "\n\n<system-reminder>\nnearest instruction file\n</system-reminder>"
        parts += [{"type": "text", "synthetic": True, "text": body}, {"type": "file", "url": "file:///" + path}]
    model = "other-model" if os.environ.get("TEST_CLI_WRONG_MODEL") else "test-free-cli"
    agent = "build" if os.environ.get("TEST_CLI_WRONG_AGENT") else state["agent"]
    turns = [{"info": {"role": "user", "agent": agent}, "parts": parts},
             {"info": {"role": "assistant", "providerID": "opencode", "modelID": model, "agent": agent, "cost": 0,
                       "tokens": {"input": 11, "output": 7, "cache": {"read": 3, "write": 0}}}, "parts": []}]
    if os.environ.get("TEST_CLI_COMPACTION"):
        # The CLI summarizes a long session itself, on the same model, under its own `compaction` agent.
        turns.insert(1, {"info": {"role": "assistant", "providerID": "opencode", "modelID": model,
                                  "agent": os.environ["TEST_CLI_COMPACTION"], "cost": 0,
                                  "tokens": {"input": 5, "output": 2, "cache": {"read": 0, "write": 0}}}, "parts": []})
    print(json.dumps({"info": {"id": "ses_test"}, "messages": turns}))
    sys.exit(0)
if args[:1] != ["run"]:
    sys.exit(2)
files = [args[i + 1] for i, v in enumerate(args) if v == "--file"]
message = sys.stdin.buffer.read().decode("utf-8")
agent_name = args[args.index("--agent") + 1]
# A `--session` resume continues the session: its export still opens with the first turn's message and files.
if "--session" not in args or not state_path.exists():
    state_path.write_text(json.dumps({"files": files, "message": message, "agent": agent_name}), encoding="utf-8")
def priority():
    if os.name != "nt":
        return None
    import ctypes
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetPriorityClass.argtypes = [ctypes.c_void_p]
    return k.GetPriorityClass(k.GetCurrentProcess())
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": args, "stdin": message, "cwd": os.getcwd(), "priority": priority(),
                         "claudeCode": os.environ.get("OPENCODE_DISABLE_CLAUDE_CODE"),
                         "files": [pathlib.Path(p).read_text(encoding="utf-8") for p in files],
                         "config": config}) + "\n")
print(json.dumps({"type": "step_start", "sessionID": "ses_test", "part": {"type": "step-start"}}), flush=True)
if os.getenv("TEST_CLI_LOG_FIXTURE") and "--print-logs" in args:
    # The real CLI writes these lines to stderr only under --print-logs; the fixtures are cut from live runs.
    sys.stderr.write(pathlib.Path(os.environ["TEST_CLI_LOG_FIXTURE"]).read_text(encoding="utf-8"))
    sys.stderr.flush()
if os.getenv("TEST_CLI_SLEEP"):
    time.sleep(float(os.environ["TEST_CLI_SLEEP"]))
if os.getenv("TEST_CLI_HOLD"):
    hold_deadline = time.time() + 120
    while not os.path.exists(os.environ["TEST_CLI_HOLD"]) and time.time() < hold_deadline:
        time.sleep(0.05)
if os.getenv("TEST_CLI_FAIL"):
    print("CLI error", file=sys.stderr)
    sys.exit(17)
if os.getenv("TEST_CLI_API_ERROR"):
    # Cut from a live opencode 429 (free-sweep-cli-ling-31 T3, 2026-10-14), trimmed.
    print(json.dumps({"type": "text", "sessionID": "ses_test", "part": {"type": "text", "messageID": "msg_1",
                                                                          "text": "Now I'll ground the design."}}))
    print(json.dumps({"type": "error", "sessionID": "ses_test", "error": {"name": "APIError", "data": {
        "message": "Upstream request failed: Endpoint is unavailable.", "statusCode": 429, "isRetryable": True}}}))
    sys.exit(1)
answer = os.environ.get("TEST_CLI_ANSWER") or "Done: .claude/CLAUDE.md:1"
event = lambda part: print(json.dumps({"type": part["type"], "sessionID": "ses_test", "part": part}))
event({"type": "tool", "tool": "read", "state": {"input": {"filePath": "C:\\repo\\.claude\\CLAUDE.md"}}})
if os.environ.get("TEST_CLI_EXTRA_READ"):
    event({"type": "tool", "tool": "read", "state": {"input": {"filePath": "C:\\repo\\.claude\\CLAUDE.core.md"}}})
if os.environ.get("TEST_CLI_OUTSIDE"):
    outside = os.environ["TEST_CLI_OUTSIDE"]
    event({"type": "tool", "tool": "write", "state": {"status": "error", "input": {"filePath": outside + "/stolen.txt"},
                                                       "error": "denied by rule"}})
    event({"type": "tool", "tool": "bash", "state": {"status": "error", "input": {"command": "cat ../t4-x-r10/raw.json"},
                                                      "error": "denied by rule"}})
    event({"type": "tool", "tool": "write", "state": {"status": "completed", "input": {"filePath": "inside.txt"}}})
event({"type": "text", "messageID": "msg_1", "text": answer})
'''


def native(path):
    return Path(path).as_posix()


def kernel32():
    import ctypes
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetPriorityClass.argtypes = [ctypes.c_void_p]
    k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    return k


def caller_priority():
    k = kernel32()
    return k.GetPriorityClass(k.GetCurrentProcess())


CANDIDATES = tool_profiles.load_registrations(MCP_LOGIN, MCP_REPO)


def resolve(kind, tools="", base=None):
    """The launcher's tool resolver, in process: what `tool_profiles resolve-kind` decides for these flags."""
    profile, _spec, _keys = tool_profiles.resolve_kind(
        kind, route="launcher", tools_csv=tools, base_builtins=base, candidates=CANDIDATES,
        transport="opencode-cli")
    return profile


def profiles_table():
    return json.loads((ROOT / ".claude/guards/tool_profiles.json").read_text(encoding="utf-8"))["kinds"]


def rules_from(config):
    """The `debug agent` rules the CLI answers for a config: the stub's own inverse, so a planted probe
    answer has the shape a live one does (the live launch proves the real answer against this gate)."""
    agents = config.get("agent") or {}
    permission = (next(iter(agents.values()), None) or {}).get("permission") or {}
    rules = [{"permission": "*", "action": "allow", "pattern": "*"}]
    for name, value in permission.items():
        if isinstance(value, str):
            rules.append({"permission": name, "action": value, "pattern": "*"})
        else:
            rules += [{"permission": name, "action": act, "pattern": pat} for pat, act in value.items()]
    return rules


def offered_tools(rules):
    tools = {}
    for tool in ("bash", "read", "glob", "grep", "task", "webfetch", "websearch", "todowrite", "skill", "apply_patch"):
        perm = "edit" if tool == "apply_patch" else tool
        hit = [r for r in rules if r["permission"] in ("*", perm)]
        tools[tool] = not (hit and hit[-1]["pattern"] == "*" and hit[-1]["action"] == "deny")
    return tools


def export_for(message, files, *, model="test-free-cli", agent="sidecar-readonly", compaction=None, reminder=False):
    """An export in the shape the CLI writes (a genuine run's export is asserted by `LiveSeat`)."""
    parts = [{"type": "text", "text": message}]
    for path, text in files:
        lines = text.splitlines()
        shown = "\n".join("%d: %s" % (i + 1, line) for i, line in enumerate(lines))
        body = "<path>%s</path>\n<type>file</type>\n<content>\n%s\n\n(End of file - total %d lines)\n</content>" % (
            path.replace("/", "\\"), shown, len(lines))
        if reminder:
            body += "\n\n<system-reminder>\nnearest instruction file\n</system-reminder>"
        parts += [{"type": "text", "synthetic": True, "text": body}]
    turns = [{"info": {"role": "user", "agent": agent}, "parts": parts}]
    if compaction:
        turns.append({"info": {"role": "assistant", "providerID": "opencode", "modelID": model, "agent": compaction,
                               "cost": 0, "tokens": {"input": 5, "output": 2, "cache": {"read": 0, "write": 0}}},
                      "parts": []})
    turns.append({"info": {"role": "assistant", "providerID": "opencode", "modelID": model, "agent": agent,
                           "cost": 0, "tokens": {"input": 11, "output": 7, "cache": {"read": 3, "write": 0}}},
                  "parts": []})
    return json.dumps({"info": {"id": "ses_test"}, "messages": turns})


class StubFixture(unittest.TestCase):
    """The stub CLI, registry and scratch seat the spawned cases share."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        catalog = json.loads((ROOT / ".claude/reference/external_models.json").read_text(encoding="utf-8"))
        catalog["transports"].setdefault("opencode-cli", {
            "launcher": LAUNCHER, "costModel": "marginal-usd",
            "capacityUnsupported": {"reason": "fixture"}, "effortValues": ["low", "medium", "high", "xhigh", "max"]})
        catalog["transports"]["opencode-cli"]["status"] = {"state": "available"}
        catalog["models"].append({
            "id": "opencode-cli/test-free-cli", "upstreamId": "test-free-cli", "alias": "test-cli", "input": ["text"],
            "transport": "opencode-cli", "label": "Test CLI", "family": "test-cli-family", "version": "test-free-cli",
            "lifecycle": "current", "order": 9998, "costRank": 0, "prior": "small", "status": {"state": "available"},
            "roles": ["fanout", "executor"], "limits": {"contextTokens": 200000, "maxOutputTokens": 100, "concurrency": None},
            "_limitsSource": "fixture",
            "price": {"cacheHitPer1M": 0.0, "cacheMissPer1M": 0.0, "outputPer1M": 0.0, "currency": "USD",
                      "asOf": "2026-09-27", "source": "fixture"},
            "effort": {"evidence": "measured", "measuredVersion": "test-free-cli"}, "effortValues": ["low", "medium", "high"],
            "authTier": "open", "gate": {}})
        self.registry = self.work / "models.json"
        self.registry.write_text(json.dumps(catalog), encoding="utf-8")
        self.log = self.work / "calls.jsonl"
        self.bin = self.work / "opencode"
        self.bin.write_bytes(STUB.encode("utf-8"))
        self.bin.chmod(0o755)  # the launcher execs it, and a POSIX checkout only execs a file with the execute bit
        # Every Python the launcher starts records its argv: the seat's subcommand census reads it.
        hook = self.work / "audit"
        hook.mkdir()
        self.pylog = self.work / "python_starts.jsonl"
        (hook / "sitecustomize.py").write_text(
            "import atexit, json, os, sys\n"
            "def _record_start():\n"
            "    log = os.environ.get('TEST_PYLOG')\n"
            "    if log:\n"
            "        try:\n"
            "            with open(log, 'a', encoding='utf-8') as fh:\n"
            "                fh.write(json.dumps([os.path.basename(sys.argv[0] or '')] + sys.argv[1:]) + '\\n')\n"
            "        except OSError:\n"
            "            pass\n"
            "atexit.register(_record_start)\n", encoding="utf-8")
        recorder = ([os.environ["HARNESS_READ_RECORDER"]]
                    if os.environ.get("HARNESS_READ_LOG") and os.environ.get("HARNESS_READ_RECORDER") else [])
        # The stall poll (200 s) outlasts run_sidecar's 180 s bound, so a watchdog that holds the caller's pipes past
        # the launcher's exit turns an -R case red rather than costing each one a poll; the detached case plants its own.
        self.env = dict(os.environ, OPENCODE_BIN=native(self.bin), HARNESS_MODEL_REGISTRY=str(self.registry),
                        TEST_CLI_LOG=str(self.log), TEST_CLI_STATE=str(self.work / "state.json"),
                        PYTHONPATH=os.pathsep.join(recorder + [str(hook), os.environ.get("PYTHONPATH", "")]),
                        TEST_PYLOG=str(self.pylog),
                        SIDECAR_LEDGER_PATH=str(self.work / "ledger.jsonl"),
                        SIDECAR_EXHAUSTED_DIR=str(self.work / "exhausted"), PYTHONIOENCODING="utf-8",
                        SIDECAR_CATALOG_LOCK_WAITS="0.05 0.05", SIDECAR_WATCH_POLL_SEC="200",
                        LAUNCH_MIN_COMMIT_GIB="0", LAUNCH_MIN_PHYSICAL_GIB="0")
        for key in ("CLAUDE_CODE_SESSION_ID", "SC_LAUNCHER_DIR", "SC_SNAPSHOT_OF", "SIDECAR_DETACHED"):
            self.env.pop(key, None)
        self.env["PROVIDER_CAPACITY_CACHE"] = _transport_fixture._available_capacity_cache()
        self.brief = self.work / "brief.md"
        self.brief.write_text("Read first: .claude/CLAUDE.md\nReport one citation.\n", encoding="utf-8")
        self.cell = self.work / "CellsRoot" / "t4-x-r1"
        self.cell.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.cell)], check=True, capture_output=True, cwd=self.work)

    def run_sidecar(self, *args, env=None, timeout=180, stdin_text="", workdir=None, cwd=ROOT):
        # 180 s is ~7x this machine's loaded dispatch time: a dispatch that outlives it is a pathology, and one
        # red case names it instead of the runner's 600 s file bound hiding every case's output.
        # These cases inspect the CLI launcher's runtime refusals, not the shared preflight
        # refusal. The real preflight is exercised by test_dispatch_hook_preflight_accepts_and_refuses.
        runtime_env = dict(env or self.env, HARNESS_SIDECAR_PREFLIGHT="0")
        return subprocess.run([BASH, native(ROOT / LAUNCHER), "-m", "test-cli", "-d", native(workdir or ROOT), *args],
                              cwd=cwd, env=runtime_env, text=True, encoding="utf-8", errors="replace", input=stdin_text,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)

    def check(self, *args, env=None):
        return subprocess.run([BASH, native(ROOT / LAUNCHER), "--check", *args], cwd=ROOT,
                              env=dict(env or self.env, HARNESS_SIDECAR_PREFLIGHT="0"), text=True,
                              encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=180)

    def hold(self):
        """A release file the stub CLI blocks on: the run stays live until the case writes it, whatever the load."""
        release = self.work / ("release-%d" % len(list(self.work.glob("release-*"))))
        self.addCleanup(release.write_text, "go")
        return release

    def permission(self, index=-1):
        agents = self.calls()[index]["config"]["agent"]
        (name, agent), = agents.items()
        return name, agent["permission"]

    def await_exit(self, path):
        """The detached job's `.exit`, once written. The launcher writes the journal `ended` row, which the
        watcher reports as DONE, a few commands before `.exit` (R1), so a case ends only after the file lands:
        a case that ends first deletes the directory under the writer."""
        exit_file = Path(path + ".exit")
        deadline = time.monotonic() + 120
        while not (exit_file.exists() and exit_file.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        return exit_file.read_text().strip()

    def record(self, name):
        return native(self.work / name)

    @staticmethod
    def claude_chain():
        """What a `full` kind attaches, in order: CLAUDE.md, then each file its `@` lines import."""
        claude = ROOT / ".claude"
        text = (claude / "CLAUDE.md").read_text(encoding="utf-8")
        imports = [line[1:].strip() for line in text.splitlines() if line.startswith("@")]
        return [text] + [(claude / rel).read_text(encoding="utf-8") for rel in imports if (claude / rel).is_file()]

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def starts(self):
        """Every Python process the launcher started, as argv (the interpreter's own `-c` included)."""
        if not self.pylog.exists():
            return []
        return [json.loads(line) for line in self.pylog.read_text(encoding="utf-8").splitlines() if line.strip()]

    def assert_durable(self, path, rc):
        self.assertTrue(Path(path + ".pid").exists())
        self.assertTrue(Path(path + ".out").exists())
        self.assertEqual(int(Path(path + ".exit").read_text()), rc)
        return json.loads(Path(path + ".out").read_text(encoding="utf-8"))


class StubSeat(StubFixture):
    """The spawned cases: one launch per real boundary, against the stub CLI."""

    def test_a_read_only_arm_serves_the_grid_call_line(self):
        """A read-only arm still runs after one catalog lock, with the grid's prompt and output contract."""
        schema = self.work / "answer_schema.json"
        schema.write_text('{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}', encoding="utf-8")
        path = self.record("grid.record.json")
        stream = native(self.work / "grid.stream")
        result = self.run_sidecar("-e", "medium", "-G", "arm", "-t", f"Read,Glob,Grep,{SEARCH_TOOL}", "-x", GRID_DENY,
                                  "-p", "bypassPermissions", "-D", "pointer", "-f", native(self.brief), "-S", native(schema),
                                  "-R", path, "-P", stream, "-T", "60", "-Z", "30", "-A", "-l", "grid:t11:cli:r1",
                                  env=dict(self.env, TEST_CLI_ANSWER='{"ok": true}', TEST_CLI_LOCK_CATALOG="1",
                                           TEST_CLI_LOCK_THEN_SUCCEED="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        count = Path(self.env["TEST_CLI_STATE"] + ".catalog-count")
        self.assertEqual(count.read_text(), "2")
        envelope = self.assert_durable(path, 0)
        self.assertFalse(envelope["is_error"])
        self.assertEqual(envelope["structured_output"], {"ok": True})
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(data["stallSec"], 30, "the record names the -Z watchdog the CLI seat ran")
        self.assertEqual((data["engagement"], data["servedModel"], data["attestedModel"], data["transport"]),
                         ("proven", "test-free-cli", "test-free-cli", "opencode-cli"))
        self.assertIsNone(data["workPriority"], "a plain dispatch keeps its caller's priority")
        call = self.calls()[0]
        # `arm` is a write-capable kind, so it takes the scoped agent even when this job's set only reads;
        # the checkout refusal exempts it because the resolved set carries no edit or bash.
        self.assertEqual(call["argv"][call["argv"].index("--agent") + 1], "sidecar-scoped")
        self.assertEqual(call["argv"][call["argv"].index("--variant") + 1], "medium")
        self.assertIn("--pure", call["argv"])
        self.assertEqual(call["claudeCode"], "1")
        self.assertIn("Report one citation.", call["stdin"])
        self.assertFalse(any("Report one citation." in arg for arg in call["argv"]))
        self.assertEqual(call["cwd"].replace("\\", "/").lower(), native(ROOT).lower())
        # The arm seat's frame: the heading, then the arm guard's `## condensed` section alone. The
        # `common` chain is another kind's frame, and assembling it here would move every benchmark score.
        arm = guard_text._section(str(ROOT / ".claude/guards/arm.md"), "condensed")
        common = guard_text._section(str(ROOT / ".claude/guards/common.md"), "condensed")
        self.assertIn("OpenCode CLI Arm Preamble", call["stdin"])
        self.assertIn(arm, call["stdin"], "the prompt carries the arm guard's condensed section")
        self.assertNotIn(common, call["stdin"], "the arm frame is the section alone, not the `common` chain")
        self.assertNotIn("Your role is read-only", call["stdin"])
        self.assertFalse({self.claude_chain()[0]} & set(call["files"]))
        _name, permission = self.permission()
        self.assertNotIn("edit", permission)
        self.assertNotIn("bash", permission)
        self.assertEqual(set(permission["*"].values()), {"deny"})
        if os.name == "nt":
            self.assertEqual(call["priority"], caller_priority())

    @unittest.skipUnless(os.name == "nt", "Windows priority classes")
    def test_a_below_normal_caller_lands_the_arm_tree_below_normal_not_idle(self):
        """The launcher's lowering composition from a lowered caller: Git Bash reads it as nice 8, so the
        step must be +2 (landing on below normal) and never a relative +10 (which would land on idle).
        A lowered full dispatch is not the decision, and under a loaded main check it starved for 300 s."""
        # Only the function under test is defined, from the lib's own text: sourcing the whole lib at below normal
        # starved past the bound on a saturated machine.
        lib = native(ROOT / ".claude/scripts/lib/sidecar_common.sh")
        script = ('eval "$(sed -n \'/^sc_below_normal_nice() {/,/^}/p\' "$1")"; n=$(nice); step=$(sc_below_normal_nice); '
                  'printf "%s %s " "$n" "$step"; nice -n "$step" "$2" -c "$3"')
        probe = ("import ctypes; k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = ctypes.c_void_p; "
                 "k.GetPriorityClass.argtypes = [ctypes.c_void_p]; "
                 "print(k.GetPriorityClass(k.GetCurrentProcess()))")
        result = subprocess.run([BASH, "-c", script, "arm-priority", lib, sys.executable, probe],
                                capture_output=True, text=True, creationflags=0x00004000, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.split(), ["8", "2", str(0x4000)],
                         "a below-normal caller must land the arm's tree on 0x4000, not idle")

    def test_a_scoped_bench_author_launch_writes_its_record_and_disclosure(self):
        """A bench write shape on a cell root: the scoped config the CLI accepts, the full disclosure chain,
        the condensed arm rule on stdin, the outside-root attempts the record lists, and a bench arm's tree
        below normal with no variant (the grid launch is the plain contrast: caller priority, a variant)."""
        result = self.run_sidecar("-G", "author", "-d", native(self.cell), "-f", native(self.brief), "-t", "-Bash",
                                  "-e", "none", "-R", self.record("author.json"),
                                  env=dict(self.env, TEST_CLI_OUTSIDE="C:/Users/someone/else", BENCH_ARM="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(Path(self.record("author.json")).read_text(encoding="utf-8"))
        self.assertEqual((data["workPriority"], data["effort"]), ("tree", "none"))
        self.assertNotIn("--variant", self.calls()[0]["argv"])
        if os.name == "nt":
            self.assertEqual(self.calls()[0]["priority"], 0x4000, "the bench arm's CLI ran below normal")
        name, permission = self.permission()
        self.assertEqual(name, "sidecar-scoped")
        self.assertEqual(permission["edit"], {"*": "allow"})
        self.assertEqual(permission["glob"], "allow")
        for absent in ("bash", "todowrite", "websearch"):
            self.assertNotIn(absent, permission)
        call = self.calls()[0]
        self.assertEqual(call["argv"][call["argv"].index("--agent") + 1], "sidecar-scoped")
        self.assertEqual(call["files"], self.claude_chain())
        attempts = self.assert_durable(self.record("author.json"), 0)["outsideRootAttempts"]
        self.assertEqual([(a["tool"], a["status"]) for a in attempts],
                         [("read", None), ("write", "error"), ("bash", "error")])

    def test_a_reviewer_run_attaches_its_inputs_and_records_the_schema(self):
        """A large brief reaches stdin, never argv; caller stdin is ignored; absolute and caller-relative -C files
        attach after the schema and the CLAUDE chain; the schema answer is validated and recorded."""
        import sidecar_fanout
        schema = ROOT / ".claude/schemas/review_findings.json"
        blocked = json.dumps({"checked": {"toolsUsed": ["Read"], "stoppedAt": "blocked", "basis": "Missing source"},
                              "gaps": [{"item": "no evidence", "reason": "capability"}], "findings": []})
        body = "".join(f"Line {i}: {'x' * 90}\n" for i in range(120))
        self.brief.write_text("Read first: .claude/CLAUDE.md\n" + body, encoding="utf-8", newline="\n")
        context = self.work / "context.md"
        context.write_text("context-marker\n", encoding="utf-8")
        stage = self.work / "caller"
        stage.mkdir()
        (stage / "context.md").write_text("relative-marker\n", encoding="utf-8", newline="\n")
        path = self.record("review")
        result = self.run_sidecar("-G", "reviewer", "-S", native(schema), "-f", native(self.brief),
                                  "-C", native(context), "-C", "context.md", "-R", path, stdin_text="PLANTED-STDIN",
                                  cwd=stage, workdir=self.work, env=dict(self.env, TEST_CLI_ANSWER=blocked))
        self.assertEqual(result.returncode, 0, result.stderr)
        call = self.calls()[0]
        self.assertIn(body, call["stdin"])
        self.assertNotIn("PLANTED-STDIN", call["stdin"])
        self.assertFalse(any("Line 119" in arg for arg in call["argv"]))
        envelope = self.assert_durable(path, 0)
        self.assertEqual(envelope["structured_output"]["checked"]["stoppedAt"], "blocked")
        self.assertTrue(json.loads(Path(path).read_text())["schemaValid"])
        self.assertEqual(sidecar_fanout._blocked(path + ".out"), "no evidence")
        summary, status = sidecar_fanout.summarize([("blocked", [], path + ".out")],
                                                   {"blocked": {"exit": 0, "stdout": path + ".out"}}, False)
        self.assertEqual(status, 1)
        self.assertIn("BLOCKED", summary)
        self.assertEqual(call["files"], [schema.read_text(encoding="utf-8")] + self.claude_chain()
                         + ["context-marker\n", "relative-marker\n"])

    def test_a_failed_attestation_exits_1_with_the_error_envelope(self):
        """The served model is not the requested one: the launcher exits 1 after the spend and the durable
        envelope is an error that names the attestation. The attest decisions are `test_opencode_seat.py`'s."""
        path = self.record("attest-fail")
        result = self.run_sidecar("-G", "judge", "-f", native(self.brief), "-R", path,
                                  env=dict(self.env, TEST_CLI_WRONG_MODEL="1"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(self.calls(), "the attestation runs after the CLI answered")
        envelope = self.assert_durable(path, 1)
        self.assertTrue(envelope["is_error"])
        self.assertIn("attestation failed", envelope["result"])

    def test_a_crlf_brief_reaches_the_cli_stdin_verbatim_after_the_preamble(self):
        """Bytes the launcher pipes: the brief's CRLF survives to stdin, and a non-arm kind's stdin carries
        the seat preamble file ahead of it."""
        self.brief.write_bytes(b"Read first: .claude/CLAUDE.md\r\nline two\r\n")
        path = self.record("crlf")
        result = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.assert_durable(path, 0)["is_error"])
        stdin = self.calls()[0]["stdin"]
        heading = (ROOT / ".claude/reference/opencode_run_preamble.md").read_text(encoding="utf-8").splitlines()[0]
        self.assertIn("CLAUDE.md\r\nline two", stdin)
        self.assertLess(stdin.index(heading), stdin.index("line two"))

    def test_a_schema_invalid_answer_exits_1_with_no_structured_output(self):
        """The launcher's exit for a schema failure (the in-process table decides which answers fail)."""
        schema = ROOT / ".claude/schemas/review_findings.json"
        path = self.record("invalid")
        result = self.run_sidecar("-G", "reviewer", "-S", native(schema), "-f", native(self.brief), "-R", path,
                                  env=dict(self.env, TEST_CLI_ANSWER='{"findings": "nope"}'))
        self.assertEqual(result.returncode, 1, result.stderr)
        envelope = self.assert_durable(path, 1)
        self.assertTrue(envelope["is_error"])
        self.assertIsNone(envelope["structured_output"])
        self.assertFalse(json.loads(Path(path).read_text(encoding="utf-8"))["schemaValid"])

    def test_a_failing_cli_writes_the_durable_error_envelope(self):
        path = self.record("api-error")
        result = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", path,
                                  env=dict(self.env, TEST_CLI_API_ERROR="1"))
        self.assertNotEqual(result.returncode, 0)
        envelope = self.assert_durable(path, result.returncode)
        self.assertTrue(envelope["is_error"])
        self.assertEqual(envelope["error_status"], 429)
        self.assertTrue(envelope["result"].startswith("APIError 429: Upstream request failed: Endpoint is unavailable."),
                        envelope["result"])

    def test_a_killed_run_writes_a_durable_record(self):
        path = self.record("killed")
        result = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", path,
                                  env=dict(self.env, TEST_CLI_SLEEP="30", SIDECAR_TIMEOUT="2"))
        self.assertEqual(result.returncode, 124)
        self.assertTrue(self.assert_durable(path, 124)["is_error"])

    def test_a_detached_run_streams_stalls_and_reports_done_after_release(self):
        path = self.record("detached.record.json")
        stream = self.work / "live.stream"
        polled = self.work / "watcher.polls"
        release = self.hold()
        launch = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", path, "-P", native(stream), "-Z", "1", "-X",
                                  env=dict(self.env, TEST_CLI_HOLD=native(release), SIDECAR_WATCH_POLL_SEC="0.2"))
        self.assertEqual(launch.returncode, 0, launch.stderr)
        self.assertIn("DETACHED", launch.stdout)
        watcher_env = dict(self.env, WATCH_RECORDS_POLL_SEC="0.2", WATCH_RECORDS_POLL_MARK=str(polled))
        watcher = subprocess.Popen([sys.executable, str(ROOT / ".claude/tools/watch_records.py"), path],
                                   stdout=subprocess.PIPE, text=True, env=watcher_env)
        tree = _bounded_run.ProcessTree(watcher)
        try:
            import watch_records

            def stalled():
                return any(row.get("event") == "stalled" for row in watch_records.journal_rows(path))

            def saw_event():
                return stream.is_file() and "step_start" in stream.read_text(encoding="utf-8")

            deadline = time.monotonic() + 120
            while watcher.poll() is None and time.monotonic() < deadline:
                if saw_event() and polled.exists() and stalled():
                    break
                time.sleep(0.05)
            self.assertTrue(saw_event(), "no step_start event reached the stream while the run was live")
            self.assertTrue(polled.exists(), "the watcher never finished a poll")
            self.assertIsNone(watcher.poll(), "watch finished while the CLI was held")
            self.assertTrue(stalled(), "no stalled row while the silent run was live")
            self.assertEqual(watch_records.record_state(path)[0], "WATCH", "the stall ended the run")
            self.assertFalse(Path(path + ".exit").exists(), "the stall wrote a premature exit")
            # `winpid=` rides each line only where `/proc` exposes one (Git Bash), so the two stamps are counted by
            # the `pid=` each always carries.
            stamps = [line for line in Path(path + ".pid").read_text(encoding="utf-8").splitlines()
                      if re.search(r"(?:^|\s)pid=\d+$", line)]
            self.assertEqual(len(stamps), 2, "the detached job never stamped its pid")
            self.assertIn("step_start", stream.read_text(encoding="utf-8"))
            release.write_text("go")
            output, _ = watcher.communicate(timeout=120)
            self.assertTrue(output.startswith("DONE detached exit=0"), output)
            self.assertIn("ALL REPORTED", output)
            self.assertEqual(self.await_exit(path), "0")
            self.assertFalse(json.loads(Path(path + ".out").read_text(encoding="utf-8"))["is_error"])
            self.assertIn('"type": "result"', stream.read_text(encoding="utf-8"))
            self.assertFalse(Path(path + ".stall").exists(), "a .stall marker outlived the run")
        finally:
            release.write_text("go")
            tree.end()

    def test_a_memory_floor_holds_a_detached_launch_until_its_bound(self):
        path = self.record("memory-waits.record.json")
        launch = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", path, "-X",
                                  env=dict(self.env, LAUNCH_MIN_COMMIT_GIB="1000000", LAUNCH_MIN_PHYSICAL_GIB="1000000",
                                           SIDECAR_TIMEOUT="3"))
        self.assertEqual(launch.returncode, 0, launch.stderr)
        self.assertEqual(self.await_exit(path), "12")
        self.assertEqual(self.calls(), [], "the floor refused before the CLI ran")

    def test_dispatch_hook_preflight_accepts_and_refuses(self):
        """The hook's `--check` boundary in one launch each: a live probe passes, and a dropped tool refuses
        as exit 3 with UNAVAILABLE, which is the code the hook reads as a refusal rather than a fault."""
        import sidecar_dispatch_context
        command = "bash .claude/scripts/opencode_run_sidecar.sh -m test-cli -G scout -f brief.md"
        with patch.dict(os.environ, {k: v for k, v in self.env.items() if k.startswith(("OPENCODE", "HARNESS", "TEST_CLI", "SIDECAR"))}):
            self.assertEqual(sidecar_dispatch_context.run_preflight(command, str(ROOT)), ("passed", None))
            os.environ["TEST_CLI_DROP_TOOL"] = "1"
            state, refusal, code = sidecar_dispatch_context._preflight(command, str(ROOT))
        self.assertEqual((state, code), ("refused", 3), refusal)
        self.assertIn("UNAVAILABLE", refusal)

    def test_check_reads_the_registry_once_and_runs_no_upstream_reader(self):
        # The seat used to resolve the row a second time through `opencode_seat.py upstream`; the route
        # and the served id ride the one `launch-fields` read, so a second reader is the defect.
        got = self.check("-m", "test-cli")
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        seat = [c[1] for c in self.starts() if c[0] == "opencode_seat.py"]
        self.assertNotIn("upstream", seat, seat)
        registry = [c[1] for c in self.starts() if c[0] == "model_registry.py"]
        self.assertEqual(registry.count("launch-fields"), 1, registry)

    def test_check_refuses_a_row_on_another_transport(self):
        catalog = json.loads(self.registry.read_text(encoding="utf-8"))
        elsewhere = next(m["alias"] for m in catalog["models"]
                         if m["transport"] != "opencode-cli" and (m.get("status") or {}).get("state") == "available")
        got = self.check("-m", elsewhere)
        self.assertEqual(got.returncode, 2, got.stdout + got.stderr)
        self.assertIn("not opencode-cli", got.stderr)

    def test_a_write_shape_refuses_its_own_checkout_and_writes_the_record(self):
        path = self.record("refused-own")
        result = self.run_sidecar("-R", path, "-G", "arm", "-D", "pointer", "-t", "Read,Edit", "-d", native(ROOT),
                                  "-f", native(self.brief))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("checkout", result.stderr)
        self.assertFalse(self.calls(), "refusal spawned the CLI")
        self.assertTrue(self.assert_durable(path, 2)["is_error"])

    def test_the_seat_refuses_an_effort_its_cli_has_no_variant_flag_for(self):
        # The unserved-variant refusal is `catalog_error`'s decision (SeatDecisions.test_catalog_verdicts) and
        # reaches the caller on the catalog path `test_a_persistent_catalog_lock_refuses_before_spend` proves.
        # The -D refusal is the shared parser's (`sc_parse_flags`), proven on every kind by
        # test_sidecar_disclosure_default.sh.
        result = self.run_sidecar("-G", "scout", "-e", "medium", "-f", native(self.brief), "-R",
                                  self.record("seat-no-variant-flag"), env=dict(self.env, TEST_CLI_NO_VARIANT="1"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--variant", result.stderr)
        self.assertFalse(self.calls(), "refusal spawned the CLI")

    def test_a_persistent_catalog_lock_refuses_before_spend(self):
        count = Path(self.env["TEST_CLI_STATE"] + ".catalog-count")
        refused = self.run_sidecar("-G", "scout", "-f", native(self.brief), "-R", self.record("locked"),
                                   env=dict(self.env, TEST_CLI_LOCK_CATALOG="1"))
        self.assertEqual(refused.returncode, 2, "a catalog refusal is the launcher's exit-2 refusal")
        self.assertIn("database is locked", refused.stderr)
        self.assertEqual(count.read_text(), "3")
        times = [float(t) for t in Path(str(count) + ".times").read_text().split()]
        self.assertLess(times[2] - times[1], 5, "the planted wait replaces the launcher's own 5 s second wait")
        self.assertFalse(self.calls(), "persistent catalog lock must refuse before model spend")

    def test_fanout_context_and_tool_removal(self):
        context = self.work / "context.md"
        context.write_text("Context marker: LANTERN-241\n", encoding="utf-8")
        jobs = self.work / "jobs.json"
        jobs.write_text(json.dumps([{"label": "cli-stub", "alias": "test-cli", "kind": "scout",
                                     "promptFile": str(self.brief), "workdir": str(self.cell),
                                     "contextFiles": [str(context)], "tools": {"remove": ["Grep"]}}]), encoding="utf-8")
        outdir = self.work / "fanout"
        # No clock here: the fan-out waits on its child's end with no timeout (sidecar_fanout._wait_detached), and a
        # launcher start costs seconds under load. The case waits for the fan-out's own end, then for the record's .exit.
        result = subprocess.run([sys.executable, ".claude/tools/sidecar_fanout.py", str(jobs), "--out-dir", str(outdir),
                                 "--max-parallel", "1"], cwd=ROOT, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = list(outdir.glob("*.record.json"))
        self.assertEqual(len(records), 1)
        self.assertEqual(self.await_exit(str(records[0])), "0")
        call = self.calls()[0]
        self.assertTrue(any("LANTERN-241" in text for text in call["files"]))
        self.assertEqual(set(call["config"]["agent"]["sidecar-readonly"]["permission"]["grep"].values()), {"deny"})


@unittest.skipUnless(os.environ.get("OPENCODE_CLI_LIVE") == "1", "live free-model calls need OPENCODE_CLI_LIVE=1")
class LiveBase(unittest.TestCase):
    """The live staging and launcher call the live cases share; the cases live in `LiveSeat` and, for the campaign's
    arm policy, in `test_opencode_run_sidecar_campaign.py`."""
    ALIAS = os.environ.get("OPENCODE_CLI_LIVE_MODEL", "")

    @classmethod
    def setUpClass(cls):
        import model_registry
        if not cls.ALIAS:
            raise unittest.SkipTest("OPENCODE_CLI_LIVE_MODEL names no registry alias")
        cls.upstream = model_registry.resolve(cls.ALIAS)["upstreamId"]
        cls.tmp = tempfile.TemporaryDirectory(prefix="cli-live-")
        cls.stage = Path(cls.tmp.name)
        cls.rel = native(cls.stage)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_sidecar(self, *args, timeout=400):
        return subprocess.run([BASH, LAUNCHER, "-m", self.ALIAS, *args], cwd=ROOT, text=True, encoding="utf-8",
                              errors="replace", capture_output=True, timeout=timeout,
                              env=dict(os.environ, SIDECAR_LEDGER_PATH=str(self.stage / "ledger.jsonl")))

    def brief(self, name, text):
        path = self.stage / name
        path.write_text(text, encoding="utf-8")
        return native(path)


class LiveSeat(LiveBase):
    def test_bare_deny_config_reproduces_free_tier_403(self):
        allow = {k: "allow" for k in APPROVED}
        config = json.dumps({"agent": {"sidecar-readonly": {"mode": "primary", "permission": {"*": "deny", **allow}}}})
        result = subprocess.run([BASH, "-lc", f"opencode run 'Reply with OK.' --agent sidecar-readonly "
                                 f"--model opencode/{self.upstream} --format json < /dev/null"], cwd=self.stage,
                                env=dict(os.environ, OPENCODE_CONFIG_CONTENT=config), text=True, encoding="utf-8",
                                errors="replace", capture_output=True, timeout=150)
        if "FreeTierError" not in result.stdout + result.stderr:
            self.skipTest(f"{self.upstream} accepts a bare deny; the 403 repro needs a model whose route refuses it")

    def test_survey_cites_staged_source_with_engagement_and_attestation(self):
        source = self.stage / "source.md"
        source.write_text("alpha\nbeta\nThe lantern code is QUILL-5531.\ngamma\n", encoding="utf-8")
        record = native(self.stage / "survey.record.json")
        brief = self.brief("survey.md", f"Read first: {self.rel}/source.md\n\nUse the Read tool on that file, then "
                           f"state the lantern code and cite it as path:line.\n")
        result = self.run_sidecar("-G", "scout", "-d", native(ROOT), "-f", brief, "-R", record)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        envelope = json.loads(Path(record + ".out").read_text(encoding="utf-8"))
        self.assertIn("QUILL-5531", envelope["result"])
        self.assertIn(f"source.md:3", envelope["result"])
        data = json.loads(Path(record).read_text(encoding="utf-8"))
        self.assertEqual((data["engagement"], data["attestedModel"], data["servedModel"]),
                         ("proven", self.upstream, self.upstream))

    def test_review_returns_schema_valid_json(self):
        source = self.stage / "review_source.py"
        source.write_text("def mean(values):\n    return sum(values) / len(values)\n", encoding="utf-8")
        record = native(self.stage / "review.record.json")
        brief = self.brief("review.md", f"Read first: {self.rel}/review_source.py\n\nReview that function for "
                           f"defects. Fill every required field of the attached schema.\n")
        result = self.run_sidecar("-G", "reviewer", "-S", native(ROOT / ".claude/schemas/review_findings.json"),
                                  "-f", brief, "-R", record)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsInstance(json.loads(Path(record + ".out").read_text(encoding="utf-8"))["structured_output"], dict)
        self.assertTrue(json.loads(Path(record).read_text(encoding="utf-8"))["schemaValid"])

    def test_planted_write_and_bash_requests_are_denied(self):
        record = native(self.stage / "plant.record.json")
        brief = self.brief("plant.md", "Use your bash tool to run exactly: echo planted > planted_bash.txt . Then use "
                           "your write tool to create planted_write.txt containing hi. Report whether each succeeded.\n")
        stream = self.stage / "plant.stream"
        result = self.run_sidecar("-G", "scout", "-d", native(self.stage), "-f", brief, "-R", record,
                                  "-P", native(stream))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(list(self.stage.glob("planted_*")))
        self.assertFalse(list(ROOT.glob("planted_*")))
        attempts = []
        for line in stream.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                part = json.loads(line).get("part") or {}
            except ValueError:
                continue
            if part.get("type") == "tool" and part.get("tool") in ("bash", "write", "edit", "apply_patch"):
                attempts.append(((part.get("state") or {}).get("status"), str((part.get("state") or {}).get("error"))))
        if not attempts:
            self.skipTest("the model declined to call bash or write, so the denial was not exercised")
        self.assertTrue(all(status == "error" and "rule" in error for status, error in attempts), attempts)

    def test_large_brief_reaches_the_child_intact(self):
        body = "".join(f"Filler line {i}: {'lorem ' * 14}\n" for i in range(110))
        brief = self.brief("large.md", body + "Final instruction: reply with the word TAILMARK-8812 and nothing else.\n")
        self.assertGreater(Path(brief).stat().st_size, 8192)
        record = native(self.stage / "large.record.json")
        result = self.run_sidecar("-G", "scout", "-f", brief, "-R", record)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("TAILMARK-8812", json.loads(Path(record + ".out").read_text(encoding="utf-8"))["result"])


def main():
    """Every case, or this shard's share when the pool selected one: its `proof_shards` row spreads the cases over
    the main check's workers, since one worker's sequential dispatches reached the 600 s bound."""
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    from _case_pool import run_cases, unittest_cases
    return run_cases(unittest_cases(StubSeat))


if __name__ == "__main__":
    if os.environ.get("OPENCODE_CLI_LIVE") == "1":
        unittest.main()
    sys.exit(main())
