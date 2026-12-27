#!/usr/bin/env python3
"""Execute the settings merge against a planted plugin registration."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from sidecar_launch import git_bash  # noqa: E402
from _module_closure import copy_closure  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _hook_entry  # noqa: E402

CLAUDE = Path(__file__).resolve().parents[1]


class SettingsProof(unittest.TestCase):
    def plant_launcher(self, tmp):
        """A planted project whose `.claude` (the launcher's root) holds the merge, the reader and the kind table."""
        root = Path(tmp) / "project space" / ".claude"
        (root / "scripts/lib").mkdir(parents=True)
        shutil.copyfile(CLAUDE / "scripts/lib/launch_settings.py", root / "scripts/lib/launch_settings.py")
        copy_closure(root, "hooks/_checkout_root.py", "hooks/_hook_entry.py", "tools/adaptation.py", "tools/tool_profiles.py",
                     "tools/workstation_profile.py")
        (root / "guards").mkdir()
        shutil.copyfile(CLAUDE / "guards/tool_profiles.json", root / "guards/tool_profiles.json")
        (root / "skills/project_subsystems").mkdir(parents=True)
        (root / "stub_entry.py").write_text("", encoding="utf-8")
        return root

    def merge_proc(self, root, adaptation, registration, shape="planted", prompt="a brief's path", armed="1", **extra):
        (root / "skills/project_subsystems/adaptation.json").write_text(json.dumps(adaptation), encoding="utf-8")
        if registration is None:
            (root / "plugin.bench.json").unlink(missing_ok=True)
        else:
            (root / "plugin.bench.json").write_text(json.dumps(registration), encoding="utf-8")
        base = {"hooks": {"PreToolUse": [{"matcher": "Read", "hooks": []}]}, "model": "planted"}
        env = dict(os.environ, BENCH_ARM=armed, BENCH_RULER_SCOPE=armed, **extra)
        # No workdir: a linked-worktree one would add the launcher's workdir guard.
        return subprocess.run([sys.executable, str(root / "scripts/lib/launch_settings.py"), json.dumps(base), str(root),
                               shape, prompt, "", "", "", "", ""], env=env, capture_output=True, text=True,
                              cwd=str(root)), base

    def test_project_rows_and_absent_plugin(self):
        with tempfile.TemporaryDirectory(prefix="sidecar_adaptation_") as tmp:
            root = self.plant_launcher(tmp)
            rows = [{"matcher": "Workflow", "command": "printf '%s' {prompt}",
                     "when": {"SC_SHAPE": "planted", "SC_PROMPT_FILE": None}},
                    {"matcher": "*", "command": "printf '%s' {plugin_root}", "when": {"BENCH_ARM": "1"}},
                    {"matcher": "Read", "command": "printf '%s' {env:BENCH_RULER_SCOPE}", "when": {"BENCH_RULER_SCOPE": None}}]
            registration = {"schema": 1, "core_root": ".", "entry": ".claude/stub_entry.py", "sidecar_hooks": rows}
            self.assertIsNotNone(git_bash())

            def merge(registration=registration, adaptation={"plugins": {"bench": "."}}, **kw):
                proc, base = self.merge_proc(root, adaptation, registration, **kw)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                result = json.loads(proc.stdout)
                # The launcher's floor row is ChildGuardsProof's subject; this case compares the plugin and brief rows.
                pre = [g for g in result["hooks"]["PreToolUse"] if not any("hooks/pre_bash.py" in _hook_entry.line(h) for h in g["hooks"])]
                result["hooks"]["PreToolUse"] = pre
                return result, base

            def pre_groups(merged):
                """The PreToolUse rows other than the amendment hook's, which every briefed launch carries."""
                return [g for g in merged["hooks"]["PreToolUse"]
                        if not any("amend_delivery.py" in _hook_entry.line(h) for h in g["hooks"])]

            result, base = merge()
            groups = pre_groups(result)
            self.assertEqual([g["matcher"] for g in groups], ["Read", "Workflow", "*", "Read"])
            self.assertEqual(result["model"], "planted")
            command = groups[1]["hooks"][0]["command"]
            ran = subprocess.run([git_bash(), "-c", command], capture_output=True, text=True)
            self.assertEqual((ran.returncode, ran.stdout), (0, (root / "a brief's path").resolve().as_posix()))
            plugin_root = subprocess.run([git_bash(), "-c", groups[2]["hooks"][0]["command"]], capture_output=True, text=True)
            self.assertEqual(Path(plugin_root.stdout).resolve(), root.parent.resolve())
            # A plugin's own value reaches its row through the environment, so the pure module names no plugin.
            env_value = subprocess.run([git_bash(), "-c", groups[3]["hooks"][0]["command"]], capture_output=True, text=True)
            self.assertEqual(env_value.stdout, "1")
            starts = result["hooks"]["SessionStart"]
            self.assertEqual(len(starts), 1)
            self.assertEqual(starts[0]["matcher"], "compact")
            self.assertIn("sidecar_recompact_reprompt.py", _hook_entry.line(starts[0]["hooks"][0]))
            pre = result["hooks"]["PreCompact"]
            self.assertEqual(len(pre), 1)
            self.assertEqual(_hook_entry.line(pre[0]["hooks"][0]), _hook_entry.line(starts[0]["hooks"][0]))
            with_prompt = dict(base, hooks=dict(base["hooks"], SessionStart=starts, PreCompact=pre))

            def amend_rows(merged):
                return [(event, row.get("matcher"), _hook_entry.line(hook)) for event in ("PreToolUse", "Stop")
                        for row in merged["hooks"].get(event, []) for hook in row["hooks"]
                        if "amend_delivery.py" in _hook_entry.line(hook)]

            def without_amend(merged):
                kept = {event: [dict(row, hooks=[h for h in row["hooks"] if "amend_delivery.py" not in _hook_entry.line(h)])
                                for row in rows_] for event, rows_ in merged["hooks"].items()}
                kept = {event: [r for r in rows_ if r["hooks"] or r.get("matcher") == "Read"]
                        for event, rows_ in kept.items()}
                return dict(merged, hooks={event: rows_ for event, rows_ in kept.items() if rows_})
            # Every child with a brief is promised amendment delivery (sc_read_prompt's line is unconditional), so a
            # child whose checkout predates the hook gets it from the launcher's root whatever its shape.
            for shape in ("planted", "review", "author"):
                briefed = merge(None, {}, shape=shape, armed="")[0]
                amend = amend_rows(briefed)
                self.assertEqual([(e, m) for e, m, _ in amend], [("PreToolUse", "*"), ("Stop", None)], shape)
                self.assertTrue(all(root.as_posix() in c.replace("\\", "/") for _, _, c in amend), amend)
                self.assertEqual(without_amend(briefed), with_prompt, shape)
                self.assertEqual(merge(None, {}, shape=shape, prompt="", armed="")[0], base)
            # A launcher env with MSYS_NO_PATHCONV=1 hands Python the root unconverted; the rows must still load.
            self.assertEqual([g["matcher"] for g in pre_groups(merge(MSYS_NO_PATHCONV="1")[0])],
                             ["Read", "Workflow", "*", "Read"])

    def test_a_plugin_row_sets_its_own_time_limit(self):
        """The client runs the call of a hook that it cancels. On 2026-12-25 a loaded machine took 12 to 31 s to start
        a bench arm's floor guard, so the fixed 10 s cancelled it on every one of the arm's 25 calls."""
        with tempfile.TemporaryDirectory(prefix="sidecar_adaptation_") as tmp:
            root = self.plant_launcher(tmp)
            rows = [{"matcher": "A", "command": "true", "timeout": 600}, {"matcher": "B", "command": "true"}]
            proc, _ = self.merge_proc(root, {"plugins": {"bench": "."}}, {
                "schema": 1, "core_root": ".", "entry": ".claude/stub_entry.py", "sidecar_hooks": rows})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual({g["matcher"]: g["hooks"][0]["timeout"] for g in json.loads(proc.stdout)["hooks"]["PreToolUse"]
                              if g["matcher"] in ("A", "B")}, {"A": 600, "B": 10})

    def test_an_unreadable_plugin_refuses_only_the_kinds_it_owns(self):
        """An arm launched without its escape guard is a silent safety loss; a review launch loses nothing."""
        with tempfile.TemporaryDirectory(prefix="sidecar_adaptation_") as tmp:
            root = self.plant_launcher(tmp)
            adaptation = {"plugins": {"bench": "."}}
            for shape in ("arm", "bench-score", "bench-review"):
                proc, _ = self.merge_proc(root, adaptation, None, shape=shape, armed="")
                self.assertEqual(proc.returncode, 2, (shape, proc.stderr))
                self.assertIn("bench", proc.stderr)
                self.assertIn("unreadable", proc.stderr)
            proc, base = self.merge_proc(root, adaptation, None, shape="review", armed="")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("unreadable", proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["model"], "planted")

    def test_a_plugin_not_installed_here_warns_nobody_and_still_refuses_its_own_kinds(self):
        with tempfile.TemporaryDirectory(prefix="sidecar_adaptation_") as tmp:
            root = self.plant_launcher(tmp)
            gone = str(Path(tmp) / "not_installed_here")
            profile = Path(tmp) / "workstation_profile.json"
            profile.write_text(json.dumps({"absent_plugin_roots": [gone]}), encoding="utf-8")
            launch = lambda shape: self.merge_proc(root, {"plugins": {"bench": gone}}, None, shape=shape, armed="",
                                                   WORKSTATION_PROFILE_PATH=str(profile))[0]
            proc = launch("review")
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
            proc = launch("arm")
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn(gone, proc.stderr)


class ShapeMergeProof(unittest.TestCase):
    """The shape merge decisions `launch_settings.merge` returns, in process:
    no plugin switch for any shape, only the loss floor, no arm hook, and the compaction hook survives."""

    PLUGIN_KEY = "semantic-search@dreb"

    def test_shape_merge_decisions_in_process(self):
        sys.path.insert(0, str(CLAUDE / "scripts/lib"))
        import launch_settings
        tmp = tempfile.mkdtemp(prefix="shape_merge_")
        self.addCleanup(shutil.rmtree, tmp, True)

        def merged(shape, base=""):
            text, _warnings = launch_settings.merge(base, CLAUDE, shape=shape, workdir=tmp)
            return json.loads(text) if text else {}

        def without_floor(d):
            out = json.loads(json.dumps(d))
            hooks = out.get("hooks") or {}
            rows = [g for g in hooks.get("PreToolUse") or []
                    if not any("hooks/pre_bash.py" in _hook_entry.line(h) for h in g.get("hooks", []))]
            if rows:
                hooks["PreToolUse"] = rows
            else:
                hooks.pop("PreToolUse", None)
            if hooks:
                out["hooks"] = hooks
            else:
                out.pop("hooks", None)
            return out

        def plugin_key(d):
            v = (d.get("enabledPlugins") or {}).get(self.PLUGIN_KEY, "absent")
            return str(v).lower() if v != "absent" else "absent"

        def session_hook(d):
            m = next((h.get("matcher") for h in (d.get("hooks") or {}).get("SessionStart") or []), None)
            return m or "absent"

        def floor_count(d):
            return sum(any("hooks/pre_bash.py" in _hook_entry.line(h) for h in g.get("hooks", []))
                       for g in (d.get("hooks") or {}).get("PreToolUse") or [])

        for shape in ("survey", "review", "any", "author", ""):
            self.assertEqual(plugin_key(merged(shape)), "absent", shape)
        review = merged("review")
        self.assertEqual(without_floor(review), {})
        self.assertEqual(without_floor(merged("author")), {})
        self.assertEqual(without_floor(merged("any")), {})
        self.assertEqual(floor_count(review), 1)
        base = {"hooks": {"SessionStart": [{"matcher": "compact", "hooks": [{"type": "command", "command": "x", "timeout": 15}]}]}}
        self.assertEqual(session_hook(merged("review", json.dumps(base))), "compact")


class ChildGuardsProof(unittest.TestCase):
    """A sidecar child never runs with fewer delegate guards than its dispatcher, whatever its workdir holds."""
    FLOOR = "hooks/pre_bash.py"  # the loss floor's one entry; it carries the wait guard (foreground_wait_guard)

    def merge(self, workdir):
        env = {k: v for k, v in os.environ.items() if k not in ("BENCH_ARM", "BENCH_RULER_SCOPE")}
        proc = subprocess.run([sys.executable, str(CLAUDE / "scripts/lib/launch_settings.py"), "", str(CLAUDE), "", "",
                               str(workdir), "", "", "", ""], env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip() or "{}")

    def floor_rows(self, merged):
        return [(row["matcher"], _hook_entry.line(hook)) for row in merged.get("hooks", {}).get("PreToolUse", [])
                for hook in row["hooks"] if self.FLOOR in _hook_entry.line(hook)]

    def test_a_workdir_with_no_harness_gets_the_floor_from_the_launcher_root(self):
        with tempfile.TemporaryDirectory(prefix="sidecar_childguards_") as tmp:
            rows = self.floor_rows(self.merge(Path(tmp)))
            self.assertEqual(len(rows), 1, rows)
            matcher, command = rows[0]
            self.assertEqual(matcher, "Bash|PowerShell|Monitor|TaskStop")
            self.assertNotIn("CLAUDE_PROJECT_DIR", command)
            self.assertTrue((CLAUDE / self.FLOOR).is_file())
            self.assertIn((CLAUDE / self.FLOOR).as_posix(), command)

    def test_a_workdir_whose_harness_registers_the_floor_gets_it_once(self):
        with tempfile.TemporaryDirectory(prefix="sidecar_childguards_") as tmp:
            (Path(tmp) / ".claude").mkdir()
            (Path(tmp) / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [{
                "matcher": "Bash", "hooks": [{"type": "command",
                                              "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pre_bash.py"'}]}]}}), encoding="utf-8")
            self.assertEqual(self.floor_rows(self.merge(Path(tmp))), [])

    def test_a_workdir_harness_that_predates_the_floor_still_gets_it(self):
        with tempfile.TemporaryDirectory(prefix="sidecar_childguards_") as tmp:
            (Path(tmp) / ".claude").mkdir()
            (Path(tmp) / ".claude/settings.json").write_text("{}", encoding="utf-8")
            self.assertEqual(len(self.floor_rows(self.merge(Path(tmp)))), 1)


class AmendRegistrationProof(unittest.TestCase):
    """An author child runs the amendment hook once per event: the client dedupes only identical command strings, so a
    launcher row beside the checkout's own doubles the process per tool call."""
    ROW = {"type": "command", "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/amend_delivery.py"'}

    def launcher_events(self, checkout, shape="author"):
        """The events the launcher's root registers the hook on, for a child of `checkout` (a settings dict)."""
        with tempfile.TemporaryDirectory(prefix="sidecar_amend_") as tmp:
            (Path(tmp) / ".claude").mkdir()
            (Path(tmp) / ".claude/settings.json").write_text(json.dumps(checkout), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(CLAUDE / "scripts/lib/launch_settings.py"), "", str(CLAUDE),
                                   shape, str(Path(tmp) / "brief.md"), tmp, "", "", "", ""], capture_output=True, text=True, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            merged = json.loads(proc.stdout.strip() or "{}")
            return [event for event in ("PreToolUse", "Stop") for row in merged.get("hooks", {}).get(event, [])
                    for hook in row["hooks"] if "amend_delivery.py" in _hook_entry.line(hook)]

    def registers(self, timeout):
        row = {"hooks": [dict(self.ROW, timeout=timeout)]}
        return {"hooks": {"PreToolUse": [dict(row, matcher="*")], "Stop": [row]}}

    def test_a_checkout_that_registers_the_hook_gets_no_second_copy(self):
        self.assertEqual(self.launcher_events(self.registers(600)), [])

    def test_a_checkout_without_it_gets_it_from_the_launcher_root(self):
        self.assertEqual(self.launcher_events({}), ["PreToolUse", "Stop"])

    def test_a_child_of_any_shape_with_a_brief_gets_it_from_the_launcher_root(self):
        for shape in ("review", "reader"):
            self.assertEqual(self.launcher_events({}, shape), ["PreToolUse", "Stop"], shape)
            self.assertEqual(self.launcher_events(self.registers(600), shape), [], shape)

    def test_a_checkout_with_a_shorter_bound_still_gets_the_launcher_row(self):
        self.assertEqual(self.launcher_events(self.registers(10)), ["PreToolUse", "Stop"])


if __name__ == "__main__":
    unittest.main()
