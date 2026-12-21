#!/usr/bin/env python3
"""
Hook: Bash|PowerShell call that changed a governed harness file while `instruction_quality` is not in context gets a
post-call advisory naming each changed file.

Rule home: `CLAUDE.core.md` §9 Writing (agent-facing harness text is written with `instruction_quality` loaded). The
Write|Edit route enforces the load (`harness_edit_skill_reminder.py`). `harness_shell_write_guard.py` denies a shell
write whose target is a literal path it reads from the command text. A path holding a shell expansion (`$`, a
backtick) or computed at run time (a script that takes the harness root as an argument and joins the target) is not
readable there, so this check decides on what the call changed. Observation, not command shape: the same fact catches
every way a call writes.

Two halves, one per event, tied by the call's `tool_use_id`:
- `before` (PreToolUse, a member of `pre_bash_dispatch`, after the text guard): while the skill is not in context,
  records the (mtime, size) of every governed `.md` under the call's harness root (`is_harness_file`'s allow-list).
  While the skill is loaded it records nothing, so a loaded session pays one state read per call.
- `process` (PostToolUse, a member of `post_edit_dispatch`'s chain): takes the record, re-reads the same files, and
  advises on each one that is new or whose stat differs, unless
  1. the file now equals HEAD (`git diff HEAD`, and `ls-files --others` for an untracked file): a checkout, merge,
     pull or commit the call ran put it there, and that authors nothing;
  2. a peer's Write|Edit gate passed it at or after this call began (`note_gated_edit`, written by
     `harness_edit_skill_reminder` before the write): that peer had the skill loaded and another session's edit in
     this call's window is not this call's write.
  A skill loaded between the two halves also ends the check. Silent otherwise; it never blocks (the write has
  happened and is reversible).

The advisory is `additionalContext` on PostToolUse (`instruction_quality` §13) and names the load step, the class
references and the files' edit notes the Write|Edit route would have delivered.

False-alarm sources that remain, each bounded:
- A peer or tool that writes a governed file by shell inside the call's window, with its own skill loaded or not
  (the peer's own record is the Edit/Write gate only). Bound: the window is one call and the file must differ from
  HEAD; a peer's unloaded shell write is itself a violation this check would report.
- A tool that regenerates governed docs (a baseline pull, a catalog writer) called from a session with the skill
  not loaded. Bound: the file must differ from HEAD, so the advisory is the reminder to check a generated change
  once; it is never repeated for a file a later call does not change.
- `git stash pop` or a conflict-marked merge puts uncommitted content back: it differs from HEAD and reads as a change.
Missed on purpose: a write inside a background job that outlives its call (the PostToolUse fires at launch), and a
call that both writes and commits the file (it equals HEAD afterwards).

Window bounds: a snapshot older than `RECORD_TTL_S` (twice the Bash tool's foreground cap) is swept at the next
snapshot; a gate record older than that is pruned at the next record.

Class: process guard, advisory (never denies). Fail posture: a fault here reaches the dispatcher, which reports the lost
check and lets the call run.

Wired in: `pre_bash_dispatch.HOOKS` (`main()`, PreToolUse) and `post_edit_dispatch.CHAIN` (`process`, PostToolUse on
Write|Edit|Bash|PowerShell|Workflow).
"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _hook_state import (read_json_salvage, skill_in_context, state_dir, update_json_locked,  # noqa: E402
                         write_json_atomic)

SKILL = "instruction_quality"
TOOLS = ("Bash", "PowerShell")
# The Bash tool's foreground cap is 600 s; a snapshot or a gate record outlives its call by at most that.
RECORD_TTL_S = 1200
# A peer's gate pass is written just before its write, so a pass shortly before this call began still covers a write
# that landed after it.
GATE_MARGIN_S = 10
MAX_NAMED = 8


def _reminder():
    """The edit gate's module, imported where a snapshot, a verdict or an advisory needs its allow-list and notes. Like
    `_checkout_root` and `_claude_scope` below, it is imported late: a post event with no snapshot to compare (the
    skill loaded, which is most calls) returns before any of them loads, and each costs more than the check."""
    import harness_edit_skill_reminder
    return harness_edit_skill_reminder


def harness_tail(path):
    from _claude_scope import harness_tail as tail
    return tail(path)


def snapshot_dir():
    return os.path.join(state_dir(), "harness_shell_pre")


def gate_record_path():
    return os.path.join(state_dir(), "harness_gate_edits.json")


def _key(path):
    return os.path.normcase(os.path.abspath(path)).replace("\\", "/")


def note_gated_edit(path, now=None):
    """Record that a Write|Edit gate passed `path` at `now` (ns), and drop records older than `RECORD_TTL_S`. The
    gate calls this before the write happens, so a later call sees the pass before it sees the change."""
    now = time.time_ns() if now is None else now
    oldest = now - RECORD_TTL_S * 10**9

    def add(state):
        for stale in [k for k, v in state.items() if not isinstance(v, int) or v < oldest]:
            del state[stale]
        state[_key(path)] = now
    update_json_locked(gate_record_path(), add)


def _snapshot(root):
    """{path: [mtime_ns, size]} of every `.md` below `root`/.claude that `is_harness_file`'s allow-list can govern
    (its doctrine folders and root files); the predicate itself judges each path later."""
    reminder = _reminder()
    claude = os.path.join(root, ".claude")
    found = {}

    def walk(folder):
        try:
            entries = os.scandir(folder)
        except OSError:
            return
        with entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        walk(entry.path)
                    elif entry.name.lower().endswith(".md"):
                        stat = entry.stat(follow_symlinks=False)
                        found[entry.path.replace("\\", "/")] = [stat.st_mtime_ns, stat.st_size]
                except OSError:
                    continue  # the entry vanished between the listing and its stat

    for name in reminder.DOCTRINE_DIRS:
        walk(os.path.join(claude, name))
    try:
        for entry in os.scandir(claude):
            lowered = entry.name.lower()
            if entry.is_file() and lowered.endswith(".md") and (
                    lowered.startswith("claude") or lowered in reminder.DOCTRINE_ROOT_FILES):
                stat = entry.stat()
                found[entry.path.replace("\\", "/")] = [stat.st_mtime_ns, stat.st_size]
    except OSError:
        pass
    return found


def _record_path(payload):
    def part(value, default):
        return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or default))[:64]
    name = "%s-%s-%s.json" % (part((payload.get("session_id") or "")[:8], "none"), part(payload.get("agent_id"), "main"),
                              part(payload.get("tool_use_id"), "call"))
    return os.path.join(snapshot_dir(), name)


def _root(payload):
    """The harness root the call runs in when it holds this skill, else None: with no copy there is nothing to load."""
    from _checkout_root import call_root
    found = call_root(payload)
    root = str(found) if found is not None else os.environ.get("CLAUDE_PROJECT_DIR")
    if root and os.path.isfile(os.path.join(root, ".claude", "skills", SKILL, "SKILL.md")):
        return root
    return None


def _unloaded(payload, root):
    return not skill_in_context(payload.get("session_id") or "", SKILL, payload.get("agent_id") or "",
                                transcript_path=payload.get("transcript_path"), root=root)


def _sweep(folder):
    """Remove snapshots whose call never reached its post event (a later member denied it, the client stopped it)."""
    oldest = time.time() - RECORD_TTL_S
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        path = os.path.join(folder, name)
        try:
            if os.stat(path).st_mtime < oldest:
                os.remove(path)
        except OSError:
            continue


def before(payload):
    """Record the governed files' stat when this shell call starts without the skill in context."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in TOOLS:
        return
    root = _root(payload)
    if root is None or not _unloaded(payload, root):
        return
    folder = snapshot_dir()
    os.makedirs(folder, exist_ok=True)
    _sweep(folder)
    write_json_atomic(_record_path(payload), {"at": time.time_ns(), "root": root, "files": _snapshot(root)})


