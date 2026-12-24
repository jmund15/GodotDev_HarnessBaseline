---
disable-model-invocation: true
---

# `/worklog` — SWEEP

Read this file during `/session_end` Phase 6. Each pass runs the named operation's own recipe: `worklog_complete.md`, `worklog_promote_unblock.md`.

## Operation: SWEEP

Two passes. No pass adds an item: an item is made only when the work is deferred, for a `worklog_reference` §Do-now gate reason.

**Completion-sweep:** read Active and Ledger (at `/session_end`, take only the items the session's changes touched), then inspect commits back to each item's named Source or last decision when deciding whether it shipped or became stale; record the checked interval. Compare with `git status --short` and the session's tool calls. Where a signal in `worklog_reference` §Completion Detection signals holds, run COMPLETE now and name the item and its ref in the report. For an item you only infer is resolved, or one that became stale, propose `Mark complete: <title> (<commit-ref>)?`. On `y`, run COMPLETE.

**Promotion-sweep (Future Scope ripening):** read `## Future Scope`. For each `FSLINE`, search from its recorded `added YYYY-MM-DD` creation stamp unless a later verified prerequisite assessment records complete coverage since then. Use session start only when that interval covers the relevant event; record the searched range. If no creation stamp exists, report that the item has no verified search start. On specific evidence that a prerequisite cleared, propose `Promote from Future Scope: <title> — <matched evidence>?`. On `y`, run PROMOTE. On `n` / `n, still parked`, skip silently.

Require a specific identifier or independent context that genuinely links an item to a change; skip generic words. Surface all supported proposals in a scannable batch. If the user stops, record the remainder as unaddressed; never treat an unshown item as assessed.
