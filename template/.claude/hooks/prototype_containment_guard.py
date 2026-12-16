#!/usr/bin/env python3
"""Keep the prototype registry total at commit time: two checks of one commit, both read from `.claude/prototype_registry.md`.

1. CONTAINMENT. Keep throwaway prototype files off every non-`prototype/*` branch.
2. TOTALITY. Every `// PROVISIONAL(<slug>)` marker staged in a `.cs` file must have a registry entry (documented
   home: `.claude/skills/prototype/SKILL.md` -> `## PROVISIONAL`). The guard sees `.cs` markers only: a scene-only
   provisional surface has no marker to key on, so its registry obligation is author discipline plus the promotion
   sweep (SKILL.md -> `## Promotion`). Registry presence is read from the commit's own tree (index first, HEAD
   fallback), so a marker backfill onto an existing slug needs no registry restage.

Both checks run on every commit and a deny from either blocks it; two denies share one reason. Each is fail-open on
its own, so a fault in one never silences the other.

`prototypes/` (lowercase, plural, repo root) is the throwaway home owned by the
`prototype` skill -- code written to answer one question, usually never merged. The
csproj carries a blanket `<Compile Remove="prototypes\\**\\*.cs" />` plus a per-slug
`<Compile Include>` allowlist, which covers `.cs` ONLY. Godot does not compile scenes,
so a `prototypes/**/*.tscn` or `.tres` that lands on `main` is fully live: it loads,
and a registry whose scan root covers it would register it. This guard is the second
mechanical layer -- commit-time, extension-agnostic.

DEFAULT-DENY WITH A NAMED ALLOWLIST. A slug carrying a non-`absorbed` row in
`.claude/prototype_registry.md` may land on any branch; every other slug is denied off
a `prototype/*` branch exactly as before. The registry row is the point: its Condition
column must name what retires the surface, so shipping provisional code is a deliberate
act that records its own exit. Keeping the code at `prototypes/<slug>/` rather than
relocating it on promotion is intentional -- the path is what advertises that the code
is still provisional, and moving it would hide precisely that.

The rule's documented home is `.claude/skills/prototype/SKILL.md` -> `## Containment`.
Hooks ENFORCE, they never LEGISLATE: this file is unreadable to a human following
doctrine, invisible to `/rule_consistency`, and silent whenever the `Bash` matcher
misses (a PowerShell, IDE, or Godot-editor commit). Read the skill for the rule.

ENFORCEMENT, NOT INSURANCE. Staging a `prototypes/` path is git-legal today --
`prototypes` appears in NO `.gitignore` and NO `project.godot`, only in the csproj
lines above -- so this guards a surface that is genuinely reachable and currently
empty, not one the toolchain already makes impossible.

FAIL-OPEN. Every path that is not a fully-resolved three-way match ALLOWS: detached
HEAD, a `git` call exiting non-zero, an empty staged list, a payload that does not
parse. The matcher is `Bash`, so a fail-closed crash would wedge every commit in
every future session; a fail-open crash loses one catch on a rare authoring mistake.
A swallowed exception writes one line to stderr so the miss is never silent.

Coverage gaps, stated rather than implied:
  - A commit made outside the `Bash` tool (PowerShell, an IDE, the Godot editor)
    is not seen at all.
  - RUNTIME registration is a separate hole this guard cannot close. Registration
    in this project is by directory placement, so a registry whose scan root
    covered the repo root would pick up `prototypes/**/*.tres` on `main` with no
    commit involved. Verified 2026-08-12: every production `ResourceCollection`
    scan root is a specific subtree (`res://Global/Traits`, `res://Spells`,
    `res://Ingredients`, `res://Synergies`, `res://Global/Categories/`,
    `res://Global/Attributes/`, `res://Global/InputActions/`) and
    `LevelContentIndex` defaults to `res://Dungeon` -- none is repo-root
    recursive, so commit-time containment is sufficient TODAY. The test-side
    `Tests/Framework/ResourceFileCollector` DOES default to `res://` recursively;
    it excludes `.godot/.git/.claude/harness-baseline/obj/bin` but not
    `prototypes/`. Adding a repo-root-recursive RUNTIME scan root would reopen
    this hole and needs a load-time lever, not this guard.

Mode:
    prototype_containment_guard.py --hook   # PreToolUse: on a `git commit` --
                                            #   deny `prototypes/` paths off a
                                            #   `prototype/*` branch;
                                            #   ADVISORY (allow) naming non-prototype
                                            #   paths staged ON a `prototype/*` branch --
                                            #   they land only there and die at parking
                                            #   (SKILL.md -> ## Extraction);
                                            #   deny a staged PROVISIONAL marker whose
                                            #   slug has no registry entry; ADVISORY
                                            #   when the registry is staged with no marker

Commit scope is `hooks/_commit_scope.py`: it names the invocations that publish the index and the
paths a merge authors.

There is deliberately no `--worktree` mode: it would report on files that already
exist, and `prototypes/` does not exist on `main` -- a SessionStart sweep would
cost a subprocess every session to report nothing. If one is ever added it gets
registered at SessionStart in the same commit (an unregistered mode is an orphan).
"""
import json
import os
import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

