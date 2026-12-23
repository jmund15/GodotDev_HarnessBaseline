#!/usr/bin/env python3
"""Guard against Godot editor-resave stripping script bindings from custom-Resource .tres.

A stale-class-registry editor resave silently drops the `[ext_resource type="Script"]`
+ `script = ExtResource(...)` binding from a custom-Resource .tres. The resource then
loads as a bare Godot.Resource, and any cast to its C# type throws InvalidCastException
-- with a green build and no warning. This bit one project's config .tres
TWICE: a fix, then a re-strip across 22 files (only 4 tests
cast-and-caught it; the damage was far wider). See
rules/godot_files.md.

Detection: a strip is a SECTION that keeps its `[sub_resource ...]` / `[resource]` header and loses its
`script = ExtResource(...)` line (the editor writes `resource_local_to_scene = ""` in its place, often
dropping the `ext_resource` too). A binding that leaves a file because its whole section left is not a strip:
a sub-resource extracted to its own file, moved to another file, or deleted. The guard pairs each removed
script line with its section by header, so a resave that renames every `ext_resource` id, or that adds an
unrelated binding beside the strip, is still caught. A scripted section whose id vanished is a rename (a strip)
when the file gained a scriptless section of the same type, and a move or deletion otherwise. A removed line the
guard cannot attribute to a section falls back to the file's net count of removed over added bindings, so an
unreadable case stays a loss. Diff-scoped -- already-committed state isn't re-flagged; this catches the *next*
strip at commit time.

Residual gap: an editor resave that drops a whole scripted section together with the property that held it
(the fresh-worktree first-open variant in rules/godot_files.md) reads as a deletion.

Modes:
    tres_script_strip_guard.py              # scan staged (git diff --cached); exit 1 on strip
    tres_script_strip_guard.py --range A..B # scan a commit range (CI / PR review); exit 1 on strip
    judge(cwd, git_env)                     # git's commit-msg hook (`pre_bash_dispatch.COMMIT_JUDGES`)
    tres_script_strip_guard.py --worktree   # scan working tree vs HEAD; report, exit 0
    tres_script_strip_guard.py --worktree --repair-inplace  # restore stripped bindings IN PLACE
                                             # from HEAD (keeps the editor's normalization -- the
                                             # fixed-point repair; a git-restore re-plants old-format
                                             # and re-arms the dirty-flag bomb)
    ... --worktree --repair-inplace --run-target  # PreToolUse on a game run: the same on the call's
                                             # `projectPath`, reported as additionalContext
    tres_script_strip_guard.py --editor-check  # warn when a Godot editor runs on an assembly newer
                                             # than its boot (the preventable bind-failure window)

Owner escape hatch, which no deny offers (a deleted or moved section needs none): set
HARNESS_ALLOW_TRES_SCRIPT_REMOVAL=1 in the environment. The guard cannot tell who set it.
"""
import contextlib
import io
import json
import os
import re
import subprocess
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

