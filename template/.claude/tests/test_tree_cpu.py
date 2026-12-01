#!/usr/bin/env python3
"""Proof for tools/tree_cpu.py: the CPU a process tree used, read through a grandchild, growing while a
descendant works; a gone pid and a malformed argument are refusals, never a number."""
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
bad = subprocess.run([sys.executable, str(TOOL), 'nope'], capture_output=True, text=True)
check(bad.returncode == 2 and bad.stdout == '', 'a malformed pid is refused with exit 2', (bad.returncode, bad.stdout))

print('PASS test_tree_cpu' if not fail else 'FAIL test_tree_cpu')
sys.exit(1 if fail else 0)
