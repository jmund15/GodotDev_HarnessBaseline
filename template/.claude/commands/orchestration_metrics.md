---
description: Archive this session's dispatches, to measure what each effort pin cost, and mark the ones that went wrong; reports are `metrics_report.py`
---

Measures *what each effort pin cost*, from what the runs recorded. `orchestration_metrics.py` writes the archive; `metrics_report.py` reads and never writes it ([`reference/metrics_reports.md`](reference/metrics_reports.md) holds every report form and how to read it).

## Arguments

| Form | Behavior |
|------|----------|
| (none) or `archive` | Collect → append to `.claude/orchestration_metrics.jsonl`. **The default.** |
| `summary` | Run `python3 .claude/tools/metrics_report.py --archive-summary` and stop. Skips collection. |
| anything else | Unrecognized — name the ignored argument and run the default. Never silently skip the archive. |

Archiving is the point — an unarchived run is measured and then thrown away, and the aggregate is the only surface that can justify a ladder edit. **Invoking the command IS the decision to archive**; do not ask for confirmation before appending.

## No-op gate

If the collector prints `No Workflow runs found`, stop and say so. A session that dispatched no workflows has nothing to measure — do not synthesize estimates from the `Agent` tool (it records no per-agent usage). Sidecar-only sessions are still measurable: labeled ledger rows report even with zero Workflow runs.

## Stop-gate — only real-world work enters the archive

This store calibrates pins against work done on the project's live tasks. A **benchmark run** executes predefined, static tasks: a battery or pilot on fixture tasks, a benchmark cell, a calibration probe, or a judge scoring those arms. It never enters the archive, even when its output was useful. Mark each such run `--ignore-run <runId> --reason "<benchmark name>"` before archiving its session, and never rate one, because a rating archives its job; its evidence belongs in `Claude/Meta/Benchmark/Model Effort Calibration Baseline.md`. The collector already drops benchmark-instrument workflows (`MEASUREMENT_WORKFLOWS`) and names them. A proof or probe run (a `/codify` gate replay or text probe) is a benchmark run too: it declares `args.probe: true` at launch, beside `args.measurement` when it pins off-tier, and the collector drops it the same way and prints its spend.

An **A/B run on a live task** is real work: the same active project task, run with different pins or guidance per arm. It archives with each arm's actual outcome.

Classify by the run's declared purpose (the workflow description, the jobs' shapes and prompt paths), not by provider count or by an `arm`/`A-B` label alone. A `currencyReason` does not classify anything: the provider guard reads only a verified `owner:` citation out of one, so a class word there is not evidence of what the run was.

Nothing else halts. The script's own refusals (already-archived run, unresolved `?` pin) are agent-resolvable and are reported, not escalated.

## Incremental rating — only what went wrong

Rate a dispatch when its result turns out wrong: corrected, redone or thrown away. A result you accepted needs nothing, because `--archive` writes every completed dispatch nobody rated as `clean`. The outcome rates the task's result, never the process exit.

```bash
python3 .claude/tools/orchestration_metrics.py --rate <label|run_id:label> <defects|rework|discarded> --note "<what went wrong>" [--effort <pin>] [--shape <over|under>]
```

The call writes that job's archive row, cost included, so no later step carries the rating. Rating a job again replaces the judgment.

| Outcome | Means (what happened — objective) |
|---------|-----------------------------------|
| `defects` | Review caught defects; corrected without a re-dispatch. |
| `rework` | Sent back or re-done; a differently-sized pin plausibly avoided it. |
| `discarded` | Output reversed, discarded, or superseded — the pin is irrelevant to the loss. |
| `clean` | Accepted, no remark. Pass it only to carry `--shape`, `--effort` or `--mandates`. |

`discarded` is the highest-signal outcome: it usually indicts the *spec*, not the tier (an open decision pushed into an agent instead of settled first). Outcomes, not effort verdicts: "was the effort right?" is a counterfactual no participant can observe, while whether the output was corrected, reworked or thrown away is observable. Legacy verdict words map through: `right-sized`→`clean`, `overshoot`→`clean`, `undershoot`→`rework`, `wasted`→`discarded`.

