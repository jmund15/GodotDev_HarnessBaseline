# Roadmap.md — Triggers, MVP Checkpoints, cross-roadmap deps, atlas (§6.10–§6.13)

> Cited below from sibling files: §1 in [`existing_doc_check.md`](existing_doc_check.md), §5.1 in [`doc_conventions.md`](doc_conventions.md), §6.2–§6.8 in [`roadmap_schema.md`](roadmap_schema.md).
> `/update_roadmap` computes this file's derived elements in its Step 3 generator run; with no generator, Step 5 computes them by hand.

---

### §6.10 Trigger content semantics (by State)

The `Trigger` field is required for any Part whose State leaves un-resolved work, an external ripeness condition, or a user-deliverable obligation, and a flip to `complete` writes the Part's close record there. Required content varies by State — this table is the single source of truth for every Trigger shape:

| State | Required Trigger content |
|---|---|
| `arch-pending` / `idea-pending` | Inventory + source pointer + out-of-scope. **Canonical format:** `"Produces <output-shape> for <inventory> per <source-section>. Out of scope: <items>."` A deferred Part opens with `Ripens when <condition>.`, because an index may cut a long Trigger short. |
| `workshop-pending` | The user-decision question + a source pointer to the doc section that surfaced it. Inventory / out-of-scope optional but encouraged. |
| `prototype-pending` | The prototype question + the SHAPE of its answer (mirrors `prototypes/<slug>/QUESTION.md`) + a pointer to the `decisions.md` `## Blocked` entry it unblocks. |
| `idea-rework` / `arch-rework` | What changed since the prior phase fired — spec-revealed scope creep, plan-production hard-stop reason, ripening signal that fired, conflicting evidence, etc. The point is to make the "came back" history legible to the next session. |
| `submap-pending` | Relative path to the child sub-roadmap (`<child-folder>/roadmap.md`). That file's existence + Parts table IS the decomposition; no other Trigger field needed. **Canonical format:** `"Decomposed into <child-folder>/roadmap.md (N child Parts)."` |
| `user-owned` | Names the user deliverable concretely (spatial design batch, manual content authoring, taste-driven tuning pass) so the user knows what "complete" looks like. |
| `complete` | The close record `drive_close.md` §Close step 1 produced, written by the flip: `Shipped <YYYY-MM-DD>. Walked: <walk report path> · owner look: <path of the walk's HUMAN rows, or none>`, or `Shipped <YYYY-MM-DD>. Walked: none — no rendered row` only when the plan's Root acceptance table holds no rendered-scenario cell other than `none`, which the validator reads from the plan. For a path, the `Walked:` file exists, opens with `run: source=` and ends with `complete: true` (the report format the project's walk command defines). A flip the owner orders in their own words writes `Shipped <YYYY-MM-DD>. Owner: <their words>`. A Part already `complete` keeps its Trigger. |

**Rationale (`*-pending` case):** Triggers function as the future session's scope briefing — that session's existing-doc check (§1) loads the right context on first call. Inventory + source + out-of-scope is the minimum that prevents silent re-derivation of the design space.

**Rationale (`*-rework` case):** `*-rework` States map to dashed-stroke Mermaid class (signaling "came back" history); the Trigger preserves the WHY across sessions. Without it, the next-session reader sees the dashed stroke but can't reconstruct the gap.

**Rationale + denormalization discipline (`submap-pending` case):** The Trigger is a path because the decomposition IS the artifact — future readers follow the path to find live work. **Denormalize as little child state into the parent as possible.** The bare `(N child Parts)` count is the ONLY child figure permitted in the parent's submap Trigger; the per-state distribution (e.g. `3 complete, 8 arch-pending`) MUST NOT be copied into the Trigger, the §6.6 Spawned-sub-brainstorms entry, or §6.11 MVP claims — it drifts on *every* child Part transition, and the child roadmap is the sole source of truth for child state. Even the bare count drifts when the child splits/adds/removes Parts (rarer, structural); `/update_roadmap` Step 3 emits a parent-staleness warn on those, and a cross-roadmap audit, where the project keeps one, is the periodic catch.

