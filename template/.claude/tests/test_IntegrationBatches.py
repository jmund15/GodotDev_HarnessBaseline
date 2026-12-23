"""Proof: IntegrationBatches.ps1 falls back on malformed adaptation.json and reads a valid key

Drives the tool through `pwsh -NoProfile` on planted input under its own temp root: one failure outcome
(a deny or a non-zero exit) and one success outcome. Nothing launches Godot, dotnet or a test run.
Every case shares one pwsh (`Cases`, a runspace each).
"""
import os

from _pwsh_drive import Cases, check, run_proof

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TOOL = os.path.join(REPO, ".claude", "scripts", "IntegrationBatches.ps1")


def main(tmp):
    batch = Cases()
    body = "$v = Get-AdaptationValue -Repo $env:ADAPT_REPO -Key k -Default dflt; \"value=$v\"; if ($v -eq 'dflt') { exit 3 }"
    for name, text in (("bad", "{bad"), ("good", '{"k": "val"}')):
        cfg = os.path.join(tmp, name, ".claude", "skills", "project_subsystems")
        os.makedirs(cfg)
        with open(os.path.join(cfg, "adaptation.json"), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def malformed(rc, out, err):
        check("malformed json yields the default and names the file", rc == 3 and "value=dflt" in out and "unparseable" in err, f"rc={rc} {out!r} {err!r}")
    batch.add(body, malformed, {"ADAPT_REPO": os.path.join(tmp, "bad")})
    batch.add(body, lambda rc, out, _: check("a valid string key is returned", rc == 0 and "value=val" in out, f"rc={rc} {out!r}"),
              {"ADAPT_REPO": os.path.join(tmp, "good")})
    reader_and_mode(tmp, batch)
    silence_budget_cases(tmp, batch)
    plan_cases(tmp, batch)
    trx_cases(tmp, batch)
    measured_wall_cases(tmp, batch)
    wall_model_cases(tmp, batch)
    manifest_repair_cases(tmp, batch)
    batch.run(tmp, TOOL)


TAGGED_FILE = """namespace Sample.Game.Tests.Integration.Visual;

using GdUnit4;

[TestSuite, RequireGodotRuntime]
[RequiresRenderer]
public partial class TaggedFileScopedTests
{
}
"""
TAGGED_BLOCK = """using GdUnit4;
namespace Sample.Game.Tests.Integration.Playtest
{
    [TestSuite]
    [RequiresRenderer]
    public partial class TaggedBlockTests
    {
    }
}
"""
TAGGED_COMBINED = """namespace Sample.Game.Tests.Integration.Visual;
[TestSuite, RequiresRendererAttribute, RequireGodotRuntime] public sealed class TaggedCombinedTests { }
"""
PLAIN = """namespace Sample.Game.Tests.Integration.Visual;
[TestSuite]
public partial class PlainTests { }
"""
COMMENTED = """namespace Sample.Game.Tests.Integration.Visual;
// [RequiresRenderer]
/* [RequiresRenderer] */
/// <summary>Needs [RequiresRenderer] one day.</summary>
[TestSuite]
public partial class CommentedTests { }
"""
STRINGY = """namespace Sample.Game.Tests.Integration.Visual;
[TestSuite]
public partial class StringTests
{
    private const string Doc = "[RequiresRenderer] // not a tag";
    private const string Verbatim = @"[RequiresRenderer]
public class FakeTests";
}
"""
FQN = "Sample.Game.Tests.Integration."
TAGGED = [FQN + "Visual.TaggedFileScopedTests", FQN + "Playtest.TaggedBlockTests", FQN + "Visual.TaggedCombinedTests"]


def plant_repo(tmp, name="repo"):
    repo = os.path.join(tmp, name)
    for rel, body in (("Visual/TaggedFileScopedTests.cs", TAGGED_FILE), ("Playtest/TaggedBlockTests.cs", TAGGED_BLOCK),
                      ("Visual/TaggedCombinedTests.cs", TAGGED_COMBINED), ("Visual/PlainTests.cs", PLAIN),
                      ("Visual/CommentedTests.cs", COMMENTED), ("Visual/StringTests.cs", STRINGY)):
        path = os.path.join(repo, "Tests", "Integration", *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
    return repo


def mode_body(repo, filter_text, windowed=False):
    return (f"$m = Resolve-RunMode -Repo '{repo}' -Filter '{filter_text}'" + (" -Windowed" if windowed else "") +
            "; \"mode=$($m.mode) skipped=$(@($m.skipped) -join ',')\"")


def reader_and_mode(tmp, batch):
    repo = plant_repo(tmp)

    def reader(rc, out, err):
        got = sorted(out.strip().split(",")) if out.strip() else []
        check("the reader returns exactly the tagged classes, namespaced from file-scoped and block declarations",
              rc == 0 and got == sorted(TAGGED), f"rc={rc} {out!r} {err!r}")
        check("the reader ignores an attribute in a comment, a doc comment or a string", bool(out.strip()) and not any(c in out for c in ("CommentedTests", "StringTests", "FakeTests", "PlainTests")), out)
    batch.add(f"@(Get-RendererTaggedClasses -Repo '{repo}') -join ','", reader)

    def mode_case(label, filter_text, want, windowed=False):
        batch.add(mode_body(repo, filter_text, windowed), lambda rc, out, _: check(label, out.strip() == want, f"rc={rc} {out!r}"))
    v = FQN + "Visual."
    mode_case("a filter selecting only tagged classes runs windowed", "FullyQualifiedName~Tests.Integration.Visual.TaggedFileScopedTests", "mode=windowed skipped=")
    mode_case("a filter selecting an untagged class runs headless", "FullyQualifiedName~Tests.Integration.Visual.PlainTests", "mode=headless skipped=")
    mode_case("a mixed filter runs headless and names the tagged class it will not render",
              "(FullyQualifiedName~Tests.Integration.Visual.TaggedFileScopedTests|FullyQualifiedName~Tests.Integration.Visual.PlainTests)",
              f"mode=headless skipped={v}TaggedFileScopedTests")
    mode_case("a bare term is vstest's FullyQualifiedName~ shorthand: a bare tagged class runs windowed", "TaggedFileScopedTests", "mode=windowed skipped=")
    mode_case("a bare untagged class runs headless", "PlainTests", "mode=headless skipped=")
    mode_case("a bare mixed filter names the tagged class it will not render", "TaggedFileScopedTests|PlainTests", f"mode=headless skipped={v}TaggedFileScopedTests")
    mode_case("-Windowed forces windowed", "FullyQualifiedName~Tests.Integration.Visual.PlainTests", "mode=windowed skipped=", windowed=True)
    mode_case("a filter selecting no class fails closed to headless", "FullyQualifiedName~Tests.Integration.Nothing.Here.", "mode=headless skipped=")
    mode_case("a filter on another property fails closed to headless", "TestCategory=Render", "mode=headless skipped=")
    mode_case("the Render unit's own filter (OR of tagged classes) runs windowed",
              "(" + "|".join(f"FullyQualifiedName~{t}." for t in TAGGED) + ")", "mode=windowed skipped=")
    mode_case("a segment filter that excludes every tagged class runs headless",
              "FullyQualifiedName~Tests.Integration.Visual.&" + "&".join(f"FullyQualifiedName!~{t}." for t in TAGGED), "mode=headless skipped=")
    mode_case("a bare term is vstest's FullyQualifiedName~ shorthand: a bare tagged class runs windowed", "TaggedFileScopedTests", "mode=windowed skipped=")
    mode_case("a bare untagged class runs headless", "PlainTests", "mode=headless skipped=")
    mode_case("a bare mixed filter names the tagged class it will not render", "TaggedFileScopedTests|PlainTests",
              f"mode=headless skipped={v}TaggedFileScopedTests")
    for windowed, want in ((False, "|--fixed-fps 60 --headless|"), (True, "|--fixed-fps 60 --audio-driver Dummy --disable-vsync|")):
        def engine_args(rc, out, _, windowed=windowed, want=want):
            check(f"a {'windowed' if windowed else 'headless'} run passes the engine {want.strip('|')}: no test run plays sound, every run steps at a fixed 60 fps, and no frame waits on the display",
                  out.strip() == want, f"rc={rc} {out!r}")
        batch.add(f"$m = Resolve-RunMode -Repo '{repo}' -Filter 'FullyQualifiedName~Tests.Integration.Visual.PlainTests'"
                  + (" -Windowed" if windowed else "") + "; \"|$($m.engineArgs)|\"", engine_args)


def plan_cases(tmp, batch):
    repo = plant_repo(tmp, "planrepo")
    tagged = ",".join(f"'{t}'" for t in TAGGED)
    body = (f"$man = Read-BatchManifest -Path '{os.path.join(tmp, 'none.json')}'\n"
            f"$plan = @(New-IntegrationPlan -Segments @('Visual','Playtest') -Manifest $man -TargetBatchSec 60 -MaxBatchTests 380 -RenderClasses @({tagged}))\n"
            "foreach ($p in $plan) { \"ROW $($p.label) $($p.filter)\" }\n"
            "foreach ($p in $plan) { \"WIN $($p.label) $([bool] $p.windowed)\" }\n"
            f"foreach ($p in $plan) {{ $m = Resolve-RunMode -Repo '{repo}' -Filter $p.filter; \"MODE $($p.label) $($m.mode)\" }}\n")

    def planned(rc, out, err):
        rows = [l.split(" ", 2) for l in out.splitlines() if l.startswith("ROW ")]
        windowed = {l.split(" ")[1]: l.split(" ")[2] for l in out.splitlines() if l.startswith("WIN ")}
        check("the planner marks the Render unit windowed and every batch headless",
              windowed.get("Render") == "True" and all(v == "False" for k, v in windowed.items() if k != "Render") and len(windowed) >= 2,
              f"rc={rc} {out!r}")
        modes = {l.split(" ")[1]: l.split(" ")[2] for l in out.splitlines() if l.startswith("MODE ")}
        render = [r for r in rows if r[1] == "Render"]
        others = [r for r in rows if r[1] != "Render"]
        check("the plan holds exactly one Render row beside the segment batches", rc == 0 and len(render) == 1 and len(others) >= 1, f"rc={rc} {out!r} {err!r}")
        check("with no -Quarantine no row's filter ends in a dangling operator, which vstest rejects",
              bool(rows) and not any(r[2].rstrip().endswith("&") for r in rows), out)
        check("every segment batch excludes every tagged class",
              bool(others) and all(f"&FullyQualifiedName!~{t}." in r[2] for r in others for t in TAGGED), out)
        check("the Render row selects every tagged class and excludes none",
              bool(render) and all(f"FullyQualifiedName~{t}." in render[0][2] for t in TAGGED) and "!~" not in render[0][2], out)
        check("through the runner's own mode choice the Render row is windowed and every batch headless",
              modes.get("Render") == "windowed" and all(v == "headless" for k, v in modes.items() if k != "Render") and len(modes) == len(rows), f"{modes} {err!r}")
    batch.add(body, planned)
    body2 = (f"$man = Read-BatchManifest -Path '{os.path.join(tmp, 'none.json')}'\n"
             "$plan = @(New-IntegrationPlan -Segments @('Visual') -Manifest $man -TargetBatchSec 60 -MaxBatchTests 380)\n"
             "\"labels=$(($plan | ForEach-Object label) -join ',')\"")
    batch.add(body2, lambda rc, out, _: check("with no tagged class the plan has no Render row", out.strip() == "labels=Integration_B1", f"rc={rc} {out!r}"))


def trx_cases(tmp, batch):
    trx = os.path.join(tmp, "render.trx")
    with open(trx, "w", encoding="utf-8", newline="\n") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>'
                '<UnitTestResult testName="Sample.Game.Tests.Integration.Visual.TaggedFileScopedTests.A" duration="00:00:02"/>'
                '<UnitTestResult testName="Sample.Game.Tests.Integration.Playtest.TaggedBlockTests.B" duration="00:00:03"/>'
                '</Results></TestRun>')
    body = (f"$plan = @([pscustomobject]@{{ label = 'Render'; segs = @('Render'); status = 'GREEN'; ran = $true; trx = '{trx}' }})\n"
            "$f = Get-FreshDurations -Plan $plan\n"
            "\"keys=$(($f.durations.Keys | Sort-Object) -join ',') tests=$($f.durations['Render'].tests) sec=$($f.durations['Render'].seconds) complete=$($f.complete)\"")
    batch.add(body, lambda rc, out, err: check("the Render row's measured durations are keyed Render, never the Visual or Playtest batches' keys",
                                               out.strip() == "keys=Render tests=2 sec=5 complete=True", f"rc={rc} {out!r} {err!r}"))
    man = os.path.join(tmp, "m.json")
    body = (f"$fresh = [pscustomobject]@{{ durations = @{{ Render = [pscustomobject]@{{ seconds = 5.0; tests = 2 }} }}; complete = $true; why = '' }}\n"
            f"$plan = @([pscustomobject]@{{ label = 'Render'; segs = @('Render'); status = 'GREEN'; workWall = 6.0 }})\n"
            f"[void](Save-BatchManifest -Path '{man}' -Plan $plan -Counters @{{ Render = 0 }} -Fresh $fresh -AllSegments @('Visual'))\n"
            f"$m = Read-BatchManifest -Path '{man}'; \"units=$(($m.seconds.Keys) -join ',') wall=$($m.batchWall['Render'])\"")
    batch.add(body, lambda rc, out, err: check("the manifest keeps the Render unit though it is not a Tests/Integration segment",
                                               out.strip() == "units=Render wall=6", f"rc={rc} {out!r} {err!r}"))
    # Cut from `Integration_B3.trx` of gate run 20261128-123759-46792, trimmed to the two rows that decide the shape
    # and scrubbed of the run's user, host and project terms: the case path stays (the gate's regex reads the
    # segment from it), and the class name and scene argument are generic fixture data the parser ignores.
    # vstest leaves `duration` off a row it timed nothing for, and the gate parses a TRX under Set-StrictMode,
    # where a missing attribute dereference throws instead of reading $null.
    missing = os.path.join(tmp, "missing-duration.trx")
    with open(missing, "w", encoding="utf-8", newline="\n") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n'
                '<TestRun name="test 2026-11-28 12:41:55" xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">\n'
                '  <Times creation="2026-11-28T12:41:55.0937133-06:00" start="2026-11-28T12:41:37.3716648-06:00" finish="2026-11-28T12:42:35.2406642-06:00" />\n'
                '  <Results>\n'
                '    <UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.Visual.FixtureTests.A:3'
                ' (&quot;res://Fixtures/first,tscn&quot;)"'
                ' computerName="test" duration="00:00:00.0110000" startTime="2026-11-28T12:42:31.4996815-06:00"'
                ' endTime="2026-11-28T12:42:31.4997762-06:00" outcome="Passed" />\n'
                '    <UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.Visual.FixtureTests.B:5'
                ' (&quot;res://Fixtures/second,tscn&quot;)"'
                ' computerName="test" startTime="2026-11-28T12:42:03.8640850-06:00" endTime="2026-11-28T12:42:03.8641959-06:00"'
                ' outcome="Passed" />\n'
                '  </Results>\n'
                '</TestRun>\n')
    body = (f"$plan = @([pscustomobject]@{{ label = 'Integration_B1'; segs = @('Visual'); status = 'GREEN'; ran = $true; trx = '{missing}' }})\n"
            "Set-StrictMode -Version Latest\n"
            "$f = Get-FreshDurations -Plan $plan\n"
            "\"keys=$(($f.durations.Keys | Sort-Object) -join ',') tests=$($f.durations['Visual'].tests) sec=$($f.durations['Visual'].seconds) complete=$($f.complete)\"")
    batch.add(body, lambda rc, out, err: check(
        "a TRX row with no duration parses under the gate's StrictMode, as the engine writes it",
        out.strip() == "keys=Visual tests=2 sec=0.011 complete=True", f"rc={rc} {out!r} {err!r}"))


