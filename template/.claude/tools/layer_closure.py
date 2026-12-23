#!/usr/bin/env python3
"""Layer closure: no shipped harness file depends on a file its layer's consumers do not receive.

The baseline ships in layers consumed as a prefix of pure -> coding -> godot. A file of layer X
reaches every consumer whose prefix holds X, and the smallest of those holds only X and the layers
below it. So a file closes when every file it cites, imports or executes is shipped at X or lower.

Dependencies read per file type:
- markdown: backticked `/command`, `skill`, `path/file.md` and `file.py` tokens, and relative
  `[text](path)` links resolved against the file's own directory, and memory slugs, bare or
  backticked, that name a file in the memory store or its archive; script paths in fenced blocks and in
  inline spans holding `$`, when the path starts `.claude/` after an optional `$CLAUDE_PROJECT_DIR/` or
  `$ROOT/` (a `$HOME/` or other-root path is not a project reference); and `preload: <path>` header lines
  (a lens template's doctrine file, relative to `.claude/`);
- python: imports outside a `try` that catches ImportError, string literals naming a `.py`/`.sh`/
  `.js`/`.ps1` file (in a test, only whitespace-free ones: a test's command line is fixture input), string
  literals that are wholly a `.md`/`.json` file name or path (a registry's filename; not in a test, whose
  literals are plant data), and bare string literals naming a sibling module (a sub-hook chain imported
  by name). A file importing `_optional_hooks` loads by name through it, so its names count as optional;
  `OPTIONAL_DATA` lists the sources that read their `.md`/`.json` literals but tolerate them absent. A literal
  naming a file the source does not read is no dependency: a piece of a path placed under a gitignored folder
  (`IGNORED_DIRS`, such as `HERE / "scratch" / "out.json"`), a path the source only writes (`open(p, "w")`,
  `p.write_text(...)`), and a name it only matches or mentions (`p == "x.md"`, `p in NAMES`, `NOTES[p]`, an
  f-string value), bound once and used no other way;
- shell, javascript, powershell: script paths outside comments (`#` lines and trailing `# ...`, and
  PowerShell `<# #>` blocks).

A "`<skill>` reference `<file>.md`" citation, or a bare "reference `<file>.md`" inside a skill, names
`.claude/skills/<skill>/reference/<file>.md` and is path-shaped.

Registration: a shipped hook `.claude/hooks/<name>.py` must satisfy one of these, else it is `unregistered`:
- a shipped `settings.base|coding|godot.json` of its layer or lower registers it;
- a shipped `.claude/scripts/` or `.claude/tools/` file of its layer or lower arms it: it invokes `hooks/<name>.py`
  through python, or joins that path to run it (a launcher's hook rows count; a bare path does not);
- a reached hook names it through a CHAIN literal, an import, an `_optional_hooks.load` argument or a bare
  string naming the sibling, the forms dispatchers load members by.

Two kinds are exempt: a `_` library, and a CLI tool, which is a source that reads no `stdin` because it handles no
hook payload (a `stdin=` keyword that detaches a child's stdin is no read).

A script name resolves to the shipped files with that basename, else the unshipped ones; a package
marker (`__init__.py`) names no file.

A bare word is a citation only when it names a shipped or local skill, command or memory. A path-shaped
token under a `.claude/` directory that nothing ships and no file on disk holds is `missing`. A cite
that resolves only to a local memory file is evidence a consumer may lack, never a dependency: no finding.
Runtime state the harness writes (GENERATED) is exempt.

    python3 .claude/tools/layer_closure.py --lock .claude/baseline.lock.json [--root .]
    python3 .claude/tools/layer_closure.py --manifest baseline.manifest.json --root template

Exit 0 closed, 1 findings, 2 unreadable input.
"""
from __future__ import annotations

import argparse
import ast
import collections
import fnmatch
import functools
import json
import os
import posixpath
import re
import sys
from dataclasses import dataclass
from pathlib import Path

LAYERS = ("pure", "coding", "godot")
ORDER = {name: rank for rank, name in enumerate(LAYERS)}
PREFIXES = tuple(LAYERS[:n] for n in range(1, len(LAYERS) + 1))
SHIPPED_STATUSES = {"tracked", "forked", "keep-tracked"}
MEMORY_DIR = ".claude/auto-memory/"
CLAUDE_DIRS = {"agents", "auto-memory", "commands", "guards", "hooks", "reference", "rules", "schemas",
               "scripts", "skills", "templates", "tests", "tools", "workflows"}
SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".ps1")
DOC_SUFFIXES = (".md", ".json") + SCRIPT_SUFFIXES
# Paths relative to .claude/ that exist in every consumer: the harness writes them at runtime, or the
# consumer owns its own copy (CLAUDE.md). Citing them is not a dangling reference.
GENERATED = (
    "CLAUDE.md", "baseline.lock.json", "settings.json", "settings.local.json", "worklog-pending.md",
    "orchestration_candidates.json", "eval_history.json",
    "self_evaluate_archive.json", "logs/*", "scratch/*", ".cache/*", "cache/*", "worktrees/*",
    "sessions/*", "state/*", "generated/*", "reference/godot_class_index.md", "plugins/*", "__*__/*",
    "tools/*.project.json",
    "skills/project_subsystems/reference/subsystem_details.md",
)
# Python sources whose string literals name a .md/.json file the source reads or hands on but tolerates absent
# (a read behind an existence check, a list it classifies, history pathspecs); a name it only matches or mentions
# needs no row (`_named_literals`). {source: (target fnmatch patterns relative to .claude/)}. A row is added only
# after reading the use.
OPTIONAL_DATA = {
    ".claude/tools/baseline_sync.py": ("*",),
    ".claude/tools/layer_closure.py": ("*",),
    ".claude/tests/test_layer_closure.py": ("tests/fixtures/evidence/*",),
    ".claude/tests/test_verify_claims.py": ("tests/fixtures/evidence/p19*", "tests/fixtures/evidence/oracle_labels.json"),
    ".claude/tools/lens.py": ("commands/agents/*_agents.md",),
    ".claude/tools/lens_briefs.py": ("commands/checklists/*.md",),
    ".claude/tools/mechanism_census.py": ("tools/identity_digests.json", "tools/layer_entries.json"),
    ".claude/tools/baseline_identity.py": ("tools/identity_digests.json",),
    ".claude/tools/review_ledger.py": ("skills/_brainstorm_shared/execution_depth.md",),
    ".claude/tools/workstation_profile.py": ("commands/workstation_setup.md",),
    ".claude/tools/semantic_search_idle_install.py": ("package.json",),
    ".claude/scripts/sync_plan_config.py": ("user_scope/*",),
    ".claude/tools/vault_sync.py": ("tools/vault_sync.project.json",),
    ".claude/hooks/vault_mirror_start.py": ("tools/vault_sync.project.json", "rules/vault_mirror.md"),
    ".claude/tools/sidecar_fanout.py": ("tests/fixtures/*",),
    ".claude/tools/subsys.py": ("skills/project_subsystems/reference/subsystem_details.md",),
    ".claude/tools/user_scope.py": ("user_scope/manifest.local.json",),
}
OPTIONAL_LOADER = "_optional_hooks"
PLACEHOLDERS = {"foo", "bar", "baz", "example", "slug", "name", "x", "y"}
FIXTURE_TREE = "/tests/fixtures/"


