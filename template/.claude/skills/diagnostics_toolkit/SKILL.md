---
name: Diagnostics Toolkit
description: >-
  Use to interpret godot.log provenance and leak math (/analyze_godot_logs runs the analysis itself), account for orphans/leaks or measure a fix. SKIP triage; use debugging. SKIP test mechanics; use testing. SKIP log call sites; use logging_methodology.
---

# Diagnostics Toolkit

**Numbers before conclusions.** Every runtime claim needs an instrument reading; every fix names the number it should move.

## 1. godot.log — read it correctly or not at all

Two physically separate logs:

- **Test runs** → `<worktree>/TestResults/godot_test.log` (`.runsettings` `<GdUnit4><Parameters>--log-file TestResults/godot_test.log</Parameters>`, cwd-relative, one fixed file overwritten each run, no rotation, per-worktree). A tagged run (`-ResultsRoot`) logs instead under `TestResults/runs/<runId>/<safe>/godot_test.log`; `analyze_godot_logs.py --log test` reads the newest of either.
- **Live/editor** (MCP `run_project`, manual play) → `%APPDATA%\Godot\app_userdata\<project name>\logs\godot.log`; Linux `~/.local/share/godot/app_userdata/<project name>/logs/`; macOS `~/Library/Application Support/Godot/app_userdata/<project name>/logs/`. Requires `project.godot` `[debug] file_logging/enable_file_logging=true`; `max_log_files=10`, truncated on EVERY Godot launch with timestamped siblings holding prior runs.

Post-crash the active live log is empty — use `--log previous` (§1 analyzer) or the newest timestamped file. The appdata log is machine-global: check its mtime before attributing it to your change or to the user playing.

### Step 0 — provenance classifier

Location settles test-vs-live; run the classifier to confirm a stray/older log and to get leak-dump + signature analysis:

```powershell
pwsh -NoProfile -File ".claude/skills/diagnostics_toolkit/scripts/classify_godot_log.ps1"
# defaults to the newest godot_test.log under TestResults/ and TestResults/runs/** (cwd), else the appdata live log
# optional: -LogPath <path> -Top 5
```

Prints test-vs-live verdict, leak-dump accounting, top ERROR/WARNING signatures. Manual form: grep for `gdunit4_testadapter|GdUnit4TestRunnerScene|GodotGdUnit4RestApi` — present ⇒ GdUnit4 test run, absent ⇒ live/editor. The adapter path is version-suffixed (`gdunit4_testadapter_v5`); the classifier matches the unsuffixed stem.

### Exit-time leak-dump math (the #1 misread)

At process exit Godot prints one ObjectDB dump block: marker `WARNING: ObjectDB instances leaked at exit`, then one `Leaked instance: <Type>:<id>` line per leaked object. Each leaked out-of-tree **Node** additionally emits `ERROR: Cannot get path of node as it is not in a scene tree.` (`at: get_path (scene/main/node.cpp:2419)`).

- **Error volume scales with orphan count, not bug frequency** — one exit dump can emit many identical errors.
- **That error text is engine-emitted from node.cpp.** Grepping the codebase finds nothing; there is no C# emit site to hunt.
- Sibling exit-dump artifacts, same block, same root: `Leaked instance dependency: Bug - ...`, `N RIDs of type "X" were leaked`, `Resource still in use: res://...`, `Orphan StringName: ...`. Counts vary per exit profile.

### /analyze_godot_logs — the block-accurate consumer

`python3 .claude/hooks/analyze_godot_logs.py` (the slash command adds NL→flag inference tables).

| Surface | Values |
|---|---|
| `--mode` | `summary` (default, ~200 tok health check) · `errors` · `timeline` · `tail --last N` · `tags` · `entity` |
| Log pick | `--log previous` / `--log N` (Nth-most-recent) / `--log <path>` — `previous` exists because post-crash the active log is empty |
| Filters | `--target T1 T2` (AND) · `--target-any` · `--level` · `--node` · `--type` |
| Token flags | `--json` · `--fields line_number,level,message` (~66% smaller) · `--max-message N` (default 300) · `--no-backtrace` · `--include-raw` |

