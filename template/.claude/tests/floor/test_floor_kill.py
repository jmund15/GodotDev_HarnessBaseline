"""Process stops, TaskStop and terminal-window closes: every case of v1's `test_kill_guard.py` (byte-identical in
both repos) as a row through `_floor.decide`.

PID resolution is planted (`kill_guard.commandline`), and name kills read a planted process table
(`KILL_GUARD_PROCESS_TABLE`), so no row reads the live machine.
"""
import json
import os
from pathlib import Path

import pytest

import kill_guard as kg
from case import bash, decide, derived, taskstop

FAKE = {
    "21764": "python3 tools/regression_gate_poll.py --live|python.exe",
    "9001": "grep -rl claude-gpt /c/Users/<user>/|grep.exe",
    "9002": "node C:/Users/<user>/AppData/.../semantic-search/server.js|node.exe",
    "9003": "claude.exe --resume|claude.exe",
    "9004": "pwsh -File .claude/scripts/gate_chain.ps1|pwsh.exe",
    "9005": "",
    "9010": "python3 .claude/tools/lf_normalize.py|python.exe",
    "9011": "bash C:/Users/<user>/Game_Dev/BenchmarkArms/logs/x/run_grid.snapshot.20260915T161253Z.sh x sol:1|bash.exe",
    # v1's sidecar layer (test_kill_guard.py's FAKE rows): its fan-out and launcher children are billed arms.
    "9012": "python3 .claude/tools/sidecar_fanout.py .claude/scratch/jobs.json --compare|python.exe",
    "53236": "C:/Program Files/Git/bin/bash.exe .claude/scripts/codex_proxy_sidecar.sh -m luna|bash.exe",
    "9006": 'python3 -c "import time; time.sleep(600)  # sidecar_launch.py"|python3.exe',
    "9007": "python3 .claude/tools/sidecar_launch.py --job x|python3.exe",
    "9008": "bash .claude/scripts/watch_sidecar.sh|bash.exe",
    "9013": "python3 .claude/scripts/harness_tests.py --close|python.exe",
}
REAL_COMMANDLINE = kg.commandline


@pytest.fixture(autouse=True)
def planted(tmp_path, monkeypatch, project_values):
    monkeypatch.setattr(kg, "commandline", lambda pid, msys_first=False, deadline=None: FAKE.get(pid))
    empty = tmp_path / "empty_table.json"
    empty.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("KILL_GUARD_PROCESS_TABLE", str(empty))
    monkeypatch.delenv("HARNESS_ALLOW_KILL", raising=False)
    return tmp_path


def reason(command, cwd=None):
    got = bash(command, cwd)
    return got.reason if got.denied else None


