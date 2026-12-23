#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: PreToolUse dispatcher for the Bash/PowerShell/Monitor/TaskStop tool family, behind the floor entry.

`hooks/pre_bash.py` is the registered entry: it imports this module and calls `decide_text`, and any fault here
(a file that does not parse, an import that raises) denies the call there. Run as a script, this module keeps its
v1 stdin/exit-code contract.

One settings.json entry replacing twelve separate hook commands. Each sub-hook keeps its own
`main()` and CLI contract (stdin JSON payload, stdout JSON / stderr + exit 2); this module runs
them in-process with stdin/stdout/stderr/argv swapped per hook, so one interpreter spawn serves
every guard instead of twelve. Measured: twelve cold Python starts per Bash call on Windows cost
more than any guard's own work (`pre_read_dispatch.py` is the read-family sibling).

Order is guards, then approvers and advisories; the loop STOPS at the first hard
block (exit 2 or `permissionDecision: deny`), and either one denies with the blocker's text alone: no earlier
member's rewrite or context rides on it, and their once-keys go back. Native parallel hooks would report every block at once;
this reports the first. Merge otherwise follows the native aggregation: deny > ask > allow, every
`additionalContext` concatenated.

Sub-hook self-gating on `tool_name` makes the union matcher safe: a PowerShell call reaches the
Bash-only hooks and they exit 0 silently, exactly as they did on their own matcher.

Fail posture per sub-hook: an exception or a non-2 non-zero exit is reported on stderr and in
`additionalContext`, naming the lost check and repair; the next hook runs. Floor metadata is
available before member imports; import faults use independent stubs. A loaded floor member's fault blocks the
call, whatever it is: the guard crashed while judging it. Its `_FLOOR_MEMBERS` matcher scopes only a failed import.
Bootstrap import faults deny every Bash/PowerShell call and stay silent for other tools. dangerous_shell_guard is the
loss floor and a member in every profile, loaded outside `_optional_hooks`; its import fault denies through
`_floor_stub`. kill_guard is the stop check: a TaskStop call runs it alone, and its fault denies a TaskStop and any
shell call its stop words select.
A floor member whose git reads run past `BUDGET_S` from the dispatch's start denies (a hook the client kills on its
timeout would let the call run unjudged).

The chain runs inside `_git_commit.memoized()`: every sub-hook reads the same repo state, so a
read-only git query they repeat spawns git once per tool call.

Commits are judged once, by git's commit-msg hook (`commit_time`, on the index git is writing): the peer-loss checks
(`_commit_scope.commit_msg_check`) and every `COMMIT_JUDGES` member. No member judges a commit before the call.

