#!/usr/bin/env python3
"""The mechanical half of the structure audit.

It checks `structure_rules.md` R1-R5 and R11-R13, orphan scenes and resources, and broken `res://` references,
over the files git lists (tracked, or untracked and not ignored).

Usage:
    python3 .claude/tools/structure_check.py [--root DIR] [--out FILE]
    python3 .claude/tools/structure_check.py --refs [--since REV]

The default mode runs every rule. `--refs` runs the broken-reference check and R5 only; with `--since REV` it
runs them only when `REV..HEAD` renames or deletes a `.cs` or moves a submodule pointer (an unreadable REV
runs them). One line per finding goes to stdout; `--out` writes the whole report as JSON: `findings` in
`.claude/schemas/review_findings.json`'s shape plus a `rule` key, `facts` for the judgment seat (R6, R9, R10),
and `scanned` counts. Exit 0: no finding. 1: findings. 2: it could not check, never a clean result.

Folders, the casing convention, the namespace root and the framework and reserved roots come from the
subsystem registry (`skills/project_subsystems/SKILL.md`). `adaptation.json` `tests_root` names the test tree.
An exception is one `adaptation.json` `structure_exceptions` row, `{path, rule, reason}`: `path` is a file, a
folder ending `/`, or an `fnmatch` pattern, and `rule` is one of R1-R5, R11-R13, orphan or ref. An R13 row may
add `namespace`, the namespace that folder's files declare instead of being skipped.
"""
import argparse
import fnmatch
import json
import posixpath
import re
import shlex
import sys
from collections import defaultdict
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "hooks"))
import adaptation  # noqa: E402
import cli_usage  # noqa: E402
from _checkout_root import harness_root  # noqa: E402
from _git_run import run as git_run  # noqa: E402
from type_decls import declared_types  # noqa: E402

REGISTRY = ".claude/skills/project_subsystems/SKILL.md"
AGENT = "structure_check"
ORGANIZATIONS = ("feature", "layer", "ui", "hybrid")
RULES = ("R1", "R2", "R3", "R4", "R5", "R11", "R12", "R13", "orphan", "ref")
CASINGS = {
    "PascalCase": re.compile(r"^[A-Z0-9][A-Za-z0-9]*$"),
    "camelCase": re.compile(r"^[a-z0-9][A-Za-z0-9]*$"),
    "snake_case": re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$"),
    "kebab-case": re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$"),
}
CS_STEM = re.compile(r"^[A-Z][A-Za-z0-9]*(\.[A-Z][A-Za-z0-9]*)*$")
SNAKE = CASINGS["snake_case"]
# R3: the forbidden shapes, then what a root file may be. Any other root file is reported too.
ROOT_FORBIDDEN = ("*.old", "*.bak", "tmp*", "*-cwd", "nul", "*.tscn", "*.tres")
ROOT_ALLOWED = (".*", "README*", "LICENSE*", "CHANGELOG*", "CLAUDE.md", "AGENTS.md", "project.godot", "*.csproj",
                "*.csproj.*", "*.sln", "*.slnx", "*.sln.*", "*.DotSettings", "global.json", "nuget.config",
                "Directory.*", "export_presets.cfg", "*.runsettings", "GlobalUsings.cs")
SIDECARS = (".uid", ".import")
SCENES = (".tscn", ".tres")
SOURCES = (".cs", ".gd")
REFERENCERS = SCENES + SOURCES + (".godot", ".cfg", ".gdshader", ".gdshaderinc", ".csv", ".json")
# Never a referencer and never a subject: harness files and engine or build output.
UNSCANNED = (".claude/", ".git/", ".github/", ".godot/", "bin/", "obj/", "TestResults/")

_CS_TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|\$?@\$?"(?:""|[^"])*"|\$?"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])\'', re.S)
_QUOTED_RES = re.compile(r'["\']\*?(res://[^"\'\n]*)["\']')
_UID = re.compile(r"uid://[a-z0-9_]+")
_HEADER = re.compile(r"^\[gd_(?:scene|resource)\s([^\n]*)\]", re.M)
_EXT = re.compile(r"^\[ext_resource\s([^\n]*)\]", re.M)
_ATTR = re.compile(r'(\w+)="([^"]*)"')
_NAMESPACE = re.compile(r"^\s*namespace\s+([A-Za-z_][\w.]*)", re.M)
_FENCE = re.compile(r"```yaml\n(.*?)```", re.S)


