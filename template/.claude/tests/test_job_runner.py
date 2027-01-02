"""The Claude client routes' one runner (tools/job_runner.py, job_call.py, job_proxy.py): what each route's child and
proxy are given, which launches are refused and with which exit code, how a run ends, and what it leaves beside its
record.

The decision cases run in process with stand-ins for the `claude` program, the proxies and the GPU wrapper: each saves
what it was started with. The registry, logins, key file, capacity cache and home are planted. Real processes start
only where the process is the decision: a child of the real runner, a proxy whose runner is killed, and a
hold whose pipe closes. No network, no paid call."""
import contextlib
import functools
import http.server
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[0] / "tools"), str(HERE.parents[0] / "scripts")]
from _capacity_fixtures import write_capacity_cache  # noqa: E402
from _sidecar_launch import launch_env, write_stub  # noqa: E402
import adaptation  # noqa: E402
import agy_seat  # noqa: E402
import job_call  # noqa: E402
import launch_scan  # noqa: E402
import job_proxy  # noqa: E402
from job_proxy import ccp_probe  # noqa: E402
import job_runner  # noqa: E402
import job_state  # noqa: E402
import machine_slots  # noqa: E402
import model_registry  # noqa: E402
import provider_capacity  # noqa: E402
import reap  # noqa: E402
import text_only_shim  # noqa: E402
import tool_profiles  # noqa: E402

ROOT = HERE.parents[1]
needs_bench = unittest.skipUnless(adaptation.plugin_roots(ROOT / ".claude").get("bench", ROOT / "absent").is_dir(),
                                  "the `arm` kind belongs to the bench plugin, which this machine does not have")
BASE, SECOND = "anthropic", "anthropic-secondary"
CONSOLE, CONSOLE_SECOND = "anthropic-console", "anthropic-console-secondary"
KEYED, GO = "deepseek", "go"
CODEX, LOCAL = "codex", "local"
GOOGLE = "antigravity"
AGY_STREAMS = HERE / "fixtures" / "agy"
KEYS = {name: "sk-planted-" + name.lower().replace("_", "-") for name in (
    "ANTHROPIC_CONSOLE_KEY_PRIMARY", "ANTHROPIC_CONSOLE_KEY_SECONDARY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY")}
SESSION = "00000000-0000-4000-8000-000000000001"
OFF_PEAK, ON_PEAK = "2026-10-18T12:00:00Z", "2026-10-19T02:00:00Z"
NO_MCP = "-mcp:semantic-search"
LEAKS = {"ANTHROPIC_API_KEY": "leak-key", "ANTHROPIC_BASE_URL": "https://leak.invalid", "ANTHROPIC_AUTH_TOKEN": "leak-tok",
         "ANTHROPIC_CONSOLE_KEY_LEAK": "leak-console", "CLAUDE_CODE_ENTRYPOINT": "claude-desktop",
         "CLAUDE_CODE_TRANSPORT": "leak-route", "SC_COMPARISON": "leak-input", "SC_JOB_RUNS": '["pytest a"]',
         "SC_JOB_WRITES": '["leak-write"]', "REAP_JOB_ID": "leak-job",
         "CLAUDE_CODE_BRIDGE_SESSION_ID": "session_dispatcher"}


def result(**more):
    return {"type": "result", "subtype": "success", "is_error": False, "result": "OK", "session_id": SESSION,
            "num_turns": 1, "usage": {"input_tokens": 9000, "output_tokens": 900, "cache_read_input_tokens": 0,
                                      "cache_creation_input_tokens": 0},
            "modelUsage": {"<served>": {"inputTokens": 9000, "outputTokens": 900, "cacheReadInputTokens": 0,
                                        "cacheCreationInputTokens": 0, "canonicalModel": "<served>"}}, **more}


SAID = {"type": "assistant", "session_id": SESSION, "message": {
    "id": "m1", "role": "assistant", "model": "<served>", "content": [{"type": "text", "text": "hi"}],
    "usage": {"input_tokens": 9000, "output_tokens": 900, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0}}}
OK = ([SAID, result()], 0)
COMPACTED = ([{"type": "system", "subtype": "compact_boundary", "session_id": SESSION},
              result(result="<analysis>x</analysis><summary>y</summary>")], 0)
LIMITED = ([SAID, result(is_error=True, api_error_status=429,
                         result="API Error: Request rejected (429) · The usage limit has been reached")], 1)
UNAUTHORIZED = ([result(is_error=True, api_error_status=401, result="Failed to authenticate. API Error: 401")], 1)
BROKE = ([result(is_error=True, result="Credit balance is too low")], 1)
FAILED = ([result(is_error=True, result="boom")], 7)
QUOTED = ([result(result="Failed to authenticate is what the log says")], 7)  # a job's own words about a login
GIT_LINE = functools.lru_cache(None)(job_runner.git_line)  # this checkout's real answers, each read once
REAL_POPEN = subprocess.Popen
NEVER = None  # a child with this for its exit code runs until the runner ends it


class Child:
    """Stands in for the `claude` process: the runner's loop meets its poll, wait and end."""
    script, started = [], []
    said_err, on_start = b"", None  # what a piped stderr holds; what a case starts under the child's environment

    def __init__(self, argv, stdin, stdout, cwd, env, stderr=None, **_):
        if stderr == subprocess.PIPE:
            self.stderr = io.BytesIO(Child.said_err)
        rows, code = Child.script[min(len(Child.started), len(Child.script) - 1)]
        appended = ""
        if "--append-system-prompt-file" in argv:
            appended = Path(argv[argv.index("--append-system-prompt-file") + 1]).read_text(encoding="utf-8")
        Child.started.append(SimpleNamespace(argv=argv, env=env, cwd=cwd, brief=stdin.read().decode(), at=self,
                                             appended=appended))
        served = argv[argv.index("--model") + 1].replace("[1m]", "")
        said = "".join(json.dumps(row) + "\n" for row in rows).replace("<served>", served).encode()
        if stdout == subprocess.PIPE:  # agy: the runner's follower reads the pipe
            self.stdout = io.BytesIO(said)
        else:
            stdout.write(said)
            stdout.flush()
        self.pid, self.returncode, self.killed = 0, code, False
        if Child.on_start:
            Child.on_start(env)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            time.sleep(min(timeout, 0.02))
            raise subprocess.TimeoutExpired("child", timeout)

    def end(self):
        if self.returncode is None:
            self.returncode, self.killed = 1, True


