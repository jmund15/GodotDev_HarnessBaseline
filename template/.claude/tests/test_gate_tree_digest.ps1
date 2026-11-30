<#
.SYNOPSIS
  Proof for the gate's content digest (Get-TreeDigest in .claude/scripts/TreeDigest.ps1).

.WHY
  The digest decides whether a verdict transfers to another tree. It must depend on tree CONTENT
  only: a commit of digest-excluded files, or committing an edit already on disk, changes HEAD
  but no build input, and must not change the digest (PR 111 ran two full gates for that).

.RUN
  pwsh -NoProfile -File .claude/tests/test_gate_tree_digest.ps1
  Exit 0 = all pass, 1 = at least one failure.
#>

[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

. (Join-Path (Split-Path $PSScriptRoot -Parent) 'scripts\TreeDigest.ps1')

$script:Fails = 0
function Assert-True {
    param([string] $Name, [bool] $Cond, [string] $Detail = '')
    if ($Cond) { Write-Host "  PASS  $Name" }
    else { Write-Host "  FAIL  $Name $Detail"; $script:Fails++ }
}

$repo = Join-Path ([System.IO.Path]::GetTempPath()) "gatedigest-test-$PID"
function Invoke-G { & git -C $repo @args 2>&1 | Out-Null; if ($LASTEXITCODE -ne 0) { throw "git $args failed" } }
function Write-F { param([string] $Rel, [string] $Text)
    $p = Join-Path $repo $Rel
    New-Item -ItemType Directory -Force -Path (Split-Path $p -Parent) | Out-Null
    [System.IO.File]::WriteAllText($p, $Text)
}
function Digest { (Get-TreeDigest -Repo $repo).digest }

try {
    if (Test-Path $repo) { Remove-Item -Recurse -Force $repo }
    New-Item -ItemType Directory -Force -Path $repo | Out-Null
    & git -C $repo init -q 2>&1 | Out-Null
    Invoke-G config user.email t@t
    Invoke-G config user.name t
    Invoke-G config core.autocrlf false
    Write-F 'src/a.cs' "a1`n"
    Write-F 'src/b.cs' "b1`n"
    Write-F 'Tests/regression_baseline.json' "{}`n"
    Write-F '.claude/x.md' "x1`n"
    Invoke-G add -A
    Invoke-G commit -q -m init

    $base = Digest
    Assert-True 'digest is 40 hex' ($base -match '^[0-9a-f]{40}$') "got '$base'"
    Assert-True 'stable across calls' ((Digest) -eq $base)

    Write-F 'Tests/regression_baseline.json' "{`"n`":1}`n"
    Assert-True 'excluded dirty edit leaves digest' ((Digest) -eq $base)
    Invoke-G add -A
    Invoke-G commit -q -m 'baseline only'
    Assert-True 'a) commit of only the excluded baseline leaves digest equal' ((Digest) -eq $base)

    Write-F 'src/a.cs' "a2`n"
    $dirty = Digest
    Assert-True 'c) editing a tracked file changes the digest' ($dirty -ne $base)
    Invoke-G add -A
    Invoke-G commit -q -m 'commit the dirty edit'
    Assert-True 'b) committing a dirty tracked edit keeps the digest' ((Digest) -eq $dirty)

    $before = Digest
    Write-F 'src/new.cs' "n1`n"
    Assert-True 'd) new untracked non-excluded file changes the digest' ((Digest) -ne $before)
    Remove-Item (Join-Path $repo 'src/new.cs')
    Assert-True 'removing the untracked file restores the digest' ((Digest) -eq $before)

    Remove-Item (Join-Path $repo 'src/b.cs')
    Assert-True 'e) deleting a tracked file changes the digest' ((Digest) -ne $before)
    Invoke-G checkout -- src/b.cs
    Assert-True 'restoring the file restores the digest' ((Digest) -eq $before)

    Write-F '.claude/x.md' "x2`n"
    Write-F '.claude/new.md' "n`n"
    Assert-True 'f) edits under .claude/ leave the digest' ((Digest) -eq $before)
    Invoke-G add -A
    Invoke-G commit -q -m 'claude only'
    Assert-True 'f) committing .claude/ edits leaves the digest' ((Digest) -eq $before)

    $r = Get-TreeDigest -Repo $repo
    Assert-True 'result carries head, digest, entries' ($r.head -match '^[0-9a-f]{40}$' -and @($r.entries).Count -ge 2)

    Write-F 'src/a.cs' "a-dirty-1`n"
    Write-F 'src/b.cs' "b-locked`n"
    $lock = [System.IO.File]::Open((Join-Path $repo 'src/b.cs'), 'Open', 'Read', 'None')
    try {
        $lockedBase = Digest
        Write-F 'src/a.cs' "a-dirty-2-while-b-locked`n"
        Assert-True 'g) one unhashable changed file does not blind the digest to another edit' ((Digest) -ne $lockedBase)
        $ent = @((Get-TreeDigest -Repo $repo).entries)
        Assert-True 'g) only the locked path is marked UNHASHABLE' (@($ent | Where-Object { $_ -like '*|UNHASHABLE' }).Count -eq 1 -and @($ent | Where-Object { $_ -like 'src/b.cs|UNHASHABLE' }).Count -eq 1)
    } finally { $lock.Dispose() }

    $notRepo = Join-Path ([System.IO.Path]::GetTempPath()) "gatedigest-notrepo-$PID"
    New-Item -ItemType Directory -Force -Path $notRepo | Out-Null
    try {
        $nr = Get-TreeDigest -Repo $notRepo
        Assert-True 'h) a directory that is not a git repo yields an empty digest' ($nr.digest -eq '') "got '$($nr.digest)'"
        Assert-True 'h) an empty digest never matches, not even itself' (-not (Test-DigestMatch $nr.digest $nr.digest))
    } finally { Remove-Item -Recurse -Force $notRepo -ErrorAction SilentlyContinue }
    Assert-True 'i) equal digests match; a prefix of a digest is not a match (every comparison is full against full)' (
        (Test-DigestMatch 'abcdef0123456789' 'abcdef0123456789') -and -not (Test-DigestMatch 'abcdef01' 'abcdef0123456789') -and -not (Test-DigestMatch 'abcdef0123456789' 'abcdef01'))

    # j) The Godot test host writes <X>.cs.uid beside every .cs it has not seen; that file is the run's own artifact.
    $j0 = Digest
    Write-F 'src/c.cs' "c1`n"
    $j1 = Digest
    Assert-True 'j) a new untracked .cs changes the digest' ($j1 -ne $j0)
    Write-F 'src/c.cs.uid' "uid://c1`n"
    Assert-True 'j) the engine-written untracked .cs.uid leaves the digest' ((Digest) -eq $j1)
    Invoke-G add src/c.cs src/c.cs.uid
    Invoke-G commit -q -m 'c with uid'
    $j2 = Digest
    Write-F 'src/c.cs.uid' "uid://c2`n"
    Assert-True 'j) an edit to a TRACKED .cs.uid still changes the digest' ((Digest) -ne $j2)

    # l) The gate execution identity names the code a run executes. It is separate from the tree digest above, which
    # deliberately excludes .claude/: two roots with identical game data and different gate code hash differently in
    # both directions, the same gate code hashes equal across roots, and a missing file reads as unknown, never match.
    $ga = Join-Path ([System.IO.Path]::GetTempPath()) "gateid-a-$PID"
    $gb = Join-Path ([System.IO.Path]::GetTempPath()) "gateid-b-$PID"
    function Write-GateFile { param([string] $Root, [string] $Rel, [string] $Text)
        $p = Join-Path $Root ($Rel -replace '/', [System.IO.Path]::DirectorySeparatorChar)
        New-Item -ItemType Directory -Force -Path (Split-Path $p -Parent) | Out-Null
        [System.IO.File]::WriteAllText($p, $Text) }
    function GateId { param([string] $Root) Get-GateIdentity -Root (Join-Path $Root '.claude') -Files @('scripts/gate.ps1') }
    try {
        foreach ($r in @($ga, $gb)) {
            if (Test-Path $r) { Remove-Item -Recurse -Force $r }
            New-Item -ItemType Directory -Force -Path $r | Out-Null
            Write-GateFile $r 'game.txt' "same game data`n"
        }
        Write-GateFile $ga '.claude/scripts/gate.ps1' "code-a`n"
        Write-GateFile $gb '.claude/scripts/gate.ps1' "code-b`n"
        $ia = GateId $ga; $ib = GateId $gb
        Assert-True 'l) the gate identity is 40 hex' ($ia -match '^[0-9a-f]{40}$') "got '$ia'"
        Assert-True 'l) identical game data with different gate code hashes differently (main-to-branch direction)' ($ia -and $ib -and $ia -ne $ib) "a=$ia b=$ib"
        Write-GateFile $gb '.claude/scripts/gate.ps1' "code-a`n"
        Assert-True 'l) the same gate code hashes equal across roots (branch-to-main direction)' ($ia -and (GateId $gb) -eq $ia) "a=$ia b=$(GateId $gb)"
        Write-GateFile $ga 'game.txt' "different game data`n"
        Assert-True 'l) game data outside .claude/ leaves the gate identity' ((GateId $ga) -eq $ia)
        Remove-Item -LiteralPath (Join-Path $gb '.claude/scripts/gate.ps1')
        Assert-True 'l) a missing gate file reads as unknown' ((GateId $gb) -eq '') "got '$(GateId $gb)'"
        Assert-True 'l) an unknown identity never matches, not even itself' (-not (Test-DigestMatch ((GateId $gb)) ((GateId $gb))))
    } finally {
        foreach ($r in @($ga, $gb)) { Remove-Item -Recurse -Force $r -ErrorAction SilentlyContinue }
    }
    if (Get-Command Get-GateIdentity -ErrorAction SilentlyContinue) {
        $def = Get-GateIdentity -Root (Split-Path $PSScriptRoot -Parent)
        Assert-True 'l) the default inventory names files this checkout has, in a stable 40-hex identity' (
            $def -match '^[0-9a-f]{40}$' -and $def -eq (Get-GateIdentity -Root (Split-Path $PSScriptRoot -Parent))) "got '$def'"
    } else {
        Assert-True 'l) Get-GateIdentity is defined by TreeDigest.ps1' $false 'Get-GateIdentity is not defined'
    }

    # m) One owner for the gate's code set: the gate hashes the set run_call_router derives (hooks/_gate_code.py), so
    # the guards StaticGuards.ps1 runs from its table and the project's gate_guards are covered, and a change to one
    # changes the identity. Unknown (missing file, unparseable project table) never matches.
    $gc = Join-Path ([System.IO.Path]::GetTempPath()) "gateid-code-$PID"
    function CodeSet { param([string] $Root, [string] $Repo)
        if (-not (Get-Command Get-GateCodeSet -ErrorAction SilentlyContinue)) { return @() }
        try { return @(Get-GateCodeSet -Root $Root -Repo $Repo | Where-Object { $_ }) } catch { return @() } }
    try {
        if (Test-Path $gc) { Remove-Item -Recurse -Force $gc }
        Write-GateFile $gc '.claude/scripts/run_test_suite.ps1' "# planted no-load`n"
        Write-GateFile $gc '.claude/scripts/verify.ps1' "# planted no-load`n"
        Write-GateFile $gc '.claude/scripts/run_integration_batched.ps1' "# planted no-load`n"
        Write-GateFile $gc '.claude/scripts/regression_gate.ps1' ". (Join-Path `$PSScriptRoot 'StaticGuards.ps1')`n"
        Write-GateFile $gc '.claude/scripts/StaticGuards.ps1' "`$guards = [ordered]@{`n    nullstrip = 'tres_nullstrip_guard.py'`n}`n"
        Write-GateFile $gc '.claude/hooks/tres_nullstrip_guard.py' "guard-v1`n"
        Write-GateFile $gc '.claude/hooks/planted_guard.py' "planted-v1`n"
        Write-GateFile $gc '.claude/skills/project_subsystems/adaptation.json' '{"gate_guards":"{\"planted\":\"planted_guard.py\"}"}'
        $owner = Join-Path (Split-Path $PSScriptRoot -Parent) 'hooks\_gate_code.py'
        if (Test-Path -LiteralPath $owner) {
            Copy-Item -LiteralPath $owner -Destination (Join-Path $gc '.claude/hooks/_gate_code.py') -Force
        }
        # The owner's own import: it walks the gate's Python imports through this module, so the planted tree needs it.
        $ownerHelper = Join-Path (Split-Path $PSScriptRoot -Parent) 'hooks\_import_closure.py'
        if (Test-Path -LiteralPath $ownerHelper) {
            Copy-Item -LiteralPath $ownerHelper -Destination (Join-Path $gc '.claude/hooks/_import_closure.py') -Force
        }
        $gcRoot = Join-Path $gc '.claude'
        $set1 = CodeSet $gcRoot $gc
        Assert-True 'm) the identity set is the router owner''s, naming the static and project guards the gate runs' (
            ($set1 -contains 'hooks/tres_nullstrip_guard.py') -and
            ($set1 -contains 'hooks/planted_guard.py')) "got '$($set1 -join ',')'"
        $id1 = Get-GateIdentity -Root $gcRoot -Repo $gc
        Assert-True 'm) the derived set hashes to a known identity' ($id1 -match '^[0-9a-f]{40}$') "got '$id1'"
        Write-GateFile $gc '.claude/hooks/tres_nullstrip_guard.py' "guard-v2`n"
        $id2 = Get-GateIdentity -Root $gcRoot -Repo $gc
        Assert-True 'm) a static guard the gate runs changes the identity' ($id1 -and $id2 -ne $id1) "a=$id1 b=$id2"
        Write-GateFile $gc '.claude/hooks/planted_guard.py' "planted-v2`n"
        Assert-True 'm) a project gate_guards guard changes the identity' ((Get-GateIdentity -Root $gcRoot -Repo $gc) -ne $id2)
        Write-GateFile $gc '.claude/skills/project_subsystems/adaptation.json' '{ not json'
        Assert-True 'm) an unparseable project table reads as unknown, never a match' ((Get-GateIdentity -Root $gcRoot -Repo $gc) -eq '')
    } finally {
        if (Test-Path $gc) { Remove-Item -Recurse -Force $gc -ErrorAction SilentlyContinue }
    }
    # The live tree: the identity's set and the router's derived set are the same set, for the routed run's code root
    # (the main checkout) and for this checkout's own gate copy.
    $live = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
    $common = (& git -C $live rev-parse --path-format=absolute --git-common-dir).Trim()
    $codeRoot = if ($LASTEXITCODE -eq 0 -and $common) { Split-Path $common -Parent } else { $live }
    $probe = Join-Path ([System.IO.Path]::GetTempPath()) "gatecode_probe_$PID.py"
    Set-Content -LiteralPath $probe -Encoding utf8 -Value @'
import sys
sys.path.insert(0, sys.argv[1])
import run_call_router
deps = run_call_router._gate_dependencies(sys.argv[2], sys.argv[3])
print("\n".join(sorted(deps)) if deps is not None else "")
'@
    $pyProbe = @('python3', 'python', 'py') | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
    try {
        if ($pyProbe) {
            $hooksDir = Join-Path $live '.claude/hooks'
            $routerLive = @(& $pyProbe $probe $hooksDir $codeRoot $live | Where-Object { $_ })
            $cliLive = @(& $pyProbe (Join-Path $live '.claude/hooks/_gate_code.py') --root $codeRoot --project-root $live |
                          Where-Object { $_ })
            Assert-True 'm) the gate''s owner CLI lists the router''s derived set for the routed live tree' (
                $routerLive.Count -gt 0 -and ($routerLive -join "`n") -eq ($cliLive -join "`n")) (
                "router=$($routerLive.Count) cli=$($cliLive.Count)")
            $projectGuards = @()
            $adapt = Join-Path $live '.claude/skills/project_subsystems/adaptation.json'
            if (Test-Path -LiteralPath $adapt) {
                $table = (Get-Content -LiteralPath $adapt -Raw | ConvertFrom-Json).gate_guards
                if ($table -is [string]) { $table = $table | ConvertFrom-Json }
                if ($table) { $projectGuards = @($table.PSObject.Properties | ForEach-Object { '.claude/hooks/' + $_.Value }) }
            }
            Assert-True 'm) the live set names a static guard and every project gate_guards guard the gate runs' (
                ($cliLive -contains '.claude/hooks/tres_nullstrip_guard.py') -and
                @($projectGuards | Where-Object { $cliLive -notcontains $_ }).Count -eq 0) (
                "missing=$(@($projectGuards | Where-Object { $cliLive -notcontains $_ }) -join ',')")
            $routerOwn = @(& $pyProbe $probe $hooksDir $live $live | Where-Object { $_ })
            $gateOwn = @(CodeSet (Join-Path $live '.claude') $live | ForEach-Object { '.claude/' + $_ })
            Assert-True 'm) the identity''s set equals the router''s derived set for this checkout''s own gate copy' (
                $routerOwn.Count -gt 0 -and ($routerOwn -join "`n") -eq ($gateOwn -join "`n")) (
                "router=$($routerOwn.Count) gate=$($gateOwn.Count)")
        } else {
            Assert-True 'm) a python is available to compute the owner set' $false 'no python on PATH'
        }
    } finally { Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue }

    $lib = Join-Path $repo 'Lib'
    New-Item -ItemType Directory -Force -Path $lib | Out-Null
    & git -C $lib init -q 2>&1 | Out-Null
    & git -C $lib config user.email t@t; & git -C $lib config user.name t; & git -C $lib config core.autocrlf false
    Write-F 'Lib/x.cs' "x1`n"
    & git -C $lib add -A 2>&1 | Out-Null; & git -C $lib commit -q -m lib 2>&1 | Out-Null
    Invoke-G add Lib
    Invoke-G commit -q -m 'add lib'
    $k0 = Digest
    Write-F 'Lib/x.cs' "x2`n"
    $k1 = Digest
    Assert-True 'k) a dirty edit inside a submodule changes the digest' ($k1 -ne $k0)
    & git -C $lib commit -q -am 'x2' 2>&1 | Out-Null
    Assert-True 'k) committing that edit inside the submodule keeps the digest' ((Digest) -eq $k1) "got $(Digest) want $k1"
    Invoke-G add Lib
    Invoke-G commit -q -m 'bump lib'
    Assert-True 'k) bumping the parent gitlink to it keeps the digest' ((Digest) -eq $k1)
}
finally {
    if (Test-Path $repo) { Remove-Item -Recurse -Force $repo -ErrorAction SilentlyContinue }
}

if ($script:Fails) { Write-Host "FAILED: $script:Fails"; exit 1 }
Write-Host 'ALL PASS'
exit 0
