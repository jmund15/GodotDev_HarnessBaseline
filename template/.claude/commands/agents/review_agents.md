---
disable-model-invocation: true
---

# Shared Review Agent Templates

<!-- Single source of truth for the review spawn, scoping and finding contract. -->

## Agent Spawn Rules

<!-- The caller's rules: `lens_briefs.py` leaves this whole section out of every brief, so a rule a seat acts on goes below it. -->
<!-- Inherited by session_audit_agents.md, plan_check_agents.md, explore_agents.md, structure_audit_agents.md. -->

- Each seat of the calling command's seat map (`orchestration` §2) is one job through its engine. A seat carrying several mandates reports each one's coverage per `orchestration` §2 *Sizing the width*. Pass explicit transport-native `model` and `effort` resolved through `orchestration`, and the seat's `kind` and `mustRead` (*Seat coverage contract*). Its own verify and merge steps run on `args.checker` (`orchestration` §5 *Effort*).
- **ENGINE RAILS:** Results return by completion notification, so never poll with `TaskOutput`. **Never drop a mandate, or put mandates together in one seat unless the calling command's seat map does: each mandate has a distinct checklist**, whatever the context pressure or time saved. If one seat cannot hold its full in-scope context, partition into coherent batches with every original file and every mandate accounted for; report coverage for each batch.

### Seat coverage contract: the caller's side

- **Must-read lists.** `lens_briefs.py --must-read` and `--must-read-for <key>=<list>` write `mustRead` into each job. A caller writing a job's `mustRead` itself takes it from `python3 .claude/tools/lens_briefs.py must-read <list file>`; the review launch refuses a seat without it. The list names the subject, never its depth: a change review lists the diff of its modified files, written to scratch with `git diff -D`, and each new file whole; a document review lists the document. `-D` costs a deleted file only its header, and the parity check reads removed code.
- **Acceptance test.** `lens_briefs.py` and `sidecar_fanout.py` write the session's task record's acceptance test into every seat by default; `"task": false` (or `--no-task`) opts out.
- **Size before dispatch.** `lens_briefs.py` refuses a seat over its pin's usable window and names the overage. Split the list with `--must-read-for`; never truncate it.
- **A failed seat** is never re-dispatched by the panel; fix the cause first.

**Batching:** When `lens_briefs.py` refuses a seat as over its window, or `orchestration` reference `slice_pins.md` §Context bound favours a split, partition the review into coherent batches, with every original file and every mandate accounted for; report which files each batch covered. Ask the user only if batching changes the approved scope, publishes externally, or crosses an ownership gate.

Under armed `/overnight`, use full-coverage batches unless its goal states a narrower budget; record the choice. Inside a drive close-out, batch by risk while preserving every mandate and original file. Otherwise batch without asking when it preserves full coverage and approved scope.

### Large PR Handling

If `gh pr diff` returns HTTP 406, enumerate the complete diff locally and use `gh pr view --json files` only as supplemental metadata. Do not retry the same failing API call unchanged.

For inline Python data processing on Windows, always write `.py` files instead of using `python3 -c` (heredoc quoting breaks silently).

### Batch Sizing Rules

Group orphaned data files (`.tres`/`.tscn` with no `.cs` counterpart in any batch) into a data-focused batch and apply the mandates that cover their behavior and integrity.

### Multi-Batch Review

For a multi-batch review, the orchestrator follows this protocol:

1. **Intelligent grouping:** Group files into batches by related subsystem, consumer paths and the receiving seat's verified context fit. Keep interacting files together where the full context fits; partition again when it does not. Include associated `.tres`/`.tscn` files and submodule sides with their consumer or API-contract review. Every batch retains its applicable mandates, and the complete review accounts for every original file.

2. **Running results file:** Create a temporary results file (e.g., `logs/batch_review_results.json`) with this structure:
   ```json
   {
     "pr": 38,
     "batches_completed": 0,
     "batches_total": N,
     "findings": [],
     "files_reviewed": [],
     "files_remaining": []
   }
   ```
   After each batch completes:
   - Append new findings to the `findings` array
   - Move reviewed files from `files_remaining` to `files_reviewed`
   - **Deduplicate:** merge two findings only when both name the same defect (`orchestrator_action_protocol.md` Step 1)
   - **Cross-reference:** If a new finding references a file already reviewed in a prior batch, note it as a cross-batch finding
   - Increment `batches_completed` — **MUST use `+= 1` increment, never hardcode a literal** (off-by-one bugs from copy-paste are silent and cumulative)