class Unreadable(Exception):
    """An input the check needs is missing or malformed, so nothing it would report is trustworthy."""


def _scalar(raw):
    raw = raw.strip()
    if raw.startswith("["):
        return [item.strip().strip("\"'") for item in raw.strip("[]").split(",") if item.strip()]
    return raw.strip("\"'")


def registry(root):
    """(`conventions` dict, `subsystems` rows) from the registry's fenced YAML block."""
    try:
        text = (root / REGISTRY).read_text(encoding="utf-8")
    except OSError as exc:
        raise Unreadable(f"{REGISTRY}: {exc}")
    block = next((m.group(1) for m in _FENCE.finditer(text) if "subsystems:" in m.group(1)), None)
    if block is None:
        raise Unreadable(f"{REGISTRY}: no fenced yaml block holds `subsystems:`")
    head, _, body = block.partition("subsystems:")
    conventions = {key: _scalar(value) for key, value in re.findall(r"^\s+(\w+):[ \t]*(\S.*)$", head, re.M)}
    for key in ("project_folder_case", "namespace_root", "framework_paths", "reserved_paths"):
        if not conventions.get(key):
            raise Unreadable(f"{REGISTRY}: conventions lacks `{key}`")
    if conventions["project_folder_case"] not in CASINGS:
        raise Unreadable(f"{REGISTRY}: project_folder_case is not one of {', '.join(CASINGS)}")
    rows = []
    for chunk in re.split(r"^\s*-\s+id:", body, flags=re.M)[1:]:
        fields = {key: _scalar(value) for key, value in re.findall(r"^\s+(\w+):[ \t]*(\S.*)$", chunk, re.M)}
        row = {"id": chunk.split("\n", 1)[0].strip(), "paths": fields.get("paths"),
               "organization": fields.get("organization")}
        if not isinstance(row["paths"], list) or not row["paths"]:
            raise Unreadable(f"{REGISTRY}: subsystem `{row['id']}` has no inline `paths: [...]` list")
        rows.append(row)
    if not rows:
        raise Unreadable(f"{REGISTRY}: no subsystem rows")
    return conventions, rows


def listed(root):
    """Every file git lists under `root` that exists on disk, root-relative with `/`."""
    run = git_run(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=str(root))
    if run.returncode != 0:
        raise Unreadable(f"git ls-files failed in {root}: {run.err_text.strip()}")
    return sorted({p for p in run.text.split("\0") if p and (root / p).is_file()})


def _words(name):
    return [w for w in re.split(r"[_\-\s]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", name) if w]


def _recase(name, casing):
    words = _words(name)
    if casing == "snake_case":
        return "_".join(w.lower() for w in words)
    if casing == "kebab-case":
        return "-".join(w.lower() for w in words)
    joined = "".join(w[:1].upper() + w[1:] for w in words)
    return joined[:1].lower() + joined[1:] if casing == "camelCase" else joined


def _cs_split(text):
    """(code with comments and literals blanked, the string literals' contents)."""
    literals = []

    def blank(match):
        token = match.group(0)
        if token.startswith("/"):
            return "\n" * token.count("\n")
        if token.endswith('"'):
            literals.append(token.lstrip("$@")[1:-1])
        return '""' + "\n" * token.count("\n")

    return _CS_TOKEN.sub(blank, text), literals


