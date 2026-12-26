---
name: Orchestration
description: >-
  Use before delegating or coordinating multi-step work, including 3+ unrelated test failures, multiple subsystems broken independently, batch PR reviews, cross-domain audits, or independent work units to parallelize. SKIP small inline edits and known lookups where handoff costs more than the work.
---

# Orchestration

**Goal:** the harness goal in `CLAUDE.core.md` §Core Principles, applied to every dispatch choice (inline or delegated, width, tier, effort); §5b's quality floors are never the trade.

**Settle each question at the first stage whose inputs can.** A stage (brief, plan, check, fold, execution, review) hands forward only what needs a later stage's input: an execution result, an owner answer or an independent reading. What its own reads, searches or checks settle, it settles; a question passed on costs a later, wider stage the same read. Each handed-forward item names the input it waits on.

## 0. Dispatch Shape — decide this FIRST

| Mechanism | Use |
|---|---|
| Inline | What `CLAUDE.interactive.md` §When work becomes a job keeps with you; anything else is a job |
| Fan-out | Every pinned job list: `tools/sidecar_fanout.py <jobs file> --wait` applies the ladder's selection line across each job's listed rows (§5b). A job it places on the session's own plan runs as a Workflow agent; the rest run as sidecars |
| Workflow | The call the fan-out prints for the jobs it placed on the session's own plan; an engine the fan-out lacks; or a measurement of the session model itself |
| Sidecar | A fan-out job on another plan, or one whose fields need its own process (a `SIDECAR_ONLY_FIELDS` field, or a `workdir` naming another checkout), or a measurement of process-level configuration; never a hand-written launch |

Litmus, for work the Inline row does not keep: a chain of reads follows `CLAUDE.interactive.md` §When work becomes a job. Can you enumerate the jobs now? Yes → `/delegate`. No → the unknown is itself one job: a search across files you cannot name yet is a single pinned survey through `/delegate` (`kind: scout`, a fanout-tier row) that returns the map, then `/delegate` over it. The Agent tool is denied: it cannot pin model or effort.

### Governing skills

Before building a brief, load each skill whose workflow the job uses and keep its source paths in the brief.

**Size every dispatch from its work.** This holds for every dispatch: author, survey, review, a later round or a rerun. Measure the work first: its units, their size, their coupling and their distinct risks. Then set four things from that measure, each at the least that delivers the accepted result (Goal):
1. **Route:** inline only for what `CLAUDE.interactive.md` §When work becomes a job keeps with you, or when handoff costs more than the work; a converged spec dispatches (§11). Price it by what it leaves in the parent's context, not by how many files it touches: a loop (edit, run or render, inspect, fix) over a large file, images or long output is a job even on one known file, and returns its verdict and evidence paths.
2. **Jobs:** one per piece of work that needs its own owner: a disjoint write set (§2's map), units past one context (§11 *Context bound*), or a distinct risk that needs its own reader (§2 *Sizing the width*). Coupled work keeps one owner. A copied roster, a provider name or a vote count never adds a job. Gathering and judging are separate jobs (`brief_checks.md` §Gather, then judge).
3. **Depth:** the lowest ladder cell that clears the job's residual ambiguity, at the effort its depth needs (§5).
4. **Reading:** only what the work needs, as paths, hunks and excerpts, never a whole artifact for a few rows, within the window (Checklist).

Keep required coverage and independent review. A command's mandates are a coverage floor, not a seat count: every admitted mandate runs (the drive's mandate-admission rule), on the seats §2 sets, and a bespoke lens may be added when it names the failure mode it hunts.

**Standing authorization:** multi-agent orchestration is opted in for every session in this project: dispatch pinned jobs without asking, within the size guideline, on the row and plan the ladder's selection line picks. It holds within the session's live runtime and context capacity; only a larger fan-out asks first. A command that prescribes a fan-out authorizes it at the width §2 sets.

Workflow stays on the current endpoint with its actual model IDs; never accept a silent fallback. A dispatch is never granted Workflow or Agent (`reference/sidecar_dispatch.md`), so the orchestrator dispatches every lens of a nested fan-out itself.

## Pre-Dispatch Checklist

A `reference/` path below without "read" arrives on its own, when its artifact is written or a job's output is read.

