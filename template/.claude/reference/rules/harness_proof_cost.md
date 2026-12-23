---
decision: it changes a proof's cost, time limit or quarantine
reach:
  - path: .claude/tests/**
  - path: .claude/scripts/_proof_runner/**
---

# Proof cost, time limit and quarantine

A change's own cost is measured at the change, in processes per proof (`reference/mechanism_litmus.md` L3; `tools/proof_cost.py`).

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

**A test runs under one time limit, and a flaky one is quarantined, never retried.** Every proof or shard runs under `attempt.DEFAULT_TIMEOUT` (3600 s), which only ends a proof that never finishes; an expiry is a red that names the test. A test seen flaky is a `proof_quarantine` entry (file name: its cause): it runs as `xfail(strict=False)`, still reports, and the main check prints each entry with its cause and result. The quarantine list is what a retry phase would have hidden. A row of any proof table (`proof_shards`, `proof_heavy`, `proof_bindings`) for a proof or file the baseline ships belongs in the `adaptation.<layer>.defaults.json` of the higher layer of the pair, because `adaptation.json` never ships and a consumer would run the proof without the row.

A gate phase that runs units one at a time (a retry, a rerun, a bisect step) prints a line as each starts, and a wrapper that filters a gate's output passes those lines: a silent phase reads as a hang, and its time reaches nobody.
