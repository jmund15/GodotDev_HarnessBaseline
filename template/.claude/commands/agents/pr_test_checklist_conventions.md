---
disable-model-invocation: true
---

# PR Test Checklist Conventions

<!-- Single source of truth for commit classification, document template, and checkbox writing guidelines. -->

## 1. Commit Classification Procedure

### Include (gameplay-affecting commits)

| Prefix | Condition |
|--------|-----------|
| `feat(*)` | Any new feature |
| `fix(*)` | Changes runtime behavior |
| `refactor(*)` | Changes observable behavior |

### Exclude (non-gameplay commits)

| Prefix / Pattern | Reason |
|-------------------|--------|
| `test(*)` | Automated test changes only |
| `docs(*)` | Documentation only |
| `chore(meta)` | Meta/config changes |
| `chore(tests)` | Test infrastructure |
| Commits touching ONLY `Tests/`, `.claude/`, `skills/`, `docs/` | No runtime impact |

### Verification

For each commit, run `git diff-tree --no-commit-id --name-only -r <hash>` to confirm it touches runtime files (`.cs` outside `Tests/`, `.tres`, `.tscn`).

### Domain Classification

Reference [PR Classification](pr_classification.md) for domain classification rules (Logic, Gameplay, Data, Meta, Jmodot, Mixed). Only Gameplay, Data, Jmodot, and Mixed commits produce checklist items. Pure Logic commits are covered by TDD.

## 2. Section Grouping Rules

### Scope Extraction

Parse conventional commit format: `type(scope): description`
- Extract `scope` as the grouping key
- If no scope, derive from primary file path

### Merge Heuristics

The rows below are stack-generic and apply to any Jmodot game. A project's own content-scope
rows come from `adaptation.json` `content_scopes` — each `{scope, paths, checklist_section}`
maps a commit scope (or one of its owning paths) to the section it merges into.

| Related Scopes | Merged Section |
|----------------|---------------|
| `AI`, `steering`, `movement`, `BT` | AI & Movement |
| `perception`, `sensor`, `obstacle` | Perception & Avoidance |
| `VFX`, `visual`, `animation` | Visual Effects |
| `HSM`, `state`, `transition` | State Machine |
| `UI`, `dashboard`, `debug` | UI & Debug |

### Target Range

One section per scenario a tester stages separately. Merge sections a tester would play in the same run, and combine thin scopes into a broader category.

## 3. Document Template

The reader is a playtester with no session context. Everything above the appendix is written for them; everything an agent measured goes below it. A plan carries an operational runbook that stages each scenario, not only a rubric of what to judge.

```markdown
# PR #{N} — {Plain title}

**What you are testing:** {one plain paragraph: what the player sees or does that is new. No file names.}
**Branch:** `{branch}` · **Worktree:** `{worktree path}` · **Updated:** {YYYY-MM-DD}
**Source head:** `{full head OID}` · **Merge-base:** `{full merge-base OID}`

---

## Before you start

1. Open the worktree above in Godot.
2. Open `{scenario_scene}` and press **Run Current Scene** (F6, the clapperboard button). {One sentence: what boots and what they see.}
3. {Any one-time stocking or positioning step.}

Things to know:
- {Max 4 bullets. Only facts the tester needs before the first section. Plain words.}

---

## 1. {Feature, as the player would name it}

**What changed:** {one or two plain sentences: what the player notices, not the mechanism.}
**Numbers:** {optional: the values the tester compares against.}

**Do this:** {numbered steps, or one line, ending in the action that puts the subject on screen.}

- [ ] {What the tester sees or does, with the expected outcome.}
- [ ] {…}

**Your notes:** 

---

{repeat numbered sections}

---

## Game feel
<!-- Only when the branch adds or reworks a player-facing system — §6. Reflective prompts. -->
- [ ] **{Prompt}**
  - _answer:_

---

## Progress

| Section | Done |
|---|:-:|
| 1. {Feature} | |

---
---

## Appendix — agent evidence (not needed to play)

### Coverage map
| Section | Subjects reached |
|---|---|
| 1 | {every entity, scene, `.tres`, component the section's route reaches — the reachability lens reads this} |

### Change coverage
| Source | Disposition | Evidence / route |
|---|---|---|
| {manifest ID} | {manual / automated / deferred / not-player-visible} | {route, proof/gate, blocker+re-entry, or concrete reason} |

### Boot observations
{date, machine, launch route, log path, positive engagement lines, error count; then the warning-group table}

### Could not verify
{what a headless run cannot exercise, and why}

### Deferred items
1. **{Item}** — {reason: missing prerequisite, no route, not wired}

### Known issues
| Issue | Severity | Notes |
|---|---|---|

### Changelog
| Date | Changes |
|---|---|
```

