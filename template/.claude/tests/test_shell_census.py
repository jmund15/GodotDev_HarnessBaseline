#!/usr/bin/env python3
"""Cases for hooks/shell_census.py: the planted 60-min shell is reported (the guard bites), a
5-min shell and a non-claude process are not, a bash -c chain collapses to one root, a sidecar
with a stale -P stream is flagged, an empty process list renders nothing, ownership classifies
own/other/unknown roots correctly, a displayed row's dead owner is proved from its environment
tag and rendered with its facts while nothing is stopped, and per-session emission dedupes on an
unchanged key while re-arming after a compaction and after a malformed stdin payload."""
import json
import os
import sys
import tempfile
import time
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))

fails = 0


def case(name, ok, detail=""):
    global fails
    print(("OK   " if ok else "FAIL ") + name + (" — " + detail if detail and not ok else ""))
    if not ok:
        fails += 1


# Redirect shared hook state before importing, so a proof run never touches the real
# ~/.claude/.routing_state — _hook_state.state_dir() reads this env var live, so it only
# needs to be set before shell_census (which imports _hook_state) is imported.
_state_dir = tempfile.mkdtemp(prefix="shell_census_state_")
os.environ["HARNESS_HOOK_STATE_DIR"] = _state_dir
# The hook's cache and the reaper stamp resolve from CLAUDE_PROJECT_DIR: point it at a temp root, not the checkout.
_project_dir = tempfile.mkdtemp(prefix="shell_census_project_")
os.environ["CLAUDE_PROJECT_DIR"] = _project_dir

import shell_census  # noqa: E402

WRAP = ("\"C:\\Program Files\\Git\\bin\\bash.exe\" -c \"source /c/Users/x/.claude/shell-snapshots/snapshot-bash-1.sh "
        "2>/dev/null || true && eval '%s' < /dev/null && pwd -P >| /c/Users/x/AppData/Local/Temp/claude-1-cwd\"")

# 0. the census reads `reap.process_table` and names a shell's session from the client's registry row of the nearest
# registered pid above it. The name `node` or `claude` decides nothing, and a chain reaching no registered pid is
# unknown, never own or other (S5, F5).
import json as _json  # noqa: E402
import tempfile as _tempfile  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import _platform_skip  # noqa: E402
import reap as _reap  # noqa: E402

SESSION = "probe-dedupe-session"
PEER_SESSION = "peer-session-0000-0000"


def plant_hosts(rows):
    """Plant the client's session registry: a `<pid>.json` row per {pid: session}."""
    folder = _Path(_tempfile.mkdtemp(prefix="shell_census_sessions_"))
    for pid, session in rows.items():
        (folder / ("%d.json" % pid)).write_text(_json.dumps({"pid": pid, "sessionId": session}), encoding="utf-8")
    _reap.session_registry_dirs = lambda: [folder]


def _planted(rows):
    """A planted process table in reap's shape, the reader's own `Snapshot` (its link state is unknown until a graph
    read builds it); every row started three hours ago."""
    start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3 * 3600))
    return _reap.Snapshot({pid: {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "start": start, "cpu": None}
                           for pid, ppid, name, cmd in rows})


_real_table = _reap.process_table
# A parsed `ps -W` view with no MSYS row: a real answer. An unreadable view (None) leaves the census silent.
PS_HEADER = "      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"
_reap.ps_text = lambda: PS_HEADER
plant_hosts({100: SESSION, 200: PEER_SESSION})
_own_chain = _planted([(100, 1, "claude.exe", "claude.exe"), (101, 100, "bash.exe", "bash"),
                       (102, 101, "node.exe", "node worker.js"), (103, 102, "bash.exe", "bash"),
                       (104, 103, "bash.exe", WRAP % "tail -f deep.log")])
_reap.process_table = lambda: dict(_own_chain)
_deep = shell_census.census({"session_id": SESSION})
case("a long shell under bash -> node.exe -> bash -> its own registered host reads own (S5)",
     "pid 104" in _deep, repr(_deep))
