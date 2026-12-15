#!/usr/bin/env python3
"""Every Antigravity-CLI-specific decision of the `antigravity` sidecar seat, so the launcher stays on the
shared seams and each decision is tested in process.

    agy_seat.py plan [--resolved <csv>] [--disallowed <csv>] [--profile <JSON>]
                                                                every agy fact one launch reads, as a fact block
    agy_seat.py run --stream <file> --result-grace <sec> [--servers <csv>] -- <agy argv>...
                                                                spawn agy, tee its stream, live-stop
    agy_seat.py parse --stream <file> --model <id> --rc <n> --root <dir> [--resolved <csv>]
                      [--disallowed <csv>] [--servers <csv>] [--add-dir <dir>]... [--schema <file>]
                                                                the result envelope, as one JSON line

agy's `--settings` deny rules reach only its file, command, URL and MCP tools (the GOVERNED families);
a browser, schedule, message or subagent tool runs whatever they say. `run` therefore stops the CLI
at the first step that starts an ungoverned tool, and `parse` audits every call afterward. `run`
spawns the installed binary unchanged and reads only its stdout; nothing here touches `~/.gemini`.
"""
import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
import _bounded_run  # noqa: E402
from json_schema_lite import validate  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agy_workspace import READ_ONLY_SERVERS  # noqa: E402

READ = ("view_file", "read_file", "list_dir", "find_by_name", "grep_search")
WRITE = ("write_to_file", "write_file", "edit_file", "replace_file_content", "multi_replace_file_content", "sed_file")
# manage_task kills, polls or feeds the background tasks a run_command started, so it is part of the shell.
COMMAND = ("run_command", "command_status", "send_command_input", "manage_task")
WEB = ("read_url_content", "search_web")
# update_steps edits agy's own step list and touches nothing else. Every other tool in agy's init list that no family
# names acts outside the run or waits on a person, so it stays a live stop.
BASE = ("finish", "wait", "wait_5_seconds", "update_steps")
MCP = ("call_mcp_tool", "list_resources", "read_resource")
GOVERNED = frozenset(READ + WRITE + COMMAND + WEB + BASE + MCP)


def agy_bin():
    """The installed Antigravity CLI: AGY_BIN (proofs plant a stub there), else agy's own install path."""
    return os.environ.get("AGY_BIN") or os.path.join(os.environ.get("LOCALAPPDATA", ""), "agy", "bin", "agy.exe")

# built-in -> (agy tool family, the settings rules that grant it). `read_file` and `write_file` are runtime
# names absent from `init.tools`; the stream emits them for reads and writes. agy gives its model no list,
# glob or grep tool, so search runs through the shell: Glob, Grep and LS grant `command(*)`. A read kind is
# held to reading by its rail, not by settings: no settings rule confines a shell.
SEARCH = (READ + COMMAND, ("read_file(*)", "command(*)"))
FAMILIES = {
    "Read": (READ, ("read_file(*)",)), "Glob": SEARCH, "Grep": SEARCH, "LS": SEARCH,
    "Write": (WRITE, ("write_file(*)",)), "Edit": (WRITE, ("write_file(*)",)),
    "MultiEdit": (WRITE, ("write_file(*)",)),
    "Bash": (COMMAND, ("command(*)",)),
    "WebFetch": (WEB, ("read_url(*)",)), "WebSearch": (WEB, ("read_url(*)",)),
}
FAMILY_RULES = ("read_file(*)", "write_file(*)", "command(*)", "read_url(*)")
ALWAYS_DENY = ("execute_url(*)",)
STOPPED_RC = 86
# agy wrote its terminal error step and then stayed alive past the launcher's result grace; `run` ended
# its tree. The launcher reports this as its own child-failure code 1, like any other non-0/1 child status.
ERRORED_RC = 87
# How long agy's stdout may stay open after agy itself exits. A process agy started inherits the pipe, so
# agy's exit alone does not close it and an EOF-only read would wait for that descendant's whole run.
PIPE_DRAIN_SEC = 2.0


