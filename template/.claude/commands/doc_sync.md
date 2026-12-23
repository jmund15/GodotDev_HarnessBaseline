---
description: Bring the docs up to date with the code: refresh pages it has moved past, write pages for systems that have none, and keep the grouping clear.
disable-model-invocation: true
allowed-tools: Bash(python3 .claude/tools/doc_sync.py:*), Workflow, Skill, Read, Write, Edit
---

Bring the docs up to date with the code: refresh pages it has moved past, write pages for systems that have none, and keep the grouping clear.

`$ARGUMENTS` is one of:
- nothing: the whole project.
- a subject or a folder: only that.
- `check`: do §1 and §2, then report and change nothing.

In a cloud session the vault is a read-only copy, so run it there as `check`.

## 1. See what has drifted
```bash
python3 .claude/tools/doc_sync.py
```
Add a subject or folder name to see only its rows. When every list is empty, say the docs are up to date and stop.

| List | What to do with a row |
|---|---|
| behind | Update the page by [`doc_before_writing.md`](agents/doc_before_writing.md) §7. One that is still true only gets a new `checked_at` |
| unread | A page with no usable `checked_at` gets every claim checked. A file that is not on this machine is downloaded first, because its subject looks undocumented until then |
| gone | Find what became of the source. When it moved, fix the page. When it was removed, the page describes nothing: propose deleting it |
| no page | Read enough of the code to say what it is. Something a reader would look up gets its own page. A part of a subject that has one goes into that page and its `sources`. Something nobody would look up gets a row in `adaptation.json` `documentation.no_page`, with the reason |
| dead links, not linked | Fix them in §4 |

A row is a lead. The tool compares files and names, and cannot tell whether a change matters to a reader.

## 2. Settle the shape first
A new system can move the line between two old ones, so place everything together before anyone writes. Read `Start Here.md` whole. Then settle each new subject's edges, domain and docs folder by [`documentation_structure.md`](agents/documentation_structure.md).

Tell the user in a short list what you will refresh, what you will write and where it goes, and carry on. Moving, splitting or deleting a page they already have waits for their yes, because they know where to find it today.

## 3. Refresh and write
- **New subjects** follow [`doc_full.md`](doc_full.md), its fact check included.
- **When it is more than this session can read well,** send `author` jobs through [`/delegate`](delegate.md), pinned at the executor tier. Give one writer all the subjects that share source, so each file is read once.
- **Give every writer the whole list of subjects and their paths,** so a page links to its neighbour instead of explaining it again.
- **A writer changes only its own pages.** It returns the lines that shared pages need (`Start Here.md`, a hub, a neighbour's page), because two writers in one file overwrite each other.

## 4. Join them up
Apply the returned lines. When a new subject hands work to others in its domain, give it its place in that domain's `_Hub.md`. Then follow [`doc_start_here_update.md`](doc_start_here_update.md).

## 5. Check and report
Run §1 again. It is done when you can give a reason for each row that is left.

Report the pages refreshed, written and proposed for deletion, any domain that should be split, and anything in the source that looked wrong.
