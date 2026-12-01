#!/usr/bin/env python3
"""PreToolUse(Workflow): deny until the dispatch doctrine is in context; deny an inline script that types its own evidence.

model_ladder_gate.doctrine_check names each unmet doctrine (the orchestration skill, the ladder: read
in full, or printed as the slice of each tier the call pins) with its load route; both are observed
state that skill_load_marker, post_read_dispatch and `model_registry.py for-role` record, and a
compaction clears them. The route and pin those documents inform stay the agent's.
The Agent tool is denied in settings.base.json, so no Agent call reaches this hook.
The size line is a step before the call: `/delegate` runs `tools/dispatch_size.py`.

This hook reads no brief. A delegate holds no Workflow or Agent tool (orchestration §0), so a brief that orders
a fan-out cannot run one, and the child's missing tool is the floor. What a launch can check from facts is the
job's declared `runs`: `/<name>` for a slash command, whose `allowed-tools` grants the job's kind must hold, and
no kind holds Workflow or Agent. `tools/tool_profiles.operations_refusal` decides it for the Workflow hook
(`workflow_provider_guard.declared_operations_refusal`) and the sidecar fan-out alike; this hook has no part in it.

An inline or uncommitted script whose schema types its own `evidence` property denies: the claims
verifier reads `evidence` as the evidence contract (workflow_authoring.md: a findings script embeds
EVIDENCE-SSOT), so every such claim returns UNCHECKED after the run has spent its agents. A committed
script under `.claude/workflows/` or `.claude/scripts/` is outside this check; its contract is
test_native_caller_contracts.py's census, and graders there use a free-text `evidence` field.

CHANNEL: hookSpecificOutput.permissionDecision=deny naming every unmet precondition (own evidence schema,
doctrine) in one reason; additionalContext for notes; exit 0.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _checkout_root  # noqa: E402
import model_ladder_gate  # noqa: E402
from _dispatch_pins import script_blobs  # noqa: E402

UNVERIFIABLE_REASON = (
    "Dispatch check could not read its input; the call is allowed without that check. "
    "Repair hooks/dispatch_mechanism_guard.py if this repeats."
)


def _call_root(payload):
    """The checkout this call runs in: the harness root its `cwd` lies in, else `CLAUDE_PROJECT_DIR`, else None
    (this checkout's). A session started in one checkout and run from another (a worktree) carries the first in
    `CLAUDE_PROJECT_DIR`, so the scripts it ships are the call's checkout's."""
    found = _checkout_root.call_root(payload)
    root = str(found) if found is not None else os.environ.get("CLAUDE_PROJECT_DIR")
    return os.path.realpath(root) if root else None


REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OWN_EVIDENCE_RE = re.compile(r"""\bevidence['"]?\s*:\s*\{\s*['"]?type['"]?\s*:""")
OWN_EVIDENCE_REASON = (
    "Dispatch denied: {label} types its own `evidence` schema, so the claims verifier can check none of "
    "its claims and each returns UNCHECKED. Dispatch the pinned jobs through `/delegate`, which owns the "
    "jobs-file format and the paying plan, and hands the jobs placed on this session's plan to `dispatch.js` "
    "(orchestration section 0). A hand-written script is for an engine neither the fan-out nor `dispatch.js` "
    "provides (skills/orchestration/reference/workflow_authoring.md); the claims fence a job "
    "returns is reference/evidence_contract.md."
)


def own_evidence_hit(payload):
    """The label of the first inline or uncommitted script whose schema types `evidence` itself, or None. A
    script is the call checkout's committed script when it sits under that checkout's `.claude/workflows` or
    `.claude/scripts`, the tree the call and its scriptPath belong to."""
    path = str((payload.get("tool_input") or {}).get("scriptPath") or "")
    committed = None
    if path:
        root = _call_root(payload) or os.path.realpath(REPO)
        full = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
        if full.startswith(tuple(os.path.join(root, ".claude", d) + os.sep for d in ("workflows", "scripts"))):
            committed = os.path.basename(path)
    blobs, _incomplete = script_blobs(payload)
    for label, text in blobs:
        if label != committed and OWN_EVIDENCE_RE.search(text):
            return label
    return None


def _deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def _advise(context):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": context,
    }}))


def _call_tiers(payload):
    """{tier: the pin labels that need it} for the tiers the call's pins declare or imply, else None (the gate then
    asks for the full ladder). Loaded only when the full ladder Read is absent, since workflow_provider_guard is the
    heavier import."""
    try:
        import workflow_provider_guard
        return workflow_provider_guard.call_tier_consumers(payload)
    except Exception:
        return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        _advise(UNVERIFIABLE_REASON)
        return 0
    if payload.get("tool_name") != "Workflow":
        return 0
    notes = []
    reasons = []
    own = own_evidence_hit(payload)
    if own:
        reasons.append(OWN_EVIDENCE_REASON.format(label=own))
    doctrine, fault = model_ladder_gate.doctrine_check(payload, tiers=lambda: _call_tiers(payload),
                                                       embed_slice=True)
    if doctrine:
        reasons.append(doctrine)
    if reasons:
        _deny(" ".join(reasons))
        return 0
    if fault:
        notes.append(fault)
    if notes:
        _advise("\n".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
