"""Proof for tools/playtest_checklist_lint.py.

The shape cases are the legacy R1-R8 contract.  The live-source cases are
small temporary repositories so the proof exercises Git, not a hand-written
source list.
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _git_fixture import built, init_repo  # noqa: E402
from _hook_call import copy_repo  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LINT = ROOT / ".claude" / "tools" / "playtest_checklist_lint.py"

CLEAN = """# PR #0 — T
## Before you start
1. Press **Run Current Scene** (F6).
## 1. A
**Do this:** x
- [ ] see y
## Progress
---
---
## Appendix — agent evidence
### Boot observations
### Changelog
"""


def run_cli(args):
    """The lint's `main` in this process, as the CompletedProcess its CLI would return. The CLI as a process (argument
    parsing, stdout, exit code through a real interpreter) is proved by the cases that spawn it; every other case
    decides what the lint computes from a document and a manifest."""
    lint = lint_module()
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = lint.main([str(a) for a in args])
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 1
    return subprocess.CompletedProcess(list(args), code, out.getvalue(), err.getvalue())


_LINT = []
_MANIFESTS = {}


def lint_module():
    """The lint module, loaded once, with the manifest read memoized per (repo, base, head): a case that varies only
    the document reads Git once. A manifest-only run and a run in the live-source case build their own."""
    if not _LINT:
        lint = load_lint()
        real = lint.build_manifest

        def memo(repo, base, head):
            key = (str(repo), base, head)
            if key not in _MANIFESTS:
                _MANIFESTS[key] = real(repo, base, head)
            return copy.deepcopy(_MANIFESTS[key])
        lint.build_manifest = memo
        lint.build_manifest_uncached = real
        _LINT.append(lint)
    return _LINT[0]


def run_shape(text: str):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "doc.md"
        f.write_text(text, encoding="utf-8")
        r = run_cli(["--shape-only", f])
        return r.returncode, r.stdout


def test_clean_passes():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "doc.md"
        f.write_text(CLEAN, encoding="utf-8")
        r = subprocess.run([sys.executable, str(LINT), "--shape-only", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_each_violation_fires():
    cases = {
        "R1": CLEAN.replace("## 1. A", "## Boot observations\n## 1. A"),
        "R2": CLEAN.replace("**Do this:** x", "> [!note] route\n**Do this:** x"),
        "R3": CLEAN.replace("Press **Run Current Scene** (F6).", "Press F6."),
        "R4": CLEAN.replace("**Do this:** x", "**Do this:** x. Subjects: a.tres"),
        "R5": CLEAN.replace("## Before you start\n", ""),
        "R6": CLEAN.replace("- [ ] see y", "- [ ] see y (unverified — z)"),
        "R7": CLEAN.replace("- [ ] see y", "\n".join(f"- [ ] see {i}" for i in range(7))),
        "R8": CLEAN.replace("- [ ] see y", "- [ ] Walk into the arena. It looks right."),
    }
    # R7 yields to Conventions §5: a block carrying a ticked box is mid-playtest and its structure
    # is frozen, so the split it asks for is not available and the finding would be unfixable.
    seven_one_ticked = CLEAN.replace(
        "- [ ] see y", "\n".join(["- [x] see 0"] + [f"- [ ] see {i}" for i in range(1, 8)])
    )
    code, out = run_shape(seven_one_ticked)
    assert code == 0 and "R7" not in out, f"R7 fired on a frozen checked block:\n{out}"
    # `[X]` is a tick too. Reading only lowercase would leave the block looking frozen to a
    # reader and unfrozen to the lint.
    upper_ticked = CLEAN.replace(
        "- [ ] see y", "\n".join(["- [X] see 0"] + [f"- [ ] see {i}" for i in range(1, 8)])
    )
    code, out = run_shape(upper_ticked)
    assert code == 0 and "R7" not in out, f"R7 fired on a capital-X frozen block:\n{out}"
    # The freeze is per block: a checked block must not silence its unchecked neighbour.
    two_blocks = CLEAN.replace(
        "- [ ] see y", "\n".join(["- [x] s0"] + [f"- [ ] s{i}" for i in range(1, 8)])
    ).replace(
        "## Progress", "### B\n" + "\n".join(f"- [ ] b{i}" for i in range(8)) + "\n## Progress"
    )
    code, out = run_shape(two_blocks)
    assert code == 1 and out.count("R7 route-unit") == 1, f"freeze leaked across blocks:\n{out}"
    for rule, text in cases.items():
        code, out = run_shape(text)
        assert code == 1 and rule in out, f"{rule} did not fire:\n{out}"

    misplaced_ledger = CLEAN.replace(
        "## Progress",
        "### Change coverage\n| Source | Disposition | Evidence / route |\n|---|---|---|\n## Progress",
    )
    code, out = run_shape(misplaced_ledger)
    assert code == 1 and "R1 appendix" in out, f"source ledger escaped the appendix:\n{out}"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def commit(cwd: Path, message: str) -> str:
    git(cwd, "add", "-A")
    git(cwd, "commit", "-m", message)
    return git(cwd, "rev-parse", "HEAD")


def _build_repo(folder: Path) -> None:
    """Build a branch with early, late, merge-only, and paired-repo changes under `folder` (`repo`, `nested`), and
    write its refs to `meta.json`."""
    repo = folder / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "proof@example.invalid")
    git(repo, "config", "user.name", "lint proof")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    base_initial = commit(repo, "base")

    # A nested repository gives the linter a real changed gitlink to inspect.
    nested = folder / "nested"
    nested.mkdir(parents=True, exist_ok=True)
    git(nested, "init", "-b", "main")
    git(nested, "config", "user.email", "proof@example.invalid")
    git(nested, "config", "user.name", "lint proof")
    (nested / "api.cs").write_text("v1\n", encoding="utf-8")
    old_oid = commit(nested, "nested v1")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(nested), "Jmodot")
    commit(repo, "chore: add paired framework")
    deleted = repo / "runtime" / "deleted.cs"
    deleted.parent.mkdir(parents=True, exist_ok=True)
    deleted.write_text("delete me\n", encoding="utf-8")
    (repo / "project.godot").write_text("[application]\nrun/main_scene=\"base\"\n", encoding="utf-8")
    base = commit(repo, "chore: add base runtime fixtures")

    git(repo, "checkout", "-b", "feature")
    deleted.unlink()
    (repo / "project.godot").write_text("[application]\nrun/main_scene=\"feature\"\n", encoding="utf-8")
    for path in (
        "runtime/early.cs",
        "content/item.tres",
        "Global/state.cs",
        "Stats/stats.cs",
        "Systems/thing.cs",
        "Items/thing.tres",
        "claude_import.log",
    ):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(path + "\n", encoding="utf-8")
    early = commit(repo, "feat: early gameplay")

    # This branch contributes no runtime source of its own.  The merge commit adds a
    # path while resolving the merge, so it must become a synthetic path unit.
    git(repo, "checkout", "-b", "side", base)
    (repo / "side.txt").write_text("side\n", encoding="utf-8")
    commit(repo, "chore: side metadata")
    git(repo, "checkout", "feature")
    subprocess.run(
        ["git", "-C", str(repo), "merge", "--no-ff", "--no-commit", "side"],
        check=True,
        capture_output=True,
        text=True,
    )
    merge_only = repo / "runtime" / "merge only.cs"
    merge_only.write_text("added by merge resolution\n", encoding="utf-8")
    merge_oid = commit(repo, "merge: resolve runtime path")

    late = repo / "runtime" / "late.cs"
    late.write_text("late\n", encoding="utf-8")
    late_oid = commit(repo, "feat: late playtest support")
    # Advance the nested repository and the superproject gitlink after the source commits.
    (nested / "api.cs").write_text("v2\n", encoding="utf-8")
    new_oid = commit(nested, "nested v2")
    git(repo / "Jmodot", "fetch", str(nested), new_oid)
    git(repo / "Jmodot", "checkout", new_oid)
    git(repo, "add", "Jmodot")
    git(repo, "commit", "-m", "fix: paired framework API")
    head = git(repo, "rev-parse", "HEAD")
    (folder / "meta.json").write_text(json.dumps({"base": base, "head": head, "ids": {
        "early": early,
        "merge": merge_oid,
        "late": late_oid,
        "nested_old": old_oid,
        "nested_new": new_oid,
    }}), encoding="utf-8")


def make_repo() -> tuple[Path, tempfile.TemporaryDirectory, Path, str, str, dict[str, str]]:
    """A copy of the built branch (`_build_repo`), so no case pays its two dozen git calls. The submodule url names the
    built folder's `nested`, which lives for the run."""
    source = built("playtest_lint.repo", _build_repo)
    temp = tempfile.TemporaryDirectory()
    copy_repo(source, temp.name)
    meta = json.loads((Path(temp.name) / "meta.json").read_text(encoding="utf-8"))
    return Path(temp.name) / "repo", temp, Path(temp.name) / "nested", meta["base"], meta["head"], meta["ids"]


