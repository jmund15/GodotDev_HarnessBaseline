#!/usr/bin/env python3
"""Read-only reports over the dispatch records `orchestration_metrics.py` collects and archives.

Nothing here appends to the archive or its shards; recording is `orchestration_metrics.py`
(`--rate`, `--ignore-run`, `--archive`). The files a form writes are
`--archive-summary`'s candidates file and `--rollup --json`'s target. Cost units, currencies and the reading of each table:
`commands/reference/metrics_reports.md`.

Usage:
  metrics_report.py                      this session's report, as the archive holds or would hold it
  metrics_report.py --session <id|dir>  a specific session
  metrics_report.py --sidecar-all       the global sidecar ledger, unlabeled history included
  metrics_report.py --all-time          every session's Workflow runs plus the global sidecar ledger
  metrics_report.py --archive-summary   roll up the archive, with the model x role tier readout and over-pin
                                        candidates (writes `.claude/orchestration_candidates.json`)
  metrics_report.py --run <runId>       per-seat usage of one panel run
  metrics_report.py --rollup [--json PATH]
                                        price the whole session: orchestrator O, every dispatch attempt D<n>,
                                        proofs P, totals T, waste X; `--json` also writes the machine form there
  metrics_report.py --job-time <stream or transcript jsonl>...
                                        split each job's wall time into model turns versus each tool category
  metrics_report.py --pricier-pins [DAYS]
                                        archived dispatches pinned while a cheaper row claimed their tier
"""
import json, os, re, statistics, sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cli_usage  # noqa: E402
import model_registry  # noqa: E402
import model_tier_readout  # noqa: E402
import orchestration_metrics as om  # noqa: E402
import session_timeline  # noqa: E402
import transcript_usage  # noqa: E402
from orchestration_metrics import fmt, outcome_of, row_date, w  # noqa: E402


FALSIFYING = model_tier_readout.FALSIFYING


# Derived over-pin candidates (recomputed on every --archive-summary run). The
# dispatch-time surface (report()) reads it so the pin decision sees the queue.
CANDIDATES_FILE = os.path.join(om._PROJECT_DIR, '.claude', 'orchestration_candidates.json')


# Adjacent rungs cost ~1.5-2x by pricing alone (medium->high roughly doubles
# tokens), so a cost gap only indicts the rung when it EXCEEDS that structure
# AND the work volume (turns) was comparable -- same work, deeper reasoning,
# no better outcome.
CANDIDATE_RATIO_MIN = 2.0


CANDIDATE_TURNS_MAX = 1.5


CANDIDATE_MIN_N = 2


EFFORT_ORDER = {e: i for i, e in enumerate(model_registry.EFFORT_ORDER)}


def _total_text(rows, key):
    total, _, unknown = om._field_stats(rows, key)
    return fmt(total) + (f' ({unknown} unknown)' if unknown else '')


def report_panel_yield(rows, history=()):
    """The re-open trigger for a command's seat map (orchestration §2 *Sizing the width*).
    `history` (archived rows) extends only the seat-overlap window, so a session report counts
    earlier sessions' review runs without re-listing their mandate lines."""
    zero, uncovered = om.panel_yield(rows)
    for key, where in uncovered:
        w(f'UNCOVERED {key} in {where}: its seat did not reach it')
    if zero:
        w(f'Panel yield: zero unique findings in the last {om.PANEL_YIELD_WINDOW} reached-seat rows for '
          + ', '.join(zero) + ' -- re-open the seat map that merges it.')
    for key in om.seat_yield(list(history) + list(rows)):
        w(f'Panel yield: {key} added no unique finding in its last {om.PANEL_YIELD_WINDOW} runs -- '
          'merge it into another seat next time.')


def report_seat_overlap(overlaps):
    for rid, got in overlaps.items():
        gap = next((k for k in ('unreadable', 'unmeasured') if k in got), None)
        if gap:
            w(f"Seat overlap {rid}: {gap} -- {got[gap]}")
            continue
        distinct, shared = got['distinct'], got['shared']
        pct = round(100 * shared / distinct) if distinct else 0
        zero = [k for k, v in got['seats'].items() if v['unique'] == 0]
        line = (f"Seat overlap {rid}: {len(got['seats'])} seats, {distinct} distinct findings, "
                f"{shared} ({pct}%) found by 2+ seats; zero-unique seats: {', '.join(zero) or 'none'}")
        if got['uncovered']:
            line += '; uncovered seats: ' + ', '.join(got['uncovered'])
        w(line)


REVIEW_JOIN_STATES = ('joined', 'absent', 'unreadable')


def report_review_join(rows):
    counts = {state: sum(1 for r in rows if r.get('ledger_join') == state) for state in REVIEW_JOIN_STATES}
    if any(counts.values()):
        w('Review ledger join: ' + ', '.join('%d %s' % (counts[s], s) for s in REVIEW_JOIN_STATES))


def review_signals(rows, run_sessions):
    """Join exact journal identities; missing journals are unavailable, never zero yield."""
    overlaps = {}
    for rid in sorted({r['run'] for r in rows if r.get('workflow') in om.REVIEW_WORKFLOWS}):
        session = run_sessions.get(rid)
        overlaps[rid] = (om.seat_overlap(os.path.join(session, 'subagents', 'workflows', rid))
                         if session else {'unmeasured': 'session journal unavailable'})
    om.attach_seat_overlap(rows, overlaps)
    return overlaps


def report_run(session, run_id):
    """Per-seat usage for one Workflow run; the merge agent (phase Merge) on its own row."""
    rows = om.run_rows(session, run_id)
    if not rows:
        w(f'No Workflow run {run_id} in {session}.')
        return 1
    def is_merge(r):
        return r.get('phase') == 'Merge' or str(r.get('label', '')).endswith((':merge', ':consolidate'))
    seats = [r for r in rows if not is_merge(r)]
    merge = [r for r in rows if is_merge(r)]
    w(f"{'seat':<52} {'req-eff':<7} {'cacheW':>8} {'cacheR':>8} {'out':>7} {'input-eq':>9}")
    for r in seats:
        w(f"{r['label'][:52]:<52} {r['effort']:<7} {fmt(r.get('cw')):>8} {fmt(r.get('cr')):>8} "
          f"{fmt(r.get('out')):>7} {fmt(r.get('cost')):>9}")
        for line in effort_lines(r):
            w(line)
    total, known, unknown = om._field_stats(seats, 'cost')
    w(f"seats: {len(seats)} | input-equivalent {fmt(total)} over {known} known"
      + (f' ({unknown} unknown)' if unknown else ''))
    for r in merge:
        w(f"{r['label'][:40]:<40} merge        {fmt(r.get('cw')):>8} {fmt(r.get('cr')):>8} "
          f"{fmt(r.get('out')):>7} {fmt(r.get('cost')):>9}")
    overlaps = review_signals(rows, {r['run']: session for r in rows})
    report_seat_overlap(overlaps)
    report_panel_yield(rows, [r for r in om._archive_records() if not r.get('ignored')])
    if any(r.get('workflow') in om.REVIEW_WORKFLOWS for r in rows) and not any(r.get('mandates') for r in rows):
        w('Mandate yield unavailable: no consumption rating for this run.')
    line = superseded_line(session, run_id)
    if line:
        w(line)
    return 0


def effort_cells(row):
    """The per-job effort columns a report prints: requested effort, ran effort, the case that decided it, the rating,
    and the justification and pick when the record names them. A record that predates the fields prints `?`."""
    return {'requested': row.get('effort_requested') or '?', 'ran': row.get('effort') or '?',
            'case': row.get('effort_case') or '?', 'rating': outcome_of(row),
            'justification': row.get('justification') or None, 'pick': row.get('pick') or None}


def effort_lines(row):
    """Indented report lines for one job's effort cells: the justification and pick only when present."""
    cells = effort_cells(row)
    lines = [f"    requested {cells['requested']} | ran {cells['ran']} | case {cells['case']} | rating {cells['rating']}"]
    if cells['justification']:
        lines.append(f"    justification: {cells['justification']}")
    if cells['pick']:
        lines.append(f"    pick: {cells['pick']}")
    return lines


def task_totals(rows):
    """Per-task cost totals with explicit denominators: rows the join reached, rows no record claims,
    rows with no cost of either kind. Quota cost and USD stay separate columns, never summed together."""
    out = {'tasks': {}, 'rows_without_task': 0, 'rows_without_cost': 0, 'rows': len(rows)}
    for r in rows:
        tid = r.get('task_id')
        has_cost = om._optional_number(r.get('cost')) is not None or om._optional_number(r.get('cost_usd')) is not None
        if not has_cost:
            out['rows_without_cost'] += 1
        if not tid:
            out['rows_without_task'] += 1
            continue
        t = out['tasks'].setdefault(tid, {'rows': 0, 'qcost': 0.0, 'cost_usd': 0.0, 'rows_without_cost': 0})
        t['rows'] += 1
        if om._optional_number(r.get('qcost')) is not None:
            t['qcost'] += float(r['qcost'])
        if om._optional_number(r.get('cost_usd')) is not None:
            t['cost_usd'] += float(r['cost_usd'])
        if not has_cost:
            t['rows_without_cost'] += 1
    return out


