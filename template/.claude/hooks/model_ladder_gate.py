#!/usr/bin/env python3
"""Compaction-scoped ladder markers, and the doctrine check both dispatch hooks deny on.

dispatch_mechanism_guard (Workflow) and sidecar_dispatch_context (sidecar launches) deny a dispatch until the
orchestration skill and the ladder are in this context. Which other skills a brief's job follows is the briefing
session's judgment (orchestration §0 Governing skills); no reading of the brief decides it. The ladder is read in full, or printed as the per-tier slice
(`model_registry.py for-role <tier>...`) for every tier the call implies; a deny that reaches the session
carries the whole `for-role` text for every tier the registry claims and records them all in one write, and
names each missing tier with its dispatch consumer. A slice credits when the run's own stdout appears whole
inside the delivered output: the Bash PostToolUse entry (`--bash-credit`) compares against the text the run
staged, so a command joined with `&&` earns credit and one cut by a pipe, filter or redirect earns none.
Each recorded load is keyed by the digest of the text it delivered (the body of the SKILL.md read, or for a Skill
call the session project's copy, which the client delivers; the ladder file read; the ladder a `for-role` run or an
embedded deny cut from), and a checkout is credited by any load whose digest equals its own copy's, whichever
checkout or route delivered it. So a session moving between checkouts whose copies match loads the doctrine once, one
holding a copy the file has since left behind is denied until it reloads, and one that loaded two checkouts'
differing copies is current against each (`ladder_credit`, `_hook_state.skill_in_context`). The checkout judged, named by the deny and cut into
its embedded slice is the one the call runs in (`_root`), never the one the session started in. A deny names only
the load that can credit the checkout it gates: only a Skill delivery known to match that checkout's copy earns a
Skill route, so an unknown or differing delivery names the full Read of it (`skill_step`).
Class: process guard, blocking because the advisory that replaced it let the skip recur (instruction_quality §3)."""
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _checkout_root  # noqa: E402
from _shell_lex import is_python  # noqa: E402
from _hook_state import (fire_once_since_compaction, ladder_loads, ladder_text_digest, record_ladder_load,  # noqa: E402
                         mark_ladder_slice, read_json_salvage, state_path, update_json_locked, skill_in_context, consume_ladder_receipt, fail_ladder_receipt,
                         ladder_receipt_failure, normalize_stdout, skill_delivery_root, stdout_sha256)

SLICE_COMMAND = "python3 .claude/tools/model_registry.py for-role"
RELATIVE_PATH = Path(".claude") / "reference" / "model_ladder_evidence.md"
NOTICE_TAG = "[dispatch-prep]"
NOTICE_ONCE = "model_ladder_gate:advance_notice"


def _root(payload):
    """The checkout the call runs in: the harness root its `cwd` lies in when that root holds a ladder, else
    `CLAUDE_PROJECT_DIR`, else this process's cwd. A session started in one checkout and run from another (a
    worktree) carries the first in `CLAUDE_PROJECT_DIR`, so the call's own directory wins: the loads it can
    perform and the ladder its run will read are that checkout's (`_checkout_root.call_root` walks up from a
    subdirectory, and stops at a `.git`)."""
    data = payload if isinstance(payload, dict) else {}
    found = _checkout_root.call_root(data)
    if found is not None and (found / RELATIVE_PATH).is_file():
        return found.resolve()
    cwd = data.get("cwd")
    fallback = (cwd if isinstance(cwd, str) and cwd.strip() else "") or os.getcwd()
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or fallback).resolve()


def expected_path(payload):
    """The absolute ladder path a denial names as its next step, in the checkout the call runs in and printed
    absolute so a worktree cwd cannot misresolve it; a Read credits by the text's digest, never by the path."""
    return os.path.realpath(_root(payload if isinstance(payload, dict) else {}) / RELATIVE_PATH)


def _digest_under(root):
    return ladder_text_digest(Path(root) / RELATIVE_PATH)


def ladder_digest(payload):
    """The digest of the ladder file the session's next Read would deliver (line endings normalized), else None
    when there is none: a load records it, and a session whose recorded digest differs holds older text."""
    return _digest_under(_root(payload if isinstance(payload, dict) else {}))


NONE, STALE, CURRENT = "none", "stale", "current"
STALE_CAUSE = "the ladder file changed since this session loaded it"


class LadderCredit(NamedTuple):
    """`status` is NONE (no load since the session started or last compacted), STALE (every recorded load was cut
    from text the ladder file has since left behind, so it credits nothing) or CURRENT; `full` is a whole-file Read
    and `tiers` the tiers a slice printed, both empty unless CURRENT."""
    status: str
    full: bool
    tiers: frozenset

    def covers(self, tier):
        return self.full or tier in self.tiers


