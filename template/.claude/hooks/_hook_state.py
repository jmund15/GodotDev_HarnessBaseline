"""
Library (not a hook): crash-safe JSON state for the files hooks share per session.

Why this exists — measured 2026-08-20. Hooks share `~/.claude/.routing_state/<sid8>.json`.
Seven of them wrote it as `open(path, "w")` + `json.dump`, which truncates first and
fills after. Hooks fire on the same tool call, so two can sit inside that window at
once and their writes interleave: the file ended up holding one complete JSON document
followed by a fragment of another.

What that cost: `json.load` raised, `harness_edit_skill_reminder.py` read no state,
concluded `instruction_quality` had never been loaded, and DENIED every harness edit for
the rest of the session. Its remedy ("invoke the Skill and retry") could not work,
because `skill_load_marker.py` hits the same parse error inside `except Exception: pass`
and so never rewrites the marker. A corrupted byte range locked the session out of
harness editing permanently, while telling the reader to do the one thing that cannot help.

Three properties close that:

  write_json_atomic  — same-directory tempfile + `os.replace`. A reader sees either the
                       old file or the new one, never a half-written one.
  read_json_salvage  — recovers the leading JSON document from a file that is already
                       torn, instead of returning empty.
  update_json_locked — serializes read-modify-write so sibling hooks cannot replace each
                       other's fields from stale snapshots.

Also here: the two cadence gates every advisory hook shares. `fire_once` delivers an advisory
once per session; `fire_once_since_compaction` re-arms when `subagent_compaction_rail.py` calls
`clear_compaction_keys` at SessionStart(compact), because a compacted session lost the first delivery from
its context. Both replace turn-count heartbeats and wall-clock re-fire windows, neither of which
tracks whether the model still has the text. A key is spent when asked, so a line a dispatcher then
drops (a later hook blocks the call) gives its keys back with `unspend`: told means delivered.

Fail posture: every function is best-effort and total. A read never raises — it returns
`{}` when there is nothing recoverable. A write never raises — it returns False. State
that cannot be written must degrade to a missing nudge, never to a crashed hook.
"""

import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import tempfile
import time
from pathlib import Path

__all__ = [
    "HARNESS_DIRS",
    "CODE_EXT",
    "settings_files",
    "is_settings_file",
    "is_harness_code",
    "in_harness_dirs",
    "SETUP_SURFACE_FILES",
    "read_json_salvage",
    "write_json_atomic",
    "update_json_locked",
    "state_path",
    "fire_once",
    "fire_once_since_compaction",
    "spent_mark",
    "unspend",
    "mark_ladder_slice",
    "record_ladder_load",
    "ladder_loads",
    "ladder_text_digest",
    "stage_ladder_receipt",
    "consume_ladder_receipt",
    "fail_ladder_receipt",
    "ladder_receipt_failure",
    "normalize_stdout",
    "stdout_sha256",
    "clear_compaction_keys",
    "is_subagent_payload",
    "mark_subagent_precompact",
    "mark_parent_precompact",
    "subagent_precompact",
    "log_path",
    "SKILL_REATTACH_CHARS",
    "reattach_over_cap",
    "replace_path",
    "append_jsonl_rotating",
]

# The harness code set: what `scripts/harness_tests.py` hashes into the stamp.
HARNESS_DIRS = (
    ".claude/hooks",
    ".claude/tools",
    ".claude/scripts",
    ".claude/workflows",
    ".claude/tests",
    ".claude/settings.json",
    ".claude/settings.*.json",
)

# Which harness paths are code (a script or a settings file): the proof runner's binding and the fold
# checker's untested-code rule read this one predicate. A settings file is `settings.json` or any
# `settings.<name>.json` (base, project, a layer overlay) except the user's gitignored `settings.local.json`.
CODE_EXT = (".py", ".ps1", ".sh", ".js", ".mjs", ".cjs")
_SETTINGS_RE = re.compile(r"\.claude/settings(?:\.(?!local\.json$)[\w-]+)?\.json")


def is_settings_file(rel):
    return _SETTINGS_RE.fullmatch(rel.replace(os.sep, "/")) is not None


def settings_files():
    """The shipped `settings*.json` files under `.claude`, listed when called, never at import: the proof
    runner keys a pass on every directory a proof lists, so an import-time listing put each ignored local
    file into the key of every proof that imports this module, and a session's pass never matched the
    close checkout's. Only a caller that needs the overlay names pays for the listing."""
    claude_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        names = sorted(os.listdir(claude_dir))
    except OSError:
        return ()
    return tuple(".claude/" + n for n in names if is_settings_file(".claude/" + n))


def is_harness_code(rel):
    rel = rel.replace(os.sep, "/")
    return is_settings_file(rel) or rel.lower().endswith(CODE_EXT)


def in_harness_dirs(rel):
    """True when `rel` is a `HARNESS_DIRS` entry or sits under one; an entry may be a glob, as git reads it."""
    rel = rel.replace(os.sep, "/")
    return any(fnmatch.fnmatchcase(rel, d) or rel.startswith(d + "/") for d in HARNESS_DIRS)


# Files outside HARNESS_DIRS whose change must still run their bound proofs (pins, and a cloud script
# that copies them). The list is project data, `reference/setup_surfaces.txt`, so this shared module
# names no project file; absent file -> no surfaces. Read by `scripts/harness_tests.py` (staging and
# the stamped tree).
def _setup_surfaces():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "reference", "setup_surfaces.txt")
    try:
        with open(path, encoding="utf-8") as fh:
            return tuple(line.strip() for line in fh if line.strip() and not line.startswith("#"))
    except OSError:
        return ()


SETUP_SURFACE_FILES = _setup_surfaces()

# One state file per session, shared by every hook. HARNESS_HOOK_STATE_DIR redirects it so a
# test never writes the real one.
_DEFAULT_STATE_DIR = os.path.expanduser("~/.claude/.routing_state")

_ONCE_KEY = "fired_once"
_COMPACTION_KEY = "fired_since_compaction"
# The client cuts a re-attached skill body at this many characters.
SKILL_REATTACH_CHARS = 20_000


