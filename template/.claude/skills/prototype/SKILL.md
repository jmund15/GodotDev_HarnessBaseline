---
name: Prototype
description: >-
  Use for an open design fork only runtime behavior can settle (PROBE: throwaway variants on a
  `prototype/<slug>` branch, answer-only), or a closed design needing a usable minimal surface
  while full implementation is deferred (PROVISIONAL: inline, totality-tracked via
  `// PROVISIONAL(<slug>)` + `.claude/prototype_registry.md`). SKIP converged, non-deferred work;
  use `/part_drive` or `/feature_drive`. SKIP measurable engine facts; measure them in the work that needs them.
  SKIP sprite/shader asset authoring; use `sprite_authoring` or `shader_authoring`.
---

# Prototype

> **`prototypes/`** (lowercase, plural, repo root) is this skill's throwaway home. A same-named directory elsewhere in the project may be live production code governed by its own rule file — check before writing, and never write prototype code there.

## Mode fork

First decision:

| Signal | Mode | Where | Deliverable |
|---|---|---|---|
| Question OPEN — a fork turns on how something reads, behaves, or responds at runtime | **PROBE** | `prototype/<slug>` branch; merges only after conversion (§Conversion) | the ANSWER (`ANSWER.md`); the code is throwaway |
| Question CLOSED — full implementation deferred (bandwidth or dependency) | **PROVISIONAL** | the current branch (main / feature / worktree), deliberately shipped | minimal tracked surface + a `.claude/prototype_registry.md` entry |

Provisional carries full production obligations — TDD strict in the Logic domain, gates per `change_control` §Gate cadence — because it is a disposition (architecture deferred), never a quality carve-out.

An engine or runtime fact the agent can measure is not a PROBE: measure it with one bounded job in the work that needs it (`_brainstorm_shared/execution_depth.md` §What each element weighs, its Spike row), because a branch, variants and an owner verdict add nothing to a number.

## Containment

Both modes. Provisional code shipping from `prototypes/<slug>/` uses the two layers below via its registry row; provisional code in production folders is tracked by markers + registry row only (`## PROVISIONAL`).

