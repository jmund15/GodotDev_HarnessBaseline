# Design-Doc Save, Self-Review & Roadmap Mechanics (Steps 6–8)

> Detail layer for [`architecture_brainstorm/SKILL.md`](../SKILL.md) — read at Steps 6–8 while saving the design doc, self-reviewing it and invoking `/update_roadmap`. Each `Step N — procedure` section is the full body of that step; the sections after it carry the detail that body names.

## Step 6 — procedure

**[Shared]** Path tiebreaker + folder-per-topic + frontmatter — [`doc_conventions.md §5`](../../_brainstorm_shared/doc_conventions.md); spawn-placement for child docs — [`§5.1`](../../_brainstorm_shared/doc_conventions.md), applied at Step 1.

Save path: five cases → §*Step 6 — save-path case per spawn placement*.

Frontmatter `phase:` + the `active-brainstorming` → `brainstorming-complete` status transition → §*Step 6 — frontmatter and status values*.

Worklog discipline (architectural commitment → a Part; tactical deferral → worklog) → §*Step 6 — worklog discipline (two-category integrity)*.

**Design doc structure** (At-a-glance opening, section per commitment, Open Questions litmus, roadmap not embedded) → §*Step 6 — design doc structure*.

## Step 6 — save-path case per spawn placement

The save path is fixed by the Step 1 spawn-placement decision. Each placement is a distinct case; never default to the parent folder:

- **Direct-arch invocation** (no upstream cluster routing, fresh topic): `YYYY-MM-DD-<kebab-case-topic>/arch.md`
- **Cluster-scoped** (downstream of `ideas.md` Per-Cluster Routing): `<parent-topic-folder>/arch-<cluster-slug>.md`
- **Same-folder sibling / follow-up** (§5.1 *sub-component* — criterion 1 or 3 fails): `<parent-topic-folder>/arch-<slug>.md` or `<parent-topic-folder>/arch-<slug>-followup-N.md`
- **Deeper-scope submap** (§5.1 *child subfolder*): **`<parent-topic-folder>/<sub-slug>/arch.md` — inside a NEW child subfolder, NOT the parent folder.** The child `roadmap.md` (Step 8 creates it) lives in that subfolder too. Create the subfolder if absent.
- **Cross-cutting sibling folder** (§5.1 all 3 criteria met): `YYYY-MM-DD-<sibling-slug>/arch.md` — a NEW top-level topic folder at the parent's depth.

## Step 6 — frontmatter and status values

Frontmatter `phase: architecture_brainstorm`. Status: **`active-brainstorming`** (in progress) → **`brainstorming-complete`** (all sections finalized, Parts authored and ready for `/update_roadmap`). Whether Parts are all `plan-pending` or mixed is recorded in `roadmap.md`, not here.

## Step 6 — worklog discipline (two-category integrity)

**Worklog discipline (two-category integrity):** the brainstorm doc IS the design deliverable. **Architectural commitment** → a Part on `roadmap.md` (any §6.3 State), owned by this topic folder's roadmap. **Tactical deferral / out-of-scope punt** → worklog ("lift mechanic — revisit post-MVP", no design implications). Never include a "worklog items to add" section listing architecture work surfaced in the brainstorm — that is category confusion.

## Step 6 — design doc structure

**Design doc structure:**
- **At-a-glance opening** — an unnumbered `## At a glance` right after the title: one layman's-terms paragraph (what the player experiences, what is reused vs net-new, how feel-unknown parts get answered) plus a compact bullet list linking each commitment to its section (`[[#3. Architecture]]` heading links). `write_doc` specs for arch docs MUST carry the At-a-glance directives. It states no fact the body does not, and is rewritten when a later section changes what it says.
- Each task the design serves, with its situations and derived values stated per `architecture_philosophy` §Behaviour per situation.
- A section per architectural commitment, including the test plan and (for `plan-pending` Parts) the Step 5 Integration touch points.
- An *Open Questions* section for genuinely-unanswered design **meta**-questions from Step 2 — NOT roadmap Parts, and NOT a parking lot for deferred scope decisions belonging to a named Part. Litmus: *"Does resolving this change what a named Part builds or removes?"* Yes → commit it as that Part's scope or an explicit worklog deferral; No → Open Questions. Parking Part-scoped decisions here defeats the No-orphans check and drops the decision silently at the `/part_drive` brief.
- The roadmap is NOT embedded — it lives in `roadmap.md` in the same folder, owned by `/update_roadmap`.

