#!/usr/bin/env python3
"""Per-agent cost/latency accounting for this session's Workflow runs.

Joins the harness's own records -- no hand-maintained pin maps:
  <session>/workflows/<runId>.json   -> runId, workflowName, script, logs,
                                        workflowProgress[] (agentId, label, model, phase)
  <session>/subagents/workflows/<runId>/agent-<id>.jsonl -> per-turn token usage

`effort` is not recorded by the harness. Resolution order:
  1. a `PINS {...}` line in the run's logs[]  (the sanctioned convention --
     `log('PINS ' + JSON.stringify({label: effort, ...}))`)
  2. a literal `effort:` inside an `agent()` opts object that also carries a
     literal `label:`  (works only for non-data-driven dispatch)
  3. '?' -- reported as unresolved; name it when archiving.

Cost is normalized to base-input-token equivalents (fresh input x1, output x5,
cache-write x1.25, cache-read x0.1) so EFFORT rungs are comparable in one number.
`turns` counts API calls, deduplicated by `message.id` -- see agent_usage(). That figure
weights token types but not the model, so it measures VOLUME: across models it is
not a quota figure, because plan quota is billed per model. `qcost` applies the
per-model quota weight (registry list price relative to sonnet, see quota_weight) for
cross-model calls; it is None for any model with no weight, and the report names those
rather than defaulting them to 1.0. `list_usd` is the row's list-price USD through
`model_registry.price_run`; `cost_usd` is money SPENT, None for a plan-quota run.

Sidecar runs are a SECOND SOURCE read from exact `-R` records named by assistant
launch calls in this session's transcript. They surface side-by-side and are NEVER
merged into Workflow tables: their cost is transport-specific and their effort is
a requested vendor coordinate, not an Anthropic rung. The global spend ledger has
no Claude Code session id, so only explicit `--sidecar-all` reports it and that mode
never archives. Dedup reuses the run ledger via the synthetic run id
`sidecar-<timestamp>-<label>`.

Each review seat row joins the review ledger before it archives (`attach_review_ledger`): it gains
`author_model`, `domain` (`triage.domain_keys`), `review_stage` and `ledger_join`
(`joined`, `absent` or `unreadable`), and the report prints one line with the three counts.

`--archive` appends the session's dispatches. A completed job nobody rated is `clean` (accepted, no remark);
one that did not complete is `unrated`. Re-appending an already-archived run is a no-op (duplicates would
silently skew the archive summary), and an unresolved '?' pin is refused rather than persisted -- such a record
cannot feed Effort Calibration. Reports (`metrics_report.py`) import this module and never append.

A rating is for what was wrong: corrected (defects), reworked (rework) or thrown away (discarded). It writes
that job's archive row at once, replacing the row an earlier call archived. An optional shape judgment is
separate: over (less width or a cheaper model would deliver the same result) or under (the result needed
more). Aggregate over-pin candidates remain comparisons to judge, not pin decisions.
Legacy verdict words (right-sized/overshoot/undershoot/wasted) map through.

Usage:
  orchestration_metrics.py --rate LABEL OUTCOME [--note T] [--effort E] [--tier T] [--shape S] [--mandates J]
                                                T fills a row that recorded no role tier; a recorded tier wins
  orchestration_metrics.py --rate-batch ratings.json
                                                rate every entry in one pass over the session's records;
                                                an entry's mandates is {mandate: {outcome?, unique, duplicate}};
                                                an outcome left out reads the seat's review-ledger row
  orchestration_metrics.py --ignore-run RUN_ID --reason TEXT
  orchestration_metrics.py --archive            append the session's remaining dispatches to the archive
  A report form (--rollup --run --archive-summary --all-time --sidecar-all --job-time --pricier-pins, or no
  flag) is `metrics_report.py`; this tool exits 2 and names it.
"""
import hashlib, itertools, json, os, re, sys
from contextlib import contextmanager
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'hooks'))
import _checkout_root  # noqa: E402
from _file_lock import locked  # noqa: E402
from _hook_state import replace_path  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adaptation  # noqa: E402
import model_registry  # noqa: E402
import model_tier_readout  # noqa: E402
import spend_ledger  # noqa: E402
import transcript_usage  # noqa: E402
import job_state  # noqa: E402
import cli_usage  # noqa: E402

IN_W, OUT_W, CW_W, CR_W = 1.0, 5.0, 1.25, 0.1


def _number(value, default=0):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _optional_number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def agent_cost(u):
    """Base-input-token equivalents for one agent's usage dict.

    Fresh `input_tokens` bills at 1.0 and was previously omitted entirely. Under
    caching it is small, but it is exactly the UNCACHED portion -- so omitting it
    understated the first turn of every agent and any cache miss after it.
    """
    values = [u.get('inp'), u.get('out'), u.get('cw'), u.get('cr')]
    if any(_optional_number(value) is None for value in values):
        return None
    return (values[0] * IN_W + values[1] * OUT_W
            + values[2] * CW_W + values[3] * CR_W)

# Plan-quota weight per model, relative to sonnet = 1.0.
#
# `cost` above weights token TYPES but not the MODEL, so it measures VOLUME and is
# not comparable across models on its own: plan quota is billed per model, so the
# cheapest cell by token-equivalents is not the cheapest cell by quota. Re-measured
# 2026-08-19 over the 272 surviving archived agents, opus-low and sonnet-medium are
# within 5% on volume (272,524 vs 261,948, n=21/41) while opus-low draws 2.60x the
# quota -- an inversion invisible until the weight is applied.
#
# The weight is the model's registry list OUTPUT rate over the `sonnet` alias row's, both on one
# transport (a plan's quota is its own). Output is the blend because this weight multiplies `cost`,
# which already counts output at 5x input (OUT_W), so the output rate is the price ratio that
# matches the volume unit; the 2026-08-19 opus:sonnet 2.5x was that ratio.
# A model with no row, no list price, or on another transport than the reference reports None and
# is named in the report: a quietly-wrong quota number is worse than a missing one.
QUOTA_REFERENCE_ALIAS = 'sonnet'


def quota_weight(model, data=None):
    """Plan-quota multiplier for a model id or alias, or None when unweighted."""
    data = data if data is not None else _registry()
    row = model_registry.row_for_model(model, data, prefix=False)
    ref = model_registry.row_for_model(QUOTA_REFERENCE_ALIAS, data, prefix=False)
    if row is None or ref is None or row['transport'] != ref['transport']:
        return None
    rates = [(r.get('price') or {}).get('outputPer1M') for r in (row, ref)]
    if any(_optional_number(rate) is None for rate in rates) or not rates[1]:
        return None
    return rates[0] / rates[1]


def quota_cost(cost, model, data=None):
    """Quota-equivalent cost, or None when cost/model carries no weight."""
    weight = quota_weight(model, data)
    return None if weight is None or _optional_number(cost) is None else cost * weight


def list_usd(model, usage, data=None):
    """List-price USD for one agent's usage dict (`inp`, `out`, `cw`, `cr`), or None when the
    model has no registry price or any token count is unknown. Requests apply the long-context tier;
    legacy totals use base rates and carry `tier_basis=untiered`. Recorded TTL splits are retained."""
    if any(_optional_number(usage.get(k)) is None for k in ('inp', 'out', 'cw', 'cr')):
        return None
    data = data if data is not None else _registry()
    usage['tier_basis'] = 'per-request' if usage.get('requests') is not None else 'untiered'
    return model_registry.list_price(model, usage['inp'], usage['cr'], usage['out'], data=data,
                                     cache_write=usage['cw'], requests=usage.get('requests'), multiplier=1.0)[0]


_REGISTRY = []


def _registry():
    """The live registry, read once per process; an unreadable one prices and weighs nothing."""
    if not _REGISTRY:
        try:
            _REGISTRY.append(model_registry.load())
        except model_registry.RegistryError:
            _REGISTRY.append({'models': [], 'transports': {}})
    return _REGISTRY[0]


def _spend_usd(rec):
    """A sidecar record's costUSD as SPEND: None when it is a plan-quota list-price figure."""
    return rec.get('costUSD') if model_registry.is_spend(rec.get('costModel'), rec.get('costBasis')) else None


# Anchored to the project, not the cwd: hooks import this from whatever cwd they run in, and a
# cwd-relative path would read every verdict as absent.
_PROJECT_DIR = os.environ.get('CLAUDE_PROJECT_DIR') or os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ARCHIVE = os.path.join(_PROJECT_DIR, '.claude', 'orchestration_metrics.jsonl')
ARCHIVE_MAX_BYTES = 5 * 1024 * 1024
ARCHIVE_MAX_ROTATIONS = 6
ARCHIVE_LOCK_TIMEOUT_SECONDS = 10.0
# Falsification outcomes, recorded at consumption (see module docstring).
OUTCOMES = ('clean', 'defects', 'rework', 'discarded')
SHAPES = ('right', 'over', 'under')
EFFORT_FITS = ('under', 'over')  # read from older rows and verdict entries; no flag writes it
RATING_FIELDS = ('outcome', 'note', 'mandates', 'shape', 'shape_profile', 'shape_model', 'shape_rated_at',
                 'effort_fit', 'effort_fit_note')
LEGACY_VERDICTS = {'right-sized': 'clean', 'overshoot': 'clean',
                   'undershoot': 'rework', 'wasted': 'discarded',
                   # fit-vocabulary used by consumption-time rich verdicts
                   'fit': 'clean', 'excellent': 'clean',
                   'fit-high-value': 'clean', 'fit-highest-value': 'clean',
                   'fit-with-one-correction': 'defects', 'misfit-input': 'discarded'}
# SIDECAR_LEDGER_PATH is the one override shared by the sidecar writer and metrics reader.
# Provider capacity is account-wide and deliberately uses its own normalized cache.
SIDECAR_LEDGER = transcript_usage.sidecar_ledger_path()
AI_WORKER_LEDGER = os.path.expanduser('~/.claude/ai_worker_calls.jsonl')


def _input_diagnostic(diagnostics, reader, path, status, detail=''):
    if diagnostics is None:
        return
    row = {
        'reader': reader,
        'path': os.path.abspath(os.path.expanduser(str(path))),
        'status': status,
    }
    if detail:
        row['detail'] = str(detail)
    diagnostics.append(row)


def _read_json_object(path, diagnostics=None, reader='json-object'):
    try:
        with open(path, encoding='utf-8') as fh:
            value = json.load(fh)
    except FileNotFoundError as exc:
        _input_diagnostic(diagnostics, reader, path, 'missing', exc)
        return None
    except json.JSONDecodeError as exc:
        _input_diagnostic(diagnostics, reader, path, 'malformed', exc)
        return None
    except (OSError, UnicodeError) as exc:
        _input_diagnostic(diagnostics, reader, path, 'unreadable', exc)
        return None
    if not isinstance(value, dict):
        _input_diagnostic(diagnostics, reader, path, 'non-object',
                          'expected a JSON object')
        return None
    return value


def _iter_jsonl_objects(path, diagnostics=None, reader='jsonl'):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line_number, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, TypeError) as exc:
                    _input_diagnostic(diagnostics, reader, path, 'malformed',
                                      f'line {line_number}: {exc}')
                    continue
                if not isinstance(value, dict):
                    _input_diagnostic(diagnostics, reader, path, 'non-object',
                                      f'line {line_number}: expected a JSON object')
                    continue
                yield value
    except FileNotFoundError as exc:
        _input_diagnostic(diagnostics, reader, path, 'missing', exc)
    except (OSError, UnicodeError) as exc:
        _input_diagnostic(diagnostics, reader, path, 'unreadable', exc)


