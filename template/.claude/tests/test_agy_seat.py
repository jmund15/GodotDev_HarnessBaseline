#!/usr/bin/env python3
"""Proof for `tools/agy_seat.py`: the antigravity seat's settings, granted tool names, live stop and
result envelope.

Fixtures under `tests/fixtures/agy/` are cut from live `agy` 1.5.14 runs (2026-11-21): `base.jsonl` a
one-turn answer, `stream.jsonl` a run whose write and command were denied and whose read succeeded,
`deny_probe.jsonl` a run that started `schedule` and then idled. Planted cases reuse those captured
shapes. The `run` cases spawn a stub process because stopping a live process tree is what they decide.

    python3 .claude/tests/test_agy_seat.py
"""
import copy
import importlib.util
import subprocess
import json
import os
import re
import sys
from pathlib import PureWindowsPath
import tempfile
import textwrap
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import sidecar_resume_check as resume_check  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "agy")
TOOL = os.path.join(HERE, "..", "tools", "agy_seat.py")
TMP = tempfile.mkdtemp(prefix="agy_seat_")
CAPTURE_HOME = r"C:\Users\alice"
FIXTURE_HOME = os.path.join(TMP, "home")
MAIN = os.path.join(FIXTURE_HOME, "Work", "project")
ROOT = os.path.join(MAIN, ".claude", "scratch", "agy_probe")
SCOUT = ["Read", "Glob", "Grep"]

from types import SimpleNamespace  # noqa: E402

CASES = []


def case(fn):
    CASES.append((fn.__name__.replace("_", " "), fn))
    return fn


