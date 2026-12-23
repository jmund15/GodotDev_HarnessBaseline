# Memory Domain Table

Domain → memory search seeds → companion skills and rules. `Paths` are gitignore-style globs naming each
domain's files. `memory_domains.md` is composed from `memory_domains.base.md` and
`skills/project_subsystems/adaptation.json`: edit those, then run `python3 .claude/tools/baseline_sync.py compose`.

**Load this when** you need the seed for a domain you are entering. Routine recall does not need this file: search
`.claude/auto-memory/` semantically with a paraphrase of what you are about to do (`CLAUDE.core.md`
*Memory*), and the hot-tier index surfaces passively at SessionStart.

## Seeds

Search terms below are **query seeds for semantic search**, not exact-match keys. For broad
discovery, search facets separately rather than concatenating them.

| Domain | Paths | Memory keywords | Skills | Rules |
|---|---|---|---|---|
| Obsidian/Docs | — | Obsidian | worklog_reference, obsidian_conventions | — |