def ladder_credit(session_id="", root=None, state=None):
    """The one reading of a session's ladder loads, for every gate, notice and tool: its `LadderCredit` against the
    ladder file under `root` (default: `_root`, the checkout the call runs in), so a tool passes the checkout it
    reads. `state` is the session state a caller already holds, else it is read for `session_id`;
    unreadable state reads as NONE. Only the loads of that file's current text count, so loads of two checkouts'
    differing ladders each credit their own; a load with no digest cannot be told stale and stands."""
    if state is None:
        state = read_json_salvage(state_path(session_id or ""))
    loads = {digest: load for digest, load in ladder_loads(state).items() if load["full"] or load["tiers"]}
    if not loads:
        return LadderCredit(NONE, False, frozenset())
    now = _digest_under(root if root is not None else _root({}))
    held = [load for digest, load in loads.items() if digest in ("", now)]
    if not held:
        # No ladder under `root` (digest None) means no text was left behind, so the load cannot be told stale.
        return LadderCredit(NONE if now is None else STALE, False, frozenset())
    return LadderCredit(CURRENT, any(load["full"] for load in held),
                        frozenset(tier for load in held for tier in load["tiers"]))


def _full_read_succeeded(payload):
    covered = False
    for key in ('tool_response', 'tool_result'):
        response = payload.get(key)
        if not isinstance(response, dict):
            continue
        if response.get('is_error'):
            return False
        file = response.get('file') or {}
        if isinstance(file, dict):
            start, count, total = (file.get(k) for k in ('startLine', 'numLines', 'totalLines'))
            if all(type(n) is int for n in (start, count, total)):
                if start != 1 or total <= 0 or count < total:
                    return False
                covered = True
    ti = payload.get('tool_input') or {}
    bounded = ti.get('offset') is not None or ti.get('limit') is not None
    return covered or not bounded


def mark_loaded(payload):
    """Arm readiness from a delivery that reached context: a successful Read covering a whole ladder file (any
    checkout's, credited for that file's text), or a `for-role` run whose staged stdout appears whole inside the
    delivered output (credited for the ladder that run cut from). A Bash result that was piped, filtered,
    redirected, persisted, interrupted or failed credits nothing, and records why for the next deny."""
    if not isinstance(payload, dict):
        return False
    if payload.get("tool_name") == "Bash":
        return _credit_delivered_slice(payload)
    if payload.get("tool_name") != "Read":
        return False
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or not _full_read_succeeded(payload):
        return False
    raw_path = tool_input.get("file_path")
    if not isinstance(raw_path, str) or not raw_path:
        return False
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = _root(payload) / candidate
    try:
        actual = Path(os.path.realpath(candidate))
    except OSError:
        return False
    if [os.path.normcase(part) for part in actual.parts[-3:]] != [os.path.normcase(part) for part in RELATIVE_PATH.parts]:
        return False
    digest = ladder_text_digest(actual)
    if digest is None:
        return False

    def update(state):
        record_ladder_load(state, digest, full=True)
        return True

    written, marked = update_json_locked(state_path(payload.get("session_id") or ""), update)
    return bool(written and marked)


_MODEL_REGISTRY = re.compile(r"(?:^|[/\\])model_registry\.py$")
_EXIT_KEYS = ("exitCode", "exit_code", "code")


def _invokes_for_role(command):
    """True when a simple command in `command` runs `model_registry.py for-role`: a mention inside a quoted
    argument (`echo "python3 .../model_registry.py for-role"`) is not an invocation, so it cannot spend a
    receipt a real run staged."""
    for part in re.split(r"(?:&&|\|\||[;|&\n])", str(command or "")):
        try:
            tokens = shlex.split(part, posix=True)
        except ValueError:
            tokens = part.split()
        for index in range(len(tokens) - 2):
            if (is_python(tokens[index])
                    and _MODEL_REGISTRY.search(tokens[index + 1]) and tokens[index + 2] == "for-role"):
                return True
    return False


