"""Proof: RuntimeSlots.ps1 names the runtime slots and maps a crash exit to an overlap signature

Drives the tool through `pwsh -NoProfile` on planted input under its own temp root: failure outcomes
(a deny or a non-zero exit) and success outcomes. Nothing launches Godot, dotnet or a test run.
The decision cases share one pwsh (`Cases`, a runspace each); the lock cases spawn holder processes because
the lock between processes is what they decide.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid

import _pwsh_drive
from _pwsh_drive import Cases, check, run_proof

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TOOL = os.path.join(REPO, ".claude", "scripts", "RuntimeSlots.ps1")


def drive(body, tmp, extra_env=None, tool=TOOL):
    return _pwsh_drive.drive(body, tmp, tool, extra_env)


def main(tmp):
    batch = Cases()
    quiet = "$k = Get-OverlapSignatureKind -ExitCode 0; \"kind=[$k]\"; if (-not $k) { exit 3 }"
    batch.add(quiet, lambda rc, out, _: check("a clean exit has no overlap signature, exit 3", rc == 3 and "kind=[]" in out, f"rc={rc} {out!r}"))

    def kind_is(exit_code, platform, want):
        return lambda rc, out, _: check(f"exit {exit_code} on {platform} maps to [{want}]", rc == 0 and f"kind=[{want}]" in out, f"rc={rc} {out!r}")
    for exit_code, platform, want in ((132, "linux", "testhost-native-crash"), (132, "windows", ""),
                                      (-1073741795, "windows", "testhost-native-crash"),
                                      (-1073741795, "linux", ""), (139, "linux", ""), (1, "linux", "")):
        batch.add(f"\"kind=[$(Get-OverlapSignatureKind -ExitCode {exit_code} -Platform {platform})]\"", kind_is(exit_code, platform, want))
    with open(os.path.join(REPO, ".claude", "scripts", "run_test_suite.ps1"), encoding="utf-8") as f:
        check("run_test_suite.ps1 holds no native-crash exit literal of its own", "-1073741795" not in f.read())
    batch.add("$n = @(Get-RuntimeSlotNames); \"count=$($n.Count) unique=$(@($n | Sort-Object -Unique).Count)\"",
              lambda rc, out, _: check("slot names are distinct", rc == 0 and "count=8 unique=8" in out, f"rc={rc} {out!r}"))
    isolation(tmp, batch)
    orphan_data(tmp, batch)
    trim = ("$script:LeaseLogCapBytes = 1; $script:LeaseLogKeepRows = 1; $d = Join-Path $env:PROOF_TMP 'trim'; "
            "foreach ($n in 0..2) { Add-LeaseRow -RecordDir $d -Row ([ordered]@{ id = \"r$n\" }) }; "
            "'ROWS=' + ((Get-Content -LiteralPath (Join-Path $d 'leases.jsonl') | ForEach-Object { ($_ | ConvertFrom-Json).id }) -join ',')")
    batch.add(trim, lambda rc, out, _: check("a runtime history past its cap keeps its newest rows before the next one",
                                            rc == 0 and "ROWS=r1,r2" in out, f"rc={rc} {out!r}"))
    sys.path.insert(0, os.path.join(REPO, ".claude", "tools"))
    import lease_log
    bounds = f"CAP={lease_log.CAP_BYTES} KEEP={lease_log.KEEP_ROWS}"
    batch.add("'CAP=' + $script:LeaseLogCapBytes + ' KEEP=' + $script:LeaseLogKeepRows",
              lambda rc, out, _: check("the runtime history keeps lease_log's cap and row count", rc == 0 and bounds in out,
                                       f"want {bounds}: rc={rc} {out!r}"))
    batch.run(tmp, TOOL)
    wait_run_lock(tmp)
    no_machine_lane(tmp)


HOLDER = """param([string] $Name, [string] $Own, [string] $Backend, [string] $Tool)
. $Tool
$m = New-RunLock $Name -Backend $Backend
if ($Own -eq '1' -and -not $m.WaitOne(0)) { 'BUSY'; exit 3 }
'HELD'
[Console]::Out.Flush()
Start-Sleep -Seconds 300
"""


def hold(tmp, name, backend, own=True):
    """A child pwsh that owns the named mutex until it is killed (own=False: only keeps the named object open, as a
    waiting process does). Ownership is per process, so it cannot be planted."""
    script = os.path.join(tmp, "holder.ps1")
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write(HOLDER)
    child = subprocess.Popen(["pwsh", "-NoProfile", "-File", script, name, "1" if own else "0", backend, TOOL], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True, start_new_session=sys.platform != "win32")
    line = child.stdout.readline().strip()
    return child if line == "HELD" else None


def kill_holder(child):
    """Kill the holder and anything it started: a launcher that does not exec leaves the lock owner alive."""
    if sys.platform == "win32":
        child.kill()
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    child.wait()


def survivors():
    """Holder processes still running, for a failure message."""
    if sys.platform == "win32":
        return ""
    return subprocess.run(["ps", "-eo", "pid,ppid,args"], capture_output=True, text=True).stdout.count("holder.ps1")


def wait_run_lock(tmp):
    """Wait-RunLock over real cross-process holders, once per lock backend the host supports: a kernel mutex (Windows
    only; a Linux .NET named mutex is not released when its owner is killed while another process has the name open)
    and the file lock New-RunLock hands out on Linux."""
    for backend in (("mutex", "file") if sys.platform == "win32" else ("file",)):
        wait_run_lock_on(tmp, backend)


def wait_run_lock_on(tmp, backend):
    """The first free handle by index, a timeout, and an abandoned holder."""
    tag = uuid.uuid4().hex[:10]
    names = [f"Global\\harness-proof-{tag}-{n}" for n in "abc"]
    env = {"NAME_A": names[0], "NAME_B": names[1], "NAME_C": names[2], "BACKEND": backend}
    body = ("$h = @('NAME_A', 'NAME_B', 'NAME_C' | ForEach-Object { New-RunLock ([Environment]::GetEnvironmentVariable($_)) -Backend $env:BACKEND }); "
            "$sw = [Diagnostics.Stopwatch]::StartNew(); $r = Wait-RunLock -Handles $h -TimeoutMs %d; $sw.Stop(); "
            "'IDX=' + $r.Index; 'ABANDONED=' + $r.Abandoned; 'MS=' + $sw.ElapsedMilliseconds")
    holders = []
    try:
        holders = [hold(tmp, names[0], backend), hold(tmp, names[1], backend)]
        check(f"the holder children own their mutexes [{backend}]", all(holders), f"{holders!r}")
        rc, out, _ = drive(body % 3000, tmp, env)
        got = kv(out)
        check(f"Wait-RunLock grants the first free handle by index while others are held [{backend}]",
              rc == 0 and got.get("IDX") == "2" and got.get("ABANDONED") == "False", f"rc={rc} {out!r}")
        holders.append(hold(tmp, names[2], backend))
        holders.append(hold(tmp, names[0], backend, own=False))  # a waiter's open handle: it keeps the object alive past its owner
        rc, out, _ = drive(body % 700, tmp, env)
        got = kv(out)
        # The floor shows the wait ran its -TimeoutMs (an ignored one falls to 0); load only lengthens the wait, so
        # no ceiling is asserted, and an unbounded wait fails as the drive's hang.
        check(f"Wait-RunLock returns -1 after the timeout when every handle is held [{backend}]",
              rc == 0 and got.get("IDX") == "-1" and int(got.get("MS", "0")) >= 600, f"rc={rc} {out!r}")
        held_ck = ("$script:LockWaitNoticeMs = 100; $l = Enter-RunLocks -Repo '%s' -CheckoutLockName $env:NAME_C "
                   "-RecordDir '%s' -TimeoutMs 500; ('R=' + $l.Acquired + ':' + $l.Blocker); Exit-RunLocks $l"
                   % (REPO, os.path.join(tmp, "records-ck-" + backend)))
        if backend == ("mutex" if sys.platform == "win32" else "file"):  # the backend Enter-RunLocks takes on this host
            rc, out, _ = drive(held_ck, tmp, {**env, "HARNESS_SLOT_BUDGET": "1"})
            check(f"a checkout-lock wait past the notice bound prints one line naming the checkout stage [{backend}]",
                  rc == 0 and "R=False:checkout" in out and out.count("LOCKWAIT stage=checkout") == 1, f"rc={rc} {out!r}")
        kill_holder(holders[0])
        rc, out, _ = drive(body % 3000, tmp, env)
        got = kv(out)
        check(f"a killed holder's mutex is granted as abandoned, at its index [{backend}]",
              rc == 0 and got.get("IDX") == "0" and got.get("ABANDONED") == "True", f"rc={rc} {out!r} holder.ps1 processes still running: {survivors()}")
    finally:
        for child in holders:
            if child is not None:
                kill_holder(child)


def kv(out):
    return dict(l.strip().split("=", 1) for l in out.splitlines() if "=" in l)


def isolation(tmp, batch):
    """The per-run user dir and its inline VSTest key, each platform from planted roots."""
    repo = os.path.join(tmp, "repo")
    local, xdg = os.path.join(tmp, "local"), os.path.join(tmp, "xdg")
    body = "$i = Get-TestIsolation -Repo '%s' -Platform %s -Tag abc; ('DIR=' + $i.AppData); ('ARG=' + $i.AppDataArg)"

    def windows(rc, out, _):
        lines = dict(l.split("=", 1) for l in out.splitlines() if l.startswith(("DIR=", "ARG=")))
        want = os.path.join(local, "{{PROJECT_NAME}}", "test-appdata")
        check("Windows isolation keeps the APPDATA key under LOCALAPPDATA",
              rc == 0 and lines.get("DIR", "").startswith(want) and lines.get("ARG", "").startswith("RunConfiguration.EnvironmentVariables.APPDATA="),
              f"rc={rc} {out!r}")
    batch.add(body % (repo, "windows"), windows, {"LOCALAPPDATA": local})

    def linux(rc, out, _):
        lines = dict(l.split("=", 1) for l in out.splitlines() if l.startswith(("DIR=", "ARG=")))
        arg = lines.get("ARG", "")
        check("Linux isolation takes the XDG_DATA_HOME key under XDG_DATA_HOME",
              rc == 0 and arg.startswith("RunConfiguration.EnvironmentVariables.XDG_DATA_HOME=") and "\\" not in arg
              and arg.split("=", 1)[1].startswith(xdg.replace("\\", "/")) and arg.endswith("/test-appdata/" + lines.get("DIR", "").replace("\\", "/").rsplit("/", 1)[-1]),
              f"rc={rc} {out!r}")
    batch.add(body % (repo, "linux"), linux, {"XDG_DATA_HOME": xdg})
    sys.path.insert(0, os.path.join(REPO, ".claude", "scripts"))
    import engine_userdata

    def equals_engine(platform, want):
        def verify(rc, out, _):
            got = kv(out)
            key = next(k for k in want if k != "USERDIR")
            check("the %s isolation key and engine user dir tail equal engine_userdata's" % platform,
                  rc == 0 and got.get("KEY") == key and got.get("USERDIR", "").endswith(want["USERDIR"][len(want[key]):]),
                  f"rc={rc} {out!r} {want!r}")
        return verify
    for platform, host in (("windows", "win32"), ("linux", "linux")):
        want = engine_userdata.isolation(repo, env={"LOCALAPPDATA": local}, platform=host)
        batch.add("$i = Get-TestIsolation -Repo '%s' -Platform %s -Tag abc; ('KEY=' + $i.Key); ('USERDIR=' + $i.UserDir)" % (repo, platform),
                  equals_engine(platform, want), {"LOCALAPPDATA": local, "XDG_DATA_HOME": xdg})
    temp = os.path.join(tmp, "t")

    def record_dir(rc, out, _):
        got = out.strip().split("R=", 1)[-1].replace("\\", "/")
        check("the slot record dir sits under the host's temp root",
              rc == 0 and got == os.path.join(tmp, "t", "harness-activity", "runtime-slots").replace("\\", "/"), f"rc={rc} {out!r}")
    batch.add("'R=' + (Get-RuntimeSlotRecordDir)", record_dir, {"TEMP": temp, "TMPDIR": temp})


def orphan_data(tmp, batch):
    """Engine data is removed only when it names its checkouts and none of them is left."""
    local, checkout = os.path.join(tmp, "data"), os.path.join(tmp, "checkout-live")
    os.makedirs(checkout)
    gone = os.path.join(tmp, "checkout-gone")
    test, agent = (os.path.join(local, "{{PROJECT_NAME}}", tree) for tree in ("test-appdata", "agent-appdata"))

    def plant(tree, name, record):
        os.makedirs(os.path.join(tree, name, "Godot", "logs"))
        if record is not None:
            with open(os.path.join(tree, name, "harness_checkouts.txt"), "w", encoding="utf-8", newline="\n") as f:
                f.write(record)

    plant(test, "bare", gone + "\n")
    plant(test, "bare-tag", gone + "\n" + gone + "-too\n")
    plant(agent, "wt-gone", gone + "\n")
    plant(agent, "one-live", gone + "\n" + checkout + "\n")
    plant(test, "unrecorded", None)
    plant(test, "blank", "\n")
    plant(test, "not-a-path", "checkout-gone\n")
    plant(test, "unreadable", None)
    os.makedirs(os.path.join(test, "unreadable", "harness_checkouts.txt"))

    def verify(rc, out, err):
        left = sorted(os.listdir(test)) + sorted(os.listdir(agent))
        check("a data folder whose recorded checkouts are all gone is removed, a tagged one and an agent one too",
              rc == 0 and not {"bare", "bare-tag", "wt-gone"} & set(left), f"rc={rc} left={left} {out!r} {err[-300:]!r}")
        check("a folder with one recorded checkout left stays", "one-live" in left, f"left={left}")
        listed = sorted(os.path.basename(l[2:]) for l in out.splitlines() if l.startswith("U="))
        want = ["blank", "not-a-path", "unreadable", "unrecorded"]
        check("a folder with no record, a blank one, a relative one or an unreadable one stays and is listed",
              set(want) <= set(left) and listed == want, f"left={left} listed={listed}")
        check("the removed folders are reported", out.count("R=") == 3, f"{out!r}")
    batch.add("$r = Remove-OrphanEngineData -Platform windows; $r.Removed | ForEach-Object { 'R=' + $_ }; "
              "$r.Unrecorded | ForEach-Object { 'U=' + $_ }", verify, {"LOCALAPPDATA": local})

    once = os.path.join(tmp, "once")
    os.makedirs(once)

    def recorded(rc, out, err):
        try:
            with open(os.path.join(once, "harness_checkouts.txt"), encoding="utf-8-sig") as f:
                lines = f.read().splitlines()
        except OSError as error:
            lines = [str(error)]
        check("a data folder records a checkout once, however often it runs",
              rc == 0 and len(lines) == 1 and os.path.samefile(lines[0], checkout), f"rc={rc} {lines} {err[-300:]!r}")
    batch.add("foreach ($i in 1..2) { Add-DataCheckout -DataDir '%s' -Repo '%s' }" % (once, checkout), recorded)
    gate_prune(tmp, batch)


def gate_prune(tmp, batch):
    """The gate's own prune block, cut from the shipped script, reports the two counts and lists what it left."""
    local, run_dir = os.path.join(tmp, "gate-data"), os.path.join(tmp, "gate-run")
    tree = os.path.join(local, "{{PROJECT_NAME}}", "test-appdata")
    os.makedirs(run_dir)
    for name, record in (("gone", os.path.join(tmp, "checkout-gone")), ("unrecorded", None)):
        os.makedirs(os.path.join(tree, name))
        if record:
            with open(os.path.join(tree, name, "harness_checkouts.txt"), "w", encoding="utf-8") as f:
                f.write(record + "\n")
    gate = os.path.join(REPO, ".claude", "scripts", "regression_gate.ps1")
    body = ("function Emit { param($t) $t }; $script:RunDir = '%s'; "
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$null); "
            "$t = @($ast.FindAll({ param($x) $x -is [System.Management.Automation.Language.TryStatementAst] -and "
            "$x.Body.Extent.Text -match 'Remove-OrphanEngineData' }, $true) | Sort-Object { $_.Extent.Text.Length }); "
            "if ($t.Count) { . ([scriptblock]::Create($t[0].Extent.Text)) }") % (run_dir, gate)

    def verify(rc, out, err):
        try:
            with open(os.path.join(run_dir, "unrecorded_engine_data.txt"), encoding="utf-8-sig") as f:
                listed = [os.path.basename(line) for line in f.read().splitlines() if line]
        except OSError as error:
            listed = [str(error)]
        check("the gate prunes, reports both counts and lists the unrecorded folders in its run dir",
              rc == 0 and "PRUNE removed=1 unrecorded=1" in out and listed == ["unrecorded"]
              and sorted(os.listdir(tree)) == ["unrecorded"], f"rc={rc} {out!r} listed={listed} {err[-300:]!r}")
    # The block prunes this host's own data root, so every variable that names one on Windows or Linux is planted.
    batch.add(body, verify, {"LOCALAPPDATA": local, "XDG_DATA_HOME": local, "HOME": tmp})


