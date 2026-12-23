---
disable-model-invocation: true
---

# Before Writing a Doc

<!-- The shared standard for every /doc_* command: what goes in a doc, how it reads, and how it stays true. -->
<!-- Read by: /doc_full, /doc_architecture, /doc_usage, /doc_retrospective, and any /doc_* command a project adds -->

A doc serves a person who needs to do or decide something. It works when they get a true answer in one read.

## 1. Name the subject and the reader's questions
The subject is anything a reader would look up: a system, a feature, a flow that crosses systems, a tool, a workflow, a piece of content. Take it from the request. With none given, take it from what this session built; if that names nothing, ask.

List the questions this reader brings. Each command names its usual ones; add what this subject calls for. Ask about the edges as well as the normal case: what happens when it is interrupted, runs out, is empty or ends early. The questions set the scope: the doc is complete when each has an answer, and a line that answers none of them is cut.

## 2. Find the doc that exists
[`documentation_structure.md`](documentation_structure.md) gives the folder and the file name. Search the docs for the subject's other names too, because two docs on one subject give two answers. If a doc exists, update it (§7). Otherwise write a new one.

## 3. Read the source
Read the code, data, scenes and tests the answers depend on, until you can answer every question without looking. State only what you saw in the source this run. An old doc, a design doc or a code comment is a lead to check, because it may describe a version that is gone.

**Check that it runs.** Code can be retired, switched off or used by nothing, and still read as live. Before you say what something does, find what calls it or loads it, and which path runs when two do the same job. Say so in the doc when a reader would expect it to work and it does not.

The reasons behind a design live in commits, design docs, memory, old docs and comments. Use a recorded reason when the code still behaves the way it says. When none is recorded, leave it out or say so. Never guess one.

## 4. Decide what goes in
Test each line: **would a reader with the source open still need this?**

| Goes in | Stays out |
|---|---|
| What it is for, and the one idea that explains the rest | A tour of methods, fields or signatures |
| How the parts work together, followed through one real case | Pasted code |
| Why it is built this way, and what that rules out | Line numbers, tallies that go stale ("eight scripts"), and lists of tests. Do name the test that guards a rule, or the test folder to run after a change |
| What must stay true, and what breaks when it does not | Future ideas and wish lists (worklog or roadmap) |
| What each setting changes in the result | A setting's type, when the editor shows it |
| Traps, starting from what the reader will see go wrong | The doc's own history |

What stays out is quicker to read in the source, and it goes stale at the next edit.

- **Complete means every question is answered and every part the reader will meet is named.** It never means every method is described.
- **One fact, one home.** Put a fact in the doc whose reader needs it most. Other docs link to it. A known fault is two facts: what the user sees and how to avoid it go in the usage guide, and its cause goes in the design doc. Where one page serves both readers, one row holds both.

For example, "`TryRun()` returns false when the budget is 0, otherwise subtracts and clamps" retells the code. "A request with any budget left always runs, and the last one spends what remains, because a bar that shows budget but refuses to run feels broken" is what the code cannot say.

## 5. Make it easy to read
- **Open with a few plain sentences**, in a `> [!abstract]` callout: what it is, what it does for the reader, and the key idea.
- **Start each section with its point**, in a sentence that stands alone. Someone who reads only those sentences gets the whole story.
- **Keep the main line in plain view.** Fold (`> [!info]- Title`) only what most readers skip, such as a derivation or a very long table. A page of closed boxes hides the answer.
- **Pick the form that fits.** Numbered steps to do something, a table to look something up, a diagram when order or branching is hard to follow in words (`mermaid_diagrams` skill), sentences for the rest.
- **Use real names and values:** "set `RetryCount` to 3", never "configure the count property". Explain a project term where it first appears.
- **Treat each command's section table as a menu.** Drop a section with nothing to say, rename one to suit the subject, add one the subject needs. Never leave an empty heading, a section that only says "none", or a link to a doc that is not there.

