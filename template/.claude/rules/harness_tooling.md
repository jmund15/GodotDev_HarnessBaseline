---
paths:
  - ".claude/hooks/**/*.py"
  - ".claude/scripts/**/*.ps1"
  - ".claude/scripts/**/*.py"
  - ".claude/scripts/**/*.sh"
  - ".claude/tools/**/*.py"
  - ".claude/workflows/**"
  - ".claude/tests/**"
  - ".github/workflows/**"
  - ".claude/settings.json"
  - ".claude/settings.*.json"
  - ".mcp.json"
  - ".claude/cloud-setup.sh"
  - ".claude/reference/project_stack.md"
---

# Harness Tooling (fires when authoring a hook or a harness script)

Harness code is built like any other code, held to the principles in `instruction_quality`
(`reference/principles.md`): H5 (a tool computes only what facts settle), H8 (friction only where the agent
broke a rule it held), H9 (what is deterministic is the tool's), H13 (a test asserts a decision) and H14
(shared code names no project and carries no owner identity). Plan check and diff review weigh a removal
under H2. A string an agent reads (a deny, injected hook context, tool output an agent acts on) is
agent-facing text: `instruction_quality` §3 (the facts-versus-judgment sort and a deny's next step) and §6
govern it, and diff review checks it. Code tips in `instruction_quality`: §13 the channel a hook's output
reaches, §14 a RED-first proof against a planted violation, §16 fail posture and docstring parity.

A Python outline is `python3 .claude/tools/python_outline.py <path>`, never a `grep '^def'` chain.

A path a tool holds is relative to the harness root, which may sit below the git toplevel (this repo's `template/`). Hand git a form that resolves from the cwd: `rev:./path` (never `rev:path`), an absolute path or argv (never relative `--stdin-paths`), `--relative` on `diff`, `show` and `log` name output, and no `--full-tree`; `ls-tree`, `ls-files` and `status --short` are cwd-relative already. A tool's default root (no `--repo`/`--root`) is `CLAUDE_PROJECT_DIR` where it already reads one, else `_checkout_root.harness_root()`, never the raw cwd (a shell drifts into subdirectories). `tests/test_nested_root_git_forms.py` plants a nested root and a root-equals-toplevel repo: add a case there for a new tool that reads a path at a revision or defaults its root.

A shell a program spawns differs from an interactive one (WSL Bash versus Git Bash, no profile `PATH`): `environment_bootstrap` §This-machine ground truth owns the details.

`settings.json` is composed: register a hook or change a setting in `settings.base.json` (shared),
`settings.<layer>.json` (shared, one layer's stack) or `settings.project.json` (this project), then run `python3 .claude/tools/baseline_sync.py compose`.

## A guard matches the ACTION, never the noun

A hook regex written against a *path* matches every command that merely NAMES the file — `grep`,
`cat`, `wc -l`, `git show`, `sed -i` on its docs. The guard then denies reading the very thing it
guards, and the denial text talks about a rule the user was not breaking.

The binding shape is the **invocation**:
`(pwsh|powershell) ... -File <path>`.

*Litmus:* write down three commands that mention the target without executing it. If the regex matches
any of them, it matches the noun.

Once a guard holds a resolved reading of the call (the shell walk's segments, words and effects), every check
reads that reading, and no pattern over the raw text decides whether a check runs. A quoted, escaped or held
spelling (`ha""sh`, `r""m`, `G=git; $G`) runs the same program and slips past any raw-text gate, so the
check behind it never sees the call. A check skips work only on a fact the reading reports (`report.changes(call)`,
a word's resolved value); a cost bound belongs inside the reading, never in front of it. *Litmus:* respell the
program word with an empty quote pair (`ha""sh`); if any check's verdict changes, a raw-text gate decides it.

## Every guard has a re-runnable proof, or it is a hope

Enumerate existing proofs explicitly with `git ls-files .claude/tests` plus
`git ls-files --others --ignored --exclude-standard .claude/tests` (or `ls .claude/tests`)
before assuming one does not exist; Glob results are not an exhaustive census, and semantic-search discovery is unverified.

`instruction_quality` §14: registration proves wiring, not matching. A proof is owed where `reference/mechanism_litmus.md`'s litmus holds: a floor guard, logic whose failure is silent, or a red that happened on `main`. RED-first on a verdict change still holds where a proof exists. A message or comment edit needs none. For an admitted proof, a hook asserted to be "tested by
hand" reads in every later audit as enforcement that exists. Order: write the case, run it, watch it
fail, then edit the hook. A proof that has only ever passed is untested; a self-report of "RED observed"
is not the transcript; and a RED rebuilt after the fix from a `git show` copy of the old hook adds no coverage beyond the proof's negative cases. If the order was missed, say so in the result and
stop. Land a case list
beside it under `.claude/tests/` against a planted environment (a planted process table, a planted file, a
planted liveness answer) that asserts on the emitted channel (`permissionDecision` vs `additionalContext` vs `{}`),
and include the **negative** cases — the read-only mention, the adjacent tool, the retired flag. A proof's decision
cases call the unit in process: a hook's `main()` through `tests/_hook_call.py` with a real PreToolUse payload, a
tool's function directly. Each hook or CLI keeps one spawned case proving it imports, runs from its registered
command and exits 0 or 2 (the CRASH class below). A case spawns a process only when the process is what it decides:
a launcher script, a console or detach shape, a signal, a lock between processes, OS behavior under test; a proof
that fights the OS to stage its fixture is measuring the OS. A proof that needs a git repository builds it once and
resets it per case by copying the built tree, `.git` included, with `_hook_call.copy_repo`, so no commit, ref, stash
or merge state crosses cases; a case whose subject is creation itself (a fresh worktree, a mid-merge worktree, a
fresh clone, as `tests/_must_allow_cases.py` builds them) builds its own. A proof
classifies an exit code outside {0, 2}, or a traceback, as CRASH — never as allow: a hook that cannot
import passes a proof that only asks "was it denied?". A fixture must reach the guarded condition: a
case that passes on a path the guard never inspects is untested. A plant proves only the mutation it plants, and an expected value derived from production's own expression proves nothing (an identity). A stub of a project function returns the caller's assumption about it, so a contract mismatch passes green: drive every stubbed project seam with the real function in some proof. A hand-written copy of what a tool, engine or run writes (a journal, transcript, result or record) holds the author's belief about its format: cut the fixture from a captured live output, trimmed, before the proof counts. A capture carries the machine's paths, the owner's name and the project's terms, so a cut fixture is scrubbed of them (H14). A new file a shipped row reads or imports (a proof's fixture, plant helper or tool, a module a hook or tool imports) takes a lock row at that row's layer or lower in the same commit, or the row cannot ship.

**A proof asserts the decision, never the wording or the clock.** Assert what the unit decides or does: its exit code, allow or deny, the output channel, which item it picked, what it wrote and where. A message, docstring or doc sentence is its author's to reword: assert at most the one token a reader acts on in it (a path, a command, an id), never a phrase. A proof that greps a doc for a rule's sentence enforces nothing. A time the case measures belongs to the machine, and load stretches it. Order two events by a marker one side writes and the other waits for, never by a sleep. Prove a bound by setting it in the case (small, or over work that never ends) and asserting what the unit decided when it fired (the timeout exit, the row it wrote, which bound it applied), never an elapsed time under a ceiling. A unit that computes from time reads a clock the case plants. When a valid edit that changes no decision, or a slower machine, turns a proof red, the proof is the defect: cut the pin or reduce it to the decision, never copy the new words into it or raise the ceiling.

**Planted cases prove the logic, never the feature.** Before a change that alters a harness tool, guard, gate or cache's verdict or output counts as done, run it on the real input it will meet, and put the observation in the commit message: a gate's verdict on the current HEAD, a guard's verdict on the repo's recent real commits or recorded calls with every deny read for a false block (the shell floor: `python3 .claude/tools/floor_replay.py --base <rev>`), a cache's reuse on a second real run, a parser over a real file it reads. Use the existing state as it is, never a built replica of it. This is an observation at landing, not a proof: a proof that reads live repo state asserts its invariant, never a value the harness's growth will change (a count, a row, a file's text). Litmus: name the real input no case of yours has met (`reference/mechanism_litmus.md` *Holds where it runs*: the values your runs held fixed that vary in use); when one exists, run it.

The proof of a guard that can deny carries must-allow cases for the justified operations it sits in front
of: a merge in a fresh worktree, `merge --continue`, and a commit with gitignored inputs absent. A floor
guard carries them from its first commit; a process guard carries them before it turns blocking. Build
them with the shared must-allow helper (`tests/_must_allow_cases.py`),
not a per-guard copy. A tooling contract lists its must-allow fixtures before code, including a consumer
that still holds a file upstream deleted.

`harness_tests.py` runs proofs in parallel, so a proof writes only under its own temp root (`TMP`),
never a fixed shared path. A proof also plants every ambient input it reads (home, the global git config, a
`CLAUDE_*` name, a tool found through `PATH`, a store under `~/.claude`): every runner run, local or land, gives
each proof a home and git config under its temp root and no `CLAUDE_*` name but `CLAUDE_PROJECT_DIR` (plus
`CLAUDE_CODE_EXECPATH`, the installed binary's path, where the machine has one). A red from that is an undeclared
read, fixed in the proof (a proof whose subject is the machine's live state reads the caller's home as
`HARNESS_CALLER_HOME`). A proof run directly, outside the runner, keeps the caller's environment, so it cannot show such a red. A proof that builds a child's own `PYTHONPATH` puts `HARNESS_READ_RECORDER`, when set, first on it: a child that drops the read recorder costs the proof its observed pass-cache key, so every edit to a file in its static reach reruns it, and the verdict record its unittest cases leave, so a case it runs reads as not observed. A proof that must own the machine (a live
singleton) goes in `adaptation.json` `proof_serial`, and a proof whose fixture groups are independent runs each group as a pooled child (`tests/_case_pool.py`
`run_sections`) with its decision cases in process.

A close ends with a `close growth:` line naming each proof that stays above its own earlier recorded time range, load divided out (one slow run is load or chance, and names nothing), and a `close reuse:` line counting its reruns by cause. A grown proof the changed work owns is that work's defect: bring it back into its range before the line of work closes. Every other open entry (`python3 .claude/tools/gate_growth.py` lists them) is surfaced work under the worklog's do-now gate. That line sees lasting drift after the land and never what one change added: a new proof has no range, and a changed one is named only after two later passes top a range deep enough that chance cannot name it. A change's own cost is measured at the change (`reference/mechanism_litmus.md` L3).

**A slow suite is fixed at its cause, never trimmed to a number.** Read the per-test timings and name which of
four causes it has, because a number can be met while the cause stays and by cutting a case that earns its run:

- **Too many tests.** Cut a case whose subject is gone or that `reference/mechanism_litmus.md` does not admit,
  because every run pays for it and no decision depends on it.
- **Repeated tests.** Cut a case a cheaper one already catches (L3), because the second run of one decision buys nothing.
- **Heavy tests.** Make the case cheaper, in process where the decision allows, because spawning and building can cost
  far more than the decision they check.
- **Run too often.** A valuable heavy case that needs no verdict on every run moves to a scheduled run, because
  its value does not grow with the number of runs.

More parallel lanes speed a suite and fix none of these.

**A fixture copies only what its test reads**, never a tree that can hold worktrees, scratch or caches. Such a tree
grows as the machine is used, so the copy's time and disk grow with no change to the test, and can fill the disk.

**A test runs under a time bound, and a flaky one is quarantined, never retried.** Every test has one, decided for the runner and the main check alike by `scripts/_proof_runner/deadline.py`: its `adaptation.json` `proof_timeouts` entry (file name: seconds), else a multiple of its last recorded pass when that beats the 120 s default, else the default, stretched while it runs by the run's measured pace; an expiry is a red that names the test. A named entry pins the bound where no recorded pass sets it (a hosted runner records none), so an ordinary peer load stays green and a hang does not. A test seen flaky is a `proof_quarantine` entry (file name: its cause): it runs as `xfail(strict=False)`, still reports, and the main check prints each entry with its cause and result. The quarantine list is what a retry phase would have hidden. A red the runner observed on a machine with no room (CPU at or above 90% across the attempt, `machine_slots.Room`) is not yet a verdict on the test: its alone retry waits for the machine to quiet, and a test that fails again while crowded is `contended` (exit 2), rerun when the machine is quiet. A test that fails with room is FAIL, so a hang is still caught.

A gate phase that runs units one at a time (a retry, a rerun, a bisect step) prints a line as each starts, and a wrapper that filters a gate's output passes those lines: a silent phase reads as a hang, and its time reaches nobody.

**A commit's proof claim names a TRACKED proof, or it claims nothing.** "Four defects, each proven red
first" over an unmodified test file describes a scratch suite: nothing tracked would catch a revert, and
every later audit reads the claim as coverage. Name the file and confirm it is tracked and changed in the
same commit. Promote the scratch case, or drop the claim.

A harness commit in a session runs no proof, reports none and demands none: the session runs only the edited unit's own test file, and the main check proves the landed range.
A land push (`/commit_push` step 6) needs neither a local close nor a `--for` run
(§Land and main check). Where no main check is declared, before any push other than a land push, after the final
local commit, run `python3 .claude/scripts/harness_tests.py --close` in the background. It selects the proofs bound to
all harness paths changed since the push upstream (`--base <rev>` overrides it), including docs,
deletions and paths later reverted, except what the push remote's default branch already carries. A
branch's close proves what the branch changes, so a sync merge adds only its conflict resolutions; a red the
merged-in commits bring is the default branch's and reads as pre-existing. The runner tests committed HEAD in a private checkout, not a
peer's dirty working tree; selected proofs absent at that revision and never committed run their working copies against those inputs. There, push requires a green `close` result for the pushed commit and that upstream: push the commit it proved (`git push origin <sha>:<branch>`, printed on green); commits landed since go out with the next close.
A missing or stale result, a new tracked red or unavailable coverage blocks push, not local commits.

A failure whose marked lines also appear at the upstream base, or at the default branch's merge-base when a sync merged in commits that base lacks, is pre-existing: printed and logged
to `harness_known_red.jsonl`, not new. An untracked, never-committed proof runs its working copy
against the base's inputs. Its red prints `UNCOMMITTED PROOF RED <proof> (not in this push)` and blocks neither push nor stamp: its own commit's close proves it. A red that passes in the shared checkout is rerun at committed HEAD with its dirty, untracked or ignored inputs planted. If planting makes it pass, the close names those inputs and still blocks push: commit an input that belongs to the change, and make the proof plant any input it reads from scratch or another session's work. A timeout or output without a
failure-marked line never excuses a red. A close started while this session's author or fold dispatch writes in its checkout waits for it and names it. An author whose `writeSet` is wholly gitignored cannot change the commits close proves, so close never waits for it. Close then proves the committed HEAD of that moment once: a later commit never restarts it, and a newer `--close` supersedes it at once, waiting or running, so a commit never needs the close stopped. Before dispatching a fix for reds, run `--close --now`, which skips that wait, so each red arrives classified (pre-existing, or its FIRST RED commit and owner); map the new ones to fix jobs by cause and write set (`orchestration` §2).

`--for <paths>` and `--proofs-for <paths>` run those paths' bound proofs in the runner's environment. Before merging
a returned change, the dispatcher runs `--proofs-for` over its changed paths (the gate cadence's `reach` row): the
writer's direct runs keep its own environment and cover only the proofs it edited. Neither run satisfies push. `--for` excuses a red that also fails at HEAD while a given path or its proof differs from HEAD;
after the change is committed (a worktree branch, a delegate's slice), pass `--base <the revision
before the change>`, or no red is excused. Use the edited unit's proof file directly for RED-first work. While fixing one case of a `run_cases` proof, run that case alone (`HARNESS_CASES_ONLY=<name part> python3 .claude/tests/<proof>`), then the whole file before the commit.
Passes are reused while reached inputs are unchanged, whichever checkout of the repository recorded them. `--for` and `--proofs-for` reuse them too, so a before/after timing runs with `HARNESS_NO_PASS_CACHE=1`, or the second run measures a reused pass. `--all` runs every proof on demand;
`/sync_baseline` publish sets `HARNESS_REUSE_PASSES=1` for its full battery, so it reuses recorded passes.

The loss floor (`dangerous_shell_guard.py`) keeps the git and index-scope checks at commit; no hook checks proof
presence there. An authored `hooks/` `.py` needs a git-TRACKED proof the runner binds to it (`harness_tests.py` `_named_for` over `discover`: `tests/test_<name>*`, `tests/<name>_test*` or `tests/<name>_<suffix>_test.*`), since a hook is a guard; underscore helpers, deletions and edits `_behavior_unchanged` proves comment/docstring-only are exempt. This block and the must-allow set below hold under `reference/mechanism_litmus.md`; the census rules on each. A tool gets a proof when it holds logic a wrong edit breaks silently (a branch it decides on, a parser, a reducer); the author judges that, and no guard asks for a proof file per tool. Staged-blob peer-revert checks stay;
proof-byte freshness moves to committed HEAD at close. The inline prefix
`HARNESS_ALLOW_UNSTAMPED_HARNESS=1` is only for repairing the guard or runner, never a hurry.

**Every commit guard parses the command through `hooks/_git_commit.py`** (its docstring lists the
bypass shapes it closes). A `"git commit" in cmd` check re-opens every one of them. Whether an invocation
commits (`merge`/`cherry-pick`/`revert --continue` included) and which paths a merge authors are
`hooks/_commit_scope.py`'s `publishes_index` and `authored_paths`; a guard never tests `sub == "commit"` itself.

## Land and main check

This section applies to a project that declares a main check (`adaptation.json` `main_check`, the workflow that
proves `main` after a push). A project with none runs no land proof and keeps the local close as its only harness
check, as above.

- **A land integrates and pushes.** A push to `<land_prefix><sid8>` starts `land.yml`, whose land script runs
  on a GitHub-hosted runner: fetch, the already-on-main exit, a rebase onto a moved `main` (the lock merge driver
  resolves lock rows, any other conflict is a red), the submodule read and a fast-forward push of `main`. A push that
  loses a race fetches, rebases and pushes again. It runs no proof and no C# gate, and `LAND_RESULT=red` names only the
  args, fetch, rebase, submodule or push stage.
- **The main check proves each land's range after the land.** `main_check.yml` runs the project's pytest at the landed tip
  over the range's proofs (`pytest -n` at the width `main_check.close_workers` sets, then the selected `proof_serial`
  proofs alone; no retry, no bisect, so a red row names no culprit commit). `harness_tests.range_selection` picks them:
  the proofs `--proofs-for` binds to the changed paths, every proof with no recorded read when a code module changed,
  and each proof with an open row. It runs `.claude/tests` whole instead when a changed path is a hub (a module the
  controller imports, derived from its import closure, or reached by `RANGE_HUB_SHARE` of the battery through the
  binding or a recorded read), when a changed code
  module binds no proof, when the pass store holds no recorded read, or on a dispatched run, because a selection that
  cannot name a path's readers must widen rather than skip them. The range also owes the gate that `adaptation.json`
  `gate_cadence.main` declares (`tools/gate_cadence.py` owns its shape: exit 0 passes, exit 1 names each failed test as
  a `FAILED_TEST=<id>` line) when it changes a non-harness path; a project that declares none runs the close alone.
- **A nightly full pass proves what no range selects, and the range a replaced land run would have.** `main_check_full.yml`
  (`main_check.py close --full`, then `gate`, then `finalize`) runs `.claude/tests` whole at the tip each night, so a red
  that crosses two ranges surfaces within a day rather than at its land. Because a full pass selects every proof a range
  pass would, a finished nightly moves `checkedTo` by a land's rule, running the range's owed gate first: the nightly
  and a land share one concurrency group, and a land run the nightly replaced from the queue leaves nothing unproved.
  It skips a tip already proved in full, and `--status` names a full pass that is missing, stopped or stale with
  commits past it.
- **A red is a row, never a failed land.** Each red is a row on the `main-check-state` branch (`main_check.py --rows`),
  naming the `range` or `full` pass that found it: it blocks no push, and later checks read it as pre-existing.
  `change_control` §A red on main owns who fixes it.
- **The guard follows.** Where the project declares no `adaptation.json` `main_check`, `dangerous_shell_guard.py`'s
  harness push close denies a harness push whose commits no green close proved; a push to a `land_prefix` branch
  passes. Where a main check is declared, no hook requires a local close, and `approving_gates.py`'s
  `proved-push` still approves only the commit a stored green close proved: a push with no close takes the normal
  permission path, so a skipped proof is never push authority.

## Machine work slots

Local heavy lanes share `tools/machine_slots.py` admission: publish checks, preview lanes, delegate proofs run
singly, pytest runs, the main check's passes, C# test lanes and browser runs. Coordinators and remote model work
hold no slot. Direct proof commands use `python3 .claude/tools/machine_slots.py run -- <proof command>`; fan-out
sidecar shells inherit admission.
A run holds one lane per process it keeps busy at once, because a process no lane counts loads the machine under
another run's hold and turns its timed tests red: a pytest run one per xdist worker (`-n`, `auto` resolved as xdist
resolves it, one lane without workers), a planted CPU load that fills every core all of them, the reserve
included (`run --count every`), since any run admitted beside it measures the load, not its own code. `run` and the main check take those lanes and loan them to the run (`HARNESS_SLOT_BUDGET=1`), and
each proof in it meets a private pool under its own temp root, so nothing inside a charged run queues for a lane its
parent holds. `harness_tests.py` is a coordinator that admits each proof itself, and `run` passes it through with no lane.
A pool keeps `RESERVE` lanes that only a one-lane take may hold, so a single proof run never queues behind a long
hold. A whole-machine take (`--exclusive`, a serial proof, the main check's serial pass) collects every other lane;
a wide take and a case pool's borrowed extra never collect a reserved lane. An every-lane take (`--count every`)
collects the reserve too, and while it is next in line or holds the pool no one-lane take is admitted.
A full pool queues work before its proof timeout starts: whole-machine takes first, then the rest, each in arrival
order, while a one-lane take behind them also takes a free reserved lane. A take that waits prints a
`machine slots: queued` line to stderr naming the holders, so a queue never reads as a hang. Inside a dispatched job other than a `gate` job, a take waits one bounded call (`JOB_WAIT_S`), then exits 2 naming the run the job owes its dispatcher. Nested runners spend the parent's lane serially;
case pools borrow extra lanes only when free.

The Windows pool is `%USERPROFILE%/.claude/.harness_slots`, independent of checkout and proof HOME.
WSL holds Windows handles through a Windows Python broker in that same pool; no separate preview pool.
The recorded width is shared; `HARNESS_MACHINE_SLOTS` requests a width change, which takes effect when no lane is held.
`HARNESS_SLOT_DIR` is for planted proof pools, not a way to add machine capacity.

## A spawn on Windows keeps a console its children share

A child of a console-less process allocates its own console, which Windows hands to the default terminal: a visible window per child, and a persistent error window when the child dies before the handoff finishes. A worker that outlives its launcher takes `detach_options()` (`hooks/_bounded_run.py`; the keywords carry the worker's `env` with its job id, so a spawn is `**detach_options(env)`, never a hand-written `env=`). Never `DETACHED_PROCESS`, `CREATE_NEW_CONSOLE`, Node `detached: true` or a `Start-Process` with neither `-WindowStyle Hidden` nor `-NoNewWindow`; a spawn-shape proof scans for each. A new spawn shape proves itself the way the shape was found: spawn a console child, then count new terminal windows.

## Client-shell text fidelity on Windows

- A Workflow script under `.claude/**` is LF: write harness files with `newline="\n"`, because Windows text mode writes CRLF and the permission handler rejects a CR while inlining `scriptPath`. `hooks/workflow_script_lf_guard.py` rewrites CRLF to LF before that read and notes the rewrite in `additionalContext`.
- A Bash command's backslashes reach the program as written, so write them once. Never double them in a hook or a tool: the client refuses a command a hook doubled, and a doubled path can make a delete hit the wrong file.
- Git Bash rewrites a `ref:path` operand with a slash before the colon (`origin/main:f`) into a Windows path list. `hooks/bash_backslash_fidelity.py` prefixes `MSYS_NO_PATHCONV=1` on a `git` or `gh` call in the Bash tool; a script sets it itself.

## Unknown values fail CLOSED, on the safe side of the comparison

A lookup with a permissive default (`WIDTH.get(tier, 2)` where 2 means "widest") turns an unrecognized
input into a silent pass of every check. Default to the value that keeps the guard binding, and prefer
a map lookup that raises or denies over one that shrugs.

A fail-closed predicate reads its own breakage as the alarming answer, so a positive control proves its
healthy branch. A script that exports `MSYS_NO_PATHCONV=1` resolves helper paths from `__file__` or
`pwd -W`, never from a `BASH_SOURCE`-derived dirname: Windows Python cannot open the `/c/...` spelling.

## A reducer types every row

A reducer in `tools/*.py` follows `instruction_quality` §3a, with absent, unparseable and unattempted rows kept as distinct outcomes.

## Shared per-session state is atomic or it bricks a session

Hooks fire concurrently on one tool call and share
`~/.claude/.routing_state/<sid8>.json`. `open(path,"w")` truncates first and fills after, so two
writers interleave into one complete document plus a fragment. Use `hooks/_hook_state.py`:
`update_json_locked(path, updater)` for every read-modify-write (per-file lock, salvage read, atomic
replace), and `write_json_atomic` only for a whole-file write that reads nothing back. A read, change
and plain write, even an atomic one, drops fields a sibling hook saved in between. Salvage stops existing damage from being permanent.

A rename onto a file another process may hold open (a state, record, inventory, cache, log or vault file) goes through `replace_path` in the same module, or the `Move-FileIntoPlace` function from PowerShell: Windows refuses a bare rename while a reader holds the target. A rename no other process can hold (a fresh name, a destination proven absent) stays bare and says why on its own line or the comment line above: `# bare-rename: <reason>`. `tests/test_hook_state.py` scans every hook for an unlocked writer, and `hooks/`, `tools/` and `scripts/` for a bare rename with no stated reason.

A listing and the stat of its entry are not atomic either: another process can remove the entry between `glob`, `listdir`, `scandir`, `walk`, `iterdir` or `rglob` and the `stat`, `lstat`, `getmtime` or `getsize` that reads it, and the bare stat then raises. Read such an entry through `_hook_state.stat_present` or `by_mtime`, or stat it inside a `try` that catches `OSError`. `tests/test_hook_state.py` scans `hooks/`, `tools/` and `scripts/` for the bare pair.

A content id a later step resolves (a review ledger blob, a fold snapshot) is stored when computed: `git hash-object -w`. An unwritten id strands its record when the file moves on; the project's frozen-blob proof lists any compare-only exception.

Append-only state also needs rotation, a stale-sweep, or a size cap (`instruction_quality` §15). The exemption is an append-only log whose rows a reader must see in full: `escape_log.jsonl` stays unrotated because a dropped row would silently restore the coverage it revoked, and `.gitattributes` gives it `merge=union` on that basis: a rotation or rewrite path added to it removes the attribute, since a union merge keeps both sides' lines wherever hunks conflict. Any other append-only state still rotates and keeps git's text merge.

## PowerShell: a function's success stream IS its return value

`Write-Output` inside a value-returning function is folded into that value, so `$rc = Invoke-Thing ...`
becomes an array of banner strings plus the exit code and every `-ne 0` comparison is true. Use
`Write-Host` for anything a function prints for humans. Full case: `powershell_emit_pollutes_return_value.md`.

Two more that bite in the same files: `(if ...) + 1` parses clean and throws at runtime
(`powershell_statement_paren_gotcha.md`), and `-File` binding does **not** comma-split array
parameters — `-Scope A,B` arrives as one element, so split it yourself.

## A guard that blocks justified work is a guard defect

A denial fails its guard's purpose when it blocks work the owner clearly wants done (regenerable,
created by this work, untracked, not a peer's checkout or evidence) or demands an artifact nothing
needs (a proof for an edit that changes no behavior). Never comply with the busywork, route around
the denial with another tool, or hand the chore to the owner. When the task cannot finish without
the blocked step, make the guard's match precise in its owner file now, with RED-first allow and
block arms, and run the work through it. The fix runs under `reference/mechanism_litmus.md` *A fix
re-asks the litmus*: fix the decision the cases share, not one more case. The precise match is a fact the guard observes, never a
reason, class or quote field the agent fills in, an owner quote included (`instruction_quality` §3); a
deny that protects another session's process or work serves its purpose. Otherwise report the step as blocked and continue the task;
`/session_end` friction dispositioning fixes the guard. A denial that serves its purpose stands.
Evidence: `feedback-guard-denial-of-justified-work-fix-the-guard`.

**A new guard starts advisory unless it guards the floor.** A process guard lands advisory
(`instruction_quality` §13) and turns blocking only after its proof and a live session that exercised its
matcher on a justified operation show no false denial; the commit that turns it blocking cites that
session. A guard protecting the floor (peer work, owner authority, the gate) blocks from its first
commit. The class follows what the guard protects, not its hook event, and sets only how a new guard
starts: once blocking, it denies only an action that is wrong in every case its predicate matches (`instruction_quality` §3). A new
deny-capable hook's docstring names its class, process or floor. Its proof follows §Every guard has a
re-runnable proof, or it is a hope. An explicit owner request for a blocking guard overrides the advisory
start, and the commit quotes that request.

A guard backs up an instruction (`instruction_quality` §3). Before adding or keeping a deny, name that
instruction and where the agent reads it before this call: CLAUDE.md, the command or skill step that
governs the action, a rail, or an injected line; for live state (quota, a peer's lock, a running gate),
the injected line or a named pre-check step. When none reaches the agent at decision time, land it
there first. The deny cites that instruction and names a next step that serves the guard's purpose
(`instruction_quality` §3), and its proof asserts both.

An auto-mode classifier denial of a harness action the owner authorizes by class gets the same
fix: a contract in `hooks/approving_gates.py` with its proof, never a static `permissions.allow`
entry. A contract approves one command in canonical shape (a tracked project tool, a read-only git search piped through text filters, `git commit`, or a Jmodot PR merge),
with allowlisted flags and in-project paths; anything else falls through to the classifier. Hooks and narrow `permissions.allow` rules decide before the classifier; a `.claude/` write reaches it, and only a user-settings `autoMode.allow` entry changes its verdict. An action that grants
persistence, spend, detachment or writes becomes a contract only after the owner names that class.

## A tool that owns an outward action prints its full invocation

A land, a sync, a main check, a launch or a close prints the exact call it made, so an agent reading the result can rerun or report it without reconstructing the call.

## A launcher script is not edited in place while detached runs execute it

Bash reads a running script by byte offset, so a size-changing edit makes every in-flight run resume mid-token and die, losing the output its shell held. Before editing a `.sh` launcher with live detached instances, edit a copy and point new dispatches at it, or stop the instances this session owns through `python3 .claude/tools/reap.py` and edit once they are gone. A launcher that calls `sc_reexec_snapshot` (`lib/sidecar_common.sh`) runs from a snapshot copy and sources `lib/sidecar_common.sh` whole, so this rule binds only scripts that run without a snapshot. Evidence: `gotcha_editing_shell_script_corrupts_running_instances`.

## A new script a listed script dot-sources joins every copy list

Proofs that copy scripts into a temp checkout copy fixed file lists. A new sibling is absent from each, and its proofs fail with "not recognized" far from the edit. Before the first proof run, `git grep -n '<an existing sibling>.ps1' -- .claude/tests` and add the new file to every list that names that sibling, or keep the helper in its caller's file.

## Deleting a flag or a data key is not done until its stale uses name their replacement

Docs, plans and memory files carry the old command text, and each consumer's `adaptation.json` carries the
old keys. A removed parameter yields a PowerShell binding error that names the parameter, not the migration,
and a key its reader stops reading fails silently. Have the guard recognize retired flags and print the
replacement. A retired `adaptation.json` key gets a row in `tools/adaptation.py` `RETIRED_KEYS`. `sync_baseline` Pull
step 3 runs `compose --check` after every pull, and it names the key with its replacement. Keep archived plan files as they are —
they are history, not instructions.

The mirror case: a guard that newly requires a field on a call is not done until the field defaults from
the data that owns it (a lens or job registry) or every command example that shows the call carries it. A
guard whose first contact with each caller is a denial taxes every run without improving any choice.

<!-- retire-when: review-by: 2027-03-14 -->