PROTOTYPE_BRANCH_PREFIX = "prototype/"
PROTOTYPES_DIR = "prototypes/"
REGISTRY_PATH = ".claude/prototype_registry.md"

# A registry table row: `| <slug> | ... | <status> |`. Only the first and last cells are
# read -- everything between is prose for humans.
REGISTRY_ROW = re.compile(r"^\|\s*([a-z0-9-]+)\s*\|.*\|\s*([a-z]+)\s*\|\s*$")
# Statuses that still ship. An ALLOWLIST, not a blacklist of the retired one: the registry's
# column contract defines exactly active -> absorbing -> absorbed, so any value outside this
# set -- including a misspelled `absorbed` that still matches REGISTRY_ROW -- must deny.
SHIPPING_STATUSES = ("active", "absorbing")
MARKER_RE = re.compile(r"PROVISIONAL\(([a-z0-9-]+)\)")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _git_run  # noqa: E402
from _git_commit import commit_invocations  # noqa: E402
from _commit_scope import publication, publishes_index  # noqa: E402


# The commit's GIT_* variables, set by hook() from the invocation it judges: every git read below uses
# the index that commit publishes (`GIT_INDEX_FILE=<f> git commit`).
_COMMIT_GIT_ENV = {}


def _git(args, repo=None):
    """git stdout on success; None on ANY failure (fail-open signal).

    `repo` mirrors the command's own `git -C <path>` so branch and index are read
    from the repo the commit actually targets -- a `.claude/worktrees/*` checkout
    has its own branch and its own index, and querying this one instead would
    silently answer about the wrong tree.
    """
    return _git_run.soft_text(args, prefix=("-C", repo) if repo else (), env=_COMMIT_GIT_ENV)


def current_branch(repo=None):
    """Branch name, or None when git failed. Detached HEAD reports the literal 'HEAD'."""
    out = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    return None if out is None else out.strip()


def staged_paths(repo=None, rest=()):
    """Paths the commit will publish (index, plus `-a` / `--amend` / pathspec widening per
    `_git_commit.staged_paths`), posix-normalized. None when git failed; [] when none."""
    paths, _failed = publication("commit", rest, repo or ".", _COMMIT_GIT_ENV).selection
    return None if paths is None else sorted(paths)


def staged_prototype_paths(repo=None):
    """Staged paths under `prototypes/`. None when git failed; [] when none staged."""
    paths = staged_paths(repo)
    if paths is None:
        return None
    return [p for p in paths if p.startswith(PROTOTYPES_DIR)]


