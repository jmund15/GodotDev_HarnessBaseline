"""Re-runnable proof that a brief's wording never decides a nested fan-out.

A delegate holds no Workflow or Agent tool (orchestration section 0), and a brief says what it
likes: it names an engine, quotes a command, orders a lens. Two decisions rest on facts instead:

  1. hooks/dispatch_mechanism_guard.py reads no brief. Every brief below, including each that once
     denied ("Use /delegate ...", "dispatch through review_fanout.js", "Workflow({ ... })"), is
     admitted, and a real lens brief from tools/lens_briefs.py stays admitted.
  2. A job that DECLARES the command it runs (`runs: ["/<name>"]`) is refused when that command's
     `allowed-tools` grants a tool its kind lacks, a fan-out command's Workflow or Agent included
     (tool_profiles.operations_refusal, called through workflow_provider_guard). The declaration is
     the only input: the same job with the order in prose and nothing declared is admitted.

    python3 .claude/tests/test_nested_fanout_guard.py
"""
import json
import re
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
import _mcp_plant  # noqa: E402

# A kind's profile resolves the servers the machine and project register; the proof plants them.
_mcp_plant.plant()
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import workflow_provider_guard as wpg  # noqa: E402
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
HOOK = os.path.join(HERE, "..", "hooks", "dispatch_mechanism_guard.py")
BRIEFS = os.path.join(HERE, "..", "tools", "lens_briefs.py")
LENS = os.path.join(HERE, "..", "tools", "lens.py")
# lens_briefs refuses a pin outside a seat's lens tier, so the real-brief cases pin a row serving every tier they use.
with open(os.path.join(HERE, "..", "reference", "external_models.json"), encoding="utf-8") as _fh:
    SERVING_PIN = next(m["id"] for m in json.load(_fh)["models"] if m.get("transport") == "anthropic"
                       and {"architect", "executor", "fanout"} <= set(m.get("roles") or []))

AGENTS_DIR = os.path.join(HERE, "..", "commands", "agents")
REVIEW_REGISTRY = os.path.join(AGENTS_DIR, "review_agents.md")
PLAN_CHECK_REGISTRY = os.path.join(AGENTS_DIR, "plan_check_agents.md")

ALLOW, DENY = "allow", "deny"


def denies_when_shipped(stem):
    """DENY when the coding-layer command is installed; a project without it has no such command to nest."""
    return DENY if os.path.isfile(os.path.join(HERE, "..", "commands", stem + ".md")) else ALLOW
MARKERS = ("Dispatch Shape — decide this " + "FIRST") + "\n" + ("Every dispatched agent " + "pins both") + "\n"


def checked_run(args, allowed=(0, 2), **kwargs):
    result = subprocess.run(args, **kwargs)
    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode not in allowed or "Traceback (most recent call last)" in combined:
        raise RuntimeError("helper subprocess failed (exit %d): %s" % (
            result.returncode, combined[-1000:]))
    return result


PLACEHOLDER_KEYS = ["review-lens-a", "review-lens-b"]


def review_keys():
    """The first two review lenses with a fenced prompt block, or None when the project holds fewer.

    Each project names its own lenses in `review_agents.project.md`; the shared registry holds only the preamble.
    A project without lenses has none to name: the brief texts only quote a key."""
    if not os.path.isfile(REVIEW_REGISTRY):
        return None
    def lens(*args):
        return checked_run([sys.executable, LENS] + list(args), allowed=(0,), capture_output=True,
                           text=True, encoding="utf-8", cwd=ROOT, timeout=60).stdout
    listed = [line.split()[0] for line in lens("index", "review").splitlines()
              if line.strip() and not line.startswith("#")]
    keys = []
    for key in listed:
        if len(keys) == 2:
            break
        if "```\n" in lens("get", key):
            keys.append(key)
    return keys if len(keys) == 2 else None


STATE = tempfile.mkdtemp(prefix="nestedfanout_state_")


