# .claude/hooks/ — artifact classes

Three kinds of file live here; consult before assuming a file is dead. This README documents the
pure layer. The coding and godot layers add sub-hooks to the same dispatchers, entry points and
command CLIs; each of those files documents itself in its docstring.

1. **Event hooks** — registered in `settings.json` `hooks`. The chain a dispatcher runs is the tuple in
   its own code, never a list here:
   - `pre_bash_dispatch.py` (Bash/PowerShell/Monitor/TaskStop family behind the fail-closed entry `pre_bash.py`):
     `HOOKS`; its commit guards are `COMMIT_JUDGES`.
   - `pre_workflow_dispatch.py` (Workflow|Agent family): `HOOKS`.
   - `pre_edit_dispatch.py` and `post_edit_dispatch.py` (Write|Edit family): `CHAIN`.
   - `prompt_dispatch.py` (UserPromptSubmit): `CHAIN`, run concurrently in one process; `AUDIENCE` marks a
     member `owner` (a prompt a person typed) or `any`.
   - `pre_read_dispatch.py` and `post_read_dispatch.py` (read/search family): the modules each imports at
     its top.

   Each dispatcher imports its sub-hooks in-process. A sub-hook keeps a standalone `main()` for testing.
   Other entry points: `prompt_memory_loader.py`, `prompt_git_state_delta.py`, `session_context_loader.py`,
   `transcript_backup.py`, `runaway_scan_reaper.py` (`check()` runs in-process from the dispatchers; its own
   registrations cover the tools no dispatcher covers) and the compaction hooks
   (`compact_directive_ledger.py`, `compact_directive_anchor.py`, `sidecar_recompact_reprompt.py`).
2. **Libraries** — imported, never registered: `_transcript_summary.py`, `_owner_text.py` (the one
   owner-row parser; kill_guard and the digest each project it),
   `_job_prompt.py` (a job's own dispatch prompt: amend_delivery's key line and the declared `runs` a
   delegate's ledger row is admitted on) and
   `_file_lock.py` (the open-handle lock behind `_hook_state` and orchestration metrics).
3. **Command CLIs** — invoked by slash commands, not events. The pure layer ships none; the higher
   layers name theirs from the command that runs them.

Output-channel rules: `instruction_quality` skill §13 — model-visible advisory output on
Pre/PostToolUse is `hookSpecificOutput.additionalContext` JSON ONLY; stderr is exit-2-only.
Audit principles for this directory: `instruction_quality` skill §13–§16.
