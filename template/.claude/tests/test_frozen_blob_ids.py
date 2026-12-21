"""A blob id that a later step resolves is stored when it is computed, and one git seam owns `git hash-object`.

`git hash-object` without `-w` only computes an id: a tool that records that id for a later reader strands it the
moment the file moves on. `hooks/_git_objects.py` is the one seam that runs the subcommand: its `store_*` calls pass
`-w` and return the stored id, and its compare-only calls return no id a caller can record (`matches_paths` answers
a bool per path, `unstored` names the paths the store lacks, and the `--worktree-shas` CLI serves TreeDigest's
content digest). No module outside the seam holds the command word as a standalone string constant: code that
classifies git words imports `_git_objects.SUBCOMMAND`.
"""
import ast
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEAM = ".claude/hooks/_git_objects.py"
SCANNED = [".claude/tools", ".claude/hooks", ".claude/scripts", ".claude/workflows"]
WORD = "hash-object"
sys.path.insert(0, str(ROOT / ".claude" / "hooks"))


def comment_lines(lines, suffix):
    """1-based line numbers a source file's comments span, by its own language's syntax: `#` in a shell and a
    PowerShell file, a `<# #>` block in PowerShell, `//` and `/* */` in JavaScript."""
    pairs = (("#", None),) if suffix == ".sh" else (("<#", "#>"), ("#", None)) if suffix == ".ps1" \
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


def call_sites(root, scanned=SCANNED, seam=SEAM):
    """[(path, line)] of every `hash-object` call site outside the seam; line 0 marks an unparseable Python file.
    In Python the word is a call site only as a standalone string constant; in a shell, PowerShell or JavaScript file
    it is one on a line outside that language's comments."""
    root = Path(root)
    seam_path = (root / seam).resolve()
    out = []
    for folder in scanned:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in (".py", ".ps1", ".sh", ".js", ".mjs"):
                continue
            if path.resolve() == seam_path:
                continue
            key = path.relative_to(root).as_posix()
            source = path.read_text(encoding="utf-8", errors="replace")
            if WORD not in source:
                continue
            if path.suffix == ".py":
                try:
                    tree = ast.parse(source)
                except SyntaxError:
                    out.append((key, 0))
                    continue
                out.extend((key, node.lineno) for node in ast.walk(tree)
                           if isinstance(node, ast.Constant) and node.value == WORD)
            else:
                lines = source.splitlines()
                comments = comment_lines(lines, path.suffix)
                out.extend((key, number) for number, line in enumerate(lines, 1)
                           if number not in comments and WORD in line)
    return out


def _blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class FrozenBlobIds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="blobseam_")
        cls.repo = Path(cls._tmp.name) / "repo"
        subprocess.run(["git", "init", "-q", str(cls.repo)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_no_call_site_outside_the_seam_runs_hash_object(self):
        self.assertEqual(call_sites(ROOT), [],
                         "run git hash-object only through .claude/hooks/_git_objects.py; classify git words through "
                         "its SUBCOMMAND")

    def test_a_planted_call_outside_the_seam_is_caught_and_mentions_are_not(self):
        with tempfile.TemporaryDirectory() as td:
            tools, hooks, scripts = (Path(td) / ".claude" / name for name in ("tools", "hooks", "scripts"))
            for folder in (tools, hooks, scripts):
                folder.mkdir(parents=True)
            (hooks / "_git_objects.py").write_text('args = ["hash-object", "-w", "--stdin"]\n', encoding="utf-8")
            (tools / "caller.py").write_text('blob = git(root, "hash-object", "--", path)\n', encoding="utf-8")
            (hooks / "classify.py").write_text(
                'from _git_objects import SUBCOMMAND\nSET = frozenset(("status", SUBCOMMAND))\n'
                'if sub == SUBCOMMAND:\n    pass\n', encoding="utf-8")
            (tools / "prose.py").write_text(
                'def store(paths):\n    """Ids for `paths`, written in one `hash-object` call."""\n'
                '    raise ValueError(f"git hash-object failed: {paths}")\n', encoding="utf-8")
            (scripts / "call.sh").write_text("git hash-object --stdin-paths\n# git hash-object\n", encoding="utf-8")
            (scripts / "call.ps1").write_text("<#\ngit hash-object\n#>\n& git hash-object --stdin-paths\n",
                                              encoding="utf-8")
            (scripts / "call.js").write_text("// git hash-object\n/* a hash-object call */\n"
                                             "run('git', ['hash-object'])\n", encoding="utf-8")
            found = call_sites(td, [".claude/tools", ".claude/hooks", ".claude/scripts"])
        self.assertEqual(sorted(found), [
            (".claude/scripts/call.js", 3),
            (".claude/scripts/call.ps1", 4),
            (".claude/scripts/call.sh", 1),
            (".claude/tools/caller.py", 1),
        ])

    def test_store_calls_write_ids_that_resolve_after_the_file_moves_on(self):
        import _git_objects
        (self.repo / "a.txt").write_text("first\n", encoding="utf-8")
        (self.repo / "b.txt").write_text("second\n", encoding="utf-8")
        ids = [
            _git_objects.store_paths(self.repo, ["a.txt"])["a.txt"],
            _git_objects.store_blob(self.repo, b"from stdin\n"),
            _git_objects.store_path(self.repo, "b.txt"),
        ]
        (self.repo / "a.txt").write_text("changed\n", encoding="utf-8")
        (self.repo / "b.txt").unlink()
        done = subprocess.run(["git", "-C", str(self.repo), "cat-file", "--batch-check"],
                              input="\n".join(ids) + "\n", capture_output=True, text=True, encoding="utf-8")
        lines = done.stdout.splitlines()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(lines), 3, done.stdout)
        self.assertFalse([line for line in lines if line.endswith(" missing")], done.stdout)

    def test_compare_only_answers_without_storing_an_id(self):
        import _git_objects
        content_c, content_d, content_e = b"compare only\n", b"other\n", b"third\n"
        (self.repo / "c.txt").write_bytes(content_c)
        (self.repo / "d.txt").write_bytes(content_d)
        (self.repo / "e.txt").write_bytes(content_e)
        id_c, id_d = _blob_id(content_c), _blob_id(content_d)
        got = _git_objects.matches_paths(self.repo, {
            "c.txt": id_c,
            "d.txt": {id_d, "0" * 40},
            "e.txt": id_c,
        })
        self.assertEqual(got, {"c.txt": True, "d.txt": True, "e.txt": False})
        self.assertTrue(all(isinstance(value, bool) for value in got.values()))
        done = subprocess.run(["git", "-C", str(self.repo), "cat-file", "--batch-check"],
                              input=id_c + "\n" + id_d + "\n", capture_output=True, text=True, encoding="utf-8")
        self.assertTrue(all(line.endswith(" missing") for line in done.stdout.splitlines()), done.stdout)


if __name__ == "__main__":
    sys.exit(unittest.main())
