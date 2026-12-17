"""Lint PR playtest checklists and reconcile them with a live Git source.

Shape mode is explicit: ``--shape-only <doc...>`` runs the tester-first R1-R8
rules.  Source mode requires ``--repo``, ``--base`` and ``--head`` and adds a
frozen manifest, source-head freshness, and reverse Change-coverage checks.
``--manifest-only`` returns the deterministic frozen manifest before document
work. ``--emit-manifest`` returns the manifest plus one document's lint receipt.

The manifest's ``options`` key lists each behavior-selecting option the range adds
or changes, sorted by id and kept outside ``units``. An option is a ``bool``,
``enum`` or ``resource-slot`` ``[Export]`` member on an added or changed ``.cs``
line, or a ``[GlobalClass]`` ``type`` in an added ``.cs`` file; ``Tests/`` and
``prototypes/`` paths are neither candidates nor reachers. Its ``reachers`` are the
tracked ``.tres``/``.tscn`` lines at head that set the member to a non-default value
(``scoped`` when the section's script is the declaring class or a subclass, unscoped
for a section with no script) or, for a ``type``, that reference its script or a production
subclass's script. Source
mode reports ``SOURCE option`` for each option whose ``reachers`` is empty, with the
``git grep`` that lets a reader re-check it.
Each option also lists ``tests``: the ``Tests/`` classes whose file mentions its class and member. An
``Option coverage`` row marked ``optional-override`` that cites one of them clears the finding.
"""
from __future__ import annotations

import sys as _cli_usage_sys
from pathlib import Path as _cli_usage_path
_cli_usage_sys.path.insert(0, str(_cli_usage_path(__file__).resolve().parent))
_cli_usage_sys.path.insert(0, str(_cli_usage_path(__file__).resolve().parents[1] / "hooks"))
from _git_run import run as git_run
from cli_usage import usage



import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

EVIDENCE = re.compile(
    r"^#{2,3}\s+(Boot observations|Could not verify|Deferred items|Known issues|Changelog|Coverage map|Change coverage|Probe evidence)",
    re.I,
)
CALLOUT = re.compile(r"^>\s*\[!(info|note|warning|tip)\]", re.I)
APPENDIX = re.compile(r"^##\s+Appendix", re.I)
NUMBERED = re.compile(r"^##\s+\d+\.")
BEFORE = re.compile(r"^##\s+Before you start", re.I)
HEADING = re.compile(r"^#{2,3}\s+(.*)")
CHECKBOX = re.compile(r"^\s*- \[[ xX]\]")
TICKED = re.compile(r"^\s*- \[[xX]\]")
MAX_PER_BLOCK = 6

# Imperatives a checkbox must not open with. Actions belong in the section's
# Do this line; the checkbox states what is true.
IMPERATIVES = frozenset(
    """
Aim Alternate Approach Attack Block Brew Burn Cast Charge Check Click Close Craft Dash Drag Drop
Enter Equip Forage Gather Grab Hit Hold Interact Jump Kill Let Lob Look Move Open Pick Place
Press Raise Reapply Repeat Return Roll Stand Start Summon Swap Take Talk Throw Toggle Try Walk
Watch
""".split()
)
OPENING_VERB = re.compile(r"^\s*- \[[ xX]\]\s+\**([A-Z][a-z]+)\b")

ALLOWED_DISPOSITIONS = (
    "manual",
    "automated",
    "deferred",
    "not-player-visible",
)
SOURCE_HEAD = re.compile(
    r"(?:source[ _-]*head|head[ _-]*oid)\s*:?\s*\*{0,2}\s*`?([0-9a-f]{7,64})`?",
    re.I,
)
COVERAGE_HEADING = re.compile(r"^#{2,3}\s+Change coverage\s*$", re.I)
SECTION_REF = re.compile(r"(?:section|sec\.?|§)\s*([0-9]+)", re.I)
OID = re.compile(r"^[0-9a-f]{40}$")


class GitSourceError(RuntimeError):
    """A requested Git source could not be resolved."""


def _git_raw(repo: Path, *args: str, ok: tuple[int, ...] = (0,)) -> str:
    result = git_run(args, cwd=str(repo))
    out = result.text
    if result.returncode not in ok:
        detail = result.err_text.strip() or out.strip()
        raise GitSourceError(f"git {' '.join(args)} failed: {detail}")
    return out


def _git(repo: Path, *args: str) -> str:
    return _git_raw(repo, *args).strip()


