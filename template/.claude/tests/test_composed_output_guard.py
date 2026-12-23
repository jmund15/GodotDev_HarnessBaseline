"""Proof for hooks/composed_output_guard.py: a Write/Edit on a composed file is denied with the
input to edit instead, because `baseline_sync.py compose` regenerates the file and silently
drops a direct edit (settings.json, 2026-09-22). Inputs and ordinary files pass.

    python3 .claude/tests/test_composed_output_guard.py
"""
import json
import os
import subprocess
import sys

HOOKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
sys.path.insert(0, HOOKS)
import composed_output_guard as guard  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(HOOKS))
FAILURES = []


def edit(rel, tool="Edit"):
    path = os.path.join(ROOT, *rel.split("/"))
    tool_input = {"file_path": path, "old_string": "a", "new_string": "b"} if tool == "Edit" \
        else {"file_path": path, "content": "{}"}
    return {"tool_name": tool, "tool_input": tool_input, "session_id": "composed-proof"}


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s :: %s" % (label, str(detail)[:300]))


for rel, tool, home in (
    (".claude/settings.json", "Edit", "rules/harness_tooling.md"),
    (".claude/settings.json", "Write", "rules/harness_tooling.md"),
    (".claude/reference/memory_domains.md", "Edit", "reference/memory_domains.base.md header"),
):
    got = guard.process(edit(rel, tool)) or {}
    block = got.get("block", "")
    check("%s %s is blocked" % (tool, rel), "block" in got, got)
    check("%s %s block names an input and compose" % (tool, rel),
          "compose" in block and ".base." in block, got)
    check("%s %s block cites its home and names the next step" % (tool, rel),
          home in block and "then run `python3 .claude/tools/baseline_sync.py compose`" in block, got)

settings_block = (guard.process(edit(".claude/settings.json")) or {}).get("block", "")
installed_settings = sorted(n for n in os.listdir(os.path.join(ROOT, ".claude"))
                            if n.startswith("settings.") and n.endswith(".json")
                            and n not in ("settings.json", "settings.local.json"))
check("the settings.json block names every installed settings input, layer overlays included",
      "settings.base.json" in installed_settings and "settings.project.json" in installed_settings
      and all(name in settings_block for name in installed_settings),
      (installed_settings, settings_block))
check("the memory_domains.md block does not name settings files",
      "settings." not in (guard.process(edit(".claude/reference/memory_domains.md")) or {}).get("block", ""))

for rel in (".claude/settings.project.json", ".claude/settings.base.json", ".claude/settings.local.json",
            *(".claude/" + n for n in installed_settings),
            ".claude/reference/memory_domains.base.md", ".claude/hooks/x.py"):
    check("Edit %s passes" % rel, not guard.process(edit(rel)), rel)
check("a worktree's composed settings.json is blocked too",
      "block" in (guard.process(edit(".claude/worktrees/wt/.claude/settings.json")) or {}))
check("a Bash payload is ignored", not guard.process({"tool_name": "Bash", "tool_input": {"command": "x"}}))
check("the cheap name prefilter lists exactly the composed files baseline_sync owns",
      guard.COMPOSED_NAMES == {os.path.basename(k) for k in guard._composed_inputs()},
      getattr(guard, "COMPOSED_NAMES", None))

dispatcher = os.path.join(HOOKS, "pre_edit_dispatch.py")
for rel, tool, home in (
    (".claude/settings.json", "Edit", "rules/harness_tooling.md"),
    (".claude/settings.json", "Write", "rules/harness_tooling.md"),
    (".claude/reference/memory_domains.md", "Edit", "reference/memory_domains.base.md header"),
):
    r = subprocess.run([sys.executable, dispatcher], input=json.dumps(edit(rel, tool)),
                       capture_output=True, text=True)
    check("the live dispatcher blocks %s %s on stderr with cite and next step" % (tool, rel),
          r.returncode == 2 and home in r.stderr
          and "then run `python3 .claude/tools/baseline_sync.py compose`" in r.stderr
          and not r.stdout, r.stderr or r.stdout)

import tempfile  # noqa: E402


def ed(path, new, tool="Edit"):
    ti = {"file_path": path, "old_string": "a", "new_string": "x"} if tool == "Edit" else {"file_path": path, "content": new}
    return {"tool_name": tool, "tool_input": ti, "session_id": "composed-proof"}


# The user-level ~/.claude/settings.json is not the project's composed file: compose never writes it, so a
# block there names a rule the user was not breaking (2026-10-10). The project's own file stays blocked.
with tempfile.TemporaryDirectory() as home:
    saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
    os.environ["HOME"] = os.environ["USERPROFILE"] = home
    try:
        user_settings = os.path.join(home, ".claude", "settings.json")
        check("Edit of the user-level ~/.claude/settings.json passes",
              not guard.process(ed(user_settings, "a")), guard.process(ed(user_settings, "a")))
        check("Write of the user-level ~/.claude/settings.json passes",
              not guard.process(ed(user_settings, "{}", "Write")))
        check("the project's own settings.json is still blocked while HOME differs",
              "block" in (guard.process(edit(".claude/settings.json")) or {}))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

