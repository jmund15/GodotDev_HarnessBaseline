#!/usr/bin/env python3
"""Re-runnable proof for hooks/pre_edit_dispatch.py — the PreToolUse Write|Edit chain.

Separate settings.json commands became one dispatcher. Consolidation is only safe if
every sub-hook keeps the channel it had: pattern_enforcer blocks with exit 2 + stderr, and
running_script_edit_guard advises through additionalContext. Each case below feeds a real
PreToolUse payload by subprocess and asserts on the emitted channel.

Five contract cases run the dispatcher in-process against a synthetic chain, because the
real chain cannot express them: a hard block positioned AFTER a non-blocking sub-hook, and
a sub-hook that raises. Both are dispatcher invariants, not sub-hook behavior.

The planted pattern_enforcer violation is assembled at runtime — spelled literally, this
file would deny its own Write.

State is redirected with HARNESS_HOOK_STATE_DIR/HOME/USERPROFILE — this never touches
~/.claude/.routing_state/.

    python3 .claude/tests/test_pre_edit_dispatch.py
"""
import builtins
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

import _settings_probe

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(CLAUDE, ".."))
HOOKS = os.path.join(CLAUDE, "hooks")
TOOLS = os.path.join(CLAUDE, "tools")
sys.path.insert(0, TOOLS)
sys.path.insert(0, HOOKS)
from sidecar_launch import git_bash  # noqa: E402
import _optional_hooks  # noqa: E402

# pattern_enforcer ships with a higher layer; a consumer without it runs only the dispatcher's own cases.
ENFORCER = _optional_hooks.present("pattern_enforcer")
DISPATCH = os.path.join(HOOKS, "pre_edit_dispatch.py")
SETTINGS = _settings_probe.settings_path(CLAUDE)

SUBHOOKS = ("pattern_enforcer", "harness_edit_skill_reminder", "model_name_guard", "provenance_label_guard",
            "running_script_edit_guard", "repeat_fix_notice")

# Assembled, never spelled: pattern_enforcer denies any Write whose content carries it.
EXPORT_NULL_VIOLATION = "[Export] public Node Thing = " + "null" + "!;"

# The guard stays silent when its process scan outruns SCAN_TIMEOUT, and a loaded machine stretches the scan.
# The case that decides on the advisory runs the dispatcher with a bound that load cannot reach.
UNTIMED_SCAN = [
    "-c", "import runpy, sys; sys.path.insert(0, sys.argv[1]); import running_script_edit_guard as guard; "
    "guard.SCAN_TIMEOUT = 100; runpy.run_path(sys.argv[2], run_name='__main__')", HOOKS, DISPATCH]


def run(payload, env, entry=(DISPATCH,)):
    r = subprocess.run([sys.executable, *entry], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=120, env=env,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "")


def run_raw(text, env):
    r = subprocess.run([sys.executable, DISPATCH], input=text, capture_output=True,
                       text=True, timeout=120, env=env, encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "")


def hook_output(stdout):
    """(permissionDecision, additionalContext) from a dispatcher stdout payload."""
    if not stdout or stdout == "{}":
        return None, ""
    specific = (json.loads(stdout).get("hookSpecificOutput") or {})
    assert specific.get("hookEventName") == "PreToolUse", specific
    return specific.get("permissionDecision"), specific.get("additionalContext") or ""


def edit(path, new_string, session="pre00001", **extra):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Edit", "session_id": session,
               "tool_input": {"file_path": path, "old_string": "x", "new_string": new_string}}
    payload.update(extra)
    return payload


def write_state(state_dir, session, obj):
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, session[:8] + ".json"), "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def load_dispatch_module(blocked_import=None):
    spec = importlib.util.spec_from_file_location("pre_edit_dispatch_probe", DISPATCH)
    module = importlib.util.module_from_spec(spec)
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == blocked_import:
            raise ImportError("planted import fault")
        return original_import(name, *args, **kwargs)

    try:
        builtins.__import__ = guarded_import
        spec.loader.exec_module(module)
    except ImportError:
        return None
    finally:
        builtins.__import__ = original_import
    return module


def registration_cases():
    """settings.json registers the dispatcher for Write|Edit and no sub-hook separately."""
    with open(SETTINGS, encoding="utf-8") as fh:
        settings = json.load(fh)
    commands = []
    for group in settings["hooks"]["PreToolUse"]:
        if group.get("matcher") != "Write|Edit":
            continue
        commands.extend(h.get("command", "") for h in group.get("hooks", []))
    yield ("settings.json registers pre_edit_dispatch.py for Write|Edit",
           any("pre_edit_dispatch.py" in c for c in commands))
    yield ("no consolidated sub-hook keeps its own Write|Edit registration",
           not any(name + ".py" in c for c in commands for name in SUBHOOKS))
    yield ("the Write|Edit PreToolUse surface is exactly one command", len(commands) == 1)


