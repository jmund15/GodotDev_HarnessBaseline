"""Shared cases for every PreToolUse guard that gates `git commit` through hooks/_git_commit.py.

A guard's own domain scan is its own proof; these cases prove the DETECTION half every guard
shares: a non-Bash tool is ignored, a `git commit` quoted inside a heredoc body does not fire,
and a real commit of a non-domain file in a clean temp repo passes. A guard that reads the staged
diff or index also gets a PLANTED violation: it must deny from the default index, and from another
index the command names (`GIT_INDEX_FILE=<f> git commit`, or an earlier `export`).

One template repository holding every guard's head files is built once per proof process; each case
resets by copying it with `_hook_call.copy_repo` and plants only its own state on the copy. The
decision cases run the guard in process through `_hook_call`; `cli_case` keeps one spawned run per
guard's own CLI.
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_call  # noqa: E402

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks")

# `head` is committed; `staged` is what the commit publishes. Every `head` here also lives in the
# template repository's base commit, so a case copies the template instead of building a repo.
PLANTED = {
    # One guard holds two registry checks, so its entry is a tuple of specs: an unregistered `prototypes/` path, then
    # a `// PROVISIONAL(<slug>)` marker with no registry row.
    "prototype_containment_guard.py": (
        {
            "head": {},
            "staged": {"prototypes/planted/scene.tscn": "[gd_scene format=3]\n"},
        },
        {
            "head": {},
            "staged": {"Game/Planted.cs": "// PROVISIONAL(planted-slug)\nclass Planted {}\n"},
        },
    ),
    "tres_script_strip_guard.py": {
        "head": {"Data/planted.tres": (
            '[gd_resource type="Resource" format=3]\n\next_resource/1\n'
            '[resource]\nscript = ExtResource("1_x")\n')},
        "staged": {"Data/planted.tres": '[gd_resource type="Resource" format=3]\n\n[resource]\n'},
    },
    "tres_nullstrip_guard.py": {
        "head": {"Game/Inv.cs": "public partial class Inv\n{\n    [Export] public int MaxSlots { get; set; } = 24;\n}\n",
                 "Game/inv.tscn": '[gd_scene format=3]\n\n[node name="Inv" type="Node"]\nMaxSlots = 24\n'},
        "staged": {"Game/inv.tscn": '[gd_scene format=3]\n\n[node name="Inv" type="Node"]\nMaxSlots = null\n'},
    },
}

_TEMPLATE = None
_HEAD = None
_STAGED = None


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _write_files(repo, files):
    for rel, content in files.items():
        full = os.path.join(repo, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)


def _head_files():
    """The union of every fixture's committed head content, read from both shared tables."""
    global _HEAD
    if _HEAD is None:
        from _merge_guard_cases import MERGE_PLANTED
        files = {"README.md": "seed\n"}
        for table in (PLANTED, MERGE_PLANTED):
            for specs in table.values():
                for spec in (specs,) if isinstance(specs, dict) else specs:
                    files.update(spec["head"])
        _HEAD = files
    return _HEAD


def base_template():
    """The one built repository: a commit holding every guard's head files. Built once per process."""
    global _TEMPLATE
    if _TEMPLATE is None:
        root = os.path.realpath(tempfile.mkdtemp(prefix="cg_base_"))
        atexit.register(shutil.rmtree, root, True)
        repo = os.path.join(root, "repo")
        os.makedirs(repo)
        _git(repo, "init", "-q")
        _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
        _git(repo, "config", "user.email", "t@t")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "commit.gpgsign", "false")
        _write_files(repo, _head_files())
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "seed")
        _TEMPLATE = repo
    return _TEMPLATE


def fresh_copy(template=None):
    """`dest` reset to a copy of the built repository `template` (default the base template), `.git` included."""
    dest = os.path.join(os.path.realpath(tempfile.mkdtemp(prefix="cg_case_")), "repo")
    _hook_call.copy_repo(template or base_template(), dest)
    return dest


def _setup_done():
    """`base_template` plus the staged README change the common cases commit."""
    global _STAGED
    if _STAGED is None:
        repo = fresh_copy()
        _write_files(repo, {"README.md": "seed\nmore\n"})
        _git(repo, "add", "README.md")
        _STAGED = repo
    return _STAGED