BURST = """namespace Sample.Game.Tests.Stress.Trail;
using GdUnit4;
[TestSuite]
[RequireGodotRuntime]
public partial class BurstTests
{
    [TestCase(Timeout = 300000)]
    public async Task Nominal() { }

    [TestCase(Timeout = 120000)]
    [TestCase(Timeout = 180000)]
    public async Task Extreme() { }

    // [TestCase(Timeout = 900000)]
    public void Commented() { }

    private const string Doc = "[TestCase(Timeout = 900000)]";

    [TestCase(Timeout = 2000), RequireGodotRuntime]
    public void Quick() { }
}
"""
UNTIMED = """namespace Sample.Game.Tests.Stress.Trail;
[TestSuite]
public partial class UntimedTests
{
    [TestCase]
    public void Plain() { }
}
"""


def silence_budget_cases(tmp, batch):
    repo = os.path.join(tmp, "budgetrepo")
    for name, body in (("BurstTests.cs", BURST), ("UntimedTests.cs", UNTIMED)):
        path = os.path.join(repo, "Tests", "Stress", "Trail", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)

    def budget(label, filter_text, want):
        batch.add(f"[int64] (Get-FilterSilenceBudgetMs -Repo '{repo}' -Filter '{filter_text}')",
                  lambda rc, out, err: check(label, out.strip() == want, f"rc={rc} {out!r} {err!r}"))

    ns = "FullyQualifiedName~Tests.Stress.Trail."
    budget("a class filter's silence budget is the longest declared case timeout of the class, ignoring a commented or quoted one",
           ns + "BurstTests", "300000")
    budget("a method filter's budget is that method's longest timeout, so the slow neighbour does not widen it", ns + "BurstTests.Extreme", "180000")
    budget("a class declaring no timeout owes no silence budget", ns + "UntimedTests", "0")
    budget("a mixed selection takes the longest budget among the selected methods only", f"({ns}BurstTests.Quick|{ns}UntimedTests)", "2000")
    budget("a filter outside the readable grammar owes no budget: the stall bound stays at its base", "TestCategory=Stress", "0")
    budget("a filter selecting no timed class owes no budget", "FullyQualifiedName~Tests.Nothing.Here.", "0")