def collect_all_workflows(diagnostics=None):
    """Workflow rows across every session in this project, not just one -- the Workflow
    counterpart to collect_sidecar(include_unlabeled=True): both give an unconditional
    all-time view instead of the one-session default. Project-scoped, unlike the sidecar
    ledger: that file is one global path across every project on the machine, but Claude
    Code's per-session storage has no cross-project index safe to sweep from here."""
    rows = []
    for session in om._project_sessions(diagnostics):
        rows.extend(om.collect(session, diagnostics))
    return rows


def report(rows, diagnostics=None, history=()):
    rows = [om._ensure_effort_evidence(row) for row in rows]
    side = [r for r in rows if r.get('source') == 'sidecar']
    rows = [r for r in rows if r.get('source') != 'sidecar']
    om.report_input_diagnostics(diagnostics)
    if not rows and not side:
        if diagnostics:
            w('No complete Workflow rows were available; input sources need recovery.')
        else:
            w('No Workflow runs found for this session -- nothing to report.')
        return
    if not rows:
        w('No Anthropic Workflow runs found for this session.')
        report_panel_yield(side, history)
        report_sidecar(side)
        return
    w('Effort column = requested pin; observed effort remains unknown unless a source attests it.')
    w(f"{'phase':<14} {'label':<30} {'req-eff':<7} {'cost':>8} {'out':>7} {'cacheR':>8} "
      f"{'turns':>6} {'tools':>6} {'sec':>6}")
    w('-' * 100)
    for r in sorted(rows, key=lambda x: (x['run'], -om._number(x.get('cost')))):
        secs = (f"{r['secs']:>6.0f}" if om._optional_number(r.get('secs')) is not None
                else f"{'n/a':>6}")
        w(f"{r['phase'][:14]:<14} {r['label'][:30]:<30} {r['effort']:<7} {fmt(r.get('cost')):>8} "
          f"{fmt(r.get('out')):>7} {fmt(r.get('cr')):>8} {fmt(r.get('turns')):>6} "
          f"{fmt(r.get('tools')):>6} {secs}")
        for line in effort_lines(r):
            w(line)
    w('-' * 100)
    cost_total, cost_known, cost_unknown = om._field_stats(rows, 'cost')
    _, out_known, _ = om._field_stats(rows, 'out')
    _, turns_known, _ = om._field_stats(rows, 'turns')
    w(f"{len(rows)} agents | total {fmt(cost_total)} normalized over {cost_known} known"
      + (f" ({cost_unknown} unknown)" if cost_unknown else '') + " | "
      f"out {_total_text(rows, 'out')} over {out_known} known | "
      f"turns {_total_text(rows, 'turns')} over {turns_known} known")

    by = {}
    for r in rows:
        by.setdefault(r['effort'], []).append(r)
    w('')
    w(f"{'effort':<8} {'n':>3} {'cost/agent':>11} {'turns/ag':>9} {'out/turn':>9} {'cost share':>11}")
    for k in ('low', 'medium', 'high', 'xhigh', 'max', '?'):
        g = by.get(k)
        if not g:
            continue
        n = len(g)
        group_cost, known_cost, unknown_cost = om._field_stats(g, 'cost')
        group_turns, known_turns, unknown_turns = om._field_stats(g, 'turns')
        paired = [row for row in g
                  if om._optional_number(row.get('out')) is not None
                  and om._optional_number(row.get('turns')) is not None]
        paired_out, _, _ = om._field_stats(paired, 'out')
        paired_turns, _, _ = om._field_stats(paired, 'turns')
        unknown_ratio = n - len(paired)
        cost_average = fmt(group_cost / known_cost) if known_cost else 'n/a'
        turns_average = f'{group_turns / known_turns:.1f}' if known_turns else 'n/a'
        out_per_turn = fmt(paired_out / paired_turns) if paired and paired_turns else 'n/a'
        share = f"{group_cost / cost_total:>10.0%}" if cost_total and known_cost else f"{'n/a':>11}"
        w(f"{k:<8} {n:>3} {cost_average:>11} {turns_average:>9} "
          f"{out_per_turn:>9} {share}")
        if unknown_cost or unknown_turns or unknown_ratio:
            w(f"  {k} unknown: cost {unknown_cost}, turns {unknown_turns}, "
              f"out/turn {unknown_ratio}")
    if '?' in by:
        w('')
        w(f"WARNING: {len(by['?'])} agent(s) have no resolved effort pin. Add a PINS log line to "
          "the script (see the module docstring) or name the effort when rating.")

    # Per-model: volume vs plan quota. These diverge, and the divergence is the
    # whole point -- a cross-model call read off `cost` alone reads volume as quota.
    bym, unweighted = {}, set()
    for r in rows:
        bym.setdefault(r['model'], []).append(r)
        if om.quota_weight(r.get('model')) is None:
            unweighted.add(r['model'])
    w('')
    w(f"{'model':<24} {'n':>3} {'vol/agent':>11} {'quota/agent':>12} {'x':>5}")
    for m, g in sorted(bym.items(), key=lambda kv: -len(kv[1])):
        n = len(g)
        volume, known_volume, unknown_volume = om._field_stats(g, 'cost')
        vol = volume / known_volume if known_volume else None
        weight = om.quota_weight(m)
        q = f"{fmt(vol * weight):>12}" if weight and vol is not None else f"{'?':>12}"
        x = f"{weight:>5.2f}" if weight else f"{'?':>5}"
        w(f"{m[:24]:<24} {n:>3} {fmt(vol):>11} {q} {x}")
        if unknown_volume:
            w(f"  {m} unknown normalized cost: {unknown_volume}")
    if unweighted:
        w('')
        w("WARNING: no plan-quota weight for " + ', '.join(sorted(unweighted)) + ". Their "
          "quota column is '?' rather than a guess -- the weight comes from the registry list "
          "price, so give the model's row a price on the sonnet plan's transport.")
    report_panel_yield(rows + side, history)
    report_sidecar(side)
    _report_pending_candidates()


def _route_text(cell):
    return ' '.join(f'{route}:{cell[route]}' for route in ('wf', 'sc') if cell[route])


def report_model_effort(cells):
    """The one dispatch table: served model x requested effort, Workflow and sidecar rows together. Each unit
    (quota cost, USD) is averaged over the rows that carry it and left blank where none does."""
    w('Groups are served model x requested effort; observed effort is stored separately and may be unknown.')
    w(f"{'model':<32} {'effort':<7} {'route':<11} {'n':>4} {'clean':>5} {'defects':>7} {'rework':>6} "
      f"{'discarded':>9} {'unrated':>7} {'other':>5} {'qcost/agent':>11} {'q_n':>4} {'$/agent':>9} {'$_n':>4}")
    for c in cells:
        quota = fmt(c['qcost'] / c['qcost_n']) if c['qcost_n'] else ''
        usd = f"{c['usd'] / c['usd_n']:.4f}" if c['usd_n'] else ''
        w(f"{c['model']:<32} {c['effort']:<7} {_route_text(c):<11} {c['n']:>4} {c['clean']:>5} {c['defects']:>7} "
          f"{c['rework']:>6} {c['discarded']:>9} {c['unrated']:>7} {c['other']:>5} {quota:>11} {c['qcost_n'] or '':>4} "
          f"{usd:>9} {c['usd_n'] or '':>4}".rstrip())


def _report_pending_candidates():
    """Surface the derived over-pin queue where the next pin decision happens."""
    if not os.path.exists(CANDIDATES_FILE):
        return
    try:
        with open(CANDIDATES_FILE, encoding='utf-8') as fh:
            cands = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return
    if not cands:
        return
    w('')
    w('Over-pin candidates from the last archive summary (advisory; no pin changes until judged):')
    for c in cands:
        w(f"  {c['family']} on {c.get('model') or 'an unrecorded model'}: a {c['effort']} vs "
          f"{c['suggested']} comparison is worth running ({c['cost_ratio']}x cost, clean on both rungs)")


COVERAGE_BUCKETS = ('rated', 'unrated', 'absent', 'unparseable')


def coverage_of(row):
    """The one bucket a row's rating state falls in; the four buckets partition every row."""
    outcome = outcome_of(row)
    if outcome in om.OUTCOMES:
        return 'rated'
    if outcome == 'unrated':
        return 'unrated'
    return 'absent' if outcome == '?' else 'unparseable'


def _is_number(value):
    return isinstance(value, (int, float))


def _effort_rank(effort):
    """Ladder rung order, then any other requested effort by name, then `?`."""
    return (EFFORT_ORDER.get(effort, len(EFFORT_ORDER) + (effort == '?')), effort)