def reattach_over_cap(root) -> list[dict]:
    """Invocable skill and command bodies under the `.claude` directory `root` longer than SKILL_REATTACH_CHARS
    characters, longest first. The client cuts a re-attached body at that length, counted in characters with
    newlines kept. `tools/load_census.py` reports these rows; the definition lives here because it ships to
    projects that may hold an older census."""
    root = Path(root)
    rows = []
    paths = (list(root.glob("commands/*.md")) + list(root.glob("commands/checklists/*.md"))
             + list(root.glob("skills/*/SKILL.md")))
    for p in sorted(paths):
        try:
            with open(p, encoding="utf-8", newline="") as fh:
                chars = len(fh.read())
        except (OSError, UnicodeError):
            continue
        if chars > SKILL_REATTACH_CHARS:
            rows.append({"path": ".claude/" + str(p.relative_to(root)).replace("\\", "/"), "chars": chars})
    return sorted(rows, key=lambda r: -r["chars"])
_COMPACTED_AT_KEY = "compacted_at"
# A PreCompact payload carries the trigger and transcripts that tell a Workflow agent's compaction from its
# parent's; an older client's SessionStart(compact) payload carries no `agent_id`, so the PreCompact hook records
# its judgment here for the start's hooks. `subagent_compaction_rail.py` writes it; the anchor and the rail read it.
_SUBAGENT_PRECOMPACT_KEY = "subagent_precompact"
_PARENT_PRECOMPACT_KEY = "parent_precompact"
# A mark whose SessionStart never came (the PreCompact hook failed, or the client stopped) is stale; the measured
# PreCompact-to-SessionStart lag was 25 s and 58 s on Workflow-agent compactions, and the old context can keep
# working for up to 99 minutes, so the window is that documented ceiling.
SUBAGENT_PRECOMPACT_SECONDS = 99 * 60
# The single-slot ladder record an older hook writes and reads (a full-Read flag, the sliced tiers, one digest).
# One session can run both versions on one state file (a project not yet pulled, and a base checkout it dispatches
# from), so `ladder_loads` reads it, `record_ladder_load` never rewrites it, and a compaction clears it. It goes, with
# the older key of `_skill_keys` and the string branch of `_skill_digests`, once no project that shares a session with
# this base still runs a hook from before the keyed records (`ladder_loads`, `skill_loads:<name>`).
LADDER_SLICE_KEY = "ladder_slice_tiers"
LADDER_READY_KEY = "model_ladder_ready"
LADDER_DIGEST_KEY = "ladder_digest"
LADDER_LOADS_KEY = "ladder_loads"
# Distinct texts of one doctrine file a context may hold at once: about one per checkout it dispatches from.
DOCTRINE_DIGEST_CAP = 8
LADDER_RECEIPT_KEY = "ladder_receipt"
LADDER_RECEIPT_CAP = 8
LADDER_RECEIPT_FAILURE_KEY = "ladder_receipt_failure"
# Reference units one event's value had no room for, per agent: `{agent suffix: [{"path", "root"}]}` (`add_pending`).
REACH_PENDING_KEY = "reach_pending"
# Reach fault lines no value had room for, per agent: `{agent suffix: [line]}` (`add_pending_faults`), told by the agent's
# next value with room. The window's once-per-window `reach_fault` mark is spent only when one is told.
REACH_FAULT_KEY = "reach_pending_faults"
REACH_FAULT_KEEP = 8
_COMPACTION_CLEAR_KEYS = (_COMPACTION_KEY, LADDER_LOADS_KEY, LADDER_READY_KEY, LADDER_SLICE_KEY,
                          LADDER_DIGEST_KEY, LADDER_RECEIPT_KEY, LADDER_RECEIPT_FAILURE_KEY, REACH_PENDING_KEY,
                          REACH_FAULT_KEY, _SUBAGENT_PRECOMPACT_KEY, _PARENT_PRECOMPACT_KEY)
_LOCK_WAIT_SECONDS = 2.0


