"""Reference reach: declared references reach their reader at the decision, injected whole and recorded as delivered.

A reference declares in its frontmatter the decision it serves and the precursors that deliver it:

    ---
    decision: <one line>
    reach:
      - companion: instruction_quality
    ---

`declared` indexes those declarations; `units_for` returns the units a precursor's key calls for and the window does
not yet hold; `emit` joins whole units into what one hook value has room for and writes each emitted unit's delivery
record (`_hook_state.mark_doc_in_context`); `observe` logs, at a committing call, which declared units were in context.
Every key kind injects and none denies. This slice builds the `companion:` kind (a gated skill's load: a Skill call, a
whole `SKILL.md` Read, and the re-injection at SessionStart(compact)), the `path:` kind (a Read of a file matching a
declared glob), the `read:` kind (a Read of an artifact the harness writes, `read_artifact_kinds`) and the `event:` kind
(SessionStart(compact) while a task record is active) and the `artifact:` kind (a dispatch artifact's write,
`task_brief_facts`). A whole Read also
writes the delivery record of a declared reference (`record_read`), so a reference already read is not injected again.

A reference declaring `class: edit` (with `sections:`, the section range the edit gate's deny names) is one of the
edit gate's class references: the class map is their `path:` globs, and when several match one path the glob with the
longest literal prefix wins and a tie is unmapped (`class_reference`), for both the `path:` injection and the gate
(`harness_edit_skill_reminder.reference_for`).

A unit is `(path, decision, text, digest)`: its text is a head naming the decision and the path, then the reference
body whole (the declaration is routing data, so the frontmatter is not delivered). One value reaches the model whole up
to `HOOK_TEXT_CAP` characters (`amend_delivery.py`; measured in `work/overhaul/reference-reach-s0-probe.md`), so a
unit that does not fit what the cap leaves is never cut and writes no record: `emit` records it as pending for the
agent when a whole value could hold it, and `drain` (run by `hooks/reach_carry.py` at the agent's next hook events)
delivers pending units first, one value per event, each whole and once per window, marked late (`observe` logs it as
in context and late). A fault here is returned as data beside the member's context (`fault_text`, `emit` and `drain`'s
third value): `_hook_parts.join_contexts` tells the window once, where it fits, and the call goes ahead.
"""
import hashlib
import json
import os
import re
import sys
from collections import namedtuple
from functools import lru_cache

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_state  # noqa: E402
import _keyed_cache  # noqa: E402
import _reach_unit  # noqa: E402
from _hook_parts import CONTEXT_SEP, HOOK_TEXT_CAP, NL  # noqa: E402

Decl = namedtuple("Decl", "path decision keys size cls sections", defaults=("", ""))
Unit = namedtuple("Unit", "path decision text digest")

KINDS = ("companion", "artifact", "path", "read", "event")
# Where references live under a root's `.claude/`: the skills' own files (a skill's `reference/`) and the shared
# `reference/` directory. A skill's `SKILL.md` is the body a load delivers, never a reference unit.
SEARCH_DIRS = ("skills", "reference")
# The gated skill whose load precedes each committing call of a family (the observer reads `companion:` units of these).
FAMILY_COMPANIONS = {
    "launch": ("orchestration",),
    "worktree-retire": ("orchestration",),
    "harness-edit": ("instruction_quality",),
}
# Written beside the deliverables of a Workflow run, at the PostToolUse of its launch (`task_brief_facts`) and again by
# `tools/dispatch_result.py` for the ones it lands; both through `mark_workflow_results`. It names the deliverables:
# the sanitized job labels, each landing as `<label>.md` (`read_artifact_kinds`).
WORKFLOW_RESULT_MARKER = "workflow.results.json"
_UNSAFE_LABEL = re.compile(r"[^A-Za-z0-9._-]")  # the filename rule `workflows/dispatch.js` `spillPath` applies to a label
LOG_NAME = "reach_log.jsonl"
CACHE_NAME = "reach_declared_cache.json"
CACHE_ROOTS = 8  # checkouts whose declarations the cache keeps (the session project, its worktrees and a sibling)
LOG_KEEP_LINES = 5000

