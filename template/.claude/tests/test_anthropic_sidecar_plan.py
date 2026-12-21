"""The per-plan Anthropic launcher: the invoked launcher path names the paying plan, whatever the
caller's CLAUDE_CONFIG_DIR or SC_PLAN say, and `sc_gate_band` reads the calling session's plan.

The plan placement is `model_registry.plan_for_launcher`'s table and the client window is
`model_registry.anthropic_window`'s, both driven in process here. The live cases spawn the launcher
with the registry, both login dirs, the capacity cache and the claude CLI planted: one launch per plan
(the base login, the secondary login detached, a Console key), each under a hostile caller environment,
and one `--check` per Console credential outcome. No model turn runs and no plan is charged.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from _sidecar_launch import bash_exe, launch_env, write_cache, write_stub  # noqa: E402
import model_registry  # noqa: E402
import provider_capacity  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE = ".claude/scripts/anthropic_sidecar.sh"
WRAP = ".claude/scripts/anthropic_secondary_sidecar.sh"
CONSOLE = ".claude/scripts/anthropic_console_sidecar.sh"
CONSOLE_SECOND = ".claude/scripts/anthropic_console_secondary_sidecar.sh"
FAKE_KEY_PRIMARY = "sk-ant-fake-console-primary-9012345678"
FAKE_KEY_SECONDARY = "sk-ant-fake-console-secondary-1234567890"
READ_ONLY = "-Glob,-Grep,-mcp:semantic-search,-mcp:ai-worker"


def plant_registry(root):
    """The registry with both login dirs and the Console plans' key file under `root`; returns its path."""
    data = model_registry.load()
    for name, sub, declared in (("anthropic", os.path.join("home", ".claude"), "~/.claude"),
                                ("anthropic-secondary", "secondary", None)):
        directory = os.path.join(root, sub)
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, ".credentials.json"), "w", encoding="utf-8") as fh:
            json.dump({"claudeAiOauth": {"accessToken": "planted-" + name}}, fh)
        data["transports"][name]["configDir"] = declared or directory
        projects = os.path.join(directory, "projects", "stub")
        os.makedirs(projects, exist_ok=True)
        with open(os.path.join(projects, "stub-sid.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 1}}}) + "\n")
    data["transports"]["anthropic-secondary"]["status"] = {"state": "available"}
    for name in ("anthropic-console", "anthropic-console-secondary"):
        data["transports"][name]["configDir"] = os.path.join(root, name)
        data["transports"][name]["credentialFile"] = os.path.join(root, "env.ai-worker.cmd")
        data["transports"][name]["status"] = {"state": "available"}
    path = os.path.join(root, "external_models.json")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh)
    return path


def cache_reading(plan, band):
    """A capacity reading for `plan` at `band` ("Surplus", "Hot", or "exhausted")."""
    now = time.time()
    status = "exhausted" if band == "exhausted" else "available"
    named = "Hot" if status == "exhausted" else band
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    window = {"name": "seven_day", "usedPercent": 50.0, "resetsAt": now + 3 * 86400, "windowDurationMins": 10080,
              "pressure": 1.0, "band": named, "runoutRatio": None}
    return {"schemaVersion": 1, "transport": plan, "costModel": "plan-quota", "sourceKind": "live",
            "observedAt": stamp, "status": status, "error": None, "liveFailure": None, "balance": None,
            "quota": {"windows": [window], "dispatchBand": "Exhausted" if status == "exhausted" else named,
                      "routingBand": named, "routingWindow": "seven_day", "bindingWindow": "seven_day",
                      "credits": None, "scopes": []}}


def plan_for_launcher(env, launcher):
    """`model_registry.py launch-fields --launcher` in process over the proof's environment; (exit, facts)."""
    out = io.StringIO()
    with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out):
        rc = model_registry.main(["launch-fields", "--launcher", launcher])
    facts = {}
    for line in out.getvalue().splitlines():
        name, _, quoted = line.partition("=")
        facts[name] = shlex.split(quoted)[0] if quoted else ""
    return rc, (facts if rc == 0 else {})


def read_published(path, deadline):
    """The non-empty text `path` holds once published, or None by `deadline`. An absent file and one another
    process holds for a moment are both "not published yet": Windows denies the read while a launcher renames
    the file into place, and the product's own readers (`watch_records.ended_code`) retry the same way."""
    while time.monotonic() < deadline:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            return text
        time.sleep(0.1)
    return None


