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

A shell a program spawns differs from an interactive one (WSL Bash versus Git Bash, no profile `PATH`): `environment_bootstrap` §This-machine ground truth owns the details.

`settings.json` is composed: register a hook or change a setting in `settings.base.json` (shared),
`settings.<layer>.json` (shared, one layer's stack) or `settings.project.json` (this project), then run `python3 .claude/tools/baseline_sync.py compose`.

## References delivered at the file they govern

Each arrives whole, once per context window, at a Read of a file named below.

- Land and the main check: `reference/rules/harness_land_and_close.md`, injected when `scripts/land_run.ps1`, `scripts/main_check.py`, `tools/gate_cadence.py`, a land or main-check workflow or the main check's report is read.
- Reading a close result, `--for` and `--proofs-for`: `reference/rules/harness_close_results.md`, injected when `scripts/harness_tests.py` is read.
- Machine slot lanes, reserve, queue and pool: `reference/rules/harness_machine_slots.md`, injected when `tools/machine_slots.py`, a file under `scripts/_slot_bootstrap/` or `tests/test_machine_slots.py` is read.
- A proof's cost, time bound, quarantine and fixture size: `reference/rules/harness_proof_cost.md`, injected when a file under `tests/` or `scripts/_proof_runner/`, or `tools/gate_growth.py`, is read.
- Windows client-shell text, PowerShell and launcher scripts: `reference/rules/harness_windows_scripts.md`, injected when a `.ps1` or `.sh` script, a file under `workflows/`, `hooks/bash_backslash_fidelity.py` or `hooks/workflow_script_lf_guard.py` is read.
- Git paths a tool reads and shared state a hook or tool writes: `reference/rules/harness_python_state_and_paths.md`, injected when a `.py` under `hooks/`, `tools/` or `scripts/` is read.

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
check behind it never sees the call. A check skips work only on a fact the reading reports (a word's resolved value,
the subcommand git runs); a cost bound belongs inside the reading, never in front of it. *Litmus:* respell the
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
a launcher's own boundary (its exit codes, its process tree and its watchdog), a console or detach shape, a signal,
a lock between processes, OS behavior under test; a proof that fights the OS to stage its fixture is measuring the
OS. A decision a launcher's helper computes (a seat, a plan, a profile, a band) is that helper's case, called in
process, because a launch per case pays hundreds of processes for one function call's answer. A proof that needs a
git repository builds it once and resets it per case by copying the built tree, `.git` included, with `_hook_call.copy_repo`, so no commit, ref, stash
or merge state crosses cases; a case whose subject is creation itself (a fresh worktree, a mid-merge worktree, a
fresh clone, as `tests/_must_allow_cases.py` builds them) builds its own. A proof
classifies an exit code outside {0, 2}, or a traceback, as CRASH — never as allow: a hook that cannot
import passes a proof that only asks "was it denied?". A fixture must reach the guarded condition: a
case that passes on a path the guard never inspects is untested. A plant proves only the mutation it plants, and an expected value derived from production's own expression proves nothing (an identity). A stub of a project function returns the caller's assumption about it, so a contract mismatch passes green: drive every stubbed project seam with the real function in some proof. A hand-written copy of what a tool, engine or run writes (a journal, transcript, result or record) holds the author's belief about its format: cut the fixture from a captured live output, trimmed, before the proof counts. A capture carries the machine's paths, the owner's name and typed words, real session ids and the project's terms, so a cut fixture is scrubbed of them (H14): the owner's words become synthetic text and an id an authored one (`00000000-0000-4000-8000-...`), because the publish leak gate refuses a shared file that holds either. A new file a shipped row reads or imports (a proof's fixture, plant helper or tool, a module a hook or tool imports) takes a lock row at that row's layer or lower in the same commit, or the row cannot ship.

**A proof asserts the decision, never the wording or the clock.** Assert what the unit decides or does: its exit code, allow or deny, the output channel, which item it picked, what it wrote and where. A message, docstring or doc sentence is its author's to reword: assert at most the one token a reader acts on in it (a path, a command, an id), never a phrase. A proof that greps a doc for a rule's sentence enforces nothing. A time the case measures belongs to the machine, and load stretches it. Order two events by a marker one side writes and the other waits for, never by a sleep. Prove a bound by setting it in the case (small, or over work that never ends) and asserting what the unit decided when it fired (the timeout exit, the row it wrote, which bound it applied), never an elapsed time under a ceiling. A unit that computes from time reads a clock the case plants. When a valid edit that changes no decision, or a slower machine, turns a proof red, the proof is the defect: cut the pin or reduce it to the decision, never copy the new words into it or raise the ceiling.

