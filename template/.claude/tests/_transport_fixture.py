"""Pin the transport a guard proof runs under.

Every hook that reads `_session_transport` resolves from the ENVIRONMENT. A proof that inherits the
developer's environment therefore asserts against whatever seat they happen to be on: the same file
passes on an Anthropic seat and fails on a codex one, where `sonnet` is denied by the VOCABULARY
rule before the rule under test is ever reached. Measured 2026-09-08 — a codex session running
`test_workflow_provider_guard_effort.py` failed `sonnet·medium ... != deny`, which is the guard
behaving correctly and the proof asserting a host assumption it never declared.

Not named `test_*.py` / `*_test.py` on purpose: `harness_tests.py` discovers by those patterns, and
a helper that runs as a proof reports a pass for having no cases.

    from _transport_fixture import hook_env
    subprocess.run([sys.executable, HOOK], env=hook_env(), ...)          # anthropic seat
    subprocess.run([sys.executable, HOOK], env=hook_env("codex"), ...)   # provider seat
"""
import atexit
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
_CAPACITY_CACHE = None


def _available_capacity_cache():
    """Plant one fresh `available` reading per probed transport, once per process.

    Native-dispatch guards consult live provider capacity. A proof that reaches that probe
    asserts the host's network, quota and credentials, so a fresh checkout or CI runner denies
    with "network capacity check failed" before the rule under test runs.
    """
    global _CAPACITY_CACHE
    if _CAPACITY_CACHE:
        return _CAPACITY_CACHE
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
    import model_registry
    from _capacity_fixtures import write_capacity_cache
    folder = tempfile.mkdtemp(prefix="transport_fixture_")
    atexit.register(shutil.rmtree, folder, True)
    _CAPACITY_CACHE = write_capacity_cache(os.path.join(folder, "provider_capacity.json"), model_registry.load())
    return _CAPACITY_CACHE


# The `since` a planted transport status carries. Named here so a reader never reads a fixture
# value as a recorded observation.
FIXTURE_SINCE = "2020-01-01"


def available_transport(folder, transport):
    """Path to a copy of the live registry with `transport` forced `available`.

    A proof whose fixture job rides a transport the live roster has retired would otherwise deny
    that job for a reason the case does not test. `folder` is a directory the caller owns.
    """
    with open(os.path.join(os.path.dirname(HERE), "reference", "external_models.json"),
              encoding="utf-8") as fh:
        registry = json.load(fh)
    registry["transports"][transport]["status"] = {"state": "available", "since": FIXTURE_SINCE,
                                                   "reason": "fixture"}
    path = os.path.join(folder, "planted_registry.json")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(registry, fh)
    return path


_WORKSTATION_PROFILE = None


def _planted_workstation_profile():
    """A machine profile that records every plugin root this machine lacks, once per process.

    A hook that asks a configured plugin for its state reports a lost check when the root is missing and
    unrecorded. A proof that inherits the machine's profile asserts whether its setup ran, not the hook.
    """
    global _WORKSTATION_PROFILE
    if _WORKSTATION_PROFILE:
        return _WORKSTATION_PROFILE
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
    import adaptation
    folder = tempfile.mkdtemp(prefix="transport_profile_")
    atexit.register(shutil.rmtree, folder, True)
    path = os.path.join(folder, "workstation_profile.json")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"absent_plugin_roots": [str(root) for root in adaptation.plugin_roots(os.path.dirname(HERE)).values()]}, fh)
    _WORKSTATION_PROFILE = path
    return path


_MCP_WORKDIR = None


def planted_mcp_workdir():
    """A directory whose `.mcp.json` registers every server a profile shape names, once per process.

    Profile resolution refuses a server the config does not define. A proof that inherits the
    developer's `~/.claude.json` finds the project servers there; a fresh checkout or CI runner
    has none and raises before the rule under test runs. `SC_WORKDIR` points the registration
    walk at this directory.
    """
    global _MCP_WORKDIR
    if _MCP_WORKDIR:
        return _MCP_WORKDIR
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
    import tool_profiles
    names = sorted({name for row in tool_profiles.load_table()["kinds"].values()
                    for name in row["mcpServers"]})
    folder = tempfile.mkdtemp(prefix="transport_mcp_")
    atexit.register(shutil.rmtree, folder, True)
    with open(os.path.join(folder, ".mcp.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"mcpServers": {name: {"command": "true"} for name in names}}, fh)
    _MCP_WORKDIR = folder
    return folder


def hook_env(transport="anthropic", **extra):
    """A child environment whose seat is `transport`, whatever seat the caller runs on.

    Clears BOTH signals first. `resolve()` prefers `CLAUDE_CODE_TRANSPORT` and falls back to
    matching `ANTHROPIC_BASE_URL`'s host, so leaving the URL behind lets the developer's proxy
    decide the seat on any run where the explicit name is absent. Provider capacity reads a
    planted `available` cache unless the caller passes its own `PROVIDER_CAPACITY_CACHE`.
    """
    env = dict(os.environ)
    env.pop("CLAUDE_CODE_TRANSPORT", None)
    env.pop("ANTHROPIC_BASE_URL", None)
    env["PYTHONIOENCODING"] = "utf-8"
    if transport:
        env["CLAUDE_CODE_TRANSPORT"] = transport
    if "PROVIDER_CAPACITY_CACHE" not in extra:
        env["PROVIDER_CAPACITY_CACHE"] = _available_capacity_cache()
    if "SC_WORKDIR" not in extra:
        env["SC_WORKDIR"] = planted_mcp_workdir()
    if "WORKSTATION_PROFILE_PATH" not in extra:
        env["WORKSTATION_PROFILE_PATH"] = _planted_workstation_profile()
    env.update(extra)
    return env
