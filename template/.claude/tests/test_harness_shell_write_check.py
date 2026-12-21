"""Re-runnable proof for hooks/harness_shell_write_check.py: a shell call that changed a governed harness file while
`instruction_quality` was not in context gets a post-call advisory naming the file; a call with the skill loaded, or
one that changed nothing governed, stays silent.

Each case drives the real dispatchers: `pre_bash_dispatch.decide_text` before the call's own work and
`post_edit_dispatch.dispatch` after it, against a planted repository and a planted hook-state directory. The
unreadable-path write is the s9j12 shape: a script on disk that takes the harness root as an argument and joins
the target at run time, which no command-text parse can decide.

    python3 .claude/tests/test_harness_shell_write_check.py
"""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(HERE, "..", "hooks")
for _path in (HERE, HOOKS):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import _compaction_record  # noqa: E402
import _hook_call  # noqa: E402
import _hook_state  # noqa: E402
import _settings_probe  # noqa: E402
import harness_edit_skill_reminder  # noqa: E402
import post_edit_dispatch  # noqa: E402
import pre_bash_dispatch  # noqa: E402

SKILL = "instruction_quality"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid"]
EDIT_SCRIPT = (
    "import os, sys\n"
    "root = sys.argv[1]\n"
    "for name in sys.argv[2:]:\n"
    "    with open(os.path.join(root, *name.split('/')), 'a', encoding='utf-8') as fh:\n"
    "        fh.write('\\nedited\\n')\n"
)


def _git(repo, *args):
    subprocess.run(GIT + list(args), cwd=repo, check=True, capture_output=True)