### Template Rules

- Standard markdown only. Checkboxes sit under `##` headings, never inside callouts or tables.
- **No callouts above the appendix.** `[!info]`/`[!note]`/`[!warning]` blocks are where mechanism prose accumulates; the tester's path uses **What changed / Numbers / Do this** lines instead.
- **Name a key once, with its button.** "Run Current Scene (F6)" and "Run Project (F5)" on first use; never a bare F5/F6 before that.
- **No file names in the tester's path** unless the tester must open that file. Subjects, scenes and resources live in the appendix Coverage map, one row per section, so the `playtest-artifact` review mandate can still audit reach.
- **Agent evidence is below the appendix line, always.** Boot observations, could-not-verify, deferred, known issues and changelog never sit between the tester's sections.
- **Every numbered section ends in a `**Your notes:**` line**, left blank for the tester: why a box stays unchecked, or what they saw beyond the boxes. UPDATE keeps the tester's text verbatim; `/pr_pipeline` Phase 3b's feedback loop reads it as reported issues.
- **A checkbox is a fact or it is not a checkbox.** An unverified headline goes to *Could not verify*; the checkbox text itself carries no `(unverified — …)` tag.
- A section with no route has no checkboxes; its items go to Deferred items naming the artifact that would reach them.
- Feature sections are numbered from 1. `Before you start` is always first; `Progress` closes the tester's half.
- `python3 .claude/tools/playtest_checklist_lint.py --shape-only <doc>` checks the shape (appendix present, no callouts/subjects/bare keys/inline-unverified above it). Run it only for an explicit shape audit; live reports use the source invocation and `accounted N/N` receipt.
<!-- retire-when: review-by: 2027-03-15 -->

## 3a. Live-source ledger and reverse coverage

Every consumer resolves the exact base and head OIDs before it lints, so the receipt binds to a frozen pair rather than a moving branch:

```bash
gh pr view <N> --json baseRefName,headRefName,headRefOid
git fetch origin <baseRefName>
git fetch origin pull/<N>/head
python3 .claude/tools/playtest_checklist_lint.py --repo <repo> --base "$(git rev-parse origin/<baseRefName>)" --head <headRefOid> --emit-manifest <doc>
```

The base is the fetched `origin/<baseRefName>` tip, the side GitHub diffs against. `baseRefOid` can lag the base tip when the branch merges the base in, so it can count the base's own merged-in changes as PR units.

Require the recorded head to match and the output to contain `accounted N/N`. A stale or missing receipt, a missing source unit, a duplicate disposition, or invalid typed evidence is a critical finding. Pure Logic/Data/Meta changes may report source receipt N/A only when the live-source manifest has zero player-visible units. The route/scenario and boot checks stay separate: artifact presence does not substitute for source reconciliation.

The generator freezes a manifest before it reads an existing checklist with
`playtest_checklist_lint.py --repo <repo> --base <base> --head <head> --manifest-only`. The manifest records
`baseOid`, `headOid`, `mergeBase`, a complete full-OID commit index, and one stable source unit per
commit-path change affecting the effective runtime/data diff. Unit IDs are normalized
`change:<full-oid>:<posix-path>` values; an effective path owned only by a merge resolution gets a
`path:<posix-path>` unit. A changed gitlink remains one paired-repository unit with old/new OIDs and its
nested range. Commit and unit arrays are ordered lexically and are not bounded by the prior document. The
final document run adds `--emit-manifest <doc>` and must be green.

An option with no authored reacher fails unless it is a deliberate extension point. In that case, an `### Option coverage` row `| \`<option id>\` | optional-override: <reason>, \`<TestClass>\` |` cites a class from that option's manifest `tests` list. That list holds the test classes under `Tests/` whose file mentions the option's class and member.

The appendix ledger is the one-way source-to-disposition record:

```markdown
### Change coverage
| Source | Disposition | Evidence / route |
|---|---|---|
| {manifest ID} | manual | Section {N}; Coverage map row {N}; playtest-scene route |
```

Every manifest ID appears exactly once. The only dispositions are `manual`, `automated`, `deferred`, and
`not-player-visible`. A manual row names an existing numbered section and its Coverage-map route; an
automated row names a tracked proof or gate; a deferred row names a blocker and executable re-entry
trigger; a not-player-visible row gives a concrete reason. Ambiguous checked content from a pre-ledger doc
is `legacy-unmapped` and blocks publication until a human maps it.

