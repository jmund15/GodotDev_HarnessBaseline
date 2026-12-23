---
disable-model-invocation: true
---

# `/session_audit` — conditional seats

Read at `/session_audit` when a conditional seat is admitted: §Frozen inputs and §Harness-Quality Trigger whenever the roster includes `sa-harness-quality` (freeze before §1a's empty-subject exit or any ledger check); §Architecture-Sweep Trigger and §Cross-unit Trigger when their seat is admitted. Entrypoint: [`../session_audit.md`](../session_audit.md).

## Frozen inputs

Before either the empty-subject exit or any ledger check, `prepare` freezes §Harness-Quality Trigger's inputs when the roster includes `sa-harness-quality`: the spec's `sessionAudit` block runs `session_audit_inputs.py freeze` in process before the ledger plan. The block carries `sessionBase`, `baseRef`, `files`, `widen` and `committedOnly`, so no separate freezer call is typed. `widen`, true under `--lens sa-harness-quality`, unions the default outgoing range's doctrine paths into the subject, including prior-session, deleted and rename-source paths. Rebuild the code and harness sets from the frozen list. For widened paths whose dirty hunks the scoping rule excluded, name them in `committedOnly`; keep their committed inputs, not their peer's hunks. Use the packet's committed copies instead of reading those paths' working files. A failed freeze stops the audit.

A harness-quality seat reads changed harness text, so it runs while `uncovered` prints a file for it and not otherwise. Keep deleted paths through dispatch and recording; `uncovered` drops absent paths. Never narrow the frozen commit population to commits attributed a final blob.

## Harness-Quality Trigger

`prepare` fills `{{DOCTRINE_COMMITS}}` with a pointer to `inputs.doctrineCommits`: every outgoing doctrine commit's full SHA, subject and body. The packet's range is `<base-ref>..HEAD` when `--base-ref` is passed (an audit of an already-pushed range passes its base), else `upstream..HEAD`, else `origin/main..HEAD`. An explicit push refspec can owe a different range. It fills `{{HARNESS_HUNKS}}` with one line per packet subject diff: its path and `bytes: <size at session base> → <frozen current size>`; an untracked file's diff is its whole content with `bytes: 0 → N`. Both are pointers because the must-read list below delivers these files; an inlined copy doubles the seat's reading.

Append `inputs.mustRead` to this seat's must-read list. Deleted paths and rename source paths stay in the subject, and their deletion diffs are must-read inputs. Preserve the frozen `head` and `blobs` paths through §Ledger plan and Phase 3; new commits never join this run's input set.

## Architecture-Sweep Trigger

When triggered, fill its `{{DESIGN_LIST}}` with the major designs, naming each mechanism and its key files/seams so the agent judges designs, not diffs. **Subjects** are the designs of the seat's own files (§1b). **Covered designs** are the designs of the rest of the subject list as given (the range, `--files` or `--files-from` list before §1a narrows it), named with their paths; the seat judges them only for their interaction with the subjects. Under `--ignore-ledger` every file is a subject. Its SUPERIOR-ALTERNATIVE findings are implemented this session unless a defer reason in `worklog_reference` §Do-now gate holds.

## Cross-unit Trigger

Fill `{{UNIT_LIST}}` from `python3 .claude/tools/review_ledger.py rows --subject session:<sid> --units`: one block per unit, its key and its file paths. When the units' files exceed what the seat reads in one light pass, list each unit's seam files only (where one unit reads, calls or states another's contract) and name the rest by unit key. The seat's CONTEXT carries doctrine pointers only, never a file's content. Judge the width from the set: when the units fall into clusters that do not reference each other, write each cluster's paths to `.claude/scratch/session_audit_<sid8>_cluster_<n>.txt`, one per line, and run `/session_audit --files-from <that file> --lens sa-cross-unit` once per cluster, each run seating the one `sa-cross-unit` seat. Set effort by how deep an interaction defect can hide across the units (`orchestration` §5). The report states the sizing and its basis.
