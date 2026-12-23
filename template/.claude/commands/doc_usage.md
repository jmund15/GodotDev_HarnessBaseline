---
description: Write the guide to using something - setting it up, tuning it or doing one task with it.
disable-model-invocation: true
---

Write or update a usage guide: how to get a result from something without knowing how it works inside.

`$ARGUMENTS` names the subject. Follow [`doc_before_writing.md`](agents/doc_before_writing.md) from start to finish; this file adds the reader and the sections.

- **The subject is a system, feature or tool:** write `Designer Usage.md` (`type: usage`) in its folder.
- **The subject is one task or workflow** ("add a data source"): write `{Task}.md` (`type: guide`), in the folder of the system or domain it serves. The steps are the body of the doc.

## The reader
Someone who wants a result. They work in the editor, a data file or the command line, and they know the project but not this. They ask:
- What can I do with this?
- What is the quickest way to see it working?
- How do I get the effect I have in mind?
- What does this setting do, and what is a sensible value?
- It looks wrong. What did I miss?

## Sections

| Section | What it gives the reader | Skip it when |
|---|---|---|
| *(opening)* | What you can do with it, and what the result looks like | Never |
| Set it up | The fewest steps to a result you can see. Each step names the exact file, node or field, and the last says what you should see | It already runs with no setup |
| Common tasks | One section per job, titled the way the reader would say it ("Make retries slower"): the steps, then the result. Where two methods do the same job, give each its own section and say when to pick it | Setup covers it |
| Settings | A table: setting, what it changes in the result, default, where it is set. Say what a higher value does, what zero or empty does, and which settings act together | Nothing is tunable |
| When it looks wrong | What you see, the setting or step behind it, how to fix it | Nothing goes wrong quietly |

Write to "you", and give an instruction before its explanation. Leave out internals and the code API; link to `Architecture.md` for them.

**Check your steps against a finished example** in the project, one that works. Compare it with what your steps would produce, field by field. Anything it sets that your steps do not is a missing step, unless the result is the same without it. When the example sets many, start the steps by copying it. When no one example covers the whole route, run the steps yourself. If you cannot, say in the doc that nobody has tried them from start to end.
