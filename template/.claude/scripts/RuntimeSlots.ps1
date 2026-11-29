#requires -Version 7
<#
.SYNOPSIS
  Single home for the test-run locks: the per-checkout lock, the machine's N runtime slots, the
  slot count, slot records, the orphan sweep, the probes, overlap detection, the own-pool overlap
  judgement, the overlap-signature classifier and the trigger log.

.LOCK MODEL
  Every run (runtime or Logic) takes its checkout lock ($script:CheckoutLockPrefix + Get-WorktreeId),
  so runs from one checkout serialize: they share .godot\mono\temp\bin\Debug\ and TestResults\.
  It then takes a local-work lane through tools/machine_slots.py, unless its parent loaned one.
  A gate coordinator (Enter-HeldCheckout) holds a local-work lane for its own build and import only, and
  Exit-HeldCheckoutLane returns it before its held children queue for lanes of their own.
  A runtime (Godot-spawning) run then takes runtime slots. There are $script:RuntimeSlotMax slot
  names. Slot 0 is the legacy machine-global name and slot 1 the legacy '-slot1' name, so an
  old-commit wrapper (which knows only those two) still excludes and is excluded on them.
    C>=2 WaitAny(slot C-1, ..., slot 0): holds one slot. WaitAny returns the smallest signaled
         index, so a run takes the highest free slot of 0..C-1 and leaves slot 0 to old commits.
    C=1  slots 0..max-1 in index order: holds every slot, so it excludes every other runtime run.
         Each held slot's record says 'waiting' until the last slot is held, then every record 'running'.
  The checkout lock always comes first and the slot order is fixed, so waits cannot cycle. An
  AbandonedMutexException is an acquisition: the waiter owns the mutex (.NET contract).
  Lowering the count mid-flight: runs already on a slot at or above the new count finish; new runs
  wait only on slots 0..C-1, and a C=1 run waits for all of them.

.COUNT
  min(committed default, <git-common-dir>\runtime-slots, caller ceiling). A default outside
  1..max gives 1. The override file can only lower the count: an integer in 1..max lowers it (a
  value at or above the default leaves it), anything else gives 1, and an unresolvable common dir
  gives 1. A ceiling of 0 means no ceiling; a ceiling above max clamps to max. Read at every
  acquisition and probe; no environment variable.
  Triggers and rollback: .claude/skills/testing/reference/running.md §Runtime slots and parallel dev.

.CONTRACT
  Functions return values on the output stream and print nothing. Each function runs under
  Set-StrictMode -Version Latest (set inside it, so a non-strict caller stays non-strict).
  Dot-sourced flat .ps1, like GodotProcess.ps1, which it dot-sources for Get-WorktreeId.

.HELD CHECKOUT
  A gate holds its checkout lock for its whole run (Enter-HeldCheckout ... Exit-HeldCheckout) and records itself in
  the checkout record checkout-<worktreeId>.json: holderPid, procStart, checkout, built, recompiled. Set-CheckoutStamp
  is the record's one stamp writer. A held child (Enter-RunLocks -HeldCheckout) takes a runtime slot only, and only
  while Get-HeldCheckoutDenials is empty: the holder is live, is the caller or its ancestor (Test-HeldByCaller),
  built is true, and recompiled is true unless the child is the pool's one -RecompilePass run.

.HOLDER RECORD
  Every taker of a checkout lock (Enter-RunLocks, TwinCheckout.ps1's Enter-TwinLock) also writes holder-<worktreeId>.json:
  holderPid, procStart, checkout, label, runtime (the call asked for a runtime slot), sessionId, acquiredAt. It exists so a gate that waits on the lock can name who
  holds it. It is separate from the checkout record, whose presence is the admission contract for held children. The write
  is best-effort and skipped when a live record already names the caller (re-entry on the same thread); a taker removes
  only a record it wrote, before it releases the mutex. Get-CheckoutHolder returns the record only while its process lives.

.LEASE HISTORY
  Every checkout-lock or runtime-slot lease (Enter-RunLocks, Enter-TwinLock) appends a take row when it holds and an end
  row when it lets go to <record dir>\leases.jsonl (Add-LeaseRow); a take that gives up writes only the end row.
  tools/lease_log.py owns the row fields and the `waits` query that reads them; nothing else reads them.
#>

. (Join-Path $PSScriptRoot 'GodotProcess.ps1')
. (Join-Path $PSScriptRoot 'CSharpSource.ps1')

# The one PowerShell rename onto a path a reader may hold (a slot, suite or cache record a watcher, peer session
# or editor reads). Windows refuses the move while a reader has the target open, and .NET does not retry, so
# this waits the reader out, as hooks/_hook_state.py `replace_path` does for Python. It lives here, not in a file
# of its own, because every caller already dot-sources this script and proofs copy fixed script lists.
# -WaitMs keeps a caller's deadline: a slot record is dropped after 500 ms, a suite record waits the full 10 s.
function Move-FileIntoPlace {
    param(
        [Parameter(Mandatory)] [string] $TempPath,
        [Parameter(Mandatory)] [string] $Path,
        [int] $WaitMs = 10000
    )
    $deadline = (Get-Date).AddMilliseconds($WaitMs)
    while ($true) {
        # bare-rename: this loop is the waited rename
        try { [System.IO.File]::Move($TempPath, $Path, $true); return }
        catch [System.IO.IOException], [System.UnauthorizedAccessException] {
            if ((Get-Date) -gt $deadline) { throw }
            Start-Sleep -Milliseconds 100
        }
    }
}

# A name count, not a capacity claim: the default below is the measured count; the measurement and its re-measure
# triggers: auto-memory/archive/gotcha_runtime_suite_pipe_contention.md (running.md §Runtime slots owns the rollback).
$script:RuntimeSlotMax = 8
$script:RuntimeSlotDefault = 6
$script:RuntimeSlotNamePrefix = 'Global\gdunit4-{{PROJECT_NAME}}-runlock'
$script:CheckoutLockPrefix = 'Global\gdunit4-runlock-'
$script:RuntimeSlotRecordRoot = ''     # '' = <Get-HarnessTempRoot>\harness-activity\runtime-slots
$script:RuntimeSlotOverrideFile = ''   # '' = <git-common-dir>\runtime-slots
$script:OverlapSignatureKinds = @('testhost-native-crash', 'executor-connect', 'run-aborted', 'cache-file-error')
$script:RecompileSnapshotReads = 0
# How long Add-RuntimeSlotTrigger waits, per wait, before it drops a diagnostics line so it never holds a gate.
# A proof raises it so a starved host cannot lose a line; production keeps the default.
$script:RuntimeSlotTriggerWaitMs = 2000
# A lock wait past this prints one LOCKWAIT line naming its stage, so a tailed run log never reads a lock queue as the
# phase line before it. An uncontended take ends within seconds (median 3 s over a drive's 270 runs), and the lane
# pool's own queued notice (machine_slots.NOTICE_AFTER) starts at 30 s, so both lock layers report a queue at one age.
$script:LockWaitNoticeMs = 30000

function Get-RuntimeSlotNames {
    Set-StrictMode -Version Latest
    @(0..($script:RuntimeSlotMax - 1) | ForEach-Object { if ($_ -eq 0) { $script:RuntimeSlotNamePrefix } else { "$($script:RuntimeSlotNamePrefix)-slot$_" } })
}

function Get-CheckoutLockName {
    param([string] $Repo)
    Set-StrictMode -Version Latest
    $script:CheckoutLockPrefix + (Get-WorktreeId $Repo)
}

# The record every checkout-lock taker writes (see .HOLDER RECORD).
function Get-CheckoutHolderName {
    param([string] $Repo)
    Set-StrictMode -Version Latest
    'holder-' + (Get-WorktreeId $Repo)
}

function Get-TestIsolation {
    # The per-checkout isolation every runtime test run takes (run_test_suite.ps1 and the shared runner): the
    # forked gdUnit4.api pipe suffix, and a user dir handed to testhost as an inline VSTest APPDATA with forward
    # slashes, because VSTest doubles a backslash and Godot's DirAccess rejects the result
    # (gotcha_vstest_inline_env_backslash_breaks_godot_diraccess).
    # -Tag (Get-RunTag) makes it a per-run isolation: suffix and user dir leaf become <worktreeId>-<tag>.
    # -Platform picks the variable Godot resolves its user dir from: APPDATA on Windows, XDG_DATA_HOME on Linux
    # (Key); UserDir is the project's user dir under that root.
    # The key and the user dir tail repeat engine_userdata.py's; test_RuntimeSlots.py pins them equal. This function owns the data root of test runs.
    param([Parameter(Mandatory)] [string] $Repo, [string] $Tag = '', [string] $Platform = (Get-HostPlatform))
    Set-StrictMode -Version Latest
    $id = Get-WorktreeId $Repo
    $leaf = if ($Tag) { "$id-$Tag" } else { $id }
    if ($leaf.Length -gt $PipeSuffixMax) {
        throw "pipe suffix '$leaf' is $($leaf.Length) chars, over the cap $PipeSuffixMax (worktreeId '$id' + '-' + tag '$Tag')"
    }
    $key = switch ($Platform) { 'windows' { 'APPDATA' } 'linux' { 'XDG_DATA_HOME' } default { throw "unsupported platform '$Platform'" } }
    $engineDir = if ($Platform -eq 'windows') { 'Godot' } else { 'godot' }
    $dir = Join-Path (Get-HarnessDataRoot -Platform $Platform) "{{PROJECT_NAME}}\test-appdata\$leaf"
    $fwd = $dir -replace '\\', '/'
    [pscustomobject]@{
        PipeSuffix = $leaf; AppData = $dir; Key = $key
        AppDataArg = "RunConfiguration.EnvironmentVariables.$key=$fwd"
        UserDir = "$fwd/$engineDir/app_userdata/{{PROJECT_NAME}}"
    }
}

function Get-RuntimeSlotRecordDir {
    param([string] $RecordDir = '')
    Set-StrictMode -Version Latest
    if ($RecordDir) { return $RecordDir }
    if ($script:RuntimeSlotRecordRoot) { return $script:RuntimeSlotRecordRoot }
    Join-Path (Get-HarnessTempRoot) 'harness-activity\runtime-slots'
}

# <git-common-dir>\runtime-slots, or $null when the common dir cannot be resolved.
function Get-RuntimeSlotOverridePath {
    param([string] $Repo)
    Set-StrictMode -Version Latest
    if ($script:RuntimeSlotOverrideFile) { return $script:RuntimeSlotOverrideFile }
    try {
        if (-not $Repo -or -not (Test-Path -LiteralPath $Repo -PathType Container)) { return $null }
        $out = @(& git -C $Repo rev-parse --git-common-dir 2>$null)
        if ($LASTEXITCODE -ne 0 -or $out.Count -eq 0 -or -not ([string]$out[0]).Trim()) { return $null }
        $dir = ([string]$out[0]).Trim()
        if (-not [System.IO.Path]::IsPathRooted($dir)) { $dir = Join-Path $Repo $dir }
        return (Join-Path ([System.IO.Path]::GetFullPath($dir)) 'runtime-slots')
    } catch { return $null }
}

function Get-RuntimeSlotCount {
    param([string] $Repo, [ValidateRange(0, [int]::MaxValue)] [int] $Ceiling = 0, [string] $OverridePath = '')
    Set-StrictMode -Version Latest
    $max = [int] $script:RuntimeSlotMax
    $count = [int] $script:RuntimeSlotDefault
    $source = 'default'
    $raw = $null
    if ($count -lt 1 -or $count -gt $max) { $count = 1 }
    $path = if ($OverridePath) { $OverridePath } else { Get-RuntimeSlotOverridePath -Repo $Repo }
    if (-not $path) {
        $count = 1; $source = 'override-unreadable'
    } elseif (Test-Path -LiteralPath $path -PathType Leaf) {
        try {
            $raw = [System.IO.File]::ReadAllText($path)
            $t = $raw.Trim()
            $v = 0
            if ($t -match '^[0-9]{1,9}$' -and ($v = [int] $t) -ge 1 -and $v -le $max) {
                if ($v -lt $count) { $count = $v; $source = 'override' }
            } else {
                $count = 1; $source = 'override-invalid'
            }
        } catch { $count = 1; $source = 'override-unreadable' }
    } elseif (Test-Path -LiteralPath $path) {
        $count = 1; $source = 'override-unreadable'
    }
    if ($Ceiling -gt 0 -and $Ceiling -lt $count) { $count = $Ceiling; $source = 'ceiling' }
    [pscustomobject]@{ Count = $count; Source = $source; Raw = $raw }
}

# ------------------------------------------------------------------ records and process identity
function Get-ProcStartUtc {
    param([System.Diagnostics.Process] $Process)
    Set-StrictMode -Version Latest
    $stamp = Get-ProcessStartStamp -ProcessId $Process.Id
    if ($stamp) { $stamp.ToString('o') } else { $null }
}

function ConvertTo-SlotUtc {
    param($Value)
    Set-StrictMode -Version Latest
    if ($null -eq $Value -or '' -eq $Value) { return $null }
    try {
        if ($Value -is [datetime]) { return $Value.ToUniversalTime() }
        return ([datetimeoffset]::Parse([string]$Value, [System.Globalization.CultureInfo]::InvariantCulture)).UtcDateTime
    } catch { return $null }
}

# Alive AND the same process that wrote the record (PID reuse guard).
function Test-SlotProcessLive {
    param($ProcessId, $StartUtc)
    Set-StrictMode -Version Latest
    try {
        $id = [int] $ProcessId
        if ($id -le 0) { return $false }
        $p = Get-Process -Id $id -ErrorAction SilentlyContinue
        if (-not $p) { return $false }
        $want = ConvertTo-SlotUtc $StartUtc
        if ($null -eq $want) { return $false }
        $live = Get-ProcessStartStamp -ProcessId $id
        if ($null -eq $live) { return $false }
        return ([math]::Abs(($live - $want).TotalSeconds) -le 2)
    } catch { return $false }
}

# Record names: slot-<n> for a runtime slot, checkout-<worktreeId> for a held checkout. A slot record carries a state;
# a checkout record does not. Per checkout, so gates in two checkouts never share one record.
function Get-CheckoutRecordName {
    param([string] $Repo)
    Set-StrictMode -Version Latest
    'checkout-' + (Get-WorktreeId $Repo)
}

# The record, or $null when absent, or the string 'unreadable' when present but not a record of its kind.
function Read-SlotRecord {
    param([string] $RecordDir, [Parameter(Mandatory)] [string] $Name)
    Set-StrictMode -Version Latest
    $path = Join-Path $RecordDir "$Name.json"
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        $rec = [System.IO.File]::ReadAllText($path) | ConvertFrom-Json
        if ($null -eq $rec -or -not $rec.PSObject.Properties['holderPid']) { return 'unreadable' }
        if ($Name -like 'slot-*' -and -not $rec.PSObject.Properties['state']) { return 'unreadable' }
        return $rec
    } catch { return 'unreadable' }
}