# --- pid kills ---------------------------------------------------------------------------------------------------
PID_DENIED = [
    ("the incident's form (MSYS_NO_PATHCONV taskkill) on a gate run", "MSYS_NO_PATHCONV=1 taskkill /PID 21764 /T /F", "gate"),
    ("a peer Claude session", "taskkill /PID 9003 /F", "possibly a peer"),
    ("a gate run", "taskkill /PID 9004 /F", "gate"),
    ("an unresolvable pid fails closed", "taskkill /PID 4242 /T /F", "could not resolve"),
    ("an already-gone pid is stale", "taskkill /PID 9005 /F", "no such process"),
    ("posix kill <pid>", "kill -9 21764", "BLOCKED"),
    ("the refusal points at KillShell/TaskStop", "taskkill /PID 21764 /F", "KillShell"),
    ("a benchmark grid by pid", "taskkill /PID 9011 /T /F", "benchmark grid"),
    ("a heredoc fed to bash is code", "bash <<'EOF'\nkill 21764\nEOF", "BLOCKED"),
    ("a heredoc fed to sh is code", "sh - <<EOF\nkill 21764\nEOF", "BLOCKED"),
    ("an inline bash program is code", "bash -c 'kill 21764'", "BLOCKED"),
    ("a real kill beside kill -0", "kill -0 21764 || kill 21764", "BLOCKED"),
    ("bypass names another pid", "HARNESS_ALLOW_KILL=9001 taskkill /PID 21764 /T /F", "BLOCKED"),
] + [("the bypass named only as data: " + label, c, "BLOCKED") for label, c in (
    ("a heredoc body", "cat <<EOF\nHARNESS_ALLOW_KILL=21764\nEOF\ntaskkill /PID 21764 /F"),
    ("a quoted argument", 'echo "HARNESS_ALLOW_KILL=21764"; taskkill /PID 21764 /F'),
    ("a comment", "taskkill /PID 21764 /F # HARNESS_ALLOW_KILL=21764"),
    ("an argument of another command", "env | grep HARNESS_ALLOW_KILL=21764; taskkill /PID 21764 /F"),
    ("a python program", "python3 -c 'HARNESS_ALLOW_KILL=21764' && taskkill /PID 21764 /F"),
)] + [("no prefix of a command: " + label, c, "BLOCKED") for label, c in (
    ("an export", "export HARNESS_ALLOW_KILL=21764; taskkill /PID 21764 /F"),
    ("a bare assignment", "HARNESS_ALLOW_KILL=21764; taskkill /PID 21764 /F"),
    ("a quoted value", 'HARNESS_ALLOW_KILL="21764" taskkill /PID 21764 /F'),
)] + [("a kill after a quote, backtick or paren: " + c, c, "BLOCKED") for c in (
    'sh -c "kill 21764"', "echo `kill 21764`", "x=$(kill 21764)", "(kill -9 21764)", 'echo "$(kill 21764)"',
    "bash -lc 'sleep 1; kill 21764'")] + [("a quoted kill a code reader runs: " + c, c, "BLOCKED") for c in (
    'eval "kill 21764"', "eval 'sleep 1; kill 21764'", 'watch -n 5 "kill 21764"', 'su -c "kill 21764"',
    'su root -c "kill 21764"', 'flock /tmp/x.lock -c "kill 21764"', "script -q -c 'kill 21764' /dev/null")] + [
    ("a kill in a spelling kill or taskkill accepts: " + c, c, "21764") for c in (
        "kill -s KILL 21764", "kill -- 21764", "kill -9 -- 21764", "kill 9001 21764", "kill -9 9001 21764",
        "/bin/kill 21764", "\\kill 21764", '"kill" 21764', "taskkill /Pid 21764", "taskkill -pid 21764")]
PID_ALLOWED = [
    ("a heredoc fed to python is data", "python3 - <<'EOF'\nkill 21764\ntaskkill /PID 21764 /T /F\npkill -f regression_gate_poll\nEOF"),
    ("a heredoc fed to cat is data", "cat > notes.md <<'EOF'\nkill 21764\ntaskkill /PID 21764 /T /F\npkill -f regression_gate_poll\nEOF"),
    ("a heredoc fed to python -c is data",
     "python3 -c \"print(1)\" <<'EOF'\nkill 21764\ntaskkill /PID 21764 /T /F\npkill -f regression_gate_poll\nEOF"),
    ("an inline python program is data", "python3 -c 'import os; print(\"kill 21764\")'"),
    ("a signal to the shell's own pid", "bash -c 'trap \"cd /\" USR1; cd /tmp; kill -USR1 $$; pwd'"),
    ("a signal to $BASHPID", "kill -USR1 $BASHPID"),
    ("kill -0 sends no signal", "kill -0 21764"),
    ("kill -0 inside bash -lc", "bash -lc 'kill -0 21764 2>/dev/null'"),
    ("a quoted mention: echo", 'echo "kill 21764"'),
    ("a quoted mention: echo single", "echo 'kill 21764 now'"),
    ("a quoted mention: commit message", 'git commit -q -m "kill 21764 left a seat running"'),
    ("the stray grep I meant", "MSYS_NO_PATHCONV=1 taskkill /PID 9001 /T /F"),
    ("an unrelated node server", "taskkill /PID 9002 /F"),
    ("no kill in the command", "git status && echo taskkilled"),
    ("a .claude/ path is not a Claude session", "taskkill /PID 9010 /F"),
    ("the bypass covers the pid it names", "HARNESS_ALLOW_KILL=21764 taskkill /PID 21764 /T /F"),
    ("the bypass inside a shell body", "bash -c 'HARNESS_ALLOW_KILL=21764 taskkill /PID 21764 /F'"),
    ("the bypass prefixing one kill covers it in a chain", "ls && HARNESS_ALLOW_KILL=21764 kill 21764"),
]


@pytest.mark.parametrize("label,command,token", PID_DENIED, ids=[r[0] for r in PID_DENIED])
def test_pid_kill_denied(label, command, token):
    got = reason(command)
    assert got is not None and token.lower() in got.lower()


@pytest.mark.parametrize("label,command", PID_ALLOWED, ids=[r[0] for r in PID_ALLOWED])
def test_pid_kill_allowed(label, command):
    assert bash(command).kind == "allow"