def _atomic_write_json(path, value, indent=2):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, '.%s.%d.tmp' % (os.path.basename(path), os.getpid()))
    try:
        with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump(value, fh, indent=indent, ensure_ascii=False)
            fh.write('\n')
            fh.flush()
            os.fsync(fh.fileno())
        replace_path(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _archive_paths(archive=None):
    """The archive's files, oldest first. Git ignores a rotated file, so a linked worktree holds none of its own and
    reads the main checkout's: without them every row rated before the last rotation reads unrated there."""
    base = archive or ARCHIVE
    root = os.path.dirname(os.path.dirname(base))
    old = base
    if os.path.isfile(os.path.join(root, '.git')):  # a linked worktree's `.git` is a file
        main = _checkout_root.linked_main_copy(root)
        old = os.path.join(main or root, '.claude', os.path.basename(base))
    rotated = [old + '.%d' % index for index in range(ARCHIVE_MAX_ROTATIONS, 0, -1)]
    return [path for path in rotated + [base] if os.path.isfile(path)]


bare_model = model_tier_readout.bare_model
bare_effort = model_tier_readout.bare_effort


def _normalized(record):
    """An archived row with the identity normalization applied; a row that never recorded a field keeps it absent."""
    if isinstance(record.get('model'), str):
        record['model'] = bare_model(record['model'])
    for key in ('effort', 'requested_effort'):
        if isinstance(record.get(key), str):
            record[key] = bare_effort(record[key])
    return record


def _archive_records(diagnostics=None, archive=None):
    for path in _archive_paths(archive):
        for record in _iter_jsonl_objects(path, diagnostics, 'archive'):
            yield _normalized(record)


@contextmanager
def _archive_lock():
    with locked(ARCHIVE + '.lock', ARCHIVE_LOCK_TIMEOUT_SECONDS):
        yield


def _rotate_archive():
    if ARCHIVE_MAX_ROTATIONS <= 0:
        try:
            os.unlink(ARCHIVE)
        except OSError:
            pass
        return
    oldest = ARCHIVE + '.%d' % ARCHIVE_MAX_ROTATIONS
    try:
        os.unlink(oldest)
    except OSError:
        pass
    for index in range(ARCHIVE_MAX_ROTATIONS - 1, 0, -1):
        source = ARCHIVE + '.%d' % index
        if os.path.exists(source):
            replace_path(source, ARCHIVE + '.%d' % (index + 1))
    if os.path.exists(ARCHIVE):
        replace_path(ARCHIVE, ARCHIVE + '.1')


def _atomic_replace_bytes(path, content):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, '.%s.%d.tmp' % (os.path.basename(path), os.getpid()))
    try:
        with open(tmp, 'wb') as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        replace_path(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _archive_rows_atomic(rows):
    """Idempotently append each (run, label), preserving partial-run recovery."""
    rows = [dict(row) for row in rows if isinstance(row, dict) and row.get('run')]
    with _archive_lock():
        rated_pairs, rated_runs, ignored_runs = set(), set(), set()
        for record in _archive_records():
            run = record.get('run')
            if not run:
                continue
            if record.get('ignored'):
                ignored_runs.add(run)
            else:
                rated_runs.add(run)
                rated_pairs.add((run, record.get('label')))
        incoming_rated = {row['run'] for row in rows if not row.get('ignored')}
        incoming_ignored = {row['run'] for row in rows if row.get('ignored')}
        conflicts = sorted(incoming_ignored & (rated_runs | incoming_rated))
        fresh, seen = [], set()
        for row in rows:
            run = row['run']
            if run in conflicts:
                continue
            if row.get('ignored'):
                key = ('ignored', run)
                if run in ignored_runs or key in seen:
                    continue
            else:
                key = ('rated', run, row.get('label'))
                if run in ignored_runs or (run, row.get('label')) in rated_pairs or key in seen:
                    continue
            seen.add(key)
            fresh.append(row)
        skipped = len(rows) - len(fresh)
        if fresh:
            encoded = [(row, (json.dumps(row) + '\n').encode('utf-8')) for row in fresh]
            oversized = [row['run'] for row, payload in encoded if len(payload) > ARCHIVE_MAX_BYTES]
            if oversized:
                raise ValueError('row exceeds archive byte cap: ' + ', '.join(oversized))
            try:
                with open(ARCHIVE, 'rb') as fh:
                    current = fh.read()
            except OSError:
                current = b''
            for _, payload in encoded:
                separator = b'' if not current or current.endswith(b'\n') else b'\n'
                candidate = current + separator + payload
                if current and len(candidate) > ARCHIVE_MAX_BYTES:
                    _rotate_archive()
                    candidate = payload
                _atomic_replace_bytes(ARCHIVE, candidate)
                current = candidate
        return fresh, skipped, conflicts


def w(s):
    sys.stdout.write(str(s).encode('ascii', 'replace').decode('ascii') + '\n')


def _field_stats(rows, key):
    values = [_optional_number(row.get(key)) for row in rows]
    known = [value for value in values if value is not None]
    return sum(known), len(known), len(values) - len(known)


def fmt(n):
    if _optional_number(n) is None:
        return 'n/a'
    if n >= 1_000_000:
        return f'{n/1_000_000:.2f}M'
    if n >= 1000:
        return f'{n/1000:.1f}k'
    return str(int(n))


def norm_outcome(v):
    """Accept the outcome vocabulary; legacy verdict words map through.
    Rich dict verdicts (consumption-time entries carrying model/effort/fit/rationale)
    unwrap via their 'fit'/'outcome' field."""
    if isinstance(v, dict):
        v = v.get('outcome') or v.get('fit') or v.get('verdict') or '?'
    return LEGACY_VERDICTS.get(v, v)


def apply_verdict(r, ent):
    """Write one verdict entry onto its row: `outcome`, `[outcome, effort(, "probe")]`, or a dict.
    A panel seat's dict also carries `mandates` ({key: {outcome, unique, duplicate}}), which stay on the
    archived row for the panel-yield line. Its `tier` fills a row that recorded none and never replaces
    one the launch recorded. Returns the `tier` token that is not a role tier (nothing is written for it), else None."""
    rejected = None
    if isinstance(ent, (list, tuple)):
        r['outcome'] = norm_outcome(ent[0])
        if len(ent) > 1 and ent[1]:
            r['requested_effort'] = ent[1]
            r['effort'] = ent[1]
        if len(ent) > 2 and ent[2] == 'probe':
            r['probe'] = True
    elif ent:
        r['outcome'] = norm_outcome(ent)
        if isinstance(ent, dict):
            if ent.get('effort'):
                r['requested_effort'] = ent['effort']
                r['effort'] = ent['effort']
            if ent.get('shape') in SHAPES:
                for field in ('shape', 'shape_profile', 'shape_model', 'shape_rated_at'):
                    if ent.get(field) is not None:
                        r[field] = ent[field]
            if ent.get('effort_fit') in EFFORT_FITS:
                r['effort_fit'] = ent['effort_fit']
                if ent.get('effort_fit_note'):
                    r['effort_fit_note'] = ent['effort_fit_note']
            for field in ('mandates', 'note'):
                if ent.get(field):
                    r[field] = ent[field]
            if ent.get('tier'):
                role = _role_tier(ent['tier']) if isinstance(ent['tier'], str) else None
                if role is None:
                    rejected = ent['tier']
                elif not r.get('tier'):
                    r['tier'] = role
            if ent.get('probe'):
                r['probe'] = True
            if ent.get('measurement'):
                r['measurement'] = True
    else:
        r['outcome'] = 'unrated'
    return rejected


def latest_shape_rating(profile, model, data=None):
    """Latest explicit shape judgment for this profile/model, across the rotated archives."""
    data = data or model_registry.load()

    def identity(token):
        try:
            return model_registry.resolve(token, data)['id']
        except (model_registry.RegistryError, TypeError):
            return bare_model(token) if isinstance(token, str) else None

    wanted = identity(model)
    candidates = []
    for row in _archive_records():
        if (not isinstance(row, dict) or row.get('shape') not in SHAPES
                or row.get('shape_profile') != profile or identity(row.get('shape_model')) != wanted):
            continue
        try:
            stamp = datetime.fromisoformat(row['shape_rated_at'].replace('Z', '+00:00')).timestamp()
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        candidates.append((stamp, row))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


PANEL_YIELD_WINDOW = 5


def panel_yield(rows, window=PANEL_YIELD_WINDOW):
    """(zero-unique mandates across their last `window` reached seat rows,
    [(mandate, run:label) for every not-reached mandate]) in row order.
    Single and merged seats both count; an uncovered mandate never counts as a zero."""
    reached, uncovered = {}, []
    for r in rows:
        mandates = r.get('mandates')
        if not isinstance(mandates, dict):
            continue
        for key, m in mandates.items():
            m = m if isinstance(m, dict) else {}
            if m.get('outcome') == 'not-reached':
                uncovered.append((key, '%s:%s' % (r.get('run', '?'), r.get('label', '?'))))
            else:
                reached.setdefault(key, []).append(_number(m.get('unique')))
    zero = sorted(k for k, seen in reached.items()
                  if len(seen) >= window and not any(seen[-window:]))
    return zero, uncovered


def seat_yield(rows, window=PANEL_YIELD_WINDOW):
    """Seat keys whose last `window` review runs each carry a `seat_overlap` block with unique == 0.
    One entry per (run, key), in row order. A critical two seats agree on is confirmation, so the
    flag keys on `unique` alone, never on the run's overlap %."""
    seen, by_key = set(), {}
    for r in rows:
        block = r.get('seat_overlap')
        if not isinstance(block, dict) or not block.get('key'):
            continue
        pair = (r.get('run'), block['key'])
        if pair in seen:
            continue
        seen.add(pair)
        by_key.setdefault(block['key'], []).append(_number(block.get('unique')))
    return sorted(k for k, uniques in by_key.items()
                  if len(uniques) >= window and not any(uniques[-window:]))


# The retired review engine's recorded name: it matches archived runs only. A review panel's sidecar seats record
# workflow `sidecar`, so each is rated by label.
REVIEW_WORKFLOWS = frozenset({'review-fanout'})


def seat_overlap(workflow_dir):
    """Per-seat contribution of one review run, derived from the engine journal with no rating.
    A distinct finding is one consolidator merge group; a finding in no group is a singleton.
    Returns {'seats': {lens: {label, found, unique, duplicate, unique_critical}}, 'distinct',
    'shared', 'uncovered': [lens]}, {'unreadable': reason} or {'unmeasured': reason}. No Merge
    with complete seats and no cross-seat file candidates means each source is a distinct finding;
    a missing expected Merge or incomplete seat leaves overlap unmeasured."""
    from pathlib import Path
    import session_digest
    try:
        archive = session_digest.build_workflow_result_archive(Path(workflow_dir), 'review')
    except (ValueError, OSError) as exc:
        return {'unreadable': str(exc)}
    merger = [l for l in archive['lenses'] if l['role'] == 'auxiliary']
    if not merger:
        sources = [l for l in archive['lenses'] if l['role'] == 'source']
        if any(l['status'] != 'completed' for l in sources):
            return {'unmeasured': 'a source seat did not complete, so candidate files are unknown'}
        file_seats = {}
        for item in archive['items']:
            location = item['finding'].get('file')
            if location:
                file_seats.setdefault(location.rsplit(':', 1)[0], set()).add(item['lens'])
        if any(len(seats) > 1 for seats in file_seats.values()):
            return {'unmeasured': 'cross-seat file candidates exist but no consolidation stage ran'}
    if any(l['status'] != 'completed' for l in merger):
        issues = '; '.join(i for l in merger for i in l['issues']) or 'consolidator did not complete'
        return {'unmeasured': 'expected consolidation did not complete: ' + issues}
    by_id = {item['id']: item for item in archive['items']}
    grouped = {fid for m in archive['merges'] for fid in m['merged_from']}
    groups = ([m['merged_from'] for m in archive['merges']]
              + [[fid] for fid in by_id if fid not in grouped])
    seats, uncovered = {}, []
    for l in archive['lenses']:
        if l['role'] != 'source':
            continue
        if l['status'] in ('failed', 'uncovered'):
            uncovered.append(l['lens'])
            continue
        seats[l['lens']] = dict(label=l['label'], found=0, unique=0, duplicate=0, unique_critical=0)
    shared = 0
    for group in groups:
        members = [by_id[fid] for fid in group]
        lenses = {item['lens'] for item in members}
        if len(lenses) > 1:
            shared += 1
        for lens in lenses:
            seat = seats.get(lens)
            if seat is None:
                continue
            seat['found'] += 1
            if len(lenses) > 1:
                seat['duplicate'] += 1
                continue
            seat['unique'] += 1
            if any(item['finding'].get('critical') is True for item in members):
                seat['unique_critical'] += 1
    return {'seats': seats, 'distinct': len(groups), 'shared': shared, 'uncovered': uncovered}


def session_seat_overlaps(session):
    """{run_id: seat_overlap} for every review-engine run listed under `<session>/workflows/`."""
    out = {}
    wdir = os.path.join(session, 'workflows')
    try:
        names = sorted(os.listdir(wdir))
    except OSError:
        return out
    for fn in names:
        if not fn.endswith('.json'):
            continue
        run = _read_json_object(os.path.join(wdir, fn), None, 'workflow')
        if not run or run.get('workflowName') not in REVIEW_WORKFLOWS:
            continue
        rid = run.get('runId') or fn[:-5]
        out[rid] = seat_overlap(os.path.join(session, 'subagents', 'workflows', rid))
    return out


def attach_seat_overlap(rows, overlaps):
    """Copy each seat's block onto its own agent row, so the archive carries the cross-session window."""
    for r in rows:
        got = overlaps.get(r.get('run')) or {}
        for key, seat in (got.get('seats') or {}).items():
            if seat['label'] == r.get('label'):
                r['seat_overlap'] = dict(key=key, **{f: seat[f] for f in
                                                     ('found', 'unique', 'duplicate', 'unique_critical')})


def load_review_ledger():
    """The review ledger's rows (`review_ledger.ledger_path`), [] when it is absent, None when it exists and
    cannot be read. A corrupt line is skipped, as `review_ledger` skips it."""
    from pathlib import Path
    import review_ledger
    path = review_ledger.ledger_path(Path(_PROJECT_DIR))
    rows, _corrupt, problem = review_ledger.read_rows(path)
    return None if problem and path.exists() else rows


def _sidecar_shape(row):
    record = _read_json_object(row.get('record_path'), None, 'sidecar-record') if row.get('record_path') else None
    profile = (record or {}).get('toolProfile')
    return profile.get('shape') if isinstance(profile, dict) else None


def _ledger_run(row_id, seat):
    """The run id a ledger row id `<run>:<seat>:<mandate>[#unengaged]` carries for `seat`."""
    head, sep, _ = str(row_id).rpartition(':' + seat + ':')
    return head if sep else None


def _review_seats(rows):
    """[(row, 'sidecar' | 'workflow', seat)] for each review seat of `rows`, and {(session, seat): count} of
    the sidecar ones."""
    seats = []
    for r in rows:
        label = str(r.get('label') or '')
        if r.get('source') == 'sidecar':
            if _sidecar_shape(r) == 'review':
                seats.append((r, 'sidecar', label))
        elif _is_review_seat(r) and label.startswith('review:'):
            seats.append((r, 'workflow', label[len('review:'):]))
    pairs = {}
    for r, kind, seat in seats:
        if kind == 'sidecar':
            pairs[(r.get('session_id'), seat)] = pairs.get((r.get('session_id'), seat), 0) + 1
    return seats, pairs


def _seat_ledger_rows(r, kind, seat, ledger_rows, pairs):
    """The newest ledger rows of one review seat (a pre-redesign `#unengaged` companion included), [] when none joins.
    A Workflow seat joins the rows whose id starts with `<run>:<seat>:`. A sidecar seat joins on (launching
    session, label): the rows whose `session` and `seat` match, when exactly one prepared-result run and one
    row of the session carry that pair."""
    if kind == 'workflow':
        prefix = '%s:%s:' % (r.get('run'), seat)
        joined = [l for l in ledger_rows if str(l.get('id', '')).startswith(prefix)]
    else:
        joined = [l for l in ledger_rows if l.get('reviewer') == 'panel' and l.get('seat') == seat
                  and r.get('session_id') and l.get('session') == r.get('session_id')]
        if pairs[(r.get('session_id'), seat)] != 1 or len({_ledger_run(l.get('id'), seat)
                                                           for l in joined}) > 1:
            joined = []
    if not joined:
        return []
    newest = max(str(l.get('ts') or '') for l in joined)
    return [l for l in joined if str(l.get('ts') or '') == newest]


def attach_review_ledger(rows, ledger_rows):
    """Copy each review seat's ledger fields onto its row: `author_model`, `domain`, `review_stage` and `ledger_join`.

    A review seat (`_review_seats`) joins its ledger rows through `_seat_ledger_rows`. `ledger_rows` None
    writes `unreadable`; no match writes `absent`. Other rows get no field."""
    import triage
    claude = os.path.join(os.environ.get('CLAUDE_PROJECT_DIR') or _checkout_root.harness_root(), '.claude')
    seats, pairs = _review_seats(rows)
    for r, kind, seat in seats:
        if ledger_rows is None:
            r['ledger_join'] = 'unreadable'
            continue
        joined = _seat_ledger_rows(r, kind, seat, ledger_rows, pairs)
        if not joined:
            r['ledger_join'] = 'absent'
            continue
        files = sorted({p for l in joined for p in (l.get('files') or {})})
        r['author_model'] = joined[0].get('authorModel')
        r['domain'] = triage.domain_keys(files, claude)
        r['review_stage'] = joined[0].get('stage')
        identities = {(l.get('model'), bool(l.get('modelObserved')), l.get('identityBasis')) for l in joined}
        model, observed, basis = next(iter(identities)) if len(identities) == 1 else (None, False, None)
        r['reviewer_model'] = model
        r['reviewer_model_observed'] = observed
        r['reviewer_identity_basis'] = basis
        r['ledger_join'] = 'joined'


def fill_mandate_outcomes(row, rows, mandates, ledger_rows):
    """(mandates, None) with each entry that has no `outcome` set to its review-ledger token, or (None,
    reason) when a token cannot be read. The counts and every entry with an outcome stay as written. A
    token fills only when it is a mandate outcome (`findings`, `clean`, `not-reached`); the ledger's
    `incomplete`, `failed` and `blocked` describe a seat's reach and its rater's reading of the findings
    can differ, so those name themselves in the refusal."""
    seats, pairs = _review_seats([row] + [r for r in rows if r is not row])
    seat = next(((kind, name) for r, kind, name in seats if r is row), None)
    if seat is None:
        return None, 'the dispatch is not a review seat'
    if ledger_rows is None:
        return None, 'the review ledger is unreadable'
    joined = [l for l in _seat_ledger_rows(row, seat[0], seat[1], ledger_rows, pairs)
              if not str(l.get('id', '')).endswith('#unengaged')]
    if not joined:
        return None, 'no ledger row joins this seat'
    token = {str(l['id']).rpartition(':')[2]: l.get('outcome') for l in joined}  # the id ends `:<mandate>`
    filled = {}
    for key, entry in mandates.items():
        if 'outcome' in entry:
            filled[key] = entry
        elif token.get(key) in MANDATE_OUTCOMES:
            filled[key] = dict(entry, outcome=token[key])
        elif key in token:
            return None, f"the ledger records {token[key]} for {key}"
        else:
            return None, f'no ledger row covers {key}'
    return filled, None


def outcome_of(r):
    """Archive outcome field, with legacy fallbacks: 'verdict' (pre-2026-08)
    and 'fit' (earliest schema) both carry verdict words."""
    v = r.get('outcome') or r.get('verdict') or r.get('fit') or '?'
    return norm_outcome(v)


def _projects_root():
    """The transcript root of the session's config dir (`CLAUDE_CONFIG_DIR`, a second account's store;
    default `~/.claude`)."""
    import _logins
    return _logins.session_projects_dir()


def _candidate_project_dirs(root=None, strict=False):
    """Project dirs under _projects_root() whose slug matches this cwd -- the same
    match find_session_dir falls back to when no session id narrows it further.
    strict=False (find_session_dir's use): every project on the machine when nothing
    matches -- a wrong-but-recent single-session guess is recoverable.
    strict=True (the all-time report's sweep): no match returns [] instead -- an
    all-time report silently pooling every unrelated project is a correctness defect,
    not a recoverable guess (sa-architecture-sweep F1/F2)."""
    root = root or _projects_root()
    if not os.path.isdir(root):
        return []
    cwd = os.path.abspath(os.getcwd())
    # Claude Code's project-dir slug maps '_' to '-' too (observed: this project's own
    # cwd contains '_' and matched zero dirs without this, silently falling back to
    # EVERY project on the machine -- sa-architecture-sweep F1, reproduced 2026-09-18).
    slug = cwd.replace(':', '-').replace(os.sep, '-').replace('/', '-').replace('_', '-')
    try:
        entries = os.listdir(root)
    except OSError:
        return []
    cands = [os.path.join(root, d) for d in entries
             if d.lower().lstrip('-') in slug.lower().lstrip('-')
             or slug.lower().endswith(d.lower())]
    if not cands and not strict:
        cands = [os.path.join(root, d) for d in entries]
    return [c for c in cands if os.path.isdir(c)]


def find_session_dir(session_id=None):
    root = _projects_root()

    # Exact identity first. The mtime scan below cannot tell this session's runs from a peer's:
    # concurrent sessions share one machine, and whichever touched its workflows/ dir last wins the
    # max(). That misattributes a whole session's cost to another and is silent -- the table renders
    # normally, just with someone else's agent labels. Measured 2026-08-18: a peer session sharing
    # the same minute won the tie and 84 foreign agents were reported as this session's.
    # An explicit id is authoritative: when it names no workflows dir, the session has dispatched
    # nothing, and the scan must not answer for it with a peer's.
    sid = session_id or os.environ.get('CLAUDE_CODE_SESSION_ID')
    if sid:
        if session_id:
            explicit_path = os.path.abspath(os.path.expanduser(session_id))
            if os.path.isdir(explicit_path):
                return explicit_path
        import _logins
        found = _logins.find_session_transcript(
            sid, itertools.chain([root], _logins.session_project_roots()), prefix=True, allow_dir=True)
        return str(found.with_suffix('')) if found else None

    cands = _candidate_project_dirs(root)
    sessions = []
    for c in cands:
        if not os.path.isdir(c):
            continue
        for s in os.listdir(c):
            p = os.path.join(c, s, 'workflows')
            try:
                if os.path.isdir(p):
                    sessions.append((os.path.getmtime(p), os.path.join(c, s)))
            except OSError:
                continue
    if not sessions:
        return None
    return max(sessions)[1]


# Workflows whose agents are a measurement INSTRUMENT's internal stages, not delegated work anyone
# rates: their cost home is `Model Effort Calibration Baseline.md`. They are never debt and the
# per-session archive path drops them. Keyed on the record's `workflowName` (= the script's
# `meta.name`). The core's own set; a plugin's registration adds its names. A name stays after its script
# is deleted: runs already recorded under it keep the name, and dropping it would rate them as delivered work.
MEASUREMENT_WORKFLOWS = frozenset({
    'test-agents-fixtures', 'test-skill-pressure', 'harness-bloat-probe', 'agenttype-input-cost-probe'})
CLAUDE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WARNED = set()


def instrument_workflows(claude_dir=None):
    """The core's measurement workflows plus each ready plugin's `measurement_workflows`. An unreadable plugin
    adds none and names itself on stderr once per process: the report loses its names, never the run."""
    names, unreadable = adaptation.plugin_list(claude_dir or CLAUDE_DIR, 'measurement_workflows')
    for line in unreadable:
        if line not in _WARNED:
            _WARNED.add(line)
            print(line, file=sys.stderr)
    return MEASUREMENT_WORKFLOWS | frozenset(names)


def is_instrument_run(run):
    """True for a run that measures the harness rather than delivering work: a benchmark instrument
    workflow, or any call declaring `args.probe` (a /codify proof or text probe). A pin A/B declares
    only `args.measurement`; its arms are comparison data and stay rated."""
    args = run.get('args')
    return run.get('workflowName') in instrument_workflows() or (isinstance(args, dict) and args.get('probe') is True)


def progress_agents(run):
    """The `workflow_agent` entries of one run's `workflowProgress`, one dispatch per label attempt.

    A spawn the client refused before it started (an `error` entry with no `agentId`, e.g. an agent type the
    session never loaded) that a later entry under the same label retried is not a dispatch: the retry is.
    A label whose only entries failed keeps them, so a failed dispatch stays visible."""
    entries = [e for e in run.get('workflowProgress') or []
               if isinstance(e, dict) and e.get('type') == 'workflow_agent']
    started = {e.get('label') for e in entries if e.get('agentId')}
    return [e for e in entries
            if e.get('agentId') or e.get('state') not in ('error', 'failed') or e.get('label') not in started]


def _agent_base(rid, run, e, efforts, pins=None):
    """The identity fields every per-agent row shares: rating candidates and archived rows group on
    these, so both are built here. The launch's own facts ride on the row where the PINS line carried
    them (`tier`, `pick`, `spec`); one it did not record stays absent, which is not the same as a value."""
    label = e.get('label') or '(unlabeled)'
    model = bare_model(e.get('model'))
    base = dict(run=rid, workflow=run.get('workflowName') or '?', label=label,
                model=model, effort=efforts.get(label, '?'), state=e.get('state') or '?')
    args = run.get('args')
    if is_instrument_run(run):
        base['instrument'] = True
    elif isinstance(args, dict) and isinstance(args.get('measurement'), str) and args['measurement']:
        base['measurement'] = True
    recorded = (pins or {}).get(label) or {}
    for key in ('tier', 'pick', 'spec'):
        if recorded.get(key):
            base[key] = recorded[key]
    base.update(_effort_fields(recorded))
    return base


_EFFORT_ROW_KEYS = (('requestedEffort', 'effort_requested'), ('effortCase', 'effort_case'),
                    ('justification', 'justification'), ('pick', 'pick'))


def _effort_fields(record):
    """The row keys of a record's effort fields (requested effort, case, justification, pick), from a PINS entry or a
    fan-out inventory job. A field the record does not name is left out, so an old record reads as unknown."""
    return {row_key: record[key] for key, row_key in _EFFORT_ROW_KEYS if record.get(key)}


def _workflow_dispatches(session_dir):
    """[{run, label, model, effort, state, workflow, phase}] from the session's workflows/*.json agent entries.
    Reads the run records only, no per-agent transcript."""
    wdir = os.path.join(session_dir, 'workflows')
    try:
        names = sorted(os.listdir(wdir))
    except OSError:
        return []
    rows = []
    for fn in names:
        if not fn.endswith('.json'):
            continue
        run = _read_json_object(os.path.join(wdir, fn))
        if not run or is_instrument_run(run):
            continue
        efforts, pins = efforts_for(run), pin_tokens(run)
        for e in progress_agents(run):
            rows.append(dict(_agent_base(run.get('runId') or fn[:-5], run, e, efforts, pins),
                             phase=e.get('phaseTitle') or ''))
    return rows

def session_dispatches(session_dir, diagnostics=None, with_sidecar=True):
    """(rows, sidecar error) for every dispatch of this session a rating can name: Workflow agents and sidecar
    records, archived or not, unpriced. Benchmark instruments, probes and ignored runs are not among them.
    An unreadable sidecar source leaves the Workflow rows and names the error."""
    rows, error = _workflow_dispatches(session_dir), None
    if with_sidecar:
        try:
            rows += [dict(r, effort=_norm_effort(r.get('effort') or '?'))
                     for r in collect_session_sidecar(session_dir, diagnostics, priced=False)
                     if not r.get('instrument')]
        except Exception as exc:
            error = '%s: %s' % (type(exc).__name__, exc)
    ignored = load_record_ledger(diagnostics)[1]
    return [r for r in rows if r.get('run') not in ignored], error


def _priced_row(session_dir, row):
    """The full row of one dispatch `session_dispatches` named, as `--archive` would write it but for the outcome."""
    if row.get('source') != 'sidecar':
        for full in run_rows(session_dir, row['run']):
            if full['label'] == row['label']:
                return _ensure_effort_evidence(full)
        return _ensure_effort_evidence(dict(row))
    path = row.get('record_path')
    priced = None
    if path and os.path.isfile(path) and os.path.getsize(path):
        priced = _sidecar_record_row(path)
    # An ai-worker or bodyless row has no record of its own to price.
    same = priced is not None and priced['run'] == row['run']
    return _ensure_effort_evidence(dict(row, **priced) if same else dict(row))


def unmarked_outcome(row):
    """What a row nobody rated reads as: `clean` (accepted, no remark) for a job that completed, else `unrated`
    (unknown: it produced nothing to accept)."""
    return 'clean' if _manifest_status(row.get('state')) == 'completed' else 'unrated'


def _stamp(rows):
    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    for r in rows:
        r.setdefault('date', today)          # legacy key: archive date, kept for consumers
        r.setdefault('archived_date', today)
        r.setdefault('run_date', None)       # null is a legible gap; never the archive date


def archived_by_pair():
    """{(run, label): row} of every rated-or-unrated row the archive holds."""
    return {(r.get('run'), r.get('label')): r for r in _archive_records() if not r.get('ignored')}


def _replace_archived(row):
    """Rewrite every archive line holding this row's (run, label), in each shard that has one: an archive can hold
    a job twice, and a reader must not meet two judgments of it."""
    pair, found = (row['run'], row.get('label')), False
    with _archive_lock():
        for path in _archive_paths():
            with open(path, 'rb') as fh:
                lines = fh.read().split(b'\n')
            changed = False
            for index, line in enumerate(lines):
                try:
                    old = json.loads(line)
                except ValueError:
                    continue
                if isinstance(old, dict) and not old.get('ignored') and (old.get('run'), old.get('label')) == pair:
                    lines[index] = json.dumps(row).encode('utf-8')
                    changed = found = True
            if changed:
                _atomic_replace_bytes(path, b'\n'.join(lines))
    if not found:
        raise ValueError('no archive line for %s:%s' % pair)


MANDATE_OUTCOMES = ('findings', 'clean', 'not-reached')
MANDATE_SHAPE = '{mandate: {outcome: findings|clean|not-reached, unique, duplicate}}'
RATE_ACCEPTS = ("--rate LABEL OUTCOME [--note TEXT] [--effort PIN] [--tier ROLE] [--shape right|over|under] "
                "[--mandates '<json>'] [--probe] [--measurement]")
RATE_EXAMPLE = ("python3 .claude/tools/orchestration_metrics.py --rate wf_1:review:x clean "
                "--mandates '{\"lens-a\": {\"outcome\": \"clean\", \"unique\": 2, \"duplicate\": 0}}'")
# The root parser serves every mode, so its shape is the mode list; RATE_ACCEPTS would name another
# mode's flags on every error outside --rate.
MODES_ACCEPTS = "--rate LABEL OUTCOME | --rate-batch FILE | --ignore-run RUN_ID | --archive"
MODES_EXAMPLE = "python3 .claude/tools/orchestration_metrics.py --archive"
REVIEW_INVALID_SHARE_MAX = 0.25


def _seat_precision(mandates):
    """The precision a seat's mandate counts compute, or None when no entry carries `invalid` or `fabricated`.
    Raises ValueError naming the entry whose counts cannot hold."""
    if not any('invalid' in m or 'fabricated' in m for m in mandates.values()):
        return None
    total = {'findings': 0, 'invalid': 0, 'fabricated': 0}
    for key, m in mandates.items():
        count = {k: m.get(k, 0) for k in ('unique', 'duplicate', 'invalid', 'fabricated')}
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in count.values()):
            raise ValueError(f'{key}: counts must be non-negative integers')
        findings = count['unique'] + count['duplicate']
        if count['invalid'] > findings:
            raise ValueError(f"{key}: invalid {count['invalid']} exceeds its findings {findings}")
        total['findings'] += findings
        total['invalid'] += count['invalid']
        total['fabricated'] += count['fabricated']
    bad = total['fabricated'] > 0 or total['invalid'] > REVIEW_INVALID_SHARE_MAX * total['findings']
    return dict(total, outcome='defects' if bad else 'clean')


