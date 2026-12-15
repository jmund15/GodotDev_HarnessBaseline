#!/usr/bin/env python3
r"""Proof for hooks/bash_backslash_fidelity.py, the pre_bash_dispatch sub-hook that keeps Git Bash from
rewriting a ref:path operand as a path list.

Real PreToolUse payloads, asserted on the emitted channel (`updatedInput`, or empty). Exit codes outside
{0, 2} and tracebacks are CRASH, never a pass.

Cases:
- a command carrying `\\` passes through unchanged: the client delivers it intact and refuses a doubled one;
- a git/gh ref:path operand with a slash before the colon gains `MSYS_NO_PATHCONV=1` once; other operands,
  quoted mentions and heredoc bodies are left alone; backslashes beside a rewrite are kept as sent;
- non-Bash and malformed payloads emit nothing;
- a dangerous_shell_guard deny still wins through the registered dispatcher, whose rewrite is registered last;
- the reaper's PostToolUse matcher equals the anchored string exactly.

    python3 .claude/tests/test_bash_backslash_fidelity.py
"""
import json
import os
import subprocess
import sys

import _hook_call
import _settings_probe

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
HOOKS = os.path.join(REPO, ".claude", "hooks")
HOOK = os.path.join(HOOKS, "bash_backslash_fidelity.py")
DISPATCH = os.path.join(HOOKS, "pre_bash_dispatch.py")
SETTINGS = _settings_probe.settings_path(os.path.join(REPO, ".claude"))
REAPER_MATCHER = "^(?:Agent|Workflow|TaskStop|TaskOutput|Skill|ToolSearch|LSP|NotebookEdit|mcp__.*)$"

PAIR = "\\" * 2
COLON = "git show origin/main:README.md"

BACKSLASH_COMMANDS = [
    "printf '%s|' 'a" + PAIR + "b' | od -c",
    "cat <<'EOF' | od -c\na" + PAIR + "b\nEOF",
    "printf '%s' \"dq\\\"x\" 'a" + PAIR + "b'",
    "sed -n 's/" + PAIR + "n/X/p' f.txt",
]


class _P:
    def __init__(self, code, out, err):
        self.returncode, self.stdout, self.stderr = code, out, err


def run(script, payload, env, args=()):
    code, out, err, hso = _hook_call.call(script, payload, env=env, cwd=REPO, argv=args)
    crashed = code not in (0, 2) or "Traceback" in err or "can't open file" in err
    if not hso and out.strip():
        try:
            hso = json.loads(out).get("hookSpecificOutput") or {}
        except ValueError:
            hso = {"UNPARSEABLE": out}
    return _P(code, out, err), hso, crashed


def payload(command, tool="Bash", cwd=REPO, transcript=""):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": "bbf-proof",
            "transcript_path": transcript, "cwd": cwd,
            "tool_input": {"command": command, "description": "proof call", "timeout": 1234}}


def planted_env(tmp_path):
    return dict(os.environ, PYTHONIOENCODING="utf-8", CLAUDE_PROJECT_DIR=REPO,
                HARNESS_HOOK_STATE_DIR=str(tmp_path / "state"))


def test_a_command_carrying_a_backslash_pair_passes_through_unchanged(tmp_path):
    env = planted_env(tmp_path)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "user", "version": "9.9.9", "message": {"content": "x"}}) + "\n",
                          encoding="utf-8")
    for command in BACKSLASH_COMMANDS:
        p, out, crashed = run(HOOK, payload(command, transcript=str(transcript)), env)
        assert not crashed and p.returncode == 0 and not p.stdout.strip(), (command, p.stdout, p.stderr)