def tree_write_blockers():
    """Live gate/suite runs this repair would void. Fails OPEN: an unreadable registry must
    not stop the repair, because the corruption it fixes breaks resource loads outright.
    Canonical rule and evidence: `activity_registry.tree_write_blockers`."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import activity_registry

        args = ["rev-parse", "--show-toplevel"]
        repo = _git_run.run(args).check(args).text.strip()
        return activity_registry.tree_write_blockers(repo)
    except Exception:
        return []


REMOVED = re.compile(r"^-\s*script = ExtResource\(")
ADDED = re.compile(r"^\+\s*script = ExtResource\(")
SCRIPT_LINE = re.compile(r"^\s*script = ExtResource\(")
SECTION = re.compile(r"^\[(gd_resource|gd_scene|ext_resource|sub_resource|resource|node|connection|editable)\b.*\]\s*$")
SECTION_TYPE = re.compile(r'\btype="([^"]*)"')
# Sections that carry a script binding of their own: a scriptless one of the same type is where a strip lands.
BOUND_KINDS = ("sub_resource", "resource", "node")
FILE_HDR = re.compile(r'^\+\+\+ (?:b/(.*?)|"b/(.*)"|/dev/null)\t?$')
# Context lines for the second read: every line of the file, so a removed binding finds its section.
WHOLE_FILE = 1000000

# The git environment naming the index under judgment, set by `judge`. None inherits.
_GIT_ENV = None


def diff_lines(range_arg, worktree=False, context=0):
    cmd = ["git", "diff", "-U%d" % context, "--no-color"]
    if worktree:
        cmd += ["HEAD"]
    elif range_arg:
        cmd += [range_arg]
    else:
        cmd += ["--cached"]
    cmd += ["--", "*.tres"]
    # quotepath off: a non-ASCII path stays readable, so a finding names a path the repair can open.
    return _git_run.run(cmd[1:], env=_GIT_ENV, prefix=("-c", "core.quotepath=off")).text.splitlines()


class FileDiff:
    """One changed .tres: the lines of each side the diff shows, and its script-line counts."""

    def __init__(self):
        self.old, self.new, self.removed, self.added = [], [], 0, 0


def file_diffs(lines):
    """{path: FileDiff} for every non-deleted file in a `git diff` text.

    `+++ /dev/null` is a DELETED file (group 1 None): its script binding goes away with the file, which is a
    deletion and not an editor strip. Clearing `current` is what stops those removals being charged to the
    PREVIOUS file in the diff (measured 2026-08-13: a deleted .tres reported a phantom strip in its
    alphabetical neighbour). A content line always starts with a space, `+` or `-`, so `diff --git` and `@@`
    only ever open a header or a hunk."""
    files, current, in_hunk = {}, None, False
    for line in lines:
        if line.startswith("diff --git "):
            current, in_hunk = None, False
            continue
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            hdr = FILE_HDR.match(line)
            if hdr:
                current = hdr.group(1) or hdr.group(2)
                if current is not None:
                    files.setdefault(current, FileDiff())
            continue
        if current is None or line.startswith("\\"):
            continue
        diff, side = files[current], line[:1]
        if side != "+":
            diff.old.append(line[1:])
        if side != "-":
            diff.new.append(line[1:])
        if REMOVED.match(line):
            diff.removed += 1
        elif ADDED.match(line):
            diff.added += 1
    return files


def sections(lines):
    """([(header, kind, type, scripted)], stray) for a .tres' lines: `stray` counts script lines above every header."""
    found, stray = [], 0
    for line in lines:
        head = SECTION.match(line)
        if head:
            typed = SECTION_TYPE.search(line)
            found.append([line.rstrip(), head.group(1), typed.group(1) if typed else "", False])
        elif SCRIPT_LINE.match(line):
            if found:
                found[-1][3] = True
            else:
                stray += 1
    return found, stray


def stripped_sections(diff):
    """The headers of sections the change left in the file but stripped of `script`, or None when the removed
    lines cannot be tied to sections."""
    before, stray = sections(diff.old)
    if stray:
        return None
    after, _ = sections(diff.new)
    unmatched = {}
    for sec in after:
        unmatched.setdefault(sec[0], []).append(sec)
    kept, gone = [], []
    for sec in before:
        slot = unmatched.get(sec[0])
        if slot:
            kept.append((sec, slot.pop(0)))
        else:
            gone.append(sec)
    stripped = [old[0] for old, new in kept if old[3] and not new[3]]
    appeared = [sec for slot in unmatched.values() for sec in slot
                if sec[1] in BOUND_KINDS and not sec[3]]
    for sec in gone:
        if not sec[3]:
            continue
        twin = next((new for new in appeared if (new[1], new[2]) == (sec[1], sec[2])), None)
        if twin is not None:
            appeared.remove(twin)
            stripped.append(sec[0])
    return stripped


def find_strips(range_arg, worktree=False):
    """Return [(path, removed, added, sections)] for files that lost a script binding.

    `sections` names the headers that kept their place and lost `script`; it is empty for a file whose
    removed lines could not be attributed, which keeps the net count of removed over added lines."""
    changed = file_diffs(diff_lines(range_arg, worktree))
    suspects = {path: diff for path, diff in changed.items() if diff.removed}
    if not suspects:
        return []
    whole = file_diffs(diff_lines(range_arg, worktree, WHOLE_FILE))
    findings = []
    for path, diff in suspects.items():
        stripped = stripped_sections(whole[path]) if path in whole else None
        if stripped is None:
            if diff.removed > diff.added:
                findings.append((path, diff.removed, diff.added, ()))
        elif stripped:
            findings.append((path, len(stripped), diff.added, tuple(stripped)))
    return findings


SCRATCH_DIR = Path(__file__).resolve().parents[1] / "scratch"


def scratch_list():
    """The whole-list file for this process, so no two runs share one."""
    return str(Path(SCRATCH_DIR) / ("tres_script_strip_findings.pid%d.txt" % os.getpid()))


INSTRUCTION = (
    "A custom-Resource .tres section that keeps its place but loses its `script = ExtResource(...)` line "
    "loads as a bare Godot.Resource -> casts to its C# type throw at runtime with a green build (the "
    "stale-registry editor-resave strip; rules/godot_files.md). "
    "Restore the binding with `tres_script_strip_guard.py --worktree --repair-inplace` "
    "(by hand where the file has no `resource_local_to_scene = \"\"` marker), then stage the file again."
)


