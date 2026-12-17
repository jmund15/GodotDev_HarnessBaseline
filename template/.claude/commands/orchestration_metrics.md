---
description: Rate this session's dispatches and archive them, to measure what each effort pin cost; reports are `metrics_report.py`
---

Measures *what each effort pin cost*, from what the runs recorded. `orchestration_metrics.py` records ratings and archives; `metrics_report.py` reads and never writes the archive ([`reference/metrics_reports.md`](reference/metrics_reports.md) holds every report form and how to read it).

## Arguments

| Form | Behavior |
|------|----------|
| (none) or `archive` | Collect → rate → append to `.claude/orchestration_metrics.jsonl`. **The default.** |
| `summary` | Run `python3 .claude/tools/metrics_report.py --archive-summary` and stop. Skips collection. |
| anything else | Unrecognized — name the ignored argument and run the default. Never silently skip the archive. |

Archiving is the point — an unarchived run is measured and then thrown away, and the aggregate is the only surface that can justify a ladder edit. **Invoking the command IS the decision to archive**; do not ask for confirmation before appending.

## No-op gate

If the collector prints `No Workflow runs found`, stop and say so. A session that dispatched no workflows has nothing to measure — do not synthesize estimates from the `Agent` tool (it records no per-agent usage). Sidecar-only sessions are still measurable: labeled ledger rows report even with zero Workflow runs.

## Stop-gate — only real-world work enters the archive

This store calibrates pins against work done on the project's live tasks. A **benchmark run** executes predefined, static tasks: a battery or pilot on fixture tasks, a benchmark cell, a calibration probe, or a judge scoring those arms. It never enters the archive, even when its output was useful. Mark each such run `--ignore-run <runId> --reason "<benchmark name>"` before archiving its session; its evidence belongs in `Claude/Meta/Model Effort Calibration Baseline.md`. The collector already drops benchmark-instrument workflows (`MEASUREMENT_WORKFLOWS`) and names them. A proof or probe run (a `/codify` gate replay or text probe) is a benchmark run too: it declares `args.probe: true` at launch, beside `args.measurement` when it pins off-tier, and the collector drops it the same way and prints its spend.

An **A/B run on a live task** is real work: the same active project task, run with different pins or guidance per arm. It archives with each arm's actual outcome.

Classify by the run's declared purpose (the workflow description, the jobs' shapes and prompt paths), not by provider count or by an `arm`/`A-B` label alone. A `currencyReason` does not classify anything: the provider guard reads only a verified `owner:` citation out of one, so a class word there is not evidence of what the run was.

Nothing else halts. The script's own refusals (already-archived run, unresolved `?` pin) are agent-resolvable and are reported, not escalated.

## Incremental rating — rate on consumption, not at session end

**Per-agent cost survives compaction; the verdict does not.** The usage data lives in the session
dir on disk, but rating asks whether an output was *accepted, reworked, or discarded* — context
compaction destroys. A long session is both the likeliest to compact and the heaviest dispatcher, so
deferring all rating to session end loses exactly the largest runs to `unrated`, which Effort
Calibration cannot consume.

