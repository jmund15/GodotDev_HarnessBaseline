---
disable-model-invocation: false
allowed-tools: Bash(git log:*), Bash(git diff:*), Bash(git show:*), Bash(git branch:*), Bash(git rev-parse:*), Bash(git fetch:*), Bash(git -C Jmodot *), Bash(gh pr list:*), Bash(gh pr view:*), Glob, Grep, Read, Write, Edit, SlashCommand
description: Write the owner's short list of things to check by playing
---

# /pr_test_checklist — the owner's play list

The owner opens one short list and plays it. It holds only what a person must judge: what changed that they can see, hear or feel, how to reach it, and what to judge. It serves a PR and landed work alike.

## Arguments

`/pr_test_checklist [#<PR> | <branch> | <base>..<head>] ["<title>"]`

| Source | Diff to read |
|---|---|
| *(none)* | the current branch, as `<branch>`; on `main` there is none, so print the two lines below and stop |
| `#<PR>` | `gh pr view <N> --json baseRefName,headRefName,headRefOid`, then `git fetch origin <baseRefName> pull/<N>/head`; `git diff origin/<baseRefName>...<headRefOid>` |
| `<branch>` | `git fetch origin main`; `git diff origin/main...<branch>` |
| `<base>..<head>` | landed work: `git diff <base>...<head>` |

Anything else prints `accepts: [#<PR> | <branch> | <base>..<head>] ["<title>"]` and `example: /pr_test_checklist 1a2b3c4..HEAD`, and stops.

## 1. Read the whole diff

Read the whole range on every run, never only the commits since the last one: a list updated from new commits has missed changes. A moved paired-repo gitlink (`adaptation.json` `paired_repos`) adds `git -C <repo> diff <old> <new>`. Commit messages point the way; the diff decides, because a `refactor` or a tuned data value can change what the player gets.

Take each change a player, or the owner working in the editor, would notice, and ask who can settle it:

- **A test or an agent playing the build** (the project's agent playtest command): a number, a log line, a state, anything a frame shows. It stays off the list.
- **Only a person:** feel, timing, readability, how it sounds, whether it looks right, whether it is fun, or an editor action that no test or agent drives. It is an item. A new or reworked system also gets an item on whether playing it is satisfying.

A topic `playtest.md` (`/mvp_plan`) covering this work supplies items under the same test, with a wikilink back.

## 2. Make each item reachable

Each section's **Do this:** line is the ordered steps that put its subject on screen, ending at a keypress such as "Run Current Scene (F6)". Use a tracked scene that already places the subject; else invoke the project's playtest-scene command, where it has one, with the names the items use. An encounter a weighted selector only may pick is not a route. A change with no route goes under **Can't play yet** with what is missing, so it is never dropped.

Read each value an item names from the `.tres`, `.tscn` or `.cs` at the head, and check that the screen shows it: a bar scaled by current/max cannot show a raised maximum.

## 3. Write the file

The folder is `DevProjects/{{PROJECT_NAME}}/Claude/TODO/PRTesting/` (`obsidian_conventions` owns vault writes).

| Source | File |
|---|---|
| a PR | `<N>-<branch>.md` (`claude/` stripped, `/` → `-`) |
| a branch with no PR | `<branch>.md`; rename it when the PR exists |
| landed work | `Landed.md`, one file for all of it: each range is a `## <date> <title>` block with its sections at `###`, newest first |

A PR reopened after its list moved to `PR Pipeline Archive/PRTesting/` gets the file back.

```markdown
# <plain title>
**Built from:** `<base>..<head>` · **Worktree:** `<path to open in Godot>` · <YYYY-MM-DD>

## <what changed, in the player's words>
**Do this:** <steps>
- [ ] <what to judge>

**Your notes:** 

## Can't play yet
- <change>: needs <what>
```

In `Landed.md` each block carries its own **Built from:** line.

Write for a player with no session context: no file names, mechanism or agent evidence. One **Do this:** holds the boxes one staging can show; a different staging is a new section. A box states what to judge, and the actions stay in **Do this:**. Boxes sit under headings, never in callouts or tables, because the owner's Task Genius plugin counts them per heading.

**An existing file** keeps every ticked box and every **Your notes:** text word for word, with their sections, even where a new run would leave them out. Add, correct or remove only unticked boxes in sections without notes. An older list keeps its sections; its agent-made `## Appendix` goes unless it holds a tick or a note. A `Landed.md` block whose boxes are all ticked moves, notes included, to `PR Pipeline Archive/PRTesting/Landed.md`.

## 4. Report

Give, in this order:

1. Each non-empty **Your notes:** line, quoted: it is an issue the owner reported.
2. `Left off:` the noticeable changes a test or an agent settles, one phrase each, so a wrong call shows.
3. Last, one of these lines, which merge and pre-PR steps read:
   - `Play list: built, <file> at <head>, <N> boxes`
   - `Play list: played by the owner, <file> at <head>` (every box ticked, or the owner says they played it)
   - `Play list: not needed, because <why nothing here needs a person>` (no file is written)
