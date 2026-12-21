#!/usr/bin/env python3
"""Re-runnable proof for hooks/foreground_wait_guard.py.

The guard backgrounds an orchestrator's long loop, keeps short loops foreground and clamps
subagent/print-child timeouts. Never-woken background jobs draw an advisory; repeated status
polls still deny. Cases assert both rewritten input and must-allow boundaries.

Decision cases call the guard's `main()` in this process with a real PreToolUse payload, the hook
state redirected to a temp dir and the caller's environment under the call, and assert on the
emitted channel. An exit outside {0, 2} or a traceback is CRASH, never allow. The dispatcher that
registers and composes the guard keeps live cases, spawned exactly as the settings invoke it.

    python3 .claude/tests/test_foreground_wait_guard.py
"""
import atexit
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.join(HERE, "..", "hooks", "pre_bash_dispatch.py")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import foreground_wait_guard as _guard  # noqa: E402


def _head(template, size=40):
    """The fixed opening of one of the guard's own message templates: it names the branch that fired, so a
    rewording of the message moves the proof's marker with it."""
    return template.split("%")[0][:size]


POLL_MARK = _head(_guard.POLL_REASON_MAIN)
NO_WAKE_MARKS = (_head(_guard.NO_WAKE_ADVICE), _head(_guard.NO_WAKE_SHORT))
BATCH_MARK = _head(_guard.BATCH_ADVICE)
BLIND_MARK = _head(_guard.BLIND_REASON)
BLIND_NOTE_MARK = _head(_guard.BLIND_NOTE)
MONITOR_MARK = _head(_guard.MONITOR_REASON)
WATCH_MARK = _head(_guard.WATCH_REASON)
COVERED_MARK = _head(_guard.COVERED_REASON)
DETACHED_LOOP_MARK = _head(_guard.DETACHED_LOOP_REASON)
BACKGROUND_LOOP_MARK = _head(_guard.BACKGROUND_LOOP_REASON)
SIBLING_ADVISORIES = ("[tres-script-strip-guard]", "[bash-length]")  # other sub-hooks' advisories
STATE = tempfile.mkdtemp(prefix="fwg_state_")
atexit.register(shutil.rmtree, STATE, ignore_errors=True)


PROJECTS = tempfile.mkdtemp(prefix="fwg_projects_")
atexit.register(shutil.rmtree, PROJECTS, ignore_errors=True)
RECORDED = tempfile.mkdtemp(prefix="fwg_recorded_")
atexit.register(shutil.rmtree, RECORDED, ignore_errors=True)


PLANT_LOCK = threading.Lock()


def plant_durations(name, seconds):
    """A stamp directory whose harness_proof_durations.json holds `seconds` ({proof basename: seconds})."""
    folder = os.path.join(RECORDED, name)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "harness_proof_durations.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(seconds, fh)
    return os.path.join(folder, "harness_tests_stamp.json")


