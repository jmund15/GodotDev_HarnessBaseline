---
disable-model-invocation: true
---

# Documentation Structure

<!-- Where docs live: folders, file names and links. -->
<!-- Read by: doc_before_writing, doc_full, doc_start_here_update -->

Docs live under `DevProjects/{{PROJECT_NAME}}/Claude/Documentation/`. `Start Here.md` at its root lists every subject. The `obsidian_conventions` skill owns vault paths and link syntax.

## What a subject's folder holds

| File | Who opens it | It exists when |
|---|---|---|
| `Quick Reference.md` | Everyone, first | Always |
| `Designer Usage.md` | Someone using it, tuning it or setting it up | [`doc_before_writing.md`](doc_before_writing.md) §5 splits it from the Quick Reference |
| `Architecture.md` | Someone changing it | The same |
| `Retrospective.md` | Someone asking how it came to be this way | A session recorded its choices and dead ends |
| `{Task}.md`, such as `Report Authoring.md` | Someone doing that one task | The task is long enough to need its own guide |

A folder with only a Quick Reference is complete when that page answers its readers.

## Where a new folder goes
- Put it inside its domain folder: `{Domain}/{Subject}/`. The domains are the folders already there.
- When no domain fits, put it at the top level and tell the user.
- A guide that spans a domain's subjects sits in the domain folder itself.

## Folder names
- **PascalCase, no spaces:** `RequestPipeline/`. Normalize what the user typed: "Cache Policy System" becomes `CachePolicy/`.
- **Guessable:** someone new to the code can tell what it covers. Add a word only when the bare name is unclear (`NetworkTransport`, not `Transport`), and never a routine "System".
- **No repeated domain:** `Retries/` inside `Networking/`, not `NetworkRetries/`.
- **No implementation detail:** `RequestQueue/`, not `LockFreeRequestQueueRewrite/`.

## Telling folders apart
Judge a folder by what is in it, because folders change kind as docs move.

| Kind | How to tell |
|---|---|
| Archived | `Archived` is in its path. Skip it. |
| Collection | Holds one doc per item, with an `_Overview.md` as its index |
| Domain | Holds subject folders. It may also hold a `_Hub.md`, which explains how its subjects connect, and guides that span them |
| Subject | Holds a `Quick Reference.md`, `Designer Usage.md`, `Architecture.md` or `Retrospective.md` |
| Anything else | Old design documents, checklists or notes. It gets no row in `Start Here.md`; name it to the user. |

## Links
- Link where the reader's next question is answered in another doc, and say what they will find there: `[[../Retries/Quick Reference|Retries]] decides when a failed call runs again`.
- Do not keep "used by" lists or add return links to other docs. Obsidian's backlinks pane already shows what points here, and a hand-kept list goes stale.