def finding_row(path, removed, added, sections=()):
    if not sections:
        return f"  {path}: script bindings removed={removed} added={added}"
    shown = "; ".join(sections[:3]) + (f"; +{len(sections) - 3} more" if len(sections) > 3 else "")
    return f"  {path}: {removed} section(s) lost `script`: {shown}"


def report_parts(findings):
    """`(lead, rows)` of the report, the verdict and instruction lines apart from the finding rows."""
    lead = (
        "[tres-script-strip-guard] Suspected editor-resave script-binding strip "
        f"({len(findings)} file(s)):\n" + INSTRUCTION + "\n"
    )
    return lead, [finding_row(*row) for row in findings]


def report(findings):
    """The CLI report, for the human or Bash call that reads stderr."""
    lead, rows = report_parts(findings)
    sys.stderr.write(bounded_report(lead, rows, scratch_list()))


def standalone(range_arg):
    if os.environ.get("HARNESS_ALLOW_TRES_SCRIPT_REMOVAL"):
        return 0
    findings = find_strips(range_arg)
    if not findings:
        return 0
    report(findings)
    return 1


def judge(cwd, git_env=None):
    """Why the commit of the index `git_env` names loses a script binding, or None. Reads the repository of the
    process's folder, which is `cwd`."""
    if os.environ.get("HARNESS_ALLOW_TRES_SCRIPT_REMOVAL"):
        return None
    global _GIT_ENV
    _GIT_ENV = git_environ(git_env)
    findings = find_strips(None)
    if not findings:
        return None
    reason = (
        f"Blocked (rules/godot_files.md): {len(findings)} staged .tres kept a section but lost its "
        "`script = ExtResource(...)` binding (editor-resave script strip -> bare-Resource load / "
        "InvalidCastException). Restore the binding and stage the file again."
    )
    lead, rows = report_parts(findings)
    return bounded_report(reason + "\n" + lead, rows, scratch_list())


def worktree_scan(repair=False):
    """SessionStart surface: report (stdout -> session context) any working-tree strip.

    Always exits 0 -- a SessionStart hook must inform, not block.
    """
    findings = find_strips(None, worktree=True)
    if not findings:
        return 0
    header = (
        f"[tres-script-strip-guard] WORKING-TREE script-binding strip detected in "
        f"{len(findings)} file(s) -- the editor-resave corruption is present RIGHT NOW:\n"
    )
    rows = [finding_row(*row) for row in findings]
    if repair:
        blockers = tree_write_blockers()
        if blockers:
            who = ", ".join(
                f"{b.get('kind')} '{b.get('label', '?')}' (pid {b.get('pid')})" for b in blockers[:3]
            )
            lead = header + (
                f"[tres-script-strip-guard] Repair DEFERRED — {who} is live on this checkout and "
                "digests the tree mid-run; writing now would void that run with no test signal. "
                "The strip above is still present. Re-run after the run finishes:\n"
                "  python .claude/hooks/tres_script_strip_guard.py --worktree --repair-inplace\n"
            )
            sys.stdout.write(bounded_report(lead, rows, scratch_list()))
            return 0
        results, whole = repair_inplace(findings)
        lead = header + f"[tres-script-strip-guard] Repaired {whole} of {len(findings)} file(s) in place.\n"
        sys.stdout.write(bounded_report(lead, rows + results, scratch_list()))
    else:
        lead = header + (
            "Fix now: verify each diff is a strip (not an intentional removal), then "
            "`tres_script_strip_guard.py --worktree --repair-inplace` (keeps the editor's "
            "normalization, re-adds bindings from HEAD). See rules/godot_files.md.\n"
        )
        sys.stdout.write(bounded_report(lead, rows, scratch_list()))
    return 0


def run_target():
    """Repair the project folder a game run names, not the session's checkout, and tell the agent."""
    try:
        os.chdir((json.load(sys.stdin).get("tool_input") or {})["projectPath"])
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return 0
    report = io.StringIO()
    with contextlib.redirect_stdout(report):
        worktree_scan(repair=True)
    if report.getvalue():
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "additionalContext": report.getvalue()}}))
    return 0


