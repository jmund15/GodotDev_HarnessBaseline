# Evidence Contract

The one contract every claim, finding or verdict an engine returns checks its evidence against. `tools/verify_claims.py` is the one executable implementation; `schemas/evidence.json` is the machine twin. A claim carries `evidence: [item, ...]`, one item per source.

A claims block is a ```` ```claims ```` fence holding one JSON object per line: `{"claim": "<the fact>", "evidence": [<items>]}`.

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

## Load-bearing claims

A claim is load-bearing when changed text or a recorded decision rests on it: a cause, a count or a ruling. The commit message or decision states it in plain words with where it was seen (a path, a commit, a command). It owes no block or other record, because a check of the record passes while the claim is false. The claim itself is tested at its source: `/codify` tests its diagnosis before it lands, and the harness reviewer tests the claims a change rests on. A claim over a set (a count, always, never) is tested over the whole set, never on one member.

The public shared repo's messages name only what that repo tracks (`instruction_quality` H14), because a private word, once published, cannot be taken back.

## Task decisions

Record a decision later work rests on with `task_record.py add <task_id> decision <text>`. When it rests on a fact that can change, add its source with `--evidence-item '<json>'`, one item per source: `add` refuses an item that does not verify, and `check <task_id> --rerun` tests the stored ones again. Replace a decision whose source no longer holds with `add ... decision ... --supersedes <Dn>`. The order of the next steps is no decision: `task_record.py set <task_id> --next <text>` holds it, and the next `set --next` replaces it.

## Forbidden shapes

- Several sources joined in one string: one item per source.
- A re-rendered structure such as a Python repr of JSON: quote the file's raw bytes.
- A `memory:` prefix: cite the memory file's path.
- A prose `verification` sentence for an `absent` claim: use a `{command, output: ""}` item.
