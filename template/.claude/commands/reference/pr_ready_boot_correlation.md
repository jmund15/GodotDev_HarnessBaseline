---
disable-model-invocation: true
---

# `/pr_ready` — Boot-warning correlation

Read at a `/pr_ready` project step (`adaptation.py get pr_ready`) that boots the project, after the boot's `analyze_godot_logs.py` summary returns, to classify each warning group. Entrypoint: [`../pr_ready.md`](../pr_ready.md).

## Diff correlation — what makes a boot warning a finding

A pre-existing warning in a subsystem this PR never touched is noise for this PR; a warning naming something the PR changed is a finding. Build the correlation token set Claude-side from the frozen Step 0 diff:

- changed `.cs` basenames plus the type names declared in them
- changed `.tres`/`.tscn` basenames plus their `script_class` values
- the `[Subsystem]` log prefixes emitted by changed files: `git -C "$ROOT" grep -hoE "\[[A-Za-z]+\]" -- <changed .cs paths>`

| verdict | condition | tier |
|---|---|---|
| CORRELATED | a distinct group's text contains any correlation token | **critical** (`critical: true`): quote the group verbatim with its count and name the token that matched |
| UNCORRELATED | no token matches | `minRigor` thorough, in the roll-up only |
| NOT RUN | pin mismatch, launch failure, or empty log | a coverage gap, open at every rigor, naming which |

A CORRELATED group blocks even when the warning predates the PR: this is the last moment anyone will look at that subsystem with its code in hand.