def source_args(repo: Path, base: str, head: str, doc: Path, *extra: str):
    return [
        sys.executable,
        str(LINT),
        "--repo",
        str(repo),
        "--base",
        base,
        "--head",
        head,
        *extra,
        str(doc),
    ]


def run_source(repo: Path, base: str, head: str, doc: Path, *extra: str):
    return run_cli(source_args(repo, base, head, doc, *extra)[2:])


def run_source_process(repo: Path, base: str, head: str, doc: Path, *extra: str):
    return subprocess.run(source_args(repo, base, head, doc, *extra), capture_output=True, text=True)


def manifest_args(repo: Path, base: str, head: str):
    return ["--repo", str(repo), "--base", base, "--head", head, "--manifest-only"]


def run_manifest_only(repo: Path, base: str, head: str):
    """The manifest read, never memoized: the cases that compare two reads need two."""
    lint = lint_module()
    memo = lint.build_manifest
    lint.build_manifest = lint.build_manifest_uncached
    try:
        return run_cli(manifest_args(repo, base, head))
    finally:
        lint.build_manifest = memo


def run_manifest_only_process(repo: Path, base: str, head: str):
    return subprocess.run([sys.executable, str(LINT), *manifest_args(repo, base, head)], capture_output=True, text=True)


def source_doc(head: str, rows: list[tuple[str, str, str]]) -> str:
    coverage = "\n".join(f"| {source} | {disposition} | {evidence} |" for source, disposition, evidence in rows)
    return f"""# PR #0 — fixture

**Source head:** `{head}`

## Before you start
1. Press **Run Current Scene** (F6).
## 1. Fixture source
**Do this:** run the fixture.
- [ ] The fixture is observable.
## Progress
| Section | Done |
|---|:-:|
| 1. Fixture source | |

---
---
## Appendix — agent evidence
### Coverage map
| Section | Subjects reached |
|---|---|
| 1 | fixture |
### Change coverage
| Source | Disposition | Evidence / route |
|---|---|---|
{coverage}
### Changelog
| Date | Changes |
|---|---|
"""