def editor_boot_check():
    """Prevention signal: warn when a Godot editor runs on an assembly newer than its boot.

    The editor-resave strip needs a script-bind-failure window; the preventable one is an
    editor booted BEFORE the current assembly build -- its cached resources fail restoration
    on the next rebuild/play cycle, and the next save writes them stripped. Inform-only.
    """
    import datetime

    root = Path(__file__).resolve().parents[2]
    project = next(iter(sorted(root.glob("*.csproj"))), None)
    if project is None:
        return 0
    dll = root / ".godot" / "mono" / "temp" / "bin" / "Debug" / (project.stem + ".dll")
    if not dll.exists():
        return 0
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process | Where-Object { $_.ProcessName -like 'Godot*' } | Select-Object -First 1 "
             "| ForEach-Object { $_.StartTime.ToFileTime() }"],
            capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
        ).stdout.strip()
    except Exception:
        return 0
    if not out:
        return 0  # no editor running
    try:
        started = int(out) / 10_000_000 - 11644473600  # a FILETIME (UTC, 100 ns since 1601) as epoch seconds
    except ValueError:
        return 0
    try:
        built = dll.stat().st_mtime
    except OSError:
        return 0
    if started < built:
        editor_start = datetime.datetime.fromtimestamp(started)
        dll_mtime = datetime.datetime.fromtimestamp(built)
        print(
            f"[tres-script-strip-guard] EDITOR BOOTED BEFORE THE CURRENT ASSEMBLY BUILD "
            f"(editor {editor_start:%H:%M} vs {dll.name} {dll_mtime:%H:%M}). "
            "Restart the editor so its cached resources bind against the current DLL; an "
            "editor-resave across the stale assembly strips .tres script bindings "
            "(rules/godot_files.md)."
        )
    return 0


MARKER = 'resource_local_to_scene = ""'
BINDING = re.compile(r'^script = ExtResource\("([^"]+)"\)', re.M)


def _spans(text):
    """Where each sub-resource (by its id) and the file's own `[resource]` starts and ends."""
    heads = list(re.finditer(SECTION.pattern, text, re.M))
    spans = {}
    for head, after in zip(heads, heads[1:] + [None]):
        if head.group(1) in ("sub_resource", "resource"):
            found = re.search(r'\bid="([^"]+)"', head.group(0))
            spans[found.group(1) if found else "resource"] = (head.start(), after.start() if after else len(text))
    return spans


def _script_row(text, ref_id):
    return re.search(r'^\[ext_resource[^\n]*\bid="' + re.escape(ref_id) + r'"[^\n]*\]', text, re.M)


def _rebind(text, head, name):
    """`text` with section `name` bound to its script at HEAD, and None or why it could not be."""
    binding = BINDING.search(head, *_spans(head).get(name, (0, 0)))
    row = binding and _script_row(head, binding.group(1))
    if not row:
        return text, f"HEAD binds no script to {name}"
    ref_id, path = binding.group(1), re.search(r'path="([^"]+)"', row.group(0)).group(1)
    present = re.search(r'^\[ext_resource[^\n]*path="' + re.escape(path) + r'"[^\n]*\]', text, re.M)
    if present:
        ref_id = re.search(r'\bid="([^"]+)"', present.group(0)).group(1)
    elif _script_row(text, ref_id):
        return text, f"another ext_resource now holds id {ref_id}"
    else:
        after = list(re.finditer(SECTION.pattern, text, re.M))[1]
        gap = "\n" if after.group(1) == "ext_resource" else "\n\n"
        text = text[:after.start()] + row.group(0) + gap + text[after.start():]
    start, end = _spans(text)[name]
    return text[:start] + text[start:end].replace(MARKER, f'script = ExtResource("{ref_id}")', 1) + text[end:], None


def repair_inplace(findings):
    """Restore stripped bindings IN PLACE from HEAD, keeping the worktree's editor normalization. Returns the report
    rows and how many files came back whole.

    A git-checkout revert re-plants OLD-FORMAT files (missing ext_resource uids) -> the dirty-flag
    bomb (gotcha rule 4): the editor re-marks them for uid backfill, the next save rewrites them,
    and the strip recurs at the next bind-failure window. In-place keeps the editor's
    serialization and re-adds only the lost script binding, making the file a fixed point.
    """
    results, whole = [], 0
    for path, *_ in findings:
        text = Path(path).read_text(encoding="utf-8")
        head = _git_run.run(["show", f"HEAD:{path}"]).text
        stripped = [name for name, (start, end) in _spans(text).items() if MARKER in text[start:end]]
        failed = [] if stripped else ["no strip marker"]
        for name in stripped:
            text, why = _rebind(text, head, name)
            failed += [why] if why else []
        Path(path).write_text(text, encoding="utf-8", newline="\n")
        whole += not failed
        results.append(f"  {path}: " + ("; ".join(failed) + " -- manual repair" if failed else "bindings restored"))
    return results, whole


def main():
    repo = repo_arg(sys.argv)
    if repo:
        os.chdir(repo)
    args = sys.argv[1:]
    if "--run-target" in args:
        return run_target()
    if "--editor-check" in args:
        editor_boot_check()
        if "--worktree" not in args:
            return 0
    if "--worktree" in args:
        return worktree_scan(repair="--repair-inplace" in args)
    range_arg = args[1] if len(args) > 1 and args[0] == "--range" else None
    return standalone(range_arg)


if __name__ == "__main__":
    sys.exit(main())
