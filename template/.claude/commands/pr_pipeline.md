---
disable-model-invocation: true
allowed-tools: Bash(gh pr list:*), Bash(gh pr view:*), Bash(gh pr diff:*), Bash(gh pr edit:*), Bash(gh pr merge:*), Bash(gh label:*), Bash(git fetch:*), Bash(git worktree:*), Bash(git -C:*), Bash(git add:*), Bash(git commit:*), Bash(git push:*), Bash(git branch:*), Bash(git ls-tree:*), Bash(git diff:*), Bash(git rev-parse:*), Bash(git log:*), Bash(python3 .claude/tools/adaptation.py:*), Bash(python3 .claude/tools/lens_briefs.py:*), Bash(python3 .claude/tools/review_ledger.py:*), Bash(python3 .claude/tools/post_check.py:*), Glob, Grep, Read, Edit, Workflow, Monitor
description: Review, gate and merge a batch of open PRs in conflict-aware order, with the project's own steps from adaptation.json
argument-hint: "[<PR number>...] [--no-review]"
---

# PR Pipeline

Drives open PRs from review to merge in one batch. The loop below is every project's; each project's own steps are the `pr_pipeline` hook points of `adaptation.json`. The session runs the review fan-out itself and owns every per-PR close-out; a project step adds its project's checks and never replaces one of the core's.

## Arguments

- `/pr_pipeline`: every open PR.
- `/pr_pipeline <N>...`: only those PRs.
- `--no-review`: the owner's word that each named PR's head is already reviewed. It applies only to the PR numbers named beside it.

A token other than `--no-review` that is not a positive integer, or a PR number not in `gh pr list --state open`, is dropped with a named warning; nothing guesses a substitute. When none is left, print `accepts: [<PR number>...] [--no-review]` and `example: /pr_pipeline 5 7 8`, then stop. `--no-review` with no PR number waives nothing.

## Project steps

`python3 .claude/tools/adaptation.py get pr_pipeline.<point>` prints a point's entries one per line; an empty point prints nothing and its stage runs without it. Run an entry from the repo root: an entry starting with `/` is a command: run it through Skill, or, when it sets `disable-model-invocation`, read its file under `.claude/commands/` and follow it with the entry's arguments; any other entry is a shell command line. Before running, replace `{pr}` with the PR number, `{head}` with its head SHA, `{base}` with its base branch name and `{worktree}` with the checkout holding its head (Phase 1a resolves it). An entry that exits non-zero or reports a failure is a finding in that PR's row and blocks its merge until fixed or the owner accepts it in words.

| Point | Runs | Per |
|---|---|---|
| `discover` | after Phase 1a lists the PRs | batch |
| `sync` | for each PR before its review, and again on its turn to merge when an earlier merge moved the base | PR |
| `pre_review` | before the PR's lens fan-out | PR |
| `waive` | for each PR named by `--no-review`, in place of its review | PR |
| `post_review` | after the PR's review round file is written | PR |
| `gate` | the project's gate in `{worktree}` | PR |
| `checklist` | the project's READY checks | PR |
| `pre_merge` | before the merge call, for the PR the owner named | PR |
| `post_merge` | after each merge | PR |

---

## Phase 1 — Parallel Review + Conflict Detection

### 1a. Discover PRs

Run `gh pr list --state open --json number,title,headRefName,headRefOid,baseRefName,body,additions,deletions,changedFiles,createdAt`, filter to the arguments, then run each `discover` entry once. An entry's output joins the board as notes, and an output line `order: <A> before <B>` is a merge-order constraint.

An empty set prints `no open PRs selected` and stops: nothing else runs.

Per PR in order, run each `sync` entry. Then re-read `gh pr view <N> --json headRefOid,baseRefName,mergeable` and resolve `{worktree}`: the `git worktree list` entry whose `HEAD` is the PR's head; when none is, run `git fetch origin pull/<N>/head` and `git worktree add --detach .claude/worktrees/pr<N> <headRefOid>`; the worktree is retired with the PR. A PR that stays conflicting is deferred with its reason; a project with no `sync` entry relies on its branches being mergeable already.