class Planted(unittest.TestCase):
    """The machine a launch reads, planted; `plant` puts back what a case changed."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="job_runner_"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.home = cls.tmp / "home"
        cls.keyfile = cls.home / "keys.cmd"
        (cls.home / ".claude").mkdir(parents=True)
        (cls.home / ".claude.json").write_text(json.dumps(
            {"mcpServers": {name: {"command": name} for name in ("semantic-search", "ai-worker")}}), encoding="utf-8")
        (cls.home / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        (cls.home / ".claude" / "ai_worker_model_guide.md").write_text("planted guide", encoding="utf-8")
        cls.data = json.loads(json.dumps(model_registry.load()))
        rows, today = cls.data["transports"], date.today()
        for plan in ("anthropic-secondary", "anthropic-console", "anthropic-console-secondary", "deepseek", "go",
                     "codex", "local", "opencode", "antigravity"):
            rows[plan]["status"] = {"state": "available"}
            if plan.startswith("anthropic"):
                rows[plan]["configDir"] = str(cls.tmp / plan)
            if rows[plan].get("credentialVar"):
                rows[plan]["credentialFile"] = str(cls.keyfile)
            if "console" in plan:
                rows[plan]["credit"] = {"cycleStart": str(today - timedelta(5)), "cycleEnd": str(today + timedelta(15)),
                                        "grantUSD": 200.0}
        cls.registry = cls.tmp / "external_models.json"
        cls.registry.write_text(json.dumps(cls.data), encoding="utf-8")
        served = [m for m in cls.data["models"] if m["transport"] == "go"]
        cls.go_model = next(m["alias"] for m in served if m.get("apiMode") == "messages" and "executor" in m.get("roles", []))
        cls.chat, cls.responses = (next(m["alias"] for m in served if m.get("apiMode") == mode
                                        and m.get("lifecycle") == "current") for mode in ("chat", "responses"))

    def setUp(self):
        self.plant()

    def plant(self):
        self.dir = Path(tempfile.mkdtemp(dir=self.tmp))
        for login in (self.home / ".claude", self.tmp / "anthropic-secondary"):
            login.mkdir(exist_ok=True)
            (login / ".credentials.json").write_text("{}", encoding="utf-8")
        self.keyfile.write_bytes("".join('set %s="%s"\r\n' % pair for pair in KEYS.items()).encode())
        for name in ("sidecar-exhausted", "sidecar_ledger.jsonl", "console_credit_exhausted.json"):
            path = self.home / ".claude" / name
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        self.cache = self.dir / "capacity.json"
        write_capacity_cache(str(self.cache), self.data)
        self.capacity("anthropic", band="On pace")
        self.brief = self.dir / "brief.md"
        self.brief.write_text("Do the planted work.\n", encoding="utf-8")
        self.record = self.dir / "r.json"
        self.env = launch_env(self.dir, HOME=str(self.home), USERPROFILE=str(self.home), TMP=str(self.dir),
                              HARNESS_MODEL_REGISTRY=str(self.registry), PROVIDER_CAPACITY_CACHE=str(self.cache),
                              HARNESS_SIDECAR_PREFLIGHT="0", SIDECAR_DISPATCH_OWNER="proof", SC_PRICE_AT=OFF_PEAK,
                              SIDECAR_WATCH_POLL_SEC="0", CLAUDE_BIN=sys.executable,
                              CLAUDE_CODE_SESSION_ID="00000000-0000-4000-8000-0000000000cc",
                              HARNESS_HOOK_STATE_DIR=str(self.dir / "state"), CLAUDE_PROJECT_DIR=str(ROOT))

    def capacity(self, plan, band=None, status=None, amount=None):
        """Change one plan's planted meter."""
        rows = json.loads(self.cache.read_text(encoding="utf-8"))
        row = rows[plan]
        if status:
            row["status"] = status
        if amount is not None:
            row["balance"]["amount"] = amount
        if row.get("quota"):
            if band:
                row["quota"].update(routingBand=band, dispatchBand=band)
            if status == "exhausted":
                row["quota"]["dispatchBand"] = "Exhausted"
            for window in row["quota"]["windows"]:
                window["dispatchFloorPercent"] = 90
                window.update({"band": band} if band else {}, **({"usedPercent": 100} if status == "exhausted" else {}))
        self.cache.write_text(json.dumps(rows), encoding="utf-8")

    def run_main(self, argv, script=(OK,), env=None, cpu=None, cached=False):
        """(exit code, stdout, stderr); the children it started are `Child.started`. `cached`: the planted meter answers
        where a spent plan's would be read live."""
        meter = (lambda plan, **_: provider_capacity.cached(plan)) if cached else provider_capacity.reading
        Child.script, Child.started = list(script), []
        self.addCleanup(setattr, Child, "said_err", b"")
        self.addCleanup(setattr, Child, "on_start", None)
        out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8") for _ in "oe")
        fake = SimpleNamespace(Popen=Child, TimeoutExpired=subprocess.TimeoutExpired, PIPE=subprocess.PIPE)
        with mock.patch.dict(os.environ, {**self.env, **(env or {})}, clear=True), \
                mock.patch.object(job_runner, "subprocess", fake), \
                mock.patch.object(job_runner, "end_child", Child.end), \
                mock.patch.object(job_runner, "end_seat"), \
                mock.patch.object(job_runner, "git_line", GIT_LINE), \
                mock.patch.object(job_runner.Busy, "read", lambda _self: cpu() if cpu else None), \
                mock.patch.object(provider_capacity, "reading", meter), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = job_runner.main(argv)
            out.flush()
            err.flush()
        return code, out.buffer.getvalue().decode("utf-8"), err.buffer.getvalue().decode("utf-8")

    def launch(self, launcher=BASE, *flags, kind="author", model=None, **how):
        with mock.patch.dict(os.environ, self.env, clear=True):
            model = model or (self.go_model if launcher == GO else job_call.default_model(launcher))
        tools = ["-t", NO_MCP] if kind == "author" and "-t" not in flags else []
        return self.run_main([launcher, "-m", model, "-G", kind, "-l", "job", "-f", str(self.brief), "-R",
                              str(self.record), "-d", str(ROOT), *tools, *flags], **how)

    def running_job(self, **line):
        """A job another session runs now on this brief under this label: its index line and its record's journal."""
        record = self.dir / "theirs.record.json"
        Path(str(record) + ".journal.jsonl").write_text(json.dumps(
            {"ts": job_runner.utc_now(), "event": "started", "launchId": "L-theirs", "pid": os.getpid(),
             "winpid": os.getpid()}) + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=True):
            job_state.append("00000000-0000-4000-8000-0000000000ee", {
                "open": "run", "id": "L-theirs#1", "launch": "L-theirs", "record": str(record), "label": "job",
                "brief": str(self.brief), **line})

    def beside(self, suffix):
        path = Path(str(self.record) + suffix)
        return path.read_text(encoding="utf-8") if path.exists() else None

    def events(self):
        return [json.loads(line)["event"] for line in (self.beside(".journal.jsonl") or "").splitlines()]

    def ledger(self):
        path = self.home / ".claude" / "sidecar_ledger.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class Given(Planted):
    """What a route's child is started with."""

    def test_each_route_gives_its_child_its_own_payer_and_nothing_of_the_callers(self):
        login = {"ANTHROPIC_BASE_URL": None, "ANTHROPIC_AUTH_TOKEN": None, "CLAUDE_CODE_PROMPT_CACHE_TTL": "5m",
                 "BASH_DEFAULT_TIMEOUT_MS": "270000"}
        rows = self.data["transports"]
        for launcher, plan, want in (
                (BASE, "anthropic", dict(login, ANTHROPIC_API_KEY="", CLAUDE_CONFIG_DIR=None)),
                (SECOND, "anthropic-secondary",
                 dict(login, ANTHROPIC_API_KEY="", CLAUDE_CONFIG_DIR=str(self.tmp / "anthropic-secondary"))),
                (CONSOLE, "anthropic-console",
                 dict(login, ANTHROPIC_API_KEY=KEYS["ANTHROPIC_CONSOLE_KEY_PRIMARY"],
                      CLAUDE_CONFIG_DIR=str(self.tmp / "anthropic-console"))),
                (CONSOLE_SECOND, "anthropic-console-secondary",
                 dict(login, ANTHROPIC_API_KEY=KEYS["ANTHROPIC_CONSOLE_KEY_SECONDARY"],
                      CLAUDE_CONFIG_DIR=str(self.tmp / "anthropic-console-secondary"))),
                (KEYED, "deepseek",
                 {"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": KEYS["DEEPSEEK_API_KEY"], "CLAUDE_CONFIG_DIR": None,
                  "ANTHROPIC_BASE_URL": rows["deepseek"]["baseUrl"], "CLAUDE_CODE_PROMPT_CACHE_TTL": None}),
                (GO, "go",
                 {"ANTHROPIC_API_KEY": KEYS["OPENCODE_API_KEY"], "ANTHROPIC_AUTH_TOKEN": "", "CLAUDE_CONFIG_DIR": None,
                  "ANTHROPIC_BASE_URL": rows["go"]["baseUrl"].removesuffix("/v1")})):
            with self.subTest(plan=plan):
                self.plant()
                code, out, err = self.launch(launcher, env=LEAKS)
                self.assertEqual((code, len(Child.started)), (0, 1), err)
                child = Child.started[0]
                want = dict(want, CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_CODE_TRANSPORT=plan, CLAUDE_CODE_SIDECAR=plan,
                            CLAUDE_CODE_SIDECAR_RUNS=LEAKS["SC_JOB_RUNS"], CLAUDE_CODE_SIDECAR_KIND="author",
                            CLAUDE_CODE_SIDECAR_LABEL="job")
                self.assertEqual({name: child.env.get(name) for name in want}, want)
                self.assertEqual(child.env.get("SIDECAR_PARENT_BRIDGE_ID"), "session_dispatcher")  # its commits name it
                self.assertNotIn("CLAUDE_CODE_BRIDGE_SESSION_ID", child.env)
                self.assertFalse([n for n, v in child.env.items() if "leak" in v or n.startswith("ANTHROPIC_CONSOLE_")
                                  or n.startswith("SC_") and n != "SC_LABEL"])
                self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["transport"], plan)
                shown = "".join([*child.argv, out, err, json.dumps(self.ledger()),
                                 *(p.read_text(encoding="utf-8", errors="replace")
                                   for p in self.dir.glob("r.json*"))])
                self.assertFalse([name for name, key in KEYS.items() if key in shown], "a key left its child's environment")

    def test_a_childs_commits_name_the_session_that_launched_the_first_job(self):
        own = "00000000-0000-4000-8000-0000000000cc"  # Planted's CLAUDE_CODE_SESSION_ID
        for label, env, want in (
                ("a session with no remote link", {}, own),
                ("a job another job launched", {"SIDECAR_PARENT_BRIDGE_ID": "root-session"}, "root-session")):
            with self.subTest(label):
                self.plant()
                code, _, err = self.launch(BASE, env=env)
                self.assertEqual((code, len(Child.started)), (0, 1), err)
                self.assertEqual(Child.started[0].env.get("SIDECAR_PARENT_BRIDGE_ID"), want)

    def test_the_launch_settings_stay_with_the_launch(self):
        settings = {"SIDECAR_REVIEW_CLAIM": "claim", "SIDECAR_TIMEOUT": "900", "SIDECAR_STALL_SEC": "901",
                    "SIDECAR_MAX_OUTPUT_TOKENS": "4000", "SIDECAR_CACHE_TTL": "5m"}
        code, _, err = self.launch(BASE, "-K", "300000", env=settings)
        self.assertEqual(code, 0, err)
        leaked = [k for k in [*settings, "SIDECAR_COMPACT_AT_TOKENS"] if k in Child.started[0].env]
        self.assertEqual(leaked, [])

    def test_the_callers_background_wait_ceiling_passes_the_scrub(self):
        code, _, err = self.launch(BASE, env={"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"})
        self.assertEqual((code, Child.started[0].env.get("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS")), (0, "0"), err)

    def test_a_route_with_its_own_address_declares_its_window(self):
        """The client assumes 200,000 tokens for an id it does not know."""
        self.launch(KEYED)
        with mock.patch.dict(os.environ, self.env, clear=True):
            window = model_registry.launch_facts(job_call.default_model(KEYED), plan="deepseek")["SC_WINDOW_DEFAULT"]
        self.assertEqual(Child.started[0].env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], str(window))

    def test_the_command_says_what_the_flags_ask(self):
        schema = self.dir / "s.json"
        schema.write_text('{"type":"object"}\n', encoding="utf-8")
        for flags, want in (
                (["-n", "5"], ["--max-turns", "5"]), (["-r", SESSION], ["--resume", SESSION]),
                (["-p", "plan"], ["--permission-mode", "plan"]),
                (["-S", str(schema)], ["--json-schema", '{"type":"object"}']),
                (["-a", str(self.dir)], ["--add-dir", str(self.dir)]), (["-N"], ["--no-session-persistence"]),
                (["-x", "WebFetch"], ["--disallowedTools", "WebFetch"])):
            with self.subTest(flags=flags):
                self.plant()
                code, _, err = self.launch(BASE, *flags)
                self.assertEqual(code, 0, err)
                argv = Child.started[0].argv
                self.assertTrue(any(argv[i:i + len(want)] == want for i in range(len(argv))), argv)

    def test_the_child_has_the_kinds_tools_and_servers_and_no_others(self):
        kinds = json.loads((ROOT / ".claude/guards/tool_profiles.json").read_text(encoding="utf-8"))["kinds"]
        self.launch(BASE, "-t", "-mcp:semantic-search,-mcp:git,+mcp:ai-worker", kind="scout")
        argv = Child.started[0].argv
        value = lambda flag: argv[argv.index(flag) + 1]  # noqa: E731
        self.assertEqual(set(value("--tools").split(",")) - {"ToolSearch"}, set(kinds["scout"]["builtins"]))
        self.assertEqual(list(json.loads(value("--mcp-config"))["mcpServers"]), ["ai-worker"])
        self.assertIn("--strict-mcp-config", argv)
        self.assertTrue(set(kinds["scout"]["denyTools"]) < set(value("--disallowedTools").split(",")))

    def test_a_long_brief_travels_on_stdin(self):
        """Windows caps a command line near 32 KB."""
        self.brief.write_text("x" * 40000, encoding="utf-8")
        self.launch(BASE)
        self.assertIn("x" * 40000, Child.started[0].brief)
        self.assertFalse([arg for arg in Child.started[0].argv if "x" * 100 in arg])

    def test_the_output_cap_is_the_registrys_unless_the_caller_gives_a_number(self):
        self.launch(BASE)
        listed = Child.started[0].env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"]
        for asked, want in (("777", "777"), ("12k", listed), ("0", listed)):
            with self.subTest(asked=asked):
                self.plant()
                self.launch(BASE, env={"SIDECAR_MAX_OUTPUT_TOKENS": asked})
                self.assertEqual(Child.started[0].env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], want)

    def test_the_kind_sets_the_cache_life_and_the_caller_can_override_it(self):
        for kind, env, want in (("gate", {}, ("1h", "600000")), ("author", {}, ("5m", "270000")),
                                ("author", {"SIDECAR_CACHE_TTL": "1h"}, ("1h", "600000"))):
            with self.subTest(kind=kind, env=env):
                self.plant()
                code, _, err = self.launch(BASE, kind=kind, env=env)
                self.assertEqual(code, 0, err)
                child = Child.started[0].env
                self.assertEqual((child["CLAUDE_CODE_PROMPT_CACHE_TTL"], child["BASH_DEFAULT_TIMEOUT_MS"]), want)

    @needs_bench
    def test_an_isolated_job_carries_its_guards_and_runs_outside_the_checkout(self):
        """`bare` runs no hooks, so its rails ride in the appended text; `full` loads them in the checkout."""
        self.launch(BASE, "-D", "bare", "-t", "Read", kind="arm")
        bare = Child.started[0]
        self.plant()
        self.launch(BASE)
        full = Child.started[0]
        self.assertGreater(len(bare.appended), len(full.appended))
        self.assertFalse(Path(bare.cwd).exists(), "the empty folder goes with the run")
        self.assertEqual((Path(bare.cwd) == ROOT, Path(full.cwd)), (False, ROOT))

    def test_the_settings_carry_the_brief_across_a_compaction(self):
        self.launch(BASE)
        argv = Child.started[0].argv
        hooks = json.loads(argv[argv.index("--settings") + 1])["hooks"]
        self.assertIn("sidecar_recompact_reprompt.py", json.dumps(hooks["PreCompact"]))

    def test_a_compact_point_reaches_the_child_and_the_record(self):
        model = next(m["alias"] for m in self.data["models"] if m["transport"] == "anthropic"
                     and m.get("lifecycle") == "current" and (m.get("limits") or {}).get("contextTokens") == 1000000)
        code, _, err = self.launch(SECOND, "-K", "300000", model=model)
        self.assertEqual(code, 0, err)
        window = int(Child.started[0].env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"])
        self.assertGreater(window, 300000)
        self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["contextOverride"], window)

    def test_a_second_login_is_synced_and_a_key_plan_gets_no_login(self):
        import sync_plan_config
        for launcher, plan in ((SECOND, "anthropic-secondary"), (CONSOLE, "anthropic-console")):
            with self.subTest(plan=plan), mock.patch.object(sync_plan_config, "main",
                                                            wraps=sync_plan_config.main) as sync:
                self.plant()
                self.launch(launcher)
                self.assertIn("--files-only", sync.call_args.args[0], "a plugin update would hit a running sibling")
                folder = self.tmp / plan
                self.assertEqual((folder / "ai_worker_model_guide.md").read_text(encoding="utf-8"), "planted guide")
                self.assertEqual((folder / ".credentials.json").exists(), plan == "anthropic-secondary")

    def test_a_credit_plan_writes_the_one_ledger_its_balance_is_read_from(self):
        other = self.dir / "other.jsonl"
        self.launch(CONSOLE, "-L", str(other), env={"SIDECAR_LEDGER_PATH": str(other)})
        self.assertEqual((other.exists(), self.ledger()[-1]["transport"]), (False, "anthropic-console"))
        self.plant()
        other = self.dir / "other.jsonl"
        self.launch(BASE, "-L", str(other))
        self.assertTrue(other.exists(), "a login plan's -L is the caller's")


