---
description: Ingest model comparisons into the ladder, or park and restore a ladder row
---

# /ladder_ingest — model comparison → ladder evidence

The paired-ARM sibling of `/pin_ab`. An **arm** is one model's run of the shared prompt, however it was dispatched:

| arm | operand |
|---|---|
| a Claude Code session | `<id-prefix>` — from `session_digest.py --list 12` |
| a workflow or Agent-tool subagent | `<path>.jsonl` — a sibling `.meta.json` supplies model + label |
| a sidecar dispatch | `<path>.record.json` — deliverable read from the sibling `.out.json` |
| a whole workflow run | `<dir>/` — expands to every `agent-*.jsonl` in it |

Operands mix freely. `--out` is always required. With no arm the tool prints its usage — run `session_digest.py --list 12` for session ids, or point at a workflow run dir. One arm writes the files and says nothing is comparable.

**Precondition — the arms read a frozen input** (`orchestration` reference `model_evidence.md`). Repo moved mid-run ⇒ ingest nothing, and say so in `doesNotShow`: this is not recoverable here.

1. `python3 .claude/tools/ladder_ingest.py <arms...> --out <vault>/<project>/Claude/Meta/Benchmark/ladder-ingest --slug <slug>` → per-arm files + `COMPARISON.md`. Read its `same_prompt` and `prompt_not_recorded` lines first: arms that ran different prompts are a weaker comparison, and the file says so rather than hiding it.
2. Resolve the executor-role judge and its effort from `reference/model_ladder_evidence.md`; `model_registry.py for-role executor` only locates the rows. Then dispatch `judge_brief.md` + `judge_schema.json` through `/delegate` with `kind: judge` and `schemaFile` set to `judge_schema.json`.
3. `ladder_ingest.py --apply <judge-result.json> ...` → Adjudication section, prints `ladderClause` + `orchestrationNote`.
4. On the owner's yes to the cell change (*Authority* below), `/codify` the clause onto the ladder row, then run `python3 .claude/tools/ladder_prose_check.py` — it must exit 0.

## Board sweep: the battery reaches the ladder by task

A cheapest-reliable or strongest-pick verdict is relative, so one row's new cell can change the verdict of every row claiming that shape's tier: sweep by task, never by row. Every `bench.py` call below is the bench plugin's CLI, `"<bench_root>"/.claude/scripts/benchmark_campaign/bench.py`, with `<bench_root>` from the `root:` line of `python3 .claude/tools/adaptation.py plugin bench`. `bench.py ladder-lag` lists each task whose ranked board cells changed since its last sweep (new, re-judged or voided); `bench.py doctor` and the session banner show the same list. Closing a campaign sweeps the tasks it scored (`<bench_root>/.claude/skills/benchmark_design/SKILL.md` §11).

1. Run `bench.py model-report --write`. It writes `MODEL-REPORT.md` beside `RESULTS-BOARD.md`: per task, each model's rank, cost, price peers and effort advice, with the task's sweep status and its own blocker. Sweep only the tasks it shows ready; one task's blocker never holds another. Write `model_registry.py for-role <tier>` for each tier the tasks measure to one scratch file. Run `python3 .claude/tools/metrics_report.py --archive-summary` once into another, because it rewrites a tracked file and the sweep jobs are read-only. Dispatch one read-only `scout` job per group of tasks sharing a work shape, briefed with [`reference/ladder_board_sweep.md`](reference/ladder_board_sweep.md) plus its tasks, the tier file, the summary file and the vault battery folder.
2. Reconcile each gap with the other sources (§What lands), apply what lands, run `ladder_prose_check.py`, and update the registry fields the results change (roles, supplementary, effort evidence, compaction notes).
3. Read each swept model's rescue rate from `board.json` `rescueRates[<model label>]` (`cells`, `rescued`, `byKind`; a rescue is the launcher's resume on an empty final turn or a schema failure). When `rescued` over `cells` marks a reliability limit in agentic use, the `±` cell names that limit in words ("needs a resume on empty turns in agentic work"); the count stays out of `±`. No `rescueRates` entry means unmeasured, not clean.
4. Run `bench.py ladder-lag --mark <tasks>` and commit the ledger with the ladder edit.

## Park or restore a row

