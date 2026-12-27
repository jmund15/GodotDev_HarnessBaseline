"""Cases for tools/roster_watch.py: which benchmark runs are this session's, and when the check says it was lost.

The plugin is the recording stub of `_plugin_plant`, built from the calls `adaptation.ENTRY_CALLS` names; the process
table and a worker's environment are planted.
"""
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
for folder in ("", "../hooks", "../tools"):
    sys.path.insert(0, os.path.join(HERE, folder))
import _hook_state  # noqa: E402
import _plugin_plant  # noqa: E402
import roster_watch  # noqa: E402

SID = "rosterpf-0000-0000-0000-000000000000"
REAL_PS = roster_watch._ps_pids


def row(name, state="LIVE", pid=7):
    return {"name": name, "state": state, "last": "CELL 3", "pid": pid}


class Rosters(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="roster_watch_")
        self.owners, self.asked = {7: SID, 8: "another-session"}, []
        for stub in (patch.dict(os.environ, {"HARNESS_HOOK_STATE_DIR": os.path.join(self.root, "state")}),
                     patch.object(roster_watch, "_ps_pids", lambda: {7, 8}),
                     patch.object(roster_watch, "_process_session", self.owner)):
            stub.start()
            self.addCleanup(stub.stop)
        os.makedirs(os.path.join(self.root, "state"))

    def owner(self, pid):
        self.asked.append(pid)
        return self.owners.get(pid)

    def plugin(self, *rows, plant=_plugin_plant.plant, cells=(), units=None):
        args = () if plant is not _plugin_plant.plant else ({"has_rosters": bool(rows), "rosters": list(rows),
                                                             "running_cells": list(cells), "detached_units": units or {}},)
        self.claude = plant(self.root, *args)
        stub = patch.object(roster_watch, "CLAUDE_DIR", str(self.claude))
        stub.start()
        self.addCleanup(stub.stop)

    def live(self):
        return roster_watch.live_names(SID, _hook_state.read_json_salvage(_hook_state.state_path(SID)))

    def test_only_a_live_roster_this_session_started_is_named(self):
        self.plugin(row("mine"), row("theirs", pid=8), row("over", "DONE"), row("nobodys", pid=None))
        self.assertEqual(self.live(), ["mine"])
        self.assertTrue(_plugin_plant.within_row(self.claude))

    def test_a_workers_owner_is_read_once_across_stops_and_an_unreadable_one_again(self):
        self.plugin(row("mine"), row("lost", pid=9))
        self.live()
        self.assertEqual(self.live(), ["mine"])
        self.assertEqual(sorted(self.asked), [7, 9, 9])

    def test_nothing_is_probed_where_no_roster_runs(self):
        for rows in ((), (row("over", "DONE"),)):
            with self.subTest(rows=rows):
                self.plugin(*rows)
                self.assertEqual((self.live(), self.asked), ([], []))

    def test_no_plugin_is_no_roster_and_an_unreadable_one_is_a_lost_check(self):
        self.plugin(plant=_plugin_plant.plant_absent)
        self.assertEqual(self.live(), [])
        self.plugin(plant=_plugin_plant.plant_unreadable)
        with self.assertRaises(Exception):
            self.live()
        poll = roster_watch.session_rosters(SID)
        self.assertEqual(poll(), [])
        self.assertIsNotNone(poll.failure)

    def test_the_watch_keeps_a_roster_to_its_end_and_its_last_reading_through_a_lost_read(self):
        with patch.object(roster_watch, "RECHECK_S", 0):
            self.plugin(row("mine"), cells=[["cell-1", "s.jsonl"]])
            poll = roster_watch.session_rosters(SID)
            seen, = poll()
            self.assertEqual((seen.live, seen.cells), (True, [["cell-1", "s.jsonl"]]))
            _write(self.claude, rosters={"_raise": "locked"})
            self.assertEqual([r.name for r in poll()], ["mine"])
            _write(self.claude, rosters=[row("mine", "HALTED")])
            ended, = poll()
            self.assertEqual((ended.live, ended.cells, ended.state), (False, [], "HALTED"))

    def bench(self, rows=(), units=None):
        """A plugin that probes as the real one does: with no probe given, its roster read asks its own reader, which
        is gone."""
        asked = {}

        def rosters(pid_alive):
            if pid_alive is None:
                raise AttributeError("module '_msys' has no attribute 'ps_pid_alive'")
            asked["rosters"] = [pid_alive(r["pid"]) for r in rows if r["pid"] is not None]
            return list(rows)

        def detached_units(_session, pid_alive=None):
            asked["detached"] = pid_alive
            return dict(units or {})
        stub = patch.object(roster_watch, "_bench", lambda: SimpleNamespace(
            has_rosters=lambda: bool(rows), rosters=rosters, detached_units=detached_units, running_cells=lambda _: []))
        stub.start()
        self.addCleanup(stub.stop)
        return asked

    def test_a_wait_and_a_stop_see_the_same_queues_with_no_reader_of_the_plugins_own(self):
        judge = {"judge-1": {"roster": {"name": "judge-1", "state": "LIVE", "last": "x"}}}
        asked = self.bench([row("mine")], judge)
        poll = roster_watch.session_rosters(SID)
        self.assertEqual(sorted(r.name for r in poll() if r.live), ["judge-1", "mine"])
        self.assertIsNone(poll.failure)
        self.assertEqual(asked["rosters"], [True])
        self.assertEqual(self.live(), ["judge-1", "mine"])

    def test_a_detached_jobs_native_pid_is_not_looked_for_among_the_msys_ones(self):
        asked = self.bench([row("mine")])
        self.live()
        self.assertEqual((asked["detached"](os.getpid()), asked["detached"](99999999)), (True, False))

    def test_a_process_table_that_cannot_be_read_is_a_lost_read_never_every_queue_dead(self):
        self.bench([row("mine")])

        def no_ps():
            raise OSError("ps did not answer")
        with patch.object(roster_watch, "_ps_pids", no_ps):
            poll = roster_watch.session_rosters(SID)
            self.assertEqual((poll(), str(poll.failure)), ([], "ps did not answer"))
            with self.assertRaises(OSError):
                self.live()

    def test_a_ps_reply_with_no_table_is_no_answer(self):
        reply = SimpleNamespace(stdout="", returncode=1, stderr="boom")
        with patch.object(roster_watch.subprocess, "run", lambda *a, **k: reply):
            with self.assertRaises(OSError):
                REAL_PS()

    def test_a_detached_unit_the_plugin_names_is_the_sessions(self):
        self.plugin(row("theirs", pid=8), units={"judge-1": {"roster": {"name": "judge-1", "state": "OPEN", "last": "x"}}})
        self.assertEqual([(r.name, r.live, r.cells) for r in roster_watch.session_rosters(SID)()], [("judge-1", True, [])])


def _write(claude, **returns):
    path = os.path.join(str(claude), "returns.json")
    with open(path, encoding="utf-8") as fh:
        body = json.load(fh)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(dict(body, **returns), fh)


if __name__ == "__main__":
    unittest.main()
