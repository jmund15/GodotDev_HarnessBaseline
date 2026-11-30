"""`floor_time.py measure`: one run fixture for a whole revision list."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import floor_replay  # noqa: E402
from test_floor_replay import planted_time_tree  # noqa: E402


def test_timing_takes_one_run_start_index_snapshot_for_every_revision(tmp_path, monkeypatch, capsys):
    """`floor_time.py measure` builds the one run fixture a judge run builds for its whole revision list: every
    revision reads the index snapshot taken when the run started, never a fresh one per revision that a staging
    change could move between them, and each revision still prints its own progress and row."""
    import floor_time
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)
    (repo / "checkout.txt").write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    monkeypatch.setattr(floor_replay, "harness_root", lambda: str(repo))
    monkeypatch.setenv("FLOOR_TIME_SENTINEL", str(tmp_path / "sentinel.txt"))
    monkeypatch.setenv("FLOOR_TIME_LATE", str(tmp_path / "late.flag"))
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(json.dumps({"command": "git status", "cwd": str(repo)}) + "\n", encoding="utf-8")
    monkeypatch.setattr(floor_replay, "revision_tree",
                        lambda root, rev: planted_time_tree(tmp_path / ("tree-" + rev) / ".claude"))
    snapshots = []
    real = floor_replay.index_snapshot
    monkeypatch.setattr(floor_replay, "index_snapshot",
                        lambda template, root: snapshots.append(template) or real(template, root))
    floor_time.measure(str(repo), str(corpus), ["rev1", "rev2"])
    assert len(snapshots) == 1
    out = capsys.readouterr().out
    assert "timing rev1" in out and "timing rev2" in out
    assert not (tmp_path / "tree-rev1").exists() and not (tmp_path / "tree-rev2").exists()
