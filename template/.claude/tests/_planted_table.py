"""A planted machine for a proof whose decision rests on `reap.host_gone`: whether a session still has a live host.

`host_gone` reads three things the machine's other work changes: the process table, `ps -W` and each login's session
registry. A proof that leaves any of them live goes red on a busy machine (another Claude host with a child whose
environment cannot be read makes every session unknown). `machine` replaces all three for its block, in this process.
"""
import contextlib
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import reap  # noqa: E402

PS_HEADER = "      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"  # parsed, no MSYS row


def _row(pid, ppid, name):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": name, "start": "2026-01-01 00:00:00", "cpu": 0}


@contextlib.contextmanager
def machine(*live):
    """One Claude host per session id in `live`, each with its registry row, and no other session anywhere. The
    System row keeps the table readable when `live` is empty: an empty table means unreadable, never "no host"."""
    rows = {4: _row(4, 0, "System")}
    with tempfile.TemporaryDirectory() as folder:
        for pid, session in enumerate(live, 1000):
            rows[pid] = _row(pid, 4, "claude.exe")
            Path(folder, "%d.json" % pid).write_text(json.dumps({"pid": pid, "sessionId": session}), encoding="utf-8")
        with patch.multiple(reap, process_table=lambda timeout=60: {p: dict(r) for p, r in rows.items()},
                            ps_text=lambda: PS_HEADER, session_registry_dirs=lambda: [Path(folder)]):
            yield
