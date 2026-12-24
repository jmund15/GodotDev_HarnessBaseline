---
disable-model-invocation: true
---

# `/session_audit` — Phase 2 context files and lane recovery

Read at `/session_audit` §Shared Context Block, before writing the context file, and at §Missing-lane recovery when a seat's lane is absent from the result. Entrypoint: [`../session_audit.md`](../session_audit.md).

## Shared context block

Write `.claude/scratch/session_audit_<sid8>_context.md` containing:
- The seat's file list from §1b, by path, each marked NEW or MODIFIED
- The [Architecture Philosophy Skill](/.claude/skills/architecture_philosophy/SKILL.md)'s key rules, and the project's testing skill where its stack layer ships one
- auto-memory gotchas for touched domains (semantic search, one facet per query)
- under `/session_end`, the Phase 0 digest's prompt pages by path, so `sa-architecture-sweep` judges the session against the owner's words

`SHORT_PLAN`'s file holds the explicit or task-resolved plan path; include that plan in the architecture seat's must-read list. Without a plan in a standalone audit, it holds `none`. The triggers in the entrypoint's Phase 2 say what `DESIGN_LIST` and `UNIT_LIST` hold.

## Missing-lane recovery

Redispatch a missing lane only when the salvage of the engine spill and transcript names a transient cause, through orchestration's legal route with its original template, model and effort. Under armed `/overnight`, this branch needs no second owner prompt. Save planned and returned IDs and terminal results to `.claude/scratch/session_audit_<sid8>_recovery.json`.