def _cell_column(row):
    """The one column of a cell a row counts in: its rated outcome, `unrated`, or `other` for a row whose
    outcome is missing or not in the vocabulary."""
    outcome = outcome_of(row)
    return outcome if outcome in om.OUTCOMES or outcome == 'unrated' else 'other'


def model_effort_cells(tagged, *, split_route=False, name_of=None):
    """One cell per (model, requested effort), Workflow (`wf`) and sidecar (`sc`) rows together, or one
    per route within each pair when `split_route`. `tagged` is [(route, row)]; `name_of` maps a row to its model
    (default: `model_tier_readout.model_identity`). A cell counts its route mix, its rows, one column for every
    row (clean, defects, rework, discarded, unrated, other: they sum to `n`), and each cost unit beside the number
    of rows carrying it: quota cost from Workflow rows, USD from sidecar rows. A model with no recorded identity
    is `?`, listed last."""
    name_of = name_of or (lambda row: model_tier_readout.model_identity(row)[0])
    groups = {}
    for route, row in tagged:
        key = (name_of(row), row.get('effort') or '?') + ((route,) if split_route else ())
        groups.setdefault(key, []).append((route, row))
    cells = []
    for key in sorted(groups, key=lambda k: (k[0] == '?', k[0], _effort_rank(k[1]), k[2:] == ('sc',))):
        members = groups[key]
        columns = [_cell_column(r) for _, r in members]
        quota = [r for route, r in members if route == 'wf']
        priced = [r['cost_usd'] for route, r in members if route == 'sc' and _is_number(r.get('cost_usd'))]
        qcost, qcost_n, _ = om._field_stats(quota, 'qcost')
        cell = {'model': key[0], 'effort': key[1], 'wf': len(quota), 'sc': len(members) - len(quota),
                'n': len(members)}
        cell.update({name: columns.count(name) for name in om.OUTCOMES + ('unrated', 'other')})
        cell.update(qcost=qcost, qcost_n=qcost_n, usd=sum(priced), usd_n=len(priced))
        cells.append(cell)
    return cells


NO_KIND = 'no kind'


def kind_cells(rows):
    """One cell per `kind` as the rows record it, `no kind` last: its rows (`n`) and one column for every row
    (clean, defects, rework, discarded, unrated, other: they sum to `n`). `rated`, `unmarked` and `unknown` (a row
    with no `outcome_basis`) split the `clean` count."""
    groups = {}
    for row in rows:
        groups.setdefault(row.get('kind') or NO_KIND, []).append(row)
    cells = []
    for kind in sorted(groups, key=lambda k: (k == NO_KIND, str(k))):
        columns = [_cell_column(row) for row in groups[kind]]
        cell = {'kind': kind, 'n': len(columns)}
        cell.update({name: columns.count(name) for name in om.OUTCOMES + ('unrated', 'other')})
        bases = [row.get('outcome_basis') for row, column in zip(groups[kind], columns) if column == 'clean']
        cell.update(rated=bases.count('rated'), unmarked=bases.count('unmarked'))
        cell['unknown'] = cell['clean'] - cell['rated'] - cell['unmarked']
        cells.append(cell)
    return cells


def report_kinds(cells):
    w('\n-- Kinds (the launch\'s tool profile; share = clean / jobs, unrated jobs included; '
      'rated + unmarked + basis? = clean) --')
    w(f"{'kind':<18} {'jobs':>5} {'clean':>5} {'share':>5} {'rated':>5} {'unmarked':>8} {'basis?':>6} {'defects':>7} {'rework':>6} {'discarded':>9} "
      f"{'unrated':>7} {'other':>5}")
    for c in cells:
        w(f"{c['kind']:<18} {c['n']:>5} {c['clean']:>5} {c['clean'] / c['n']:>5.0%} {c['rated']:>5} "
          f"{c['unmarked']:>8} {c['unknown']:>6} {c['defects']:>7} "
          f"{c['rework']:>6} {c['discarded']:>9} {c['unrated']:>7} {c['other']:>5}")


def _pays_per_token(row, entry, data):
    """True for a row that spent money on a pay-per-token route: priced above zero on a registry route whose cost
    model is `marginal-usd`. A free route prices at zero, a plan-quota route carries no marginal cost, and a model
    the registry does not know has no route to judge."""
    usd = row.get('cost_usd')
    if not _is_number(usd) or usd <= 0 or entry is None:
        return False
    try:
        return model_registry.cost_model_for(entry['transport'], data) == 'marginal-usd'
    except (model_registry.RegistryError, KeyError):
        return False


def archive_facts(rows, side, *, month=None, registry=None):
    """The numbers behind --archive-summary.

    `month` ('YYYY-MM') keeps the rows dated in it; rows with no recoverable date are counted in
    `undated` of the population passed in and belong to no month. `cells` and `route_cells` group every row
    by served model and requested effort, Workflow and sidecar together; `kinds` groups the same rows by `kind`; each cost unit stays in its own field,
    so no blended figure exists. `floor_cells` is family -> model -> effort over rated Workflow rows. Every
    grouping names a model through `model_tier_readout.model_identity`. `paid` is the money spent on pay-per-token
    routes: {usd, n} over the rows priced above zero there. `registry` defaults to the live registry; an unreadable
    one leaves every id naming itself.
    """
    if registry is None:
        try:
            registry = model_registry.load()
        except model_registry.RegistryError:
            registry = {'models': []}
    identity = {}

    def who(row):
        if id(row) not in identity:
            identity[id(row)] = model_tier_readout.model_identity(row, registry)
        return identity[id(row)]

    everything = rows + side
    dates = [row_date(r) for r in everything]
    if month:
        rows = [r for r in rows if (row_date(r) or '').startswith(month)]
        side = [r for r in side if (row_date(r) or '').startswith(month)]
    kept = [d for d in (row_date(r) for r in rows + side) if d]
    coverage = {}
    for name, group in (('workflow', rows), ('sidecar', side), ('total', rows + side)):
        coverage[name] = {bucket: 0 for bucket in COVERAGE_BUCKETS}
        for r in group:
            coverage[name][coverage_of(r)] += 1
    floor_cells = {}
    for r in rows:
        if coverage_of(r) == 'rated':
            cell = floor_cells.setdefault(family_of(r.get('label') or '?'), {}).setdefault(
                who(r)[0], {}).setdefault(r.get('effort', '?'), {'rated': 0, 'falsified': 0})
            cell['rated'] += 1
            cell['falsified'] += outcome_of(r) in FALSIFYING
    tagged = [('wf', r) for r in rows] + [('sc', r) for r in side]
    spent = [r['cost_usd'] for _, r in tagged if _pays_per_token(r, who(r)[1], registry)]
    return {
        'rows': len(rows) + len(side),
        'undated': sum(1 for d in dates if d is None),
        'first': min(kept) if kept else None, 'last': max(kept) if kept else None,
        'coverage': coverage,
        'runs': len({r.get('run', '?') for r in rows}),
        'cells': model_effort_cells(tagged, name_of=lambda r: who(r)[0]),
        'route_cells': model_effort_cells(tagged, split_route=True, name_of=lambda r: who(r)[0]),
        'kinds': kind_cells(rows + side),
        'floor_cells': floor_cells, 'paid': {'usd': sum(spent), 'n': len(spent)},
        'totals': task_totals(rows + side), 'candidates': compute_candidates(rows),
    }


def _report_candidates(rows, cands=None):
    """The aggregate surface: derive over-pin candidates from the archive and
    persist them for the next dispatch-time session. Detection lives here (the
    only place with cross-dispatch context). Candidates are advisory: a pin moves
    only after a same-model comparison is judged (/orchestration_metrics)."""
    cands = [dict(c) for c in (compute_candidates(rows) if cands is None else cands)]
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    for c in cands:
        c['date'] = stamp
    # Atomic replace: concurrent sessions share one checkout and may run the
    # summary in parallel -- a half-written file would corrupt report()'s read.
    om._atomic_write_json(CANDIDATES_FILE, cands, indent=1)
    if cands:
        w('\n-- Over-pin candidates (computed, never rated) --')
        w(f"{'family':<28} {'model':<20} {'run at':<10} {'->':<4} {'try':<8} {'cost x':>7} {'n':>4}")
        for c in cands:
            w(f"{c['family'][:28]:<28} {str(c.get('model') or '?')[:20]:<20} {c['effort']:<10} "
              f"{'->':<4} {c['suggested']:<8} "
              f"{c['cost_ratio']:>6.1f}x {c['n_hi'] + c['n_lo']:>4}")
        w("Advisory: each row is a same-model adjacent-rung comparison worth running (/pin_ab). "
          "No pin changes until that comparison is judged; record its outcome per "
          "/orchestration_metrics Incremental rating.")
    else:
        fals = sum(1 for r in rows if outcome_of(r) in ('defects', 'rework', 'discarded'))
        unrated = sum(1 for r in rows if outcome_of(r) == 'unrated')
        if fals:
            w(f'\nNo over-pin candidates ({fals} falsification event(s) in the archive). Zero '
              'candidates does not prove the table is calibrated.')
        elif unrated:
            w(f'\nNo over-pin candidates and no falsification events, but {unrated} unrated '
              'record(s) sit outside every candidate cell: they did not complete, or predate the default.')
        else:
            w('\nNo over-pin candidates and no falsification events. Zero candidates does not '
              'prove the pin table converged; a lower pin still needs a judged same-model '
              'comparison (/orchestration_metrics).')


