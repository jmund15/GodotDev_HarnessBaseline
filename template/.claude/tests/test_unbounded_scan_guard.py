"""Re-runnable proof for hooks/unbounded_scan_guard.py: the recursive-grep deny (B5).

Every recursive grep is denied, the deny's `rg -uu` form finds a tracked-ignored file, and the
guard advises nothing: scan guidance is the instruction at the decision point (CLAUDE.core.md §9),
not a note added to a call the guard admits. Cases feed real PreToolUse payloads and assert on
`permissionDecision` or `additionalContext`.

State is redirected with HARNESS_HOOK_STATE_DIR — this never touches ~/.claude/.routing_state/.

    python3 .claude/tests/test_unbounded_scan_guard.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import _platform_skip

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
HOOKS = os.path.join(HERE, "..", "hooks")
HOOK = os.environ.get("USG_HOOK") or os.path.join(HOOKS, "unbounded_scan_guard.py")

SID = "usg00001"


def _exec(hook, payload, env, spawned=False):
    """The hook on one payload: its `main()` in this process (`_hook_call.call`), or as its own interpreter when `spawned`."""
    if spawned:
        return subprocess.run([sys.executable, hook], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=60, env=env)
    code, out, err, _ = _hook_call.call(hook, payload, env=env)
    return subprocess.CompletedProcess([hook], code, out, err)


def run(hook, payload, env, spawned=False):
    r = _exec(hook, payload, env, spawned)
    if r.returncode not in (0, 2) or 'Traceback' in (r.stderr or ''):
        raise RuntimeError('hook crashed: ' + (r.stderr or ''))
    out = (r.stdout or "").strip()
    if not out or out == "{}":
        return ""
    try:
        return (json.loads(out).get("hookSpecificOutput") or {}).get("additionalContext", "")
    except ValueError:
        return out


def scan(command, env, session=SID, cwd="C:/repo"):
    return run(HOOK, {"tool_name": "Bash", "session_id": session, "cwd": cwd,
                      "tool_input": {"command": command}}, env)


def verdict(command, env, cwd, home=None):
    """(updatedInput command, additionalContext, permissionDecision) the hook emits for a Bash call."""
    child_env = dict(env, HOME=home, USERPROFILE=home) if home else env
    r = _exec(HOOK, {"tool_name": "Bash", "session_id": "usgrg", "cwd": cwd, "tool_input": {"command": command}}, child_env)
    if r.returncode not in (0, 2) or "Traceback" in (r.stderr or ""):
        raise RuntimeError("hook crashed: " + (r.stderr or ""))
    out = json.loads(r.stdout).get("hookSpecificOutput") if r.stdout.strip() else {}
    out = out or {}
    return ((out.get("updatedInput") or {}).get("command", ""), out.get("additionalContext", ""),
            out.get("permissionDecision", ""))


def rg_available():
    """True when a real `rg` or Claude Code's embedded one (argv0 rg) can run here."""
    if shutil.which("rg"):
        return True
    exe = os.environ.get("CLAUDE_CODE_EXECPATH") or os.path.expanduser("~/.local/bin/claude.exe")
    return os.path.exists(exe)


def run_rg(*args, cwd=None):
    """ripgrep as the agents' search tools run it: a real `rg`, else Claude Code's embedded one (argv0 rg)."""
    if shutil.which("rg"):
        return subprocess.run(["rg"] + list(args), cwd=cwd, capture_output=True, text=True, timeout=120)
    exe = os.environ.get("CLAUDE_CODE_EXECPATH") or os.path.expanduser("~/.local/bin/claude.exe")
    if not os.path.exists(exe):
        raise SystemExit("CANNOT-RUN: no ripgrep available for the deny-form check")
    return subprocess.run(["rg"] + list(args), cwd=cwd, executable=exe, capture_output=True, text=True, timeout=120)


def reason(command, env, cwd, home=None):
    """The permissionDecisionReason the hook emits for a Bash call, or ''."""
    child_env = dict(env, HOME=home, USERPROFILE=home) if home else env
    r = _exec(HOOK, {"tool_name": "Bash", "session_id": "usgrg", "cwd": cwd, "tool_input": {"command": command}}, child_env)
    if r.returncode not in (0, 2) or "Traceback" in (r.stderr or ""):
        raise RuntimeError("hook crashed: " + (r.stderr or ""))
    out = json.loads(r.stdout).get("hookSpecificOutput") if r.stdout.strip() else {}
    return (out or {}).get("permissionDecisionReason", "")


