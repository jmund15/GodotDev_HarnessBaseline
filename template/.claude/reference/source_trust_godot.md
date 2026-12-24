# Source Trust — Godot, GdUnit4 and .NET

The Godot-stack sources and exceptions for `reference/source_trust.md`, whose tiers, rules, claim shape and fetch order apply unchanged.

## P1 sources

- Godot class reference — `.claude/cache/godot-docs/doc/classes/<Class>.xml`, version-pinned to the
  engine (populate or refresh with `.claude/scripts/godot_docs_cache.sh`, ~15s). This XML is the
  first-party source the HTML reference is *generated from*, tagged to the exact pin, so it outranks
  the rendered page on both authority and version-exactness. Read it directly — no fetch, no model,
  no truncation. Discovery ("which class does X?") goes to `.claude/reference/godot_class_index.md`.
  It is fetch-order step 1, the version-pinned local docs cache. Git ignores the cache, so in a linked
  worktree that has not built its own, read and search it under the main checkout, whose path
  `python3 .claude/hooks/_checkout_root.py .` prints; `fetch_source.sh` finds it there by itself.
- Godot tutorials, guides and engine details — `.claude/cache/godot-docs/guides/**/*.rst`, the docs
  repository's branch for the pinned minor release, built by the same script. Also fetch-order step 1.
  Search it with `rg -uu`, by the C# or GDScript name; a page's URL maps to its path
  (`/tutorials/x/y.html` is `guides/tutorials/x/y.rst`).
- **`docs.godotengine.org` is not the source of record.** Two independent reasons, one
  permanent and one intermittent. Permanent: `/en/stable/` is a moving alias, so it cannot satisfy
  rule 3, and the rendered page costs ~1.6 MB to answer what the cache answers in ~1 KB. Intermittent:
  the host is Cloudflare bot-gated under load. Treat it as unreliable, not unusable: a
  200 from it is legitimate P1 **for a version-pinned URL**, and a failure from it is never evidence
  about content — record a gap and go to the cache.
- GdUnit4 README — `https://raw.githubusercontent.com/godot-gdunit-labs/gdUnit4Net/master/README.md`
- GdUnit4 examples — `https://github.com/godot-gdunit-labs/gdUnit4NetExamples/tree/master` (browse URL; no raw form)
- GdUnit4 CMD runner — `https://godot-gdunit-labs.github.io/gdUnit4/latest/advanced_testing/cmd/`
- C# / .NET 10 — `https://learn.microsoft.com/en-us/dotnet/csharp/`

## Version exceptions

- This harness has no reliable built-in knowledge of Godot 4.8, GdUnit4, or .NET 10 (rule 1).
- The class reference documents the engine type system, not the C# binding (`Packed*Array` types and `Script.New` are GDScript-only). A compile error on a name the docs show is not proof of a version removal: check the binding (`GodotSharp.xml`) before blaming a version.
- A doc page for another engine version answers a different question — measured: `Node.reparent` gained a `physics_interpolation` warning between 4.4 and 4.7.1, and this project runs Jolt.
- **GdUnit4 is the exception that must be stated, never assumed:** its P1 URLs above are `master`/`latest` while this repo may run a patched fork (check the `GdUnit4` package version in `{{PROJECT_NAME}}.csproj`). A GdUnit4 claim names the fork and that the cited page is unversioned upstream, or it is P3.
