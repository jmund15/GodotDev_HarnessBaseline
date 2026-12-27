#requires -Version 7
<#
.SYNOPSIS
  Run one Godot engine invocation under its project's checkout lock and one runtime slot.
.DESCRIPTION
  Holds the checkout lock of the engine's project (`--path <dir>`, else the caller's folder when it holds
  project.godot, else this script's checkout) plus one
  runtime slot (RuntimeSlots.ps1, the locks run_test_suite.ps1 and regression_gate.ps1 hold) for the life
  of `bash .claude/scripts/godot_bin.sh <args>`. It excludes test runs in its own project's checkout and
  shares the machine with runs in other checkouts up to the slot count. Every argument after the script's
  own switches passes through unchanged, except these two before `--`:
  - a relative `--log-file` is made absolute against the caller's directory, because Godot resolves it against
    the `--path` project and segfaults when its directory is missing there (4.7.1 core/io/logger.cpp
    RotatedFileLogger::rotate_file);
  - `--path` is made absolute, and added when the caller's folder is the project, because GodotProcess.ps1 reads
    whose game a process is from its command line and counts one it cannot place as live on every checkout.
  Under those locks it first imports the project (`engine_import.py --require-import --code-current`: it builds first when a C# file is newer than the assembly), unless
  the folder holds no project.godot or the launch imports for itself or opens no project (`--import`, `--editor`,
  `-e`, `--build-solutions`, `--version`, `--help`). -Exec does the same for -Repo before a `dotnet test`.
  The import's line goes to stderr.
    pwsh -NoProfile -File .claude/scripts/engine_run.ps1 [-TimeoutSec 600] --path . --fixed-fps 60 res://X.tscn -- --seed=1
    pwsh -NoProfile -File .claude/scripts/engine_run.ps1 -Probe [--path <dir>]   # prints FREE (exit 0) or HELD (exit 3)
    pwsh -NoProfile -File .claude/scripts/engine_run.ps1 -DryRun <args>   # prints the engine argv, one per line; no lock
  -Exec runs any command instead of the engine, as the shared runtime runner (benchmark exec scoring):
    pwsh -NoProfile -File .claude/scripts/engine_run.ps1 -Exec [-Repo <dir>] [-Label <l>] [-TimeoutSec 0] [-HeartbeatSec 60] <cmd> <args>
  It waits once for the repo's checkout lock and one runtime slot (TimeoutSec 0 = no limit, the -Exec default), printing
  `WAIT <label> <n>s` beside the wait; then prints SLOT=, PIPE_SUFFIX= and USERDIR=, exports GDUNIT4_PIPE_SUFFIX and
  TEST_APPDATA_ARG (RuntimeSlots.ps1 Get-TestIsolation) to the command, and appends `-- <APPDATA arg>` to a
  `dotnet test` argv. A repo whose {{PROJECT_NAME}}.csproj pins a gdUnit4.api build without this project's fork
  marker (declared by a `*.pin.ps1` beside this script) is refused with exit 5.
  A failing command with an overlap signature logs a runtime-slot trigger. -SlotNames, -CheckoutLockName and
  -RecordDir pass to Enter-RunLocks for proofs; -DryRun prints the argv and the isolation variables.
  Exit codes: the engine's (or command's) own exit code, or 128 + the signal for an engine a signal killed
  (Git Bash reports it as signal << 8, which a POSIX caller's 8-bit status reads as 0); 3 = LOCK_TIMEOUT (or HELD under -Probe); 2 = no engine
  arguments; 4 = the import did not leave the project imported, nothing launched (the IMPORT= line says why);
  5 = refused (-Exec, stock gdUnit4.api pin). An -Exec command that dies of a native fault (an
  NTSTATUS 0xC... exit) prints `NATIVE_CRASH ntstatus=<hex> signal=<n|unmapped>` and exits 128 + that signal;
  an unmapped status keeps its own code.
  The script's own switches must come first. It has no param() block, because PowerShell's binder rejects
  the lone `--` that separates Godot's user arguments.
  Proof: tests/test_engine_run.py.
#>
$TimeoutSec = -1
$Probe = $false
$DryRun = $false
$Exec = $false
$Repo = ''
$Label = ''
$SlotNames = @()
$CheckoutLockName = ''
$RecordDir = ''
$HeartbeatSec = 60
# `pwsh -File` binds an argument like `--strip-out=res://x` or `-x:y` as `-name:value` and splits it at the
# colon, so the raw process argv after this script's path is the source; $args is the fallback when the
# script is invoked from inside a session rather than through -File.
$raw = [Environment]::GetCommandLineArgs()
$self = [IO.Path]::GetFullPath($PSCommandPath)
$at = -1
for ($k = 0; $k -lt $raw.Count; $k++) {
    try { if ([IO.Path]::GetFullPath($raw[$k]) -ieq $self) { $at = $k; break } } catch { }
}
$argv = @(if ($at -ge 0) { $raw | Select-Object -Skip ($at + 1) } else { $args })
$rest = [System.Collections.Generic.List[string]]::new()
$ownSwitches = $true
for ($i = 0; $i -lt $argv.Count; $i++) {
    $a = [string]$argv[$i]
    if ($ownSwitches -and $a -eq '-Probe') { $Probe = $true; continue }
    if ($ownSwitches -and $a -eq '-DryRun') { $DryRun = $true; continue }
    if ($ownSwitches -and $a -eq '-TimeoutSec' -and $i + 1 -lt $argv.Count) { $TimeoutSec = [int]$argv[++$i]; continue }
    if ($ownSwitches -and $a -eq '-Exec') { $Exec = $true; continue }
    if ($ownSwitches -and $i + 1 -lt $argv.Count -and $a -in @('-Repo', '-Label', '-SlotNames', '-CheckoutLockName', '-RecordDir', '-HeartbeatSec')) {
        $v = [string]$argv[++$i]
        if ($a -eq '-Repo') { $Repo = $v }
        elseif ($a -eq '-Label') { $Label = $v }
        elseif ($a -eq '-SlotNames') { $SlotNames = @($v.Split(',') | Where-Object { $_ }) }
        elseif ($a -eq '-CheckoutLockName') { $CheckoutLockName = $v }
        elseif ($a -eq '-RecordDir') { $RecordDir = $v }
        else { $HeartbeatSec = [int]$v }
        continue
    }
    $ownSwitches = $false
    $rest.Add($a)
}
$EngineArgs = $rest.ToArray()
if (-not $Exec) {
    $here = (Get-Location).ProviderPath
    $named = $false
    for ($i = 0; $i -lt $EngineArgs.Count -and $EngineArgs[$i] -ne '--'; $i++) {
        if ($EngineArgs[$i] -eq '--path' -or $EngineArgs[$i] -like '--path=*') { $named = $true }
        if ($i + 1 -ge $EngineArgs.Count -or $EngineArgs[$i] -notin @('--log-file', '--path')) { continue }
        $v = $EngineArgs[$i + 1]
        if (-not [IO.Path]::IsPathRooted($v) -and $v -notmatch '^[A-Za-z][A-Za-z0-9+.-]+://') {
            $EngineArgs[$i + 1] = [IO.Path]::GetFullPath($v, $here)
        }
    }
    if ($EngineArgs.Count -gt 0 -and -not $named -and (Test-Path -LiteralPath (Join-Path $here 'project.godot'))) {
        $EngineArgs = @('--path', $here) + $EngineArgs
    }
}
if ($DryRun -and -not $Exec) { $EngineArgs; exit 0 }

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'RuntimeSlots.ps1')
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
function Invoke-ProjectImport {
    # True when the project is imported as it stands. Called under its checkout lock; the line goes to stderr.
    # -Launch: this script starts the engine next, so the assembly must hold every C# edit; a test run builds for itself.
    param([string] $Project, [switch] $Launch)
    $code = @(if ($Launch) { '--code-current' })
    $line = & python3 (Join-Path $PSScriptRoot 'engine_import.py') $Project --require-import @code --timeout 360 --wait 360
    $ok = $LASTEXITCODE -eq 0
    [Console]::Error.WriteLine("$line")
    $ok
}
function Resolve-RunSlots {
    param([string] $Repo, [string[]] $SlotNames)
    if ($SlotNames.Count -gt 0) { return @{ Names = @($SlotNames); SlotCount = $SlotNames.Count } }
    @{ Names = @(Get-RuntimeSlotNames); SlotCount = (Get-RuntimeSlotCount -Repo $Repo).Count }
}
function Invoke-RunnerExec {
    # -Exec: run any argv under the repo's checkout lock and one runtime slot, with its per-checkout test isolation.
    param([string[]] $Command, [string] $Repo, [string] $Label, [int] $TimeoutSec, [int] $HeartbeatSec,
          [string[]] $SlotNames, [string] $CheckoutLockName, [string] $RecordDir, [switch] $DryRun)
    if (-not $Command -or $Command.Count -eq 0) { [Console]::Error.WriteLine('engine_run.ps1 -Exec needs a command'); return 2 }
    $iso = Get-TestIsolation -Repo $Repo
    $argv = [System.Collections.Generic.List[string]]::new([string[]]$Command)
    $isTest = $argv.Count -ge 2 -and [IO.Path]::GetFileNameWithoutExtension($argv[0]) -ieq 'dotnet' -and $argv[1] -eq 'test'
    if ($isTest) {
        if (-not $argv.Contains('--')) { $argv.Add('--') }
        $argv.Add($iso.AppDataArg)
        # The test runsettings logs to TestResults/godot_test.log, and Godot segfaults at launch when that folder is missing.
        if (-not $DryRun) { $null = New-Item -ItemType Directory -Force -Path (Join-Path $Repo 'TestResults') }
    }
    # The pipe suffix isolates only under this project's forked gdUnit4.api; the fork's version marker comes
    # from the `*.pin.ps1` module beside this script (gotcha_runtime_suite_pipe_contention).
    $csproj = Join-Path $Repo '{{PROJECT_NAME}}.csproj'
    if (Test-Path -LiteralPath $csproj) {
        $m = [regex]::Match((Get-Content -LiteralPath $csproj -Raw), 'Include="gdUnit4\.api"\s+Version="([^"]+)"')
        $forkMarker = if (Get-Command Get-GdUnitForkMarker -ErrorAction SilentlyContinue) { [string](Get-GdUnitForkMarker) } else { '' }
        if ($forkMarker -and $m.Success -and $m.Groups[1].Value -notmatch [regex]::Escape($forkMarker)) {
            [Console]::Out.WriteLine("REFUSED stock gdUnit4.api $($m.Groups[1].Value) in ${csproj}: its test runs share one pipe, so it cannot run isolated")
            return 5
        }
    }
    if ($DryRun) {
        foreach ($x in $argv) { [Console]::Out.WriteLine($x) }
        [Console]::Out.WriteLine("GDUNIT4_PIPE_SUFFIX=$($iso.PipeSuffix)")
        [Console]::Out.WriteLine("TEST_APPDATA_ARG=$($iso.AppDataArg)")
        return 0
    }
    $slots = Resolve-RunSlots -Repo $Repo -SlotNames $SlotNames
    $names, $count = $slots.Names, $slots.SlotCount
    $timeoutMs = if ($TimeoutSec -le 0) { [int]::MaxValue } else { $TimeoutSec * 1000 }
    if (-not ('RunnerHeartbeat' -as [type])) {
        Add-Type -TypeDefinition @'
public static class RunnerHeartbeat {
    static System.Threading.Timer timer;
    public static void Start(string label, int periodMs) {
        var clock = System.Diagnostics.Stopwatch.StartNew();
        timer = new System.Threading.Timer(_ => System.Console.Out.WriteLine("WAIT " + label + " " + (int)clock.Elapsed.TotalSeconds + "s"),
                                           null, periodMs, periodMs);
    }
    public static void Stop() { if (timer != null) { timer.Dispose(); timer = null; } }
}
'@
    }
    $lease = $null
    try {
        # One wait for the whole run, so the waiter keeps its queue position; the timer only prints.
        [RunnerHeartbeat]::Start($Label, [Math]::Max(1, $HeartbeatSec) * 1000)
        try {
            $lease = Enter-RunLocks -Repo $Repo -Label $Label -Runtime -SlotCount $count -TimeoutMs $timeoutMs `
                        -SlotNames $names -CheckoutLockName $CheckoutLockName -RecordDir $RecordDir
        } finally { [RunnerHeartbeat]::Stop() }
        if (-not $lease.Acquired) {
            [Console]::Out.WriteLine("LOCK_TIMEOUT after ${TimeoutSec}s: $($lease.Blocker) is held by a test run, gate or another engine_run.")
            return 3
        }
        if ($isTest -and -not (Invoke-ProjectImport -Project $Repo)) { return 4 }
        New-Item -ItemType Directory -Force -Path $iso.AppData | Out-Null
        Add-DataCheckout -DataDir $iso.AppData -Repo $Repo
        [Console]::Out.WriteLine("SLOT=$(@($lease.Slots) -join ',')")
        [Console]::Out.WriteLine("PIPE_SUFFIX=$($iso.PipeSuffix)")
        [Console]::Out.WriteLine("USERDIR=$($iso.UserDir)")
        $env:GDUNIT4_PIPE_SUFFIX = $iso.PipeSuffix
        $env:TEST_APPDATA_ARG = $iso.AppDataArg
        if ($IsWindows) { $argv = [System.Collections.Generic.List[string]]::new([string[]] (@('python3', (Join-Path $PSScriptRoot 'hidden_display.py')) + $argv)) }
        $psi = [System.Diagnostics.ProcessStartInfo]::new($argv[0])
        foreach ($a in ($argv | Select-Object -Skip 1)) { $psi.ArgumentList.Add($a) }
        $psi.UseShellExecute = $false
        $psi.Environment[$iso.Key] = $iso.AppData
        $psi.Environment['USERDIR'] = $iso.UserDir
        $p = [System.Diagnostics.Process]::Start($psi)
        Set-RuntimeSlotRunner -Lease $lease -Process $p
        $p.WaitForExit()
        $code = $p.ExitCode
        if ($code -ne 0) {
            $kind = Get-OverlapSignatureKind -ExitCode $code -GodotLog (Join-Path $Repo 'TestResults\godot_test.log')
            if ($kind) {
                $line = "OVERLAP_SIGNATURE=$kind exit=$code slots=$(@($lease.Slots) -join ',')"
                if ((Register-OverlapSignature -Lease $lease -Repo $Repo -Label $Label -Line $line -RecordDir $RecordDir) -eq 'foreign') { [Console]::Out.WriteLine($line) }
            }
        }
        $status = '0x{0:X8}' -f $code
        if ($status.StartsWith('0xC')) {
            # Each fault NTSTATUS maps to the POSIX signal of its fault class, the code the bash engine path reports.
            $signal = @{ '0xC0000005' = 11; '0xC00000FD' = 11; '0xC000008C' = 11; '0xC0000006' = 7
                         '0xC000001D' = 4; '0xC0000096' = 4; '0xC0000094' = 8; '0xC0000095' = 8; '0xC000008E' = 8
                         '0xC000008F' = 8; '0xC0000090' = 8; '0xC0000091' = 8; '0xC0000093' = 8 }[$status]
            [Console]::Out.WriteLine("NATIVE_CRASH ntstatus=$status signal=$(if ($signal) { $signal } else { 'unmapped' })")
            if ($signal) { $code = 128 + $signal }
        }
        return $code
    }
    finally {
        Exit-RunLocks $lease
    }
}
if ($Exec) {
    exit (Invoke-RunnerExec -Command $EngineArgs -Repo $(if ($Repo) { [IO.Path]::GetFullPath($Repo) } else { $root }) `
            -Label $(if ($Label) { $Label } else { 'exec' }) -TimeoutSec $TimeoutSec -HeartbeatSec $HeartbeatSec `
            -SlotNames $SlotNames -CheckoutLockName $CheckoutLockName -RecordDir $RecordDir -DryRun:$DryRun)
}
if ($TimeoutSec -lt 0) { $TimeoutSec = 600 }
# The engine reads the project's own build output, so its lock is the `--path` project's, not the caller's.
$caller = (Get-Location).ProviderPath
$project = if (Test-Path -LiteralPath (Join-Path $caller 'project.godot')) { $caller } else { $root }
$ownImport = $false
for ($i = 0; $i -lt $EngineArgs.Count -and $EngineArgs[$i] -ne '--'; $i++) {
    if ($EngineArgs[$i] -eq '--path' -and $i + 1 -lt $EngineArgs.Count) { $project = [IO.Path]::GetFullPath($EngineArgs[$i + 1], $caller) }
    if ($EngineArgs[$i] -like '--path=*') { $project = [IO.Path]::GetFullPath($EngineArgs[$i].Substring(7), $caller) }
    if ($EngineArgs[$i] -in @('--import', '--editor', '-e', '--build-solutions', '--version', '--help')) { $ownImport = $true }
}
if ($Probe) {
    if ((Test-CheckoutLockFree -Repo $project -CheckoutLockName $CheckoutLockName) -and
        (Test-RuntimeSlotAvailable -Repo $project -SlotCount $SlotNames.Count -SlotNames $SlotNames)) { 'FREE'; exit 0 } else { 'HELD'; exit 3 }
}
if (-not $EngineArgs -or $EngineArgs.Count -eq 0) {
    'engine_run.ps1 needs engine arguments, e.g. --path . res://Scene.tscn'
    exit 2
}
$lease = $null
try {
    $slots = Resolve-RunSlots -Repo $project -SlotNames $SlotNames
    $names, $count = $slots.Names, $slots.SlotCount
    $lease = Enter-RunLocks -Repo $project -Label 'engine_run' -Runtime -SlotCount $count -TimeoutMs ([Math]::Max(0, $TimeoutSec) * 1000) `
                -SlotNames $names -CheckoutLockName $CheckoutLockName -RecordDir $RecordDir
    if (-not $lease.Acquired) {
        "LOCK_TIMEOUT after ${TimeoutSec}s: $($lease.Blocker) is held by a test run, gate or another engine_run."
        exit 3
    }
    # godot_bin.sh checks the import itself unless told it was just made: an argument, so only that child knows.
    $told = @()
    if (-not $ownImport -and (Test-Path -LiteralPath (Join-Path $project 'project.godot'))) {
        if (-not (Invoke-ProjectImport -Project $project -Launch)) { exit 4 }
        $told = @('--harness-imported')
    }
    $quote = { param([string] $a) '"' + $a + '"' }
    $shell = @(& $quote (Join-Path $root '.claude/scripts/godot_bin.sh')) + @($told + $EngineArgs | ForEach-Object { & $quote $_ })
    $bashExe = Get-GitBash
    $p = Start-Process -FilePath $bashExe -ArgumentList $shell -NoNewWindow -PassThru
    Set-RuntimeSlotRunner -Lease $lease -Process $p
    $p.WaitForExit()
    $code = $p.ExitCode
    if ($code -gt 255 -and ($code -band 0xFF) -eq 0) { $code = 128 + ($code -shr 8) }
    exit $code
}
finally {
    Exit-RunLocks $lease
}
