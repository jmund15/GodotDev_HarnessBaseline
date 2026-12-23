"""Process stops, TaskStop and terminal-window closes, each as a row through `_floor.decide`.

A raw stop is judged by the call's own tokens (`kill_guard.stop_verdict`): no row reads a process table. Who owns a
process is `tools/reap.py`'s question and `tests/test_reap.py`'s proof.
"""
import json
import os
from pathlib import Path

import pytest

import kill_guard as kg
from case import bash, decide, derived, taskstop


@pytest.fixture(autouse=True)
def planted_job_state(tmp_path, monkeypatch):
    """A TaskStop reads the session's job records: each case gets its own, never the machine's."""
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SIDECAR_DISPATCH_OWNER", raising=False)
    monkeypatch.delenv("SIDECAR_FANOUT_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)


def reason(command, cwd=None):
    got = bash(command, cwd)
    return got.reason if got.denied else None


# --- a raw stop the call does not show to be its own job ---------------------------------------------------------
STOP_DENIED = [
    "HARNESS_ALLOW_KILL=4242 taskkill /PID 4242 /F",  # a prefix the agent writes grants nothing
    "kill 4242", "kill -9 4242", "kill -s KILL 4242", "kill -- 4242", "kill 9001 4242", "/bin/kill 4242",
    "\\kill 4242", '"kill" 4242', 'pk""ill claude',
    "taskkill /PID 4242 /F", "MSYS_NO_PATHCONV=1 taskkill //PID 4242 //T //F", "taskkill /IM node.exe /F",
    'taskkill /FI "IMAGENAME eq node.exe" /F',
    "pkill node", "pkill -f http.server", "pkill -f nothing_runs_this", "killall node",
    "Stop-Process -Name node -Force", "Stop-Process -Id 4242", "spps -Id 4242", "Get-Process node | Stop-Process",
    'powershell -Command "Stop-Process -Id $p -Force"', 'powershell -Command "Get-Process node | kill"',
    "Get-Process WindowsTerminal | Stop-Process", "taskkill /IM WindowsTerminal.exe /F",
    "ls | xargs kill", "cat pids.txt | xargs kill -9", "ls | xargs -n1 /bin/kill",
    "echo 4242 | xargs taskkill /F /PID", "pgrep -f gate | xargs kill -9",
    "kill $(pgrep -f gate)", "kill $(cat pids.txt)", "kill -9 `cat pids.txt`", "kill $PID", "kill -TERM ${PIDS}",
    "taskkill /F /PID $PID", "sleep 9 & kill $! 4242", "kill $!x",
    "timeout 5 kill 4242", "sudo kill 4242", "env A=1 nohup pkill node", "if true; then kill 4242; fi",
    "kill -0 4242 || kill 4242",
    # code a body holds
    "bash -c 'kill 4242'", "bash -lc 'sleep 1; kill 4242'", 'sh -c "kill 4242"', "(kill -9 4242)",
    "x=$(kill 4242)", 'echo "$(kill 4242)"', 'eval "kill 4242"', 'watch -n 5 "kill 4242"', 'su -c "kill 4242"',
    "bash <<'EOF'\nkill 4242\nEOF", 'cmd //c "taskkill /F /PID 4242"',
    # A variable is the call's own job only when every assignment of it is `$!`.
    "sleep 9 & P=$!; read P < pids.txt; kill $P", "sleep 9 & P=$!; P=4242; kill $P",
    "sleep 9 & P=$!; export P=4242; kill $P", "sleep 9 & P=$!x; kill $P", "for P in 1 2; do kill $P; done",
    "sleep 9 & P=$!; for P in 1 2; do kill $P; done", "sleep 9 & echo P=$!; kill $P",
    "sleep 9 & P=$!; echo $(P=$(cat f); kill $P)", "bash -c 'wpid=$(cat f); kill \"$wpid\"'",
    "eval 'P=$(cat f); kill $P'",
]
STOP_ALLOWED = [
    "sleep 9 & kill $!", "sleep 9 & kill -9 $! 2>/dev/null", 'sleep 9 & kill "$!"', "sleep 9 & kill %1",
    "kill -TERM %%", "kill -USR1 $$", "kill -USR1 $BASHPID",
    "kill -0 4242", "kill -s 0 4242", "kill -0 $PID", "kill -l", "bash -lc 'kill -0 4242 2>/dev/null'",
    "sleep 9 & P=$!; kill $P", 'sleep 9 & P="$!"\nwait\nkill -9 "${P}"', "a & P1=$!; b & P2=$!; kill $P1 $P2",
    "bash -c 'sleep 9 & wpid=$!; kill \"$wpid\"'", "eval 'sleep 9 & P=$!; kill $P'",
    "bash <<'EOF'\nsleep 9 &\nP=$!\nkill $P\nEOF", "echo $(sleep 9 & P=$!; kill $P)",
    # the reaper is the stop route, and a pid lookup is a read
    "python3 .claude/tools/reap.py 4242", "python3.12 .claude/tools/reap.py --help",
    "python3 .claude/tools/reap.py $(pgrep -f http.server) --dry-run", "pgrep -f gate", "command -v taskkill",
    # the word is data
    "grep pkill notes.md", "echo kill 4242", "echo taskkill /IM claude.exe", "man kill", "git status && echo taskkilled",
    'git commit -q -m "kill 4242 left a seat running"', "docker kill web", "tmux kill-session -t a",
    "python3 - <<'EOF'\nkill 4242\npkill -f gate\nEOF", "cat > notes.md <<'EOF'\ntaskkill /PID 4242 /F\nEOF",
    "python3 -c 'import os; print(\"kill 4242\")'",
    "printf 'sleep 9 &\\nP=$!\\nkill $P\\n' > s.sh; bash s.sh",
]


@pytest.mark.parametrize("command", STOP_DENIED)
def test_a_raw_stop_is_denied_and_names_the_reaper(command):
    got = reason(command)
    assert got is not None and "BLOCKED stop" in got and "python3 .claude/tools/reap.py <pid>" in got


@pytest.mark.parametrize("command", STOP_ALLOWED)
def test_an_own_job_a_probe_the_reaper_and_a_mention_pass(command):
    assert bash(command).kind == "allow"


def test_a_cloud_session_stops_its_own_container_s_processes(monkeypatch):
    """Isolation covers it: the container holds no peer's process, and `reap.py` reads a Windows table."""
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    assert bash("pkill -f Godot_v").kind == "allow"
    assert bash("CLAUDE_CODE_REMOTE=true echo; pkill -f Godot_v").kind == "allow"
    monkeypatch.delenv("CLAUDE_CODE_REMOTE")
    assert bash("CLAUDE_CODE_REMOTE=true pkill -f Godot_v").denied


# --- terminal-window close ---------------------------------------------------------------------------------------
# Window messages only: a `taskkill` or `Stop-Process` of a terminal host is a raw stop, denied above, and
# `reap.py` refuses the host (`tests/test_reap.py`).
WINDOW_CLOSERS = {
    "a SendMessageTimeout SC_CLOSE sweep": 'python3 - <<EOF\nu.SendMessageTimeoutW(h, 0x112, 0xF060, 0, 2, 2000, None)\nEOF',
    "a PostMessage WM_CLOSE": "powershell -Command \"[W]::PostMessage($h, 0x10, 0, 0)\"",
    "CloseMainWindow": "powershell -Command \"Get-Process python | ForEach-Object { $_.CloseMainWindow() }\"",
    "a CloseMainWindow member call": "powershell -Command \"Get-Process python | % CloseMainWindow\"",
    "a named close code": "python3 - <<EOF\nWM_CLOSE = 16\nfor h in found:\n    user32.PostMessageW(h, WM_CLOSE, 0, 0)\nEOF",
    "a send function kept in a name": "python3 - <<EOF\nsend = user32.SendMessageW\nsend(h, WM_CLOSE, 0, 0)\nEOF",
    "a SendNotifyMessage": "powershell -Command \"[W]::SendNotifyMessage($h, $WM_CLOSE, 0, 0)\"",
}
WINDOW_DENIED = list(WINDOW_CLOSERS.values()) + [
    "HARNESS_ALLOW_WINDOW_CLOSE=mine " + WINDOW_CLOSERS["CloseMainWindow"],
    'cat $(powershell -c "(Get-Process WindowsTerminal).CloseMainWindow()")',
    "cat $(powershell -c (Get-Process WindowsTerminal).CloseMainWindow())",
    "grep -n WM_CLOSE x.py; " + WINDOW_CLOSERS["CloseMainWindow"],
]
WINDOW_ALLOWED = [
    "powershell -Command \"Get-Process WindowsTerminal | Select-Object Id,MainWindowTitle\"",
    "python3 .claude/tests/test_kill_guard.py", "git log --oneline -5",
    'grep -E "CloseMainWindow|WM_CLOSE" .claude/hooks/kill_guard.py',
    "grep -n 'foo; WM_CLOSE' .claude/hooks/kill_guard.py",
    "grep -n '$(powershell -c CloseMainWindow)' x.py",
    "grep -n '`powershell -c CloseMainWindow`' x.py",
    'grep -n "foo; WM_CLOSE" x.py | head -5',
    'grep -n "CloseMainWindow\\\"|WM_CLOSE" x.py',
    "grep -n 'CloseMainWindow' .claude/hooks/kill_guard.py",
    # a mention outside a reader: a search by git, by a script, in a message
    'git grep -n -i "a denial\\|CloseMainWindow\\|WM_CLOSE" -- .claude',
    "git log --oneline -S'WM_CLOSE' -- .claude/hooks",
    "python3 - <<'EOF'\nimport re\nprint(re.findall(r'CloseMainWindow|PostMessage|WM_CLOSE|0xF060', open('x').read()))\nEOF",
    "cat > notes.md <<'EOF'\nThe guard reads CloseMainWindow, SendMessage and SC_CLOSE.\nEOF",
]


@pytest.mark.parametrize("command", WINDOW_DENIED)
def test_window_close_denied(command):
    got = reason(command)
    assert got is not None and "Ask the owner" in got and "HARNESS_ALLOW_WINDOW_CLOSE" not in got.split("\n")[-1]


@pytest.mark.parametrize("command", WINDOW_ALLOWED)
def test_window_close_allowed(command):
    assert bash(command).kind == "allow"


@pytest.fixture
def scratch(tmp_path):
    folder = tmp_path / "proj" / ".claude" / "scratch"
    folder.mkdir(parents=True)
    return folder


def test_read_only_mentions_of_a_closer_script_pass_and_running_it_denies(scratch):
    root = scratch.parents[1]
    (scratch / "closer.py").write_text("u.SendMessageTimeoutW(h, 0x112, 0xF060, 0, 2, 2000, None)\n", encoding="utf-8")
    for command in ("grep -n 'WM_CLOSE' .claude/hooks/kill_guard.py",
                    'grep -n "CloseMainWindow" .claude/hooks/kill_guard.py | head -5',
                    "rg -n 'taskkill /IM WindowsTerminal' .claude", "cat .claude/scratch/closer.py",
                    "git show HEAD:.claude/scratch/closer.py",
                    "Select-String -Pattern 'Stop-Process -Name WindowsTerminal' -Path .claude/hooks/kill_guard.py"):
        assert bash(command, root).kind == "allow", command
    assert bash("python3 .claude/scratch/closer.py", root).denied


def test_every_executed_scratch_script_in_a_pipeline_is_inspected(scratch):
    root = scratch.parents[1]
    (scratch / "input.py").write_text("print('input')\n", encoding="utf-8")
    (scratch / "closer.py").write_text("u.PostMessageW(h, 0x10, 0, 0)\n", encoding="utf-8")
    for command in ("cat .claude/scratch/input.py | python .claude/scratch/closer.py",
                    "python .claude/scratch/input.py | python .claude/scratch/closer.py",
                    'cat "$(python .claude/scratch/closer.py)"'):
        assert bash(command, root).denied, command


def test_a_reader_naming_a_closer_beside_an_executing_stage_only_reads(scratch):
    (scratch / "closer.py").write_text("CloseMainWindow()\n", encoding="utf-8")
    assert bash("cat .claude/scratch/closer.py | python safe.py", scratch.parents[1]).kind == "allow"


def test_a_scratch_closer_script_denies_and_a_non_scratch_one_is_not_scanned(scratch):
    root = scratch.parents[1]
    tests = root / ".claude" / "tests"
    tests.mkdir()
    for folder in (scratch, tests):
        (folder / "closer.ps1").write_text("SendMessageTimeout(h, 0x112, 0xF060)\n", encoding="utf-8")
    assert bash("powershell -File .claude/scratch/closer.ps1", root).denied
    assert bash("powershell -File .claude/tests/closer.ps1", root).kind == "allow"


@pytest.mark.parametrize("command,runs", [
    ("python3 .claude/scratch/closer.py", True), ("timeout 60 py .claude/scratch/closer.py", True),
    (".claude/scratch/closer.py", True), ("bash -c 'python3 .claude/scratch/closer.py'", True),
    ("rm .claude/scratch/closer.py", False), ("sed -n 1,5p .claude/scratch/closer.py", False),
    ("git add -f .claude/scratch/closer.py", False), ("wc -l .claude/scratch/closer.py", False),
])
def test_a_scratch_script_is_read_only_by_the_stage_that_runs_it(scratch, command, runs):
    (scratch / "closer.py").write_text("CloseMainWindow()\n", encoding="utf-8")
    assert bash(command, scratch.parents[1]).denied == runs


# --- TaskStop ------------------------------------------------------------------------------------------------------
def _text_row(message):
    return {"type": "user", "message": {"role": "user", "content": message}}


def _answer_row(question, label):
    return {"type": "user", "message": {"role": "user", "content": [{
        "type": "tool_result", "tool_use_id": "toolu_question",
        "content": 'Your questions have been answered: "%s"="%s".' % (question, label)}]},
        "toolUseResult": {"questions": [{"question": question, "header": "Stop tasks", "multiSelect": False,
                                         "options": [{"label": label, "description": ""}]}],
                          "answers": {question: label}}}


def _bash_row(stdout):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_bash", "content": stdout}]},
        "toolUseResult": {"stdout": stdout, "stderr": "", "interrupted": False}}