def test_unverified_target_deny_cites_shell_discipline_and_the_reaper(monkeypatch):
    monkeypatch.setattr(kg, "commandline", lambda *a, **k: None)
    got = reason("taskkill /PID 4242 /T /F")
    assert "CLAUDE.core.md §Shell Discipline" in got and "python3 .claude/tools/reap.py --help" in got


def test_several_pids_are_each_checked():
    got = reason("taskkill /PID 9001 /F && taskkill /PID 21764 /F")
    assert "21764" in got and "9001" not in got


PS_SAMPLE = ("      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"
             "   874263       1  874240      10924  ?         197608 12:09:15 /usr/bin/bash\n")


def test_msys_pid_maps_to_its_winpid():
    assert kg._winpid_from_ps(PS_SAMPLE, "874263") == "10924"
    assert kg._winpid_from_ps(PS_SAMPLE, "999") is None and kg._winpid_from_ps("", "874263") is None


def test_git_bash_kill_resolves_the_msys_pid_first(monkeypatch):
    table = {"4242": "bash .claude/scripts/deepseek_sidecar.sh -m flash|bash.exe", "777": "notepad.exe|notepad.exe"}
    monkeypatch.setattr(kg, "_win_commandline", lambda pid: table.get(pid, ""))
    monkeypatch.setattr(kg, "_ps_winpid", lambda pid: "4242" if pid == "777" else None)
    assert kg.pid_forms("kill 777") == [("777", True)]
    assert "sidecar" in (REAL_COMMANDLINE("777", msys_first=True) or "")
    assert (REAL_COMMANDLINE("777") or "").startswith("notepad")
    assert kg.pid_forms("taskkill /PID 9001 /T /F") == [("9001", False)]


def test_exhausted_budget_resolves_nothing(monkeypatch):
    monkeypatch.setattr(kg, "_win_commandline", lambda pid: "notepad.exe|notepad.exe")
    monkeypatch.setattr(kg, "_ps_winpid", lambda pid: None)
    assert REAL_COMMANDLINE("777", deadline=kg._now() - 1) is None


# --- name and pattern kills against a planted table -------------------------------------------------------------
NAMED_ROWS = (
    (100, "claude.exe", "C:/Tools/claude.exe --resume"),
    (101, "python.exe", "python3 tools/regression_gate_poll.py --live"),
    (102, "pwsh.exe", "pwsh -File .claude/scripts/gate_chain.ps1"),
    (103, "node.exe", "node C:/srv/app/server.js"),
    (104, "python.exe", "python3 -m http.server 8000"),
    (105, "grep.exe", "grep -rl foo ."),
    (106, "bash.exe", "bash C:/repo/.claude/scripts/deepseek_sidecar.sh -m flash -f brief.txt"),
    (107, "python.exe", "python3 .claude/tools/sidecar_fanout.py jobs.json --compare"),
)


@pytest.fixture
def named(planted, monkeypatch):
    path = planted / "named.json"
    path.write_text(json.dumps({str(p): {"pid": p, "ppid": 1, "name": n, "cmd": c} for p, n, c in NAMED_ROWS}),
                    encoding="utf-8")
    monkeypatch.setenv("KILL_GUARD_PROCESS_TABLE", str(path))
    return path


