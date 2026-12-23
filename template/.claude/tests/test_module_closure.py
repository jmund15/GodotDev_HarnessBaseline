"""Proof for tests/_module_closure.py: a fixture names its entry modules, and the copy follows their imports.

The fixtures that hand-listed their modules broke whenever a listed module gained a sibling import. A planted source
tree (`src=`) holds the shapes the real tree has: a chain of module-level imports across `hooks/` and `tools/`, a
`_helper.py` loaded by file name inside a function, a package under `scripts/`, a lazy function-level import, and a
module nobody imports.

    python3 -m pytest .claude/tests/test_module_closure.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _module_closure as mc  # noqa: E402

TREE = {
    "hooks/entry.py": "import sys\nimport _mid\nfrom adaptation import load\n",
    "hooks/_mid.py": "try:\n    import _leaf\nexcept ImportError:\n    _leaf = None\n\n\ndef lazy():\n    import _lazy_only\n",
    "hooks/_leaf.py": "def load_lock():\n    return '_lock.py'\n",
    "hooks/_lock.py": "",
    "hooks/_lazy_only.py": "",
    "hooks/_unrelated.py": "",
    "tools/adaptation.py": "from _proof_runner import attempt\nimport json\n",
    "scripts/_proof_runner/attempt.py": "",
    "scripts/_proof_runner/other.py": "",
}


def plant(tmp_path):
    for rel, text in TREE.items():
        path = tmp_path / "src" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path / "src"


def test_an_entry_brings_its_module_level_imports_across_hooks_tools_and_a_package(tmp_path):
    src = plant(tmp_path)
    assert mc.closure(["hooks/entry.py"], src) == [
        "hooks/_leaf.py", "hooks/_lock.py", "hooks/_mid.py", "hooks/entry.py",
        "scripts/_proof_runner/attempt.py", "tools/adaptation.py"]


def test_a_lazy_import_and_an_unrelated_module_are_not_copied(tmp_path):
    found = mc.closure(["hooks/entry.py"], plant(tmp_path))
    assert "hooks/_lazy_only.py" not in found and "hooks/_unrelated.py" not in found
    assert "scripts/_proof_runner/other.py" not in found


def test_a_fixture_that_drives_a_lazy_branch_names_that_module_as_an_entry(tmp_path):
    assert "hooks/_lazy_only.py" in mc.closure(["hooks/entry.py", "hooks/_lazy_only.py"], plant(tmp_path))


def test_omit_drops_a_sibling_and_everything_only_it_brought(tmp_path):
    found = mc.closure(["hooks/entry.py"], plant(tmp_path), omit=("_leaf.py",))
    assert "hooks/_leaf.py" not in found and "hooks/_lock.py" not in found and "hooks/_mid.py" in found


def test_skip_unreadable_walks_past_a_missing_entry_and_the_default_raises(tmp_path):
    src = plant(tmp_path)
    found = mc.closure(["hooks/absent.py", "hooks/entry.py"], src, skip_unreadable=True)
    assert "hooks/absent.py" not in found and "hooks/_leaf.py" in found
    try:
        mc.closure(["hooks/absent.py"], src)
    except OSError:
        pass
    else:
        raise AssertionError("a missing entry must raise without skip_unreadable")


def test_copy_lands_each_file_at_its_relative_path_and_returns_what_it_copied(tmp_path):
    src, dest = plant(tmp_path), tmp_path / "dest" / ".claude"
    copied = mc.copy_closure(dest, "hooks/entry.py", src=src)
    assert all((dest / rel).is_file() for rel in copied) and (dest / "tools" / "adaptation.py").is_file()
    assert not (dest / "hooks" / "_unrelated.py").exists()


def test_with_entries_false_leaves_the_fixtures_own_copy_of_the_entry_alone(tmp_path):
    src, dest = plant(tmp_path), tmp_path / "dest"
    mc.copy_closure(dest, "hooks/entry.py", src=src, with_entries=False)
    assert not (dest / "hooks" / "entry.py").exists() and (dest / "hooks" / "_mid.py").is_file()


def test_flat_stages_every_file_in_one_folder(tmp_path):
    src, dest = plant(tmp_path), tmp_path / "stage"
    mc.copy_closure(dest, "hooks/entry.py", src=src, flat=True)
    assert sorted(p.name for p in dest.iterdir()) == ["_leaf.py", "_lock.py", "_mid.py", "adaptation.py", "attempt.py",
                                                        "entry.py"]


def test_the_runner_closure_is_what_the_runner_loads_at_import():
    # The real tree: harness_tests.py imports these at module level; a new top-level import joins the set unedited.
    found = mc.closure(["scripts/harness_tests.py"])
    assert "scripts/harness_tests.py" in found and "hooks/_hook_state.py" in found and "tools/machine_slots.py" in found
    assert all((mc.CLAUDE / rel).is_file() for rel in found)


def _gate_tree(tmp_path):
    """A checkout whose gate loads a hook file by `Join-Path`, a static guard by its table, and each of those
    imports a private helper: the modules `dependencies()` must follow to name the code the gate runs."""
    import _gate_code

    root = tmp_path / "gate"
    # Entry names come from the module, so this pure-layer proof names no stack-layer script.
    first, *rest = _gate_code.ENTRYPOINTS
    files = {_gate_code.SCRIPTS + stem + ".ps1": "# planted: names no script\n" for stem in rest}
    files.update({
        _gate_code.SCRIPTS + first + ".ps1": ". (Join-Path $PSScriptRoot 'planted_guards.ps1')\n"
                                             ". (Join-Path $PSScriptRoot '../hooks/hook_entry.py')\n",
        ".claude/scripts/planted_guards.ps1": "$guards = [ordered]@{\n    planted = 'guard_entry.py'\n}\n",
        ".claude/hooks/guard_entry.py": "import _guard_helper\n",
        ".claude/hooks/_guard_helper.py": "x = 1\n",
        ".claude/hooks/hook_entry.py": "from _hook_helper import thing\n",
        ".claude/hooks/_hook_helper.py": "thing = 1\n",
    })
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_the_gate_code_set_follows_a_gate_hooks_module_level_imports(tmp_path):
    import _gate_code

    deps = _gate_code.dependencies(_gate_tree(tmp_path))
    assert deps is not None
    assert ".claude/hooks/hook_entry.py" in deps and ".claude/hooks/_hook_helper.py" in deps


def test_the_gate_code_set_follows_a_static_guards_module_level_imports(tmp_path):
    import _gate_code

    deps = _gate_code.dependencies(_gate_tree(tmp_path))
    assert deps is not None
    assert ".claude/hooks/guard_entry.py" in deps and ".claude/hooks/_guard_helper.py" in deps


def test_the_gate_code_set_is_read_from_the_entrypoints_own_lines(tmp_path):
    """A planted tree's set is exactly what its entrypoints load, so no list names a layer's file."""
    import _gate_code

    def write(rel, text, mode="w"):
        path = tmp_path / ".claude" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, mode, encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    # Keys are stems: the names are this tree's fixture data, never a citation of a shipped script.
    loads = {"verify": ". (Join-Path $PSScriptRoot 'Left.ps1')\n$tool = Join-Path $PSScriptRoot '../tools/Tool.py'\n",
             "run_test_suite": "$pins = @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.pin.ps1' -File)\n",
             "Left": "$deep = Join-Path $PSScriptRoot 'Deep.ps1'\n",
             "regression_gate": "$scripts = $PSScriptRoot\n. (Join-Path $scripts 'Right.ps1')\n"}
    entrypoints = [name + ".ps1" for name in _gate_code.ENTRYPOINTS]
    for name in entrypoints + ["Left.ps1", "Deep.ps1", "Right.ps1", "Loose.ps1", "Planted.pin.ps1"]:
        write("scripts/" + name, loads.get(name[:-4], "# planted: names no script\n"))
    for name, body in (("Tool.py", "import Helper\n"), ("Helper.py", "from extra import thing\n"),
                       ("extra.py", "thing = 1\n")):
        write("tools/" + name, body)
    # `Loose.ps1` is loaded by no entrypoint; `_gate_code.py` is the owner module the gate launches.
    assert _gate_code.dependencies(tmp_path) == (
        {".claude/scripts/" + name for name in entrypoints + ["Left.ps1", "Deep.ps1", "Right.ps1", "Planted.pin.ps1"]}
        | {".claude/tools/" + name for name in ("Tool.py", "Helper.py", "extra.py")}
        | {".claude/hooks/_gate_code.py"})

    # The guards a gate script runs from its own table and the project's `gate_guards` are code the gate runs.
    write("scripts/PlantedGuards.ps1", "$guards = [ordered]@{\n    nullstrip = 'table_guard.py'\n}\n")
    write("scripts/" + entrypoints[0], ". (Join-Path $PSScriptRoot 'PlantedGuards.ps1')\n", "a")
    write("hooks/table_guard.py", "x = 1\n")
    write("skills/project_subsystems/adaptation.json",
          json.dumps({"gate_guards": json.dumps({"planted": "planted_guard.py"})}))
    # A branch that adds a project guard holds the file in its own tree, not in the tree walked: it stays in the set,
    # so a consumer that hashes the set fails on it.
    assert {".claude/hooks/table_guard.py", ".claude/hooks/planted_guard.py"} <= _gate_code.dependencies(tmp_path)

    write("scripts/Right.ps1", ". (Join-Path $PSScriptRoot 'Gone.ps1')\n")
    assert _gate_code.dependencies(tmp_path) is None  # a load of a file the tree lacks reads unknown
