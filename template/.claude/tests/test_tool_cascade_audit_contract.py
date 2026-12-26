#!/usr/bin/env python3
"""Contract proof for .claude/hooks/tool_cascade_audit.py.

Plants a one-file project with a [GlobalClass] Resource that lacks [Tool]: the audit exits 1 and names it (blanket-on-Resources gap).
The same class with [Tool] exits 0. With a submodule not checked out it judges nothing and keeps the class list. Runs with
--root on its temp root and writes only there.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from _module_closure import copy_closure  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RESOURCE = """using Godot;

[GlobalClass%s]
public partial class Thing : Resource
{
}
"""


class ToolCascadeAuditContract(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="tool-cascade-audit-contract-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        hooks = self.temp / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        copy_closure(self.temp / ".claude", "hooks/tool_cascade_audit.py")
        (self.temp / "project.godot").write_text("config_version=5\n", encoding="utf-8")
        scripts = self.temp / "Scripts"
        scripts.mkdir()
        self.resource = scripts / "Thing.cs"

    def audit(self):
        return subprocess.run([sys.executable, str(self.temp / ".claude" / "hooks" / "tool_cascade_audit.py"),
                               "--root", str(self.temp)],
                              cwd=self.temp, capture_output=True, text=True, encoding="utf-8",
                              errors="replace")

    def test_global_class_resource_without_tool_fails_the_audit(self):
        self.resource.write_text(RESOURCE % "", encoding="utf-8")
        done = self.audit()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Thing", done.stdout)

    def test_a_declaration_with_more_on_its_line_is_still_judged(self):
        for tail in (" { }", " // a pure data key", ";"):
            with self.subTest(tail=tail):
                self.resource.write_text("[GlobalClass]\npublic partial class Thing : Resource%s\n" % tail, encoding="utf-8")
                done = self.audit()
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("Thing", done.stdout)

    def test_global_class_resource_with_tool_passes_the_audit(self):
        self.resource.write_text(RESOURCE % ", Tool", encoding="utf-8")
        done = self.audit()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.temp / ".claude" / "hooks" / "tool_resource_classes.txt").is_file())

    def test_a_framework_resource_without_tool_fails_the_audit(self):
        framework = self.temp / "Jmodot"
        framework.mkdir()
        (framework / "Verb.cs").write_text(RESOURCE.replace("Thing", "Verb") % "", encoding="utf-8")
        done = self.audit()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Verb", done.stdout)

    def test_a_test_or_addon_resource_without_tool_is_not_judged(self):
        for folder in ("Tests", "addons"):
            (self.temp / folder).mkdir()
            (self.temp / folder / "Double.cs").write_text(RESOURCE % "", encoding="utf-8")
        done = self.audit()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_submodule_not_checked_out_fails_the_audit_and_keeps_the_class_list(self):
        self.resource.write_text(RESOURCE % ", Tool", encoding="utf-8")
        (self.temp / ".gitmodules").write_text('[submodule "Lib"]\n\tpath = Lib\n\turl = ../lib\n', encoding="utf-8")
        (self.temp / "Lib").mkdir()
        classes = self.temp / ".claude" / "hooks" / "tool_resource_classes.txt"
        classes.write_text("LibResource\n", encoding="utf-8")
        done = self.audit()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("git submodule update", done.stdout)
        self.assertEqual(classes.read_text(encoding="utf-8"), "LibResource\n")
        (self.temp / "Lib" / "LibResource.cs").write_text("public partial class LibResource : Resource\n{\n}\n", encoding="utf-8")
        self.assertEqual(self.audit().returncode, 0)


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