NAME_KILLS_DENIED = {
    "pkill -f <pattern>": "pkill -f regression_gate_poll",
    "pkill <name>": "pkill claude",
    "pkill python (one of two matches protected)": "pkill python",
    "pkill with a combined flag cluster": "pkill -9 -fx 'python3 tools/regression_gate_poll.py --live'",
    "killall <name>": "killall claude",
    "taskkill /IM": "taskkill /IM claude.exe /F",
    "taskkill //IM (MSYS escape)": "taskkill //IM claude.exe //F",
    "taskkill /FI IMAGENAME": "taskkill /FI \"IMAGENAME eq claude.exe\" /F",
    "taskkill /FI WINDOWTITLE (unresolvable)": "taskkill /FI \"WINDOWTITLE eq build*\" /F",
    "Stop-Process -Name": "Stop-Process -Name claude -Force",
    "Stop-Process -Name list with a wildcard": "Stop-Process -Name 'node','clau*' -Force",
    "Stop-Process -Id": "Stop-Process -Id 100 -Force",
    "Get-Process <n> | Stop-Process (top level)": "Get-Process claude | Stop-Process -Force",
    "Get-Process <n> | Stop-Process (quoted payload)": "powershell -Command \"Get-Process claude | Stop-Process -Force\"",
    "Get-Process | Where-Object | Stop-Process (unresolvable)":
        "Get-Process | Where-Object { $_.CPU -gt 5 } | Stop-Process",
    "wmic name delete": "wmic process where \"name='claude.exe'\" delete",
    "wmic commandline like call terminate": "wmic process where \"commandline like '%regression_gate_poll%'\" call terminate",
    "Win32_Process Terminate": "Get-CimInstance Win32_Process -Filter \"name='claude.exe'\" | Invoke-CimMethod -MethodName Terminate",
    "kill $(pgrep -f <pattern>)": "kill $(pgrep -f regression_gate_poll)",
    "pgrep | xargs kill": "pgrep -f regression_gate_poll | xargs kill -9",
    "kill $(pidof <name>)": "kill -9 $(pidof claude)",
    "a pkill inside bash -c, after other text": "bash -c \"echo go; pkill -f claude; true\"",
    "a pkill after env assignments": "FOO=1 pkill claude",
    "HARNESS_ALLOW_KILL does not cover a name kill": "HARNESS_ALLOW_KILL=100 pkill claude",
    "pkill with an invalid regex fails closed": "pkill -f '('",
    "pkill with no pattern fails closed": "pkill -9",
    "taskkill -im": "taskkill -im claude.exe",
    "taskkill -IM after /F": "taskkill /F -IM claude.exe",
    "killall --regexp": "killall --regexp claud",
    "killall --regex (a unique prefix)": "killall --regex claud",
    "a pkill behind timeout": "timeout 5 pkill claude",
    "a sidecar launcher by its bash image": "taskkill /IM bash.exe /F",
    "a sidecar launcher by pattern": "pkill -f deepseek_sidecar.sh",
    "a sidecar fan-out by pattern": "pkill -f sidecar_fanout",
    # A quoted spelling runs the same program and names the same class, so it meets the same check.
    "Win32_Process Terminate, respelled": "Get-CimInstance Win32_Pro''cess -Filter \"name='claude.exe'\" "
                                          "| Invoke-CimMethod -MethodName Termi''nate",
    "pkill, respelled": "pk\"\"ill claude",
    "Stop-Process -Name, respelled": "Stop-Pro''cess -Name claude -Force",
    # A file the command writes and runs is read as its own code: a pid it reads from elsewhere is unnamed.
    "a written script's kill of a pid it reads": "printf 'wpid=$(cat f)\\nkill \"$wpid\"\\n' > s.sh; bash s.sh",
    "a bash -c body's kill of a pid it reads": "bash -c 'wpid=$(cat f); kill \"$wpid\"'",
    "a heredoc a shell reads kills a pid it reads": "bash <<'EOF'\nP=$(cat f)\nkill $P\nEOF",
    "an eval body kills a pid it reads": "eval 'P=$(cat f); kill $P'",
    "a substitution kills a pid it reads after the shell's job alias": "sleep 9 & P=$!; echo $(P=$(cat f); kill $P)",
}
NAME_KILLS_ALLOWED = {
    "pkill -f of an unprotected pattern": "pkill -f http.server",
    "pkill of an unprotected name": "pkill node",
    "killall of an unprotected name": "killall node",
    "taskkill /IM of an unprotected image": "taskkill /IM node.exe /F",
    "Stop-Process -Name of an unprotected name": "Stop-Process -Name node -Force",
    "Get-Process <n> | Stop-Process, unprotected": "Get-Process node | Stop-Process",
    "wmic of an unprotected name": "wmic process where \"name='node.exe'\" delete",
    "a name that matches nothing": "pkill -f nothing_runs_this",
    "pgrep alone is a read": "pgrep -f regression_gate_poll",
    "the reaper": "python3 .claude/tools/reap.py --help",
    "grep for the word": "grep pkill notes.md",
    "echo of a taskkill line": "echo taskkill /IM claude.exe",
    "a commit message that mentions pkill": "git commit -m \"document pkill handling\"",
    "kill of a shell job": "sleep 100 & kill $!",
    "a written script's kill of its own job": "printf 'sleep 100 &\\nwpid=$!\\nkill \"$wpid\"\\n' > s.sh; bash s.sh",
    "a heredoc-written script's kill of its own job": "cat > s.sh <<'EOF'\nsleep 100 &\nwpid=$!\nkill \"$wpid\"\nEOF\n"
                                                      "bash s.sh",
    "a bash -c body's kill of its own job": "bash -c 'sleep 100 & wpid=$!; kill \"$wpid\"'",
    # F5: the same job kill in a body that shares or copies the shell (a heredoc or stdin a shell reads, `eval`, a
    # sourced file, a substitution)
    "a heredoc a shell reads kills its own job": "bash <<'EOF'\nsleep 100 &\nP=$!\nkill $P\nEOF",
    "a script on stdin kills its own job": "printf 'sleep 100 &\\nP=$!\\nkill $P\\n' > s.sh; bash < s.sh",
    "a pipe a shell reads kills its own job": "echo 'sleep 100 & P=$!; kill $P' | bash",
    "an eval body kills its own job": "eval 'sleep 100 & P=$!; kill $P'",
    "a sourced written file kills its own job": "printf 'sleep 100 &\\nP=$!\\nkill $P\\n' > s.sh; . ./s.sh",
    "a substitution kills its own job": "echo $(sleep 100 & P=$!; kill $P)",
    "an inline python probe quoting a Win32_Process terminate command":
        "python3 -c 'print(\"Get-CimInstance Win32_Process | Invoke-CimMethod -MethodName Terminate\")'",
}


