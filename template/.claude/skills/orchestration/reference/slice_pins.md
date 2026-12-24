---
decision: A slice's row and effort pin, the `pick` and `spec` fields that record why, and how many jobs a job set over disjoint units takes
reach:
  - artifact: slice-rows
---
# Per-slice pins

Injected when a jobs file lists rows for a job that is not a review job; applies when pinning a slice's row and effort, to decide whether its test intent is clearly defined or ambiguous (`orchestration` §5 indexes it).

Record that reading on the call itself — `pick` (`cell|room|owner|default`) and `spec` (`tight|judged`; `judged` records that no check scores the job, so no tool computes its effort) on a job — because the reason is gone once the session compacts; both are optional, and a value the enums do not name is refused at launch while an omitted one is recorded as unrecorded rather than guessed.
- **`pick: owner` is the only per-job pass for a pin outside its tier** (a Workflow call that states `args.measurement` skips the tier check for all its jobs). A job recorded `pick: owner` runs the row it names even when that row does not hold the job's tier, and the dispatch line `pick: owner runs <alias> outside the <tier> rows` records it. Owner words in the session never lift a row; outside such a call, a job without `pick: owner` is refused.
- **Clearly defined:** the slice's test intent names a check that fails before the work and passes only when the slice's unknown is resolved correctly: a failing test, a count against a hand-labeled sample (labels read by a person, never produced by the tool being tuned), a diff against a golden file. An unknown that check scores over a bounded set of moves, such as adjusting a lookup table until a labeled-sample test passes, is iteration inside a clearly defined slice. Choices a plan leaves to the executor (names, file layout, timeouts) that its test cases score are clearly defined too. It takes the converged or tight-spec cell, which the routes compute from `spec: tight` (`orchestration` §5 *Effort*).
- The executor can fit a sample it sees: the parent scores a held-out sample it never sees before accepting a tuned table.
- **Ambiguous:** the test intent is `subjective`, or its check is one the seed or a first guess already passes, so the executor must judge its response unscored. Examples: an unknown root cause, runtime behaviour no one could confirm beforehand, tuning with no labeled sample, a search whose target cannot be named, an approach picked against acceptance criteria. It takes the ladder's ambiguous-execution cell; the ladder sets its effort inside that cell's range (`reference/model_ladder_evidence.md` §Role guidance). A fact a read of the current tree settles is not one: the planner settles it (`orchestration` *Settle each question*).
- Owner decisions and undecided seams are never an executor's ambiguity: they halt (halt rules H1, H3).
- A plan's or brief's class label is an input: re-apply this test to each slice's test intent.
- **A job takes the pin of its least-scored slice:** an unscored slice that can gain a check (a hand-labeled sample) gets that step first, and one that cannot becomes its own job.

## Context bound

Size an executor or sweep job over disjoint units to the fewest agents, and split at a natural boundary where one agent's growing context would cost more than another's startup (its first-turn input plus re-reads). A long run's cache reads grow with the square of its length. The bound is a split estimate, never a turn cap; plan drafts and single-author design work are exempt from the split, never from the compaction-point fit (`reference/model_ladder_evidence.md` Compaction). Compare each split with a contained unsplit job on complete-task cost and quality.
