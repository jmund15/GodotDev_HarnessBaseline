"""Proof for the free pool's remaining surfaces: the SessionStart `free catalog:` line
(hooks/session_context_loader.py through tools/free_pool.catalog_line), and the ladder's `free pool` row.
The posture line's ready-count clause left the prompt hook with the provider rows (delegation-plugin side).

Fixtures: `registry_pool_s1.json` (S1's frozen registry, every pool member available) and `catalog_live.txt`
(`opencode models opencode`, cut live), planted by `_free_pool_planted` so the proof runs without the never-ship
fixture tree. The members are read from the planted registry, never named here, so a roster change never moves a
case. Members are cooled with `free_pool.cool`, the writer S1's proof holds equal to the shell marker.
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _free_pool_planted as free_pool_planted  # noqa: E402

ROOT = HERE.parent
TOOLS = ROOT / "tools"
HOOKS = ROOT / "hooks"
FIX = free_pool_planted.plant(tempfile.mkdtemp(prefix="free_pool_surface_planted_"))
POOL_REGISTRY = FIX / "registry_pool_s1.json"
CATALOG = FIX / "catalog_live.txt"
LADDER = ROOT / "reference" / "model_ladder_evidence.md"


def _pool_members():
    data = json.loads(POOL_REGISTRY.read_text(encoding="utf-8"))
    return sorted(m["upstreamId"] for m in data["models"]
                  if m.get("pool") == "free" and (m.get("status") or {}).get("state") == "available")


MEMBERS = _pool_members()
N = len(MEMBERS)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mr():
    sys.path.insert(0, str(TOOLS))
    return _load("mr_free_pool_surface", TOOLS / "model_registry.py")


@pytest.fixture(scope="module")
def fp():
    sys.path.insert(0, str(TOOLS))
    return _load("free_pool_surface", TOOLS / "free_pool.py")


# ----------------------------------------------------------------- SessionStart catalog line

def _planted_catalog(tmp_path, drop, add):
    kept = [line for line in CATALOG.read_text(encoding="utf-8").splitlines(True) if line.strip() != f"opencode/{drop}"]
    path = tmp_path / "catalog_planted.txt"
    path.write_text("".join(kept) + f"opencode/{add}\n", encoding="utf-8", newline="\n")
    return path


def test_catalog_line_names_one_added_and_one_vanished_id(fp, tmp_path):
    planted = _planted_catalog(tmp_path, drop=MEMBERS[-1], add="zephyr-9-free")
    line = fp.catalog_line(POOL_REGISTRY, catalog_text=planted.read_text(encoding="utf-8"))
    assert line == f"free catalog: +zephyr-9-free -{MEMBERS[-1]}", line


def test_catalog_line_is_empty_when_the_catalog_matches_the_registry(fp):
    line = fp.catalog_line(POOL_REGISTRY, catalog_text=CATALOG.read_text(encoding="utf-8"))
    assert line == "", line


def test_catalog_line_reports_an_unreadable_catalog_instead_of_passing(fp, monkeypatch):
    def refuse():
        raise fp.SyncError("opencode is not on PATH")
    monkeypatch.setattr(fp, "_live_catalog", refuse)
    line = fp.catalog_line(POOL_REGISTRY)
    assert line.startswith("free catalog: unreadable"), line


@pytest.mark.parametrize("source", ["startup", "clear"])
def test_session_loader_prints_the_catalog_line(fp, tmp_path, monkeypatch, source):
    planted = _planted_catalog(tmp_path, drop=MEMBERS[-1], add="zephyr-9-free")
    monkeypatch.delenv("CLAUDE_CODE_SIDECAR", raising=False)   # an owner session, whatever shell runs the proof
    monkeypatch.setenv("HARNESS_MODEL_REGISTRY", str(POOL_REGISTRY))
    monkeypatch.setattr(fp, "_live_catalog", lambda: planted.read_text(encoding="utf-8"))
    monkeypatch.setitem(sys.modules, "free_pool", fp)   # the loader's `import free_pool` gets this module, not a fresh one
    sys.path.insert(0, str(HOOKS))
    import session_context_loader as scl
    assert scl.free_catalog_line(ROOT.parent, source) == f"free catalog: +zephyr-9-free -{MEMBERS[-1]}"


@pytest.mark.parametrize("source", ["compact", "resume"])
def test_session_loader_skips_the_live_catalog_off_a_fresh_session(fp, monkeypatch, source):
    """The live catalog call costs seconds; only a fresh session (startup or clear) reads it; `main` gates it to an owner session (test_session_context_loader.py)."""
    def called():
        raise AssertionError("live catalog read")
    monkeypatch.setattr(fp, "_live_catalog", called)
    monkeypatch.setitem(sys.modules, "free_pool", fp)
    sys.path.insert(0, str(HOOKS))
    import session_context_loader as scl
    assert scl.free_catalog_line(ROOT.parent, source) == ""


# ----------------------------------------------------------------- ladder row

def test_ladder_has_a_free_pool_row_that_covers_the_pool(mr):
    text = LADDER.read_text(encoding="utf-8")
    assert re.search(r"^\| free pool \|", text, flags=re.MULTILINE), "no `free pool` row in the ladder"
    data = mr.load(POOL_REGISTRY)
    assert sorted(m["upstreamId"] for m in mr.ladder_rows("free pool", data)) == MEMBERS
