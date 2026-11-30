"""Proof for the SessionStart(compact) clear in hooks/_hook_state.py: it drops the skill and
ladder markers and stamps the clear. The client's `invoked_skills` attachment can restore a
skill (tests/test_compaction_state.py proves that read)."""
import importlib.util
import re
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"


@pytest.fixture
def hs(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    spec = importlib.util.spec_from_file_location("hook_state_keep_probe", HOOKS / "_hook_state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _armed(hs, sid, *skills):
    for name in skills:
        hs.mark_skill_in_context(sid, name)
    hs.mark_ladder_slice(sid, ["architect"], digest="ladder-a")
    assert hs.update_json_locked(hs.state_path(sid), lambda s: hs.record_ladder_load(s, "ladder-b", full=True))[0]
    # The single-slot record an older hook writes beside the keyed one: `ladder_loads` reads it as a load.
    legacy = {hs.LADDER_READY_KEY: True, hs.LADDER_SLICE_KEY: ["reviewer"], hs.LADDER_DIGEST_KEY: "ladder-old"}
    assert hs.update_json_locked(hs.state_path(sid), lambda s: s.update(legacy) or True)[0]


def test_a_compaction_clears_every_skill_and_the_ladder_markers(hs):
    _armed(hs, "keep0001", "orchestration", "instruction_quality")
    assert hs.clear_compaction_keys("keep0001") is True
    state = hs.read_json_salvage(hs.state_path("keep0001"))
    assert hs.ladder_loads(state) == {}
    assert not {hs.LADDER_READY_KEY, hs.LADDER_SLICE_KEY, hs.LADDER_DIGEST_KEY} & set(state)
    assert not hs.skill_in_context("keep0001", "orchestration")
    assert not hs.skill_in_context("keep0001", "instruction_quality")


def test_the_clear_stamps_its_time(hs):
    import time
    before = time.time()
    hs.clear_compaction_keys("keep0002")
    stamp = hs.read_json_salvage(hs.state_path("keep0002"))["compacted_at"]
    assert before <= stamp <= time.time()


def test_a_clear_with_nothing_armed_reports_no_change(hs):
    assert hs.clear_compaction_keys("keep0003") is False


def test_a_load_after_the_clear_is_in_context(hs):
    hs.clear_compaction_keys("keep0004")
    hs.mark_skill_in_context("keep0004", "orchestration")
    assert hs.skill_in_context("keep0004", "orchestration")


def _assert_fits_the_reattach_limit(path):
    spec = importlib.util.spec_from_file_location("hook_state_size_probe", HOOKS / "_hook_state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with open(path, encoding="utf-8", newline="") as fh:
        size = len(fh.read())
    assert size <= module.SKILL_REATTACH_CHARS, (
        f"{path.name} is {size} characters, over SKILL_REATTACH_CHARS={module.SKILL_REATTACH_CHARS}: "
        "the client re-attaches it truncated after a compaction, so every dispatch after one needs a re-invoke. "
        "Split by decision moment, never trim: skills/instruction_quality/reference/splitting_a_body.md §Splitting a body.")


def test_the_live_orchestration_skill_fits_the_reattach_limit():
    _assert_fits_the_reattach_limit(HOOKS.parent / "skills" / "orchestration" / "SKILL.md")


def test_an_over_limit_body_fails_and_the_move_it_cites_exists(tmp_path):
    spec = importlib.util.spec_from_file_location("hook_state_cap_probe", HOOKS / "_hook_state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    body = tmp_path / "SKILL.md"
    body.write_text("x" * (module.SKILL_REATTACH_CHARS + 1), encoding="utf-8", newline="")
    with pytest.raises(AssertionError) as raised:
        _assert_fits_the_reattach_limit(body)
    cited = re.search(r"(skills/[A-Za-z0-9_./-]+\.md) §([A-Za-z ]+)\.", str(raised.value))
    assert cited, "a failure cites the file and section that hold the move"
    cited_path = HOOKS.parent / cited.group(1)
    assert cited_path.is_file() and ("## " + cited.group(2)) in cited_path.read_text(encoding="utf-8"), cited.groups()


def test_a_skill_call_and_a_full_read_both_mark_in_context(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.syspath_prepend(str(HOOKS))
    import _hook_state
    import skill_load_marker
    skill_load_marker.process({"tool_name": "Skill", "session_id": "mark0001", "tool_input": {"skill": "orchestration"}})
    assert _hook_state.skill_in_context("mark0001", "orchestration", root=str(HOOKS.parent.parent))
    skill_load_marker.process({"tool_name": "Read", "session_id": "mark0002",
                               "tool_input": {"file_path": str(HOOKS.parent / "skills" / "testing" / "SKILL.md")}})
    assert _hook_state.skill_in_context("mark0002", "testing", root=str(HOOKS.parent.parent))