def measured_wall_cases(tmp, batch):
    """The manifest's measured walls: what one unparseable TRX costs the run, and that a batch's wall follows the
    segments it measured rather than the transient B-number that packed them."""
    units = os.path.join(tmp, "walls.json")
    with open(units, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 3,
                          "units": {"A": {"seconds": 10.0, "tests": 20}, "B": {"seconds": 10.0, "tests": 20}},
                          "batch_wall": {"A+B": {"wall": 40.0, "consecutive_failures": 0}}}))
    body = (f"$man = Read-BatchManifest -Path '{units}'\n"
            "$plan = @(New-IntegrationPlan -Segments @('A','B') -Manifest $man -TargetBatchSec 30 -MaxBatchTests 380)\n"
            "\"batches=$($plan.Count) plan=$(($plan | ForEach-Object { ($_.segs -join '+') }) -join ';') exp=$(($plan | ForEach-Object expectedSec) -join ',')\"")
    batch.add(body, lambda rc, out, _: check(
        "a batch whose measured wall is twice its test time re-packs to the target wall",
        rc == 0 and out.strip().startswith("batches=2 "), f"rc={rc} {out!r}"))
    body2 = ("$m = [pscustomobject]@{ batchWall = @{}; counters = @{} }\n"
             "$m.batchWall['A+B'] = 40.0\n"
             "\"same=$((Get-BatchReservationMs -Key (Get-BatchKey -Segs @('B','A')) -ExpectedSec 20 -BatchWall $m.batchWall)) \" +\n"
             "\"other=$((Get-BatchReservationMs -Key (Get-BatchKey -Segs @('A')) -ExpectedSec 20 -BatchWall $m.batchWall)) \" +\n"
             "\"unkeyed=$((Get-BatchReservationMs -Key (Get-BatchKey -Segs @()) -ExpectedSec 20 -BatchWall $m.batchWall))\"")
    batch.add(body2, lambda rc, out, _: check(
        "a wall is the reservation of the segments it measured and of no other set",
        out.strip() == "same=40000 other=20000 unkeyed=20000", f"rc={rc} {out!r}"))

    man = os.path.join(tmp, "fresh.json")
    with open(man, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 3, "units": {},
                          "batch_wall": {"Integration_B7": {"wall": 99.0, "consecutive_failures": 0}}}))
    good = os.path.join(tmp, "good.trx")
    with open(good, "w", encoding="utf-8", newline="\n") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>'
                '<UnitTestResult testName="{{PROJECT_NAME}}.Tests.Integration.A.One" duration="00:00:04"/></Results></TestRun>')
    bad = os.path.join(tmp, "bad.trx")
    with open(bad, "w", encoding="utf-8", newline="\n") as f:
        f.write("<TestRun><Results><UnitTest")
    by_trx = os.path.join(tmp, "by-trx.json")
    with open(by_trx, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"A": good, "B": bad}))
    body3 = (f"$p = Get-Content -LiteralPath '{by_trx}' -Raw | ConvertFrom-Json\n"
             f"$plan = @([pscustomobject]@{{ label = 'Integration_B1'; segs = @('A'); filter = 'f'; status = 'GREEN'; ran = $true; workWall = 12.0; trx = $p.A }},\n"
             f"            [pscustomobject]@{{ label = 'Integration_B2'; segs = @('B'); filter = 'f'; status = 'GREEN'; ran = $true; workWall = 7.0; trx = $p.B }})\n"
             "$f = Get-FreshDurations -Plan $plan\n"
             f"$line = Save-BatchManifest -Path '{man}' -Plan $plan -Counters @{{}} -Fresh $f -AllSegments @('A','B')\n"
             "\"line=$line\"\n"
             f"$w = Get-Content -LiteralPath '{man}' -Raw | ConvertFrom-Json\n"
             "\"units=$(($w.units.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ',') walls=$(($w.batch_wall.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ',') wallA=$($w.batch_wall.A.wall) wallB=$($w.batch_wall.B.wall)\"")

    def partial(rc, out, err):
        check("one unparseable green TRX keeps the other batches' units and every green batch's wall, and a wall filed under a retired batch number is dropped",
              "line=MANIFEST_UPDATED" in out and "units=A " in out and "walls=A,B" in out and "wallA=12" in out and "wallB=7" in out,
              f"rc={rc} {out!r} {err!r}")
        check("the unparsed batch is named in the partial list", "partial=Integration_B2:trx-unparsed" in out, f"{out!r}")
    batch.add(body3, partial)


