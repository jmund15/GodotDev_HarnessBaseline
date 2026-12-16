"""Re-runnable proof for hooks/harness_shell_write_guard.py: a shell command that writes a governed
harness file is denied before it runs; a command that only names one, or writes elsewhere, is allowed.

Cases feed real PreToolUse payloads on stdin and assert on the emitted channel. An exit outside {0}
or a traceback is CRASH, never allow.

    python3 .claude/tests/test_harness_shell_write_guard.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
HOOK = os.path.join(HERE, "..", "hooks", "harness_shell_write_guard.py")
DISPATCH = os.path.join(HERE, "..", "hooks", "pre_bash_dispatch.py")
# An absolute path the host reads as one: a `C:/` path is relative on POSIX, so there it would name a folder of the
# real checkout the hook runs in.
REPO = "C:/repo" if os.name == "nt" else "/repo"
ELSEWHERE = "C:/elsewhere" if os.name == "nt" else "/elsewhere"

ALLOW, DENY, CRASH = "allow", "deny", "crash"


def run(command, tool="Bash", cwd=REPO, hook=HOOK, spawned=False):
    """The guard's verdict on one command, from its `main()` in this process (`_hook_call.call`); `spawned` runs it as the
    client does, as its own interpreter, for the cases whose subject is the process."""
    payload = {"session_id": "hswg0001", "tool_name": tool, "cwd": cwd,
               "tool_input": {"command": command}, "hook_event_name": "PreToolUse"}
    # The guard reads `$env:TEMP` from its environment, as the shell would; Windows always sets it, a bare POSIX host
    # may not.
    env = dict(os.environ, CLAUDE_PROJECT_DIR=REPO)
    env.setdefault("TEMP", tempfile.gettempdir())
    if spawned:
        r = subprocess.run([sys.executable, hook], input=json.dumps(payload),
                           capture_output=True, text=True, timeout=60, env=env)
    else:
        code, out, err, _ = _hook_call.call(hook, payload, env=env)
        r = subprocess.CompletedProcess([hook], code, out, err)
    if r.returncode not in (0, 2) or "Traceback" in r.stderr:
        return CRASH, r.stderr
    out = (r.stdout or "").strip()
    if r.returncode == 2:
        return DENY, r.stderr
    if not out or out == "{}":
        return ALLOW, ""
    hook_out = json.loads(out).get("hookSpecificOutput") or {}
    if hook_out.get("permissionDecision") == "deny":
        return DENY, hook_out.get("permissionDecisionReason", "")
    return ALLOW, ""


HEREDOC_WRITE = (
    "python3 - <<'EOF'\n"
    "from pathlib import Path\n"
    "p = Path('.claude/hooks/sidecar_dispatch_context.py')\n"
    "s = p.read_text()\n"
    "p.write_text(s.replace('a', 'b'))\n"
    "EOF"
)
HEREDOC_READ = (
    "python3 - <<'EOF'\n"
    "print(open('.claude/hooks/sidecar_dispatch_context.py').read())\n"
    "EOF"
)
HEREDOC_READ_HARNESS_WRITE_SCRATCH = (
    "python3 - <<'EOF'\n"
    "src = open('.claude/hooks/x.py').read()\n"
    "open('.claude/scratch/out.txt', 'w').write(src)\n"
    "EOF"
)

REBOUND = (
    "python3 - <<'EOF'\n"
    "p = '.claude/hooks/x.py'\n"
    "src = open(p).read()\n"
    "p = '.claude/scratch/out.py'\n"
    "open(p, 'w').write(src)\n"
    "EOF"
)
RELATIVE_BINDING = (
    "python3 - <<'EOF'\n"
    "p = 'reference/model_ladder_evidence.md'\n"
    "s = open(p).read()\n"
    "open(p, 'w').write(s)\n"
    "EOF"
)

HELPER_WRITE = (
    "python3 - <<'EOF'\n"
    "def rep(p, a, b):\n"
    "    s = open(p, encoding='utf-8').read()\n"
    "    open(p, 'w', encoding='utf-8').write(s.replace(a, b))\n"
    "rep('.claude/skills/video_frames/SKILL.md', 'x', 'y')\n"
    "EOF"
)
HELPER_ALIAS_WRITE = (
    "python3 - <<'EOF'\n"
    "from pathlib import Path\n"
    "def sub(p, pairs):\n"
    "    f = Path(p); s = f.read_text(encoding='utf-8')\n"
    "    f.write_text(s, encoding='utf-8')\n"
    "sub('skills/change_control/SKILL.md', [('a', 'b')])\n"
    "EOF"
)
HELPER_ALIAS_SCRATCH = HELPER_ALIAS_WRITE.replace("skills/change_control/SKILL.md", "scratch/notes.md")
CODE_TEXT = (
    "python3 - <<'EOF'\n"
    "p = 'tests/test_model_registry.py'\n"
    "s = open(p).read()\n"
    "new = '''\n"
    "        path = os.path.join(td, \"ladder.md\")\n"
    "        with open(path, \"w\") as handle:\n"
    "'''\n"
    "open(p, 'w').write(s + new)\n"
    "EOF"
)

RULE = ".claude/rules/x.md"
PY = "from pathlib import Path\nPath('%s').write_text('y')" % RULE
WRITE_SCRIPT = "cat > .claude/scratch/s.py <<'EOF'\n%s\nEOF\n" % PY
WRITE_SHELL = "cat > .claude/scratch/s.sh <<'EOF'\necho y > %s\nEOF\n" % RULE

# A variable the command itself settles does not move a path out of the checkout, and one it cannot settle does not
# excuse a `.claude/` doctrine tail.
VARIABLE_CASES = [
    ("$CLAUDE_PROJECT_DIR", 'echo x > "$CLAUDE_PROJECT_DIR/%s"' % RULE, "Bash", DENY),
    ("$PWD", 'echo x > "$PWD/%s"' % RULE, "Bash", DENY),
    ("${PWD}", 'echo x > "${PWD}/%s"' % RULE, "Bash", DENY),
    ("literal assignment", 'ROOT=%s; echo x > "$ROOT/%s"' % (REPO, RULE), "Bash", DENY),
    ("git top level", 'echo x > "$(git rev-parse --show-toplevel)/%s"' % RULE, "Bash", DENY),
    ("git top level held in a name", 'R=$(git rev-parse --show-toplevel); tee "$R/%s" <<<y' % RULE, "Bash", DENY),
    ("git -C top level", 'cp .claude/scratch/n.md "$(git -C . rev-parse --show-toplevel)/%s"' % RULE, "Bash", DENY),
    ("variable leaf below a literal doctrine dir", "f=x; echo x > .claude/rules/$f.md", "Bash", DENY),
    ("unknown leaf below a literal doctrine dir", "echo x > .claude/rules/$1.md", "Bash", DENY),
    ("unsettled root with a doctrine tail", 'echo x > "$SOMEWHERE/%s"' % RULE, "Bash", DENY),
    ("loop variable root", 'for r in a b; do echo x > "$r/%s"; done' % RULE, "Bash", DENY),
    ("python heredoc path the shell expands", "python3 - <<EOF\nopen('$PWD/%s','w')\nEOF" % RULE, "Bash", DENY),
    ("PowerShell $PWD", 'Set-Content "$PWD/%s" y' % RULE, "PowerShell", DENY),
    ("PowerShell $env:CLAUDE_PROJECT_DIR", '"y" > "$env:CLAUDE_PROJECT_DIR/%s"' % RULE, "PowerShell", DENY),
    ("PowerShell literal assignment", '$r = "%s"; "y" > "$r/%s"' % (REPO, RULE), "PowerShell", DENY),
    ("PowerShell unsettled root", '"y" > "$dest/%s"' % RULE, "PowerShell", DENY),
    ("PowerShell temp variable is allowed", '"y" > "$env:TEMP/hswg/%s"' % RULE, "PowerShell", ALLOW),
    ("mktemp fixture, quoted, is allowed", 'D="$(mktemp -d)"; printf x > "$D/%s"' % RULE, "Bash", ALLOW),
    ("cd into a mktemp dir is allowed", 'D=$(mktemp -d); cd "$D" && printf x > %s' % RULE, "Bash", ALLOW),
    ("mktemp template under temp is allowed",
     'D=`mktemp -d /tmp/hswg.XXXX`; printf x > $D/%s' % RULE, "Bash", ALLOW),
    ("TMPDIR with a default is allowed", 'printf x > "${TMPDIR:-/tmp}/r/%s"' % RULE, "Bash", ALLOW),
    ("$TEMP is allowed", 'printf x > "$TEMP/r/%s"' % RULE, "Bash", ALLOW),
    ("the user's own ~/.claude is allowed", 'printf x > "$HOME/.claude/CLAUDE.md"', "Bash", ALLOW),
    ("top level of another directory is allowed",
     'cd %s && echo x > "$(git rev-parse --show-toplevel)/%s"' % (ELSEWHERE, RULE), "Bash", ALLOW),
    ("single mention of a variable write", "echo 'x > $PWD/%s' > .claude/scratch/n.txt" % RULE, "Bash", ALLOW),
]

# Every way a call runs a script it writes, or feeds code to an interpreter.
SCRIPT_CASES = [
    ("heredoc piped to python", "cat <<'EOF' | python3\n%s\nEOF" % PY, "Bash", DENY),
    ("heredoc piped through tee", "tee .claude/scratch/s.py <<'EOF' | python3 -B\n%s\nEOF" % PY, "Bash", DENY),
    ("heredoc in a group piped to python", "{ cat <<'EOF'; } | python3\n%s\nEOF" % PY, "Bash", DENY),
    ("echo piped to python", 'echo "open(\'%s\',\'w\')" | python3' % RULE, "Bash", DENY),
    ("interpreter flag before the script", WRITE_SCRIPT + "python3 -u .claude/scratch/s.py", "Bash", DENY),
    ("flag with a value before the script", WRITE_SCRIPT + "python3 -X utf8 .claude/scratch/s.py", "Bash", DENY),
    ("script on stdin", WRITE_SCRIPT + "python3 < .claude/scratch/s.py", "Bash", DENY),
    ("script cat into python", WRITE_SCRIPT + "cat .claude/scratch/s.py | python3 -", "Bash", DENY),
    ("here-string", 'python3 <<< "open(\'%s\',\'w\')"' % RULE, "Bash", DENY),
    ("shell script with flags", WRITE_SHELL + "bash -eu .claude/scratch/s.sh", "Bash", DENY),
    ("shell script sourced", WRITE_SHELL + "source .claude/scratch/s.sh", "Bash", DENY),
    ("shell script run by path", WRITE_SHELL + "chmod +x .claude/scratch/s.sh; .claude/scratch/s.sh", "Bash", DENY),
    ("heredoc piped to bash", "cat <<'EOF' | bash\necho y > %s\nEOF" % RULE, "Bash", DENY),
    ("bash reads its heredoc", "bash <<'EOF'\necho y > %s\nEOF" % RULE, "Bash", DENY),
    ("bash -lc inline", "bash -lc 'echo y > %s'" % RULE, "Bash", DENY),
    ("a shell script writing scratch is allowed",
     "bash <<'EOF'\nD=$(mktemp -d); echo y > \"$D/%s\"\nEOF" % RULE, "Bash", ALLOW),
    ("data piped to a script is allowed", "cat <<'EOF' | python3 .claude/scratch/other.py\n%s\nEOF" % PY, "Bash", ALLOW),
    ("data piped to a module is allowed", "cat <<'EOF' | python3 -m json.tool\n%s\nEOF" % PY, "Bash", ALLOW),
    ("a written script passed as an argument is allowed",
     WRITE_SCRIPT + "python3 -u .claude/scratch/other.py .claude/scratch/s.py", "Bash", ALLOW),
    ("a written script only read is allowed", WRITE_SCRIPT + "cat .claude/scratch/s.py | wc -l", "Bash", ALLOW),
    ("a module's heredoc is data", "python3 -m json.tool <<'EOF'\n%s\nEOF" % PY, "Bash", ALLOW),
    ("a script appended to keeps its first part",
     WRITE_SCRIPT + "echo '# done' >> .claude/scratch/s.py\npython3 .claude/scratch/s.py", "Bash", DENY),
    ("a subshell piped to python", "( cat <<'EOF' ) | python3\n%s\nEOF" % PY, "Bash", DENY),
    ("a mktemp fixture stays temp after a source",
     'source ./env.sh; printf x > "$(mktemp -d)/%s"' % RULE, "Bash", ALLOW),
]

# Temp and scratch fixtures recorded calls build where the walk cannot read the shell: after a `source` or a `cd` that
# may fail, and inside a script whose root is its own argument.
FIXTURE_CASES = [
    ("mktemp name in a sourcing bash -c is allowed",
     "bash -c '. ./lib.sh\nt=\"$(mktemp -d)\"; printf x > \"$t/.claude/CLAUDE.md\"'", "Bash", ALLOW),
    ("mktemp name after a source is allowed",
     'source ./env.sh; t="$(mktemp -d)"; printf x > "$t/%s"' % RULE, "Bash", ALLOW),
    ("scratch name held from $(pwd) after a cd is allowed",
     "cd %s/.claude/worktrees/w; T=$(pwd)/.claude/scratch/t; : > $T/home/.claude/CLAUDE.md" % REPO, "Bash", ALLOW),
    ("a written script rooted at its own argument is allowed",
     "cat > .claude/scratch/s.sh <<'EOF'\nT=$1/plant\nprintf x > \"$T/%s\"\nEOF\nbash .claude/scratch/s.sh d" % RULE,
     "Bash", ALLOW),
    ("a literal root stays judged after a source", 'source ./env.sh; R=%s; echo x > "$R/%s"' % (REPO, RULE),
     "Bash", DENY),
    ("an unset named root in bash -c is judged", "bash -c 'echo y > \"$UNSET_ROOT/%s\"'" % RULE, "Bash", DENY),
    ("an unset named root in a written script is judged",
     "cat > .claude/scratch/s.sh <<'EOF'\necho y > \"$UNSET_ROOT/%s\"\nEOF\nbash .claude/scratch/s.sh" % RULE,
     "Bash", DENY),
    ("a positional root in bash -c is allowed", "bash -c 'echo y > \"$1/%s\"' _ /elsewhere" % RULE, "Bash", ALLOW),
    ("a settled root inside a script is judged","bash <<'EOF'\necho y > \"$CLAUDE_PROJECT_DIR/%s\"\nEOF" % RULE,
     "Bash", DENY),
]

PY_HEREDOC = "python3 - <<'EOF'\n%s\nEOF" % PY

# The command word behind a reserved word or a wrapper, a script under a new name, and the two reads that must stay
# strict: a copy's source and a name a later `read` sets.
POSITION_CASES = [
    ("interpreter under timeout", "timeout 60 " + PY_HEREDOC, "Bash", DENY),
    ("versioned interpreter", "python3.12 - <<'EOF'\n%s\nEOF" % PY, "Bash", DENY),
    ("interpreter after then", "if true; then %s\nfi" % PY_HEREDOC, "Bash", DENY),
    ("copy after do", "for i in 1; do cp .claude/scratch/n.md %s; done" % RULE, "Bash", DENY),
    ("copied script run", WRITE_SCRIPT + "cp .claude/scratch/s.py .claude/scratch/t.py; python3 .claude/scratch/t.py",
     "Bash", DENY),
    ("moved script run", WRITE_SCRIPT + "mv .claude/scratch/s.py .claude/scratch/t.py && python3 .claude/scratch/t.py",
     "Bash", DENY),
    ("unread copy source authors text", 'cp "$SOMEWHERE/%s" %s' % (RULE, RULE), "Bash", DENY),
    ("outer name inside bash -c", 'ROOT=%s; bash -c "echo y > $ROOT/%s"' % (REPO, RULE), "Bash", DENY),
    ("outer name inside a shell heredoc", "ROOT=%s; bash <<EOF\necho y > $ROOT/%s\nEOF" % (REPO, RULE), "Bash", DENY),
    ("read replaces an earlier temp value", 'R=/tmp/z; read -r R < f; echo y > "$R/%s"' % RULE, "Bash", DENY),
    ("outer temp name inside bash -c is allowed", 'D=$(mktemp -d); bash -c "echo y > $D/%s"' % RULE, "Bash", ALLOW),
    ("copied script not run is allowed", WRITE_SCRIPT + "cp .claude/scratch/s.py .claude/scratch/t.py", "Bash", ALLOW),
    ("command -v probe is allowed", "command -v python3 >/dev/null && echo ok", "Bash", ALLOW),
    ("written module run with -m", "cat > m.py <<'EOF'\n%s\nEOF\npython3 -m m" % PY, "Bash", DENY),
    ("written package module run with -m",
     "cat > p/m.py <<'EOF'\n%s\nEOF\npython3 -B -mp.m" % PY, "Bash", DENY),
    ("bash -n heredoc runs nothing", "bash -n <<'EOF'\necho y > %s\nEOF" % RULE, "Bash", ALLOW),
    ("bash -n of a written script runs nothing", WRITE_SHELL + "bash -n .claude/scratch/s.sh", "Bash", ALLOW),
    ("a script's own -n argument still runs it", WRITE_SHELL + "bash .claude/scratch/s.sh -n", "Bash", DENY),
]

CASES = VARIABLE_CASES + SCRIPT_CASES + FIXTURE_CASES + POSITION_CASES + [
    # The incident's shape and every other write form on a governed path.
    ("python heredoc write_text to a hook .py is allowed (harness code)", HEREDOC_WRITE, "Bash", ALLOW),
    ("python heredoc write_text to a skill .md is denied",
     "python3 - <<'EOF'\nfrom pathlib import Path\nPath('.claude/skills/x/SKILL.md').write_text('y')\nEOF",
     "Bash", DENY),
    ("cat heredoc redirect to a skill", "cat > .claude/skills/testing/SKILL.md <<'EOF'\nbody\nEOF", "Bash", DENY),
    ("append redirect to a command", "echo x >> .claude/commands/codify.md", "Bash", DENY),
    ("sed -i on a rail", "sed -i 's/a/b/' .claude/guards/author.md", "Bash", DENY),
    ("tee to a rule", "printf x | tee .claude/rules/harness_tooling.md", "Bash", DENY),
    ("redirect to a hooks README is allowed (maintainer doc, not agent-facing text)",
     "echo x > .claude/hooks/README.md", "Bash", ALLOW),
    ("redirect to a work findings log is allowed", "echo x >> .claude/work/findings.md", "Bash", ALLOW),
    ("PowerShell redirect to a work log is allowed", "'y' > .claude/work/findings.md", "PowerShell", ALLOW),
    ("cp from scratch into hooks .py", "cp .claude/scratch/new.py .claude/hooks/new_guard.py", "Bash", ALLOW),
    ("cp into hooks dir", "cp .claude/scratch/new_guard.py .claude/hooks/", "Bash", ALLOW),
    ("cp -t into hooks", "cp -t .claude/hooks .claude/scratch/new_guard.py", "Bash", ALLOW),
    ("cp --target-directory into hooks", "cp --target-directory=.claude/hooks .claude/scratch/new_guard.py", "Bash", ALLOW),
    ("cp -t out to scratch", "cp -t .claude/scratch .claude/hooks/x.py", "Bash", ALLOW),
    # F3: the floor's write report and this guard read one operand grammar.
    ("cp -at bundle into rules", "cp -at .claude/rules .claude/scratch/x.md", "Bash", DENY),
    ("ln -sf onto a rule", "ln -sf .claude/scratch/x.md .claude/rules/x.md", "Bash", DENY),
    ("truncate a rule", "truncate -s 0 .claude/rules/x.md", "Bash", DENY),
    ("install -m into scratch", "install -m 644 .claude/rules/x.md .claude/scratch/x.md", "Bash", ALLOW),
    ("sed -i script naming a hook path, file outside", "sed -i 's#a#.claude/hooks/x.py#' /tmp/f.txt", "Bash", ALLOW),
    ("python -c open w on hook .py", "python3 -c \"open('.claude/hooks/x.py','w').write('y')\"", "Bash", ALLOW),
    ("absolute settings redirect (OF6 O1)", "echo '{}' > %s/.claude/settings.json" % REPO, "Bash", ALLOW),
    ("worktree hook .py redirect", "echo x > .claude/worktrees/wt1/.claude/hooks/y.py", "Bash", ALLOW),
    ("relative write from inside .claude", "echo x > guards/common.md", "Bash", DENY, REPO + "/.claude"),
    ("PowerShell Set-Content", "Set-Content -Path .claude/skills/x/SKILL.md -Value 'y'", "PowerShell", DENY),
    ("PowerShell redirect", "'y' > .claude/commands/x.md", "PowerShell", DENY),
    ("pwsh -Command from Bash", "pwsh -NoProfile -Command \"Set-Content .claude/guards/common.md 'y'\"", "Bash", DENY),
    # Mentions, reads and writes elsewhere.
    ("grep a hook", "grep -n foo .claude/hooks/x.py", "Bash", ALLOW),
    ("cat a hook into scratch", "cat .claude/hooks/x.py > .claude/scratch/copy.py", "Bash", ALLOW),
    ("sed -n a rail", "sed -n 5p .claude/guards/author.md", "Bash", ALLOW),
    ("tool run naming a command", "python3 .claude/tools/autolearn_outcomes.py history --target .claude/commands/codify.md", "Bash", ALLOW),
    ("python heredoc read", HEREDOC_READ, "Bash", ALLOW),
    ("python heredoc reads harness, writes scratch", HEREDOC_READ_HARNESS_WRITE_SCRATCH, "Bash", ALLOW),
    ("scratch message", "echo x > .claude/scratch/msg.md", "Bash", ALLOW),
    ("test file heredoc", "cat > .claude/tests/test_x.py <<'EOF'\nx\nEOF", "Bash", ALLOW),
    ("commit naming a hook", "git commit -F .claude/scratch/msg -- .claude/hooks/x.py", "Bash", ALLOW),
    ("git checkout of a hook", "git checkout -- .claude/hooks/x.py", "Bash", ALLOW),
    ("cp a hook out to scratch", "cp .claude/hooks/x.py .claude/scratch/", "Bash", ALLOW),
    ("mv between hooks", "mv .claude/hooks/a.py .claude/hooks/b.py", "Bash", ALLOW),
    ("quoted mention of a write", "echo \"echo x > .claude/hooks/y.py\"", "Bash", ALLOW),
    ("stderr redirect", "cat .claude/hooks/x.py 2>&1 | head", "Bash", ALLOW),
    ("PowerShell read", "Get-Content .claude/guards/common.md", "PowerShell", ALLOW),
    ("memory write", "echo x > .claude/auto-memory/gotcha_x.md", "Bash", ALLOW),
    ("Monitor tool", "tail -f x > .claude/hooks/y.py", "Monitor", ALLOW),
    # Replay of real commands: the forms that first read as writes and are not.
    ("cd into scratch, relative write", "cd .claude/scratch/t1 && echo x > guards.md", "Bash", ALLOW),
    ("cd into .claude, relative write", "cd .claude && echo x >> guards/common.md", "Bash", DENY),
    ("unresolved variable path", "D=.claude/scratch/x && cat > $D/brief.md <<'EOF'\nx\nEOF", "Bash", ALLOW),
    ("git show restore to HEAD", "git show HEAD:.claude/hooks/x.py > .claude/hooks/x.py", "Bash", ALLOW),
    # A redirect of git output authors text unless it copies a committed harness file's blob (a copy between governed files).
    ("git show of another governed blob", "git show HEAD:.claude/rules/y.md > .claude/rules/x.md", "Bash", ALLOW),
    ("git -C show of a governed blob", "git -C . show HEAD:.claude/rules/x.md >> .claude/rules/x.md", "Bash", ALLOW),
    ("git show of an ungoverned blob", "git show HEAD:.claude/scratch/q.txt > .claude/rules/x.md", "Bash", DENY),
    ("git show of a game file", "git show HEAD:Spells/Fire.cs > .claude/rules/x.md", "Bash", DENY),
    ("git diff into a rule", "git diff HEAD > .claude/rules/x.md", "Bash", DENY),
    ("git log into CLAUDE.md", "git log -1 > .claude/CLAUDE.md", "Bash", DENY),
    ("git show of a commit, not a blob", "git show HEAD > .claude/rules/x.md", "Bash", DENY),
    ("git diff into scratch", "git diff HEAD > .claude/scratch/x.patch", "Bash", ALLOW),
    ("rebound name writes only its last binding", REBOUND, "Bash", ALLOW),
    ("relative binding written from inside .claude", RELATIVE_BINDING, "Bash", DENY, REPO + "/.claude"),
    ("helper function writes its path parameter", HELPER_WRITE, "Bash", DENY),
    ("helper writes a local bound to Path(param)", HELPER_ALIAS_WRITE, "Bash", DENY, REPO + "/.claude"),
    ("same helper writing scratch", HELPER_ALIAS_SCRATCH, "Bash", ALLOW, REPO + "/.claude"),
    ("joined path inside written code text", CODE_TEXT, "Bash", ALLOW, REPO + "/.claude"),
    # O2 (report F2): a `.claude/<doctrine>` path outside this checkout and its registered worktrees is not this
    # checkout's harness text; a resolved path is checked, and probe text is data.
    ("absolute temp path outside the checkout is allowed",
     "echo x > %s/hswg_probe/.claude/rules/x.md" % tempfile.gettempdir().replace("\\", "/"), "Bash", ALLOW),
    ("fake home held from a variable is allowed",
     "T=$(pwd)/.claude/scratch/trace; mkdir -p $T/home/.claude; : > $T/home/.claude/CLAUDE.md", "Bash", ALLOW),
    ("mktemp fixture repo is allowed",
     "D=$(mktemp -d) && mkdir -p $D/.claude/rules && printf x > $D/.claude/rules/harness_tooling.md",
     "Bash", ALLOW),
    ("relative scratch fixture is not doctrine",
     "cd .claude/scratch/hook_cap_probe && mkdir -p rulescwd/.claude/rules && "
     "cat > rulescwd/.claude/rules/probe.md <<'E'\nx\nE", "Bash", ALLOW),
    ("probe script text naming a governed path is not a write",
     "cat > .claude/scratch/units.py <<'EOF'\n"
     "print(\"\\\"open('.claude/rules/x.md','w')\\\"\")\n"
     "EOF\npython3 .claude/scratch/units.py", "Bash", ALLOW),
    ("absolute path inside the checkout is denied", "echo x > %s/.claude/rules/x.md" % REPO, "Bash", DENY),
    ("script written by heredoc and run in the same call is denied",
     "cat > .claude/scratch/edit.py <<'EOF'\n"
     "from pathlib import Path\n"
     "Path('.claude/skills/x/SKILL.md').write_text('y')\n"
     "EOF\n"
     "python3 .claude/scratch/edit.py", "Bash", DENY),
    # The coverage limit: a script already on disk that takes the harness root as an argument computes its target at run
    # time, so the command text decides nothing; `harness_shell_write_check` observes the change after the call.
    ("script on disk taking the harness root as an argument is the coverage limit",
     "cd %s/.claude && git status --short | head; python3 scratch/drive/fanout/edit_docs.py ." % REPO, "Bash", ALLOW),
]


def main():
    failures = []
    for case in CASES:
        label, command, tool, want = case[:4]
        cwd = case[4] if len(case) > 4 else REPO
        got, reason = run(command, tool, cwd)
        if got != want:
            failures.append("%s: want %s got %s %s" % (label, want, got, reason[:300]))
        elif got == DENY and ("Edit" not in reason or "CLAUDE.core.md" not in reason):
            failures.append("%s: deny names no next step or rule home: %s" % (label, reason[:300]))

    # Wired: the Bash dispatcher reaches the guard.
    got, reason = run("python3 - <<'EOF'\nfrom pathlib import Path\nPath('.claude/skills/x/SKILL.md').write_text('y')\nEOF",
                      hook=DISPATCH)
    if got != DENY:
        failures.append("dispatcher: want deny got %s %s" % (got, reason[:300]))

    # Spawned: the registered command runs as its own interpreter, imports, and denies with the same channel.
    got, reason = run('echo x > "$PWD/%s"' % RULE, spawned=True)
    if got != DENY:
        failures.append("spawned guard: want deny got %s %s" % (got, reason[:300]))

    total = len(CASES) + 2
    for line in failures:
        print("FAIL " + line)
    print("%d/%d passed" % (total - len(failures), total))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
