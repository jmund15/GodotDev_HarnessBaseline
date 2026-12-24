# Phases 5 and 6 — Fix, Verify, Clean Up

Read at Phase 5 of [`../SKILL.md`](../SKILL.md).

**Rule:** Failing test FIRST → single fix → verify.

## Write a failing test FIRST

The floor is CLAUDE.md §Hybrid TDD. Locally, the test must fail because of the hypothesised cause and pass after the fix. No "I'll add the test once it works" — you will adapt the test to the fix.

A correct seam exercises the **real bug pattern as it occurs at the call site**. A seam too shallow — single-caller test when the bug needs multiple callers, Logic unit test that can't replicate the engine-lifecycle chain — gives false confidence.

Even when the domain classifies as Gameplay, if the bug class IS the integration (hot-loop, race, BB-flag-soup), write the seam-level integration test first.

## Picking the right suite

The project's test-classification reference names the suite for each change. A memorialised integration regression requires a seam test.

## An architectural cause goes through the Do-now gate

No correct seam is itself the finding: the architecture is preventing the bug from being locked down. Note it explicitly and route it through `worklog_reference` §Do-now gate; if a gate reason defers it, log it with class `design`. Make the recommendation **after** the fix is in — you know more then. Do **not** invent a new slash command here, and do not repurpose a single-domain audit command or `/session_audit` (post-hoc, wrong shape).

For a "shallow module / leaky abstraction" smell, the **Deletion Test** in `architecture_philosophy` articulates it precisely.

## If a correct seam exists

1. Turn the minimised repro into a failing test at that seam. It must fail for the hypothesised reason only; if it could fail from another cause, narrow it.
2. The same test passes after the fix, re-run on the same tree.
3. Re-run the Phase 1 loop against the original (un-minimised) scenario; the user's bug is gone.

## Single fix per attempt

**Rule:** One change per fix attempt — resist "also clean this up while I'm here." Bundled fixes cannot be bisected on recurrence, and hide which sub-change caused a new regression.

## Verify

- The failing test now passes.
- The original symptom is gone (manual repro or a post-run runtime-log check).
- No error-level log lines in the run output.
- Verify at scope size for a slice; the drive closes with the scope run, and the full gate runs in the main check after the land (`change_control` §Gate cadence). *"Should work now"* is not evidence.

## After one plausibility fix fails

[`../SKILL.md`](../SKILL.md) §Red Flags & Rationalizations owns the stop-and-question-the-design exit. The presumption inverts by who proposed the fix: when the *user* says "do the recommended fix," implement it now rather than defer it (`feedback_recommended_fix_means_implement.md`), still under `../SKILL.md` §The Recurrence Law; when *you* have proposed the fixes, default to stopping and asking.

## Phase 6: clean up

Required before declaring done:

- [ ] **Original repro no longer reproduces**: re-run the Phase 1 loop.
- [ ] **Regression test passes** (or the missing seam is stated in the commit message).
- [ ] **All `[DIAG-...]` instrumentation removed**: `Grep` pattern `\[DIAG-` across source files, delete each line. Restore the Debug switch if you flipped it.
- [ ] **Throwaway fixtures / harnesses deleted** (or moved to a clearly-marked fixtures location with a comment).
- [ ] **The hypothesis that turned out correct is stated in the commit / PR message**, so the next debugger learns.

**Post-mortem to auto-memory (mandatory if non-obvious).** If the correct hypothesis surfaced a non-obvious gotcha that would bite again, save it: memory is the project's durable searched surface, commit messages are not. **Litmus:** *"Would forgetting this cause another debugging session like this one?"* What to save and where it goes: `CLAUDE.core.md` *Memory*; `/codify` owns placement.
