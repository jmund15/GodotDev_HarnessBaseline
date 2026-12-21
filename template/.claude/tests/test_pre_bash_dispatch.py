#!/usr/bin/env python3
"""Re-runnable proof for hooks/pre_bash_dispatch.py — the single PreToolUse entry for the
Bash/PowerShell/Monitor family.

Parity, not re-derivation: for each payload the twelve sub-hooks run in process through
`_hook_call`, the dispatcher runs in process over those same real sub-hooks, and one spawned
dispatcher run checks the process boundary per entry; the dispatcher's verdict must equal the
native aggregation of the sub-hook results (any block ⇒ blocked; else deny > ask > allow; every
additionalContext present). One spawned run per sub-hook entry keeps each sub-hook's own CLI.
A malformed payload and a non-matching tool_name must exit 0 silent.

    python3 .claude/tests/test_pre_bash_dispatch.py
"""
import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from _case_pool import _jobs as _case_jobs, _budget as _case_budget
import _hook_call

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS_DIR = os.path.normpath(os.path.join(HERE, "..", "hooks"))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
DISPATCH = os.path.join(HOOKS_DIR, "pre_bash_dispatch.py")

sys.path.insert(0, HOOKS_DIR)
import pre_bash_dispatch  # noqa: E402

SUB_HOOKS = [(os.path.basename(m.__file__), list(argv)) for m, argv in pre_bash_dispatch.HOOKS]


def pmap(fn, items):
    """Run fn over items on threads (each case is a subprocess wait); the first failure raises. `_case_pool`
    owns the width, so the land runner's `HARNESS_CASE_JOBS` cap holds here too."""
    items = list(items)
    with _case_budget(max(1, min(len(items), _case_jobs(None)))) as width, ThreadPoolExecutor(max_workers=width) as pool:
        return list(pool.map(fn, items))


def run(cmd, payload_text, env, timeout=90, cwd=REPO):
    return subprocess.run(cmd, input=payload_text, capture_output=True, text=True,
                          timeout=timeout, env=env, encoding="utf-8", cwd=cwd)


def hso(proc):
    text = proc.stdout.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}
    return parsed.get("hookSpecificOutput", {}) if isinstance(parsed, dict) else {}


def said(proc):
    """(blocked, the reason) on either deny channel: exit 2 with stderr, or a JSON deny (the floor's git and delete
    checks answer on the JSON one)."""
    reason = hso(proc).get("permissionDecisionReason", "")
    return proc.returncode == 2 or hso(proc).get("permissionDecision") == "deny", proc.stderr + reason


def aggregate_verdicts(verdicts):
    """Native aggregation over sub-hook outcomes `(exit_code, hookSpecificOutput)`: any block ⇒ blocked; else
    deny > ask > allow; every non-empty additionalContext kept in order."""
    blocked, decision, contexts = False, None, []
    rank = {"deny": 3, "ask": 2, "allow": 1}
    for code, out in verdicts:
        if code == 2:
            blocked = True
            continue
        if out.get("permissionDecision") == "deny":
            blocked = True
        pd = out.get("permissionDecision")
        if pd in rank and rank[pd] > rank.get(decision, 0):
            decision = pd
        ctx = out.get("additionalContext")
        if isinstance(ctx, str) and ctx.strip():
            contexts.append(ctx)
    return blocked, decision, contexts


def standalone_verdict(payload_text, env):
    """Native aggregation over the twelve sub-hooks called in process through `_hook_call`."""
    verdicts = []
    for hook in SUB_HOOKS:
        code, _out, _err, out = _hook_call.call(os.path.join(HOOKS_DIR, hook[0]), payload_text, env=env, argv=hook[1])
        verdicts.append((code, out))
    return aggregate_verdicts(verdicts)


def dispatcher_verdict_in_process(payload_text, env):
    """The dispatcher run in process through `_hook_call` over the same real sub-hooks."""
    code, _stdout, _err, out = _hook_call.call(DISPATCH, payload_text, env=env)
    blocked = code == 2 or out.get("permissionDecision") == "deny"
    return blocked, out.get("permissionDecision"), out.get("additionalContext") or ""


def dispatcher_verdict(payload_text, env):
    p = run([sys.executable, DISPATCH], payload_text, env)
    out = hso(p)
    blocked = p.returncode == 2 or out.get("permissionDecision") == "deny"
    return blocked, out.get("permissionDecision"), out.get("additionalContext") or "", p


def sub_hook_cli_verdict(hook, payload_text, env):
    """One spawned run of a sub-hook's own CLI: the process boundary its single case checks."""
    p = run([sys.executable, os.path.join(HOOKS_DIR, hook[0])] + hook[1], payload_text, env)
    return p.returncode, p.stderr, hso(p)


def payload(tool, command, cwd=REPO):
    return json.dumps({"tool_name": tool, "session_id": "pbd" + uuid.uuid4().hex[:8],
                       "cwd": cwd, "tool_input": {"command": command}})