@pytest.mark.parametrize("label", list(NAME_KILLS_DENIED))
def test_name_kill_denied(named, label):
    got = reason(NAME_KILLS_DENIED[label])
    assert got is not None and "BLOCKED kill" in got


@pytest.mark.parametrize("label", list(NAME_KILLS_ALLOWED))
def test_name_kill_allowed(named, label):
    assert bash(NAME_KILLS_ALLOWED[label]).kind == "allow"


def test_name_kill_with_an_unreadable_table_fails_closed(planted, monkeypatch):
    monkeypatch.setenv("KILL_GUARD_PROCESS_TABLE", str(planted / "no_such_table.json"))
    assert "cannot read" in (reason("pkill node") or "")
    assert bash("pgrep node").kind == "allow"


def test_name_kill_deny_names_the_protected_match_and_the_reaper(named):
    got = reason("pkill claude")
    assert "PID 100" in got and "reap.py" in got and "PID 103" not in got


# --- a kill an inline Python program launches --------------------------------------------------------
CIM_KILL = "Get-CimInstance Win32_Process | Invoke-CimMethod -MethodName Terminate"
LAUNCHED_DENIED = {
    "subprocess runs a CIM terminate": "python3 -c \"import subprocess; subprocess.run(['powershell','-Command',"
                                           "'%s'])\"" % CIM_KILL,
    "a CIM terminate bound to a name first": "python3 -c \"import subprocess; ps = '%s'; "
                                             "subprocess.run(['pwsh', '-Command', ps])\"" % CIM_KILL,
    "os.system taskkill": "python3 -c \"import os; os.system('taskkill /F /IM claude.exe')\"",
    "subprocess pkill argv": "python3 -c \"import subprocess; subprocess.run(['pkill', 'claude'])\"",
    "a shell string under an alias": "py -c \"import subprocess as sp; sp.check_output('pkill -f regression_gate_poll', "
                                     "shell=True)\"",
    "an imported function, clustered -c": "python3 -Ic \"from os import system as s; s('killall claude')\"",
    "__import__": "python3 -c \"__import__('os').popen('pkill claude')\"",
    "getoutput": "python3 -c \"import subprocess; subprocess.getoutput('pkill claude')\"",
    "a heredoc program": "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['pkill', 'claude'])\nEOF",
    "a piped heredoc program": "cat <<'EOF' | python3\nimport os\nos.system('pkill claude')\nEOF",
    "a program a launched shell runs": "bash -c \"python3 -c 'import os; os.system(\\\"pkill claude\\\")'\"",
    "a kill by pid": "python3 -c \"import os; os.system('taskkill /F /PID 21764')\"",
    "a kill of an unnamed pid": "python3 -c \"import os; os.system('kill $SERVER')\"",
}
LAUNCHED_ALLOWED = {
    "kill text fed to a lexer": "python3 -c \"from _shell_lex import lex; lex('taskkill /F /IM claude.exe'); "
                                "lex('pkill claude'); lex('%s')\"" % CIM_KILL,
    "kill text as a launched tool's input": "python3 -c \"import subprocess; subprocess.run(['python3', 'guard.py'], "
                                            "input='pkill claude')\"",
    "a launched search for the word": "python3 -c \"import subprocess; subprocess.run(['grep', 'pkill', 'notes.md'])\"",
    "a launched echo": "python3 -c \"import os; os.system('echo taskkill /IM claude.exe')\"",
    "a launched kill of nothing protected": "python3 -c \"import subprocess; "
                                            "subprocess.run(['pkill', '-f', 'nothing_runs_this'])\"",
    "a name bound twice is unread": "python3 -c \"import os; c = 'pkill claude'; c = 'ls'; os.system(c)\"",
    "the reaper, launched": "python3 -c \"import subprocess; "
                            "subprocess.run(['python3', '.claude/tools/reap.py', '--help'])\"",
    "a heredoc a script reads": "python3 safe.py <<'EOF'\nimport os\nos.system('pkill claude')\nEOF",
}


