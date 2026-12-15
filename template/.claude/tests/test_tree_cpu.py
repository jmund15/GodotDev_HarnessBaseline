#!/usr/bin/env python3
"""Proof for tools/tree_cpu.py: the CPU a process tree used, read through a grandchild, growing while a
descendant works; a gone pid, a malformed argument and, on Windows, an unreadable process list are refusals,
never a number."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / 'tools' / 'tree_cpu.py'
sys.path.insert(0, str(TOOL.parent))
import tree_cpu  # noqa: E402

fail = 0


def check(ok, label, detail=''):
    global fail
    print(('ok   ' if ok else 'FAIL ') + label + ('' if ok else ': ' + str(detail)))
    fail += not ok


# A parent that only waits, whose grandchild burns CPU: the tree total grows; the parent's own does not. The grandchild
# marks its start and burns until the case writes its stop file, so both readings fall inside the burn whatever the load.
work = Path(tempfile.mkdtemp(prefix='tree_cpu_'))
ready, stop = work / 'burn.ready', work / 'burn.stop'
burn = ('import os, sys, time\nopen(os.environ["TREE_CPU_READY"], "w").close()\nend = time.monotonic() + 120\n'
        'while time.monotonic() < end and not os.path.exists(os.environ["TREE_CPU_STOP"]): pass')
middle = 'import subprocess, sys; subprocess.run([sys.executable, "-c", %r])' % burn
parent = subprocess.Popen([sys.executable, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", %r])' % middle],
                          env=dict(os.environ, TREE_CPU_READY=str(ready), TREE_CPU_STOP=str(stop)))
try:
    until = time.monotonic() + 60
    while not ready.exists() and parent.poll() is None and time.monotonic() < until:
        time.sleep(0.05)
    first = tree_cpu.tree_cpu(parent.pid)
    second = first
    while first is not None and second is not None and second <= first and time.monotonic() < until:
        time.sleep(0.1)
        second = tree_cpu.tree_cpu(parent.pid)
    check(ready.exists() and first is not None and second is not None and second > first,
          'a grandchild burning CPU grows the tree total', (first, second))
    out = subprocess.run([sys.executable, str(TOOL), str(parent.pid)], capture_output=True, text=True)
    check(out.returncode == 0 and float(out.stdout) >= second, 'the CLI prints the tree total', (out.returncode, out.stdout))
finally:
    stop.write_text('')
    parent.wait(timeout=30)

gone = subprocess.run([sys.executable, str(TOOL), str(parent.pid)], capture_output=True, text=True)
check(gone.returncode == 1 and gone.stdout == '', 'a gone root prints nothing and exits 1', (gone.returncode, gone.stdout))
if os.name == 'nt':
    sys.path.insert(0, str(TOOL.parents[1] / 'hooks'))
    import _win_processes  # noqa: E402

    def unreadable():
        raise OSError('planted')
    real, _win_processes.listing = _win_processes.listing, unreadable
    try:
        got = tree_cpu.tree_cpu(os.getpid())
    finally:
        _win_processes.listing = real
    check(got is None, 'an unreadable process list is no number, never the root alone', got)

# A process that names the root as parent but started before it holds a reused number: its CPU is not the tree's.
sys.path.insert(0, str(TOOL.parents[1] / 'hooks'))
import _win_processes  # noqa: E402

born = {10: 500, 11: 600, 20: 100}
plant = {'listing': lambda: [(10, 1, 'x'), (11, 10, 'x'), (20, 10, 'x')], 'open_process': lambda pid, *a: pid,
         'close': lambda handle: None, 'running': lambda handle: True,
         'times': lambda handle: (born[handle], 10000000, 0)}
real = {name: getattr(_win_processes, name) for name in plant}
vars(_win_processes).update(plant)
try:
    got = tree_cpu._windows_tree_cpu(10)
finally:
    vars(_win_processes).update(real)
check(got == 2.0, 'a child that started before its parent pid holder adds no CPU', got)
bad = subprocess.run([sys.executable, str(TOOL), 'nope'], capture_output=True, text=True)
check(bad.returncode == 2 and bad.stdout == '', 'a malformed pid is refused with exit 2', (bad.returncode, bad.stdout))

print('PASS test_tree_cpu' if not fail else 'FAIL test_tree_cpu')
sys.exit(1 if fail else 0)
