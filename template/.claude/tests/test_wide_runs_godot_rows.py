"""Proof: the godot layer's `gate_cadence.wide` rows (`skills/project_subsystems/adaptation.godot.defaults.json`)
make `hooks/_wide_runs.py` judge the Godot runners: a namespace or tier filter, `verify.ps1 -Scope`, the regression
gate, the integration batches and unfiltered `dotnet test` are wide; a declared test class, `Class.Method` and the
`Tests.Logic.Lint` lints are narrow; a mention of a runner is not a run.

Planted: a root holding only the shipped godot defaults file and one declared test class, so the cases read the
real rows and no other layer's.

    python3 .claude/tests/test_wide_runs_godot_rows.py
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
import _wide_runs  # noqa: E402

ROWS = os.path.join(CLAUDE, "skills", "project_subsystems", "adaptation.godot.defaults.json")

WIDE = (
    'pwsh -NoProfile -File .claude/scripts/verify.ps1 -Scope Logic',
    '.claude/scripts/verify.ps1',
    '.claude/scripts/run_test_suite.ps1 -Filter "FullyQualifiedName~Tests.Logic"',
    '.claude/scripts/run_test_suite.ps1 -Filter "FullyQualifiedName~Tests.Logic."',
    '.claude/scripts/run_test_suite.ps1',
    'pwsh -NoProfile -File .claude/scripts/regression_gate.ps1 -Detach',
    '.claude/scripts/run_integration_batched.ps1',
    'dotnet test',
    'dotnet test --settings .runsettings --filter "FullyQualifiedName~Tests.Integration"',
)
NARROW = (
    '.claude/scripts/run_test_suite.ps1 -Filter "FullyQualifiedName~Tests.Logic.FooTests"',
    '.claude/scripts/run_test_suite.ps1 -Filter "FullyQualifiedName~Tests.Logic.FooTests.Works"',
    '.claude/scripts/run_test_suite.ps1 -Filter "FullyQualifiedName~Tests.Logic.Lint"',
    '.claude/scripts/verify.ps1 -Filter "FullyQualifiedName~FooTests"',
    '.claude/scripts/regression_gate.ps1 -StaticOnly',
    '.claude/scripts/run_integration_batched.ps1 -DryRun',
    'dotnet test --settings .runsettings --filter "FullyQualifiedName~FooTests"',
    'grep -n verify.ps1 .claude/scripts/regression_gate.ps1',
    'cat .claude/scripts/run_test_suite.ps1',
    'git log --oneline -- .claude/scripts/verify.ps1',
)


def main():
    tmp = tempfile.mkdtemp(prefix="wide_godot_rows_")
    failures = []
    try:
        skill = os.path.join(tmp, ".claude", "skills", "project_subsystems")
        os.makedirs(skill)
        shutil.copy(ROWS, skill)
        tests = os.path.join(tmp, "Tests", "Logic")
        os.makedirs(tests)
        with open(os.path.join(tests, "FooTests.cs"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("public class FooTests {\n  [Test] public void Works() {}\n}\n")
        for command in WIDE:
            if not _wide_runs.classify(command, tmp, tmp):
                failures.append("wide run admitted: " + command)
        for command in NARROW:
            found = _wide_runs.classify(command, tmp, tmp)
            if found:
                failures.append("narrow run refused: %s -> %s" % (command, found))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for line in failures:
        print("FAIL", line)
    print("FAILED %d" % len(failures) if failures else "OK %d cases" % (len(WIDE) + len(NARROW)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