**Size follows the subject.** Something one doc can explain gets one doc: `Quick Reference.md`, holding all of it, whichever command you are running. Split when two readers would each have to wade through the other's half. A subject that has no `Quick Reference.md` yet gets one with its first doc; [`doc_full.md`](../doc_full.md) §The Quick Reference has its sections. A page in a collection, and one that spans a domain (its `_Hub.md`, a guide), keeps the name its command gives it and brings no Quick Reference.

## 6. Write it
Write the doc yourself with `Write` or `Edit`, never `write_doc`: whoever read the source knows what to leave out, and a second writer working from a spec pads it. The `obsidian_conventions` skill owns links, line endings and vault paths.

Every doc opens with this frontmatter:

```yaml
---
type: architecture            # quick-reference | architecture | usage | guide | retrospective | overview, or the one your command names
updated: 2026-01-31
checked_at: 1a2b3c4d          # the commit you read the source at
sources:                      # what the doc describes; folders where they fit
  - Networking/Retry/
---
```

`checked_at` and `sources` let the next update read only what changed, and let [`/doc_sync`](../doc_sync.md) find stale pages and systems with no page. They replace a changelog. List only what this doc describes: a folder that also holds other subjects makes the doc look stale at every change to them, and hides that they have no page.

## 7. Update a doc
1. **Find what changed.** Read only that, then check the claims it touches:
   ```bash
   git log --oneline <checked_at>..HEAD -- <sources>
   git -C <submodule> log --oneline $(git rev-parse <checked_at>:<submodule>)..HEAD -- <paths inside it>
   ```
   A page in a library's docs folder ([`documentation_structure.md`](documentation_structure.md) §Which docs folder) already records the library's commit and paths, so it needs one command: `git -C <submodule> log --oneline <checked_at>..HEAD -- <sources>`. If that commit is gone, use `--since=<updated>`. A doc with no `checked_at` gets every claim checked. Then check again that it still runs (§3), because a change outside `sources` can retire it. When every claim still holds and the doc meets this standard, change only its `checked_at`.
2. **Rewrite in place**, so the doc reads as if written today. Leave no changelog, strikethrough or "updated" note.
3. **Bring an older doc up to this standard as you go.** Before you cut its text, carry over each reason, decision or trap that the source cannot show. That is the part nobody can recover.
4. **Fewer docs may now do.** Move what still matters into the docs that stay, then ask the user before deleting the rest.

A retrospective is the exception: its past entries never change.

## 8. Check before you finish
1. **Every claim is true.** Go through the doc sentence by sentence. For each one that says what happens, when, how much or why, open the code or data line that shows it, never the comment above it. Be hardest on "only", "every", "never" and "does nothing": look for the case that breaks each one, and say when the claim holds. A reason, a planned intent or a past event has no code line: check it against the record that states it (§3), and keep a reason while the code still behaves the way it says. Fix or cut what neither shows. A confident wrong sentence costs the reader more than a missing one. For a new doc or a rewrite, someone who did not write it then checks the facts again ([`doc_full.md`](../doc_full.md) §3).
2. **Every link, file and folder it names exists.** `python3 .claude/tools/doc_sync.py --page "<doc>"` prints the ones it cannot find. Fix each, unless a retrospective entry names it as removed or never built, or it is not a repository file: a field such as `player.speed`, a name ending such as `_test.json`, a file the program writes, or an example you made up.
3. **It answers the questions.** Reread it as the reader, and answer each question from the doc alone.
4. **Nothing extra is left.** Cut each line that fails §4, or that another doc already says.
5. **Readers can reach it.** Link a new doc from the page that lists its neighbors: its folder's `Quick Reference.md`, or a collection's `_Overview.md`. A new subject, or a guide for a whole domain, also gets its place in `Start Here.md` ([`doc_start_here_update.md`](../doc_start_here_update.md)).

Then tell the user where the doc is, what changed, and anything in the source that looked wrong.
