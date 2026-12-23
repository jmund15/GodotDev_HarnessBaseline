#requires -Version 7
<#
.SYNOPSIS
  Re-runnable proof for scripts/run_integration_batched.ps1's `adaptation.json`
  `test_quarantine_filter` seam (Design Doc §8) and its plan-derived wall-clock budget.

  Three shapes: adaptation.json absent -> the default (empty string, so `$quarantine` adds no
  filter); present with a valid string -> that value is read; a wrong-typed value (not a
  string) -> the default plus one stderr line. Also proves the wiring itself: the script's
  `$quarantine =` assignment actually calls `Get-AdaptationValue`, not a literal.

  `Get-AdaptationValue` is extracted verbatim from the real script (never retyped by hand) and
  run as a real child process per case, so this proof reads the actual stderr stream a
  consumer would see -- not `-ErrorVariable`, which also collects the engine's own internal
  (and already-caught) exception records alongside the function's one intentional message.

  Budget: the batcher has no whole-run budget; a batch's own hang cap is the only time bound.

  Held run: with a `*.pin.ps1` beside the scripts the batcher holds its checkout, builds and imports once, runs the
  recompile pass alone, then the units side by side as held children.

  Unmeasured segments: a segment with no manifest entry gets a batch of its own, never packed beside another segment, and
  its batch's hang cap is the cost ceiling (also for its HANG retry); a fully measured batch keeps 60 s + 3x its expected
  seconds, floored at 120 s.

    pwsh -NoProfile -File .claude/tests/test_run_integration_batched_adaptation.ps1
#>

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$scriptPath = Join-Path $here '..\scripts\run_integration_batched.ps1'
$src = Get-Content $scriptPath -Raw
# The batcher's unit building, plan, state, manifest, budget, retry selection and diagnosis live in IntegrationBatches.ps1.
$ibPath = Join-Path $here '..\scripts\IntegrationBatches.ps1'
$ibSrc = if (Test-Path $ibPath) { Get-Content $ibPath -Raw } else { '' }

# --- wiring: $quarantine is assigned FROM Get-AdaptationValue, not a literal --------------
$wiringOk = $src -match [regex]::Escape('$quarantine = Get-AdaptationValue -Repo $repo -Key ''test_quarantine_filter''')

# --- extract Get-AdaptationValue verbatim --------------------------------------------------
$funcMatch = [regex]::Match($ibSrc, '(?s)function Get-AdaptationValue \{.*?\n\}\r?\n')
if (-not $funcMatch.Success) {
    Write-Host "FAIL could not extract Get-AdaptationValue from IntegrationBatches.ps1"
    exit 1
}
$funcText = $funcMatch.Value

function New-ScratchRepo {
    # $Seed is intentionally untyped: a `[string]` parameter coerces a passed $null into "",
    # which would create an empty (and therefore malformed) adaptation.json for the "absent
    # file" case instead of no file at all.
    param($Seed)
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("ribp_repo_" + [System.Guid]::NewGuid().ToString('N').Substring(0,8))
    $skillDir = Join-Path $tmp '.claude\skills\project_subsystems'
    New-Item -ItemType Directory -Force -Path $skillDir | Out-Null
    if ($null -ne $Seed) {
        Set-Content -Path (Join-Path $skillDir 'adaptation.json') -Value $Seed -NoNewline -Encoding utf8
    }
    return $tmp
}

# Invoke-Isolated runs a case file in a fresh runspace of this process. A case that decides what a process writes to its
# own stdout, stderr or exit code spawns instead (Invoke-InChildProcess).
. (Join-Path $here '_isolated.ps1')
function Get-IsolatedText { param([string] $File) $r = Invoke-Isolated $File; (@($r.out, $r.err) | Where-Object { $_ }) -join "`n" }

function Invoke-InChildProcess {
    # Runs Get-AdaptationValue in a fresh pwsh process against $Repo, exactly as a consumer
    # would see it: stdout carries the value, stderr carries whatever the function itself
    # writes -- and nothing else.
    param([string] $Repo, [string] $Key, [string] $Default)
    $wrapper = Join-Path ([System.IO.Path]::GetTempPath()) ("ribp_wrap_" + [System.Guid]::NewGuid().ToString('N').Substring(0,8) + ".ps1")
    $body = @"
$funcText
Write-Output (Get-AdaptationValue -Repo '$Repo' -Key '$Key' -Default '$Default')
"@
    Set-Content -Path $wrapper -Value $body -Encoding utf8
    try {
        $stdout = & pwsh -NoProfile -File $wrapper 2>(Join-Path ([System.IO.Path]::GetTempPath()) "ribp_err.txt")
        $stderrPath = Join-Path ([System.IO.Path]::GetTempPath()) "ribp_err.txt"
        $stderr = if (Test-Path $stderrPath) { Get-Content $stderrPath -Raw } else { '' }
        if (Test-Path $stderrPath) { Remove-Item -Force $stderrPath }
        return @{ stdout = ($stdout -join "`n").Trim(); stderr = if ($stderr) { $stderr.Trim() } else { '' } }
    } finally {
        Remove-Item -Force $wrapper -ErrorAction SilentlyContinue
    }
}

$cases = @()
$scratches = @()

try {
    # --- absent: default empty string, no stderr -------------------------------------------
    $repo = New-ScratchRepo -Seed $null
    $scratches += $repo
    $r = Invoke-InChildProcess -Repo $repo -Key 'test_quarantine_filter' -Default ''
    $cases += @{ label = 'absent adaptation.json: default empty string'; ok = ($r.stdout -eq '') }
    $cases += @{ label = 'absent adaptation.json: no stderr'; ok = ($r.stderr -eq '') }

    # --- present: a valid string is read ---------------------------------------------------
    $repo = New-ScratchRepo -Seed '{"test_quarantine_filter": "FullyQualifiedName!~SomeSuite"}'
    $scratches += $repo
    $r = Invoke-InChildProcess -Repo $repo -Key 'test_quarantine_filter' -Default ''
    $cases += @{ label = 'present adaptation.json: project value is read'; ok = ($r.stdout -eq 'FullyQualifiedName!~SomeSuite') }
    $cases += @{ label = 'present adaptation.json: no stderr on a valid value'; ok = ($r.stderr -eq '') }

    # --- wrong-typed: not a string -> default + one stderr line -----------------------------
    $repo = New-ScratchRepo -Seed '{"test_quarantine_filter": ["not", "a", "string"]}'
    $scratches += $repo
    $r = Invoke-InChildProcess -Repo $repo -Key 'test_quarantine_filter' -Default ''
    $cases += @{ label = 'wrong-typed test_quarantine_filter: falls back to default'; ok = ($r.stdout -eq '') }
    $cases += @{ label = 'wrong-typed test_quarantine_filter: one stderr line names the key';
                 ok = (($r.stderr -split "`n").Count -eq 1 -and $r.stderr -match 'test_quarantine_filter') }

    # --- unparseable file: default + one stderr line ----------------------------------------
    $repo = New-ScratchRepo -Seed '{not json'
    $scratches += $repo
    $r = Invoke-InChildProcess -Repo $repo -Key 'test_quarantine_filter' -Default 'D'
    $cases += @{ label = 'unparseable adaptation.json: falls back to default'; ok = ($r.stdout -eq 'D') }
    $cases += @{ label = 'unparseable adaptation.json: one stderr line'; ok = (($r.stderr -split "`n").Count -eq 1 -and $r.stderr -ne '') }

    $cases += @{ label = '$quarantine is wired to Get-AdaptationValue, not a literal'; ok = $wiringOk }
} finally {
    foreach ($r in $scratches) {
        if (Test-Path $r) { Remove-Item -Recurse -Force $r -Confirm:$false }
    }
}

# --- no whole-run budget --------------------------------------------------------------------
# A batch's hang cap bounds a wedge and the gate's pool has no whole-run budget; a budget sized from measured
# reservations skipped healthy batches whenever a peer's suites slowed the run (1.3-2.5x their expected time).
$cases += @{ label = 'no whole-run budget: the batcher has no budget parameter, derivation or skip'
             ok = ($src -notmatch 'TotalBudgetMs|BudgetFloorMs|BudgetMargin|SKIPPED_BUDGET') }
$cases += @{ label = 'no whole-run budget: the library has no budget function, status or exit line'
             ok = ($ibSrc -notmatch 'Get-TotalBudgetMs|SKIPPED_BUDGET|BUDGET_EXCEEDED') }
$cases += @{ label = 'no whole-run budget: the diagnosis names no budget skip or margin'
             ok = ((Get-Content -Raw (Join-Path $here '../scripts/batch_diagnosis.ps1')) -notmatch 'SKIPPED_BUDGET|BudgetMargin|Get-TotalBudgetMs') }

