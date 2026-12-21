<#
.SYNOPSIS
  The content digest that names the tree a verdict was produced on (Get-TreeDigest), the execution identity of the
  gate code that produced it (Get-GateIdentity), and the comparison that decides whether two digests name the same
  tree (Test-DigestMatch). Dot-sourced, never run alone: `git grep -n TreeDigest.ps1 -- .claude`
  lists its callers (gate, batcher, test-suite and twin scripts, and tools/boot_artifact.py).

.THE SOUNDNESS RULE
  A verdict transfers to another run only when their digests are equal AND their gate execution identities are equal.
  The tree digest is content-exact over every non-excluded path of the HEAD tree, with working-file overrides for
  changed paths, and carries no HEAD sha, so equal digests mean byte-identical build inputs however they were
  committed. It excludes .claude/ by design (harness code is not a build input), so it cannot speak for the gate's own
  behavior: the gate identity covers that, and an unknown identity on either side never matches. A git failure yields
  an empty digest, which never matches. Unequal digests or identities do not transfer: a PASS on tree A by gate A
  backs nothing on tree B or by gate B.
#>

Set-StrictMode -Version Latest

# Exact comparison: every caller holds two full digests. Empty is never a match — an absent digest must not read as
# "same tree as everything".
function Test-DigestMatch {
    param([string] $A, [string] $B)
    if (-not $A -or -not $B) { return $false }
    $A -eq $B
}

# ---------------------------------------------------------------- gate execution identity
# The code a gate run executes, as distinct from the tree digest below: that digest excludes all of .claude/ by
# design, so two runs over byte-identical game data can still execute different gate code, and a verdict or a
# retry-state transfer must not cross that boundary. The identity is a SHA-1 over `<relative path>|<SHA-256 of the
# file's bytes>` lines in ordinal order, read from the EXECUTING harness root (the `.claude` directory whose scripts
# this process loaded), so the same code in two checkouts hashes equal however their checkout paths differ.
# The set is not kept here: `hooks/_gate_code.py` is its one owner, deriving it from the gate's own load graph — the
# routed entrypoints, every file their dot-source and launch lines name, the guards StaticGuards.ps1 runs from its
# table, the target repo's `gate_guards` guards, and the owner itself — and `run_call_router.py` reads that same set
# to decide whether a worktree's gate call runs its own copy. A missing or unreadable file, and an owner set that
# cannot be read, make the whole identity unknown (''), and an unknown identity never matches.

# The gate's code set as `.claude`-relative paths, through the owner's CLI, or $null when it cannot be read.
function Get-GateCodeSet {
    param(
        [Parameter(Mandatory)] [string] $Root,   # the executing `.claude` directory
        [string] $Repo = ''                       # the repo whose `gate_guards` table names project guards
    )
    $cli = Join-Path $Root 'hooks/_gate_code.py'
    if (-not (Test-Path -LiteralPath $cli)) { return $null }
    $pyExe = @('python3', 'python', 'py') | ForEach-Object {
        Get-Command $_ -CommandType Application -ErrorAction SilentlyContinue } | Select-Object -First 1
    if (-not $pyExe) { return $null }
    $argv = @($cli, '--root', (Split-Path $Root -Parent))
    if ($Repo) { $argv += @('--project-root', $Repo) }
    try { $lines = @(& $pyExe.Source @argv 2>$null) } catch { return $null }
    if ($LASTEXITCODE -ne 0) { return $null }
    $set = @($lines | ForEach-Object {
        $rel = ([string] $_).Trim()
        if ($rel.StartsWith('.claude/')) { $rel.Substring(8) } else { $rel }
    } | Where-Object { $_ })
    if ($set.Count -eq 0) { return $null }
    $set
}

