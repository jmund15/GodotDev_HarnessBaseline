#!/usr/bin/env python3
"""What stands between a job and a model that is not served in the Messages API: a proxy of the job's own, and the hold
on this machine's GPU that a local model needs. A route row names them (`proxy`, `wrapper` in
reference/external_models.json); a new proxy or wrapper is one class here.

    job_proxy.py hold <ready-file>   the command a wrapper runs: say it holds, then keep holding until stdin closes

A proxy adapter has `login(job)` and `ready(job, check)`, both before anything starts, `start(job)` -> Running, and what only
it knows: `child_env(job)`, `auth_fix()`, `served(since, output)`, `pins_effort`, `traffic` (the folder it captures
traffic under, or None). Every job gets its own proxy on a fresh
port and key, and the proxy ends with the job's process however that process ends. A fact kept on the job is a plain
value: a detached launch sends the job to its runner as JSON.
"""
import contextlib
import glob
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
for _part in ("scripts/lib", "hooks", "tools"):
    if str(CLAUDE / _part) not in sys.path:
        sys.path.insert(0, str(CLAUDE / _part))
import _bounded_run  # noqa: E402
import _hook_state  # noqa: E402
import ccp_probe  # noqa: E402
import model_registry  # noqa: E402
from job_call import Refused  # noqa: E402

UPSTREAM_KEY = "JOB_UPSTREAM_KEY"  # the config names it, so a killed runner leaves no key on disk
WAIT_CAP_S = 600  # bounds a live proxy that never turns healthy; a slow one is waited for while it lives


def home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


class Running:
    """A started proxy or hold: what the child is told, and how to end it."""

    what = "proxy"

    def __init__(self):
        self.url = self.token = ""
        self.env, self.trees, self.files = {}, [], []

    def spawn(self, argv, log, env=None):
        """A helper process in a tree that dies with this process, however this process ends (Windows job object)."""
        with open(log, "ab") as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                                    start_new_session=os.name != "nt")
        self.trees.append(_bounded_run.ProcessTree(proc))
        return proc

    def died(self):
        """The exit code a running job takes when a server it talks to has ended under it, else None."""
        return 1 if any(getattr(tree, "proc", tree).poll() is not None for tree in self.trees) else None

    def stop(self):
        while self.trees:
            self.trees.pop().end()
        while self.files:
            with contextlib.suppress(OSError):
                os.unlink(self.files.pop())


def wait_healthy(proc, healthy, port, running, log, began, who):
    """Return once `healthy(port)`; refuse (exit 4) a proxy that exited, or a live one past the cap. A slow start is
    not a broken one: a cold LiteLLM import took 83 s on a loaded machine."""
    start = time.monotonic()
    while proc.poll() is None:
        if healthy(port):
            return
        waited = time.monotonic() - start
        if waited >= WAIT_CAP_S:
            why = "%s is alive but not healthy on :%d after %ds." % (who, port, waited)
            break
        time.sleep(0.4)
    else:
        why = "%s exited before it became healthy on :%d." % (who, port)
    running.stop()
    try:
        with open(log, "rb") as fh:
            fh.seek(began)
            tail = fh.read().decode("utf-8", "replace").splitlines()[-15:]
    except OSError:
        tail = []
    raise Refused(4, "[sidecar] " + why, "  This launch's lines of %s:" % log, *["    " + line for line in tail])


