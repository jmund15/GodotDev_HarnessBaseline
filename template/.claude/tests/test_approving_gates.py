"""Proof for hooks/approving_gates.py. Runs gate shape checks in a planted Git project.

The gate cases call the hook's `main()` in process (`_hook_call`); one case spawns it from its
registered command, proving import and exit 0."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
HOOKS = HERE.parent / "hooks"
sys.path.insert(0, str(HOOKS))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))
import approving_gates
import _hook_call
import _launch_world


def fanout_cases(root, run_gate, cases):
    """A validated fan-out wrapper is approved; anything wider gets no decision. Its children run their own launch
    checks (tools/launch_checks.py), so approval reads no doctrine and no preflight."""
    tools, scratch = root / ".claude" / "tools", root / ".claude" / "scratch"
    scratch.mkdir(exist_ok=True)
    (tools / "sidecar_fanout.py").write_text("# fixture\n", encoding="utf-8")
    prompt = scratch / "prompt.md"
    prompt.write_text("review\n", encoding="utf-8")
    outside = root.parent / (root.name + "_early.md")
    outside.write_text("outside\n", encoding="utf-8")
    peer_prompt = root / ".claude" / "worktrees" / "peer" / "p.md"
    registry, _data = _launch_world.plant(root / "world")
    jobs = scratch / "jobs.json"
    base = {"label": "audit", "alias": "freefan", "promptFile": str(prompt), "kind": "scout", "workdir": ".",
            "transport": "opencode"}
    plan_job = dict(base, alias="hostexec", transport="anthropic", kind="reviewer")
    command = "python3 .claude/tools/sidecar_fanout.py .claude/scratch/jobs.json --out-dir .claude/scratch/results"
    rows_job = {"label": "rows-a", "rows": {"freefan": "medium"}, "promptFile": str(prompt), "kind": "scout"}
    mixed_rows = dict(rows_job, rows={"hostexec": "medium", "goexec": "low"})

    def decide(spec, call=command, cwd=None):
        jobs.write_text(json.dumps(spec), encoding="utf-8")
        with patch.dict(os.environ, HARNESS_MODEL_REGISTRY=registry):
            rc, hso = run_gate(call, cwd=cwd)
        assert rc == 0, (rc, hso)
        return hso.get("permissionDecision")

    new_job = {"label": "audit", "model": "freefan", "promptPath": str(prompt), "kind": "scout", "workdir": ".",
               "transport": "opencode"}
    for label, spec in (
        ("a validated fan-out wrapper is approved", [base]),
        ("a fan-out file in dispatch.js field names is approved", [new_job]),
        ("a dispatch.js args object is approved",
         {"jobs": [new_job], "contextPath": str(prompt), "spillDir": ".claude/scratch/spill"}),
        ("an agreeing alias/model pair is approved", [dict(new_job, alias="freefan")]),
        ("a plan-quota job is approved", [plan_job]),
        ("`max` effort is approved", [dict(base, effort="max")]),
        ("an author job is approved", [dict(plan_job, kind="author")]),
        ("a job recording its pin basis is approved", [dict(base, pick="cell", spec="tight")]),
        ("a job naming a plan that pays for its row is approved", [dict(plan_job, plan="anthropic")]),
        ("a `rows` job is approved like an alias job", [rows_job]),
        ("a named plan serving one row approves a `rows` job", [dict(mixed_rows, plan="anthropic")]),
    ):
        cases.append((label, decide(spec) == "allow"))
    cases.append(("a fan-out that waits on itself is approved like a detached one", decide([base], command + " --wait") == "allow"))
    for label, spec in (
        ("a wrapper whose shared context lies outside the project falls through",
         {"jobs": [new_job], "contextPath": str(outside)}),
        ("a conflicting alias/model pair falls through", [dict(new_job, alias="hostexec")]),
        ("an unknown effort falls through", [dict(base, effort="turbo")]),
        ("`ultra`, the costliest rung, falls through to the owner", [dict(base, effort="ultra")]),
        ("a retired disclosure key falls through", [dict(base, disclosure="everything")]),
        ("extra launcher arguments fall through", [dict(base, extraArgs=[])]),
        ("inputs outside the project fall through", [dict(base, contextFiles=[str(outside)])]),
        ("a prompt in a peer worktree falls through", [dict(base, promptFile=str(peer_prompt))]),
        ("a plan that does not pay for the route falls through", [dict(plan_job, plan="go")]),
        ("a `transport` naming another route falls through", [dict(plan_job, transport="go")]),
        ("`alias` beside `rows` falls through", [dict(rows_job, alias="freefan")]),
        ("`effort` beside `rows` falls through", [dict(rows_job, effort="medium")]),
        ("a row the registry does not know falls through", [dict(rows_job, rows={"freefan": "low", "no-such": None})]),
        ("a row effort outside the safe set falls through", [dict(rows_job, rows={"freefan": "turbo"})]),
        ("an empty `rows` object falls through", [dict(rows_job, rows={})]),
        ("a job naming neither `alias` nor `rows` falls through", [{k: v for k, v in base.items() if k != "alias"}]),
    ):
        cases.append((label, decide(spec) is None))
    for label, call in (
        ("a relative interpreter path falls through", "./" + command),
        ("an absolute interpreter path falls through", "C:/untrusted/" + command),
        ("a py interpreter falls through", "py" + command[len("python3"):]),
        ("a python3.11 interpreter falls through", "python3.11" + command[len("python3"):]),
        ("--authorize falls through", command + " --authorize"),
        ("--wait-on, which the contract does not name, falls through", command + " --wait-on out"),
        ("outputs outside scratch fall through", command.replace(".claude/scratch/results", "results")),
        ("a fan-out width below the safe range falls through", command + " --max-parallel 0"),
        ("a fan-out width above the safe range falls through", command + " --max-parallel 5"),
        ("a shell compound falls through", command + " && git status"),
        ("a $(...) substitution falls through", command + " --max-parallel $(echo 2)"),
        ("a backtick falls through", command + " --max-parallel `echo 2`"),
        ("a `..` segment in the jobs path falls through",
         command.replace(".claude/scratch/jobs.json", ".claude/scratch/../scratch/jobs.json")),
    ):
        cases.append((label, decide([base], call) is None))
    cases.append(("a fan-out from a cwd that is not the project root falls through",
                  decide([base], cwd=root / ".claude") is None))
    (root / ".claude" / "jobs.json").write_text(json.dumps([base]), encoding="utf-8")
    cases.append(("a jobs file outside scratch falls through",
                  decide([base], command.replace(".claude/scratch/jobs.json", ".claude/jobs.json")) is None))
    (scratch / "linked.json").write_text(json.dumps([base]), encoding="utf-8")
    real_is_symlink = Path.is_symlink
    with patch.object(Path, "is_symlink", lambda path: path.name == "linked.json" or real_is_symlink(path)):
        cases.append(("a symlinked jobs file falls through",
                      decide([base], command.replace("jobs.json", "linked.json")) is None))
    if os.name == "nt":
        away = Path(tempfile.mkdtemp(prefix="approving_junction_"))
        (away / "jobs.json").write_text(json.dumps([base]), encoding="utf-8")
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(scratch / "jdir"), str(away)],
                              capture_output=True).returncode == 0
        cases.append(("a jobs file reached through a directory junction falls through",
                      made and decide([base], command.replace("scratch/jobs.json", "scratch/jdir/jobs.json")) is None))


def main():
    tmp = tempfile.mkdtemp(prefix="approving_gates_")
    root = Path(tmp)
    scripts = root / ".claude" / "scripts"
    tools = root / ".claude" / "tools"
    scripts.mkdir(parents=True)
    tools.mkdir(parents=True)
    launcher = scripts / "codex_proxy_sidecar.sh"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (root / ".claude" / "reference").mkdir()
    (root / ".claude" / "reference" / "prompt.md").write_text("prompt\n", encoding="utf-8")
    peer = root / ".claude" / "worktrees" / "peer"
    (peer / "sub").mkdir(parents=True)
    (peer / "p.md").write_text("peer\n", encoding="utf-8")
    (root / "output").mkdir()
    (root / ".gitmodules").write_text(
        '[submodule "Widgets"]\n\tpath = Widgets\n\turl = https://github.com/acme/Widgets.git\n'
        '[submodule "Gadgets"]\n\tpath = Gadgets\n\turl = git@github.com:acme/Gadgets.git\n',
        encoding="utf-8")

    def run_gate(command, tool="Bash", cwd=None, project=None):
        shell_cwd = Path(cwd) if cwd else root
        payload = {"tool_name": tool, "cwd": str(shell_cwd),
                   "tool_input": {"command": command}}
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        env.pop("CLAUDE_PROJECT_DIR", None)
        if project != "unset":
            env["CLAUDE_PROJECT_DIR"] = str(project or root)
        code, out, err, hso = _hook_call.call(HOOKS / "approving_gates.py", payload,
                                              env=env, cwd=str(shell_cwd))
        text = out.strip()
        if not hso and text:
            hso = {"unparseable": text}
        if "Traceback" in err:
            raise AssertionError("approving_gates crashed: " + err[-800:])
        return code, hso

    cases = []
    typed = "bash .claude/scripts/codex_proxy_sidecar.sh -G scout -f .claude/reference/prompt.md"
    rc, hso = run_gate(typed)
    cases.append(("a launcher typed by hand is owned by no contract and takes the classifier",
                  approving_gates.owning_contract(typed.split(), str(root)) is None and rc == 0 and not hso))

    good = "gh pr merge 61 --repo acme/Widgets --merge"
    carriers = [
        ("command substitution", " $(echo x)"), ("bare backticks", " `echo x`"),
        ("backticks in double quotes", ' "`echo x`"'), ("substitution in double quotes", ' "$(echo x)"'),
        ("variable expansion", ' "$VAR"'), ("background operator", " & echo x"), ("semicolon", "; echo x"),
        ("and list", " && echo x"), ("or list", " || echo x"), ("pipe", " | head"), ("newline", "\necho x"),
        ("stdout redirection", " > cap.json"), ("stderr redirection", " 2>&1"),
    ]
    for label, carrier in carriers:
        argv, why = approving_gates.simple_argv(good + carrier)
        cases.append(("shell carrier: " + label, argv is None and bool(why)))

    for label, command, phrase in (
        ("cd chain names prefix", "cd /tmp && " + good, "cd"),
        ("assignment names variable", "CCP_BIN=x " + good, "CCP_BIN"),
        ("redirection names redirect", good + " > cap", "redirection"),
        ("pipe names pipe", good + " | head", "pipe"),
    ):
        argv, why = approving_gates.simple_argv(command)
        cases.append((label, argv is None and phrase.lower() in why.lower()))

    for label, command in (
        ("a submodule PR merge is approved", "gh pr merge 61 --repo acme/Widgets --merge"),
        ("a submodule PR merge that deletes its branch is approved",
         "gh pr merge 61 --repo acme/Widgets --merge --delete-branch"),
        ("a submodule PR merge pinned to a head commit is approved",
         "gh pr merge 61 --merge --repo acme/Widgets --match-head-commit 789feb6"),
        ("an ssh-url submodule PR merge is approved", "gh pr merge 7 --repo acme/Gadgets --merge"),
    ):
        rc, hso = run_gate(command)
        cases.append((label, rc == 0 and hso.get("permissionDecision") == "allow"
                      and "submodule-pr-merge" in hso.get("permissionDecisionReason", "")))
    for label, command in (
        ("a project merge without --repo falls through", "gh pr merge 101 --merge"),
        ("a project merge by repo falls through", "gh pr merge 101 --repo acme/Project --merge"),
        ("another account's submodule falls through", "gh pr merge 61 --repo someone/Widgets --merge"),
        ("`--admin` falls through", "gh pr merge 61 --repo acme/Widgets --merge --admin"),
        ("`--squash` falls through", "gh pr merge 61 --repo acme/Widgets --squash"),
        ("`--auto` falls through", "gh pr merge 61 --repo acme/Widgets --merge --auto"),
        ("no merge method falls through", "gh pr merge 61 --repo acme/Widgets"),
        ("a branch name instead of a number falls through", "gh pr merge feature --repo acme/Widgets --merge"),
        ("chaining falls through", "gh pr merge 61 --repo acme/Widgets --merge && git push"),
        ("a body override falls through", "gh pr merge 61 --repo acme/Widgets --merge --body x"),
        ("a repeated --repo falls through",
         "gh pr merge 61 --repo acme/Widgets --repo acme/Project --merge"),
    ):
        rc, hso = run_gate(command)
        cases.append((label, rc == 0 and not hso))
    rc, hso = run_gate("gh pr merge 61 --repo acme/Widgets --merge", cwd=root / "output")
    cases.append(("a merge from another cwd falls through", rc == 0 and not hso))
    env_before = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = str(root)
    try:
        for label, command, cwd, phrase in (
            ("explain names the gate that owns a refused merge", good + " --admin", root, "submodule-pr-merge gate"),
            ("explain names the working-directory reason when cwd is not the project root", good, root / "output",
             "working directory"),
        ):
            note = approving_gates.explain({"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}})
            cases.append((label, phrase in (note or "")))
    finally:
        if env_before is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = env_before
    for label, project in (("no CLAUDE_PROJECT_DIR means no allow", "unset"),):
        rc, hso = run_gate(good, project=project)
        cases.append((label, rc == 0 and not hso))
    (root / ".gitmodules").unlink()
    rc, hso = run_gate("gh pr merge 61 --repo acme/Widgets --merge")
    cases.append(("a project with no .gitmodules approves no merge", rc == 0 and not hso))

    fanout_cases(root, run_gate, cases)

    spawned = subprocess.run([sys.executable, str(HOOKS / "approving_gates.py")], input="{}",
                             capture_output=True, text=True, encoding="utf-8", cwd=root)
    cases.append(("the hook imports and exits 0 from its registered command",
                  spawned.returncode == 0 and not spawned.stderr.strip()))

    failures = [label for label, passed in cases if not passed]
    for label, passed in cases:
        print("%-4s %s" % ("ok" if passed else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