# Replaces the record atomically, retrying while a reader holds it. A write that still fails is dropped, or throws with
# -Required: a record a later check depends on must not report success unwritten.
function Write-SlotRecord {
    param([string] $RecordDir, [Parameter(Mandatory)] [string] $Name, $Record, [switch] $Required)
    Set-StrictMode -Version Latest
    $tmp = $null
    try {
        New-Item -ItemType Directory -Force -Path $RecordDir | Out-Null
        $path = Join-Path $RecordDir "$Name.json"
        $tmp = Join-Path $RecordDir ("$Name.$PID.$([guid]::NewGuid().ToString('N')).tmp")
        [System.IO.File]::WriteAllText($tmp, ($Record | ConvertTo-Json -Depth 4))
        Move-FileIntoPlace -TempPath $tmp -Path $path -WaitMs 500
    } catch {
        if ($tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
        if ($Required) { throw "Write-SlotRecord $Name failed: $($_.Exception.Message)" }
    }
}

# The holder record, or $null when absent, unreadable, or its process is gone (a leftover from a dead holder).
function Get-CheckoutHolder {
    param([Parameter(Mandatory)] [string] $Repo, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $rec = Read-SlotRecord -RecordDir (Get-RuntimeSlotRecordDir -RecordDir $RecordDir) -Name (Get-CheckoutHolderName -Repo $Repo)
    if ($null -eq $rec -or $rec -is [string]) { return $null }
    if (-not $rec.PSObject.Properties['procStart'] -or -not (Test-SlotProcessLive $rec.holderPid $rec.procStart)) { return $null }
    $rec
}

function Get-CallerSessionId {
    if ($env:CLAUDE_SESSION_ID) { $env:CLAUDE_SESSION_ID } elseif ($env:CLAUDE_CODE_SESSION_ID) { $env:CLAUDE_CODE_SESSION_ID } else { $null }
}

# Writes the caller's holder record unless a live one already names the caller. True only when this call wrote it.
function Write-CheckoutHolder {
    param([Parameter(Mandatory)] [string] $Repo, [string] $Label = '', [string] $RecordDir = '', [switch] $Runtime)
    Set-StrictMode -Version Latest
    try {
        $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
        $cur = Get-CheckoutHolder -Repo $Repo -RecordDir $dir
        if ($null -ne $cur -and [int] $cur.holderPid -eq $PID) { return $false }
        Write-SlotRecord -RecordDir $dir -Name (Get-CheckoutHolderName -Repo $Repo) -Record ([ordered]@{
            holderPid  = $PID
            procStart  = (Get-ProcStartUtc (Get-Process -Id $PID))
            checkout   = $Repo
            label      = $Label
            runtime    = [bool] $Runtime
            sessionId  = (Get-CallerSessionId)
            acquiredAt = (Get-Date).ToUniversalTime().ToString('o')
        })
        $now = Get-CheckoutHolder -Repo $Repo -RecordDir $dir
        return ($null -ne $now -and [int] $now.holderPid -eq $PID)
    } catch { return $false }
}

# Removes the holder record only when it names the caller. Never throws.
function Remove-CheckoutHolder {
    param([Parameter(Mandatory)] [string] $Repo, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    try {
        $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
        $name = Get-CheckoutHolderName -Repo $Repo
        $rec = Read-SlotRecord -RecordDir $dir -Name $name
        if ($null -ne $rec -and $rec -isnot [string] -and [int] $rec.holderPid -eq $PID) {
            Remove-Item -LiteralPath (Join-Path $dir "$name.json") -Force -ErrorAction SilentlyContinue
        }
    } catch { }
}

# The worktree ids of the other checkouts with a live runtime call in flight on this record dir: a live holder record
# whose taker asked for a runtime slot (waiting for one or running), or a live slot record not yet released. A fact
# the takers write about their own call; an older record with no `runtime` field counts as none (the pool keeps its
# full width, the pre-share behaviour).
function Get-RuntimeCallers {
    param([Parameter(Mandatory)] [string] $Repo, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) { return @() }
    $own = Get-WorktreeId $Repo
    $ids = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($f in @(Get-ChildItem -LiteralPath $dir -Filter '*.json' -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'holder-*' -or $_.Name -like 'slot-*' })) {
        $rec = Read-SlotRecord -RecordDir $dir -Name $f.BaseName
        if ($null -eq $rec -or $rec -is [string] -or -not $rec.PSObject.Properties['procStart'] -or -not $rec.PSObject.Properties['checkout']) { continue }
        $demands = if ($f.Name -like 'slot-*') { -not $rec.PSObject.Properties['releasedAt'] -or $null -eq $rec.releasedAt }
                   else { $rec.PSObject.Properties['runtime'] -and $rec.runtime -eq $true }
        if (-not $demands -or -not (Test-SlotProcessLive $rec.holderPid $rec.procStart)) { continue }
        $id = Get-WorktreeId ([string] $rec.checkout)
        if ($id -ne $own) { [void] $ids.Add($id) }
    }
    @($ids)
}

function New-SlotRecord {
    param($Lease, [string] $State, $AcquiredAt, [ValidateSet('slot', 'checkout')] [string] $Kind = 'slot')
    Set-StrictMode -Version Latest
    if ($Kind -eq 'checkout') {
        return [ordered]@{
            holderPid  = $PID
            procStart  = $Lease.ProcStart
            checkout   = $Lease.Repo
            label      = $Lease.Label
            acquiredAt = $AcquiredAt
            built      = $false
            recompiled = $false
        }
    }
    [ordered]@{
        holderPid   = $PID
        procStart   = $Lease.ProcStart
        checkout    = $Lease.Repo
        label       = $Lease.Label
        state       = $State
        acquiredAt  = $AcquiredAt
        releasedAt  = $null
        runnerPid   = $null
        runnerStart = $null
    }
}

function Read-RecompileSnapshotCache {
    param([string] $Path)
    Set-StrictMode -Version Latest
    $files = @{}
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $files }
        $cache = [IO.File]::ReadAllText($Path) | ConvertFrom-Json
        if ($cache.schema -ne 1) { return @{} }
        foreach ($property in $cache.files.PSObject.Properties) {
            $value = $property.Value
            if ($value.entry -isnot [string] -or $null -eq $value.length -or $null -eq $value.ticks) { return @{} }
            $files[$property.Name] = @{ length = [long] $value.length; ticks = [long] $value.ticks; entry = $value.entry }
        }
    } catch { return @{} }
    $files
}

