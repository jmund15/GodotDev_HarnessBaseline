#!/usr/bin/env python3
"""
Gate: every `[GlobalClass]` Resource of the project and its framework carries `[Tool]`.

The editor loads a non-`[Tool]` Resource as a bare `Godot.Resource`, so a typed `[Export]` that holds one throws
InvalidCastException in the editor only, where no runtime test can see it. The policy and what this static check cannot
see: `skills/architecture_philosophy/reference/tool_attribute_policy.md`.

Each run also rewrites `hooks/tool_resource_classes.txt`, the Resource class names `pattern_enforcer.py` reads. With a
submodule not checked out it judges nothing and exits 1, because a class whose base lives there does not read as a Resource.

Usage:
  python3 tool_cascade_audit.py                 # exit 1 and name each class that lacks [Tool], else exit 0
  python3 tool_cascade_audit.py --root <dir>    # override project root (default: cwd up to repo)
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _cs_files import cs_files  # noqa: E402
from _checkout_root import repo_arg  # noqa: E402

CLASS_DECL_RE = re.compile(
    r"^\s*(?:public|internal|private|protected|abstract|sealed|static|partial|new|file|\s)*"
    r"\b(?:class|struct|record)\s+([A-Za-z_]\w*)"
    r"\s*(<[^>{]*>)?"           # group 2: optional generic params (captured for exclusion)
    r"\s*(?::\s*([^{]+?))?\s*(?:where\b[^{\n]*)?(?:[{;/].*)?$",   # group 3: base list; a body or comment may follow
    re.MULTILINE,
)
# Attribute line: starts (after whitespace) with '[' — this anchor excludes the
# `<c>[GlobalClass, Tool]</c>` doc-comment false positives (those start with /// or *).
ATTR_LINE_RE = re.compile(r"^\s*\[")
TOOL_TOKEN_RE = re.compile(r"(?<![A-Za-z_])Tool(?![A-Za-z_])")          # 'Tool' not 'ToolButton'
GLOBALCLASS_TOKEN_RE = re.compile(r"(?<![A-Za-z_])GlobalClass(?![A-Za-z_])")


_SKIP_DIRS = {".godot", ".claude", ".git", "obj", "bin", "TestResults",
              ".search-index", "gdunit4_testadapter_v5", "script_templates"}


def iter_cs_files(root: str):
    for path, _rel in cs_files(root, _SKIP_DIRS):
        if not path.name.endswith(".generated.cs"):
            yield str(path)


def split_bases(base_str: str):
    """Split a ': A, B<C,D>, E' base list into top-level identifiers (generic-aware)."""
    if not base_str:
        return []
    bases, depth, cur = [], 0, []
    for ch in base_str:
        if ch == "<":
            depth += 1
            cur.append(ch)
        elif ch == ">":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            bases.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        bases.append("".join(cur).strip())
    # Strip generic args: 'Base<T>' -> 'Base'; namespace 'A.B.Base' -> 'Base'.
    out = []
    for b in bases:
        b = b.split("<")[0].strip()
        b = b.split(".")[-1].strip()
        if b:
            out.append(b)
    return out


def in_project(rel_path: str) -> bool:
    """False for tests and addons, whose classes the policy does not gate. The Jmodot submodule has no gate of its own."""
    p = "/" + rel_path.replace("\\", "/")
    return not any(f"/{d}/" in p for d in ("Tests", "addons"))


def parse_files(root: str):
    """types[name] = one entry per class name, merged across partials."""
    types = {}
    for path in iter_cs_files(root):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            continue
        rel = os.path.relpath(path, root)
        lines = content.split("\n")
        project = in_project(rel)

        for m in CLASS_DECL_RE.finditer(content):
            name = m.group(1)
            bases = split_bases(m.group(3) or "")
            line_idx = content.count("\n", 0, m.start())
            # Attribute block = consecutive attribute/comment/blank lines directly above.
            attrs = []
            i = line_idx - 1
            while i >= 0:
                ln = lines[i]
                stripped = ln.strip()
                if ATTR_LINE_RE.match(ln):
                    attrs.append(stripped)
                    i -= 1
                elif stripped == "" or stripped.startswith("//") or stripped.startswith("/*") \
                        or stripped.startswith("*") or stripped.startswith("///"):
                    i -= 1
                else:
                    break
            attr_block = " ".join(attrs)
            has_tool = bool(TOOL_TOKEN_RE.search(attr_block))
            has_gc = bool(GLOBALCLASS_TOKEN_RE.search(attr_block))

            entry = types.get(name)
            if entry is None:
                types[name] = {"rel": rel, "project": project, "bases": bases, "has_tool": has_tool,
                               "has_globalclass": has_gc, "decl_lines": [(rel, line_idx)]}
                continue
            entry["has_tool"] = entry["has_tool"] or has_tool
            entry["has_globalclass"] = entry["has_globalclass"] or has_gc
            entry["bases"] += [b for b in bases if b not in entry["bases"]]
            entry["decl_lines"].append((rel, line_idx))
            # A gated path wins over a test or addon one.
            if project and not entry["project"]:
                entry["rel"], entry["project"] = rel, True
    # `FooAttribute : Attribute` is a C# attribute that collides by simple name with Jmodot's `Attribute` Resource.
    for name, entry in types.items():
        entry["is_attr"] = name.endswith("Attribute") and name != "Attribute" and "Attribute" in entry["bases"]
    return types


def is_resource(name, types, memo):
    """True when `Resource` is an ancestor of `name`."""
    if name == "Resource":
        return True
    if name not in memo:
        memo[name] = False  # guard against inheritance cycles
        entry = types.get(name)
        if entry is not None and not entry["is_attr"]:
            memo[name] = any(is_resource(b, types, memo) for b in entry["bases"])
    return memo[name]


def missing_tool(types):
    """Gated [GlobalClass] Resources that lack [Tool]."""
    memo = {}
    return sorted(n for n, e in types.items()
                  if e["project"] and e["has_globalclass"] and not e["has_tool"] and is_resource(n, types, memo))


def write_resource_allowlist(root, types):
    """Write newline-separated names of all Resource-rooted classes to
    .claude/hooks/tool_resource_classes.txt — the edit-time hook's allowlist for detecting
    that a class's declared base is a Resource (direct or via a Resource subclass). Lives in
    .claude/hooks/ (committed, gate-regenerated — same pattern as regression_baseline.json)
    so the hook is functional on a fresh checkout, not just after a local audit run."""
    out_dir = os.path.join(root, ".claude", "hooks")
    os.makedirs(out_dir, exist_ok=True)
    memo = {}
    names = sorted(n for n in types if is_resource(n, types, memo))
    header = ("# Resource-rooted class names — generated by tool_cascade_audit.py.\n"
              "# Consumed by pattern_enforcer.py to flag a [GlobalClass] Resource missing\n"
              "# [Tool] at edit time. Refresh by re-running the audit. Do not hand-edit.\n")
    with open(os.path.join(out_dir, "tool_resource_classes.txt"), "w",
              encoding="utf-8", newline="\n") as f:
        f.write(header + "\n".join(names) + "\n")


def empty_submodules(root):
    """Paths `.gitmodules` declares that hold no file here."""
    try:
        with open(os.path.join(root, ".gitmodules"), encoding="utf-8") as f:
            paths = re.findall(r"^\s*path\s*=\s*(.+?)\s*$", f.read(), re.MULTILINE)
    except FileNotFoundError:
        return []
    return [p for p in paths if not os.path.isdir(os.path.join(root, p)) or not os.listdir(os.path.join(root, p))]


def main():
    repo = repo_arg(sys.argv)
    if repo:
        os.chdir(repo)
    args = sys.argv[1:]
    root = os.getcwd()
    if "--root" in args:
        root = os.path.abspath(args[args.index("--root") + 1])
    else:
        # Walk up to the repo root (dir containing project.godot).
        d = os.getcwd()
        while d != os.path.dirname(d):
            if os.path.exists(os.path.join(d, "project.godot")):
                root = d
                break
            d = os.path.dirname(d)

    empty = empty_submodules(root)
    if empty:
        print("Not audited: %s is not checked out. Run `git submodule update --init %s`." % (", ".join(empty), " ".join(empty)))
        return 1
    types = parse_files(root)
    write_resource_allowlist(root, types)
    flagged = missing_tool(types)
    print(f"[GlobalClass] Resources lacking [Tool]: {len(flagged)}")
    for name in flagged:
        print(f"  {name}  ({types[name]['rel']})")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