function Get-GateIdentity {
    param(
        [Parameter(Mandatory)] [string] $Root,   # the executing `.claude` directory
        [string] $Repo = '',                      # the target repo whose `gate_guards` names project guards
        [string[]] $Files = @()                   # an explicit set; the proof plants its own, production omits it
    )
    $set = if (@($Files).Count -gt 0) { @($Files) } else { @(Get-GateCodeSet -Root $Root -Repo $Repo) }
    if (@($set).Count -eq 0) { return '' }
    $lines = [System.Collections.Generic.List[string]]::new()
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        foreach ($rel in @($set | Sort-Object -Unique)) {
            $full = Join-Path $Root ($rel -replace '/', [System.IO.Path]::DirectorySeparatorChar)
            $bytes = $null
            try {
                if (-not [System.IO.File]::Exists($full)) { return '' }
                $bytes = [System.IO.File]::ReadAllBytes($full)
            } catch { return '' }
            $fileSha = (($sha.ComputeHash($bytes)) | ForEach-Object { $_.ToString('x2') }) -join ''
            $lines.Add("$rel|$fileSha")
        }
    } finally { $sha.Dispose() }
    if ($lines.Count -eq 0) { return '' }
    $entries = [string[]]@($lines)
    [Array]::Sort($entries, [System.StringComparer]::Ordinal)
    $outer = [System.Security.Cryptography.SHA1]::Create()
    try { $digest = $outer.ComputeHash([System.Text.Encoding]::UTF8.GetBytes(($entries -join "`n"))) }
    finally { $outer.Dispose() }
    (($digest | ForEach-Object { $_.ToString('x2') }) -join '')
}

# ---------------------------------------------------------------- tree digest
# Identity of the tree a run actually ran against. The gate's verdict is only readable against the tree it ran on.
#
# The gate's OWN artifacts are excluded: the ratchet rewrites the baseline during
# a green run, so an unexcluded digest would stamp every ratcheting run
# dirty against itself. All of .claude/ is the same class: harness doctrine, tooling, and
# agent artifacts are not under test, and a concurrent session (or the gate itself — the
# guard regenerates hooks/tool_resource_classes.txt) writing them must not invalidate a
# running gate (measured 2026-08-13 auto-memory, 2026-08-14 rules/ + hooks/:
# TREE_CHANGED=1 mid-run).
# Digest exclusion list — script scope so a caller can apply the same class test.
$script:DigestExcl = @('Tests/regression_baseline.json',
          'Tests/integration_batch_durations.json',
          'TestResults/',
          # Engine-regenerated import artifact: the Godot test host rewrites this CSV (+ its
          # .translation siblings) whenever spell .tres data changed, so a run adding spell
          # sheets self-invalidates mid-Logic (measured 2026-08-20, VERDICT=INVALID at
          # suite:Integration). Same class as TestResults/ — the run's own artifacts.
          'Tools/spell_stat_comparison',
          # Blanket, not per-tree: narrow carve-outs repeatedly missed a .claude tree and
          # tripped TREE_CHANGED (auto-memory 2026-08-13, rules/ + hooks/ 2026-08-14).
          '.claude/')

function Test-DigestExcluded {
    param([string] $Path)
    foreach ($e in $script:DigestExcl) { if ($Path.StartsWith($e)) { return $true } }
    $false
}

# One repo's paths named by `git status --porcelain -uall`, both sides of a rename, exclusion-
# filtered. -uall lists untracked files individually (their content is hashed too).
function Get-DigestStatusPaths {
    param([string] $Dir)
    $out = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
    $lines = @(& git -C $Dir -c core.quotepath=false status --porcelain -uall 2>$null)
    if ($LASTEXITCODE -ne 0) { $script:DigestGitFailed = $true }
    foreach ($line in $lines) {
        if (-not $line -or $line.Length -lt 4) { continue }
        $p = $line.Substring(3).Trim()
        $untracked = $line.StartsWith('??')
        foreach ($side in @($p -split '\s->\s')) {
            $q = $side.Trim().Trim('"') -replace '\\', '/'
            # The test host writes <X>.cs.uid for a .cs it has not seen: a gate beside any untracked .cs
            # would invalidate itself.
            if ($untracked -and $q.EndsWith('.cs.uid')) { continue }
            if ($q -and -not (Test-DigestExcluded $q)) { [void]$out.Add($q) }
        }
    }
    $out
}

# Working-file blob shas for $Paths through the blob seam (`hooks/_git_objects.py`), which alone
# runs `git hash-object`; a path git cannot hash (vanished mid-run, a directory, locked open) maps
# to UNHASHABLE. Returns path -> sha.
function Get-WorkingBlobShas {
    param([string] $Dir, [string[]] $Paths)
    $res = @{}
    $live = @($Paths | Where-Object { [System.IO.File]::Exists((Join-Path $Dir $_)) })
    if (-not $live.Count) { return $res }
    $cli = Join-Path (Split-Path $PSScriptRoot -Parent) 'hooks\_git_objects.py'
    $pyExe = @('python3', 'python', 'py') | ForEach-Object {
        Get-Command $_ -CommandType Application -ErrorAction SilentlyContinue } | Select-Object -First 1
    $got = $null
    if ($pyExe -and (Test-Path -LiteralPath $cli)) {
        try {
            $json = (($live -join "`n") | & $pyExe.Source $cli --worktree-shas $Dir 2>$null)
            if ($LASTEXITCODE -eq 0 -and $json) { $got = $json | ConvertFrom-Json }
        } catch { $got = $null }
    }
    foreach ($p in $live) {
        $value = $null
        if ($got) {
            $prop = $got.PSObject.Properties[$p]
            if ($prop) { $value = [string]$prop.Value }
        }
        $res[$p] = if ($value) { $value } else { 'UNHASHABLE' }
    }
    $res
}