def manifest_from(result: subprocess.CompletedProcess) -> dict:
    assert result.stdout, result.stderr
    payload = json.loads(result.stdout)
    assert "manifest" in payload, result.stdout
    return payload["manifest"]


def test_live_source_requires_explicit_mode():
    with tempfile.TemporaryDirectory() as d:
        doc = Path(d) / "pr.md"
        doc.write_text(CLEAN.replace("# PR #0", "# PR #99"), encoding="utf-8")
        result = subprocess.run([sys.executable, str(LINT), str(doc)], capture_output=True, text=True)
        assert result.returncode == 1
        assert "source mode" in result.stdout.lower()


def test_live_source_manifest_receipt_and_reverse_coverage():
    repo, fixture, nested, base, head, ids = make_repo()
    try:
        with tempfile.TemporaryDirectory() as d:
            doc = Path(d) / "pr.md"
            frozen = run_manifest_only_process(repo, base, head)
            assert frozen.returncode == 0, frozen.stdout + frozen.stderr
            frozen_payload = json.loads(frozen.stdout)
            assert set(frozen_payload) == {"manifest"}

            doc.write_text(source_doc(head, []), encoding="utf-8")
            first = run_source_process(repo, base, head, doc, "--emit-manifest")
            manifest = manifest_from(first)
            assert frozen_payload["manifest"] == manifest
            assert manifest["schema"] == "playtest-source/v3"
            assert first.returncode == 1, first.stdout
            assert "accounted" in first.stdout
            assert manifest["headOid"] == git(repo, "rev-parse", head)
            assert manifest["mergeBase"] == git(repo, "merge-base", base, head)
            unit_ids = [unit["id"] for unit in manifest["units"]]
            commit_ids = [entry["id"] for entry in manifest["commits"]]
            assert ids["early"] in commit_ids and ids["late"] in commit_ids
            assert any(not entry["changedPaths"] for entry in manifest["commits"])
            assert "claude_import.log" not in manifest["effectivePaths"]
            assert all(len(unit["changedPaths"]) == 1 for unit in manifest["units"])
            assert {unit["changedPaths"][0] for unit in manifest["units"]} == set(manifest["effectivePaths"])
            assert all(unit_id.startswith(("change:", "path:", "gitlink:")) for unit_id in unit_ids)
            assert "path:runtime/merge only.cs" in unit_ids
            assert f"change:{ids['early']}:runtime/deleted.cs" in unit_ids
            assert f"change:{ids['early']}:project.godot" in unit_ids
            assert any(unit_id.endswith(":content/item.tres") for unit_id in unit_ids)
            assert any(unit_id.endswith(":Global/state.cs") for unit_id in unit_ids)
            assert any(unit_id.endswith(":Stats/stats.cs") for unit_id in unit_ids)
            assert any(unit_id.endswith(":Systems/thing.cs") for unit_id in unit_ids)
            assert any(unit_id.endswith(":Items/thing.tres") for unit_id in unit_ids)
            early_unit = next(
                unit for unit in manifest["units"] if unit["id"] == f"change:{ids['early']}:runtime/early.cs"
            )
            assert early_unit["sourceCommit"] == ids["early"]
            assert early_unit["sourceCommits"] == [ids["early"]]
            changed_edges = sum(len(entry["changedPaths"]) for entry in manifest["commits"])
            unowned = sum(1 for unit in manifest["units"] if unit["id"].startswith("path:"))
            assert len(manifest["units"]) == changed_edges + unowned
            paired = [unit for unit in manifest["units"] if unit.get("pairedRepo")]
            assert paired and paired[0]["pairedRepo"]["oldOid"] == ids["nested_old"]
            assert paired[0]["pairedRepo"]["newOid"] == ids["nested_new"]

            rows = [(unit_ids[0], "manual", "Section 1; Coverage map row 1")]
            rows.extend(
                (unit_id, "not-player-visible", "No player-visible output; automated source seam.")
                for unit_id in unit_ids[1:]
            )
            doc.write_text(source_doc(head, rows), encoding="utf-8")
            clean = run_source(repo, base, head, doc, "--emit-manifest")
            assert clean.returncode == 0, clean.stdout + clean.stderr
            assert "accounted " + str(len(unit_ids)) + "/" + str(len(unit_ids)) in clean.stdout
            # Manifest bytes are deterministic across repeated emissions.
            second = run_source(repo, base, head, doc, "--emit-manifest")
            assert second.returncode == 0, second.stdout + second.stderr
            assert json.dumps(json.loads(clean.stdout)["manifest"], sort_keys=True, separators=(",", ":")) == json.dumps(
                json.loads(second.stdout)["manifest"], sort_keys=True, separators=(",", ":")
            )

            orphan_rows = [
                (unit_id, "not-player-visible", "No player-visible output; source seam.")
                for unit_id in unit_ids
            ]
            doc.write_text(source_doc(head, orphan_rows), encoding="utf-8")
            orphan = run_source(repo, base, head, doc)
            assert orphan.returncode == 1 and "reverse coverage" in orphan.stdout.lower(), orphan.stdout

            doc.write_text(
                source_doc(head, rows).replace("| 1 | fixture |", "| 2 | fixture |"),
                encoding="utf-8",
            )
            wrong_map = run_source(repo, base, head, doc)
            assert wrong_map.returncode == 1 and "coverage-map route" in wrong_map.stdout.lower(), wrong_map.stdout

            feel_doc = source_doc(head, rows).replace(
                "## Progress",
                "## Game feel\n- [ ] **Does the visible result feel clear?**\n\n## Progress",
            )
            doc.write_text(feel_doc, encoding="utf-8")
            orphan_feel = run_source(repo, base, head, doc)
            assert orphan_feel.returncode == 1 and "game feel" in orphan_feel.stdout.lower(), orphan_feel.stdout

            routed_feel = feel_doc.replace("| 1 | fixture |", "| 1 | fixture |\n| Game feel | Section 1 route |")
            doc.write_text(routed_feel, encoding="utf-8")
            feel_clean = run_source(repo, base, head, doc)
            assert feel_clean.returncode == 0, feel_clean.stdout

            early_source_id = f"change:{ids['early']}:runtime/early.cs"
            missing = [row for row in rows if row[0] != early_source_id]
            assert len(missing) == len(rows) - 1
            doc.write_text(source_doc(head, missing), encoding="utf-8")
            result = run_source(repo, base, head, doc)
            assert result.returncode == 1 and early_source_id in result.stdout
            unchanged_update = run_source(repo, base, head, doc)
            assert unchanged_update.returncode == 1 and unchanged_update.stdout == result.stdout

            stale = source_doc("0" * 40, rows)
            doc.write_text(stale, encoding="utf-8")
            result = run_source(repo, base, head, doc)
            assert result.returncode == 1 and "head" in result.stdout.lower()
    finally:
        fixture.cleanup()