def _posix(path: str) -> str:
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def lint_shape(path: Path) -> list[str]:
    """Return the existing tester-first shape findings for one document."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return [f"{path}:1: R0 read — {exc}"]

    out: list[str] = []
    appendix_at = next((i for i, line in enumerate(lines) if APPENDIX.match(line)), None)
    body = lines if appendix_at is None else lines[:appendix_at]
    if appendix_at is None:
        out.append(f"{path}:1: R1 appendix — no `## Appendix` heading")
    f5_named = f6_named = False
    before_at = next((i for i, line in enumerate(body) if BEFORE.match(line)), None)
    first_numbered = next((i for i, line in enumerate(body) if NUMBERED.match(line)), None)
    if before_at is None or (first_numbered is not None and before_at > first_numbered):
        out.append(
            f"{path}:1: R5 before-start — `## Before you start` missing or after the first numbered section"
        )
    blocks: list[list[Any]] = []  # heading, first-line-no, count, ticked
    for i, line in enumerate(body, 1):
        heading = HEADING.match(line)
        if heading:
            blocks.append([heading.group(1).strip(), i, 0, 0])
        if CHECKBOX.match(line):
            if blocks:
                blocks[-1][2] += 1
                if TICKED.match(line):
                    blocks[-1][3] += 1
            opening = OPENING_VERB.match(line)
            if opening and opening.group(1) in IMPERATIVES:
                out.append(f"{path}:{i}: R8 no-imperative — {line.strip()[:60]}")
        if EVIDENCE.match(line):
            out.append(f"{path}:{i}: R1 appendix — agent evidence above the appendix: {line.strip()}")
        if CALLOUT.match(line):
            out.append(f"{path}:{i}: R2 no-callouts — {line.strip()[:60]}")
        if "Run Project" in line:
            f5_named = True
        if "Run Current Scene" in line:
            f6_named = True
        if re.search(r"\bF5\b", line) and not f5_named:
            out.append(f"{path}:{i}: R3 keys-named — F5 before `Run Project` is explained")
        if re.search(r"\bF6\b", line) and not f6_named:
            out.append(f"{path}:{i}: R3 keys-named — F6 before `Run Current Scene` is explained")
        if re.search(r"\bSubjects:", line):
            out.append(f"{path}:{i}: R4 no-subjects — subject list in the tester's path")
        if line.lstrip().startswith("- [") and "(unverified" in line:
            out.append(f"{path}:{i}: R6 no-inline-unverified — {line.strip()[:60]}")
    for title, at, count, ticked in blocks:
        if count > MAX_PER_BLOCK and not ticked:
            out.append(
                f"{path}:{at}: R7 route-unit — '{title[:40]}' carries {count} checkboxes (max {MAX_PER_BLOCK}); split into a second Do this:"
            )
    return out


def _is_excluded(path: str) -> bool:
    """Exclude support/metadata paths while keeping the classifier path-agnostic."""
    normalized = _posix(path)
    lower = normalized.lower()
    parts = lower.split("/")
    if normalized == "Jmodot":
        return False
    if any(part in {"tests", "test", "__tests__"} for part in parts):
        return True
    if lower.startswith((".claude/", "docs/", "documentation/", "doc/")):
        return True
    if parts and parts[0] in {"playtest", "playtests", "prtesting"}:
        return True
    if "prtesting" in parts or "/playtest/" in f"/{lower}/":
        return True
    if lower.endswith((".uid", ".import", ".log", ".generated.cs", ".gen.cs")):
        return True
    if lower.endswith((".csproj", ".sln", ".slnx", ".user", ".md", ".rst", ".txt")):
        return True
    if lower == ".gitmodules" or lower.endswith("/.gitmodules"):
        return True
    if "/.godot/" in lower or lower.startswith(".godot/"):
        return True
    # Import/export bookkeeping is not a source unit.  Runtime JSON and assets
    # remain eligible, so this is exclusion-based rather than a root allowlist.
    if lower.endswith((".import.json", ".metadata.json")):
        return True
    return False


def _source_path(path: str) -> bool:
    return path == "Jmodot" or not _is_excluded(path)


def _commit_paths(repo: Path, commit: str) -> list[str]:
    # --relative names the path from `repo` (the harness root), never the git toplevel: a nested root
    # (template/) must not leak its prefix into the manifest's unit rows.
    output = _git(repo, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "--no-renames",
                  "--relative", commit)
    return sorted({_posix(line) for line in output.splitlines() if line.strip()})


def _effective_paths(repo: Path, merge_base: str, head: str) -> list[str]:
    output = _git(repo, "diff", "--name-only", "--relative", "--diff-filter=ACDMRTUXB", merge_base, head, "--")
    return sorted({_posix(line) for line in output.splitlines() if line.strip()})


def _subject(repo: Path, commit: str) -> str:
    return _git(repo, "show", "-s", "--format=%s", commit)


def _tree_gitlink_oid(repo: Path, ref: str, path: str) -> str | None:
    # A gitlink points at an object stored in the nested repository, so
    # `cat-file -e ref:path` can fail in the superproject even though the tree
    # entry is valid.  Read the mode and OID from the tree instead.
    output = _git(repo, "ls-tree", ref, "--", path)
    fields = output.split()
    if len(fields) >= 3 and fields[0] == "160000":
        return fields[2]
    return None


def _gitlink_oids(repo: Path, merge_base: str, head: str, path: str) -> tuple[str, str] | None:
    old = _tree_gitlink_oid(repo, merge_base, path) or "0" * 40
    new = _tree_gitlink_oid(repo, head, path) or "0" * 40
    if old == new or (old == "0" * 40 and new == "0" * 40):
        return None
    return old, new


def _nested_commits(repo: Path, old: str, new: str) -> list[str]:
    if old == "0" * 40:
        command = ("rev-list", "--reverse", new)
    else:
        command = ("rev-list", "--reverse", f"{old}..{new}")
    nested = repo / "Jmodot"
    if not nested.exists():
        return []
    try:
        output = _git(nested, *command)
    except GitSourceError:
        return []
    return [line for line in output.splitlines() if OID.fullmatch(line)]


def _gitlink_unit(repo: Path, merge_base: str, head: str, path: str) -> dict[str, Any] | None:
    pair = _gitlink_oids(repo, merge_base, head, path)
    if pair is None:
        return None
    old, new = pair
    return {
        "id": f"gitlink:{_posix(path)}:{new}",
        "subject": f"{_posix(path)} gitlink {old}..{new}",
        "changedPaths": [_posix(path)],
        "sourceCommit": None,
        "pairedRepo": {
            "path": _posix(path),
            "oldOid": old,
            "newOid": new,
            "nestedCommitRange": f"{old}..{new}",
            "nestedCommits": _nested_commits(repo, old, new),
        },
    }


_OPTION_SKIP_DIRS = frozenset({"tests", "prototypes"})
_VALUE_TYPES = frozenset(
    """
