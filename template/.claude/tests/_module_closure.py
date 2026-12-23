"""Copy a scratch `.claude` tree's modules by entry point: each entry plus every sibling module it imports.

The import walk has one owner, `hooks/_import_closure.py`, because the gate's code-set derivation reads the same
graph. This module keeps the fixture names its proofs import and adds `copy_closure`, which lands the walked files
in a scratch tree. `copy_closure` names only the entries and follows their imports (a module under `hooks/`, `tools/`
or `scripts/`, or a package there such as `scripts/_proof_runner/`), so the set stays whole when a listed module
gains a sibling import. A fixture that proves a module degrades without a sibling passes that sibling in `omit`,
which is then neither copied nor followed.
"""
import shutil
import sys
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLAUDE / "hooks"))
from _import_closure import SEARCH, closure, imports, module_file, module_imports  # noqa: E402,F401

__all__ = ["CLAUDE", "SEARCH", "closure", "copy_closure", "imports", "module_file", "module_imports"]

# The names the earlier fixture exposed for its proofs.
_imports = imports
_module_file = module_file


def copy_closure(claude_dir, *entries, src=CLAUDE, omit=(), with_entries=True, flat=False):
    """Copy `entries` (`.claude`-relative, e.g. "hooks/_dispatch_checks.py") and their import closure from `src` to the
    same relative paths under `claude_dir`; `with_entries=False` copies only what they import, for a fixture that
    plants its own copy of an entry; `flat=True` puts every file directly in `claude_dir`, for a fixture that stages
    a tool and its siblings in one folder. Returns the paths copied."""
    paths = [rel for rel in closure(entries, src, omit) if with_entries or rel not in entries]
    for rel in paths:
        target = Path(claude_dir) / (Path(rel).name if flat else rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(src) / rel, target)
    return paths
