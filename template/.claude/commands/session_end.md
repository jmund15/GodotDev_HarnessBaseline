---
disable-model-invocation: false
description: Close the session with checks, commits and push
---

Start closeout only when every requirement of the goal reads met or blocked by an owner fork (`orchestration` §10), never on plan steps alone: every Skill a phase invokes re-attaches after each later compaction. The close review, not the session, judges each requirement against the owner's words. Each phase runs when the plan lists it. Each phase's command owns its steps; load that command only when reached, through Skill where supported. A command marked `disable-model-invocation` runs by reading its file and following it under this explicit closeout request. Announce the phase and retain its result. Reading instructions or invoking a Skill is not completion. A nonblocking error permits later independent phases; it remains a blocked receipt, not a green precommit check.

## Arguments and choices

No arguments → close this session. `resume` → reuse Phases 2–7's current receipts from an earlier closeout attempt in this session; Phase 1 never reuses a receipt, it reads the review ledger. `--no-<switch>` is the owner switching a phase off (§Phase classes); `--no-audit` drops Phase 1 for this close. Any other text is the owner's note on how to close (for example "light audit"): apply it where a phase leaves a choice, such as the audit's width. A note never switches a phase off.

Resolve every collected choice before Phase 7. Apply your recommendation to a reversible choice. Ask a genuine owner-only fork as a packet through `AskUserQuestion` per `CLAUDE.interactive.md` §Answering and asking the owner (unless `overnight_ask_guard.py --status` reports `armed`, or `/goal` is active: then `/overnight` §Step 2 decide-or-park owns it), then act on the answer. The close report states what was decided and never ends on open questions. Fix in-scope defects rather than asking about reversible repairs.

## Phase classes

Some phases protect what lands and what the next session or the ladder reads, so they have no switch: Phase 0 (digest), Phase 3.6 (dispatch ratings), Phase 5 (regression gate), Phase 6's add-sweep and Phase 7 (commit, push and the state file). Skipping one would land unreviewed or unverified work, or lose what a later reader needs. The owner may switch off the rest: `--no-audit` (Phase 1), `--no-autolearn` (Phase 2), `--no-sync` (4), `--no-roadmap` (5.4 and 5.5), `--no-prune` (5.6) and `--no-worklog-completion` (Phase 6's completion half). Only the owner's words switch a phase off: a session never passes a switch on its own initiative, because a close that drops its own phases is how the audit once stopped running. `--no-audit` lands the session's work unreviewed, so the owner types it for each close it applies to; its receipt reads `skipped` with the owner's quote, and the close report names the scope that went unreviewed.

After Phase 0, run one call: `python3 .claude/tools/session_end_check.py --session <id> --plan`, adding `--no <switch>` for each switch the owner typed and `--quote "<the owner's words that asked>"`. It evaluates every gated predicate, writes `.claude/scratch/session_end/<sid>/plan.json`, records each false-predicate skip and each owner skip (with the owner turn that holds the quote), and prints which phases run. A `true` or `null` predicate runs the phase; null (an input the predicate could not read) never skips. Every other phase runs. It refuses the whole call, recording nothing, for a switch on a phase that always runs (`--no-commit` and the rest), a quote no owner turn holds, or a delegate caller; report a refused switch and its reason in the close report. Every later check, `--resume` included, re-evaluates a false-predicate skip: when the predicate now reads true or null, the receipt shows `stale-skip` and the phase runs.

## Phase 0: Session Digest

Run `python3 .claude/tools/session_digest.py --prompt-tail session_end`. Check the header's session identity; if it names a different session, run `python3 .claude/tools/session_digest.py --list 20`, identify this transcript, and rerun with `--session <exact-session-id>`. The command writes the complete JSON plus a compact evidence index, then prints a bounded digest and, when one exists, the session's active task record (`tools/task_record.py`). Keep both artifacts on disk.

Use the bounded digest to identify requirements. Account for every user requirement: page through the prompt rows with `session_digest.py --digest-file logs/session_digest_<sid8>.json --evidence-page prompts --page <N>`. Each response states the final page, so omitted rows cannot look complete. Fetch any full row with the same command plus `--select <U-id>`; repeat `--select` for a small batch. Record accounted and unresolved counts. Missing scan coverage stays unknown. Never load the complete JSON or index wholesale into model context. Friction rows are Phase 2's: the autolearn analyst dispositions each one.

Run `session_end_check.py --session <id> --resume`. Its observations distinguish access, invocation and receipt status. Resume at the first missing or stale phase only if this session previously started closeout; otherwise run all phases. A stale receipt names the fact that staled it; redo that phase.

Run `python3 .claude/tools/lf_normalize.py`; it skips dirty files.

## Phase 1: Session Audit