int uint long ulong short ushort byte sbyte float double decimal string char object
Vector2 Vector2I Vector3 Vector3I Vector4 Vector4I Color Rect2 Rect2I Aabb Basis Plane
Quaternion Transform2D Transform3D Projection NodePath StringName Rid Callable Signal Variant
""".split()
)
_TYPE_DECL = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*(?:(?:public|internal|private|protected|sealed|abstract|partial|static|readonly|record|unsafe)\s+)*"
    r"(class|struct|enum)\s+(\w+)(?:\s*<[^>]*>)?(?:\s*:\s*([\w.]+))?"
)
_EXPORT = re.compile(
    r"\[(?:[\w.]+(?:\([^)]*\))?\s*,\s*)*Export(?:\([^)]*\))?(?:\s*,\s*[\w.]+(?:\([^)]*\))?)*\s*\]\s*(?:\[[^\]]*\]\s*)*"
    r"(?:(?:public|protected|internal|private|static|virtual|override|new|readonly)\s+)*"
    r"(?P<type>[\w.]+(?:<[^>]*>)?(?:\[\])?\??)\s+(?P<name>\w+)\s*(?P<tail>\{[^}]*\}|;|=)"
)
_GLOBAL_CLASS = re.compile(
    r"\[(?:[\w.]+(?:\([^)]*\))?\s*,\s*)*GlobalClass(?:\s*,\s*[\w.]+(?:\([^)]*\))?)*\s*\]\s*(?:\[[^\]]*\]\s*)*(?:(?:public|internal|sealed|abstract|partial|static)\s+)*class\s+(\w+)"
)
_GREP_LINE = re.compile(r"^[0-9a-f]{40}:(.+?):(\d+):(.*)$")
_PROP = re.compile(r"^(\w+)\s*=\s*(.*?)\s*$")
_EXT_ID = re.compile(r'\bid="([^"]+)"')
_EXT_PATH = re.compile(r'\bpath="([^"]+)"')
_EXT_UID = re.compile(r'\buid="([^"]+)"')
_EXT_REF = re.compile(r'ExtResource\(\s*"?([^")\s]+)"?\s*\)')


def option_path(path: str) -> bool:
    return not any(part.lower() in _OPTION_SKIP_DIRS for part in _posix(path).split("/"))


def _grep_lines(root: Path, *args: str) -> list[tuple[str, int, str]]:
    """Run ``git grep -n`` (the tree-ish is among ``args``); exit 1, no match, is an empty list and any
    other failure raises GitSourceError."""
    output = _git_raw(root, "-c", "core.quotepath=off", "grep", "-n", "-I", "--no-color", *args, ok=(0, 1))
    rows = []
    for line in output.splitlines():
        match = _GREP_LINE.match(line)
        if match:
            rows.append((match.group(1), int(match.group(2)), match.group(3).rstrip("\r")))
    return rows


def added_cs_lines(root: Path, merge_base: str, head: str) -> dict[str, set[int]]:
    output = _git_raw(
        root, "-c", "core.quotepath=off", "diff", "-U0", "--no-renames", "--relative", "--diff-filter=ACMR",
        merge_base, head, "--", "*.cs"
    )
    added: dict[str, set[int]] = {}
    current: str | None = None
    for line in output.splitlines():
        if line.startswith("+++ "):
            current = line[6:].rstrip("\t") if line.startswith("+++ b/") else None
        elif line.startswith("@@") and current:
            match = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)
            if match:
                start = int(match.group(1))
                count = 1 if match.group(2) is None else int(match.group(2))
                added.setdefault(current, set()).update(range(start, start + count))
    return added


def _type_decls(root: Path, head: str) -> dict[str, list[tuple[str, str, str | None]]]:
    decls: dict[str, list[tuple[str, str, str | None]]] = {}
    rows = _grep_lines(root, "-E", r"\b(class|struct|enum)\s+[A-Za-z_]", head, "--", "*.cs")
    for path, _line, text in rows:
        match = _TYPE_DECL.match(text)
        if match:
            base = match.group(3).split(".")[-1] if match.group(3) else None
            decls.setdefault(match.group(2), []).append((path, match.group(1), base))
    return decls


def _ancestors(name: str, decls: dict[str, list[tuple[str, str, str | None]]]) -> set[str]:
    seen = {name}
    frontier = [name]
    while frontier:
        for _path, kind, base in decls.get(frontier.pop(), []):
            if kind == "class" and base and base not in seen:
                seen.add(base)
                frontier.append(base)
    return seen


def _enum_numbers(text: str, name: str) -> dict[str, int]:
    body = re.search(rf"\benum\s+{re.escape(name)}\b[^{{]*\{{(.*?)\}}", text, re.S)
    numbers: dict[str, int] = {}
    if not body:
        return numbers
    cleaned = re.sub(r"//[^\n]*|/\*.*?\*/", "", body.group(1), flags=re.S)
    nxt = 0
    for member in cleaned.split(","):
        match = re.match(r"\s*(\w+)\s*(?:=\s*(.+?))?\s*$", member, re.S)
        if not match:
            continue
        if match.group(2) is not None:
            expr = match.group(2)
            shift = re.fullmatch(r"(\d+)\s*<<\s*(\d+)", expr)
            if re.fullmatch(r"-?\d+", expr):
                nxt = int(expr)
            elif shift:
                nxt = int(shift.group(1)) << int(shift.group(2))
            else:
                continue
        numbers[match.group(1)] = nxt
        nxt += 1
    return numbers


def _member_candidates(
    text: str, path: str, added: set[int], whole_file: bool
) -> list[dict[str, Any]]:
    class_starts = []
    offset = 0
    for line in text.splitlines(keepends=True):
        decl = _TYPE_DECL.match(line)
        if decl and decl.group(1) == "class":
            class_starts.append((offset, decl.group(2)))
        offset += len(line)
    out: list[dict[str, Any]] = []
    for match in _EXPORT.finditer(text):
        first = text.count("\n", 0, match.start()) + 1
        last = text.count("\n", 0, match.end()) + 1
        if not whole_file and not added.intersection(range(first, last + 1)):
            continue
        rest = text[match.end():]
        init = None
        if match.group("tail") == "=":
            found = re.match(r"([^;]+);", rest)
            init = found.group(1).strip() if found else None
        elif match.group("tail").startswith("{"):
            found = re.match(r"\s*=\s*([^;]+);", rest)
            init = found.group(1).strip() if found else None
        owners = [name for start, name in class_starts if start < match.start()]
        if not owners:
            continue
        out.append(
            {
                "class": owners[-1],
                "member": match.group("name"),
                "type": match.group("type"),
                "line": text.count("\n", 0, match.start("name")) + 1,
                "init": init,
                "file": path,
            }
        )
    return out


def _parse_resource_file(rows: list[tuple[int, str]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ext: dict[str, str] = {}
    refs: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for number, text in rows:
        stripped = text.strip()
        if stripped.startswith("["):
            if stripped.startswith("[ext_resource"):
                ident, path, uid = _EXT_ID.search(stripped), _EXT_PATH.search(stripped), _EXT_UID.search(stripped)
                if ident and path:
                    ext[ident.group(1)] = path.group(1)
                refs.append(
                    {"line": number, "path": path.group(1) if path else "", "uid": uid.group(1) if uid else ""}
                )
            current = {"props": []}
            sections.append(current)
            continue
        prop = _PROP.match(text)
        if current is not None and prop:
            current["props"].append((number, prop.group(1), prop.group(2)))
    for section in sections:
        script = next((v for _n, k, v in section["props"] if k == "script"), None)
        found = _EXT_REF.search(script) if script else None
        section["script"] = ext.get(found.group(1)) if found else None
    return sections, refs


def _member_default(
    root: Path, head: str, cand: dict[str, Any], decls: dict[str, list[tuple[str, str, str | None]]],
    enum_cache: dict[str, dict[str, int]],
) -> tuple[str | None, int | None]:
    """The member's default text and, for an enum, its number."""
    kind = cand["kind"]
    if kind == "bool":
        return (cand["init"].lower() if cand["init"] and cand["init"].lower() in ("true", "false") else "false"), None
    if kind != "enum":
        return cand["init"], None
    default = cand["init"] if cand["init"] else "0"
    enum_name = cand["type"].rstrip("?").split(".")[-1]
    if enum_name not in enum_cache:
        enum_path = next(p for p, k, _b in decls[enum_name] if k == "enum")
        enum_cache[enum_name] = _enum_numbers(_git_raw(root, "show", f"{head}:./{enum_path}"), enum_name)
    if re.fullmatch(r"-?\d+", default):
        return default, int(default)
    return default, enum_cache[enum_name].get(default.split(".")[-1])