def test_disposition_evidence_is_typed():
    repo, fixture, nested, base, head, _ = make_repo()
    try:
        with tempfile.TemporaryDirectory() as d:
            doc = Path(d) / "pr.md"
            doc.write_text(source_doc(head, []), encoding="utf-8")
            emitted = run_source(repo, base, head, doc, "--emit-manifest")
            ids = [unit["id"] for unit in manifest_from(emitted)["units"]]
            bad_rows = [
                (ids[0], "manual", "not a route"),
                (ids[1], "automated", "unnamed evidence"),
                (ids[2], "deferred", "blocker only"),
                (ids[3], "not-player-visible", "N/A"),
            ]
            doc.write_text(source_doc(head, bad_rows), encoding="utf-8")
            result = run_source(repo, base, head, doc)
            assert result.returncode == 1
            for finding in (
                "SOURCE manual",
                "SOURCE automated",
                "SOURCE deferred",
                "SOURCE not-player-visible",
            ):
                assert finding in result.stdout, result.stdout

            unnamed_automated = [
                (ids[0], "manual", "Section 1; Coverage map row 1"),
                (ids[1], "automated", "proof"),
            ]
            unnamed_automated.extend(
                (source_id, "not-player-visible", "No player-visible output; source seam.")
                for source_id in ids[2:]
            )
            doc.write_text(source_doc(head, unnamed_automated), encoding="utf-8")
            unnamed = run_source(repo, base, head, doc)
            assert unnamed.returncode == 1 and "SOURCE automated" in unnamed.stdout, unnamed.stdout

            good_rows = [
                (source_id, "not-player-visible", "No player-visible output; source seam.")
                for source_id in ids
            ]
            doc.write_text(source_doc(head, good_rows) + "\nlegacy-unmapped\n", encoding="utf-8")
            legacy = run_source(repo, base, head, doc)
            assert legacy.returncode == 1 and "legacy-unmapped" in legacy.stdout

            duplicate = good_rows + [good_rows[0]]
            doc.write_text(source_doc(head, duplicate), encoding="utf-8")
            duplicate_result = run_source(repo, base, head, doc)
            assert duplicate_result.returncode == 1 and "exactly one" in duplicate_result.stdout
    finally:
        fixture.cleanup()


