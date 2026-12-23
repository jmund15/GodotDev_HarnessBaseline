#requires -Version 7
<#
.SYNOPSIS
  Duration-binned batch orchestrator for the Integration suite, standalone (verify.ps1). Splits
  the suite into batches of ~-TargetBatchSec measured test-time each (default 60), holds its
  checkout, builds and imports once, and runs the batches, with an optional Logic unit
  (-LogicFilter), as run_test_suite.ps1 held children in one pool (RunPool.ps1 Invoke-HeldPool),
  then sum-checks total passed against Tests/regression_baseline.json. Units, plan, state,
  manifest, reservations, retry selection and diagnosis live in IntegrationBatches.ps1.

.WHY
  One monolithic Integration run (~1150 tests) wedges with probability proportional to
  its duration, and a wedge costs the full 8-min wall-clock cap plus a full re-run.
  Batching (a) shrinks retry blast radius to one batch, (b) shrinks the per-batch hang
  cap so a wedge is detected in ~2 min instead of 8, and (c) gives each batch a fresh
  headless Godot process, resetting the orphan/memory accumulation that makes long runs
  increasingly wedge-prone. The held pool builds once, so its children run side by side without
  building into one output under each other, and other runs on the checkout wait for its lock.
  The gate submits the same units (IntegrationBatches.ps1) to the same pool.

.HELD RUN
  Under the checkout lock: build, import, then the recompile pass unless the checkout's stamp says
  it is current (one child alone: the only unit, else a Sanity unit), then the pool, then one retry
  pool. The tree is compared with the run's digest after each pool; a change saves no green.
  Without a `*.pin.ps1` beside the scripts no gdUnit4 build can skip the recompile, so each unit
  runs alone as an ordinary lock-taking child.

.PARTITION SOUNDNESS
  Units are the direct children of Tests/Integration: each subfolder, plus each root-level
  test class. A unit's filter clause is `FullyQualifiedName~Tests.Integration.<Segment>.`
  — the trailing dot pins the segment to the position directly after `Integration.`, so
  every test matches exactly one unit and batch sums partition the suite. Units are
  enumerated from DISK each run (a new folder can never be silently un-run), and the final
  sum-check against the committed baseline converts any residual gap into a loud failure.