def plant_transcript(session, agent, home):
    """The orchestrator's transcript path, with this subagent's .meta.json where the runtime writes it: an Agent-tool
    subagent's under <session>/subagents/, a Workflow job's under <session>/subagents/workflows/<run>/."""
    sub = os.path.join(PROJECTS, session, "subagents")
    meta_dir = sub if home == "agent" else os.path.join(sub, "workflows", "wf_plant-001")
    os.makedirs(meta_dir, exist_ok=True)
    meta = os.path.join(meta_dir, "agent-%s.meta.json" % agent)
    with PLANT_LOCK:  # cases run on threads: write once, whole, never over a file a child may be reading
        if not os.path.exists(meta):
            with open(meta + ".tmp", "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"agentType": "lane-author" if home == "workflow" else "general-purpose"}, fh)
            os.replace(meta + ".tmp", meta)
    return os.path.join(PROJECTS, session + ".jsonl")


def pmap(fn, items):
    """fn over items in order. A case owns the process's environment and directory while it runs, so cases cannot
    run at once; each is a guard call in this process, milliseconds apiece."""
    return [fn(item) for item in items]


@dataclass(frozen=True)
class Call:
    command: str
    background: bool = False
    tool: str = "Bash"
    agent: str = ""
    agent_type: str = "workflow-subagent"
    entrypoint: str = "cli"
    timeout_ms: int | None = None
    session: str = "fwg00001"
    skew_s: int = 0
    home: str = ""  # "agent" or "workflow": where the planted transcript keeps this subagent's .meta.json
    stamp: str = ""  # HARNESS_TEST_STAMP: the planted stamp path whose directory holds the recorded durations
    transcript: str = ""  # the orchestrator's transcript path, when the case plants one (W2)
    monitor_ms: int | None = None  # a Monitor call's requested `timeout_ms`
    ttl: str = ""  # CLAUDE_CODE_PROMPT_CACHE_TTL: the child's prompt-cache lifetime, when its launcher sets one
    sidecar: str = ""  # CLAUDE_CODE_SIDECAR: a seat launcher's child sets it, which makes the caller never woken
    mode: str = ""  # permission_mode: "auto" turns a rewrite into a deny the dispatcher prints


def payload_for(call):
    payload = {"session_id": call.session, "hook_event_name": "PreToolUse", "tool_name": call.tool,
               "tool_input": {"command": call.command, "run_in_background": call.background}}
    if call.timeout_ms is not None:
        payload["tool_input"]["timeout"] = call.timeout_ms
    if call.monitor_ms is not None:
        payload["tool_input"]["timeout_ms"] = call.monitor_ms
    if call.mode:
        payload["permission_mode"] = call.mode
    if call.agent:
        payload.update(agent_id=call.agent, agent_type=call.agent_type)
    if call.home:
        payload["transcript_path"] = plant_transcript(call.session, call.agent, call.home)
    elif call.transcript:
        payload["transcript_path"] = call.transcript
        payload["cwd"] = ROOT
    return payload


@contextlib.contextmanager
def call_env(call):
    """The caller's environment and directory for one call: the hook state in the temp dir, the entrypoint and
    project the payload names, no delegate marker of this process, and a clock skew where the case asks.
    Put back after, so cases never see each other's state."""
    saved, here = dict(os.environ), os.getcwd()
    os.environ.update({"HARNESS_HOOK_STATE_DIR": STATE, "CLAUDE_CODE_ENTRYPOINT": call.entrypoint,
                       "CLAUDE_PROJECT_DIR": REPO, "CLAUDE_CODE_SIDECAR": call.sidecar})
    if call.stamp:
        os.environ["HARNESS_TEST_STAMP"] = call.stamp
    else:
        os.environ.pop("HARNESS_TEST_STAMP", None)
    if call.ttl:
        os.environ["CLAUDE_CODE_PROMPT_CACHE_TTL"] = call.ttl
    else:
        os.environ.pop("CLAUDE_CODE_PROMPT_CACHE_TTL", None)
    # A fresh hook process reads the stamp and the recorded durations from the environment at import; this process
    # imported once, so it takes the call's stamp the way that import would.
    runner = sys.modules.get("harness_tests")
    if runner is not None:
        runner.STAMP_PATH = os.environ.get("HARNESS_TEST_STAMP") or runner._DEFAULT_STAMP
        runner.DURATIONS_PATH = None
    os.chdir(REPO)
    real_time = time.time
    try:
        if call.skew_s:
            time.time = lambda: real_time() + call.skew_s
        yield
    finally:
        time.time = real_time
        os.environ.clear()
        os.environ.update(saved)
        os.chdir(here)


def short_clamp():
    """The clamp of a child with no 1-hour cache: `wait_clamp_ms` read with the cache lifetime cleared, so the
    expected value never depends on the cache this process itself runs on."""
    with call_env(Call("true")):
        return _guard.wait_clamp_ms()


def guard_run(call):
    """The guard's `main()` on the call's payload in this process: (exit code, stdout, stderr)."""
    saved = (sys.stdin, sys.stdout, sys.stderr)
    out, err = io.StringIO(), io.StringIO()
    sys.stdin = io.StringIO(json.dumps(payload_for(call)))
    sys.stdout, sys.stderr = out, err
    try:
        with call_env(call):
            try:
                code = _guard.main()
            except BaseException:  # noqa: BLE001 - a crashed hook is CRASH, never allow
                return 1, "", traceback.format_exc()
    finally:
        sys.stdin, sys.stdout, sys.stderr = saved
    return (code if isinstance(code, int) else 0), out.getvalue(), err.getvalue()


def channel(call, raw=False):
    """One guard decision, in process, classified on the channel it emits."""
    code, stdout, stderr = guard_run(call)
    return _classify(call, code, stdout, stderr, raw)


def channel_spawned(call, raw=False):
    """One call through the dispatch script the settings register, spawned as the client does: the transport."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", HARNESS_HOOK_STATE_DIR=STATE,
               CLAUDE_CODE_ENTRYPOINT=call.entrypoint, CLAUDE_PROJECT_DIR=REPO, CLAUDE_CODE_SIDECAR=call.sidecar)
    if call.stamp:
        env["HARNESS_TEST_STAMP"] = call.stamp
    if call.ttl:
        env["CLAUDE_CODE_PROMPT_CACHE_TTL"] = call.ttl
    else:
        env.pop("CLAUDE_CODE_PROMPT_CACHE_TTL", None)  # the caller's own cache lifetime is not this call's
    r = subprocess.run([sys.executable, DISPATCH], input=json.dumps(payload_for(call)), capture_output=True,
                       text=True, encoding="utf-8", timeout=120, env=env, cwd=REPO)
    return _classify(call, r.returncode, r.stdout, r.stderr, raw)


def _classify(call, code, stdout, stderr, raw=False):
    if code not in (0, 2) or "Traceback" in stderr:
        return "CRASH", stderr[-300:]
    try:
        out = json.loads(stdout or "{}").get("hookSpecificOutput") or {}
    except ValueError:
        out = {}
    if raw:
        return code, out, stderr
    text = (out.get("permissionDecisionReason") or "") + stderr
    if out.get("permissionDecision") == "deny" or code == 2:
        if POLL_MARK in text:
            return "deny-poll", text
        if BLIND_MARK in text:
            return "deny-blind", text
        if MONITOR_MARK in text:
            return "deny-monitor", text
        if WATCH_MARK in text:
            return "deny-watch", text
        if COVERED_MARK in text:
            return "deny-covered", text
        if DETACHED_LOOP_MARK in text:
            return "deny-detached-loop", text
        if BACKGROUND_LOOP_MARK in text:
            return "deny-background-loop", text
        return "deny-other", text
    updated = out.get('updatedInput') or {}
    if updated.get('command', '').startswith('/usr/bin/timeout '):
        wake = _head(_guard.WAKE_NOTE) in (out.get('additionalContext') or '')
        return 'rewrite-deadline+wake' if wake else 'rewrite-deadline', json.dumps(updated) + (out.get('additionalContext') or '')
    if updated.get('run_in_background') and not call.background:
        return 'rewrite-background', json.dumps(updated)
    if 'timeout' in updated and updated['timeout'] != call.timeout_ms:
        return 'rewrite-timeout', json.dumps(updated)
    command = updated.get('command') or ''
    if command and command != call.command:
        return 'rewrite-blind', json.dumps(updated) + (out.get('additionalContext') or '')
    context = out.get("additionalContext") or ""
    if BATCH_MARK in context:
        return "advise-batch", context
    if any(mark in context for mark in NO_WAKE_MARKS):
        return "advise", context
    if context and not any(mark in context for mark in SIBLING_ADVISORIES):
        return "other-context", context
    return "pass", ""


LOOP = "until [ -f x.exit ]; do sleep 20; done; cat x.exit"
CASES = [  # (label, Call, want)
    ("a foreground until-sleep loop passes at the default timeout", Call(LOOP), "pass"),
    ("a foreground while-sleep loop passes at the default timeout", Call("while ! grep -q DONE out.txt; do sleep 5; done"), "pass"),
    ("a PowerShell while loop with Start-Sleep passes at the default timeout",
     Call("while (-not (Test-Path x.exit)) { Start-Sleep -Seconds 10 }", tool="PowerShell"), "pass"),
    ("the same loop backgrounded with no timeout gets a deadline its own command enforces: an interactive session's "
     "client enforces no timeout on a background call (a claude -p child's does, but its loop is denied first)", Call("until [ -f x.exit ]; do sleep 20; done", background=True), "rewrite-deadline"),
    ("a backgrounded PowerShell wait loop passes: no command-level deadline wrapper exists there",
     Call("while (-not (Test-Path x.exit)) { Start-Sleep -Seconds 10 }", tool="PowerShell", background=True), "pass"),
    ("the same loop as a Monitor passes", Call("until [ -f x.exit ]; do sleep 20; done", tool="Monitor"), "pass"),
    ("a while-read loop with no sleep passes",
     Call("git status --short | while read l; do echo \"$l\"; done"), "pass"),
    ("a command that only names sleep passes", Call("grep -n 'sleep' hooks/x.py"), "pass"),
    ("prose 'until' plus a brace and a sleep call in a heredoc passes",
     Call("python3 - <<'EOF'\n\"\"\"Block until both floors clear.\"\"\"\nx = '{0}'.format(1)\nsleep(poll)\nEOF"), "pass"),
    ("a heredoc fed to python is data: a wait-loop recipe quoted inside it passes",
     Call("python3 - <<'EOF'\nmsg = '`until <done-test>; do sleep 30; done` with a Bash timeout'\nprint(msg)\nEOF"), "pass"),
    ("a heredoc fed to bash is shell code: its short wait loop passes",
     Call("bash <<'EOF'\nuntil [ -f x.exit ]; do sleep 20; done\nEOF"), "pass"),
    ("a short loop after a python heredoc passes",
     Call("python3 - <<'EOF'\nprint(1)\nEOF\nuntil [ -f x.exit ]; do sleep 20; done"), "pass"),
    ("a loop fed to python stays data beside an 8 KB line: a backgrounded call gets no deadline for it",
     Call("echo " + "x" * 8000 + "\npython3 - <<'EOF'\nuntil [ -f x ]; do sleep 20; done\nEOF", background=True), "pass"),
    ("a short multi-line bash loop with sleep passes",
     Call("until [ -f x.exit ]; do\n  echo waiting\n  sleep 20\ndone"), "pass"),
    ("a delegate's foreground wait loop passes: it has no user to block and no wake",
     Call(LOOP, agent="agent-loop"), "pass"),
    ("a delegate's PowerShell wait loop passes",
     Call("while (-not (Test-Path x.exit)) { Start-Sleep -Seconds 10 }", tool="PowerShell", agent="agent-loop"), "pass"),
    ("a delegate that backgrounds a job is told no completion notification will reach it",
     Call("python3 run_proof.py > out.log 2>&1", background=True, agent="agent-bg"), "advise"),
    ("the orchestrator backgrounding a job gets no such advisory",
     Call("python3 run_proof.py > out.log 2>&1", background=True), "pass"),
    # The real case: an SDK install held the turn at a raised 600 s timeout while
    # independent setup phases waited.
    ("the orchestrator's untimed foreground job with a raised timeout is clamped to the default",
     Call("winget install --id Microsoft.DotNet.SDK.10 --silent --accept-package-agreements", timeout_ms=600000,
          session="fwg00041"), "rewrite-timeout"),
    ("...a PowerShell job with a raised timeout too",
     Call("Install-Module Pester -Force", tool="PowerShell", timeout_ms=300000, session="fwg00041"), "rewrite-timeout"),
    ("must-allow: the same job at the default timeout stays in the foreground",
     Call("winget install --id Microsoft.DotNet.SDK.10 --silent", session="fwg00042"), "pass"),
    ("must-allow: a timeout set to exactly the default stays in the foreground",
     Call("dotnet build App.csproj", timeout_ms=120000, session="fwg00042"), "pass"),
    ("must-allow: a shorter timeout stays in the foreground",
     Call("dotnet build App.csproj", timeout_ms=60000, session="fwg00042"), "pass"),
    ("a delegate's raised timeout is clamped to the cache bound: no wake reaches it, so one bounded call is its wait",
     Call("winget install --id Git.Git --silent", agent="agent-build", timeout_ms=600000, session="fwg00043"),
     "rewrite-timeout"),
    ("a print-mode child's raised timeout is clamped to the cache bound too",
     Call("winget install --id Git.Git --silent", agent_type="", entrypoint="sdk-cli", timeout_ms=600000,
          session="fwg00043"), "rewrite-timeout"),
]

# (label, Call, want): the wake depends on the caller kind.
RUN_PROOF = "python3 run_proof.py > out.log 2>&1"
# The wait recipe guards/common.md teaches, exactly as a Workflow lane ran it.
RECIPE = ('until [ -s "C:/x/tasks/b9yt20qp6.output" ]; do sleep 20; done; tail -c 1500 "C:/x/tasks/b9yt20qp6.output"')
KIND_CASES = [
    ("an Agent-tool subagent's short foreground wait loop passes",
     Call(LOOP, agent="agent-tool", agent_type="general-purpose", session="fwg00009", home="agent"), "pass"),
    ("an Agent-tool subagent that backgrounds a job gets no no-wake advisory",
     Call(RUN_PROOF, background=True, agent="agent-tool", agent_type="general-purpose", session="fwg00009",
          home="agent"), "pass"),
    ("a Workflow job with a generated agent type (lane-author) runs the taught wait recipe at 270 s: it passes",
     Call(RECIPE, agent="agent-wfjob", agent_type="lane-author", session="fwg00015", home="workflow", timeout_ms=270000),
     "pass"),
    ("...the same job's 600 s wait loop is clamped to the 5-minute cache bound",
     Call(RECIPE, agent="agent-wfjob", agent_type="lane-author", session="fwg00015", home="workflow", timeout_ms=600000),
     "rewrite-timeout"),
    ("...and its backgrounded job draws the no-wake advisory",
     Call(RUN_PROOF, background=True, agent="agent-wfjob", agent_type="lane-author", session="fwg00015", home="workflow"),
     "advise"),
    ("a subagent with a named type whose .meta.json is not found counts as never woken: the recipe passes",
     Call(RECIPE, agent="agent-nometa", agent_type="lane-author", session="fwg00016", timeout_ms=270000), "pass"),
    ("the orchestrator's short foreground wait loop passes", Call(RECIPE, session="fwg00016"), "pass"),
    ("a print-mode (claude -p) child's foreground wait loop passes: the session ends at its turn's end",
     Call(LOOP, agent_type="", entrypoint="sdk-cli", session="fwg00009"), "pass"),
    ("a print-mode child that backgrounds a job is told no completion notification will reach it",
     Call(RUN_PROOF, background=True, agent_type="", entrypoint="sdk-cli", session="fwg00009"), "advise"),
]


# The advisory for a woken caller's foreground proof batch: a runner `--close`/`--all`/no-mode run, or direct proofs whose
# recorded seconds sum over the call's own timeout (the Bash default when it sets none). A batch that ends inside the call
# costs no wake, so it stays silent. It is context only, never a deny.
def plant_repo():
    """A git repo with one dir-scanning proof and one staged hooks file: `--staged` selects the proof through it."""
    repo = tempfile.mkdtemp(prefix="fwg_repo_")
    atexit.register(shutil.rmtree, repo, ignore_errors=True)
    for rel in (".claude/tests/test_hook_state.py", ".claude/hooks/planted_hook.py"):
        os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
        with open(os.path.join(repo, rel), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("pass\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", ".claude/hooks/planted_hook.py"], cwd=repo, check=True)
    return repo


REPO = plant_repo()
# The project the hook runs in: every dispatch child starts here and a payload's `cwd` names it, so the sub-hooks'
# git reads (ls-files, rev-parse) land in this planted repository, never in the checkout holding the proof. A runner
# `--for` names its path in this repository's hooks (`REPO_ARG`), so the proofs it selects come from here too.
ROOT = REPO.replace("\\", "/")
REPO_ARG = " --repo " + ROOT
PLANTED_HOOK = ".claude/hooks/planted_hook.py"
os.chdir(REPO)  # a child the proof starts without its own `cwd` (the probe, a pooled case) inherits the planted project too
RUNNER = "python3 .claude/scripts/harness_tests.py"
SLOW = plant_durations("slow", {"test_fwg_plant_a.py": 80, "test_fwg_plant_b.py": 60, "test_hook_state.py": 150})
MID = plant_durations("mid", {"test_fwg_plant_a.py": 20, "test_fwg_plant_b.py": 15})
FAST = plant_durations("fast", {"test_fwg_plant_a.py": 8})
NONE_RECORDED = plant_durations("none", {})
BATCH_CASES = [
    ("a foreground runner --close draws the batch advisory", Call(RUNNER + " --close", stamp=NONE_RECORDED), "advise-batch"),
    ("a foreground runner --all draws the batch advisory", Call(RUNNER + " --all", stamp=NONE_RECORDED), "advise-batch"),
    ("a runner with no mode draws the batch advisory", Call(RUNNER, stamp=NONE_RECORDED), "advise-batch"),
    ("an env-prefixed runner --close draws the batch advisory",
     Call("HARNESS_NO_PASS_CACHE=1 " + RUNNER + " --close", stamp=NONE_RECORDED), "advise-batch"),
    ("a runner reached after `cd .claude &&` draws the batch advisory",
     Call("cd .claude && python3 scripts/harness_tests.py --close", stamp=NONE_RECORDED), "advise-batch"),
    ("the py launcher draws the batch advisory", Call("py .claude/scripts/harness_tests.py --close", stamp=NONE_RECORDED),
     "advise-batch"),
    ("a runner --for whose selected proofs sum over the call's timeout draws the advisory",
     Call(RUNNER + " --for " + PLANTED_HOOK + REPO_ARG, stamp=SLOW), "advise-batch"),
    ("a runner --proofs-for whose selected proofs sum over the call's timeout draws the advisory",
     Call(RUNNER + " --proofs-for " + PLANTED_HOOK + REPO_ARG, stamp=SLOW), "advise-batch"),
    ("direct proofs recorded at 80 s and 60 s draw the advisory",
     Call("python3 .claude/tests/test_fwg_plant_a.py && python3 .claude/tests/test_fwg_plant_b.py", stamp=SLOW),
     "advise-batch"),
    ("direct proofs chained with a shell and a node runner sum too",
     Call("bash .claude/tests/test_fwg_plant_a.py; node .claude/tests/test_fwg_plant_b.py", stamp=SLOW), "advise-batch"),
    ("a PowerShell -File proof batch sums too",
     Call("pwsh -File .claude/tests/test_fwg_plant_a.py; pwsh -File .claude/tests/test_fwg_plant_b.py", stamp=SLOW,
          tool="PowerShell"), "advise-batch"),
    ("must-allow: grep naming the runner", Call("grep -n harness_tests.py .claude/rules/harness_tooling.md", stamp=NONE_RECORDED), "pass"),
    ("must-allow: cat of a proof", Call("cat .claude/tests/test_fwg_plant_a.py", stamp=SLOW), "pass"),
    ("must-allow: git show of a proof", Call("git show HEAD:.claude/tests/test_fwg_plant_a.py", stamp=SLOW), "pass"),
    ("must-allow: an echo quoting the runner command", Call('echo "python3 .claude/scripts/harness_tests.py --close"',
                                                           stamp=NONE_RECORDED), "pass"),
    ("must-allow: a python heredoc that only mentions the runner",
     Call("python3 - <<'EOF'\nprint('.claude/scripts/harness_tests.py --close')\nEOF", stamp=NONE_RECORDED), "pass"),
    ("must-allow: a python -c program whose string quotes the runner after an `&&`",
     Call("python3 -c \"\na='cd x && " + RUNNER + " --for .claude/hooks/foreground_wait_guard.py 2>&1 | tail -8'\n"
          "print(a)\"", stamp=SLOW), "pass"),
    ("must-allow: a python -c program's sys.argv naming a proof",
     Call("python3 -c \"print(__import__('sys').argv)\" .claude/tests/test_hook_state.py", stamp=SLOW), "pass"),
    ("must-allow: a tool that takes proof paths as its arguments runs none of them",
     Call("python3 .claude/tools/baseline_sync.py judge .claude/tests/test_hook_state.py --verdict push", stamp=SLOW), "pass"),
    ("pytest run as a module executes every proof path it is given",
     Call("python3 -m pytest .claude/tests/test_hook_state.py", stamp=SLOW), "advise-batch"),
    ("must-allow: runner --help", Call(RUNNER + " --help", stamp=NONE_RECORDED), "pass"),
    ("must-allow: the retired runner --hash is rejected by the parser and stays silent",
     Call(RUNNER + " --hash", stamp=NONE_RECORDED), "pass"),
    ("must-allow: runner --tiers", Call(RUNNER + " --tiers", stamp=NONE_RECORDED), "pass"),
    ("must-allow: direct proofs recorded at 20 s and 15 s end inside the default call timeout: no wake to save",
     Call("python3 .claude/tests/test_fwg_plant_a.py && python3 .claude/tests/test_fwg_plant_b.py", stamp=MID), "pass"),
    ("must-allow: a 140 s batch whose call sets a 600 s timeout fits that call",
     Call("python3 .claude/tests/test_fwg_plant_a.py && python3 .claude/tests/test_fwg_plant_b.py", stamp=SLOW,
          timeout_ms=600000), "pass"),
    ("a proof with no recorded time at a raised timeout is untimed: its timeout is clamped to the default",
     Call("python3 .claude/tests/test_fwg_plant_a.py", stamp=NONE_RECORDED, timeout_ms=600000), "rewrite-timeout"),
    ("a runner --close at a raised timeout is clamped: the whole battery has no recorded fit",
     Call(RUNNER + " --close", stamp=NONE_RECORDED, timeout_ms=600000), "rewrite-timeout"),
    ("must-allow: one direct proof recorded under the call timeout (the RED-first inner loop)",
     Call("python3 .claude/tests/test_fwg_plant_a.py", stamp=FAST), "pass"),
    ("must-allow: one direct proof recorded at exactly the default call timeout",
     Call("python3 .claude/tests/test_fwg_plant_a.py", stamp=plant_durations("edge", {"test_fwg_plant_a.py": 120})), "pass"),
    ("must-allow: a direct proof with no recorded time", Call("python3 .claude/tests/test_fwg_plant_a.py", stamp=NONE_RECORDED),
     "pass"),
    ("must-allow: a runner --for whose selected proofs have no recorded time",
     Call(RUNNER + " --for " + PLANTED_HOOK + REPO_ARG, stamp=NONE_RECORDED), "pass"),
    ("must-allow: a backgrounded runner --close", Call(RUNNER + " --close", background=True, stamp=NONE_RECORDED), "pass"),
    ("must-allow: a Workflow subagent's foreground --close batch (one bounded call is its wait)",
     Call(RUNNER + " --close", agent="agent-batch", stamp=NONE_RECORDED, session="fwg00031"), "pass"),
    ("must-allow: a print-mode child's foreground --close batch",
     Call(RUNNER + " --close", agent_type="", entrypoint="sdk-cli", stamp=NONE_RECORDED, session="fwg00031"), "pass"),
    ("a short wait loop after a foreground batch keeps the batch advisory",
     Call(RUNNER + " --close; until [ -f x ]; do sleep 30; done", stamp=NONE_RECORDED), "advise-batch"),
]


BATCH_CASES += [
    ("must-allow: the retired runner --staged is a rejected line and stays silent",
     Call(RUNNER + " --staged --repo " + REPO.replace("\\", "/"), stamp=SLOW), "pass"),
    ("a runner --for --repo reads the named repo's proofs",
     Call(RUNNER + " --for .claude/hooks/planted_hook.py --repo " + REPO.replace("\\", "/"), stamp=SLOW), "advise-batch"),
    ("must-allow: a runner --for with the same proof recorded fast",
     Call(RUNNER + " --for .claude/hooks/planted_hook.py --repo " + REPO.replace("\\", "/"),
          stamp=plant_durations("quick", {"test_hook_state.py": 2})),
     "pass"),
]


def test_a_never_woken_callers_clamp_leaves_the_command_as_sent_and_a_seat_child_is_one():
    """Three decisions the retired base proof held and the merged cases left unasserted: a never-woken caller's long
    foreground call is clamped to the cache bound and keeps its command as sent (the client records the exit line
    itself); a proof batch whose recorded time exceeds the raised timeout is clamped to the default; and a seat
    launcher's child (entrypoint cli with CLAUDE_CODE_SIDECAR set) is a never-woken caller, clamped the same way."""
    render = "node design/live/frames.mjs --out /tmp/a1"
    code, out, _err = channel(Call(render, agent_type="", entrypoint="sdk-cli", timeout_ms=600000, session="fwg00061"),
                             raw=True)
    updated = out.get("updatedInput") or {}
    assert code == 0 and updated.get("timeout") == _guard.SUBAGENT_WAIT_MS, updated
    assert not updated.get("run_in_background"), updated
    assert updated.get("command") == render, updated

    batch = "python3 .claude/tests/test_fwg_plant_a.py && python3 .claude/tests/test_fwg_plant_b.py"
    code, out, _err = channel(Call(batch, stamp=SLOW, timeout_ms=130000, session="fwg00062"), raw=True)
    updated = out.get("updatedInput") or {}
    assert code == 0 and updated.get("timeout") == _guard.BASH_DEFAULT_MS, updated

    code, out, _err = channel(Call(render, entrypoint="cli", sidecar="deepseek", timeout_ms=600000, session="fwg00063"),
                              raw=True)
    updated = out.get("updatedInput") or {}
    assert code == 0 and updated.get("timeout") == _guard.SUBAGENT_WAIT_MS, updated
    # The same call without the seat marker is the interactive orchestrator, clamped to the default instead.
    code, out, _err = channel(Call(render, entrypoint="cli", timeout_ms=600000, session="fwg00064"), raw=True)
    assert (out.get("updatedInput") or {}).get("timeout") == _guard.BASH_DEFAULT_MS, out


def poll_series(label, commands, agent, session, want_last, results, **call_fields):
    """Send each command in order; every call but the last must pass, the last must be want_last."""
    got = [channel(Call(c, agent=agent, session=session, **call_fields)) for c in commands]
    early = [g for g, _ in got[:-1] if g != "pass"]
    last, text = got[-1]
    ok = not early and last == want_last
    results.append((ok, label, "" if ok else "  (early %s, last %s: %s)" % (early, last, text[:200])))
    return text


def test_a_rewrite_note_rides_every_auto_mode_call_and_one_call_per_window_otherwise():
    """In auto mode the dispatcher returns a rewrite as a deny (`_hook_parts.auto_rewrite_reason`), so the note that
    says why must ride every rewrite, or the second deny in a window names no reason. Outside auto mode the rewrite
    applies silently and its note lands once per window."""
    for mode, session, want in (("auto", "fwg-auto-raised", [True, True]), ("", "fwg-dflt-raised", [True, False])):
        got = []
        for _ in want:
            code, out, err = channel(Call("echo hi", timeout_ms=300000, session=session, mode=mode), raw=True)
            assert code == 0 and out.get("updatedInput", {}).get("timeout") == 120000, (mode, out, err)
            got.append("[wait] Clamped this call's 300000 ms timeout" in (out.get("additionalContext") or ""))
        assert got == want, (mode, got)


def test_s9_wait_rewrites():
    long_calls = (
        (Call(LOOP, timeout_ms=600000, session='s9-long-main'), {'run_in_background': True}),
        (Call(LOOP, agent='worker', timeout_ms=600000, session='s9-long-agent'), {'timeout': 270000}),
        (Call(LOOP, entrypoint='sdk-cli', timeout_ms=700000, session='s9-long-child'), {'timeout': 270000}),
    )
    short_calls = (Call(LOOP, timeout_ms=270000, session='s9-short-main'),
                   Call(LOOP, entrypoint='sdk-cli', timeout_ms=270000, session='s9-short-child'))
    bg_calls = (
        (Call(LOOP, background=True, timeout_ms=7200000, session='s9-bg-main'), {}),
        (Call(LOOP, background=True, session='s9-bg-omitted'), {}),
        (Call(LOOP, background=True, timeout_ms=1800000, session='s9-bg-short'), {}),
        (Call(LOOP, timeout_ms=7200000, session='s9-bg-rewrite'), {'run_in_background': True}),
    )
    wrapped = "/usr/bin/timeout 3000 bash -c '%s'" % LOOP
    untouched_calls = (Call(RUN_PROOF, background=True, timeout_ms=7200000, session='s9-bg-job'),
                       Call(wrapped, background=True, session='s9-bg-wrapped'))
    every = [c for c, _ in long_calls] + list(short_calls) + [c for c, _ in bg_calls] + list(untouched_calls)
    raws = dict(zip((id(c) for c in every), pmap(lambda c: channel(c, raw=True), every)))
    for call, want in long_calls:
        code, out, err = raws[id(call)]
        assert code == 0 and out.get('permissionDecision') != 'deny', (out, err)
        updated = out['updatedInput']
        # a backgrounded orchestrator loop is wrapped in its deadline (asserted below); a clamped one keeps its text
        assert updated['command'] == LOOP or shlex.split(updated['command'])[-1] == LOOP, updated
        for key, value in want.items():
            assert updated[key] == value
        if call.agent or call.entrypoint == 'sdk-cli':
            assert not updated.get('run_in_background')
    for call in short_calls:
        code, out, err = raws[id(call)]
        assert code == 0 and out.get('permissionDecision') != 'deny', (out, err)
        assert 'updatedInput' not in out
    # The orchestrator's backgrounded wait loop ends inside its one-hour prompt cache. An interactive session's client
    # enforces no timeout on a background call, so the deadline is the command's own: `timeout <check-in s> bash -c '<loop>'`, exit 124.
    for call, want in bg_calls:
        code, out, err = raws[id(call)]
        assert code == 0 and out.get('permissionDecision') != 'deny', (out, err)
        updated = out.get('updatedInput') or {}
        words = shlex.split(updated.get('command', ''))
        assert words[:4] == ['/usr/bin/timeout', '3000', 'bash', '-c'] and words[4:] == [LOOP], (call, updated)
        assert '3000 s' in out.get('additionalContext', ''), (call, out)
        for key, value in want.items():
            assert updated.get(key) == value, (call, key, updated)
    for call in untouched_calls:
        code, out, err = raws[id(call)]
        assert code == 0 and 'updatedInput' not in out, (call, out, err)


# The real case: a bound-proof run backgrounded with its output redirected to
# for_all.log, then a long foreground wait on that log while the job still ran.
W2_LAUNCH = ('cd "%s" && python3 .claude/scripts/harness_tests.py --for a.py > .claude/scratch/doctrine_diet/for_all.log '
             '2>&1; echo "rc=$?"; tail -25 .claude/scratch/doctrine_diet/for_all.log' % ROOT)
W2_WAIT = ('cd "%s" && until [ -s .claude/scratch/doctrine_diet/for_all.log ] && grep -qE "^(SUMMARY|RESULT|TOTAL)|passed.*failed|proofs:" '
           '.claude/scratch/doctrine_diet/for_all.log; do sleep 30; done; tail -5 .claude/scratch/doctrine_diet/for_all.log' % ROOT)
W2_OUTPUT = os.path.join(PROJECTS, "tasks", "bg10o280k.output")


def plant_background(name, command, task="bg10o280k", done=False, sidechain=False, tool="Bash", ended_by=""):
    """A transcript holding one run_in_background launch (its tool_use row and the tool_result row naming its task id),
    and, when `done`, the completion notification row the runtime delivers."""
    use = "toolu_%s" % task
    rows = [
        {"type": "assistant", "isSidechain": sidechain, "cwd": ROOT, "timestamp": "2026-10-12T15:56:31.057Z",
         "message": {"content": [{"type": "tool_use", "id": use, "name": tool, "input": {
             "command": command, "description": "Run bound proofs", "run_in_background": True}}]}},
        {"type": "user", "isSidechain": sidechain, "timestamp": "2026-10-12T15:56:31.627Z",
         "toolUseResult": {"backgroundTaskId": task},
         "message": {"content": [{"type": "tool_result", "tool_use_id": use, "content":
             "Command running in background with ID: %s. Output is being written to: %s. You will be notified when it "
             "completes." % (task, W2_OUTPUT)}]}},
    ]
    if done:
        rows.append({"type": "user", "timestamp": "2026-10-12T16:16:03.083Z", "message": {"content":
            "<task-notification>\n<task-id>%s</task-id>\n<status>%s</status>\n</task-notification>" % (task, ended_by or "completed")}})
    path = os.path.join(PROJECTS, "%s.jsonl" % name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def w2_cases():
    live = plant_background("w2-live", W2_LAUNCH)
    ended = plant_background("w2-ended", W2_LAUNCH, done=True)
    killed = plant_background("w2-killed", W2_LAUNCH, done=True, ended_by="killed")
    side = plant_background("w2-side", W2_LAUNCH, sidechain=True)
    quiet = plant_background("w2-quiet", 'cd "%s" && python3 -c "print(1)"' % ROOT)
    tee = plant_background("w2-tee", 'cd "%s" && make 2>&1 | tee -a out/build.log' % ROOT)
    nullsink = plant_background("w2-null", 'cd "%s" && make > /dev/null 2>&1' % ROOT)
    other = plant_background("w2-other", W2_LAUNCH.replace("for_all.log", "other.log"))
    outwait = "until grep -q END '%s'; do sleep 30; done" % W2_OUTPUT.replace("\\", "/")
    cases = [
        ("a long foreground wait on a log a live background task of this session writes still backgrounds, with an advisory",
         Call(W2_WAIT, timeout_ms=600000, session="w2a", transcript=live), "rewrite-deadline+wake"),
        ("the same wait after the task's completion notification backgrounds as before",
         Call(W2_WAIT, timeout_ms=600000, session="w2b", transcript=ended), "rewrite-deadline"),
        ("a task stopped with TaskStop (killed notification) no longer wakes: the wait backgrounds",
         Call(W2_WAIT, timeout_ms=600000, session="w2c", transcript=killed), "rewrite-deadline"),
        ("a background launch from a subagent's sidechain is not this session's: the wait backgrounds",
         Call(W2_WAIT, timeout_ms=600000, session="w2d", transcript=side), "rewrite-deadline"),
        ("a wait on a file nothing of this session writes still backgrounds",
         Call(W2_WAIT, timeout_ms=600000, session="w2e", transcript=other), "rewrite-deadline"),
        ("a live background task that writes no file leaves the wait backgrounded",
         Call(W2_WAIT, timeout_ms=600000, session="w2f", transcript=quiet), "rewrite-deadline"),
        ("a `> /dev/null` redirect is no write target", Call(
            "until [ -s /dev/null ]; do sleep 30; done", timeout_ms=600000, session="w2g", transcript=nullsink), "rewrite-deadline"),
        ("a `tee -a` target counts as a write target", Call(
            'until grep -q DONE out/build.log; do sleep 30; done', timeout_ms=600000, session="w2h", transcript=tee), "rewrite-deadline+wake"),
        ("the task's own output file counts as a write target", Call(
            outwait, timeout_ms=600000, session="w2i", transcript=live), "rewrite-deadline+wake"),
        ("a wait with a transcript that holds no launch backgrounds",
         Call(W2_WAIT, timeout_ms=600000, session="w2j", transcript=os.path.join(PROJECTS, "absent.jsonl")), "rewrite-deadline"),
        ("a short wait on the live task's log stays foreground (under the conversion bound)",
         Call(W2_WAIT, timeout_ms=270000, session="w2k", transcript=live), "pass"),
        ("a never-woken child's wait is untouched by the live-task rule (it is clamped, never denied)",
         Call(W2_WAIT, entrypoint="sdk-cli", timeout_ms=270000, session="w2l", transcript=live), "pass"),
    ]
    return cases


F6961 = ('cd "C:/x/App" && python3 .claude/tools/lens_briefs.py prepare --spec '
         '.claude/scratch/sa_batches/bench-1/spec.json --out .claude/scratch/sa_batches/bench-1 > '
         '.claude/scratch/sa_batches/bench-1/prepare.log 2>&1; echo rc=$?; grep -v "^next: " '
         '.claude/scratch/sa_batches/bench-1/prepare.log | cut -c1-260 | tail -14')
F7811 = ('cd "C:/x/App" && W=.claude/worktrees/redcheck-0123abcd; '
         'git -C $W status --short | head -3; git -C $W checkout -q --detach $(git rev-parse HEAD) && git -C $W log --oneline -1 '
         '&& cd $W && for t in test_bench_fail_loud_lint.py test_bench_tracer_t2.py test_results_collect_identity.py; do '
         'printf "%s: " $t; timeout 280 python3 .claude/tests/$t > /tmp/rc_$t.log 2>&1; echo "rc=$?"; done')
GATE_OUT = r"C:\x\App\.claude\scratch\test_runs\gate_run_20261013-143505.out"
BLIND_CASES = [  # (label, Call, want): a backgrounded progress-streaming job piped into tail/head reports nothing until it exits
    # Recorded commands that each ran unseen: a trailing stage is dropped for the caller, the rest keep the deny.
    ("blind: background close piped to tail", Call("python3 .claude/scripts/harness_tests.py --close 2>&1 | tail -15",
                                                   background=True), "rewrite-blind"),
    ("blind: background close in a worktree piped to tail",
     Call("cd .claude/worktrees/loop-construct-ports && python3 .claude/scripts/harness_tests.py --close 2>&1 | tail -15",
          background=True), "rewrite-blind"),
    ("blind: background gate watch piped to tail",
     Call('pwsh -NoProfile -File .claude/scripts/regression_gate.ps1 -Watch -Out "%s" 2>&1 | tail -20' % GATE_OUT,
          background=True), "rewrite-blind"),
    ("blind: background --all piped to head", Call("python3 .claude/scripts/harness_tests.py --all | head -5",
                                                   background=True), "rewrite-blind"),
    # Must-allow: the output reaches a file or the live view, the job ends at once, or nothing is backgrounded.
    ("must-allow: background close logged to a file", Call("python3 .claude/scripts/harness_tests.py --close > .claude/scratch/c.log 2>&1",
                                                           background=True), "pass"),
    ("must-allow: background close teed to a file, then tailed",
     Call("python3 .claude/scripts/harness_tests.py --close 2>&1 | tee .claude/scratch/c.log | tail -15", background=True), "pass"),
    ("must-allow: background close with no pipe", Call("python3 .claude/scripts/harness_tests.py --close", background=True), "pass"),
    # The rule binds every backgrounded pipeline, not only a progress-streaming producer: the pipe holds
    # every line until exit and drops the ones past its count.
    ("blind: background runner --help piped to tail", Call("python3 .claude/scripts/harness_tests.py --help | tail -5",
                                                            background=True), "rewrite-blind"),
    ("blind: fan-out status piped to tail", Call("python3 .claude/tools/sidecar_fanout.py --status out | tail -7",
                                                  background=True), "rewrite-blind"),
    ("must-allow: a log followed with tail -f", Call("tail -f .claude/scratch/c.log | grep --line-buffered FAIL",
                                                      background=True), "pass"),
    # A short read is not a long producer: the rule backs a LONG job's output file, which tail/head empty until exit.
    ("must-allow: background git log piped to tail is a short read", Call("git log --oneline | tail -5", background=True), "pass"),
    # Which git calls are short reads is the owner's fact (`_git_options.form`): a call that writes nothing is one, a
    # call that writes is not, whatever its subcommand is called.
    ("must-allow: a background git cherry piped to tail writes nothing", Call("git cherry -v | tail -5", background=True), "pass"),
    ("must-allow: a background git branch list piped to head writes nothing", Call("git branch --list 'a*' | head -5", background=True), "pass"),
    ("must-allow: a background git config read piped to head", Call("git config --get user.name | head -1", background=True), "pass"),
    ("blind: a background git branch delete piped to tail writes", Call("git branch -D x | tail -1", background=True), "rewrite-blind"),
    ("blind: a background git config write piped to tail writes", Call("git config user.name x | tail -1", background=True), "rewrite-blind"),
    ("blind: a background git log written to a file piped to tail writes", Call("git log --output=o.txt | tail -1", background=True), "rewrite-blind"),
    # A git call that runs shell code (`_git_options.code`: a `-c` key that names a command, `rebase -x`) is a runner.
    ("blind: a background git read that runs a -c command piped to tail", Call("git -c core.fsmonitor=./watch.sh status | tail -1", background=True), "rewrite-blind"),
    ("must-allow: a command that only names the runner is a short grep", Call("grep -n harness_tests.py notes.md | tail -3",
                                                                              background=True), "pass"),
    ("must-allow: F6961 verbatim, a script redirected to a file then a grep|cut|tail of its log", Call(F6961, background=True), "pass"),
    ("must-allow: F7811 verbatim, a quick git status|head then a redirected proof loop", Call(F7811, background=True), "pass"),
    ("must-allow: a quick git grep|head -3 before a wait loop", Call(
        "git grep -n X -- Tests | head -3; until [ -f x.exit ]; do sleep 20; done", background=True), "rewrite-deadline"),
    ("blind: a script piped to head is still a long producer", Call("python3 .claude/scratch/wt_classify.py 2>&1 | tail -8",
                                                                     background=True), "rewrite-blind"),
    ("blind: a quick grep first does not excuse a script piped to head later", Call(
        "git grep -n X -- Tests | head -3; python3 long.py 2>&1 | head -5", background=True), "rewrite-blind"),
    ("blind: a stage mid-pipeline keeps the deny", Call(
        "python3 .claude/scripts/harness_tests.py --close 2>&1 | tail -15 | cat", background=True), "deny-blind"),
    ("blind: a stage followed by a command keeps the deny", Call(
        "python3 .claude/scripts/harness_tests.py --close 2>&1 | tail -15; echo rc=$?", background=True), "deny-blind"),
    ("must-allow: foreground fan-out status piped to tail", Call("python3 .claude/tools/sidecar_fanout.py --status out | tail -7"),
     "pass"),
]
# Fan-out shapes meet the dispatch guard first in a planted session, so the predicate itself decides them here.
BLIND_UNIT = [
    # A pipe inside a loop body ends with each iteration, so it streams; a pipe the whole loop feeds does not.
    ("for f in a b; do python3 .claude/tools/x.py $f 2>&1 | head -2; done > out.txt", False),
    ("while read f; do\n  python3 .claude/tools/x.py \"$f\" | tail -1\ndone < list.txt", False),
    ("for f in a b; do python3 .claude/tools/x.py $f; done | tail -5", True),
    ("for f in a b; do echo $f; done; python3 .claude/tools/x.py | tail -3", True),
    # Every backgrounded pipeline into tail/head is blind; the producer's flags no
    # longer matter, so the `--detach`, `--dry-run` and pathspec-commit shapes are denied too.
    ("A=x && python3 .claude/tools/sidecar_fanout.py $A/jobs.json --review --out-dir $A/out 2>&1 | tail -30", True),
    ("python3 .claude/tools/sidecar_fanout.py jobs.json --detach --out-dir out 2>&1 | tail -3", True),
    ("python3 .claude/tools/sidecar_fanout.py jobs.json --dry-run | head -40", True),
    ("git commit -q -F msg.txt -- .claude/tools/review_result.py .claude/tools/sidecar_fanout.py 2>&1 | tail -5", True),
    ("git add -- .claude/scripts/verify.ps1 -Watch | tail -3", True),
    ("pwsh -File .claude/scripts/verify.ps1 -Watch | tail -3", True),
    ("python3 .claude/tools/sidecar_fanout.py jobs.json --dry-run", False),
    ("git grep -n X -- Tests | head -3; until [ -f x.exit ]; do sleep 20; done", False),
    ("git -C $W status --short | head -3", False),
    ("cat notes.md | sed -n 1,5p | tail -2", False),
    ("find .claude/tests -name 'x*' | head -5", False),
    ("python3 a.py | head -3", True),
    ("timeout 280 python3 x.py | tail -3", True),
    ("git push origin main 2>&1 | tail -3", True),
    ("git fetch origin 2>&1 | head -3", True),
    # A pipe inside a command substitution feeds a captured string, never the task's output file.
    ('for f in a.py b.py; do out=$(python3 "$f" 2>&1 | tail -3); echo "== $f $out"; done', False),
    ('for f in a.py; do echo "$f :: $(python3 "$f" 2>&1 | grep -E "^(OK|FAIL)" | tail -3 | tr "\\n" " ")"; done', False),
    ("echo `python3 a.py | head -2`", False),
    ("x=$(git rev-parse HEAD | head -c 8); python3 long.py 2>&1 | tail -5", True),
    ("( python3 long.py ) | tail -5", True),
    # Quoted separators are data: a `;` inside an argument never starts a command.
    ('python3 long.py --reason "a; cat" 2>&1 | tail -1', True),
    ('echo "x; python3 long.py | tail -1"', False),
    # Only stdout reaches the pipe: a stage whose stdout goes elsewhere feeds the later stage nothing.
    ("python3 long.py >&2 | tail -1", False),
    ("python3 long.py 2> err.txt | tail -1", True),
    ("( python3 long.py ) > out.txt | tail -5", False),
    ("{ python3 long.py; } | tail -5", True),
    # In a group, a command whose own stdout goes to a file feeds the pipe nothing; the group's other output does.
    ("(time python3 long.py > run.log 2>&1; echo rc=$?) 2>&1 | tail -5", False),
    ("(python3 long.py 2>&1 || true) | tail -3", True),
    # A command the parser cannot structure is still read by its lexed segments.
    ("python3 -c \"print(1); s = r'```'\" | head -60", True),
    ("while read -r f; do python3 long.py \"$f\" | tail -1; done < <(find . -type f)", False),
]


# --- the guard's own loop, batch, poll and wake branches, asserted on the raw hook output ---

BLIND_MORE = [  # (label, Call, want): shapes the trailing-stage reader leaves alone or keeps denying
    ("blind: a blind stage inside a subshell keeps the deny",
     Call("(python3 x.py | tail -n 5)", background=True), "deny-blind"),
    ("blind: a filtered test run still keeps the deny when head truncates the many lines it keeps",
     Call("(npx vitest run 2>&1 | grep -E 'Tests |FAIL' | head -8); echo end", background=True), "deny-blind"),
    ("blind: a blind stage followed by a logical and keeps the deny",
     Call("python3 x.py | tail -n 5 && echo ok", background=True), "deny-blind"),
    ("blind: a blind stage carrying a redirection keeps the deny",
     Call("python3 x.py | tail -n 5 > out.txt", background=True), "deny-blind"),
    ("blind: a producer built from a command substitution keeps the deny",
     Call("python3 $(cat listing.txt) | tail -n 5", background=True), "deny-blind"),
    ("must-allow: a foreground call piped into tail is not the task's output pipe",
     Call("python3 x.py | tail -5"), "pass"),
    ("must-allow: a pipe inside a command substitution feeds a captured string",
     Call("echo $(python3 x.py | tail -n 5)", background=True), "pass"),
    ("must-allow: a quoted pipe is data", Call('echo "a | tail"', background=True), "pass"),
    ("must-allow: a backgrounded job writing a file, then tail of that file",
     Call("npm run build > b.log 2>&1; tail -5 b.log", background=True), "pass"),
    ("must-allow: a backgrounded filter with no truncation",
     Call("npx vitest run 2>&1 | grep FAIL", background=True), "pass"),
]

TRAILING_STAGE = [  # (backgrounded command, the command the caller keeps)
    ("python3 .claude/scripts/harness_tests.py --close | tail -15",
     "python3 .claude/scripts/harness_tests.py --close"),
    ("python3 x.py 2>&1 | tail -n 20", "python3 x.py 2>&1"),
    ("python3 x.py | tail -5", "python3 x.py"),
    ("npm run build | head -n 40", "npm run build"),
    ("cd /r && python3 .claude/scripts/harness_tests.py --proofs-for x.py 2>&1 | tail -15",
     "cd /r && python3 .claude/scripts/harness_tests.py --proofs-for x.py 2>&1"),
    ("python3 x.py | tail -5 | head -3", "python3 x.py"),
]

DETACHED_AMP = [  # (label, Call, the advisory's presence)
    ("a subshell backgrounded with a trailing ampersand",
     Call("( make check ) &"), True),
    ("a line ending in a background ampersand", Call("pytest -q &\necho done"), True),
    ("a logical and is not a background job", Call("make check && echo ok"), False),
    ("a redirect into a descriptor is not a background job", Call("make check 2>&1"), False),
    ("an ampersand inside quotes is not a background job", Call('echo "tail &"'), False),
    ("an ampersand in a heredoc body is data", Call("cat <<'EOF'\nline &\nEOF"), False),
    ("an ampersand on a call already detached with run_in_background is not repeated",
     Call("( make check ) &", background=True), False),
]

PYTEST_BATCH = [  # (label, command, draws the whole-battery advice)
    ("a wide pytest run", "python3 -m pytest -n auto -q .claude/tests", True),
    ("a bare pytest run", "pytest -q", True),
    ("a pytest run naming one test file", "python3 -m pytest -q .claude/tests/test_main_check.py", False),
    ("a pytest run naming one case", "python3 -m pytest .claude/tests/test_a.py::test_b", False),
    ("a pytest help call", "python3 -m pytest --help", False),
    ("a grep that names pytest", "grep -n pytest .claude/tests/conftest.py", False),
]

# A hand-written loop over one runner log becomes run_wait.py, which ends at that runner's own terminal line.
RUN_WAIT_LOOPS = [  # (label, loop, the text after it, kept unchanged after the rewrite)
    ("an until-loop on STATUS=",
     'until grep -q "STATUS=" .claude/scratch/fix1/census_red.log 2>/dev/null; do sleep 15; done',
     '; grep -nE "STATUS=|Passed!|Failed!" .claude/scratch/fix1/census_red.log'),
    ("a for-seq loop that breaks on STATUS=",
     'for i in $(seq 1 24); do grep -q "STATUS=" .claude/scratch/fix1/lint.log && break; sleep 10; done',
     '; tail -6 .claude/scratch/fix1/lint.log'),
    ("an extended-grep alternation of terminal words",
     "until grep -qE '^(STATUS|VERDICT)=' run.log; do sleep 30; done", ""),
    ("a loop on a background call's client closing line",
     'until grep -q "^\\[exited with code " "C:/Users/u/AppData/Local/Temp/claude/s/tasks/b1.output"; do sleep 30; done', ""),
    ("a loop on the client's exit or killed line",
     "until grep -qE 'exited with code|killed' out.output; do sleep 30; done", ""),
    ("a loop on a named variable's log", 'F=out/run_red2.log; until grep -q "STATUS=DONE" "$F"; do sleep 30; done', ""),
    ("a loop on a log under a named variable's folder",
     'T=C:/Users/u/AppData/Local/Temp/claude/s/tasks; until grep -q "STATUS=" $T/b1.output; do sleep 30; done', ""),
    ("a for-seq loop on STATUS=DONE, whose DONE is no shell keyword",
     'for i in $(seq 1 8); do grep -q "STATUS=DONE" .claude/scratch/s6_red4.log 2>/dev/null && break; sleep 30; done',
     '; tail -n 3 .claude/scratch/s6_red4.log'),
    ("a loop with separate grep flags",
     "until grep -q -E 'STATUS=|killed' .claude/scratch/s6_base.log; do sleep 30; done", ""),
    ("a loop that is the whole body of a timeout bash -c wrapper",
     "timeout 290 bash -c 'until grep -q \"^\\[exited with code\\|killed \" s3_red_run.log 2>/dev/null; do sleep 15; done'",
     "; tail -n 30 s3_red_run.log"),
]

RUN_WAIT_LEFTOVERS = [  # loops the parse leaves alone
    ("a loop on an agent's own chain marker", "until grep -q ALLDONE s6_a_chain.log; do sleep 20; done"),
    ("a loop that also stops on a build error", 'until grep -q "STATUS=\\|error CS" a.log; do sleep 15; done'),
    ("a loop quoted as data", "echo 'until grep -q \"STATUS=\" a.log; do sleep 30; done' > notes.txt"),
    ("a wrapped loop followed by more of its body",
     "timeout 270 bash -c 'until grep -q \"exited with code\" s3_red_run.log; do sleep 15; done; tail -3 s3_red_run.log'"),
    ("a loop on a log under a variable assigned twice",
     'D=a; D=b; until grep -q "STATUS=" "$D/run.log"; do sleep 30; done'),
    ("a loop on a file's existence", "until [ -f .claude/scratch/s1_done ]; do sleep 5; done"),
    ("a loop counting terminal lines", "until [ \"$(grep -c 'STATUS=' \"$F\")\" -ge 2 ]; do sleep 30; done"),
]

RENDER = "node design/live/frames.mjs --out /tmp/a1"
GREP_WAIT = "until grep -q done a2.log; do sleep 30; done"
FOR_WAIT = "for i in $(seq 1 40); do grep -q 'facts in' a2.log && break; sleep 20; done"
TASK_OUTPUT = "until grep -q 'exited with code' /tmp/claude/tasks/b1.output; do sleep 30; done"


def raw(call):
    """(exit code, hookSpecificOutput, detail) for one call, asserted on the raw channel."""
    code, out, err = channel(call, raw=True)
    return code, out, err


def raw_case(label, call, decide):
    """One `(ok, label, detail)` row from `decide(code, out)`, with the raw output as the detail."""
    code, out, err = raw(call)
    ok = code == 0 and decide(code, out)
    return ok, label, "" if ok else "  (rc %s: %s %s)" % (code, json.dumps(out)[:240], err[-200:])


def trailing_stage_cases():
    return [raw_case("backgrounded, %r is rewritten to %r" % (command, want), Call(command, background=True),
                     lambda code, out, want=want: (out.get("permissionDecision") is None
                                                   and (out.get("updatedInput") or {}).get("command") == want))
            for command, want in TRAILING_STAGE]


def detached_amp_cases():
    rows = []
    for label, call, advised in DETACHED_AMP:
        code, out, err = raw(call)
        context = out.get("additionalContext") or ""
        ok = code == 0 and out.get("permissionDecision") is None and ("run_in_background" in context) == advised
        rows.append((ok, label + (" draws the run_in_background advisory" if advised else " passes silently"),
                     "" if ok else "  (%s)" % context[:200]))
    return rows


def pytest_batch_cases():
    rows = []
    for label, command, advised in PYTEST_BATCH:
        got, text = channel(Call(command, session="py-%05d" % (abs(hash(command)) % 100000), stamp=NONE_RECORDED))
        ok = got == ("advise-batch" if advised else "pass")
        rows.append((ok, "%s %s the batch advice" % (label, "draws" if advised else "never draws"),
                     "" if ok else "  (got %s: %s)" % (got, text[:200])))
    return rows


def runner_wait_cases():
    """`_runner_wait` on the runner rows. The STATUS and VERDICT rows ship in the godot layer's
    `tools/run_wait.godot.json`, which a pure consumer does not carry, so this proof plants the rows its cases
    read; a row the live layer already ships is left as it is."""
    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import run_wait
    sys.path.pop(0)
    have = {row.word for row in run_wait.RUNNERS}
    planted = tuple(row for row in (run_wait.Runner("planted-run_test_suite", "STATUS=", None, ""),
                                    run_wait.Runner("planted-regression_gate", "VERDICT=", None, ""))
                    if row.word not in have)
    saved = run_wait.RUNNERS
    run_wait.RUNNERS = saved + planted
    try:
        rows = _runner_wait_rows()
    finally:
        run_wait.RUNNERS = saved
    return rows


def _runner_wait_rows():
    rows = []
    clamp = short_clamp()
    for label, loop, rest in RUN_WAIT_LOOPS:
        code, out, err = raw(Call(loop + rest, timeout_ms=600000, entrypoint="sdk-cli", session="rw-%d" % len(rows)))
        updated = out.get("updatedInput") or {}
        command = updated.get("command", "")
        ok = (code == 0 and out.get("permissionDecision") is None and "run_wait.py --max 255 " in command
              and "sleep" not in command and command.endswith(rest) and updated.get("timeout") == clamp)
        rows.append((ok, "a print-mode child's %s becomes one bounded run_wait call" % label,
                     "" if ok else "  (%s)" % json.dumps(updated)[:240]))
    for label, loop in RUN_WAIT_LEFTOVERS:
        code, out, err = raw(Call(loop, timeout_ms=600000, entrypoint="sdk-cli", session="rwl-%d" % len(rows)))
        updated = out.get("updatedInput") or {}
        ok = code == 0 and "run_wait.py" not in updated.get("command", loop)
        rows.append((ok, "%s is not rewritten" % label, "" if ok else "  (%s)" % json.dumps(updated)[:240]))
    code, out, err = raw(Call("timeout 200 bash -c 'until grep -q \"exited with code\" a.log; do sleep 15; done'",
                              timeout_ms=600000, entrypoint="sdk-cli", session="rw-wrapper"))
    updated = out.get("updatedInput") or {}
    ok = code == 0 and updated.get("command", "").endswith("run_wait.py --max 200 a.log")
    rows.append((ok, "a wrapper's own shorter bound is kept", "" if ok else "  (%s)" % json.dumps(updated)[:240]))
    code, out, err = raw(Call('until grep -q "exited with code" a.log; do sleep 30; done', timeout_ms=600000, session="rw-orch"))
    updated = out.get("updatedInput") or {}
    ok = (code == 0 and updated.get("run_in_background") is True
          and "run_wait.py --max 3000 " in updated.get("command", "")
          and "timeout 3000" not in updated.get("command", ""))
    rows.append((ok, "the orchestrator's long loop on a runner log becomes a background run_wait bounded by its check-in",
                 "" if ok else "  (%s)" % json.dumps(updated)[:240]))
    code, out, err = raw(Call("python3 .claude/tools/run_wait.py run.log", timeout_ms=120000, entrypoint="sdk-cli",
                              session="rw-direct"))
    updated = out.get("updatedInput") or {}
    ok = (code == 0 and updated.get("timeout") == clamp
          and updated.get("command") == "python3 .claude/tools/run_wait.py run.log")
    rows.append((ok, "a print-mode child's direct run_wait call runs to its clamp",
                 "" if ok else "  (%s)" % json.dumps(updated)[:240]))
    return rows


def exit_line_cases():
    rows = []
    clamp = short_clamp()

    def bash_background(command, entrypoint, session):
        return Call(command, background=True, entrypoint=entrypoint, session=session, timeout_ms=1800000)

    code, out, err = raw(bash_background(RENDER, "sdk-cli", "exit-1"))
    updated = out.get("updatedInput") or {}
    context = out.get("additionalContext") or ""
    ok = (code == 0 and out.get("updatedInput") is None and "run_wait.py" in context)
    rows.append((ok, "a never-woken caller's background Bash call keeps its command, and the note names run_wait.py",
                 "" if ok else "  (%s %s)" % (json.dumps(updated)[:200], context[:200])))
    code, out, err = raw(Call("pwsh -NoProfile -File build.ps1", background=True, tool="PowerShell", entrypoint="sdk-cli",
                              session="exit-2", timeout_ms=1800000))
    updated = out.get("updatedInput") or {}
    context = out.get("additionalContext") or ""
    ok = (code == 0 and out.get("permissionDecision") is None and out.get("updatedInput") is None
          and "run_wait.py" in context and "EXIT <code>" not in context and "<that file>" not in context)
    rows.append((ok, "a never-woken caller's background PowerShell call keeps its command, and its note names the "
                     "tool-neutral wait", "" if ok else "  (%s %s)" % (json.dumps(updated)[:200], context[:200])))
    code, out, err = raw(Call("pwsh -NoProfile -File build.ps1", background=True, tool="PowerShell", entrypoint="sdk-cli",
                              session="exit-2", timeout_ms=1800000))
    ok = code == 0 and out.get("permissionDecision") is None and not (out.get("additionalContext") or "")
    rows.append((ok, "a later PowerShell call in the window repeats no wake note", "" if ok else "  (%s)" % err[-200:]))
    code, out, err = raw(bash_background(RENDER, "cli", "exit-3"))
    ok = code == 0 and out.get("permissionDecision") is None and out.get("updatedInput") is None
    rows.append((ok, "the woken orchestrator's background call is left as sent: its wake carries the exit code",
                 "" if ok else "  (%s)" % err[-200:]))
    # The wait recipe lives in the guard's notes, not in the rail: the first clamp tells a never-woken caller how to
    # start a long job and how to wait on it, and the first background call tells it to bound the call.
    code, out, err = raw(Call("python3 long_job.py", entrypoint="sdk-cli", session="recipe-1", timeout_ms=1800000))
    context = out.get("additionalContext") or ""
    ok = code == 0 and "run_in_background" in context and "run_wait.py" in context and "`timeout`" in context
    rows.append((ok, "a never-woken caller's first clamped foreground call is told to start a long job with "
                     "run_in_background and a covering timeout, and to wait with run_wait.py",
                 "" if ok else "  (%s)" % context[:300]))
    code, out, err = raw(Call("python3 long_job.py", entrypoint="sdk-cli", session="recipe-1", timeout_ms=1800000))
    context = out.get("additionalContext") or ""
    ok = code == 0 and out.get("updatedInput") is not None and "Clamped" in context and "run_wait.py" not in context
    rows.append((ok, "a later clamped call in the window is still clamped and repeats no wait recipe",
                 "" if ok else "  (%s)" % context[:300]))
    cites = sorted(name for name, value in vars(_guard).items()
                   if not name.startswith("__") and isinstance(value, str) and "guards/common.md" in value)
    rows.append((not cites, "no note the guard prints sends the reader to the rail for the wait recipe",
                 "" if not cites else "  (%s)" % ", ".join(cites)))
    return rows


def cache_ttl_cases():
    """The clamp is the child's prompt-cache lifetime: a child on the 1-hour cache waits to the Bash ceiling, a
    5-minute or unknown one keeps the cache bound."""
    rows = []
    for ttl, want in (("1h", 590000), ("5m", short_clamp()), ("", short_clamp())):
        for shape, command in (("command", RENDER), ("until-loop", GREP_WAIT)):
            call = Call(command, timeout_ms=590000, entrypoint="sdk-cli", ttl=ttl, session="ttl-%s-%s" % (ttl or "none", shape))
            code, out, err = raw(call)
            updated = out.get("updatedInput") or {}
            ok = code == 0 and updated.get("timeout", 590000) == want
            rows.append((ok, "a %s child's 590000 ms %s wait runs at %d ms" % (ttl or "no-TTL", shape, want),
                         "" if ok else "  (%s)" % json.dumps(updated)[:200]))
    return rows


def wait_total_cases():
    """A never-woken caller's clamped loop waits are never totalled: its eighth wait passes like its first."""
    rows = []
    for label, entrypoint, agent in (("a print-mode child's", "sdk-cli", ""),
                                     ("a Workflow agent's", "cli", "agent-hb")):
        session = "waits-%s" % (agent or "child")
        got = [raw(Call(TASK_OUTPUT, timeout_ms=600000, session=session, entrypoint=entrypoint, agent=agent))
               for _ in range(8)]
        verdicts = [(code, (out.get("updatedInput") or {}).get("timeout"), out.get("permissionDecision"))
                    for code, out, _ in got]
        ok = all(code == 0 and timeout == short_clamp() and verdict is None
                 for code, timeout, verdict in verdicts)
        rows.append((ok, label + " eight clamped waits on its own run's output are never denied for their length",
                     "" if ok else "  (%s)" % verdicts))
    return rows


def for_loop_case():
    code, out, err = raw(Call(FOR_WAIT, timeout_ms=600000, entrypoint="sdk-cli", session="for-loop"))
    updated = out.get("updatedInput") or {}
    ok = (code == 0 and updated.get("timeout") == short_clamp() and updated.get("command") == FOR_WAIT)
    return [(ok, "a for-loop wait is a wait loop: clamped, command kept",
             "" if ok else "  (%s)" % json.dumps(updated)[:240])]


MONITOR_TAIL = ('L=C:/logs; for c in a b; do ( tail -n 0 -F $L/$c.log 2>/dev/null | '
                'grep --line-buffered -E "^(END|HALT|GRID HALTED)" | sed "s/^/[$c] /" ) & done; wait')


def monitor_cases():
    return [
        ("a Monitor asking past the tool's 30-minute cap is denied, whatever its command", Call(
            MONITOR_TAIL, tool="Monitor", monitor_ms=3600000, session="mc1"), "deny-monitor"),
        ("...a literal-path tail asking past the cap is denied too", Call(
            'tail -n 0 -F C:/logs/r.log | grep --line-buffered "^END"', tool="Monitor",
            monitor_ms=7200000, session="mc2"), "deny-monitor"),
        ("a subagent's Monitor asking past the cap is denied (the cap binds every caller)", Call(
            MONITOR_TAIL, tool="Monitor", monitor_ms=3600000, session="mc3", agent="agent-mc3"), "deny-monitor"),
        ("a Monitor asking exactly the cap passes", Call(
            MONITOR_TAIL, tool="Monitor", monitor_ms=1800000, session="mc4"), "pass"),
        ("a short Monitor until-loop passes", Call(
            'until [ -s /tmp/x.out ]; do sleep 5; done; cat /tmp/x.out', tool="Monitor", monitor_ms=300000,
            session="mc5"), "pass"),
        ("a Monitor that names no timeout passes", Call(MONITOR_TAIL, tool="Monitor", session="mc6"), "pass"),
        ("a Bash call asking a long timeout is not a Monitor case", Call(
            'echo hi', background=True, timeout_ms=7200000, session="mc7"), "pass"),
    ]


WATCH = "python3 .claude/tools/watch_records.py --session --wake"
WATCH_CASES = [  # (label, Call, want): a session-watcher arm outside run_in_background can never wake the session
    # The arm, verbatim: its watcher registered, and the correct re-arm exited COVERED.
    ("watch: a detached arm in a foreground call is denied",
     Call('cd "C:/x/App"; %s > /dev/null 2>&1 & disown; cat .claude/scratch/hp_plans/out/hp-plans.md' % WATCH,
          session="wc1"), "deny-watch"),
    ("watch: a plain foreground arm is denied", Call(WATCH, session="wc2"), "deny-watch"),
    ("watch: a nohup arm is denied", Call("nohup %s >/dev/null 2>&1 &" % WATCH, session="wc3"), "deny-watch"),
    ("must-allow: the arm with run_in_background", Call(WATCH, background=True, session="wc4"), "pass"),
    ("must-allow: a re-arm after a launch with --await-launch", Call(WATCH + " --await-launch", background=True,
                                                                     session="wc5"), "pass"),
    ("must-allow: a command that only names the watcher", Call("grep -n watch_records.py notes.md", session="wc6"), "pass"),
    # The fix's own check: the arm text inside a quoted payload is data, not a run.
    ("must-allow: the arm quoted inside a payload string",
     Call("printf '%%s' '{\"command\":\"cd x; %s > /dev/null 2>&1 & disown\"}' | python3 hook.py" % WATCH,
          session="wc9"), "pass"),
    ("must-allow: a record watcher (no --session)", Call("python3 .claude/tools/watch_records.py out/a.record.json",
                                                         background=True, session="wc7"), "pass"),
    ("must-allow: a subagent's foreground arm is item 2's, not this deny", Call(WATCH, agent="agent-wc8", session="wc8"),
     "pass"),
]


PS_LOOP = "while (-not (Test-Path x.exit)) { Start-Sleep -Seconds 10 }"
DETACHED_LOOP_CASES = [  # (label, Call, want): a wait loop no caller watches is denied; every loop a caller watches passes
    ("detached loop: the orchestrator's loop ending in `&` is denied",
     Call("until [ -f x.exit ]; do sleep 20; done &", session="dl01"), "deny-detached-loop"),
    ("detached loop: ...with run_in_background the loop's own `&` is still denied",
     Call("until [ -f x.exit ]; do sleep 20; done &", background=True, session="dl02"), "deny-detached-loop"),
    ("detached loop: a subshelled loop ending in `&` is denied",
     Call("( until [ -f x.exit ]; do sleep 5; done ) &", session="dl03"), "deny-detached-loop"),
    ("detached loop: a multi-line loop with a log redirect then `&` is denied",
     Call("while ! grep -q DONE out.txt; do\n  sleep 5\ndone > wait.log 2>&1 &", session="dl04"), "deny-detached-loop"),
    ("detached loop: a loop backgrounded mid-line, with more commands after it, is denied (a real session shape)",
     Call('until grep -qE "failed: [0-9]+|^done" frames.log; do sleep 20; done 2>/dev/null & sleep 1; echo $!',
          session="dl20"), "deny-detached-loop"),
    ("detached loop: a delegate's loop ending in `&` is denied",
     Call("until [ -f x.exit ]; do sleep 20; done &", agent="agent-dl05", session="dl05"), "deny-detached-loop"),
    ("detached loop: a print-mode child's loop ending in `&` is denied",
     Call("until [ -f x.exit ]; do sleep 20; done &", agent_type="", entrypoint="sdk-cli", session="dl06"),
     "deny-detached-loop"),
    ("background loop: a delegate's run_in_background wait loop is denied",
     Call(LOOP, background=True, agent="agent-dl07", session="dl07"), "deny-background-loop"),
    ("background loop: a print-mode child's run_in_background wait loop is denied",
     Call(LOOP, background=True, agent_type="", entrypoint="sdk-cli", session="dl08"), "deny-background-loop"),
    ("background loop: a delegate's run_in_background PowerShell wait loop is denied",
     Call(PS_LOOP, tool="PowerShell", background=True, agent="agent-dl09", session="dl09"), "deny-background-loop"),
    ("background loop: a Workflow job's run_in_background loop is denied",
     Call(RECIPE, background=True, agent="agent-wfjob", agent_type="lane-author", session="dl10", home="workflow"),
     "deny-background-loop"),
    # Must-allow: a loop the caller waits on, or one that is no wait loop.
    ("must-allow: the orchestrator's run_in_background loop is bounded, not denied: its wake is the check-in",
     Call(LOOP, background=True, session="dl11"), "rewrite-deadline"),
    ("must-allow: a delegate's foreground loop", Call(LOOP, agent="agent-dl12", session="dl12"), "pass"),
    ("must-allow: a loop with a log redirect and no `&`", Call("until [ -f x.exit ]; do sleep 20; done > w.log 2>&1", session="dl13"), "pass"),
    ("must-allow: a loop joined to the next command with a logical and",
     Call("until [ -f x.exit ]; do sleep 20; done && echo ok", session="dl14"), "pass"),
    ("must-allow: a detached job, then a foreground loop that waits on it: only the trailing-`&` advisory",
     Call("pytest -q > out.log 2>&1 &\nuntil [ -s out.log ]; do sleep 5; done", agent="agent-dl15", session="dl15"),
     "other-context"),
    ("must-allow: a loop, then a command whose word `done` ends in `&`",
     Call("until [ -f x.exit ]; do sleep 20; done; echo all done &", session="dl19"), "other-context"),
    ("must-allow: a detached loop the same call later waits on: the call itself blocks until it ends",
     Call("until [ -f x.exit ]; do sleep 5; done & W=$!\npython3 run.py\nwait $W", session="dl21"), "pass"),
    ("must-allow: a delegate's loop text quoted in an echo",
     Call('echo "until [ -f x ]; do sleep 5; done &"', agent="agent-dl16", session="dl16"), "pass"),
    ("must-allow: a delegate's run_in_background job that is no wait loop keeps its advisory",
     Call(RUN_PROOF, background=True, agent="agent-dl17", session="dl17"), "advise"),
    ("must-allow: a detached loop with no sleep is no wait loop",
     Call("for f in a b; do echo $f; done &", session="dl18"), "other-context"),
]


def plant_watcher(session, alive):
    """The session's hook state listing one session-wide watcher: this proof's own live process, or a gone pid."""
    pid = os.getpid() if alive else 999999
    line = "%s %spid=%d" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "winpid=%d " % pid if os.name == "nt" else "", pid)
    with open(os.path.join(STATE, "%s.json" % session[:8]), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"sidecar_watchers": [{"process": line, "records": [], "session": True}]}, fh)