def test_s9_colon_operands(tmp_path):
    env = planted_env(tmp_path)
    # Measured on Git Bash: MSYS rewrites an operand as a path list only when text before the colon holds a
    # slash (`origin/main:f` arrives as `origin\main;f`); `HEAD:f`, `main:f` and `:f` arrive intact.
    for command in ('git show HEAD:.claude/CLAUDE.core.md | head -1', 'git show main:README.md',
                    'git show :.claude/baseline.lock.json', 'git show HEAD:/tmp/x', 'git cat-file -p HEAD~1:README.md',
                    'git show HEAD:a/b:c'):
        p, out, crashed = run(HOOK, payload(command), env)
        assert not crashed and p.returncode == 0 and 'updatedInput' not in out, (command, out)
    for command in ('git show origin/main:.claude/CLAUDE.core.md | head -1',
                    'git -C /repo show refs/heads/main:folder/file',
                    'git diff origin/main:a.txt HEAD:a.txt',
                    'gh api repos/owner/repo/contents/x/HEAD:README.md'):
        p, out, crashed = run(HOOK, payload(command), env)
        assert not crashed and p.returncode == 0
        assert out['updatedInput']['command'] == 'MSYS_NO_PATHCONV=1 ' + command
        assert 'additionalContext' not in out, (command, out)  # the rewrite is already applied: a note changes no action
        p, again, crashed = run(HOOK, payload(out['updatedInput']['command']), env)
        assert not crashed and 'updatedInput' not in again
    command = 'cd /repo && git show origin/main:README.md'
    p, out, crashed = run(HOOK, payload(command), env)
    assert not crashed and out['updatedInput']['command'] == 'cd /repo && MSYS_NO_PATHCONV=1 git show origin/main:README.md'
    command = 'git show origin/main:README.md; git show origin/main:README.md'
    p, out, crashed = run(HOOK, payload(command), env)
    assert not crashed and out['updatedInput']['command'] == 'MSYS_NO_PATHCONV=1 git show origin/main:README.md; MSYS_NO_PATHCONV=1 git show origin/main:README.md'
    # MSYS_NO_PATHCONV=1 would also stop MSYS converting a drive-style POSIX path in the segment, so the
    # hook rewrites that path to its native spelling before adding the prefix.
    for command, expected in (
        ('git -C /c/repo show origin/main:README.md',
         'MSYS_NO_PATHCONV=1 git -C C:/repo show origin/main:README.md'),
        ("git -C '/c/My Repo' show origin/main:README.md",
         "MSYS_NO_PATHCONV=1 git -C 'C:/My Repo' show origin/main:README.md"),
        ('git --git-dir=/c/repo/.git show origin/main:README.md',
         'MSYS_NO_PATHCONV=1 git --git-dir=C:/repo/.git show origin/main:README.md'),
        ('git -C /c show origin/main:README.md',
         'MSYS_NO_PATHCONV=1 git -C C:/ show origin/main:README.md'),
    ):
        p, out, crashed = run(HOOK, payload(command), env)
        assert not crashed and p.returncode == 0, (command, p.stdout, p.stderr)
        assert out['updatedInput']['command'] == expected, (command, out)
    # A push refspec is not a ref:path operand and needs no prefix, even when its source or target holds a slash.
    sha = 'a' * 40
    for command in ('git push origin %s:main' % sha, 'git push -u origin %s:refs/heads/main' % sha,
                    'git push origin origin/main:refs/heads/main',
                    'git push origin refs/heads/feature/x:refs/heads/main'):
        p, out, crashed = run(HOOK, payload(command), env)
        assert not crashed and p.returncode == 0 and 'updatedInput' not in out, (command, out)
    for command in ('git status', 'git -C C:/repo status', 'git remote add x https://example.invalid/repo',
                    "printf '%s' 'git show HEAD:path'", "python3 - <<'EOF'\nprint('git show HEAD:path')\nEOF"):
        p, out, crashed = run(HOOK, payload(command), env)
        assert not crashed and p.returncode == 0 and 'updatedInput' not in out


def test_a_rewrite_keeps_every_backslash_and_other_field(tmp_path):
    command = COLON + " | grep 'a" + PAIR + "b'"
    p, out, crashed = run(HOOK, payload(command), planted_env(tmp_path))
    assert not crashed, p.stderr
    assert out["updatedInput"] == {"command": "MSYS_NO_PATHCONV=1 " + command, "description": "proof call",
                                   "timeout": 1234}
    assert "permissionDecision" not in out


def test_other_tools_and_a_malformed_payload_emit_nothing(tmp_path):
    env = planted_env(tmp_path)
    for tool in ("PowerShell", "Monitor"):
        p, _out, crashed = run(HOOK, payload(COLON, tool=tool), env)
        assert not crashed and not p.stdout.strip(), (tool, p.stdout, p.stderr)
    p = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True,
                       encoding="utf-8", timeout=60, env=env, cwd=REPO)
    assert p.returncode == 0 and not p.stdout.strip() and "Traceback" not in p.stderr, p.stdout + p.stderr


def test_the_rewrite_is_registered_last_and_a_deny_still_wins_through_the_dispatcher(tmp_path):
    env = planted_env(tmp_path)
    sys.path.insert(0, HOOKS)
    import pre_bash_dispatch
    members = [(m.__name__, tuple(argv)) for m, argv in pre_bash_dispatch.HOOKS]
    assert members[-1] == ("bash_backslash_fidelity", ("--rewrite",))
    assert [name for name, _ in members].count("bash_backslash_fidelity") == 1
    # Run from the filesystem root: the repo may sit under the system temp, which the guard exempts.
    p, out, crashed = run(DISPATCH, payload(COLON + "; rm -rf build", cwd=os.path.abspath(os.sep)), env)
    assert not crashed and (p.returncode == 2 or out.get("permissionDecision") == "deny"), p.stdout + p.stderr
    assert "updatedInput" not in p.stdout
    p, out, crashed = run(DISPATCH, payload(COLON), env)
    assert not crashed and out["updatedInput"]["command"] == "MSYS_NO_PATHCONV=1 " + COLON, p.stdout + p.stderr


def test_the_reapers_post_tool_use_matcher_is_anchored():
    with open(SETTINGS, encoding="utf-8") as fh:
        hooks = json.load(fh)["hooks"]
    matchers = [e.get("matcher") for e in hooks.get("PostToolUse", [])
                for h in e.get("hooks", []) if "runaway_scan_reaper.py" in h.get("command", "")]
    assert matchers == [REAPER_MATCHER]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
