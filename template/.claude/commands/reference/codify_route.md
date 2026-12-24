---
disable-model-invocation: true
---

# /codify Step 4: the routing rows

Read at [`codify.md`](../codify.md) Step 4, after the layer is chosen.

| Fires when… | Surface | Owning home | Passive cost | Firing proof |
|---|---|---|---|---|
| a file of a **prefix-anchored class** (below the repo root) is touched | `rules/<name>.md` + `paths:` | `instruction_quality` §5 | zero until matched | the glob string is prefix-anchored below the repo root — decidable by reading it, no tooling |
| an agent **edits** a specific artifact (an editing rule no user of the file needs) | the artifact's maintaining command (`/ladder_ingest`, `/worklog`, `/sync_baseline`, or the project's roadmap command); a judgment rule for the file also takes an `OWNED_NOTES` entry in `hooks/harness_edit_skill_reminder.py` naming the command's `## ` section (a layer file names `layers.md` §Layers), which the hook reads into an Edit/Write made outside the command, since the command does not load on a direct edit; with no command, a check that decides it (Step 3), else the `EDIT_NOTES` entry alone; `instruction_quality` only for a rule covering a class of files, never one file | `instruction_quality` §6 | zero until that edit | the rule appears in no file a reader loads to *use* the artifact, and an edit of the artifact receives it |
| a decision follows an observable precursor the harness can name (a brief or jobs file written, a governed file Read, a read artifact, a compaction event, a gated skill's load), and the rule is too long or too specific for the body that owns the domain | a reference under that skill's `reference/` whose frontmatter declares `decision:` and `reach:`, plus one rule unit or index line in the body; the key kinds and grammar are `skills/instruction_quality/reference/reach_declarations.md` | `instruction_quality` §5; `skills/instruction_quality/reference/splitting_a_body.md` §Splitting a body | the reference's bytes, once per window that meets the precursor | a planted precursor injects the unit, and a committing call after it logs the unit in context (`reach_declarations.md` §Proving a split, step 3) |
| an agent deliberately enters a domain | `auto-memory/archive/` (cold) | `instruction_quality` §5 | zero | the NL paraphrase an agent would search returns it top-ranked |
| the user types it | `commands/` | `instruction_quality` §5 | zero until invoked | a loaded surface names it at signal-time |
| a tool call matches a condition | `hooks/` **+ documented home** | `instruction_quality` §3 | one interpreter spawn per matched call | pass → deliberate violation → revert; the home loads before the blocked action |
| a gate runs over an artifact (diff, plan, PR body, repo state) | lens or lint inside that gate's command (Step 3) | `instruction_quality` §12 | zero until the gate runs | a planted violation yields the finding; a clean input yields none; a lens runs at the pin its gate runs at |
| a named task-shape begins | skill | `instruction_quality` §5, §7 | description bytes, every session | a fresh agent given only the description picks it |
| a decision every agent faces, delegates included, and no trigger exists | the project `CLAUDE.md` chain | `instruction_quality` §5 | every byte, every agent | Step 5 |
| a decision only a session the owner works with faces, and no trigger exists | `CLAUDE.interactive.md` | `instruction_quality` §5 | every byte, every interactive session | Step 5 |
| a decision every delegate faces and no session does | `guards/common.md`, or its kind file | `instruction_quality` §5 | every byte, every delegate | Step 5 |

**The moment rule for the `reach:` row.** A key delivers a rule only when its precursor precedes the decision in every window that faces it. A decision taken as content is written (a brief, a jobs file's rows) or after a read or event takes the keyed reference, and its body keeps a rule unit or index line. A decision committed by a call nothing specific precedes (a launch, a worktree removal) keeps its rule unit in the gated body or its companion, and the keyed reference holds procedure and edge cases only. A decision no observable call precedes stays in the body. A prose pointer ("read X before Y") is no key: it leaves the delivery to the reader.

A `paths:` rule loads on every read of a matching file, and a harness `.md` is read to be executed, so an editing rule never lands there. `rules/` + `paths:` leads **on a prefix-anchored glob** — the only surface both guaranteed-to-load and genuinely free until matched. On a broad glob (`**/*.cs`, `**/*.tscn`, `**/*.md`) the cost is deferred, not avoided, and the row re-ranks below cold memory; width is about session shape, not file count (`Tests/**/*.cs` stays narrow because a gameplay session never opens `Tests/`). Hooks sit mid-table despite the strongest enforcement: they cost a spawn per matched call and can never stand alone.

A `paths:` rule lists its globs in YAML list form, and a rule with no `paths:` loads always, like the chain. Confirm a new rule loads with a fresh read-only job that reads a matching file and quotes the rule without opening it, since a frontmatter that fails to parse loads nothing and reports nothing.
