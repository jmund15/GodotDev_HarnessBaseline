---
decision: Runtime-test lanes that run together, a job in another checkout, and retiring a worktree
reach:
  - artifact: workdir
---
# Worktrees and runtime-test lanes

Injected when a jobs file sets a `workdir`. Read before a job runs with `isolation: "worktree"`, or before retiring a worktree (`orchestration` §7 points here).

## Runtime-slot rule

Local work admission across these lanes follows `reference/rules/harness_machine_slots.md`.

A job other than a `gate` job cannot wait out a pool another run holds, even its dispatcher's own whole-machine run. Its take waits one bounded call, then exits 2 naming the run it owes (`reference/rules/harness_machine_slots.md`). No wake reaches a sidecar or Workflow job to retry it (`guards/common.md`). While such a run holds the pool, dispatch a slot-bound job only for the work it can finish without a slot, or hold it until the pool frees.

Concurrent runtime-test lanes never exceed the runtime slot count their test harness reports. Read that harness's reported count or configured default before dispatch, not another checkout's capacity. Serialize excess lanes, or bar runtime tests for the chain dispatch through `sharedSingleFlight`; queued lanes spend wall time without running tests.

## Worktree caveat

`isolation: "worktree"` is for write-parallel work only; it costs setup time and disk per agent, and its submodule must be initialized before builds. For a sidecar job, the parent creates the worktree and names it as the job's `workdir`: `dispatch_result.py consume` runs the job's checks and reads its changed paths there, so a job briefed to create its own worktree reads `CHECK FAIL` and `CHANGED unchanged`. Main owns broad verification; worktree-lane verification follows the runtime-slot rule above, and jobs sharing one checkout serialize their runs on its lock.

A job reads its harness rules (`.claude/`) from the checkout it runs in, so cut its branch from main, or bring main's `.claude/` onto the branch it is cut from before launch (merge main, or check out main's `.claude/` there when the app code would conflict); a branch whose `.claude/` lags main's hands the job rules main has replaced. Only a run that measures old text (a probe arm) starts from an older base on purpose.

A lane branch merges back through a commit that builds: `githooks/pre-merge-commit` (and `pre-commit` while `MERGE_HEAD` exists) builds a merge that changes gated code or moves its submodule pointer and refuses its commit on a compile error, since branches that each compile can merge into a tree that does not. A checkout with a live editor or playtest, or a submodule checkout behind the moved pointer, is refused with its repair instead of built; `--no-verify` bypasses.

`CLAUDE.core.md` §Shell Discipline *Destructive operations* says which worktrees and branches you may delete. Before retiring the target, commit the files later steps need, push or land the commits, and push each submodule's commits first: the floor denies the delete while the checkout holds uncommitted changes, and reads no submodule's unpushed commits.

For a project with a lane retirement tool, follow its project procedure in `environment_bootstrap`. Otherwise, run `rm -rf .claude/worktrees/<name>` alone, then `git worktree prune`. `/worktree_prune` classifies other sessions' worktrees and removes none. Name throwaway branches `scratch/<name>`. Delete them with `git branch -D` when their use ends.