def _fixture(rel: str) -> bool:
    return FIXTURE_TREE in "/" + rel


SKIP_WALK = {".cache", "cache", "logs", "scratch", "worktrees", "sessions", "__pycache__", "plans", "work"}


@dataclass(frozen=True)
class Finding:
    source: str
    kind: str  # needs-<layer> | local-only | missing | unregistered
    target: str

    def render(self) -> str:
        return f"{self.source}: {self.kind} {self.target}"


def lock_layers(lock: dict) -> dict[str, str]:
    """relpath -> layer for every row the baseline ships to a consumer."""
    out = {}
    for rel, row in (lock.get("files") or {}).items():
        if row.get("status") in SHIPPED_STATUSES and row.get("layer") in ORDER:
            out[rel] = row["layer"]
    return out


def consumer_layers(lock: dict, manifest: dict | None) -> dict[str, str]:
    """What a consumer receives: the pinned baseline manifest (seed files included), overlaid by
    this project's shipped rows, whose lock layer is the intended one until they publish."""
    out = {}
    for rel, layer in manifest_layers(manifest or {}).items():
        out[rel if rel.startswith(".claude/") else ".claude/" + rel.split(".claude/", 1)[-1]] = layer
    out.update(lock_layers(lock))
    return out


def _cache_clone(root: Path) -> Path:
    """The sync engine's cache clone for `root`. A linked worktree has none of its own (the cache is
    gitignored), so it reads its main checkout's: the read is pinned by sha, so either clone serves the
    same bytes."""
    import subprocess
    rel = Path(".claude") / ".cache" / "baseline-repo"
    if (Path(root) / rel).is_dir():
        return Path(root) / rel
    common = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    return Path(common.stdout.strip()).parent / rel if common.returncode == 0 else Path(root) / rel


def pinned_manifest(root: Path, lock: dict) -> dict | None:
    """The manifest at the lock's pinned baseline commit, read from the sync engine's cache clone. A missing clone is
    made, and a pin the clone lacks fetched, from the baseline remote first."""
    import subprocess
    clone = _cache_clone(root)
    sha = lock.get("synced_commit")
    if not sha:
        return None
    if not clone.is_dir():
        # Imported here: baseline_sync imports this module.
        import baseline_sync
        try:
            baseline_sync.ensure_baseline(lock, clone.parents[2], None).close()
        except baseline_sync.BaselineError:
            return None
    def show():
        return subprocess.run(["git", "-C", str(clone), "show", f"{sha}:baseline.manifest.json"],
                              capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)

    shown = show()
    if shown.returncode != 0:
        try:
            subprocess.run(["git", "-C", str(clone), "fetch", "-q", "origin"], capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        shown = show()
    return json.loads(shown.stdout) if shown.returncode == 0 else None


def lock_checked(lock: dict) -> set[str]:
    """Rows whose shipped bytes are this project's bytes: a fork's local copy never ships."""
    return {rel for rel, row in (lock.get("files") or {}).items() if row.get("status") == "tracked"}


def manifest_layers(manifest: dict) -> dict[str, str]:
    return {entry["path"]: entry["layer"] for entry in manifest.get("files", []) if entry.get("layer") in ORDER}


def _generated(rel: str) -> bool:
    rel = rel[len(".claude/"):] if rel.startswith(".claude/") else rel
    return any(fnmatch.fnmatch(rel, pat) or rel == pat.rstrip("/*") for pat in GENERATED)


class Tree:
    def __init__(self, root: Path, layers: dict[str, str]):
        self.root = root
        self.layers = layers
        self._local: list[str] | None = None
        self.deps: set[str] = set()
        self.by_base: dict[str, list[str]] = {}
        for rel in layers:
            if _fixture(rel):
                continue
            self.by_base.setdefault(posixpath.basename(rel), []).append(rel)

    def on_disk(self, rel: str) -> bool:
        return (self.root / rel).exists()

    def is_file(self, rel: str) -> bool:
        return (self.root / rel).is_file()

    def local_with_suffix(self, suffix: str) -> list[str]:
        """Unshipped files under .claude/ ending in `suffix`; walked once, lazily."""
        if self._local is None:
            base = self.root / ".claude"
            self._local = []
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in SKIP_WALK]
                folder = Path(dirpath).relative_to(self.root).as_posix()
                for name in filenames:
                    rel = folder + "/" + name
                    if rel not in self.layers:
                        self._local.append(rel)
        return [rel for rel in self._local if rel.endswith(suffix) and not _fixture(rel)]

    def memories(self) -> dict[str, list[str]]:
        """Memory slug -> its files, shipped or local, from the memory store and its archive."""
        if not hasattr(self, "_memories"):
            self._memories = {}
            for rel in list(self.layers) + self.local_with_suffix(".md"):
                if re.fullmatch(r"\.claude/auto-memory/(archive/)?[^/]+\.md", rel):
                    self._memories.setdefault(posixpath.basename(rel)[:-3], []).append(rel)
        return self._memories

    def resolve(self, candidates) -> tuple[list[str], bool]:
        """(shipped matches, whether any candidate exists on disk). A directory resolves to the
        shipped files under it."""
        shipped = [c for c in candidates if c in self.layers]
        for c in candidates:
            if c not in self.layers and (self.root / c).is_dir():
                shipped.extend(rel for rel in self.layers if rel.startswith(c.rstrip("/") + "/"))
        return shipped, bool(shipped) or any(self.on_disk(c) for c in candidates)