**Planted cases prove the logic, never the feature.** Before a change that alters a harness tool, guard, gate or cache's verdict or output counts as done, run it on the real input it will meet, and put the observation in the commit message: a gate's verdict on the current HEAD, a guard's verdict on the repo's recent real commits or recorded calls with every deny read for a false block (the shell floor: `python3 .claude/tools/floor_replay.py --base <rev>`; the worktree guard: the same command with `--guard worktree`), a cache's reuse on a second real run, a parser over a real file it reads. Use the existing state as it is, never a built replica of it. This is an observation at landing, not a proof: a proof that reads live repo state asserts its invariant, never a value the harness's growth will change (a count, a row, a file's text). Litmus: name the real input no case of yours has met (`reference/mechanism_litmus.md` *Holds where it runs*: the values your runs held fixed that vary in use); when one exists, run it.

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

**A commit's proof claim names a TRACKED proof, or it claims nothing.** "Four defects, each proven red
first" over an unmodified test file describes a scratch suite: nothing tracked would catch a revert, and
every later audit reads the claim as coverage. Name the file and confirm it is tracked and changed in the
same commit. Promote the scratch case, or drop the claim.

A harness commit in a session runs no proof, reports none and demands none: the session runs only the edited unit's own test file, and the main check proves the landed range.
A land push (`/commit_push` step 6) needs neither a local close nor a `--for` run
(`reference/rules/harness_land_and_close.md` §Land and main check). Where no main check is declared, before any push other than a land push, after the final
local commit, run `python3 .claude/scripts/harness_tests.py --close` in the background. It selects the proofs bound to
all harness paths changed since the push upstream (`--base <rev>` overrides it), including docs,
deletions and paths later reverted, except what the push remote's default branch already carries. A
branch's close proves what the branch changes, so a sync merge adds only its conflict resolutions; a red the
merged-in commits bring is the default branch's and reads as pre-existing. The runner tests committed HEAD in a private checkout, not a
peer's dirty working tree; selected proofs absent at that revision and never committed run their working copies against those inputs. There, push requires a green `close` result for the pushed commit and that upstream: push the commit it proved (`git push origin <sha>:<branch>`, printed on green); commits landed since go out with the next close.
A missing or stale result, a new tracked red or unavailable coverage blocks push, not local commits.

The loss floor (`dangerous_shell_guard.py`) keeps the git and index-scope checks at commit; no hook checks proof
presence there. An authored `hooks/` `.py` needs a git-TRACKED proof the runner binds to it (`harness_tests.py` `_named_for` over `discover`: `tests/test_<name>*`, `tests/<name>_test*` or `tests/<name>_<suffix>_test.*`), since a hook is a guard; underscore helpers, deletions and edits `_behavior_unchanged` proves comment/docstring-only are exempt. This block and the must-allow set below hold under `reference/mechanism_litmus.md`; the census rules on each. A tool gets a proof when it holds logic a wrong edit breaks silently (a branch it decides on, a parser, a reducer); the author judges that, and no guard asks for a proof file per tool. Staged-blob peer-revert checks stay;
proof-byte freshness moves to committed HEAD at close. The inline prefix
`HARNESS_ALLOW_UNSTAMPED_HARNESS=1` is only for repairing the guard or runner, never a hurry.

**Every commit guard parses the command through `hooks/_git_commit.py`** (its docstring lists the
bypass shapes it closes). A `"git commit" in cmd` check re-opens every one of them. Whether an invocation
commits (`merge`/`cherry-pick`/`revert --continue` included) and which paths a merge authors are
`hooks/_commit_scope.py`'s `publishes_index` and `authored_paths`; a guard never tests `sub == "commit"` itself.

## Machine work slots

Local heavy lanes share `tools/machine_slots.py` admission: publish checks, preview lanes, delegate proofs run
singly, pytest runs, the main check's passes, C# test lanes and browser runs. Coordinators and remote model work
hold no slot. Direct proof commands use `python3 .claude/tools/machine_slots.py run -- <proof command>`; fan-out
sidecar shells inherit admission.

## A spawn on Windows keeps a console its children share

A child of a console-less process allocates its own console, which Windows hands to the default terminal: a visible window per child, and a persistent error window when the child dies before the handoff finishes. A worker that outlives its launcher takes `detach_options()` (`hooks/_bounded_run.py`; the keywords carry the worker's `env` with its job id, so a spawn is `**detach_options(env)`, never a hand-written `env=`). Never `DETACHED_PROCESS`, `CREATE_NEW_CONSOLE`, Node `detached: true` or a `Start-Process` with neither `-WindowStyle Hidden` nor `-NoNewWindow`; a spawn-shape proof scans for each. A new spawn shape proves itself the way the shape was found: spawn a console child, then count new terminal windows.

## A shell guard stops an honest mistake, not a deliberate bypass

The loss floor (`hooks/dangerous_shell_guard.py`) and the worktree guard (`hooks/sidecar_workdir_guard.py`) read a
command to stop an agent's honest mistake: a loss it cannot see, a write into the wrong checkout. They read the spellings an honest agent writes (a held `$GIT`, quotes, `-C`, `cd`, a
substitution, a launched body, a script the command wrote). A form only a deliberate respelling reaches, which no
recorded call shows, is out of their scope: a review does not mark such a finding `critical`, grades it `thorough`
(below the bar at `normal`, `orchestration` reference `rigor.md`), and a fix job lists it as residual instead of coding it, because a reader of shell text always has one more spelling and chasing each one
grows the guard without end. Evidence that an agent respelled a command on purpose changes the threat, and the answer
is isolation, never more parsing.

## Unknown values fail CLOSED, on the safe side of the comparison

A lookup with a permissive default (`WIDTH.get(tier, 2)` where 2 means "widest") turns an unrecognized
input into a silent pass of every check. Default to the value that keeps the guard binding, and prefer
a map lookup that raises or denies over one that shrugs.

A fail-closed predicate reads its own breakage as the alarming answer, so a positive control proves its
healthy branch.

## A reducer types every row

A reducer in `tools/*.py` follows `instruction_quality` §3a, with absent, unparseable and unattempted rows kept as distinct outcomes.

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
`/autolearn` friction dispositioning fixes the guard. A denial that serves its purpose stands.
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
entry. A contract approves one command in canonical shape (a tracked project tool, a read-only git search piped through text filters, `git commit`, or a submodule PR merge),
with allowlisted flags and in-project paths; anything else falls through to the classifier. Hooks and narrow `permissions.allow` rules decide before the classifier; a `.claude/` write reaches it, and only a user-settings `autoMode.allow` entry changes its verdict. An action that grants
persistence, spend, detachment or writes becomes a contract only after the owner names that class.

## A tool that owns an outward action prints its full invocation

A land, a sync, a main check, a launch or a close prints the exact call it made, so an agent reading the result can rerun or report it without reconstructing the call.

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