1. **`main` compiles a prototype slug only where a line names it — `.cs` only.** `{{PROJECT_NAME}}.csproj` permanently carries the blanket exclusion (`<Compile Remove="prototypes\**\*.cs" />` + `<None Include="prototypes\**\*.cs" />`), so an UNREGISTERED prototype `.cs` on `main` cannot compile and so cannot have production callers. Never delete the blanket Remove. A slug that ships provisionally opts back in with its own `<Compile Include="prototypes\<slug>\**\*.cs" />` — one reviewable line per slug, never a widened glob. An opted-in slug is fully live and CAN have production callers; those callers are its retirement cost and go in its registry Surface column. Scenes are not compiled, so a `prototypes/**/*.tscn` or `.tres` on `main` is fully live regardless, and registration there is by directory placement.
2. **`main` cannot commit a prototype file whose slug is not registered, whatever its extension.** `.claude/hooks/prototype_containment_guard.py` (git's commit-msg hook) refuses a commit that adds or edits a path under `prototypes/` while HEAD is not a `prototype/*` branch, unless that slug carries a non-`absorbed` row in `.claude/prototype_registry.md` as the commit holds it (staged, or already in HEAD); a deletion passes. Default-deny: an unreadable or absent registry allowlists nothing. It fails open by design (detached HEAD, a failing `git` call, nothing staged), and a merge or a cherry-pick passes it.
3. **Work happens on `prototype/<slug>`.** That branch's FIRST commit adds the slug's `<Compile Include>` line, so the prototype compiles and runs there. A branch carrying no registered slug is never merged — park it and leave a pointer. A branch whose slugs have CONVERTED to provisional surfaces merges normally (§Conversion).

**A slug that ships stays at `prototypes/<slug>/`.** Promotion does not relocate it: the path is the free signal that the code is still provisional, and both layers key off the registry row, not the location.

*Consequence of 1 + 2:* a REGISTERED slug's `.cs` gates like any other, per `change_control` §Gate cadence.

## Probe flow

### 1. State the question

Write `prototypes/<slug>/QUESTION.md`: the question, plus **the shape of its answer** — "a number", "one of three enum values", "yes/no". A prototype whose answer shape you cannot state is not yet scoped; sharpen it before building.

The file carries two inventories that feed the triage and set the verification obligations (§4b):

- **Design forks** — every semantic choice the design does not settle (for example, whether a transition fires only after a threshold). Ask each via `AskUserQuestion` at question time; a guessed fork is a shipped bug.
- **Seams** — every production surface the probe drives, plus the host scene's authored wiring and the frame order between driven surfaces. The seam list is the verification scope; a probe naming no seams needs none.

### 2. Pick the branch and the host

| Branch | Question it answers | Examples |
|---|---|---|
| **MODEL** | Does this model produce sane outcomes? | combination resolution shapes, an HSM transition graph with reachable dead states, data-model expressiveness |
| **FEEL** | Does this read and respond right? | movement, camera, input response, timing, telegraph readability, juice |

Both branches are **C#** — Godot forbids a GDScript file inheriting from a C# script, so a GDScript prototype cannot extend the component/state classes it must integrate with.

**MODEL-vs-Logic discriminator.** If a test can assert the answer without the running game, the question is Logic-Domain — write the failing GdUnit4 test instead (faster, keepable). A MODEL prototype is warranted only when sane-ness is a runtime judgment: performance, emergent behavior, or how the model reads in context.

**Host inside a real gameplay scene** — real entities, real runtime pipeline. An isolated `prototypes/<slug>/prototype.tscn` only when nothing plausible hosts the question; in isolation every variant looks fine.

### 3. Build variants — one probe, or a comparison fork

Different *approaches*, not tuned constants — a constant sweep is a tuning pass. A **comparison fork** ("which approach?") gets one variant per structurally different approach the owner would really choose between; a **viability probe** ("does this one read/feel right?") gets exactly one, sharpened by the `[Export]` tuning loop. If you cannot name how a second variant would differ structurally, you do not need it. Switch variants via an `[Export]` enum on the prototype root.

### 4. Surface the state on both channels

- **Human** — a `CanvasLayer` overlay showing the state that drives the feel judgment.
- **Agent** — `JmoLogger`, never `GD.Print`, even in throwaway code: `analyze_godot_logs` parses only the former. Tag lines `[Subsystem][PROTO-<slug>]`; composition and cleanup: `logging_methodology`.

  Prototypes INVERT the production logging rule (`rules/csharp_patterns.md`: log state changes, not state) — here the log IS the instrument. Two constraints:
  - **Gate it behind an `[Export]`.** Verification pass on, feel pass off — per-event logging costs framerate and buries the log.
  - **Emit `key=value` data, never prose.** `variant=Wide hits=5 misses=0` is verifiable at a glance.

### 4b. Prove it runs before handing it over

Before handing over, the prototype must have been OBSERVED executing its own mechanism. "Built and imported" is never the handover bar. Read `reference/probe_verification.md` before handing over: it holds the verification obligations and the table of how a probe gets to execute at all; the open forks and seams in `QUESTION.md` set how many apply.

### 5. Write scenario runners

Named scripted sequences that reset to a known state before running; without them a variant comparison is not reproducible.

### 6. Capture and park

`prototypes/<slug>/ANSWER.md` — the verdict **and the question it settled**. Bank it in the topic's `decisions.md` `## Decided` per `roadmap_schema.md §6.3` (a roadmap-borne answer then re-routes the Part via `/update_roadmap`); the real Part's plan pins it under `Constraints` citing the `ANSWER.md` path. Commit to `prototype/<slug>`, leave the pointer on the `prototype-pending` roadmap Part (worklog entry only when no Part exists), and stop.

## Extraction

Probe-mode only; provisional surfaces already live on the working branch.

Main-worthy changes authored on a probe branch are extracted to main per-commit. The branch itself is never merged **while its slugs remain probes**. Once a slug converts, §Conversion replaces this route.

| Main-worthy — extract | Never extracted |
|---|---|
| production bug fixes discovered during the probe | the probe code itself — never lift the branch's code |
| harness/memory/doctrine writes (auto-memory, MEMORY.md, worklog mirrors, skills) — including `/session_end`'s | tuning constants |
| incidental production-quality fixes unrelated to the probe | the verdict's design consequences (route via design→TDD) |

**Discipline on the branch:** commit main-worthy work in its own commit at discovery time, never mixed with probe commits — a single-concern commit extracts with `git cherry-pick <sha>`, a mixed one forces a hand-port. The containment guard's advisory names non-prototype staged paths so the loss is visible.

**Extract at session end, before parking:** cherry-pick single-concern commits onto main; hand-port mixed ones; an extracted `.cs` fix gates like any main commit (`change_control` §Gate cadence). Record the extraction in `ANSWER.md`.

## Conversion

A probe answered its question, the owner wants the surface kept rather than rewritten, and full implementation is deferred. The slug converts from PROBE to PROVISIONAL **in place** and its branch merges — the third route, distinct from extraction and promotion. Conversion is the owner's call, never the agent's.

**All five before the branch merges — PROVISIONAL's entry checklist, applied per slug:**
1. **Registry row** naming the condition that retires the slug, with a Surface column listing its files AND its production call sites.
2. **`<Compile Include>` allowlist line** per converted slug in `{{PROJECT_NAME}}.csproj` — one reviewable line each, never a widened glob. The blanket `<Compile Remove>` stays.
3. **`// PROVISIONAL(<slug>)` markers** on every converted `.cs`.
4. **Probe scaffolding retired** — debug overlays, self-checks, per-tick logging, key handlers, and any edit the probe made to shipped host content.
5. **Gates apply as normal** — TDD strict in the Logic domain, gates per `change_control` §Gate cadence.

The path stays `prototypes/<slug>/`. **A slug that does NOT convert stays a probe**; §Extraction still governs its branch.

## PROVISIONAL

A closed design shipped deliberately minimal because full implementation is deferred, by bandwidth or by dependency. The surface must be usable in ongoing work, and its later absorption mechanical rather than forensic.

**Entry checklist — all five before authoring:**
1. **Minimal surface.** The smallest thing that works; no speculative seams, no generality for an unpromised future.
2. **Markers.** A `// PROVISIONAL(<slug>): <one-line boundary>` header on each provisional `.cs` file.
3. **Registry entry** in `.claude/prototype_registry.md`, committed in the same commit (enforced: `.claude/hooks/prototype_containment_guard.py` refuses a commit whose staged markers have no entry).
4. **Condition.** A named roadmap Part OR an explicit user trigger — ask the user when neither exists; an entry without one is invalid. Named Part is the strong default (`feedback_deferred_feature_stays_tracked_as_part`).
5. **Gates.** TDD strict in the Logic domain; gates per `change_control` §Gate cadence.

**Marker rules.** Marker prose must avoid the FULL session_audit 1.5a merge-blocker alternation (`deferred|TODO|FIXME|follow-up|follow up|stub|not yet wired|no-op until|placeholder`; `PROVISIONAL` itself does not collide). The marker is disposition metadata, the justified exception to comment-discipline default-none (`CLAUDE.core.md` §Core Code Conventions); marker lines carry no other commentary. Markers are `.cs`-only: a provisional `.tscn`/`.tres` is tracked by the registry entry alone.

**Boundaries.** Provisional is not the probe auto-stop tripwire; tests and persistence remain production obligations. Asset-maturity gates still bind. Any project-owned production directory that resembles `prototypes/` remains outside this skill; resolve it through `skills/project_subsystems/SKILL.md`.

**Shared-tree discipline.** Pathspec commits, never `git add` + `git commit` on a shared tree; commit the registry entry with the code — untracked files can silently vanish (`gotcha_concurrent_session_hazards`).

**Enforcement boundary.** The totality hook sees `.cs` markers only; a scene-only provisional surface's registry obligation is author-discipline plus the promotion sweep below.

## Promotion

Provisional → production. The condition is met, or the surface must grow beyond minimal.

**Route by shape:**

| Situation | Route |
|---|---|
| Owning Part exists (plan-pending or further) | `part_drive` / `part_execute` — the Part's plan absorbs |
| No Part, architecturally loaded | `/architecture_brainstorm` creates the design home, then `part_drive` |
| No Part, small and resolvable in conversation | `/feature_drive` ships the production replacement; no roadmap home at all |

The prototype skill never authors design docs — one authoring path (`arch_rule_one_authoring_path_across_spawn_sources`).

**Checklist every promotion plan must carry:**
1. **Sweep.** Grep `PROVISIONAL(` repo-wide, `.claude/worktrees/` excluded (the Grep tool skips them via .gitignore; state the exclusion — a raw-grep variant sweeps peer checkouts, `gotcha_nested_worktree_defeats_path_containment`) → surface inventory; cross-check every slug against the registry. Marker-without-entry or entry-without-markers is a finding (`arch_rule_fallback_visible_to_every_honourer`).
2. **Verify shipped state before drafting.** `git log --all -- <path>` — the surface may already be shipped and committed (`gotcha_plan_pending_part_already_shipped`).
3. **Full design.** The provisional code is an INPUT to the production design, never the seed. Domain split applies; TDD strict in Logic.
4. **Replace or absorb.** The production change either absorbs the provisional files (with a parity audit) or deletes them in the same change — never orphans them beside the real system. Every deletion step verified against `git log --all -- <path>` (known-failure catalog #19).
5. **Close-out.** Registry entry → `absorbed` with the Part/PR ref; marker sweep returns 0 (same worktree-excluded scope as step 1).

## Iteration cost

C# needs a rebuild per change, and building while the Godot editor is open is blocked, because it can strip scripts from resources the editor holds (`hooks/editor_live_build_guard.py`). Put every feel-tunable value behind an `[Export]` so the running scene absorbs the tuning loop, and batch structural edits into one rebuild.

**Inline by default — no fan-out in the loop.** Only the human playing the build produces the verdict. Optional second opinion: when the verdict is judgment-heavy, dispatch ONE independent critic lens (QUESTION.md + screenshots + `[PROTO-<slug>]` logs) to test whether the evidence settles the question.

**Log-first — after a playtest, mine the log before diagnosing.** Every fix starts from `/analyze_godot_logs` on the playtest log (CLAUDE.md Logs are Truth). Copy the configured Godot log to a stable project-local artifact before another worktree or gate run can replace it.

## Guardrails

**Probe guardrails.**

- **A prototype branch goes stale.** If the playtest surfaces a defect that smells already-fixed, check `git log main` FIRST and merge main in rather than re-implementing — then re-import (`pwsh -NoProfile -File .claude/scripts/engine_run.ps1 -Exec python3 .claude/scripts/engine_import.py . --require-import --timeout 360 --wait 360`) and re-verify the class cache before judging.
- **Scope litmus.** Split the probe if building it requires answering a second question.
- **Recurrence breaker.** When a playtest round reproduces a defect an earlier round fixed, instrument the mechanism (§4b) before another fix, per `debugging` §The Recurrence Law.
- **Auto-stop tripwire.** Wiring real persistence (`.tres` authoring, registry entries, save state), or generalising for a case you might want later — you have stopped prototyping. Adding a test is the tripwire only for a test that would SURVIVE parking: a permanent suite pinning the prototype's behavior treats the design as settled. The drivers §4b mandates for an open-fork or multi-mechanism question are the exception.
- **Handover bar is "observed running", not "compiles".**
- **The deliverable is an answer, never a patch.** Promoting a probe to PRODUCTION reruns the normal design→TDD path as a rewrite; never lift the branch's code. Conversion to a PROVISIONAL surface is the one route that does ship it (§Conversion).

**Provisional guardrails.**

- **Condition is mandatory.** Ask the user; never assume a trigger.
- **Markers and entry land atomically.** Same commit — the totality hook denies the rest; anything it passes (a merge, a cherry-pick) is the promotion sweep's backstop.
- **Gates are never carved out.**

## When not to prototype

| Instead of a prototype | Do this |
|---|---|
| Logic-Domain question — the project's Logic-Domain subsystems, math, data structures | Write the failing GdUnit4 test — faster, shows full state, keepable. |
| Design already converged, no deferral | Implement it — `/part_drive` or `/feature_drive`. |
| Design converged, full implementation deferred, surface usable now | PROVISIONAL mode — ship the minimal tracked surface; never a probe branch. |
| Full implementation deferred, no usable surface needed now | No prototype at all — track the deferral as a roadmap Part (`feedback_deferred_feature_stays_tracked_as_part`). |
| Known root cause | `debugging`. |
| Prototype-grade sprite, shader, or UI asset | `sprite_authoring` / `shader_authoring` — they own the render→screenshot→critique loop. |
| "Prototype the whole feature" | No natural stopping point — it becomes the production build by momentum. Split until one question remains. |

## Cross-references

- `.claude/prototype_registry.md` — the provisional-surface totality record.
- `architecture_brainstorm` — files a `prototype-pending` Part on an ungrillable feel-fork; the one-line answer returns as a resolved fork.
- `_brainstorm_shared/design_contract.md` clause 7 — the carve-out letting a feel-unknowable fork exit the Hard Gate as `prototype-pending`. PROBE-only; a provisional surface is post-design-lock implementation.
- `_brainstorm_shared/roadmap_schema.md` §6.3 — Part-state vocabulary. `prototype-pending` is PROBE-scoped; the registry is the provisional tracking layer and no new roadmap state exists.
- `logging_methodology` — `[PROTO-<slug>]` composition + cleanup grep.
- `.claude/hooks/prototype_containment_guard.py` — probe containment (commit-time; on a prototype branch, a note naming the non-prototype paths — `## Extraction`) and provisional totality (commit-time).
- Any project rule governing a same-named production directory — unrelated to this skill.