def _builtins(csv):
    return [b.strip() for b in (csv or "").split(",") if b.strip()]


def granted(resolved, disallowed=()):
    """The resolved built-ins this seat maps, in order, less the disallowed ones. A built-in with no agy family
    (an MCP tool, TodoWrite, ToolSearch) is dropped: the run's settings deny everything they do not grant."""
    out = []
    for name in resolved:
        if name in FAMILIES and name not in disallowed and name not in out:
            out.append(name)
    return out


def granted_servers(profile_servers):
    """The workspace's read-only servers the kind's profile lists (guards/tool_profiles.json `mcpServers`)."""
    return [server for server in READ_ONLY_SERVERS if server in profile_servers]


def _mcp_servers(builtins, servers):
    """The servers a job may call: its granted servers, only for a kind that may read."""
    return list(servers) if "Read" in builtins else []


def settings(builtins, servers=READ_ONLY_SERVERS):
    """The run's settings: each granted family and each granted server allowed, every other family, URL
    execution and MCP denied, no access outside the workspace folders (the `-d` root and each `--add-dir`).
    Slash commands are off by the launcher's `--disable-slash-commands` flag, which is not a settings key."""
    allow = []
    for name in builtins:
        for rule in FAMILIES.get(name, (None, ()))[1]:
            if rule not in allow:
                allow.append(rule)
    allow += [f"mcp({server}/*)" for server in _mcp_servers(builtins, servers)]
    deny = [rule for rule in FAMILY_RULES if rule not in allow] + list(ALWAYS_DENY)
    if not any(rule.startswith("mcp(") for rule in allow):
        deny.append("mcp(*)")
    return {"permissions": {"allow": allow, "deny": deny},
            "allowNonWorkspaceAccess": False}


def allowed(builtins, servers=READ_ONLY_SERVERS):
    """The agy tool names a kind with `builtins` may complete: its families, the MCP tools when it holds a server,
    plus the always-on BASE."""
    names = list(BASE)
    for name in builtins:
        for tool in FAMILIES.get(name, ((), None))[0]:
            if tool not in names:
                names.append(tool)
    if _mcp_servers(builtins, servers):
        names += [tool for tool in MCP if tool not in names]
    return names


def seat_profile(profile):
    """The kind's profile with agy's drops recorded: a kind's own MCP registrations never reach agy, so the
    record names what was dropped (`toolProfile.seatDropped`) and the profile itself lists no server."""
    out = dict(profile)
    out["seatDropped"] = {"mcpServers": out.get("mcpServers") or [], "tools": []}
    out["mcpServers"] = []
    out["mcpRegistrations"] = {}
    return out


def plan(bin_path, resolved=None, disallowed="", profile=None):
    """Every agy fact one launch reads, as a `NAME=value` block a launcher sources: the binary, the servers
    the kind may call, the run's settings and the record's tool profile. `--check` parses no kind, so it
    passes neither and reads the binary alone. The allowed tool names are not a fact: `parse` computes
    them from the same `resolved` list, so one map answers both the run's live stop and its audit."""
    servers = granted_servers((profile or {}).get("mcpServers") or [])
    facts = {"SC_BIN": bin_path}
    if resolved is not None:
        facts["AG_SETTINGS_JSON"] = json.dumps(
            settings(granted(_builtins(resolved), _builtins(disallowed)), servers))
    if profile is not None:
        facts["AG_SERVERS"] = ",".join(servers)
        facts["SC_TOOL_PROFILE"] = json.dumps(seat_profile(profile))
    return facts


def _step_update(event):
    step = event.get("step_update") if isinstance(event, dict) else None
    return step if isinstance(step, dict) else None


def _step(event):
    step = _step_update(event)
    return step if step and step.get("step_type") == "tool" else None


