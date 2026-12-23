"""Proof for tools/launch_checks.py: what every sidecar launch is refused for, whatever shell text typed it.

The plan, price and endpoint gates are tools/job_runner.py's and proven in test_job_runner.py. State lives under the case's own temp root (`HARNESS_HOOK_STATE_DIR`)."""
import json
import os
import shlex
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CLAUDE = HERE.parent
sys.path[:0] = [str(CLAUDE / "tools"), str(CLAUDE / "hooks"), str(HERE)]

import _hook_call  # noqa: E402
import _hook_state  # noqa: E402
import _launch_world  # noqa: E402
import launch_checks
import review_panel  # noqa: E402  # noqa: E402
import job_state  # noqa: E402

SID = "lch00001"
LAUNCHER = str(CLAUDE / "scripts" / "anthropic_sidecar.sh")
BASE = ["-m", "goexec", "-f", "brief.md", "-l", "job-a"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A planted project whose session holds no doctrine."""
    for key in list(os.environ):
        if key.startswith(("CLAUDE_CODE_SIDECAR", "SIDECAR_")):
            monkeypatch.delenv(key)
    registry, _data = _launch_world.plant(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    for key, value in (("HARNESS_HOOK_STATE_DIR", state), ("CLAUDE_PROJECT_DIR", tmp_path),
                       ("CLAUDE_PROJECTS_ROOT", tmp_path / "projects"), ("HARNESS_MODEL_REGISTRY", registry),
                       ("CLAUDE_CODE_SESSION_ID", SID)):
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(launch_checks, "ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "brief.md").write_text("review\n", encoding="utf-8")
    planted = types.SimpleNamespace(root=tmp_path)
    return planted


def arm(world, skill=True, ladder=True, session=SID):
    _hook_call.arm_doctrine(session, os.environ["HARNESS_HOOK_STATE_DIR"], root=str(world.root), skill=skill,
                            ladder=ladder)


def launch(capsys, *extra, argv=None):
    """One direct launch's checks, over the values the launch named by these flags (the runner parses them)."""
    args = list(argv if argv is not None else BASE) + list(extra)
    named = dict(zip(args[::2], args[1::2]))
    code = launch_checks.launcher_launch(shlex.join(["bash", LAUNCHER, *args]), named.get("-m"), named.get("-G"),
                                         named.get("-Q"), named.get("-l"), named.get("-R"),
                                         named.get("-Y", "").split(",")[0] == "owner")
    return code, capsys.readouterr().err


def test_a_launch_without_doctrine_is_refused_and_names_both_reads(world, capsys):
    code, err = launch(capsys)
    assert code == 2 and 'Skill(skill="orchestration")' in err and "model_ladder_evidence.md" in err


@pytest.mark.parametrize("skill,ladder,named", [(False, True, 'Skill(skill="orchestration")'),
                                                (True, False, "for-role executor")])
def test_each_missing_half_of_the_doctrine_refuses(world, capsys, skill, ladder, named):
    arm(world, skill=skill, ladder=ladder)
    code, err = launch(capsys, "-G", "author")
    assert code == 2 and named in err


def test_the_full_doctrine_admits(world, capsys):
    arm(world)
    assert launch(capsys, "-G", "author")[0] == 0


@pytest.mark.parametrize("tiers,kind,code", [(["fanout"], "scout", 0), (["architect"], "scout", 2),
                                             (["fanout"], None, 2)],
                         ids=["slice of the launch's tier", "slice of another tier", "no tier needs the full ladder"])
def test_a_ladder_slice_admits_only_its_tier(world, capsys, tiers, kind, code):
    arm(world, ladder=False)
    assert _hook_state.mark_ladder_slice(SID, tiers)
    assert launch(capsys, *(["-G", kind] if kind else []))[0] == code


def test_a_delegates_skill_load_never_credits_the_main_threads_launch(world, capsys):
    arm(world, skill=False)
    _hook_state.mark_skill_in_context(SID, "orchestration", agent_id="a0000000000000001")
    code, err = launch(capsys, "-G", "author")
    assert code == 2 and 'Skill(skill="orchestration")' in err


def test_a_session_is_judged_on_its_own_loads(world, capsys, monkeypatch):
    arm(world)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "lch00002")
    assert launch(capsys, "-G", "author")[0] == 2


