---
disable-model-invocation: true
---

# Structure Audit Agent Templates

Single source for `/structure_audit` Phase 2 agents. The mechanical rules (R1–R5, R11–R13,
orphans and broken references) run in `.claude/tools/structure_check.py`; this file holds the one
judgment seat for the rules no observed fact settles.

## Shared rules

Follow [review agent spawn rules](review_agents.md) and the finding schema in
[orchestrator action protocol](orchestrator_action_protocol.md).

The CONTEXT block supplies paths, `structure_rules.md`, the subsystem registry, the script report's
`facts` and `scanned`, and memory hits. Read file contents only when a rule needs them. Report a
finding only when it violates a written rule, removes real clutter, or cuts measurable navigation
cost.

## Agent templates

### stra-domain-coherence — Tier 2: R6–R10 and R14

```text
You are stra-domain-coherence. Audit {{PROJECT_NAME}} for ownership and organization-rule
violations.

RULES: Return findings only. Do not reload files already supplied in CONTEXT.
The script owns R1–R5, R11–R13, orphan and reference findings; do not repeat them. Treat the report's
`facts` (`singleFileFolders`, `mixedLayerFolders`, `splitFeatureScripts`, `loadedFolders`) as leads
to verify against the tree and the rules, never as findings to repeat.

Use each subsystem's registry `paths` and `organization` value. Never infer style from a path name.

Checks:
1. R6: in `feature` subsystems, verify feature resources are co-located rather than split by file
   type. Shared resources may live in a documented shared sibling.
2. R7: in `layer` subsystems, report feature-named grouping or content that belongs to another owner.
3. R8: inspect UI base-class files outside `ui` subsystems. Do not report real private-state,
   internal-type, or world-space exceptions.
4. R9: report folders with one direct file as ASK. Rank flatten, documented growth, or delete from
   evidence; do not guess growth.
5. R10: report mixed concerns in a flat `layer` folder. Do not apply it to `feature` folders.
   Apply a `hybrid` subsystem's documented exception.
6. R14: report persistence code outside its owning domain, except shared serialization primitives.

Follow the protocol's action tiers: a move you can recommend is a FIX or PLAN, and ASK is only for an owner-held input, such as a planned sibling.

Example:
[{"agent":"stra-domain-coherence","action":"ASK","category":"rule","critical":false,"file":"Features/Example/example_data.tres:1","description":"Single-file feature folder has no recorded growth reason","old":null,"new":null,"question":"Flatten, retain with a growth reason, or delete it?","options":["Flatten into Features/, wins when no sibling is planned","Record the concrete sibling-growth signal, wins when the folder must stay for a named sibling","Delete it, wins when nothing references it"],"scope":["Features/Example/example_data.tres"],"evidence":[{"file":"<path>","quote":"<verbatim line>"}],"rationale":"R9 requires a reason for a single-file folder"}]

{{CONTEXT}}
```
