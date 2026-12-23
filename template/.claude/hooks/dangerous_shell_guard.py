#!/usr/bin/env python3
"""The loss floor (class floor): denies a shell call that would lose work git cannot give back.

`pre_bash_dispatch.py`, behind the entry `pre_bash.py`, runs it for every Bash, PowerShell and Monitor call; a fault
denies the call. It reads tokens (`_shell_place`, over `_shell_lex`) and matches simply: a rare spelling it misses is
accepted, and work outside these rules is protected by isolation (a job writes in its own worktree; main moves only
through the land branch). A git call runs in its literal `-C` directory, else `_shell_place`'s directory; under a
non-literal `-C` only the rules that read no repository state (push, commit, stash clear, reflog, gc, filter) decide.

| Call | A loss when | Channel |
|---|---|---|
| `git push` | `-f`, `--force*`, `--mirror`, `--delete`/`-d`, or a refspec starting `+` or `:`; not a dry run | consent |
| `git commit` | `--no-verify` or `-n`: git's commit-msg hook is where commits are judged | deny |
| `git reset --hard`, `checkout` with `--`, `-f` or a path on disk (no `-b`/`-B`), `restore` without `--staged`, `switch -f` | in a repository's main checkout, while `git status` shows tracked changes it would lose; a linked worktree, a submodule of one, or a repository under a `TEMP_ROOTS` root passes | deny |
| `git worktree remove -f`/`--force` | the worktree has uncommitted changes, or commits no branch holds | deny |
| `git clean -f` | the same, for untracked files | consent |
| `git stash drop`, `branch -D`, `update-ref -d` | a literal entry, branch or ref no other ref contains (a branch whose patches all sit on `HEAD` or `origin/HEAD`, as a rebasing land leaves it, passes) | deny (save to `refs/preserve/<name>`) |
| `git stash clear`, `reflog expire`, `gc --prune`, `filter-branch`, `filter-repo` | always | consent |
| `rm -r` (PowerShell: `Remove-Item -Recurse` and its aliases) | a literal target (`.git` counts as its checkout) that is a drive root or holds the home folder or the project. Else nothing under a `TEMP_ROOTS` root. Else: it holds a checkout (`.git`, or a registered worktree inside it) with uncommitted changes, commits no remote holds (standalone) or commits no branch holds (worktree); or, holding no checkout, it sits in a main checkout and holds tracked files | deny |
| the same | it sits in a main checkout and holds files git neither tracks nor ignores | consent |

A deny names the agent's own step that removes the loss. A consent loss is one only the owner may approve: in `auto`
and `default` the guard returns `ask`, and in any other mode it denies and names the dispatcher. It always asks,
because an allow rule runs a call before the client's classifier sees it and a hook `ask` still prompts
(code.claude.com/docs/en/permission-modes, hooks §PreToolUse `ask` decisions in auto mode), so the guard reads no rule.
A git read that fails where a loss is judged reads as the loss. The rule the denies cite is `CLAUDE.core.md`
§Shell Discipline.
"""
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_run import soft_text  # noqa: E402
from _shell_place import literal, places, program, resolve_path  # noqa: E402

GIT_TIMEOUT_S = 10
# Roots whose repositories are throwaway: a discard or delete there passes. A proof plants its own.
TEMP_ROOTS = (tempfile.gettempdir(),)
_RULE = " (CLAUDE.core.md §Shell Discipline) — "
_GLOBAL_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env")
_REMOVERS = ("remove-item", "rm", "ri", "del", "erase", "rd", "rmdir")


_PROMPT_MODES = frozenset(("auto", "default"))


def _project_root() -> str:
    """The checkout this guard protects: CLAUDE_PROJECT_DIR, else the repository holding this hook."""
    here = os.path.abspath(__file__)
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(os.path.dirname(here)))


def _git(args, cwd, **kw):
    return soft_text(list(args), cwd=cwd, timeout=GIT_TIMEOUT_S, **kw)


