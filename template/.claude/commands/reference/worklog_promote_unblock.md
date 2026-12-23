---
disable-model-invocation: true
---

# `/worklog` — PROMOTE and UNBLOCK

Entry formats: `worklog_formats.md`. Mirror-patch format: `worklog_mirror.md`.

## Operation: PROMOTE

Move a `When: future` item from `## Future Scope` back to `## Active`. `$ARGUMENTS` is the title or fuzzy-search string.

### Step 1 — Identify the Future Scope item

Read `## Future Scope` from Obsidian and match the argument against the `FSLINE` titles. Multiple matches → list and ask. No matches → suggest `/worklog show all`.

### Step 2 — Reconstruct a `BLOCK` from the `FSLINE`

The title line keeps the `BLOCK` header shape (`worklog_formats.md`); `Context:` takes the parenthetical's text; `Source: promoted from Future Scope on YYYY-MM-DD`; no other sub-bullets. Preserve the original `added` date — promotion is a state change, not a new add.

### Step 3 — Apply the move

**Step A** — `SR(Worklog.md, search: "<the verbatim FSLINE>\n", replace: "")`.
**Step B** — insert the reconstructed `BLOCK` at the top of the matching `## Active > ### Domain`, immediately after `### <Domain Long-Form>\n`. A missing domain heading goes at the end of `## Active`: before `## Future Scope` when that section exists, else before `## Linked Docs`.

### Step 4 — Cleanup

- Future Scope `### <Domain>` now empty (no `> - ` lines) → remove the sub-heading.
- `## Future Scope` entirely empty → remove the whole section including its `> [!example]-` callout wrapper.
- Update the callout's `(N items)` count.

### Step 5 — Bump frontmatter + patch mirror

`FM(Worklog.md)`, then **incrementally add** the promoted item's reconstructed line to the mirror (it is now ready), per `worklog_mirror.md`. Do NOT re-read the source.

### Step 6 — Confirm

```
Promoted: <Title> — now in Active under <Domain>.
```

### Edge cases for PROMOTE

- **Promotion then completion in one session:** run PROMOTE then COMPLETE in sequence; the intermediate state keeps the history readable.
- **User rejects a sweep-proposed promotion:** leave the item unchanged; the next sweep re-evaluates it.
- **Title collision with an existing Active item:** ask the user; the work may have been logged twice.

## Operation: UNBLOCK

Promotes one or more `after <condition>` items to ready by stripping their `When:` sub-bullet. `$ARGUMENTS` is the condition text to match.

### Step 1 — Find matching items

Read `## Ledger` — every `When: after` item lives there, so an Active-only scan finds nothing. Find all `[ ]` items whose `When: after <condition>` fuzzy-matches the argument — case-insensitive substring is sufficient. Show matches before writing:
```
Unblocking items matching "<condition>":
  1. <title> (<domain>) — When: after <condition>
  2. <title> (<domain>) — When: after <condition>

Proceed? (y/n)
```
No matches: `No items found with When: after <condition>.` — check for typos, suggest alternatives if any `after` items exist.

### Step 2 — Move each matched block to Active and strip its gate

For each confirmed match, remove its exact `BLOCK` from `## Ledger`, remove its exact `When: after <condition>` line, and insert the remaining full `BLOCK` at the top of the matching `## Active > ### Domain`. Use the item's exact `When:` line, not the argument verbatim; fuzzy matching may differ. Preserve every other sub-bullet.

### Step 3 — Bump frontmatter + patch mirror

`FM(Worklog.md)`, then update the mirror in the same operation: move each line from `## Ledger` to `## Active` and strip the ` [after: <condition>]` suffix. Do NOT re-read the source except under `worklog_mirror.md`'s stale-mirror rule.

### Step 4 — Confirm

```
Unblocked <n> item(s). They are now ready and will appear in /worklog drive batches.
```

### Edge cases for UNBLOCK

- **`future` items:** `unblock` does not match `When: future` — no condition to match. Re-open one via `/worklog add` without a `When:` line, or edit Obsidian directly and re-sync the mirror.
- **Multiple conditions partially matching:** show all matches and confirm each individually; never bulk-strip on a partial fuzzy match.
- **Item already has no `When:`:** skip silently.