**Block model — counts ≠ grep counts BY DESIGN.** The parser collapses multi-line logger entries (context + severity + backtrace) into ONE block, dedups `GD.PushWarning`'s duplicated context lines, and classifies engine `ERROR:`/`WARNING:` lines lacking the `@ file:line in Method()` suffix as `godot_engine` blocks. Analyzer totals WILL mismatch `grep -c 'ERROR:'`; the tool is not broken. Producer-side conventions (`[Tag]` prefixes, `[DIAG-]`): `logging_methodology`.

## 2. Orphan / leak accounting

- **Per-run totals** — classifier (§1) or:
  ```powershell
  Select-String -Path "TestResults\godot_test.log" -Pattern 'Leaked instance:' -SimpleMatch | Measure-Object
  ```
  `Leaked instance:` count = all leaked objects; `Cannot get path of node` count = the out-of-tree **Node** subset (the orphans proper). Live-session orphans: same query against the appdata log (§1).
- **Attribution / bisection:** the test log carries no per-test orphan counter. Run ONE suspect suite/filter via `run_test_suite.ps1`, read the fresh `TestResults/godot_test.log` exit dump, narrow the filter until the count moves. GdUnit4 exit code `101` = warnings including orphan warnings (testing skill exit-code table).
- **No numeric ceiling exists unless the project commits one** (testing skill `reference/authoring.md` §Teardown Doctrine & Orphan Prevention), so a naive log health-check stays permanently red. Exit code `-1073740791` = Godot crash correlating with orphan accumulation → run suites in batches.
- Teardown rules (Node vs Resource, never `Free()` a Resource): testing skill.

## 3. Proof recipes — prediction → one measurement → decision

- **3a. Predict numbers before running.** State each candidate hypothesis as a *quantitative prediction*, add the cheapest instrument that discriminates, run once, keep the survivor.
- **3b. Seed-determinism bisection.** Deterministic pipeline + fixed seed ⇒ a failure reproduces exactly. Hold the seed set constant, vary ONE axis (commit via `git bisect run`, config field, scenario), re-measure the failure rate over the seed set. A stable failing-seed subset is a signature, not noise.
- **3c. Baseline-count forensics (silent-skip detection).** Green output is trustworthy only against a committed expected count. Three-value model per suite (`Tests/regression_baseline.json`): sentinel floor < partial < baseline; worked cases: `/regression_gate` doc. Generalizes to ANY counter (log signatures, `.tres` scans): commit the expected count, alarm on delta.
- **3d. Revert-vs-fix.** A severe structural symptom (freeze, hot loop, unbounded growth) from a fresh change: **revert first to restore a measurable baseline**, pin a regression anchor, then re-land with a design validated by measurement. Do not debug forward under a broken baseline.

## When NOT to use this skill

| Question | Go to |
|---|---|
| "Why is X failing" (triage procedure) | `debugging` — its Phase-1 feedback loop consumes these instruments |
| Running tests, filters, `.runsettings`, silent-skip recovery | `testing` + `/regression_gate` |
| Where/how to WRITE log lines | `logging_methodology` |

## Re-verify before relying

| Claim | Re-verify with |
|---|---|
| Classifier runs + verdicts | `pwsh -NoProfile -File ".claude/skills/diagnostics_toolkit/scripts/classify_godot_log.ps1"` |
| Adapter marker still matches | `Select-String -Path "TestResults\godot_test.log" -Pattern 'gdunit4_testadapter'` (test-run-only; appdata is live-only and will never match) |
| Leak-dump line shapes / engine line numbers (drift with Godot version) | grep `TestResults\godot_test.log` (or the newest timestamped appdata log) for `ObjectDB instances leaked at exit`, read 5 lines around it |
| Analyzer modes/flags | `python3 .claude/hooks/analyze_godot_logs.py --help` |
