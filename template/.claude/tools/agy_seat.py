#!/usr/bin/env python3
"""The `agy` client adapter of tools/job_runner.py (route field `client: "agy"`): every Antigravity-CLI decision,
each callable in a test.

agy runs unchanged and headless on the owner's Google login, one fresh conversation per job (`-r` is refused, which
bounds quota use). Only the runner goes on with a conversation, its own job's after the provider broke it off
(`Agy.resumable`): a new run would pay for every turn again. Nothing here reads, copies or forwards anything under ~/.gemini or calls a Google endpoint: agy
holds its own login.

agy's `--settings` deny rules reach only its file, command, URL and MCP tools (the GOVERNED families); a browser,
schedule, message or subagent tool runs whatever they say. `follow` therefore stops the CLI at the first step that
starts an ungoverned tool, and `parse` audits every call afterward. A run root that is a checkout of this project
gets its `.agents/` workspace (tools/agy_workspace.py): agy then loads the CLAUDE layers as rules, finds the skills,
runs the tool, SessionStart and Stop hooks through hooks/agy_hook_bridge.py and serves a read kind the read-only MCP
servers. agy has no system-prompt flag, so the repository root, the autonomy rail, the kind's guards and the -C files
ride stdin ahead of the brief.
"""
import contextlib
import fnmatch
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "lib"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
import _bounded_run  # noqa: E402
from json_schema_lite import check_schema, validate  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agy_workspace  # noqa: E402
from agy_workspace import READ_ONLY_SERVERS  # noqa: E402

HARNESS = Path(__file__).resolve().parents[1]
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
# agy wrote its terminal error step and then stayed alive past the result grace; `follow` ended its tree.
ERRORED_RC = 87
# What a resumed conversation is told. It holds the brief and every turn since.
GO_ON = ("The provider broke off your last turn. Go on from where you stopped: what you wrote to files is still there, so "
         "check the last one before you write it again. Then end with the full answer your brief asks for.\n")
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


def granted_servers(profile_servers, builtins=()):
    """The workspace's read-only servers a job may call: those its kind's profile lists (guards/tool_profiles.json
    `mcpServers`), and `git` for a kind with a shell. The workspace shows both servers to every seat, so an ungranted
    one stops the run at the first call, and a shell reads git anyway."""
    shell = "Bash" in builtins
    return [server for server in READ_ONLY_SERVERS if server in profile_servers or (shell and server == "git")]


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


def _call(row):
    """The harness's own `{name, input, output}` for a finished tool step, else None: the hook bridge's table maps it,
    so a reader of the stream is credited with the call the seat's hooks judged."""
    step = _step(row)
    if not step or step.get("state") != "DONE":
        return None
    import agy_hook_bridge  # the hooks directory is on the path from this module's head
    info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
    mapped = agy_hook_bridge.TOOLS.get(str(step.get("tool_name") or info.get("name") or ""))
    if not mapped or not isinstance(info.get("parameters"), dict):
        return None
    try:
        given = mapped[1](info["parameters"])
    except (TypeError, ValueError):
        return None
    output = info.get("output")
    return {"name": mapped[0], "input": given, "output": output if isinstance(output, str) else ""}


