---
decision: it changes how harness proofs run for changed paths, or reads their result
reach:
  - path: .claude/scripts/harness_tests.py
---

# Running the bound proofs

`--for <paths>` and `--proofs-for <paths>` run those paths' bound proofs under pytest, in the runner's environment; `--range A..B` runs the proofs bound to the paths a range changes. A base copy (a path whose `baseline.lock.json` row is `tracked`) picks only the project's own proofs there, since the base proved the rest, unless `adaptation.json` `proof_skip_base_copies` is false, as in the project that authors the base. Exit 0 is green, 1 a red, 2 a pass that reached no verdict, which is missing coverage, never green; `--proofs-for` exits 1 and `--range` 0 when no proof is bound. Each red path also prints `harness_tests: red <path>: blocked by <proofs>`, which `/sync_baseline` pull reads. Before merging a returned change, the dispatcher runs `--proofs-for` over its changed paths (the gate cadence's `reach` row): the writer's direct runs keep its own environment and cover only the proofs it edited. Use the edited unit's proof file directly for RED-first work. While fixing one case of a `run_cases` or `run_sharded` proof, run that case alone (`HARNESS_CASES_ONLY=<name part> python3 .claude/tests/<proof>`), then the whole file before the commit.