def test_auto_mode_returns_a_rewrite_as_a_deny_naming_the_rewritten_call(monkeypatch):
    """Auto mode's classifier does not judge a call a hook changed, and its refusal names no reason: a rewrite no
    member decided on comes back as a deny that carries the rewritten input and the members' notes. Outside auto
    mode the rewrite stands, and an input no member changed stays silent."""
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))

    def clamp():
        data = json.load(sys.stdin)
        print(json.dumps({"hookSpecificOutput": {"additionalContext": "[wait] clamped",
                                                 "updatedInput": dict(data["tool_input"], timeout=120000)}}))

    def same():
        print(json.dumps({"hookSpecificOutput": {"updatedInput": json.load(sys.stdin)["tool_input"]}}))
    clamper = SimpleNamespace(__name__='clamper', __file__='clamper.py', main=clamp)
    unchanged = SimpleNamespace(__name__='unchanged', __file__='unchanged.py', main=same)

    def call(mode, member):
        data = json.loads(payload('Bash', 'echo hi'))
        data['tool_input']['timeout'] = 600000
        if mode:
            data['permission_mode'] = mode
        code, out, _err = pre_bash_dispatch.dispatch(json.dumps(data), ((member, ()),))
        assert code == 0, out
        return json.loads(out)["hookSpecificOutput"] if out else {}
    auto = call('auto', clamper)
    assert auto.get("permissionDecision") == "deny" and "updatedInput" not in auto, auto
    assert '"timeout": 120000' in auto["permissionDecisionReason"], auto
    assert "[wait] clamped" in auto["permissionDecisionReason"], auto
    default = call('default', clamper)
    assert "permissionDecision" not in default and default["updatedInput"]["timeout"] == 120000, default
    assert "permissionDecision" not in call('auto', unchanged)

    def quiet():
        data = json.load(sys.stdin)
        print(json.dumps({"hookSpecificOutput": {"updatedInput": dict(
            data["tool_input"], command="MSYS_NO_PATHCONV=1 " + data["tool_input"]["command"])}}))
    silent = SimpleNamespace(__name__='quiet_member', __file__='quiet_member.py', main=quiet,
                             __doc__="pre_bash_dispatch sub-hook: keep a planted operand whole.\n\nMore.")
    named = call('auto', silent)
    assert named.get("permissionDecision") == "deny", named
    assert "quiet_member: keep a planted operand whole." in named["permissionDecisionReason"], named
    assert "Why: none" not in named["permissionDecisionReason"], named


def test_nonfloor_fault_reaches_model_and_preserves_later_checks(monkeypatch):
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    def boom():
        raise RuntimeError('planted fault')
    def later():
        print(json.dumps({'hookSpecificOutput': {'additionalContext': 'later check ran'}}))
    bad = SimpleNamespace(__name__='broken_advice', __file__='broken_advice.py', main=boom)
    good = SimpleNamespace(__name__='later', __file__='later.py', main=later)
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', 'git status --short'), ((bad, ()), (good, ())))
    context = json.loads(out)['hookSpecificOutput']['additionalContext']
    assert code == 0 and 'permissionDecision' not in json.loads(out)['hookSpecificOutput']
    assert 'broken_advice' in context and 'planted fault' in context and 'Repair' in context
    assert 'later check ran' in context and 'planted fault' in err
    bad.FAIL_CLOSED = True
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', 'git status --short'), ((bad, ()), (good, ())))
    assert code == 2 and out == '' and 'floor guard' in err


def _spender(key, text='advisory line'):
    """A sub-hook that tells `text` once per session, the way every advisory hook does."""
    import _hook_state

    def main():
        if _hook_state.fire_once_since_compaction('latch-session', key):
            print(json.dumps({'hookSpecificOutput': {'additionalContext': text}}))
    return SimpleNamespace(__name__='spender_' + key, __file__='spender.py', main=main)


def _late(code, stdout=''):
    def main():
        sys.stdout.write(stdout)
        sys.stderr.write('late says no' + chr(10))
        return code
    return SimpleNamespace(__name__='late_hook', __file__='late_hook.py', main=main)


def test_a_line_dropped_by_a_later_block_is_told_again(monkeypatch, tmp_path):
    """An exit-2 block drops every earlier hook's context, so a once-key they spent is given back: the retry
    carries the line. A line that was delivered (the call went through) stays spent."""
    import _hook_state
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    call = payload('Bash', 'git status --short')
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k1'), ()), (_late(2), ())))
    assert code == 2 and out == ''
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k1'), ()), (_late(0), ())))
    assert code == 0 and 'advisory line' in out, 'the retry after a block lost the line'
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k1'), ()), (_late(0), ())))
    assert 'advisory line' not in out, 'a delivered line was told twice'


def test_a_floor_failure_after_a_line_gives_its_key_back(monkeypatch, tmp_path):
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    call = payload('Bash', 'git status --short')
    floor = _late(1)
    floor.FAIL_CLOSED = True
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k2'), ()), (floor, ())))
    assert code == 2
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k2'), ()),))
    assert 'advisory line' in out


def test_a_router_line_dropped_by_a_block_is_told_again(monkeypatch, tmp_path):
    """The call router runs before the chain and spends its own once-key; a block drops its line too."""
    import _hook_state
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))

    def route(_payload):
        first = _hook_state.fire_once_since_compaction('latch-session', 'router-key')
        return ({'command': 'git status --short'}, ['router line'] if first else [])
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', route)
    call = payload('Bash', 'git status --short')
    pre_bash_dispatch.dispatch(call, ((_late(2), ()),))
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_late(0), ()),))
    assert code == 0 and 'router line' in out


def test_a_json_deny_carries_no_earlier_line_and_gives_its_key_back(monkeypatch, tmp_path):
    """A JSON deny carries no earlier member's line, so the spender's key is given back and the line fires again."""
    monkeypatch.setenv('HARNESS_HOOK_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    call = payload('Bash', 'git status --short')
    deny = json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'no'}})
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k3'), ()), (_late(0, deny), ())))
    assert 'advisory line' not in out and '"permissionDecision": "deny"' in out
    code, out, _err = pre_bash_dispatch.dispatch(call, ((_spender('k3'), ()),))
    assert 'advisory line' in out


import pytest