class Project:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.conventions, self.subsystems = registry(self.root)
        problems = []
        values = adaptation.load(self.root / ".claude", problems)
        if problems:
            raise Unreadable("; ".join(problems))
        self.tests = values["tests_root"].rstrip("/") + "/"
        self.homes = ("Logic", "Integration", "Sanity") + tuple(values["ungated_test_dirs"])
        self.exceptions = values["structure_exceptions"]
        for row in self.exceptions:
            if not (isinstance(row, dict) and row.get("path") and row.get("rule") in RULES and row.get("reason")):
                raise Unreadable(f"structure_exceptions row {json.dumps(row)}: it needs `path`, `reason` and "
                                 f"`rule`, one of {', '.join(RULES)}")
        self.framework = tuple(p.rstrip("/") + "/" for p in self.conventions["framework_paths"])
        self.reserved = tuple(p.rstrip("/") + "/" for p in self.conventions["reserved_paths"])
        self.playtest = tuple(p.rstrip("/") + "/" for p in self.conventions.get("playtest_scenario_paths") or [])
        self.files = listed(self.root)
        for prefix in self.framework:
            if not (self.root / prefix).is_dir() or not any((self.root / prefix).iterdir()):
                raise Unreadable(f"framework root {prefix} is missing or empty: initialize it, then rerun")
            if (self.root / prefix / ".git").exists():  # a submodule: the parent lists only its pointer
                self.files += [prefix + p for p in listed(self.root / prefix)]
        self.present = set(self.files)
        self._text = {}
        self.findings = []

    def text(self, rel):
        if rel not in self._text:
            try:
                self._text[rel] = (self.root / rel).read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                raise Unreadable(f"{rel}: {exc}")
        return self._text[rel]

    def scanned(self):
        return [f for f in self.files if not f.startswith(UNSCANNED)]

    def owned(self):
        """The project's own files: not framework, not reserved."""
        return [f for f in self.scanned() if not f.startswith(self.framework + self.reserved)]

    def excepted(self, rule, path):
        for row in self.exceptions:
            if row["rule"] != rule or (rule == "R13" and row.get("namespace")):
                continue
            pattern = row["path"]
            if path == pattern.rstrip("/") or (pattern.endswith("/") and path.startswith(pattern)) \
                    or fnmatch.fnmatchcase(path, pattern):
                return True
        return False

    def add(self, rule, action, path, description, rationale, quote=None, category="rule", critical=False, **fields):
        if self.excepted(rule, path):
            return
        evidence = {"file": path, "quote": quote} if quote else {"command": f"git ls-files -- {shlex.quote(path)}", "output": path}
        self.findings.append(dict(fields, rule=rule, agent=AGENT, action=action, category=category,
                                  critical=critical, file=f"{path}:1", description=description,
                                  rationale=rationale, evidence=[evidence]))


def folder_case(project):
    casing = project.conventions["project_folder_case"]
    folders = set()
    for path in project.owned():
        parts = path.split("/")[:-1]
        folders.update("/".join(parts[:i + 1]) for i in range(len(parts)))
    for folder in sorted(folders):
        parent, _, name = folder.rpartition("/")
        if any(part.startswith(".") for part in folder.split("/")) or CASINGS[casing].match(name):
            continue
        target = posixpath.join(parent, _recase(name, casing))
        if target.lower() == folder.lower() or not (project.root / target).exists():
            project.add("R1", "FIX", folder, f"Folder `{name}` is not {casing}", "R1: one folder casing",
                        old=folder, new=target, scope=[folder])
        else:
            project.add("R1", "PLAN", folder, f"Folder `{name}` is not {casing} and `{target}` is taken",
                        "R1: one folder casing", scope=[folder],
                        question=f"Which name does `{folder}` take?")


def file_case(project):
    for path in project.owned():
        parent, _, name = path.rpartition("/")
        stem, extension = posixpath.splitext(name)
        if extension == ".cs" and not CS_STEM.match(stem):
            project.add("R2", "PLAN", path, f"`{name}` is not PascalCase", "R2: `.cs` files are PascalCase",
                        scope=[path], options=[f"Rename the file and its class to `{_recase(stem, 'PascalCase')}`"])
        elif extension in SCENES and not SNAKE.match(stem):
            target = posixpath.join(parent, _recase(stem, "snake_case") + extension)
            if target.lower() != path.lower() and (project.root / target).exists():
                project.add("R2", "PLAN", path, f"`{name}` is not snake_case and `{target}` is taken",
                            "R2: scenes and resources are snake_case", scope=[path],
                            question=f"Which name does `{path}` take?")
            else:
                project.add("R2", "FIX", path, f"`{name}` is not snake_case", "R2: scenes and resources are snake_case",
                            old=path, new=target, scope=[path])