def _launch_rows(task_id, command, *, name="Bash", background=True, sidechain=False, owner="ok"):
    use_id = "toolu_launch_" + task_id
    tool_input = {"command": command, "description": "probe"}
    if background:
        tool_input["run_in_background"] = True
    result = {"stdout": "", "stderr": "", "interrupted": False}
    if name == "Monitor":
        tool_input = {"command": command, "description": "probe", "timeout_ms": 300000}
        result = {"taskId": task_id, "timeoutMs": 300000, "persistent": False}
    elif background:
        result["backgroundTaskId"] = task_id
    return [_text_row(owner),
            {"type": "assistant", "isSidechain": sidechain, "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}]}},
            {"type": "user", "isSidechain": sidechain, "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": use_id,
                 "content": "Command running in background with ID: %s." % task_id}]},
             "toolUseResult": result}]


def _ended_row(task_id, status="completed"):
    return {"type": "queue-operation", "operation": "enqueue",
            "content": "<task-notification>\n<task-id>%s</task-id>\n<status>%s</status>\n"
                       "<summary>Agent finished</summary>\n</task-notification>" % (task_id, status)}


def stop(tmp_path, rows, task_id):
    path = tmp_path / ("t_%s.jsonl" % task_id)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return taskstop(task_id, path)


def _plant_job(session, detached=False, ended=False):
    """One delegated job of `session` as its records hold it: a journal (this process runs it) and the index line."""
    import tempfile
    import time
    import job_state
    record = os.path.join(tempfile.mkdtemp(prefix="floor_kill_job_"), "run.record.json")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rows = [{"event": "started", "launchId": "L1", "pid": os.getpid(), "winpid": os.getpid(), "ts": stamp}]
    rows += [{"event": "ended", "code": 0, "ts": stamp}] if ended else []
    Path(record + ".journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    job_state.open_run(session, "L1", record, detached=detached)


RUNNING_LAUNCHES = {
    "a poll loop": ("while :; do grep -q DONE grid.log && exit 0; sleep 120; done", "Bash", "allow"),
    "a launcher typed with no record": ("bash .claude/scripts/deepseek_sidecar.sh -m flash -f brief.txt", "Bash",
                                        "allow"),
    "a harness proof run": ("python3 .claude/scripts/harness_tests.py --close", "Bash", "allow"),
    "a benchmark grid": ("bash .claude/scripts/benchmark_campaign/run_grid.sh deepseek-v41-flash flash:1", "Bash",
                         "allow"),
    "a gate run": ("pwsh -File .claude/scripts/gate_chain.ps1", "Bash", "allow"),
    "a Monitor poll loop": ("while true; do grep -E '^VERDICT=' gate.out && break; sleep 10; done", "Monitor", "allow"),
    "an Agent": ("sleep 60", "Agent", "ask"),
}


@pytest.mark.parametrize("label", list(RUNNING_LAUNCHES))
def test_taskstop_of_an_own_running_launch(tmp_path, label):
    command, tool, kind = RUNNING_LAUNCHES[label]
    task = "own%d" % len(label)
    assert stop(tmp_path, _launch_rows(task, command, name=tool), task).kind == kind


@pytest.mark.parametrize("session,job,kind", [
    pytest.param("t_bgjob01", {}, "ask", id="a shell a job runs inside is paid work"),
    pytest.param("t_bgjob01", {"detached": True}, "allow", id="a wait on a detached job may be stopped"),
    pytest.param("t_bgjob01", {"ended": True}, "allow", id="an ended job holds nothing"),
    pytest.param("t_peer", {}, "allow", id="another session's job is not inside this shell"),
])
def test_taskstop_of_a_shell_is_judged_by_the_session_job_records(tmp_path, session, job, kind):
    _plant_job(session, **job)
    assert stop(tmp_path, _launch_rows("bgjob01", "any command"), "bgjob01").kind == kind


def test_taskstop_of_a_shell_begun_after_the_job_passes(tmp_path):
    _plant_job("t_bgjob02")
    rows = [{**row, "timestamp": "2099-01-01T00:00:00.000Z"} for row in _launch_rows("bgjob02", "any command")]
    assert stop(tmp_path, rows, "bgjob02").kind == "allow"


def test_taskstop_running_workflow_asks_and_ended_workflow_passes(tmp_path):
    rows = _launch_rows("wfrun01", "unused", name="Workflow")
    rows[1]["message"]["content"][0]["input"] = {"script": "export const meta = {}"}
    rows[2]["toolUseResult"] = {"taskId": "wfrun01"}
    assert stop(tmp_path, rows, "wfrun01").kind == "ask"
    assert stop(tmp_path, rows + [_ended_row("wfrun01")], "wfrun01").kind == "allow"


def test_taskstop_async_agent_asks_and_a_foreground_agent_id_is_no_launch(tmp_path):
    rows = _launch_rows("aasync01", "sleep 60", name="Agent")
    rows[2]["toolUseResult"] = {"agentId": "aasync01", "isAsync": True}
    assert stop(tmp_path, rows, "aasync01").kind == "ask"
    fore = _launch_rows("afore001", "sleep 60", name="Agent")
    fore[2]["toolUseResult"] = {"agentId": "afore001", "isAsync": False}
    got = stop(tmp_path, fore, "afore001")
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_own_foreground_shell_timed_out_into_the_background_passes(tmp_path):
    rows = _launch_rows("bgtimeout1", "git clone -q https://example.invalid/repo.git repo", background=False)
    rows[2]["toolUseResult"].update(backgroundTaskId="bgtimeout1", timedOutAfterMs=300000)
    assert stop(tmp_path, rows, "bgtimeout1").kind == "allow"


def test_taskstop_keep_words_grant_no_deny(tmp_path):
    rows = _launch_rows("bgkeep1", "sleep 600", owner="No, don't stop it. Let it finish.")
    assert stop(tmp_path, rows, "bgkeep1").kind == "allow"


@pytest.mark.parametrize("rows,task", [
    ([_text_row("Stop agent-123 now.")], "agent-123"),
    ([_text_row("Stop it.")], "task-b"),
    ([_answer_row("Can I TaskStop bhunx053s?", "Yes, stop it (Recommended)")], "bhunx053s"),
    ([_text_row("ok"), _bash_row("will stop bhunx053s shortly")], "bhunx053s"),
])
def test_taskstop_stop_words_grant_nothing(tmp_path, rows, task):
    got = stop(tmp_path, rows, task)
    assert got.denied and "no launch of task" in got.reason


def _padding(megabytes):
    return [_text_row("filler " * 20000)] * (megabytes * 7)


def test_taskstop_launch_and_end_beyond_a_tail_window(tmp_path):
    assert stop(tmp_path, _launch_rows("bgearly1", "sleep 600") + _padding(10), "bgearly1").kind == "allow"
    rows = _launch_rows("bgearly2", "sleep 60") + [_ended_row("bgearly2")] + _padding(10)
    assert stop(tmp_path, rows, "bgearly2").kind == "allow"


@pytest.mark.parametrize("rows,task", [
    (_launch_rows("bgside3", "sleep 600", sidechain=True), "bgside3"),
    (_launch_rows("bgpoll9", "sleep 600"), "bgpoll8"),
    ([_ended_row("aother99")], "aended02"),
    ([_bash_row("grep says <task-id>aended03</task-id> <status>completed</status>")], "aended03"),
])
def test_taskstop_not_this_sessions_launch_denies(tmp_path, rows, task):
    got = stop(tmp_path, rows, task)
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_with_no_task_id_denies():
    got = decide({"tool_name": "TaskStop", "tool_input": {}})
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_with_an_unreadable_transcript_denies(tmp_path):
    got = taskstop("agent-123", tmp_path / "no-such-transcript.jsonl")
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_deny_names_the_task_and_one_next_step(tmp_path):
    got = stop(tmp_path, [], "peer-task-77")
    assert "peer-task-77" in got.reason and "Shell Discipline" in got.reason
    assert got.reason.count("Stop it from") == 1 and "owner" not in got.reason.lower()


def test_taskstop_ended_tasks_pass(tmp_path):
    assert stop(tmp_path, [_ended_row("aended01")], "aended01").kind == "allow"
    rows = _launch_rows("bgended1", "bash .claude/scripts/deepseek_sidecar.sh -m flash -f brief.txt")
    assert stop(tmp_path, rows + [_ended_row("bgended1", "failed")], "bgended1").kind == "allow"


# --- TaskStop follows the session lineage ------------------------------------------------------------------------
# A `/clear` or a compaction keeps the claude.exe process and its tasks but starts a new session id and transcript;
# the new file's `derived-from` row names the old one (`_session_lineage`). A launch in an ancestor counts when the
# row is stamped before the child began. Folder shape: `<id>.jsonl` beside each other.
LINEAGE_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "session_lineage"
ORIGIN, MIDDLE, NEWEST = ("00000000-0000-4000-8000-0000000000%d" % n for n in (41, 42, 43))


def _day(n):
    return "2026-11-%02dT10:00:00.000Z" % n


def _at(rows, day):
    return [{**row, "timestamp": _day(day)} for row in rows]


def _file(tmp_path, sid, *rows):
    path = tmp_path / (sid + ".jsonl")
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _chain(tmp_path, origin_rows, *, middle_entries=(("origin", "clear"),), middle_head=(), new_rows=(), middle_rows=()):
    """origin <- middle <- new, each cleared from the one before; `taskstop` reads the returned `new` file."""
    _file(tmp_path, "origin", *middle_head, *origin_rows)
    _file(tmp_path, "middle", derived("middle", *middle_entries), *_at([_text_row("ok")], 2), *middle_rows)
    return _file(tmp_path, "new", derived("new", ("middle", "clear")), *_at([_text_row("ok")], 3), *new_rows)


def _workflow_rows(task):
    rows = _launch_rows(task, "unused", name="Workflow")
    rows[1]["message"]["content"][0]["input"] = {"script": "export const meta = {}"}
    rows[2]["toolUseResult"] = {"taskId": task}
    return rows


def test_taskstop_of_an_own_launch_two_clears_back_passes(tmp_path):
    new = _chain(tmp_path, _at(_launch_rows("bgclear1", "sleep 600"), 1))
    assert taskstop("bgclear1", new).kind == "allow"


def test_taskstop_of_a_paid_launch_two_clears_back_asks(tmp_path):
    new = _chain(tmp_path, _at(_workflow_rows("wfclear1"), 1))
    assert taskstop("wfclear1", new).kind == "ask"


def test_taskstop_of_a_shell_a_job_runs_inside_two_clears_back_asks(tmp_path):
    new = _chain(tmp_path, _at(_launch_rows("bgclear3", "any command"), 1))
    _plant_job("origin")
    assert taskstop("bgclear3", new).kind == "ask"


def test_taskstop_of_a_task_ended_in_an_ancestor_passes(tmp_path):
    rows = _at(_launch_rows("bgclear2", "bash .claude/scripts/deepseek_sidecar.sh -m flash -f brief.txt"), 1)
    new = _chain(tmp_path, rows + _at([_ended_row("bgclear2")], 1))
    assert taskstop("bgclear2", new).kind == "allow"


def test_taskstop_launch_in_a_file_the_clear_chain_reaches_through_a_resume_denies(tmp_path):
    new = _chain(tmp_path, _at(_launch_rows("bgresume1", "sleep 600"), 1), middle_entries=(("origin", "resume"),))
    got = taskstop("bgresume1", new)
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_launch_between_a_resume_and_the_next_clear_denies(tmp_path):
    new = _chain(tmp_path, [], middle_entries=(("middle", "resume"),), middle_rows=_at(_launch_rows("bgresume2", "sleep 600"), 2))
    got = taskstop("bgresume2", new)
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_launch_stamped_after_the_child_began_denies(tmp_path):
    new = _chain(tmp_path, _at(_launch_rows("bglate01", "sleep 600"), 5))
    got = taskstop("bglate01", new)
    assert got.denied and "no launch of task" in got.reason


def test_taskstop_an_unstamped_ancestor_row_is_no_proof(tmp_path):
    new = _chain(tmp_path, _launch_rows("bgbare01", "sleep 600"))
    assert taskstop("bgbare01", new).denied


def test_taskstop_a_peers_launch_in_a_file_beside_the_chain_denies(tmp_path):
    _file(tmp_path, "peer", *_at(_launch_rows("bgpeer01", "sleep 600"), 1))
    new = _chain(tmp_path, _at(_launch_rows("bgmine01", "sleep 600"), 1))
    assert taskstop("bgpeer01", new).denied and taskstop("bgmine01", new).kind == "allow"


def test_taskstop_a_launch_in_the_current_file_still_beats_an_unreadable_ancestor(tmp_path):
    new = _file(tmp_path, "new", derived("new", ("gone", "clear")), *_at(_launch_rows("bgnow001", "sleep 600"), 3))
    assert taskstop("bgnow001", new).kind == "allow"


def test_taskstop_long_transcripts_along_the_chain_still_decide(tmp_path):
    new = _chain(tmp_path, _at(_launch_rows("bgbig001", "sleep 600") + _padding(10), 1), new_rows=_padding(10))
    assert taskstop("bgbig001", new).kind == "allow"


def test_taskstop_deny_names_the_transcripts_it_read(tmp_path):
    new = _chain(tmp_path, [])
    got = taskstop("peer-task-78", new)
    assert "(read: 3)" in got.reason and "depth limit" not in got.reason and got.reason.count("Stop it from") == 1


def test_taskstop_deny_says_when_the_walk_hit_the_depth_limit(tmp_path):
    _file(tmp_path, "s0", *_at(_launch_rows("bgdeep001", "sleep 600"), 1))
    for n in range(1, 19):
        last = _file(tmp_path, "s%d" % n, derived("s%d" % n, ("s%d" % (n - 1), "clear")), *_at([_text_row("ok")], 2))
    got = taskstop("bgdeep001", last)
    assert got.denied and "depth limit" in got.reason and "(read: 17; the walk stopped at the depth limit" in got.reason


def _lineage_copy(tmp_path, *, notices=True, only=None):
    """The committed b8ge4s8dr fixture (`fixtures/build_lineage_fixture.py`), copied into `tmp_path`; `notices` False
    drops the ended notice from the newest file; `only` keeps the named session files."""
    for source in LINEAGE_FIXTURE.glob("*.jsonl"):
        if only is None or source.stem in only:
            lines = source.read_text(encoding="utf-8").splitlines(keepends=True)
            (tmp_path / source.name).write_text(
                "".join(l for l in lines if notices or '"queue-operation"' not in l), encoding="utf-8", newline="")
    return tmp_path / (NEWEST + ".jsonl")


def test_taskstop_of_b8ge4s8dr_from_the_recorded_chain(tmp_path):
    """The incident: b8ge4s8dr was launched in the middle file, two files before the session that stopped it."""
    new = _lineage_copy(tmp_path)
    assert taskstop("b8ge4s8dr", new).kind == "allow"
    assert taskstop("bja4ocpj5", new).denied


def test_taskstop_of_b8ge4s8dr_before_its_ended_notice_follows_the_lineage(tmp_path):
    new = _lineage_copy(tmp_path, notices=False)
    assert taskstop("b8ge4s8dr", new).kind == "allow"


def test_taskstop_of_b8ge4s8dr_denies_when_the_launch_file_is_not_beside_the_newest(tmp_path):
    new = _lineage_copy(tmp_path, notices=False, only=(NEWEST, ORIGIN))
    got = taskstop("b8ge4s8dr", new)
    assert got.denied and "no launch of task" in got.reason


def test_a_non_object_payload_fails_closed():
    import pre_bash_dispatch
    from case import read
    got = read(pre_bash_dispatch.decide([]))
    assert got.denied and "could not read its input" in got.reason and "Re-issue the same call" in got.reason


def test_taskstop_goes_through_the_floor_entry():
    import pre_bash_dispatch
    assert "kill_guard" in pre_bash_dispatch._STOP_MEMBERS  # the registration is test_floor_entry.py's


def test_the_owner_word_machinery_is_gone():
    gone = ("STOP_LABEL_RE", "KEEP_LABEL_RE", "_answer_verdict", "TASKSTOP_DIRECTIVE_RE", "_engages_task",
            "taskstop_authorized", "_owner_inputs", "_consent_text", "_answer_pairs", "quiet_shell_blocker",
            "own_quiet_shell")
    assert not [name for name in gone if hasattr(kg, name)]


# --- the floor's stop words cover every form kill_guard denies (F37) ---------------------------------------------
@pytest.mark.parametrize("command", STOP_DENIED + WINDOW_DENIED)
def test_every_denied_stop_form_is_selected_by_the_floors_stop_words(command):
    """Loss case: a kill_guard that fails to import fails open on a stop form the floor's matcher does not select."""
    import pre_bash_dispatch
    assert pre_bash_dispatch._stops(command, None), command


def test_with_kill_guard_unimportable_a_stop_denies(monkeypatch):
    import pre_bash_dispatch as d
    stub = d._floor_stub("kill_guard", "ImportError: planted", d._stops, "stop/kill check")
    monkeypatch.setattr(d, "HOOKS", tuple((stub, a) if m.__name__ == "kill_guard" else (m, a) for m, a in d.HOOKS))
    assert bash("Stop-Process -Id 4242", tool="PowerShell").denied


# --- a PowerShell here-string is data, unless a shell or Invoke-Expression reads it ---------------------------
HERE_DATA = "@'\nprint(\"don't fail\")\ntaskkill /PID 21764 /F\n'@ | python3 -"
HERE_STRINGS = [
    ("a literal here-string piped to python is data", "PowerShell", HERE_DATA, False),
    ("an expandable here-string with quotes is data", "PowerShell",
     "@\"\nit's \"quoted\" text\ntaskkill /PID 21764 /F\n\"@ | Out-File notes.txt", False),
    ("a here-string assigned to a variable is data", "PowerShell",
     "$body = @'\nit's taskkill /PID 21764 /F\n'@\nWrite-Output $body", False),
    ("a here-string inside pwsh -Command is data", "Bash",
     "pwsh -NoProfile -Command \"@'\nit's taskkill /PID 21764 /F\n'@ | Out-Null\"", False),
    ("a here-string piped to bash is code", "PowerShell", "@'\nit's\ntaskkill /PID 21764 /F\n'@ | bash", True),
    ("a here-string piped to powershell is code", "PowerShell", "@'\ntaskkill /PID 21764 /F\n'@ | powershell -", True),
    ("a here-string Invoke-Expression runs is code", "PowerShell", "Invoke-Expression @'\ntaskkill /PID 21764 /F\n'@",
     True),
    ("an expandable here-string's subexpression runs", "PowerShell", "@\"\n$(taskkill /PID 21764 /F)\n\"@ | python3 -",
     True),
    ("Bash reads the same text its own way", "Bash", "@'\nfoo'; taskkill /PID 21764 /F; echo '\n'@", True),
    ("a Bash here-string-shaped text keeps its kill", "Bash", HERE_DATA, True),
]


@pytest.mark.parametrize("label,tool,command,denied", HERE_STRINGS, ids=[r[0] for r in HERE_STRINGS])
def test_a_powershell_here_string(label, tool, command, denied):
    got = bash(command, tool=tool)
    assert got.denied == denied, got.reason[:200]
