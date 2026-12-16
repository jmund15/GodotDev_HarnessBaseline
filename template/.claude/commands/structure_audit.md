---
disable-model-invocation: true
allowed-tools: Write, Bash(pwsh -NoProfile -File .claude/scripts/verify.ps1:*), Bash(python3 .claude/tools/structure_check.py:*), Bash(python3 .claude/tools/lens.py:*), Bash(python3 .claude/tools/post_check.py:*), Bash(git ls-files:*), Bash(find:*), Bash(ls:*), Glob, Grep, Read, Workflow
description: Audit project layout, ownership, framework boundaries, and resource references.
---

Audit the full {{PROJECT_NAME}} tree against
[`structure_rules.md`](../skills/architecture_philosophy/structure_rules.md). The audit is advisory and
read-only until the user approves one action tier.

`tools/structure_check.py` decides the mechanical rules (R1–R5, R11–R13, orphans and broken
references) over the files git lists. One judgment seat reviews R6–R10 and R14, the rules no observed
fact settles.

## Arguments

- No argument: the script runs every mechanical rule, then the judgment seat reads the report.
- `--quick=references`: run the script's reference mode only (`--refs`); no seat.
- Any other argument: stop and show the valid forms.

A completed clean run is a no-op. On resume, reuse a complete report, context artifact, and Workflow
result whose source hashes still match; otherwise rebuild only the stale artifact.

## When to run

The user starts a full audit; run the full audit after broad structural work. Quick mode answers a
rebase, class rename, or file move, and `/clean_pull` runs the script's reference mode after a pull
that renames or deletes a `.cs` file (or moves a submodule pointer). No drive close or other
automatic trigger starts an audit.

## 1. Run the mechanical check

```bash
python3 .claude/tools/structure_check.py --out .claude/scratch/structure_audit_<sid8>_report.json
```

The script scans the files git lists (tracked, plus untracked files git does not ignore) and prints
one line per finding. Exit 0: clean. Exit 1: findings. Exit 2: it could not check (a missing or
malformed registry or `adaptation.json` input, a failed git listing, or an empty framework root);
report what it named and stop, because exit 2 is never clean.

The report's `findings` use the finding schema with a `rule` key; `facts` and `scanned` carry what
the report and the judgment seat need. Exceptions are `adaptation.json` `structure_exceptions` rows
(`{path, rule, reason}`; an R13 row may add `namespace`); never edit the script to silence a rule.

For `--quick=references`, add `--refs` to the same call; its report has no seat facts. It skips step 2
and goes to the report with the script's findings.

## 2. Judgment seat

Read [`structure_audit_agents.md`](agents/structure_audit_agents.md). Assemble its one template with a
shared CONTEXT containing:
- the project root;
- the report path, its `facts` and `scanned`;
- `structure_rules.md` in full;
- the full machine-readable subsystem registry from
  `.claude/skills/project_subsystems/SKILL.md`: it supplies R12 ownership and the folder organization
  style, so never build a second folder-style map;
- memory hits, when loaded: semantic-search auto-memory for `structure`, `organization`, and
  `framework boundary`.

Write the CONTEXT block to `.claude/scratch/structure_audit_<sid8>_context.md` and substitute
`{{CONTEXT}}` with a line naming that file. It is the seat's must-read entry: pass it as the seat's
`mustRead` (`agents/review_agents.md` *Seat coverage contract*).

Pin the seat to `stra-domain-coherence` and its `seat_tier` (`python3 .claude/tools/lens.py index
structure_audit` lists it), and set its effort through `orchestration` §5 *Effort*, with
`mustRead: [<must-read entries>]`.

Pass the job through `/delegate` as one `kind: reviewer` job (`commands/delegate.md`). Do not replace a denied fan-out with direct
Agent calls. Verify that the job returned and that its record names the intended model. A
null or missing result is incomplete, not clean.

## 3. Report

Apply [`orchestrator_action_protocol.md`](agents/orchestrator_action_protocol.md) to the script's
`findings` and the seat's findings together:
1. preserve and group findings across sources using source IDs. A shared location is not identity:
   retain every original and contributor. Consume the result per protocol Step 1.5 before presenting;
2. sort critical first, then FIX, ASK, PLAN, then category;
3. show the report's `scanned` counts and finding counts by action and category;
4. rate the result:
   - `APPROVE`: no surviving finding;
   - `APPROVE WITH NOTES`: worst surviving finding is non-critical;
   - `REVISE`: any critical finding. The worst surviving finding sets the rating, never the count.

Add notes only for a cross-source pattern that changes the next action. Do not turn a missing agent,
unreadable input, or zero-engagement scan into a clean verdict.

## 4. Apply approved actions

Ask once before applying tiers. Then process FIX, ASK, and PLAN in order.

- Before a move, rename, or delete, find inbound path, basename, UID, and source references.
- Use `git mv` for moves. Update all references in the same change.
- A delete with any inbound reference becomes ASK.
- Apply the approved FIXes through the protocol's standalone fold: a blob subject whose `files` are each
  FIX's `file`, with path FIXes per [`review_fold.md`](agents/review_fold.md) and each FIX's `new` path
  declared in `--new-paths` at the snapshot. The reference search for a moved `.cs`/`.tscn`/`.tres` file
  includes its UID (from the `.cs.uid` or the resource header) beside the old basename.
- After the approved FIX batch, run the drive-close scope run once, not per fix:
  `.claude/scripts/verify.ps1 -Scope <domains of the moved files>`, the row `change_control` §Gate cadence
  gives for drive close. `dotnet build` alone is not this check: it passes while a serialized `.tres`/`.tscn`
  reference is broken.
- Walk ASK findings one at a time. An answered folder-restructure ASK is applied by a refold over its id,
  the same path-FIX rule.
- Apply a resolved PLAN from `options[0]` on the tier approval, after the protocol's Step 4 ratification.
  An open PLAN gets its decision from the user, then routes through the project's normal planning flow.

Do not change behavior. **Substantive only:** apply `orchestration` §8's finding filter, and report what
`structure_rules.md` codifies or what reduces measurable navigation friction. Do not audit inside
third-party or reusable-framework roots. Do enforce R11 at the framework boundary.