**Consumers:**
- `architecture_brainstorm`'s *Author Parts for the roadmap* procedure — authors `*-pending` and `*-rework` Triggers; its Part-authoring user-owned-question rule applies to `user-owned` Triggers. The `/update_roadmap` invocation handles `submap-pending` transitions when spawn-placement is child-subfolder.
- `idea_brainstorm` SKILL Step 5 — authors `*-pending` Triggers; also `workshop-pending` Triggers for `→ workshop` cluster outcomes.
- `/update_roadmap` Step 3 — emits soft warns for malformed Triggers across every shape in the table above, as a safety net for standalone transitions and hand-edits that bypass each SKILL's authoring gate. A flip to `complete` without its close record is its one blocking Trigger check (`commands/reference/update_roadmap_validate.md` §Trigger content).

### §6.11 MVP Checkpoints (optional, top-level roadmaps ONLY)

For top-level roadmaps whose Parts span enough surface that *operational readiness* (per §6.5 derived views) is hard to distinguish from *playable-milestone progress*, an optional `## MVP Checkpoints` section frames the roadmap as a sequence of playable surfaces — each MVP defined by which Parts MUST complete + what playtest validates the milestone. The authored fields are owned by `/mvp_plan`; `/update_roadmap` recomputes only the derived elements (see *Auto-computation* below). A cross-roadmap index, where the project generates one, may read this section too.

**Roadmap-level applicability — top-level only.** MVPs are authored on TOP-LEVEL roadmaps only — those whose frontmatter has no `parent-roadmap` field. **Sub-roadmaps (per §5.1 *deeper scope* outcome, having `parent-roadmap: ../...` frontmatter) do NOT carry their own MVP Checkpoints section.** Parent MVPs reference sub-roadmap Parts directly (`encounter-extraction Pos 1 (Part Name) complete`, `encounter-extraction sub-roadmap fully complete`, etc.) — never sub-roadmap MVPs.

*Rationale:* MVPs frame *player-facing playable surfaces*. The playable surface emerges at the project level where the player actually experiences the game, not at the subsystem / sub-roadmap level (which is impl-validation territory — that work belongs in test plans, acceptance criteria, and integration touch points within each Part, NOT in MVP-shaped milestones). Two MVP sections in the same brainstorm-topic folder is a category confusion AND a drift surface: readers would have to reconcile "subsystem playable surface" vs "project playable surface" framings that purport to be the same vocabulary at different scopes.

*Enforcement:* `/mvp_plan` aborts when invoked on a sub-roadmap (detects `parent-roadmap` frontmatter, redirects user to parent). The `architecture_brainstorm` skill's Part-authoring MVP recommendation only fires for top-level roadmaps.

**When to author** — top-level roadmaps whose Parts do not themselves express the playable cross-Part milestones. Use an MVP layer when a distinct playable integration surface needs a cross-Part acceptance or playtest; if every Part already names its playtest moment in its own design-doc section, the layer is redundant. Common case: Parts deliver infrastructure that needs to combine into a playable surface.

**Authoring path** — at brainstorm time via the `architecture_brainstorm` skill's Part-authoring MVP recommendation (surfaces the option; does NOT inline-author), or retroactively via [`/mvp_plan`](../../commands/mvp_plan.md). Both paths route the actual authoring through `/mvp_plan` for voice consistency.

**Placement in roadmap.md** — between §6.5 derived views (after `## Ready for you (user-owned)`) and §6.6 Spawned sub-brainstorms.

**Schema:**