_loose = _planted([(100, 1, "claude.exe", "claude.exe"), (301, 9999, "bash.exe", WRAP % "tail -f orphan.log"),
                   (302, 1, "node.exe", "node server.js"), (303, 302, "bash.exe", WRAP % "tail -f node.log"),
                   (200, 1, "claude.exe", "claude.exe"), (304, 200, "bash.exe", WRAP % "tail -f peer.log")])
_reap.process_table = lambda: dict(_loose)
with _reap.invocation(SESSION):
    _loose_rows = shell_census.select(_loose, session_id=SESSION)
_labels = {r["pid"]: r["owner"] for r in _loose_rows}
case("a chain that reaches no registered pid reads unknown, even through a node.exe (S5)",
     _labels.get(301) == "unknown" and _labels.get(303) == "unknown", repr(_labels))
case("a shell whose nearest registered host is a live peer's row reads other (S5)",
     _labels.get(304) == "other", repr(_labels))
_graph = _planted([(100, 1, "claude.exe", "claude.exe"), (401, 100, "bash.exe", WRAP % "tail -f a"),
                   (402, 401, "bash.exe", WRAP % "tail -f b"), (403, 100, "bash.exe", WRAP % "tail -f c"),
                   (404, 9999, "python.exe", "python watcher.py")])
_graph[401]["start"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 2 * 3600))
_graph[402]["msys_ppid"] = 100
_graph[404]["msys_ppid"] = 403
with (patch.object(shell_census, "watcher_pids", return_value=[404]),
      patch.object(_reap, "process_table", return_value=_graph)):
    _graph_text = shell_census.census({"session_id": SESSION})
case("F9: census keeps the real MSYS link, rejects a reused parent, and hides a real watcher root",
     "pid 402" in _graph_text and "pid 401" in _graph_text and "pid 403" not in _graph_text, repr(_graph_text))
with patch.object(_reap, "registered_sessions", return_value=None):
    try:
        _bad_registry = shell_census.select(_own_chain, session_id=SESSION)
        _bad_registry = [r["owner"] for r in _bad_registry]
    except TypeError as exc:
        _bad_registry = str(exc)
case("F4/F20: malformed registry leaves the census owner unknown", _bad_registry == ["unknown"], repr(_bad_registry))
_split_rows_reg = _reap._Registry()
_split_rows_reg[100] = {SESSION, PEER_SESSION}
with patch.object(_reap, "registered_sessions", return_value=_split_rows_reg):
    try:
        _split_registry = shell_census.select(_own_chain, session_id=SESSION)
        _split_registry = [r["owner"] for r in _split_registry]
    except TypeError as exc:
        _split_registry = str(exc)
case("F16/VD19: a stop whose rows name this session and a second one is unknown, never own",
     _split_registry == ["unknown"], repr(_split_registry))
# VD19: the label reads every registered stop above the shell, not the nearest one.
_two_stops = _planted([(600, 1, "claude.exe", "claude.exe"), (601, 600, "bash.exe", "bash"),
                       (602, 601, "claude.exe", "claude.exe"), (603, 602, "bash.exe", WRAP % "tail -f two.log")])
_two_stops_reg = _reap._Registry()
_two_stops_reg.update({600: {PEER_SESSION}, 602: {SESSION}})
with patch.object(_reap, "registered_sessions", return_value=_two_stops_reg):
    with _reap.invocation(SESSION):
        _two = [r["owner"] for r in shell_census.select(_two_stops, session_id=SESSION)]
case("P21/VD19: a nearer stop naming this session and a farther one naming only a peer reads other",
     _two == ["other"], repr(_two))
# VD19: a stop whose session row cannot be read names no session at all, so it is never read as a peer's. `other`
# takes a stop that names another session, and `unknown` covers everything else (the blind and the mixed case).
for _label, _stops, _want in (
        ("one stop naming only this session", [(100, frozenset({SESSION}))], "own"),
        ("one stop naming this session and a peer", [(100, frozenset({SESSION, PEER_SESSION}))], "unknown"),
        ("one stop naming only a peer", [(200, frozenset({PEER_SESSION}))], "other"),
        ("one unreadable row", [(700, frozenset())], "unknown"),
        ("an unreadable row beside this session's own stop", [(700, frozenset()), (100, frozenset({SESSION}))],
         "unknown")):
    _got = shell_census.stop_label(_stops, SESSION)
    case("VD19: %s reads %s" % (_label, _want), _got == _want, _got)