def load_lint():
    import importlib.util
    spec = importlib.util.spec_from_file_location("playtest_checklist_lint", LINT)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    return lint


def test_dot_prefixed_paths_keep_their_dot():
    lint = load_lint()
    assert lint._posix("./.claude/tools/x.py") == ".claude/tools/x.py"
    assert lint._posix(r".\.godot\cache") == ".godot/cache"
    for path in (".claude/tools/x.py", ".gitmodules", ".godot/imported/a.ctex"):
        assert lint._is_excluded(path), path


CLASS_A = """using Godot;
public partial class Widget : Node
{
    public enum Mode { Idle, Run }
    [Export] public bool Glow { get; set; }
    [Export] public Mode Style { get; set; }
    [Export] public Resource Payload { get; set; }
    [Export] public Resource Spare { get; set; }
    [Export] public float Threshold { get; set; } = 1f;
}
"""
CLASS_SUB = "using Godot;\npublic partial class SubWidget : Widget\n{\n}\n"
GLOBAL_T = "using Godot;\n[GlobalClass]\npublic partial class Gizmo : Resource\n{\n}\n"
GLOBAL_U = "using Godot;\n[GlobalClass]\npublic partial class Orphan : Resource\n{\n}\n"


def tres(script: str, *props: str) -> str:
    return (
        '[gd_resource type="Resource" format=3]\n'
        f'[ext_resource type="Script" path="res://{script}" id="1_a"]\n'
        "[resource]\n"
        + ('script = ExtResource("1_a")\n' if script else "")
        + "".join(p + "\n" for p in props)
    )