def run(payload, extra_env=None):
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=STATE, **(extra_env or {}))
    # The doctrine check is not under test: the doctrine is loaded, so only the nested-fan-out check decides.
    _hook_call.arm_doctrine(payload.get("session_id") or "", STATE,
                            root=env.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())
    r = checked_run([sys.executable, HOOK], input=json.dumps(payload, ensure_ascii=False),
                    capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    out = (r.stdout or "").strip()
    if not out or out == "{}":
        return ALLOW, ""
    hook = (json.loads(out).get("hookSpecificOutput") or {})
    return (DENY, hook.get("permissionDecisionReason", "")) if hook.get("permissionDecision") == "deny" else (ALLOW, out)


def main():
    try:
        real_keys = review_keys()
    except RuntimeError as exc:
        print("FAIL lens.py index review did not run:", exc)
        return 1
    key_a, key_b = real_keys or PLACEHOLDER_KEYS
    tmp = tempfile.mkdtemp(prefix="nestedfanout_")
    transcript = os.path.join(tmp, "t.jsonl")
    with open(transcript, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"role": "user", "content": MARKERS}, ensure_ascii=False) + "\n")

    def agent(prompt):
        # The Agent tool is denied project-wide; a delegate's inline brief reaches the guard as a Workflow seat prompt.
        return {"tool_name": "Workflow", "transcript_path": transcript,
                "tool_input": {"args": {"agents": [{"key": "seat", "prompt": prompt}]}}}

    def workflow(jobs):
        return {"tool_name": "Workflow", "transcript_path": transcript,
                "tool_input": {"scriptPath": ".claude/workflows/dispatch.js", "args": {"jobs": jobs}}}

    def brief(name, text):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return {"label": name, "promptPath": p, "model": "sonnet", "effort": "low", "agentType": "general-purpose"}

    def plant_root(name, commands):
        root = os.path.join(tmp, name)
        os.makedirs(os.path.join(root, ".claude", "commands"))
        for stem, front in commands.items():
            with open(os.path.join(root, ".claude", "commands", stem + ".md"), "w", encoding="utf-8",
                      newline="\n") as fh:
                fh.write("---\ndescription: planted\n" + front + "---\n\nBody.\n")
        return root

    PLANTED = plant_root("planted_root", {"planted_fanout": "allowed-tools: Read, Workflow\n",
                                          "planted_plain": "allowed-tools: Bash(git grep:*), Read\n",
                                          "planted_nogrant": ""})
    PLANTED_OTHER = plant_root("planted_other", {"planted_fanout": "allowed-tools: Bash\n"})


    # Each of these briefs once denied. The decision no longer reads a brief, so each is admitted.
    cases = [
        ("agent told to execute /session_audit", ALLOW, agent(
            "You are reviewing PR #7. Read `.claude/commands/session_audit.md` for the complete review procedure, then execute it step by step.")),
        ("agent told to use /delegate", ALLOW, agent(
            "Use /delegate to run the remaining review lenses.")),
        ("agent told to fan out through review_fanout.js", ALLOW, agent(
            "Phase 2c requires you to dispatch 4-7 lenses through `.claude/workflows/review_fanout.js`.")),
        ("agent told to call Workflow", ALLOW, agent(
            "Run the lenses: invoke Workflow({ scriptPath: '.claude/workflows/dispatch.js', args: {...} }) and consolidate.")),
        ("dispatch.js brief telling the delegate to execute a command", ALLOW, workflow([brief(
            "bad.md", "Read .claude/commands/plan_check.md and execute it step by step for this plan.")])),
        ("imperative after 'you must'", ALLOW, agent(
            "For each lens you must dispatch it through .claude/workflows/dispatch.js and merge the results.")),
        ("a list item ordering a dispatch", ALLOW, agent(
            "Steps:\n- Dispatch these lenses through workflows/dispatch.js, then merge the results.")),
        ("a planted command granting Workflow, ordered in prose", ALLOW,
         agent("Next, run /planted_fanout."), {"CLAUDE_PROJECT_DIR": PLANTED}),
        ("the same brief unquoted from a blockquote", ALLOW, agent(
            "Preloaded doctrine: for a wide check, run /delegate.\n")),
        # Briefs that only mention a name were never an order; they stay admitted.
        ("agent doing one bounded review", ALLOW, agent(
            "You are " + key_a + " for PR #7. Read the changed files in the worktree and return a JSON findings array.")),
        ("agent brief that only NAMES the engine", ALLOW, agent(
            "Context: these findings were produced by review_fanout.js earlier. Verify each FIX anchor against the file and report.")),
        ("dispatch.js brief doing bounded work", ALLOW, workflow([brief(
            "good.md", "Diff OLD vs NEW per changed method. Flag every dropped branch as a BLOCKER. Return JSON.")])),
        ("a label line listing engine files", ALLOW, agent(
            "Seams:\n- Dispatch verification: tools/dispatch_result.py, workflows/dispatch.js\n- Ledger: tools/review_ledger.py")),
        ("an evidence line quoting an owner's word about a fan-out command", ALLOW, agent(
            '- [2026-11-09 prompt U12] "keep it compact" (general: run /delegate on the slice)')),
        ("quoted task-list block carrying an imperative", ALLOW, workflow([brief(
            "item.md", "Decide done/open for each item.\n\n- [ ] **Sweep the lenses** — `chore` · scope `2`\n"
            "  - Context: run /explore rather than hand-rolling the sweep.\n  - Where: .claude/commands/explore.md\n\nReturn JSON.")])),
    ]

    # A real generated lens brief is admitted.
    ctx = os.path.join(tmp, "ctx.md")
    with open(ctx, "w", encoding="utf-8") as fh:
        fh.write("# CONTEXT\nnothing\n")
    must = os.path.join(tmp, "must_read.txt")
    with open(must, "w", encoding="utf-8") as fh:
        fh.write(ctx + "\n")
    def plan_of(name, *keys):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"roster": [{"key": key} for key in keys]}, fh)
        return path

    lens_registries = real_keys and os.path.isfile(PLAN_CHECK_REGISTRY)
    if not lens_registries:
        print("ok   lens-brief cases need the coding-layer registries and two review lenses, and this project lacks one")
    else:
        try:
            checked_run(
                [sys.executable, BRIEFS, "--plan", plan_of("plan_t1.json", key_a, key_b),
                 "--out", tmp, "--prefix", "t1", "--pr-num", "1", "--branch", "x",
                 "--context-path", ctx, "--model", SERVING_PIN, "--tier", "fanout",
                 "--model-for", key_a + "=opus", "--tier-for", key_a + "=executor",
                 "--effort", "medium", "--must-read", must],
                allowed=(0,), capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
                timeout=60,
            )
        except RuntimeError as exc:
            print("FAIL lens_briefs.py did not run:", exc)
            return 1
        jobs = json.load(open(os.path.join(tmp, "jobs_t1.json"), encoding="utf-8"))
        cases.append(("real lens briefs from lens_briefs.py", ALLOW, workflow(jobs)))

    # The declared form: `runs` names the command, its grants decide. One planted checkout holds a command
    # granting Workflow and one granting Bash; the call's own checkout (`cwd`) is the one read.
    def declared(runs, cwd=PLANTED, kind="reviewer"):
        payload = workflow([{"label": "k1", "model": "sonnet", "effort": "low", "kind": kind, "runs": runs}])
        payload["cwd"] = cwd
        return wpg.declared_operations_refusal(payload)

    declared_cases = [
        ("a declared command granting Workflow is refused a reviewer", True, "planted_fanout" in (declared(["/planted_fanout"]) or "")),
        ("...an author too: no delegate kind holds Workflow", True, "Workflow" in (declared(["/planted_fanout --x"], kind="author") or "")),
        ("a declared command granting only Bash is admitted", None, declared(["/planted_plain"])),
        ("a declared command with no allowed-tools line is admitted", None, declared(["/planted_nogrant"])),
        ("a declared shell command naming the fan-out command is only a shell command", None,
         declared(["git log -S planted_fanout -- .claude/commands"])),
        ("the call's checkout, not another, defines the command", None,
         declared(["/planted_fanout"], cwd=PLANTED_OTHER)),
        ("a job ordering the fan-out in prose and declaring nothing is admitted", None,
         wpg.declared_operations_refusal(workflow([dict(brief("prose.md", "Next, run /planted_fanout."), kind="reviewer")]))),
    ]

    helper_cases = [
        ("the proof helper rejects an abnormal exit", "raise SystemExit(7)"),
        ("the proof helper rejects a traceback even with exit zero",
         "print('Traceback (most recent call last):')"),
    ]
    failures = []
    for name, source in helper_cases:
        try:
            checked_run([sys.executable, "-c", source], capture_output=True, text=True, timeout=60)
            ok = False
        except RuntimeError:
            ok = True
        print(("ok  " if ok else "FAIL") + " " + name)
        if not ok:
            failures.append(name)

    for name, want, payload, *extra_env in cases:
        try:
            got, reason = run(payload, *extra_env)
        except RuntimeError as exc:
            got, reason = "crash", str(exc)
        mark = "ok  " if got == want else "FAIL"
        print(f"{mark} {name}: want {want}, got {got}" + (f" — {reason[:90]}" if got == DENY else ""))
        if got != want:
            failures.append(name)
    for name, want, got in declared_cases:
        mark = "ok  " if got == want else "FAIL"
        print(f"{mark} {name}: want {want!r}, got {str(got)[:90]!r}")
        if got != want:
            failures.append(name)
    total = len(cases) + len(helper_cases) + len(declared_cases)
    print(f"\n{total - len(failures)}/{total} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
