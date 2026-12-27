"""Which test runs start GdUnit4's editor pass, decided without Godot."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from _platform_skip import skip_proof

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / '.claude/scripts/RuntimeSlots.ps1'
SUITE = ROOT / '.claude/scripts/run_test_suite.ps1'


def fork_marker():
    """The runner fork marker the project's `*.pin.ps1` module declares; '' when it declares none."""
    code = (". '" + str(LIB).replace("'", "''") + "'; "
            "if (Get-Command Get-GdUnitForkMarker -ErrorAction SilentlyContinue) { Get-GdUnitForkMarker }")
    result = subprocess.run(['pwsh', '-NoProfile', '-Command', code], capture_output=True, text=True,
                            encoding='utf-8')
    if result.returncode != 0:
        print('FAIL standalone recompile proof: dot-sourcing RuntimeSlots.ps1 failed: ' + (result.stderr or result.stdout).strip()[-300:])
        print('1 failure(s)')
        sys.exit(1)
    return result.stdout.strip()


FORK = fork_marker()
if not FORK:
    # Every decision below turns on the project's skip-support pin, so without one this checkout carries
    # no subject for the proof.
    skip_proof(Path(__file__).name, 'the project declares no gdUnit4 fork pin')

SCRIPT = r'''
$ErrorActionPreference = 'Stop'
. $env:PROOF_LIB
$r = $env:PROOF_ROOT
function Need($ok, $name) {
    if (-not $ok) { throw "FAIL $name" }
    Write-Host "ok   $name"
}
function Pin($xml) { [IO.File]::WriteAllText((Join-Path $r '{{PROJECT_NAME}}.csproj'), $xml) }
function Line([hashtable] $How) { $d = Resolve-RunRecompile -Repo $r @How; "$($d.Skip) $($d.Line)" }
Pin "<Project><PackageReference Include='gdUnit4.api' Version='5.1.0-rc4@FORK@.2' /></Project>"
Need ((Line @{}) -ceq 'True RECOMPILE=SKIP reason=imported') 'a standalone run skips the pass: its import refreshed the same caches'
Need ((Line @{ Force = $true }) -ceq 'False RECOMPILE=RUN reason=forced') 'the force switch runs it'
Need ((Line @{ Held = $true; RecompilePass = $true }) -ceq 'False RECOMPILE=RUN reason=gate-sanity') 'the gate Sanity keeps its pass'
Need ((Line @{ Held = $true; Force = $true; HeldRecompiled = $true }) -ceq 'False RECOMPILE=RUN reason=forced') 'a forced held child runs it'
Need ((Line @{ Held = $true; HeldRecompiled = $true }) -ceq 'True RECOMPILE=SKIP reason=held-recompiled') 'a held child skips once its holder is stamped'
Need ((Line @{ Held = $true }) -ceq 'False RECOMPILE=RUN reason=held-recompiled') 'a held child with no recompiled record runs it'
foreach ($version in @('5.1.0-rc4@FORK@.1', '5.1.0-rc4@FORK@.2', '5.1.0-rc4@FORK@.12', '5.1.0', '5.1.0@FORK@.bad')) {
    Pin "<Project><PackageReference Include='gdUnit4.api' Version='$version' /></Project>"
    $expected = $version -in @('5.1.0-rc4@FORK@.2', '5.1.0-rc4@FORK@.12')
    Need ((Test-GdUnitRecompileSkipSupport -Repo $r) -eq $expected) "pin check: $version"
}
Pin '<Project />'
Need ((Line @{}) -ceq 'False RECOMPILE=RUN reason=pin-without-skip-support') 'a pin that cannot skip runs the pass'
Pin 'invalid XML'
Need (-not (Test-GdUnitRecompileSkipSupport -Repo $r)) 'an unreadable pin is unsupported'
Remove-Item (Join-Path $r '{{PROJECT_NAME}}.csproj')
Need (-not (Test-GdUnitRecompileSkipSupport -Repo $r)) 'an absent project is unsupported'
Write-Host 'RECOMPILE_PROOF=PASS'
'''

with tempfile.TemporaryDirectory(prefix='standalone_recompile_') as temp:
    script = Path(temp) / 'proof.ps1'
    script.write_text(SCRIPT.replace('@FORK@', FORK), encoding='utf-8', newline='\n')
    env = dict(os.environ, PROOF_LIB=str(LIB), PROOF_SUITE=str(SUITE), PROOF_ROOT=temp)
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(script)], env=env,
                            capture_output=True, text=True)
    print(result.stdout, end='')
    if result.returncode or 'RECOMPILE_PROOF=PASS' not in result.stdout:
        print('FAIL standalone recompile proof: ' + result.stderr[:1600])
        sys.exit(1)
print('0 failure(s)')