@pytest.mark.parametrize('name', ('_git_commit', 'sidecar_argv', '_optional_hooks'))
def test_bootstrap_import_faults_fail_closed(tmp_path, name):
    script = (
        "import sys, runpy\n"
        "class Broken:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        f"        if name == {name!r}:\n"
        "            raise ImportError('planted bootstrap fault: ' + name)\n"
        "sys.meta_path.insert(0, Broken())\n"
        f"runpy.run_path({DISPATCH!r}, run_name='__main__')\n")
    for tool in ('Bash', 'PowerShell', 'Read'):
        proc = run([sys.executable, '-c', script], payload(tool, 'git status --short'),
                   dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path / 'state')))
        assert proc.returncode == (0 if tool == 'Read' else 2), (name, tool, proc.stderr)
        assert proc.stdout == '' and 'Traceback' not in proc.stderr
        if tool == 'Read':
            assert proc.stderr == ''
        else:
            assert 'BLOCKED' in proc.stderr and name in proc.stderr
            assert 'ImportError: planted bootstrap fault' in proc.stderr


def test_actual_advisory_import_fault_cannot_hide_floor(tmp_path):
    script = (
        "import sys, runpy\n"
        "class Broken:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name in ('bash_length_guard', 'dangerous_shell_guard'):\n"
        "            raise RuntimeError('planted import fault: ' + name)\n"
        "sys.meta_path.insert(0, Broken())\n"
        f"runpy.run_path({DISPATCH!r}, run_name='__main__')\n")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path / 'state'))
    proc = run([sys.executable, '-c', script], payload('Bash', 'rm -rf peer'), env)
    assert proc.returncode == 2, proc.stderr
    assert 'dangerous_shell_guard' in proc.stderr and 'planted import fault' in proc.stderr
    assert 'Traceback' not in proc.stderr


def test_each_actual_advisory_import_fault_preserves_git_floor(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True, capture_output=True)
    (tmp_path / 'file').write_text('base\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(tmp_path), 'add', 'file'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(tmp_path), '-c', 'user.name=t', '-c', 'user.email=t@t',
                    'commit', '-qm', 'base'], check=True, capture_output=True)
    (tmp_path / 'file').write_text('peer edit\n', encoding='utf-8')
    names = [member.__name__ for member, _ in pre_bash_dispatch.HOOKS] + ['run_call_router']
    names = [n for n in names if n != '_git_commit' and n not in pre_bash_dispatch._FLOOR_MEMBERS]

    def one(name):
        script = (
            "import sys, runpy\n"
            "class Broken:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            f"        if name == {name!r}:\n"
            "            raise RuntimeError('planted advisory import fault')\n"
            "sys.meta_path.insert(0, Broken())\n"
            f"runpy.run_path({DISPATCH!r}, run_name='__main__')\n")
        proc = run([sys.executable, '-c', script], payload('Bash', 'git checkout -- file', str(tmp_path)),
                   dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path / name)), cwd=str(tmp_path))
        blocked, reason = said(proc)
        assert blocked and 'checkout' in reason, (name, proc.stdout, proc.stderr)
        assert 'Traceback' not in proc.stderr, (name, proc.stderr)
        proc = run([sys.executable, '-c', script], payload('Bash', 'git status --short', str(tmp_path)),
                   dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path / (name + '-read'))), cwd=str(tmp_path))
        assert proc.returncode == 0 and hso(proc).get('permissionDecision') != 'deny', (name, proc.stderr)
        assert name in hso(proc).get('additionalContext', ''), (name, proc.stdout)

    pmap(one, names)


def test_actual_destructive_member_fault_fails_closed(monkeypatch):
    def boom():
        raise RuntimeError('planted destructive member fault')
    monkeypatch.setattr(pre_bash_dispatch.dangerous_shell_guard, 'main', boom)
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', 'rm -rf peer'))
    assert code == 2 and out == '' and 'dangerous_shell_guard' in err
    assert 'planted destructive member fault' in err


GODOT_MEMBERS = ('cloud_test_enforcer', 'editor_live_build_guard', 'pattern_enforcer',
                 'prototype_containment_guard', 'tres_nullstrip_guard', 'tres_script_strip_guard')


_PURE = {}


def planted_pure_profile(tmp_path):
    """A project root whose hooks are this tree's, with every godot-layer chain member absent.
    Built once per run; the one test that edits a hook restores it."""
    if 'root' not in _PURE:
        base = tempfile.mkdtemp(prefix='pbd_pure_')
        atexit.register(shutil.rmtree, base, True)
        root = pathlib.Path(base) / 'proj'
        hooks = root / '.claude' / 'hooks'
        for sub in ('hooks', 'tools'):
            shutil.copytree(os.path.join(HERE, '..', sub), root / '.claude' / sub,
                            ignore=shutil.ignore_patterns('__pycache__'))
        for name in GODOT_MEMBERS:
            (hooks / (name + '.py')).unlink(missing_ok=True)
        subprocess.run(['git', 'init', '-q', str(root)], check=True, capture_output=True)
        _PURE['root'] = root
    return _PURE['root']


def pure_dispatch(root, command, tmp_path, transcript=None):
    data = json.loads(payload('Bash', command, str(root)))
    if transcript:
        data['transcript_path'] = transcript
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path / 'state'), CLAUDE_PROJECT_DIR=str(root))
    return run([sys.executable, str(root / '.claude' / 'hooks' / 'pre_bash_dispatch.py')], json.dumps(data), env,
               cwd=str(root))


def test_pure_profile_denies_recursive_delete_without_godot_members(tmp_path):
    root = planted_pure_profile(tmp_path)
    assert not any((root / '.claude' / 'hooks' / (name + '.py')).exists() for name in GODOT_MEMBERS)
    def one(command):
        proc = pure_dispatch(root, command, tmp_path)
        blocked, reason = said(proc)
        assert blocked, (command, proc.stdout, proc.stderr)
        assert 'failed to import' not in reason and 'Traceback' not in proc.stderr, (command, reason)
        assert 'Dangerous recursive' in reason or 'Format drive' in reason, (command, reason)

    # Each target is outside the temp tree: a `~/...` target is the shell's HOME, and the runner plants a home
    # inside its temp root, which the delete rule's temp-tree exemption admits (F7 judges that path).
    pmap(one, ('rm -rf /', 'rm -rf /peer', 'rm -r /usr/peer', 'rm -f a && rm -rf /usr/peer',
               'Remove-Item -Recurse -Force C:\\peer', 'format C:'))