def _option_reachers(
    cand: dict[str, Any], default: str | None, default_number: int | None,
    props: list[tuple[str, int, str, str | None]], file_classes: dict[str, set[str]],
    decls: dict[str, list[tuple[str, str, str | None]]],
) -> list[dict[str, Any]]:
    """The resource lines in ``props`` that set the member to a non-default value, sorted by path and line."""
    kind, owner = cand["kind"], cand["class"]
    reachers = []
    for path, number, value, script in props:
        if script is None:
            scoped = False
        else:
            classes = file_classes.get(_posix(script.removeprefix("res://")), set())
            if not any(owner in _ancestors(name, decls) for name in classes):
                continue
            scoped = True
        if kind == "bool":
            differs = value.lower() != default
        elif kind == "enum":
            differs = not (re.fullmatch(r"-?\d+", value) and default_number is not None and int(value) == default_number)
        else:
            differs = value != "null"
        if differs:
            reachers.append({"path": path, "line": number, "value": value, "scoped": scoped})
    reachers.sort(key=lambda r: (r["path"], r["line"]))
    return reachers


def _build_options(root: Path, merge_base: str, head: str) -> list[dict[str, Any]]:
    added = added_cs_lines(root, merge_base, head)
    new_files = {
        _posix(line)
        for line in _git_raw(root, "diff", "--name-only", "--relative", "--diff-filter=A", "--no-renames",
                             merge_base, head, "--", "*.cs").splitlines()
    }
    decls = _type_decls(root, head)
    enums = {name for name, rows in decls.items() if any(kind == "enum" for _p, kind, _b in rows)}
    structs = {name for name, rows in decls.items() if any(kind == "struct" for _p, kind, _b in rows)}
    candidates: list[dict[str, Any]] = []
    global_types: list[dict[str, Any]] = []
    for path in sorted(added):
        if not option_path(path):
            continue
        text = _git_raw(root, "show", f"{head}:./{path}")
        for cand in _member_candidates(text, path, added[path], path in new_files):
            base_type = cand["type"].rstrip("?")
            if "<" in base_type or base_type.endswith("]"):
                continue
            short = base_type.split(".")[-1]
            if short == "bool":
                cand["kind"] = "bool"
            elif short in enums:
                cand["kind"] = "enum"
            elif short in _VALUE_TYPES or short in structs:
                continue
            else:
                cand["kind"] = "resource-slot"
            candidates.append(cand)
        if path in new_files:
            for match in _GLOBAL_CLASS.finditer(text):
                global_types.append({"class": match.group(1), "file": path})
    if not candidates and not global_types:
        return []

    names = {cand["member"] for cand in candidates}
    file_classes: dict[str, set[str]] = {}
    for name, rows in decls.items():
        for path, kind, _base in rows:
            if kind == "class":
                file_classes.setdefault(path, set()).add(name)
    corpus: dict[str, list[tuple[int, str]]] = {}
    for path, number, text in _grep_lines(root, "-e", "", head, "--", "*.tres", "*.tscn"):
        if option_path(path):
            corpus.setdefault(path, []).append((number, text))
    prop_index: dict[str, list[tuple[str, int, str, str | None]]] = {}
    ref_rows: list[tuple[str, int, str, str]] = []
    for path in sorted(corpus):
        sections, refs = _parse_resource_file(corpus[path])
        for ref in refs:
            ref_rows.append((path, ref["line"], ref["path"], ref["uid"]))
        for section in sections:
            script = section["script"]
            for number, key, value in section["props"]:
                if key in names:
                    prop_index.setdefault(key, []).append((path, number, value, script))
    corpus_text = {path: dict(rows) for path, rows in corpus.items()}

    options: list[dict[str, Any]] = []
    enum_cache: dict[str, dict[str, int]] = {}
    for cand in candidates:
        kind, member, owner = cand["kind"], cand["member"], cand["class"]
        default, default_number = _member_default(root, head, cand, decls, enum_cache)
        reachers = _option_reachers(cand, default, default_number, prop_index.get(member, []), file_classes, decls)
        options.append(
            {
                "id": f"{owner}.{member}",
                "file": cand["file"],
                "line": cand["line"],
                "kind": kind,
                "default": default,
                "reachers": reachers,
                "probe": f"git grep -n -w -F {member} {head} -- '*.tres' '*.tscn'",
            }
        )
    for entry in global_types:
        source = entry["file"]
        # A base type is reached through any production subclass's script: an abstract base has no script
        # reference of its own.
        scripts = {source} | {
            path
            for name, rows in decls.items()
            for path, kind, _base in rows
            if kind == "class" and option_path(path) and entry["class"] in _ancestors(name, decls)
        }
        refs, uids = {f"res://{path}" for path in scripts}, set()
        for path in scripts:
            try:
                uids.add(_git_raw(root, "show", f"{head}:./{path}.uid").strip())
            except GitSourceError:
                pass
        uids.discard("")
        reachers = [
            {"path": path, "line": number, "value": corpus_text[path][number].strip(), "scoped": True}
            for path, number, ref_path, ref_uid in ref_rows
            if ref_path in refs or (ref_uid and ref_uid in uids)
        ]
        reachers.sort(key=lambda r: (r["path"], r["line"]))
        options.append(
            {
                "id": entry["class"],
                "file": source,
                "line": 0,
                "kind": "type",
                "default": None,
                "reachers": reachers,
                "probe": f"git grep -n -F {source} {head} -- '*.tres' '*.tscn'",
            }
        )
    test_classes: dict[str, list[str]] = {}
    for name, rows in decls.items():
        for path, kind, _base in rows:
            if kind == "class" and _posix(path).startswith("Tests/"):
                test_classes.setdefault(_posix(path), []).append(name)
    files_by_word: dict[str, set[str]] = {}
    for option in options:
        hits: set[str] | None = None
        for word in option["id"].split("."):
            if word not in files_by_word:
                files_by_word[word] = {
                    _posix(path) for path, _n, _t in _grep_lines(root, "-w", "-F", "-e", word, head, "--", "Tests/*.cs")
                }
            found = files_by_word[word]
            hits = found if hits is None else hits & found
        option["tests"] = sorted({name for path in hits for name in test_classes.get(path, [])})
    options.sort(key=lambda o: (o["id"], o["file"]))
    return options