def covered_cases():
    """A backgrounded session arm beside this session's live session watcher always exits COVERED: its wake is waste."""
    for session, alive in (("wcov1", True), ("wcov2", True), ("wcov3", False), ("wcov4", True)):
        plant_watcher(session, alive)
    return [
        ("covered: a backgrounded arm beside a live session watcher is denied",
         Call(WATCH, background=True, session="wcov1"), "deny-covered"),
        ("covered: an --await-launch arm beside a live session watcher is denied",
         Call(WATCH + " --await-launch", background=True, session="wcov2"), "deny-covered"),
        ("must-allow: an arm beside a gone watcher", Call(WATCH, background=True, session="wcov3"), "pass"),
        ("must-allow: a record watcher beside a live session watcher",
         Call("python3 .claude/tools/watch_records.py out/a.record.json", background=True, session="wcov4"), "pass"),
    ]


def repeat_tasks():
    """A note on a call the guard already rewrote reaches the caller once per compaction window; the rewrite,
    the deny and the delegate's wake advice stay on every call."""
    def calls(call, n=2):
        return [channel(call, raw=True)[1] for _ in range(n)]

    def raised(results):
        first, again = calls(Call("python3 slow.py", timeout_ms=300000, session="rpt1"))
        results.append((bool(first.get("additionalContext")) and not again.get("additionalContext")
                        and (first.get("updatedInput") or {}).get("timeout") == 120000
                        and (again.get("updatedInput") or {}).get("timeout") == 120000
                        and not (first.get("updatedInput") or {}).get("run_in_background"),
                        "a raised foreground timeout is clamped every time, and noted once per window", ""))

    def blind(results):
        first, again = calls(Call("python3 slow.py 2>&1 | tail -5", background=True, session="rpt2"))
        want = "python3 slow.py 2>&1"
        results.append(((first.get("updatedInput") or {}).get("command") == want
                        and (again.get("updatedInput") or {}).get("command") == want
                        and bool(first.get("additionalContext")) and not again.get("additionalContext"),
                        "a trailing tail is dropped every time, and noted once per window", ""))

    def no_wake(results):
        first, again = calls(Call("python3 run_proof.py > out.log 2>&1", background=True, agent="agent-rpt", session="rpt3"))
        a, b = first.get("additionalContext") or "", again.get("additionalContext") or ""
        results.append((bool(a) and bool(b) and len(b) < len(a),
                        "a delegate's wake advice stays on every background call, in one short line after the first", "  (%d, %d)" % (len(a), len(b))))
    return [raised, blind, no_wake]


