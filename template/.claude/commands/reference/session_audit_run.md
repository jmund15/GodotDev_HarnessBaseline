---
disable-model-invocation: true
---

# `/session_audit` — Phase 2 context files and lane recovery

Read at `/session_audit` §Shared Context Block, before writing the context and checklist files, and at §Missing-lane recovery when a seat's lane is absent from the result. Entrypoint: [`../session_audit.md`](../session_audit.md).

## Shared context block

Write `.claude/scratch/session_audit_<sid8>_context.md` containing:
- The seat's file list from §1b, by path, each marked NEW or MODIFIED
- The [Architecture Philosophy Skill](/.claude/skills/architecture_philosophy/SKILL.md)'s key rules, and the project's testing skill where its stack layer ships one
- auto-memory gotchas for touched domains (single-keyword searches)
- under `/session_end`, the Phase 0 digest's prompt pages by path, so `sa-architecture-sweep` judges the session against the owner's words

Apply `execution_depth.md` §Mandate admission's checklist row before reading shared checklists. For each admitted lens, write only the sections whose checks apply to its changed surfaces to a scratch file, one per placeholder:
- `/.claude/commands/checklists/code_quality.md`: C, D and S → `CHECKLIST_CDS` (`sa-design-semantics`), R and P → `CHECKLIST_RP` (`sa-robustness-performance`), I → `CHECKLIST_I` (`sa-intuitiveness-testability`).
- `/.claude/commands/checklists/test_quality.md`: applicable sections below frontmatter → `TEST_QUALITY_CHECKLIST` (`sa-intuitiveness-testability`).

An unused checklist placeholder's file holds `none`; architecture-, harness- and cross-unit-only rosters need neither checklist.
`SHORT_PLAN`'s file holds the explicit or task-resolved plan path; include that plan in the architecture seat's must-read list. Without a plan in a standalone audit, it holds `none`. The triggers in the entrypoint's Phase 2 name the files for `DESIGN_LIST`, `DOCTRINE_COMMITS`, `HARNESS_HUNKS` and `UNIT_LIST`.

## Missing-lane recovery

Redispatch a missing lane only when the salvage of the engine spill and transcript names a transient cause, through orchestration's legal route with its original template, model and effort. Under armed `/overnight`, this branch needs no second owner prompt. Save planned and returned IDs and terminal results to `.claude/scratch/session_audit_<sid8>_recovery.json`.
