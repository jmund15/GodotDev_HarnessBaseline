#!/usr/bin/env python3
"""
Hook: PreToolUse on Write|Edit — require `instruction_quality` in context before authoring harness files.

What it does:
- Classifies the tool's file_path: only .claude/ harness surfaces (see PATH RULES).
- DENIES the edit until `instruction_quality` is in this context window: a Skill call or a full Read of any
  checkout's SKILL.md, recorded by skill_load_marker.py, which a compaction clears unless the client re-attached
  the skill whole and that copy's body still matches the `SKILL.md` under `governing_root`
  (`_hook_state.skill_in_context` reads both). A subagent
  (payload `agent_id`) needs its own load: the parent's does not put the skill in the subagent's context.
  An injection cannot carry the skill: the client saves a hook value over `HOOK_TEXT_CAP` characters to a file and
  shows a 2,000-character preview, and the skill is larger. Only the Skill tool delivers it whole.
- The deny embeds the full text of the one class reference the path's class matches (`reference_for`) unless the
  window already holds it: SKILL.md carries only a pointer per section, a Skill call delivers no class reference,
  and the `path:` key delivers one only at a Read of a file of its class (a Write of a new file has none). The class map is the class references'
  own declarations (`class: edit`, `sections:`, `decision:` and `path:` globs, read through `_reach`), the same keys
  that inject each reference at a Read of a file of its class. An unmapped class names all four.
- `advance_notice` is the earlier surface (instruction_quality §3): `post_read_dispatch` emits one line at the
  first Read of a governed file in a window where the skill is absent, so the deny rarely fires. When that Read
  already delivered the class reference, the line drops its read-this-reference clause.
- Once loaded: emits, as `hookSpecificOutput.additionalContext` and once per compaction, what the skill does not
  carry: the commit message an uncommitted edit owes, and that a thin or reasoned rule still binds.
- A Write or Edit of a memory file (`auto-memory/**.md`, not `archive/`) delivers `codify_memory.md` whole once per
  context window; a memory Read delivers nothing, because a read does not decide a landing.
- Adds a maintained artifact's editing note on the first edit of that path in a context window; a compaction
  re-arms it. An OWNED_NOTES note is its owner's `## ` section, read when the edit fires: a maintaining
  command's, or for an always-loaded layer file `layers.md` §Layers.
- A fault in this hook reaches the dispatcher, which allows the edit and reports the lost check.

PATH RULES (in .claude/ only): an allow-list, `is_harness_file`, shared by this gate and the first-Read notice.
- IN:  `.md` under DOCTRINE_DIRS, the CLAUDE chain (`CLAUDE*.md`) and DOCTRINE_ROOT_FILES.
- OUT: every other path, including a directory no one has named yet. Code, `settings*.json` (OF6 O1), state,
  evidence and generated files are not agent-facing text; auto-memory/** is governed by consolidate-memory /
  memory_audit (see instruction_quality "Composition with other tools") and takes no instruction_quality gate.
- Path scope uses `_claude_scope.harness_tail`, which rebases a worktree root before classifying the checkout's own `.claude/`.

Wired in: pre_edit_dispatch on Write|Edit; `main()` also supports standalone use.
"""

import json
import os
import sys

from _claude_scope import harness_tail
from _hook_state import _agent_suffix, doc_in_context, fire_once_since_compaction, skill_in_context, spent_mark, unspend
from amend_delivery import HOOK_TEXT_CAP

# Key in the per-session routing state file that the other routing hooks share.
STATE_KEY = "harness_edit_reminder"
# Exact harness-tail paths; each note fires on the first edit of its path in a context window. An owner's rule does
# not load on a direct edit, so OWNED_NOTES reads the owner's `## ` section when the edit fires (/codify Step 4):
# one home, nothing to drift. The owner is a maintaining command, or for an always-loaded layer file `layers.md`
# §Layers. EDIT_NOTES holds rules whose only home is the note.
LAYERS = ("Layer file edit", "skills/instruction_quality/reference/layers.md", "Layers")
OWNED_NOTES = {
    "reference/model_ladder_evidence.md": ("Ladder edit", "commands/ladder_ingest.md", "What lands on the ladder"),
    "reference/external_models.json": ("Registry edit", "commands/ladder_ingest.md", "What lands on the ladder"),
    "CLAUDE.md": LAYERS,
    "CLAUDE.core.md": LAYERS,
    "CLAUDE.coding.md": LAYERS,
    "CLAUDE.godot.md": LAYERS,
    "CLAUDE.interactive.md": LAYERS,
    "guards/common.md": LAYERS,
    "guards/common.godot.md": LAYERS,
}
CLAUDE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
EDIT_NOTES = {
    "skills/project_subsystems/adaptation.json": (
        "Sensitivity tag edit: `execution_depth.md` §Sensitivity tags governs this edit. A tag sets triage "
        "fields; it never re-implements a guard that already enforces its class."
    ),
    "commands/agents/session_audit_agents.md": (
        "Lens registry edit: `execution_depth.md` §Mandate admission sets which lenses declare "
        "`admission: conditional`."
    ),
}

