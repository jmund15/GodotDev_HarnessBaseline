#!/usr/bin/env python3
"""Guard against Export VALUE LOSS in .tres / .tscn files -- two shapes, one C# default index.

Both are read by comparing each block (a node, a sub-resource) with itself before the change, never line by line: a
setting belongs to its block, and a block that now runs another script has no old setting to lose.

Shape 1 -- null-strip (`Field = null` GAINED). An editor resave of a scene whose script
grew a new [Export] writes previously-omitted Exports as explicit `Field = null`; on load
null coerces to type-zero, not the C# field-init default, so a MEANINGFUL default
(`= true`, `MaxSlots = 24`, `NodePath _childPath = "Child"`) is lost with a green
build (a scene's `GetNode(empty)` NRE).

Shape 2 -- vanished line (`Field = value` gone from its block). Since 4.7.1 the text
saver OMITS every script property equal to its C# default (resource_format_text.cpp,
`PropertyUtils::get_property_default_value`), so a resave legitimately deletes
`StrengthRequired = 1` when the C# default is 1 -- a diff that reads exactly like data
loss. Compare the removed value against the C# default: equal -> fixed-point rewrite,
ignore; different -> authored value LOST (an omission once read as a strip). Unparseable values (enum / struct initializers) report as
UNVERIFIED -- warn, never deny.

The C# index maps every tracked `[Export]` name (Jmodot submodule included) to the SET
of initializers across classes: `Value` exists on many classes, so a removed value is
benign if it matches ANY class's default for that name (conservative against false
denials). Both shapes are diff-scoped -- they catch the NEXT strip, never committed state.

Modes:
    tres_nullstrip_guard.py              # scan staged (git diff --cached); exit 1 on strip
    tres_nullstrip_guard.py --worktree   # working tree vs HEAD (uncommitted authoring); report, exit 0
    judge(cwd, git_env)                  # git's commit-msg hook (`pre_bash_dispatch.COMMIT_JUDGES`)

Escape hatch (a field genuinely made nullable, or its C# default deliberately changed):
set HARNESS_ALLOW_TRES_NULLSTRIP=1 in the environment.
"""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _git_run  # noqa: E402
from _git_run import git_environ  # noqa: E402
from _checkout_root import repo_arg  # noqa: E402
from _hook_parts import bounded_report  # noqa: E402

# Windows pipes default to cp1252 through Python 3.14; git diff text now decodes as real
# UTF-8, so a non-ASCII .tres string payload or path would raise UnicodeEncodeError on write.
# LF-only: Windows text mode adds a CR per line, which the cap's byte count does not see.
sys.stdout.reconfigure(encoding="utf-8", newline="\n")
sys.stderr.reconfigure(encoding="utf-8", newline="\n")