def report_sidecar(side):
    """Sidecar tables, ONE PER servedModel. USD, requested-effort coordinates —
    never merged with (or averaged into) the Anthropic tables above.

    Split by model, never blended: DeepSeek's tiers differ ~3.1x on fresh tokens
    (2.69x on a real historical workload), so a single averaged $/run describes no
    model that exists. A blended figure looks like information and is not.

    Ledger caveat: rows written before 2026-08-12 were priced with hardcoded FLASH
    rates, so any pro row from before then under-reports by ~3.11x, and every row
    used a 0.003 cache rate rather than 0.0028. Mixed-provenance totals are flagged
    below rather than silently summed.
    """
    if not side:
        return
    by_model = {}
    for r in side:
        by_model.setdefault(r['model'] or '?', []).append(r)

    w('')
    w('-- Sidecar runs (real USD; effort = requested vendor coordinate, NOT an Anthropic rung) --')
    if len(by_model) > 1:
        w('   One table per servedModel. NEVER average across models: the tiers differ ~3.1x')
        w('   on fresh tokens, so a blended $/run describes no model that exists.')

    for model_id in sorted(by_model):
        rows = by_model[model_id]
        w('')
        w(f'   [{model_id}]  {len(rows)} run(s)')
        w(f"{'label':<30} {'eff':<6} {'$cost':>8} {'in':>8} {'out':>8} {'cacheR':>8} "
          f"{'turns':>6} {'sec':>6} {'state':<10}")
        w('-' * 101)
        for r in sorted(rows, key=lambda x: x['run']):
            cu = r.get('cost_usd')
            cell = f"{cu:>8.4f}" if isinstance(cu, (int, float)) else f"{'n/a':>8}"
            secs = (f"{r['secs']:>6.0f}" if om._optional_number(r.get('secs')) is not None
                    else f"{'n/a':>6}")
            w(f"{r['label'][:30]:<30} {r['effort']:<6} {cell} "
              f"{fmt(r.get('inp')):>8} {fmt(r.get('out')):>8} {fmt(r.get('cr')):>8} "
              f"{fmt(r.get('turns')):>6} {secs} {r['state']:<10}")
            for line in effort_lines(r):
                w(line)
        w('-' * 101)
        priced = [r for r in rows if isinstance(r.get('cost_usd'), (int, float))]
        sub = sum(r['cost_usd'] for r in priced)
        mean = f"${sub / len(priced):.4f}/run" if priced else 'n/a'
        note = ''
        unspent = [r for r in rows if not isinstance(r.get('cost_usd'), (int, float))]
        if unspent:
            basis = next((r.get('cost_basis') for r in unspent if r.get('cost_basis')), 'no dollar price')
            note = f" | {len(unspent)} with no spend ({basis}) - excluded from $ figures"
        listed = [r['list_usd'] for r in rows if isinstance(r.get('list_usd'), (int, float))]
        if listed:
            note += f" | list-price ${sum(listed):.4f} over {len(listed)} run(s) (comparison, not spend)"
        w(f"   subtotal ${sub:.4f} | in {_total_text(rows, 'inp')} | out {_total_text(rows, 'out')} | "
          f"cacheR {_total_text(rows, 'cr')} | turns {_total_text(rows, 'turns')} | mean {mean}{note}")

    w('')
    priced_all = [r for r in side if isinstance(r.get('cost_usd'), (int, float))]
    unpriced_all = len(side) - len(priced_all)
    w(f"{len(side)} sidecar run(s) across {len(by_model)} model(s) | "
      f"total ${sum(r['cost_usd'] for r in priced_all):.4f} over {len(priced_all)} priced run(s)"
      + (f" ({unpriced_all} unpriced)" if unpriced_all else '') + " | "
      f"in {_total_text(side, 'inp')} | out {_total_text(side, 'out')} | "
      f"cacheR {_total_text(side, 'cr')} | turns {_total_text(side, 'turns')}")
    if len(by_model) > 1:
        w("   (total is a spend figure, not a comparison - per-model subtotals above are the "
          "comparable unit)")


def family_of(label):
    """Shape family = the label's prefix before the first ':' (the stable
    authoring convention: 'plancheck:memory-gotchas' -> 'plancheck')."""
    return label.split(':', 1)[0] if ':' in label else label


UNKNOWN_MODELS = frozenset({'', '?', 'unknown', 'none'})


def _known_model(model):
    """The row's model, or None when it was not recorded. '?' and 'unknown' are placeholders, not a
    population: pooling them compares whichever models happened to go unrecorded."""
    m = str(model or '').strip()
    return None if m.lower() in UNKNOWN_MODELS else m


def compute_candidates(rows):
    """Provisional over-pin candidates derived from the archive (Anthropic rows only).

    A candidate is a (family, model, effort) cell that is clean-only, whose next-lower
    rung cell OF THE SAME MODEL is also clean-only, but which cost >= CANDIDATE_RATIO_MIN x
    as much per agent for comparable work (mean-turns ratio <= CANDIDATE_TURNS_MAX).
    Rows of another model, or rows with no model, are a different population and never
    the cheaper rung: a candidate changes exactly one factor.
    Cost alone cannot flag a cell -- adjacent rungs cost ~1.5-2x by pricing
    design -- so the turns proxy separates 'naturally pricier rung' from 'same
    work, deeper reasoning, no better outcome'. Candidates are computed, never
    narrated. They are advisory: each names a same-model adjacent-rung comparison
    worth running, and no pin moves until that comparison is judged.
    """
    by_family = {}
    for r in rows:
        if r.get('source') == 'sidecar':
            continue
        by_family.setdefault(family_of(r.get('label', '?')), []).append(r)
    cands = []
    for fam, grp in by_family.items():
        # Rows archived without transcripts (cost 0) are unmeasurable -- exclude.
        grp = [r for r in grp if om._number(r.get('cost')) > 0]
        cells = {}
        for r in grp:
            cells.setdefault((_known_model(r.get('model')), r.get('effort', '?')), []).append(r)
        models = sorted({m for m, _ in cells if m is not None})
        for model in models:
            rungs = sorted((e for (m, e) in cells if m == model and e in EFFORT_ORDER),
                           key=lambda e: EFFORT_ORDER[e])
            for hi, lo in zip(rungs[1:], rungs):
                if EFFORT_ORDER[hi] != EFFORT_ORDER[lo] + 1:
                    continue  # a missing middle rung is untested, never skipped
                cand = _rung_candidate(fam, model, hi, lo, cells[(model, hi)], cells[(model, lo)])
                if cand:
                    cands.append(cand)
    return sorted(cands, key=lambda c: -c['cost_ratio'])


def _rung_candidate(fam, model, hi, lo, g_hi, g_lo):
    """One (family, model) adjacent-rung comparison; None unless every gate passes."""
    if len(g_hi) < CANDIDATE_MIN_N or len(g_lo) < CANDIDATE_MIN_N:
        return None
    if any(outcome_of(r) != 'clean' for r in g_hi + g_lo):
        return None
    c_hi, _, _ = om._field_stats(g_hi, 'cost')
    c_lo, _, _ = om._field_stats(g_lo, 'cost')
    c_hi /= len(g_hi)
    c_lo /= len(g_lo)
    if c_lo <= 0 or c_hi / c_lo < CANDIDATE_RATIO_MIN:
        return None
    t_hi, n_t_hi, missing_t_hi = om._field_stats(g_hi, 'turns')
    t_lo, n_t_lo, missing_t_lo = om._field_stats(g_lo, 'turns')
    if missing_t_hi or missing_t_lo or not n_t_hi or not n_t_lo:
        return None
    t_hi /= n_t_hi
    t_lo /= n_t_lo
    if t_lo > 0 and t_hi / t_lo > CANDIDATE_TURNS_MAX:
        return None
    return dict(family=fam, model=model, effort=hi, suggested=lo,
                cost_ratio=round(c_hi / c_lo, 2),
                n_hi=len(g_hi), n_lo=len(g_lo))


ROLLUP_SCOPE = ("this session's main transcript, its Workflow agents and its attributed sidecar "
                "records; not the account usage page")


ROLLUP_UNIT = ("tokens by column plus `list`, a per-request list-price weight, never spend; "
               "recorded cache-write TTL splits are retained; totals-only rows carry tier_basis=untiered")