# The allow-list of agent-facing markdown (a surface an agent reads to decide; principles.md opening). A root
# not named here stays outside: a directory of state, evidence, generated output or tool docs (work/, logs/,
# sessions/, scripts/, tools/, hooks/, cache/, plans/, tests/, scratch/, auto-memory/) is never doctrine by default.
DOCTRINE_DIRS = ("agents", "commands", "guards", "output-styles", "reference", "rules", "skills", "user_scope",
                 "workflows")
# Root files: the CLAUDE chain, plus the project's harness goal.
DOCTRINE_ROOT_FILES = ("harness-goal.md",)


def is_harness_file(file_path: str) -> bool:
    """
    True if file_path is agent-facing markdown under `.claude/` that `instruction_quality` governs.
    Path separators and case are normalized: Edit/Write may deliver either spelling on Windows.
    """
    tail = harness_tail(file_path)
    if tail is None or not tail.lower().endswith(".md"):
        return False
    parts = tail.lower().split("/")
    if len(parts) == 1:
        return parts[0].startswith("claude") or parts[0] in DOCTRINE_ROOT_FILES
    return parts[0] in DOCTRINE_DIRS


# The frozen audit-input packet reads the same predicate under this name.
is_doctrine_path = is_harness_file


# Sections 7-18 live in the class references so the skill fits the client's re-attach cap; the deny embeds them and
# the notices name them from this directory.
REFERENCE_DIR = "skills/instruction_quality/reference"
GOAL_LINE = "Before changing agent-facing text, read the project's harness goal file when it has one."


def _foreign_root(file_path: str):
    """The checkout whose `.claude/` governs `file_path`, when it is not the session project (else None)."""
    root = governing_root(file_path)
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    if root is None or os.path.normcase(os.path.realpath(root)) == os.path.normcase(os.path.realpath(project)):
        return None
    return root


def _checkout_path(file_path: str, rel: str) -> str:
    """`rel` (below `.claude/`) in the checkout whose copy governs `file_path`: the bare relative form when
    that checkout is the session project or none is known, else that checkout's absolute path, so a notice
    names the copy the edit will meet."""
    root = _foreign_root(file_path)
    if root is None:
        return rel
    return os.path.join(root, ".claude", *rel.split("/")).replace("\\", "/")


def _section_order(decl):
    digits = "".join(ch if ch.isdigit() else " " for ch in decl.sections).split()
    return (int(digits[0]) if digits else 10**6, decl.path)


def class_references(file_path: str = "") -> list:
    """The class references (`_reach` declarations of `class: edit`) that govern `file_path`, in section order: its
    governing checkout's, or this hook's own checkout's when that checkout declares none (a checkout from before the
    declarations) or none is known. Empty when the declarations cannot be read: the deny then names the reference
    directory and still denies."""
    try:
        import _reach
        for root in (governing_root(file_path) if file_path else None, os.path.join(CLAUDE_DIR, "..")):
            if root:
                found = [decl for decl in _reach.declared(root) if decl.cls == "edit"]
                if found:
                    return sorted(found, key=_section_order)
    except Exception:  # noqa: BLE001 - the deny must survive a broken class map
        pass
    return []


def class_reference(file_path: str):
    """The class reference governing this path's class, or None when the path is not governed or its class is
    unmapped (the caller then names all four). Only paths `is_harness_file` admits map, so a class reference keyed
    on harness code (`hooks.md` on `hooks/*.py`) never widens the deny."""
    tail = harness_tail(file_path)
    if tail is None or not is_harness_file(file_path):
        return None
    import _reach
    return _reach.class_reference(class_references(file_path), ".claude/" + tail)


def read_class_files(file_path: str) -> str:
    """The instruction to read each class reference the edit's content matches, named in the edited file's checkout.
    Which apply within an unmapped class is judgment by the edit's content (instruction_quality §3), so each is named
    with its read-when line, its declaration's `decision:`."""
    ref_dir = _checkout_path(file_path, REFERENCE_DIR)
    named = "; ".join(f"`{os.path.basename(d.path)}` ({d.sections}) when {d.decision}"
                      for d in class_references(file_path))
    return f"Read in full each `{ref_dir}/` file your edit's content matches" + (f": {named}" if named else "")


def reference_for(file_path: str) -> str | None:
    """The file name of the class reference governing this path's class (`class_reference`), or None."""
    decl = class_reference(file_path)
    return os.path.basename(decl.path) if decl else None


