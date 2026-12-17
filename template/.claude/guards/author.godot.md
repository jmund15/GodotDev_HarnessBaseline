# Guard overlay: author — godot layer

`tools/guard_text.py` appends each section below to `author.md`'s section of the same tier; `author.md`'s header rules bind this file too.

## detailed

- Logic Domain (the Logic subsystems CLAUDE.md §Hybrid TDD names) is strict TDD: NO production code without a failing test. RED (`[TestSuite]` in the Logic suites it names) → VERIFY the specific failure → GREEN minimum → REFACTOR. Includes `.tres` changes that affect Logic behavior. [CLAUDE.md §Hybrid TDD]
- "The logic is obvious, implement first and test after" is a named rationalization to refuse, not a carve-out. [CLAUDE.md §Development Philosophy: Hybrid TDD]
- Gameplay Domain (the Gameplay subsystems CLAUDE.md §Hybrid TDD names): automate the deterministic via ISceneRunner; leave subjective feel to manual playtest. [CLAUDE.md §Hybrid TDD]
- `.cs` changes owe the drive-close scope run, no carve-outs; your dispatcher runs it (`author.md`). The full gate runs in the main check after the land. [`change_control` §Gate cadence]
- After a `.cs` change, run the repo-scan lints before you return: `-Filter "FullyQualifiedName~Tests.Logic.Lint"` (every class under `Tests/Logic/Lint/`). They scan the whole repo, so your slice tests cannot show what your edit trips there. [change_control §Gate cadence]
- A Godot run is wide when its filter is not a test class, `Class.Method` or a known test-method name, or when it is `verify.ps1 -Scope`, the regression gate, the integration batches or unfiltered `dotnet test`. The `Tests.Logic.Lint` lints are never wide. [`author.md`; `skills/project_subsystems/adaptation.godot.defaults.json` `gate_cadence.wide`]
- Godot/C# tests: load `testing` first. Never omit `--filter`/`--settings .runsettings` and never pass `--no-build`. [testing §Quick Start]
- A `///` is authoritative about its own member only: write obligations (what a caller must honour), never observations about other code; TODO/future notes go in `//`, never `///`. [rules/csharp_patterns.md §Core Conventions]

## condensed

- Logic-domain strict TDD per CLAUDE.md §Hybrid TDD; `.cs` changes owe the drive-close scope run, which your dispatcher runs (`change_control` §Gate cadence).
- After a `.cs` change, run `-Filter "FullyQualifiedName~Tests.Logic.Lint"` before you return.
- A wide Godot run: a namespace or tier filter, `verify.ps1 -Scope`, the gate, the integration batches, unfiltered `dotnet test`. `Tests.Logic.Lint` is never wide.
- A `///` is authoritative about its own member only: `rules/csharp_patterns.md` §Core Conventions.

## minimal

Read this file's `## condensed` section.
