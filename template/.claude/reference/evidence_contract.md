# Evidence Contract

The one contract every claim, finding or verdict an engine returns checks its evidence against. `tools/verify_claims.py` is the one executable implementation; `schemas/evidence.json` is the machine twin. A claim carries `evidence: [item, ...]`, one item per source.

## Items

Each item is exactly one of four kinds.

| Item | Checker semantics |
|---|---|
| `{file, quote}` | `file` is a repository-relative or absolute path, optionally `:N` or `:N-M`, or a commit: `git <sha>`, `git show <sha>`, `commit <sha>` or a bare 7-40 hex sha; an existing path wins. `<sha>:<path>` reads that file at the commit. `path` is read as `file`. VERIFIED when the normalized quote (in-order `...` gaps allowed, both sides case-folded, a leading `path:N:` or `N:` grep prefix stripped) occurs in the normalized file or the commit's `git show` text, except a session transcript's picked AskUserQuestion label, which the `{owner}` row's label rule decides. UNVERIFIED when the file is readable and the quote is absent, the path does not exist at that revision, or the sha does not resolve (`unresolved-commit`). UNCHECKED (`unreadable`) when the file exists but cannot be read, for example a dehydrated OneDrive vault file. The line range is reported (`rangeHit`), never decisive, because lines drift. |
| `{command, output}` | A read-only command from the allow-list, matched by full argv shape per subcommand and never by subcommand name alone: `git grep`, `ls-files`, `ls-tree`, `log`, `show`, `branch`, `check-ignore`, `cat-file`, `rev-parse`, `diff --stat\|--name-only`, `status --short`. Each subcommand has a positive option allow-list: every permitted flag is spelled in full, a grouped short option is split and each letter checked, and any unlisted `-` or `--` token (an abbreviated long option included) is refused, as is a git-level option before the subcommand, except one leading `git -C <dir>` whose `<dir>` is a repository-relative path with no `..` naming an existing directory under the subject root, where the command runs. `check-ignore` accepts `--no-index`. Parsed with `shlex`, run without a shell from the subject root under a timeout, refused on `\| ; & > < $ \``. VERIFIED when the command exits 0 (or 1, a no-match `git grep`) with empty stderr and the normalized `output` occurs in stdout, or when `output` is `""`, stdout is empty and every pathspec the command names matches at least one tracked path. An empty result over a pathspec that matches nothing, any other non-zero exit, or any stderr is UNCHECKED (`vacuous-scope`). UNVERIFIED otherwise. UNCHECKED (`not-runnable`) outside the allow-list, UNCHECKED (`timeout`) past the timeout. This leg covers tool output, git history (`git show <rev>:<path>`, `git log`), counts (`git grep -c`) and `absent` claims. A `git show <rev>:<path>` item names a fixed revision (a SHA), never `HEAD` or a branch: the ref moves once the commit lands, and a later check reads the new text. Any other rev is UNCHECKED (`moving-ref`). |
| `{owner, question?, task?}` | The owner's verbatim words. VERIFIED when an owner turn of the session transcript holds them (`_owner_text.owner_turns`), or, when `task` names a task record, when a row of that record holds them and re-resolves now (`task_record._condition_row` status `fresh`: its `message_id` turn in its stored transcript still holds the quote, and `delegate` is false). A `DELEGATE`, `MISSING` or `UNRESOLVED` row is UNCHECKED. An owner turn includes the owner's answer to an `AskUserQuestion` call. The picked label verifies only when `question` holds the question that call asked, matched against the same answer. A bare label is UNVERIFIED `answer-without-question`, and the assistant's question alone is never the owner's words. The same label rule decides the label cited as `{file, quote}` on a session transcript, so the label gets one verdict whichever leg cites it; the transcript file's other text is not a picked label and keeps the file leg's verdict. A runtime envelope such as `<task-notification>` is not an owner turn. UNCHECKED when neither the transcript nor the named record can be read; UNVERIFIED when the transcript is readable and no turn holds the words. |
| `{url, quote, artifact?}` | External. A fetched `artifact` (from the `fetch_source.sh` manifest) is checked like a file. Without one the item is UNCHECKED (`external`). |

