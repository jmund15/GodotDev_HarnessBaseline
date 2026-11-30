---
decision: it places a rule in a layer, or commits a change to agent-facing harness text
reach:
  - path: .claude/CLAUDE*.md
  - path: .claude/guards/common*.md
  - path: .claude/commands/reference/codify_route.md
---
## Layers

Every rule sits in the layer of the agents that face its decision (H6). A line belongs to the narrowest layer whose readers all face its decision before a narrower trigger could deliver it.

| Layer | Who reads it | Home | Admits |
|---|---|---|---|
| Every agent (universal) | every session and every delegate, and every child launched in a project checkout | the project `CLAUDE.md` with every file it imports (the shared `CLAUDE.core.md` and the layer files): they are split by baseline layer, not by moment | the owner's notes; principles any agent here applies, each with its reason; the floor's rules; project facts every reader needs. Test: would a correctly briefed delegate, on any job here, decide differently without it? |
| Interactive | a session the owner works with directly, an `/overnight` run that reports to them, and a top-level headless run on their behalf; never a dispatched child | `CLAUDE.interactive.md`, printed by the SessionStart hook at every start, clear and compaction | when work becomes a job, answering, asking and reporting to the owner, their corrections and surfaced work, its own waits and wakes, peers, landing and pushing, where a finished result stays |
| A dispatch | a session that dispatches, from its first dispatch | the `orchestration` skill, whose body the client re-attaches after a compaction, and the model ladder (the dispatch gate) | job shape (gather and judge, who designs), briefs, width, model and effort, amending or stopping a running job, reading and verifying returned work |
| A drive | the session running one | the entry command and its drive stage files; the task record | stages, sizing, halts, the record, close |
| A delegate | each job | `guards/common.md`, its kind file and project overlays, then its brief | return, write set, claim rungs, waits without wakes, kind duties |
| Changing the harness | whoever changes agent-facing harness text | this skill, `reference/principles.md`, `reference/layers.md`, `reference/splitting_a_body.md`, `reference/reach_declarations.md`, the project's harness goal file where it has one, `reference/mechanism_litmus.md`, `/codify` | the harness principles and these writing rules |
| Harness code | whoever changes it | `rules/harness_tooling.md` by path, plan check and diff review | code rules and the principles the opening paragraph of `reference/principles.md` names for harness code; strings an agent reads (a deny, injected hook context, tool output an agent acts on) are agent-facing text under §3 and §6 |
| A step | whoever runs it | the command, skill section, reference or tool that owns the step | procedure |

A rule another layer states is cited, never restated. The runtime's listings are such a layer: skill and command descriptions reach every session with their triggers, so the chain never maps a domain to a skill or command and carries only what a description cannot, such as a memory search term or a cross-domain sequencing rule. A refusal row stays in the layer whose readers face the pressure it answers, because no trigger fires when that pressure comes. Every child the project dispatches must receive the every-agent layer, natively or from its launcher, wherever it runs, so no rail restates it. The benchmark's kinds (the `arm`, `bench-review` and `bench-score` rows of `guards/tool_profiles.json` `kinds`) are the exception: each keeps the frame its task defines, because that frame is part of what the benchmark measures and a chain change would move every score. Count loaded bytes per reader, references included. A byte count is a readout: the loaded-set caps live only in `load_census.py` `BUDGETS` (§5 A5), and the one limit the harness does not set is a client's, such as the hook-text cap a SessionStart part carries or a skill's re-attach cap. `MEMORY.md` reaches every agent and indexes recall hooks: a topic and the file that holds its rule. A rule every session faces before any trigger lives in the layer that reads it, never only in a hook.

## Doctrine commits

A decision doctrine commit carries a `premises` block when it rests on a claim (`reference/evidence_contract.md`). A rule marked `basis: thin` or `basis: reasoned` binds like any other: record what contradicts it, and never cite it as settled.