class PlanFixture(unittest.TestCase):
    """The planted registry, logins, capacity cache and claude CLI every live case shares."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anthropic_plan_")
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.registry = plant_registry(str(self.work))
        guide = self.work / "home" / ".claude" / "ai_worker_model_guide.md"
        guide.parent.mkdir(parents=True, exist_ok=True)
        guide.write_text("planted primary instructions" + chr(10), encoding="utf-8")
        self.cache = self.work / "cache.json"
        self.plant_cache("Surplus", "Surplus")
        self.stub = write_stub(self.work / "bin" / "claude", 'echo "$@" >> "$STUB_LOG"\n'
                               'echo \'{"type":"result","subtype":"success","is_error":false,"result":"OK",'
                               '"session_id":"stub-sid","usage":{"input_tokens":1,"output_tokens":1},'
                               '"modelUsage":{"__MODEL__":{"inputTokens":1,"outputTokens":1}}}\'\n')
        self.env = launch_env(self.work, [self.work / "bin"], HARNESS_MODEL_REGISTRY=self.registry,
                              PROVIDER_CAPACITY_CACHE=str(self.cache), CLAUDE_BIN=str(self.stub),
                              STUB_LOG=str(self.work / "argv.log"), SC_MEMORY_CHECKED="1",
                              SIDECAR_WATCH_POLL_SEC="0.2")
        self.prompt = self.work / "prompt.md"
        self.prompt.write_text("Reply OK.\n", encoding="utf-8", newline="\n")
        # A planted roster row on the paying route: no real model name enters the proof.
        data = model_registry.load(self.registry)
        self.model = next(r["id"] for r in data["models"]
                          if r["transport"] == "anthropic" and r.get("lifecycle") == "current")

    def plant_cache(self, primary, secondary):
        data = {"anthropic": cache_reading("anthropic", primary),
                "anthropic-secondary": cache_reading("anthropic-secondary", secondary),
                "anthropic-console": cache_reading("anthropic-console", primary),
                "anthropic-console-secondary": cache_reading("anthropic-console-secondary", secondary)}
        self.cache.write_text(json.dumps(data), encoding="utf-8")

    def run_launcher(self, launcher, args, env=None):
        return subprocess.run([bash_exe(), str(ROOT / launcher), *args], cwd=str(ROOT), env=dict(env or self.env),
                              text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=180,
                              stdin=subprocess.DEVNULL)

    def launch(self, launcher, record, env=None, extra=(), kind="bench-review"):
        return self.run_launcher(launcher, ["-m", self.model, "-e", "medium", "-G", kind, "-t", READ_ONLY, *extra,
                                            "-f", str(self.prompt), "-R", str(record), "-d", str(ROOT)], env=env)



class PlanPlacement(PlanFixture):
    def test_each_launcher_path_names_its_plan(self):
        """The registry's table: a launcher path -> plan, config dir, default-login flag, key source, whatever
        CLAUDE_CONFIG_DIR, SC_PLAN and SC_INVOKED_LAUNCHER the caller carries."""
        expected = {
            BASE: ("anthropic", "~/.claude", "", ""),
            WRAP: ("anthropic-secondary", str(self.work / "secondary"), "", ""),
            CONSOLE: ("anthropic-console", str(self.work / "anthropic-console"), "ANTHROPIC_CONSOLE_KEY_PRIMARY",
                      str(self.work / "env.ai-worker.cmd")),
            CONSOLE_SECOND: ("anthropic-console-secondary", str(self.work / "anthropic-console-secondary"),
                             "ANTHROPIC_CONSOLE_KEY_SECONDARY", str(self.work / "env.ai-worker.cmd")),
        }
        hostile = dict(self.env, CLAUDE_CONFIG_DIR=str(self.work / "secondary"), SC_PLAN="anthropic-secondary",
                       SC_INVOKED_LAUNCHER=str(ROOT / WRAP))
        for launcher, (plan, config_dir, cred_var, cred_file) in expected.items():
            for name, env in (("plain", self.env), ("hostile", hostile)):
                with self.subTest(launcher=launcher, env=name):
                    rc, got = plan_for_launcher(env, launcher)
                    self.assertEqual(rc, 0, (launcher, got))
                    self.assertEqual((got.get("SC_PLAN"), got.get("SC_PLAN_CREDENTIAL_VAR"),
                                      got.get("SC_PLAN_CREDENTIAL_FILE"), got.get("SC_PLAN_DEFAULT_LOGIN")),
                                     (plan, cred_var, cred_file, "1" if plan == "anthropic" else "0"), got)
                    # `~` expands the HOME the launch env plants, not the caller's own.
                    want_dir = os.path.join(env["HOME"], ".claude") if config_dir == "~/.claude" else config_dir
                    self.assertEqual(os.path.normcase(got.get("SC_PLAN_CONFIG_DIR", "")),
                                     os.path.normcase(want_dir), got)
        rc, got = plan_for_launcher(self.env, ".claude/scripts/no_such_sidecar.sh")
        self.assertEqual((rc, got), (1, {}), "no single plan owns a path outside the table")

    def test_launch_fields_names_the_plan_and_the_session_plan(self):
        """`launch-fields --launcher` prints the named launcher's plan facts, the calling session's plan resolved in
        the same process before a launcher drops CLAUDE_CONFIG_DIR: a secondary login reads anthropic-secondary and
        the default login reads anthropic, while a hostile SC_PLAN moves neither."""
        def call(env):
            return plan_for_launcher(env, BASE)
        rc, plain = call(dict(self.env, CLAUDE_CONFIG_DIR=str(self.work / "home" / ".claude")))
        self.assertEqual((rc, plain.get("SC_PLAN"), plain.get("SC_SEAT_PLAN")), (0, "anthropic", "anthropic"))
        rc, secondary = call(dict(self.env, CLAUDE_CONFIG_DIR=str(self.work / "secondary"), SC_PLAN="anthropic"))
        self.assertEqual((rc, secondary.get("SC_PLAN"), secondary.get("SC_SEAT_PLAN")),
                         (0, "anthropic", "anthropic-secondary"))
        rc, base = call(dict(self.env, CLAUDE_CONFIG_DIR=str(self.work / "secondary"),
                             SC_INVOKED_LAUNCHER=str(ROOT / WRAP)))
        self.assertEqual((rc, base.get("SC_PLAN"), base.get("SC_SEAT_PLAN")),
                         (0, "anthropic", "anthropic-secondary"))

    def test_the_band_table(self):
        """`provider_capacity.host_band_fields`: the band and floor comparison `sc_gate_band` reduces."""
        for band, floor, want_band, want_satisfies in (
                ("Surplus", "Surplus", "Surplus", 0), ("Hot", "Hot", "Hot", 0), ("Surplus", "Hot", "Surplus", 1)):
            with self.subTest(band=band, floor=floor):
                row = provider_capacity.host_band_fields(cache_reading("anthropic-secondary", band), floor)
                self.assertEqual((row["band"], row["satisfies"]), (want_band, want_satisfies), row)

    def test_the_band_gate_reads_the_calling_session_plan(self):
        """`sc_gate_band` gates a secondary seat on the secondary login's band; a sourced SC_SEAT_PLAN never
        moves the seat, and a cool seat refuses a Hot floor naming anthropic-secondary."""
        def gate(floor, extra_env=None):
            script = ('SC_TRANSPORT=anthropic; . "%s/.claude/scripts/lib/sidecar_common.sh"; '
                      'SC_MIN_BAND="%s"; SC_ALIAS=planted; SC_MODEL=planted-model; SC_AUTHORIZED=0; sc_gate_band'
                      % (ROOT.as_posix(), floor))
            env = dict(self.env, CLAUDE_CONFIG_DIR=str(self.work / "secondary"), **(extra_env or {}))
            return subprocess.run([bash_exe(), "-c", script], cwd=str(ROOT), env=env, text=True, encoding="utf-8",
                                  errors="replace", capture_output=True, timeout=120, stdin=subprocess.DEVNULL)

        self.plant_cache("exhausted", "Surplus")
        self.assertEqual(gate("Surplus").returncode, 0, "a secondary seat passes with the primary exhausted")
        self.plant_cache("Hot", "Surplus")
        refused = gate("Hot", {"SC_SEAT_PLAN": "anthropic"})
        self.assertEqual(refused.returncode, 5, "a cold seat refuses a Hot floor; an inherited SC_SEAT_PLAN is reset")
        self.assertIn("anthropic-secondary", refused.stderr)


class PlanWindow(PlanFixture):
    def test_the_client_window_contract(self):
        """The registry's window table: a Claude row compacts below its catalog window, an uncertain row reports
        unknown, a vendor row keeps its declared window, and the login's autoCompactWindow caps a default job."""
        rows = {}
        data = model_registry.load(self.registry)
        base = next(r for r in data["models"]
                    if r["id"].lower().startswith("claude-") and (r.get("limits") or {}).get("contextTokens"))
        for mid, limits in (("claude-window-test", {"contextTokens": 1000000, "maxOutputTokens": 128000,
                                                    "compactAtTokens": 200000}),
                            ("claude-native-test", {"contextTokens": 1000000, "maxOutputTokens": 128000}),
                            ("claude-uncertain-test", {"contextTokens": 500000}),
                            ("vendor-window-test", {"contextTokens": 272000, "maxOutputTokens": 64000})):
            rows[mid] = dict(base, id=mid, limits=limits, longContextTier=None)
        cases = {
            "claude-window-test": ((233000, None, "claude-window-test[1m]", 233000, "anthropic-auto-compact"), {}),
            "claude-native-test": ((1000000, None, "claude-native-test[1m]", 1000000, "anthropic-auto-compact"), {}),
            "claude-uncertain-test": ((500000, None, "claude-uncertain-test", None, "unknown"), {}),
            "vendor-window-test": ((None, 272000, "vendor-window-test", 272000, "launcher-declared"), {}),
        }
        # The login cap is a file the caller's home owns: plant an empty one so no host setting leaks in.
        empty_login = self.work / "login-empty"
        empty_login.mkdir()
        previous = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = str(empty_login)
        for mid, (want, _) in cases.items():
            with self.subTest(model=mid):
                got = model_registry.anthropic_window(rows[mid])
                self.assertEqual((got["autoCompactWindow"], got["maxContextTokens"], got["model"],
                                  got["contextWindow"], got["contextWindowSource"]), want)
        # The login's cap: a default job compacts at the smaller of the model window and the login setting.
        login = self.work / "home" / ".claude"
        (login / "settings.json").write_text('{"autoCompactWindow":150000}', encoding="utf-8")
        os.environ["CLAUDE_CONFIG_DIR"] = str(login)
        try:
            capped = model_registry.anthropic_window(rows["claude-window-test"])
            self.assertEqual((capped["autoCompactWindow"], capped["contextWindow"]), (150000, 150000))
            # With no CLAUDE_CONFIG_DIR the login is the home's default one, which a base launch runs on.
            with mock.patch.dict(os.environ, {"HOME": str(self.work / "home"), "USERPROFILE": str(self.work / "home")}):
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
                default_login = model_registry.anthropic_window(rows["claude-window-test"])
            self.assertEqual((default_login["autoCompactWindow"], default_login["contextWindow"]), (150000, 150000))
            override = model_registry.anthropic_window(rows["claude-window-test"], compact_override=967000)
            self.assertEqual((override["autoCompactWindow"], override["contextWindow"]), (1000000, 1000000),
                             "the override's window is the compact point plus the reserve")
        finally:
            if previous is None:
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = previous
            (login / "settings.json").unlink()


