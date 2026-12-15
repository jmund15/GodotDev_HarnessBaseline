#!/usr/bin/env python3
"""Proof that harness_tests.py runs every proof with the environment a clean runner has.

A proof that reads the ambient environment (HOME, the global git config, a `CLAUDE_*` variable, the live
stores under `~/.claude`) without declaring it is green in a session and red on the land runner. Every run,
local or land, gives each proof a home under its own temp root, no global or system git config, and no
`CLAUDE_*` variable but the declared ones, so such a read goes red at the writer's own run, and a local pass
answers the land's run of the same inputs.

Run: python3 .claude/tests/test_harness_tests_runner_env.py
"""
import importlib.util
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "scripts", "harness_tests.py")
spec = importlib.util.spec_from_file_location("ht", MOD)
ht = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ht)

PROBE = r'''
import json, os, subprocess, sys
temp = os.environ["TMP"]
out = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
                                      "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "CLAUDE_PROJECT_DIR",
                                      "CLAUDE_PLANTED_AMBIENT", "HARNESS_CALLER_HOME", "HARNESS_CORE_ROOT", "TMP")}
out["temp"] = temp
out["expanduser"] = os.path.expanduser("~")
out["claude_names"] = sorted(k for k in os.environ if k.startswith("CLAUDE_"))
git = subprocess.run(["git", "config", "--global", "--list"], capture_output=True, text=True)
out["global_git"] = git.stdout
out["fscache"] = subprocess.run(["git", "config", "--get", "core.fscache"], capture_output=True, text=True).stdout.strip()
out["autocrlf"] = subprocess.run(["git", "config", "--get", "core.autocrlf"], capture_output=True, text=True).stdout.strip()
out["maint"] = subprocess.run(["git", "config", "--get", "maintenance.auto"], capture_output=True, text=True).stdout.strip()
if os.name == "nt":
    # The Win32 standard handle the proof's own spawns inherit: -1 is INVALID_HANDLE_VALUE, 0 is NULL.
    import ctypes
    out["stdin_handle"] = ctypes.windll.kernel32.GetStdHandle(-10)
    # Windows PowerShell 5.1 builds the folder its module cache goes to from USERPROFILE; where that has no
    # AppData\\Local it returns '' and the cache lands in the spawn's cwd (a checkout's root).
    out["ps_local"] = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "[Environment]::GetFolderPath('LocalApplicationData')"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
print("PROBE" + json.dumps(out))
'''


def probe_env(planted, root=None):
    """The environment the probe saw, read from the file it prints through (stdout of a pass is dropped)."""
    tmp = tempfile.mkdtemp(prefix="ht_renv_")
    report = os.path.join(tmp, "report.json")
    proof = os.path.join(tmp, "test_env_probe.py")
    body = PROBE.replace('print("PROBE" + json.dumps(out))', "open(%r, 'w').write(json.dumps(out))" % report)
    with open(proof, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(body)
    saved = {k: os.environ.get(k) for k in planted}
    os.environ.update(planted)
    try:
        status, _seconds, detail = ht.run_proof(proof, root=root)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    if status != "pass" or not os.path.isfile(report):
        return None, status + ": " + detail
    with open(report, encoding="utf-8") as fh:
        return json.load(fh), ""


def inside(path, root):
    return os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(root)) + os.sep)


failures = []


def check(label, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + label)
    if not ok:
        failures.append(label)
        if detail:
            print("     " + str(detail))


def same_path(a, b):
    return a is not None and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def core_root_checks():
    # The caller carries an inherited HARNESS_CORE_ROOT naming some other core; the runner overwrites it per proof.
    core = tempfile.mkdtemp(prefix="ht_core_")
    os.makedirs(os.path.join(core, ".claude", "tools"))
    open(os.path.join(core, ".claude", "tools", "adaptation.py"), "w").close()
    bare = tempfile.mkdtemp(prefix="ht_bare_")
    inherited = {"HARNESS_CORE_ROOT": os.path.join(tempfile.gettempdir(), "ht_other_core")}
    on, why = probe_env(inherited, root=core)
    check("a proof run in a checkout with a core sees that checkout in HARNESS_CORE_ROOT",
          on is not None and same_path(on["HARNESS_CORE_ROOT"], core), why or (on or {}).get("HARNESS_CORE_ROOT"))
    on, why = probe_env(inherited, root=bare)
    check("a root holding no core falls back to the runner's checkout in HARNESS_CORE_ROOT",
          on is not None and same_path(on["HARNESS_CORE_ROOT"], ht.REPO_ROOT), why or (on or {}).get("HARNESS_CORE_ROOT"))