class Refused(Planted):
    """A refused launch starts no child, exits with its code and still ends its record and its ledger row."""

    def test_each_refusal_has_its_exit_code(self):
        def marked():
            folder, now = self.home / ".claude" / "sidecar-exhausted", int(time.time())
            folder.mkdir()
            (folder / "anthropic-secondary.json").write_text(json.dumps(
                {"schemaVersion": 1, "transport": "anthropic-secondary", "writtenAt": now + 500, "expiresAt": now + 9000,
                 "resetsAt": now + 9000}), encoding="utf-8")

        suspended = str(self.tmp / "suspended.json")
        rows = json.loads(json.dumps(self.data))
        rows["transports"]["deepseek"]["status"] = {"state": "unavailable", "since": "2026-01-01", "reason": "planted"}
        Path(suspended).write_text(json.dumps(rows), encoding="utf-8")

        def paid():
            self.assertEqual(self.launch(BASE)[0], 0)
            self.record = self.dir / "again.json"

        for name, code, plant, launcher, flags, how in (
                ("a flag nobody knows", 2, None, BASE, ["--bogus"], {}),
                ("a kind nobody knows", 2, None, BASE, [], {"kind": "nokind"}),
                ("a model nobody knows", 2, None, BASE, [], {"model": "nope"}),
                ("a tier nobody knows", 2, None, BASE, ["-Q", "bogus"], {}),
                ("another route's model", 2, None, KEYED, [], {"model": self.go_model}),
                ("an unserved effort", 2, None, KEYED, ["-e", "medium"], {}),
                ("an effort the row's evidence calls wasted", 2, None, BASE, ["-e", "max"], {}),
                ("a suspended route", 7, None, KEYED, ["-D", "bare", "-t", "Read"],
                 {"kind": "arm", "env": {"HARNESS_MODEL_REGISTRY": suspended}}),
                ("a disclosure the kind already sets", 2, None, BASE, ["-D", "bare"], {}),
                ("a tool the kind already has", 2, None, BASE, ["-t", "Read,Bash"], {}),
                ("a permission mode nobody knows", 2, None, BASE, ["-p", "nope"], {}),
                ("a pin basis nobody knows", 2, None, BASE, ["-Y", "x,y"], {}),
                ("a text record", 2, None, BASE, ["-o", "text"], {}),
                ("long context with no long price", 2, None, KEYED, ["-M"], {}),
                ("a compact point off Anthropic", 2, None, KEYED, ["-K", "300000"], {}),
                ("a cache life nobody knows", 2, None, BASE, [], {"env": {"SIDECAR_CACHE_TTL": "2h"}}),
                ("a missing brief", 2, lambda: self.brief.unlink(), BASE, [], {}),
                ("no login", 3, lambda: (self.tmp / "anthropic-secondary/.credentials.json").unlink(), SECOND, [], {}),
                ("no key file", 3, lambda: self.keyfile.unlink(), CONSOLE, [], {}),
                ("a placeholder key", 3, lambda: self.keyfile.write_text("set DEEPSEEK_API_KEY=your-key-here\n"), KEYED,
                 [], {}),
                ("a short balance", 6, lambda: self.capacity("deepseek", amount=0.25), KEYED, [], {}),
                ("a spent plan", 10, lambda: self.capacity("anthropic-secondary", status="exhausted"), SECOND, [],
                 {"cached": True}),
                ("a marked plan", 10, marked, SECOND, [], {}),
                ("peak price", 11, None, KEYED, [], {"env": {"SC_PRICE_AT": ON_PEAK}}),
                ("low memory", 12, None, BASE, [], {"env": {"LAUNCH_MIN_COMMIT_GIB": "99999"}}),
                ("the same job live", 13, self.running_job, BASE, [], {}),
                ("work already paid for", 15, paid, BASE, [], {})):
            with self.subTest(name):
                self.plant()
                if plant:
                    plant()
                got, _, err = self.launch(launcher, *flags, **how)
                self.assertEqual((got, Child.started), (code, []), err)
                self.assertEqual((self.beside(".exit").strip(), self.events()[-1]), (str(code), "ended"))
                row = self.ledger()[-1]
                self.assertEqual((row["outcome"], row["costUSD"]), ("ended-before-result", 0))
                self.assertEqual(row["transport"], {BASE: "anthropic", SECOND: "anthropic-secondary",
                                                    CONSOLE: "anthropic-console", KEYED: "deepseek"}[launcher])

    def test_a_refused_launch_leaves_an_earlier_runs_files(self):
        earlier = {".pid": "theirs launch=x pid=999999999\n", ".exit": "0\n", ".journal.jsonl": '{"event":"started"}\n'}
        for suffix, text in earlier.items():
            Path(str(self.record) + suffix).write_text(text, encoding="utf-8")
        self.record.write_text('{"exitCode": 0}', encoding="utf-8")
        self.running_job()
        code, _, err = self.launch(BASE)
        self.assertEqual((code, {s: self.beside(s) for s in earlier}, self.record.read_text(encoding="utf-8")),
                         (13, earlier, '{"exitCode": 0}'), err)

    def test_a_job_that_started_while_this_one_passed_its_gates_is_refused_when_it_registers(self):
        gate = job_runner.refuse_peak

        def late(job, say, check=False):
            gate(job, say, check)
            self.running_job()

        with mock.patch.object(job_runner, "refuse_peak", late):
            code, _, err = self.launch(BASE)
        self.assertEqual((code, Child.started), (13, []), err)

    def test_an_admitted_job_is_registered_with_what_its_readers_price_and_match(self):
        self.env.pop("SIDECAR_DISPATCH_OWNER")
        session = self.env["CLAUDE_CODE_SESSION_ID"]
        with mock.patch("launch_checks.launcher_launch", lambda *_: 0):
            code, _, err = self.launch(BASE, "-e", "medium")
        self.assertEqual(code, 0, err)
        with mock.patch.dict(os.environ, self.env, clear=True):
            line = job_state.book(session).lines[-1]
        self.assertEqual({name: line.get(name) for name in ("plan", "kind", "effort", "label", "brief")},
                         {"plan": "anthropic", "kind": "author", "effort": "medium", "label": "job",
                          "brief": str(self.brief)})

    def test_a_launch_nested_in_a_seat_takes_a_fresh_id_and_a_fanouts_assigned_id_stays(self):
        outer, assigned = str(uuid.uuid4()), str(uuid.uuid4())
        for given, kept in ((outer, False), (assigned, True)):
            with mock.patch.dict(os.environ, {"SIDECAR_LAUNCH_ID": given, "SIDECAR_SEAT_LAUNCH_ID": outer}):
                got = job_runner.new_launch_id()
            self.assertEqual((got == given, str(uuid.UUID(got)) == got), (kept, True))

    def test_a_record_path_a_live_run_holds_is_refused(self):
        line = "now launch=x %spid=%d\n" % ("winpid=%d " % os.getpid() if os.name == "nt" else "", os.getpid())
        Path(str(self.record) + ".pid").write_text(line, encoding="utf-8")
        code, _, err = self.launch(BASE)
        self.assertEqual((code, Child.started, self.beside(".pid"), self.beside(".exit")), (1, [], line, None), err)

    def test_an_admitted_launch_takes_a_finished_runs_path(self):
        Path(str(self.record) + ".pid").write_text("theirs launch=x pid=999999999\n", encoding="utf-8")
        Path(str(self.record) + ".exit").write_text("7\n", encoding="utf-8")
        code, _, err = self.launch(BASE)
        self.assertEqual((code, self.beside(".exit"), self.events()[-1]), (0, "0\n", "ended"), err)

    def test_a_refusal_on_a_finished_runs_path_leaves_no_empty_record(self):
        Path(str(self.record) + ".exit").write_text("7\n", encoding="utf-8")
        code, _, err = self.launch(BASE, "-e", "bogus")
        self.assertEqual((code, self.record.exists()), (2, False), err)

    def test_two_runs_that_meet_on_a_new_path_do_not_both_take_it(self):
        """The other run writes its claim between this one's look and its own claim."""
        job = SimpleNamespace(record=str(self.record), detach=False, claimed=False, launch_id="mine")
        theirs = Path(str(self.record) + ".pid")
        with mock.patch.object(job_runner, "held_by", side_effect=lambda _: theirs.write_text("theirs") and None), \
                mock.patch.object(job_runner.os.path, "exists", return_value=False), \
                self.assertRaises(job_call.Refused):
            job_runner.claim(job, job_runner.Files(job))
        self.assertEqual((theirs.read_text(), job.claimed), ("theirs", False))

    def test_a_refused_launch_leaves_no_record_no_check_and_no_inventory(self):
        self.running_job()
        code, _, err = self.launch(BASE)
        left = sorted(p.name for p in self.dir.iterdir() if p.name.startswith(("r.json", "fanout-", ".sidecar-")))
        self.assertEqual((code, left), (13, ["r.json.exit", "r.json.journal.jsonl", "r.json.pid"]), err)

    def test_a_bad_effort_is_refused_before_anything_is_asked_of_a_provider(self):
        with mock.patch.object(job_call.Claude, "prove") as asked:
            code, _, err = self.launch(BASE, "-e", "bogus", env={"HARNESS_SIDECAR_PREFLIGHT": "1"})
        self.assertEqual((code, asked.call_count), (2, 0), err)

    def test_the_owners_overrides_let_their_own_refusal_through(self):
        self.assertEqual(self.launch(KEYED, "-W", env={"SC_PRICE_AT": ON_PEAK})[0], 0, "-W: peak price")
        self.plant()
        self.assertEqual(self.launch(BASE, "-e", "max", env={"SC_COMPARISON": "arms"})[0], 0, "a declared comparison")

    @needs_bench
    def test_the_owners_override_starts_a_suspended_route(self):
        rows = json.loads(json.dumps(self.data))
        rows["transports"]["deepseek"]["status"] = {"state": "unavailable", "since": "2026-01-01", "reason": "planted"}
        suspended = self.dir / "suspended.json"
        suspended.write_text(json.dumps(rows), encoding="utf-8")
        code, _, err = self.launch(KEYED, "-U", "-D", "bare", "-t", "Read", kind="arm",
                                   env={"HARNESS_MODEL_REGISTRY": str(suspended)})
        self.assertEqual(code, 0, "-U: a suspended route " + err)

    def test_a_refusal_a_plan_route_could_serve_names_it_first(self):
        import provider_bands
        for name, code, plant, env, override in (
                ("a short balance", 6, lambda: self.capacity("deepseek", amount=0.25), {}, "[sidecar] REFUSING"),
                ("peak price", 11, lambda: None, {"SC_PRICE_AT": ON_PEAK}, "-W")):
            with self.subTest(name), mock.patch.object(provider_bands, "route_hint", return_value=["zz-plan-route"]):
                self.plant()
                plant()
                got, _, err = self.launch(KEYED, env=env)
                self.assertEqual((got, "zz-plan-route" in err), (code, True), err)
                if override == "-W":
                    self.assertLess(err.index("zz-plan-route"), err.index("-W"))

    def test_a_paid_row_starts_whatever_band_the_calling_plan_is_in(self):
        """One check answers for the plan that pays; the caller's own plan refuses nothing."""
        self.capacity("anthropic", band="Surplus")
        code, _, err = self.launch(KEYED)
        self.assertEqual(code, 0, err)

    def test_a_detached_launch_never_takes_a_used_record(self):
        Path(str(self.record) + ".pid").write_text("theirs", encoding="utf-8")
        code, _, _ = self.launch(BASE, "-X")
        self.assertEqual((code, self.beside(".pid"), self.beside(".exit")), (1, "theirs", None))


