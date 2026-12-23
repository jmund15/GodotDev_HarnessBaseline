"""The pytest pass that runs a picked set of proofs, shared by a local run (`scripts/harness_tests.py`) and the main
check (`scripts/main_check.py`), and the file that names the set to `tests/conftest.py`."""
import os
import sys

from _proof_runner.catalog import TESTS
from _proof_runner.deadline import read_known, recorded_time


def targets_path(run_folder):
    """The file a range pass names its proofs in, one repository path per line."""
    return os.path.join(run_folder, "close_targets.txt")


def write_targets(run_folder, proofs):
    os.makedirs(run_folder, exist_ok=True)
    with open(targets_path(run_folder), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(p + "\n" for p in proofs))


def alone_seconds(claude_dir, proofs):
    """How long `proofs` take one after another, by their recorded times: the most a pass of them waits for machine
    lanes, since past that a run in one process, which takes none, ends sooner. A proof with no record counts as the
    average of the others. None, a wait with no such end, for the full pass (`proofs` None) or when none has a record."""
    known = read_known(claude_dir) if proofs else {}
    times = [seconds for seconds in (recorded_time(path, known) for path in proofs or ()) if seconds]
    return sum(times) / len(times) * len(proofs) if times else None


def pytest_pass(run_folder, workers, proofs=None):
    """(command, junit path) of the pytest pass at `workers` (a count, or `auto`). `proofs` None is the full pass over
    the tests folder; a list is a pass over those proofs, and None comes back when it is empty. It names the folder once
    and the conftest keeps what `targets_path` lists (`--harness-targets`): pytest rescans the folder once per path
    argument, and no command line outgrows the OS limit."""
    if proofs is not None and not proofs:
        return None
    junit = os.path.join(run_folder, "close_parallel.xml")
    targets = ([] if proofs is None else ["--harness-targets=" + targets_path(run_folder)]) + [TESTS]
    return [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "junit_family=xunit1", "-rfE",
            "--continue-on-collection-errors", "--durations=20", "-n", workers, "--junitxml=" + junit, *targets], junit