def _load_file_lock():
    # By sibling path, not sys.path: tools load this module by file path from any cwd. A tree
    # without the sibling still imports, and every locked write then returns False.
    try:
        spec = importlib.util.spec_from_file_location(
            "_file_lock", os.path.join(os.path.dirname(os.path.abspath(__file__)), "_file_lock.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


_file_lock = _load_file_lock()


def state_dir():
    return os.environ.get("HARNESS_HOOK_STATE_DIR") or _DEFAULT_STATE_DIR


def state_path(session_id):
    """The shared per-session state file. Same `<sid[:8]>.json` shape every hook uses."""
    return os.path.join(state_dir(), f"{(session_id or 'default')[:8]}.json")


def _fire_once_under(session_id, key, bucket, on_failure=True):
    """True the first time `key` is asked for under `bucket`, False afterwards.

    Fail-open toward firing: a state file that cannot be read or written yields `on_failure`
    (True), so a broken state layer costs a repeated advisory rather than a silent one that never fires.
    """
    path = state_path(session_id)

    def update(state):
        fired = state.get(bucket)
        if not isinstance(fired, dict):
            fired = {}
        if fired.get(key):
            return False
        fired[key] = True
        state[bucket] = fired
        return True

    written, first = update_json_locked(path, update)
    if written and first:
        _SPENT.append((session_id, key, bucket))
    return bool(first) if written else on_failure


# Every key this process newly spent, in order: a dispatcher that drops a hook's line reads it to give the keys back.
_SPENT = []


def spent_mark():
    """The journal position now: keys spent after it are the ones a later `unspend(mark)` gives back."""
    return len(_SPENT)


def unspend(start, stop=None):
    """Give back the once-keys spent between journal positions `start` and `stop` (default: now), so a line that
    never reached the agent is told again on the retry. Best-effort: an unwritable state leaves the keys spent."""
    spent = _SPENT[start:stop]
    del _SPENT[start:stop]
    by_session = {}
    for session_id, key, bucket in spent:
        by_session.setdefault(session_id, []).append((key, bucket))
    for session_id, keys in by_session.items():
        def update(state, keys=keys):
            for key, bucket in keys:
                fired = state.get(bucket)
                if isinstance(fired, dict):
                    fired.pop(key, None)
            return True
        update_json_locked(state_path(session_id), update)


def give_back(start, stop):
    """A dispatcher's block or deny drops the context of every hook that ran before the blocker, so the once-keys those
    hooks spent between `start` and `stop` go back and the retry carries their lines. The blocker's own keys, spent
    after `stop`, stay. A lost give-back costs a repeated line, never a wrong verdict, so it never raises."""
    try:
        unspend(start, stop)
    except Exception:  # noqa: BLE001
        pass


def fire_once(session_id, key, on_failure=True):
    """True on the first ask for `key` this session — nothing clears it.

    `on_failure` is the answer when the state cannot be written; a caller whose firing denies passes None.
    """
    return _fire_once_under(session_id, key, _ONCE_KEY, on_failure)


def _agent_suffix(agent_id):
    """A subagent shares its parent's session_id; its payload `agent_id` keeps its context markers its own."""
    agent_id = str(agent_id or "").strip()
    return "@" + agent_id if agent_id else ""


def _skill_digests(held):
    """The body digests a skill record holds: a list, or the one digest a record held before the list form."""
    if isinstance(held, str):
        return [held]
    return [d for d in held if isinstance(d, str)] if isinstance(held, list) else []


def _skill_keys(name, agent_id):
    """The skill record's two keys: the list this version writes, and the single-digest key an older hook writes
    and reads; this version reads the older key and never rewrites it (the single-slot note above LADDER_SLICE_KEY)."""
    suffix = name + _agent_suffix(agent_id)
    return "skill_loads:" + suffix, "skill_in_context:" + suffix


# The checkout a `Skill` call or typed command delivered its copy from: the session project the client reads.
# It is recorded beside the load because a launcher child runs without `CLAUDE_PROJECT_DIR`, so it cannot
# otherwise tell whether a Skill call would bring the copy its own checkout's gate compares.
SKILL_DELIVERY_KEY = "skill_delivery_root"


def mark_skill_in_context(session_id, name, agent_id="", digest=None, delivered_from=None):
    """Record that skill `name` is in this context window (the subagent's when `agent_id` is given); a
    compaction clears it. `digest` is the body digest of the `SKILL.md` the load delivered (`_compaction_record`),
    added to the record's digests (the newest DOCTRINE_DIGEST_CAP kept), so a session that loaded two checkouts'
    differing copies holds both, and `skill_in_context` can tell a held copy the file has since left behind; a
    load with no file on disk records True. `delivered_from` is the root a `Skill` call or typed command read its
    copy from, kept for the session (not compaction-scoped: the project does not change) so a gate in a launcher
    child can name the one load that credits its checkout (`skill_delivery_root`)."""
    key, _ = _skill_keys(name, agent_id)

    def update(state):
        fired = state.get(_COMPACTION_KEY)
        fired = fired if isinstance(fired, dict) else {}
        if digest:
            held = [d for d in _skill_digests(fired.get(key)) if d != digest] + [digest]
            fired[key] = held[-DOCTRINE_DIGEST_CAP:]
        else:
            fired[key] = True
        state[_COMPACTION_KEY] = fired
        if delivered_from:
            state[SKILL_DELIVERY_KEY] = str(delivered_from)
        return True

    update_json_locked(state_path(session_id), update)


def skill_delivery_root(session_id):
    """The root (native absolute path) the session's last `Skill` call or typed command delivered its copy from,
    else "". A process with `CLAUDE_PROJECT_DIR` knows its own; a launcher child, whose cwd is the checkout it
    launches in, reads this to judge the Skill route (`model_ladder_gate.skill_step`)."""
    root = read_json_salvage(state_path(session_id)).get(SKILL_DELIVERY_KEY)
    return root if isinstance(root, str) else ""


def skill_in_context(session_id, name, agent_id="", transcript_path=None, root=None):
    """True when skill `name` was loaded since the session started or last compacted, in the subagent's own
    context when `agent_id` is given. With the main thread's `transcript_path`, a skill the client re-attached
    whole after the latest compaction counts too, but only while that copy's body still matches the skill's
    `SKILL.md` under `root` (`_compaction_record.skill_file_digest`); the attachment is a session-start snapshot,
    so a whole copy can be stale. The first such read marks every current skill of that attachment. A skill with
    no `SKILL.md` on disk (bundled or plugin) cannot go stale, so it counts. `root` defaults to
    `CLAUDE_PROJECT_DIR` (a Git Bash `/c/...` spelling is converted for Windows Python) else the cwd: that is the
    copy a Skill call delivers. A caller holding the payload passes the call's own checkout instead, so a
    worktree call is judged against the copy it read there. A root that is no readable directory is an unknown,
    so no copy counts. An attachment not yet on disk, or an unreadable transcript, counts as not re-attached."""
    fired = (state := read_json_salvage(state_path(session_id))).get(_COMPACTION_KEY)
    records = [fired.get(k) for k in _skill_keys(name, agent_id)] if isinstance(fired, dict) else []
    held = True if True in records else [d for r in records for d in _skill_digests(r)]
    try:
        import _compaction_record
        import _win_path
        root = _win_path.native_path(root or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    except Exception:
        return bool(held)
    if held:
        # A recorded load carries the bytes it delivered: a file that has changed since leaves the session
        # holding an older copy, which counts only after it reloads (a record with no digest cannot be told stale).
        now = _compaction_record.skill_file_digest(name, root)
        if held is True or now is None or now in held:
            return True
    if agent_id or not transcript_path:
        return False
    try:
        whole = _compaction_record.reattached_whole(transcript_path, state.get(_COMPACTED_AT_KEY))
    except Exception:
        return False
    if not whole or not os.path.isdir(root):
        return False
    current = []
    for skill, attached in whole.items():
        on_disk = _compaction_record.skill_file_digest(skill, root)
        if on_disk in (None, attached):
            mark_skill_in_context(session_id, skill, digest=on_disk)
            current.append(skill)
    return name in current


def compaction_window(session_id):
    """The session's context-window id: the time of its last SessionStart(compact) clear, 0 before the first. It is the
    marker `fire_once_since_compaction` already keeps, so no second window marker exists."""
    stamp = read_json_salvage(state_path(session_id)).get(_COMPACTED_AT_KEY)
    return stamp if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) else 0


def _doc_key(path, agent_id):
    return "doc_in_context:" + str(path).replace("\\", "/") + _agent_suffix(agent_id)


def doc_digest(path):
    """The digest of the document at the native path `path`, as `mark_doc_in_context` records it, else None when it
    cannot be read."""
    return ladder_text_digest(path)


def mark_doc_in_context(session_id, path, agent_id="", digest=None):
    """Record that the document at repo-relative `path`, in the bytes `digest` names, is in this context window (the
    subagent's when `agent_id` is given). The record sits with the compaction-scoped keys, so a compaction clears it
    with every other marker (`clear_compaction_keys`)."""
    key = _doc_key(path, agent_id)

    def update(state):
        fired = state.get(_COMPACTION_KEY)
        fired = fired if isinstance(fired, dict) else {}
        fired[key] = digest or True
        state[_COMPACTION_KEY] = fired
        return True

    update_json_locked(state_path(session_id), update)


def doc_records(session_id):
    """The window's delivery records (`mark_doc_in_context`, `claim_docs`) as one dict, read once: a caller that asks
    about many documents (`doc_held`, `doc_was_carried`) reads the state file once, not once per document."""
    fired = read_json_salvage(state_path(session_id)).get(_COMPACTION_KEY)
    return fired if isinstance(fired, dict) else {}


def doc_held(records, path, agent_id="", root=None):
    """True when `records` (`doc_records`) hold a delivery of the document at repo-relative `path` (the subagent's own
    when `agent_id` is given) and the file under `root` still holds the delivered bytes: an edited document counts as
    not delivered, as a stale skill copy does. `root` defaults to `CLAUDE_PROJECT_DIR`, else the cwd. The file is read
    only for a document that has a record."""
    held = records.get(_doc_key(path, agent_id))
    if not held:
        return False
    current = doc_digest(os.path.join(root or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(), path))
    return current is not None and held == current


def doc_in_context(session_id, path, agent_id="", root=None):
    """`doc_held` over the state file's records, for one document."""
    return doc_held(doc_records(session_id), path, agent_id, root)


def claim_docs(session_id, agent_id, entries, late=False):
    """Record, in one locked update, the delivery of each `(repo-relative path, digest)` of `entries` whose record does
    not already hold that digest, and return those paths: the ones this call is first to deliver. A path another event
    of the agent recorded between this event's check and its claim is not returned, so two events never both deliver a
    unit. `late` also marks each claimed unit as reached late (`doc_was_carried` reads the mark). The records sit with the
    compaction-scoped keys, so a compaction clears them. When the state cannot be written no claim can be proved, so
    every path is returned: a unit delivered twice is the lesser loss."""
    def update(state):
        fired = state.get(_COMPACTION_KEY)
        fired = fired if isinstance(fired, dict) else {}
        won = []
        for path, digest in entries:
            key = _doc_key(path, agent_id)
            if fired.get(key) == (digest or True):
                continue
            fired[key] = digest or True
            if late:
                fired[_carried_key(path, agent_id)] = True
            won.append(path)
        state[_COMPACTION_KEY] = fired
        return won

    written, won = update_json_locked(state_path(session_id), update)
    return won if written else [path for path, _ in entries]


def _carried_key(path, agent_id):
    return "doc_carried:" + str(path).replace("\\", "/") + _agent_suffix(agent_id)


def doc_was_carried(records, path, agent_id=""):
    """True when `records` (`doc_records`) show the unit at `path` delivered late in this window (`claim_docs(late=True)` writes the mark)."""
    return bool(records.get(_carried_key(path, agent_id)))


def add_pending(session_id, agent_id, entries):
    """Append `entries` (`{"path": repo-relative path, "root": the checkout that supplies its copy}`) to this agent's
    pending reference units, skipping a path already pending. A compaction clears them (`clear_compaction_keys`).
    True when the state was written; False when the lock timed out or the write failed, which the caller reports:
    a carried unit that cannot be recorded is lost."""
    suffix = _agent_suffix(agent_id)

    def update(state):
        held = state.get(REACH_PENDING_KEY)
        held = held if isinstance(held, dict) else {}
        queue = [e for e in held.get(suffix) or [] if isinstance(e, dict)]
        known = {e.get("path") for e in queue}
        for entry in entries:
            if entry["path"] not in known:
                queue.append({"path": entry["path"], "root": entry["root"]})
                known.add(entry["path"])
        held[suffix] = queue
        state[REACH_PENDING_KEY] = held
        return True

    return update_json_locked(state_path(session_id), update)[0]


def pending_state(session_id, agent_id=""):
    """`(units, faults)` the agent has waiting, from one read of the state file: its pending reference units in the order
    they were carried (`add_pending`) and the fault lines no value had room for (`add_pending_faults`)."""
    state = read_json_salvage(state_path(session_id))
    suffix = _agent_suffix(agent_id)
    held = state.get(REACH_PENDING_KEY)
    queue = held.get(suffix) if isinstance(held, dict) else None
    lines = state.get(REACH_FAULT_KEY)
    lines = lines.get(suffix) if isinstance(lines, dict) else None
    return ([dict(e) for e in queue or [] if isinstance(e, dict) and e.get("path") and e.get("root")],
            [line for line in lines or [] if isinstance(line, str) and line])


def read_pending(session_id, agent_id=""):
    """The agent's pending reference units, in the order they were carried; reads only."""
    return pending_state(session_id, agent_id)[0]


def add_pending_faults(session_id, agent_id, lines):
    """Keep the fault `lines` for this agent's next value with room, skipping a line already kept and holding at most
    `REACH_FAULT_KEEP` (the oldest go first). A compaction clears them (`clear_compaction_keys`). True when the state
    was written; False when the lock timed out or the write failed, which the caller reports."""
    suffix = _agent_suffix(agent_id)

    def update(state):
        held = state.get(REACH_FAULT_KEY)
        held = held if isinstance(held, dict) else {}
        queue = [line for line in held.get(suffix) or [] if isinstance(line, str)]
        queue += [line for line in dict.fromkeys(lines) if line not in queue]
        held[suffix] = queue[-REACH_FAULT_KEEP:]
        state[REACH_FAULT_KEY] = held
        return True

    return update_json_locked(state_path(session_id), update)[0]


def pop_pending_faults(session_id, agent_id=""):
    """Take the agent's kept fault lines out of the state and return them: the value that tells them is the only one that
    does, once. The caller puts back what it did not tell (`add_pending_faults`)."""
    suffix = _agent_suffix(agent_id)

    def update(state):
        held = state.get(REACH_FAULT_KEY)
        if not isinstance(held, dict) or not held.get(suffix):
            return []
        taken = [line for line in held.pop(suffix) if isinstance(line, str) and line]
        state[REACH_FAULT_KEY] = held
        return taken

    written, taken = update_json_locked(state_path(session_id), update)
    return taken if written and taken else []


def pop_pending(session_id, agent_id=""):
    """Take the agent's pending reference units out of the state and return them, so two events of one agent that run
    together never both deliver the same unit. The caller puts back what it did not deliver (`add_pending`)."""
    suffix = _agent_suffix(agent_id)

    def update(state):
        held = state.get(REACH_PENDING_KEY)
        if not isinstance(held, dict) or not held.get(suffix):
            return []
        taken = [e for e in held.pop(suffix) if isinstance(e, dict) and e.get("path") and e.get("root")]
        state[REACH_PENDING_KEY] = held
        return taken

    written, taken = update_json_locked(state_path(session_id), update)
    return taken if written and taken else []


def ladder_text_digest(path):
    """The digest of the ladder file at `path` as a load delivers it (line endings normalized), else None when it
    cannot be read. Every ladder load is keyed by it, and a reader compares it against the ladder it judges."""
    try:
        with open(path, "rb") as fh:
            return stdout_sha256(fh.read().decode("utf-8", errors="replace"))
    except (OSError, TypeError, ValueError):
        return None


def ladder_loads(state):
    """The ladder loads in this context window, oldest first: {digest of the text loaded: {"full": a whole-file
    Read, "tiers": the tiers a slice printed}}. Key "" holds a load whose text had no digest, which cannot be told
    stale. A record of the single-slot form reads as the oldest entry, under its digest."""
    loads = {}
    full, tiers = state.get(LADDER_READY_KEY) is True, state.get(LADDER_SLICE_KEY)
    tiers = [t for t in tiers if isinstance(t, str)] if isinstance(tiers, list) else []
    if full or tiers:
        legacy = state.get(LADDER_DIGEST_KEY)
        loads[legacy if isinstance(legacy, str) else ""] = {"full": full, "tiers": sorted(set(tiers))}
    raw = state.get(LADDER_LOADS_KEY)
    for digest, entry in (raw.items() if isinstance(raw, dict) else ()):
        if isinstance(digest, str) and isinstance(entry, dict):
            have, got = loads.pop(digest, {"full": False, "tiers": []}), entry.get("tiers")
            got = [t for t in got if isinstance(t, str)] if isinstance(got, list) else []
            loads[digest] = {"full": have["full"] or entry.get("full") is True,
                             "tiers": sorted({*have["tiers"], *got})}
    return loads


def record_ladder_load(state, digest, full=False, tiers=()):
    """Inside a state update: credit a load of the ladder text whose digest is `digest` (None: none could be read),
    as a whole-file Read when `full`, else for `tiers`. Each digest keeps its own credit and the newest
    DOCTRINE_DIGEST_CAP stay, so loads from two checkouts both stand. The single-slot keys stay as the older hook
    wrote them (the note above LADDER_SLICE_KEY)."""
    loads = ladder_loads(state)
    key = digest or ""
    have = loads.pop(key, {"full": False, "tiers": []})
    loads[key] = {"full": have["full"] or bool(full), "tiers": sorted({*have["tiers"], *tiers})}
    for oldest in list(loads)[:-DOCTRINE_DIGEST_CAP]:
        loads.pop(oldest)
    state[LADDER_LOADS_KEY] = loads


def mark_ladder_slice(session_id, tiers, clear_receipt_failure=False, digest=None):
    """Record that `model_registry.py for-role` printed these tiers into this context window; a compaction
    clears them. Accumulates across runs. `clear_receipt_failure` drops the last failed-delivery note in the
    same write, so a credit never leaves its session accusing a delivery that succeeded. `digest` is the
    `ladder_text_digest` of the ladder the slice was cut from. True when the record was written."""
    def update(state):
        record_ladder_load(state, digest, tiers=[t for t in tiers if isinstance(t, str)])
        if clear_receipt_failure:
            state.pop(LADDER_RECEIPT_FAILURE_KEY, None)
        return True

    written, _ = update_json_locked(state_path(session_id), update)
    return bool(written)


def normalize_stdout(text):
    """Stdout as both the producer and the delivered payload spell it: CRLF and lone CR become LF, and trailing
    whitespace goes, since the client trims a Bash result's final newline before delivering it."""
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n").rstrip()


def stdout_sha256(text):
    """The digest a `for-role` run stages and the Bash PostToolUse entry compares against delivery."""
    return hashlib.sha256(normalize_stdout(text).encode("utf-8")).hexdigest()


def stage_ladder_receipt(session_id, sha256, tiers, text="", ladder=None):
    """Stage the text a `for-role` run is about to deliver, with the tiers it credits and `ladder`, the
    `ladder_text_digest` of the ladder the run cut its slice from. The delivery hook
    (`model_ladder_gate.mark_loaded`) credits them when the run's own stdout appears whole inside the delivered
    output, so one command joined with `&&` cannot void a run that reached context; the text is what containment
    compares. Receipts are keyed by sha256: a later run stages beside an earlier one, and the earlier run's
    delivery still credits it. The newest LADDER_RECEIPT_CAP are kept. True when staged."""
    if not session_id or not sha256:
        return False

    def update(state):
        receipts = _ladder_receipts(state)
        receipts[sha256] = {"sha256": sha256, "text": normalize_stdout(text),
                            "tiers": sorted({t for t in tiers if isinstance(t, str)}),
                            "ladder": ladder, "at": time.time()}
        for stale in _newest_first(receipts)[LADDER_RECEIPT_CAP:]:
            receipts.pop(stale)
        state[LADDER_RECEIPT_KEY] = receipts
        return True

    written, _ = update_json_locked(state_path(session_id), update)
    return bool(written)


def consume_ladder_receipt(session_id, delivered=""):
    """Pop the staged receipt that `delivered` carries: the newest whose run text appears whole in it, else the
    newest staged one, so a delivery that carries none still records why it failed. None when none is staged.
    A delivery attempt consumes its receipt whether it credits or not: a second payload cannot retry the first
    one's stage."""
    delivered_text = normalize_stdout(delivered)

    def update(state):
        receipts = _ladder_receipts(state)
        ordered = _newest_first(receipts)
        match = next((key for key in ordered
                      if normalize_stdout(receipts[key].get("text")) and
                      normalize_stdout(receipts[key].get("text")) in delivered_text),
                     ordered[0] if ordered else None)
        if match is None:
            state.pop(LADDER_RECEIPT_KEY, None)
            return None
        receipt = receipts.pop(match)
        if receipts:
            state[LADDER_RECEIPT_KEY] = receipts
        else:
            state.pop(LADDER_RECEIPT_KEY, None)
        return receipt

    written, receipt = update_json_locked(state_path(session_id), update)
    return receipt if written and isinstance(receipt, dict) else None


def _ladder_receipts(state):
    """The staged receipts keyed by sha256. A receipt written before the keyed form was one dict that carried
    its own sha256."""
    raw = state.get(LADDER_RECEIPT_KEY)
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("sha256"), str):
        return {raw["sha256"]: raw}
    return {key: value for key, value in raw.items() if isinstance(value, dict)}


def _newest_first(receipts):
    return sorted(receipts, key=lambda key: receipts[key].get("at") or 0, reverse=True)


def fail_ladder_receipt(session_id, reason):
    """Record why a staged `for-role` delivery earned no credit, for the next deny to name. Cleared by a
    credited delivery and by a compaction. True when recorded."""
    def update(state):
        state[LADDER_RECEIPT_FAILURE_KEY] = {"reason": str(reason), "at": time.time()}
        return True

    written, _ = update_json_locked(state_path(session_id), update)
    return bool(written)


def ladder_receipt_failure(session_id):
    """The recorded reason the last `for-role` delivery earned no credit, else None. Reads only."""
    entry = read_json_salvage(state_path(session_id)).get(LADDER_RECEIPT_FAILURE_KEY)
    return entry.get("reason") if isinstance(entry, dict) else None


def fire_once_since_compaction(session_id, key):
    """True on the first ask for `key` since the session started or last compacted.

    A compacted session lost the earlier emission from its context, so the advisory has to
    land again; `clear_compaction_keys` is what re-arms it.
    """
    return _fire_once_under(session_id, key, _COMPACTION_KEY)


# Bytes of a transcript line per token of context it adds. Lines carry JSON framing, so this
# over-counts the pending tail, which errs toward the parent.
_TRANSCRIPT_BYTES_PER_TOKEN = 3
# How long an orchestrator may stay idle: Claude Code compacts an idle one-hour-cache session at 0.9 of
# the TTL (about 54 min, a server flag), so the session watcher's check-in and the longest background
# wait both end at 50 min, before that compaction and well inside the cache.
ORCHESTRATOR_CHECKIN_SECONDS = 3000
# A subagent's prompt cache lives 5 minutes (auto-memory archive_subagent_cache_ttl_measurement.md); 30 s of
# margin for the turn itself. A delegate's foreground wait and a message to a subagent both end inside it.
SUBAGENT_CACHE_WARM_SECONDS = 270
_TRANSCRIPT_TAIL_BYTES = 8_000_000
# A compacting context writes the row that triggers its compaction just before PreCompact fires (measured: 0 s
# at both Workflow-agent compactions), so a subagent transcript last written longer ago than
# this is not the one compacting.
SUBAGENT_LIVE_SECONDS = 15
# A parent mid-turn writes a row every few seconds; one silent this long is waiting, not compacting on its
# own trigger (measured: 130 s and 1,654 s of parent quiet at the two Workflow-agent compactions).
PARENT_QUIET_SECONDS = 30
# A live subagent this many times the parent's pending context marks the compaction as its own even while
# the parent writes, so a parent at its window beside a subagent near the same size stays the parent's.
SUBAGENT_OVER_PARENT = 1.25


def _pending_tokens(transcript_path, sidechain=False):
    """A context as its next call would send it: the input tokens of its last recorded API call, or the
    `postTokens` of a later `compact_boundary`, plus everything written after that row. None when the
    transcript is unreadable or holds neither. `sidechain=True` reads a subagent's own transcript, whose
    rows are all sidechain rows; the parent's count only its own rows."""
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - _TRANSCRIPT_TAIL_BYTES))
            lines = fh.read().splitlines()
    except (OSError, TypeError, ValueError):
        return None
    after = 0
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except ValueError:
            after += len(raw)
            continue
        if not isinstance(entry, dict) or bool(entry.get("isSidechain")) != sidechain:
            after += len(raw)
            continue
        post = ((entry.get("compactMetadata") or {}).get("postTokens")
                if entry.get("subtype") == "compact_boundary" else None)
        if isinstance(post, int) and not isinstance(post, bool):
            return post + after // _TRANSCRIPT_BYTES_PER_TOKEN
        usage = (entry.get("message") or {}).get("usage") if entry.get("type") == "assistant" else None
        if isinstance(usage, dict):
            sent = sum(int(usage.get(k) or 0) for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            return sent + (len(raw) + after) // _TRANSCRIPT_BYTES_PER_TOKEN
        after += len(raw)
    return None


def _live_subagents(transcript_path, now):
    """(last write time, path) of each of the session's subagent transcripts (`<session>/subagents/**/
    agent-*.jsonl` beside the parent's transcript) written in the last SUBAGENT_LIVE_SECONDS."""
    root = os.path.join(os.path.splitext(str(transcript_path))[0], "subagents")
    live = []
    for directory, _, names in os.walk(root):
        for name in names:
            if name.startswith("agent-") and name.endswith(".jsonl"):
                path = os.path.join(directory, name)
                try:
                    written = os.path.getmtime(path)
                except OSError:
                    continue
                if now - written <= SUBAGENT_LIVE_SECONDS:
                    live.append((written, path))
    return live


def is_subagent_payload(payload):
    """True when a PreCompact payload comes from a dispatched subagent, whose `session_id` and
    `transcript_path` are the parent's. A non-empty `agent_id` marks a subagent. Without it, an `auto`
    trigger marks a subagent when a subagent transcript was written after the parent's within
    SUBAGENT_LIVE_SECONDS, and either the parent has been quiet PARENT_QUIET_SECONDS or that
    subagent holds over SUBAGENT_OVER_PARENT times the parent's pending context.

    `subagent_compaction_rail.py` reads `agent_id` directly at SessionStart(compact), where there
    is no `trigger` for the fallback. At PreCompact, a compacting context writes its trigger row
    just before the hook fires, and a parent mid-turn keeps writing. The context window is not a
    test: the `autoCompactWindow` setting puts the parent's compaction anywhere from 100k to the
    model's window, a subagent's model may have another, and the status-line gauge measures against
    the model's window. With no `agent_id`, a manual trigger, no live subagent, or an unreadable
    transcript counts as the parent. A payload that is not an object also counts as the parent.
    """
    try:
        if str(payload.get("agent_id") or "").strip():
            return True
        transcript = payload.get("transcript_path")
        if payload.get("trigger") != "auto" or not transcript:
            return False
        now = time.time()
        parent_written = os.path.getmtime(transcript)
        newer = [path for written, path in _live_subagents(transcript, now) if written > parent_written]
        if not newer:
            return False
        if now - parent_written > PARENT_QUIET_SECONDS:
            return True
        parent = _pending_tokens(transcript)
        return parent is not None and any(
            (_pending_tokens(path, sidechain=True) or 0) > parent * SUBAGENT_OVER_PARENT for path in newer)
    except Exception:
        return False


def mark_subagent_precompact(session_id, at=None):
    """Record that PreCompact judged this session's compaction a subagent's (`is_subagent_payload`): the
    SessionStart(compact) hooks share the parent's session id and its payload carries no `agent_id`, so this mark
    is the fact that tells them the compaction is the subagent's. A parent compaction still in flight
    (`mark_parent_precompact`, not yet started) keeps it unset, so the parent's start never reads the subagent's.
    True when the mark was written."""
    session_id = str(session_id or "").strip()
    if not session_id:
        return False
    stamp = time.time() if at is None else at

    def update(state):
        if _parent_precompact_in_flight(state, stamp):
            return False
        state[_SUBAGENT_PRECOMPACT_KEY] = stamp
        return True

    written, changed = update_json_locked(state_path(session_id), update)
    return bool(written and changed)


def _parent_precompact_in_flight(state, now):
    """True while a parent's PreCompact mark is within SUBAGENT_PRECOMPACT_SECONDS: the same bound as the subagent's
    mark, because a parent's SessionStart can be lost the same way. A mark with no timestamp (an older hook wrote a
    bare True) is of unknown age and counts as in flight."""
    mark = state.get(_PARENT_PRECOMPACT_KEY)
    if isinstance(mark, bool) or not isinstance(mark, (int, float)):
        return bool(mark)
    return 0 <= now - mark <= SUBAGENT_PRECOMPACT_SECONDS


def mark_parent_precompact(session_id):
    """Record that PreCompact judged this session's compaction the parent's: drops a subagent's mark and keeps a
    subagent that compacts while this one is in flight from arming one for the parent's start."""
    session_id = str(session_id or "").strip()
    if not session_id:
        return

    def update(state):
        state.pop(_SUBAGENT_PRECOMPACT_KEY, None)
        state[_PARENT_PRECOMPACT_KEY] = time.time()
        return True

    update_json_locked(state_path(session_id), update)


def subagent_precompact(session_id, now=None):
    """True when a PreCompact within SUBAGENT_PRECOMPACT_SECONDS judged this session's compaction a subagent's.
    Every compaction fires PreCompact before its SessionStart, so the next one overwrites or drops the mark; the
    window bounds a mark whose SessionStart never came (the hook failed, or the client stopped)."""
    session_id = str(session_id or "").strip()
    if not session_id:
        return False
    stamp = read_json_salvage(state_path(session_id)).get(_SUBAGENT_PRECOMPACT_KEY)
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return False
    now = time.time() if now is None else now
    return 0 <= now - stamp <= SUBAGENT_PRECOMPACT_SECONDS


def clear_compaction_keys(session_id):
    """Re-arm every compaction-scoped advisory key, skill markers included, and stamp the clear's time. Called
    from `subagent_compaction_rail.py` at SessionStart(compact), when the new context begins: the old context
    keeps working between PreCompact and then, so PreCompact must not clear. The client writes the
    `compact_boundary` row after the SessionStart hooks finish, and with it the attachment of the skills it
    re-attaches. A skill re-attached whole and still current with its `SKILL.md` on disk regains its marker from
    that attachment (`skill_in_context`); the stamp keeps an attachment of an earlier compaction from counting.
    True when a key was cleared."""
    path = state_path(session_id)

    def update(state):
        fired = state.get(_COMPACTION_KEY)
        changed = any(key in state for key in _COMPACTION_CLEAR_KEYS if key != _COMPACTION_KEY)
        changed = changed or (isinstance(fired, dict) and bool(fired))
        for key in _COMPACTION_CLEAR_KEYS:
            state.pop(key, None)
        state[_COMPACTED_AT_KEY] = time.time()
        return changed

    written, changed = update_json_locked(path, update)
    return bool(written and changed)


def read_json_salvage(path, wait_s=1.0):
    """Return the dict at `path`. Salvages a torn file; returns {} when unrecoverable. A PermissionError (Windows,
    while another writer renames the file into place) is retried until `wait_s` passes: read as {}, live state such
    as an armed watcher vanished from the check that read it."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            with io.open(path, encoding="utf-8") as fh:
                raw = fh.read()
            break
        except PermissionError:
            if time.monotonic() >= deadline:
                return {}
            time.sleep(0.02)
        except (OSError, ValueError):
            return {}

    if not raw.strip():
        return {}

    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except ValueError:
        pass

    # Torn file: an interleaved write leaves a complete document followed by debris.
    # raw_decode stops cleanly at the end of the first one.
    try:
        loaded, _ = json.JSONDecoder().raw_decode(raw)
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def log_path(name, env_override=None):
    """`<CLAUDE_PROJECT_DIR or cwd>/logs/<name>`, or the path in `env_override` when that
    variable is set (proofs redirect their log this way)."""
    override = os.environ.get(env_override) if env_override else None
    if override:
        return override
    root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return os.path.join(root, "logs", name)


def replace_path(source, target, wait_s=10.0):
    """os.replace that waits out a reader holding the target: Windows refuses a rename onto a path another process
    holds open (WinError 5). Retry until `wait_s` passes, then raise."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def stat_present(paths):
    """[(path, os.stat_result)] for each of `paths` still present when statted, in the given order. Another process
    can remove a listed entry between the listing and its stat; that entry is skipped, never raised."""
    present = []
    for path in paths:
        try:
            present.append((path, os.stat(path)))
        except OSError:
            continue
    return present


def by_mtime(paths, newest_first=False):
    """The present entries of `paths` by modification time, oldest first, ties by path (`stat_present` skips the rest)."""
    ordered = sorted(stat_present(paths), key=lambda entry: (entry[1].st_mtime_ns, str(entry[0])),
                     reverse=newest_first)
    return [path for path, _ in ordered]


def append_jsonl_rotating(path, records, max_bytes=2_000_000, keep_lines=500):
    """Append one JSON line per record under the file's lock; once the file passes `max_bytes`
    (None: never), keep the newest `keep_lines` first (tail rotation via tempfile + rename).
    The lock is load-bearing: Windows emulates append mode with a seek then a write, so two
    unlocked appenders overwrite each other's tail and tear a row. A contended append waits for
    the lock rather than dropping its rows; returns False when the file or lock path cannot be
    written, never raises."""
    if not records:
        return True
    try:
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
    except OSError:
        return False
    lock = _acquire_json_lock(path, None)
    if lock is None and _file_lock is not None:
        return False
    try:
        if max_bytes is not None and os.path.exists(path) and os.path.getsize(path) > max_bytes:
            with io.open(path, encoding="utf-8", errors="replace") as fh:
                tail = fh.readlines()[-keep_lines:]
            fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".jsonl", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.writelines(tail)
            replace_path(tmp_path, path)
        with io.open(path, "a", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except (OSError, ValueError, TypeError):
        return False
    finally:
        _release_json_lock(lock)


def _acquire_json_lock(path, timeout=_LOCK_WAIT_SECONDS):
    # timeout=None waits until acquired: a JSONL append loses no row to contention, while a state
    # update keeps the fail-open wait so an advisory hook can still skip its write.
    if _file_lock is None:
        return None
    return _file_lock.acquire(path + ".lock", timeout)


def _release_json_lock(handle):
    if _file_lock is not None:
        _file_lock.release(handle)


def _dump(obj, fh, pretty):
    if pretty:
        json.dump(obj, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    else:
        json.dump(obj, fh, ensure_ascii=True)


def _write_json_atomic_unlocked(path, obj, raising=False, pretty=False):
    directory = os.path.dirname(path) or "."
    tmp_path = None
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            _dump(obj, fh, pretty)
        replace_path(tmp_path, path)
        return True
    except (OSError, ValueError, TypeError):
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if raising:
            raise
        return False


def _locked_or_raise(path, raising):
    lock_path = _acquire_json_lock(path)
    if not lock_path and raising:
        if _file_lock is None:
            raise RuntimeError("hooks/_file_lock.py did not load; %s cannot be locked" % path)
        raise TimeoutError("%s.lock held past %ss" % (path, _LOCK_WAIT_SECONDS))
    return lock_path


def update_json_locked(path, updater, raising=False, pretty=False, reader=None):
    """Run `updater(state)` under a per-file lock and atomically save its changes.

    Returns `(written, result)`. Failures return `(False, None)` and never raise, unless `raising`: then a lock
    timeout raises TimeoutError, and a write or updater error propagates. `pretty` is `write_json_atomic`'s format
    knob, for an authored file a reader opens: indent 2, non-ASCII kept, trailing newline. Without it the compact
    default replaces the file's own format on the first locked write. `reader(path)` supplies a strict
    transactional read when given; hooks keep the default salvage read. A reader error propagates without a write.
    """
    lock_path = _locked_or_raise(path, raising)
    if not lock_path:
        return False, None
    try:
        state = (reader or read_json_salvage)(path)
        try:
            result = updater(state)
        except Exception:
            if raising:
                raise
            return False, None
        if not _write_json_atomic_unlocked(path, state, raising, pretty):
            return False, None
        return True, result
    finally:
        _release_json_lock(lock_path)


def write_json_atomic(path, obj, raising=False, pretty=False):
    """Write `obj` to `path` via same-dir tempfile + rename. True on success.

    `raising` turns a lock timeout into TimeoutError and a write failure into its OSError. `pretty` is the record
    format: indent 2, non-ASCII kept, trailing newline.
    """
    lock_path = _locked_or_raise(path, raising)
    if not lock_path:
        return False
    try:
        return _write_json_atomic_unlocked(path, obj, raising, pretty)
    finally:
        _release_json_lock(lock_path)