def _stream_line(raw):
    """One line of agy's output as the seat's stream holds it: stamped, and carrying the call a finished tool step
    stands for."""
    try:
        row = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(row, dict):
        return raw
    row["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".%03dZ" % (int(time.time() * 1000) % 1000)
    call = _call(row)
    if call:
        row["call"] = call
    return (json.dumps(row) + "\n").encode("utf-8")


def _fault(line):
    """The payload of the CLI's stderr `AGY_ERROR: {...}` line (the provider's status and code), else None."""
    head, found, body = line.partition("AGY_ERROR:")
    if not found or head.strip():
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _answered(line):
    """True for the result row of a run that succeeded."""
    try:
        row = json.loads(line)
        return row.get("event") == "result" and row["result"].get("status") == "SUCCESS"
    except (ValueError, AttributeError, KeyError, TypeError):
        return False


def _pass_through(raw):
    """One stderr line of agy's, written on to the job's own log."""
    sys.stderr.flush()
    sink = getattr(sys.stderr, "buffer", None)
    if sink is None:
        sys.stderr.write(raw.decode("utf-8", "replace"))
        return
    sink.write(raw)
    sink.flush()


def follow(proc, stream_path, servers=READ_ONLY_SERVERS, result_grace=None):
    """Write each stdout line of the started agy to `stream_path` and end the run at the first of: an ungoverned tool
    start, agy's terminal error step followed by `result_grace` seconds without a line, or agy's own exit. Returns
    (the stopped tool or None, True when the error step ended it).

    The read runs in a thread so the loop can end on the process's exit and on the terminal error step, not only on
    EOF: a process agy started inherits its stdout, so agy's own exit does not close the pipe, and a CLI that writes
    its error step and then goes quiet writes no EOF at all. Reading on the pipe alone waited 88 minutes on the
    captured 2026-11-28 run and wrote no record. `result_grace` is the time agy's own result row still has to land
    after the error step; None leaves the error step to agy's own exit. agy's rows carry no time, so each JSON row is
    written with a `timestamp` for the watcher's progress reading, and a finished tool step with its `call`
    (`_stream_line`).

    A piped stderr is passed on to this process's own, and the provider's fault it names (`_fault`) ends the stream as
    an `agy_error` row when no result succeeded: the status and code reach the stream's readers no other way."""
    rows = queue.Queue()

    def pump(pipe, is_err):
        try:
            for raw in pipe:
                rows.put((is_err, raw))
        finally:
            rows.put((is_err, None))

    pipes = [(proc.stdout, False)]
    if getattr(proc, "stderr", None) is not None:
        pipes.append((proc.stderr, True))
    for pipe, is_err in pipes:
        threading.Thread(target=pump, args=(pipe, is_err), daemon=True).start()
    open_pipes, fault, answered = len(pipes), None, False
    stopped, errored = None, False
    error_until = None   # set by the terminal error step; agy's own result row still gets this long to land
    drain_until = None   # set at agy's exit: a process it started may hold the pipe open
    with open(stream_path, "ab") as out:
        while True:
            try:
                is_err, raw = rows.get(timeout=0.25)
            except queue.Empty:
                now = time.monotonic()
                if error_until is not None and now >= error_until:
                    _kill_tree(proc)
                    errored = True
                    break
                if drain_until is None and proc.poll() is not None:
                    drain_until = now + PIPE_DRAIN_SEC
                if drain_until is not None and now >= drain_until:
                    break
                continue
            if raw is None:
                open_pipes -= 1
                if open_pipes:
                    continue
                break
            if is_err:
                _pass_through(raw)
                fault = _fault(raw.decode("utf-8", "replace")) or fault
                continue
            out.write(_stream_line(raw))
            out.flush()
            line = raw.decode("utf-8", "replace")
            answered = answered or _answered(line)
            stopped = ungoverned_start(line, servers)
            if stopped:
                _kill_tree(proc)
                break
            # The bound is SILENCE after the error step, not the step alone: a line that follows proves agy is still
            # reporting, and its result row must get to land.
            if result_grace is not None and (error_until is not None or terminal_error(line)):
                error_until = time.monotonic() + float(result_grace)
        if fault and not answered:
            out.write(_stream_line(json.dumps({"event": "agy_error", "error": fault}).encode("utf-8")))
    return stopped, errored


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


def _own(path, conversation, folder):
    """True when `path` lies in `folder` of this run's own `brain/<conversation>` dir: `.system_generated`, where agy
    spills a large tool output and reads it back, or `scratch`, where agy tells its model to keep helper scripts.
    Another conversation's dir stays outside."""
    parts = [p.lower() for p in os.path.normpath(path).split(os.sep)]
    conv = (conversation or "").lower()
    return bool(conv) and any(parts[i:i + 3] == ["brain", conv, folder] for i in range(len(parts) - 2))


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


def bench_inputs(env):
    """The staged files a bench cell's prompt names (BENCH_ARM_INPUT_FILES, `|`-joined), else None outside a bench
    arm. A cell must not read its neighbours' answers, which sit beside these files: each file is readable and its
    folder is not. No other job's reads are confined."""
    if not env.get("BENCH_ARM"):
        return None
    return [f for f in env.get("BENCH_ARM_INPUT_FILES", "").split("|") if f]


def declared_writes(env):
    """The paths this job's jobs-file entry declares it writes (`SC_JOB_WRITES`, set by the fan-out): files, folders
    or globs. A bench cell writes in its root alone."""
    return [] if env.get("BENCH_ARM") else json.loads(env.get("SC_JOB_WRITES") or "[]")


def _declared(path, writes, base):
    """True when `path` is a declared write, lies in a declared folder or matches a declared glob; a relative
    declaration starts at `base`."""
    named = [os.path.join(base, w) for w in writes]
    return _inside(path, [w for w in named if "*" not in w]) or any(
        fnmatch.fnmatch(_norm(path), os.path.normcase(os.path.normpath(w))) for w in named if "*" in w)


def _last_copy(answer):
    """(text, value) of the last JSON document of `answer`: agy can print a turn's answer twice, one under the other.
    Anything beside whole documents is an error, as it is to json.loads."""
    at, value = len(answer) - len(answer.lstrip()), None
    while True:
        value, end = json.JSONDecoder().raw_decode(answer, at)
        rest = len(answer) - len(answer[end:].lstrip())
        if rest == len(answer):
            return answer[at:end], value
        at = rest


def parse(text, model, rc, allowed_names, roots, schema=None, cell_files=None, writes=()):
    """The result envelope of one agy stream. A write outside `roots` fails the run unless `writes` holds it:
    the paths the job declared and the report file the launcher's prompt named. A read outside them fails only a
    bench cell (`cell_files` is a list, `bench_inputs`)."""
    readable = {_norm(f) for f in cell_files or ()}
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
        for named in _paths((step.get("tool_info") or {}).get("parameters")):
            path = os.path.join(roots[0], named)  # agy runs in its first root, and this process elsewhere
            if _inside(path, roots) or _own(path, conversation, "scratch") or _declared(path, writes, roots[0]):
                continue
            if tool not in READ or not (cell_files is None or _own(path, conversation, ".system_generated")
                                        or _norm(path) in readable):
                outside.append({"tool": tool, "state": state, "why": "outside the root", "path": named})
    answer = (result.get("response") or "").strip()
    status = result.get("status")
    failed = status != "SUCCESS" or rc != 0 or not answer or bool(outside)
    structured = None
    if schema is not None and not failed:
        try:
            fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", answer, re.S)
            answer = fenced.group(1) if fenced else answer
            answer, structured = _last_copy(answer)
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


def broken_off(text, envelope):
    """The conversation of a run that ended on agy's error step with no result, else None. A fault the provider named
    is a refusal a resume repeats, and a run that left its profile must not go on."""
    events = _events(text)
    if (envelope.get("stop_reason") != "terminal-error-step" or envelope["outsideProfile"]
            or any(e.get("event") == "agy_error" for e in events)):
        return None
    return next((e.get("conversation_id") for e in events if e.get("event") == "init"), None)


def claude_chain(workdir, own=True):
    """The CLAUDE layers a root without an `.agents` workspace gets on stdin: the run root's CLAUDE.md (its `.claude/`
    first, else the harness's own when `own`) and each existing `@` import, up to 4 hops, fences and cycles
    skipped."""
    near = (os.path.join(workdir, ".claude"), workdir)
    base = next((b for b in near if os.path.isfile(os.path.join(b, "CLAUDE.md"))), str(HARNESS) if own else "")
    if not base:
        return []
    found, seen = [], set()

    def walk(path, depth):
        key = os.path.normcase(os.path.abspath(path))
        if key in seen or not os.path.isfile(path):
            return
        seen.add(key)
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
            text = fh.read()
        found.append(text)
        if depth >= 4:
            return
        fence = ""
        for line in text.split("\n"):
            line = line.rstrip("\r")
            marker = line.lstrip()[:3]
            if marker in ("```", "~~~"):
                fence = marker if not fence else "" if fence == marker else fence
                continue
            if fence or not line.startswith("@"):
                continue
            target = line[1:].rstrip()
            if not target or target[0].isspace():
                continue
            target = os.path.expanduser(target.replace("\\ ", " "))
            walk(os.path.join(os.path.dirname(os.path.abspath(path)), target), depth + 1)

    walk(os.path.join(base, "CLAUDE.md"), 0)
    return found


def workspace(root):
    """True when the run root now holds the `.agents` workspace: a checkout of this project. Any other root (a bench
    cell) gets nothing and no project hook."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        agy_workspace.main(["write", "--root", root])
    return said.getvalue().startswith("wrote")


def stdin_text(root, appended, hookless_chain, schema, prompt):
    """What agy reads on stdin; a Claude child gets `appended` as its system-prompt file."""
    parts = ["Repository root: %s\n\n" % root, appended, "\n"]
    parts += [text + "\n" for text in hookless_chain]
    if schema:
        parts.append("Return ONLY one JSON object that matches the schema given to the CLI: no markdown fence, no "
                     "prose.\n\n")
    parts.append(prompt + "\n")
    return "".join(parts)


class Agy:
    """The runner's `agy` client (tools/job_call.py `Claude` states the interface)."""

    KINDS = ("scout", "lens", "reviewer", "author", "judge", "gate", "arm")  # `lens` reaches the retired-kind answer
    VALUE_FLAGS = ("-m", "-e", "-t", "-l", "-d", "-f", "-R", "-P", "-G", "-S", "-D", "-C", "-x", "-T", "-B", "-Q",
                   "-Y", "-a", "-Z")
    SWITCHES = ("-X", "-A", "-U", "-W")
    CHECK_FLAGS = (("-m",), ("-A", "-U", "-W"))

    def refuse_flags(self, argv, check=False):
        values, switches = self.CHECK_FLAGS if check else (self.VALUE_FLAGS, self.SWITCHES)
        takes = False
        for token in argv:
            if takes:
                takes = False
            elif token == "-r" and not check:
                raise _refused(2, "-r refused: the antigravity seat runs one fresh conversation per job")
            elif token == "--":
                return
            elif token in values:
                takes = True
            elif token.startswith("-") and len(token) > 1 and token not in switches:
                raise _refused(2, "flag %s refused: the antigravity seat does not serve it" % token)
        if takes:
            raise _refused(2, "missing flag value")

    def check_kind(self, job):
        if job.kind not in self.KINDS:
            raise _refused(2, "-G %s refused: the antigravity seat serves scout, reviewer, author, judge, gate and arm "
                              "only" % job.kind)
        if job.kind == "reviewer" and not job.schema:
            raise _refused(2, "-G reviewer requires -S <schema>")
        if not os.path.isdir(job.workdir):
            raise _refused(2, "-d directory missing: %s" % job.workdir)
        if not job.schema:
            return
        if not os.path.isfile(job.schema):
            raise _refused(2, "-S schema missing: %s" % job.schema)
        try:
            with open(job.schema, encoding="utf-8") as fh:
                check_schema(json.load(fh))
        except (ValueError, OSError) as exc:
            raise _refused(2, "-S schema refused: %s" % exc) from None

    def find(self, job):
        found = agy_bin()
        if not os.path.isfile(found):
            raise _refused(4, "agy CLI missing")
        return [found]

    def load_credential(self, job, check=False):
        job.credential_source = "agy's own login"

    def prove(self, job, check=False):
        """`agy models` proves the login and the row's id with no model request. The verdict keys on the exit code and
        the listing, never on message text."""
        model = job.facts["SC_UPSTREAM"]
        done = subprocess.run([*job.program, "models"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT)
        said = done.stdout.decode("utf-8", "replace")
        if done.returncode == 0 and model in said:
            return
        why = ("agy not signed in; run agy once in a terminal"
               if done.returncode or not re.search(r"[a-z0-9]+(-[a-z0-9.]+)+", said) else "agy lists no %s" % model)
        raise _refused(3, "UNAVAILABLE (%s)" % why if check else
                       "[sidecar] REFUSING %s (%s): %s" % (job.alias, job.model, why))

    def ok_line(self, job, probed):
        return "OK (model=%s cli=agy; no model request)" % job.facts["SC_UPSTREAM"]

    def shape(self, job):
        """What the call reads beyond the flags: agy's settings and the record's tool profile."""
        profile = job.profile
        job.agy_builtins = granted(profile["builtins"], _builtins(job.disallowed))
        job.agy_servers = granted_servers(profile.get("mcpServers") or [], () if job.sealed else job.agy_builtins)
        job.agy_settings = settings(job.agy_builtins, job.agy_servers)
        job.profile = seat_profile(profile)
        job.max_output, job.settings, job.run_cwd = "", "", os.path.abspath(job.workdir)
        job.window = str(job.facts.get("SC_CONTEXT_TOKENS") or "")

    def declared_window(self, job):
        return job.window

    def prepare(self, job):
        """The run root's workspace, the settings file and the stdin prompt, once the job has room to start."""
        import job_call
        try:
            hookless = not workspace(job.run_cwd)
        except Exception as exc:
            raise _refused(2, "[sidecar] could not write the run root's .agents workspace (%s)" % exc) from None
        appended = job_call.appended_text(job, hookless=hookless)
        job.append_chars = len(appended)
        chain = claude_chain(job.run_cwd, own=not job.sealed) if hookless and job.disclosure == "full" else []
        job.stdin = stdin_text(job.run_cwd, appended, chain, job.schema, job.prompt)
        job.settings_file = job_call.scratch_file(job, json.dumps(job.agy_settings) + "\n")

    def stdin(self, job):
        return job.stdin.encode("utf-8", "surrogateescape")

    def call(self, job, resume=""):
        import job_call
        env = job_call._shared_env(job, os.environ)
        env.pop("CLAUDE_CODE_ENTRYPOINT", None)  # the client is not Claude: its bridged hooks read the transport alone
        env["PWD"] = job.run_cwd.replace("\\", "/")
        argv = [*job.program, "--output-format", "stream-json", "--model", job.facts["SC_UPSTREAM"], "--settings",
                job.settings_file, "--disable-slash-commands"]
        if resume:
            argv += ["--conversation", resume]
            job.stdin = GO_ON
        argv += ["--effort", job.effort] if job.effort not in ("", "none") else []
        argv += ["--json-schema", os.path.abspath(job.schema)] if job.schema else []
        argv += ["--print-timeout", job.timeout + "s"] if job.timeout else []
        for folder in job.add_dirs:
            argv += ["--add-dir", os.path.abspath(folder)]
        return env, argv

    def watched(self, job):
        return True  # agy always writes a JSON event stream, whatever -o says

    def bound(self, job):
        return None  # agy ends itself at --print-timeout

    def stdout(self, out):
        return subprocess.PIPE

    def stderr(self):
        return subprocess.PIPE  # the follower reads the provider's fault from it and passes each line on

    def follow(self, job, proc, path):
        grace = int(os.environ.get("SIDECAR_RESULT_GRACE_SEC") or 30)
        return Follower(proc, path, job.agy_servers, grace or None)

    def result(self, job, code, text):
        """(exit code, output): the result envelope, which also ends the progress stream. On a usage limit the
        runner's own limit line ends the stream instead."""
        schema = None
        if job.schema:
            with open(job.schema, encoding="utf-8") as fh:
                schema = json.load(fh)
        envelope = parse(text, job.facts["SC_UPSTREAM"], code, allowed(job.agy_builtins, job.agy_servers),
                         [job.run_cwd] + [os.path.abspath(d) for d in job.add_dirs], schema, bench_inputs(os.environ),
                         declared_writes(os.environ) + ([job.report] if job.report else []))
        job.agy_broken = broken_off(text, envelope)
        output = json.dumps(envelope, ensure_ascii=False)
        if code == 0 and envelope["is_error"]:
            code = 1
        if job.progress and not job.limited:
            with open(job.progress, "ab") as fh:
                fh.write(output.encode("utf-8", "surrogateescape") + b"\n")
        return code, output

    def resumable(self, job):
        return (job.agy_broken, "broken-off") if job.agy_broken else (None, None)

    def refusal_output(self, code):
        """A foreground launch that stopped before agy still leaves a result in <record>.out."""
        return json.dumps({"type": "result", "result": "Launcher stopped before an agy result (exit %d); see stderr."
                                                       % code, "structured_output": None, "is_error": True})

    def login_help(self, job, unauthorized):
        return "[sidecar] agy not signed in on plan %s; run agy once in a terminal." % job.plan


class Follower(threading.Thread):
    """`follow` beside the runner's watch loop. `failed` after `join`: agy was stopped, so its exit says nothing."""

    def __init__(self, proc, path, servers, grace):
        super().__init__(daemon=True)
        self.proc, self.path, self.servers, self.grace = proc, path, servers, grace
        self.failed = False
        self.start()

    def run(self):
        stopped, errored = follow(self.proc, self.path, self.servers, self.grace)
        self.failed = bool(stopped) or errored
        if stopped:
            print("[sidecar] agy started `%s`, a tool no settings rule reaches; stopped the run." % stopped,
                  file=sys.stderr, flush=True)
        elif errored:
            print("[sidecar] agy wrote its terminal error step and then stayed silent; ended the run.",
                  file=sys.stderr, flush=True)


def _refused(code, *lines):
    from job_call import Refused  # job_call imports the registry; agy_quota_probe reads only agy_bin
    return Refused(code, *lines)
