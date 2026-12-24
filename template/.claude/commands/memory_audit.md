---
description: Sweep auto-memory for hygiene drift, entry by entry
disable-model-invocation: true
---

# /memory_audit — Memory Retroactive-Hygiene Pass

Retroactive sibling to `/autolearn`'s save-time gates. `/autolearn` stops *new* low-quality entries at save time; this pass sweeps the *existing* backlog under `.claude/auto-memory/` (hot `*.md` + cold `archive/`) entry by entry: **lenses 1–4 share Step 1's one-time enumeration**, and **lens 7 is one tool pass over every entry in Step 1a**.

1. **Mechanism-claim verification** — isolate cause vs symptom (the original core; *the core discipline* below). Retroactive sibling of `/autolearn` §Mechanism claims.
2. **Overfit-to-Specific** — does the *rule itself* name a specific file/PR/ability/SHA/session-date? (check definition: `instruction_quality` §3b *Overfit-to-Specific*).
3. **Documentation-drift** — is this a gotcha/rule, or feature-doc that belongs in a code `<summary>`? (litmus: the runtime memory prompt's list of what not to save).
4. **Decision-time placement** — at what moment is this rule needed, and does its destination match? (litmus: `CLAUDE.core.md` *Memory* and `instruction_quality` §5, the SoTs).
7. **Citation currency** — does every path, command, flag and symbol the entry cites still exist, and does its `How to apply:` point at the file that owns the procedure? (save-time rule: `commands/reference/codify_memory.md` §Memory landing).

No command owns the *dedup / durable-vs-dated* pass — do it by hand inside a memory-consolidation session, applying the SSOT test in `.claude/commands/reference/codify_memory.md` §Memory landing.

**Why it exists.** A saved causal claim can mislead future work if its evidence proves only the symptom.

## The core discipline (do not skip)

A cited incident proves a **symptom was witnessed** — it does NOT prove the **stated cause** is correct. "Changing Y fixed the failure, therefore Y caused it." has only the *symptom* pinned; the causal step is an un-isolated inference. That inference is the risk class.

For every mechanism claim, the bar is: **does the cited evidence ISOLATE the mechanism, or only the symptom?**

- **Mechanism-isolated** (→ confirmed): a code anchor showing the exact mechanism in source; an isolating test that varied one variable; a controlled reproduction; a doc/spec that states the behavior verbatim.
- **Symptom-only / inferred-cause** (→ the risk class): an incident/date/"fixed by Y" where the stated cause was assumed, not isolated. Re-check if cheap; flag with the exact isolating test if expensive. **Never auto-confirm from the citation alone.**

Practice what you audit: name the single command/test that would FALSIFY each claim, then run it. A fix that "worked" or a single observation is NOT verification.

## Procedure

### Step 1 — Classify every entry (parallelizable)
Enumerate all files (`ls .claude/auto-memory/*.md` + `archive/*.md`). Fan out classification over batches sized so each batch's files and per-file output fit the reader's verified context (hand each an **explicit path list**, per `gotcha_workflow_fanout_search_false_absence.md`). In the one read of each file, tag it for all four lenses:

- **Lens 1 — mechanism claim?** A **falsifiable mechanism claim** (testable statement about how a tool/engine/API/system *behaves*: "X causes Y", "Z is case-sensitive", "A bypasses B") vs **out-of-scope** (preference / process rule / event-fact / design recommendation / descriptive note). A design-rule file can carry one embedded mechanism claim — extract it. Archive files are multi-fact: extract each distinct claim. Per mechanism claim, report: the one-line claim, any evidence line quoted verbatim (`Verified:`/`Concrete:`/`Witnessed:`/`Evidence:`/`Source:`/code-anchor), and a proposed falsification check (or `EXPENSIVE: <why>`).
- **Lens 2 — overfit candidate?** Does the **rule itself** (the headline/principle, not the `Why:`/`Concrete:`/evidence line) name a specific file path, PR number, ability name, commit SHA, or session date? Flag as overfit-candidate with the offending name. **Carve-out:** `feedback_*` files are deliberately concrete corrections-to-future-self — do NOT flag them unless egregious; their job is to remind future-Claude of a specific user correction, not to be a transferable principle.
- **Lens 3 — drift candidate?** Is the entry feature-documentation (API signature, formula/budget description, feature narrative with no surprise element) rather than a gotcha/rule? Flag as drift-candidate. Litmus: *"Would forgetting this cause a bug or wasted time?"* No → it belongs in a code `<summary>`, not memory.
- **Lens 4 — decision-time placement?** Report `decision-time: pre-trigger | file-class <glob> | domain-entry`. Standard: `instruction_quality` §5; destination table: `/codify` §Step 4's rows (`.claude/commands/reference/codify_route.md`) — read it there.
    - **pre-trigger** — the decision is made before any file is open (process, planning, tool-routing, cross-cutting design, preference), so it must fire unprompted.
    - **file-class `<glob>`** — the decision is made with a file of that class already open. Qualifies only when the glob is prefix-anchored below the repo root (`Tests/**/*.cs`, `DomainCore/**`, `HSM/**`). An extension-only glob (`**/*.<source-ext>`, `**/*.md`) matches nearly every session and defers the cost rather than removing it — report those as `pre-trigger`. Decide width by **reading the glob string**, never by counting files and never with `git ls-files` (it reports the git index, not the loader's filesystem glob, and returns 0 for a submodule path such as `Submodule/**`).
    - **domain-entry** — surfaced by a deliberate domain search.
  
  **The burden of proof is on hot** (`instruction_quality` §5 A2). Apply it per file: a hot file that fails the test is a demote-candidate, and a `domain-entry` or `file-class` verdict is an automatic demote/split candidate. A **cold** file promotes only when it passes that same two-part test — rare by design; when in doubt it stays cold, because search is the recall path.

### Step 1a — Citation currency (lens 7; deterministic)
The full entry list overflows a command line, so pass it as a list file: `printf '%s\n' .claude/auto-memory/*.md .claude/auto-memory/archive/*.md > .claude/scratch/memory_files.txt`, then `python3 .claude/tools/verify_doc_citations.py --kinds all --json --only missing,unparseable @.claude/scratch/memory_files.txt > .claude/scratch/memory_citations.json`. Read each entry's rows from that file, and keep missing and unparseable citations as separate lists: an unparseable citation is neither found nor missing. A missing row is a candidate. Before choosing its outcome, confirm the citation names a repo artifact: a vault note, a file on another host or a git ref is outside the tool's reach, not stale. Then read each entry's `How to apply:` line and mark it when it restates a procedure a harness file owns, or cites an owner that is missing or no longer states the decision; find the owning file by `Grep` over `.claude/` for the decision's own terms.

### Step 2 — Triage each mechanism claim (serial, Claude-side)
Verification is bespoke and stays Claude-side — **never delegate the adjudication** (delegated guessing is the failure mode this whole pass exists to catch). For each claim, assess evidence quality per *the core discipline*:
- **Mechanism-isolated already** → confirmed; stamp `**Verified:**` pointing at the existing anchor (re-confirm the anchor with a quick grep/read if cheap).
- **Symptom-only / no-evidence + cheaply checkable** (a grep, a config read, a one-variable test, a code read) → run the check now. Then **confirm** (stamp), **correct** (rewrite to the true mechanism + stamp), or **quarantine** (mark the claim false).
- **Expensive / not cheaply verifiable** (needs the engine or runtime running, a second consuming project, parallel-subagent repro, session-timing) → flag with the EXACT check a human/agent must run. Do not guess.

### Step 2b — Overfit, drift and placement adjudication (serial, Claude-side)
Adjudication stays Claude-side (same reason as Step 2). Lenses 2–4 and 7 propose *edits*, not stamps — surface them for one-pass user review at report time; do not auto-apply destructive merges/deletes.

- **Overfit candidates (lens 2)** → one of three outcomes (per `instruction_quality` §3b *Overfit-to-Specific*): **Rewrite** — promote the principle to the headline, demote the specific name to a `Concrete:` evidence line (most land here); **Merge** — if the principle already exists in another entry, fold this one's evidence in and delete; **Delete** — only if the rule was always one-shot situational with no transferable principle (rare). Honor the `feedback_*` carve-out from Step 1.
- **Drift candidates (lens 3)** → **Keep** (it carries a real surprise/bite), or **Relocate** — move feature-doc content to a code `<summary>` / cold `archive/` runbook, leaving at most a one-line `MEMORY.md` pointer if hot-tier surfacing is still warranted.
- **Placement candidates (lens 4)** → **Demote** (`git mv` hot → `archive/`, drop the `MEMORY.md` pointer), **Promote** (reverse), or **Split** for a `file-class` verdict: the one-line rule goes to `rules/<name>.md` with a `paths:` glob, the evidence file stays under `auto-memory/`, the pointer drops. **Demotion executes regardless of index headroom** — an unjustified hot pointer is wrong at any index size, and demotion is cheap: cold stays searchable, so the move carries no claim re-verification. **Never delete or rename during a tier move** — the move alone breaks nothing. Note tier moves for `/sync_baseline` — auto-memory paths are baseline-tracked in both tiers, so a move registers as drift.
- **Citation findings (lens 7)** → **Repoint** (rewrite `How to apply:` as a pointer to the owning file and section), **Fix owner** (cite the decision's current home), **Fix citation** (a renamed path, command, flag or symbol), or **Retire** (the decision no longer exists anywhere: delete the entry and its pointer after the inbound-reference sweep).
- **Failure catalog** (`python3 .claude/tools/kfm.py index`) → **Retire** an entry whose failure can no longer happen because the code, tool or step it needs is gone: reviewers scan every trigger, so a dead one costs each review. Cut it to its heading, `### <ID>. (retired) <name>`: no reader lists it then, and its number is never given to another failure.

After any merge or delete, `Grep` the removed names across `.claude/` and rewrite every `[[wikilink]]` and bare citation: memory files are cited bare by name from skills, commands and hooks, so a removal without this sweep breaks citations exactly as a rename would (`feedback_memory_file_refs_no_markdown_links.md`, `instruction_quality` §4).

### Step 3 — Stamp + report
Stamp `**Verified:** <YYYY-MM-DD> memory-claim audit — <the check that isolated it>` on confirmed/corrected mechanism claims (greppable, so the next pass skips them). Keep hot-file stamps to one line — the next audit greps the `**Verified:**` line, and a line-oriented grep loses a multi-line stamp's tail. When a stamp records a partial result (e.g. field-absence confirmed but behavioral half doc-cited), say so explicitly — `**Verified (partial):**` — rather than overstating. (Overfit/drift/tier edits are not stamped — they change the entry itself.)

After any tier move, verify the index invariant: every `MEMORY.md` pointer resolves to a hot file, and no pointer repeats another. A top-level file with no pointer is allowed, because the index holds hooks only for rules that must fire unprompted and search recalls the rest. Report the new index byte size against the cap.

Output a report: **(1) mechanism** — per claim `{confirmed | corrected | quarantined | flagged}` with the check run or required; **(2) overfit** — per candidate `{rewrite | merge | delete}` proposal; **(3) drift** — per candidate `{keep | relocate}` proposal; **(4) placement** — per candidate `{demote | promote | split}` proposal with its `decision-time` verdict; **(7) citations** — the missing and unparseable counts, then per entry `{repoint | fix owner | fix citation | retire}`. Summarize counts; list the FLAGGED mechanism claims and all proposed edits (the actionable residue) for one-pass approval.

## Scope discipline
Report the few un-isolated claims, overfit headlines and feature-doc strays, and add lens 7's missing and unparseable citation counts as separate lists. Most entries are preferences/process/event-facts, already-correct `feedback_*` corrections, genuine gotchas, or already in the right tier — so report-only, with targeted cheap checks, is a valid outcome, and re-validating sound entries or manufacturing findings is not the work.
