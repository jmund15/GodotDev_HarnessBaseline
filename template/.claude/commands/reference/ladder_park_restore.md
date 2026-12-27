---
disable-model-invocation: true
---

# Park or restore a ladder row

The steps of [`ladder_ingest.md`](../ladder_ingest.md) §Park or restore a row, which holds when a row waits and whose yes a move needs. Sections named below are that command's.

**Park:** show the owner the row and why no route reaches it. On yes, move the row to the archive under its own heading, with what would bring it back.

**Restore** (a name the archive does not hold stops with the names it does; a row already on the ladder needs no restore, so offer to delete its archive copy):

1. Add the route: the registry row and its launcher, until `python3 .claude/tools/model_registry.py --check` exits 0, `python3 .claude/tools/model_registry.py resolve <alias>` prints the row, and the transport's launcher `--check -m <alias>` prints `OK`. A route the registry already serves is done.
2. Audit the row as a version takeover (§What lands on the ladder, *Version takeover*), because its cells are as old as the day it was parked.
3. Show the owner the audited row and the tiers it should claim. On yes, move it into the Role guidance table, delete it from the archive and set those tiers in registry `roles`, without which `for-role` never lists it.

Done: `python3 .claude/tools/ladder_prose_check.py` exits 0.
