---
description: Record how something came to be - what was tried, what was decided and what was learned.
disable-model-invocation: true
---

Add an entry to `Retrospective.md`: how something came to be the way it is.

`$ARGUMENTS` names the subject. Follow [`doc_before_writing.md`](agents/doc_before_writing.md) for the subject, the folder, the reading rules, the frontmatter and the closing checks; this file adds the reader, the evidence and the entry.

## The reader
Someone, person or agent, about to reopen a question that was settled before. They ask:
- What did we try, and what ruled it out?
- What did the user want, in their own reasoning?
- What went wrong on the way, and what fixed it?
- What would we do differently?

`Architecture.md` holds the reasons that shape the system today. This doc holds the road there: the options that lost, the dead ends and the changes of mind. Don't retell what was built.

## 1. Gather the evidence
Write only what a source shows. Look in this order:
1. **This conversation**, when it did the work.
2. **Saved session summaries**, when the conversation was compacted or the work was done in another session: `logs/pre_compact.json` lists them, under `logs/transcript_backups/*.summary.json`. Read `user_messages` for requests and changes of direction, and `friction` for errors and what came next. The live transcript is the fallback.
3. **Memory** (`.claude/auto-memory/`) and **commit messages** for the subject's files.

What you find sets what you can write:
- **A conversation or a summary:** a full entry.
- **Only memory or commits:** a short entry that opens with `> [!warning] Rebuilt from commits and memory, not from the session.` Give the dates, the decisions with their recorded reasons, and the commits. Leave out options, feelings and lessons that no source records.
- **Nothing beyond what the code shows:** write nothing, and tell the user that this command works best at the end of the session that did the work.

## 2. Write the entry
Read the entries that are there. If this session's work already has one, extend it. Otherwise add a new one at the end, and tell only what the earlier ones do not. When nothing is new, say so and stop. **Never change a past session's entry**: it records what was known then. A new doc gets a short opening, then the first entry.

```markdown
## YYYY-MM-DD — {what the session set out to do}
```

| Part | What it gives the reader | Skip it when |
|---|---|---|
| The problem | What prompted the work, and how things stood before | Never |
| The choice | The options that were really considered, what ruled each out, and what won. Give the user's reasoning as well as yours, and say where you disagreed. Draw a decision tree when the branches are hard to follow in words | There was only one way |
| What went wrong | Each problem that cost real time: how it showed, its cause, its fix | It went to plan |
| What changed from the plan | What the work taught that the plan did not know | The plan held |
| Lesson | The one thing to do differently next time, specific enough to act on | Nothing was learned that a reader could use |

Write in the first person, as the agent who did the work. Be candid about mistakes and wrong guesses, and credit the user's corrections. The entry must make sense to someone who reads no other entry.
