"""Machine-wide local work admission; coordinators do not hold capacity.

Usage:
  machine_slots.py run -- COMMAND ...   hold one lane while COMMAND runs
  machine_slots.py run --count N -- COMMAND ...
                                        hold N lanes: one per process COMMAND keeps busy at once
  machine_slots.py run --count every -- COMMAND ...
                                        hold every lane, the reserve included: a planted load that fills every
                                        core, beside which no other timed run may start
  machine_slots.py broker [--holder J]   print a JSON ready line {held, cores}, then hold until stdin closes;
                                        J (a holder note) names the work the broker holds for
  machine_slots.py holders [--json] [--folder D]
                                        print the live lane holders of pool D (default: `slot_dir`)
  machine_slots.py root                 print the common pool path

Waiters take a ticket in queue/ and only the head live one claims lanes: the lowest ticket name,
whole-machine tickets first. A shared ticket's name leads with a key (see `_ticket_name`) that is
first come, first served per caller (the pid in the name) and round-robin across callers: a
caller's n-th queued ticket sorts behind every other caller's first n-1, so a battery's worker
tickets cannot make a lone run wait behind all of them, and a releaser that re-takes at once is
its caller's last ticket, so it cannot starve a waiting proof. A one-lane take also takes a free reserved lane
(`RESERVE`) while it waits, so it never queues behind a wide or `--exclusive` take, neither of which holds one.
An every-lane take (`--count every`) is a whole-machine take that holds the reserve too: while it is next in
line or holds the pool, no one-lane take gets a lane.
`run` charges a pytest command its xdist workers (`pytest_workers`) and passes the proof runner through. WSL uses a
Windows broker: flock and Windows delete-sharing are not one lock protocol.
HARNESS_SLOT_DIR isolates planted pools; HARNESS_MACHINE_ROOT preserves the real
pool across proof HOME/temp changes. HARNESS_SLOT_BUDGET loans one held lane to a
serial child. parallel_budget borrows only free extra lanes, never waits for them.
`run` exports HARNESS_LANE_CORES, the held lanes' share of the machine's cores; `broker` prints that share as `cores`.
Every take leaves its lease in the pool's leases.jsonl, which `lease_log.py` owns and queries.
A dispatched job's bounded take that misses its deadline keeps its place in `places.json` (`PLACE_KEPT_S`), keyed by
the job's label: the retry's ticket is named with the same key, so it sorts ahead of every waiter that came after the
first try. A whole-machine take's place also stands in the queue between those calls, as its ticket did, so no take
behind it starts a run the retry would have to wait out (see `_Place`).
"""
import argparse
from contextlib import contextmanager
import itertools
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid

_CLAUDE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_CLAUDE / 'hooks'))
import _file_lock
from _msys import resolve_argv
from _hook_state import SUBAGENT_CACHE_WARM_SECONDS, read_json_salvage, update_json_locked
import lease_log


class SlotStoreError(OSError):
    """Admission is unavailable; running uncharged would break the machine limit."""


def is_wsl():
    return sys.platform == 'linux' and 'microsoft' in platform.release().lower()


def inherited():
    return os.environ.get('HARNESS_SLOT_BUDGET') == '1'