```markdown
## MVP Checkpoints

### MVP-N: <short playable-goal label>

- **Goal** — one-sentence narrative of the playable surface this MVP unlocks
- **Validates** — design commitments this MVP exercises in observable behavior
- **Acceptance** — the **cross-Part integration** rubric this MVP verifies: assertions no single Required Part's completion guarantees (named integration tests, multi-Part behavioral assertions, full-scene checks). Do NOT restate per-Part criteria — a Part can't reach `complete` without its own tests passing the gate, so per-Part acceptance rides on the Required-Part check-mark. These cross-Part checks are confirmed at playtest, not auto-computed. Each criterion verifiable without ambiguity.
- **Required Parts** — a **checkbox list, one Part per line**. `/mvp_plan` authors membership (always emitted unchecked `- [ ]`); `/update_roadmap` drives the `[ ]`/`[x]` mark from each Part's State every run (idempotent, both directions); a line that resolves to no Part keeps its authored mark, and `/update_roadmap` warns. Link shape per line — Intra-roadmap: `- [ ] [[#Parts\|<Part Name>]]` (links to the `## Parts` heading; displayed as the Part name). Cross-roadmap: `- [ ] (parent) <Part Name>` plain text (default), OR `- [ ] [[../<folder>/roadmap\|<folder>]] § "<Part Name>"` when a clickable file link adds value. **Do NOT use `[[#Pos N Part Name]]` or `[[../<folder>/roadmap#Part Name]]`** — Parts are table rows, not headings; either shape silently falls through to file-top per roadmap_schema.md §6.2 / §6.8. **Submap-completion references:** prefer `"<sub-roadmap> fully complete"` / `"all child Parts complete"` over copying a count (`"all N Parts"`) — per §6.10 denormalization discipline, the count drifts when the child splits/adds/removes Parts, and the atlas (§6.13) shows the live figure anyway. Likewise, when an MVP cites a specific cross-roadmap Pos (`"<folder> Pos N (<Part>)"`), that Pos drifts on child renumber — the same cross-roadmap audit is the catch.
- **Excluded** — what's deliberately NOT in scope for this MVP (sets boundaries against scope creep)
- **Playtest plan** — **REQUIRED.** Concrete manual verification steps the user runs to confirm the MVP shipped. This is where the **Acceptance** field's cross-Part integration checks are actually verified. **Full content (rubric + operational runbook) is authored in the topic's `playtest.md`** — colocated with `roadmap.md`, one section per MVP (execution artifacts separate from planning docs, per the PRTesting shape); the roadmap field carries a concise summary + wikilink (`→ [[playtest#MVP-N\|MVP-N playtest]]`, with `playtest.md` section headings authored exactly `## MVP-N`). The runbook must name the actual editor surfaces — scene paths, exact `[ExportToolButton]` labels in order, plugin main-screen tabs, launch path — verified against the codebase; a rubric-only plan is an incomplete field. **The launch step specifically carries a stronger bar**: it must either have been executed end-to-end, or be marked `launch UNVERIFIED` in the plan — naming a real path is necessary and not sufficient; the deliverable is a procedure that demonstrably reaches a playable state. For MVPs whose acceptance is fully automated (every criterion a deterministic test, no human verdict), an explicit `Automated-only — no manual surface` declaration satisfies the requirement; an ABSENT plan never does. Where the playtest surface needs authoring (a stacking-frame scene, a demo scenario), the scene is named as a **Checkpoint artifact** below.
- **Checkpoint artifact** — *optional* named deliverable the MVP's playtest depends on but no single Required Part's completion guarantees (e.g., "a hand-authored grant resource" or "a named staging scene"). If the artifact must be authored (scene, data), one Required Part's Trigger carries the deliverable. The `🧪 Ready for playtest` status presumes the artifact exists.
- **Status** — one of `🔨 In progress (X/Y parts)` · `🧪 Ready for playtest` · `✅ Verified`. `/update_roadmap` computes the first two from Required-Part completion (X = complete count, Y = total). Each Required Part reaches `complete` only through its walk (§6.10 `complete` row), so `🧪` already requires the walks. A `🧪` MVP whose Required Parts' close records name an owner-look path carries ` · owner look owed: N (<paths>)`, N counting those Parts, so the taste checks no agent can make reach the owner before they play. A Part walk judges its own Part's tasks, so a journey across Parts would first be walked by the owners. Before the playtest prompt reaches them, the project's agent playtest command walks the MVP's Playtest plan on the default branch, one task per journey its steps make, at typical and large data; its FAILs are repaired first, and the prompt names its report. `✅ Verified` is set ONLY by `/mvp_plan verify MVP-N` after the user playtests. `/update_roadmap` preserves an existing `✅ Verified` unless a Required Part has regressed out of `complete`, in which case it downgrades (a stale ✅ is a lie) and flags the regression in its batch diff. **`🧪` without a Playtest plan is also a lie** — `/update_roadmap` warns when a computed `🧪` MVP has no plan field.
```

**Numbering** — sequential (MVP-1, MVP-2, …). Reflects intended playable-progression order. Two MVPs at the same number is invalid — the number is an identifier, so a duplicate breaks every MVP-N reference. If two are parallel-safe, rename one to break the tie.

**Auto-computation** — scoped. `/update_roadmap` recomputes exactly two derived elements per MVP — the Required-Part check-marks and the non-terminal Status — as pure idempotent functions of the Parts table (the same derived-view discipline as Mermaid / Currently-ready). It does NOT author, validate, or edit the narrative fields (Goal / Validates / Acceptance / Excluded / Playtest). The single piece of *stored* MVP state is `✅ Verified`, owned by the user via `/mvp_plan verify`. Drift is structurally impossible for the computed elements (recomputed both directions every run); the lone stored bit is downgraded automatically on Required-Part regression. Rationale: the milestone *narrative* stays single-owned by `/mvp_plan`; only the mechanical roll-up of Part state crosses over, and only as derived output.

**Revision** — the MVP *narrative* is owned by `/mvp_plan` (refine mode), analogous to how Parts are owned by `/update_roadmap`; `✅ Verified` is set via `/mvp_plan verify MVP-N`. Direct hand-edits work but bypass the revision-log discipline (and any hand-toggled check-mark / Status is overwritten by `/update_roadmap`'s next recompute).

### §6.12 Cross-roadmap dependencies (optional — sub-roadmaps only)

For sub-roadmaps (per §5.1 *deeper scope* outcome), an optional `## Cross-roadmap dependencies` section makes parent-roadmap deps explicit alongside the Parts table. Provides at-a-glance *"what does this sub-roadmap need from above?"* for sub-roadmap readers without forcing them to scan every Part's Deps cell for `(parent)` prefixes.

**Applicability** — sub-roadmaps only. Top-level topic roadmaps have no cross-roadmap deps in the parent direction (their deps go laterally or downward to spawned sub-roadmaps).

**When to author** — a sub-roadmap with parent dependencies when a summary helps readers see them without scanning each Part. Omit when there are no parent dependencies or the Parts table already makes their boundaries easy to scan.

**Placement** — between §6.11 MVP Checkpoints and §6.7 Revision Log. Located here so it serves as a *boundaries* view above the historical log.

**Schema:**

```markdown
## Cross-roadmap dependencies

This sub-roadmap depends on parent-roadmap Parts at these edges:

| Sub-roadmap Part | Depends on parent Part | Notes |
|---|---|---|
| Pos N | (parent) <Part name> | <one-line context — why this dep exists, what it unblocks> |
```

**Mermaid encoding** — parent-roadmap nodes use the `external` classDef (§6.4) + dashed-arrow edges (`-.->` Mermaid syntax). Distinguishes them from local sub-roadmap nodes at a glance.

**Composition with sub-roadmap auto-promotion** — when all sub-roadmap Parts reach `complete`, the parent's `submap-pending` Part auto-promotes (per §6.3). At that point this section's content becomes historical — preserve it for audit trail; don't delete.

### §6.13 Cross-roadmap index (generated)

No roadmap owns the view *across* roadmaps. A project that needs one generates it from every
`roadmap.md` — never hand-edited — and names its generator in its own roadmap command.

**That index is the live home for every cross-roadmap and child-state figure.** A parent roadmap therefore
does not copy child counts or state breakdowns into its own prose (§6.6, §6.10, §6.11) — the reader
gets them recomputed from the child, which is where they are true.