REVIEW_STAGE_PHASES = ('Merge', 'Verify', 'Fold')


def _is_review_seat(row):
    """A review-engine agent outside its Merge, Verify and Fold stages is a panel seat; its verdict
    needs --mandates. An unrecorded phase counts as a seat, so an old record fails toward --rate,
    never toward clean."""
    return row.get('workflow') in REVIEW_WORKFLOWS and row.get('phase') not in REVIEW_STAGE_PHASES


def _file_key(path):
    """The one spelling of the file `path` names (separators, case and relative roots differ on Windows), or
    None when it cannot name one."""
    try:
        return os.path.normcase(os.path.realpath(path))
    except (OSError, ValueError, TypeError):
        return None


def _same_file(a, b):
    """True when two path spellings name one file."""
    key = _file_key(a)
    return key is not None and key == _file_key(b)


LIST_CAP = 10


def _rating_spec(req):
    """(spec, refusal line) for one rating request: the validated, normalized fields `_rate_row` writes."""
    label, outcome = req.get('label'), req.get('outcome')
    shape, effort, tier, mandates = req.get('shape'), req.get('effort'), req.get('tier'), req.get('mandates')
    note = req.get('note')
    if not label or not isinstance(label, str):
        return None, 'REFUSED: every rating needs a label.'
    if shape is not None and shape not in SHAPES:
        return None, f"REFUSED: unknown shape '{shape}'; use {'|'.join(SHAPES)}."
    norm = norm_outcome(outcome)
    if norm not in OUTCOMES:
        return None, f"REFUSED: unknown outcome '{outcome}'; use one of {', '.join(OUTCOMES)}."
    if effort is not None:
        pin = _norm_effort(effort)
        if pin == '?':
            return None, f"REFUSED: unknown effort '{effort}'; use low|medium|high|xhigh|max."
        effort = pin
    if tier is not None:
        role = _role_tier(tier)
        if role is None:
            return None, (f"REFUSED: unknown tier '{tier}'; use {', '.join(model_registry.TIER_ORDER)} "
                          '(validation folds to fanout).')
        tier = role
    if mandates is not None:
        try:
            mandates = json.loads(mandates) if isinstance(mandates, str) else mandates
        except json.JSONDecodeError as exc:
            return None, f'REFUSED: mandates is not JSON ({exc}).'
        if not isinstance(mandates, dict):
            return None, ("REFUSED: mandates (--mandates, or a --rate-batch entry's \"mandates\") must be "
                          "a JSON object " + MANDATE_SHAPE + '.')
        bad = sorted(k for k, m in mandates.items()
                     if not isinstance(m, dict) or ('outcome' in m and m['outcome'] not in MANDATE_OUTCOMES))
        if bad:
            return None, (f"REFUSED: mandates takes {MANDATE_SHAPE}, each entry's outcome one of "
                          f"{'|'.join(MANDATE_OUTCOMES)}: " + ', '.join(bad))
    spec = dict(label=label, norm=norm, passed=norm, precision=None, note=note, effort=effort,
                tier=tier, mandates=mandates, shape=shape, probe=bool(req.get('probe')),
                measurement=bool(req.get('measurement')))
    if mandates and any('outcome' not in m for m in mandates.values()):
        return spec, None
    return _settle_rating(spec)


