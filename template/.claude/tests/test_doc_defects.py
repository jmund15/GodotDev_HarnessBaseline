"""Proof: doc_defects.py names each broken doc comment the last compile reported, and never reads "none" from a
diagnostics file that is absent or came from a failed compile.

The planted file is cut from a real `dotnet build` ErrorLog (SARIF 2.1), paths replaced."""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / '.claude' / 'scripts' / 'doc_defects.py'
DIAGNOSTICS = '.godot/mono/temp/obj/Debug/doc_diagnostics.sarif'


def result(repo, path, rule='CS1734', level='warning', line=4, suppressed=False):
    row = {'ruleId': rule, 'level': level, 'message': {'text': f'planted {rule}'},
           'locations': [{'physicalLocation': {'artifactLocation': {'uri': (repo / path).as_uri()},
                                               'region': {'startLine': line, 'startColumn': 39, 'endLine': line,
                                                          'endColumn': 43}}}]}
    if suppressed:
        row['suppressions'] = [{'kind': 'inSource', 'properties': {'suppressionType': 'Pragma Directive'}}]
    return row


def plant(repo, results):
    target = repo / DIAGNOSTICS
    target.parent.mkdir(parents=True, exist_ok=True)
    document = {'$schema': 'http://json.schemastore.org/sarif-2.1.0', 'version': '2.1.0',
                'runs': [{'results': results, 'tool': {'driver': {'name': 'Microsoft (R) Visual C# Compiler'}}}]}
    # The compiler writes a byte-order mark.
    target.write_bytes(json.dumps(document).encode('utf-8-sig'))


def run(repo):
    done = subprocess.run([sys.executable, str(TOOL), str(repo)], capture_output=True, text=True, encoding='utf-8')
    lines = done.stdout.splitlines()
    return done.returncode, lines, [line for line in lines if line.startswith('FAILED_TEST=')], done.stdout + done.stderr


def test_each_defect_is_named_once_by_file_and_code(tmp_path):
    repo = tmp_path / 'check out'
    plant(repo, [result(repo, 'Global/Planted.cs'), result(repo, 'Global/Planted.cs', line=9),
                 result(repo, 'Global/Other File.cs', rule='CS1574'),
                 result(repo, 'Global/Planted.cs', rule='CS0419'),
                 result(repo, 'Global/Hushed.cs', suppressed=True),
                 result(repo, 'Global/Note.cs', rule='CA1822', level='note'),
                 result(repo, 'Global/Undocumented.cs', rule='CS1591'),
                 result(repo, 'addons/debug_draw_3d/Vendor.cs'), result(repo, 'addons/examples_dd3d/Vendor.cs')])
    code, lines, named, output = run(repo)
    assert code == 1, output
    assert lines[0] == 'DOCS=FAIL n=4', output
    assert named == ['FAILED_TEST=DocComment:Global/Other File.cs:CS1574', 'FAILED_TEST=DocComment:Global/Planted.cs:CS0419',
                     'FAILED_TEST=DocComment:Global/Planted.cs:CS1734'], output
    assert sum('(9,39): warning CS1734' in line for line in lines) == 1, output


def test_a_compile_with_no_defect_is_ok(tmp_path):
    plant(tmp_path, [result(tmp_path, 'A.cs', rule='CA1822', level='note'), result(tmp_path, 'A.cs', suppressed=True)])
    code, lines, _, output = run(tmp_path)
    assert (code, lines) == (0, ['DOCS=OK']), output


def test_no_diagnostics_file_is_unread(tmp_path):
    code, lines, _, output = run(tmp_path)
    assert code == 2 and lines[0].startswith('DOCS=UNREAD'), output
    assert 'doc_diagnostics.sarif' in output, output


def test_a_failed_compile_is_unread(tmp_path):
    """A compile that stopped on an error reports no doc warning for the code it never reached."""
    plant(tmp_path, [result(tmp_path, 'B.cs', rule='CS1525', level='error')])
    code, lines, _, output = run(tmp_path)
    assert code == 2 and lines[0].startswith('DOCS=UNREAD'), output


def test_an_unparseable_file_is_unread(tmp_path):
    target = tmp_path / DIAGNOSTICS
    target.parent.mkdir(parents=True)
    target.write_bytes(b'{"runs": [')
    code, lines, _, output = run(tmp_path)
    assert code == 2 and lines[0].startswith('DOCS=UNREAD'), output
