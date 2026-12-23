"""Re-runnable proof for hooks/unbounded_scan_guard.py: the recursive-grep deny (B5).

A recursive grep of the main checkout, its `.claude` or worktrees folder, home or above is denied; a worktree, a
submodule and a named folder inside pass,
the deny's `rg -uu` form finds a tracked-ignored file, and the guard advises nothing: scan guidance is the instruction at the decision point (CLAUDE.core.md §9),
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
                              capture_output=True, text=True, env=env)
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


def scan(command, env, session=SID, cwd=HERE):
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
        return subprocess.run(["rg"] + list(args), cwd=cwd, capture_output=True, text=True)
    exe = os.environ.get("CLAUDE_CODE_EXECPATH") or os.path.expanduser("~/.local/bin/claude.exe")
    if not os.path.exists(exe):
        raise SystemExit("CANNOT-RUN: no ripgrep available for the deny-form check")
    return subprocess.run(["rg"] + list(args), cwd=cwd, executable=exe, capture_output=True, text=True)


def reason(command, env, cwd, home=None):
    """The permissionDecisionReason the hook emits for a Bash call, or ''."""
    child_env = dict(env, HOME=home, USERPROFILE=home) if home else env
    r = _exec(HOOK, {"tool_name": "Bash", "session_id": "usgrg", "cwd": cwd, "tool_input": {"command": command}}, child_env)
    if r.returncode not in (0, 2) or "Traceback" in (r.stderr or ""):
        raise RuntimeError("hook crashed: " + (r.stderr or ""))
    out = json.loads(r.stdout).get("hookSpecificOutput") if r.stdout.strip() else {}
    return (out or {}).get("permissionDecisionReason", "")


def deny_cases(env):
    """A recursive grep over a checkout or more is denied; a named folder inside one, and a target the words do not
    settle, pass."""
    home = os.path.realpath(tempfile.mkdtemp(prefix="usghome_")).replace("\\", "/")
    above = home + "/work"
    root = above + "/repo"
    for folder in (home + "/.claude/projects/x", root + "/.git", root + "/.claude/logs", root + "/.claude/scratch/clone/.git",
                   root + "/.claude/worktrees/wt/.claude", root + "/sub", root + "/src/deep", root + "/config.d"):
        os.makedirs(folder)
    for linked in ("/.claude/worktrees/wt/.git", "/sub/.git"):  # a worktree and a submodule
        with open(root + linked, "w", encoding="utf-8") as handle:
            handle.write("gitdir: x\n")
    with open(root + "/src/a.py", "w", encoding="utf-8") as handle:
        handle.write("foo a.b\n")
    env = dict(env, CLAUDE_PROJECT_DIR=root)
    cases = []

    def decision(command, cwd=root, tool="Bash"):
        r = _exec(HOOK, {"tool_name": tool, "session_id": "usgrg", "cwd": cwd, "tool_input": {"command": command}},
                  dict(env, HOME=home, USERPROFILE=home))
        if r.returncode not in (0, 2) or "Traceback" in (r.stderr or ""):
            raise RuntimeError("hook crashed: " + (r.stderr or ""))
        out = (json.loads(r.stdout).get("hookSpecificOutput") if r.stdout.strip() else {}) or {}
        assert "updatedInput" not in out, out
        return out.get("permissionDecision", "")

    for label, command, cwd in (
        ("the call's own folder, a checkout", "grep -rn foo .", root),
        ("no operand in a checkout", "grep -rn foo", root),
        ("a checkout root named", "grep -rn foo " + root, home),
        ("home's `.claude`", "grep -rn foo ~/.claude", root),
        ("a `.claude` folder", "grep -rn foo .claude/", root),
        ("a `.claude` folder's glob", "grep -rn foo .claude/*", root),
        ("a folder of worktrees", "grep -rn foo .claude/worktrees", root),
        ("the home folder", "grep -rn foo ~", root),
        ("a drive or filesystem root", "grep -rn foo /", root),
        ("a folder above a checkout", "grep -rn foo ..", root),
        ("after a literal cd", "cd " + root + " && grep -rn foo .", home),
        ("-F", "grep -rnF 'a.b' .", root),
        ("-E", "grep -rnE 'a|b' .", root),
        ("-P", "grep -rnP 'fo+' .", root),
        ("-z", "grep -rnz foo .", root),
        ("an unknown flag", "grep -rn --color=always foo .", root),
        ("a BRE alternation", "grep -rn 'a\\|b' .", root),
        ("-d recurse", "grep -d recurse foo .", root),
        ("a subshell", "(grep -rn foo .)", root),
        ("a shell body", "bash -c 'grep -rn foo .'", root),
        ("find -exec", "find . -name '*.py' -exec grep -n foo {} +", root),
        ("find | xargs", "find . -type f | xargs grep -n foo", root),
    ):
        cases.append((label + " is denied", decision(command, cwd) == "deny"))
    for label, command in (
        ("gci -Recurse | Select-String over a checkout", "Get-ChildItem -Recurse | Select-String foo"),
        ("gci -Path a `.claude` folder", "gci -Path .claude -r -Filter *.py | sls foo"),
    ):
        cases.append((label + " is denied", decision(command, tool="PowerShell") == "deny"))

    for label, command in (
        ("a named folder", "grep -rn foo src"),
        ("a worktree's root", "grep -rn foo .claude/worktrees/wt"),
        ("a worktree's `.claude`", "grep -rn foo .claude/worktrees/wt/.claude"),
        ("a submodule", "grep -rn foo sub"),
        ("a named folder under home's `.claude`", "grep -rn foo ~/.claude/projects/x"),
        ("a log folder", "grep -rn foo .claude/logs"),
        ("a scratch folder holding a clone", "grep -rn foo .claude/scratch"),
        ("a file-shaped folder name", "grep -rn foo config.d"),
        ("a variable target", "grep -rn foo \"$DIR\""),
        ("a command substitution target", "grep -rn foo $(echo .)"),
        ("a missing path", "grep -rn foo nope"),
        ("a quoted mention", 'echo "grep -r foo ."'),
        ("git grep", "git grep -n foo"),
        ("a named-file grep", "grep -rn foo src/a.py"),
        ("a one-level glob grep", "grep -rn foo src/*.py | head"),
        ("a file with a redirect", "grep -rn \"s9_h\\|headless\" src/a.py 2>/dev/null | head -5"),
        ("find from a named folder", "find src -type f | xargs grep -n foo"),
        ("xargs fed by no find", "git ls-files | xargs grep -rn foo"),
        ("a grep that does not recurse", "grep -n foo src/a.py"),
    ):
        cases.append((label + " passes", decision(command) == ""))
    for label, command in (("gci -Recurse of a named folder", "Get-ChildItem src -Recurse | Select-String foo"),
                           ("gci -Recurse with no Select-String", "Get-ChildItem -Recurse -Filter *.py")):
        cases.append((label + " passes", decision(command, tool="PowerShell") == ""))

    text = reason("grep -rn foo .", env, root, home)
    cases.append(("the deny names the Grep tool, rg with -uu, git grep and CLAUDE.core.md §9",
                  "Grep tool" in text and "rg -n <pat> <dir> --max-count N" in text and "-uu" in text
                  and "git grep -n <pat> -- <path>" in text and "CLAUDE.core.md §9" in text))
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

    command = "grep -rln ti_needle . | head -20"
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
    spawned = _exec(HOOK, {"tool_name": "Bash", "session_id": SID + "-spawned",
                           "tool_input": {"command": "grep -rn foo /"}, "cwd": HERE},
                    env, spawned=True)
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
