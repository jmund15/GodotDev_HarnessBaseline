#!/usr/bin/env python3
"""reap.py — stop a process no other session owns, on the facts the tool observes, on the record.

    python3 .claude/tools/reap.py <pid> [<pid> ...] [--why "<note>"] [--reason orphan] [--dry-run]

A raw kill cannot show what it kills, so the classifier denies it. This tool shows it, and refuses on the
facts it observes, never on a stated reason (incident:
auto-memory/archive/feedback_guard_denial_of_justified_work_fix_the_guard.md). Whether the owner ordered a
stop is the auto-mode classifier's to judge: the pids and the --why note are in the command line it reads,
beside the whole transcript. The tool reads no transcript for it, no stop verb, no keep word and no name
(instruction_quality §3).

  default     no --reason. A target that is not `never` and not another session's is killed: this session's
              own, and one no session owns (an app the owner launched). The ledger row records the proof,
              `unclaimed` for the second. --why is a note for the ledger, optional, never a gate.

  ownership   structure decides by pid whenever a parent chain above the target reaches a Claude host: the first
              stop on every chain that has one must be this session's own host pid (CLAUDE_PID), or the target is
              refused: `peer` when a stop has a registry row (naming the sessions it serves), `unknown` when it is
              an unregistered Claude host. A seat is no stop: its launch tags, not its row, decide launch ownership.
              Only a detached target (no Claude host above it on any chain) is decided by its own environment:
              - its OWN CLAUDE_CODE_SESSION_ID names this session, the proof that survives the launcher wrapper
                being killed and so covers the hung-run case;
              - it is a detached sidecar child (launcher scrubs CLAUDE_*, wrapper exits) whose
                SIDECAR_PARENT_SESSION_ID tag names this session, or, launched before that tag
                existed, whose CLAUDE_CODE_SIDECAR_PROMPT_FILE is a -f this session's transcript
                launched;
              - only when the environment is unreadable, its command line names a dispatch record
                whose parentSessionId is this session.
              Another session's: a sidecar prompt file this session never launched, or, with the
              environment unreadable, a dispatch record whose parentSessionId names a different session.
              A target claimed by another session is refused. A registry row never grants ownership.
              Only `--reason orphan` can reach its proven dead-session leftovers. An unreadable registry
              refuses every stop and cannot prove a target unclaimed.
  never       a session host, an MCP server, a shared
              transport proxy, a codex.exe whose parent is ChatGPT.exe (the app runs it headless, with
              no window). A registered pid, a claude/claude.exe image or the node-launched host row
              (`host_kind`) is a seat only when its own environment carries SIDECAR_SEAT_LAUNCH_ID, which
              every harness launcher sets on its seat, and a host otherwise, an unreadable environment
              included: a host is never a target, and the owner's word stops one through kill_guard's
              HARNESS_ALLOW_KILL bypass. A proxy is shared when its EXECUTABLE (the image name, never argument text)
              is claude-code-proxy and its environment carries no SIDECAR_LAUNCH_ID; a text-only shim is
              never a transport proxy.
              A never-kill member INSIDE a target's tree is spared and the rest of the tree dies;
              a never-kill TARGET is refused outright, because its children are its own.
  reason      optional; `orphan` is the one class, verified from evidence, not from prose, and the only one that
              reaches a process no reason-free stop reaches (a dead session's leftover, below). It needs the target's
              parent gone from the process table; for a process carrying SIDECAR_LAUNCH_ID=X that is not itself a
              launcher (a seat child), no launcher of X lives instead (see `launchers` below). Omit --reason for
              every other stop. A retired class (`duplicate`, `stalled`, `superseded`, `queued`, `owner`) refuses with
              exit 2 and says so, even with its old evidence flags; `inspect` and `leftovers` as the first word
              refuse and name their stand-in.
  dispatch    a DISPATCH SERVER carries SIDECAR_LAUNCH_ID=X and is a claude-code-proxy executable, a
  servers     text_only_shim.py python process, or the nohup wrapper of either. A sidecar launch starts
              them detached and stops them in an exit trap, which a TerminateProcess never runs.
              Ownership is the session proof above, over the server's own environment.
              orphan on a dispatch server: no live process OTHER than dispatch servers carries X (the
              launcher and the seat child are gone); a live one refuses, naming it. The parent-gone
              test does not apply, because a detached server's parent proves nothing.
              Killing (or dry-running) a process that carries X and is not itself a dispatch server
              also kills every dispatch server carrying X that the ownership proof covers, printed as
              `KILLED <pid> ... (dispatch server of launch X)` (`DRY` under --dry-run).
  launchers   a launcher of X is a live `*_sidecar.sh` bash that carries X, or that is an ancestor of the
              target: a direct launch exports X after its own bash started, and an MSYS process's block
              holds only what its native parent gave it, so only a fan-out's launchers carry it. One
              carrying SIDECAR_SEAT_LAUNCH_ID=X runs inside the seat and is not its launcher.
  dead        `orphan` also reaches a process of ANOTHER session when it is not a launcher, its owning
  session     session (SIDECAR_PARENT_SESSION_ID, else CLAUDE_CODE_SESSION_ID) has no live host, and it
              has no live launcher (a launch id) or no live parent (none): nothing can consume its
              result. The targets' own trees and console hosts (conhost.exe) inherit the session id and
              never count as its host. The host test:
              a session is live when a live SESSION HOST serves it: a live process's
              `<login>/sessions/<pid>.json` row names it (the default login, CLAUDE_CONFIG_DIR and every
              seat login the model registry declares; `core_logins` names the first two when no model
              registry exists). A tool shell, MCP server or console host that merely
              carries the id is a DEPENDENT, never a host: it outlives the session, so counting it
              kept dead sessions looking alive for days (2026-11-10). A live claude process with no
              registry row leaves liveness unknown when a child's environment names a session.
              An unreadable child environment or a child tagged with the queried session cannot be
              ruled out by a row naming another session. An unreadable process table or registry
              also leaves liveness unknown.
              A parent that is alive does not clear a dead session's leftover: a pane watcher's bash
              wrapper outlives the session that launched it. A leftover whose owner transcript names
              another project is that project's to stop.
              A process whose ancestry reaches a live registered pid (a host or a seat) or a live Claude
              host, registered or not, is that host's work, whatever session its own tags name, so it is never
              a leftover: a live host's processes from before its `/clear` still carry the old id. One decider
              (`leftover_check`) serves this path, the stray path and the shell census.
  ledger      every kill (and every refusal) is appended to .claude/logs/reap_ledger.jsonl.

    python3 .claude/tools/reap.py live-launch [--prompt <file>] [--label <name>] [--record <file>]
                                              [--resume <sid>] [--self <winpid>] [--launch <id>] [--fanout <id>]

The sidecar duplicate-launch scan (scripts/lib/sidecar_common.sh, tools/sidecar_fanout.py): every live
launcher whose -f names <file> or whose -r is <sid>, and every seat child whose CLAUDE_CODE_SIDECAR_PROMPT_FILE
is <file> or whose command line resumes <sid>, printed with its launch id, age and the reap command that
stops it. A prompt match is a duplicate only for the same JOB when the caller names one: a launcher whose -l
is <name> or whose -R is <file>, or a seat child whose CLAUDE_CODE_SIDECAR_LABEL is <name>. Jobs that share a
brief under their own label and record (an A/B's arms) are not duplicates; with neither flag the prompt alone
is the key, and a seat child carrying no label cannot be matched to a named job.
Never a match: <winpid> with its ancestors and descendants, this scan's own ancestors, a process
carrying launch <id>, a bash -c wrapper whose launcher's -R record's .pid names launch <id>, and a job of
fan-out <id> (SIDECAR_FANOUT_ID; siblings share a brief by design). The record exemption covers only -c
wrappers, never launcher or seat processes: a second launch reusing -R must still refuse.
Exit 0 none, 3 at least one, 4 process table unreadable (a warning; the caller launches), 2 bad usage.

    python3 .claude/tools/reap.py end-seat <launch id>

A launcher's own stop of its ended seat (scripts/lib/sidecar_common.sh, after the terminal-result grace): every
process carrying SIDECAR_SEAT_LAUNCH_ID=<launch id> dies, with a ledger row; never-kill members, dispatch servers
and a nested launch's launcher (its own job) are spared with their subtrees. It finds the seat by tag, not by tree: a seat process whose Windows parent exited (claude.exe after
the subshell that ran env) is outside every tree walk. Exit 0 none left, 1 a kill failed or the table is
unreadable, 2 bad usage.

The kill stops the target's verified tree member by member, deepest first (`taskkill /PID <pid> /F`, never `/T`,
which walks reused OS parent pids; a child belongs to a parent only if the parent started no later). A launcher
detaches its headless claude seat outside that tree, so killing a process whose tree carries launch X also kills each owned process carrying
SIDECAR_SEAT_LAUNCH_ID=X (its never-kill members spared), printed `KILLED <pid> ... (seat of launch X)`.
Exit 0 = every target killed (or dry-run); 2 = at least one target refused (nothing partial
is hidden: refused targets are listed, killed ones are killed).

MSYS pids (what Git Bash `kill` and `ps` print) are mapped to Windows pids through `ps -W`.
"""
import argparse
import contextlib
import datetime
import json
import os
try:
    import ctypes
    from ctypes import wintypes
except ImportError:  # pragma: no cover
    ctypes = None
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / ".claude" / "hooks"))
import _msys  # noqa: E402
import _shell_lex  # noqa: E402
from _shell_lex import is_python  # noqa: E402
import _hook_state  # noqa: E402
import _win_home  # noqa: E402
import _win_processes  # noqa: E402
from _win_path import drive_path, native_path  # noqa: E402