def git_parts(words, here):
    """(directory, subcommand, rest) of the git call `words` (from the program word on): `-C` values compose from
    `here`; a non-literal `-C` names a repository the words do not hold, so the directory is None (not judged)."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        word = words[i]
        if word in _GLOBAL_VALUE and i + 1 < len(words):
            if word == "-C":
                here = resolve_path(here, words[i + 1]) if here is not None and literal(words[i + 1]) else None
            i += 2
            continue
        i += 1
    return here, (words[i] if i < len(words) else ""), list(words[i + 1:])


def _opts(rest, valued=""):
    """(long option names, short letters, operands) of `rest`; a short bundle stops at a letter in `valued`, whose
    value is the bundle's rest or the next word."""
    longs, shorts, operands, skip = set(), set(), [], False
    for i, word in enumerate(rest):
        if skip:
            skip = False
        elif word == "--":
            operands += rest[i + 1:]
            break
        elif word.startswith("--"):
            longs.add(word.partition("=")[0])
        elif word.startswith("-") and len(word) > 1:
            for j, letter in enumerate(word[1:]):
                shorts.add(letter)
                if letter in valued:
                    skip = j == len(word) - 2
                    break
        else:
            operands.append(word)
    return longs, shorts, operands


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def _layout(here):
    """(top level, main checkout?) of the repository at `here`, or None outside one. A linked worktree, its
    submodules and a repository under a `TEMP_ROOTS` root are not main checkouts."""
    out = _git(["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir"], here)
    lines = (out or "").splitlines()
    if len(lines) < 3:
        return None
    top, git_dir, common = (os.path.normcase(os.path.normpath(line.strip())) for line in lines[:3])
    throwaway = any(_inside(top, os.path.normcase(os.path.realpath(root))) for root in TEMP_ROOTS if root)
    linked = os.path.normcase("/.git/worktrees/") in git_dir  # a submodule checked out in a linked worktree
    return top, git_dir == common and not linked and not throwaway


def _deny(what, loss, step):
    return "BLOCKED %s%s%s. %s" % (what, _RULE, loss, step)


# A loss the agent removes itself is denied with that step (`owner=False`); a loss only the owner may approve goes to
# the owner's prompt (`owner=True`, `verdict`).
def _found(text, owner):
    return text, owner


def _discard(sub, rest, here):
    """(untracked?, pathspec, step) of a discard, or None when the call discards nothing."""
    save = ("Commit the edits, or save and clear yours in one step (`git stash push -m <name> -- <path>`), or work in your "
            "own worktree.")
    if sub == "reset" and "--hard" in rest:
        return False, [], "Use `git reset --keep` to move HEAD and keep the edits, or run it in your own worktree."
    if sub == "checkout":
        longs, shorts, operands = _opts(rest, "bB")
        if "--" in rest:
            return False, rest[rest.index("--") + 1:] or ["."], save
        if "f" in shorts or "--force" in longs:
            return False, [], save
        paths = [] if shorts & {"b", "B"} else [w for w in operands if os.path.exists(resolve_path(here, w))]
        if paths:
            return False, paths, save
    if sub == "restore":
        longs, shorts, operands = _opts(rest, "s")
        if ("--staged" in longs or "S" in shorts) and not ("--worktree" in longs or "W" in shorts):
            return None
        return False, operands or ["."], save
    if sub == "switch":
        longs, shorts, _ = _opts(rest, "cC")
        if "f" in shorts or longs & {"--force", "--discard-changes"}:
            return False, [], save
    if sub == "clean":
        longs, shorts, operands = _opts(rest, "e")
        if ("f" in shorts or "--force" in longs) and not ("n" in shorts or "--dry-run" in longs):
            return True, operands, "Run `git clean -n`, then delete the files you made by name."
    return None