def make_option_repo(files: dict[str, str]):
    temp = tempfile.TemporaryDirectory()
    repo = Path(temp.name)
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "proof@example.invalid")
    git(repo, "config", "user.name", "lint proof")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    base = commit(repo, "base")
    git(repo, "checkout", "-b", "feature")
    for rel, text in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    head = commit(repo, "feat: options")
    return repo, temp, base, head


def test_options_list_kinds_and_reachers():
    files = {
        "Widget.cs": CLASS_A,
        "SubWidget.cs": CLASS_SUB,
        "Gizmo.cs": GLOBAL_T,
        "Orphan.cs": GLOBAL_U,
        "Data/on.tres": tres("Widget.cs", "Glow = true", "Style = 1", 'Payload = ExtResource("1_a")', "Spare = null"),
        "Data/sub.tres": tres("SubWidget.cs", "Glow = true"),
        "Data/bare.tscn": '[gd_scene format=3]\n[node name="N" type="Node"]\nGlow = true\n',
        "Data/off.tres": tres("Widget.cs", "Glow = false"),
        "Tests/Data/t.tres": tres("Widget.cs", 'Spare = ExtResource("1_a")'),
        "Scenes/g.tscn": '[gd_scene format=3]\n[ext_resource type="Script" path="res://Gizmo.cs" id="1_g"]\n',
    }
    repo, temp, base, head = make_option_repo(files)
    try:
        manifest = manifest_from(run_manifest_only(repo, base, head))
        opts = {o["id"]: o for o in manifest["options"]}
        assert set(opts) == {
            "Widget.Glow", "Widget.Style", "Widget.Payload", "Widget.Spare", "Gizmo", "Orphan"
        }, sorted(opts)
        assert [o["id"] for o in manifest["options"]] == sorted(opts)
        assert opts["Widget.Glow"]["kind"] == "bool" and opts["Widget.Glow"]["default"] == "false"
        assert opts["Widget.Style"]["kind"] == "enum" and opts["Widget.Style"]["default"] == "0"
        assert opts["Widget.Payload"]["kind"] == "resource-slot"
        assert opts["Gizmo"]["kind"] == "type" and opts["Gizmo"]["file"] == "Gizmo.cs"
        assert opts["Widget.Glow"]["line"] == 5
        glow = {r["path"]: r for r in opts["Widget.Glow"]["reachers"]}
        assert set(glow) == {"Data/on.tres", "Data/sub.tres", "Data/bare.tscn"}, glow
        assert glow["Data/on.tres"]["scoped"] is True and glow["Data/on.tres"]["value"] == "true"
        assert glow["Data/sub.tres"]["scoped"] is True
        assert glow["Data/bare.tscn"]["scoped"] is False
        assert [r["path"] for r in opts["Widget.Style"]["reachers"]] == ["Data/on.tres"]
        assert [r["path"] for r in opts["Widget.Payload"]["reachers"]] == ["Data/on.tres"]
        assert opts["Widget.Spare"]["reachers"] == []
        assert [r["path"] for r in opts["Gizmo"]["reachers"]] == ["Scenes/g.tscn"]
        assert opts["Orphan"]["reachers"] == []
        assert "Widget.Threshold" not in opts
        assert opts["Widget.Glow"]["probe"].startswith("git grep")
        unit_ids = {u["id"] for u in manifest["units"]}
        assert not any(i in unit_ids for i in opts), "options leaked into units"
        assert len(manifest["units"]) == len(manifest["effectivePaths"]), "unit arithmetic changed"
    finally:
        temp.cleanup()


