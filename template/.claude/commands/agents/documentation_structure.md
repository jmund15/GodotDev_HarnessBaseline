---
disable-model-invocation: true
---

# Documentation Structure

<!-- Where docs live: folders, file names and links. -->
<!-- Read by: doc_before_writing, doc_full, doc_start_here_update, doc_sync -->

`python3 .claude/tools/doc_sync.py --folders` prints each docs folder and the source it covers. `Start Here.md` at a folder's root lists its subjects. The `obsidian_conventions` skill owns vault paths and link syntax.

## Which docs folder
Most projects have one. A project that uses a shared library has a second, in the library's own vault folder, because other projects read those pages too.

- **Would the page still be true in another project that uses the library?** Then it goes in the library's folder. It names nothing that only this project has, and links to none of this project's pages. Its `checked_at` is a commit of the library, and its `sources` start at the library's root.
- **A subject with both halves is two pages.** The library's page says how the part works and how to set it up. The project's page says what this project built with it (its content, values and choices) and links to the library's for the rest. When one half is too thin to look up by itself, write one page, in the folder of the thicker half.
- **The project's `Start Here.md` lists both kinds,** because its reader looks in one place.

## What a subject's folder holds

| File | Who opens it | It exists when |
|---|---|---|
| `Quick Reference.md` | Everyone, first | Always |
| `Designer Usage.md` | Someone using it, tuning it or setting it up | [`doc_before_writing.md`](doc_before_writing.md) §5 splits it from the Quick Reference |
| `Architecture.md` | Someone changing it | The same |
| `Retrospective.md` | Someone asking how it came to be this way | A session recorded its choices and dead ends |
| `{Task}.md`, such as `Report Authoring.md` | Someone doing that one task | The task is long enough to need its own guide |

A folder with only a Quick Reference is complete when that page answers its readers.

## What counts as one subject
A subject is one thing a reader would look up by name. Draw its edges by the reader's questions, because source folders are cut for whoever writes the code.

- **Keep together** what a reader sets up, tunes or debugs in one sitting, even when its code sits in several places.
- **Split** what two readers could each work on without opening the other's page, even when the two share code.
- **Write the line down before you split.** One sentence gives each side its own question: "Retries decides when a failed call runs again, and Alerts decides who hears about it." If you cannot write that sentence, it is one subject. If you can, each side's half goes in its opening, so a reader who opened the wrong page knows at once.
- **A part nobody would look up** is a section on the page of the subject that uses it.

## Which domain it goes in
A domain is the place a reader would look first, named for what its subjects are for.

- Put the folder inside its domain: `{Domain}/{Subject}/`. When two domains fit, pick the one whose reader needs it more, and link it from the other's `_Hub.md`.
- **Test the fit with the domain's own sentence in `Start Here.md`.** It should be true of every subject inside and false of the domains beside it. When a new subject fits only a looser sentence, the domain is becoming a catch-all, where readers stop finding things. Propose a split to the user, with the new domains and what goes in each.
- When no domain fits, put the folder at the top level and tell the user.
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

## How subjects connect
- **A domain gets a `_Hub.md` once its subjects hand work to each other.** It says how they hand work to each other, which fits on no one subject's page; [`doc_architecture.md`](../doc_architecture.md), *For a whole domain*, says what it holds.
- Link where the reader's next question is answered in another doc, and say what they will find there: `[[../Retries/Quick Reference|Retries]] decides when a failed call runs again`.
- Do not keep "used by" lists or add return links to other docs. Obsidian's backlinks pane already shows what points here, and a hand-kept list goes stale.