def _ref_held(name, here, own):
    """True when a ref outside `own` contains commit `name`, or `name` does not resolve (git itself refuses)."""
    sha = _git(["rev-parse", "-q", "--verify", name + "^{commit}"], here)
    if not sha:
        return True
    refs = _git(["for-each-ref", "--contains", sha.strip(), "--format=%(refname)"], here)
    return refs is not None and any(ref.strip() and ref.strip() not in own for ref in refs.splitlines())


RECENT_LANDS = 5  # commits the merge question tries, about a second each: past GIT_TIMEOUT_S git dies mid-merge and leaves temp files in the checkout


def patches_landed(name, here, onto=("HEAD", "refs/remotes/origin/HEAD")):
    """True when one of `onto` holds the work of `name`: each commit has a patch-equal one there (`git cherry`), or
    merging `name` into a recent commit there changes no file, which finds a land that squashed the commits or merged
    the lock file its own way."""
    for ref in onto:
        picked = _git(["cherry", ref, name], here)
        if picked is None:
            continue
        if not any(line.startswith("+") for line in picked.splitlines()):
            return True
        paths = (_git(["diff", "--name-only", "-z", "%s...%s" % (ref, name)], here) or "").split("\0")[:-1]
        rows = _git(["log", "--format=%H %T", "--max-count=%d" % RECENT_LANDS, ref, "--not", name, "--", *paths], here)
        trees = dict(row.split() for row in (rows or "").splitlines())
        merged = trees and _git(["merge-tree", "--write-tree", "--stdin", "--name-only", "--no-messages"], here,
                                input="".join("%s %s\n" % (commit, name) for commit in trees).encode())
        if set(re.findall(r"(?:^|\0)1\0([0-9a-f]{40,64})\0", merged or "")) & set(trees.values()):
            return True
    return False


def _preserve(what, name):
    return _found(_deny(what, "no other ref holds %s" % name, "Run `git update-ref refs/preserve/<name> %s`, then "
                                                               "the same call passes." % name), False)


def git_verdict(sub, rest, here):
    """(deny text, owner) for `git <sub> <rest>` run in `here`, or None: `owner` True where only the owner may approve
    the loss. With `here` None (a non-literal `-C`), only the rules that read no repository state decide."""
    longs, shorts, operands = _opts(rest)
    if sub == "push":
        longs, shorts, operands = _opts(rest, "o")
        if "--dry-run" in longs or "n" in shorts:
            return None
        if any(w.startswith("--force") for w in longs) or longs & {"--mirror", "--delete"} or shorts & {"f", "d"} \
                or any(w[:1] in "+:" and len(w) > 1 for w in operands):
            return _found(_deny("force or delete `git push`", "it rewrites or removes remote refs other checkouts "
                                "depend on", "Rebase onto the remote and push normally."), True)
        return None
    if sub == "commit":
        longs, shorts, _ = _opts(rest, "mFCctSu")
        if "--no-verify" in longs or "n" in shorts:
            return _found(_deny("`git commit --no-verify`", "it skips the commit-msg hook that judges every commit",
                                "Commit without `--no-verify`/`-n`."), False)
        return None
    if sub == "stash" and rest[:1] == ["clear"]:
        return _found(_deny("`git stash clear`", "every stash entry becomes unreachable", "Keep each entry with "
                            "`git update-ref refs/preserve/<name> stash@{<n>}`, then drop it by name."), True)
    if {"reflog": rest[:1] == ["expire"], "gc": any(w.startswith("--prune") for w in longs),
            "filter-branch": True, "filter-repo": True}.get(sub):
        return _found(_deny("`git %s`" % " ".join([sub] + rest[:1]), "it removes history or objects git keeps for "
                            "recovery", "Leave it to git's own schedule."), True)
    if here is None:
        return None
    if sub == "worktree" and rest[:1] == ["remove"] and ("f" in shorts or "--force" in longs):
        path = resolve_path(here, operands[-1]) if literal(operands[-1]) else ""
        why = _checkout_loss(path) if os.path.isdir(path) else None
        return _found(_deny("`git worktree remove --force`", why, "Commit that work first, then rerun it."),
                      False) if why else None
    if sub == "stash" and rest[:1] == ["drop"]:
        target = next((w for w in rest[1:] if not w.startswith("-")), "stash@{0}")
        return None if not literal(target) or _ref_held(target, here, {"refs/stash"}) else \
            _preserve("`git stash drop`", target)
    if sub == "branch" and ("D" in shorts or (("d" in shorts or "--delete" in longs)
                                                and ("f" in shorts or "--force" in longs))):
        for name in operands:
            if literal(name) and not _ref_held(name, here, {"refs/heads/" + name, "refs/remotes/" + name}) \
                    and not patches_landed(name, here):
                return _preserve("`git branch -D %s`" % name, name)
        return None
    if sub == "update-ref" and "-d" in rest:
        name = next((w for w in operands), "")
        return None if not literal(name) or _ref_held(name, here, {name, "refs/heads/" + name}) else \
            _preserve("`git update-ref -d %s`" % name, name)
    lost = _discard(sub, rest, here)
    if lost is None:
        return None
    layout = _layout(here)
    if not layout or not layout[1]:
        return None
    untracked, pathspec, step = lost
    status = _git(["status", "--porcelain", "--untracked-files=" + ("all" if untracked else "no"), "--"]
                  + pathspec, here)
    changed = None if status is None else [line for line in status.splitlines()
                                           if line.strip() and line.startswith("??") == untracked]
    if changed == []:
        return None
    return _found(_deny("`git %s` in the main checkout %s" % (sub, layout[0]),
                        "it discards changes git holds nowhere else" if changed else "its status cannot be read", step),
                  untracked)