function Write-RecompileSnapshotCache {
    param([string] $Path, [hashtable] $Files)
    Set-StrictMode -Version Latest
    $temp = "$Path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path)) | Out-Null
        [IO.File]::WriteAllText($temp, ([ordered] @{ schema = 1; files = $Files } | ConvertTo-Json -Depth 5 -Compress))
        Move-FileIntoPlace -TempPath $temp -Path $Path
    } catch {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
}

# The persistent editor-pass stamp is separate from the live gate record, which is removed at release.
function Get-RecompileSnapshot {
    param([Parameter(Mandatory)] [string] $Repo)
    Set-StrictMode -Version Latest
    $root = [IO.Path]::GetFullPath($Repo).TrimEnd('\', '/')
    $cachePath = Join-Path $root '.godot/recompile_snapshot_cache.json'
    $paths = [Collections.Generic.List[IO.FileInfo]]::new()
    $pending = [Collections.Generic.Stack[IO.DirectoryInfo]]::new()
    $pending.Push([IO.DirectoryInfo]::new($root))
    while ($pending.Count -gt 0) {
        $dir = $pending.Pop()
        foreach ($child in $dir.EnumerateFileSystemInfos()) {
            if ($child -is [IO.DirectoryInfo]) {
                if ($child.Name -in @('.git', '.godot', '.claude', 'bin', 'obj', 'TestResults')) { continue }
                if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "recompile snapshot cannot follow linked directory $($child.FullName)" }
                $pending.Push($child)
            } elseif ($child.Extension.ToLowerInvariant() -in @('.cs', '.gd', '.tscn', '.tres', '.import')) {
                $paths.Add($child)
            }
        }
    }
    $cs = [Collections.Generic.List[string]]::new()
    $globals = [Collections.Generic.List[string]]::new()
    $names = [Collections.Generic.List[string]]::new()
    $resources = [Collections.Generic.List[string]]::new()
    $hash = { param([string] $text) [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($text))) }
    $cache = Read-RecompileSnapshotCache -Path $cachePath
    $fresh = @{}
    $dirty = $false
    foreach ($info in @($paths | Sort-Object { $_.FullName })) {
        $file = $info.FullName
        $relative = [IO.Path]::GetRelativePath($root, $file) -replace '\\', '/'
        $ext = $info.Extension.ToLowerInvariant()
        if ($ext -eq '.cs') { $cs.Add($relative) }
        # Length and write time come from the directory listing, taken before the read: an edit during the read leaves a stale key, which the next call recomputes.
        $length = $info.Length
        $ticks = $info.LastWriteTimeUtc.Ticks
        if ($cache.ContainsKey($relative) -and $cache[$relative].length -eq $length -and $cache[$relative].ticks -eq $ticks) {
            $entry = $cache[$relative].entry
        } else {
            $dirty = $true
            $script:RecompileSnapshotReads++
            $entry = 'none'
            if ($ext -eq '.cs') {
                $code = Remove-CSharpLiterals -Text ([IO.File]::ReadAllText($file))
                $declarations = @([regex]::Matches($code, '(?s)(?:\[[^\]]*\]\s*)+(?:(?:public|internal|private|protected|abstract|sealed|partial|static|new|file)\s+)*class\s+[^\{;]+') |
                    Where-Object { $_.Value -match '\b(?:Godot\s*\.\s*)?GlobalClass(?:Attribute)?\b' } | ForEach-Object { $_.Value -replace '\s+', ' ' })
                if ($declarations.Count -gt 0) {
                    $namespaces = @([regex]::Matches($code, '\bnamespace\s+[\w.]+') | ForEach-Object { $_.Value -replace '\s+', ' ' })
                    $entry = "$relative=$(& $hash (($namespaces + $declarations) -join "`n"))"
                } elseif ($code -match '\bGlobalClass(?:Attribute)?\b') {
                    # Unrecognized declaration syntax cannot safely be reduced to a class header.
                    $entry = "$relative=$(& $hash $code)"
                }
            } elseif ($ext -eq '.gd') {
                $declarations = @([regex]::Matches([IO.File]::ReadAllText($file), '(?m)^\s*class_name\s+[^\r\n#]+') | ForEach-Object { ($_.Value -replace '\s+', ' ').Trim() })
                if ($declarations.Count -gt 0) { $entry = "$relative=$(& $hash ($declarations -join "`n"))" }
            } else {
                $entry = "$relative=$([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([IO.File]::ReadAllBytes($file))))"
            }
        }
        $fresh[$relative] = @{ length = $length; ticks = $ticks; entry = $entry }
        if ($entry -eq 'none') { continue }
        if ($ext -eq '.cs') { $globals.Add($entry) } elseif ($ext -eq '.gd') { $names.Add($entry) } else { $resources.Add($entry) }
    }
    if ($dirty -or $cache.Count -ne $fresh.Count) { Write-RecompileSnapshotCache -Path $cachePath -Files $fresh }
    [pscustomobject] @{ CsPaths = @($cs.ToArray()); GlobalClasses = @($globals.ToArray()); ClassNames = @($names.ToArray()); Resources = @($resources.ToArray()) }
}