def judge(case):
    label, call, want = case
    got, text = channel(call)
    return (got == want, label, "" if got == want else "  (got %s: %s)" % (got, text[:200]))


def task(fn):
    """Run one stateful series on its own result list; its calls stay in order."""
    out = []
    fn(out)
    return out


def plugin_cases(fwg):
    """`_runner_wait` over a planted bench plugin: the loop parse is the guard's, the log's class is the entry's."""
    sys.path.insert(0, HERE)
    import _plugin_plant as plug
    sys.path.pop(0)
    # The guard imports run_wait from CLAUDE_DIR/tools; the plant holds no tools, so load the live row first.
    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import run_wait  # noqa: F401
    sys.path.pop(0)
    command = 'L=/arms/logs/plant-wave.log; until grep -q "^END " $L 2>/dev/null; do sleep 60; done'
    wait = "python3 '/b/bench.py' wait '/arms/logs/plant-wave.log'"
    root = tempfile.mkdtemp(prefix="fwg_plugin_")
    saved = fwg.CLAUDE_DIR
    rows = []
    try:
        ready = plug.plant(os.path.join(root, "ready"), {"wait_call": [wait, "/arms/logs/plant-wave.log"]})
        fwg.CLAUDE_DIR = str(ready)
        got = fwg._runner_wait(command, 120, check_in=True)
        rows.append((bool(got) and wait in got[0] and got[1] == "/arms/logs/plant-wave.log" and "until" not in got[0],
                     "a ready plugin's wait call replaces the loop", repr(got)))
        got = fwg._runner_wait(command + "; tail -5 $L", 120, check_in=True)
        rows.append((bool(got) and wait in got[0] and got[0].endswith("; tail -5 $L") and "until" not in got[0],
                     "the rewrite replaces only the loop and keeps the command's tail", repr(got)))
        rows.append((plug.within_row(ready) and plug.accessed(ready) == {"wait_call"},
                     "the guard asks the entry only wait_call", repr(plug.accessed(ready))))
        unmatched = plug.plant(os.path.join(root, "none"), {"wait_call": None})
        fwg.CLAUDE_DIR = str(unmatched)
        rows.append((fwg._runner_wait(command, 120, check_in=True) is None,
                     "a log the entry does not own is left alone", ""))
        fwg.CLAUDE_DIR = str(plug.plant_absent(os.path.join(root, "absent")))
        rows.append((fwg._runner_wait(command, 120, check_in=True) is None,
                     "an absent plugin rewrites nothing", ""))
        fwg.CLAUDE_DIR = str(plug.plant_unreadable(os.path.join(root, "broken")))
        rows.append((fwg._runner_wait(command, 120, check_in=True) is None,
                     "an unreadable plugin rewrites nothing and never costs the call", ""))
    finally:
        fwg.CLAUDE_DIR = saved
        shutil.rmtree(root, ignore_errors=True)
    return rows