def root_files(project):
    engine = set(_QUOTED_RES.findall(project.text("project.godot"))) if "project.godot" in project.present else set()
    names = [f for f in project.scanned() if "/" not in f and not f.startswith(project.framework)]
    for name in names:
        base = name
        while base.endswith(SIDECARS):
            base = posixpath.splitext(base)[0]
        if base != name and base in project.present:
            continue
        forbidden = any(fnmatch.fnmatchcase(name, p) for p in ROOT_FORBIDDEN)
        if not forbidden and ("res://" + name in engine or any(fnmatch.fnmatchcase(name, p) for p in ROOT_ALLOWED)):
            continue
        project.add("R3", "ASK", name, "Loose artifact at the project root" if forbidden
                    else "Root file that is no build or engine manifest, README, LICENSE or CHANGELOG",
                    "R3: keep the root free of loose artifacts", scope=[name],
                    question=f"Where does `{name}` belong?",
                    options=["Move it into the folder that owns it",
                             "Delete it, wins when nothing references it and its owner no longer wants it",
                             "Keep it with a structure_exceptions row, wins when a tool requires it at the root"])


def test_placement(project):
    homes = tuple(project.tests + kind + "/" for kind in project.homes)
    for path in project.owned():
        if re.search(r"(Test|TestSuite|Tests)\.cs$", path) and not path.startswith(homes):
            project.add("R4", "PLAN", path, "Test file outside the test folders", "R4: tests live under the test tree",
                        scope=[path], options=["Move it under " + " or ".join(homes) + ", by the kind of test it is"])


def references(project):
    """Parsed `.tscn`/`.tres` headers: {path: (header attributes, [ext_resource attributes])}."""
    parsed = {}
    for path in project.scanned():
        if path.endswith(SCENES):
            text = project.text(path)
            header = _HEADER.search(text)
            parsed[path] = (dict(_ATTR.findall(header.group(1))) if header else {},
                            [dict(_ATTR.findall(m.group(1))) for m in _EXT.finditer(text)])
    return parsed


def uid_map(project, parsed):
    """{uid: path} for every file that declares one: scene and resource headers, `.uid` and `.import` sidecars."""
    uids = {attrs["uid"]: path for path, (attrs, _) in parsed.items() if "uid" in attrs}
    for path in project.files:
        if path.endswith(SIDECARS):
            found = _UID.search(project.text(path))
            if found:
                uids[found.group(0)] = posixpath.splitext(path)[0]
    return uids


def companion_uid(project, parsed):
    seen = {}
    for path, (_, externals) in parsed.items():
        for ext in externals:
            target = ext.get("path", "")[len("res://"):]
            if target.endswith(".cs") and target in project.present:
                seen.setdefault(target, path)
    for script, scene in sorted(seen.items()):
        if script + ".uid" not in project.present and not script.startswith(project.framework + project.reserved):
            project.add("R5", "PLAN", script, f"`{scene}` uses this script and it has no `.cs.uid`",
                        "R5: a scene-attached script keeps its `.cs.uid`", scope=[script],
                        options=["Import the project so Godot writes the sidecar, then commit it"])