function Get-RecompileDecision {
    param([Parameter(Mandatory)] [string] $Repo, [switch] $Force)
    Set-StrictMode -Version Latest
    $decision = [pscustomobject] @{ Skip = $false; Reason = 'stamp-unreadable'; Snapshot = $null }
    try { $decision.Snapshot = Get-RecompileSnapshot -Repo $Repo }
    catch { $decision.Reason = 'inputs-unreadable'; return $decision }
    if ($Force) { $decision.Reason = 'forced'; return $decision }
    if (-not (Test-GdUnitRecompileSkipSupport -Repo $Repo)) {
        $decision.Reason = 'pin-without-skip-support'; return $decision
    }
    $path = Join-Path $Repo '.godot/gdunit4-recompiled.json'
    try {
        if (-not (Test-Path -LiteralPath $path)) { $decision.Reason = 'stamp-missing'; return $decision }
        $stamp = [IO.File]::ReadAllText($path) | ConvertFrom-Json
        if ($stamp.schema -ne 1 -or -not (ConvertTo-SlotUtc $stamp.completedUtc)) { return $decision }
        $root = [IO.Path]::GetFullPath($Repo).TrimEnd('\', '/')
        if ($stamp.checkout -ne $root) { $decision.Reason = 'stamp-foreign'; return $decision }
        foreach ($field in @('CsPaths', 'GlobalClasses', 'ClassNames', 'Resources')) {
            if (-not $stamp.snapshot.PSObject.Properties[$field] -or $null -eq $stamp.snapshot.$field -or
                $stamp.snapshot.$field -isnot [array] -or @($stamp.snapshot.$field | Where-Object { $_ -isnot [string] }).Count -gt 0) { return $decision }
        }
        $reasons = @{ CsPaths = 'cs-paths-changed'; GlobalClasses = 'globalclass-declarations-changed'; ClassNames = 'class-name-declarations-changed'; Resources = 'resources-changed' }
        foreach ($field in @('CsPaths', 'GlobalClasses', 'ClassNames', 'Resources')) {
            if (($stamp.snapshot.$field | ConvertTo-Json -Compress) -cne ($decision.Snapshot.$field | ConvertTo-Json -Compress)) {
                $decision.Reason = $reasons[$field]; return $decision
            }
        }
        $decision.Skip = $true; $decision.Reason = 'unchanged'
    } catch { $decision.Reason = 'stamp-unreadable' }
    $decision
}

function Set-RecompileStamp {
    param([Parameter(Mandatory)] [string] $Repo, $Snapshot, [string] $Trx)
    Set-StrictMode -Version Latest
    try {
        if ($null -eq $Snapshot -or -not $Trx -or -not (Test-Path -LiteralPath $Trx)) { return }
        [xml] $xml = [IO.File]::ReadAllText($Trx)
        $summary = $xml.SelectSingleNode("/*[local-name()='TestRun']/*[local-name()='ResultSummary']")
        $stdout = $summary.SelectSingleNode("./*[local-name()='Output']/*[local-name()='StdOut']")
        $counters = $summary.SelectSingleNode("./*[local-name()='Counters']")
        if (-not $stdout -or -not $counters -or [int] $counters.executed -lt 1 -or
            $stdout.InnerText -notmatch 'Rebuilding Godot Project ends with exit code:\s*0\b' -or
            $stdout.InnerText -match 'Skipping Godot project recompile|Rebuilding Godot Project fails|Godot compilation TIMEOUT') { return }
        $current = Get-RecompileSnapshot -Repo $Repo
        if (($Snapshot | ConvertTo-Json -Compress) -cne ($current | ConvertTo-Json -Compress)) { return }
        Write-SlotRecord -RecordDir (Join-Path $Repo '.godot') -Name 'gdunit4-recompiled' -Record ([ordered] @{
            schema = 1
            checkout = [IO.Path]::GetFullPath($Repo).TrimEnd('\', '/')
            completedUtc = (Get-Date).ToUniversalTime().ToString('o')
            snapshot = $Snapshot
        })
    } catch { }
}

# The wrapper's recompile decision: Skip, the RECOMPILE= line it prints, and the Decision whose Snapshot a completed
# pass stamps. A held child never reads the stamp; it keeps the holder's record (-HeldRecompiled) unless forced.
function Resolve-RunRecompile {
    param([Parameter(Mandatory)] [string] $Repo, [switch] $Held, [switch] $HeldRecompiled, [switch] $Force, [switch] $RecompilePass)
    Set-StrictMode -Version Latest
    $decision = $null
    if (-not $Held) {
        $decision = Get-RecompileDecision -Repo $Repo -Force:$Force
        $skip = [bool] $decision.Skip
        $reason = $decision.Reason
    } else {
        $skip = [bool] $HeldRecompiled -and -not $Force
        if (-not $skip) {
            try { $decision = [pscustomobject] @{ Snapshot = Get-RecompileSnapshot -Repo $Repo } } catch { }
        }
        $reason = if ($RecompilePass) { 'gate-sanity' } elseif ($Force) { 'forced' } else { 'held-recompiled' }
    }
    [pscustomobject] @{ Skip = $skip; Decision = $decision; Line = "RECOMPILE=$(if ($skip) { 'SKIP' } else { 'RUN' }) reason=$reason" }
}

function Save-RecompilePassStamp {
    param([Parameter(Mandatory)] [string] $Repo, $Decision, [switch] $SkipRecompile, [switch] $SilentSkip, [string] $Trx)
    Set-StrictMode -Version Latest
    if ($Decision -and -not $SkipRecompile -and -not $SilentSkip) {
        Set-RecompileStamp -Repo $Repo -Snapshot $Decision.Snapshot -Trx $Trx
    }
}

# ------------------------------------------------------------------ held checkout
# The caller's pid, then its ancestors (Get-ParentChain's PID-reuse guard), 12 hops as Get-OwnerRoot walks.
function Get-CallerChain {
    param([hashtable] $Map)
    Set-StrictMode -Version Latest
    if (-not $Map) { $Map = Get-ProcSnapshot }
    $self = $Map[[int]$PID]
    if ($null -eq $self) { return , [int[]] @($PID) }
    return , [int[]] (@($PID) + @(Get-ParentChain -Proc $self -Map $Map -MaxHops 12 | ForEach-Object { [int] $_.ProcessId }))
}

# True when the record's holder is live (the process that wrote it) and is the caller or one of its ancestors.
function Test-HeldByCaller {
    param($Record, [hashtable] $Map)
    Set-StrictMode -Version Latest
    if ($null -eq $Record -or $Record -is [string]) { return $false }
    if (-not (Test-SlotProcessLive $Record.holderPid $Record.procStart)) { return $false }
    $holder = [int] $Record.holderPid
    if ($holder -eq $PID) { return $true }
    if (-not $Map) { $Map = Get-ProcSnapshot }
    $self = $Map[[int]$PID]
    if ($null -eq $self) { return $false }
    Test-ChainReachesPid -Proc $self -Map $Map -RootPid $holder -MaxHops 12
}

# A process snapshot that contains the caller. A transient CIM failure returns a map without it, which would read as a
# broken ancestry; such a map is retaken. Returns the last map when every try lacks the caller.
function Get-CallerSnapshot {
    param([hashtable] $Map, [int] $Tries = 3, [int] $DelayMs = 250)
    Set-StrictMode -Version Latest
    for ($i = 0; $i -lt $Tries; $i++) {
        if ($null -ne $Map -and $Map.ContainsKey([int]$PID)) { return $Map }
        if ($i -gt 0) { Start-Sleep -Milliseconds $DelayMs }
        $Map = Get-ProcSnapshot
    }
    if ($null -eq $Map) { return @{} }
    $Map
}

# Every unmet held-mode rule in a fixed order; empty when a held child may run. The one predicate behind the wrapper's
# pre-check and Enter-RunLocks -HeldCheckout.
function Get-HeldCheckoutDenials {
    param([string] $Repo, [string] $RecordDir = '', [switch] $RecompilePass, [hashtable] $Map)
    Set-StrictMode -Version Latest
    $rec = Read-SlotRecord -RecordDir (Get-RuntimeSlotRecordDir -RecordDir $RecordDir) -Name (Get-CheckoutRecordName -Repo $Repo)
    if ($null -eq $rec -or $rec -is [string]) { return 'no-checkout-record' }
    $out = [System.Collections.Generic.List[string]]::new()
    if (-not (Test-SlotProcessLive $rec.holderPid $rec.procStart)) { $out.Add('holder-dead') }
    elseif ([int] $rec.holderPid -ne $PID -and -not ($Map = Get-CallerSnapshot -Map $Map).ContainsKey([int]$PID)) { $out.Add('snapshot-failed') }
    elseif (-not (Test-HeldByCaller -Record $rec -Map $Map)) { $out.Add('holder-not-ancestor') }
    if (-not ($rec.PSObject.Properties['built'] -and $rec.built -eq $true)) { $out.Add('not-built') }
    if (-not $RecompilePass -and -not ($rec.PSObject.Properties['recompiled'] -and $rec.recompiled -eq $true)) { $out.Add('not-recompiled') }
    $out.ToArray()
}

# One line for a refused held child: the holder, the caller's chain and every unmet rule.
function Format-HeldCheckoutDenial {
    param([string] $Repo, [string] $RecordDir = '', [string[]] $Denials, [hashtable] $Map)
    Set-StrictMode -Version Latest
    if (-not $Map) { $Map = Get-ProcSnapshot }
    $rec = Read-SlotRecord -RecordDir (Get-RuntimeSlotRecordDir -RecordDir $RecordDir) -Name (Get-CheckoutRecordName -Repo $Repo)
    $holder = if ($null -ne $rec -and $rec -isnot [string]) { [string] $rec.holderPid } else { 'none' }
    "held checkout refused: checkout=$Repo holder=$holder chain=$((Get-CallerChain -Map $Map) -join '<') unmet=$($Denials -join ',')"
}

# The gate's one entry to a held checkout: the checkout lock through Enter-RunLocks (its wait, abandoned flag and
# fenced cleanup), then a fresh record with built and recompiled false over any leftover, then one sweep.
function Enter-HeldCheckout {
    param([string] $Repo, [string] $Label = 'gate', [int] $TimeoutMs = 600000, [string] $CheckoutLockName = '', [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $lease = Enter-RunLocks -Repo $Repo -Label $Label -TimeoutMs $TimeoutMs -CheckoutLockName $CheckoutLockName -RecordDir $RecordDir
    if (-not $lease.Acquired) { return $lease }
    try {
        Write-SlotRecord -RecordDir $lease.RecordDir -Name (Get-CheckoutRecordName -Repo $Repo) -Required `
            -Record (New-SlotRecord -Lease $lease -Kind checkout -AcquiredAt $lease.AcquiredAt)
    } catch { Exit-RunLocks -Lease $lease; throw }
    $lease.Reaped = [int[]] @(Invoke-RuntimeSlotSweep -RecordDir $lease.RecordDir)
    $lease
}

# Returns a held checkout's local-work lane and keeps its checkout lock. The gate calls it before it launches held
# children, each of which takes a lane of its own: a coordinator that keeps a lane while its children queue deadlocks
# against a whole-machine take, which collects every other lane and waits for the coordinator's, while the children
# wait behind it until their lock-wait expires. Idempotent; $null and a lease without a lane pass through.
function Exit-HeldCheckoutLane {
    param($Lease)
    Set-StrictMode -Version Latest
    if ($null -eq $Lease -or -not $Lease.PSObject.Properties['MachineWork']) { return }
    Exit-MachineWorkLease $Lease.MachineWork
    $Lease.MachineWork = $null
}

function Set-CheckoutStamp {
    param([string] $Repo, [Parameter(Mandatory)] [ValidateSet('built', 'recompiled')] [string] $Name, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
    $recName = Get-CheckoutRecordName -Repo $Repo
    $rec = Read-SlotRecord -RecordDir $dir -Name $recName
    if (-not (Test-HeldByCaller -Record $rec)) { throw "Set-CheckoutStamp $Name refused: the caller (pid $PID) does not hold checkout $Repo" }
    $out = [ordered]@{}
    foreach ($p in $rec.PSObject.Properties) { $out[$p.Name] = $p.Value }
    $out[$Name] = $true
    Write-SlotRecord -RecordDir $dir -Name $recName -Record $out -Required
}

# Sweeps once, removes the record and releases the checkout lock. A caller whose record is gone or not its own leaves
# the record alone and throws, but still releases the locks its lease holds: only the acquiring thread can.
function Exit-HeldCheckout {
    param($Lease)
    Set-StrictMode -Version Latest
    if ($null -eq $Lease) { return }
    $dir = Get-RuntimeSlotRecordDir -RecordDir $Lease.RecordDir
    $recName = Get-CheckoutRecordName -Repo $Lease.Repo
    $rec = Read-SlotRecord -RecordDir $dir -Name $recName
    if (-not (Test-HeldByCaller -Record $rec)) {
        Exit-RunLocks -Lease $Lease
        throw "Exit-HeldCheckout refused: the caller (pid $PID) does not hold checkout $($Lease.Repo)"
    }
    try { [void] @(Invoke-RuntimeSlotSweep -RecordDir $dir) } catch { }
    try { Remove-Item -LiteralPath (Join-Path $dir "$recName.json") -Force -ErrorAction SilentlyContinue } catch { }
    Exit-RunLocks -Lease $Lease
}

# ------------------------------------------------------------------ sweep
# Kills the orphaned test tree of every slot record whose holder died without releasing. Never
# writes a record: a sweep racing a fresh holder must not overwrite that holder's record.
function Invoke-RuntimeSlotSweep {
    param([string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
    $killed = [System.Collections.Generic.List[int]]::new()
    foreach ($slot in 0..($script:RuntimeSlotMax - 1)) {
        try {
            $rec = Read-SlotRecord -RecordDir $dir -Name "slot-$slot"
            if ($null -eq $rec -or $rec -is [string]) { continue }
            if ($null -ne $rec.releasedAt) { continue }
            if (Test-SlotProcessLive $rec.holderPid $rec.procStart) { continue }
            if ($null -eq $rec.runnerPid) { continue }
            if (-not (Test-SlotProcessLive $rec.runnerPid $rec.runnerStart)) { continue }
            Stop-ProcessTree -ProcessId ([int]$rec.runnerPid)
            $killed.Add([int]$rec.runnerPid)
        } catch { }
    }
    $killed.ToArray()
}

# ------------------------------------------------------------------ lease history (.LEASE HISTORY)
# tools/lease_log.py CAP_BYTES and KEEP_ROWS: a file past the cap keeps its newest rows before the next one.
$script:LeaseLogCapBytes = 4000000
$script:LeaseLogKeepRows = 6000

function Get-LeaseStamp {
    (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", [System.Globalization.CultureInfo]::InvariantCulture)
}

# A lease's take row before its waits: the caller fills wait, got and at.
function New-LeaseRow {
    param([ValidateSet('run', 'twin')] [string] $Kind, [string] $Repo, [string] $Label, [string] $CheckoutLock,
          [System.Collections.IDictionary] $Ask)
    Set-StrictMode -Version Latest
    [ordered]@{
        v = 1; event = 'take'; id = [guid]::NewGuid().ToString('N').Substring(0, 12); pool = 'runtime'; kind = $Kind
        pid = $PID; label = $Label; checkout = $Repo; checkoutLock = $(if ($CheckoutLock) { $CheckoutLock } else { $null })
        sessionId = (Get-CallerSessionId); start = (Get-LeaseStamp); at = $null; ask = $Ask
        wait = [ordered]@{ checkout = 0.0; lane = 0.0; runtime = 0.0 }; got = [ordered]@{ slots = @() }
    }
}

# Appends one row through one handle that shuts out other writers (FileShare.Read), trimming a file past the cap to its
# newest rows first. Best-effort: a row that cannot open the file within 500 ms is dropped, so the history never holds a lease.
function Add-LeaseRow {
    param([string] $RecordDir = '', [Parameter(Mandatory)] [System.Collections.IDictionary] $Row)
    Set-StrictMode -Version Latest
    try {
        $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $path = Join-Path $dir 'leases.jsonl'
        $utf8 = [System.Text.UTF8Encoding]::new($false)
        $bytes = $utf8.GetBytes(($Row | ConvertTo-Json -Compress -Depth 5) + "`n")
        $deadline = [DateTime]::UtcNow.AddMilliseconds(500)
        while ($true) {
            try { $fs = [System.IO.FileStream]::new($path, 'OpenOrCreate', 'ReadWrite', 'Read'); break }
            catch [System.IO.IOException] {
                if ([DateTime]::UtcNow -gt $deadline) { return }
                Start-Sleep -Milliseconds 20
            }
        }
        try {
            if ($fs.Length -gt $script:LeaseLogCapBytes) {
                $reader = [System.IO.StreamReader]::new($fs, $utf8, $false, 65536, $true)
                $lines = @($reader.ReadToEnd() -split "`n" | Where-Object { $_ })
                $reader.Dispose()
                $tail = $utf8.GetBytes((@($lines | Select-Object -Last $script:LeaseLogKeepRows) -join "`n") + "`n")
                $fs.SetLength(0); $fs.Write($tail, 0, $tail.Length)
            }
            [void] $fs.Seek(0, 'End'); $fs.Write($bytes, 0, $bytes.Length)
        } finally { $fs.Dispose() }
    } catch { }
}

# Turns $Row into its end row in place and writes it, once.
function Complete-LeaseRow {
    param([string] $RecordDir = '', [System.Collections.IDictionary] $Row, [Parameter(Mandatory)] [string] $Ended)
    Set-StrictMode -Version Latest
    if ($null -eq $Row -or $Row.event -eq 'end') { return }
    $Row.event = 'end'; $Row.at = Get-LeaseStamp; $Row.ended = $Ended
    Add-LeaseRow -RecordDir $RecordDir -Row $Row
}

# ------------------------------------------------------------------ lock objects
# A run lock is a named object with WaitOne(ms) -> bool, ReleaseMutex() and Dispose(), and a wait that finishes through a
# dead owner throws AbandonedMutexException after granting the lock. Windows uses a kernel mutex. A Linux .NET named
# mutex is not released when its owner is killed while another process has the name open, so Linux uses an OS file lock
# (flock through FileShare.None), which the kernel drops with its process. The file keeps the owner's pid until a clean
# release truncates it, so a non-empty file at acquisition is a dead owner.
$script:HarnessFileLockSource = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading;

public sealed class HarnessFileLock : IDisposable
{
    private sealed class Held { public FileStream Stream; public int Count; public int Owner; }
    private static readonly object Gate = new object();
    private static readonly Dictionary<string, Held> Entries = new Dictionary<string, Held>();
    private readonly string _path;

    public HarnessFileLock(string path) { _path = path; }

    public bool WaitOne(int timeoutMs)
    {
        int me = Thread.CurrentThread.ManagedThreadId;
        long deadline = timeoutMs < 0 ? long.MaxValue : Environment.TickCount64 + timeoutMs;
        while (true)
        {
            lock (Gate)
            {
                Held h;
                if (Entries.TryGetValue(_path, out h))
                {
                    if (h.Owner == me) { h.Count++; return true; }
                }
                else
                {
                    FileStream fs = TryOpen();
                    if (fs != null)
                    {
                        bool deadOwner = fs.Length > 0;
                        Entries[_path] = new Held { Stream = fs, Count = 1, Owner = me };
                        byte[] pid = Encoding.ASCII.GetBytes(Environment.ProcessId.ToString());
                        fs.SetLength(0);
                        fs.Write(pid, 0, pid.Length);
                        fs.Flush(true);
                        if (deadOwner) { throw new AbandonedMutexException(); }
                        return true;
                    }
                }
            }
            if (Environment.TickCount64 >= deadline) { return false; }
            Thread.Sleep(10);
        }
    }

    public void ReleaseMutex()
    {
        int me = Thread.CurrentThread.ManagedThreadId;
        lock (Gate)
        {
            Held h;
            if (!Entries.TryGetValue(_path, out h) || h.Owner != me)
            {
                throw new ApplicationException("Object synchronization method was called from an unsynchronized block of code.");
            }
            if (--h.Count > 0) { return; }
            h.Stream.SetLength(0);
            h.Stream.Dispose();
            Entries.Remove(_path);
        }
    }

    public void Dispose() { }

    private FileStream TryOpen()
    {
        Directory.CreateDirectory(Path.GetDirectoryName(_path));
        try { return new FileStream(_path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None, 1); }
        catch (IOException e) when (!(e is DirectoryNotFoundException) && !(e is PathTooLongException) && !(e is DriveNotFoundException)) { return null; }
    }
}
'@

# -Backend auto takes the host's kind; 'file' forces the file lock so a Windows proof can drive it.
# Compiles the file-lock type once per process: seconds on a loaded host.
function Import-HarnessFileLock {
    if (-not ('HarnessFileLock' -as [type])) { Add-Type -TypeDefinition $script:HarnessFileLockSource }
}

function New-RunLock {
    param([Parameter(Mandatory)] [string] $Name, [ValidateSet('auto', 'mutex', 'file')] [string] $Backend = 'auto')
    Set-StrictMode -Version Latest
    if ($Backend -eq 'auto') { $Backend = if ((Get-HostPlatform) -eq 'linux') { 'file' } else { 'mutex' } }
    if ($Backend -eq 'mutex') { return , [System.Threading.Mutex]::new($false, $Name) }
    Import-HarnessFileLock
    $dir = Join-Path (Get-HarnessTempRoot) 'harness-runlocks'
    , [HarnessFileLock]::new((Join-Path $dir ($Name -replace '[\\/:*?"<>|]', '_')))
}

# ------------------------------------------------------------------ waits
# One wait for every lock: WaitAny over the given handles. Returns the signaled index (-1 on
# timeout) and whether the wait completed through an abandoned mutex, which still grants it.
# Linux refuses a WaitAny over named mutexes ("wait operations on multiple wait handles including a named
# synchronization primitive are not supported"), so it polls each handle with WaitOne(0) in index order,
# which is the order WaitAny grants a tie in. A handle that is not a WaitHandle (the file lock New-RunLock hands out
# on Linux, or with -Backend file) takes the same polling path on any host.
function Wait-RunLock {
    param([object[]] $Handles, [int] $TimeoutMs)
    Set-StrictMode -Version Latest
    if ((Get-HostPlatform) -eq 'linux' -or ($Handles.Count -gt 0 -and $Handles[0] -isnot [System.Threading.WaitHandle])) {
        $clock = [System.Diagnostics.Stopwatch]::StartNew()
        while ($true) {
            for ($i = 0; $i -lt $Handles.Count; $i++) {
                try { if ($Handles[$i].WaitOne(0)) { return [pscustomobject]@{ Index = $i; Abandoned = $false } } }
                catch [System.Threading.AbandonedMutexException] { return [pscustomobject]@{ Index = $i; Abandoned = $true } }
            }
            $left = [math]::Max(0, $TimeoutMs) - $clock.ElapsedMilliseconds
            if ($left -le 0) { return [pscustomobject]@{ Index = -1; Abandoned = $false } }
            Start-Sleep -Milliseconds ([math]::Min(50, $left))
        }
    }
    try {
        $i = [System.Threading.WaitHandle]::WaitAny([System.Threading.WaitHandle[]]$Handles, [math]::Max(0, $TimeoutMs))
        if ($i -eq [System.Threading.WaitHandle]::WaitTimeout) { return [pscustomobject]@{ Index = -1; Abandoned = $false } }
        return [pscustomobject]@{ Index = $i; Abandoned = $false }
    } catch {
        $ex = $_.Exception
        while ($ex -and -not ($ex -is [System.Threading.AbandonedMutexException])) { $ex = $ex.InnerException }
        if (-not $ex) { throw }
        return [pscustomobject]@{ Index = $ex.MutexIndex; Abandoned = $true }
    }
}

# True when the given slot is busy with a run that counts: held by someone, unless its record
# is a live holder parked in state=waiting (a C=1 run that has started no Godot).
function Test-OtherSlotBusy {
    param($Lease, [int] $Slot)
    Set-StrictMode -Version Latest
    $m = $null
    try {
        $m = New-RunLock $Lease.SlotNames[$Slot]
        $r = Wait-RunLock -Handles @($m) -TimeoutMs 0
        if ($r.Index -ge 0) { $m.ReleaseMutex(); return $false }
    } catch { return $true } finally { if ($m) { $m.Dispose() } }
    $rec = Read-SlotRecord -RecordDir $Lease.RecordDir -Name "slot-$Slot"
    if ($null -ne $rec -and $rec -isnot [string] -and $rec.state -eq 'waiting' -and
        (Test-SlotProcessLive $rec.holderPid $rec.procStart)) { return $false }
    $true
}

function Enter-MachineWorkLease {
    # -OnWait runs once when no lane is held after -NoticeMs, while the broker still waits.
    param([int] $TimeoutMs = 600000, [string] $Holder = '', [int] $NoticeMs = 0, [scriptblock] $OnWait = $null)
    if ($env:HARNESS_SLOT_BUDGET -eq '1') { return $null }
    $tool = if ($env:HARNESS_SLOT_SCRIPT) { $env:HARNESS_SLOT_SCRIPT } else { Join-Path $PSScriptRoot '../tools/machine_slots.py' }
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = (Get-Command python3 -ErrorAction Stop).Source
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $deadline = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() + [Math]::Max(0, $TimeoutMs)) / 1000.0
    # `--holder` names the work in the lane's lock file; without it the lock names only the broker process.
    $arguments = @($tool, 'broker', '--deadline', $deadline.ToString([Globalization.CultureInfo]::InvariantCulture))
    if ($Holder) { $arguments += @('--holder', $Holder) }
    foreach ($arg in $arguments) {
        $start.ArgumentList.Add($arg)
    }
    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $start
    $keep = $false
    try {
        [void] $proc.Start()
        $read = $proc.StandardOutput.ReadLineAsync()
        if ($OnWait -and $NoticeMs -lt $TimeoutMs -and -not $read.Wait([math]::Max(0, $NoticeMs))) { & $OnWait }
        $line = $read.GetAwaiter().GetResult()
        if (-not $line) {
            $stderr = $proc.StandardError.ReadToEnd()
            [void] $proc.WaitForExit(5000)
            $code = if ($proc.HasExited) { $proc.ExitCode } else { 'still running' }
            throw "machine slot broker failed (exit code $code): $stderr"
        }
        $ready = $line | ConvertFrom-Json -AsHashtable
        if ($ready.ContainsKey('error')) { throw $ready.error }
        if ($null -eq $ready.held) { return $null }
        $keep = $true
        return $proc
    } finally {
        if (-not $keep) { Exit-MachineWorkLease $proc }
    }
}

function Exit-MachineWorkLease {
    param($Lease)
    if ($null -eq $Lease) { return }
    try { $Lease.StandardInput.Close(); $Lease.WaitForExit() } catch { }
    try { $Lease.Dispose() } catch { }
}

function Enter-RunLocks {
    param(
        [string] $Repo,
        [string] $Label = '',
        [switch] $Runtime,
        [ValidateRange(1, [int]::MaxValue)] [int] $SlotCount = 1,
        [int] $TimeoutMs = 600000,
        [string[]] $SlotNames = @(),
        [string] $CheckoutLockName = '',
        [string] $RecordDir = '',
        # A gate's held child: no checkout lock (its ancestor holds it), a runtime slot only, and only with no denial.
        [switch] $HeldCheckout,
        [switch] $RecompilePass
    )
    Set-StrictMode -Version Latest
    if ($RecompilePass -and -not $HeldCheckout) { throw 'Enter-RunLocks: -RecompilePass is valid only with -HeldCheckout' }
    if ($HeldCheckout) {
        $map = Get-ProcSnapshot
        $denials = @(Get-HeldCheckoutDenials -Repo $Repo -RecordDir $RecordDir -RecompilePass:$RecompilePass -Map $map)
        if ($denials.Count -gt 0) { throw (Format-HeldCheckoutDenial -Repo $Repo -RecordDir $RecordDir -Denials $denials -Map $map) }
    }
    $names = @(if ($SlotNames.Count -gt 0) { $SlotNames } else { Get-RuntimeSlotNames })
    if ($SlotCount -gt $names.Count) { throw "SlotCount $SlotCount exceeds the $($names.Count) runtime slot names" }
    $held = [System.Collections.Generic.List[object]]::new()
    $opened = [System.Collections.Generic.List[object]]::new()
    $lease = [pscustomobject]@{
        Acquired     = $false
        Blocker      = $null
        WaitMs       = [int64] 0
        SweepMs      = [int64] 0
        Slots        = [int[]] @()
        AcquiredAt   = $null
        Abandoned    = $false
        PeerSlotHeld = $false
        PeerSlots    = [int[]] @()
        PeerRecords  = @{}
        HeldCheckout = [bool] $HeldCheckout
        Reaped       = [int[]] @()
        HolderRecord = $false
        Held         = @()
        Repo         = $Repo
        Label        = $Label
        Runtime      = [bool] $Runtime
        SlotNames    = @($names)
        RecordDir    = (Get-RuntimeSlotRecordDir -RecordDir $RecordDir)
        ProcStart    = (Get-ProcStartUtc (Get-Process -Id $PID))
        Records      = @{}
        Opened       = $opened
        MachineWork  = $null
        Row          = $null
    }
    $ckName = if ($HeldCheckout) { $null } elseif ($CheckoutLockName) { $CheckoutLockName } else { Get-CheckoutLockName -Repo $Repo }
    $row = New-LeaseRow -Kind run -Repo $Repo -Label $Label -CheckoutLock $ckName -Ask ([ordered]@{
        checkout = -not $HeldCheckout; lane = $env:HARNESS_SLOT_BUDGET -ne '1'
        runtime = $(if (-not $Runtime) { $null } elseif ($SlotCount -ge 2) { 'one' } else { 'all' })
        of = $(if ($SlotCount -ge 2) { $SlotCount } else { $names.Count })
    })
    # The compile is not a wait: WaitMs and every timeout below count only time spent on locks and their bookkeeping.
    if ((Get-HostPlatform) -eq 'linux') { Import-HarnessFileLock }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    # The stage being waited for and when it began; $advance closes it into the row's wait and starts $Next.
    $stage = @{ name = 'checkout'; ms = 0L; noticed = $false }
    $advance = {
        param([string] $Next)
        $now = $sw.ElapsedMilliseconds
        if ($stage.name) { $row.wait[$stage.name] = [math]::Round(($now - $stage.ms) / 1000.0, 3) }
        $stage.name = $Next; $stage.ms = $now; $stage.noticed = $false
    }
    # Write-Host: this function's success stream is its return value.
    $notice = {
        $stage.noticed = $true
        $waited = $sw.ElapsedMilliseconds - $stage.ms
        Write-Host ("LOCKWAIT stage={0} waiting={1}s since={2}" -f $stage.name, [int]($waited / 1000),
            (Get-Date).ToUniversalTime().AddMilliseconds(-$waited).ToString('yyyy-MM-ddTHH:mm:ssZ'))
    }
    $noticeLeft = { $script:LockWaitNoticeMs - ($sw.ElapsedMilliseconds - $stage.ms) }
    # Wait-RunLock for the rest of the timeout, with the stage's one notice once the wait passes LockWaitNoticeMs.
    $waitStage = {
        param([object[]] $Handles)
        $quiet = & $noticeLeft
        if (-not $stage.noticed -and $quiet -lt ($TimeoutMs - $sw.ElapsedMilliseconds)) {
            $first = Wait-RunLock -Handles $Handles -TimeoutMs ([math]::Max(0, $quiet))
            if ($first.Index -ge 0) { return $first }
            & $notice
        }
        Wait-RunLock -Handles $Handles -TimeoutMs ($TimeoutMs - $sw.ElapsedMilliseconds)
    }
    $reaped = [System.Collections.Generic.List[int]]::new()
    $sweep = {
        $t = [System.Diagnostics.Stopwatch]::StartNew()
        foreach ($k in @(Invoke-RuntimeSlotSweep -RecordDir $lease.RecordDir)) { $reaped.Add($k) }
        $lease.SweepMs += $t.ElapsedMilliseconds
    }
    $fail = {
        param([string] $Blocker)
        & $advance ''
        $ended = switch ($Blocker) { 'checkout' { 'timeout:checkout' } 'machine-slots' { 'timeout:lane' } 'runtime-slots' { 'timeout:runtime' } 'held' { 'held-refused' } default { 'error' } }
        Complete-LeaseRow -RecordDir $lease.RecordDir -Row $row -Ended $ended
        foreach ($k in @($lease.Records.Keys)) {
            $lease.Records[$k].releasedAt = (Get-Date).ToUniversalTime().ToString('o')
            Write-SlotRecord -RecordDir $lease.RecordDir -Name "slot-$k" -Record $lease.Records[$k]
        }
        if ($lease.HolderRecord) { Remove-CheckoutHolder -Repo $Repo -RecordDir $lease.RecordDir; $lease.HolderRecord = $false }
        for ($i = $held.Count - 1; $i -ge 0; $i--) { try { $held[$i].ReleaseMutex() } catch { } }
        foreach ($m in $opened) { try { $m.Dispose() } catch { } }
        Exit-MachineWorkLease $lease.MachineWork
        $lease.MachineWork = $null
        $held.Clear(); $opened.Clear()
        $lease.Records = @{}
        $lease.Blocker = $Blocker
        $lease.Held = @()
        $lease.Slots = [int[]] @()
        $lease.WaitMs = $sw.ElapsedMilliseconds
    }
    try {
        # Checkout lock first, always, unless this is a held child: its ancestor holds that lock.
        if (-not $HeldCheckout) {
            $ck = New-RunLock $ckName; $opened.Add($ck)
            $r = & $waitStage @($ck)
            if ($r.Index -lt 0) { & $fail 'checkout'; return $lease }
            $held.Add($ck)
            if ($r.Abandoned) { $lease.Abandoned = $true }
            $lease.HolderRecord = Write-CheckoutHolder -Repo $Repo -Label $Label -RecordDir $lease.RecordDir -Runtime:$Runtime
        }
        & $advance 'lane'

        if ($env:HARNESS_SLOT_BUDGET -ne '1') {
            $work = if ($Label) { "RuntimeSlots $Label" } else { 'RuntimeSlots' }
            $holder = @{ pid = $PID; command = $work; checkout = $Repo } | ConvertTo-Json -Compress
            $lease.MachineWork = Enter-MachineWorkLease -TimeoutMs ($TimeoutMs - $sw.ElapsedMilliseconds) -Holder $holder `
                -NoticeMs (& $noticeLeft) -OnWait $notice
            if ($null -eq $lease.MachineWork) { & $fail 'machine-slots'; return $lease }
        }
        & $advance 'runtime'
        if ($Runtime) {
            $slotHandles = @(foreach ($nm in $names) { $m = New-RunLock $nm; $opened.Add($m); $m })
            if ($SlotCount -ge 2) {
                $order = @(($SlotCount - 1)..0)
                $r = & $waitStage @($order | ForEach-Object { $slotHandles[$_] })
                if ($r.Index -lt 0) { & $fail 'runtime-slots'; return $lease }
                $slot = $order[$r.Index]
                $held.Add($slotHandles[$slot])
                if ($r.Abandoned) { $lease.Abandoned = $true }
                $lease.Slots = [int[]] @($slot)
                $lease.PeerSlots = [int[]] @(foreach ($other in 0..($names.Count - 1)) {
                    if ($other -ne $slot -and (Test-OtherSlotBusy -Lease $lease -Slot $other)) { $other }
                })
                $lease.PeerSlotHeld = $lease.PeerSlots.Count -gt 0
                foreach ($other in $lease.PeerSlots) {
                    $pr = Read-SlotRecord -RecordDir $lease.RecordDir -Name "slot-$other"
                    $lease.PeerRecords[$other] = if ($null -ne $pr -and $pr -isnot [string] -and $null -eq $pr.releasedAt) { $pr } else { 'unknown' }
                }
                & $sweep
                $now = (Get-Date).ToUniversalTime().ToString('o')
                $lease.Records[$slot] = New-SlotRecord -Lease $lease -State 'running' -AcquiredAt $now
                Write-SlotRecord -RecordDir $lease.RecordDir -Name "slot-$slot" -Record $lease.Records[$slot]
                $lease.AcquiredAt = $now
            } else {
                foreach ($slot in 0..($names.Count - 1)) {
                    $r = & $waitStage @($slotHandles[$slot])
                    if ($r.Index -lt 0) { & $fail 'runtime-slots'; return $lease }
                    $held.Add($slotHandles[$slot])
                    if ($r.Abandoned) { $lease.Abandoned = $true }
                    & $sweep
                    $lease.Records[$slot] = New-SlotRecord -Lease $lease -State 'waiting' -AcquiredAt $null
                    Write-SlotRecord -RecordDir $lease.RecordDir -Name "slot-$slot" -Record $lease.Records[$slot]
                }
                $now = (Get-Date).ToUniversalTime().ToString('o')
                foreach ($slot in 0..($names.Count - 1)) {
                    $lease.Records[$slot] = New-SlotRecord -Lease $lease -State 'running' -AcquiredAt $now
                    Write-SlotRecord -RecordDir $lease.RecordDir -Name "slot-$slot" -Record $lease.Records[$slot]
                }
                $lease.Slots = [int[]] @(0..($names.Count - 1))
                $lease.AcquiredAt = $now
            }
        } else {
            $lease.AcquiredAt = (Get-Date).ToUniversalTime().ToString('o')
        }
        # The holder can leave or die during the slot wait; a held child admitted on the pre-wait check would run
        # --no-build on a tree nothing guards.
        if ($HeldCheckout) {
            $map = Get-ProcSnapshot
            $denials = @(Get-HeldCheckoutDenials -Repo $Repo -RecordDir $RecordDir -RecompilePass:$RecompilePass -Map $map)
            if ($denials.Count -gt 0) {
                $msg = "$(Format-HeldCheckoutDenial -Repo $Repo -RecordDir $RecordDir -Denials $denials -Map $map) after a $($sw.ElapsedMilliseconds) ms slot wait"
                & $fail 'held'
                throw $msg
            }
        }
        $lease.Acquired = $true
        $lease.Held = @($held)
        $lease.Reaped = [int[]] @($reaped)
        $lease.WaitMs = $sw.ElapsedMilliseconds
        & $advance ''
        $row.got.slots = @($lease.Slots); $row.at = Get-LeaseStamp
        Add-LeaseRow -RecordDir $lease.RecordDir -Row $row
        $lease.Row = $row
        return $lease
    } catch {
        & $fail 'error'
        throw
    }
}

# Stamps releasedAt, then releases in reverse order and disposes. Never throws; accepts $null,
# an empty lease and a non-acquired lease. Must run on the acquiring thread.
function Exit-RunLocks {
    param($Lease)
    Set-StrictMode -Version Latest
    if ($null -eq $Lease) { return }
    try {
        if ($Lease.PSObject.Properties['Records'] -and $Lease.Records) {
            foreach ($k in @($Lease.Records.Keys)) {
                try {
                    $Lease.Records[$k].releasedAt = (Get-Date).ToUniversalTime().ToString('o')
                    Write-SlotRecord -RecordDir $Lease.RecordDir -Name "slot-$k" -Record $Lease.Records[$k]
                } catch { }
            }
            $Lease.Records = @{}
        }
        if ($Lease.PSObject.Properties['HolderRecord'] -and $Lease.HolderRecord) {
            Remove-CheckoutHolder -Repo $Lease.Repo -RecordDir $Lease.RecordDir
            $Lease.HolderRecord = $false
        }
        $held = @(if ($Lease.PSObject.Properties['Held']) { $Lease.Held })
        for ($i = $held.Count - 1; $i -ge 0; $i--) {
            try { $held[$i].ReleaseMutex() } catch { }
        }
        if ($Lease.PSObject.Properties['Opened'] -and $Lease.Opened) {
            foreach ($m in @($Lease.Opened)) { try { $m.Dispose() } catch { } }
        }
        if ($Lease.PSObject.Properties['MachineWork']) {
            Exit-MachineWorkLease $Lease.MachineWork
            $Lease.MachineWork = $null
        }
        $Lease.Held = @()
        if ($Lease.PSObject.Properties['Row']) { Complete-LeaseRow -RecordDir $Lease.RecordDir -Row $Lease.Row -Ended released; $Lease.Row = $null }
    } catch { }
}

function Set-RuntimeSlotRunner {
    param($Lease, [System.Diagnostics.Process] $Process)
    Set-StrictMode -Version Latest
    try {
        if ($null -eq $Lease -or -not $Lease.Acquired -or -not $Lease.Records -or $null -eq $Process) { return }
        $start = Get-ProcStartUtc $Process
        foreach ($k in @($Lease.Records.Keys)) {
            $Lease.Records[$k].runnerPid = [int] $Process.Id
            $Lease.Records[$k].runnerStart = $start
            Write-SlotRecord -RecordDir $Lease.RecordDir -Name "slot-$k" -Record $Lease.Records[$k]
        }
    } catch { }
}

# ------------------------------------------------------------------ lock families and their holders
# The locks a suite child queues behind, in the order run_test_suite.ps1 takes them, each with its one reader. A
# wrapper's `STATUS=LOCK_TIMEOUT ... lock=<family>` operand is one of these keys, so the verdict that reports a
# starved child names the same family the child waited on. A new lock family is one row here; no probe tells the
# families apart.
$script:LockFamilies = [ordered]@{
    'checkout'      = { param($Repo, $RecordDir, $LaneDir) if ($Repo) { @(Get-CheckoutLockHolders -Repo $Repo -RecordDir $RecordDir) } else { @() } }
    'machine-slots' = { param($Repo, $RecordDir, $LaneDir) @(Get-MachineLaneHolders -Dir $LaneDir) }
    'runtime-slots' = { param($Repo, $RecordDir, $LaneDir) @(Get-RuntimeSlotHolders -RecordDir $RecordDir) }
}
# A proof plants its own lane pool here; production passes none and the tool resolves its own pool.
$script:MachineSlotDir = $null

# The machine-lane holders, read by the tool that owns the pool and the note format (tools/machine_slots.py
# `lane_holders`: its `slot_dir` — an ambient override, then this user's pool — and `_holder_of`). A probe that cannot
# start the tool names no holder, so the BUSY verdict still prints instead of throwing.
function Get-MachineLaneHolders {
    param([string] $Dir = '')
    Set-StrictMode -Version Latest
    $tool = Join-Path $PSScriptRoot '../tools/machine_slots.py'
    $py = Get-Command python3 -ErrorAction SilentlyContinue
    if (-not $py -or -not (Test-Path -LiteralPath $tool)) { return @() }
    $argv = @($tool, 'holders', '--json')
    $pool = if ($Dir) { $Dir } else { $script:MachineSlotDir }
    if ($pool) { $argv += @('--folder', $pool) }
    try {
        $raw = & $py.Source @argv 2>$null
        if ($LASTEXITCODE -ne 0) { return @() }
        $rows = @(($raw | Out-String) | ConvertFrom-Json -ErrorAction Stop)
    } catch { return @() }
    $out = [System.Collections.Generic.List[object]]::new()
    foreach ($r in $rows) {
        if ($null -eq $r -or $r -is [string] -or $null -eq $r.PSObject.Properties['pid']) { continue }
        $since = $null
        try { $since = [datetime]::Parse([string] $r.since, [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind) } catch { }
        $out.Add([pscustomobject]@{
            Kind = 'lane'; Pid = [int] $r.pid; Session = '-'; Since = $since; HeldSec = [int] $r.heldSeconds; Source = 'lane'; Family = 'machine-slots'
            Label = [string] $r.command
            Checkout = [string] $r.checkout
        })
    }
    $out.ToArray()
}

# The runtime slots' live holders: an unreleased record whose recorded pid is alive and carries its start stamp.
function Get-RuntimeSlotHolders {
    param([string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
    $out = [System.Collections.Generic.List[object]]::new()
    foreach ($n in 0..($script:RuntimeSlotMax - 1)) {
        $rec = Read-SlotRecord -RecordDir $dir -Name "slot-$n"
        if ($null -eq $rec -or $rec -is [string]) { continue }
        if ($rec.PSObject.Properties['releasedAt'] -and $rec.releasedAt) { continue }
        if (-not (Test-SlotProcessLive $rec.holderPid $rec.procStart)) { continue }
        $hp = [int] $rec.holderPid
        if ($hp -eq $PID) { continue }
        $held = 0
        try { $held = [int][math]::Max(0, ((Get-Date).ToUniversalTime() - ([datetime] $rec.acquiredAt).ToUniversalTime()).TotalSeconds) } catch { }
        $out.Add([pscustomobject]@{ Kind = 'slot'; Pid = $hp; Session = '-'; Since = $rec.acquiredAt; HeldSec = $held
                                    Label = [string] $rec.label; Source = 'slot'; Family = 'runtime-slots'; Checkout = [string] $rec.checkout })
    }
    $out.ToArray()
}

# The checkout lock's holder record. The gate's own wait enriches this row with the activity registry's kind and
# session (`Get-CheckoutHolders`); the record alone names the holder.
function Get-CheckoutLockHolders {
    param([Parameter(Mandatory)] [string] $Repo, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    $rec = Get-CheckoutHolder -Repo $Repo -RecordDir $RecordDir
    if (-not $rec) { return @() }
    $hp = [int] $rec.holderPid
    $held = 0
    try { $held = [int][math]::Max(0, ((Get-Date).ToUniversalTime() - ([datetime] $rec.acquiredAt).ToUniversalTime()).TotalSeconds) } catch { }
    @([pscustomobject]@{ Kind = 'run'; Pid = $hp; Session = [string] $rec.sessionId; Since = $rec.acquiredAt; HeldSec = $held
                         Label = [string] $rec.label; Source = 'lock'; Family = 'checkout'; Checkout = [string] $rec.checkout })
}

# Every live holder of the named lock families, one row per process, this process excluded. -Families empty reads
# every family, which is what an older wrapper's operand-less LOCK_TIMEOUT leaves to the probe.
function Get-LockHolders {
    param([string] $Repo = '', [string[]] $Families = @(), [string] $RecordDir = '', [string] $LaneDir = '')
    Set-StrictMode -Version Latest
    $want = if ($Families.Count -gt 0) { @($Families) } else { @($script:LockFamilies.Keys) }
    $seen = @{}
    $out = [System.Collections.Generic.List[object]]::new()
    foreach ($fam in $want) {
        $reader = $script:LockFamilies[$fam]
        if (-not $reader) { continue }
        foreach ($h in @(& $reader $Repo $RecordDir $LaneDir)) {
            # This process excluded, every family: a gate holds its own checkout record while it runs, and a BUSY
            # verdict that named the gate would tell the operator to wait for the gate to end.
            if ([int] $h.Pid -eq $PID) { continue }
            if ($seen.ContainsKey([int] $h.Pid)) { continue }
            $seen[[int] $h.Pid] = $true
            $out.Add($h)
        }
    }
    $out.ToArray()
}

# ------------------------------------------------------------------ probes (hold nothing)
function Test-RuntimeSlotAvailable {
    param([string] $Repo, [int] $SlotCount = 0, [string[]] $SlotNames = @(), [string] $OverridePath = '')
    Set-StrictMode -Version Latest
    $names = @(if ($SlotNames.Count -gt 0) { $SlotNames } else { Get-RuntimeSlotNames })
    $count = if ($SlotCount -ge 1) { $SlotCount } else { (Get-RuntimeSlotCount -Repo $Repo -OverridePath $OverridePath).Count }
    $count = [math]::Min($count, $names.Count)
    $taken = [System.Collections.Generic.List[object]]::new()
    $opened = [System.Collections.Generic.List[object]]::new()
    try {
        $order = if ($count -ge 2) { @(($count - 1)..0) } else { @(0..($names.Count - 1)) }
        foreach ($slot in $order) {
            $m = New-RunLock $names[$slot]; $opened.Add($m)
            $r = Wait-RunLock -Handles @($m) -TimeoutMs 0
            if ($r.Index -ge 0) { $taken.Add($m); if ($count -ge 2) { return $true } }
            elseif ($count -eq 1) { return $false }
        }
        return ($count -eq 1)
    } finally {
        for ($i = $taken.Count - 1; $i -ge 0; $i--) { try { $taken[$i].ReleaseMutex() } catch { } }
        foreach ($m in $opened) { try { $m.Dispose() } catch { } }
    }
}

function Test-CheckoutLockFree {
    param([string] $Repo, [string] $CheckoutLockName = '')
    Set-StrictMode -Version Latest
    $name = if ($CheckoutLockName) { $CheckoutLockName } else { Get-CheckoutLockName -Repo $Repo }
    $m = New-RunLock $name
    $got = $false
    try {
        $r = Wait-RunLock -Handles @($m) -TimeoutMs 0
        $got = $r.Index -ge 0
        return $got
    } finally {
        if ($got) { try { $m.ReleaseMutex() } catch { } }
        $m.Dispose()
    }
}

# The other slots whose runs overlapped this lease: busy at acquisition or now, or a record acquired or released inside
# its window. -1 stands for an overlap no slot can be named for (an unreadable record, a probe error).
function Get-RuntimeOverlapSlots {
    param($Lease, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    try {
        if ($null -eq $Lease -or -not $Lease.Acquired -or -not $Lease.Runtime) { return }
        $slots = @($Lease.Slots)
        if ($slots.Count -ne 1) { return }
        $out = [System.Collections.Generic.List[int]]::new()
        $atStart = @(if ($Lease.PSObject.Properties['PeerSlots']) { $Lease.PeerSlots })
        foreach ($s in $atStart) { $out.Add([int] $s) }
        if ($Lease.PeerSlotHeld -and $atStart.Count -eq 0) { $out.Add(-1) }
        $dir = if ($RecordDir) { $RecordDir } else { $Lease.RecordDir }
        $mine = ConvertTo-SlotUtc $Lease.AcquiredAt
        foreach ($other in 0..(@($Lease.SlotNames).Count - 1)) {
            if ($other -eq [int]$slots[0] -or $out.Contains($other)) { continue }
            if (Test-OtherSlotBusy -Lease $Lease -Slot $other) { $out.Add($other); continue }
            $rec = Read-SlotRecord -RecordDir $dir -Name "slot-$other"
            if ($null -eq $rec) { continue }
            if ($rec -is [string]) { $out.Add($other); continue }
            if ($rec.state -ne 'running') { continue }
            if ([int]$rec.holderPid -eq $PID -and (ConvertTo-SlotUtc $rec.procStart) -eq (ConvertTo-SlotUtc $Lease.ProcStart)) { continue }
            $theirAcq = ConvertTo-SlotUtc $rec.acquiredAt
            $theirRel = ConvertTo-SlotUtc $rec.releasedAt
            if ($null -ne $theirAcq -and $null -ne $mine -and $theirAcq -gt $mine) { $out.Add($other); continue }
            if ($null -ne $theirRel) {
                if ($null -ne $mine -and $theirRel -gt $mine) { $out.Add($other) }
                continue
            }
            if ((Test-SlotProcessLive $rec.holderPid $rec.procStart) -or (Test-SlotProcessLive $rec.runnerPid $rec.runnerStart)) { $out.Add($other) }
        }
        $out.ToArray()
    } catch { -1 }
}

# Was any other runtime run live during this lease? A true result is a rollback CANDIDATE only.
function Test-RuntimeOverlap {
    param($Lease, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    @(Get-RuntimeOverlapSlots -Lease $Lease -RecordDir $RecordDir).Count -gt 0
}

# Who overlapped this lease. 'self': it is a held child and every overlapping slot belongs to its own gate's pool: the
# slot's holder is live and descends from the checkout holder, or has exited after taking its slot inside the holder's
# held window, when this checkout's lock admitted only held children. A slot busy at acquisition is judged by its
# holder then (the lease's PeerRecords) as well as its record now, so a foreign holder that passed the slot to a
# sibling stays foreign. 'foreign': anything else, a rollback candidate. 'none': no overlap.
function Get-RuntimeOverlapScope {
    param($Lease, [string] $RecordDir = '', [hashtable] $Map)
    Set-StrictMode -Version Latest
    $over = @(Get-RuntimeOverlapSlots -Lease $Lease -RecordDir $RecordDir)
    if ($over.Count -eq 0) { return 'none' }
    if (-not ($Lease.PSObject.Properties['HeldCheckout'] -and $Lease.HeldCheckout)) { return 'foreign' }
    try {
        $dir = if ($RecordDir) { $RecordDir } else { $Lease.RecordDir }
        $ck = Read-SlotRecord -RecordDir $dir -Name (Get-CheckoutRecordName -Repo $Lease.Repo)
        if ($null -eq $ck -or $ck -is [string]) { return 'foreign' }
        $holder = [int] $ck.holderPid
        $window = ConvertTo-SlotUtc $ck.acquiredAt
        if (-not $Map) { $Map = Get-ProcSnapshot }
        $atStart = if ($Lease.PSObject.Properties['PeerRecords'] -and $Lease.PeerRecords) { $Lease.PeerRecords } else { @{} }
        foreach ($s in $over) {
            if ($s -lt 0) { return 'foreign' }
            $recs = [System.Collections.Generic.List[object]]::new()
            $recs.Add((Read-SlotRecord -RecordDir $dir -Name "slot-$s"))
            if ($atStart.ContainsKey($s)) { $recs.Add($atStart[$s]) }
            foreach ($rec in $recs) {
                if ($null -eq $rec -or $rec -is [string] -or [string] $rec.checkout -ne [string] $Lease.Repo) { return 'foreign' }
                if (Test-SlotProcessLive $rec.holderPid $rec.procStart) {
                    $p = $Map[[int] $rec.holderPid]
                    if ($null -eq $p -or -not (Test-ChainReachesPid -Proc $p -Map $Map -RootPid $holder -MaxHops 12)) { return 'foreign' }
                } else {
                    $acq = ConvertTo-SlotUtc $rec.acquiredAt
                    if ($null -eq $window -or $null -eq $acq -or $acq -lt $window) { return 'foreign' }
                }
            }
        }
        'self'
    } catch { 'foreign' }
}

# The wrapper's post-run overlap step: the trigger is logged for a foreign overlap only; an own-pool overlap is a plain
# RED. Returns the scope.
function Register-OverlapSignature {
    param($Lease, [string] $Repo, [string] $Label, [string] $Line, [string] $RecordDir = '', [hashtable] $Map)
    Set-StrictMode -Version Latest
    $scope = Get-RuntimeOverlapScope -Lease $Lease -RecordDir $RecordDir -Map $Map
    if ($scope -eq 'foreign') { Add-RuntimeSlotTrigger -Repo $Repo -Label $Label -Line $Line -RecordDir $RecordDir }
    $scope
}

# ------------------------------------------------------------------ signatures and triggers
function Get-OverlapSignatureKind {
    param([string] $SkipKind = '', [int] $ExitCode = 0, [string] $GodotLog = '', [string] $Platform = (Get-HostPlatform))
    Set-StrictMode -Version Latest
    if ($SkipKind -eq 'refcounted-free-fatal') { return $null }
    if ($SkipKind -and $SkipKind -in $script:OverlapSignatureKinds) { return $SkipKind }
    if (Test-NativeCrashExit -ExitCode $ExitCode -Platform $Platform) { return 'testhost-native-crash' }
    try {
        if ($GodotLog -and (Test-Path -LiteralPath $GodotLog) -and
            (Select-String -LiteralPath $GodotLog -Pattern 'Unable to open|Cannot create' -Quiet -ErrorAction SilentlyContinue)) {
            return 'cache-file-error'
        }
    } catch { }
    $null
}

function Add-RuntimeSlotTrigger {
    param([string] $Repo, [string] $Label, [string] $Line, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    try {
        $dir = Get-RuntimeSlotRecordDir -RecordDir $RecordDir
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $gate = if ($env:HARNESS_GATE_RUN) { $env:HARNESS_GATE_RUN } else { '-' }
        $text = "{0} checkout={1} label={2} gateRun={3} {4}`n" -f (Get-Date).ToUniversalTime().ToString('o'), $Repo, $Label, $gate, $Line
        $path = Join-Path $dir 'triggers.log'
        # One appender at a time: AppendAllText opens for exclusive write and a retry loop starves, so two
        # holders appending 100 concurrent lines lost one on a loaded host. A shared lock file serializes
        # them; a holder that keeps triggers.log open is still waited out, both waits bounded so a
        # diagnostics line never holds a gate.
        $lock = $null
        $acquired = $false
        try {
            try { $lock = New-RunLock ('RuntimeSlotTrigger-' + ($path -replace '[\\/:*?"<>|]', '_')) } catch { }
            if ($lock) {
                try { $acquired = (Wait-RunLock -Handles @($lock) -TimeoutMs $script:RuntimeSlotTriggerWaitMs).Index -ge 0 } catch { $acquired = $false }
            } else { $acquired = $true }
            if ($acquired) {
                $deadline = (Get-Date).AddMilliseconds($script:RuntimeSlotTriggerWaitMs)
                while ($true) {
                    try { [System.IO.File]::AppendAllText($path, $text); return }
                    catch [System.IO.IOException] {
                        if ((Get-Date) -gt $deadline) { return }
                        Start-Sleep -Milliseconds 10
                    }
                }
            }
        } finally {
            if ($acquired -and $lock) { try { $lock.ReleaseMutex() } catch { } }
            if ($lock) { try { $lock.Dispose() } catch { } }
        }
    } catch { }
}

function Get-RuntimeSlotTriggers {
    param([string] $GateRun, [string] $RecordDir = '')
    Set-StrictMode -Version Latest
    if (-not $GateRun) { return }
    try {
        $path = Join-Path (Get-RuntimeSlotRecordDir -RecordDir $RecordDir) 'triggers.log'
        if (-not (Test-Path -LiteralPath $path)) { return }
        $pattern = ' gateRun=' + [regex]::Escape($GateRun) + ' '
        return @([System.IO.File]::ReadAllLines($path) | Where-Object { $_ -match $pattern })
    } catch { return }
}
