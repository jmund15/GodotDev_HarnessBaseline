"""Slice one deterministic hook text into parts, each a separately registered command under the client's cap.

The client saves a hook command's output past `HOOK_TEXT_CAP` to a file and shows the agent a 2,000-character
preview, and it caps each registered command on its own. A hook whose text can pass the cap registers N commands
(`<hook>.py --part 1` .. `--part N` in `settings.base.json`); each computes the same whole text and prints its slice
through `part_of`.

The client counts characters of the decoded text, not bytes (measured, `HOOK_TEXT_CAP` in `amend_delivery.py`). A part
counts UTF-8 bytes, which are never fewer than the characters, so a part inside the cap in bytes is inside it for the
client. `merged_size` and `join_contexts` below count characters, the measured unit, because a dispatcher's unit sized
to what the cap leaves must arrive whole.

A part holds whole lines only, so no line is cut and a part
that arrives alone is still a set of complete lines. The slices joined in order are the whole text. A part past the end
of the text prints nothing. A text that needs more than N parts prints N parts, the last ending with the caller's
`overflow(dropped_lines)` note in place of the lines that did not fit, so the session is told and nothing drops
silently. One line wider than the cap sits alone in its part, over the cap: the caller's proof reds on it.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from amend_delivery import HOOK_TEXT_CAP  # noqa: E402

# Auto mode's classifier refuses any call a hook changed and names no reason, so a rewrite costs the same turn as a
# deny; the deny carries the call to re-issue and the members' notes.
AUTO_REWRITE = ("A hook changed this call, and auto mode does not judge a changed call. Re-issue it with exactly this "
                "input: %s\nChanged: %s\nWhy: %s")


def purpose(member):
    """A member's stated purpose: the first line of its docstring, after any `<dispatcher> sub-hook:` or
    `member of <dispatcher>:` lead."""
    lines = (getattr(member, "__doc__", None) or "").strip().splitlines()
    line = lines[0].strip() if lines else ""
    head, sep, rest = line.partition(": ")
    if sep and ("sub-hook" in head or "member" in head):
        line = rest.strip()
    return line or "no stated purpose"


def auto_rewrite_reason(payload, original, updated, why, silent=()):
    """A dispatcher's deny reason for a call its members rewrote while auto mode judges it, else None. A string field
    is named only, since the input printed above holds it whole; a number or flag shows its old and new value.
    `silent` holds each (name, member) that rewrote the call with no note, so the deny still says why: a member that
    rewrites unseen outside auto mode needs none there."""
    if (payload or {}).get("permission_mode") != "auto" or updated is None or updated == original:
        return None
    before = original or {}

    def change(key):
        old, new = before.get(key), updated.get(key)
        if isinstance(old, str) or isinstance(new, str):
            return key
        return "%s %s -> %s" % (key, json.dumps(old), json.dumps(new))
    changed = ", ".join(change(key) for key in sorted(set(before) | set(updated)) if before.get(key) != updated.get(key))
    reasons = [why] if why else []
    reasons.extend("%s: %s" % (name, purpose(member)) for name, member in silent)
    return AUTO_REWRITE % (json.dumps(updated), changed, NL.join(reasons) or "none")


def rewrite_note_due(payload, key):
    """True when a member that rewrites this call should attach the note saying why. In auto mode every rewrite comes
    back as a deny (`auto_rewrite_reason`), so the note rides every call; otherwise the rewrite applies silently on
    every call and its note lands once per window (`key`, re-armed at compaction)."""
    if (payload or {}).get("permission_mode") == "auto":
        return True
    from _hook_state import fire_once_since_compaction
    return fire_once_since_compaction((payload or {}).get("session_id") or "", key)

NL = chr(10)


def _size(line):
    return len(line.encode("utf-8"))


def _chunks(lines, cap, head=None):
    """Greedy runs of consecutive lines, each at most `cap` bytes (a line over the cap sits alone). With `head`, a run
    that must end is cut before its last line starting with `head`, so the next run opens on a heading."""
    runs, run, used = [], [], 0
    for line in lines:
        width = _size(line)
        while run and used + width > cap:
            cut = max((i for i, kept in enumerate(run) if i and head and kept.startswith(head)), default=len(run))
            runs.append(run[:cut])
            run = run[cut:]
            used = sum(_size(kept) for kept in run)
        run.append(line)
        used += width
    if run:
        runs.append(run)
    return runs


def pre_edit_text(data, text):
    """Recover the immediate preimage from the client's result, not from HEAD.

    One owner for every PostToolUse hook that compares an edit against what stood before it: the client's
    `originalFile`, a create's empty file, the `structuredPatch` hunks (verified against `text`), and only then the
    `tool_input` pair, which is applied when `new_string` is nonempty and unique (or `replace_all` names every
    occurrence). An ambiguous payload returns None, so a caller stays silent rather than comparing against a
    corrupted preimage."""
    response = data.get("tool_response") or {}
    original = response.get("originalFile")
    if isinstance(original, str):
        return original
    if response.get("type") == "create":
        return ""
    hunks = response.get("structuredPatch")
    if isinstance(hunks, list) and hunks:
        lines = text.splitlines()
        for hunk in reversed(hunks):
            patch = hunk.get("lines") or []
            new = [line[1:] for line in patch if line.startswith((" ", "+"))]
            old = [line[1:] for line in patch if line.startswith((" ", "-"))]
            start = max(0, hunk["newStart"] - 1)
            if lines[start:start + len(new)] != new:
                return None
            lines[start:start + len(new)] = old
        return "\n".join(lines) + ("\n" if text.endswith("\n") and lines else "")
    if data.get("tool_name") == "Edit":
        inp = data.get("tool_input") or {}
        old, new = inp.get("old_string"), inp.get("new_string")
        if isinstance(old, str) and isinstance(new, str) and new:
            if inp.get("replace_all") or text.count(new) == 1:
                return text.replace(new, old, -1 if inp.get("replace_all") else 1)
    return None


def part_of(text, n, parts, cap=HOOK_TEXT_CAP, overflow=None):
    """Part `n` (1-based) of `text` split across `parts` commands: whole lines, at most `cap` UTF-8 bytes.

    `overflow(dropped)` returns the note, ending in a newline, that replaces the `dropped` lines which fit no part.
    The client can show the parts out of order, so a later part opens on a `## ` heading where the text still fits.
    """
    lines = text.splitlines(keepends=True)
    runs = _chunks(lines, cap, head="## ")
    if len(runs) > parts:
        runs = _chunks(lines, cap)
    if n < 1 or n > parts:
        return ""
    if len(runs) <= parts:
        return "".join(runs[n - 1]) if n <= len(runs) else ""
    if n < parts:
        return "".join(runs[n - 1])
    note = overflow or (lambda dropped: "[overflow] %d lines did not fit the registered parts." % dropped + NL)
    kept_before = sum(len(r) for r in runs[:parts - 1])
    room = cap - _size(note(len(lines)))
    last = _chunks(lines[kept_before:], room)[0]
    return "".join(last) + note(len(lines) - kept_before - len(last))


def bounded_report(lead, rows, full_path, cap=HOOK_TEXT_CAP):
    """`lead` (verdict and instruction lines, each ending in a newline), then as many whole `rows` as fit
    `cap` UTF-8 bytes in all, then a count line naming `full_path`. Rows are lines without a newline.

    Nothing is cut when every row fits. A cut writes `lead` and every row to `full_path`, so the count line's
    pointer reaches the whole list. A file that cannot be written never stops the report: the count line then
    says the full list could not be saved."""
    body = "".join(row + NL for row in rows)
    total = len(rows)

    def count_line(dropped, saved=True):
        tail = "full list: " + full_path if saved else "full list could not be saved"
        return "  ... %d of %d lines not shown; %s%s" % (dropped, total, tail, NL)

    room = cap - _size(lead) - max(_size(count_line(total)), _size(count_line(total, False)))
    kept_text, kept, _ = head_of(body, room)
    if kept == total:
        return lead + body
    try:
        _write_whole(full_path, lead + body)
    except OSError:
        return lead + kept_text + count_line(total - kept, False)
    return lead + kept_text + count_line(total - kept)


def _write_whole(path, text):
    from _hook_state import replace_path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    replace_path(tmp, path)


def head_of(text, room, size=_size):
    """The whole leading lines of `text` that fit `room` units: `(kept_text, kept_lines, total_lines)`. `size(line)` is
    the unit: UTF-8 bytes by default (a part's cap), `len` for characters (the unit of the client's cap, as
    `join_contexts` measures).

    For a hook that prints one output under the cap and points at a file for the rest, where `part_of` would
    register more commands. A first line wider than `room` keeps nothing."""
    lines = text.splitlines(keepends=True)
    kept, used = 0, 0
    while kept < len(lines) and used + size(lines[kept]) <= room:
        used += size(lines[kept])
        kept += 1
    return "".join(lines[:kept]), kept, len(lines)


CONTEXT_SEP = NL + NL


def merged_size(contexts):
    """Characters of `contexts` once a dispatcher joins them, plus the separator the next context sits behind.

    The client counts the decoded `additionalContext` in characters (`amend_delivery.HOOK_TEXT_CAP`, measured), so a unit an emitter writes in `HOOK_TEXT_CAP - merged_size(prior)`
    characters arrives whole behind `prior`. `[]` is 0."""
    return sum(len(c) for c in contexts) + len(CONTEXT_SEP) * len(contexts)


HELD_FIELD = "reach_held_chars"
FAULT_FIELD = "reach_fault_line"
FAULT_MARK = "reach_fault"


def with_held(payload, contexts):
    """`payload` (a dict) carrying, under `HELD_FIELD`, the size (`merged_size`) of the `contexts` (strings) a PreToolUse
    dispatcher already holds. The dispatcher hands it to the one member that delivers reference units (`reach_carry`),
    so those units fit what the cap leaves behind the other members' notes. The member returns a fault as data, under
    `FAULT_FIELD` of its printed `hookSpecificOutput`, for the dispatcher to hand to `join_contexts`."""
    return dict(payload, **{HELD_FIELD: merged_size(contexts)})


def job_messages(payload, environ=None):
    """The `(name, context)` pair a dispatched job is owed after a call, as a list to put first in `join_contexts`, so
    it is never the part dropped at the cap. A caller that is no job (no payload `agent_id`, no sidecar name in the
    environment) gets `[]` before any file is read. One message per call, so two cannot crowd each other past the cap:
    the dispatcher's words, else the amendment, whose stop delivery covers a call that passed it over."""
    environ = os.environ if environ is None else environ
    if not isinstance(payload, dict) or not (payload.get("agent_id") or environ.get("CLAUDE_CODE_SIDECAR")
                                             or environ.get("CLAUDE_CODE_SIDECAR_PROMPT_FILE")):
        return []
    import job_inbox_deliver
    text = job_inbox_deliver.deliver(payload, environ)
    if text:
        return [("job_inbox_deliver", text)]
    import amend_delivery
    text = amend_delivery.offer(payload)
    return [("amend_delivery", text)] if text else []


