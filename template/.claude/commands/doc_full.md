---
description: Document a subject in full, in the fewest docs that answer its readers.
disable-model-invocation: true
allowed-tools: Workflow, Skill, Read, Write, Edit
---

Document a subject in full, in the fewest docs that answer its readers.

`$ARGUMENTS` names the subject. With none given, it is what this session built.

## 1. Choose the docs
Read [`doc_before_writing.md`](agents/doc_before_writing.md) and [`documentation_structure.md`](agents/documentation_structure.md). Look over the source far enough to see how big the subject is and who works with it. Then choose:

| Doc | Write it when |
|---|---|
| Quick Reference | Always. It is the way in. |
| Designer Usage ([`doc_usage.md`](doc_usage.md)) | People set it up, tune it or run it, and `doc_before_writing.md` §5 splits it off |
| Architecture ([`doc_architecture.md`](doc_architecture.md)) | People will change it, and `doc_before_writing.md` §5 splits it off |
| Retrospective ([`doc_retrospective.md`](doc_retrospective.md)) | This conversation holds the history: options weighed, dead ends, corrections |

- **Usage and design start as sections of the Quick Reference.** Each gets its own doc only when `doc_before_writing.md` §5 says to split. Often one doc is the whole set.
- **It is a kind of subject that another `/doc_*` command covers:** a project can add a command for one kind of page, so look through `.claude/commands/doc_*.md` before choosing. That command gives the page, in place of the Quick Reference, Designer Usage and Architecture. Write it by §2, then go on from §3.
- **It may be more than one subject, or part of one:** `documentation_structure.md` §What counts as one subject settles that, and §Which domain it goes in settles where. Each subject gets its own folder and docs.
- **It is a flow that crosses systems:** that is one subject with its own docs. They follow the flow and link to each system's docs for the rest.

Tell the user in one line what you chose and why, and carry on.

## 2. Write them
**One writer does all of them from one reading of the source**, in this order: Architecture, Designer Usage, Quick Reference. Separate writers each read everything again and repeat each other's facts.

- If this session already read or wrote the source, write them here.
- Otherwise send one `author` job through [`/delegate`](delegate.md), pinned at the executor tier. Its brief gives the subject, the folder, the chosen docs, any existing docs to update, and the paths of `doc_before_writing.md`, this file and each chosen command file. Tell it to write and check the docs only: the fact check (§3) and the index (§4) are yours.
- Write the Retrospective here in either case, because only this session has the conversation.

### The Quick Reference
Its reader wants to know what this is and where to go next. Beside other docs it is only the way in, so keep it short and leave the answers to them. For a part that has no doc of its own, answer that reader's questions here too, with the sections it needs from their table and at the length that takes.

| Section | What it gives the reader |
|---|---|
| *(opening)* | What it is, what it does, and the one idea that explains the rest |
| Which doc to open | "I want to…" and a link, one row per doc that exists. When the only other doc is a Retrospective, link it in a sentence instead |
| Where things live | A table of the parts a reader will look for: part, its job, its file |
| Connects to | The systems it works with, and what passes between them |

## 3. Have the facts checked by someone else
A writer's own check misses what they misread the first time. Send one `author` job through [`/delegate`](delegate.md), pinned at the executor tier, to an agent that did not write the docs. Its brief gives the docs and these orders:
- For each claim, open the code, scene or data line that decides it. A comment, a tooltip or a test's name is not proof, and a value the project sets beats the default in the code.
- Fix a wrong claim in the doc with the smallest change that makes it true. Cut one that nothing shows. A reason, a planned intent or a past event has no code line: check it against the record that states it, such as a commit or a design doc, keep it unless the code contradicts it, and cut one that no record states. In a retrospective, check only what the code or a commit can show: past entries stay as written, and only the writing session saw what its new entry says was tried and decided.
- Return each wrong claim with the line that decided it, and rule on each fault the writer reported in the source.

Skip this only when an update changed so few claims that you rechecked each one yourself.

## 4. Add it to the index
Follow [`doc_start_here_update.md`](doc_start_here_update.md).

## 5. Report
Link each doc. Name any doc you left out and why, any old doc you suggest deleting, and anything in the source that looked wrong.