def broken(project, parsed, uids):
    """Dangling `ext_resource` paths, UIDs and classes, and `res://` literals with no file."""
    declared = {path: uid for uid, path in uids.items()}
    classes = {}

    def types(path):
        if path not in classes:
            classes[path] = {n for line in project.text(path).splitlines() for n in declared_types(line)}
        return classes[path]

    every_class = None
    by_name = defaultdict(list)
    for path in project.files:
        by_name[posixpath.basename(path)].append(path)

    def missing(source, literal, uid, rationale="A missing target fails the load"):
        target = literal[len("res://"):]
        moved = uids.get(uid)
        if moved and moved != target:
            project.add("ref", "FIX", source, f"`{literal}` is gone; its UID is now `{moved}`", rationale,
                        quote=literal, category="bug", critical=True, old=literal, new="res://" + moved,
                        scope=[source])
            return
        near = by_name.get(posixpath.basename(target), [])
        extra = {"options": [f"Point it at `res://{near[0]}`"]} if len(near) == 1 \
            else {"question": f"Which file replaces `{literal}`, or does the reference go?"}
        project.add("ref", "PLAN", source, f"`{literal}` does not exist", rationale, quote=literal, category="bug",
                    critical=True, scope=[source], **extra)

    for source, (attrs, externals) in sorted(parsed.items()):
        if source.startswith(project.framework):
            continue
        for ext in externals:
            literal, uid = ext.get("path", ""), ext.get("uid")
            if not literal.startswith("res://"):
                continue
            target = literal[len("res://"):]
            if not (project.root / target).is_file():
                missing(source, literal, uid)
                continue
            if uid and target in declared and declared[target] != uid:
                # Godot falls back to the path for a UID nothing declares; one another file declares loads that file.
                project.add("ref", "FIX", source, f"`{literal}` carries UID {uid}; the file is {declared[target]}",
                            "A stale UID loads the file that declares it, or warns and falls back to the path",
                            quote=uid, category="bug", critical=uid in uids, old=uid, new=declared[target],
                            scope=[source])
            if target.endswith(".cs") and posixpath.basename(target)[:-3] not in types(target):
                project.add("ref", "PLAN", source, f"`{target}` declares no class named after the file",
                            "Godot binds a C# script to the class its file names", quote=literal, category="bug",
                            critical=True, scope=[source, target],
                            question=f"Which class should `{literal}` load?")
        wanted = attrs.get("script_class")
        if wanted:
            if every_class is None:
                every_class = {n for path in project.files if path.endswith(SOURCES) for n in types(path)}
            if wanted not in every_class:
                project.add("ref", "PLAN", source, f'script_class "{wanted}" is declared nowhere',
                            "The resource's class no longer exists", quote=wanted, category="bug", critical=True,
                            scope=[source], question=f"Which class replaces `{wanted}`?")

    for source in project.scanned():
        if source.startswith(project.framework + project.reserved + (project.tests,)):
            continue
        if source.endswith(".cs"):
            literals = [s for s in _cs_split(project.text(source))[1] if s.startswith("res://")]
        elif source.endswith(".gd") or source == "project.godot":
            literals = _QUOTED_RES.findall(project.text(source))
        else:
            continue
        for literal in sorted(set(literals)):
            target = literal[len("res://"):]
            if re.search(r"[{}%*?<>]|\.\.\.", literal) or not posixpath.splitext(target)[1] or target.startswith("."):
                continue
            if not (project.root / target).exists():
                missing(source, literal, None, "A `res://` literal with no file fails when it is loaded")


def orphans(project, parsed, uids):
    cited, cited_uids, folders = set(), set(), set()
    for path in project.scanned():
        if not path.endswith(REFERENCERS):
            continue
        text = project.text(path)
        own = parsed[path][0].get("uid") if path in parsed else None
        cited_uids.update(uid for uid in _UID.findall(text) if uid != own)
        literals = _cs_split(text)[1] if path.endswith(".cs") else _QUOTED_RES.findall(text)
        for literal in literals:
            if not literal.startswith("res://"):
                continue
            target = literal[len("res://"):]
            placeholder = re.search(r"[{%*]", target)
            if placeholder:
                target = target[:placeholder.start()].rpartition("/")[0]
            if target != path:
                cited.add(target)
            # A test or a vendored tool naming a folder walks it; it does not make the game load it.
            loader = not path.startswith((project.tests,) + project.reserved)
            if loader and target.rstrip("/") and (project.root / target.rstrip("/")).is_dir():
                folders.add(target.rstrip("/") + "/")
    cited.update(uids[uid] for uid in cited_uids if uid in uids)
    covered = []
    for path in project.owned():
        if not path.endswith(SCENES) or path.startswith((project.tests,) + project.playtest) or "/" not in path:
            continue
        if path in cited:
            continue
        if path.startswith(tuple(folders) or ("\0",)):
            covered.append(path)
            continue
        project.add("orphan", "ASK", path, "Nothing names this file by path or UID", "An unreferenced file is clutter",
                    scope=[path], question=f"Is `{path}` still wanted?",
                    options=["Delete it",
                             "Keep it with a structure_exceptions row, wins when the editor or a tool opens it directly"])
    return covered, sorted(f for f in folders if any(p.startswith(f) for p in covered))