def test_pure_profile_destructive_import_fault_denies(tmp_path):
    root = planted_pure_profile(tmp_path)
    guard = root / '.claude' / 'hooks' / 'dangerous_shell_guard.py'
    original = guard.read_bytes()
    guard.write_text('raise RuntimeError("planted")\n', encoding='utf-8')
    try:
        proc = pure_dispatch(root, 'rm -rf peer', tmp_path)
    finally:
        guard.write_bytes(original)
    assert proc.returncode == 2 and 'dangerous_shell_guard' in proc.stderr and 'planted' in proc.stderr, proc.stderr
    assert 'destructive-command check' in proc.stderr, proc.stderr


WEB_E2E_ROW = {"runner": r"npm\s+run\s+test:e2e\b", "exempt": [r"^--list$"],
               "narrow": {"requires": [r"\.spec\.ts\b"]}, "hint": "`npm run test:e2e -- e2e/<name>.spec.ts`"}


def test_pure_profile_refuses_a_delegates_wide_web_run(tmp_path):
    """A web project on the pure profile declares its whole e2e suite wide in its own adaptation file; the
    dispatcher refuses a delegate's unfiltered run of it and admits a named single-spec run and the root session."""
    root = planted_pure_profile(tmp_path)
    skill = root / '.claude' / 'skills' / 'project_subsystems'
    skill.mkdir(parents=True, exist_ok=True)
    plant = skill / 'adaptation.json'
    plant.write_text(json.dumps({"gate_cadence": {"wide": [WEB_E2E_ROW]}}), encoding='utf-8')
    base = {k: v for k, v in os.environ.items()
            if not k.startswith('CLAUDE_CODE_SIDECAR') and k not in ('CLAUDE_CODE_ENTRYPOINT', 'HARNESS_WIDE_RUN_ADMITTED')}
    base.update(HARNESS_HOOK_STATE_DIR=str(tmp_path / 'state'), CLAUDE_PROJECT_DIR=str(root))
    delegate = dict(base, CLAUDE_CODE_SIDECAR='t', CLAUDE_CODE_SIDECAR_KIND='author')

    def verdict(command, env):
        proc = run([sys.executable, str(root / '.claude' / 'hooks' / 'pre_bash_dispatch.py')],
                   payload('Bash', command, str(root)), env, cwd=str(root))
        return said(proc)

    try:
        blocked, reason = verdict('npm run test:e2e', delegate)
        assert blocked and 'npm run test:e2e' in reason, reason
        blocked, reason = verdict('npm run test:e2e -- e2e/login.spec.ts', delegate)
        assert not blocked, reason
        blocked, reason = verdict('npm run test:e2e', base)
        assert not blocked, reason
    finally:
        plant.unlink()


def test_pure_profile_allows_non_destructive_and_owned_cleanup(tmp_path):
    root = planted_pure_profile(tmp_path)
    sid = str(uuid.uuid4())
    scratch = root / '.claude' / 'scratch' / sid / 'out'
    cache = root / '.claude' / '.cache' / 'regen'
    temp = tempfile.mkdtemp(prefix='pbd_allow_')
    for path in (scratch, cache):
        path.mkdir(parents=True)
    (root / 'README.md').write_text('rm -rf is documented here\n', encoding='utf-8')
    allowed = (
        'ls', 'git status --short', 'grep "rm -rf" README.md', "echo 'rm -rf /'", 'rm -f stale.txt',
        'rm -rf ' + temp.replace('\\', '/'),
        'rm -rf .claude/.cache/regen',
        'rm -rf .claude/scratch/%s/out' % sid,
        'D=$(mktemp -d) && touch "$D/x" && rm -rf "$D"',
    )
    def one(command):
        proc = pure_dispatch(root, command, tmp_path, transcript=str(root / (sid + '.jsonl')))
        assert proc.returncode == 0 and hso(proc).get('permissionDecision') != 'deny', (command, proc.stdout, proc.stderr)
        assert 'Traceback' not in proc.stderr, (command, proc.stderr)

    # `rm -rf` cases delete their own targets: independent, so run at once.
    pmap(one, allowed)


def test_actual_advisory_runtime_fault_preserves_git_floor(monkeypatch, tmp_path):
    def boom():
        raise RuntimeError('planted actual adviser fault')
    order = [module for module, _argv in pre_bash_dispatch.HOOKS]
    floor = order.index(pre_bash_dispatch.dangerous_shell_guard)
    # Any installed adviser ahead of the floor serves; godot-layer members are absent in a pure profile.
    adviser = next(module for module in order[:floor]
                   if os.path.basename(module.__file__)[:-3] not in pre_bash_dispatch._FLOOR_MEMBERS)
    monkeypatch.setattr(adviser, 'main', boom)
    # Even a broken normalizer cannot skip the later floor member.
    monkeypatch.setattr(pre_bash_dispatch.dangerous_shell_guard, 'main', lambda: 2)
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', 'git checkout -- file'))
    assert code == 2 and out == '' and 'dangerous_shell_guard' in err, (code, out, err)


