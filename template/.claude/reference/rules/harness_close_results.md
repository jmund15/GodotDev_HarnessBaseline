---
decision: it changes how a harness close or a `--for` run proves a push, or reads a close result
reach:
  - path: .claude/scripts/harness_tests.py
---

# Reading a close result and running `--for`

A failure whose marked lines also appear at the upstream base, or at the default branch's merge-base when a sync merged in commits that base lacks, is pre-existing: printed and logged
to `harness_known_red.jsonl`, not new. An untracked, never-committed proof runs its working copy
against the base's inputs. Its red prints `UNCOMMITTED PROOF RED <proof> (not in this push)` and blocks neither push nor stamp: its own commit's close proves it. A red that passes in the shared checkout is rerun at committed HEAD with its dirty, untracked or ignored inputs planted. If planting makes it pass, the close names those inputs and still blocks push: commit an input that belongs to the change, and make the proof plant any input it reads from scratch or another session's work. A timeout or output without a
failure-marked line never excuses a red. A close started while this session's author or fold dispatch writes in its checkout waits for it and names it. An author whose `writeSet` is wholly gitignored cannot change the commits close proves, so close never waits for it. Close then proves the committed HEAD of that moment once: a later commit never restarts it, and a newer `--close` supersedes it at once, waiting or running, so a commit never needs the close stopped. Before dispatching a fix for reds, run `--close --now`, which skips that wait, so each red arrives classified (pre-existing, or its FIRST RED commit and owner); map the new ones to fix jobs by cause and write set (`orchestration` §2).

`--for <paths>` and `--proofs-for <paths>` run those paths' bound proofs in the runner's environment. Before merging
a returned change, the dispatcher runs `--proofs-for` over its changed paths (the gate cadence's `reach` row): the
writer's direct runs keep its own environment and cover only the proofs it edited. Neither run satisfies push. `--for` excuses a red that also fails at HEAD while a given path or its proof differs from HEAD;
after the change is committed (a worktree branch, a delegate's slice), pass `--base <the revision
before the change>`, or no red is excused. Use the edited unit's proof file directly for RED-first work. While fixing one case of a `run_cases` proof, run that case alone (`HARNESS_CASES_ONLY=<name part> python3 .claude/tests/<proof>`), then the whole file before the commit.
Passes are reused while reached inputs are unchanged, whichever checkout of the repository recorded them. `--for` and `--proofs-for` reuse them too, so a before/after timing runs with `HARNESS_NO_PASS_CACHE=1`, or the second run measures a reused pass. `--all` runs every proof on demand;
`/sync_baseline` publish sets `HARNESS_REUSE_PASSES=1` for its full battery, so it reuses recorded passes.
