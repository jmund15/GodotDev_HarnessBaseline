#!/usr/bin/env python3
"""What a session transcript records about its compactions, folded incrementally (`_transcript_scan`).

The client writes each compaction as one batch after the SessionStart:compact hooks finish: the
`compact_boundary` row (stamped last), the continuation summary, the `invoked_skills` attachment and the hook
result rows. A SessionStart:compact hook therefore usually sees only the earlier boundaries; a later hook sees
the whole batch. `position` tells the two apart: a boundary followed by a SessionStart hook row or a main-thread
assistant row is a previous one; a boundary followed by neither is the current one, already written.

`invoked_skills` holds the skills the client re-attached after the boundary, each as `{name, path, content}`; a
copy the client cut ends with a notice containing TRUNCATION_NOTICE. The attachment is a session-start snapshot,
so a copy can be whole and stale after the skill's file changed on disk. Only a whole copy whose body still
matches the file it loads (`skill_file_digest`) puts the skill back in the main thread's context; a subagent's context is never
this attachment.
"""
import hashlib
import json
import os
import re
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
for _path in (HERE, TOOLS):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import _transcript_scan  # noqa: E402

TRUNCATION_NOTICE = "truncated for compaction"
_NOTICE_TAIL_CHARS = 300
_BASE_LINE = re.compile(r"\ABase directory for this skill:[^\n]*\n+")
_FRONTMATTER = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.S)
# The client appends a skill's invocation arguments after the body; they are the caller's text, not SKILL.md.
_ARGUMENTS = re.compile(r"\n\n+ARGUMENTS: .*", re.S)
# What the client replaces in a command body: its arguments, and the output of a `!` command.
_FILLED_IN = re.compile(r"\$ARGUMENTS|\$\d|!`")


def skill_body(text):
    """The skill body both a `SKILL.md` on disk and the client's attached copy carry: frontmatter and the
    `Base directory for this skill:` line removed, a trailing `ARGUMENTS:` block removed, blank edges trimmed.
    A current skill matches on this body whichever of the two shapes the client wrote."""
    text = _BASE_LINE.sub("", str(text or ""), count=1)
    text = _FRONTMATTER.sub("", text, count=1)
    return _ARGUMENTS.sub("", text).strip()


def skill_body_digest(text):
    """The digest of `skill_body(text)`: what the attachment records and what the file on disk compares to."""
    return hashlib.sha256(skill_body(text).encode("utf-8")).hexdigest()


def skill_file_digest(name, root):
    """`skill_body_digest` of the file `name` loads: its `SKILL.md`, else `commands/<name>.md`, each
    under `root`'s `.claude`, then the user config dir. None when neither exists (a bundled or plugin skill no disk
    change can stale), or when the command's file holds a placeholder the client fills in, since its attached copy
    never equals the file."""
    name = str(name or "")
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    bases = [os.path.join(str(root), ".claude")] if root else []
    bases += [config, os.path.expanduser("~/.claude")]
    command = os.path.join("commands", name + ".md")
    for relative in (os.path.join("skills", name, "SKILL.md"), command):
        for base in bases:
            try:
                with open(os.path.join(base, relative), encoding="utf-8") as fh:
                    text = fh.read()
            except OSError:
                continue
            if relative == command and _FILLED_IN.search(skill_body(text)):
                return None
            return skill_body_digest(text)
    return None


def _initial():
    return {"count": 0, "times": [], "settled": True, "attached": False, "whole": {}}


def _bare(name):
    return str(name or "").split(":")[-1]


def _whole(skill):
    content = skill.get("content") if isinstance(skill, dict) else None
    return isinstance(content, str) and TRUNCATION_NOTICE not in content.rstrip()[-_NOTICE_TAIL_CHARS:]


def _feed(state, _index, line):
    boundary = "compact_boundary" in line
    attachment = "invoked_skills" in line
    hook = not state["settled"] and "SessionStart" in line and "hook_" in line
    assistant = not state["settled"] and '"assistant"' in line
    if not (boundary or attachment or hook or assistant):
        return
    try:
        entry = json.loads(line)
    except ValueError:
        return
    if not isinstance(entry, dict) or entry.get("isSidechain"):
        return
    if boundary and entry.get("subtype") == "compact_boundary":
        state.update(count=state["count"] + 1, times=(state["times"] + [entry.get("timestamp")])[-2:],
                     settled=False, attached=False, whole={})
        return
    kind = (entry.get("attachment") or {}).get("type") if entry.get("type") == "attachment" else None
    if kind == "invoked_skills":
        skills = entry["attachment"].get("skills") or []
        whole = {}
        for skill in skills:
            name = _bare(skill.get("name"))
            if name and _whole(skill):
                whole[name] = skill_body_digest(skill.get("content"))
        state.update(attached=True, whole=whole)
        return
    if isinstance(kind, str) and kind.startswith("hook_") and (
            entry["attachment"].get("hookEvent") == "SessionStart"
            or str(entry["attachment"].get("hookName") or "").startswith("SessionStart")):
        state["settled"] = True
        return
    if entry.get("type") == "assistant":
        state["settled"] = True


SCANNER = _transcript_scan.Scanner(
    "compaction_record", _initial, _feed,
    sources=(os.path.abspath(__file__),))


def record(transcript_path):
    """The folded state of the transcript at `transcript_path`. Raises OSError when it cannot be read."""
    return _transcript_scan.scan(transcript_path, SCANNER)


def _epoch(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def position(transcript_path):
    """(ordinal of the compaction in progress or just written, the previous boundary's timestamp or None)."""
    state = record(transcript_path)
    count, times = state["count"], state["times"]
    if count == 0:
        return 1, None
    if state["settled"]:
        return count + 1, times[-1]
    return count, (times[-2] if len(times) > 1 else None)


def reattached_whole(transcript_path, after_epoch=None):
    """`{skill: body digest}` for each copy the client re-attached whole after the latest written boundary, or
    None when no attachment for a boundary stamped after `after_epoch` (the SessionStart(compact) clear, which
    runs before the client stamps its boundary) is on disk yet.
    The digest is of `skill_body`, so a caller credits only a copy whose body still matches the file on disk."""
    state = record(transcript_path)
    if not state["count"] or not state["attached"]:
        return None
    stamp = _epoch(state["times"][-1])
    if after_epoch is not None and (stamp is None or stamp < after_epoch):
        return None
    whole = state["whole"]
    return dict(whole) if isinstance(whole, dict) else None