def framework_boundary(project):
    name = re.compile(r"(?<![\w.])%s(?![\w])" % re.escape(project.conventions["namespace_root"]))
    for path in project.files:
        if not (path.startswith(project.framework) and path.endswith(".cs")):
            continue
        code = _cs_split(project.text(path))[0]
        found = name.search(code)
        if found:
            line = code.count("\n", 0, found.start())
            project.add("R11", "PLAN", path, f"Framework code names the project namespace (line {line + 1})",
                        "R11: a reusable framework never depends on its consumer",
                        quote=project.text(path).splitlines()[line].strip(), category="rule", critical=True,
                        scope=[path], options=["Remove the reference, adding a framework-owned seam that project "
                                               "startup fills when the value is needed"])


def top_level_owners(project):
    owners = {p.split("/")[0] for row in project.subsystems for p in row["paths"]}
    tops = {f.split("/")[0] for f in project.owned() if "/" in f and not f.startswith(".")}
    for top in sorted(tops - owners):
        project.add("R12", "ASK", top, f"Top-level folder `{top}/` has no subsystem owner",
                    "R12: every project folder has one owner", scope=[top + "/", REGISTRY],
                    question=f"Who owns `{top}/`?",
                    options=["Add a subsystem registry row",
                             "Move it under an existing subsystem, wins when one already owns this concern",
                             "Add it to reserved_paths, wins when it holds no project code or content"])
    for row in project.subsystems:
        if row["organization"] not in ORGANIZATIONS:
            project.add("R12", "ASK", REGISTRY, f"Subsystem `{row['id']}` declares no valid organization",
                        "R12: each subsystem declares its organization", quote=f"id: {row['id']}",
                        scope=[REGISTRY], question=f"How is `{row['id']}` organized?",
                        options=[f"{name}, wins when its subfolders follow the {name} style in structure_rules.md"
                                 for name in ORGANIZATIONS])


def namespaces(project):
    root_name = project.conventions["namespace_root"]
    aliases = sorted(((r["path"].rstrip("/"), r["namespace"]) for r in project.exceptions
                      if r["rule"] == "R13" and r.get("namespace")), key=lambda a: -len(a[0]))
    wrong = defaultdict(list)
    for path in project.owned():
        if not path.endswith(".cs") or path.startswith(project.tests):
            continue
        text = project.text(path)
        code = _cs_split(text)[0]
        names = _NAMESPACE.findall(code)
        if not names and not any(declared_types(line) for line in code.splitlines()):
            continue
        folder = posixpath.dirname(path)
        prefix, rest = root_name, folder
        for alias, namespace in aliases:
            if folder == alias or folder.startswith(alias + "/"):
                prefix, rest = namespace, folder[len(alias):].strip("/")
                break
        expected = ".".join([prefix] + [_recase(part, "PascalCase") for part in rest.split("/") if part])
        for name in names or [""]:
            if name.lower() != expected.lower():
                wrong[(folder, name, expected)].append(path)
    for (folder, name, expected), paths in sorted(wrong.items()):
        low = not name.startswith(root_name) or expected.lower().rpartition(".")[0] == name.lower()
        project.add("R13", "PLAN", paths[0], f"`{folder}/` declares `{name or 'no namespace'}`, expected `{expected}`"
                    + (" (low confidence: a parent or foreign namespace)" if low and name else ""),
                    "R13: namespaces mirror folders", scope=paths,
                    quote=f"namespace {name}" if name else None,
                    options=[f"Rename the namespace to `{expected}` and update consumer usings",
                             "Add an R13 structure_exceptions row with its namespace, wins when the difference "
                             "is intended",
                             "Rename the folder or the colliding type, wins when the namespace is the right name"])


