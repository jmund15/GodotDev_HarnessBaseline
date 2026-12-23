"""A planted registry and ladder for the sidecar launch proofs: `plant(root)` writes both under
`root/.claude/reference`, so no case reads the live roster."""
import json
import os

LADDER = """# Model Ladder

## Role definitions

| tier | work shape |
|---|---|
| `orchestrator` | scoping, dispatching and review |
| `architect` | solution design |
| `executor` | implementation and verification |
| `fanout` | read-heavy and mechanical work |
| `scout` | locate and extract |

## Role guidance

| model | strengths | evidence | intel | deleg | speed | cost | billing | taste | effort | ± |
|---|---|---|---|---|---|---|---|---|---|---|
| alpha | implementation | bench | 5 | 4 | 5 | 2 | Anthropic · plan | 5 | `medium` | + fixture; − fixture |
| gamma | implementation and fan-out | bench | 5 | 4 | 5 | 4 | OpenCode Go · plan | 5 | `medium` | + fixture; − fixture |
| delta | mechanical fan-out | bench | 3 | 2 | 6 | 3 | OpenCode Go · plan | 5 | `low` | + fixture; − fixture |
"""


def model_row(mid, alias, transport, family, roles, order, **extra):
    row = {"id": mid, "alias": alias, "transport": transport, "label": alias, "family": family,
           "version": mid, "lifecycle": "current", "order": order, "costRank": order, "prior": "mid",
           "roles": roles, "effort": {"evidence": "see-ladder"}, "input": ["text"],
           "price": {"cacheHitPer1M": 0.1, "cacheMissPer1M": 1.0, "outputPer1M": 2.0,
                     "currency": "USD", "asOf": "2026-01-01", "source": "fixture"},
           "limits": {"contextTokens": 200000, "maxOutputTokens": 32000},
           "authTier": "open"}
    row.update(extra)
    return row


def transport_row(launcher, cost_model="plan-quota"):
    return {"imageRoute": {"state": "unverified"}, "launcher": launcher, "costModel": cost_model,
            "status": {"state": "available"}, "_limitsSource": "fixture",
            "capacityUnsupported": {"reason": "fixture transport declares no capacity probe"}}


def plant(root):
    """(registry path, data). `HARNESS_MODEL_REGISTRY` then also resolves the ladder beside it."""
    import model_registry
    reference = os.path.join(str(root), ".claude", "reference")
    os.makedirs(reference, exist_ok=True)
    data = {
        "revision": 1, "reviewGroups": {},
        "transports": {
            "anthropic": transport_row(".claude/scripts/anthropic_sidecar.sh"),
            "go": transport_row(".claude/scripts/opencode_sidecar.sh"),
            "opencode": transport_row(".claude/scripts/opencode_sidecar.sh", cost_model="free"),
        },
        "models": [
            model_row("host-exec", "hostexec", "anthropic", "alpha", ["orchestrator", "architect", "executor"], 1),
            model_row("go-exec", "goexec", "go", "gamma", ["executor", "fanout"], 2),
            model_row("go-fan-only", "gofanonly", "go", "delta", ["fanout"], 3),
            model_row("free-fan", "freefan", "opencode", "delta", ["fanout"], 4,
                      price={"cacheHitPer1M": 0.0, "cacheMissPer1M": 0.0, "outputPer1M": 0.0,
                             "currency": "USD", "asOf": "2026-01-01", "source": "fixture"},
                      gate={"minBalanceUSD": 0}),
        ],
    }
    registry = os.path.join(reference, "external_models.json")
    with open(registry, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh)
    with open(os.path.join(reference, "model_ladder_evidence.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(LADDER)
    return registry, model_registry.load(path=registry)
