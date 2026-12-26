---
paths:
  - ".claude/tools/vault_sync.py"
  - ".claude/hooks/vault_mirror_start.py"
---

# Design vault mirror

In cloud sessions, SessionStart prints `[vault] vault mirror: <sha>, last vault change <date> (<N> h ago), at <dir>`. The read-only mirror of the folders `tools/vault_sync.project.json` names is under `~/OneDrive/Documents/ObsidianVault/DevProjects`, where `vault_read.py` resolves the vault. Map a workstation's `<home>/OneDrive/...` path to `~/OneDrive/...`.

The date is the last commit that changed the vault, not the fetch time; a quiet vault can read old while in sync. `AI/` is never mirrored. A design fact absent from the mirror is unavailable; never reconstruct it. `[vault] vault mirror UNAVAILABLE: <reason>`, or no `[vault]` line, means design docs are unavailable: report that gap rather than use an old extract as current evidence.

## Changing a vault page in a cloud session

A command or skill that writes a vault page works here through the outbox, a tracked folder the next workstation sync merges into the vault:

1. **Open the page:** `python3 .claude/tools/vault_sync.py edit "<path under DevProjects>"`, with as many paths as you need. It prints the file to edit, under `.claude/vault-outbox/pages/`. A path the vault lacks starts an empty page. `delete "<path>"` asks for a page to go, under the same owner's yes a workstation needs.
2. **Edit that file.** The mirror shows it at once, so every tool that reads the vault sees the edit. A file written into the mirror any other way is lost at the next session start.
3. **Commit `.claude/vault-outbox/` whole and land it on the default branch.** An edit left on another branch waits there. The first sync after a workstation fetches it merges it in, and keeps what the owner changed in the page meanwhile.

`vault_sync.py pending` lists what the vault does not hold yet. For a generated page (an index its tool rebuilds), open the page, then run its tool, which writes through the mirror into the outbox. Worklog changes queue by `commands/reference/worklog_cloud.md` instead, because each is an operation on one shared list.

## An edit that did not merge

A workstation's SessionStart line `[vault] NOT MERGED` names edits from the cloud that the sync left out, with the reason; `sync_status.json` `heldEdits` has them all. The live page is as the owner left it. For each, compare `.claude/vault-outbox/pages/<path>` with the live page, write the text that keeps both intents into the live page, then run `python3 .claude/tools/vault_sync.py drop "<path>"` and commit. Where the two say opposite things, ask the owner. For a generated page, drop the edit and run the page's tool. An edit refused for a key pattern is reworded in the outbox instead.

## Held-back paths

A workstation's SessionStart line `[vault] sync pushed but HELD BACK` means the sync pushed everything except the listed paths. `[vault] sync REFUSED` with this rule cited means it pushed nothing and names the paths it holds. Each line shows at most the first few paths; the full list is in the sync status file. Open each path and act on its reason:

- **A key pattern (`secret`).** A real key: run `python3 .claude/tools/vault_sync.py mask "<path>"` (quote the path), then tell the owner to rotate that key, since it sat in the vault. A key-shaped example (a placeholder or a documented format): reword it so it no longer matches the pattern.
- **`blank`.** The file holds only zero bytes: its text is lost on this machine, and the `vault` branch still holds the last pushed copy. Run `git fetch origin vault`, read `git show "origin/vault:<path>"`, and write those bytes back to the file. If that copy is blank too, take the newest good one from `git log origin/vault -- "<path>"`. If the branch never held the path, tell the owner the text is lost.
- **`forbidden`.** The path is one the sync never carries. Leave it in place and tell the owner.