# --- RetryOnly: prior greens are bound to the tree digest ---------------------------------
$restoreMatch = [regex]::Match($ibSrc, '(?s)function Restore-PriorGreens \{.*?
\}
?
')
$cases += @{ label = 'retry-only: Restore-PriorGreens is extractable from IntegrationBatches.ps1'; ok = $restoreMatch.Success }
function Invoke-Restore {
    param([string] $StateJson, [string] $Digest, [string] $Identity = 'g1')
    $tag = [System.Guid]::NewGuid().ToString('N').Substring(0, 8)
    $wrapper = Join-Path ([System.IO.Path]::GetTempPath()) "ribr_$tag.ps1"
    $state = Join-Path ([System.IO.Path]::GetTempPath()) "ribr_$tag.json"
    if ($StateJson) { Set-Content -Path $state -Value $StateJson -Encoding utf8 }
    Set-Content -Path $wrapper -Encoding utf8 -Value @"
Set-StrictMode -Version Latest
$($restoreMatch.Value)
`$plan = @([pscustomobject]@{ label = 'B1'; segs = @('A'); status = 'PENDING'; passed = 0 }, [pscustomobject]@{ label = 'B2'; segs = @('C'); status = 'PENDING'; passed = 0 })
Restore-PriorGreens -Plan `$plan -StatePath '$state' -TreeDigest '$Digest' -GateIdentity '$Identity'
Write-Output ('STATUS=' + (`$plan.status -join ','))
"@
    try { return Get-IsolatedText $wrapper }
    finally { Remove-Item -Force $wrapper, $state -ErrorAction SilentlyContinue }
}
if ($restoreMatch.Success) {
    $greens = '{"treeDigest":"d1","gateIdentity":"g1","batches":[{"label":"B1","segs":["A"],"status":"GREEN","passed":5},{"label":"B2","segs":["C"],"status":"RED","passed":0}]}'
    $old    = '{"batches":[{"label":"B1","segs":["A"],"status":"GREEN","passed":5}]}'
    $noId   = '{"treeDigest":"d1","batches":[{"label":"B1","segs":["A"],"status":"GREEN","passed":5}]}'
    $r = Invoke-Restore -StateJson $greens -Digest 'd1'
    $cases += @{ label = 'retry-only: an equal digest and gate identity keep the prior green'; ok = ($r -match 'STATUS=GREEN,PENDING' -and $r -notmatch 'RETRY_ONLY_IGNORED') }
    $r = Invoke-Restore -StateJson $greens -Digest 'd2'
    $cases += @{ label = 'retry-only: a different digest keeps none'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=digest-mismatch' -and $r -match 'STATUS=PENDING,PENDING') }
    $r = Invoke-Restore -StateJson $greens -Digest ''
    $cases += @{ label = 'retry-only: an empty digest keeps none'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=no-digest' -and $r -match 'STATUS=PENDING,PENDING') }
    $r = Invoke-Restore -StateJson $greens -Digest 'd1' -Identity 'g2'
    $cases += @{ label = 'retry-only: the same game tree priced by different gate code keeps none'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=gate-identity-mismatch' -and $r -match 'STATUS=PENDING,PENDING') }
    $r = Invoke-Restore -StateJson $noId -Digest 'd1'
    $cases += @{ label = 'retry-only: a state file with no gate identity keeps none'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=no-gate-identity' -and $r -match 'STATUS=PENDING,PENDING') }
    $r = Invoke-Restore -StateJson $greens -Digest 'd1' -Identity ''
    $cases += @{ label = 'retry-only: a run with an unknown gate identity keeps none'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=no-gate-identity' -and $r -match 'STATUS=PENDING,PENDING') }
    $r = Invoke-Restore -StateJson $old -Digest 'd1'
    $cases += @{ label = 'retry-only: an old state file without treeDigest keeps none and does not throw under StrictMode'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=digest-mismatch' -and $r -match 'STATUS=PENDING,PENDING') }
    $r = Invoke-Restore -StateJson '' -Digest 'd1'
    $cases += @{ label = 'retry-only: no state file keeps none'; ok = ($r -match 'RETRY_ONLY_IGNORED reason=no-state') }
}

# --- a RED batch with no failed test (the engine exited nonzero after every test passed) is named, so the gate
# cannot read the run as incomplete or green
$verdictMatch = [regex]::Match($ibSrc, '(?s)function Get-IntegrationVerdict \{.*?
\}
?
')
$cases += @{ label = 'verdict: Get-IntegrationVerdict is extractable from IntegrationBatches.ps1'; ok = $verdictMatch.Success }
if ($verdictMatch.Success) {
    $vWrap = Join-Path ([System.IO.Path]::GetTempPath()) ("ribv_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8) + ".ps1")
    Set-Content -Path $vWrap -Encoding utf8 -Value @"
Set-StrictMode -Version Latest
`$script:IncompleteStatuses = @('NO_OUTPUT', 'NO_TRX', 'BAD_TRX')
$($verdictMatch.Value)
function Show(`$plan) { `$v = Get-IntegrationVerdict -Plan `$plan -Baseline 8 -Sentinel 1 -ElapsedSec 1 -LockWaitMs 0 -RunsRoot 'r'; (`$v.Lines + "EXIT=`$(`$v.Exit)") -join '|' }
Write-Output ('CRASH=' + (Show @([pscustomobject]@{ label = 'B1'; status = 'GREEN'; passed = 5; failed = 0 }, [pscustomobject]@{ label = 'B2'; status = 'RED'; passed = 3; failed = 0 })))
Write-Output ('FAILED=' + (Show @([pscustomobject]@{ label = 'B1'; status = 'GREEN'; passed = 5; failed = 0 }, [pscustomobject]@{ label = 'B2'; status = 'RED'; passed = 2; failed = 1 })))
"@
    try { $vOut = Get-IsolatedText $vWrap } finally { Remove-Item -Force $vWrap -ErrorAction SilentlyContinue }
    $crashLine = ($vOut -split "`n" | Where-Object { $_ -like 'CRASH=*' }) -join ''
    $failedLine = ($vOut -split "`n" | Where-Object { $_ -like 'FAILED=*' }) -join ''
    $cases += @{ label = "verdict: a RED batch with failed=0 is named RED_NO_FAILED_TEST and exits 1 ($crashLine)"
                 ok = ($crashLine -match '\|RED_NO_FAILED_TEST=B2\|' -and $crashLine -match 'STATUS=FAIL red_batches=B2' -and $crashLine -match 'EXIT=1$') }
    $cases += @{ label = "verdict: a RED batch with a failed test is not named RED_NO_FAILED_TEST ($failedLine)"
                 ok = ($failedLine -notmatch 'RED_NO_FAILED_TEST' -and $failedLine -match 'EXIT=1$') }
}
$gateSrc = Get-Content -Raw (Join-Path $here '..\scripts\regression_gate.ps1')
$cases += @{ label = 'gate: a RED_NO_FAILED_TEST line tiers Integration HARDFAIL before the INCOMPLETE downgrade'
             ok = ($gateSrc -match "(?s)RED_NO_FAILED_TEST=.*?tier = 'HARDFAIL'.*?elseif \(\`$intComplete -in @\('INCOMPLETE', 'UNKNOWN'\)") }

# --- run dirs: New-RunDir / Remove-OldRunDirs, extracted verbatim from RunPool.ps1 ----------
$poolPath = Join-Path $here '..\scripts\RunPool.ps1'
$poolSrc = if (Test-Path $poolPath) { Get-Content $poolPath -Raw } else { '' }
$newDirMatch = [regex]::Match($poolSrc, '(?s)function New-RunDir \{.*?\n\}\r?\n')
$oldDirsMatch = [regex]::Match($poolSrc, '(?s)function Remove-OldRunDirs \{.*?\n\}\r?\n')
$cases += @{ label = 'run dirs: New-RunDir and Remove-OldRunDirs are extractable from RunPool.ps1'; ok = ($newDirMatch.Success -and $oldDirsMatch.Success) }
if ($newDirMatch.Success -and $oldDirsMatch.Success) {
    $slots = (Join-Path $here '..\scripts\RuntimeSlots.ps1')
    $tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("ribrd_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    $wrapper = Join-Path ([System.IO.Path]::GetTempPath()) ("ribrd_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8) + '.ps1')
    # -WindowStyle exists only on Windows; Start-Process on Linux rejects it.
    $hide = if ([System.Environment]::OSVersion.Platform -eq 'Win32NT') { @{ WindowStyle = 'Hidden' } } else { @{} }
    $pw = & { . (Join-Path $here '..\scripts\GodotProcess.ps1'); Get-PwshStart }
    $foreign = Start-Process -FilePath $pw.FilePath -ArgumentList (@($pw.Lead) + @('-NoProfile', '-Command', 'Start-Sleep -Seconds 120')) -PassThru @hide
    $gone = Start-Process -FilePath $pw.FilePath -ArgumentList (@($pw.Lead) + @('-NoProfile', '-Command', 'exit 0')) -PassThru @hide
    $gone.WaitForExit()
    try {
        Set-Content -Path $wrapper -Encoding utf8 -Value @"
Set-StrictMode -Version Latest
. '$slots'
$($newDirMatch.Value)
$($oldDirsMatch.Value)
`$root = '$tmpRoot'
`$deadPid = $($gone.Id)
`$deadStart = (Get-Date).AddMinutes(-5).ToUniversalTime().ToString('o')
`$foreignPid = $($foreign.Id)
`$foreignStart = Get-ProcStartUtc (Get-Process -Id `$foreignPid)
function Set-Stamp(`$dir, `$procId, `$start) { [pscustomobject]@{ pid = `$procId; procStart = `$start } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path `$dir 'owner.json') -Encoding utf8 }
function Add-Dead(`$id, `$ageMin) {
    `$d = New-RunDir -RunsRoot `$root -RunId `$id
    Set-Stamp `$d `$deadPid `$deadStart
    (Get-Item -LiteralPath `$d).CreationTimeUtc = (Get-Date).ToUniversalTime().AddMinutes(-`$ageMin)
    `$d
}
`$first = New-RunDir -RunsRoot `$root -RunId 'gate-fresh'
`$stamp = Get-Content -LiteralPath (Join-Path `$first 'owner.json') -Raw | ConvertFrom-Json
Write-Output ('CREATED=' + [int](`$first -eq (Join-Path `$root 'gate-fresh') -and (Test-Path `$first)))
Write-Output ('STAMP=' + [int](`$stamp.pid -eq `$PID -and `$stamp.procStart -eq (Get-ProcStartUtc (Get-Process -Id `$PID))))
Set-Stamp `$first `$foreignPid `$foreignStart
Set-Content -LiteralPath (Join-Path `$first 'kept.trx') -Value x
`$null = New-RunDir -RunsRoot `$root -RunId 'gate-fresh'
Write-Output ('KEEPSTAMP=' + [int](((Get-Content -LiteralPath (Join-Path `$first 'owner.json') -Raw | ConvertFrom-Json).pid -eq `$foreignPid) -and (Test-Path (Join-Path `$first 'kept.trx'))))
Set-Stamp `$first `$deadPid `$deadStart
Set-Content -LiteralPath (Join-Path `$first 'stale.trx') -Value x
`$null = New-RunDir -RunsRoot `$root -RunId 'gate-fresh'
Write-Output ('RESTAMP=' + [int](((Get-Content -LiteralPath (Join-Path `$first 'owner.json') -Raw | ConvertFrom-Json).pid -eq `$PID) -and -not (Test-Path (Join-Path `$first 'stale.trx'))))
Remove-Item -LiteralPath `$first -Recurse -Force
foreach (`$n in 1..4) { `$null = Add-Dead "gate-g`$n" (100 - `$n) }
foreach (`$n in 1..3) { `$null = Add-Dead "verify-v`$n" (100 - `$n) }
`$null = Add-Dead 'other-x' 500
`$live = New-RunDir -RunsRoot `$root -RunId 'gate-live'
Set-Stamp `$live `$foreignPid `$foreignStart
(Get-Item -LiteralPath `$live).CreationTimeUtc = (Get-Date).ToUniversalTime().AddMinutes(-900)
`$reused = New-RunDir -RunsRoot `$root -RunId 'gate-reused'
Set-Stamp `$reused `$foreignPid '2001-01-01T00:00:00.0000000Z'
(Get-Item -LiteralPath `$reused).CreationTimeUtc = (Get-Date).ToUniversalTime().AddMinutes(-901)
Remove-OldRunDirs -RunsRoot `$root
Write-Output ('LEFT=' + ((Get-ChildItem -LiteralPath `$root -Directory | Sort-Object Name | ForEach-Object Name) -join ','))
"@
        $out = Get-IsolatedText $wrapper
    } finally {
        Remove-Item -Force $wrapper -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $tmpRoot -ErrorAction SilentlyContinue
        Stop-Process -Id $foreign.Id -Force -ErrorAction SilentlyContinue
    }
    $left = if ($out -match 'LEFT=(.*)') { $Matches[1].Trim() } else { "no LEFT line: $out" }
    $cases += @{ label = 'run dirs: New-RunDir creates <root>/<runId>'; ok = ($out -match 'CREATED=1') }
    $cases += @{ label = 'run dirs: New-RunDir stamps the owner pid and procStart'; ok = ($out -match 'STAMP=1') }
    $cases += @{ label = 'run dirs: a second New-RunDir for the same runId keeps a live owner''s stamp and contents'; ok = ($out -match 'KEEPSTAMP=1') }
    $cases += @{ label = 'run dirs: New-RunDir over a dead owner''s dir restamps it and drops the prior attempt''s files'; ok = ($out -match 'RESTAMP=1') }
    $cases += @{ label = "run dirs: retention keeps the newest 2 per owner kind, keeps a live foreign owner, drops a reused pid and spares other names (left: $left)"
                 ok = ($left -eq 'gate-g3,gate-g4,gate-live,other-x,verify-v2,verify-v3') }
}

# --- stdout contract: FAILED_TEST unchanged, FAILED_MSG added, both pass through the batcher ---
$passMatch = [regex]::Match($src, '\$passThroughPattern = ''([^'']+)''')
$cases += @{ label = 'contract: the batcher pass-through pattern is a named variable'; ok = $passMatch.Success }
if ($passMatch.Success) {
    $pat = $passMatch.Groups[1].Value
    $cases += @{ label = 'contract: FAILED_TEST=<fqn> still passes through'; ok = ('FAILED_TEST={{PROJECT_NAME}}.Tests.Integration.A.B.C' -match $pat) }
    $cases += @{ label = 'contract: FAILED_MSG=<fqn> :: <message> passes through'; ok = ('FAILED_MSG={{PROJECT_NAME}}.Tests.Integration.A.B.C :: Expected 1 but was 2' -match $pat) }
    $cases += @{ label = 'contract: SLOT= and OVERLAP_SIGNATURE= still pass through'; ok = ('SLOT=0/4 source=x' -match $pat -and 'OVERLAP_SIGNATURE=k attempt=1' -match $pat) }
    $cases += @{ label = 'contract: LOG= and STATUS= lines do not pass through'; ok = ('LOG=x' -notmatch $pat -and 'STATUS=DONE  label=x' -notmatch $pat) }
}
$cases += @{ label = 'contract: the batcher prints TRX_DIR=<runsRoot> through the verdict lines'
             ok = ($ibSrc -match [regex]::Escape('$lines.Add("TRX_DIR=$RunsRoot")') -and $src -match '-RunsRoot \$runsRoot') }
$cases += @{ label = 'contract: a standalone batcher mints a verify- run id and runs retention only for a run dir it minted'
             ok = ($src -match [regex]::Escape("'verify-{0}'") -and $src -match 'Remove-OldRunDirs' -and $src -match 'PSBoundParameters\.ContainsKey\(''RunId''\)') }
$gateSrc = Get-Content (Join-Path $here '..\scripts\regression_gate.ps1') -Raw
# The gate's pool children run under this one dir (behaviour: test_regression_gate_held.ps1 G1); the gate no longer invokes the batcher.
$cases += @{ label = 'gate: mints gate-<runId>, passes every pool child that dir as -ResultsRoot, and prints TRX_DIR'
             ok = ($gateSrc -match 'New-RunDir -RunsRoot \$runsParent -RunId "gate-\$runId"' -and $gateSrc -match '\$gpRunDir = \$script:RunDir' -and
                   $gateSrc -match 'Invoke-HeldPool -Units \$Units -ResultsRoot \$gpRunDir' -and $gateSrc -match 'TRX_DIR=' -and $gateSrc -notmatch 'run_integration_batched\.ps1''') }
$cases += @{ label = 'gate: joins each FAILED_TEST with its FAILED_MSG in the detail'; ok = ($gateSrc -match 'FAILED_MSG=') }


# --- A6: IntegrationBatches.ps1 owns units, plan/state/manifest writes, retry selection and diagnosis ------------------
function Invoke-IbChild {
    # Dot-sources the shipped IntegrationBatches.ps1 into a fresh runspace, after $Prelude (which may shadow a cmdlet with a
    # counting function), then runs $Body. Returns stdout joined.
    param([string] $Prelude = '', [string] $Body)
    $f = Join-Path ([System.IO.Path]::GetTempPath()) ("ribib_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8) + '.ps1')
    Set-Content -Path $f -Encoding utf8 -Value @"
`$ErrorActionPreference = 'Stop'
$Prelude
. '$ibPath'
$Body
"@
    try { return Get-IsolatedText $f } finally { Remove-Item -Force $f -ErrorAction SilentlyContinue }
}

$planJson = '[{"label":"Integration_B1","segs":["A"],"expectedSec":50,"filter":"(FullyQualifiedName~Tests.Integration.A.)&","status":"GREEN","passed":4,"failed":0,"elapsed":0,"workWall":0},' +
            '{"label":"Integration_B2","segs":["B"],"expectedSec":40,"filter":"(FullyQualifiedName~Tests.Integration.B.)&","status":"PENDING","passed":0,"failed":0,"elapsed":0,"workWall":0},' +
            '{"label":"Integration_B3","segs":["C"],"expectedSec":30,"filter":"(FullyQualifiedName~Tests.Integration.C.)&","status":"RED","passed":0,"failed":0,"elapsed":0,"workWall":0}]'
if ($ibSrc) {
    $out = Invoke-IbChild -Body @"
`$plan = @('$planJson' | ConvertFrom-Json)
`$units = @(Get-IntegrationUnits -Plan `$plan -CostCeilingMs 300000)
Write-Output ('UNITS=' + ((`$units | ForEach-Object { `$_.label + ':' + `$_.expectSec + ':' + `$_.timeoutMs + ':' + [int][bool]`$_.filter }) -join ','))
"@
    $cases += @{ label = "A6 units: built from the non-green plan rows only, each with label, filter, timeoutMs and expectSec ($out)"
                 ok = ($out -match 'UNITS=Integration_B2:40:180000:1,Integration_B3:30:150000:1$') }

    # The hang cap and the reservation read one basis: a batch whose recorded wall outgrew its unit sum keeps a cap above that wall.
    $out = Invoke-IbChild -Body @"
`$plan = @('$planJson' | ConvertFrom-Json)
`$units = @(Get-IntegrationUnits -Plan `$plan -CostCeilingMs 2000000 -BatchWall @{ B = 245.3 })
`$plan[1].status = 'HANG'
`$retry = @(Select-RetryUnits -Plan `$plan -CostCeilingMs 2000000 -BatchWall @{ B = 245.3 })
Write-Output ('CAPS=' + ((@(`$units) + @(`$retry) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
"@
    $cases += @{ label = "A6 units: the cap follows the larger of the unit sum and the wall recorded for the batch's segments ($out)"
                 ok = ($out -match 'CAPS=Integration_B2:795900,Integration_B3:150000,Integration_B2_retry:795900$') }

    # The ceiling bounds a wedge's cost but never sits under twice a unit's measured time: a 216 s unit under a 300 s ceiling gets 432 s.
    $out = Invoke-IbChild -Body @"
`$units = @(Get-IntegrationUnits -Plan @('[{"label":"Integration_B1","segs":["Floors"],"expectedSec":216,"filter":"f","status":"PENDING"},{"label":"Integration_B2","segs":["B"],"expectedSec":40,"filter":"g","status":"PENDING"}]' | ConvertFrom-Json) -CostCeilingMs 300000)
Write-Output ('CEIL=' + ((`$units | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
"@
    $cases += @{ label = "A6 units: a measured unit past the ceiling keeps twice its time; a small one keeps 60 s + 3x ($out)"
                 ok = ($out -match 'CEIL=Integration_B1:432000,Integration_B2:180000$') }

    # An unmeasured segment is a guess (3 s): it gets a batch of its own, whose hang cap is the cost ceiling. Measured segments pack as before.
    $out = Invoke-IbChild -Body @"
`$man = [pscustomobject]@{ seconds = @{ A = 10.0 }; tests = @{ A = 1 }; batchWall = @{}; counters = @{} }
`$big = [pscustomobject]@{ seconds = @{ A = 40.0 }; tests = @{ A = 1 }; batchWall = @{}; counters = @{} }
`$two = [pscustomobject]@{ seconds = @{ A = 10.0; B = 20.0 }; tests = @{ A = 1; B = 1 }; batchWall = @{}; counters = @{} }
`$three = [pscustomobject]@{ seconds = @{ A = 10.0; B = 20.0; C = 30.0 }; tests = @{ A = 1; B = 1; C = 1 }; batchWall = @{}; counters = @{} }
`$unmeasured = @(New-IntegrationPlan -Segments @('X', 'Y') -Manifest `$man -TargetBatchSec 60 -MaxBatchTests 380)
`$mixed = @(New-IntegrationPlan -Segments @('A', 'X') -Manifest `$man -TargetBatchSec 60 -MaxBatchTests 380)
`$small = @(New-IntegrationPlan -Segments @('A', 'B', 'X') -Manifest `$two -TargetBatchSec 60 -MaxBatchTests 380)
`$measured = @(New-IntegrationPlan -Segments @('A') -Manifest `$man -TargetBatchSec 60 -MaxBatchTests 380)
`$measuredBig = @(New-IntegrationPlan -Segments @('A') -Manifest `$big -TargetBatchSec 60 -MaxBatchTests 380)
`$allMeasured = @(New-IntegrationPlan -Segments @('A', 'B', 'C') -Manifest `$three -TargetBatchSec 45 -MaxBatchTests 380)
Write-Output ('UNMEAS=' + ((@(Get-IntegrationUnits -Plan `$unmeasured -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
Write-Output ('MIXED=' + ((@(Get-IntegrationUnits -Plan `$mixed -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
Write-Output ('SMALL=' + ((@(Get-IntegrationUnits -Plan `$small -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
Write-Output ('MEAS=' + ((@(Get-IntegrationUnits -Plan `$measured -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
Write-Output ('MEASBIG=' + ((@(Get-IntegrationUnits -Plan `$measuredBig -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
Write-Output ('ALLM=' + ((@(Get-IntegrationUnits -Plan `$allMeasured -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
`$hung = @(`$unmeasured | ForEach-Object { `$_.status = 'HANG'; `$_ })
Write-Output ('RETRYU=' + ((@(Select-RetryUnits -Plan `$hung -CostCeilingMs 300000) | ForEach-Object { `$_.label + ':' + `$_.timeoutMs }) -join ','))
"@
    $cases += @{ label = "A6 unmeasured: two unmeasured segments get two batches, each with the cost ceiling, not one batch ($out)"
                 ok = ($out -match '(?m)^UNMEAS=Integration_B1:300000,Integration_B2:300000$') }
    $cases += @{ label = 'A6 unmeasured: a measured segment never shares a batch with an unmeasured one (its batch keeps 120 s)'
                 ok = ($out -match '(?m)^MIXED=Integration_B1:120000,Integration_B2:300000$') }
    $cases += @{ label = 'A6 unmeasured: measured segments that would fit beside an unmeasured one stay out of its batch'
                 ok = ($out -match '(?m)^SMALL=Integration_B1:150000,Integration_B2:300000$') }
    $cases += @{ label = 'A6 unmeasured: a fully measured small batch keeps 120 s'
                 ok = ($out -match '(?m)^MEAS=Integration_B1:120000$') }
    $cases += @{ label = 'A6 unmeasured: a fully measured batch past 120 s keeps 60 s + 3x its expected seconds'
                 ok = ($out -match '(?m)^MEASBIG=Integration_B1:180000$') }
    $cases += @{ label = 'A6 unmeasured: an all-measured plan packs first-fit as before (B1 holds C and A, B2 holds B)'
                 ok = ($out -match '(?m)^ALLM=Integration_B1:180000,Integration_B2:120000$') }
    $cases += @{ label = 'A6 unmeasured: a HANG retry of each unmeasured batch gets the cost ceiling'
                 ok = ($out -match '(?m)^RETRYU=Integration_B1_retry:300000,Integration_B2_retry:300000$') }

    # Results handed back out of order: one plan update, one state write and one manifest write, all from the parent.
    $tmpState = Join-Path ([System.IO.Path]::GetTempPath()) ("ribst_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $tmpState | Out-Null
    try {
        $trxA = Join-Path $tmpState 'a.trx'; $trxC = Join-Path $tmpState 'c.trx'
        Set-Content -Path $trxA -Encoding utf8 -Value '<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results><UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.B.T1" duration="00:00:02.0000000" outcome="Passed" /></Results></TestRun>'
        Set-Content -Path $trxC -Encoding utf8 -Value '<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results><UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.C.T1" duration="00:00:03.0000000" outcome="Passed" /></Results></TestRun>'
        $manifest = Join-Path $tmpState 'durations.json'
        Set-Content -Path $manifest -Encoding utf8 -Value '{"schema_version":3,"units":{"A":{"seconds":50,"tests":4}},"batch_wall":{"B":{"wall":40,"consecutive_failures":1}}}'
        $state = Join-Path $tmpState 'state.json'
        $prelude = @'
$script:Writes = @{}
function Set-Content {
    [CmdletBinding()] param([Parameter(ValueFromPipeline)] $Value, [string] $Path, [string] $LiteralPath, [string] $Encoding, [switch] $NoNewline)
    begin { $buf = [System.Collections.Generic.List[object]]::new() }
    process { $buf.Add($Value) }
    end {
        $p = if ($LiteralPath) { $LiteralPath } else { $Path }
        $script:Writes[$p] = 1 + $(if ($script:Writes.ContainsKey($p)) { $script:Writes[$p] } else { 0 })
        Microsoft.PowerShell.Management\Set-Content -LiteralPath $p -Value ($buf -join "`n") -Encoding utf8
    }
}
'@
        $out = Invoke-IbChild -Prelude $prelude -Body @"
`$plan = @('$planJson' | ConvertFrom-Json)
`$results = @(
    [pscustomobject]@{ label = 'Integration_B3'; status = 'GREEN'; passed = 9; failed = 0; exit = 0; trx = '$trxC'; elapsedSec = 12.5; lockWaitMs = 500; outPath = '' },
    [pscustomobject]@{ label = 'Integration_B2'; status = 'GREEN'; passed = 7; failed = 0; exit = 0; trx = '$trxA'; elapsedSec = 20.0; lockWaitMs = 0; outPath = '' })
Update-IntegrationPlan -Plan `$plan -Results `$results
Save-BatchState -StatePath '$state' -Plan `$plan -TargetBatchSec 60 -TreeDigest 'd1'
`$m = Read-BatchManifest -Path '$manifest'
Write-Output ('PRE=' + `$m.counters.B)
`$counters = Get-UpdatedCounters -Plan `$plan -Counters `$m.counters
`$fresh = Get-FreshDurations -Plan `$plan
Save-BatchManifest -Path '$manifest' -Plan `$plan -Counters `$counters -Fresh `$fresh -AllSegments @('A', 'B', 'C')
Write-Output ('ROWS=' + ((`$plan | ForEach-Object { `$_.label + ':' + `$_.status + ':' + `$_.passed + ':' + `$_.workWall }) -join ','))
Write-Output ('STATEW=' + `$script:Writes['$state'] + ' MANW=' + `$script:Writes['$manifest'])
`$mj = Get-Content -Raw '$manifest' | ConvertFrom-Json
Write-Output ('MAN=' + `$mj.units.B.seconds + ':' + `$mj.units.C.seconds + ':' + `$mj.failure_counters.B + ':' + `$mj.batch_wall.C.wall)
"@
    } finally { Remove-Item -Recurse -Force $tmpState -ErrorAction SilentlyContinue }
    $cases += @{ label = "A6 single writer: out-of-order results update each plan row by label ($($out -split "`n" | Select-String 'ROWS='))"
                 ok = ($out -match 'ROWS=Integration_B1:GREEN:4:0,Integration_B2:GREEN:7:20,Integration_B3:GREEN:9:12') }
    $cases += @{ label = "A6 single writer: one state write and one manifest write, the wall keyed by the batch's segments ($($out -split "`n" | Select-String 'STATEW=')) "
                 ok = ($out -match 'STATEW=1 MANW=1') }
    $cases += @{ label = "A6 single writer: the one manifest write carries fresh durations, reset counters and work walls ($($out -split "`n" | Select-String 'PRE=|MAN='))"
                 ok = ($out -match 'PRE=1') -and ($out -match 'MAN=2:3:0:12') }
    # A green run whose durations cannot be measured says why instead of keeping the old ones in silence.
    $keptDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ribkept_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $keptDir | Out-Null
    try {
        $keptMan = Join-Path $keptDir 'durations.json'
        Set-Content -Path $keptMan -Encoding utf8 -Value '{"schema_version":3,"units":{"A":{"seconds":5,"tests":1}},"batch_wall":{}}'
        $out = Invoke-IbChild -Body @"
`$plan = @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = 'GREEN'; ran = `$true; trx = '$keptDir\absent.trx'; workWall = 3 })
`$fresh = Get-FreshDurations -Plan `$plan
Write-Output ('KEPT=' + (Save-BatchManifest -Path '$keptMan' -Plan `$plan -Counters @{} -Fresh `$fresh -AllSegments @('A')))
"@
    } finally { Remove-Item -Recurse -Force $keptDir -ErrorAction SilentlyContinue }
    $cases += @{ label = "A6 manifest: a green run whose TRX is missing still records its wall and names the missing TRX ($out)"
                 ok = ($out -match 'KEPT=MANIFEST_UPDATED measured=0 total=1 walls=1 partial=Integration_B1:trx-missing') }
    # A manifest with no batch_wall key still records the green batch's wall.
    $noWallDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ribnowall_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $noWallDir | Out-Null
    try {
        $noWallMan = Join-Path $noWallDir 'durations.json'
        Set-Content -Path $noWallMan -Encoding utf8 -Value '{"schema_version":3,"units":{"A":{"seconds":5,"tests":1}}}'
        $out = Invoke-IbChild -Body @"
`$plan = @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = 'GREEN'; ran = `$true; trx = '$noWallDir\absent.trx'; workWall = 3 })
`$fresh = Get-FreshDurations -Plan `$plan
Write-Output ('KEPT=' + (Save-BatchManifest -Path '$noWallMan' -Plan `$plan -Counters @{} -Fresh `$fresh -AllSegments @('A')))
"@
    } finally { Remove-Item -Recurse -Force $noWallDir -ErrorAction SilentlyContinue }
    $cases += @{ label = "A6 manifest: a manifest without batch_wall still records the green batch's wall ($out)"
                 ok = ($out -match 'KEPT=MANIFEST_UPDATED measured=0 total=1 walls=1 partial=Integration_B1:trx-missing') }
    # A red run still measures the batches that went GREEN, and a red batch's work wall is not recorded.
    $redDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ribred_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $redDir | Out-Null
    try {
        $redTrx = Join-Path $redDir 'b.trx'
        Set-Content -Path $redTrx -Encoding utf8 -Value '<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results><UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.B.T1" duration="00:00:04.0000000" outcome="Passed" /></Results></TestRun>'
        $redMan = Join-Path $redDir 'durations.json'
        Set-Content -Path $redMan -Encoding utf8 -Value '{"schema_version":3,"units":{"A":{"seconds":5,"tests":1}},"batch_wall":{}}'
        $out = Invoke-IbChild -Body @"
`$plan = @(
    [pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = 'GREEN'; ran = `$true; trx = '$redTrx'; workWall = 6 },
    [pscustomobject]@{ label = 'Integration_B2'; segs = @('B'); status = 'RED'; ran = `$true; trx = '$redDir\absent.trx'; workWall = 90 })
`$fresh = Get-FreshDurations -Plan `$plan
Write-Output ('REDRUN=' + (Save-BatchManifest -Path '$redMan' -Plan `$plan -Counters @{} -Fresh `$fresh -AllSegments @('A', 'B')))
`$mj = Get-Content -Raw '$redMan' | ConvertFrom-Json
Write-Output ('REDMAN=' + `$mj.units.B.seconds + ':' + `$mj.units.A.seconds + ':' + (`$mj.batch_wall.PSObject.Properties.Name -join ','))
"@
    } finally { Remove-Item -Recurse -Force $redDir -ErrorAction SilentlyContinue }
    $cases += @{ label = "A7 red run: the GREEN batch's units are measured and its wall recorded, the red batch's wall is not ($out)"
                 ok = ($out -match '(?m)^REDMAN=4:5:A$') }
    $cases += @{ label = "A7 red run: the manifest update line names the measured units ($out)"
                 ok = ($out -match 'REDRUN=MANIFEST_UPDATED measured=1 ') }
    $gateSrc = Get-Content (Join-Path $here '..\scripts\regression_gate.ps1') -Raw
    $cases += @{ label = 'A7 wiring: neither the batcher nor the gate measures only on an exit-0 verdict'
                 ok = (-not (($src + $gateSrc) -match [regex]::Escape('if ($verdict.Exit -eq 0) { Get-FreshDurations'))) }

    # An oversized segment (AI: 444 tests > 380) splits by sub-namespace: one unit per sub, plus a remainder unit that
    # excludes every sub. Namespaces are read from the .cs files, so the split follows the filter the tests match.
    $splitRepo = Join-Path ([System.IO.Path]::GetTempPath()) ("ribsplit_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
        foreach ($f in @(@('AI\Casting\A.cs', 'Game.Tests.Integration.AI.Casting'), @('AI\HSM\Wizard\W.cs', 'Game.Tests.Integration.AI.HSM.Wizard'),
                         @('AI\Root.cs', 'Game.Tests.Integration.AI'), @('AI\Steering\S.cs', 'Game.Tests.Integration.AI.Steering'))) {
            $p = Join-Path $splitRepo ('Tests\Integration\' + $f[0])
            New-Item -ItemType Directory -Force -Path (Split-Path $p) | Out-Null
            Set-Content -Path $p -Encoding utf8 -Value ("namespace " + $f[1] + "`n{`n[TestSuite]`npublic class C { }`n}")
        }
        # A namespace named only inside a block comment is no sub-namespace: the catalog blanks comments first.
        Set-Content -Path (Join-Path $splitRepo 'Tests\Integration\AI\Casting\Note.cs') -Encoding utf8 -Value ("/*`nnamespace Game.Tests.Integration.AI.Ghost`n*/`nnamespace Game.Tests.Integration.AI.Casting`n{`n[TestSuite]`npublic class N { }`n}")
        $trxSteer = Join-Path $splitRepo 'steer.trx'
        $trxRoot = Join-Path $splitRepo 'root.trx'
        Set-Content -Path $trxSteer -Encoding utf8 -Value '<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results><UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.AI.Steering.SteerTests.T1" duration="00:00:04.0000000" outcome="Passed" /></Results></TestRun>'
        Set-Content -Path $trxRoot -Encoding utf8 -Value '<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results><UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.AI.RootTests.T2" duration="00:00:02.0000000" outcome="Passed" /></Results></TestRun>'
        $out = Invoke-IbChild -Body @"
`$man = [pscustomobject]@{ seconds = @{ AI = 180.0; 'AI.Steering' = 90.0; Combat = 40.0 }; tests = @{ AI = 444; 'AI.Steering' = 300; Combat = 191 }; batchWall = @{}; counters = @{} }
`$subs = Get-IntegrationSubUnits -Repo '$splitRepo' -Segments @('AI', 'Combat') -Manifest `$man -MaxBatchTests 380
Write-Output ('SUBU=' + ((`$subs.Keys | Sort-Object | ForEach-Object { `$_ + ':' + (`$subs[`$_] -join '+') }) -join ','))
`$plan = @(New-IntegrationPlan -Segments @('AI', 'Combat') -Manifest `$man -TargetBatchSec 60 -MaxBatchTests 380 -SubUnits `$subs)
Write-Output ('SEGS=' + ((`$plan | ForEach-Object { `$_.segs -join '+' } | Sort-Object) -join ','))
Write-Output ('CASTB=' + ((`$plan | Where-Object { `$_.segs -contains 'AI.Casting' } | ForEach-Object { `$_.segs -join '+' }) -join ','))
Write-Output ('REMF=' + (`$plan | Where-Object { `$_.segs -eq 'AI' }).filter)
Write-Output ('STEERF=' + (`$plan | Where-Object { `$_.segs -eq 'AI.Steering' }).filter)
`$steer = @(Get-TrxUnitDurations -Path '$splitRepo\steer.trx' -SubUnits `$subs)
`$root = @(Get-TrxUnitDurations -Path '$splitRepo\root.trx' -SubUnits `$subs)
Write-Output ('TRXKEYS=' + ((@(`$steer[0].Keys) + @(`$root[0].Keys) | Sort-Object) -join ','))
`$rows = @(
    [pscustomobject]@{ label = 'Integration_B1'; segs = @('AI'); status = 'GREEN'; ran = `$true; trx = '$splitRepo\root.trx'; workWall = 3 },
    [pscustomobject]@{ label = 'Integration_B2'; segs = @('AI.Steering'); status = 'GREEN'; ran = `$true; trx = '$splitRepo\steer.trx'; workWall = 5 })
`$fresh = Get-FreshDurations -Plan `$rows
Write-Output ('FRESH=' + ((`$fresh.durations.Keys | Sort-Object | ForEach-Object { `$_ + ':' + `$fresh.durations[`$_].seconds }) -join ','))
`$retryMan = '$splitRepo\retry_durations.json'
Write-Manifest -Path `$retryMan -Units @{ AI = [pscustomobject]@{ seconds = 180.0; tests = 144 }; 'AI.Steering' = [pscustomobject]@{ seconds = 90.0; tests = 300 } } -BatchWalls @{} -Counters @{}
`$retryRows = @(
    [pscustomobject]@{ label = 'Integration_B1'; segs = @('AI'); status = 'GREEN'; ran = `$true; trx = '$splitRepo\root.trx'; workWall = 3 },
    [pscustomobject]@{ label = 'Integration_B2'; segs = @('AI.Steering'); status = 'PENDING'; ran = `$false; trx = ''; workWall = 0 })
`$null = Save-BatchManifest -Path `$retryMan -Plan `$retryRows -Counters @{} -Fresh (Get-FreshDurations -Plan `$retryRows) -AllSegments @('AI', 'Combat')
Write-Output ('RETRYKEYS=' + (((Get-Content -Raw `$retryMan | ConvertFrom-Json).units.PSObject.Properties.Name | Sort-Object) -join ','))
"@
    } finally { Remove-Item -Recurse -Force $splitRepo -ErrorAction SilentlyContinue }
    $cases += @{ label = "A8 split: the sub-namespaces of an oversized segment are found from the .cs namespaces ($out)"
                 ok = ($out -match '(?m)^SUBU=AI:Casting\+HSM\+Steering$') }
    $cases += @{ label = 'A8 split: each sub is its own unit and the oversized segment keeps a remainder unit; the small segment stays whole'
                 ok = ($out -match '(?m)^SEGS=AI,AI\.Casting,AI\.HSM,AI\.Steering,Combat$') }
    $cases += @{ label = 'A8 split: a sub unit with no manifest entry gets its own batch'
                 ok = ($out -match '(?m)^CASTB=AI\.Casting$') }
    $cases += @{ label = 'A8 split: the remainder filter excludes every sub namespace, so the units partition the segment'
                 ok = ($out -match '(?m)^REMF=\(FullyQualifiedName~Tests\.Integration\.AI\.\)&FullyQualifiedName!~Tests\.Integration\.AI\.Casting\.&FullyQualifiedName!~Tests\.Integration\.AI\.HSM\.&FullyQualifiedName!~Tests\.Integration\.AI\.Steering\.\r?$') }
    $cases += @{ label = 'A8 split: a sub unit filters on its own namespace'
                 ok = ($out -match '(?m)^STEERF=\(FullyQualifiedName~Tests\.Integration\.AI\.Steering\.\)\r?$') }
    $cases += @{ label = 'A8 split: the TRX parser keys sub-namespace tests as seg.sub and the rest as the segment'
                 ok = ($out -match '(?m)^TRXKEYS=AI,AI\.Steering$') }
    $cases += @{ label = 'A8 split: a green run measures each split unit under its own key'
                 ok = ($out -match '(?m)^FRESH=AI:2,AI\.Steering:4$') }
    $cases += @{ label = "A8 split: a retry that reruns only the remainder keeps the subs it did not run ($out)"
                 ok = ($out -match '(?m)^RETRYKEYS=AI,AI\.Steering$') }
    $wrapperSrc = Get-Content (Join-Path $here '..\scripts\run_test_suite.ps1') -Raw
    $poolSrc2 = Get-Content (Join-Path $here '..\scripts\RunPool.ps1') -Raw
    $cases += @{ label = 'A6 single writer: children never write plan, state or manifest (no writer in the wrapper or the pool)'
                 ok = (-not (($wrapperSrc + $poolSrc2) -match 'integration_batches\.json|integration_batch_durations\.json|Save-BatchState|Save-BatchManifest')) }

    # Retry selection returns units and launches nothing.
    $prelude = @'
$script:Launches = 0
function Invoke-RunPool { $script:Launches++ }
function Start-SuiteChild { $script:Launches++ }
function Start-Process { $script:Launches++ }
'@
    $retryPlan = '[{"label":"Integration_B1","segs":["A"],"expectedSec":50,"filter":"f1","status":"RED"},{"label":"Integration_B2","segs":["B"],"expectedSec":40,"filter":"f2","status":"HANG"},' +
                 '{"label":"Integration_B3","segs":["C"],"expectedSec":30,"filter":"f3","status":"SILENT_SKIP"},{"label":"Integration_B4","segs":["D"],"expectedSec":20,"filter":"f4","status":"GREEN"},' +
                 '{"label":"Integration_B5","segs":["E"],"expectedSec":10,"filter":"f5","status":"LOCKED"}]'
    $out = Invoke-IbChild -Prelude $prelude -Body @"
`$units = @(Select-RetryUnits -Plan @('$retryPlan' | ConvertFrom-Json) -CostCeilingMs 300000)
Write-Output ('RETRY=' + ((`$units | ForEach-Object { `$_.label + '<' + `$_.of + ':' + `$_.filter }) -join ','))
Write-Output ('LAUNCHES=' + `$script:Launches)
"@
    $cases += @{ label = "A6 retry: a planted HANG and SILENT_SKIP unit are returned; RED, GREEN and LOCKED are not ($($out -split "`n" | Select-String 'RETRY='))"
                 ok = ($out -match '(?m)^RETRY=Integration_B2_retry<Integration_B2:f2,Integration_B3_retry<Integration_B3:f3$') }
    $cases += @{ label = 'A6 retry: selection launches nothing'; ok = ($out -match 'LAUNCHES=0') }

    # A crashed unit (a Godot FATAL that leaves no TRX) retries exactly like a hang.
    $crashPlan = '[{"label":"Integration_B6","segs":["F"],"expectedSec":40,"filter":"f6","status":"NO_TRX"},{"label":"Integration_B7","segs":["G"],"expectedSec":30,"filter":"f7","status":"RED"},' +
                 '{"label":"Integration_B8","segs":["H"],"expectedSec":20,"filter":"f8","status":"NO_OUTPUT"}]'
    $crashOut = Invoke-IbChild -Body @"
`$units = @(Select-RetryUnits -Plan @('$crashPlan' | ConvertFrom-Json) -CostCeilingMs 300000)
Write-Output ('RETRY=' + ((`$units | ForEach-Object { `$_.label + '<' + `$_.of + ':' + `$_.filter }) -join ','))
Write-Output (Format-RetryNoTrxLine -Plan @('$crashPlan' | ConvertFrom-Json))
"@
    $cases += @{ label = "G6 retry: a NO_TRX unit is retried; RED and NO_OUTPUT are not ($($crashOut -split "`n" | Select-String 'RETRY='))"
                 ok = ($crashOut -match '(?m)^RETRY=Integration_B6_retry<Integration_B6:f6$') }
    $cases += @{ label = 'G6 count: the retry line counts the NO_TRX units in the plan'; ok = ($crashOut -match '(?m)^RETRY_NO_TRX=1$') }
}
$poolPathR = Join-Path $here '..\scripts\RunPool.ps1'
$tagCmd = ". '$poolPathR'; `$a = Get-RunTag -Label 'Integration_B2'; `$b = Get-RunTag -Label 'Integration_B2_retry'; " +
    "`$da = Split-Path (Get-SuiteChildOutPath -ResultsRoot 'R' -Label 'Integration_B2'); `$db = Split-Path (Get-SuiteChildOutPath -ResultsRoot 'R' -Label 'Integration_B2_retry'); " +
    "Write-Output ('TAGS=' + [int](`$a -ne `$b) + ' DIRS=' + [int](`$da -ne `$db))"
$tagOut = (& pwsh -NoProfile -Command $tagCmd 2>&1) -join "`n"
$cases += @{ label = "A6 retry: a retry unit's derived tag and run dir differ from the original unit's ($tagOut)"; ok = ($tagOut -match 'TAGS=1 DIRS=1') }

# --- A6 end to end: the shipped batcher in a sandbox checkout whose run_test_suite.ps1 is a stub --------------------------
$sb = Join-Path ([System.IO.Path]::GetTempPath()) ("ribsb_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
try {
    $sbScripts = Join-Path $sb 'repo\.claude\scripts'
    New-Item -ItemType Directory -Force -Path $sbScripts | Out-Null
    # The batcher derives its gate execution identity from the harness root, so the sandbox plants the gate's code
    # inventory: a run whose identity is unknown refuses its own -RetryOnly, and a real checkout always holds this
    # code. The stub below then replaces run_test_suite.ps1.
    . (Join-Path $here '_gate_fixture.ps1')
    Copy-GateCodeSet -From (Join-Path $here '..') -To (Join-Path $sb 'repo\.claude')
    Get-ChildItem -LiteralPath $sbScripts -Filter '*.pin.ps1' | Remove-Item -Force
    foreach ($seg in 'Alpha', 'Beta', 'Gamma', 'Delta') { New-Item -ItemType Directory -Force -Path (Join-Path $sb "repo\Tests\Integration\$seg") | Out-Null }
    # Target 60 s: Alpha 50 -> B1, Beta 40 -> B2, Gamma 30 -> B3, Delta 20 joins B2 (60). Plan order B1, B2, B3 is not
    # longest-first (B2 is the longest), so a width-1 run in plan order shows the batcher kept its order.
    $sbManifest = '{"schema_version":3,"units":{"Alpha":{"seconds":50,"tests":2},"Beta":{"seconds":40,"tests":2},"Gamma":{"seconds":30,"tests":2},"Delta":{"seconds":20,"tests":2}},"batch_wall":{}}'
    Set-Content -Path (Join-Path $sb 'repo\Tests\integration_batch_durations.json') -Encoding utf8 -Value $sbManifest
    Set-Content -Path (Join-Path $sb 'repo\Tests\regression_baseline.json') -Encoding utf8 -Value '{"suites":{"Integration":{"passed":8}},"silent_skip_sentinels":{"Integration_min":1}}'
    $calls = Join-Path $sb 'calls.log'
    Set-Content -Path (Join-Path $sbScripts 'run_test_suite.ps1') -Encoding utf8 -Value @"
param([string] `$Filter, [string] `$Label, [int] `$TimeoutMs, [string] `$ResultsRoot, [switch] `$IgnoreEditor, [switch] `$HeldCheckout, [switch] `$RecompilePass, [switch] `$NoBuild)
Add-Content -LiteralPath '$calls' -Value (`$Label + '|' + ((`$PSBoundParameters.Keys | Sort-Object) -join ',') + '|' + (`$args -join ' '))
if (`$Label -eq 'Integration_B2') { Write-Output 'LOCKWAIT_MS=0'; Write-Output "STATUS=HANG  label=`$Label"; exit 124 }
`$segs = @([regex]::Matches(`$Filter, 'Tests\.Integration\.(\w+)\.') | ForEach-Object { `$_.Groups[1].Value })
`$dir = Join-Path `$ResultsRoot `$Label; New-Item -ItemType Directory -Force -Path `$dir | Out-Null
`$trx = Join-Path `$dir "`$Label.trx"
`$rows = (`$segs | ForEach-Object { '<UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.' + `$_ + '.T1" duration="00:00:01.0000000" outcome="Passed" /><UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.' + `$_ + '.T2" duration="00:00:01.0000000" outcome="Passed" />' }) -join ''
Set-Content -LiteralPath `$trx -Encoding utf8 -Value ('<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>' + `$rows + '</Results></TestRun>')
`$n = 2 * `$segs.Count
Write-Output 'LOCKWAIT_MS=0'; Write-Output "TRX=`$trx"; Write-Output "STATUS=DONE  label=`$Label  exit=0  elapsed=0.2s  attempts=1"
Write-Output "Passed!  - Failed:     0, Passed:     `$n, Skipped:     0, Total:     `$n"
exit 0
"@
    # A git checkout, so the batcher can derive the tree digest -RetryOnly binds prior greens to.
    $sbRepo = Join-Path $sb 'repo'
    & git -C $sbRepo init -q 2>$null | Out-Null
    & git -C $sbRepo -c user.name=proof -c user.email=proof@example.invalid add -A 2>$null | Out-Null
    & git -C $sbRepo -c user.name=proof -c user.email=proof@example.invalid commit -q -m fixture 2>$null | Out-Null
    $sbOut = (& pwsh -NoProfile -File (Join-Path $sbScripts 'run_integration_batched.ps1') -Repo $sbRepo -IgnoreEditor 2>&1) -join "`n"
    $sbCode = $LASTEXITCODE
    $callLines = if (Test-Path $calls) { @(Get-Content $calls) } else { @() }
    $order = @($callLines | ForEach-Object { ($_ -split '\|')[0] }) -join ','
    $state = Join-Path $sb 'repo\.claude\scratch\test_runs\integration_batches.json'
    $stateRows = if (Test-Path $state) { ((Get-Content $state -Raw | ConvertFrom-Json).batches | ForEach-Object { "$($_.label):$($_.status)" }) -join ',' } else { 'no state' }
    $tail = ($sbOut -split "`n" | Select-Object -Last 6) -join ' / '
    # The green run rewrote the manifest with measured durations, which re-bins the plan; a run that leaves work for
    # -RetryOnly writes no fresh durations, so the retry sees the plan the state file was saved under.
    Set-Content -Path (Join-Path $sb 'repo\Tests\integration_batch_durations.json') -Encoding utf8 -Value $sbManifest
    $roOut = (& pwsh -NoProfile -File (Join-Path $sbScripts 'run_integration_batched.ps1') -Repo $sbRepo -IgnoreEditor -RetryOnly 2>&1) -join "`n"
    $roCode = $LASTEXITCODE
    $roCalls = if (Test-Path $calls) { @(Get-Content $calls).Count - $callLines.Count } else { -1 }
    $cases += @{ label = "A6 e2e: the standalone batcher finishes green through the pool (exit=$sbCode; $tail)"
                 ok = ($sbCode -eq 0 -and $sbOut -match 'COMPLETENESS=OK' -and $sbOut -match '(?m)^STATUS=DONE' -and $sbOut -match 'TOTAL passed=8 failed=0') }
    $cases += @{ label = "A6 e2e: width 1 keeps the plan order, then retries the HANG unit under its _retry label (order=$order)"
                 ok = ($order -eq 'Integration_B1,Integration_B2,Integration_B3,Integration_B2_retry') }
    $cases += @{ label = "A6 e2e: the retried unit ends GREEN in the state file ($stateRows)"
                 ok = ($stateRows -eq 'Integration_B1:GREEN,Integration_B2:GREEN,Integration_B3:GREEN') }
    $cases += @{ label = 'A6 e2e: without a pin beside the scripts no child is held; every child gets -IgnoreEditor and -ResultsRoot'
                 ok = ($callLines.Count -eq 4 -and -not ($callLines | Where-Object { $_ -match 'HeldCheckout|RecompilePass|NoBuild|no-build' }) -and
                       -not ($callLines | Where-Object { ($_ -split '\|')[1] -notmatch 'IgnoreEditor' -or ($_ -split '\|')[1] -notmatch 'ResultsRoot' })) }
    $cases += @{ label = 'A6 e2e: every child writes under TestResults/runs/verify-<timestamp>/ and the batcher prints that TRX_DIR'
                 ok = ($sbOut -match 'TRX_DIR=.*TestResults[\\/]runs[\\/]verify-\d{8}-\d{6}' -and (Test-Path (Join-Path (Join-Path (Join-Path $sb 'repo') 'TestResults') 'runs'))) }
    $roTail = ($roOut -split "`n" | Select-Object -Last 4) -join ' / '
    $cases += @{ label = "F14 standalone -RetryOnly on the unchanged tree keeps every prior green and launches nothing (exit=$roCode launched=$roCalls; $roTail)"
                 ok = ($roCode -eq 0 -and $roCalls -eq 0 -and $roOut -notmatch 'RETRY_ONLY_IGNORED' -and $roOut -match 'TOTAL passed=8 failed=0' -and $roOut -match 'COMPLETENESS=OK') }
} finally {
    Remove-Item -Recurse -Force $sb -ErrorAction SilentlyContinue
}
# --- the held run: the shipped batcher in a checkout with a pin beside its scripts, a fake dotnet, a stub importer and a stub
# run_test_suite.ps1 whose behaviour per label each scenario plants. Each scenario has its own checkout and TEMP, so they run
# side by side. -----------------------------------------------------------------------------------------------------------
$hb = Join-Path ([System.IO.Path]::GetTempPath()) ("ribhb_" + [System.Guid]::NewGuid().ToString('N').Substring(0, 8))
try {
    $tpl = Join-Path $hb 'template'
    $tplRepo = Join-Path $tpl 'repo'
    $tplScripts = Join-Path $tplRepo '.claude\scripts'
    $hbBin = Join-Path $hb 'bin'
    New-Item -ItemType Directory -Force -Path $tplScripts, $hbBin | Out-Null
    . (Join-Path $here '_gate_fixture.ps1')
    Copy-GateCodeSet -From (Join-Path $here '..') -To (Join-Path $tplRepo '.claude')
    Get-ChildItem -LiteralPath $tplScripts -Filter '*.pin.ps1' | Remove-Item -Force
    Set-Content -Path (Join-Path $tplScripts 'proof.pin.ps1') -Encoding utf8 -Value @'
function Test-GdUnitRecompileSkipSupport { param([string] $Repo) -not (Test-Path -LiteralPath (Join-Path $Repo '..\plan\pin_unsupported')) }
function Get-GateTargetPinRequirement { 'the proof pin' }
'@
    foreach ($seg in 'Alpha', 'Beta') { New-Item -ItemType Directory -Force -Path (Join-Path $tplRepo "Tests\Integration\$seg") | Out-Null }
    New-Item -ItemType Directory -Force -Path (Join-Path $tplRepo 'Tests\Logic') | Out-Null
    # Alpha 50 s and Beta 40 s at target 60: two batches.
    Set-Content -Path (Join-Path $tplRepo 'Tests\integration_batch_durations.json') -Encoding utf8 -Value '{"schema_version":3,"units":{"Alpha":{"seconds":50,"tests":2},"Beta":{"seconds":40,"tests":2}},"batch_wall":{}}'
    Set-Content -Path (Join-Path $tplRepo 'Tests\regression_baseline.json') -Encoding utf8 -Value '{"suites":{"Integration":{"passed":4,"duration_sec":90}},"silent_skip_sentinels":{"Integration_min":1}}'
    Set-Content -Path (Join-Path $tplRepo 'Tests\tracked.txt') -Encoding utf8 -Value 'as committed'
    Set-Content -Path (Join-Path $tplRepo '.runsettings') -Encoding utf8 -Value '<RunSettings />'
    Set-Content -Path (Join-Path $tplRepo '.gitignore') -Encoding utf8 -Value ".godot/`n.claude/`nTestResults/`n.runsettings"
    Set-Content -Path (Join-Path $hbBin 'dotnet.ps1') -Encoding utf8 -Value @'
$plan = Join-Path (Split-Path $args[1]) 'plan'
Add-Content -LiteralPath (Join-Path $plan 'builds.log') -Value ($args -join ' ')
if (Test-Path -LiteralPath (Join-Path $plan 'build_fails')) { 'planted : error CS0103: planted'; exit 1 }
exit 0
'@
    # The import writes a sidecar beside a new asset, as the engine does.
    Set-Content -Path (Join-Path $tplScripts 'engine_import.py') -Encoding utf8 -Value @'
import pathlib, sys
root = pathlib.Path(__file__).resolve().parents[3]
plan = root / 'plan'
with open(plan / 'imports.log', 'a', encoding='utf-8') as log:
    log.write(' '.join(sys.argv[1:]) + '\n')
if (plan / 'import_fails').exists():
    print('IMPORT=FAILED exit=7 reason=planted')
    sys.exit(1)
if (plan / 'sidecar').exists():
    (root / 'repo' / 'Tests' / 'planted.png.import').write_text('[remap]\n', encoding='utf-8')
print('IMPORT=CURRENT')
'@
    # A label's planted behaviour is the file mode_<label> in the plan folder; none means a green run of two tests a segment
    # (three for a filter that names none). 'meet:<label>' waits for that label's child to be running. Each call is its
    # own file, named by its time, because children run side by side.
    Set-Content -Path (Join-Path $tplScripts 'run_test_suite.ps1') -Encoding utf8 -Value @'
param([string] $Filter, [string] $Label, [int] $TimeoutMs, [string] $ResultsRoot, [switch] $IgnoreEditor, [switch] $HeldCheckout,
      [switch] $RecompilePass, [string] $Repo, [string] $Verbosity, [string] $RunMode, [long] $LockWaitMs)
$plan = Join-Path $PSScriptRoot '..\..\..\plan'
Set-Content -LiteralPath (Join-Path $plan "call_$([DateTime]::UtcNow.Ticks)_$Label") -Value "$Label|held=$([int]$HeldCheckout.IsPresent)|pass=$([int]$RecompilePass.IsPresent)"
$mode = if (Test-Path -LiteralPath (Join-Path $plan "mode_$Label")) { (Get-Content -LiteralPath (Join-Path $plan "mode_$Label") -Raw).Trim() } else { 'green' }
if ($mode -like 'meet:*') {
    Set-Content -LiteralPath (Join-Path $plan "up_$Label") -Value x
    $other = Join-Path $plan "up_$($mode.Substring(5))"
    $until = (Get-Date).AddSeconds(90)
    while (-not (Test-Path -LiteralPath $other) -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 200 }
    $mode = if (Test-Path -LiteralPath $other) { 'green' } else { 'red' }
}
if ($mode -eq 'hang') { Write-Output "STATUS=HANG  label=$Label"; exit 124 }
if ($mode -eq 'locked') { Write-Output "STATUS=LOCK_TIMEOUT  label=$Label  lock=runtime-slots"; exit 125 }
if ($mode -eq 'edit') { Set-Content -LiteralPath (Join-Path $Repo 'Tests\tracked.txt') -Value 'a peer edit' }
$segs = @([regex]::Matches($Filter, '(?<!!~)Tests\.Integration\.(\w+)\.') | ForEach-Object { $_.Groups[1].Value })
$n = if ($mode -eq 'zero') { 0 } elseif ($segs.Count) { 2 * $segs.Count } else { 3 }
$dir = Join-Path $ResultsRoot $Label; New-Item -ItemType Directory -Force -Path $dir | Out-Null
$trx = Join-Path $dir "$Label.trx"
Set-Content -LiteralPath $trx -Encoding utf8 -Value '<?xml version="1.0"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results /></TestRun>'
if ($mode -eq 'silent') { Write-Output 'WARN=SILENT_SKIP_SIGNATURE  signature=planted' }
$failed = if ($mode -eq 'red') { 1 } else { 0 }
Write-Output "TRX=$trx"; Write-Output "STATUS=DONE  label=$Label  exit=$failed  elapsed=0.2s  attempts=1"
Write-Output "Passed!  - Failed:     $failed, Passed:     $n, Skipped:     0, Total:     $n"
if ($failed) { Write-Output 'FAILED_TEST=Planted.Red' }
exit $failed
'@
    foreach ($g in @(, @('init', '-q')) + @(, @('add', '-A')) + @(, @('commit', '-q', '-m', 'fixture'))) {
        & git -C $tplRepo -c user.name=proof -c user.email=proof@example.invalid @g 2>$null | Out-Null
    }
    $hbPwsh = & { . (Join-Path $here '..\scripts\GodotProcess.ps1'); Get-PwshStart }

    function New-Sandbox {
        param([string] $Name)
        $d = Join-Path $hb $Name
        Copy-Item -LiteralPath $tpl -Destination $d -Recurse -Force
        New-Item -ItemType Directory -Force -Path (Join-Path $d 'plan'), (Join-Path $d 'tmp') | Out-Null
        $d
    }
    # A stamp the real writer's own snapshot matches.
    function Set-Stamp {
        param([string] $Sandbox)
        $repo = Join-Path $Sandbox 'repo'
        $scripts = Join-Path $repo '.claude\scripts'
        New-Item -ItemType Directory -Force -Path (Join-Path $repo '.godot') | Out-Null
        $cmd = ". '$scripts\GodotProcess.ps1'; . '$scripts\RuntimeSlots.ps1'; `$s = Get-RecompileSnapshot -Repo '$repo'; " +
            "Write-SlotRecord -RecordDir '$repo\.godot' -Name 'gdunit4-recompiled' -Record ([ordered]@{ schema = 1; checkout = [IO.Path]::GetFullPath('$repo').TrimEnd('\','/'); completedUtc = (Get-Date).ToUniversalTime().ToString('o'); snapshot = `$s })"
        $null = & pwsh -NoProfile -Command $cmd 2>&1
    }
    # Starts the sandbox's batcher over a fresh plant: $Modes is label -> behaviour, $Flags are plan files that only need to
    # exist. Receive-Batcher returns what it did.
    function Start-Batcher {
        param([string] $Sandbox, [hashtable] $Modes = @{}, [string[]] $Flags = @(), [string[]] $BatcherArgs = @())
        $plan = Join-Path $Sandbox 'plan'
        Get-ChildItem -LiteralPath $plan | Remove-Item -Force
        foreach ($k in $Modes.Keys) { Set-Content -LiteralPath (Join-Path $plan "mode_$k") -Value $Modes[$k] }
        foreach ($f in $Flags) { Set-Content -LiteralPath (Join-Path $plan $f) -Value x }
        $repo = Join-Path $Sandbox 'repo'
        $psi = [System.Diagnostics.ProcessStartInfo]::new($hbPwsh.FilePath)
        foreach ($a in @($hbPwsh.Lead) + @('-NoProfile', '-File', (Join-Path $repo '.claude\scripts\run_integration_batched.ps1'), '-Repo', $repo, '-IgnoreEditor') + $BatcherArgs) {
            if ($a) { [void] $psi.ArgumentList.Add($a) }
        }
        $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
        $psi.Environment['TEMP'] = Join-Path $Sandbox 'tmp'
        $psi.Environment['TMP'] = Join-Path $Sandbox 'tmp'
        $psi.Environment['PATH'] = $hbBin + [IO.Path]::PathSeparator + $env:PATH
        $psi.Environment['HARNESS_SLOT_BUDGET'] = '1'
        [void] $psi.Environment.Remove('GODOT_BIN')
        $p = [System.Diagnostics.Process]::Start($psi)
        [pscustomobject]@{ proc = $p; sandbox = $Sandbox; out = $p.StandardOutput.ReadToEndAsync(); err = $p.StandardError.ReadToEndAsync() }
    }
    function Receive-Batcher {
        param($Run)
        $Run.proc.WaitForExit()
        $plan = Join-Path $Run.sandbox 'plan'
        $out = ($Run.out.Result + "`n" + $Run.err.Result) -replace "`r", ''
        $read = { param($f) if (Test-Path (Join-Path $plan $f)) { @(Get-Content (Join-Path $plan $f)) } else { @() } }
        [pscustomobject]@{ out = $out; code = $Run.proc.ExitCode; builds = @(& $read 'builds.log'); imports = @(& $read 'imports.log')
                           calls = @(Get-ChildItem -LiteralPath $plan -Filter 'call_*' | Sort-Object Name | ForEach-Object { (Get-Content -LiteralPath $_.FullName -Raw).Trim() })
                           state = Test-Path (Join-Path $Run.sandbox 'repo\.claude\scratch\test_runs\integration_batches.json')
                           stamp = Test-Path (Join-Path $Run.sandbox 'repo\.godot\gdunit4-recompiled.json')
                           tail = ((($out.TrimEnd() -split "`n") | Select-Object -Last 8) -join ' / ') }
    }
    $logic = @('-LogicFilter', 'FullyQualifiedName~Tests.Logic.Alpha', '-LogicLabel', 'verify-logic')

    # name -> how its first run is planted. 'stamped' plants a current recompile stamp first.
    $scenarios = [ordered]@{
        pool     = @{ Modes = @{ Integration_B1 = 'meet:Integration_B2'; Integration_B2 = 'meet:Integration_B1' }; Flags = @('sidecar'); BatcherArgs = $logic }
        hang     = @{ stamped = $true; Modes = @{ 'verify-logic' = 'hang'; 'verify-logic_retry' = 'hang' }; BatcherArgs = $logic }
        locked   = @{ stamped = $true; Modes = @{ 'verify-logic' = 'locked' }; BatcherArgs = $logic }
        kept     = @{ stamped = $true }
        moved    = @{ stamped = $true }
        edit     = @{ stamped = $true; Modes = @{ Integration_B1 = 'edit' } }
        nomatch  = @{ stamped = $true; BatcherArgs = @('-Only', 'Nothing') + $logic }
        silent   = @{ Modes = @{ Sanity = 'silent' } }
        zero     = @{ Modes = @{ Sanity = 'zero' } }
        red      = @{ Modes = @{ Sanity = 'red' } }
        nobuild  = @{ Flags = @('build_fails') }
        noimport = @{ Flags = @('import_fails') }
        sole     = @{ BatcherArgs = @('-NoIntegration') + $logic }
        oldpin   = @{ Flags = @('pin_unsupported') }
    }
    $jobs = if ($env:HARNESS_CASE_JOBS -match '^\d+$' -and [int] $env:HARNESS_CASE_JOBS -gt 0) { [int] $env:HARNESS_CASE_JOBS } else { 4 }
    $live = [System.Collections.Generic.List[object]]::new()
    $got = @{}
    $sandboxes = @{}
    foreach ($name in $scenarios.Keys) {
        while (@($live | Where-Object { -not $_.run.proc.HasExited }).Count -ge $jobs) { Start-Sleep -Milliseconds 200 }
        $s = $scenarios[$name]
        $sandboxes[$name] = New-Sandbox $name
        if ($s['stamped']) { Set-Stamp $sandboxes[$name] }
        $plant = @{ Sandbox = $sandboxes[$name] }
        foreach ($k in 'Modes', 'Flags', 'BatcherArgs') { if ($s[$k]) { $plant[$k] = $s[$k] } }
        $live.Add([pscustomobject]@{ name = $name; run = (Start-Batcher @plant) })
    }
    foreach ($l in $live) { $got[$l.name] = Receive-Batcher $l.run }
    # Second runs over a sandbox whose first run saved its greens.
    $again = @{}
    Set-Content -Path (Join-Path $sandboxes['moved'] 'repo\Tests\tracked.txt') -Encoding utf8 -Value 'edited since'
    $second = foreach ($name in 'kept', 'moved') {
        # The green run rewrote the manifest, which would re-bin the plan.
        Copy-Item -LiteralPath (Join-Path $tplRepo 'Tests\integration_batch_durations.json') -Destination (Join-Path $sandboxes[$name] 'repo\Tests') -Force
        [pscustomobject]@{ name = $name; run = (Start-Batcher -Sandbox $sandboxes[$name] -BatcherArgs '-RetryOnly') }
    }
    foreach ($l in $second) { $again[$l.name] = Receive-Batcher $l.run }

    $h = $got.pool
    $cases += @{ label = "held: one build and one import for the whole run, the import's own new sidecar allowed (exit=$($h.code); $($h.tail))"
                 ok = ($h.code -eq 0 -and $h.builds.Count -eq 1 -and $h.imports.Count -eq 1 -and $h.imports[0] -match '--no-build' -and $h.imports[0] -match '--require-import') }
    $rest = @($h.calls | Select-Object -Skip 1)
    $cases += @{ label = "held: Sanity runs alone first as the recompile pass; every later unit is a held child and none is a second pass ($($h.calls -join ' '))"
                 ok = ($h.calls.Count -eq 4 -and $h.calls[0] -eq 'Sanity|held=1|pass=1' -and @($rest | Where-Object { $_ -notmatch '\|held=1\|pass=0$' }).Count -eq 0 -and
                       @($rest | Where-Object { $_ -like 'verify-logic|*' }).Count -eq 1) }
    $cases += @{ label = 'held: two units run at once (each waits for the other to be up), and the Logic result has its own line'
                 ok = ($h.out -match '(?m)^BATCH 1/2 label=Integration_B1 status=GREEN' -and $h.out -match '(?m)^BATCH 2/2 label=Integration_B2 status=GREEN' -and
                       $h.out -match '(?m)^LOGIC status=GREEN passed=3 failed=0' -and $h.out -match '(?m)^STATUS=DONE') }
    $h = $got.hang
    $cases += @{ label = "held: a current recompile stamp runs no Sanity and no pass ($($h.calls -join ' '))"
                 ok = ($h.calls.Count -ge 3 -and @($h.calls | Where-Object { $_ -notmatch '\|held=1\|pass=0$' -or $_ -like 'Sanity*' }).Count -eq 0) }
    $cases += @{ label = "held: a Logic HANG retries once in a held pool and exits 124 over green batches (exit=$($h.code); $($h.tail))"
                 ok = ($h.code -eq 124 -and @($h.calls | Where-Object { $_ -eq 'verify-logic_retry|held=1|pass=0' }).Count -eq 1 -and $h.out -match '(?m)^LOGIC status=HANG' -and $h.out -match '(?m)^STATUS=HANG') }
    $h = $got.locked
    $cases += @{ label = "held: a Logic LOCKED exits 5 over green batches (exit=$($h.code))"; ok = ($h.code -eq 5 -and $h.out -match '(?m)^LOGIC status=LOCKED') }
    $h = $again.kept
    $cases += @{ label = "held: -RetryOnly on the unchanged tree launches nothing (exit=$($h.code) launched=$($h.calls.Count); $($h.tail))"
                 ok = ($got.kept.code -eq 0 -and $h.code -eq 0 -and $h.calls.Count -eq 0 -and $h.out -notmatch 'RETRY_ONLY_IGNORED') }
    $h = $again.moved
    $cases += @{ label = "held: -RetryOnly on a changed tree keeps no prior green (launched=$($h.calls.Count); $($h.tail))"
                 ok = ($got.moved.code -eq 0 -and $h.out -match 'RETRY_ONLY_IGNORED reason=digest-mismatch' -and $h.calls.Count -gt 0) }
    $h = $got.edit
    $cases += @{ label = "held: a tracked file edited during the pool fails the run and saves no green (exit=$($h.code); $($h.tail))"
                 ok = ($h.code -eq 1 -and $h.out -match '(?m)^STATUS=FAIL reason=tree-changed' -and $h.out -match 'TREE_DELTA .*tracked\.txt' -and -not $h.state) }
    $h = $got.nomatch
    $cases += @{ label = "held: -Only that matches no segment still runs the Logic unit, then exits 4 (exit=$($h.code); $($h.calls -join ' '))"
                 ok = ($h.code -eq 4 -and @($h.calls | Where-Object { $_ -like 'verify-logic|*' }).Count -eq 1 -and @($h.calls | Where-Object { $_ -like 'Integration*' }).Count -eq 0) }
    foreach ($bad in 'silent', 'zero') {
        $h = $got[$bad]
        $cases += @{ label = "held: a recompile pass that is $bad stamps nothing and launches no further unit (exit=$($h.code); $($h.calls -join ' '))"
                     ok = ($h.code -eq 1 -and $h.out -match '(?m)^STATUS=FAIL reason=no-recompile-evidence' -and $h.calls.Count -eq 1 -and -not $h.stamp) }
    }
    $h = $got.red
    $cases += @{ label = "held: a red Sanity ends the run and names the failure (exit=$($h.code))"
                 ok = ($h.code -eq 1 -and $h.out -match '(?m)^STATUS=FAIL reason=sanity-red' -and $h.out -match '(?m)^FAILED_TEST=Planted\.Red' -and $h.calls.Count -eq 1) }
    $h = $got.nobuild
    $cases += @{ label = "held: a failed build names its error and launches nothing (exit=$($h.code))"
                 ok = ($h.code -eq 1 -and $h.out -match '(?m)^STATUS=FAIL reason=build' -and $h.out -match 'error CS0103' -and $h.calls.Count -eq 0 -and $h.imports.Count -eq 0) }
    $h = $got.noimport
    $cases += @{ label = "held: a failed import launches nothing (exit=$($h.code))"
                 ok = ($h.code -eq 1 -and $h.out -match '(?m)^STATUS=FAIL reason=import' -and $h.calls.Count -eq 0) }
    $h = $got.sole
    $cases += @{ label = "held: the only unit is the recompile pass itself and runs once (exit=$($h.code); $($h.calls -join ' '))"
                 ok = ($h.code -eq 0 -and ($h.calls -join ',') -eq 'verify-logic|held=1|pass=1' -and $h.out -match '(?m)^LOGIC status=GREEN') }
    $h = $got.oldpin
    $cases += @{ label = "held: a target whose pin cannot skip the recompile is refused naming the pin (exit=$($h.code))"
                 ok = ($h.code -eq 4 -and $h.out -match 'STATUS=BLOCKED .*the proof pin' -and $h.calls.Count -eq 0 -and $h.builds.Count -eq 0) }
} finally {
    Remove-Item -Recurse -Force $hb -ErrorAction SilentlyContinue
}
$cases += @{ label = 'A6 docs: the batcher header and SYNOPSIS no longer call batches serial'
             ok = ($src -notmatch '(?i)batches (are|stay) serial|serial (duration-balanced )?batches') }
$diagSrc = Get-Content (Join-Path $here '..\scripts\batch_diagnosis.ps1') -Raw
$cases += @{ label = 'A6 citations: batch_diagnosis.ps1 is loaded by IntegrationBatches.ps1'
             ok = ($diagSrc -notmatch 'BudgetMargin \(run_integration_batched\.ps1\)' -and $diagSrc -match 'IntegrationBatches\.ps1') }

$failures = @()
foreach ($c in $cases) {
    $mark = if ($c.ok) { 'ok' } else { 'FAIL' }
    Write-Host ("{0,-4} {1}" -f $mark, $c.label)
    if (-not $c.ok) { $failures += $c.label }
}

Write-Host ""
Write-Host ("{0}/{1} cases pass" -f ($cases.Count - $failures.Count), $cases.Count)
foreach ($f in $failures) { Write-Host "  FAIL $f" }

if ($failures.Count -gt 0) { exit 1 } else { exit 0 }
