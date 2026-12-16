"""Proof: a proof is selected by what its code reaches, never by prose.

`bindings` binds a changed file to a proof whose runnable text names it (a path it runs or reads, a string it
passes) or whose code loads it (an import, a `-m` module, a JS `require`). A comment or docstring that names the
file runs nothing, so it selects nothing: a runner edit used to select every proof that named the runner in prose.
A file whose text does not tokenize keeps its whole text, so a mention there still selects.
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

FILES = {
    TARGET: "x = 1\n",
    DATA: "{}\n",
    JS_TARGET: "module.exports = {};\n",
    DECLARED: "y = 1\n",
    # Real dependencies.
    ".claude/tests/test_imports.py": "import sys\nsys.path.insert(0, 'tools')\nimport target\n",
    ".claude/tests/test_from_import.py": "def case():\n    from target import x\n    return x\n",
    ".claude/tests/test_runs.py": ("import os, subprocess, sys\n"
                                   "subprocess.run([sys.executable, os.path.join('tools', 'target.py')])\n"),
    ".claude/tests/test_module.py": "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'target'])\n",
    ".claude/tests/test_reads.py": "import json\nDATA = json.load(open('data/target_data.json'))\n",
    ".claude/tests/test_names_in_code.py": "NAMES = ['target.py', 'target_data.json']\n",
    ".claude/tests/test_runs.sh": "#!/bin/bash\npython3 .claude/tools/target.py\n",
    ".claude/tests/requires_test.js": "const m = require('../tools/target_mod');\n",
    ".claude/tests/test_imports_declared.py": "import declared\n",
    ".claude/tests/test_names_declared.py": "FIXTURE = 'declared.py'\n",
    ".claude/tests/test_broken.py": "# target.py\ndef broken(:\n",
    # Prose mentions only.
    ".claude/tests/test_comment.py": "# reads target.py and data/target_data.json\nx = 1  # target_mod.js\n",
    ".claude/tests/test_docstring.py": ('"""Proves target.py against target_data.json and target_mod.js."""\n'
                                        "def case():\n    '''target.py'''\n    return 1\n"),
    ".claude/tests/test_comment.sh": "#!/bin/bash\n# runs target.py on target_data.json\ntrue\n",
    ".claude/tests/comment_test.js": "// loads target_mod.js\n/* target_data.json\n   target.py */\nconst x = 1;\n",
    ".claude/tests/test_comment.ps1": "# target.py\n<#\ntarget_data.json\n#>\n$x = 1\n",
}


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def case_selection_writes_nothing(root):
    store = root / "legacy.json"
    store.write_bytes(b'{".claude/tests/test_imports.py": []}\n')
    before = store.read_bytes(), store.stat().st_mtime_ns
    layout = root / "per-proof"
    from unittest.mock import patch
    with patch.object(ht, "passes_path", return_value=str(store)), patch.object(
        ht, "pass_store_dir", return_value=str(layout)
    ), patch.object(ht, "case_passes_path", return_value=str(root / "no-cases.json")):
        selected = ht.select_for(str(root), [TARGET])
    return ("test_imports.py" in {Path(p).name for p in selected} and store.exists()
            and before == (store.read_bytes(), store.stat().st_mtime_ns) and not layout.exists())


def case_catalog_views(root):
    from _proof_runner.catalog import Catalog, View

    tool = ".claude/tools/sensor.py"
    named = ".claude/tests/test_sensor.py"
    importer = ".claude/tests/test_adapter.py"
    mentioned = ".claude/tests/test_weak.py"
    declared = ".claude/tests/test_declared.py"
    corpus = ".claude/tests/test_scan.py"
    missing = ".claude/tests/test_missing.py"
    excluded = ".claude/tests/test_excluded.py"
    policy = ".claude/skills/project_subsystems/adaptation.json"
    files = {
        tool: "sensor = True\n",
        ".claude/tools/adapter.py": "import sensor\n",
        named: "", importer: "", mentioned: "INPUT = 'sensor.py'\n",
        declared: "", corpus: "", excluded: "",
        policy: ('{"proof_bindings": {".claude/data/options.json": ["test_declared.py", "test_missing.py"]},'
                 ' "proof_corpus": {"test_scan.py": [".claude/data"]},'
                 ' "proof_excluded": {"test_excluded.py": "fixture"}}'),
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
        "weak mentions select and inherit but do not ship": {named, mentioned} <= set(history.select([tool]).proofs)
        and set(history.shipped_for(tool)) == {named, importer},
        "revision and index use their own policy and bytes": history.select([".claude/data/options.json"]).proofs
        == index.select([".claude/data/options.json"]).proofs == [declared, corpus]
        and not local.select([".claude/data/options.json"]).proofs and named in history.proofs and named not in local.proofs,
        "candidate states distinguish exclusion, missing declaration and unavailable checkout bytes":
        {c.proof_id: c.state for c in history.candidates([".claude/data/options.json", excluded])}
        == {declared: "usable", corpus: "usable", missing: "missing", excluded: "excluded"}
        and {c.proof_id: c.state for c in local.candidates([named])}.get(named) == "unavailable",
    }


def case_deleted_file(root):
    """A file deleted from the tree is still the file a proof imports or runs by path: every view selects the proofs
    whose code reaches it, never one that only names it in prose, and a file that was never deleted selects as before."""
    from _proof_runner.catalog import Catalog, View

    gone, kept = ".claude/tools/gone_tool.py", ".claude/tools/kept_tool.py"
    reaching = {
        ".claude/tests/test_uses_import.py": "import gone_tool\n",
        ".claude/tests/test_uses_from.py": "def case():\n    from gone_tool import x\n    return x\n",
        ".claude/tests/test_uses_path.py": ("import os, subprocess, sys\n"
                                            "subprocess.run([sys.executable, os.path.join('tools', 'gone_tool.py')])\n"),
        ".claude/tests/test_uses_module.py": "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'gone_tool'])\n",
    }
    files = {
        gone: "x = 1\n", kept: "y = 1\n", **reaching,
        ".claude/tests/test_prose_only.py": "# gone_tool.py\nx = 1\n",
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
        "a committed deletion selects the proofs that import, run or `-m` it":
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
    """A corpus row names the files its proof reads, so selection and the pass key take an edit the proof can
    judge and skip one it cannot. The census reads the CLAUDE chain and the loaded doctrine, reads every
    `tools/*.py` for a selector catalog and runs the hooks; it reads nothing under scripts/ or plans/ and no
    top-level file outside the CLAUDE chain."""
    from _proof_runner.catalog import Catalog, View
    from _proof_runner.evidence import Reach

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
    reach = Reach(view).reach(str(root / census))
    return {
        "a CLAUDE chain, command or tools/ edit selects the census": all(census in got[rel] for rel in reads),
        "a scripts/, plans/ or non-CLAUDE top-level edit does not select the census":
            not any(census in got[rel] for rel in skips),
        "the census pass key reads the CLAUDE chain and not scripts/":
            ".claude/CLAUDE.core.md" in reach and ".claude/scripts/helper.py" not in reach,
    }


def case_observed_reads_bind(root):
    """A module a proof reaches only through another module's import, here a function-level import of a hook the
    importer never names a path for, is bound by what the proof's recorded pass read; static binding stays one hop.
    A recorded read of another proof or of a data file binds nothing, and a proof with no recorded pass keeps the
    static rules alone. The rows come from the selected repository's own pass store, never the runner's."""
    from _proof_runner.evidence import pack_manifest

    hook, front, data = ".claude/hooks/back_guard.py", ".claude/tools/front.py", ".claude/data/front.json"
    reader, unrecorded = ".claude/tests/test_front.py", ".claude/tests/test_front_unrecorded.py"
    other = ".claude/tests/test_other.py"
    files = {
        hook: "def armed():\n    return True\n",
        front: "def mode():\n    import back_guard\n    return back_guard.armed()\n",
        data: "{}\n",
        reader: "import sys\nsys.path.insert(0, 'tools')\nimport front\n",
        unrecorded: "import sys\nsys.path.insert(0, 'tools')\nimport front\n",
        other: "import os\n",
    }
    for rel, text in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "fixture")
    store = Path(ht.pass_store_dir(str(root)))
    store.mkdir(parents=True)
    rows = {reader: [reader, front, hook], other: [other, reader, data]}
    for rel, reads in rows.items():
        row = {"okey": "k", "zm": pack_manifest({"files": reads})}
        (store / (rel.replace("/", "~") + ".json")).write_text(json.dumps({rel: [row]}), encoding="utf-8")
    got = {t: sorted(os.path.basename(p) for p in v) for t, v in ht.bindings(str(root), [hook, data, reader]).items()}
    selected = sorted(os.path.basename(p) for p in ht.select_for(str(root), [hook]))
    return {
        "a hook the proof's recorded pass imported through a function-level import selects the proof":
            "test_front.py" in got[hook] and selected == ["test_front.py"],
        "a proof with no recorded pass keeps static binding: the hook its import reaches two hops away binds nothing":
            "test_front_unrecorded.py" not in got[hook],
        "a recorded read of a data file or another proof binds nothing":
            "test_other.py" not in got[data] and "test_other.py" not in got[reader],
    }


def case_layer_defaults_reach_every_view(root):
    """A row a layer's defaults file ships binds, excludes and scans in every view the way a row of the project's
    `adaptation.json` does, and the two files' rows for one proof or file union."""
    from _proof_runner.catalog import Policy, View

    skills = ".claude/skills/project_subsystems/"
    files = {
        skills + "adaptation.coding.defaults.json": json.dumps({
            "proof_bindings": {".claude/data/options.json": ["test_shipped.py"]},
            "proof_corpus": {"test_scan.py": [".claude/data"]},
            "proof_excluded": {"test_report.py": "a report"}}),
        skills + "adaptation.json": json.dumps({
            "proof_bindings": {".claude/data/options.json": ["test_own.py"]},
            "proof_excluded": {"test_own_report.py": "own"}}),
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
        got[name] = (policy.declared, policy.corpus, sorted(policy.excluded))
    want = ({".claude/data/options.json": ["test_shipped.py", "test_own.py"]}, {"test_scan.py": (".claude/data",)},
            ["test_own_report.py", "test_report.py"])
    return {**{f"the {name} view reads the layer defaults and the project rows together": value == want
               for name, value in got.items()},
            "a workflow edit selects the proof that reads every workflow: its corpus row ships in the catalog":
            catalog_in_corpus(".claude/workflows/dispatch.js", "test_native_caller_contracts.py")}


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
        ht.PROOF_BINDINGS[DECLARED] = ["test_runs.py"]
        try:
            got = {t: sorted(os.path.basename(p) for p in v)
                   for t, v in ht.bindings(str(root), [TARGET, DATA, JS_TARGET, DECLARED]).items()}
        finally:
            ht.PROOF_BINDINGS.clear()
            ht.PROOF_BINDINGS.update(saved)

        def selects(t, name):
            return name in got[t]

        cases = [
            ("case_selection_writes_nothing", case_selection_writes_nothing(root)),
            ("an import selects the module it imports", selects(TARGET, "test_imports.py")),
            ("a function-local `from` import selects its module", selects(TARGET, "test_from_import.py")),
            ("a path the proof runs selects the script", selects(TARGET, "test_runs.py")),
            ("a `-m` module the proof runs selects the module", selects(TARGET, "test_module.py")),
            ("a data file the proof opens selects the proof", selects(DATA, "test_reads.py")),
            ("a name in a code string selects", selects(TARGET, "test_names_in_code.py") and
             selects(DATA, "test_names_in_code.py")),
            ("a shell proof's command line selects the script", selects(TARGET, "test_runs.sh")),
            ("a JS `require` without the extension selects the module", selects(JS_TARGET, "requires_test.js")),
            ("a file that does not tokenize keeps its whole text", selects(TARGET, "test_broken.py")),
            ("a declared binding replaces the naming rule, never the import rule",
             got[DECLARED] == ["test_imports_declared.py", "test_runs.py"]),
            ("a Python comment selects nothing", not any(selects(t, "test_comment.py") for t in got)),
            ("a docstring selects nothing", not any(selects(t, "test_docstring.py") for t in got)),
            ("a shell comment selects nothing", not any(selects(t, "test_comment.sh") for t in got)),
            ("a JS line or block comment selects nothing", not any(selects(t, "comment_test.js") for t in got)),
            ("a PowerShell line or block comment selects nothing", not any(selects(t, "test_comment.ps1") for t in got)),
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
        for label, ok in case_observed_reads_bind(root).items():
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