def _windows_bridge():
    python = os.environ.get('HARNESS_WINDOWS_PYTHON') or shutil.which('python.exe') or shutil.which('python3.exe')
    if not python:
        raise SlotStoreError('WSL admission needs Windows Python interop (HARNESS_WINDOWS_PYTHON)')
    script = os.environ.get('HARNESS_WINDOWS_SLOT_SCRIPT')
    if not script:
        try:
            script = subprocess.check_output(['wslpath', '-w', str(Path(__file__).resolve())], text=True, stdin=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SlotStoreError('WSL cannot locate the Windows slot broker: %s' % exc) from exc
    return [python, script]


def _wsl_path(path, direction):
    try:
        return subprocess.check_output(['wslpath', direction, path], text=True, stdin=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SlotStoreError('WSL cannot map the common slot pool: %s' % exc) from exc


def _windows_folder(folder):
    """The broker's Windows path; a path already Windows-style passes unchanged (wslpath -w mangles it)."""
    return folder if ':' in folder else _wsl_path(folder, '-w')


def slot_dir():
    explicit = os.environ.get('HARNESS_SLOT_DIR') or os.environ.get('HARNESS_MACHINE_ROOT')
    if explicit:
        return explicit
    if os.name == 'nt':
        home = os.environ.get('USERPROFILE')
        if not home:
            raise SlotStoreError('USERPROFILE is missing; refusing a private machine pool')
    elif is_wsl():
        try:
            home = json.loads(subprocess.check_output(_windows_bridge() + ['root'], text=True, stdin=subprocess.DEVNULL))
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise SlotStoreError('Windows machine pool unavailable: %s' % exc) from exc
        return _wsl_path(home, '-u')
    else:
        home = os.path.expanduser('~')
    return os.path.join(home, '.claude', '.harness_slots')


def machine_root():
    return os.environ.get('HARNESS_MACHINE_ROOT') or slot_dir()


def capacity(folder=None):
    try:
        value = int(os.environ.get('HARNESS_MACHINE_SLOTS', ''))
    except ValueError:
        value = -1
    if value >= 0:
        return value
    path = os.path.join(folder or slot_dir(), 'width.json')
    recorded = read_json_salvage(path).get('width') if os.path.exists(path) else None
    return recorded if type(recorded) is int and recorded > 0 else 4


def lane_cores(lanes, width, busy=None):
    """The cores `lanes` held lanes may use: the machine's cores split over the `busy` lanes held at admission
    (the whole `width` when unknown), at least one. `run` exports it as HARNESS_LANE_CORES, so a runner that would
    take every core (a test worker pool, a build's job count) takes its share instead. Splitting over the whole
    width starved a lone suite of idle cores (2 of 24 ran it at half speed); a later arrival gets a smaller share,
    so staggered starts oversubscribe at most the harmonic sum of the width."""
    cores = os.cpu_count() or 1
    if width <= 0:
        return cores
    return max(1, cores * lanes // max(lanes, min(width, busy if busy is not None else width)))


def busy_lanes(folder, width, held):
    """The lanes held now: the caller's `held` plus each other slot whose lock a probe cannot take. A lane held
    through the Windows broker has no slot path, and its own slot probes busy, so it is counted once, with the probes."""
    named = {handle.path for handle in held if hasattr(handle, 'path')}
    unnamed = len(held) - len(named)
    probed_busy = 0
    for index in range(width):
        path = os.path.join(folder, 'slot-%d.lock' % index)
        if path in named:
            continue
        probe = _file_lock.acquire(path, 0)
        if probe:
            _file_lock.release(probe)
        else:
            probed_busy += 1
    return len(named) + max(unnamed, probed_busy)


SATURATED = 0.90      # a CPU share at or above this leaves a proof no room: its timeout is the machine's, not its own
MIN_WINDOW_S = 1.0    # a shorter window reads the counter's granularity, not the load


def process_cpu():
    """{(pid, created): (image, cumulative user + kernel CPU in 100 ns)} for every process this user can open, or
    None where the platform gives no such table (not Windows) or the listing fails. The pair survives pid reuse,
    so two readings join on it."""
    if os.name != 'nt':
        return None
    try:
        import _win_processes as procs
        out = {}
        for pid, _ppid, image in procs.listing():
            handle = procs.open_process(pid)
            if not handle:
                continue
            try:
                read = procs.times(handle)
            finally:
                procs.close(handle)
            if read:
                created, kernel, user = read
                out[(pid, created)] = (image, kernel + user)
        return out
    except OSError:
        return None


RUNNING_COUNT = 4


def running_across(before, after, wall_s):
    """The images whose processes ran from the `before` `process_cpu` reading to the `after` one, by the cores they
    used over `wall_s`: [[image, cores]], heaviest first. A process started after `before` (the work measured, a
    reused pid) never counts, so a crowded run names what crowded it. None when either reading is missing."""
    if before is None or after is None or wall_s <= 0:
        return None
    used = {}
    for key, (image, cpu) in after.items():
        if key in before:
            used[image] = used.get(image, 0.0) + (cpu - before[key][1]) / 1e7 / wall_s
    ranked = sorted(used.items(), key=lambda item: -item[1])[:RUNNING_COUNT]
    return [[image, round(cores, 1)] for image, cores in ranked if round(cores, 1) > 0]


def running_text(rows):
    """`running_across` rows as one line: `bash.exe 9.0, MsMpEng.exe 2.0`."""
    return ", ".join("%s %.1f" % (image, cores) for image, cores in rows)


def cpu_read():
    """The machine's cumulative `(busy, total)` CPU time, or None where the platform exposes no counter. Lane
    admission bounds only lane work; a pytest run, a model server or a peer's build takes cores no lane counts."""
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            ticks = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime  # noqa: E731
            total = ticks(kernel) + ticks(user)  # kernel time includes idle
            return total - ticks(idle), total
        with open('/proc/stat', encoding='ascii') as fh:
            fields = [int(part) for part in fh.readline().split()[1:9]]
        return sum(fields) - fields[3] - fields[4], sum(fields)
    except (OSError, ValueError, IndexError, AttributeError):
        return None


class Room:
    """Whether the machine had room for the work that just ran: its CPU share between `mark()` and `busy(mark)`, and
    what else ran across it, between `watch()` and `running(watch)`. `read`, `clock`, `sleep` and `table` are planted
    by a proof; an unreadable machine answers None, never saturated."""

    def __init__(self, read=None, clock=time.monotonic, sleep=time.sleep, table=None):
        self._read, self._clock, self._sleep, self._table = read or cpu_read, clock, sleep, table or process_cpu

    def mark(self):
        return self._clock(), self._read()

    def watch(self):
        return self._clock(), self._table()

    def running(self, watch):
        """`running_across` from `watch` to now: the processes that ran across the work started after it."""
        began, before = watch
        return running_across(before, self._table(), self._clock() - began)

    def busy(self, mark):
        """The CPU share of the whole machine since `mark`, or None (unreadable, or shorter than MIN_WINDOW_S)."""
        began, before = mark
        now, after = self._clock(), self._read()
        if before is None or after is None or now - began < MIN_WINDOW_S or after[1] <= before[1]:
            return None
        return (after[0] - before[0]) / (after[1] - before[1])

    def wait(self, limit_s, quiet_s=15.0):
        """Block until one `quiet_s` window runs below SATURATED, for at most `limit_s`: `(seconds waited, whether
        room came)`. A machine that cannot be read has room by definition, so a wait never holds on it."""
        if limit_s <= 0:
            return 0.0, False
        began = self._clock()
        while self._clock() - began < limit_s:
            mark = self.mark()
            self._sleep(quiet_s)
            busy = self.busy(mark)
            if busy is None or busy < SATURATED:
                return self._clock() - began, True
        return self._clock() - began, False


# Lanes a wide or `--exclusive` take leaves free: a one-lane take (one proof run) may hold them, so it is never queued
# behind a long hold. A take that wants more than one lane, or borrows an extra, never does; an every-lane take does.
RESERVE = 1
# The `count` that asks for every lane of the pool, the reserve included.
EVERY = 'every'


def reserved(width):
    """The lanes of a `width` pool only a one-lane take may hold: `RESERVE`, always leaving one general lane."""
    return min(RESERVE, width - 1) if width > 1 else 0


def _plan(exclusive, count, width, reserve=True):
    """`(lanes, scan)`: the lanes a take collects and the slot indices `range(scan)` it may draw them from. An
    `EVERY` take collects the whole pool; an exclusive take every general lane; a wide take its count, capped at the
    general lanes; a one-lane take any lane, the reserve included, unless `reserve` is False (a borrowed extra)."""
    if count == EVERY:
        return width, width
    general = width - reserved(width)
    if exclusive:
        return general, general
    if count > 1 or not reserve:
        return max(1, min(count, general)), general
    return 1, width


# A wide take that wants most of the general lanes leaves free, for the one-lane takes already queued behind it, up to a
# quarter of them. Each needs one lane for a short run, while the wide take holds its lanes for a long one (a gate's
# whole run), so the lanes it keeps are worth little to it and the lanes it leaves end many waits. It leaves a lane only
# for a take that is waiting, so an idle pool gives it every lane. The lanes returned are the grant: a take can grant
# fewer than it asked for, and a caller that sizes workers reads `len(held)` (or `_Proxy.lanes` through the broker), never
# its ask.
YIELD_READ_S = 1.0


def yield_cap(general):
    """The most lanes a wide take leaves free for waiting one-lane takes."""
    return general // 4


def yields(wanted, general):
    """Whether a take of `wanted` general lanes leaves lanes for the one-lane takes behind it: it wants more than half."""
    return wanted * 2 > general and yield_cap(general) > 0


def claim_width(folder, count):
    """Called under drain.lock: adopt the held width; change it only with no live lane."""
    path = os.path.join(folder, 'width.json')
    old = read_json_salvage(path).get('width') if os.path.exists(path) else None
    if old == count:
        return count
    if type(old) is int and old > 0:
        for index in range(max(old, count)):
            handle = _file_lock.acquire(os.path.join(folder, 'slot-%d.lock' % index), 0)
            if not handle:
                return old
            _file_lock.release(handle)
    try:
        update_json_locked(path, lambda state: state.update(width=count), raising=True)
    except (OSError, TimeoutError) as exc:
        raise SlotStoreError('machine slot width cannot be recorded in %s (%s)' % (folder, exc)) from exc
    return count


class _Proxy:
    def __init__(self, proc, lanes=1):
        self.proc, self.lanes = proc, lanes


def release(handle):
    if isinstance(handle, _Proxy):
        if not handle.proc.stdin.closed:
            handle.proc.stdin.close()
        handle.proc.wait()
        handle.proc.stdout.close()
    else:
        _file_lock.release(handle)


def release_all(handles):
    for handle in handles or ():
        release(handle)
    if isinstance(handles, _Lease) and handles.row is not None:
        lease_log.append(handles.path, dict(handles.row, event='end', at=lease_log.stamp(), ended='released'))
        handles.row = None
        handles.clear()


class _Lease(list):
    """The lanes one take holds, with its history row: `release_all` writes the matching end row once."""

    def __init__(self, handles, path, row):
        super().__init__(handles)
        self.path, self.row = path, row


def _proxy_take(exclusive, count, folder, width, deadline, notice, holder=None, reserve=True, place=None):
    """The Windows broker's take. `holder` is this side's note: the broker writes it into the lane it holds, so the
    lock names the work the WSL caller runs, not only the broker process."""
    command = _windows_bridge() + ['broker', '--folder', _windows_folder(folder), '--width', str(width), '--count', str(count)]
    if exclusive:
        command.append('--exclusive')
    if not reserve:
        command.append('--no-reserve')
    if notice:
        command.append('--notice')
    if holder:
        command += ['--holder', holder]
    if place:
        command += ['--place', place]
    if deadline is not None:
        command += ['--deadline', str(deadline)]
    env = dict(os.environ)
    env.pop('HARNESS_SLOT_BUDGET', None)
    # Only Windows paths reach the Windows broker. Its own default never depends on WSL HOME.
    env.pop('HARNESS_SLOT_DIR', None)
    env.pop('HARNESS_MACHINE_ROOT', None)
    proc = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        answer = json.loads(proc.stdout.readline())
        if 'error' in answer:
            raise SlotStoreError(answer['error'])
        if answer.get('held') is None:
            proc.stdin.close()
            proc.wait()
            proc.stdout.close()
            return None
        return [_Proxy(proc, int(answer.get('held') or 1))]
    except (OSError, ValueError) as exc:
        proc.stdin.close()
        proc.wait()
        proc.stdout.close()
        raise SlotStoreError('Windows slot broker failed: %s' % exc) from exc


NOTICE_AFTER = 30
# A dispatched job's one bounded call: the wait guard clamps each of its waits to this same prompt-cache bound.
JOB_WAIT_S = SUBAGENT_CACHE_WARM_SECONDS


def job_deadline():
    """The deadline of a take made by a caller that may not start a wide run (a dispatched non-gate sidecar job,
    `_wide_runs.gate_caller`), else None. The job cannot move a full pool, and each wait re-reads its context; its
    dispatcher's watcher wakes it, so the run is the dispatcher's."""
    from _wide_runs import gate_caller
    return None if gate_caller({}, os.environ) else time.time() + JOB_WAIT_S


def job_label():
    """The label of the dispatched job this process runs for, which names its place across retries; None for a
    caller that has none, which then keeps no place."""
    return os.environ.get('CLAUDE_CODE_SIDECAR_LABEL') or os.environ.get('SC_LABEL') or None


def owed_line(command):
    return ('machine slots: the pool stayed full for %ds, so this job did not run: %s\n'
            'Return now and list that run as owed: your dispatcher must run it before it reads your work as done.'
            % (JOB_WAIT_S, ' '.join(command)))


def admit(command):
    """One lane for `command`'s own process, or None once a dispatched job's bounded take has printed the owed line."""
    deadline = job_deadline()
    held = take(notice=True, deadline=deadline, place=job_label() if deadline is not None else None)
    if held is None:
        print(owed_line(command), file=sys.stderr, flush=True)
    return held


def take(exclusive=False, count=1, *, folder=None, width=None, deadline=None, inherit=True, notice=False,
         split=None, holder=None, reserve=True, place=None):
    """`notice` prints a stderr line while queued, so a waiting proof never reads as a hang. `split`, a dict,
    receives the seconds this take spent `behind` an older ticket, `drain` (head, another process holds
    drain.lock) and `collect` (head, holding drain.lock, slots short). `_plan` sizes the take; `reserve=False`
    keeps a one-lane take (a borrowed extra) off the reserved lanes. `place`, a dispatched job's label, keeps the
    job's queue place across its bounded calls (`_Place`). The returned handles are the grant: a wide take may
    return fewer lanes than `count` when one-lane takes wait behind it (`yield_cap`), so a caller that sizes its
    workers reads `len(held)`, never `count`."""
    if inherit and inherited():
        return []
    folder = folder or slot_dir()
    width = capacity(folder) if width is None else width
    if width == 0:
        return []
    # Native /tmp pools are planted fixtures. The WSL default and mounted Windows pools use Windows handles.
    if is_wsl() and (folder.startswith('/mnt/') or ':' in folder):
        return _proxy_take(exclusive, count, folder, width, deadline, notice, holder=holder or _holder_note(),
                           reserve=reserve, place=place)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        raise SlotStoreError('machine slot directory unusable: %s (%s)' % (folder, exc)) from exc
    note = holder or _holder_note()
    split = {} if split is None else split
    began = time.time()
    spot = _Place(folder, place, EVERY if count == EVERY else exclusive) if place else None
    held = _queue_take(exclusive, count, folder, width, deadline, notice, split, note, reserve, spot)
    if spot and held is not None:
        spot.settle(True)
    return _record(folder, note, exclusive, count, width, began, split, held)


def _record(folder, note, exclusive, count, width, began, split, held):
    """The take's history row (`lease_log`): a held take comes back as a `_Lease` whose release writes its end row; a
    missed deadline writes its end row now. A deadline already due on entry still writes one: a broker's deadline can
    pass during its own start-up, after its caller waited."""
    try:
        who = json.loads(note)
    except ValueError:
        who = None
    if not isinstance(who, dict):
        who = {'command': str(note)}
    row = {'v': 1, 'id': uuid.uuid4().hex[:12], 'pool': 'lane', 'kind': 'lane', 'pid': who.get('pid'),
           'caller_pid': who.get('caller_pid'), 'label': who.get('label') or '', 'command': who.get('command') or '',
           'checkout': who.get('checkout') or '', 'start': lease_log.stamp(began),
           'ask': {'lanes': 'all' if exclusive and count != EVERY else count, 'width': width}, 'wait': {'lane': round(time.time() - began, 3)},
           'split': {phase: round(secs, 3) for phase, secs in split.items()}}
    path = os.path.join(folder, 'leases.jsonl')
    if held is None:
        lease_log.append(path, dict(row, event='end', at=lease_log.stamp(), ended='deadline', got={'lanes': []}))
        return None
    lanes = sorted(int(m.group(1)) for m in (re.search(r'slot-(\d+)\.lock$', h.path) for h in held) if m)
    row = dict(row, event='take', at=lease_log.stamp(), got={'lanes': lanes})
    lease_log.append(path, row)
    return _Lease(held, path, row)


def _reserve_lane(folder, width, note):
    """A free reserved lane of the pool's recorded width (`width` when none is recorded), taken without the queue."""
    path = os.path.join(folder, 'width.json')
    recorded = read_json_salvage(path).get('width') if os.path.exists(path) else None
    width = recorded if type(recorded) is int and recorded > 0 else width
    for index in range(width - reserved(width), width):
        handle = _file_lock.acquire(os.path.join(folder, 'slot-%d.lock' % index), 0, note)
        if handle:
            return handle
    return None


def _queue_take(exclusive, count, folder, width, deadline, notice, split, note, reserve=True, spot=None):
    """`take`'s queue: the lanes once this ticket is the live head and collects them, or None at the deadline. A
    one-lane take behind another ticket also takes a free reserved lane: the head ahead of it may be a wide or
    whole-machine take waiting out a long hold, which the reserve exists to step around. Behind an every-lane
    head it takes none: that head is draining the reserve too. `spot` (`_Place`) names the ticket's key when the
    caller kept a place, and learns the key this ticket took; a missed deadline records the place."""
    own = spot.label if spot else job_label()
    whole = EVERY if count == EVERY else exclusive
    one_lane = not whole and count <= 1 and reserve
    held = []
    ticket = drain = None
    try:
        # First come, first served: only the oldest live ticket scans the slots, so a releaser that
        # re-takes at once, or a case pool borrowing extras, never passes a waiting proof.
        queue = os.path.join(folder, 'queue')
        os.makedirs(queue, exist_ok=True)
        with _TICKET_LOCK:
            name = _ticket_name(queue, whole, key=spot.key if spot else None, wide=not whole and count > 1)
            ticket = _file_lock.acquire(os.path.join(queue, name), 0, _ticket_note())
        if spot:
            spot.key = int(name.split('-')[0])
        if ticket is None:
            raise SlotStoreError('machine admission queue unusable: %s' % queue)
        began = time.monotonic()
        next_notice = began + NOTICE_AFTER
        phase, since = 'behind', began
        gives, gives_read = 0, 0.0
        while True:
            now = time.monotonic()
            split[phase] = split.get(phase, 0.0) + now - since
            since = now
            phase = 'behind'
            ahead = _live_ticket_before(queue, name, own)
            if ahead:
                release_all(held)
                held = []
                _file_lock.release(drain)
                drain = None
                open_reserve = one_lane and not ahead.endswith(_EVERY_TICKET + '.lock')
                lane = _reserve_lane(folder, width, note) if open_reserve else None
                if lane:
                    return [lane]
            else:
                phase = 'drain'
                # The head keeps drain.lock and each slot it collects until it holds all it wants, or its deadline
                # passes and `finally` returns them. A harness without the queue (another project's, an old
                # checkout's) claims any free slot while drain.lock is free, so a slot the head let go between
                # scans would go to it, and an exclusive head would wait for as long as that harness runs.
                # A head that an exclusive ticket overtakes returns both above: the new head collects under
                # drain.lock, so one kept here stalls the whole queue while every slot stays free.
                drain = drain or _file_lock.acquire(os.path.join(folder, 'drain.lock'), 0)
                if drain:
                    phase = 'collect'
                    active_width = claim_width(folder, width)
                    wanted, scan = _plan(exclusive, count, active_width, reserve)
                    if not whole and yields(wanted, scan):
                        if time.monotonic() - gives_read >= YIELD_READ_S:
                            gives, gives_read = _one_lane_waiting(queue, name), time.monotonic()
                        wanted -= min(gives, yield_cap(scan))
                    mine = {handle.path for handle in held}
                    for index in range(scan):
                        if len(held) >= wanted:
                            break
                        path = os.path.join(folder, 'slot-%d.lock' % index)
                        handle = None if path in mine else _file_lock.acquire(path, 0, note)
                        if handle:
                            held.append(handle)
                    if len(held) >= wanted:
                        result, extra, held = held[:wanted], held[wanted:], []
                        release_all(extra)
                        return result
            if deadline is not None and time.time() >= deadline:
                if spot:
                    spot.settle(False)  # before `finally` drops the ticket, so no waiter sees neither
                return None
            if notice and time.monotonic() >= next_notice:
                kept = _standing_places(folder, own).get(ahead) if ahead else None
                print('machine slots: queued %ds, phase %s, holding %d slots (%s)%s%s' % (
                    time.monotonic() - began, phase, len(held), folder,
                    '; behind the place %s keeps' % kept if kept else '', _holders(folder, held)), file=sys.stderr, flush=True)
                next_notice += 60
            time.sleep(.05)
    except (OSError, TimeoutError) as exc:
        raise SlotStoreError('machine admission failed: %s' % exc) from exc
    finally:
        release_all(held)
        _file_lock.release(drain)
        _file_lock.release(ticket)


def _holder_note():
    """What this taker can say about itself, written into every lane it takes: its pid, the command it runs, its
    label (a sidecar job's) and its checkout, so a queued notice names the holder and not only a pid."""
    command = ' '.join(sys.argv)
    if len(command) > 400:
        command = command[:397] + '...'
    try:
        checkout = os.getcwd()
    except OSError:
        checkout = ''
    note = {'pid': os.getpid(), 'command': command, 'checkout': checkout}
    label = os.environ.get('CLAUDE_CODE_SIDECAR_LABEL') or os.environ.get('SC_LABEL')
    if label:
        note['label'] = label
    return json.dumps(note)


def _holder_of(text):
    """`(pid, label, command, checkout)` a lock file names: its taker's note, or a bare pid from an older runner."""
    try:
        note = json.loads(text)
    except ValueError:
        note = None
    if not isinstance(note, dict):
        return text, '', '', ''
    return (str(note.get('pid') or ''), str(note.get('label') or ''),
            str(note.get('command') or ''), str(note.get('checkout') or ''))


def _lane_note(path):
    """`(note, mtime)` the slot lock at `path` says now, or None when it cannot be read."""
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            note = fh.read().strip()
        return note, os.path.getmtime(path)
    except OSError:
        return None


def _lane_rows(folder, exclude=()):
    """`(path, note, mtime)` for every slot lock in `folder` not in `exclude`, read from its lock file."""
    rows = []
    try:
        entries = sorted(os.listdir(folder))
    except OSError:
        return rows
    for entry in entries:
        if not entry.startswith('slot-'):
            continue
        path = os.path.join(folder, entry)
        if path in exclude:
            continue
        read = _lane_note(path)
        if read is not None:
            rows.append((path, read[0], read[1]))
    return rows


# How many times the holder reader may re-read a note it found changed under a busy probe before it omits the row.
_NOTE_BIND_ATTEMPTS = 3


def lane_holders(folder=None, exclude=()):
    """The live lane holders of `folder` (default `slot_dir`), with the lock's age: every slot lock the protocol
    says is held, named by its note (`_holder_note` / `_holder_of`). Liveness is the lock protocol's own answer — a
    zero-timeout probe that comes back with the lock proves the slot has no live holder (a pid alone cannot tell a
    crashed owner from one whose handle a parent still holds), so that probe's stale note is reclaimed and its
    slot names nobody. A note and the busy probe are two observations of one lock file, and a holder can release
    and the next acquire between them: the reported note is re-read after the probe and, when it changed, the
    probe and read repeat, so a row names only the holder the probe saw busy. A row whose identity never settles
    is omitted rather than attributed to the previous holder. `exclude` names slot paths this caller itself holds."""
    folder = folder or slot_dir()
    out = []
    for path, note, mtime in _lane_rows(folder, set(exclude)):
        probe = _file_lock.acquire(path, 0)
        if probe is not None:
            _file_lock.release(probe)
            continue
        settled = False
        for _ in range(_NOTE_BIND_ATTEMPTS):
            read = _lane_note(path)
            if read is None:
                break
            if read[0] == note:
                mtime = read[1]
                settled = True
                break
            note, mtime = read
            probe = _file_lock.acquire(path, 0)
            if probe is not None:
                _file_lock.release(probe)
                break
        if not settled:
            continue
        pid, label, command, checkout = _holder_of(note)
        try:
            pid = int(pid)
        except ValueError:
            continue
        if pid <= 0:
            continue
        out.append({'pid': pid, 'label': label, 'command': command, 'checkout': checkout,
                    'since': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(mtime)),
                    'heldSeconds': int(max(0, time.time() - mtime))})
    return out


def _holders(folder, mine):
    """`; held by pid N (k slots) <label> <command> in <checkout>, ...` over the slots another process holds."""
    counts = {}
    for row in lane_holders(folder, exclude=[handle.path for handle in mine]):
        holder = (str(row['pid']), row['label'], row['command'], row['checkout'])
        counts[holder] = counts.get(holder, 0) + 1
    return ''.join('; held by pid %s (%d)%s%s' % (
        pid, count, ' ' + ' '.join(part for part in (label, command) if part) if label or command else '',
        ' in ' + checkout if checkout else '')
        for (pid, label, command, checkout), count in sorted(counts.items()))


# How long a dispatched job's place in the queue outlives its last missed call: about two bounded calls, so a job that
# is working between retries keeps it and one that left does not hold the line.
PLACE_KEPT_S = 2 * JOB_WAIT_S
# Marks a whole-machine take's row in `places.json`, apart from the same job's one-lane and wide takes.
_WHOLE_ROW = 'whole:'


def _place_fresh(row):
    return isinstance(row, dict) and type(row.get('key')) is int and time.time() - row.get('missed', 0) <= PLACE_KEPT_S


def _places(folder):
    path = os.path.join(folder, 'places.json')
    return read_json_salvage(path) if os.path.exists(path) else {}


class _Place:
    """A dispatched job's place in the queue across its bounded calls. Each call exits at its deadline and the job
    asks again as a new process, so a ticket kept only while the process lives re-enters behind every waiter that
    came since (a new shared ticket's key is the live head's plus one). A call that misses its deadline records its
    ticket's key under the job's label in the pool's `places.json`; the next call, within `PLACE_KEPT_S`, names its
    ticket with that key, so it sorts where the first one did. A job served forgets its place, and every write
    drops the places past their time.

    A whole-machine place (`whole`: `EVERY`, or True for an exclusive take) also stands in the queue between calls
    (`_standing_places`), because its retry waits out every run that started in the gap. It has a row of its own, so
    the job's other takes leave it alone. A one-lane or wide place holds nobody back between calls; among tickets of
    the same key the order is the pid's, as for any callers that joined one head's round."""

    def __init__(self, folder, label, whole=False):
        self.path, self.label = os.path.join(folder, 'places.json'), label
        self.row = _WHOLE_ROW + label if whole else label
        self.kind = (_EVERY_TICKET if whole == EVERY else _EXCLUSIVE) if whole else None
        row = _places(folder).get(self.row)
        self.key = row['key'] if _place_fresh(row) else None

    def settle(self, served):
        """Forget the place when the job was served, else keep its key (this call's, when it had none) from now."""
        def update(state):
            for stale in [row for row, value in state.items() if not _place_fresh(value)]:
                del state[stale]
            if served or self.key is None:
                state.pop(self.row, None)
                return
            state[self.row] = {'key': self.key, 'missed': time.time()}
            if self.kind:
                # The job's own session process: its place ends with it (`_job_left`).
                state[self.row].update(kind=self.kind, pid=int(os.environ.get('CLAUDE_PID') or 0))
        try:
            update_json_locked(self.path, update, raising=True)
        except (OSError, TimeoutError):
            pass  # a place not recorded costs the job its seniority, never the take


def _job_left(pid):
    """True when the job's session process `pid` has exited, so no retry is coming. False where that cannot be told
    (no pid recorded, off Windows), which leaves the place to `PLACE_KEPT_S`."""
    if not pid:
        return False
    from reap import process_exited
    return process_exited(pid, None)


def _standing_places(folder, own):
    """`{ticket name: job label}` of the whole-machine places that stand in the queue: fresh, the job still there,
    and not `own`'s (a job is never held behind its own place). The name is the one the job's ticket had, with pid 0,
    so it is ordered as that ticket was."""
    standing = {}
    for row, value in _places(folder).items():
        label = row[len(_WHOLE_ROW):]
        if (row.startswith(_WHOLE_ROW) and label != own and _place_fresh(value) and value.get('kind')
                and not _job_left(value.get('pid'))):
            standing['%020d-0-0-q%s.lock' % (value['key'], value['kind'])] = label
    return standing


_TICKETS = itertools.count()
_TICKET_LOCK = threading.Lock()
_EXCLUSIVE = 'x'
# A shared ticket of a take that wants more than one lane ends in `_WIDE`; every other harness version reads it as a plain
# shared ticket, and a ticket without the mark (a one-lane take's, or an older checkout's) counts as one lane.
_WIDE = 'w'
# An every-lane ticket ends in `_EXCLUSIVE` too, so a checkout without `EVERY` still serves it as whole-machine.
_EVERY_TICKET = 'a' + _EXCLUSIVE
# Key distance between one caller's consecutive queued tickets; tickets of different callers in one round sit
# within a nanosecond of each other, so any positive spacing separates rounds.
_ROUND_NS = 1_000_000


def _queued(queue):
    """The queue's finished tickets in name order. On POSIX `_file_lock` creates a lock as `<name>.<hex>.new` and
    hard-links it to its name, so the queue briefly holds both; the staged twin is not a ticket."""
    return sorted(t for t in os.listdir(queue) if t.endswith('.lock'))


def _ticket_name(queue, exclusive, pid=None, key=None, wide=False):
    """`<key>-<pid>-<n>-q[x|ax].lock` (`exclusive` `EVERY` names an every-lane ticket): tickets are served in name order,
    and the name is fixed at enqueue, so every harness version that sorts names agrees on the order (a rank re-derived from the live queue would let an
    older checkout and this one each wait on the other). A whole-machine ticket's key is its arrival time. A
    shared ticket's key is the queue's head key plus one (just behind the ticket being served) or, when its own
    caller already queues, that caller's newest key plus `_ROUND_NS`. A caller's n-th queued ticket is therefore
    in round n and sorts behind every other caller's first n-1, and a caller that arrives later joins at the
    head's round, not behind every older ticket: a lone caller waits for at most one ticket per other caller.
    A ticket from a checkout without rounds (three name fields, no `-q`) keeps arrival order and sorts before
    every ticket made here, so a mixed pool never serves an old checkout after a newer one. Callers are
    processes (one battery's workers share a pid); `pid` names another's in a proof. The caller holds
    `_TICKET_LOCK`, so a process's simultaneous tickets see each other. `wide` marks a take of several lanes
    (`_WIDE`), which `_one_lane_waiting` does not count. A `key` given is a kept place (`_Place`):
    the ticket takes it as it is, so it sorts where the job's first ticket did."""
    pid = os.getpid() if pid is None else pid
    if key is None:
        key = time.time_ns()
        if not exclusive:
            shared = [t.split('-') for t in _queued(queue) if not t.endswith(_EXCLUSIVE + '.lock')]
            shared = [(int(parts[0]), parts[1], len(parts) == 3) for parts in shared if len(parts) > 2 and parts[0].isdigit()]
            floors = [min(k for k, _, _ in shared) + 1] if shared else [key]
            floors += [k + 1 for k, _, old in shared if old]
            floors += [k + _ROUND_NS for k, owner, _ in shared if owner == str(pid)]
            key = max(floors)
    kind = _EVERY_TICKET if exclusive == EVERY else _EXCLUSIVE if exclusive else _WIDE if wide else ''
    return '%020d-%d-%d-q%s.lock' % (key, pid, next(_TICKETS), kind)


# A caller that wants to know whether a process under it waits in the queue names a tag in this variable; each
# ticket made under it records the tag (`_ticket_note`), and `waiting_tags` reads the tags of the live tickets.
WAIT_TAG_ENV = 'HARNESS_SLOT_WAIT_TAG'


def _ticket_note():
    """The text of this take's queue ticket: the caller's wait tag when it named one (`WAIT_TAG_ENV`), else None,
    which leaves the lock file naming the pid."""
    tag = os.environ.get(WAIT_TAG_ENV)
    return json.dumps({'pid': os.getpid(), 'wait_tag': tag}) if tag else None


def _ticket_live(path):
    """Whether the ticket's owner still holds it: a probe that takes the lock (reclaiming it when its owner left)
    proves the owner gone and releases the lock and the ticket. A failed probe whose ticket file is gone met an
    owner releasing it (Windows reports a delete-pending file as held), so only a probe blocked by a ticket that
    is still there is live."""
    probe = _file_lock.acquire(path, 0)
    if probe:
        _file_lock.release(probe)
        return False
    return os.path.exists(path)


def waiting_tags(folder=None):
    """The wait tags (`WAIT_TAG_ENV`) of the live queue tickets in `folder` (default `slot_dir`): a take holds its
    ticket from joining the queue until it is served or gives up, so a tag listed here is a process waiting for lanes
    now. A ticket whose owner left is reclaimed by the probe and not listed. An unreadable queue lists none."""
    queue = os.path.join(folder or slot_dir(), 'queue')
    tags = set()
    try:
        names = _queued(queue)
    except OSError:
        return tags
    for name in names:
        path = os.path.join(queue, name)
        if not _ticket_live(path):
            continue
        try:
            with open(path, encoding='utf-8', errors='replace') as fh:
                note = json.loads(fh.read())
        except (OSError, ValueError):
            continue
        if isinstance(note, dict) and isinstance(note.get('wait_tag'), str):
            tags.add(note['wait_tag'])
    return tags


def _live_ticket_before(queue, name, own=None):
    """The ticket served next among those ahead of `name`, or None when `name` is the head. Tickets are served in name order (`_ticket_name`), except
    that exclusive tickets (`_EXCLUSIVE` suffix) go first, among themselves in arrival order: each whole-machine take that
    follows shared work pays one drain of the longest running lane, so exclusive takers queued together pay
    it once between them. A ticket whose owner died is reclaimed by the probe. A kept whole-machine place
    (`_standing_places`, without `own`'s) counts as the ticket it stands for."""
    mine = name.endswith(_EXCLUSIVE + '.lock')

    def rank(ticket):
        return not ticket.endswith(_EXCLUSIVE + '.lock'), ticket

    def ahead(other):
        if other == name:
            return False
        if other.endswith(_EXCLUSIVE + '.lock'):
            return not mine or other < name
        return not mine and other < name

    live = next((t for t in sorted(_queued(queue), key=rank)
                 if ahead(t) and _ticket_live(os.path.join(queue, t))), None)
    # Read after the probes: a missed call records its place before it drops its ticket.
    first = [t for t in _standing_places(os.path.dirname(queue), own) if ahead(t)]
    return min(first + ([live] if live else []), key=rank, default=None)


def _one_lane_waiting(queue, name):
    """How many live one-lane takes wait behind the ticket `name`: shared tickets that are not marked wide, whose owner
    still holds them (a probe that gets the ticket proves its owner left)."""
    count = 0
    for other in _queued(queue):
        if other == name or other.endswith(_EXCLUSIVE + '.lock') or other.endswith(_WIDE + '.lock'):
            continue
        if _ticket_live(os.path.join(queue, other)):
            count += 1
    return count


@contextmanager
def guard(exclusive=False, count=1, *, notice=False):
    deadline = os.environ.get('HARNESS_DEADLINE')
    held = take(exclusive, count, deadline=float(deadline) if deadline else None, notice=notice)
    if held is None:
        raise SlotStoreError('deadline passed before the machine slots were free')
    try:
        yield held
    finally:
        release_all(held)


@contextmanager
def parallel_budget(wanted):
    """Base lane plus free extras; children are serial owners of their assigned lane."""
    base = [] if inherited() else take(notice=True)
    if base is None:
        raise SlotStoreError('machine admission unavailable')
    extras = []
    old = os.environ.get('HARNESS_SLOT_BUDGET')
    root = machine_root()
    try:
        width = 1
        for _ in range(max(1, wanted) - 1):
            held = take(folder=root, deadline=time.time(), inherit=False, reserve=False)
            if not held:
                break
            extras.append(held)
            width += 1
        os.environ['HARNESS_SLOT_BUDGET'] = '1'
        yield width
    finally:
        if old is None:
            os.environ.pop('HARNESS_SLOT_BUDGET', None)
        else:
            os.environ['HARNESS_SLOT_BUDGET'] = old
        for lease in extras:
            release_all(lease)
        release_all(base)


def proof_environment(env):
    """The pool root a remote-work fan-out's shells and proofs share; no shell is wrapped in a lane."""
    env = dict(env)
    env.setdefault('HARNESS_MACHINE_ROOT', machine_root())
    return env


def _command_name(value):
    return value.replace('\\', '/').rsplit('/', 1)[-1].lower()


def _runs(command):
    """`(module, script, args)`: the `-m` module or script name the command runs and the arguments it gets; module
    and script are None for what it does not run. The command word decides, never a later argument naming one."""
    exe = _command_name(command[0]).removesuffix('.exe')
    if exe in ('pytest', 'py.test'):
        return 'pytest', None, command[1:]
    python = re.fullmatch(r'py|python(?:\d+(?:\.\d+)?)?', exe) is not None
    for i, arg in enumerate(command[1:], 1):
        if arg == '-m':
            return (command[i + 1] if python and i + 1 < len(command) else None), None, command[i + 2:]
        if arg in ('-c', '-Command', '-e', '--eval'):
            return None, None, []
        if arg.startswith('-'):
            continue
        return None, _command_name(arg), command[i + 1:]
    return None, None, []


def _coordinator(command):
    """The proof runner admits each proof itself: wrapped, it would hold one lane for its whole batch."""
    return _runs(command)[1] == 'harness_tests.py'


def pytest_workers(command):
    """The lanes a pytest run is charged, or None when `command` does not run pytest: its xdist worker count
    (`-n`/`--numprocesses`, the last one read, after `PYTEST_ADDOPTS` as pytest reads it), `auto` and `logical`
    resolved as xdist resolves them, 1 with no workers or with xdist disabled. A count that does not read as one is
    charged the machine's cores, the most it could start."""
    module, _, args = _runs(command)
    if module != 'pytest':
        return None
    args = shlex.split(os.environ.get('PYTEST_ADDOPTS', '')) + list(args)
    workers, xdist = None, True
    for i, arg in enumerate(args):
        if arg in ('-n', '--numprocesses'):
            workers = args[i + 1] if i + 1 < len(args) else ''
        elif arg.startswith('--numprocesses='):
            workers = arg.split('=', 1)[1]
        elif arg.startswith('-n') and not arg.startswith('--'):
            workers = arg[2:]
        elif arg == '-pno:xdist' or (arg == '-p' and args[i + 1:i + 2] == ['no:xdist']):
            xdist = False
    if workers is None or not xdist:
        return 1
    cores = os.cpu_count() or 1
    if workers in ('auto', 'logical'):
        try:
            return max(1, int(os.environ.get('PYTEST_XDIST_AUTO_NUM_WORKERS', '')))
        except ValueError:
            return cores
    try:
        return max(1, int(workers))
    except ValueError:
        return cores


def with_workers(command, lanes):
    """`command` with its pytest xdist worker count no more than `lanes`, the lanes a take granted: every spelling
    `pytest_workers` reads is rewritten where it stands, and a count that came only from `PYTEST_ADDOPTS` is overridden
    by a `-n` appended to the command's own arguments. A command that runs no pytest, or asks for no more than `lanes`,
    comes back unchanged."""
    asked = pytest_workers(command)
    if asked is None or asked <= lanes:
        return command
    out, rewritten = list(command), False
    for i in range(1, len(out)):
        arg = out[i]
        if arg in ('-n', '--numprocesses'):
            out[i + 1:i + 2] = [str(lanes)]
            rewritten = True
        elif arg.startswith('--numprocesses='):
            out[i] = '--numprocesses=%d' % lanes
            rewritten = True
        elif arg.startswith('-n') and not arg.startswith('--') and len(arg) > 2:
            out[i] = '-n%d' % lanes
            rewritten = True
    if rewritten:
        return out
    cut = out.index('--') if '--' in out else len(out)
    return out[:cut] + ['-n', str(lanes)] + out[cut:]


def lane_count(value):
    """`--count`'s value: a lane number, or `EVERY`."""
    return EVERY if value == EVERY else int(value)


def _broker_holder(given):
    """`given`'s holder note as the broker must write it: the work it holds for, with the broker's own pid (the
    process the lane belongs to) and the caller's kept as `caller_pid`."""
    if not given:
        return None
    try:
        note = json.loads(given)
    except ValueError:
        note = None
    if not isinstance(note, dict):
        note = {'command': str(given)}
    caller = note.get('pid')
    note['pid'] = os.getpid()
    if caller and str(caller) != str(note['pid']):
        note['caller_pid'] = str(caller)
    return json.dumps(note)


def _spawn(command, env=None):
    """Run a command that resolved to a path: a spawn the OS refuses (a file it will not execute, say) is a
    named failure with `run`'s exit 2, never a traceback out of `main`."""
    try:
        return subprocess.call(command, env=env)
    except OSError as exc:
        print('cannot run %s: %s' % (command[0], exc), file=sys.stderr, flush=True)
        return 2


def main():
    from cli_usage import usage
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('root', 'broker', 'run', 'holders'))
    parser.add_argument('--folder')
    parser.add_argument('--width', type=int)
    parser.add_argument('--count', type=lane_count, default=1, help='lanes to hold, or `every` (reserve included)')
    parser.add_argument('--exclusive', action='store_true')
    parser.add_argument('--no-reserve', action='store_true', help='a one-lane take that never holds a reserved lane')
    parser.add_argument('--deadline', type=float)
    parser.add_argument('--notice', action='store_true')
    parser.add_argument('--holder', help='a holder note (JSON) naming the work a broker holds for')
    parser.add_argument('--place', help='the dispatched job label whose queue place a bounded take keeps across calls')
    parser.add_argument('--json', action='store_true', help='with holders: print a JSON array')
    args, command = parser.parse_known_args()
    if args.mode == 'root':
        print(json.dumps(slot_dir()), flush=True)
        return 0
    if args.mode == 'holders':
        rows = lane_holders(args.folder)
        if args.json:
            print(json.dumps(rows), flush=True)
        else:
            for row in rows:
                print('pid=%d held=%ds label=%s command=%s checkout=%s' % (
                    row['pid'], row['heldSeconds'], row['label'], row['command'], row['checkout']), flush=True)
        return 0
    if command and command[0] == '--':
        command = command[1:]
    if args.mode == 'run' and not command:
        parser.error('run needs -- COMMAND ...')
    if args.mode == 'run':
        command, problem = resolve_argv(command)
        if problem:
            print(problem, file=sys.stderr, flush=True)
            return 2
    if args.mode == 'run' and _coordinator(command):
        return _spawn(command)
    count = args.count
    if args.mode == 'run' and count != EVERY and pytest_workers(command) is not None:
        count = pytest_workers(command)
    reserve = not args.no_reserve
    held = None
    deadline = args.deadline
    bounded = None
    place = args.place
    if deadline is None and args.mode == 'run':
        deadline = bounded = job_deadline()
        place = job_label() if bounded is not None else None
    try:
        held = take(args.exclusive, count, folder=args.folder, width=args.width, deadline=deadline,
                    notice=args.notice or args.mode == 'run', holder=_broker_holder(args.holder), reserve=reserve,
                    place=place)
        if held is None and bounded:
            print(owed_line(command), file=sys.stderr, flush=True)
            return 2
        width = args.width or capacity(args.folder)
        if isinstance(held, _Lease):
            lanes = len(held)
        elif held:
            lanes = sum(getattr(handle, 'lanes', 1) for handle in held)
        else:
            lanes = _plan(args.exclusive, count, width, reserve)[0]
        busy = busy_lanes(args.folder or slot_dir(), width, held) if held else None
        cores = lane_cores(lanes, width, busy)
        if args.mode == 'broker':
            print(json.dumps({'held': None if held is None else lanes, 'cores': cores}), flush=True)
            if held is not None:
                sys.stdin.read()
            return 0 if held is not None else 2
        if held is None:
            raise SlotStoreError('deadline passed before admission')
        if held and pytest_workers(command) is not None:
            command = with_workers(command, lanes)
        env = dict(os.environ, HARNESS_SLOT_BUDGET='1', HARNESS_MACHINE_ROOT=machine_root(),
                   HARNESS_LANE_CORES=str(cores))
        return _spawn(command, env)
    except SlotStoreError as exc:
        print(json.dumps({'error': str(exc)}) if args.mode == 'broker' else str(exc), flush=True)
        return 2
    finally:
        release_all(held)


if __name__ == '__main__':
    sys.exit(main())
