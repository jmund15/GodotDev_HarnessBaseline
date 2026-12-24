# User-Tasks triggers — the litmus for each kind

Read from SKILL.md §User-Tasks triggers when a candidate item may be user-only. The threshold, the propose-line and the when-in-doubt rules stay in `SKILL.md`.

#### Production art / animation / shader / VFX
- **Litmus:** does the work require an art tool / animation timeline / shader graph? Yes → User-Tasks.

#### Feel-driven tuning / playtest passes
- **Litmus:** is the missing input "what feels good" rather than "what is correct"? Yes → User-Tasks. (Note: "deterministic stat balance" with measurable criteria stays a `design` worklog item, not User-Tasks.)

#### Open-ended brainstorms without a Claude-anchor
- **Litmus:** does "brainstorming this with Claude" produce a design Claude can implement? Yes → `design` worklog item, scope 4, paired Plan doc. No (output is *your* preference, not technical) → User-Tasks.
- **Anti-trigger:** "brainstorm a unified event schema" is technical — Claude can run the project's architecture brainstorm (routed through its idea brainstorm first if greenfield) and produce a design doc. → `design` worklog, NOT User-Tasks.

#### Cross-doc design audits driven by user vision
- **Litmus:** is the missing input *your* intent / *your* taste? Yes → User-Tasks. (Claude can audit *for inconsistencies* — that stays `docs` worklog. But audit *for vision-alignment* requires the user's vision as input.)

#### User-executed Parts (roadmap-resident, distinct from User-Tasks)

Parts on a brainstorm `roadmap.md` whose execution is inherently user-domain (spatial design, manual content authoring, taste-driven tuning) but carry roadmap deps and dependents. Examples: "design 10–15 static prototype floor scenes." Route to roadmap State=`user-owned` (the roadmap pipeline's state vocabulary), NOT `User-Tasks.md` — the Part must stay on the roadmap to preserve the dependency graph.

#### Anti-triggers (do NOT route to User-Tasks on these)
- Technical tasks that *touch* art (e.g., "wire the visuals component to the new ability") — Claude can do this; the art existing is a prerequisite, not the work.
- Bug fixes that *block* feel-tuning (e.g., "fix the shake parameter not respecting amplitude") — the fix is Claude's; only the post-fix tuning is yours.
- Brainstorms with defined technical output ("brainstorm the provider-interface migration order") — Claude tackles those through the project's architecture brainstorm.
