"""Proof: a `/session_digest` handoff of a session with no live host takes its running jobs, and nothing else does.

The jobs are planted by the launcher's own writers; the host test is the real one over a planted process table. What a
take-over moves is `test_job_state.py`'s, and the wake it brings `test_watch_records.py`'s.
"""
import json
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import ROOT, SID, JobPlant  # noqa: E402
import _hook_call  # noqa: E402
import _planted_table  # noqa: E402
import job_state  # noqa: E402
import session_digest  # noqa: E402

NEW = "00000000-0000-4000-8000-00000000beef"


class TakeOver(unittest.TestCase):
    def digest(self, flag, *live, spawn=False):
        """(the run, the labels the new session then watches) of one digest of a session whose job still runs."""
        with JobPlant() as plant:
            plant.fanout({"label": "gate-k2"})
            plant.start("gate-k2")
            store = os.path.join(plant.root, "login", "projects", re.sub(r"[^A-Za-z0-9]", "-", plant.root))
            os.makedirs(store)
            with open(os.path.join(store, SID + ".jsonl"), "w", encoding="utf-8") as fh:
                for role, content in (("user", "run the gate"), ("assistant", [{"type": "text", "text": "Launched it."}])):
                    fh.write(json.dumps({"type": role, "message": {"role": role, "content": content}}) + "\n")
            argv = ["--session", SID, "--project-dir", plant.root, flag]
            env = {name: value for name, value in os.environ.items() if name != "CLAUDE_CODE_ENTRYPOINT"}
            env["CLAUDE_CODE_SESSION_ID"] = NEW
            if spawn:
                out = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "session_digest.py"), *argv],
                                     capture_output=True, text=True, encoding="utf-8", env=env)
            else:
                with _planted_table.machine(*live):
                    out = _hook_call.run_main(session_digest, argv, env=env)
            self.assertEqual(out.returncode, 0, out.stderr[-400:])
            return out, [job.label for job in job_state.jobs(NEW)]

    def test_a_gone_sessions_running_job_is_taken_and_named(self):
        out, mine = self.digest("--handoff")
        self.assertEqual(mine, ["gate-k2"])
        self.assertIn("Adopted 1", out.stdout)

    def test_a_live_host_keeps_its_jobs_and_a_look_takes_none(self):
        for flag, live in (("--handoff", (SID,)), ("--brief", ())):
            with self.subTest(flag):
                out, mine = self.digest(flag, *live)
                self.assertEqual((mine, "Adopted" in out.stdout), ([], False))

    def test_it_runs_as_a_command(self):
        self.digest("--brief", spawn=True)


if __name__ == "__main__":
    unittest.main()
