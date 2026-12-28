---
description: Register new models (Go or any provider) in the registry, then hand each alias to the bench plugin's intake
---

# /model_ingest — new model → registry row → bench handoff

**Arguments:** `go` refreshes the OpenCode Go roster. A model id or provider name ingests that one model by hand (§2). No argument, or an argument naming no route, stops with this list.

**No-op:** a route whose dry run reports no added and no vanished id ends here with "nothing new".

## 1. OpenCode Go

`python3 .claude/scripts/opencode_refresh_models.py --go --protocol <file> --caps <file> [--dry-run]`. The script's docstring owns the input formats: `--protocol` is the tool-bearing sweep's result, `--caps` the plan's monthly caps from the Go docs. Run `--dry-run` first and read the rows it prints. Done when `python3 .claude/tools/model_registry.py --check` exits 0.

## 2. Any other model

A model whose ladder row is parked takes its route here, then its row back through `/ladder_ingest` §Park or restore a row.

1. Copy the nearest row on the same transport in `reference/external_models.json`. Set `id`, `upstreamId`, a dotless `alias` unique across all transports, `limits` and `price` from first-party sources (`reference/source_trust.md`), `roles: []` and `effort.evidence: unmeasured`. Set `family` to the product line another transport already names, else the id without version tokens (`model_registry.product_line`). A newer version of a registered family follows the version-move rule in the registry's top `_comment`: it takes the bare alias and the old row moves to a versioned one.
2. Done when `python3 .claude/tools/model_registry.py --check` exits 0, `python3 .claude/tools/model_registry.py resolve <alias>` prints the row, and the transport's launcher `--check -m <alias>` prints `OK`. An `UNAVAILABLE` line names its fix.

## 3. Bench handoff (every route)

1. Commit the registry change alone (`feat(registry): register <ids>`), naming the live catalog or source and the date. Once that commit is on main, run the bench CLI of step 2 as `bench.py core move`: it pins the new commit when every launch still matches, and prints the commit to make. The bench reads the registry of its pinned core, never this checkout's, so without the move every new cell is labeled with the old version. A difference it prints leaves the old pin in place; settle it as the output says before any intake.
2. For each alias run `python3 "<bench_root>"/.claude/scripts/benchmark_campaign/bench.py intake <alias>`, with `<bench_root>` from the `root:` line of `python3 .claude/tools/adaptation.py plugin bench`. A state other than `ready` stops here: the plugin is not installed. Intake prints the runs the model's baseline still owes, three at `high` a task, as command lines. Launch every `run:` line first: one run of each task whose question half holds, or of the tasks `--probe-tasks "<tasks>"` names, picking the ones closest to the work this model would take. Once their scores are read, launch every `after probes are read:` line. A line that starts with `score` scores finished runs, so they are not bought again; one that starts with `waiting` names what the task lacks before any score, and the step that supplies it. When it prints `no intake run`, buy nothing: report the model's rows from `bench.py coverage <alias>`, or, where the reason is that no question half holds, name tasks with `--probe-tasks`. Weigh the session's `[budget-posture]` line (`skills/orchestration/reference/budget_posture.md`) before launching either: judge now, or hold it with `--score none`. The bench's `README.md` §Intake of a newly registered model owns the steps after this call.
3. `/ladder_ingest` §Board sweep carries the scores to the ladder.

Report: each id added or retired, its alias, and each intake call's exit code.