def facts(project, parsed):
    """What the judgment seat needs and a script can settle. Reported, never judged here."""
    owned = [f for f in project.owned() if not f.endswith(SIDECARS)]
    direct, parents = defaultdict(list), set()
    for path in owned:
        folder = posixpath.dirname(path)
        if folder:
            direct[folder].append(path)
        while posixpath.dirname(folder):
            folder = posixpath.dirname(folder)
            parents.add(folder)

    def organization(path):
        for row in project.subsystems:
            if any(path.startswith(p) for p in row["paths"]):
                return row["organization"]
        return None

    users = defaultdict(set)
    for scene, (_, externals) in parsed.items():
        for ext in externals:
            target = ext.get("path", "")[len("res://"):]
            if target.endswith(".cs"):
                users[target].add(scene)
    return {
        "singleFileFolders": sorted(f for f, files in direct.items() if len(files) == 1 and f not in parents),
        "mixedLayerFolders": sorted(f for f, files in direct.items() if organization(f + "/") == "layer"
                                    and any(p.endswith(".cs") for p in files)
                                    and any(not p.endswith(".cs") for p in files)),
        "splitFeatureScripts": sorted(
            f"{script} is used only by {next(iter(scenes))}" for script, scenes in users.items()
            if len(scenes) == 1 and organization(script) == "feature"
            and posixpath.dirname(script) != posixpath.dirname(next(iter(scenes)))),
    }


def audit(root, refs_only=False):
    project = Project(root)
    parsed = references(project)
    uids = uid_map(project, parsed)
    scanned = project.scanned()
    report = {"findings": project.findings, "scanned": {
        "files": len(scanned), "cs": sum(f.endswith(".cs") for f in project.owned() if not f.startswith(project.tests)),
        "scenesAndResources": len(parsed)}}
    companion_uid(project, parsed)
    broken(project, parsed, uids)
    if not refs_only:
        folder_case(project)
        file_case(project)
        root_files(project)
        test_placement(project)
        framework_boundary(project)
        top_level_owners(project)
        namespaces(project)
        covered, folders = orphans(project, parsed, uids)
        report["scanned"]["orphanCheckSkippedUnderLoadedFolders"] = len(covered)
        report["facts"] = dict(facts(project, parsed), loadedFolders=folders)
    return report


def cs_moved(root, since):
    """True when `since..HEAD` renames or deletes a `.cs` or moves a submodule pointer, or cannot be read."""
    run = git_run(["diff", "--raw", "-z", "--find-renames", "--relative", since, "HEAD"], cwd=str(root))
    if run.returncode != 0:
        print(f"structure_check: cannot read {since}..HEAD, so checking the references", file=sys.stderr)
        return True
    fields = iter(run.text.split("\0"))
    for meta in fields:
        if not meta.startswith(":"):
            continue
        old_mode, new_mode, _, _, status = meta[1:].split()
        old = next(fields)
        if status[0] in "RC":
            next(fields)
        if "160000" in (old_mode, new_mode) or (status[0] in "RD" and old.endswith(".cs")):
            return True
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=cli_usage.usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root")
    parser.add_argument("--out")
    parser.add_argument("--refs", action="store_true")
    parser.add_argument("--since")
    args = parser.parse_args(argv)
    if args.since and not args.refs:
        parser.error("--since needs --refs")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    root = Path(args.root) if args.root else harness_root()
    if args.since and not cs_moved(root, args.since):
        print(f"structure_check: no .cs renamed or deleted since {args.since}; nothing to check")
        return 0
    try:
        report = audit(root, refs_only=args.refs)
    except Unreadable as exc:
        print(f"structure_check: could not check: {exc}", file=sys.stderr)
        return 2
    for row in report["findings"]:
        print(f"{row['rule']} {row['action']} {row['file'].rsplit(':', 1)[0]} -- {row['description']}")
    print(f"structure_check: {len(report['findings'])} finding(s); "
          + ", ".join(f"{key} {value}" for key, value in report["scanned"].items()))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=1), encoding="utf-8", newline="\n")
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
