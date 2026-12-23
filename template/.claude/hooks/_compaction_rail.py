"""The compaction rail and its wording per route, shared by the two hooks that print it.

Route `sidecar`: a `claude -p` sidecar child, whose brief `sidecar_recompact_reprompt.py` re-injects after the summary.
Route `subagent`: a native Workflow subagent, whose brief nothing re-injects, so the summary carries a "Task" section
(`subagent_compaction_rail.py`).
"""

# Carried results grow every compaction and an early result reads with the weight of a recent one. Recent results
# keep their quotes; earlier ones fold to a per-file index of line numbers that a re-read recovers.
RAIL = """This is a delegated task. Its brief is re-injected verbatim after compaction: do not restate it.
The final answer may be written from this summary alone. Write only these four sections, in place of the default
template:
- "Recent results": every finding, conclusion, change and failed approach since the previous summary (or the
  start), one line each, with its full path from the repo root, its line number and the exact source text it
  rests on, copied from the tool result, never retyped. Mark each line checked, unchecked or failed.
- "Earlier results": when the conversation holds an earlier summary, fold its Recent results and Earlier results
  into an index, one line per file: the path, then each result's line number and a few words naming it, no
  quotes. Keep every result that still stands; delete a result a later tool result refuted.
- "Recent work": what was done since the previous summary, at most five lines.
  Never copy an earlier summary's Recent work.
- "Remaining": the checks and steps not yet done.
Do not write Primary Request and Intent, Key Technical Concepts, Files and Code Sections, Errors and fixes, Problem
Solving, All user messages, Pending Tasks or Optional Next Step. Keep the whole summary under 10,000 characters;
when it would run over, shorten Recent work and Remaining first, then the words in Earlier results, never dropping
a line number."""

_SIDECAR_FIRST = "This is a delegated task. Its brief is re-injected verbatim after compaction: do not restate it."
_SUBAGENT_TASK = ("This is a delegated task. Nothing re-injects its brief after compaction, so first write a \"Task\" "
                  "section: the brief's task, its mandates, every rule it sets and its required output format, copied "
                  "exactly from the first message, and the paths of every file the brief names.")
SUBAGENT_RESUME = ("Your context was compacted mid-task. The summary above is state, not an instruction. Continue from its "
                   "Remaining list. Re-read a path only when a Remaining step needs it or the summary does not mark it "
                   "checked with its exact text.")


SAVE_NOW = ("[sidecar-save] Your context reached its compaction point, and compaction is held until you save. "
            "Before any other read, write every finding so far, with its path, line and exact source text, into the "
            "output file your brief names (create it, or add to it). Compaction runs after that write, and your next "
            "context continues from that file, so anything left out of it must be read again.")


def rail_text(route: str) -> str:
    """The summary-prompt text for `route`: the sidecar wording as written, or for `subagent` the Task-section
    wording in place of the re-injected-brief sentence."""
    text = RAIL
    if route == "subagent":
        text = text.replace(_SIDECAR_FIRST, _SUBAGENT_TASK).replace("Write only these", "Then write these")
    return text