def test_shared_must_allow_cases(tmp_path):
    from _must_allow_cases import must_allow_cases
    cases, cleanup = must_allow_cases('pre_bash_dispatch')
    try:
        jobs = []
        for label, data, cwd, _ in cases:
            commands = [data['tool_input']['command']]
            if 'closing a merge' in label:
                commands.append('git merge --continue')
            for command in commands:
                jobs.append((label, dict(data, tool_input=dict(data['tool_input'], command=command)), cwd))

        def one(job):
            label, data, cwd = job
            proc = run([sys.executable, DISPATCH], json.dumps(data),
                       dict(os.environ, HARNESS_HOOK_STATE_DIR=str(tmp_path / 'state')), cwd=cwd)
            assert proc.returncode == 0, (label, proc.stderr)
            assert hso(proc).get('permissionDecision') != 'deny', (label, proc.stdout)
            assert 'Traceback' not in proc.stderr, (label, proc.stderr)

        # The dispatcher only judges the command, never runs it: the jobs share no state.
        pmap(one, jobs)
    finally:
        cleanup()


def test_router_fault_reaches_model(monkeypatch):
    def boom(_):
        raise RuntimeError('planted router fault')
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', boom)
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', 'git status --short'), ())
    assert code == 0 and 'run_call_router' in json.loads(out)['hookSpecificOutput']['additionalContext']
    assert 'planted router fault' in err


def test_launcher_commit_reaches_each_guard(monkeypatch, tmp_path):
    import shlex
    names = ('baseline_classification_guard', 'prototype_containment_guard',
             'tres_nullstrip_guard', 'tres_script_strip_guard')
    names = [name for name in names if name not in GODOT_MEMBERS or getattr(pre_bash_dispatch, name) is not None]
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    original = pre_bash_dispatch._git_commit.commit_invocations
    for name in names:
        member = getattr(pre_bash_dispatch, name)
        argv = next(args for hook, args in pre_bash_dispatch.HOOKS if hook is member)
        calls = []
        # Enter each real member through its parser seam, before its downstream policy.
        def observe(command, cwd):
            result = original(command, cwd)
            calls.extend(result)
            return []
        owner = member if hasattr(member, 'commit_invocations') else pre_bash_dispatch._git_commit
        with monkeypatch.context() as patch:
            patch.setattr(owner, 'commit_invocations', observe)
            for launcher in ('bash -c', 'sh -c', 'bash -lc', 'bash -o pipefail -c', 'eval'):
                calls.clear()
                command = launcher + ' ' + shlex.quote('git commit -m x')
                code, out, err = pre_bash_dispatch.dispatch(payload('Bash', command), ((member, argv),))
                assert code == 0 and calls and all(call.sub == 'commit' for call in calls), (name, launcher, code, out, err)
                calls.clear()
                code, out, err = pre_bash_dispatch.dispatch(
                    payload('Bash', launcher + ' ' + shlex.quote('git status --short')), ((member, argv),))
                assert code == 0 and calls == [], (name, launcher, code, out, err)


def test_the_floor_and_commit_judges_share_one_reading_per_command(monkeypatch, tmp_path):
    """Round-4 F4 (plan §4.10, one reading per call): inside one dispatch, the floor (its deletes and `git_invocations`)
    and a commit judge (`commit_invocations`) read one production of the code the command holds (`_shell_code`). A
    member's rewrite gets its own reading, and so does the same command after `invalidate()`."""
    import _git_commit
    import _shell_code
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                    "--allow-empty", "-m", "seed"], check=True, capture_output=True)
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    builds, original = [], _shell_code._produce

    def counting(text, cwd, kind):
        builds.append(text)
        return original(text, cwd, kind)
    monkeypatch.setattr(_shell_code, "_produce", counting)

    def rewrite():
        data = json.load(sys.stdin)
        command = data["tool_input"]["command"]
        assert _git_commit.git_invocations(command, data["cwd"])  # a consumer of the command before the rewrite
        print(json.dumps({"hookSpecificOutput": {"updatedInput": {"command": command + " -q"}}}))
    rewriter = SimpleNamespace(__name__='rewriter', __file__='rewriter.py', main=rewrite)

    def ask():
        _shell_code.code(json.load(sys.stdin)["tool_input"]["command"])  # a reader that asks with no directory
    asker = SimpleNamespace(__name__='asker', __file__='asker.py', main=ask)
    judges = ((rewriter, ()), (asker, ()), (pre_bash_dispatch.dangerous_shell_guard, ()),
              (pre_bash_dispatch.baseline_classification_guard, ()))
    first = "git commit --allow-empty -m x"
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', first, str(repo)), judges)
    assert code == 0 and '"deny"' not in out, (out, err)
    assert builds == [first, first + " -q"], builds
    builds.clear()
    with _git_commit.memoized():
        _git_commit.git_invocations(first, str(repo))
        _git_commit.commit_invocations(first, str(repo))
        _git_commit.invalidate()
        _git_commit.git_invocations(first, str(repo))
    assert builds == [first, first], builds


def test_every_member_reads_one_production_of_the_command(monkeypatch, tmp_path):
    """Every member of one dispatch reads the one production of the code the command holds (`_shell_code`): a member
    that asks with no directory, or about one segment, reads the payload's, never a production of its own."""
    import _shell_code
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    builds, original = [], _shell_code._produce

    def counting(text, cwd, kind):
        builds.append(text)
        return original(text, cwd, kind)
    monkeypatch.setattr(_shell_code, "_produce", counting)
    command = ("git status --short && echo hi | wc -l; python3 -c \"print(1)\"; "
               "python3 .claude/tools/autolearn_outcomes.py list; python3 - <<'EOF'\nprint(2)\nEOF\n"
               "python3 -c \"import subprocess; subprocess.run('git status')\"")
    import ast
    parsed, parse = [], ast.parse
    monkeypatch.setattr(ast, "parse", lambda source, *a, **k: parsed.append(source) or parse(source, *a, **k))
    pre_bash_dispatch.decide(json.loads(payload('Bash', command, str(tmp_path))))
    assert builds == [command], builds
    program = "import subprocess; subprocess.run('git status')"
    assert parsed.count(program) == 1, parsed.count(program)  # every reader of its launches reads one parse


