---
name: Refactor Procedure
description: >-
  Use to refactor, move, rename, deprecate, migrate or consolidate C# when scene/resource references must stay in sync. SKIP architectural redesign; use architecture_brainstorm first.
---

# Refactor Procedure

## Procedure

1.  **Search:** Use LSP `findReferences` for C# symbol references, plus `Grep` for `.tscn`/`.tres` text references (LSP doesn't cover resource files).
2.  **Plan:** List files that will break. Identify any scene file that was deleted and must be recreated.
3.  **Execute:** `git mv` each moved file with its `.uid` companion (`rules/godot_files.md` §C# class ↔ file). Recreate a scene, keeping its UID, only when the scene file itself was deleted.
4.  **Patch:** Update `.tscn` text:
    *   `[ext_resource]` paths to new locations
    *   Node names if convention changed (e.g., `CauldronUI` → `PotionUI`)
    *   Node path references in properties
    *   *Caution:* Preserve existing UIDs when file moved (same UID, new path). Move the `.cs.uid` file with its script. A class rename also updates `script_class=` in each `.tres`.
5.  **Verify:** Fix ALL scene references BEFORE running a headless import: `pwsh -NoProfile -File .claude/scripts/engine_run.ps1 --headless --path . --import`. Inspect the asset diffs the import rewrites before continuing.
6.  **Verify Legacy Data:** When deprecating/refactoring exported fields:
    *   Search `.tres` and `.tscn` files for references to the old pattern
    *   Ensure legacy `[Export]` fields still function (not just present in code)
    *   Test with existing data files to catch silent breaking changes
    *   When the refactor adds an API to replace a workaround, confirm the callers use it and the old pattern is gone
    *   Parity can preserve defects: read each relocation destination as well as its source, and verify deletion and migration coverage
7.  **Regression gate:** each slice runs its items' targeted tests, the refactor's close runs `verify -Scope` once, and the full gate runs in the main check after the land (`change_control` §Gate cadence).

## Cross-references

- [`testing`](../testing/SKILL.md) — `/regression_gate` step 7; legacy-data tests for step 6.
- [`architecture_philosophy`](../architecture_philosophy/SKILL.md) — Deletion Test before refactoring.
- `.claude/rules/scene_authoring.md` (auto-loads on `**/*.tscn`, `project.godot`, `UI/**/*.cs`) — scene-vs-programmatic construction, teardown anti-patterns.
- `.claude/rules/csharp_lsp.md` (auto-loads on `**/*.cs`) — LSP-first call-site enumeration for step 1.
- `feedback_dont_defer_existing_framework_abstractions.md` — grep BBDataSig + Jmodot.Core before saying "X varies per project".
- `.claude/rules/godot_files.md` (auto-loads on `**/*.tscn`/`**/*.tres`/`**/*.godot`) — `.tres`/`.tscn` format + editor-resave hazards; commit manual edits before opening the editor.