- A non-`clean` outcome needs `--note`; name the task-record decision instead of restating it.
- `--shape` judges width and model, when the result shows a miss: `over` (a narrower width or cheaper model sufficed) or `under` (it needed more).
- A record with no effort pin needs `--effort`. A collector that cannot resolve a pin reports `?`; a Workflow script resolves its own with `log('PINS ' + JSON.stringify(Object.fromEntries(JOBS.map(j => [j.label, j.effort]))))`.
- `--probe` marks a deliberate downgrade comparison (a candidate test, `reference/metrics_reports.md` *Over-pin candidates*).
- `--measurement` marks a comparison arm (native arms declaring `args.measurement` are marked automatically); a measurement row on a tier its model does not claim in registry `roles` stays out of the model x tier readout and is counted as `off-role measurement`.
- An ambiguous bare label is refused with the exact keys to use. A label that names no dispatch is refused with the keys and record paths that contain it, and the count of the rest.
- A run that ended with an empty record (stopped through `reap.py`, a killed launcher) has no model, effort, tokens or cost.
- Several results at once: `--rate-batch <file|->` takes a JSON list of `{label, outcome, note?, effort?, tier?, shape?, mandates?, probe?, measurement?}`. Each entry follows `--rate`, and a refused entry is printed while the others are written.

A review-panel seat's findings are counted against it with `--tier <role tier> --mandates '<json>'`, when they were wrong or when a yield measurement is the work. The role tier is one of orchestrator, architect, executor, fanout or scout (`validation` folds onto `fanout`):

```bash
--mandates '{"plc-memory-alignment": {"unique": 0, "duplicate": 1}, "plc-evidence-grounding": {"outcome": "findings", "unique": 3, "duplicate": 0, "invalid": 1}}'
```

A mandate's `outcome` is `findings`, `clean` or `not-reached`. Leave it out and the tool reads it from the seat's review-ledger row (joined by seat, and for a sidecar seat by the launching session); it refuses and names the token when the ledger has no row for the mandate or records `incomplete`, `failed` or `blocked`, because whether such a seat reached its mandate is your reading of its findings. `unique`, `duplicate`, `invalid` and `fabricated` are your counts: an omitted one is zero, so write `invalid` and `fabricated` only above zero. A review seat's `clean` or `defects` measures precision, never recall: the tool computes it from the counts (`defects` on any fabricated finding or more than a quarter invalid), and recall between pins comes from `/pin_ab`. The quarter's basis: in the four-run plan-review pin A/B, qualified seats ran about one in nine to one in six findings invalid and supplementary seats about one in three; a quarter separates them. The archive keeps `tier` and `mandates`, and the panel-yield line in every report reads them.

## Archive

```bash
python3 .claude/tools/orchestration_metrics.py --archive
```

It joins `<session>/workflows/<runId>.json` against the per-agent transcripts and the session's sidecar records and appends every dispatch not yet archived: `clean` when it completed, `unrated` when it did not. Archive your own session only, because `clean` says its results were accepted. `--ignore-run` each benchmark run first (the Stop-gate), because an archived run can no longer be ignored. It prints a receipt: the model-mismatch and input-diagnostic lines, any refusal, and the archived or already-archived line. The per-effort roll-up is `metrics_report.py --session <id>`. Two refusals, both non-fatal to the flow — resolve and re-run:

| Script says | Meaning | Fix |
|---|---|---|
| `Already archived … nothing appended` | This run is in the store | Nothing to do — the guard exists because duplicates silently inflate the archive summary |
| `REFUSED: N agent(s) have no resolved effort pin` | Would write records the per-effort roll-up can't use | `--rate <label> clean --effort <pin>`; `--allow-unresolved-effort` overrides |
