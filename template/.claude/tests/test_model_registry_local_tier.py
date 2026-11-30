"""Proof for `model_registry.py`'s machine gate: a transport that declares `localTier` is unavailable on a
machine whose recorded `local_tier` ranks below it.

The registry is shared by every workstation, but a local transport runs only on a machine whose GPU can
hold its model. Without the gate, a laptop's rosters list rows its launcher can only refuse at launch.
An unknown tier (no profile) keeps the registry's own status, since only a recorded fact narrows routing.

Run: python3 -m pytest .claude/tests/test_model_registry_local_tier.py
"""
import importlib.util
import json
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
    return _load("mr_local_tier", TOOLS / "model_registry.py")


def _registry(tmp_path, local_tier_field="full"):
    real = json.loads((HERE.parent / "reference" / "external_models.json").read_text(encoding="utf-8"))
    if local_tier_field is None:
        real["transports"]["local"].pop("localTier", None)
    else:
        real["transports"]["local"]["localTier"] = local_tier_field
    path = tmp_path / "external_models.json"
    path.write_text(json.dumps(real), encoding="utf-8")
    return path


def _profile(tmp_path, monkeypatch, tier):
    path = tmp_path / "workstation_profile.json"
    if tier is not None:
        path.write_text(json.dumps({"schema": 1, "local_tier": tier}), encoding="utf-8")
    monkeypatch.setenv("WORKSTATION_PROFILE_PATH", str(path))


@pytest.mark.parametrize("tier", ["small", "none"])
def test_a_machine_below_the_tier_cannot_select_local_rows(mr, tmp_path, monkeypatch, tier):
    _profile(tmp_path, monkeypatch, tier)
    data = mr.load(_registry(tmp_path))
    status = mr.transport_status("local", data)
    assert status["state"] == "unavailable"
    assert tier in status["reason"] and "/workstation_setup" in status["reason"]
    local_ids = [e["id"] for e in data["models"] if e.get("transport") == "local"]
    assert local_ids and not any(mr.model_available(i, data) for i in local_ids)


def test_a_recorded_unavailable_reason_survives_the_gate(mr, tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch, "none")
    path = _registry(tmp_path)
    real = json.loads(path.read_text(encoding="utf-8"))
    real["transports"]["local"]["status"] = {"state": "unavailable", "reason": "owner: server rebuilding"}
    path.write_text(json.dumps(real), encoding="utf-8")
    status = mr.transport_status("local", mr.load(path))
    assert status["state"] == "unavailable" and status["reason"] == "owner: server rebuilding"


def test_a_full_machine_keeps_local_rows(mr, tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch, "full")
    data = mr.load(_registry(tmp_path))
    assert mr.transport_status("local", data)["state"] != "unavailable"


def test_an_unknown_tier_keeps_local_rows(mr, tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch, None)
    data = mr.load(_registry(tmp_path))
    assert mr.transport_status("local", data)["state"] != "unavailable"


def test_a_transport_without_the_field_is_never_gated(mr, tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch, "none")
    data = mr.load(_registry(tmp_path, local_tier_field=None))
    assert mr.transport_status("local", data)["state"] != "unavailable"


def test_an_unknown_tier_value_is_a_registry_error(mr, tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch, "full")
    with pytest.raises(mr.RegistryError):
        mr.load(_registry(tmp_path, local_tier_field="huge"))


def test_the_live_registry_gates_the_local_transport(mr):
    import workstation_profile
    real = json.loads((HERE.parent / "reference" / "external_models.json").read_text(encoding="utf-8"))
    assert real["transports"]["local"].get("localTier") in workstation_profile.TIERS[:-1]