def _settle_rating(spec):
    """(spec, refusal line) once its mandates are complete: the seat precision computes the outcome, and a
    non-clean outcome needs its note."""
    norm, note, mandates = spec['norm'], spec['note'], spec['mandates']
    precision = None
    if mandates is not None:
        try:
            precision = _seat_precision(mandates)
        except ValueError as exc:
            return None, f'REFUSED: mandates {exc}.'
    if precision is not None and norm in ('clean', 'defects'):
        norm = precision['outcome']
        if norm == 'defects':
            note = note or (f"precision: {precision['invalid']} of {precision['findings']} findings invalid, "
                            f"{precision['fabricated']} fabricated")
    if norm != 'clean' and not note:
        return None, f"REFUSED: '{norm}' needs --note naming what went wrong (cite the task-record decision)."
    return dict(spec, norm=norm, passed=spec['norm'], precision=precision, note=note), None


def _request_matches(dispatches, request):
    """The (run, label, record path) triples a request names loosely: its text inside the key or
    record path, or its record-file stem equal to the label."""
    text = str(request).replace(chr(92), '/').lower()
    stem = text.rsplit('/', 1)[-1]
    stem = stem[:-len('.record.json')] if stem.endswith('.record.json') else stem
    return [(run, lab, path) for run, lab, path in dispatches
            if text in f'{run}:{lab}'.lower() or text in path.replace(chr(92), '/').lower() or stem == lab.lower()]


def _refusal_lines(label, rows):
    """The lines of a refusal for a request that names no dispatch: the session's dispatches that match it,
    else the first ones, and the count of those not listed."""
    paths = {(r['run'], r['label']): r.get('record_path') or '' for r in rows}
    every = [(run, lab, path) for (run, lab), path in paths.items()]
    near = _request_matches(every, label)
    shown = (near or every)[:LIST_CAP]
    lines = [f'REFUSED: "{label}" names no dispatch of this session.',
             f'Dispatches that match ({len(near)}):' if near else f'No dispatch matches; {len(every)} in the session:']
    lines += [f'  {run}:{lab}' + (f'  {path}' if path else '') for run, lab, path in shown]
    hidden = len(near or every) - len(shown)
    if hidden:
        lines.append(f'  {hidden} more not shown')
    return lines


def _rate_row(session_dir, rows, archived, spec, ledger_rows=None):
    """(archive row, printed lines, refusal lines) for one validated rating. A dispatch already archived keeps
    its recorded facts and takes the new judgment; any other is priced now, so the rating needs no later step.
    `ledger_rows` is the review ledger a mandate entry with no outcome reads (`fill_mandate_outcomes`)."""
    label = spec['label']
    matches = [r for r in rows if f"{r['run']}:{r['label']}" == label] \
        or [r for r in rows if r['label'] == label] \
        or [r for r in rows if r.get('record_path') and _same_file(r['record_path'], label)]
    if len(matches) != 1:
        if matches:
            lines = [f'REFUSED: "{label}" names {len(matches)} dispatches; rate one of (key or record path):']
            lines += [f"  {r['run']}:{r['label']}" + (f"  {r['record_path']}" if r.get('record_path') else "")
                      for r in matches[:LIST_CAP]]
            return None, [], lines
        return None, [], _refusal_lines(label, rows)
    named = matches[0]
    key = f"{named['run']}:{named['label']}"
    old = archived.get((named['run'], named['label']))
    if old is not None:
        row = {k: v for k, v in old.items() if k not in RATING_FIELDS}
    else:
        if _manifest_status(named.get('state')) not in ('completed', 'failed', 'no-record'):
            return None, [], [f"REFUSED: {key} is {named.get('state') or 'unknown'}; rate it when it has ended."]
        row = _priced_row(session_dir, named)
    effort = spec['effort']
    if row.get('effort', '?') == '?' and not effort:
        return None, [], [f"REFUSED: {key} has no recorded effort pin; pass --effort <pin>."]
    seats = [row] + [r for r in rows if r is not named]
    if spec['mandates'] and any('outcome' not in m for m in spec['mandates'].values()):
        filled, why = fill_mandate_outcomes(row, seats, spec['mandates'], ledger_rows)
        if filled is None:
            return None, [], [f"REFUSED: {key} mandates need an outcome ({why}); "
                              f"pass each one's outcome ({'|'.join(MANDATE_OUTCOMES)})."]
        spec, refusal = _settle_rating(dict(spec, mandates=filled))
        if spec is None:
            return None, [], [refusal]
    extra = {k: v for k, v in (('note', spec['note']), ('effort', effort), ('tier', spec['tier']),
                               ('mandates', spec['mandates']), ('probe', spec['probe']),
                               ('measurement', spec['measurement'])) if v}
    if spec['shape'] is not None:
        extra.update(shape=spec['shape'], shape_model=row.get('model'),
                     shape_profile=_sidecar_shape(row) if row.get('source') == 'sidecar' else row.get('profile'),
                     shape_rated_at=datetime.now(timezone.utc).isoformat())
    norm, precision = spec['norm'], spec['precision']
    apply_verdict(row, dict(extra, outcome=norm))
    attach_review_ledger([row], load_review_ledger())
    attach_seat_overlap([row], session_seat_overlaps(session_dir))
    _stamp([row])
    line = f'rated {key}: {norm}'
    if precision is not None:
        line += (f" (precision: {precision['invalid']} of {precision['findings']} invalid, "
                 f"{precision['fabricated']} fabricated)")
        if spec['passed'] != norm:
            line += f"; passed {spec['passed']}"
    return row, [line], []