# The guard judges the checkout the path is in: a checkout with no composer (harness v2, hand-owned
# settings.json) has nothing to overwrite a direct edit, so a write there is justified work.
with tempfile.TemporaryDirectory() as raw:
    def planted(name, composer):
        co = os.path.join(raw, name)
        os.makedirs(os.path.join(co, ".claude", "tools"))
        if composer is not None:
            open(os.path.join(co, ".claude", "tools", "baseline_sync.py"), "w", newline="\n").write(composer)
        subprocess.run(["git", "init", "-q"], cwd=co, check=True, capture_output=True)
        return co
    lists = 'WATCH_COMPOSED_INPUTS = {".claude/settings.json": [], ".claude/reference/memory_domains.md": []}\n'
    bare = planted("v2", None)
    composing = planted("v1", lists)
    unlisting = planted("other", "X = 1\n")
    single_quoted = planted("single", "WATCH_COMPOSED_INPUTS = {'.claude/settings.json': []}\n")
    other_constant = planted("constant", 'SETTINGS_RELPATH = ".claude/settings.json"\nWATCH_COMPOSED_INPUTS = {}\n')
    for tool in ("Write", "Edit"):
        for rel in ("settings.json", "reference/memory_domains.md"):
            check("%s %s in a checkout with no composer passes" % (tool, rel),
                  not guard.process(ed(os.path.join(bare, ".claude", *rel.split("/")), "{}", tool)))
            check("%s %s in a checkout whose composer lists it is blocked" % (tool, rel),
                  "block" in (guard.process(ed(os.path.join(composing, ".claude", *rel.split("/")), "{}", tool)) or {}))
    check("settings.json in a checkout whose composer does not list it passes",
          not guard.process(ed(os.path.join(unlisting, ".claude", "settings.json"), "a")))
    check("a composer that spells its keys with single quotes still blocks",
          "block" in (guard.process(ed(os.path.join(single_quoted, ".claude", "settings.json"), "a")) or {}))
    check("a composer that names the file only in another constant does not block",
          not guard.process(ed(os.path.join(other_constant, ".claude", "settings.json"), "a")))
    os.makedirs(os.path.join(composing, ".claude", ".claude", "scratch"), exist_ok=True)
    check("a stray .claude/.claude/ does not stand in for the checkout",
          "block" in (guard.process(ed(os.path.join(composing, ".claude", "settings.json"), "a")) or {}))
    # A relative `.claude/...` write from a drifted cwd (a job run in `.claude/worktrees/`) leaves a `.claude/`
    # that holds only records: it is no checkout, so the walk goes on to the composer the checkout holds.
    os.makedirs(os.path.join(composing, ".claude", "worktrees", ".claude", "scratch", "x"))
    check("a stray .claude/scratch/x between a worktree path and its checkout does not stand in for it",
          "block" in (guard.process(ed(os.path.join(composing, ".claude", "worktrees", "wt", ".claude", "settings.json"), "a")) or {}))
    # The walk ends at the checkout's `.git`: a checkout with no composer is not judged by one above it.
    inner = os.path.join(composing, "inner")
    os.makedirs(os.path.join(inner, ".git"))
    os.makedirs(os.path.join(inner, ".claude", "scratch", "x"))
    check("a checkout with no composer passes though a directory above it holds one",
          not guard.process(ed(os.path.join(inner, ".claude", "settings.json"), "a")))
    # A stray `.claude/.claude/` holding a composer still is not the checkout: the checkout's own composer decides.
    os.makedirs(os.path.join(composing, ".claude", ".claude", "tools"), exist_ok=True)
    open(os.path.join(composing, ".claude", ".claude", "tools", "baseline_sync.py"), "w", newline="\n").write(
        "WATCH_COMPOSED_INPUTS = {}\n")
    check("a stray .claude/.claude/ composer does not stand in for the checkout",
          "block" in (guard.process(ed(os.path.join(composing, ".claude", "settings.json"), "a")) or {}))

    # A nested harness root the repository tracks (`template/`) is its own root: its composer governs its composed
    # file, and an outer composer does not govern a path in a nested root that holds no composer.
    def tracked(name, outer, nested_composer):
        top = os.path.join(raw, name)
        os.makedirs(os.path.join(top, ".claude", "tools"))
        open(os.path.join(top, ".claude", "tools", "baseline_sync.py"), "w", newline="\n").write(outer)
        for rel in ("template/.claude/rules/a.md", "plain/.claude/rules/a.md"):
            path = os.path.join(top, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w", newline="\n").write("a\n")
        if nested_composer is not None:
            os.makedirs(os.path.join(top, "template", ".claude", "tools"))
            open(os.path.join(top, "template", ".claude", "tools", "baseline_sync.py"), "w", newline="\n").write(
                nested_composer)
        subprocess.run(["git", "init", "-q"], cwd=top, check=True, capture_output=True)
        subprocess.run(["git", "add", "template/.claude/rules/a.md", "plain/.claude/rules/a.md"], cwd=top,
                       check=True, capture_output=True)
        return top
    nested = tracked("nested", "WATCH_COMPOSED_INPUTS = {}\n",
                     'WATCH_COMPOSED_INPUTS = {".claude/settings.json": []}\n')
    check("a nested harness root's own composer governs its composed file",
          "block" in (guard.process(ed(os.path.join(nested, "template", ".claude", "settings.json"), "a")) or {}))
    outer = tracked("outer", 'WATCH_COMPOSED_INPUTS = {".claude/settings.json": []}\n', None)
    check("an outer composer does not govern a nested harness root with no composer",
          not guard.process(ed(os.path.join(outer, "plain", ".claude", "settings.json"), "a")))

print("\n%d failure(s)" % len(FAILURES) if FAILURES else "\nall ok")
for f in FAILURES:
    print("  " + f)
sys.exit(1 if FAILURES else 0)
