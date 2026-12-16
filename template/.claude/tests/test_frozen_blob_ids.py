"""A blob id that a later step resolves must be stored when it is computed.

`git hash-object` without `-w` only computes an id. A tool that records that id for a later reader (a review
ledger row, a fold snapshot) strands it the moment the file moves on: the object was never written and the disk
no longer holds the bytes. Every unwritten hash-object call site therefore sits on COMPARE_ONLY with the reason it
is only ever compared against a fresh hash; a new call site must either pass `-w` or join that list.

What counts as a call site is what the code runs, never a word that reads like one: in Python a string constant
that IS the command word (a docstring or a dict key never runs as one, and neither does a message that mentions
it), and in a shell, PowerShell or JavaScript file a line outside that language's comments.
"""
import ast
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNED = [".claude/tools", ".claude/hooks", ".claude/scripts", ".claude/workflows"]
CALL = re.compile(r"hash-object")
# path -> a text fragment of the call line; each is compared with a fresh hash in the same run, never resolved later.
COMPARE_ONLY = {
    ".claude/hooks/_delete_rule.py": 'ids = run(["hash-object", "--stdin-paths"]',
    ".claude/hooks/dangerous_shell_guard.py": 'work = run_git(["hash-object", "--"] + paths, root, git_env)',
    ".claude/scripts/TreeDigest.ps1": "hash-object --stdin-paths",
    ".claude/tools/citer_coverage.py": '"hash-object", str(subject)',
    ".claude/tools/citers.py": 'git(repo, "hash-object", str(plan))',
    ".claude/tools/review_snapshot.py": '["hash-object", "--stdin-paths"]',
}
WORD = "hash-object"


def names_a_subcommand(text):
    """True when every `hash-object` on the line is a table key (`"hash-object": ...`), not an argument or a
    command word: a dispatch table lists the subcommand, it never invokes it."""
    return all(re.match(r"""["']?\s*:""", text[m.end():].lstrip())
               for m in re.finditer(r"hash-object", text))


