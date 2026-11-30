#!/usr/bin/env python3
"""The floor's per-call time: one frozen corpus, one planted environment, the delete slice and the full entry.

    python3 .claude/tools/floor_time.py extract <repo-root> <corpus.jsonl> [--since REV] [--until ISO]
    python3 .claude/tools/floor_time.py measure <corpus.jsonl> <rev> [<rev> ...]

`extract` writes the `{command, cwd}` rows `floor_replay.extract` reads from this project's transcripts back to
`--until`, the corpus every measured revision then judges. `measure` materializes each revision's whole `.claude`
through `floor_replay.revision_tree` and times every corpus call through `floor_replay.time_tree`, in the one run
fixture `measure` builds for its whole revision list (the replay's own: a home of its own per revision, no `CLAUDE_*`
name but the project, the checkout's index snapshot taken once, one plant resolution), so a staging change between
revisions never moves the timed inputs. Each revision drives the real guard entry (`dangerous_shell_guard.check`, as
`pre_bash_dispatch` runs it): the delete-only slice (`check_bash_command`, observed inside that entry) and the full
entry in milliseconds, plus how many calls reach the Git phase. One tree at a time, so two revisions never compete for the CPU. The default `--since` and `--until` are
the plan's pinned corpus.

    python3 .claude/tools/floor_time.py measure <corpus.jsonl> 3ccc45e8c 303fa8802 cdfc73178 HEAD
"""
import argparse
import json
import shutil
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import floor_replay  # noqa: E402

SINCE = "956c4860d"
UNTIL = "2026-11-28T12:00:00Z"


def extract(root, out, since, until):
    """Write the corpus `out` from `root`'s transcripts: calls stamped between `since`'s commit and `until`."""
    root = Path(root)
    stamp = floor_replay.commit_time(str(root), since)
    calls = floor_replay.extract(floor_replay.transcript_stores(root), since=stamp, until=until).calls
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        handle.writelines(json.dumps({"command": call.command, "cwd": call.cwd}) + "\n" for call in calls)
    print("corpus: %d calls from %s to %s -> %s" % (len(calls), since, until, out))


def load(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _p95(values):
    ordered = sorted(values)
    return ordered[int(len(ordered) * 0.95) - 1] if ordered else 0.0


def measure(root, corpus, revs):
    """Print one row per revision: calls, Git-phase calls, and the delete-only and full-entry median/p95."""
    rows = load(corpus)
    print("calls=%d corpus=%s" % (len(rows), corpus), flush=True)
    print("%-12s %7s %7s %9s %9s %9s %9s %9s" %
          ("rev", "calls", "git", "del_med", "del_p95", "full_med", "full_p95", "full_max"), flush=True)
    with floor_replay.run_fixture(len(revs)) as fixture:
        for position, rev in enumerate(revs):
            print("timing %s ..." % rev, flush=True)
            tree = floor_replay.revision_tree(str(Path(root).resolve()), rev)
            try:
                timings = floor_replay.time_tree(tree, rows, fixture, position)
            finally:
                shutil.rmtree(tree.parent, ignore_errors=True)
            delete = [row["delete_ms"] for row in timings]
            full = [row["full_ms"] for row in timings]
            print("%-12s %7d %7d %9.3f %9.3f %9.3f %9.3f %9.1f" %
                  (rev, len(timings), sum(1 for row in timings if row["git"]),
                   statistics.median(delete), _p95(delete), statistics.median(full), _p95(full), max(full)),
                  flush=True)


def main(argv):
    parser = argparse.ArgumentParser(description="Time the loss floor over one frozen corpus.")
    sub = parser.add_subparsers(dest="mode", required=True)
    take = sub.add_parser("extract", help="write the corpus from this project's transcripts")
    take.add_argument("root")
    take.add_argument("out")
    take.add_argument("--since", default=SINCE)
    take.add_argument("--until", default=UNTIL)
    run = sub.add_parser("measure", help="time each revision's floor over a corpus")
    run.add_argument("corpus")
    run.add_argument("revs", nargs="+")
    run.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    args = parser.parse_args(argv)
    if args.mode == "extract":
        extract(args.root, args.out, args.since, args.until)
    else:
        measure(args.root, args.corpus, args.revs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