Wired in: settings.json hooks.PreToolUse, matcher "Bash|PowerShell|Monitor|TaskStop", through hooks/pre_bash.py.
"""

import contextlib
import importlib
import json
import os
import re
import subprocess
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    _bootstrap = '_git_commit'
    import _git_commit  # noqa: E402

    _bootstrap = '_shell_lex'  # _git_commit tolerates its absence; no shell call can be judged without it
    if _git_commit.LEXER_ERROR:
        raise ImportError("_shell_lex: " + _git_commit.LEXER_ERROR)
    import _shell_lex  # noqa: E402

    _bootstrap = '_optional_hooks'
    import _optional_hooks  # noqa: E402

    _bootstrap = '_git_run'
    import _git_run  # noqa: E402

    _bootstrap = '_inprocess_hook'
    from _inprocess_hook import hook_output, run_hook  # noqa: E402
except Exception as exc:
    if __name__ != "__main__":
        raise  # imported by the floor entry (hooks/pre_bash.py), which denies on this fault
    if sys.argv[1:2] == ["--commit-msg"]:  # git's commit-msg hook: a fault refuses the commit
        sys.stderr.write('BLOCKED commit -- %s failed to import (%s: %s), so the commit-time checks cannot run. '
                         'Repair hooks/%s.py, then commit again.\n' % (_bootstrap, type(exc).__name__, exc,
                                                                        _bootstrap))
        sys.exit(1)
    try:
        _payload = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, ValueError):
        _payload = None
    if isinstance(_payload, dict) and _payload.get('tool_name') in ('Bash', 'PowerShell'):
        sys.stderr.write(
            'BLOCKED shell call -- %s failed to import (%s: %s). Repair hooks/%s.py; '
            'no shell call runs until it imports cleanly.\n' % (_bootstrap, type(exc).__name__, exc, _bootstrap))
        sys.exit(2)
    sys.exit(0)


try:
    import _hook_state
    from _hook_state import give_back
except Exception:  # noqa: BLE001 - without it a dropped line keeps its once-key spent; no guard depends on it
    _hook_state = None

    def give_back(start, stop):
        return None


def _spent_mark():
    return _hook_state.spent_mark() if _hook_state else 0


class _ImportStub:
    """Stands in for a sub-hook that failed to import, so the dispatcher keeps running every other guard."""

    def __init__(self, name, error):
        self.__name__ = name
        self.__file__ = name + ".py"
        self.error = error


def _advisory_stub(name, error, lost):
    """A failed adviser acts on nothing; the dispatcher reports its exit 1 through
    stderr and additionalContext. `lost` names what stops until it imports."""
    stub = _ImportStub(name, error)

    def main():
        sys.stderr.write("%s failed to import (%s); %s until hooks/%s.py imports cleanly.\n" % (name, error, lost, name))
        return 1
    stub.main = main
    return stub


def _floor_stub(name, error, matches, action):
    """A floor guard that failed to import denies each command `matches(command, cwd)` selects (the action the
    guard judges, never its noun) and names the import error. A matcher that raises denies."""
    stub = _ImportStub(name, error)
    stub.FAIL_CLOSED = True

    def main():
        try:
            payload = json.loads(sys.stdin.read())
        except (json.JSONDecodeError, ValueError):
            return 0
        if not isinstance(payload, dict):
            return 0
        if payload.get("tool_name") == "TaskStop":
            if name not in _STOP_MEMBERS:
                return 0
        elif payload.get("tool_name") not in ("Bash", "PowerShell"):
            return 0
        else:
            command = (payload.get("tool_input") or {}).get("command") or ""
            try:
                if not matches(command, payload.get("cwd") or "."):
                    return 0
            except Exception:  # noqa: BLE001 - an unparseable command denies
                pass
        sys.stderr.write("BLOCKED %s -- %s failed to import (%s). Repair hooks/%s.py; no %s runs until it "
                         "imports cleanly.\n" % (action, name, error, name, action))
        return 2
    stub.main = main
    return stub


# What a broken kill_guard would have judged on a shell call: a stop, a window close, or a scratch script it reads.
_STOP_WORDS = re.compile(r"kill|stop-process|spps|closemainwindow|wm_close|sc_close|0xf060"
                         r"|(?:post|send)message|\.claude[/\\]scratch[/\\]", re.I)
# Members that judge TaskStop calls; a TaskStop runs these alone.
_STOP_MEMBERS = frozenset({'kill_guard'})


def _resolved_text(command):
    """The words the shell passes in `command` and every body it holds (`_shell_lex.walk`), plus each heredoc body."""
    parts = []
    for _kind, _text, segments, _depth in _shell_lex.walk(command):
        for segment in segments:
            parts.extend(word.value for word in segment.words)
            parts.extend(heredoc.body for heredoc in segment.heredocs)
    return " ".join(parts)


def _stops(command, _cwd):
    return bool(_STOP_WORDS.search(_resolved_text(command)))


def _builds(command, _cwd):
    text = _resolved_text(command)
    return 'dotnet' in text or '-ignoreeditor' in text.lower()


def _import_error(exc):
    """The error and the file it was raised in, so a deny names the module to repair (a broken shared helper fails
    the import of every member that loads it)."""
    frames = traceback.extract_tb(exc.__traceback__)
    where = getattr(exc, "filename", None) if isinstance(exc, SyntaxError) else (frames[-1].filename if frames else None)
    return "%s: %s%s" % (type(exc).__name__, exc, " (in %s)" % os.path.basename(where) if where else "")


# Metadata must survive a member's failed import.
_FLOOR_MEMBERS = {
    'dangerous_shell_guard': (lambda _command, _cwd: True, 'destructive-command check'),
    'kill_guard': (_stops, 'stop/kill check'),
    'editor_live_build_guard': (_builds, 'build into a checkout'),
}
def _failed_import(name, exc):
    error = _import_error(exc)
    if name in _FLOOR_MEMBERS:
        matches, action = _FLOOR_MEMBERS[name]
        return _floor_stub(name, error, matches, action)
    return _advisory_stub(name, error, 'its checks do not run')


def _failed_judge(name, exc):
    """A commit judge that failed to import: `judge` raises the import error, so `commit_time` treats it as any fault."""
    stub = _ImportStub(name, _import_error(exc))

    def judge(_cwd, _git_env):
        raise ImportError(stub.error)
    stub.judge = judge
    return stub


def _load(name, on_error=_failed_import):
    try:
        return importlib.import_module(name)
    except Exception as exc:
        return on_error(name, exc)


# Import with the real stdout bound; some members reconfigure it on import.
compound_cd_approver = _load('compound_cd_approver')
editor_live_build_guard = _optional_hooks.load('editor_live_build_guard', on_error=_failed_import)
dangerous_shell_guard = _load('dangerous_shell_guard')
kill_guard = _load('kill_guard')
cloud_test_enforcer = _optional_hooks.load('cloud_test_enforcer', on_error=_failed_import)
approving_gates = _load('approving_gates')
unbounded_scan_guard = _load('unbounded_scan_guard')
foreground_wait_guard = _optional_hooks.load('foreground_wait_guard', on_error=_failed_import)
run_call_router = _optional_hooks.load('run_call_router', on_error=_failed_import)
bash_length_guard = _load('bash_length_guard')
correction_record_guard = _load('correction_record_guard')
reach_carry = _load('reach_carry')


# The checks of the index a commit publishes, run by git's commit-msg hook (`commit_time`) after the peer-loss checks.
# Each is a module with `judge(cwd, git_env)`: why the commit is refused, or None. A note for the agent goes to stderr.
baseline_classification_guard = _load('baseline_classification_guard', _failed_judge)
prototype_containment_guard, tres_nullstrip_guard, tres_script_strip_guard = _optional_hooks.load(
    'prototype_containment_guard', 'tres_nullstrip_guard', 'tres_script_strip_guard', on_error=_failed_judge)
SCENE_JUDGES = tuple(judge for judge in (tres_script_strip_guard, tres_nullstrip_guard) if judge is not None)
COMMIT_JUDGES = tuple(judge for judge in (baseline_classification_guard, *SCENE_JUDGES, prototype_containment_guard)
                      if judge is not None)

# (module, argv tail). Guards first, then approvers.
HOOKS = (
    (cloud_test_enforcer, ()),
    (foreground_wait_guard, ()),
    (dangerous_shell_guard, ()),
    (kill_guard, ()),
    (editor_live_build_guard, ()),
    (compound_cd_approver, ()),
    (unbounded_scan_guard, ()),
    (bash_length_guard, ()),
    (correction_record_guard, ()),
    (approving_gates, ()),
    # After the last deny: it logs a launch or worktree retire the chain admitted, silently.
    (reach_carry, ()),
)
HOOKS = tuple((module, argv_tail) for module, argv_tail in HOOKS if module is not None)

_DECISION_RANK = {"deny": 3, "ask": 2, "allow": 1}
_NOTHING_RAN = "Nothing in this command ran."
# The floor's git budget from the dispatch's start, below the registered 75 s hook timeout with room for one Python
# start. Only the floor members' git reads are bounded: a member outside the floor (a sidecar preflight's approver
# after it, say) keeps its own budget, as before the port.
BUDGET_S = 40.0
OUT_OF_TIME = ("BLOCKED call (CLAUDE.core.md §Shell Discipline) — the loss floor's git reads ran past its %d s budget, "
               "so the call was not judged (a loaded machine or a stalled git). Re-issue the same call; if it "
               "repeats, find what stalls git in that checkout.")
UNREADABLE = ("BLOCKED call (CLAUDE.core.md §Shell Discipline) — the loss floor could not read its input. "
              "Re-issue the same call; if it repeats, report it.")


def _denied(text):
    """A deny reason with the no-partial-run line once: a denied call runs no part of its chain."""
    return text if text.rstrip().endswith(_NOTHING_RAN) else text.rstrip() + "\n" + _NOTHING_RAN


def dispatch(raw_payload, hooks=HOOKS):
    """Run the chain and return (exit_code, stdout_text, stderr_text) for the dispatcher process. A floor member whose
    git reads ran out of `BUDGET_S` (counted from here) denies the call it left unjudged."""
    with _git_commit.memoized():
        return _dispatch(raw_payload, hooks, time.monotonic() + BUDGET_S)


def _bounded(module):
    """True for a member whose verdict the floor must not lose: a FAIL_CLOSED member or a floor member."""
    return getattr(module, 'FAIL_CLOSED', False) or module.__name__ in _FLOOR_MEMBERS


def _dispatch(raw_payload, hooks, ends):
    decision, reason, contexts, extra, user_stderr, lost = None, None, [], {}, [], []
    started = _spent_mark()  # before the router: its once-lines drop with every other hook's on a block
    payload = json.loads(raw_payload)
    original_input = payload.get('tool_input')
    stop = payload.get('tool_name') == 'TaskStop'
    if stop:
        hooks = tuple((module, argv) for module, argv in hooks if module.__name__ in _STOP_MEMBERS)
    try:
        updated, routing_context = (run_call_router.route(payload) if run_call_router is not None and not stop
                                    else ({}, []))
    except Exception as exc:
        # A routing fault costs only the rewrite; the guard chain below still decides.
        if isinstance(run_call_router, _ImportStub):
            exc = run_call_router.error
        updated, routing_context = {}, []
        user_stderr.append("run_call_router failed, call left unrouted: %s" % exc)
        contexts.append(("run_call_router", "[pre_bash_dispatch] run_call_router fault: %s; call left unrouted. "
                         "Repair .claude/hooks/run_call_router.py." % exc))
    silent = []  # (name, member) for each member that rewrote the call with no note
    if updated:
        payload['tool_input'] = updated
        raw_payload = json.dumps(payload)
        extra['updatedInput'] = updated
        if not routing_context:
            silent.append(("run_call_router", run_call_router))
    contexts.extend(("run_call_router", line) for line in routing_context)  # a route's line states whose code the call runs even when no rewrite was needed
    for module, argv_tail in hooks:
        before = _spent_mark()
        member_payload = raw_payload
        if module is reach_carry:
            try:  # the carry delivers reference units behind the notes held so far; without the size it delivers none
                from _hook_parts import with_held
                member_payload = json.dumps(with_held(payload, [text for _, text in contexts]))
            except Exception:
                pass
        with (_git_run.deadline(max(0.0, ends - time.monotonic())) if _bounded(module)
              else contextlib.nullcontext()) as clock:
            code, out, err = run_hook(module, argv_tail, member_payload)
        if clock is not None and clock.spent:
            give_back(started, before)
            return 2, "", _denied(OUT_OF_TIME % BUDGET_S)
        if code == 2:
            block = err.rstrip() if err.strip() else "%s blocked the call." % module.__name__
            give_back(started, before)
            return 2, "", _denied(block)
        floor = getattr(module, 'FAIL_CLOSED', False) or module.__name__ in _FLOOR_MEMBERS
        if code != 0 and floor:
            give_back(started, before)
            return 2, "", _denied("%s is a floor guard and failed (exit %s), so the call is blocked until it runs "
                                  "cleanly. Fix the guard; its error:\n%s"
                                  % (module.__name__, code, err.strip()[-1500:]))
        if code != 0:
            fault = "[pre_bash_dispatch] %s exited %s: %s" % (module.__name__, code, err.strip()[-1500:])
            user_stderr.append(fault)
            contexts.append((module.__name__, fault + "; its checks did not run. Repair .claude/hooks/%s.py."
                             % module.__name__))
            continue
        hso = hook_output(out)
        pd = hso.get("permissionDecision")
        if pd == "deny":
            # As an exit-2 block: the call runs nothing, so no earlier rewrite or context rides on the deny.
            give_back(started, before)
            block = hso.get("permissionDecisionReason")
            block = block if isinstance(block, str) and block.strip() else "%s denied the call." % module.__name__
            return 0, json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": _denied(block)}}), ""
        ctx = hso.get("additionalContext")
        if isinstance(ctx, str) and ctx.strip():
            contexts.append((module.__name__, ctx))
        from _hook_parts import FAULT_FIELD  # a member's lost delivery goes to the join, never to the client
        lost_line = hso.get(FAULT_FIELD)
        if isinstance(lost_line, str) and lost_line.strip():
            lost.append(lost_line)
        if pd in _DECISION_RANK and _DECISION_RANK[pd] > _DECISION_RANK.get(decision, 0):
            decision, reason = pd, hso.get("permissionDecisionReason")
        if isinstance(hso.get('updatedInput'), dict):
            merged = dict(payload.get('tool_input') or {}, **hso['updatedInput'])
            if merged != payload.get('tool_input') and not (isinstance(ctx, str) and ctx.strip()):
                silent.append((module.__name__, module))
            payload['tool_input'] = merged
            raw_payload = json.dumps(payload)
            extra['updatedInput'] = payload['tool_input']
        for key, value in hso.items():
            if key not in ("hookEventName", "permissionDecision", "permissionDecisionReason",
                           "additionalContext", "updatedInput", FAULT_FIELD) and key not in extra:
                extra[key] = value

    # Throttled orphaned-search reaper. After the chain so a block or deny (above) never spends a snapshot whose
    # advisory it could not deliver, and nothing runs between a deny decision and its output.
    if not stop:
        try:
            import runaway_scan_reaper
            lines = runaway_scan_reaper.check(raw_payload)
            if lines:
                contexts.append(("runaway_scan_reaper", "\n".join(lines)))
        except Exception:
            pass

    hso = {"hookEventName": "PreToolUse"}
    if decision:
        hso["permissionDecision"] = decision
        if reason:
            hso["permissionDecisionReason"] = reason
    from _hook_parts import auto_rewrite_reason, join_contexts  # one bounded join: a context that does not fit drops whole
    text, faults = join_contexts(contexts, faults=lost, payload=payload)
    user_stderr.extend(fault.rstrip("\n") for fault in faults)
    rewrite = None if decision else auto_rewrite_reason(payload, original_input, extra.get('updatedInput'), text,
                                                        silent)
    if rewrite:
        return 0, json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": _denied(rewrite)}}), "\n".join(user_stderr)
    if text:
        hso["additionalContext"] = text
    hso.update(extra)
    stdout_text = json.dumps({"hookSpecificOutput": hso}) if len(hso) > 1 else ""
    return 0, stdout_text, "\n".join(user_stderr)


def decide(payload):
    """The hook output for one PreToolUse payload (a dict), or None to allow: the floor entry's call. A block is a
    deny carrying the blocking hook's text."""
    return _decide(payload)[0]


