---
paths:
  - "**/*.tscn"
  - "**/*.tres"
  - "**/*.godot"
---

# Godot Files (`.tscn` / `.tres` / `.godot`) — Format, Editor-Resave Hazards, MCP Workflow

**Context:** These files are plain text you edit directly, but two things make them treacherous: the Godot editor silently rewrites them on every resave, and `dotnet build` does NOT parse `.tres`/`.tscn` — so format breakage is invisible until a scene/resource loads at runtime or in an integration test.

## MCP tools — your viewport

- **The engine pin is enforced at launch.** `.claude/tools/godot_mcp_launch.cjs` and the engine scripts refuse an engine that is not the version the csproj pins, because opening the project with another one rewrites its files. A refusal means the source of the engine path (`GODOT_BIN`, else the cloud install's pointer file) names the wrong engine: report it, and start the engine by no other route. The MCP checks only the checkout its server started from, so run no MCP tool on a worktree whose csproj pins another version.
- `run_project`: only when you need no user input and can run autonomously.
- **`run_project` (spawned or `attach: true`) and `render_movie` take a linked worktree as `projectPath`.** `hooks/runtime_mcp_worktree_guard.py` denies a missing `projectPath` and the main checkout. The MCP server's own import builds nothing and takes no checkout lock, so the guard also denies these two, `validate` and the three scene reads on a project whose files changed since its last import. A session already in a linked worktree passes its root. From the main checkout, create one with `git worktree add --detach .claude/worktrees/<name> <ref>` and prepare it: `git submodule update --init`, then build and import with `pwsh -NoProfile -File .claude/scripts/engine_run.ps1 -Exec -Repo <worktree> python3 .claude/scripts/engine_import.py <worktree> --require-import --timeout 360 --wait 360`, since a new worktree has an empty submodule, no build and no import. The bridge adds an `McpBridge` autoload line to that tree's `project.godot` and writes `.mcp/`. It removes the line at `stop_project`, when the game exits, or when its connection drops. `render_movie` runs the game in a second Godot process and may first rewrite that tree's `project.godot` and `.gitignore`.
- **`run_script` drives the game through `scene_tree` only.** Its GDScript runs with the user's permissions, outside the shell guards. `hooks/godot_run_script_guard.py` denies what git cannot give back: starting or killing a process, opening the host shell, and deleting or overwriting files. Run OS-level and file work through Bash.
- `get_debug_output`: **MANDATORY** while the project runs — this is how you read `JmoLogger` output and exceptions.
- `/analyze_godot_logs` defaults to the owner's playtest log; for an agent run pass `--log <USERDIR>/logs/godot.log`. A run through `engine_run.ps1 <engine args>` prints its `USERDIR=` on stderr. An MCP run writes under the data folder of the checkout the MCP server started from, not the `projectPath` worktree, and `python3 .claude/scripts/engine_userdata.py --repo <that checkout>` prints it; tests keep their explicit `TestResults/.../godot_test.log`.
- The MCP's scene, node, resource, autoload and project-setting write tools are denied: an engine re-save strips C# exports. Scaffold `.tscn` by hand per `scene_authoring.md` §Scene anatomy, and read UIDs from the target's `.uid` sidecar or scene header (§UID handling).
- `MCP get_scene_tree/get_node_properties/get_node_signals` launch the engine (same write risk, editor-time C# types absent); use them only for inheritance or instancing a text read cannot resolve, in a disposable worktree. Every other scene/resource lookup is Read or Grep.

### The "invisibility" workflow
1. **Code/Edit:** write C# logic / `.tres` data.
2. **Instrument:** `JmoLogger.Info()` at critical state changes.
3. **Run:** automated → `run_project {projectPath: <linked worktree>}`; manual → ask the user and wait (don't run-and-delegate; they're often mid-task).
4. **Verify:** automated → `get_debug_output` live; manual → read the post-run log path above.

## Format invariants (`.tres` / `.tscn`)

- **Treat as text.** Read the whole `[sub_resource]` / `[ext_resource]` web before editing; do precise text replacement.
- **No forward references.** `SubResource("X")` must resolve to an `[sub_resource id="X"]` declared *above* its first use — the loader is single-pass. A forward ref fails the entire resource at load while `dotnet build` still passes.
- **Omit `load_steps` on a hand edit.** Godot deprecated it and ignores it; `tres_format_guard` removes it on a Write (§UID handling).
- **`Transform3D(...)` literals are basis ROWS.** The 12 floats are Row0, Row1, Row2, origin — NOT the x/y/z axis vectors the C# `Basis(x,y,z)` constructor takes. Hand-encoding axes as the first 9 floats silently transposes the rotation (a marker's forward points inward instead of outward) with no load error; only behavior-level tests catch it.
- **Value-type `= null` is always a bug.** An editor resave can write a value-type `[Export]` (`bool`/`int`/`float`/`Vector2`/`Vector3`/`Color`/`enum`) the file had omitted as `= null`; runtime then loads the *type zero*, not the C# default. Delete the line when the C# default is meant, because an omitted property loads it; otherwise write the value. Reference-type `null` (Resource/Node/NodePath/Script) is legitimate.
- **Omitted ≠ missing.** Godot omits properties whose value matches the C# default. A `BBBoolCondition` with `Value=false` has no `Value` line — correct, not broken. Don't add defaults back.

## Editor-resave hazards

Opening the editor rewrites files. Specific silent mutations:

- **Strips refs to custom types lacking `[Tool]`.** Any `[GlobalClass]` Resource referenced from a `.tres` must carry `[Tool]` to survive an editor save-cycle, or the editor drops the reference with no error or warning. → **Commit manual `.tres` edits immediately, before opening the editor.**
- **Regenerates UIDs across the reference graph.** On reopen the editor can rewrite `ext_resource` UIDs to a different valid UID while the source `.tres` keeps the original — ref UID ≠ source UID. Path-based resolution still works, but UID-based lookups become fragile.
- **Strips `script_class=` / `[ext_resource type="Script"]`** when the class registry is stale (e.g. just after a refactor) — runtime NREs in `_Ready`. A vanished `load_steps` alone is normal.
- **A file needs no uid problem to be stripped: a bind-failed in-memory instance marks it dirty.** The editor booted while the DLL was newer → instance restoration fails at load → loaded≠disk → dirty → the next save flushes the stripped form. F5 saves every dirty file while the user's Editor Setting `run/auto_save/save_before_running` is on; a `run/save_before_running` line in `project.godot` is not that setting and turns nothing off. Restart the editor after any DLL change; the strip guard's `--editor-check` warns when an editor booted before the current assembly.
- **`project.godot` InputMap:** the editor writes each `"events": [...]` array over many lines. After it reopens the project, check `git diff project.godot` for events dropped from an entry you edited.
- **`project.godot` `DEFAULT` settings** pin to the engine version the project was *created* on, not the current one. Opt into current-engine defaults explicitly (e.g. write the `[physics]` block). See `scene_authoring.md` for `project.godot` editing philosophy.

## UID handling

- Never guess UIDs. Read the target's `.uid` sidecar (`<Target>.cs.uid` for a script) or its header `uid=`. A file's own uid lives on its HEADER line only — an `ext_resource` line further down carries the *target's* uid, and a scene's first ext_resource is its root SCRIPT's uid, not the scene's (backfilling that throws `InvalidCastException`-class errors).
- **The editor's persistent uid cache (`.godot/uid_cache.bin`) is the save-time authority for ref uids.** A ref carrying ANY uid that is not the target's registered cache uid — hand-minted included — is rewritten at the next save with the cache value. **Never mint a uid for a target the editor has seen — its cache registration wins and the file stays dirty until aligned.** The cache is ALIVE: every editor save registers formerly-unregistered targets (its `update_cache` appends), which re-dirties path-only refs — so re-run `.claude/hooks/uid_cache_audit.py --apply` after any editor session that saved files. The tool parses `uid_cache.bin` and aligns every tracked `.tres`/`.tscn` of the checkout that has no uncommitted edits (it names the ones it skips, and reads no `Jmodot/` file) — carried-uid mismatches replaced, carried uids with no cache entry stripped to path-only, path-only refs to registered targets given the cache uid; the saver writes nothing for unregistered paths, so a path-only ref to an unregistered target is the fixed point and must be left alone.
- **`tres_format_guard` writes canonical text before a Write:** root C# `script_class` after `type`, header `uid` last, no `load_steps`, and ext_resource uids from target `.cs.uid` companions or headers. It never rewrites an Edit, because that changes lines you did not write: it names each wrong or missing ext_resource uid for you to fix. It leaves uid-less targets path-only, preserves Jmodot references without backfilling or stripping their foreign-cache uids, and reports unreadable targets or dangling/forward `SubResource`/`ExtResource` IDs. It never invents a uid.
  - **a scripted Resource attaches its script in the `[resource]` block** — `script = ExtResource(...)`. `script_class="X"` in the header alone is only a hint: without that line the resource loads as a bare `Resource` and typed casts throw `InvalidCastException`. The editor's `metadata/_custom_type_script` line is not needed to load
  - `AudioStreamRandomizer` pools serialize as `streams_count` FIRST, then the count-gated `stream_{index}/stream` + `stream_{index}/weight` entries — property order matters to the loader
- **A serialization rewrite during the editor's C# rebuild window can strip scripted sub-resources.** A save that adds missing `script_class` or target uids is a pending rewrite, not a safe repair.
- **Never repair a stripped `.tres` with `git restore`/`git checkout --`** — it re-plants the old-format dirty flag. Repair in place: `python3 .claude/hooks/tres_script_strip_guard.py --worktree --repair-inplace` (restores bindings, keeps the editor's normalization), then re-align uids with `.claude/hooks/uid_cache_audit.py --apply`, which skips a file with uncommitted edits. Commit a repaired file first only when its diff holds nothing but the repair and the editor's rewrite, because it may also hold someone's own unfinished edits; otherwise report it as not aligned. **After ANY `.tres` repair/alignment commit, the user must RESTART the editor** — a running instance's in-memory uid cache and stripped resource state flush on its next save and undo the disk fix.

## C# class ↔ file

- The `.cs` filename must match the class name **exactly, case-sensitive**, or scene load fails with `can_instantiate`. The downstream consumer then treats the missing component as null, so the feature silently no-ops with no runtime exception — grep `godot.log` for `can_instantiate` first when a refactored feature dies quietly.
- Renaming a `[GlobalClass]` script: `git mv` both the `.cs` *and* its `.cs.uid` (reuse the UID — don't regenerate), then update every `.tscn`/`.tres`/`.csproj` reference. Full procedure: `refactor_procedure` skill.

## Rebase / merge conflict resolution

`.tscn`/`.tres` conflicts are high-risk because the build stays green while wiring silently dies:

- **`--theirs` on a `.tscn` conflict drops scene-authored export wiring** added on the other side (`_property = ExtResource(...)` / `NodePath(...)`). Symptom: "input does nothing," feature disabled. Hand-merge at-risk wirings back; header normalization follows §UID handling.
- **Orphaned `SubResource`:** taking one side's `SubResource("X")` reference without confirming the `[sub_resource id="X"]` block survived → runtime parse error `Condition "!int_resources.has(id)" is true` (misleading — the id is *missing*, not duplicate).
- **Both sides add to one Dictionary:** keep all entries, give each added `ext_resource` a unique id, and declare every referenced `ext_resource` at the file top.
- **Scene node-tree conflicts:** keep both trees and check for name collisions. Triage by node count, `git show :2:<file> | grep "^\[node" | wc -l` against `:3:`; a large disparity (e.g. 517 vs 37) marks the version carrying major additions, so use it as the base.
- **Metafiles:** a `.uid` or `.import` conflict takes one side whole (for a `.cs.uid`, the uid the merged scenes reference, never a new one), then a headless import (`pwsh -NoProfile -File .claude/scripts/engine_run.ps1 --headless --path . --import --quit`) refreshes the cache. `.csproj` conflicts union all `<PackageReference>` and `<Compile>` entries.

## Post-edit / post-rebase audit

After any manual `.tres`/`.tscn` edit, editor reopen, or `.tscn` conflict resolution:

- `git diff` the file; scan for `= null$` and classify each match by field type (value-type = bug).
- After an editor reopen on a branch with hand-written UIDs: `git grep -n '<old_uid>'` should return 0 matches.

## Editor-time inspection

**Never type-test an instantiated node at editor time.** `can_instantiate()` is `is_scripting_enabled() || is_tool()`, and scripting is OFF in the editor — so `PackedScene.Instantiate()` called from a plugin returns nodes with NO C# type attached; every `child is FooComponent` silently reads false and a validator reports a correctly-authored feature as missing. *Litmus:* is the type I'm testing `[Tool]`? If not, this test always fails. Legal alternatives:

- Mark the inspected type `[GlobalClass, Tool]` when it has no lifecycle overrides (free; pin it with a test asserting every analyzer-inspected type is `[Tool]`).
- Scan `PackedScene.GetState()` script paths when it does.
- A validator that must CALL the node (not merely test it) can't use the scan route — give it a preview-mode flag and suppress rather than false-warn.

## Resource instance uniqueness

When a Resource type has values that vary per instance, create **separate `.tres` files per configuration**. Shared Resources load once, so the last-saved value wins for every reference. Encode the distinguishing value in the filename — `fire_x2.tres`, not a generic `fire_material_trait.tres` reused with different intended Strengths.

<!-- retire-when: review-by: 2027-06-22 -->
