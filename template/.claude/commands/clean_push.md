---
description: Commit and push all dirty files; /commit_push is session-only
allowed-tools: Bash(git add:*), Bash(git status:*), Bash(git commit:*), Bash(git push:*), Bash(git diff:*), Bash(git log:*), Bash(cd *), Bash(python3:*)
---

## Scope

This command ensures the current branch is **completely clean** — all changes committed, submodules synced, and everything pushed to origin. Unlike `/commit_push` (session-scoped), this sweeps up ALL dirty files regardless of when they were modified, finished work of other sessions included. A file a live peer session may still be working on stays uncommitted and is reported, because the sweep would publish it half-done ([`CLAUDE.interactive.md`](../CLAUDE.interactive.md) §Peers says when a peer's work is done).

Arguments are those of [`/commit_push`](commit_push.md) §Arguments.

## Context

- Current git status: !`git status`
- Current git diff (staged and unstaged changes): !`git diff HEAD`
- Current branch: !`git branch --show-current`
- Recent commits: !`git log --oneline -10`

## Your task

Follow [`/commit_push`](commit_push.md) steps 2–8 over every dirty or ahead file in §Scope, with these differences:

- **Step 1 is skipped.** §Scope sets the files, not this session's edits.
- **Step 3 trigger.** Read `adaptation.json` `paired_repos` for the list; a listed repo that is dirty or ahead of origin is committed and pushed first per the rule file `adaptation.json` `paired_repo_rules` names for it, whoever changed it, with §Scope's exception for a live peer.
- **Step 6** pushes through `/commit_push`: to the land branch, or after `harness_tests.py --range <upstream>..HEAD` passes where no `main_check` is declared.
- **Step 7 done-condition.** This repo and each paired repo are clean, apart from files left to a live peer, and pushed: up to date with origin, or HEAD on the land branch when `/commit_push` step 6 pushed there.