def decide_text(raw):
    """(hook output or None, stderr text for the user) for the stdin text of a hook call; text that is not a JSON
    object denies."""
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    return _decide(payload)


def _decide(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input", {}), dict):
        return _deny_output(UNREADABLE), ""
    code, out, err = dispatch(json.dumps(payload), HOOKS)
    if code == 2:
        return _deny_output(err.strip() or "The loss floor blocked the call. " + _NOTHING_RAN), ""
    try:
        parsed = json.loads(out) if out.strip() else None
    except ValueError:
        parsed = None
    return (parsed if isinstance(parsed, dict) else None), err


def commit_time(message_path, environ=None, cwd=None):
    """The refusal for the commit git is about to write, or None: git's commit-msg hook calls it through
    `.claude/githooks/commit-msg`. The peer-loss checks run first (`_commit_scope.commit_msg_check`), then every
    `COMMIT_JUDGES` member on the index git is writing. The commit that closes a merge passes, and a cherry-pick or a
    revert meets only the lock check, because their content was judged where it was first committed. A fault in the
    lock check refuses the commit; a fault in any other is a note."""
    import _commit_scope
    environ = os.environ if environ is None else environ
    cwd = cwd or os.getcwd()
    with _git_commit.memoized(), contextlib.chdir(cwd):
        why = _commit_scope.commit_msg_check(message_path, environ, cwd)
        if why:
            return why
        git_env = _commit_scope.index_env(environ, cwd)
        if _commit_scope.in_progress(cwd, git_env, "MERGE_HEAD"):
            return None
        replay = _commit_scope.in_progress(cwd, git_env, "CHERRY_PICK_HEAD", "REVERT_HEAD")
        staged, failed = _git_commit.staged_paths(cwd, git_env)
        # A quoted (non-ASCII) name ends in `"`. An unreadable list runs every judge.
        scenes = failed or any(path.rstrip('"').endswith((".tres", ".tscn")) for path in staged)
        for module in COMMIT_JUDGES:
            floor = module is baseline_classification_guard
            if (replay and not floor) or (not scenes and module in SCENE_JUDGES):
                continue
            try:
                why = module.judge(cwd, git_env)
            except Exception:  # noqa: BLE001 - each judge has its own fault
                fault = traceback.format_exc().strip()[-1500:]
                if floor:
                    return ("BLOCKED commit: the commit-time check %s failed, so the commit is refused until it runs "
                            "cleanly. Repair .claude/hooks/%s.py; its error:\n%s"
                            % (module.__name__, module.__name__, fault))
                sys.stderr.write("[commit-msg] %s failed, so its commit-time check did not run: %s\n"
                                 % (module.__name__, fault.splitlines()[-1]))
                continue
            if why:
                return why.strip()
    return None


SESSION_KEY = "Claude-Session"


def stamp_session(message_path, environ=None, claude_dir=None):
    """Add the landing session's `Claude-Session` trailer to a commit message that carries none, because the main
    check gives a red to the session its commits name and a commit naming none reaches nobody. The session is the
    dispatcher's (`SIDECAR_PARENT_BRIDGE_ID`, which `sc_scrub_env` passes a delegate), else this session's own. Only a
    project with a main check is stamped, so no other project's commits gain a session URL. An empty message stays
    empty, so git still aborts it."""
    environ = os.environ if environ is None else environ
    bridge = environ.get("SIDECAR_PARENT_BRIDGE_ID") or environ.get("CLAUDE_CODE_BRIDGE_SESSION_ID")
    if not re.fullmatch(r"session_\w+", bridge or ""):
        return
    claude_dir = claude_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(claude_dir, "tools"))
    import adaptation
    if not adaptation.get(claude_dir, "main_check"):
        return
    with open(message_path, encoding="utf-8", errors="replace") as handle:
        if not any(line.strip() and not line.startswith("#") for line in handle):
            return
    subprocess.run(["git", "interpret-trailers", "--in-place", "--if-exists", "doNothing", "--trailer",
                    "%s: https://claude.ai/code/%s" % (SESSION_KEY, bridge), message_path], check=True)