def no_machine_lane(tmp):
    """An engine run takes no machine lane: it starts while a wide take waits at the head of the pool's queue."""
    tools = os.path.join(REPO, ".claude", "tools")
    sys.path.insert(0, tools)
    import machine_slots
    pool = os.path.join(tmp, "pool")
    env = {"HARNESS_SLOT_DIR": pool, "HARNESS_MACHINE_SLOTS": "2", "HARNESS_SLOT_BUDGET": ""}
    body = ("$l = Enter-RunLocks -Repo '%s' -Runtime -SlotCount 2 -SlotNames @('mp-%s-a','mp-%s-b') "
            "-CheckoutLockName 'mp-%s-ck' -RecordDir '%s' -TimeoutMs 3000; ('R=' + $l.Acquired + ':' + $l.Blocker); Exit-RunLocks $l"
            % (REPO, os.getpid(), os.getpid(), os.getpid(), os.path.join(tmp, "records")))
    held = machine_slots.take(folder=pool, width=2, inherit=False)
    child_env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_SLOT_BUDGET", "HARNESS_MACHINE_ROOT")}
    child_env.update(HARNESS_SLOT_DIR=pool, HARNESS_MACHINE_SLOTS="2")
    wide = subprocess.Popen([sys.executable, os.path.join(tools, "machine_slots.py"), "run", "--count", "every", "--",
                             sys.executable, "-c", "pass"], env=child_env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        queue = os.path.join(pool, "queue")
        while not (os.path.isdir(queue) and any(n.endswith(".lock") for n in os.listdir(queue))):
            if wide.poll() is not None:
                break
            time.sleep(.05)
        check("the wide take waits at the head of the queue", wide.poll() is None, f"rc={wide.poll()}")
        rc, out, err = drive(body, tmp, env)
        check("an engine run starts at once while a wide take waits", rc == 0 and "R=True:" in out and "LOCKWAIT" not in out,
              f"rc={rc} {out!r} {err[-200:]!r}")
    finally:
        machine_slots.release_all(held)
        wide.wait()
    lease_rows(tmp)


def read_rows(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except OSError:
        return []


def lease_rows(tmp):
    """The engine run's lease in the history, take to release."""
    rows = read_rows(os.path.join(tmp, "records", "leases.jsonl"))
    shape = [(r.get("event"), r.get("ended")) for r in rows]
    check("a held lease writes take, then end", shape == [("take", None), ("end", "released")], f"{shape!r}")
    if len(rows) == 2:
        take, end = rows
        check("the held lease's rows share an id and name its checkout lock and slot",
              take["id"] == end["id"] and take["checkoutLock"] == "mp-%s-ck" % os.getpid() and take["got"]["slots"] == [1]
              and take["ask"]["runtime"] == "one" and take["ask"]["of"] == 2 and set(take["wait"]) == {"checkout", "runtime"},
              f"{take!r} {end!r}")


if __name__ == "__main__":
    run_proof(main, "RuntimeSlots-proof-")
