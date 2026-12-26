# Existing-doc check (§1)

> §7 and §8, cited below, are in [`flow_and_frontier.md`](flow_and_frontier.md).

---

## §1. Existing-doc check (FIRST step in both skills)

**Rule:** Before any other procedure step, establish what already exists. This section is the **spec** — the asks that must be answered and why each needs its own surface. [`/explore`](../../commands/explore.md) is the **execution**: it dispatches them as parallel lenses with explicit pins, an evidence contract, and a falsifiable-empty guarantee.

**Required asks, and the lens that owns each** (roster + trigger rules: [`explore_agents.md`](../../commands/agents/explore_agents.md)):

| Ask | Why it needs its own surface | Lens |
|---|---|---|
| Does a brainstorm/design doc already cover this topic? | The vault is the design source of truth; a covering doc makes brainstorming-from-scratch duplicated effort | `exp-design-source` |
| Which memorialized gotchas and `arch_rule_*` invariants bear on it? | Memory lives in `.claude/auto-memory/`, which no vault digest can see | `exp-memory` |
| Does an existing family, authored field or strategy slot already own the concern? | Families live in code, not docs — and this is the ask whose silent failure produces a parallel abstraction | `exp-prior-art` |

The `architecture_brainstorm` skill's Socratic-and-approaches Step 3 procedure still owns the full abstraction inventory; `exp-prior-art` at §1 time surfaces an obvious owner early enough to reshape the topic. Lens selection and evidence reuse follow [`explore_agents.md`](../../commands/agents/explore_agents.md) §Lens Roster & Trigger Rules. For `/idea_brainstorm`, prior-art records existing ownership without constraining idea generation.

**Dispatch:** `/explore` with `TOPIC` = the brainstorm topic. It evaluates triggers and reports UNCOVERED dimensions explicitly — an empty result from a lens that never ran is flagged rather than read as "nothing exists".

Three asks stay inline, because none earns a lens:

1. **Skim `git log --oneline -- <relevant paths>`** to establish the topic's current state.
2. **If the dossier names a relevant existing doc:** read it and route through §1.1. An autonomous design drive resumes or extends the covering doc within its authorized scope; owner-held forks still use its owner stop. In an interactive brainstorm, offer that route to the user and wait for their choice.
3. **List the open PRs and unmerged branches** of every repository the topic reaches, a shared library's consumers included, and give the list to every survey job. An absence or a pick read only from the checked-out tree misses work already built there.

### §1.1 Resume from an existing doc

Resume procedure depends on the doc's `status:` frontmatter, matched after stripping any `-vN.M` revision suffix (`brainstorming-complete-v1.2` matches `brainstorming-complete`). In an autonomous design drive, the status identifies settled evidence and open work; continue under the caller's design contract rather than switching to an interactive brainstorm.

| Status | Resume action |
|---|---|
| `ideation-active` | Resume mid-procedure in `/idea_brainstorm`. Read the doc's existing cluster surveys; pick up at the next cluster or at user-flagged open questions. |
| `ideation-complete` | Idea bank is settled: hand off to `/architecture_brainstorm`, unless a `rerun` routing, an `idea-rework` Part or a request for more ideas reopens a cluster in `/idea_brainstorm` (set `status: ideation-active`). |
| `active-brainstorming` | Resume mid-procedure in `/architecture_brainstorm`. Re-read any open Parts on roadmap.md with `*-pending` / `*-rework` state; treat their Triggers as Socratic seeds. Don't restart from scratch. |
| `brainstorming-complete` | Doc is approved; check the topic-folder `roadmap.md` for Parts. If `plan-pending` Parts exist, user likely asking for IMPLEMENTATION — redirect to [`/part_drive`](../../commands/part_drive.md), which owns plan production (`flow_and_frontier.md` §7), or the relevant authoring skill. If all Parts are `*-pending` / `*-rework`, the next session is the corresponding brainstorm phase per State (`arch-pending` → `/architecture_brainstorm`; `idea-pending` / `idea-rework` → `/idea_brainstorm`). If the roadmap predates the current skill state, route via §1.2 (stale-roadmap remediation) instead. |

**The frontier outranks the status.** A topic folder whose `decisions.md` has a non-empty `## Frontier` resumes from those entries whatever the doc's `status:` — the status row above then picks the procedure, not the starting point. Read `decisions.md` before the design doc (§8).

### §1.2 Stale-roadmap remediation

A `brainstorming-complete` doc whose `roadmap.md` predates the current skill state — e.g., `plan-pending` Parts with empty / boilerplate Trigger, or Part names following an older naming convention — is not safe to resume from directly. Re-run the `architecture_brainstorm` skill's *Author Parts for the roadmap* procedure against the existing design body before any new Parts land.

**Procedure:**

1. Read the existing design doc (treat as approved input — Steps 1–4 of the arch SKILL are skipped).
2. Cover PR-grouping, consolidation, user-domain ownership, readiness, cohesion, downstream-fork, single-concern ownership, Trigger, integration touch points, and API/Test Pin. Define candidates before readiness, decide readiness before writing Triggers, and validate the resulting Parts before `/update_roadmap`; otherwise choose an order that exposes the relevant fork first.
3. Hand the resulting fresh Part list to `/update_roadmap` (it replaces the stale Parts table in a single batch diff).

**Why this exists:** Parts authored under an older sizing axis (pre-consolidation-litmus, pre-downstream-of-fork guard, etc.) inherit the wrong shape silently. Re-importing them into the current skill state without re-gating bakes the prior axis into the new roadmap.

**Search and reading discipline:**

- Run the multi-store sweep through `/explore`, never inline: its evidence contract and UNCOVERED-dimension reporting are required.
- Route each ask to the lens that owns it per the table above; the design-source lens never answers a memory or code-family ask.
- Bulk reads follow the `read_files` contract in `ai_worker_model_guide.md` and the user `CLAUDE.md` *Local worker*.