def load():
    spec = importlib.util.spec_from_file_location("agy_seat", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def text(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        capture = fh.read()
    escaped_home = json.dumps(CAPTURE_HOME)[1:-1]
    path_pattern = re.escape(escaped_home) + r'(?:\\\\[^"\\\\]+)*'

    def local_path(match):
        original = PureWindowsPath(json.loads('"' + match[0] + '"'))
        parts = original.relative_to(CAPTURE_HOME).parts
        return json.dumps(os.path.join(FIXTURE_HOME, *parts))[1:-1]

    return re.sub(path_pattern, local_path, capture)


def lines(name):
    return [json.loads(line) for line in text(name).splitlines() if line.strip()]


def joined(events):
    return "\n".join(json.dumps(e) for e in events) + "\n"


def with_tool(tool, path=None, state="DONE"):
    """`stream.jsonl` with its successful read replaced by one `tool` call ending in `state`."""
    events = lines("stream.jsonl")
    for event in events:
        step = event.get("step_update") or {}
        if step.get("tool_name") == "read_file":
            step["tool_name"] = step["tool_info"]["name"] = tool
            if path:
                step["tool_info"]["parameters"] = {"Path": path}
            if step["state"] == "DONE":
                step["state"] = state
    return joined(events)


def parse(seat, stream, builtins=SCOUT, rc=0, roots=(ROOT,), schema=None, model="gemini-3.8-flash", cell=None):
    return seat.parse(stream, model, rc, seat.allowed(builtins), list(roots), schema, cell)


def shaped(seat, resolved="Read,Glob,Bash,WebFetch", disallowed="WebFetch", sealed=False):
    """The job `Agy.shape` leaves for the call and the parse."""
    job = SimpleNamespace(profile=dict(PROFILE, builtins=resolved.split(",")), disallowed=disallowed,
                          workdir=ROOT, facts={}, sealed=sealed)
    seat.Agy().shape(job)
    return job


@case
def granted_keeps_mapped_builtins_less_the_disallowed():
    got = load().granted(["Read", "Glob", "TodoWrite", "mcp__x__y", "Bash", "WebFetch"], ["WebFetch"])
    return got == ["Read", "Glob", "Bash"], str(got)


PROFILE = {"kind": "scout", "builtins": ["Read", "Glob", "Bash"],
           "mcpServers": ["semantic-search", "ai-worker"],
           "mcpRegistrations": {"semantic-search": "plugin:semantic-search:semantic-search"}}


@case
def the_shaped_job_carries_the_kinds_settings_servers_and_what_the_seat_dropped():
    seat = load()
    job = shaped(seat)
    builtins = seat.granted(["Read", "Glob", "Bash", "WebFetch"], ["WebFetch"])
    servers = seat.granted_servers(PROFILE["mcpServers"], builtins)
    return (job.agy_builtins == builtins and job.agy_servers == servers
            and job.agy_settings == seat.settings(builtins, servers)
            and job.profile["kind"] == "scout" and job.profile["mcpServers"] == []
            and job.profile["mcpRegistrations"] == {}
            and job.profile["seatDropped"] == {"mcpServers": PROFILE["mcpServers"], "tools": []}), str(vars(job))


@case
def the_result_judges_the_stream_against_the_jobs_own_tools():
    seat = load()

    def result(resolved):
        job = shaped(seat, resolved)
        job.schema, job.progress, job.limited, job.add_dirs, job.run_cwd, job.report = "", "", False, [], ROOT, ""
        job.facts = {"SC_UPSTREAM": "gemini-3.8-flash"}
        code, output = seat.Agy().result(job, 0, text("stream.jsonl"))
        return code, json.loads(output)
    (read_code, read), (bash_code, bash) = result("Read"), result("Bash")
    return (read_code == 0 and read["outsideProfile"] == []
            and bash_code == 1 and bash["outsideProfile"][0]["why"] == "not granted to this kind"), \
        f"{read['outsideProfile']} {bash['outsideProfile']}"


@case
def scout_settings_grant_reads_and_the_shell_for_search_and_deny_the_rest():
    # agy has no list, glob or grep tool: its model searches through run_command (live tool list, 2026-11-21).
    s = load().settings(SCOUT)
    p = s["permissions"]
    return ({"read_file(*)", "command(*)"} <= set(p["allow"])
            and {"write_file(*)", "read_url(*)", "execute_url(*)"} <= set(p["deny"])
            and "command(*)" not in p["deny"]
            and s["allowNonWorkspaceAccess"] is False and "disableSlashCommands" not in s), str(s)


@case
def a_read_only_kind_without_search_gets_no_shell():
    p = load().settings(["Read"])["permissions"]
    return "command(*)" not in p["allow"] and "command(*)" in p["deny"], str(p)


@case
def a_read_kind_gets_the_read_only_mcp_servers_and_no_other():
    seat = load()
    p = seat.settings(SCOUT)["permissions"]
    return ({"mcp(semantic-search/*)", "mcp(git/*)"} <= set(p["allow"]) and "mcp(*)" not in p["deny"]
            and "call_mcp_tool" in seat.allowed(SCOUT)), str(p)


@case
def a_kind_without_read_keeps_mcp_denied():
    seat = load()
    p = seat.settings(["Bash"])["permissions"]
    return ("mcp(*)" in p["deny"] and not any(r.startswith("mcp(") for r in p["allow"])
            and "call_mcp_tool" not in seat.allowed(["Bash"])), str(p)


@case
def author_settings_grant_writes_and_bash_grants_commands():
    seat = load()
    author = seat.settings(["Read", "Write", "Edit"])["permissions"]
    bash = seat.settings(["Read", "Bash"])["permissions"]
    return ("write_file(*)" in author["allow"] and "write_file(*)" not in author["deny"]
            and "command(*)" in author["deny"]
            and "command(*)" in bash["allow"] and "write_file(*)" in bash["deny"]), f"{author} {bash}"


@case
def allowed_names_hold_the_runtime_read_and_write_names():
    seat = load()
    scout, author = seat.allowed(SCOUT), seat.allowed(["Read", "Write"])
    return ("read_file" in scout and "view_file" in scout and "write_file" not in scout
            and "run_command" in scout and "finish" in scout
            and "write_file" in author and "write_to_file" in author
            and "run_command" not in author), f"{scout} {author}"


@case
def edit_file_is_a_governed_write_tool_not_a_live_stop():
    # The model-facing tool list (`agy` 1.5.14, scout settings, 2026-11-21) names edit_file, which init.tools omits.
    seat = load()
    line = json.dumps({"event": "step_update", "step_update": {"step_index": 3, "state": "ACTIVE", "step_type": "tool",
                                                               "tool_name": "edit_file"}})
    return ("edit_file" in seat.allowed(SCOUT + ["Edit"]) and "edit_file" not in seat.allowed(SCOUT)
            and seat.ungoverned_start(line) is None), str(seat.allowed(SCOUT + ["Edit"]))


@case
def manage_task_is_a_governed_command_tool_not_a_live_stop():
    # agy backgrounds a run_command and waits on it through manage_task (kill, status, send_input); a live author
    # job that ran its tests in the background was stopped here (agy 1.5.14, 2026-11-22).
    seat = load()
    line = json.dumps({"event": "step_update", "step_update": {"step_index": 9, "state": "ACTIVE", "step_type": "tool",
                                                               "tool_name": "manage_task"}})
    return ("manage_task" in seat.allowed(["Read", "Bash"]) and "manage_task" not in seat.allowed(["Read"])
            and seat.ungoverned_start(line) is None), str(seat.allowed(["Read", "Bash"]))


@case
def update_steps_is_bookkeeping_not_a_live_stop():
    # agy updates its own step list through update_steps; a live author job was stopped on it (2026-11-25).
    # Every other tool agy's init list names and the launcher does not govern acts outside the run or waits on a
    # person (browser, subagents, scheduling, messages, notebooks, permission prompts), so it stays a stop.
    seat = load()
    line = json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "ACTIVE", "step_type": "tool",
                                                               "tool_name": "update_steps"}})
    other = json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "ACTIVE", "step_type": "tool",
                                                                "tool_name": "browser_subagent"}})
    return seat.ungoverned_start(line) is None and seat.ungoverned_start(other) == "browser_subagent", "update_steps"