def _commit_msg_main(argv):
    try:
        why = commit_time(argv[0] if argv else "")
    except Exception as exc:  # noqa: BLE001 - a floor check: a fault refuses the commit
        why = ("BLOCKED commit: the commit-time checks crashed (%s: %s). Repair .claude/hooks/pre_bash_dispatch.py "
               "commit_time until .claude/tests/floor/test_floor_commit_msg.py passes, then commit again."
               % (type(exc).__name__, exc))
    if why:
        sys.stderr.write(why.rstrip() + "\n")
        return 1
    # After the checks: the revert check reads the message's trailer as the session whose commits it may set back.
    try:
        stamp_session(argv[0] if argv else "")
    except Exception as exc:  # noqa: BLE001 - attribution, not a floor check: the commit goes on and says so
        sys.stderr.write("[commit-msg] no %s trailer was added (%s: %s)\n" % (SESSION_KEY, type(exc).__name__, exc))
    return 0


def _deny_output(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def main():
    if sys.argv[1:2] == ["--commit-msg"]:
        sys.exit(_commit_msg_main(sys.argv[2:]))
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        sys.exit(0)
    code, out, err = dispatch(raw)
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err + ("\n" if not err.endswith("\n") else ""))
    sys.exit(code)


if __name__ == "__main__":
    main()