def test_a_pin_outside_its_tier_is_refused_and_an_owner_pick_is_not(world, capsys):
    arm(world)
    argv = ["-m", "gofanonly", "-f", "brief.md", "-l", "job-a", "-G", "author", "-Q", "architect"]
    code, err = launch(capsys, argv=argv)
    assert code == 2 and "`job-a`" in err and "architect" in err
    code, err = launch(capsys, "-Y", "owner", argv=argv)
    assert code == 0 and "pick: owner" in err


def test_a_launch_the_table_cannot_track_is_refused(world, capsys):
    arm(world)
    code, err = launch(capsys, argv=["-m", "hostexec", "-f", "brief.md", "-G", "author"])
    assert code == 2 and "-R" in err


def test_a_launch_its_owner_tracks_meets_tier_fit_only(world, capsys, monkeypatch):
    monkeypatch.setenv("SIDECAR_DISPATCH_OWNER", "bench")
    assert launch(capsys, "-G", "author")[0] == 0
    assert launch(capsys, argv=["-m", "gofanonly", "-G", "author", "-Q", "architect"])[0] == 2


def write_inventory(world, record, session=SID, process=None, fanout="fan-1"):
    (world.root / "fanout-fan-1.inventory.json").write_text(json.dumps({
        "fanoutId": fanout, "parentSessionId": session, "fanoutProcess": process or job_state.process_line(),
        "jobs": [{"label": "wl-a", "recordPath": os.path.abspath(record)}]}), encoding="utf-8")


def test_only_a_recorded_admission_skips_the_fanout_jobs_checks(world, capsys, monkeypatch):
    """A queued job of a live fan-out this session admitted passed these checks at the fan-out call. The environment
    alone proves nothing."""
    record = world.root / "wl-a.record.json"

    def admit(job=record, **row):
        write_inventory(world, job, **row)

    def run():
        return launch(capsys, "-G", "author", "-R", str(record))[0]

    monkeypatch.setenv("SIDECAR_FANOUT_ID", "fan-1")
    assert run() == 2
    admit()
    assert run() == 0
    for wrong in (dict(session="other001"), dict(fanout="fan-2"), dict(job=world.root / "wl-b.record.json"),
                  dict(process="2020-01-01T00:00:00Z winpid=99999999 pid=99999999")):
        admit(**wrong)
        assert run() == 2, wrong
    admit()
    monkeypatch.delenv("SIDECAR_FANOUT_ID")
    assert run() == 2


def jobs_file(world, **job):
    row = dict({"label": "audit", "alias": "gofanonly", "promptFile": "brief.md", "kind": "scout"}, **job)
    (world.root / "jobs.json").write_text(json.dumps([row]), encoding="utf-8")
    return ["jobs.json", "--out-dir", "out"]


def test_a_fanout_call_without_doctrine_is_refused_and_carries_the_slice(world):
    argv = jobs_file(world)
    refusal = launch_checks.fanout_doctrine_refusal(argv, world.root)
    assert refusal and 'Skill(skill="orchestration")' in refusal
    arm(world)
    assert launch_checks.fanout_doctrine_refusal(argv, world.root) is None


@pytest.mark.parametrize("job,extra,refused", [
    ({"tier": "architect"}, [], True),
    ({"tier": "architect", "pick": "owner"}, [], False),
    ({}, [], False),
    ({}, ["--fold-alias", "gofanonly", "--fold-effort", "high", "--fold-subject", "plan.md"], True),
], ids=["listed pin outside its tier", "owner pick", "in tier", "fold author outside its tier"])
def test_fanout_fit_reads_every_listed_row_and_fold_author(world, job, extra, refused):
    refusal = launch_checks.fanout_fit_refusal(jobs_file(world, **job) + extra, world.root,
                                               run=review_panel.Panel() if extra else None)
    assert bool(refusal) == refused, refusal


def test_a_fold_author_needs_its_tiers_doctrine_beside_the_survey_seats(world):
    arm(world, ladder=False)
    assert _hook_state.mark_ladder_slice(SID, ["fanout"])
    argv = jobs_file(world)
    assert launch_checks.fanout_doctrine_refusal(argv, world.root) is None
    fold = ["--fold-alias", "goexec", "--fold-effort", "high", "--fold-subject", "plan.md"]
    assert launch_checks.fanout_doctrine_refusal(argv + fold, world.root, run=review_panel.Panel())
