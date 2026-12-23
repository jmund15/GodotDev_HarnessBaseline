# `csharp_lsp.md` — call shapes, adapter and setup

Read a section when [`rules/csharp_lsp.md`](../../rules/csharp_lsp.md) names it. This file does not auto-load; the rule carries the routing decisions and the traps, this carries the call shapes and the workstation surface.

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

## Line-precision anchor

`documentSymbol` surfaces the LSP **`range.start`**, not **`selectionRange.start`**. Per LSP/Roslyn convention `range.start` is the start of all leading trivia between the previous token and the symbol's first non-whitespace token. The line-precision anchor is the only fully safe path to the identifier:

```
Step 2b (when documentSymbol's line gives empty findReferences):
  Grep("(public|private|protected|internal|static).*MethodName\\(" -g "<that.cs>")
    → exact identifier line and column
  LSP(operation="findReferences", filePath="<that.cs>", line=<exact>, character=<col on identifier>)
```

That Grep is single-file and anchored to a method-signature shape: the within-file parallel of the cross-file `Grep("class FooBar\b")` anchor in step 1.

## Why diagnostics are disabled

Push-mode diagnostics are dropped at the adapter level (re-disabled 2026-05-07). csharp-ls indexes Godot's generated `obj/.../*.g.cs` partial-class output alongside the source `.cs`, producing structural `CS0102` / `CS0111` false positives that the v0.24 server-side fixes cannot address. Pull-mode diagnostics may also be unreliable. `dotnet build` (~8s) remains the authoritative compile-error check.

## Adapter and setup

- **Stack:** `csharp-ls` at the version `.config/dotnet-tools.json` pins, behind a Node.js adapter.
- **Adapter:** `.claude/tools/csharp-ls-adapter.js` is canonical. It fixes `workspace/configuration` and `file://` URI normalization and carries a per-request timeout watchdog (`LSP_REQUEST_TIMEOUT_MS`, default 60s — it synthesizes an error response on hang). Set `LSP_ADAPTER_DEBUG=1` for debug logging.
- **Setup:** `.claude/tools/setup-csharp-ls.sh` provisions a new workstation. Local only — disabled on cloud via `settings.local.json`.