## Step 7 — procedure

Self-review always runs. Complete §*Step 7 — self-review checklist*: placeholder · contradiction · ambiguity · scope · Parts-authored · no-orphans · seam-ownership · no-speculative-downstream · readiness-gate audit · cohesion audit · integration touch-points audit · architecture quality audit.

**Mode A adversarial pass (drafted design).** When the sizing calls for it (`execution_depth.md` §What each element weighs, its Design challenge row), run [`/architecture_brainstorm_redteam`](../../../commands/architecture_brainstorm_redteam.md) standalone Mode A before the user-review gate; `--auto` runs its bounded generate↔critique↔revise loop. Design-holes fold back into the doc; taste-forks surface as Socratic seeds ([`appetite_invariant.md`](../../_brainstorm_shared/appetite_invariant.md)). It never replaces Steps 2 and 5.

**[Shared] Rationale spot-check** — [`doc_production.md §2`](../../_brainstorm_shared/doc_production.md). **[Shared] User review gate** — [`doc_production.md §4`](../../_brainstorm_shared/doc_production.md).

## Step 7 — self-review checklist

- [ ] **Placeholder scan** — no `TBD`, `TODO`, `<fill in>`, `???`. Resolve or escalate as an open question.
- [ ] **Contradiction check** — no section claiming the opposite of another (*"stamina is a resource"* §2 vs *"stamina is a cooldown"* §5).
- [ ] **Ambiguity check** — every concrete claim carries a file path or class name. *"It uses the existing event system"* is ambiguous; *"emits `StaminaChanged` from the event channel (`Source/Events/EventChannel.cs:42`)"* is concrete.
- [ ] **Scope check** — the doc matches the topic. Drifted? Expand scope (and topic) or trim off-topic sections.
- [ ] **Parts authored** — each with State (§6.3), Deps, Source link into this doc, and (for `plan-pending`) Integration touch points. Parts exist when the sizing calls for them (`drive_spine.md` §Sizing); then at least one is required, because a doc with none does not bridge to implementation or further design.
- [ ] **No-orphans check** — every architectural claim is accounted for as `part_authoring.md`'s authoring procedure requires (a milestone of the one plan stands in for a Part when the sizing gives no Parts). *"The system will use X"* with X uncommitted, unpunted and unabandoned is an orphan — promote or punt it. **Open Questions and Memory-Anchor footnotes are NOT a path forward** for a Part-scoped decision: a deletion/migration/retirement bearing on a named Part but living only there is an orphan.
- [ ] **Seam-ownership check** — for every item scoped OUT to a neighboring or future brainstorm, name the interface **contract** at that boundary and assign an **owner**: a Part on this roadmap, an existing Part on a cross-referenced roadmap (cite it), or an explicit worklog deferral. Deferring to *"their own Parts"* / *"a future session"* is an orphan unless that Part demonstrably exists.
- [ ] **No-speculative-downstream check** — every Part depends only on Parts in this roadmap at `plan-pending` or stronger, or on already-shipped infra. Litmus per *Downstream-of-fork guard*: *"If this Part's upstream session decided differently, would this Part change shape?"* Yes = speculative; remove.
- [ ] **Readiness-gate audit** — for each `plan-pending` Part, verify the readiness criteria actually hold. Any failure ⇒ demote to `arch-pending`, open piece named in Trigger.
- [ ] **Plan-pending cohesion audit** — for every adjacent pair of `plan-pending` Parts, the *Plan-pending cohesion litmus* ran: neighbors that share one behavior, or are thin and coupled, merged, or each kept-split Part states its keep-separate reason.
- [ ] **Integration touch-points audit** — each `plan-pending` Part's touch points (`project_subsystems`) serve its one behavior (criterion 5); a touch point serving another behavior means a split or another Socratic pass before `/update_roadmap`.
- [ ] **Architecture quality audit** (binary, citable — doctrine: `architecture_philosophy` §Orthogonal axis / §Authored-Data Integrity):
    - Every proposed inheritance rung's axis nests inside its parent's axis.
    - No two authored surfaces carry the same value (derive, don't duplicate).
    - Every new authored field selects exactly one concern and is read in every authoring context.
    - Every new required system/provider names its misconfiguration failure mode and loud-failure mechanism (authoring-time warning / throw-at-init / lint) — a bare per-use WARNING is not accepted; every `X.Instance`-style system names its ownership seam (scene-owned / global singleton / lazy).

## Step 8 — procedure

After the doc is saved, the Step 7 user review gate has passed and the user has approved the Parts list, invoke `/update_roadmap` with the saved design doc path (identifies the owning topic folder), the Step 5 Parts list mapped per §6.3, and any Step 1 spawn-placement decision (same-folder / child-subfolder / sibling-folder) for the `Spawned sub-brainstorms` section.

**Multi-roadmap case (`child-subfolder` spawn decomposing an existing parent Part)** — invoke `/update_roadmap` **TWICE in sequence**, once per roadmap edited (parent, then child). In a standalone human-in-loop brainstorm, obtain approval for each proposed publishing batch. In an already-approved `/design_drive`, present both diffs and apply parent then child without a new approval unless reconciliation adds design content beyond the answered taste batch.

| Invocation | Target roadmap | What it does |
|---|---|---|
| **1 — Parent** | `<parent-folder>/roadmap.md` | Transition parent Part to `submap-pending` with Trigger=`"Decomposed into <child-folder>/roadmap.md (N child Parts)."` per roadmap_triggers_mvp.md §6.10. Add `Spawned sub-brainstorms` entry pointing to the child roadmap. Append revision log entry. |
| **2 — Child** | `<parent-folder>/<child-slug>/roadmap.md` (NEW file) | Create child sub-roadmap from roadmap_schema.md §6.1 schema with `parent-roadmap: ../<parent-folder>/roadmap.md`, `scope-level` inherited from parent, fresh `created: <today>` / `last_revised: <today>`. Populate Parts table from this brainstorm's [Author Parts for the roadmap](part_authoring.md#author-parts-for-the-roadmap) output. Cross-roadmap deps use the `(parent) <Part Name>` shape (roadmap_schema.md §6.8). If parent dependencies make the child roadmap's boundaries hard to scan from its Parts table alone, also author `## Cross-roadmap dependencies` (§6.12). |

Invocation 2 is the only authoring path for the child sub-roadmap.

Missing-parent-roadmap path → §*Step 8 — missing parent roadmap*.

## Step 8 — missing parent roadmap

If `/update_roadmap` reports no parent `roadmap.md`, it proposes creating one — confirm and proceed. Initial creation pulls frontmatter from the design doc (`topic`, `scope-level`, `scope` → the roadmap's game-wide or framework scope value). Batch-propose mode and approval are [`update_roadmap.md`](../../../commands/update_roadmap.md)'s.

## Plan-production handoff requirement

When a `plan-pending` Part enters plan production, first enumerate every file to be modified. If the list cannot be bounded ("...and possibly some others"), stop drafting: *"Part scope is unbounded — split or kick back to arch brainstorm with the discovered cross-cutting."* This backs criterion 1 (files-nameable) of the *Part-readiness gate* ([`part_authoring.md`](part_authoring.md)), which can drift between brainstorm and plan time. [`/part_drive`](../../../commands/part_drive.md) halts on an unbounded list (`drive_spine.md` §Halts H2).

| Hard-stopped Part | Move |
|---|---|
| Split lines known | `/update_roadmap split <part> into <a>, <b>` — children inherit gate-resolved States |
| Split lines unknown (or also under-specified) | `arch-rework`, Trigger names the split charter ("identify split boundaries") |
| Under-specified only (size fine) | `arch-rework`, Trigger names the missing piece |
| Inherently user-domain | `user-owned`, Trigger names the user deliverable |

## §7 — surfaces not cited inline

**Not cited inline above:** the project's authoring and refactor skills (invoked AFTER approval, when the design maps to one of these authoring surfaces) · [`agents/doc_before_writing.md`](../../../commands/agents/doc_before_writing.md) (finding the doc that exists, and rewriting it in place) · `obsidian_conventions` skill (wikilinks, heading anchors, vault write locations) · [`execution_depth.md`](../../_brainstorm_shared/execution_depth.md) (the triage this skill feeds).