_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_KEY_ITEM = re.compile(r"^\s+-\s*([A-Za-z_]+)\s*:\s*(.+?)\s*$")
# Top-level scalar fields a declaration may carry beside `decision:` and `reach:`.
FIELDS = ("class", "sections")


def _unquote(value):
    value = value.strip()
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'" else value


def parse_declaration(text):
    """`(decision, keys, fields)` from a reference's frontmatter, or None when it declares no typed key. `keys` is a
    tuple of `(kind, value)` in file order; `fields` maps each `FIELDS` name the frontmatter sets to its value. An item
    whose kind is no known kind, or that has no value, declares nothing."""
    match = _FRONTMATTER.match(text)
    if not match:
        return None
    decision, keys, fields, in_reach = "", [], {}, False
    for line in match.group(1).splitlines():
        name = line.split(":", 1)[0]
        if line.startswith("decision:"):
            decision, in_reach = _unquote(line[len("decision:"):]), False
        elif name in FIELDS and ":" in line:
            fields[name], in_reach = _unquote(line.split(":", 1)[1]), False
        elif line.startswith("reach:"):
            in_reach = True
        elif in_reach:
            item = _KEY_ITEM.match(line)
            if item and item.group(1) in KINDS:
                keys.append((item.group(1), _unquote(item.group(2))))
            elif line.strip() and not line[0].isspace():
                in_reach = False
    return (decision, tuple(keys), fields) if keys else None


def read_text(path, errors="strict", newline=None):
    """The text of the file at `path`, or None when it cannot be read: the one reader the reach hooks share. `newline`
    and `errors` are `open`'s; a reference is read with `newline=""`, so its bytes are what its digest names."""
    try:
        with open(path, encoding="utf-8", errors=errors, newline=newline) as fh:
            return fh.read()
    except (OSError, UnicodeError):
        return None


def body_of(text):
    """`text` below its frontmatter, leading blank lines dropped: what a reference's unit delivers, since its
    declaration is routing data. The deny that embeds a class reference reads the same body."""
    match = _FRONTMATTER.match(text)
    return (text[match.end():] if match else text).lstrip("\r\n")


def _candidates(base):
    """`[(path, mtime_ns, size)]` of every `.md` under `base`'s `SEARCH_DIRS` that could declare a key (`SKILL.md` is
    a body, not a reference), sorted: one directory scan with the stat it returns."""
    found, pending = [], [os.path.join(base, sub) for sub in SEARCH_DIRS]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.name.endswith(".md") and entry.name != "SKILL.md":
                        info = entry.stat()
                        found.append((entry.path, info.st_mtime_ns, info.st_size))
        except OSError:
            continue
    return sorted(found)


def _cache_key(root):
    return os.path.normcase(os.path.abspath(str(root)))


def _cached(root, signature):
    """The declarations `declared` stored for `root` under `signature`, or None on any miss, fault or mismatch."""
    payload = _keyed_cache.get(CACHE_NAME, _cache_key(root), signature)
    try:
        return None if payload is None else [
            Decl(path, decision, tuple(tuple(key) for key in keys), size, cls, sections)
            for path, decision, keys, size, cls, sections in payload]
    except (ValueError, TypeError):
        return None


def _store(root, signature, found):
    """Remember `found` for `root` beside the `CACHE_ROOTS - 1` most recently stored other checkouts. A fault loses only
    the speed-up: the next call reads the tree again."""
    _keyed_cache.put(CACHE_NAME, _cache_key(root), signature, [list(decl) for decl in found], CACHE_ROOTS)


