---
decision: it changes a proof's cost, time bound, quarantine or recorded growth
reach:
  - path: .claude/tests/**
  - path: .claude/scripts/_proof_runner/**
  - path: .claude/tools/gate_growth.py
---

# Proof cost, time bounds and quarantine

A close ends with a `close growth:` line naming each proof that stays above its own earlier recorded time range, load divided out (one slow run is load or chance, and names nothing), and a `close reuse:` line counting its reruns by cause. A grown proof the changed work owns is that work's defect: bring it back into its range before the line of work closes. Every other open entry (`python3 .claude/tools/gate_growth.py` lists them) is surfaced work under the worklog's do-now gate. That line sees lasting drift after the land and never what one change added: a new proof has no range, and a changed one is named only after two later passes top a range deep enough that chance cannot name it. A change's own cost is measured at the change, in processes per proof (`reference/mechanism_litmus.md` L3).

**A slow suite is fixed in its tests.** Its run time measures how many tests it runs and what each costs, so read the per-test timings and name the cause they show. An owner's time bound on a suite is recorded with that reason, never as a bare number, because a number can be met by tuning the runner while the cause stays, or by cutting a case that earns its run. The usual causes are:

- **Too many tests.** Cut a case whose subject is gone or that `reference/mechanism_litmus.md` does not admit,
  because every run pays for it and no decision depends on it.
- **Repeated tests.** Cut a case a cheaper one already catches (L3), because the second run of one decision buys nothing.
- **Heavy tests.** Make the case cheaper, in process where the decision allows, because spawning and building can cost
  far more than the decision they check.
- **Run too often.** A valuable heavy case that needs no verdict on every run moves to a scheduled run, because
  its value does not grow with the number of runs.

More parallel lanes speed a suite and fix none of these.

**A fixture copies only what its test reads**, never a tree that can hold worktrees, scratch or caches. Such a tree
grows as the machine is used, so the copy's time and disk grow with no change to the test, and can fill the disk.

**A test runs under one flat time limit, and a flaky one is quarantined, never retried.** The limit is `DEFAULT_TIMEOUT` in `scripts/_proof_runner/attempt.py` (3600 s), the same for every test, in the runner and the main check alike, and it exists only to end a test that never finishes. Nothing computes it: no recorded pass, per-test cap, shard or run load sets or stretches it, because each such bound ended tests that were only slow. It was set above the slowest pass seen then (1670 s, a main check's) and under the main check's close step cap (120 minutes), so a hang ends and names its test before the step is cut. A test that outruns it is a red that names the test and reads as a timeout, and its alone retry runs at the same limit. Never raise it or pin one test's limit to fit a slow test: a slow test is fixed in its tests (above), and the close's growth line reports it. The recorded durations only order the start, longest first, and feed that line. A test seen flaky is a `proof_quarantine` entry (file name: its cause): it runs as `xfail(strict=False)`, still reports, and the main check prints each entry with its cause and result. The quarantine list is what a retry phase would have hidden. A red the runner observed on a machine with no room (CPU at or above 90% across the attempt, `machine_slots.Room`) is not yet a verdict on the test: its alone retry waits for the machine to quiet, and a test that fails again while crowded is `contended` (exit 2), neither a pass nor a FAIL. Its attempt lines say whether each timed out. A repeated timeout can be a hang as well as load, and a hung test's leftover processes can be the load that keeps it crowded, so look for processes it left running before waiting for a quiet machine. A test that fails with room is FAIL. A row of any proof table (`proof_shards`, `proof_heavy`, `proof_excluded`, `proof_bindings`) for a proof or file the baseline ships belongs in the `adaptation.<layer>.defaults.json` of the higher layer of the pair, because `adaptation.json` never ships and a consumer would run the proof without the row.

A gate phase that runs units one at a time (a retry, a rerun, a bisect step) prints a line as each starts, and a wrapper that filters a gate's output passes those lines: a silent phase reads as a hang, and its time reaches nobody.