@case
def an_mcp_call_outside_the_read_only_servers_is_a_live_stop():
    # The ACTIVE step names its server (live agy 1.5.14 stream, 2026-11-21): ServerName "semantic-search".
    seat = load()

    def mcp(server):
        params = {"Arguments": {}, "ToolName": "t"}
        if server is not None:
            params["ServerName"] = server
        return json.dumps({"event": "step_update", "step_update": {
            "step_index": 2, "state": "ACTIVE", "step_type": "tool", "tool_name": "call_mcp_tool",
            "tool_info": {"name": "call_mcp_tool", "parameters": params}}})
    got = [seat.ungoverned_start(mcp(s)) for s in ("semantic-search", "git", "godot", None)]
    return got[0] is None and got[1] is None and got[2] and got[3], str(got)


@case
def a_kind_gets_only_the_read_only_servers_its_profile_lists():
    # guards/tool_profiles.json: author lists semantic-search and ai-worker (no git); arm lists semantic-search only.
    seat = load()
    servers = seat.granted_servers(["semantic-search", "ai-worker"])
    p = seat.settings(["Read", "Write"], servers)["permissions"]
    none = seat.settings(["Read"], [])["permissions"]
    return (servers == ["semantic-search"] and "mcp(semantic-search/*)" in p["allow"]
            and "mcp(git/*)" not in p["allow"] and "mcp(*)" in none["deny"]
            and "call_mcp_tool" not in seat.allowed(["Read"], [])), f"{servers} {p} {none}"


@case
def a_kind_with_a_shell_may_call_the_read_only_git_server_the_workspace_shows_it():
    seat = load()
    shell = seat.granted_servers(["semantic-search"], ["Read", "Write", "Bash"])
    none = seat.granted_servers([], ["Read"])
    line = json.dumps({"event": "step_update", "step_update": {"state": "ACTIVE", "step_type": "tool",
                       "tool_name": "call_mcp_tool",
                       "tool_info": {"parameters": {"ServerName": "git", "ToolName": "git_show"}}}})
    return (shell == ["semantic-search", "git"] and seat.ungoverned_start(line, shell) is None
            and none == [] and seat.ungoverned_start(line, none) == "call_mcp_tool git"), f"{shell} {none}"


@case
def a_sealed_kind_is_granted_no_server_its_profile_does_not_list():
    job = shaped(load(), sealed=True)
    return job.agy_servers == ["semantic-search"] and "Bash" in job.agy_builtins, str(job.agy_servers)


@case
def every_mcp_tool_naming_a_server_outside_the_jobs_list_is_a_live_stop():
    seat = load()

    def step(tool, server):
        params = {} if server is None else {"ServerName": server}
        return json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "ACTIVE", "step_type": "tool",
                                                                   "tool_name": tool, "tool_info": {"parameters": params}}})
    only = ["semantic-search"]
    got = [seat.ungoverned_start(step("call_mcp_tool", "git"), only),
           seat.ungoverned_start(step("read_resource", "godot"), only),
           seat.ungoverned_start(step("list_resources", None), only),
           seat.ungoverned_start(step("read_resource", "semantic-search"), only)]
    return bool(got[0]) and bool(got[1]) and got[2] is None and got[3] is None, str(got)