### 1b. The review fan-out is flat — the orchestrator runs every lens itself

No subagent can host a review's inner fan-out (`orchestration` §0), so this command materializes every lens as a brief file and launches each PR's lenses through one `lens_briefs.py prepare` call, whose fan-out consolidates, folds and post-checks that PR, plus one `dispatch.js` run for `conflicts`.

[`reference/pr_pipeline_reports.md`](reference/pr_pipeline_reports.md) owns the dashboard, conflict report, changelog and summary formats this command prints.

**Project `pre_review` steps:** per PR, run each `pre_review` entry before its lens fan-out. The step writes `<dir>/project_context_pr<N>.md`, project context each seat must read (a pointer, never the patch), and `<dir>/project_seats_pr<N>.json`, a JSON array of the project's own lens keys that fire for this PR (a project with neither writes no file). `<dir>` is `.claude/scratch/pr_pipeline`.

**Owner waiver (`--no-review`):** per named PR, run each `waive` entry and skip the rest of 1b for that PR. The review ledger records no waiver, so a later run plans every pair still uncovered at its head.

**Per PR, Claude-side (push, don't pull):**
1. Write `<dir>/context_pr<N>.md`: PR metadata, body, worktree path (`{worktree}` at the PR head), the conflict report's notes for this PR (run the `conflicts` job below and wait for it before writing this file), the project context file from `pre_review` when one was written, and the review subject: resolve the PR's base and head with `gh pr view <N> --json baseRefName,headRefOid`, fetch the base tip, and take the changed files from `git -C <wt> diff --name-only origin/<baseRefName>...<headRefOid>`. The context lists what a seat reads: `git -C <wt> diff origin/<baseRefName>...<headRefOid> -- <path>` for each changed file. Never inline the patch.
2. Roster: the code lenses `sa-design-semantics`, `sa-robustness-performance` and `sa-intuitiveness-testability`, plus the project seats from `project_seats_pr<N>.json`. One seat per admitted lens; `orchestration` §2 *Sizing the width* merges seats on a first round, and a round after fixes follows `orchestration` §2 *Later rounds* and stops by `skills/orchestration/reference/later_rounds.md`'s non-convergence rule, the one stop for every loop that re-reviews. A merged seat is one `a+b` key.
3. Write `<dir>/spec_pr<N>.json`: `mode: "pr-review"`, `prefix: "pr<N>"`, `prNum`, `branch`, `context` (`<abs>/context_pr<N>.md`), the grouped `seats` (each at its resolved pin and the ladder's review effort), `subjectFiles` (the PR diff written to scratch, and each added file as its PR-worktree path), the rev-subject `fold`, and `ledger` `{stage: "pre-merge", subject: "pr:<N>", files: [<the changed files>]}`. One call runs the round's `review_ledger.py plan` (stage `pre-merge`), writes the briefs, the fold snapshot and `<dir>/roster.json`, and prints the seats it dropped:
   ```
   python3 .claude/tools/lens_briefs.py prepare --spec <dir>/spec_pr<N>.json --out <dir>
   ```
   Run it with `run_in_background` and `timeout` 7200000: it waits for the panel. Lens catalogs own no pins: resolve the panel model, its review effort and any per-seat override through `orchestration` §5 *Model & Effort Selection*. Each seat's effort is set in its row's review range from what the seat must read (`orchestration` §5 *Effort*); a panel's seats are the plan's roster keys.

**Dispatch — one `prepare` launch per PR (step 3), and one `dispatch.js` run for `conflicts`:** the fold subject is the PR's rev snapshot ([protocol Step 4 *Fold subject*](agents/orchestrator_action_protocol.md#fold-subject)): root `<wt>`, base `<PR head sha>`, files `<the changed files>`, out `<dir>/snapshot_pr<N>.json`. `prepare` passes it to the fan-out as `--fold-subject`. Issue each `NATIVE` Workflow call a launch prints for the seats on this session's plan, then the `--review-close` call it prints once that PR's seats have all ended.
```
Workflow({ scriptPath: ".claude/workflows/dispatch.js", args: {
  jobs: [ { label: "conflicts", promptPath: "<abs>/prompt_conflicts.md", tier: "fanout", model: "<fanout>", effort: "<resolved effort>", kind: "reviewer" } ]
}})
```
The `conflicts` job's prompt is written to `<abs>/prompt_conflicts.md`: analyze file overlap across the selected PRs — `gh pr diff <N> --name-only` per PR, direct conflicts (one file in several PRs), semantic conflicts (different files that reference each other), and a proposed merge order honoring Phase 1a's constraints, conflict-aware ordering and chronological order. `conflicts` is lineage arithmetic over pushed SHAs: fan-out tier at its lowest effort level. Every job is `kind: "reviewer"`, whose read-only Bash runs the lineage calls.

**Consume each PR per [protocol Step 1.5](agents/orchestrator_action_protocol.md).** The fan-out's consolidation owns liveness (`panel: k/n`, a missing lens is never clean) and lossless source-ID grouping; `fold-old-missing` verifies every FIX `old` against the worktree; seats that contradict each other are `held` for the parent's Step 1.5 read. Render `<dir>/review_<N>.md` from `post_check.json` plus the fan-out's consolidated findings: the Orchestrator Action Protocol report, contradictions as `## Notes`, the regression gate stated as deferred to Phase 3a. The dashboard verdict uses the protocol's [Verdict Logic](agents/orchestrator_action_protocol.md#verdict-logic) scale, with REVISE also when any held id or failed check remains. A PR's already-covered mandates are the `dropped` list of step 3's `prepare` plan, and the dashboard reports them. Re-check each earlier FIX that the project's review record lists as neither applied nor declined by re-grepping its `old` text at the head: still present is STILL OPEN in the report, else it drops out. Consume `<dir>/review_<N>.md`, never the digest alone.

**Project `post_review` steps:** per PR, run each `post_review` entry after `<dir>/review_<N>.md` is written. The entry owns the project's owner-facing record of the round. A 529/timeout death recovers per [Death resume](agents/orchestrator_action_protocol.md#death-resume).

### 1c. Present consolidated results
Present the **Review Dashboard** and the **Conflict Report** in the formats of [`reference/pr_pipeline_reports.md`](reference/pr_pipeline_reports.md) §Review dashboard and §Conflict report.

Under the dashboard, list each PR whose title or description needs an update.

**Owner packet:** the dashboard ends in one packet: the conflict-detection agent's proposed merge order and a recommended order.

---

## Phase 2 — Held IDs and Push

**Precondition:** The primary checkout is on `main`. Its peer edits do not block: every fold, build and push runs in the PR's `{worktree}`.

Apply each FIX, and each ASK the owner directs, on the PR's branch in its `{worktree}`, then commit and push it there; `agents/orchestrator_action_protocol.md` owns the tiers. A PLAN finding goes to the report. An ASK stays open until the owner answers it. A `REVISE` PR re-enters Phase 1b only when [`later_rounds.md`](../skills/orchestration/reference/later_rounds.md) admits another round; otherwise it is deferred.

Present each PR's held ids **sequentially** (in proposed merge order). After each:

1. Show the PR's `review_<N>.md` held ASKs and PLANs. Rule them per the protocol's Step 4: an answered ASK or ratified PLAN is applied by the parent or one executor job on the PR's branch and recorded with `post_check.py review --applied`. An open PLAN, or one whose scope exceeds the PR, goes to `/worklog add` or a drafted plan, with the reason recorded. The owner may remove a PR from the merge queue at any point; note it in the final summary.
2. Build and test to verify in the PR's `{worktree}`: a fix is verified as the project's test doctrine requires before it is pushed; the gate deferred from Phase 1b runs in Phase 3a.
3. Commit the fold's `changedPaths` and the applied code fixes in the PR worktree, path-scoped (`git commit -F <msg> -- <paths>`), then push to the PR branch (`git push`, or `git push origin HEAD:<branch>` when another session's worktree holds the branch: origin updates without touching the sibling checkout, whose local ref goes stale and which that session owns). Never flip the main checkout's branch (concurrent sessions).

---

### Early Exit: All PRs Deferred

If all PRs were deferred in Phase 2 (merge queue is empty), skip Phases 3 and 4. Present the summary in the format of [`reference/pr_pipeline_reports.md`](reference/pr_pipeline_reports.md) §Early exit summary, with each deferral's reason.

---

## Phase 3 — Sequential Merge

For each PR in the approved merge order (excluding deferred PRs):

### 3a. READY checkpoint — the default stop

For each PR, run each `gate` entry in its `{worktree}`; an entry that detaches or runs in the background is read through to its verdict, and a launch is never a pass. A gate that boots the app or runs a single-flight tool never runs for two PRs at once; the project's runtime-slot bound limits how many gate lanes run at once, and a lane that waits out its lock reports `LOCKED`. A red gate returns the PR to Phase 2's fix step; a second red defers it.

Run each PR's `checklist` entries, then print the PR's state as `READY` (review `APPROVE` or `APPROVE WITH NOTES` with its fixes applied, gate green, checklist entries clean, `gh pr view <N> --json mergeable` mergeable) or `NOT READY: <reason>`. A `checklist` entry may need the owner's hands (a playtest, a manual check); its PR stays `NOT READY: owner check` until the owner says it passed.

Stop when every in-scope PR passes its pre-owner checks, with zero merges. The owner plays each manual checklist; 3b resumes per PR on their word.

### 3b. Merge — on the owner's word

Present the final order, each PR's state, deferred PRs with reasons, and the changes applied. When no PR is `READY`, print `no merges` and stop. Otherwise stop and ask the owner which `READY` PRs to merge, in what order; merging starts on that answer, and a PR the owner removes from the queue at any point is noted in the final summary.

Per PR the owner named, in their order:

1. Run each `pre_merge` entry. An entry that exits non-zero or reports a failure blocks the merge until fixed or the owner accepts it in words.
2. **The owner confirms before `gh pr merge <N> --merge --delete-branch`.** When a worktree holds the branch, `gh` keeps the remote branch too; delete it with `git push origin --delete <branch>`, run alone from the project root.
3. Run each `post_merge` entry.
4. When another named PR follows, run Phase 1a's `sync` entries for that one, because the merge moved its base. Leave the PRs after it for their own turn: the next merge would outdate their sync and its gate.

---

## Phase 4 — Cleanup & Changelog

### 4a. Final verification
The primary checkout never left `main`; the project's `post_merge` step keeps it current (a project with none runs `git pull --ff-only` here). A pull blocked by local changes is reported and left alone, with no stash. The project's main check proves each landed range after the push; the session runs no full suite here unless its next step needs one.

### 4b. Generate changelog entry
Prepend a dated entry to `CHANGELOG.md` at the repo root when the repo has one. Entry template: [`pr_pipeline_reports.md`](reference/pr_pipeline_reports.md) §Changelog entry format. Include only merged PRs; derive each category from the PR title's conventional prefix (feat->Added, fix->Fixed, refactor/chore->Changed) and leave deferred and skipped PRs out.

### 4c. Clean up local worktrees and branches
Retire each merged PR's worktrees (Phase 1a's and any a `sync` entry made) per `orchestration` reference `worktrees.md`, except one a deferred playtest still needs. Then delete the merged branches:
```bash
git branch --merged main | grep -v main | xargs git branch -d 2>/dev/null || true
```

### 4d. Present final summary
Use the format of [`reference/pr_pipeline_reports.md`](reference/pr_pipeline_reports.md) §Final summary. Run `git fetch origin` and `gh pr list --state open` once more: a PR that opened or moved during the run is listed as not covered. Commit the changelog update.

---

## Constraints

- **One Workflow layer, run by this session** (Phase 1b). Dedup stays per-PR, so cross-PR same-line edits surface as conflicts and never collapse.
- **A rebase publishes through the project's `sync` step** — this command never pushes a rebased branch itself
- **One branch at a time for testing** — the owner can test one branch at a time
- **Don't run the game during the owner's test** — never launch the app to "help" while the owner is playtesting; wait for their word
- **Labels are additive** — never remove existing labels
