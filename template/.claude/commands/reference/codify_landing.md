---
disable-model-invocation: true
---

# `/codify` — landing details

Read at `/codify` §Step 6 to decide and word a retirement trigger, amend running jobs the rule rules wrong, state the baseline status of a touched path, and record the pass. Entrypoint: [`../codify.md`](../codify.md).

## Retirement trigger

**A landing that compensates a named model weakness is a registry driver note, not a retirement marker.** Placement and the `weakness` and `removeWhen` fields follow `instruction_quality` §3. `tools/rule_retirement.py` lists each note's `removeWhen` for the [rule-removal ablation](codify_text_probe.md#rule-removal-ablation).

**Otherwise, record a retirement trigger only when the rule can become wrong for a named reason.** With no known invalidating condition, write no marker, omit the report row, and write no permanence label; never invent a generic "architecture/model changes" trigger.

A trigger goes in `retire_when:` in the memory file's frontmatter, or a `<!-- retire-when: ... -->` or `<!-- basis: ... -->` comment on the line below a rule landing in a command, skill or `rules/` file. Name the condition that would make the rule wrong, in this order:

1. **Evidence**, when the rule rests on thin evidence or reasoning and the reversing observation is a count the escape log, yield log, review ledger or task records hold: `<!-- basis: thin|reasoned; reverses-if: <the observation, in prose>; review-when: <source> [<field>:<value>]... since:<YYYY-MM-DD> >= <N> -->`, grammar in `tools/rule_retirement.py`'s docstring. Write it only when that observation is nameable. Evidence is the only kind that fires on a real state change.
2. **A prose usage condition in the file**, when the rule's real failure is its own use and no log observes the usage — "re-check this once three checklists have been authored under it". No marker: a marker here is decoration.
3. **`review-by: YYYY-MM-DD`**, only when nothing observable applies. A date says the rule may be stale, never why; it is the last resort, not the default.

**Reach differs by location.** SessionStart evaluates `review-by` dates in `rule_retirement._review_scope` (CLAUDE.md, `rules/**`, top-level `auto-memory/*.md`). Evidence-marker due scanning covers supported `.claude/` Markdown. Put staleness that should prompt a review on an always-loaded surface; a command rule whose condition is usage takes the prose usage condition.

`tools/rule_retirement.py` evaluates them, `/autolearn` proposes the retirement once one fires, and a trigger no kind matches (`claude >= X`, `tool:<name> absent`, `load_census budget` and `model-rule` are retired kinds) is reported as malformed — it retires nothing.

CLAUDE.md and a `rules/` file may carry one file-level `review-by` comment covering every rule in the file; the always-loaded bundle is paid every session, so per-rule comments would grow it. An evidence marker is per rule.

## Recording the pass

Record the pass, landed or not, unless `/autolearn` records it as a packet row: `python3 .claude/tools/autolearn_outcomes.py record --date <YYYY-MM-DD> --session <id> --target <home path> --signal <the choice that went wrong> --recommended apply --outcome applied|recorded --fix text|reach|tool|hook|remove|none --reason <why this fix; for a repeat, why the earlier one failed> [--held-if <the Held-if line, if any>]`. `/autolearn` reads that line later, so an observation left out of the row has no reader. A `recorded` row prints the earlier rows nearest its signal, by shared words and paths, of any date, target or outcome. A listed `declined` row is the owner's ruling against a fix for that choice, and it holds while its reason and signal do ([`autolearn`](../autolearn.md) *Packet outcomes*). Judge same-choice from them and from Step 0 item 5's search by the choice, since a same choice in other words is not listed. When one is the same choice, the row just written wrongly recorded a first slip: run Step 6 on the repeat and record its landing, naming that row in `--reason`.

## Running jobs

A landed rule reaches only jobs launched after it: a running job still works from the brief it launched with. After the landing, check each of this session's running jobs against the rule, and amend each one whose brief the rule rules wrong now (`orchestration` reference `integration.md` §While a job runs). The amendment quotes the rule and names what it changes in that job's work, because a job that finishes on the old brief returns work the rule already rejects. A job whose brief the rule does not touch gets nothing.

## Baseline status

Target's `baseline.lock.json` row has `status: tracked` → it is shared doctrine (`instruction_quality` H14 and `/sync_baseline`). Flag for `/sync_baseline` classification, and check whether a companion new file must upstream in the same operation — a cite pushed without its target dangles in every consuming project. A memory cite is exempt: it is an evidence pointer, consumers adopt memories only by offer, and the citing rule states its load-bearing sentence itself.
