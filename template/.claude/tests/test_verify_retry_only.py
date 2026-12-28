"""verify.ps1 -RetryOnly reaches the integration batch runner, the step its budget-exceeded line names."""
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


def plant_diagnostics(repo, results):
    target = repo / '.godot/mono/temp/obj/Debug/doc_diagnostics.sarif'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({'runs': [{'results': results}]}), encoding='utf-8')


class VerifyRetryOnlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='verify_retry_'))
        scripts = self.tmp / '.claude/scripts'
        scripts.mkdir(parents=True)
        shutil.copy(ROOT / '.claude/scripts/verify.ps1', scripts / 'verify.ps1')
        # A map that matches this fixture's Tests tree: the gate's static guards check the map against the tree.
        (scripts / 'gate_domain_map.json').write_text(json.dumps({
            'schema_version': 1, 'domains': {'Prototypes': {'logic_partition': None,
                                                           'integration_segments': ['Tests/Integration/Prototypes']}},
            'merges': {}, 'excluded_namespaces': {}}), encoding='utf-8', newline='\n')
        (self.tmp / 'Tests/Logic').mkdir(parents=True)
        (self.tmp / 'Tests/Integration/Prototypes').mkdir(parents=True)
        for src in (ROOT / '.claude/scripts').glob('*.ps1'):
            shutil.copy(src, scripts / src.name)
        (self.tmp / '.claude/hooks').mkdir()
        guards = re.findall(r"=\s*'(\w+\.py)'", (ROOT / '.claude/scripts/StaticGuards.ps1').read_text(encoding='utf-8'))
        for name in guards:
            (self.tmp / '.claude/hooks' / name).write_text('def main():\n    return 0\n', encoding='utf-8', newline='\n')
        (scripts / 'run_integration_batched.ps1').write_text(STUB, encoding='utf-8', newline='\n')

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

    def test_retry_only_is_forwarded(self):
        run = self.run_verify('-RetryOnly')
        self.assertIn('STUB only=Prototypes retry=True', run.stdout, run.stdout + run.stderr)

    def test_a_scope_run_is_one_batch_runner_call_for_both_tiers(self):
        """Two calls would take the checkout twice and build twice."""
        scripts = self.tmp / '.claude/scripts'
        (scripts / 'gate_domain_map.json').write_text(json.dumps({
            'schema_version': 1, 'domains': {'Prototypes': {'logic_partition': 'Prototypes',
                                                           'integration_segments': ['Tests/Integration/Prototypes']}},
            'merges': {}, 'excluded_namespaces': {}}), encoding='utf-8', newline='\n')
        (self.tmp / 'Tests/Logic/Prototypes').mkdir()
        (scripts / 'run_integration_batched.ps1').write_text(
            STUB.replace('Write-Output "STUB', 'Write-Output "STUB logic=$LogicFilter label=$LogicLabel none=$($NoIntegration.IsPresent)'),
            encoding='utf-8', newline='\n')
        (scripts / 'run_test_suite.ps1').write_text('Write-Output "SUITE CALL"\nexit 0\n', encoding='utf-8', newline='\n')
        command = ['pwsh', '-NoProfile', '-File', str(scripts / 'verify.ps1'), '-Repo', str(self.tmp), '-Scope', 'Prototypes']
        for extra, only, none in (([], 'Prototypes', 'False'), (['-LogicOnly'], '', 'True')):
            out = subprocess.run(command + extra, capture_output=True, text=True).stdout
            calls = [line for line in out.splitlines() if line.startswith('STUB') or line == 'SUITE CALL']
            self.assertEqual(calls, [f'STUB logic=(FullyQualifiedName~Tests.Logic.Prototypes) label=verify-Prototypes '
                                     f'none={none} only={only} retry=False'], out)

    def test_plain_run_does_not_retry(self):
        run = self.run_verify()
        self.assertIn('STUB only=Prototypes retry=False', run.stdout, run.stdout + run.stderr)

    def test_a_library_that_does_not_build_alone_fails_the_run(self):
        """The game's build compiles the library's files too, so an error only the library's own project shows is new here."""
        self.assertNotIn('LIBRARY=', self.run_verify().stdout, 'a checkout with no library has nothing to build')
        library = self.tmp / 'Jmodot/Jmodot.csproj'
        library.parent.mkdir()
        for body, code, line in (('<Target Name="Build" />', 0, 'LIBRARY=OK'),
                                 ('<Target Name="Build"><Error Code="CS0419" Text="ambiguous cref" /></Target>', 1, 'error CS0419')):
            library.write_text(f'<Project>{body}<Target Name="Restore" /></Project>', encoding='utf-8')
            run = self.run_verify()
            self.assertEqual(run.returncode, code, run.stdout + run.stderr)
            self.assertIn(line, run.stdout)


if __name__ == '__main__':
    unittest.main()
