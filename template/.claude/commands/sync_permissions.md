---
description: Sync local and user permissions into the project's settings.project.json.
disable-model-invocation: true
---

Promote `permissions.allow` entries from `.claude/settings.local.json` and `~/.claude/settings.json` into the project, so worktrees and other machines have them.

1. List the entries in those two files that `.claude/settings.json` does not already cover (`Bash(cmd *)` and `Bash(cmd:*)` match the same commands). Ask which to promote. None new → say so and stop.
2. **Never propose a rule that also matches a `git push`:** `Bash(git:*)`, `Bash(git -C:*)`, or any rule with a `*` before the git subcommand. A push must reach the auto-mode classifier.
3. Write the approved entries to `.claude/settings.project.json`. Never edit `.claude/settings.json`, which is generated. Remove the promoted entries from `settings.local.json`, and leave `~/.claude/settings.json` as it is.
4. Run `python3 .claude/tools/baseline_sync.py compose` to regenerate `.claude/settings.json`, then report what was added.
