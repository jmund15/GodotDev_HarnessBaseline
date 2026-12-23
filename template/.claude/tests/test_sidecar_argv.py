"""Re-runnable proof for tools/sidecar_argv.py, the one reader of a fan-out call.

It splits a shell command into executed segments, finds the `sidecar_fanout.py` and `review_panel.py`
calls those segments run (never a quoted mention) with their arguments, and reads a fan-out's own argv.

    python3 .claude/tests/test_sidecar_argv.py
"""
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))


try:
    import sidecar_argv  # noqa: E402
except ImportError:
    sidecar_argv = None


def _call(name, *args):
    if sidecar_argv is None or not hasattr(sidecar_argv, name):
        return "<missing sidecar_argv.%s>" % name
    try:
        return getattr(sidecar_argv, name)(*args)
    except Exception as exc:
        return "<raised %s: %s>" % (type(exc).__name__, exc)


def _reset_derived():
    """Drop the derived option and flag sets, so the next read sees the current parser and shell line."""
    for name in ("_fanout_options",):
        reset = getattr(sidecar_argv, name, None)
        if reset is not None:
            reset.cache_clear()


def _calls(command, *args):
    found = _call("fanout_calls", command, *args)
    return [(script, list(argv)) for script, argv in found] if isinstance(found, list) else found