class Ended(Planted):
    """How a run ends, and what each reader finds."""

    def test_a_finished_run_leaves_its_record_and_the_result_for_its_caller(self):
        code, out, err = self.launch(BASE, "-o", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["result"], "OK", "-o json promises one object though the run is a stream")
        self.assertEqual(self.events(), ["started", "child-started", "child-ended", "ended"])
        self.assertEqual((self.beside(".exit").strip(), len(self.beside(".stream").splitlines())), ("0", 2))
        self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["exitCode"], 0)
        self.assertFalse(list(self.dir.glob("fanout-*")), "the launch's inventory goes once its record is published")
        self.assertFalse(list(self.dir.glob("job-*")), "a temp file was left behind")
        self.assertIn("Do the planted work.", Child.started[0].brief)

    def test_a_failed_child_folds_to_one(self):
        self.assertEqual(self.launch(BASE, script=[FAILED])[0], 1)

    def test_a_compacted_ending_resumes_the_paid_session(self):
        code, _, err = self.launch(BASE, script=[COMPACTED, OK])
        self.assertEqual((code, len(Child.started)), (0, 2), err)
        argv = Child.started[1].argv
        self.assertEqual(argv[argv.index("--resume") + 1], SESSION)

    def test_a_resume_that_only_compacts_again_stops(self):
        code, _, _ = self.launch(BASE, script=[COMPACTED])
        self.assertEqual((code, len(Child.started)), (1, 2))

    def test_a_resume_that_did_new_work_is_resumed_up_to_the_budget(self):
        worked = {"type": "assistant", "session_id": SESSION, "message": {
            "id": "m2", "role": "assistant", "model": "<served>",
            "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]}}
        code, _, err = self.launch(BASE, script=[([worked, *COMPACTED[0]], 0)])
        self.assertEqual((len(Child.started), "RESUME BUDGET EXHAUSTED" in err), (4, True), err)

    def test_a_usage_limit_marks_the_plan_and_is_never_resumed(self):
        code, _, _ = self.launch(SECOND, script=[LIMITED])
        self.assertEqual((code, len(Child.started)), (10, 1))
        self.assertTrue((self.home / ".claude/sidecar-exhausted/anthropic-secondary.json").exists())
        self.assertIn("usage-limit", self.events())

    def test_a_refused_login_marks_its_plan(self):
        for launcher, plan, script, marked in ((SECOND, "anthropic-secondary", UNAUTHORIZED, True),
                                               (KEYED, "deepseek", UNAUTHORIZED, True),
                                               (BASE, "anthropic", QUOTED, False),
                                               (BASE, "anthropic", FAILED, False)):
            with self.subTest(plan=plan):
                self.plant()
                self.assertEqual(self.launch(launcher, script=[script])[0], 1)
                path = self.home / ".claude/sidecar-exhausted" / (plan + ".json")
                self.assertEqual(path.exists(), marked)
                if marked:
                    row = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual((row["reason"], row["sessionId"]), ("auth", SESSION))

    def test_a_refusal_while_its_plans_limit_stands_records_until_when(self):
        """The session's wake reads this off the ended row: it needs no other file to know the refusal's cause."""
        until = int(time.time()) + 3600
        folder = self.home / ".claude" / "sidecar-exhausted"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "anthropic.json").write_text(json.dumps({"writtenAt": time.time(), "expiresAt": until}),
                                               encoding="utf-8")
        code, _, err = self.launch(BASE)
        rows = [json.loads(line) for line in
                Path(str(self.record) + ".journal.jsonl").read_text(encoding="utf-8").splitlines() if line]
        self.assertEqual((code, rows[-1]["event"], rows[-1].get("limitUntil")), (10, "ended", until), err)

    def test_a_spent_credit_marks_the_plan_that_ran(self):
        marker = self.home / ".claude" / "console_credit_exhausted.json"
        self.launch(CONSOLE_SECOND)
        self.assertFalse(marker.exists(), "a clean result marks nothing")
        self.plant()
        self.launch(CONSOLE_SECOND, script=[BROKE])
        self.assertEqual(list(json.loads(marker.read_text(encoding="utf-8"))), ["anthropic-console-secondary"])

    def test_what_ends_a_child_that_would_not_end(self):
        silent, done, broken = ([SAID], NEVER), ([SAID, result()], NEVER), (FAILED[0], NEVER)
        bench, grace = {"BENCH_ARM": "1", "SIDECAR_CPU_WINDOW_SEC": "0"}, {"SIDECAR_RESULT_GRACE_SEC": "1"}
        rising = iter(range(0, 10 ** 9, 100))
        for name, code, script, flags, env, cpu in (
                ("its time bound", 124, silent, ["-T", "1"], {}, None),
                ("its result is in and it lingers", 0, done, [], grace, None),
                ("its failed result is in", 1, broken, [], grace, None),
                ("a bench arm that stalls", 124, silent, ["-Z", "1"], bench, lambda: 5.0),
                ("a busy bench arm, by its bound alone", 124, silent, ["-Z", "1", "-T", "3"], bench,
                 lambda: next(rising))):
            with self.subTest(name):
                self.plant()
                got, _, err = self.launch(BASE, *flags, script=[script], env=env, cpu=cpu)
                self.assertEqual((got, Child.started[0].at.killed), (code, True), err)
                self.assertEqual("STALLED" in err, "stalls" in name, err)

    def test_a_stalled_job_is_reported_and_left_running(self):
        """Only its owner decides about a silent job; the runner writes the fact."""
        code, _, _ = self.launch(BASE, "-Z", "1", "-T", "3", script=[([SAID], NEVER)],
                                 env={"SIDECAR_CPU_WINDOW_SEC": "0"}, cpu=lambda: 5.0)
        self.assertEqual((code, self.events().count("stalled")), (124, 1))


class Queued(Planted):
    """A silent child whose process tree waits in the machine-lane queue: a real take, under the environment the
    runner gave the child, behind a pool this case holds full. It is let in after the stall limit has passed twice."""

    def queued_launch(self, *flags, env=None):
        pool = self.dir / "pool"
        lane = machine_slots.take(True, folder=str(pool), width=1, inherit=False)
        self.addCleanup(machine_slots.release_all, lane)
        waiter, seen = [], {}

        def start(child_env):
            child_env = {k: v for k, v in child_env.items() if k != "HARNESS_SLOT_BUDGET"}  # a loan skips the queue
            proc = REAL_POPEN([sys.executable, machine_slots.__file__, "broker", "--folder", str(pool), "--width", "1",
                               "--count", "1"], env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.addCleanup(proc.communicate)
            self.addCleanup(machine_slots.release_all, lane)  # first, so a case that failed early frees its waiter
            waiter.append(proc)
            while not list(pool.glob("queue/*.lock")):
                self.assertIsNone(proc.poll(), "the waiter left the queue")
                time.sleep(0.02)

        def cpu():
            if waiter:
                child = Child.started[0].at
                if "queued" not in seen:
                    if time.monotonic() - seen.setdefault("from", time.monotonic()) > 2.5:
                        seen["queued"] = (self.events().count("stalled"), child.killed)
                        machine_slots.release_all(lane)
                elif "stalled" in self.events():
                    child.returncode = 0
            return 5.0

        Child.on_start = start
        code, _, err = self.launch(BASE, "-Z", "1", *flags, script=[([SAID], NEVER)], cpu=cpu,
                                   env={"SIDECAR_CPU_WINDOW_SEC": "0", "HARNESS_SLOT_DIR": str(pool), **(env or {})})
        return code, err, seen.get("queued")

    def test_a_queued_job_is_not_stalled_and_one_that_hangs_after_its_wait_is(self):
        _, err, queued = self.queued_launch()
        self.assertEqual(queued, (0, False), err)
        self.assertEqual(self.events().count("stalled"), 1, err)

    def test_a_wait_for_a_lane_spends_none_of_the_jobs_time(self):
        _, err, queued = self.queued_launch("-T", "2")
        self.assertEqual(queued, (0, False), err)

    def test_a_queued_bench_arm_is_not_ended_and_one_that_hangs_after_its_wait_is(self):
        code, err, queued = self.queued_launch(env={"BENCH_ARM": "1"})
        self.assertEqual(queued, (0, False), err)
        self.assertEqual((code, Child.started[0].at.killed), (124, True), err)


class Claimed(Planted):
    def test_a_runs_claims_are_checked_before_its_record_and_exit_exist(self):
        (self.dir / "source.txt").write_text("the true quote\n", encoding="utf-8")
        rows = [{"id": name, "confidence": "verified", "evidence": [{"file": "source.txt", "quote": quote}]}
                for name, quote in (("C1", "the true quote"), ("C2", "fabricated quote"))]
        said = "```claims\n%s\n```" % "\n".join(map(json.dumps, rows))
        code, _, err = self.launch(BASE, "-d", str(self.dir), script=(([result(result=said)], 0),))
        checked = self.beside(".claims.json")
        self.assertIsNotNone(checked, err)
        self.assertEqual([row["verdict"] for row in json.loads(checked)["claims"]], ["VERIFIED", "UNVERIFIED"])
        made = Path(str(self.record) + ".claims.json").stat().st_mtime_ns
        for after in (self.record, Path(str(self.record) + ".exit")):
            self.assertLessEqual(made, after.stat().st_mtime_ns, after.name)


    def test_the_child_and_the_files_beside_the_record_carry_one_launch_id(self):
        code, _, err = self.launch(BASE)
        self.assertEqual(code, 0, err)
        self.assertIn("launch=%s " % Child.started[0].env["SIDECAR_LAUNCH_ID"], self.beside(".pid"))

    def test_a_run_leaves_one_ledger_row_with_a_record_or_without(self):
        self.assertEqual(self.launch(BASE)[0], 0)
        self.assertEqual([(row["exitCode"], row.get("outcome")) for row in self.ledger()], [(0, None)])
        self.plant()
        self.assertEqual(self.run_main([BASE, "-m", "sonnet", "-G", "author", "-l", "job", "-f",
                                        str(self.brief), "-t", NO_MCP, "-d", str(ROOT)])[0], 0)
        self.assertEqual([(row["exitCode"], row.get("outcome")) for row in self.ledger()],
                         [(0, "finished-without-record")])


class Waited(Planted):
    """A detached launch waits for this machine's memory; its readers see the wait and then the start."""

    def wait(self, readings, timeout=""):
        import launch_memory
        events, readings = [], list(readings)
        files = SimpleNamespace(journal=lambda event, **_: events.append(event), started=lambda _: events.append("started"))
        job = SimpleNamespace(detached=True, timeout=timeout, label="job")
        with mock.patch.dict(os.environ, {"LAUNCH_MIN_COMMIT_GIB": "8", "LAUNCH_MIN_PHYSICAL_GIB": "8",
                                          "LAUNCH_MEMORY_POLL_SEC": "0.01"}), \
                mock.patch.object(launch_memory, "read_snapshot",
                                  lambda: readings.pop(0) if len(readings) > 1 else readings[0]), \
                mock.patch.object(job_runner.time, "sleep"), \
                contextlib.redirect_stderr(io.StringIO()):
            job_runner.wait_for_room(job, files)
        return events

    def test_a_low_reading_is_published_and_the_job_starts_when_it_clears(self):
        self.assertEqual(self.wait([(1.0, 2.0), (1.0, 2.0), (20.0, 20.0)]), ["waiting-memory", "started"])
        self.assertEqual(self.wait([(20.0, 20.0)]), [])

    def test_a_wait_past_the_jobs_time_limit_refuses(self):
        with mock.patch.object(job_runner.time, "time", side_effect=range(0, 9000, 100)), \
                self.assertRaises(job_call.Refused) as refused:
            self.wait([(1.0, 2.0)], timeout="5")
        self.assertEqual(refused.exception.code, 12)


class Watched(Planted):
    def test_a_line_still_being_written_is_read_once_it_ends(self):
        row = json.dumps(SAID)
        stream = self.dir / "s.jsonl"
        stream.write_text(row + "\n" + row[:10], encoding="utf-8", newline="\n")
        watch = job_runner.Watch(SimpleNamespace(limit_reset=None, limit_session=None, limited=False, limit_seen=False),
                                 None, str(stream), 0)
        watch.step()
        self.assertEqual(watch.offset, len(row) + 1)


class Check(Planted):
    def test_check_answers_before_any_spend(self):
        for name, code, plant, launcher, flags in (
                ("a login", 0, None, SECOND, []), ("a key", 0, None, CONSOLE, []), ("an address", 0, None, KEYED, []),
                ("no key file", 3, lambda: self.keyfile.unlink(), CONSOLE, []),
                ("a bad model", 2, None, KEYED, ["-m", "nope"])):
            with self.subTest(name):
                self.plant()
                if plant:
                    plant()
                got, out, err = self.run_main([launcher, "--check", *flags])
                self.assertEqual((got, Child.started), (code, []), out + err)
                self.assertTrue(out.rstrip().splitlines()[-1].startswith("OK" if code == 0 else "UNAVAILABLE"), out)

    def test_check_reads_the_tier_as_the_launch_does(self):
        for tier, code, said in (("validation", 0, "tier=fanout"), ("bogus", 2, "invalid tier 'bogus'")):
            with self.subTest(tier):
                self.plant()
                got, out, err = self.run_main([BASE, "--check", "-G", "scout", "-Q", tier, "-m", "sonnet"])
                self.assertEqual((got, said in out + err), (code, True), out + err)

    def test_check_refuses_a_plan_marked_spent(self):
        folder, now = self.home / ".claude" / "sidecar-exhausted", int(time.time())
        folder.mkdir()
        (folder / "anthropic-secondary.json").write_text(json.dumps(
            {"schemaVersion": 1, "transport": "anthropic-secondary", "writtenAt": now + 500, "expiresAt": now + 9000,
             "resetsAt": now + 9000}), encoding="utf-8")
        code, out, err = self.run_main([SECOND, "--check"])
        self.assertEqual((code, Child.started), (10, []), out + err)

    def test_a_route_that_asks_for_a_check_call_is_judged_by_its_answer(self):
        """A catalog cannot show a refused key, so one small call to the row's own address decides."""
        import urllib.error
        import urllib.request
        answer = mock.MagicMock()
        answer.__enter__.return_value.status = 200
        http = lambda code: urllib.error.HTTPError("u", code, "m", {}, io.BytesIO(b"why"))  # noqa: E731
        for name, code, reply in (("served", 0, answer), ("a refused key", 3, http(401)), ("a rate limit", 16, http(429)),
                                  ("a failing endpoint", 16, http(503)), ("no answer", 16, OSError("no route"))):
            with self.subTest(name), mock.patch.object(urllib.request, "urlopen", side_effect=[reply]) as call:
                got, out, err = self.run_main([GO, "--check", "-m", self.go_model])
                self.assertEqual(got, code, out + err)
                sent = call.call_args.args[0]
                self.assertEqual(sent.full_url, self.data["transports"]["go"]["baseUrl"] + "/messages")
                self.assertEqual(sent.get_header("X-api-key"), KEYS["OPENCODE_API_KEY"])

    def test_a_refused_connection_is_not_reported_as_a_wait(self):
        import urllib.request
        for name, error, waited in (("timeout", TimeoutError("timed out"), True), ("refused", OSError("refused"), False)):
            with self.subTest(name), mock.patch.object(urllib.request, "urlopen", side_effect=error):
                self.plant()
                code, out, err = self.run_main([GO, "--check", "-m", self.go_model])
                self.assertEqual((code, "no answer within" in out + err), (16, waited), out + err)

    @unittest.skipUnless(os.name == "nt", "Git Bash paths")
    def test_check_reads_a_brief_named_by_a_git_bash_path(self):
        """The pass-through turns Git Bash's own rewriting off, so the runner reads `/c/...` itself."""
        text = self.brief.as_posix()
        code, out, err = self.run_main([CONSOLE, "--check", "-f", "/" + text[0].lower() + text[2:]])
        self.assertEqual((code, "brief: %d bytes" % self.brief.stat().st_size in out), (0, True), out + err)

    def test_a_deep_check_spends_one_priced_turn(self):
        code, out, err = self.run_main([CONSOLE, "--check", "--deep"])
        self.assertEqual((code, len(Child.started)), (0, 1), out + err)
        self.assertGreater(self.ledger()[-1]["costUSD"], 0)
        self.assertNotIn(KEYS["ANTHROPIC_CONSOLE_KEY_PRIMARY"], out + err)
        self.assertEqual(self.run_main([SECOND, "--check", "--deep"], script=[UNAUTHORIZED])[0], 3)


class Records(Planted):
    """What a finished run's record states beyond its result: its price, its window and the child's configuration."""

    def test_the_record_states_list_price_tokens_and_the_childs_configuration(self):
        limits = {"status": "allowed_warning", "unifiedWindows": {"seven_day": {"utilization": 0.98}}}
        hook = {"type": "system", "subtype": "hook_response", "hook_event": "SessionStart", "stdout": "x" * 40,
                "session_id": SESSION}
        ran = result(modelUsage={"<served>": {"inputTokens": 1000, "outputTokens": 100, "cacheReadInputTokens": 200,
                                              "cacheCreationInputTokens": 500, "canonicalModel": "<served>"}})
        transcript = self.home / ".claude" / "projects" / "planted" / (SESSION + ".jsonl")
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(json.dumps({"type": "assistant", "requestId": "q1", "message": {
            "id": "m1", "model": "claude-sonnet-5-6", "usage": {
                "input_tokens": 700, "cache_read_input_tokens": 200, "cache_creation_input_tokens": 100,
                "output_tokens": 100}}}) + "\n", encoding="utf-8")
        self.addCleanup(transcript.unlink)
        code, _, err = self.launch(BASE, "-Z", "77", env={"SC_PRICE_AT": ""}, script=[([hook, SAID, {"type": "rate_limit_event",
                                                                           "rate_limit_info": limits}, ran], 0)])
        self.assertEqual(code, 0, err)
        got = json.loads(self.record.read_text(encoding="utf-8"))
        self.assertEqual((got["costBasis"], got["costUSD"] > 0, got["cacheWriteTokens"], got["permissionMode"],
                          got["stallSec"], got["turn1ContextTokens"], got["hookChars"]),
                         (model_registry.LIST_PRICE_BASIS, True, 500, "auto", 77, 1000, 40))
        self.assertEqual((got["briefChars"] >= len("Do the planted work."), got["appendChars"] > 0), (True, True))
        self.assertEqual((got["rateLimitInfo"], self.ledger()[-1]["rateLimitInfo"]), (limits, limits))


def agy_stream(name):
    return [json.loads(line) for line in (AGY_STREAMS / name).read_text(encoding="utf-8").splitlines() if line.strip()]


class Tiered(Planted):
    def test_the_records_tool_profile_carries_the_resolved_job_tier(self):
        """orchestration_metrics archives `toolProfile.tier`."""
        for name, tier, want in (("the kind's own", "", "executor"), ("a written one", "architect", "architect"),
                                 ("validation folds", "validation", "fanout")):
            with self.subTest(name), mock.patch.dict(os.environ, self.env, clear=True):
                job = job_call.parse(["-G", "reviewer", "-d", str(ROOT), *(["-Q", tier] if tier else [])])
                job.plan, job.client = "anthropic", "claude"
                job_call.apply_kind(job)
                job_call.resolve_tools(job)
                self.assertEqual(job.profile["tier"], want)


class Google(Planted):
    """The second client on the same runner: what `agy` is given, what refuses it and what its run leaves."""

    def google(self, *flags, kind="scout", listed=True, script=(), **how):
        with mock.patch.dict(os.environ, self.env, clear=True):
            row = model_registry.resolve("helium")
        said = (row.get("upstreamId") or row["id"]) if listed else ""
        answer = subprocess.CompletedProcess([], 0 if listed else 1, stdout=said.encode())
        how.setdefault("env", {})
        how["env"].setdefault("AGY_BIN", sys.executable)
        with mock.patch.object(agy_seat.subprocess, "run", return_value=answer):
            return self.run_main([GOOGLE, "-m", "helium", "-G", kind, "-l", "job", "-f", str(self.brief),
                                  "-R", str(self.record), "-d", str(self.dir), *flags],
                                 script=script or [(agy_stream("base.jsonl"), 0)], **how)

    def test_a_finished_google_job_leaves_the_same_files_and_events(self):
        code, _, err = self.google()
        self.assertEqual(code, 0, err)
        argv = Child.started[0].argv
        self.assertIn("--settings", argv)
        self.assertIn("Do the planted work.", Child.started[0].brief)
        self.assertEqual((self.beside(".exit"), self.events()), ("0\n", ["started", "child-started", "child-ended", "ended"]))
        self.assertFalse(json.loads(self.beside(".out"))["is_error"])
        self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["exitCode"], 0)
        self.assertEqual(self.ledger()[-1]["transport"], "antigravity")

    def refused(self, fault=None, result=None, code=1):
        """A google job whose child ends on the captured plan-limit refusal. `fault` changes fields of its stderr
        `AGY_ERROR` (False drops the line), `result` those of its stdout result."""
        rows = agy_stream("limit_refusal.jsonl")
        rows[0]["result"].update(result or {})
        lines = (AGY_STREAMS / "limit_refusal.err").read_text(encoding="utf-8").splitlines()
        if fault is not None:
            said = json.loads(lines[-1].split(" ", 1)[1])
            lines[-1:] = [] if fault is False else ["AGY_ERROR: " + json.dumps(dict(said, **fault))]
        Child.said_err = ("\n".join(lines) + "\n").encode("utf-8")
        got, _, err = self.google(script=[(rows, code)])
        marker = self.home / ".claude/sidecar-exhausted/antigravity.json"
        return got, err, json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else None

    def test_a_plan_limit_stops_marks_and_records_until_the_reset_the_provider_names(self):
        unworded = {"error": "the run was stopped"}
        for name, fault, result in (("the captured refusal", None, None),
                                    ("the code alone says it", None, unworded),
                                    ("no code, the wording says it", False, None)):
            with self.subTest(name):
                self.plant()
                before = time.time()
                code, err, marker = self.refused(fault, result)
                self.assertEqual(code, 10, err)
                self.assertIn("usage-limit", self.events())
                self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["stopReason"],
                                 "provider-usage-limit")
                until = before + 4 * 3600 + 30 * 60 + 13
                self.assertTrue(until - 60 <= marker["expiresAt"] <= until + 600, (marker, until))

    def test_an_overload_and_a_run_that_answered_mark_no_plan(self):
        said = "[overloaded] the server is busy, retry shortly"
        for name, fault, result, child, want in (
                ("an overload worded 429", {"short_error": said}, {"error": said}, 1, 1),
                ("a fault on a run that answered", None, {"status": "SUCCESS", "error": "", "response": "done"}, 0, 0)):
            with self.subTest(name):
                self.plant()
                code, err, marker = self.refused(fault, result, child)
                self.assertEqual((code, marker), (want, None), err)
                self.assertIn("AGY_ERROR", err, "the child's stderr still reaches the job's log")

    def test_a_finished_tool_step_is_written_with_the_harness_call_it_stands_for(self):
        """A reader of the stream takes the call from the row, so it needs no table of agy's tool names."""
        def written(state, tool="view_file"):
            info = {"name": tool, "parameters": {"AbsolutePath": "C:/x/a.md", "StartLine": 3, "EndLine": 9},
                    "output": "body"}
            row = {"event": "step_update", "step_update": {"step_index": 1, "state": state, "step_type": "tool",
                                                          "tool_name": tool, "tool_info": info}}
            return json.loads(agy_seat._stream_line(json.dumps(row).encode("utf-8")))

        call = written("DONE")["call"]
        self.assertEqual((call["name"], call["input"]["file_path"], call["output"]), ("Read", "C:/x/a.md", "body"))
        self.assertNotIn("call", written("ACTIVE"))
        self.assertNotIn("call", written("ERROR"))
        self.assertNotIn("call", written("DONE", "manage_task"))

    def test_each_google_refusal_has_its_exit_code_and_starts_nothing(self):
        for name, code, flags, how in (
                ("a resume", 2, ["-r", SESSION], {}),
                ("a flag the seat does not serve", 2, ["-n", "3"], {}),
                ("a reviewer with no schema", 2, [], {"kind": "reviewer"}),
                ("no agy", 4, [], {"env": {"AGY_BIN": str(self.tmp / "absent.exe")}}),
                ("not signed in", 3, [], {"listed": False}),
                ("a context file that is not there, before it detaches", 2, ["-X", "-C", str(self.tmp / "gone.md")], {})):
            with self.subTest(name):
                self.plant()
                got, _, err = self.google(*flags, **how)
                self.assertEqual((got, Child.started), (code, []), err)
                self.assertEqual(self.beside(".exit"), "%d\n" % code)

    def test_what_ends_a_google_child_is_the_runners_code_not_the_childs(self):
        for name, script, code in (
                ("a child that failed with its own status", [([], 3)], 1),
                ("a tool no settings rule reaches", [(agy_stream("deny_probe.jsonl"), 0)], 1)):
            with self.subTest(name):
                self.plant()
                got, _, err = self.google(script=script)
                self.assertEqual((got, self.beside(".exit").strip()), (code, str(code)), err)

    def test_a_google_run_the_provider_broke_off_goes_on_in_its_own_conversation(self):
        broken = agy_stream("error_stall.jsonl")
        code, _, err = self.google(script=[(broken, 1), (agy_stream("base.jsonl"), 0)])
        self.assertEqual((code, len(Child.started)), (0, 2), err)
        argv = Child.started[1].argv
        self.assertEqual(argv[argv.index("--conversation") + 1], broken[0]["conversation_id"])
        self.assertNotIn("Do the planted work.", Child.started[1].brief)
        self.assertFalse(json.loads(self.beside(".out"))["is_error"])

    def test_a_google_run_goes_on_only_after_a_break_nobody_named_and_never_without_end(self):
        broken = agy_stream("error_stall.jsonl")
        wrote = json.loads(json.dumps(broken[1]))
        wrote["step_update"].update(step_type="tool", tool_name="write_to_file", tool_info={
            "name": "write_to_file", "parameters": {"Path": str(self.tmp / "elsewhere.txt")}})
        named = json.dumps({"status": "PERMISSION_DENIED", "code": 403, "short_error": "no access"})
        for name, rows, said, starts in (("it breaks off every time", broken, b"", 4),
                                         ("it had written outside its root", [broken[0], wrote, broken[2]], b"", 1),
                                         ("the provider named a fault", broken, b"AGY_ERROR: %s\n" % named.encode(), 1)):
            with self.subTest(name):
                self.plant()
                Child.said_err = said
                code, _, err = self.google(script=[(rows, 1)])
                self.assertEqual((code, len(Child.started)), (1, starts), err)

    def test_a_schema_the_cli_cannot_take_is_refused_before_it_is_asked_anything(self):
        schema = self.dir / "bad.json"
        schema.write_text(json.dumps({"type": "object", "anyOf": [{"required": ["a"]}]}), encoding="utf-8")
        code, _, err = self.google("-S", str(schema))
        self.assertEqual((code, Child.started), (2, []), err)

    def test_the_google_child_gets_none_of_the_callers_launch_inputs(self):
        leaked = dict(LEAKS, SC_FORMAT="leak", SIDECAR_TIMEOUT="9", CLAUDE_CODE_ENTRYPOINT="claude-desktop")
        code, _, err = self.google(env=dict(leaked))
        self.assertEqual(code, 0, err)
        env = Child.started[0].env
        self.assertEqual([k for k, v in leaked.items() if env.get(k) == v], [])

    def test_a_root_outside_the_project_gets_its_claude_chain_on_stdin(self):
        other = self.dir / "other"
        other.mkdir()
        (other / "CLAUDE.md").write_text("planted root rules\n@one.md\n", encoding="utf-8")
        (other / "one.md").write_text("planted import\n", encoding="utf-8")
        code, _, err = self.google("-d", str(other))
        self.assertEqual(code, 0, err)
        brief = Child.started[0].brief
        self.assertEqual(("planted root rules" in brief, "planted import" in brief, (other / ".agents").exists()),
                         (True, True, False))

    def test_a_checkout_of_the_project_gets_the_agents_workspace(self):
        with mock.patch.object(agy_seat.agy_workspace, "main", side_effect=lambda argv: print("wrote " + argv[-1])) as made:
            code, _, err = self.google()
        self.assertEqual(code, 0, err)
        self.assertEqual(made.call_args.args[0], ["write", "--root", os.path.abspath(str(self.dir))])
        self.assertNotIn("planted root rules", Child.started[0].brief)

    def test_check_answers_for_a_google_row_and_starts_nothing(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            row = model_registry.resolve("helium")
        for name, listed, code in (("signed in", True, 0), ("not signed in", False, 3)):
            with self.subTest(name):
                self.plant()
                said = (row.get("upstreamId") or row["id"]) if listed else ""
                answer = subprocess.CompletedProcess([], 0 if listed else 1, stdout=said.encode())
                with mock.patch.object(agy_seat.subprocess, "run", return_value=answer):
                    got, out, err = self.run_main([GOOGLE, "--check", "-m", "helium"],
                                                  env={"AGY_BIN": sys.executable})
                self.assertEqual((got, Child.started, out.split()[-1:] != []), (code, [], True), err)

    def test_a_model_this_launcher_does_not_serve_is_named_as_the_fault(self):
        for model in ("bogus", "sonnet"):
            with self.subTest(model):
                self.plant()
                code, _, err = self.google("-m", model)
                self.assertEqual((code, Child.started, model in err, "external_models.json" in err),
                                 (2, [], True, False), err)

    def test_an_unavailable_row_runs_under_the_override_its_refusal_names(self):
        rows = json.loads(json.dumps(self.data))
        rows["transports"]["antigravity"]["status"] = {"state": "unavailable", "since": "2026-01-01",
                                                       "reason": "planted"}
        suspended = self.dir / "suspended.json"
        suspended.write_text(json.dumps(rows), encoding="utf-8")
        env, arm = {"HARNESS_MODEL_REGISTRY": str(suspended)}, ["-D", "bare", "-t", "Read"]
        code, _, err = self.google(*arm, kind="arm", env=dict(env))
        self.assertEqual((code, "-U" in err), (7, True), err)
        self.record = self.dir / "again.json"
        code, _, err = self.google("-U", *arm, kind="arm", env=dict(env))
        self.assertEqual(code, 0, err)

    def test_a_login_that_fails_mid_run_marks_the_plan(self):
        said = agy_stream("quota_refusal.jsonl")
        said[-1]["result"]["error"] = "Failed to authenticate with the provider"
        code, _, err = self.google(script=[(said, 3)])
        self.assertEqual((code, "run agy once" in err), (1, True), err)
        path = self.home / ".claude/sidecar-exhausted/antigravity.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["reason"], "auth")

    def test_a_quota_refusal_marks_the_plan_and_the_next_launch_is_refused(self):
        code, _, err = self.google(script=[(agy_stream("quota_refusal.jsonl"), 3)])
        self.assertEqual(code, 10, err)
        self.record = self.dir / "again.json"
        code, _, err = self.google(cached=True)
        self.assertEqual((code, Child.started), (10, []), err)


class Sealed(Planted):
    """A sealed kind is handed only what its caller gives it; every other kind ignores the caller's four inputs."""

    google = Google.google
    INPUTS = ("SC_SETTINGS_JSON", "SC_SETTING_SOURCES", "SC_STANDING_TEXT", "SC_TOOL_FRAME")

    def inputs(self):
        standing = self.dir / "standing.md"
        standing.write_text("planted standing", encoding="utf-8")
        context = self.dir / "context.md"
        context.write_text("planted context", encoding="utf-8")
        return dict(zip(self.INPUTS, ('{"autoMemoryDirectory": "planted-memory"}', "project", str(standing),
                                      "planted-frame"))), context

    def kinds(self, sealed):
        rows = tool_profiles.load_table()["kinds"]
        return [name for name, row in rows.items() if "launcher" in row["routes"] and bool(row.get("sealed")) == sealed]

    def fresh_record(self):
        for suffix in ("", ".stream", ".pid", ".exit", ".out", ".err", ".journal.jsonl", ".claims.json"):
            Path(str(self.record) + suffix).unlink(missing_ok=True)
        (self.home / ".claude" / "sidecar_ledger.jsonl").unlink(missing_ok=True)  # or the re-pay check refuses

    def started(self, kind, env, context):
        """The one child of a launch in a folder whose checkout registers no hook."""
        self.fresh_record()
        flags = ["-d", str(self.dir), "-C", str(context)]
        flags += ["-D", "full", "-t", "Read"] if kind == "arm" else []
        flags += ["-t", NO_MCP] if kind == "author" else []
        flags += ["-S", str(context)] if kind == "reviewer" else []
        with mock.patch.dict(os.environ, self.env, clear=True):
            model = job_call.default_model(BASE)
        code, _, err = self.run_main([BASE, "-m", model, "-Y", "owner,judged", "-G", kind, "-l", "job", "-f",
                                      str(self.brief), "-R", str(self.record), *flags], env=env)
        self.assertEqual((code, len(Child.started)), (0, 1), err)
        return Child.started[0]

    @needs_bench
    def test_a_sealed_kind_is_handed_only_the_callers_text_and_settings(self):
        with self.subTest(row="the three sealed rows"):
            self.assertEqual({"arm", "bench-score", "bench-review"} - set(self.kinds(True)), set())
        for kind in ("arm", "bench-score", "bench-review"):
            self.plant()
            self.env["BASH_DEFAULT_TIMEOUT_MS"] = "270000"  # a launch from inside a job inherits the runner's own
            env, context = self.inputs()
            child = self.started(kind, env, context)
            argv = child.argv
            settings = argv[argv.index("--settings") + 1] if "--settings" in argv else "{}"
            sources = argv[argv.index("--setting-sources") + 1] if "--setting-sources" in argv else None
            with self.subTest(kind=kind, row="amendment line"):
                self.assertEqual(child.brief, "Do the planted work.\n")
            with self.subTest(kind=kind, row="amendment and pre_bash hooks"):
                self.assertEqual([h for h in ("amend_delivery.py", "pre_bash.py") if h in settings], [])
            with self.subTest(kind=kind, row="BASH_DEFAULT_TIMEOUT_MS"):
                self.assertNotIn("BASH_DEFAULT_TIMEOUT_MS", child.env)
            with self.subTest(kind=kind, row="SC_SETTINGS_JSON"):
                self.assertEqual(json.loads(settings).get("autoMemoryDirectory"), "planted-memory")
            with self.subTest(kind=kind, row="SC_SETTING_SOURCES"):
                self.assertEqual((sources, child.env.get("CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD")),
                                 ("project", "1"))
            with self.subTest(kind=kind, row="SC_STANDING_TEXT"):
                self.assertEqual(child.appended, "planted standing\nplanted context")
            with self.subTest(kind=kind, row="SC_TOOL_FRAME"):
                self.assertEqual(json.loads(self.record.read_text(encoding="utf-8")).get("toolFrame"), "planted-frame")
        with self.subTest(row="CLAUDE chain of an agy child"):
            self.plant()
            env, context = self.inputs()
            code, _, err = self.google("-C", str(context), "-D", "full", "-t", "Read", kind="arm", env=env)
            self.assertEqual(code, 0, err)
            self.assertEqual(Child.started[0].brief, agy_seat.stdin_text(
                str(self.dir), "planted standing\nplanted context", [], "", "Do the planted work."))

    @needs_bench
    def test_every_other_kinds_launch_is_unchanged(self):
        for kind in self.kinds(False):
            with self.subTest(kind):
                self.plant()
                env, context = self.inputs()
                self.assertEqual(self.whole(kind, {}, context), self.whole(kind, env, context))

    def whole(self, kind, env, context):
        child = self.started(kind, env, context)
        argv = list(child.argv)
        argv[argv.index("--append-system-prompt-file") + 1] = "<appended>"
        per_launch = ("SIDECAR_LAUNCH_ID", "SIDECAR_SEAT_LAUNCH_ID", "HARNESS_SLOT_WAIT_TAG", "REAP_JOB_ID",
                      *self.INPUTS)
        call = (child.brief, argv, child.appended, {k: v for k, v in child.env.items() if k not in per_launch},
                str(child.cwd), sorted(json.loads(self.record.read_text(encoding="utf-8"))))
        return re.sub(r"job-[A-Za-z0-9_]{8}", "job-<tmp>", json.dumps(call, sort_keys=True))

    @needs_bench
    def test_a_sealed_kind_with_no_callers_input_keeps_the_harness_text(self):
        """A caller that passes an arm only `-C` files needs the harness's text around them."""
        _, context = self.inputs()
        child = self.started("arm", {}, context)
        self.assertTrue(child.appended.startswith(job_call.UNATTENDED.read_text(encoding="utf-8")))
        self.assertNotIn("--setting-sources", child.argv)
        self.assertNotIn("toolFrame", json.loads(self.record.read_text(encoding="utf-8")))

    @needs_bench
    def test_a_sealed_launch_with_an_unreadable_input_starts_nothing(self):
        for name, value in (("SC_STANDING_TEXT", "absent.md"), ("SC_SETTINGS_JSON", "{not json"),
                            ("SC_SETTINGS_JSON", "[1]")):
            with self.subTest(name=name, value=value):
                self.plant()
                code, _, err = self.launch(BASE, "-D", "full", "-t", "Read", kind="arm", env={name: value})
                self.assertEqual((code, Child.started), (2, []), err)

    def test_check_deep_starts_without_a_kind(self):
        for name, run in (("claude", lambda: self.run_main([BASE, "--check", "--deep"])),
                          ("agy", lambda: self.google_check("--check", "--deep")),
                          ("claude, no --deep", lambda: self.run_main([BASE, "--check"])),
                          ("agy, no --deep", lambda: self.google_check("--check"))):
            with self.subTest(name):
                self.plant()
                code, out, err = run()
                # the antigravity seat serves no --deep turn: it says so (exit 2) and starts nothing
                self.assertEqual(code, 2 if name == "agy" else 0, out + err)

    def google_check(self, *flags):
        with mock.patch.dict(os.environ, self.env, clear=True):
            row = model_registry.resolve("helium")
        answer = subprocess.CompletedProcess([], 0, stdout=(row.get("upstreamId") or row["id"]).encode())
        with mock.patch.object(agy_seat.subprocess, "run", return_value=answer):
            return self.run_main([GOOGLE, *flags, "-m", "helium"], script=[(agy_stream("base.jsonl"), 0)],
                                 env={"AGY_BIN": sys.executable})

    @needs_bench
    def test_a_sealed_agy_child_gets_no_chain_its_root_lacks(self):
        env, context = self.inputs()
        own = self.dir / "root"
        own.mkdir()
        (own / "CLAUDE.md").write_bytes(b"planted root chain\n")
        for name, root, want in (("a root without one", self.dir, []),
                                 ("a root with one", own, ["planted root chain\n"])):
            with self.subTest(name):
                self.fresh_record()
                code, _, err = self.google("-C", str(context), "-D", "full", "-t", "Read", "-d", str(root), kind="arm",
                                           env=dict(env))
                self.assertEqual(code, 0, err)
                self.assertEqual(Child.started[0].brief, agy_seat.stdin_text(
                    str(root), "planted standing\nplanted context", want, "", "Do the planted work."))
        with self.subTest("an unsealed kind keeps the harness's own, whatever the caller plants"):
            self.fresh_record()
            code, _, err = self.google(env=dict(env))  # a scout, in the root without a chain
            self.assertEqual(code, 0, err)
            self.assertIn((agy_seat.HARNESS / "CLAUDE.md").read_bytes().decode("utf-8"), Child.started[0].brief)
            self.assertNotIn("planted standing", Child.started[0].brief)


class Reads(Planted):
    """The small readers a launch is built from."""

    def test_launch_flags_are_read_as_getopts_reads_them(self):
        pairs = job_call.sidecar_flag_pairs
        for name, argv, want in (
                ("clustered, glued and separate", ["-AW", "-mflash", "-e", "high"],
                 ([("A", True), ("W", True), ("m", "flash"), ("e", "high")], 4)),
                ("a bare -X", ["-X", "-m", "f"], ([("X", True), ("m", "f")], 3)),
                ("-Y takes a value", ["-Y", "cell,tight"], ([("Y", "cell,tight")], 2)),
                ("repeats keep their order", ["-C", "one", "-a", "two", "-C", "three"],
                 ([("C", "one"), ("a", "two"), ("C", "three")], 6)),
                ("the first operand ends flags", ["-m", "f", "op", "-e", "x"], ([("m", "f")], 2)),
                ("-- ends flags", ["-m", "f", "--", "-e"], ([("m", "f")], 2)),
                ("a --long option ends flags", ["--check", "-m", "f"], ([], 0)),
                ("a value flag with none left", ["-m"], ([("m", None)], 1))):
            with self.subTest(name):
                self.assertEqual(pairs(argv), want)

    def test_a_key_file_line(self):
        path = self.dir / "k.cmd"
        for text, want in (('set A_KEY="v 1"\r\n', "v 1"), ("SET A_KEY=v\n", "v"), ("set B_KEY=v\n", ""),
                           ("rem set A_KEY=v\n", "")):
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8", newline="")
                self.assertEqual(job_call.key_file_value(str(path), "A_KEY"), want)

    @unittest.skipUnless(os.name == "nt", "Git Bash paths")
    def test_a_git_bash_path(self):
        for given, want in (("/c/a/b", "C:/a/b"), ("C:/a", "C:/a"), ("a/b", "a/b"), ("", "")):
            self.assertEqual(job_call.local_path(given), want)


    @unittest.skipUnless(os.name == "nt", "Git Bash path forms are Windows'")
    def test_every_path_flag_reaches_the_launch_checks_in_the_native_form(self):
        given = "/" + str(self.record)[0].lower() + str(self.record)[2:].replace("\\", "/")
        seen = []
        def checks(command, *values):
            seen.extend(shlex.split(command)[1:] + [value for value in values if isinstance(value, str)])
            return 0

        with mock.patch("launch_checks.launcher_launch", checks):
            code, _, err = self.run_main([BASE, "-G", "author", "-t", NO_MCP, "-l", "job",
                                          "-f", str(self.brief), "-R", given, "-d", str(ROOT), "-L", given + ".ledger"])
        self.assertEqual(code, 0, err)
        self.assertEqual([a for a in seen if a.startswith("/")], [])
        self.assertTrue((Path(str(self.record) + ".ledger")).exists(), "-L was dropped")


class Prompted(Planted):
    """What the prompt names by absolute path, so a child working in another checkout finds it."""

    def prompt(self, **how):
        return self.loaded(**how).prompt

    def loaded(self, record="spill/j.record.json", label="job", kind="author"):
        job = SimpleNamespace(prompt_file="brief.md", argv_prompt="", record=record, label=label,
                              profile={}, resume="", kind=kind, sealed=False)
        here = os.getcwd()
        os.chdir(self.dir)
        try:
            job_call.load_prompt(job)
        finally:
            os.chdir(here)
        return job

    def named(self, pattern, text):
        found = re.findall(pattern, text)
        return Path(found[0]) if len(found) == 1 else None

    def test_the_amendment_and_report_files_are_named_absolutely(self):
        text = self.prompt(label="fix/a b")
        amend, report = (self.named(p, text) for p in (r"delivers (.+?)\.amend\.md to you",
                                                        r"Write your full report to (\S+?\.md)\b"))
        self.assertEqual((amend.is_absolute(), amend.resolve(), report.is_absolute(), report.name,
                          report.parent.resolve()),
                         (True, self.brief.resolve(), True, "fix_a_b.md", (self.dir / "spill").resolve()))
        self.assertNotIn("amend.md exists", text, "a probe hides a gitignored amendment: the line orders a read")

    def test_only_an_author_with_a_record_is_given_a_report_file(self):
        for name, how in (("no record", {"record": ""}), ("a read-only kind", {"kind": "scout"})):
            with self.subTest(name):
                text = self.prompt(**how)
                self.assertEqual(("Write your full report" in text, ".amend.md to you" in text), (False, True))

    def test_an_agy_run_may_write_the_report_file_the_launcher_named_and_no_other_beside_it(self):
        # 2027-01-02: three finished designs came back as exit 1 for writing the report their own prompt asked for,
        # which lies in the fan-out folder, outside a run root in another repository.
        fixture = Path(__file__).parent / "fixtures" / "agy" / "stream.jsonl"

        def code(job, path):
            rows = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines() if line.strip()]
            for row in rows:
                step = row.get("step_update") or {}
                if step.get("tool_name") == "read_file":
                    step["tool_name"] = step["tool_info"]["name"] = "write_file"
                    step["tool_info"]["parameters"] = {"Path": str(path)}
            vars(job).update(schema="", progress="", limited=False, add_dirs=[], run_cwd=str(self.dir / "elsewhere"),
                             facts={"SC_UPSTREAM": "gemini-3.8-flash"}, agy_builtins=["Read", "Write"], agy_servers=[])
            with mock.patch.dict(os.environ):
                os.environ.pop("SC_JOB_WRITES", None)
                return agy_seat.Agy().result(job, 0, "\n".join(json.dumps(row) for row in rows))[0]
        author = self.loaded()
        report = self.named(r"Write your full report to (\S+?\.md)\b", author.prompt)
        self.assertEqual((code(author, report), code(author, report.with_name("other.md")),
                          code(self.loaded(kind="scout"), report)), (0, 1, 1))