def test_the_floors_absent_delete_rewriter_reads_the_payloads_production(monkeypatch, tmp_path):
    """On the floor's deny path its absent-delete rewriter reads the deletes of the payload's one production of the
    command (`_shell_code`), never a production of each top-level segment."""
    import _shell_code
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    builds, original = [], _shell_code._produce

    def counting(text, cwd, kind):
        builds.append(text)
        return original(text, cwd, kind)
    monkeypatch.setattr(_shell_code, "_produce", counting)
    command = 'echo a; rm -rf "$X"; echo b'
    decision = pre_bash_dispatch.decide(json.loads(payload('Bash', command, str(tmp_path))))
    assert '"deny"' in json.dumps(decision), decision
    assert builds == [command], builds


def test_git_import_fallback_sees_launcher_bodies():
    for launcher in ('bash -c', 'sh -c', 'bash -lc', 'bash -o pipefail -c', 'eval'):
        stub = pre_bash_dispatch._floor_stub('baseline_classification_guard', 'planted fault',
                                             pre_bash_dispatch._commits, 'git commit')
        code, out, err = pre_bash_dispatch.dispatch(payload('Bash', launcher + " 'git commit -m x'"), ((stub, ()),))
        assert code == 2 and 'baseline_classification_guard' in err, (launcher, code, out, err)
        code, out, err = pre_bash_dispatch.dispatch(payload('Bash', launcher + " 'printf git commit'"), ((stub, ()),))
        assert code == 0, (launcher, code, out, err)


def test_the_floor_git_check_judges_launcher_commit(monkeypatch):
    member = pre_bash_dispatch.dangerous_shell_guard
    argv = ()
    monkeypatch.setattr(member, 'commit_verdict', lambda *_a, **_k: 'planted commit floor verdict')
    for launcher in ('bash -c', 'sh -c', 'bash -lc', 'bash -o pipefail -c', 'eval'):
        code, out, err = pre_bash_dispatch.dispatch(payload('Bash', launcher + " 'git commit -m x'"), ((member, argv),))
        assert 'planted commit floor verdict' in out + err and '"deny"' in out, (launcher, code, out, err)
        code, out, err = pre_bash_dispatch.dispatch(payload('Bash', launcher + " 'git status --short'"), ((member, argv),))
        assert code == 0 and '"deny"' not in out, (launcher, code, out, err)


