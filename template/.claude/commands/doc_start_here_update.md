---
description: Bring the documentation index, Start Here, in line with the docs that exist.
disable-model-invocation: true
---

Bring `Start Here.md` in line with the docs that exist. It takes no argument. `/doc_full` runs it as its last step.

`Start Here.md` is where a reader goes when they know what they need but not where it is. Each subject has **one row**, so a reader finds everything about it in one place.

## 1. Compare
1. List the docs folder. Sort it into subjects, domains and collections by [`documentation_structure.md`](agents/documentation_structure.md) §Telling folders apart.
2. Read `Start Here.md`, then print the docs it does not link and the links that go nowhere:
   ```bash
   cd "<docs folder>"
   find . -name '*.md' ! -path '*Archived*' ! -name 'Retrospective.md' ! -name 'Start Here.md' | sed 's|^\./||; s|\.md$||' | while read -r d; do
     [ "${d##*/}" != _Overview ] && [ -f "$(dirname "$d")/_Overview.md" ] && continue
     grep -qF "$d" "Start Here.md" || echo "no link: $d"; done
   grep -oE '\[\[[^]|#\\]+' "Start Here.md" | cut -c3- | sort -u | while read -r l; do
     find . -path "*/${l##*Documentation/}.md" | grep -q . || echo "goes nowhere: $l"; done
   ```
   It skips the pages inside a collection, because the collection's `_Overview.md` lists them. A link to a doc outside this folder prints as "goes nowhere"; check it by hand.
3. Note any row under the wrong domain, and any description that no longer matches its doc.

If nothing is wrong, and the page has the layout below, say it is up to date and stop.

## 2. Fix the rows

```markdown
## {Domain}
One sentence on what this domain covers. [[Networking/_Hub|How it fits together]]

| Subject | What it is | Use it | Change it |
|---|---|---|---|
| [[Networking/Retries/Quick Reference\|Retries]] | Decides when a failed call runs again | [[Networking/Retries/Designer Usage\|Guide]] | [[Networking/Retries/Architecture\|Design]] |
```

- **Subject:** its everyday name, linked to its Quick Reference. When it has none, link the doc it has and name the gap in your report.
- **What it is:** one plain sentence, taken from the opening of its Quick Reference. Say what it does for the reader, never a list of class names.
- **Use it, Change it:** link the docs that exist. Leave the cell empty when there is none. Task guides go under "Use it". A guide for the whole domain goes in a line above the table.
- **Collection:** one row, linked to its `_Overview.md`.
- **Leftovers** (old design documents, checklists, session notes): give them no row. List them in your report, so the user can delete or archive them.
- **Domain:** the folder the subject sits in. For a subject at the top level, use the heading that fits it best. When the page has no domains yet, use the domain folders, then `content_domains` in `adaptation.json` for what they leave out. Ask the user only when two domains fit equally well.
- **Hub:** link `_Hub.md` when the domain has one. When a new subject changes how the domain fits together, update the hub too.
- **A subject that is gone:** remove its row.

## 3. Keep the rest
- The top of the page says in a few lines which doc answers which need. Correct it when it no longer matches [`documentation_structure.md`](agents/documentation_structure.md) §What a subject's folder holds.
- Keep the archive table, the notes and every other section the user wrote.
- **An older layout** that lists each subject several times, by role and by domain, is merged into one row per subject. Carry over any description that says more than the row you would write.

Write the whole page once, then report the rows added, removed and changed.
