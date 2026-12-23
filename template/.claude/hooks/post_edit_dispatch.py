#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: PostToolUse dispatcher for the calls that write files (Write, Edit, Bash) and the Workflow launch.

One settings.json entry runs the post-edit advisory chain in one interpreter.
Resource normalization belongs to pre_edit_dispatch.py; post-edit advisories
merge into one additionalContext payload.

Order (cheapest text scans first, then the file-reading guards):
  1. check_logger_tag_prefix.process — untagged JmoLogger call on an added line
  1b. pronoun_fact_report.process    — a gendered pronoun the edit adds to a `.claude/` text file
  2. design_surface_reminder.process — an exported bool the edit introduced beside an exported slot whose type the repo shows to be a family
  3. reach_carry.process             — the reference units an earlier event had no room for, delivered ahead of this event's own
  4. task_brief_facts.process        — a dispatch artifact a Write, Edit or shell command wrote, or a launch named: its declared reference units, a malformed `task` block, the dispatch-prep notice
  5. runaway_scan_reaper.check       — throttled orphaned-search reaper (adapter: _reaper_process)

Ahead of them all, and on every call the matcher takes, go the message a dispatched job is owed
(`_hook_parts.job_messages`) and the owner's line for a sidecar launched since the last call (`launch_line`), which
rides `systemMessage` and never reaches the model.

Sub-hook contract: `process(payload)` returns `{"context": <text>, "fault": <line>}` (each key only when it has a value)
or None; `{"stderr": <text>}` records diagnostics. A `fault` is a lost reference delivery (`_reach.fault_text`) the member
returns as data: the dispatcher's join tells it where it fits, once per window.
An `"emitter"` member (it delivers reference units whole and records each as delivered) is called
`process(payload, merged_size, deadline)` with the size (`_hook_parts.merged_size`) of the contexts the members above it
already hold, so its units fit what the bound leaves, and a `time.monotonic()` deadline, `EMIT_BUDGET_S` after the
dispatch began. It runs to its end without the advisory timeout: a result abandoned at a timeout would leave recorded
deliveries the agent never saw. The client's own PostToolUse timeout (45 s, `settings.base.json`) would do the same, so
an emitter claims no unit it starts after the deadline. It is still called past it: it records the units it would have
delivered as pending (`_reach.defer`, one write, no claim), and the agent's next event delivers them through
`reach_carry`, whatever that event is. Measured on the real tree, the slowest emitter run (35 briefs) takes 0.08 s; the
budget bounds the only slow case, a locked state file that makes each of an event's locked writes wait its 2 s. Each sub-hook self-gates on tool_name and
file suffix, so the union matcher is safe (a Bash call whose command, cwd and project dir name no artifact folder
reaches no member: `may_write_artifact`). `process(payload)` is the dispatcher entry for every
member; only a sub-hook also registered or invoked directly keeps its own main()/hook() for a standalone run.

Output contract:
  - The merged advisories are one value, which `_hook_parts.join_contexts` bounds at `HOOK_TEXT_CAP`: a context that
    does not fit drops whole and names its hook on stderr, so a unit a member recorded as delivered is never cut.
  - additionalContext is the only model-visible advisory channel on PostToolUse
    (stderr on an exit-0 PostToolUse path is a dead channel — archive_hook_gotchas.md).
  - Each sub-hook imports and runs alone. Import, runtime, and timeout faults stay
    non-blocking, name the sub-hook on stderr, and cannot erase another advisory.

Wired in: settings.json hooks.PostToolUse with matcher "Write|Edit|Bash|PowerShell|Workflow".
"""

import importlib
import json
import os
import queue
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_state  # noqa: E402
import _optional_hooks  # noqa: E402
from _hook_parts import job_messages, join_contexts, merged_size  # noqa: E402
from _reach_artifact import SCRATCH, WORKFLOWS  # noqa: E402

CHAIN = (
    ("check_logger_tag_prefix", "advisory"),
    ("pronoun_fact_report", "advisory"),
    ("design_surface_reminder", "advisory"),
    ("reach_carry", "emitter"),
    ("task_brief_facts", "emitter"),
    ("runaway_scan_reaper", "reaper"),
)
CHAIN = _optional_hooks.adopted(CHAIN)  # a sub-hook of a layer this project did not adopt is absent
SHELL_TOOLS = ("Bash", "PowerShell")

SUBHOOK_TIMEOUT = 5.0
EMIT_BUDGET_S = 25.0  # of the client's 45 s: leaves room for the last locked writes of an emitter that starts just inside it
# The folder names an artifact path must hold (`_reach_artifact.is_candidate`), read from its own markers.
ARTIFACT_WORDS = tuple(marker.strip("/").rsplit("/", 1)[-1] for marker in (SCRATCH, WORKFLOWS))


def _fault(name, phase, detail):
    return f"[post-edit-dispatch] {name} {phase} fault: {detail}\n"


def _reaper_process(input_data):
    """Adapter: runaway_scan_reaper.check returns lines, the chain contract wants {"context"}."""
    lines = importlib.import_module("runaway_scan_reaper").check(input_data)
    return {"context": "\n".join(lines)} if lines else None


def _invoke_emitter(name, process, input_data, held, deadline):
    """`("ok", result)` or `("fault", phase, detail)` of an emitter member, run to its end on this thread. An emitter
    records each unit it returns as delivered, so a timeout that discards its result while it keeps running would lose
    units the agent never sees; it is bounded by its own work and the client's hook timeout instead."""
    phase = "import"
    try:
        target = process or importlib.import_module(name).process
        phase = "runtime"
        return "ok", target(input_data, held, deadline) or {}
    except Exception as exc:
        return "fault", phase, f"{type(exc).__name__}: {exc}"


