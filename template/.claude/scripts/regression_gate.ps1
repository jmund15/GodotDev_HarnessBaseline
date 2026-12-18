<#
.SYNOPSIS
  Deterministic regression-gate orchestrator. Runs every mechanical phase of
  /regression_gate in one process and emits a compact, machine-readable verdict.

.WHY THIS EXISTS
  The gate's procedure is ~14 serialized Bash round-trips whose decisions are
  integer comparisons already specified in Tests/regression_baseline.json
  (exit-code checks, sentinel floors, drift ratios, ratchet-forward writes).
  Driving those from the model costs a full context read per step and required
  ~32KB of prose instruction resident in context. Everything deterministic
  lives here; the command file keeps only what needs judgment — failure
  adjudication (AskUserQuestion), chain-mode tiering, and checklist rendering.

  This generalizes what run_integration_batched.ps1 already does for the
  Integration suite (baseline + sentinel evaluation in code) to all three.

.INVARIANTS PRESERVED FROM THE COMMAND FILE
  - Engine MISMATCH stops before the suites (a version disagreement is
    indistinguishable from a real regression and costs a full ~8min run).
  - Static guards 1b-1h run before the build; any exit 1 blocks.
  - The headless import runs after the build and before Sanity, and finishes
    before any suite starts: a suite on a stale import cache fails on resources
    that cannot load. A red Sanity ends the gate before the pool.
  - Parsed failures precede executor/sentinel classification; clean counts use sentinel and drift tiers.
  - Partial-but-clean counts (sentinel < passed < baseline) re-run once.
  - Baseline ratchets only on a fully green run; a moderate drop clears when
    committed net test-attribute deletions explain it and completeness is OK.
  - Baseline stamp trust: updated_on_commit must equal the commit that last
    touched the file, or its parent (the benign one-commit-lag shape). Compared
    as full shas; a fully green run re-establishes an untrusted stamp.
  - Never write while FAIL/WARN or with uncommitted test changes.

.EXIT CODES
  0   PASS          all tiers clear, baseline ratcheted on growth or explained deletion
  1   FAIL          a suite reported failures -> model runs step-5 adjudication
  2   INVALID       silent-skip signature / below sentinel -> results untrustworthy
  3   WARN          unexplained count drop -> needs user ack
  4   BLOCKED       preflight, guard, or build failure -> fix before re-running
  6   INCOMPLETE    a unit returned no readable result (no wrapper output, no or malformed TRX)
                    with no machine-busy signature; a held child was refused (HELD_REFUSED) or
                    its recompile opt-out was ignored (SKIP_RECOMPILE_IGNORED), or the gate itself
                    threw (GATE_ERROR), all harness faults
  7   BUSY          no verdict: the wait for this checkout ran out (its lock held, a live editor, a
                    foreign test run), a suite's lock-wait expired (LOCKED tier), an incomplete
                    run carried the machine-busy signature (starved), or an editor appeared
                    mid-run. One BUSY line names the holder and the next step; nothing failed
  8   CONTENTION    external-kill signature AND a live peer harness run -> not a
                    regression signal; re-run once the peer clears
  124 HANG          a suite wedged and was tree-killed after retry

