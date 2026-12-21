---
decision: it writes harness Python that reads a path at a git revision, defaults a tool's root, or writes, renames or stats shared state
reach:
  - path: .claude/hooks/**/*.py
  - path: .claude/tools/**/*.py
  - path: .claude/scripts/**/*.py
---

# Harness Python: git paths and shared state

A path a tool holds is relative to the harness root, which may sit below the git toplevel (this repo's `template/`). Hand git a form that resolves from the cwd: `rev:./path` (never `rev:path`), an absolute path or argv (never relative `--stdin-paths`), `--relative` on `diff`, `show` and `log` name output, and no `--full-tree`; `ls-tree`, `ls-files` and `status --short` are cwd-relative already. A tool's default root (no `--repo`/`--root`) is `CLAUDE_PROJECT_DIR` where it already reads one, else `_checkout_root.harness_root()`, never the raw cwd (a shell drifts into subdirectories). `tests/test_nested_root_git_forms.py` plants a nested root and a root-equals-toplevel repo: add a case there for a new tool that reads a path at a revision or defaults its root.

## Shared per-session state is atomic or it bricks a session

Hooks fire concurrently on one tool call and share
`~/.claude/.routing_state/<sid8>.json`. `open(path,"w")` truncates first and fills after, so two
writers interleave into one complete document plus a fragment. Use `hooks/_hook_state.py`:
`update_json_locked(path, updater)` for every read-modify-write (per-file lock, salvage read, atomic
replace), and `write_json_atomic` only for a whole-file write that reads nothing back. A read, change
and plain write, even an atomic one, drops fields a sibling hook saved in between. Salvage stops existing damage from being permanent.

A rename onto a file another process may hold open (a state, record, inventory, cache, log or vault file) goes through `replace_path` in the same module, or the `Move-FileIntoPlace` function from PowerShell: Windows refuses a bare rename while a reader holds the target. A rename no other process can hold (a fresh name, a destination proven absent) stays bare and says why on its own line or the comment line above: `# bare-rename: <reason>`. `tests/test_hook_state.py` scans every hook for an unlocked writer, and `hooks/`, `tools/` and `scripts/` for a bare rename with no stated reason.

A listing and the stat of its entry are not atomic either: another process can remove the entry between `glob`, `listdir`, `scandir`, `walk`, `iterdir` or `rglob` and the `stat`, `lstat`, `getmtime` or `getsize` that reads it, and the bare stat then raises. Read such an entry through `_hook_state.stat_present` or `by_mtime`, or stat it inside a `try` that catches `OSError`. `tests/test_hook_state.py` scans `hooks/`, `tools/` and `scripts/` for the bare pair.

A content id a later step resolves (a review ledger blob, a fold snapshot) is stored when computed: `.claude/hooks/_git_objects.py` is the one seam that runs `git hash-object`, its `store_*` calls pass `-w` and return the id, and its compare-only calls return no id a caller can record. An unwritten id strands its record when the file moves on; the project's frozen-blob proof asserts the seam is the only call site.

Append-only state also needs rotation, a stale-sweep, or a size cap (`instruction_quality` §15). The exemption is an append-only log whose rows a reader must see in full: `escape_log.jsonl` stays unrotated because a dropped row would silently restore the coverage it revoked, and `.gitattributes` gives it `merge=union` on that basis: a rotation or rewrite path added to it removes the attribute, since a union merge keeps both sides' lines wherever hunks conflict. Any other append-only state still rotates and keeps git's text merge.
