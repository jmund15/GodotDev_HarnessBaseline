"""Proof for the references `rules/harness_tooling.md` delivers by `path:` and `read:` keys (`reference/rules/harness_*.md`).

Each declared key delivers its reference whole on a Read of a file it names and delivers nothing on a lookalike. The
declared keys of those references equal `PLANTED_KEYS`, the table the census reads, so a key added without a case
fails here. The references one Read delivers together fit one hook value, because a unit that does not fit drops
whole and reaches the agent late.

    python3 .claude/tests/test_reach_harness_tooling.py
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _reach_plant import Plant  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
ROOT = os.path.dirname(CLAUDE)
RULES_REF = ".claude/reference/rules/"

# reference -> {key: (a Read that must deliver it, a Read matching no key of this reference)}
CASES = {
    "harness_land_and_close.md": {
        ("path", ".claude/scripts/land_run.ps1"): (".claude/scripts/land_run.ps1", ".claude/scripts/land_run.txt"),
        ("path", ".claude/scripts/main_check.py"): (".claude/scripts/main_check.py", ".claude/scripts/main_check.txt"),
        ("path", ".claude/tools/gate_cadence.py"): (".claude/tools/gate_cadence.py", ".claude/tools/gate_cadence.txt"),
        ("path", ".github/workflows/land.yml"): (".github/workflows/land.yml", ".github/workflows/census.yml"),
        ("path", ".github/workflows/main_check*.yml"): (".github/workflows/main_check_full.yml",
                                                        ".github/workflows/census.yml"),
        ("read", "main-check-report"): (".claude/scratch/main_check/run1/gate_1.log",
                                        ".claude/scratch/other_run/gate_1.log"),
    },
    "harness_close_results.md": {
        ("path", ".claude/scripts/harness_tests.py"): (".claude/scripts/harness_tests.py",
                                                       ".claude/scripts/harness_tests.txt"),
    },
    "harness_machine_slots.md": {
        ("path", ".claude/tools/machine_slots.py"): (".claude/tools/machine_slots.py", ".claude/tools/machine_slots.txt"),
        ("path", ".claude/scripts/_slot_bootstrap/**"): (".claude/scripts/_slot_bootstrap/bash_slots.sh",
                                                         ".claude/scripts/_slot_bootstrap_x/bash_slots.txt"),
        ("path", ".claude/tests/test_machine_slots.py"): (".claude/tests/test_machine_slots.py",
                                                          ".claude/tests/test_machine_slots.txt"),
        ("path", ".claude/tools/semantic_search_idle_proxy.mjs"): (".claude/tools/semantic_search_idle_proxy.mjs",
                                                                   ".claude/tools/semantic_search_idle_proxy.txt"),
        ("path", ".claude/scripts/local_llama_sidecar.sh"): (".claude/scripts/local_llama_sidecar.sh",
                                                             ".claude/scripts/local_llama_sidecar.txt"),
    },
    "harness_proof_cost.md": {
        ("path", ".claude/tests/**"): (".claude/tests/test_anything.py", ".claude/testsuite/test_anything.txt"),
        ("path", ".claude/scripts/_proof_runner/**"): (".claude/scripts/_proof_runner/deadline.py",
                                                       ".claude/scripts/_proof_runner_x/deadline.txt"),
        ("path", ".claude/tools/gate_growth.py"): (".claude/tools/gate_growth.py", ".claude/tools/gate_growth.txt"),
    },
    "harness_windows_scripts.md": {
        ("path", ".claude/scripts/**/*.ps1"): (".claude/scripts/sub/planted_script.ps1", ".claude/scripts/sub/planted_script.txt"),
        ("path", ".claude/scripts/**/*.sh"): (".claude/scripts/sub/planted_launch.sh", ".claude/scripts/sub/planted_launch.txt"),
        ("path", ".claude/workflows/**"): (".claude/workflows/dispatch.js", ".claude/workflow/dispatch.txt"),
        ("path", ".claude/hooks/bash_backslash_fidelity.py"): (".claude/hooks/bash_backslash_fidelity.py",
                                                               ".claude/hooks/bash_backslash_fidelity.txt"),
        ("path", ".claude/hooks/workflow_script_lf_guard.py"): (".claude/hooks/workflow_script_lf_guard.py",
                                                                ".claude/hooks/workflow_script_lf_guard.txt"),
    },
    "harness_python_state_and_paths.md": {
        ("path", ".claude/hooks/**/*.py"): (".claude/hooks/_state_x.py", ".claude/hooks/_state_x.txt"),
        ("path", ".claude/tools/**/*.py"): (".claude/tools/sub/x.py", ".claude/tools/sub/x.txt"),
        ("path", ".claude/scripts/**/*.py"): (".claude/scripts/sub/x.py", ".claude/scripts/sub/x.txt"),
    },
}
PLANTED_KEYS = tuple(key for keys in CASES.values() for key in keys)

# Reads that match more than one of these references, whose units must fit one value together.
OVERLAPS = (".claude/scripts/harness_tests.py", ".claude/scripts/main_check.py", ".claude/scripts/land_run.ps1",
            ".claude/tests/test_machine_slots.py", ".claude/scripts/_proof_runner/deadline.py",
            ".claude/scripts/_slot_bootstrap/sitecustomize.py", ".claude/hooks/workflow_script_lf_guard.py",
            ".claude/scripts/sub/planted_launch.sh")


def _text(name):
    with open(os.path.join(ROOT, RULES_REF, name), encoding="utf-8", newline="") as fh:
        return fh.read()


def _title(name):
    return next(line for line in _text(name).splitlines() if line.startswith("# "))


def _plant():
    plant = Plant()
    for name in CASES:
        plant.write(RULES_REF + name, _text(name))
    return plant


def _read(plant, rel):
    """The context a whole Read of `rel` draws through the real `post_read_dispatch.py`, in a fresh context window."""
    plant.sid = str(uuid.uuid4())
    plant.write(rel, "planted\n")
    response = {"file": {"startLine": 1, "numLines": 10, "totalLines": 10}}
    payload = plant.payload("Read", {"file_path": plant.path(rel)}, tool_response=response)
    code, out, err = plant.run_hook("post_read_dispatch.py", payload)
    assert code == 0, err
    return out.get("additionalContext", "")


def test_each_declared_key_delivers_its_reference_on_a_matching_read_and_nothing_on_a_lookalike():
    plant = _plant()
    for name, keys in CASES.items():
        title = _title(name)
        for key, (hit, miss) in keys.items():
            assert title in _read(plant, hit), (name, key, hit)
            assert title not in _read(plant, miss), (name, key, miss)


def test_the_declared_keys_are_exactly_the_planted_keys():
    sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
    import _reach
    declared = {}
    for name in CASES:
        parsed = _reach.parse_declaration(_text(name))
        assert parsed and parsed[0], name
        declared[name] = set(parsed[1])
    assert declared == {name: set(keys) for name, keys in CASES.items()}, declared


def test_the_references_one_read_delivers_together_fit_one_value():
    sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
    import _reach
    from _hook_parts import HOOK_TEXT_CAP
    decls = [d for d in _reach.declared(ROOT) if d.path.startswith(RULES_REF)]
    assert {os.path.basename(d.path) for d in decls} >= set(CASES), [d.path for d in decls]
    for rel in OVERLAPS:
        matched = _reach.keyed(decls, "path", [rel])
        lengths = [len(_reach._unit(ROOT, d).text) for d in matched]
        assert _reach.fit(lengths, HOOK_TEXT_CAP) == list(range(len(lengths))), (rel, lengths)


def main():
    names = sorted(name for name in globals() if name.startswith("test_"))
    failed = []
    for name in names:
        try:
            globals()[name]()
            print("ok   ", name)
        except Exception as exc:  # noqa: BLE001 - report every case
            import traceback
            traceback.print_exc()
            print("FAIL ", name, "-", type(exc).__name__, exc)
            failed.append(name)
    if failed:
        print("\n%d FAILED" % len(failed))
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