def _delivery_failure(response, receipt):
    """The reason this Bash result did not deliver the staged text, or None when it did."""
    if not isinstance(response, dict):
        return "the call returned no result object"
    if response.get("interrupted"):
        return "the call was interrupted"
    if response.get("persistedOutputPath"):
        return "the client persisted the output (persistedOutputPath) instead of delivering it"
    code = next((response[key] for key in _EXIT_KEYS if key in response), None)
    if isinstance(code, int) and not isinstance(code, bool) and code != 0:
        return "for-role exited %d" % code
    if response.get("isTruncated") or response.get("truncated"):
        return "the delivered output was truncated"
    delivered = normalize_stdout(response.get("stdout"))
    if not delivered.strip():
        return "the run delivered no output"
    run_text = normalize_stdout(receipt.get("text"))
    if run_text:
        if run_text not in delivered:
            return "the run's output is not in the delivered text (piped, filtered or redirected)"
        return None
    if stdout_sha256(delivered) != receipt.get("sha256"):
        return "the delivered text differs from the run's own output (piped, filtered or redirected)"
    return None


def _credit_delivered_slice(payload):
    """Credit the tiers a staged `for-role` receipt names, only for the stdout that reached context."""
    session_id = payload.get("session_id") or ""
    if not session_id or not _invokes_for_role((payload.get("tool_input") or {}).get("command")):
        return False
    response = payload.get("tool_response")
    delivered = response.get("stdout") if isinstance(response, dict) else ""
    receipt = consume_ladder_receipt(session_id, delivered or "")
    if not receipt:
        return False
    reason = _delivery_failure(payload.get("tool_response"), receipt)
    if reason:
        fail_ladder_receipt(session_id, reason)
        return False
    tiers = [tier for tier in receipt.get("tiers") or [] if isinstance(tier, str) and tier]
    ladder = receipt.get("ladder")
    if ladder is None:
        # A receipt staged before receipts named their ladder falls back to the hook's root, the one record it can
        # have.
        ladder = ladder_digest(payload)
    elif not isinstance(ladder, str) or not ladder:
        # No key can name the text it was cut from, and the no-digest key stands current under every checkout, so a
        # receipt naming no digest credits nothing rather than every root.
        fail_ladder_receipt(session_id, "the receipt's ladder is no digest")
        return False
    return bool(tiers and mark_ladder_slice(session_id, tiers, clear_receipt_failure=True, digest=ladder))


FAULT_NOTE = ("Dispatch doctrine check could not read its session state, so this call is allowed without it. "
              "Repair hooks/model_ladder_gate.py if this repeats.")


# The load steps the deny names and the post-compaction rule (`doctrine_rule`) states: one string per step.
# One string names both routes, since a caller cannot always tell which it holds: a delegate has no Skill tool, and
# a full SKILL.md Read records the same load (`skill_load_marker.py`). Only a Skill delivery known to match the
# gate's checkout credits a Skill route; an unknown or differing delivery names the Read alone (`SKILL_READ_STEP`).
SKILL_STEP = ('invoke Skill(skill="{name}"), or without the Skill tool Read `{path}` in full with the Read tool, '
              'no offset or limit ({rule})')
SKILL_READ_STEP = ('Read `{path}` in full with the Read tool, no offset or limit ({rule}): the copy this checkout '
                   'holds, which a Skill call does not deliver')
SLICE_STEP = 'print the doctrine for {which}: `' + SLICE_COMMAND + ' {tiers}` (orchestration §5)'
SLICE_BELOW_STEP = 'read the ladder slice for {which} below (orchestration §5)'
READ_STEP = 'Read `{path}` in full, no offset or limit (orchestration §5)'


def _delivery_root(payload):
    """The checkout a `Skill` call delivers from: this process's project when it has one, else the root the
    session's last Skill load recorded. None when neither is known, so no route is ruled out: a launcher child
    has no `CLAUDE_PROJECT_DIR`, and its cwd is the checkout it launches in, not the session's."""
    project = os.environ.get('CLAUDE_PROJECT_DIR')
    if project:
        return os.path.realpath(project)
    recorded = skill_delivery_root(payload.get('session_id') or '') if isinstance(payload, dict) else ''
    return os.path.realpath(recorded) if recorded else None


def _skill_delivers_elsewhere(name, root, payload):
    """True unless a Skill call is known to deliver the copy at `root`: the delivery root is known and is `root`, or
    both checkouts carry a `SKILL.md` whose bodies are equal. An unknown delivery root names the Read alone: a
    launcher child has no project env and its first deny has no prior Skill load to say where the client delivers
    from, so a Skill call would load the session's copy and the caller would have to be denied twice to learn the
    route that credits this checkout."""
    project = _delivery_root(payload)
    if not project:
        return True
    if os.path.normcase(project) == os.path.normcase(root):
        return False
    try:
        import _compaction_record
        here = _compaction_record.skill_file_digest(name, root)
        there = _compaction_record.skill_file_digest(name, project)
    except Exception:
        return True
    return here is None or there is None or here != there