def _judge(tree: Tree, source: str, candidates, display: str, *, path_shaped: bool) -> Finding | None:
    shipped, exists = tree.resolve(candidates)
    tree.deps.update(shipped)
    tree.deps.update(c for c in candidates if c not in shipped and not c.startswith(MEMORY_DIR) and tree.is_file(c))
    rank = ORDER[tree.layers[source]]
    if shipped:
        best = min(ORDER[tree.layers[c]] for c in shipped)
        if best > rank:
            target = min(shipped, key=lambda c: ORDER[tree.layers[c]])
            return Finding(source, "needs-" + LAYERS[best], target)
        return None
    if exists:
        if all(c.startswith(MEMORY_DIR) for c in candidates if tree.on_disk(c)):
            return None
        return Finding(source, "local-only", display)
    if path_shaped:
        return Finding(source, "missing", display)
    return None


def _doc_candidates(token: str, source_dir: str):
    if re.fullmatch(r"/[a-z][a-z0-9_]*", token):
        name = token[1:]
        return (f".claude/commands/{name}.md", f".claude/skills/{name}/SKILL.md"), False
    if re.fullmatch(r"[a-z][a-z0-9_]*", token):
        return (f".claude/skills/{token}/SKILL.md", f".claude/commands/{token}.md"), False
    if not re.fullmatch(r"[\w.-]+(/[\w.-]+)*/?", token) or not token.endswith(DOC_SUFFIXES):
        return None, False
    if "/" not in token:
        return ("@base:" + token,), False
    rel = token[len(".claude/"):] if token.startswith(".claude/") else token
    first = rel.split("/", 1)[0]
    if set(re.split(r"[/.]", rel)) & PLACEHOLDERS:
        return None, False
    if token.startswith("../") or token.startswith("./"):
        return (posixpath.normpath(posixpath.join(source_dir, token)),), False
    cands = (f".claude/{rel}", f".claude/skills/{rel}", f".claude/auto-memory/{rel}",
             f".claude/auto-memory/archive/{rel}", posixpath.normpath(posixpath.join(source_dir, rel)),
             "@suffix:" + rel)
    return cands, token.startswith(".claude/") or first in CLAUDE_DIRS or first == "_brainstorm_shared"


def _expand(tree: Tree, cands):
    """Direct candidates first; a `@suffix:` form (a path a sentence scopes to a skill, such as
    "testing's `reference/running.md`") applies only when no direct candidate exists."""
    out, suffix = [], None
    for c in cands:
        if c.startswith("@base:"):
            out.extend(tree.by_base.get(c[len("@base:"):], []))
        elif c.startswith("@suffix:"):
            suffix = "/" + c[len("@suffix:"):]
        else:
            out.append(c)
    if suffix and not any(c in tree.layers or tree.on_disk(c) for c in out):
        # A fixture tree holds copies of real files; a suffix citation never means the copy.
        out.extend(rel for rel in tree.layers if rel.endswith(suffix) and not _fixture(rel))
        out.extend(tree.local_with_suffix(suffix))
    return out


