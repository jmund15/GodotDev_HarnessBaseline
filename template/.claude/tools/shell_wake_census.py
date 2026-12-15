"""Census of Bash background tasks and session-watcher arms over recent transcripts of this project.

Usage: python3 .claude/tools/shell_wake_census.py [--days N] [--project-dir <~/.claude/projects/<slug>>]

Prints: background tasks launched and how many got an end notice; run time of those that ended (median, p90, share
past 50 and 60 min); tasks with no end notice while their session went on an hour or more (each one a case only the
watcher's check-in would have woken); and watcher arms, split into those a Stop-hook "no live watcher" block asked
for and those made unasked. Watcher shells themselves are not counted as tasks.
"""
import argparse
import glob
import json
import os
import re
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import watch_records  # noqa: E402
from _checkout_root import harness_root  # noqa: E402
from _hook_state import stat_present  # noqa: E402

LAUNCH = re.compile(r"(?:Command running in background with ID: |moved to the background \(ID: )([a-z0-9]+)")
ENDED = re.compile(r"<task-id>([a-z0-9]+)</task-id>")
ARM = watch_records.ARM_COMMAND
BLOCK = "running with no live watcher"


def stamp(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def scan(path):
    """One transcript's rows: (launched, ended durations, open launches, last stamp, arms asked, arms unasked)."""
    started, durations, commands = {}, [], {}
    asked = unasked = 0
    blocked = False
    last = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        when = row.get("timestamp")
        if not when:
            continue
        last = stamp(when)
        if BLOCK in line and row.get("type") != "assistant":
            blocked = True
        content = (row.get("message") or {}).get("content")
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use" and part.get("name") == "Bash":
                command = (part.get("input") or {}).get("command", "")
                commands[part.get("id")] = command
                if ARM in command:
                    asked, unasked = (asked + 1, unasked) if blocked else (asked, unasked + 1)
                blocked = False
            elif part.get("type") == "tool_result":
                if ARM in commands.get(part.get("tool_use_id"), ""):
                    continue
                for hit in LAUNCH.finditer(json.dumps(part.get("content"))):
                    started.setdefault(hit.group(1), last)
        if "task-id" in line:
            for hit in ENDED.finditer(line.replace("\\n", "\n")):
                if hit.group(1) in started:
                    durations.append(last - started.pop(hit.group(1)))
    return len(durations) + len(started), durations, started, last, asked, unasked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=float, default=14)
    root = os.path.join(os.path.expanduser("~"), ".claude", "projects",
                        re.sub(r"[^A-Za-z0-9]", "-", str(harness_root())))
    parser.add_argument("--project-dir", default=root)
    args = parser.parse_args(argv)
    since = time.time() - args.days * 86400
    launched, durations, silent, asked, unasked, files = 0, [], [], 0, 0, 0
    for path, info in stat_present(glob.glob(os.path.join(args.project_dir, "*.jsonl"))):
        if info.st_mtime < since:
            continue
        files += 1
        n, ended, still, last, a, u = scan(path)
        launched += n
        durations += ended
        asked += a
        unasked += u
        silent += [(os.path.basename(path)[:8], task, round((last - at) / 60)) for task, at in still.items() if last - at > 3600]
    durations.sort()
    count = len(durations)
    print(f"transcripts {files} (last {args.days:g} days); background tasks {launched}, with an end notice {count}")
    if count:
        past = lambda s: sum(1 for d in durations if d > s) / count
        print(f"run time of ended tasks: median {durations[count // 2] / 60:.1f} min, p90 {durations[int(count * .9)] / 60:.1f} min,"
              f" past 50 min {past(3000):.1%}, past 60 min {past(3600):.1%}")
    print(f"no end notice while the session went on 60+ min: {len(silent)} {silent[:10]}")
    print(f"watcher arms: {asked + unasked} ({asked} after a Stop-hook block, {unasked} unasked)")


if __name__ == "__main__":
    main()