def registered_slugs(repo=None):
    """Slugs the registry currently ships, i.e. every non-`absorbed` row.

    An unreadable or absent registry returns the empty set, which denies every
    prototype path -- the pre-registry behaviour. That is the safe direction: a
    missing allowlist must not read as "allow everything".
    """
    root = pathlib.Path(repo) if repo else pathlib.Path.cwd()
    try:
        text = (root / REGISTRY_PATH).read_text(encoding="utf-8")
    except Exception:
        return set()
    slugs = set()
    for line in text.splitlines():
        match = REGISTRY_ROW.match(line.strip())
        if match and match.group(2) in SHIPPING_STATUSES:
            slugs.add(match.group(1))
    return slugs


def path_slug(path):
    """`prototypes/<slug>/...` -> `<slug>`; None for a bare file directly under prototypes/."""
    parts = path.split("/")
    return parts[1] if len(parts) > 2 else None


def allow():
    print("{}")
    return 0


def _deny_unregistered(branch, paths):
    listing = "".join(f"\n  {p}" for p in paths)
    return (
        f"Blocked: {len(paths)} staged path(s) under `prototypes/` on branch `{branch}` "
        f"whose slug is not a shipped entry in {REGISTRY_PATH}."
        f"{listing}\n\n"
        "`prototypes/` is throwaway by default and belongs only on a never-merged "
        "`prototype/<slug>` branch. The csproj exclusion covers `.cs` ONLY -- a `.tscn` "
        "or `.tres` that lands here is fully live, and registration in this project is "
        "by directory placement.\n\n"
        "Three ways forward. Unstage them (`git rm --cached <path>`); or move the work "
        f"onto a `prototype/<slug>` branch; or, if this surface is genuinely shipping "
        f"provisionally, add its row to {REGISTRY_PATH} -- which requires naming the "
        "condition that retires it -- and opt the slug into compilation in "
        "{{PROJECT_NAME}}.csproj. Rule: .claude/skills/prototype/SKILL.md -> ## Containment."
    )


def _warn_prototype_branch(paths, branch):
    """Advisory on a prototype branch: non-prototype paths staged there die at parking."""
    listing = "".join(f"\n  {p}" for p in paths)
    return (
        f"On prototype branch `{branch}`: staged non-prototype paths land only on this "
        f"branch and die when it is parked:{listing}\n\n"
        "If any are main-worthy (a production fix, harness/memory write, incidental "
        "fix), extract them to main per .claude/skills/prototype/SKILL.md -> "
        "## Extraction. The branch itself is never merged."
    )


def _deny_unmarked(missing):
    return (
        f"Blocked: staged .cs file(s) carry PROVISIONAL marker(s) with no registry "
        f"entry: {', '.join(missing)}.\n\n"
        "Every // PROVISIONAL(<slug>) marker needs a matching row in "
        "`.claude/prototype_registry.md` (read from the commit's own tree — an entry "
        "already in HEAD counts). Add the row to this commit, or reword the marker. "
        "Rule: .claude/skills/prototype/SKILL.md -> ## PROVISIONAL."
    )


def _index_text(path, repo=None):
    """Content of `path` in the index; None when unstaged or git failed."""
    return _git(["show", ":" + path], repo)


def _registry_text(repo=None):
    """Registry from the commit's own tree: index first, HEAD fallback."""
    text = _index_text(REGISTRY_PATH, repo)
    if text is None:
        text = _git(["show", "HEAD:" + REGISTRY_PATH], repo)
    return text


def _marker_slugs(repo=None):
    """Slugs of PROVISIONAL markers across the staged .cs contents THIS commit authors; None on
    git failure. A merge re-commits a parent's markers, which were judged on the parent's ref."""
    paths = staged_paths(repo)
    if paths is None:
        return None
    paths = publication("commit", (), repo or ".", _COMMIT_GIT_ENV).authored(paths)
    slugs = []
    for path in paths:
        if not path.lower().endswith(".cs"):
            continue
        text = _index_text(path, repo)
        if text is None:
            continue  # deleted .cs or git failure on this file — skip, not deny
        for match in MARKER_RE.finditer(text):
            if match.group(1) not in slugs:
                slugs.append(match.group(1))
    return slugs