def _doc_commands(text: str) -> str:
    """A document's fenced lines and its inline code spans holding `$`: the commands it tells a reader to run."""
    fenced, prose, inside = [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            inside = not inside
        elif inside:
            fenced.append(line)
        else:
            prose.append(line)
    spans = [span for span in re.findall(r"`([^`\n]+)`", "\n".join(prose)) if "$" in span]
    return "\n".join(fenced + spans)


SKILL_REFERENCE = re.compile(r"`([a-z_][a-z0-9_]*)`\s+reference\s+`([\w-]+\.md)`")
BARE_REFERENCE = re.compile(r"(?<!`)(?<![\w-])reference\s+`([\w-]+\.md)`")


def _reference_citations(source: str, text: str):
    """Skill reference files cited as "`<skill>` reference `f.md`", or "reference `f.md`" inside a skill."""
    for skill, name in SKILL_REFERENCE.findall(text):
        yield f".claude/skills/{skill}/reference/{name}"
    owner = re.match(r"\.claude/skills/([^/]+)/", source)
    if owner:
        for name in BARE_REFERENCE.findall(SKILL_REFERENCE.sub("", text)):
            yield f".claude/skills/{owner.group(1)}/reference/{name}"


def _scan_doc(tree: Tree, source: str, text: str):
    source_dir = posixpath.dirname(source)
    seen = set()
    tokens = re.findall(r"`([^`\s]+)`", text)
    for span in re.findall(r"`([^`\n]+)`", text):
        if len(span.split()) > 1:
            tokens.extend(w.strip("\"'") for w in span.split()
                          if "/" in w and w.strip("\"'").endswith(DOC_SUFFIXES))
    links = re.findall(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", re.sub(r"`[^`\n]*`", "", text))
    for rel in _reference_citations(source, text):
        if rel not in seen:
            seen.add(rel)
            found = _judge(tree, source, (rel,), rel, path_shaped=True)
            if found:
                yield found
    for token in tokens:
        if token in seen or any(m in token for m in "<>*~$=(){}[]|") or "..." in token \
                or token.startswith("/tmp") or token.endswith("/"):
            continue
        seen.add(token)
        if _generated(token):
            continue
        cands, path_shaped = _doc_candidates(token, source_dir)
        if not cands:
            continue
        cands = _expand(tree, cands)
        if not cands:
            continue
        found = _judge(tree, source, cands, token, path_shaped=path_shaped)
        if found:
            yield found
    for link in links:
        if link in seen or re.match(r"[a-z]+:", link) or "/" not in link and "." not in link:
            continue
        seen.add(link)
        joined = link.lstrip("/") if link.startswith("/.claude/") else \
            posixpath.normpath(posixpath.join(source_dir, link))
        if not joined.startswith(".claude/") or _generated(joined):
            continue
        found = _judge(tree, source, (joined,), joined, path_shaped=True)
        if found:
            yield found
    for base, cands in _script_refs(tree, source, _doc_commands(text), set(), keep=_claude_prefixed):
        if base not in seen:
            seen.add(base)
            found = _judge(tree, source, cands, base, path_shaped=False)
            if found:
                yield found
    for token in PRELOAD_LINE.findall(text):
        joined = ".claude/" + token
        if token in seen or _generated(joined):
            continue
        seen.add(token)
        found = _judge(tree, source, _expand(tree, (joined,)), token, path_shaped=True)
        if found:
            yield found
    slugs = set()
    for slug in re.findall(r"(?<![\w/-])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?:\.md)?(?![\w/-])", text):
        if slug in slugs or slug not in tree.memories():
            continue
        slugs.add(slug)
        found = _judge(tree, source, tree.memories()[slug], slug, path_shaped=False)
        if found:
            yield found


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    names = []
    if handler.type is None:
        return True
    for node in (handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]):
        if isinstance(node, ast.Name):
            names.append(node.id)
    return bool({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"} & set(names))


IGNORED_DIRS = frozenset(pat[:-2] for pat in GENERATED if pat.endswith("/*") and not set("*/") & set(pat[:-2]))
WRITE_METHODS = frozenset({"write_text", "write_bytes"})


def _is_path_node(node) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) or _is_path_join(node) \
        or isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("Path", "PurePath") \
        or isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath"


def _path_parts(node) -> list:
    """The operands of a path expression, left to right, nested expressions flattened."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _path_parts(node.left) + _path_parts(node.right)
    if isinstance(node, ast.Call) and _is_path_node(node):
        head = _path_parts(node.func.value) if isinstance(node.func, ast.Attribute) else []
        return head + [part for arg in node.args for part in _path_parts(arg)]
    return [node]


def _opens_for_write(call: ast.Call) -> bool:
    """`open(path, "w")`, `open(path, mode="a")` or `<path>.open("x")`."""
    func = call.func
    if not (isinstance(func, ast.Name) and func.id == "open" or isinstance(func, ast.Attribute) and func.attr == "open"):
        return False
    modes = call.args[1:2] if isinstance(func, ast.Name) else call.args[:1]
    modes = modes + [kw.value for kw in call.keywords if kw.arg == "mode"]
    return any(isinstance(m, ast.Constant) and isinstance(m.value, str) and set(m.value) & set("wax") for m in modes)


FILE_NAME_TEXT = re.compile(r"\.(?:md|json|py|sh|js|ps1)\b")
MATCH_CALLS = frozenset({"endswith", "startswith", "fnmatch", "fnmatchcase"})
COLLECTION_CALLS = frozenset({"frozenset", "set", "tuple", "list"})


def _call_name(node) -> str:
    func = node.func if isinstance(node, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _matched_use(node, parent: dict, keyed: bool) -> bool:
    """Whether `node` is only compared against or mentioned where its parent holds it: an operand of `==`, `!=`,
    `in` or `not in`, an argument of `endswith`/`startswith`/`fnmatch`, an f-string or `%`-format value, and for a
    dict's keys (`keyed`) a `NAMES[k]` or `NAMES.get(k)` lookup."""
    up = parent.get(id(node))
    if isinstance(up, ast.Tuple) and isinstance(parent.get(id(up)), ast.BinOp):
        node, up = up, parent.get(id(up))
    if isinstance(up, ast.Compare):
        operands = [up.left, *up.comparators]
        at = next(i for i, operand in enumerate(operands) if operand is node)
        ops = up.ops[max(at - 1, 0):at + 1]
        return all(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in ops)
    if isinstance(up, ast.Call):
        return _call_name(up) in MATCH_CALLS and node in up.args
    if isinstance(up, ast.FormattedValue):
        return True
    if isinstance(up, ast.BinOp) and isinstance(up.op, ast.Mod) and up.right is node:
        return isinstance(up.left, ast.Constant) and isinstance(up.left.value, str)
    if keyed and isinstance(up, ast.Subscript):
        return up.value is node
    return keyed and isinstance(up, ast.Attribute) and up.attr == "get"


def _named_literals(parent: dict, constants: list, loads: dict, bound: dict) -> set[int]:
    """Ids of the string literals that name a file the source only matches a value against or mentions, never
    opens: the literal itself, a member of a literal collection (a dict's key), or a name bound once to either,
    where every use is a `_matched_use`. A name with no use, or with any other use, stays a dependency."""
    named: set[int] = set()
    for constant in constants:
        node, up, keyed = constant, parent.get(id(constant)), False
        if isinstance(up, ast.Dict) and any(key is node for key in up.keys):
            node, up, keyed = up, parent.get(id(up)), True
        elif isinstance(up, (ast.Tuple, ast.List, ast.Set)) and node in up.elts:
            node, up = up, parent.get(id(up))
            if isinstance(up, ast.Call) and _call_name(up) in COLLECTION_CALLS and up.args == [node]:
                node, up = up, parent.get(id(up))
        if isinstance(up, ast.Assign) and up.value is node and len(up.targets) == 1 \
                and isinstance(up.targets[0], ast.Name):
            name = up.targets[0].id
            uses = loads.get(name, [])
            if len(bound.get(name, [])) == 1 and uses \
                    and all(_matched_use(use, parent, keyed) for use in uses):
                named.add(id(constant))
        elif up is not None and _matched_use(node, parent, keyed):
            named.add(id(constant))
    return named


def _unread_literals(parent: dict, path_nodes: list, constants: list, loads: dict, bound: dict,
                     text: str) -> set[int]:
    """Ids of the string literals that name a file the source does not read: one it produces (a piece of a path
    placed under a gitignored folder, `HERE / "scratch" / "out.json"`, or a path it only writes, `open(p, "w")`,
    `p.write_text(...)`) and one it only matches against or mentions (`_named_literals`). A name is a dependency
    when the file may read it. A source whose text names no file has nothing to classify."""
    out: set[int] = set()
    if not FILE_NAME_TEXT.search(text):
        return out
    out |= _named_literals(parent, constants, loads, bound)
    for node in path_nodes:
        if _is_path_node(parent.get(id(node))):
            continue
        under = False
        for part in _path_parts(node):
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                if under:
                    out.add(id(part))
                under = under or bool(IGNORED_DIRS & set(re.split(r"[/\\]", part.value)))
    for node in constants + path_nodes:
        up = parent.get(id(node))
        while _is_path_node(up):
            node, up = up, parent.get(id(up))
        written = isinstance(up, ast.Attribute) and up.attr in WRITE_METHODS and up.value is node \
            or isinstance(up, ast.Call) and _opens_for_write(up) and (
                node in up.args[:1] and isinstance(up.func, ast.Name) or up.func is not node and
                isinstance(up.func, ast.Attribute) and up.func.value is node)
        if written:
            out.update(id(n) for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return out


def _python_deps(text: str):
    """(module names imported unguarded, string literals outside docstrings, optional names, whether the
    file imports OPTIONAL_LOADER at all: a guarded loader import still loads its chain by name)."""
    imports, strings, optional, loader = _parsed_python_deps(text)
    return set(imports), list(strings), set(optional), loader


# Keyed by the text alone: a lock write scans every shipped file before and after it (~60 s each), and the
# second scan reads the same texts.
@functools.lru_cache(maxsize=4096)
def _parsed_python_deps(text: str):
    # One breadth-first pass collects every fact the three literal classifiers and the import reader need, so a
    # parsed file is walked once instead of five times.
    tree = ast.parse(text)
    parent: dict[int, ast.AST] = {}
    path_nodes, constants, tries, import_nodes, calls = [], [], [], [], []
    loads: dict[str, list] = {}
    bound: dict[str, list] = {}
    docstrings: set[int] = set()
    loader = False
    todo = collections.deque([tree])
    while todo:
        node = todo.popleft()
        if isinstance(node, ast.Name):
            (loads if isinstance(node.ctx, ast.Load) else bound).setdefault(node.id, []).append(node)
        elif isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
        elif isinstance(node, ast.Try) and any(_catches_import_error(h) for h in node.handlers):
            tries.append(node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            import_nodes.append(node)
            if isinstance(node, ast.Import) and any(alias.name == OPTIONAL_LOADER for alias in node.names):
                loader = True
        elif isinstance(node, ast.Call):
            calls.append(node)
        if _is_path_node(node):
            path_nodes.append(node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            constants.append(node)
        for child in ast.iter_child_nodes(node):
            parent[id(child)] = node
            todo.append(child)
    guarded: set[int] = set()
    for node in tries:
        for stmt in node.body:
            for inner in ast.walk(stmt):
                guarded.add(id(inner))
    outputs = _unread_literals(parent, path_nodes, constants, loads, bound, text)
    imports, strings, optional = set(), [], set()
    for node in import_nodes:
        if id(node) in guarded:
            continue
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif node.module and not node.level:
            imports.add(node.module.split(".")[0])
    for node in calls:
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and \
                node.func.value.id == OPTIONAL_LOADER:
            optional.update(a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
    for node in constants:
        if id(node) not in docstrings and id(node) not in guarded and id(node) not in outputs:
            strings.append(node.value)
    return frozenset(imports), tuple(strings), frozenset(optional), loader or OPTIONAL_LOADER in imports


SCRIPT_REF = re.compile(r"([\w./${}-]*?)([A-Za-z_][\w-]*(?:\.py|\.sh|\.js|\.ps1))\b")
DUNDER = re.compile(r"__\w+__\.py")


def _claude_prefixed(prefix: str) -> bool:
    prefix = prefix.lstrip("\"'")
    for root in ("$CLAUDE_PROJECT_DIR/", "$ROOT/"):
        prefix = prefix.removeprefix(root)
    return prefix.startswith(".claude/")


def _script_refs(tree: Tree, source: str, text: str, skip: set[str], keep=None):
    for match in SCRIPT_REF.finditer(text):
        base = match.group(2)
        if base in skip or base == posixpath.basename(source) or DUNDER.fullmatch(base) \
                or (keep and not keep(match.group(1))):
            continue
        cands = tree.by_base.get(base) or tree.local_with_suffix("/" + base)
        if cands:
            yield base, cands


DATA_LITERAL = re.compile(r"[\w.-]+(?:/[\w.-]+)*\.(?:md|json)")
PRELOAD_LINE = re.compile(r"^preload:[ \t]*(\S+)[ \t]*$", re.M)


def _data_refs(tree: Tree, source: str, strings, seen: set[str]):
    """A string constant that is wholly a `.md`/`.json` file name or path (a registry's filename, a
    seed): a bare name resolves like a script name, a path like a document token."""
    source_dir = posixpath.dirname(source)
    optional = OPTIONAL_DATA.get(source, ())
    for value in strings:
        value = value.strip()
        if value in seen or not DATA_LITERAL.fullmatch(value) or posixpath.basename(value) == posixpath.basename(source) \
                or _generated(value):
            continue
        seen.add(value)
        if "/" in value:
            cands, path_shaped = _doc_candidates(value, source_dir)
            cands = _expand(tree, cands) if cands else None
        else:
            cands = tree.by_base.get(value) or [c for c in tree.local_with_suffix("/" + value) if not _generated(c)]
            path_shaped = False
        if cands and not any(fnmatch.fnmatch(c, ".claude/" + pat) for c in cands for pat in optional):
            found = _judge(tree, source, cands, value, path_shaped=path_shaped)
            if found:
                yield found


PROOF_PATH = re.compile(r"[\w.-]+(?:/[\w.-]+)*")


def _is_path_join(node) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join" \
        and ast.unparse(node.func.value) in ("os.path", "posixpath", "path")


def _anchored_reads(text: str) -> list[str]:
    """Paths a proof joins onto a name bound from `__file__` (`HERE / "fixtures" / "rows.jsonl"`,
    `ROOT / ".claude/scripts/map.json"`): reads of the repo. A path joined onto any other name (a temp root)
    is one the proof plants."""
    return list(_parsed_anchored_reads(text))


@functools.lru_cache(maxsize=4096)
def _parsed_anchored_reads(text: str) -> tuple[str, ...]:
    module = ast.parse(text)
    anchored: dict[str, list[str]] = {}

    def is_str(node) -> bool:
        return isinstance(node, ast.Constant) and isinstance(node.value, str)

    def pieces(node):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = pieces(node.left)
            return None if left is None or not is_str(node.right) else left + [node.right.value]
        if _is_path_join(node) and node.args:
            left = pieces(node.args[0])
            return None if left is None or not all(map(is_str, node.args[1:])) \
                else left + [a.value for a in node.args[1:]]
        if isinstance(node, ast.Name) and node.id in anchored:
            return list(anchored[node.id])
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        rooted = "__file__" in names or names & anchored.keys()
        return [] if rooted and not any(anchored.get(n) for n in names) else None

    for stmt in module.body:
        if isinstance(stmt, ast.Assign):
            found = pieces(stmt.value)
            for target in stmt.targets:
                if isinstance(target, ast.Name) and found is not None:
                    anchored[target.id] = found
    inner = set()
    for node in ast.walk(module):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            inner.add(id(node.left))
        elif _is_path_join(node) and node.args:
            inner.add(id(node.args[0]))
    reads = []
    for node in ast.walk(module):
        if id(node) in inner or not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
                                     or _is_path_join(node)):
            continue
        found = pieces(node)
        path = posixpath.normpath("/".join(found)) if found else ""
        if path and path != "." and not path.startswith(".."):
            reads.append(path)
    return tuple(reads)


def _proof_data_refs(tree: Tree, source: str, strings, joined=()):
    """The files a proof reads by a path string: a path under its `fixtures/` folder, or a data file named beside it,
    each one that exists, and any file it joins onto a name bound from `__file__` (`_anchored_reads`). A proof's
    other path strings (`.claude/settings.json`, the lock) name files it plants in a temp tree, so they bind
    nothing."""
    source_dir = posixpath.dirname(source)
    seen = set()
    joined = set(joined)
    for value in [*strings, *sorted(joined)]:
        value = value.strip()
        if value in seen or not PROOF_PATH.fullmatch(value) or not value.strip("."):
            continue
        seen.add(value)
        if value.startswith(f"{source_dir}/fixtures/"):
            cand = value
        elif value.startswith("fixtures/") or "/" not in value and "." in value.lstrip("."):
            cand = f"{source_dir}/{value}"
        elif value in joined and value.startswith(".claude/") and tree.is_file(value):
            cand = value
        else:
            continue
        optional = OPTIONAL_DATA.get(source, ())
        if cand != source and tree.on_disk(cand) and not cand.endswith(".py") and not _generated(cand) \
                and not any(fnmatch.fnmatch(cand, ".claude/" + pat) for pat in optional):
            found = _judge(tree, source, (cand,), value, path_shaped=True)
            if found:
                yield found


def _scan_python(tree: Tree, source: str, text: str):
    try:
        imports, strings, optional, loader = _python_deps(text)
    except SyntaxError:
        return
    seen = set()
    for name in sorted(optional):
        if not (tree.by_base.get(name + ".py") or tree.local_with_suffix("/" + name + ".py")):
            yield Finding(source, "missing", name + ".py")
    for name in sorted(imports - optional):
        cands = tree.by_base.get(name + ".py") or tree.local_with_suffix("/" + name + ".py")
        if cands and name not in seen:
            seen.add(name)
            found = _judge(tree, source, cands, name + ".py", path_shaped=False)
            if found:
                yield found
    if not loader:
        source_dir = posixpath.dirname(source)
        for value in strings:
            sibling = f"{source_dir}/{value}.py"
            if re.fullmatch(r"[A-Za-z_]\w*", value) and value not in seen and sibling in tree.layers:
                seen.add(value)
                found = _judge(tree, source, (sibling,), value + ".py", path_shaped=False)
                if found:
                    yield found
    skip = {n + ".py" for n in optional} | {n + ".py" for n in seen}
    fixtures = source.startswith(".claude/tests/")
    paths = "\n".join(value for value in strings if not (fixtures and re.search(r"\s", value)))
    for base, cands in _script_refs(tree, source, paths, skip):
        if base not in seen:
            seen.add(base)
            found = _judge(tree, source, cands, base, path_shaped=False)
            if found:
                yield found
    if not fixtures:
        yield from _data_refs(tree, source, strings, set())
    else:
        yield from _proof_data_refs(tree, source, strings, _anchored_reads(text))


def _strip_comments(text: str, suffix: str) -> str:
    if suffix in (".sh", ".ps1"):
        if suffix == ".ps1":
            text = re.sub(r"<#.*?#>", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
        return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in text.splitlines())


def _scan_script(tree: Tree, source: str, text: str):
    seen = set()
    for base, cands in _script_refs(tree, source, _strip_comments(text, posixpath.splitext(source)[1]), set()):
        if base not in seen:
            seen.add(base)
            found = _judge(tree, source, cands, base, path_shaped=False)
            if found:
                yield found


ADAPTATION_DEFAULTS = re.compile(r"\.claude/skills/project_subsystems/adaptation\.(?:%s)\.defaults\.json" % "|".join(LAYERS))
PROOF_TABLES = ("proof_heavy", "proof_shards", "proof_quarantine",
                "proof_corpus", "proof_bindings")
_TESTS = ".claude/tests/"


def _rows(doc, key):
    value = doc.get(key)
    return value if isinstance(value, dict) else {}


def _names(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def adaptation_entries(doc, tables=None):
    """`(table, files)` for each entry of a parsed adaptation document that names files; `files` are the repo-relative
    paths the consumers of the document's layer must hold for the entry to mean anything. A proof table names a proof by
    its file name under `tests/`. `proof_bindings` names a file and each proof bound to it, one entry per pair, so a
    caller can tell a pair that ships from one that does not. A `lens_preloads` path, a `review_mandates` home (its
    `#anchor` cut) and `login_provider` are relative to `.claude/`. `tables` limits the keys read (default: all)."""
    entries = []

    def take(table, *files):
        if tables is None or table in tables:
            entries.append((table, tuple(files)))

    for table in PROOF_TABLES:
        for name, value in _rows(doc, table).items():
            if table != "proof_bindings":
                take(table, _TESTS + name)
            else:
                entries.extend((table, (posixpath.normpath(name), _TESTS + proof)) for proof in _names(value)
                               if tables is None or table in tables)
    for paths in _rows(doc, "lens_preloads").values():
        for path in _names(paths):
            take("lens_preloads", ".claude/" + path)
    for row in _rows(doc, "review_mandates").values():
        home = row.get("home") if isinstance(row, dict) else None
        if isinstance(home, str) and home.split("#")[0]:
            take("review_mandates", ".claude/" + home.split("#")[0])
    if isinstance(doc.get("login_provider"), str) and doc["login_provider"]:
        take("login_provider", ".claude/" + doc["login_provider"])
    return entries


def _scan_adaptation_defaults(tree: Tree, source: str, text: str):
    """A layer's defaults file ships to every consumer of that layer, so each file one of its entries names must ship
    at that layer or below. A file that does not parse is the loader's finding, not a citation."""
    try:
        doc = json.loads(text)
    except ValueError:
        return
    for _table, files in adaptation_entries(doc if isinstance(doc, dict) else {}):
        for rel in files:
            found = _judge(tree, source, [rel], rel, path_shaped=True)
            if found:
                yield found


def _scan_text(tree: Tree, source: str, text: str):
    if ADAPTATION_DEFAULTS.fullmatch(source):
        return _scan_adaptation_defaults(tree, source, text)
    if source.endswith(".md"):
        return _scan_doc(tree, source, text)
    if source.endswith(".py"):
        return _scan_python(tree, source, text)
    if source.endswith((".sh", ".js", ".ps1")):
        return _scan_script(tree, source, text)
    return iter(())


SETTINGS_NAME = {"pure": "base", "coding": "coding", "godot": "godot"}
HOOK_PATH = re.compile(r"\.claude/hooks/([A-Za-z0-9][\w-]*)\.py")
HOOK_CALL = re.compile(r"""\bpython3?\b[^\n]*?hooks/([A-Za-z0-9][\w-]*)\.py|["']hooks["'],\s*["']([A-Za-z0-9][\w-]*)\.py["']""")


def _chain_members(text: str) -> set[str]:
    """First elements of the entries of a module-level CHAIN tuple/list literal."""
    try:
        module = ast.parse(text)
    except SyntaxError:
        return set()
    names = set()
    for node in module.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CHAIN" for t in node.targets) \
                and isinstance(node.value, (ast.Tuple, ast.List)):
            for entry in node.value.elts:
                first = entry.elts[0] if isinstance(entry, (ast.Tuple, ast.List)) and entry.elts else entry
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    names.add(first.value)
    return names


def registration_findings(tree: Tree, check: set[str] | None = None) -> list[Finding]:
    """Shipped hooks nothing runs: see the module docstring, Registration."""
    hooks = {}
    for rel in tree.layers:
        match = re.fullmatch(r"\.claude/hooks/([A-Za-z0-9][\w-]*)\.py", rel)
        if match and not _fixture(rel):
            hooks[match.group(1)] = rel
    if check is not None and not any(rel in check for rel in hooks.values()):
        return []
    settings = {}
    for layer in LAYERS:
        rel = f".claude/settings.{SETTINGS_NAME[layer]}.json"
        if rel in tree.layers and tree.is_file(rel):
            settings[layer] = (rel, set(HOOK_PATH.findall((tree.root / rel).read_text(encoding="utf-8"))))
    armed = []
    for rel in tree.layers:
        if rel.startswith((".claude/scripts/", ".claude/tools/")) and tree.is_file(rel):
            try:
                calls = HOOK_CALL.findall((tree.root / rel).read_text(encoding="utf-8"))
                armed.append((tree.layers[rel], {called or joined for called, joined in calls}))
            except (OSError, UnicodeDecodeError):
                continue
    texts = {}
    for name, rel in hooks.items():
        try:
            texts[name] = (tree.root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            texts[name] = ""
    reached = {name for name in hooks
               if any(ORDER[layer] <= ORDER[tree.layers[hooks[name]]] and name in names
                      for layer, (_, names) in settings.items())
               or any(ORDER[layer] <= ORDER[tree.layers[hooks[name]]] and name in names for layer, names in armed)}
    if check is not None and all(name in reached or name.startswith("_") or not _reads_stdin(texts[name])
                                 for name, rel in hooks.items() if rel in check):
        return []  # each checked hook is already registered or exempt; the import walk can only add to `reached`
    pending = list(reached)
    while pending:
        text = texts.get(pending.pop(), "")
        try:
            imports, strings, optional, _ = _python_deps(text)
        except SyntaxError:
            imports, strings, optional = set(), [], set()
        for name in (_chain_members(text) | imports | optional | set(strings)) & set(hooks):
            if name not in reached:
                reached.add(name)
                pending.append(name)
    findings = []
    for name, rel in sorted(hooks.items()):
        if name in reached or name.startswith("_") or not _reads_stdin(texts[name]) \
                or (check is not None and rel not in check):
            continue
        layer = tree.layers[rel]
        searched = [path for lay, (path, _) in settings.items() if ORDER[lay] <= ORDER[layer]]
        findings.append(Finding(rel, "unregistered", f"layer {layer}; searched {', '.join(searched) or 'no shipped settings file'}"))
    return findings


_STDIN_READ = re.compile(r"\bstdin\b(?!\s*=)")


def _reads_stdin(text: str) -> bool:
    """True when the source reads `sys.stdin` (by attribute or an imported name): a hook reads its payload there.
    A `stdin=` keyword only detaches a child's, and a comment or docstring reads nothing. Source that does not
    parse falls back to the text pattern, which over-matches."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return bool(_STDIN_READ.search(text))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "stdin" and isinstance(node.value, ast.Name) \
                and node.value.id == "sys":
            return True
        if isinstance(node, ast.ImportFrom) and node.module == "sys" and any(a.name == "stdin" for a in node.names):
            return True
    return False


def scan(root: Path, layers: dict[str, str], check: set[str] | None = None) -> list[Finding]:
    """Findings for every file in `check` (default: every shipped file) that exists under `root`. A file under
    a test fixture tree is a frozen copy a proof reads as data, so its citations are never checked."""
    tree = Tree(Path(root), layers)
    findings = []
    for source in sorted(check if check is not None else layers):
        if source not in layers or _fixture(source):
            continue
        path = tree.root / source
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        findings.extend(_scan_text(tree, source, text))
    findings.extend(registration_findings(tree, check))
    return list(dict.fromkeys(findings))


def row_dependencies(root: Path, relpath: str, text: str | None = None, tree: Tree | None = None) -> list[str]:
    """Every file `relpath` imports, runs or cites, shipped or local: what `scan` resolves for it, whatever its
    layer. `text` defaults to the file on disk; `tree`, which one caller shares across its rows, to the consumer view
    of the root's lock. A fixture-tree copy is test data, never a citer, so it depends on nothing."""
    if _fixture(relpath):
        return []
    root = Path(root)
    if tree is None:
        lock = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        tree = Tree(root, consumer_layers(lock, pinned_manifest(root, lock)))
    if text is None:
        try:
            text = (root / relpath).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return []
    # The citer's own layer only ranks the findings this call discards, and a row can have none in the order
    # (`project`, a local row that never ships), so it ranks as the lowest here.
    kept = tree.layers.get(relpath)
    tree.layers[relpath] = kept if kept in ORDER else LAYERS[0]
    tree.deps = set()
    try:
        for _ in _scan_text(tree, relpath, text):
            pass
    finally:
        if kept is None:
            del tree.layers[relpath]
        else:
            tree.layers[relpath] = kept
    return sorted(tree.deps - {relpath})


def dependents(root: Path, layers: dict[str, str], texts: dict[str, str], targets: set[str]) -> dict[str, list[str]]:
    """The reverse of `row_dependencies`: for each target, the rows of `texts` ({relpath: text}) whose scan
    resolves to it. One tree serves every row, so a whole shipped set scans in one pass. A row absent from
    `layers`, a fixture-tree copy and the target itself never count."""
    tree = Tree(Path(root), layers)
    found: dict[str, list[str]] = {target: [] for target in targets}
    for source in sorted(texts):
        if source not in layers or _fixture(source):
            continue
        tree.deps = set()
        for _ in _scan_text(tree, source, texts[source]):
            pass
        for target in sorted((tree.deps & targets) - {source}):
            found[target].append(source)
    return found


def lock_findings(root: Path, lock: dict, manifest: dict | None) -> list[Finding]:
    """Findings for a consumer's tracked lock rows over what its consumers receive: `consumer_layers(lock, manifest)`."""
    return scan(Path(root), consumer_layers(lock, manifest), lock_checked(lock))


def _citer_names(rel: str) -> set[str]:
    """Substrings a citing text holds when it resolves to `rel`: its basename, its stem and its folder names.
    Every lookup names a file by one of these, so a text holding none of them cannot resolve to `rel`."""
    base = posixpath.basename(rel)
    folders = set(rel.split("/")[:-1]) - {".claude"}
    return {base, base.rsplit(".", 1)[0], *folders} - {""}


def added_findings(root: Path, before: dict, after: dict, manifest: dict | None) -> set[str]:
    """Rendered findings `after` holds and `before` does not, the same set as `lock_findings` on both locks
    differenced. A source's findings depend on its own text, its own layer and the layers of the files its text
    names. So only the sources a changed row can reach are scanned: a source that names no name of a changed row
    keeps the same findings in both states and cancels out."""
    root = Path(root)
    layers_before, layers_after = consumer_layers(before, manifest), consumer_layers(after, manifest)
    check_before, check_after = lock_checked(before), lock_checked(after)
    touched = {rel for rel in layers_before.keys() | layers_after.keys()
               if layers_before.get(rel) != layers_after.get(rel)}
    touched |= check_before ^ check_after
    if not touched:
        return set()
    names = set().union(*(_citer_names(rel) for rel in touched))
    texts: dict[str, str] = {}
    for source in sorted(check_before | check_after):
        if _fixture(source):
            continue
        try:
            text = (root / source).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if source in touched or any(name in text for name in names):
            texts[source] = text

    def findings(layers: dict[str, str], check: set[str]) -> set[str]:
        tree = Tree(root, layers)
        found = []
        for source in sorted(texts):
            if source in check and source in layers:
                found.extend(_scan_text(tree, source, texts[source]))
        found.extend(registration_findings(tree, check))
        return {finding.render() for finding in found}

    return findings(layers_after, check_after) - findings(layers_before, check_before)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--lock", help="a consumer lock: check its tracked rows")
    source.add_argument("--manifest", help="a baseline manifest: check every file it ships")
    parser.add_argument("--root", help="directory holding .claude/ (default: the harness root)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.root:
        # Imported here: baseline_sync imports this module, and a pull-proof checkout carries tools/ without hooks/.
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
        from _checkout_root import harness_root
        args.root = harness_root()
    try:
        data = json.loads(Path(args.lock or args.manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"layer_closure: unreadable input: {exc}", file=sys.stderr)
        return 2
    if args.lock:
        manifest = pinned_manifest(Path(args.root), data)
        if manifest is None:
            print("layer_closure: the pinned baseline manifest is unreadable; run "
                  "`baseline_sync.py check` to refresh the cache clone", file=sys.stderr)
            return 2
        findings = lock_findings(Path(args.root), data, manifest)
    else:
        findings = scan(Path(args.root), manifest_layers(data))
    if args.json:
        print(json.dumps([f.__dict__ for f in findings], indent=1))
    else:
        for finding in findings:
            print(finding.render())
        print(f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
