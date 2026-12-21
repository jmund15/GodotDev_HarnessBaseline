"""One AST walk of a Python module's imports, read by the gate's code-set derivation and by the proof fixtures.

`hooks/_gate_code.py` must include every module the gate's own code imports, or a change to a helper leaves the
gate's execution identity unchanged. `tests/_module_closure.py` copies a scratch `.claude` tree's modules by
following the same imports. One walk serves both, so the two answers cannot drift.

An import is followed when it is at module level (inside `if`/`try`/class bodies too, not inside a function), and a
`from pkg import name` also names `pkg.name`. A `_helper.py` file name a module mentions anywhere is followed too
(`_hook_state` loads `_file_lock.py` so, inside a function). A function-level import is a lazy, optional path:
following it would pull most of the tree in through one rarely-run branch. A caller that keys a cache on every module
its code can import passes `lazy=True`, which follows those function-level imports too.
"""
import ast
import re
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
SEARCH = ("hooks", "tools", "scripts")
_HELPER_FILE = re.compile(r"_\w+\.py")


def module_imports(source, lazy=False):
    """Each dotted module name `source` imports (at module level, or anywhere with `lazy`), a `from pkg import name`
    also naming `pkg.name`, plus each `_helper.py` file name it mentions anywhere. Raises `SyntaxError` when `source`
    does not parse."""
    tree = ast.parse(source)
    names = [node.value[:-3] for node in ast.walk(tree)
             if isinstance(node, ast.Constant) and isinstance(node.value, str) and _HELPER_FILE.fullmatch(node.value)]
    todo = list(tree.body)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.append(node.module)
            names.extend("%s.%s" % (node.module, alias.name) for alias in node.names)
        elif lazy or not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            todo.extend(ast.iter_child_nodes(node))
    return names


def imports(source_file, lazy=False):
    """`module_imports` of the file at `source_file`; an undecodable byte reads as U+FFFD."""
    return module_imports(Path(source_file).read_text(encoding="utf-8", errors="replace"), lazy=lazy)


def module_file(claude, parts):
    """The `.claude`-relative file a dotted module name resolves to under SEARCH, or None for anything else."""
    for top in SEARCH:
        base = Path(claude) / top
        for stop in range(len(parts), 0, -1):
            path = base.joinpath(*parts[:stop])
            for candidate in (path.with_suffix(".py"), path / "__init__.py"):
                if candidate.is_file():
                    return candidate
    return None


def closure(entries, claude=CLAUDE, omit=(), skip_unreadable=False, lazy=False):
    """The `.claude`-relative POSIX paths of `entries` and everything they import, sorted. An entry that cannot be read
    raises `OSError`, or with `skip_unreadable` is left out and the walk goes on; a file that does not parse raises
    `SyntaxError`. `lazy` follows function-level imports too."""
    claude, found, todo = Path(claude), set(), [Path(claude) / entry for entry in entries]
    while todo:
        path = todo.pop()
        rel = path.relative_to(claude).as_posix()
        if rel in found:
            continue
        try:
            names = imports(path, lazy=lazy)
        except OSError:
            if not skip_unreadable:
                raise
            continue
        found.add(rel)
        for name in names:
            target = module_file(claude, name.split("."))
            if target and target.name not in omit:
                todo.append(target)
                if target.name != "__init__.py" and (target.parent / "__init__.py").is_file() \
                        and target.parent.parent.name in SEARCH:
                    todo.append(target.parent / "__init__.py")
    return sorted(found)
