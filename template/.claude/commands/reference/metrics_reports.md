---
disable-model-invocation: true
---

# `metrics_report.py` — report forms and how to read them

Read when a report is the work: a cost question, a ladder or pin proposal, a panel-seat review, a rating-debt question. Rating and archiving are [`../orchestration_metrics.md`](../orchestration_metrics.md); `metrics_report.py` has no recording flag and never writes the archive, its shards or the verdict file. The one file a report form writes on its own is `--archive-summary`'s `.claude/orchestration_candidates.json`; `--rollup --json PATH` also writes the machine form to the named path.

| Form | Reports |
|---|---|
| (no flag), `--session <id\|dir>` | This session's dispatches with the pending ratings merged in, as `--archive` would archive them |
| `--sidecar-all` | The global sidecar ledger, unlabeled legacy rows included; a spend report |
| `--all-time` | Every session's Workflow runs in this project plus the global sidecar ledger, delegation only, never the account's usage page |
| `--archive-summary` | The archive rolled up across sessions: the model x effort table, the model x role tier readout, task totals, the unrated-by-reason counts, the panel-yield line and the over-pin candidates |
| `--run <runId>` | One Workflow run's per-seat cache write, cache read, output and input-equivalent, with the consolidator on its own row |
| `--rollup [--json PATH]` | The whole session priced: orchestrator `O`, every dispatch attempt `D<n>`, proofs `P`, totals `T`, waste `X` |
| `--job-time <jsonl>...` | Each job stream's or transcript's wall time split into model turns versus each tool category |
| `--pricier-pins [DAYS]` | Archived dispatches pinned while a cheaper row claimed their tier (default 30 days); a fact for review |

## Reading the numbers

Collection joins native Workflow records and labeled sidecar records. The ai-worker server's local calls join from its call ledger (`~/.claude/ai_worker_calls.jsonl`, this session's `caller_session`): each is a sidecar-style dispatch keyed `ai-worker-<call_id>:<call_id>`, and its requested effort is the pin. Keep served model, transport, native currency, cost basis and requested or effective settings separate. The sidecar ledger has a legacy filename; it is not evidence that every row belongs to one provider.

Tables group by served model and requested effort, Workflow and sidecar rows together, each cost in its own unit (quota tokens or USD), and report missingness. Never average across models. Do not treat heterogeneous task totals as causal routing evidence. `cost_usd` is money spent and is empty for a plan-quota run; `list_usd` is the registry list price of the same tokens, the comparison figure across models (`tools/run_cost.py` prices any run the same way). A sidecar row's `cost_basis` is the launcher record's `costBasis`; a missing basis is unknown. Native list prices use the recorded served model or the requested one. Do not copy old vendor price ratios into current recommendations.

Workflow cost is normalized to base-input-token equivalents: output x5, cache-write x1.25, cache-read x0.1. A Workflow row's `served_model` is the model its transcript reports (`null` when unrecorded), and a `MODEL MISMATCH` line means the pin was not honored; a family pin is honored by any model of that family. Effective effort stays unknown. A sidecar row never gains `served_model`, because a proxied child's self-report is not authority.

## Panel lines

Every report prints the panel-yield line: `UNCOVERED` for each not-reached mandate, and each mandate with zero unique findings across its reached merged-seat window (`PANEL_YIELD_WINDOW`, `tools/orchestration_metrics.py`). That line is the trigger to re-open the seat map that merges it. A run of the retired `review-fanout` engine also prints a `Seat overlap` line, and the yield line names a seat key with no unique finding in its recent runs; both read the engine journal and need no rating, and only runs already on disk have one. A review seat's row gains `ledger_join` (`joined`, `absent` or `unreadable`); a joined row carries `author_model`, `domain` and `review_stage`. An absent or unreadable join is unknown, not zero (`tools/review_ledger.py`).

## Why a row is unrated

`--archive-summary` names the unrated rows it can explain, by reason, read at collection and never stored (`orchestration_metrics.unrated_reason`, `UNRATED_REASONS`): `sidecar` (rate it with `--rate`), `panel-seat` (a review lens seat, needs `--mandates`), `engine-step` (a review engine's Merge, Verify or Fold stage, never hand-rated), `not-completed`, `no-effort`, `sampled-out` (reported separately) and `session-never-rated` (no row in that session or run was rated). A row in a session that was rated and otherwise rateable names no reason: it is plain rating debt.

## Over-pin candidates: advisory, not a new default

`--archive-summary` groups historical rows by shape family and emits provisional candidates in `.claude/orchestration_candidates.json`. The clean-only, cost-ratio and turn-count heuristics screen for a comparison worth running; they do not establish matched tasks, equal coverage or avoidable effort. Zero candidates does not prove convergence.

Before testing a candidate, declare the changed factor, frozen inputs, required quality floor, independent review and complete-task accounting: parent work, delegates, failures and rework. Keep currencies and cost bases separate. A missing cost or outcome is unknown, not zero. Retain failed and partial arms. Use `probe` in the verdict record for a deliberate candidate test; it is provenance, not permission to lower a pin.

Promote only when comparable complete-task evidence meets the quality floor across the required sample. The minimum archive sample for ladder proposals is code, in `tools/model_tier_readout.py`. Until it is met, retain the current default; no automatic substituted downgrade or pin-table update follows from a clean result, a cheaper delegate or candidate-list membership.

## Cross-session roll-up

`python3 .claude/tools/metrics_report.py --archive-summary` is the sanctioned surface for `effort` and `roles` proposals (`CLAUDE.interactive.md` §Corrections and surfaced work: aggregate before tuning). It derives the over-pin candidate queue and prints the convergence line. After a session's `--archive`, `metrics_report.py --session <id>` prints that session's per-effort roll-up and names each `defects`, `rework` or `discarded` agent with its cost.
