#!/usr/bin/env python3
"""Proof for tools/sidecar_load_probe.py: it reads a run's load facts from its record and stream.

The positive fixture is a live deferred-MCP child's record and stream (fixtures/load_probe/), trimmed. The negative
cases are a record with no stream and a record missing a load field: each fact it cannot see is None, never 0.

    python3 .claude/tests/test_sidecar_load_probe.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, ".claude", "tools"))
import sidecar_load_probe as slp  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "load_probe", "deferred.record.json")
FAIL = 0


def check(label, expected, actual):
    global FAIL
    if actual == expected:
        print("OK   %s" % label)
    else:
        print("FAIL %s: expected %r, got %r" % (label, expected, actual))
        FAIL = 1


row = slp.probe(FIXTURE)
check("the record's load facts are read", (24442, 453, 856, 13101),
      (row["turn1ContextTokens"], row["briefChars"], row["appendChars"], row["hookChars"]))
check("built-ins and MCP tools are told apart", (["Bash", "Edit", "Glob", "Grep", "Read", "ToolSearch", "Write"], 8),
      (row["init"]["builtins"], len(row["init"]["mcpTools"])))
check("the MCP server states come from init", {"plugin:semantic-search:semantic-search": "connected",
                                              "ai-worker": "connected"}, row["init"]["mcpServers"])
check("the SessionStart hooks that answered are counted", {"answered": 9, "withOutput": 3, "succeeded": 9}, row["hooks"])
check("the result text is carried", ("DONE", False), (row["result"]["text"], row["result"]["isError"]))

# --- the codex route: a deferred tool is listed and found by ToolSearch, and never callable (the premise behind the
# allowlist policy of guards/tool_profiles.json `transportMcp`). The fixture is a live codex child's record and stream,
# trimmed; the child was told to call mcp__ai-worker__check_local_queue after loading it with ToolSearch.
CODEX = os.path.join(HERE, "fixtures", "load_probe", "codex_toolsearch.record.json")
TARGET = "mcp__ai-worker__check_local_queue"


def tool_calls_and_refs(events):
    """(names of tools the child called, tool names ToolSearch returned as tool_reference rows)."""
    calls, refs = [], []
    for e in events:
        for b in (e.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                calls.append(b.get("name"))
            elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                refs += [r.get("tool_name") for r in b["content"] if r.get("type") == "tool_reference"]
    return calls, refs


try:
    codex_events = slp._events(CODEX + ".out")
    codex = slp.probe(CODEX)
except OSError as exc:
    codex_events, codex = [], {"init": None, "turn1ContextTokens": None, "numTurns": None, "_error": str(exc)}
calls, refs = tool_calls_and_refs(codex_events)
check("codex: the init event lists the deferred tool", True, TARGET in ("mcp__" + t for t in (codex["init"] or {"mcpTools": []})["mcpTools"]))
check("codex: ToolSearch returned the tool as a tool_reference row", True, TARGET in refs)
check("codex: the child never called the tool", False, TARGET in calls)
check("codex: the only tool it called was ToolSearch", {"ToolSearch"}, set(calls))
check("codex: the load facts and turn count are read", (14727, 4), (codex["turn1ContextTokens"], codex["numTurns"]))
planted = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": TARGET, "input": {}}]}}]
check("a stream that does call the tool is told apart", True, TARGET in tool_calls_and_refs(planted)[0])

with tempfile.TemporaryDirectory(prefix="load_probe_") as tmp:
    bare = os.path.join(tmp, "bare.record.json")
    with open(bare, "w", encoding="utf-8") as fh:
        json.dump({"label": "bare", "exitCode": 0, "turn1ContextTokens": 100}, fh)
    row = slp.probe(bare)
    check("a record with no stream has no init and no hook facts", (None, None, None), (row["init"], row["hooks"], row["result"]))
    check("a load field the record lacks is None, never 0", (None, None, None),
          (row["briefChars"], row["appendChars"], row["hookChars"]))

out = subprocess.run([sys.executable, os.path.join(ROOT, ".claude", "tools", "sidecar_load_probe.py"), FIXTURE],
                     capture_output=True, text=True, timeout=60)
check("the CLI prints the run and exits 0", (0, True), (out.returncode, "turn1ContextTokens=24442" in out.stdout))
out = subprocess.run([sys.executable, os.path.join(ROOT, ".claude", "tools", "sidecar_load_probe.py"),
                      os.path.join(HERE, "fixtures", "load_probe", "nosuch.record.json")],
                     capture_output=True, text=True, timeout=60)
check("a missing record exits 2", 2, out.returncode)
sys.exit(1 if FAIL else 0)