# Report classifiers for --rollup: each picks what a row counts; none gates anything. The idle gap is the
# 1-hour prompt-cache TTL (F9).
IDLE_REWRITE_GAP_S = 3600


IDLE_REWRITE_MIN_TOKENS = 50000


_EPOCH_MS_THRESHOLD = 1e11


def context_spread(contexts, compactions):
    """{min, p10, median, p90, max, compactions} over per-call context sizes; the five values are None
    with no calls. Deciles interpolate between ranks (`statistics.quantiles`, inclusive)."""
    out = dict(min=None, p10=None, median=None, p90=None, max=None, compactions=compactions)
    if not contexts:
        return out
    ordered = sorted(contexts)
    deciles = statistics.quantiles(ordered, n=10, method='inclusive') if len(ordered) > 1 else [ordered[0]] * 9
    out.update(min=ordered[0], p10=round(deciles[0]), median=round(deciles[4]), p90=round(deciles[8]),
               max=ordered[-1])
    return out


def orchestrator_row(transcript_path, data=None):
    """Row `O`: the main transcript's deduped calls priced at list, its tokens in the `tokens` shape every
    priced row shares, the context spread over its calls (context = input + cache read + cache write), its
    wall-time partition and the waste measures read off its calls. An unpriced model adds to
    `unpriced_calls`, never to `list`."""
    data = data if data is not None else om._registry()
    wall = session_timeline.partition(transcript_path)
    bookkeeping_ids = set(wall.pop('bookkeeping_ids'))
    big_results = wall.pop('big_results')
    tool_messages = wall.pop('tool_messages')
    tokens = dict(fresh=0, cache_read=0, cache_write=0, cache_write_5m=0, cache_write_1h=0, output=0)
    contexts = []
    row = dict(id='O', kind='orchestrator', state=wall['state'], calls=0, tokens=tokens, list=0.0,
               tier_basis='per-request', unpriced_calls=0, context=context_spread([], wall['compactions']),
               idle_rewrites=dict(n=0, tokens=0, list=0.0),
               bookkeeping=dict(messages=0, of=tool_messages, list=0.0), big_results=big_results, wall=wall)
    if wall['state'] != 'ok':
        return row
    previous_ts = None
    for c in transcript_usage.read_transcript(transcript_path, ledger={})['calls']:
        if c['model'] == transcript_usage.SYNTHETIC_MODEL:
            continue
        fresh, cache_read, output = c['inp'] or 0, c['cr'] or 0, c['out'] or 0
        written, written_1h = c['cw'] or 0, c['cw1h'] or 0
        usd, _problem = model_registry.list_price(
            c['model'] or '?', fresh, cache_read, output, data=data, cache_write=written - written_1h,
            cache_write_1h=written_1h, multiplier=1.0, requests=[c])
        row['calls'] += 1
        tokens['fresh'] += fresh
        tokens['cache_read'] += cache_read
        tokens['cache_write'] += written
        tokens['cache_write_5m'] += written - written_1h
        tokens['cache_write_1h'] += written_1h
        tokens['output'] += output
        if usd is None:
            row['unpriced_calls'] += 1
        else:
            row['list'] += usd
        contexts.append(fresh + cache_read + written)
        if (previous_ts is not None and c['ts'] is not None and c['ts'] - previous_ts > IDLE_REWRITE_GAP_S
                and written >= IDLE_REWRITE_MIN_TOKENS):
            row['idle_rewrites']['n'] += 1
            row['idle_rewrites']['tokens'] += written
            row['idle_rewrites']['list'] += usd or 0.0
        if c['id'] in bookkeeping_ids:
            row['bookkeeping']['messages'] += 1
            row['bookkeeping']['list'] += usd or 0.0
        if c['ts'] is not None:
            previous_ts = c['ts']
    row['context'] = context_spread(contexts, wall['compactions'])
    return row


def read_journal(run_dir):
    """One Workflow run's `journal.jsonl`: {'state': 'ok'|'absent'|'unreadable at line 1', 'bad': first
    unparseable line number or None, 'events': [{line, type, agentId, key, label, phase}]}. Blank and
    unparseable lines yield no event."""
    out = {'state': 'ok', 'bad': None, 'events': []}
    path = os.path.join(str(run_dir), 'journal.jsonl')
    if not os.path.isfile(path):
        out['state'] = 'absent'
        return out
    try:
        with open(path, encoding='utf-8') as fh:
            lines = fh.readlines()
    except OSError:
        out['state'] = 'unreadable at line 1'
        return out
    for number, text in enumerate(lines, 1):
        if not text.strip():
            continue
        try:
            row = json.loads(text)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            out['bad'] = out['bad'] or number
            continue
        out['events'].append({'line': number, **{key: row.get(key) for key in ('type', 'agentId', 'key', 'label', 'phase')}})
    return out


def journal_attempts(run_dir):
    """The `started` rows of one run's journal in file order, each with its re-run class.

    Within one label, a later start whose key equals an earlier start's is a `retry`. One whose key
    differs from the label's previous start is a `rerun` when that attempt has a `result`/`failed` row
    (finished work run again) and a `resume` when it has not. `state` is `ok`, `absent`, or
    `unreadable at line N`; an unreadable journal yields no starts, so nothing from it is merged.
    Returns {'state', 'starts': [{agentId, key, label, phase, line}], 'classes': {agentId: class}}."""
    out = dict(state='ok', starts=[], classes={})
    journal = read_journal(run_dir)
    if journal['state'] != 'ok':
        out['state'] = journal['state']
        return out
    if journal['bad']:
        return dict(state='unreadable at line %d' % journal['bad'], starts=[], classes={})
    parsed = [(e['line'], e) for e in journal['events']]
    finished = {e['agentId'] for e in journal['events'] if e['type'] in ('result', 'failed')}
    by_label = {}
    for number, row in parsed:
        if row.get('type') != 'started':
            continue
        start = dict(agentId=row.get('agentId'), key=row.get('key'), label=row.get('label'),
                     phase=row.get('phase'), line=number)
        earlier = by_label.setdefault(start['label'], [])
        if any(e['key'] == start['key'] for e in earlier):
            out['classes'][start['agentId']] = 'retry'
        elif earlier:
            out['classes'][start['agentId']] = 'rerun' if earlier[-1]['agentId'] in finished else 'resume'
        earlier.append(start)
        out['starts'].append(start)
    return out


def attempt_rows(session, run_id, diagnostics=None):
    """Rows for agents of one run that `workflowProgress` does not list, which `run_rows` (one row per
    label) never sees: `superseded` when the journal started the agent, `orphan` (label `?`) when only a
    transcript holds it. An unreadable journal yields none: it cannot say which transcripts are orphans."""
    run = om._read_json_object(os.path.join(session, 'workflows', run_id + '.json'), diagnostics, 'workflow')
    if not run:
        return []
    rid = run.get('runId') or run_id
    run_dir = os.path.join(session, 'subagents', 'workflows', rid)
    journal = journal_attempts(run_dir)
    if journal['state'] not in ('ok', 'absent'):
        return []
    listed = {e.get('agentId') for e in run.get('workflowProgress') or []
              if isinstance(e, dict) and e.get('type') == 'workflow_agent'}
    usage = om.agent_usage(run_dir)
    eff, pins = om.efforts_for(run), om.pin_tokens(run)
    session_id = os.path.basename(os.path.abspath(session))
    labels = {s['agentId']: s for s in journal['starts']}
    rows = []
    for aid in list(labels) + sorted(a for a in usage if a not in labels):
        if aid in listed or aid not in usage:
            continue
        start = labels.get(aid)
        u = dict(usage[aid])
        u.pop('first_ts', None)
        model = u.get('served_model') or ''
        base = om._agent_base(rid, run, dict(label=start['label'] if start else '?', model=model), eff, pins)
        rows.append(dict(base, phase=(start or {}).get('phase') or '', agent_id=aid, session_id=session_id,
                         attempt='superseded' if start else 'orphan',
                         run_date=om.run_date_of(run.get('timestamp')), list_usd=om.list_usd(model, u), **u))
    return rows


def agent_tool_rows(session):
    """One row per Agent-tool subagent: a session-level `subagents/agent-<id>.jsonl`, which no Workflow
    record lists. It runs on the session's own model and effort, so its effort is `inherited-session`."""
    session_id = os.path.basename(os.path.abspath(session))
    rows = []
    for aid, u in sorted(om.agent_usage(os.path.join(session, 'subagents')).items()):
        u = dict(u)
        first_ts = u.pop('first_ts', None)
        model = u.get('served_model') or ''
        rows.append(dict(run='agent-tool', workflow='agent-tool', label='agent-' + aid, model=model,
                         effort='inherited-session', state='done', phase='', agent_id=aid,
                         session_id=session_id, source='agent-tool', timestamp=first_ts,
                         run_date=om.run_date_of(first_ts), list_usd=om.list_usd(model, u), **u))
    return rows