def declared(root):
    """`[Decl(path, decision, keys, size, cls, sections)]` for every reference under `root`'s `.claude/` that declares a key, sorted
    by repo-relative POSIX path. A file that cannot be read, or has no declaration, is absent. The result is cached
    in the hook-state directory under the signature of every candidate file's path, mtime and size, so a call over an
    unchanged tree reads no reference: the class map asks on every governed notice and deny, and a read of the whole
    tree costs about 25 ms."""
    found = []
    base = os.path.join(str(root), ".claude")
    candidates = _candidates(base)
    signature = hashlib.sha1(repr(candidates).encode("utf-8", "replace")).hexdigest()
    cached = _cached(root, signature)
    if cached is not None:
        return cached
    for full, _, _ in candidates:
        text = read_text(full, newline="")
        parsed = parse_declaration(text) if text is not None else None
        if parsed:
            rel = os.path.relpath(full, str(root)).replace("\\", "/")
            found.append(Decl(rel, parsed[0], parsed[1], len(text), parsed[2].get("class", ""),
                              parsed[2].get("sections", "")))
    found = sorted(found)
    _store(root, signature, found)
    return found


def companion_skills(root):
    """The skills that carry declared `companion:` units under `root`, sorted."""
    return sorted({value for decl in declared(root) for kind, value in decl.keys if kind == "companion"})


def _unit(root, decl):
    text = read_text(os.path.join(str(root), decl.path), newline="")
    digest = _hook_state.doc_digest(os.path.join(str(root), decl.path))
    if text is None or digest is None:
        return None
    return Unit(decl.path, decl.decision, "%s\n\n%s" % (_reach_unit.head(decl.decision, decl.path), body_of(text)), digest)


@lru_cache(maxsize=64)
def _glob(pattern):
    """The regex of a repo-relative POSIX glob: `**` crosses directories, `*` and `?` stay inside one."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _literal_prefix(pattern):
    return len(re.split(r"[*?]", pattern, maxsplit=1)[0])


def class_reference(decls, rel):
    """The `class: edit` declaration among `decls` whose `path:` glob matching the repo-relative POSIX `rel` has the
    longest literal prefix, or None when none matches or the longest is tied between two references (unmapped)."""
    best, best_len, tied = None, -1, False
    for decl in decls:
        if decl.cls != "edit":
            continue
        lengths = [_literal_prefix(value) for kind, value in decl.keys
                   if kind == "path" and rel and _glob(value).match(rel)]
        if not lengths:
            continue
        if max(lengths) > best_len:
            best, best_len, tied = decl, max(lengths), False
        elif max(lengths) == best_len:
            tied = True
    return None if tied else best


def _holds(decl, kind, wanted):
    """Whether `decl` declares `(kind, v)` for a wanted value: a `path:` key is a glob over the wanted path, every other
    kind an exact value. An empty wanted value matches nothing."""
    for key_kind, key_value in decl.keys:
        if key_kind != kind:
            continue
        if kind == "path":
            if any(w and _glob(key_value).match(w) for w in wanted):
                return True
        elif key_value in wanted:
            return True
    return False


def keyed(decls, kind, values):
    """The declarations among `decls` whose `reach:` list holds `(kind, value)` for a value in `values` (one value or
    an iterable; for `path` the declared value is a glob over the repo-relative path), in their order. A class
    reference rides a `path:` value only where it is that value's `class_reference`."""
    wanted = {values} if isinstance(values, str) else set(values)
    classed = [class_reference(decls, w) for w in wanted] if kind == "path" else []
    return [decl for decl in decls if _holds(decl, kind, wanted)
            and not (kind == "path" and decl.cls == "edit" and decl not in classed)]


def units_for(root, kind, values, session_id, agent_id="", decls=None):
    """The units of the declarations `keyed` returns for `(kind, values)` whose current bytes have no delivery record
    for this `(session, agent)`, in path order. An empty value matches nothing, so it reads no declaration. `decls` is
    `declared(root)` when the caller already holds it (a Read asks for two kinds), so one event walks the tree once."""
    wanted = [values] if isinstance(values, str) else list(values)
    if not any(wanted):
        return []
    matched = keyed(declared(root) if decls is None else decls, kind, wanted)
    if not matched:
        return []
    records = _hook_state.doc_records(session_id)
    units = []
    for decl in matched:
        if _hook_state.doc_held(records, decl.path, agent_id, root):
            continue
        unit = _unit(root, decl)
        if unit is not None:
            units.append(unit)
    return units