def command_word_lines(source):
    """Line numbers (1-based) where Python code holds `hash-object` as a whole string constant — the command word
    of a call or an argument list. A docstring or a dict key names it without running it, and a message that
    mentions it carries the word inside a longer or formatted string."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    prose = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                prose.update(range(first.lineno, first.end_lineno + 1))
        if isinstance(node, ast.Dict):
            prose.update(key.lineno for key in node.keys if isinstance(key, ast.Constant))
    # A membership table lists the word to ask whether another word is it: a set literal, or the collection a
    # `set(...)`/`frozenset(...)` call builds. Its elements never run.
    tables = [node for node in ast.walk(tree) if isinstance(node, ast.Set)]
    tables += [arg for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
               and node.func.id in ("set", "frozenset") for arg in node.args
               if isinstance(arg, (ast.Tuple, ast.List, ast.Set))]
    listed = {id(element) for table in tables for element in table.elts}
    # A comparison (`sub == "hash-object"`, `word in rest`) tests a word the caller already holds.
    listed.update(id(operand) for node in ast.walk(tree) if isinstance(node, ast.Compare)
                  for operand in [node.left, *node.comparators])
    return {node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == WORD and id(node) not in listed} - prose


def comment_lines(lines, suffix):
    """1-based line numbers a source file's comments span, by its own language's syntax: `#` in a shell and a
    PowerShell file, a `<# #>` block in PowerShell, `//` and `/* */` in JavaScript."""
    pairs = {"#": None} if suffix == ".sh" else (("<#", "#>"), ("#", None)) if suffix == ".ps1" \
        else (("//", None), ("/*", "*/"))
    out, closing = set(), ""
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if closing:
            out.add(number)
            closing = "" if closing in text else closing
            continue
        for opener, closer in pairs:
            if text.startswith(opener):
                out.add(number)
                closing = closer if closer and closer not in text[len(opener):] else ""
                break
    return out


def unwritten_calls(root, scanned=SCANNED):
    """[(path, line)] of every hash-object call line with no -w that COMPARE_ONLY does not name."""
    out = []
    for rel in scanned:
        base = Path(root) / rel
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in (".py", ".ps1", ".sh", ".js", ".mjs") or not path.is_file():
                continue
            key = path.relative_to(root).as_posix()
            source = path.read_text(encoding="utf-8", errors="replace")
            if not CALL.search(source):
                continue
            lines = source.splitlines()
            if path.suffix == ".py":
                candidates = [(number, lines[number - 1].strip()) for number in sorted(command_word_lines(source))]
            else:
                prose = comment_lines(lines, path.suffix)
                candidates = [(number, line.strip()) for number, line in enumerate(lines, 1)
                              if number not in prose and CALL.search(line) and not names_a_subcommand(line.strip())]
            for _number, text in candidates:
                if re.search(r"""(?:^|[\s"'\[,])-w(?:$|[\s"',\]])""", text):
                    continue
                if COMPARE_ONLY.get(key) and COMPARE_ONLY[key] in text:
                    continue
                out.append((key, text))
    return out


class FrozenBlobIds(unittest.TestCase):
    def test_every_unwritten_hash_object_is_compare_only(self):
        self.assertEqual(unwritten_calls(ROOT), [],
                         "pass -w where the id is recorded for a later reader; add a compare-only site to "
                         "COMPARE_ONLY with its reason")

    def test_every_compare_only_entry_still_matches_a_call(self):
        for rel, fragment in COMPARE_ONLY.items():
            self.assertIn(fragment, (ROOT / rel).read_text(encoding="utf-8"), f"stale COMPARE_ONLY entry: {rel}")

    def test_a_planted_recorder_without_w_is_caught_and_with_w_is_not(self):
        with tempfile.TemporaryDirectory() as td:
            tools = Path(td) / ".claude/tools"
            tools.mkdir(parents=True)
            (tools / "recorder.py").write_text('blob = git(root, "hash-object", "--", path)\n', encoding="utf-8")
            (tools / "stored.py").write_text('blob = git(root, "hash-object", "-w", "--", path)\n', encoding="utf-8")
            (tools / "described.py").write_text(
                'def store(paths):\n    """Ids for `paths`, written in one `hash-object` call.\n'
                '    Each id is one hash-object row."""\n    return git("hash-object", "-w", "--stdin-paths")\n',
                encoding="utf-8")
            found = unwritten_calls(td, [".claude/tools"])
        self.assertEqual([p for p, _ in found], [".claude/tools/recorder.py"])

    def test_prose_that_never_runs_is_no_call_site(self):
        """A message string, a JavaScript `//` or `/* */` comment and a PowerShell `<# #>` block all name the verb
        without running it; only the real recorder line is a site."""
        with tempfile.TemporaryDirectory() as td:
            tools = Path(td) / ".claude/tools"
            tools.mkdir(parents=True)
            (tools / "recorder.py").write_text('blob = git(root, "hash-object", "--", path)\n', encoding="utf-8")
            (tools / "message.py").write_text(
                'def store(paths):\n    errors.append("git hash-object failed for %s" % paths)\n'
                '    raise ValueError(f"git hash-object failed: {paths}")\n', encoding="utf-8")
            (tools / "notes.js").write_text(
                "// ids come from `git hash-object --stdin-paths`\nconst found = 1;\n"
                "/* a hash-object call without -w */\nconst other = 2;\n", encoding="utf-8")
            (tools / "block.ps1").write_text(
                "<#\ngit hash-object --stdin-paths\n#>\n$found = 1\n", encoding="utf-8")
            found = unwritten_calls(td, [".claude/tools"])
        self.assertEqual([p for p, _ in found], [".claude/tools/recorder.py"])


    def test_a_membership_table_of_subcommand_names_is_no_call_site(self):
        """A set or frozenset that lists git subcommands asks whether a word is one; it never runs it. A list or an
        argument that holds the word runs it."""
        with tempfile.TemporaryDirectory() as td:
            tools = Path(td) / ".claude/tools"
            tools.mkdir(parents=True)
            (tools / "table.py").write_text(
                'INSIDE = frozenset((\n    "status", "log",\n    "hash-object", "write-tree",\n))\n'
                'READS = {"cat-file", "hash-object"}\nOTHER = set(["hash-object"])\n', encoding="utf-8")
            (tools / "recorder.py").write_text('ids = run(["hash-object", "--stdin-paths"])\n'
                                               'blob = git(root, "hash-object", "--", path)\n', encoding="utf-8")
            found = unwritten_calls(td, [".claude/tools"])
        self.assertEqual(sorted(p for p, _ in found), [".claude/tools/recorder.py"] * 2)

    def test_a_comparison_against_the_subcommand_name_is_no_call_site(self):
        """`if sub == "hash-object":` classifies a word a caller already holds; it runs nothing. The same word as
        an argument of a call or an element of a list a call receives runs it."""
        with tempfile.TemporaryDirectory() as td:
            tools = Path(td) / ".claude/tools"
            tools.mkdir(parents=True)
            (tools / "classify.py").write_text(
                'def writes(sub, rest):\n    if sub == "hash-object":\n        return "-w" in rest\n'
                '    return "hash-object" in rest or sub != "hash-object"\n', encoding="utf-8")
            (tools / "recorder.py").write_text('blob = git(root, "hash-object", "--", path)\n', encoding="utf-8")
            found = unwritten_calls(td, [".claude/tools"])
        self.assertEqual([p for p, _ in found], [".claude/tools/recorder.py"])


if __name__ == "__main__":
    sys.exit(unittest.main())