def wall_model_cases(tmp, batch):
    """The wall model: a batch's wall is one boot plus its segments' test seconds, so boot is charged once per batch,
    a tiny batch cannot inflate its segments, a repack keeps each unrun segment's newest wall, and a segment's HANG
    count follows the segment across repacks."""
    units = {"S": {"seconds": 0.24, "tests": 1}, "T": {"seconds": 20.0, "tests": 40}}
    boot = os.path.join(tmp, "boot.json")
    with open(boot, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4, "units": units,
                          "batch_wall": {"S": {"wall": 16.3, "testSec": 0.24, "mode": "headless", "at": "2026-01-01T00:00:00Z"}},
                          "failure_counters": {}}))
    body = (f"$man = Read-BatchManifest -Path '{boot}'\n"
            "$plan = @(New-IntegrationPlan -Segments @('S','T') -Manifest $man -TargetBatchSec 25 -MaxBatchTests 380)\n"
            "\"batches=$($plan.Count) seq=$(($plan | ForEach-Object { ($_.segs -join '+') }) -join ';')\"")
    batch.add(body, lambda rc, out, err: check(
        "a batch pays its measured boot once, so a tiny covered segment is not packed beside a 20 s one under a 25 s wall",
        out.strip() == "batches=2 seq=T;S", f"rc={rc} {out!r} {err!r}"))

    tiny = {f"S{i}": {"seconds": 0.24, "tests": 1} for i in range(5)}
    tinyKey = "+".join(sorted(tiny))
    small = os.path.join(tmp, "small.json")
    with open(small, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4, "units": tiny,
                          "batch_wall": {tinyKey: {"wall": 17.3, "testSec": 1.2, "mode": "headless", "at": "2026-01-01T00:00:00Z"},
                                         "Render": {"wall": 49.7, "testSec": 39.9, "mode": "windowed", "at": "2026-01-01T00:00:00Z"}},
                          "failure_counters": {}}))
    body = (f"$man = Read-BatchManifest -Path '{small}'\n"
            "$model = Get-BatchWallModel -Manifest $man\n"
            "\"factor=$($model.factor['S0']) boot=$([math]::Round($model.boot['headless'], 1)) windowed=$([math]::Round($model.boot['windowed'], 1))\"")
    batch.add(body, lambda rc, out, err: check(
        "a tiny batch's boot is not spread onto its segments: the boot is fitted and the segments keep the test-time model",
        out.strip() == "factor=1 boot=16.1 windowed=9.8", f"rc={rc} {out!r} {err!r}"))

    repack = os.path.join(tmp, "repack.json")
    with open(repack, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4, "units": units,
                          "batch_wall": {"A+B": {"wall": 30.0, "testSec": 20.0, "mode": "headless", "at": "2026-01-01T00:00:00Z"},
                                         "B+C": {"wall": 40.0, "testSec": 20.0, "mode": "headless", "at": "2026-01-02T00:00:00Z"}},
                          "failure_counters": {}}))
    body = (f"$plan = @([pscustomobject]@{{ label = 'Integration_B1'; segs = @('A'); filter = 'f'; status = 'GREEN'; ran = $true; workWall = 12.0; expectedSec = 10.0 }})\n"
            f"[void](Save-BatchManifest -Path '{repack}' -Plan $plan -Counters @{{}} -AllSegments @('A','B','C'))\n"
            f"$w = Read-BatchManifest -Path '{repack}'\n"
            "\"walls=$(($w.batchWall.Keys | Sort-Object) -join ',') wallA=$($w.batchWall['A'])\"")
    batch.add(body, lambda rc, out, err: check(
        "a repack keeps this run's membership and each unrun segment's newest wall, and drops the superseded one",
        out.strip() == "walls=A,B+C wallA=12", f"rc={rc} {out!r} {err!r}"))

    legacy = os.path.join(tmp, "legacy-wall.json")
    with open(legacy, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 3, "units": units,
                          "batch_wall": {"Integration_B7": {"wall": 99.0, "consecutive_failures": 0}}}))
    body = (f"$man = Read-BatchManifest -Path '{legacy}'\n"
            "$model = Get-BatchWallModel -Manifest $man\n"
            "\"boot=$($model.boot['headless']) factors=$($model.factor.Count)\"")
    batch.add(body, lambda rc, out, err: check(
        "a wall filed under a retired batch number names no unit, so it fits no boot and no factor",
        out.strip() == "boot=0 factors=0", f"rc={rc} {out!r} {err!r}"))

    counters = os.path.join(tmp, "counters.json")
    with open(counters, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4, "units": units, "batch_wall": {}, "failure_counters": {"A": 2, "B": 2}}))
    body = (f"$man = Read-BatchManifest -Path '{counters}'\n"
            "$plan = @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A','C'); status = 'HANG'; passed = -1; failed = -1 })\n"
            "$c = Get-UpdatedCounters -Plan $plan -Counters $man.counters\n"
            "\"A=$($c['A']) B=$($c['B']) C=$($c['C'])\"")
    batch.add(body, lambda rc, out, err: check(
        "a repack that moves a segment keeps its HANG count, and an unrun segment keeps its own",
        out.strip() == "A=3 B=2 C=1", f"rc={rc} {out!r} {err!r}"))

    # F8: only a completed verdict (GREEN or RED) clears a hang count. LOCKED and an incomplete result carry no
    # evidence, so their segments keep the count: hang, lock, hang reaches two, not one.
    seq = os.path.join(tmp, "counter-seq.json")
    with open(seq, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4, "units": units, "batch_wall": {}, "failure_counters": {}}))
    body = (f"$man = Read-BatchManifest -Path '{seq}'\n"
            "$c = $man.counters\n"
            "foreach ($st in @('HANG', 'LOCKED', 'HANG')) {\n"
            "  $c = Get-UpdatedCounters -Plan @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = $st }) -Counters $c\n"
            "}\n"
            "\"after-hang-lock-hang=$($c['A'])\"\n"
            "foreach ($st in @('NO_TRX', 'SILENT_SKIP')) {\n"
            "  $c = Get-UpdatedCounters -Plan @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = $st }) -Counters $c\n"
            "}\n"
            "\"after-no-trx-silent=$($c['A'])\"\n"
            "foreach ($st in @('GREEN', 'RED')) {\n"
            "  $c = Get-UpdatedCounters -Plan @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = $st }) -Counters $c\n"
            "  \"after-$st=$($c['A'])\"\n"
            "}")
    batch.add(body, lambda rc, out, err: check(
        "a completed verdict resets the hang count, HANG and SILENT_SKIP increment it, and LOCKED or an incomplete result leaves it unchanged",
        out.strip().splitlines() == ["after-hang-lock-hang=2", "after-no-trx-silent=3", "after-GREEN=0", "after-RED=0"],
        f"rc={rc} {out!r} {err!r}"))

    # F7/F13/F20: the factor comes from the NEWEST wall that held the segment. A repack leaves A in the older
    # A+B wall and the newer A-only wall; an ascending walk keeps the older one and prices A from the stale batch.
    newest = os.path.join(tmp, "newest.json")
    with open(newest, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4, "units": {"A": {"seconds": 10.0, "tests": 10}, "B": {"seconds": 10.0, "tests": 10}},
                          "batch_wall": {"A+B": {"wall": 30.0, "testSec": 20.0, "mode": "headless", "at": "2026-01-01T00:00:00Z"},
                                         "A": {"wall": 15.0, "testSec": 10.0, "mode": "headless", "at": "2026-01-02T00:00:00Z"}},
                          "failure_counters": {}}))
    body = (f"$man = Read-BatchManifest -Path '{newest}'\n"
            "$model = Get-BatchWallModel -Manifest $man\n"
            "\"A=$([math]::Round($model.factor['A'], 3)) B=$([math]::Round($model.factor['B'], 3))\"")
    batch.add(body, lambda rc, out, err: check(
        "a segment takes the newest wall that held it, while a segment only the older batch held keeps that wall",
        out.strip() == "A=1 B=1.125", f"rc={rc} {out!r} {err!r}"))

    # F7/F20: a converted schema-3 row carries no `at`, so it can never outrank a measured row for a shared segment.
    legacy_first = os.path.join(tmp, "legacy-first.json")
    with open(legacy_first, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4,
                          "units": {"A": {"seconds": 5.0, "tests": 5}, "B": {"seconds": 5.0, "tests": 5}, "C": {"seconds": 5.0, "tests": 5}},
                          "batch_wall": {"A+B": {"wall": 50.0, "testSec": 10.0, "mode": "headless", "at": ""},
                                         "A+C": {"wall": 20.0, "testSec": 10.0, "mode": "headless", "at": "2026-01-02T00:00:00Z"}},
                          "failure_counters": {}}))
    body = (f"$man = Read-BatchManifest -Path '{legacy_first}'\n"
            "$model = Get-BatchWallModel -Manifest $man\n"
            "\"A=$([math]::Round($model.factor['A'], 3)) B=$([math]::Round($model.factor['B'], 3)) C=$([math]::Round($model.factor['C'], 3))\"")
    batch.add(body, lambda rc, out, err: check(
        "a converted row with an empty stamp never outranks a measured wall for a segment both held",
        out.strip() == "A=1 B=2.5 C=1", f"rc={rc} {out!r} {err!r}"))