def rate_batch(session_dir, requests, with_sidecar=True):
    """Write each request's judgment onto its job's archive row, reading the session's dispatches once for all.
    A request is {label, outcome, note?, effort?, tier?, shape?, mandates?, probe?, measurement?}; one that fails
    validation or names no single dispatch is refused and the rest are still written. Returns 0 when every
    request was rated, else 1."""
    specs = [_rating_spec(req) for req in requests]
    rows, archived, error = [], {}, None
    if any(spec for spec, _ in specs):
        rows, error = session_dispatches(session_dir, with_sidecar=with_sidecar)
        archived = archived_by_pair()
    ledger_rows = load_review_ledger() if any(
        spec and spec['mandates'] and any('outcome' not in m for m in spec['mandates'].values())
        for spec, _ in specs) else None
    out, refused = [], 0
    for spec, refusal in specs:
        row, lines, refusals = (None, [], [refusal]) if spec is None else _rate_row(
            session_dir, rows, archived, spec, ledger_rows)
        if row is not None:
            pair = (row['run'], row['label'])
            if pair in archived:
                _replace_archived(row)
            elif _archive_rows_atomic([row])[2]:
                row, lines, refusals = None, [], [f"REFUSED: run {row['run']} is ignored."]
        if row is None:
            out.extend(refusals)
            refused += 1
            continue
        archived[pair] = row
        out.extend(lines)
    if error:
        out.append(f'sidecar dispatches unreadable ({error}); only Workflow ones could be named.')
    for line in out:
        w(line)
    return 1 if refused else 0


def rate(session_dir, label, outcome, note=None, effort=None, tier=None, mandates=None,
         probe=False, with_sidecar=True, shape=None, measurement=False):
    """Record what was wrong with one dispatch, and optionally its shape judgment."""
    return rate_batch(session_dir, [dict(label=label, outcome=outcome, note=note, effort=effort, tier=tier,
                                         mandates=mandates, probe=probe, shape=shape,
                                         measurement=measurement)], with_sidecar)


def _sessions_in(directory, diagnostics=None):
    """Every session dir with a workflows/ dir directly under `directory`."""
    try:
        names = sorted(os.listdir(directory))
    except OSError as exc:
        _input_diagnostic(diagnostics, 'project-directory', directory, 'unreadable', exc)
        return
    for name in names:
        session = os.path.join(directory, name)
        if os.path.isdir(os.path.join(session, 'workflows')):
            yield session


def _project_sessions(diagnostics=None):
    """Every session dir with a workflows/ dir under this project's Claude Code project dirs."""
    projects = _candidate_project_dirs(strict=True)
    if not projects:
        _input_diagnostic(diagnostics, 'project-directory', os.getcwd(), 'no-match')
    for project in projects:
        yield from _sessions_in(project, diagnostics)


def _session_of_run(sessions_root=None):
    """{run_id: session dir}. With `sessions_root`, the sessions directly under that directory; otherwise this
    project's on-disk sessions, which are matched from the cwd."""
    out = {}
    for session in (_sessions_in(sessions_root) if sessions_root else _project_sessions()):
        try:
            for fn in os.listdir(os.path.join(session, 'workflows')):
                if fn.endswith('.json'):
                    out[fn[:-5]] = session
        except OSError:
            continue
    return out


def _norm_effort(v):
    """PINS values drift in shape: 'medium', 'opus/medium', 'opus/medium x9',
    or {'model': ..., 'effort': ...}. Reduce each to the bare effort token."""
    if isinstance(v, dict):
        v = v.get('effort', '?')
    v = str(v)
    v = bare_effort(v)
    m = re.match(r'(low|medium|high|xhigh|max)\b', v)
    return m.group(1) if m else '?'


def efforts_for(run):
    """label -> effort, merged over every PINS log line (an engine may log one per phase), else a
    static opts-literal scan."""
    pins = {}
    for line in run.get('logs') or []:
        s = str(line).strip()
        if s.startswith('PINS '):
            try:
                raw = json.loads(s[5:])
                pins.update({k: _norm_effort(v) for k, v in raw.items()})
            except Exception:
                pass
    if pins:
        return pins
    out = {}
    for blk in re.findall(r'\{[^{}]*\}', run.get('script') or ''):
        lab = re.search(r"label:\s*['\"]([^'\"]+)['\"]", blk)
        eff = re.search(r"effort:\s*['\"](\w+)['\"]", blk)
        if lab and eff:
            out[lab.group(1)] = eff.group(1)
    return out


def _role_tier(token):
    """The role tier a token names (`validation` folds onto `fanout`), else None."""
    try:
        return model_registry.canonical_tier(token)
    except model_registry.RegistryError:
        return None


def pin_tokens(run):
    """label -> {'tier', 'pick', 'spec'}: the launch facts a PINS value carries as `tier:`, `pick:` and
    `spec:` suffixes, merged over every PINS log line (an engine may log one per phase). One parser:
    `tiers_for` is its tier-only view, and the row builders take pick and spec from the same read. A role
    tier is stored canonical; the engine's `-` (no tier) and a missing suffix store nothing, and any other
    token is kept as written so the readout counts it as unparseable rather than guessing."""
    tokens = {}
    for line in run.get('logs') or []:
        s = str(line).strip()
        if s.startswith('JUSTIFICATION '):
            try:
                raw = json.loads(s[len('JUSTIFICATION '):])
            except ValueError:
                continue
            for label, text in (raw.items() if isinstance(raw, dict) else ()):
                if isinstance(text, str) and text:
                    tokens.setdefault(label, {})['justification'] = text
            continue
        if not s.startswith('PINS '):
            continue
        try:
            raw = json.loads(s[5:])
        except ValueError:
            continue
        for label, value in (raw.items() if isinstance(raw, dict) else ()):
            text = str(value)
            entry = tokens.setdefault(label, {})
            tier = re.search(r'\btier:(\S+)', text)
            if tier and tier.group(1) != '-':
                entry['tier'] = _role_tier(tier.group(1)) or tier.group(1)
            for key in ('pick', 'spec'):
                found = re.search(r'\b%s:(\S+)' % key, text)
                if found and found.group(1) != '-':
                    entry[key] = found.group(1)
            for token, key in (('req', 'requestedEffort'), ('case', 'effortCase')):
                found = re.search(r'\b%s:(\S+)' % token, text)
                if found and found.group(1) != '-':
                    entry[key] = found.group(1)
    return {label: entry for label, entry in tokens.items() if entry}


def tiers_for(run):
    """label -> tier: the tier-only view of `pin_tokens`."""
    return {label: entry['tier'] for label, entry in pin_tokens(run).items() if entry.get('tier')}


def _ensure_effort_evidence(row):
    """Keep the legacy effort alias while naming what was and was not observed."""
    requested = row.get('requested_effort', row.get('effort', '?')) or '?'
    row['requested_effort'] = requested
    row['effort'] = requested
    row.setdefault('observed_effort', None)
    return row


def run_date_of(value):
    """UTC date (YYYY-MM-DD) of a run instant, or None when unrecoverable.

    Accepts an ISO-8601 string, epoch-millis (Workflow `startedAt`/`startTime`),
    or the synthetic sidecar run id 'sidecar-<iso>-<label>'. Never falls back to
    today: the archive date is a different fact, and a wrong run date is
    indistinguishable from a right one.
    """
    if value is None or value == '?':
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000.0, timezone.utc).strftime('%Y-%m-%d')
        except (ValueError, OSError, OverflowError):
            return None
    if not isinstance(value, str):
        return None
    v = value.strip()
    if v.startswith('sidecar-'):
        v = v[len('sidecar-'):]
    m = re.match(r'(\d{4}-\d{2}-\d{2})(?:[T ]|$)', v)
    return m.group(1) if m else None


def agent_usage(run_dir):
    """agentId -> token/turn/tool/wall usage from the transcripts.

    ONE API CALL PER `message.id`, never one per record. An assistant message
    spanning several content blocks is written as several JSONL lines that each
    repeat the SAME `message.usage`, so accumulating per record double-counts
    tokens, turns and tool calls alike. Measured 2026-08-19 over one six-agent
    run: 132 assistant records for 66 real calls -- an even 2.00x overall, and
    NOT uniform per agent (1.69x-2.47x), so it inflated effort RATIOS as well as
    absolute figures. Every median and rung multiplier published before that date
    carries the inflation.

    Grouping invariants, verified rather than assumed (all 66 groups): within one
    message.id, cache_read / cache_creation / input are constant and output is
    monotonic non-decreasing -- so the LAST record holds the finalized usage and
    the complete content array. The reducer is transcript_usage.reduce_records, shared with
    plan_usage_calc.py.
    """
    usage = {}
    if not os.path.isdir(run_dir):
        return usage
    try:
        names = os.listdir(run_dir)
    except OSError:
        return usage
    for fn in names:
        if not (fn.startswith('agent-') and fn.endswith('.jsonl')):
            continue
        aid = fn[len('agent-'):-len('.jsonl')]
        red = transcript_usage.reduce_records(_iter_jsonl_objects(os.path.join(run_dir, fn)))
        calls = red['calls']
        first, last = red['first'], red['last']
        served, efforts, recs = red['models'], red['efforts'], red['recs']
        initial_usage = 0 if calls else None
        u = dict(inp=initial_usage, out=initial_usage, cw=initial_usage, cr=initial_usage,
                 turns=len(calls), tools=0, recs=recs, secs=None)
        usage_fields = {
            'inp': 'input_tokens', 'out': 'output_tokens',
            'cw': 'cache_creation_input_tokens', 'cr': 'cache_read_input_tokens',
        }
        for _mid, record in calls:
            m = record['message']
            us = m.get('usage') if isinstance(m.get('usage'), dict) else {}
            for target, source in usage_fields.items():
                value = _optional_number(us.get(source))
                u[target] = None if u[target] is None or value is None else u[target] + value
            for b in (m.get('content') or []):
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    u['tools'] += 1
        if first and last:
            u['secs'] = (last - first).total_seconds()
        u['first_ts'] = first.isoformat() if first else None
        # The model the transcript reports as served; the requested pin lives on the workflow record.
        # Native-transport rows only: a proxied sidecar child echoes its own pin, so its self-report
        # is not authority (gotcha_self_reported_model_identity_is_not_authority).
        u['requests'] = [model_registry.normalize_request(transcript_usage.call_usage(mid, record))
                         for mid, record in calls]
        u['tier_basis'] = 'per-request'
        u['served_model'] = _one_or_mixed(served)
        # The effort the client SENT on each turn (top-level `effort` on assistant records): recorded,
        # not server-attested. Absent when the model takes no effort parameter.
        u['served_effort'] = _one_or_mixed(efforts)
        usage[aid] = u
    return usage


def _one_or_mixed(values):
    """None for no values, the value for one, 'mixed:a,b' for several."""
    return None if not values else sorted(values)[0] if len(values) == 1 else 'mixed:' + ','.join(sorted(values))


def transcript_identity(path):
    """(served model, recorded effort) over one Claude Code transcript's assistant records — the
    same fields `agent_usage` reads, for a transcript outside a Workflow run dir (a sidecar child).

    Two kinds of row are not an identity. A `<synthetic>` model is an API-error placeholder, a
    model nobody chose (12 of 38 measured sessions read as `mixed:<synthetic>,…` without this). A
    sidechain row is a subagent's own turn: in a SESSION transcript it is delegated work and must
    not name the session's model. But a run dir's `agent-<id>.jsonl` IS a file of sidechain rows,
    and its caller (`_read_transcript`, `_contradiction`) wants that subagent's model, so when every
    assistant row is a sidechain the transcript keeps them."""
    models, efforts = set(), set()
    side_models, side_efforts = set(), set()
    for o in _iter_jsonl_objects(path):
        if o.get('type') != 'assistant':
            continue
        m = o.get('message')
        model = m.get('model') if isinstance(m, dict) and isinstance(m.get('model'), str) and m['model'] else None
        if model == model_tier_readout.SYNTHETIC:
            continue
        effort = o.get('effort') if isinstance(o.get('effort'), str) and o['effort'] else None
        into = (side_models, side_efforts) if o.get('isSidechain') else (models, efforts)
        if model:
            into[0].add(model)
        if effort:
            into[1].add(effort)
    if not models and not efforts:
        models, efforts = side_models, side_efforts
    return _one_or_mixed(models), _one_or_mixed(efforts)


