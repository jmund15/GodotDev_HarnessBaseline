---
paths:
  - "**/cloud-setup.sh"
  - "**/cloud_test_enforcer.py"
---

# Cloud Session Contract (Claude Code on the web)

`CLAUDE_CODE_REMOTE=true` marks a cloud VM: Ubuntu 24.04, 4 vCPU, 16 GB.

## Setup
- The environment's **Setup script** field holds `.claude/cloud-setup.sh`, which installs the pinned .NET SDK, PowerShell, headless Godot mono, xvfb, Godot's X11 libs and a software Vulkan driver (rendering tests need it) into the ~7-day environment snapshot, writing its `SETUP_FINGERPRINT` to `${PREFIX}/.cloud-setup.fingerprint`. Without it, SessionStart runs the same script on every new session and reports `cloud_setup FIXED (... took Ns ...)`. A marker that does not match the repo copy (an older paste or an edit since) reads as a missing toolchain: SessionStart runs the repo copy and reports `FIXED (snapshot script is stale; … paste .claude/cloud-setup.sh into the environment Setup script)`.
- SessionStart then initializes an empty Jmodot checkout or advances a clean one that sits behind its pin, writes `.runsettings`, rebuilds the import cache, builds, fills `.claude/cache/godot-docs/` and exports `GODOT_BIN`/`DOTNET_ROOT`. A dirty, ahead or diverged Jmodot checkout stays as it is and reads `BROKEN`, which skips the import cache and build.
- The platform clones only the last 50 commits. SessionStart fetches the rest for the game and Jmodot and reports `history FIXED`. Never fetch with `--depth`: it cuts the log again, and older commits then read as lost.
- Network: Trusted does not reach `builds.dotnet.microsoft.com`, where `dot.net` redirects, so the .NET install fails there; Full passes. The Godot fallback mirror needs Custom + defaults plus `downloads.godotengine.org` and `godot-releases.nbg1.your-objectstorage.com`.

## Works
Build; GdUnit4 through a bare `dotnet test --settings .runsettings --filter <expr>`, which `cloud_test_enforcer.py` rewrites to import the checkout and run under `xvfb-run` (an `xvfb-run` you type yourself skips the import); a full-suite run and a cold worktree build plus import each run for minutes, so background them, one at a time (a `Starting GodotRuntimeExecutor failed … Connection timeout` with a Passed count below the suite total usually means a missed runtime connect window: rerun that suite alone, and when it repeats, split its filter by namespace; the project's recorded triggers for it sit in `.claude/auto-memory/`, found by searching `GodotRuntimeExecutor failed`); the regression gate through `pwsh` (`commands/regression_gate.md` names the command; start it as the detached job below), with a filtered run above still the fast path for a small change; headless engine runs through `pwsh -NoProfile -File .claude/scripts/engine_run.ps1 --headless`; the Godot MCP (`check_project`; `run_project` in a linked worktree, after `git submodule update --init` there, since a new worktree's Jmodot is empty, and the import its guard names), Xvfb-backed via the launcher `.claude/tools/godot_mcp_launch.cjs`; git and `gh`; every hook, skill, command and agent not listed below; Workflow on claude-* models (the Agent tool is denied); WebFetch/WebSearch; SendUserFile. Test logs: `TestResults/godot_test.log`.

Start a job that can outlast a `run_in_background` tool job's 30-minute kill (a full-suite test run does) as `setsid nohup bash -c '<command>' > <file> 2>&1 < /dev/null &`.

## Absent, and what to use instead
| Absent | Use |
|---|---|
| LSP (cloud never starts plugin language servers) | `Grep('class Foo\b', glob='*.cs')` to anchor, then Read; state the coverage limit |
| semantic-search, context7 (cloud skips repo `enabledPlugins`; only plugins enabled on the claude.ai account load; context7 also needs OAuth in the claude.ai connector settings) | Grep/Glob; the Godot docs cache, then WebFetch. Use a synced plugin tool only after one real call succeeds; semantic-search's model download needs a host the default allowlist lacks |
| ai-worker MCP | Fallback per `CLAUDE.core.md` §9 *Search/fetch and every shell read* |
| Sidecars (codex, deepseek, opencode) | Anthropic Workflow; SessionStart prints no sidecar status line here |
| Obsidian itself, so vault writes | The outbox for a page (`rules/vault_mirror.md` §Changing a vault page in a cloud session); `/worklog` mutations queue to `.claude/worklog-pending.md` |
| Visual playtest, live `godot.log` | Automated tests and `TestResults/godot_test.log` |

## Design vault mirror
`rules/vault_mirror.md` owns the mirror's contract; SessionStart injects it beside the `[vault]` line.

## Git and memory
- Commit and push only on the session's own branch, never `main` or `vault`: the proxy does not restrict which existing branch a push updates. Open a PR through the REST call below. A checkout of an orphan branch (no `.gitignore`) makes the untracked-file check report every cache as new: return to the session branch after it.
- `gh` reads `GH_TOKEN` from the environment's variables, and a session started before the variable changed keeps the old value. The cloud proxy blocks GitHub GraphQL (HTTP 403), so `gh pr create` and `gh pr list` fail with a valid token. Check the token with `gh api user`, list PRs with `gh api repos/<owner>/<repo>/pulls`, and open one with `gh api repos/<owner>/<repo>/pulls -f title=… -f head=<branch> -f base=main -F draft=true`.
- The proxy serves only the repositories attached to the session. Any other repository, a public one's archive included, gets HTTP 403 `is not enabled for this session`, so a second repository cannot be cloned in a plain session.
- The runtime's memory directory is ephemeral here. Write memories to `.claude/auto-memory/` with the `MEMORY.md` pointer and commit them on the branch. SessionStart injects the index as `<auto-memory-index>`.
