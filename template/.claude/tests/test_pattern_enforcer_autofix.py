"""Computed C# attributes reach the Edit/Write input; other denials stay intact."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'hooks'))
import pattern_enforcer as pe


def test_required_export_fix():
    content = '[Export]\npublic Node Thing = null!;\n'
    fixed, notes = pe.fixes(content, 'Scripts/Thing.cs')
    assert fixed == '[Export, RequiredExport]\npublic Node Thing = null!;\n'
    assert 'ValidateRequiredExports()' in ' '.join(notes) and 'T?' in ' '.join(notes)
    assert pe.fixes(fixed, 'Scripts/Thing.cs') == (fixed, [])


def test_property_export_fix():
    content = '[Export] public Node Thing { get; set; } = null!;'
    fixed, notes = pe.fixes(content, 'Scripts/Thing.cs')
    assert fixed == content.replace('[Export]', '[Export, RequiredExport]')
    assert notes


def test_uninitialized_property_does_not_borrow_the_next_members_null():
    content = ('[Export] public bool VerboseLog { get; set; }\n'
               '[Export] public float Depth { get; set; }\n'
               'private Node _body = null!;\n')
    assert pe.fixes(content, 'Scripts/Thing.cs') == (content, [])


def test_resource_fix_not_node():
    content = '[GlobalClass]\npublic partial class Thing : Resource {}\n'
    fixed, notes = pe.fixes(content, 'Scripts/Thing.cs')
    assert fixed == content.replace('[GlobalClass]', '[GlobalClass, Tool]')
    assert notes and pe.fixes(fixed, 'Scripts/Thing.cs') == (fixed, [])
    node = content.replace(': Resource', ': Node')
    assert pe.fixes(node, 'Scripts/Thing.cs') == (node, [])


def test_optional_comments_and_existing_attributes_pass():
    for content in ['[Export] public Node? Thing = null;',
                    '[Export] public Node? Thing = null!;',
                    '// [Export] public Node Thing = null!;',
                    'var text = "[Export] public Node Thing = null!;";',
                    '[RequiredExport]\n[Export] public Node Thing = null!;',
                    '[Tool]\n[GlobalClass]\npublic partial class Thing : Resource {}']:
        assert pe.fixes(content, 'Scripts/Thing.cs') == (content, [])
    content = '[Export] public Node Thing = null!;'
    assert pe.fixes(content, 'notes.md') == (content, [])


def test_write_channel():
    payload = {'tool_name': 'Write', 'tool_input': {'file_path': 'Scripts/Thing.cs',
                'content': '[Export] public Node Thing = null!;'}}
    result = pe.process(payload)
    assert not result.get('block'), result
    assert '[Export, RequiredExport]' in result['updatedInput']['content']
    assert 'ValidateRequiredExports()' in result['context']


def test_edit_leaves_lines_it_did_not_write(tmp_path):
    path = tmp_path / 'Thing.cs'
    path.write_text('[Export] public Node Thing = null!;\n// old\n', encoding='utf-8')
    elsewhere = {'file_path': str(path), 'old_string': '// old', 'new_string': '// new'}
    assert pe.process({'tool_name': 'Edit', 'tool_input': elsewhere}) is None
    quoted = {'file_path': str(path), 'old_string': '[Export] public Node Thing = null!;',
              'new_string': '[Export] public Node Thing = null!;\n[Export] public Node Other = null!;'}
    result = pe.process({'tool_name': 'Edit', 'tool_input': quoted})
    assert result['updatedInput'] == dict(quoted, new_string=(
        '[Export] public Node Thing = null!;\n[Export, RequiredExport] public Node Other = null!;'))


def test_uncorrectable_code_still_blocks():
    result = pe.process({'tool_name': 'Write', 'tool_input': {
        'file_path': 'Scripts/Thing.cs', 'content': 'GD.' + 'Print("x");'}})
    assert result.get('block'), result


if __name__ == '__main__':
    import tempfile
    failures = []
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            try:
                if name == 'test_edit_leaves_lines_it_did_not_write':
                    with tempfile.TemporaryDirectory() as tmp:
                        fn(Path(tmp))
                else:
                    fn()
                print('ok ' + name)
            except Exception as exc:
                failures.append(name)
                print('FAIL %s: %r' % (name, exc))
    print('%d failed' % len(failures))
    sys.exit(bool(failures))