def test_option_without_reacher_is_a_finding_and_run_is_deterministic():
    files = {
        "Widget.cs": CLASS_A,
        "Data/off.tres": tres("Widget.cs", "Glow = false", "Spare = null"),
    }
    repo, temp, base, head = make_option_repo(files)
    try:
        first = manifest_from(run_manifest_only(repo, base, head))
        second = manifest_from(run_manifest_only(repo, base, head))
        assert first["options"] == second["options"] and first["options"]
        doc = repo / "pr.md"
        doc.write_text(source_doc(head, []), encoding="utf-8")
        out = run_source(repo, base, head, doc).stdout
        assert "option Widget.Glow (bool): no authored reacher in the production corpus; probe: git grep" in out, out
        assert "option Widget.Spare (resource-slot)" in out, out
    finally:
        temp.cleanup()


def test_option_changed_line_only_and_non_default_true_bool():
    # An untouched export is not a candidate; a bool that defaults true is reached by `false`.
    files = {"Widget.cs": CLASS_A.replace("public bool Glow { get; set; }", "public bool Glow { get; set; } = true;")}
    repo, temp, base, head = make_option_repo(files)
    try:
        (repo / "Data").mkdir()
        (repo / "Data" / "d.tres").write_text(tres("Widget.cs", "Glow = false"), encoding="utf-8")
        head2 = commit(repo, "data")
        manifest = manifest_from(run_manifest_only(repo, base, head2))
        glow = next(o for o in manifest["options"] if o["id"] == "Widget.Glow")
        assert glow["default"] == "true" and [r["value"] for r in glow["reachers"]] == ["false"]
        source = repo / "Widget.cs"
        source.write_text(
            source.read_text(encoding="utf-8").replace("Threshold { get; set; } = 1f", "Threshold { get; set; } = 2f"),
            encoding="utf-8",
        )
        head3 = commit(repo, "tweak")
        narrow = manifest_from(run_manifest_only(repo, head2, head3))
        assert narrow["options"] == [], narrow["options"]
    finally:
        temp.cleanup()


def test_option_reachers_keep_only_non_default_lines_of_the_owning_class():
    lint = load_lint()
    decls = {"Owner": [("Owner.cs", "class", None)], "Other": [("Other.cs", "class", None)]}
    file_classes = {"Owner.cs": {"Owner"}, "Other.cs": {"Other"}}
    cand = {"kind": "bool", "class": "Owner", "member": "Glow", "type": "bool", "init": ""}
    props = [("b.tres", 3, "true", "res://Owner.cs"), ("a.tres", 9, "false", None), ("c.tres", 4, "true", None),
             ("d.tres", 2, "true", "res://Other.cs")]
    got = lint._option_reachers(cand, "false", None, props, file_classes, decls)
    assert [(r["path"], r["scoped"]) for r in got] == [("b.tres", True), ("c.tres", False)], got


def test_option_scan_reads_combined_attribute_lists():
    combined = CLASS_A.replace("    [Export] public bool Glow", "    [Export, RequiredExport] public bool Glow")
    files = {
        "Widget.cs": combined,
        "Combo.cs": "using Godot;\n[GlobalClass, Tool]\npublic partial class Combo : Resource\n{\n}\n",
    }
    repo, temp, base, head = make_option_repo(files)
    try:
        opts = {o["id"] for o in manifest_from(run_manifest_only(repo, base, head))["options"]}
        assert "Widget.Glow" in opts and "Combo" in opts, sorted(opts)
    finally:
        temp.cleanup()


def test_option_scan_separates_no_match_from_a_git_failure():
    lint = load_lint()
    repo, temp, _base, head = make_option_repo({"Widget.cs": CLASS_A})
    try:
        assert lint._grep_lines(repo, "-e", "no_such_token_anywhere", head, "--", "*.cs") == []
        try:
            lint._grep_lines(repo, "-e", "x", "no_such_ref", "--", "*.cs")
        except lint.GitSourceError:
            return
        raise AssertionError("a git grep failure read as no matches")
    finally:
        temp.cleanup()


