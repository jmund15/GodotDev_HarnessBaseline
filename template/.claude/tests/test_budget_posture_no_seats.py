"""Proof that hooks/budget_posture.py is the host pace line alone, whatever seats a machine has.

The hook reports the Anthropic host plan's windows and nothing from the provider roster: no
provider row, seat warning, free-pool count, warm or lean offer. Provider rows live at dispatch
(`for-role`, the fan-out preflight). With a registry that names external transports the line is
the same single pace line.

    python3 -m pytest -q .claude/tests/test_budget_posture_no_seats.py
"""
import json
import os
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "budget_posture.py")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))

SHIPPED_REGISTRY = os.path.join(HERE, "..", "reference", "external_models.json")
FORBIDDEN = ("codex", "warming", "UNIDENTIFIED", "another plan", "spend: lean available",
             "lane", "room ")


def planted_probe(tmp_path, registry):
    """A copy of `registry` whose host probe marks `probed` and fails, so no case reaches the real usage endpoint.
    An absent registry stays absent."""
    if not os.path.exists(registry):
        return registry
    with open(registry, encoding="utf-8") as fh:
        data = json.load(fh)
    mark = "import sys; open(sys.argv[1], 'w').close(); sys.exit(1)"
    data["transports"]["anthropic"]["capacityProbe"] = {
        "command": "python3", "args": ["-c", mark, str(tmp_path / "probed")], "kind": "quota", "timeoutSeconds": 20}
    copy = tmp_path / "registry.json"
    copy.write_text(json.dumps(data), encoding="utf-8")
    return copy


def run_hook(tmp_path, used, registry, cache=None):
    tmp = tmp_path / "tmp"
    state = tmp_path / "state"
    tmp.mkdir()
    state.mkdir()
    now = time.time()
    (tmp / "cc-cachestat-bps00001.json").write_text(json.dumps({"rate_limits": {
        "captured_at": now,
        "seven_day": {"used_percentage": used, "resets_at": now + 7 * 24 * 3600 / 2},
        "five_hour": {"used_percentage": used, "resets_at": now + 5 * 3600 / 2}}}), encoding="utf-8")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=str(state), CLAUDE_PROJECT_DIR=str(tmp_path), TMP=str(tmp),
               TEMP=str(tmp), TMPDIR=str(tmp), PYTHONIOENCODING="utf-8",
               PROVIDER_CAPACITY_CACHE=str(cache or (tmp / "pc.json")), HARNESS_USAGE_SAMPLES=str(tmp / "s.jsonl"),
               HARNESS_MODEL_REGISTRY=str(planted_probe(tmp_path, registry)))
    for key in ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_TRANSPORT", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR"):
        env.pop(key, None)
    done = subprocess.run([sys.executable, HOOK], input=json.dumps({"session_id": "bps00001", "prompt": "next"}),
                          capture_output=True, text=True, env=env, cwd=str(tmp_path), encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.parametrize("used, band", [(40, "Surplus"), (100, "Exhausted")])
def test_every_machine_gets_the_host_plan_pace_line_alone(tmp_path, used, band):
    out = run_hook(tmp_path, used, SHIPPED_REGISTRY)
    assert (tmp_path / "probed").exists() == (used == 100), "a spent capture's live read runs the planted probe"
    assert out.startswith("[budget-posture] anthropic (this session")
    assert "7d %s: %d%% used" % (band, used) in out and "5h %s: %d%% used" % (band, used) in out
    for provider_text in FORBIDDEN:
        assert provider_text not in out, out


def test_no_registry_still_states_the_host_plan(tmp_path):
    out = run_hook(tmp_path, 40, tmp_path / "absent.json")
    assert out.startswith("[budget-posture] anthropic (this session): 7d Surplus: 40% used"), out
    assert "codex" not in out and "warming" not in out


def test_an_unreadable_provider_cache_leaves_the_pace_line_intact(tmp_path):
    folder = tmp_path / "a_directory"
    folder.mkdir()
    out = run_hook(tmp_path, 40, SHIPPED_REGISTRY, cache=folder)
    assert out.startswith("[budget-posture] anthropic (this session): 7d Surplus: 40% used"), out
    assert not os.path.exists(str(folder / "probe"))