def reference_text(name: str, file_path: str = "") -> str:
    """A reference file's text below its frontmatter (the declaration is routing data, as in its injected unit), from
    the checkout that governs `file_path` (this hook's own checkout when the file has none), or "" when it cannot be
    read: the deny then still names its path."""
    root = governing_root(file_path) if file_path else None
    base = root or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    path = os.path.join(base, ".claude", "skills", "instruction_quality", "reference", name)
    import _reach
    text = _reach.read_text(path, newline="")
    return "" if text is None else _reach.body_of(text).strip()


def governing_root(file_path: str) -> str | None:
    """The checkout whose `instruction_quality` copy governs `file_path`: the nearest ancestor holding `.claude/`
    (`_checkout_root.harness_root`), when that `.claude/` holds the skill's `SKILL.md`. The class references, and a
    re-attached copy of the skill, are judged against this checkout. None
    for a relative path, one inside no existing checkout, or a `.claude/` with no copy (a user-global
    `~/.claude`), which leaves `skill_in_context`'s default, the session project."""
    from _checkout_root import harness_root
    from _win_path import native_path
    path = native_path(str(file_path or ""))
    if not os.path.isabs(path):
        return None
    root = harness_root(os.path.dirname(path))
    return root if os.path.isfile(os.path.join(root, ".claude", "skills", "instruction_quality", "SKILL.md")) else None


LOAD_STEP = ("invoke Skill(skill=\"instruction_quality\"), or with no Skill tool Read "
             "`.claude/skills/instruction_quality/SKILL.md` whole (no offset or limit)")


def advance_notice(file_path: str, reference_delivered: bool = False) -> str:
    """The Read-time line: the edit gate's requirement and the reference file this path's class matches, so the
    agent loads both before its first edit instead of meeting them in a deny. `reference_delivered` (the same Read
    injected the class reference) drops the read-this-reference clause."""
    name = harness_tail(file_path) or file_path
    target = reference_for(file_path)
    ref_dir = _checkout_path(file_path, REFERENCE_DIR)
    files = (f"`{ref_dir}/{target}`" if target
             else f"`{ref_dir}/` ({', '.join(os.path.basename(d.path) for d in class_references(file_path))})")
    read = "" if reference_delivered else f"; read {files}"
    return (f"Harness file `.claude/{name}`: the harness denies any edit of it until `instruction_quality` is "
            f"loaded: {LOAD_STEP}{read}. {GOAL_LINE}")


def deny_text(file_path: str, session_id: str = "", agent_id: str = "") -> str:
    """The deny: the unmet load, then the one reference file this path's class matches, in full unless the delivery
    record shows this window (this agent's own) holds its current bytes, as the `path:` key's injection at a Read
    of a file of the class leaves it. An unmapped class names all four instead. The requirement and the next step
    are the same for each."""
    name = harness_tail(file_path) or file_path
    try:
        decl = class_reference(file_path)
    except Exception:  # noqa: BLE001 - a broken class map names all four; the deny stands
        decl = None
    target = os.path.basename(decl.path) if decl else None
    ref_dir = _checkout_path(file_path, REFERENCE_DIR)
    head = (f"Harness edit to `.claude/{name}` DENIED: `instruction_quality` is not in context: "
            f"{LOAD_STEP}")
    if not target:
        return (f"{head}, then {read_class_files(file_path)}, then check this edit against the sections you "
                f"read and re-issue it with any change they call for. "
                f"{GOAL_LINE}")
    sections = decl.sections
    root = governing_root(file_path) or os.path.normpath(os.path.join(CLAUDE_DIR, ".."))
    held = bool(session_id) and doc_in_context(session_id, decl.path, agent_id or "", root)
    body = "" if held else reference_text(target, file_path)
    cited = f"`{ref_dir}/{target}` ({sections})" + (", included in full below" if body
                                                     else ", which this context already holds" if held else "")
    deny = (f"{head}, then read {cited}, then check this edit against the sections you read and re-issue it "
            f"with any change they call for. {GOAL_LINE}")
    return deny + (f"\n\n--- {ref_dir}/{target} ---\n{body}" if body else "")


def build_reminder(file_path: str) -> str:
    layers = _checkout_path(file_path, "skills/instruction_quality/reference/layers.md")
    return (
        "If you return this edit uncommitted, write its whole commit message (`CLAUDE.core.md` *Commits*) "
        "to `<your report's path>.msg.txt` and name it on a `commitMessage:` line under `changedPaths` "
        "(`skills/orchestration/reference/writer_returns.md`). A rule marked `basis: thin` or `basis: reasoned` "
        f"binds like any other (`{layers}` §A rule's basis): record what contradicts it, and never cite it as settled."
    )