def _invoke(name, process, input_data, held=None, deadline=None):
    if held is not None:
        return _invoke_emitter(name, process, input_data, held, deadline)
    result_queue = queue.Queue(maxsize=1)

    def run():
        phase = "import"
        try:
            chosen = _reaper_process if process is None and name == "runaway_scan_reaper" else process
            target = chosen or importlib.import_module(name).process
            phase = "runtime"
            result_queue.put(("ok", target(input_data) or {}))
        except Exception as exc:
            result_queue.put(("fault", phase, f"{type(exc).__name__}: {exc}"))

    thread = threading.Thread(target=run, name=f"post-edit-{name}", daemon=True)
    thread.start()
    thread.join(SUBHOOK_TIMEOUT)
    if thread.is_alive():
        return "timeout", None
    try:
        return result_queue.get_nowait()
    except queue.Empty:
        return "fault", "runtime", "sub-hook returned no result"


def may_write_artifact(input_data):
    """False only for a shell call (Bash or PowerShell) that can neither write nor launch a dispatch artifact,
    decided without importing the write grammar. A path is an artifact only when it holds an artifact folder name
    (`ARTIFACT_WORDS`), and the grammar resolves a path from the command's words, the call's cwd and the session
    project, so a call whose command text (quotes, backslashes and backticks removed, so a word split by them is
    whole again), cwd and project dir hold no such name cannot reach one. Any other tool, or a call whose command is not text, keeps the chain. A name assembled
    from shell variables or an escape the text does not spell out is not seen here."""
    if not isinstance(input_data, dict) or input_data.get("tool_name") not in SHELL_TOOLS:
        return True
    command = (input_data.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return True
    haystack = " ".join((command, str(input_data.get("cwd") or ""), os.environ.get("CLAUDE_PROJECT_DIR") or ""))
    haystack = haystack.translate({ord(ch): None for ch in "\"'\\`"}).lower()
    return any(word in haystack for word in ARTIFACT_WORDS)


def launch_line(input_data):
    """`dispatch_table.launched` for a session that has a job index, else None: most calls cost one file check. A
    failure costs the line, never the call."""
    session = input_data.get("session_id") if isinstance(input_data, dict) else None
    if not session or not os.path.exists(os.path.join(_hook_state.state_dir(), "%s.jobs.jsonl" % session)):
        return None, ""
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
        import job_state
        if not job_state.unshown(session):
            return None, ""
        import dispatch_table
        return dispatch_table.launched(session), ""
    except Exception as exc:
        return None, _fault("launch_line", "runtime", f"{type(exc).__name__}: {exc}")


def dispatch(input_data, chain=None):
    """Run the chain over one payload. Returns (exit_code, stdout_text, stderr_text). A shell call that cannot write an
    artifact (`may_write_artifact`) runs no chain member: of them only the artifact reader acts on Bash, and the throttled
    reaper that also runs there is run by `pre_bash_dispatch` before the call."""
    contexts, notes, lost = job_messages(input_data), [], []
    shown, fault = launch_line(input_data)
    notes += [fault] if fault else []
    if chain is None:
        chain = CHAIN if may_write_artifact(input_data) else ()
    deadline = time.monotonic() + EMIT_BUDGET_S
    for entry in chain:
        name, second = entry
        process = second if callable(second) else None
        held = merged_size([text for _, text in contexts]) if second == "emitter" else None
        result = _invoke(name, process, input_data, held, deadline)
        if result[0] == "timeout":
            notes.append(_fault(name, "timeout", f"exceeded {SUBHOOK_TIMEOUT:g} s"))
            continue
        if result[0] == "fault":
            notes.append(_fault(name, result[1], result[2]))
            continue
        result = result[1]
        if not isinstance(result, dict):
            continue

        if result.get("context"):
            contexts.append((name, str(result["context"])))
        if result.get("fault"):
            lost.append(str(result["fault"]))
        if result.get("stderr"):
            notes.append(str(result["stderr"]))

    text, faults = join_contexts(contexts, faults=lost, payload=input_data)
    notes.extend(faults)
    body = {"systemMessage": shown} if shown else {}
    if text:
        body["hookSpecificOutput"] = {"hookEventName": "PostToolUse", "additionalContext": text}
    return 0, json.dumps(body) if body else "", "".join(notes)


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    code, stdout, stderr = dispatch(input_data)
    if stdout:
        sys.stdout.write(stdout)
    if stderr:
        sys.stderr.write(stderr)
    sys.exit(code)


if __name__ == "__main__":
    main()
