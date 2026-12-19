#!/usr/bin/env python3
"""Proof of tools/gate_cadence.py: a valid cadence table validates, and each malformed part is named.

    python3 -m pytest -q .claude/tests/test_gate_cadence.py
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import adaptation  # noqa: E402
import gate_cadence  # noqa: E402

GOOD = {"slice": ["run the edited unit's proof file"],
        "merge": ["npm run verify:merge"],
        "close": ["python3 .claude/scripts/harness_tests.py --close"],
        "wide": [{"runner": "(?:python3?\\s+)?\\S*harness_tests\\.py\\b", "exempt": ["^--help$"], "narrow": None},
                 {"runner": "npm run verify\\b", "exempt": [],
                  "narrow": {"requires": ["^--reach$", "\\.spec\\.ts$"]}},
                 {"runner": "runtests\\.ps1", "exempt": [],
                  "narrow": {"declared": {"arg": "Filter", "glob": "**/*.cs", "decl": ["class\\s+(\\w+)"],
                                          "admit": []}}}],
        "reach": [{"name": "harness", "paths": [".claude/**"], "cmd": "run {paths}"}],
        "reach_exempt": ["docs/**"], "reach_fallback": "npm run verify",
        "main": {"command": ["pwsh", "-File", "g.ps1"], "retry_exits": [7, 8], "outputs": ["a.json"]}}


OPERANDS = {"value_flags": ["--p"], "allow": "\\.t:\\d+$", "free_under": "^-g$"}


def _wide(row):
    return dict(GOOD, wide=[row])


@pytest.mark.parametrize("value", [
    {"slice": [], "merge": [], "close": [], "wide": []},
    GOOD,
    _wide(dict(GOOD["wide"][0], hint="name one scenario")),
    {"main": {"command": ["x"]}},
    _wide({"runner": "x", "exempt": [], "narrow": {"requires": ["--p"], "operands": OPERANDS}}),
    _wide({"runner": "x", "exempt": [], "narrow": {"operands": {"value_flags": ["--p"], "allow": "a"}}}),
    _wide({"runner": "x", "exempt": [], "narrow": {"operands": {"value_flags": [], "allow": "a"}}}),
], ids=["the empty default", "every key", "a wide-row hint", "a main gate with only a command",
        "requires beside operands", "operands alone with no free flag", "operands with no value flags"])
def test_a_valid_table_has_no_errors(value):
    assert gate_cadence.errors(value) == []


@pytest.mark.parametrize("value,needle", [
    (["slice"], "not an object"),
    (dict(GOOD, slices=[]), "slices"),
    (dict(GOOD, slice="run"), "slice"),
    (dict(GOOD, slice=[""]), "slice[0]"),
    (_wide(dict(GOOD["wide"][0], hint=5)), "wide[0].hint"),
    (dict(GOOD, wide="run"), "wide"),
    (dict(GOOD, wide=["run"]), "wide[0]"),
    (_wide(dict(GOOD["wide"][0], narrowish=None)), "wide[0]"),
    (_wide({"runner": "[", "exempt": [], "narrow": None}), "wide[0].runner"),
    (_wide({"runner": "x", "exempt": ["("], "narrow": None}), "wide[0].exempt[0]"),
    (_wide({"runner": "x", "exempt": [], "narrow": {}}), "wide[0].narrow"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"requires": ["a"], "declared": {}}}), "wide[0].narrow"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"requires": ["["]}}), "wide[0].narrow.requires[0]"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"declared": {
        "arg": "Filter", "glob": "**/*.cs", "decl": ["class \\w+"], "admit": []}}}), "wide[0].narrow.declared.decl[0]"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"declared": {
        "arg": "Filter", "decl": ["class (\\w+)"], "admit": []}}}), "wide[0].narrow.declared.glob"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"declared": {"arg": "F", "glob": "g", "decl": ["(a)"], "admit": []},
                                                    "operands": OPERANDS}}), "wide[0].narrow"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": []}}), "wide[0].narrow.operands"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": dict(OPERANDS, allow="[")}}), "wide[0].narrow.operands.allow"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": dict(OPERANDS, free_under="(")}}), "wide[0].narrow.operands.free_under"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": dict(OPERANDS, value_flags="--p")}}), "wide[0].narrow.operands.value_flags"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": dict(OPERANDS, value_flags=["p"])}}), "wide[0].narrow.operands.value_flags[0]"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": {"value_flags": ["--p"]}}}), "wide[0].narrow.operands.allow"),
    (_wide({"runner": "x", "exempt": [], "narrow": {"operands": dict(OPERANDS, extra=1)}}), "wide[0].narrow.operands"),
    ({"reach": [{"name": "a", "paths": ["x/**"]}]}, "reach[0].cmd"),
    ({"reach": [{"name": "a", "paths": [], "cmd": "c"}]}, "reach[0].paths"),
    ({"reach": [], "reach_exempt": "docs/**"}, "reach_exempt"),
    ({"reach": [], "reach_fallback": 3}, "reach_fallback"),
    ({"main": "x"}, "main"),
    ({"main": {}}, "main.command"),
    ({"main": {"command": "run it"}}, "main.command"),
    ({"main": {"command": ["x", ""]}}, "main.command"),
    ({"main": {"command": ["x"], "retry_exits": ["7"]}}, "main.retry_exits"),
    ({"main": {"command": ["x"], "retry_exits": [True]}}, "main.retry_exits"),
    ({"main": {"command": ["x"], "outputs": [1]}}, "main.outputs"),
    ({"main": {"command": ["x"], "retries": 1}}, "main"),
])
def test_a_malformed_part_is_named(value, needle):
    assert any(needle in error for error in gate_cadence.errors(value)), gate_cadence.errors(value)


_ONE_LANE_PROBE = (
    "import os, subprocess, sys, time\n"
    "env = {k: v for k, v in os.environ.items() if k not in ('HARNESS_SLOT_BUDGET', 'HARNESS_LANE_CORES')}\n"
    "done = subprocess.run([sys.executable, sys.argv[1], 'run', '--deadline', str(time.time() + 2), '--', sys.executable, '-c', 'pass'],\n"
    "                      env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)\n"
    "sys.exit(done.returncode)\n")


def _declared_hold_admits_a_one_lane_take(tmp_path, slot_flags):
    """Runs a probe under `machine_slots.py run <slot_flags> --` on a planted four-lane pool; the probe is another
    project's process (it drops the loaned budget) asking for one lane. True when the probe was admitted."""
    tools = Path(__file__).resolve().parent.parent / "tools"
    tool = str(tools / "machine_slots.py")
    folder = tmp_path / "slots"
    folder.mkdir()
    # A runner's own loaned lane (the budget) would make the outer `run` hold nothing.
    env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_SLOT_BUDGET", "HARNESS_MACHINE_ROOT", "HARNESS_LANE_CORES")}
    env.update(HARNESS_SLOT_DIR=str(folder), HARNESS_MACHINE_SLOTS="4")
    done = subprocess.run([sys.executable, tool, "run", *slot_flags, "--", sys.executable, "-c", _ONE_LANE_PROBE, tool],
                          env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    return done.returncode == 0


def test_the_main_gate_declares_a_hold_beside_which_no_other_run_is_admitted(tmp_path):
    """The gate's sharded e2e fills every core, so a take the reserve lane admits (another project's one-lane proof
    run) loads it under the hold: an `--exclusive` hold leaves the reserve open, `--count every` closes it."""
    main = (adaptation.get(str(Path(__file__).resolve().parent.parent), "gate_cadence") or {}).get("main")
    if not main:
        pytest.skip("the project declares no gate_cadence.main")
    command = main["command"]
    if command[1:3] != [".claude/tools/machine_slots.py", "run"]:
        pytest.skip("the project's main gate takes no machine-slot hold")
    flags = command[3:command.index("--")]
    assert _declared_hold_admits_a_one_lane_take(tmp_path, flags) is False, flags


def test_the_planted_pool_admits_a_one_lane_take_beside_an_exclusive_hold(tmp_path):
    """The positive control of the case above: the probe reaches the reserve lane, so a refusal there is the hold's."""
    assert _declared_hold_admits_a_one_lane_take(tmp_path, ["--exclusive"]) is True