A request to park or restore a row runs this section alone. The ladder holds the rows a route can reach. A row no route reaches waits, every cell intact, in `<vault>/<project>/Claude/Meta/Benchmark/model-ladder-archive.md`, whose §Restoring a row sends here; it is never read to pick a model. Either move lands on the owner's yes (*Authority* below) and ends with `python3 .claude/tools/ladder_prose_check.py` exiting 0.

**Park:** show the owner the row and why no route reaches it. On yes, move the row to the archive under its own heading, with what would bring it back.

**Restore** (a name the archive does not hold stops with the names it does; a row already on the ladder needs no restore, so offer to delete its archive copy):

1. Add the route: the registry row and its launcher, until `python3 .claude/tools/model_registry.py --check` exits 0, `python3 .claude/tools/model_registry.py resolve <alias>` prints the row, and the transport's launcher `--check -m <alias>` prints `OK`. A route the registry already serves is done.
2. Audit the row as a version takeover (§What lands, *Version takeover*), because its cells are as old as the day it was parked.
3. Show the owner the audited row and the tiers it should claim. On yes, move it into the Role guidance table, delete it from the archive and set those tiers in registry `roles`, without which `for-role` never lists it.

## What lands on the ladder

A cell states whatever decides a pin within the tiers the row claims, for example the work it is the cheapest reliable pick for, the work where it is the strongest pick when quality outranks cost, a strength, an efficiency or inefficiency, a weakness or a reliability limit. A `−` clause never bars a work shape inside a tier the row claims: a row that cannot do a tier's work loses the registry claim instead. It never states a benchmark placement or figure: a `bench` result reaches a cell only where it disagrees with `pub` or `use`, or shows a failure a pin must avoid. When sources disagree on a shape, first find the scope that separates them (problem size, how open the problem is, how many parts interlock) and state each verdict with its scope ("matches opus on scoped architecting; opus is stronger on complex open design"). With no separating scope, the owner's `use` ruling stands; between other sources (`bench`, `pub`, an `/orchestration_metrics` readout of rated dispatches), weigh how many runs back each side and how close each is to the work the pin serves. A thin side (no repeat behind it, every run on one calendar day, arms that shared no run day, or a gap inside the run-to-run spread) changes no clause the other side supports: queue a repeat run on another day or a `/pin_ab`. A provider can change a model's behaviour between days, so a gap that time alone could explain is no model difference.

Lead a cell with its routing verdict ("the cheapest reliable execution of a converged plan", never "executes a converged plan at the top of the board"). A row's `effort` and `±` cells cover every work shape of every tier its registry rows claim, including everyday shapes no battery task measures (surveys, explore lenses, rubric checks). A measured shape gets its verdict judged against the other rows claiming its tier (`TASKS.md` maps tasks to shapes). An unmeasured shape takes its verdict and starting effort from the row's nearest measured shape, its intel and the owner's rulings, and is marked unmeasured. A row that matches a pricier row paid from the same plan on a shape is that shape's cheapest reliable pick, and the cell says so even when the row's other results are unremarkable. A clause that limits a row rests on a weakness a source shows or on an owner ruling, never on the absence of a benchmark or other source: `unmeasured` tells a reader what the evidence covers, and a limit built on it keeps a capable row idle. A clause about a seat or a pairing states when an orchestrator adds the row and what to check in its return, never only that it does less. A strength claim needs a lead outside the judge band; a cheap row that matches the strongest rows says so, since then no pricier pin buys quality.

