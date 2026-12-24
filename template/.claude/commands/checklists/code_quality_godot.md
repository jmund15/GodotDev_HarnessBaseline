---
disable-model-invocation: true
---

# Godot Code Quality Checklist

Godot and Jmodot items for [`code_quality.md`](code_quality.md), which reads this file when it exists. Each `## Godot <Name> (X)` section extends the section with letter `X` there; apply it wherever that section applies.

## Godot Compliance (C)

- [ ] **Naming**: casing per `skills/architecture_philosophy/structure_rules.md` R1/R2
- [ ] **Node retrieval**: a path-string `GetNode()` where a `NodeExts` lookup (`.GetFirstChildOfType<T>()`, `.TryGetNode<T>()`, `.GetChildrenOfInterface<T>()`) or an `[Export]` slot (`rules/csharp_patterns.md` §Exports & Inspector) serves
- [ ] **Logging**: `GD.Print`/`GD.PrintErr` — blocked at edit time by `hooks/pattern_enforcer.py`
- [ ] **Nullability**: Missing `this.ValidateRequiredExports()` in `_Ready()` on a class carrying `[RequiredExport]` fields
- [ ] **Lifecycle**: Game logic in a C# constructor (belongs in `_Ready()`/`_EnterTree()`)
- [ ] **Resources**: Shared `.tres` caching mutable per-instance state (Factory->Runner pattern violation)
- [ ] **Groups**: `AddToGroup`/`GetNodesInGroup` usage without clear justification — prefer C# interfaces or typed registries for type-safe lookups
- [ ] **Signals vs Events**: Godot signals used for gameplay logic (should be C# events) or C# events used for UI/engine interaction (should be Godot signals)
- [ ] **StringName**: String literals used in lookups, `SetDeferred` calls, or signal names where `StringName`/`PropertyName.*`/`SignalName.*` constants should be preferred
- [ ] **`[Tool]` on Resources**: A `[GlobalClass]` Resource missing `[Tool]` (blanket policy `[GlobalClass, Tool]`). Policy: `rules/csharp_patterns.md` §`[Tool]` Attribute
- [ ] **Unguarded test accessors**: An `internal` test helper (`Set<Prop>`, `_Test*`, `Simulate*`, `ResetForTesting`, `SetTestValues`) reachable outside `#if TOOLS`. Policy: `rules/csharp_patterns.md` §Test Helper Setters; sweep: Grep production `.cs` (not `Tests/`, `addons/` or a submodule listed in `.gitmodules`) for `internal .*(_Test\w+|SetTest\w+|ResetForTesting|ForTest\w*|Simulate\w+|Set[A-Z]\w+)\(`, drop hits already inside `#if TOOLS`, then Grep each remaining name's callers outside `Tests/`; a production caller is a defect to refactor before guarding.

## Godot Robustness (R)

- [ ] **Godot array null**: Godot `Collections.Array<T>` export properties accessed without null check — can be null if never assigned in inspector
- [ ] **Error propagation**: Configuration errors not throwing `NodeConfigurationException` / `ResourceConfigurationException`
- [ ] **Event teardown**: `_ExitTree` missing unsubscription for C# event handlers subscribed in `_Ready`/`_EnterTree` — causes leaks or callbacks on freed objects
- [ ] **IsInstanceValid**: Godot node references accessed after potential `Free()`/`QueueFree()` without `GodotObject.IsInstanceValid()` check
- [ ] **Physics callback safety**: `Monitoring` or `Monitorable` assigned directly inside a physics callback or a method it calls (use `SetDeferred`); signal connection or disconnection in a physics callback without a guard

## Godot Performance (P)

- [ ] **Frame callbacks**: `new` objects, string concatenation, `GetNode` calls, collection rebuilds or LINQ in `_Process`/`_PhysicsProcess` — cache in `_Ready`; LINQ there allocates closures and enumerators every frame

## Godot Intuitiveness (I)

- [ ] **Unclear exports**: `[Export]` fields with unclear units or valid ranges — missing `[ExportRange]` or name that communicates what the value controls
- [ ] **Missing ExportGroup**: Related `[Export]` properties not grouped with `[ExportGroup]` for inspector organization
- [ ] **Range hint mismatch**: `[ExportRange]` bounds that don't match actual valid values or don't include the default value