3. **Between batches:** Read the running results file to inform the next batch's context. Include a summary of prior findings so agents in later batches can avoid redundant reports and catch patterns.

4. **Final consolidation:** After all batches complete, read the full results file, apply the Orchestrator Action Protocol (merge, deduplicate, sort), and present a single unified report to the user. Do NOT present per-batch findings during the review — only the final consolidated report.

5. **Batch-specific context:** Each batch's agents receive ONLY that batch's files, by path and hunk (*Context fit*), plus a summary of prior batch findings (descriptions only, not full code). This keeps context focused.

### Submodule Review (MANDATORY)

**Before batching ANY files**, check whether the PR changes a submodule pointer:

```bash
git diff main...HEAD -- <submodule-path>          # Shows submodule pointer change
git -C <submodule-path> diff <old-hash>..<new-hash> --name-only  # Files changed in submodule
```

If the pointer changed:
1. **Check out the submodule branch that matches the PR** BEFORE building or reviewing — without this, the build will fail with missing API errors that look "pre-existing"
2. **Get the submodule diff**: `git -C <submodule-path> diff <old-hash>..<new-hash>`
3. **Include submodule files in the batch plan** — treat them as first-class review targets. Group them in a dedicated batch or with their consumers in this project.
4. **Include the submodule diff in the CONTEXT block** for every batch that references its APIs — agents need to see both sides of an API contract change.

### Shared Context Block

Before spawning agents, the **caller** (orchestrator) must assemble a `CONTEXT` string containing:
- The paths of all changed files (including submodule files if applicable) and the hunks the calling command supplies, never a pasted file (*Context fit*)
- **Submodule diff** (if a submodule pointer changed — see Submodule Review above)
- auto-memory gotchas for touched domains
- Architecture Philosophy rules summary (key rules, not full file)
- Transcript corrections (if found)
- The Finding Schema from `orchestrator_action_protocol.md` (so agents know the output format)

Additionally, the **caller** must read these shared checklists and inject **targeted sections** into agent prompts:
- Read `/.claude/commands/checklists/code_quality.md`:
  - Inject **Compliance (C) + Design (D) + Semantics (S)** sections as `{{CHECKLIST_CDS}}` -- for sa-design-semantics
  - Inject **Robustness (R) + Performance (P)** sections as `{{CHECKLIST_RP}}` -- for sa-robustness-performance
  - Inject **Intuitiveness (I)** section as `{{CHECKLIST_I}}` -- for sa-intuitiveness-testability
  - A panel's lenses each own their sections: the `mandates:` line under a lens heading names them (`lens.py index`).
- Read `/.claude/commands/checklists/test_quality.md` -> inject as `{{TEST_QUALITY_CHECKLIST}}`

**If either checklist file cannot be read, STOP and report the error.**

Every lens sees only the `code_quality.md` sections its mandate names, never that file's preamble; `{{TEST_QUALITY_CHECKLIST}}` is `test_quality.md` below its frontmatter. Load the Architecture Philosophy skill as the primary compliance reference.

## Shared Scoping Rules

