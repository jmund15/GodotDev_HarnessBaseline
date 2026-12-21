"""Proof for `model_registry.py`'s retired commands: each refusal names the command that does the job.

A doc, a memory file or another project's script can still call a retired name, and the refusal is the
one surface such a caller meets. It must name the replacement, so the caller migrates instead of
reading a bare "unknown command". A name that was never a command keeps the command list.

Run: python3 -m pytest .claude/tests/test_model_registry_retired.py
"""
import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mr():
    sys.path.insert(0, str(TOOLS))
    return _load("mr_retired", TOOLS / "model_registry.py")


# (retired name, a token of the replacement the caller acts on)
RETIRED = [
    ("ladder-slice", "for-role"),
    ("sidecar-fields", "launch-fields"),
    ("transport-status", "available"),
    ("band-satisfies", "host-band"),
    ("effort-avoid", "launch-fields"),
    ("plan-for-launcher", "launch-fields --launcher"),
]


@pytest.mark.parametrize("name,replacement", RETIRED)
def test_a_retired_command_exits_2_and_names_its_replacement(mr, capsys, name, replacement):
    assert mr.main([name]) == 2
    err = capsys.readouterr().err
    assert "retired" in err and replacement in err


def test_a_name_that_was_never_a_command_keeps_the_command_list(mr, capsys):
    assert mr.main(["nonesuch"]) == 2
    err = capsys.readouterr().err
    assert "unknown command" in err and "retired" not in err


def test_a_live_command_still_dispatches(mr):
    assert mr.main(["--check"]) == 0