@pytest.mark.parametrize("label", list(LAUNCHED_DENIED))
def test_a_launched_kill_is_denied(named, label):
    got = reason(LAUNCHED_DENIED[label])
    assert got is not None and "BLOCKED kill" in got
    import pre_bash_dispatch
    assert pre_bash_dispatch._stops(LAUNCHED_DENIED[label], None)


@pytest.mark.parametrize("label", list(LAUNCHED_ALLOWED))
def test_kill_text_a_program_only_holds_is_allowed(named, label):
    assert bash(LAUNCHED_ALLOWED[label]).kind == "allow"

# --- terminal-window close ---------------------------------------------------------------------------------------
WINDOW_CLOSERS = {
    "a SendMessageTimeout SC_CLOSE sweep": 'python3 - <<EOF\nu.SendMessageTimeoutW(h, 0x112, 0xF060, 0, 2, 2000, None)\nEOF',
    "a PostMessage WM_CLOSE": "powershell -Command \"[W]::PostMessage($h, 0x10, 0, 0)\"",
    "CloseMainWindow": "powershell -Command \"Get-Process python | ForEach-Object { $_.CloseMainWindow() }\"",
    "Stop-Process -Name WindowsTerminal": "powershell -Command \"Stop-Process -Name WindowsTerminal -Force\"",
    "taskkill /IM WindowsTerminal.exe": "taskkill /IM WindowsTerminal.exe /F",
    "Get-Process piped to Stop-Process": "powershell -Command \"Get-Process OpenConsole | Stop-Process\"",
}
WINDOW_DENIED = list(WINDOW_CLOSERS.values()) + [
    "HARNESS_ALLOW_WINDOW_CLOSE=mine " + WINDOW_CLOSERS["taskkill /IM WindowsTerminal.exe"],
    "HARNESS_ALLOW_WINDOW_CLOSE=mine " + WINDOW_CLOSERS["CloseMainWindow"],
    "HARNESS_ALLOW_WINDOW_CLOSE='quoted reason' powershell -Command \"Stop-Process -Name WindowsTerminal\"",
    'cat $(powershell -c "(Get-Process WindowsTerminal).CloseMainWindow()")',
    'cat "$(powershell -Command \'Stop-Process -Name WindowsTerminal\')"',
    'cat `powershell -c "Stop-Process -Name WindowsTerminal"`',
    'cat "`powershell -c \'Stop-Process -Name WindowsTerminal\'`"',
    'cat "$(cat "$(powershell -c \'Stop-Process -Name WindowsTerminal\')")"',
    "git -c alias.x='!powershell -c \"Stop-Process -Name WindowsTerminal\"' x",
    "sed '1e powershell -c \"Stop-Process -Name WindowsTerminal\"' input.txt",
    "Get-Process WindowsTerminal | Stop-Process",
    "cat $(powershell -c (Get-Process WindowsTerminal).CloseMainWindow())",
    "grep -n WM_CLOSE x.py; " + WINDOW_CLOSERS["Stop-Process -Name WindowsTerminal"],
    "HARNESS_ALLOW_WINDOW_CLOSE=x taskkill /IM WindowsTerminal.exe /F",
    "taskkill -im WindowsTerminal.exe /F",
    "powershell -Command \"Stop-Process -n WindowsTerminal\"",
    "powershell -Command \"Stop-Process -ProcessName WindowsTerminal\"",
]
WINDOW_ALLOWED = [
    "powershell -Command \"Get-Process WindowsTerminal | Select-Object Id,MainWindowTitle\"",
    "taskkill /PID 9001 /T /F", "python3 .claude/tests/test_kill_guard.py", "git log --oneline -5",
    'grep -E "CloseMainWindow|WM_CLOSE" .claude/hooks/kill_guard.py',
    "grep -n 'foo; WM_CLOSE' .claude/hooks/kill_guard.py",
    "grep -n '$(powershell -c CloseMainWindow)' x.py",
    "grep -n '`powershell -c CloseMainWindow`' x.py",
    'grep -n "foo; WM_CLOSE" x.py | head -5',
    'grep -n "CloseMainWindow\\\"|WM_CLOSE" x.py',
    "grep -n 'CloseMainWindow' .claude/hooks/kill_guard.py",
]


