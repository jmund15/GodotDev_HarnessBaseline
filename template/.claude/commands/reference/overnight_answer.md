---
disable-model-invocation: true
---

# `/overnight off` — the owner is back

Injected by `hooks/overnight_ask_guard.py` when the owner types `/overnight off`. Entrypoint: `commands/overnight.md`.

`/overnight` parks what it cannot decide as `Q` rows in its Close docs. This procedure closes the rows whose premise has lapsed, asks the rest in one sitting and applies the answers. Then the session goes on with its goal, asking each new fork live.

**Rows in reach.** Work this session's own rows when it ran unattended, and the rows of any Close doc or session the owner's notes name. Leave every other doc's rows unasked and untouched, because they belong to the session that works their subject, and tell the owner in one line how many are open there, so they can have those asked too. A session with no run of its own and no such notes works every doc the scan reads. Carry out the owner's other notes beside these steps, and ask no question an answer in them already settles.

## Step 1 — Collect

For this session's own doc, the guard's `[overnight]` line names the open rows; read the doc for their text. For every doc, scan the Overnight dir: `TODO/Overnight` under `<VAULT_ROOT>/<vault_project_dir>`, where `VAULT_ROOT` and `PROJECT_NAME` come from `.claude/baseline.lock.json` substitutions and `vault_project_dir` (`python3 .claude/tools/adaptation.py get vault_project_dir`; its `{project}` is `PROJECT_NAME`) from the `adaptation.json` registry. Vault files can be cloud placeholders, so read each `*.md` there once through the shell (on Windows `pwsh -NoProfile -Command` with `Get-Content`, because a Git Bash read fails on a placeholder) before the scan, then run:

```bash
python3 .claude/hooks/overnight_ask_guard.py --open-questions
```

It also reads `.claude/work/overnight/` in this checkout, where a session that cannot write the vault keeps its doc (a doc still on another branch is not read), and prints `{docs_scanned, open, malformed, resolved, unreadable}`. Report every `unreadable` doc by path; it is never clean. No-op: `open`, `malformed` and `unreadable` all empty → tell the owner no overnight question is open, then run Step 5.

An error that names a missing dir, or the Overnight dir itself listed as `unreadable`, means this machine holds no vault, never that nothing is open. Where it has a read-only mirror, pass that mirror's Overnight dir. Apply the answers, write and archive nothing in the mirror, and name each row that stays open there in the final message, so a session that can write the vault closes it.

## Step 2 — Close lapsed rows

For each `open` and `malformed` row, check the premise it cites against live state: the branch, commit, file, worktree or PR it names. A premise that no longer holds, or a decision already carried out, gets `Resolved: <YYYY-MM-DD> — obsolete — <current evidence>` directly under the row (below its `Evidence:` line when it has one), at its indentation. A fork the owner has since ruled on in any session takes that ruling as its answer and goes to Step 4. Ask no question for either.

## Step 3 — Ask

Ask the remaining rows in batched `AskUserQuestion` calls, 4 per call, one question per row. Each question states the fork and what each option buys as a packet per `CLAUDE.interactive.md` §Answering and asking the owner.

- The row's `Options:` text is the starting set; where that section's ideal answer changes the fork, ask the changed one. Split on `O<n>` or `(a)` markers, else on ` / ` or `;`.
- More than 4 options: quote the full row and offer its first 4.
- A `malformed` row, or fewer than 2 parsed options: quote the raw line and offer `Still open` / `Obsolete`. The tool's free-text answer carries any other decision.
- The row's Recommendation goes first, marked "(Recommended)". A recommendation matching no option is quoted in the question.
- A compound row is asked as its first decision, with the rest quoted.

## Step 4 — Apply

Re-verify each answer's target, then carry it out in this session, and then each `## Left undone` row of that doc the answer frees (`blocked by Q<n>`), because no other list holds that work; the owner's answer is the authorization for both. After both succeed, write `Resolved: <YYYY-MM-DD> — <answer> — <outcome or commit>` directly under the row (below its `Evidence:` line when it has one). A failed apply or freed row leaves the `Q` row open, which keeps the doc out of the archive, and is reported with its error. A row Step 2 closes frees its Left undone work the same way, before its `Resolved:` line. `Still open` writes nothing.

## Step 5 — Archive

After the last apply, move every doc that needs no owner action out of the Overnight dir:

```bash
python3 .claude/hooks/overnight_ask_guard.py --archive-closed
```

It moves each session's Close doc and same-session packets to `archive/` when none holds an open, malformed or unreadable row and that session is not armed, and prints `{archived, kept}` with a reason per kept doc. A kept `archive-target-exists` doc is a name collision: report it. Commit what it moved under `.claude/work/overnight/`.

Report the counts of resolved-obsolete, answered-and-applied, still-open, unreadable and archived rows and docs, plus each failed apply, and go on with the session's goal where it is still open.
