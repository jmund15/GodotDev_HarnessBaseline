#!/usr/bin/env python3
"""The workflow templates under `.claude/templates/workflows/` stay project-neutral and in step with each project's copy.

A project copies the templates to `.github/workflows/` once; its copy may differ in its project values only: the
cap literals (`timeout-minutes` values and `--cap-minutes` arguments), which stay literals because
`main_check.parse_job_minutes` reads the job timeout as text, and the repository's secret names (`*_TOKEN`).
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.normpath(os.path.join(HERE, '..'))
ROOT = os.path.dirname(CLAUDE)
TEMPLATES = os.path.join(CLAUDE, 'templates', 'workflows')
LIVE = os.path.join(ROOT, '.github', 'workflows')
NAMES = ('land.yml', 'main_check.yml', 'main_check_full.yml')
sys.path.insert(0, os.path.join(CLAUDE, 'scripts'))
import main_check

failures = []


def check(name, ok):
    print(('PASS ' if ok else 'FAIL ') + name)
    if not ok:
        failures.append(name)


def read(path):
    with open(path, encoding='utf-8', newline='') as fh:
        return fh.read()


def masked(text):
    text = re.sub(r'(timeout-minutes:\s*)\d+', r'\1N', text)
    text = re.sub(r'\b[A-Z][A-Z0-9_]*_TOKEN\b', 'TOKEN', text)
    return re.sub(r'(--cap-minutes\s+)\d+', r'\1N', text)


check('the retired land-retry template is gone',
      not os.path.exists(os.path.join(TEMPLATES, 'land-retry.yml')) and not os.path.exists(os.path.join(LIVE, 'land-retry.yml')))
check('every template exists', all(os.path.isfile(os.path.join(TEMPLATES, n)) for n in NAMES))
check('a repository secret name is a project value, masked like a cap',
      masked('token: ${{ secrets.MM_LAND_TOKEN }}') == masked('token: ${{ secrets.LAND_TOKEN }}'))

for name in NAMES:
    template = os.path.join(TEMPLATES, name)
    live = os.path.join(LIVE, name)
    if not (os.path.isfile(template) and os.path.isfile(live)):
        continue
    check('%s: the project copy equals the template, caps masked' % name, masked(read(template)) == masked(read(live)))

check('the mask hides only the cap literals',
      masked('timeout-minutes: 5\n--cap-minutes 9\n') == masked('timeout-minutes: 7\n--cap-minutes 1\n')
      and masked('name: a\n') != masked('name: b\n'))

ABSOLUTE_PATH = r'[A-Za-z]:\\|/Users/|/home/'
PINNED_RUNNER = r'runs-on:.*self-hosted'
check('the absolute-path check fires on a planted Windows path',
      bool(re.search(ABSOLUTE_PATH, 'working-directory: C:\\Users\\x\\repo')))
check('the runner check fires on a planted self-hosted label',
      bool(re.search(PINNED_RUNNER, 'runs-on: [self-hosted, some-local]')))

for name in NAMES:
    template = os.path.join(TEMPLATES, name)
    if not os.path.isfile(template):
        continue
    text = read(template)
    check('%s: no absolute path' % name, not re.search(ABSOLUTE_PATH, text))
    check('%s: no self-hosted project runner label' % name, not re.search(PINNED_RUNNER, text))

main_template = os.path.join(TEMPLATES, 'main_check.yml')
main_template_text = None
if os.path.isfile(main_template):
    text = read(main_template)
    main_template_text = text
    check('main_check: the runner and the worktree come from repository variables',
          'vars.MAIN_CHECK_RUNNER' in text and 'vars.MAIN_CHECK_DIR' in text)
    found = re.search(r'^    timeout-minutes:\s*(\d+)\s*$', text, re.MULTILINE)
    check('main_check: the job timeout is a literal main_check.parse_job_minutes reads',
          bool(found) and main_check.parse_job_minutes(text) == int(found.group(1)))

import shutil
import subprocess
import tempfile
import textwrap


def checkout_step_text(text):
    found = re.search(r'- name: Check out the tip[^\n]*\n\s+run: \|\n((?:        .*\n|\n)+)', text)
    return textwrap.dedent(found.group(1)) if found else None


def git(cwd, *args):
    subprocess.run(('git', '-C', cwd) + args, check=True, capture_output=True, text=True)


def plant(root, worktree):
    """A bare `origin` with a `main` commit, and a clone of it; a linked worktree when asked. Returns (checkout, gitdir, commondir)."""
    bare, seed, clone = (os.path.join(root, n) for n in ('origin.git', 'seed', 'clone'))
    git(root, 'init', '-q', '--bare', '-b', 'main', bare)
    git(root, 'init', '-q', '-b', 'main', seed)
    git(seed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'tip')
    git(seed, 'push', '-q', bare, 'main')
    git(root, 'clone', '-q', bare, clone)
    git(seed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'moved tip')
    git(seed, 'push', '-q', bare, 'main')
    common = os.path.join(clone, '.git')
    if not worktree:
        return clone, common, common
    wt = os.path.join(root, 'main-check')
    git(clone, 'worktree', 'add', '-q', '--detach', wt)
    return wt, os.path.join(common, 'worktrees', 'main-check'), common


def run_step(script, cwd, root):
    path = os.path.join(root, 'step.ps1')
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(script)
    return subprocess.run(('pwsh', '-NoProfile', '-NonInteractive', '-File', path), cwd=cwd, capture_output=True, text=True)


def head(cwd):
    return subprocess.run(('git', '-C', cwd, 'rev-parse', 'HEAD'), capture_output=True, text=True).stdout.strip()


def lock_cases(script):
    root = tempfile.mkdtemp(prefix='wft_')
    try:
        os.makedirs(os.path.join(root, 'a'))
        wt, gitdir, common = plant(os.path.join(root, 'a'), True)
        tip = head(os.path.join(root, 'a', 'origin.git'))
        stale, shared = os.path.join(gitdir, 'index.lock'), os.path.join(common, 'refs.lock')
        for lock in (stale, shared):
            open(lock, 'w').close()
        done = run_step(script, wt, root)
        check('lock step, worktree: exits 0 (%s)' % done.stderr.strip()[:200], done.returncode == 0)
        check('lock step, worktree: checked out at origin/main', head(wt) == tip)
        check('lock step, worktree: its own stale lock is gone and named', not os.path.exists(stale) and 'index.lock' in done.stdout)
        check('lock step, worktree: the common-dir lock remains', os.path.exists(shared))
        os.makedirs(os.path.join(root, 'b'))
        clone, gitdir, common = plant(os.path.join(root, 'b'), False)
        lock = os.path.join(gitdir, 'index.lock')
        open(lock, 'w').close()
        done = run_step(script, clone, root)
        check('lock step, plain clone: removes nothing', os.path.exists(lock) and 'index.lock' not in done.stdout)
        check('lock step, plain clone: the checkout fails on the lock', done.returncode != 0 and 'index.lock' in done.stderr)
    finally:
        shutil.rmtree(root, ignore_errors=True)


if main_template_text is not None:
    step = checkout_step_text(main_template_text)
    check('main_check: the checkout step text is extractable', step is not None)
    if step is None:
        pass
    elif shutil.which('pwsh') is None:
        check('CANNOT RUN: pwsh is absent, so the stale-lock step is unproven', False)
    else:
        lock_cases(step)

if failures:
    print('\n%d FAILED' % len(failures))
    sys.exit(1)
print('\nall passed')
