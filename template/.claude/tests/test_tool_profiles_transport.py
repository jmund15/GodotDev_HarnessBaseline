#!/usr/bin/env python3
"""Proof for the transport policy of tools/tool_profiles.py: which MCP schemas a sidecar child loads, by route.

The decision under test: the same kind resolves to a different MCP delivery on each route, because the
client delivers a deferred schema on one route and not on another.
  - anthropic: schemas are deferred behind ToolSearch (ToolSearch joins the built-ins);
  - codex, deepseek, opencode, go: no policy, so every schema of the job's servers loads;
  - local: a job that adds ai-worker is refused (the child holds the GPU ai-worker's default reader needs).
A resolution with no transport, and a route the table names no policy for, is the profile the table gave
before. The planted config keeps the cases off this machine's registrations.

    python3 .claude/tests/test_tool_profiles_transport.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, ".claude", "tools"))
import tool_profiles as tp  # noqa: E402

CANDIDATES = [
    ("ai-worker", {"command": "aiw"}),
    ("git", {"command": "gr"}),
    ("plugin:semantic-search:semantic-search", {"command": "node"}),
]
CFG = tempfile.mkdtemp(prefix="tool_profiles_transport_")
with open(os.path.join(CFG, ".claude.json"), "w", encoding="utf-8", newline="\n") as _fh:
    json.dump({"mcpServers": dict(CANDIDATES), "projects": {}}, _fh)

AIW = "mcp__ai-worker__"
FAIL = 0
RAN = 0


def check(label, expected, actual):
    global FAIL, RAN
    RAN += 1
    if actual == expected:
        print("OK   %s" % label)
    else:
        print("FAIL %s: expected %r, got %r" % (label, expected, actual))
        FAIL = 1


def resolve(kind, transport, tools=""):
    profile, _spec, _keys = tp.resolve_kind(kind, route="launcher", transport=transport, tools_csv=tools,
                                            candidates=CANDIDATES)
    return profile


def attempt(fn):
    try:
        return "ok:%s" % fn()
    except Exception as exc:  # noqa: BLE001
        return "error:%s" % exc


# --- anthropic defers: ToolSearch joins the built-ins, nothing is denied beyond the row
for transport in ("anthropic", "anthropic-secondary", "anthropic-console"):
    p = resolve("scout", transport)
    check("%s: a kind with MCP servers gets ToolSearch" % transport, True, "ToolSearch" in p["builtins"])
    check("%s: the profile says its MCP is deferred" % transport, "deferred", p.get("mcpDelivery"))
check("anthropic: the built-ins keep the row's own, ToolSearch added",
      ["Read", "Glob", "Grep", "Bash", "ToolSearch"], resolve("scout", "anthropic")["builtins"])
check("anthropic: the denial stays the row's own", [AIW + "write_doc"], resolve("scout", "anthropic")["denyTools"])
check("anthropic: a kind with no MCP servers has nothing to defer, so no ToolSearch", ["Read", "Grep", "Bash"],
      resolve("gate", "anthropic")["builtins"])
check("anthropic: such a kind records no deferral", None, resolve("gate", "anthropic").get("mcpDelivery"))

# --- a proxied route has no policy: nothing is denied beyond the row, and an added server arrives whole
for transport in ("codex", "deepseek", "opencode", "go"):
    p = resolve("scout", transport, "+mcp:ai-worker")
    check("%s: a read-only kind that adds ai-worker is denied write_doc alone" % transport,
          (True, [AIW + "write_doc"], None), ("ai-worker" in p["mcpServers"], p["denyTools"], p.get("mcpDelivery")))
    check("%s: an author that adds it holds all of it" % transport, [],
          resolve("author", transport, "+mcp:ai-worker")["denyTools"])

# --- local: ai-worker is refused
check("local: asking for the server by name refuses",
      True, attempt(lambda: resolve("author", "local", "+mcp:ai-worker")).startswith("error:")
      and "ai-worker" in attempt(lambda: resolve("author", "local", "+mcp:ai-worker")))

# --- an internal kind (a benchmark arm or its review seat) measures a tool frame, so no route policy touches it
for kind, route, tools in (("arm", "anthropic", "Read,Glob,Grep"), ("bench-review", "anthropic", ""),
                           ("bench-review", "codex", ""), ("arm", "local", "Read,Glob,Grep")):
    p, _spec, _keys = tp.resolve_kind(kind, route="launcher", transport=route, tools_csv=tools, candidates=CANDIDATES)
    row = tp.load_table()["kinds"][kind]
    check("%s on %s keeps the row's own frame" % (kind, route),
          (None, row.get("denyTools") or [], row["mcpServers"]),
          (p.get("mcpDelivery"), p["denyTools"], p["mcpServers"]))
    check("%s on %s gets no ToolSearch" % (kind, route), False, "ToolSearch" in p["builtins"])

# --- git instructions: the resolver owns the switch. A non-internal child with no Bash gets gitInstructions "off";
# an internal kind (an arm measures a tool frame) never does, whatever its built-ins. Every public row holds Bash,
# so a job that drops it with -Bash is the child with no shell.
for transport in (None, "anthropic", "codex", "local"):
    check("%r: a scout that drops its shell has its git instructions off" % (transport,), "off",
          resolve("scout", transport, "-Bash").get("gitInstructions"))
    check("%r: a scout holds a shell, so the field is absent" % (transport,), None,
          resolve("scout", transport).get("gitInstructions"))
    check("%r: an author holds a shell, so the field is absent" % (transport,), None,
          resolve("author", transport).get("gitInstructions"))
check("a gate holds a shell", None, resolve("gate", "anthropic").get("gitInstructions"))
for kind, route, tools in (("arm", "anthropic", "Read,Glob,Grep"), ("arm", "codex", "Read,Glob,Grep"),
                           ("bench-review", "anthropic", ""), ("bench-score", "anthropic", "")):
    p, _spec, _keys = tp.resolve_kind(kind, route="launcher", transport=route, tools_csv=tools, candidates=CANDIDATES)
    check("%s on %s: an internal kind keeps its frame, so no git switch" % (kind, route), None,
          p.get("gitInstructions"))

# --- no policy: the profile the table gave before
for transport in (None, "", "antigravity"):
    p = resolve("author", transport)
    check("transport %r: author is unchanged" % (transport,), (["Read", "Glob", "Grep", "Edit", "Write", "Bash"],
                                                                 ["semantic-search"], [], None),
          (p["builtins"], p["mcpServers"], p["denyTools"], p.get("mcpDelivery")))
check("an unregistered transport refuses rather than resolving the old profile", True,
      attempt(lambda: resolve("author", "nosuch")).startswith("error:"))

# --- the table: every policy names a known mode
check("every transport policy names a known mode", [],
      [r for r, pol in tp.load_table()["transportMcp"].items() if pol.get("mcp") not in (None, "defer")])

# --- the CLI the launchers call prints the same profile
out = subprocess.run([sys.executable, os.path.join(ROOT, ".claude", "tools", "tool_profiles.py"), "resolve-kind",
                      "--kind", "scout", "--transport", "anthropic", "--config-dir", CFG],
                     capture_output=True, text=True)
check("resolve-kind --transport exits 0", 0, out.returncode)
check("resolve-kind --transport prints the deferred profile", "deferred",
      (json.loads(out.stdout).get("mcpDelivery") if out.returncode == 0 else out.stderr))

if RAN == 0:
    print("FAIL no case ran")
    sys.exit(1)
print("\n%d cases, %s" % (RAN, "FAILED" if FAIL else "all ok"))
sys.exit(1 if FAIL else 0)
