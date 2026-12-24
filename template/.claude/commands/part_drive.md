---
description: Drive a plan-pending Part to ship or an approval-ready plan
---

# /part_drive — Part Drive (Brief → Plan → [Approve] → Execute → Ship)

**Input:** a `plan-pending` Part: `/part_drive <part-name> [roadmap-path] [--plan-only]`, resolved on the nearest-ancestor `roadmap.md`.
**Enters at:** intake, through §Brief.
**Owner stop:** with `--plan-only`, approval of the converged plan; without it, none before land, except a taste fork in work a person sees, which goes to the project's UI skill's review loop where it has one, and that loop holds only the piece it shows.

Run the stages and halts in [`drive_spine.md`](../skills/_brainstorm_shared/drive_spine.md), slices in [`drive_execution.md`](../skills/_brainstorm_shared/drive_execution.md), and close in [`drive_close.md`](../skills/_brainstorm_shared/drive_close.md). This file holds only what a Part adds.

Which entry command fits a piece of work (this one, [`/part_execute`](part_execute.md), [`/feature_drive`](feature_drive.md)) follows [`execution_depth.md`](../skills/_brainstorm_shared/execution_depth.md) §Entry routing.

## The flag

`--plan-only` stops at an approval-ready plan for the owner's word. Everything else is identical. The differences all follow from one fact: `--plan-only` has an approval presentation, and the unflagged form does not. Chain position comes from the caller: a Part inside a multi-Part drive is mid-chain, and a standalone Part is final.

- **Forks.** Under `--plan-only`, batch every load-bearing taste fork into one owner question batch before presenting, and write the picks in as fact, so the approved plan carries no open owner decision. Unflagged, such a fork is spine H3.
- **Write surface.** Under `--plan-only`, write only the plan file and `/explore`'s scratchpad files: no production code, no tests, no roadmap edits, which belong to `/part_execute`. Nothing enforces this rule at the tool layer, so you honor it. An edit outside those paths during the plan phase is a defect.
- **Stages run.** `--plan-only` runs through plan check and then presents for approval. Unflagged runs through land.

## Brief

Resolve the Part by exact match on the roadmap's Part column, never a fuzzy match (Part names are stable identifiers), and load its design before any drafting. An unresolved name lists the candidate Part names and stops. A Part that is not `plan-pending`, an unresolved name or an unresolved redirect ends the drive: surface the redirect and stop (a pre-flight abort, not a halt).

| State | Redirect |
|---|---|
| `arch-pending` / `arch-rework` | `/architecture_brainstorm` |
| `idea-pending` / `idea-rework` | `/idea_brainstorm` |
| `workshop-pending` | User decision, then re-route |
| `prototype-pending` | Run the prototype skill on the Trigger's question — `QUESTION.md`, branch, variants, verdict; the answer banks in `decisions.md` `## Decided`, then re-route via `/update_roadmap` |
| `user-owned` | Not an agent-executable Part; surface the user deliverable from Trigger |
| `submap-pending` | Redirect to child sub-roadmap; pick a Part there |
| `complete` / `abandoned` | Refuse — no plan needed |

Read only the Part row, its sibling rows and the *Currently ready* section of the roadmap. They carry the boundary signal for what prior Parts shipped and later Parts defer. A Dep that is not yet `complete` does not stop the plan; the plan names it as execution's blocker.

**Load the design verbatim, never as a summary.** Read every Source-cell section whole, with its API + Test Pin block, Integration touch points, out-of-scope items and every Open Questions or stale, deprecated, debt-marked or "audit for removal" note that bears on this Part. A summary lets the drafter redesign a surface it never saw in full, and a scope decision the design parked in a note vanishes unless the plan resolves it or the owner defers it. A Source anchor is verbatim heading text (`roadmap_schema.md` §6.2): one that no longer resolves is macro drift, and a Source holding several ` + `-separated anchors reads each.

**Sort every divergence by one litmus.** Verify each concrete claim in the loaded design first-party against current code (spine Ground) and keep the quote. Could the drafter address the divergence in the plan without changing the design's load-bearing claims? Yes: micro, carried into the plan with what drifted, where (`file:line`) and the resolution. No: macro, spine H1: stop with the evidence and propose `/update_roadmap transition <part> to arch-rework` with a Trigger naming the drifted assumptions. Macro examples: a named base or interface that is gone, sealed or reshaped; a new-file path that collides with existing content; a removed touch-point subsystem; an unresolved Source anchor. A divergence that is only naming (design shorthand for an entity the code names otherwise) is a glossary translation in the plan, not drift.

**Warm chain.** When the `/design_drive` session that recorded the `design-lock base` decision (`task_record.py show <drive task>`) runs this Part, resolve its SHA as a commit and verify only the claims that name a file changed since it or a type declared in one: `git diff --name-only --no-renames <base>` plus `git ls-files --others --exclude-standard`. A subset with no changed file is clean. Any other session verifies every claim.

Read the focus doc that [*Plan-file format*](../skills/_brainstorm_shared/plan_file_format.md)'s focus-deviation rule names: a Part it pauses, or that pulls scope forward, carries the plan's focus note, advisory and never a gate.

## Plan

The plan file lands at `.claude/plans/<slug>.md` with the header `**Roadmap:** <path> — Part **<ID>**`, which drives `/session_end` drift detection. Its sections follow [`plan_file_format.md`](../skills/_brainstorm_shared/plan_file_format.md), and its depth the sizing (`drive_spine.md` §Sizing).

Who drafts the plan (an architect-tier arm or this session), at what effort and through which brief follows `drive_spine.md` §Sizing *Plan drafts*.

## Close

Unflagged, `/update_roadmap` flips the Part to `complete` with the close record spine §Close step 1 produced as its Trigger (`roadmap_triggers_mvp.md` §6.10), applied directly under the one-shot directive with its diff in the final report. Under `--plan-only`, first confirm the plan satisfies [*Plan-file format*](../skills/_brainstorm_shared/plan_file_format.md), then present it with a brief account of consequential drift, contradicted premises, resolved forks and the convergence basis in the message, not the plan; omit unchanged rounds. List, one line each, every removal of something the owner types, runs or sees, with what replaces it or "nothing"; approving the plan rules on no removal the packet did not name. Name the plan file path and stop for the owner's word. On approval, run [`/part_execute <plan-file>`](part_execute.md) with the plan path only, because the approval is the go-ahead; a converged plan or the owner's silence is not. The flag alone holds nothing after that yes: stop at the approved plan only when the owner's own words ask for the plan alone or name another session for the work.
