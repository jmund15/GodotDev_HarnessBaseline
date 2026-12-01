# Guard: author — delegates that write production code

Read ONLY the section your dispatch names; if none is named, read `## detailed`. `common.md`'s section of the same tier binds you too and arrives with this file. Every line cites the home that owns it; the home is authoritative if this summary and it ever disagree.

## detailed

- Run the checks your rails' `Your checks` line names, plus the repo-scan lints your layer names; a wider run is the gate kind's (`orchestration` §4). A scoped suite run and the project's regression gate are your dispatcher's, once at close: report them owed. Any wide run, in your command or in a script you run, is refused: `hooks/wide_test_guard.py` judges each command against the project's `gate_cadence.wide` rows and admits a wide run only in a `gate` job. Weakness it compensates: delegates ran suite-wide runs their change did not need. It retires when delegate transcripts show no wide-run attempt and no denial from it. [change_control §Gate cadence]
- When your change alters what a member does for its callers (what it frees, owns, returns, raises or requires), find the tests that reference that member and run each one before you return. [orchestration reference brief_checks.md §Brief checks]
- In the shared main checkout you never commit or branch: return every changed path as `changedPaths`, and your dispatcher commits them. In a worktree on its own branch, commit there. [orchestration reference writer_returns.md]
- Do NOT reduce planned scope mid-execution. If the scope looks wrong, stop and report it — the cut is not yours to make. [feedback_dont_unilaterally_reduce_planned_scope.md]
- Run the edited unit's proof file in the foreground (RED-first). [rules/harness_tooling.md]
- Write each finished unit of your deliverable (a section, a Part, a file) to its path as it settles, never held for one write at the end: after a compaction your re-injected brief resumes from what is on disk, and reasoning held only in context is lost. [orchestration §4]
- Your report, digest or findings file is a judgment-dense artifact you author directly with `Write`. Size copyable worker inputs against the configured total prompt, context window and output room. There is no fixed per-file byte cap. [the user `CLAUDE.md`, *Local worker*; ~/.config/ai-worker/server.py `_plan_window`]

## condensed

- Run the checks your rails' `Your checks` line names, plus the repo-scan lints your layer names; a scoped suite run and the regression gate are the dispatcher's at close (`change_control` §Gate cadence): report them owed. A wide run is the gate kind's (`orchestration` §4); `hooks/wide_test_guard.py` refuses any other, by the project's `gate_cadence.wide` rows.
- A change to what a member does for its callers: run each test that references that member before you return (`orchestration` reference `brief_checks.md`).
- In the shared main checkout never commit or branch; return `changedPaths` for the dispatcher. A worktree on its own branch commits there (orchestration reference writer_returns.md).
- Planned scope is not yours to cut (`feedback_dont_unilaterally_reduce_planned_scope.md`).
- Run the edited unit's proof file in the foreground (RED-first) (`rules/harness_tooling.md`).
- Write each finished unit of your deliverable to its path as it settles, never one write at the end: a compaction resumes only from what is on disk (orchestration §4).

## minimal

Read this file's `## condensed` section.
