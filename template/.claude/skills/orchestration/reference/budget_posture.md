---
decision: A job's paying plan (a `plan` override, a pay-per-token route, a credit-plan row) and the posture bands
reach:
  - artifact: plan
---
# Budget posture

Injected when a jobs file sets a `plan` (§Paying plans: a `plan` override, a pay-per-token route or a credit-plan row). §Posture bands applies when the posture line's `5h` window reads `Ahead` or `Hot`, or a window reads Surplus. `orchestration` §5b indexes both.

## Paying plans

The fan-out picks each job's paying plan by the ladder's selection line rule 2 (`reference/model_ladder_evidence.md`); a job's `plan` field overrides it only for an owner's named plan or a measurement. Pay per token (`costModel: marginal-usd`) only when no fit plan or free route can serve the job: each is exhausted, unreadable, refused by the launcher's `--check`, or left with less than the job needs. A plan spending faster than its window (`provider_bands.ahead_of_pace`) is not exhausted: pick cheaper rows on it, never dollars. A free route (`costModel: free`) spends neither quota nor dollars, so no band, meter or host floor decides it. What limits it is its open slots or its service, which its `for-role` plan line states, and its row's `±` cell: speed, fit, and the provider's eligibility and data terms. List price is a weight, never the spend. On a credit plan (a registry `credit` block) list price is the spend: weigh the job's expected list cost against the dollars its posture clause leaves, since the grant lapses at cycle end. An unreadable window is unknown, never assumed available: a plan whose reader states why it cannot read carries that reason instead of `warming`, while one whose reading merely expired shows its last band with its age and is re-read. A rate limit or an unreadable meter never blocks a dispatch on its own: the last good reading places the job while its windows have not reset, and with none the launch goes ahead with a warning unless a reading shows the plan exhausted.

A plan whose only shortfall is a short window's reset is waited for, not bypassed. When the fitting plan is spending its long window faster than time (`provider_bands.ahead_of_pace`) and another plan's long window has more room, weigh holding the job for that reset: the wait is the short window's time to reset, which can be hours, against the long-window quota the fit would spend and how soon the result is needed. A plan blocked by its longest window is not a wait, and neither is an unreadable one.

## Posture bands

When the posture line's `5h` window reads `Ahead` or `Hot` (past the narrow threshold in `quota_bands.FIVE_HOUR_NARROW_PRESSURE`), the session runs one native job at a time; the fan-out keeps one native job and places the rest on another plan, and the guard denies a second and names the reset and the cross-transport rows that serve its tier. An owner statement lifts it for the session when the transcript verifies it: an owner turn holding the literal `--<transport>` token outside a pasted block (`workflow_provider_guard.owner_lift_found`); no answered question or other free text lifts it. The words in `args.currencyReason: "owner: <words>"` are display only.

A plan in the Surplus band has more quota left than window left. Usage for the rest of the window is unknown, so that never by itself justifies new work. At the close of the current task, offer the owner backlog jobs whose result is a report or a review, never a change to the tree: `/worklog triage`, the project's audit commands, a plan check on an unchecked plan, or the candidate review a commit owes. Route their dispatches by the ladder's selection line, whose plan step takes a plan with quota going unused at reset first. Never interrupt work in flight to spend it.

A free pool's ready count (`python3 .claude/tools/free_pool.py ready`) counts its members not cooled after a failed call; `0/M` means no free member can serve a pin, and the count never by itself justifies new work.
