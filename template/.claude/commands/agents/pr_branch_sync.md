---
disable-model-invocation: true
---

# PR Branch Sync

<!-- Single source of truth for bringing a PR branch up to date with origin/main: -->
<!-- strategy choice, publish route, and per-file-type conflict resolution. -->
<!-- Conflict-marker procedure and abort posture: skills/merge_conflicts/SKILL.md. -->

A sync is: bring the branch up to date with `origin/main`, resolve the conflicts, prove the result, publish. It is the same procedure whether run before a merge or as the merge's mergeability step.

## 1. Choose the strategy

Size the replay from the sync worktree `<wt>`, checked out on the branch: `git -C <wt> rev-list --count origin/main..HEAD`, then check whether the same file recurs across those commits.

| Strategy | When | Why |
|---|---|---|
| `git rebase origin/main` | Replaying the branch's commits one at a time will not conflict the same files repeatedly | Each commit replays individually — conflicts stay small and isolated. |
| `git merge origin/main` | Replaying one commit at a time would repeat the same file's conflict | One resolution pass with full branch context, before resolution fatigue sets in. |

**Rebase path:**

```bash
git -C <wt> rebase origin/main
# Resolve conflicts per §4-5; rebase replays one commit at a time.
# Publish via §2 — do NOT force-push.
```

**Merge path:**

```bash
git -C <wt> merge origin/main
# Resolve all conflicts in one pass per §4-5; merge surfaces them together.
# Build + gate, then push the exact receipt's commit.
```

The conflict resolution rules apply equally to both strategies.

## 2. Publish a rebase by grafting its tree

`hooks/dangerous_shell_guard.py` rejects `push --force`/`--force-with-lease` and `reset --hard` on every path. Run the graft instead of requesting an override:

```bash
T=$(git -C <wt> rev-parse HEAD^{tree})
O=$(git -C <wt> rev-parse origin/<branch>)
MC=$(git -C <wt> commit-tree "$T" -p "$O" -p origin/main -F <msgfile>)
git -C <wt> reset --keep "$MC"
[ "$(git -C <wt> rev-parse HEAD^{tree})" = "$T" ] || exit 1
# Build and gate THIS graft commit before push.
```

`origin/main` is now an ancestor and the remote tip is the first parent, so later reviewed fix/baseline commits remain fast-forwardable. Tree equality proves only graft fidelity; the final gate must run after the graft so commit-sensitive baseline stamps verify the published ancestry.

## 3. Rebase `ours`/`theirs` are INVERTED from merge

- `--ours` = HEAD = `origin/main` + already-replayed commits (the base you are rebasing ONTO)
- `--theirs` = the branch commit being replayed

This is the opposite of merge semantics. After any `checkout --ours/--theirs`, verify the file holds what you expect before staging.

## 4. Decision framework

| Confidence | Action | Example |
|---|---|---|
| **Safe to auto-resolve** | Resolve and continue | Additive-only changes to different sections of the same file |
| **Resolvable with care** | Resolve per §5, verify with build + tests | `.tres` `ext_resource` conflicts, `.csproj` package additions |
| **Stop** | Halt per §6 — do not guess | Logic disagreements, behavioral changes, ambiguous design intent |

> **Default posture: conservative.** If you are not confident the resolution preserves correctness, STOP and present the conflict with both versions and your recommendation. **If ever unsure which side to take, stop and ask — never guess.**

## 5. Category resolution rules

### C# Logic Files (`.cs` — non-test)

| Scenario | Resolution | Escalate? |
|----------|-----------|-----------|
| Both branches ADD new methods/classes (no overlap) | Keep both | No |
| Both modify the SAME method body | **Stop** — behavioral intent matters | **Yes** |
| One branch renames/moves, other modifies | Apply modifications to the renamed version | No, unless semantics changed |
| `using` statement conflicts | Union all `using` statements, remove duplicates | No |
| Registry/Dictionary additions | Keep ALL entries from both branches | No |

### C# Test Files (`.cs` in `Tests/`)

| Scenario | Resolution | Escalate? |
|----------|-----------|-----------|
| Both branches add new test methods | Keep ALL tests from both branches | No |
| Shared fixture changes | Union additions — keep all new fixture entries from both | No |
| Test modifies assertion on same method | **Stop** — expected values may reflect different design intent | **Yes** |
| `[DataPoint]` / `[TestCase]` additions | Keep all data points from both branches | No |

### Godot Resources (`.tres` / `.tscn`)

**Every conflicted authored resource halts the sync before Write/Edit.** Git side selection and text merge can both yield a file that parses but is semantically broken.