def whole_read(payload):
    """Whether a Read payload delivered its file whole: not an error, and either unbounded or a bounded Read whose
    response starts at line 1 and covers every line. A response that reports its lines must cover them."""
    tool_input = payload.get("tool_input") or {}
    bounded = tool_input.get("offset") is not None or tool_input.get("limit") is not None
    covered = None
    for key in ("tool_response", "tool_result"):
        response = payload.get(key)
        if not isinstance(response, dict):
            continue
        if response.get("is_error"):
            return False
        file = response.get("file")
        if isinstance(file, dict):
            start, count, total = (file.get(k) for k in ("startLine", "numLines", "totalLines"))
            if all(type(n) is int for n in (start, count, total)):
                covered = bool(covered) or (start == 1 and total > 0 and count >= total)
    return bool(covered) if (bounded or covered is not None) else True


def read_path(payload):
    """The native absolute path a Read named; a relative path resolves in the call's checkout."""
    import _checkout_root
    import _win_path
    path = _win_path.native_path(str((payload.get("tool_input") or {}).get("file_path") or ""))
    if path and not os.path.isabs(path):
        found = _checkout_root.call_root(payload)
        path = os.path.join(str(found) if found is not None else session_root(payload), path)
    return path


def rel_path(root, path):
    """`path` relative to `root` in POSIX form, or "" when it lies outside `root`."""
    try:
        rel = os.path.relpath(path, str(root)).replace("\\", "/")
    except ValueError:
        return ""
    return "" if rel == ".." or rel.startswith("../") else rel


_REFERENCE_FILE = re.compile(r"^(?P<root>.+)/(?P<rel>\.claude/(?:%s)/.+\.md)$" % "|".join(SEARCH_DIRS))


def record_read(session_id, agent_id, path, whole):
    """A whole Read of a declared reference writes its delivery record, so the references it declares are not injected
    on top of a copy the window already holds. A partial Read, a file outside `.claude/skills` and `.claude/reference`,
    `SKILL.md` and a file declaring no key write nothing. True when a record was written."""
    norm = str(path).replace("\\", "/")
    match = _REFERENCE_FILE.match(norm)
    if not whole or not match or os.path.basename(norm) == "SKILL.md":
        return False
    text = read_text(path, newline="")
    digest = _hook_state.doc_digest(path)
    if text is None or digest is None or parse_declaration(text) is None:
        return False
    _hook_state.mark_doc_in_context(session_id, match.group("rel"), agent_id, digest)
    return True


def mark_workflow_results(directory, labels, run_dir=""):
    """Merge the deliverables of the jobs `labels` into `directory`'s `WORKFLOW_RESULT_MARKER`, under the state file's
    one locked writer, so a Read of one of them is a `read: workflow-result` moment (`read_artifact_kinds`). The marker
    only speeds up a trigger, so a fault prints one stderr line and returns False: it never fails the caller. True
    when written."""
    names = sorted({_UNSAFE_LABEL.sub("_", str(label)) for label in labels if str(label).strip()})
    if not names:
        return False
    marker = os.path.join(str(directory), WORKFLOW_RESULT_MARKER)

    def merge(state):
        known = state.get("labels") if isinstance(state.get("labels"), list) else []
        state["labels"] = sorted(set(known) | set(names))
        if run_dir:
            state["runDir"] = str(run_dir)

    try:
        os.makedirs(str(directory), exist_ok=True)
        _hook_state.update_json_locked(marker, merge, raising=True)
    except Exception as exc:  # noqa: BLE001 - the marker is derived data: losing it costs only the trigger
        print("marker-unwritten %s: %s: %s" % (marker.replace("\\", "/"), type(exc).__name__, exc), file=sys.stderr)
        return False
    return True


