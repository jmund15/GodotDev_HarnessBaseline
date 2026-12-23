#!/usr/bin/env python3
"""Check session-close evidence, not mentions of phase instructions.

A receipt is one status line per phase: its status, reason, the artifact it wrote and the time it recorded.
Completion is author-recorded, never a semantic audit, and Read/Skill/tool-success observations alone never prove that
a full phase finished. Default check is precommit; --stage final additionally checks commit, prints one line per
shared-checkout artifact the session changed (index, lock rows, model registry, composed settings) with its check's
result (`shared_artifact_lines`), each size past its recorded baseline (`size_readout`), how far the vault docs trail
the code (`docs_readout`), then the open worklog items this session added (`worklog_session_lines`); the lines report and leave the exit code to the phases.
--resume reports gaps without failing. --record stores one session-scoped receipt.
Two direct facts, never hashes, read a completed receipt as stale: friction rows that appeared after `autolearn`
recorded (`friction_rows_now` against the count the receipt stored), and a file the regression gate covers that
changed after `regression_gate` recorded (`newest_gate_input`). A fact that cannot be read prints an `unchecked:`
line and never fails the close.
A gated phase (`GATED`) skips only on `--predicate <file>`: the predicate object `close_predicates.py`
wrote for that stem, stored in the receipt. A false predicate is the skip; a true or null predicate ran
the phase, so its skip needs an in-body `--reason`. Every check, `--resume` included, re-evaluates each
false-predicate skip (`current_predicates`): a predicate now true or null, or one that cannot be
evaluated, makes the skip `stale-skip`, because the stored predicate file does not change when the
facts behind it do.
A completed commit_push needs the branch pushed (`[unpushed]` otherwise). A skipped commit_push stands only
while the unpushed range holds a commit whose Claude-Session trailer is not this session's
(`unpublished_peer_sessions`): Phase 7a's deferred push. Any other skip of a mandatory phase is invalid.
--plan evaluates every gated predicate in one call, writes `plan.json` beside the receipts, records each
false-predicate skip, and records each owner switch (`--no <switch> --quote "<the owner's words>"`) as a skip
holding the quote and the owner turn that holds it (`task_record`'s owner-turn lookup). Only the owner switches a
phase off: a switch outside `OWNER_SWITCHES`, a quote no owner turn of the session holds, or a delegate caller
refuses the whole call and records nothing. An owner skip is never re-evaluated as stale.
Retired: --refresh, --input and --depends (a receipt holds no hashes or dependencies), `--no reindex` and the
reindex phase (run `/reindex_search`), --current-inputs (use `review_ledger.py uncovered`).
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import datetime
from pathlib import Path

# (phase, command stem, mandatory) — mirrors commands/session_end.md, which owns the phase list.
PHASES = [
    ("0   Session digest",        "session_digest",        True),
    ("1   Session audit",         "session_audit",         True),
    ("2   Autolearn",             "autolearn",             True),
    ("3.6 Orchestration metrics", "orchestration_metrics", False),
    ("4   Sync subsystems",       "sync_subsystems",       False),
    ("5   Regression gate",       "regression_gate",       True),
    ("5.4 Roadmap atlas",         "roadmap_atlas",         False),
    ("5.5 Roadmap drift",         "update_roadmap",        False),
    ("5.6 Harness prune",         "harness_prune",         True),
    ("6   Worklog sweep",         "worklog",               True),
    ("7   Commit",                "commit_push",           True),
]
# A mandatory phase binds only where the project ships its command (`commands/<stem>.md`), as Phase 5.4 binds
# only with an atlas generator: a layer a project lacks ships no command, and the phase records blocked.

# Anchored to the project like `--repo`: a cwd-relative path from any other cwd reads as
# "artifact missing", a false red the exit code cannot distinguish from a real gap.
_PROJECT_DIR = os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
_HOOKS_DIR = os.path.join(os.path.dirname(_TOOLS_DIR), 'hooks')
if _HOOKS_DIR not in sys.path:
    sys.path.insert(0, _HOOKS_DIR)
from _checkout_root import harness_root  # noqa: E402
from _git_run import run as git_run  # noqa: E402
import close_predicates  # noqa: E402
import worklog  # noqa: E402

# Stems whose skip is decided by a `close_predicates.py` predicate; a skip with no stored predicate is invalid.
GATED = frozenset(close_predicates.PREDICATES)

# The phases the owner may switch off, by the word `/session_end --no-<word>` carries: each protects neither what
# lands nor what the next session or the ladder reads, except the audit, which the owner alone may drop for a close. A half names the worklog sweep's completion half alone.
OWNER_SWITCHES = {
    "audit": ("session_audit",),
    "autolearn": ("autolearn",),
    "sync": ("sync_subsystems",),
    "roadmap": ("roadmap_atlas", "update_roadmap"),
    "prune": ("harness_prune",),
    "worklog-completion": (),
}
# A retired name refuses and names its stand-in.
RETIRED_SWITCHES = {"reindex": "Phase 8 is gone: run `/reindex_search` when the index needs a refresh"}
RETIRED_PHASES = {"reindex_search": RETIRED_SWITCHES["reindex"]}
RETIRED_FLAGS = {
    "--refresh": "a receipt holds no hashes, so it never goes stale by content: record the phase again with --record",
    "--input": "a receipt holds no input hashes: record the phase with --record <stem> --status ... --reason ...",
    "--depends": "a receipt holds no dependencies: record the phase with --record <stem> --status ... --reason ...",
}
# The phases with no switch, and why: skipping one lands unreviewed or unverified work, or loses what the next
# session or the ladder reads.
ALWAYS_RUN = {
    "digest": "the digest always runs: the audit, autolearn and the recap read it",
    "ratings": "the dispatch record always runs: the ladder and the cost reports read it",
    "gate": "the regression gate always runs where its predicate says one is owed: it keeps unverified work from landing",
    "worklog": "the worklog re-gate always runs: an item this session added stays open only with a Do-now gate "
               "reason; --no-worklog-completion skips only the completion half",
    "commit": "commit, push and the state file always run: a close that skips them loses the session's work "
              "for the next session",
}

# Anchored at a path boundary so a fragment embedded in prose or a doc path cannot match, and
# phase_observations() skips any value that names a nested checkout — a peer checkout under
# `.claude/worktrees/` or `.claude/.cache/<name>-worktrees/` (e.g. baseline-worktrees)
# opening `commands/worklog.md` is not THIS session's phase.
_STEM = re.compile(
    r"(?<![A-Za-z0-9_.-])\.claude[\\/](?:commands|tools|scripts)[\\/](?:[A-Za-z0-9_-]+[\\/])*"
    r"([A-Za-z0-9_-]+)\.(?:md|py)(?![A-Za-z0-9_])")
_WORKTREE = re.compile(r"\.claude[\\/](?:worktrees|\.cache[\\/][\w.-]*worktrees)[\\/]")


def transcript_for(session, repo):
    """Require this project's exact or unique-prefix session identity, in the store of any checkout of
    `repo`: the session's own is the directory it was launched in, which `repo` may not be."""
    if not isinstance(session, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', session):
        return None
    import session_digest
    hits = session_digest.store_transcripts(session_digest.project_dirs(os.path.abspath(repo)), session, prefix=True)
    return str(hits[0]) if len(hits) == 1 else None


def phase_observations(path):
    """Stream actual assistant calls and joined results; keep observation types distinct."""
    observations = {stem: dict(accessed=False, invoked=False, tool_succeeded=False, completed=False)
                    for _, stem, _ in PHASES}
    pending = {}
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get('isSidechain'):
                continue
            message = rec.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if rec.get('type') == 'user' and block.get('type') == 'tool_result':
                    tool_id = block.get('tool_use_id')
                    stems = pending.pop(tool_id, ()) if isinstance(tool_id, str) else ()
                    if block.get('is_error', False) is False:
                        for stem in stems:
                            observations[stem]['tool_succeeded'] = True
                    continue
                if rec.get('type') != 'assistant' or block.get('type') != 'tool_use':
                    continue
                ti = block.get('input')
                if not isinstance(ti, dict):
                    continue
                stems = set()
                if str(block.get('name', '')).split('.')[-1] == 'Skill':
                    stem = ti.get('skill')
                    if isinstance(stem, str) and stem in observations:
                        observations[stem]['invoked'] = True
                        stems.add(stem)
                for key in ('file_path', 'command', 'pattern', 'path'):
                    value = ti.get(key)
                    if not isinstance(value, str) or _WORKTREE.search(value):
                        continue
                    for match in _STEM.finditer(value):
                        stem = match.group(1)
                        if stem in observations:
                            observations[stem]['accessed'] = True
                            stems.add(stem)
                if isinstance(block.get('id'), str):
                    pending.setdefault(block['id'], stems)
    return observations


def stems_seen(path):
    """Compatibility view: actual assistant accesses, never a completion signal."""
    return {stem for stem, observed in phase_observations(path).items() if observed['accessed']}


def session_id_of(path):
    """Claude Code names transcripts `<session-id>.jsonl`."""
    return os.path.splitext(os.path.basename(path))[0]


def _harness_prune_evidence_ok(receipt):
    for path in (receipt.get('evidence') or ()):
        try:
            with open(path, encoding='utf-8') as stream:
                text = stream.read()
        except OSError:
            continue
        sections = [re.search(r'^### ' + name + r'\s*$([\s\S]*?)(?=^### |\Z)', text, re.MULTILINE)
                    for name in ('Plans', 'Worktrees', 'Scratch')]
        if all(section and section.group(1).strip() for section in sections):
            return True
    return False


def _predicate_problem(phase, status, reason, predicate):
    """Why a receipt's predicate does not fit its phase and skip, or None."""
    if phase not in GATED:
        return '--predicate is for gated phases' if predicate is not None else None
    if predicate is None:
        return 'a gated phase skip needs --predicate' if status == 'skipped' else None
    if not isinstance(predicate, dict) or 'value' not in predicate or predicate['value'] not in (True, False, None):
        return 'predicate is not a close_predicates.py object'
    if status == 'skipped' and predicate['value'] is not False:
        text = str(predicate.get('predicate', '')).strip()
        if not str(reason).strip() or str(reason).strip() == text:
            return 'a skip after a true or null predicate needs an in-body reason, not the predicate text'
    return None


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def epoch_of(stamp):
    """Seconds since the epoch of a receipt's `recorded_at`."""
    return datetime.datetime.fromisoformat(stamp).timestamp()


def make_receipt(sid, phase, status, evidence_paths, reason, predicate=None, facts=None, now=None):
    """One receipt: the status line a phase leaves. `evidence_paths` are the artifacts the phase wrote, each of which
    must exist; `facts` are the direct facts read at record time (`record_facts`); `now` plants the clock."""
    if not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', sid):
        raise ValueError('receipt requires exact session identity')
    if not isinstance(phase, str) or phase not in {stem for _, stem, _ in PHASES} or status not in ('completed', 'skipped', 'blocked'):
        raise ValueError('unknown phase or receipt status')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('receipt needs a reason naming the result or skip predicate')
    problem = _predicate_problem(phase, status, reason, predicate)
    if problem:
        raise ValueError(problem)
    if status == 'completed' and not evidence_paths:
        raise ValueError('completed receipt needs result evidence')
    for path in evidence_paths:
        if not os.path.exists(path):
            raise ValueError('evidence does not exist: ' + str(path))
    receipt = dict(version=1, session_id=sid, phase=phase, status=status, reason=reason.strip(),
                   recorded_at=(now or _now()).isoformat(),
                   evidence=[os.path.abspath(path) for path in evidence_paths])
    if predicate is not None:
        receipt['predicate'] = predicate
    if facts:
        receipt['facts'] = facts
    return receipt


def receipt_status(receipt, sid):
    """The receipt's status as the file states it, or `unknown` when it is malformed, another session's or names an
    artifact that no longer exists. A receipt holds no hash, so its freshness is `fact_notes`'s two facts alone."""
    if not isinstance(receipt, dict) or type(receipt.get('version')) is not int or receipt.get('version') != 1 or receipt.get('session_id') != sid:
        return 'unknown'
    phase, status = receipt.get('phase'), receipt.get('status')
    if not isinstance(phase, str) or phase not in {stem for _, stem, _ in PHASES} or status not in ('completed', 'skipped', 'blocked'):
        return 'unknown'
    if not isinstance(receipt.get('reason'), str) or not receipt['reason'].strip():
        return 'unknown'
    evidence = receipt.get('evidence')
    if not isinstance(evidence, list) or not all(isinstance(path, str) for path in evidence):
        return 'unknown'
    if status == 'completed' and not evidence:
        return 'unknown'
    for path in evidence:
        if not os.path.isabs(path) or not os.path.exists(path):
            return 'unknown'
    if phase == 'harness_prune' and status == 'completed' and not _harness_prune_evidence_ok(receipt):
        return 'unknown'
    return status


def gated_skip_invalid(receipt):
    """A skipped gated receipt that stores no predicate, or a true or null one with no in-body reason."""
    predicate = receipt.get('predicate')
    return _predicate_problem(receipt.get('phase'), 'skipped', receipt.get('reason') or '', predicate) is not None


def current_predicates(stems, repo, sid, transcript):
    """The gated stems' predicates evaluated now, as `close_predicates.py` writes them."""
    live = sid == os.environ.get('CLAUDE_CODE_SESSION_ID')
    return close_predicates.evaluate(stems, close_predicates.Ctx(repo, sid, transcript, live))


def stale_skips(receipts, stems, repo, sid, transcript):
    """The stems whose false-predicate skip no longer holds: the predicate is now true or null, or unreadable."""
    rechecked = sorted(stem for stem in stems if stem in GATED and isinstance(receipts.get(stem), dict)
                       and receipts[stem].get('status') == 'skipped' and not receipts[stem].get('owner')
                       and isinstance(receipts[stem].get('predicate'), dict)
                       and receipts[stem]['predicate'].get('value') is False)
    if not rechecked:
        return set()
    try:
        now = current_predicates(rechecked, repo, sid, transcript)
    except Exception:  # noqa: BLE001 - an evaluator failure is a null predicate, so the phase runs
        return set(rechecked)
    return {stem for stem in rechecked
            if not isinstance(now, dict) or not isinstance(now.get(stem), dict) or now[stem].get('value') is not False}


def friction_rows_now(transcript):
    """The friction rows the transcript holds now, counted by `session_digest`'s own builder, or None when they
    cannot be counted."""
    try:
        import session_digest
        return len(session_digest._digest_dict(Path(transcript)).get('friction') or [])
    except Exception:  # noqa: BLE001 - an unreadable count is reported as unchecked, never as zero
        return None


def newest_gate_input(repo, sid, transcript):
    """(modification time, repo-relative path) of the newest file the session changed that the regression gate
    covers (`close_predicates.owing_files`), or None when it changed none. Raises when the scope cannot be read."""
    ctx = close_predicates.Ctx(repo, sid, transcript, sid == os.environ.get('CLAUDE_CODE_SESSION_ID'))
    owing, reason = close_predicates.owing_files(ctx)
    if owing is None:
        raise ValueError(reason)
    newest = None
    for rel in owing:
        try:
            stamp = os.stat(os.path.join(repo, rel)).st_mtime
        except OSError:  # a deleted file leaves no change to outrun the gate
            continue
        if newest is None or stamp > newest[0]:
            newest = (stamp, rel)
    return newest


def record_facts(stem, transcript):
    """The direct facts a receipt stores when it records: the friction rows `autolearn` dispositioned."""
    if stem != 'autolearn':
        return None
    rows = friction_rows_now(transcript)
    return {'friction_rows': rows} if rows is not None else None


def fact_notes(receipts, repo, sid, transcript):
    """({stem: note}, [unchecked line]): each completed receipt a direct fact now contradicts, and each fact that
    could not be read."""
    notes, unchecked = {}, []
    auto = receipts.get('autolearn')
    if (isinstance(auto, dict) and auto.get('status') == 'completed' and not auto.get('owner')
            and isinstance((auto.get('facts') or {}).get('friction_rows'), int)):
        now = friction_rows_now(transcript)
        if now is None:
            unchecked.append('unchecked: friction rows since autolearn recorded (the transcript could not be counted)')
        elif now > auto['facts']['friction_rows']:
            notes['autolearn'] = '%d friction rows appeared after it recorded' % (now - auto['facts']['friction_rows'])
    gate = receipts.get('regression_gate')
    if isinstance(gate, dict) and gate.get('status') == 'completed' and isinstance(gate.get('recorded_at'), str):
        try:
            newest = newest_gate_input(repo, sid, transcript)
            if newest and newest[0] > epoch_of(gate['recorded_at']):
                notes['regression_gate'] = '%s changed after the gate recorded' % newest[1]
        except Exception as error:  # noqa: BLE001 - a lost check is reported, never read as clean
            unchecked.append('unchecked: gated changes since the gate recorded (%s)' % error)
    return notes, unchecked


def required_phases(stage='precommit'):
    return [stem for _, stem, _ in PHASES if stage == 'final' or stem != 'commit_push']


def load_receipts(directory, sid):
    receipts = {}
    for _, stem, _ in PHASES:
        try:
            with open(os.path.join(directory, stem + '.json'), encoding='utf-8') as fh:
                receipt = json.load(fh)
            if isinstance(receipt, dict) and receipt.get('phase') == stem and receipt.get('session_id') == sid:
                receipts[stem] = receipt
        except (OSError, ValueError):
            pass
    return receipts


def land_prefix():
    """`adaptation.json` `land_prefix`, empty when the project has no land runner."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import adaptation
    finally:
        sys.path.pop(0)
    prefix = adaptation.load(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))).get('land_prefix')
    return prefix if isinstance(prefix, str) else ''


def published_ref(repo):
    """The ref HEAD's commits are published on: its upstream, or for a branch that tracks nothing (a lane) the
    remote's default branch, where a land puts them. None when the repo has neither."""
    for ref in ('@{u}', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main', 'refs/remotes/origin/master'):
        if git_run(['rev-parse', '--verify', '-q', ref], cwd=repo, timeout=30).returncode == 0:
            return ref
    return None


def unpushed_commits(repo):
    """Commits on HEAD that `published_ref` and every remote land branch (`land_prefix`) lack: an int, or None
    when the count cannot be read (no repo, no remote branch). Phase 7 runs /commit_push, and pushing is part of
    it; a land push hands the commits to the runner before the upstream moves. A commit whose patch a ref
    carries under another sha (a land replayed from a scratch worktree) counts as published."""
    land = land_prefix()

    def git(*a):
        return git_run(a, cwd=repo, timeout=60)
    try:
        base = published_ref(repo)
        if base is None:
            return None
        refs = [base]
        if land:
            r = git('for-each-ref', '--format=%(refname)', 'refs/remotes/*/' + land + '*')
            if r.returncode != 0:
                return None
            refs += r.text.split()
        unpublished = None
        for ref in refs:
            # The limit keeps an old land branch from comparing its patches against every commit since.
            r = git('cherry', ref, 'HEAD', base)
            if r.returncode != 0:
                return None
            plus = {line[2:] for line in r.text.splitlines() if line.startswith('+ ')}
            unpublished = plus if unpublished is None else unpublished & plus
            if not unpublished:
                return 0
    except (OSError, subprocess.SubprocessError):
        return None
    return len(unpublished)


def unpublished_peer_sessions(repo, transcript):
    """Claude-Session URLs on HEAD's unpushed commits other than this session's own: a push would publish
    them, the case `/session_end` Phase 7a defers to the last session out. None when the range or this
    session's own trailer cannot be read, so the skip fails closed."""
    own = {line.split(':', 1)[1].strip() for line in close_predicates.session_trailers(transcript)}
    if not own:
        return None
    try:
        base = published_ref(repo)
        if base is None:
            return None
        r = git_run(['log', '--format=%(trailers:key=Claude-Session,valueonly)', base + '..HEAD'],
                    cwd=repo, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return {line.strip() for line in r.text.splitlines() if line.strip()} - own


def phase_mandatory(stem, mandatory, project_dir=None):
    """Whether `stem` must end completed or skipped: its PHASES flag, unless it runs a command the project lacks."""
    if not mandatory:
        return mandatory
    return os.path.isfile(os.path.join(project_dir or _PROJECT_DIR, '.claude', 'commands', stem + '.md'))


# Shared-checkout artifacts a peer's next run reads, each with the path whose change in this session makes it the
# session's own (None: always listed, since a staged leftover is no commit). `lock rows` is judged by the findings
# `baseline_sync.py check --json` prints when it is not clean; the other checks are their tool's exit code.
SHARED_ARTIFACTS = (
    ('index', None),
    ('lock rows', re.compile(r'\.claude/baseline\.lock\.json')),
    ('model registry', re.compile(r'\.claude/reference/external_models\.json')),
    ('composed settings', re.compile(r'\.claude/settings(?!\.local\.json)(?:\.[A-Za-z0-9_-]+)?\.json')),
)
LOCK_FINDING_KEYS = ('layer_closure', 'layer_drift', 'unimported_layer_files')
# `baseline_sync.py check --json` took 26 s on this repo, the other checks under a second.
CHECK_TIMEOUT_SECONDS = 180


def _run_check(argv, repo):
    """(exit code, stdout) of one artifact check run in `repo`; OSError and a timeout propagate."""
    r = subprocess.run(argv, cwd=repo, capture_output=True, text=True, encoding='utf-8', errors='replace',
                       timeout=CHECK_TIMEOUT_SECONDS,
                       stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout


def artifact_changes(repo, sid, transcript):
    """(the repo-relative paths this session's commits and named dirty files touch, None) or (None, reason)."""
    try:
        return close_predicates.Ctx(repo, session=sid, transcript=transcript, live=True).git_changes()
    except Exception as error:  # an unreadable scope runs every check; it never reads as "nothing changed"
        return None, str(error)


def _artifact_verdict(name, repo, runner):
    """(state, detail) for one artifact: ok, FAIL, or unknown when the check could not run or be read."""
    tools = [sys.executable, os.path.join(_TOOLS_DIR, 'baseline_sync.py')]
    try:
        if name == 'index':
            rc, out = runner(['git', 'diff', '--cached', '--name-only'], repo)
            if rc != 0:
                return 'unknown', 'git diff --cached exit %d' % rc
            staged = [line for line in out.splitlines() if line.strip()]
            return ('FAIL', '%d path(s) staged: %s' % (len(staged), ', '.join(staged[:5]))) if staged \
                else ('ok', 'nothing staged')
        if name == 'lock rows':
            rc, out = runner(tools + ['check', '--json'], repo)
            try:
                payload = json.loads(out)
            except ValueError:
                return 'unknown', 'check --json exit %d printed no JSON' % rc
            if rc != 0 or not isinstance(payload, dict):
                return 'unknown', 'check --json exit %d' % rc
            found = [key for key in LOCK_FINDING_KEYS if payload.get(key)]
            return ('FAIL', 'check --json reports ' + ', '.join(found)) if found else ('ok', 'check --json: no finding')
        argv = ([sys.executable, os.path.join(_TOOLS_DIR, 'model_registry.py'), '--check'] if name == 'model registry'
                else tools + ['compose', '--check'])
        rc, out = runner(argv, repo)
        first = next((line.strip() for line in out.splitlines() if line.strip()), '')
        label = ' '.join(os.path.basename(a) for a in argv[1:])
        return ('ok', first or label + ' exit 0') if rc == 0 else ('FAIL', '%s exit %d: %s' % (label, rc, first))
    except (OSError, subprocess.SubprocessError) as error:
        return 'unknown', 'check could not run: %s' % error


def shared_artifact_lines(repo, changed, reason=None, runner=None):
    """One line per shared-checkout artifact the session changed (`SHARED_ARTIFACTS`), each with its check's result.
    `changed` None (its `reason` names why) means the session's scope is unknown, so every artifact is checked."""
    runner = runner or _run_check
    lines = ['shared-checkout artifacts this session changed:' if changed is not None else
             'shared-checkout artifacts: this session\'s changes are unreadable (%s), so every check ran:' % reason]
    for name, trigger in SHARED_ARTIFACTS:
        if changed is not None and trigger is not None and not any(trigger.fullmatch(p) for p in changed):
            continue
        state, detail = _artifact_verdict(name, repo, runner)
        lines.append('  [%s] %s — %s' % (state, name, detail))
    return lines


def worklog_session_lines(sid, repo):
    """The open worklog items `sid` added (`worklog.session_additions`): a count line, then one line per item
    with its Context, after any item line the parse cannot read (`worklog.unparsed_items`). A worklog that
    cannot be read reads unknown and names why."""
    try:
        text = worklog.read_text(str(worklog.vault_todo(repo) / worklog.WORKLOG_NAME))
    except (OSError, ValueError) as error:
        return ['worklog items this session added: unknown (%s)' % error]
    unread = worklog.unparsed_items(text.split("\n"))
    items = worklog.session_additions(text, sid)
    return (['worklog item lines the parse cannot read: %d' % len(unread)]
            + ['  - line %d: %s' % (number, line) for number, line in unread] if unread else []) + \
        ['worklog items this session added (open): %d' % len(items)] + \
        ['  - %s — %s' % (title, context) for title, context in items]


def render(path, sid, receipts=None, stage='precommit', repo=None):
    """Print observation and receipt status separately; every phase needs a disposition."""
    observations, receipts = phase_observations(path), receipts or {}
    print('session_end evidence — ' + sid)
    print('transcript: ' + os.path.basename(path))
    print('Completion is author-recorded; only two direct facts (friction rows, gated changes) read a receipt stale.')
    missing, resume_label = [], None
    stale = stale_skips(receipts, required_phases(stage), repo, sid, path)
    notes, unchecked = fact_notes(receipts, repo or harness_root(), sid, path)
    for label, stem, mandatory in PHASES:
        if stem not in required_phases(stage):
            continue
        mandatory = phase_mandatory(stem, mandatory, repo)
        receipt = receipts.get(stem)
        status = receipt_status(receipt, sid)
        if stem in GATED:
            if (status in ('skipped', 'unknown') and isinstance(receipt, dict)
                    and receipt.get('status') == 'skipped' and gated_skip_invalid(receipt)):
                status = 'invalid-skip'
            elif status == 'skipped' and stem in stale:
                status = 'stale-skip'
        elif status == 'skipped' and mandatory and not (
                stem == 'commit_push' and repo and unpublished_peer_sessions(repo, path)
                or isinstance(receipt, dict) and receipt.get('owner')):
            status = 'invalid-skip'
        # A commit receipt is complete only when the push landed; an unreadable count is not a push.
        if stem == 'commit_push' and status == 'completed' and repo and unpushed_commits(repo) != 0:
            status = 'unpushed'
        seen = observations[stem]
        if status == 'completed' and stem in notes:
            status = 'stale'
        note = notes.get(stem, '') if status == 'stale' else ''
        print(f'  [{status}] {label} ({stem}) — accessed={seen["accessed"]}, invoked={seen["invoked"]}'
              + (' — ' + note if note else ''))
        # A non-mandatory phase (the roadmap atlas, the subsystem sync) may end blocked without failing the close.
        if status not in ('completed', 'skipped') and not (status == 'blocked' and not mandatory):
            missing.append(label.strip())
            resume_label = resume_label or label
    for line in unchecked:
        print('  ' + line)
    return missing, resume_label


def size_readout(repo):
    """One line per size past its recorded baseline (`load_census.over_baseline`): a readout the close report
    prints, never a phase or a failure. An unreadable census reads unknown and names why."""
    try:
        import load_census
        from pathlib import Path
        report = load_census.build_report(Path(repo) / '.claude', profile_hooks_flag=False,
                                          need_budget_hooks=True)
        rows = load_census.over_baseline(report)
    except Exception as error:  # noqa: BLE001 - a readout never fails the close
        return ['sizes past their recorded baseline: unknown (%s)' % error]
    lines = ['sizes past their recorded baseline: %d' % len(rows)]
    for row in rows:
        files = ', '.join(row.get('files') or [])
        if row.get('error'):
            lines.append('  - %s: %s' % (row['budget'], row['error']))
        else:
            commit = row.get('baselineCommit')
            lines.append('  - %s: %s B, baseline %s B (+%s)%s%s' % (
                row['budget'], row['measured'], row['baseline'], row['delta'],
                ' — ' + files if files else '', ', baselineCommit ' + commit if commit else ''))
    return lines


def docs_readout(repo):
    """How far the vault docs trail the code (`doc_sync.py --line`): a readout, never a phase or a failure."""
    tool = os.path.join(repo, '.claude', 'tools', 'doc_sync.py')
    if not os.path.isfile(tool):
        return []
    done = subprocess.run([sys.executable, tool, '--line'], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding='utf-8', errors='replace')
    return done.stdout.splitlines() or ['docs: unknown (doc_sync.py exited %d)' % done.returncode]


def _owner_turn_holding(transcript, quote):
    """The id of the last owner turn of `transcript` whose text holds `quote`, or None."""
    import task_record
    turns = task_record._owner_turns(transcript)
    holders = task_record._condition_holders(turns or [], 'request', quote)
    return holders[-1] if holders else None


def plan_close(path, sid, repo, directory, switches, quote):
    """(exit code, lines) for `--plan`: refuse every bad switch at once and record nothing, else evaluate every gated
    predicate, write `plan.json`, record each false-predicate and owner skip, and list what runs."""
    from _prompt_provenance import in_delegate
    problems = []
    for word in switches:
        if word in RETIRED_SWITCHES:
            problems.append('--no-%s: retired: %s' % (word, RETIRED_SWITCHES[word]))
        elif word in ALWAYS_RUN:
            problems.append('--no-%s: %s' % (word, ALWAYS_RUN[word]))
        elif word not in OWNER_SWITCHES:
            problems.append('--no-%s: no such switch' % word)
    message_id = None
    if any(word in OWNER_SWITCHES for word in switches):
        if in_delegate({}, os.environ):
            problems.append('a delegate cannot switch a phase off: only the owner does')
        elif not (quote or '').strip():
            problems.append('an owner switch needs --quote with the owner\'s words that asked for it')
        else:
            message_id = _owner_turn_holding(path, quote.strip())
            if message_id is None:
                problems.append('no owner turn of this session holds the --quote text')
    if problems:
        return 2, (['REFUSED plan: ' + problem for problem in problems]
                   + ['accepts: --plan [--no <%s> ...] --quote "<the owner\'s words>"' % '|'.join(OWNER_SWITCHES),
                      'example: session_end_check.py --session <id> --plan --no prune --quote "skip the prune"'])
    predicates = current_predicates(sorted(GATED), repo, sid, path)
    owned = {stem for word in switches for stem in OWNER_SWITCHES[word]}
    owner = {'quote': quote.strip(), 'message_id': message_id} if switches else None
    plan = {}
    for _, stem, _ in PHASES:
        row = {'predicate': (predicates or {}).get(stem)} if stem in GATED else {}
        value = (row.get('predicate') or {}).get('value') if stem in GATED else True
        row['action'] = 'owner-skip' if stem in owned else ('skip' if value is False else 'run')
        if stem == 'worklog':
            row['halves'] = {'regate': 'run', 'completion': 'owner-skip' if 'worklog-completion' in switches else 'run'}
        plan[stem] = row
    if owner:
        plan['owner'] = owner
    os.makedirs(directory, exist_ok=True)
    _write_receipt(os.path.join(directory, 'predicates.json'), predicates or {})
    plan_path = os.path.join(directory, 'plan.json')
    _write_receipt(plan_path, plan)
    existing = load_receipts(directory, sid)
    lines = ['plan: ' + plan_path]
    for label, stem, _ in PHASES:
        row = plan[stem]
        if row['action'] == 'run':
            lines.append('  run %s (%s)%s' % (label, stem, ' halves %s' % json.dumps(row['halves']) if 'halves' in row else ''))
            continue
        if (existing.get(stem) or {}).get('status') in ('completed', 'blocked'):
            lines.append('  kept %s (%s): an earlier attempt already recorded it %s' % (label, stem, existing[stem]['status']))
            continue
        reason = ('owner skip: ' + owner['quote']) if row['action'] == 'owner-skip' else \
            str((row.get('predicate') or {}).get('predicate') or 'predicate false')
        receipt = make_receipt(sid, stem, 'skipped', [], reason, predicate=row.get('predicate'))
        if row['action'] == 'owner-skip':
            receipt['owner'] = owner
        _write_receipt(os.path.join(directory, stem + '.json'), receipt)
        lines.append('  %s %s (%s): %s' % (row['action'], label, stem, reason))
    return 0, lines


def _write_receipt(target, receipt):
    spec = importlib.util.spec_from_file_location('_close_state',
        os.path.join(_PROJECT_DIR, '.claude', 'hooks', '_hook_state.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not module.write_json_atomic(target, receipt):
        raise ValueError('receipt write failed')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
                    help="exact session id or unique prefix (default: active session; no newest fallback)")
    ap.add_argument("--repo", default=os.environ.get("CLAUDE_PROJECT_DIR") or harness_root())
    ap.add_argument("--transcript", help="path to a transcript JSONL (proofs only; skips discovery)")
    ap.add_argument("--resume", action="store_true",
                     help="print the table + RESUME AT line; always exits 0")
    ap.add_argument('--stage', choices=('precommit', 'final'), default='precommit')
    ap.add_argument('--receipts', help='session receipt directory')
    ap.add_argument('--record', metavar='STEM', help='phase stem: ' + ', '.join(stem for _, stem, _ in PHASES))
    ap.add_argument('--status', choices=('completed', 'skipped', 'blocked'))
    ap.add_argument('--evidence', action='append', default=[],
                    help='an artifact the phase wrote; it must exist, and a completed receipt needs one')
    ap.add_argument('--reason', default='')
    for flag in RETIRED_FLAGS:
        ap.add_argument(flag, nargs='?', const='', default=None, help=argparse.SUPPRESS)
    ap.add_argument('--predicate', metavar='FILE',
                    help='gated phases: the close_predicates.py output naming this stem; required to skip one')
    ap.add_argument('--current-inputs', metavar='PHASE',
                    help='retired: use review_ledger.py uncovered (session_end.md Phase 1)')
    ap.add_argument('--plan', action='store_true',
                    help='evaluate every gated predicate, record each skip, and list the phases that run')
    ap.add_argument('--no', action='append', default=[], metavar='SWITCH', dest='switches',
                    help='with --plan: a phase the owner switched off (%s)' % ', '.join(OWNER_SWITCHES))
    ap.add_argument('--quote', help="with --no: the owner's words that asked for the switch")
    a = ap.parse_args()

    for flag, stand_in in RETIRED_FLAGS.items():
        if getattr(a, flag.lstrip('-')) is not None:
            print('REFUSED: %s is retired: %s' % (flag, stand_in))
            return 2
    if a.record in RETIRED_PHASES:
        print('REFUSED: %s is retired: %s' % (a.record, RETIRED_PHASES[a.record]))
        return 2
    if a.record and a.record not in {stem for _, stem, _ in PHASES}:
        print('REFUSED: no such phase: %s' % a.record)
        print('accepts: --record <%s>' % '|'.join(stem for _, stem, _ in PHASES))
        print('example: session_end_check.py --session <id> --record session_digest --status completed '
              '--evidence <file> --reason "<observed result>"')
        return 2
    if a.current_inputs:
        print('retired: use review_ledger.py uncovered (session_end.md Phase 1)')
        return 2
    if (a.switches or a.quote is not None) and not a.plan:
        print('REFUSED: --no and --quote apply only with --plan')
        print('accepts: --plan [--no <%s> --quote "<the owner\'s words>"]' % '|'.join(OWNER_SWITCHES))
        print('example: session_end_check.py --session <id> --plan --no audit --quote "<the owner\'s words>"')
        return 2

    path = a.transcript or transcript_for(a.session, a.repo)
    if not path:
        print("No transcript found — phase invocation is UNKNOWN, never 'all ran'.")
        return 2

    sid = session_id_of(path)
    if a.transcript and ((a.session is not None and a.session != sid) or (a.record and not a.session)):
        print('REFUSED: --transcript requires matching exact session identity when supplied or recording.')
        return 2
    directory = a.receipts or os.path.join(a.repo, '.claude', 'scratch', 'session_end', sid)
    if a.plan:
        try:
            rc, lines = plan_close(path, sid, a.repo, directory, a.switches, a.quote)
        except (OSError, ValueError) as error:
            rc, lines = 2, ['REFUSED plan: ' + str(error)]
        print('\n'.join(lines))
        return rc
    receipts = load_receipts(directory, sid)
    if a.record:
        try:
            predicate = None
            if a.predicate:
                with open(a.predicate, encoding='utf-8') as stream:
                    named = json.load(stream)
                predicate = named.get(a.record) if isinstance(named, dict) else None
                if predicate is None:
                    raise ValueError('predicate file does not name ' + a.record)
            receipt = make_receipt(sid, a.record, a.status, a.evidence, a.reason, predicate,
                                   record_facts(a.record, path) if a.status == 'completed' else None)
            target = os.path.join(directory, a.record + '.json')
            if os.path.exists(target) and a.record not in receipts:
                raise ValueError('existing receipt has unknown or foreign ownership')
            _write_receipt(target, receipt)
        except (OSError, ValueError, KeyError) as error:
            print('REFUSED receipt: ' + str(error))
            return 2
        print('Recorded ' + a.record + ': ' + a.status)
        return 0
    missing, resume_label = render(path, sid, receipts, a.stage, a.repo)

    if a.stage == 'final' and not a.resume:
        changed, why = artifact_changes(a.repo, sid, path)
        print()
        print('\n'.join(shared_artifact_lines(a.repo, changed, why)))
        print('\n'.join(size_readout(a.repo)))
        print('\n'.join(docs_readout(a.repo)))
        print('\n'.join(worklog_session_lines(sid, a.repo)))

    print()
    if a.resume:
        if resume_label is None:
            print("RESUME AT: none — all checked phase receipts are current; re-run any phase "
                  "whose source scope or result evidence changes")
        else:
            print(f"RESUME AT: {resume_label.split()[0]}")
        return 0

    if missing:
        print(f"{len(missing)} phase(s) lack current completion or a valid conditional skip:")
        for m in missing:
            print(f"  - {m}")
        print("Finish the phase and record evidence, or record its specific blocker. A mention is not completion.")
        return 1
    print("All checked phases have current receipts; verify their stated scope before claiming full closeout.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