def test_type_option_is_reached_through_a_subclass_script():
    files = {
        "Base.cs": "using Godot;\n[GlobalClass]\npublic abstract partial class Shape : Resource\n{\n}\n",
        "Round.cs": "using Godot;\n[GlobalClass]\npublic partial class Round : Shape\n{\n}\n",
        "Lone.cs": "using Godot;\n[GlobalClass]\npublic abstract partial class Lone : Resource\n{\n}\n",
        "Tests/LoneImpl.cs": "using Godot;\npublic partial class LoneImpl : Lone\n{\n}\n",
        "Data/round.tres": tres("Round.cs"),
        "Tests/Data/lone.tres": tres("Tests/LoneImpl.cs"),
    }
    repo, temp, base, head = make_option_repo(files)
    try:
        opts = {o["id"]: o for o in manifest_from(run_manifest_only(repo, base, head))["options"]}
        assert [r["path"] for r in opts["Shape"]["reachers"]] == ["Data/round.tres"], opts["Shape"]
        assert [r["path"] for r in opts["Round"]["reachers"]] == ["Data/round.tres"], opts["Round"]
        assert opts["Lone"]["reachers"] == [], opts["Lone"]
    finally:
        temp.cleanup()


def test_optional_override_row_exempts_an_option_its_cited_test_exercises():
    files = {
        "Widget.cs": CLASS_A,
        "Data/off.tres": tres("Widget.cs", "Glow = false", "Spare = null"),
        "Tests/WidgetTests.cs": "public partial class WidgetTests\n{\n    void Set(Widget w) { w.Spare = null; }\n}\n",
    }
    repo, temp, base, head = make_option_repo(files)
    try:
        manifest = manifest_from(run_manifest_only(repo, base, head))
        opts = {o["id"]: o for o in manifest["options"]}
        assert opts["Widget.Spare"]["tests"] == ["WidgetTests"], opts["Widget.Spare"]
        doc = repo / "pr.md"
        rows = (
            "\n### Option coverage\n| Option | Disposition |\n|---|---|\n"
            "| `Widget.Spare` | optional-override: `WidgetTests` sets the slot |\n"
            "| `Widget.Payload` | optional-override: `GhostTests` |\n"
            "| `Widget.Glow` | runtime-filled, see code |\n"
        )
        doc.write_text(source_doc(head, []).replace("### Changelog", rows + "### Changelog"), encoding="utf-8")
        out = run_source(repo, base, head, doc).stdout
        assert "option Widget.Spare" not in out, out
        assert "option Widget.Payload (resource-slot)" in out, out
        assert "option Widget.Glow (bool)" in out, out
    finally:
        temp.cleanup()


def test_option_test_lookup_greps_each_word_once():
    files = {
        "Widget.cs": CLASS_A,
        "Data/off.tres": tres("Widget.cs", "Glow = false", "Spare = null"),
        "Tests/WidgetTests.cs": "public partial class WidgetTests\n{\n    void Set(Widget w) { w.Spare = null; }\n}\n",
    }
    repo, temp, base, head = make_option_repo(files)
    try:
        lint = load_lint()
        real, words = lint._grep_lines, []

        def counting(root, *args):
            if args[-1] == "Tests/*.cs" and "-w" in args:
                words.append(args[args.index("-e") + 1])
            return real(root, *args)

        lint._grep_lines = counting
        opts = {o["id"]: o for o in lint._build_options(repo, base, head)}
        assert opts["Widget.Spare"]["tests"] == ["WidgetTests"], opts["Widget.Spare"]
        assert words.count("Widget") == 1 and len(words) == len(set(words)), words
    finally:
        temp.cleanup()


if __name__ == "__main__":
    test_clean_passes()
    test_each_violation_fires()
    test_live_source_requires_explicit_mode()
    test_live_source_manifest_receipt_and_reverse_coverage()
    test_disposition_evidence_is_typed()
    test_dot_prefixed_paths_keep_their_dot()
    test_options_list_kinds_and_reachers()
    test_option_without_reacher_is_a_finding_and_run_is_deterministic()
    test_option_changed_line_only_and_non_default_true_bool()
    test_option_reachers_keep_only_non_default_lines_of_the_owning_class()
    test_option_scan_reads_combined_attribute_lists()
    test_option_scan_separates_no_match_from_a_git_failure()
    test_type_option_is_reached_through_a_subclass_script()
    test_optional_override_row_exempts_an_option_its_cited_test_exercises()
    test_option_test_lookup_greps_each_word_once()
    print("ok")