- **Write a model tendency, never this run:** *"exhaustive over a diff, slow"*, not *"this run found N defects"*. Word an observed outcome by how many runs show it: *can* for one or a few, *often* or *usually* as they recur, *almost always* only across many; never as a certainty (*"its findings are wrong"*). A routing directive conditioned on the work (*"never the lone seat on a broad review"*) is policy and stays absolute. Registry `supplementary` marks a tier a row fills only as an added review seat beside a qualified seat; ingest sets it only when the owner rules it, and a cell states the tendency without restating the entry.
- **`effort` owns every effort level; a `±` cell names none.** A `±` cell compares with another row by family and scope ("trails opus on complex open design").
- **An `effort` cell gives the starting effort per work shape: each level, then the shapes that start there, levels separated by `·`.** It adds the signal that moves an effort (how well a defect can hide, how convoluted the problem) only where that signal changes a pick; `orchestration` §5 *Effort* owns the raise and the lower. A range names both its ends. A shape whose breadth and depth vary from job to job (surveys, explore lenses, chained research) takes a range from the lowest effort measured or used to serve it up to the row's top allowed effort, higher as the breadth and depth the question needs grow.
- **A clause is as wide as the evidence behind it.** A result from one task, one effort or runs whose spreads overlap supports a scoped statement ("showed no gain on chained research; untested elsewhere"), never a claim about the model or the effort in general. An effort that is enough on one task has not shown the others fail, and "only", "always" and "never" need results across shapes.
- **A claim earns a place only where its row can be the pick, and the owner accepts any removal.** A claim is a registry `roles` token or `supplementary` seat, or an effort rung a cell names. Before writing one, at intake on any evidence (owner claims included) and at every later edit, name the shapes it would be picked for. A shape a same-plan row serves as well for less, by the evidence the claim rests on (`pub`, `use`, `bench`), is not one; a claim left with no shape is not written. A dominator on another plan leaves the claim as that plan's fallback when its quota runs out; dominance on a shape the claim does not cover says nothing about it. To remove a measured effort level, the battery command `ladder-dominance "<model>·<effort>"` lists, per task, the pins that score within the judge band or higher at no more cost, with the speed gap, each pin's rated real dispatches and whether it is paid from the same plan. Propose the removal only when same-plan pins dominate it on every shape its cell claims for it; an unmeasured shape gives no verdict. A dominator counts only if it is available and claims the shape's tier. The proposal carries the listing and what the real dispatches add: they corroborate it, or show the dominator never ran here or ran poorly. A level whose cell states what it buys is not proposed again. Registry `effort.avoid` lists only a level removed this way.
- **A cell is read mid-dispatch, so every clause changes a pick.** Cut a clause that restates another column, the Role definitions or the selection rules, explains a term, or narrates why. Call an effort level an effort, never a rung. Which plan, bucket or quota pays is the fan-out's pick (Selection line rule 2): a `billing` cell names only `vendor · mode` per plan, and no other cell names a quota state or a fallback when a plan runs low.
- **Every shape an `effort` cell names is a term of the table under §Work-shape terms, and names work an orchestrator can recognize before it dispatches.** A segment is its level or range, then its shapes joined by `, ` or ` and `; a gloss goes in parentheses and a moving signal after `, higher as`, so neither names a shape. A shape the table lacks gets its Terms row first (the term, the `tier/shape` it covers or `—`, its meaning). A property an orchestrator cannot see before it dispatches (a brief whose premise is secretly false, a benchmark's scoring partition) is a benchmark construct, never a shape.
- **Rewrite an existing clause or add none.** Appending one observation per ingest turns a routing table into a changelog.
- No score, task id, date, arm count, wall-clock figure, multiplier, run description or per-run link in `±` or `effort`; `ladder_prose_check.py` enforces this mechanical half.
- An observation that would not recur belongs nowhere. Say so in `doesNotShow` and stop.
- **Authority:** the owner may edit any cell at any time, and that cell stands until the owner revises it. An agent proposes a change to a cell's value (an `effort` level, a `±` clause, a strength) with its evidence through this command, and it lands only on the owner's yes in the session that proposes it. Detail behind a cell (the board, `pub-evidence.md`) needs no approval. Any source mix can set a row, and a row and its tier claims may start on `pub` evidence. Tag the row's `evidence` cell with every source it rests on; the claim itself goes to `Claude/Meta/Benchmark/ladder-ingest/pub-evidence.md` (a `pub` claim) or the board (a `bench` cell), never into a cell.
- Set `cost` from tokens per result (output, uncached input and cache reads counted apart; a cache read costs about a tenth of an input token) times the row's per-token price (registry `price`); never from turns × minutes.
- Rows name product-line families, never versions or transports. Parallel active variants with distinct use (a Max line beside a Flash line) are separate families. A family with a fanout-or-above claim gets its own row; scout-only families share the `scout pool` row, which lists them. A new version takes over its family's row: replace only the cells it ran, and keep older evidence for the rest until a cell or an owner ruling shows the new version differs. A version gets its own row only when two versions are worth running for different work.
- **Version takeover audits every inherited clause.** When a row's model version changes, read each `±` and `effort` clause against the new version's current board cells, the owner's rulings and what the new version's published results say. A clause stays when one of them backs it or none contradicts it; a contradicted clause is rewritten or deleted. Then run the battery command `ladder-lag --audited <row>`.
- Tier claims live only in registry `roles`, never in a ladder cell; a `supplementary` entry is a seat constraint, never a claim, and lives only in the registry. No row claims another model's alias.
- The ladder holds only what a reader pinning a model needs. An editing rule lands here, and `ladder_prose_check.py` `TOP_LEVEL_BANNED` names its phrase so it cannot drift back.

Done: Adjudication present, the ladder row reads as a tendency, `ladder_prose_check.py` exits 0.

## Work-shape terms

Terms the cells use: an effort cell names each work shape by one of these terms, exactly, and `covers` lists the tier shapes a term names. A row's cells name every shape of every tier its registry rows claim; a tier a row lists only in `supplementary` needs a `supplementary/review` term. `ladder_prose_check.py` reads this table.

| term | covers | meaning |
|---|---|---|
| session | orchestrator/session | running a session: scoping, dispatching and reviewing across systems |
| long session | orchestrator/session | a long-horizon session |
| default | — | the start effort for a work shape no other segment of the row's cell names |
| architecting | architect/architecting | solution design at any scope |
| fresh architecting | architect/architecting | design with no existing design to extend |
| scoped architecting | architect/architecting | one change inside an existing system |
| open-ended architecting | architect/architecting | architecting whose answer space is open (fresh design, ideation) |
| planning | architect/planning | a plan from a design, thin or thick |
| thin-spec planning | architect/planning | the planner settles open design choices |
| thick-spec planning | architect/planning | the design is settled; the plan sequences and covers it |
| tight-spec execution | executor/execution | the spec states every behavior |
| loose-spec execution | executor/execution | the spec states the goal, not the means |
| converged execution | executor/execution | only execution remains |
| scoped execution | executor/execution | execution of one change inside a stated scope |
| ambiguous execution | executor/execution | the executor must judge a result no check scores (`orchestration` reference `slice_pins.md`) |
| test authoring | executor/execution | writing tests |
| work under an oracle | executor/execution | execution whose result an oracle scores |
| parity refactor | executor/execution | a restructure an oracle proves behavior-identical |
| bug fix | executor/execution | a fix of a defect whose cause is already evident |
| debugging | executor/debugging | finding and fixing a defect whose cause is not yet known |
| root-cause debugging | executor/debugging | debugging that ends at the defect's cause |
| red-team | — | attacking a concrete artifact to find what breaks it |
| oracle | — | a mechanical check that scores the result (a test suite, a golden file) |
| survey | fanout/survey | a wide read that locates and sums up across many files; a missed item is its failure |
| explore lens | fanout/survey | a survey run as one lens |
| chained research | — | each answer feeds the next question |
| mechanical fan-out | fanout/mechanical | extraction, enumeration, text comparison and rubric checks |
| rubric check | fanout/mechanical | a verdict per item against a written rule |
| checklist audit lens | fanout/mechanical | a lens that gives a verdict per item against a written list |
| locate | scout/locate | find where something is |
| enumerate | fanout/mechanical, scout/locate | list every member of a set |
| extract | fanout/mechanical, scout/locate | pull facts out of supplied material |
| copyable extraction | fanout/mechanical, scout/locate | extraction whose every fact is copyable from the supplied material |
| bounded lookup | — | a lookup whose scope is stated |
| doc prose | — | prose written from supplied material |
| open judgment | — | a judgment on an open question no check scores |
| review | supplementary/review | checking an artifact for defects |
| broad review | supplementary/review | a review of a whole subject rather than one lens |
| plan review | supplementary/review | a review of a plan |
| design review | supplementary/review | a review of a design |
| review lens | supplementary/review | a lens: one narrow review pass with a stated check |
| anchored review lens | supplementary/review | a review lens handed the artifact and the check |
| design-review lens | supplementary/review | a review lens on a design |
| review seat | supplementary/review | one reviewer's seat in a review |
| added review seat | supplementary/review | a review seat added beside qualified seats that together carry every mandate |