def _checkout_loss(path):
    """Why deleting the checkout at `path` loses work, or None."""
    status = _git(["status", "--porcelain"], path)
    if status is None or status.strip():
        return "the checkout %s has uncommitted changes" % path
    if os.path.isdir(os.path.join(path, ".git")) and (_git(["log", "--branches", "--not", "--remotes", "--oneline"],
                                                          path) or "").strip():
        return "the repository %s holds commits no remote has" % path
    if os.path.isfile(os.path.join(path, ".git")) and not _ref_held("HEAD", path, ()):
        return ("the worktree %s holds commits no branch has (save them: `git -C %s update-ref "
                "refs/preserve/<name> HEAD`)" % (path, path))
    return None


def _worktrees(here):
    out = _git(["worktree", "list", "--porcelain"], here) if here and os.path.isdir(here) else None
    return [os.path.normpath(line[9:].strip()) for line in (out or "").splitlines() if line.startswith("worktree ")]


def delete_verdict(target, here):
    """(deny text, owner) for a recursive delete of the literal `target` from `here`, or None."""
    path = resolve_path(here, target)
    if os.path.basename(path).lower() == ".git":
        path = os.path.dirname(path)
    if not os.path.lexists(path):
        return None
    parent = path if os.path.isdir(path) else os.path.dirname(path)
    key = os.path.normcase(path)
    roots = (os.path.expanduser("~"), _project_root())
    if os.path.dirname(key) == key or any(_inside(os.path.normcase(os.path.abspath(r)), key) for r in roots):
        return _found(_deny("recursive delete of %s" % target, "it holds the home folder or the project, whose "
                            "untracked files no repository keeps", "Delete the folder you made by name."), False)
    real = os.path.normcase(os.path.realpath(path))
    temps = [os.path.normcase(os.path.realpath(root)) for root in TEMP_ROOTS if root]
    if any(real != temp and _inside(real, temp) for temp in temps):
        return None
    checkouts = {p for p in _worktrees(parent) + _worktrees(here) if _inside(os.path.normcase(p), key)}
    if os.path.lexists(os.path.join(path, ".git")):
        checkouts.add(path)
    for checkout in sorted(checkouts):
        why = _checkout_loss(checkout)
        if why:
            return _found(_deny("recursive delete of %s" % target, why, "Commit and push that work first, or "
                                "delete only the files you made by name."), False)
    if checkouts:
        return None
    layout = _layout(parent)
    if not layout or not layout[1]:
        return None
    if (_git(["ls-files", "--", path], parent) or "").strip():
        return _found(_deny("recursive delete of %s" % target, "it holds files tracked in the main checkout %s"
                            % layout[0], "Remove tracked files with `git rm`, or delete only untracked files by "
                                         "name."), False)
    unsaved = _git(["ls-files", "--others", "--exclude-standard", "--", path], parent)
    if unsaved is None or unsaved.strip():
        return _found(_deny("recursive delete of %s" % target, "it holds uncommitted files git does not ignore, "
                            "in the main checkout %s" % layout[0], "Delete the files you made by name."), True)
    return None