def _is_marked_deliverable(directory, name):
    """Whether the file `name` in `directory` is a deliverable its `WORKFLOW_RESULT_MARKER` names: `<label>.md`, or the
    `<label>.reply.md` the tool keeps beside it."""
    stem, suffix = os.path.splitext(name)
    marker = os.path.join(directory, WORKFLOW_RESULT_MARKER)
    if suffix.lower() != ".md" or not stem or not os.path.isfile(marker):
        return False
    try:
        labels = json.loads(read_text(marker) or "").get("labels")
    except (ValueError, AttributeError):
        return False
    labels = labels if isinstance(labels, list) else []
    return stem in labels or (stem.endswith(".reply") and stem[:-len(".reply")] in labels)


def read_artifact_kinds(path):
    """The `read:` values of a file the harness writes, in order, or (): `main-check-report` (under the main check's
    run directory, `.claude/scratch/main_check/<run>/`), `workflow-result` (under a Workflow run's
    `subagents/workflows/<run>/`, or a deliverable a `WORKFLOW_RESULT_MARKER` beside it names: the launch writes the
    marker, and the Read that consumes a result names a file under the job's own spillDir), `job-output` (beside a
    fan-out job's `.stream`, or in an out dir holding the native handoff `native.jobs.json`). A marked deliverable in a
    native out dir is both a job's output and a Workflow result, so it carries both."""
    norm = str(path).replace("\\", "/")
    if "/.claude/scratch/main_check/" in norm:
        return ("main-check-report",)
    if "/subagents/workflows/" in norm:
        return ("workflow-result",)
    directory, name = os.path.split(norm)
    stem = name.rsplit(".", 1)[0]
    kinds = []
    if stem and (os.path.isfile(os.path.join(directory, stem + ".stream"))
                 or os.path.isfile(os.path.join(directory, "native.jobs.json"))):
        kinds.append("job-output")
    if _is_marked_deliverable(directory, name):
        kinds.append("workflow-result")
    return tuple(kinds)


def task_record_active(session_id, root):
    """Whether the session has an active task record (`tools/task_record.py`) in the store `root` uses."""
    tools = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import task_record
    return task_record.active(session_id, directory=task_record.record_dir(str(root))) is not None


def fit(lengths, room):
    """The indices of the units of `lengths` that go into one value of `room` characters: first fit in order, with the
    separator between units, a unit that does not fit skipped and a later, smaller one that fits kept. The emitter and
    the census (`values_needed`) pack with this one rule."""
    kept, used = [], 0
    for index, length in enumerate(lengths):
        need = length + (len(CONTEXT_SEP) if kept else 0)
        if used + need <= room:
            kept.append(index)
            used += need
    return kept


def values_needed(lengths, cap=HOOK_TEXT_CAP):
    """How many values of `cap` characters carry units of `lengths`, as the carry delivers them (`fit` per value, the
    remainder drained into the next). A unit wider than `cap` fits no value and is not counted: it is over the cap."""
    left, values = [n for n in lengths if n <= cap], 0
    while left:
        taken = set(fit(left, cap))
        left = [n for index, n in enumerate(left) if index not in taken]
        values += 1
    return values


def _split(units, room):
    """`(kept, rest)`: the units of `units` that `fit` `room` characters joined by the separator, and the ones that did not."""
    taken = set(fit([len(unit.text) for unit in units], room))
    return ([unit for index, unit in enumerate(units) if index in taken],
            [unit for index, unit in enumerate(units) if index not in taken])


def _claim(session_id, agent_id, units, late=False):
    """The units of `units` whose delivery record this call wrote (`_hook_state.claim_docs`, for `late` also their
    carried mark). A unit a concurrent event of the agent claimed first is not returned, so it is delivered once."""
    if not units:
        return []
    won = set(_hook_state.claim_docs(session_id, agent_id, [(unit.path, unit.digest) for unit in units], late))
    return [unit for unit in units if unit.path in won]


