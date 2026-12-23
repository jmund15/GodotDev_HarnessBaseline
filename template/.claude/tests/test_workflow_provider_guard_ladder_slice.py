"""Proof for workflow_provider_guard's ladder-slice seam: `call_tier_consumers` (the tiers a call implies, the gate's
slice check). The cheaper-claimants note is gone: the ladder rows are in context before the gate admits a call.

The two payloads are trimmed cuts of live tool_use blocks, planted here (the fixture they came from never ships).
"""
import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
HOOKS = HERE.parent / "hooks"
FIXTURE = {
    "dispatch_architect": {
        "tool_name": "Workflow",
        "tool_input": {
            "scriptPath": ".claude/workflows/dispatch.js",
            "args": {
                "jobs": [
                    {"label": "text", "kind": "reviewer", "promptPath": ".claude/scratch/seats/seat_text.md",
                     "model": "m1", "effort": "high", "tier": "architect"},
                    {"label": "memory", "kind": "reviewer", "promptPath": ".claude/scratch/seats/seat_memory.md",
                     "model": "m2", "effort": "high", "tier": "architect"},
                ],
                "contextPrefixPath": ".claude/scratch/seats/context.md",
                "spillDir": ".claude/scratch/seats/spill",
                "justification": "plan review at the architect tier's review rung",
                "tier": "architect",
            },
        },
    },
}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def wpg():
    import sys
    sys.path.insert(0, str(HOOKS))
    return _load("wpg_ladder_slice", HOOKS / "workflow_provider_guard.py")


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    return _load("hook_state_wpg_slice", HOOKS / "_hook_state.py")


def _payload(name):
    rec = FIXTURE[name]
    return {"tool_name": rec["tool_name"], "tool_input": rec["tool_input"]}


def test_call_tiers_names_the_tier_a_workflow_call_writes(wpg):
    assert "architect" in wpg.call_tier_consumers(_payload("dispatch_architect"))


def test_call_tier_consumers_names_each_pin_label_under_its_tier(wpg):
    call = {"tool_name": "Workflow", "tool_input": {
        "scriptPath": ".claude/workflows/dispatch.js",
        "args": {"jobs": [{"label": "lens-a", "kind": "reviewer", "model": "m1", "effort": "high", "tier": "fanout"},
                          {"label": "fix-b", "kind": "author", "model": "m2", "effort": "medium", "tier": "executor"}]}}}
    assert wpg.call_tier_consumers(call) == {"executor": ["fix-b"], "fanout": ["lens-a"]}
    assert wpg.call_tier_consumers({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None


def test_call_tiers_folds_validation_onto_fanout(wpg):
    call = {"tool_name": "Workflow", "tool_input": {"args": {"tier": "validation", "jobs": [{"model": "m1"}]}}}
    assert list(wpg.call_tier_consumers(call)) == ["fanout"]


def test_call_tiers_is_unknown_for_a_pin_without_a_tier(wpg):
    call = {"tool_name": "Workflow", "tool_input": {"args": {"jobs": [
        {"model": "m1", "tier": "architect"}, {"model": "m2"}]}}}
    assert wpg.call_tier_consumers(call) is None


def test_call_tiers_is_unknown_without_pins_or_for_an_illegal_tier(wpg):
    assert wpg.call_tier_consumers({"tool_name": "Workflow", "tool_input": {"args": {"tier": "architect"}}}) is None
    assert wpg.call_tier_consumers({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None
    bad = {"tool_name": "Workflow", "tool_input": {"args": {"tier": "wizard", "jobs": [{"model": "m1"}]}}}
    assert wpg.call_tier_consumers(bad) is None


def test_the_guard_no_longer_builds_a_cheaper_claimants_note(wpg):
    assert not hasattr(wpg, "cheaper_notes")
