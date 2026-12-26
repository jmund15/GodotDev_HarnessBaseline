"""Proof: regression_gate.ps1 refuses a missing repo, prints the route for an existing one, and launches its held
children holding no machine lane of its own

Drives the tool through `pwsh -NoProfile` on planted input under its own temp root: one failure outcome
(a deny or a non-zero exit) and one success outcome. The lane case runs the gate's real `Invoke-GatePool` against a
planted one-lane pool with the real RuntimeSlots.ps1 and the real broker; its run pool is stubbed by a held child's
lane take, so nothing launches Godot, dotnet or a test run.
"""
import os

from _pwsh_drive import check, drive, pwsh, run_proof

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TOOL = os.path.join(REPO, ".claude", "scripts", "regression_gate.ps1")
SLOTS = os.path.join(REPO, ".claude", "scripts", "RuntimeSlots.ps1")

# The gate's coordinator holds its checkout, then its pool launches a held child that takes a lane. With one lane in
# the pool, a coordinator that kept its own lane would leave the child waiting until its lock-wait expired; a
# whole-machine take queued between them waits on the coordinator's lane while the child waits behind it.
LANE_BODY = r"""
$gate = [System.Management.Automation.Language.Parser]::ParseFile('{tool}', [ref]$null, [ref]$null)
$fn = @($gate.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-GatePool' }}, $true))
if ($fn.Count -ne 1) {{ 'NO-POOL-FUNCTION'; exit 3 }}
. ([scriptblock]::Create($fn[0].Extent.Text))
$pool = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path (Split-Path '{tool}') 'RunPool.ps1'), [ref]$null, [ref]$null)
$held = @($pool.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-HeldPool' }}, $true))
if ($held.Count -ne 1) {{ 'NO-HELD-POOL-FUNCTION'; exit 3 }}
. ([scriptblock]::Create($held[0].Extent.Text))
function Emit {{ param([string] $Text) }}
function Get-RunPoolWidth {{ [pscustomobject]@{{ Count = 1; Source = 'proof' }} }}
function Get-RunDirGodot {{ param([string] $RunDir) }}
function Assert-UnitsAdmitted {{ param($Results) }}
function Invoke-RunPool {{
    param($Units, $ResultsRoot, $Launch, $OnPoll)
    $c = Enter-RunLocks -Repo $repo -Label 'held child' -HeldCheckout -RecompilePass -RecordDir $rec -TimeoutMs 4000
    $script:child = "$($c.Acquired):$($c.Blocker)"
    Exit-RunLocks $c
    @()
}}
$repo = '{repo}'
$rec = '{rec}'
$script:RunDir = '{rec}'
$script:HeldLease = Enter-HeldCheckout -Repo $repo -Label 'gate proof' -TimeoutMs 8000 -CheckoutLockName 'gate-lane-{pid}-ck' -RecordDir $rec
"coordinator=$($script:HeldLease.Acquired):$($script:HeldLease.Blocker)"
if (-not $script:HeldLease.Acquired) {{ exit 4 }}
Set-CheckoutStamp -Repo $repo -Name built -RecordDir $rec
Invoke-GatePool -Units @(@{{ label = 'u'; timeoutMs = 1000 }}) -Phase 'proof'
"child=$script:child"
Exit-HeldCheckout -Lease $script:HeldLease
$after = Enter-RunLocks -Repo $repo -Label 'after' -CheckoutLockName 'gate-lane-{pid}-ck' -RecordDir $rec -TimeoutMs 4000
"after=$($after.Acquired):$($after.Blocker)"
Exit-RunLocks $after
"""


def coordinator_lane(tmp):
    rec = os.path.join(tmp, "lane-records")
    body = LANE_BODY.format(tool=TOOL.replace("'", "''"), repo=REPO.replace("'", "''"), rec=rec.replace("'", "''"),
                            pid=os.getpid())
    env = {"HARNESS_SLOT_DIR": os.path.join(tmp, "pool"), "HARNESS_MACHINE_SLOTS": "1", "HARNESS_SLOT_BUDGET": "",
           "HARNESS_MACHINE_ROOT": ""}
    rc, out, err = drive(body, tmp, SLOTS, env)
    check("the gate's coordinator takes its checkout and a lane in a free one-lane pool",
          "coordinator=True:" in out, f"rc={rc} {out!r} {err[-300:]!r}")
    check("a held child the gate's pool launches gets the pool's only lane",
          rc == 0 and "child=True:" in out, f"rc={rc} {out!r} {err[-300:]!r}")
    check("the checkout and the lane are free once the gate exits its held checkout",
          rc == 0 and "after=True:" in out, f"rc={rc} {out!r} {err[-300:]!r}")


# The gate builds the game, then the library's own project. `dotnet` is a stub that fails only the project it is told to.
BUILD_BODY = r"""
$gate = [System.Management.Automation.Language.Parser]::ParseFile('{tool}', [ref]$null, [ref]$null)
$fn = @($gate.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-GateBuild' }}, $true))
if ($fn.Count -ne 1) {{ 'NO-BUILD-FUNCTION'; exit 3 }}
. ([scriptblock]::Create($fn[0].Extent.Text))
function dotnet {{
    $global:LASTEXITCODE = if ($args[1] -like '*{failing}') {{ 1 }} else {{ 0 }}
}}
$build = Invoke-GateBuild -Repo '{repo}'
"code=$($build.Code)"
"""


def build_stage(tmp):
    repo = os.path.join(tmp, "game")
    os.makedirs(os.path.join(repo, "Jmodot"))
    open(os.path.join(repo, "Jmodot", "Jmodot.csproj"), "w").close()

    def code(failing, root=repo):
        body = BUILD_BODY.format(tool=TOOL.replace("'", "''"), repo=root.replace("'", "''"), failing=failing)
        rc, out, err = drive(body, tmp, None)
        return out.strip().splitlines()[-1] if out.strip() else f"rc={rc} {err[-300:]!r}"

    got = code("Jmodot.csproj")
    check("a library that does not compile alone fails the build", got == "code=1", got)
    got = code("never")
    check("a game and a library that compile pass the build", got == "code=0", got)
    plain = os.path.join(tmp, "plain")
    os.makedirs(plain)
    got = code("Jmodot.csproj", plain)
    check("a checkout with no library project builds only itself", got == "code=0", got)


def main(tmp):
    rc, _, _ = pwsh(["-File", TOOL, "-RouteOnly", "-IgnoreEditor", "-Repo", os.path.join(tmp, "missing")], tmp)
    check("a missing -Repo exits non-zero", rc != 0, f"rc={rc}")
    rc, out, err = pwsh(["-File", TOOL, "-RouteOnly", "-IgnoreEditor", "-Repo", tmp], tmp)
    route = out.strip().split("ROUTE=", 1)[-1].strip()
    check("-RouteOnly prints the checkout and exits 0",
          rc == 0 and "ROUTE=" in out and os.path.samefile(route, tmp), f"rc={rc} {out!r} {err!r}")
    coordinator_lane(tmp)
    build_stage(tmp)


if __name__ == "__main__":
    run_proof(main, "regression_gate-proof-")