1. Save stage-2/stage-3 blobs without changing the worktree under `<scratch>/resource_conflicts/`, where `<scratch>` is the gitignored scratch directory the calling command names for this sync.
2. Write `resource_conflicts.json` there with head OID, path, blob IDs, both intents, recommendation, and `status=awaiting-authoring`.
3. Return `/merge_conflicts <worktree> --resource-receipt <path>`. That runbook starts from one parent's coherent blob, reapplies the other intent by hand in canonical form, verifies the load, and records saved paths/hashes with `status=authored`.
4. On resume, validate the same head/receipt hashes and require zero unmerged rows before staging.

A same-value disagreement, Dictionary edit, scene-node addition, or UID conflict changes the recommendation, never the halt.

### Metafiles

| File | Resolution |
|------|-----------|
| `.csproj` | Union all `<PackageReference>` and `<Compile>` entries. Remove duplicates. |
| `.import` | Remove the conflicted generated file; the regression gate's post-suite import regenerates it. |
| `.uid` / `uid_cache.bin` | Do not hand-edit; classify gate-owned regeneration after the gate import. |
| `.runsettings` | Take newer version (functional config, not accumulated data) |

### Submodule pointers

**A merge moves a submodule pointer without telling you.** The branch's side is usually unchanged from the merge base, so `git merge origin/main` takes main's pointer and raises **no conflict**; nothing in the output names the submodule, and a branch built against its own submodule commit is silently broken by a merge that reports success.

Check every sync, before the build, for each submodule path:

```bash
git -C <wt> rev-parse <pre-merge-sha>:<path>   # what it pointed at
git -C <wt> rev-parse HEAD:<path>              # what it points at now
```

Pick the commit that satisfies every dependency the branch has, never the tip by default: the tip may carry another PR's deletion of something the branch still uses. Never resolve a pointer conflict by picking a side, since both sides may point at commits not on the submodule's main line yet. Stage only the submodule path; during rebase run `git rebase --continue`, never a side commit.

### Claude-Specific Files (`.claude/`)

These files are written by multiple worktree sessions and frequently conflict.

**Accumulative data files** — content from ALL branches must be preserved:

| File | Resolution | Rationale |
|------|-----------|-----------|
| `escape_log.jsonl` | Preserve every valid row. Deduplicate exact rows. | One row per escaped defect, and the tool never rotates the file: a dropped row erases a defect the log was written to keep. |

**Functional files** — take the NEWER (more recently edited) version:

| File | Resolution | Rationale |
|------|-----------|-----------|
| `commands/*.md` | Take the version with more recent edits. If both branches edited the same command, **stop and ask**. | Commands are iterated individually — the latest version reflects most recent improvements |
| `skills/*/SKILL.md` | Take newer version. If both edited same skill, **stop and ask**. | Same as commands |
| `hooks/*.py` | Take newer version. If both edited same hook, check `git log --oneline --format="%h %ai %s" <branch> -- <file>` on both sides to identify which has the authoritative overhaul, then **stop and ask** to confirm. | Behavioral code — can't safely merge without understanding intent |
| `settings.json` | Union all permission entries additively. Never remove permissions. | Permissions accumulate across sessions |
| `scripts/*.sh` | Take newer version | Utility scripts, latest version is authoritative |

**Session artifacts** — safe to discard the branch version:

| File | Resolution | Rationale |
|------|-----------|-----------|
| `plans/*.md` | Keep both (unique filenames, no conflicts expected) | Historical artifacts |
| `settings.local.json` | Take current main version (local-only, not shared) | Per-machine config |
| `hooks/__pycache__/` | Delete and regenerate | Build artifacts |

## 6. Stop conditions

These conflicts **halt the sync**. They are not resolution puzzles — the two sides encode different intents and only the owner can pick:

1. **Behavioral disagreement in one method body** — both sides rewrote the same `.cs` method.
2. **An authored value changed on both sides** — the same `.tres` attribute, or the same scene export, set differently by each branch.
3. **An assertion whose expected value reflects design intent** — both sides changed the expected value of one test.

On a stop:
- **Leave the merge or rebase in place.** Do not `git merge --abort` — it discards the resolutions already built (`merge_conflicts` §3).
- **Publish nothing.** No push, no graft, no gate run.
- **Report**, for each halted conflict: the file, each side's intent in one line, why the choice is not derivable, and your recommended side. A sync whose resolutions are unreported is indistinguishable from one that guessed.

Resume by re-running the sync once the owner has decided.

## 7. Verify after resolving

Build and gate the resolved tree before publishing. A rebase is published through the §2 graft, and the final gate runs on the graft commit, so push that commit alone.
