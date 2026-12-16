"""The files a fold's own tool calls wrote, read from the record its launcher kept: never from the fold's digest and
never from the disk state of a checkout other jobs also write to.

A record is a stream-json file (a sidecar launcher's `-P` stream, else its `<label>.out.json`: see `sidecar_stdout`) or a Workflow agent transcript
(`agent-<id>.jsonl`); both carry assistant rows whose `tool_use` blocks name each call. A record is complete only
when every call in it is one whose written paths the call names: a writer tool (`WRITERS`) or a known read-only
tool (`READ_ONLY`). Any other call (Bash, an unlisted MCP tool, a spawned agent) may have written a file the record
does not name, so the record attributes nothing and the caller keeps its disk diff.
"""
import json
from pathlib import Path

WRITERS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
READ_ONLY = frozenset({
    "Read", "Glob", "Grep", "ToolSearch", "TodoWrite",
    "mcp__plugin_semantic-search_semantic-search__search",
    "mcp__ai-worker__read_files", "mcp__ai-worker__read_web", "mcp__ai-worker__list_models",
    "mcp__ai-worker__get_stats", "mcp__ai-worker__check_local_queue", "mcp__ai-worker__extract_session_chat",
})


def _events(text):
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def written_paths(path):
    """-> (sorted paths the record's writer calls name, None) for a complete record, else (None, why)."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as err:
        return None, f"its record {path} is unreadable ({err.__class__.__name__})"
    written, calls = set(), 0
    for event in _events(text):
        message = event.get("message")
        content = message.get("content") if event.get("type") == "assistant" and isinstance(message, dict) else None
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            calls += 1
            name, given = block.get("name"), block.get("input")
            if name in WRITERS:
                target = given.get(WRITERS[name]) if isinstance(given, dict) else None
                if not isinstance(target, str) or not target:
                    return None, f"a {name} call in its record names no path"
                written.add(target)
            elif name not in READ_ONLY:
                return None, f"its record holds a {name} call, which can write a file the record does not name"
    if not calls:
        return None, f"its record {path} holds no tool call"
    return sorted(written), None


def _bounded_pointer(path):
    """True for a `-P` stream the fan-out replaced, after a finished run, with a pointer to the identical stdout."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    first = next(_events(text), None)
    return isinstance(first, dict) and "seeAlso" in first and "type" not in first


def sidecar_stdout(entry):
    """The file holding every segment of a sidecar fold's tool calls, for a `fold_jobs.json` entry, else None.

    A resumed launcher appends each segment to its `-P` stream (`<label>.stream`) and replaces its stdout
    (`<label>.out.json`) with the last segment, so the stream is the record while it holds rows. The fan-out
    bounds a finished run's stream to a pointer only when it equals stdout, and then stdout is the whole run."""
    actor = entry.get("foldActor") if isinstance(entry, dict) else None
    label = actor.get("label") if isinstance(actor, dict) else None
    digest = entry.get("digest") if isinstance(entry, dict) else None
    if not (label and digest):
        return None
    beside = Path(digest).parent
    stream = beside / f"{label}.stream"
    if stream.is_file() and not _bounded_pointer(stream):
        return str(stream)
    return str(beside / f"{label}.out.json")
