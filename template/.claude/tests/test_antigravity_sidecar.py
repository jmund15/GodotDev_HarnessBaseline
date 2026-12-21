"""Contract tests for the Antigravity CLI seat, `scripts/antigravity_sidecar.sh`.

Each case runs the launcher through Bash against a stub `agy` (AGY_BIN) that replays streams cut from
live agy 1.5.14 runs (`fixtures/agy/`), so nothing is billed and no Google login is touched. The spawned
cases check process-tree shutdown and exit codes using a native wrapper around the same Python stub.
Decisions a Python helper computes (`agy_seat`, `agy_workspace`, `model_registry`, `tool_profiles`,
`json_schema_lite`) are checked in process; the live launches cover the boundaries the launcher's bash
owns.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ".claude/scripts/antigravity_sidecar.sh"
FIX = ROOT / ".claude" / "tests" / "fixtures" / "agy"
sys.path.insert(0, str(ROOT / ".claude/tools"))
sys.path.insert(0, str(ROOT / ".claude/hooks"))
sys.path.insert(0, str(ROOT / ".claude/scripts/lib"))
sys.path.insert(0, str(ROOT / ".claude/tests"))
import agy_seat  # noqa: E402
import agy_workspace  # noqa: E402
import json_schema_lite  # noqa: E402
import model_registry  # noqa: E402
import sidecar_launch  # noqa: E402
import tool_profiles  # noqa: E402
import _transport_fixture  # noqa: E402
import _mcp_plant  # noqa: E402

MCP_REPO, MCP_LOGIN = _mcp_plant.plant()
BASH = sidecar_launch.git_bash()

STUB = r'''
import json, os, pathlib, sys, time
args = sys.argv[1:]
log = pathlib.Path(os.environ["TEST_AGY_LOG"])
if args[:1] == ["models"]:
    mode = os.environ.get("TEST_AGY_MODELS", "ok")
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": args, "home": os.environ.get("USERPROFILE") or os.environ.get("HOME")}) + "\n")
    if mode == "signedout":
        print("Please sign in"); sys.exit(1)
    if mode == "empty":
        sys.exit(0)
    print("other-model-1" if mode == "noid" else "agy-test-model\nother-model-1")
    sys.exit(0)
stdin = sys.stdin.buffer.read().decode("utf-8", "replace")
with log.open("a", encoding="utf-8") as fh:
    settings = json.loads(pathlib.Path(args[args.index("--settings") + 1]).read_text()) if "--settings" in args else None
    fh.write(json.dumps({"argv": args, "stdin": stdin, "cwd": os.getcwd(), "settings": settings,
                         "kind": os.environ.get("CLAUDE_CODE_SIDECAR_KIND"),
                         "runs": os.environ.get("CLAUDE_CODE_SIDECAR_RUNS"),
                         "env": {name: os.environ.get(name) for name in
                                 os.environ.get("TEST_AGY_ENV_PROBE", "").split(",") if name}}) + "\n")
model = args[args.index("--model") + 1]
for line in pathlib.Path(os.environ["TEST_AGY_STREAM"]).read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    event = json.loads(line)
    if event.get("event") == "init":
        event["init"]["model"] = model
    print(json.dumps(event), flush=True)
time.sleep(float(os.environ.get("TEST_AGY_LINGER", "0")))
marker = os.environ.get("TEST_AGY_LINGERED")
if marker:
    pathlib.Path(marker).write_text("exited", encoding="utf-8")
sys.exit(int(os.environ.get("TEST_AGY_EXIT", "0")))
'''


def native(path):
    return str(path).replace("\\", "/")


class AntigravitySeat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        stub = self.work / "agy_stub.py"
        stub.write_text(STUB, encoding="utf-8")
        if os.name == "nt":
            self.bin = self.work / "agy.cmd"
            self.bin.write_text('@"%s" "%s" %%*\r\n' % (sys.executable, stub), encoding="utf-8")
        else:
            self.bin = self.work / "agy"
            self.bin.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.join([sys.executable, str(stub)]), encoding="utf-8")
            self.bin.chmod(0o755)
        self.home = self.work / "home"
        (self.home / ".gemini").mkdir(parents=True)
        self.sentinel = self.home / ".gemini" / "oauth_creds.json"
        self.sentinel.write_text('{"sentinel": true}', encoding="utf-8")
        # Every Python the launcher starts records any open of a path under .gemini, and its own argv:
        # the second log is how a case counts the launcher's starts.
        hook = self.work / "audit"
        hook.mkdir()
        self.opens = self.work / "gemini_opens.log"
        self.pylog = self.work / "python_starts.jsonl"
        (hook / "sitecustomize.py").write_text(
            "import atexit, json, os, sys\n"
            "def _plant_plan_fault():\n"
            "    if (os.environ.get('TEST_SEAT_PLAN_FAULT')\n"
            "            and os.path.basename(sys.argv[0] or '').endswith('agy_seat.py')\n"
            "            and sys.argv[1:2] == ['plan']):\n"
            "        sys.stderr.write('planted seat-fact read failure\\n')\n"
            "        sys.stderr.flush()\n"
            "        raise SystemExit(1)\n"
            "_plant_plan_fault()\n"
            "def _audit(event, args):\n"
            "    if event == 'open' and args and '.gemini' in str(args[0]):\n"
            "        open(%r, 'a').write(str(args[0]) + '\\n')\n"
            "sys.addaudithook(_audit)\n"
            "def _record_start():\n"
            "    log = os.environ.get('TEST_PYLOG')\n"
            "    if log:\n"
            "        try:\n"
            "            with open(log, 'a', encoding='utf-8') as fh:\n"
            "                fh.write(json.dumps([os.path.basename(sys.argv[0] or '')] + sys.argv[1:]) + '\\n')\n"
            "        except OSError:\n"
            "            pass\n"
            "atexit.register(_record_start)\n" % str(self.opens), encoding="utf-8")
        catalog = json.loads((ROOT / ".claude/reference/external_models.json").read_text(encoding="utf-8"))
        catalog["transports"]["antigravity"] = {
            "imageRoute": {"state": "unverified"},
            "launcher": LAUNCHER, "costModel": "plan-quota", "capacityUnsupported": {"reason": "fixture"},
            "effortValues": ["low", "medium", "high", "xhigh"], "status": {"state": "available"}}
        catalog["models"] = [m for m in catalog["models"] if m["transport"] != "antigravity"] + [{
            "id": "antigravity/agy-test-model", "upstreamId": "agy-test-model", "alias": "agy-test", "input": ["text"],
            "transport": "antigravity", "label": "Test agy", "family": "agy-test-family", "version": "agy-test-model",
            "lifecycle": "current", "order": 9998, "costRank": 1, "prior": "mid", "status": {"state": "available"},
            "roles": ["fanout", "executor", "scout"],
            "limits": {"contextTokens": 1000, "maxOutputTokens": 100, "concurrency": None}, "_limitsSource": "fixture",
            "price": {"cacheHitPer1M": 0.0, "cacheMissPer1M": 0.0, "outputPer1M": 0.0, "currency": "USD",
                      "asOf": "2026-11-21", "source": "fixture"},
            "effort": {"evidence": "measured", "measuredVersion": "agy-test-model"}, "effortValues": ["low", "medium", "high", "xhigh"],
            "authTier": "open", "gate": {"minBand": "Surplus"}}]
        registry = self.work / "models.json"
        registry.write_text(json.dumps(catalog), encoding="utf-8")
        self.log = self.work / "calls.jsonl"
        self.cell = self.work / "cell"
        self.cell.mkdir()
        self.brief = self.work / "brief.md"
        self.brief.write_text("Report the first line of .claude/CLAUDE.md.\n", encoding="utf-8")
        recorder = ([os.environ["HARNESS_READ_RECORDER"]]
                    if os.environ.get("HARNESS_READ_LOG") and os.environ.get("HARNESS_READ_RECORDER") else [])
        self.env = dict(os.environ, AGY_BIN=native(self.bin), HARNESS_MODEL_REGISTRY=str(registry), TEST_AGY_LOG=str(self.log),
                        TEST_AGY_STREAM=str(FIX / "base.jsonl"), HOME=str(self.home), USERPROFILE=str(self.home),
                        PYTHONPATH=os.pathsep.join(recorder + [str(hook), os.environ.get("PYTHONPATH", "")]),
                        TEST_PYLOG=str(self.pylog),
                        SIDECAR_LEDGER_PATH=str(self.work / "ledger.jsonl"),
                        SIDECAR_EXHAUSTED_DIR=str(self.work / "exhausted"), PYTHONIOENCODING="utf-8",
                        LAUNCH_MIN_COMMIT_GIB="0", LAUNCH_MIN_PHYSICAL_GIB="0", HARNESS_SIDECAR_PREFLIGHT="0")
        for key in ("CLAUDE_CODE_SESSION_ID", "SC_LAUNCHER_DIR", "SC_SNAPSHOT_OF", "SIDECAR_DETACHED"):
            self.env.pop(key, None)
        self.env["PROVIDER_CAPACITY_CACHE"] = _transport_fixture._available_capacity_cache()

    def launch(self, *args, env=None, timeout=300):
        return subprocess.run([BASH, LAUNCHER, *args], cwd=ROOT, env=env or self.env, text=True, encoding="utf-8",
                              errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)

    def run_job(self, kind="scout", env=None, extra=(), workdir=None):
        record = self.work / "job.record.json"
        got = self.launch("-m", "agy-test", "-e", "low", "-G", kind, "-d", native(workdir or self.cell), "-f", native(self.brief),
                          "-R", native(record), *extra, env=env)
        return got, record

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def starts(self):
        """Every Python process the launch started, as argv (the interpreter's own `-c`/`-` included)."""
        if not self.pylog.exists():
            return []
        return [json.loads(line) for line in self.pylog.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_check_is_ok_when_agy_lists_the_row(self):
        got = self.launch("--check", "-m", "agy-test")
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn("OK", got.stdout)
        self.assertEqual([c for c in self.calls() if c["argv"][:1] != ["models"]], [], "--check made a model request")

    def test_a_binary_path_with_two_spaces_survives_the_fact_block(self):
        # The fact block is a shell script and a path's own spaces are the fact. The writer collapsed
        # every value's whitespace, so --check tested a rewritten path and refused an installed CLI.
        # The helper answer matches the live --check case previously run on this fixture.
        spaced = self.work / "seats  dir"
        spaced.mkdir()
        bin_path = spaced / "agy  stub.cmd"
        facts = agy_seat.plan(native(bin_path))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            model_registry.print_launch_facts(facts)
        line = next(line for line in out.getvalue().splitlines() if line.startswith("SC_BIN="))
        self.assertEqual(shlex.split(line.split("=", 1)[1])[0], native(bin_path))

    def test_check_names_a_failed_fact_read_as_its_own_cause(self):
        # A failed seat-fact read used to print "agy CLI missing": the operator was sent after a binary
        # that was installed, and the reason `sc_source_facts` captured was dropped.
        got = self.launch("--check", "-m", "agy-test", env=dict(self.env, TEST_SEAT_PLAN_FAULT="1"))
        self.assertEqual(got.returncode, 4, got.stdout + got.stderr)
        self.assertIn("facts unreadable", got.stdout)
        self.assertIn("planted seat-fact read failure", got.stdout)
        self.assertNotIn("CLI missing", got.stdout)

    def test_an_exit_zero_fact_block_missing_a_required_assignment_takes_the_facts_error_route(self):
        # F11: a seat-fact read that exits 0 with a well-formed block missing SC_BIN is a producer mismatch. The
        # launcher must report it through its facts-error route, not abort on the unset variable the block never
        # assigned (or consume a value inherited from elsewhere). The failing-tool arm of the same route is
        # the case above; `sc_source_facts`' own capture is `test_sidecar_common_start.py`'s.
        shim = self.work / "shim"
        shim.mkdir()
        script = shim / "python3"
        script.write_text('#!/bin/sh\ncase " $* " in\n'
                          '  *"agy_seat.py plan"*) printf "AG_SETTINGS_JSON=\'%s\'\\nAG_SERVERS=\'%s\'\\n'
                          'SC_TOOL_PROFILE=\'%s\'\\n" "{}" "" "{}"; exit 0 ;;\nesac\n'
                          'exec "' + sys.executable.replace("\\", "/") + '" "$@"\n', encoding="utf-8")
        script.chmod(0o755)
        path = str(shim).replace("\\", "/") + os.pathsep + self.env["PATH"]
        got = self.launch("--check", "-m", "agy-test", env=dict(self.env, PATH=path))
        self.assertEqual(got.returncode, 4, got.stdout + got.stderr)
        self.assertIn("facts unreadable", got.stdout)
        self.assertIn("no SC_BIN", got.stdout)
        self.assertNotIn("CLI missing", got.stdout)
        self.assertNotIn("unbound variable", got.stdout + got.stderr)

    def test_check_is_unavailable_signed_out_empty_or_without_the_id(self):
        for mode in ("signedout", "empty", "noid"):
            got = self.launch("--check", "-m", "agy-test", env=dict(self.env, TEST_AGY_MODELS=mode))
            self.assertNotEqual(got.returncode, 0, mode)
            self.assertIn("UNAVAILABLE", got.stdout, mode)
            if mode == "signedout":
                self.assertIn("run agy once", got.stdout)

    def test_a_kind_gets_only_the_mcp_servers_its_profile_lists(self):
        # guards/tool_profiles.json: author lists semantic-search and ai-worker, not git; a write kind
        # resolves its Edit/Write built-ins too.
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": MCP_LOGIN, "SC_WORKDIR": MCP_REPO}):
            profile, _spec, _keys = tool_profiles.resolve_kind("author", route="launcher")
        self.assertIn("semantic-search", profile["mcpServers"])
        self.assertNotIn("git", profile["mcpServers"])
        self.assertIn("Edit", profile["builtins"])
        self.assertIn("Write", profile["builtins"])
        facts = agy_seat.plan(native(self.bin), resolved=",".join(profile["builtins"]),
                              disallowed=",".join(profile["denyTools"]), profile=profile)
        allow = json.loads(facts["AG_SETTINGS_JSON"])["permissions"]["allow"]
        self.assertIn("mcp(semantic-search/*)", allow)
        self.assertNotIn("mcp(git/*)", allow)
        self.assertEqual(facts["AG_SERVERS"], "semantic-search")

    def test_a_project_root_gets_the_bridged_agents_workspace(self):
        # A checkout of this project gets the `.agents/` workspace whose SessionStart and Stop hooks run
        # the bridge; a root that is not a checkout of this project is skipped.
        hooks = json.loads(agy_workspace.hooks(str(ROOT))["hooks.json"])
        for event in ("SessionStart", "Stop"):
            entries = [h["command"] for group in hooks.values() for h in group.get(event, [])]
            self.assertEqual(len(entries), 1, (event, hooks))
            self.assertIn("agy_hook_bridge.py", entries[0])
            self.assertTrue(entries[0].endswith(event), entries[0])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = agy_workspace.main(["write", "--root", str(self.cell)])
        self.assertEqual(rc, 0)
        self.assertTrue(out.getvalue().startswith("skipped"), out.getvalue())
        self.assertFalse((self.cell / ".agents").exists())

    def test_a_schema_outside_the_subset_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            json_schema_lite.check_schema({"type": "object", "anyOf": [{"required": ["a"]}]})
        self.assertIn("anyOf", str(caught.exception))

    def test_a_schema_outside_the_subset_is_refused_before_spawning(self):
        schema = self.work / "schema.json"
        schema.write_text(json.dumps({"type": "object", "anyOf": [{"required": ["a"]}]}), encoding="utf-8")
        got, _record = self.run_job(extra=("-S", native(schema)))
        self.assertEqual(got.returncode, 2, got.stderr[-600:])
        self.assertIn("anyOf", got.stderr)
        self.assertEqual([c for c in self.calls() if c["argv"][:1] != ["models"]], [])

    def test_parse_names_the_terminal_error_step_end(self):
        stream = (FIX / "error_stall.jsonl").read_text(encoding="utf-8")
        envelope = agy_seat.parse(stream, "agy-test-model", agy_seat.ERRORED_RC,
                                  agy_seat.allowed(["Read"]), [str(self.cell)])
        self.assertEqual(envelope["stop_reason"], "terminal-error-step")
        self.assertTrue(envelope["is_error"])

    def test_a_scout_run_in_the_own_checkout_records_the_run_and_bridges_its_session(self):
        # One launch proves the record, the process census, the rail, the own checkout cwd, the bridge
        # (no guards repeated on stdin), the extra folders, the declared runs, the exported kind and the
        # login audit. Each fact used to be its own process (bin, granted, servers, settings, allowed),
        # and the registry row was resolved twice more for the transport and the served id.
        extra = [self.work / "extra_a", self.work / "extra_b"]
        for folder in extra:
            folder.mkdir()
        env = dict(self.env, SC_JOB_RUNS='["/codify"]', CLAUDE_CODE_SIDECAR_RUNS='["/autolearn"]')
        got, record = self.run_job(kind="scout", env=env,
                                   extra=("-a", native(extra[0]), "-a", native(extra[1])), workdir=ROOT)
        self.assertEqual(got.returncode, 0, got.stdout[-800:] + got.stderr[-1500:])
        calls = self.starts()
        seat = [c[1] for c in calls if c[0] == "agy_seat.py"]
        self.assertEqual(seat.count("plan"), 1, seat)
        self.assertEqual([s for s in seat if s in ("bin", "granted", "servers", "settings", "allowed")], [], seat)
        self.assertEqual((seat.count("run"), seat.count("parse")), (1, 1), seat)
        plan = next(c for c in calls if c[0] == "agy_seat.py" and c[1] == "plan")
        self.assertIn("--profile", plan)
        self.assertIn("--resolved", plan)
        registry = [c[1] for c in calls if c[0] == "model_registry.py"]
        self.assertEqual(registry.count("launch-fields"), 1, registry)
        self.assertNotIn("resolve", registry, registry)
        data = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(data["servedModel"], "agy-test-model")
        self.assertGreater((data.get("inputTokens") or 0) + (data.get("outputTokens") or 0), 0)
        run = [c for c in self.calls() if c["argv"][:1] != ["models"]][-1]
        self.assertIn("You run UNATTENDED", run["stdin"])
        self.assertIn("Report the first line", run["stdin"])
        self.assertNotIn("[delegate rails", run["stdin"])
        self.assertEqual(run["kind"], "scout")
        self.assertEqual(run["runs"], '["/codify"]')
        argv = run["argv"]
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        self.assertIn("--disable-slash-commands", argv)
        self.assertIn("--settings", argv)
        self.assertEqual(Path(run["cwd"]).resolve(), ROOT.resolve())
        given = [Path(argv[i + 1]).resolve() for i, a in enumerate(argv) if a == "--add-dir"]
        self.assertEqual(given, [f.resolve() for f in extra])
        self.assertFalse(self.opens.exists() and self.opens.read_text().strip(),
                         self.opens.read_text() if self.opens.exists() else "")
        self.assertTrue(self.sentinel.exists())
        models = [c for c in self.calls() if c["argv"][:1] == ["models"]]
        self.assertTrue(models and models[0]["home"] == str(self.home), models)

    def test_the_agy_child_does_not_inherit_the_callers_launcher_inputs(self):
        # The agy child runs the job's Bash and the project hooks: a caller's CLAUDE_*, ANTHROPIC_* and SC_* inputs
        # must not reach it (a nested launch would re-read them as its own), while the launcher's own output and the
        # tags its processes carry for tools/reap.py stay.
        dropped = ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
                   "SC_JOB_RUNS", "SC_JOB_WRITES", "SC_WORK_KEY", "SC_STALL_SEC", "SC_COMPARISON")
        kept = ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_SIDECAR_KIND", "CLAUDE_CODE_SIDECAR_RUNS",
                "CLAUDE_CODE_SIDECAR_PROMPT_FILE", "CLAUDE_CODE_SIDECAR_LABEL",
                "SIDECAR_PARENT_SESSION_ID", "SIDECAR_FANOUT_ID", "SC_LABEL", "CLAUDE_CODE_TRANSPORT")
        env = dict(self.env)  # CLAUDE_CONFIG_DIR keeps the planted MCP login the launcher's profile read needs
        for k in list(env):
            if k.startswith(("CLAUDE", "ANTHROPIC", "SC_")) and k != "CLAUDE_CONFIG_DIR":
                env.pop(k)
            elif k in ("SIDECAR_LAUNCH_ID", "SIDECAR_SEAT_LAUNCH_ID", "SIDECAR_PARENT_SESSION_ID",
                       "SIDECAR_FANOUT_ID"):
                env.pop(k)
        env.update(CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_SESSION_ID="parent-sid", CLAUDE_CODE_TRANSPORT="anthropic",
                   ANTHROPIC_API_KEY="<planted-key>", ANTHROPIC_BASE_URL="https://planted.invalid",
                   SC_JOB_RUNS='["/codify"]', SC_JOB_WRITES='["/declared.md"]', SC_WORK_KEY="k",
                   SC_STALL_SEC="12", SC_COMPARISON="1", SC_LABEL="job-a", SIDECAR_FANOUT_ID="fan-planted",
                   SIDECAR_DISPATCH_OWNER="antigravity-scrub-proof", TEST_AGY_ENV_PROBE=",".join(dropped + kept))
        got, _record = self.run_job(kind="scout", env=env, extra=("-l", "job-a"))
        self.assertEqual(got.returncode, 0, got.stdout[-800:] + got.stderr[-1500:])
        run = [c for c in self.calls() if c["argv"][:1] != ["models"]][-1]
        seen = run["env"]
        self.assertEqual({name: seen[name] for name in dropped}, {name: None for name in dropped})
        self.assertEqual(seen["CLAUDE_CODE_SIDECAR"], "antigravity")
        self.assertEqual(seen["CLAUDE_CODE_TRANSPORT"], "antigravity")  # hooks the bridge runs read the seat's route
        self.assertEqual(seen["CLAUDE_CODE_SIDECAR_KIND"], "scout")
        self.assertEqual(seen["CLAUDE_CODE_SIDECAR_RUNS"], '["/codify"]')
        self.assertEqual(os.path.normcase(os.path.abspath(str(seen["CLAUDE_CODE_SIDECAR_PROMPT_FILE"]))),
                         os.path.normcase(os.path.abspath(str(self.brief))))
        self.assertEqual(seen["CLAUDE_CODE_SIDECAR_LABEL"], "job-a")
        self.assertEqual(seen["SIDECAR_PARENT_SESSION_ID"], "parent-sid")
        self.assertEqual(seen["SIDECAR_FANOUT_ID"], "fan-planted")
        self.assertEqual(seen["SC_LABEL"], "job-a")

    def test_a_hookless_full_disclosure_run_carries_its_guards_and_the_launcher_chain_on_stdin(self):
        # A root with no `.agents` workspace gets the guards on stdin; with no local CLAUDE.md it falls back
        # to the launcher's `.claude/` chain, loading CLAUDE.md and all @-imports. A job declaring no runs
        # inherits the parent's declaration as none.
        env = dict(self.env, CLAUDE_CODE_SIDECAR_RUNS='["/autolearn"]')
        env.pop("SC_JOB_RUNS", None)  # a job declaring none inherits the parent's declaration as none
        got, _record = self.run_job(kind="judge", env=env)
        self.assertEqual(got.returncode, 0, got.stderr[-800:])
        run = [c for c in self.calls() if c["argv"][:1] != ["models"]][-1]
        self.assertIn("[delegate rails", run["stdin"])
        self.assertEqual(run["kind"], "judge")
        self.assertEqual(run["runs"], "")
        claude = ROOT / ".claude"
        root_text = (claude / "CLAUDE.md").read_text(encoding="utf-8")
        imports = [line[1:].strip() for line in root_text.splitlines() if line.startswith("@")]
        expected_chain = [root_text] + [(claude / rel).read_text(encoding="utf-8")
                                      for rel in imports if (claude / rel).is_file()]
        pos = -1
        for chunk in expected_chain:
            nxt = run["stdin"].find(chunk, pos + 1)
            self.assertNotEqual(nxt, -1, "missing or out-of-order chain file in stdin")
            pos = nxt

    def test_full_disclosure_on_another_root_loads_whole_claude_chain_with_imports(self):
        # Another root with its own .claude/CLAUDE.md (without CLAUDE.core.md so agy_workspace skips it)
        # loads its own whole chain with @ expansion, including nested and subdirectory imports.
        other = self.work / "other_root"
        (other / ".claude" / "sub").mkdir(parents=True)
        (other / ".claude" / "CLAUDE.md").write_text("@layer_one.md\n@sub/layer_two.md\n# OTHER-ROOT-MAIN\n",
                                                     encoding="utf-8", newline="\n")
        (other / ".claude" / "layer_one.md").write_text("@nested_leaf.md\nOTHER-LAYER-ONE\n",
                                                        encoding="utf-8", newline="\n")
        (other / ".claude" / "nested_leaf.md").write_text("OTHER-NESTED-LEAF\n",
                                                          encoding="utf-8", newline="\n")
        (other / ".claude" / "sub" / "layer_two.md").write_text("OTHER-LAYER-TWO\n",
                                                                encoding="utf-8", newline="\n")
        got2, _record2 = self.run_job(kind="judge", workdir=other)
        self.assertEqual(got2.returncode, 0, got2.stderr[-800:])
        run2 = [c for c in self.calls() if c["argv"][:1] != ["models"]][-1]
        pos = -1
        for marker in ("# OTHER-ROOT-MAIN", "OTHER-LAYER-ONE", "OTHER-NESTED-LEAF", "OTHER-LAYER-TWO"):
            nxt = run2["stdin"].find(marker, pos + 1)
            self.assertNotEqual(nxt, -1, f"missing or out-of-order {marker} in stdin")
            pos = nxt
        self.assertNotIn("Development Guidelines", run2["stdin"])

        # Non-full disclosure on another root loads no CLAUDE chain.
        got3, _record3 = self.run_job(kind="arm", extra=("-D", "pointer", "-t", "Read,Glob,Grep"), workdir=other)
        self.assertEqual(got3.returncode, 0, got3.stderr[-800:])
        run3 = [c for c in self.calls() if c["argv"][:1] != ["models"]][-1]
        self.assertNotIn("OTHER-ROOT-MAIN", run3["stdin"])

    def test_an_ungoverned_tool_stops_the_run_and_exits_nonzero(self):
        linger_marker = self.work / "agy_lingered"
        got, _record = self.run_job(env=dict(self.env, TEST_AGY_STREAM=str(FIX / "deny_probe.jsonl"),
                                             TEST_AGY_LINGER="120", TEST_AGY_LINGERED=str(linger_marker)))
        self.assertNotEqual(got.returncode, 0)
        self.assertFalse(linger_marker.exists(), "agy ran to its own exit; the launch did not stop it")
        self.assertIn("schedule", got.stderr)

    def test_a_quota_refusal_exits_10_and_marks_the_plan_until_its_reset(self):
        # The observed refusal: agy exits 3 with "Third-party quota reached ... Resets in
        # 95h34m36s". Contract code 3 means credential missing; this is a usage limit, and it must
        # stop launches on the plan until that reset.
        before = int(time.time())
        stream = self.work / "quota.stream"
        got, record = self.run_job(extra=("-P", native(stream)),
                                   env=dict(self.env, TEST_AGY_STREAM=str(FIX / "quota_refusal.jsonl"),
                                            TEST_AGY_EXIT="3"))
        after = int(time.time()) + 1
        self.assertEqual(got.returncode, 10, got.stdout[-800:] + got.stderr[-1500:])
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["exitCode"], 10)
        marker_path = self.work / "exhausted" / "antigravity.json"
        self.assertTrue(marker_path.exists(), got.stderr[-1200:])
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        # The reset is read during the run, so it lies between the run's start and end plus the stated span.
        span = 95 * 3600 + 34 * 60 + 36
        self.assertTrue(before + span <= marker["resetsAt"] <= after + span, (before, after, marker))
        self.assertEqual(marker["expiresAt"], marker["resetsAt"])
        # One terminal result on the progress stream: the synthetic usage-limit line is written once.
        lines = [line for line in stream.read_text(encoding="utf-8").splitlines() if line.strip()]
        limit_results = [line for line in lines if '"provider_usage_limit"' in line]
        self.assertEqual(len(limit_results), 1, lines[-4:])

    def test_a_child_status_is_not_a_launcher_code(self):
        # Any child status other than 0/1 is reported as this launcher's own child-failure code 1;
        # passing agy's 3 through made the fan-out label a plain child failure "credential missing".
        got, record = self.run_job(env=dict(self.env, TEST_AGY_EXIT="3"))
        self.assertEqual(got.returncode, 1, got.stdout[-800:] + got.stderr[-1500:])
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["exitCode"], 1)

    def test_a_terminal_error_step_ends_the_launch_when_agy_then_stays_silent(self):
        # Captured 2026-11-28 (wl-stall): the stream ended with an error_message step, agy went silent,
        # and the launch waited 88 minutes with no record. The error step is the agent's own end; the
        # marker the stub writes only after its whole linger proves the launch did not wait it out.
        linger_marker = self.work / "agy_lingered"
        got, record = self.run_job(env=dict(self.env, TEST_AGY_STREAM=str(FIX / "error_stall.jsonl"),
                                           TEST_AGY_LINGER="60", TEST_AGY_LINGERED=str(linger_marker),
                                           SIDECAR_RESULT_GRACE_SEC="2"))
        self.assertNotEqual(got.returncode, 0, got.stdout[-800:] + got.stderr[-1500:])
        self.assertTrue(record.exists(), got.stderr[-1500:])
        self.assertFalse(linger_marker.exists(), "agy ran to its own exit; the launch did not end at the error step")
        data = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(data["stopReason"], "terminal-error-step")
        self.assertEqual(data["exitCode"], 1)

    def test_resume_is_refused(self):
        got = self.launch("-m", "agy-test", "-r", "abc", "-G", "scout")
        self.assertEqual(got.returncode, 2)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
