# The static guard set shared by regression_gate.ps1 (before its build) and verify.ps1 (before its suites): one table,
# one runner, so a guard red surfaces at a Part close and not first in the main check.
function Get-PythonCommand {
    foreach ($c in @('python3', 'python', 'py')) {
        if (Get-Command $c -ErrorAction SilentlyContinue) { return $c }
    }
    return $null
}

# `Start-Process -ArgumentList` joins its elements with spaces and inserts no quotes, so a path holding a space splits
# into extra argv entries. Each argument is quoted the way CommandLineToArgvW reads it: a quote is escaped, the
# backslashes before it doubled, and a trailing backslash doubled so it does not escape the closing quote.
function Format-ProcessArgument {
    param([string] $Value)
    $escaped = $Value -replace '(\\*)"', '$1$1\"'
    if ($escaped -match '\\+$') { $escaped += '\' }
    '"' + $escaped + '"'
}

# Every guard takes the target repo as `--repo <path>`; with no --repo it keeps its own default (its file's repo or the cwd).
$script:GuardRunner = @'
import runpy, sys
from pathlib import Path
script, target = sys.argv[1:]
sys.path.insert(0, str(Path(script).parent))
sys.argv = [script, '--repo', target]
entry = runpy.run_path(script)['main']
sys.exit(entry())
'@

# Runs every guard against $Repo's files, all at once: the guards are independent processes reading one tree, so the set
# costs its slowest guard instead of their sum, and each one's own output file still holds its text for a failure
# detail. -Py names a Python executable (the children are processes, so a shell function cannot stand in for it).
# Returns Results (`name=OK|FAIL|UNAVAILABLE`), Blocked (failed names), Details (markdown for each failure) and
# Unavailable ($true stops the run at the first missing guard).
function Invoke-StaticGuards {
    param([Parameter(Mandatory)] [string] $Repo, [Parameter(Mandatory)] [string] $Hooks, [Parameter(Mandatory)] [string] $Py,
          [switch] $FullGate)
    $guards = [ordered]@{
        nullstrip      = 'tres_nullstrip_guard.py'
        tool_cascade   = 'tool_cascade_audit.py'
        script_strip   = 'tres_script_strip_guard.py'
        gate_coverage  = 'test_suite_gate_coverage_guard.py'
        dup_double     = 'duplicate_test_double_guard.py'
        refcount_free  = 'refcounted_free_guard.py'
    }
    # Get-AdaptationValue's string contract carries this project table as a JSON object. IntegrationBatches.ps1 loads
    # batch_diagnosis.ps1, whose param block resets a caller's own switches (verify's $SelfTest), so it loads in its own scope.
    $table = & { . (Join-Path $PSScriptRoot 'IntegrationBatches.ps1'); Get-AdaptationValue -Repo $Repo -Key 'gate_guards' -Default '{}' }
    $projectGuards = $table | ConvertFrom-Json -ErrorAction Stop
    if ($projectGuards -isnot [System.Management.Automation.PSCustomObject]) { throw 'gate_guards must encode a JSON object' }
    foreach ($guard in $projectGuards.PSObject.Properties) {
        if ($guards.Contains($guard.Name)) { throw "gate_guards cannot replace generic guard $($guard.Name)" }
        if ($guard.Value -isnot [string] -or -not $guard.Value) { throw "gate_guards $($guard.Name) must name a guard" }
        $guards[$guard.Name] = $guard.Value
    }
    $out = [pscustomobject]@{ Results = @(); Blocked = @(); Details = @(); Unavailable = $false }
    # One missing mandatory guard stops the run before any process starts, in table order.
    foreach ($name in $guards.Keys) {
        $path = Join-Path $Hooks $guards[$name]
        if (-not (Test-Path $path)) {
            $out.Results += "$name=UNAVAILABLE"
            $out.Details += "Mandatory static coverage unavailable: $name ($path) is missing. Restore the guard before accepting coverage."
            $out.Unavailable = $true
            return $out
        }
    }
    $pyExe = (Get-Command $Py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $pyExe) { throw "Invoke-StaticGuards: -Py '$Py' is not an executable; the guards run as parallel processes" }
    $runDir = Join-Path ([System.IO.Path]::GetTempPath()) ("static-guards-$PID-$([guid]::NewGuid().ToString('N').Substring(0, 8))")
    New-Item -ItemType Directory -Force -Path $runDir | Out-Null
    try {
        # Start-Process joins its arguments with spaces and the runner is several lines, so it rides in a file.
        $runner = Join-Path $runDir 'guard_runner.py'
        [System.IO.File]::WriteAllText($runner, $script:GuardRunner, [System.Text.UTF8Encoding]::new($false))
        $procs = [ordered]@{}
        foreach ($name in $guards.Keys) {
            $argv = (@($runner, (Join-Path $Hooks $guards[$name]), $Repo) | ForEach-Object { Format-ProcessArgument $_ }) -join ' '
            $procs[$name] = Start-Process -FilePath $pyExe -WorkingDirectory $Repo -NoNewWindow -PassThru `
                -ArgumentList $argv `
                -RedirectStandardOutput (Join-Path $runDir "$name.out") -RedirectStandardError (Join-Path $runDir "$name.err")
        }
        foreach ($name in $guards.Keys) {
            $procs[$name].WaitForExit()
            $code = $procs[$name].ExitCode
            $text = @(foreach ($f in @("$name.out", "$name.err")) {
                $p = Join-Path $runDir $f
                if (Test-Path -LiteralPath $p) { @(Get-Content -LiteralPath $p) }
            })
            if ($code -eq 0) { $out.Results += "$name=OK"; continue }
            $out.Results += "$name=FAIL"
            $out.Blocked += $name
            $out.Details += "## Guard $name (exit $code)`n`n``````"
            $out.Details += ((@($text) | Out-String).TrimEnd())
            $out.Details += '``````'
        }
        # The gate's own domain map: a test namespace it maps to no domain runs in no scoped gate, and the harness
        # close does not select a proof for a Tests/ path. verify.ps1 -SelfTest owns the check. Only the full gate
        # runs it: a scope run pays for nothing it can act on.
        $selfTest = Join-Path $PSScriptRoot 'verify.ps1'
        if ($FullGate -and (Test-Path $selfTest) -and (Test-Path (Join-Path $Repo '.claude/scripts/gate_domain_map.json'))) {
            $text = & pwsh -NoProfile -File $selfTest -SelfTest -Repo $Repo 2>&1
            if ($LASTEXITCODE -eq 0) { $out.Results += 'domain_map=OK' }
            else {
                $out.Results += 'domain_map=FAIL'
                $out.Blocked += 'domain_map'
                $out.Details += "## Guard domain_map (verify.ps1 -SelfTest exit $LASTEXITCODE)`n`n``````"
                $out.Details += ((@($text) | Where-Object { $_ -match 'FAIL' } | Out-String).TrimEnd())
                $out.Details += '``````'
            }
        }
    } finally { Remove-Item -LiteralPath $runDir -Recurse -Force -ErrorAction SilentlyContinue }
    return $out
}
