"""Proof: `session_digest.py --owner-words` gathers what the owner typed in every session of the project, and nothing else."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import ROOT  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "tools"))
import _hook_call  # noqa: E402
import session_digest  # noqa: E402

A, B, CHILD = ("%08d-0000-4000-8000-000000000000" % n for n in (1, 2, 3))


def row(text, stamp, **extra):
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": text}, **extra}


class OwnerWords(unittest.TestCase):
    def test_every_session_oldest_first_without_job_briefs_or_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp, "repo")
            repo.mkdir()
            store = Path(tmp, "login", "projects", re.sub(r"[^A-Za-z0-9]", "-", str(repo)))
            store.mkdir(parents=True)
            sessions = {
                B: [row("later ruling", "2026-01-02T00:00:00Z", entrypoint="cli")],
                A: [row("first ruling", "2026-01-01T00:00:00Z", entrypoint="cli"),
                    row("later ruling", "2026-01-02T00:00:00Z", entrypoint="cli")],
                CHILD: [row("a job brief", "2026-01-03T00:00:00Z", entrypoint="sdk-cli")]}
            for sid, rows in sessions.items():
                store.joinpath(sid + ".jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            out = Path(tmp, "a run folder nobody made", "words.md")
            env = {**os.environ, "CLAUDE_CONFIG_DIR": str(Path(tmp, "login"))}
            done = _hook_call.run_main(session_digest, ["--owner-words", str(out), "--project-dir", str(repo)], env=env)
            self.assertEqual(done.returncode, 0, done.stderr[-400:])
            text = out.read_text(encoding="utf-8")
            self.assertLess(text.index("first ruling"), text.index("later ruling"))
            self.assertEqual((text.count("later ruling"), "a job brief" in text), (1, False))
            self.assertIn("2 messages", done.stdout)


if __name__ == "__main__":
    unittest.main()