def _is_error_step(step):
    """agy's own report that the agent ended without an answer. Captured runs (2026-11-28) write it after
    the last work step; the result row follows only when the CLI reaches its own exit, and a CLI that
    stays silent after it never emits the EOF a reader waits for."""
    return isinstance(step, dict) and step.get("step_type") == "error_message" and step.get("state") == "DONE"


def terminal_error(line):
    """`_is_error_step` for one raw stream line, as `run` reads lines while they arrive."""
    try:
        return _is_error_step(_step_update(json.loads(line)))
    except ValueError:
        return False


def mcp_call(tool, servers=READ_ONLY_SERVERS):
    """(`call_mcp_tool`, server) for a tool agy names `mcp_<server>_<tool>`, else (tool, None). The server is read
    against the named servers, longest first, since a server name can hold `_` or `-`; an unknown server keeps the
    whole name, which is no governed tool, so it stops."""
    if isinstance(tool, str) and tool.startswith("mcp_"):
        for server in sorted(set(servers) | set(READ_ONLY_SERVERS), key=len, reverse=True):
            if tool.startswith("mcp_%s_" % server):
                return "call_mcp_tool", server
    return tool, None


def ungoverned_start(line, servers=READ_ONLY_SERVERS):
    """The tool name when a stream line starts a tool no settings rule reaches, or an MCP tool naming a server
    outside the job's `servers` (as `<tool> <server>`), else None. A tool call with no server named is a stop too;
    a resource listing with none lists every server and reads nothing. The server list binds here, at the start,
    whatever agy's own default is for a server its allow rules do not name."""
    try:
        step = _step(json.loads(line))
    except ValueError:
        return None
    if not step or step.get("state") != "ACTIVE":
        return None
    name, named_server = mcp_call(step.get("tool_name"), servers)
    if name not in GOVERNED:
        return name or "?"
    if name in MCP:
        server = named_server or ((step.get("tool_info") or {}).get("parameters") or {}).get("ServerName")
        if server is None and name == "list_resources":
            return None
        if server not in servers:
            return f"{name} {server or '(no server)'}"
    return None


def _kill_tree(proc):
    if os.name == "nt":
        _bounded_run.end_tree(proc.pid)
    proc.kill()


def _stamped(raw):
    try:
        row = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(row, dict):
        return raw
    row["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".%03dZ" % (int(time.time() * 1000) % 1000)
    return (json.dumps(row) + "\n").encode("utf-8")


def run(stream_path, argv, stdin=None, servers=READ_ONLY_SERVERS, result_grace=None):
    """Spawn `argv` (the agy binary and its flags), pass stdin through, write each stdout line to
    `stream_path`, and end the run at the first of: an ungoverned tool start (returns its name), agy's
    terminal error step followed by `result_grace` seconds without a line (ERRORED_RC), or agy's own
    exit. Returns (rc, stopped tool).

    The read runs in a thread so the loop can end on the process's exit and on the terminal error step,
    not only on EOF: a process agy started inherits its stdout, so agy's own exit does not close the
    pipe, and a CLI that writes its error step and then goes quiet writes no EOF at all. Reading on the
    pipe alone waited 88 minutes on the captured 2026-11-28 run and wrote no record.
    `result_grace` is the launcher's shared result grace (sidecar_common.sh SC_RESULT_GRACE_SEC): the
    time agy's own result row still has to land after the error step. None leaves the error step to
    agy's own exit. agy's rows carry no time, so each JSON row is written with a `timestamp` for the
    watcher's progress reading."""
    proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE)
    stopped = None
    errored = False
    rows = queue.Queue()

    def pump():
        try:
            for raw in proc.stdout:
                rows.put(raw)
        finally:
            rows.put(None)

    threading.Thread(target=pump, daemon=True).start()
    error_until = None   # set by the terminal error step; agy's own result row still gets this long to land
    drain_until = None   # set at agy's exit: a process it started may hold the pipe open
    with open(stream_path, "wb") as out:
        while True:
            try:
                raw = rows.get(timeout=0.25)
            except queue.Empty:
                now = time.monotonic()
                if error_until is not None and now >= error_until:
                    errored = True
                    _kill_tree(proc)
                    break
                if drain_until is None and proc.poll() is not None:
                    drain_until = now + PIPE_DRAIN_SEC
                if drain_until is not None and now >= drain_until:
                    break
                continue
            if raw is None:
                break
            out.write(_stamped(raw))
            out.flush()
            line = raw.decode("utf-8", "replace")
            stopped = ungoverned_start(line, servers)
            if stopped:
                _kill_tree(proc)
                break
            if result_grace is not None:
                # The bound is SILENCE after the error step, not the step alone: a line that follows
                # proves agy is still reporting, and its result row must get to land.
                if error_until is not None or terminal_error(line):
                    error_until = time.monotonic() + float(result_grace)
    try:
        rc = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        rc = ERRORED_RC
    if stopped:
        return STOPPED_RC, stopped
    if errored:
        return ERRORED_RC, None
    return rc, None