# VD17: an unreadable `ps -W` view leaves the census silent, even for a shell its Windows chain names own.
# The view is a Windows reader: POSIX reads /proc and `reap._linked` marks the links known, so this platform has no
# link view to be unreadable. Its own unreadable process view is an empty table, whose silence the empty-list case
# below asserts.
_vd17_name = "VD17: an unreadable ps -W view leaves the census silent"
if sys.platform == "win32":
    plant_hosts({100: SESSION, 200: PEER_SESSION, 150: "vd17-session-0000"})
    _vd17_chain = _planted([(150, 1, "claude.exe", "claude.exe"), (151, 150, "bash.exe", WRAP % "tail -f vd17.log")])
    _reap.process_table = lambda: dict(_vd17_chain)
    _reap.ps_text = lambda: None
    _vd17 = shell_census.census({"session_id": "vd17-session-0000"})
    _reap.ps_text = lambda: PS_HEADER
    case(_vd17_name, _vd17 == "", repr(_vd17))
else:
    _platform_skip.skip(_vd17_name, "the link view is a Windows `ps -W` read; POSIX reads /proc and links no MSYS parent")
plant_hosts({100: SESSION, 200: PEER_SESSION})
_reap.process_table = _real_table

def snapshot(rows):
    now = time.time()
    return _reap.Snapshot({row["pid"]: dict(row, start=time.strftime("%Y-%m-%d %H:%M:%S",
                                                                     time.localtime(now - age * 60 - 1))
                                          if isinstance(age := row.get("age"), int) else None)
                           for row in rows if isinstance(row.get("pid"), int)})


# 1. planted violation: a 60-minute claude shell is reported, with the eval body as its tail
procs = [{"pid": 10, "ppid": 1, "age": 60, "cmd": WRAP % "tail -f some.log"}]
rows = shell_census.select(snapshot(procs))
case("planted 60-min shell reported", len(rows) == 1 and rows[0]["pid"] == 10 and rows[0]["tail"] == "tail -f some.log",
     repr(rows))
case("a shell whose owner is unknown changes no action, so it renders nothing",
     rows[0]["owner"] == "unknown" and shell_census.render(rows) == "", shell_census.render(rows))

# 2. clean: young shell and a foreign process are ignored
procs = [{"pid": 11, "ppid": 1, "age": 5, "cmd": WRAP % "sleep 1"},
         {"pid": 12, "ppid": 1, "age": 900, "cmd": "python.exe C:/x/server.py"}]
case("young shell and non-claude process ignored", shell_census.select(snapshot(procs)) == [])

# 3. a bash -c chain (wrapper -> inner bash -> inner bash) collapses to its root pid
procs = [{"pid": 20, "ppid": 1, "age": 70, "cmd": WRAP % "bash roster.sh"},
         {"pid": 21, "ppid": 20, "age": 70, "cmd": WRAP % "bash roster.sh"},
         {"pid": 22, "ppid": 21, "age": 70, "cmd": WRAP % "bash roster.sh"}]
rows = shell_census.select(snapshot(procs))
case("chain collapses to one root", [r["pid"] for r in rows] == [20], repr(rows))

# 4. sidecar launcher with a stale -P stream is flagged STALE
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "run.progress.jsonl").replace("\\", "/")
    open(p, "w").close()
    old = time.time() - 30 * 60
    os.utime(p, (old, old))
    procs = [{"pid": 30, "ppid": 1, "age": 50, "cmd": "bash.exe .claude/scripts/codex_proxy_sidecar.sh -m luna -P \"%s\" -l x" % p}]
    rows = shell_census.select(snapshot(procs))
    txt = shell_census.render(rows)
    case("sidecar with a 30-min-idle -P stream reads its idle minutes", len(rows) == 1 and rows[0]["stream"] is not None
         and rows[0]["stream"] >= 29 and txt == "", txt)

