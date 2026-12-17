#!/usr/bin/env python3
"""The gate-inventory half of the `hooks/run_call_router.py` proof, through the live pre_bash_dispatch.

Every case that reads a branch's gate code runs only in a checkout that ships the gate scripts (`verify.ps1`, the
tools it launches and the guards they run), so this file is a godot-layer proof; the pure `test_run_call_router.py`
keeps the route and mention cases that a gate-less profile can run.

Two rewrites, both through `updatedInput`, never a permission decision:
1. Code from main, data from the target (cadence_godot2_report D1). A linked worktree's invocation of
   `.claude/scripts/{run_test_suite,verify,regression_gate,run_integration_batched}.ps1` runs main's copy with
   `-Repo <worktree>` unless the worktree's branch changed a gate script the entrypoints load (read from their own
   dot-source and launch lines at route time, committed since the merge-base with main or uncommitted): then it runs
   the branch's own copy, the code under test. Only the invocation shape is rewritten: a read-only mention, main's own script, another
   repo's worktree and a submodule pass untouched. `pwsh <script>.ps1` (the implicit -File), a wrapper's own
   working directory (`env -C`, `-WorkingDirectory`) and the floor's prefixes are the same invocation, not a mention.
   The notice names the copy that ran, the -Repo the call carries and the branch's code state (changed, unchanged,
   unknown), and repeats only for a route whose facts differ.
2. In a subagent or a `claude -p` child, a foreground suite or build call stays in the foreground with the caller's
   wait clamp as its timeout, so its verdict returns in that call; a scope, batched or gate run, and
   any run the caller backgrounded, runs in the background under the tool's ceiling. The orchestrator, a quick
   read-only flag and a mention pass untouched.

Cases feed real PreToolUse payloads on stdin against a planted linked worktree and assert on the emitted channel. An
exit outside {0, 2} or a traceback is CRASH.

Every repository this proof routes in is its own: `REPO`'s harness tree is copied under `TMP` and committed there
once (`_router_proof.build_repo`). A consumer of this layer is a bootstrapped `git init` with no commit for
`git worktree`, and a base read from the host checkout would make this proof's verdict the host's history.

    python3 .claude/tests/test_run_call_router_gate.py
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
from _router_proof import build_repo, git, plant_agent_tool, plant_checkout  # noqa: E402

TMP = tempfile.mkdtemp(prefix="rcr_")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
GATE = "regression_gate"
GATE_SCRIPT = GATE + ".ps1"
NAMES = ("run_test_suite", "verify", GATE, "run_integration_batched")
VERIFY_SUFFIX = "/.claude/scripts/" + "verify" + ".ps1"  # the suffix the router's notice names
GUARD = "tres_nullstrip_guard"  # the guard this proof plants; a stem, never a shipped-file citation
# The checkout's code the router and the gate read: copied into the proof's own repository, which is what it routes.
HARNESS_FILES = (".claude/hooks", ".claude/scripts", ".claude/tools",
                 ".claude/skills/project_subsystems/adaptation.json")


ROOT = build_repo(TMP, REPO, HARNESS_FILES)
MAIN = ROOT.replace("\\", "/")
BASE = git("rev-parse", "HEAD", cwd=ROOT).stdout.strip()
DISPATCH = os.path.join(ROOT, ".claude", "hooks", "pre_bash_dispatch.py")
sys.path.insert(0, os.path.join(ROOT, ".claude", "hooks"))
# The clamp is SUBAGENT_WAIT_MS because the proof plants no 1-hour cache TTL.
from foreground_wait_guard import SUBAGENT_WAIT_MS as CLAMP_MS  # noqa: E402
from run_call_router import BACKGROUND_TIMEOUT_MS  # noqa: E402


def add_worktree(tag, sparse=(".claude/scripts",)):
    """A real linked worktree of this proof's repo at its base commit, sparse to `sparse` (scripts by default): its
    git state is what the router reads, and a full checkout would cost ~20 s of file writes."""
    path = os.path.join(TMP, "wt-" + tag + "-" + uuid.uuid4().hex[:8]).replace("\\", "/")
    git("worktree", "add", "--detach", "--no-checkout", path, BASE, cwd=ROOT)
    atexit.register(git, "worktree", "remove", "--force", path, ok=False, cwd=ROOT)
    git("sparse-checkout", "set", "--cone", *sparse, cwd=path)
    git("read-tree", "-m", "-u", "HEAD", cwd=path)
    return path


def change_file(root, rel, commit=None):
    """Edit `<root>/<rel>`: left uncommitted, or committed under `commit`'s message."""
    with open(os.path.join(root, *rel.split("/")), "a", encoding="utf-8", newline="\n") as fh:
        fh.write("# rcr proof: this worktree's branch edited " + os.path.basename(rel) + "\n")
    if commit:
        git("add", rel, cwd=root)
        git("-c", "user.name=rcr proof", "-c", "user.email=rcr@example.invalid", "-c", "commit.gpgsign=false",
            "commit", "--no-verify", "-m", commit, cwd=root)


def change_script(root, name, commit=None):
    """Edit `.claude/scripts/<name>` in `root`: left uncommitted, or committed under `commit`'s message."""
    change_file(root, ".claude/scripts/" + name, commit)