def build_manifest(repo_arg: str, base_ref: str, head_ref: str) -> dict[str, Any]:
    repo = Path(repo_arg).resolve()
    root = Path(_git(repo, "rev-parse", "--show-toplevel")).resolve()
    base = _git(root, "rev-parse", f"{base_ref}^{{commit}}")
    head = _git(root, "rev-parse", f"{head_ref}^{{commit}}")
    merge_base = _git(root, "merge-base", base, head)
    effective = _effective_paths(repo, merge_base, head)
    effective_source = {path for path in effective if _source_path(path)}
    commits = _git(root, "rev-list", "--no-merges", "--reverse", f"{base}..{head}").splitlines()
    commit_rows: list[dict[str, Any]] = []
    path_commits: dict[str, list[str]] = {path: [] for path in effective_source}
    for commit in commits:
        changed = sorted({path for path in _commit_paths(repo, commit) if path in effective_source})
        commit_rows.append(
            {
                "id": commit,
                "subject": _subject(root, commit),
                "changedPaths": changed,
            }
        )
        for path in changed:
            path_commits[path].append(commit)

    units: list[dict[str, Any]] = []
    owned_paths: set[str] = set()
    for entry in commit_rows:
        commit = str(entry["id"])
        for path in entry["changedPaths"]:
            if path == "Jmodot":
                continue
            owned_paths.add(path)
            units.append(
                {
                    "id": f"change:{commit}:{_posix(path)}",
                    "subject": f"{entry['subject']} — {_posix(path)}",
                    "changedPaths": [path],
                    "sourceCommit": commit,
                    "sourceCommits": [commit],
                    "pairedRepo": None,
                }
            )
    for path in sorted(effective_source - owned_paths - {"Jmodot"}):
        units.append(
            {
                "id": f"path:{_posix(path)}",
                "subject": f"merge-resolution-only runtime/data path {_posix(path)}",
                "changedPaths": [path],
                "sourceCommit": None,
                "sourceCommits": [],
                "pairedRepo": None,
            }
        )
    if "Jmodot" in effective_source:
        paired = _gitlink_unit(repo, merge_base, head, "Jmodot")
        if paired:
            owners = path_commits["Jmodot"]
            paired["sourceCommit"] = owners[0] if len(owners) == 1 else None
            paired["sourceCommits"] = owners
            units.append(paired)

    commit_rows.sort(key=lambda entry: str(entry["id"]))
    units.sort(key=lambda unit: (str(unit["id"]), tuple(unit["changedPaths"])))
    return {
        "schema": "playtest-source/v3",
        "baseOid": base,
        "headOid": head,
        "mergeBase": merge_base,
        "effectivePaths": sorted(effective_source),
        "commits": commit_rows,
        "units": units,
        "options": _build_options(repo, merge_base, head),
    }