def _owned_texts(label, rel, heading, root=CLAUDE_DIR):
    """(the owner's `## heading` section under a line naming its home, or None when the section cannot be read;
    the home line alone)."""
    home = f"{label}: `{rel}` §{heading} governs this edit"
    try:
        with open(os.path.join(root, *rel.split("/")), encoding="utf-8") as fh:
            parts = fh.read().split(f"\n## {heading}\n", 1)
    except OSError:
        parts = []
    section = parts[1].split("\n## ", 1)[0].strip() if len(parts) == 2 else ""
    return (f"{home}:\n\n{section}" if section else None), f"{home}; Read that section before this edit."


def _note_once(session_id, note_key, room=HOOK_TEXT_CAP, agent_id=""):
    """The editing note for `note_key`, or "" when none exists or this context window already holds it. An owned
    note the caller's shared `room` cut to its home line is not spent when it fits a whole cap: the next edit,
    with the cap to itself, carries the section."""
    mark = spent_mark()
    if note_key is None:
        return ""
    # An owned note latches per section: several paths share one owner's section, and a window holds it once.
    latch = "edit_note:owned:%s#%s" % OWNED_NOTES[note_key][1:] if note_key in OWNED_NOTES else "edit_note:" + note_key
    if not fire_once_since_compaction(session_id, latch + _agent_suffix(agent_id)):
        return ""
    if note_key not in OWNED_NOTES:
        return EDIT_NOTES[note_key]
    note, home = _owned_texts(*OWNED_NOTES[note_key])
    if note and len(note) <= room:
        return note
    if note and len(note) <= HOOK_TEXT_CAP:
        unspend(mark)
    return home


MEMORY_LANDING_REL = "commands/reference/codify_memory.md"
MEMORY_LATCH = "memory_landing"


def is_memory_landing_path(file_path: str) -> bool:
    """True for a hot memory file under `.claude/auto-memory/` (`.md`); the cold `archive/` evidence is search-only."""
    tail = (harness_tail(file_path) or "").lower()
    return tail.startswith("auto-memory/") and tail.endswith(".md") and not tail.startswith("auto-memory/archive/")


def memory_landing_note(file_path: str, session_id: str, agent_id: str = "") -> str:
    """`codify_memory.md` whole, under a line naming it, once per context window for this agent; the naming line
    alone when the file passes `HOOK_TEXT_CAP`; "" when this window holds it or the file cannot be read (the latch is
    spent only on a delivery)."""
    import _reach
    root = governing_root(file_path) or os.path.normpath(os.path.join(CLAUDE_DIR, ".."))
    text = _reach.read_text(os.path.join(root, ".claude", *MEMORY_LANDING_REL.split("/")), newline="")
    if text is None or not _reach.body_of(text).strip():
        return ""
    if not fire_once_since_compaction(session_id, MEMORY_LATCH + _agent_suffix(agent_id)):
        return ""
    name = harness_tail(file_path) or file_path
    head = f"Memory write `.claude/{name}`: `{MEMORY_LANDING_REL}` governs this landing"
    note = f"{head}:\n\n{_reach.body_of(text).strip()}"
    return note if len(note) <= HOOK_TEXT_CAP else f"{head}; read it before this write."


def process(input_data):
    """Dispatcher entry: `{"deny": reason}`, `{"context": reminder}` or None.

    `pre_edit_dispatch.py` calls this; `main()` keeps the standalone channel.
    """
    if input_data.get("tool_name") not in ("Write", "Edit"):
        return None

    session_id = input_data.get("session_id") or ""
    agent_id = input_data.get("agent_id") or ""
    file_path = (input_data.get("tool_input") or {}).get("file_path") or ""
    note_key = next((k for k in (file_path.replace('\\', '/'), harness_tail(file_path))
                     if k in EDIT_NOTES or k in OWNED_NOTES), None)
    if is_memory_landing_path(file_path):
        note = memory_landing_note(file_path, session_id, agent_id)
        return {"context": note} if note else None
    if not is_harness_file(file_path):
        note = _note_once(session_id, note_key, agent_id=agent_id)
        return {"context": note} if note else None

    import _checkout_root
    found = _checkout_root.call_root(input_data)
    root = governing_root(file_path) or (str(found) if found is not None else None)
    if not skill_in_context(session_id, "instruction_quality", agent_id,
                            transcript_path=input_data.get("transcript_path"), root=root):
        return {"deny": deny_text(file_path, session_id, agent_id)}
    general = (build_reminder(file_path)
               if fire_once_since_compaction(session_id, STATE_KEY + _agent_suffix(agent_id)) else "")
    note = _note_once(session_id, note_key, HOOK_TEXT_CAP - len(general) - 1, agent_id)
    context = "\n".join(part for part in (general, note) if part)
    return {"context": context} if context else None


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    result = process(input_data) or {}
    if result.get("deny"):
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": result["deny"],
            }
        }))
    elif result.get("context"):
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": result["context"],
            }
        }))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Advisory hook: never block a harness edit because the reminder broke.
        sys.exit(0)
