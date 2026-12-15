#!/usr/bin/env python3
"""Print the CPU seconds (user + kernel) a process and all its live descendants have used.

Usage: tree_cpu.py <pid>
  <pid> is a native pid: a Git Bash caller passes `cat /proc/<msys-pid>/winpid`, which Windows Python cannot read.

Prints one number, or nothing with exit 1 when the root is gone or the platform will not say (an unreadable
Windows process list is named on stderr). A
descendant that exits between two readings drops out of the sum, so a caller compares readings for
growth, never for an exact total.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'hooks'))
import _win_processes as _procs  # noqa: E402


def _windows_tree_cpu(root):
    try:
        with _procs.tree(root) as members:
            if root not in members or not _procs.running(members[root]):
                return None
            reads = [_procs.times(handle) for handle in members.values()]
    except OSError as exc:
        print('tree_cpu: process list unreadable (%s)' % exc, file=sys.stderr)
        return None
    return sum((read[1] + read[2]) / 1e7 for read in reads if read)


def _proc_tree_cpu(root):
    tick = os.sysconf('SC_CLK_TCK')
    stats = {}
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
                stats[int(entry.name)] = (int(fields[1]), (int(fields[11]) + int(fields[12])) / tick)
            except (OSError, ValueError, IndexError):
                continue
    if root not in stats:
        return None
    total, stack = 0.0, [root]
    while stack:
        pid = stack.pop()
        total += stats[pid][1]
        stack.extend(p for p, (parent, _) in stats.items() if parent == pid)
    return total


def tree_cpu(pid):
    return _windows_tree_cpu(pid) if os.name == 'nt' else _proc_tree_cpu(pid)


def main(argv):
    if not argv or not argv[0].isdigit():
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    used = tree_cpu(int(argv[0]))
    if used is None:
        return 1
    print('%.3f' % used)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