def join_contexts(named, cap=HOOK_TEXT_CAP, faults=(), payload=None):
    """`(text, notes)`: the `(name, context)` pairs of one dispatcher joined into one value of at most `cap` characters,
    and the lines for the user's stderr.

    One value reaches the model whole only up to the cap, and a unit an emitter recorded as delivered must arrive
    whole, so a context that does not fit in what the cap leaves drops whole (a later, smaller one that fits is kept).
    An oversized first context keeps its whole leading lines (`head_of`, counted in characters like the cap), since
    nothing precedes it to protect.
    Each dropped or cut context adds one note naming its hook.

    `faults` are the lines (`_reach.fault_text`) the dispatcher's members returned as data for a delivery they lost, and
    `payload` is the call's own, which names the window and agent. This is the one place a fault is told: behind the
    kept contexts, where it fits what the cap leaves, and only then is the window's once-per-window `FAULT_MARK`
    spent. A fault with no room is not told and leaves the mark: the join keeps it for the agent (`_keep_fault`), whose
    next event with room tells it once (`_reach.drain` returns it), and adds one note naming where it went. When it cannot
    be kept, the note is the only report."""
    kept, notes = [], []
    for name, text in named:
        if not kept and len(text) > cap:
            head, lines, total = head_of(text, cap, len)
            notes.append("[hook-join] %s context cut to %d of %d lines: %d characters pass the %d-character cap\n"
                         % (name, lines, total, len(text), cap))
            if head:
                kept.append(head)
            continue
        room = cap - merged_size(kept)
        if len(text) > room:
            notes.append("[hook-join] %s context dropped: %d characters do not fit the %d left of the %d-character cap\n"
                         % (name, len(text), max(room, 0), cap))
            continue
        kept.append(text)
    for line in faults:
        if len(line) > cap - merged_size(kept):
            where = ("the next event with room tells it" if _keep_fault(payload, line)
                     else "it could not be kept for a later event")
            notes.append("[hook-join] reach fault not told, no room in this value; %s: %s\n" % (where, line.rstrip()))
        elif _spend_fault_mark(payload):
            kept.append(line)
    return CONTEXT_SEP.join(kept), notes


def _keep_fault(payload, line):
    """True when `line` was kept for the call's agent (`_hook_state.add_pending_faults`); False without a session or when the
    state cannot be written."""
    from _hook_state import add_pending_faults
    payload = payload if isinstance(payload, dict) else {}
    session_id = str(payload.get("session_id") or "")
    return bool(session_id) and add_pending_faults(session_id, str(payload.get("agent_id") or ""), [line])


def _spend_fault_mark(payload):
    """True the first time the call's window and agent ask since the session started or last compacted."""
    from _hook_state import _agent_suffix, fire_once_since_compaction
    payload = payload if isinstance(payload, dict) else {}
    return fire_once_since_compaction(str(payload.get("session_id") or ""),
                                      FAULT_MARK + _agent_suffix(payload.get("agent_id")))
