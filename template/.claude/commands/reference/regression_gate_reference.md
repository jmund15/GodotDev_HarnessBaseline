---
disable-model-invocation: true
---

# `/regression_gate` — flag rows, status vocabulary and sample output

Read at `/regression_gate` §Invocation when a run needs one of the flags below, and at §Reading the verdict when a line is not in the body's tables. Entrypoint: [`../regression_gate.md`](../regression_gate.md).

## Flags

`-Help` gives each flag's use. What it does not say:

| Flag | Behaviour |
|---|---|
| *(none)* | When an editor is live on this checkout the gate runs in the checkout's twin (`TWIN=`) and copies a green run's baseline files back (`TWIN_WRITEBACK=`). A twin that cannot be synced leaves the editor as a holder. |
| `-RouteOnly` | Takes no lock on an idle checkout. When an editor is live it syncs the twin first (`scripts/TwinCheckout.ps1`), which can wait for a peer's run on the twin's lock and warms a cold twin's import cache. |
| `-NoReuse` | Also refuses the re-check after a wait, and skips the comment-only route. |
| `-Watch` | With usable PID metadata, a dead process without a verdict emits `WATCH_DEAD` and exits 1: rerun the gate. Without it the watch may never end, so inspect OUT, ERR and the PID sidecar before leaving it unattended. |
| `-StaticOnly` | Holds the checkout lease, so it waits behind a running gate. A comment-only change still ends `PASS route=comment-only`. |
| `-RetryOnly` | A green batch is restored only when the tree digest, the gate execution identity and the batch's label and segment list all match; otherwise it runs, and a whole-state mismatch prints `RETRY_ONLY_IGNORED reason=<why>`. Logic and Sanity still run. |

## Growth lines

`gate_trend: <unit> <s>s vs at most <s>s before, over <n> earlier runs (load-normalized)` names a unit above its own recorded range: Sanity, Logic, Render, an Integration batch, or `pool` (the pool stage as a whole). A batch is a repack of units, so it must top its range by the range's width. The history is the newest `gate_run_*.out` files beside the invoking checkout; a failed or cut-short run counts for the units it finished. A grown batch also names the test classes added since the previous recorded run under its units' folders. Nothing prints when nothing grew, and the verdict never changes. A growth line is surfaced work under the worklog's do-now gate. `python3 .claude/tools/gate_trend.py --replay <test_runs dir>` shows what recorded runs would have printed; proof `tests/test_gate_trend.py`.

## New test folder

A new top-level `Tests/<X>/` folder is moved under a folder a gate filter selects, or gated (a filter call in the script + a `suites.X` baseline entry), or given an `adaptation.json` `ungated_test_dirs` entry with written rationale. The static guard `test_suite_gate_coverage_guard.py` (run by `scripts/StaticGuards.ps1`) enforces this mechanically — an ungated suite is one no filter the gate scripts issue selects.

## Status vocabulary

`TREE_CHANGED=1 phase=<phase>` — the tree changed mid-run (a peer's edit, or your own edit under test); results after the change are INVALID, never a regression. `STATUS=LOCKED` (Integration batch status, or the Logic/Sanity wrapper's `STATUS=LOCK_TIMEOUT`) — a suite could not acquire its runtime slot / checkout lock (the wrapper line's `lock=` names which); tiered `LOCKED`, never UNPARSED/INVALID/CONTENTION, and never auto-retried inline since the lock may still be held: the gate ends `BUSY` (exit 7) naming the slot holders. `ROLLBACK_TRIGGER suite=<label> OVERLAP_SIGNATURE=…` — a run that overlapped a peer runtime run hit a trigger kind; act per `testing/reference/running.md` §Runtime slots and parallel dev. `BASELINE action=skipped reason=uncommitted-test-changes` — the ratchet refused a tree carrying uncommitted test changes, possibly a peer's.

## Sample output

```
WAIT site=entry acquired=1 waited=0s abandoned=0   (a busy checkout prints WAIT ... holder=<kind> pid=<n> held=<s> left=<s> lines first)
HELD site=enter acquired=1 waitMs=31 abandoned=0 reaped=0
REAP site=preflight killed=0 scope=orphans-only
PEERS site=preflight crossCheckoutGates=1 action=proceed   (another checkout's gate — this run proceeds; its runtime suites may wait)
ENGINE=OK ver=4.8.0
GUARDS nullstrip=OK tool_cascade=OK script_strip=OK trail_seam=OK gate_coverage=OK dup_double=OK refcount_free=OK
BUILD=OK
DOCS=OK
IMPORT_GATE=PASS
SUITE Sanity      passed=48   failed=0 tier=PASS delta=+0 status=DONE dur=3s
SUITE Logic       passed=8814 failed=0 tier=PASS delta=+0 status=DONE dur=161s
SUITE Integration passed=1839 failed=0 tier=PASS delta=+0 completeness=OK exit=0
BASELINE action=unchanged
VERDICT=PASS
```
