---
disable-model-invocation: true
---

# `/pr_ready` — Reachability rubric

Read at `/pr_ready` Step 1b before writing the `data-reach` and `wire-reach` prompts, which carry this rubric verbatim. Entrypoint: [`../pr_ready.md`](../pr_ready.md).

## Reachability rubric — the inert-feature hunt

**Named failure mode — the inert feature:** code that compiles, passes the full gate, and never runs, because no authored data and no production wiring ever selects the branch that enables it. Neither `parity` ("is this code right") nor `api-consume` ("is this symbol referenced") asks the question that finds one: the code IS right and the symbol IS referenced — only its *reacher* is missing. Ask "what authored value reaches this branch", never "is this code correct".

**Production corpus = tracked paths outside the test tree and any prototype/throwaway tree the project excludes from production.** A reacher inside either is not a reacher: a test call site that passes the new parameter, and a test fixture that instantiates the new component, are the two shapes that have already shipped inert features past a green gate.

Candidate shapes, all enumerated from the pushed diff:

| lens | candidate shape | the reacher it must name |
|---|---|---|
| `data-reach` | new or changed authored-data field whose default selects behavior — enum, bool, nullable reference, strategy slot | an authored data file setting it to a NON-default value, or the reacher a project step listed in the snapshot; a computed value is INDETERMINATE |
| `data-reach` | new threshold, band, or gate — `MinX`/`MaxX`, any comparison against a tunable field | authored values on both sides, plus what fraction of the authored range reaches each branch |
| `wire-reach` | new parameter on an existing method signature | a production call site that supplies it explicitly (a defaulted parameter compiles at every un-migrated site) |
| `wire-reach` | new type, component, or node the feature needs at runtime | a production scene, resource or config referencing it by class name or ID, or the reacher a project step listed in the snapshot |

One verdict per candidate:
- **UNREACHED** — the probe returned empty. `action: FIX`, `category: bug`, `critical: true`. Word it "no authored reacher found in \<the corpus the probe covered\>", never "dead code": a diff-scoped probe cannot prove global unreachability, and a reader who deletes live surface on this finding has been misled. Put in `new` the authored data that WOULD reach it — file to touch, field, value.
- **NARROW** — the threshold IS crossed, but only by a minority of the authored range (a gate at `MinEnergy = 7.0` against an authored max of `10`). `action: ASK`, `category: bug`, non-critical; give the fraction and both `file:line` values, and make `question` name the design intent the fraction tests (is a minority-range gate intended). Reachable-in-principle and invisible-in-play are different states, and this is the only verdict that separates them.
- **INDETERMINATE** — the selecting value is computed at runtime, produced by a generator, or otherwise not expressible as a literal probe. `action: PLAN` (open: `question` names the unknown and who settles it), `category: bug`, non-critical. Leave it INDETERMINATE rather than upgrading it to UNREACHED for a decisive-looking report.
- **REACHED** — no finding of its own; it goes in the coverage roll-up below with its reacher `file:line` and value.

**Every UNREACHED finding states its probe verbatim in `rationale`** — the exact `git grep` whose empty result IS the claim (e.g. `git grep -n "flavor = 1" -- '*.<data-ext>' ':!Tests/'`). Claude re-runs that command in Step 2; an unstated or unrunnable probe is a coverage gap, open at every rigor. This is what keeps the lens falsifiable, and it is the mitigation for `gotcha_workflow_fanout_search_false_absence`.

A project step may add corpus exclusions or candidate shapes to the snapshot; both prompts carry them beside this rubric.

**Each reachability lens writes its coverage roll-up in the lens-level `report` field**, not as a finding: candidates enumerated, and the REACHED ones listed with reacher `file:line`. A lens that enumerated zero candidates reports that in the roll-up, so "no findings" stays distinguishable from "nothing examined".
