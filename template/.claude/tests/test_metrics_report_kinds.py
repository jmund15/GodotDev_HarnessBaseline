"""Proof cases for the kind table of `metrics_report.py --archive-summary`: jobs and the clean share for each kind.

    python3 .claude/tests/test_metrics_report_kinds.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "metrics_report.py")


def row(number, kind=None, outcome="clean", label=None, **extra):
    made = {"run": "wf_%d" % number, "label": label or "job-%d" % number, "workflow": "proof", "model": "proof-model",
            "effort": "low", "state": "done", "outcome": outcome}
    if kind:
        made["kind"] = kind
    made.update(extra)
    return made


def kind_table(rows):
    """{kind: {column: text}} of the table the tool prints over an archive holding `rows`."""
    with tempfile.TemporaryDirectory(prefix="kinds_") as root:
        os.makedirs(os.path.join(root, ".claude"))
        with open(os.path.join(root, ".claude", "orchestration_metrics.jsonl"), "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)
        env = dict(os.environ, CLAUDE_PROJECT_DIR=root, HOME=root, USERPROFILE=root, PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, TOOL, "--archive-summary"], capture_output=True, env=env,
                                encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    lines = iter(result.stdout.splitlines())
    header = next((line.split() for line in lines if line.startswith("kind ")), None)
    assert header, result.stdout
    table = {}
    for line in lines:
        if not line.strip():
            break
        cells = line.rsplit(None, len(header) - 1)
        table[cells[0].strip()] = dict(zip(header[1:], cells[1:]))
    return table


class TheKindTable(unittest.TestCase):
    def test_report_prints_clean_share_and_count_for_each_kind(self):
        table = kind_table([row(1, "author", outcome_basis="rated"), row(2, "author", outcome_basis="unmarked"),
                            row(3, "author", "defects"), row(4, "author", "unrated"),
                            row(5, "scout", "rework"), row(6, "scout", "discarded"),
                            row(7, "scout", source="sidecar")])
        picked = ("jobs", "clean", "share", "rated", "unmarked", "basis?", "defects", "rework", "discarded", "unrated", "other")
        self.assertEqual({kind: [cells[name] for name in picked] for kind, cells in table.items()},
                         {"author": ["4", "2", "50%", "1", "1", "0", "1", "0", "0", "1", "0"],
                          "scout": ["3", "1", "33%", "0", "0", "1", "0", "1", "1", "0", "0"]})  # no basis: an old row

    def test_job_with_no_kind_prints_as_no_kind(self):
        table = kind_table([row(1, label="review:x"), row(2, "reviewer")])
        self.assertEqual({kind: cells["jobs"] for kind, cells in table.items()}, {"reviewer": "1", "no kind": "1"})
        self.assertEqual(list(table)[-1], "no kind")

    def test_report_names_no_projects_list(self):
        self.assertEqual(kind_table([row(1, "unlisted-kind")])["unlisted-kind"]["jobs"], "1")


if __name__ == "__main__":
    unittest.main()
