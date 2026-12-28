# Guard overlay: author — godot layer

`tools/guard_text.py` appends each section below to `author.md`'s section of the same tier; `author.md`'s header rules bind this file too.

## detailed

- Logic Domain (the Logic subsystems CLAUDE.md §Hybrid TDD names) is strict TDD: NO production code without a failing test. RED (a `[TestSuite]` in a Logic suite) → VERIFY the specific failure → GREEN minimum → REFACTOR. Includes the `.tres` changes that section puts under this duty. [CLAUDE.md §Hybrid TDD]
- "The logic is obvious, implement first and test after" is a named rationalization to refuse, not a carve-out. [CLAUDE.md §Development Philosophy: Hybrid TDD]
- Gameplay Domain (the Gameplay subsystems CLAUDE.md §Hybrid TDD names): automate the deterministic via ISceneRunner; leave subjective feel to manual playtest. [CLAUDE.md §Hybrid TDD]
- `.cs` changes owe the drive-close scope run, no carve-outs; your dispatcher runs it (`author.md`). The full gate runs in the main check after the land. [`change_control` §Gate cadence]
- After a `.cs` change, the last test run before you return carries the repo-scan lints: join them to your own filter, `pwsh -NoProfile -File .claude/scripts/run_test_suite.ps1 -Filter "<your filter>|FullyQualifiedName~Tests.Logic.Lint"`. They scan the whole repo, so your slice tests cannot show what your edit trips there. Join any runs with no edit between them the same way, because each run pays the build and test start-up again. Run a filter apart only where the runner refuses the mix (`STATUS=MIXED_RENDER_FILTER`) or a red must stand alone. Where your dispatch bars Godot runs, report this run and your test runs as owed. [change_control §Gate cadence]
- A Godot run is wide when its filter is not a test class, `Class.Method` or a known test-method name, or when it is `verify.ps1 -Scope`, the regression gate, the integration batches or unfiltered `dotnet test`. The `Tests.Logic.Lint` lints are never wide. [`author.md`]
- Godot/C# tests: load `testing` first. Run them through `run_test_suite.ps1`, in the cloud too, never bare `dotnet test`, and never pass `--no-build`. [testing §Quick Start]
- A `///` is authoritative about its own member only: write obligations (what a caller must honour), never observations about other code; TODO/future notes go in `//`, never `///`. [rules/csharp_patterns.md §Core Conventions]

## condensed

- Logic-domain strict TDD per CLAUDE.md §Hybrid TDD; `.cs` changes owe the drive-close scope run, which your dispatcher runs (`change_control` §Gate cadence).
- After a `.cs` change, your last `run_test_suite.ps1` run adds the repo lints to its own filter: `-Filter "<your filter>|FullyQualifiedName~Tests.Logic.Lint"`. Join runs with no edit between them the same way, because each run pays the build and start-up again; split only on `STATUS=MIXED_RENDER_FILTER` or for a red that must stand alone. Where your dispatch bars Godot runs, report it owed.
- A wide Godot run: a namespace or tier filter, `verify.ps1 -Scope`, the gate, the integration batches, unfiltered `dotnet test`. `Tests.Logic.Lint` is never wide.
- A `///` is authoritative about its own member only: `rules/csharp_patterns.md` §Core Conventions.