class PlanLaunch(PlanFixture):
    def plant_child(self, prefix, model=None):
        """The planted claude CLI: `prefix` shell, then one stream-json success line served by `model`."""
        return write_stub(self.work / "bin" / "claude", prefix + 'cat >/dev/null\n'
                          'echo \'{"type":"result","subtype":"success","is_error":false,"result":"OK",'
                          '"session_id":"stub-sid","usage":{"input_tokens":1,"output_tokens":1},'
                          '"modelUsage":{"%s":{"inputTokens":1,"outputTokens":1}}}\'\n' % (model or self.model))

    def test_a_detached_wrapper_launch_runs_its_child_on_the_secondary_login(self):
        """One detached wrapper launch under a hostile caller environment (the base plan's login, SC_PLAN and
        SC_INVOKED_LAUNCHER naming the base launcher): the child's login and plan through the snapshot, the
        record and ledger row, the config sync, the MCP servers resolved from the default login, `-K`'s compact
        override reaching the child's env and the record, and the turn-1 disclosure naming that window."""
        (self.work / "home" / ".claude.json").write_text(
            '{"mcpServers": {"planted-srv": {"command": "planted"}}}', encoding="utf-8")
        child_env = self.work / "child.env"
        self.plant_child('echo "CFG=${CLAUDE_CONFIG_DIR:-<unset>}" > "$STUB_ENV_OUT"\n'
                         'echo "TR=${CLAUDE_CODE_TRANSPORT:-}" >> "$STUB_ENV_OUT"\n'
                         'echo "AUTO=${CLAUDE_CODE_AUTO_COMPACT_WINDOW:-<unset>}" >> "$STUB_ENV_OUT"\n'
                         'echo "MCP=$*" >> "$STUB_ENV_OUT"\n')
        record = self.work / "secondary.record.json"
        ledger = self.work / "ledger.jsonl"
        env = dict(self.env, STUB_ENV_OUT=str(child_env), SIDECAR_LEDGER_PATH=str(ledger),
                   CLAUDE_CONFIG_DIR=str(self.work / "home" / ".claude"), SC_PLAN="anthropic",
                   SC_INVOKED_LAUNCHER=str(ROOT / BASE))
        result = self.launch(WRAP, record, env=env, extra=("-t", READ_ONLY + ",+mcp:planted-srv", "-K", "967000", "-X"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        exit_file = Path(str(record) + ".exit")
        code = read_published(exit_file, time.monotonic() + 120)
        self.assertIsNotNone(code, "the detached launcher never published %s" % exit_file.name)
        self.assertEqual(code, "0")
        child = child_env.read_text(encoding="utf-8")
        cfg = next(line[len("CFG="):] for line in child.splitlines() if line.startswith("CFG="))
        self.assertEqual(os.path.normcase(cfg), os.path.normcase(str(self.work / "secondary")))
        self.assertIn("TR=anthropic-secondary", child)
        self.assertIn("AUTO=1000000", child.splitlines(), "the override's window reaches the child's env")
        self.assertIn("planted-srv", child, "the child gets the default login's MCP server")
        row = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(row["transport"], "anthropic-secondary")
        self.assertEqual((row["contextWindow"], row["contextOverride"], row["contextWindowSource"]),
                         (1000000, 1000000, "anthropic-auto-compact"),
                         "the override's window is the compact point plus the reserve")
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(rows[-1]["transport"], "anthropic-secondary")
        self.assertEqual((self.work / "secondary" / "ai_worker_model_guide.md").read_text(encoding="utf-8").strip(),
                         "planted primary instructions", "a wrapper launch syncs the secondary login's config first")
        self.assertRegex(Path(str(record) + ".err").read_text(encoding="utf-8"),
                         r"turn-1 context \d+ tokens \(\d+% of 1000000\)")

    def test_a_base_launch_runs_with_no_config_dir_and_an_unknown_window_says_so(self):
        """A base launch under a hostile caller environment (the secondary login, SC_PLAN and SC_INVOKED_LAUNCHER
        naming the wrapper): CLAUDE_CONFIG_DIR unset in the child, TR=anthropic, the model and merged settings
        on the argv with the caller's hooks preserved. A row whose window the client cannot be told records no
        window, source unknown, and the turn-1 disclosure names the window as unknown."""
        data = model_registry.load(self.registry)
        base = next(r for r in data["models"] if r["id"] == self.model)
        unknown = "claude-uncertain-test"
        data["models"].append(dict(base, id=unknown, alias="uncertain-test", family="uncertain-test", version=unknown,
                                   order=max(r["order"] for r in data["models"]) + 1,
                                   limits={"contextTokens": 500000}, longContextTier=None))
        Path(self.registry).write_text(json.dumps(data), encoding="utf-8")
        child_env = self.work / "base.env"
        self.plant_child('python3 - "$@" <<PY\n'
                         'import json, os, sys\n'
                         'json.dump({"argv": sys.argv[1:], "cfg": os.getenv("CLAUDE_CONFIG_DIR", "<unset>"),'
                         ' "tr": os.getenv("CLAUDE_CODE_TRANSPORT", ""),'
                         ' "ttl": os.getenv("CLAUDE_CODE_PROMPT_CACHE_TTL")}, open(os.environ["STUB_ENV_OUT"], "w"))\n'
                         'PY\n', model=unknown)
        settings = '{"env":{"KEEP":"yes"},"hooks":{"SessionStart":[{"matcher":"startup","hooks":[{"type":"command",' \
                   '"command":"keep-existing","timeout":5}]}]}}'
        record = self.work / "base.record.json"
        env = dict(self.env, STUB_ENV_OUT=str(child_env), SC_SETTINGS_JSON=settings,
                   CLAUDE_CONFIG_DIR=str(self.work / "secondary"), SC_PLAN="anthropic-secondary",
                   SC_INVOKED_LAUNCHER=str(ROOT / WRAP))
        result = self.run_launcher(BASE, ["-m", unknown, "-e", "medium", "-G", "bench-review", "-t", READ_ONLY,
                                          "-f", str(self.prompt), "-R", str(record), "-d", str(ROOT)], env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        child = json.loads(child_env.read_text(encoding="utf-8"))
        self.assertEqual((child["cfg"], child["tr"]), ("<unset>", "anthropic"))
        self.assertEqual(child["ttl"], "5m")
        argv = child["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], unknown)
        merged = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(merged["env"]["KEEP"], "yes")
        self.assertTrue(any(h["matcher"] == "startup" for h in merged["hooks"]["SessionStart"]))
        self.assertTrue(any("sidecar_recompact_reprompt.py" in h["hooks"][0]["command"]
                            for h in merged["hooks"].get("PreCompact", [])))
        row = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual((row["transport"], row["contextWindow"], row["contextWindowSource"]),
                         ("anthropic", None, "unknown"))
        self.assertEqual(row["compactionRail"], 4)
        self.assertNotIn("contextOverride", row, "a default launch records no override")
        self.assertRegex(result.stderr, r"turn-1 context \d+ tokens \(window unknown\)")


class PlanConsole(PlanFixture):
    def write_keys(self, primary, secondary):
        (self.work / "env.ai-worker.cmd").write_text(
            "set ANTHROPIC_CONSOLE_KEY_PRIMARY=%s\r\nset ANTHROPIC_CONSOLE_KEY_SECONDARY=%s\r\n"
            % (primary, secondary), encoding="utf-8", newline="")

    def test_a_key_plan_names_its_variable_and_never_its_value(self):
        """A placeholder key and a missing key file each refuse naming the variable; a good key passes `--check
        --deep`, which names the variable and never the value, creates no login credential, and records one
        priced ledger row for its one spent turn. The second Console plan's own variable is the registry's
        (`test_each_launcher_path_names_its_plan`)."""
        self.write_keys("<redacted>", FAKE_KEY_SECONDARY)
        placeholder = self.run_launcher(CONSOLE, ["--check"])
        self.assertEqual(placeholder.returncode, 3, placeholder.stdout + placeholder.stderr)
        self.assertIn("ANTHROPIC_CONSOLE_KEY_PRIMARY", placeholder.stdout)
        self.assertNotIn("<redacted>", placeholder.stdout)
        (self.work / "env.ai-worker.cmd").unlink()
        missing = self.run_launcher(CONSOLE, ["--check"])
        self.assertEqual(missing.returncode, 3, missing.stdout + missing.stderr)
        self.assertIn("ANTHROPIC_CONSOLE_KEY_PRIMARY", missing.stdout)
        self.write_keys(FAKE_KEY_PRIMARY, FAKE_KEY_SECONDARY)
        ledger = self.work / "home" / ".claude" / "sidecar_ledger.jsonl"
        before = len([line for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]) \
            if ledger.exists() else 0
        ok = self.run_launcher(CONSOLE, ["--check", "--deep"])
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("ANTHROPIC_CONSOLE_KEY_PRIMARY", ok.stdout)
        self.assertNotIn(FAKE_KEY_PRIMARY, ok.stdout)
        self.assertFalse((self.work / "anthropic-console" / ".credentials.json").exists())
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        new = rows[before:]
        self.assertEqual(len(new), 1, rows)
        self.assertEqual(new[0]["transport"], "anthropic-console")
        self.assertGreater(new[0]["costUSD"], 0)
        self.assertNotIn(FAKE_KEY_PRIMARY, ledger.read_text(encoding="utf-8"))

    def test_a_console_launch_hands_the_key_to_the_child_and_no_further(self):
        self.write_keys(FAKE_KEY_PRIMARY, FAKE_KEY_SECONDARY)
        dump = self.work / "console.env"
        stub = write_stub(self.work / "bin" / "claude",
                          'python3 - "$@" <<PY\n'
                          'import json, os, sys\n'
                          'json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, open(os.environ["STUB_ENV_OUT"], "w"))\n'
                          'PY\ncat >/dev/null\n'
                          'echo \'{"type":"result","subtype":"success","is_error":false,"result":"OK",'
                          '"session_id":"stub-sid","usage":{"input_tokens":1,"output_tokens":1},'
                          '"modelUsage":{"__MODEL__":{"inputTokens":1,"outputTokens":1}}}\'\n')
        stub.write_text(stub.read_text(encoding="utf-8").replace("__MODEL__", self.model), encoding="utf-8",
                        newline="\n")
        ledger = self.work / "home" / ".claude" / "sidecar_ledger.jsonl"
        record = self.work / "console.record.json"
        env = dict(self.env, STUB_ENV_OUT=str(dump), ANTHROPIC_BASE_URL="https://parent.invalid/sentinel",
                   ANTHROPIC_AUTH_TOKEN="<parent-auth-sentinel>",
                   ANTHROPIC_CONSOLE_KEY_LEAK="parent-console-leak-sentinel",
                   SIDECAR_LEDGER_PATH=str(self.work / "env-ignored.jsonl"),
                   CLAUDE_CONFIG_DIR=str(self.work / "home" / ".claude"),
                   SC_JOB_RUNS='["/codify"]', SC_JOB_WRITES='["/planted/return.md"]',
                   SC_STALL_SEC="12", SC_COMPARISON="fanout --compare")
        result = self.launch(CONSOLE, record, env=env, extra=("-L", str(self.work / "explicit-ignored.jsonl")))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        child = json.loads(dump.read_text(encoding="utf-8"))
        self.assertEqual(child["env"].get("ANTHROPIC_API_KEY"), FAKE_KEY_PRIMARY)
        # The job's declared runs reach the child as the launcher's own output; the launcher-input SC_ names stay
        # behind, so a launcher started from this child inherits none of them as its input.
        self.assertEqual(child["env"].get("CLAUDE_CODE_SIDECAR_RUNS"), '["/codify"]')
        self.assertFalse([n for n in ("SC_JOB_RUNS", "SC_JOB_WRITES", "SC_STALL_SEC", "SC_COMPARISON")
                          if n in child["env"]], "a launcher-input SC_ name reached the child")
        self.assertEqual(os.path.normcase(child["env"].get("CLAUDE_CONFIG_DIR", "")),
                         os.path.normcase(str(self.work / "anthropic-console")))
        self.assertEqual(child["env"].get("CLAUDE_CODE_TRANSPORT"), "anthropic-console")
        self.assertFalse([n for n in child["env"] if n.startswith("ANTHROPIC")
                          and n not in ("ANTHROPIC_API_KEY", "ANTHROPIC_SMALL_FAST_MODEL")])
        self.assertFalse([n for n in child["env"] if n.startswith("CLAUDE")
                          and not n.startswith("CLAUDE_CODE_") and n != "CLAUDE_CONFIG_DIR"])
        self.assertFalse([v for v in ("https://parent.invalid/sentinel", "<parent-auth-sentinel>",
                                      "parent-console-leak-sentinel") if v in child["env"].values()])
        self.assertFalse([a for a in child["argv"] if FAKE_KEY_PRIMARY in a], "the key is on no command line")
        record_text = record.read_text(encoding="utf-8")
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(rows[-1]["transport"], "anthropic-console")
        for ignored in ("explicit-ignored.jsonl", "env-ignored.jsonl"):
            self.assertFalse((self.work / ignored).exists(), "the one default ledger owns a Console row")
        for surface in (record_text, ledger.read_text(encoding="utf-8")):
            self.assertNotIn(FAKE_KEY_PRIMARY, surface)
            self.assertNotIn(FAKE_KEY_SECONDARY, surface)
            self.assertNotIn("ANTHROPIC_CONSOLE_", surface)
        self.assertFalse((self.work / "anthropic-console" / ".credentials.json").exists())
        carried = [f for f in (self.work / "anthropic-console").rglob("*")
                   if f.is_file() and b"planted-anthropic" in f.read_bytes()]
        self.assertFalse(carried, "no login credential is copied into the Console config dir")
        self.assertEqual((self.work / "anthropic-console" / "ai_worker_model_guide.md").read_text(encoding="utf-8").strip(),
                         "planted primary instructions")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _case_pool import run_cases, unittest_cases
    sys.exit(run_cases(unittest_cases(PlanPlacement) + unittest_cases(PlanWindow) + unittest_cases(PlanLaunch) +
                       unittest_cases(PlanConsole)))