# 4b. a shell running this session's live watcher renders as the wake route, never a hang candidate
WATCH_SESSION = "probe-watcher-session"
WATCHER_PID = os.getpid()
watcher_identity = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + (
    " winpid=%d" % WATCHER_PID if os.name == "nt" else "") + " pid=%d" % WATCHER_PID
watcher_procs = [{"pid": 35, "ppid": 1, "age": 50, "name": "bash.exe",
                  "cmd": WRAP % "python3 .claude/tools/watch_records.py --session --wake"},
                 {"pid": WATCHER_PID, "ppid": 35, "name": "python.exe"}]
os.makedirs(_state_dir, exist_ok=True)
with open(os.path.join(_state_dir, WATCH_SESSION[:8] + ".json"), "w") as fh:
    json.dump({"sidecar_watchers": [{"process": watcher_identity, "records": [], "session": True}]}, fh)
_watcher_text = shell_census.run({"session_id": WATCH_SESSION}, snapshot(watcher_procs))
case("a live watcher shell is silent",
     _watcher_text == '',
     repr(_watcher_text))
_unwatched_text = shell_census.run({"session_id": "nowatch0-0000-0000-000000000000"}, snapshot(watcher_procs))
case("the same unresolved shell without a registered watcher stays silent too",
     _unwatched_text == "", repr(_unwatched_text))

# A live registered pane is the session's own progress view, like its watcher: silent, never a shell to decide about.
PANE_SESSION = "probe-pane0-session"
pane_procs = [{"pid": 36, "ppid": 1, "age": 50, "name": "bash.exe",
               "cmd": WRAP % "python3 .claude/tools/watch_records.py --pane"},
              {"pid": WATCHER_PID, "ppid": 36, "name": "python.exe"}]
with open(os.path.join(_state_dir, PANE_SESSION[:8] + ".json"), "w") as fh:
    json.dump({"sidecar_pane": watcher_identity}, fh)
case("this session's live pane is listed among its watchers", WATCHER_PID in shell_census.watcher_pids(PANE_SESSION),
     repr(shell_census.watcher_pids(PANE_SESSION)))

# 5. empty input renders nothing (the hook is silent, not "clean")
case("empty process list renders empty string", shell_census.render(shell_census.select({})) == "")


def ancestry(own_root_pid=100):
    """Full-table entries for a synthetic ancestry: pid 999 (the hook) -> 500 (an intermediate bash) -> `own_root_pid`,
    a pid the client's registry names for SESSION (`plant_hosts`)."""
    return [
        {"pid": 999, "ppid": 500, "name": "python.exe", "cmd": None, "age": None},
        {"pid": 500, "ppid": own_root_pid, "name": "bash.exe", "cmd": None, "age": None},
        {"pid": own_root_pid, "ppid": 1, "name": "node.exe", "cmd": None, "age": None},
    ]


# 6. own ownership: a shell whose nearest registered pid above it serves this session is "own", not "other" and not
# "unknown"
procs = ancestry() + [{"pid": 40, "ppid": 100, "age": 60, "name": "bash.exe", "cmd": WRAP % "tail -f own.log"}]
rows = shell_census.select(snapshot(procs), session_id=SESSION)
case("a shell below this session's registered pid is classified own",
     len(rows) == 1 and rows[0]["owner"] == "own", repr(rows))
case("own row renders its pid", "pid 40" in shell_census.render(rows))

# 7. other-session ownership: a shell whose nearest registered pid serves a DIFFERENT session is silent
procs = ancestry() + [
    {"pid": 200, "ppid": 1, "name": "node.exe", "cmd": None, "age": None},  # a peer session's registered pid
    {"pid": 41, "ppid": 200, "age": 60, "name": "bash.exe", "cmd": WRAP % "tail -f peer.log"},
]
rows = shell_census.select(snapshot(procs), session_id=SESSION)
txt = shell_census.render(rows)
case("a shell below another session's registered pid is classified other", rows[0]["owner"] == "other", repr(rows))
case("other-session shells are silent", txt == '', txt)