LEDGER = REPO / ".claude" / "logs" / "reap_ledger.jsonl"
STOPPED_LAUNCHES_KEY = "sidecar_stopped_launches"  # session hook state; watch_records.py reads it
sys.path.insert(0, str(REPO / ".claude" / "tools"))
import _logins  # noqa: E402
import sidecar_argv  # noqa: E402
import cli_usage  # noqa: E402

PROJECTS_ROOT = Path(_logins.session_projects_dir())
# `orphan` is the one --reason class: it alone reaches a dead session's leftover, which no reason-free stop does.
RETIRED_REASON_SAYS = ("omit --reason: a target of this session, or one no session claims, needs none. Read the facts "
                       "yourself (--dry-run prints the tree and the proof; a launch's journal holds its stalled rows) "
                       "and name the pid")
RETIRED_REASONS = frozenset({"owner", "duplicate", "stalled", "superseded", "queued"})
RETIRED_COMMANDS = {
    "inspect": "--dry-run prints the ownership proof, or the refusal that names the owning session; "
               "tools/tree_cpu.py <winpid> prints CPU",
    "leftovers": "the per-prompt [shells] census lists a dead session's leftovers; stop one with "
                 "reap.py <pid> --reason orphan"}
REAP_ACCEPTS = "PIDS... [--reason orphan] [--why TEXT] [--dry-run]"
REAP_EXAMPLE = "python3 .claude/tools/reap.py 12345 --dry-run"


def build_parser():
    ap = cli_usage.ShapeParser(description=__doc__.splitlines()[0],
                               formatter_class=argparse.RawDescriptionHelpFormatter,
                               epilog="orphan: the one --reason class. It also reaches a dead session's leftover, "
                                      "on proof that nothing can consume its result.")
    ap.accepts, ap.example = REAP_ACCEPTS, REAP_EXAMPLE
    ap.add_argument("pids", nargs="+", type=int, help="Windows or MSYS pids")
    ap.add_argument("--reason", help="orphan, to stop another session's dead leftover; omit it for every other stop")
    ap.add_argument("--why", default="", help="optional note for the ledger, recorded verbatim; never a gate")
    ap.add_argument("--dry-run", action="store_true")
    return ap


# Never a target, whoever owns it: a session host (`host_kind`), a background pty host, an MCP server. A shared
# transport proxy is judged by image name and environment in never_reason, not by command-line text.
# Executable + server signature inside one argument token (flags may precede the script), not a bare word:
# `-u ENABLE_LSP_TOOL` sits in every sidecar's env cleanup. The LSP signature `-ls` sits in a non-flag token or in an
# option's value after `=` (an option's next-word value is a token of its own), after at least one character, ending
# the token or preceding a dot (`csharp-ls.dll`, `lua-ls`, `--require=C:/x/peer-ls.js`): a bare `-ls` flag is no
# server.
MCP_OTHER_INTERPRETERS = frozenset({"node", "pwsh", "dotnet"})


def mcp_interpreter(image):
    """True when the process image `image` can host an MCP or LSP server: any Python spelling
    (`_shell_lex.is_python`), `node`, `pwsh` or `dotnet`."""
    return is_python(image) or _shell_lex.base(image) in MCP_OTHER_INTERPRETERS


NEVER_SIGNATURES = (
    re.compile(r"mcp-|mcp_|-mcp|_mcp|semantic-search"),
    re.compile(r"(?:^[^-]|[=]).*-ls(?:\.|$)"),
)
# A Claude Code process is its image: the binary a launcher or a user starts. A running binary the auto-updater
# renamed keeps its launch-time name in the process table, so no renamed form joins the set.
CLAUDE_IMAGES = frozenset({"claude", "claude.exe"})
# The one text row: a client up to 2.1.112 runs the host as a node script (an npm install), and the image `node` is
# every node process's. The script is the first argument not starting with `-`: `claude-code/cli.js` (the shim, either
# separator) or a file named `claude` (the shebang). Deleted when no supported client runs the host through node.
NODE_IMAGES = frozenset({"node", "node.exe"})
NODE_HOST_SCRIPT = re.compile(r"(?:claude-code[\\/]cli\.js|(?:^|[\\/])claude)$", re.I)
SEAT_RESUME = re.compile(r"--resume[=\s]+\"?([A-Za-z0-9_-]+)")
LAUNCHER_SCRIPT = re.compile(r"[\w.-]*_sidecar\.sh\b", re.I)
PROXY_IMAGE = re.compile(r"^claude-code-proxy[\w.-]*$", re.I)
SHIM_SCRIPT = re.compile(r"text_only_shim\.py\b", re.I)
NOHUP_PROXY = re.compile(r"claude-code-proxy[\w.-]*(?:\.exe)?\"?\s+serve\b", re.I)
LAUNCH_ENV = b"SIDECAR_LAUNCH_ID="
# Per-invocation caches (environment blocks, `ps -W`, the launch census); None outside main().
_RUN = None
# The launcher's -R takes ANY path (docs: "run-record path"), so the matcher must not demand a
# suffix. 2026-09-18: it required ".record.json" while every real dispatch passed
# "-R .claude/scratch/plancheck/rec_arch.json", so the record proof never ran and two hung sidecars
# could not be reaped.
RECORD_RE = re.compile(r"(?:-R|--record)\s+\"?([^\s\"]+)")
SID_ENV = b"CLAUDE_CODE_SESSION_ID="
# A sidecar launcher scrubs CLAUDE_* from its child and detaches it, so the child carries neither this
# session's id nor its ancestry. The launcher tags the child with its parent session instead; a child
# launched before the tag existed still names its prompt file, which this session's transcript launched.
PARENT_ENV = b"SIDECAR_PARENT_SESSION_ID="
PROMPT_ENV = b"CLAUDE_CODE_SIDECAR_PROMPT_FILE="
LABEL_ENV = b"CLAUDE_CODE_SIDECAR_LABEL="
SEAT_ENV = b"SIDECAR_SEAT_LAUNCH_ID="
FANOUT_ENV = b"SIDECAR_FANOUT_ID="


# ----------------------------------------------------------------- process table
def _proc_table():
    """The POSIX process table from /proc, in process_table's row shape; {} when /proc is unreadable."""
    try:
        names = [n for n in os.listdir("/proc") if n.isdigit()]
        with open("/proc/stat", encoding="utf-8") as fh:
            boot = next(int(line.split()[1]) for line in fh if line.startswith("btime "))
        tick = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, StopIteration):
        return {}
    out = {}
    for name in names:
        pid = int(name)
        try:
            with open("/proc/%s/stat" % name, "rb") as fh:
                stat = fh.read().decode("utf-8", "replace")
            with open("/proc/%s/cmdline" % name, "rb") as fh:
                cmd = fh.read().decode("utf-8", "replace").replace("\0", " ").strip()
        except OSError:
            continue  # exited between the listing and the read
        head, _sep, tail = stat.rpartition(")")
        fields = tail.split()
        if not head or len(fields) < 20:
            continue
        started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(boot + int(fields[19]) / tick))
        out[pid] = {"pid": pid, "ppid": int(fields[1]), "name": head.partition("(")[2],
                    "cmd": cmd, "start": started,
                    "cpu": (int(fields[11]) + int(fields[12])) / tick}
    return out


def _on_windows():
    return os.name == "nt"


def process_table(timeout=60):
    """{pid: {pid, ppid, name, cmd, start, cpu}} for every process: the Win32 snapshot on Windows (CIM when it
    cannot be read), /proc elsewhere. `cpu` is the cumulative user+kernel seconds the OS reports, or None.
    Empty dict when unreadable."""
    if not _on_windows():
        return _proc_table()
    return _win32_table() or _cim_table(timeout)


def _win32_table():
    """process_table's Windows reader (`hooks/_win_processes.py`); {} when unreadable, so the caller falls back
    to CIM."""
    try:
        return _win_processes.table()
    except OSError:
        return {}


def _cim_table(timeout=60):
    """process_table's Windows reader, through Get-CimInstance. Empty dict when unreadable."""
    ps = ("Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, Name, CommandLine,"
          " @{n='Start';e={$_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss')}},"
          " @{n='Cpu';e={if ($_.KernelModeTime -ne $null -and $_.UserModeTime -ne $null)"
          " { [long](($_.KernelModeTime + $_.UserModeTime) / 10000000) } else { $null }}}"
          " | ConvertTo-Json -Compress")
    for exe in ("pwsh", "powershell"):
        try:
            r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", ps],
                               capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                               env=_win_home.spawn_env())
        except Exception:
            continue
        if r.returncode != 0 or not (r.stdout or "").strip():
            continue
        try:
            # strict=False: one process's command line may carry a raw control character (a probe
            # passing \x1b, a stray \x01). Rejecting the whole document blanks the table, and an
            # empty table refuses every kill on the machine.
            rows = json.loads(r.stdout, strict=False)
        except ValueError:
            continue
        out = {}
        for row in rows if isinstance(rows, list) else [rows]:
            pid = row.get("ProcessId")
            if isinstance(pid, int):
                out[pid] = {"pid": pid, "ppid": row.get("ParentProcessId"), "name": row.get("Name") or "",
                            "cmd": row.get("CommandLine") or "", "start": row.get("Start") or "",
                            "cpu": row.get("Cpu")}
        return out
    return {}


def winpid_from_ps(text, msys_pid):
    """WINPID for an MSYS pid from `ps -W` text, else None."""
    lines = [ln.split() for ln in (text or "").splitlines() if ln.strip()]
    if not lines or "WINPID" not in lines[0]:
        return None
    col = lines[0].index("WINPID")
    for r in lines[1:]:
        if r and r[0] == str(msys_pid) and len(r) > col and r[col].isdigit():
            return int(r[col])
    return None


