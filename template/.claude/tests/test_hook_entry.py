"""hooks/_hook_entry.py: the two forms of one registration read alike."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _hook_entry  # noqa: E402

SHELL = {"command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/x.py" --part 1'}
EXEC = {"command": "python3", "args": ["${CLAUDE_PROJECT_DIR}/.claude/hooks/x.py", "--part", "1"]}
FOLDER = "C:/a folder/repo"


class HookEntry(unittest.TestCase):
    def test_an_exec_entry_reads_as_the_shell_entry_it_replaced(self):
        self.assertEqual(_hook_entry.line(EXEC), _hook_entry.line(SHELL))
        self.assertEqual(_hook_entry.line(SHELL), SHELL["command"])

    def test_both_forms_start_the_same_words_with_the_folder_filled_in(self):
        words = ["python3", FOLDER + "/.claude/hooks/x.py", "--part", "1"]
        self.assertEqual(_hook_entry.argv(EXEC, FOLDER), words)
        self.assertEqual(_hook_entry.argv(SHELL, FOLDER), words)

    def test_a_windows_folder_is_filled_in_with_forward_slashes(self):
        self.assertEqual(_hook_entry.argv(EXEC, "C:\\repo")[1], "C:/repo/.claude/hooks/x.py")


if __name__ == "__main__":
    unittest.main()
