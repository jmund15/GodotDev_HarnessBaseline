---
disable-model-invocation: true
---

# `/workstation_setup` — per-clone git config (Phase 0)

Git config is per clone and shared by its worktrees, except step 3's, which is the user's. Apply each setting, then confirm it with the `--get` named beside it.

1. `git -C <repo> config core.hooksPath .claude/githooks`; `git -C <repo> config --get core.hooksPath`
   prints `.claude/githooks`. Its commit-msg hook re-checks at commit time that the commit reverts no
   peer's commit, and runs every commit judge on the index git writes.
2. `git -C <repo> config merge.baseline-lock.driver "python3 .claude/tools/lock_merge.py %O %A %B"`; `git -C <repo> config --get merge.baseline-lock.driver` prints that command. Until this runs, `.gitattributes`'s `merge=baseline-lock` falls back to git's text merge. Register the runner-written durations file's driver the same way: `git -C <repo> config merge.measurement-cache.driver "python3 .claude/tools/lock_merge.py --measurement %O %A %B"`, which `git -C <repo> config --get merge.measurement-cache.driver` prints. Without it, that file conflicts on `updated_at` at every rebase.
3. `git config --global core.longpaths true`; `git config --global --get core.longpaths` prints `true`.
   Deep paths under a worktree (tracked files, a scratch clone) pass Windows' 260-char path cap: without
   it `git worktree add` aborts with `Could not reset index file to revision 'HEAD'`, and `git worktree
   remove` dies partway, deleting the `.git` link first and leaving a folder no guard can tie to a
   repository. Every repository on the machine meets these paths (the shared base's clones, sibling
   projects), so one per-clone setting leaves the rest exposed.
4. Changed-path Bloom filters for the path-limited history walks (`git log -- <path>`,
   `rev-list -- <path>`) the commit guards and the loss floor run: `git -C <repo> config
   commitGraph.changedPaths true`, `git -C <repo> config gc.writeCommitGraph true` and `git -C <repo>
   config fetch.writeCommitGraph true`; each `--get` prints `true`. Seed with `git -C <repo>
   commit-graph write --reachable --changed-paths` (a re-run is a no-op once the graph is current),
   then `git -C <repo> commit-graph verify` exits 0. The two write settings rewrite the graph after
   gc and fetch, and `changedPaths` makes every rewrite include the filters, so no later step has to
   remember them. Never run `git maintenance start` or register a scheduled task: that adds
   persistence to the machine.