@case
def an_mcp_tool_agy_names_mcp_server_tool_is_judged_by_its_server():
    # agy 2026-11 names an MCP call `mcp_<server>_<tool>` (captured: `mcp_git_git_grep`), not `call_mcp_tool`.
    seat = load()

    def step(tool, state="ACTIVE"):
        return json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": state, "step_type": "tool",
                                                                   "tool_name": tool, "tool_info": {"name": tool, "parameters": {"args": ["-n", "x"]}}}})
    got = [seat.ungoverned_start(step("mcp_git_git_grep"), ["semantic-search", "git"]),
           seat.ungoverned_start(step("mcp_semantic-search_search"), ["semantic-search", "git"]),
           seat.ungoverned_start(step("mcp_git_git_grep"), ["semantic-search"]),
           seat.ungoverned_start(step("mcp_godot_run_project"), ["semantic-search", "git"])]
    return got[0] is None and got[1] is None and bool(got[2]) and bool(got[3]), str(got)


@case
def a_read_of_the_runs_own_spilled_tool_output_is_inside():
    # agy spills a large tool output under brain/<conversation>/.system_generated and reads it back (live capture,
    # rootcause-neon 2026-11-22). Another conversation's spill, and a write there, stay outside.
    seat = load()
    conv = "3fb35385-f1bd-413f-aec9-e7965c576ecd"
    brain = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli", "brain")

    def stream(tool, path, conversation=conv):
        rows = [{"event": "init", "conversation_id": conversation, "init": {"model": "m"}},
                {"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "tool",
                                                         "tool_name": tool, "tool_info": {"parameters": {"AbsolutePath": path}}}},
                {"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}]
        return "\n".join(json.dumps(r) for r in rows)
    own = os.path.join(brain, conv, ".system_generated", "steps", "31", "output.txt")
    other = os.path.join(brain, "00000000-0000-0000-0000-000000000000", ".system_generated", "steps", "1", "output.txt")
    ok = seat.parse(stream("read_file", own), "m", 0, ["read_file", "write_file", "finish"], [ROOT], None, [])
    foreign = seat.parse(stream("read_file", other), "m", 0, ["read_file", "finish"], [ROOT], None, [])
    written = seat.parse(stream("write_file", own), "m", 0, ["read_file", "write_file", "finish"], [ROOT], None, [])
    return (ok["is_error"] is False and foreign["is_error"] is True and written["is_error"] is True), \
        f"{ok['outsideProfile']} {foreign['outsideProfile']} {written['outsideProfile']}"


@case
def a_one_turn_answer_parses_clean_with_its_tokens():
    env = parse(load(), text("base.jsonl"))
    usage = env["modelUsage"].get("gemini-3.8-flash") or {}
    return (env["is_error"] is False and env["result"] == "OK" and usage.get("inputTokens") == 9734
            and usage.get("outputTokens") == 1 and "session_id" not in env), str(env)


@case
def denied_write_and_command_with_an_in_root_read_parse_clean():
    env = parse(load(), text("stream.jsonl"), model="gemini-3.8-flash")
    return (env["is_error"] is False and env["outsideProfile"] == []
            and list(env["modelUsage"]) == ["gemini-3.8-flash"]), str(env)[:600]


@case
def an_effort_suffixed_model_id_maps_back_to_the_passed_model():
    env = parse(load(), text("stream.jsonl"), model="gemini-3.8-flash")
    env2 = parse(load(), text("base.jsonl"), model="gemini-4-hydrogen")
    return (list(env["modelUsage"]) == ["gemini-3.8-flash"]
            and list(env2["modelUsage"]) == ["gemini-3.8-flash"]), f"{list(env['modelUsage'])} {list(env2['modelUsage'])}"


@case
def a_scheduled_task_is_out_of_profile_and_an_error():
    env = parse(load(), text("deny_probe.jsonl"), rc=86)
    return (env["is_error"] is True
            and [o["tool"] for o in env["outsideProfile"]] == ["schedule"]), str(env)


@case
def browser_and_notebook_calls_are_out_of_profile():
    seat = load()
    got = [parse(seat, with_tool(t))["outsideProfile"] for t in ("execute_browser_javascript", "notebook_execution")]
    return all(g and g[0]["why"] == "ungoverned tool" for g in got), str(got)


@case
def a_finished_job_stands_whatever_it_read():
    # 2026-12-22: a review ended SUCCESS with 13 findings and was thrown away for reading three reports its brief
    # named, outside its root. No other client confines a job's reads, and the failure came after the run was paid for.
    env = parse(load(), with_tool("view_file", os.path.join(FIXTURE_HOME, "outside.txt")))
    return not env["is_error"] and env["outsideProfile"] == [], str(env["outsideProfile"])


@case
def a_write_outside_the_root_fails_any_job():
    env = parse(load(), with_tool("write_file", os.path.join(FIXTURE_HOME, "outside.txt")), builtins=["Read", "Write"])
    return env["is_error"] and env["outsideProfile"][0]["why"] == "outside the root", str(env["outsideProfile"])


@case
def a_write_to_a_path_the_job_declared_is_the_jobs_own():
    # Two finished reviews of 2026-12-25 came back as errors for writing the report file their jobs-file entry declares
    # in `writes`, which lies in another repository. A path nobody declared still fails the run.
    seat = load()
    folder = os.path.join(FIXTURE_HOME, "holdout", "drafts")
    declared = [os.path.join(folder, "review.md"), os.path.join(folder, "out") + os.sep, os.path.join(folder, "g*.md"), "rel/"]
    paths = [os.path.join(folder, "review.md"), os.path.join(folder, "out", "a.md"), os.path.join(folder, "g1.md"),
             os.path.join(ROOT, "rel", "x.md"), os.path.join(folder, "key.md")]
    before = os.environ.get("SC_JOB_WRITES")
    os.environ["SC_JOB_WRITES"] = json.dumps(declared)
    try:
        writes = seat.declared_writes(os.environ)
        got = [seat.parse(with_tool("write_file", p), "gemini-3.8-flash", 0, seat.allowed(["Read", "Write"]), [ROOT],
                          writes=writes)["is_error"] for p in paths]
    finally:
        os.environ.pop("SC_JOB_WRITES") if before is None else os.environ.update(SC_JOB_WRITES=before)
    none = seat.declared_writes({})
    return got == [False, False, False, False, True] and none == [], f"{got} {none}"


@case
def a_write_in_the_runs_own_scratch_folder_is_the_runs_own():
    # agy tells its model to keep helper scripts in `brain/<conversation>/scratch`. Three finished, paid reviews of
    # 2026-12-25 came back as errors for writing there. Another conversation's scratch stays outside.
    brain = os.path.join(FIXTURE_HOME, ".gemini", "antigravity-cli", "brain")
    own = next(json.loads(l)["conversation_id"] for l in with_tool("write_file", "x").splitlines() if '"init"' in l)
    got = [parse(load(), with_tool("write_file", os.path.join(brain, conv, "scratch", "check.py")), builtins=["Read", "Write"])
           for conv in (own, "00000000-0000-4000-8000-000000000000")]
    return (not got[0]["is_error"] and got[0]["outsideProfile"] == [] and got[1]["is_error"]), str([g["outsideProfile"] for g in got])


@case
def a_bench_cell_may_read_its_staged_input_files_and_nothing_else_outside_its_root():
    # The bench stages a cell's input beside its root, in a folder that also holds every sibling cell's answer, and
    # names it in BENCH_ARM_INPUT_FILES. Outside a bench cell the list means nothing.
    seat = load()
    with tempfile.TemporaryDirectory() as tmp:
        staged, sibling = os.path.join(tmp, "t4_input.md"), os.path.join(tmp, "ARM-OTHER.raw.json")
        named = "|".join([os.path.join(tmp, "p.txt"), staged.replace(os.sep, "/")])
        cell = seat.bench_inputs({"BENCH_ARM": "1", "BENCH_ARM_INPUT_FILES": named})

        def failed(tool, path, cell=cell):
            return parse(seat, with_tool(tool, path), builtins=["Read", "Glob", "Write"], cell=cell)["is_error"]
        got = [failed("read_file", staged), failed("read_file", sibling), failed("read_file", tmp),
               failed("write_file", staged),
               failed("read_file", sibling, seat.bench_inputs({"BENCH_ARM_INPUT_FILES": named}))]
    return got == [False, True, True, True, False], str(got)


@case
def a_write_into_a_sibling_worktree_is_out_of_profile():
    path = os.path.join(MAIN, ".claude", "worktrees", "other", "notes.md")
    author = ["Read", "Write"]
    inside = parse(load(), with_tool("write_file", os.path.join(MAIN, "README.md")), builtins=author, roots=(MAIN,))
    nested = parse(load(), with_tool("write_file", path), builtins=author, roots=(MAIN,))
    return (not inside["is_error"] and nested["is_error"]
            and nested["outsideProfile"][0].get("path") == path), f"{inside['outsideProfile']} {nested['outsideProfile']}"


@case
def a_relative_path_is_read_from_the_run_root_not_from_the_runners_folder():
    seat, root = load(), os.path.join(FIXTURE_HOME, "elsewhere")
    got = [parse(seat, with_tool("write_file", path), builtins=["Read", "Write"], roots=(root,))["outsideProfile"]
           for path in ("notes.md", os.path.join("..", "escape.md"))]
    return got[0] == [] and bool(got[1]), str(got)


@case
def a_completed_write_on_a_scout_is_out_of_profile_and_a_denied_one_is_not():
    seat = load()
    done = parse(seat, with_tool("write_file", os.path.join(ROOT, "x.txt")))
    denied = parse(seat, text("stream.jsonl"))
    return (done["outsideProfile"] and done["outsideProfile"][0]["why"] == "not granted to this kind"
            and not denied["outsideProfile"]), f"{done['outsideProfile']}"


@case
def an_error_status_or_a_nonzero_rc_is_an_error():
    seat = load()
    events = lines("base.jsonl")
    events[-1]["result"]["status"] = "ERROR"
    status = parse(seat, joined(events))
    rc = parse(seat, text("base.jsonl"), rc=1)
    return status["is_error"] and rc["is_error"], f"{status['is_error']} {rc['is_error']}"


@case
def a_provider_refusal_keeps_its_own_words_in_the_envelope():
    # Live agy stream (fixtures/agy/quota_refusal.jsonl, 2026-11-24): the provider's refusal rides the
    # result event's `error`. The envelope said only "agy returned no answer (status ERROR, exit 3)", so
    # the refusal never reached the record or an operator reading it.
    seat = load()
    events = lines("quota_refusal.jsonl")
    got = parse(seat, joined(events), rc=3)
    return (got["is_error"] and "Third-party quota reached" in got["result"]
            and "Resets in 95h34m36s" in got["result"]), str(got["result"])


@case
def an_answer_that_breaks_the_schema_is_an_error_and_a_match_is_structured():
    seat = load()
    schema = {"type": "object", "required": ["verdict"], "properties": {"verdict": {"type": "string"}}}
    events = lines("base.jsonl")
    bad = parse(seat, joined(events), schema=schema)
    events[-1]["result"]["response"] = '{"verdict": "ok"}'
    good = parse(seat, joined(events), schema=schema)
    return (bad["is_error"] and bad["structured_output"] is None
            and not good["is_error"] and good["structured_output"] == {"verdict": "ok"}), f"{bad} {good}"


@case
def a_fenced_json_answer_is_structured_as_the_opencode_launcher_reads_it():
    seat = load()
    schema = {"type": "object", "required": ["verdict"], "properties": {"verdict": {"type": "string"}}}
    events = lines("base.jsonl")
    events[-1]["result"]["response"] = '```json\n{"verdict": "ok"}\n```'
    got = parse(seat, joined(events), schema=schema)
    return (not got["is_error"] and got["structured_output"] == {"verdict": "ok"}
            and got["result"] == '{"verdict": "ok"}'), str(got)



@case
def an_answer_printed_twice_is_read_as_its_last_copy():
    """agy can return a turn's answer once more on the next line, whole."""
    seat = load()
    schema = {"type": "object", "required": ["verdict"], "properties": {"verdict": {"type": "string"}}}
    events, got = lines("base.jsonl"), []
    for response in ('{"verdict": "a"}\n{"verdict": "b"}', '{"verdict": "a"}\nand a note', '{"verdict": "a"}\n{"other": 1}'):
        events[-1]["result"]["response"] = response
        got.append(parse(seat, joined(events), schema=schema))
    return (got[0]["structured_output"] == {"verdict": "b"} and got[0]["result"] == '{"verdict": "b"}'
            and not got[0]["is_error"] and got[1]["is_error"] and got[2]["is_error"]), str(got)


STUB = textwrap.dedent('''
    import json, sys, time
    lines = [json.dumps(json.loads(l)) for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
    for line in lines:
        print(line, flush=True)
    time.sleep(float(sys.argv[2]))
    open(sys.argv[3], "w").close()
''')


def run(seat, stream_path, argv, result_grace=None):
    """(exit code, stopped tool) of `argv` under the seat's follower, as the runner reads them."""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    stopped, errored = seat.follow(proc, stream_path, result_grace=result_grace)
    proc.wait()
    return (seat.ERRORED_RC if errored else proc.returncode), stopped


def stub_run(seat, fixture, linger, grace=None):
    """Run the stub through `seat.follow`. `lingered` is whether the stub reached the end of its linger (it
    writes a marker there), so a case orders the run's end before it without reading the clock."""
    script = os.path.join(TMP, "stub.py")
    with open(script, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(STUB)
    stream = os.path.join(TMP, fixture + ".out")
    marker = stream + ".lingered"
    if os.path.exists(marker):
        os.remove(marker)
    rc, stopped = run(seat, stream, [sys.executable, script, os.path.join(FIX, fixture), str(linger), marker], grace)
    return rc, stopped, os.path.exists(marker), stream


@case
def run_stops_the_process_at_an_ungoverned_tool_start():
    rc, stopped, lingered, stream = stub_run(load(), "deny_probe.jsonl", 60)
    with open(stream, encoding="utf-8") as fh:
        kept = fh.read()
    return (rc != 0 and stopped == "schedule" and not lingered
            and '"schedule"' in kept), f"rc={rc} stopped={stopped} lingered={lingered}"


@case
def run_stamps_each_json_line_it_tees():
    _rc, _stopped, _lingered, stream = stub_run(load(), "stream.jsonl", 0)
    with open(stream, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    return rows and all(isinstance(r.get("timestamp"), str) and r["timestamp"].endswith("Z") for r in rows), str(rows[:1])


@case
def run_passes_a_governed_stream_through_and_keeps_its_rc():
    rc, stopped, _lingered, stream = stub_run(load(), "stream.jsonl", 0)
    with open(stream, encoding="utf-8") as fh:
        kept = fh.read()
    return rc == 0 and stopped is None and '"event": "result"' in kept, f"rc={rc} stopped={stopped}"


@case
def run_ends_at_the_terminal_error_step_when_the_cli_stays_alive():
    # Captured 2026-11-28 (wl-stall): agy wrote an error_message step and then nothing for 88 minutes,
    # so the launch never ended and wrote no record. The step is agy's own report that the agent ended;
    # the result row a healthy error path writes still gets the launcher's result grace to land.
    seat = load()
    rc, stopped, lingered, _stream = stub_run(seat, "error_stall.jsonl", 60, grace=2)
    return (rc == seat.ERRORED_RC and stopped is None and not lingered,
            f"rc={rc} stopped={stopped} lingered={lingered}")


ORPHAN_STUB = textwrap.dedent('''
    import subprocess, sys
    print('{"event": "init", "conversation_id": "orphan", "init": {"model": "m"}}', flush=True)
    subprocess.Popen([sys.executable, "-c", "import sys, time; time.sleep(30); open(sys.argv[1], 'w').close()",
                      sys.argv[1]])
''')


@case
def run_ends_when_the_cli_exits_even_if_a_process_it_started_holds_the_pipe():
    # A process agy started inherits its stdout, so agy's own exit does not close the pipe and a
    # `for raw in proc.stdout` read waits for a descendant that may run for the whole job.
    script = os.path.join(TMP, "orphan_stub.py")
    with open(script, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(ORPHAN_STUB)
    stream = os.path.join(TMP, "orphan.out")
    ended = os.path.join(TMP, "orphan.ended")
    rc, stopped = run(load(), stream, [sys.executable, script, ended])
    waited = os.path.exists(ended)
    return rc == 0 and stopped is None and not waited, f"rc={rc} stopped={stopped} waited={waited}"


SLOW_TAIL_STUB = textwrap.dedent('''
    import os, sys, time
    stream, clock = sys.argv[1], sys.argv[2]
    rows = [('{"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "error_message"}}', 1),
            ('{"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "step_type": "system_message"}}', 1.5),
            ('{"event": "result", "result": {"status": "ERROR", "response": "", "error": "late"}}', 60)]

    def seen():
        try:
            with open(stream, encoding="utf-8") as fh:
                return sum(1 for line in fh if line.strip())
        except OSError:
            return 0

    def advance(to):
        while True:
            try:
                with open(clock + ".tmp", "w") as fh:
                    fh.write(repr(to))
                os.replace(clock + ".tmp", clock)
                return
            except OSError:
                time.sleep(0.01)

    def read():
        try:
            with open(clock + ".read", encoding="utf-8") as fh:
                return float(fh.read())
        except (OSError, ValueError):
            return -1.0

    now = 0.0
    for i, (row, nap) in enumerate(rows, 1):
        print(row, flush=True)
        while seen() < i:
            time.sleep(0.02)
        now += nap
        advance(now)
        while read() < now:
            time.sleep(0.02)
    while True:
        time.sleep(0.05)
        now += 1
        advance(now)
''')


class _StubClock:
    """`time` for the seat with `monotonic` read from a file the stub advances once the seat has written
    each row. Each reading is left in `<clock>.read`, and the stub prints its next row only once the seat
    has read the advanced time, so the gaps the case sets are the gaps the seat measures, whatever the load."""

    def __init__(self, path):
        self.path, self.last = path, 0.0

    def monotonic(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.last = float(fh.read())
        except (OSError, ValueError):
            pass
        try:
            with open(self.path + ".read.tmp", "w", encoding="utf-8") as fh:
                fh.write(repr(self.last))
            os.replace(self.path + ".read.tmp", self.path + ".read")
        except OSError:
            pass
        return self.last

    def __getattr__(self, name):
        return getattr(time, name)


@case
def the_error_grace_counts_silence_not_the_step_so_a_late_result_still_lands():
    # The captured quota refusal wrote its error step, a system row, another error step and the result
    # row over about 1.5s. A line after the step proves agy is still reporting, so the grace restarts;
    # ending at the step alone would lose the provider's refusal text and the usage-limit reading of it.
    seat = load()
    script = os.path.join(TMP, "slow_tail_stub.py")
    with open(script, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(SLOW_TAIL_STUB)
    stream = os.path.join(TMP, "slow_tail.out")
    clock = os.path.join(TMP, "slow_tail.clock")
    with open(clock, "w") as fh:
        fh.write("0.0")
    seat.time = _StubClock(clock)
    rc, stopped = run(seat, stream, [sys.executable, script, stream, clock], 2)
    with open(stream, encoding="utf-8") as fh:
        kept = fh.read()
    return (rc == seat.ERRORED_RC and stopped is None and '"event": "result"' in kept,
            f"rc={rc} stopped={stopped} result={'result' in kept}")


@case
def an_error_step_with_no_result_names_the_ending_in_the_envelope():
    env = parse(load(), text("error_stall.jsonl"))
    return env["is_error"] is True and env.get("stop_reason") == "terminal-error-step", str(env)


@case
def live_quota_refusal_marks_limited_with_reset_from_watch_time():
    events = lines("quota_refusal.jsonl")
    before = time.time()
    limited, resets = resume_check.watch([json.dumps(event) for event in events], 0, 10)[2:4]
    span = 95 * 3600 + 34 * 60 + 36
    return (limited is True and resets is not None and before + span - 1800 <= resets <= time.time() + span + 60,
            "limited=%s resets=%s" % (limited, resets))


failed = []
for name, fn in CASES:
    try:
        got = fn()
        ok, detail = got if isinstance(got, tuple) else (bool(got), "")
    except Exception as exc:  # a crash is a failure, never a pass
        ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "   [%s]" % str(detail)[:400]))
    if not ok:
        failed.append(name)
print("%d/%d passed" % (len(CASES) - len(failed), len(CASES)))
sys.exit(1 if failed else 0)
