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
        "reach": [{"name": "harness", "paths": [".claude/**"], "cmd": "run {paths}"}],
        "reach_exempt": ["docs/**"], "reach_fallback": "npm run verify",
        "main": {"command": ["pwsh", "-File", "g.ps1"], "retry_exits": [7, 8], "outputs": ["a.json"]}}


@pytest.mark.parametrize("value", [
    {"slice": [], "merge": [], "close": []},
    GOOD,
    {"main": {"command": ["x"]}},
], ids=["the empty default", "every key", "a main gate with only a command"])
def test_a_valid_table_has_no_errors(value):
    assert gate_cadence.errors(value) == []


@pytest.mark.parametrize("value,needle", [
    (["slice"], "not an object"),
    (dict(GOOD, slices=[]), "slices"),
    (dict(GOOD, slice="run"), "slice"),
    (dict(GOOD, slice=[""]), "slice[0]"),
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
    "done = subprocess.run([sys.executable, sys.argv[1], 'broker', '--count', '1', '--deadline', str(time.time() + 2)],\n"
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
                          env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return done.returncode == 0


def test_the_main_gate_declares_a_hold_beside_which_no_other_run_is_admitted(tmp_path):
    """The gate's sharded e2e fills every core, so another project's several-worker run beside it loads it under the
    hold: the gate's declared hold takes every lane."""
    main = (adaptation.get(str(Path(__file__).resolve().parent.parent), "gate_cadence") or {}).get("main")
    if not main:
        pytest.skip("the project declares no gate_cadence.main")
    command = main["command"]
    if command[1:3] != [".claude/tools/machine_slots.py", "run"]:
        pytest.skip("the project's main gate takes no machine-slot hold")
    flags = command[3:command.index("--")]
    assert _declared_hold_admits_a_one_lane_take(tmp_path, flags) is False, flags


def test_the_planted_pool_admits_a_one_lane_take_beside_an_exclusive_hold(tmp_path):
    """The positive control of the case above: the probe gets a free lane, so a refusal there is the hold's."""
    assert _declared_hold_admits_a_one_lane_take(tmp_path, ["--count", "2"]) is True