def _sidecar_list(row, data=None):
    """List price from reachable requests, an already tiered record, or marked untiered totals."""
    parts = [om._optional_number(row.get(k)) for k in ('inp', 'cr', 'out', 'cw')]
    if parts[0] is None and parts[2] is None:
        return None
    inp, cr, out, cw = (p or 0 for p in parts)
    requests = row.get('requests')
    if requests is None and row.get('record_path'):
        rec = om._read_json_object(row['record_path'], None, 'sidecar-record')
        if rec:
            priced = model_registry.reprice_record(rec, row['record_path'], data=data if data is not None else om._registry())
            if priced.get('costTierBasis') != 'untiered':
                row['tier_basis'] = priced['costTierBasis']
                row['pricing_problem'] = priced.get('costPricingProblem')
                usd = om._optional_number(priced.get('costUSD'))
                return usd / (priced.get('priceMultiplier') or 1.0) if usd is not None else None
    if requests is None and row.get('tier_basis') == 'invalid':
        return None
    if requests is None and str(row.get('tier_basis')).startswith('per-request') and om._optional_number(row.get('list_usd')) is not None:
        return row['list_usd'] / (row.get('price_multiplier') or 1.0)
    row['tier_basis'] = 'per-request' if requests is not None else 'untiered'
    hour = row.get('cw1h') or 0
    return model_registry.list_price(row.get('model') or '?', inp, cr, out, data=data if data is not None else om._registry(), cache_write=cw - hour,
                                     cache_write_1h=hour, requests=requests, multiplier=1.0)[0]


def _row_list(row):
    return _sidecar_list(row) if row.get('source') == 'sidecar' else om._optional_number(row.get('list_usd'))


def _dispatch_row(row, kind, number, rerun, journal):
    return dict(
        id='D%d' % number, kind=kind, run=row.get('run'), label=row.get('label'),
        engine=row.get('source') if row.get('source') in ('sidecar', 'agent-tool') else 'workflow', workflow=row.get('workflow'),
        model=row.get('model'), effort=row.get('effort'), attempt=row.get('attempt', 'current'),
        rerun=rerun, journal=journal,
        tokens=dict(fresh=row.get('inp'), cache_read=row.get('cr'), cache_write=row.get('cw'),
                    output=row.get('out')),
        list=_row_list(row), tier_basis=row.get('tier_basis', 'untiered'), secs=row.get('secs'),
        model_secs=om._optional_number(row.get('model_secs')), outcome='n/a', waste=None, waste_list=0.0, waste_min=0.0,
        **{'yield': None})


def _rollup_outcomes(session_rows):
    """{id(row): outcome}: the archived row for (run, label), else `unrated`."""
    archived = om.archived_by_pair()
    out = {}
    for r in session_rows:
        got = archived.get((r['run'], r['label']))
        got = outcome_of(got) if got else None
        out[id(r)] = got if got in om.OUTCOMES else 'unrated'
    return out


def _seat_yield(row, overlaps):
    """A review seat's `{found, unique, duplicate}`, its run's `unmeasured`/`unreadable` state, else None."""
    if not om._is_review_seat(row) or row.get('attempt', 'current') != 'current':
        return None
    got = overlaps.get(row.get('run'))
    if not got:
        return None
    gap = next((k for k in ('unreadable', 'unmeasured') if k in got), None)
    if gap:
        return dict(state=gap, reason=got[gap])
    for seat in got['seats'].values():
        if seat['label'] == row.get('label'):
            return dict(found=seat['found'], unique=seat['unique'], duplicate=seat['duplicate'])
    return None


def proofs_row(o_row):
    """Row `P`: the foreground test and commit time read off the transcript partition."""
    wall = o_row['wall']
    commits = wall.get('commit_secs') or []
    budget = session_timeline.commit_budget_s()
    return dict(id='P', kind='proofs', fg_test_s=wall['buckets'].get('tool:shell_test', 0.0),
                commits=dict(n=len(commits), secs=sum(commits),
                             over_budget=sum(1 for c in commits if c > budget), budget_s=budget))


JOB_TIME_LONGEST = 8


_JOB_TIME_BASH = (
    (re.compile(r'floor_replay'), 'Bash:replay'),
    (re.compile(r'floor_time'), 'Bash:timing'),
    (re.compile(r'run_wait\.py'), 'Bash:wait'),
    (re.compile(r'runfloor\.sh|machine_slots\.py run|unittest|pytest|harness_tests|vitest|playwright|'
                r'npm (run )?test|verify\.ps1|e2e'), 'Bash:tests'),
    (re.compile(r'(^|[;&|]\s*)git\b|git -C'), 'Bash:git'),
)


def job_time_category(name, tool_input):
    """The bucket one tool call's gap lands in: a non-Bash call keeps its tool name; a Bash call
    reads its command for replay, timing, wait, tests or git, else other, matched in that order."""
    if name != 'Bash':
        return name
    command = (tool_input or {}).get('command', '') or ''
    for pattern, bucket in _JOB_TIME_BASH:
        if pattern.search(command):
            return bucket
    return 'Bash:other'


def job_time_split(path):
    """Split one sidecar job's wall time from its stream or transcript JSONL (`None` when the path
    cannot be read). Method: every gap between consecutive timestamped user/assistant rows goes to
    the LATER row's kind: an assistant row -> `model`, a tool_result row -> the category of the tool
    call it answers (`job_time_category`). A file's buckets sum to its span. Malformed lines and rows
    without a timestamp are skipped; no timestamped rows leaves span 0 and no buckets."""
    calls, rows = {}, []
    try:
        handle = open(path, encoding='utf-8', errors='replace')
    except OSError:
        return None
    with handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get('type') not in ('assistant', 'user'):
                continue
            stamp = transcript_usage.parse_ts(row.get('timestamp'))
            if stamp is None:
                continue
            content = (row.get('message') or {}).get('content') or []
            if isinstance(content, str):
                content = []
            kind = 'model'
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use':
                    tool_input = block.get('input') or {}
                    calls[block.get('id')] = (job_time_category(block.get('name'), tool_input),
                                              str(tool_input.get('command', ''))[:140])
                if block.get('type') == 'tool_result':
                    kind = ('tool', block.get('tool_use_id'))
            rows.append((stamp, kind))
    rows.sort(key=lambda item: item[0])
    buckets, counts, longest = {}, {}, []
    for (a, _), (b, kind) in zip(rows, rows[1:]):
        gap = b - a
        if kind == 'model':
            buckets['model'] = buckets.get('model', 0.0) + gap
        else:
            category, command = calls.get(kind[1], ('unknown', ''))
            buckets[category] = buckets.get(category, 0.0) + gap
            counts[category] = counts.get(category, 0) + 1
            longest.append((gap, category, command))
    span = rows[-1][0] - rows[0][0] if rows else 0.0
    return dict(path=path, span=span, buckets=buckets, counts=counts, longest=longest)


def report_job_time(paths):
    """Print each job stream's wall-time split: span, each bucket's minutes, share and call count,
    and the longest calls. Returns 1 for a missing or unreadable file, 0 otherwise."""
    for path in paths:
        split = job_time_split(path)
        if split is None:
            w('REFUSED: no such job stream: %s' % path)
            return 1
        w('== %s' % path)
        w('span %.0f min' % (split['span'] / 60.0))
        for name, secs in sorted(split['buckets'].items(), key=lambda item: item[1], reverse=True):
            share = 100.0 * secs / split['span'] if split['span'] else 0.0
            w('  %-14s %7.1f min %5.1f%%  n=%s' % (name, secs / 60.0, share, split['counts'].get(name, '')))
        w('  longest calls:')
        for gap, category, command in sorted(split['longest'], reverse=True)[:JOB_TIME_LONGEST]:
            w('   %5.1f min %-12s %r' % (gap / 60.0, category, command))
    return 0


def _wall_split(buckets):
    split = dict(orchestrator=0.0, dispatches=0.0, proofs=0.0, owner=0.0, away=0.0, other=0.0)
    for name, secs in buckets.items():
        if name in ('tool:shell_test', 'idle:shell_test_bg'):
            split['proofs'] += secs
        elif name == 'gen' or name.startswith('tool:'):
            split['orchestrator'] += secs
        elif name.startswith('idle:'):
            split['dispatches'] += secs
        elif name in ('owner', 'away'):
            split[name] += secs
        else:
            split['other'] += secs
    return split


def _union_seconds(spans):
    """Total length of the union of (start, seconds) spans; a span with no start counts its seconds alone."""
    total, end = 0.0, None
    for start, secs in sorted((s for s in spans if s[0] is not None), key=lambda s: s[0]):
        if end is None or start >= end:
            total += secs
            end = start + secs
        elif start + secs > end:
            total += start + secs - end
            end = start + secs
    return total + sum(secs for start, secs in spans if start is None)


