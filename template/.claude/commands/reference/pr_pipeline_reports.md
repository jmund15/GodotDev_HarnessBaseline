---
disable-model-invocation: true
---

# `/pr_pipeline` — Report formats

Read at `/pr_pipeline` Phase 1c to present the review dashboard and conflict report, at the Early Exit when every PR is deferred, at Phase 4b to write the changelog entry and at Phase 4d to present the final summary. Entrypoint: [`../pr_pipeline.md`](../pr_pipeline.md).

## Review dashboard

```
╔══════════════════════════════════════════════════════════╗
║                   PR REVIEW DASHBOARD                    ║
╠══════════════════════════════════════════════════════════╣
║ PR #5  │ feat: Split project overview  │ LOW  │ ✅ APPROVE  ║
║ PR #6  │ feat: Launch jitter           │ MED  │ ⚠️  CHANGES ║
║ PR #7  │ feat: Cast recoil             │ MED  │ ⚠️  CHANGES ║
║ PR #8  │ refactor: Scene graph         │ HIGH │ ✅ APPROVE  ║
╚══════════════════════════════════════════════════════════╝
Issues: X Critical, Y Important
```

## Conflict report

```
╔═══════════════════════════════════════════════╗
║            CONFLICT DETECTION                  ║
╠═══════════════════════════════════════════════╣
║ PR #6 ↔ PR #7                                 ║
║   ⚠️ path/to/a.tres  (both modify)            ║
║   ⚠️ src/Registry.cs  (both modify)           ║
║   → Recommend: merge #6 first, rebase #7      ║
╠═══════════════════════════════════════════════╣
║ PR #5 ↔ PR #8                                 ║
║   ✅ No overlapping files                      ║
╚═══════════════════════════════════════════════╝
```

## Early exit summary

```
╔══════════════════════════════════════════════════════════╗
║                  PR REVIEW COMPLETE                      ║
╠══════════════════════════════════════════════════════════╣
║ All PRs deferred — no merges performed.                  ║
║ Deferred: PR #<N> (<reason>), PR #<M> (<reason>), ...   ║
╚══════════════════════════════════════════════════════════╝
```

## Changelog entry format

The entry's shape. `/pr_pipeline` Phase 4b owns where it goes and which sections it carries.

```markdown
## [Unreleased] - YYYY-MM-DD

### Added
- <one bullet per PR> (#<number>)

### Changed
- <one bullet per PR> (#<number>)

### Fixed
- <one bullet per PR> (#<number>)
```

## Final summary

```
╔══════════════════════════════════════════════════════════╗
║                  PR REVIEW COMPLETE                      ║
╠══════════════════════════════════════════════════════════╣
║ PR #5  │ Merged ✅  │ meta     │ 0 issues found          ║
║ PR #6  │ Merged ✅  │ logic    │ 2 fixes applied          ║
║ PR #7  │ Merged ✅  │ logic    │ 1 fix applied            ║
║ PR #8  │ Deferred ⏸ │ logic   │ Needs design discussion  ║
╠══════════════════════════════════════════════════════════╣
║ Changelog: CHANGELOG.md updated                          ║
║ Labels: 3 PRs labeled                                    ║
║ Tests: ALL PASSING ✅                                     ║
╚══════════════════════════════════════════════════════════╝
```
