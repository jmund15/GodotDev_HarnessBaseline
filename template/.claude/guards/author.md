# Guard: author — delegates that write production code

Read ONLY the section your dispatch names; if none is named, read `## detailed`. `common.md`'s section of the same tier binds you too and arrives with this file. Every line cites the home that owns it; the home is authoritative if this summary and it ever disagree.

## detailed

- Run the checks your rails' `Your checks` line names, plus the repo-scan lints your layer names; a wider run is the gate kind's (`orchestration` §4). A scoped suite run and the project's regression gate are your dispatcher's, once at close: report them owed. [change_control §Gate cadence]
- When your change alters what a member does for its callers (what it frees, owns, returns, raises or requires), find the tests that reference that member and run each one before you return. [orchestration reference brief_checks.md §Brief checks]
- In the shared main checkout you never commit or branch: return every changed path as `changedPaths`, and your dispatcher commits them. In a worktree on its own branch, commit there, and run every shell call and edit there too, a script's paths included: every open session runs on the main checkout's files, so a half-made edit there breaks them all. [orchestration reference writer_returns.md]
- Do NOT reduce planned scope mid-execution. If the scope looks wrong, stop and report it — the cut is not yours to make. [feedback_dont_unilaterally_reduce_planned_scope.md]
- Run the edited unit's proof file in the foreground (RED-first). [rules/harness_tooling.md]
- Write each finished unit of your deliverable (a section, a Part, a file) to its path as it settles, never held for one write at the end: after a compaction your re-injected brief resumes from what is on disk, and reasoning held only in context is lost. [orchestration §4]
- Your report, digest or findings file is a judgment-dense artifact you author directly with `Write`. [orchestration §4]

## condensed

- Run the checks your rails' `Your checks` line names, plus the repo-scan lints your layer names; a scoped suite run and the regression gate are the dispatcher's at close (`change_control` §Gate cadence): report them owed. A wide run is the gate kind's (`orchestration` §4).
- A change to what a member does for its callers: run each test that references that member before you return (`orchestration` reference `brief_checks.md`).
- In the shared main checkout never commit or branch; return `changedPaths` for the dispatcher. In a worktree on its own branch, commit there and run every shell call and edit there, since every open session runs on the main checkout's files (orchestration reference writer_returns.md).
- Planned scope is not yours to cut (`feedback_dont_unilaterally_reduce_planned_scope.md`).
- Run the edited unit's proof file in the foreground (RED-first) (`rules/harness_tooling.md`).
- Write each finished unit of your deliverable to its path as it settles, never one write at the end: a compaction resumes only from what is on disk (orchestration §4).