- **SOURCE VERIFICATION:** Use pushed context first. Open a source directly when a quote, caller, actual current version or refuting evidence needs verification; do not reread unchanged bulk input without a reason.
- **TOOL AVAILABILITY:** Use the resolved profile's grants. Individual Read, Grep or Glob grants can be removed. Check it before a shell-dependent step. A writable profile uses its named spill path; a native profile without Write returns its full deliverable inline for parent materialization per `.claude/skills/orchestration/reference/result_retrieval.md`.
- **VERIFY SURVIVAL CLAIMS:** A finding asserting something is covered elsewhere — *"still pinned by `X`"*, *"superseded by `Y`"*, *"`Z` is the only reference"* — needs git-aware enumeration. A Bash-enabled seat cites `git ls-files <path>` and `git grep -n <symbol> -- <path>` output. A shell-free seat cites that output supplied in CONTEXT; if absent, it marks the claim unverified for the parent rather than inferring survival or absence from Grep.
- **NO SHARED SCRATCHPAD PATHS:** Concurrent agents share one working tree. Scratch filenames MUST be per-invocation-unique (`CONTEXT_pr94_code-reviewer.md`, not `CONTEXT.md`) — a sibling clobbers the generic name mid-run and the victim loses that lens silently.
- **GIT PATH NOTE (Windows):** Always use forward slashes in git commands (e.g., `git show origin/branch:path/to/file`). Never use backslashes.
- **NO COMPOUND CD COMMANDS:** Never use `cd <path> && <command>`. Use `git -C <path>` for cross-directory git operations, or use absolute paths.
- **Injected checklists:** Check every injected item against every changed file; an item that does not apply to a file's type is reported as not-applicable, never silently skipped.

**Context fit:** A seat's CONTEXT lists its in-scope files by path, plus the hunks the calling command supplies; no file is pasted. The seat reads what it judges, so each file it judges is an observed call the review ledger can count.

**Seat coverage contract:**
- **Done condition.** Each seat carries `mustRead`: one `{"path", "lines"}` entry per subject file or diff path its lens covers, `lines` being its line count. The seat is done only when its reads cover every line of every entry. What else to read is the reviewer's call.
- **Read coverage.** Read ranges count together: each named `Read:<path>:<first>-<last>` in `checked.toolsUsed`, or observed as `offset`/`limit` in a sidecar seat's stream. A Read naming no range covers the Read tool's default window from its first line, a shell read counts whole, as does a shell result (a loop, a pipe) that shows the entry whole, and a search covers no line.
- **Closed gap reasons.** An unread entry goes in `gaps` as `{"item": <entry>, "reason": <reason>}`: `outside-lens` (another seat's lens owns it), `capability` (it needs a tool the seat lacks, such as running code or the engine) or `missing` (the path does not exist). Only `capability` leaves the seat partial. A mandate the seat cannot finish goes `not-reached` in `checked.mandates` with `checked.stoppedAt` `blocked`; with a must-read list read in full, that blocks only the named mandates, and the others' tokens still cover.
- **A shortfall fails the seat.** `tools/review_result.py` fails a seat with an entry its observed reads do not cover in full and no legal gap names, whatever its `checked.stoppedAt`. A gap that is not exactly `{"item", "reason"}` with a listed item and a closed reason excuses nothing and is reported as a note; a seat with no must-read list fails on any gap without a legal reason.

## Finding Schema & Reporting Filter

All agents use the finding schema, action tiers, category tags, critical flag, and output format defined in [`orchestrator_action_protocol.md`](orchestrator_action_protocol.md). **Read that file for the full specification.**

### Reporting Filter (Agent-Specific)

The filter is [`orchestrator_action_protocol.md`](orchestrator_action_protocol.md) §Reporting Filter's: tag every reported finding with its `minRigor`. Severity and action tiers are its §Critical Flag and §Action Tiers. Raise an owner finding as an ASK; [`orchestrator_action_protocol.md`](orchestrator_action_protocol.md) Step 4's scope rule holds the class's one definition.

### Evidence & Strength (Agent-Specific)

`.claude/guards/review.md` owns the never-fabricate floor (every finding names a `file:line` you actually read). These add the labelling that floor leaves open.

- **Cite or label.** Each finding names the `file:line`, config key, or rule/doc its claim rests on. `critical: true` requires a verified quote, a failing test, or a concrete failure path. A finding whose evidence you could not confirm is a hypothesis: open `rationale` with `hypothesis —`, name what would confirm it.
- **Strength tag.** Open every `rationale` with one of `Strong` (the cited evidence demonstrates the failure), `Worth-exploring` (real cost, trigger unconfirmed), `Speculative` (pattern-level suspicion only). An all-`Speculative` report is the lens saying it found nothing — a valid result, not a cue to inflate.
- **No unfalsifiable reasons.** "cleaner code", "easier to maintain", "more idiomatic", "best practice" do not justify a finding. A `rationale` names the concrete failure mode, the cost it imposes, or the measured effect.
