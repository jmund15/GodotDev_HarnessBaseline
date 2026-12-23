"""Proof: `--tiers` prints one row per proof with its trigger, and every corpus row names a real proof and paths
that exist.

    python3 -m pytest .claude/tests/test_harness_tests_tiers.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import harness_tests as runner  # noqa: E402


def git(repo, *args):
    subprocess.run(["git"] + list(args), cwd=repo, check=True, capture_output=True, stdin=subprocess.DEVNULL)


def write(repo, rel, text):
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return str(path)


class Planted(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="harness_tiers_")
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        self.addCleanup(patch.stopall)
        for key, value in [("HEAVY", {}), ("DURATIONS_PATH", os.path.join(self.repo, "durations.json"))]:
            patch.object(runner, key, value).start()


class TiersRows(Planted):
    def test_tiers_rows(self):
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        write(self.repo, ".claude/settings.json", "{}\n")
        write(self.repo, ".claude/tools/alpha.py", "A = 1\n")
        write(self.repo, ".claude/tools/beta.py", "B = 1\n")
        proofs = {"test_alpha.py": "# exercises alpha.py\n", "test_orphan.py": "import sys\n",
                  "test_scan.py": "import sys\n", "test_heavy.py": "# exercises beta.py\n", "test_new.py": "# exercises beta.py\n"}
        for name, text in proofs.items():
            write(self.repo, ".claude/tests/" + name, text)
        git(self.repo, "add", "-A")
        git(self.repo, "add", "-f", ".claude/tests")
        git(self.repo, "commit", "-q", "-m", "seed")
        with open(runner.DURATIONS_PATH, "w", encoding="utf-8") as fh:
            json.dump({"test_alpha.py": 4.0, "test_orphan.py": 20.0, "test_scan.py": 40.0, "test_heavy.py": 9.0}, fh)
        with patch.object(runner._catalog, "ALWAYS", ("test_scan.py",)), \
                patch.object(runner, "HEAVY", {"test_heavy.py": "slow"}):
            rows = {r["proof"]: r for r in runner.tiers(self.repo)}
        self.assertEqual(set(rows), set(proofs))
        self.assertEqual((rows["test_alpha.py"]["seconds"], rows["test_alpha.py"]["budget"],
                          rows["test_alpha.py"]["runs"]), (4.0, "inner", "bound"))
        self.assertEqual((rows["test_orphan.py"]["budget"], rows["test_orphan.py"]["runs"]), ("close", "bound"))
        self.assertEqual({r["budget"] for r in rows.values()} - {"unrecorded"}, {"inner", "close"})
        self.assertEqual((rows["test_scan.py"]["budget"], rows["test_scan.py"]["runs"]), ("close", "always"))
        self.assertEqual(rows["test_heavy.py"]["runs"], "heavy")
        self.assertEqual(rows["test_new.py"]["seconds"], "unrecorded")
        self.assertEqual(rows["test_alpha.py"]["trigger"]["examples"], [".claude/tools/alpha.py"])
        self.assertEqual(rows["test_orphan.py"]["trigger"]["count"], 0)
        self.assertEqual(rows["test_orphan.py"]["trigger"]["examples"], [])
        self.assertIn("no-trigger", rows["test_orphan.py"]["flags"])
        self.assertIn("slow-always", rows["test_scan.py"]["flags"])
        self.assertEqual(rows["test_alpha.py"]["flags"], [])
        text = runner.format_tiers(list(rows.values()))
        self.assertIn("test_orphan.py", text)
        self.assertIn("none", text)


    def test_a_floor_row_is_a_tiers_row_triggered_by_the_floor_modules(self):
        """A loss-floor row is a proof the floor table runs, so --tiers lists it with the floor modules that select it."""
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        write(self.repo, ".claude/settings.json", "{}\n")
        write(self.repo, ".claude/hooks/pre_bash.py", "P = 1\n")
        write(self.repo, ".claude/tests/test_alpha.py", "import sys\n")
        write(self.repo, ".claude/tests/floor/test_floor_planted.py", "import sys\n")
        git(self.repo, "add", "-A")
        git(self.repo, "add", "-f", ".claude/tests")
        git(self.repo, "commit", "-q", "-m", "seed")
        rows = {r["proof"]: r for r in runner.tiers(self.repo)}
        self.assertEqual(set(rows), {"test_alpha.py", "test_floor_planted.py"})
        self.assertEqual(rows["test_floor_planted.py"]["trigger"]["examples"], [".claude/hooks/pre_bash.py"])


class CorpusBinding(Planted):
    def test_a_corpus_scanning_proof_binds_every_file_under_its_corpus(self):
        write(self.repo, ".claude/guards/unnamed.md", "rule\n")
        write(self.repo, ".claude/tools/elsewhere.py", "X = 1\n")
        write(self.repo, ".claude/tests/test_corpus.py", "import sys\n")
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "add", "-f", ".claude/tests")
        with patch.object(runner._catalog, "CORPUS", {"test_corpus.py": (".claude/guards",)}):
            bound = runner.bindings(self.repo, [".claude/guards/unnamed.md", ".claude/tools/elsewhere.py"])
        names = {t: [os.path.basename(p) for p in ps] for t, ps in bound.items()}
        self.assertIn("test_corpus.py", names[".claude/guards/unnamed.md"])
        self.assertNotIn("test_corpus.py", names[".claude/tools/elsewhere.py"])


    def test_every_corpus_row_names_a_real_proof_and_paths_that_exist(self):
        """A CORPUS row is data a typo silently voids: its proof never selects, and nothing says so. A layer
        profile ships only its layers' proofs, so a row whose proof this tree lacks is checked by name against the
        base's manifest where the tree carries one (the template), and its folders only where the proof ships."""
        claude = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        manifest = os.path.join(os.path.dirname(os.path.dirname(claude)), "baseline.manifest.json")
        shipped = None
        if os.path.isfile(manifest):
            with open(manifest, encoding="utf-8") as fh:
                shipped = {row["path"] for row in json.load(fh)["files"]}
        for name, folders in runner._catalog.CORPUS.items():
            here = os.path.isfile(os.path.join(claude, "tests", name))
            if shipped is not None:
                self.assertIn(".claude/tests/" + name, shipped, name)
            if here:
                repo = os.path.dirname(claude)
                for entry in folders:
                    folder = runner._catalog.corpus_folder(entry)
                    self.assertTrue(os.path.isdir(os.path.join(repo, folder)) or os.path.isfile(os.path.join(repo, folder)),
                                    (name, entry))
                    if folder != entry.rstrip("/"):
                        names = ["%s/%s" % (folder, n) for n in os.listdir(os.path.join(repo, folder))]
                        self.assertTrue(any(runner._catalog.in_corpus(n, (entry,)) for n in names), (name, entry))