Reverse coverage is a separate check: every tester-facing checkbox maps back to the section route and its
source unit, while every source unit still needs the ledger row above. Checkbox totals, artifact presence,
and the last changelog date never substitute for source reconciliation. A clean run emits the unconditional
`accounted N/N` receipt and re-resolves `headOid` before reporting.

## 4. Checkbox Writing Guidelines

### Philosophy

This checklist is for a **designer playtesting the game**. Every checkbox should describe something you **see, feel, or interact with** in-game.

### What Makes a Good Checkbox

- Describes **observable positive behavior**: what the game DOES, not what it doesn't break
- Uses concrete values from the code: "Entity pauses 1-3 seconds between wander cycles"
- **Names only subjects its section's Route reaches.** Every enemy, ability, encounter, item, NPC or level feature the checkbox names is in the Pre-Test Setup subjects table or bound by the section's `[!note] Route`. A subject with neither is not a checkbox; it is a Deferred Item naming the missing artifact. "Test for X" with no reproducible path to X is the defect this rule exists to stop.
- **Compares only what the render layer shows.** A Route that reaches the subject does not mean the screen carries the number. Before a checkbox asks the tester to see a difference in a quantity, open the script that draws it and confirm the value reaches the pixels. A bar scaled by `current/max` cannot show a raised maximum. A widget hidden at full cannot be compared at spawn. A fixed-duration clock cannot show a stat that only changes the rate. When the render collapses the value, move the check to the section's **Numbers:** line or a named console line.
- Is independently verifiable in a single action or observation, **with what the bench hands the tester in one cheap staging.** A check that needs a rare or costly state (for example frame-precise timing) or that pins deterministic code behaviour is proven by an automated test instead and becomes an `automated` ledger row; the tester keeps what only play can judge.
- **Is true at the source head.** Before writing a behaviour claim, open the code or data that produces it (the `.tres` value, the condition, the scene export) and cite that `path:line` in the appendix. A claim with no producing line is not written.
- The section's **Do this:** line asks for the minimum quantity that shows the check, or states why more are needed.
- **States what is true; it never gives an instruction.** The action and every variation of it live in the section's **Do this:** line. A checkbox opening with a verb ("Hit several enemies around the arena. Each number appears…") has absorbed the route and now reads as an action and an expected result together. Lint R8 flags it.
- Describes the expected outcome, not the implementation

### What Does NOT Belong

- **A failure the tester would report unprompted.** A crash, a console error, a frozen enemy: each costs a line predicting something the tester finds alone, and a section of them reads as a list of things that are supposed to be broken. Keep a negative check only where the failure is **easy to miss** (a one-frame pop, a subtle flicker, a stale value one screen deep) and the line names that condition. Pruned on update per §5.
- **Internal implementation details**: "BB key `Entity_Threatened` set to true" — the tester can't see BB keys
- **Code correctness**: "Method returns SUCCESS" — that's TDD's job
- **Inspector/data audits**: "Verify `_penaltyMaxWeight = 5.0` in Inspector" — put these on the section's **Numbers:** line or in the appendix, not as checkboxes
- **Mechanism prose**: "the key-space merge re-keyed `environment_max_health` to `ability_max_health`" — the tester cannot act on it. **What changed** says what they will notice; the mechanism, if it matters, goes to the appendix
- **Session-only context**: "no F6 route on this branch", "fixed on main after this branch was cut" — a reader after the merge cannot interpret it. State the working route as fact; the history goes to the Changelog

### Good vs Bad Examples

| Bad (verbose/pointless) | Good (gameplay-focused) |
|-------------------------|------------------------|
| "No `NodeConfigurationException` errors" | "Entity spawns and begins wandering immediately" |
| "BB key `Entity_Scurried=true` set" | "After fleeing, entity returns to wandering" |
| "Console shows `Entity: Ready`" | "Both entities are alive and moving on scene load" |
| "Verify `_maxTurnRateDegrees = 180.0`" | "Entity arcs into turns smoothly, full U-turn takes ~1 second" |
| "`OnCollected` event fires" | "Entity visibly grows after eating an item" |
| "The buffed turret's health bar starts visibly higher" | "At summon the console reads `maxHP=25`; the plain turret reads `maxHP=20`" |
| "No `JmoLogger.Error` messages" | *(not a checkbox at all — see **What Does NOT Belong**)* |

### Quantity Rules

**The unit is the route, not the heading.** One **Do this:** line stages one scenario, and that scenario holds the checks one staging of it can show. A heading block whose checks need a different staging has more than one scenario in it: split it into a second **Do this:** under its own `###` heading rather than lengthening the list.
- A thin section merges into the run it is played in.
- **A block carrying any ticked box is exempt from the split** — §5 freezes the structure of a checked section, so the split is not available and the finding could never be cleared. History wins the collision. Split it after the playtest closes, prune it under §5 *Never Do* (b), or leave it. A frozen block that UPDATE mode grows is a prune job, not a split job.
- **Re-check these quantity rules when a playtest report shows a block too long to test in one staging or too thin to catch a defect.** A calendar date is not the condition: these rules go wrong when they are applied and ignored, not when time passes.