def skill_step(name, payload, rule):
    """The one load step for skill `name` that credits this checkout: the Skill route and the full Read while a
    Skill call is known to deliver this checkout's copy (the same delivery root, or equal bodies), else only the
    Read, whose path is absolute so a worktree cwd cannot misresolve it."""
    root = os.path.realpath(_root(payload if isinstance(payload, dict) else {}))
    path = os.path.realpath(os.path.join(root, '.claude', 'skills', name, 'SKILL.md'))
    if _skill_delivers_elsewhere(name, root, payload):
        return SKILL_READ_STEP.format(path=path, rule=rule)
    return SKILL_STEP.format(name=name, path=path, rule=rule)


def _tier_phrase(tier, consumers):
    """`executor (fold)`: the missing tier and the call's labels that pin it, when the caller named them."""
    labels = consumers.get(tier) or []
    return "%s (%s)" % (tier, ", ".join(labels)) if labels else tier


def doctrine_rule(payload):
    """The whole dispatch-doctrine demand `doctrine_check` applies, for a line printed before any dispatch."""
    return ('Before the next dispatch, load each skill governing its brief and artifacts in this context '
            '(orchestration §0 Governing skills). The dispatch doctrine must also be in this context: the orchestration skill (a '
            'copy re-attached whole and still current with its SKILL.md on disk after the compaction counts), else '
            + skill_step('orchestration', payload, 'orchestration §0') + '; and, since each '
            'compaction clears the ladder, for a call whose jobs pin tiers, '
            + SLICE_STEP.format(which='each tier it pins', tiers='<tier>...')
            + '; for a call naming no tier, ' + READ_STEP.format(path=expected_path(payload)) + '.')


def _call_tiers(tiers):
    """(sorted tiers, {tier: [consumer label]}) from `tiers()`, which returns tiers or a {tier: labels} map; None when
    the call's tiers are unknown (no callable, an error, or no tier)."""
    try:
        got = tiers() if callable(tiers) else None
        consumers = ({t: [str(label) for label in labels or ()] for t, labels in got.items()}
                     if isinstance(got, dict) else {})
        named = {t for t in got or () if isinstance(t, str) and t}
    except Exception:
        return None
    return (sorted(named), consumers) if named else None