def _missing_slugs(slugs, registry):
    if not registry:
        return list(slugs)
    return [s for s in slugs if not re.search(rf"\b{s}\b", registry)]


def _containment(commit):
    """`("deny" | "advise", text)` for the commit's `prototypes/` paths, or None."""
    repo = commit.cwd
    branch = current_branch(repo)
    if not branch or branch == "HEAD":
        return None
    published = publication(commit.sub, commit.rest, repo, commit.git_env)
    paths, _failed = published.selection
    if paths is None:
        return None
    paths = published.authored(sorted(paths))
    if branch.startswith(PROTOTYPE_BRANCH_PREFIX):
        non_proto = [p for p in paths if not p.startswith(PROTOTYPES_DIR)]
        return ("advise", _warn_prototype_branch(non_proto, branch)) if non_proto else None
    proto_paths = [p for p in paths if p.startswith(PROTOTYPES_DIR)]
    if proto_paths:
        shipped = registered_slugs(repo)
        unregistered = [p for p in proto_paths if path_slug(p) not in shipped]
        if unregistered:
            return ("deny", _deny_unregistered(branch, unregistered))
    return None


def _totality(commit):
    """`("deny" | "advise", text)` for the commit's PROVISIONAL markers and registry, or None."""
    repo = commit.cwd
    paths = staged_paths(repo, commit.rest)
    if paths is None:
        return None
    paths = publication("commit", (), repo or ".", _COMMIT_GIT_ENV).authored(paths)
    slugs = _marker_slugs(repo)
    if slugs is None:
        return None
    if slugs:
        missing = _missing_slugs(slugs, _registry_text(repo))
        return ("deny", _deny_unmarked(missing)) if missing else None
    if any(p == REGISTRY_PATH for p in paths):
        return ("advise",
                "Registry staged with no PROVISIONAL markers in this commit — fine "
                "for a scene-only provisional surface; ensure the entry's Surface "
                "column names the files. Rule: .claude/skills/prototype/SKILL.md -> "
                "## PROVISIONAL.")
    return None


def _verdict(results):
    """Print one hook answer for the checks' results: every deny joined, else every advisory joined, else `{}`."""
    denies = [text for kind, text in results if kind == "deny"]
    if denies:
        output = {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                  "permissionDecisionReason": "\n\n".join(denies)}
    else:
        advice = [text for _kind, text in results]
        if not advice:
            return allow()
        output = {"hookEventName": "PreToolUse", "additionalContext": "\n\n".join(advice)}
    print(json.dumps({"hookSpecificOutput": output}))
    return 0


def hook():
    try:
        data = json.load(sys.stdin)
        if data.get("tool_name") != "Bash":
            return allow()
        command = data.get("tool_input", {}).get("command", "") or ""
        commits = [c for c in commit_invocations(command, data.get("cwd") or ".")
                   if publishes_index(c.sub, c.rest)]
        if not commits:
            return allow()
        commit = commits[-1]
        global _COMMIT_GIT_ENV
        _COMMIT_GIT_ENV = commit.git_env
    except Exception as exc:  # fail-open: a wedged Bash matcher is worse than a missed catch
        print(f"[prototype-containment-guard] fail-open, allowing: {exc!r}", file=sys.stderr)
        return allow()
    results = []
    for check in (_containment, _totality):
        try:
            result = check(commit)
        except Exception as exc:  # each check fails open alone
            print(f"[prototype-containment-guard] {check.__name__} fail-open, allowing: {exc!r}", file=sys.stderr)
            continue
        if result is not None:
            results.append(result)
    return _verdict(results)


def main():
    args = sys.argv[1:]
    if args and args[0] == "--hook":
        return hook()
    print(__doc__.strip().splitlines()[0], file=sys.stderr)
    print("Usage: prototype_containment_guard.py --hook  (reads a PreToolUse payload on stdin)",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
