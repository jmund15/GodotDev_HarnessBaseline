#!/usr/bin/env python3
"""Session tier resolution: which rail depth and which `## detailed` sections a session reads.

Resolved at SessionStart from the payload's model id.

The tier is registry data (`railTier` on the model's row in reference/external_models.json), so a
per-model rail depth is an edit there, never here. Fails toward `detailed`: an unrecognized or absent
model, a row with no `railTier` and an unreadable registry all get the fully-spelled-out rails,
because an over-explicit rail costs bytes while an under-explicit one costs adherence. `/clear`
sends a payload with no `model`, which is exactly the case that must not silently promote a session
out of `detailed`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
try:
    import model_registry
except Exception:  # no registry module: every session reads detailed
    model_registry = None

def tier_of(model):
    """`condensed`|`detailed` for a model id or alias. Unrecognized or absent -> detailed."""
    if model_registry is None or not (model or "").strip():
        return "detailed"
    try:
        return model_registry.rail_tier(model)
    except Exception:
        return "detailed"
