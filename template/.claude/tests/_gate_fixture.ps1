<#
  Plant the gate's code inventory in a fixture checkout, for proofs that run the gate or its batcher there.

  The gate derives its execution identity over that inventory (TreeDigest.ps1 Get-GateIdentity), and an unknown
  identity refuses reuse, so a fixture plants every file it names. The set comes from its one owner,
  Get-GateCodeSet (hooks/_gate_code.py), never a list retyped in a proof. A file the fixture planted first (a stub
  both gates run) stays.
#>
. (Join-Path $PSScriptRoot '..\scripts\TreeDigest.ps1')

function Copy-GateCodeSet {
    param([Parameter(Mandatory)][string]$From, [Parameter(Mandatory)][string]$To)
    $src = (Resolve-Path -LiteralPath $From).Path
    foreach ($rel in @(Get-GateCodeSet -Root $src -Repo (Split-Path $src -Parent))) {
        $target = Join-Path $To $rel
        $source = Join-Path $src $rel
        if ((Test-Path -LiteralPath $target) -or -not (Test-Path -LiteralPath $source)) { continue }
        New-Item -ItemType Directory -Force -Path (Split-Path $target -Parent) | Out-Null
        Copy-Item -LiteralPath $source -Destination $target
    }
}