def _norm(path):
    return os.path.normcase(os.path.realpath(path))


def _inside(path, roots):
    """True when `path` lies under a root and not inside a nested worktree under it."""
    target = _norm(path)
    for root in roots:
        base = _norm(root)
        if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
            nested = os.path.join(base, ".claude", "worktrees") + os.sep
            if not target.startswith(nested):
                return True
    return False


def _own_spill(path, conversation):
    """True when `path` lies in this run's own `brain/<conversation>/.system_generated` dir, where agy spills a
    large tool output and reads it back. Another conversation's spill stays outside."""
    parts = [p.lower() for p in os.path.normpath(path).split(os.sep)]
    conv = (conversation or "").lower()
    return bool(conv) and any(parts[i:i + 3] == ["brain", conv, ".system_generated"] for i in range(len(parts) - 2))


def _paths(parameters):
    out = []
    for key, value in (parameters or {}).items():
        if isinstance(value, str) and "path" in key.lower() and value:
            out.append(value)
    return out


def _events(text):
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _served(init_model, model):
    """The passed `--model` when agy echoed it, with or without an `-<effort>` suffix, else agy's own id."""
    if not init_model or init_model == model or (model and init_model.startswith(model + "-")):
        return model or init_model
    return init_model


def parse(text, model, rc, allowed_names, roots, schema=None):
    events = _events(text)
    init = next((e.get("init") for e in events if e.get("event") == "init"), None) or {}
    conversation = next((e.get("conversation_id") for e in events if e.get("event") == "init"), None)
    result_event = next((e.get("result") for e in reversed(events) if e.get("event") == "result"), None)
    result = result_event or {}
    errored = any(_is_error_step(_step_update(e)) for e in events)
    steps = {}
    for event in events:
        step = _step(event)
        if step:
            steps[step.get("step_index")] = step
    granted = set(allowed_names)
    outside = []
    for step in steps.values():
        tool = mcp_call(step.get("tool_name"))[0]
        state = step.get("state")
        if tool not in GOVERNED:
            outside.append({"tool": tool, "state": state, "why": "ungoverned tool"})
            continue
        if state != "DONE":
            continue
        if tool not in granted:
            outside.append({"tool": tool, "state": state, "why": "not granted to this kind"})
        for path in _paths((step.get("tool_info") or {}).get("parameters")):
            if not _inside(path, roots) and not (tool in READ and _own_spill(path, conversation)):
                outside.append({"tool": tool, "state": state, "why": "outside the root", "path": path})
    answer = (result.get("response") or "").strip()
    status = result.get("status")
    failed = status != "SUCCESS" or rc != 0 or not answer or bool(outside)
    structured = None
    if schema is not None and not failed:
        try:
            fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", answer, re.S)
            structured = json.loads(fenced.group(1) if fenced else answer)
            validate(structured, schema)
        except ValueError as exc:
            failed, structured = True, None
            answer = f"Schema validation failed: {exc}\n{answer}"
    usage = result.get("usage") or {}
    served = _served(init.get("model"), model)
    model_usage = {served: {"canonicalModel": served,
                            "inputTokens": int(usage.get("input_tokens") or 0),
                            "cacheReadInputTokens": int(usage.get("cache_read_tokens") or 0),
                            "outputTokens": int(usage.get("output_tokens") or 0)
                            + int(usage.get("thinking_tokens") or 0)}} if result else {}
    if not answer:
        error = str(result.get("error") or "").strip()
        # The provider's own words are the only evidence of why the run ended; a bare "no answer"
        # drops the reason and any reset time it named.
        if error:
            answer = f"agy error (status {status}, exit {rc}): {error}"
        elif errored:
            answer = "agy wrote its terminal error step and produced no result; the launcher ended the run."
        else:
            answer = f"agy returned no answer (status {status}, exit {rc})"
    envelope = {"type": "result", "subtype": "error" if failed else "success", "is_error": failed,
                "result": answer, "structured_output": structured, "modelUsage": model_usage,
                "outsideProfile": outside, "agyStatus": status}
    # The record's stopReason reads this first: a run agy ended with no result names the end the stream
    # carries instead of reading like a generic "no answer".
    if errored and not result_event:
        envelope["stop_reason"] = "terminal-error-step"
    return envelope