# A property assignment line: a leading-Uppercase Export or a leading-underscore private one
# (this project's `[Export] private _field` form). Engine keys are never [Export]s.
PROP_LINE = re.compile(r"^(_?[A-Za-z][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
BLOCK_HDR = re.compile(r"^\[(gd_scene|gd_resource|ext_resource|sub_resource|node|resource|connection|editable)\b(.*)\]\s*$")
ATTR = re.compile(r'(\w+)="([^"]*)"')
EXT_REF = re.compile(r'^ExtResource\("([^"]*)"\)$')
ENGINE_KEYS = {"script", "resource_name", "resource_local_to_scene"}
FILE_HDR = re.compile(r"^\+\+\+ b/(.*)$")

# The git environment naming the index under judgment, set by `judge`. None inherits.
_GIT_ENV = None

# C# [Export] property with an initializer: `[Export...] <mods> Type Name { get; set; } = DEFAULT;`
CS_PROP = re.compile(
    r"\[Export\b[^\]]*\]"
    r"(?:\s*\[[^\]]*\])*"
    r"\s*(?:public|private|protected|internal|static|virtual|override|sealed|\s)+"
    r"[\w<>\?,\.\[\]]+\s+"
    r"(_?\w+)\s*"
    r"\{[^{}]*\}\s*"
    r"=\s*([^;]+);"
)
# C# [Export] field with an initializer: `[Export...] <mods> Type Name = DEFAULT;`
CS_FIELD = re.compile(
    r"\[Export\b[^\]]*\]"
    r"(?:\s*\[[^\]]*\])*"
    r"\s*(?:public|private|protected|internal|static|readonly|\s)+"
    r"[\w<>\?,\.\[\]]+\s+"
    r"(_?\w+)\s*"
    r"=\s*([^;{]+);"
)
# C# [Export] with NO initializer (implicit type-zero default): `... Name { get; set; }` then
# no `=`, or a bare field `... Name;`.
CS_NOINIT = re.compile(
    r"\[Export\b[^\]]*\]"
    r"(?:\s*\[[^\]]*\])*"
    r"\s*(?:public|private|protected|internal|static|virtual|override|sealed|readonly|\s)+"
    r"[\w<>\?,\.\[\]]+\s+"
    r"(_?\w+)\s*"
    r"(?:\{[^{}]*\}[ \t]*(?:\r?\n|$)|;)"
)

# Defaults that coerce to the same value `= null` loads as -> harmless, not a strip.
SAFE_DEFAULTS = {
    "null", "default", "false", '""', "string.empty",
    "0", "0f", "0d", "0m", "0u", "0l", "0ul", "0.0", "0.0f", "0.0d",
}

# Canonical tokens for value comparison.
EMPTY, NULL, UNKNOWN = "<EMPTY>", "<NULL>", None


def is_meaningful(default: str) -> bool:
    """True if losing this C# default (to a scene `= null`) changes behavior."""
    d = default.strip().rstrip(";").strip()
    # `null!` / `default!` -- the null-forgiving [RequiredExport] convention. The
    # C# default IS null (assigned in-editor); a scene `= null` loses nothing.
    d = d.rstrip("!").strip()
    dl = d.lower()
    if dl in SAFE_DEFAULTS:
        return False
    if dl.startswith("new"):      # collection / ref default -- Godot replaces on load
        return False
    if dl.startswith(">"):        # mis-captured expression-bodied member
        return False
    if dl.endswith(".zero"):      # Vector*.Zero etc -- null coerces to the same zero
        return False
    return True


def _num(s: str):
    try:
        return float(s)
    except ValueError:
        return None


def canon_cs(default: str):
    """Canonical form of a C# initializer, or UNKNOWN when it cannot be compared."""
    d = default.strip().rstrip(";").strip().rstrip("!").strip()
    dl = d.lower()
    if dl in ("null", "default"):
        return NULL
    if dl in ("true", "false"):
        return dl
    if dl.startswith("new") or dl in ("[]", "string.empty"):
        return EMPTY
    m = re.fullmatch(r"([-+]?\d*\.?\d+(?:e[-+]?\d+)?)[fdmul]*", dl)
    if m:
        return _num(m.group(1))
    if len(d) >= 2 and d[0] == '"' and d[-1] == '"':
        return d[1:-1]
    return UNKNOWN


def canon_tres(value: str):
    """Canonical form of a .tres/.tscn property literal, or UNKNOWN."""
    v = value.strip()
    vl = v.lower()
    if vl == "null":
        return NULL
    if vl in ("true", "false"):
        return vl
    if (re.fullmatch(r"(?:Array\[[^\]]*\]\()?\[\s*\]\)?", v)
            or re.fullmatch(r"(?:Dictionary\[[^\]]*\]\()?\{\s*\}\)?", v)
            or re.fullmatch(r"Packed\w+Array\(\s*\)", v)):
        return EMPTY
    n = _num(v)
    if n is not None:
        return n
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        return v[1:-1]
    if v.startswith('&"') and v.endswith('"'):
        return v[2:-1]
    return UNKNOWN


def diff_lines(worktree=False):
    # Whole files, so each side of the diff can be read back as its blocks.
    cmd = ["git", "diff", "-U1000000", "--no-color"]
    cmd += ["HEAD"] if worktree else ["--cached"]
    cmd += ["--", "*.tres", "*.tscn"]
    return _git_run.run(cmd[1:], env=_GIT_ENV).text.splitlines()


def changed_files(lines):
    """Yield (path, old lines, new lines) for each changed file the new side still has."""
    path, old, new, in_hunk = None, [], [], False
    for line in [*lines, "diff --git"]:
        line = line.rstrip("\r")
        if line.startswith("diff --git"):
            if path is not None:
                yield path, old, new
            path, old, new, in_hunk = None, [], [], False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk:
            hdr = FILE_HDR.match(line)
            path = hdr.group(1) if hdr else path
        else:
            if line[:1] in (" ", "-"):
                old.append(line[1:])
            if line[:1] in (" ", "+"):
                new.append(line[1:])


def read_blocks(lines):
    """A scene's blocks: key -> (the script it runs, {field: value}). A sub-resource is keyed by its id, a node by its
    name and parent."""
    scripts, blocks, block = {}, {}, None
    for line in lines:
        hdr = BLOCK_HDR.match(line)
        if hdr:
            kind, attrs = hdr.group(1), dict(ATTR.findall(hdr.group(2)))
            block = None
            if kind == "ext_resource":
                scripts[attrs.get("id")] = attrs.get("path")
            elif kind in ("sub_resource", "node", "resource"):
                block = blocks.setdefault((kind, attrs.get("id") if kind == "sub_resource" else attrs.get("name"),
                                           attrs.get("parent")), [None, {}])
            continue
        prop = PROP_LINE.match(line) if block is not None else None
        if not prop:
            continue
        field, value = prop.groups()
        if field == "script":
            ref = EXT_REF.match(value)
            block[0] = scripts.get(ref.group(1), value) if ref else value
        elif field not in ENGINE_KEYS:
            block[1][field] = value
    return blocks


def scan_diff(worktree=False):
    """Return (added_nulls, vanished): added_nulls = [(path, field)] per `Field = null` a block gained;
    vanished = [(path, field, old_value)] per field gone from a block that still runs the same script. A block that is
    gone, or runs another script, has no field left to lose. A block under a new key that runs the script of one that is
    gone may be that one renamed, so what no such block sets counts as vanished."""
    added_nulls, vanished = [], []
    for path, old_lines, new_lines in changed_files(diff_lines(worktree)):
        old, new = read_blocks(old_lines), read_blocks(new_lines)
        for key, (_, fields) in new.items():
            before = old.get(key, (None, {}))[1]
            added_nulls += [(path, field) for field, value in fields.items()
                            if value == "null" and before.get(field) != "null"]
        for key, (script, fields) in old.items():
            heirs = [new[key]] if key in new else [block for other, block in new.items()
                                                   if other not in old and other[0] == key[0]]
            heirs = [kept for runs, kept in heirs if runs == script]
            if heirs:
                vanished += [(path, field, value) for field, value in fields.items()
                             if not any(field in kept for kept in heirs)]
    return added_nulls, vanished


def export_index():
    """name -> {"defaults": set(initializer text), "noinit": bool} over every tracked C# [Export]."""
    idx = {}
    # --recurse-submodules: the Jmodot framework .cs live in a submodule, which a
    # plain `ls-files` reports as one gitlink -- missing all of its Export decls.
    files = _git_run.run(["ls-files", "--recurse-submodules", "*.cs"], env=_GIT_ENV).text.splitlines()
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                text = fh.read()
        except OSError:
            continue
        if "[Export" not in text:
            continue
        for rx in (CS_PROP, CS_FIELD):
            for name, default in rx.findall(text):
                idx.setdefault(name, {"defaults": set(), "noinit": False})["defaults"].add(default.strip())
        for name in CS_NOINIT.findall(text):
            idx.setdefault(name, {"defaults": set(), "noinit": False})["noinit"] = True
    return idx


def meaningful_export_names(idx=None):
    """Set of C# [Export] names whose declared default is meaningful."""
    idx = idx if idx is not None else export_index()
    return {n for n, e in idx.items() if any(is_meaningful(d) for d in e["defaults"])}


def classify_vanished(vanished, idx):
    """Split vanished lines into (lost, unverified). BENIGN when the removed value equals ANY
    class's C# default for that name (type-zero for a no-initializer Export); LOST when
    comparable and different from every default; UNVERIFIED otherwise. Names that are not
    an [Export] anywhere (renamed/removed in C#) are skipped."""
    lost, unverified = [], []
    for path, field, value in vanished:
        entry = idx.get(field)
        if entry is None:
            continue
        got = canon_tres(value)
        defaults = {canon_cs(d) for d in entry["defaults"]}
        if entry["noinit"]:
            defaults |= {0.0, "false", NULL, EMPTY, ""}
        if got is not UNKNOWN and got in defaults:
            continue
        if got is UNKNOWN or UNKNOWN in defaults:
            unverified.append((path, field, value))
            continue
        lost.append((path, field, value, sorted(str(d) for d in defaults)))
    return lost, unverified


def find_strips(worktree=False):
    """Return (null_strips, lost, unverified)."""
    added_nulls, vanished = scan_diff(worktree)
    if not added_nulls and not vanished:
        return [], [], []
    idx = export_index()
    dangerous = meaningful_export_names(idx)
    null_strips = [(p, f) for (p, f) in added_nulls if f in dangerous]
    lost, unverified = classify_vanished(vanished, idx)
    return null_strips, lost, unverified


SCRATCH_DIR = Path(__file__).resolve().parents[1] / "scratch"


def scratch_list():
    """The whole-list file for this process, so no two runs share one."""
    return str(Path(SCRATCH_DIR) / ("tres_nullstrip_findings.pid%d.txt" % os.getpid()))


NULL_INSTRUCTION = (
    "Each of these Exports has a MEANINGFUL C# default (non-null/zero/false) that "
    "`= null` throws away -- the scene loads the type-zero / empty value instead "
    "(rules/godot_files.md). Set the explicit intended "
    "value (e.g. `MaxSlots = 24`, `ArtFacesRight = true`) -- do NOT delete the line, "
    "the editor re-strips it. If the field was genuinely made nullable (C# default "
    "now null), set HARNESS_ALLOW_TRES_NULLSTRIP=1."
)
LOST_INSTRUCTION = (
    "Re-add the line with its authored value (the editor keeps non-default values). "
    "If the C# default was deliberately changed to this value, set HARNESS_ALLOW_TRES_NULLSTRIP=1."
)


def report_parts(null_strips, lost, unverified):
    """`(lead, rows)` of the report, the verdict and instruction lines apart from the finding rows."""
    leads, rows = [], []
    if null_strips:
        leads.append(
            "[tres-nullstrip-guard] Suspected value-type Export null-strip "
            f"({len(null_strips)} line(s)):\n" + NULL_INSTRUCTION + "\n"
        )
        rows += [f"  {path}: {field} = null" for path, field in null_strips]
    if lost:
        leads.append(
            f"[tres-nullstrip-guard] Export VALUE LOST ({len(lost)} line(s)) -- the removed "
            "value differs from every C# default for that Export: data loss, NOT the 4.7.1 "
            "saver omitting a default-valued property:\n" + LOST_INSTRUCTION + "\n"
        )
        rows += [f"  {path}: -{field} = {value}   (C# default(s): {', '.join(defaults)})"
                 for path, field, value, defaults in lost]
    if unverified:
        leads.append(
            f"[tres-nullstrip-guard] {len(unverified)} vanished line(s) could not be compared to a "
            "C# default (enum / struct / expression initializer) -- verify by hand:\n"
        )
        rows += [f"  {path}: -{field} = {value}" for path, field, value in unverified]
    return "".join(leads), rows


def report(null_strips, lost, unverified):
    """The report on stderr, for the human or Bash call that reads it."""
    lead, rows = report_parts(null_strips, lost, unverified)
    if lead:
        sys.stderr.write(bounded_report(lead, rows, scratch_list()))


def standalone(worktree=False):
    if os.environ.get("HARNESS_ALLOW_TRES_NULLSTRIP"):
        return 0
    null_strips, lost, unverified = find_strips(worktree)
    if not null_strips and not lost and not unverified:
        return 0
    report(null_strips, lost, unverified)
    if worktree:
        return 0          # advisory scan of uncommitted authoring -- never blocks a session
    return 1 if (null_strips or lost) else 0


def judge(cwd, git_env=None):
    """Why the commit of the index `git_env` names loses an Export value, or None. A line it could not compare to a C#
    default goes to stderr and refuses nothing. Reads the repository of the process's folder, which is `cwd`."""
    if os.environ.get("HARNESS_ALLOW_TRES_NULLSTRIP"):
        return None
    global _GIT_ENV
    _GIT_ENV = git_environ(git_env)
    null_strips, lost, unverified = find_strips()
    if not null_strips and not lost:
        report([], [], unverified)
        return None
    parts = []
    if null_strips:
        parts.append(f"{len(null_strips)} staged scene line(s) null-strip a value-type Export "
                     "with a meaningful C# default (loads type-zero, not the default -> silent "
                     "behavior break with a green build)")
    if lost:
        parts.append(f"{len(lost)} staged scene line(s) remove an Export whose value differs from "
                     "its C# default (authored value lost -- not a 4.7.1 default omission)")
    reason = ("Blocked (rules/godot_files.md): " + "; ".join(parts) +
              ". Set the explicit value, or set HARNESS_ALLOW_TRES_NULLSTRIP=1 if the C# default "
              "genuinely changed.")
    lead, rows = report_parts(null_strips, lost, unverified)
    return bounded_report(reason + "\n" + lead, rows, scratch_list())


def main():
    repo = repo_arg(sys.argv)
    if repo:
        os.chdir(repo)
    return standalone(worktree="--worktree" in sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
