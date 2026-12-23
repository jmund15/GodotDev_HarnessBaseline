"""Fixtures for the launcher and sidecar proofs: Git Bash, stub CLIs on PATH, a planted capacity cache.

Every path a proof writes lives under its own temp root; no call reaches the network or a paid provider.
"""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

GIT_BASH = (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe")


def bash_exe():
    if os.name == "nt":
        for candidate in GIT_BASH:
            if os.path.isfile(candidate):
                return candidate
    return "bash"


def write_stub(path, body):
    """An executable shell stub that runs `body` after its shebang."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8", newline="\n")
    os.chmod(path, 0o755)
    return path


def planted_reading(transport, cost_model, now=None):
    """A fresh, valid capacity reading the launcher gate accepts without a live probe."""
    now = now or datetime.now(timezone.utc)
    reading = {
        "schemaVersion": 1, "transport": transport, "costModel": cost_model, "sourceKind": "live",
        "observedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "available", "error": None,
        "liveFailure": None,
    }
    if cost_model == "plan-quota":
        reset = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        reading["quota"] = {
            "windows": [{"name": "five-hour", "usedPercent": 10, "band": "On pace", "pressure": 0.2,
                         "runoutRatio": None, "resetsAt": reset}],
            "dispatchBand": "On pace", "routingBand": "On pace", "bindingWindow": "five-hour",
            "routingWindow": "five-hour", "credits": None,
        }
        reading["balance"] = None
    else:
        reading["quota"] = None
        reading["balance"] = {"amount": 50.0, "currency": "USD"}
    return reading


def run_bash(script, cwd, env, args=(), stdin=None):
    """Run a shell script under Git Bash with the proof's environment; text output."""
    return subprocess.run([bash_exe(), str(script), *args], cwd=str(cwd), env=env, input=stdin,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


HOST_PREFIXES = ("CLAUDE", "ANTHROPIC", "SC_", "SIDECAR", "DEEPSEEK", "OPENCODE", "CODEX", "PROVIDER_CAPACITY")


def launch_env(temp_root, path_dirs=(), **extra):
    """The environment for a launcher: HOME, temp and cache all under `temp_root`, stubs first on PATH.
    The host's launcher variables are dropped, so a session's own plan cannot steer the launch.
    The memory floors are zero, so the machine's free memory cannot refuse it: test_launch_memory.py
    owns the admission proof."""
    home = Path(temp_root) / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(HOST_PREFIXES)}
    env.update({
        "HOME": home.as_posix(), "USERPROFILE": str(home), "TEMP": str(temp_root), "TMPDIR": str(temp_root),
        "PATH": os.pathsep.join([str(p) for p in path_dirs] + [os.environ.get("PATH", "")]),
        "LAUNCH_MIN_COMMIT_GIB": "0", "LAUNCH_MIN_PHYSICAL_GIB": "0",
    })
    env.update(extra)
    return env


def write_cache(path, transport, reading):
    """The capacity cache: {transport: reading}, the shape provider_capacity.py reads."""
    Path(path).write_text(json.dumps({transport: reading}), encoding="utf-8", newline="\n")
    return path


def transport_cost_model(root, plan):
    with open(Path(root) / ".claude" / "reference" / "external_models.json", encoding="utf-8") as fh:
        return json.load(fh)["transports"][plan]["costModel"]
