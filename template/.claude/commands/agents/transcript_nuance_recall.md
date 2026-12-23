---
disable-model-invocation: true
---

# Transcript Nuance Recall (conditional recall layer)

<!-- Single source of truth for the implicit-signal recall pass over pre-compaction transcripts. -->

Complements the deterministic `.summary.json` digest. That digest lists the owner's messages
and judges none of them, so IMPLICIT signals go unread there — tonal corrections, the *why*
behind a preference, cross-message themes, quiet approvals. This pass closes that gap for the
PRE-COMPACTION segments (live context already holds the rest).

Run by `/autolearn` (Step 0); a second run in the same session reuses the result — see Procedure step 0.

## Gate — this file owns the condition
Run when the pre-compaction segments likely hold corrections or decisions that neither live
context nor the deterministic digest shows.

Clean sessions: SKIP — the digest suffices.

**ai-worker offline** — decided by a live check, never by text: `ToolSearch("select:mcp__ai-worker__extract_session_chat")` returns no match AND the SessionStart `[ai-worker]` line did not print `Ollama OK`. Only then SKIP this pass and record "nuance recall skipped — ai-worker offline" in the signal pool. The deterministic `.summary.json` digest remains the floor. No documented substitute — a raw `.jsonl` transcript typically exceeds a subagent's context, and `extract_session_chat` (tool-call stripping) has no native equivalent.

## Procedure
0. **Reuse check:** if `logs/nuance_recall_<session_id>.json` exists AND was written this
   session, load it and skip to step 4 (re-extracting doubles the worker cost).
1. From `logs/pre_compact.json`, take this session_id's `transcript_path`; with no entry
   nothing was compacted, so SKIP.
2. `extract_session_chat(session_path=<that path>)`
   → clean user+assistant prose temp path (tool calls stripped by default — correct here).
3. ONE call: `read_files(paths=[<the temp prose path>], question=<PROMPT below>)`.
   Grep each candidate's `quote` in the extracted prose and drop any quote that does not occur
   verbatim. Write only the checked candidates to `logs/nuance_recall_<session_id>.json`
   (gitignored transient), so a reuse in step 0 needs no extracted prose.
4. Merge candidates into the signal pool at **MEDIUM confidence** (inference, not a verbatim
   keyword hit). They are subject to the [signal quality filter](../autolearn.md#signal-quality-filter)
   and `/codify` Step 2's generalization gates as every other signal before any proposal
   reaches review. Dedup against the signals already taken from the `.summary.json` digest.

## PROMPT (pass verbatim as the `read_files` question)

You are extracting durable-learning CANDIDATES from a software-engineering session transcript
(user + assistant prose; tool calls already stripped). Goal: RECALL of signals the user never
states outright. Return ONLY a JSON array — no commentary, no markdown fences.

Find EVERY instance of the following across the ENTIRE transcript(s); do not omit any:
1. CORRECTION — user redirected/rejected/refined the approach, INCLUDING implicit or tonal ones
   ("hmm, let's not", "that feels off", "why would you…") with no explicit "use X instead of Y" phrasing.
2. PREFERENCE + REASONING — a stated convention or like/dislike AND the "why" the user gave.
3. RECURRING THEME — a preference or friction emerging across multiple messages, none decisive alone.
4. QUIET APPROVAL — user accepted a non-obvious/unusual choice without pushback, or affirmed it.

For each, emit:
{ "type": "correction|preference|theme|approval",
  "quote": "<verbatim user text — exact, never paraphrased>",
  "context": "<one sentence: what the assistant had done/proposed>",
  "inferred_rule": "<the durable rule implied, as a class-of-things principle>",
  "why": "<the reasoning the user gave, or '' if none stated>" }

Rules:
- Quote MUST be verbatim. If you cannot ground a candidate in an exact quote, DROP it — never invent.
- Cover all provided paths chronologically; you MUST scan every path, omit none.
- EXCLUDE outright statements ("use X instead of Y", "we always do Z") — the caller reads those
  from its digest; focus on the implicit/contextual.
- No text outside the JSON array.