def size_of(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


class Litellm:
    """A LiteLLM proxy per job, translating the child's Messages traffic to the row's OpenAI surface. Its config names
    one deployment under the requested id, so any other name fails loudly: the child's own model evidence holds."""

    pins_effort = False
    traffic = None
    # Older releases drop a Responses-API tool call without an error (BerriAI/litellm#16215) and Go's chat usage.
    MIN_VERSION = (1, 81, 10)

    def login(self, job):
        job.credential_source = "key:" + (job.route.get("upstreamKey") or "none")

    def binary(self):
        asked = os.environ.get("OC_LITELLM_BIN")
        if asked:
            return asked if shutil.which(asked) else None
        installed = home(".local", "bin", "litellm.exe")
        return installed if os.path.isfile(installed) else shutil.which("litellm")

    def version(self, binary):
        """The installed release, from the uv tool's dist-info folder name: `litellm --version` imports all of LiteLLM
        (13 s measured), which every proxied launch would pay. An override or PATH binary is asked directly."""
        if binary == home(".local", "bin", "litellm.exe"):
            tools = os.environ.get("UV_TOOL_DIR") or (
                os.path.join(os.environ.get("APPDATA") or home("AppData", "Roaming"), "uv", "tools") if os.name == "nt"
                else home(".local", "share", "uv", "tools"))
            for pattern in ("Lib/site-packages", "lib/python*/site-packages"):
                for info in glob.glob(os.path.join(tools, "litellm", pattern, "litellm-*.dist-info")):
                    return os.path.basename(info)[len("litellm-"):-len(".dist-info")]
        try:
            done = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=120,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return ""
        found = re.search(r"\d+\.\d+\.\d+", done.stdout + done.stderr)
        return found.group(0) if found else ""

    def ready(self, job, check=False):
        binary = self.binary()
        if not binary:
            raise Refused(4, "litellm not found (uv tool install 'litellm[proxy]'; set OC_LITELLM_BIN)")
        found = self.version(binary)
        # A version nobody can read passes: a parse miss is no evidence of an old release.
        # A launch needs the floor only where tool calls drop (a responses row); `--check` holds every proxied row.
        if (check or job.api == "responses") and found and tuple(map(int, found.split(".")[:3])) < self.MIN_VERSION:
            need = ".".join(map(str, self.MIN_VERSION))
            raise Refused(4, "litellm %s is too old (< %s): tool calls and usage silently drop. Run: uv tool install "
                             "'litellm[proxy]' --upgrade" % (found, need))
        job.proxy_bin, job.proxy_version = binary, found

    def config(self, job, token, hook):
        """The proxy's YAML: the registry's call shape, a master key of this job's own and the route's headers."""
        responses = job.api == "responses"
        # A `responses/` model prefix makes LiteLLM call /v1/responses for a row served nowhere else.
        upstream = ("responses/" if responses else "") + job.facts["SC_UPSTREAM"]
        lines = ["model_list:", "  - model_name: " + job.model, "    litellm_params:", "      model: openai/" + upstream,
                 "      api_base: " + job.route["baseUrl"], "      api_key: os.environ/" + UPSTREAM_KEY]
        headers = request_headers(job)
        if headers:
            lines.append("      extra_headers:")
            lines += ["        %s: %s" % (name, json.dumps(value)) for name, value in headers.items()]
        # Never keyless: LiteLLM 1.110+ refuses to start without a master key.
        lines += ["", "general_settings:", "  master_key: " + token, "", "litellm_settings:", "  drop_params: true"]
        if not responses:  # LiteLLM bridges /v1/messages to /responses unless told, and a chat-only model refuses that
            lines.append("  use_chat_completions_url_for_anthropic_messages: true")
        if hook:
            lines.append("  callbacks: %s.proxy_handler_instance" % hook)
        return "\n".join(lines) + "\n"

    def start(self, job):
        folder = home(".local", "state", "litellm-opencode")
        os.makedirs(folder, exist_ok=True)
        running, port = Running(), ccp_probe.freeport()
        log = os.path.join(folder, "sidecar-serve.log")
        config = os.path.join(folder, "config-%d.yaml" % os.getpid())
        token = "sk-" + secrets.token_hex(16)
        hook = ""
        # The client's compaction requests run at their own effort and thinking budget when a caller asks for it.
        if os.environ.get("OC_COMPACTION_EFFORT") or os.environ.get("OC_COMPACTION_THINK_BUDGET"):
            hook = "oc_compaction_hook_%d" % os.getpid()
            copy = os.path.join(folder, hook + ".py")
            shutil.copyfile(CLAUDE / "scripts" / "lib" / "litellm_compaction_hook.py", copy)
            running.files.append(copy)
        running.files.append(config)
        Path(config).write_bytes(self.config(job, token, hook).encode())
        print("[sidecar] starting litellm on :%d (model=%s, log: %s)" % (port, job.model, log), file=sys.stderr)
        began = size_of(log)
        # PYTHONUTF8: without it the server dies at startup printing its banner through a cp1252 console.
        proc = running.spawn([job.proxy_bin, "--config", config, "--host", "127.0.0.1", "--port", str(port)], log,
                             dict(os.environ, PYTHONUTF8="1", **{UPSTREAM_KEY: job.key}))
        wait_healthy(proc, self.healthy, port, running, log, began, "the litellm proxy")
        running.url = "http://127.0.0.1:%d" % port
        running.token = token
        return running

    def healthy(self, port):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/health/liveliness" % port, timeout=2) as answer:
                return answer.status == 200
        except OSError:
            return False

    def child_env(self, job):
        return {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}

    def auth_fix(self):
        return "The local proxy takes any child token, so the upstream refused the route's key: check it"

    def served(self, since, output):
        return None


class Codex:
    """raine/claude-code-proxy, billed to the ChatGPT plan. Model and effort are pinned in the SERVER's environment at
    start, never by the child's flags: its alias surface accepts any name, so a mis-pinned child cannot announce itself.
    What the proxy captured on the wire is the only evidence of the model that ran."""

    pins_effort = True
    traffic = ccp_probe.TRAFFIC_ROOT  # where the proxy captures each session's upstream requests

    def login(self, job):
        auth = home(".config", "claude-code-proxy", "codex", "auth.json")
        job.credential_source = auth
        if not os.path.isfile(auth):
            raise Refused(3, "no %s — run: claude-code-proxy codex auth login" % auth,
                          "  (this is the PROXY's own login; ~/.codex/auth.json is the codex CLI's and does not "
                          "satisfy it)")

    def ready(self, job, check=False):
        exe = ccp_probe.resolve_bin(scope_process=os.environ.get("CCP_BIN_SCOPE") == "process")
        if not exe:
            raise Refused(4, "claude-code-proxy not installed; set CCP_BIN")
        code, reason = ccp_probe.serves_check(exe, job.model)
        if code:
            raise Refused(4, reason)
        version = ccp_probe.proxy_version_text(exe)
        job.proxy_bin, job.proxy_version = exe, ""
        # Continuation and native compaction only on tested builds: older ones carry bugs that make them unsafe.
        job.continuation = int(ccp_probe.continuation_supported(version))
        job.server_compaction = int(ccp_probe.server_compaction_supported(version))

    def start(self, job):
        log = os.environ.get("CCP_LOG") or home(".local", "state", "claude-code-proxy", "sidecar-serve.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        running, port = Running(), ccp_probe.freeport()
        if not job.continuation:
            print("[sidecar] %s predates 0.1.36: continuation OFF, one WebSocket per turn (set CCP_BIN to a 0.1.36+ "
                  "build)" % job.proxy_bin, file=sys.stderr)
        print("[sidecar] starting claude-code-proxy on :%d (model=%s effort=%s continuation=%d server_compaction=%d, "
              "log: %s)" % (port, job.model, job.effort or "unset", job.continuation, job.server_compaction, log),
              file=sys.stderr)
        env = dict(os.environ, CCP_CODEX_MODEL=job.model, CCP_CODEX_PREVIOUS_RESPONSE_ID=str(job.continuation),
                   CCP_CODEX_SERVER_COMPACTION=str(job.server_compaction), CCP_TRAFFIC_LOG="1")
        if job.effort:
            env["CCP_CODEX_EFFORT"] = job.effort
        began = size_of(log)
        proc = running.spawn([job.proxy_bin, "serve", "--no-monitor", "--port", str(port)], log, env)
        # Captures hold prompts and go after 2 idle days. A large store takes hours, so the prune outlives the job.
        subprocess.Popen([sys.executable, str(CLAUDE / "scripts/lib/ccp_probe.py"), "prune", "2"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **_bounded_run.detach_options())
        wait_healthy(proc, ccp_probe.healthy, port, running, log, began, "claude-code-proxy")
        # The client's compaction request asks for text only yet attaches every tool; a tool-call answer kills the run.
        # The shim sends it with no tools (scripts/lib/text_only_shim.py).
        front = ccp_probe.freeport()
        began = size_of(log)
        shim = running.spawn([sys.executable, str(CLAUDE / "scripts/lib/text_only_shim.py"), "--listen", str(front),
                              "--upstream", str(port), "--log", log + ".shim"], log)
        wait_healthy(shim, ccp_probe.healthy, front, running, log, began, "the text-only shim")
        running.url = "http://127.0.0.1:%d" % front
        running.token = "unused"  # the proxy holds the real credential
        return running

    def child_env(self, job):
        # A compaction waits on the proxy's server compaction plus the summary, 5-11 min on a high-effort model; the
        # client's 10 min defaults then re-send it and pay twice. The child waits as long as the shim does.
        return {"ANTHROPIC_MODEL": job.model, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "API_TIMEOUT_MS": "1800000", "CLAUDE_STREAM_IDLE_TIMEOUT_MS": "1800000",
                "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS": "1800000"}

    def auth_fix(self):
        return ("The child's token is a placeholder the proxy accepts; the proxy's own Codex login expired (about 10 "
                "days): run `claude-code-proxy codex auth login`")

    def served(self, since, output):
        """(model, effort) this run's session sent upstream, from the proxy's capture, else None."""
        return ccp_probe.attest(since, ccp_probe.session_from_output(output))


class Hold(Running):
    what = "GPU hold"

    def __init__(self, proc, folder):
        super().__init__()
        self.proc, self.folder = proc, folder

    def died(self):
        return self.proc.poll()

    def stop(self):
        """Closing the pipe ends the holder, and the wrapper then stops its server and frees the card."""
        with contextlib.suppress(OSError):
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            _bounded_run.ProcessTree(self.proc).end()
        shutil.rmtree(self.folder, ignore_errors=True)


class LlamaServer:
    """A llama-server on this machine's GPU. ai-worker's backend_hold.py takes the GPU lock and the queue claim, starts
    the server with the job's effort as its launch default (a proxy forwards none), restarts it if it dies and stops it
    when its command ends. The hold also takes LANES machine lanes: the server keeps 4.6 to 5.6 cores busy and no
    other lane counts that load."""

    LANES = 6
    LANE_ENV = ("HARNESS_SLOT_BUDGET", "HARNESS_MACHINE_ROOT", "HARNESS_LANE_CORES")  # lanes loaned to the job

    def command(self, job, action):
        checkout = os.environ.get("AI_WORKER_DIR") or home(".config", "ai-worker")
        entry = model_registry.resolve(job.model)
        return [os.environ.get("UV_BIN") or shutil.which("uv") or "uv", "run", "--project", checkout, "python", "-u",
                os.path.join(checkout, "backend_hold.py"), action, "--backend", job.facts["SC_UPSTREAM"],
                "--port", str(urllib.parse.urlparse(job.route["baseUrl"]).port),
                "--ctx", str(entry["limits"]["contextTokens"])]

    def require(self, job):
        if not job.effort:
            raise Refused(2, "[sidecar] -e is required on a local model: the effort is fixed when the server starts")

    def check(self, job):
        """Refuse with the wrapper's own line and exit code; starts no server and takes no lane."""
        try:
            done = subprocess.run(self.command(job, "check"), capture_output=True, text=True, timeout=300,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused(4, "UNAVAILABLE (backend_hold check did not run: %s)" % exc) from None
        if done.returncode:
            said = (done.stdout.strip() or done.stderr.strip()).splitlines()
            raise Refused(done.returncode, said[-1] if said else "UNAVAILABLE (backend_hold check failed)")

    def start(self, job):
        folder = tempfile.mkdtemp(prefix="job-hold-")
        ready = os.path.join(folder, "ready.json")
        argv = [sys.executable, str(CLAUDE / "tools/machine_slots.py"), "run", "--count", str(self.LANES), "--",
                *self.command(job, "run"), "--effort", job.effort, "--", sys.executable, os.path.abspath(__file__),
                "hold", ready]
        # No kill-on-close tree here: if this process is killed, the pipe closes and the wrapper cleans up itself.
        held = Hold(subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=2,  # the runner's stdout is the job's result
                                     start_new_session=os.name != "nt"), folder)
        while True:
            with contextlib.suppress(OSError):  # not there yet, or its rename still holds it (Windows)
                held.env = json.loads(Path(ready).read_text(encoding="utf-8"))
                return held
            code = held.died()
            if code is not None:
                held.stop()
                raise Refused(code or 1, "[sidecar] the GPU hold ended before its server was up (its output above)")
            time.sleep(0.2)


PROXIES = {"litellm": Litellm(), "codex": Codex()}
WRAPPERS = {"llama-server": LlamaServer()}


def request_headers(job):
    """The route row's own headers, `{launch}` taking this launch's id as 32 hex characters."""
    return {name: value.replace("{launch}", job.launch_id.replace("-", ""))
            for name, value in (job.route.get("requestHeaders") or {}).items()}


def hold(ready):
    held = {name: os.environ[name] for name in LlamaServer.LANE_ENV if name in os.environ}
    Path(ready + ".tmp").write_text(json.dumps(held), encoding="utf-8")
    _hook_state.replace_path(ready + ".tmp", ready)
    sys.stdin.buffer.read()
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["hold"] and len(sys.argv) == 3:
        sys.exit(hold(sys.argv[2]))
    import cli_usage
    print(cli_usage.usage(__doc__))
    sys.exit(2)