def _task_claims():
    """{(source, key): task_id} from every job a task record holds, live or archived
    (`task_record.all_jobs`): a Workflow row is claimed by run id, a sidecar row by label. The record is the join key's owner; a row no
    record claims reads task_id None, so a partial join is visible rather than silently pooled."""
    claims = {}
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import task_record
        directory = task_record.record_dir()
        for name in os.listdir(directory):
            if not name.endswith('.json'):
                continue
            task_id = name[:-5]
            for job in task_record.all_jobs(task_id):
                if job.get('source') == 'workflow' and job.get('run_id'):
                    claims[('workflow', str(job['run_id']))] = task_id
                elif job.get('source') == 'sidecar' and job.get('label'):
                    claims[('sidecar', str(job['label']))] = task_id
    except Exception:
        return claims
    return claims


MODEL_FAMILIES = model_tier_readout.MODEL_FAMILIES


def model_mismatches(rows):
    """One line per Workflow row whose served model does not honor its requested pin, then one per
    row whose recorded effort differs from a known requested effort.

    A pin naming a family (`sonnet`) is honored by any served id carrying that token
    (`claude-sonnet-5`); a full-id pin must match exactly, after dropping a client
    context-window suffix (`claude-opus-5[1m]`), which the served id never carries.
    Rows with no served model, and sidecar rows, never mismatch: there is nothing
    attested to compare.
    """
    lines = []
    for r in rows:
        served, pin = r.get('served_model'), bare_model(r.get('model'))
        if r.get('source') == 'sidecar' or not served or not pin or pin == '?':
            continue
        ids = served[len('mixed:'):].split(',') if served.startswith('mixed:') else [served]
        honored = all((pin in sid.split('-')) if pin in MODEL_FAMILIES else (pin == sid) for sid in ids)
        if not honored:
            lines.append('MODEL MISMATCH %s:%s requested %s served %s'
                         % (r.get('run', '?'), r.get('label', '?'), pin, served))
    for r in rows:
        requested, recorded = r.get('requested_effort'), r.get('served_effort')
        if r.get('source') == 'sidecar' or not recorded or requested in (None, '', '?'):
            continue
        if recorded != requested:
            lines.append('EFFORT MISMATCH %s:%s requested %s recorded %s'
                         % (r.get('run', '?'), r.get('label', '?'), requested, recorded))
    return lines


def collect(session, diagnostics=None):
    rows = []
    wdir = os.path.join(session, 'workflows')
    if not os.path.isdir(wdir):
        _input_diagnostic(diagnostics, 'workflow-directory', wdir, 'missing')
        return rows
    try:
        names = sorted(os.listdir(wdir))
    except OSError as exc:
        _input_diagnostic(diagnostics, 'workflow-directory', wdir, 'unreadable', exc)
        return rows
    claims = _task_claims()
    for fn in names:
        if not fn.endswith('.json'):
            continue
        rows.extend(run_rows(session, fn[:-5], diagnostics, claims))
    return rows


def run_rows(session, run_id, diagnostics=None, claims=None):
    """One row per agent of one Workflow run: requested pin, served model, recorded effort, usage.
    `run_id` is the journal's file stem under `<session>/workflows/`."""
    run = _read_json_object(os.path.join(session, 'workflows', run_id + '.json'), diagnostics, 'workflow')
    if not run:
        return []
    claims = _task_claims() if claims is None else claims
    rows = []
    rid = run.get('runId') or run_id
    eff, pins = efforts_for(run), pin_tokens(run)
    session_id = os.path.basename(os.path.abspath(session))
    usage = agent_usage(os.path.join(session, 'subagents', 'workflows', rid))
    for e in progress_agents(run):
        aid = e.get('agentId')
        u = usage.get(aid, dict(inp=None, out=None, cw=None, cr=None, turns=None,
                                tools=None, recs=None, secs=None, first_ts=None,
                                served_model=None, served_effort=None))
        cost = agent_cost(u)
        # Run date, most specific source first: this agent's own start, the
        # workflow record's instant, then the transcript's earliest turn.
        run_date = (run_date_of(e.get('startedAt')) or run_date_of(e.get('queuedAt'))
                    or run_date_of(run.get('timestamp')) or run_date_of(run.get('startTime'))
                    or run_date_of(u.pop('first_ts', None)))
        u.pop('first_ts', None)
        base = _agent_base(rid, run, e, eff, pins)
        rows.append(dict(
            base, phase=e.get('phaseTitle') or '', agent_id=aid, session_id=session_id,
            requested_effort=base['effort'], observed_effort=u.get('served_effort'),
            run_date=run_date, task_id=claims.get(('workflow', rid)),
            cost=cost, qcost=quota_cost(cost, u.get('served_model') or e.get('model') or ''),
            list_usd=list_usd(u.get('served_model') or e.get('model') or '', u), **u))
    return rows


def _state_from_exit_code(exit_code):
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        return 'unknown'
    return 'completed' if exit_code == 0 else 'exit-' + str(exit_code)


def collect_sidecar(ledger=SIDECAR_LEDGER, include_unlabeled=False, diagnostics=None):
    """Sidecar spend-ledger rows shaped for the archive. Marked source='sidecar';
    cost_usd is real dollars; normalized `cost` stays unknown so sidecar rows can
    never leak into normalized-token totals. Run id is synthetic and stable across invocations.

    Unlabeled rows (no -l at dispatch: legacy history, benchmark arms, ad-hoc
    probes) are skipped by default -- they cannot be attributed or rated per
    label. --sidecar-all surfaces them for spend audits."""
    rows = []
    claims = _task_claims()
    for rec in (rec for file in spend_ledger.paths(ledger)
                for rec in _iter_jsonl_objects(file, diagnostics, 'sidecar-ledger')):
        if not rec.get('label') and not include_unlabeled:
            continue
        rec = model_registry.reprice_record(rec, ledger)
        lab = str(rec.get('label') or '(unlabeled)')
        ts = rec.get('timestamp') or '?'
        duration = _optional_number(rec.get('durationMs'))
        requested_effort = rec.get('effort') or '?'
        identity = model_registry.record_identity(rec, token=rec.get('requestedModel'))
        rows.append(dict(
            run=f'sidecar-{ts}-{lab}', run_date=run_date_of(ts),
            workflow='sidecar', phase='', agent_id='',
            label=lab, model=str(identity['model'] or '?'), model_observed=identity['modelObserved'],
            identity_basis=identity['basis'],
            effort=requested_effort, requested_effort=requested_effort,
            observed_effort=None,
            state=_state_from_exit_code(rec.get('exitCode')),
            source='sidecar', cost=None, cost_usd=_spend_usd(rec), list_usd=rec.get('costUSD'),
            currency=rec.get('costModel'), tier_basis=rec.get('costTierBasis', 'untiered'),
            price_multiplier=rec.get('priceMultiplier') or 1.0,
            cost_basis=rec.get('costBasis') or '', task_id=claims.get(('sidecar', lab)),
            inp=_optional_number(rec.get('inputTokens')),
            out=_optional_number(rec.get('outputTokens')),
            cw=_optional_number(rec.get('cacheWriteTokens')),
            cr=_optional_number(rec.get('cacheReadTokens')), recs=None,
            turns=_optional_number(rec.get('numTurns')),
            tools=_optional_number(rec.get('toolCalls')),
            secs=duration / 1000.0 if duration is not None else None))
    return rows


class ManifestError(ValueError):
    """A seed cannot be joined to exactly one evidence row per job."""


def _pin_basis(value):
    """{'pick', 'spec'} a record's `pinBasis` names, or {} for an absent or non-enum value.
    The launcher refuses an illegal `-Y` before any spend, so a reader must not launder one into a row:
    a value the enums do not name records neither, which the readouts count as unrecorded."""
    parts = str(value).split(',') if value is not None else []
    if len(parts) != 2:
        return {}
    pick, spec = parts[0].strip(), parts[1].strip()
    if pick in model_tier_readout.PICK_KINDS and spec in model_tier_readout.SPEC_KINDS:
        return {'pick': pick, 'spec': spec}
    return {}


def _sidecar_record_row(path, record=None, diagnostics=None, claims=None, priced=True):
    """One explicit -R record shaped for manifest and archive consumers. `claims` is `_task_claims()`
    when the caller reads many records."""
    rec = (record if isinstance(record, dict) else
           _read_json_object(path, diagnostics, 'sidecar-record'))
    if not rec:
        return None
    if priced:
        rec = model_registry.reprice_record(rec, path)
    label = rec.get('label')
    if not label:
        _input_diagnostic(diagnostics, 'sidecar-record', path, 'invalid',
                          'record has no label')
        return None
    label = str(label)
    profile = rec.get('toolProfile')
    recorded = {key: value for key, value in (
        ('tier', profile.get('tier') if isinstance(profile, dict) else None),
        ('session_id', rec.get('parentSessionId'))) if value}
    recorded.update(_pin_basis(rec.get('pinBasis')))
    exit_code = rec.get('exitCode')
    timestamp = rec.get('timestamp') or '?'
    launch_id = rec.get('launchId')
    duration = _optional_number(rec.get('durationMs'))
    model_ms = _optional_number(rec.get('apiDurationMs'))
    requested_effort = rec.get('effort') or '?'
    identity = model_registry.record_identity(rec, token=rec.get('requestedModel'))
    return dict(
        source='sidecar', label=label,
        task_id=(_task_claims() if claims is None else claims).get(('sidecar', label)),
        run=('sidecar-' + str(launch_id) if launch_id
             else 'sidecar-' + str(timestamp) + '-' + label),
        timestamp=timestamp,
        run_date=run_date_of(timestamp), workflow='sidecar', phase='', agent_id='',
        model=str(identity['model'] or '?'), model_observed=identity['modelObserved'],
        identity_basis=identity['basis'],
        effort=requested_effort, requested_effort=requested_effort,
        observed_effort=None,
        state=_state_from_exit_code(exit_code),
        transport=rec.get('transport'), currency=rec.get('costModel'),
        record_path=os.path.abspath(path), cost=None, tier_basis=rec.get('costTierBasis', 'untiered'),
        price_multiplier=rec.get('priceMultiplier') or 1.0,
        cost_usd=_spend_usd(rec), list_usd=rec.get('costUSD'), cost_basis=rec.get('costBasis') or '',
        inp=_optional_number(rec.get('inputTokens')),
        out=_optional_number(rec.get('outputTokens')),
        cw=_optional_number(rec.get('cacheWriteTokens')),
        cr=_optional_number(rec.get('cacheReadTokens')), recs=None,
        turns=_optional_number(rec.get('numTurns')),
        tools=_optional_number(rec.get('toolCalls')),
        secs=duration / 1000.0 if duration is not None else None,
        model_secs=model_ms / 1000.0 if model_ms is not None else None, **recorded)


def collect_sidecar_records(record_dir, diagnostics=None):
    """Read per-job `*.record.json` files without touching the spend ledger."""
    rows = []
    if not record_dir:
        return rows
    if not os.path.isdir(record_dir):
        _input_diagnostic(diagnostics, 'sidecar-record-directory', record_dir, 'missing')
        return rows
    claims = _task_claims()
    for base, _, names in os.walk(record_dir):
        for name in sorted(names):
            if not name.endswith('.record.json'):
                continue
            path = os.path.join(base, name)
            row = _sidecar_record_row(path, diagnostics=diagnostics, claims=claims)
            if row:
                rows.append(row)
    return rows


def _iso_instant(value):
    try:
        instant = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return instant.replace(tzinfo=instant.tzinfo or timezone.utc)
    except (TypeError, ValueError):
        return None


def _session_parent(session):
    name = os.path.basename(os.path.normpath(str(session)))
    return name[:-len('.jsonl')] if name.endswith('.jsonl') else name


def _inventory_entry(index, out_dir, parent, path):
    """(inventory, job): the fan-out inventory of this parent session that lists `path`, and its `{label,
    launchId}` job; ({}, {}) when none does. `index` is one collect call's cache, keyed by the normalized out dir and
    parent, so an inventory is read once however many rows it lists."""
    key = (parent, _file_key(out_dir) or out_dir)
    if key not in index:
        index[key] = {}
        for found in job_state.inventories(out_dir):
            data = _read_json_object(found) or {}
            for job in (data.get('jobs') or []) if data.get('parentSessionId') == parent else []:
                if isinstance(job, dict) and isinstance(job.get('recordPath'), str) and _file_key(job['recordPath']):
                    index[key].setdefault(_file_key(job['recordPath']), (data, job))
    return index[key].get(_file_key(path), ({}, {}))


