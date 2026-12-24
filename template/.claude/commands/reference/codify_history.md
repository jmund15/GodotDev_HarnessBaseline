---
disable-model-invocation: true
---

# `/codify` — searching the rule and its fix history

Read at `/codify` Step 0 item 5, before writing anything. Entrypoint: [`../codify.md`](../codify.md).

Search the `.claude/` of the checkout that holds the file this pass will edit for the rule at that choice: semantic search for the session project's own files; for shared doctrine, which is edited in the base checkout and which semantic search cannot reach, `git -C <base checkout> grep -n -i '<the choice's terms>' -- .claude/`, never the session project's pulled copy.

Read each hit's fix history: `python3 .claude/tools/autolearn_outcomes.py history --target <hit path> [--target <hit path>]...`, and, for fixes older than the ledger, the hit's memory file and the home's `git log`.

A fix of the same choice may have landed in another home or outside `/codify`, so also search by the choice: `git log --oneline -i --grep '<the choice's terms>' -- .claude/` and the ledger's signal and reason text (`rg -i '<terms>' .claude/autolearn_outcomes.jsonl`). For a shared-doctrine choice, search the baseline clone too (`baseline_sync.py` `CACHE_CLONE`): `git -C <that clone> log --all -i --grep '<the choice's terms>'`; the publish commit's body carries each row's reason.

The owner may have ruled on the choice in an earlier session. `python3 .claude/tools/session_digest.py --owner-words .claude/scratch/<run>/owner_words.md` writes every message they sent in this project's sessions on this machine to one file: search it for the choice, and read each hit whole.