def _record_pending(session_id, agent_id, units, roots):
    """The fault line (`fault_text`) for `units` that could not be recorded as pending for the agent, `roots[path]`
    naming the checkout of each, or "" when they were recorded or none remains. A carried unit that cannot be recorded is
    lost, so the caller hands the line to the dispatcher (`_hook_parts.join_contexts`) beside its context."""
    if not units or _hook_state.add_pending(session_id, agent_id,
                                            [{"path": unit.path, "root": roots[unit.path]} for unit in units]):
        return ""
    return fault_text(RuntimeError("the hook state could not be written"), "carried reference units were lost")


def defer(session_id, agent_id, units, roots):
    """The fault line for `units` an emitter did not deliver, as `_record_pending` returns it. The units are recorded as
    pending in one write and claimed by none: past the dispatcher's deadline an emitter defers what it would have
    delivered, and `drain` delivers it at the agent's next event. A unit wider than a whole value is dropped as `emit`
    drops it."""
    return _record_pending(session_id, agent_id, [unit for unit in units if len(unit.text) <= HOOK_TEXT_CAP], roots)


def emit(session_id, agent_id, units, root, merged_size):
    """`(text, kept, fault)`: the whole units that fit `HOOK_TEXT_CAP - merged_size` characters (`merged_size` is
    `_hook_parts.merged_size` of the contexts already in the dispatcher's value, which counts the separator this text
    sits behind), joined by that module's separator, each with its delivery record written by one atomic claim, so an
    event that raced this one to a unit leaves it to that event. No unit is cut. A unit that does not fit this value but
    fits a whole one is recorded as pending for the agent (`drain` delivers it at a later event); one wider than a whole
    value could never be delivered and is dropped. When the pending record cannot be written the lost units are named in
    `fault` (else ""), data for the dispatcher to tell where it fits; it never displaces a unit."""
    kept, rest = _split(units, HOOK_TEXT_CAP - merged_size)
    claimed = _claim(session_id, agent_id, kept)
    return CONTEXT_SEP.join(unit.text for unit in claimed), claimed, defer(
        session_id, agent_id, rest, {unit.path: str(root) for unit in rest})


def drain(session_id, agent_id, merged_size):
    """`(text, kept, fault)`: the agent's pending units that fit one value behind `merged_size` characters, whole, in the
    order they were carried, each recorded as delivered late by one atomic claim. A pending unit whose reference is gone
    or whose current bytes the window already holds is dropped, so a unit is never delivered twice; the ones that did not
    fit stay pending for the next event, one wider than a whole value is dropped as `emit` drops it, and when that
    put-back cannot be written `fault` names them (else ""). `fault` also carries, once, the lines an earlier value had no
    room for (`_hook_parts.join_contexts` keeps them), which the dispatcher's join tells where it fits. Reads nothing
    but the state file when nothing is pending."""
    waiting, stored = _hook_state.pending_state(session_id, agent_id)
    if not waiting and not stored:
        return "", [], ""
    told = _hook_state.pop_pending_faults(session_id, agent_id) if stored else []
    taken = _hook_state.pop_pending(session_id, agent_id) if waiting else []
    if not taken:
        return "", [], NL.join(told)
    try:
        due, roots, trees = [], {}, {}
        records = _hook_state.doc_records(session_id)
        for entry in taken:
            if entry["root"] not in trees:
                trees[entry["root"]] = declared(entry["root"])
            decl = next((d for d in trees[entry["root"]] if d.path == entry["path"]), None)
            if decl is None or _hook_state.doc_held(records, decl.path, agent_id, entry["root"]):
                continue
            unit = _unit(entry["root"], decl)
            if unit is not None:
                due.append(unit)
                roots[unit.path] = entry["root"]
        kept, rest = _split(due, HOOK_TEXT_CAP - merged_size)
        fault = defer(session_id, agent_id, rest, roots)
        claimed = _claim(session_id, agent_id, kept, late=True)
    except Exception:
        _hook_state.add_pending(session_id, agent_id, taken)
        if told:
            _hook_state.add_pending_faults(session_id, agent_id, told)
        raise
    return CONTEXT_SEP.join(unit.text for unit in claimed), claimed, NL.join(told + ([fault] if fault else []))


