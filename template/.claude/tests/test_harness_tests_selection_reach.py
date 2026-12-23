"""Proof: a proof is selected by name, import, declaration, or a data file it names in its code.

`bindings` binds a changed file to the proofs named for it, the proofs whose code loads it (an import, a `-m`
module, a JS `require`) and the proofs that declare it (`proof_bindings`, a corpus row). A `.json` or `.yml` file
also binds the proofs whose code names it, since a proof reads such a file by name and imports nothing. A code file's
name in a proof's text selects nothing, and neither does anything written only in a comment or docstring.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("harness_tests", HERE.parent / "scripts" / "harness_tests.py")
ht = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ht)

TARGET = ".claude/tools/target.py"
DATA = ".claude/data/target_data.json"
JS_TARGET = ".claude/tools/target_mod.js"
DECLARED = ".claude/tools/declared.py"
WORKFLOW = ".github/workflows/nightly.yml"
PLANTED = (".claude/skills/project_subsystems/adaptation.json", ".claude/baseline.lock.json")

FILES = {
    TARGET: "x = 1\n",
    DATA: "{}\n",
    JS_TARGET: "module.exports = {};\n",
    DECLARED: "y = 1\n",
    WORKFLOW: "on: push\n",
    **{rel: "{}\n" for rel in PLANTED},
    ".claude/tests/test_reads_workflow.py": "PATH = '.github/workflows/nightly.yml'\n",
    ".claude/tests/test_plants.py": "NAMES = ['adaptation.json', 'baseline.lock.json', 'other_target_data.json']\n",
    ".claude/tests/test_comments_data.py": '"""Reads target_data.json."""\n# target_data.json\n',
    # Real dependencies.
    ".claude/tests/test_imports.py": "import sys\nsys.path.insert(0, 'tools')\nimport target\n",
    ".claude/tests/test_from_import.py": "def case():\n    from target import x\n    return x\n",
    ".claude/tests/test_module.py": "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'target'])\n",
    ".claude/tests/requires_test.js": "const m = require('../tools/target_mod');\n",
    ".claude/tests/test_imports_declared.py": "import declared\n",
    ".claude/tests/test_declared_by_row.py": "",
    # Mentions only: a path run or read, a name in a string.
    ".claude/tests/test_mentions.py": ("import os, subprocess, sys\n"
                                       "NAMES = ['target.py', 'target_data.json', 'declared.py']\n"
                                       "subprocess.run([sys.executable, os.path.join('tools', 'target.py')])\n"),
    ".claude/tests/test_mentions.sh": "#!/bin/bash\npython3 .claude/tools/target.py\n",
    # Imports in prose only.
    ".claude/tests/test_docstring.py": ('"""Usage:\nimport target\n"""\n'
                                        "def case():\n    '''\n    from target import x\n    '''\n    return 1\n"),
    ".claude/tests/comment_test.js": "// require('../tools/target_mod')\n/* require('../tools/target_mod')\n */\n",
}


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def case_catalog_views(root):
    from _proof_runner.catalog import Catalog, View

    tool = ".claude/tools/sensor.py"
    named = ".claude/tests/test_sensor.py"
    importer = ".claude/tests/test_adapter.py"
    mentioned = ".claude/tests/test_weak.py"
    declared = ".claude/tests/test_declared.py"
    corpus = ".claude/tests/test_scan.py"
    missing = ".claude/tests/test_missing.py"
    policy = ".claude/skills/project_subsystems/adaptation.json"
    files = {
        tool: "sensor = True\n",
        ".claude/tools/adapter.py": "import sensor\n",
        named: "", importer: "", mentioned: "INPUT = 'sensor.py'\n",
        declared: "", corpus: "",
        policy: ('{"proof_bindings": {".claude/data/options.json": ["test_declared.py", "test_missing.py"]},'
                 ' "proof_corpus": {"test_scan.py": [".claude/data"]}}'),
        **{f".claude/tests/test_ext.{ext}": "" for ext in ("py", "js", "mjs", "sh", "ps1")},
    }
    for rel, text in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "policy")
    (root / policy).write_text("{}", encoding="utf-8")
    (root / named).unlink()
    history = Catalog.open(View.revision(str(root), "HEAD"))
    index = Catalog.open(View.index(str(root)))
    local = Catalog.open(View.worktree(str(root)))
    return {
        "all five interpreter suffixes": set(history.proofs) & {p for p in files if '/test_ext.' in p}
        == {p for p in files if '/test_ext.' in p},
        "a mention neither selects nor ships": named in history.select([tool]).proofs
        and mentioned not in history.select([tool]).proofs and set(history.shipped_for(tool)) == {named, importer},
        "revision and index use their own policy and bytes": history.select([".claude/data/options.json"]).proofs
        == index.select([".claude/data/options.json"]).proofs == [declared, corpus]
        and not local.select([".claude/data/options.json"]).proofs and named in history.proofs and named not in local.proofs,
        "candidate states distinguish exclusion, missing declaration and unavailable checkout bytes":
        {c.proof_id: c.state for c in history.candidates([".claude/data/options.json"])}
        == {declared: "usable", corpus: "usable", missing: "missing"}
        and {c.proof_id: c.state for c in local.candidates([named])}.get(named) == "unavailable",
    }


def case_deleted_file(root):
    """A file deleted from the tree is still the module a proof imports: every view selects the proofs that load it,
    never one that only names it, and a file that was never deleted selects as before."""
    from _proof_runner.catalog import Catalog, View

    gone, kept = ".claude/tools/gone_tool.py", ".claude/tools/kept_tool.py"
    reaching = {
        ".claude/tests/test_uses_import.py": "import gone_tool\n",
        ".claude/tests/test_uses_from.py": "def case():\n    from gone_tool import x\n    return x\n",
        ".claude/tests/test_uses_module.py": "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'gone_tool'])\n",
    }
    files = {
        gone: "x = 1\n", kept: "y = 1\n", **reaching,
        ".claude/tests/test_name_only.py": "NAME = 'gone_tool.py'\n",
        ".claude/tests/test_uses_kept.py": "import kept_tool\n",
        ".claude/tests/test_unrelated.py": "import os\n",
    }
    for rel, text in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "fixture")
    _git(root, "rm", "-q", gone)
    staged = Catalog.open(View.index(str(root)))
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "delete")
    wanted = sorted(reaching)
    kept_hits = sorted(p for p in Catalog.open(View.worktree(str(root))).select([kept]).proofs)
    return {
        "a committed deletion selects the proofs that import or `-m` it":
        sorted(Catalog.open(View.worktree(str(root))).select([gone]).proofs) == wanted,
        "a staged deletion selects them from the index": sorted(staged.select([gone]).proofs) == wanted,
        "a deletion selects them at a revision (the close's view)":
        sorted(Catalog.open(View.revision(str(root), "HEAD")).select([gone]).proofs) == wanted,
        "`select_for` (--for, --proofs-for) selects them over a deleted path":
        sorted(Path(p).relative_to(root).as_posix() for p in ht.select_for(str(root), [gone])) == wanted,
        "a file never deleted selects as before": kept_hits == [".claude/tests/test_uses_kept.py"],
        "a deleted path beside a live one leaves the live one's proofs alone":
        sorted(Catalog.open(View.worktree(str(root))).select([gone, kept]).proofs) == sorted(
            [*wanted, ".claude/tests/test_uses_kept.py"]),
    }


def case_live_corpus_binds(root):
    """A proof that scans a live directory whole is selected by a file in it that the proof never names: the
    re-attach cap proof reads every `commands/*.md`, so editing one must select it."""
    from _proof_runner.catalog import Catalog, View

    files = {
        ".claude/commands/one.md": "a\n",
        ".claude/commands/two.md": "b\n",
        ".claude/tests/test_skill_bodies_under_reattach_cap.py": "",
        ".claude/tests/test_unrelated.py": "",
    }
    for rel, text in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8", newline="\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "fixture")
    got = sorted(Catalog.open(View.worktree(str(root))).select([".claude/commands/one.md"]).proofs)
    return {"a changed command selects the re-attach cap proof, which scans commands/ whole":
            got == [".claude/tests/test_skill_bodies_under_reattach_cap.py"]}


def case_corpus_rows_bind_what_proofs_read(root):
    """A corpus row names the files its proof reads, so selection takes an edit the proof can
    judge and skips one it cannot. The census reads the CLAUDE chain and the loaded doctrine, reads every
    `tools/*.py` for a selector catalog and runs the hooks; it reads nothing under scripts/ or plans/ and no
    top-level file outside the CLAUDE chain."""
    from _proof_runner.catalog import Catalog, View

    census = ".claude/tests/test_load_census_live_budgets.py"
    reads = [".claude/CLAUDE.core.md", ".claude/commands/one.md", ".claude/tools/sensor.py"]
    skips = [".claude/scripts/helper.py", ".claude/plans/p.md", ".claude/harness-goal.md"]
    for rel in [census, *reads, *skips]:
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("x = 1\n" if rel.endswith(".py") and rel != census else "", encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "fixture")
    view = View.worktree(str(root))
    got = Catalog.open(view).bindings(reads + skips)
    return {
        "a CLAUDE chain, command or tools/ edit selects the census": all(census in got[rel] for rel in reads),
        "a scripts/, plans/ or non-CLAUDE top-level edit does not select the census":
            not any(census in got[rel] for rel in skips),
    }


def case_layer_defaults_reach_every_view(root):
    """A row a layer's defaults file ships binds and scans in every view the way a row of the project's
    `adaptation.json` does, and the two files' rows for one proof or file union."""
    from _proof_runner.catalog import Policy, View

    skills = ".claude/skills/project_subsystems/"
    files = {
        skills + "adaptation.coding.defaults.json": json.dumps({
            "proof_bindings": {".claude/data/options.json": ["test_shipped.py"]},
            "proof_corpus": {"test_scan.py": [".claude/data"]},
            "proof_heavy": {"test_report.py": "a report"}}),
        skills + "adaptation.json": json.dumps({
            "proof_bindings": {".claude/data/options.json": ["test_own.py"]},
            "proof_heavy": {"test_own_report.py": "own"}}),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "policy")
    got = {}
    for name, view in (("revision", View.revision(str(root), "HEAD")), ("index", View.index(str(root))),
                       ("worktree", View.worktree(str(root)))):
        policy = Policy.read(view)
        got[name] = (policy.declared, policy.corpus, sorted(policy.heavy))
    want = ({".claude/data/options.json": ["test_shipped.py", "test_own.py"]}, {"test_scan.py": (".claude/data",)},
            ["test_own_report.py", "test_report.py"])
    return {**{f"the {name} view reads the layer defaults and the project rows together": value == want
               for name, value in got.items()},
            "a workflow edit selects the proof that reads every workflow: its corpus row ships in the catalog":
            catalog_in_corpus(".claude/workflows/dispatch.js", "test_native_caller_contracts.py"),
            "a program file no proof names selects the proof that reads every program file":
            all(catalog_in_corpus(f".claude/{folder}/new_one.py", "test_spawn_stdin.py") for folder in ("hooks", "tools", "scripts"))}


