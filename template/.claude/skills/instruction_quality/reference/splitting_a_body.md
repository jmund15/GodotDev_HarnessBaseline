---
decision: a triggered body is at its re-attach cap, or a change moves rule text out of a body or a reference
reach:
  - path: .claude/commands/*.md
  - path: .claude/commands/checklists/*.md
  - path: .claude/skills/*/SKILL.md
---
## Splitting a body

A triggered body (a skill's `SKILL.md`, a command) is split by decision moment, never trimmed. A reference or a layer moves text only where the text still reaches its reader at its decision: a prose pointer ("read X before Y") leaves that to the reader's diligence, so it never counts as the text's delivery.

**Decision moments.** The harness observes different facts before each decision takes effect.
- **Moment A:** an observable call commits the decision and nothing specific precedes it (a launch, a `git worktree remove`, a new-file Write).
- **Moment B:** content is authored before its committing call (a brief, a jobs file's rows, a review spec). The artifact's write is observable and precedes the call.
- **Moment C:** no observable call precedes the decision (whether work becomes a job, how to size it, how to judge a design).
- **Moment D:** an observable event precedes it (reading a job's output, a compaction).

**What a body keeps**, and nothing else:
1. **Moment C rules.** Each is a rule unit: one decision, its trigger, one non-obvious clause and its reason.
2. **A rule unit for each Moment A and B decision in its domain.** The unit lets the agent decide before any artifact exists and covers the launch no precursor precedes. The reference holds procedure and edge cases and arrives at the precursor.
3. **One index line per delivered reference:** its `decision:` and its delivery, such as "Which rows a job lists: `reference/dispatch_rows.md`, injected when a jobs file with rows is written." The line says the text will arrive and asks no reading.
4. **Nothing a tool prints or applies, and nothing another layer states.** No restatement of a delivered reference beyond its rule unit.

**Redundancy is a fact test.** A line is redundant only when its other copy is delivered at the same moment or earlier: the same body, a companion of the same gated load, a key whose precursor precedes the decision, a rail, or a tool's output at that call. Whether the copy exists and whether a key covers the decision are facts the census reads. Whether the copy states the same decision is a reviewer's judgment (`reference/reach_declarations.md` §Proving a split, step 4). "The reference already says it" is the author's judgment of a pointer and passes none of these.

**The move at the cap.** When an addition would carry a body past `SKILL_REATTACH_CHARS` (`hooks/_hook_state.py`), take these steps in order and stop at the first that makes room:
1. **Judge the addition.** It adds a decision or sharpens one; a sharpening edits the existing line. Every decision addition receives the focused audit, and one that adds a new decision rather than sharpening an existing one records its reason.
2. **Remove only the §6 classes** (redundant, stale, duplicated, narrative, unreachable, obvious-negation, friction, overfit), with redundancy judged by the fact test above. Never remove a load-bearing rule to balance bytes.
3. **Move a keyed cluster out** (Moments B and D, and path-keyed decisions) to a reference with a `reach:` key, leaving its rule unit (B) or index line (D). Take the rarest-faced cluster first, by the census, because it saves the most bytes for each reach kept.
4. **Move text whose readers are a narrower layer** to that layer: drive-only text to the drive's stage files, editor-only text to the editing owner.
5. **Move a cluster of the body's own rules into a companion unit.** When only Moment C rules, rule units and index lines remain, divide them by decision moment and move a whole cluster (one or more decisions, at most one unit) into a companion of the same gated load. The hook injects it at every load and after every compaction that keeps the body, so no rule loses its reader. The client does not re-attach a companion, so it does not count against the re-attach cap.

An ungated body has no load the harness can attach a companion to, so step 5 does not exist for it. Its keyed clusters still move (step 3); what stays is diligence-bound until the owner rules on a gate.

A split preserves required obligations and reachability, not the original rule count, and keeps each complete rule with its evidence. No edit trims text to meet a byte count.

**When a split is due.**
- A file the re-attach cap does not bind is reviewed when it passes `load_census.py` `OVERSIZED_THRESHOLD`, which the close report's size readout lists: its next editor, or `/session_audit --hot-set`, applies the test that a typical invocation needing less than half of a body is a body to split.
- A re-attached body meets the cap tests (`test_skill_bodies_under_reattach_cap.py`, `test_hook_state_compaction_keep.py`, `test_instruction_quality_split.py`), whose failure names this move. Its early signal is a proxy: `load_census.py` prints each such body's headroom and its median growth over the last 20 commits that grew it, and a body whose headroom is below that median is a split candidate, because the next typical addition crosses the cap. The proxy decides nothing alone (H1): the body's next editor judges it, and the owner's yes admits it as a trigger.