def deny_cases(env):
    """A recursive grep outside any git tree is denied, and the deny names the bounded forms."""
    home = os.path.realpath(tempfile.mkdtemp(prefix="usghome_")).replace("\\", "/")
    target = home + "/.claude/projects/x"
    os.makedirs(target)
    with open(target + "/a.jsonl", "w", encoding="utf-8") as handle:
        handle.write("foo a.b\n")
    probe = subprocess.run(["git", "-C", home, "rev-parse", "--is-inside-work-tree"], capture_output=True)
    cases = [("the planted home is outside any git tree", probe.returncode != 0)]

    def denied(command, cwd=home):
        return verdict(command, env, cwd, home)

    for label, command in (("grep -rn", "grep -rn foo ~/.claude/projects/x"),
                           ("-F", "grep -rnF 'a.b' " + target),
                           ("-E", "grep -rnE 'a|b' " + target),
                           ("-P", "grep -rnP 'fo+' " + target),
                           ("-z", "grep -rnz foo " + target),
                           ("an unknown flag", "grep -rn --color=always foo " + target),
                           ("a BRE alternation", "grep -rn 'a\\|b' " + target),
                           ("a backreference", "grep -rnE '(a)\\1' " + target),
                           ("command substitution", "grep -rn foo $(echo " + target + ")"),
                           ("a missing path", "grep -rn foo " + home + "/nope"),
                           ("an unparsed subshell", "(grep -rn foo " + target + ")")):
        cmd, _, decision = denied(command)
        cases.append(("outside git, " + label + " is denied without an updatedInput",
                      cmd == "" and decision == "deny"))
    text = reason("grep -rn foo ~/.claude/projects/x", env, home, home)
    cases.append(("the deny names the Grep tool, rg with -uu, git grep and CLAUDE.core.md §9",
                  "Grep tool" in text and "rg -n <pat> <dir> --max-count N" in text and "-uu" in text
                  and "git grep -n <pat> -- <path>" in text and "CLAUDE.core.md §9" in text))

    repo = os.path.normpath(os.path.join(HERE, "..", ".."))
    cmd, _, decision = verdict("grep -rn foo .claude/hooks", env, repo)
    cases.append(("a checkout grep is denied too", cmd == "" and decision == "deny"))
    for label, command in (("a quoted mention", 'echo "grep -r foo ' + target + '"'),
                           ("git grep", "git grep -n foo"),
                           ("a named-file grep", "grep -rn foo a.py b.md"),
                           ("a one-level glob grep", "grep -rn PROVIDER .claude/tests/*.py | head"),
                           ("a file with a redirect", "grep -rn \"s9_h\\|headless\" notes/ledger.md 2>/dev/null | head -5")):
        cmd, _, decision = verdict(command, env, repo)
        cases.append((label + " is neither rewritten nor denied", cmd == "" and decision == ""))
    return cases


def tracked_ignored_deny_cases(env):
    """A recursive grep over a tracked-ignored tree is denied, and the deny's `rg -uu` form finds it."""
    tracked = os.path.realpath(tempfile.mkdtemp(prefix="usgtrign_")).replace("\\", "/")
    git = ["git", "-C", tracked, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
    subprocess.run(git + ["init", "-q"], capture_output=True)
    os.makedirs(tracked + "/d/ign")
    for rel, text in (("d/plain.txt", "ti_needle\n"), ("d/ign/forced.txt", "ti_needle\n"),
                      ("d/ign/loose.txt", "ti_needle\n"), ("d/new.txt", "ti_needle\n"), (".gitignore", "d/ign/\n")):
        with open(tracked + "/" + rel, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    subprocess.run(git + ["add", "d/plain.txt", ".gitignore"], capture_output=True)
    subprocess.run(git + ["add", "-f", "d/ign/forced.txt"], capture_output=True)
    subprocess.run(git + ["commit", "-qm", "i"], capture_output=True)
    cases = []

    command = "grep -rln ti_needle d | head -20"
    cmd, _, decision = verdict(command, env, tracked)
    cases.append(("a recursive grep over a tracked-ignored tree is denied, not rewritten",
                  cmd == "" and decision == "deny"))
    text = reason(command, env, tracked)
    cases.append(("the deny names the -uu form for ignored trees",
                  "-uu" in text and "--max-count N" in text))
    if rg_available():
        done = run_rg("-uu", "-n", "ti_needle", "d", "--max-count", "20", cwd=tracked)
        found = {line.replace("\\", "/").split(":")[0] for line in done.stdout.splitlines()}
        cases.append(("the deny's rg -uu form finds the tracked file under the ignored path",
                      "d/ign/forced.txt" in found))
    else:
        _platform_skip.skip("the deny's rg -uu form finds the tracked file under the ignored path",
                            "no ripgrep on PATH and no embedded rg")
    return cases


def main():
    tmp = tempfile.mkdtemp(prefix="usgstate_")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=tmp, PYTHONIOENCODING="utf-8")
    cases = []

    # Deny only: a recursive scan outside the deny draws no context, so the guidance is the
    # instruction read at the decision point (CLAUDE.core.md §9), never a note on an admitted call.
    for label, command in (("an unbounded rg", 'rg -n "SpawnImpact" Jmodot/'),
                           ("an unbounded find", 'find . -name "*.md"')):
        cases.append((label + " draws no advisory", scan(command, env) == ""))
    cases.append(("a non-scan command is silent", scan("git status", env) == ""))
    cases.append(("an adjacent tool is untouched",
                  run(HOOK, {"tool_name": "Read", "session_id": SID,
                             "tool_input": {"file_path": "x.md"}}, env) == ""))
    spawned = _exec(HOOK, {"tool_name": "Bash", "session_id": SID + "-spawned", "cwd": "C:/repo",
                           "tool_input": {"command": "grep -rn foo ."}}, env, spawned=True)
    spawned_out = json.loads(spawned.stdout).get("hookSpecificOutput") if spawned.stdout.strip() else {}
    cases.append(("spawned as its own interpreter, the hook imports and denies a recursive grep",
                  spawned.returncode == 0 and "Traceback" not in (spawned.stderr or "")
                  and (spawned_out or {}).get("permissionDecision") == "deny"))
    cases += deny_cases(env)
    cases += tracked_ignored_deny_cases(env)

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
