#!/usr/bin/env python3
"""Re-runnable proof for hooks/session_context_loader.py, the generic SessionStart steps: sidecar
probes only for available off-transport routes, the due line, the git and upstream-drift context, the
memory index, the setup stamp, and the step-module seam (an absent module is skipped, a present one is
called, a faulty one is reported and never blocks). The engine and language-server steps are proven in
test_session_context_loader_godot.py and test_session_context_loader_csharp.py. Pure in-process — no
git or toolchain spawn.

    python3 .claude/tests/test_session_context_loader.py
"""
import contextlib
import io
import json
import os
import shutil
import sys
import subprocess
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "hooks")))
import session_context_loader as scl  # noqa: E402


def main():
    failures = []

    def check(label, cond, detail=""):
        print("%-4s %s" % ("ok" if cond else "FAIL", label))
        if not cond:
            failures.append(label + (": " + str(detail)[:200] if detail else ""))

    # --- self_improvement_advisory: startup-only, silent when nothing is due -----------
    # Run the live tool against isolated data, without copying its dependency graph.
    due_root = Path(tempfile.mkdtemp(prefix="scl_due_"))
    claude_dir = due_root / ".claude"
    (claude_dir / "tools").mkdir(parents=True)
    (claude_dir / "logs").mkdir(parents=True)
    real_claude = Path(__file__).resolve().parents[1]
    (claude_dir / "tools" / "self_improvement_due.py").write_text(
        "import runpy, sys\n"
        + f"sys.path.insert(0, {str(real_claude / 'tools')!r})\n"
        + f"runpy.run_path({str(real_claude / 'tools/self_improvement_due.py')!r}, run_name='__main__')\n",
        encoding="utf-8", newline="\n")

    for source in ("resume", "compact"):
        out = scl.self_improvement_advisory(due_root, source)
        check("%s: self-improvement advisory prints nothing on re-entry" % source, out == "", repr(out))

    out = scl.self_improvement_advisory(due_root, "startup")
    check("startup: nothing due prints nothing", out == "", repr(out))

    (claude_dir / "rules").mkdir()
    for i in range(5):
        (claude_dir / "rules" / ("r%d.md" % i)).write_text(
            "Rule.\n\n<!-- retire-when: review-by: 2020-01-01 -->\n", encoding="utf-8")
    out = scl.self_improvement_advisory(due_root, "startup")
    check("startup: a due condition prints one non-empty line",
          out.strip() and "\n" not in out and "Self-improvement" in out, repr(out))

    # Startup only: `clear`, a missing source and an empty source print nothing while the line is due.
    for source in ("clear", None, ""):
        out = scl.self_improvement_advisory(due_root, source)
        check("%r: a due line prints nothing outside startup" % (source,), out == "", repr(out))

    # The SessionStart proof must exercise the registered script's main() output path, not only
    # inspect a helper string. Every expensive setup branch is planted so the assertion observes
    # the continuation guidance emitted to stdout. No step module is installed for these runs.
    payload = {"source": "startup", "session_id": "main-proof"}

    def run_main(main_root, patches, source="startup", step_modules=(), sidecar=False, env=None, extra=None):
        stdout = io.StringIO()
        exit_codes = []
        scl._STEP_FAULTS.clear()
        with contextlib.redirect_stdout(stdout), patch.dict(os.environ, env or {}, clear=False):
            if sidecar:
                os.environ["CLAUDE_CODE_SIDECAR"] = "1"
            elif "CLAUDE_CODE_SIDECAR" not in (env or {}):
                os.environ.pop("CLAUDE_CODE_SIDECAR", None)
            if "CLAUDE_CODE_ENTRYPOINT" not in (env or {}):  # a proof launched from a delegate is not one
                os.environ.pop("CLAUDE_CODE_ENTRYPOINT", None)
            with contextlib.ExitStack() as stack:
                for name, value in dict(patches, get_project_root=lambda: main_root).items():
                    stack.enter_context(patch.object(scl, name, value))
                stack.enter_context(patch.object(scl, "_STEP_MODULES", step_modules))
                stack.enter_context(patch.object(sys, "stdin", io.StringIO(json.dumps(dict(payload, source=source, **(extra or {}))))))
                try:
                    scl.main()
                except SystemExit as exc:
                    exit_codes.append(exc.code)
        check("SessionStart main exits successfully", exit_codes == [0], repr(exit_codes))
        return stdout.getvalue()

    with tempfile.TemporaryDirectory(prefix="scl_main_") as main_dir:
        main_root = Path(main_dir)
        patches = {
            "is_worktree": lambda: False,
            "is_cloud": lambda: False,
            "setup_submodule": lambda _root: "OK",
            "get_git_branch": lambda: "main",
            "get_uncommitted_count": lambda: 0,
            "get_upstream_drift": lambda: (24, 3, 30.0),
            "get_recent_commits": lambda count=3, cwd=None: [],
            "self_improvement_advisory": lambda _root, _source: "",
        }
        output = run_main(main_root, patches)
        check("a fresh startup carries no reload reminder (the session_digest listing owns pickup)",
              "<context-reload-reminder>" not in output and "session_digest.py" not in output, output[-600:])
        check("a local session gets no cloud contract", "<cloud-session>" not in output)
        check("a fresh startup repeats no branch or commit block the client already shows, but keeps the upstream drift",
              "Git: main" not in output and "Recent {{PROJECT_NAME}} commits:" not in output
              and "24 ahead, 3 behind" in output and "30h" in output, output[-900:])
        check("a fresh startup in the main checkout prints no Worktree line", "Worktree:" not in output, output[:300])
        check("a healthy step is silent in the Env line", "submodule OK" not in output, output[:600])
        compact_out = run_main(main_root, patches, source="compact")
        check("compact prints the branch, drift and commit block",
              "Git: main | clean" in compact_out and "24 ahead, 3 behind" in compact_out
              and "Recent {{PROJECT_NAME}} commits:" in compact_out, compact_out[-900:])
        check("compact adds no reload reminder or compaction note: CLAUDE.md already says to search memory",
              "<context-reload-reminder>" not in compact_out and "[compaction]" not in compact_out, compact_out[-500:])
        for quiet_source in ("clear", "resume"):
            quiet_out = run_main(main_root, patches, source=quiet_source)
            check("%s prints the branch and commit block" % quiet_source,
                  "Git: main" in quiet_out and "Recent {{PROJECT_NAME}} commits:" in quiet_out, quiet_out[-600:])
        clean_drift = run_main(main_root, dict(patches, get_upstream_drift=lambda: (0, 0, 0.0)))
        check("a fresh startup with no drift prints no git line",
              "ahead" not in clean_drift and "Git:" not in clean_drift, clean_drift[:400])
        worktree_out = run_main(main_root, dict(patches, is_worktree=lambda: True))
        check("a linked worktree still reports itself", "Worktree: YES" in worktree_out, worktree_out[:300])
        due_patches = dict(patches, self_improvement_advisory=lambda _root, _source: "DUE-LINE")
        check("the due line reaches the owner", "DUE-LINE" in run_main(main_root, due_patches))
        check("the due line does not reach a sidecar delegate",
              "DUE-LINE" not in run_main(main_root, due_patches, sidecar=True))
        check("no step module installed: no engine, Jmodot or language-server lines",
              "GODOT_BIN" not in output and "Jmodot" not in output and "lsp-early-load" not in output
              and "Session step modules" not in output, output[-700:])

        check("a project with no document roots gets no locations line", "[locations]" not in output)
        # The locations line is this project's addition to a keep-local hook; a checkout whose hook lacks it skips.
        roots_cases = (("startup", False), ("compact", False), ("startup", True)) \
            if hasattr(scl, "locations_line") else ()
        with tempfile.TemporaryDirectory(prefix="scl_roots_") as roots_dir:
            roots_root = Path(roots_dir)
            (roots_root / ".claude" / "skills" / "project_subsystems").mkdir(parents=True)
            (roots_root / ".claude" / "skills" / "project_subsystems" / "adaptation.json").write_text(
                json.dumps({"doc_roots": ["D:/Vault/DOCROOT-MARKER"]}), encoding="utf-8")
            for roots_source, roots_sidecar in roots_cases:
                roots_out = run_main(roots_root, patches, source=roots_source, sidecar=roots_sidecar)
                check("%s%s: the project's document roots print as one locations line"
                      % (roots_source, " sidecar" if roots_sidecar else ""),
                      roots_out.count("[locations]") == 1 and roots_out.count("D:/Vault/DOCROOT-MARKER") == 1,
                      roots_out[-900:])

        shared = scl.locations_line_from(["C:\\Vault\\Dev\\Alpha", "C:\\Vault\\Dev\\Beta", "C:\\Vault\\Dev\\Gamma"])
        check("document roots sharing a prefix print it once",
              shared.count("C:\\Vault\\Dev") == 1 and all(n in shared for n in ("Alpha", "Beta", "Gamma")), shared)
        apart = scl.locations_line_from(["C:/a/x", "D:/b/y"])
        check("roots with no shared directory print in full", "C:/a/x" in apart and "D:/b/y" in apart, apart)
        near = scl.locations_line_from(["C:/Vault/Dev1", "C:/Vault/Dev2"])
        check("a prefix ends at a directory boundary, never mid-name",
              "Dev1" in near and "Dev2" in near and "C:/Vault" in near and "C:/Vault/Dev:" not in near, near)

        # The client shows a 2,000-character preview of one command's output past HOOK_TEXT_CAP.
        from _hook_parts import HOOK_TEXT_CAP
        small_out = run_main(main_root, patches, source="compact")
        check("an output within the cap prints whole and writes no overflow file",
              "session_context_full" not in small_out and not (main_root / ".claude" / "scratch").exists(),
              small_out[-300:])
        planted_lines = ["  PLANTED-ENV-%03d %s" % (i, "x" * 60) for i in range(400)]
        big_step = types.SimpleNamespace(env_lines=lambda root, cloud: planted_lines,
                                         report_lines=lambda root: ["", "STEP-REPORT"])
        big_out = run_main(main_root, patches, source="compact", step_modules=(big_step,))
        big_bytes = len(big_out.encode("utf-8"))
        full_path = next((ln.split("Read ", 1)[1].split(" ", 1)[0]
                          for ln in big_out.splitlines() if "Read " in ln and "session-context" in ln), "")
        full_text = Path(full_path).read_text(encoding="utf-8") if full_path and os.path.isfile(full_path) else ""
        check("an oversize loader output stays within the client's hook-text cap", big_bytes <= HOOK_TEXT_CAP,
              "%d bytes" % big_bytes)
        check("an oversize loader output keeps its opening whole lines",
              big_out.startswith("<session-context>") and "PLANTED-ENV-000 " in big_out
              and all(ln.endswith("x" * 60) for ln in big_out.splitlines()
                                                    if ln.startswith("  PLANTED-ENV-")), big_out[-500:])
        check("an oversize loader output names the file that holds all of it, absolute",
              os.path.isabs(full_path) and "PLANTED-ENV-399 " in full_text and "STEP-REPORT" in full_text
              and "24 ahead" in full_text, (full_path, big_out[-400:]))

        # A cloud VM has no user or local settings, so the autoMemoryDirectory index does not
        # reach the model unless SessionStart injects it.
        (main_root / ".claude" / "auto-memory").mkdir(parents=True)
        (main_root / ".claude" / "auto-memory" / "MEMORY.md").write_text(
            "# Memory Index\n- MEMORY-MARKER\n", encoding="utf-8")
        cloud_patches = dict(patches, is_cloud=lambda: True)
        cloud_out = run_main(main_root, cloud_patches, source="compact")
        check("cloud session gets the memory index", "MEMORY-MARKER" in cloud_out)
        for who, sidecar in (("session", False), ("delegate", True)):
            bare = run_main(main_root, patches, source="startup", sidecar=sidecar)
            check("a local %s in a checkout that pins no memory folder gets the index once" % who,
                  bare.count("MEMORY-MARKER") == 1, bare[-300:])
        local_settings = main_root / ".claude" / "settings.local.json"
        local_settings.write_text('{"autoMemoryDirectory": "C:/any/.claude/auto-memory"}', encoding="utf-8")
        for who, sidecar in (("session", False), ("delegate", True)):
            check("a local %s whose checkout pins its folder does not get it twice" % who,
                  "MEMORY-MARKER" not in run_main(main_root, patches, source="startup", sidecar=sidecar))
        local_settings.unlink()
        (main_root / ".claude" / "auto-memory" / "MEMORY.md").write_text(
            "# Memory Index\n" + "".join("- MEMORY-ROW-%04d %s\n" % (i, "y" * 60) for i in range(300)),
            encoding="utf-8")
        report_step = types.SimpleNamespace(report_lines=lambda root: ["", "STEP-REPORT"])
        cloud_big = run_main(main_root, cloud_patches, source="compact", step_modules=(report_step,))
        check("an oversize cloud output cuts the bulk memory index before the closing lines, within the cap",
              len(cloud_big.encode("utf-8")) <= HOOK_TEXT_CAP
              and "STEP-REPORT" in cloud_big, "%d bytes; %s" % (len(cloud_big.encode("utf-8")), cloud_big[-400:]))
        check("cloud session is not told to load an unprovisioned plugin tool",
              "select:mcp__plugin_semantic-search" not in cloud_out)

        # An undecodable byte must not crash SessionStart.
        (main_root / ".claude" / "auto-memory" / "MEMORY.md").write_bytes(b"# idx\n\xff\xfe bad\n")
        try:
            blocks = "\n".join(scl.cloud_session_blocks(main_root))
            check("an undecodable memory index does not raise", "<auto-memory-index" in blocks, blocks)
        except Exception as exc:
            check("an undecodable memory index does not raise", False, repr(exc))

        # The step-module seam: a present module's hooks are called in session order and add their
        # lines; a hook that raises is reported once and never blocks the session.
        order = []
        step = types.SimpleNamespace(
            early_setup=lambda root, cloud: order.append("early_setup") or {"step_early": "OK"},
            setup=lambda root, source, worktree, cloud, ready: order.append("setup") or {"step_setup": "FIXED (x)"},
            local_checks=lambda root: order.append("local_checks") or {"step_local": "OK"},
            env_lines=lambda root, cloud: ["  STEP-ENV-LINE"],
            context_lines=lambda root, recent: ["", "STEP-CONTEXT"],
            nudge_lines=lambda results, cloud: ["", "STEP-NUDGE:" + results.get("step_local", "?")],
            report_lines=lambda root: ["", "STEP-REPORT"],
            persist_env=lambda root, cloud: order.append("persist_env"),
        )
        output = run_main(main_root, patches, step_modules=(step,))
        check("a step module's setup statuses reach the Env: line in session order",
              "step_early" not in output and "step_setup: FIXED (x)" in output and "step_local" not in output
              and order == ["early_setup", "setup", "local_checks", "persist_env"], (order, output[:600]))
        check("a step module's lines reach the output",
              all(text in output for text in ("STEP-ENV-LINE", "STEP-CONTEXT", "STEP-NUDGE:OK", "STEP-REPORT")),
              output[-600:])
        check("a FIXED step status is summarised as auto-fixed", "Auto-fixed the items marked FIXED" in output)
        cloud_order = []
        step.local_checks = lambda root: cloud_order.append("local_checks") or {}
        run_main(main_root, cloud_patches, step_modules=(step,))
        check("local-only checks do not run on cloud", cloud_order == [], cloud_order)

        def broken(*_args):
            raise ValueError("hook bug")

        step.setup = broken
        output = run_main(main_root, patches, step_modules=(step,))
        check("a raising hook is reported and the session context still prints",
              "Session step modules: FAILED (setup ValueError: hook bug)" in output
              and "24 ahead" in output and "STEP-REPORT" in output, output[-500:])

        # An installed module that cannot be imported is named, and its siblings still load.
        scl._STEP_FAULTS.clear()
        check("an import fault is recorded by the module fault hook",
              scl._step_fault("mod", ImportError("boom")) is None and "mod import ImportError: boom" in scl._STEP_FAULTS)
        scl._STEP_FAULTS.clear()

    # The runsettings entry point without the engine module installed generates nothing.
    with patch.object(scl, "_STEP_MODULES", ()), contextlib.redirect_stdout(io.StringIO()) as printed:
        code = scl.runsettings_cli(["unused"])
    check("--setup-runsettings without the engine module prints SKIPPED and exits 1",
          code == 1 and printed.getvalue().startswith("SKIPPED"), printed.getvalue())

    # A project without the engine modules gets the generic context.
    with tempfile.TemporaryDirectory(prefix="scl_plain_") as plain_dir:
        plain_root = Path(plain_dir)
        for is_cloud_session in (False, True):
            plain_out = run_main(plain_root, dict(patches, is_cloud=lambda: is_cloud_session,
                                                  is_worktree=lambda: True), source="compact")
            label = "cloud" if is_cloud_session else "local"
            check("plain %s session: no engine or language-server lines" % label,
                  "GODOT_BIN" not in plain_out and "Jmodot" not in plain_out
                  and "lsp-early-load" not in plain_out, plain_out[-700:])
            check("plain %s session: the git context is still injected" % label,
                  "Git: main |" in plain_out and "Recent {{PROJECT_NAME}} commits:" in plain_out, plain_out[-700:])

    # A sidecar child executes a brief; the owner's Worktree, Env, Git and commit lines are noise to it.
    with tempfile.TemporaryDirectory(prefix="scl_sidecar_") as sidecar_dir:
        for sidecar_source in ("startup", "compact"):
            delegate_out = run_main(Path(sidecar_dir), patches, source=sidecar_source, sidecar=True)
            check("sidecar %s: no Worktree, Env, Git or commit block" % sidecar_source,
                  not any(marker in delegate_out for marker in
                          ("Worktree:", "Env: ", "Git: main |", "Recent {{PROJECT_NAME}} commits:")),
                  delegate_out[-700:])
            check("sidecar %s: still prints the session-context envelope" % sidecar_source,
                  "<session-context>" in delegate_out and "</session-context>" in delegate_out, delegate_out[-300:])

    # A local delegate's checkout is prepared by whoever launched it, so the loader runs no setup, health or git
    # step for it: only the step modules' env lines print, beside the locations and fault lines.
    with tempfile.TemporaryDirectory(prefix="scl_delegate_") as delegate_dir:
        delegate_root = Path(delegate_dir)
        (delegate_root / ".claude" / "skills" / "project_subsystems").mkdir(parents=True)
        (delegate_root / ".claude" / "skills" / "project_subsystems" / "adaptation.json").write_text(
            json.dumps({"doc_roots": ["D:/Vault/DELEGATE-ROOT"]}), encoding="utf-8")
        real_step_results = scl._step_results
        touched = []

        def recording_step_results(name, *args):
            touched.append(name)
            return real_step_results(name, *args)

        def touch(name, value):
            return lambda *args, **kwargs: touched.append(name) or value

        delegate_patches = dict(patches, _step_results=recording_step_results,
                                setup_submodule=touch("setup_submodule", "OK"),
                                get_git_branch=touch("get_git_branch", "main"),
                                workstation_status=touch("workstation_status", "OK"))
        godot_like = types.SimpleNamespace(env_lines=lambda root, cloud: ["  GODOT_BIN: NOT FOUND"])
        delegate_out = run_main(delegate_root, delegate_patches, source="compact", sidecar=True,
                                step_modules=(godot_like,))
        check("a local delegate calls only its env_lines hook",
              touched == ["env_lines"], repr(touched))
        check("a local delegate still gets its env line and locations line",
              "GODOT_BIN: NOT FOUND" in delegate_out and "D:/Vault/DELEGATE-ROOT" in delegate_out
              and delegate_out.startswith("<session-context>")
              and delegate_out.rstrip().endswith("</session-context>"), delegate_out[-700:])
        check("a local delegate prints no Env, Git or Worktree line",
              not any(marker in delegate_out for marker in ("Env: ", "Git: ", "Worktree:")), delegate_out[-700:])
        broken_env = types.SimpleNamespace(env_lines=lambda root, cloud: (_ for _ in ()).throw(ValueError("env bug")))
        fault_out = run_main(delegate_root, delegate_patches, sidecar=True, step_modules=(broken_env,))
        check("a local delegate reports a raising step module",
              "Session step modules: FAILED (env_lines ValueError: env bug)" in fault_out, fault_out[-500:])

    # A delegate holds neither ToolSearch/LSP nor the owner's /worklog and rebuild commands, so the lines that steer
    # to them (the step modules' nudge_lines and report_lines, the pending-worklog count) reach an owner session only.
    # What counts as a delegate is `_prompt_provenance.in_delegate`: the launcher env, entrypoint sdk-cli, agent_id.
    with tempfile.TemporaryDirectory(prefix="scl_owner_only_") as owner_dir:
        owner_root = Path(owner_dir)
        (owner_root / ".claude").mkdir()
        (owner_root / ".claude" / "worklog-pending.md").write_text("<!-- HEADER -->\n- ADD item\n", encoding="utf-8")
        advisory = types.SimpleNamespace(nudge_lines=lambda results, cloud: ["", "STEP-NUDGE"],
                                         report_lines=lambda root: ["", "STEP-REPORT"])
        banners = dict(patches, skill_listing_banner=lambda root, data: "BANNER-LISTING")
        owner_out = run_main(owner_root, banners, step_modules=(advisory,))
        check("an owner session gets the nudge, the report, the pending-worklog line and the banners",
              all(text in owner_out for text in ("STEP-NUDGE", "STEP-REPORT", "Cloud worklog: 1 pending",
                                                 "BANNER-LISTING")), owner_out[-500:])
        check("an owner session prints no free-catalog line: the free CLI seat is retired",
              "free catalog" not in owner_out, owner_out[-500:])
        for who, env, extra in (("a launcher child", {"CLAUDE_CODE_SIDECAR": "1"}, {}),
                                ("a claude -p child", {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, {}),
                                ("a native subagent", {}, {"agent_id": "a1"})):
            delegate_out = run_main(owner_root, banners, step_modules=(advisory,), env=env, extra=extra)
            check("%s gets no nudge, no report, no pending-worklog line and no banner" % who,
                  not any(text in delegate_out for text in ("STEP-NUDGE", "STEP-REPORT", "Cloud worklog", "BANNER-"))
                  and "<session-context>" in delegate_out, delegate_out[-500:])

    # The local setup stamp reaches the model through the Env: line. The tool is copied into the
    # fixture root and the command's own frontmatter is the declaration under test, so this is the
    # hook's real path resolution reading the real declaration — not an import of the repo's tool.
    def load_by_path(path):
        import importlib.util
        spec = importlib.util.spec_from_file_location("fixture_workstation_profile", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def env_line(text):
        return next((line for line in text.splitlines() if line.startswith("Env: ")), "")

    with tempfile.TemporaryDirectory(prefix="scl_ws_") as ws_dir:
        ws_root = Path(ws_dir)
        real_claude = Path(__file__).resolve().parents[1]
        (ws_root / ".claude" / "tools").mkdir(parents=True)
        (ws_root / ".claude" / "commands").mkdir(parents=True)
        shutil.copyfile(real_claude / "tools" / "workstation_profile.py",
                        ws_root / ".claude" / "tools" / "workstation_profile.py")
        (ws_root / ".claude" / "commands" / "workstation_setup.md").write_text(
            "---\ndescription: planted\nstamp-inputs:\n" + "".join(
                '  - "%s"\n' % rel for rel in (".mcp.json", ".claude/reference/project_stack.md", "global.json",
                                             "nuget.config", ".claude/commands/workstation_setup.md"))
            + "---\n", encoding="utf-8", newline="\n")
        for rel in (".mcp.json", ".claude/reference/project_stack.md", "global.json", "nuget.config"):
            target = ws_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("planted\n", encoding="utf-8")
        ws_profile = ws_root / "profile.json"

        def run_ws_main(env_extra, extra_patches=None):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout), patch.dict(os.environ, env_extra):
                os.environ.pop("CLAUDE_CODE_SIDECAR", None)
                os.environ.pop("CLAUDE_CODE_ENTRYPOINT", None)
                with contextlib.ExitStack() as stack:
                    for name, value in dict(patches, get_project_root=lambda: ws_root, **(extra_patches or {})).items():
                        stack.enter_context(patch.object(scl, name, value))
                    stack.enter_context(patch.object(scl, "_STEP_MODULES", ()))
                    stack.enter_context(patch.object(sys, "stdin", io.StringIO(json.dumps(payload))))
                    try:
                        scl.main()
                    except SystemExit:
                        pass
            return stdout.getvalue()

        env_ws = {"WORKSTATION_PROFILE_PATH": str(ws_profile)}
        out = run_ws_main(env_ws)
        check("no recorded stamp: the Env: line says UNAUDITED",
              "workstation: UNAUDITED" in env_line(out), env_line(out))

        with patch.dict(os.environ, env_ws):
            ws_module = load_by_path(ws_root / ".claude" / "tools" / "workstation_profile.py")
            stamped = ws_module.stamp(ws_root, preflight_failures=[])
        check("the fixture checkout stamps", stamped[0], stamped)
        out = run_ws_main(env_ws)
        check("a stamped checkout: the Env: line does not mention the workstation",
              "workstation" not in env_line(out), env_line(out))

        (ws_root / ".mcp.json").write_text("drifted\n", encoding="utf-8")
        out = run_ws_main(env_ws)
        check("a changed setup input: the Env: line names it STALE",
              "workstation: STALE" in env_line(out) and ".mcp.json" in env_line(out),
              env_line(out))

        def unloadable(_root):
            raise OSError("tool gone")

        out = run_ws_main(env_ws, {"_load_workstation_profile": unloadable})
        check("a tool that cannot be loaded omits the step (fail open)",
              "workstation" not in env_line(out), env_line(out))

    # A cloud clone holds only its last commits. A cloud start fetches the rest; a local start never asks.
    with tempfile.TemporaryDirectory(prefix="scl_history_") as tmp:
        def git(*args, cwd=tmp):
            return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
        origin, cut = Path(tmp, "origin"), Path(tmp, "cut")
        git("init", "-q", "-b", "main", str(origin))
        for n in range(4):
            git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c%d" % n,
                cwd=origin)
        git("clone", "-q", "--depth", "1", origin.as_uri(), str(cut))
        check("the planted clone is cut short", git("rev-list", "--count", "HEAD", cwd=cut) == "1")
        status = scl.setup_history(cut)
        check("a cut clone gets its whole history", git("rev-list", "--count", "HEAD", cwd=cut) == "4", status)
        check("the start line says so", status.startswith("FIXED ("), status)
        check("a whole clone is left alone", scl.setup_history(cut) == "OK")
        shutil.rmtree(cut, onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
        git("clone", "-q", "--depth", "1", origin.as_uri(), str(cut))
        git("remote", "set-url", "origin", Path(tmp, "gone").as_uri(), cwd=cut)
        status = scl.setup_history(cut)
        check("an unreachable remote is reported, and names the cut log", status.startswith("FAILED (")
              and "cut short" in status, status)
        for is_cloud in (True, False):
            asked = []
            run_main(cut, dict(patches, is_cloud=lambda v=is_cloud: v,
                               setup_history=lambda root: asked.append(root) or "OK"))
            check("a %s start %s for the full history" % (("cloud", "asks") if is_cloud else ("local", "never asks")),
                  bool(asked) is is_cloud, asked)

    # The drift reader against a planted clone: two local commits on top of its upstream.
    with tempfile.TemporaryDirectory(prefix="scl_drift_") as tmp:
        def g(*args, cwd):
            subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)
        origin, clone = os.path.join(tmp, "origin.git"), os.path.join(tmp, "clone")
        g("init", "-q", "--bare", "-b", "main", origin, cwd=tmp)
        g("clone", "-q", origin, clone, cwd=tmp)
        for n in range(3):
            g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c%d" % n, cwd=clone)
            if n == 0:
                g("push", "-q", "origin", "HEAD:main", cwd=clone)
                g("branch", "-q", "--set-upstream-to=origin/main", cwd=clone)
        cwd = os.getcwd()
        os.chdir(clone)
        try:
            drift = scl.get_upstream_drift()
        finally:
            os.chdir(cwd)
        check("the drift reader counts unpushed commits against the upstream",
              drift is not None and drift[:2] == (2, 0) and 0 <= drift[2] < 1, repr(drift))

    if failures:
        print("\nFAILED:\n  " + "\n  ".join(failures))
        sys.exit(1)
    print("all ok")


if __name__ == "__main__":
    main()
