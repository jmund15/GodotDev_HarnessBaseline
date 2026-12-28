"""Re-runnable proof for hooks/cloud_test_enforcer.py.

Each case feeds a real PreToolUse payload. With PowerShell on PATH a filtered cloud test goes to the test runner;
without it, or in a shape the runner cannot take, it keeps the plain launch with the import and a display in front.
Non-test tools and non-cloud calls pass unchanged.

    python3 .claude/tests/test_cloud_test_enforcer.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
HOOK = os.path.join(HERE, "..", "hooks", "cloud_test_enforcer.py")
# The rewrite imports the checkout first, then runs the test under a virtual display.
IMPORT = 'python3 .claude/scripts/engine_import.py . --require-import --timeout 360 --wait 360 && '
BARE = 'xvfb-run --auto-servernum dotnet test'
XVFB = IMPORT + BARE
RUNNER = 'pwsh -NoProfile -File .claude/scripts/run_test_suite.ps1 -Filter '
# The hook looks for PowerShell on PATH: one folder holds a stand-in, the other nothing.
WITH_PWSH, NO_PWSH = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
for _name in ('pwsh', 'pwsh.exe'):
    with open(os.path.join(WITH_PWSH.name, _name), 'w', encoding='utf-8') as _stub:
        _stub.write('#!/bin/sh\n')
    os.chmod(_stub.name, 0o755)


def run(command, cloud=True, tool="Bash", flag=None, spawned=False, pwsh=False):
    """The hook on one payload, from its `main()` in this process (`_hook_call.call`); `spawned` starts it as the client
    does, for the one case whose subject is the process."""
    payload = {"tool_name": tool, "tool_input": {"command": command}}
    env = dict(os.environ, CLAUDE_CODE_REMOTE="true" if cloud else "false", PATH=(WITH_PWSH if pwsh else NO_PWSH).name)
    if flag is not None:
        env["CLAUDE_CODE_REMOTE"] = flag
    if spawned:
        return subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True,
                              text=True, env=env)
    code, out, err, _ = _hook_call.call(HOOK, payload, env=env)
    return subprocess.CompletedProcess([HOOK], code, out, err)


def rewritten(result):
    assert result.returncode == 0 and not result.stderr, (result.returncode, result.stderr)
    return json.loads(result.stdout)['hookSpecificOutput']['updatedInput']['command']


def test_cloud_test_rewrite():
    result = run('cd /repo && dotnet test --filter Tests.Logic')
    assert rewritten(result) == 'cd /repo && ' + XVFB + ' --settings .runsettings --filter Tests.Logic'
    assert 'additionalContext' in json.loads(result.stdout)['hookSpecificOutput']


def test_a_filtered_test_goes_to_the_runner():
    logic = '"FullyQualifiedName~Tests.Logic.A|FullyQualifiedName~Tests.Logic.B"'
    for before, after in (
            ('dotnet test --filter ' + logic, RUNNER + logic),
            ('dotnet test --settings .runsettings --verbosity quiet --filter ' + logic + ' 2>&1', RUNNER + logic + ' 2>&1'),
            ('dotnet test {{PROJECT_NAME}}.csproj --nologo --filter=' + logic + ' > out.log', RUNNER + logic + ' > out.log'),
            ('xvfb-run --auto-servernum dotnet test --settings .runsettings --filter ' + logic, RUNNER + logic),
            ('xvfb-run -a dotnet test --filter X -v q; echo done', RUNNER + 'X; echo done'),
            ('cd /repo && time dotnet test --filter X --logger "trx;LogFileName=a.trx"', 'cd /repo && time ' + RUNNER + 'X'),
            ('make check || dotnet test --filter X', 'make check || ' + RUNNER + 'X')):
        assert rewritten(run(before, pwsh=True)) == after, before


def test_a_shape_the_runner_cannot_take_keeps_the_plain_launch():
    for rest in ('', ' --list-tests --filter X', ' --settings other.runsettings --filter X', ' --filter X -- A.B=1',
                 ' --filter', ' Other.sln --filter X'):
        got = rewritten(run('dotnet test' + rest, pwsh=True))
        assert got.startswith(XVFB) and RUNNER not in got, rest
    own = 'xvfb-run --auto-servernum dotnet test --settings .runsettings'
    assert json.loads(run(own, pwsh=True).stdout) == {}
    assert json.loads(run(own + ' --filter X').stdout) == {}, 'no PowerShell: a hand-made display launch stays'


def test_cloud_read_only_mentions():
    for command in ("printf '%s' 'dotnet test'", "python3 - <<'EOF'\nprint('dotnet test')\nEOF"):
        result = run(command)
        assert result.returncode == 0
        assert 'updatedInput' not in json.loads(result.stdout).get('hookSpecificOutput', {})
    result = run("printf '%s' 'dotnet test'; dotnet test")
    assert rewritten(result) == "printf '%s' 'dotnet test'; " + XVFB + ' --settings .runsettings'


def test_assignment_mentions_are_data():
    for prefix in ("NOTE='abc dotnet test xyz' ", 'NOTE="run dotnet test" ', "NOTE='dotnet test' "):
        command = prefix + 'dotnet test > result.log # dotnet test'
        assert rewritten(run(command)) == IMPORT + prefix + BARE + ' --settings .runsettings > result.log # dotnet test'
    command = "cat > message <<'EOF'\ndotnet test\nEOF\nNOTE='dotnet test' dotnet test"
    assert rewritten(run(command)) == command.rsplit("NOTE=", 1)[0] + IMPORT + "NOTE='dotnet test' " + BARE + ' --settings .runsettings'
    captured = 'NOTE="$(printf dotnet)" dotnet test'
    assert rewritten(run(captured)) == IMPORT + 'NOTE="$(printf dotnet)" ' + BARE + ' --settings .runsettings'


def test_shell_prefixes_do_not_hide_the_test():
    # The import goes before the prefix, which stays on the test it was written for.
    xvfb = BARE + ' --settings .runsettings'
    for prefix in ('time ', 'time { ', 'exec ', 'nohup ', 'env ', 'env CI=1 ', 'time env CI=1 ',
                   'command ', 'sudo ', 'builtin ', '! ', 'nice ', 'nice -n 10 ', 'stdbuf -oL ',
                   'env -i ', 'sudo -u root ', 'sudo -E '):
        assert rewritten(run(prefix + 'dotnet test --filter X')) == IMPORT + prefix + xvfb + ' --filter X', prefix
    assert rewritten(run('time { dotnet test --filter X; }')) == IMPORT + 'time { ' + xvfb + ' --filter X; }'
    assert rewritten(run('if dotnet test; then echo ok; fi')) == 'if ' + IMPORT + xvfb + '; then echo ok; fi'


def test_a_fallback_test_still_runs_only_when_the_command_before_it_failed():
    # Without the braces, `a || import && test` runs the test when `a` succeeded.
    assert rewritten(run('make check || dotnet test > out.log; echo done')) == \
        'make check || { ' + XVFB + ' --settings .runsettings > out.log; }; echo done'
    # A group the command opened keeps its braces, and the import goes inside it.
    for group in ('{ ', 'time { ', 'time { CI=1 '):
        opened = group[:group.index('{') + 2]
        assert rewritten(run('make check || ' + group + 'dotnet test; }')) == \
            'make check || ' + opened + IMPORT + group[len(opened):] + BARE + ' --settings .runsettings; }', group


def test_prefix_words_elsewhere_are_not_prefixes():
    for command in ('echo dotnet test', 'echo time dotnet test', 'time printf dotnet test',
                    'env CI=1 printf dotnet test', 'command -p printf dotnet test'):
        assert json.loads(run(command).stdout) == {}, command


def main():
    failures = []
    cases = (
        ("cloud bare dotnet test cites Quick Start and names xvfb-run",
         run("dotnet test --settings .runsettings --filter Tests.Logic"),
         lambda r: rewritten(r) == XVFB + ' --settings .runsettings --filter Tests.Logic'),
        ("cloud compound command: the rewrite puts xvfb-run in front of dotnet test, not the whole line",
         run("cd /repo && dotnet test --filter Tests.Logic"),
         lambda r: rewritten(r) == 'cd /repo && ' + XVFB + ' --settings .runsettings --filter Tests.Logic'),
        ("cloud rewrite keeps the caller's own --settings",
         run("dotnet test --settings custom.runsettings --filter Tests.Logic"),
         lambda r: rewritten(r) == XVFB + ' --settings custom.runsettings --filter Tests.Logic'),
        ("cloud xvfb-run test is allowed",
         run("xvfb-run --auto-servernum dotnet test --settings .runsettings"),
         lambda r: r.returncode == 0 and r.stdout.strip() == "{}"),
        ("cloud dotnet build is allowed", run("dotnet build"),
         lambda r: r.returncode == 0 and r.stdout.strip() == "{}"),
        ("local bare dotnet test is allowed", run("dotnet test", cloud=False),
         lambda r: r.returncode == 0 and r.stdout.strip() == "{}"),
        ("non-Bash bare test is allowed", run("dotnet test", tool="PowerShell"),
         lambda r: r.returncode == 0 and r.stdout.strip() == "{}"),
        ("cloud flag 1 counts as cloud (the shared truthy set)", run("dotnet test", flag="1"),
         lambda r: rewritten(r).startswith(XVFB)),
        ("cloud flag YES counts as cloud (case-insensitive)", run("dotnet test", flag="YES"),
         lambda r: rewritten(r).startswith(XVFB)),
        ("cloud flag 0 does not count as cloud", run("dotnet test", flag="0"),
         lambda r: r.returncode == 0 and r.stdout.strip() == "{}"),
        ("spawned as its own interpreter, the hook imports and rewrites a cloud bare test",
         run("dotnet test --filter Tests.Logic", spawned=True),
         lambda r: rewritten(r).startswith(XVFB)),
    )
    for label, result, predicate in cases:
        ok = predicate(result) and "Traceback (most recent call last)" not in result.stderr
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
        if not ok:
            failures.append("%s :: exit=%s stderr=%r stdout=%r" % (
                label, result.returncode, result.stderr[:300], result.stdout[:300]))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    for failure in failures:
        print("  FAIL " + failure)
    return 1 if failures else 0


if __name__ == "__main__":
    rc = main()
    test_cloud_test_rewrite()
    test_a_filtered_test_goes_to_the_runner()
    test_a_shape_the_runner_cannot_take_keeps_the_plain_launch()
    test_cloud_read_only_mentions()
    test_assignment_mentions_are_data()
    test_shell_prefixes_do_not_hide_the_test()
    test_a_fallback_test_still_runs_only_when_the_command_before_it_failed()
    test_prefix_words_elsewhere_are_not_prefixes()
    sys.exit(rc)