# 8. unknown ancestry: a shell whose ppid chain breaks before reaching a registered pid is classified unknown
# (never own) and renders nothing: no action follows from it
procs = ancestry() + [{"pid": 42, "ppid": 9999, "age": 60, "name": "bash.exe", "cmd": WRAP % "tail -f orphan.log"}]
rows = shell_census.select(snapshot(procs), session_id=SESSION)
txt = shell_census.render(rows)
case("broken ancestry chain is owner unknown, not own",
     rows[0]["owner"] == "unknown" and txt == "", txt)

# --- emission / dedupe (drives shell_census.run(), the per-session path main() calls) ---

def _clear_session_state():
    try:
        os.remove(shell_census.state_path(SESSION))
    except OSError:
        pass


# 9. same set twice in one session: second call is silent
_clear_session_state()
procs = ancestry() + [{"pid": 40, "ppid": 100, "age": 60, "name": "bash.exe", "cmd": WRAP % "tail -f own.log"}]
first = shell_census.run({"session_id": SESSION}, snapshot(procs))
second = shell_census.run({"session_id": SESSION}, snapshot(procs))
case("first call of a new set emits", bool(first), repr(first))
case("identical second call is silent", second == "", repr(second))

# 10. a new own shell (an additional pid) changes the key and re-emits
procs_plus = procs + [{"pid": 43, "ppid": 100, "age": 60, "name": "bash.exe", "cmd": WRAP % "tail -f second.log"}]
third = shell_census.run({"session_id": SESSION}, snapshot(procs_plus))
case("a new own shell re-emits", bool(third) and "pid 43" in third, repr(third))

# 11. the same shell turning STALE (its -P stream crossing the threshold) changes the key
_clear_session_state()
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "run.progress.jsonl").replace("\\", "/")
    open(p, "w").close()
    fresh = time.time() - 1 * 60
    os.utime(p, (fresh, fresh))
    sidecar_procs = ancestry() + [{"pid": 50, "ppid": 100, "age": 60, "name": "bash.exe",
                                    "cmd": "bash.exe .claude/scripts/codex_proxy_sidecar.sh -m luna -P \"%s\" -l x" % p}]
    now0 = time.time()
    fresh_emit = shell_census.run({"session_id": SESSION}, snapshot(sidecar_procs), now=now0)
    stale_emit = shell_census.run({"session_id": SESSION}, snapshot(sidecar_procs), now=now0 + 11 * 60)
    case("fresh stream emits once", bool(fresh_emit), repr(fresh_emit))
    case("stream turning STALE re-emits", bool(stale_emit) and "STALE" in stale_emit, repr(stale_emit))
    unchanged = shell_census.run({"session_id": SESSION}, snapshot(sidecar_procs), now=now0 + 11 * 60)
    case("unchanged STALE state re-asked is silent", unchanged == "", repr(unchanged))

# 13. after clear_compaction_keys, the identical set emits again
_clear_session_state()
resumed = shell_census.run({"session_id": SESSION}, snapshot(procs))
silent_again = shell_census.run({"session_id": SESSION}, snapshot(procs))
import _hook_state  # noqa: E402
_hook_state.clear_compaction_keys(SESSION)
post_compaction = shell_census.run({"session_id": SESSION}, snapshot(procs))
case("set up: first emits, second silent", bool(resumed) and silent_again == "")
case("identical set re-emits once after a compaction", bool(post_compaction), repr(post_compaction))

# 13d. a process with no readable start time must not suppress the valid shells
procs = [{"pid": 60, "ppid": 1, "age": 70, "cmd": WRAP % "bash roster.sh"},
         {"pid": 61, "ppid": 1, "age": "old", "cmd": WRAP % "bash bad_age.sh"},
         {"pid": 62, "ppid": "nope", "age": 80, "cmd": WRAP % "bash bad_ppid.sh"}]
try:
    rows = shell_census.select(snapshot(procs))
except Exception as exc:
    rows = "raised %s: %s" % (type(exc).__name__, exc)