.OUTPUT CONTRACT (stdout, one line each; callers parse these)
  BATCH <n>/<N> label=... status=GREEN|HANG|RED|LOCKED|SILENT_SKIP|<incomplete> passed=P failed=F elapsed=Ss
                               (<incomplete>: NO_OUTPUT|NO_TRX|BAD_TRX|EDITOR_OPEN, RunPool.ps1; elapsed is the child's wall)
  RETRY <n>/<N> label=... prior=HANG|SILENT_SKIP|NO_TRX
  LOGIC status=... passed=P failed=F   (the -LogicFilter unit, then its FAILED_TEST=, FAILED_MSG=, TRX= and LOG= lines)
  RETRY_ONLY_IGNORED reason=no-state|no-digest|digest-mismatch|no-gate-identity|gate-identity-mismatch
                               (-RetryOnly kept no prior green)
  FAILED_TEST=<fqn>            (passed through from the wrapper on red batches)
  FAILED_MSG=<fqn> :: <first message line>  (passed through beside its FAILED_TEST=)
  TRX_DIR=<dir>                (this run's dir, TestResults/runs/<RunId>: one <label>/<label>.trx per batch)
  SLOT=<slots>/<C> ...         (passed through from the wrapper: the runtime slot each batch held)
  OVERLAP_SIGNATURE=<kind> ... (passed through from the wrapper: a rollback candidate; running.md
                                §Runtime slots and parallel dev)
  DIAGNOSE batch=<label> status=<s> verdict=BUDGET_CLASS|TEST_CLASS|INSUFFICIENT_EVIDENCE evidence=<...> action=<exact change/filter>
  DIAGNOSE_PASS candidates=<n> (emitted after the retry pass; n = candidates classified by batch_diagnosis.ps1)
  TOTAL passed=P failed=F  baseline=B  sentinel=S
  LOCKWAIT_TOTAL_MS=<ms>     (checkout-lock + runtime-slot wait this invocation)
  COMPLETENESS=OK|SHORTFALL|SILENT_SKIP|INCOMPLETE|TARGETED   (emitted on every exit path)
  STATUS=DONE|FAIL|HANG|LOCKED  exit codes: 0|1|124|5 (3 = shortfall)
  STATUS=FAIL reason=build|import|tree-changed|sanity-red|no-recompile-evidence|held-refused|editor-appeared
                               (a held run that stopped; editor-appeared exits 126)
  STATUS=BLOCKED               (exit 4: no segment matched, or the target's gdUnit4 pin cannot skip the recompile)
  STATUS=WRONG_ENGINE|NO_RUNSETTINGS|MIXED_RENDER_FILTER  (exit 126)
  INCOMPLETE means batches were skipped for lock-starvation (LOCKED), or returned no
  readable result (an <incomplete> status: STATUS=FAIL incomplete_batches=..., exit 1), not that
  anything regressed — the total is partial by construction. Recover with -RetryOnly, which
  keeps prior greens. A LOCKED-only completion emits STATUS=LOCKED; the gate
  does NOT auto-retry it inline — it routes to the queue when the machine-busy signature holds.
  TARGETED means a -Only domain filter was applied — the total is partial BY DESIGN and is
  never tiered against the full baseline. Emitted on every exit path of a -Only run.
  State breadcrumbs: .claude/scratch/test_runs/integration_batches.json (per-batch history
  — persisted so hang concentration is diagnosable after the fact).

.MANIFEST
  Tests/integration_batch_durations.json maps unit segment -> measured test-duration
  seconds (from TRX), plus batch_wall: label -> { wall, testSec, mode, at } and
  failure_counters: segment -> count (schema v4; v3 and v2 entries load fine). wall is the
  measured end-to-end WORK wall per batch (wall minus lock-wait — a contended measurement
  never inflates the reservation), testSec is the plan's expected seconds for the batch and
  mode is headless or windowed. A counter is per segment: it increments on HANG/SILENT_SKIP,
  resets on a completed verdict (GREEN or RED), and persists on every exit path — it is the
  diagnosis trigger's "continuously hanging" ledger, and a repack does not reset it. LOCKED
  (machine contention) and an incomplete result carry no evidence, so they never count. Committed like
  regression_baseline.json; auto-rewritten by any run that measures a GREEN batch. Unknown units
  default to 3s. Bootstrap without running tests:
    pwsh -File run_integration_batched.ps1 -BootstrapFromTrx TestResults/test-result.trx
#>
[CmdletBinding()]
param(
    [string] $Repo = '',
    [int] $TargetBatchSec = 60,
    # Cap batch test-count: a batch too big for one invocation (too much pre-connect
    # discovery + scene/asset load + object churn) deterministically wedges the Godot runtime
    # (documented fifth trigger — gchandle crash / "too big" wedge). Duration alone under-packs
    # many tiny-test segments into one oversized batch. Bins honor BOTH axes.
    [int] $MaxBatchTests = 380,
    [int] $CostCeilingMs = 300000,
    [switch] $RetryOnly,             # rerun only non-green batches from the last state file
    [switch] $DryRun,                # print the batch plan and exit without running
    [string[]] $Only,                # filter Integration units to the named domains' segments (mid-chain targeted runs). A domain resolves to its Tests/Integration/<D> folder segment(s) from the disk enumeration; unknown domains resolve to zero and emit COMPLETENESS=TARGETED batches=0
    [string] $BootstrapFromTrx = '', # build the manifest from an existing TRX, run nothing
    [ValidateSet('quiet', 'minimal', 'normal', 'detailed', 'diagnostic')] [string] $Verbosity = 'quiet', # each child's dotnet verbosity
    # Skips this batcher's per-batch editor check. Children always run -IgnoreEditor (the pool's
    # owner owns editor policy), so the check lives here: a live editor on this checkout makes the
    # batch EDITOR_OPEN instead of launching it.
    [switch] $IgnoreEditor,
    # Print the checkout these batches would build in (ROUTE=<path>) and exit 0 before any run.
    [switch] $RouteOnly,
    # Names the run dir TestResults/runs/<RunId>/ that every batch writes under. A caller that owns a run dir passes
    # its id and keeps retention; absent, this run mints verify-<timestamp> and runs it.
    [string] $RunId = '',
    # A Logic-suite filter to run as one more unit of the pool, under -LogicLabel.
    [string] $LogicFilter = '',
    [string] $LogicLabel = 'Logic',
    # The Logic unit's cap; absent, the default ceiling (GodotProcess.ps1 Get-SuiteDefaultCeilingMs).
    [ValidateRange(1, [int]::MaxValue)] [int] $TimeoutMs,
    # Plan no Integration batch: the run is the Logic unit alone.
    [switch] $NoIntegration
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'GodotProcess.ps1')
$repo = Resolve-TestRepo -Repo $Repo -ScriptsRoot $PSScriptRoot
. (Join-Path $PSScriptRoot 'TwinCheckout.ps1')
# A live checkout's batches build in its twin; a twin that cannot be synced leaves the per-batch EDITOR_OPEN records.
if (-not $IgnoreEditor) {
    $route = Resolve-RunCheckout -Repo $repo -ReleaseLock
    if (-not $route.Failed) { $repo = $route.Path }
}
if ($RouteOnly) { Write-Output "ROUTE=$repo"; exit 0 }
Set-Location $repo

$manifestPath = Join-Path $repo 'Tests\integration_batch_durations.json'
$baselinePath = Join-Path $repo 'Tests\regression_baseline.json'
$statePath    = Join-Path $repo '.claude\scratch\test_runs\integration_batches.json'
. (Join-Path $PSScriptRoot 'RunPool.ps1')
$script:PoolRepo = $repo
. (Join-Path $PSScriptRoot 'IntegrationBatches.ps1')
if (-not $script:IbDiagLoaded) { Write-Warning "batch_diagnosis.ps1 not found — hang diagnosis pass disabled" }

if ($BootstrapFromTrx) {
    $units = Get-TrxUnitDurations -Path $BootstrapFromTrx
    Write-Manifest -Path $manifestPath -Units $units
    Write-Output "MANIFEST_BOOTSTRAPPED units=$($units.Count) from=$BootstrapFromTrx"
    exit 0
}

# ---------------------------------------------------------------- units from disk
$allUnitSegs = @(Get-IntegrationSegments -Repo $repo)   # full disk set, kept for the manifest's stale-unit drop-check
$unitSegs = $allUnitSegs
$noMatch = ''
# -Only: a targeted total is partial BY DESIGN — it bypasses the full-baseline sum-check in favour of COMPLETENESS=TARGETED.
if ($Only) {
    # Split on comma: `pwsh -File` passes every argument as a LITERAL string, so a caller that
    # joins domains (`-Only AI,Movement,NPCs`) hands this parameter ONE element that matches no
    # segment. That resolved to zero, exited 0, and reported a clean targeted run over nothing
    # (measured 2026-08-20: verify.ps1 -Scope AI,Movement,NPCs printed VERIFY=PASS having selected
    # no integration test at all). Splitting here fixes every caller, including a human typing it.
    $wanted = @($Only | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $unitSegs = @(Resolve-OnlySegments -Segments $allUnitSegs -Wanted $wanted)
    # An unresolvable filter is operator error, not a clean run. Exiting 0 here is what let a
    # zero-selection run read as green; a named non-zero exit is the only thing callers can act on.
    if ($unitSegs.Count -eq 0) { $noMatch = $wanted -join ',' }
}
function Write-NoMatch {
    Write-Output "COMPLETENESS=TARGETED domains=$noMatch batches=0 (NO SEGMENT MATCHED — no batch ran)"
    Write-Output "STATUS=BLOCKED reason=no Tests/Integration segment matches $noMatch (available: $($allUnitSegs -join ', '))"
}
# A Logic unit runs whatever -Only matched.
if ($noMatch -and -not $LogicFilter) { Write-NoMatch; exit 4 }
if ($NoIntegration -or $noMatch) { $unitSegs = @() }

$man = Read-BatchManifest -Path $manifestPath
# Quarantine filter appended to every batch, e.g. 'FullyQualifiedName!~SomeSuite' for a suite
# that trips a deterministic engine FATAL when its methods share a process. From
# `adaptation.json` `test_quarantine_filter` (Design Doc §8); empty string = no exclusion.
# Gate verdicts must state any exclusion set here.
$quarantine = Get-AdaptationValue -Repo $repo -Key 'test_quarantine_filter' -Default ''
# Tagged classes run windowed as the Render unit and leave every batch; -Only keeps the ones in the selected segments.
$allRenderClasses = @(Get-RendererTaggedClasses -Repo $repo)   # unscoped, for the manifest's Render keep
$plan = @()
if ($unitSegs.Count -gt 0) {
    $subUnits = Get-IntegrationSubUnits -Repo $repo -Segments $unitSegs -Manifest $man -MaxBatchTests $MaxBatchTests
    $renderClasses = @($allRenderClasses | Where-Object { $c = $_; -not $Only -or @($unitSegs | Where-Object { ($c + ".").StartsWith("{{PROJECT_NAME}}.Tests.Integration.$_.") }).Count -gt 0 })
    $plan = @(New-IntegrationPlan -Segments $unitSegs -Manifest $man -TargetBatchSec $TargetBatchSec -MaxBatchTests $MaxBatchTests -Quarantine $quarantine -SubUnits $subUnits -RenderClasses $renderClasses)
}

if ($DryRun) {
    Write-Output "PLAN batches=$($plan.Count) units=$($unitSegs.Count) target=${TargetBatchSec}s"
    foreach ($p in $plan) {
        Write-Output "BATCH label=$($p.label) expected=$($p.expectedSec)s units=$($p.segs -join ',')"
    }
    exit 0
}

# A project with a `*.pin.ps1` beside this script has a runner build that can skip the recompile, which is what lets
# held children share one build.
$held = $script:GatePinFiles.Count -gt 0
if ($held -and -not (Test-GdUnitRecompileSkipSupport -Repo $repo)) {
    Write-Output "STATUS=BLOCKED reason=target requires $(Get-GateTargetPinRequirement) (held recompile skip); merge main first  repo=$repo"
    exit 4
}

$ceilingMs = if ($PSBoundParameters.ContainsKey('TimeoutMs')) { $TimeoutMs } elseif ($LogicFilter -or $held) { Get-SuiteDefaultCeilingMs -Repo $repo } else { 0 }
$logicUnit = $null
if ($LogicFilter) {
    # A filter mixing renderer-tagged and untagged classes has no mode that runs both (run_test_suite.ps1 refuses it).
    $mode = Resolve-RunMode -Repo $repo -Filter $LogicFilter
    if (@($mode.skipped).Count -gt 0) {
        Write-Output "STATUS=MIXED_RENDER_FILTER  label=$LogicLabel  classes=$(@($mode.skipped) -join ',')  (this filter selects these renderer-tagged classes together with untagged ones; no run was started)"
        exit 126
    }
    $logicUnit = @{ label = $LogicLabel; filter = $LogicFilter; timeoutMs = $ceilingMs; expectSec = $ceilingMs / 1000.0; windowed = $mode.mode -eq 'windowed' }
}

# The gate's content digest (TreeDigest.ps1), dot-sourced in a child scope so its StrictMode stays there. -RetryOnly keeps
# a prior green only when this equals the digest the state file was saved under; the gate saves under the same digest.
# The execution identity of this batcher's code is the gate identity (TreeDigest.ps1 Get-GateIdentity): a state file
# written by other gate code is not this code's evidence, so -RetryOnly refuses it. Both runners use the same
# function, so a gate's state file stays usable by this one and the reverse.
function Get-BatcherTree {
    & { . (Join-Path $PSScriptRoot 'TreeDigest.ps1')
        [pscustomobject]@{ tree = (Get-TreeDigest -Repo $repo)
                           identity = (Get-GateIdentity -Root (Split-Path $PSScriptRoot -Parent) -Repo $repo) } }
}

# Per-batch logs are named by label, so a batch skipped this run leaves the PREVIOUS run's log in
# place and a reader summing the log files attributes stale results to the current run. Clear the
# log of every batch this run intends to execute, so afterwards "log present" == "this run wrote it"
# and "log absent" == "this batch never ran". Batches kept green by -RetryOnly keep their logs.
function Clear-BatchLogs {
    $logDir = Join-Path $repo '.claude\scratch\test_runs'
    foreach ($p in ($plan | Where-Object { $_.status -ne 'GREEN' })) {
        foreach ($suffix in @('.log', '.err.log')) {
            $stale = Join-Path $logDir ($p.label + $suffix)
            if (Test-Path $stale) { Remove-Item $stale -Force -ErrorAction SilentlyContinue }
        }
    }
}

$passThroughPattern = '^(FAILED_TEST|FAILED_MSG|OVERLAP_SIGNATURE|SLOT|RETRY)='
$logicPattern = '^(FAILED_TEST|FAILED_MSG|OVERLAP_SIGNATURE|SLOT|RETRY|TRX|LOG)='
function Write-PassThrough {
    param($r, [string] $Pattern = $passThroughPattern)
    if ($r.outPath -and (Test-Path -LiteralPath $r.outPath)) {
        Get-Content -LiteralPath $r.outPath | Where-Object { $_ -match $Pattern } | ForEach-Object { Write-Output $_ }
    }
}
function Write-Batch {
    param([int] $Index, $Row, $Result)
    Write-Output "BATCH $Index/$($plan.Count) label=$($Row.label) status=$($Row.status) passed=$($Row.passed) failed=$($Row.failed) elapsed=$($Row.elapsed)s expected=$($Row.expectedSec)s"
    Write-PassThrough $Result
}
function Save-State {
    if ($plan.Count -gt 0) {
        Save-BatchState -StatePath $statePath -Plan $plan -TargetBatchSec $TargetBatchSec -TreeDigest $runTree.digest -GateIdentity $runIdentity
    }
}
function Get-StatusWord {
    param([int] $Code)
    switch ($Code) { 124 { 'HANG' } 5 { 'LOCKED' } default { 'FAIL' } }
}
function Get-UnitExit {
    param($Result)
    switch ($Result.status) { 'GREEN' { 0 } 'HANG' { 124 } 'LOCKED' { 5 } default { 1 } }
}
# Ends a held run that reached no verdict.
function Stop-HeldRun {
    param([string] $Reason, [int] $Code = 1)
    Write-Output "COMPLETENESS=INCOMPLETE reason=$Reason"
    Write-Output "STATUS=$(Get-StatusWord $Code) reason=$Reason"
    exit $Code
}
# One held pool, its result in $script:HeldPool; then Assert-HeldPool checks what every pool owes: no editor, every
# child admitted, and an unchanged tree.
function Invoke-Held {
    param([object[]] $Units, [switch] $RecompilePass)
    $editor = { -not $IgnoreEditor -and @(Get-LiveEditor -Checkout $repo).Count -gt 0 }
    $script:HeldPool = Invoke-HeldPool -Units $Units -ResultsRoot $runsRoot -EditorAppeared $editor -RecompilePass:$RecompilePass -Verbosity $Verbosity
}
function Assert-HeldPool {
    if ($script:HeldPool.EditorAppeared) { Stop-HeldRun -Reason 'editor-appeared' -Code 126 }
    if (@($script:HeldPool.Faults).Count -gt 0) {
        foreach ($f in @($script:HeldPool.Faults)) { Write-Output "UNIT label=$($f.label) status=$($f.status) out=$($f.outPath)" }
        Stop-HeldRun -Reason 'held-refused'
    }
    $tree = Compare-RunTree -Repo $repo -Start $runTree
    if ($tree.Changed) {
        $tree.Delta | Select-Object -First 20 | ForEach-Object { Write-Output "TREE_DELTA $_" }
        Stop-HeldRun -Reason 'tree-changed'
    }
}

$ownsRunDir = -not $PSBoundParameters.ContainsKey('RunId')
if ($ownsRunDir) { $RunId = 'verify-{0}' -f (Get-Date -Format 'yyyyMMdd-HHmmss') }
$runsParent = Join-Path $repo 'TestResults\runs'

$totalSw = [System.Diagnostics.Stopwatch]::StartNew()
$lockWaitAccumMs = 0
$logic = $null
$lease = $null
$verdict = $null
$exitCode = 0
try {
    if ($held) {
        $lease = Enter-HeldCheckout -Repo $repo -Label "verify $RunId" -TimeoutMs (Get-SuiteRunBounds -TimeoutMs $ceilingMs).LockWaitMs
        $lockWaitAccumMs += $lease.WaitMs
        if (-not $lease.Acquired) { Stop-HeldRun -Reason "locked lock=$($lease.Blocker)" -Code 5 }
    }
    $start = Get-BatcherTree
    $runTree = $start.tree
    $runIdentity = $start.identity
    $runsRoot = New-RunDir -RunsRoot $runsParent -RunId $RunId
    if ($ownsRunDir) { Remove-OldRunDirs -RunsRoot $runsParent }

    if ($held) {
        if (-not $IgnoreEditor -and @(Get-LiveEditor -Checkout $repo).Count -gt 0) { Stop-HeldRun -Reason 'editor-appeared' -Code 126 }
        # A held child checks neither of these: the holder owns the settings and the engine they name.
        $runsettings = Initialize-Runsettings -Repo $repo
        if ($runsettings -like 'FAILED*') {
            Write-Output "STATUS=NO_RUNSETTINGS reason=$($runsettings -replace '^FAILED\s*', '')  (no .runsettings in $repo)"
            exit 126
        }
        $enginePath = [regex]::Match([string] (Get-Content -LiteralPath (Join-Path $repo '.runsettings') -Raw), '<GODOT_BIN>(.*?)</GODOT_BIN>').Groups[1].Value.Trim()
        if ($enginePath) {
            $refusal = & python3 (Join-Path $PSScriptRoot 'engine_userdata.py') --repo $repo --engine $enginePath 2>&1
            if ($LASTEXITCODE -ne 0) { Write-Output "STATUS=WRONG_ENGINE reason=$refusal"; exit 126 }
        }
        # A Godot left alive on this checkout by an earlier run holds the assembly the build writes.
        foreach ($o in @(Get-ReapableGodot -Checkout $repo -Map (Get-ProcSnapshot))) { Stop-ProcessTree -ProcessId ([int] $o.ProcessId) }

        $buildLog = Join-Path $runsRoot 'build.log'
        & dotnet build $repo *> $buildLog
        if ($LASTEXITCODE -ne 0) {
            Get-Content -LiteralPath $buildLog | Where-Object { $_ -match 'error [A-Z]+\d+' } | Select-Object -Unique -First 20 | ForEach-Object { Write-Output $_ }
            Write-Output "LOG=$buildLog"
            Stop-HeldRun -Reason 'build'
        }
        Set-CheckoutStamp -Repo $repo -Name built

        $importLog = Join-Path $runsRoot 'import.log'
        $callerEngine = $env:GODOT_BIN
        if ($enginePath) { $env:GODOT_BIN = $enginePath }
        $editorOk = @(if ($IgnoreEditor) { '--ignore-editor' })
        $import = & python3 (Join-Path $PSScriptRoot 'engine_import.py') $repo --log $importLog --no-build --require-import --timeout 360 --wait 360 @editorOk 2>&1
        $importCode = $LASTEXITCODE
        $env:GODOT_BIN = $callerEngine
        Write-Output "$import"
        if ($importCode -ne 0) { Write-Output "LOG=$importLog"; Stop-HeldRun -Reason 'import' }

        # The import writes a sidecar beside each new asset. Those are its own; any other change is a peer's edit.
        $after = Compare-RunTree -Repo $repo -Start $runTree
        $known = [System.Collections.Generic.HashSet[string]]::new([string[]]@($runTree.entries | ForEach-Object { ($_ -split '\|')[0] }))
        $foreign = @($after.Delta | Where-Object {
            $path = ($_.Substring(4) -split '\|')[0]
            -not ($_.StartsWith('NOW ') -and $path -match '\.(uid|import)$' -and -not $known.Contains($path))
        })
        if ($foreign.Count -gt 0) {
            $foreign | Select-Object -First 20 | ForEach-Object { Write-Output "TREE_DELTA $_" }
            Stop-HeldRun -Reason 'tree-changed'
        }
        # The sidecars are part of the tree the suites run on, so the state and the pool checks use this digest.
        $runTree = $after.Now
    }

    if ($RetryOnly -and $plan.Count -gt 0) { Restore-PriorGreens -Plan $plan -StatePath $statePath -TreeDigest $runTree.digest -GateIdentity $runIdentity }
    Clear-BatchLogs
    $intUnits = @(Get-IntegrationUnits -Plan $plan -CostCeilingMs $CostCeilingMs -BatchWall $man.batchWall)
    $unitByLabel = @{}
    foreach ($u in $intUnits) { $unitByLabel[$u.label] = $u }
    Write-Output "PLAN batches=$($plan.Count) units=$($unitSegs.Count) target=${TargetBatchSec}s"
    $batchIdx = 0
    foreach ($p in $plan) {
        $batchIdx++
        if ($p.status -eq 'GREEN') { Write-Output "BATCH $batchIdx/$($plan.Count) skip label=$($p.label) (green in prior run)" }
    }

    if ($held) {
        $first = @()
        $pending = @(@(if ($logicUnit) { $logicUnit }) + $intUnits)
        $decision = Get-RecompileDecision -Repo $repo
        if ($decision.Skip) { Set-CheckoutStamp -Repo $repo -Name recompiled }
        elseif ($pending.Count -gt 0) {
            # The recompile pass runs alone. A Logic unit never is the pass when others follow: it may start no Godot
            # runner.
            $pass = if ($pending.Count -eq 1) { $pending[0] } else {
                @{ label = 'Sanity'; filter = "FullyQualifiedName~Tests.Sanity$(Format-RenderExclusions -Classes $allRenderClasses)"; timeoutMs = $ceilingMs; expectSec = 0; windowed = $false }
            }
            Invoke-Held -Units @($pass) -RecompilePass
            Assert-HeldPool
            $r = @($script:HeldPool.Results)[0]
            $evidence = Test-RecompileEvidence ([pscustomobject]@{ silentSkip = $r.status -eq 'SILENT_SKIP'; passed = $r.passed; failed = $r.failed })
            # A sole unit's red is its own result; a Sanity's red ends the run.
            if (-not $evidence -or ($pending.Count -gt 1 -and $r.status -ne 'GREEN')) {
                Write-Output "UNIT label=$($r.label) status=$($r.status) passed=$($r.passed) failed=$($r.failed)"
                Write-PassThrough $r $logicPattern
                $code = Get-UnitExit $r
                if ($code -in 5, 124) { Stop-HeldRun -Reason "recompile-pass-$($r.status)" -Code $code }
                Stop-HeldRun -Reason $(if ($evidence) { 'sanity-red' } else { 'no-recompile-evidence' })
            }
            Set-CheckoutStamp -Repo $repo -Name recompiled
            if ($pending.Count -eq 1) { $first = @($r); $pending = @() }
        }
        if ($pending.Count -gt 0) {
            Invoke-Held -Units $pending
            Assert-HeldPool
            $first = @($script:HeldPool.Results)
        }

        if ($logicUnit) { $logic = @($first | Where-Object { $_.label -eq $logicUnit.label })[0] }
        Update-IntegrationPlan -Plan $plan -Results @($first | Where-Object { $unitByLabel.ContainsKey($_.label) })
        $batchIdx = 0
        foreach ($p in $plan) {
            $batchIdx++
            $res = @($first | Where-Object { $_.label -eq $p.label })
            if ($res.Count -gt 0) { $lockWaitAccumMs += $res[0].lockWaitMs; Write-Batch $batchIdx $p $res[0] }
        }
        Save-State

        $batchRetries = @(Select-RetryUnits -Plan $plan -CostCeilingMs $CostCeilingMs -BatchWall $man.batchWall)
        $retryIdx = 0
        foreach ($u in $batchRetries) {
            $retryIdx++
            $p = @($plan | Where-Object { $_.label -eq $u.of })[0]
            Write-Output "RETRY $retryIdx/$($batchRetries.Count) label=$($p.label) prior=$($p.status)"
        }
        $retryUnits = $batchRetries
        $retryLogic = $null
        if ($logic -and $logic.status -in 'HANG', 'SILENT_SKIP', 'NO_TRX') {
            $retryLogic = $logicUnit.Clone()
            $retryLogic.label = "$($logicUnit.label)_retry"
            Write-Output "RETRY label=$($logicUnit.label) prior=$($logic.status)"
            $retryUnits = @($retryLogic) + $batchRetries
        }
        if ($retryUnits.Count -gt 0) {
            Invoke-Held -Units $retryUnits
            Assert-HeldPool
            $again = @($script:HeldPool.Results)
            if ($retryLogic) { $logic = @($again | Where-Object { $_.label -eq $retryLogic.label })[0] }
            $batchAgain = @($again | Where-Object { -not $retryLogic -or $_.label -ne $retryLogic.label })
            Update-IntegrationPlan -Plan $plan -Results $batchAgain
            $retryIdx = 0
            foreach ($res in $batchAgain) {
                $retryIdx++
                $p = @($plan | Where-Object { "$($_.label)_retry" -eq $res.label })[0]
                $lockWaitAccumMs += $res.lockWaitMs
                Write-Output "BATCH $retryIdx/$($batchAgain.Count) label=$($p.label) status=$($p.status) passed=$($p.passed) failed=$($p.failed)"
                Write-PassThrough $res
            }
            Save-State
        }
    } else {
        # No pin file: every unit is an ordinary lock-taking child that recompiles, one at a time.
        $launch = { param($x) Start-SuiteChild -Unit $x -ResultsRoot $runsRoot -Verbosity $Verbosity }
        function Invoke-BatchUnit {
            param($u)
            if (-not $IgnoreEditor -and @(Get-LiveEditor -Checkout $repo).Count -gt 0) {
                return , @([pscustomobject]@{ label = $u.label; status = 'EDITOR_OPEN'; passed = 0; failed = 0; exit = 126; trx = ''
                                              elapsedSec = 0; lockWaitMs = 0; outPath = ''; failedTests = @(); failedMessages = @() })
            }
            Invoke-RunPool -Units @($u) -ResultsRoot $runsRoot -MaxParallel 1 -Launch $launch
        }
        if ($logicUnit) { $logic = (Invoke-BatchUnit $logicUnit)[0] }
        $batchIdx = 0
        foreach ($p in $plan) {
            $batchIdx++
            if ($p.status -eq 'GREEN') { continue }
            $res = Invoke-BatchUnit $unitByLabel[$p.label]
            Update-IntegrationPlan -Plan $plan -Results $res
            $lockWaitAccumMs += $res[0].lockWaitMs
            Write-Batch $batchIdx $p $res[0]
            Save-State
        }
        # One retry pass for transient wedges and crashes (HANG / silent-skip / NO_TRX), each under its <label>_retry run dir. RED never retries.
        $retryUnits = @(Select-RetryUnits -Plan $plan -CostCeilingMs $CostCeilingMs -BatchWall $man.batchWall)
        $retryIdx = 0
        foreach ($u in $retryUnits) {
            $retryIdx++
            $p = @($plan | Where-Object { $_.label -eq $u.of })[0]
            Write-Output "RETRY $retryIdx/$($retryUnits.Count) label=$($p.label) prior=$($p.status)"
            $res = Invoke-BatchUnit $u
            Update-IntegrationPlan -Plan $plan -Results $res
            $lockWaitAccumMs += $res[0].lockWaitMs
            Write-Output "BATCH $retryIdx/$($retryUnits.Count) label=$($p.label) status=$($p.status) passed=$($p.passed) failed=$($p.failed)"
            Write-PassThrough $res[0]
            Save-State
        }
    }

    # ---------------------------------------------------------------- counters, diagnosis, verdict, manifest
    # The committed manifest is the consecutive_failures ledger; it gets exactly one write per run, after the verdict:
    # a merge of fresh durations from the GREEN batches, the counters alone otherwise.
    if ($plan.Count -gt 0) {
        $counters = Get-UpdatedCounters -Plan $plan -Counters $man.counters
        foreach ($line in @(Get-BatchDiagnosisLines -Plan $plan -Counters $counters -Manifest $man)) { Write-Output $line }
        $bl = Read-IntegrationBaseline -Path $baselinePath
        $verdict = Get-IntegrationVerdict -Plan $plan -Only $Only -Baseline $bl.baseline -Sentinel $bl.sentinel `
            -ElapsedSec $totalSw.Elapsed.TotalSeconds -LockWaitMs $lockWaitAccumMs -RunsRoot $runsRoot
        $fresh = Get-FreshDurations -Plan $plan
        $manifestLine = Save-BatchManifest -Path $manifestPath -Plan $plan -Counters $counters -Fresh $fresh -AllSegments $allUnitSegs -RendererClasses $allRenderClasses
        foreach ($line in $verdict.Lines) { Write-Output $line }
        if ($manifestLine) { Write-Output $manifestLine }
        $exitCode = $verdict.Exit
    } else {
        Write-Output "TRX_DIR=$runsRoot"
        Write-Output 'COMPLETENESS=TARGETED batches=0'
    }
    if ($logic) {
        Write-Output "LOGIC status=$($logic.status) passed=$($logic.passed) failed=$($logic.failed)"
        Write-PassThrough $logic $logicPattern
        if ($exitCode -eq 0) { $exitCode = Get-UnitExit $logic }
    }
    if ($noMatch) { Write-NoMatch; $exitCode = 4 }
    elseif ($exitCode -eq 0) { Write-Output 'STATUS=DONE' }
    # A red batch already has the verdict's STATUS line; a red Logic unit alone has none.
    elseif (-not $verdict -or $verdict.Exit -eq 0) { Write-Output "STATUS=$(Get-StatusWord $exitCode)" }
} finally {
    if ($lease -and $lease.Acquired) { Exit-HeldCheckout -Lease $lease }
}
exit $exitCode