ISO = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"


def manifest_repair_cases(tmp, batch):
    """A re-save keeps ISO stamps as ISO bytes and keeps the Render unit while renderer-tagged classes exist,
    even when the run's plan carries no Render row (a scoped run)."""
    stamps = os.path.join(tmp, "stamps.json")
    with open(stamps, "w", encoding="utf-8", newline="\n") as f:
        f.write(jsondump({"schema_version": 4,
                          "units": {"A": {"seconds": 10.0, "tests": 20}, "B": {"seconds": 10.0, "tests": 20}},
                          "batch_wall": {
                              "A": {"wall": 15.0, "testSec": 10.0, "mode": "headless", "at": "2026-12-17T20:17:21Z"},
                              "B": {"wall": 12.0, "testSec": 10.0, "mode": "headless", "at": "2026-01-01T00:00:00Z"}},
                          "failure_counters": {}}))
    body = ("$plan = @([pscustomobject]@{ label = 'Integration_B1'; segs = @('A'); status = 'GREEN'; ran = $true; "
            "workWall = 14.0; expectedSec = 10.0 })\n"
            f"[void](Save-BatchManifest -Path '{stamps}' -Plan $plan -Counters @{{}} -AllSegments @('A','B'))\n"
            f"$raw = Get-Content -LiteralPath '{stamps}' -Raw\n"
            "$atA = [regex]::Match($raw, '\"A\":\\s*\\{[^}]*\"at\":\\s*\"([^\"]*)\"').Groups[1].Value\n"
            "$atB = [regex]::Match($raw, '\"B\":\\s*\\{[^}]*\"at\":\\s*\"([^\"]*)\"').Groups[1].Value\n"
            "\"untouched=$atB touched=$atA\"")

    def stamps_kept(rc, out, err):
        fields = dict(p.split("=", 1) for p in out.strip().split() if "=" in p)
        check("an ISO stamp a re-save did not touch stays the same ISO string",
              rc == 0 and fields.get("untouched") == "2026-01-01T00:00:00Z", f"rc={rc} {out!r} {err!r}")
        import re
        check("a stamp the re-save wrote is ISO 8601 UTC",
              bool(re.match(ISO, fields.get("touched", ""))), f"rc={rc} {out!r} {err!r}")
    batch.add(body, stamps_kept)

    def render_fixture(name, cs_body):
        repo = os.path.join(tmp, name)
        path = os.path.join(repo, "Tests", "Integration", "Visual", "SampleTests.cs")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(cs_body)
        # Outside any Tests folder: the save keeps Render from the renderer list its caller passes, never its path.
        man = os.path.join(repo, "integration_batch_durations.json")
        with open(man, "w", encoding="utf-8", newline="\n") as f:
            f.write(jsondump({"schema_version": 4,
                              "units": {"Visual": {"seconds": 10.0, "tests": 20}, "Render": {"seconds": 2.3, "tests": 36}},
                              "batch_wall": {
                                  "Visual": {"wall": 15.0, "testSec": 10.0, "mode": "headless", "at": "2026-12-17T20:17:21Z"},
                                  "Render": {"wall": 18.6, "testSec": 48.2, "mode": "windowed", "at": "2026-12-17T20:17:21Z"}},
                              "failure_counters": {"Visual": 0, "Render": 1}}))
        return repo, man

    tagged_repo, tagged_man = render_fixture(
        "taggedrepo", "[TestSuite]\n[RequiresRenderer]\npublic class TaggedTests { }\n")
    body = ("$plan = @([pscustomobject]@{ label = 'Integration_B1'; segs = @('Visual'); status = 'GREEN'; ran = $true; "
            "workWall = 14.0; expectedSec = 10.0 })\n"
            f"[void](Save-BatchManifest -Path '{tagged_man}' -Plan $plan -Counters @{{ Visual = 0; Render = 1 }} "
            f"-AllSegments @('Visual') -RendererClasses @('{{PROJECT_NAME}}.Tests.Integration.Visual.TaggedTests'))\n"
            f"$raw = Get-Content -LiteralPath '{tagged_man}' -Raw\n"
            "$w = $raw | ConvertFrom-Json\n"
            "$rAt = [regex]::Match($raw, '\"Render\":\\s*\\{[^}]*\"at\":\\s*\"([^\"]*)\"').Groups[1].Value\n"
            "\"units=$(($w.units.PSObject.Properties.Name | Sort-Object) -join ',') \" +\n"
            "\"walls=$(($w.batch_wall.PSObject.Properties.Name | Sort-Object) -join ',') \" +\n"
            "\"renderWall=$($w.batch_wall.Render.wall) renderMode=$($w.batch_wall.Render.mode) \" +\n"
            "\"renderCount=$($w.failure_counters.Render) at=$rAt\"")

    def render_kept(rc, out, err):
        check("a save from a plan without a Render row keeps the Render unit, wall and counter while renderer-tagged classes exist",
              rc == 0 and "units=Render,Visual " in out and "walls=Render,Visual " in out
              and "renderWall=18.6 " in out and "renderMode=windowed " in out and "renderCount=1 " in out
              and "at=2026-12-17T20:17:21Z" in out, f"rc={rc} {out!r} {err!r}")
    batch.add(body, render_kept)

    plain_repo, plain_man = render_fixture(
        "plainrepo", "[TestSuite]\npublic class PlainTests { }\n")
    body = ("$plan = @([pscustomobject]@{ label = 'Integration_B1'; segs = @('Visual'); status = 'GREEN'; ran = $true; "
            "workWall = 14.0; expectedSec = 10.0 })\n"
            f"[void](Save-BatchManifest -Path '{plain_man}' -Plan $plan -Counters @{{ Visual = 0 }} "
            f"-AllSegments @('Visual') -RendererClasses @())\n"
            f"$w = Get-Content -LiteralPath '{plain_man}' -Raw | ConvertFrom-Json\n"
            "\"units=$(($w.units.PSObject.Properties.Name | Sort-Object) -join ',') \" +\n"
            "\"walls=$(($w.batch_wall.PSObject.Properties.Name | Sort-Object) -join ',')\"")
    batch.add(body, lambda rc, out, err: check(
        "with no renderer-tagged class the Render unit is stale and is dropped",
        rc == 0 and out.strip() == "units=Visual walls=Visual", f"rc={rc} {out!r} {err!r}"))

    noop = os.path.join(tmp, "noop.json")
    with open(noop, "w", encoding="utf-8", newline="\n") as f:
        f.write(json_pretty({"schema_version": 4,
                                   "units": {"A": {"seconds": 1.0, "tests": 1}},
                                   "batch_wall": {"A": {"wall": 2.0, "testSec": 1.0, "mode": "headless",
                                                        "at": "2026-12-17T20:17:21Z"}},
                                   "failure_counters": {k: 0 for k in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon")}}))
    body = (f"$before = ([IO.File]::ReadAllText('{noop}')) -replace \"`r`n\", \"`n\"\n"
            f"$m = Read-BatchManifest -Path '{noop}'\n"
            f"$line = Save-BatchManifest -Path '{noop}' -Plan @() -Counters $m.counters\n"
            f"$after = ([IO.File]::ReadAllText('{noop}')) -replace \"`r`n\", \"`n\"\n"
            "\"kept=$($line.StartsWith('MANIFEST_KEPT')) same=$($before -ceq $after)\"")
    batch.add(body, lambda rc, out, err: check(
        "a save that changes no unit, wall or counter leaves the manifest bytes unchanged",
        rc == 0 and out.strip() == "kept=True same=True", f"rc={rc} {out!r} {err!r}"))


def jsondump(value):
    import json
    return json.dumps(value)


def json_pretty(value):
    import json
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    run_proof(main, "IntegrationBatches-proof-")