case("a missing start time is skipped and a bad parent link does not hide a valid shell",
     isinstance(rows, list) and sorted(r["pid"] for r in rows) == [60, 62], repr(rows))


# 13f. a long shell whose owner session is proven dead gets that fact on its row (pid, age, CPU,
# session, launch membership); a live session's shell stays silent; an untagged shell keeps the
# unknown-owner wording. Nothing is stopped and no ledger row is written: the census only reports.
import json as _json  # noqa: E402
import tempfile as _tempfile  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import reap as _reap  # noqa: E402

CENSUS_SESSION = "census-session-0001"
DEAD = "deaddead-1111-2222-3333-444444444444"
OTHER_PROJECT_DEAD = "99999999-1111-2222-3333-444444444444"
SWEEP_LIVE = "11111111-2222-3333-4444-555555555555"
PANE = ('"C:\\Program Files\\Git\\bin\\bash.exe" -c "source /c/x/.claude/shell-snapshots/snap-b.sh '
        '2>/dev/null || true && eval \'python3 .claude/tools/watch_records.py --pane\' < /dev/null"')


def _env(launch=None, session=None, parent=None):
    out = b"PATH=/usr/bin\0"
    for k, v in (("SIDECAR_LAUNCH_ID", launch), ("CLAUDE_CODE_SESSION_ID", session),
                 ("SIDECAR_PARENT_SESSION_ID", parent)):
        if v:
            out += k.encode() + b"=" + v.encode() + b"\0"
    return out


_census_root = _tempfile.mkdtemp(prefix="shell_census_proof_")
_projects = _Path(_census_root) / "projects"
(_projects / "C--x-{{PROJECT_NAME}}").mkdir(parents=True)
(_projects / "C--y-Elsewhere").mkdir()
(_projects / "C--y-Elsewhere" / (OTHER_PROJECT_DEAD + ".jsonl")).write_text("{}\n", encoding="utf-8")
for _sid in (CENSUS_SESSION, DEAD):
    (_projects / "C--x-{{PROJECT_NAME}}" / (_sid + ".jsonl")).write_text("{}\n", encoding="utf-8")
_reg = _Path(_census_root) / "sessions"
_reg.mkdir()
for _pid, _sid in ((100, CENSUS_SESSION), (910, SWEEP_LIVE)):
    (_reg / ("%d.json" % _pid)).write_text(_json.dumps({"pid": _pid, "sessionId": _sid}), encoding="utf-8")
_envs = {501: _env(session=DEAD), 502: _env(session=DEAD), 511: _env(session=SWEEP_LIVE)}
_killed = []
_reap.PROJECTS_ROOT = _projects
_reap.session_registry_dirs = lambda: [_reg]
_reap.environ_of = lambda pid: _envs.get(pid, b"")
_reap.launch_environ = _reap.environ_of
_reap.msys_environ = lambda pid: b""
_reap.process_exited = lambda pid, start: False
_reap.taskkill = lambda pid: (_killed.append(pid) or True)
_reap.LEDGER = _Path(_census_root) / "ledger.jsonl"