WT = plant_checkout(TMP, "wt-pr101", MAIN + "/.git/worktrees/wt-pr101")
FOREIGN = plant_checkout(TMP, "foreign-wt", "C:/elsewhere/other/.git/worktrees/foreign-wt")
SUBMODULE = plant_checkout(TMP, "submodule", MAIN + "/.git/modules/Jmodot")


def call(command, tool="Bash", cwd=ROOT, agent="", agent_type="workflow-subagent", entrypoint="cli",
         background=None, transcript="", state=None, sidecar="", timeout=None, spawned=False):
    tool_input = {"command": command}
    if background is not None:
        tool_input["run_in_background"] = background
    if timeout is not None:
        tool_input["timeout"] = timeout
    payload = {"session_id": "rcr00001", "hook_event_name": "PreToolUse", "tool_name": tool, "cwd": cwd,
               "tool_input": tool_input}
    if agent:
        payload.update(agent_id=agent, agent_type=agent_type)
    if transcript:
        payload["transcript_path"] = transcript
    # Plant the live-editor probe's answer: the guard chain's floor guard reads this host's Godot
    # processes, so a live editor (another session's, or the owner's) would deny the build cases instead
    # of letting the router decide. A root this proof never builds in makes every checkout read not-live.
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_PROMPT_CACHE_TTL")}
    if sidecar:
        env["CLAUDE_CODE_SIDECAR"] = sidecar
    env.update(PYTHONIOENCODING="utf-8", HARNESS_HOOK_STATE_DIR=os.path.join(TMP, state or uuid.uuid4().hex),
               CLAUDE_CODE_ENTRYPOINT=entrypoint, CLAUDE_PROJECT_DIR=ROOT,
               HARNESS_LIVE_EDITOR_CHECKOUTS=os.path.join(TMP, "no-live-editor"))
    if GATE_SCRIPT in command:
        tool_input['command'] += ' # gate: final'
    if spawned:
        r = subprocess.run([sys.executable, DISPATCH], input=json.dumps(payload), capture_output=True, text=True,
                           encoding="utf-8", timeout=120, env=env, cwd=ROOT)
    else:
        # The dispatcher's `main()` in this process, as a spawn runs it; `spawned=True` is the one case that starts it.
        code, stdout, stderr, _ = _hook_call.call(DISPATCH, payload, env=env, cwd=ROOT)
        r = subprocess.CompletedProcess([DISPATCH], code, stdout, stderr)
    if r.returncode not in (0, 2) or "Traceback" in r.stderr:
        return {"crash": r.stderr[-400:]}
    try:
        out = json.loads(r.stdout or "{}").get("hookSpecificOutput") or {}
    except ValueError:
        out = {}
    if r.returncode == 2:
        out["blocked"] = r.stderr[-300:]
    if ' # gate: final' in out.get('updatedInput', {}).get('command', ''):
        out['updatedInput']['command'] = out['updatedInput']['command'].replace(' # gate: final', '', 1)
    return out


def rewritten(out):
    return (out.get("updatedInput") or {}).get("command")


def backgrounded(out):
    return (out.get("updatedInput") or {}).get("run_in_background") is True


def timeout_of(out):
    return (out.get("updatedInput") or {}).get("timeout")


RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append((bool(ok), label, "" if ok else "  (%s)" % str(detail)[:400]))


def untouched(label, out, command):
    """No rewrite: no updatedInput, or one that leaves both the command and the background flag as sent."""
    ui = out.get("updatedInput")
    ok = "crash" not in out and "blocked" not in out and (ui is None or (ui.get("command") == command
                                                                         and not ui.get("run_in_background")))
    check(label, ok, out)


def _denies(res, needle):
    """True when a dispatch result `{code, out, err}` denies naming `needle`: exit 2 with stderr, or a JSON deny (the
    floor's git check answers on the JSON one)."""
    try:
        hso = json.loads(res["out"]).get("hookSpecificOutput", {}) if res["out"].strip() else {}
    except ValueError:
        hso = {}
    reason = res["err"] + (hso.get("permissionDecisionReason") or "")
    return (res["code"] == 2 or hso.get("permissionDecision") == "deny") and needle in reason