def _build_template(base):
    repo = os.path.join(base, "template")
    files = {
        ".gitignore": ".claude/scratch/\n",
        ".claude/skills/instruction_quality/SKILL.md": "---\ndescription: x\n---\nskill body\n",
        ".claude/reference/a.md": "# a\n",
        ".claude/commands/b.md": "# b\n",
        ".claude/hooks/x.py": "x = 1\n",
        "tools_ed.py": EDIT_SCRIPT,
    }
    for rel, text in files.items():
        path = os.path.join(repo, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    os.makedirs(os.path.join(repo, ".claude", "scratch", "drive"), exist_ok=True)
    with open(os.path.join(repo, ".claude", "scratch", "drive", "ed.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(EDIT_SCRIPT)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


class ShellWriteCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp(prefix="hswc_")
        cls.template = _build_template(cls.base)
        cls.counter = 0

    def setUp(self):
        type(self).counter += 1
        self.repo = os.path.join(self.base, "case%d" % self.counter)
        _hook_call.copy_repo(self.template, self.repo)
        self.state = os.path.join(self.base, "state%d" % self.counter)
        os.makedirs(self.state)
        saved = dict(os.environ)
        os.environ.update(CLAUDE_PROJECT_DIR=self.repo, HARNESS_HOOK_STATE_DIR=self.state)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.claude = os.path.join(self.repo, ".claude").replace("\\", "/")

    def load_skill(self, session):
        digest = _compaction_record.skill_file_digest(SKILL, self.repo)
        _hook_state.mark_skill_in_context(session, SKILL, digest=digest)

    def payload(self, event, command, tool="Bash", session="shgate01", agent=None, tuid="toolu_1"):
        body = {"hook_event_name": event, "session_id": session, "tool_name": tool, "cwd": self.repo,
                "tool_use_id": tuid, "tool_input": {"command": command}}
        if agent:
            body["agent_id"] = agent
        if event == "PostToolUse":
            body["tool_response"] = {"stdout": "", "stderr": "", "interrupted": False}
        return body

    def before(self, command, **kw):
        out, _note = pre_bash_dispatch.decide_text(json.dumps(self.payload("PreToolUse", command, **kw)))
        decision = ((out or {}).get("hookSpecificOutput") or {}).get("permissionDecision")
        self.assertNotEqual(decision, "deny", "the call must reach its work: %s" % out)

    def after(self, command, **kw):
        """The additionalContext the post dispatch emits for the call, "" when none."""
        code, stdout, stderr = post_edit_dispatch.dispatch(self.payload("PostToolUse", command, **kw))
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("Traceback", stderr)
        if not stdout:
            return ""
        out = json.loads(stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PostToolUse")
        return out["additionalContext"]

    def run_script(self, *names, root=None):
        script = os.path.join(self.claude, "scratch", "drive", "ed.py")
        subprocess.run([sys.executable, script, root or self.claude, *names], check=True, capture_output=True)

    def command(self):
        return "cd %s && python3 scratch/drive/ed.py . reference/a.md" % self.claude

    # --- the s9j12 shape ---

    def test_computed_path_write_unloaded_advises(self):
        command = self.command()
        self.before(command)
        self.run_script("reference/a.md")
        context = self.after(command)
        self.assertIn(".claude/reference/a.md", context)
        self.assertIn(SKILL, context)

    def test_variable_path_write_the_text_guard_leaves_advises(self):
        command = 'echo more >> "$CLAUDE_PROJECT_DIR/.claude/reference/a.md"'
        self.before(command)
        with open(os.path.join(self.claude, "reference", "a.md"), "a", encoding="utf-8") as fh:
            fh.write("more\n")
        context = self.after(command)
        self.assertIn(".claude/reference/a.md", context)
        self.assertIn(SKILL, context)

    def test_command_naming_no_artifact_folder_is_still_checked(self):
        command = "cd %s && python3 ../tools_ed.py . reference/a.md" % self.claude
        probe = self.payload("PostToolUse", command)
        self.assertFalse(post_edit_dispatch.may_write_artifact(probe), "the case must meet the artifact early return")
        self.before(command)
        subprocess.run([sys.executable, os.path.join(self.repo, "tools_ed.py"), self.claude, "reference/a.md"],
                       check=True, capture_output=True)
        self.assertIn(".claude/reference/a.md", self.after(command))

    def test_powershell_tool_is_checked(self):
        command = "python3 scratch/drive/ed.py . reference/a.md"
        self.before(command, tool="PowerShell")
        self.run_script("reference/a.md")
        self.assertIn(".claude/reference/a.md", self.after(command, tool="PowerShell"))

    def test_new_untracked_governed_file_advises(self):
        command = self.command()
        self.before(command)
        with open(os.path.join(self.claude, "reference", "fresh.md"), "w", encoding="utf-8") as fh:
            fh.write("# fresh\n")
        self.assertIn(".claude/reference/fresh.md", self.after(command))

    def test_each_changed_file_is_named(self):
        command = self.command()
        self.before(command)
        self.run_script("reference/a.md", "commands/b.md")
        context = self.after(command)
        self.assertIn(".claude/reference/a.md", context)
        self.assertIn(".claude/commands/b.md", context)

    # --- silent cases ---

    def test_loaded_skill_is_silent_and_takes_no_snapshot(self):
        self.load_skill("shgate01")
        command = self.command()
        self.before(command)
        import harness_shell_write_check
        self.assertEqual(os.listdir(harness_shell_write_check.snapshot_dir()) if os.path.isdir(
            harness_shell_write_check.snapshot_dir()) else [], [])
        self.run_script("reference/a.md")
        self.assertEqual(self.after(command), "")

    def test_skill_loaded_during_the_call_is_silent(self):
        command = self.command()
        self.before(command)
        self.run_script("reference/a.md")
        self.load_skill("shgate01")
        self.assertEqual(self.after(command), "")

    def test_subagent_needs_its_own_load(self):
        self.load_skill("shgate01")
        command = self.command()
        self.before(command, agent="agent01")
        self.run_script("reference/a.md")
        self.assertIn(".claude/reference/a.md", self.after(command, agent="agent01"))

    def test_ungoverned_changes_are_silent(self):
        command = self.command()
        self.before(command)
        self.run_script("hooks/x.py", "scratch/note.txt")
        with open(os.path.join(self.claude, "scratch", "drive", "state.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        self.assertEqual(self.after(command), "")

    def test_call_that_changes_nothing_is_silent_and_leaves_no_snapshot(self):
        import harness_shell_write_check
        command = "git status --short"
        self.before(command)
        self.assertEqual(self.after(command), "")
        folder = harness_shell_write_check.snapshot_dir()
        self.assertEqual(os.listdir(folder) if os.path.isdir(folder) else [], [])

    def test_content_that_git_put_in_place_is_silent(self):
        command = "git commit -am work"
        self.before(command)
        self.run_script("reference/a.md")
        _git(self.repo, "commit", "-q", "-a", "-m", "work")
        self.assertEqual(self.after(command), "")

    def test_peer_gated_edit_in_the_window_is_silent(self):
        self.load_skill("peer0001")
        command = "git status --short"
        self.before(command)
        target = os.path.join(self.claude, "reference", "a.md")
        gate = harness_edit_skill_reminder.process({
            "tool_name": "Edit", "session_id": "peer0001", "cwd": self.repo,
            "tool_input": {"file_path": target, "old_string": "a", "new_string": "b"}})
        self.assertFalse((gate or {}).get("deny"), gate)
        self.run_script("reference/a.md")
        self.assertEqual(self.after(command), "")

    def test_peer_write_with_no_gate_pass_is_the_known_limit(self):
        command = "git status --short"
        self.before(command)
        self.run_script("reference/a.md")
        self.assertIn(".claude/reference/a.md", self.after(command))

    def test_gate_record_older_than_the_window_does_not_excuse(self):
        import harness_shell_write_check
        target = os.path.join(self.claude, "reference", "a.md")
        long_ago = time.time_ns() - 3600 * 10**9
        harness_shell_write_check.note_gated_edit(target, now=long_ago)
        command = self.command()
        self.before(command)
        self.run_script("reference/a.md")
        self.assertIn(".claude/reference/a.md", self.after(command))

    # --- bounded state ---

    def test_parallel_calls_keep_their_own_windows(self):
        first, second = self.command(), self.command() + " "
        self.before(first, tuid="toolu_a")
        self.run_script("reference/a.md")
        self.before(second, tuid="toolu_b")
        self.run_script("commands/b.md")
        later = self.after(second, tuid="toolu_b")
        self.assertIn(".claude/commands/b.md", later)
        self.assertNotIn(".claude/reference/a.md", later)
        earlier = self.after(first, tuid="toolu_a")
        self.assertIn(".claude/reference/a.md", earlier)

    def test_orphan_snapshot_is_swept_at_the_next_snapshot(self):
        import harness_shell_write_check
        folder = harness_shell_write_check.snapshot_dir()
        os.makedirs(folder, exist_ok=True)
        orphan = os.path.join(folder, "orphan.json")
        with open(orphan, "w", encoding="utf-8") as fh:
            fh.write("{}")
        old = time.time() - 3 * harness_shell_write_check.RECORD_TTL_S
        os.utime(orphan, (old, old))
        self.before(self.command())
        self.assertFalse(os.path.exists(orphan))

    def test_gate_records_are_pruned_by_age(self):
        import harness_shell_write_check
        now = time.time_ns()
        harness_shell_write_check.note_gated_edit("C:/x/.claude/reference/old.md", now=now - 3600 * 10**9)
        harness_shell_write_check.note_gated_edit("C:/x/.claude/reference/new.md", now=now)
        records = json.load(open(harness_shell_write_check.gate_record_path(), encoding="utf-8"))
        self.assertEqual(len(records), 1)

    # --- wiring and crash class ---

    def test_wired_in_both_dispatchers_and_the_post_matcher_names_powershell(self):
        import harness_shell_write_check
        self.assertIn(harness_shell_write_check, [module for module, _ in pre_bash_dispatch.HOOKS])
        self.assertIn("harness_shell_write_check", [entry[0] for entry in post_edit_dispatch.CHAIN])
        settings = _settings_probe.settings(os.path.join(HERE, ".."))
        matchers = [group["matcher"] for group in settings["hooks"]["PostToolUse"] for hook in group["hooks"]
                    if "post_edit_dispatch.py" in hook["command"]]
        self.assertTrue(matchers and all("PowerShell" in m.split("|") for m in matchers), matchers)

    def test_post_dispatcher_runs_spawned_without_a_snapshot(self):
        body = json.dumps(self.payload("PostToolUse", self.command()))
        done = subprocess.run([sys.executable, os.path.join(HOOKS, "post_edit_dispatch.py")], input=body,
                              capture_output=True, text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(done.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
