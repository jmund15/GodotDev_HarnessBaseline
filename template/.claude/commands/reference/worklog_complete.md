---
disable-model-invocation: true
---

# `/worklog` — COMPLETE

Read at a `complete` invocation, and from the triage `complete` disposition.

## Operation: COMPLETE

```bash
python3 .claude/tools/worklog.py complete "<title or search>" [--ref <ref>]
```

The tool moves the item from `Worklog.md` (`## Active` or `## Ledger`) to `Worklog-Archive.md` under its domain and patches the mirror.

- **Several matches** → the tool lists them and writes nothing; ask which.
- **A partly done item is not completed:** rewrite it in place to the work that remains, and put the shipped part's commit in its `Source:`.
- **`--ref`** is optional but recommended: commit hash (`abc1234`), PR (`#62`), or session name. Prefer the commit hash for shipped code.
- **Confirm:** `Marked complete.`

### Edge cases

- **Un-complete (re-open):** treat as a manual `add` with the original title and `--source "re-opened from <YYYY-MM-DD> completion"`. There is no `uncomplete` form.
- **Item was scope 4 with a Plan doc:** the `## Linked Docs` entry stays; the doc remains a useful artifact.
- **A `debug` that resolved into a `fix`:** the original class stays on the archive line. A follow-up `fix` item is a separate `add`.
