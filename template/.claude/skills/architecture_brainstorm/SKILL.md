---
name: Architecture_Brainstorm
description: >-
  Use to design new systems, family contracts or ownership, framework boundaries or architecture-heavy features once candidates exist. SKIP an unpopulated idea space; use idea_brainstorm.
---

# Architecture Brainstorm

> **Scope:** between [`/idea_brainstorm`](../idea_brainstorm/SKILL.md) (*what could exist?*, produces the candidate pool) and plan production ([`/part_drive`](../../commands/part_drive.md), *how do we ship it?*). This skill answers *how should we build it?*. `/doc_full` is post-hoc, written after a system ships.

## The Hard Gate

```
DO NOT INVOKE ANY IMPLEMENTATION SKILL, WRITE ANY CODE, OR
SCAFFOLD ANY PROJECT UNTIL THE DESIGN HAS BEEN APPROVED.
```

Editing code or scenes, scaffolding, or invoking an implementation, authoring or refactor skill before approval — stop. The design doc and `decisions.md` are this skill's own writes.

---

## 1. When to Use

**Strong triggers** — auto-fire: "how would we approach X?" · "should we build Y? what would that look like?" · "let's design X" / "design X" (candidates exist) · "I want to design X but need to think it through" · "design a stamina system for the player" (any new-system request with candidates) · "what would Z look like architecturally?" · "we need a Z system but I'm not sure how to structure it".

**Weak triggers** — ask first ("architecture brainstorm, or brainstorm ideas first?"): "add feature X" (scope 2 or 3+) · "refactor Y" (mechanical or architectural) · "implement the Q system" (depends whether design has happened).

Whether this skill runs follows the sizing and [`execution_depth.md`](../_brainstorm_shared/execution_depth.md) §What each element weighs, its Design (brainstorm skills) row.

**Autonomous alternative — [`/design_drive`](../../commands/design_drive.md):** satisfies the [design contract](../_brainstorm_shared/design_contract.md) through its required artifact gates with free-form process and taste batched to one design-lock gate. Use this skill when the user's taste enters continuously.

---

## 2. When to Skip

The skip cases follow `execution_depth.md` §Fields, Design litmus for settled. When Step 1 surfaces an existing design doc, redirect: *"A design doc covering this exists at `<path>`. Load it and follow `doc_before_writing` discipline."*

---

## 3. Three-Phase Composition

| Phase | Question | Produces |
|---|---|---|
| `/idea_brainstorm` | What could exist? | Idea bank `Status: ideation-complete`; `/update_roadmap` applies Per-Cluster Routing |
| **this skill** | How should we build it? | Approaches with trade-offs; reviewed load-bearing commitments; Parts on `roadmap.md` (roadmap_schema.md §6) that pass the readiness criteria; design doc; `Status: brainstorming-complete` |
| [`/part_drive`](../../commands/part_drive.md) (+ impl) | How do we ship it? | Its brief loads the Part's design verbatim; bounded file list, function signatures, test names, verification commands |

**Handoff invariant:** the user invokes `/part_drive` (or chooses inline implementation); this skill never starts plan production, because `/part_drive` first verifies the Part's design claims against current code.

**Cardinality and flow topology** (forward fan-out, cluster merge, ideation skip, reverse signal via `*-rework`, zero-impl outcome, workshop terminate): [`flow_and_frontier.md §7`](../_brainstorm_shared/flow_and_frontier.md). This skill often produces zero `plan-pending` Parts — the design IS the answer (usage convention, naming standard); §7 covers when that is valid.

---

## 4. Required evidence and artifact gates

