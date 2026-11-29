#!/usr/bin/env python3
"""The repository a `run_call_router` proof routes in: planted under the proof's own temp root, never the host checkout.

`build_repo` copies the harness paths a proof names from its checkout under `tmp` and commits them once, so the hook
the proof runs is that copy and the router's own `MAIN` is the plant. A consumer of either router proof may be a
bootstrapped `git init` with no commit, and a base read from the host checkout would make the proof's verdict the
host's history. `plant_checkout` writes a linked worktree's `.git` file pointing into that plant, and
`plant_agent_tool` writes the transcript prefix an Agent-tool subagent payload names.
"""
import json
import os
import shutil
import subprocess


def git(*args, cwd, ok=True):
    """`git <args>` in `cwd`; a GIT_* variable that redirects the repository is dropped, so the fixture's own
    repository is judged instead of another checkout's. A failure raises unless `ok` is False."""
    redirect = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
    r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8", timeout=120,
                       env={k: v for k, v in os.environ.items() if k not in redirect}
                       | {"GIT_TERMINAL_PROMPT": "0"})
    if ok and r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr[-300:]))
    return r


def build_repo(tmp, source, files):
    """The proof's repository: `source`'s paths in `files` copied under `tmp` and committed once. It stands where
    the router's own `MAIN` does — the hook it runs is this copy — so every worktree the proof plants is that
    repository's and every base it reads is that repository's one commit."""
    root = os.path.join(tmp, "repo")
    for rel in files:
        src, dst = os.path.join(source, rel), os.path.join(root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
        elif os.path.isfile(src):
            shutil.copyfile(src, dst)
    git("init", "-q", cwd=root)
    git("config", "core.autocrlf", "false", cwd=root)  # the worktree's bytes are the checkout's, not a global rule's
    git("add", "-A", cwd=root)
    git("-c", "user.name=rcr proof", "-c", "user.email=rcr@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "--no-verify", "-m", "planted harness tree", cwd=root)
    git("branch", "-m", "main", cwd=root)  # the ref the router's change test falls back to
    return root


def plant_checkout(tmp, name, gitdir):
    """A linked-worktree root at `tmp/name` whose `.git` file names `gitdir`: the router reads that file, so the
    worktree is this repository's without a checkout on disk."""
    root = os.path.join(tmp, name)
    os.makedirs(os.path.join(root, ".claude", "scripts"), exist_ok=True)
    with open(os.path.join(root, ".git"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("gitdir: %s\n" % gitdir)
    return root.replace("\\", "/")


def plant_agent_tool(tmp, session, agent):
    """An Agent-tool subagent's transcript prefix (`<projects>/<session>.jsonl`) and the meta file the provenance
    read finds beside it; returns the transcript path."""
    sub = os.path.join(tmp, "projects", session, "subagents")
    os.makedirs(sub, exist_ok=True)
    with open(os.path.join(sub, "agent-%s.meta.json" % agent), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"agentType": "general-purpose"}, fh)
    return os.path.join(tmp, "projects", session + ".jsonl")