def _delete_targets(place):
    at, _ = program(place.words)
    if at >= len(place.words):
        return []
    name, args = os.path.basename(place.words[at]).lower(), place.words[at + 1:]
    if place.kind == "pwsh" and name in _REMOVERS:
        if not any(w.lower().startswith("-r") and "-recurse".startswith(w.lower()) for w in args):
            return []
        return [w for w in args if not w.startswith("-")]
    if name not in ("rm", "rm.exe"):
        return []
    longs, shorts, operands = _opts(args)
    return operands if shorts & {"r", "R"} or "--recursive" in longs else []


def _losses(command, cwd, kind):
    """(deny text, owner, spelled words) for each loss in `command`, in order."""
    for place in places(command, cwd, kind):
        spelled = [w.raw for w in place.segment.words] if place.segment is not None else list(place.words)
        at, _ = program(place.words)
        if at < len(place.words) and os.path.basename(place.words[at]).lower() in ("git", "git.exe"):
            here, sub, rest = git_parts(place.words[at:], place.here)
            found = git_verdict(sub, rest, here)
            if found:
                yield found[0], found[1], spelled
        for target in _delete_targets(place):
            found = delete_verdict(target, place.here) if literal(target) else None
            if found:
                yield found[0], found[1], spelled


def verdict(command, cwd, kind=None, mode=None):
    """("deny" or "ask", reason) for shell `command` run from `cwd` (`kind` "pwsh" for PowerShell) under the payload's
    permission `mode`, or None. A loss the agent can remove denies, wherever it sits in the command: an approved prompt
    would run it too."""
    asked = None
    for text, owner, spelled in _losses(command, cwd, kind):
        if not owner:
            return "deny", text
        asked = asked or (text, spelled)
    if asked is None:
        return None
    text, spelled = asked
    if mode in _PROMPT_MODES:
        return "ask", ("Run `%s`? Git cannot restore what this loses, so only the owner may approve it%sif no one can "
                       "answer this prompt, report the call to your dispatcher." % (" ".join(spelled), _RULE))
    return "deny", text + (" If the owner asked for this, no permission check runs after this guard in this session "
                           "(mode: %s): report the call to your dispatcher." % (mode or "none reported"))


_AWAY = ("The owner is away (`/overnight` is armed), so no one answers this prompt: park it as a Q row in the Close "
         "doc and continue the rest.")


def _owner_away(session_id) -> bool:
    """True while this session's `/overnight` run is armed: an owner prompt would stall the run until they return."""
    if not session_id:
        return False
    try:
        import overnight_ask_guard
        return overnight_ask_guard.armed(sid=session_id)
    except Exception:
        return False


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if tool not in ("Bash", "PowerShell", "Monitor") or not isinstance(tool_input, dict) \
            or not isinstance(tool_input.get("command"), str):
        return 0
    found = verdict(tool_input["command"], payload.get("cwd") or os.getcwd(), "pwsh" if tool == "PowerShell" else None,
                    payload.get("permission_mode"))
    if found:
        decision, reason = found
        if decision == "ask" and _owner_away(payload.get("session_id")):
            decision, reason = "deny", reason + " " + _AWAY
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
