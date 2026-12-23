"""Proof for hooks/prototype_containment_guard.py: which prototype files and PROVISIONAL markers a commit may land.
tests/floor/test_floor_commit_msg.py proves that git's commit-msg hook asks it.

    python3 -m pytest .claude/tests/test_prototype_containment_guard.py
"""
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "hooks")]
import _git_fixture as fx  # noqa: E402
import prototype_containment_guard as guard  # noqa: E402
from _hook_call import copy_repo  # noqa: E402

SCENE, OTHER = "prototypes/planted/scene.tscn", "prototypes/planted/other.tscn"
MARKED = {"Game/Planted.cs": "// PROVISIONAL(planted-slug)\nclass Planted {}\n"}
REGISTRY = "| planted | why | %s |\n| planted-slug | why | active |\n"


def write(repo, files):
    for rel, text in files.items():
        path = Path(repo, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def seed(repo):
    fx.init_repo(repo)
    write(repo, {"README.md": "seed\n"})
    fx.commit_all(repo, "seed")


@pytest.fixture
def repo(tmp_path):
    copy_repo(fx.built("prototype_containment_guard.seed", seed), tmp_path / "repo")
    return tmp_path / "repo"


def stage(repo, files):
    write(repo, files)
    fx.git(repo, "add", "-A")
    return guard.judge(str(repo)) or ""


def test_one_commit_breaking_both_rules_is_refused_naming_both(repo):
    why = stage(repo, {SCENE: "[gd_scene]\n", **MARKED})
    assert SCENE in why and "planted-slug" in why


@pytest.mark.parametrize("broken, still", [("_containment", "planted-slug"), ("_totality", SCENE)])
def test_a_fault_in_one_check_leaves_the_other_and_is_named(repo, monkeypatch, capsys, broken, still):
    def boom(_paths, _repo):
        raise RuntimeError("planted")
    boom.__name__ = broken
    monkeypatch.setattr(guard, broken, boom)
    assert still in stage(repo, {SCENE: "[gd_scene]\n", **MARKED})
    assert broken in capsys.readouterr().err


@pytest.mark.parametrize("status, allowed", [("active", True), ("absorbed", False), ("absorbd", False)])
def test_a_prototype_lands_only_with_a_shipping_registry_row(repo, status, allowed):
    why = stage(repo, {SCENE: "[gd_scene]\n", guard.REGISTRY_PATH: REGISTRY % status, **MARKED})
    assert (why == "") == allowed, why


def test_a_prototype_branch_takes_everything_and_notes_the_rest(repo, capsys):
    fx.git(repo, "checkout", "-q", "-b", "prototype/planted")
    assert stage(repo, {SCENE: "[gd_scene]\n", "Game/Fix.cs": "class Fix {}\n"}) == ""
    said = capsys.readouterr().err
    assert "Game/Fix.cs" in said and SCENE not in said


def test_only_a_file_the_index_still_holds_is_judged(repo):
    stage(repo, {SCENE: "[gd_scene]\n", OTHER: "[gd_scene]\n"})
    fx.commit_all(repo, "plant")
    fx.git(repo, "rm", "-q", SCENE)
    assert not guard.judge(str(repo))
    assert OTHER in stage(repo, {OTHER: "[gd_scene]\n; edited\n"})
    os.remove(repo / OTHER)
    why = guard.judge(str(repo))
    assert OTHER in why and SCENE not in why


def test_an_ordinary_commit_passes(repo):
    assert stage(repo, {"README.md": "more\n"}) == ""


def test_a_registry_row_outside_the_commit_registers_nothing(repo):
    stage(repo, {SCENE: "[gd_scene]\n"})
    write(repo, {guard.REGISTRY_PATH: REGISTRY % "active"})
    assert SCENE in (guard.judge(str(repo)) or "")
