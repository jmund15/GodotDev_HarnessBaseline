"""A session cut from real artifacts: the 2026-10-18 fan-outs of session 00000000 (inventories, trimmed records and a
stopped run's empty record), rebuilt under a temp root.

`materialize(root)` writes the out dirs under `<root>/.claude/scratch/`, the session's index lines and the stopped run's
journal by the launcher's own code under `<root>/state`, which it makes this process's hook state, and returns the
session path. Every real repo path in the fixtures is rewritten to `root`."""
import json
import os
import shutil
import sys
import unittest.mock
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import job_runner  # noqa: E402
import job_state  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "om_session_pending")
SESSION_ID = "00000000-0000-4000-8000-000000000117"
REAL_REPO = "C:/Users/dev/proj"
OUT_DIRS = {"run2": ("codify_00000000_run2",), "exec": ("codify_00000000_exec",),
            "exec_out": ("laneb", "parts", "exec_out")}
GATEFIX_LAUNCH = "2109d988-73f6-4f6d-87a5-781ad8d7e51a"


def _swap(value, root):
    if isinstance(value, str):
        swapped = (value.replace(REAL_REPO, root.replace("\\", "/"))
                   .replace(REAL_REPO.replace("/", "\\"), root))
        if os.sep == "/" and swapped != value and swapped.startswith(root):
            # A recorded Windows path (`<repo>\.claude\...`) must open on a POSIX host.
            swapped = swapped.replace("\\", "/")
        return swapped
    if isinstance(value, list):
        return [_swap(v, root) for v in value]
    if isinstance(value, dict):
        return {k: _swap(v, root) for k, v in value.items()}
    return value


def out_dir(root, name):
    return os.path.join(root, ".claude", "scratch", *OUT_DIRS[name])


def record_path(root, name, label):
    return os.path.join(out_dir(root, name), label + ".record.json")


def gatefix(root):
    """The journal writer of the stopped run."""
    return job_runner.Files(SimpleNamespace(record=record_path(root, "exec_out", "exec-gatefix"), label="exec-gatefix",
                                            launch_id=GATEFIX_LAUNCH, parent_session=SESSION_ID))


def start_gatefix(root, pid):
    gatefix(root).started(pid)


def materialize(root):
    for name in OUT_DIRS:
        target = out_dir(root, name)
        os.makedirs(target)
        for entry in sorted(os.listdir(os.path.join(FIXTURES, name))):
            source = os.path.join(FIXTURES, name, entry)
            if entry.endswith(".json") and os.path.getsize(source):
                with open(source, encoding="utf-8") as fh:
                    data = _swap(json.load(fh), root)
                with open(os.path.join(target, entry), "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(data, fh)
            else:
                shutil.copyfile(source, os.path.join(target, entry))
    os.environ["HARNESS_HOOK_STATE_DIR"] = os.path.join(root, "state")
    with unittest.mock.patch.object(job_state.time, "time", lambda: 1.0):  # every line is older than its record
        for name in OUT_DIRS:
            for path in job_state.inventories(out_dir(root, name)):
                with open(path, encoding="utf-8") as fh:
                    for job in json.load(fh)["jobs"]:
                        job_state.open_run(SESSION_ID, job["launchId"], job["recordPath"], label=job["label"])
    start_gatefix(root, 99999999)
    open(os.path.join(root, SESSION_ID + ".jsonl"), "w").close()
    session = os.path.join(root, SESSION_ID)
    os.makedirs(os.path.join(session, "workflows"))
    return session
