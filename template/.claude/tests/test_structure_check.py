#!/usr/bin/env python3
"""Proof for tools/structure_check.py, the mechanical half of the structure audit.

One planted Godot project is clean under every rule. Each case adds or moves one file and asserts which
(rule, path) pairs the script then reports, so the clean tree is every rule's good arm.

    python3 .claude/tests/test_structure_check.py
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))
import _git_fixture  # noqa: E402
import structure_check  # noqa: E402

FAILURES = []

REGISTRY = """# Registry

```yaml
conventions:
  project_folder_case: PascalCase
  namespace_root: "Game"
  framework_paths: [Fw/]
  playtest_scenario_paths: [Playtest/Scenarios/]
  reserved_paths: [.claude/, addons/, Fw/]
subsystems:
  - id: alpha
    paths: [Alpha/]
    organization: feature
    summary: one.
  - id: beta
    paths: [Beta/]
    organization: layer
    summary: two.
  - id: playtest
    paths: [Playtest/]
    organization: feature
    summary: three.
  - id: tests
    paths: [Tests/]
    organization: layer
    summary: four.
```
"""


def script(uid, path, ident="1"):
    return f'[ext_resource type="Script" uid="{uid}" path="res://{path}" id="{ident}"]\n'


def scene(uid, *lines):
    return f'[gd_scene load_steps=2 format=3 uid="{uid}"]\n\n' + "".join(lines) + '\n[node name="Root" type="Node"]\n'


def cs(namespace, name, body=""):
    return f"namespace {namespace};\n\npublic partial class {name}\n{{\n{body}}}\n"


CLEAN = {
    ".claude/skills/project_subsystems/SKILL.md": REGISTRY,
    "project.godot": '[application]\nrun/main_scene="uid://boot"\n\n[autoload]\nHud="*res://Beta/hud.tscn"\n',
    "README.md": "readme\n",
    "Game.csproj": "<Project />\n",
    "Alpha/boot.tscn": scene("uid://boot", script("uid://bootcs", "Alpha/Boot.cs")),
    "Alpha/Boot.cs": cs("Game.Alpha", "Boot", '    string Card = "res://Alpha/card.tres";\n'),
    "Alpha/Boot.cs.uid": "uid://bootcs\n",
    "Alpha/card.tres": '[gd_resource type="Resource" format=3 uid="uid://card"]\n\n[resource]\n',
    "Beta/hud.tscn": scene("uid://hud"),
    "Fw/Core.cs": "namespace Fw;\n// Game.Alpha is named in a comment only\npublic class Core { string S = \"Game.Alpha\"; }\n",
    "Tests/Logic/BootTest.cs": cs("Game.Tests", "BootTest", '    string Gone = "res://nowhere.tres";\n'),
}


def write(root, files):
    for rel, text in files.items():
        path = root / rel
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def build(folder):
    _git_fixture.init_repo(folder / "work")
    write(folder / "work", CLEAN)


@contextlib.contextmanager
def planted(files=None, exceptions=None):
    template = _git_fixture.built("structure_check.clean", build) / "work"
    tmp = Path(tempfile.mkdtemp(prefix="structure_check_"))
    try:
        root = tmp / "work"
        shutil.copytree(template, root)
        write(root, files or {})
        if exceptions is not None:
            write(root, {".claude/skills/project_subsystems/adaptation.json":
                         json.dumps({"structure_exceptions": exceptions})})
        yield root
    finally:
        _git_fixture.remove(tmp)


def found(files=None, exceptions=None, refs=False):
    with planted(files, exceptions) as root:
        return structure_check.audit(root, refs_only=refs)


def pairs(report):
    return sorted((row["rule"], row["file"].rsplit(":", 1)[0]) for row in report["findings"])


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append(f"{label} :: {detail}")


def expect(label, want, files, **kw):
    got = pairs(found(files, **kw))
    check(label, got == sorted(want), got)


def one(report, rule):
    rows = [row for row in report["findings"] if row["rule"] == rule]
    return rows[0] if len(rows) == 1 else {}


def rule_cases():
    report = found()
    check("the clean tree has no finding, and the scan reached it", not report["findings"]
          and report["scanned"]["cs"] == 1 and report["scanned"]["scenesAndResources"] == 3,
          (pairs(report), report["scanned"]))

    report = found({"Alpha/card.tres": None, "Alpha/bad_dir/card.tres": CLEAN["Alpha/card.tres"],
                    "Alpha/Boot.cs": cs("Game.Alpha", "Boot", '    string Card = "res://Alpha/bad_dir/card.tres";\n')})
    check("R1: a folder off the declared case", pairs(report) == [("R1", "Alpha/bad_dir")]
          and one(report, "R1").get("new") == "Alpha/BadDir", report["findings"])

    report = found({"Beta/hud.tscn": None, "Beta/MainHud.tscn": CLEAN["Beta/hud.tscn"],
                    "project.godot": CLEAN["project.godot"].replace("hud.tscn", "MainHud.tscn")})
    check("R2: a PascalCase scene, with its snake_case name", pairs(report) == [("R2", "Beta/MainHud.tscn")]
          and one(report, "R2").get("new") == "Beta/main_hud.tscn", report["findings"])
    expect("R2: a snake_case C# file", [("R2", "Beta/bad_name.cs")], {"Beta/bad_name.cs": cs("Game.Beta", "bad_name")})
    expect("R3: a backup and a stray at the root", [("R3", "notes.bak"), ("R3", "scratch.txt")],
           {"notes.bak": "x\n", "scratch.txt": "x\n"})
    expect("R3: an icon project.godot names is a manifest part", [],
           {"icon.svg": "<svg/>\n", "project.godot": CLEAN["project.godot"] + 'config/icon="res://icon.svg"\n'})
    expect("R4: a test class outside Tests/", [("R4", "Beta/HudTest.cs")], {"Beta/HudTest.cs": cs("Game.Beta", "HudTest")})
    expect("R4: a test folder adaptation.json declares ungated is a home", [],
           {"Tests/Stress/LoadTest.cs": cs("Game.Tests", "LoadTest"),
            ".claude/skills/project_subsystems/adaptation.json": json.dumps({"ungated_test_dirs": {"Stress": "slow"}})})
    expect("R5: a scene script with no .cs.uid", [("R5", "Alpha/Boot.cs")], {"Alpha/Boot.cs.uid": None})
    expect("R11: framework code naming the project namespace", [("R11", "Fw/Core.cs")],
           {"Fw/Core.cs": "using Game.Alpha;\nnamespace Fw;\npublic class Core { }\n"})
    expect("R12: a top-level folder no subsystem owns", [("R12", "Gamma")], {"Gamma/Thing.cs": cs("Game.Gamma", "Thing")})
    expect("R12: a subsystem with no organization", [("R12", ".claude/skills/project_subsystems/SKILL.md")],
           {".claude/skills/project_subsystems/SKILL.md": REGISTRY.replace("    organization: feature\n    summary: one.",
                                                                          "    summary: one.")})
    report = found({"Beta/A.cs": cs("Game.Other", "A"), "Beta/B.cs": cs("Game.Other", "B"),
                    "Beta/C.cs": "public class C { }\n"})
    rows = [row for row in report["findings"] if row["rule"] == "R13"]
    check("R13: one PLAN per folder and declared namespace, the global namespace included",
          sorted(sorted(row["scope"]) for row in rows) == [["Beta/A.cs", "Beta/B.cs"], ["Beta/C.cs"]]
          and all(row["action"] == "PLAN" for row in rows), report["findings"])


def reference_cases():
    expect("an orphan scene", [("orphan", "Beta/lost.tscn")], {"Beta/lost.tscn": scene("uid://lost")})
    expect("a resource cited only by its UID is no orphan", [],
           {"Beta/by_uid.tres": '[gd_resource type="Resource" format=3 uid="uid://only"]\n',
            "Beta/Loader.cs": cs("Game.Beta", "Loader", '    string U = "uid://only";\n')})
    expect("a folder a source loads covers its files", [],
           {"Beta/Rows/one.tres": '[gd_resource type="Resource" format=3 uid="uid://one"]\n',
            "Beta/Loader.cs": cs("Game.Beta", "Loader", '    string D = "res://Beta/Rows/";\n')})
    expect("a folder only a test or a reserved root names covers nothing", [("orphan", "Beta/Rows/one.tres")],
           {"Beta/Rows/one.tres": '[gd_resource type="Resource" format=3 uid="uid://one"]\n',
            "Tests/Logic/Scan.cs": cs("Game.Tests", "Scan", '    string D = "res://Beta/Rows/";\n'),
            "addons/tool/scan.gd": 'var d = "res://Beta/"\n'})
    expect("a literal in a reserved root is not judged", [],
           {"addons/tool/example.gd": 'var p = "res://made_up.png"\n'})
    expect("tests and playtest scenarios are no orphans", [],
           {"Tests/Fixtures/spare.tscn": scene("uid://spare"), "Playtest/Scenarios/bench.tscn": scene("uid://bench")})

    moved = {"Alpha/Boot.cs": None, "Alpha/Boot.cs.uid": None, "Fw/Boot.cs": "namespace Fw;\npublic class Boot { }\n",
             "Fw/Boot.cs.uid": "uid://bootcs\n"}
    report = found(moved, refs=True)
    row = one(report, "ref")
    check("a scene pointing at a moved .cs is flagged, with the path its UID now has",
          pairs(report) == [("ref", "Alpha/boot.tscn")] and row.get("critical") is True and row.get("action") == "FIX"
          and (row.get("old"), row.get("new")) == ("res://Alpha/Boot.cs", "res://Fw/Boot.cs"), report["findings"])
    expect("a .tres pointing at a moved .cs is flagged", [("ref", "Alpha/card.tres")],
           {"Alpha/Boot.cs": None, "Alpha/Boot.cs.uid": None, "Alpha/boot.tscn": None,
            "Alpha/card.tres": '[gd_resource type="Resource" format=3 uid="uid://card"]\n\n'
                               '[ext_resource type="Script" uid="uid://bootcs" path="res://Alpha/Boot.cs" id="1"]\n',
            "Fw/Boot.cs": "namespace Fw;\npublic class Boot { }\n", "Fw/Boot.cs.uid": "uid://bootcs\n"},
           refs=True)
    report = found({"Alpha/Boot.cs.uid": "uid://changed\n"}, refs=True)
    check("a stale UID on a path that exists is reported, not critical",
          pairs(report) == [("ref", "Alpha/boot.tscn")] and one(report, "ref").get("critical") is False,
          report["findings"])
    expect("a script whose class is gone", [("ref", "Alpha/boot.tscn")], {"Alpha/Boot.cs": CLEAN["Alpha/Boot.cs"].replace("class Boot", "class Renamed")})
    expect("a script_class no .cs declares", [("ref", "Alpha/card.tres")],
           {"Alpha/card.tres": '[gd_resource type="Resource" script_class="Card" format=3 uid="uid://card"]\n'})
    expect("a res:// literal in code with no file", [("ref", "Beta/Loader.cs")],
           {"Beta/Loader.cs": cs("Game.Beta", "Loader", '    string P = "res://Beta/gone.tres";\n')})
    expect("a formatted res:// literal is not judged", [],
           {"Beta/Loader.cs": cs("Game.Beta", "Loader", '    string P = $"res://Beta/{Id}.tres";\n')})
    expect("an autoload path with no file", [("ref", "project.godot")],
           {"project.godot": CLEAN["project.godot"] + 'Gone="*res://Beta/gone.tscn"\n'})
    check("the reference mode runs no layout rule", not found({"Beta/bad_name.cs": cs("Game.Beta", "x")},
                                                              refs=True)["findings"])


def exception_cases():
    stray = {"Beta/bad_name.cs": cs("Game.Beta", "bad_name")}
    expect("an exception row silences its rule on its path", [], stray,
           exceptions=[{"path": "Beta/bad_name.cs", "rule": "R2", "reason": "generated"}])
    expect("an exception row for another rule silences nothing", [("R2", "Beta/bad_name.cs")], stray,
           exceptions=[{"path": "Beta/bad_name.cs", "rule": "R1", "reason": "generated"}])
    expect("an R13 row with a namespace makes that folder expect it", [],
           {"Beta/Deep/A.cs": cs("Game.Alias.Deep", "A"), "Beta/Deep/B.cs": cs("Game.Alias.Deep", "B")},
           exceptions=[{"path": "Beta/", "rule": "R13", "namespace": "Game.Alias", "reason": "documented"}])
    with planted(exceptions=[{"path": "Beta/"}]) as root:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = structure_check.main(["--root", str(root)])
    check("an exception row with no rule is refused, never read as every rule", code == 2 and "rule" in err.getvalue(),
          (code, err.getvalue()))


def run(*argv):
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        code = structure_check.main(list(argv))
    return code, out.getvalue() + err.getvalue()


def command_cases():
    with planted({"Beta/lost.tscn": scene("uid://lost")}) as root:
        out_file = root.parent / "report.json"
        code, text = run("--root", str(root), "--out", str(out_file))
        written = json.loads(out_file.read_text(encoding="utf-8"))
        required = {"agent", "action", "category", "description", "rationale", "evidence"}
        check("findings exit 1 and land in --out under the finding schema's required keys",
              code == 1 and written["findings"] and all(required <= set(row) for row in written["findings"])
              and "facts" in written, (code, text))
    with planted() as root:
        check("a clean tree exits 0", run("--root", str(root))[0] == 0)
        (root / ".claude/skills/project_subsystems/SKILL.md").unlink()
        code, text = run("--root", str(root))
        check("no registry is 'could not check' (2), never clean", code == 2, (code, text))
    with planted({"Fw/Core.cs": None}) as root:
        code, text = run("--root", str(root), "--refs")
        check("an empty framework root is 'could not check' (2)", code == 2 and "Fw/" in text, (code, text))


def evidence_cases():
    import shlex
    with planted() as root:
        project = structure_check.Project(root)
        for path in ("Beta/Odd Folder/x.png", "Beta/plain.png"):
            project.findings.clear()
            project.add("R1", "FIX", path, "d", "r")
            command = project.findings[0]["evidence"][0]["command"]
            check(f"the evidence command of {path!r} names it as one pathspec",
                  shlex.split(command) == ["git", "ls-files", "--", path], command)


def since_cases():
    with planted() as root:
        _git_fixture.commit_all(root, "base")
        base = _git_fixture.git(root, "rev-parse", "HEAD").decode().strip()
        write(root, {"Alpha/card.tres": CLEAN["Alpha/card.tres"] + "\n",
                     "Beta/hud.tscn": scene("uid://hud", script("uid://x", "Beta/Gone.cs"))})
        _git_fixture.commit_all(root, "data only")
        code, text = run("--root", str(root), "--refs", "--since", base)
        check("--since with no .cs moved or removed checks nothing", code == 0, (code, text))
        write(root, {"Alpha/Boot.cs": None})
        _git_fixture.commit_all(root, "remove a script")
        code, text = run("--root", str(root), "--refs", "--since", base)
        check("--since with a removed .cs runs the reference check", code == 1 and "Alpha/boot.tscn" in text,
              (code, text))
        code, text = run("--root", str(root), "--refs", "--since", "no-such-rev")
        check("--since an unreadable revision runs the check", code == 1, (code, text))


def nested_root_cases():
    tmp = Path(tempfile.mkdtemp(prefix="structure_check_nested_"))
    try:
        top = tmp / "nested_cs"
        root = top / "template"
        root.mkdir(parents=True)
        _git_fixture.init_repo(top)
        (root / "Gone.cs").write_text("x\n", encoding="utf-8")
        (top / "Outside.cs").write_text("x\n", encoding="utf-8")
        _git_fixture.commit_all(top, "base")
        base = _git_fixture.git(top, "rev-parse", "HEAD").decode().strip()
        (top / "Outside.cs").write_text("y\n", encoding="utf-8")
        _git_fixture.commit_all(top, "outside cs only")
        check("a .cs changed outside a nested root is not a move", not structure_check.cs_moved(root, base))
        (root / "Gone.cs").unlink()
        _git_fixture.commit_all(top, "nested cs removed")
        check("a .cs removed inside a nested root is a move", structure_check.cs_moved(root, base))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    rule_cases()
    reference_cases()
    exception_cases()
    command_cases()
    evidence_cases()
    since_cases()
    nested_root_cases()
    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)")
        for line in FAILURES:
            print(line)
        return 1
    print("\nall ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
