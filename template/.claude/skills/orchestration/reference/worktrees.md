---
decision: Runtime-test lanes that run together, a job in another checkout, and retiring a worktree
reach:
  - artifact: runtime-concurrent
  - artifact: workdir
---
# Worktrees and runtime-test lanes

Injected when a jobs file runs two or more runtime-test jobs or sets a `workdir`. Read before dispatching a job whose runs take machine slots while other slot work runs, before a job runs in another checkout (`isolation: "worktree"` or a sidecar `workdir`), or before retiring a worktree (`orchestration` §2 and §7 point here).

## Runtime-slot rule

Local work admission across these lanes follows `reference/rules/harness_machine_slots.md`.

A job other than a `gate` job cannot wait out a pool another run holds, even its dispatcher's own whole-machine run. Its take waits one bounded call, then exits 2 naming the run it owes (`reference/rules/harness_machine_slots.md`). No wake reaches a sidecar or Workflow job to retry it (`guards/common.md`). While such a run holds the pool, dispatch a slot-bound job only for the work it can finish without a slot, or hold it until the pool frees.

Concurrent runtime-test lanes never exceed the runtime slot count their test harness reports. Read that harness's reported count or configured default before dispatch, not another checkout's capacity. Serialize excess lanes, or bar runtime tests for the chain dispatch through `sharedSingleFlight`; queued lanes spend wall time without running tests.

## Worktree caveat

`isolation: "worktree"` is for write-parallel work only; it costs setup time and disk per agent, and its submodule must be initialized before builds. For a sidecar job, the parent creates the worktree and names it as the job's `workdir`: `dispatch_result.py consume` runs the job's checks and reads its changed paths there, so a job briefed to create its own worktree reads `CHECK FAIL` and `CHANGED unchanged`. Main owns broad verification; worktree-lane verification follows the runtime-slot rule above, and jobs sharing one checkout serialize their runs on its lock.

A job reads its harness rules (`.claude/`) from the checkout it runs in, so cut its branch from main, or bring main's `.claude/` onto the branch it is cut from before launch (merge main, or check out main's `.claude/` there when the app code would conflict); a branch whose `.claude/` lags main's hands the job rules main has replaced. Only a run that measures old text (a probe arm) starts from an older base on purpose.

A lane branch merges back through a commit that builds: `githooks/pre-merge-commit` (and `pre-commit` while `MERGE_HEAD` exists) builds a merge that changes gated code or moves its submodule pointer and refuses its commit on a compile error, since branches that each compile can merge into a tree that does not. A checkout with a live editor or playtest, or a submodule checkout behind the moved pointer, is refused with its repair instead of built; `--no-verify` bypasses.

Follow `CLAUDE.core.md` §Shell Discipline for worktree ownership, removal and branch-deletion authority. Verify the resolved full path with the session's worktree-ownership helper (`session_created_worktree`). Before retiring the target, commit the files later steps need and push or land the commits. A `.bundle` of unpushed commits, saved under the project's `.claude/scratch` with the target's directory name in its file name, stands in for the push. A tar or patch stands in for uncommitted files only in a nested repository, and a tar alone in a submodule whose admin directory is gone, never in the worktree itself (`_delete_rule.py`). The deny names the step for each loss. A worktree the session created may go with its ignored files.

For a project with a lane retirement tool, follow its project procedure in `environment_bootstrap`. Otherwise, fetch the submodule remotes before recursive retirement. Leave any unpublished submodule commit checked out so the removal check can still see it. Run `rm -rf .claude/worktrees/<name>` alone, then `git worktree prune`; `python3 .claude/hooks/_delete_rule.py [--created] .claude/worktrees/<name>` prints the guard's verdict and every reason first. `/worktree_prune` classifies other sessions' worktrees and removes none. Name throwaway branches `scratch/<name>`. Delete them with `git branch -D` when their use ends.
