"""A fixture repo is copied while its template's git may still be writing: `git commit` spawns `git maintenance run
--auto` detached, which writes `.git/objects/maintenance.lock` and packs, and a `copytree` racing it fails with
`shutil.Error` (seen on the first Ubuntu CI run). `conftest.py` turns that work off for every git a test spawns, and
the fixture helpers keep it: they drop only the repo-local variables that name a repository, never the config list."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _baseline_fixture  # noqa: E402
import _git_fixture  # noqa: E402


def _config(key, cwd):
    return subprocess.run(["git", "config", "--get", key], cwd=cwd, capture_output=True, text=True).stdout.strip()


def test_background_git_work_is_off_for_every_spawned_git(tmp_path):
    assert (_config("gc.auto", tmp_path), _config("maintenance.auto", tmp_path)) == ("0", "false")


def test_the_fixture_helpers_keep_the_config_that_turns_it_off(tmp_path):
    helper = _git_fixture.git(tmp_path, "config", "--get", "maintenance.auto").decode().strip()
    engine = subprocess.run(["git", "config", "--get", "maintenance.auto"], cwd=tmp_path, capture_output=True,
                            text=True, env=_baseline_fixture.env(tmp_path)).stdout.strip()
    assert (helper, engine) == ("false", "false"), (helper, engine)