def live_script_instance(tmp):
    """Launch a real `bash <.claude/scripts/...sh>` so the guard has something to find."""
    script_dir = os.path.join(tmp, "repo", ".claude", "scripts", "long-absolute-process-path-" * 3)
    os.makedirs(script_dir, exist_ok=True)
    script = os.path.join(script_dir, "harness_b2_probe.sh")
    with open(script, "w", newline="\n", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env bash\nread -r release\n")
    proc = subprocess.Popen([git_bash(), script.replace("\\", "/")], stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return script, proc


def test_s13_non_floor_fault_advises_and_preserves_later_output():
    module = load_dispatch_module()

    def boom(_payload):
        raise RuntimeError("planted non-floor fault")

    rc, out, err = module.dispatch(edit("C:/repo/Game.cs", "x"), chain=(
        ("pattern_enforcer", boom),
        ("later", lambda _p: {"context": "later output"}),
    ))
    decision, ctx = hook_output(out)
    assert rc == 0 and decision is None
    assert "pattern_enforcer" in ctx and "RuntimeError" in ctx and "later output" in ctx
    assert "planted non-floor fault" in err


def test_s13_floor_fault_blocks_in_both_dispatchers():
    module = load_dispatch_module()

    def boom(_payload):
        raise RuntimeError("planted floor fault")

    boom.FAIL_CLOSED = True
    rc, out, err = module.dispatch(edit("C:/repo/Game.cs", "x"), chain=(("floor", boom),))
    assert rc == 2 and not out and "floor" in err
    import pre_bash_dispatch as bash_dispatch
    import types
    from unittest.mock import patch
    floor = types.SimpleNamespace(__name__="planted_floor", FAIL_CLOSED=True)

    def bash_boom():
        raise RuntimeError("planted floor fault")

    floor.main = bash_boom
    with patch.object(bash_dispatch.run_call_router, "route", return_value=({}, [])):
        rc, out, err = bash_dispatch.dispatch(json.dumps({"tool_name": "Bash", "tool_input": {
            "command": "git status --short"}}), hooks=((floor, []),))
    assert rc == 2 and not out and "planted_floor" in err


def test_actual_pattern_edit_fault_stays_advisory(monkeypatch):
    module = load_dispatch_module()
    pattern_enforcer = _optional_hooks.load("pattern_enforcer")
    if pattern_enforcer is None:
        return
    def boom(_payload):
        raise RuntimeError('planted actual edit fault')
    monkeypatch.setattr(pattern_enforcer, 'process', boom)
    rc, out, err = module.dispatch(edit('C:/repo/Game.cs', 'x'), chain=(
        ('pattern_enforcer', 'enforcement'),
        ('later', lambda _p: {'context': 'later edit check ran'}),
    ))
    decision, context = hook_output(out)
    assert rc == 0 and decision is None
    assert 'planted actual edit fault' in context and 'later edit check ran' in context


def main():
    tmp = tempfile.mkdtemp(prefix="pre_edit_dispatch_")
    home = os.path.join(tmp, "home")
    state_dir = os.path.join(home, ".claude", ".routing_state")
    os.makedirs(state_dir, exist_ok=True)
    env = dict(os.environ, HOME=home, USERPROFILE=home, HARNESS_HOOK_STATE_DIR=state_dir,
               CLAUDE_PROJECT_DIR=ROOT, PYTHONIOENCODING="utf-8")
    cases = list(registration_cases())
    for proof in (test_s13_non_floor_fault_advises_and_preserves_later_output,
                  test_s13_floor_fault_blocks_in_both_dispatchers):
        try:
            proof()
            cases.append((proof.__name__, True))
        except Exception as exc:
            cases.append((proof.__name__ + ": " + repr(exc), False))

    game_cs = os.path.join(ROOT, "Scripts", "Spells", "SpellInstance.cs")

    # --- clean edit -------------------------------------------------------
    rc, out, err = run(edit(game_cs, "var x = 1;"), env)
    cases.append(("a clean edit emits nothing and exits 0",
                  rc == 0 and out in ("", "{}") and err == ""))

    # --- pattern_enforcer: hard block, first in the chain ------------------
    if ENFORCER:
        rc, out, err = run(edit(game_cs, 'GD.' + 'Print("x");'), env)
        cases.append(("pattern_enforcer still blocks with exit 2 + stderr",
                      rc == 2 and "BLOCKED" in err))
        cases.append(("a blocked call emits no advisory on stdout", out in ("", "{}")))

    # --- harness_edit_skill_reminder: deny, then advisory ------------------
    harness_md = os.path.join(CLAUDE, "commands", "explore.md")
    rc, out, err = run(edit(harness_md, "text", session="predeny1"), env)
    decision, ctx = hook_output(out)
    cases.append(("harness_edit_skill_reminder denies a harness edit while the skill is not in context",
                  rc == 0 and decision == "deny" and "instruction_quality" in out))

    subprocess.run([sys.executable, os.path.join(HOOKS, "skill_load_marker.py")],
                   input=json.dumps({"tool_name": "Skill", "session_id": "preload1",
                                     "tool_input": {"skill": "instruction_quality"}}),
                   capture_output=True, text=True, timeout=60, env=env)
    rc, out, err = run(edit(harness_md, "text", session="preload1"), env)
    decision, ctx = hook_output(out)
    cases.append(("with the skill loaded the reminder advises instead of denying",
                  rc == 0 and decision is None and "instruction_quality" in ctx))

    # --- model_name_guard: a registry name added to a mechanism file denies; no registry stays silent ----
    registry = os.path.join(tmp, "registry.json")
    with open(registry, "w", encoding="utf-8") as fh:
        json.dump({"models": [{"id": "alpha", "alias": "alpha"}]}, fh)
    skill_md = os.path.join(CLAUDE, "skills", "x", "SKILL.md")
    rc, out, err = run(edit(skill_md, "Dispatch it on `alpha`.", session="preload1"),
                       dict(env, HARNESS_MODEL_REGISTRY=registry))
    decision, ctx = hook_output(out)
    cases.append(("model_name_guard denies a registry name added to a skill through the dispatcher",
                  rc == 0 and decision == "deny" and "alpha" in out))
    rc, out, err = run(edit(skill_md, "Dispatch it on `alpha`.", session="preload1"),
                       dict(env, HARNESS_MODEL_REGISTRY=os.path.join(tmp, "absent.json")))
    cases.append(("with no model registry the same edit draws no model-name output",
                  rc == 0 and "model-name" not in out + err))
    rc, out, err = run(edit(skill_md, "Dispatch it on the fanout tier.", session="preload1"),
                       dict(env, HARNESS_MODEL_REGISTRY=registry))
    cases.append(("an edit adding no registry name passes model_name_guard", rc == 0 and "model-name" not in out + err))

    # --- provenance_label_guard: an owner-decision label in loaded guidance blocks, exit 2 + stderr ---------
    label = "Standing authorization (owner decision): a pinned Workflow needs no opt-in."
    rc, out, err = run(edit(skill_md, label, session="preload1"), env)
    cases.append(("provenance_label_guard blocks an added (owner decision) label in a skill through the dispatcher",
                  rc == 2 and "instruction_quality" in err))
    rc, out, err = run(edit(skill_md, "A pinned Workflow needs no opt-in.", session="preload1"), env)
    cases.append(("a skill edit without a provenance label passes provenance_label_guard",
                  rc == 0 and "provenance" not in out + err))
    rc, out, err = run(edit(os.path.join(CLAUDE, "plans", "p.md"), label, session="preload1"), env)
    cases.append(("a plan may carry the label", rc == 0 and "provenance" not in out + err))

    # --- running_script_edit_guard: additionalContext advisory -------------
    script, proc = live_script_instance(tmp)
    try:
        rc, out, err = run(edit(script, "echo hi", session="prerun01"), dict(env, COLUMNS="80"), UNTIMED_SCAN)
        decision, ctx = hook_output(out)
        cases.append(("running_script_edit_guard still advises through additionalContext",
                      rc == 0 and decision is None and os.path.basename(script) in ctx))
    finally:
        proc.stdin.close()
        proc.wait(timeout=30)

    # --- malformed payload ------------------------------------------------
    rc, out, err = run_raw("not json at all", env)
    cases.append(("a malformed payload exits 0 with no output", rc == 0 and out in ("", "{}")))

    # --- dispatcher contract, synthetic chain ------------------------------
    cases.append(("E4: an enforcement import fault cannot prevent the dispatcher from loading",
                  load_dispatch_module("pattern_enforcer") is not None))
    module = load_dispatch_module()
    noisy = ("noisy", lambda payload: {"context": "advisory-from-noisy"})
    blocker = ("blocker", lambda payload: {"block": "BLOCKED: planted"})
    denier = ("denier", lambda payload: {"deny": "planted deny"})
    boom_calls = []

    def boom(payload):
        boom_calls.append(1)
        raise RuntimeError("planted sub-hook fault")

    payload = edit(game_cs, "var x = 1;")

    rc, out, err = module.dispatch(payload, chain=(blocker, noisy))
    cases.append(("a block BEFORE a non-blocking sub-hook aborts the call",
                  rc == 2 and "BLOCKED: planted" in err and "advisory-from-noisy" not in out))

    rc, out, err = module.dispatch(payload, chain=(noisy, blocker))
    cases.append(("a block AFTER a non-blocking sub-hook still aborts the call",
                  rc == 2 and "BLOCKED: planted" in err and "advisory-from-noisy" not in out))

    rc, out, err = module.dispatch(payload, chain=(noisy, denier))
    decision, ctx = hook_output(out)
    cases.append(("a permissionDecision deny AFTER a non-blocking sub-hook still aborts",
                  rc == 0 and decision == "deny" and "advisory-from-noisy" not in (ctx or "")))

    import _hook_state
    latch_state, latch_before = tempfile.mkdtemp(prefix="editlatch_"), os.environ.get("HARNESS_HOOK_STATE_DIR")
    os.environ["HARNESS_HOOK_STATE_DIR"] = latch_state

    def spender(key):
        def process(p):
            return {"context": "once-line"} if _hook_state.fire_once_since_compaction("latch-edit", key) else None
        return ("spender_" + key, process)

    try:
        for label, late in (("a block", blocker), ("a deny", denier)):
            module.dispatch(payload, chain=(spender("k_" + label), late))
            rc, out, err = module.dispatch(payload, chain=(spender("k_" + label),))
            cases.append(("L1: a line dropped by a later %s is told again on the retry" % label,
                          "once-line" in out))
        rc, out, err = module.dispatch(payload, chain=(spender("k_a block"),))
        cases.append(("L1: a delivered line is not told twice", "once-line" not in out))
        module.dispatch(payload, chain=(spender("k_self"), ("self_denier", lambda p: (
            _hook_state.fire_once_since_compaction("latch-edit", "k_own") and None) or {"deny": "own deny"})))
        cases.append(("L1: a deny-once key the denying hook spent stays spent",
                      _hook_state.fire_once_since_compaction("latch-edit", "k_own") is False))
    finally:
        if latch_before is None:
            os.environ.pop("HARNESS_HOOK_STATE_DIR", None)
        else:
            os.environ["HARNESS_HOOK_STATE_DIR"] = latch_before

    rc, out, err = module.dispatch(payload, chain=(("pattern_enforcer", boom), noisy))
    decision, ctx = hook_output(out)
    cases.append(("S13: a non-floor runtime fault allows and names its hook in context",
                  rc == 0 and decision is None and "pattern_enforcer" in ctx
                  and "advisory-from-noisy" in ctx))

    rc, out, err = module.dispatch(payload, chain=(noisy, ("running_script_edit_guard", boom)))
    decision, ctx = hook_output(out)
    cases.append(("E4: an advisory runtime fault preserves prior output and names its hook",
                  rc == 0 and "advisory-from-noisy" in (ctx or "")
                  and "running_script_edit_guard" in err))

    rc, out, err = module.dispatch(
        payload,
        chain=(("pattern_enforcer", lambda payload: "invalid result"),),
    )
    decision, ctx = hook_output(out)
    cases.append(("S13: a malformed non-floor result allows and names its hook in context",
                  rc == 0 and decision is None and "pattern_enforcer" in ctx))

    original_import_module = module.importlib.import_module

    def fail_pattern_import(name):
        if name == "pattern_enforcer":
            raise ImportError("planted import fault")
        return original_import_module(name)

    module.importlib.import_module = fail_pattern_import
    try:
        rc, out, err = module.dispatch(payload, chain=(("pattern_enforcer", "enforcement"),))
    finally:
        module.importlib.import_module = original_import_module
    decision, ctx = hook_output(out)
    cases.append(("S13: a non-floor import fault allows and names its hook in context",
                  rc == 0 and decision is None and "pattern_enforcer" in ctx))

    # A faulted guard that denied every edit would also deny the edit that repairs it.
    repair = edit(os.path.join(HOOKS, "pattern_enforcer.py"), "repaired = True")
    rc, out, err = module.dispatch(repair, chain=(("pattern_enforcer", boom),))
    decision, ctx = hook_output(out)
    cases.append(("E4: an enforcement runtime fault still allows the edit that repairs a hook",
                  rc == 0 and decision != "deny" and "pattern_enforcer" in err))
    module.importlib.import_module = fail_pattern_import
    try:
        rc, out, err = module.dispatch(repair, chain=(("pattern_enforcer", "enforcement"),))
    finally:
        module.importlib.import_module = original_import_module
    decision, ctx = hook_output(out)
    cases.append(("E4: an enforcement import fault still allows repairing a hook file",
                  rc == 0 and decision != "deny" and "pattern_enforcer" in err))
    helper_repair = edit(os.path.join(HOOKS, "_hook_state.py"), "repaired = True")
    rc, out, err = module.dispatch(helper_repair, chain=(("pattern_enforcer", boom),))
    decision, ctx = hook_output(out)
    cases.append(("E4: an enforcement fault still allows repairing a shared hook helper",
                  rc == 0 and decision != "deny"))

    def fail_advisory_import(name):
        if name == "running_script_edit_guard":
            raise ImportError("planted import fault")
        return original_import_module(name)

    module.importlib.import_module = fail_advisory_import
    try:
        rc, out, err = module.dispatch(
            payload,
            chain=(("running_script_edit_guard", "advisory"), noisy),
        )
    finally:
        module.importlib.import_module = original_import_module
    decision, ctx = hook_output(out)
    cases.append(("E4: an advisory import fault preserves later output and names its hook",
                  rc == 0 and "advisory-from-noisy" in (ctx or "")
                  and "running_script_edit_guard" in err))

    cases.append(("the repeat-fix notice is a chain member with advisory fault posture",
                  dict(module.CHAIN).get("repeat_fix_notice") == "advisory"))
    cases.append(("S7: the harness skill reminder has advisory fault posture",
                  dict(module.CHAIN)["harness_edit_skill_reminder"] == "advisory"))
    rc, out, err = module.dispatch(payload, chain=(("harness_edit_skill_reminder", boom), noisy))
    decision, ctx = hook_output(out)
    cases.append(("S7: a reminder fault does not deny the edit",
                  decision is None and "advisory-from-noisy" in ctx))
    rewritten = dict(payload["tool_input"], new_string="fixed")
    seen = []
    rc, out, err = module.dispatch(payload, chain=(
        ("fixer", lambda p: {"updatedInput": rewritten, "context": "fixed note"}),
        ("observer", lambda p: seen.append(p["tool_input"]["new_string"])),
    ))
    cases.append(("S11: the rewrite reaches later hooks and stdout",
                  rc == 0 and json.loads(out)["hookSpecificOutput"]["updatedInput"] == rewritten
                  and seen == ["fixed"] and "fixed note" in out))
    rc, out, err = module.dispatch(dict(payload, permission_mode="auto"), chain=(
        ("fixer", lambda p: {"updatedInput": rewritten, "context": "fixed note"}),))
    decision, ctx = hook_output(out)
    reason = (json.loads(out).get("hookSpecificOutput") or {}).get("permissionDecisionReason", "") if out else ""
    cases.append(("in auto mode a rewrite comes back as a deny naming the rewritten input",
                  rc == 0 and decision == "deny" and '"new_string": "fixed"' in reason and "fixed note" in reason
                  and "updatedInput" not in out))
    rc, out, err = module.dispatch(dict(payload, permission_mode="auto"), chain=(
        ("same", lambda p: {"updatedInput": dict(p["tool_input"])}),))
    cases.append(("in auto mode an input no member changed stays silent", rc == 0 and "permissionDecision" not in out))

    def quiet(p):
        """keep a planted line whole."""
        return {"updatedInput": rewritten}
    rc, out, err = module.dispatch(dict(payload, permission_mode="auto"), chain=(("quiet", quiet),))
    reason = (json.loads(out).get("hookSpecificOutput") or {}).get("permissionDecisionReason", "") if out else ""
    cases.append(("in auto mode a rewrite with no note names its member and the member's purpose",
                  rc == 0 and "quiet: keep a planted line whole." in reason and "Why: none" not in reason))

    if ENFORCER:
        resource_input = {"file_path": os.path.join(tmp, 'new.tres'),
                          "content": '[gd_resource load_steps=9 type="Resource" format=3]\n\n[resource]\n'}
        rc, out, err = module.dispatch({'tool_name': 'Write', 'tool_input': resource_input})
        resource_updated = (json.loads(out).get('hookSpecificOutput') or {}).get('updatedInput') if out else None
        cases.append(('S12: resource normalization reaches PreToolUse stdout',
                      rc == 0 and resource_updated and 'load_steps' not in resource_updated['content']))

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    for label in failures:
        print("  FAIL " + label)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