def _planted_cases(spec):
    control = fresh_copy()
    _write_files(control, spec["staged"])
    _git(control, "add", "-A")

    alt = fresh_copy()
    alt_index = os.path.join(alt, "alt.index").replace("\\", "/")
    alt_env = dict(os.environ, GIT_INDEX_FILE=alt_index)
    subprocess.run(["git", "read-tree", "HEAD"], cwd=alt, env=alt_env, check=True, capture_output=True)
    _write_files(alt, spec["staged"])
    subprocess.run(["git", "add", "--", *spec["staged"]], cwd=alt, env=alt_env, check=True,
                   capture_output=True)
    head = _head_files()
    for rel in spec["staged"]:  # the worktree returns to HEAD: only the other index holds the violation
        if rel in head:
            _write_files(alt, {rel: head[rel]})
        else:
            os.remove(os.path.join(alt, *rel.split("/")))

    def payload(repo, command):
        return {"tool_name": "Bash", "session_id": "s1", "cwd": repo, "tool_input": {"command": command}}

    def alt_case(label, command_format):
        repo = fresh_copy(alt)
        index = os.path.join(repo, "alt.index").replace("\\", "/")
        return (label, payload(repo, command_format % index), repo, "deny")

    return [
        ("a planted violation in the default index denies (control)",
         payload(control, "git commit -q -F m"), control, "deny"),
        alt_case("the same violation only in GIT_INDEX_FILE=<other index> denies",
                 "GIT_INDEX_FILE=%s git commit -q -F m"),
        alt_case("the same violation behind an earlier `export GIT_INDEX_FILE` denies",
                 "export GIT_INDEX_FILE=%s && git commit -q -F m"),
    ]


def _run(hook, payload, cwd):
    """Run `hook`'s own `--hook` main in process on `payload` from `cwd`; an installed copy in `cwd` serves first."""
    path = os.path.join(cwd, ".claude", "hooks", hook)
    if not os.path.exists(path):
        path = os.path.join(HOOKS, hook)
    code, out, err, _hso = _hook_call.call(path, json.dumps(payload), cwd=cwd, argv=["--hook"])
    # A crashed hook exits 1 with a traceback and the harness treats it as non-blocking —
    # the same silence as an allow. Name it, or a broken guard reads as a clean proof.
    if code not in (0, 2) or "Traceback (most recent call last)" in (err or ""):
        return "crash", ((out or "") + (err or ""))[-400:]
    denied = code == 2 or '"deny"' in (out or "")
    return "deny" if denied else "allow", ((out or "") + (err or ""))[-400:]


def cli_case(hook):
    """One spawned run of the guard's own `--hook` CLI: proves it imports, runs and exits 0 on a clean commit."""
    repo = fresh_copy(_setup_done())
    payload = {"tool_name": "Bash", "session_id": "s1", "cwd": repo,
               "tool_input": {"command": "git commit -q -F m -- README.md"}}
    r = subprocess.run([sys.executable, os.path.join(HOOKS, hook), "--hook"],
                       input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                       timeout=120, cwd=repo)
    ok = (r.returncode == 0 and "Traceback (most recent call last)" not in (r.stderr or "")
          and '"deny"' not in (r.stdout or ""))
    print("%-4s %s: CLI `--hook` run exits 0 on a clean non-domain commit" % ("ok" if ok else "FAIL", hook))
    if not ok:
        print("  FAIL %s CLI -> %r" % (hook, (r.stdout + r.stderr)[-300:]))
    return 0 if ok else 1


def run_for(hook):
    def common(label, tool_name, command):
        repo = fresh_copy(_setup_done())
        tool_input = {"file_path": "x"} if tool_name == "Read" else {"command": command}
        return (label, {"tool_name": tool_name, "session_id": "s1", "cwd": repo, "tool_input": tool_input},
                repo, "allow")

    cases = [
        common("a non-Bash tool is ignored", "Read", ""),
        common("`git commit` inside a heredoc body does not fire the guard", "Bash",
               "cat > m <<'EOF'\ngit commit -am x\nEOF\necho done"),
        common("a real commit of a non-domain file in a clean repo passes", "Bash",
               "git commit -q -F m -- README.md"),
    ]
    if hook in PLANTED:
        specs = PLANTED[hook]
        for spec in (specs,) if isinstance(specs, dict) else specs:
            cases += _planted_cases(spec)
    failures = []
    for label, payload, cwd, expected in cases:
        verdict, tail = _run(hook, payload, cwd)
        ok = verdict == expected
        print("%-4s %s: %s" % ("ok" if ok else "FAIL", hook, label))
        if not ok:
            failures.append("%s: %s -> %r" % (hook, label, tail))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    for f in failures:
        print("  FAIL " + f)
    return 1 if failures else 0
