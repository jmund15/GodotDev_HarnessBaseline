---
disable-model-invocation: true
---

# `/workstation_setup` — Land runner steps

Read at `/workstation_setup`'s land-runner phase on a machine the user lands from. Entrypoint: [`../workstation_setup.md`](../workstation_setup.md).

1. **Registered and online.** `<label>` is the project's runner label, the one the repository variable `MAIN_CHECK_RUNNER`
   (a JSON label array) names. `gh api repos/:owner/:repo/actions/runners --jq '.runners[]|{name,status,labels:[.labels[].name]}'`
   lists `<label>` with status `online` and labels `self-hosted`, `Windows`, `X64`, `<label>`.
   Absent → BLOCKED-ON-USER. A registration token is a secret, so give the user these commands
   and run none of them: `gh api -X POST repos/:owner/:repo/actions/runners/registration-token --jq .token`,
   then, in the `<label>` runner directory (the runner version `reference/project_stack.md` pins),
   `.\config.cmd --url https://github.com/<owner>/<repo> --token <token> --name <label> --labels <label> --unattended`.
2. **Starts at logon, comes back when it stops, never times out.** `Get-ScheduledTask '<label> runner'` exists and is
   Running. Its action is `pwsh.exe -NoProfile -WindowStyle Hidden -Command "& .\run.cmd"` in the runner directory. It has
   two triggers: one at logon, and one that repeats every few minutes. The repeating one starts the runner again whatever
   ended it (the listener quit on an expired session, or its hidden window was closed) and does nothing while it runs;
   with the logon trigger alone every main check queues, unseen, until the next logon. `Settings.MultipleInstances` is
   `IgnoreNew`, and `Settings.ExecutionTimeLimit` is `PT0S` (Task Scheduler's default limit would end a long check).
   Absent or wrong → replace it with `-Force`, which leaves a running instance running:
   `$a = New-ScheduledTaskAction -Execute pwsh.exe -Argument '-NoProfile -WindowStyle Hidden -Command "& .\run.cmd"' -WorkingDirectory '<runner directory>'`,
   `$t = (New-ScheduledTaskTrigger -AtLogOn -User '<DOMAIN\user>'), (New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval (New-TimeSpan -Minutes 5))`,
   `$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries`,
   then `Register-ScheduledTask -Force -TaskName '<label> runner' -Action $a -Trigger $t -Settings $s -User '<DOMAIN\user>' -RunLevel Limited`.
   The runner directory's `.env` holds `GITHUB_ACTIONS_RUNNER_CHANNEL_TIMEOUT=300`, the listener's maximum: it kills a job whose worker
   has not taken it within that many seconds (default 30), and under load a worker starts slower than 30. The listener
   reads `.env` only at start, so restart the task after writing it, while no land job runs: stop the task's `pwsh.exe`
   with `python3 .claude/tools/reap.py --why "restart the <label> runner" <its pid>` (the tree
   dies with it), then `Start-ScheduledTask '<label> runner'`. `Stop-ScheduledTask` alone ends only that `pwsh.exe`
   and leaves the old `Runner.Listener.exe` holding the runner's session, which the next start then cannot take.
3. **Worktree pattern.** `land.yml` runs on a GitHub-hosted runner, so no land worktree exists. A runner worktree is
   made `git worktree add --detach <path> origin/main`, `git worktree lock <path> --reason "<reason>"`, then
   `submodule update --init --recursive` inside it; `git -C <path> submodule status` shows no `-` prefix.
4. **The main check worktree.** `git worktree list` shows `.claude/worktrees/main-check` locked and set up as
   `reference/project_stack.md` says. Absent: create it as in step 3 with
   `--reason "main check"`, then run that setup on its absolute path. The repository
   variable `MAIN_CHECK_DIR` holds this path for `main_check.yml`.
5. **The main check state.** `git ls-remote origin main-check-state` prints a sha, and
   `git show origin/main-check-state:main_check.json` holds a `checkedTo` that is an ancestor of `origin/main`
   (`git merge-base --is-ancestor`). Absent (a new repo only; every other machine fetches it): seed a state file in
   `main_check.py`'s format whose `checkedTo` is the sha the newest green `land.yml` run put on `main`. Read it from
   that run's log (`gh run view <id> --log`): the `LAND_RESULT=green` line's `landed=` sha, else its `sha=`; skip
   results already on main or superseded. Build the commit with `main_check.py`'s `git` helper (`hash-object`,
   `mktree`, `commit-tree`), which sends bytes: a text-mode pipe on Windows puts `\r` in the file name. Push it to
   `refs/heads/main-check-state`; `main_check.load_state` reading it back is the check.
