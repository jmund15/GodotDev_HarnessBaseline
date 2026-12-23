---
description: Explain how something works and why it is built that way, for whoever changes it next.
disable-model-invocation: true
---

Write or update `Architecture.md`: how something works, and why it is built that way.

`$ARGUMENTS` names the subject. Follow [`doc_before_writing.md`](agents/doc_before_writing.md) from start to finish; this file adds the reader and the sections.

## The reader
A developer about to change this, or to build on it. They can read code. They cannot see the shape of the whole, the reasons, or the rules nobody wrote down. They ask:
- What problem does this solve, and what idea is it built on?
- What happens, in order, when it runs?
- Why this way and not the obvious other way?
- What will I break if I am careless?
- Where do I start if I want to add or change something, and which event or call do I hook into?

## Sections

| Section | What it gives the reader | Skip it when |
|---|---|---|
| *(opening)* | The problem, the idea, what goes in and what comes out | Never |
| How it works | One real case followed from start to end, naming each part as it acts. Lead with a diagram when several parts take turns or the path branches | Never |
| The parts | A table: part, its job, its file. Below it, a short subsection only for a part that would surprise a careful reader of its code: hard math, order that matters, shared state | The walk above or the Quick Reference already lists them. Keep the subsections a part needs |
| Why it is built this way | Each decision that shaped it: what was chosen, the reason, and what it rules out | No reason is recorded |
| What must stay true | Each rule the code relies on, what breaks without it, and the test that guards it, or that none does | It has none |
| How to change it | The changes people are likely to make: where to start, the event or call to hook into, what else to touch, how to check it worked | It is not meant to be extended |
| Connections | What it needs from other systems and what relies on it, with what passes between them | It stands alone, or the Quick Reference already says it |
| Known limits | Real weaknesses today, and what each one costs | It has none |

For a flow that crosses systems, "How it works" is the body of the doc, and "The parts" lists the systems with a link to each one's own docs.

**For a whole domain,** the doc is `_Hub.md` in the domain's folder. Follow one real case across its subjects, linking each one where the work passes to it. When they are libraries that pass nothing on, say only what they share. Then say what the domain needs from other domains, where its work goes next, and what must stay true between subjects. Give no table of subjects, because `Start Here.md` lists them.

Be honest in "Known limits". A weakness named here saves the next developer from finding it the hard way.