def main():
    failures = []
    tmp = tempfile.mkdtemp(prefix="pbd_")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=os.path.join(tmp, "state"),
               CLAUDE_PROJECT_DIR=REPO, PYTHONIOENCODING="utf-8")

    def check(label, cond, detail=""):
        print("%-4s %s" % ("ok" if cond else "FAIL", label))
        if not cond:
            failures.append(label + (": " + detail[:300] if detail else ""))

    # A broken import would otherwise register a stub silently and this generic parity harness
    # would never notice. Hook order is pinned in tests/floor/test_floor_index_fold.py.
    check("baseline_classification_guard import did not fall back to the stub",
          getattr(pre_bash_dispatch, "_BASELINE_GUARD_IMPORT_ERROR", "unset") is None)
    check("approving_gates import did not fall back to its stub",
          getattr(pre_bash_dispatch, "_APPROVING_GATES_IMPORT_ERROR", "unset") is None)
    stub_code, stub_out, stub_err = pre_bash_dispatch.run_hook(
        pre_bash_dispatch._advisory_stub("approving_gates", "ImportError: planted",
                                         "no harness action is auto-approved"), (), "{}")
    check("a failed approver import reports on user stderr and approves nothing",
          stub_code == 1 and stub_out == "" and "approving_gates" in stub_err and "planted" in stub_err,
          repr((stub_code, stub_out, stub_err)))

    names = [os.path.basename(m.__file__) for m, _argv in pre_bash_dispatch.HOOKS]
    check("bash_backslash_fidelity.py stays last: it rewrites the command, so every deny must win first",
          names[-1] == "bash_backslash_fidelity.py", repr(names))

    # A floor guard that cannot import must block the action it guards, never crash the dispatcher with a
    # non-2 exit, and never block a command that only names its noun. The rows run in an empty planted
    # repo, so no state of the live checkout decides a row first. The floor's git check judges every shell call.
    floor_repo = os.path.join(tmp, "floor_repo")
    os.makedirs(floor_repo)
    subprocess.run(["git", "init", "-q"], cwd=floor_repo, check=True, capture_output=True)
    floor_rows = {
        "dangerous_shell_guard": (("a git command", "git status --short", True),
                                  ("a command that never names git", "echo hello", True)),
        "baseline_classification_guard": (("a commit", "git commit -m x", True),
                                          ("a command that only names a commit", "echo commit", False)),
    }
    for guard, rows in floor_rows.items():
        break_floor = (
            "import sys, runpy\n"
            "class Planted:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == %r:\n"
            "            raise ImportError('planted floor import failure')\n"
            "sys.meta_path.insert(0, Planted())\n"
            "sys.argv = [%r]\n"
            "runpy.run_path(%r, run_name='__main__')\n" % (guard, DISPATCH, DISPATCH))
        for label, command, should_block in rows:
            proc = run([sys.executable, "-c", break_floor], payload("Bash", command, floor_repo), env, cwd=floor_repo)
            check("a %s import failure %s: %s" % (
                      guard, "denies" if should_block else "does not block", label),
                  (proc.returncode == 2) == should_block and (not should_block or guard in proc.stderr),
                  "exit %s: %s" % (proc.returncode, proc.stderr[-400:]))
    # bash_length_guard is an advisory: its import failure reaches the user's stderr and blocks nothing.
    break_advisory = break_floor.replace(repr(guard), repr("bash_length_guard"), 1)
    proc = run([sys.executable, "-c", break_advisory], payload("Bash", "git commit -m x", floor_repo), env, cwd=floor_repo)
    check("a bash_length_guard import failure reports on stderr and does not block a commit",
          proc.returncode == 0 and "bash_length_guard" in proc.stderr,
          "exit %s: %s" % (proc.returncode, proc.stderr[-400:]))

    def planted_deny_main():
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "planted deny wins"}}))

    planted_deny = SimpleNamespace(__name__="planted_deny", __file__="planted_deny.py",
                                   main=planted_deny_main)
    digest_repo = os.path.join(tmp, "digest_repo")
    os.makedirs(os.path.join(digest_repo, ".claude", "tools"))
    with open(os.path.join(digest_repo, ".claude", "tools", "session_digest.py"), "w", newline="\n") as fh:
        fh.write("# fixture\n")
    for git_args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", *git_args], cwd=digest_repo, check=True, capture_output=True)
    digest_payload = payload(
        "Bash", "python3 .claude/tools/session_digest.py --session abc123 --brief", digest_repo)
    approver_at = [m for m, _ in pre_bash_dispatch.HOOKS].index(pre_bash_dispatch.approving_gates)
    planted_chain = (*pre_bash_dispatch.HOOKS[:approver_at], (planted_deny, ()),
                     *pre_bash_dispatch.HOOKS[approver_at:])
    project_before = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = digest_repo
    try:
        control = pre_bash_dispatch.dispatch(digest_payload)
        planted = pre_bash_dispatch.dispatch(digest_payload, hooks=planted_chain)
    finally:
        if project_before is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = project_before

    def decision_of(result):
        try:
            return json.loads(result[1]).get("hookSpecificOutput", {}) if result[1] else {}
        except ValueError:
            return {}
    check("control: the same chain without the plant approves the digest",
          control[0] == 0 and decision_of(control).get("permissionDecision") == "allow", control[2])
    check("a planted deny just ahead of the approver beats its digest approval",
          planted[0] == 0 and decision_of(planted).get("permissionDecision") == "deny"
          and decision_of(planted).get("permissionDecisionReason", "").startswith("planted deny wins"),
          planted[2])
    check("a deny reason keeps the guard's text and adds one line: nothing in the command ran",
          decision_of(planted).get("permissionDecisionReason", "") == "planted deny wins\nNothing in this command ran.",
          decision_of(planted).get("permissionDecisionReason", "")[-200:])

    def planted_block_main():
        sys.stderr.write("planted block\n")
        return 2

    planted_block = SimpleNamespace(__name__="planted_block", __file__="planted_block.py",
                                    main=planted_block_main)
    blocked = pre_bash_dispatch.dispatch(digest_payload, hooks=((planted_block, ()),))
    check("an exit-2 block keeps its stderr and adds the same nothing-ran line",
          blocked[0] == 2 and blocked[2] == "planted block\nNothing in this command ran.",
          repr(blocked))
    def echoed_deny_main():
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "guard text\nNothing in this command ran."}}))

    echoed_deny = SimpleNamespace(__name__="echoed_deny", __file__="echoed_deny.py", main=echoed_deny_main)
    echoed = pre_bash_dispatch.dispatch(digest_payload, hooks=((echoed_deny, ()),))
    check("a reason that already ends with the line does not print it twice",
          decision_of(echoed).get("permissionDecisionReason", "").count("Nothing in this command ran.") == 1,
          repr(echoed))

    # One tool call reads one repo state: the chain runs inside _git_commit.memoized(), so the sub-hooks'
    # repeated read-only git queries spawn git once.
    import _git_commit
    seen_memo = []
    probe = SimpleNamespace(__name__="memo_probe", __file__="memo_probe.py",
                            main=lambda: seen_memo.append(_git_commit._memo is not None) or 0)
    pre_bash_dispatch.dispatch(digest_payload, hooks=((probe, ()),))
    check("the chain runs inside _git_commit.memoized(), and the cache ends with the call",
          seen_memo == [True] and _git_commit._memo is None, "seen=%s after=%r" % (seen_memo, _git_commit._memo))

    # A floor guard that crashes denies; an advisory that crashes stays silent to the model.
    def crash():
        raise RuntimeError("planted crash")
    floor = SimpleNamespace(__name__="planted_floor", __file__="planted_floor.py", main=crash, FAIL_CLOSED=True)
    advisory = SimpleNamespace(__name__="planted_advisory", __file__="planted_advisory.py", main=crash)
    floor_result = pre_bash_dispatch.dispatch(digest_payload, hooks=((floor, ()),))
    advisory_result = pre_bash_dispatch.dispatch(digest_payload, hooks=((advisory, ()),))
    check("a FAIL_CLOSED sub-hook that raises blocks the call and names its crash",
          floor_result[0] == 2 and "planted_floor" in floor_result[2] and "planted crash" in floor_result[2],
          repr(floor_result)[:300])
    check("a sub-hook without FAIL_CLOSED that raises is reported on stderr and the call proceeds",
          advisory_result[0] == 0 and "planted crash" in advisory_result[2], repr(advisory_result)[:300])
    check("a fault in the floor's git check denies every shell call, and baseline_classification_guard is FAIL_CLOSED",
          pre_bash_dispatch._FLOOR_MEMBERS["dangerous_shell_guard"][0]("echo hello", ".") is True
          and getattr(pre_bash_dispatch.baseline_classification_guard, "FAIL_CLOSED", False) is True)
    builds = pre_bash_dispatch._FLOOR_MEMBERS["editor_live_build_guard"][0]
    for command, selected in (("dotnet build", True), ('dot""net build', True), ("dot\\net test", True),
                              ("pwsh -File run_test_suite.ps1 -Ignore''Editor", True), ("echo hi", False)):
        check("a broken editor_live_build_guard's stub selects a build by the word it runs: %s" % command,
              builds(command, ".") is selected)

    cases = [
        ("Bash", "git status --short | head -3"),
        ("Bash", "rm -rf build_out"),
        ("Bash", "cd . && git status --short"),
        ("Bash", 'cd "%s" && git status --short' % REPO.replace("\\", "/")),
        ("Bash", "find . -name x"),
        ("PowerShell", "Get-ChildItem"),
        ("Monitor", "git status"),
    ]
    for tool, command in cases:
        # Distinct session ids: advisories dedupe per session, so a shared id would let the
        # standalone pass consume the nudge the dispatcher pass is then measured against.
        label = "%s `%s`" % (tool, command[:40])
        s_blocked, s_decision, s_contexts = standalone_verdict(payload(tool, command), env)
        i_blocked, i_decision, i_context = dispatcher_verdict_in_process(payload(tool, command), env)
        d_blocked, d_decision, d_context, proc = dispatcher_verdict(payload(tool, command), env)
        check(label + " — blocked parity (%s)" % s_blocked,
              s_blocked == i_blocked == d_blocked, proc.stderr)
        if not s_blocked:
            check(label + " — decision parity (%s)" % s_decision,
                  s_decision == i_decision == d_decision, repr((s_decision, i_decision, d_decision)))
            check(label + " — every standalone advisory present (%d)" % len(s_contexts),
                  all(c in i_context for c in s_contexts) and all(c in d_context for c in s_contexts)
                  and bool(i_context) == bool(s_contexts) == bool(d_context),
                  (i_context + d_context)[:300])
            check(label + " — exit 0", proc.returncode == 0, proc.stderr)

    # One spawned case per sub-hook entry: its own CLI agrees with the in-process call on the same payload.
    probe = "git status --short"
    for hook in SUB_HOOKS:
        in_code, _out, _err, in_out = _hook_call.call(os.path.join(HOOKS_DIR, hook[0]), payload("Bash", probe),
                                                      env=env, argv=hook[1])
        p_code, p_err, p_out = sub_hook_cli_verdict(hook, payload("Bash", probe), env)
        check("%s CLI run matches the in-process verdict" % hook[0],
              p_code in (0, 2) and "Traceback" not in p_err
              and (p_code == 2) == (in_code == 2)
              and p_out.get("permissionDecision") == in_out.get("permissionDecision"),
              "spawned exit %s %r vs in-process exit %s %r" % (p_code, p_out, in_code, in_out))

    # A planted violation must FIRE through the dispatcher, not just agree with a silent chain.
    # The delete's target is the call's own cwd-relative path: the repo may sit under the system temp, which
    # the guard exempts, so the planted call runs from the filesystem root, never from where the proof lives.
    d_blocked, _, _, proc = dispatcher_verdict(payload("Bash", "rm -rf build_out", os.path.abspath(os.sep)), env)
    said = proc.stderr + hso(proc).get("permissionDecisionReason", "")
    check("rm -rf is blocked through the dispatcher (a deny naming it)", d_blocked and "rm" in said, said)
    check("a block carries only the guard's own text", "guard's purpose" not in said, said[-300:])

    p = run([sys.executable, DISPATCH], "not json", env)
    check("malformed payload exits 0 silent", p.returncode == 0 and not p.stdout.strip(), p.stderr)
    p = run([sys.executable, DISPATCH], payload("Read", ""), env)
    check("non-matching tool_name exits 0 silent", p.returncode == 0 and not p.stdout.strip(), p.stderr)

    if failures:
        print("\nFAILED:\n  " + "\n  ".join(failures))
        sys.exit(1)
    print("all ok")