def _embedded_slice(session_id, payload):
    """The whole `for-role` text for every tier the call checkout's registry claims, recorded as loaded for all of
    them in one write, else None when it cannot be produced or recorded (the deny then names the command and
    records nothing). Both the cut and the recorded digest are the ladder under `_root(payload)`: the text printed
    is the doctrine that checkout's own `for-role` prints, and the credit is the one the re-issued call, judged
    against the same checkout, is met by. One write means a later call pinning a different tier is already
    covered. When the plan cannot be resolved or the ladder cut fails, the ladder alone is embedded: the same
    doctrine, minus the room lines, and the only text an unidentified session can be given."""
    root = _root(payload if isinstance(payload, dict) else {})
    ladder = root / RELATIVE_PATH
    try:
        tools = str(Path(__file__).resolve().parents[1] / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import model_registry
        data = model_registry.load(start=str(root))
        claimed = model_registry.claimed_tiers(data)
    except Exception:
        return None
    text = None
    try:
        text, ladder_error = model_registry.for_role_text(claimed, data=data, path=str(ladder),
                                                          session_id=session_id)
        if ladder_error:
            text = None
    except Exception:
        text = None
    if text is None:
        try:
            text = model_registry.ladder_slice(claimed, path=str(ladder), data=data)
        except Exception:
            return None
    try:
        digest = ladder_text_digest(ladder)
    except Exception:
        return None
    return text if digest and mark_ladder_slice(session_id, claimed, digest=digest) else None


def _skill_held(session_id, payload):
    return skill_in_context(session_id, 'orchestration', agent_id=payload.get('agent_id') or '',
                            transcript_path=payload.get('transcript_path'), root=str(_root(payload)))


def advance_notice(payload, tiers=None):
    """The earlier surface of `doctrine_check` (instruction_quality §3): one line naming the loads a dispatch will be
    denied for, so the deny is not the first place the agent meets them. `tiers` are the canonical tiers the written
    jobs pin, or None when they cannot be read: a known set names the `for-role` command for the ones not in context,
    as the deny would; an unknown one names the command's form. Empty when the orchestration skill and the ladder are
    both in context, for an unidentified session, and after the first line since the session started or last
    compacted. The caller supplies the moment (the first dispatch-prep signal of a window)."""
    session_id = payload.get('session_id') or ''
    if not session_id:
        return ''
    credit = ladder_credit(session_id, _root(payload))
    unmet = []
    if not _skill_held(session_id, payload):
        unmet.append(skill_step('orchestration', payload, 'orchestration §0'))
    stale = ' (%s)' % STALE_CAUSE if credit.status == STALE else ''
    if tiers and not credit.full:
        missing = [tier for tier in tiers if not credit.covers(tier)]
        if missing:
            unmet.append(SLICE_STEP.format(which='each tier the jobs pin', tiers=' '.join(missing)) + stale)
    elif not tiers and credit.status != CURRENT:
        unmet.append(SLICE_STEP.format(which='each tier the jobs pin', tiers='<tier>...') + stale)
    if not unmet or not fire_once_since_compaction(session_id, NOTICE_ONCE):
        return ''
    return '%s a dispatch is denied until you %s.' % (NOTICE_TAG, ' and '.join(unmet))


def doctrine_check(payload, tiers=None, embed_slice=False):
    """(deny reason, fault note) for a pinned dispatch. The reason names each doctrine not in this context, by its
    one load route: the orchestration skill (orchestration §0) and the ladder (orchestration §5). The step after
    the load is to check the call against them and re-issue it, because they exist to change the call. Both are
    observed state, never the route or pin they inform. A compaction clears the ladder, and the skill unless the
    client re-attached it whole (`_hook_state.skill_in_context` reads that attachment from the payload's transcript). A full SKILL.md Read marks the skill loaded
    too (skill_load_marker.py). Each deny names the load that credits this checkout: the Skill route and the full Read
    while a Skill delivery is known to deliver this checkout's copy, else the full Read alone (`skill_step`). State the lock cannot write fails open with the fault note
    (instruction_quality §16): no load could be recorded.

    The ladder is met by a full Read or by `model_registry.py for-role` for every tier the call implies.
    `tiers` is a zero-argument callable returning those canonical tiers, evaluated only when the full Read is
    absent. When it names none (absent, failing or empty) the call's tiers are unknown, so only the full Read meets
    the ladder; with tiers known and `embed_slice` True, the deny ends with the whole `for-role` text for every tier
    the registry claims and records them all in one write, so the re-issued call and a later call pinning a second
    tier both pass. Only a caller whose deny text reaches the session's context passes
    True: the record is a side effect, and a slice recorded but never delivered lets the next call pass without the
    doctrine in context. By default, and when the slice cannot be produced, the deny names the slice command and
    records nothing."""
    session_id = payload.get('session_id') or ''
    written, state = update_json_locked(state_path(session_id), dict)
    if not written:
        return None, FAULT_NOTE
    credit = ladder_credit(session_id, _root(payload), state)
    unmet, slice_text = [], None
    skill_held = _skill_held(session_id, payload)
    if not skill_held:
        unmet.append(skill_step('orchestration', payload, 'orchestration §0'))
    if not credit.full:
        needed = _call_tiers(tiers)
        if needed is None:
            unmet.append(READ_STEP.format(path=expected_path(payload)))
        else:
            needed, consumers = needed
            missing = [t for t in needed if not credit.covers(t)]
            if missing:
                named = ', '.join(_tier_phrase(tier, consumers) for tier in missing)
                slice_text = _embedded_slice(session_id, payload) if embed_slice else None
                unmet.append(SLICE_BELOW_STEP.format(which=named) if slice_text
                             else SLICE_STEP.format(which=named, tiers=' '.join(missing)))
    if not unmet:
        return None, None
    stale = credit.status == STALE and len(unmet) > (0 if skill_held else 1)
    causes = ((['is not in context since the session started or last compacted'] if not (stale and skill_held) else [])
              + (['is out of date: ' + STALE_CAUSE] if stale else []))
    reason = ('Dispatch DENIED: the dispatch doctrine ' + ' and '.join(causes) + '. '
              'Load it: ' + '; '.join(unmet) + '. Then check this call against it (route, jobs, '
              'models, efforts, reading) and re-issue it with any change it calls for.')
    failure = ladder_receipt_failure(session_id) if session_id else None
    if failure:
        reason += ' The last for-role run did not reach context: %s.' % failure
    if slice_text:
        reason += '\n\n' + slice_text
    return reason, None


def main(argv=None):
    """PostToolUse entry: `--bash-credit` credits the stdout a `for-role` run delivered, and prints nothing.
    Every other invocation does nothing, so the narrow entry never becomes a second dispatcher."""
    args = sys.argv[1:] if argv is None else list(argv)
    if "--bash-credit" not in args:
        return 0
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    mark_loaded(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