def _stamp_seconds(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000.0 if value > _EPOCH_MS_THRESHOLD else float(value)
    return transcript_usage.parse_ts(value) or 0.0


def build_rollup(session, diagnostics=None, overlaps=None):
    """The `--rollup` document: rows O, D1..Dn, P, T and X for one session directory. Read-only.
    `overlaps` replaces the journal-derived review seat overlaps (`session_seat_overlaps`)."""
    sid = os.path.basename(os.path.normpath(str(session)))
    o_row = orchestrator_row(os.path.normpath(str(session)) + '.jsonl')
    overlaps = om.session_seat_overlaps(session) if overlaps is None else overlaps
    wdir = os.path.join(session, 'workflows')
    try:
        names = sorted(fn for fn in os.listdir(wdir) if fn.endswith('.json'))
    except OSError:
        names = []
    claims = om._task_claims()
    groups, spans = [], {}
    for fn in names:
        run_id = fn[:-5]
        record = om._read_json_object(os.path.join(wdir, fn), diagnostics, 'workflow')
        if not record:
            continue
        rid = record.get('runId') or run_id
        journal = journal_attempts(os.path.join(session, 'subagents', 'workflows', rid))
        order = {s['agentId']: s['line'] for s in journal['starts']}
        rows = ([dict(r, attempt='current') for r in om.run_rows(session, run_id, diagnostics, claims)]
                + attempt_rows(session, run_id, diagnostics))
        rows.sort(key=lambda r: order.get(r.get('agent_id'), float('inf')))
        kind = 'instrument' if om.is_instrument_run(record) else 'workflow'
        for aid, u in om.agent_usage(os.path.join(session, 'subagents', 'workflows', rid)).items():
            spans[(rid, aid)] = (transcript_usage.parse_ts(u.get('first_ts')), u.get('secs') or 0.0)
        groups.append((_stamp_seconds(record.get('startTime') or record.get('timestamp')), rid, kind, journal,
                       rows))
    for row in om.collect_session_sidecar(session, diagnostics):
        groups.append((_stamp_seconds(row.get('timestamp')), row.get('run') or '', 'sidecar',
                       dict(state='n/a', classes={}), [dict(row, attempt='current')]))
    for row in agent_tool_rows(session):
        groups.append((_stamp_seconds(row.get('timestamp')), row['agent_id'], 'agent_tool',
                       dict(state='n/a', classes={}), [dict(row, attempt='current')]))
    groups.sort(key=lambda g: (g[0], g[1]))
    outcomes = _rollup_outcomes([r for g in groups if g[2] != 'instrument' for r in g[4]
                                 if r['attempt'] == 'current'])
    dispatch, number, waste_spans = [], 0, {}
    for _stamp, _rid, kind, journal, rows in groups:
        for row in rows:
            number += 1
            d_row = _dispatch_row(row, kind, number, journal['classes'].get(row.get('agent_id')),
                                  journal['state'])
            dispatch.append(d_row)
            if kind == 'instrument' or row['attempt'] != 'current':
                continue
            d_row['outcome'] = outcomes[id(row)]
            d_row['yield'] = _seat_yield(row, overlaps)
            listed = d_row['list'] or 0.0
            yielded = d_row['yield'] or {}
            if d_row['rerun'] == 'rerun':
                d_row['waste'], d_row['waste_list'] = 'rerun', listed
            elif d_row['outcome'] in ('discarded', 'rework'):
                d_row['waste'], d_row['waste_list'] = d_row['outcome'], listed
            elif yielded.get('found') and yielded.get('duplicate'):
                d_row['waste'] = 'duplicate-share'
                d_row['waste_list'] = listed * yielded['duplicate'] / yielded['found']
            if d_row['waste'] and d_row['waste'] != 'duplicate-share':
                d_row['waste_min'] = (d_row['secs'] or 0.0) / 60.0
                waste_spans.setdefault(row.get('run'), []).append(
                    spans.get((row.get('run'), row.get('agent_id')), (None, d_row['secs'] or 0.0)))
    list_groups = dict(orchestrator=o_row['list'], workflow=0.0, sidecar=0.0, agent_tool=0.0, instrument=0.0)
    tokens = dict(o_row['tokens'], cache_write_unsplit=0)
    for d_row in dispatch:
        list_groups[d_row['kind']] += d_row['list'] or 0.0
        t = d_row['tokens']
        tokens['fresh'] += t['fresh'] or 0
        tokens['cache_read'] += t['cache_read'] or 0
        tokens['cache_write'] += t['cache_write'] or 0
        tokens['cache_write_unsplit'] += t['cache_write'] or 0
        tokens['output'] += t['output'] or 0
    total_list = sum(list_groups.values())
    wasted = [d for d in dispatch if d['waste']]
    waste_list = sum(d['waste_list'] for d in wasted)
    timed = [d for d in dispatch if d['model_secs'] is not None]
    walled = [d['secs'] for d in dispatch if om._optional_number(d['secs']) is not None]
    total = dict(id='T', kind='total', tokens=tokens, list=dict(list_groups, total=total_list),
                 wall=dict(span=o_row['wall']['span'], split=_wall_split(o_row['wall']['buckets'])),
                 secs=sum(walled) if walled else None,
                 model_secs=sum(d['model_secs'] for d in timed) if timed else None, model_rows=len(timed),
                 model_rows_secs=sum(om._optional_number(d['secs']) or 0.0 for d in timed),
                 priced_rows=len(dispatch) + 1)
    waste = dict(id='X', kind='waste', rows=[d['id'] for d in wasted], list=waste_list,
                 minutes=sum(_union_seconds(run_spans) for run_spans in waste_spans.values()) / 60.0,
                 share=waste_list / total_list if total_list else 0.0)
    return dict(session=sid, scope=ROLLUP_SCOPE, unit=ROLLUP_UNIT,
                rows=[o_row] + dispatch + [proofs_row(o_row), total, waste])


def _kilo(tokens):
    return 'n/a' if tokens is None else '%dk' % round(tokens / 1000.0)


def _secs(value):
    return 'n/a' if value is None else '%.0fs' % value


def report_rollup(doc):
    w('Scope: ' + doc['scope'] + '.')
    w('Unit: ' + doc['unit'] + '.')
    for row in doc['rows']:
        if row['kind'] == 'orchestrator':
            ctx = row['context']
            w("O  orchestrator  calls %d  list %.2f  wall %.0fs  context min %s p10 %s median %s p90 %s max %s  "
              "compactions %d  state %s"
              % (row['calls'], row['list'], row['wall']['span'],
                 *(_kilo(ctx[k]) for k in ('min', 'p10', 'median', 'p90', 'max')), ctx['compactions'],
                 row['state']))
        elif row['id'].startswith('D'):
            w("%-4s %-10s %-34s %-10s %-9s list %s  secs %s  model %s  %s"
              % (row['id'], row['kind'], str(row['label'])[:34], row['attempt'], row['outcome'],
                 'n/a' if row['list'] is None else '%.2f' % row['list'], _secs(row['secs']),
                 _secs(row['model_secs']), row['waste'] or ''))
        elif row['id'] == 'P':
            w("P  proofs  foreground test %.0fs  commits %d (%d over %ds)"
              % (row['fg_test_s'], row['commits']['n'], row['commits']['over_budget'], row['commits']['budget_s']))
        elif row['id'] == 'T':
            w("T  total list %.2f over %d row(s)  dispatch wall %s  model %s over %d row(s) whose wall is %s"
              % (row['list']['total'], row['priced_rows'], _secs(row['secs']), _secs(row['model_secs']),
                 row['model_rows'], _secs(row['model_rows_secs'])))
        elif row['id'] == 'X':
            w("X  waste list %.2f (%.1f min, %.1f%% of total)" % (row['list'], row['minutes'], 100 * row['share']))


def superseded_line(session, run_id):
    """One line naming a run's superseded and orphan attempts, which the per-run tables never price; None
    when it has none."""
    rows = attempt_rows(session, run_id)
    if not rows:
        return None
    listed = sum(om._optional_number(r.get('list_usd')) or 0.0 for r in rows)
    return ('Superseded attempts: %s has %d superseded or orphan attempt(s) outside this table, list %.2f; '
            '`--rollup` prices every attempt.' % (run_id, len(rows), listed))


def report_superseded(session):
    wdir = os.path.join(session, 'workflows')
    try:
        names = sorted(fn[:-5] for fn in os.listdir(wdir) if fn.endswith('.json'))
    except OSError:
        return
    for run_id in names:
        line = superseded_line(session, run_id)
        if line:
            w(line)


def run_rollup(session_arg, json_path):
    session = om.find_session_dir(session_arg)
    if not session:
        w('Could not locate a session directory.')
        return 1
    doc = build_rollup(session, [])
    report_rollup(doc)
    if json_path:
        om._atomic_write_json(json_path, doc)
    return 0


def pricier_pins(rows, data=None, costs=None):
    """Archived dispatches pinned to a row while another row claiming the same tier costs less on the ladder.

    One dict per such dispatch: {label, date, model, tier, cost, cheaper: [aliases, cheapest first]}. A fact for
    review, computed from the record and the registry: a cheaper claimant may not clear the work's `±`, so this
    flags a pin to check and never rules it wrong. A row with no tier, or a model the registry cannot resolve,
    has nothing to compare and is skipped."""
    data = data if data is not None else model_registry.load()
    costs = costs if costs is not None else model_registry.ladder_costs(data)
    out = []
    for row in rows:
        tier = row.get('tier')
        pinned = model_registry.row_for_model(row.get('model'), data) if tier else None
        if not pinned or costs.get(pinned['id']) is None:
            continue
        mine = costs[pinned['id']]
        try:
            serving = model_registry.rows_for_tier(tier, data)
        except Exception:
            continue
        cheaper = [m for m in model_registry.cheapest_first(serving, costs=costs)
                   if m['id'] != pinned['id'] and (costs.get(m['id']) or 0) > mine]
        if cheaper:
            out.append({'label': row.get('label'), 'date': row.get('date'), 'model': pinned.get('alias') or pinned['id'],
                        'tier': tier, 'cost': mine, 'cheaper': [m.get('alias') or m['id'] for m in cheaper]})
    return out


# Tiers whose rows sit close in quality, so a cheaper claimant is usually a real saving. Executor, architect and
# orchestrator rows differ widely in quality, and a cheaper claimant there says nothing without the work's +/- read.
PRICIER_PIN_TIERS = ('fanout', 'scout')


def report_pricier_pins(days, tiers=PRICIER_PIN_TIERS):
    """Print the archive's pricier pins of the last `days` days in `tiers`, grouped by tier and pinned row.

    Reads through `archive_rows`, so a rotated shard (`.jsonl.1`) counts and an ignored run stays out,
    and dates every row by its own run (`row_date`), never by when the row was archived: the archive
    date is a different fact and a twenty-day-old pin re-archived today is not a today pin."""
    since = datetime.now(timezone.utc).date().toordinal() - days
    if not om._archive_paths(om.ARCHIVE):
        w('cannot read the archive: no file at %s' % om.ARCHIVE)
        return 1
    rows, side, _ = om.archive_rows()
    keep = []
    for r in rows + side:
        d = row_date(r)
        if not d:
            continue
        try:
            if datetime.strptime(d, '%Y-%m-%d').date().toordinal() >= since:
                keep.append(r)
        except ValueError:
            continue
    rows = [r for r in keep if r.get('tier') in tiers]
    hits = pricier_pins(rows)
    groups = {}
    for h in hits:
        groups.setdefault((h['tier'], h['model'], tuple(h['cheaper'])), []).append(h['label'])
    w('Pricier pins, last %d days, tiers %s: %d of %d dispatches had a cheaper row claiming their tier.'
      % (days, '/'.join(tiers), len(hits), len(rows)))
    w('Each is a pin to check against the ladder +/- cell, not a verdict: the cheaper row may not clear the work.')
    for (tier, model, cheaper), labels in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        w('  %-9s %-8s x%-3d cheaper: %s' % (tier, model, len(labels), ', '.join(cheaper)))
    return 0


MODES_ACCEPTS = ("[--session ID] | --sidecar-all | --all-time | --archive-summary | --run RUN_ID | "
                 "--rollup [--json PATH] | --job-time JSONL... | --pricier-pins [DAYS]")
MODES_EXAMPLE = "python3 .claude/tools/metrics_report.py --rollup"


def build_parser():
    ap = cli_usage.ShapeParser(allow_abbrev=False)  # `--archive` must not read as `--archive-summary`
    ap.accepts, ap.example = MODES_ACCEPTS, MODES_EXAMPLE
    ap.add_argument('--session')
    ap.add_argument('--rollup', action='store_true',
                    help='price the whole session (orchestrator, dispatches, proofs, waste)')
    ap.add_argument('--json', metavar='PATH', help='with --rollup: also write the machine form here')
    ap.add_argument('--job-time', nargs='+', metavar='JSONL',
                    help="split each job stream or transcript's wall time into model turns versus each tool "
                         'category')
    ap.add_argument('--archive-summary', action='store_true',
                    help='roll up the archive with the model x role tier readout; writes the candidates file')
    ap.add_argument('--run', metavar='RUN_ID',
                    help='per-seat cache write/read, output and input-equivalent for one Workflow run; '
                         'the merge agent on its own row')
    ap.add_argument('--sidecar-all', action='store_true',
                    help='report the global sidecar ledger, including unlabeled history')
    ap.add_argument('--all-time', action='store_true',
                    help="report every session's Workflow runs in this project plus the global sidecar ledger")
    ap.add_argument('--pricier-pins', type=int, nargs='?', const=30, metavar='DAYS',
                    help='list archived dispatches pinned while a cheaper row claimed their tier (default 30 days)')
    return ap


def report_archive_summary():
    if not om._archive_paths():
        w(f'No archive at {om.ARCHIVE} yet.')
        return 0
    diagnostics = []
    rows, side, ignored_n = om.archive_rows(diagnostics)
    om.report_input_diagnostics(diagnostics)
    facts = archive_facts(rows, side)
    report_model_effort(facts['cells'])
    report_kinds(facts['kinds'])
    w(f'\n{len(rows)} archived agents across {facts["runs"]} runs.'
      + (f' ({ignored_n} ignored-run sentinel(s) excluded.)' if ignored_n else ''))
    totals = facts['totals']
    w('\n-- Task totals (tools/task_record.py joins; quota cost and USD are separate columns) --')
    w(f"{'task':<36} {'rows':>5} {'qcost':>10} {'USD':>9} {'no-cost':>7}")
    for tid, t in sorted(totals['tasks'].items()):
        w(f"{tid[:36]:<36} {t['rows']:>5} {fmt(t['qcost']):>10} {t['cost_usd']:>9.2f} {t['rows_without_cost']:>7}")
    w(f"rows without a task: {totals['rows_without_task']} of {totals['rows']}; "
      f"rows without any cost: {totals['rows_without_cost']} of {totals['rows']}")
    model_tier_readout.report(rows + side, run_sessions=om._session_of_run(), outcome_of=outcome_of, write=w)
    report_seat_overlap(review_signals(rows, om._session_of_run()))
    report_panel_yield(rows + side)
    _report_candidates(rows, facts['candidates'])
    return 0


def report_all_time():
    # No single session to resolve: collect_all_workflows sweeps every session this project has, so an
    # unresolvable "current" session is not a failure here.
    input_diagnostics = []
    rows = (collect_all_workflows(input_diagnostics)
            + om.collect_sidecar(om.SIDECAR_LEDGER, include_unlabeled=True, diagnostics=input_diagnostics))
    rows = om._finalize_rows(rows, input_diagnostics)
    w('Scope: delegated dispatch only (Workflow agents across every session in this '
      'project, plus the global sidecar ledger). NOT the account\'s global usage page. '
      'Workflow cost is normalized/plan-quota; sidecar cost is real USD -- never summed.')
    overlaps = review_signals(rows, om._session_of_run())
    report(rows, input_diagnostics)
    report_seat_overlap(overlaps)
    return 0


def report_session(session_arg, sidecar_all):
    """The session's rows as the archive holds them, or as `orchestration_metrics.py --archive` would write
    them; nothing written."""
    session = om.find_session_dir(session_arg)
    if not session:
        w('Could not locate a session directory with workflow runs.')
        return 1
    input_diagnostics = []
    rows, overlaps, history = om.prepare_session_rows(session, input_diagnostics, sidecar_all,
                                                      keep_archived=not sidecar_all)
    if not rows:
        report(rows, input_diagnostics)
        report_seat_overlap(overlaps)
        report_panel_yield([], history)
        report_superseded(session)
        return 0
    if not sidecar_all:
        archived = om.archived_by_pair()
        for r in rows:
            held = archived.get((r['run'], r['label']))
            if held is None:
                om.accept_unmarked(r)
            else:
                r.update({k: v for k, v in held.items() if k in om.RATING_FIELDS})
        keys = {(r['run'], r['label']) for r in rows}
        history = [r for r in history if (r.get('run'), r.get('label')) not in keys]
    report(rows, input_diagnostics, history)
    report_seat_overlap(overlaps)
    report_review_join(rows)
    if not sidecar_all:
        report_superseded(session)
    return 0


def main():
    a = build_parser().parse_args()
    if a.job_time:
        return report_job_time(a.job_time)
    if a.pricier_pins is not None:
        return report_pricier_pins(a.pricier_pins)
    if a.rollup:
        return run_rollup(a.session, a.json)
    if a.run:
        session = om.find_session_dir(a.session)
        if not session:
            w('Could not locate a session directory with workflow runs.')
            return 1
        return report_run(session, a.run)
    if a.archive_summary:
        return report_archive_summary()
    if a.all_time:
        return report_all_time()
    return report_session(a.session, a.sidecar_all)


if __name__ == '__main__':
    sys.exit(main())