def derivation_check():
    """The route reads the gate's code set at route time from the routed entrypoints' own lines — every `Join-Path`
    against the scripts directory, a relative `../tools/` launch and a `.claude/tools/` file's own imports,
    transitively — so the pure hook names no layer's file: a planted tree's set is exactly what its entrypoints load,
    a file none of them loads is not gate code, and a load the tree cannot answer reads unknown, which keeps main's
    copy. A launcher-only change keeps main's copy (case 1c)."""
    import run_call_router
    root = os.path.join(TMP, "gate-tree")
    scripts = os.path.join(root, ".claude", "scripts")
    tools = os.path.join(root, ".claude", "tools")
    os.makedirs(scripts)
    os.makedirs(tools)
    # Keys are stems: the names are this tree's fixture data, never a citation of a shipped script.
    loads = {"verify": ". (Join-Path $PSScriptRoot 'Left.ps1')\n"
                       "$tool = Join-Path $PSScriptRoot '../tools/Tool.py'\n",
             "run_test_suite": "$pins = @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.pin.ps1' -File)\n",
             "Left": "$deep = Join-Path $PSScriptRoot 'Deep.ps1'\n",
             "regression_gate": "$scripts = $PSScriptRoot\n. (Join-Path $scripts 'Right.ps1')\n"}
    entrypoints = sorted(name + ".ps1" for name in run_call_router.ENTRYPOINTS)
    for name in entrypoints + ["Left.ps1", "Deep.ps1", "Right.ps1", "Loose.ps1", "Planted.pin.ps1"]:
        with open(os.path.join(scripts, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(loads.get(name[:-4], "# planted: names no script\n"))
    for name, body in (("Tool.py", "import Helper\n"), ("Helper.py", "from extra import thing\n"),
                       ("extra.py", "thing = 1\n")):
        with open(os.path.join(tools, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
    want = {".claude/scripts/" + name
            for name in entrypoints + ["Left.ps1", "Deep.ps1", "Right.ps1", "Planted.pin.ps1"]} \
        | {".claude/tools/" + name for name in ("Tool.py", "Helper.py", "extra.py")} \
        | {".claude/hooks/_gate_code.py"}  # the owner module the gate launches
    got = run_call_router._gate_dependencies(root)
    check("the route derives the gate's code set from the entrypoints' own lines: ps1 loads, a ../tools launch, a "
          "*.pin.ps1 filter and the tool's own imports, transitively", got == want, (got, want))
    check("...a file no entrypoint loads is not gate code", got is not None and ".claude/scripts/Loose.ps1" not in got,
          got)
    # The guards StaticGuards.ps1 runs from its own table and the project's `gate_guards` are code the gate runs:
    # a branch that changes one is a branch whose gate code changed.
    hooks = os.path.join(root, ".claude", "hooks")
    os.makedirs(hooks)
    with open(os.path.join(scripts, "StaticGuards.ps1"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("$guards = [ordered]@{\n    nullstrip = '%s.py'\n}\n" % GUARD)
    with open(os.path.join(scripts, "regression_gate.ps1"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(". (Join-Path $PSScriptRoot 'StaticGuards.ps1')\n")
    with open(os.path.join(hooks, GUARD + ".py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("x = 1\n")
    with open(os.path.join(hooks, "planted_guard.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("x = 1\n")
    project = os.path.join(root, ".claude", "skills", "project_subsystems")
    os.makedirs(project)
    with open(os.path.join(project, "adaptation.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"gate_guards": json.dumps({"planted": "planted_guard.py"})}, fh)
    guarded = run_call_router._gate_dependencies(root)
    check("the route covers the static guards StaticGuards.ps1 runs from its own table and the project's gate_guards",
          guarded is not None and {".claude/hooks/" + GUARD + ".py", ".claude/hooks/planted_guard.py"}
          <= guarded, guarded)
    # A branch that ADDS a project guard holds the file in its own tree, not in the code root the route reads: the
    # route must name it (so the branch's file reads changed), never read the whole route unknown.
    os.remove(os.path.join(hooks, "planted_guard.py"))
    added = run_call_router._gate_dependencies(root)
    check("...a project guard the code root lacks stays in the set, so a branch that adds one routes to its own copy",
          added is not None and ".claude/hooks/planted_guard.py" in added, added)
    with open(os.path.join(scripts, "Right.ps1"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(". (Join-Path $PSScriptRoot 'Gone.ps1')\n")
    after = run_call_router._gate_dependencies(root)
    check("...a load of a file the tree lacks reads unknown, so main's copy runs", after is None, after)


def unit_route(command, session, soft_text=None, cwd=ROOT):
    """route() in this process, with a private hook-state dir and the delegate markers this process may inherit
    cleared; `soft_text` patches the git read the change test makes."""
    from unittest import mock
    import run_call_router
    payload = {"session_id": session, "hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": cwd,
               "tool_input": {"command": command}}
    env = {"HARNESS_HOOK_STATE_DIR": os.path.join(TMP, "state-" + session), "CLAUDE_CODE_ENTRYPOINT": "cli",
           "CLAUDE_CODE_SIDECAR": ""}
    with mock.patch.dict(os.environ, env):
        if soft_text is None:
            return run_call_router.route(payload)
        with mock.patch.object(run_call_router._git_run, "soft_text", soft_text):
            return run_call_router.route(payload)


def changed_scripts_check():
    """The change test's fail-open arms: a git that cannot answer is unknown and keeps main's copy, and a ref that
    cannot be read falls through origin/main -> main -> origin/HEAD."""
    import run_call_router

    def reading(status, diffs):
        def soft_text(argv, **_kwargs):
            if argv[0] == "status":
                return status
            return diffs.get(argv[2].split("...", 1)[0])
        return soft_text

    def answer(read):
        from unittest import mock
        with mock.patch.object(run_call_router._git_run, "soft_text", read):
            return run_call_router._changed_scripts(ROOT)

    check("_changed_scripts: a status read that fails answers unknown (main's copy, not 'changed nothing')",
          answer(reading(None, {})) == "unknown", answer(reading(None, {})))
    check("_changed_scripts: a clean status whose commit diff cannot be read answers unknown",
          answer(reading("", {"origin/main": None, "main": None, "origin/HEAD": None})) == "unknown", None)
    check("_changed_scripts: an unreadable origin/main falls back to main, whose changed name decides",
          answer(reading("", {"origin/main": None, "main": ".claude/hooks/_gate_code.py\n"})) == "changed", None)
    check("_changed_scripts: every ref readable and clean answers unchanged",
          answer(reading("", {"origin/main": ""})) == "unchanged", None)


def main():
    import run_call_router
    # The planted branch edits name real gate scripts, read from the router's own inventory: the proof holds
    # whatever the gate's file set becomes, and it cites no layer's script by a bare name.
    gate_scripts = sorted(path.rsplit('/', 1)[1] for path in (run_call_router._gate_dependencies(MAIN) or ())
                          if path.startswith('.claude/scripts/') and path.endswith('.ps1'))
    transitive_script = next(name for name in gate_scripts if name[:-4] not in NAMES)
    # --- 1. worktree script -> main's script + -Repo (orchestrator: no backgrounding) ---
    for name in NAMES:
        cmd = "pwsh -NoProfile -File %s/.claude/scripts/%s.ps1 -X 1" % (WT, name)
        out = call(cmd)
        want = "pwsh -NoProfile -File %s/.claude/scripts/%s.ps1 -Repo %s -X 1" % (MAIN, name, WT)
        check("a worktree's %s.ps1 invocation runs main's copy with -Repo <worktree>" % name, rewritten(out) == want,
              out)
        check("...only a non-detached gate is backgrounded in the orchestrator",
              backgrounded(out) == (name == GATE), out)
    redirect = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % WT
    first, again = call(redirect, state="redirect-once"), call(redirect, state="redirect-once")
    check("the redirect is explained once per window and applied every time",
          bool(first.get("additionalContext")) and not again.get("additionalContext")
          and rewritten(first) == rewritten(again) != "", (first, again))

    spawn_cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -X 1" % WT
    check("the dispatcher run as a process answers what the in-process call answers",
          call(spawn_cmd, spawned=True) == call(spawn_cmd) and rewritten(call(spawn_cmd)) is not None, call(spawn_cmd, spawned=True))
    cmd = "cd %s && pwsh -NoProfile -ExecutionPolicy Bypass -File .claude/scripts/verify.ps1 -Scope AI" % WT
    out = call(cmd)
    check("a relative path after `cd <worktree> &&` resolves against that worktree",
          rewritten(out) == "cd %s && pwsh -NoProfile -ExecutionPolicy Bypass -File %s/.claude/scripts/"
                            "verify.ps1 -Repo %s -Scope AI" % (WT, MAIN, WT), out)
    cmd = "pwsh -NoProfile -File .claude/scripts/run_test_suite.ps1 -Filter X"
    out = call(cmd, cwd=WT)
    check("a relative path resolves against the payload cwd when it is a worktree",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/run_test_suite.ps1 -Repo %s "
                            "-Filter X" % (MAIN, WT), out)
    cmd = "& '%s/.claude/scripts/%s' -StaticOnly" % (WT, GATE_SCRIPT)
    out = call(cmd, tool="PowerShell")
    check("a PowerShell-tool call operator invocation is redirected, quotes kept",
          rewritten(out) == "& '%s/.claude/scripts/%s' -Repo %s -StaticOnly" % (MAIN, GATE_SCRIPT, WT), out)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (WT, WT)
    out = call(cmd)
    check("a call already carrying -Repo gets main's path and no second -Repo",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (MAIN, WT), out)

    for label, cmd in (
            ("a read-only `cat` of a worktree script", "cat %s/.claude/scripts/verify.ps1" % WT),
            ("a grep of a worktree script", "grep -n Repo %s/.claude/scripts/run_test_suite.ps1" % WT),
            ("a `git show` of a worktree script", "git -C %s show HEAD:.claude/scripts/verify.ps1" % WT),
            ("a pwsh -Command that reads the script", 'pwsh -NoProfile -Command "Get-Content %s/.claude/scripts/'
                                                       'verify.ps1"' % WT),
            ("a heredoc fed to python that quotes the invocation", "python3 - <<'EOF'\nprint('pwsh -File %s/.claude/"
                                                                    "scripts/verify.ps1')\nEOF" % WT),
            ("main's own script", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % MAIN),
            ("a worktree's engine_run.ps1 (it already takes --path)", "pwsh -NoProfile -File %s/.claude/scripts/"
                                                                       "engine_run.ps1 --path . --import" % WT),
            ("another repository's worktree", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % FOREIGN),
            ("a submodule checkout", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % SUBMODULE)):
        expected = 'MSYS_NO_PATHCONV=1 ' + cmd if 'git show' in label else cmd
        untouched("must-allow, no runner rewrite: %s" % label, call(cmd), expected)

    # --- 1b. the route follows the branch's own script changes; prefixes are read by the floor's walker ---
    # A branch that edited the gate machinery is the thing under test, so its worktree's scripts run; one that
    # edited none runs main's, current locks and verdict logic. `timeout 60 pwsh` is the same invocation to the
    # shell, and every invocation the walker reads routes the same way.
    stale, changed = add_worktree("stale"), add_worktree("changed")
    change_script(changed, gate_scripts[0], commit="proof: the branch edits " + gate_scripts[0])

    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % changed
    out = call(cmd)
    check("a worktree whose branch committed a gate-script change runs its own copy",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (changed, changed),
          out)
    check("...and the context line names the branch's own copy",
          changed + VERIFY_SUFFIX in (out.get("additionalContext") or ""), out)

    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % stale
    out = call(cmd)
    check("a stale worktree that changed no script runs main's copy with -Repo",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (MAIN, stale),
          out)
    check("...and the context line names main's copy",
          MAIN + VERIFY_SUFFIX in (out.get("additionalContext") or ""), out)

    change_script(stale, gate_scripts[0])
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % stale
    out = call(cmd)
    check("an uncommitted gate-script edit also runs the worktree's own copy",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (stale, stale),
          out)

    cmd = "timeout 60 pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Detach -NoReuse" % changed
    out = call(cmd)
    check("a timeout-prefixed gate call from a worktree is routed",
          rewritten(out) == ("timeout 60 pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Repo %s "
                             "-Detach -NoReuse" % (changed, changed)), out)
    check("...and a detached gate stays in the foreground", not backgrounded(out), out)

    for label, mention in (
            ("a heredoc", 'python3 - <<\'EOF\'\nprint("pwsh -NoProfile -File %s/.claude/scripts/verify.ps1")\nEOF'
                          % changed),
            ("a quoted word", 'grep -n "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1" notes.md' % changed),
            ("a comment", '# pwsh -NoProfile -File %s/.claude/scripts/verify.ps1' % changed)):
        untouched("must-allow: %s naming the changed worktree's script is a mention" % label, call(mention), mention)

    # --- 1c. the change test is the gate dependency inventory, not the whole scripts directory ---
    # A launcher the gate never loads is not gate code; a helper a gate script dot-sources transitively is.
    launcher, transitive = add_worktree("launcher"), add_worktree("transitive")
    change_script(launcher, "antigravity_sidecar.sh", commit="proof: the branch edits a sidecar launcher")
    change_script(transitive, transitive_script, commit="proof: the branch edits a transitively loaded helper")

    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % launcher
    out = call(cmd)
    check("a launcher-only change under .claude/scripts/ keeps main's gate copy",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (MAIN, launcher),
          out)
    check("...and the notice names the branch's state as unchanged",
          "unchanged" in (out.get("additionalContext") or ""), out)

    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % transitive
    out = call(cmd)
    check("a change to a transitively dot-sourced gate helper runs the branch's own copy",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI"
                            % (transitive, transitive), out)
    tool = add_worktree("tool", (".claude/scripts", ".claude/tools"))
    change_file(tool, ".claude/tools/machine_slots.py", commit="proof: the branch edits the lane pool tool")
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Detach -StaticOnly" % tool
    out = call(cmd)
    check("a branch that changed only the lane pool tool the gate launches runs its own gate copy with -NoReuse",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Repo %s -NoReuse "
                            "-Detach -StaticOnly" % (tool, tool), out)
    guard = add_worktree("guard", (".claude/scripts", ".claude/hooks"))
    change_file(guard, ".claude/hooks/" + GUARD + ".py", commit="proof: the branch edits a static guard")
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Detach -StaticOnly" % guard
    out = call(cmd)
    check("a branch that changed only a static guard the gate runs runs its own gate copy with -NoReuse",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Repo %s -NoReuse "
                            "-Detach -StaticOnly" % (guard, guard), out)
    derivation_check()

    # --- 1d. a branch's own gate copy is told -NoReuse: the ledger's digest excludes .claude/ ---
    # The run exists to prove the branch's changed gate code, so a PASS a different gate code recorded cannot serve it.
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Detach -StaticOnly" % changed
    out = call(cmd)
    check("a branch's own gate copy gains -NoReuse, so a cached PASS from other gate code cannot serve",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Repo %s -NoReuse "
                            "-Detach -StaticOnly" % (changed, changed), out)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Detach -StaticOnly" % launcher
    out = call(cmd)
    check("a worktree running main's gate gains no -NoReuse",
          rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Repo %s -Detach "
                            "-StaticOnly" % (MAIN, launcher), out)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/regression_gate.ps1 -Repo %s -NoReuse" % (changed, changed)
    out = call(cmd)
    check("a branch gate call that already spells -NoReuse keeps exactly one",
          (rewritten(out) or "").count("-NoReuse") == 1, out)

    # --- 1e. PowerShell's implicit file operand and a wrapper's own working directory ---
    cmd = "pwsh -NoProfile %s/.claude/scripts/verify.ps1 -Scope AI" % changed
    out = call(cmd)
    check("pwsh's implicit file operand (no -File) routes to the branch's own copy",
          rewritten(out) == "pwsh -NoProfile %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (changed, changed), out)
    cmd = "pwsh -NoProfile %s/.claude/scripts/verify.ps1" % changed
    out = call(cmd)
    check("...and a bare script operand with no argument after it routes the same way",
          rewritten(out) == "pwsh -NoProfile %s/.claude/scripts/verify.ps1 -Repo %s" % (changed, changed), out)
    cmd = "pwsh -NoProfile -ExecutionPolicy Bypass %s/.claude/scripts/verify.ps1 -Scope AI" % changed
    out = call(cmd)
    check("...past a value-taking pwsh option",
          rewritten(out) == "pwsh -NoProfile -ExecutionPolicy Bypass %s/.claude/scripts/verify.ps1 -Repo %s "
                            "-Scope AI" % (changed, changed), out)
    cmd = "pwsh -NoProfile -File:%s/.claude/scripts/verify.ps1 -Scope AI" % changed
    out = call(cmd)
    check("PowerShell's inline -File:<path> spelling is the file operand, so the call routes",
          rewritten(out) == "pwsh -NoProfile -File:%s/.claude/scripts/verify.ps1 -Repo %s -Scope AI"
                            % (changed, changed), out)
    cmd = "env -C %s pwsh -NoProfile -File .claude/scripts/verify.ps1 -Scope AI" % launcher
    out = call(cmd)
    check("env -C sets the child's directory, so its relative script path resolves in the worktree",
          rewritten(out) == "env -C %s pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI"
                            % (launcher, MAIN, launcher), out)
    cmd = "pwsh -NoProfile -WorkingDirectory %s -File .claude/scripts/verify.ps1 -Scope AI" % changed
    out = call(cmd)
    check("PowerShell's -WorkingDirectory sets the child's directory for a relative script path",
          rewritten(out) == "pwsh -NoProfile -WorkingDirectory %s -File .claude/scripts/verify.ps1 -Repo %s "
                            "-Scope AI" % (changed, changed), out)
    for label, cmd in (
            ("an env -C read of the script", "env -C %s cat .claude/scripts/verify.ps1" % changed),
            ("an env-shaped grep of the script", "env -C %s grep -n Repo .claude/scripts/verify.ps1" % changed)):
        untouched("must-allow: %s is a mention, not a run" % label, call(cmd), cmd)

    # --- 1f. one route outcome drives the rewrite and the notice ---
    # The notice is the reader's only fact about whose code and data the run proved, so it names the -Repo the call
    # carries, the copy that runs and whether the branch's gate scripts changed, changed nothing, or could not be read.
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo C:/other/checkout -Scope AI" % changed
    out = call(cmd, state="caller-repo")
    ctx = out.get("additionalContext") or ""
    check("a caller's own -Repo is the one the notice names, since the router inserts none",
          "-Repo C:/other/checkout" in ctx and "-Repo " + changed not in ctx, out)
    updated, contexts = unit_route(cmd, "unit-caller-repo")
    check("...and the caller's path leaves the call's arguments as sent",
          updated.get("command", cmd) == cmd, updated)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % WT
    updated, contexts = unit_route(cmd, "unit-unknown", soft_text=lambda *_a, **_k: None)
    check("a failed git read keeps main's copy",
          updated.get("command") == "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI"
                                    % (MAIN, WT), updated)
    check("...and the notice says the branch's state is unknown, not that it changed no gate script",
          len(contexts) == 1 and "unknown" in contexts[0] and "changed no gate script" not in contexts[0], contexts)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI; pwsh -NoProfile -File %s/.claude/scripts/" \
          "verify.ps1 -Scope AI" % (changed, launcher)
    updated, contexts = unit_route(cmd, "unit-mixed")
    joined = "\n".join(contexts)
    check("a mixed call emits one notice per distinct route: the branch's copy and main's copy",
          len(contexts) == 2 and changed + VERIFY_SUFFIX in joined
          and MAIN + VERIFY_SUFFIX in joined, contexts)
    check("...and each invocation is rewritten to the copy its own branch state chose",
          "File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (changed, changed) in updated.get("command", "")
          and "File %s/.claude/scripts/verify.ps1 -Repo %s -Scope AI" % (MAIN, launcher) in updated.get("command", ""),
          updated)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI; pwsh -NoProfile -File %s/.claude/scripts/" \
          "verify.ps1 -Scope AI" % (launcher, launcher)
    updated, contexts = unit_route(cmd, "unit-same")
    check("an identical second route repeats no notice", len(contexts) == 1, contexts)

    # --- 1g. the change test's fail-open arms ---
    changed_scripts_check()

    # --- 2. subagent / claude -p child: a suite or build waits in the foreground; a long run starts in the background ---
    # Waiting is a delegate's next step, so the run's own call returns its verdict: one turn, not a launch plus waits.
    # The caller's clamp bounds the call (a longer one returns to an expired prompt cache); a run still going there is
    # moved to the background by the client, which ends that output file with its own exit line for run_wait.py; the router rewrites no command for it.
    for label, cmd in (
            ("run_test_suite", "pwsh -NoProfile -File %s/.claude/scripts/run_test_suite.ps1 -Filter X -Label X" % MAIN),
            ("engine_run", "pwsh -NoProfile -File .claude/scripts/engine_run.ps1 --path . --import"),
            ("dotnet build", "dotnet build"),
            ("dotnet test after cd", "cd C:/x && dotnet test --filter Y"),
            ("an env-prefixed dotnet build", "MSYS_NO_PATHCONV=1 dotnet build App.csproj")):
        out = call(cmd, agent="agent-wf")
        check("a Workflow subagent's foreground %s call waits in the foreground at its clamp" % label,
              not backgrounded(out) and timeout_of(out) == CLAMP_MS
              and rewritten(out) == cmd, out)
        check("...with a line naming run_wait.py", "run_wait.py" in (out.get("additionalContext") or ""), out)
    # A scope, batched or gate run can outlast a moved command's 10 minutes, so it starts in the background; the wait
    # client ends a never-woken caller's background Bash call's output file with the exit line run_wait.py ends on.
    for label, cmd in (
            ("verify", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % MAIN),
            (GATE, "pwsh -NoProfile -File %s/.claude/scripts/%s" % (MAIN, GATE_SCRIPT)),
            ("run_integration_batched", "pwsh -NoProfile -File %s/.claude/scripts/run_integration_batched.ps1 -Only AI"
                                              % MAIN)):
        out = call(cmd, agent="agent-wf")
        check("a Workflow subagent's foreground %s call starts in the background" % label,
              backgrounded(out) and rewritten(out) == cmd, out)
        check("...with a line naming run_wait.py", "run_wait.py" in (out.get("additionalContext") or ""), out)
    out = call("dotnet test --filter Y", entrypoint="sdk-cli")
    check("a claude -p child's foreground dotnet test waits in the foreground at its clamp",
          not backgrounded(out) and timeout_of(out) == CLAMP_MS, out)
    out = call("dotnet test --filter Y", sidecar="deepseek")
    check("a seat launcher's child (entrypoint cli, CLAUDE_CODE_SIDECAR set) is a delegate: its dotnet test waits at its clamp",
          not backgrounded(out) and timeout_of(out) == CLAMP_MS, out)
    out = call("dotnet build", agent="agent-tool", agent_type="general-purpose",
               transcript=plant_agent_tool(TMP, "rcr00001", "agent-tool"))
    check("an Agent-tool subagent's dotnet build waits in the foreground at its clamp",
          not backgrounded(out) and timeout_of(out) == CLAMP_MS, out)
    out = call("dotnet build", agent="agent-tool", agent_type="general-purpose", background=True, state="agent-bg",
               transcript=plant_agent_tool(TMP, "rcr00001", "agent-tool"))
    check("an Agent-tool subagent's backgrounded dotnet build stays in the background under the ceiling",
          backgrounded(out) and timeout_of(out) == BACKGROUND_TIMEOUT_MS, out)
    out = call("pwsh -NoProfile -File .claude/scripts/verify.ps1 -Scope AI", agent="agent-tool",
               agent_type="general-purpose", transcript=plant_agent_tool(TMP, "rcr00001", "agent-tool"))
    ctx = out.get("additionalContext") or ""
    check("an Agent-tool subagent's scope run starts in the background, told its exit wakes it",
          backgrounded(out) and "wakes you" in ctx and "run_wait.py" not in ctx, out)
    cmd = "pwsh -NoProfile -File %s/.claude/scripts/run_test_suite.ps1 -Filter X" % WT
    out = call(cmd, agent="agent-wf")
    check("a subagent's worktree run is redirected to main and waits in the foreground",
          not backgrounded(out) and rewritten(out) == "pwsh -NoProfile -File %s/.claude/scripts/run_test_suite.ps1 -Repo "
                                                      "%s -Filter X" % (MAIN, WT), out)

    # A `claude -p` child's client kills a background call at its own `timeout`, while the runner bounds its own life
    # (Get-SuiteRunBounds): the router gives every run it backgrounds the Bash tool's ceiling, so the runner's bound is
    # the only one that fires. A foreground run's timeout is the caller's clamp, whatever the caller sent.
    run = "pwsh -NoProfile -File %s/.claude/scripts/run_test_suite.ps1 -Filter X -TimeoutMs 1500000" % MAIN
    for label, cmd, kw in (
            ("a delegate's foreground run with a long timeout", run, {"agent": "agent-wf", "timeout": 600000}),
            ("a delegate's foreground run with no timeout", run, {"agent": "agent-wf"}),
            ("a delegate's foreground dotnet test", "dotnet test", {"agent": "agent-wf", "timeout": 120000})):
        out = call(cmd, **kw)
        check("%s runs in the foreground at the caller's clamp" % label,
              not backgrounded(out) and timeout_of(out) == CLAMP_MS, out)
    for label, cmd, kw in (
            ("a delegate's foreground scope run", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % MAIN,
             {"agent": "agent-wf", "timeout": 600000}),
            ("a delegate's run it already backgrounded with a short timeout", run,
             {"agent": "agent-wf", "background": True, "timeout": 900000}),
            ("an orchestrator's foreground non-detached gate", "pwsh -File %s/.claude/scripts/%s" % (MAIN, GATE_SCRIPT),
             {"timeout": 600000})):
        out = call(cmd, **kw)
        check("%s runs in the background under the tool's ceiling timeout" % label,
              backgrounded(out) and timeout_of(out) == BACKGROUND_TIMEOUT_MS, out)
    for label, cmd, kw in (
            ("a delegate's quick verify -SelfTest", "pwsh -NoProfile -File .claude/scripts/verify.ps1 -SelfTest", {}),
            ("a delegate's dotnet --info", "dotnet --info", {}),
            ("a delegate's grep naming dotnet test", 'grep -n "dotnet test" a.md', {})):
        out = call(cmd, agent="agent-wf", timeout=100000, **kw)
        check("%s keeps its own timeout" % label, "crash" not in out and timeout_of(out) in (None, 100000), out)

    for label, cmd, kw in (
            ("the orchestrator's foreground dotnet build", "dotnet build", {}),
            ("the orchestrator's foreground verify run", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -Scope AI" % MAIN,
             {}),
            ("a subagent's already-backgrounded run", "pwsh -NoProfile -File %s/.claude/scripts/run_test_suite.ps1 "
                                                      "-Filter X" % MAIN, {"agent": "agent-wf", "background": True}),
            ("a subagent's grep naming dotnet test", 'grep -n "dotnet test" .claude/skills/testing/SKILL.md',
             {"agent": "agent-wf"}),
            ("a subagent's echo naming dotnet build", "echo dotnet build", {"agent": "agent-wf"}),
            ("a subagent's cat of verify.ps1", "cat .claude/scripts/verify.ps1", {"agent": "agent-wf"}),
            ("a subagent's quick verify -SelfTest", "pwsh -NoProfile -File %s/.claude/scripts/verify.ps1 -SelfTest" % MAIN,
             {"agent": "agent-wf"}),
            ("a subagent's dotnet --info", "dotnet --info", {"agent": "agent-wf"})):
        out = call(cmd, **kw)
        ui = out.get("updatedInput")
        ok = "crash" not in out and "blocked" not in out and (
            ui is None or (ui.get("command") == cmd
                           and ui.get("run_in_background") == kw.get("background")))
        check("untouched: %s" % label, ok, out)

    for cmd in ('pwsh -File %s/.claude/scripts/%s' % (MAIN, GATE_SCRIPT),
                '& "%s/.claude/scripts/%s" -StaticOnly' % (MAIN, GATE_SCRIPT)):
        out = call(cmd, tool='PowerShell' if cmd.startswith('&') else 'Bash')
        check('a foreground non-detached gate is backgrounded in the orchestrator', backgrounded(out), out)
    cmd = 'pwsh -File %s/.claude/scripts/%s -Detach' % (MAIN, GATE_SCRIPT)
    untouched('a detached gate in the orchestrator is unchanged', call(cmd), cmd)

    for cmd in ('pwsh -Command "dotnet build"', 'env TEST=1 dotnet test'):
        out = call(cmd, agent='agent-wf')
        check('wrapped native build/test action waits in the foreground at its clamp: ' + cmd,
              not backgrounded(out) and timeout_of(out) == CLAMP_MS, out)
    cmd = 'pwsh -Command "Get-Content .claude/scripts/verify.ps1"'
    untouched('wrapped PowerShell mention stays untouched in a delegate', call(cmd, agent='agent-wf'), cmd)

    # A router fault must cost only the rewrite: the guard chain after it still decides.
    probe = (
        "import json, sys\n"
        "sys.path.insert(0, %r)\n"
        "import run_call_router, pre_bash_dispatch\n"
        "def boom(payload): raise RuntimeError('planted router fault')\n"
        "run_call_router.route = boom\n"
        "payload = {'session_id': 'rcr00002', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',\n"
        "           'cwd': %r, 'tool_input': {'command': 'git reset --hard'}}\n"
        "code, out, err = pre_bash_dispatch.dispatch(json.dumps(payload))\n"
        "print(json.dumps({'code': code, 'out': out, 'err': err}))\n"
    ) % (os.path.normpath(os.path.join(HERE, "..", "hooks")), ROOT)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", HARNESS_HOOK_STATE_DIR=os.path.join(TMP, uuid.uuid4().hex),
               CLAUDE_PROJECT_DIR=ROOT, HARNESS_LIVE_EDITOR_CHECKOUTS=os.path.join(TMP, "no-live-editor"))
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, encoding="utf-8",
                       timeout=120, env=env, cwd=ROOT)
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
        denied = _denies(res, "git reset --hard")
    except (ValueError, IndexError, KeyError):
        res, denied = r.stderr[-400:], False
    check("a router fault leaves the guard chain deciding (planted fault, git reset --hard still denied)", denied, res)

    for label, plant in (
            ('absent router', "original = _optional_hooks.present\n"
                              "_optional_hooks.present = lambda name: name != 'run_call_router' and original(name)\n"),
            ('router import fault', "original = _optional_hooks.importlib.import_module\n"
                                    "def importing(name):\n"
                                    " if name == 'run_call_router': raise RuntimeError('planted import fault')\n"
                                    " return original(name)\n"
                                    "_optional_hooks.importlib.import_module = importing\n")):
        probe = ("import json, sys\n"
                 "sys.path.insert(0, %r)\n"
                 "import _optional_hooks\n" + plant +
                 "import pre_bash_dispatch\n"
                 "payload = {'tool_name': 'Bash', 'cwd': %r,\n"
                 "           'tool_input': {'command': 'git reset --hard'}}\n"
                 "code, out, err = pre_bash_dispatch.dispatch(json.dumps(payload))\n"
                 "print(json.dumps({'code': code, 'out': out, 'err': err}))\n"
                 ) % (os.path.normpath(os.path.join(HERE, '..', 'hooks')), ROOT)
        r = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True, encoding='utf-8',
                           timeout=120, env=env, cwd=ROOT)
        try:
            res = json.loads(r.stdout.strip().splitlines()[-1])
            ok = r.returncode == 0 and _denies(res, 'git reset --hard')
        except (ValueError, IndexError, KeyError):
            res, ok = r.stderr[-400:], False
        check(label + ' leaves the guard chain deciding', ok, res)
    router = os.path.join(HERE, '..', 'hooks', 'run_call_router.py')
    with open(router, encoding='utf-8') as source:
        text = source.read()
    check('the route-only router has no dead main or dynamic sys import',
          'def main(' not in text and "__import__('sys')" not in text)

    failures = 0
    for ok, label, detail in RESULTS:
        failures += not ok
        print("%-4s %s%s" % ("ok" if ok else "FAIL", label, detail))
    print("\n%d/%d cases pass" % (len(RESULTS) - failures, len(RESULTS)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
