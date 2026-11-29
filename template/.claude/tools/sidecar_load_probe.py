#!/usr/bin/env python3
"""What a sidecar child loaded before its first turn, read from its own `-R` record and stream.

    sidecar_load_probe.py <record.json>...  [--json]

For each record: its turn-1 context tokens and load facts (`turn1ContextTokens`, `briefChars`, `appendChars`,
`hookChars`), the tools its `system/init` event reported (built-ins apart from MCP tools), the MCP servers and their
connection state, the SessionStart hooks that answered, and the run's result text. The stream is `<record>.out`, which
a launcher writes with `-o stream-json`; a record whose stream is absent or has no init event prints `init: absent`.

An init tool list names the tools the client holds, not the ones whose schema reached the model: a deferred MCP tool is
listed there and absent from the first request. The turn-1 token count is the evidence for what the model loaded, and
a tool call through ToolSearch is the evidence a deferred tool works on that route.
"""
import json
import os
import sys

FIELDS = ("exitCode", "turn1ContextTokens", "briefChars", "appendChars", "hookChars", "numTurns")


def _events(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def probe(record_path):
    """One run's load facts as a dict; a fact the record or stream does not carry is None, never 0."""
    with open(record_path, encoding="utf-8") as fh:
        record = json.load(fh)
    events = _events(record_path + ".out")
    init = next((e for e in events if e.get("subtype") == "init"), None)
    hooks = [e for e in events if e.get("subtype") == "hook_response"]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    row = {"label": record.get("label")}
    row.update({k: record.get(k) for k in FIELDS})
    if init is None:
        row["init"] = None
    else:
        tools = [t for t in init.get("tools") or [] if isinstance(t, str)]
        row["init"] = {
            "builtins": [t for t in tools if not t.startswith("mcp__")],
            "mcpTools": [t[len("mcp__"):] for t in tools if t.startswith("mcp__")],
            "mcpServers": {s.get("name"): s.get("status") for s in init.get("mcp_servers") or []},
            "apiKeySource": init.get("apiKeySource"),
        }
    row["hooks"] = None if not events else {
        "answered": len(hooks), "withOutput": sum(1 for h in hooks if h.get("stdout")),
        "succeeded": sum(1 for h in hooks if h.get("outcome") == "success")}
    row["result"] = None if result is None else {"isError": result.get("is_error"),
                                                  "text": (result.get("result") or "")[:120]}
    return row


def render(row):
    lines = ["%s: %s" % (row["label"] or "?", " ".join("%s=%s" % (k, row[k]) for k in FIELDS))]
    init = row["init"]
    if init is None:
        lines.append("  init: absent")
    else:
        lines.append("  builtins(%d): %s" % (len(init["builtins"]), ",".join(init["builtins"])))
        lines.append("  mcp tools(%d): %s" % (len(init["mcpTools"]), ",".join(init["mcpTools"])))
        lines.append("  mcp servers: %s; apiKeySource: %s" % (init["mcpServers"], init["apiKeySource"]))
    lines.append("  hooks: absent" if row["hooks"] is None else
                 "  hooks: %(answered)d answered, %(withOutput)d with output, %(succeeded)d succeeded" % row["hooks"])
    res = row["result"]
    lines.append("  result: %s" % ("absent" if res is None else "error=%s %r" % (res["isError"], res["text"])))
    return "\n".join(lines)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    as_json = "--json" in argv
    paths = [a for a in argv if a != "--json"]
    if not paths:
        print(__doc__.strip().split("\n\n")[0], file=sys.stderr)
        return 2
    rows = []
    for path in paths:
        if not os.path.isfile(path):
            print("sidecar_load_probe: no record at %s" % path, file=sys.stderr)
            return 2
        rows.append(probe(path))
    print(json.dumps(rows, indent=2) if as_json else "\n".join(render(r) for r in rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