- Each job lists every row that meets its bar, each with its effort (the jobs file's `rows`), by the ladder's selection line; the fan-out applies that line across them (§5b). Availability is checked.
- The job declares one `kind` (`reference/sidecar_dispatch.md` §Job kind), the lowest one whose tools and guard text the work needs, and the commands (a slash command as `/<name>`) and paths its brief orders (`runs`, `writes`), so the fan-out checks that kind against them.
- The brief's premises, paths, done-condition and the change's runs, a judged job's launch check and the return checklist: `reference/brief_checks.md`.
- A job leaves an item open for the owner only when its answer turns on an input only the owner holds, and names that input and where it looked. The brief sets no wider test (a rule or a limit it touches, sides that disagree), because more reading settles those.
- Read the preflight (`tools/dispatch_size.py`): its fit line gives each job's reading against its compaction point with room for work, and it lists every unmet launch precondition; a clean preflight is the launch's go. Check required reading outside its scan, including standing doctrine. If the set does not fit, hand paths and search targets for on-demand reads. `-M` only resumes a run already past its default window, because it can bill the whole run at a long-context rate (`reference/dispatch_rows.md` §A larger window).
- In a multi-job run, jobs that share a checkout are barred from single-flight tools, runtime tests included (`guards/single_flight.json`); a job alone in a `workdir` of its own is not. A job that needs one gets its own worktree, a chain lane or its own dispatch, within the runtime-slot rule (§2).
- Tell the owner one line before dispatch: the jobs, their models, and what waits on them.
- Which rows a job lists and its cache lifetime: `reference/dispatch_rows.md`.

## 2. Width

Run independent work together when it cuts elapsed time without hiding integration cost; independent review buys another perspective, not a guarantee from vote count. Keep coupled debugging, one shared design decision, overlapping writes and consistent prose authoring with one owner: width costs reconciliation and context even when agents only read.

At every dispatch decision and after each measured run, map everything open in the session's work (plan slices, review findings, failing proofs, files to change, the session's own gates and renders, the drive's remaining items and owner rulings, and each part of the goal §10 judged unmet, which no step list schedules) to jobs by write set and dependency, and state the map. A priority order orders launches; it never by itself holds an independent item back. Items with disjoint write sets and no shared seam may run as concurrent jobs, up to the transport's concurrency limit (§5b's one-native-job rule; the fan-out's sidecar limits are `reference/sidecar_dispatch.md`'s), in worktrees (§7) when they share a checkout. Items sharing a file or a seam serialize, and coupled items merge into one job only within §11's context bound. Set the job count by §11's complete-task cost.

A non-gate job whose runs take machine slots (several test workers, parallel renders) cannot wait out a pool another run holds, your own whole-machine run included, and no wake retries it: dispatch it after the pool frees, or for work needing no slot. Run no more runtime-test lanes at once than the test harness has slots.

### Sizing the width

A fixed review panel's coverage, width, depth, size and room: `reference/review_width.md`; the rigor bar: `reference/rigor.md`.

**Later rounds.** A review of a subject an earlier round reviewed covers only the changes whose blast radius no reviewer has covered, never the whole subject again; `reference/later_rounds.md`.

## 4. Agent Prompt Structure

A brief states its own task first, then context, purpose, the expected write set, exclusions, the operations it requires, the return artifact and the done-condition. The write set is the map's scheduling forecast, never a fence narrower than the done-condition needs. In its own worktree, a delegate edits any further file the work needs and lists it in its return: a clash costs one merge, a halt costs a relaunch. In a shared checkout, it reports a file another running job writes instead of editing it. Delegates inherit nothing from the conversation: an exclusion not written in the brief is lost, and a lens whose mandate looks unrelated may answer the relayed user message instead. Rich context in the briefing session does not discharge the brief's gates: the brief supplies what its job needs and cannot load by itself, as evidence and paths, never the transcript. It never restates what the job's profile loads (`CLAUDE.md`, the standing rules); a fact every brief would need belongs in the harness. Grounding the profile does not load goes in as the passage the work rests on, quoted with its path; a whole skill or document is named by path for the job to load, never copied. Preserve known values even when an inference fails. A delegate quotes source verbatim and labels its own inference separately.

**A brief leaves the thinking to the job.** It hands over what the job cannot know, each input at the weight it holds; how much it settles follows the work. Settled work (an owner's pick, a golden file, a hand-labeled sample) gets a full spec, pinned per §5 as tight-spec work, never to an architect row. Open-ended work (designing, architecting, planning, debugging, judging another job's work) gets the context its analysis needs. What the owners decided (words, a pick, an artifact or build they approved, a lock) is fixed and named so; a question, an example or an option they passed over is open, and so is an earlier agent's decision (in code, a comment, a report, a brief or a plan): it reaches the job as a claim with its source and its reason, and a finding against it counts; a claim about current state goes with what checking it against source found. The briefer adds nothing that moves a weight: no hedge on a decision, no menu closing an open question, no cause, fix or design the owners did not pick. Owner words go verbatim, as evidence of what they want and why. **The brief's question is the owners' principle, whole, and the deliverable is indexed by it, never by what the briefer already holds:** candidates, field shapes, the owners' examples, a split into sub-questions or method steps, its own framing of the problem. Those enter as "already seen, not the boundary", for the job to reconcile against the principle at the end, because a plan or audit follows the index its brief gives it, whatever the brief says about the boundary. Every seat on one question gets the whole question; a lens names where a seat starts, never its boundary.

**Scope a brief by the defect class, never by the candidates you already found.** Give the class, the discovery obligation and the searches to run (a function's callers, a value's overrides), and require a coverage report. A review or audit brief never caps how many findings to return. An audit of harness changes runs the registered harness lens over them (`/session_audit <range> --lens sa-harness-quality`, or a plan's meta mandates), which holds them to the whole doctrine; a bespoke brief may add a class to that lens, never stand in for it.

- A long writing job (an `author`) writes each unit as it settles, never in one final write; no brief forbids that, and a read-only job returns its report as its final message instead. A Workflow result is a bounded preview (a tally from it undercounts); get the full set per `reference/result_retrieval.md`.
- The return contract: the deliverable at the path the brief names plus a digest, and without a named path the final message is the deliverable. Native writable jobs can use the engine's `spillDir` (repo-relative, under `.claude/scratch/`); jobs without Write return inline. A result the parent parses by script returns as fenced JSON Lines blocks, checked per that reference.
- A job over enumerable items returns one checklist line per item, done with evidence or not done with its blocker.
- A delegate that writes returns a `choices` block, `changedPaths` instead of a commit in the shared checkout (plus, for a doctrine edit, the commit message as a file you commit with `-F`), an `offers` block, and a `reach` block when it changes gated code (`reference/writer_returns.md`).

Debugging lanes gather discriminating evidence before fixes, especially after a failed fix. An executor's brief orders only runs sized by its change. A run sized by the product or a corpus (the gate, a whole suite or spec file, a second project or mode, a full replay or timing run, all-state renders) is the dispatcher's, once at merge or close (a gate only where `change_control` §Gate cadence places it), since the job idles through it and merge reruns it. A findings or claims job's post-check follows §8.

A running job's course changes by amendment, never by a relaunch or a stop: write the brief's full file name plus `.amend.md` beside it (`brief.md.amend.md`; any other name is never delivered), and never edit a running writer's write set (`reference/integration.md` §While a job runs).

## 5. Model & Effort Selection

Before the first pinned dispatch since a start, a compaction or a ladder edit, `Read` `reference/model_ladder_evidence.md` in full by its absolute path, or run `python3 .claude/tools/model_registry.py for-role <tier>...` bare for every tier you pin: a pipe, `head`, `tail`, filter or redirect earns no credit. A command names a tier; `for-role` resolves it. Declare it only when the call's own data implies none (`tier` on the object carrying `model`, else `args.tier`). A comparison or battery that pins rows on purpose states `args.measurement` instead. `hooks/workflow_provider_guard.py` denies a pin outside the job's tier: its written `tier`, else the tier its data implies (a `dispatch.js` job's `kind`). Weigh the rows `for-role` lists by the ladder's selection line at the job's bar (rule 1); lean moves that bar (reference `spend_lean.md`), and rigor never does, because high stakes buy verification (reference `rigor.md`). The parent keeps orchestration, unscoped cross-system decisions and the final verdict on a design a job wrote (reference `brief_checks.md` §Gather, then judge). Owner overrides stay labeled overrides.

Pin the row per slice by whether its test intent scores what the executor must discover and then judge, never by size, file count or the cost of a mistake. A shape's tier admits both the ambiguous-execution and tight-spec rows; the test intent picks one. The clearly-defined and ambiguous tests and the `pick`/`spec` fields that record the reading: `reference/slice_pins.md`.

A same-task comparison needs an explicit request, named arms, frozen inputs and a finite budget; a model on probation for its tier (owner-marked, or with neither a `roles` claim nor a clean dispatch at it) takes the evidence in `reference/model_evidence.md`.

### Per-dispatch harness cost

A client built-in agent type such as `Explore`, unlike a job kind, may omit project context: put the rule such a child needs in its prompt.

### Effort

Every dispatched agent pins model and effort, and only a measurement of the session model inherits; a check-scored job's effort is a lookup every route fills from its `spec`. A hand-set effort (an owner pin, an engine's `args.checker`, a review seat, a later round) and a job that under-resolves: `reference/effort.md`. §5b owns cost-driven descent.

## 5b. Budget, Availability & Transport

The fan-out picks each job's paying plan. A job's `plan` override, a pay-per-token route or a credit-plan row: `reference/budget_posture.md` §Paying plans.

Read the complete `for-role` listing before claiming no row serves. State a deliberate budget override before use, and never swap a model merely to get a green exit.

When the posture line's `5h` window reads `Ahead` or `Hot`, run one native job at a time; in a Surplus band, offer report-only backlog jobs at the close of the task, never new work in flight. Read `reference/budget_posture.md` for the owner override and the offer's detail.

Keep quality floors while cutting cost: remove redundant work first, then adjust effort or tier on evidence. A tier follows its work shape in the ladder's role definitions, in every quota band.

## 7. Worktree Caveat

A job in another checkout (a worktree or `workdir`) reads its harness rules from that checkout: cut its branch from main or bring main's `.claude/` onto it. Retire a worktree only after pushing or saving what later steps need (`CLAUDE.core.md` §Shell Discipline); `reference/worktrees.md`.

## 8. Verification After Integration

When a dispatch returns, `reference/integration.md` arrives with the first read of a job's output: the engine's `verification` block and recovery before a rerun.

Reviewers report every finding that passes `commands/agents/orchestrator_action_protocol.md` §Reporting Filter, in its §Finding Schema and tagged with its `minRigor` (`reference/rigor.md`). A cosmetic issue (whitespace, comment style) passes only when it shows a real problem. Check a symbol's call sites, not only its public surface.

## 9. Authoring a Workflow on the Fly

Write a new Workflow script only where no existing engine fits: literal metadata, explicit pins, schemas for machine-read results, and only paths and short scalars in `args` (`reference/workflow_authoring.md`).

## 10. Goal Tracking and Context Checkpointing (long-horizon runs)

A long run (a drive, an `/overnight` or `/goal` run, any task with a record) is steered by the goal the owner's messages set, never by its plan's step list or by a task-record row an agent worded, because a run steered by its own wording works on what the owner never asked. At each checkpoint (a job's return, a compaction, a finished slice, a wait on jobs) judge each thing those messages ask for, by the aim behind it, met, partial or not met against current evidence; what is unmet is the next work. That reading steers the work and never closes the drive: closeout starts when all of it reads met or blocked by an owner fork, and the close review judges it against the owner's words. Read `reference/checkpointing.md` for the task state kept across compactions.

## 11. Dispatch Doctrine (efficiency-to-quality)

Dispatch a converged spec, work enumerated with a check (a plan slice, a close-out recipe, a known follow-on step), at the ladder's tight-spec cell; the parent keeps final judgment: a red's ruling, what lands, the commit. A delegatable unit is one coherent job whose file set you can enumerate now and which finishes in one session. A verified finding ledger with exact old/new text is a converged spec. Author the verification and first exemplar before batching clones.

A job set over disjoint units takes the fewest agents that fit: `reference/slice_pins.md` §Context bound.

Count complete-task cost: preparation, cold starts, model work, repair, verification and recovery. Bound parent prose, not evidence.
