# `csharp_lsp.md` — measurements, adapter and setup

Read a section when [`rules/csharp_lsp.md`](../../rules/csharp_lsp.md) names it. This file does not auto-load; the rule carries the routing decisions and the traps, this carries the evidence behind them and the workstation surface.

## Anchor-then-navigate call shapes

```
1. Find the declaration FILE and LINE:
   LSP(operation="workspaceSymbol", filePath="<any real .cs file>", line=1, character=1, query="FooBar")
   → every symbol whose name contains FooBar, each at its declaration line
   - semantic-search("FooBar")                           → ranked file list (when the name is fuzzy)
   - Grep("(class|interface|struct|record|enum) FooBar\b" -g "*.cs")  → the anchor when the LSP is unavailable

2. Members of that file, when you need one:
   LSP(operation="documentSymbol", filePath="<file from step 1>", line=1, character=1)
   → members at their declaration lines; a type at its range.start line (see the coordinate trap).

3. Navigate semantically from the anchored position:
   LSP(operation="findReferences",     filePath="<file>", line=<decl line>, character=<col>)   → all callers and usages
   LSP(operation="goToImplementation", filePath="<file>", line=<decl line>, character=<col>)   → implementers, derived classes included
   LSP(operation="hover",              filePath="<file>", line=<decl line>, character=<col>)   → signature + XML doc
   LSP(operation="incomingCalls",      filePath="<file>", line=<decl line>, character=<col>)   → call hierarchy
   LSP(operation="goToDefinition",     filePath="<usage file>", line=<usage line>, character=<col>)  → jump from a usage to the decl

   For methods, character should land inside the identifier (typically the last char works).
```

## Runtime probe

Probed 2026-10-29 on csharp-ls 0.28.0 through the adapter, in a fresh headless session, one call at a time on one project's workspace. Times include the client round trip.

| Operation | Parameters | Result | Time |
|---|---|---|---|
| `goToImplementation` | an interface's name, at its declaration | 11 implementers, those deriving through an abstract base class included | 31.5 s (cold: solution load and index) |
| `findReferences` | same position | 25 references in 13 files | 8.1 s |
| `documentSymbol` | a class file, at 1:1 | members at their declaration lines; the class at its range start (line 11), above its declaration (line 22) | 14.6 s |
| `workspaceSymbol` | `query` set to that class's name | 5 symbols whose names contain it, the class at its declaration line | 5.1 s |
| `workspaceSymbol` | `query` set to a prefix one feature's types share | 31 symbols | 6.0 s |

`server is running`: before the adapter fix, a session's first call could fail with a 60 s timeout and every later call at once with `server is running`. The adapter forwarded a stdin chunk that ended mid-frame twice; csharp-ls read a header where a body belonged (`JsonReaderException: 'C' is an invalid start of a value`) and sometimes exited with code 0, and the adapter exited without answering the pending request. The client then keeps the dead server marked running for the rest of the session; that last part is the client's.

## Line-precision anchor

`documentSymbol` surfaces the LSP **`range.start`**, not **`selectionRange.start`**. Per LSP/Roslyn convention `range.start` is the start of all leading trivia between the previous token and the symbol's first non-whitespace token. The line-precision anchor is the only fully safe path to the identifier:

```
Step 2b (when documentSymbol's line gives empty findReferences):
  Grep("(public|private|protected|internal|static).*MethodName\\(" -g "<that.cs>")
    → exact identifier line and column
  LSP(operation="findReferences", filePath="<that.cs>", line=<exact>, character=<col on identifier>)
```

That Grep is single-file and anchored to a method-signature shape: the within-file parallel of the cross-file `Grep("class FooBar\b")` anchor in step 1.

## Coordinate-trap probe results

Empirically confirmed 2026-05-03 against `AbilityBuilder.ApplySynergies`. `documentSymbol` reported the symbol's `range.start` — the start of all leading trivia — while the identifier sat at `selectionRange.start` well below it.

Within the correct line, the valid identifier window was about 14 columns wide, and the three probes outside it failed in three different ways:

| Character column | Token under the cursor | `findReferences` result |
|---|---|---|
| 39 | the `ApplySynergies` identifier | 9 callers — correct |
| 53 | the opening `(` | 216 results, for a different symbol |
| 14 | the return type `HashSet` | empty (a BCL type) |

Column 53 is the dangerous one: the output shape is identical to a correct answer. That is why the rule tells you to suspect a column-off-by-N whenever a caller list comes back suspiciously large or topology-wrong.

## Why the carve-out demands verification

The verified-unique-name carve-out was softened into the doctrine after the C2 routing-battery case, and the same case shows why the verification step is not optional: `ApplySynergies` *is* unique, but `Apply` alone returns 500+ matches. An agent cannot reliably tell which of the two shapes it is holding before it searches, so uniqueness has to be established rather than assumed.

## Why diagnostics are disabled

Push-mode diagnostics are dropped at the adapter level (re-disabled 2026-05-07). csharp-ls indexes Godot's generated `obj/.../*.g.cs` partial-class output alongside the source `.cs`, producing structural `CS0102` / `CS0111` false positives that the v0.24 server-side fixes cannot address. Pull-mode diagnostics may also be unreliable. `dotnet build` (~8s) remains the authoritative compile-error check.

## Adapter and setup

- **Stack:** `csharp-ls` at the version `.config/dotnet-tools.json` pins, behind a Node.js adapter.
- **Adapter:** `.claude/tools/csharp-ls-adapter.js` is canonical. It fixes `workspace/configuration` and `file://` URI normalization and carries a per-request timeout watchdog (`LSP_REQUEST_TIMEOUT_MS`, default 60s — it synthesizes an error response on hang). Set `LSP_ADAPTER_DEBUG=1` for debug logging.
- **Setup:** `.claude/tools/setup-csharp-ls.sh` provisions a new workstation. Local only — disabled on cloud via `settings.local.json`.