def _differing_from_head(root, paths):
    """The members of `paths` that differ from HEAD (a modified tracked file, an untracked one). Git's own answer is
    unknown on a failure, and an unknown keeps every path: it is not a healthy result."""
    import _git_run
    rel = {}
    for path in paths:
        rel[os.path.relpath(path, root).replace("\\", "/")] = path
    names = list(rel)
    try:
        diff = _git_run.run(["diff", "--name-only", "-z", "--relative", "HEAD", "--", *names], cwd=root, timeout=15,
                            optional_locks=False)
        if diff.returncode:
            return list(paths)
        differing = {n for n in diff.text.split("\0") if n}
        rest = [n for n in names if n not in differing]
        if rest:
            others = _git_run.run(["ls-files", "--others", "--exclude-standard", "-z", "--", *rest], cwd=root,
                                  timeout=15, optional_locks=False)
            if others.returncode:
                return list(paths)
            differing |= {n for n in others.text.split("\0") if n}
    except Exception:  # noqa: BLE001 - git missing or timed out
        return list(paths)
    return [rel[n] for n in names if n in differing]


def _note_lines(paths):
    """The edit notes (`reminder.EDIT_NOTES`, `OWNED_NOTES`) the Write|Edit route delivers for these paths, each once."""
    reminder = _reminder()
    lines = []
    for path in paths:
        tail = harness_tail(path)
        for key in (path.replace("\\", "/"), tail):
            if key in reminder.EDIT_NOTES:
                lines.append(reminder.EDIT_NOTES[key])
                break
            if key in reminder.OWNED_NOTES:
                lines.append(reminder._owned_texts(*reminder.OWNED_NOTES[key])[1])
                break
    return list(dict.fromkeys(lines))


def advisory(paths):
    named = ", ".join("`.claude/%s`" % harness_tail(p) for p in paths[:MAX_NAMED])
    if len(paths) > MAX_NAMED:
        named += " and %d more" % (len(paths) - MAX_NAMED)
    reminder = _reminder()
    notes = _note_lines(paths)
    return (f"A shell call changed harness text ({named}) while `{SKILL}` was not in context, so the Edit|Write gate "
            f"and the files' edit notes did not run (CLAUDE.core.md §9 Writing). {reminder.load_step(paths[0])}; "
            f"{reminder.read_class_files(paths[0])}; then check these edits against the sections you read and "
            "fix what they call for." + ("".join(" Edit note: %s" % note for note in notes)))


def process(payload):
    """PostToolUse: the advisory for what the call changed, as the chain's `{"context": text}`, or None."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in TOOLS:
        return None
    record_path = _record_path(payload)
    if not os.path.isfile(record_path):
        return None
    record = read_json_salvage(record_path)
    try:
        os.remove(record_path)
    except OSError:
        pass
    root, began, previous = record.get("root"), record.get("at"), record.get("files")
    if not root or not isinstance(began, int) or not isinstance(previous, dict) or not _unloaded(payload, root):
        return None
    is_governed = _reminder().is_harness_file
    changed = [path for path, stat in _snapshot(root).items() if previous.get(path) != stat and is_governed(path)]
    if not changed:
        return None
    passes = read_json_salvage(gate_record_path())
    floor = began - GATE_MARGIN_S * 10**9
    changed = [p for p in changed if not (isinstance(passes.get(_key(p)), int) and passes[_key(p)] >= floor)]
    changed = _differing_from_head(root, changed) if changed else []
    return {"context": advisory(sorted(changed))} if changed else None


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)
    before(payload)
    sys.exit(0)


if __name__ == "__main__":
    main()