census_procs = [
    {"pid": 100, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe --session-id " + CENSUS_SESSION},
    # the pane wrapper's ancestry no longer reaches a session root: only its own tag names one
    {"pid": 501, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300, "cpu": 7300},
    {"pid": 502, "ppid": 501, "name": "python3.exe", "cmd": "python3 .claude/tools/watch_records.py --pane", "age": 300},
    {"pid": 910, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe"},
    {"pid": 511, "ppid": 910, "name": "bash.exe", "cmd": PANE, "age": 300},
    {"pid": 520, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300, "cpu": 4000},
]
_census_text = shell_census.run({"session_id": CENSUS_SESSION}, snapshot(census_procs))
case("a dead session's long shell renders its facts and no process is stopped",
     _killed == [] and "pid 501" in _census_text and "deaddead" in _census_text
     and not _reap.LEDGER.exists(), repr(_census_text))
case("the dead-session row carries the CPU cost that mattered", "CPU-hours" in _census_text, repr(_census_text))
_census_again = shell_census.run({"session_id": CENSUS_SESSION}, snapshot(census_procs))
case("an identical dead-session set is delivered once, not at every prompt", _census_again == "", repr(_census_again))
case("a live session's shell and an untagged shell are silent",
     "pid 511" not in _census_text and "pid 520" not in _census_text, repr(_census_text))
# P18/VD16: a dead session's tag on a shell below a live, unregistered Claude host is that host's work, never a dead
# session's shell: the census stays silent.
_envs[993], _envs[992] = _env(session=DEAD), _env()
_host_text = shell_census.run({"session_id": CENSUS_SESSION}, snapshot([
    {"pid": 100, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe --session-id " + CENSUS_SESSION},
    {"pid": 991, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe"},
    {"pid": 992, "ppid": 991, "name": "bash.exe", "cmd": "bash -c wrap"},
    {"pid": 993, "ppid": 992, "name": "bash.exe", "cmd": PANE, "age": 300}]))
case("P18/VD16: a shell below a live unregistered Claude host is silent, never a dead session's",
     "pid 993" not in _host_text, repr(_host_text))
# F12/VD19: this session's own shell under a live peer whose session row cannot be read. The blind stop used to read
# "other", so prove_rows skipped the row; it names no session, so the label is unknown and the row's own tag proves it.
(_reg / "701.json").mkdir()
_envs[702] = _env(parent=CENSUS_SESSION)
_blind_text = shell_census.run({"session_id": CENSUS_SESSION}, snapshot([
    {"pid": 100, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe --session-id " + CENSUS_SESSION},
    {"pid": 701, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe"},
    {"pid": 702, "ppid": 701, "name": "bash.exe", "cmd": PANE, "age": 300}]))
case("F12/VD19: this session's own shell below an unreadable session row renders as own",
     "pid 702" in _blind_text, repr(_blind_text))

# 13h. the census names the owner the reaper's dead-session rule names: SIDECAR_PARENT_SESSION_ID first.
# A row whose own session id is dead while its parent session is live is that live session's, never "no live host".
_envs[530] = _env(session=DEAD, parent=SWEEP_LIVE)
_envs[531] = _env(session=SWEEP_LIVE, parent=DEAD)
_envs[532] = _env(session=SWEEP_LIVE, parent=OTHER_PROJECT_DEAD)
_split = [{"pid": 100, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe --session-id " + CENSUS_SESSION},
          {"pid": 910, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe"},
          {"pid": 530, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300},
          {"pid": 531, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300},
          {"pid": 532, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300}]
_split_rows = shell_census.select(snapshot(_split), session_id=CENSUS_SESSION)
shell_census.prove_rows(_split_rows, snapshot(_split), CENSUS_SESSION)
_by_pid = {r["pid"]: r.get("owner") for r in _split_rows}
case("a row whose own session id is dead and whose parent session is live is not labelled dead",
     _by_pid.get(530) == "other", repr(_by_pid))
case("a row whose parent session is dead is labelled dead although its own id is live",
     _by_pid.get(531) == "dead", repr(_by_pid))
case("a dead session of another project is not this session's to decide",
     _by_pid.get(532) == "other", repr(_by_pid))
_split_text = shell_census.render(_split_rows)
case("the rendered census names only the dead parent's row",
     "pid 531" in _split_text and "pid 530" not in _split_text and "pid 532" not in _split_text, repr(_split_text))

# 13j. the census labels only what the reaper would take: a displayed row whose owner is dead but whose launch has a
# live launcher is the launcher's to finish (the reaper refuses it), and a row below a live registered host is that
# host's work, whatever session its own tags carry (a process from before the host's `/clear`). Both stay silent.
_envs[540] = _env(launch="L540", parent=DEAD)
_envs[541] = _env(launch="L540", session=DEAD)
_envs[550] = _env(session=DEAD)
_held = [{"pid": 100, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe --session-id " + CENSUS_SESSION},
         {"pid": 910, "ppid": 1, "name": "claude.exe", "cmd": "C:/x/claude.exe"},
         {"pid": 540, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300},
         {"pid": 541, "ppid": 9999, "name": "bash.exe", "cmd": "bash .claude/scripts/anthropic_sidecar.sh -l L540"},
         {"pid": 550, "ppid": 910, "name": "bash.exe", "cmd": PANE, "age": 300},
         {"pid": 530, "ppid": 9999, "name": "bash.exe", "cmd": PANE, "age": 300}]
_held_rows = shell_census.select(snapshot(_held), session_id=CENSUS_SESSION)
shell_census.prove_rows(_held_rows, snapshot(_held), CENSUS_SESSION)
_held_by_pid = {r["pid"]: r.get("owner") for r in _held_rows}
_held_text = shell_census.render(_held_rows)
case("a row whose launch has a live launcher is not labelled dead, and renders nothing (VD4)",
     _held_by_pid.get(540) != "dead" and "pid 540" not in _held_text, repr((_held_by_pid, _held_text)))
case("a row below a live registered host is not labelled dead, whatever session its own tags carry (VD6)",
     _held_by_pid.get(550) != "dead" and "pid 550" not in _held_text, repr((_held_by_pid, _held_text)))

# 14. malformed stdin: main() exits 0 with no traceback
import subprocess  # noqa: E402
hook_path = os.path.join(HERE, "..", "hooks", "shell_census.py")
env = dict(os.environ)
env["HARNESS_HOOK_STATE_DIR"] = _state_dir
proc = subprocess.run([sys.executable, hook_path], input="not json{{{", capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=30)
case("malformed stdin exits 0", proc.returncode == 0, "rc=%r stderr=%r" % (proc.returncode, proc.stderr))
case("malformed stdin produces no traceback", "Traceback" not in proc.stderr, proc.stderr)

# 14b. a process whose command line holds a byte cp1252 leaves undefined (UTF-8 of the hourglass is E2 8F B3)
# must not empty the table the census reads. The real PowerShell emits UTF-8 only under a UTF-8 console, so
# reap's own subprocess.run is redirected to a stub that writes the UTF-8 bytes PowerShell writes there; the
# decoding kwargs reap passes are the thing under test.
STUB = (
    "import json, sys\n"
    "rows = [{'ProcessId': 7, 'ParentProcessId': 1, 'Name': 'python.exe', 'CommandLine': 'python.exe -c x \\u23f3',\n"
    "         'Start': '2026-11-28 01:00:00', 'Cpu': 3},\n"
    "        {'ProcessId': 8, 'ParentProcessId': 7, 'Name': 'node.exe', 'CommandLine': None, 'Start': None, 'Cpu': None}]\n"
    "sys.stdout.buffer.write(json.dumps(rows, ensure_ascii=False).encode('utf-8'))\n"
)
PROBE = (
    "import json, subprocess, sys\n"
    "sys.path.insert(0, sys.argv[1]); import reap\n"
    "real = subprocess.run\n"
    "def run(args, **kw):\n"
    "    return real([sys.executable, '-c', sys.argv[2]], **kw)\n"
    "reap.subprocess.run = run\n"
    "print(json.dumps({str(k): v for k, v in reap._cim_table().items()}, ensure_ascii=True))\n"
)
penv = dict(os.environ)
penv["PYTHONUTF8"] = "0"  # a session without UTF-8 mode decodes `text=True` output in the ANSI code page
pr = subprocess.run([sys.executable, "-c", PROBE, os.path.join(HERE, "..", "tools"), STUB], capture_output=True,
                    encoding="utf-8", errors="replace", env=penv, timeout=60)
try:
    listed = json.loads(pr.stdout)
except Exception:
    listed = {}
case("a UTF-8 process list with an hourglass in a command line keeps reap's table populated",
     len(listed) == 2 and listed.get("7", {}).get("pid") == 7 and "python.exe -c x" in (listed["7"].get("cmd") or ""),
     "listed=%r stderr=%r" % (listed, pr.stderr[-300:]))
case("a UTF-8 process list raises no reader-thread exception", "Exception in thread" not in pr.stderr, pr.stderr[-300:])

print("\ntest_shell_census: %d failed" % fails)
sys.exit(1 if fails else 0)