def session_root(payload):
    """The checkout the client reads a Skill call's copy from: the session project, else the payload's cwd."""
    import _win_path
    return _win_path.native_path(os.environ.get("CLAUDE_PROJECT_DIR") or (payload or {}).get("cwd") or os.getcwd())


def fault_text(exc, lost):
    """The advisory line for a lost delivery `lost` that raised `exc`. A member returns it as data beside its context
    (`fault` in its result); `_hook_parts.join_contexts` tells it where it fits, once per window, and the call goes ahead."""
    return ("[reach] %s (%s: %s). Repair .claude/hooks/_reach.py; the call itself went ahead."
            % (lost, type(exc).__name__, exc))


def _call_root(family, payload):
    """The checkout whose copy the call reads: the governing checkout of a harness file for an edit, else the call's own."""
    import _checkout_root
    if family == "harness-edit":
        import harness_edit_skill_reminder
        governing = harness_edit_skill_reminder.governing_root(
            str((payload.get("tool_input") or {}).get("file_path") or ""))
        if governing:
            return governing
    found = _checkout_root.call_root(payload)
    return str(found) if found is not None else session_root(payload)


def _launch_keys(payload):
    """The `artifact:` keys of the fields the files a launch names carry (`_reach_artifact.launch_artifacts`)."""
    import _reach_artifact
    found = set()
    for path, text in _reach_artifact.launch_artifacts(payload):
        found |= _reach_artifact.fields(path, text)
    if "rows" in found:  # only a rows artifact can fire the lean field, so no other launch reads the posture
        found = _reach_artifact.due_fields(found, _reach_artifact.session_is_lean(str(payload.get("session_id") or "")))
    return [("artifact", field) for field in sorted(found)]


def observe(family, payload):
    """Append `{session, window, agent, call, family, keys, units: [{path, in_context, keys, late?}]}` to the reach log
    and return the row; `late` is set on a unit a later event carried (`drain`), which counts as delivered. `keys` are the
    `companion:` keys of the family's gated skill (`FAMILY_COMPANIONS`) and, for a launch, the `artifact:` keys of the files
    it names, kept to those some declared unit holds; `units` every declared unit under them with whether this window holds
    its current bytes and which of the row's keys it declares. A call whose keys declare no unit is returned, never logged:
    it has nothing to deliver and nothing to count. Prints nothing and never denies."""
    session_id = str(payload.get("session_id") or "")
    agent_id = str(payload.get("agent_id") or "")
    root = _call_root(family, payload)
    keys = [("companion", skill) for skill in FAMILY_COMPANIONS[family]]
    if family == "launch":
        keys += _launch_keys(payload)
    decls = [decl for decl in declared(root) if not set(keys).isdisjoint(decl.keys)]
    keys = [key for key in keys if any(key in decl.keys for decl in decls)]
    records = _hook_state.doc_records(session_id)
    row = {
        "session": session_id,
        "window": _hook_state.compaction_window(session_id),
        "agent": agent_id,
        "call": {"tool": payload.get("tool_name"), "id": payload.get("tool_use_id")},
        "family": family,
        "keys": [list(key) for key in keys],
        "units": [dict({"path": decl.path, "in_context": _hook_state.doc_held(records, decl.path, agent_id, root),
                        "keys": [list(key) for key in keys if key in decl.keys]},
                       **({"late": True} if _hook_state.doc_was_carried(records, decl.path, agent_id) else {}))
                  for decl in decls],
    }
    if row["units"]:
        _hook_state.append_jsonl_rotating(os.path.join(_hook_state.state_dir(), LOG_NAME), [row],
                                          keep_lines=LOG_KEEP_LINES)
    return row
