---
disable-model-invocation: true
---

# `/sync_baseline` — Audit

The maintainer side of [`/sync_baseline`](../sync_baseline.md), run from a baseline checkout rather than a consumer's own routine sync. Its Classification Rules and Verdicts apply here too.

**Push scan — once per baseline checkout you push from:**
`python3 <checkout>/template/.claude/tools/baseline_identity.py install-push-hook --clone <checkout>`
The sync engine installs it in its own cache clone. A checkout made by hand has none, so its pushes and commit messages leave unscanned.

**Audit (maintainer-side separation health) — run against a baseline checkout:**

This is the maintainer counterpart to `check`: `check` finds *consumer* drift; `audit` proves the *baseline itself* stays project-agnostic. Run it by hand after moving or adding template files.

1. **Mechanical pass.** From the baseline repo root, run `python3 audit_baseline.py --strict` from its `tools/` directory (`--json` for machine output). It gates on identity tokens across the whole tree (hashed per consumer in `identity_digests.json` in the baseline repository's `tools/` directory), secret and credential shapes, manifest⇄disk integrity, manifest staleness vs `gen_manifest.py`, and layer closure (`template/.claude/tools/layer_closure.py` over the manifest). **Any ERROR blocks publication** — fix at the source (genericize, re-layer, or regenerate the manifest) and re-run to green.
2. **Judgment pass (what the script deliberately can't do).** The digests catch each consumer's listed content nouns, not a contributing game's taxonomy expressed in other words. A universal- or godot-layer file that bakes in content tables, folder paths or domain routing is still a leak. Sweep for it:
   - Build the noun list from the content domains of every project the baseline has absorbed code from (each contributor's `skills/game_vision` + `skills/project_subsystems` enumerate them), then `git grep -n -w -E "<noun1>|<noun2>|..." -- template/.claude/commands template/.claude/rules template/.claude/skills`. For each hit, decide *illustrative-generic* (a one-off example teaching a concept, fine to keep) or *baked-in config* (keyword→category tables, hardcoded `Source/<Subsystem>/` paths, content-domain routing tables). Move baked-in config to `adaptation.json` or a project-owned file.
   - Cross-check the README's **Known adaptation points** list: every file that legitimately carries source-project shape *and is meant to be adapted per project* must be listed there. An adaptation-shaped file missing from that list is the finding.
3. Report ERROR/WARN/judgment findings tiered; fix mechanical blockers in-place, propose genericizations for judgment-level leaks, and only then run `/sync_baseline` **Publish**.