def resolve_pid(pid, table):
    """A Windows pid in the table, mapping an MSYS pid through `ps -W` when needed; None when gone."""
    if pid in table:
        return pid
    try:
        r = subprocess.run([_msys.tool("ps"), "-W"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        mapped = winpid_from_ps(r.stdout, pid) if r.returncode == 0 else None
    except Exception:
        mapped = None
    return mapped if mapped in table else None


class Snapshot(dict):
    """One invocation's process table (`snapshot`). `links` is the state of its `ps -W` view: None until the first
    graph read builds the MSYS links, then True (parsed, or no MSYS reader on this platform) or False (unreadable)."""
    links = None


def snapshot():
    """`process_table()` as a `Snapshot`: every route reads this one table, and its MSYS links are built on the first
    graph read, so a reader that never walks the graph pays no `ps -W` read."""
    return Snapshot(process_table())


def _linked(table):
    if isinstance(table, Snapshot) and table.links is None:
        table.links = link_msys_parents(table, ps_text()) if os.name == "nt" else True
    return table


def links_unknown(table):
    """True unless the table's `ps -W` view is known parsed: a table carrying no link state, or one whose read
    failed, cannot rule out a missing MSYS edge, so a route whose verdict that edge could change takes its
    refusal. A parsed view with no edge is an answer."""
    return getattr(_linked(table), "links", None) is not True


_starts_after = _win_processes.starts_after


def _windows_chain(table, row):
    """The validated Windows-parent pids above `row`."""
    out, cur = [], row
    while True:
        pid = cur.get("ppid")
        parent = table.get(pid) if isinstance(pid, int) else None
        if parent is None or pid == cur.get("pid") or pid in out or _starts_after(parent, cur):
            return out
        out.append(pid)
        cur = parent


def parents(table, row):
    """Pids that are `row`'s parent: the recorded Windows parent, then the MSYS parent `link_msys_parents` recorded,
    each only while it lives and started no later than `row`. Windows reuses pids, so a recorded parent that started
    after its child is a stranger holding the old number, never the parent. A missing start time cannot rule the
    link out. An MSYS parent already on the Windows chain adds no edge. The one reader of the links."""
    _linked(table)
    out = []
    for key in ("ppid", "msys_ppid"):
        pid = row.get(key)
        parent = table.get(pid) if isinstance(pid, int) else None
        if parent is None or pid == row.get("pid") or pid in out or _starts_after(parent, row):
            continue
        if key == "msys_ppid" and pid in _windows_chain(table, row):
            continue
        out.append(pid)
    return out


def children_of(table):
    """{parent pid: [child pids]} over `parents`."""
    out = {}
    for pid, row in table.items():
        for parent in parents(table, row):
            out.setdefault(parent, []).append(pid)
    return out


def _walk_up(table, pid, is_stop=None):
    """The one upward traversal: every pid on any validated parent chain above `pid`, nearest first, each once; a
    pid `is_stop` holds is yielded and not walked past."""
    seen, frontier = {pid}, [pid]
    while frontier:
        nxt = []
        for cur in frontier:
            for parent in parents(table, table.get(cur, {})):
                if parent not in seen:
                    seen.add(parent)
                    yield parent
                    if not (is_stop and is_stop(parent)):
                        nxt.append(parent)
        frontier = nxt


def ancestors(table, pid):
    """Every pid on any chain above `pid`, nearest first: a refusal, protection or tag on any chain counts."""
    return list(_walk_up(table, pid))


def stops_above(table, pid, is_stop):
    """The first stop on every validated parent chain above `pid`, nearest first; a chain with no stop adds none."""
    memo = {}
    stop = lambda k: memo[k] if k in memo else memo.setdefault(k, bool(is_stop(k)))
    return [k for k in _walk_up(table, pid, stop) if stop(k)]


def host_above(table, pid):
    """[(pid, sessions)] for every live registered pid on any chain above `pid`, nearest first; a row that cannot be
    read gives an empty `sessions`; None when the registry cannot be read."""
    registry = registered_sessions(table)
    if registry is None:
        return None
    return [(at, frozenset(registry[at])) for at in ancestors(table, pid) if at in registry]


def descendants(table, pid, *, children=None):
    """What `pid` dominates: a child joins only when every parent `parents` returns is already inside, so a process
    another chain ties to other work stays out of a stop tree."""
    kids = children_of(table) if children is None else children
    inside, out, frontier = {pid}, [], [pid]
    while frontier:
        for k in kids.get(frontier.pop(), ()):
            if k not in inside and all(p in inside for p in parents(table, table[k])):
                inside.add(k)
                out.append(k)
                frontier.append(k)
    return sorted(out)


def _reach(table, pid):
    """Every pid reachable downward from `pid` on any parent edge: what a never-kill member's spare covers."""
    kids, out, frontier = children_of(table), set(), [pid]
    while frontier:
        for k in kids.get(frontier.pop(), ()):
            if k not in out and k != pid:
                out.add(k)
                frontier.append(k)
    return out


# ----------------------------------------------------------------- the three gates
def _node_host(row):
    """True for the node-launched host row (`NODE_HOST_SCRIPT`)."""
    if (row.get("name") or "").lower() not in NODE_IMAGES:
        return False
    args = [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', row.get("cmd") or "")[1:]]
    return next((bool(NODE_HOST_SCRIPT.search(a)) for a in args if not a.startswith("-")), False)


def _claude_process(row):
    """A Claude Code binary or the node-launched host row: the processes `host_kind` can name."""
    return (row.get("name") or "").lower() in CLAUDE_IMAGES or _node_host(row)


def host_kind(table, pid):
    """`host`, `seat` or None. A pid with a live registry row, a claude image or the node-launched host row is a
    SEAT only when its own environment carries SIDECAR_SEAT_LAUNCH_ID (every harness launcher sets it on its seat,
    and `end-seat` reads the same fact), and a HOST otherwise: an unreadable environment included, since an
    identity that cannot be read is never a target. The registry row's `kind` and `entrypoint` decide nothing."""
    row = table.get(pid)
    if row is None or not (pid in (registered_sessions(table) or {}) or _claude_process(row)):
        return None
    return "seat" if _env_value(launch_block(pid), SEAT_ENV) else "host"


def _host_reason(table, pid):
    """The refusal text of a `host`: the fact that made it one, the seat fact it lacks, the stop route."""
    row, sessions = table[pid], (registered_sessions(table) or {}).get(pid)
    made = ("its registry row names session %s" % sorted(sessions)[0][:8] if sessions else
            "it is a %s image" % row.get("name") if (row.get("name") or "").lower() in CLAUDE_IMAGES else
            "its script argument is the node-launched host row")
    lacks = ("its environment carries no SIDECAR_SEAT_LAUNCH_ID, which every harness seat has" if launch_block(pid)
             else "its environment cannot be read, so it cannot be shown to be a seat")
    return ("a Claude Code session HOST (%s; %s); only the owner's word stops it, through `HARNESS_ALLOW_KILL=%d`"
            % (made, lacks, pid))


def never_reason(row, table):
    """Why `row` is never a target, else None: a session host (`host_kind`), an MCP/LSP server, a transport
    proxy, a codex.exe run by ChatGPT.exe. A harness seat (`host_kind` seat) is the thing the reaper stops.

    A codex.exe is protected by its parent, which only the process table shows.
    """
    if host_kind(table, row["pid"]) == "host":
        return _host_reason(table, row["pid"])
    image = (row.get("name") or "").lower()
    if mcp_interpreter(image):
        args = [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', (row.get("cmd") or "").lower())[1:]]
        if any(signature.search(arg) for signature in NEVER_SIGNATURES for arg in args):
            return "shared INFRA (an MCP/LSP server other sessions use)"
    if PROXY_IMAGE.match(row.get("name") or "") and not launch_of(row.get("pid")):
        return "a transport PROXY other sessions may route through (no SIDECAR_LAUNCH_ID)"
    if (row.get("name") or "").lower() == "codex.exe" and any(
            (table[p].get("name") or "").lower() == "chatgpt.exe" for p in parents(table, row)):
        return "a codex.exe run by ChatGPT.exe"
    return None


def _resolve(path):
    """The path as this process can open it: MSYS `/c/...` to `C:/...`, and repo-relative to REPO.

    A dispatch passes `-R .claude/scratch/...`, which is relative to the repo, not to reap's cwd.
    """
    path = native_path(path)
    return path if os.path.isabs(path) else str(REPO / path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def ps_text():
    """`ps -W` output, read once per invocation; None when unreadable."""
    if _RUN is not None and "ps" in _RUN:
        return _RUN["ps"]
    try:
        r = subprocess.run([_msys.tool("ps"), "-W"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        text = r.stdout if r.returncode == 0 else None
    except Exception:
        text = None
    if _RUN is not None:
        _RUN["ps"] = text
    return text


def link_msys_parents(table, text):
    """Add `msys_ppid` (a Windows pid) to each MSYS process whose MSYS parent is not its Windows parent.

    An MSYS exec replaces the Windows process, so a `bash -c` wrapper's child names a Windows parent
    that is gone; only `ps -W` keeps the real link. Without it `descendants` misses the child and a
    reaped wrapper leaves its work running. Returns whether the view parsed: an unreadable view is no answer.
    """
    lines = [ln.split() for ln in (text or "").splitlines() if ln.strip()]
    if not lines or not {"PID", "PPID", "WINPID"} <= set(lines[0]):
        return False
    pc, ppc, wc = (lines[0].index(k) for k in ("PID", "PPID", "WINPID"))
    rows = [f for f in lines[1:] if len(f) > max(pc, ppc, wc) and f[pc].isdigit() and f[ppc].isdigit() and f[wc].isdigit()]
    win = {int(f[pc]): int(f[wc]) for f in rows}
    for f in rows:
        child, parent = int(f[wc]), win.get(int(f[ppc]))
        if child in table and parent in table and parent != child and table[child].get("ppid") != parent:
            table[child]["msys_ppid"] = parent
    return True


def msys_pid_for_winpid(winpid):
    """The MSYS pid for a Windows pid, from `ps -W`; None when it is not an MSYS process.

    `/proc` on Git Bash is MSYS's own filesystem and is keyed by MSYS pid, while the CIM process
    table is keyed by Windows pid, so the environ read below needs this translation.
    """
    text = ps_text()
    if not text:
        return None
    lines = [ln.split() for ln in text.splitlines() if ln.strip()]
    if not lines or "WINPID" not in lines[0]:
        return None
    col = lines[0].index("WINPID")
    for f in lines[1:]:
        if len(f) > col and f[col].isdigit() and int(f[col]) == winpid and f[0].isdigit():
            return int(f[0])
    return None


def git_bash():
    """Git Bash for an MSYS pid's environ read, or None: `_msys.bash()`, never WSL's (its /proc cannot see MSYS
    pids) and never a bare name (no absolute path means no Git Bash to read with)."""
    found = _msys.bash()
    return found if found and os.path.isabs(found) else None


def native_environ(pid):
    """A native Windows process's environment block (NUL-separated, UTF-8), read from its PEB; b'' when
    unreadable. MSYS `/proc` holds only MSYS processes, so without this a native orphan (Godot, python,
    dotnet) whose launcher died has no ownership proof at all."""
    if os.name != "nt":
        try:
            with open("/proc/%d/environ" % pid, "rb") as fh:
                return fh.read()
        except OSError:
            return b""
    if ctypes is None or ctypes.sizeof(ctypes.c_void_p) != 8:
        return b""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.ReadProcessMemory.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    ntdll.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p,
                                                ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong))

    class _BasicInfo(ctypes.Structure):
        _fields_ = [("ExitStatus", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
                    ("AffinityMask", ctypes.c_void_p), ("BasePriority", ctypes.c_void_p),
                    ("UniqueProcessId", ctypes.c_void_p), ("InheritedFrom", ctypes.c_void_p)]

    handle = k32.OpenProcess(0x0400 | 0x0010, False, pid)  # QUERY_INFORMATION | VM_READ
    if not handle:
        return b""

    def read(addr, size):
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        if not addr or not k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)):
            return b""
        return buf.raw[:got.value]

    try:
        info = _BasicInfo()
        if ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info), None) != 0:
            return b""
        peb = read(info.PebBaseAddress, 0x28)
        params = read(int.from_bytes(peb[0x20:0x28], "little"), 0x3F8) if len(peb) == 0x28 else b""
        if len(params) < 0x3F8:
            return b""
        size = min(int.from_bytes(params[0x3F0:0x3F8], "little"), 1 << 20)
        block = read(int.from_bytes(params[0x80:0x88], "little"), size)
        return block.decode("utf-16-le", "replace").encode("utf-8")
    finally:
        k32.CloseHandle(handle)


def process_exited(pid, start):
    """True when Windows pid `pid` no longer runs the process the table read, started at `start`
    ('yyyy-MM-dd HH:mm:ss', local): it has exited, or the pid now belongs to a newer process. False when
    it still runs, or when the OS cannot say (access denied), so an unreadable process is never presumed dead."""
    if os.name != "nt" or ctypes is None:
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER: no process has this pid
    try:
        code = wintypes.DWORD()
        if k32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
            return True
        created, _exit, _kernel, _user = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in (created, _exit, _kernel, _user))):
            return False
        epoch = ((created.dwHighDateTime << 32) | created.dwLowDateTime) / 1e7 - 11644473600
        try:
            listed = time.mktime(time.strptime(start or "", "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            return False
        return abs(epoch - listed) > 2
    finally:
        k32.CloseHandle(handle)


def msys_environ(pid):
    """The MSYS `/proc` environment block of Windows pid `pid`, or b'' when it is not an MSYS process or
    the read fails. Windows Python cannot see `/proc`; `ps -W` lists native processes too, but `/proc`
    holds a block only for MSYS ones."""
    if _RUN is not None and pid in _RUN.setdefault("msys", {}):
        return _RUN["msys"][pid]
    block = _msys_environ_read(pid)
    if _RUN is not None:
        _RUN["msys"][pid] = block
    return block


def _msys_environ_read(pid):
    msys = msys_pid_for_winpid(pid)
    shell = git_bash() if msys is not None else None
    if not shell:
        return b""
    try:
        # `cat`, not `tr '\\0' '\\n'`: the quotes and backslashes do not survive CreateProcess's
        # re-quoting (the shell receives them mangled and the read fails empty). NULs pass through
        # a binary pipe unharmed, and the caller only does a substring search.
        r = subprocess.run([shell, "-c", "/usr/bin/cat /proc/%d/environ" % msys], capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
    except Exception:
        return b""
    return r.stdout if r.returncode == 0 else b""


def environ_of(pid):
    """The target's environment block, or b''. The MSYS block first, kept only when it carries the
    `CLAUDE_CODE_SESSION_ID` key; otherwise the process's own PEB."""
    block = msys_environ(pid)
    if SID_ENV.split(b"=")[0] in block:
        return block
    return native_environ(pid)


def _environ(pid):
    """environ_of, read once per pid per invocation."""
    if _RUN is None:
        return environ_of(pid)
    if pid not in _RUN["env"]:
        _RUN["env"][pid] = environ_of(pid)
    return _RUN["env"][pid]


def launch_environ(pid):
    """The block a launch id is read from: the process's PEB. SIDECAR_LAUNCH_ID is inherited at spawn, so
    the PEB holds it for an MSYS process a native one spawned, and the census reads every process, where
    environ_of's per-process bash spawn is too slow for a whole-table read. An MSYS process another MSYS
    process exec'd (a launcher's snapshot re-exec) has a bare PEB; `_ids_block` reads its MSYS block."""
    return native_environ(pid)


def launch_block(pid):
    """launch_environ, read once per pid per invocation."""
    if not isinstance(pid, int):
        return b""
    if _RUN is None:
        return launch_environ(pid)
    if pid not in _RUN["launch"]:
        _RUN["launch"][pid] = launch_environ(pid)
    return _RUN["launch"][pid]


def launch_of(pid):
    """The SIDECAR_LAUNCH_ID in the process's own environment, or None."""
    return _env_value(launch_block(pid), LAUNCH_ENV)


def is_launcher(row):
    """A bash running a `*_sidecar.sh` launcher, or a snapshot copy or fork of one."""
    return (row.get("name") or "").lower().startswith("bash") and bool(LAUNCHER_SCRIPT.search(row.get("cmd") or ""))


def launchers_of(table, launch, pid):
    """Live launchers of `launch` outside `pid`'s own subtree (module docstring, `launchers`)."""
    below = set(descendants(table, pid)) | {pid}
    above = set(ancestors(table, pid))
    out = []
    for k in sorted(table):
        if k in below or not is_launcher(table[k]):
            continue
        block = launch_block(k)
        if k in above or (_env_value(block, LAUNCH_ENV) == launch and _env_value(block, SEAT_ENV) != launch):
            out.append(k)
    return out


def session_registry_dirs():
    return [folder for login in _logins.login_dirs() if (folder := Path(login) / "sessions").is_dir()]


class _Registry(dict):
    """{live pid: {sessionId, ...}} beside `blind`, the pids whose row exists but cannot be read. A pid may sit in
    both: another login's readable row keeps its known names, and the unreadable one keeps its other sessions
    unknown (VD18)."""

    def __init__(self):
        super().__init__()
        self.blind = set()


def registered_sessions(table):
    """{live pid: {sessionId, ...}} from every login's session registry, read once per invocation; None when the
    registry cannot be read (a malformed model registry, its error text kept as `registry_error`), which is unknown,
    never an empty answer. A row that exists but cannot be read (unparseable, not a regular file, not an object)
    names its pid by its file name `<pid>.json`: a live pid's unreadable row registers it, its sessions unknown, so
    it is a host whose work no session can be proven dead beside (plan VD18) and a readable row for the same pid in
    another login keeps the names it gives. A row whose pid is not in the table is absent."""
    if _RUN is not None and "registry" in _RUN:
        return _RUN["registry"]
    out = _Registry()
    try:
        folders = session_registry_dirs()
    except _logins.LoginSourceError as exc:
        if _RUN is not None:
            _RUN["registry"], _RUN["registry_error"] = None, str(exc)
        return None
    for folder in folders:
        for path in Path(folder).glob("*.json"):
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = None
            if not isinstance(data, dict):
                if path.stem.isdigit() and int(path.stem) in table:
                    out.blind.add(int(path.stem))
                    out.setdefault(int(path.stem), set())
                continue
            pid, session = data.get("pid"), data.get("sessionId")
            if isinstance(pid, int) and pid in table and isinstance(session, str):
                out.setdefault(pid, set()).add(session)
    if _RUN is not None:
        _RUN["registry"] = out
    return out


def session_live(table, session, exclude=frozenset()):
    """The verdict of `session_host`: True, False or None."""
    return session_host(table, session, exclude)[0]


def session_host(table, session, exclude=frozenset()):
    """Return (True, pid) when a live process's registry row names `session`.

    Outside `exclude`, a Claude process with unresolved child evidence from a child that still runs returns (None, pid):
    a child that has exited carries nothing, so its unreadable block is no evidence about the session.
    An unreadable table or registry returns (None, None); otherwise return (False, None).
    A dependent's session tag never proves liveness."""
    if not table:
        return None, None  # an unreadable table proves nothing about any session
    cache = _RUN.setdefault("live", {}) if _RUN is not None else {}
    key = (session, exclude)
    if key in cache:
        return cache[key]
    registry = registered_sessions(table)
    if registry is None:
        return None, None
    served = next((pid for pid, names in registry.items() if session in names), None)
    # `blind` is the reader's own state: a live pid whose row exists but cannot be read keeps every session it does
    # not name unknown (VD18).
    blind = next((pid for pid in registry.blind if pid not in exclude), None)
    verdict, decider = (True, served) if served is not None else (None, blind) if blind else (False, None)
    if verdict is False:
        children = children_of(table)
        for pid, kids in children.items():
            if pid in exclude or not _claude_process(table[pid]):
                continue
            names = registry.get(pid)
            for child in kids:
                block = launch_block(child)
                tagged = _env_value(block, SID_ENV)
                if not block:
                    # The snapshot's row can outlive its process: a child that exited before its PEB was read
                    # cannot be running the session's work now, so it leaves liveness with no evidence either way.
                    if process_exited(child, table[child].get("start")):
                        continue
                    verdict, decider = None, pid
                    break
                if tagged and (not names or tagged == session):
                    verdict, decider = None, pid
                    break
            if verdict is None:
                break
    cache[key] = (verdict, decider)
    return verdict, decider


def host_gone(sid):
    """True only when a readable process table proves no live host serves `sid`; an unreadable table, an
    unknown host, an unreadable `ps -W` view or a failed lookup is no proof. The one test the adoption and the
    overnight marker share."""
    try:
        with invocation():
            table = snapshot()
            return session_live(table, sid) is False and not links_unknown(table)
    except Exception:
        return False


# What withheld a leftover proof, as data: a caller maps the code to its own label and never reads the text.
CENSUS_LABEL = {"own": "own", "live": "other", "other-project": "other"}  # every other code: unknown (silent)


def leftover_check(table, pid, sid, exclude=frozenset()):
    """Return (proof, None) or (None, (code, reason)) for the explicit, stray and census routes.

    A known foreign project refuses; a missing transcript does not. A live parent alone does not block proof:
    the pane wrapper can outlive its owner."""
    owner, source = owner_of(table, pid)
    if not owner:
        return None, ("no-owner", "its environment names no owner session")
    if owner == sid:
        return None, ("own", "its owner session %s is this session" % owner[:8])
    protected = never_reason(table[pid], table)
    if not protected:
        protected = next((why for at in ancestors(table, pid) if host_kind(table, at) != "host"
                          if (why := never_reason(table[at], table))), None)
    if protected:
        return None, ("never", protected + "; never a target")
    verdict, host = session_host(table, owner, exclude)
    if verdict is True:
        return None, ("live", "its owner session %s is live: a live session host serves it%s"
                      % (owner[:8], " (pid %s)" % host if host else ""))
    registry = registered_sessions(table)
    at = next((a for a in ancestors(table, pid) if a in registry or host_kind(table, a) == "host"),
              None) if registry is not None else None
    if at is not None:
        who = ("live registered pid %d, which serves session %s" % (at, ", ".join(x[:8] for x in sorted(registry[at])))
               if registry.get(at) else "live pid %d, whose session row cannot be read" % at if at in registry
               else "pid %d, an unregistered Claude host" % at)
        return None, ("host-above", "it runs below %s: that host's work, whatever session its own tags name" % who)
    if verdict is None:
        return None, ("unknown", "its owner session %s cannot be ruled live: %s, so no session is proven dead while "
                                 "it runs" % (owner[:8], "host pid %s runs with a session that cannot be read" % host
                                              if host else "the process table or a host's session cannot be read"))
    mine = (_RUN or {}).get("project_key")
    owner_key = project_key_of_session(owner)
    if owner_key and mine and not same_project(owner_key, mine):
        return None, ("other-project", "its owner session %s belongs to another project (%s)" % (owner[:8], owner_key))
    if is_launcher(table[pid]):
        return None, ("launcher", "the target is a launcher, which is stopped as its own launch's orphan, never "
                                  "as a leftover")
    launch = launch_of(pid)
    alive = launchers_of(table, launch, pid) if launch else None
    if alive:
        return None, ("live-launcher", "launch %s has a live launcher (pid %s)" % (launch, alive[0]))
    return ("leftover of dead session %s (%s): no live session host serves it%s"
            % (owner[:8], source, ", and launch %s has no live launcher" % launch if launch else "")), None


def owner_of(table, pid):
    """(session id, tag source) the session whose process this is, or (None, None).

    SIDECAR_PARENT_SESSION_ID first: it names the session that launched the process, which is the
    question every dead-session path asks (`leftover_check`: the explicit path, the stray path,
    the census), so they all resolve one owner. CLAUDE_CODE_SESSION_ID is the fallback: it names the
    session whose shell or seat the process is.

    A shell another MSYS shell exec'd (a launcher's snapshot re-exec, a proof's subshell) has a bare
    PEB (MSYS keeps the inherited tag in its own block), so when neither tag is in the PEB the first
    tagged ancestor on every chain (`stops_above`) names its session: a launcher's tree belongs to the
    shell that started it. When no single ancestor answers (its parents are gone, or their first tags
    disagree), the process's own MSYS block does, the block `environ_of` reads, so the owner check and the
    ownership check never read two different facts. One PEB read per process, once per invocation; the
    MSYS block, a bash spawn, only in that last case."""
    found = _own_tag(pid)
    if found:
        return found
    stops = stops_above(table, pid, _own_tag)
    if len({_own_tag(k)[0] for k in stops}) == 1:
        value, name = _own_tag(stops[0])
        return value, "an ancestor's " + name
    found = _tag_in(msys_environ(pid))
    return (found[0], "its MSYS block's " + found[1]) if found else (None, None)


def _own_tag(pid):
    """(session, tag name) from the process's own block, SIDECAR_PARENT_SESSION_ID first, else None."""
    return _tag_in(launch_block(pid))


def _tag_in(block):
    """(session, tag name) from `block`, SIDECAR_PARENT_SESSION_ID first, else None."""
    for env_name in (PARENT_ENV, SID_ENV):
        value = _env_value(block, env_name)
        if value:
            return value, env_name.decode().rstrip("=")
    return None


def project_key_of_session(sid):
    """The Claude project folder (`~/.claude/projects/<key>`) holding `sid`'s transcript, or None."""
    if _RUN is not None:
        keys = _RUN.setdefault("project_keys", {})
        if sid in keys:
            return keys[sid]
    transcript = session_transcript(sid)
    key = transcript.parent.name if transcript else None
    if _RUN is not None:
        _RUN["project_keys"][sid] = key
    return key


def same_project(a, b):
    """True when two Claude project keys are the same repository. A checkout and its worktrees share
    the leading key: `<root>--claude-worktrees-<name>` starts with `<root>--`."""
    if not a or not b:
        return False
    return a == b or a.startswith(b + "--") or b.startswith(a + "--")


def is_server_image(row):
    """A claude-code-proxy executable, a text_only_shim.py python process, or the nohup wrapper of either."""
    name, cmd = (row.get("name") or "").lower(), row.get("cmd") or ""
    if PROXY_IMAGE.match(name):
        return True
    if name.startswith("python"):
        return bool(SHIM_SCRIPT.search(cmd))
    if name in ("nohup", "nohup.exe"):
        return bool(SHIM_SCRIPT.search(cmd) or NOHUP_PROXY.search(cmd))
    return False


def server_launch(row):
    """The launch id when the process is a dispatch server, else None."""
    return launch_of(row.get("pid")) if is_server_image(row) else None


def launch_census(table):
    """{launch id: [pids carrying it]} over the whole table, built once per invocation."""
    if _RUN is not None and _RUN.get("census") is not None:
        return _RUN["census"]
    census = {}
    for pid in sorted(table):
        launch = launch_of(pid)
        if launch:
            census.setdefault(launch, []).append(pid)
    if _RUN is not None:
        _RUN["census"] = census
    return census


def ownership(table, pid, session_pid, sid):
    """Return (proof, None), (None, (code, reason)) or (None, None) when no session claims the target.

    Decided by fact kind (plan §5.4). When any parent chain reaches a Claude host, structure decides by pid: own
    only when the first stop on every chain is the caller's own host (`session_pid`, its CLAUDE_PID); a stop with
    a registry row refuses `peer`, an unregistered one `unknown`. A seat is no stop: its launch tags decide. Only a
    detached process is decided by its own tags. A registry row never grants ownership. Codes: `registry`,
    `peer`, `unknown`."""
    registry = registered_sessions(table)
    if registry is None:
        why = (_RUN or {}).get("registry_error")
        return None, ("registry", "the session registry cannot be read%s, so a peer's claim cannot be ruled out"
                      % (" (%s)" % why if why else ""))
    stops = stops_above(table, pid, lambda k: k == session_pid or host_kind(table, k) == "host")
    if stops and all(k == session_pid for k in stops):
        return "descends from this session's host pid %d (its CLAUDE_PID)" % session_pid, None
    peer = next((k for k in stops if k != session_pid and registry.get(k)), None)
    if peer is not None:
        return None, ("peer", "NOT OWNED: it runs inside a DIFFERENT session's tree (host pid %d, session %s)"
                      % (peer, ", ".join(s[:8] for s in sorted(registry[peer]))))
    if stops:
        other = next(k for k in stops if k != session_pid)
        return None, ("unknown", "it runs below pid %d, a Claude host that is not this session's and names no "
                                 "session, so its owner cannot be shown" % other)
    # The target's OWN environment is the decisive evidence: a process launched from this session
    # inherits CLAUDE_CODE_SESSION_ID, and nothing else can put it there. It is also the only proof
    # that survives the launcher wrapper being killed -- 2026-09-18, two hung sidecars were
    # unreapable because their ancestor was gone and the -R record is written only when a run ENDS.
    env = _environ(pid)
    mine = (SID_ENV + sid.encode()) if sid else None
    if env and mine and mine in env:
        return "its own environment names session %s (launched from this session)" % sid[:8], None
    parent = _env_value(env, PARENT_ENV)
    if parent:
        if sid and parent == sid:
            return "its sidecar tag names parent session %s (a sidecar this session launched)" % sid[:8], None
        return None, ("peer", "its sidecar tag names a DIFFERENT parent session -- a peer's dispatch")
    if env and SID_ENV in env:
        return None, ("peer", "its own environment names a DIFFERENT session -- a peer's process")
    prompt = _env_value(env, PROMPT_ENV)
    if prompt and sid and launched_prompt(sid, prompt):
        return "its sidecar prompt file %s was launched by this session's transcript" % os.path.basename(prompt), None
    if prompt:
        return None, ("peer", "its sidecar prompt file %s was not launched by this session: a sidecar belongs to the "
                              "session that launched it, a DIFFERENT one" % os.path.basename(prompt))
    # A record on disk is second-hand (a stale -R path can name us while the process is a peer's),
    # so it is consulted only when the environment was unreadable.
    cmd = table[pid].get("cmd") or ""
    m = RECORD_RE.search(cmd)
    if m and sid:
        path = m.group(1)
        named = _read_json(_resolve(path)).get("parentSessionId")
        if named == sid:
            return "its dispatch record %s names parentSessionId %s (this session)" % (os.path.basename(path), sid[:8]), None
        if named:
            return None, ("peer", "its dispatch record %s names a DIFFERENT parent session (%s)"
                          % (os.path.basename(path), str(named)[:8]))
    return None, None


def _env_value(env, key):
    """The value of `key` (bytes, ending in `=`) in a NUL-separated environment block, or None."""
    for item in (env or b"").split(b"\0"):
        if item.startswith(key):
            return item[len(key):].decode("utf-8", "replace")
    return None


def _same_path(a, b):
    fix = lambda p: os.path.normcase(os.path.abspath(drive_path(p.replace("\\", "/"))))
    return fix(a) == fix(b)


def launched_prompt(sid, prompt):
    """True when this session's transcript holds a sidecar launch whose -f resolves to `prompt`."""
    transcript = session_transcript(sid)
    if not transcript:
        return False
    sys.path.insert(0, str(REPO / ".claude" / "tools"))
    import orchestration_metrics as om
    import sidecar_argv
    name = os.path.basename(prompt)
    with open(transcript, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if name not in line or "_sidecar.sh" not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if entry.get("type") == "assistant" else None
            for item in (message or {}).get("content") or []:
                command = (item.get("input") or {}).get("command") if isinstance(item, dict) else None
                if item.get("type") != "tool_use" or not isinstance(command, str):
                    continue
                run_cwd, calls = om._resolved_launcher_calls(command, entry.get("cwd") or str(REPO))
                for kind, _script, args in calls:
                    value = sidecar_argv.sidecar_flags(args).get("f") if kind == "sidecar" else None
                    if isinstance(value, str) and _same_path(os.path.join(run_cwd, value), prompt):
                        return True
    return False


def session_transcript(sid):
    """This session's main transcript: the single `<projects>/<key>/<sid>.jsonl`, else None: the current
    login's own stores first, then the other logins (`find_session_transcript`)."""
    if not sid or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
        return None
    return _logins.find_session_transcript(sid, _logins.session_project_roots(PROJECTS_ROOT))


def orphan_evidence(table, pid):
    """(ok, evidence) for `--reason orphan`."""
    row = table[pid]
    launch = server_launch(row)
    if launch:
        live = [k for k in launch_census(table).get(launch, []) if k in table and not is_server_image(table[k])]
        if live:
            k = live[0]
            return False, "launch %s is still live: pid %d (%s)" % (launch, k, (table[k].get("cmd") or "")[:60])
        return True, "no launcher or seat child of launch %s is alive" % launch
    launch = launch_of(pid)
    if launch and not is_launcher(row):
        live = launchers_of(table, launch, pid)
        if live:
            k = live[0]
            return False, "launcher %d of launch %s is alive (%s)" % (k, launch, (table[k].get("cmd") or "")[:60])
        return True, "no launcher of launch %s is alive" % launch
    # A dead session's leftover: no live host serves its owner, so nothing can consume its result.
    # This reaches the pane watcher whose bash wrapper is still alive, which the parent test below
    # refused (2026-11-10: five such watchers sat for days while every prompt named them).
    dead, _blocker = leftover_check(table, pid, (_RUN or {}).get("sid"))
    if dead:
        return True, dead
    # Both parents decide: an MSYS exec leaves the Windows parent gone while `ps -W` still names the live shell
    # that started it, and `parents` is the one reader that validates each by start time.
    live = parents(table, row)
    if live:
        return False, "parent %d is alive (%s)" % (live[0], (table[live[0]].get("cmd") or "")[:60])
    return True, "parent %s is gone" % row.get("ppid")


# ----------------------------------------------------------------- act + record
def taskkill(pid):
    """Kill the one process `pid`. Never `/T`: it walks the OS parent pids, which Windows reuses, so it can stop a
    stranger; a tree goes member by member through `kill_subtree_sparing_infra`. Success is the target gone."""
    try:
        r = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        if r.returncode == 0:
            return True
        return all(listed != int(pid) for listed, _ppid, _name in _win_processes.listing())
    except Exception:
        return False


def kill_subtree_sparing_infra(table, root, never_pids):
    """Kill root and its descendants EXCEPT the never-kill members and their own subtrees.

    A tree-kill is refused outright when any member is shared INFRA, which is right -- but it also
    means a sidecar whose tree merely CONTAINS an MCP server could never be stopped. Enumerating
    the tree lets both hold: the spared set is every INFRA member plus everything below it, and the
    rest dies deepest-first so no target is orphaned mid-kill. The tree is the verified one (`descendants`: a child
    belongs to a parent only if the parent started no later), so a stop of a tree with no never-kill member is this
    call with none. Returns (killed, failed, spared)."""
    doomed, spared = stop_set(table, root, never_pids)
    depth = {p: len(ancestors(table, p)) for p in doomed}
    killed, failed = [], []
    for pid in sorted(doomed, key=lambda p: -depth.get(p, 0)):
        (killed if taskkill(pid) else failed).append(pid)
    return killed, failed, spared


def stop_set(table, root, never=()):
    """(doomed, spared) for a stop of `root`: what it dominates (`[root] + descendants`), minus every never-kill
    member and everything reachable from one on any chain. The kill executes exactly `doomed`, and the liveness
    exclusion reads the same set, so a stop excludes only what it kills."""
    spared = set()
    for pid in never:
        spared.add(pid)
        spared.update(_reach(table, pid))
    return [p for p in [root] + descendants(table, root) if p not in spared], sorted(spared)


def kill_tree(table, pid):
    """Stop `pid` and its verified tree, deepest first: True when every member is gone."""
    killed, failed, _spared = kill_subtree_sparing_infra(table, pid, [])
    return pid in killed and not failed


def record(entry):
    """Append one ledger row; False when it cannot be written. The kill path refuses on False."""
    return _hook_state.append_jsonl_rotating(str(LEDGER), [entry], max_bytes=None)


def remember_stop(sid, launch):
    """Add `launch` to this session's `sidecar_stopped_launches`, so the session watcher reads the end of that
    job as the session's own stop. Called only after a kill landed; a failed write warns and keeps the kill."""
    if not sid or launch == "unknown":
        return

    def add(state):
        launches = state.get(STOPPED_LAUNCHES_KEY) or []
        if launch not in launches:
            state[STOPPED_LAUNCHES_KEY] = (launches + [launch])[-50:]  # the sidecar_watchers cap
    written, _ = _hook_state.update_json_locked(_hook_state.state_path(sid), add)
    if not written:
        print("WARN: could not record launch %s as stopped by this session; its end will wake the session" % launch)


def _owned_proof(table, k, session_pid, sid, reason):
    """`k`'s ownership proof; under `--reason orphan`, else its dead-session leftover proof; else None."""
    proof, _foreign = ownership(table, k, session_pid, sid)
    if not proof and reason == "orphan":
        proof = leftover_check(table, k, sid)[0]
    return proof


def dispatch_servers_of(table, pid, session_pid, sid, tree, reason=None):
    """(launch, [(server pid, proof)]): the owned dispatch servers of the launch `pid` carries, when `pid`
    is not itself one. Servers already inside the target's tree die with it and are not listed."""
    launch = launch_of(pid)
    if not launch or is_server_image(table[pid]):
        return launch, []
    out = []
    for k in launch_census(table).get(launch, []):
        if k in tree or k not in table or not is_server_image(table[k]):
            continue
        proof = _owned_proof(table, k, session_pid, sid, reason)
        if proof:
            out.append((k, proof))
    return launch, out


def seats_of(table, session_pid, sid, tree, reason=None):
    """[(seat pid, launch, proof)]: the owned detached seats of every launch the target's tree carries. A
    launcher detaches its seat, so the seat sits outside the launcher's tree and the tree stop never reaches
    it. A seat carries SIDECAR_SEAT_LAUNCH_ID=X; only the topmost carrier of each seat is listed."""
    launches = set()
    for k in tree:
        if k in table and not is_server_image(table[k]):
            block = launch_block(k)
            x = _env_value(_ids_block(k, block) if is_launcher(table[k]) else block, LAUNCH_ENV)
            if x and _env_value(launch_block(k), SEAT_ENV) != x:
                launches.add(x)
    census = launch_census(table)
    found = {k: x for x in launches for k in census.get(x, [])
             if k in table and k not in tree and not is_launcher(table[k]) and not is_server_image(table[k])
             and _env_value(launch_block(k), SEAT_ENV) == x}
    out = []
    for k in sorted(found):
        if set(ancestors(table, k)) & set(found):
            continue
        proof = _owned_proof(table, k, session_pid, sid, reason)
        if proof:
            out.append((k, found[k], proof))
    return out


def _reap_stray(table, k, pid, label, proof, kill, base, args, **fields):
    """Kill (or dry-run) one stray of the launch `pid` carries, on the record; returns 1 on failure, else 0.
    The 'killing' row is written before `kill()` runs, and an unwritable ledger refuses the kill."""
    head = "%d %s :: %s" % (k, table[k].get("name"), (table[k].get("cmd") or "")[:110])
    entry = dict(base, pid=k, name=table[k].get("name"), cmd=(table[k].get("cmd") or "")[:400], proof=proof,
                 evidence="%s, whose process %d is being reaped" % (label, pid), **fields)
    if args.dry_run:
        print("DRY %s (%s)" % (head, label))
        entry["result"] = "dry-run"; record(entry)
        return 0
    entry["result"] = "killing"
    if not record(entry):
        print("REFUSED %s (%s)\n   LEDGER unwritable: %s" % (head, label, LEDGER))
        return 1
    done = kill()
    print("%s %s (%s)" % ("KILLED" if done else "FAILED", head, label))
    entry["result"] = "killed" if done else "kill-failed"; record(entry)
    return 0 if done else 1


def launch_strays(table, pid, session_pid, sid, tree, reason):
    """[(stray pid, label, proof, kill, ledger fields)]: the detached seats and dispatch servers of the launch
    `pid`'s tree carries. Found BEFORE the target dies: a dead launcher's environment names no launch.
    A seat's never-kill members (its MCP servers) are spared, as inside a target's own tree, and a never-kill
    topmost carrier (an MCP server that outlived its seat) is no seat at all."""
    strays = []
    for k, launch, proof in seats_of(table, session_pid, sid, tree, reason):
        if never_reason(table[k], table):
            continue
        sub = [k] + descendants(table, k)
        never = [m for m in sub if m != k and never_reason(table[m], table)]

        def kill(k=k, never=never):
            if not never:
                return kill_tree(table, k)
            killed, bad, _spared = kill_subtree_sparing_infra(table, k, never)
            return k in killed and not bad
        strays.append((k, "seat of launch %s" % launch, proof, kill, {"tree": sub, "spared_never": never}))
    launch, servers = dispatch_servers_of(table, pid, session_pid, sid, tree, reason)
    for k, proof in servers:
        strays.append((k, "dispatch server of launch %s" % launch, proof,
                       lambda k=k: taskkill(k), {"tree": [k]}))
    return strays


def reap_strays(table, pid, strays, args, base):
    """Kill (or dry-run) each of `launch_strays`'s strays; returns the failure count."""
    return sum(_reap_stray(table, k, pid, label, proof, kill, base, args, **fields)
               for k, label, proof, kill, fields in strays)


@contextlib.contextmanager
def invocation(sid=None, project_key=None):
    """The per-invocation caches (`launch_block`, `environ_of`, the transcript and registry scans),
    set up for a read-only caller outside `main()`. A nested use reuses the outer cache."""
    global _RUN
    if _RUN is not None:
        yield _RUN
        return
    _RUN = {"env": {}, "launch": {}, "census": None, "sid": sid, "project_key": project_key}
    try:
        yield _RUN
    finally:
        _RUN = None


def main(argv=None, env=None):
    env = os.environ if env is None else env
    sid = env.get("CLAUDE_CODE_SESSION_ID") or None
    with invocation(sid) as run:
        run["project_key"] = project_key_of_session(sid) if sid else None
        return _main(argv, env)


def live_launches(table, prompt=None, resume=None, self_pid=None, launch=None, fanout=None, label=None, record=None):
    """[(pid, what)] for each live launcher or seat child already running `prompt` as this job (`label` or
    `record`; neither means the prompt alone) or resuming `resume` (module docstring, `live-launch`)."""
    record = _resolve(record) if record else None
    mine = {os.getpid()} | set(ancestors(table, os.getpid()))
    if self_pid in table:
        mine |= {self_pid} | set(ancestors(table, self_pid)) | set(descendants(table, self_pid))
    hits = []
    for pid in sorted(table):
        row = table[pid]
        if pid in mine:
            continue
        cmd = row.get("cmd") or ""
        if is_launcher(row):
            block = launch_block(pid)
            flags = sidecar_argv.sidecar_flags(launcher_args(cmd))
            path, session = flags.get("f"), flags.get("r")
            theirs, their_record = flags.get("l"), flags.get("R")
        elif host_kind(table, pid) == "seat":
            block = launch_block(pid)  # the PEB read only for a candidate, never for every process
            path = _env_value(block, PROMPT_ENV)
            found = SEAT_RESUME.search(cmd)
            session = found.group(1) if found else None
            theirs, their_record = _env_value(block, LABEL_ENV), None
        else:
            continue
        same_job = (not (label or record)
                    or bool(label and theirs == label)
                    or bool(record and their_record and _same_path(_resolve(their_record), record)))
        if prompt and same_job and isinstance(path, str) and _same_path(_resolve(path), prompt):
            what = "runs prompt %s" % path
        elif resume and session == resume:
            what = "resumes session %s" % resume
        else:
            continue
        ids = _ids_block(pid, block)
        if (launch and _env_value(ids, LAUNCH_ENV) == launch) or (fanout and _env_value(ids, FANOUT_ENV) == fanout):
            continue
        # Tool wrappers predate the id export; a reused record must not exempt an actual launcher.
        if (launch and is_launcher(row) and re.match(r'^(?:"[^"]+"|\S+)\s+-c(?:\s|$)', cmd)
                and _launch_label(table, pid) == launch):
            continue
        # The table is a snapshot taken seconds ago: a launcher's command-substitution fork carries the
        # launcher's command line but exits within moments, and an exiting process's environment reads
        # empty, so it would not show it a sibling. A process that has exited is no live launch.
        if process_exited(pid, row.get("start")):
            continue
        hits.append((pid, what))
    return hits


def _ids_block(pid, block):
    """`block` when it carries a launch id, else the process's MSYS block: a snapshot re-exec's PEB is bare
    (launch_environ). Read only for a matching process, so the per-process bash spawn stays rare."""
    if _env_value(block, LAUNCH_ENV) or _env_value(block, FANOUT_ENV):
        return block
    return msys_environ(pid) or block


def launcher_args(cmd):
    """The arguments after the `*_sidecar.sh` token of a launcher's command line."""
    tokens = [tok.strip('"') for tok in re.findall(r'"[^"]*"|\S+', cmd or "")]
    for index, tok in enumerate(tokens):
        if LAUNCHER_SCRIPT.search(tok):
            return tokens[index + 1:]
    return []


def _age(row):
    try:
        started = datetime.datetime.strptime(row.get("start") or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return "?"
    minutes = max(0, int((datetime.datetime.now() - started).total_seconds() // 60))
    return "%dm" % minutes if minutes < 120 else "%dh%02dm" % divmod(minutes, 60)


def _launch_label(table, pid):
    """The process's launch id, else the one its launcher's `-R` record names in `<record>.pid`."""
    launch = launch_of(pid)
    if launch or not is_launcher(table[pid]):
        return launch or "unknown"
    record = sidecar_argv.sidecar_flags(launcher_args(table[pid].get("cmd"))).get("R")
    try:
        with open(_resolve(record) + ".pid", encoding="utf-8", errors="replace") as fh:
            found = re.findall(r"\blaunch=(\S+)", fh.read())
    except (OSError, TypeError):
        found = []
    return found[-1] if found else "unknown"


def describe_launches(table, hits):
    """Each live PID with its launch id and age, then one reap command per process tree root."""
    pids = [pid for pid, _ in hits]
    lines = ["  pid=%d launch=%s age=%s %s (%s) :: %s" % (pid, _launch_label(table, pid), _age(table[pid]),
                                                        table[pid].get("name"), what, (table[pid].get("cmd") or "")[:140])
             for pid, what in hits]
    roots = [pid for pid in pids if not any(a in pids for a in ancestors(table, pid))]
    for pid in roots:
        ok, _evidence = orphan_evidence(table, pid)
        lines.append("  stop: python3 .claude/tools/reap.py %d%s" % (
            pid, ' --reason orphan --why "a relaunch replaces this run"' if ok else ""))
    return "\n".join(lines)


def live_launch_main(argv):
    ap = argparse.ArgumentParser(prog="reap.py live-launch")
    ap.add_argument("--prompt")
    ap.add_argument("--resume")
    ap.add_argument("--self", type=int, dest="self_pid")
    ap.add_argument("--launch")
    ap.add_argument("--fanout")
    ap.add_argument("--label")
    ap.add_argument("--record")
    args = ap.parse_args(argv)
    if not args.prompt and not args.resume:
        print("live-launch needs --prompt or --resume", file=sys.stderr)
        return 2
    table = snapshot()
    if not table:
        print("[sidecar] WARN: process table unreadable; the duplicate-launch check is skipped", file=sys.stderr)
        return 4
    # A tool's `bash -c` wrapper names this launch's command line; only the `ps -W` link shows it is an ancestor.
    if links_unknown(table):
        print("[sidecar] WARN: the ps -W link view is unreadable; the duplicate-launch check is skipped", file=sys.stderr)
        return 4
    hits = live_launches(table, args.prompt, args.resume, args.self_pid, args.launch, args.fanout,
                         args.label, args.record)
    if not hits:
        return 0
    subject = ("prompt %s%s" % (args.prompt, " as job %s" % (args.label or args.record) if args.label or args.record else "")
               if args.prompt else "session %s" % args.resume)
    print("DUPLICATE LAUNCH refused: a live launch already runs %s.\n%s\n"
          "Stop the previous attempt's whole tree (fan-out driver, launchers, seat, servers), confirm none "
          "remain, then relaunch." % (subject, describe_launches(table, hits)))
    return 3


def end_seat_main(argv, env=None):
    """`end-seat <launch>` (module docstring): stop every process carrying SIDECAR_SEAT_LAUNCH_ID=<launch>.
    The launcher runs it, so `env` holds the job id the launcher inherited; a seat member carrying another is a job
    the seat detached on purpose (a bench roster, a nested launch's proxy) and outlives the seat."""
    if len(argv) != 1 or not argv[0]:
        print("usage: reap.py end-seat <launch id>", file=sys.stderr)
        return 2
    launch = argv[0]
    table = snapshot()
    if not table:
        print("end-seat: the process table is unreadable", file=sys.stderr)
        return 1
    if links_unknown(table):
        print("end-seat: the ps -W link view is unreadable, so the seat's tree cannot be bounded; nothing stopped",
              file=sys.stderr)
        return 1
    if registered_sessions(table) is None:
        why = (_RUN or {}).get("registry_error")
        print("end-seat: the session registry is unreadable%s; nothing stopped" % (" (%s)" % why if why else ""),
              file=sys.stderr)
        return 1
    seat = {p for p in table if _env_value(launch_block(p), SEAT_ENV) == launch}
    killed, failed, spared = [], [], []
    inherited = (os.environ if env is None else env).get("REAP_JOB_ID")

    def own_job(pid):
        block = launch_block(pid)
        return (_env_value(block, b"REAP_JOB_ID=") not in (None, inherited)
                or _env_value(block, LAUNCH_ENV) not in (None, launch))

    def kept(row):  # shared infra, a dispatch server, or a nested launch (its own job, ended by its own launcher)
        return bool(never_reason(row, table)) or is_server_image(row) or is_launcher(row)

    roots = [p for p in seat if table[p].get("ppid") not in seat
             or _starts_after(table[table[p]["ppid"]], table[p])]  # a reused number is no parent
    for root in sorted(roots):
        if kept(table[root]) or own_job(root):
            spared.append(root)
            continue
        never = [m for m in descendants(table, root) if kept(table[m])]
        k, f, s = kill_subtree_sparing_infra(table, root, never)
        killed += k
        failed += f
        spared += s
    if seat:
        record({"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "reason": "end-seat",
                "launch": launch, "result": "kill-failed" if failed else "killed",
                "killed": sorted(killed), "spared": sorted(spared)})
    print("end-seat %s: killed %s; failed %s; spared %s" % (launch, sorted(killed), sorted(failed), sorted(spared)))
    return 1 if failed else 0


def _main(argv=None, env=None):
    env = os.environ if env is None else env
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "live-launch":
        return live_launch_main(argv[1:])
    if argv and argv[0] == "end-seat":
        return end_seat_main(argv[1:], env)
    if argv and argv[0] in RETIRED_COMMANDS:
        print("REFUSED: `%s` is retired; %s" % (argv[0], RETIRED_COMMANDS[argv[0]]))
        return 2
    ap = build_parser()
    # A retired class arrives with its old evidence flags (--twin, --log, ...): they must reach the retired message.
    args, extra = ap.parse_known_args(argv)
    if args.reason in RETIRED_REASONS:
        print("REFUSED: --reason %s is retired; %s" % (args.reason, RETIRED_REASON_SAYS))
        return 2
    if extra:
        ap.error("unrecognized arguments: %s" % " ".join(extra))
    if args.reason and args.reason != "orphan":
        print("REFUSED: unknown --reason %r; the one class is orphan, or omit --reason" % args.reason)
        return 2

    def refuse(message):
        print(message)

    session_pid = int(env.get("CLAUDE_PID") or 0) or None
    sid = env.get("CLAUDE_CODE_SESSION_ID") or None
    table = snapshot()
    if not table:
        refuse("REFUSED: process table unreadable — nothing is killed on a guess")
        return 2
    if links_unknown(table):
        refuse("REFUSED: the ps -W link view is unreadable, so a process tied to a target only by an MSYS parent "
               "cannot be ruled in or out — nothing is killed on a guess")
        return 2

    targets = []
    for raw in args.pids:
        pid = resolve_pid(raw, table)
        if pid is None:
            refuse("REFUSED %s: not in the process table — already gone, or a stale number; re-read the list" % raw)
            record({"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "session": sid, "pid": raw,
                    "reason": args.reason, "why": args.why, "result": "refused", "evidence": "not in table"})
            continue
        targets.append(pid)

    refused = len(args.pids) - len(targets)
    # One kill per tree, decided ancestors first: a repeated pid, or a target an earlier ADMITTED stop holds, is
    # covered by that stop. A refused root covers nothing, so its child is decided on its own.
    targets = list(dict.fromkeys(targets))
    depth = {t: len(ancestors(table, t)) for t in targets}
    targets.sort(key=depth.__getitem__)
    admitted = set()
    for pid in targets:
        if pid in admitted:
            print("COVERED %d: inside an earlier target's stop; killed with it" % pid)
            continue
        row = table[pid]
        head = "%d %s :: %s" % (pid, row.get("name"), (row.get("cmd") or "")[:110])
        proof, refusal = ownership(table, pid, session_pid, sid)
        foreign = refusal and refusal[1]
        if args.reason == "orphan":
            ok, evidence = orphan_evidence(table, pid)
        else:
            ok, evidence = True, "no reason named; none is needed for a target that is not another session's"
        tree = [pid] + descendants(table, pid)
        # The NEVER gate is judged on every member, but a member that may never die is SPARED rather
        # than the whole kill being refused: refusing made any sidecar whose tree merely contains an
        # MCP server impossible to stop, which is how two hung codex shells survived a stop order.
        root_never = never_reason(table[pid], table)
        never = [(k, never_reason(table[k], table)) for k in tree if k != pid and never_reason(table[k], table)]
        doomed = frozenset(stop_set(table, pid, [k for k, _ in never])[0])
        entry = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "session": sid, "pid": pid,
                 "name": row.get("name"), "cmd": (row.get("cmd") or "")[:400], "reason": args.reason,
                 "why": args.why, "proof": proof, "evidence": evidence, "tree": tree,
                 "spared_never": [k for k, _ in never]}
        # A never-kill member that is not the ROOT is spared and the rest dies (below). A never-kill
        # ROOT is refused outright: sparing it and killing its children would destroy a server other
        # sessions are using, and reporting that as "FAILED" reads as a broken kill, not a refusal.
        if root_never:
            refuse("REFUSED %s\n   NEVER: %s — not a target, and its own children are not ours to kill" % (head, root_never))
            entry["result"] = "refused-never"; record(entry); refused += 1
            continue
        # A dead session's leftover: no session can consume its result, so any session may stop it.
        leftover_blocker = None
        if args.reason == "orphan" and ok and not proof:
            leftover, blocker = leftover_check(table, pid, sid, exclude=doomed)
            leftover_blocker = blocker and blocker[1]
            if leftover:
                proof, foreign = leftover, None
                entry["proof"] = proof
        elif args.reason == "orphan" and not ok and not proof:
            leftover_blocker = "the orphan check failed: %s" % evidence
        # No session claims it (an app the owner launched): the facts above already cleared it. Whether the
        # owner ordered the stop is the classifier's to judge on the call, not this tool's.
        if not proof and not foreign and not _environ(pid):
            foreign = "its environment is unreadable, so a session's claim on it cannot be ruled out"
        if not proof and not foreign:
            proof = "unclaimed: its environment names no session and no session host sits above it"
            entry["proof"] = proof
        if not proof:
            read = "\n   not a dead session's leftover: %s" % leftover_blocker if leftover_blocker else ""
            refuse("REFUSED %s\n   %s%s\n   Another session's process is stopped only by --reason orphan, on the "
                   "leftover of a dead session; otherwise it is that session's to stop." % (head, foreign, read))
            entry["result"] = "refused-foreign" if foreign else "refused-not-owned"
            record(entry); refused += 1
            continue
        if not ok:
            refuse("REFUSED %s\n   %s: %s" % (head, args.reason.upper(), evidence))
            entry["result"] = "refused-unjustified"; record(entry); refused += 1
            continue
        base = {k: entry[k] for k in ("ts", "session", "reason", "why")}
        # Read before the kill: a dead launcher's environment names no launch.
        stop_launch = _launch_label(table, pid)
        strays = launch_strays(table, pid, session_pid, sid, tree, args.reason)
        if args.dry_run:
            print("DRY %s\n   owned: %s\n   %s: %s\n   tree: %s" % (head, proof, args.reason or "default", evidence, tree))
            entry["result"] = "dry-run"; record(entry)
            admitted |= doomed
            reap_strays(table, pid, strays, args, base)
            continue
        # The row is written BEFORE the kill: no ledger, no kill.
        entry["result"] = "killing"
        if not record(entry):
            refuse("REFUSED %s\n   LEDGER unwritable: %s" % (head, LEDGER))
            refused += 1
            continue
        admitted |= doomed
        if never:
            killed, failed, spared = kill_subtree_sparing_infra(table, pid, [k for k, _ in never])
            print("%s %s\n   owned: %s\n   %s: %s\n   killed: %s\n   spared (never-kill): %s"
                  % ("PARTIAL" if (killed and failed) else "KILLED" if killed else "FAILED",
                     head, proof, args.reason or "default", evidence, sorted(killed), spared))
            entry["result"] = "partial" if (killed and failed) else "killed" if killed else "kill-failed"
            entry["killed"], entry["spared"] = sorted(killed), spared
            record(entry)
            if pid in killed:
                remember_stop(sid, stop_launch)
            if not killed or failed:
                refused += 1
            if pid in killed:
                refused += reap_strays(table, pid, strays, args, base)
            continue
        done = kill_tree(table, pid)
        print("%s %s\n   owned: %s\n   %s: %s\n   tree: %s" % ("KILLED" if done else "FAILED", head, proof, args.reason or "default", evidence, tree))
        entry["result"] = "killed" if done else "kill-failed"; record(entry)
        if not done:
            refused += 1
        else:
            remember_stop(sid, stop_launch)
            refused += reap_strays(table, pid, strays, args, base)
    return 2 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