def _mark_probe(row, inventory):
    """`row` marked `instrument` when the fan-out that launched it declared `probe` (its jobs file's run-level
    flag, which `sidecar_fanout.py` writes on the inventory): a sidecar probe is a benchmark run, as a Workflow
    call declaring `args.probe` is."""
    if inventory.get('probe') is True:
        row['instrument'] = True
    return row


def _bodyless_sidecar_row(path, line, parent, claims, index):
    """The row for a run that ended and left its record empty (stopped through `reap.py`, killed, or a launcher that
    exited before the child reported). It carries what the session's index line proves, and no token or cost, which the
    rater's `--effort` fills."""
    label = str(line.get('label') or os.path.basename(path).replace('.record.json', ''))
    timestamp = _line_time(line).strftime('%Y-%m-%dT%H:%M:%SZ')
    return _mark_probe(dict(
        source='sidecar', label=label, task_id=claims.get(('sidecar', label)),
        run='sidecar-' + str(line.get('launch') or timestamp + '-' + label),
        timestamp=timestamp, run_date=run_date_of(timestamp), workflow='sidecar', phase='', agent_id='',
        model='?', model_observed=False, identity_basis=None, effort='?', requested_effort='?',
        observed_effort=None, state='no-record', transport=None, currency=None,
        record_path=os.path.abspath(path), cost=None, tier_basis='untiered', price_multiplier=1.0,
        cost_usd=None, list_usd=None, cost_basis='', inp=None, out=None, cw=None, cr=None, recs=None,
        turns=None, tools=None, secs=None, session_id=parent), _inventory_entry(index, os.path.dirname(path), parent, path)[0])


def _line_time(line):
    return datetime.fromtimestamp(line.get('at') or 0, timezone.utc)


def collect_session_sidecar(session, diagnostics=None, priced=True):
    """Sidecar rows with exact record evidence launched by this session only. `priced=False` skips
    repricing each record from its transcript; rows then carry the recorded cost."""
    expected_parent = _session_parent(session)
    claims = _task_claims()
    rows = []
    inventories = {}
    for path, line in sorted(job_state.launches(expected_parent).items()):
        # A launcher creates its record empty and fills it at exit. A running record is not yet a dispatch; one that
        # ended nonzero with nothing written failed before its child reported; an empty one whose job ended clean or
        # died (as after `reap.py`) is a bodyless dispatch row.
        present = os.path.isfile(path)
        if not present or os.path.getsize(path) == 0:
            run = job_state.Run(path)
            if run.state == 'ended' and run.code != '0':
                _input_diagnostic(diagnostics, 'session-sidecar-record', path, 'launch-failed',
                                  f'exit {run.code}, record never written')
                continue
            if present:
                if run.state in ('ended', 'died'):
                    rows.append(_bodyless_sidecar_row(path, line, expected_parent, claims, inventories))
                continue
        record = _read_json_object(path, diagnostics, 'session-sidecar-record')
        if not record or record.get('parentSessionId') != expected_parent:
            continue
        row = _sidecar_record_row(path, record, diagnostics, claims, priced)
        if not row:
            continue
        # The fan-out's inventory holds the effort fields its record lacks (`sidecar_fanout._inventory_job`).
        inventory, job = _inventory_entry(inventories, os.path.dirname(path), expected_parent, path)
        row.update(_effort_fields(job))
        _mark_probe(row, inventory)
        recorded_at = _iso_instant(row.get('timestamp'))
        if line.get('at') and (not recorded_at or recorded_at < _line_time(line).replace(microsecond=0)):
            continue
        rows.append(row)
    return rows + collect_session_ai_worker(session, diagnostics)


def ai_worker_call_id(row):
    """The call's own id: the ledger's `call_id`. A row the server wrote before it has none, so a hash of
    its stamp, tool and caller names it the same on every read."""
    if row.get('call_id'):
        return str(row['call_id'])
    stamp = '|'.join(str(row.get(key) or '') for key in ('ts', 'tool', 'caller_session'))
    return hashlib.sha1(stamp.encode('utf-8')).hexdigest()[:16]


def _ai_worker_session_lines(path, needle):
    """Lines of one ledger file that name the session. The ledger is machine-global, up to 4 MB, and read on
    every rating, so a line of another session is dropped before it is parsed. A missing file is no calls."""
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                if needle in line:
                    yield line
    except FileNotFoundError:
        return


def collect_session_ai_worker(session, diagnostics=None):
    """Rows for the ai-worker server's calls this session made, read from its call ledger and that
    ledger's one rotation. A row is a dispatch the rating reads like a sidecar dispatch (`source` 'sidecar',
    rated by --rate under `ai-worker-<call id>:<call id>`). A skipped call sent nothing and is no dispatch.
    The session is the server's start environment (`caller_session`). An unreadable ledger raises, so the
    caller reports the debt as unknown."""
    parent = _session_parent(session)
    needle = parent
    rows = []
    for path in (AI_WORKER_LEDGER + '.1', AI_WORKER_LEDGER):
        for line in _ai_worker_session_lines(path, needle):
            try:
                rec = json.loads(line)
            except (json.JSONDecodeError, TypeError) as exc:
                _input_diagnostic(diagnostics, 'ai-worker-ledger', path, 'malformed', str(exc))
                continue
            if not isinstance(rec, dict) or rec.get('caller_session') != parent or rec.get('outcome') == 'skipped':
                continue
            call = ai_worker_call_id(rec)
            stamp = rec.get('ts') or '?'
            tokens, prompt = _optional_number(rec.get('tokens')), _optional_number(rec.get('prompt_tokens'))
            total_ms = _optional_number(rec.get('total_latency_ms'))
            effort = rec.get('effort') or '?'
            rows.append(dict(
                source='sidecar', label=call, task_id=None, run='ai-worker-' + call,
                timestamp=stamp, run_date=run_date_of(stamp), workflow='ai-worker', phase='', agent_id='',
                model=str(rec.get('model') or '?'), model_observed=bool(rec.get('model')),
                identity_basis='ai-worker-ledger', effort=effort, requested_effort=effort, effort_requested=effort,
                observed_effort=None,
                state='completed' if rec.get('outcome') == 'served' else 'failed',
                transport=rec.get('backend'), currency=None, record_path=None, cost=None,
                tier_basis='untiered', price_multiplier=1.0, cost_usd=_optional_number(rec.get('cost')),
                list_usd=None, cost_basis='',
                inp=prompt, out=tokens - prompt if tokens is not None and prompt is not None else None,
                cw=None, cr=None, recs=None, turns=_optional_number(rec.get('attempts')), tools=None,
                secs=total_ms / 1000.0 if total_ms is not None else None))
    return rows


MANIFEST_REQUEST_KEYS = ('role', 'model', 'effort', 'transport', 'currency', 'agentType', 'shape')


def _manifest_requested(job):
    if isinstance(job.get('requested'), dict):
        return dict(job['requested'])
    return {key: job.get(key) for key in MANIFEST_REQUEST_KEYS}


def seed_from_jobs(jobs):
    """The manifest seed for dispatched jobs: each job's requested fields, from a dispatch.js args object's
    `jobs`, a sidecar jobs file, or a sidecar record's requested pin (`model`, `effort`)."""
    rows = []
    for job in jobs or []:
        if isinstance(job, dict) and job.get('label'):
            rows.append(dict({'label': job['label']}, **{key: job.get(key) for key in MANIFEST_REQUEST_KEYS}))
    return {'schemaVersion': 1, 'jobs': rows}


def _manifest_status(state):
    value = str(state or 'unknown').lower()
    if value in ('completed', 'done', 'succeeded', 'success'):
        return 'completed'
    if value.startswith('exit-') or value in ('failed', 'error', 'cancelled', 'canceled'):
        return 'failed'
    return value


def _model_identity(value):
    """The registry id an alias or id names; the bare token when the registry does not know it."""
    bare = bare_model(value)
    try:
        return model_registry.resolve(bare)['id']
    except model_registry.RegistryError:
        row = model_registry.row_by_id(bare)
        return row['id'] if row else bare


def _route_identity(value):
    try:
        return model_registry.route_of(str(value))
    except model_registry.RegistryError:
        return str(value)


def manifest_drift(requested, effective):
    """[{field, requested, effective}] for `model`, `transport` and `currency` where the requested
    value is set, the effective value is attested and they differ. Models compare as registry ids
    and transports as routes, so an alias and its id, or a plan and its route, never drift. A
    `mixed:a,b` served set drifts when any member differs.
    `effort` is absent: the evidence attests only the requested rung."""
    identity = {'model': _model_identity, 'transport': _route_identity, 'currency': str}
    drift = []
    for field, resolve_value in identity.items():
        want, got = requested.get(field), effective.get(field)
        if want in (None, '') or got in (None, '', '?'):
            continue
        served = str(got)[len('mixed:'):].split(',') if str(got).startswith('mixed:') else [got]
        if any(resolve_value(want) != resolve_value(one) for one in served):
            drift.append({'field': field, 'requested': want, 'effective': got})
    return drift


def build_manifest(seed, workflow_rows, sidecar_rows, verdicts=None):
    """Join each seed label to exactly one Workflow or sidecar evidence row."""
    if not isinstance(seed, dict) or not isinstance(seed.get('jobs'), list) or not seed['jobs']:
        raise ManifestError('manifest seed needs a non-empty jobs array')
    jobs = seed['jobs']
    labels = [job.get('label') for job in jobs if isinstance(job, dict)]
    if len(labels) != len(jobs) or any(not label for label in labels):
        raise ManifestError('every manifest seed job needs a label')
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    if duplicates:
        raise ManifestError('duplicate seed label(s): ' + ', '.join(duplicates))

    evidence = []
    for row in workflow_rows or []:
        evidence.append(dict(row, source=row.get('source') or 'workflow'))
    evidence.extend(dict(row, source='sidecar') for row in (sidecar_rows or []))
    verdicts = verdicts or {}
    out = []
    for job in jobs:
        label = job['label']
        matches = [row for row in evidence if row.get('label') == label]
        if len(matches) != 1:
            raise ManifestError('%s evidence rows for label %s; expected exactly 1'
                                % (len(matches), label))
        row = matches[0]
        source = row['source']
        outcome = verdicts.get(f"{row.get('run')}:{label}")
        outcome = norm_outcome(outcome) if outcome else None
        if outcome not in OUTCOMES:
            outcome = None
        # A sidecar record's `model` is its attested servedModel; a Workflow row's `model` is the
        # requested pin, so its served model comes from the transcript (None when unrecorded).
        effective_model = row.get('model') if source == 'sidecar' else row.get('served_model')
        if effective_model == '?':
            effective_model = None
        effective_transport = row.get('transport') if source == 'sidecar' else None
        effective_currency = row.get('currency') if source == 'sidecar' else None
        attestation = ('sidecar record attests served model, transport, and currency; '
                       'effort is a requested coordinate' if source == 'sidecar'
                       else 'Workflow transcript attests the served model when it records one; '
                            'the record attests state; PINS effort is requested only')
        requested = _manifest_requested(job)
        effective = {
            'model': effective_model,
            'effort': None,
            'transport': effective_transport,
            'currency': effective_currency,
        }
        out.append({
            'label': label,
            'task_id': row.get('task_id'),
            'requested': requested,
            'effective': effective,
            'drift': manifest_drift(requested, effective),
            'status': _manifest_status(row.get('state')),
            'usage': {
                'inputTokens': _optional_number(row.get('inp')),
                'outputTokens': _optional_number(row.get('out')),
                'cacheReadTokens': _optional_number(row.get('cr')),
                'cacheWriteTokens': _optional_number(row.get('cw')),
                'turns': _optional_number(row.get('turns')),
                'toolCalls': _optional_number(row.get('tools')),
                'durationMs': (int(round(row['secs'] * 1000))
                               if _optional_number(row.get('secs')) is not None else None),
                'costUSD': row.get('cost_usd'),
            },
            'spillPath': job.get('spillPath'),
            'outcome': outcome,
            'evidence': {
                'source': source,
                'runId': row.get('run'),
                'recordPath': row.get('record_path'),
                'attestation': attestation,
            },
        })
    statuses = [row['status'] for row in out]
    status = ('completed' if all(value == 'completed' for value in statuses)
              else 'failed' if all(value == 'failed' for value in statuses)
              else 'partial')
    return {
        'schemaVersion': seed.get('schemaVersion') or 1,
        'runKey': seed.get('runKey'),
        'route': seed.get('route'),
        'status': status,
        'jobs': out,
    }


def write_manifest(seed_path, output_path, session=None, sidecar_record_dir=None):
    """Build and write a manifest; never reads or appends the metrics archive."""
    seed = _read_json_object(seed_path)
    if seed is None:
        raise ManifestError('manifest seed must be a JSON object')
    diagnostics = []
    workflow_rows = collect(session, diagnostics) if session else []
    sidecar_rows = collect_sidecar_records(sidecar_record_dir, diagnostics)
    outcomes = {f'{run}:{label}': row.get('outcome') for (run, label), row in archived_by_pair().items()}
    manifest = build_manifest(seed, workflow_rows, sidecar_rows, outcomes)
    if diagnostics:
        manifest['status'] = 'partial'
        manifest['diagnostics'] = diagnostics
    _atomic_write_json(output_path, manifest)
    return manifest