@pytest.mark.parametrize("command", WINDOW_DENIED)
def test_window_close_denied(command):
    got = reason(command)
    assert got is not None and "Ask the owner" in got and "HARNESS_ALLOW_WINDOW_CLOSE" not in got.split("\n")[-1]


@pytest.mark.parametrize("command", WINDOW_ALLOWED)
def test_window_close_allowed(command):
    assert bash(command).kind == "allow"


def test_rm_is_not_a_reader_stage():
    assert "rm" not in kg.READ_ONLY_VERBS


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


RUNNING_LAUNCHES = {
    "a poll loop": ("while :; do grep -q DONE grid.log && exit 0; sleep 120; done", "Bash", "allow"),
    "a billed sidecar launch": ("bash .claude/scripts/deepseek_sidecar.sh -m flash -f brief.txt", "Bash", "ask"),
    "a harness proof run": ("python3 .claude/scripts/harness_tests.py --close", "Bash", "allow"),
    "a benchmark grid": ("bash .claude/scripts/benchmark_campaign/run_grid.sh deepseek-v41-flash flash:1", "Bash",
                         "allow"),
    "a gate run": ("pwsh -File .claude/scripts/gate_chain.ps1", "Bash", "allow"),
    "a Monitor poll loop": ("while true; do grep -E '^VERDICT=' gate.out && break; sleep 10; done", "Monitor", "allow"),
    "an Agent": ("sleep 60", "Agent", "ask"),
    # v1 test_conformance_j6.py: a mention of the fan-out tool is no launch of it; running it, bare or in a launcher
    # body, is paid work.
    "a wait on a fan-out record": ("until test -s .claude/scratch/sidecar_fanout.py/out/a.record.json; do sleep 60; "
                                   "done", "Bash", "allow"),
    "a printf naming the fan-out tool": ("printf '%s' '.claude/tools/sidecar_fanout.py'", "Bash", "allow"),
    "a fan-out run": ("python3 .claude/tools/sidecar_fanout.py jobs.json", "Bash", "ask"),
    "a fan-out run in a launcher body": ("bash -c 'python3 .claude/tools/sidecar_fanout.py jobs.json'", "Bash", "ask"),
}


@pytest.mark.parametrize("label", list(RUNNING_LAUNCHES))
def test_taskstop_of_an_own_running_launch(tmp_path, label):
    command, tool, kind = RUNNING_LAUNCHES[label]
    task = "own%d" % len(label)
    assert stop(tmp_path, _launch_rows(task, command, name=tool), task).kind == kind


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


# --- project values add to the shared rows -------------------------------------------------------------
def test_a_gate_run_stays_protected_without_a_project_row(named, project_values):
    """v1's shared rows (`kill_guard.PROTECTED`) name the gate, test, proxy and grid runs; a project row only adds."""
    assert "BLOCKED kill" in reason("pkill -f regression_gate_poll")
    project_values({"protected": [], "router_entrypoints": []})
    assert "BLOCKED kill" in reason("pkill -f regression_gate_poll")


def test_a_project_row_protects_a_process_the_shared_rows_do_not_name(named, project_values):
    assert bash("pkill -f http.server").kind == "allow"
    project_values({"protected": [{"pattern": r"http\.server", "why": "a planted project server"}]})
    assert "planted project server" in reason("pkill -f http.server")


def test_a_malformed_protected_row_is_skipped_and_the_rest_still_deny(named, project_values):
    project_values({"protected": [{"pattern": "(", "why": "bad regex"}, "not a row",
                                  {"pattern": "gate_chain", "why": "a gate run"}]})
    assert "BLOCKED kill" in reason("pkill -f gate_chain")


# --- the floor's stop words cover every form kill_guard denies (F37) ---------------------------------------------
def _denied_forms():
    forms = [f for _, f, _ in PID_DENIED] + list(NAME_KILLS_DENIED.values())
    return forms + ["Get-CimInstance Win32_Process | Remove-CimInstance", "Get-WmiObject Win32_Process | Remove-WmiObject",
                    "Get-CimInstance -ClassName win32_process -Filter \"name='x'\" | Remove-CimInstance"]