def main(argv=None):
    ap = argparse.ArgumentParser(prog="agy_seat.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan")
    pl.add_argument("--resolved")
    pl.add_argument("--disallowed", default="")
    pl.add_argument("--profile")
    r = sub.add_parser("run")
    r.add_argument("--stream", required=True)
    # Required: the launcher always passes the shared SC_RESULT_GRACE_SEC, and a launch that forgot it
    # would wait out agy's silence the way the 2026-11-28 run did.
    r.add_argument("--result-grace", type=float, required=True)
    r.add_argument("--servers", default=",".join(READ_ONLY_SERVERS))
    r.add_argument("agy", nargs=argparse.REMAINDER)
    p = sub.add_parser("parse")
    p.add_argument("--stream", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--rc", type=int, required=True)
    p.add_argument("--resolved", default=None)
    p.add_argument("--disallowed", default="")
    p.add_argument("--servers", default=",".join(READ_ONLY_SERVERS))
    p.add_argument("--root", required=True)
    p.add_argument("--add-dir", action="append", default=[])
    p.add_argument("--schema")
    args = ap.parse_args(argv)
    if args.cmd == "plan":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from model_registry import print_launch_facts  # one writer for the block a launcher sources
        profile = json.loads(args.profile) if args.profile else None
        print_launch_facts(plan(agy_bin(), resolved=args.resolved,
                                disallowed=args.disallowed, profile=profile))
    elif args.cmd == "run":
        cmd = args.agy[1:] if args.agy[:1] == ["--"] else args.agy
        if not cmd:
            ap.error("run needs the agy argv after --")
        rc, stopped = run(args.stream, cmd, servers=_builtins(args.servers),
                          result_grace=args.result_grace)
        if stopped:
            print(f"[sidecar] agy started `{stopped}`, a tool no settings rule reaches; stopped the run.",
                  file=sys.stderr)
        elif rc == ERRORED_RC:
            print("[sidecar] agy wrote its terminal error step and then stayed silent; ended the run.",
                  file=sys.stderr)
        return rc
    else:
        with open(args.stream, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        schema = None
        if args.schema:
            with open(args.schema, encoding="utf-8") as fh:
                schema = json.load(fh)
        granted_names = allowed(granted(_builtins(args.resolved), _builtins(args.disallowed)),
                                _builtins(args.servers))
        envelope = parse(text, args.model, args.rc, granted_names, [args.root] + args.add_dir, schema)
        sys.stdout.buffer.write((json.dumps(envelope, ensure_ascii=False) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
