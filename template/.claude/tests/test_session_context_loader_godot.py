#!/usr/bin/env python3
"""Re-runnable proof for hooks/session_context_loader_godot.py, the godot step module the loader
loads through `_optional_hooks`: the build verdict and its cache, the cloud toolchain install, the
`.runsettings` generator, the cloud contract and the lines each hook adds to the loader's output.
Pure in-process, no git, dotnet or engine.

    python3 .claude/tests/test_session_context_loader_godot.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "hooks")))
import session_context_loader as scl  # noqa: E402
import session_context_loader_godot as scg  # noqa: E402


def main():
    failures = []

    def check(label, cond, detail=""):
        print("%-4s %s" % ("ok" if cond else "FAIL", label))
        if not cond:
            failures.append(label + (": " + detail[:200] if detail else ""))

    root = Path(tempfile.mkdtemp(prefix="scg_"))
    scg._git_head = lambda _root: "abc123"
    scg._tree_dirty = lambda _root: False
    calls = []

    def fake_verify(_root):
        calls.append(1)
        return "OK (0 warnings)"

    # Stored FAILED verify, 3h old, HEAD moved: resume reports it, tagged, without building.
    scg.store_build_result(root, "FAILED (6 errors, 0 warnings)")
    cache_path = scg._build_cache_path(root)
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    data["ts"] = time.time() - 3 * 3600
    data["head"] = "old"
    cache_path.write_text(json.dumps(data), encoding="utf-8")
    for source in scg.NO_BUILD_SOURCES:
        out = scg.build_status(root, source, True, verify=fake_verify)
        check("%s: no dotnet spawn" % source, not calls)
        check("%s: reports the stored FAILED verify" % source, out.startswith("PREVIOUS: FAILED (6 errors"), out)
        check("%s: tag names age, HEAD move and the skip" % source,
              "180m ago" in out and "HEAD moved" in out and "%s skips the build" % source in out, out)

    # Startup with that stale/failed cache builds and stores the fresh result.
    out = scg.build_status(root, "startup", True, verify=fake_verify)
    check("startup: builds when cache is stale", len(calls) == 1 and out == "OK (0 warnings)", out)
    check("startup: stores the fresh verify",
          json.loads(cache_path.read_text(encoding="utf-8"))["result"] == "OK (0 warnings)")

    # Startup again inside the TTL, same HEAD: served from cache, no second build.
    out = scg.build_status(root, "startup", True, verify=fake_verify)
    check("startup: fresh same-HEAD OK is served from cache", len(calls) == 1 and "[cached" in out, out)

    # Submodule not ready wins over everything; resume with no cache says so.
    check("submodule not ready skips", scg.build_status(root, "startup", False, verify=fake_verify)
          .startswith("SKIPPED (submodule"))
    cache_path.unlink()
    out = scg.build_status(root, "compact", True, verify=fake_verify)
    check("compact with no stored verify: SKIPPED, still no build",
          out == "SKIPPED (compact: no stored verify)" and len(calls) == 1, out)

    # A step that outruns its timeout is UNKNOWN, never FAILED: a cold cloud build or import is slow, not broken.
    def hung(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("step", scg.STEP_TIMEOUT_S)

    pool_dir = tempfile.mkdtemp(prefix="scg_pool_")
    pool_env = {"HARNESS_SLOT_DIR": pool_dir, "HARNESS_MACHINE_SLOTS": "2"}

    def planted_pool():
        """A two-lane pool under the case's own temp root, with no inherited lane."""
        env = patch.dict(os.environ, pool_env)
        env.start()
        os.environ.pop("HARNESS_SLOT_BUDGET", None)
        return env

    pool = planted_pool()
    with patch.object(scg.subprocess, "run", hung):
        out = scg.verify_build(root)
    pool.stop()
    check("build timeout reads UNKNOWN and names the next step",
          out.startswith("UNKNOWN: build did not finish in %d s" % scg.STEP_TIMEOUT_S) and "background" in out, out)
    # The build holds one machine lane while dotnet runs and frees it after; a pool held whole by another run
    # (every lane, the reserve included) is not waited for: the build is skipped, says why, and is not stored.
    seen = []

    def lanes_while_building(*_args, **_kwargs):
        seen.append(len(scg.machine_slots.lane_holders()))

        class Built:
            returncode, stdout, stderr = 0, "0 Warning(s)\n0 Error(s)\n", ""
        return Built()

    pool = planted_pool()
    with patch.object(scg.subprocess, "run", lanes_while_building):
        out = scg.verify_build(root)
    after = len(scg.machine_slots.lane_holders())
    check("build takes one machine lane while dotnet runs and frees it", seen == [1] and after == 0 and out == "OK",
          "%s %s %s" % (seen, after, out))
    whole = scg.machine_slots.take(count=scg.machine_slots.EVERY, deadline=time.time() + 5)
    spawned = []
    try:
        with patch.object(scg.subprocess, "run", lambda *a, **k: spawned.append(1)):
            out = scg.verify_build(root)
            cache_path.unlink(missing_ok=True)
            status = scg.build_status(root, "startup", True)
    finally:
        scg.machine_slots.release_all(whole)
    check("pool held whole: no dotnet spawn, SKIPPED names the slots", not spawned
          and out.startswith("SKIPPED") and "machine slot" in out, "%s %s" % (spawned, out))
    check("a skipped build is not stored as the last verify", status.startswith("SKIPPED")
          and not cache_path.exists(), status)
    pool.stop()
    empty_root = Path(tempfile.mkdtemp(prefix="scg_import_"))
    with patch.object(scg.subprocess, "run", hung), patch.object(scg, "get_godot_bin", lambda: "godot"), \
            patch("runpy.run_path", lambda *_a, **_k: {"isolation": lambda _r: {"USERDIR": "x"}}):
        out = scg.setup_import_cache(empty_root)
    check("import timeout reads UNKNOWN and names the next step",
          out.startswith("UNKNOWN: import did not finish in %d s" % scg.STEP_TIMEOUT_S) and "background" in out, out)

    # One import per checkout: a held lock makes a second session start report the running import, not start a
    # second engine over the same `.import` files; an abandoned lock (its holder exited) blocks nothing.
    def planted_import(import_root, record):
        def fake_run(_argv, **_kwargs):
            record.append(1)
            dest = Path(import_root) / ".godot" / "imported"
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "planted.ctex").write_text("x", encoding="utf-8")

            class Done:
                returncode = 0
            return Done()
        return fake_run

    def import_env(import_root):
        return (patch.object(scg, "get_godot_bin", lambda: "godot"),
                patch.object(scg.subprocess, "run", planted_import(import_root, ran)),
                patch("runpy.run_path", lambda *_a, **_k: {"isolation": lambda _r: {"USERDIR": "x"}}))

    held_root = Path(tempfile.mkdtemp(prefix="scg_lockheld_"))
    holder = scg._file_lock.acquire(str(scg._import_lock_path(held_root)), 0.2)
    ran = []
    godot, runner, userdata = import_env(held_root)
    # The outcome is deterministic (the holder has the lock), so the case waits the short bounded time a
    # held lock needs, not the 5 s a real import gets.
    with godot, runner, userdata, patch.object(scg, "IMPORT_LOCK_WAIT_S", 0.2):
        out = scg.setup_import_cache(held_root)
    check("a held import lock reports the running import and starts no engine",
          out.startswith("IN PROGRESS") and not ran, out)
    scg._file_lock.release(holder)

    crashed_root = Path(tempfile.mkdtemp(prefix="scg_lockcrashed_"))
    scg._import_lock_path(crashed_root).parent.mkdir(parents=True, exist_ok=True)
    scg._import_lock_path(crashed_root).write_text("stale", encoding="utf-8")
    ran = []
    godot, runner, userdata = import_env(crashed_root)
    with godot, runner, userdata:
        out = scg.setup_import_cache(crashed_root)
    check("an abandoned import lock is reclaimed and the import runs", out.startswith("FIXED") and len(ran) == 1, out)
    check("the import lock is free again after the run", not scg._import_lock_path(crashed_root).exists())

    # The hooks reach the loader's output through main(). Every expensive branch is planted.
    def must_not_run(*_args, **_kwargs):
        raise AssertionError("a Godot-only step ran in a non-Godot project")

    def run_main(main_root, cloud, source, scl_patches=None, scg_patches=None, env=None):
        base = {
            "get_project_root": lambda: main_root,
            "is_worktree": lambda: False,
            "is_cloud": lambda: cloud,
            "sweep_stray_search_indexes": lambda _root: None,
            "setup_submodule": lambda _root: "OK",
            "sidecar_health": lambda _root: {},
            "roster_health": lambda _root: "",
            "workstation_status": lambda _root: None,
            "get_git_branch": lambda: "main",
            "get_uncommitted_count": lambda: 0,
            "get_upstream_drift": lambda: None,
            "get_recent_commits": lambda count=3, cwd=None: [],
            "self_improvement_advisory": lambda _root, _source: "",
        }
        godot = {
            "setup_import_cache": lambda _root: "OK",
            "build_status": lambda _root, _source, _ready: "OK",
            "get_jmodot_commits": lambda _root, _recent, count=3: [],
            "get_godot_bin": lambda: "",
            "godot_docs_cache_issue": lambda _root: None,
        }
        base.update(scl_patches or {})
        godot.update(scg_patches or {})
        scl._STEP_FAULTS.clear()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), patch.dict(os.environ, env or {}), contextlib.ExitStack() as stack:
            for fact in ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_ENTRYPOINT"):  # a proof run from a delegate is not one
                if fact not in (env or {}):
                    os.environ.pop(fact, None)
            for name, value in base.items():
                stack.enter_context(patch.object(scl, name, value))
            for name, value in godot.items():
                stack.enter_context(patch.object(scg, name, value))
            stack.enter_context(patch.object(scl, "_STEP_MODULES", (scg,)))
            stack.enter_context(patch.object(sys, "stdin", io.StringIO(json.dumps(
                {"source": source, "session_id": "godot-proof"}))))
            try:
                scl.main()
            except SystemExit as exc:
                check("SessionStart main exits successfully", exc.code == 0, repr(exc.code))
            except AssertionError as exc:
                check("a Godot step ran where it must not", False, str(exc))
        return stdout.getvalue()

    with tempfile.TemporaryDirectory(prefix="scg_main_") as main_dir:
        main_root = Path(main_dir)
        check("godot_project is False without project.godot", scg.godot_project(main_root) is False)
        (main_root / "project.godot").write_text("; planted\n", encoding="utf-8")
        check("godot_project is True with project.godot", scg.godot_project(main_root) is True)

        out = run_main(main_root, False, "startup", scg_patches={"get_jmodot_commits": lambda *_a, **_k: ["abc jm"]})
        check("a Godot project without a binary says so", "GODOT_BIN: NOT FOUND" in out, out[-600:])
        check("a Godot project lists the Jmodot commits", "Recent Jmodot commits:\n  abc jm" in out, out[-600:])
        check("healthy setup statuses stay out of the Env: line", "import_cache" not in out and "build" not in out, out)
        out = run_main(main_root, False, "startup", scg_patches={"setup_import_cache": lambda _r: "STALE (x)"})
        check("a failing setup status reaches the Env: line", "import_cache: STALE (x)" in out, out)
        out = run_main(main_root, False, "startup", scg_patches={"get_godot_bin": lambda: "/opt/godot/g"})
        check("a resolved binary prints no GODOT_BIN line (godot_bin.sh is the way in)",
              "GODOT_BIN" not in out and "/opt/godot/g" not in out and "Recent Jmodot commits:\n  (none)" in out,
              out[-600:])
        out = run_main(main_root, False, "startup", scg_patches={"godot_docs_cache_issue": lambda _r: "DOCS-ISSUE"})
        check("a docs cache issue is reported", "\nDOCS-ISSUE" in out, out[-400:])
        check("a local session gets no cloud contract", "<cloud-session>" not in out)

        # A cloud VM has no user or local settings, so neither path-scoped rules nor the
        # autoMemoryDirectory index reach the model unless SessionStart injects them.
        (main_root / ".claude" / "rules").mkdir(parents=True)
        (main_root / ".claude" / "auto-memory").mkdir(parents=True)
        (main_root / ".claude" / "rules" / "cloud_dev.md").write_text(
            "---\npaths:\n  - \"**/cloud-setup.sh\"\n---\n\n# Cloud\nCONTRACT-MARKER\n", encoding="utf-8")
        (main_root / ".claude" / "auto-memory" / "MEMORY.md").write_text(
            "# Memory Index\n- MEMORY-MARKER\n", encoding="utf-8")
        persisted = []
        cloud_out = run_main(
            main_root, True, "compact",
            scg_patches={"run_cloud_setup": lambda _root: "OK (toolchain present)",
                         "setup_runsettings": lambda _root: "OK",
                         "persist_cloud_env": lambda godot_bin: persisted.append(godot_bin),
                         "get_godot_bin": lambda: "/opt/godot/g"})
        check("cloud session gets the cloud contract body", "<cloud-session>" in cloud_out
              and "CONTRACT-MARKER" in cloud_out, cloud_out[-800:])
        check("cloud contract drops the rule frontmatter", "paths:" not in cloud_out)
        check("cloud session still gets the memory index", "MEMORY-MARKER" in cloud_out)
        check("a healthy cloud setup is silent", "cloud_setup" not in cloud_out, cloud_out[:600])
        check("cloud session persists the resolved binary", persisted == ["/opt/godot/g"], repr(persisted))
        check("no hook faulted", "Session step modules: FAILED" not in cloud_out, cloud_out[-300:])

        # An unterminated frontmatter fence must not crash SessionStart.
        (main_root / ".claude" / "rules" / "cloud_dev.md").write_text("---\npaths: x\nBODY-MARKER\n",
                                                                      encoding="utf-8")
        try:
            blocks = "\n".join(scg.cloud_lines(main_root))
            check("unterminated frontmatter keeps the body and does not raise", "BODY-MARKER" in blocks, blocks)
        except Exception as exc:
            check("unterminated frontmatter keeps the body and does not raise", False, repr(exc))
        (main_root / ".claude" / "rules" / "cloud_dev.md").unlink()
        check("a missing contract is named, not raised",
              "Cloud contract missing" in "\n".join(scg.cloud_lines(main_root)))

    # A project without project.godot gets the generic context and none of the Godot steps: the
    # Godot-only functions are planted to fail if a hook reaches them.
    with tempfile.TemporaryDirectory(prefix="scg_plain_") as plain_dir:
        plain_root = Path(plain_dir)
        planted = {name: must_not_run for name in (
            "get_godot_bin", "get_jmodot_commits", "setup_import_cache", "build_status",
            "godot_docs_cache_issue", "setup_runsettings", "run_cloud_setup", "persist_cloud_env")}
        for is_cloud_session in (False, True):
            plain_out = run_main(plain_root, is_cloud_session, "compact",
                                 scl_patches={"is_worktree": lambda: True}, scg_patches=planted)
            label = "cloud" if is_cloud_session else "local"
            check("non-Godot %s session: no Godot or Jmodot lines" % label,
                  "GODOT_BIN" not in plain_out and "Jmodot" not in plain_out, plain_out[-700:])
            check("non-Godot %s session: the git context is still injected" % label,
                  "Git: main |" in plain_out and "Recent {{PROJECT_NAME}} commits:" in plain_out, plain_out[-700:])
            check("non-Godot %s session: no hook faulted" % label,
                  "Session step modules: FAILED" not in plain_out, plain_out[-300:])

    # run_cloud_setup branches, with the toolchain probes, the snapshot marker and the script run
    # planted. `cloud_setup_current` is the seam for the marker: the tool's own compare is proven in
    # test_workstation_profile_godot.py; here it only has to reach the right branch.
    class Done:
        def __init__(self, out):
            self.stdout, self.returncode = out, 0

    with tempfile.TemporaryDirectory(prefix="scg_setup_") as tmp:
        root = Path(tmp)
        (root / ".claude").mkdir()
        env = {"CLAUDE_CODE_REMOTE": "true"}
        with patch.dict(os.environ, env), patch.object(scg, "_cmd_exists", lambda _c: False), \
                patch.object(scg, "get_godot_bin", lambda: ""), \
                patch.object(scg, "cloud_setup_current", lambda _root: True):
            check("missing cloud-setup.sh is FAILED", scg.run_cloud_setup(root).startswith("FAILED"))
            (root / ".claude" / "cloud-setup.sh").write_text("exit 0\n", encoding="utf-8")
            out = ("[cloud-setup] prefix=/opt\n[cloud-setup] FAILED: apt install xvfb\n"
                   "[cloud-setup] FAILED: .NET SDK install\n")
            with patch.object(scg.subprocess, "run", lambda *a, **k: Done(out)):
                status = scg.run_cloud_setup(root)
            check("every FAILED line reaches the status",
                  "apt install xvfb" in status and ".NET SDK install" in status, status)
        docs_dir = root / ".claude" / "scripts"
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / "godot_docs_cache.sh").write_text("exit 0\n", encoding="utf-8")
        ran = []

        def record(argv, *a, **k):
            ran.append(Path(argv[-1]).name)
            return Done("[cloud-setup] FAILED: .NET installer download (dot.net)\n")

        with patch.dict(os.environ, env), patch.object(scg, "_cmd_exists", lambda _c: False), \
                patch.object(scg, "get_godot_bin", lambda: ""), \
                patch.object(scg, "cloud_setup_current", lambda _root: True), \
                patch.object(scg.subprocess, "run", record):
            status = scg.run_cloud_setup(root)
        check("a failed toolchain install still builds the docs cache (it needs only GitHub)",
              status.startswith("FAILED") and "godot_docs_cache.sh" in ran, (status, ran))

        for label, current, want in (("a current marker", True, "OK"),
                                     ("a stale marker", False, "FIXED (snapshot script is stale")):
            with patch.dict(os.environ, env), patch.object(scg, "_cmd_exists", lambda _c: True), \
                    patch.object(scg, "get_godot_bin", lambda: "/opt/godot/g"), \
                    patch.object(scg, "cloud_setup_current", lambda _root, c=current: c), \
                    patch.object(scg.subprocess, "run", lambda *a, **k: Done("")):
                status = scg.run_cloud_setup(root)
            check("a present toolchain with %s reports %s" % (label, want),
                  status.startswith(want), status)
            if current:
                check("a current marker never re-runs the script", "FIXED" not in status, status)
            else:
                check("a stale snapshot script says to re-paste the repo copy",
                      "paste .claude/cloud-setup.sh" in status, status)

        def unloadable(_root):
            raise OSError("profile gone")

        with patch.object(scg, "_load_cloud_profile", unloadable):
            check("an unreadable profile keeps the toolchain probe's answer (fail open, no re-run)",
                  scg.cloud_setup_current(root) is True, scg.cloud_setup_current(root))

        marker_tool = root / ".claude" / "tools"
        marker_tool.mkdir(parents=True)
        (marker_tool / "workstation_profile_godot.py").write_text(
            "def cloud_setup_current(root):\n    return False\n", encoding="utf-8", newline="\n")
        check("the fixture checkout's own fingerprint tool answers the marker question",
              scg.cloud_setup_current(root) is False)

    # cloud-setup.sh writes .cloud-install.json under its prefix; the loader reads its paths from there
    # and falls back to the probes only when no manifest exists.
    with tempfile.TemporaryDirectory(prefix="scg_manifest_") as tmp:
        prefix = Path(tmp)
        dotnet_root, godot_dir = prefix / "dotnet", prefix / "godot"
        (dotnet_root).mkdir()
        (dotnet_root / "dotnet").write_text("", encoding="utf-8")
        godot_dir.mkdir()
        godot_bin = godot_dir / "godot-bin"
        godot_bin.write_text("", encoding="utf-8")
        manifest = prefix / ".cloud-install.json"
        manifest.write_text(json.dumps({"dotnet_root": str(dotnet_root), "godot_bin": str(godot_bin)}),
                            encoding="utf-8")
        with patch.dict(os.environ), patch.object(scg, "CLOUD_INSTALL_DIRS", (prefix,)), \
                patch.object(scg, "CLOUD_DOTNET_ROOTS", (prefix / "absent",)):
            os.environ.pop("GODOT_BIN", None)
            os.environ.pop("DOTNET_ROOT", None)
            check("the manifest names the godot binary", scg.get_godot_bin() == str(godot_bin), scg.get_godot_bin())
            check("the manifest names the dotnet root ahead of the probes",
                  scg.adopt_cloud_dotnet() == str(dotnet_root), scg.adopt_cloud_dotnet())
            manifest.write_text("{not json", encoding="utf-8")
            check("a torn manifest reads as absent, not an error", scg.cloud_install() == {})
            check("without a manifest the probe finds no dotnet root", scg.adopt_cloud_dotnet() == "")

    # CLAUDE_ENV_FILE lines must export: a sourced plain assignment never reaches child processes.
    with tempfile.TemporaryDirectory(prefix="scg_env_") as tmp:
        env_file = os.path.join(tmp, "env")
        with patch.dict(os.environ, {"CLAUDE_ENV_FILE": env_file, "DOTNET_ROOT": "/opt/dotnet"}):
            scg.persist_cloud_env("/opt/godot/g")
        with open(env_file, encoding="utf-8") as fh:
            lines = [line for line in fh.read().splitlines() if line]
        check("every persisted env line exports",
              bool(lines) and all(line.startswith("export ") for line in lines), repr(lines))

    # The gate runs under pwsh, which cloud-setup.sh installs as a dotnet tool in tools_dir; the Bash tool needs it on PATH.
    with tempfile.TemporaryDirectory(prefix="scg_pwsh_") as tmp:
        prefix = Path(tmp)
        tools_dir = prefix / "dotnet-tools"
        tools_dir.mkdir()
        (tools_dir / "pwsh").write_text("", encoding="utf-8")
        env_file = prefix / "env"
        manifest = prefix / ".cloud-install.json"

        def persisted_lines():
            env_file.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {"CLAUDE_ENV_FILE": str(env_file), "DOTNET_ROOT": "/opt/dotnet"}), \
                    patch.object(scg, "CLOUD_INSTALL_DIRS", (prefix,)):
                scg.persist_cloud_env("/opt/godot/g")
            return env_file.read_text(encoding="utf-8").splitlines()

        manifest.write_text(json.dumps({"tools_dir": str(tools_dir)}), encoding="utf-8")
        check("the manifest's tools dir joins PATH when it holds pwsh",
              "export PATH=%s:$PATH" % tools_dir in persisted_lines(), repr(persisted_lines()))
        (tools_dir / "pwsh").unlink()
        check("a tools dir without pwsh adds no PATH line",
              not any(str(tools_dir) in line for line in persisted_lines()), repr(persisted_lines()))
        manifest.write_text("{}", encoding="utf-8")
        check("a manifest with no tools dir adds no PATH line",
              not any("dotnet-tools" in line for line in persisted_lines()), repr(persisted_lines()))

    with tempfile.TemporaryDirectory(prefix="scg_rs_") as tmp:
        root = Path(tmp)
        cli = [sys.executable, os.path.join(HERE, "..", "hooks", "session_context_loader.py"), "--setup-runsettings", str(root)]
        env = dict(os.environ, GODOT_BIN=sys.executable)
        run = lambda: subprocess.run(cli, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
        no_template = run()
        check("--setup-runsettings without a template prints SKIPPED, exits 1, writes nothing",
              no_template.returncode == 1 and no_template.stdout.startswith("SKIPPED")
              and not (root / ".runsettings").exists(), no_template.stdout + no_template.stderr)
        (root / ".runsettings.template").write_text("<B>{{GODOT_BIN}}</B>", encoding="utf-8")
        made = run()
        check("--setup-runsettings generates .runsettings from the template, exit 0",
              made.returncode == 0 and made.stdout.startswith("FIXED")
              and (root / ".runsettings").read_text(encoding="utf-8") == "<B>%s</B>" % sys.executable,
              made.stdout + made.stderr)
        (root / ".runsettings").write_text("keep", encoding="utf-8")
        again = run()
        check("--setup-runsettings never overwrites an existing .runsettings",
              again.returncode == 0 and again.stdout.strip() == "OK"
              and (root / ".runsettings").read_text(encoding="utf-8") == "keep", again.stdout)

    if failures:
        print("\nFAILED:\n  " + "\n  ".join(failures))
        sys.exit(1)
    print("all ok")


if __name__ == "__main__":
    main()