@pytest.mark.parametrize("command", _denied_forms())
def test_every_denied_stop_form_is_selected_by_the_floors_stop_words(command):
    """Loss case: a kill_guard that fails to import fails open on a stop form the floor's matcher does not select."""
    import pre_bash_dispatch
    assert pre_bash_dispatch._stops(command, None), command


@pytest.mark.parametrize("command", ["Get-CimInstance Win32_Process | Remove-CimInstance",
                                     "Get-WmiObject Win32_Process | Remove-WmiObject"])
def test_with_kill_guard_unimportable_a_cim_or_wmi_removal_denies(command, monkeypatch):
    import pre_bash_dispatch as d
    stub = d._floor_stub("kill_guard", "ImportError: planted", d._stops, "stop/kill check")
    monkeypatch.setattr(d, "HOOKS", tuple((stub, a) if m.__name__ == "kill_guard" else (m, a) for m, a in d.HOOKS))
    assert bash(command, tool="PowerShell").denied


# --- v1's sidecar layer: its fan-out and launcher children are billed arms (test_kill_guard.py) ------------------
@pytest.mark.parametrize("command,token", [
    ("MSYS_NO_PATHCONV=1 taskkill /PID 9012 /T /F", "sidecar_fanout.py"),
    ("taskkill /PID 53236 /T /F", "launcher child"),
    ("taskkill /PID 9007 /F", "launcher child"),
    ("taskkill /PID 9008 /F", "launcher child"),
    ("taskkill /PID 9013 /F", "harness proof runner"),
], ids=["the incident: a sidecar fan-out", "a sidecar launcher child", "python running sidecar_launch.py",
        "a bash *_sidecar.sh script", "the harness proof runner"])
def test_a_sidecar_arm_by_pid_is_denied_and_named(command, token):
    got = reason(command)
    assert got and token in got, got


def test_the_fan_out_deny_says_its_arms_are_billed():
    assert "billed" in reason("taskkill /PID 9012 /T /F")


def test_a_plain_python_that_only_mentions_sidecar_launch_is_not_a_launcher_child():
    assert "BLOCKED" not in (reason("taskkill /PID 9006 /F") or "")


# --- a PowerShell here-string is data, unless a shell or Invoke-Expression reads it ---------------------------
HERE_DATA = "@'\nprint(\"don't fail\")\ntaskkill /PID 21764 /F\n'@ | python3 -"
HERE_STRINGS = [
    ("a here-string program that launches a kill", "PowerShell",
     "@'\nimport os\nos.system('taskkill /PID 21764 /F')\n'@ | python3 -", True),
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


@pytest.mark.parametrize("table,expected", [
    pytest.param({4242: {"cmd": "python server.py", "name": "python.exe"}}, "python server.py|python.exe", id="live"),
    pytest.param({4242: {"cmd": "", "name": "System"}}, "|System", id="live-unopenable"),
    pytest.param({}, "", id="gone"),
    pytest.param(OSError("planted"), None, id="unreadable")])
def test_the_pid_lookup_reads_the_one_process_table_reader(table, expected, monkeypatch):
    """A live pid is its command line and image; a gone one is "" and an unreadable table None (the caller denies)."""
    import _win_processes

    def planted(pids=None):
        if isinstance(table, OSError):
            raise table
        return table
    monkeypatch.setattr(_win_processes, "table", planted)
    assert kg._win_commandline("4242") == expected


@pytest.mark.parametrize("program", ["python3", "py", "python3.12", "/usr/bin/python3.12", "C:/Python312/python3.12.exe"])
def test_every_python_spelling_is_read_as_the_interpreter(program):
    """jD: one predicate (`_shell_lex.is_python`) decides it, so a versioned interpreter's inline kill is read, its
    launcher script is protected, and its `reap.py` call is the reaper's own."""
    import re
    code = "import subprocess; subprocess.run(['taskkill', '/F', '/IM', 'claude.exe'])"
    assert [label for label, _pred in kg._name_selectors(f'{program} -c "{code}"')] == ["taskkill /IM claude.exe"], \
        program
    launcher = f"{program} .claude/tools/sidecar_launch.py --job x"
    assert any(re.search(pattern, launcher) for pattern, _why in kg.PROTECTED), program
    assert kg._name_selectors(f"{program} .claude/tools/reap.py --help") == [], program
