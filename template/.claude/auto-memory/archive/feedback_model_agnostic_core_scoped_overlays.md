---
name: feedback_model_agnostic_core_scoped_overlays
description: "Owner's harness mindset: the core stays model-agnostic and optimal for general use; a model- or archetype-specific correction goes only to the models whose evidence shows the failure, so one model's quirk never taxes every model"
metadata:
  node_type: memory
  type: feedback
---

**Rule home:** `instruction_quality` §3 *A correction takes the scope of its evidence*; `/codify` Step 2 gates on it.

**Owner's words (2026-09-22):** keep the harness optimal, (paraphrased) the core stays model-agnostic for general use while still carrying model- or archetype-specific guidance where needed. The examples were hypothetical: GPT may loop more, Sonnet may need more explicit instructions, Opus may drift from orchestration instructions. (paraphrased) do not overcorrect for every model when only one or two models have the issue.

**Why:** a universal rule costs every model context bytes, and it can over-constrain a model that never had the problem. The step orders and round caps that `feedback_prescribe_verification_not_cognition` frees are this cost. A per-model channel costs only the model that needs it.

**Diagnosis first:** if the harness text is ambiguous, the defect is the harness's, and the fix is universal. `gotcha_sidecar_lane_routes_report_through_write_doc` is one: a luna failure whose root cause was ambiguous doctrine. Only clear text that one model still breaks is a model defect.

**Channels:**
- A session driver: `driverNotes` on its registry row or its transport's row (`hooks/session_model_rails.py` prints them).
- Rail depth for a session or a delegate: `railTier` (`detailed`, the default, or `condensed` / `minimal`, whose row's `_railTierComment` names the basis and the observation that reverts it, per the rule home) on the row (`hooks/_model_tier.py`, and `args.__rails` injected into the fan-out engines).
- Delegate selection: the ladder `±` cell.
Every note carries an `evidenceRef`, and `model_registry.py --check` rejects one without it.

Current model pins and rail tiers are live registry/ladder facts, not this 2026-09-22 feedback's standing claims.

Related: [[feedback_one_observation_licenses_a_hypothesis_never_a_scope_decision]], [[feedback_orchestration_skill_model_agnostic]], [[gotcha-long-context-gpt-sessions-cost-by-context-size]].