def stdin_handle_checks():
    """A runner started with no usable stdin (a backgrounded shell gives it INVALID_HANDLE_VALUE) must still run
    a proof: a child spawned with its stdout redirected and stdin unnamed hands that invalid handle to
    `CreateProcess`, which refuses it with WinError 6, and the proof never starts. The runner gives each proof a
    usable stdin of its own."""
    if os.name != "nt":
        return
    import ctypes
    kernel = ctypes.windll.kernel32
    saved = kernel.GetStdHandle(-10)  # STD_INPUT_HANDLE
    kernel.SetStdHandle(-10, ctypes.c_void_p(-1))
    try:
        on, why = probe_env({})
    finally:
        kernel.SetStdHandle(-10, ctypes.c_void_p(saved))
    check("a proof runs from a runner whose own stdin handle is invalid", on is not None, why)
    check("the proof's stdin is a handle of its own, never the runner's invalid one",
          on is not None and on.get("stdin_handle") not in (None, 0, -1), (on or {}).get("stdin_handle"))


def main():
    stdin_handle_checks()
    core_root_checks()
    # The caller is a session: it carries an ambient CLAUDE_* name and no runner flag. The run is clean anyway.
    planted = {"CLAUDE_PLANTED_AMBIENT": "1", "CLAUDE_PROJECT_DIR": HERE}
    saved_flag = os.environ.pop("HARNESS_RUNNER_ENV", None)
    try:
        on, why = probe_env(planted)
    finally:
        if saved_flag is not None:
            os.environ["HARNESS_RUNNER_ENV"] = saved_flag
    check("a probe proof runs", on is not None, why)
    if on is None:
        return 1
    temp = on["temp"]
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        check("%s sits under the proof's temp root" % name, bool(on[name]) and inside(on[name], temp), on[name])
    check("`~` expands inside the temp root", inside(on["expanduser"], temp), on["expanduser"])
    if os.name == "nt":
        check("Windows PowerShell's per-user folder resolves inside the temp root, so its module cache never lands in a cwd",
              bool(on.get("ps_local")) and inside(on["ps_local"], temp), on.get("ps_local"))
    # A proof whose subject is the machine's own live state (its session registry beside the real process table)
    # reads the caller's home by this declared name, never by `~`.
    check("the caller's own home stays readable as HARNESS_CALLER_HOME",
          on.get("HARNESS_CALLER_HOME") == os.path.expanduser("~"), on.get("HARNESS_CALLER_HOME"))
    check("the system git config is off", on["GIT_CONFIG_NOSYSTEM"] == "1", on["GIT_CONFIG_NOSYSTEM"])
    check("git reads no global config", on["global_git"].strip() == "", on["global_git"])
    # Git for Windows' file-system cache is speed only: without it each git call in a proof runs several times
    # slower than the runner's own git does, while the system config's behaviour settings stay off.
    if os.name == "nt":
        check("git keeps its file-system cache on Windows", on["fscache"] == "true", on["fscache"])
    check("no system behaviour setting reaches git", on["autocrlf"] == "", on["autocrlf"])
    check("fixture repositories run no background maintenance", on["maint"] == "false", on["maint"])
    # CLAUDE_CODE_EXECPATH is the installed binary's location, set only where this machine has one.
    check("only the declared CLAUDE_* names stay",
          set(on["claude_names"]) <= {"CLAUDE_PROJECT_DIR", "CLAUDE_CODE_EXECPATH"}
          and "CLAUDE_PROJECT_DIR" in on["claude_names"], on["claude_names"])
    check("the declared CLAUDE_PROJECT_DIR keeps its value", on["CLAUDE_PROJECT_DIR"] == planted["CLAUDE_PROJECT_DIR"],
          on["CLAUDE_PROJECT_DIR"])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
