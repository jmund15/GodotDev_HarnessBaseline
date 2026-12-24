---
allowed-tools: Bash(dotnet:*), Bash(python3 .claude/tools/task_record.py:*), Glob, Grep, Read, Edit, Write, Skill
description: Autonomously execute an approved, converged plan as a TDD slice loop; halts on its stop valves
---

# /part_execute — Autonomous Plan-Execution Loop

**Input:** an approved, converged plan path: `/part_execute <plan-file-path>`, with enough usable context to verify the plan and diff.
**Enters at:** execute.
**Owner stop:** none, because approval was the gate.

Run the stages and halts in [`drive_spine.md`](../skills/_brainstorm_shared/drive_spine.md), slices in [`drive_execution.md`](../skills/_brainstorm_shared/drive_execution.md), and close in [`drive_close.md`](../skills/_brainstorm_shared/drive_close.md). This file holds only what executing an approved plan adds.

Run it in the session that receives the command; an inline through-ship drive may delegate the converged work. For a Part too large for one context, wrap the invocation in `/loop`; the loop body is still this command.

## Handoff

Read the plan at `<plan-file-path>`. If the path is missing, empty or unreadable, abort with `Plan file not found or unreadable: <path>.` and stop; that abort fires before the loop and is not a halt. Before the first slice, open the drive's task record (`drive_spine.md` §Stages Intake), or resume the one the plan's header names.

The plan file is the authority for scope: read no prior session transcript or memory snapshot. Verify each load-bearing empirical claim it makes (a file path, a type's existence, a prior-art assertion) before acting on it; one that fails is spine H1. Auto-memory `arch_rule_*` and `gotcha_*` entries and path-scoped `.claude/rules` stay in force: consult them when a slice introduces something the plan did not describe (a new type, authored configuration field or scene or UI element), because the plan bounds what you build and never which design rules apply.

## Slice rows

Read the plan's ordered slices and preserve their dependencies and readiness conditions. The task record's slice rows (`task_record.py slice`) are the execution state (`orchestration` reference `checkpointing.md`).

**Resume and reconcile.** On a `/loop` re-invocation, reconcile against the record's slice rows instead of re-creating the checklist: skip `completed` slices and resume the `in_progress` one. The loop ends when every slice is `completed` and the verification and review checks required for its chain position are green, or when a spine halt fires. On a halt, record the reason on the active slice.