.NOTES
  Detail (failing test names, guard stdout, engine paths) is written to
  .claude/scratch/test_runs/gate_last_<runId>.md so stdout stays ~20 lines;
  gate_last.md is a latest-run pointer copy. Read the detail file only when the
  verdict is not PASS. Every completed run also writes <ledgerDir>/<runId>.result.json
  (the checkout's own ledger) and a slim copy, minus the comment-gate snapshot, to
  <git-common-dir>/harness/gate_ledger/<runId>.result.json, which every worktree of the repository shares.
  Cross-session REUSE reads both: a verdict recorded in any checkout serves a run in any other, and its
  `checkout=` field names the producer. Each record also carries `gateIdentity`, the content identity of the gate
  code that produced it (TreeDigest.ps1 Get-GateIdentity): the tree digest excludes .claude/, so a verdict or a
  -RetryOnly state transfer is refused unless the producing gate's identity is known and equal. Each record also
  carries `stages`, a wall-clock start and end per
  stage (reuse, preflight, guards, build, docs, import, sanity, pool, post); a STAGES line summarizes them.
  Both writes are best-effort, never fatal.

  A gate that finds its checkout busy waits on the lock itself (Enter-GateHeld), holding nothing, and prints WAIT lines
  naming the holder; at -WaitSec it ends BUSY. The ledger record is written before the lock is released, so a waiter
  that acquires next re-checks REUSE and finds the verdict it waited behind.
#>

[CmdletBinding()]
param(
    [string] $Repo = '',
    # Run preflight + guards + build + DOCS only; a bare STATIC_PASS never satisfies .cs.
    # Token-identical changes can earn automatic comment-only PASS with or without this flag.
    [switch]   $StaticOnly,
    # Evaluate and report WITHOUT writing Tests/regression_baseline.json. A recording
    # flag, not a width flag: coverage is unchanged, so it forks the reuse key but never
    # lets a reduced-coverage run satisfy a full one. /test_compact needs it to capture
    # counts without ratcheting.
    [switch]   $NoBaselineUpdate,
    # Keeps the Integration batches the state file recorded green for this exact tree and gate code
    # (IntegrationBatches.ps1 Restore-PriorGreens) and submits only the rest.
    [switch]   $RetryOnly,
    # Run even though a Godot editor holds this checkout: no routing to a twin, and an editor is no holder.
    [switch]   $IgnoreEditor,
    # Print the checkout this gate would run in (ROUTE=<path>) and exit 0 before any build or wait.
    # A live checkout's twin is synced first, then its lock is released.
    [switch]   $RouteOnly,
    # Seconds to wait for a busy checkout (its lock held, a live editor, a foreign test runner) before ending BUSY
    # (exit 7). The wait holds nothing and prints a WAIT line naming the holder. 0 = probe once, do not wait.
    #
    # DEFAULTS TO WAITING because the caller is an agent that must decide something: a bare exit 7 hands back no
    # verdict, and the documented invocation is `run_in_background: true` (commands/regression_gate.md), where blocking
    # is free and process exit is exactly what wakes the session with the verdict. 30min covers a full suite run by the
    # holder. Expiry WAKES, it never kills (feedback_timeouts_wake_dont_kill.md): the gate ends BUSY and the caller
    # re-invokes; the holder is never touched.
    [int]      $WaitSec = 1800,
    # Force a fresh run: refuse a ledger REUSE even when a digest+mode+age match exists.
    [switch]   $NoReuse,
    # Spawn the real gate as a DETACHED process, print where its stdout lands, and exit in ~1s.
    #
    # This is the agent-session entry point, and it exists because a harness kill of a
    # backgrounded Bash task takes the task's whole process tree with it: on 2026-08-25 five gates
    # died mid-Logic at a byte-identical 327 bytes of stdout, plus a bare `sleep` loop at 0 bytes,
    # which rules out anything gate-specific. Idle turns alone do not kill it (2026-09-25: a
    # backgrounded 52-minute battery survived them). A detached child is not a descendant of that
    # shell, so the kill cannot reach it (the same reason a detached run survives its launcher).
    #
    # Stdout goes to a FILE, never a pipe back to the caller: an inherited pipe is what makes a
    # child die with its parent. The caller polls that file for a line starting VERDICT=.
    [switch]   $Detach,
    # Stream a detached run's stage lines and finished-batch transitions to stdout, once each,
    # until its VERDICT=, then exit. The supported Monitor for `-Detach`; read-only, so it takes
    # no lock, spawns nothing, and runs no gate. It never emits a line it has already emitted
    # (the seen-set lives in this process, so no seen-file and no CRLF re-emit).
    [switch]   $Watch,
    # With -Watch: the detached run's OUT path (the `OUT=` it printed).
    [string]   $Out = '',
    # With -Watch: the Integration batch state file. Empty uses this checkout's default.
    [string]   $Batches = '',
    # With -Watch: poll interval in seconds. The wait costs process time, not caller turns.
    [int]      $WatchIntervalSec = 10,
    # Print the flags and the verdict table (one row per exit code), then exit 0. Runs no gate.
    [switch]   $Help
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# The one owner of what each verdict means and what to do next. Complete-Gate prints the row at every exit, the
# module-missing exits print it through Exit-ModuleMissing, and -Help prints every row.
$script:VerdictRows = [ordered]@{
    'PASS'        = @{ code = 0;   meaning = 'All tiers clear.'; next = 'Proceed. Stage any baseline diff.' }
    'STATIC_PASS' = @{ code = 0;   meaning = 'Preflight, guards, build and DOCS passed. The .cs gate is NOT satisfied.'; next = 'The main check runs the full gate after the land; run one locally only to reproduce a main-check red (change_control §Gate cadence).' }
    'FAIL'        = @{ code = 1;   meaning = 'Real test failures.'; next = 'Follow regression_gate.md §Failure handling: repair in-scope failures, then re-run the failing -Filter.' }
    'INVALID'     = @{ code = 2;   meaning = 'Silent-skip signature or below the architectural floor. Counts are untrustworthy.'; next = 'Do not read the counts. Verify the affected surface per change_control §Gate cadence, then re-run.' }
    'WARN'        = @{ code = 3;   meaning = 'Unexplained count drop. Baseline not written.'; next = 'Fix any counting or ratchet defect and re-verify. Ask the user only to accept lost coverage.' }
    'BLOCKED'     = @{ code = 4;   meaning = 'Preflight, guard or build red.'; next = 'Fix the cause on the PREFLIGHT or guard line, then re-run. gate_last.md lists each guard''s remediation.' }
    'INCOMPLETE'  = @{ code = 6;   meaning = 'Harness fault, or a unit with no readable result. Nothing failed.'; next = 'Read the unit wrapper.out or the stack in the detail, fix the cause, then re-run.' }
    'BUSY'        = @{ code = 7;   meaning = 'No verdict. Nothing failed. A holder owns the checkout.'; next = 'Re-invoke after the holder ends, or raise -WaitSec. Never kill a holder.' }
    'CONTENTION'  = @{ code = 8;   meaning = 'A peer run killed this one. Not a regression.'; next = 'Re-run once inline. Never adjudicate it as FAIL.' }
    'HANG'        = @{ code = 124; meaning = 'A suite wedged and was tree-killed, or a batch stayed hung after its retry.'; next = 'Re-run with -RetryOnly. A repeated HANG follows testing reference/running.md.' }
}
# Each flag and its use. -Help prints these; every param above must have a row.
$script:GateFlagUse = [ordered]@{
    'Repo'            = 'Checkout to gate. Default: this checkout.'
    'StaticOnly'      = 'Preflight, guards, build and DOCS only. Never satisfies .cs.'
    'NoBaselineUpdate' = 'Evaluate and report without writing the baseline.'
    'RetryOnly'       = 'Restore prior green Integration batches for this exact tree; run the rest.'
    'IgnoreEditor'    = 'Run inline even when an editor is live. Only for a stale editor record.'
    'RouteOnly'       = 'Print ROUTE=<path> (the checkout the gate would run in) and exit 0.'
    'WaitSec'         = 'Seconds to wait for a busy checkout before BUSY (exit 7). 0 probes once.'
    'NoReuse'         = 'Force a fresh run; refuse a ledger REUSE.'
    'Detach'          = 'Run detached; print DETACHED, OUT= and ERR=, exit in about 1s. Required from an agent.'
    'Watch'           = 'Read-only: stream stage lines of a detached run until VERDICT=. Needs -Out.'
    'Out'             = 'With -Watch: the detached run''s OUT path.'
    'Batches'         = 'With -Watch: the Integration batch state file. Empty uses the default.'
    'WatchIntervalSec' = 'With -Watch: poll interval in seconds.'
    'Help'            = 'Print this help and exit 0.'
}

function Write-VerdictRow {
    param([Parameter(Mandatory)] [string] $Verdict)
    $row = $script:VerdictRows[$Verdict]
    Write-Output "MEANING=$($row.meaning)"
    Write-Output "NEXT=$($row.next)"
}

# A module-missing exit runs before Complete-Gate's state exists, so it prints the BLOCKED row itself.
function Exit-ModuleMissing {
    param([Parameter(Mandatory)] [string] $Module)
    Write-Output "PREFLIGHT=BLOCKED reason=${Module}-missing"
    Write-VerdictRow -Verdict 'BLOCKED'
    exit 4
}

function Show-GateHelp {
    Write-Output 'Usage: pwsh -NoProfile -File .claude/scripts/regression_gate.ps1 [flags]'
    Write-Output 'Flags:'
    foreach ($name in $script:GateFlagUse.Keys) { Write-Output ("  -{0,-18} {1}" -f $name, $script:GateFlagUse[$name]) }
    Write-Output 'Verdicts (the VERDICT= line; exit code):'
    foreach ($v in $script:VerdictRows.Keys) { Write-Output ("  {0} exit {1}: {2}" -f $v, $script:VerdictRows[$v].code, $script:VerdictRows[$v].meaning) }
}

if ($Help) { Show-GateHelp; exit 0 }

. (Join-Path $PSScriptRoot 'WideRunGuard.ps1')
Assert-WideRunAllowed -Entry 'regression_gate.ps1' -Repo $Repo -Flags @(@('StaticOnly', 'RouteOnly', 'Watch', 'Detach') | Where-Object { $PSBoundParameters.ContainsKey($_) })
. (Join-Path $PSScriptRoot 'GodotProcess.ps1')
$repo = Resolve-TestRepo -Repo $Repo -ScriptsRoot $PSScriptRoot
. (Join-Path $PSScriptRoot 'TwinCheckout.ps1')
. (Join-Path $PSScriptRoot 'StaticGuards.ps1')
# A live checkout's gate runs in its twin instead. The route is decided once, by Get-RunRoute, with no sync and no lock;
# the twin is synced only after the gate holds the twin's lock (the entry wait below). The -Detach launcher and an
# -IgnoreEditor run keep the source.
$script:TwinSource = $null
$script:TwinHashes = $null
$script:TwinSyncReason = $null
# The tracked files a green gate rewrites: this script the baseline, the batcher's manifest the durations. The twin's
# write-back copies exactly these, so the list is owned here, where the write set is known (not in TwinCheckout.ps1).
$script:GateOutputs = @('Tests\regression_baseline.json', 'Tests\integration_batch_durations.json')
if ($RouteOnly) {
    $rr = if ($IgnoreEditor -or $Detach -or $Watch) { [pscustomobject]@{ Path = $repo } } else { Resolve-RunCheckout -Repo $repo -ReleaseLock }
    Write-Output "ROUTE=$($rr.Path)"
    exit 0
}
$scripts = $PSScriptRoot
$hooks = Join-Path (Split-Path $PSScriptRoot) 'hooks'
if (-not $Watch) { Assert-GateTargetCompatible -Repo $repo }
$runId     = '{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $PID
# Every child wrapper inherits this, so its overlap-signature trigger lines name this run. Complete-Gate collects them.
$env:HARNESS_GATE_RUN = $runId
# Machine-global on purpose: worktrees are separate directories, so a
# per-checkout path cannot see peer sessions.
$activityDir = Join-Path (Get-HarnessTempRoot) 'harness-activity'
# The ledger every checkout of this repository shares, under the git common dir like harness_tests.py's pass store;
# a repository git cannot name keeps the checkout's own ledger.
function Get-SharedLedgerDir {
    param([Parameter(Mandatory)] [string] $Repo)
    $common = (& git -C $Repo rev-parse --path-format=absolute --git-common-dir 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $common -or -not (Test-Path -LiteralPath ([string]$common).Trim() -PathType Container)) { return (Join-Path $Repo '.claude\scratch\gate_ledger') }
    Join-Path ([string]$common).Trim() 'harness\gate_ledger'
}

# The checkout-derived paths. A routed gate re-points them at its twin (Set-GateCheckout) once it holds the twin's lock.
function Set-GateCheckout {
    param([Parameter(Mandatory)] [string] $Path)
    $script:repo = $Path
    Set-Location $Path
    $script:logDir     = Join-Path $Path '.claude\scratch\test_runs'
    # NOTE: must not be named $detail — PowerShell variable names are
    # case-insensitive, so $detail and $script:Detail are the same variable.
    $script:detailPath = Join-Path $script:logDir "gate_last_$runId.md"
    $script:baselineP  = Join-Path $Path 'Tests\regression_baseline.json'
    $script:ledgerDir  = Join-Path $Path '.claude\scratch\gate_ledger'
    $script:sharedLedgerDir = Get-SharedLedgerDir -Repo $Path
    $script:PoolRepo   = $Path
    New-Item -ItemType Directory -Force -Path $script:logDir | Out-Null
}
Set-GateCheckout -Path $repo
# Where this invocation's detached output (gate_run_<runId>.out) lands. A routed twin re-points $logDir, and the history the
# growth report reads is the runs that were invoked here.
$script:TrendDir = $script:logDir

$script:Detail       = [System.Collections.Generic.List[string]]::new()
$script:ActivityOn   = $false
$script:ActivityPath = $null
$script:ActivityStart     = $null
$script:ActivityProcStart = $null
$script:RunTree      = $null
$script:RunStartedUtc = (Get-Date -AsUTC -Format 'yyyy-MM-ddTHH:mm:ssZ')
$script:Mode         = $null   # normalized coverage contract; set below
$script:BaselineAction = 'unknown'   # threaded to the result record by Complete-Gate
$script:CommentOnlyEvidence = $null
$script:ReusedFrom   = $null   # producer record id when this run reused a verdict
$script:ReusedFailedTests = @() # producer's failing tests on a reused-FAIL
$script:PeersSeen    = $false  # any suite-boundary peer snapshot non-empty
$script:ActivityKind = 'waiter' # 'waiter' until Enter-GateHeld holds the lease, then 'gate': a waiting gate holds nothing
$script:GateOwnerRoot = $null  # Resolve-GateOwnerRoot, once, before the first activity write
$script:PeersSeenList = @()    # the peer records behind PeersSeen, for the starved BUSY line
$script:Load        = $null    # peers and slot holders observed at the verdict, recorded in the ledger
$script:Waited       = $false  # Enter-GateHeld saw a busy checkout or a taken machine lane; a gate that waited re-checks REUSE
$script:WaitTickSec  = 60      # how often a long wait prints its WAIT line
$suiteResults        = [ordered]@{}
$script:Stages       = [System.Collections.Generic.List[object]]::new()
$script:OpenStage    = $null
$script:EmitLog      = [System.Collections.Generic.List[string]]::new()  # every line Emit printed, for the growth report

# ---------------------------------------------------------------- coverage contract (mode)
# The normalized arg set, NOT a bare enum: -RetryOnly reruns only non-green batches, so it
# would otherwise carry mode=full and let a reuse satisfy a full request with reduced coverage.
# Dispatch artifacts (-IgnoreEditor, -WaitSec) are excluded: editor state is
# re-checked fresh at every gate entry. Three modes total since the width lattice was deleted
# (2026-08-20) — the reuse key is now trivially correct by construction.
$script:Mode = if ($StaticOnly) { 'static-only' } else { 'full' }
if ($RetryOnly)        { $script:Mode += '+retry-only' }
if ($NoBaselineUpdate) { $script:Mode += '+no-baseline-update' }

function Add-Detail { param([string] $Text) $script:Detail.Add($Text) }

# Wall-clock stage times: Enter-Stage closes the open stage and opens the next; Stop-Stage closes without opening.
function Stop-Stage {
    if ($script:OpenStage) {
        $script:OpenStage.end = (Get-Date -AsUTC -Format 'o')
        $script:OpenStage.sec = [math]::Round(([datetime]$script:OpenStage.end - [datetime]$script:OpenStage.start).TotalSeconds, 1)
        $script:OpenStage = $null
    }
}
function Enter-Stage {
    param([Parameter(Mandatory)] [string] $Name)
    Stop-Stage
    $script:OpenStage = [ordered]@{ name = $Name; start = (Get-Date -AsUTC -Format 'o'); end = $null; sec = $null }
    $script:Stages.Add($script:OpenStage)
}
function Get-StageSummary {
    'STAGES ' + ((@($script:Stages) | ForEach-Object { '{0}={1}s' -f $_.name, $_.sec }) -join ' ')
}
function Emit {
    param([string] $Text)
    Write-Output $Text
    $script:EmitLog.Add($Text)
    # Every phase line is also this run's registry heartbeat + label, so a peer
    # reading the registry sees WHAT we are doing, not just that we exist.
    Update-ActivityRecord -Label $Text
}

# The units of this run that ran above their recorded range (tools/gate_trend.py), one `gate_trend:` line each; none when
# nothing grew. Returns lines only and never fails the gate: a report, not a verdict.
function Get-GateTrendLines {
    if ($script:ReusedFrom -or -not (@($script:EmitLog | Where-Object { $_ -like 'BATCH *' }).Count)) { return @() }
    $interp = Get-PythonCommand
    if (-not $interp) { return @() }
    $tool = Join-Path (Split-Path $scripts) 'tools\gate_trend.py'
    $found = @($script:EmitLog | & $interp $tool --dir $script:TrendDir --run $runId --state (Join-Path $script:logDir 'integration_batches.json') --repo $script:repo 2>$null)
    if ($LASTEXITCODE -ne 0) { return @() }
    return @($found | Where-Object { $_ -like 'gate_trend:*' })
}

function Complete-Gate {
    param([string] $Verdict, [int] $Code)
    # Overlap-signature rollback candidates from the durable trigger log — for this run and for a
    # run whose verdict this session adopted. Read here, at the single exit writer, so no retry
    # pass or batch filter can drop one. Best-effort, like the ledger write below.
    try {
        if (Get-Command Get-RuntimeSlotTriggers -ErrorAction SilentlyContinue) {
            $trig = @(Get-RuntimeSlotTriggers -GateRun $runId)
            if ($script:ReusedFrom) { $trig += @(Get-RuntimeSlotTriggers -GateRun $script:ReusedFrom) }
            foreach ($t in $trig) {
                $sig   = if ($t -match '(OVERLAP_SIGNATURE=.*)$') { $Matches[1] } else { $t }
                $suite = if ($t -match ' label=(\S+) ') { $Matches[1] } else { '-' }
                Emit "ROLLBACK_TRIGGER suite=$suite $sig"
            }
            if ($trig.Count -gt 0) {
                Add-Detail ("## Overlap signature — rollback candidate`n`nA run overlapped a peer runtime run and hit a trigger kind. Act per .claude/skills/testing/reference/running.md §Runtime slots and parallel dev.`n`n" + (($trig | ForEach-Object { "    $_" }) -join "`n"))
            }
        }
    } catch { }
    # Machine load at the verdict, so a slow gate shows whether peers shared the machine.
    try {
        $loadPeers = @(@($script:PeersSeenList) | ForEach-Object { [int](Get-Prop $_ 'pid' 0) } | Where-Object { $_ -gt 0 } | Sort-Object -Unique).Count
        $loadSlots = @(Get-SlotHolders).Count
        $script:Load = [ordered]@{ peersSeen = $loadPeers; slotHoldersAtEnd = $loadSlots }
        Add-Detail "Load: $loadPeers peer(s) seen at suite boundaries; $loadSlots other runtime-slot holder(s) at the end."
    } catch { }
    Stop-Stage
    if ($script:Stages.Count -gt 0) { Emit (Get-StageSummary) }
    try { foreach ($line in @(Get-GateTrendLines)) { Emit $line } } catch { }
    $commentEvidence = Get-Variable -Name CommentOnlyEvidence -Scope Script -ValueOnly -ErrorAction SilentlyContinue
    $isCommentPass = $Verdict -eq 'PASS' -and $null -ne $commentEvidence
    $verdictSuffix = if ($isCommentPass) {
        ' route=comment-only reason=tokens-identical base=' + $commentEvidence.base + ' files=' + (ConvertTo-Json -InputObject @($commentEvidence.files) -Compress)
    } else { '' }
    $sessionId = if ($env:CLAUDE_SESSION_ID) { $env:CLAUDE_SESSION_ID } else { $env:CLAUDE_CODE_SESSION_ID }
    $header = @(
        "# Regression Gate detail — $((Get-Date).ToUniversalTime().ToString('u'))",
        "",
        "VERDICT=$Verdict$verdictSuffix (exit $Code)",
        "SESSION=$sessionId",
        ""
    )
    Set-Content -Path $detailPath -Value (@($header) + @($script:Detail)) -Encoding utf8
    # Latest-run pointer: readers that know the stable path still work; the per-run file is
    # what the ledger record and REUSE point at. Single choke point — no concurrent-gate race.
    try { Copy-Item -Path $detailPath -Destination (Join-Path $logDir 'gate_last.md') -Force -ErrorAction Stop } catch { }
    # Ledger record — the ONLY writer of completed-run results. Written BEFORE the locks are released below, so a gate
    # waiting on this checkout takes the lock and finds this verdict for its REUSE re-check. Best-effort: a record-write
    # hiccup must never fail a gate.
    $ft = @()
    try {
        $ft = @($script:ReusedFailedTests)
        foreach ($k in $suiteResults.Keys) {
            $sr = $suiteResults[$k]
            if ($sr.r.failedTests) { $ft += @($sr.r.failedTests) }
        }
    } catch { }
    # The ledger's failed tests, one stdout line each: a main check reads the verdict from exit code plus these lines.
    foreach ($id in $ft) { Emit "FAILED_TEST=$id" }
    try {
        $snapshot = $null
        if ($Verdict -eq 'PASS' -and -not $isCommentPass -and -not $script:ReusedFrom -and
            $script:Mode -like 'full*' -and $script:RunTree -and (Get-Command New-CommentGateSnapshot -ErrorAction SilentlyContinue)) {
            $snapshot = New-CommentGateSnapshot -Repo $repo -Tree $script:RunTree
        }
        $coverage = if ($isCommentPass) { 'comment-only' } elseif ($script:Mode -like 'static-only*') { 'static-only' } else { 'full' }
        $rec = [ordered]@{
            coverage       = $coverage
            commentOnly    = $(if ($isCommentPass) { $commentEvidence } else { $null })
            fullGreenSnapshot = $snapshot
            id             = $runId
            checkout       = $repo
            stages         = @($script:Stages)
            status         = $Verdict
            exitCode       = $Code
            # Early exits (preflight/BLOCKED) reach here before $script:RunTree is set; a null
            # deref would throw under StrictMode and the best-effort catch would swallow the
            # record. Guard: empty head/digest on early exits.
            head           = $(if ($script:RunTree) { $script:RunTree.head } else { '' })
            treeDigest     = $(if ($script:RunTree) { $script:RunTree.digest } else { '' })
            # The code that produced this verdict, separate from the game-tree digest (which excludes .claude/).
            gateIdentity   = [string] $script:GateIdentity
            importStamp    = (Get-ImportStamp -Repo $repo)
            startedAt      = $script:RunStartedUtc
            finishedAt     = (Get-Date -AsUTC -Format 'o')
            mode           = $script:Mode
            pid            = $PID
            sessionId      = $sessionId
            load           = (Get-Variable -Name Load -Scope Script -ValueOnly -ErrorAction SilentlyContinue)
            baselineAction = $script:BaselineAction
            detail         = $detailPath
            reusedFrom     = $script:ReusedFrom
            failedTests    = $(if ($ft.Count -gt 0) { @($ft) } else { $null })
        }
        New-Item -ItemType Directory -Force -Path $ledgerDir | Out-Null
        Set-Content -Path (Join-Path $ledgerDir "$runId.result.json") -Value ($rec | ConvertTo-Json -Depth 8) -Encoding utf8
        # The shared copy drops the ~3 MB comment-gate snapshot: only the checkout that produced it can use it. Skipped when git
        # cannot name a common dir and the shared path is the checkout's own ledger.
        if ($sharedLedgerDir -ne $ledgerDir) { try {
            $slim = [ordered]@{}
            foreach ($k in $rec.Keys) { if ($k -ne 'fullGreenSnapshot') { $slim[$k] = $rec[$k] } }
            New-Item -ItemType Directory -Force -Path $sharedLedgerDir | Out-Null
            Set-Content -Path (Join-Path $sharedLedgerDir "$runId.result.json") -Value ($slim | ConvertTo-Json -Depth 8) -Encoding utf8
        } catch { } }
    } catch { }
    if ($script:TwinSource) {
        foreach ($line in @(Copy-TwinOutputsBack -Source $script:TwinSource -Twin $repo -Paths $script:GateOutputs -Hashes $script:TwinHashes)) { Emit $line }
    }
    Exit-TwinLock
    Exit-GateHeld
    Write-VerdictRow -Verdict $Verdict
    Emit "DETAIL=$detailPath"
    Emit "VERDICT=$Verdict$verdictSuffix"
    exit $Code
}

function Exit-IfStaticRoute {
    param($Route)
    if ($NoReuse -and $Route.eligible) { $Route = [pscustomobject]@{ eligible = $false; reason = 'no-reuse'; base = ''; files = @() } }
    if ($Route.eligible) {
        Assert-TreeStable -Phase 'comment-only'
        $script:CommentOnlyEvidence = $Route
        $script:BaselineAction = 'skipped:comment-only'
        Add-Detail ('Comment-only route: preflight, guards, build and DOCS passed; C# tokens match full-green run ' + $Route.base + '. No other build inputs changed. Import and suites did not run. Files: ' + ($Route.files -join ', '))
        Complete-Gate 'PASS' 0
    }
    Add-Detail ('Comment-only route unavailable: ' + $Route.reason)
    if ($StaticOnly) {
        Assert-TreeStable -Phase 'static-only'
        $script:BaselineAction = 'skipped:static-only'
        Add-Detail 'Static-only run: preflight, guards, build and DOCS passed; the .cs gate is NOT satisfied.'
        Complete-Gate 'STATIC_PASS' 0
    }
}

# ---------------------------------------------------------------- small utils
# Reads a field off either a PSCustomObject (ConvertFrom-Json) or a dictionary
# without tripping Set-StrictMode's non-existent-property rule.
function Get-Prop {
    param($Obj, [string] $Name, $Default = $null)
    if ($null -eq $Obj) { return $Default }
    if ($Obj -is [System.Collections.IDictionary]) {
        if ($Obj.Contains($Name)) { return $Obj[$Name] } else { return $Default }
    }
    if ($Obj.PSObject.Properties[$Name]) { return $Obj.$Name }
    $Default
}
# Identity of the engine's import output, read through the tree. Get-TreeDigest sees tracked content only and
# .godot/imported is gitignored, so a missing import (which --headless --import repairs) changes no digest, and a
# verdict must carry the import state it ran on. That state is NOT the directory: the directory is checkout
# history, so two checkouts of one tree never agree, and the stamp would never carry a verdict between them. The
# tree's import manifest does hold across checkouts: every tracked *.import names its dest_files, and each dest's
# .md5 sidecar records the source_md5 it was imported from. So the stamp is one entry per dest — present? and
# which source — and two checkouts whose caches are current for this tree stamp equal. A missing artifact, a
# missing sidecar and a stale (source changed, not reimported) entry each move it; artifacts the tree no longer
# names do not. 'none' when git cannot list the tree (an unreadable stamp never matches).
# A source type no headless import opens is excluded: its dests are editor history, not import state. Godot 4.7
# ships no Aseprite importer (addons/nklbdev.importality provides one, but project.godot's [editor_plugins]
# enabled list omits it), so --headless --import never imports a .aseprite source: only an editor run writes
# those dests, so a checkout that only ran the gate lacks them. Folding them made two current caches never agree
# (S0c of .claude/tests/test_regression_gate_reuse.py).
function Get-ImportStamp {
    param([string] $Repo)
    $dir = Join-Path $Repo '.godot\imported'
    $unimportedExt = @('.aseprite')
    try { $tracked = @(& git -C $Repo -c core.quotePath=false ls-files -- '*.import' 2>$null) } catch { return 'none' }
    if ($LASTEXITCODE -ne 0) { return 'none' }
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($f in $tracked) {
        if (-not $f) { continue }
        if ($unimportedExt -contains [System.IO.Path]::GetExtension($f.Substring(0, $f.Length - 7)).ToLowerInvariant()) { continue }
        $text = ''
        try { $text = [System.IO.File]::ReadAllText((Join-Path $Repo $f)) } catch { continue }
        $deps = [regex]::Match($text, '(?ms)^dest_files=\[(.*?)\]')
        if (-not $deps.Success) { continue }
        foreach ($m in [regex]::Matches($deps.Groups[1].Value, '"([^"]+)"')) {
            $name = ($m.Groups[1].Value -split '/')[-1]
            $stem = [regex]::Match($name, '^(.*-[0-9a-fA-F]{32})\.')
            $dot = $name.LastIndexOf('.')
            $sideName = $(if ($stem.Success) { $stem.Groups[1].Value } elseif ($dot -gt 0) { $name.Substring(0, $dot) } else { $name }) + '.md5'
            $src = ''
            try {
                $sm = [regex]::Match([System.IO.File]::ReadAllText((Join-Path $dir $sideName)), 'source_md5="([0-9a-fA-F]+)"')
                if ($sm.Success) { $src = $sm.Groups[1].Value }
            } catch { }
            $present = $(if ([System.IO.File]::Exists((Join-Path $dir $name))) { '1' } else { '0' })
            $lines.Add("$name|$present|$src")
        }
    }
    $sorted = [string[]]$lines.ToArray()
    [Array]::Sort($sorted, [System.StringComparer]::Ordinal)
    $sha = [System.Security.Cryptography.SHA1]::Create()
    try   { $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes(($sorted -join "`n"))) }
    finally { $sha.Dispose() }
    (($bytes | ForEach-Object { $_.ToString('x2') }) -join '')
}
function Format-Short { param([string] $S) if ($S -and $S.Length -ge 10) { $S.Substring(0, 10) } else { $S } }
# Engine probe — defined EARLY because the REUSE block (gate entry) calls it; the probe call
# with its hard-stops lives at engine preflight. The toolchain is not in the tree digest
# (.runsettings/GODOT_BIN is gitignored), so a reused verdict must vouch for the machine too.
function Format-Ver {
    param([string] $V)
    if (-not $V) { return $null }
    $p = $V.Split('.'); '{0}.{1}.{2}' -f $p[0], $p[1], $(if ($p.Count -ge 3) { $p[2] } else { '0' })
}
function Get-EngineProbe {
    $csproj  = Join-Path $repo '{{PROJECT_NAME}}.csproj'
    $runset  = Join-Path $repo '.runsettings'
    $sdk = $null; $engine = $null; $godotBin = $null
    if (Test-Path $csproj) {
        $m = [regex]::Match((Get-Content $csproj -Raw), 'Godot\.NET\.Sdk/([0-9][0-9.]*)')
        if ($m.Success) { $sdk = $m.Groups[1].Value }
    }
    if (Test-Path $runset) {
        $m = [regex]::Match((Get-Content $runset -Raw), '<GODOT_BIN>(.*?)</GODOT_BIN>')
        if ($m.Success) { $godotBin = $m.Groups[1].Value.Trim() }
    }
    if ($godotBin -and (Test-Path $godotBin)) {
        $verOut = (& $godotBin --version 2>$null | Select-Object -First 1)
        if ($verOut) { $engine = ($verOut -replace '\.(stable|beta|rc|dev).*$', '').Trim() }
    }
    @{ sdk = $sdk; engine = $engine; godotBin = $godotBin; ok = ($sdk -and $engine -and ((Format-Ver $sdk) -eq (Format-Ver $engine))) }
}
# Test-DigestMatch and Get-TreeDigest come from the digest module: the REUSE decision is the one place here whose wrong
# answer is a false green, so the tree comparison has one implementation and a test (.claude/tests/test_gate_tree_digest.ps1).
. (Join-Path $PSScriptRoot 'TreeDigest.ps1')
. (Join-Path $PSScriptRoot 'CommentOnlyGate.ps1')
. (Join-Path $PSScriptRoot 'EngineErrors.ps1')

# ---------------------------------------------------------------- identity
# GodotProcess.ps1 is the ONLY home for "what is this Godot process, and whose
# checkout is it". Nothing below re-derives it.
$godotProcP = Join-Path $scripts 'GodotProcess.ps1'
if (-not (Test-Path $godotProcP)) {
    Exit-ModuleMissing 'GodotProcess.ps1'
}
. $godotProcP
# The checkout lock, runtime slots and trigger log live in ONE home (it dot-sources GodotProcess.ps1).
$runtimeSlotsP = Join-Path $scripts 'RuntimeSlots.ps1'
if (-not (Test-Path $runtimeSlotsP)) {
    Exit-ModuleMissing 'RuntimeSlots.ps1'
}
. $runtimeSlotsP
# Run-dir layout (TestResults/runs/<runId>/) lives in ONE home.
$runPoolP = Join-Path $scripts 'RunPool.ps1'
if (-not (Test-Path $runPoolP)) {
    Exit-ModuleMissing 'RunPool.ps1'
}
. $runPoolP
$script:PoolRepo = $repo
# The Integration batch model (units, plan, state, manifest, retry selection, verdict lines) lives in ONE home.
$intBatchesP = Join-Path $scripts 'IntegrationBatches.ps1'
if (-not (Test-Path $intBatchesP)) {
    Exit-ModuleMissing 'IntegrationBatches.ps1'
}
. $intBatchesP
# The activity-registry reader, the own-family predicate and the owner-root walk live in ONE home.
$peerActivityP = Join-Path $scripts 'PeerActivity.ps1'
if (-not (Test-Path $peerActivityP)) {
    Exit-ModuleMissing 'PeerActivity.ps1'
}
. $peerActivityP
# C# comment/string masking and the test-attribute diff counter live in ONE home.
$csharpSourceP = Join-Path $scripts 'CSharpSource.ps1'
if (-not (Test-Path $csharpSourceP)) {
    Exit-ModuleMissing 'CSharpSource.ps1'
}
. $csharpSourceP
# The identity of the code this run executes, for the ledger record and the retry-state transfer. The tree digest
# excludes all of .claude/ by design (harness code is not a build input), so equal game data never proves equal gate
# behavior; an unknown identity refuses reuse and transfer (TreeDigest.ps1 Get-GateIdentity).
$script:GateIdentity = Get-GateIdentity -Root (Split-Path $PSScriptRoot -Parent) -Repo $repo
# Walked now and passed to every child: a child of a detached gate has no session in its own chain, and its activity
# record must still name this gate's session. A -Detach child's own walk usually fails too (its launcher exits within
# about a second), so it keeps the live pair its launcher passed.
function Resolve-GateOwnerRoot {
    if ($o = Get-OwnerRoot) { return $o }
    $rootPid = 0
    if ([int]::TryParse([string] $env:HARNESS_OWNER_ROOT_PID, [ref] $rootPid) -and
        (Test-SlotProcessLive $rootPid $env:HARNESS_OWNER_ROOT_START)) {
        return [pscustomobject] @{ RootPid = $rootPid; RootStart = [string] $env:HARNESS_OWNER_ROOT_START }
    }
    $null
}
$script:GateOwnerRoot = Resolve-GateOwnerRoot
if ($script:GateOwnerRoot) {
    $env:HARNESS_OWNER_ROOT_PID = "$($script:GateOwnerRoot.RootPid)"
    $env:HARNESS_OWNER_ROOT_START = $script:GateOwnerRoot.RootStart
} else {
    Remove-Item Env:\HARNESS_OWNER_ROOT_PID, Env:\HARNESS_OWNER_ROOT_START -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------- held checkout
# The gate holds this checkout's lock from entry to its verdict (RuntimeSlots.ps1 Enter-HeldCheckout): its pool's held
# children run --no-build on the tree it built, and no ad-hoc run rebuilds under them. Enter-GateHeld is the gate's ONE
# wait: it holds nothing while it waits. Every exit releases the lock: Complete-Gate and the finally below call
# Exit-GateHeld, which reaps the run dir first.
$script:HeldLease = $null
$script:RunDir = $null
function Invoke-RunDirReap {
    param([string] $Site, [hashtable] $Map)
    if (-not $script:RunDir) { return }
    # A held child's Godot whose test host already exited escapes the child's own-tree reap; its --log-file still
    # names this gate's run dir.
    $found = @(Get-RunDirGodot -RunDir $script:RunDir -Map $Map)
    foreach ($o in $found) { Stop-ProcessTree -ProcessId ([int] $o.ProcessId) }
    Emit "REAP site=$Site killed=$($found.Count) scope=run-dir"
    foreach ($o in $found) { Emit ("  kill  {0} {1} run-dir" -f $o.ProcessId, ([string] $o.Name -replace '\.exe$', '')) }
}

# Who keeps $Checkout from being taken, read-only: the lock holder (named by RuntimeSlots.ps1's holder record), a live
# editor or playtest (unless -IgnoreEditor), then a foreign test runner that holds no lock. -LateOnly skips the lock
# probe, for a caller that already holds the lock. -Map is the process table (default: a fresh snapshot).
function Get-CheckoutHolders {
    param([Parameter(Mandatory)] [string] $Checkout, [switch] $LateOnly, [hashtable] $Map)
    $out = [System.Collections.Generic.List[object]]::new()
    $mk = {
        param([string] $Kind, [int] $HolderPid, [string] $Session, $Since, [string] $Label, [string] $Source)
        $held = 0
        if ($null -ne $Since) { try { $held = [int][math]::Max(0, ((Get-Date).ToUniversalTime() - ([datetime]$Since).ToUniversalTime()).TotalSeconds) } catch { } }
        [pscustomobject]@{ Kind = $Kind; Pid = $HolderPid; Session = $(if ($Session) { $Session } else { '-' }); Since = $Since; HeldSec = $held; Label = $(if ($Label) { $Label } else { '-' }); Source = $Source }
    }
    $reg = @()
    if (-not $LateOnly -and -not (Test-CheckoutLockFree -Repo $Checkout)) {
        $reg = @(Get-LivePeerActivity -OwnRoots @($PID) -ActivityDir $activityDir)
        # The record's one reader (RuntimeSlots.ps1 Get-CheckoutLockHolders); this adds the registry's kind and session.
        $lockRows = @(Get-CheckoutLockHolders -Repo $Checkout)
        if ($lockRows.Count -gt 0) {
            $hp = [int] $lockRows[0].Pid
            $act = @($reg | Where-Object { [int] $_.pid -eq $hp }) | Select-Object -First 1
            $kind = if ($act) { [string] $act.kind } else { 'run' }
            $sess = [string] $lockRows[0].Session
            if (-not $sess -and $act -and $act.PSObject.Properties['sessionId']) { $sess = [string] $act.sessionId }
            if (-not $sess -and $act -and $act.PSObject.Properties['ownerRootPid'] -and $act.ownerRootPid) { $sess = "owner:$($act.ownerRootPid)" }
            $out.Add((& $mk $kind $hp $sess $lockRows[0].Since ([string] $lockRows[0].Label) 'lock'))
        } else {
            # No live record: an older-code holder, or a failed record write. The registry candidates are the only lock
            # takers that announce themselves, so they are an approximation.
            $cand = @($reg | Where-Object { $_.PSObject.Properties['checkout'] -and [string] $_.checkout -eq $Checkout })
            $out.Add((& $mk 'unrecorded' 0 '' $null $(if ($cand.Count -gt 0) { 'candidates:' + (($cand | ForEach-Object { $_.pid }) -join ',') } else { '' }) 'lock'))
        }
    }
    if (-not $Map) { $Map = Get-ProcSnapshot }
    if (-not $IgnoreEditor) {
        foreach ($e in @(Get-LiveEditor -Checkout $Checkout -Map $Map)) {
            $since = if ($e.PSObject.Properties['CreationDate']) { $e.CreationDate } else { $null }
            $out.Add((& $mk 'editor' ([int] $e.ProcessId) '' $since ([string] $e.Name) 'editor'))
        }
    }
    foreach ($r in @(Get-CheckoutTestRunners -Repo $Checkout -Map $Map -OwnRoots @($PID))) {
        $rp = [int] $r.ProcessId
        $owner = if ($reg.Count -gt 0) { @($reg | Where-Object { Test-OwnFamily -ProcessId $rp -OwnRoots @([int] $_.pid) -Map $Map }) | Select-Object -First 1 } else { $null }
        $since = if ($r.PSObject.Properties['CreationDate']) { $r.CreationDate } else { $null }
        $sess = if ($owner -and $owner.PSObject.Properties['sessionId']) { [string] $owner.sessionId } else { '' }
        $out.Add((& $mk 'test runner' $rp $sess $since $(if ($owner) { [string] $owner.label } else { [string] $r.Name }) 'runner'))
    }
    $out.ToArray()
}

# The live holders of the locks a starved child waited on, from RuntimeSlots.ps1's one reader per lock family. -Families
# names the families the children's `lock=` operands reported; with none named it reads every family, which is what an
# older wrapper's operand-less LOCK_TIMEOUT leaves to the probe.
function Get-SlotHolders {
    param([string] $Checkout = '', [string[]] $Families = @())
    @(Get-LockHolders -Repo $Checkout -Families $Families)
}

# This run's children that came back LOCKED, across every pool (a retry pool replaces $script:PoolResults).
function Get-LockedChildren {
    @($script:LockedChildren)
}

# The lock families this run's LOCKED children named, once each, in the order run_test_suite.ps1 takes them.
function Get-LockedFamilies {
    param([object[]] $Results = @())
    $named = @($Results | Where-Object { $_.PSObject.Properties['lock'] -and $_.lock } | ForEach-Object { [string] $_.lock } | Select-Object -Unique)
    $roster = @($script:LockFamilies.Keys)
    @(@($roster | Where-Object { $_ -in $named }) + @($named | Where-Object { $_ -notin $roster }))
}

function Format-HolderSince { param($When) if ($null -eq $When -or '' -eq $When) { return '-' }; try { ([datetime] $When).ToUniversalTime().ToString('HH:mm:ssZ') } catch { '-' } }
function Format-HolderLine {
    param($H)
    $pidText = if ($H.Kind -eq 'unrecorded') { '-' } else { "$($H.Pid)" }
    $sess = if ([string] $H.Session -and ([string] $H.Session).Length -gt 8 -and ([string] $H.Session) -notlike 'owner:*') { ([string] $H.Session).Substring(0, 8) } else { [string] $H.Session }
    "holder=$(([string] $H.Kind) -replace ' ', '-') pid=$pidText session=$sess since=$(Format-HolderSince $H.Since) held=$($H.HeldSec)s label=`"$(([string] $H.Label) -replace '"', "'")`""
}

# The entry wait's one BUSY verdict: the holders its own probe found, or the machine lanes it waited on when the lane
# stage blocked (`-LaneWaited`, Enter-GateHeld's own fact) and no checkout holder is left. Only that block reads the
# lanes, and the line then carries lock=machine-slots, so the verdict names the lock it actually waited on; an
# unrelated live lane holder never becomes the cause.
function Complete-EntryBusy {
    param([string] $Site, [string] $Checkout, [object[]] $Holders = @(), [int] $WaitedSec = 0, [bool] $LaneWaited = $false)
    $h = @($Holders)
    if ($h.Count -eq 0) { $h = @(Get-CheckoutHolders -Checkout $Checkout) }
    $lock = ''
    if ($h.Count -eq 0 -and $LaneWaited) {
        $h = @(Get-SlotHolders -Checkout $Checkout -Families 'machine-slots')
        if ($h.Count -gt 0) { $lock = 'machine-slots' }
    }
    $next = if ($h.Count -gt 0) { Get-BusyNext $h[0] } else { 're-invoke: the holder left as the wait ended' }
    Complete-Busy -Site $Site -Holders $h -WaitedSec $WaitedSec -Next $next -Lock $lock
}

# The step the BUSY line names, by what held the checkout.
function Get-SlotNext {
    param([object[]] $Holders = @())
    $pids = @($Holders | ForEach-Object { $_.Pid })
    if ($pids.Count -gt 0) { "re-invoke with -RetryOnly after slot holders $($pids -join ',') end; never kill them" }
    else { 're-invoke with -RetryOnly: the slot holders left as the gate ended' }
}
function Get-BusyNext {
    param($H)
    switch ($H.Source) {
        'lock' {
            if ($H.Kind -eq 'unrecorded') { 're-invoke after the run holding this checkout ends (' + $(if ($H.Label) { $H.Label } else { 'no candidate recorded' }) + '); never kill it' }
            else { "re-invoke after pid $($H.Pid) ends (raise -WaitSec to wait longer); never kill it" }
        }
        'editor' {
            if ($script:TwinSyncReason) { "fix the twin sync ($(([string] $script:TwinSyncReason) -replace '"', "'")) or close the editor, then re-invoke" }
            else { 'close the editor, or re-invoke: a fresh gate routes a live checkout to its twin' }
        }
        'runner' { "wait for pid $($H.Pid) to end (it holds no lock: an older wrapper or a raw dotnet test); never kill it" }
        default { 'wait for the holder to end, then re-invoke; never kill it' }
    }
}

# The gate's one BUSY verdict (exit 7, no verdict): one BUSY line, a detail section naming every holder, then the verdict.
# -Lock names the lock family a starved child waited on (its wrapper's `lock=` operand); the line omits it when the
# caller knows none. Nothing failed; the holders are never touched.
function Complete-Busy {
    param([Parameter(Mandatory)] [string] $Site, [object[]] $Holders = @(), [Parameter(Mandatory)] [string] $Next, [int] $WaitedSec = 0, [string] $Lock = '')
    $hs = @($Holders)
    $line = if ($hs.Count -gt 0) { Format-HolderLine $hs[0] } else { 'holder=none pid=- session=- since=- held=0s label="-"' }
    $lockText = if ($Lock) { " lock=$Lock" } else { '' }
    Emit "BUSY site=$Site$lockText $line waited=${WaitedSec}s others=$([math]::Max(0, $hs.Count - 1)) next=`"$($Next -replace '"', "'")`""
    $list = if ($hs.Count -gt 0) { ($hs | ForEach-Object { "- $(Format-HolderLine $_)" }) -join "`n" } else { '- (the holder left before the final probe)' }
    Add-Detail "## Busy — no verdict`n`nSite: $Site$(if ($Lock) { ". Lock waited on: $Lock" }). Waited ${WaitedSec}s of -WaitSec $WaitSec.`n`n$list`n`nNext: $Next`n`nNothing failed; this is not a regression signal. Never kill a holder."
    Complete-Gate 'BUSY' 7
}

# The gate's one wait. Returns holding $Checkout's lock, with no live editor on it (unless -IgnoreEditor) and no foreign
# test runner on it. Until then it holds nothing: no lease, no twin lock, no runtime slot, and its activity record says
# kind=waiter. At -WaitSec it ends the gate BUSY (exit 7), naming the holder. It only reads; it never kills or signals a
# holder. The lock is taken in 5 s slices: a release (or an abandonment) is seen at once, and the one probe made while
# holding it (an editor or runner that slipped in) lets it go again before any sleep.
function Enter-GateHeld {
    param([Parameter(Mandatory)] [string] $Checkout, [Parameter(Mandatory)] [ValidateSet('entry', 'twin', 'source')] [string] $Site)
    $lease = Get-Variable -Scope Script -Name HeldLease -ValueOnly -ErrorAction SilentlyContinue
    $twinLock = Get-Variable -Scope Script -Name TwinLock -ValueOnly -ErrorAction SilentlyContinue
    if ($lease -or $twinLock) { throw "Enter-GateHeld($Site) entered holding a lock" }
    $script:ActivityKind = 'waiter'
    $t0 = Get-Date
    $deadline = $t0.AddSeconds($WaitSec)
    $state = @{ Key = ''; Next = $t0 }
    $say = {
        param($hs)
        $now = Get-Date
        $key = "$($hs[0].Kind):$($hs[0].Pid):$($hs.Count)"
        if ($key -eq $state.Key -and $now -lt $state.Next) { return }
        $state.Key = $key
        $state.Next = $now.AddSeconds($script:WaitTickSec)
        Emit ("WAIT site=$Site checkout=$(Split-Path -Leaf $Checkout) $(Format-HolderLine $hs[0]) others=$($hs.Count - 1) " +
              "waited=$([int]($now - $t0).TotalSeconds)s left=$([int][math]::Max(0, ($deadline - $now).TotalSeconds))s")
    }
    $h = @()
    $laneWaited = $false
    while ($true) {
        $h = @(Get-CheckoutHolders -Checkout $Checkout)
        if ($h.Count -gt 0) { & $say $h }
        $lockOnly = ($h.Count -gt 0 -and @($h | Where-Object { $_.Source -ne 'lock' }).Count -eq 0)
        if ($h.Count -eq 0 -or $lockOnly) {
            $takeMs = [int][math]::Min(5000, [math]::Max(0, ($deadline - (Get-Date)).TotalMilliseconds))
            $l = Enter-HeldCheckout -Repo $Checkout -Label "gate $runId" -TimeoutMs $takeMs
            # A checkout can be free while every machine lane is taken: the take then waits its 5 s slice and comes
            # back with no lane (or holds one after a wait). That is a wait too, and the REUSE re-check below wants it.
            # The lane stage also counts the broker's own start, so only a full second is a lane wait.
            $laneWait = if ($l.Acquired -and $l.Row) { [double]$l.Row.wait.lane } else { 0 }
            $laneWaited = $laneWaited -or ($l.Blocker -eq 'machine-slots') -or ($laneWait -ge 1)
            if ($l.Acquired) {
                $late = @(Get-CheckoutHolders -Checkout $Checkout -LateOnly)
                if ($late.Count -eq 0) {
                    $script:Waited = ($state.Key -ne '') -or $laneWaited
                    # A quiet checkout waited for nothing: the probe's own time is not a wait.
                    $waitedSec = if ($script:Waited) { [int]((Get-Date) - $t0).TotalSeconds } else { 0 }
                    Emit "WAIT site=$Site acquired=1 waited=${waitedSec}s abandoned=$([int][bool]$l.Abandoned)"
                    Emit "HELD site=enter acquired=1 waitMs=$($l.WaitMs) abandoned=$([int][bool]$l.Abandoned) reaped=$(@($l.Reaped).Count)"
                    $script:HeldLease = $l
                    $script:ActivityKind = 'gate'
                    Update-ActivityRecord -Label "held $Checkout"
                    return
                }
                Exit-HeldCheckout -Lease $l
                $h = $late
                & $say $h
            }
        } else {
            $left = ($deadline - (Get-Date)).TotalSeconds
            if ($left -gt 0) { Start-Sleep -Milliseconds ([int][math]::Min(5000, $left * 1000)) }
        }
        if ((Get-Date) -ge $deadline) { break }
    }
    $waited = [int]((Get-Date) - $t0).TotalSeconds
    Complete-EntryBusy -Site $Site -Checkout $Checkout -Holders $h -WaitedSec $waited -LaneWaited $laneWaited
}
function Exit-GateHeld {
    if (-not $script:HeldLease) { return }
    $l = $script:HeldLease
    $script:HeldLease = $null
    try { Invoke-RunDirReap -Site 'held-exit' } catch { }
    try { Exit-HeldCheckout -Lease $l } catch { Write-Host "HELD release-error=$($_.Exception.Message)" }
}

# ---------------------------------------------------------------- activity registry
# Advisory telemetry only — never a correctness mechanism. Every write is
# swallowed, because a gate must not fail on a temp-file hiccup.
# The record's owner root (PeerActivity.ps1 Get-OwnerRoot) is the axis that tells "my session's run" apart from a
# concurrent session's when both share ONE checkout; it is captured at record-creation time, never re-derived later.
function Update-ActivityRecord {
    param([string] $Label)
    if (-not $script:ActivityOn) { return }
    try {
        $now = (Get-Date -AsUTC -Format 'yyyy-MM-ddTHH:mm:ssZ')
        $rec = [ordered]@{
            pid         = $PID
            procStart   = $script:ActivityProcStart
            # 'gate' means "I hold this checkout's lease and am consuming the build output and the test locks". A
            # gate waiting in Enter-GateHeld holds NEITHER, so it is 'waiter' until the lease is taken. Every reader
            # that keys on kind eq 'gate' (the cross-checkout PEERS report, Get-LivePeerActivity) therefore ignores a
            # waiting gate, which stays visible to operators without blocking anyone.
            kind        = $script:ActivityKind
            checkout    = $repo
            sessionId   = $(if ($env:CLAUDE_SESSION_ID) { $env:CLAUDE_SESSION_ID } elseif ($env:CLAUDE_CODE_SESSION_ID) { $env:CLAUDE_CODE_SESSION_ID } else { $null })
            ownerRootPid   = $(if ($script:GateOwnerRoot) { $script:GateOwnerRoot.RootPid }   else { $null })
            ownerRootStart = $(if ($script:GateOwnerRoot) { $script:GateOwnerRoot.RootStart } else { $null })
            label       = $Label
            startedAt   = $script:ActivityStart
            heartbeatAt = $now
            # A waiting gate is deliberately idle for its whole -WaitSec window (default 1800s), so advertising a
            # gate's 600s made every long wait read as stale/hung to peers and to the activity hook. Advertise the
            # window each kind actually occupies.
            expectedSec = $(if ($script:ActivityKind -eq 'waiter' -and $WaitSec -gt 0) { $WaitSec } else { 600 })
        }
        Set-Content -Path $script:ActivityPath -Value ($rec | ConvertTo-Json -Depth 4) -Encoding utf8
    } catch { }
}
function Start-ActivityRecord {
    try {
        New-Item -ItemType Directory -Force -Path $activityDir | Out-Null
        $script:ActivityPath      = Join-Path $activityDir "gate-$PID.json"
        $script:ActivityStart     = (Get-Date -AsUTC -Format 'yyyy-MM-ddTHH:mm:ssZ')
        $script:ActivityProcStart = (Get-ProcessStartStamp -ProcessId $PID).ToString('yyyy-MM-ddTHH:mm:ssZ')
        $script:ActivityOn        = $true
        Update-ActivityRecord -Label 'start'
    } catch { $script:ActivityOn = $false }
}
function Stop-ActivityRecord {
    try { if ($script:ActivityPath) { Remove-Item -Path $script:ActivityPath -Force -ErrorAction SilentlyContinue } } catch { }
}

# ---------------------------------------------------------------- godot adapters
# Field probes only — identity itself comes from GodotProcess.ps1. Kept local
# because the process-record shape (CIM vs Diagnostics.Process) is the module's
# choice, not this file's.
function Get-ProcPid {
    param($P)
    foreach ($n in @('ProcessId', 'Id')) {
        if ($null -ne $P -and $P.PSObject.Properties[$n]) { return [int]$P.$n }
    }
    0
}
function Assert-TreeStable {
    # The gate builds ONCE (BUILD=OK above) and its held children run --no-build against that
    # build. A concurrent session's mid-run edit leaves the verdict describing a tree that no
    # longer exists, while BUILD=OK at the top vouches for it. The digest re-check names the
    # cause instead. The gate's own artifacts
    # (baseline, durations manifest, TestResults/) and the agent-artifact trees
    # (.claude/scratch/, .claude/auto-memory/, .claude/plans/) are excluded from the
    # digest, so the gate cannot trip itself — and a peer session's memory/plan writes
    # (design drives) are not under test either.
    param([string] $Phase)
    $now = Get-TreeDigest -Repo $repo
    if (Test-DigestMatch $now.digest $script:RunTree.digest) {
        if ($now.head -ne $script:RunTree.head) {
            # Equal content under a moved HEAD: a peer committed bytes already on disk or
            # digest-excluded paths, so nothing tested changed. Write-Host, NOT Emit: this path
            # RETURNS, and a caller that captures its output would receive the line as a value.
            $line = "TREE_HEAD_MOVED phase=$Phase from=$(Format-Short $script:RunTree.head) to=$(Format-Short $now.head) action=continue"
            Write-Host $line
            Update-ActivityRecord -Label $line
            $script:RunTree = $now
        }
        return
    }
    # Name the delta: an INVALID that doesn't say WHICH path moved forces post-hoc
    # archaeology against a transient state that may already be gone.
    $delta = @()
    try {
        $startE = @($script:RunTree.entries); $nowE = @($now.entries)
        $delta = @(Compare-Object -ReferenceObject $startE -DifferenceObject $nowE |
                   ForEach-Object { "$(if ($_.SideIndicator -eq '=>') { 'NOW ' } else { 'WAS ' })$($_.InputObject)" })
    } catch { $delta = @("(entry diff unavailable: $($_.Exception.Message))") }
    Emit "TREE_CHANGED=1 phase=$Phase delta=$($delta.Count)"
    foreach ($d in @($delta | Select-Object -First 20)) { Emit "TREE_DELTA $d" }
    Add-Detail ("## Tree changed mid-run ($Phase)`n`nThe working tree's digest differs from the run-start digest. A concurrent session's edit (or your own edit under test) invalidates every result after the change — later batches would fail with compile errors that present as test failures. Results are INVALID, not a regression. Re-run when the tree is stable.`n`nChanged entries:`n" + (($delta | Select-Object -First 50) -join "`n"))
    Complete-Gate 'INVALID' 2
}

function Test-EditorAppeared {
    if ($IgnoreEditor) { return $false }
    @(Get-LiveEditor -Checkout $repo -Map (Get-ProcSnapshot)).Count -gt 0
}
function Complete-EditorAppeared {
    param([string] $Phase)
    Emit "EDITOR detected=1 phase=$Phase"
    Add-Detail "A Godot editor appeared on this checkout at phase '$Phase'. The gate and the editor share ``.godot/mono/temp/bin/Debug/{{PROJECT_NAME}}.dll``, so they are mutually destructive; the editor wins unconditionally. The run is torn down and ends BUSY."
    $eds = @(Get-CheckoutHolders -Checkout $repo -LateOnly | Where-Object { $_.Kind -eq 'editor' })
    Complete-Busy -Site 'editor-midrun' -Holders $eds -Next 're-invoke: a fresh gate routes a live checkout to its twin'
}
function Assert-NoEditor {
    param([string] $Phase)
    if (Test-EditorAppeared) { Complete-EditorAppeared -Phase $Phase }
}

# exit != 0 with no 'Failed: N, Passed: M' line is the documented external-kill
# signature — but ONLY a signature. It becomes CONTENTION when a live peer
# harness run overlapped the window, never on the signature alone.
function Get-SuitePeers {
    # Suite-boundary peer snapshot + $script:PeersSeen tracker in one call: a peer that
    # contended with a suite and then exited is the common shape, and the INCOMPLETE->BUSY
    # conversion needs the overlap fact (and the peer's record, to name it) even after the peer is gone.
    $p = @(Get-LivePeerActivity -OwnRoots @($PID) -ActivityDir $activityDir)
    if ($p.Count -gt 0) {
        $script:PeersSeen = $true
        $script:PeersSeenList = @($script:PeersSeenList) + @($p)
    }
    $p
}

function Assert-NotContention {
    # $PeersAtStart is what makes this correct. Sampling only at call time — i.e. AFTER the suite has
    # finished — misses the peer that contended and then exited, which is the common shape: the peer's
    # run ending is often exactly what let ours finish. Measured 2026-08-13: Logic burned its 480s cap
    # against a concurrent gate, that gate exited first, the live peer read returned empty, and an
    # obvious contention artifact was adjudicated as a real UNPARSED result. Contention holds if a peer
    # was live at EITHER end of the window.
    param($R, [datetime] $StartedAt, [string] $Label, $PeersAtStart = @())
    # LOCK_TIMEOUT/LOCKED are the runner's own machine-busy statuses — the LOCKED tier owns their
    # classification deterministically. CONTENTION stays for the external-kill signature only;
    # adjudicating a known lock expiry against the advisory registry is what re-opens the
    # INVALID path the LOCKED tier closes.
    if ((Get-Prop $R 'status' '') -in @('LOCK_TIMEOUT', 'LOCKED')) { return }
    if ([int](Get-Prop $R 'exit'   -Default 0)  -eq 0) { return }
    if ([int](Get-Prop $R 'passed' -Default -1) -ge 0) { return }
    $peers = @(Get-LivePeerActivity -OwnRoots @($PID) -ActivityDir $activityDir)
    if ($peers.Count -eq 0) { $peers = @($PeersAtStart) }
    if ($peers.Count -eq 0) { return }
    Emit "SUITE $Label contention=1 peers=$($peers.Count)"
    Add-Detail "## $Label — CONTENTION`n"
    Add-Detail "The wrapper exited non-zero and printed no ``Failed: N, Passed: M`` line (the external-kill signature), AND a live peer harness run overlapped this suite (started $($StartedAt.ToString('u'))). This is machine contention, not a regression — the counts prove nothing."
    foreach ($p in $peers) {
        Add-Detail ("- peer pid={0} kind={1} label='{2}' checkout={3} startedAt={4} session={5}" -f `
            (Get-Prop $p 'pid' '?'), (Get-Prop $p 'kind' '?'), (Get-Prop $p 'label' '?'),
            (Get-Prop $p 'checkout' '?'), (Get-Prop $p 'startedAt' '?'), (Get-Prop $p 'sessionId' 'n/a'))
    }
    Add-Detail 'Re-run once the peer clears. A genuine defect reproduces without the peer and reports as FAIL.'
    Complete-Gate 'CONTENTION' 8
}

# ---------------------------------------------------------------- detached spawn
# Nothing above this point takes a lock, writes a record, or spawns work, so the parent can
# hand off here and leave without anything to unwind. The child runs the whole wait.
if ($Detach) {
    $outPath = Join-Path $logDir "gate_run_$runId.out"
    $errPath = Join-Path $logDir "gate_run_$runId.err"
    # Plain array output, no comma-wrap: a wrapped return would nest and die on an Object[] element inside ArgumentList.
    $childArgs = @(Get-GateArgs -Repo $repo -StaticOnly:$StaticOnly -NoBaselineUpdate:$NoBaselineUpdate -RetryOnly:$RetryOnly -NoReuse:$NoReuse)
    if ($IgnoreEditor) { $childArgs += '-IgnoreEditor' }
    $childArgs += @('-WaitSec', "$WaitSec")
    Invoke-GateDetach -ScriptPath $PSCommandPath -ChildArgs $childArgs -OutPath $outPath -ErrPath $errPath -Mode $script:Mode
    exit 0
}

# ---------------------------------------------------------------- stage watcher
# The supported Monitor for `-Detach`. Read-only: no lock, no record, no gate. It streams each
# stage line and each finished-batch transition once, then returns on the run's VERDICT=. Batch rows stream only from a
# state file whose `runId` is the run named by OUT (`gate_run_<runId>.out`); the file persists across runs, so any other
# run's rows are stale. When the
# `.pid` sidecar `-Detach` wrote beside OUT names a process that is gone and OUT holds no VERDICT=, it
# prints one dead-run line and sets $script:WatchExit to 1; an OUT with no sidecar is only ever ended by VERDICT=.
function Invoke-StageWatch {
    param([string] $OutPath, [string] $BatchPath = '', [int] $IntervalSec = 10)
    $script:WatchExit = 0
    $pidFile = [System.IO.Path]::ChangeExtension($OutPath, '.pid')
    if (-not $OutPath) { throw 'stage watch needs -Out <the detached run OUT path>' }
    if ($IntervalSec -lt 1) { throw '-WatchIntervalSec must be a positive integer' }
    $stage = '^(REAP|PEERS|WAIT |BUSY |ENGINE|GUARDS|BUILD|DOCS|HELD|TRX_DIR|QUARANTINE|POOL|RETRY|UNIT|SUITE|BATCH|EDITOR|IMPORT_GATE|BASELINE|TREE_CHANGED|GATE_ERROR|VERDICT)'
    $watchedRun = if ($OutPath -match '(?:^|[\\/])gate_run_(.+)\.out$') { $Matches[1] } else { '' }
    $seen = [System.Collections.Generic.HashSet[string]]::new()
    while ($true) {
        $done = $false
        $gone = $false
        if (Test-Path -LiteralPath $pidFile) {
            $rec = Get-Content -LiteralPath $pidFile -Raw -ErrorAction SilentlyContinue
            if ($rec -match 'pid=(\d+)') {
                $proc = Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue
                $gone = $null -eq $proc
                if (-not $gone -and $rec -match 'start=(\S+)') {
                    $began = [datetime]::Parse($Matches[1], [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AdjustToUniversal)
                    $live = Get-ProcessStartStamp -ProcessId $proc.Id
                    $gone = (-not $live) -or [math]::Abs(($live - $began).TotalSeconds) -gt 2
                }
            }
        }
        foreach ($m in @(Select-String -Path $OutPath -Pattern $stage -ErrorAction SilentlyContinue)) {
            $line = $m.Line.TrimEnd("`r")
            if ($line -and $seen.Add($line)) {
                Write-Output $line
                if ($line.StartsWith('VERDICT=')) { $done = $true }
            }
        }
        if ($BatchPath -and (Test-Path -LiteralPath $BatchPath)) {
            $doc = $null
            try { $doc = Get-Content -LiteralPath $BatchPath -Raw | ConvertFrom-Json } catch { }
            $docRun = if ($null -ne $doc -and $doc.PSObject.Properties['runId']) { [string]$doc.runId } else { '' }
            $batches = @(if ($docRun -and $docRun -eq $watchedRun) { $doc.batches } else { @() })
            foreach ($b in $batches) {
                if ($null -eq $b -or $b.status -eq 'PENDING') { continue }
                $line = '{0} {1} passed={2} failed={3}' -f $b.label, $b.status, $b.passed, $b.failed
                if ($seen.Add($line)) { Write-Output $line }
            }
        }
        if ($done) { return }
        if ($gone) {
            Write-Output "WATCH_DEAD the detached run exited without a VERDICT= OUT=$OutPath ERR=$([System.IO.Path]::ChangeExtension($OutPath, '.err')) next: rerun the gate"
            $script:WatchExit = 1
            return
        }
        Start-Sleep -Seconds $IntervalSec
    }
}

if ($Watch) {
    $batchPath = if ($Batches) { $Batches } else { Join-Path $logDir 'integration_batches.json' }
    Invoke-StageWatch -OutPath $Out -BatchPath $batchPath -IntervalSec $WatchIntervalSec
    exit $script:WatchExit
}

# ---------------------------------------------------------------- cross-session REUSE
# A peer's completed verdict for byte-identical content + the same gate code + the same coverage contract + a live
# toolchain probe IS this run's verdict — the cheapest way to stop two gates fighting is for
# the second not to run. Called at gate entry, and again once the gate holds the checkout after a wait or a twin
# sync: a gate that waited behind a peer's run takes the lock after the peer's ledger record landed (Complete-Gate
# writes it before it releases), so the second look finds the verdict the wait was for. Never fires for -NoReuse;
# always re-probes the engine (the gitignored toolchain is not in the digest). A reused FAIL
# carries the producer's failing-test list so the exit-1 adjudication presents real failures.
function Invoke-LedgerReuse {
    if ($NoReuse) { return }
    Enter-Stage 'reuse'
    $curDigest = (Get-TreeDigest -Repo $repo).digest
    $curStamp  = Get-ImportStamp -Repo $repo
    $nowUtc    = (Get-Date).ToUniversalTime()
    $best      = $null
    # -RetryOnly asks for the missing or red batches to re-run, so a red producer never serves it.
    $servable  = if ($RetryOnly) { @('PASS', 'STATIC_PASS') } else { @('PASS', 'FAIL', 'WARN', 'STATIC_PASS') }
    # This checkout's own ledger (records older than the shared one live only here) and every checkout's shared one.
    $ledgerFiles = @(@($ledgerDir, $sharedLedgerDir) | Select-Object -Unique | ForEach-Object {
        Get-ChildItem -Path $_ -Filter '*.result.json' -ErrorAction SilentlyContinue } | Sort-Object Name -Descending)
    foreach ($f in $ledgerFiles) {
        $rec = $null
        try { $rec = Get-Content -Path $f.FullName -Raw | ConvertFrom-Json } catch { continue }
        if ((Get-Prop $rec 'mode' '') -ne $script:Mode) { continue }
        if ((Get-Prop $rec 'status' '') -notin $servable) { continue }
        if (-not (Test-DigestMatch ([string](Get-Prop $rec 'treeDigest' '')) $curDigest)) { continue }
        # Equal game bytes do not prove equal gate behavior: a record without a known identity, or one from different
        # gate code, is another gate's verdict. Test-DigestMatch refuses an empty side, so unknown never matches.
        if (-not (Test-DigestMatch ([string](Get-Prop $rec 'gateIdentity' '')) $script:GateIdentity)) { continue }
        if (-not (Test-DigestMatch ([string](Get-Prop $rec 'importStamp' '')) $curStamp)) { continue }
        $fin = $null
        try { $fin = ([datetime](Get-Prop $rec 'finishedAt' '')).ToUniversalTime() } catch { }
        if (-not $fin) { continue }
        if (($nowUtc - $fin).TotalHours -gt 6) { continue }
        $best = $rec; break
    }
    if ($best -and (Get-EngineProbe).ok) {
        $from = [string](Get-Prop $best 'id' '?')
        $ageM = [int](($nowUtc - ([datetime](Get-Prop $best 'finishedAt' ''))).TotalMinutes)
        $script:ReusedFrom = $from
        # The reused run's own record must carry the CURRENT tree (a null RunTree would throw under
        # StrictMode and the record would never land). The producer's verdict is only valid for its own
        # digest, which the scan already verified matches this one.
        $script:RunTree = Get-TreeDigest -Repo $repo
        $producerAction = [string](Get-Prop $best 'baselineAction' 'unknown')
        Emit "REUSE from=$from mode=$($script:Mode) age=${ageM}m session=$(Get-Prop $best 'sessionId' 'n/a') checkout=$(Get-Prop $best 'checkout' 'unrecorded')"
        Emit "BASELINE action=none reason=reused producer-action=$producerAction"
        Add-Detail "## REUSE`n`nThis run reused the verdict of run **$from** (${ageM}m old): content-exact digest match, identical mode ($($script:Mode)), engine probe re-run and OK. The producer's baseline action: $producerAction. A reused verdict is a run against byte-identical content and toolchain — report it as such, never as a fresh run."
        if ((Get-Prop $best 'status' '') -eq 'FAIL') {
            $pft = @(Get-Prop $best 'failedTests' @())
            if ($pft.Count -gt 0) {
                $script:ReusedFailedTests = @($pft)
                Add-Detail "### Failing tests (from the producer's run)"
                $pft | ForEach-Object { Add-Detail "- $_" }
            } else {
                Add-Detail "Producer record carries no failing-test list; its detail file: $(Get-Prop $best 'detail' '?')"
            }
        }
        if ((Get-Prop $best 'coverage' '') -eq 'comment-only') {
            $script:CommentOnlyEvidence = Get-Prop $best 'commentOnly' $null
        }
        Complete-Gate ([string](Get-Prop $best 'status' 'PASS')) ([int](Get-Prop $best 'exitCode' 0))
    }
    Stop-Stage
}

Start-ActivityRecord
try {

# ---------------------------------------------------------------- entry: reuse, route, wait
# REUSE first, before any wait: it takes no locks, spawns nothing and touches no build output, so it is safe beside a
# live editor and a busy checkout; its only external call is the engine probe. The route is decided once, here, with no
# sync and no lock. Then Enter-GateHeld waits (holding nothing) for the routed checkout and takes its lock; a twin is
# synced only under its own lock, which closes the twin-lock deadlock by construction. Logs and ledger rows live in the
# source's scratch until the sync re-points the gate at the twin.
Invoke-LedgerReuse
$route = [pscustomobject]@{ Path = $repo; Twin = $false }
if (-not $IgnoreEditor) {
    try { $route = Get-RunRoute -Repo $repo }
    catch { $script:TwinSyncReason = $_.Exception.Message; Emit "TWIN_SYNC_FAILED source=$repo reason=$($script:TwinSyncReason)" }
}
if ($route.Twin) {
    # NOT $twinSource: variable names are case-insensitive, so that would be $script:TwinSource, which means "synced".
    $srcRepo = $repo
    Enter-GateHeld -Checkout $route.Path -Site twin
    $script:TwinHashes = Get-TwinOutputHashes -Source $srcRepo -Paths $script:GateOutputs
    try {
        $twinSynced = Sync-TwinCheckout -Source $srcRepo
        $script:TwinSource = $srcRepo
        Emit "TWIN=$($twinSynced.Path) source=$srcRepo digest=$($twinSynced.Digest)"
        Set-GateCheckout -Path $twinSynced.Path
    } catch {
        # The twin cannot be synced: the editor on the source is the holder. Let go of the twin before waiting on it.
        $script:TwinSyncReason = $_.Exception.Message
        $script:TwinHashes = $null
        Emit "TWIN_SYNC_FAILED source=$srcRepo reason=$($script:TwinSyncReason)"
        Exit-TwinLock
        Exit-GateHeld
        Enter-GateHeld -Checkout $srcRepo -Site source
    }
} else {
    Enter-GateHeld -Checkout $repo -Site entry
}
if ($script:Waited -or $route.Twin) { Invoke-LedgerReuse }

# ---------------------------------------------------------------- python
Enter-Stage 'preflight'
$py = Get-PythonCommand
if (-not $py) {
    Emit 'PREFLIGHT=BLOCKED reason=no-python-interpreter'
    Add-Detail 'None of python3/python/py resolved on PATH; the 1b-1h static guards cannot run.'
    Complete-Gate 'BLOCKED' 4
}

function Get-TestWorkInProgress {
    param([string] $Repo)
    $paths = @(& git -C $Repo status --porcelain -- Tests/ 2>$null | Where-Object {
        $_ -notmatch 'Tests/regression_baseline\.json' -and $_ -notmatch 'Tests/integration_batch_durations\.json'
    })
    return @{ readable = ($LASTEXITCODE -eq 0); paths = $paths }
}

# The baseline ratchet's one decision: are a green run's WARN/PARTIAL count drops explained by committed test
# deletions, and what does the baseline become? It reads the world only through the two scriptblocks the gate
# injects - $ReadGit (one captured `git -C <repo>` call) and $ReadTestWip (the write-time test-WIP read) - so a
# proof plants every fact and starts no git, gate or suite. It never writes, prints or completes the gate:
# WriteText is the exact text to write, Emit the lines to print, and Action/Verdict/Code the values the gate
# threads into its record and Complete-Gate (Verdict $null lets the gate finish PASS; Action $null leaves
# $script:BaselineAction as it was).
function Invoke-BaselineRatchet {
    param(
        [Parameter(Mandatory)] $SuiteResults,                 # key -> @{ r = suite result; t = tier }
        [Parameter(Mandatory)] $Baseline,                     # the parsed Tests/regression_baseline.json
        [Parameter(Mandatory)] [AllowEmptyString()] [string] $BaselineRaw,
        [Parameter(Mandatory)] [AllowEmptyString()] [string] $RawStamp,   # Baseline.updated_on_commit
        [Parameter(Mandatory)] $TestWip,                      # Get-TestWorkInProgress at drop evaluation
        [Parameter(Mandatory)] [scriptblock] $ReadTestWip,    # -> @{ readable; paths }, read at the write gate
        [Parameter(Mandatory)] [scriptblock] $ReadGit,        # one git argument list -> @{ Ok; Text; Lines }
        [Parameter(Mandatory)] [AllowEmptyString()] [string] $IntComplete,
        $EngineProfile,
        [bool] $Reestablish,
        [switch] $NoBaselineUpdate,
        [bool] $Recompiled
    )
    $detail = [System.Collections.Generic.List[string]]::new()
    $emits  = [System.Collections.Generic.List[string]]::new()
    $lowerings = [ordered]@{}
    $action = $null
    function New-RatchetResult {
        param($Action, $Verdict, $Code, $WriteText)
        [pscustomobject]@{ Action = $Action; Verdict = $Verdict; Code = $Code
                           Detail = @($detail); Emit = @($emits); WriteText = $WriteText }
    }

    $tiers = @($SuiteResults.Keys | ForEach-Object { $SuiteResults[$_].t.tier })
    # PARTIAL is the same clean drop, only smaller than the WARN band: committed deletions explain it the same way.
    if ($tiers -contains 'WARN' -or $tiers -contains 'PARTIAL') {
        if ($TestWip.paths.Count -gt 0) {
            $action = 'skipped:uncommitted-test-changes'
            $emits.Add('BASELINE action=skipped reason=uncommitted-test-changes')
        } elseif ($TestWip.readable) {
            $baseRead = if ($RawStamp) { & $ReadGit @('rev-parse', '--verify', '--quiet', "$RawStamp^{commit}") }
                        else { @{ Ok = $false; Text = $null; Lines = @() } }
            $deletionBase = [string]$baseRead.Text
            $deletionBaseReadable = ($RawStamp -and $baseRead.Ok -and "$deletionBase" -match '^[0-9a-f]{40}(?:[0-9a-f]{24})?$')
            foreach ($k in $SuiteResults.Keys) {
                $sr = $SuiteResults[$k]
                if ($sr.t.tier -notin @('WARN', 'PARTIAL') -or $sr.r.failed -ne 0) { continue }
                if ($k -eq 'Integration' -and $IntComplete -ne 'OK') { continue }
                $drop = [int]$Baseline.suites.$k.passed - $sr.r.passed
                if (-not $deletionBaseReadable) {
                    $detail.Add("Count drop remains unexplained for ${k}: unreadable-baseline-commit ($RawStamp).")
                    continue
                }
                $diffRead = & $ReadGit @('diff', '--no-ext-diff', '--no-textconv', '--no-renames', '--unified=2147483647', "${deletionBase}..HEAD", '--', ":(glob)Tests/$k/**/*.cs")
                if (-not $diffRead.Ok) {
                    $detail.Add("Count drop remains unexplained for ${k}: unreadable-test-diff.")
                    continue
                }
                $delta = Get-TestAttributeDelta -Patch @($diffRead.Lines)
                $detail.Add("Count-drop evidence for ${k}: drop=$drop deleted=$($delta.removed) added=$($delta.added)$(if (-not $delta.readable) { " reason=$($delta.reason)" }).")
                if ($delta.readable -and $drop -le ($delta.removed - $delta.added)) {
                    $lowerings[$k] = @{ drop = $drop; removed = $delta.removed; added = $delta.added }
                    $sr.t = @{ tier = 'PASS'; note = 'moderate drop explained by committed test deletions' }
                }
            }
            $tiers = @($SuiteResults.Keys | ForEach-Object { $SuiteResults[$_].t.tier })
        }
    }
    if ($tiers -contains 'WARN' -or $tiers -contains 'PARTIAL') {
        $detail.Add('The count drop remains unexplained or its deletion evidence is unavailable. The baseline was NOT written; commands/regression_gate.md (WARN row) says when the session asks the user.')
        return (New-RatchetResult $action 'WARN' 3 $null)
    }
    # Unreachable while the tiers hold (a Sanity without execution evidence tiers INVALID, UNPARSED, INCOMPLETE, LOCKED or
    # HANG), and fatal if they ever stop holding: a gate whose pool never ran must not reach the ratchet.
    if (-not $Recompiled) { return (New-RatchetResult $null 'INVALID' 2 $null) }

    $deltas = @()
    foreach ($k in @('Logic', 'Integration', 'Sanity')) {
        if (-not $SuiteResults.Contains($k)) { continue }   # deferred in smoke tier
        $d = $SuiteResults[$k].r.passed - [int]$Baseline.suites.$k.passed
        if ($d -gt 0) { $deltas += "$k+$d" }
    }
    # Reaching here means every tier cleared and no suite reported a failure, so an
    # UNTRUSTED stamp is re-established rather than skipped: the counts about to be
    # written were just observed green, which is the only thing the stamp asserts.
    # Skipping instead deadlocks — this block is the sole writer of
    # updated_on_commit, so gating it on the stamp already being valid means no run
    # can ever repair one.
    # Polluted-tree guard: the ratchet writes whatever the shared tree measured, so a peer's
    # UNCOMMITTED test changes would be baked into a floor the committing session does not own.
    # The gate's own writes are excluded (baseline + durations manifest are this run's own).
    # Skipping leaves the floor where it is (safe — the green verdict stands); the next
    # clean-tree green run ratchets. The UNTRUSTED-stamp reestablish is equally gated — the
    # observed counts cannot be attributed on a polluted tree, and a clean-tree run repairs it.
    $ratchetWip = & $ReadTestWip
    if ($lowerings.Count -gt 0 -and (-not $ratchetWip.readable -or $ratchetWip.paths.Count -gt 0)) {
        $reason = if ($ratchetWip.readable) { 'uncommitted-test-changes' } else { 'unreadable-test-status' }
        $emits.Add("BASELINE action=skipped reason=$reason")
        $detail.Add('Deletion evidence no longer belongs to a clean test tree. The baseline was NOT written; commands/regression_gate.md (WARN row) applies.')
        return (New-RatchetResult "skipped:$reason" 'WARN' 3 $null)
    }
    $engineRaw = $BaselineRaw
    if ($EngineProfile -and $EngineProfile.Total -gt 0) {   # no ERROR line at all means no logs were read, not a clean engine
        try { $engineRaw = Set-EngineErrorsText -Raw $BaselineRaw -Profile $EngineProfile -Previous (Get-Prop $Baseline 'engine_errors' $null) }
        catch { $detail.Add("engine_errors baseline not updated: $($_.Exception.Message)") }
    }
    $engineChanged = ($engineRaw -ne $BaselineRaw)
    if ($NoBaselineUpdate) {
        $emits.Add('BASELINE action=skipped reason=flag')
        return (New-RatchetResult 'skipped:flag' $null $null $null)
    } elseif (-not $ratchetWip.readable) {
        $emits.Add('BASELINE action=skipped reason=unreadable-test-status')
        return (New-RatchetResult 'skipped:unreadable-test-status' $null $null $null)
    } elseif ($ratchetWip.paths.Count -gt 0) {
        $detail.Add("The tree carries uncommitted test changes ($($ratchetWip.paths.Count) file(s)) which may be a peer's — the baseline stays at its floor. The next clean-tree green run ratchets/re-establishes.")
        $emits.Add('BASELINE action=skipped reason=uncommitted-test-changes')
        return (New-RatchetResult 'skipped:uncommitted-test-changes' $null $null $null)
    } elseif ($deltas.Count -eq 0 -and $lowerings.Count -eq 0 -and -not $Reestablish -and -not $engineChanged) {
        $emits.Add('BASELINE action=unchanged')
        return (New-RatchetResult 'unchanged' $null $null $null)
    }
    # Targeted surgery, not a JSON round-trip: the tracked file carries
    # pre-existing mojibake in its description/notes strings, and
    # ConvertTo-Json would re-encode those into a spurious diff.
    $new  = $engineRaw
    # Full sha, never --short: the abbreviation length is not stable across the
    # repo's lifetime, and this value is compared against a commit id later.
    $head = (& $ReadGit @('rev-parse', 'HEAD')).Text
    $br   = (& $ReadGit @('branch', '--show-current')).Text
    foreach ($k in @('Logic', 'Integration', 'Sanity')) {
        $p = $SuiteResults[$k].r.passed
        $new = [regex]::Replace($new,
            "(?s)(`"$k`"\s*:\s*\{[^}]*?`"passed`"\s*:\s*)\d+",
            "`${1}$p")
    }
    $new = [regex]::Replace($new, '("updated_at"\s*:\s*")[^"]*"',        "`${1}$(Get-Date -AsUTC -Format 'yyyy-MM-ddTHH:mm:ssZ')`"")
    $new = [regex]::Replace($new, '("updated_on_commit"\s*:\s*")[^"]*"', "`${1}$head`"")
    $new = [regex]::Replace($new, '("updated_on_branch"\s*:\s*")[^"]*"', "`${1}$br`"")
    # Fail loud rather than write a file we can no longer parse.
    try { $null = $new | ConvertFrom-Json } catch {
        $emits.Add('BASELINE action=ABORTED reason=post-edit-json-invalid')
        $detail.Add("Refused to write Tests/regression_baseline.json — the edited text no longer parses as JSON. The gate result itself stands; update the baseline by hand. Error: $_")
        return (New-RatchetResult $null 'PASS' 0 $null)
    }
    $act = if ($lowerings.Count -gt 0) { 'lowered' } elseif ($Reestablish) { 're-established' } else { 'updated' }
    if ($engineChanged) { $deltas += 'engine_errors' }
    if ($lowerings.Count -gt 0) {
        foreach ($k in $lowerings.Keys) {
            $d = $lowerings[$k]
            $emits.Add("BASELINE action=lowered suite=$k drop=$($d.drop) deleted=$($d.removed) added=$($d.added)")
        }
    } else {
        $emits.Add("BASELINE action=$act $($deltas -join ' ') stamp=$($head.Substring(0,10))")
    }
    return (New-RatchetResult "$act $($deltas -join ' ')" $null $null $new)
}

# ---------------------------------------------------------------- baseline
if (-not (Test-Path $baselineP)) {
    Emit 'PREFLIGHT=BLOCKED reason=baseline-missing'
    Add-Detail "Tests/regression_baseline.json is absent. It should exist on any checked-out branch; do not synthesize one."
    Complete-Gate 'BLOCKED' 4
}
$baselineRaw = Get-Content -Path $baselineP -Raw
$baseline    = $baselineRaw | ConvertFrom-Json

# Baseline-trust check: the stamp must match the commit that last touched the
# file, or that commit's parent (the gate stamps HEAD at run time, and the file
# lands in the NEXT commit). Anything else means the counts were carried
# forward or hand-edited rather than produced by a green run at that state.
#
# Resolve every side to a FULL sha before comparing. %h abbreviates to whatever
# length is currently unambiguous and that length GROWS with the repo, so a
# stamp written at 8 chars stops string-matching the very same commit once git
# moves to 9 — a false UNTRUSTED that no amount of green runs can clear.
$stampTrust = 'OK'
$lastTouch  = (& git -C $repo log -1 --format=%H -- Tests/regression_baseline.json 2>$null)
$rawStamp   = "$($baseline.updated_on_commit)".Trim()
if ($lastTouch -and $rawStamp) {
    # Unresolvable stamp (rewritten history, hand-typed) stays raw and fails below.
    $stamp = (& git -C $repo rev-parse --verify --quiet "$rawStamp^{commit}" 2>$null)
    if (-not $stamp) { $stamp = $rawStamp }
    if ($stamp -ne $lastTouch) {
        $parent = (& git -C $repo rev-parse --verify --quiet "$lastTouch^" 2>$null)
        if ($stamp -ne $parent) {
            $stampTrust = 'UNTRUSTED'
            Add-Detail "Baseline stamp ($rawStamp) is neither the last commit that touched the file ($lastTouch) nor its parent ($parent). Counts may be stale and may be riding over pre-existing reds. Tier-2 is advisory this run; a fully green run re-establishes the stamp and the counts."
        }
    }
}

# ---------------------------------------------------------------- preflight
# Orphan scope only — no -OwnRootPid, because this gate has launched nothing
# yet. A peer session's live runner has a live parent, is therefore not an
# Orphan, and is spared rather than killed out from under it.
$map     = Get-ProcSnapshot
$orphans = @(Get-ReapableGodot -Checkout $repo -Map $map)
# `scope=orphans-only`, not `spared=N`: Get-ReapableGodot enumerates ORPHANS, so a live-owner
# process (a peer session's runner, a peer worktree's, the user's own) is never a candidate here and
# cannot be reported as spared. Claiming a spare count this site cannot compute would be the same
# false reassurance `orphans_killed=0` gave. Per-suite reaping — which DOES classify live owners —
# reports its own REAP line from run_test_suite.ps1.
foreach ($o in $orphans) {
    $opid = Get-ProcPid $o
    if ($opid -gt 0) { Stop-ProcessTree -ProcessId $opid }
}
Emit "REAP site=preflight killed=$($orphans.Count) scope=orphans-only"
foreach ($o in $orphans) {
    $opid = Get-ProcPid $o
    if ($opid -gt 0) { Emit ("  kill  {0} {1} orphan" -f $opid, ($o.Name -replace '\.exe$', '')) }
}

# A peer on THIS checkout is not handled here: the entry wait (Enter-GateHeld) already took the checkout lock, so a peer
# gate, a suite wrapper or a foreign test runner on this checkout is a holder it waited out. Sparing a peer's runner in
# the orphan reap above is still right: it has a live parent.
#
# Cross-checkout gate preflight: REPORT only.
#
# A peer gate in a DIFFERENT worktree shares exactly one resource with us — the
# machine's runtime slots (RuntimeSlots.ps1), and only for runtime suites. Everything
# else is per-checkout: its own .godot/mono/temp/bin/Debug build output, its own
# checkout lock, its own salted GdUnit4 pipe. Waiting on that record would serialize
# preflight, guards, build, DOCS and every Logic suite — all fully parallel work — to
# protect a contention that already has a correct, finer-grained mechanism: runtime
# suites wait for a slot, and a genuine starvation degrades to the LOCKED tier and ends BUSY.
$machineGates = @(Get-LivePeerActivity -OwnRoots @($PID) -ActivityDir $activityDir | Where-Object {
    (Get-Prop $_ 'kind' '') -eq 'gate' -and (Get-Prop $_ 'checkout' '') -ne $repo
})
if ($machineGates.Count -gt 0) {
    # Emitted, not silent: runtime suites may still wait for a slot, and an operator
    # reading a slow run needs the cross-checkout gate named rather than inferred.
    $slotCount = (Get-RuntimeSlotCount -Repo $repo).Count
    Emit "PEERS site=preflight crossCheckoutGates=$($machineGates.Count) action=proceed runtimeSlots=$slotCount  (shares only the runtime slots; runtime suites may wait)"
    Add-Detail "A gate is live in another checkout ($($machineGates.Count) record(s)). This run proceeds: the two share only the runtime slots (runtimeSlots=$slotCount), so guards, build and Logic suites are parallel-safe. Runtime suites may wait for a slot, and a wait that expires surfaces as ``STATUS=LOCKED`` → the LOCKED tier → BUSY."
}

# Engine-version preflight: csproj SDK vs the engine .runsettings launches. The probe itself
# lives in Get-EngineProbe (defined above, near the utils) because REUSE also calls it.
# .runsettings is gitignored, so a fresh worktree has none: the loader's setup_runsettings is its one generator.
$rsStatus = Initialize-Runsettings -Repo $repo
if ($rsStatus -eq 'generated') { Emit 'RUNSETTINGS=generated from=.runsettings.template' }
elseif ($rsStatus) { Emit "RUNSETTINGS=$rsStatus" }
$probe = Get-EngineProbe
$sdk = $probe.sdk; $engine = $probe.engine; $godotBin = $probe.godotBin
if (-not $sdk -or -not $engine) {
    Emit "ENGINE=INCONCLUSIVE sdk='$sdk' engine='$engine' bin='$godotBin'"
    Add-Detail "Engine preflight inconclusive. An unresolved GODOT_BIN or missing binary means the suites cannot run correctly either — this is actionable, not ignorable. Fix the LOCAL side (.runsettings is gitignored and per-checkout); never edit the tracked csproj to match a local engine."
    Complete-Gate 'BLOCKED' 4
}
if (-not $probe.ok) {
    Emit "ENGINE=MISMATCH sdk=$sdk engine=$engine"
    Add-Detail "csproj Godot.NET.Sdk/$sdk vs engine $engine at $godotBin. STOP — a version disagreement surfaces as mass Integration failures scattered across unrelated domains, indistinguishable from a real regression. Point GODOT_BIN at an engine matching csproj, or install it. Bump csproj ONLY when deliberately upgrading (and bump session_context_loader.py GODOT_VERSION with it). NOTE: a mismatched engine regenerates the csproj SDK line to match itself on boot/import — if csproj is dirty and you didn't edit it, that is this drift, not a real edit."
    Complete-Gate 'BLOCKED' 4
}
Emit "ENGINE=OK ver=$sdk"
if (Test-InteractiveSessionLocked) {
    Emit "SESSION=LOCKED"
    Add-Detail "The console session is locked (LogonUI.exe is running). Advisory only: a windowed engine runs much slower on a locked desktop, and only the windowed Render unit is windowed; every other unit runs headless."
}

# ---------------------------------------------------------------- static guards
Enter-Stage 'guards'
$guardRun = Invoke-StaticGuards -Repo $repo -Hooks $hooks -Py $py -FullGate
foreach ($line in $guardRun.Details) { Add-Detail $line }
Emit "GUARDS $($guardRun.Results -join ' ')"
if ($guardRun.Unavailable) { Complete-Gate 'INVALID' 2 }
if ($guardRun.Blocked.Count -gt 0) {
    Add-Detail "Each guard prints its own remediation above. Treat a guard red exactly like a build failure — these catch green-build/runtime-throw shapes (null-stripped value Exports, stripped script bindings, missing [Tool], un-gated suites) that no test can catch."
    Complete-Gate 'BLOCKED' 4
}

# ---------------------------------------------------------------- build
# Warnings stay IN $buildOut (no -consoleLoggerParameters:ErrorsOnly) so the DOCS check below can
# read them. Costs nothing visible: $buildOut is a captured variable, printed only on build failure.
Enter-Stage 'build'
Assert-NoEditor -Phase 'build'
# Computed at run start, before the build — this is the tree the verdict is readable against.
$script:RunTree = Get-TreeDigest -Repo $repo
Emit ("TREE head={0} digest={1}" -f (Format-Short $script:RunTree.head), (Format-Short $script:RunTree.digest))
$buildOut  = & dotnet build $repo 2>&1
$buildCode = $LASTEXITCODE
if ($buildCode -ne 0) {
    Emit "BUILD=FAIL exit=$buildCode"
    Add-Detail "## Build failure`n`n``````"
    Add-Detail (($buildOut | Out-String).TrimEnd())
    Add-Detail '``````'
    Complete-Gate 'BLOCKED' 4
}
Emit 'BUILD=OK'
if ($script:HeldLease) {
    Set-CheckoutStamp -Repo $repo -Name built
    Emit 'HELD stamp=built'
}

# ---------------------------------------------------------------- doc comments (DOCS)
# XML-doc defects ship in a green build: the compiler reports them, ErrorsOnly used to discard the
# message. Measured 2026-08-12 before this check existed: 173 defects across 116 files, including 56
# [ExportGroup]-orphaned summaries — each one an Inspector tooltip the author wrote and the designer
# never saw. Codes match {{PROJECT_NAME}}.csproj's own stated worklist. Scope is whatever this build
# compiled, which is the newly-changed code a commit-time gate should police; sweep the whole tree
# on demand with .claude/scripts/doc_warning_check.sh. Doctrine: rules/csharp_patterns.md.
Enter-Stage 'docs'
$docCodes = 'CS1587|CS1574|CS1734|CS1570|CS1572|CS1711|CS0419'
$docHits = @(($buildOut | Out-String) -split "`r?`n" |
    Select-String -Pattern "\((\d+),(\d+)\): warning ($docCodes)" |
    ForEach-Object { ($_.Line -replace '^\s*\d+>', '' -replace '\s*\[[^\]]*\]\s*$', '').Trim() } |
    Where-Object { $_ -notmatch 'examples_dd3d|debug_draw_3d' } |
    Sort-Object -Unique)

if ($docHits.Count -gt 0) {
    Emit "DOCS=FAIL n=$($docHits.Count)"
    Add-Detail "## Doc-comment defects`n"
    Add-Detail 'A `///` that names code which does not resolve, or sits where the compiler drops it.'
    Add-Detail 'CS1587 on an `[Export]` = a silently-missing Godot Inspector tooltip.'
    Add-Detail "`n``````"
    Add-Detail (($docHits | Select-Object -First 40) -join "`n")
    Add-Detail '``````'
    Add-Detail 'Rule: `.claude/rules/csharp_patterns.md` §Core Conventions. Full-tree sweep: `.claude/scripts/doc_warning_check.sh`.'
    Complete-Gate 'BLOCKED' 4
}
Emit 'DOCS=OK'

$commentRoute = Get-CommentOnlyRoute -Repo $repo -Tree $script:RunTree -LedgerDir $ledgerDir
Exit-IfStaticRoute -Route $commentRoute

# ------------------------------------------- 4b. [Tool] cascade import gate
# Runs before the suites so none of them loads resources from a stale import cache (a submodule move or new
# script classes since the last import). The import process exits before Sanity starts.
# Catches what the static gate (1c) cannot: Node cascades, escape-hatch inline
# placements ([Export] Resource?), and Jmodot-side gaps.
if ($true) {
    Enter-Stage 'import'
    Assert-TreeStable -Phase 'import-gate'
    Assert-NoEditor -Phase 'import-gate'
    # Orphan scope: no suite has started, so anything of OURS is gone, and anything
    # still alive on this checkout with a live parent belongs to a peer session.
    foreach ($o in @(Get-ReapableGodot -Checkout $repo -Map (Get-ProcSnapshot))) {
        $opid = Get-ProcPid $o
        if ($opid -gt 0) { Stop-ProcessTree -ProcessId $opid }
    }
    $importLog = Join-Path $repo 'logs\tool_import_gate.log'
    New-Item -ItemType Directory -Force -Path (Split-Path $importLog) | Out-Null
    # $godotBin was resolved and existence-checked during engine preflight; an
    # empty path here would yield a vacuous PASS, so preflight already blocked.
    Set-AgentEngineUserData -Repo $repo
    & $godotBin --headless --import --path $repo *> $importLog
    $importCode = $LASTEXITCODE
    if ($importCode -ne 0) {
        Emit "IMPORT_GATE=FAIL exit=$importCode"
        Add-Detail "## Import failure`n`nThe headless ``--import`` exited $importCode. Full log: $importLog"
        Complete-Gate 'BLOCKED' 4
    }
    $cast = @(Select-String -Path $importLog -Pattern 'InvalidCastException|Unable to cast object of type' -ErrorAction SilentlyContinue)
    if ($cast.Count -gt 0) {
        Emit 'IMPORT_GATE=FAIL'
        Add-Detail "## [Tool] cascade import gate — FAIL`n"
        Add-Detail 'A non-`[Tool]` class sits under a `[Tool]` parent''s typed `[Export]` in a real .tres/.tscn — a cascade gap that currently throws. Add `[Tool]` to the offending target type and its concrete subclasses. Offending lines:'
        Add-Detail '```'
        $cast | Select-Object -First 10 | ForEach-Object { Add-Detail $_.Line.Trim() }
        Add-Detail '```'
        Add-Detail "Full log: $importLog"
        Complete-Gate 'FAIL' 1
    }
    Emit 'IMPORT_GATE=PASS'
}

# ---------------------------------------------------------------- suites
# One run dir for the whole gate: every suite child and the batcher write their TRX and Godot log under it.
# The gate owns it, so it runs retention (newest 2 gate dirs kept; a live owner's dir never deleted).
$runsParent = Join-Path $repo 'TestResults\runs'
$script:RunDir = New-RunDir -RunsRoot $runsParent -RunId "gate-$runId"
Remove-OldRunDirs -RunsRoot $runsParent
Emit "TRX_DIR=$script:RunDir"

# fqn -> first message line, from `FAILED_MSG=<fqn> :: <message>` lines (-Text) or the pool's `<fqn> :: <message>`
# entries (-Entries).
function Get-FailedMessages {
    param([string] $Text = '', [string[]] $Entries = @())
    $m = @{}
    foreach ($x in [regex]::Matches($Text, '(?m)^FAILED_MSG=(.+?) :: (.*?)\r?$')) { $m[$x.Groups[1].Value.Trim()] = $x.Groups[2].Value.Trim() }
    foreach ($e in $Entries) { if ($e -match '^(.+?) :: (.*)$') { $m[$Matches[1].Trim()] = $Matches[2].Trim() } }
    $m
}

# A pool result (RunPool.ps1) in the shape the tiers and the adjudication read. passed/failed are -1 when the wrapper
# printed no counts line, which tiers as UNPARSED; raw is the child's wrapper.out, for the reaper detail.
function ConvertTo-SuiteResult {
    param($P)
    $raw = if ($P.outPath -and (Test-Path -LiteralPath $P.outPath)) { [string](Get-Content -LiteralPath $P.outPath -Raw) } else { '' }
    [ordered]@{
        label = $P.label; raw = $raw; exit = $P.exit; status = $P.status; elapsed = $P.elapsedSec; outPath = $P.outPath
        passed = $(if ($P.counted) { [int] $P.passed } else { -1 }); failed = $(if ($P.counted) { [int] $P.failed } else { -1 })
        silentSkip = ($P.status -eq 'SILENT_SKIP'); failedTests = @($P.failedTests)
        failedMessages = (Get-FailedMessages -Entries @($P.failedMessages))
    }
}

# The wrapper's REAP lines: any that touched something go to stdout, all of them to the detail.
function Write-ReaperDetail {
    param($R)
    foreach ($m in [regex]::Matches([string] $R.raw, '(?m)^REAP site=(\S+) killed=(\d+) spared=(\d+)\r?$')) {
        if ([int] $m.Groups[2].Value -eq 0 -and [int] $m.Groups[3].Value -eq 0) { continue }
        Emit $m.Value.TrimEnd()
    }
    Add-Detail "## $($R.label) — reaper`n`n``````"
    Add-Detail ((([string] $R.raw) -split "`r?`n" | Where-Object { $_ -match '^(REAP |  kill |  spare )' }) -join "`n")
    Add-Detail '``````'
}

# Logic runs as partitions in the pool: each group of the project's `logic_groups` (scripts/gate_domain_map.json) is a set
# of Tests.Logic.<folder> namespaces (folder = namespace), sized by test count so the units are near equal; the last
# unit, Logic_rest, is the complement (every Tests.Logic test no group names), so a new folder or a root-level test class
# is always run. A group keeps only the folders that exist; none left means one unit, `Logic`. No `logic_groups` key
# also means one unit. The gate sums the units: a unit that ran no tests is a silent skip, and the sum is held to the
# baseline, so a test no unit ran cannot pass.
function Get-LogicGroups {
    param([string] $Repo)
    $mapPath = Join-Path $Repo '.claude\scripts\gate_domain_map.json'
    if (-not (Test-Path -LiteralPath $mapPath)) { return @() }
    $map = Get-Content -LiteralPath $mapPath -Raw | ConvertFrom-Json
    if (-not $map.PSObject.Properties['logic_groups']) { return @() }
    @($map.logic_groups | ForEach-Object { , @($_) })
}
function Get-LogicUnits {
    param([string] $Repo, [string] $RenderExcl, [int] $TimeoutMs, [string] $Suffix = '')
    $kept = @(foreach ($g in (Get-LogicGroups -Repo $Repo)) {
        $dirs = @($g | Where-Object { Test-Path -LiteralPath (Join-Path $Repo "Tests\Logic\$_") -PathType Container })
        if ($dirs.Count -gt 0) { ,$dirs }
    })
    $mk = { param($label, $filter) @{ label = "$label$Suffix"; filter = $filter; timeoutMs = $TimeoutMs; expectSec = $TimeoutMs / 1000; windowed = $false } }
    if ($kept.Count -eq 0) { return @(& $mk 'Logic' "FullyQualifiedName~Tests.Logic$RenderExcl") }
    $units = @(); $i = 0
    foreach ($g in $kept) {
        $i++
        $units += & $mk "Logic_$i" ('(' + (($g | ForEach-Object { "FullyQualifiedName~Tests.Logic.$_." }) -join '|') + ')' + $RenderExcl)
    }
    $excl = ($kept | ForEach-Object { $_ } | ForEach-Object { "&FullyQualifiedName!~Tests.Logic.$_." }) -join ''
    $units += & $mk 'Logic_rest' "FullyQualifiedName~Tests.Logic$excl$RenderExcl"
    $units
}

# One Logic result from its units' results. Any unit that ran no tests, or hit the silent-skip signature, makes the
# whole silent-skip; a unit the wrapper did not count makes the sum unknown (-1, UNPARSED).
function Merge-LogicResults {
    param([object[]] $Results)
    if ($Results.Count -eq 1) { return $Results[0] }
    $uncounted = @($Results | Where-Object { $_.passed -lt 0 })
    $empty = @($Results | Where-Object { $_.passed -ge 0 -and ($_.passed + $_.failed) -eq 0 })
    $skip = ($Results | Where-Object { $_.silentSkip }) -or $empty.Count -gt 0
    $worst = @($Results | Where-Object { $_.silentSkip -or $_.status -in @('LOCK_TIMEOUT', 'LOCKED') -or $_.status -in $script:IncompleteStatuses -or $_.status -notin @('GREEN', 'DONE') })
    $status = if ($skip) { 'SILENT_SKIP' } elseif ($worst.Count -gt 0) { [string] $worst[0].status } else { 'GREEN' }
    $show = if ($worst.Count -gt 0) { $worst[0] } else { $Results[0] }
    [ordered]@{
        label = 'Logic'; raw = (($Results | ForEach-Object { "## $($_.label)`n$($_.raw)" }) -join "`n"); exit = (($Results | ForEach-Object { [int] $_.exit }) | Measure-Object -Maximum).Maximum
        status = $status; elapsed = (($Results | ForEach-Object { [double] $_.elapsed }) | Measure-Object -Maximum).Maximum; outPath = $show.outPath
        passed = $(if ($uncounted.Count -gt 0) { -1 } else { [int] (($Results | ForEach-Object { $_.passed }) | Measure-Object -Sum).Sum })
        failed = $(if ($uncounted.Count -eq $Results.Count) { -1 } else { [int] (($Results | Where-Object { $_.failed -ge 0 } | ForEach-Object { $_.failed }) | Measure-Object -Sum).Sum })
        silentSkip = [bool] $skip
        failedTests = @($Results | ForEach-Object { $_.failedTests }); failedMessages = @($Results | ForEach-Object { $_.failedMessages })
    }
}

function Test-SuiteTiers {
    # $R is an OrderedDictionary from ConvertTo-SuiteResult or a Hashtable from the Integration verdict; leave it
    # untyped so neither is coerced.
    param($R, [string] $Label)
    $base     = [int]$baseline.suites.$Label.passed
    $sentinel = [int]$baseline.silent_skip_sentinels."${Label}_min"
    $warnAt   = [math]::Floor($base * [double]$baseline.drift_thresholds.warn_ratio)
    $hardAt   = [math]::Floor($base * [double]$baseline.drift_thresholds.hard_fail_ratio)
    # Parsed failures remain red even when the executor also reports a count shortfall.
    if ($R.passed -ge 0 -and $R.failed -gt 0) { return @{ tier = 'FAILING'; note = "failed=$($R.failed) — genuine test failure, not a count-drift signal" } }
    if ($R.silentSkip)            { return @{ tier = 'INVALID'; note = "silent-skip signature with no parsed failures" } }
    if ($R.status -in @('LOCK_TIMEOUT', 'LOCKED')) { return @{ tier = 'LOCKED'; note = "lock-wait window expired — a live holder owns this checkout's lock, the machine's local-work lanes or every runtime slot (the wrapper's STATUS=LOCK_TIMEOUT line names which)" } }
    if ($R.status -in $script:IncompleteStatuses) { return @{ tier = 'INCOMPLETE'; note = "status=$($R.status): the child returned no readable result (its output: $($R.outPath)) — NOT a regression signal" } }
    if ($R.passed -lt 0)          { return @{ tier = 'UNPARSED'; note = "no 'Failed: N, Passed: M' line in wrapper output — do NOT treat as green" } }
    if ($R.passed -lt $sentinel)  { return @{ tier = 'INVALID'; note = "passed=$($R.passed) below architectural floor $sentinel — GodotRuntimeExecutor likely failed" } }
    if ($R.passed -lt $hardAt)    { return @{ tier = 'HARDFAIL'; note = "passed=$($R.passed) vs baseline $base ($([math]::Round(100*$R.passed/$base))%) — major drop" } }
    if ($R.passed -lt $warnAt)    { return @{ tier = 'WARN';     note = "passed=$($R.passed) vs baseline $base ($([math]::Round(100*$R.passed/$base))%) — moderate drop, needs user acknowledgement" } }
    if ($R.passed -lt $base)      { return @{ tier = 'PARTIAL';  note = "passed=$($R.passed) between sentinel and baseline $base — partial-but-clean flaky-executor shape" } }
    @{ tier = 'PASS'; note = '' }
}


$suiteResults = [ordered]@{}

# LOCKED conversion — the deterministic machine-busy verdict, keyed on the runner's own STATUS
# line and never on the advisory registry. A live holder — another session's gate, a raw suite
# run, or an unannounced consumer — owns every runtime slot. Nothing failed; the
# counts prove nothing. The gate ends BUSY (exit 7) at once, naming the live slot holders: the children already waited
# out their own lock window, and a second wait here would add a retry loop. The caller re-invokes with -RetryOnly.
# Called before the pool (a LOCKED Sanity: the pool would only re-wait the same slots) or from
# adjudication (a LOCKED Logic or Integration unit).
function Complete-LockedGate {
    $lockedSuite = $suiteResults.Keys | Where-Object { $suiteResults[$_].t.tier -eq 'LOCKED' } | Select-Object -First 1
    if ($lockedSuite -and $suiteResults[$lockedSuite].t.note) {
        Add-Detail "## $lockedSuite — LOCKED`n`n$($suiteResults[$lockedSuite].t.note)"
    }
    # What each starved child reported, in the job log: its wrapper's lock family is the one fact that names the layer
    # it waited on, and the pool's results are the only place the operator otherwise never sees it.
    $lockedChildren = @(Get-LockedChildren)
    foreach ($x in $lockedChildren) {
        Emit ("LOCKED label={0} lock={1} dur={2}s wait={3}s" -f $x.label, $(if ($x.lock) { $x.lock } else { 'unknown' }),
            $x.elapsedSec, [math]::Round([double] $x.lockWaitMs / 1000.0, 0))
    }
    Add-Detail "## Machine-busy — test lock held`n`nAt least one suite reported LOCK_TIMEOUT/LOCKED: its lock-wait window expired while a live holder owned this checkout's lock, the machine's local-work lanes or every runtime slot (the wrapper's STATUS=LOCK_TIMEOUT line names which). Not a regression. The gate ends BUSY and names the live holders of the lock it waited on; re-invoke with -RetryOnly once they end."
    $families = @(Get-LockedFamilies -Results $lockedChildren)
    $slots = @(Get-SlotHolders -Checkout $repo -Families $families)
    Complete-Busy -Site 'locked' -Holders $slots -Lock ($families -join ',') -Next (Get-SlotNext $slots)
}

# R1: a held child the wrapper refused (HELD_REFUSED) or whose recompile opt-out was ignored
# (SKIP_RECOMPILE_IGNORED) is a harness fault: INCOMPLETE naming each child's wrapper.out, never a
# regression and never BUSY. No child reports EDITOR_OPEN: every one runs -IgnoreEditor, and the pool's -OnPoll owns
# the mid-run editor check.
function Assert-UnitsAdmitted {
    param([object[]] $Results)
    $faults = @($Results | Where-Object { $_.status -in 'HELD_REFUSED', 'SKIP_RECOMPILE_IGNORED' })
    if ($faults.Count -gt 0) {
        Add-Detail "## Harness fault — a held child did not run as admitted`n"
        foreach ($f in $faults) {
            Emit "UNIT label=$($f.label) status=$($f.status) out=$($f.outPath)"
            Add-Detail "- ``$($f.label)``: status=$($f.status); wrapper output ``$($f.outPath)``"
        }
        Add-Detail "`nHELD_REFUSED: the wrapper refused a held child; its STATUS line names every unmet rule. SKIP_RECOMPILE_IGNORED: the consumed gdUnit4.api ignored GDUNIT4_SKIP_RECOMPILE, which brings back the concurrent editor-pass race. Both are harness faults, not regressions: fix the cause, then re-run."
        Complete-Gate 'INCOMPLETE' 6
    }
}

# Runs units as this gate's held children in one pool under its run dir; results land in $script:PoolResults. The gate
# first returns its own local-work lane (RuntimeSlots.ps1 Exit-HeldCheckoutLane): each child takes its own. The
# pool's -OnPoll is the mid-run editor check (every 5 s): a hit ends the pool, which kills every child, before the gate
# hands off. Afterwards the run dir is reaped of any orphaned Godot and every child's admission is checked.
$script:PoolResults = @()
# Every LOCKED child of every pool this run: each carries its wrapper's `lock=` family, which the BUSY verdict names.
$script:LockedChildren = [System.Collections.Generic.List[object]]::new()
# The lock wait each held child spends before LOCK_TIMEOUT: 300 s. A starved wave costs the window, and a BUSY verdict
# re-derives the missing units from prior greens, so a wait past this buys one retry nothing (gate-speed plan §8 A1).
$script:GateChildLockWaitMs = 300000
$script:EditorPollSw = [System.Diagnostics.Stopwatch]::StartNew()
function Invoke-GatePool {
    param([object[]] $Units, [string] $Phase, [switch] $RecompilePass)
    Exit-HeldCheckoutLane -Lease $script:HeldLease
    $gpRunDir = $script:RunDir
    $gpRecompile = [bool] $RecompilePass
    $w = Get-RunPoolWidth
    $width = [math]::Min([math]::Max(1, $w.Count), $Units.Count)
    Emit "POOL phase=$Phase units=$($Units.Count) width=$width slots=$($w.Count) source=$($w.Source)$(if ($gpRecompile) { ' recompilePass=1' })"
    $results = @()
    try {
        $results = Invoke-RunPool -Units $Units -ResultsRoot $gpRunDir -LockWaitMs $script:GateChildLockWaitMs `
            -Launch { param($u) Start-SuiteChild -Unit $u -ResultsRoot $gpRunDir -Held -RecompilePass:$gpRecompile } `
            -OnPoll {
                if ($script:EditorPollSw.ElapsedMilliseconds -lt 5000) { return }
                $script:EditorPollSw.Restart()
                if (Test-EditorAppeared) { throw 'GATE_EDITOR_APPEARED' }
            }
    } catch {
        if ($_.Exception.Message -ne 'GATE_EDITOR_APPEARED') { throw }
        Invoke-RunDirReap -Site "pool:$Phase"
        Complete-EditorAppeared -Phase "pool:$Phase"
    }
    Invoke-RunDirReap -Site "pool:$Phase"
    $script:PoolResults = @($results)
    foreach ($x in @($results | Where-Object { $_.status -eq 'LOCKED' })) { $script:LockedChildren.Add($x) }
    Assert-UnitsAdmitted -Results $script:PoolResults
}

# The recompile pass completed when Sanity reached test execution. Its reds do not matter here.
function Test-RecompileEvidence {
    param($R)
    (-not $R.silentSkip) -and (($R.passed + $R.failed) -gt 0)
}
$script:Recompiled = $false
function Set-GateRecompiled {
    if ($script:Recompiled) { return }
    Set-CheckoutStamp -Repo $repo -Name recompiled
    $script:Recompiled = $true
    Emit 'HELD stamp=recompiled'
}

# Basis: the gate's declared per-unit cap on an idle machine (X5 N10). Not derived from recorded durations;
# a run that stops writing progress ends at the stall bound before this cap matters.
$suiteTimeoutMs = 480000

# --- Sanity: the one held child admitted before `recompiled` (-RecompilePass). It runs GdUnit4's single editor pass,
# and it is a 20 s smoke.
Enter-Stage 'sanity'
Assert-NoEditor -Phase 'suite:Sanity'
$t0 = Get-Date
$peers0 = @(Get-SuitePeers)
$renderClasses = @(Get-RendererTaggedClasses -Repo $repo)
if ($renderClasses.Count -gt 0) { Emit "RENDER classes=$($renderClasses.Count) unit=Render (windowed; excluded from every headless unit)" }
$renderExcl = Format-RenderExclusions -Classes $renderClasses
$sanityUnit = @{ label = 'Sanity'; filter = "FullyQualifiedName~Tests.Sanity$renderExcl"; timeoutMs = $suiteTimeoutMs; expectSec = 0; windowed = $false }
Invoke-GatePool -Units @($sanityUnit) -Phase 'sanity' -RecompilePass
$r = ConvertTo-SuiteResult $script:PoolResults[0]
$t = Test-SuiteTiers -R $r -Label 'Sanity'
# Partial-but-clean: re-run that one suite ONCE before evaluating.
if ($t.tier -in @('PARTIAL', 'INVALID') -and $r.status -ne 'HANG') {
    if (Test-RecompileEvidence $r) { Set-GateRecompiled }
    Emit "SUITE Sanity rerun=1 reason=$($t.tier)"
    $t0 = Get-Date
    $peers0 = @(Get-SuitePeers)
    Invoke-GatePool -Units @(@{ label = 'Sanity_retry'; filter = $sanityUnit.filter; timeoutMs = $suiteTimeoutMs; expectSec = 0; windowed = $false }) `
        -Phase 'sanity-retry' -RecompilePass:(-not $script:Recompiled)
    $r = ConvertTo-SuiteResult $script:PoolResults[0]
    $t = Test-SuiteTiers -R $r -Label 'Sanity'
}
Assert-NotContention -R $r -StartedAt $t0 -Label 'Sanity' -PeersAtStart $peers0
$suiteResults['Sanity'] = @{ r = $r; t = $t }
Write-ReaperDetail $r
Emit ("SUITE Sanity passed={0} failed={1} tier={2} delta={3:+#;-#;+0} status={4} dur={5}s" -f `
      $r.passed, $r.failed, $t.tier, ($r.passed - [int]$baseline.suites.Sanity.passed), $r.status, $r.elapsed)
if (Test-RecompileEvidence $r) { Set-GateRecompiled }
Assert-TreeStable -Phase 'suite:Sanity'
if ($t.tier -eq 'LOCKED') {
    Emit 'SUITE Logic skipped=1 reason=sanity-locked'
    Emit 'SUITE Integration skipped=1 reason=sanity-locked'
    Complete-LockedGate
}
# A red Sanity predicts the pool's result (it is the smoke over the same build and import), so the pool is skipped.
$sanityRed = $t.tier -in @('FAILING', 'HARDFAIL')
if ($sanityRed) {
    Emit 'SUITE Logic skipped=1 reason=sanity-red'
    Emit 'SUITE Integration skipped=1 reason=sanity-red'
}
if (-not $script:Recompiled -and -not $sanityRed) {
    Emit 'SUITE Logic skipped=1 reason=no-recompile-evidence'
    Emit 'SUITE Integration skipped=1 reason=no-recompile-evidence'
    Add-Detail "## Recompile pass — no execution evidence`n`nSanity is the one held child that runs GdUnit4's editor (recompile) pass. The gate stamps the checkout recompiled only when Sanity reached test execution (passed + failed > 0, no silent-skip signature), and it did not (status=$($r.status) passed=$($r.passed) failed=$($r.failed)). Logic and Integration were not started: their held children skip the recompile, so they would have run against a project nobody recompiled."
}

# --- Logic and the Integration units: one held pool, longest first. Retries (Logic once on PARTIAL/INVALID; Integration's
# HANG and SILENT_SKIP units) run in a second held pool; RED never retries. Every unit is submitted at the start, so no
# wall-clock budget applies: each is bounded by the wrapper's -TimeoutMs and the pool's backstop.
$intTxt = ''
$intCode = 0
# Defaults: a skipped pool never assigns them, and the ratchet's call site reads $intComplete on every path that
# reaches adjudication.
$intPassed = -1; $intFailed = -1; $intComplete = 'UNKNOWN'; $intStatus = 'UNKNOWN'
Enter-Stage 'pool'
if ($script:Recompiled -and -not $sanityRed) {
    $intStatePath = Join-Path $logDir 'integration_batches.json'
    $manifestPath = Join-Path $repo 'Tests\integration_batch_durations.json'
    $intTargetSec = 60
    $intMaxTimeoutMs = 300000
    $allUnitSegs = @(Get-IntegrationSegments -Repo $repo)
    $man = Read-BatchManifest -Path $manifestPath
    $quarantine = Get-AdaptationValue -Repo $repo -Key 'test_quarantine_filter' -Default ''
    if ($quarantine) { Emit "QUARANTINE filter=$quarantine" }
    $intSubUnits = Get-IntegrationSubUnits -Repo $repo -Segments $allUnitSegs -Manifest $man -MaxBatchTests 380
    $plan = New-IntegrationPlan -Segments $allUnitSegs -Manifest $man -TargetBatchSec $intTargetSec -MaxBatchTests 380 -Quarantine $quarantine -SubUnits $intSubUnits -RenderClasses $renderClasses
    if ($RetryOnly) { foreach ($line in @(Restore-PriorGreens -Plan $plan -StatePath $intStatePath -TreeDigest $script:RunTree.digest -GateIdentity $script:GateIdentity)) { Emit $line } }
    # Logic has no measured duration home; its cap orders its units first.
    $logicUnits = @(Get-LogicUnits -Repo $repo -RenderExcl $renderExcl -TimeoutMs $suiteTimeoutMs)
    Emit "LOGIC units=$($logicUnits.Count) labels=$((@($logicUnits | ForEach-Object { $_.label })) -join ',')"
    $poolT0 = Get-Date
    $poolPeers0 = @(Get-SuitePeers)
    $intSw = [System.Diagnostics.Stopwatch]::StartNew()
    Invoke-GatePool -Units (@($logicUnits) + @(Get-IntegrationUnits -Plan $plan -CostCeilingMs $intMaxTimeoutMs -BatchWall $man.batchWall)) -Phase 'main'
    $first = @($script:PoolResults)
    Assert-TreeStable -Phase 'pool:main'
    $intFinal = @{}
    foreach ($x in @($first | Where-Object { $_.label -notlike 'Logic*' })) { $intFinal[$x.label] = $x }
    Update-IntegrationPlan -Plan $plan -Results @($intFinal.Values)
    Save-BatchState -StatePath $intStatePath -Plan $plan -TargetBatchSec $intTargetSec -TreeDigest $script:RunTree.digest -RunId $runId -GateIdentity $script:GateIdentity
    $r = Merge-LogicResults @(@($first | Where-Object { $_.label -like 'Logic*' }) | ForEach-Object { ConvertTo-SuiteResult $_ })
    $t = Test-SuiteTiers -R $r -Label 'Logic'

    $retryUnits = @(Select-RetryUnits -Plan $plan -CostCeilingMs $intMaxTimeoutMs -BatchWall $man.batchWall)
    foreach ($u in $retryUnits) { Emit "RETRY label=$($u.of) prior=$(@($plan | Where-Object { $_.label -eq $u.of })[0].status)" }
    Emit (Format-RetryNoTrxLine -Plan $plan)
    $logicRetry = ($t.tier -in @('PARTIAL', 'INVALID') -and $r.status -ne 'HANG')
    if ($logicRetry) {
        Emit "SUITE Logic rerun=1 reason=$($t.tier)"
        $retryUnits = @(Get-LogicUnits -Repo $repo -RenderExcl $renderExcl -TimeoutMs $suiteTimeoutMs -Suffix '_retry') + $retryUnits
    }
    if ($retryUnits.Count -gt 0) {
        Invoke-GatePool -Units $retryUnits -Phase 'retry'
        $again = @($script:PoolResults)
        Assert-TreeStable -Phase 'pool:retry'
        if ($logicRetry) {
            $r = Merge-LogicResults @(@($again | Where-Object { $_.label -like 'Logic*_retry' }) | ForEach-Object { ConvertTo-SuiteResult $_ })
            $t = Test-SuiteTiers -R $r -Label 'Logic'
        }
        foreach ($x in @($again | Where-Object { $_.label -notlike 'Logic*_retry' })) { $intFinal[($x.label -replace '_retry$', '')] = $x }
        Update-IntegrationPlan -Plan $plan -Results @($again | Where-Object { $_.label -notlike 'Logic*_retry' })
        Save-BatchState -StatePath $intStatePath -Plan $plan -TargetBatchSec $intTargetSec -TreeDigest $script:RunTree.digest -RunId $runId -GateIdentity $script:GateIdentity
        $first += $again
    }
    Assert-NotContention -R $r -StartedAt $poolT0 -Label 'Logic' -PeersAtStart $poolPeers0
    $suiteResults['Logic'] = @{ r = $r; t = $t }
    Write-ReaperDetail $r
    Emit ("SUITE Logic passed={0} failed={1} tier={2} delta={3:+#;-#;+0} status={4} dur={5}s" -f `
          $r.passed, $r.failed, $t.tier, ($r.passed - [int]$baseline.suites.Logic.passed), $r.status, $r.elapsed)

    # --- Integration: state, counters, diagnosis and the verdict lines come from IntegrationBatches.ps1, in the
    # batcher's stdout format, so the tiering below reads them unchanged.
    $intLockMs = [int64](@($first | Where-Object { $_.label -notlike 'Logic*' } | ForEach-Object { [int64] $_.lockWaitMs }) | Measure-Object -Sum).Sum
    $counters = Get-UpdatedCounters -Plan $plan -Counters $man.counters
    $diag = @(Get-BatchDiagnosisLines -Plan $plan -Counters $counters -Manifest $man)
    $bl = Read-IntegrationBaseline -Path $baselineP
    $verdict = Get-IntegrationVerdict -Plan $plan -Baseline $bl.baseline -Sentinel $bl.sentinel -ElapsedSec $intSw.Elapsed.TotalSeconds `
        -LockWaitMs $intLockMs -RunsRoot $script:RunDir
    $fresh = Get-FreshDurations -Plan $plan
    $manifestLine = Save-BatchManifest -Path $manifestPath -Plan $plan -Counters $counters -Fresh $fresh -AllSegments $allUnitSegs -RendererClasses $renderClasses
    $bi = 0
    foreach ($p in $plan) {
        $bi++
        Emit "BATCH $bi/$($plan.Count) label=$($p.label) status=$($p.status) passed=$($p.passed) failed=$($p.failed) elapsed=$($p.elapsed)s expected=$($p.expectedSec)s"
    }
    $failLines = @(foreach ($x in $intFinal.Values) { @($x.failedTests | ForEach-Object { "FAILED_TEST=$_" }) + @($x.failedMessages | ForEach-Object { "FAILED_MSG=$_" }) })
    $shown = @($diag) + @($verdict.Lines) + @(if ($manifestLine) { $manifestLine }) + @(if ($verdict.Exit -eq 0) { 'STATUS=DONE' })
    foreach ($line in $shown) { Emit $line }
    $intTxt = (@($failLines) + $shown) -join "`n"
    $intCode = $verdict.Exit
    if ($intTxt -match 'TOTAL passed=(\d+) failed=(\d+)') { $intPassed = [int]$Matches[1]; $intFailed = [int]$Matches[2] }
    if ($intTxt -match 'COMPLETENESS=(\w+)')             { $intComplete = $Matches[1] }
    $sm = [regex]::Matches($intTxt, '(?m)^STATUS=(\w+)')
    if ($sm.Count -gt 0) { $intStatus = $sm[$sm.Count - 1].Groups[1].Value }
    $intFailedTests = @([regex]::Matches($intTxt, '(?m)^FAILED_TEST=(.+)$') | ForEach-Object { $_.Groups[1].Value.Trim() })
    $intR = @{ label = 'Integration'; passed = $intPassed; failed = $intFailed; status = $intStatus; exit = $intCode
               silentSkip = ($intComplete -eq 'SILENT_SKIP'); failedTests = $intFailedTests; failedMessages = (Get-FailedMessages -Text $intTxt); elapsed = ''; raw = $intTxt }
    Assert-NotContention -R $intR -StartedAt $poolT0 -Label 'Integration' -PeersAtStart $poolPeers0
    $intT = Test-SuiteTiers -R $intR -Label 'Integration'
    if ($intComplete -eq 'SHORTFALL' -and $intT.tier -eq 'PASS') { $intT = @{ tier = 'PARTIAL'; note = 'runner reported COMPLETENESS=SHORTFALL' } }
    # A partial total is not a count regression — tiering it against the full baseline yields HARDFAIL,
    # which reads as "major drop" for a run that simply did not finish. Real failures still outrank it.
    # UNKNOWN counts as not-comparable, not as complete: the verdict emits COMPLETENESS on every exit
    # path, so its ABSENCE means the run did not report — weaker evidence than INCOMPLETE, never stronger.
    $redNoFailed = [regex]::Match($intTxt, '(?m)^RED_NO_FAILED_TEST=(\S+)')
    if ($redNoFailed.Success -and $intFailed -le 0) {
        $intT = @{ tier = 'HARDFAIL'; note = "batch(es) $($redNoFailed.Groups[1].Value) exited nonzero with every test passed: the engine crashed or aborted. Read each batch's godot_test.log under TRX_DIR for the exit code and the lines above it. A real defect, not machine load." }
    }
    elseif ($intComplete -in @('INCOMPLETE', 'UNKNOWN') -and $intFailed -le 0 -and $intT.tier -ne 'LOCKED') {
        $why = if ($intComplete -eq 'UNKNOWN') { 'the Integration verdict carried no COMPLETENESS line, so the total cannot be assumed whole' }
               else { 'a unit was left LOCKED or returned no readable result (no wrapper output, no or malformed TRX) after the retry pass' }
        $intT = @{ tier = 'INCOMPLETE'; note = "$why, so passed=$intPassed is partial by construction and is NOT comparable to the baseline" }
    }
    $suiteResults['Integration'] = @{ r = $intR; t = $intT }
    Emit ("SUITE Integration passed={0} failed={1} tier={2} delta={3:+#;-#;+0} completeness={4} exit={5}" -f `
          $intPassed, $intFailed, $intT.tier, ($intPassed - [int]$baseline.suites.Integration.passed), $intComplete, $intCode)
}

# ---------------------------------------------------------------- engine errors (advisory)
# Godot ERROR lines fail no suite. A full run counts them per signature against the baseline and reports growth; a
# -RetryOnly run restores prior greens whose logs this run never produced, so it has no honest count.
Enter-Stage 'post'
$engineProfile = $null
if (-not $RetryOnly) {
    try {
        $engineProfile = Get-EngineErrorProfile -RunDir $script:RunDir
        $ee = Compare-EngineErrors -Profile $engineProfile -Baseline (Get-Prop $baseline 'engine_errors' $null)
        Emit ('ENGINE_ERRORS total={0} signatures={1} new={2} grown={3} baseline={4}' -f $ee.Total, $engineProfile.Signatures.Count, @($ee.New).Count, @($ee.Grown).Count, $(if ($ee.State -eq 'ok') { $ee.BaselineTotal } else { 'none' }))
        if (@($ee.New).Count + @($ee.Grown).Count -gt 0) {
            Add-Detail "## Engine ERROR growth (advisory, no verdict effect)`n"
            foreach ($n in @($ee.New | Select-Object -First 10)) { Add-Detail "- new x$($n.Count): $($n.Signature)" }
            foreach ($g in @($ee.Grown | Select-Object -First 10)) { Add-Detail "- grown $($g.Baseline) -> $($g.Count): $($g.Signature)" }
            Add-Detail 'Trace each to its source under TRX_DIR (Integration_B*/godot_test.log). A green run lowers stored counts and records new signatures; it never raises one.'
        }
    } catch {
        $engineProfile = $null
        Add-Detail "ENGINE_ERRORS scan failed (advisory, no verdict effect): $($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------- adjudicate
$tiers = @($suiteResults.Keys | ForEach-Object { $suiteResults[$_].t.tier })
foreach ($k in $suiteResults.Keys) {
    $sr = $suiteResults[$k]
    if ($sr.t.note) { Add-Detail "## $k — $($sr.t.tier)`n`n$($sr.t.note)" }
    if ($sr.r.failedTests.Count -gt 0) {
        Add-Detail "### $k failing tests"
        $sr.r.failedTests | ForEach-Object { Add-Detail ("- $_" + $(if ($sr.r.failedMessages[$_]) { " :: $($sr.r.failedMessages[$_])" })) }
    }
}

if ($suiteResults.Keys | Where-Object { $suiteResults[$_].r.status -eq 'HANG' }) {
    Add-Detail 'A suite wedged and was tree-killed after the wrapper''s built-in retry. Re-run once. If a second run also HANGs or counts DROP across retries, machine named-pipe state is exhausted — reboot is the terminal fix.'
    Complete-Gate 'HANG' 124
}
# LOCKED: the deterministic machine-busy tier — converted by Complete-LockedGate (defined above
# the phase flow). A LOCKED Sanity completes the gate before the pool; a LOCKED Logic or
# Integration unit reaches it here.
if ($tiers -contains 'LOCKED') { Complete-LockedGate }
if ($tiers -contains 'INVALID' -or $tiers -contains 'UNPARSED') {
    Add-Detail 'Results are untrustworthy — not a regression signal. Kill orphaned Godot processes and re-run; do not interpret counts.'
    Complete-Gate 'INVALID' 2
}
$anyFailed = @($suiteResults.Keys | Where-Object { $suiteResults[$_].r.failed -gt 0 })
if ($anyFailed.Count -gt 0 -or ($tiers -contains 'HARDFAIL')) {
    Add-Detail 'Next: .claude/commands/regression_gate.md §Failure handling (exit 1). Repair each in-scope failure, then rerun the failing -Filter through run_test_suite.ps1; retain the original failed counts and account for every failed test. Follow .claude/skills/change_control/SKILL.md §Post-failure re-verification and gate cadence; record shared-state coverage limits for close verification.'
    Complete-Gate 'FAIL' 1
}
if ($tiers -contains 'INCOMPLETE') {
    $lockWaitTotal = 0
    if ($intTxt -match 'LOCKWAIT_TOTAL_MS=(\d+)') { $lockWaitTotal = [int]$Matches[1] }
    $statusLocked = ($intTxt -match 'STATUS=LOCKED')
    if ($lockWaitTotal -gt 0 -or $statusLocked -or $script:PeersSeen) {
        # Machine-busy starvation: a runtime slot was waited on, a unit LOCKED out, or a peer overlapped the run. The
        # gate ends BUSY and names who held the machine (the live slot holders and the peers seen at suite boundaries)
        # instead of returning a partial verdict. The green batches are recorded in the state file, so the re-run is
        # -RetryOnly.
        Add-Detail 'A suite did not FINISH — a unit was left LOCKED or returned no readable result, and the machine-busy signature holds (lock wait, a LOCKED unit, or a peer overlapped the run). Nothing failed; the counts are partial by construction. The gate ends BUSY; re-invoke with -RetryOnly once the holders end.'
        $lockedFamilies = @(Get-LockedFamilies -Results @(Get-LockedChildren))
        $starvedBy = @(Get-SlotHolders -Checkout $repo -Families $lockedFamilies)
        foreach ($pr in @($script:PeersSeenList)) {
            $pp = [int](Get-Prop $pr 'pid' 0)
            if ($pp -le 0 -or @($starvedBy | Where-Object { $_.Pid -eq $pp }).Count -gt 0) { continue }
            $starvedBy += [pscustomobject]@{ Kind = [string](Get-Prop $pr 'kind' 'peer'); Pid = $pp; Session = [string](Get-Prop $pr 'sessionId' '-'); Since = (Get-Prop $pr 'startedAt' $null)
                                              HeldSec = 0; Label = [string](Get-Prop $pr 'label' '-'); Source = 'peer' }
        }
        Complete-Busy -Site 'starved' -Holders $starvedBy -Lock ($lockedFamilies -join ',') -Next (Get-SlotNext $starvedBy)
    }
    Add-Detail 'A suite did not FINISH — a unit returned no readable result (no wrapper output, no or malformed TRX) after the retry pass, with no machine-busy signature. Each unit''s wrapper.out under TRX_DIR shows what it printed. Nothing failed; the counts are partial by construction and prove nothing either way. Re-run the gate; -RetryOnly keeps prior green batches. Do NOT interpret the counts and do NOT treat this as a pass.'
    Complete-Gate 'INCOMPLETE' 6
}
# ---------------------------------------------------------------- ratchet
$testWip = Get-TestWorkInProgress -Repo $repo
$ratchet = Invoke-BaselineRatchet -SuiteResults $suiteResults -Baseline $baseline -BaselineRaw $baselineRaw `
    -RawStamp $rawStamp -TestWip $testWip `
    -ReadTestWip { Get-TestWorkInProgress -Repo $repo } `
    -ReadGit {
        param([string[]] $GitArgs)
        $lines = @(& git -C $repo @GitArgs 2>$null)
        $ok = ($LASTEXITCODE -eq 0)
        @{ Ok = $ok; Text = $(if ($ok -and $lines.Count -gt 0) { $lines -join "`n" } else { $null }); Lines = [string[]]$lines }
    } `
    -IntComplete $intComplete -EngineProfile $engineProfile -Reestablish ($stampTrust -eq 'UNTRUSTED') `
    -NoBaselineUpdate:$NoBaselineUpdate -Recompiled:$script:Recompiled
foreach ($d in $ratchet.Detail) { Add-Detail $d }
if ($null -ne $ratchet.WriteText) {
    [System.IO.File]::WriteAllText($baselineP, $ratchet.WriteText, (New-Object System.Text.UTF8Encoding($false)))
}
if ($null -ne $ratchet.Action) { $script:BaselineAction = $ratchet.Action }
foreach ($line in $ratchet.Emit) { Emit $line }
if ($ratchet.Verdict) { Complete-Gate $ratchet.Verdict $ratchet.Code }

Add-Detail 'All tiers clear. Stage Tests/regression_baseline.json (and integration_batch_durations.json / tool_resource_classes.txt if they changed) alongside whatever caused the growth.'
Complete-Gate 'PASS' 0

} catch {
    # A throw anywhere in the run still ends in a verdict and a result record: a detached caller polls for VERDICT=.
    Emit "GATE_ERROR $($_.Exception.Message)"
    Add-Detail "## Harness fault — the gate threw`n`n``````n$($_.Exception.Message)`n$($_.ScriptStackTrace)`n``````n`nNot a regression signal: the gate itself failed before a verdict. Fix the cause, then re-run."
    Complete-Gate 'INCOMPLETE' 6
} finally {
    # Complete-Gate's `exit` unwinds through here, so every verdict path releases the held checkout and removes this
    # run's activity record.
    Exit-GateHeld
    Stop-ActivityRecord
}