def main():
    cases = []

    cases.append(("segments split on ; && | and newlines",
                  _call("shell_segments", "a 1; b && c | d\ne")
                  == [["a", "1"], ["b"], ["c"], ["d"], ["e"]]))
    run = "python3 t/sidecar_fanout.py j.json"
    one = [("sidecar_fanout.py", ["j.json"])]
    cases.append(("a launch after a heredoc whose body does not tokenize is still a call",
                  _calls("cat >> brief.md <<'EOF'\nStep 1 built it's `x` \"quoted\".\nEOF\n" + run) == one))
    cases.append(("a launch line inside a heredoc body is file content, not a call",
                  _calls("cat > run.sh <<-EOF\n\t%s\n\tEOF\necho done" % run) == []))
    cases.append(("backticks inside a quoted-delimiter heredoc body are text, not a substitution",
                  _calls("cat > x.py <<'PYEOF'\nwhere = \"`.claude/tools/sidecar_fanout.py`\"\nPYEOF\n"
                         "python3 x.py") == []))
    cases.append(("a substitution inside an unquoted heredoc body still runs",
                  _calls("cat > x.txt <<EOF\n$(%s)\nEOF" % run) == one))
    cases.append(("a here-string is not a heredoc: the next line still runs",
                  _calls("grep x <<< 'a'\n" + run) == one))
    cases.append(("redirections are stripped from a segment",
                  _call("strip_redirections", ["x", ">", "log", "2>/dev/null", "y"]) == ["x", "y"]))

    for label, command in (
        ("a launch line quoted inside echo", "echo '%s'" % run),
        ("a launch line inside python -c", "python3 -c \"print('%s')\"" % run),
        ("a tool named as another program's argument", "python3 bench.py --launcher t/sidecar_fanout.py"),
        ("a single launcher typed by hand", "bash a/x_sidecar.sh -m f"),
    ):
        cases.append(("%s is no fan-out call" % label, _calls(command) == []))
    cases.append(("a call keeps the script's lowercase basename and its own arguments",
                  _calls("cd /tmp && FOO=1 python3 -u ./.claude/tools/Sidecar_Fanout.py j.json --out-dir r > log")
                  == [("sidecar_fanout.py", ["j.json", "--out-dir", "r"])]))
    # Wrapper commands, `bash -c` carriers and compound shapes still EXECUTE the call (observed 2026-09-23 and
    # S40, 2026-09-24: a gate keyed on this reader failed open for every shape it did not recognize).
    for label, command in (
        ("nohup", "nohup " + run),
        ("timeout with a duration", "timeout 600 " + run),
        ("timeout with options", "timeout -k 5 --signal=TERM 600 " + run),
        ("env with options and assignments", "env -u HOME FOO=1 " + run),
        ("time", "time " + run),
        ("nice -n", "nice -n 5 " + run),
        ("command and exec", "command exec " + run),
        ("bash -c", "bash -c '%s'" % run),
        ("sh -lc after cd", "cd x && sh -lc 'cd y && %s'" % run),
        ("subshell", "(%s)" % run),
        ("cd-prefixed subshell", "(cd wt && %s)" % run),
        ("brace group", "{ %s; }" % run),
        ("if/then body", "if true; then %s; fi" % run),
        ("if condition", "if %s; then :; fi" % run),
        ("for/do body", "for i in 1; do %s; done" % run),
        ("negated", "! " + run),
        ("eval string", "eval '%s'" % run),
        ("unquoted $() substitution", "echo $(%s)" % run),
        ("double-quoted $() substitution", "echo \"$(%s)\"" % run),
        ("backtick substitution", "x=`%s`" % run),
        ("process substitution", "cat <(%s)" % run),
        ("bash -o pipefail -c", "bash -o pipefail -c '%s'" % run),
        ("a heredoc a shell reads", "bash <<'EOF'\n%s\nEOF" % run),
    ):
        cases.append(("%s: the launch is a call" % label, _calls(command) == one))
    # 2026-09-24: `bash -n <launcher>` (syntax check) was denied as a dispatch needing the ladder read.
    for label, command in (
        ("bash -n (parse only)", "bash -n t/sidecar_fanout.py"),
        ("... also inside a combined flag cluster (-xn)", "bash -xn t/sidecar_fanout.py"),
        ("a heredoc holding the line as data", "cat > run.sh <<'EOF'\n%s\nEOF" % run),
        ("a single-quoted $() mention", "echo '$(%s)'" % run),
        ("a quoted mention inside a subshell", "(echo '%s')" % run),
        ("an eval of an echo", "eval 'echo %s'" % run),
        ("bash -o pipefail -n (parse only)", "bash -o pipefail -n t/sidecar_fanout.py"),
        ("bash -n inside a brace group", "{ bash -n t/sidecar_fanout.py; }"),
        ("a wrapped grep naming the tool", "timeout 5 grep -n m t/sidecar_fanout.py"),
        ("a bash -c echo of a launch line", "bash -c 'echo %s'" % run),
        ("a bare env listing piped to grep", "env | grep sidecar_fanout.py"),
        ("a tool path after a process substitution",
         "diff <(git show HEAD:t/sidecar_fanout.py) t/sidecar_fanout.py"),
        ("a tool path after an output process substitution", "tee >(cat) t/sidecar_fanout.py"),
        ("a double-quoted <( mention", "echo \"<(x) t/sidecar_fanout.py\""),
    ):
        cases.append(("%s is no call" % label, _calls(command) == []))

    cases.append(("fan-out args return the unresolved jobs and out-dir values",
                  _call("parse_fanout_args", ["--max-parallel", "2", "j.json", "--out-dir", "r"])
                  == ("j.json", "r")))
    cases.append(("fan-out args without --out-dir return None for it",
                  _call("parse_fanout_args", ["--out-dir=o", "j.json"]) == ("j.json", "o")
                  and _call("parse_fanout_args", ["j.json"]) == ("j.json", None)))
    cases.append(("a --review/--fold launch still names its jobs file",
                  _call("parse_fanout_args", ["j.json", "--review", "--fold", "t.md", "--fold-alias", "arm-a",
                                              "--fold-effort", "medium", "--plan", "a.md", "--plan=b.md",
                                              "--max-parallel", "7"]) == ("j.json", None)))
    cases.append(("an empty token from an unquoted variable that expanded to nothing is no argument",
                  _call("parse_fanout_args", ["j.json", "--review", "--out-dir", "o", "", "--detach"])
                  == ("j.json", "o")))
    cases.append(("a fan-out mode that launches nothing is not a launch",
                  _call("parse_fanout_args", ["--status", "o"]) is None
                  and _call("parse_fanout_args", ["--wait-on", "o"]) is None))
    cases.append(("an unknown fan-out option or a second positional is refused",
                  _call("parse_fanout_args", ["-x", "j.json"]) is None
                  and _call("parse_fanout_args", ["a.json", "b.json"]) is None
                  and _call("parse_fanout_args", ["--out-dir"]) is None))

    # 2026-10-18: `sidecar_fanout.py j.json --out dir --detach` is argparse's abbreviation of --out-dir, so a
    # launch written that way ran while this reader called it no launch and its records stayed unattributed.
    cases.append(("an unambiguous option prefix reads as the option argparse resolves it to",
                  _call("parse_fanout_args", ["j.json", "--out", "r", "--detach"]) == ("j.json", "r")
                  and _call("parse_fanout_args", ["j.json", "--out=r"]) == ("j.json", "r")
                  and _call("parse_fanout_args", ["j.json", "--out-d", "r"]) == ("j.json", "r")
                  and _call("parse_fanout_args", ["j.json", "--det", "--dry"]) == ("j.json", None)
                  and _call("parse_fanout_args", ["j.json", "--fold-a", "arm-a"]) == ("j.json", None)))
    cases.append(("an ambiguous prefix, a prefix of a non-launch mode and an unknown prefix are no launch",
                  _call("parse_fanout_args", ["j.json", "--fold-"]) is None
                  and _call("parse_fanout_args", ["--stat", "o"]) is None
                  and _call("parse_fanout_args", ["--wai", "o", "j.json"]) is None
                  and _call("parse_fanout_args", ["j.json", "--outx", "r"]) is None))
    cases.append(("an exact option wins over longer options it prefixes",
                  _call("parse_fanout_args", ["j.json", "--fold", "t.md", "--out-dir", "r"]) == ("j.json", "r")))

    for flag in ('--root', '--ledger-head', '--ledger-blobs', '--ledger-task'):
        for option in ([flag, 'fixture'], [flag + '=fixture']):
            cases.append((flag + ' keeps the jobs path with ' + repr(option),
                          _call('parse_fanout_args', option + ['jobs.json']) == ('jobs.json', None)))

    try:
        import review_panel  # noqa: E402
        import sidecar_fanout  # noqa: E402
        parser_options = {opt for tool in (sidecar_fanout, review_panel)
                          for action in tool.build_parser()._actions for opt in action.option_strings}
        non_launch = set(sidecar_fanout.NON_LAUNCH_OPTIONS)
        values, flags, every = (set(group) for group in sidecar_argv._fanout_options())
        derived = (non_launch <= parser_options and every == parser_options
                   and not (values & flags) and (values | flags) == parser_options - non_launch)
    except Exception:
        derived = False
    cases.append(("NON_LAUNCH_OPTIONS is a subset of the parser's options; the derived sets are the rest",
                  derived))

    # 276d5514f, 70d8b3000: an option added to sidecar_fanout's parser read as no launch. The planted
    # parser gains one value option; the reader must classify it, not refuse the argv.
    import sidecar_fanout as planted_fanout  # noqa: E402
    real_build = planted_fanout.build_parser

    def planted_build():
        parser = real_build()
        parser.add_argument("--plant-check", default=None)
        return parser

    planted_fanout.build_parser = planted_build
    _reset_derived()
    try:
        planted_parse = _call("parse_fanout_args", ["j.json", "--plant-check", "v"])
    finally:
        planted_fanout.build_parser = real_build
        _reset_derived()
    cases.append(("an option added to sidecar_fanout's parser is read as a launch option",
                  planted_parse == ("j.json", None)))

    import tempfile
    # A `lens_briefs.py prepare` call launches the panel it prepares, so every reader of a fan-out call (the gates,
    # the dispatch table, the kill guard) reads it as that fan-out call: the jobs file it writes, nothing it does not launch.
    prep_dir = tempfile.mkdtemp().replace("\\", "/")

    def prep(spec, tail=""):
        path = prep_dir + "/spec.json"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        cmd = "python3 .claude/tools/lens_briefs.py prepare --spec %s --out %s/out%s" % (path, prep_dir, tail)
        return sidecar_argv.fanout_calls(cmd)

    review = prep({"mode": "plan-check", "prefix": "pc"})
    cases.append(("a launching prepare call reads as a --review fan-out over its jobs file",
                  len(review) == 1 and review[0][1][0] == prep_dir + "/out/jobs_pc.json"
                  and review[0][0] == "review_panel.py" and "--wait" in review[0][1]))
    cases.append(("the jobs file defaults to the mode's name, as prepare writes it",
                  [args[0] for _script, args in prep({"mode": "session-audit"})] == [prep_dir + "/out/jobs_session-audit.json"]))
    explore = prep({"mode": "explore", "prefix": "ex", "target": "native"})
    cases.append(("an explore prepare is the detached fan-out whatever its target says",
                  len(explore) == 1 and explore[0][0] == "sidecar_fanout.py" and "--wait" in explore[0][1]))
    delegate = prep({"mode": "delegate"})
    cases.append(("a delegate prepare launches the detached fan-out over the jobs.json it writes",
                  len(delegate) == 1 and delegate[0][1][0] == prep_dir + "/out/jobs.json"
                  and delegate[0][0] == "sidecar_fanout.py" and "--wait" in delegate[0][1]))
    cases.append(("--no-launch and the native target launch no fan-out",
                  not prep({"mode": "plan-check"}, " --no-launch")
                  and not prep({"mode": "plan-check", "target": "native"})))
    after_cd = tempfile.mkdtemp().replace("\\", "/")
    with open(after_cd + "/spec.json", "w", encoding="utf-8") as fh:
        json.dump({"mode": "plan-check", "prefix": "pc"}, fh)
    cd_cmd = ("cd %s && python3 .claude/tools/lens_briefs.py prepare --spec spec.json --out out"
              % after_cd)
    cd_calls = sidecar_argv.fanout_calls(cd_cmd, cwd=after_cd)
    cases.append(("a prepare after a cd reads its relative --spec and --out from the hook's cwd",
                  len(cd_calls) == 1 and cd_calls[0][1][0] == after_cd + "/out/jobs_pc.json"))
    cases.append(("a prepare whose spec cannot be read is no recognised launch",
                  not sidecar_argv.fanout_calls(
                      "python3 .claude/tools/lens_briefs.py prepare --spec %s/absent.json --out %s/out" % (prep_dir, prep_dir))))
    cases.append(("a quoted mention of the prepare call launches nothing",
                  not sidecar_argv.fanout_calls(
                      "echo 'python3 .claude/tools/lens_briefs.py prepare --spec %s/spec.json --out %s/out'" % (prep_dir, prep_dir))))

    # A jobs file inside another checkout (a linked worktree the launch reads briefs from) keeps its run's records
    # in the launching checkout: records beside the jobs file die when that worktree retires. A jobs file in the
    # launching checkout, or in no checkout, keeps `<jobs parent>/fanout`; `--out-dir` and spillDir still win.
    tree = tempfile.mkdtemp().replace("\\", "/")
    repo = os.path.join(tree, "repo")
    arm = os.path.join(repo, ".claude", "worktrees", "arm")
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(os.path.join(arm, ".claude", "scratch", "probe"))
    open(os.path.join(arm, ".git"), "w").write("gitdir: %s/.git/worktrees/arm\n" % repo)
    arm_jobs = os.path.join(arm, ".claude", "scratch", "probe", "jobs.json")
    own_jobs = os.path.join(repo, ".claude", "scratch", "p", "jobs.json")
    loose_jobs = os.path.join(tree, "loose", "jobs.json")
    norm = lambda p: os.path.normcase(os.path.abspath(p))
    moved = sidecar_argv.fanout_out_dir(arm_jobs, None, None, repo)
    cases.append(("a jobs file in another checkout writes its records in the launching checkout",
                  norm(moved).startswith(norm(os.path.join(repo, ".claude", "scratch")))
                  and not norm(moved).startswith(norm(arm))))
    cases.append(("a jobs file in the launching checkout keeps <jobs parent>/fanout",
                  norm(sidecar_argv.fanout_out_dir(own_jobs, None, None, repo))
                  == norm(os.path.join(os.path.dirname(own_jobs), "fanout"))))
    cases.append(("a jobs file in no checkout keeps <jobs parent>/fanout",
                  norm(sidecar_argv.fanout_out_dir(loose_jobs, None, None, repo))
                  == norm(os.path.join(os.path.dirname(loose_jobs), "fanout"))))
    nested = os.path.join(tree, "hb", "template")
    os.makedirs(os.path.join(tree, "hb", ".git"))
    nested_jobs = os.path.join(nested, ".claude", "scratch", "x", "jobs.json")
    cases.append(("a harness root below its git top-level keeps <jobs parent>/fanout",
                  norm(sidecar_argv.fanout_out_dir(nested_jobs, None, None, nested))
                  == norm(os.path.join(os.path.dirname(nested_jobs), "fanout"))))
    cases.append(("--out-dir still wins for a jobs file in another checkout",
                  sidecar_argv.fanout_out_dir(arm_jobs, "/chosen", None, repo) == "/chosen"))

    failed = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print(("ok   " if ok else "FAIL ") + name)
    print("\n%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
