"""A2 proof: planted process/log clock drives shipped watchdog without Godot or a build."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / '.claude/scripts/GodotProcess.ps1'
SUITE = ROOT / '.claude/scripts/run_test_suite.ps1'
failures = []
CRASH_LOG = '''handle_crash: Program crashed with signal 11
Engine version: Godot Engine
[1] /lib/libc.so.6(+0x1) [0x1]
    [1] void Godot.Node.Free() (/root/godot/Node.cs:1)
    [2] void Sample.Bag.Drop() (/game/Bag.cs:15)
    [3] void Sample.Robber.Hit() (/game/Robber.cs:20)'''
BY = {'dropped': 'load-and-drop', 'freed': 'free-on-refcounted', 'failed': 'failed-load', 'earlier': 'load-and-drop'}


def check(name, ok, detail=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' — ' + detail[:600]) if not ok else ''))
    if not ok:
        failures.append(name)


with tempfile.TemporaryDirectory(prefix='watchdog_') as temp:
    target = Path(temp)
    (target / 'Tests').mkdir()
    (target / 'Tests/integration_batch_durations.json').write_text('{"units":{"AI":{"seconds":100},"Art":{"seconds":1}}}')
    (target / 'Tests/regression_baseline.json').write_text('{"suites":{"Logic":{"duration_sec":200}}}')
    (target / 'Tests/Integration/AI/Steering').mkdir(parents=True)
    (target / 'Tests/Integration/AI/Steering/SeekTests.cs').write_text('')
    (target / 'Tests/Logic/Math').mkdir(parents=True)
    (target / 'Tests/Logic/Math/CurveTests.cs').write_text('')
    source = LIB.read_text()
    env = dict(os.environ, PROOF_LIB=str(LIB), PROOF_ROOT=temp)
    script = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
$r=$env:PROOF_ROOT
function Need($x,$s) { if (!$x) { throw $s } }
Need ((Get-SuiteRunBounds -TimeoutMs 150000).LockWaitMs -eq 3000000) 'short run waits for the fixed-unit floor at the progress ceiling (2*480000*3+120000)'
Need ((Get-SuiteRunBounds -TimeoutMs 900000).LockWaitMs -eq 5520000) 'dynamic cap widens lock wait above the floor at the progress ceiling (2*900000*3+120000)'
$log=Join-Path $r 'godot_test.log'
'Vulkan ready' | Set-Content $log
# Each planted process carries the attempt's clock and advances it by the ms the watchdog waits on it, so every bound
# decides on the case's own time: no case sleeps, and none reads the machine's clock.
function New-Fake {
    param([scriptblock] $Wait, [string] $Log = '')
    $c = [pscustomobject]@{ Ms = 0L }
    $c | Add-Member -MemberType ScriptProperty -Name ElapsedMilliseconds -Value { $this.Ms }
    $f = [pscustomobject]@{ Clock = $c; Log = $Log }
    $f | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value $Wait
    $f
}
$idle = { param($ms) $this.Clock.Ms += $ms; return $false }
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 3000 -GodotLog $log -BootTimeoutMs 20 -PollMs 10
Need ($res -eq 'boot-hang' -and $p.Clock.Ms -lt 3000) "pre-connect wedge ends before whole cap (at $($p.Clock.Ms) ms)"
'GodotGdUnit4RestApi:: Waiting for client connecting' | Add-Content $log
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 3000 -GodotLog $log -BootTimeoutMs 20 -PollMs 10 -CrashGraceMs 100 -GameCrashed { $p.Clock.Ms -ge 50 }
Need ($res -eq 'game-crashed' -and $p.Clock.Ms -ge 150 -and $p.Clock.Ms -lt 300) "a crashed game ends the attempt after the grace, not at the stall bound (got $res at $($p.Clock.Ms) ms)"
$quit = New-Fake { param($ms) $this.Clock.Ms += $ms; return $this.Clock.Ms -ge 100 }
$res=Wait-SuiteAttempt -Process $quit -Clock $quit.Clock -TimeoutMs 3000 -GodotLog $log -BootTimeoutMs 20 -PollMs 10 -CrashGraceMs 100 -GameCrashed { $true }
Need ($res -eq 'exited') "a game that crashes while quitting leaves its runner time to end by itself (got $res)"
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 60 -GodotLog $log -BootTimeoutMs 20 -PollMs 10
Need ($res -eq 'cap-hang') 'connected long test ignores boot cap but keeps run cap'
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 200 -GodotLog $log -BootTimeoutMs 20 -PollMs 10 -StallMs 100
Need ($res -eq 'stall-hang' -and $p.Clock.Ms -lt 200) "a connected run whose log stopped growing ends at the stall bound, not the run cap (at $($p.Clock.Ms) ms)"
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 3000 -GodotLog $log -BootTimeoutMs 20 -PollMs 10 -StallMs 100
Need ($res -eq 'stall-hang' -and $p.Clock.Ms -lt 3000) "a silent runtime log ends at the stall bound while the run cap is far away (at $($p.Clock.Ms) ms)"
$w=Join-Path $r 'wrapper.log'; 'native output' | Set-Content $w
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 3000 -WrapperLog $w -NoGodotRuntime -BootTimeoutMs 20 -PollMs 10 -StallMs 100
Need ($res -eq 'stall-hang' -and $p.Clock.Ms -lt 3000) "a silent -NoGodotRuntime wrapper log ends at the stall bound (at $($p.Clock.Ms) ms)"
$absent=Join-Path $r 'absent.log'
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 3000 -GodotLog $absent -WrapperLog $w -BootTimeoutMs 20 -PollMs 10 -StallMs 100
Need ($res -eq 'stall-hang' -and $p.Clock.Ms -lt 3000) "before the Godot log exists, a silent wrapper log is the progress file (at $($p.Clock.Ms) ms)"
$growing = { param($ms) $this.Clock.Ms += $ms; 'progress' | Add-Content $this.Log; return $false }
$grow = New-Fake $growing $log
$res=Wait-SuiteAttempt -Process $grow -Clock $grow.Clock -TimeoutMs 200 -GodotLog $log -BootTimeoutMs 20 -PollMs 10 -StallMs 100
Need ($res -eq 'cap-hang' -and $grow.Clock.Ms -ge 600) "a run still writing its log outlives the run cap up to the progress ceiling (at $($grow.Clock.Ms) ms)"
$wg = New-Fake $growing $w
$res=Wait-SuiteAttempt -Process $wg -Clock $wg.Clock -TimeoutMs 200 -WrapperLog $w -NoGodotRuntime -BootTimeoutMs 20 -PollMs 10 -StallMs 100
Need ($res -eq 'cap-hang') 'a -NoGodotRuntime run whose wrapper log keeps growing outlives the run cap up to the progress ceiling'
Remove-Item $log
$p = New-Fake $idle
$res=Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 60 -GodotLog $log -BootTimeoutMs 20 -PollMs 10
Need ($res -eq 'cap-hang') 'no runtime log cannot time a runtime boot'
'Vulkan ready' | Set-Content $log
Save-HungGodotLog -GodotLog $log -Attempt 1
'other attempt' | Set-Content $log
Save-HungGodotLog -GodotLog $log -Attempt 2
Need ((Get-Content (Join-Path $r 'godot_test.hang1.log')) -eq 'Vulkan ready') 'first hang log retained'
Need ((Get-Content (Join-Path $r 'godot_test.hang2.log')) -eq 'other attempt') 'second hang log retained'
$p = New-Fake { param($ms) return $true }
Need ((Wait-SuiteAttempt -Process $p -Clock $p.Clock -TimeoutMs 100 -GodotLog $log -BootTimeoutMs 20) -eq 'exited') 'healthy exited attempt'
Need ((Get-SuiteDefaultCeilingMs -Repo $r) -eq 301000) 'the default ceiling sums every recorded unit and tier duration (AI 100 + Art 1 + Logic 200 s), with no filter or last-green input'
# A case silent inside its declared budget outlives the stall bound; one silent past budget + bound still ends at it.
$script:SuiteStallMs=100
$repoB=Join-Path $r 'budget'
New-Item -ItemType Directory -Force -Path (Join-Path $repoB 'Tests/Stress') | Out-Null
"namespace Sample.Tests.Stress;`n[TestSuite]`npublic partial class SilentTests`n{`n    [TestCase(Timeout = 400)]`n    public void Slow() { }`n}`n" | Set-Content (Join-Path $repoB 'Tests/Stress/SilentTests.cs')
. (Join-Path (Split-Path $env:PROOF_LIB) 'IntegrationBatches.ps1')
$silent=Join-Path $r 'silent.log'; 'Waiting for client connecting' | Set-Content $silent
$exitsAt350 = { param($ms) $this.Clock.Ms += $ms; return ($this.Clock.Ms -ge 350) }
$sleeper = New-Fake $exitsAt350
$res=Wait-SuiteAttempt -Process $sleeper -Clock $sleeper.Clock -TimeoutMs 5000 -GodotLog $silent -BootTimeoutMs 20 -PollMs 10 -SilenceBudget { Get-FilterSilenceBudgetMs -Repo $repoB -Filter 'FullyQualifiedName~Tests.Stress.SilentTests' }
Need ($res -eq 'exited') "a run silent for 350 ms with a declared 400 ms case budget on a 100 ms bound is not a hang (got $res)"
$sleeper = New-Fake $exitsAt350
$res=Wait-SuiteAttempt -Process $sleeper -Clock $sleeper.Clock -TimeoutMs 5000 -GodotLog $silent -BootTimeoutMs 20 -PollMs 10
Need ($res -eq 'stall-hang') "the same silent run with no declared budget ends at the stall bound (got $res)"
$hang = New-Fake $idle
$res=Wait-SuiteAttempt -Process $hang -Clock $hang.Clock -TimeoutMs 5000 -GodotLog $silent -BootTimeoutMs 20 -PollMs 10 -SilenceBudget { Get-FilterSilenceBudgetMs -Repo $repoB -Filter 'FullyQualifiedName~Tests.Stress.SilentTests' }
Need ($res -eq 'stall-hang' -and $hang.Clock.Ms -ge 500 -and $hang.Clock.Ms -lt 5000) "a run silent past its budget plus the bound is a hang, ended there and not at the run cap (at $($hang.Clock.Ms) ms, got $res)"
$hang = New-Fake $idle
$res=Wait-SuiteAttempt -Process $hang -Clock $hang.Clock -TimeoutMs 5000 -GodotLog $silent -BootTimeoutMs 20 -PollMs 10 -SilenceBudget { throw 'unreadable source' }
Need ($res -eq 'stall-hang') "a budget that cannot be read leaves the bound where it was: the run still ends as a hang (got $res)"
'WATCHDOG=PASS'
'''
    p = subprocess.run(['pwsh', '-NoProfile', '-Command', script], env=env, capture_output=True, text=True)
    homes = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
$r=$env:PROOF_ROOT
function Need($x,$s) { if (!$x) { throw $s } }
$script:SuiteLockWaitFloorMs=1000
Need ((Get-SuiteRunBounds -TimeoutMs 1000).LockWaitMs -eq (2*1000*3+$script:SuiteLockWaitExtraMs)) 'one lock-wait floor governs the lock wait, scaled by the progress ceiling'
'HOMES=PASS'
'''
    h = subprocess.run(['pwsh', '-NoProfile', '-Command', homes], env=env, capture_output=True, text=True)
    check('the default ceiling and the lock-wait floor each have one governing home',
          h.returncode == 0 and 'HOMES=PASS' in h.stdout, h.stdout + h.stderr)
    check('watchdog, duration caps and hang evidence execute against planted runtime', p.returncode == 0 and
          'WATCHDOG=PASS' in p.stdout, p.stdout + p.stderr)
    attempt_loop = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
$script:SuiteBootTimeoutMs=10
$repo=$env:PROOF_ROOT; $runDir=$repo; $godotLog=Join-Path $repo 'godot_test.log'
$log=Join-Path $repo 'native.log'; $errLog=Join-Path $repo 'native.err'
'native output' | Set-Content $log
if ($env:PROOF_STALL_MS) { $script:SuiteStallMs=[int]$env:PROOF_STALL_MS }
. (Join-Path (Split-Path $env:PROOF_LIB) 'IntegrationBatches.ps1')
$Label='planted'; $Filter=$(if ($env:PROOF_FILTER) { $env:PROOF_FILTER } else { 'FullyQualifiedName~Tests.Logic.X' }); $TimeoutMs=[int]$env:PROOF_TIMEOUT_MS
$HeldCheckout=$true; $ResultsRoot=$env:PROOF_RESULTS_ROOT; $NoGodotRuntime=$false
$iso=@{AppDataArg='TestRunParameters.Parameter(name="APPDATA", value="plant")'}
$noBuild=$true; $trxPath=''; $passTrx=Join-Path $repo 'plant.trx'; $safe='plant'; $lease=$null; $maxAttempts=2; $attempt=0; $global:launches=0
function Write-ActivityRecord {}
function Write-PhaseMs {}
function Clear-OwnTree {}
function Clear-RunDirGodot {}
function Get-PipeSettleMs { 0 }
function Set-RuntimeSlotRunner {}
function Stop-ProcessTree { param($ProcessId) }
function Start-IsolatedNativeProcess {
    param($FilePath, $Arguments, $OutPath, $ErrPath)
    $global:launches++
    ($Arguments -join ' ') | Add-Content (Join-Path $repo 'launch.args')
    if ($env:PROOF_LOG_MODE -ne 'none') {
        "Vulkan attempt $global:launches" | Set-Content $godotLog
        if ($env:PROOF_LOG_MODE -eq 'crashed') { $env:PROOF_CRASH_LOG | Add-Content $godotLog }
        if ($env:PROOF_LOG_MODE -eq 'connected') { 'GodotGdUnit4RestApi:: Waiting for client connecting' | Add-Content $godotLog }
    }
    $p=[pscustomobject]@{Id=1234;Handle=1}
    $p | Add-Member ScriptMethod WaitForExit { param($ms) [Threading.Thread]::Sleep(1); return $false }
    $p
}
if ($env:PROOF_RECORD_BUDGET) {
    # The loop's wiring: what silence budget it hands each attempt. Wait-SuiteAttempt's own use of that budget is
    # decided above on a planted clock.
    function Wait-SuiteAttempt {
        param($Process, $TimeoutMs, $GodotLog, $WrapperLog, [switch] $NoGodotRuntime, [scriptblock] $SilenceBudget, [scriptblock] $GameCrashed)
        $b = if ($SilenceBudget) { & $SilenceBudget } else { 'none' }
        "$b" | Add-Content (Join-Path $repo 'budget.log')
        if ($env:PROOF_LOG_MODE -eq 'crashed') { 'game-crashed' } else { 'stall-hang' }
    }
}
$ast=[System.Management.Automation.Language.Parser]::ParseFile($env:PROOF_SUITE,[ref]$null,[ref]$null)
$loop=$ast.Find({param($a) $a -is [System.Management.Automation.Language.WhileStatementAst] -and
    $a.Extent.Text -match 'RETRY=HANG'},$true)
. ([scriptblock]::Create($loop.Extent.Text))
'''
    env['PROOF_SUITE'] = str(SUITE)
    env['PROOF_CRASH_LOG'] = CRASH_LOG

    def run_loop(name, log_mode, timeout_ms, results_root=None, stale=False, filter_text='', stall_ms=0, timed_ms=0,
                 record_budget=False):
        root = target / name
        root.mkdir()
        if timed_ms:
            (root / 'Tests/Stress').mkdir(parents=True)
            body = ['namespace Sample.Tests.Stress;', '[TestSuite]', 'public partial class SilentTests', '{',
                    f'    [TestCase(Timeout = {timed_ms})]', '    public void Slow() { }', '}', '']
            (root / 'Tests/Stress/SilentTests.cs').write_text(chr(10).join(body))
        if stale:
            (root / 'godot_test.log').write_text('GodotGdUnit4RestApi:: Waiting for client connecting\nstale')
        run_env = dict(env, PROOF_ROOT=str(root), PROOF_LOG_MODE=log_mode, PROOF_TIMEOUT_MS=str(timeout_ms),
                       PROOF_RESULTS_ROOT=str(root) if results_root is None else results_root,
                       PROOF_FILTER=filter_text, PROOF_STALL_MS=str(stall_ms) if stall_ms else '',
                       PROOF_RECORD_BUDGET='1' if record_budget else '')
        proc = subprocess.run(['pwsh', '-NoProfile', '-Command', attempt_loop], env=run_env,
                              capture_output=True, text=True)
        return root, proc

    root, p = run_loop('boot', 'plain', 10000)
    check('shipped attempt loop retries one boot wedge, then exits HANG, never green',
          p.returncode == 124 and p.stdout.count('RETRY=HANG') == 1 and 'STATUS=HANG' in p.stdout and
          'reason=boot-hang' in p.stdout and 'STATUS=DONE' not in p.stdout, p.stdout + p.stderr)
    check('shipped retry loop keeps both attempts, not the overwritten runtime log',
          (root / 'godot_test.hang1.log').read_text().strip() == 'Vulkan attempt 1' and
          (root / 'godot_test.hang2.log').read_text().strip() == 'Vulkan attempt 2')
    root, p = run_loop('cap', 'connected', 50)
    check('a connected run that outlives its cap takes the same two-attempt HANG path',
          p.returncode == 124 and p.stdout.count('RETRY=HANG') == 1 and 'STATUS=HANG' in p.stdout and
          'reason=cap-hang' in p.stdout and 'reason=boot-hang' not in p.stdout and 'STATUS=DONE' not in p.stdout,
          p.stdout + p.stderr)
    root, p = run_loop('stale', 'none', 50, stale=True)
    check('every attempt removes its stale runtime log',
          (root / 'godot_test.hang1.log').read_text().strip() == 'No runtime Godot log was created by this attempt.' and
          (root / 'godot_test.hang2.log').read_text().strip() == 'No runtime Godot log was created by this attempt.',
          p.stdout + p.stderr)
    def budgets(root):
        path = root / 'budget.log'
        return path.read_text().split() if path.exists() else []

    stall_filter = 'FullyQualifiedName~Tests.Stress.SilentTests'
    root, p = run_loop('silent-control', 'connected', 20000, filter_text='FullyQualifiedName~Tests.Logic.X', stall_ms=100,
                       timed_ms=1500, record_budget=True)
    check('a silent run whose filter selects no timed case gets no silence budget: the bare stall bound (control)',
          p.returncode == 124 and 'reason=stall-hang' in p.stdout and budgets(root) == ['0', '0'],
          p.stdout + p.stderr + str(budgets(root)))
    root, p = run_loop('silent-timed', 'connected', 20000, filter_text=stall_filter, stall_ms=100, timed_ms=1500,
                       record_budget=True)
    check('the shipped attempt loop gives a run silent in a selected case its declared budget before ending it as a stall',
          p.returncode == 124 and 'reason=stall-hang' in p.stdout and budgets(root) == ['1500', '1500'],
          p.stdout + p.stderr + str(budgets(root)))
    root, p = run_loop('crashed', 'crashed', 20000, record_budget=True)
    check('a crashed game names its crash on both attempts and is never green',
          p.returncode == 124 and p.stdout.count('reason=game-crashed') == 2 and
          p.stdout.count('CAUSE=ENGINE_CRASH') == 2 and 'STATUS=DONE' not in p.stdout, p.stdout + p.stderr)

    causes = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
$log=Join-Path $env:PROOF_ROOT 'cause.log'
$fatal='FATAL: Condition "gchandle.is_released()" is true.'
foreach ($case in @(
    @('engine', $env:PROOF_CRASH_LOG), @('dropped', $fatal), @('freed', "ERROR: Can't free a RefCounted object.`n$fatal"),
    @('failed', "ERROR: Failed loading resource: res://a.tres.`nERROR: System.InvalidOperationException: Handle is not initialized.`nERROR: $fatal"),
    @('earlier', "ERROR: Failed loading resource: res://a.tres.`nERROR: a later test's own error.`nERROR: $fatal"),
    @('clean', 'all good'))) {
    $case[1] | Set-Content $log
    "$($case[0])=" + ((@(Get-CrashCause -Path (Join-Path $env:PROOF_ROOT 'absent.log'), $log)) -join ' ')
}
'''
    p = subprocess.run(['pwsh', '-NoProfile', '-Command', causes], env=env, capture_output=True, text=True)
    said = dict(line.split('=', 1) for line in p.stdout.splitlines() if '=' in line)
    check('a crash the engine reports names its signal and the first project frame',
          'CAUSE=ENGINE_CRASH' in said.get('engine', '') and 'signal 11' in said['engine'] and
          'Sample.Bag.Drop' in said['engine'] and 'Godot.Node.Free' not in said['engine'], p.stdout + p.stderr)
    for kind in BY:
        check(f'a released gchandle after {kind} evidence is blamed on that and nothing else',
              f'CAUSE=GCHANDLE_RELEASED by={BY[kind]} ' in said.get(kind, ''), p.stdout + p.stderr)
    check('a log that names no crash gets no cause', said.get('clean') == '', p.stdout + p.stderr)

    if sys.platform == 'linux':
        planted = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
$log=Join-Path $env:PROOF_ROOT 'game.log'; $fake=Join-Path $env:PROOF_ROOT 'Godot_fake'
Copy-Item /bin/sh $fake; & chmod +x $fake
function Start-Fake([string[]] $Extra) { Start-Process $fake -ArgumentList (@('-c', '"sleep 60; :"', 'x') + $Extra) -PassThru }
$editor = Start-Fake @('--build-solutions'); $game = Start-Fake @('--log-file', $log)
try {
    $seen=@{}
    "alive=$(Test-GameCrashed -RootPid $PID -Seen $seen -GodotLog $log)"
    & kill -9 $editor.Id; $editor.WaitForExit()
    "editor=$(Test-GameCrashed -RootPid $PID -Seen $seen -GodotLog $log)"
    & kill -SEGV $game.Id; $game.WaitForExit()
    "game=$(Test-GameCrashed -RootPid $PID -Seen $seen -GodotLog $log)"
}
finally { foreach ($x in $editor, $game) { if (-not $x.HasExited) { $x.Kill($true) } } }
'''
        p = subprocess.run(['pwsh', '-NoProfile', '-Command', planted], env=env, capture_output=True, text=True)
        check('on Linux the run\'s own game counts as crashed once it is gone, an editor pass never does',
              p.stdout.split() == ['alive=False', 'editor=False', 'game=True'], p.stdout + p.stderr)

    for tagged, results_root in (('tagged', None), ('non-tagged', '')):
        root, p = run_loop('args-' + tagged, 'plain', 50, results_root=results_root)
        launches = (root / 'launch.args').read_text().splitlines()
        want = '--log-file "' + str(root / 'godot_test.log').replace('\\', '/') + '"'
        check(f'{tagged} runs pass the runtime log path to the test host',
              len(launches) == 2 and all(want in line for line in launches), p.stdout + p.stderr + str(launches))
    derived = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
$repo=$env:PROOF_ROOT
$ast=[System.Management.Automation.Language.Parser]::ParseFile($env:PROOF_SUITE,[ref]$null,[ref]$null)
$cap=$ast.Find({param($a) $a -is [System.Management.Automation.Language.IfStatementAst] -and
    $a.Extent.Text -match 'ContainsKey\(.TimeoutMs.\)'},$true)
$block=[scriptblock]::Create($cap.Extent.Text.Replace('$PSBoundParameters','$bound'))
function Resolve-Cap([hashtable] $bound, [int] $given) { $TimeoutMs = $given; . $block; $TimeoutMs }
if ((Resolve-Cap @{} 0) -ne 301000) { throw 'an unbound cap is the sum of the recorded durations' }
if ((Resolve-Cap @{ TimeoutMs = 777 } 777) -ne 777) { throw 'an explicit cap stays an override' }
'CAP=PASS'
'''
    p = subprocess.run(['pwsh', '-NoProfile', '-Command', derived], env=dict(env, PROOF_SUITE=str(SUITE)),
                       capture_output=True, text=True)
    check('default cap is derived; explicit cap stays an override', p.returncode == 0 and 'CAP=PASS' in p.stdout,
          p.stdout + p.stderr)
    manifest = r'''
$ErrorActionPreference='Stop'
. $env:PROOF_LIB
try { $v = Get-SuiteDefaultCeilingMs -Repo $env:PROOF_ROOT; Write-Host "VALUE=$v" }
catch { Write-Host "THREW=$($_.Exception.Message)" }
'''
    for label, broken in (
        ('malformed duration manifest', 'Tests/integration_batch_durations.json'),
        ('malformed regression baseline', 'Tests/regression_baseline.json'),
    ):
        root = target / ('bad_' + broken.replace('/', '_').replace('.', '_'))
        (root / 'Tests').mkdir(parents=True)
        (root / 'Tests/integration_batch_durations.json').write_text('{"units":{"AI":{"seconds":100}}}')
        (root / 'Tests/regression_baseline.json').write_text('{"suites":{"Logic":{"duration_sec":200}}}')
        (root / broken).write_text('{"units":')
        case_env = dict(env, PROOF_ROOT=str(root))
        m = subprocess.run(['pwsh', '-NoProfile', '-Command', manifest], env=case_env, capture_output=True, text=True)
        check(f'{label} throws and names the file, never a silent floor',
              'THREW=' in m.stdout and broken.split('/')[-1] in m.stdout and 'VALUE=' not in m.stdout, m.stdout + m.stderr)
    # The wrapper's import step, with `python3` planted as the importer: which answers still reach the test run.
    imports = r'''
$ErrorActionPreference='Stop'
$ast=[System.Management.Automation.Language.Parser]::ParseFile($env:PROOF_SUITE,[ref]$null,[ref]$null)
$step=$ast.Find({param($a) $a -is [System.Management.Automation.Language.IfStatementAst] -and
    $a.Extent.Text -match 'engine_import\.py'},$true)
function python3 { "$args" | Add-Content (Join-Path $env:PROOF_ROOT 'import.args'); $env:PROOF_LINE
    $global:LASTEXITCODE = [int]$env:PROOF_EXIT }
$repo=$env:PROOF_ROOT; $logDir=$env:PROOF_ROOT; $scripts=$env:PROOF_ROOT; $enginePath=''; $Label='planted'
$NoGodotRuntime=$false; $HeldCheckout=$false; $IgnoreEditor=[bool]$env:PROOF_IGNORE
. ([scriptblock]::Create($step.Extent.Text.Replace('$PSScriptRoot','$scripts')))
'TESTS_RUN'
'''

    def import_step(name, line, code, ignore=False, log=''):
        root = target / ('import_' + name)
        root.mkdir()
        (root / 'import.log').write_text(log)
        run_env = dict(os.environ, PROOF_SUITE=str(SUITE), PROOF_ROOT=str(root), PROOF_LINE=line, PROOF_EXIT=str(code),
                       PROOF_IGNORE='1' if ignore else '')
        done = subprocess.run(['pwsh', '-NoProfile', '-Command', imports], env=run_env, capture_output=True, text=True)
        argv = (root / 'import.args').read_text().split() if (root / 'import.args').exists() else []
        return done, argv

    done, argv = import_step('ran', 'IMPORT=RAN ms=5', 0)
    check('the suite imports with its time limits and requires the import',
          done.returncode == 0 and 'TESTS_RUN' in done.stdout and '--require-import' in argv and
          argv[argv.index('--timeout') + 1:][:1] == ['360'] and argv[argv.index('--wait') + 1:][:1] == ['360'] and
          '--ignore-editor' not in argv, done.stdout + done.stderr + str(argv))
    done, argv = import_step('ignore', 'IMPORT=CURRENT', 0, ignore=True)
    check('-IgnoreEditor reaches the import', '--ignore-editor' in argv, done.stdout + done.stderr + str(argv))
    error = r'C:\r\A.cs(3,5): error CS0103: planted [C:\r\Game.csproj]'
    done, _ = import_step('build', 'IMPORT=BUILD_FAILED reason=x', 1,
                          log='A.cs(1,1): warning CS1591: noise\n%s\n%s\n    1 Error(s)\n' % (error, error))
    check('a failed build runs no test: it names each compile error once and exits as a red run',
          done.returncode == 1 and 'TESTS_RUN' not in done.stdout and 'STATUS=BUILD_FAILED' in done.stdout and
          done.stdout.count('error CS0103') == 1 and 'CS1591' not in done.stdout, done.stdout + done.stderr)
    for name, line in (('editor', 'IMPORT=LIVE_EDITOR'), ('timeout', 'IMPORT=TIMEOUT reason=x')):
        done, _ = import_step(name, line, 1)
        check(f'{line.split()[0]} runs no test', done.returncode == 126 and 'TESTS_RUN' not in done.stdout and
              'STATUS=IMPORT_FAILED' in done.stdout, done.stdout + done.stderr)
    suite = SUITE.read_text()
    # The one-shot whole-cap wait and the retry loop's RETRY=HANG/STATUS=HANG markers are exercised above; no
    # behavior distinguishes the retired wrapper wording, so the loop's anchor text stays a pin.
    check('the attempt loop anchor the proofs extract stays in the wrapper', 'RETRY=HANG' in suite and 'STATUS=HANG' in suite)

print(f'{len(failures)} failure(s)')
sys.exit(bool(failures))
