---
description: Audit release readiness before a PR; the project's regression gate runs the tests
allowed-tools: Write, Bash(git rev-parse:*), Bash(git -C * diff:*), Bash(git -C * status:*), Bash(git -C * show:*), Bash(git -C * grep:*), Bash(git diff:*), Bash(git log:*), Bash(git status:*), Bash(git show:*), Bash(git grep:*), Bash(git ls-files:*), Bash(git fetch:*), Bash(gh pr view:*), Bash(python3 .claude/tools/adaptation.py:*), Bash(python3 .claude/tools/review_ledger.py:*), Bash(python3 .claude/tools/lens_briefs.py:*), Read, Workflow
---

# /pr_ready — Release-Readiness Battery

Consolidates the "done but not actually done" invariants into one gate at the highest-stakes moment — pre-commit (after the change's verification run is green) and pre-PR/pre-merge.

**Does NOT run tests.** The project's regression gate (`change_control` §Gate cadence names it) stays the separate single-flight serial gate. Run this battery after the change's verification run is green. Every lens is static read-only analysis over a frozen diff snapshot; a project step (Step 0) may add one bounded probe of its own, such as a boot-log read, never a test suite.

## When to use
- Pre-commit after the change's verification run passes, before `/commit_push`.
- Pre-PR before `/create_pr`, or pre-merge — `/pr_pipeline` Phase 3a's READY checklist carries a row for this battery, so the batch path reaches it too.
- Which lenses run for a change follows [`execution_depth.md`](../skills/_brainstorm_shared/execution_depth.md) §Mandate admission.

## Step 0: Assemble the frozen snapshot (Claude-side — push-don't-pull)

The fanned agents must NOT discover files themselves (`gotcha_workflow_fanout_search_false_absence.md` owns the false-absence failure mode). Claude assembles the snapshot via `git` (reliable) and pushes it into every agent prompt. Keep what each agent receives lean — pushing verbatim code into many nested agent prompts is the `gotcha_workflow_args_generation_fidelity.md` death case (see the generation-fidelity guard in Step 1).

Scope: `$ARGUMENTS` may give `<base>...<head>`; else default to `main...HEAD` (three-dot — diff from the merge-base, i.e. what this branch *added*; two-dot `main..HEAD` diffs endpoint-to-endpoint and mis-scopes a stale branch) plus uncommitted working-tree changes. Malformed range → fall back to the default and say so. Call the result `<range>`. When the range's head is not this checkout's HEAD, `ROOT` is the worktree holding it (`git worktree list`), and every command here and in the project steps runs against that `ROOT`.

```bash
ROOT="$(git rev-parse --show-toplevel)"
git -C "$ROOT" diff --stat <range>
git -C "$ROOT" diff <range>                # full hunks
git -C "$ROOT" diff                        # uncommitted
git -C "$ROOT" status --porcelain
```

**No-op gate:** if `diff --stat <range>` AND `status --porcelain` are both empty, there is nothing to review — report "clean, nothing to gate" and exit without dispatching agents.

For the **parity** lens, also capture the OLD version of each changed method/file so the agent can diff behavior, not just read the new code:
```bash
git -C "$ROOT" show <base>:<path>          # per changed source file
```

Run the **cheap critical checks Claude-side** (do NOT spend an agent on them) and fold results into the snapshot as pre-computed critical candidates:
```bash
git -C "$ROOT" grep -nE "\[DIAG-" -- <changed source paths>        # leftover diagnostics
git -C "$ROOT" status --porcelain -- .claude/scratch               # orphaned scratch
```

**Project steps.** `python3 .claude/tools/adaptation.py get pr_ready` prints the project's steps one per line; an empty list prints nothing and the step is skipped. Run each entry from the repo root, replacing `{base}` and `{head}` with the range's refs. An entry starting with `/` is a command: run it through Skill, or, when it sets `disable-model-invocation`, read its file under `.claude/commands/` and follow it with the entry's arguments. Any other entry is a shell command line. A step's critical candidates join the snapshot beside the checks above, and the context it prints goes to every seat; Step 2 presents both.

Also read into the snapshot: `.claude/worklog-titles.md` (worklog state) and the relevant topic-folder `roadmap.md` Parts table (roadmap state) for the reconcile lens.

The **reachability** lenses are the exception to push-don't-pull and search for themselves — the reacher can be any authored scene or resource, so no snapshot can carry it. Their compensation is the stated-probe rule in Step 1b; capture nothing extra for them here.

## Step 1: Dispatch the battery

Each lens reads a different input, so a branch's first run runs one seat per mandate (`orchestration` §2 *Sizing the width*); a rerun after new commits is a later round, sized per `orchestration` §2 *Later rounds* from what the new commits changed. These five lenses have no lens-registry key, so each seat carries its brief text (mandate + pushed input) as a file. The spec's `ledger` is `{stage: "pr-ready", subject: "session:<sid>", files: ["<changed files>"]}`; for an audit scope the owner names, add `"ignoreLedger": true` inside it. The `parity` seat's rows come from its own post-check (Step 1a). Its lens battery needs Workflow, which a delegate lacks, so a delegate never runs `/pr_ready` and the parent keeps the lenses (`orchestration` §0). Triage any 4ms/0-agent/0-byte death as **malformed args, not a broken tool** (`gotcha_workflow_args_generation_fidelity.md`).

### Step 1a: parity lens — `dispatch.js`, brief as a file

Write the brief (mandate + OLD from `git show <base>:…` + NEW per changed source file, verbatim with file:line) to `.claude/scratch/pr_ready/parity_<branch>.md` and pass that path, never the payload in `args` — `parity` is the one lens heavy enough to hit the generation-fidelity limit (`gotcha_workflow_args_generation_fidelity.md`) — then:

```
Workflow({
  scriptPath: ".claude/workflows/dispatch.js",
  args: { jobs: [ { label: "parity", promptPath: "<abs>/.claude/scratch/pr_ready/parity_<branch>.md", tier: "executor", model: "<executor>", effort: "<executor review effort>", kind: "reviewer", ledger: { stage: "pr-ready", subject: "session:<sid>", files: ["<changed files>"] } } ] }
})
```

The executor tier at its review effort (`reference/model_ladder_evidence.md` §Role guidance): a line-precision OLD-vs-NEW audit that gates the PR, where a missed dropped branch ships a bug. The parity job declares its ledger above, so the engine closes in review mode; consume the result per [protocol Step 1.5](agents/orchestrator_action_protocol.md). Run the job in the same message as Step 1b — two Workflow calls in flight together.

Mandate (`parity`): the brief carries the [Mandate section of the parity checklist](checklists/parity.md) verbatim, the one home of this mandate.

### Step 1b: the other five lenses — the review fan-out

Keep each brief lean: push the shared diff stat + changed-file list + the pre-computed critical candidates and the project steps' context into one context file (NOT repeated per seat). Each seat's must-read list is the diff of the changed files its candidates come from (written to scratch); `worklog-roadmap`'s is the worklog-titles and roadmap files it reconciles. Pass it as the seat's `mustRead` (`lens_briefs.py must-read <list file>` prints the entries).

| key | lens | mandate (findings: action FIX/ASK/PLAN, category bug/rule/improvement, `critical?`, file:line, description, rationale) |
|---|---|---|
| `data-reach` | authored-data reachability | For each behavior-selecting default and each threshold the diff introduces or touches: name the authored data file that selects the non-default branch or crosses the threshold. Rubric: [`pr_ready_reachability.md`](reference/pr_ready_reachability.md). |
| `wire-reach` | production-wiring reachability | For each new parameter on an existing signature and each new type the feature needs at runtime: name the PRODUCTION call site or scene that supplies it. Rubric: [`pr_ready_reachability.md`](reference/pr_ready_reachability.md). |
| `api-consume` | consume-new-APIs | For each new public type/method in the diff: are the motivating call sites migrated, or do old paths still bypass it (the spawn-behaviors-bypass-crafted-pipeline class)? Report unmigrated call sites. |
| `worklog-roadmap` | state reconcile | Against the pushed worklog + roadmap: shipped item still `## Active`? completed Part still plan-pending/in-progress? orphaned `.claude/scratch` from this work? |
| `doc-coverage` | diff doc-coverage | Changed authored-data field (an engine export, a config key) missing its doc comment? changed subsystem missing a skill/roadmap touch? new public Logic API undocumented? |

#### Reachability rubric — the inert-feature hunt

Read [`pr_ready_reachability.md`](reference/pr_ready_reachability.md) before writing the `data-reach` and `wire-reach` prompts: it carries the named failure mode, the production corpus, the candidate-shape table, the UNREACHED / NARROW / INDETERMINATE / REACHED verdicts, the probe-in-`rationale` rule and the coverage roll-up. Push it verbatim into both prompts, with any reachability context a project step printed.

Write each seat's brief (its mandate row above, the rubric, and its OLD/NEW or content slice, verbatim with file:line) to `.claude/scratch/pr_ready/<key>_<branch>.md`, then the spec `prepare` reads (`mode: "pr-ready"`, `seats: [{key, mandates, tier, effort, brief: "<that path>"}, ...]`, `pins`, `efforts`, `subjectFiles`, `ledger` as above, `context`) and run:

```bash
python3 .claude/tools/lens_briefs.py prepare --spec .claude/scratch/pr_ready/spec_<branch>.json --out .claude/scratch/pr_ready/out
```

`prepare` launches the panel and waits for it, so run it with `run_in_background` and `timeout` 7200000 (`reference/sidecar_dispatch.md` owns the recipe). Issue the `NATIVE` Workflow call it prints for the seats on this session's plan in the same message as the Step 1a call; the `--review-close` call it prints consolidates every seat once they have all ended.

Every seat may run `git diff`/`git grep` to check what was pushed; only the reachability lenses search for candidates themselves. Resolve all five lenses' pins through `orchestration` §5; each `<resolved effort>` is the chosen row's review effort (ladder §Role guidance). Send OLD+NEW *signature lines* only, never whole methods — `parity` already owns method bodies, and duplicating them here walks back into the generation-fidelity envelope. `api-consume` is line-precision work — demand verbatim file:line.

## Step 2: Present findings by weight

`review.json` holds the deduped, sorted findings; merge in the `parity` job's findings (Step 1a), the Claude-side critical candidates, and the verdicts of the project steps. Treat every critical finding as a candidate Claude verifies, not final truth.

**Re-run every UNREACHED probe before presenting it.** Take the `git grep` the finding quoted, run it Claude-side, and let the result set the tier: still empty → critical; returns a production hit → clear `critical` and set `minRigor` thorough, naming the reacher the lens missed; no probe stated, or it does not run → a coverage gap, open at every rigor, saying which. Never promote an UNREACHED on the lens's word alone — the whole finding rests on an absence, and an absence one intermittent `Grep` produced is not evidence.

Present as:
- **Critical** (`critical: true`, `minRigor` light; holds at every rigor, H4): parity-dropped branch, leftover `[DIAG-]`, probe-confirmed UNREACHED, and each critical candidate a project step reported — must resolve before PR.
- **`minRigor` normal**: unmigrated call site, state drift, missing doc coverage, NARROW reachability. An INDETERMINATE reachability finding is an open PLAN and counts at every rigor.
- **`minRigor` thorough**: reachability roll-ups and each thorough-tier result a project step reported.

The tiers above are examples of each weight: the lens grades each finding it reports by the bar in `orchestration` reference `rigor.md`, and the orchestrator changes a tag only when it re-runs a probe.

**Coverage gaps** (open at every rigor): a project step that did not run, unverified reachability. Findings below the run's bar (`orchestration` reference `rigor.md`) are listed `below bar: noted` and skip the walkthrough.

**Never average across lenses, and issue no roll-up verdict.** Each lens reports its own outcome on the protocol's verdict scale, set by its worst surviving finding — a clean `doc-coverage` does not soften a `parity` critical, and "5 of 6 lenses clean" is not a result. State each lens's worst finding separately.

Then run the user-gated walkthrough per `agents/orchestrator_action_protocol.md` Step 1.5 and Step 4. Do NOT auto-run tests or auto-commit.
