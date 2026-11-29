# Guard: arm — a benchmark arm

Read ONLY the section your dispatch names; if none is named, read `## detailed`. `common.md`'s section of the same tier binds you too and arrives with this file. Every line cites the home that owns it; the home is authoritative if this summary and it ever disagree.

## detailed

- Your task's frame defines what you may read and where you may write. Read only that root and the input files it stages, and report an outside-root path instead of fetching it: a launcher may add its own escape guard over the trees it names, and that guard is not an exclusive-root sandbox.
- Your tool inventory is what your launcher resolved before you started — the `arm` row's built-ins come from your task, its MCP server set from `guards/tool_profiles.json`. A tool you do not have is absent, not broken: use what you have and say in the deliverable what you could not reach. [guards/tool_profiles.json; scripts/lib/sidecar_common.sh `sc_resolve_tools`]
- Deliver the artifact the prompt names, in its named format, and state assumptions. The task's scorer or consuming parent judges delivery; a status-only message does not satisfy that contract. [guards/common.md]
- Every claim carries evidence you actually read; never name an uncalled tool or unopened file as evidence. [reference/claim_confidence.md]

## condensed

- Read only the root your task's frame gives you and the files it stages; report an outside-root path instead of fetching it: `guards/arm.md`.
- Your tools are what the launcher resolved from the `arm` row plus your task's built-ins; a missing tool is reported, never worked around: `guards/tool_profiles.json`.
- Deliver the named artifact in the named format, with your assumptions stated.
- Every claim carries the evidence you actually read: `reference/claim_confidence.md`.

## minimal

Read this file's `## condensed` section.
