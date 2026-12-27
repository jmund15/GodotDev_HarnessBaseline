---
disable-model-invocation: true
---

# Ladder board sweep — job brief

Read-only. You compare the battery's results board with the model ladder for the tasks your dispatch names, and report each place the board should change a pin and the ladder does not say so. You edit nothing.

## Inputs
- Ladder: `.claude/reference/model_ladder_evidence.md`: the `±` and `effort` cells, the `cost`, `evidence` and `billing` columns (the plan each row is paid from) and the selection line.
- What a cell states: `.claude/commands/ladder_ingest.md` §What lands on the ladder.
- Tier claims: the file your dispatch names, which lists the rows whose registry `roles` claim each tier.
- Results board: `RESULTS-BOARD.md` in the vault battery folder your dispatch names. Read its "At a glance" table and your tasks' sections only. A section's header says whether the task is certified and names the two reference pins. Its table has one row per pin with counted runs, with columns `pin`, `runs`, `average`, `spread`, `from strongest`, `vs strongest`, `from cheap`, `vs cheap`, `price a run`, `steps lacked`. `from …` is the distance to a reference with its range, and `vs …` is the word on it. An uncertified task prints no `vs` column.
- Pin against pin: `python3 "<bench_root>"/.claude/scripts/benchmark_campaign/bench.py ladder-dominance --task <task>`, with `<bench_root>` from the `root:` line of `python3 .claude/tools/adaptation.py plugin bench`. Under each pin, every indented line is a pin that costs no more, read against it: the distance and range, the word, the price, `same plan` or `other plan`, and the rated dispatches. Save the output to a scratch file so a claim can quote it.
- Work shape per task: the **Archetype** line in `TASKS.md` beside the board.
- Real use: the `metrics_report.py --archive-summary` output file your dispatch names (rated dispatches by shape family and model), each row's `evidence` tags, and the `pub` evidence file `ladder_ingest.md` §What lands names.

## What counts as a gap
A board result is a lead, never a cell change by itself: the ladder rests on use and `pub` as well as `bench`, and §What lands decides between them. For every gap, report what the rated dispatches and `pub` evidence show for that row on that shape, or that none exist; a gap that use or `pub` contradicts is reported as that disagreement, never as cell text.

A task whose section says `not certified, so no word and no verdict` yields no gap from the board, a thin one included, because nothing has shown its figures hold. Gaps 7 and 8 read the ladder alone, so check them for that task too.

Decide each comparison by its range and its word. The word says what may be claimed, the range says how loose that claim is, and you never make a word out of an average or a distance. The word is about the pin in the table row, or on the indented line, against the pin it is read against:
- `ahead` or `behind`: it scores above or below.
- `not told apart`: the runs show neither a lead nor a match.
- `close enough`: it reaches the share of the strong-to-weak distance that the task asks for. It prints beside a word, `behind` included, only against the strongest reference or against the same model's `high`. `not shown close enough` is no match.
- `not measured: <why>` or `no word: <group> task`: there is no reading.

For each task, and each ladder family with a pin in its table, compared against every row claiming that shape's tier:
1. **Cheapest reliable pick missing:** the row is the cheapest (`cost`) of the rows paid from its plan that read `close enough` against the strongest reference (that reference's own row counts as one), and its cell does not say it is the cheapest reliable pick for the shape. `cost` compares rows within one plan only; prices on different plans are different currencies.
2. **Strongest pick missing:** every pairing with the tier's other rows shows the row `ahead` (its own line reads `ahead`, or the other row's line against it reads `behind`), and its cell does not say so.
3. **Failure missing:** the row reads `behind` and `not shown close enough` against the strongest reference, or fails a FLOOR item, where a pin could land, and its cell does not warn.
4. **Contradiction:** a cell claims something an `ahead`, `behind` or `close enough` refutes.
5. **Effort mismatch:** an effort cheaper than the one the `effort` cell names reads `close enough` to the row's `high`, or a dearer one reads `ahead` of the named one. An effort the board never ran is unmeasured, not a mismatch.
6. **Effort without merit:** an effort level or shape the removal rule in §What lands would propose removing. Report the `ladder-dominance "<model>·<effort>"` listing as a proposal, never an edit.
7. **Claimed shape uncovered:** a tier the row's registry rows claim has a shape the row's cells give no routing verdict (`ladder_ingest.md` §What lands), or a seat clause states no case where an orchestrator adds the row.
8. **Cell breaks a cell rule:** an effort level in a `±` cell, an absolute in an `effort` cell, a shape term the ladder does not define, or a claim about the model or effort in general that rests on one task, one effort or runs whose spreads overlap.

Report as thin, never as a numbered gap, a lead the words do not carry (`not told apart`, `not measured`, `no word`), and a word its printed range disagrees with: the range takes in every run, the word only the first ones (`read at N`). A pin is evidence only when the table holds it with no `†`, which marks a model version no longer current; a run listed under History counts for nothing. A board model name maps to the ladder row of its family (`model_registry.py` `family`); context or compaction variants are configurations of a row, not new rows.

## Return
1. A ```claims fence, one JSON object per line: `{"claim": "<the gap as a fact>", "evidence": [<items>]}`, each item `{"file": "<path>", "quote": "<verbatim text>"}`. Quote the board or `ladder-dominance` line that shows the result, its word included, and the ladder cell as it stands.
2. A table: `| # | ladder row | shape (task) | kind (the numbered gap above, or thin) | use and pub evidence | what the cell should say, in ladder voice |`, one line per claim in fence order.
3. A coverage line per task: the ladder families you checked, or `not certified`.
