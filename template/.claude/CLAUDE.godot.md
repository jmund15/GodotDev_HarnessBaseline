## Godot Principles
- **Godot-designer-intuitive authoring** ranks with ideal architecture at EVERY stage (design, plan, execute, review). `game_vision` owns game direction.
- Runtime logs are `JmoLogger` output.

## Godot Build & Test
- **C# commits:** the gate cadence is `change_control` §Gate cadence: a drive closes with `verify.ps1 -Scope <its domains>`, and the full `/regression_gate` runs in the main check after the land. Pure documentation is exempt from the C# gate.
- A Godot/C# test run is a long job: an orchestrator starts it with `run_in_background` (`CLAUDE.interactive.md` §Waits and wakes); a delegate runs it in the foreground when its verdict is its next step (`guards/common.godot.md`).
- Run the game and inspect debug output after substantial scene/resource wiring and before accepting a delegate diff that could clip scene methods or resource references. Every engine invocation, headless import included, may write; resaves can drop failed resources and array references, so inspect the diffs.

## Godot Docs and C# Navigation
- Godot class docs come from `.claude/cache/godot-docs/doc/classes/<Class>.xml`. `reference/source_trust_godot.md` owns the Godot, GdUnit4 and .NET sources.
- Semantic search covers `.cs` only when its C# hook is installed and running; with no `.cs` hit, use LSP or Grep. `reference/semantic_search.md` §Indexed owns the conditions.
- **C# navigation:** anchor the declaration, then use LSP; do not mix declarations and mentions with a bare identifier grep. For a C# identifier this overrides the coding layer's exact-name Grep line. Literal values, regex alternatives, comments, attributes and known unique anchors remain valid Grep uses. If LSP is unavailable, use the supported search fallback and name its coverage limit.

## Godot Conventions
PascalCase for C# files/types/directories; snake_case for Godot assets. Invoke the engine as `pwsh -NoProfile -File .claude/scripts/engine_run.ps1 <args>`, which imports the project first, never `"$GODOT_BIN"`.

## Godot Rationalizations to Refuse

| Rationalization | Rule to cite |
|---|---|
| "grep is faster / LSP is slow / it's just one symbol" | §Godot Docs and C# Navigation, C# navigation |
| "it's just a rename, the build will catch it" | §Godot Build & Test: a rename can compile clean and still break serialized `.tres`/`.tscn` references, so `.cs` work takes the drive-close scope run; `change_control` §Gate cadence owns the cadence |