def catalog_in_corpus(rel, proof):
    from _proof_runner import catalog

    return catalog.in_corpus(rel, catalog.CORPUS.get(proof, ()))


def main() -> int:
    failures = 0
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMP")) as tmp:
        root = Path(tmp)
        for rel, text in FILES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8", newline="\n")
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-q", "-m", "fixture")

        saved = dict(ht.PROOF_BINDINGS)
        ht.PROOF_BINDINGS[DECLARED] = ["test_declared_by_row.py"]
        try:
            got = {t: sorted(os.path.basename(p) for p in v)
                   for t, v in ht.bindings(str(root), [TARGET, DATA, JS_TARGET, DECLARED, WORKFLOW, *PLANTED]).items()}
        finally:
            ht.PROOF_BINDINGS.clear()
            ht.PROOF_BINDINGS.update(saved)

        cases = [
            ("imports, a function-local `from` and a `-m` module select, and nothing else does",
             got[TARGET] == ["test_from_import.py", "test_imports.py", "test_module.py"]),
            ("a data file selects the proofs whose code names it, never a comment or a longer name",
             got[DATA] == ["test_mentions.py"]),
            ("a workflow file a proof names selects it", got[WORKFLOW] == ["test_reads_workflow.py"]),
            ("a name every planted repository writes its own copy of selects nothing",
             all(got[rel] == [] for rel in PLANTED)),
            ("a JS `require` without the extension selects the module, a commented one nothing",
             got[JS_TARGET] == ["requires_test.js"]),
            ("a declared binding adds to the import rule",
             got[DECLARED] == ["test_declared_by_row.py", "test_imports_declared.py"]),
        ]
        for label, ok in cases:
            print(("ok   " if ok else "FAIL ") + label + ("" if ok else "   bound=%s" % got))
            failures += not ok
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMP")) as tmp:
        root = Path(tmp)
        _git(root, "init", "-q")
        try:
            decisions = case_catalog_views(root)
        except ModuleNotFoundError as exc:
            decisions = {f"catalog views: {exc}": False}
        for label, ok in decisions.items():
            print(("ok   " if ok else "FAIL ") + label)
            failures += not ok
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMP")) as tmp:
        root = Path(tmp)
        _git(root, "init", "-q")
        for label, ok in case_deleted_file(root).items():
            print(("ok   " if ok else "FAIL ") + label)
            failures += not ok
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMP")) as tmp:
        root = Path(tmp)
        _git(root, "init", "-q")
        for label, ok in case_live_corpus_binds(root).items():
            print(("ok   " if ok else "FAIL ") + label)
            failures += not ok
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMP")) as tmp:
        root = Path(tmp)
        _git(root, "init", "-q")
        for label, ok in case_corpus_rows_bind_what_proofs_read(root).items():
            print(("ok   " if ok else "FAIL ") + label)
            failures += not ok
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMP")) as tmp:
        root = Path(tmp)
        _git(root, "init", "-q")
        for label, ok in case_layer_defaults_reach_every_view(root).items():
            print(("ok   " if ok else "FAIL ") + label)
            failures += not ok
    print("%d failure(s)" % failures if failures else "all cases pass")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
