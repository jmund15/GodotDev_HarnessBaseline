---
decision: it changes the land or the main check, or reads the main check's report
reach:
  - path: .claude/scripts/land_run.ps1
  - path: .claude/scripts/main_check.py
  - path: .claude/tools/gate_cadence.py
  - path: .github/workflows/land.yml
  - path: .github/workflows/main_check*.yml
  - read: main-check-report
---

# Land and main check

## Land and main check

This section applies to a project that declares a main check (`adaptation.json` `main_check`, the workflow that
proves `main` after a push). A project with none runs no land proof and keeps the local close as its only harness
check, as `rules/harness_tooling.md` describes.

- **A land integrates and pushes.** A push to `<land_prefix><sid8>` starts `land.yml`, whose land script runs
  on a GitHub-hosted runner: fetch, the already-on-main exit, a rebase onto a moved `main` (the lock merge driver
  resolves lock rows, any other conflict is a red), the submodule read and a fast-forward push of `main`. A push that
  loses a race fetches, rebases and pushes again. It runs no proof and no C# gate, and `LAND_RESULT=red` names only the
  args, fetch, rebase, submodule or push stage.
- **The main check proves each land's range after the land.** `main_check.yml` runs the project's pytest at the landed tip
  over the range's proofs (`pytest -n` at the width `main_check.close_workers` sets, then the selected `proof_serial`
  proofs alone; no retry, no bisect, so a red row names no culprit commit). `harness_tests.range_selection` picks them:
  the proofs `--proofs-for` binds to the changed paths, every proof with no recorded read when a code module changed,
  and each proof with an open row. It runs `.claude/tests` whole instead when a changed path is a hub (a module the
  controller imports, derived from its import closure, or reached by `RANGE_HUB_SHARE` of the battery through the
  binding or a recorded read), when a changed code
  module binds no proof, when the pass store holds no recorded read, or on a dispatched run, because a selection that
  cannot name a path's readers must widen rather than skip them. The range also owes the gate that `adaptation.json`
  `gate_cadence.main` declares (`tools/gate_cadence.py` owns its shape: exit 0 passes, exit 1 names each failed test as
  a `FAILED_TEST=<id>` line) when it changes a non-harness path; a project that declares none runs the close alone.
- **A nightly full pass proves what no range selects, and the range a replaced land run would have.** `main_check_full.yml`
  (`main_check.py close --full`, then `gate`, then `finalize`) runs `.claude/tests` whole at the tip each night, so a red
  that crosses two ranges surfaces within a day rather than at its land. Because a full pass selects every proof a range
  pass would, a finished nightly moves `checkedTo` by a land's rule, running the range's owed gate first: the nightly
  and a land share one concurrency group, and a land run the nightly replaced from the queue leaves nothing unproved.
  It skips a tip already proved in full, and `--status` names a full pass that is missing, stopped or stale with
  commits past it.
- **A red is a row, never a failed land.** Each red is a row on the `main-check-state` branch (`main_check.py --rows`),
  naming the `range` or `full` pass that found it: it blocks no push, and later checks read it as pre-existing.
  `change_control` §A red on main owns who fixes it.
- **The guard follows.** Where the project declares no `adaptation.json` `main_check`, `dangerous_shell_guard.py`'s
  harness push close denies a harness push whose commits no green close proved; a push to a `land_prefix` branch
  passes. Where a main check is declared, no hook requires a local close, and `approving_gates.py`'s
  `proved-push` still approves only the commit a stored green close proved: a push with no close takes the normal
  permission path, so a skipped proof is never push authority.
