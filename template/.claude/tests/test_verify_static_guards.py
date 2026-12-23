"""verify.ps1 runs the gate's static guard set before its suites, so a guard red surfaces at a Part close."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STUB = '''param([string] $Repo, [string] $Only, [switch] $IgnoreEditor, [switch] $RetryOnly, [string] $LogicFilter,
      [string] $LogicLabel, [int] $TimeoutMs, [switch] $NoIntegration)
Write-Output "STUB only=$Only retry=$($RetryOnly.IsPresent)"
exit 0
'''
MAP = json.dumps({'schema_version': 1, 'domains': {'Prototypes': {
    'logic_partition': None, 'integration_segments': ['Tests/Integration/Prototypes']}},
    'merges': {}, 'excluded_namespaces': {}})
PASSING = 'def main():\n    return 0\n'
FAILING = 'def main():\n    print("REFCOUNT_GUARD_FINDING")\n    return 1\n'


def generic_guard_files():
    text = (ROOT / '.claude/scripts/StaticGuards.ps1').read_text(encoding='utf-8')
    return re.findall(r"=\s*'(\w+\.py)'", text)


def plant_diagnostics(repo, results):
    target = repo / '.godot/mono/temp/obj/Debug/doc_diagnostics.sarif'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({'runs': [{'results': results}]}), encoding='utf-8')


class VerifyStaticGuardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='verify_guards_'))
        scripts = self.tmp / '.claude/scripts'
        scripts.mkdir(parents=True)
        (scripts / 'gate_domain_map.json').write_text(MAP, encoding='utf-8', newline='\n')
        for src in (ROOT / '.claude/scripts').glob('*.ps1'):
            shutil.copy(src, scripts / src.name)
        hooks = self.tmp / '.claude/hooks'
        hooks.mkdir()
        self.guards = generic_guard_files()
        for name in self.guards:
            (hooks / name).write_text(PASSING, encoding='utf-8', newline='\n')
        (scripts / 'run_integration_batched.ps1').write_text(STUB, encoding='utf-8', newline='\n')
        (self.tmp / 'Tests/Logic').mkdir(parents=True)
        (self.tmp / 'Tests/Integration/Prototypes').mkdir(parents=True)

        for part in ('scripts/doc_defects.py', 'tools/cli_usage.py'):
            (self.tmp / '.claude' / part).parent.mkdir(exist_ok=True)
            shutil.copy(ROOT / '.claude' / part, self.tmp / '.claude' / part)
        plant_diagnostics(self.tmp, [])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_verify(self, *extra):
        return subprocess.run(['pwsh', '-NoProfile', '-File', str(self.tmp / '.claude/scripts/verify.ps1'),
                               '-Repo', str(self.tmp), '-Scope', 'Prototypes', '-IntegrationOnly', *extra],
                              capture_output=True, text=True)

    def test_the_gate_guard_table_is_the_one_verify_runs(self):
        self.assertIn('refcounted_free_guard.py', self.guards)

    def test_green_guards_let_the_suites_run(self):
        run = self.run_verify()
        out = run.stdout + run.stderr
        self.assertEqual(run.returncode, 0, out)
        self.assertIn('GUARDS tool_cascade=OK', out)
        self.assertIn('refcount_free=OK', out)
        self.assertIn('STUB only=Prototypes retry=False', out)

    def test_a_failing_guard_blocks_before_any_suite(self):
        (self.tmp / '.claude/hooks/refcounted_free_guard.py').write_text(FAILING, encoding='utf-8', newline='\n')
        run = self.run_verify()
        out = run.stdout + run.stderr
        self.assertEqual(run.returncode, 4, out)
        self.assertIn('refcount_free=FAIL', out)
        self.assertIn('REFCOUNT_GUARD_FINDING', out)
        self.assertIn('VERIFY=BLOCKED', out)
        self.assertNotIn('STUB', out)

    def test_a_missing_guard_blocks_as_unavailable(self):
        (self.tmp / '.claude/hooks/tool_cascade_audit.py').unlink()
        run = self.run_verify()
        out = run.stdout + run.stderr
        self.assertEqual(run.returncode, 4, out)
        self.assertIn('tool_cascade=UNAVAILABLE', out)
        self.assertNotIn('STUB', out)

    def test_the_domain_map_is_not_checked_in_a_scope_run(self):
        """The domain map is the gate's own table; the full gate runs it (tests/test_StaticGuards.py proves the
        switch). A scope run pays for a check it cannot act on, so it leaves it out even with an unmapped folder."""
        plant = self.tmp / 'Tests/Logic/ZzzUnmappedProbe'
        plant.mkdir()
        (plant / 'ZzzUnmappedProbeTests.cs').write_text(
            'namespace Sample.Tests.Logic.ZzzUnmappedProbe;\n\n[TestSuite]\npublic partial class ZzzUnmappedProbeTests\n'
            '{\n    [TestCase]\n    public void Probe() { }\n}\n', encoding='utf-8', newline='\n')
        run = self.run_verify()
        out = run.stdout + run.stderr
        self.assertEqual(run.returncode, 0, out)
        self.assertNotIn('domain_map', out)
        self.assertIn('STUB only=Prototypes retry=False', out)

    def test_a_doc_comment_defect_reds_a_green_run_by_name(self):
        plant_diagnostics(self.tmp, [{'ruleId': 'CS1734', 'level': 'warning', 'message': {'text': 'planted'},
                                      'locations': [{'physicalLocation': {
                                          'artifactLocation': {'uri': (self.tmp / 'Planted.cs').resolve().as_uri()},
                                          'region': {'startLine': 2, 'startColumn': 3}}}]}])
        run = self.run_verify()
        out = run.stdout + run.stderr
        self.assertEqual(run.returncode, 1, out)
        self.assertIn('STUB only=Prototypes', out)
        self.assertIn('FAILED_TEST=DocComment:Planted.cs:CS1734', out)
        self.assertIn('VERIFY=FAIL', out)

    def test_doc_comments_no_compile_reported_block_a_green_run(self):
        shutil.rmtree(self.tmp / '.godot')
        run = self.run_verify()
        out = run.stdout + run.stderr
        self.assertEqual(run.returncode, 4, out)
        self.assertIn('DOCS=UNREAD', out)
        self.assertIn('VERIFY=BLOCKED', out)

    def test_retry_only_continues_a_run_whose_guards_already_passed(self):
        (self.tmp / '.claude/hooks/refcounted_free_guard.py').write_text(FAILING, encoding='utf-8', newline='\n')
        run = self.run_verify('-RetryOnly')
        out = run.stdout + run.stderr
        self.assertIn('STUB only=Prototypes retry=True', out)
        self.assertNotIn('GUARDS', out)


if __name__ == '__main__':
    unittest.main()
