#!/usr/bin/env python3
"""Minimal proof for tools/kfm.py: a planted catalog, one stale snapshot refused, one current snapshot accepted.

    python3 .claude/tests/test_kfm.py

The tool reads its catalog beside itself, so the proof copies the tool and its cli_usage helper into a temp root and plants the catalog there.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from _module_closure import copy_closure  # noqa: E402

TOOL = Path(__file__).resolve().parents[1] / "tools" / "kfm.py"

CATALOG = """# Known failure modes

## Planted section

### 1. Planted entry
**Catches you when**: a planted trigger. The rest of the body.
Planted body line.
"""


def run(root, *args):
    return subprocess.run([sys.executable, str(root / ".claude" / "tools" / "kfm.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def planted_root():
    root = Path(tempfile.mkdtemp(prefix="kfm-proof-"))
    (root / ".claude" / "tools").mkdir(parents=True)
    (root / ".claude" / "reference").mkdir(parents=True)
    copy_closure(root / ".claude", "tools/kfm.py")
    (root / ".claude" / "reference" / "known_failure_modes_entries.md").write_text(CATALOG, encoding="utf-8")
    return root


def case_index_lists_planted_entry(root):
    done = run(root, "index")
    assert done.returncode == 0, done.stderr
    assert "#1 Planted entry — a planted trigger" in done.stdout, done.stdout


def case_next_id_leaves_a_retired_gap_empty(root):
    catalog = root / ".claude" / "reference" / "known_failure_modes_entries.md"
    catalog.write_text(CATALOG + "\n### 4. Later entry\n**Catches you when**: a later trigger.\n", encoding="utf-8")
    done = run(root, "next-id")
    assert done.returncode == 0 and done.stdout.strip() == "5", done.stdout + done.stderr


def case_a_retired_entry_keeps_its_number_and_leaves_every_reader(root):
    catalog = root / ".claude" / "reference" / "known_failure_modes_entries.md"
    catalog.write_text(CATALOG + "\n### 2. (retired) Newest entry\n", encoding="utf-8")
    done = run(root, "next-id")
    assert done.stdout.strip() == "3", "a retired number was handed out again: " + done.stdout + done.stderr
    assert "Newest entry" not in run(root, "index").stdout
    asked = run(root, "get", "1", "2").stdout
    assert "Planted body line." in asked and "retired" in asked and "Newest entry" not in asked, asked
    snap = root / ".claude" / "scratch" / "run" / "kfm"
    assert run(root, "materialize", "--out", str(snap)).returncode == 0
    assert "Newest entry" not in (snap / "index.md").read_text(encoding="utf-8")


def case_get_without_ids_exits_nonzero(root):
    done = run(root, "get")
    assert done.returncode != 0, "get with no ids must fail"
    assert "get needs ids or --section" in done.stderr, done.stderr


def case_current_snapshot_passes_and_edited_catalog_is_refused(root):
    snap = root / ".claude" / "scratch" / "run" / "kfm"
    made = run(root, "materialize", "--out", str(snap))
    assert made.returncode == 0, made.stderr
    current = run(root, "check", "--dir", str(snap))
    assert current.returncode == 0 and "CURRENT" in current.stdout, current.stdout + current.stderr
    catalog = root / ".claude" / "reference" / "known_failure_modes_entries.md"
    catalog.write_text(CATALOG + "Edited after materialize.\n", encoding="utf-8")
    stale = run(root, "check", "--dir", str(snap))
    assert stale.returncode != 0, "a snapshot taken before a catalog edit must be refused"
    assert "stale" in stale.stderr, stale.stderr


def case_empty_seed_catalog_snapshot_is_current(root):
    catalog = root / ".claude" / "reference" / "known_failure_modes_entries.md"
    catalog.write_text("# Known Failure Modes — Entry Bodies\n\n## Runtime failures\n", encoding="utf-8")
    snap = root / ".claude" / "scratch" / "run" / "kfm"
    made = run(root, "materialize", "--out", str(snap))
    assert made.returncode == 0, made.stderr
    current = run(root, "check", "--dir", str(snap))
    assert current.returncode == 0 and "CURRENT" in current.stdout, current.stdout + current.stderr
    again = run(root, "materialize", "--out", str(snap))
    assert again.returncode == 0, again.stderr


def main():
    cases = [case_index_lists_planted_entry, case_next_id_leaves_a_retired_gap_empty,
             case_a_retired_entry_keeps_its_number_and_leaves_every_reader,
             case_get_without_ids_exits_nonzero,
             case_current_snapshot_passes_and_edited_catalog_is_refused,
             case_empty_seed_catalog_snapshot_is_current]
    failures = []
    for case in cases:
        root = planted_root()
        try:
            case(root)
            print("ok " + case.__name__)
        except Exception as exc:
            failures.append(case.__name__)
            print("FAIL %s: %s" % (case.__name__, exc))
        finally:
            shutil.rmtree(root, ignore_errors=True)
    print("%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