function Get-TreeDigest {
    # Content-exact and commit-invariant: the digest depends on the bytes a build would see,
    # never on how they were committed. The map starts from every `git ls-tree -r HEAD` blob
    # (path|blobsha), then each porcelain path overrides its entry with the WORKING file's
    # blob id from the seam (covers staged+unstaged identically; binaries hash raw bytes) or
    # removes it when the file is gone. A checked-out submodule contributes its own files the same
    # way under its path, never its commit sha, so committing inside it keeps the digest. The digest is the
    # SHA-1 of the ordinally sorted `path|value` lines; HEAD is returned for reporting only.
    param([Parameter(Mandatory)][string] $Repo)
    $script:DigestGitFailed = $false
    $head = (& git -C $Repo rev-parse HEAD 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $head) {
        return [pscustomobject]@{ head = ''; digest = ''; entries = [string[]]@() }
    }
    $map = [System.Collections.Generic.Dictionary[string, string]]::new([System.StringComparer]::Ordinal)
    $links = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)

    $tree = @(& git -C $Repo -c core.quotepath=false ls-tree -r HEAD 2>$null)
    if ($LASTEXITCODE -ne 0) { $script:DigestGitFailed = $true }
    foreach ($line in $tree) {
        $tab = $line.IndexOf("`t")
        if ($tab -lt 0) { continue }
        $path = $line.Substring($tab + 1).Trim('"')
        if (Test-DigestExcluded $path) { continue }
        $meta = $line.Substring(0, $tab) -split ' '
        if ($meta[0] -eq '160000') { [void]$links.Add($path); $map[$path] = "gitlink|$($meta[2])" }
        else { $map[$path] = $meta[2] }
    }

    foreach ($l in $links) {
        $full = Join-Path $Repo $l
        if (-not (Test-Path (Join-Path $full '.git'))) { continue }
        $subTree = @(& git -C $full -c core.quotepath=false ls-tree -r HEAD 2>$null)
        if ($LASTEXITCODE -ne 0) { $script:DigestGitFailed = $true; continue }
        [void]$map.Remove($l)
        foreach ($line in $subTree) {
            $tab = $line.IndexOf("`t")
            if ($tab -lt 0) { continue }
            $map["$l/$($line.Substring($tab + 1).Trim('"'))"] = ($line.Substring(0, $tab) -split ' ')[2]
        }
        $subPaths = @(Get-DigestStatusPaths -Dir $full)
        $subShas  = Get-WorkingBlobShas -Dir $full -Paths $subPaths
        foreach ($p in $subPaths) {
            if ($subShas.ContainsKey($p)) { $map["$l/$p"] = $subShas[$p] } else { [void]$map.Remove("$l/$p") }
        }
    }

    $paths = @(Get-DigestStatusPaths -Dir $Repo | Where-Object { -not $links.Contains($_) })
    $shas  = Get-WorkingBlobShas -Dir $Repo -Paths $paths
    foreach ($p in $paths) {
        if ($shas.ContainsKey($p)) { $map[$p] = $shas[$p] } else { [void]$map.Remove($p) }
    }

    if ($script:DigestGitFailed) {
        return [pscustomobject]@{ head = $head; digest = ''; entries = [string[]]@() }
    }

    $entries = [string[]]@($map.GetEnumerator() | ForEach-Object { "$($_.Key)|$($_.Value)" })
    [Array]::Sort($entries, [System.StringComparer]::Ordinal)
    $sha = [System.Security.Cryptography.SHA1]::Create()
    try   { $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes(($entries -join "`n"))) }
    finally { $sha.Dispose() }
    [pscustomobject]@{ head = $head; digest = (($bytes | ForEach-Object { $_.ToString('x2') }) -join ''); entries = $entries }
}