The session-audit command is a coding-layer command: where the project does not ship it, record Phase 1 skipped with that reason. Otherwise write the session scope through the [Session File Identification Procedure](agents/session_file_identification.md) Step 1 (`close_predicates.py --scope`); a null scope blocks Phase 1 with its `error`. Write its `files` to `.claude/scratch/session_end/<sid>/scope_files.txt`, one repo-relative path per line, the subject each audit call below passes as `--files-from`. Keep replacements and retired-code parity in that scope. Name the run's rigor, read by `python3 .claude/tools/triage.py rigor --task <task_id>`, in the phase report.

The audit runs whenever the scope holds a change, unless the plan lists it `owner-skip` (then this phase does nothing); an empty file scope needs no review. Its width is your judgment: write it in the phase note, one reason per lens, from what the session changed, how far it reaches, what already verified it and the rigor in force (the session-audit command's Seat Map points to what each lens weighs). Print `python3 .claude/tools/triage.py lookup <the scope's files>` beside it; a width below what the derived reach and oracle call for says why. The owner's note sets the width, and no width drops the audit to no seat while the session changed something. `sa-architecture-sweep` is always on the roster: it is the close review that judges the session against the owner's messages. Add each conditional seat the session-audit command's mandate admission admits. Run `/session_audit --files-from <scope_files.txt> --lens <the keys>`, with the Phase 0 digest's prompt pages named in the audit's shared context so the sweep reads the owner's words.

The audit's §1a reads `review_ledger.py uncovered` for the selected lenses and reviews only uncovered pairs. Consume every lens result and disposition every finding, a finding below the run's bar dispositioned as `below bar: noted` (`orchestration` reference `rigor.md`); an absent or partial lens is missing coverage. Rule `held` ids and failed checks per [`orchestrator_action_protocol.md`](agents/orchestrator_action_protocol.md) Step 1.5 and Step 4. When the audit reviewed more than one unit, run `/session_audit --files-from <scope_files.txt> --lens sa-cross-unit` once after the residue review: the units interact only when seen together. One reviewed unit has nothing to interact with and owes no cross-unit pass.

Record Phase 1, retaining the scope, the sizing and its lookup output, and the applicable ledger and review results.

## Phase 2: Autolearn

Run `/autolearn` with the bounded Phase 0 digest, its index counts, selected decisive rows, and Phase 1 results. Preserve its full procedure. Every friction ID must have a disposition.

## Phase 3.6: Orchestration Metrics

Four commands close the ratings; `/orchestration_metrics` §Incremental rating holds the rating forms and its Stop-gate the benchmark rule.

1. `python3 .claude/tools/orchestration_metrics.py --pending` lists the session's unrated dispatches.
2. `--rate` or one `--rate-batch` call for each result not accepted as-is, then `--accept-rest`.
3. `--ignore-run <runId> --reason "<benchmark name>"` for each benchmark, probe or calibration run of this session. This precedes step 4, because an archived run can no longer be ignored.
4. `python3 .claude/tools/orchestration_metrics.py --archive`, its output saved to `.claude/scratch/session_end/<sid>/orchestration_metrics.txt`. The output is a receipt: refusals, model mismatches, rejected ratings and the archived count. A generated native/sidecar archive is completed; a checked `No Workflow runs found` with no attributable sidecar rows is skipped; synthetic-only rows remain a completed scoped archive; collector refusal, missing transcripts, or errors are blocked. The per-effort roll-up is `python3 .claude/tools/metrics_report.py --session <sid>`.

Session close never guesses from memory.

Keep model provenance, cost units and currencies separate. Do not change ladder pins at session close.

## Phase 4: Sync Subsystems

Gate: the plan's sync-subsystems row; the coding layer's subsystem-registry sync command reads the same tool in its Step 0. Invoke that command where the project ships it. Record errors and proposals; registry drift is non-blocking.

## Phase 5: Regression Gate

Gate: the plan's regression-gate row. Run the check the project's gate cadence names for a drive close (`change_control` §Gate cadence owns the cadence, including the full gate the main check runs after the land); a project whose cadence names none records `[—]`. Red → fix and verify before commit. Capture actual pass/fail counts and the precommit checklist. Meta-only work skips this code gate; harness changes instead require the harness gate at Phase 7a. Do not run the application merely to validate harness prose or Python.

## Phase 5.4: Roadmap Atlas

Gate: the plan's roadmap-atlas row. Run the project's roadmap-atlas generator in its render form, where the project ships one. A project that ships no generator, or a failed render, records the phase blocked with that reason; it never blocks the close, and Phase 5.5 reads the roadmap directly. Its vault files do not belong in the git commit.

## Phase 5.5: Roadmap Drift

Gate: the plan's roadmap-update row. Use the exact plan(s) this session executed, identified in Phase 0. Do not scan every live plan as though this session executed it. No executed roadmap plan → record the scoped skip.

For each executed plan, read its `**Roadmap:**` path and Part identifier, then read that Part in the roadmap. Reconcile shipped scope before proposing a state transition. Parse errors are reported, never silent skips.

Complete Part → run the roadmap-update command, then archive the completed plan by `/harness_prune` §3's archive move. Incomplete Part → retain it. Abandoned/superseded plan → archive it the same way. Age is never completion evidence.

## Phase 5.6: Harness Prune

Gate: the plan's `harness_prune` row, which runs the phase only when the live plans or the scratch entries reach the thresholds `close_predicates.py` `PRUNE_LIVE_PLANS` and `PRUNE_SCRATCH_ENTRIES` set; below them the close skips it and `/harness_prune` runs on demand. Invoke `/harness_prune`. Require its `.claude/scratch/harness_prune_<sid8>.md` artifact with `### Plans`, `### Worktrees`, `### Scratch` and `### Census`. Record `harness_prune` completed only when its Plans, Worktrees, Scratch and Census sections finish; a worktree-prune, scratch or census failure records blocked with the same artifact.

## Phase 6: Worklog Sweep

Run the add-sweep over recorded deferral signals and the completion-sweep against touched items from `/worklog sweep`; the promotion pass (Future Scope ripening) stays on demand through `/worklog promote`. The plan's `halves` shows an owner-skipped completion half, which stays skipped. Vault edits remain outside the git commit.

Then run `worklog_reference` §Do-now gate again over each open item this session added (`session_end_check.py --session <id> --stage final` lists them): finish or dispatch every item the gate does not defer before Phase 7. An item stays open only with the gate reason its Context names, and the close report's what-is-left names that reason.

## Phase 7: Commit and Push

### 7a. Fresh evidence before commit

Run `python3 .claude/tools/adaptation.py run index_prebuild`, so generated files commit current.

Use the regression gate's checklist for code work; for meta-only work, assemble the same applicable audit, scope, ownership and verification items without inventing code-test results.

Run `python3 .claude/tools/session_end_check.py --session <id> --stage precommit`. This excludes the future commit phase. Fix missing or stale evidence before committing.

Commit the session's categories locally. With a land runner (`/commit_push` step 6), go to 7b: a land runs no close
(`reference/rules/harness_land_and_close.md` §Land and main check). Otherwise, when another session is open in this checkout
(`ListAgents`) and the owner's words did not ask for this push, skip 7b's push: leave it, with its close over every
session's commits, to the last session out, and record Phase 7 `skipped`; the close check accepts that skip only
while the unpushed range holds another session's commits. Otherwise start `python3 .claude/scripts/harness_tests.py --close`
in the background and retain its result for 7b. `rules/harness_tooling.md` owns close coverage.

### 7b. Commit and push

Invoke `/commit_push`. `/session_end` is the push authority for the active branch, `main` included.

### 7c. Main check

Run [`reference/session_end_main_check.md`](reference/session_end_main_check.md).

## Receipts and final check

After each phase, record its result in one call: `python3 .claude/tools/session_end_check.py --session <id> --record <stem> --status completed|skipped|blocked --reason "<observed result>" --evidence <result-file>`. A completed receipt names the artifact the phase wrote; `blocked` requires the specific failure. A phase the plan listed to run that then skips in its body records `skipped` with the in-body reason, and a gated phase adds `--predicate .claude/scratch/session_end/<sid>/predicates.json`.

A receipt holds no hashes. Two facts read it stale: friction rows that appeared after `autolearn` recorded, and a file the regression gate covers that changed after the regression-gate receipt recorded. Redo that phase and record it again.

Run the checker with `--stage final` and report every blocked, failed, skipped or stale phase.

## Close report

Open with a recap the owner can read cold on a phone: short plain lines, no wide tables, what the session set out to do, what shipped (commits, and whether they landed) and what is left. Source it from the Phase 0 digest's prompt pages and the commits Phase 1's scope file lists (`close_predicates.py --scope`, which follows the session across compactions and `/clear`), never from context alone or a grep of the session URL: after a compaction, context holds only the recent work, and one URL spans sessions.

Then each goal of the task record and each goal the owner's messages set, with the close review's judgment (met, partial or not met), the proof that shows it and that proof's artifact (a log path, or a command with its output). Where the work is visual, show it: the screenshots or rendered frames the session captured. Then phase status, each owner skip with its quote, each refused switch with its reason, owed reviews and checks. Then only what is wrong in what `session_end_check.py --stage final` prints: an artifact line that reads FAIL or unknown (fix it, since it fails a peer's next run) and each size past its recorded baseline, as a readout and never a failure. An ok artifact line and a zero readout stay out of the report. Last, the open worklog items this session added, which the same command prints (count, then each title with its Context).