### Placement Rules

- Checkboxes go under `##` or `###` headers — **never inside callout blocks**
- Callouts (`> [!info]`, `> [!note]`) are for context, setup instructions, or data values the tester should be aware of — but these are reference info, not checkboxes
- Sub-items (indented bullets without checkboxes) are fine for clarification

### Categories of Checks (in priority order)

1. **Behavioral**: "Entity flees away from the player when threatened" — the core gameplay loop
2. **Feel/polish**: "Movement is smooth with gentle arcing turns, not jerky snapping" — subjective quality
3. **Interaction**: "Use an ability near the entity, it immediately bolts in the opposite direction" — cause and effect
4. **Visual**: "Entity grows visibly larger after consuming each item" — observable state change
5. **Edge case**: "When surrounded by threats on both sides, entity enters cornered state" — boundary behavior

## 5. Stale Value Detection

When running in UPDATE mode, scan existing checkbox text for patterns that reference concrete values:

| Pattern | Example Match | How to Verify |
|---------|---------------|---------------|
| `= X.X` | `ForgetTime = 3.0` | Read the referenced `.tres` file |
| `radius X` | `radius 4.0` | Read the `.tscn` scene file |
| `weight X.X` | `_penaltyMaxWeight = 5.0` | Read the `.tscn` or `.tres` |
| `~ N units` | `~8-unit radius` | Read the export value in code or scene |
| `X seconds` | `3.0 seconds` | Read the duration export |
| `count >= N` | `count >= 4319` | Read `Tests/regression_baseline.json` for current committed baseline |

### Update Procedure

1. Extract the file path or resource name from the checkbox text
2. Read the current value from the source file
3. If changed: update the checkbox text with the new value
4. Add a changelog entry noting the stale value correction

### Never Do

- Never uncheck a checkbox that was previously checked
- Never remove a checkbox — only update its text or add new ones. **Two carve-outs, on UNCHECKED boxes only:** *(a)* its subject is one the §2g reachability gate cannot route — rewrite it under a route, or move it to Deferred Items; *(b)* **prunable** — it restates a claim an earlier checkbox already makes, names a failure the tester would report unprompted (§4), or tests a subject outside its section's own change. Record every prune in the Changelog. Update mode is the only pass that may shrink a doc, so without (b) a scenario can never come back down from 11 checks to 6.
- Pre-Test Setup is regenerated from the project's current playtest-scene runbook on every run; it carries no history
- Never change the section structure of checked sections (reordering breaks mental model)

## 6. Game-Feel & Fun-Factor Audit (Optional Section)

A qualitative pass appended when a branch **introduces or substantially reworks a player-facing system** — new ability archetype, enemy, level area, progression hook, or core-loop change. **Skip** for pure fixes, tuning, refactors, or tooling branches; they don't shift the play experience enough to warrant it.

These are **reflective prompts, not verification checkboxes** — the exception to Section 4's observable-only rule. The tester answers each in one sentence during play; a prompt that surfaces a real gap gets logged to the Worklog (`/worklog`, future-scope route), referenced by branch + date. This routes the audit into the existing carry-forward loop rather than a separate ledger.

### Prompt Categories

| Category | Prompt |
|----------|--------|
| **Opening** | The first minutes of a fresh session, before the player's first real decision — does it pull you in, or is there a confusion / dead-air moment? |
| **Core-loop feel** | Each step of the game's core loop — is it satisfying alone, and does the loop carry momentum? |
| **Emergent variety** | Do combinations of the new system's parts feel distinct, or recolors of one effect? Any surprise combination this session? |
| **Escalation arc** | The difficulty ramp — a spike that reads as unfair, or a lull that reads as boring? Is there a "keep going" pull? |
| **Return pull** | After a session or run ends, a concrete "one more go" pull (currency, unlock, open curiosity)? Smallest change that would strengthen it? |
| **Polish postponed** | List the known-rough items the owner should judge in this playtest — name the smallest slice that would address each; the rest go to the Worklog. |

### Placement & Format

- One `## Game Feel & Fun Audit` section, appended **before** the Summary Matrix — never per-feature.
- Each prompt is a checkbox (checked once answered) followed by an indented `_answer:_` sub-bullet.
- Include one checkbox per applicable category above; drop a category that the branch doesn't touch (e.g. no progression change → skip return pull).