class Binaries(Planted):
    def test_a_litellm_override_that_is_not_there_is_not_installed(self):
        litellm = job_proxy.PROXIES["litellm"]
        for path, found in ((str(self.dir / "absent.exe"), False), (sys.executable, True)):
            with self.subTest(found=found), mock.patch.dict(os.environ, OC_LITELLM_BIN=path):
                self.assertEqual(litellm.binary() == path, found)


class Server:
    """Stands in for a proxy, shim or wrapper process: alive until the runner ends it."""

    def __init__(self, argv, env=None, exits=None):
        self.argv, self.env, self.returncode, self.ended, self.pid = argv, env or {}, exits, False, 0
        self.stdin = io.BytesIO()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.ended, self.returncode = True, 0 if self.returncode is None else self.returncode

    def end(self):
        self.ended = True


class Behind(Planted):
    """A planted launch on a proxied route. `self.started` lists every helper process, `self.configs` each proxy YAML."""

    def proxied(self, launcher=GO, *flags, model=None, exits=None, healthy=True, installed="1.99.0", served=(0, ""),
                attested=None, auth=True, hold=None, checked=(0, "OK"), check=None, proxyver="claude-code-proxy 0.1.42", **how):
        self.started, self.configs, self.ran = [], [], []
        auth_file = self.home / ".config" / "claude-code-proxy" / "codex" / "auth.json"
        auth_file.parent.mkdir(parents=True, exist_ok=True)
        if auth:
            auth_file.write_text("{}", encoding="utf-8")
        else:
            auth_file.unlink(missing_ok=True)

        def spawn(running, argv, log, env=None):
            server = Server(argv, env, exits)
            self.started.append(server)
            running.trees.append(server)
            if "--config" in argv:
                self.configs.append(Path(argv[argv.index("--config") + 1]).read_text(encoding="utf-8"))
            return server

        def popen(argv, **kwargs):
            server = Server(argv, kwargs.get("env"))
            server.options = kwargs
            self.started.append(server)
            if "hold" in argv:  # the wrapper chain: the holder says it holds, or the chain exits first
                if hold is None:
                    Path(argv[-1]).write_text(json.dumps({"HARNESS_SLOT_BUDGET": "1"}), encoding="utf-8")
                else:
                    server.returncode = hold
                self.wrapper = server
            return server

        def run(argv, **_):
            self.ran.append(argv)
            return subprocess.CompletedProcess(argv, checked[0], stdout=checked[1] + "\n", stderr="")

        litellm = job_proxy.PROXIES["litellm"]
        fake = SimpleNamespace(Popen=popen, run=run, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE,
                               STDOUT=subprocess.STDOUT, TimeoutExpired=subprocess.TimeoutExpired,
                               SubprocessError=subprocess.SubprocessError)
        with mock.patch.object(job_proxy, "subprocess", fake), \
                mock.patch.object(job_proxy.Running, "spawn", spawn), \
                mock.patch.object(job_proxy, "WAIT_CAP_S", 600 if healthy else 0), \
                mock.patch.object(litellm, "healthy", lambda port: healthy), \
                mock.patch.object(litellm, "binary", lambda: "litellm" if installed else None), \
                mock.patch.object(litellm, "version", lambda binary: installed), \
                mock.patch.object(ccp_probe, "healthy", lambda port: healthy), \
                mock.patch.object(ccp_probe, "resolve_bin", lambda scope_process=False: "claude-code-proxy"), \
                mock.patch.object(ccp_probe, "serves_check", lambda exe, model: served), \
                mock.patch.object(ccp_probe, "proxy_version_text", lambda exe: proxyver), \
                mock.patch.object(ccp_probe, "attest", lambda since, sid: attested):
            if check is not None:
                return self.run_main([launcher, "--check", *check], **how)
            if model is None and launcher == GO:
                model = self.chat
            # an owner's pick: a row the registry gives no tier still launches
            return self.launch(launcher, "-Y", "owner,judged", *flags, model=model, **how)

    def proxies(self):
        return [s for s in self.started if "prune" not in s.argv and "hold" not in s.argv]