def main():
    results = []
    # The transport: the dispatch script the settings register runs the guard beside its sibling hooks. Four
    # payloads (a deny, a rewrite, an advisory, a pass) prove the guard's decision reaches the client through it.
    live = (
        ("the dispatcher relays the guard's detached-loop deny",
         Call("until [ -f x.exit ]; do sleep 20; done &", session="live1"), "deny-detached-loop"),
        ("the dispatcher relays the guard's timeout clamp",
         Call("winget install --id Git.Git --silent", agent="agent-live", timeout_ms=600000, session="live2"),
         "rewrite-timeout"),
        ("the dispatcher relays the guard's no-wake advisory",
         Call(RUN_PROOF, background=True, agent="agent-live", session="live3"), "advise"),
        ("the dispatcher relays a plain pass", Call("echo hi", session="live4"), "pass"),
    )
    for label, call, want in live:
        got, text = channel_spawned(call)
        results.append((got == want, label, "" if got == want else "  (got %s: %s)" % (got, text[:200])))
    # One-shot cases: each is one guard call in this process, in order. A series whose later calls read the state
    # its earlier calls left (poll counts, wait totals) is one task below.
    results += pmap(judge, CASES + KIND_CASES + BATCH_CASES + BLIND_CASES + BLIND_MORE + w2_cases() + monitor_cases()
                    + WATCH_CASES + covered_cases() + DETACHED_LOOP_CASES)
    for builder in (trailing_stage_cases, detached_amp_cases, pytest_batch_cases, runner_wait_cases,
                    exit_line_cases, cache_ttl_cases, wait_total_cases, for_loop_case):
        results += builder()
    sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
    import foreground_wait_guard as fwg  # noqa: E402
    sys.path.pop(0)
    for command, want in BLIND_UNIT:
        got = bool(fwg.blind_pipe(command)) if hasattr(fwg, "blind_pipe") else None
        results.append((got == want, "blind predicate: %s -> %s" % (command[:70], want), "  (got %s)" % got))
    quoted, plain = (fwg.blind_pipe('python3 long.py --reason "a; no b" 2>&1 | tail -n 1'),
                     fwg.blind_pipe("python3 long.py 2>&1 | tail -n 1"))
    results.append((quoted == plain and plain is not None,
                    "blind predicate: a quoted `;` leaves the producer it names unchanged", "  (got %s, %s)" % (quoted, plain)))

    results += plugin_cases(fwg)

    # A subagent's prompt cache lives 5 minutes (measured: 98% hits at 4-4.8 min, 2% at
    # 5.5-10 min); a print-mode sidecar child's does too (the launchers set CLAUDE_CODE_PROMPT_CACHE_TTL=5m). A wait call longer than the cache makes its return
    # rewrite the whole context.
    ttl_cases = (
            ("a Workflow subagent's wait loop with the default Bash timeout (2 min) passes",
             "agent-ttl", "workflow-subagent", "cli", None, "pass"),
            ("a Workflow subagent's wait loop bounded at 270 s passes", "agent-ttl", "workflow-subagent", "cli", 270000, "pass"),
            ("a Workflow subagent's 600 s wait loop is clamped to the 5-minute cache bound",
             "agent-ttl", "workflow-subagent", "cli", 600000, "rewrite-timeout"),
            ("a subagent of unknown kind is held to the 5-minute bound too", "agent-ttl", "", "cli", 600000, "rewrite-timeout"),
            ("a print-mode child's 400 s wait loop is clamped to the same bound", "", "", "sdk-cli", 400000, "rewrite-timeout"),
            ("a print-mode child's 600 s wait loop is clamped to the same bound", "", "", "sdk-cli", 600000, "rewrite-timeout"))

    def ttl(case):
        label, agent, agent_type, entrypoint, timeout_ms, want = case
        got, text = channel(Call(LOOP, agent=agent, session="fwg00010", agent_type=agent_type, entrypoint=entrypoint,
                                 timeout_ms=timeout_ms))
        rows = [(got == want, label, "" if got == want else "  (got %s: %s)" % (got, text[:200]))]
        if want == "rewrite-timeout":
            rows.append(("270000" in text, "...the rewrite sets the 270000 ms bound", text[:200]))
        return rows
    for rows in pmap(ttl, ttl_cases):
        results += rows

    # A deny names the failed condition and one next step for its caller kind.
    def planted(prefix):
        return next(call for label, call, _ in DETACHED_LOOP_CASES if label.startswith(prefix))

    for label, call, needs in (
            ("the orchestrator's detached loop deny names run_in_background and its wake",
             planted("detached loop: the orchestrator's"), ("without the `&`", "run_in_background: true", "wakes you")),
            ("a delegate's detached loop deny names the foreground wait at the cache bound",
             planted("detached loop: a delegate's"), ("without the `&`", "wait in foreground calls", "270000")),
            ("a delegate's background loop deny names the foreground wait at the cache bound",
             planted("background loop: a delegate's run_in_background wait"),
             ("waits on nothing you watch", "wait in foreground calls", "270000"))):
        _, text = channel(call)
        missing = [need for need in needs if need not in text]
        results.append((not missing, label, "  (missing %s in: %s)" % (missing, text[:200])))

    poll = "date +%%H:%%M:%%S; wc -c C:/x/run.log; tail -%d C:/x/run.log"
    def delegate_poll(out):
        text = poll_series("a delegate's 4th consecutive status-only poll is denied, naming the one-call foreground loop",
                           [poll % n for n in (2, 3, 2, 5)], "agent-poll", "fwg00002", "deny-poll", out)
        ok = "until" in text and "run_in_background" not in text
        out.append((ok, "...the delegate's deny names a foreground until-loop, not run_in_background",
                    "" if ok else "  (%s)" % text[:200]))
        out.append(("270000" in text and "600000" not in text, "...and names the one caller bound", text[:300]))
        long_cache = poll_series("a 1-hour-cache child's 4th status-only poll is denied",
                                 [poll % n for n in (2, 3, 2, 5)], "agent-poll-1h", "fwg00004", "deny-poll", out, ttl="1h")
        out.append(("600000" in long_cache and "270000" not in long_cache,
                    "...the 1-hour-cache child's deny names its own bound, not the 5-minute one", long_cache[:300]))

    def orchestrator_poll(out):
        text = poll_series("the orchestrator's 4th consecutive status-only poll is denied, naming run_in_background",
                           [poll % 2] * 4, "", "fwg00003", "deny-poll", out)
        out.append(("run_in_background" in text, "...the orchestrator's deny names run_in_background",
                    "" if "run_in_background" in text else "  (%s)" % text[:200]))

    between = os.path.join(STATE, "fwg_between.jsonl")

    def ran(name, command=None):
        with open(between, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": name, "input": {"command": command} if command else {"operation": "x"}}]}})
                     + "\n")

    def between_file(out):  # the three series share one transcript file, so they stay in this order in one task
        open(between, "w", encoding="utf-8").close()
        stamp_got = []
        for step in ("date", "LSP", "date", "date", "LSP", "date"):
            if step == "LSP":
                ran("LSP")
                continue
            ran("Bash", "date +%s%3N")
            stamp_got.append(channel(Call("date +%s%3N", agent="", session="fwg00016", transcript=between))[0])
        out.append((stamp_got == ["pass"] * 4,
                    "must-allow: a non-Bash tool call between identical status reads resets the count", str(stamp_got)))
        open(between, "w", encoding="utf-8").close()
        still = []
        for _ in range(4):
            ran("Bash", "date +%s%3N")
            still.append(channel(Call("date +%s%3N", agent="", session="fwg00017", transcript=between))[0])
        out.append((still[-1] == "deny-poll", "...and four identical reads with nothing between still deny", str(still)))
        open(between, "w", encoding="utf-8").close()
        ps_got = []
        for _ in range(4):
            ran("PowerShell", "Start-Sleep 30")
            ps_got.append(channel(Call("date +%s%3N", tool="PowerShell", agent="", session="fwg00022",
                                       transcript=between))[0])
        out.append((ps_got[-1] == "deny-poll",
                    "...a PowerShell poll's own tool_use between status reads keeps the count", str(ps_got)))
        for _ in range(3):
            channel(Call(poll % 2, agent="agent-idle", session="fwg00017"))
        got, text = channel(Call(poll % 2, agent="agent-idle", session="fwg00017", skew_s=2 * 3600))
        out.append((got == "pass", "a caller idle past an hour starts again at count 1 with no other caller to sweep it",
                    "" if got == "pass" else "  (got %s: %s)" % (got, text[:200])))

    def gone_caller(out):
        for _ in range(3):
            channel(Call(poll % 2, agent="agent-gone", session="fwg00011"))
        channel(Call(poll % 2, agent="agent-new", session="fwg00011", skew_s=2 * 3600))
        got, text = channel(Call(poll % 2, agent="agent-gone", session="fwg00011"))
        out.append((got == "pass", "a caller idle past an hour starts again at count 1: its 4th poll passes after "
                    "another caller polled two hours later", "" if got == "pass" else "  (got %s: %s)" % (got, text[:200])))

    def recent_caller(out):
        for _ in range(3):
            channel(Call(poll % 2, agent="agent-recent", session="fwg00013"))
        channel(Call(poll % 2, agent="agent-other", session="fwg00013"))
        got, text = channel(Call(poll % 2, agent="agent-recent", session="fwg00013"))
        out.append((got == "deny-poll", "a caller that polled moments ago keeps its count: its 4th poll is denied",
                    "" if got == "deny-poll" else "  (got %s: %s)" % (got, text[:200])))

    def own_count(out):
        for _ in range(3):
            channel(Call(poll % 2, agent="agent-a", session="fwg00007"))
        got, text = channel(Call(poll % 2, agent="agent-b", session="fwg00007"))
        out.append((got == "pass", "must-allow: each agent keeps its own count (agent B's first poll passes after "
                    "agent A's three)", "" if got == "pass" else "  (got %s: %s)" % (got, text[:200])))

    deep = "C:/x/" + "d" * 420

    def series_task(label, commands, agent, session, want_last):
        return lambda out: poll_series(label, commands, agent, session, want_last, out)

    def advisory_text(out):
        got, text = channel(Call(RUNNER + " --close", stamp=NONE_RECORDED))
        out.append(("run_in_background: true" in text, "...the advisory points to run_in_background: true",
                    "  (%s)" % text[:200]))
        got, text = channel(Call("python3 .claude/tests/test_fwg_plant_a.py && python3 .claude/tests/test_fwg_plant_b.py",
                                 stamp=SLOW))
        out.append(("140" in text, "...a direct batch's advisory names the summed recorded seconds", "  (%s)" % text[:200]))
        got, text = channel(Call(RUNNER + " --for " + PLANTED_HOOK + REPO_ARG, stamp=SLOW))
        out.append(("150" in text, "...a --for advisory names the selected proofs' recorded seconds", "  (%s)" % text[:200]))
        for label, flag in (("--for=<path>", " --for=" + PLANTED_HOOK),
                            ("an abbreviated --proofs", " --proofs " + PLANTED_HOOK)):
            got, text = channel(Call(RUNNER + flag + REPO_ARG, stamp=SLOW))
            out.append(("150" in text and "whole battery" not in text,
                        "%s selects its path's proofs, as the runner's parser does" % label, "  (%s)" % text[:200]))
        got, text = channel(Call(W2_WAIT, timeout_ms=600000, session="w2z", transcript=plant_background("w2-z", W2_LAUNCH)))
        out.append(("bg10o280k" in text and "for_all.log" in text and "CLAUDE.interactive.md" in text and "BLOCKED" not in text,
                    "...the live-writer advisory names the task, the file and the rule, and does not block", "  (%s)" % text[:300]))

    tasks = [
        delegate_poll, orchestrator_poll, between_file, gone_caller, recent_caller, own_count, advisory_text,
        series_task("a PowerShell Start-Sleep-then-check poll counts as a status poll",
                    ['powershell -NoProfile -Command "Start-Sleep %d; (Get-CimInstance Win32_Process -Filter \\"ProcessId=%d\\") -ne $null"'
                     % (n, 4242) for n in (30, 30, 60, 30)], "agent-ps", "fwg00004", "deny-poll"),
        series_task("must-allow: a different command between status reads resets the count",
                    [poll % 2, poll % 2, poll % 2, "python3 fix.py", poll % 2, poll % 2, poll % 2],
                    "agent-reset", "fwg00005", "pass"),
        series_task("must-allow: a repeated command that does work (a test run) is never a status poll",
                    ["python3 .claude/tests/test_x.py"] * 6, "agent-work", "fwg00006", "pass"),
        series_task("must-allow: an env-prefixed command is judged by the command after the assignment",
                    ["PYTHONIOENCODING=utf-8 python3 .claude/scratch/extract.py"] * 6, "agent-env", "fwg00008", "pass"),
        series_task("a status read wrapped in `bash -c` counts as a status poll",
                    ['bash -c "tail -%d C:/x/run.log"' % n for n in (2, 3, 2, 5)], "agent-bashc", "fwg00012", "deny-poll"),
        series_task("a status read with stderr merged (`2>&1`) counts as a status poll",
                    ["tail -n %d C:/x/run.log 2>&1" % n for n in (2, 3, 2, 5)], "agent-merge", "fwg00014", "deny-poll"),
        series_task("must-allow: first reads of distinct numbered files are separate targets, never one repeated poll",
                    ["tail -n 20 C:/x/job%d.log" % n for n in (1, 2, 3, 4)], "agent-files", "fwg00018", "pass"),
        series_task("must-allow: reads of distinct process ids are separate targets",
                    ["ps -p %d" % n for n in (101, 102, 103, 104)], "agent-pids", "fwg00019", "pass"),
        series_task("must-allow: long commands that differ only past 400 characters are separate targets",
                    ["cat %s/result%s.md" % (deep, s) for s in "abcd"], "agent-long", "fwg00020", "pass"),
        series_task("a repeated read whose sleep and tail counts change is still one poll",
                    ["sleep %d; tail -n %d C:/x/job1.log" % (s, n) for s, n in ((5, 20), (10, 40), (5, 20), (30, 80))],
                    "agent-same", "fwg00021", "deny-poll"),
    ] + repeat_tasks()
    for rows in pmap(task, tasks):
        results += rows
    with open(os.path.join(HERE, "..", "hooks", "foreground_wait_guard.py"), encoding="utf-8") as fh:
        hook_source = fh.read()
    results.append(("import harness_tests" not in hook_source,
                    "the hook loads the runner through session_timeline.runner(), the one importer", ""))

    import importlib.util
    spec = importlib.util.spec_from_file_location("fwg_guard_direct", os.path.join(HERE, "..", "hooks",
                                                                                   "foreground_wait_guard.py"))
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    seen = []
    from types import SimpleNamespace

    def select_for(root, touched):
        seen.append(list(touched))
        return []

    guard._runner = lambda: SimpleNamespace(select_for=select_for)

    def selected(args):
        return guard._selected_proofs(guard._parse_runner_args(args))

    selected(["--for", "a/b.py", "--base", "REV1", "--behavior-report", "out.json"])
    results.append((seen == [["a/b.py"]], "a runner option's value is never read as a touched path",
                    "" if seen == [["a/b.py"]] else "  (touched %s)" % seen))
    del seen[:]
    selected(["--repo", "R", "--for", "a/b.py", "c/d.py", "--verbose"])
    results.append((seen == [["a/b.py", "c/d.py"]], "the runner's own parser splits every --for path from options",
                    "  (touched %s)" % seen))
    del seen[:]
    results.append((guard._parse_runner_args(["--for", "a/b.py", "--close"]) is None and not seen,
                    "a line the runner's parser rejects selects nothing and never costs the call", "  (touched %s)" % seen))
    results.append((guard._parse_runner_args(["--staged"]) is None and not seen,
                    "the retired --staged is a rejected line and selects nothing", "  (touched %s)" % seen))
    probe = ("import os, sys; sys.path.insert(0, %r); import foreground_wait_guard as g; g._runner(); "
             "print(any(os.path.basename(p) == 'scripts' for p in sys.path))" % os.path.join(HERE, "..", "hooks"))
    got = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    results.append((got.stdout.strip() == "False", "importing the runner leaves scripts off the search path",
                    "  (%s %s)" % (got.stdout.strip(), got.stderr[-200:])))

    failures = 0
    for ok, label, detail in results:
        failures += not ok
        print("%-4s %s%s" % ("ok" if ok else "FAIL", label, detail))
    print("\n%d/%d cases pass" % (len(results) - failures, len(results)))
    return 1 if failures else 0


if __name__ == "__main__":
    rc = main()
    test_s9_wait_rewrites()
    test_a_never_woken_callers_clamp_leaves_the_command_as_sent_and_a_seat_child_is_one()
    test_a_rewrite_note_rides_every_auto_mode_call_and_one_call_per_window_otherwise()
    sys.exit(rc)