def report_input_diagnostics(diagnostics):
    if not diagnostics:
        return
    w(f'Input diagnostics: {len(diagnostics)}')
    for row in diagnostics:
        detail = f" ({row['detail']})" if row.get('detail') else ''
        w(f"  {row.get('status', 'unknown')}: {row.get('reader', 'input')} "
          f"{row.get('path', '?')}{detail}")


def load_rating_batch(path):
    """([request dicts], refusal line) from a `--rate-batch` JSON file (`-` reads stdin): a non-empty list
    of objects each carrying `label` and `outcome`."""
    try:
        if path == '-':
            text = sys.stdin.read()
        else:
            with open(path, encoding='utf-8') as fh:
                text = fh.read()
        data = json.loads(text)
    except (OSError, ValueError) as exc:
        return None, f'REFUSED: --rate-batch {path}: {exc}.'
    if not isinstance(data, list) or not data or not all(
            isinstance(r, dict) and r.get('label') and r.get('outcome') for r in data):
        return None, ('REFUSED: --rate-batch needs a non-empty JSON list of objects each with "label" and '
                      '"outcome" (optional note, effort, tier, shape, mandates, probe, measurement).')
    return data, None


def archive_rows(diagnostics=None, archive=None):
    """(Workflow rows, sidecar rows, ignored-run sentinel count) of the archive and its rotations."""
    rows = list(_archive_records(diagnostics, archive))
    ignored_n = sum(1 for r in rows if r.get('ignored'))
    rows = [_ensure_effort_evidence(r) for r in rows if not r.get('ignored')]
    side = [r for r in rows if r.get('source') == 'sidecar']
    return [r for r in rows if r.get('source') != 'sidecar'], side, ignored_n


def row_date(row):
    """UTC date of an archived row: its own run_date, else the date its run id carries, else None."""
    return run_date_of(row.get('run_date')) or run_date_of(row.get('run'))


def load_record_ledger(diagnostics=None):
    """(archived (run, label) pairs, ignored runs) from bounded shards."""
    archived, ignored = set(), set()
    for record in _archive_records(diagnostics):
        run = record.get('run')
        if not run:
            continue
        if record.get('ignored'):
            ignored.add(run)
        else:
            archived.add((run, record.get('label')))
    return archived, ignored


def load_run_ledger(diagnostics=None):
    """Compatibility view of archived and ignored run identities."""
    pairs, ignored = load_record_ledger(diagnostics)
    return {run for run, _ in pairs}, ignored


def _finalize_rows(rows, diagnostics, keep_archived=False):
    """Common post-collection pipeline shared by --all-time and the default per-session
    path: effort-evidence backfill, model-mismatch warnings, and the already-archived
    filter with its skip notice. One copy so the two paths cannot silently diverge again
    (sa-design-semantics F7/F8 -- --all-time shipped without the skip notice the first time)."""
    for row in rows:
        _ensure_effort_evidence(row)
    for line in model_mismatches(rows):
        w(line)
    archived_pairs, ignored = load_record_ledger(diagnostics)
    if keep_archived:
        archived_pairs = set()
    skipped_pairs = {(row['run'], row.get('label')) for row in rows
                     if row['run'] in ignored or (row['run'], row.get('label')) in archived_pairs}
    rows = [row for row in rows
            if row['run'] not in ignored and (row['run'], row.get('label')) not in archived_pairs]
    if skipped_pairs:
        w(f"(skipping {len(skipped_pairs)} agent record(s) already in the archive ledger)")
    return rows


def build_parser():
    ap = cli_usage.ShapeParser()
    ap.accepts, ap.example = MODES_ACCEPTS, MODES_EXAMPLE
    ap.add_argument('--session')
    ap.add_argument('--archive', action='store_true',
                    help="append the session's dispatches to the archive; an unrated completed one is clean")
    ap.add_argument('--rate', nargs=2, metavar=('LABEL', 'OUTCOME'),
                    help='record what was wrong with one dispatch: run_id:label or a unique bare label, and '
                         'defects|rework|discarded; written to its archive row')
    ap.add_argument('--rate-batch', metavar='FILE',
                    help='FILE (or - for stdin) is a JSON list of {label, outcome, note?, effort?, tier?, shape?, '
                         'mandates?, probe?, measurement?}; each entry follows --rate, a refused entry does not '
                         'stop the rest. mandates (an object or its JSON string) is {mandate: {outcome: '
                         'findings|clean|not-reached, unique, duplicate}}; an entry with no outcome reads the '
                         "seat's review-ledger row")
    ap.add_argument('--shape', choices=SHAPES,
                    help='with --rate: over (a narrower width or cheaper model sufficed), under '
                         '(needed more width or a stronger model) or right')
    ap.add_argument('--note', help='with --rate: required for a non-clean outcome')
    ap.add_argument('--effort', help='with --rate: the effort pin when the record has none')
    ap.add_argument('--tier', help='with --rate: the row\'s role tier (orchestrator|architect|executor|fanout|'
                                   'scout; validation folds to fanout); fills only a row that recorded none')
    ap.add_argument('--mandates', help='with --rate: a panel seat\'s JSON ' + MANDATE_SHAPE)
    ap.add_argument('--probe', action='store_true', help='with --rate: a deliberate downgrade comparison')
    ap.add_argument('--measurement', action='store_true', help='with --rate: the dispatch is a comparison arm')
    ap.add_argument('--allow-unresolved-effort', action='store_true',
                    help="archive '?' pins anyway (default: refuse -- they cannot feed Effort Calibration)")
    ap.add_argument('--ignore-run', metavar='RUN_ID',
                    help='permanently exclude a run from collection and summary (synthetic arms, '
                         "un-ratable foreign-session work); writes an 'ignored' sentinel to the archive")
    ap.add_argument('--reason', default='', help='why the run is ignored (stored on the sentinel)')
    return ap


# The report forms `metrics_report.py` owns. A bare token of this spelling refuses here, so a call written
# for the old tool names the new one instead of reading as an unknown argument.
RETIRED_REPORT_FLAGS = ('--rollup', '--job-time', '--run', '--archive-summary', '--all-time', '--sidecar-all',
                        '--pricier-pins', '--json')


# Flags of the retired rate-everything step. An old call names its replacement instead of a bare usage error.
RETIRED_RATING_FLAGS = ('--pending', '--accept-rest', '--verdicts', '--effort-fit', '--effort-fit-note',
                        '--manifest-verdicts')


def _moved_refusal(argv):
    """The stderr text for a call that asks this tool for a report: its shape and the report tool's spelling."""
    asked = ' '.join(argv) or '(no flag)'
    return ('REFUSED: this tool records ratings and archives; reports moved.\n'
            + cli_usage.refusal(MODES_ACCEPTS, MODES_EXAMPLE)
            + 'moved: python3 .claude/tools/metrics_report.py ' + (asked if argv else '') + '\n')


def prepare_session_rows(session, input_diagnostics, sidecar_all=False, keep_archived=False):
    """(rows, overlaps, history) for the session's dispatches as the archive and the report both describe
    them: collected, finalized (model mismatches and the already-archived notice print here), joined to the
    seat-overlap journal and the review ledger, with measurement agents set aside."""
    if sidecar_all:
        sidecar_rows = collect_sidecar(SIDECAR_LEDGER, include_unlabeled=True, diagnostics=input_diagnostics)
    else:
        sidecar_rows = collect_session_sidecar(session, input_diagnostics)
    rows = collect(session, input_diagnostics) + sidecar_rows
    rows = _finalize_rows(rows, input_diagnostics, keep_archived)
    overlaps = session_seat_overlaps(session)
    attach_seat_overlap(rows, overlaps)
    attach_review_ledger(rows, load_review_ledger())
    history = [r for r in _archive_records() if not r.get('ignored')]
    instruments = instrument_workflows()
    measured = [r for r in rows if r.get('instrument') or r.get('workflow') in instruments]
    if measured:
        rows = [r for r in rows if not (r.get('instrument') or r.get('workflow') in instruments)]
        spend, _known, unknown = _field_stats(measured, 'cost')
        w(f"(excluding {len(measured)} measurement agent(s), benchmark instruments and probes: "
          f"{', '.join(sorted({r['workflow'] for r in measured}))}; their spend {fmt(spend)} normalized"
          f"{f', {unknown} unpriced' if unknown else ''})")
    return rows, overlaps, history


def main():
    argv = sys.argv[1:]
    if any(t.partition('=')[0] in RETIRED_REPORT_FLAGS for t in argv):
        sys.stderr.write(_moved_refusal(argv))
        return 2
    retired = [t.partition('=')[0] for t in argv if t.partition('=')[0] in RETIRED_RATING_FLAGS]
    if retired:
        sys.stderr.write(f'REFUSED: {retired[0]} is retired. Rate only a result that was wrong (--rate); '
                         '--archive records every other completed dispatch as clean.\n'
                         + cli_usage.refusal(MODES_ACCEPTS, MODES_EXAMPLE))
        return 2
    a = build_parser().parse_args()
    if not (a.rate or a.rate_batch or a.ignore_run or a.archive):
        sys.stderr.write(_moved_refusal(argv))
        return 2

    if a.ignore_run:
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        sentinel = {'run': a.ignore_run, 'ignored': True,
                    'reason': a.reason, 'date': stamp}
        fresh, _, conflicts = _archive_rows_atomic([sentinel])
        if conflicts:
            w(f'REFUSED: {a.ignore_run} has rated agent records in the archive -- it is '
              'archived work, not noise. An ignore sentinel would misdescribe it.')
            return 1
        if not fresh:
            w(f'{a.ignore_run} is already ignored -- nothing appended.')
            return 0
        w(f'Ignored {a.ignore_run} -- it will no longer surface in collection or summary.')
        return 0

    if a.rate or a.rate_batch:
        session = find_session_dir(a.session)
        if not session:
            w('Could not locate a session directory with workflow runs.')
            return 1
        if a.rate_batch:
            requests, refusal = load_rating_batch(a.rate_batch)
            if refusal:
                w(refusal)
                return 1
            return rate_batch(session, requests)
        rc = rate(session, a.rate[0], a.rate[1], note=a.note, effort=a.effort, tier=a.tier,
                  mandates=a.mandates, probe=a.probe, shape=a.shape, measurement=a.measurement)
        if rc:
            sys.stdout.flush()
            sys.stderr.write(cli_usage.refusal(RATE_ACCEPTS, RATE_EXAMPLE))
        return rc

    # An id is resolved to its directory; collect() takes a path, and a raw id string there silently
    # reads as a session that dispatched nothing.
    session = find_session_dir(a.session)
    if not session:
        w('Could not locate a session directory with workflow runs.')
        return 1
    input_diagnostics = []
    rows, overlaps, history = prepare_session_rows(session, input_diagnostics)
    if not rows:
        report_input_diagnostics(input_diagnostics)
        w('No complete Workflow rows were available; input sources need recovery.' if input_diagnostics
          else 'No Workflow runs found for this session -- nothing to archive.')
        return 0
    report_input_diagnostics(input_diagnostics)

    # `no-record` is `_bodyless_sidecar_row`'s state, built only for a run that already ended.
    nonterminal = [row for row in rows
                   if _manifest_status(row.get('state')) not in ('completed', 'failed', 'no-record')]
    if nonterminal:
        w(f'\nREFUSED: {len(nonterminal)} agent record(s) are not terminal; '
          'invocation is not completion and partial usage cannot become archive evidence:')
        for row in nonterminal:
            w(f"  {row['run']}:{row['label']} state={row.get('state') or 'unknown'}")
        return 1

    unresolved = [r['label'] for r in rows if r['effort'] == '?']
    if unresolved and not a.allow_unresolved_effort:
        w(f'\nREFUSED: {len(unresolved)} agent(s) have no resolved effort pin; archiving them '
          'would write records Effort Calibration cannot use:')
        for lbl in unresolved:
            w(f'  {lbl}')
        w('Name each pin with --rate <label> clean --effort <pin>, or pass '
          '--allow-unresolved-effort to archive them as "?" anyway.')
        return 1

    for r in rows:
        r['outcome'] = unmarked_outcome(r)
    _stamp(rows)
    fresh, skipped, conflicts = _archive_rows_atomic(rows)
    if conflicts:
        w('\nREFUSED archive conflict for run(s): ' + ', '.join(conflicts))
        return 1
    if not fresh:
        runs = ', '.join(sorted({r['run'] for r in rows}))
        w(f'\nAlready archived ({skipped} agents, run {runs}) -- nothing appended.')
        return 0
    w(f'\nArchived {len(fresh)} agent records to {ARCHIVE}.'
      + (f' Skipped {skipped} already-archived.' if skipped else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