def _optional_override_rows(lines: list[str]) -> dict[str, set[str]]:
    """``Option coverage`` rows whose disposition opens with ``optional-override``: option id -> the
    backticked names the row cites. The option passes only when one names a manifest ``tests`` class,
    a test class under ``Tests/`` whose file mentions the option's class and member."""
    rows: dict[str, set[str]] = {}
    inside = False
    for line in lines:
        if line.startswith("#"):
            inside = bool(re.match(r"^#{2,4}\s+Option coverage\b", line, re.I))
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if inside and line.startswith("|") else []
        if len(cells) < 2 or not _strip_cell(cells[1]).lower().startswith("optional-override"):
            continue
        rows[_strip_cell(cells[0])] = set(re.findall(r"`([A-Za-z_]\w*)`", cells[1]))
    return rows


def _strip_cell(value: str) -> str:
    value = value.strip().strip("`").strip()
    value = re.sub(r"<br\s*/?>", ";", value, flags=re.I)
    value = re.sub(r"\*\*(.*?)\*\*", r"\1", value)
    return value.strip()


def _coverage_rows(lines: list[str]) -> tuple[list[dict[str, str]], list[str]]:
    heading = next((index for index, line in enumerate(lines) if COVERAGE_HEADING.match(line)), None)
    if heading is None:
        return [], ["SOURCE coverage — missing `### Change coverage` table"]
    rows: list[dict[str, str]] = []
    errors: list[str] = []
    header: list[str] | None = None
    for line in lines[heading + 1 :]:
        if re.match(r"^#{1,3}\s+", line) and not line.startswith("### Change coverage"):
            break
        if not line.lstrip().startswith("|"):
            continue
        cells = [_strip_cell(cell) for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        if header is None:
            if [cell.lower() for cell in cells[:3]] == ["source", "disposition", "evidence / route"]:
                header = cells[:3]
            continue
        if all(set(cell) <= {"-", ":", " "} for cell in cells[:3]):
            continue
        rows.append({"source": cells[0], "disposition": cells[1].lower(), "evidence": cells[2]})
    if header is None:
        errors.append("SOURCE coverage — table must have columns `Source`, `Disposition`, and `Evidence / route`")
    return rows, errors


def _source_ids(cell: str) -> list[str]:
    value = _strip_cell(cell)
    if not value:
        return []
    # Commas, semicolons, and <br> are the grouping separators. Paths may
    # contain spaces, so whitespace alone never splits a stable source ID.
    return [token.strip() for token in re.split(r"\s*[,;]\s*", value) if token.strip()]


def _coverage_map_sections(lines: list[str]) -> set[str]:
    start = next((i for i, line in enumerate(lines) if re.match(r"^###\s+Coverage map\s*$", line, re.I)), None)
    if start is None:
        return set()
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^#{1,3}\s+", lines[i])), len(lines))
    sections: set[str] = set()
    for line in lines[start + 1 : end]:
        if not line.lstrip().startswith("|"):
            continue
        first = _strip_cell(line.strip().strip("|").split("|", 1)[0])
        match = re.match(r"(\d+)(?:\.|\s|$)", first)
        if match:
            sections.add(match.group(1))
        elif first.lower() == "game feel":
            sections.add("game feel")
    return sections


def _game_feel_has_checkboxes(lines: list[str]) -> bool:
    appendix_at = next((i for i, line in enumerate(lines) if APPENDIX.match(line)), len(lines))
    start = next(
        (i for i, line in enumerate(lines[:appendix_at]) if re.match(r"^##\s+Game feel\s*$", line, re.I)),
        None,
    )
    if start is None:
        return False
    end = next((i for i in range(start + 1, appendix_at) if re.match(r"^##\s+", lines[i])), appendix_at)
    return any(CHECKBOX.match(line) for line in lines[start + 1 : end])


def _numbered_checkbox_sections(lines: list[str]) -> set[str]:
    appendix_at = next((i for i, line in enumerate(lines) if APPENDIX.match(line)), len(lines))
    current: str | None = None
    sections: set[str] = set()
    for line in lines[:appendix_at]:
        heading = re.match(r"^##\s+(\d+)\.\s+", line)
        if heading:
            current = heading.group(1)
            continue
        if re.match(r"^##\s+", line):
            current = None
            continue
        if current and CHECKBOX.match(line):
            sections.add(current)
    return sections


def lint_source(path: Path, manifest: dict[str, Any]) -> tuple[list[str], str, dict[str, int]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        receipt = "accounted 0/0"
        return [f"{path}:1: SOURCE read — {exc}"], receipt, {}
    findings: list[str] = []
    units = manifest.get("units", [])
    known = {str(unit["id"]) for unit in units}
    recorded = None
    for line in lines:
        match = SOURCE_HEAD.search(line)
        if match:
            recorded = match.group(1)
            break
    if recorded is None:
        findings.append(f"{path}:1: SOURCE head — missing recorded source head")
    elif recorded != manifest["headOid"]:
        findings.append(
            f"{path}:1: SOURCE head — recorded {recorded} does not match resolved {manifest['headOid']}"
        )

    rows, row_errors = _coverage_rows(lines)
    findings.extend(f"{path}:1: {error}" for error in row_errors)
    seen: dict[str, int] = {}
    dispositions: dict[str, int] = {key: 0 for key in ALLOWED_DISPOSITIONS}
    coverage_sections = _coverage_map_sections(lines)
    checkbox_sections = _numbered_checkbox_sections(lines)
    manual_sections: set[str] = set()
    for row_number, row in enumerate(rows, 1):
        disposition = row["disposition"]
        ids = _source_ids(row["source"])
        if disposition not in ALLOWED_DISPOSITIONS:
            findings.append(
                f"{path}:1: SOURCE disposition — row {row_number} has unsupported `{disposition}`"
            )
        for source_id in ids:
            seen[source_id] = seen.get(source_id, 0) + 1
            if source_id not in known:
                findings.append(f"{path}:1: SOURCE coverage — unknown source ID `{source_id}`")
            if disposition in dispositions:
                dispositions[disposition] += 1
            evidence = row["evidence"]
            if disposition == "manual":
                section = SECTION_REF.search(evidence)
                section_number = section.group(1) if section else None
                valid_section = section_number and re.search(
                    rf"^##\s+{re.escape(section_number)}\.\s+", "\n".join(lines), re.M
                )
                valid_route = (
                    section_number in coverage_sections
                    and "coverage map" in evidence.lower()
                    and section_number in checkbox_sections
                )
                if not valid_section or not valid_route:
                    findings.append(
                        f"{path}:1: SOURCE manual — `{source_id}` needs an existing numbered section, observable checkbox, and matching Coverage-map route"
                    )
                else:
                    manual_sections.add(section_number)
            elif disposition == "automated":
                if not re.search(
                    r"(?:/regression_gate\b|regression[_ -]gate\b|(?:\.claude/)?tests?/[^\s|]+|test_[A-Za-z0-9_.-]+\.py\b|[A-Za-z0-9_.-]+Tests?(?:\b|\.)|(?:proof|gate)\s*[:=]\s*\S+)",
                    evidence,
                    re.I,
                ):
                    findings.append(
                        f"{path}:1: SOURCE automated — `{source_id}` needs a named tracked proof or gate"
                    )
            elif disposition == "deferred":
                if not re.search(r"blocker", evidence, re.I) or not re.search(
                    r"re[- ]?entry|when |after |trigger|command|run ", evidence, re.I
                ):
                    findings.append(
                        f"{path}:1: SOURCE deferred — `{source_id}` needs a blocker and executable re-entry trigger"
                    )
            elif disposition == "not-player-visible":
                if len(evidence) < 8 or evidence.lower() in {"n/a", "na", "none", "tbd"}:
                    findings.append(
                        f"{path}:1: SOURCE not-player-visible — `{source_id}` needs a concrete reason"
                    )
    if _game_feel_has_checkboxes(lines) and "game feel" not in coverage_sections:
        findings.append(
            f"{path}:1: SOURCE reverse coverage — Game feel checkboxes need a Coverage-map route to the manual sections"
        )
    for section_number in sorted(checkbox_sections - manual_sections, key=int):
        findings.append(
            f"{path}:1: SOURCE reverse coverage — numbered section {section_number} has checkboxes but no manual source row"
        )
    for source_id, count in seen.items():
        if count > 1:
            findings.append(f"{path}:1: SOURCE coverage — `{source_id}` has {count} dispositions; expected exactly one")
    accounted = len(known.intersection(seen))
    for source_id in sorted(known - set(seen)):
        findings.append(f"{path}:1: SOURCE coverage — missing source unit `{source_id}`")
    if "legacy-unmapped" in "\n".join(lines).lower():
        findings.append(f"{path}:1: SOURCE legacy-unmapped — checked legacy content needs human mapping before publication")
    total_dispositions = sum(dispositions.values())
    if total_dispositions != accounted or any(count != 0 and source_id not in known for source_id, count in seen.items()):
        findings.append(
            f"{path}:1: SOURCE totals — disposition rows {total_dispositions} do not reconcile with accounted units {accounted}"
        )
    overrides = _optional_override_rows(lines)
    for option in manifest.get("options", []):
        cited = overrides.get(option["id"], set())
        if not option["reachers"] and cited & set(option.get("tests", [])):
            continue
        if not option["reachers"]:
            findings.append(
                f"{path}:1: SOURCE option — option {option['id']} ({option['kind']}): "
                f"no authored reacher in the production corpus; probe: {option['probe']}"
            )
    receipt = f"accounted {accounted}/{len(units)}"
    return findings, receipt, dispositions


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=usage(__doc__),
                                    formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--shape-only", action="store_true", help="run only R1-R8 shape checks")
    parser.add_argument("--repo", help="repository to resolve")
    parser.add_argument("--base", help="base ref for the frozen source")
    parser.add_argument("--head", help="head ref for the frozen source")
    parser.add_argument("--manifest-only", action="store_true", help="emit only the deterministic frozen manifest")
    parser.add_argument("--emit-manifest", action="store_true", help="emit manifest plus one document's lint receipt")
    parser.add_argument("docs", nargs="*", type=Path)
    return parser.parse_args(argv)


def _json_envelope(manifest: dict[str, Any], findings: list[str], receipt: str, counts: dict[str, int]) -> str:
    return json.dumps(
        {"manifest": manifest, "findings": findings, "receipt": receipt, "dispositions": counts},
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )


def main(argv: list[str]) -> int:
    if not argv:
        print(usage(__doc__))
        return 2
    args = _parse_args(argv)
    source_flags = any((args.repo, args.base, args.head)) or args.emit_manifest or args.manifest_only
    if args.shape_only and source_flags:
        print("playtest_checklist_lint: --shape-only cannot be combined with live-source options")
        return 2
    if args.manifest_only and (args.emit_manifest or args.docs):
        print("playtest_checklist_lint: --manifest-only accepts no document and cannot combine with --emit-manifest")
        return 2
    if not args.shape_only and not source_flags:
        print(
            "playtest_checklist_lint: source mode is required for PR documents; use --shape-only explicitly for R1-R8"
        )
        return 1
    if args.shape_only and not args.docs:
        print("playtest_checklist_lint: --shape-only requires at least one document")
        return 2
    if args.shape_only:
        findings = [finding for doc in args.docs for finding in lint_shape(doc)]
        for finding in findings:
            print(finding)
        print(f"playtest_checklist_lint: {len(args.docs)} doc(s), {len(findings)} finding(s)")
        return 1 if findings else 0
    if not args.repo or not args.base or not args.head:
        print("playtest_checklist_lint: --repo, --base, and --head are required for live-source mode")
        return 2
    if args.emit_manifest and len(args.docs) != 1:
        print("playtest_checklist_lint: --emit-manifest accepts exactly one document")
        return 2
    if not args.manifest_only and not args.docs:
        print("playtest_checklist_lint: live-source lint requires at least one document")
        return 2
    try:
        manifest = build_manifest(args.repo, args.base, args.head)
    except (GitSourceError, OSError) as exc:
        print(f"playtest_checklist_lint: SOURCE resolve — {exc}")
        return 1
    if args.manifest_only:
        print(json.dumps({"manifest": manifest}, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    findings: list[str] = []
    all_receipts: list[str] = []
    total_counts = {key: 0 for key in ALLOWED_DISPOSITIONS}
    for doc in args.docs:
        findings.extend(lint_shape(doc))
        source_findings, receipt, counts = lint_source(doc, manifest)
        findings.extend(source_findings)
        all_receipts.append(receipt)
        for key, value in counts.items():
            total_counts[key] += value
    receipt = all_receipts[0] if len(all_receipts) == 1 else "; ".join(all_receipts)
    if args.emit_manifest:
        print(_json_envelope(manifest, findings, receipt, total_counts))
    else:
        for finding in findings:
            print(finding)
        print(f"source head {manifest['headOid']}")
        print(receipt)
        print("source dispositions " + " ".join(f"{key}={total_counts[key]}" for key in ALLOWED_DISPOSITIONS))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