class Proxied(Behind):
    """What a proxied route's child and proxy are given, and that the proxy ends with the job."""

    def test_each_proxied_child_talks_to_its_own_proxy_and_never_holds_the_upstream_key(self):
        for name, launcher, model, transport in (("chat", GO, self.chat, "go"), ("responses", GO, self.responses, "go"),
                                                 ("codex", CODEX, None, "codex"), ("local", LOCAL, None, "local")):
            with self.subTest(name):
                self.plant()
                code, out, err = self.proxied(launcher, "-e", "low", model=model, env=LEAKS)
                self.assertEqual((code, len(Child.started)), (0, 1), err)
                child = Child.started[0]
                self.assertRegex(child.env["ANTHROPIC_BASE_URL"], r"^http://127\.0\.0\.1:\d+$")
                self.assertEqual((child.env["ANTHROPIC_API_KEY"], child.env["CLAUDE_CODE_TRANSPORT"],
                                  child.env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"]), ("", transport, "1"))
                self.assertTrue(child.env["ANTHROPIC_AUTH_TOKEN"])
                self.assertEqual(child.argv[child.argv.index("--permission-mode") + 1], "bypassPermissions")
                model_flag = child.argv[child.argv.index("--model") + 1]
                self.assertEqual((child.env["ANTHROPIC_SMALL_FAST_MODEL"], child.env["CLAUDE_CODE_SUBAGENT_MODEL"]),
                                 (model_flag, model_flag))
                shown = "".join([*child.argv, json.dumps(child.env), out, err, json.dumps(self.ledger()),
                                 *(p.read_text(encoding="utf-8", errors="replace") for p in self.dir.glob("r.json*"))])
                self.assertNotIn(KEYS["OPENCODE_API_KEY"], shown)
                self.assertTrue(self.proxies() and all(s.ended for s in self.proxies()), "a proxy outlived its job")
                # A proxy that captures its traffic says where, so a reader of the journal needs no proxy module.
                rows = [json.loads(line) for line in (self.beside(".journal.jsonl") or "").splitlines() if line]
                self.assertEqual([row["traffic"] for row in rows if row["event"] == "upstream"],
                                 [job_proxy.ccp_probe.TRAFFIC_ROOT] if name == "codex" else [])

    def test_the_proxy_config_states_the_rows_call_shape_and_a_fresh_key(self):
        bridge = "use_chat_completions_url_for_anthropic_messages: true"
        keys = []
        for name, model, prefix in (("chat", self.chat, ""), ("responses", self.responses, "responses/")):
            with self.subTest(name):
                self.plant()
                self.proxied(model=model)
                config = self.configs[0]
                with mock.patch.dict(os.environ, self.env, clear=True):
                    row = model_registry.resolve(model)
                self.assertIn("model: openai/%s%s\n" % (prefix, row.get("upstreamId") or row["id"]), config)
                self.assertEqual(bridge in config, not prefix, "a chat-only model refuses /responses")
                key = config.split("master_key: ")[1].split()[0]
                self.assertEqual(Child.started[0].env["ANTHROPIC_AUTH_TOKEN"], key)
                self.assertNotIn(KEYS["OPENCODE_API_KEY"], config, "the config outlives a killed runner")
                self.assertIn("api_key: os.environ/JOB_UPSTREAM_KEY\n", config)
                self.assertEqual(self.proxies()[0].env["JOB_UPSTREAM_KEY"], KEYS["OPENCODE_API_KEY"])
                self.assertRegex(config, r'x-opencode-session: "ses_harness_[0-9a-f]{32}"')
                launched = json.loads(self.record.read_text(encoding="utf-8"))["launchId"]
                self.assertIn("ses_harness_" + launched.replace("-", ""), config)
                keys.append(key)
        self.assertNotEqual(*keys)
        self.assertFalse(list((self.home / ".local/state/litellm-opencode").glob("config-*")), "the keys stay on disk")
        self.plant()
        self.proxied(LOCAL, "-e", "low")
        self.assertEqual(self.proxies()[0].env["JOB_UPSTREAM_KEY"], "local")
        self.assertNotIn(KEYS["OPENCODE_API_KEY"], self.configs[0])
        self.plant()
        self.proxied(env={"OC_COMPACTION_EFFORT": "low"})
        self.assertIn("callbacks: oc_compaction_hook_", self.configs[0])

    def test_the_proxy_ends_however_the_job_ends(self):
        for name, code, script, flags in (("a failed child", 1, FAILED, []),
                                          ("its time bound", 124, ([SAID], NEVER), ["-T", "1"]),
                                          ("a usage limit", 10, LIMITED, [])):
            for launcher in (GO, CODEX):
                with self.subTest(name, launcher=launcher):
                    self.plant()
                    got, _, err = self.proxied(launcher, *flags, script=[script])
                    self.assertEqual(got, code, err)
                    self.assertTrue(self.proxies() and all(s.ended for s in self.proxies()))

    def test_a_proxy_that_does_not_come_up_starts_no_child(self):
        for name, launcher, how in (("it exits", GO, {"exits": 1, "healthy": False}),
                                    ("alive past the cap", GO, {"healthy": False}),
                                    ("the codex proxy exits", CODEX, {"exits": 1, "healthy": False})):
            with self.subTest(name):
                self.plant()
                code, _, err = self.proxied(launcher, **how)
                self.assertEqual((code, Child.started, self.events()[-1]), (4, [], "ended"), err)
                self.assertTrue(all(s.ended for s in self.proxies()))

    def test_each_proxied_refusal_has_its_exit_code(self):
        for name, code, launcher, flags, how in (
                ("litellm not installed", 4, GO, [], {"installed": ""}),
                ("litellm below the floor on a responses row", 4, GO, [],
                 {"installed": "1.50.0", "model": self.responses}),
                ("a proxy that does not serve the model", 4, CODEX, [], {"served": (1, "does not serve")}),
                ("no codex login", 3, CODEX, [], {"auth": False}),
                ("codex with effort none", 2, CODEX, ["-e", "none"], {}),
                ("a compact point off Anthropic", 2, CODEX, ["-K", "300000"], {}),
                ("local with no effort", 2, LOCAL, [], {}),
                ("the wrapper's own refusal", 2, LOCAL, ["-e", "low"],
                 {"checked": (2, "UNAVAILABLE (gguf not found)"), "env": {"HARNESS_SIDECAR_PREFLIGHT": "1"}}),
                ("a hold that ends before its server", 4, LOCAL, ["-e", "low"], {"hold": 4}),
                ("local with too little memory", 12, LOCAL, ["-e", "low"], {"env": {"LAUNCH_MIN_COMMIT_GIB": "99999"}})):
            with self.subTest(name):
                self.plant()
                got, _, err = self.proxied(launcher, *flags, **how)
                self.assertEqual((got, Child.started), (code, []), err)
                self.assertEqual((self.beside(".exit").strip(), self.ledger()[-1]["costUSD"]), (str(code), 0))
        self.plant()
        self.keyfile.write_text("set X=1\n", encoding="utf-8")
        self.assertEqual(self.proxied()[0], 3, "Go has no public tier")

    def test_an_old_litellm_still_launches_a_chat_row(self):
        """Only a responses row loses tool calls on an old release; a chat row's record flags its usage."""
        code, _, err = self.proxied(installed="1.50.0")
        self.assertEqual((code, json.loads(self.record.read_text(encoding="utf-8"))["proxyVersion"]), (0, "1.50.0"), err)

    def test_a_local_launch_refused_in_the_parent_starts_no_wrapper(self):
        for name, code, flags, env in (("too little memory", 12, [], {"LAUNCH_MIN_COMMIT_GIB": "99999"}),
                                       ("an unknown tool profile", 2, ["-G", "no-such-kind"], {})):
            with self.subTest(name):
                self.plant()
                got, _, err = self.proxied(LOCAL, "-e", "low", *flags, env=env)
                self.assertEqual((got, self.started, Child.started), (code, [], []), err)

    def test_check_answers_with_the_launchs_code_and_starts_nothing(self):
        import urllib.request
        answer = mock.MagicMock()
        answer.__enter__.return_value.status = 200
        for name, code, launcher, flags, how in (
                ("codex served", 0, CODEX, [], {}),
                ("no codex login", 3, CODEX, [], {"auth": False}),
                ("a codex proxy that lists others", 4, CODEX, [], {"served": (1, "does not serve")}),
                ("a chat row", 0, GO, ["-m", self.chat], {}),
                ("a chat row with no litellm", 4, GO, ["-m", self.chat], {"installed": ""}),
                ("a chat row with an old litellm", 4, GO, ["-m", self.chat], {"installed": "1.50.0"}),
                ("a messages row needs no litellm", 0, GO, ["-m", self.go_model], {"installed": ""}),
                ("local", 0, LOCAL, [], {}),
                ("the wrapper says no", 2, LOCAL, [], {"checked": (2, "UNAVAILABLE (gguf not found)")}),
                ("an unknown model", 2, GO, ["-m", "no-such-model"], {})):
            with self.subTest(name), mock.patch.object(urllib.request, "urlopen", return_value=answer):
                self.plant()
                got, out, err = self.proxied(launcher, check=flags, **how)
                self.assertEqual((got, self.started, Child.started), (code, [], []), out + err)
                if launcher == LOCAL:  # the wrapper is asked about the row's own server, and no lane is taken
                    asked = self.ran[-1]
                    row = next(m for m in self.data["models"] if m["transport"] == "local"
                               and m["upstreamId"] == asked[asked.index("--backend") + 1])
                    port = self.data["transports"]["local"]["baseUrl"].split(":")[-1].split("/")[0]
                    self.assertEqual((asked[asked.index("check") - 1].endswith("backend_hold.py"),
                                      asked[asked.index("--port") + 1], asked[asked.index("--ctx") + 1],
                                      any("machine_slots" in a for a in asked)),
                                     (True, port, str(row["limits"]["contextTokens"]), False))

    def test_a_live_proxy_is_waited_for_and_a_dead_one_shows_only_this_launchs_log(self):
        log = self.dir / "serve.log"
        log.write_text("OLD-LINE from an earlier launch\n", encoding="utf-8")
        answers = iter([False, False, True])
        job_proxy.wait_healthy(Server([]), lambda port: next(answers), 1, job_proxy.Running(), str(log), 0, "it")
        self.assertIsNone(next(answers, None), "it gave up on a live proxy")
        began = job_proxy.size_of(str(log))
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("boom: this launch's own failure\n")
        with self.assertRaises(job_call.Refused) as refused:
            job_proxy.wait_healthy(Server([], exits=1), lambda port: False, 1, job_proxy.Running(), str(log), began, "it")
        said = "\n".join(refused.exception.lines)
        self.assertEqual((refused.exception.code, "boom" in said, "OLD-LINE" in said), (4, True, False), said)

    def test_codex_is_pinned_in_the_server_and_recorded_as_the_wire_shows_it(self):
        code, _, err = self.proxied(CODEX, "-e", "high", attested=("gpt-served", "high"))
        self.assertEqual(code, 0, err)
        server = next(s for s in self.started if "serve" in s.argv)
        child = Child.started[0]
        model = child.argv[child.argv.index("--model") + 1]
        self.assertEqual((server.env["CCP_CODEX_MODEL"], server.env["CCP_CODEX_EFFORT"], server.env["CCP_TRAFFIC_LOG"],
                          server.env["CCP_CODEX_PREVIOUS_RESPONSE_ID"], child.env["ANTHROPIC_MODEL"]),
                         (model, "high", "1", "1", model))
        self.assertNotIn("--effort", child.argv)
        self.assertTrue([s for s in self.started if "text_only_shim.py" in " ".join(s.argv)])
        cap = self.data["transports"]["codex"]["childOutputCap"]
        with mock.patch.dict(os.environ, self.env, clear=True):
            window = int(model_registry.launch_facts(model, plan="codex")["SC_WINDOW_DEFAULT"])
        self.assertEqual((child.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], child.env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"]),
                         (str(cap), str(window - cap)))
        # a compaction waits on the shim for minutes: the client must not end and re-send the request first
        for name in ("API_TIMEOUT_MS", "CLAUDE_STREAM_IDLE_TIMEOUT_MS", "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS"):
            self.assertGreaterEqual(int(child.env[name]), text_only_shim.Shim.upstream_timeout_s * 1000, name)
        record = json.loads(self.record.read_text(encoding="utf-8"))
        self.assertEqual((record["attestedModel"], record["attestedEffort"], record["effortAttestationAgrees"],
                          record["contextWindow"]), ("gpt-served", "high", True, window - cap))
        self.assertEqual(len([row for row in self.ledger() if row.get("attestedModel")]), 1)

    def test_an_old_codex_build_runs_without_continuation_or_compaction(self):
        for version, want in (("claude-code-proxy 0.1.42", ("1", "1")), ("claude-code-proxy 0.1.35", ("0", "0"))):
            with self.subTest(version):
                self.plant()
                code, _, err = self.proxied(CODEX, proxyver=version)
                server = next(s for s in self.started if "serve" in s.argv)
                self.assertEqual((code, server.env["CCP_CODEX_PREVIOUS_RESPONSE_ID"],
                                  server.env["CCP_CODEX_SERVER_COMPACTION"], "0.1.36" in err), (0, *want, want[0] == "0"))
                self.assertTrue([s for s in self.started if "prune" in s.argv], "captures are never pruned")

    def test_a_local_job_holds_the_card_and_its_lanes_around_the_proxy(self):
        code, _, err = self.proxied(LOCAL, "-e", "low")
        self.assertEqual(code, 0, err)
        argv = self.wrapper.argv
        self.assertEqual(argv[argv.index("--count") + 1], "6")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        self.assertIn("run", argv[argv.index("--"):])
        self.assertTrue(self.wrapper.stdin.closed, "the hold was not let go")
        self.assertEqual(self.wrapper.options.get("stdout"), 2, "the hold's lines would land in the job's result")
        self.assertEqual(Child.started[0].env["HARNESS_SLOT_BUDGET"], "1", "the job's own runs take no second lane")

    def test_a_ready_file_still_held_by_its_rename_is_read_again(self):
        """Windows refuses a read while the holder's rename still has the file: the launch waits, it does not die."""
        real, refused = Path.read_text, []

        def held(path, *args, **kwargs):
            if path.name == "ready.json" and len(refused) < 2:
                refused.append(path)
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", held):
            code, _, err = self.proxied(LOCAL, "-e", "low")
        self.assertEqual((code, len(refused)), (0, 2), err)
        self.assertEqual(Child.started[0].env["HARNESS_SLOT_BUDGET"], "1")

    def test_a_hold_that_ends_under_a_running_job_ends_it_with_the_holds_code(self):
        """backend_hold.py stops its command when the server stalls twice (exit 5)."""
        with mock.patch.object(job_proxy.Hold, "died", lambda held: 5 if Child.started else None):
            code, _, err = self.proxied(LOCAL, "-e", "low", script=[([SAID], NEVER)])
        self.assertEqual((code, Child.started[0].at.killed), (5, True), err)

    def test_a_proxy_that_dies_under_a_running_job_ends_it_and_nothing_is_resumed(self):
        def gone(server):
            return 1 if Child.started and "--config" in server.argv else server.returncode
        cut = ([SAID, result(is_error=True, result="API Error: WebSocket stream error: connection reset by peer")], 1)
        for name, script in (("the child hangs", [([SAID], NEVER)]), ("the child faults", [cut])):
            with self.subTest(name), mock.patch.object(Server, "poll", gone):
                self.plant()
                code, _, err = self.proxied(GO, "-T", "5", script=script)
                self.assertEqual((code, len(Child.started)), (1, 1), err)

    def test_the_live_check_call_uses_the_rows_own_surface_and_headers(self):
        import urllib.request
        answer = mock.MagicMock()
        answer.__enter__.return_value.status = 200
        for model, path in ((self.chat, "/chat/completions"), (self.responses, "/responses")):
            with self.subTest(path), mock.patch.object(urllib.request, "urlopen", return_value=answer) as call:
                self.plant()
                code, _, err = self.proxied(model=model, env={"HARNESS_SIDECAR_PREFLIGHT": "1"})
                self.assertEqual(code, 0, err)
                sent = call.call_args.args[0]
                self.assertEqual(sent.full_url, self.data["transports"]["go"]["baseUrl"] + path)
                self.assertEqual(sent.get_header("Authorization"), "Bearer " + KEYS["OPENCODE_API_KEY"])
                self.assertTrue(sent.get_header("X-opencode-session"))


class Processes(Planted):
    """The facts only a real process or socket shows."""

    def test_litellm_is_healthy_when_its_liveliness_route_answers(self):
        class Health(http.server.BaseHTTPRequestHandler):
            route = "/health/liveliness"

            def do_GET(self):
                self.send_response(200 if self.path == self.route else 404)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        litellm, port = job_proxy.PROXIES["litellm"], server.server_address[1]
        try:
            self.assertTrue(litellm.healthy(port))
            Health.route = "/elsewhere"
            self.assertFalse(litellm.healthy(port))
        finally:
            server.shutdown()
            server.server_close()

    @unittest.skipUnless(os.name == "nt", "a Windows job object is what ends a proxy whose runner was killed")
    def test_a_proxy_dies_with_a_runner_that_is_killed(self):
        code = ("import sys, time, job_proxy; running = job_proxy.Running(); "
                "p = running.spawn([sys.executable, '-c', 'import time; time.sleep(120)'], sys.argv[1]); "
                "print(p.pid, flush=True); time.sleep(120)")
        runner = subprocess.Popen([sys.executable, "-c", code, str(self.dir / "log")], stdout=subprocess.PIPE,
                                  cwd=str(HERE.parent / "tools"), text=True)
        try:
            pid = int(runner.stdout.readline())
        finally:
            runner.kill()
            runner.wait()
            runner.stdout.close()
        self.assertFalse(job_proxy._bounded_run._wait_gone({pid}, 30), "the proxy outlived its killed runner")

    def test_the_holder_holds_until_its_pipe_closes(self):
        ready = self.dir / "ready.json"
        held = subprocess.Popen([sys.executable, str(HERE.parent / "tools" / "job_proxy.py"), "hold", str(ready)],
                                stdin=subprocess.PIPE, env=dict(self.env, HARNESS_SLOT_BUDGET="1"))
        until = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertEqual((json.loads(ready.read_text(encoding="utf-8"))["HARNESS_SLOT_BUDGET"], held.poll()), ("1", None))
        held.stdin.close()
        self.assertEqual(held.wait(), 0)


def harness_modules():
    return {name for name, module in list(sys.modules.items())
            if str(getattr(module, "__file__", None) or "").startswith(str(ROOT / ".claude"))}


def loaded_after_the_child_started():
    """The harness modules one finished, one limited and one unauthorized run load once their child is running."""
    Planted.setUpClass()
    case, late = Planted(), set()
    start = Child.__init__

    def noted(self, *args, **kwargs):
        start(self, *args, **kwargs)
        self.before = harness_modules()

    imported, wait = harness_modules(), job_runner.wait_for_room

    def as_detached(job, files):
        """A detached run is a fresh process: what admission imported is not loaded in it."""
        for name in harness_modules() - imported:
            sys.modules.pop(name, None)
        wait(job, files)

    with mock.patch.object(Child, "__init__", noted), mock.patch.object(job_runner, "wait_for_room", as_detached):
        for launcher, script in ((SECOND, OK), (CONSOLE, UNAUTHORIZED), (SECOND, LIMITED)):
            case.plant()
            case.launch(launcher, "-o", "json", script=[script])
            late |= harness_modules() - Child.started[0].at.before
        proxied = Behind()
        for launcher, script in ((CODEX, UNAUTHORIZED), (LOCAL, OK)):
            proxied.plant()
            proxied.proxied(launcher, "-e", "low", "-o", "json", script=[script])
            late |= harness_modules() - Child.started[0].at.before
    Planted.doClassCleanups()
    return sorted(late)


class Real(Planted):
    def test_the_end_of_a_run_loads_no_harness_file(self):
        """A file being edited when a paid run ends must not cost its record: in a fresh process, the whole end is loaded
        before the child starts."""
        done = subprocess.run([sys.executable, "-c", "import test_job_runner as t; print(t.loaded_after_the_child_started())"],
                              cwd=str(HERE), capture_output=True, text=True)
        self.assertEqual(done.stdout.strip().splitlines()[-1:], ["[]"], done.stderr[-800:])

    def test_a_real_run_detaches_a_child_and_ends_it(self):
        """The one live boundary: the runner, its detached copy and a child process, over real files."""
        stub = write_stub(self.dir / "bin" / "claude", 'cat > "$STUB_BRIEF"\necho "$CLAUDE_CONFIG_DIR" > "$STUB_LOGIN"\n'
                          "echo '%s'\n" % json.dumps(result()))
        env = dict(self.env, CLAUDE_BIN=str(stub), STUB_BRIEF=str(self.dir / "brief.seen"),
                   STUB_LOGIN=str(self.dir / "login.seen"))
        done = subprocess.run([sys.executable, str(ROOT / ".claude" / "tools" / "job_runner.py"), SECOND, "-G",
                               "scout", "-l", "job", "-t", "-Glob,-Grep," + NO_MCP,
                                                   "-f", str(self.brief), "-R", str(self.record), "-d", str(ROOT), "-X"],
                              cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("EXIT=", done.stdout)
        until = time.monotonic() + 90
        while not self.beside(".exit") and time.monotonic() < until:
            time.sleep(0.1)
        self.assertEqual((self.beside(".exit") or "").strip(), "0", self.beside(".err"))
        self.assertIn("Do the planted work.", (self.dir / "brief.seen").read_text(encoding="utf-8"))
        self.assertEqual(Path((self.dir / "login.seen").read_text(encoding="utf-8").strip()),
                         self.tmp / "anthropic-secondary")
        self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["exitCode"], 0)
        self.assertIsNotNone(self.beside(".claims.json"), "the detached copy published without its claim check")
        self.assertEqual(self.events().count("ended"), 1)

    def test_the_google_plan_runs_a_real_child(self):
        """The second client's live boundary: the runner as its own process and a real process writing agy's stream."""
        with mock.patch.dict(os.environ, self.env, clear=True):
            row = model_registry.resolve("helium")
        stream, listed = AGY_STREAMS / "base.jsonl", row.get("upstreamId") or row["id"]
        stub = self.dir / "bin" / ("agy.cmd" if os.name == "nt" else "agy")
        if os.name == "nt":
            stub.parent.mkdir(parents=True, exist_ok=True)
            stub.write_bytes(('@echo off\r\nif "%%~1"=="models" (echo %s) else (type "%s")\r\n'
                              % (listed, stream)).encode())
        else:
            write_stub(stub, 'if [ "$1" = models ]; then echo %s; else cat "%s"; fi\n' % (listed, stream))
        done = subprocess.run([sys.executable, str(ROOT / ".claude" / "tools" / "job_runner.py"), GOOGLE, "-m", "helium",
                               "-G", "scout", "-l", "job", "-f", str(self.brief), "-R", str(self.record),
                               "-d", str(self.dir)], cwd=str(ROOT), env=dict(self.env, AGY_BIN=str(stub)),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.beside(".exit").strip(), self.events().count("ended")), ("0", 1))


if __name__ == "__main__":
    unittest.main()