**The rule:** rate at consumption, when you accept a dispatch's result, send it back or throw it away.
Consume what a watcher wake delivered (`reference/sidecar_dispatch.md` step 6 lists it; its closing `UNRATED` line names the session's unrated labels), then write all its verdicts in one `--rate-batch` call per wake. A lone result may use
`--rate`. The outcome rates the task's result, never the process exit. The tool resolves the label to its exact `run_id:label` key and takes model, tokens
and cost from the records at archive time; optional `--shape right|over|under` records a separate judgment (`over`: a narrower width or cheaper model sufficed; `under`: the result needed more width or a stronger model), while an omitted shape and `--accept-rest` leave it unjudged:

```bash
python3 .claude/tools/orchestration_metrics.py --rate <label|run_id:label> <clean|defects|rework|discarded> [--note "<D13>"] [--effort <pin>] [--shape <right|over|under>] [--effort-fit <under|over>] [--effort-fit-note "<clause>"]
```

| Outcome | Means (what happened — objective) |
|---------|-----------------------------------|
| `clean` | Output accepted as-is; review found no defects. A null measurement — says nothing about whether a lower pin would have sufficed. |
| `defects` | Review caught defects; corrected without a re-dispatch. |
| `rework` | Sent back or re-done; a differently-sized pin plausibly avoided it. |
| `discarded` | Output reversed, discarded, or superseded — the pin is irrelevant to the loss. |

`discarded` is the highest-signal outcome: it usually indicts the *spec*, not the tier (an open decision pushed into an agent instead of settled first). Outcomes, not effort verdicts: "was the effort right?" is a counterfactual no participant can observe, while whether the output was accepted, corrected, reworked or thrown away is observable. Legacy verdict words map through: `right-sized`→`clean`, `overshoot`→`clean`, `undershoot`→`rework`, `wasted`→`discarded`.

Set `--effort-fit` when a consumed result shows an effort miss: `under` when it missed something more effort would plausibly have caught, `over` when the work was simple enough that a lower effort would have done. Leave it off otherwise: a "the effort was right" verdict certifies only that nothing visibly went wrong. `--shape` judges width and model; `--effort-fit` judges the effort alone.

- A non-`clean` outcome needs `--note`; name the task-record decision instead of restating it.
- A record with no effort pin needs `--effort`. A collector that cannot resolve a pin reports `?`; a Workflow script resolves its own with `log('PINS ' + JSON.stringify(Object.fromEntries(JOBS.map(j => [j.label, j.effort]))))`.
- `--probe` marks a deliberate downgrade comparison (a candidate test, `reference/metrics_reports.md` *Over-pin candidates*).
- `--measurement` marks a comparison arm (native arms declaring `args.measurement` are marked automatically); a measurement row on a tier its model does not claim in registry `roles` stays out of the model x tier readout and is counted as `off-role measurement`.
- An ambiguous bare label is refused with the exact keys to use. A label that names no pending dispatch is refused with the pending keys and record paths that contain it, and the count of the rest.
- A run that ended with an empty record (stopped through `reap.py`, a killed launcher) is pending with no model, effort, tokens or cost.
- Several results at once: `--rate-batch <file|->` takes a JSON list of `{label, outcome, note?, effort?, tier?, shape?, effort_fit?, effort_fit_note?, mandates?, probe?, measurement?}`. Each entry follows `--rate`, and a refused entry is printed while the others are written.

A review-panel seat adds `--tier <role tier> --mandates '<json>'`, one call per seat. The role tier is one of orchestrator, architect, executor, fanout or scout (`validation` folds onto `fanout`):

```bash
--mandates '{"plc-memory-alignment": {"unique": 0, "duplicate": 1}, "plc-evidence-grounding": {"outcome": "findings", "unique": 3, "duplicate": 0, "invalid": 1}}'
```

A mandate's `outcome` is `findings`, `clean` or `not-reached`. Leave it out and the tool reads it from the seat's review-ledger row (joined by seat, and for a sidecar seat by the launching session); it refuses and names the token when the ledger has no row for the mandate or records `incomplete`, `failed` or `blocked`, because whether such a seat reached its mandate is your reading of its findings. `unique`, `duplicate`, `invalid` and `fabricated` are your counts: an omitted one is zero, so write `invalid` and `fabricated` only above zero. A review seat's `clean` or `defects` measures precision, never recall: the tool computes it from the counts (`defects` on any fabricated finding or more than a quarter invalid), and recall between pins comes from `/pin_ab`. The quarter's basis: in the four-run plan-review pin A/B, qualified seats ran about one in nine to one in six findings invalid and supplementary seats about one in three; a quarter separates them. The archive keeps `tier` and `mandates`, and the panel-yield line in every report reads them.

**Phase close** (any drive's close step, compaction, `/session_end`): run `--pending`, `--rate` each result that was not accepted as-is, then `--accept-rest`. `--accept-rest` is your assertion that every remaining completed dispatch was consumed and accepted as-is, so it writes `clean` for those. It skips unfinished or failed agents, missing effort pins and review-panel seats (Merge, Verify and Fold phases are not review-panel seats), plus any `lens-a+lens-b` label, names each skip, and prints each seat's `--rate <run:label> <outcome> --mandates '<json>'` line. Sidecar dispatches are rated only with `--rate` or `--rate-batch`, and `--accept-rest` names each one it leaves. Completed, effort-pinned Verify and Fold jobs without a merged-seat label are eligible for automatic `clean` rating. A dispatch you have not consumed stays pending; consume it or leave it unrated. The compaction hook prints a `[rating-debt]` line when debt exists. Then `--ignore-run` each benchmark run (the Stop-gate), then `--archive`, because an archived run can no longer be ignored.

**Sampling.** Only seats a Workflow lens engine ran sample: `explore-fanout` seats and the archived `review-fanout` rows of the retired review engine. A review panel's sidecar seat (`prepare`'s default) is never sampled out, so it owes its rating. A lens group (label without its trailing number, model, effort) is saturated when the archive holds `SATURATION_N` rated rows for it, the last `SATURATION_RECENT` are `clean`, and none carries `mandates` (`tools/orchestration_metrics.py` owns both constants). One non-clean kept sample unsaturates the group. `--pending` lists only the stable crc32 pick of a saturated group's dispatches, one in `SAMPLE_EVERY`, and counts the rest as sampled out. Sampled-out dispatches need no rating and archive as `unrated` with `sampled_out: true`; a rating you do give still wins.

`.claude/orchestration_verdicts.json` holds ratings not yet archived, keyed `run_id:label`: `outcome`, `[outcome, effort]`, `[outcome, effort, "probe"]` or `{outcome, effort, note, tier, mandates, shape, effort_fit, probe, measurement}`. The tool writes it; `--archive` merges each key into its row and prunes the keys it consumed, plus any key whose row an earlier archive already holds. A key whose session never archived stays, because that session may archive later. A dict verdict's `tier` must be a role tier: any other value (a legacy panel width such as `Standard`) is refused with a `REJECTED unknown tier` line and never written to the row. When the file passes `PENDING_WARN_KEYS`, `--pending` prints a bounded preview of resolvable other-session owners and archive commands, with unresolved and sidecar keys aggregated.

## Archive

```bash
python3 .claude/tools/orchestration_metrics.py --archive
```

It joins `<session>/workflows/<runId>.json` against the per-agent transcripts and the session's sidecar records, merges the pending ratings, and appends the rows. It prints a receipt: the model-mismatch and input-diagnostic lines, each `REJECTED` rating, any refusal, and the archived or already-archived line. The per-effort roll-up is `metrics_report.py --session <id>`. Outcomes merge before the rows archive, so what is written is what the rating said. Three refusals, all non-fatal to the flow — resolve and re-run:

| Script says | Meaning | Fix |
|---|---|---|
| `REJECTED unknown outcome` | Typo'd outcome string | Use one of the four above (legacy verdict words map through) |
| `Already archived … nothing appended` | This run is in the store | Nothing to do — the guard exists because duplicates silently inflate the archive summary |
| `REFUSED: N agent(s) have no resolved effort pin` | Would write records the per-effort roll-up can't use | `--rate … --effort <pin>`, or `--verdicts <file>` with `[outcome, effort]` pairs; `--allow-unresolved-effort` overrides |

Unlisted labels archive as `unrated`. A batch from another tool is `{"<label>": "<outcome>"}`, or `{"<label>": ["<outcome>", "<effort>"]}` for unresolved pins, passed as `--verdicts <file>.json`.