## Claim verdicts

VERIFIED when every item is VERIFIED. UNVERIFIED when any item is UNVERIFIED. UNCHECKED otherwise, including a claim with no items, a claim whose only evidence is external, and polarity `unclear`. Only VERIFIED keeps `confidence: verified`.

UNCHECKED (formerly `NOT-APPLICABLE`) is counted and shown, never folded into a pass, and a claim with any UNCHECKED item is never VERIFIED.

## Load-bearing premises

A claim is load-bearing when it is a premise of a doctrine commit or a `task_record.py` decision. A doctrine path is a `.md` file admitted by `hooks/harness_edit_skill_reminder.py`'s `is_harness_file`; `is_doctrine_path` is its shared markdown predicate. `auto-memory/**` and `plans/**` are excluded, along with the predicate's other non-guidance paths. Code edits are excluded; their proofs gate them. An owner-facing claim is checked when it drives one of those edits or decisions, not when it is spoken.

A `decision` doctrine commit owes a fenced `premises` block when its change rests on a claim (a cause, a count or a ruling). The block has one JSON object per line: `{"claim": "...", "evidence": [items]}`. State the load-bearing claims using the Items contract above. A premise over a set (a count, or a claim that something always or never happens across a procedure, a file set or a range) carries evidence that shows the whole set it ranges over: every step of the procedure, every member, never the one line that shows one case. For a count, one item lists the set: `git grep -l`, or a path-scoped `git log --format=%h <range> -- <path>` with both range bounds written out. A second item over the same range and path shows what the members share, such as an empty `--grep=premises` for members that carry no block. A count inferred from other reads, or taken over a range with no pathspec, can name members the claim never meant. An owner-directed edit uses an `{owner}` item; executing another session's ruling uses `{owner, task}` so the quote resolves against the task record's checked owner turn.

````
fix(harness): apply the requested edit

```premises
{"claim": "the owner requested this edit", "evidence": [{"owner": "<verbatim owner quote>", "task": "<task id>"}]}
```
````

In the public shared repo every item resolves in that repo: a file or commit it tracks, or a command run in it. An owner's words, a consuming project's file, a scratch path and a session transcript stay out (`instruction_quality` H14), because a private word, once published, cannot be taken back. Record a claim that rests on such evidence first in the consuming project, as a `task_record.py` decision, whose `--evidence-item` write refuses an item that does not verify. Its block line then names that task and carries no items: `{"claim": "...", "task": "<task id>", "evidence": []}`. The line reads UNCHECKED in the shared repo; a reviewer in the consuming project checks the decision.

No commit-time check reads the block: `verify_claims.py` verifies it when a reviewer or command runs it, and it is not judged at push.

## Task decisions

Record each load-bearing claim with `task_record.py add <task_id> decision <text> --evidence-item '<json>'`, repeating the flag for each item. A prose citation or a file hash does not check a premise. `add` accepts an entry without items, but `show` marks it `UNCHECKED` and `check` exits nonzero, with or without `--rerun`. A readout of `stored` means items are present, not that they were just verified.

Read the decision to judge which premises need evidence and whether the items support them. Replace an active unsupported decision with an evidenced one using `add ... decision ... --supersedes <Dn>`. A sequencing choice with no factual premise needs no token evidence and is not a decision: record it as the next step, `task_record.py set <task_id> --next <text>`, which `check` does not read and the next `set --next` replaces. A reason that must outlive that step is a premise: record it as a decision with the item that shows it.

## Forbidden shapes

- Several sources joined in one string: one item per source.
- A re-rendered structure such as a Python repr of JSON: quote the file's raw bytes.
- A `memory:` prefix: cite the memory file's path.
- A prose `verification` sentence for an `absent` claim: use a `{command, output: ""}` item.

## Legacy adapter

`verify_claims.items_of` converts a string `evidence` plus `file` into items: it splits the string into fragments and checks each; a fragment it cannot locate is UNCHECKED. `file: null` gives UNCHECKED (`no-file`). Splitting cannot create a false pass, because every fragment must match.
