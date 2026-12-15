#!/usr/bin/env python3
"""Proof: a harness process that holds no console must still start its children.

A process started from a backgrounded shell or detached with no console holds INVALID_HANDLE_VALUE in its Win32
stdin standard handle. `subprocess` passes that handle to `CreateProcess` whenever any std handle is redirected
and stdin is unnamed, and `CreateProcess` refuses it with `[WinError 6] The handle is invalid`. Each spawn in
`.claude/hooks`, `.claude/tools` and `.claude/scripts` that redirects output therefore names its stdin
(`stdin=` or `input=`); pytest's conftest patches `Popen` in tests, so only a fresh child sees the failure.

Cases:
- lint: no spawn call in those three folders redirects stdout or stderr (or `capture_output`, `check_output`,
  `os.popen`) and leaves stdin unnamed, so a new spawn written the old way fails here, not on a user's machine;
- behaviour (win32): helpers from each folder, run in a child whose stdin handle is planted invalid, still spawn.

    python3 .claude/tests/test_spawn_stdin.py
"""
import ast
import os
import subprocess
import sys
import textwrap

CLAUDE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOTS = ("hooks", "tools", "scripts")
SPAWNERS = {"run", "Popen", "call", "check_call", "check_output"}
ALWAYS_REDIRECTS = {"check_output"}


def _spawn_name(call):
    """`run`/`Popen`/... for a `subprocess.<name>(...)` or bare `Popen(...)` call, `popen` for `os.popen`."""
    func = call.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if func.value.id == "subprocess" and func.attr in SPAWNERS:
            return func.attr
        if func.value.id == "os" and func.attr == "popen":
            return "popen"
    if isinstance(func, ast.Name) and func.id == "Popen":
        return "Popen"
    return None


def exposed_in(tree):
    """(line, name) for each spawn in `tree` that redirects output, or has output redirected for it, with stdin unnamed."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not (spawner := _spawn_name(node)):
            continue
        keys = {kw.arg for kw in node.keywords}
        if None in keys:  # a `**options` forward: the caller's keywords are out of sight here
            continue
        redirects = spawner in ALWAYS_REDIRECTS or spawner == "popen" \
            or bool(keys & {"stdout", "stderr", "capture_output"})
        if redirects and not keys & {"stdin", "input"}:
            found.append((node.lineno, spawner))
    return found


def exposed_spawns():
    """(path, line, name) for each exposed spawn under ROOTS, minus the files another job owns this round."""
    found = []
    for root in ROOTS:
        for folder, dirs, files in os.walk(os.path.join(CLAUDE_DIR, root)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, CLAUDE_DIR).replace(os.sep, "/")
                with open(path, encoding="utf-8", errors="replace") as fh:
                    found += [(rel, line, spawner) for line, spawner in exposed_in(ast.parse(fh.read(), path))]
    return sorted(found)


PLANTED = (
    ("subprocess.run(['git'], capture_output=True)", 1),
    ("subprocess.Popen(['git'], stdout=subprocess.PIPE)", 1),
    ("subprocess.check_output(['git'])", 1),
    ("os.popen('git status')", 1),
    ("Popen(['git'], stderr=f)", 1),
    ("subprocess.run(['git'], capture_output=True, stdin=subprocess.DEVNULL)", 0),
    ("subprocess.run(['git'], capture_output=True, input=b'')", 0),
    ("subprocess.run(['git'])", 0),
    ("subprocess.run(['git'], cwd='.')", 0),
    ("subprocess.run(['git'], capture_output=True, **options)", 0),
    ("other.run(['git'], capture_output=True)", 0),
)


def planted_failures():
    return ["lint on %r found %d, expected %d" % (src, len(got), want)
            for src, want in PLANTED if len(got := exposed_in(ast.parse(src))) != want]


PROBES = {
    "hooks/_git_run.run": ("hooks", "import _git_run; r = _git_run.run(['--version']); print(r.returncode, r.text)"),
    "tools/dispatch_result._git": ("tools", "import dispatch_result as m; print(m._git('.', '--version'))"),
    "tools/delegate_prepare._git": ("tools", "import delegate_prepare as m; print(m._git('.', '--version'))"),
    "tools/reach_run.git_lines": ("tools", "import reach_run as m; print(m.git_lines('--version'))"),
}


def probe_with_invalid_stdin(folder, body):
    """(returncode, stdout, stderr) of a fresh interpreter that plants an invalid stdin handle, then runs `body`."""
    code = textwrap.dedent("""
        import ctypes, sys
        ctypes.windll.kernel32.SetStdHandle(-10 & 0xFFFFFFFF, ctypes.c_void_p(-1))
        sys.path.insert(0, %r)
        %s
    """) % (os.path.join(CLAUDE_DIR, folder), body)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          cwd=CLAUDE_DIR, timeout=60)
    return done.returncode, done.stdout, done.stderr


def main():
    failures = planted_failures()
    exposed = exposed_spawns()
    if exposed:
        failures.append("%d spawn(s) redirect output and leave stdin unnamed (add stdin=subprocess.DEVNULL):\n    "
                        % len(exposed) + "\n    ".join("%s:%d %s" % row for row in exposed))
    if sys.platform == "win32":
        for label, (folder, body) in PROBES.items():
            rc, out, err = probe_with_invalid_stdin(folder, body)
            if rc != 0 or "git version" not in out:
                failures.append("%s under an invalid stdin handle: rc %s, out %r, err %r"
                                % (label, rc, out[:120], err.strip().splitlines()[-1:] or ""))
    print("\n%d failure(s)" % len(failures) if failures else "all ok")
    for f in failures:
        print("  " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