def test_sidecar_doctrine_fault_denies_any_call_and_its_failed_import_only_a_launch(monkeypatch):
    # The sidecar gate stands in front of paid spend. A loaded gate that raises denies whatever the call: the crash left
    # it unjudged. Its failed import denies only a launch, the one command its matcher selects.
    monkeypatch.setattr(pre_bash_dispatch.run_call_router, 'route', lambda _: ({}, []))
    def boom():
        raise ModuleNotFoundError("No module named 'planted_gone'")
    member = SimpleNamespace(__name__='sidecar_dispatch_context', __file__='sidecar_dispatch_context.py', main=boom)
    launch = 'bash .claude/scripts/codex_sidecar.sh -m sol "do x"'
    for command in (launch, 'git status --short'):
        code, out, err = pre_bash_dispatch.dispatch(payload('Bash', command), ((member, ()),))
        assert code == 2 and 'planted_gone' in err, (command, code, out, err)
    stub = pre_bash_dispatch._failed_import('sidecar_dispatch_context', ImportError('planted import'))
    code, _, err = pre_bash_dispatch.dispatch(payload('Bash', launch), ((stub, ()),))
    assert code == 2 and 'planted import' in err, (code, err)
    code, out, err = pre_bash_dispatch.dispatch(payload('Bash', 'git status --short'), ((stub, ()),))
    assert code == 0, (code, out, err)


def test_the_sidecar_doctrine_gate_runs_in_the_bash_chain():
    # D27: a sidecar launch is denied until the doctrine is in context; the denial is test_sidecar_dispatch_context's.
    wired = [getattr(m, '__name__', '') for m, _ in pre_bash_dispatch.HOOKS]
    assert 'sidecar_dispatch_context' in wired, wired


def test_the_dispatcher_keeps_no_list_of_unwired_hooks():
    # An unwired hook is deleted with its file; a list of names that nothing runs only hides a dead file from the registration check.
    assert not hasattr(pre_bash_dispatch, 'UNWIRED')


if __name__ == "__main__":
    from _case_pool import run_sharded, shard
    # The one script block is a case of its own: it runs on the first shard, and its decisions are not splittable.
    chosen = shard()
    script = main() if chosen is None or chosen[0] == 0 else 0
    sys.exit(run_sharded(__file__) or script)
