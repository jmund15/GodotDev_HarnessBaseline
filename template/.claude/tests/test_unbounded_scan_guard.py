"""Re-runnable proof for hooks/unbounded_scan_guard.py's deny and advisory cadence (B5).

Every recursive grep is denied, the deny's `rg -uu` form finds a tracked-ignored file, and the
full advisory teaches while the repeat only reminds. Each advisory axis (volume, scope) delivers
its full text once, drops to a one-liner after, and is re-armed by a compaction. Cases feed real
PreToolUse payloads and assert on `permissionDecision` or `additionalContext`.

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
COMPACT_START = os.path.join(HOOKS, "subagent_compaction_rail.py")

SID = "usg00001"
UNBOUNDED = 'rg -n "SpawnImpact" Jmodot/'          # volume axis only (rg is gitignore-aware)
BLIND = 'find . -name "*.md"'                       # both axes (recursive grep is now a deny)
BOUNDED = 'rg -n "SpawnImpact" Jmodot/ | head -20'  # neither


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
    tmp =tempfile.mkdtemp(prefix="usgstate_")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=tmp, PYTHONIOENCODING="utf-8")
    cases = []

    # Cadence: each axis delivers its full text once, a shorter line that keeps the action tokens after,
    # and a compaction re-arms the full text. The proof asserts the order of lengths and the tokens a reader acts on.
    full = scan(UNBOUNDED, env)
    cases.append(("first unbounded scan gets the full advisory",
                  "--max-count" in full and "head_limit" in full))

    out = scan(UNBOUNDED, env)
    cases.append(("the repeat drops to a shorter line that still names the bound",
                  0 < len(out) < len(full) and "--max-count" in out))

    full_both = scan(BLIND, env)
    cases.append(("the scope axis carries its own first-fire, still full",
                  "-path ./.claude -prune" in full_both and len(full_both) > len(out)))

    out = scan(BLIND, env)
    cases.append(("both axes are short on the repeat",
                  0 < len(out) < len(full_both) and "-path ./.claude -prune" in out and "--max-count" in out))

    _hook_call.compact_start(COMPACT_START, env, SID)
    out = scan(UNBOUNDED, env)
    cases.append(("a compaction re-arms the full advisory", out == full))

    # Negatives — a cadence change must not widen or narrow what fires.
    cases.append(("a bounded scan is silent", scan(BOUNDED, env) == ""))
    # Live misfire 2026-09-14: `rg -n <pat> <one file>` walks no tree, yet drew the full volume advisory.
    cases.append(("a scan of one named file is silent",
                  scan("rg -n foo .claude/scripts/codex_proxy_sidecar.sh", env, session=SID + "-file") == ""))
    cases.append(("a scan of a one-level file glob is silent",
                  scan("rg -n foo .claude/hooks/*.py", env, session=SID + "-glob") == ""))
    # rg's value-taking options select the search, not a path: their values are not operands.
    for index, (label, command) in enumerate((
            ("-g", "rg -g '*.py' -n foo .claude/tools/guard_text.py"),
            ("--glob", "rg --glob '!*.md' -n foo .claude/tools/guard_text.py"),
            ("-t", "rg -t py -n foo .claude/tools/guard_text.py"),
            ("--type", "rg --type py -n foo .claude/tools/guard_text.py"),
            ("-T", "rg -T md -n foo .claude/tools/guard_text.py"))):
        cases.append(("a named-file scan with rg %s is silent" % label,
                      scan(command, env, session="%s-rgopt%d" % (SID, index)) == ""))
    # Live misfire 2026-09-14: `python3 proof.py | rg 'FAIL'` reads stdin and walks no tree.
    cases.append(("rg reading a pipe is silent",
                  scan("python3 t.py 2>&1 | rg 'FAIL|cases pass'", env, session=SID + "-pipe") == ""))
    # Live misfire 2026-09-14: `ls .claude/tests | rg 'git'` — the first scan-shaped word was `ls`.
    cases.append(("rg fed by a plain ls is silent",
                  scan("ls .claude/tests | rg 'git_guardrails|git_commit'", env, session=SID + "-ls") == ""))
    # Live misfire 2026-09-14: a `;` glued to the first rg's quoted pattern hid the list boundary.
    cases.append(("two pipe-fed rg calls joined by a glued ; are silent",
                  scan("python3 a.py | rg 'FAIL|cases pass'; python3 b.py | rg 'FAIL|passed'", env,
                       session=SID + "-semi") == ""))
    # Live misfire 2026-09-14: a pipe-fed rg, then an rg naming one file; neither walks a tree.
    cases.append(("a pipe-fed rg then a one-file rg is silent",
                  scan("python3 a.py 2>&1 | rg -n 'listing'; rg -n 'x' .claude/tools/guard_text.py", env,
                       session=SID + "-mixed") == ""))
    cases.append(("a pipe-fed rg then an rg walking a directory still advises",
                  "UNBOUNDED RECURSIVE SCAN" in scan("python3 a.py | rg -n 'listing'; rg -n 'x' Jmodot/", env,
                                                     session=SID + "-mixdir")))
    cases.append(("an unbounded find feeding rg still advises",
                  "UNBOUNDED RECURSIVE SCAN" in scan("find . -name x | rg y", env, session=SID + "-find")))
    cases.append(("rg heading its own pipeline still advises",
                  "UNBOUNDED RECURSIVE SCAN" in scan("rg -n foo | sort", env, session=SID + "-head")))
    cases.append(("a globstar operand still advises",
                  "UNBOUNDED RECURSIVE SCAN" in scan("rg -n foo src/**/*.md", env, session=SID + "-star")))
    cases.append(("a scan of a dot-named directory still advises",
                  "UNBOUNDED RECURSIVE SCAN" in scan("rg -n foo .claude", env, session=SID + "-dir")))
    # Review F3: a directory whose name looks like `name.ext` is walked, not read as one file.
    dotted_root = tempfile.mkdtemp(prefix="usgdotted_")
    os.makedirs(os.path.join(dotted_root, "config.d"))
    cases.append(("a scan of an existing dotted directory still advises",
                  "UNBOUNDED RECURSIVE SCAN" in scan("rg -n foo config.d", env, session=SID + "-dotdir",
                                                     cwd=dotted_root)))
    cases.append(("a non-scan command is silent", scan("git status", env) == ""))
    cases.append(("an adjacent tool is untouched",
                  run(HOOK, {"tool_name": "Read", "session_id": SID,
                             "tool_input": {"file_path": "x.md"}}, env) == ""))
    cases.append(("a worktree cwd still suppresses the scope axis",
                  "GITIGNORE-BLIND" not in scan(BLIND, env, session="usg00002",
                                                cwd="C:/repo/.claude/worktrees/w1")))
    for layout in ("task-worktrees", "baseline-worktrees"):
        cases.append(("a .claude/.cache/%s cwd suppresses the scope axis too" % layout,
                      "GITIGNORE-BLIND" not in scan(BLIND, env, session="usg-" + layout,
                                                    cwd="C:/repo/.claude/.cache/%s/w1" % layout)))

    # Quoted heredoc prose is data, not a scan or a bounding option for later code.
    for delimiter in ("'EOF'", '"EOF"'):
        command = 'cat >> notes.md <<' + delimiter + '\nFind where that path gets the tag ...\nEOF'
        cases.append(('quoted heredoc ' + delimiter + ' scan prose is silent',
                      scan(command, env, session=SID + '-doc-' + delimiter) == ''))
        out = scan(command + '\nfind .', env, session=SID + '-after-' + delimiter)
        cases.append(('real find after heredoc ' + delimiter + ' still warns on both axes',
                      'UNBOUNDED RECURSIVE SCAN' in out and 'GITIGNORE-BLIND SCAN' in out))
    command = "cat >> notes.md <<'EOF'\nfind .\n--max-count 1 -prune\nEOF\nfind ."
    out = scan(command, env, session=SID + '-bounds-data')
    cases.append(('heredoc bounding words cannot silence a real find',
                  'UNBOUNDED RECURSIVE SCAN' in out and 'GITIGNORE-BLIND SCAN' in out))
    cases.append(('tab-stripped quoted heredoc scan prose is silent',
                  scan("cat <<-'EOF'\n\tfind .\n\tEOF", env, session=SID + '-tabs') == ''))
    out = scan('find .', env, session=SID + '-real-find')
    cases.append(('real find dot still warns on both axes',
                  'UNBOUNDED RECURSIVE SCAN' in out and 'GITIGNORE-BLIND SCAN' in out))

    # The word `find` in prose is not a walk: only a command word at a separator starts one.
    cases.append(('quoted prose noun find is silent on the scope axis',
                  'GITIGNORE-BLIND' not in scan('echo "the find decision"', env, session=SID + '-noun')))
    cases.append(('a find after && still warns on the scope axis',
                  'GITIGNORE-BLIND SCAN' in scan('cd Jmodot && find . -name "*.md"', env, session=SID + '-and')))
    cases.append(('a find with a value-less flag (-d) before -name still warns on the scope axis',
                  'GITIGNORE-BLIND SCAN' in scan('find . -d -name "*.md"', env, session=SID + '-dflag')))
    cases.append(('a find behind xargs still warns on the scope axis',
                  'GITIGNORE-BLIND SCAN' in scan('ls | xargs find . -name "*.md"', env, session=SID + '-xargs')))
    cases.append(('a find inside a command substitution still warns on the scope axis',
                  'GITIGNORE-BLIND SCAN' in scan('f=$(find . -name "*.md")', env, session=SID + '-subst')))

    # The volume axis judges the command word, never a flag spelling or a word in prose.
    UNB = "UNBOUNDED RECURSIVE SCAN"
    for label, command in (
            ("ls with the reverse-sort flag (-ltr), which is not -R",
             "ls -ltr .claude/scratch/x; cat .claude/scratch/x/a.md"),
            ("a shell function body, a one-directory ls and a one-file cat",
             'mk(){ for f in "$@"; do echo "$f"; done; }; mk a b; ls -la .claude/scratch/x; cat x/a.md'),
            ("the word find as an unquoted echo argument", "echo then find the file; ls d"),
            ("the word rg as a grep pattern", "cat notes.md | grep rg "),
            ("a quoted string holding a semicolon and find", 'echo "step one; find the file"; ls d')):
        cases.append(("volume axis silent: " + label, UNB not in scan(command, env, session=SID + "-n-" + label[:12])))
    for label, command in (
            ("ls -R", "ls -R .claude"),
            ("ls -a -R", "ls -a -R .claude"),
            ("ls --recursive", "ls --recursive .claude"),
            ("rg behind time", "time rg -n foo src/"),
            ("find behind xargs", "ls | xargs find . -name x"),
            # A quoted spelling runs the same walk (rules/harness_tooling.md: a guard matches the ACTION).
            ("find, respelled", 'f""ind . -name x'),
            ("rg, respelled", "r''g -n foo src/"),
            ("ls -R, respelled", 'ls -""R .claude'),
            ("rg inside an eval body", "eval 'rg -n foo src/'")):
        cases.append(("volume axis advises: " + label, UNB in scan(command, env, session=SID + "-p-" + label[:12])))
    # Each scan is judged by its own words and its own pipeline, never by a word elsewhere in the command.
    cases.append(("a find walking the whole tree warns on scope though an earlier ls names a subtree",
                  "GITIGNORE-BLIND SCAN" in scan("ls src; find . -name x", env, session=SID + "-own-scope")))
    cases.append(("an unbounded rg advises though an earlier rg carries -l",
                  UNB in scan("rg -l foo src/; rg bar .", env, session=SID + "-own-flag")))
    cases.append(("an unbounded rg advises though a later, separate pipeline ends in head",
                  UNB in scan("rg -n foo src/ > out.txt; echo done | head -1", env, session=SID + "-own-pipe")))
    cases.append(("a reducer at the end of the scan's own pipeline still bounds it",
                  UNB not in scan("rg -n foo src/ | rg -v bar | head -5", env, session=SID + "-chain")))
    cases.append(("a respelled find still warns on the scope axis",
                  "GITIGNORE-BLIND SCAN" in scan('f""ind . -name "*.md"', env, session=SID + "-respelled")))

    cases.append(("spawned as its own interpreter, the hook imports and advises on an unbounded rg",
                  UNB in run(HOOK, {"tool_name": "Bash", "session_id": SID + "-spawned", "cwd": "C:/repo",
                                    "tool_input": {"command": UNBOUNDED}}, env, spawned=True)))
    cases += deny_cases(env)
    cases += tracked_ignored_deny_cases(env)

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