**Flags:** `--red_team` (Mode B at applicable decision groups) · `--design_panel` ([Step 4 procedure](reference/socratic_and_approaches.md#step-4--procedure) panel) · `--auto` ([Step 7](reference/doc_and_review.md#step-7--procedure) loop). Flags are owner overrides; the default design challenge runs when the sizing calls for it (`execution_depth.md` §What each element weighs, its Design challenge row). Before using any flag, read [`reference/socratic_and_approaches.md`](reference/socratic_and_approaches.md) §*Flag mechanics*.

Use this index to load the matching procedure when its trigger arises.

| Trigger / need | Required evidence or artifact | Procedure owner |
|---|---|---|
| Topic is ready for design work | Existing-doc check, scoped idea-bank input, and save-path decision | [`socratic_and_approaches.md`](reference/socratic_and_approaches.md) §*Step 1 — procedure* |
| A decision needs clarification | Classified forks in `decisions.md` `## Frontier` | [`socratic_and_approaches.md`](reference/socratic_and_approaches.md) §*Step 2 — procedure* |
| A new type or extension path is proposed | Inventory of existing owners, contracts and consumers | [`socratic_and_approaches.md`](reference/socratic_and_approaches.md) §*Step 3 — procedure* |
| Viable designs need comparison | Trade-offs, live alternatives and one recommendation | [`socratic_and_approaches.md`](reference/socratic_and_approaches.md) §*Step 4 — procedure* |
| Design commitments and Parts are ready for owner review | Reviewed load-bearing decisions, `decisions.md` `## Decided`, readiness-checked Parts, and an approved full Parts list | [`part_authoring.md`](reference/part_authoring.md) §*Author Parts for the roadmap* and *Part-readiness gate* |
| Approved design is ready to persist | `arch.md` / `arch-<slug>.md` at the selected path | [`doc_and_review.md`](reference/doc_and_review.md) §*Step 6 — procedure* |
| Design doc is saved | Self-review checklist and user-review gate | [`doc_and_review.md`](reference/doc_and_review.md) §*Step 7 — procedure* |
| Parts list is approved | Every `roadmap.md` edit applied through `/update_roadmap` | [`doc_and_review.md`](reference/doc_and_review.md) §*Step 8 — procedure* |

**Cross-cutting constraints:** the Hard Gate above · every architectural claim maps to a Part (or a milestone of the one plan when no Parts are admitted), explicit worklog deferral, or abandonment with a stated reason · producer-to-consumer dependencies are preserved · taste-bearing or changed commitments are reviewed before design-lock · the Parts list is approved before `/update_roadmap` ([Step 8](reference/doc_and_review.md#step-8--procedure)).

---

## 6. Anti-Patterns

Refuse the premise and cite the rule. Inline deliberately — a rationalizing agent never opens a file whose trigger is "when rationalizing". Part-authoring rationalizations live in [`reference/part_authoring.md`](reference/part_authoring.md) §*Part-authoring anti-patterns*, which is open during Part authoring.

| Rationalization | Reality |
|---|---|
| "The design is clear enough; let me just start coding" | The Hard Gate holds. Clear decisions make Part authoring fast. |
| "I'll write the code first and document the design after" | That's `/doc_full`, which documents a shipped system. This doc *constrains* the implementation. |
| "Reviewing related commitments together is too broad — approve each one separately" | Step 5 (`part_authoring.md`): group related commitments for review, and obtain approval for taste-bearing or changed ones before design-lock. |
| "Only one approach makes sense here" | [Step 4 procedure](reference/socratic_and_approaches.md#step-4--procedure): constraint-shaped (name the constraint killing the nearest alternative) or under-explored (return to [Step 3](reference/socratic_and_approaches.md#step-3--procedure)). Filler is the invalid third. |
| "Let me implement a small part to see if it works" | That's prototyping. Say so and switch modes explicitly. |
| "The user approved the topic; skip clarifying questions" | They approved the topic, not the shape. |
| "Existing design doc is outdated; start fresh" | Read it, name what's stale, propose updates per `doc_before_writing`. |
| "Greenfield with no candidates — generate ideas inline" | Inline generation skips filter/hone/cluster and loses the idea-bank artifact. Route to `/idea_brainstorm`. |
| "Idea bank exists but candidates feel thin — regenerate here" | Thin bank ⇒ re-run `/idea_brainstorm`'s [`Step 3 — Generation & Curation`](../idea_brainstorm/SKILL.md#step-3-generation--curation-per-cluster). This skill consumes idea-bank output, never replaces it. |
| "I'll hand-edit `roadmap.md` while I'm in the design doc" | [`/update_roadmap`](../../commands/update_roadmap.md) is the single executor for every `roadmap.md` edit. |

---

## 7. Cross-references

**Not cited inline above** (post-approval authoring skills, `doc_before_writing`, `obsidian_conventions`) → [`reference/doc_and_review.md`](reference/doc_and_review.md) §*§7 — surfaces not cited inline*.
