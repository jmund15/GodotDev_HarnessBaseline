#!/usr/bin/env python3
"""The destructive-command check of the loss floor (class floor, T1). `pre_bash_dispatch.py`, behind the entry
`pre_bash.py`, runs it for every Bash and PowerShell call; a fault denies the call.

Blocks, each judged on the resolved target and never on the command's wording:
- Recursive/forced deletes and directory removal (rm -r/-rf, del /s, rd /s, rmdir /s, PowerShell Remove-Item
  -Recurse and its aliases) and drive format commands. Allowed: a target that is a regenerable cache inside the
  project, a `.agents`, `bin` or `obj` folder of the project or a worktree, or an `adaptation.json` `regenerable_ignored`
  output of a linked worktree, where git sees no tracked or unignored
  file under the target (`_is_ignored_output`), a path below the system temp directory (any repository in it
  included, never the protected checkout or a worktree registered to it) or below `~/.claude/plugins/cache/` holding no git repository, this session's own
  `.claude/scratch/<session id>` output, a pushed regenerable clone, a scratch folder (the project's or a registered
  worktree's) holding no git repository and no registered worktree, a folder a proof planted under `.claude/tmp`, a retired worktree (`_delete_rule`: nothing
  outside the regenerable entries, every commit pushed or landed, no open PR), a `NAME=$(mktemp -d)`
  variable the same command owns, or a folder a flagless `mkdir` of this session created, holding no git
  repository. A chained second delete, a glob in a directory part, `~`, `%`, an unresolvable target, a target a
  live peer session works in, or another session's id folder disqualifies it. A forced `rm` whose every target is
  a literal path proven absent inside `.claude/scratch/` removes nothing and is rewritten to `true`.
  `find <roots> -delete` is judged as `rm -rf <roots>`. A target the floor sees no loss in, but no repository holds
  (`_delete_rule.Unheld`: untracked files outside every checkout), passes to the runtime's consent check when the
  payload's `permission_mode` is `auto` (the classifier) or `default` (the prompt), becomes an `ask` when a
  `permissions.allow` rule would skip that check for every delete in the call (`_approving_rules`), and denies with the
  dispatcher as the next step in any other mode (`_consent_for`). A loss it observes always denies, whatever the mode,
  with the agent's step: unsaved git work, a peer's folder or worktree, the project and every folder above it, a
  repository outside scratch, a path it cannot read. A drive format denies in every mode.
- Git discards (`verdict`): `reset --hard` outside a clean worktree this session created, `clean -f`, a checkout or
  restore that overwrites an edit git holds nowhere else (outside this session's own worktrees), force-push,
  judged in every repository except a throwaway probe repository (`_probe_repository`: outside this checkout and its
  registered worktrees and strictly under the OS temp dir); another project's repository is judged as this one is,
  `branch -D` of a branch no other ref holds (and `branch -M/-C/-f` onto such a branch), `switch -f`,
  `push --delete`/`:ref`/`--mirror`, `clean` without `-f` where `clean.requireForce=false`, `update-ref -d` of a
  ref no other ref holds, `stash drop` of an entry no ref holds, `stash clear`, `reflog expire`/`delete`,
  `gc --prune` and `filter-*`. The sites whose loss the floor cannot read (`Case.unread`: force-push, `push --delete`,
  `clean`, `stash clear`, `reflog`, `gc --prune`, `filter-*`) take the delete's consent route (`_consent_for`, keyed on
  the call as spelled); the sites that observe their loss deny in every mode. A call inside a shell launcher body
  borrows no worktree ownership.
- The harness push close (`harness_push_verdict`, v1's floor guard): where the project declares no
  `adaptation.json` `main_check`, an outgoing harness commit must be the one a green close proved, with its base and
  paths; a push to a `land_prefix` branch passes, and a push source the guard cannot resolve is denied.
- Peer losses at commit: a private index over a moved stage base (`stage_record_loss`), an index whose blobs
  revert a peer's newer commit (`stale_loss`), an amend of a HEAD this session did not make (`amend_loss`), an
  index the floor cannot read (#16), a publish whose repository cannot be proved (`UNPROVED_TARGET`), and a
  commit an index write precedes in the same command where git's commit-msg hook cannot re-check it with every
  check the chain ran (`SAME_COMMAND_WRITE`, `_unhooked_publish`).

Every command is read through `_shell_lex` (a quoted span is one word, a heredoc body is data unless a shell reads it,
each body a launcher or substitution runs is judged too); `git` parsing goes through `_git_commit.py`.

Second caller: `.claude/githooks/commit-msg` runs `pre_bash_dispatch.py --commit-msg <file>` (`commit_time`), which
calls `commit_msg_check` to re-run the stage-record and peer-revert checks against the index git is about to write,
then every other commit judge; exit 1 refuses with one line. `dangerous_shell_guard.py --commit-msg <file>` runs
`commit_msg_check` alone.
"""

import json
import os
import re
import subprocess
import tempfile
from collections import namedtuple
import sys
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

_HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
if _HOOKS_DIR not in sys.path:
    sys.path.insert(0, _HOOKS_DIR)
from _shell_lex import (OPAQUE_WRAPPERS, POWERSHELLS, SHELLS, PowerShellText, base, cmd_switches, command_index,  # noqa: E402
                        command_words, executable_spans, executable_text, lex, options, ps_param, rule_matches, simples,
                        walk, _ENV_ASSIGNMENT, _RESERVED, _WRAPPERS)
from _delete_rule import (ANY_SESSION_ID, _NOT_A_WORKTREE, _UNSAFE_PATH_CHARS, Unheld, commits_landed,  # noqa: E402
                          empty_leftover, holds_only_ignored_output, holds_only_listed_output, is_regenerable_clone, remove_step, unsaved_repositories,
                          is_plant_exhaust, is_proof_plant, is_retired_worktree, names_ignored_output,
                          project_data, project_patterns, regenerable_segments, worktree_unstored)
from _own_worktree import session_created_worktree  # noqa: E402
import _git_commit  # noqa: E402
if _git_commit.lex is None:
    raise ImportError("_shell_lex failed to import: %s" % _git_commit.LEXER_ERROR)
from _shell_walk import (GLOB, bare_uses, expand_literal, literal_values, literal_word,  # noqa: E402
                         resolve_cd, resolve_path, _git_env_at, _head, _UNPROVABLE, changed_environment,
                         command_environment, moves_configuration)
from _git_commit import (common_dir, git_invocations, run_git, resolve_index, in_project, parse_commit_args,
                         _pathspec_file, commit_options, canonical_path)
from _git_options import GIT_OPTIONS, leading  # noqa: E402
from _commit_scope import (publication, publishes_index, stage_record_base, stage_record_path,  # noqa: E402
                           writes_index)
from _git_commit import bypass_declared, ref_names_created, ref_resolves, refs_created, unexpanded_hint  # noqa: E402
from _checkout_root import in_checkout, nearest_checkout, worktree_chain  # noqa: E402
from _shell_writes import _PROGRAMS, _RECURSIVE, git_config_form  # noqa: E402
import _git_run  # noqa: E402
from _transcript_calls import Call, Result, session_events  # noqa: E402


def _rm(args):
    """`rm`'s options through its one table (`_shell_writes._PROGRAMS`): a typed prefix, `--recursive` as `-r`, and
    every word after `--` an operand."""
    return options(args, *_PROGRAMS["rm"])


def _forces_removal(args: list[str]) -> bool:
    """True when `-f` or `--force` stops the delete reporting an absent operand, so deleting nothing exits 0. Only
    then does `true` stand in for the segment."""
    return bool(_rm(args).flags & {"f", "force"})


def _cmd_tree(args):
    """A cmd.exe delete of a tree or without confirmation: a `/s` or `/q` switch."""
    return any(sw[:1] in ("s", "q") for sw in cmd_switches(args))


@dataclass(frozen=True)
class Delete:
    """One delete the floor blocks, judged from the parsed words of its command (Bash and PowerShell alike; PowerShell
    text also reaches Bash through `powershell -Command "..."`). `names` are the program names it runs under
    (`_shell_lex.base`); `runs(args)` is True when the words after the name make it this delete; `message` is its deny
    text. A `tree` delete passes when every target it names is proved to lose nothing (`_deletable`), and its deny
    names what the floor allows; `judged` lists the names, as the shell runs them (`base`), whose operands are those
    targets (none: the floor cannot read its operands, so it always denies); `absent_ok(args)` is True when a run
    that removes nothing exits 0, so a delete whose every target is absent from scratch is rewritten to `true`. A new
    delete is one row and its table test."""
    key: str
    names: tuple
    runs: object
    message: str
    judged: tuple = ()
    absent_ok: object = None
    tree: bool = True
    operands: object = None   # `operands(args)` -> indices of the targets among the words after the name; None: every non-dash word

    def targets(self, args):
        """The indices of the words after the name that this delete removes."""
        return self.operands(args) if self.operands else [i for i, word in enumerate(args) if not word.startswith("-")]


def _find_roots(args):
    """The indices of a `find` call's start paths: the words after any leading `-H`/`-L`/`-P` up to the first
    expression word (`-name`, `(`, `!`). None named means find starts at `.`, which no row judges, so the delete is
    denied. An index names its source word, so no two equal spellings can trade places (F1)."""
    i = 0
    while i < len(args) and args[i] in ("-H", "-L", "-P"):
        i += 1
    roots = []
    for index in range(i, len(args)):
        if args[index].startswith(("-", "(", "!", "\\(")):
            break
        roots.append(index)
    return roots


# Each delete, in the order its deny is chosen; a word two rows' names share is the first matching row's. Plain
# `rm -f <file>` is a single-file delete and is not blocked; `git rm` is version-controlled and recoverable.
DELETES = (
    Delete("del", ("del", "erase"), _cmd_tree, "BLOCKED: Dangerous recursive delete (del /s or /q)",
           judged=("del", "erase")),
    Delete("rd", ("rd",), _cmd_tree, "BLOCKED: Dangerous recursive directory removal (rd /s)"),
    Delete("rmdir", ("rmdir",), _cmd_tree, "BLOCKED: Dangerous recursive directory removal (rmdir /s)"),
    Delete("format", ("format",), lambda args: any(re.match(r"[A-Za-z]:", a) for a in args),
           "BLOCKED: Format drive command detected", tree=False),
    Delete("rm", ("rm",), lambda args: bool(_rm(args).flags & _RECURSIVE["rm"]),
           "BLOCKED: Dangerous recursive delete (rm -r / -R / -rf)", judged=("rm",), absent_ok=_forces_removal,
           operands=lambda args: _rm(args).operand_at),
    Delete("find", ("find",), lambda args: "-delete" in args,
           "BLOCKED: Dangerous recursive delete (find -delete)", judged=("find",), operands=_find_roots),
    # PowerShell's names for Remove-Item; `-Recurse` may be spelled by any prefix (`-r`), as PowerShell binds it.
    Delete("remove-item", ("remove-item", "ri", "del", "erase", "rd", "rmdir", "rm"),
           lambda args: any(ps_param(a, "recurse") for a in args),
           "BLOCKED: Dangerous recursive delete (Remove-Item -Recurse)",
           judged=("remove-item", "ri", "del", "erase", "rm")),
)


def _git_subcommand(words, k):
    """True when `words[k]` is the subcommand of a git call in the same segment (`git -C x rm`)."""
    for j in range(k - 1, -1, -1):
        if base(words[j]) == "git":
            return j + 1 + leading(words[j + 1:])[1] == k
    return False


# Programs that read their arguments as data and run none of them: a delete word among their arguments deletes
# nothing. git reads that way only in the subcommands named (`git submodule foreach` and `git bisect run` run theirs).
_DATA_READERS = frozenset(("rg", "grep", "egrep", "fgrep", "ag", "ack", "echo", "printf", "cat", "head", "tail",
                           "less", "more", "wc", "ls", "stat", "file", "sort", "uniq", "cut", "tr", "jq", "yq",
                           "diff", "cmp", "basename", "dirname", "realpath", "readlink", "mkdir", "touch", "cd",
                           "pwd", "which", "type", "findstr", "select-string", "sls", "write-host", "write-output"))
_GIT_READERS = frozenset(("log", "show", "diff", "grep", "status", "blame", "ls-files", "ls-tree", "rev-parse",
                          "rev-list", "cat-file", "describe", "shortlog"))


# Programs that run the text piped into them: what a data reader prints into one is code, not data.
_PIPE_RUNNERS = SHELLS | POWERSHELLS | frozenset(("eval", "xargs", "cmd", "iex", "invoke-expression"))


def _pipes_into_runner(seg, following):
    """True when `seg`'s output is piped (`|`, `|&`) into the `_PIPE_RUNNERS` program that `following` runs."""
    if seg.op not in ("|", "|&") or following is None:
        return False
    nxt = [w.value for w in following.words]
    at = command_index(nxt, through=tuple(OPAQUE_WRAPPERS))
    return at < len(nxt) and base(nxt[at]) in _PIPE_RUNNERS


def _read_as_data(words, k, piped=False):
    """True when `words[k]` is an argument of a program that reads its arguments as data (`_DATA_READERS`, a git read
    subcommand), past any wrapper (`sudo`, `nice`, `env`, ...): it runs nothing there, unless its output is piped
    into a runner (`piped`), which runs it."""
    i = command_index(words, through=tuple(OPAQUE_WRAPPERS))
    if piped or i >= k:
        return False
    name = base(words[i])
    if name == "git":
        j = i + 1 + leading(words[i + 1:])[1]
        return j < k and words[j] in _GIT_READERS
    return name in _DATA_READERS


def _delete_row(words, k, piped=False):
    """The `DELETES` row of the delete `words[k]` runs with the words after it in its segment, or None. Every word
    is a candidate, not only the command position: a delete behind `sudo`, `xargs`, `find -exec` or any other
    runner is still judged, and a quoted argument (`grep "rm -rf"`) is one word, never a delete. A git subcommand
    (`git rm`) is git's own, and version-controlled; an argument of a program that reads its arguments as data
    (`rg del /src`, `git log ... format C:/x`, `echo rm -rf`) runs nothing."""
    name, args = base(words[k]), words[k + 1:]
    row = next((row for row in DELETES if name in row.names and row.runs(args)), None)
    return None if row is None or _git_subcommand(words, k) or _read_as_data(words, k, piped) else row


# A word's reading can differ from its spelling only through an expansion, a command substitution or a `~`; a
# command holding none reads the same either way, so candidate discovery skips the walk there (F1/F20).
_RESOLVED_MARKERS = ("$", "`", "~")


def _views(command, cwd):
    """[(segments, depth, values)] for `command` and every body it runs: `values` is the walk over the text the
    segments belong to, built only where a word could read differently from its spelling, else None (every
    spelling is its reading). One walk serves candidate discovery and the readers that follow it (F20). The walk
    reads the environment and the filesystem, so it lives one payload: the per-dispatch memo `pre_bash_dispatch`
    holds (`_git_commit.cached`), never the process (F7/F17)."""
    return _git_commit.cached(("views", type(command).__name__, command, cwd or ""), lambda: tuple(
        (segments, depth, literal_values(text, cwd or _project_root())
         if any(marker in text for marker in _RESOLVED_MARKERS) else None)
        for _kind, text, segments, depth in walk(command)))


def _readings(seg, values):
    """Each word of `seg` as the one word bash passes where the walk reads it, else its spelling: a program word
    that stays unread keeps today's verdict (F1/F20)."""
    if values is None:
        return [word.value for word in seg.words]
    state = values.at(seg.start)
    return [word.value if (reading := literal_word(word, state)) is None else reading for word in seg.words]


def _deletes(command, cwd=None):
    """[(row, depth, segment, index)] for each delete in `command` and every body it runs (`_shell_lex.walk`). The
    program word and the mode flags are read as bash passes them, so `RM=rm; $RM -rf src` is the row `rm -rf src`
    is; only the source spelling of a word the walk cannot read decides discovery (F20)."""
    found = []
    for segments, depth, values in _views(command, cwd):
        for n, seg in enumerate(segments):
            words = _readings(seg, values)
            piped = _pipes_into_runner(seg, segments[n + 1] if n + 1 < len(segments) else None)
            found += [(row, depth, seg, k) for k in range(len(words)) for row in [_delete_row(words, k, piped)] if row]
    return found


# Regenerable caches a recursive delete may target without asking are `_delete_rule.regenerable_segments`:
# harness caches and logs, the semantic-search index, engine and test output, Python bytecode caches. Matched by PATH SEGMENT, never substring:
# the old `\.claude[\\/](?:\.cache|logs)\b` regex passed `.claude/logs-old` and
# `.claude/.cache/../..` (the repo root). Evidence folders (`.claude/scratch`) and checkouts
# (`.claude/worktrees`) are gitignored but are NOT caches, so they stay blocked unless
# `_delete_rule` proves the target loses nothing.


def _project_root() -> str:
    """The checkout this guard protects: CLAUDE_PROJECT_DIR, else the repository holding this hook."""
    here = os.path.abspath(__file__)
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(os.path.dirname(here)))


def _inside_root(token: str, cwd: str | None) -> bool:
    """True when `token`, resolved against `cwd` (else the project root) with links followed, lies
    inside the project root. A cache segment in another checkout or the user profile is not ours."""
    root = os.path.normcase(os.path.realpath(_project_root()))
    base = cwd or _project_root()
    joined = token if (os.path.isabs(token) or re.match(r"^[A-Za-z]:", token)) else os.path.join(base, token)
    target = os.path.normcase(os.path.realpath(joined))
    try:
        return os.path.commonpath([root, target]) == root
    except ValueError:  # different drives
        return False


def _is_cache_path(token: str, cwd: str | None = None) -> bool:
    """True when `token` is a literal path at or under an allowlisted cache segment and resolves
    inside the project root."""
    if _UNSAFE_PATH_CHARS.search(token):
        return False
    parts = [p for p in token.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return False
    return regenerable_segments(parts) and _inside_root(token, cwd)


def _registered_worktrees() -> list[str]:
    """Normalized paths of the project's registered worktrees; an unreadable list holds the project root,
    so every scratch target counts as holding one and the delete stays denied."""
    root = _project_root()
    return _git_commit.cached(('worktrees', root), lambda: _list_registered_worktrees(root))


def _list_registered_worktrees(root: str) -> list[str]:
    try:
        out = _git_run.run(['-C', root, 'worktree', 'list', '--porcelain'], timeout=20)
    except OSError:
        return [_norm(root)]
    if out.returncode:
        return [_norm(root)]
    return [_norm(line[len('worktree '):]) for line in out.text.splitlines() if line.startswith('worktree ')]


_ANY_SESSION_ID = ANY_SESSION_ID


def _peer_session_folder(target: str, transcript_path: str | None) -> str | None:
    """The first name, in `target`'s path below scratch or among its direct children, that carries a session id
    other than this session's: a folder another session's output lives in. This session's own id counts only as
    a whole name, so a prefixed or extended name is a peer's."""
    sid = os.path.splitext(os.path.basename(transcript_path or ""))[0].lower()
    below = os.path.relpath(_norm(target), _norm(os.path.join(_project_root(), '.claude', 'scratch')))
    names = [p for p in below.replace("\\", "/").split("/") if p]
    try:
        names += os.listdir(target)
    except OSError:
        pass
    return next((n for n in names if _ANY_SESSION_ID.search(n) and n.lower() != sid), None)


def _peer_working_in(target: str, transcript_path: str | None) -> str | None:
    """The name of a session in the runtime's local registry, other than this one, whose recorded working
    directory is `target` or lies inside it: deleting `target` breaks that session. None when the registry
    cannot be read, so an unreadable registry observes nothing."""
    try:
        from peer_message_guard import live_sessions
        sessions = live_sessions()
    except Exception:
        return None
    sid = os.path.splitext(os.path.basename(transcript_path or ""))[0].lower()
    base = _norm(target)
    for row in sessions:
        if not row["cwd"] or row["sessionId"].lower() == sid:
            continue
        here = _norm(row["cwd"])
        if here == base or _strictly_under(here, base):
            return row["name"]
    return None


def _removable_scratch_entry(target: str, transcript_path: str | None = None,
                             reasons: list[str] | None = None) -> bool:
    """A scratch entry that is no regenerable clone (a copy, a study's output) loses nothing git holds when it holds no
    registered worktree and every repository in it is one whose delete loses nothing
    (`_delete_rule.unsaved_repositories`, whose reasons name each repository's step).
    A folder another session's id names is that session's output, not this one's to delete."""
    peer = _peer_session_folder(target, transcript_path)
    if peer:
        if reasons is not None:
            reasons.append('it is or holds another session\'s folder (%s): leave that folder and delete the other '
                           'entries by name' % peer)
        return False
    held = [wt for wt in _registered_worktrees() if wt == _norm(target) or _strictly_under(wt, _norm(target))]
    if held:
        if reasons is not None:
            step = remove_step(Path(held[0]))
            reasons.append('a registered worktree lies inside it (%s): remove it with git first%s'
                           % (held[0], ': %s; then retry' % step if step else ''))
        return False
    if _holds_git(target):
        found = unsaved_repositories(Path(target), Path(_project_root()), _GIT_WALK_CAP)
        if found:
            if reasons is not None:
                reasons.append('it holds git work not shown to be saved: ' + '; '.join(found))
            return False
    return True


def _scratch_bases() -> list[str]:
    """The checkouts whose `.claude/scratch` this delete may judge: the project root and every worktree registered
    to it, whichever checkout the call runs in (a session retiring a lane's scratch from the root, or a delegate
    removing its own). An unregistered checkout adds nothing. A live session working in the target, another
    session's id folder and a repository inside it are judged per target, so a base widens no loss."""
    return [_project_root(), *_registered_worktrees()]


def _under_a_scratch_folder(path: str) -> bool:
    """`path` sits below some `.claude/scratch`: the only place a base `_scratch_bases` names can match, so a
    target elsewhere skips the git call that finds the cwd's toplevel."""
    parts = path.replace('\\', '/').split('/')
    return any(parts[i:i + 2] == ['.claude', 'scratch'] and i + 2 < len(parts) for i in range(len(parts) - 2))


def _is_regenerable_target(token: str, cwd: str | None, transcript_path: str | None = None,
                           reasons: list[str] | None = None) -> bool:
    """A pushed clone, a lossless leftover checkout of any repository (`_delete_rule._leftover_checkout`; needs
    no approval: one repository's store holds every file, and none is a non-regenerable ignored file), an empty
    leftover directory under scratch (no file, no `.git`), a scratch entry holding no git repository or worktree, or a retired worktree
    (`_delete_rule`: nothing outside the regenerable entries, every commit pushed or landed; a worktree this session
    created also lets its ignored files and its stored edits go); optionally explain failure."""
    root = _project_root()
    target = resolve_path(cwd or root, token)  # a read value: a `~` left in it is the directory `~`, never HOME (F7)
    peer = _peer_working_in(target, transcript_path)
    if peer:
        if reasons is not None:
            reasons.append('live session %s works in it, so deleting it breaks that session: remove it after '
                           'that session ends' % peer)
        return False
    if is_regenerable_clone(token, cwd or root, root):
        return True
    if _under_a_scratch_folder(_norm(target)) and any(
            _strictly_under(_norm(target), _norm(os.path.join(base, '.claude', 'scratch')))
            for base in _scratch_bases()):
        if empty_leftover(_norm(target)):
            return True
        if _UNSAFE_PATH_CHARS.search(token):
            if reasons is not None:
                reasons.append('it is not a literal path, so it can match another session\'s folder')
            return False
        return _removable_scratch_entry(target, transcript_path, reasons)
    own = session_created_worktree(target, transcript_path)
    return is_retired_worktree(token, cwd or root, root, reasons=reasons, own=own)


_SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _is_own_session_scratch(token: str, cwd: str | None, transcript_path: str | None) -> bool:
    """A literal path under `.claude/scratch/` with a segment equal to this session's full id.

    The id comes from the transcript file's name, so only this session's own scratch output
    qualifies; a peer's id, a substring of the id, or a path outside scratch does not."""
    sid = os.path.splitext(os.path.basename(transcript_path or ""))[0]
    if not _SESSION_ID.match(sid) or _UNSAFE_PATH_CHARS.search(token):
        return False
    parts = [p for p in token.replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or sid not in parts:
        return False
    rel = os.path.relpath(resolve_cd(cwd or _project_root(), token), _project_root()).replace("\\", "/")
    return rel.startswith(".claude/scratch/") and _inside_root(token, cwd)


def _deletable_by_fact(target: str, here: str | None = None, transcript_path: str | None = None) -> bool:
    """Every per-target fact that makes a recursive delete need no owner answer: a regenerable cache inside the
    project, this session's own scratch output, a target holding nothing git cannot yield, or a folder a flagless
    mkdir of this session created. One owner for the fact list, so a new class is one edit and both the token-level
    and resolved evaluators admit it. The cheapest fact decides first; the transcript read comes last."""
    return (_is_cache_path(target, here) or _is_own_session_scratch(target, here, transcript_path)
            or (here is not None and not _UNSAFE_PATH_CHARS.search(target)
                and _is_ignored_output(_norm(resolve_path(here, target)), transcript_path))
            or _is_regenerable_target(target, here, transcript_path)
            or (here is not None and _is_regenerable_resolved(target, here))
            or _session_made_dir(target, here, transcript_path))


def _absent_scratch_target(value: str | None, here: str | None) -> bool:
    """True when `value` names a literal path strictly inside this project's `.claude/scratch/` that
    does not exist, with no link escaping scratch: `realpath` resolves every existing ancestor, so a
    symlinked or junctioned parent that leaves scratch fails the containment test."""
    if not value or here is None or _UNSAFE_PATH_CHARS.search(value):
        return False
    parts = [p for p in value.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return False
    literal = resolve_cd(here, value)
    if os.path.lexists(literal):        # a file, a directory or a dangling link: real work
        return False
    return _strictly_under(_norm(literal), _norm(os.path.join(_project_root(), ".claude", "scratch")))


def rewrite_absent_forced_deletes(command: str, cwd: str | None = None) -> str | None:
    """`command` with every forced tree delete whose targets are all proven-absent paths under
    this project's `.claude/scratch/` replaced by `true`, or None when any delete is not provable.

    `rm -rf <absent>` exits 0 and removes nothing, so the setup idiom `rm -rf target; mkdir target`
    needs no owner approval for an absent target. The segment is rewritten rather than approved: a
    bare allow would also cover whatever appears at that path between this check and the run. A
    command with any other recursive delete -- an existing path, a glob, an unresolved variable, a
    `..`, a delete whose row has no `absent_ok`, or a segment the parser cannot isolate -- returns None and keeps its
    normal denial.
    """
    spans = list(executable_spans(command))
    if not spans:
        return None
    values = literal_values(command, cwd or _project_root())
    elisions, found = [], False
    for start, end, segment in spans:
        assignments = values.at(start)
        here = assignments.get("PWD")
        delete_shape = any(row.tree for row, *_ in _deletes(segment, cwd or _project_root()))
        parsed = command_words(segment)
        if parsed is None:
            if delete_shape:
                return None
            continue
        words = [w.value for w in parsed[0]]
        if not delete_shape:
            continue
        row = _delete_row(words, 0)
        if (here is None or row is None or row.absent_ok is None or base(words[0]) not in row.judged
                or not row.absent_ok(words[1:])):
            return None
        tail = parsed[0][1:]
        targets = [tail[i] for i in row.targets([w.value for w in tail])]
        if not targets or not all(_absent_scratch_target(literal_word(t, assignments), here)
                                  for t in targets):
            return None
        elisions.append((start, end))
        found = True
    if not found:
        return None
    out, cursor = [], 0
    for start, end in elisions:
        out.append(command[cursor:start])
        out.append("true")
        cursor = end
    out.append(command[cursor:])
    return "".join(out)


# A4: `NAME=$(mktemp -d)` (or `-t <template>` with no `/` in the template) is ownership evidence a
# literal path never carries; a delete target that is exactly `$NAME` of such a variable is the command's own.
_VAR_TOKEN_RE = re.compile(r'^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$')
# The value must END at the substitution: a suffix (`$(mktemp -d)/..`, `/*`) points outside the directory.
_MKTEMP_ASSIGN_VALUE_RE = re.compile(r'\$\(\s*mktemp\s+-d(?:\s+-t\s+[^\s)/]+)?\s*\)(?=[\s;&|]|$)')


def _is_mktemp_owned(name: str, raw: str) -> bool:
    """True when `name` is named bare exactly once in `raw`, read resolved (`_shell_walk.bare_uses`), and that one
    mention is a shell assignment whose value is `$(mktemp -d)` or `$(mktemp -d -t <template>)` with no `/` in the
    template. `read NAME`, `for NAME in`, `export NAME` and `printf -v NAME` reassign it too, by any spelling. A
    literal directory name, however mktemp-shaped, is never ownership evidence."""
    uses = bare_uses(raw, name)
    return (uses is not None and len(uses) == 1 and uses[0] is not None
            and _MKTEMP_ASSIGN_VALUE_RE.match(uses[0]) is not None)


# Resolved-target allow: each delete segment's targets resolve through literal paths, variables the
# same command assigns once, and the tracked `cd`; every one must land strictly below the system temp
# directory, in a named subdirectory of `.claude/scratch`, or in a regenerable cache of this checkout
# or one of its `.claude/worktrees/*` checkouts. The classifier still judges what passes here.
def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _strictly_under(path: str, base: str) -> bool:
    try:
        return path != base and os.path.commonpath([base, path]) == base
    except ValueError:  # different drives
        return False


def _checkout_split(path: str) -> tuple[str, list[str]] | None:
    """The checkout holding `path` (the primary root, or the `.claude/worktrees/<name>` checkout nested inside it,
    KFM #42) and the path's parts below it. None outside the repo."""
    root = _norm(_project_root())
    if not _strictly_under(path, root):
        return None
    parts = os.path.relpath(path, root).replace("\\", "/").split("/")
    if parts[:2] == [".claude", "worktrees"]:
        return (os.path.join(root, *parts[:3]), parts[3:]) if len(parts) > 3 else None
    return root, parts


def _checkout_rel_parts(path: str) -> list[str] | None:
    """Path parts relative to the checkout holding `path`; None outside the repo."""
    split = _checkout_split(path)
    return split[1] if split else None


def _is_ignored_output(path: str, transcript_path: str | None) -> bool:
    """`path` (absolute, normalized) is, or lies in, a `bin`, `obj` or `.agents` folder of this project or one of its
    worktrees, or an output a linked worktree holds that `adaptation.json` `regenerable_ignored` lists, that git
    observes as ignored output (`holds_only_ignored_output`, `holds_only_listed_output`), holding no repository and no
    live peer's working directory, reached through no link. The list names what a retired worktree may discard; in the
    main checkout the same names can be live state (a dev backend's data, a secrets file)."""
    split = _checkout_split(path)
    if split is None:
        return False
    root, parts = split
    patterns = project_patterns(Path(_project_root())) if root != _norm(_project_root()) else ()
    if not names_ignored_output(parts) and not patterns:
        return False
    real_root = os.path.realpath(root)
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.join(real_root, *parts)):
        return False
    if _peer_working_in(path, transcript_path) or _holds_git(path):
        return False
    repo, inside = root, parts
    for i in range(len(parts) - 1):  # a submodule or clone holds its own ignore rules and index: git in `root` is blind there
        if os.path.exists(os.path.join(root, *parts[:i + 1], ".git")):
            repo, inside = os.path.join(root, *parts[:i + 1]), parts[i + 1:]
    return (holds_only_ignored_output(Path(repo), inside)
            or (repo == root and holds_only_listed_output(Path(root), parts, patterns)))


_GIT_WALK_CAP = 20000


def _holds_git(path: str) -> bool:
    """True when `path` is, or contains, a git repository or worktree. A walk that hits the cap
    reads as True: an unknown tree is never judged plain."""
    seen = 0
    for _dirpath, dirnames, filenames in os.walk(path):
        if ".git" in dirnames or ".git" in filenames:
            return True
        seen += len(dirnames) + len(filenames)
        if seen > _GIT_WALK_CAP:
            return True
    return False


def _is_regenerable_or_scratch(path: str) -> bool:
    """`path` (absolute, normalized) is safe to delete recursively without asking."""
    import tempfile
    project = _norm(_project_root())
    if _strictly_under(path, _norm(tempfile.gettempdir())) and not _strictly_under(path, project):
        # D-TT (owner, 2026-11-23): a temp tree goes with any repository in it, never the protected checkout or a
        # worktree registered to it, whole or in part; a path inside either keeps its rules wherever it sits.
        return not any(wt == path or _strictly_under(wt, path) or _strictly_under(path, wt)
                       for wt in [project] + _registered_worktrees())
    if _strictly_under(path, _norm(str(Path.home() / ".claude" / "plugins" / "cache"))):
        return not _holds_git(path)  # a plugin's download: the client fetches it again
    parts = _checkout_rel_parts(path)
    if not parts:
        return False
    lowered = [p.lower() for p in parts]
    if lowered[:2] == [".claude", "scratch"]:
        if len(parts) < 3:
            return False
        root = _project_root()
        return is_regenerable_clone(path, root, root)
    if lowered[:2] == [".claude", "tmp"]:
        if len(parts) < 3 or not is_proof_plant(parts[2]):
            return False
        plant = path
        for _ in range(len(parts) - 3):
            plant = os.path.dirname(plant)
        return is_plant_exhaust(Path(plant))
    return regenerable_segments(parts)


def _mkdir_targets(command: str, cwd: str | None) -> list[str]:
    """Normalized paths a flagless `mkdir` in `command` names, resolved through the literal values the shell has at
    each one and the directory it certainly has there. A heredoc body is data, so a `mkdir` written there names
    nothing."""
    values = literal_values(command, cwd)
    out = []
    for seg in lex(command):
        assignments = values.at(seg.start)
        here = assignments.get("PWD")
        readings = [literal_word(word, assignments) for word in seg.words]  # one resolved view (F1)
        if not readings or here is None or len(readings) < 2:
            continue
        if readings[0] != "mkdir" or any(word is None or word.startswith("-") for word in readings[1:]):
            continue
        for value in readings[1:]:
            if value and not _UNSAFE_PATH_CHARS.search(value):
                out.append(_norm(resolve_path(here, value)))
    return out


def _session_made_dir(value: str, here: str, transcript_path: str | None) -> bool:
    """`value`, resolved against `here`, is a folder a flagless `mkdir` of this session created: a main-thread Bash
    call in the transcript names it, finished without error, and the folder's creation time lies inside that call.
    A flagless `mkdir` fails on an existing path, so a folder born inside the window is the call's own. The folder
    holds no git repository and no live peer session works in it. No creation time on this platform fails closed."""
    if not transcript_path or here is None:
        return False
    target = _norm(resolve_path(here, value))
    try:
        born = os.stat(target).st_birthtime
    except (OSError, AttributeError):
        return False
    if not os.path.isdir(target) or _holds_git(target) or _peer_working_in(target, transcript_path):
        return False
    for events in session_events(transcript_path):
        pending = {}
        for event in events:
            if isinstance(event, Call):
                if (event.stamp is not None and "mkdir" in event.command
                        and target in _mkdir_targets(event.command, event.cwd)):
                    pending[event.id] = event.stamp
            elif isinstance(event, Result):
                start = pending.pop(event.id, None)
                if start is not None and event.stamp is not None and not event.is_error and start <= born <= event.stamp:
                    return True
    return False


def _is_regenerable_resolved(target: str, here: str) -> bool:
    if _UNSAFE_PATH_CHARS.search(target):
        return False
    return _is_regenerable_or_scratch(_norm(resolve_path(here, target)))


def _own_root(value):
    """A directory to resolve the delete target `value` against when the shell's directory is unknown: its own parent,
    for a target that names its root whatever the directory (a drive path, Git Bash's `/c/...` and `/tmp`, any
    absolute path off Windows), else None. A Git Bash `/usr/...` names the Git install's root, never resolved here."""
    posix = value.replace("\\", "/")
    if not (re.match(r"[A-Za-z]:/|/[A-Za-z](?:/|$)|/tmp(?:/|$)", posix) or (os.name != "nt" and posix.startswith("/"))):
        return None
    return os.path.dirname(resolve_path("", value).rstrip("/\\")) or None


def _delete_targets(raw: str, cwd: str | None):
    """Every target of every recursive-delete segment in `raw`, as (token, path, here): `path` is the literal the
    delete removes, expanded through the assignments the shell certainly holds there and resolved later against
    `here`, the directory it certainly has at that point, or its directory for a glob in the last part; None when
    it cannot be proved (an unexpanded value, `~`, `%`, a glob in a directory part, an unknown cwd). None for the
    whole command when a delete is not the program its parsed segment runs (inside `$(...)`, backticks, a launcher
    body, behind `sudo`/`xargs`), is typed as a name whose operands its row does not judge, or names no target, or
    when no segment deletes. A target that names its own root resolves against its parent when the directory is
    unknown (`_own_root`). One parse serves the targets, their positions and the segments iterated."""
    deletes = [d for d in _deletes(raw, cwd) if d[0].tree]
    if not deletes:
        return None
    values = literal_values(raw, cwd or _project_root())
    if values.tree is None:
        return None
    positions = {node.segment.start: node.at for node in simples(values.tree)}
    if any(depth or positions.get(seg.start) != k for _row, depth, seg, k in deletes):
        return None
    heads = {seg.start: row for row, _depth, seg, _k in deletes}
    found = []
    for seg in values.segments:
        assignments = values.at(seg.start)
        here = assignments.get("PWD")
        if seg.start not in heads:
            continue
        at = positions.get(seg.start)
        # One ordered view of the resolved arguments: the program, options and operands are read as bash passes them,
        # and each selected operand keeps its source word (F1). An opaque word takes no value role; for the option
        # test it keeps its source spelling, so a word spelled as an option never becomes an operand (F1).
        source = list(seg.words)
        readings = [literal_word(word, assignments) for word in source]
        role = [reading if reading is not None else word.value for reading, word in zip(readings, source)]
        if at is None or at >= len(role) or base(role[at]) not in heads[seg.start].judged or seg.substitutions:
            return None
        row = heads[seg.start]
        tail = role[at + 1:]
        indices = row.targets(tail)
        if not indices:
            return None
        for word in (source[at + 1 + index] for index in indices):
            # The word's own glob stays as the pattern bash matches: a glob in the last part judges its directory.
            value = literal_word(word, assignments, glob=True)
            path, anchor = None, here if here is not None or value is None else _own_root(value)
            if value is not None and anchor is not None and '%' not in value:
                head, tail = os.path.split(value.replace("\\", "/").rstrip("/"))
                if not GLOB.search(head):
                    path = head if GLOB.search(tail) else value
            found.append((word.text, path, anchor))
    return found or None


def _deletable(raw: str, cwd: str | None, transcript_path: str | None) -> bool:
    """Every recursive-delete target in `raw` needs no owner answer: a `$NAME` of the command's own
    `NAME=$(mktemp -d)`, or a proved path `_deletable_by_fact` admits. One unproved target denies the command."""
    targets = _delete_targets(raw, cwd)
    if not targets:
        return False
    for token, path, here in targets:
        var = _VAR_TOKEN_RE.match(token)
        if var and _is_mktemp_owned(var.group(1), raw):
            continue
        if path is None or not _deletable_by_fact(path, here, transcript_path):
            return False
    return True


LOSS, UNREAD, UNHELD = "loss", "unread", "unheld"

# The delete floor's cite. A loss it observes names its agent step beside it; a folder no repository holds goes on to
# the runtime's consent check (`_consent_for`).
_CITE = " (CLAUDE.core.md §Shell Discipline: a guard denies a loss it observes and names the step that removes it)."
_UNREAD_CALL = ("The guard cannot read this delete down to literal targets (it sits inside a loop, `$(...)`, a launcher "
                "body or behind sudo/xargs): run each delete as its own plain command.")


def _is_protected_root(target: str) -> bool:
    """`target` (normalized) is the project, a folder above it, the user's home or a folder above that, or a drive root:
    a delete there takes every checkout and every peer's work below it."""
    root, home = _norm(_project_root()), _norm(os.path.expanduser("~"))
    return (target in (root, home) or _strictly_under(root, target) or _strictly_under(home, target)
            or os.path.dirname(target) == target)


def _in_repository(target: str) -> bool:
    """`target` is a git repository, lies in one, or holds one (a walk past its cap reads as holding one): git holds,
    or may hold, work there that the floor does not judge outside a scratch clone or a worktree."""
    path = target
    while True:
        if os.path.lexists(os.path.join(path, ".git")):
            return True
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return _holds_git(target)


def _target_problem(value: str, here: str, transcript_path: str | None) -> tuple[str, str]:
    """`(LOSS, why and the agent's next step)` when deleting `value` loses git work or a peer's, else `(UNHELD, '')`:
    nothing the floor observes is lost, and no repository holds the files to prove them regenerable. The first four
    branches ask `_delete_rule` why a worktree, scratch entry, worktree-shaped or leftover folder is not removable."""
    home = _norm(os.path.join(_project_root(), '.claude', 'worktrees'))
    scratch = _norm(os.path.join(_project_root(), '.claude', 'scratch'))
    target = _norm(resolve_path(here, value))
    reasons: list[str] = []
    if target == home or _strictly_under(target, home):
        if not _is_regenerable_target(value, here, transcript_path, reasons):
            return LOSS, ' %s is not retired: %s.' % (value, '; '.join(reasons))
    elif _strictly_under(target, scratch):
        if not (is_regenerable_clone(value, here, _project_root())
                or _is_regenerable_target(value, here, transcript_path, reasons)):
            return LOSS, ' %s is not removable: %s.' % (value, '; '.join(reasons))
    elif os.path.isfile(os.path.join(target, '.git')):
        if not _is_regenerable_target(value, here, transcript_path, reasons):
            return LOSS, ' %s is not removable: %s.' % (value, '; '.join(dict.fromkeys(reasons)))
    elif os.path.isdir(target) and not os.path.lexists(os.path.join(target, '.git')):
        if (not _is_regenerable_target(value, here, transcript_path, reasons) and reasons
                and reasons != [_NOT_A_WORKTREE] and not all(isinstance(why, Unheld) for why in reasons)):
            return LOSS, ' %s is not removable: %s.' % (value, '; '.join(dict.fromkeys(reasons)))
    if _is_protected_root(target):
        return LOSS, (' %s is the project, a folder above it, or a home or drive root, and every checkout and peer '
                      'below it goes with it: name the folder inside it to delete.' % value)
    peer = _peer_working_in(target, transcript_path)
    if peer:
        return LOSS, (' live session %s works in %s, so deleting it breaks that session: remove it after that '
                      'session ends.' % (peer, value))
    if _in_repository(target):
        return LOSS, (' %s is, holds or lies in a git repository whose work the floor cannot show saved: push its '
                      'commits and move the whole clone under `.claude/scratch/`, where the floor judges it, or '
                      'delete tracked files with `git rm`.' % value)
    return UNHELD, ''


def _delete_problem(raw: str, cwd: str | None, transcript_path: str | None) -> tuple[str, str] | None:
    """`(kind, text)` for the first target of this delete the floor does not admit, or None when every one is admitted:
    `UNREAD` (a path or a call the floor cannot read), `LOSS` (git work or a peer's would be lost; the text names the
    agent's next step), or `UNHELD` (nothing observed is lost, but no repository holds the files, so the floor
    cannot call them regenerable; the text names those targets). A loss or an unread target outranks an unheld one."""
    targets = _delete_targets(raw, cwd)
    if targets is None:
        return UNREAD, ' ' + _UNREAD_CALL
    unheld = []
    for token, value, here in targets:
        var = _VAR_TOKEN_RE.match(token)
        if var and _is_mktemp_owned(var.group(1), raw):
            continue
        if value is None or _UNSAFE_PATH_CHARS.search(token) or _UNSAFE_PATH_CHARS.search(value):
            return UNREAD, (' %s is not a literal path the guard can resolve (a variable, `~`, `%%` or a glob): '
                            'spell the path out.' % token)
        if _deletable_by_fact(value, here, transcript_path):
            continue
        kind, text = _target_problem(value, here, transcript_path)
        if kind != UNHELD:
            return kind, text
        unheld.append(token)
    return (UNHELD, ' '.join(unheld)) if unheld else None


# Permission modes in which the runtime judges a delete after this hook: `auto` (the classifier reads the owner's
# words) and `default` (the owner's prompt; a headless run denies what would prompt). `acceptEdits` approves an
# in-scope `rm`, `bypassPermissions` approves everything, `dontAsk` answers for no one, and `plan`, a missing or an
# unknown mode proves no check, so none of them counts.
_CONSENT_MODES = frozenset(("auto", "default"))
_SETTINGS_RULE = re.compile(r"^(Bash|PowerShell)(?:\((.*)\))?$", re.S)


def _allow_rules() -> tuple[list[str], bool]:
    """`(rules, readable)`: every `permissions.allow` entry of the project's and the user's `settings.json` and
    `settings.local.json`, the user's under `CLAUDE_CONFIG_DIR` where set, else `~/.claude`; `readable` is False when
    one that exists cannot be parsed. Settings a command-line flag or a managed file adds are not on disk, so no rule
    here shows them."""
    rules, readable = [], True
    # A stdlib read, not `tools/_logins.py`: the floor's verdict must not fail with a fault there.
    user = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    for folder in dict.fromkeys((os.path.join(_project_root(), ".claude"), user)):
        for name in ("settings.json", "settings.local.json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    allow = (json.load(fh).get("permissions") or {}).get("allow") or []
            except FileNotFoundError:
                continue
            except (OSError, ValueError, AttributeError):
                readable = False
                continue
            if not isinstance(allow, list):
                readable = False
                continue
            rules += [rule for rule in allow if isinstance(rule, str)]
    return rules, readable


# How the client matches an allow rule (code.claude.com/docs/en/permissions §Wildcard patterns, §Wrappers, §Exec
# wrappers and `find` actions, §PowerShell; permission-modes §How the classifier evaluates actions): a `*` is any text
# of the whole subcommand, past a fixed set of wrappers and assignments.
_STRIPPED_WRAPPERS = frozenset(("builtin", "command", "nice", "noglob", "nohup", "stdbuf", "time", "timeout"))
_REMOVE_ITEM_NAMES = next(row.names for row in DELETES if row.key == "remove-item")
_FIND_ACTIONS = frozenset(("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls",
                           "-files0-from"))


def _client_readings(words):
    """`words` (one subcommand, as spelled) and each form left after what the client strips from its front: reserved
    words, assignments, its wrappers with their options, and a flagless `xargs`. The client strips only assignments it
    knows are safe and publishes no list, so every one is stripped: a doubt reads as approved."""
    readings, at = [words], 0
    while at < len(words):
        word = words[at]
        if word in _RESERVED or _ENV_ASSIGNMENT.match(word):
            at += 1
        elif word in _STRIPPED_WRAPPERS and words[at + 1:at + 2] != ["-v"]:
            value_options, positionals = _WRAPPERS.get(word) or (frozenset(), 0)
            at += 1
            while at < len(words) and words[at].startswith("-") and words[at] != "-":
                at += 2 if words[at] in value_options else 1
            at += positionals
        elif word == "xargs" and not "".join(words[at + 1:at + 2]).startswith("-"):
            at += 1
        else:
            break
        readings.append(words[at:])
    return [reading for reading in readings if reading]


def _rule_covers(body, words, tool: str, auto: bool, acting_find: bool) -> bool:
    """True when the rule whose parenthesised text is `body` (None: a bare tool name) pre-approves the subcommand
    `words`. On entering `auto` the client drops a rule that approves arbitrary code: the whole tool, one opening with
    a wildcard, one that is a wrapper and a wildcard. No wildcard rule approves a `find` that runs, writes or
    deletes. PowerShell matches without case, an alias as its cmdlet."""
    body = (body or "*").replace("\\(", "(").replace("\\)", ")").strip()
    if body.endswith(":*"):  # the client reads `:*` as a trailing ` *` before it drops or matches a rule
        body = body[:-2] + " *"
    if body == "*":
        return not auto
    if auto and (body.startswith("*") or body.endswith(" *") and body[:-2] in _STRIPPED_WRAPPERS | {"xargs"}):
        return False
    if acting_find and "*" in body:
        return False
    text, flags = " ".join(words), 0
    if tool == "PowerShell":
        flags = re.I
        body, text = (" ".join(["remove-item" if head.lower() in _REMOVE_ITEM_NAMES else head, *tail])
                      for head, *tail in (body.split(" "), text.split(" ")))
    return rule_matches(body, text, flags)


def _approving_rules(mode, tool: str, calls) -> list[str] | None:
    """The `permissions.allow` rules under which the client runs every one of `calls` (each a subcommand's words as
    spelled) before its consent check sees it, or None when one of them has no such rule: the client then checks the
    command. Rules that cannot be read count as approving."""
    rules, readable = _allow_rules()
    if not readable:
        return ["a settings file the guard cannot parse"]
    approving = []
    for words in calls:
        readings = _client_readings(words)
        acting_find = any(base(reading[0]) == "find" and _FIND_ACTIONS.intersection(reading) for reading in readings)
        for rule in rules:
            found = _SETTINGS_RULE.match(rule.strip())
            if found and found.group(1) == tool and any(
                    _rule_covers(found.group(2), reading, tool, mode == "auto", acting_find) for reading in readings):
                approving.append(rule.strip())
                break
        else:
            return None
    return list(dict.fromkeys(approving))


def _consent_for(mode, tool: str, calls) -> tuple[str, list[str]]:
    """`(who, rules)`: who judges an action whose loss the floor cannot read (a delete of files no repository holds, a
    push that rewrites a remote): "runtime" (the classifier in `auto`, the prompt in `default`), "ask" (the allow
    `rules` skip that check, so this hook forces the owner's prompt), or "none" (no check runs after this hook).
    `calls` are the words of each subcommand that takes the action, as spelled."""
    if mode not in _CONSENT_MODES:
        return "none", []
    rules = _approving_rules(mode, tool, calls)
    return ("runtime", []) if rules is None else ("ask", rules)


def check_bash_command(command: str, cwd: str | None = None, transcript_path: str | None = None,
                       mode: str | None = None, tool: str = "Bash") -> tuple[str | None, str]:
    """Check bash command for dangerous patterns. Returns `(verdict, message)`: verdict None allows, "deny" blocks, "ask"
    forces the owner's prompt. `mode` is the payload's `permission_mode`."""
    with _git_commit.memoized():
        return _check_bash_command(command, cwd, transcript_path, mode, tool)


_NO_CHECK = "no permission check runs after this guard in this session (mode: %s)"


def _mode_name(mode) -> str:
    return mode or "none reported"


def _check_bash_command(command, cwd, transcript_path, mode, tool):
    found = {row.key for row, *_ in _deletes(command, cwd)}
    problem = None
    for row in DELETES:
        if row.key not in found:
            continue
        # A tree delete confined to regenerable harness scratch, or to a `NAME=$(mktemp -d)` directory this same
        # command owns, passes; a drive format never does.
        if row.tree and _deletable(command, cwd, transcript_path):
            continue
        if not row.tree:
            return "deny", (row.message + " (CLAUDE.core.md §Shell Discipline: a format erases every file on the "
                            "drive, so no agent runs it). Report the drive you meant to format to your dispatcher.")
        problem = problem or _delete_problem(command, cwd, transcript_path) or (UNREAD, ' ' + _UNREAD_CALL)
        kind, text = problem
        if kind != UNHELD:
            return "deny", row.message + _CITE + text
        calls = [[word.raw for word in seg.words] for each, _depth, seg, _k in _deletes(command, cwd) if each.tree]
        consent, rules = _consent_for(mode, tool, calls)
        if consent == "runtime":
            continue
        if consent == "ask":
            return "ask", ("Delete %s? No repository holds these files, so git cannot restore them. Your permission "
                           "rules approve this without a prompt (`%s`), so this guard asks you to confirm."
                           % (text, "`, `".join(rules)))
        return "deny", (row.message + _CITE + " %s holds files no repository holds, and " % text + _NO_CHECK % _mode_name(mode)
                        + ": report the target to your dispatcher.")
    return None, ""


# --- Git losses ---------------------------------------------------------------------------------------------------
# Moved from git_guardrails.py (its loss checks) and _peer_loss.py. `_git_commit` owns the command parse: heredoc
# bodies stripped, segments split, `git -C <path>` and a preceding `cd <path>` retarget the repo, inline `VAR=1`
# prefixes read.

# Subcommands that can create the ref a later merge in the same command names.
REF_MAKERS = ("fetch", "update-ref", "branch", "tag")
# An opaque call is one whose repository cannot be proved; the parser reports it with cwd=None and the cause in
# `CommitInvocation.opaque`. Each cause row states the condition this call failed and the one step that serves the
# guard (it reads the index and peer work of the repository the call publishes into).
_UNPROVED_PREFIX = "BLOCKED `git %(sub)s` (CLAUDE.core.md §Shell Discipline): "
_NAME_THE_REPOSITORY = " Name the repository with `git -C <absolute path> %(sub)s ...`."
UNPROVED_TARGET = {
    "cwd": ("the shell's directory is unknown here: it follows a command the guard cannot read (such as `python3`, "
            "`dotnet test` or a loop), or a `cd` that may not have taken effect or names a directory that is not "
            "there.", _NAME_THE_REPOSITORY),
    "chdir": ("the call's `-C` value is not a literal path (it holds a `$` the shell expands after the hook reads "
              "the command).", _NAME_THE_REPOSITORY),
    # A `-C` path inside a wrapper is not read: the wrapper owns the directory, so naming the repository through
    # the wrapper cannot unblock the call; dropping it can.
    "wrapper": ("the call runs behind env, sudo, xargs, a trap, watch or a shell body, which own its directory and "
                "environment.", " Drop the wrapper and run `git -C <absolute path> %(sub)s ...` directly."),
}
# Every commit check reads the index before the command runs, so a write earlier in the same command
# lands after they judged the commit.
SAME_COMMAND_WRITE = ("BLOCKED commit (CLAUDE.core.md §Shell Discipline: an index write runs in its own Bash call) — `%s` "
                      "runs earlier in this command, and every commit guard reads the index before the command "
                      "runs, so they would judge this commit without that write; git's commit-msg hook cannot "
                      "re-check it here (%s). Run the `%s` in its own Bash call, then commit.")
# A file a commit guard reads when the hook runs, written earlier in the same call: the guard judged content git
# will not read, so nothing can name the paths this commit publishes (R1).
SAME_CALL_FILE_WRITE = ("BLOCKED harness `git commit` (CLAUDE.core.md §Shell Discipline: a prep step runs in its own "
                        "Bash call before the guard-gated call) — `--pathspec-from-file=%s` is written earlier in "
                        "this command, and every commit guard reads that file when the hook runs, so it judged "
                        "content git will never see. Write the pathspec file in its own Bash call, then commit.")


def _same_call_spec_write(call):
    """The deny for a commit whose `--pathspec-from-file` file a command that may run before it in the same call may
    write, or None. A write the walk cannot place counts as possibly that file (R1). The file is read from the git
    target directory, which the call's one reading compares against."""
    spec = _pathspec_file(call.rest)
    if not spec or spec == _UNPROVABLE or call.cwd is None or call.report is None:
        return None
    if not call.report.writes(call, [resolve_path(call.cwd, spec)]):
        return None
    return SAME_CALL_FILE_WRITE % spec


# --- R1's class: inputs the command consumes, changed earlier in the same call -------------------------------------
# Each guard reads these when the hook runs and the command reads them after it, so a command of the same call that
# may run before it and changes one makes the guard judge a state the command never acts on. Every check asks the
# call's one reading (`_git_commit.CallReport`), and none skips on the command's text. The commit-msg entry re-runs
# the commit checks against the index git writes, so an index or ref write before a hooked commit keeps D-IW's allow;
# the entry itself is what that re-check runs, so a same-call write to it can never be re-checked.
SAME_CALL_INDEX_WRITE = (
    "BLOCKED commit (CLAUDE.core.md §Shell Discipline: an index write runs in its own Bash call) — %s runs earlier "
    "in this command, and every commit guard reads the index before the command runs, so they would judge this "
    "commit without that change; git's commit-msg hook cannot re-check it here (%s). Run the write in its own Bash "
    "call, then commit.")
SAME_CALL_HOOK_WRITE = (
    "BLOCKED `git commit` (CLAUDE.core.md §Shell Discipline: an index or ref write runs in its own Bash call) — %s "
    "runs earlier in this command and may change `%s`, the commit-time entry git runs, which is what re-runs every "
    "commit judge against the index the commit publishes. Run that command in its own Bash call, then commit.")
SAME_CALL_REF_WRITE = (
    "BLOCKED `%s` (CLAUDE.core.md §Shell Discipline: index and ref writes run in their own Bash call) — `%s` runs "
    "earlier in this command and may write `%s`, a ref this %s reads before the command runs, so it would judge a "
    "different commit than the one git acts on. Run the ref write in its own Bash call, then %s.")
_INDEX_TOOL = "index_commit.py"


def _shown(target, path):
    """`path` for a deny: its place in the repository, else the absolute path."""
    try:
        rel = os.path.relpath(path, target)
    except ValueError:  # another drive: no relative form
        return path
    return path if rel.startswith("..") else rel.replace("\\", "/")


def _default_index(cwd, git_env):
    """The index a commit publishes when no GIT_INDEX_FILE names one: git's own path for it, or None."""
    out = run_git(["rev-parse", "--git-path", "index"], cwd, git_env)
    return resolve_path(cwd, out.strip()) if out and out.strip() else None


def _flag_value(words, readings, start, flag):
    """The reading of the operand a `--flag <value>` or `--flag=<value>` after `start` names, or None."""
    for index in range(start, len(words)):
        token = words[index].value
        if token == flag and index + 1 < len(words):
            return readings[index + 1]
        if token.startswith(flag + "="):
            reading = readings[index]
            return reading[len(flag) + 1:] if reading and reading.startswith(flag + "=") else None
    return None


def _index_program_write(call, index):
    """Why a command that may run before `call` may write `index` though no path it names is the index: the staging
    tool building that index, or a non-git program run with a GIT_INDEX_FILE that may name it (one naming it, a value
    the shell does not hold, or a relative value where the shell's directory is unknown). None when none does."""
    stem = os.path.basename(index)
    for act, own in call.report.before(call):
        if own:
            continue
        state, words = act.state, list(act.segment.words)
        at = _head(words)
        if at >= len(words):
            continue
        readings = [literal_word(word, state) for word in words]
        head = readings[at]
        tool = next((k for k, reading in enumerate(readings)
                     if reading is not None and os.path.basename(reading.replace("\\", "/")) == _INDEX_TOOL), None)
        # The tool is the program itself or the interpreter's script operand, never another program's argument.
        if tool not in (at, at + 1) or (tool == at + 1 and os.path.basename(
                str(head or "").replace("\\", "/")).lower() not in ("python", "python3", "py")):
            tool = None
        if tool is not None and tool + 1 < len(words) and readings[tool + 1] in ("stage", "resync"):
            sub = readings[tool + 1]
            name = _flag_value(words, readings, tool + 1, "--name")
            if (sub == "resync" and stem == "index") or (sub == "stage" and name and stem == "index-" + name):
                return "`%s %s`" % (words[tool].value, sub)
        if head is None or os.path.basename(str(head).replace("\\", "/")).lower() == "git":
            continue  # an unread program word is the report's unread write; git's own writes are `_index_git_write`'s
        named = command_environment(state, words, at).get("GIT_INDEX_FILE")
        if not named:
            continue
        here = state.get("PWD")
        if named == _UNPROVABLE or (here is None and not os.path.isabs(named)) \
                or canonical_path(resolve_path(here or "", named)) == canonical_path(index):
            return "`%s` (run with GIT_INDEX_FILE=%s)" % (head, named)
    return None


def _index_identity(git):
    """The index location the git invocation `git` reads and writes (`canonical_path`): its GIT_INDEX_FILE, else git's
    own path for its repository. None when that is not provable (an unknown directory, a value the shell does not
    hold, a repository git cannot name when the hook runs)."""
    if git.cwd is None:
        return None
    named = (git.git_env or {}).get("GIT_INDEX_FILE")
    if named == _UNPROVABLE or (named and ("$" in named or "`" in named)):
        return None
    return canonical_path(resolve_path(git.cwd, named) if named else _default_index(git.cwd, git.git_env))


def _index_git_write(call, reader):
    """The git command that may run before `call` in the same call and write the index `reader()` names, as the deny
    names it, or None: a git index writer (`writes_index`) whose own index is that one or cannot be proved. The
    reader's index is read only once a writer exists; None (it cannot be named) is no proof the writer's differs,
    so every writer counts."""
    wanted, read = None, False
    for act, own in call.report.before(call):
        git = act.call
        if own or git is None or not writes_index([git.sub] + list(git.rest)):
            continue
        if not read:
            wanted, read = canonical_path(reader()), True
        theirs = _index_identity(git)
        if wanted is None or theirs is None or theirs == wanted:
            return "git " + git.sub
    return None


def _commit_index(target, git_env):
    """(the index a commit in `target` with `git_env` publishes, True when GIT_INDEX_FILE names it), or None when the
    guard cannot read which (`resolve_index` denies that commit on its own)."""
    resolved, problem = resolve_index(git_env, target)
    if problem:
        return None
    index = (resolved or {}).get("GIT_INDEX_FILE")
    if index:
        return index, True
    index = _default_index(target, resolved)
    return (index, False) if index else None


def _same_call_git_index_write(call, sub, target, git_env):
    """The deny for a publication whose index a git index writer that may run before it in the same call writes, or
    None. The writer's index is compared with the one the publication reads, so a writer of another index or
    repository is no change, and one whose index cannot be proved counts. The deny follows `_unhooked_publish`
    (D-IW)."""
    if call.cwd is None or call.report is None:
        return None
    writer = _index_git_write(call, lambda: (_commit_index(target, git_env) or (None,))[0])
    if writer is None:
        return None
    unhooked = _unhooked_publish([sub] + list(call.rest), target, git_env, call)
    return SAME_COMMAND_WRITE % (writer, unhooked, writer) if unhooked else None


def _unnamed_writer(call, worktree=False):
    """A deny's cause for a command that may run before `call` and write paths its words do not name (code the walk
    does not read, a program it does not model, and with `worktree` a git work-tree writer), or None."""
    for act, own in call.report.before(call):
        if not own and (act.unread or worktree and any(row.bound == "worktree" for row in act.rows())):
            return "`%s`, whose writes the guard does not name," % act.shown
    return None


def _same_call_index_write(call, sub, target, git_env):
    """The deny for a commit whose index, or the stage record beside it, a command that may run before it in the same
    call may change through a path, or None: a write to its path, or a program run against it (a git writer is
    `_same_call_git_index_write`'s). The commit-msg entry re-runs the commit checks against the index git writes, so
    the deny follows `_unhooked_publish` (D-IW). Its one shortcut is the reading's own fact: no command before it may
    change a path."""
    if call.cwd is None or call.report is None or not call.report.changes(call):
        return None
    read = _commit_index(target, git_env)
    if read is None:
        return None
    index, explicit = read
    cause = None
    if call.report.writes(call, [index]):
        cause = _unnamed_writer(call) or "a write to the index `%s`" % _shown(target, index)
    elif explicit and call.report.writes(call, [str(index) + ".paths.json"]):
        cause = "a change to the stage record `%s`" % _shown(target, str(index) + ".paths.json")
    if cause is None:
        cause = _index_program_write(call, index)
    if cause is None:
        return None
    unhooked = _unhooked_publish([sub] + list(call.rest), target, git_env, call)
    return SAME_CALL_INDEX_WRITE % (cause, unhooked) if unhooked else None


def _ref_key(name):
    """The ref a name denotes, so a writer's target and the ref a guard read compare as one: `refs/heads/x`,
    `heads/x` and `x` read as `heads/x`, `refs/tags/x` and `tags/x` as `tags/x`, HEAD as HEAD. None for a word the
    shell does not hold or a wildcard."""
    if not name or name == _UNPROVABLE or any(mark in str(name) for mark in "$`*?"):
        return None
    name = str(name).strip()
    if name == "HEAD":
        return "HEAD"
    for prefix, short in (("refs/heads/", "heads/"), ("refs/tags/", "tags/"), ("refs/remotes/", "remotes/"),
                          ("heads/", "heads/"), ("tags/", "tags/")):
        if name.startswith(prefix):
            return short + name[len(prefix):]
    return name if name.startswith("refs/") else "heads/" + name


# `git tag`'s options that put it in list mode (`--sort` and `--format` do not: `git tag --sort=x v1` creates v1), and
# the ones that create, sign or delete a tag.
_TAG_LISTERS = frozenset(("l", "n", "contains", "no-contains", "points-at", "merged", "no-merged"))
_TAG_MAKERS = frozenset(("a", "s", "u", "f", "m", "F", "e", "d", "cleanup", "trailer", "create-reflog"))


def _ref_writer(git):
    """(the ref keys the git invocation `git` writes | None when it may write any, the command as it reads) for one
    that writes HEAD or a ref, or None. Its words are the ones bash passes (`read_rest`). `reset`/`checkout`/`switch`
    move HEAD (and the branch `-b`/`-B` names); a rename or an unread operand may write any ref."""
    sub = git.sub
    rest = list(git.rest) if git.read_rest is None else [_UNPROVABLE if w is None else w for w in git.read_rest]
    if sub not in ("update-ref", "symbolic-ref", "branch", "reset", "checkout", "switch", "tag"):
        return None
    if sub == "tag":
        parsed = _git_opts("tag", rest)
        if not parsed.flags & _TAG_MAKERS and parsed.flags & (_TAG_LISTERS | {"v"}):
            return None  # list mode or a verify reads; git refuses a filter beside a creating or deleting option
        names = parsed.operands if "d" in parsed.flags else parsed.operands[:1]
        if not names:
            return None
        keys = {_ref_key("refs/tags/" + name) if name != _UNPROVABLE else None for name in names}
        return (None if None in keys else keys), "git tag %s" % " ".join(names)
    parsed = _git_opts(sub, rest)
    if sub in ("update-ref", "symbolic-ref"):
        if "stdin" in parsed.flags and sub == "update-ref":
            return None, "git update-ref --stdin"
        ref = parsed.operands[0] if parsed.operands else None
        if not ref:
            return None
        key = _ref_key(ref)
        return ({key} if key else None), "git %s %s" % (sub, ref)
    if sub == "branch":
        if parsed.flags & {"f", "force"}:
            name = parsed.operands[0] if parsed.operands else None
            key = _ref_key(name) if name else None
            return ({key} if key else None), "git branch -f %s" % (name or "")
        return None  # create, delete and rename write a name the guard did not read
    if sub == "reset":
        if not parsed.operands:
            return None  # no commit operand: the index is reset to HEAD and no ref moves
        return {"HEAD"}, "git reset %s" % parsed.operands[0]
    # `-b`/`-c` (`--create`) makes a branch at HEAD, so HEAD's commit stays; `-B`/`-C` (`--force-create`) moves that
    # branch, and a start operand (`checkout -b <new> <start>`) moves HEAD too.
    keys = set()
    made = False
    for key, moves in (("b", False), ("c", False), ("create", False), ("B", True), ("C", True),
                       ("force-create", True)):
        for name in filter(None, parsed.values.get(key, ())):
            made = True
            if (ref := _ref_key(name)):
                keys.add(ref)
            if moves or parsed.operands:
                keys.add("HEAD")
    if not made:
        if "--" in rest:
            return None  # a pathspec checkout restores files; HEAD stays where it is
        keys.add("HEAD")  # a branch name, a commit or a path moves HEAD to a different commit
    return keys, "git %s" % sub


def _commit_refs(target, git_env):
    """The refs a commit reads before it runs: HEAD and the branch HEAD names."""
    refs = {"HEAD"}
    branch = run_git(["symbolic-ref", "-q", "--short", "HEAD"], target, git_env)
    if branch and branch.strip():
        refs.add("heads/" + branch.strip())
    return refs


def _record_reads(record):
    """The ref keys one resolved push record (`PushRef`) reads when the hook runs: the local refs it reads its commit
    from, and the upstream `remotes/<remote>/<target>` its outgoing range is read against."""
    return set(record.refs) | {"remotes/%s/%s" % (record.remote, record.target)}


def _push_reads(planned):
    """The ref keys a push reads, from its resolved plan (`_planned_push`): each record's (`_record_reads`), plus its
    wide keys (`*` when it names every ref, `tags/` for `--tags`). `*` for a push the resolution cannot read; empty
    for a push that sends nothing."""
    plan, error = planned
    if error is not None:
        return {"*"}  # a push the resolution cannot read may publish any ref
    if plan is None:
        return set()
    records, wide = plan
    refs = set(wide)
    for record in records:
        refs |= _record_reads(record)
    return refs


def _key_overlap(one, other):
    """True when two ref keys may name a common ref: either is any (`*`), they are equal, or one is a namespace bound
    (a key ending in `/`, such as `tags/` or `remotes/`) the other lies under. Symmetric."""
    return (one == "*" or other == "*" or one == other or (one.endswith("/") and other.startswith(one))
            or (other.endswith("/") and one.startswith(other)))


def _ref_overlap(written, read):
    """The first key of `written` (None: any ref) that may name a ref in `read`, for a deny to show, else None. The
    one overlap operation every ref check reads, whichever side holds a namespace bound."""
    for key in sorted(read if written is None else written):
        if any(_key_overlap(key, other) for other in read):
            return key
    return None


def _same_repo(here, env, target, git_env):
    """True or False whether the writer's repository is the commit's or push's; None when either cannot be proved."""
    if here is None:
        return None
    theirs, ours = common_dir(here, env), common_dir(target, git_env)
    return None if theirs is None or ours is None else theirs == ours


# The git subcommands that make a commit and so move HEAD's branch.
_COMMIT_MAKERS = ("commit", "merge", "rebase", "am", "cherry-pick", "revert")


# One ref write a command that may run before a git call makes in its repository: `keys` the ref keys it may write
# (`_ref_key`'s spelling, or a namespace bound ending in `/`), None for any ref; `writer` the command as it reads;
# `kind` "ref" (a ref writer, a fetch's local ref writes), "unread" (code the walk does not read), "commit" (a
# commit-making call: HEAD and its branch) or "fetch" (a fetch's or pull's remote-tracking update, `remotes/`).
RefEffect = namedtuple("RefEffect", "keys writer kind")


def _ref_effects(call, target, git_env):
    """[`RefEffect`] for each command that may run before `call` in the same call: the one ref-effect set of the
    invocation, which every ref check reads, each choosing by `kind` at its verdict. A git call in another repository
    moves none of `target`'s refs."""
    found = []
    for act, own in call.report.before(call):
        if own:
            continue
        git = act.call
        if git is None:
            if act.unread:
                found.append(RefEffect(None, act.shown, "unread"))
            continue
        if _same_repo(git.cwd, git.git_env or {}, target, git_env) is False:
            continue
        shown = "git " + git.sub
        if git.sub in ("fetch", "pull"):
            written = _fetch_writes(git, target, git_env)
            found.append(RefEffect(None if written is None else frozenset(written), shown, "ref"))
            found.append(RefEffect(frozenset({"remotes/"}), shown, "fetch"))
        if git.sub in _COMMIT_MAKERS or git.sub == "pull":
            found.append(RefEffect(frozenset(_commit_refs(git.cwd or target, git.git_env or git_env)), shown, "commit"))
        elif git.sub != "fetch":
            written = _ref_writer(git)
            if written is not None:
                found.append(RefEffect(None if written[0] is None else frozenset(written[0]), written[1], "ref"))
    return found


def _fetch_writes(git, target, git_env):
    """The local ref keys a `git fetch`, or a pull's fetch, writes outside the remote-tracking refs: FETCH_HEAD, each
    destination its refspecs name (the command line's, and the configured `remote.<r>.fetch` and `--refmap` ones git
    updates opportunistically), and the bound `tags/` for `--tags`, `--prune-tags` or a tag wildcard. Its
    remote-tracking writes are the invocation's "fetch" effect (`_ref_effects`). None when it may write any: an unread
    word, refspecs read from stdin, or a wildcard destination outside refs/tags/ and refs/remotes/."""
    rest = [_UNPROVABLE if word is None else word for word in _read_rest(git)]
    parsed = _git_opts(git.sub, rest)
    if "stdin" in parsed.flags:
        return None
    keys = {"FETCH_HEAD"} | ({"tags/"} if parsed.flags & {"t", "tags", "prune-tags"} else set())
    operands = list(parsed.operands)
    specs = [] if parsed.flags & {"all", "multiple"} else operands[1:]
    if _UNPROVABLE in operands:
        return None  # an unread remote or refspec
    configured = run_git(["config", "--get-regexp", r"^remote\..*\.fetch$"], git.cwd or target,
                         git.git_env if git.cwd else git_env) or ""
    specs += [line.split(" ", 1)[1] for line in configured.splitlines() if " " in line]
    specs += parsed.values.get("refmap", [])
    words = iter(specs)
    for spec in words:
        if spec == "tag":
            spec = "refs/tags/%s:refs/tags/%s" % ((next(words, "*"),) * 2)
        spec = spec.lstrip("+")
        if spec.startswith("^") or ":" not in spec:
            continue  # a negative refspec, or one that stores only FETCH_HEAD
        dst = spec.split(":", 1)[1]
        if not dst or dst.startswith("refs/remotes/"):
            continue
        if "*" in dst:
            if not dst.startswith("refs/tags/"):
                return None
            keys.add("tags/")
            continue
        key = _ref_key(dst)
        if key is None:
            return None
        keys.add(key)
    return keys


def _same_call_ref_write(call, sub, rest, target, git_env, planned=None, effects=None):
    """The deny for a commit or push whose refs a command that may run before it in the same call writes, or None.
    It reads the invocation's ref effects (`effects`, `_ref_effects`) of kind "ref" or "unread": a commit-making call
    and a fetch's remote-tracking update move refs as git's own commit and fetch do, and only the close reader
    (`_same_call_refs_moved`) counts them. A push's refs are its resolved plan's (`planned`, `_planned_push`,
    `_push_reads`). A commit's deny follows `_unhooked_publish` (D-IW, and it reports every amend); a push has no
    commit-time re-check."""
    if call.cwd is None or call.report is None:
        return None
    effects = _ref_effects(call, target, git_env) if effects is None else effects
    moves = [effect for effect in effects if effect.kind in ("ref", "unread")]
    if not moves:
        return None
    commit_side = publishes_index(sub, rest)
    acted = _commit_refs(target, git_env) if commit_side else _push_reads(
        planned if planned is not None else _planned_push(rest, target, git_env))
    if not acted:
        return None
    for written, writer, _kind in moves:
        key = _ref_overlap(written, acted)
        if key is None:
            continue
        if commit_side and not _unhooked_publish([sub] + list(rest), target, git_env, call):
            return None  # the commit-msg entry re-runs the commit checks against the index git writes (D-IW)
        shown = "HEAD" if key == "HEAD" else ("every ref" if key == "*" else "refs/" + key)
        return SAME_CALL_REF_WRITE % (sub, writer, shown, "commit" if commit_side else "push",
                                      "commit" if commit_side else "push")
    return None


_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_OBJECT_NAME = re.compile(r"[0-9a-f]{4,64}")  # a full or abbreviated object name, SHA-1 or SHA-256


def _same_call_refs_moved(call, target, git_env, effects=None):
    """The ref keys every ref effect of the invocation (`effects`, `_ref_effects`) may move, in `_ref_key`'s spelling
    or as a namespace bound, `*` for one that may move any ref. A stored green close proved the refs when the hook
    ran; a reader of that close reads the proved commit as unproved where one of these keys overlaps (`_ref_overlap`)
    a ref the push reads (`_record_reads`)."""
    if call.cwd is None or call.report is None:
        return frozenset()
    moved = set()
    for keys, _writer, _kind in (_ref_effects(call, target, git_env) if effects is None else effects):
        moved |= {"*"} if keys is None else keys
    return frozenset(moved)


# The refs git tries, in order, for a short name on the source side of a push (`git help revisions`): a source name
# resolves through the first that exists, so its dependency is every one that exists.
_SOURCE_RULES = ("%s", "refs/%s", "refs/tags/%s", "refs/heads/%s", "refs/remotes/%s", "refs/remotes/%s/HEAD")


def _resolve_source(source, root, git_env):
    """(the commit git pushes for `source`, the local ref keys it reads that commit from) as git resolves them in
    `root` when the hook runs. The commit is None where git cannot resolve it. The keys are HEAD and its branch for
    `HEAD`, every ref a name may resolve to by git's rules, none for a full sha (it sends that commit whatever any ref
    says), and `*` (any ref) for a word the shell does not hold, a revision expression the guard does not trace and a
    source no ref and no object answers."""
    if source == _UNPROVABLE or any(mark in source for mark in "$`*?"):
        return None, frozenset({"*"})
    rev = run_git(["rev-parse", "--verify", "--quiet", source + "^{commit}"], root, git_env)
    commit = rev.strip() if rev and rev.strip() else None
    if _FULL_SHA.fullmatch(source):
        return commit, frozenset()
    if source in ("HEAD", "@"):
        return commit, frozenset(_commit_refs(root, git_env))
    base = re.split(r"[~^]", source, maxsplit=1)[0]
    if not base or any(mark in base for mark in "@{}:"):
        return commit, frozenset({"*"})
    candidates = [rule % base for rule in _SOURCE_RULES if (rule % base).startswith("refs/")]
    listed = run_git(["for-each-ref", "--format=%(refname)"] + candidates, root, git_env) or ""
    found = {line.strip() for line in listed.splitlines()} & set(candidates)
    keys = {_ref_key(name) for name in found}
    if commit is not None and not keys and _OBJECT_NAME.fullmatch(base):
        named = run_git(["rev-parse", "--verify", "--quiet", base], root, git_env)
        if named and named.strip().startswith(base):
            return commit, frozenset()  # an object name, which no ref move changes
    # Any other name no `refs/` entry answers (FETCH_HEAD, ORIG_HEAD, MERGE_HEAD) is a file a command may rewrite.
    return commit, frozenset(keys) if keys and None not in keys else frozenset({"*"})


def _harness_hooks(cwd, git_env):
    """True when a commit in `cwd` with `git_env` (the invocation's one environment) runs this harness's hooks path,
    False when git's configuration names another, None when that configuration is not one the guard holds. It reads
    the configuration git will see: `-c` (GIT_CONFIG_PARAMETERS), a GIT_CONFIG_* value, HOME, XDG_CONFIG_HOME and the repository's own
    `core.hooksPath`, never the command's text (a commit message is data)."""
    if any(value == _UNPROVABLE for key, value in (git_env or {}).items() if moves_configuration(key)):
        return None
    configured = run_git(["config", "--get", "core.hooksPath"], cwd, git_env)
    return bool(configured) and configured.strip().replace("\\", "/").rstrip("/") == ".claude/githooks"


def _same_call_hook_write(call, rest, target, git_env):
    """The deny for a commit whose commit-time entry a command that may run before it in the same call writes, or
    None: git runs that entry when it writes the commit and it is what re-runs every commit judge there, so the guard
    read a hook the commit will not run. A commit that skips the hook, or one git runs with a hooks path that is not
    this harness's, runs no such entry."""
    if _skips_hooks(rest) or call.cwd is None or call.report is None or not call.report.changes(call):
        return None
    top = run_git(["rev-parse", "--show-toplevel"], target, git_env)
    if not top or not top.strip():
        return None
    root = resolve_path(target, top.strip())
    rel = next((rel for rel in _COMMIT_TIME_FILES
                if call.report.writes(call, [os.path.join(root, ".claude", *rel.split("/"))])), None)
    if rel is None:
        return None
    if _harness_hooks(target, git_env) is False and not _hook_config_change(call, target, git_env):
        return None  # git runs another hooks path, and nothing earlier in the call may change that
    return SAME_CALL_HOOK_WRITE % (_unnamed_writer(call, worktree=True) or "a write to `%s`" % rel, rel)


# The options of each git subcommand a discard case reads, as git's parse-options reads them (`_shell_lex.options`:
# bundles, a value in the bundle or the next word, unique long prefixes, options after operands until `--`): short
# letters taking a value, long names, long names taking a value. A long list is complete enough to
# resolve a prefix the way git does; a prefix that could mean a dangerous option counts as that option.
def _git_opts(sub, args):
    return options(list(args), *GIT_OPTIONS[sub])


_SIDE_UNSAFE = (".tscn", ".tres")


# Options a path-scoped discard may carry and still be judged by the worktree diff alone. Any other
# (`--staged`/`-S`, `--worktree`/`-W`, a short `-s <tree>`, `-f`, a bundle) reads as a loss.
_NO_LOSS_OPTS = {"--theirs", "--ours", "-q", "--quiet"}


@dataclass(frozen=True)
class Discard:
    """One destructive Git invocation, parsed once. `paths` are the operands a checkout/restore would
    overwrite, `targets` the named branches or stash entries, `flags` every dash option in order."""
    action: str
    paths: tuple = ()
    refs: tuple = ()
    flags: tuple = ()
    targets: tuple = ()
    source: str | None = None
    side: str | None = None
    separated: bool = False
    bulk: bool = False


@dataclass(frozen=True)
class Evidence:
    """What the repository shows about a parsed discard. Every fact defaults to the unproven value, so a
    failed read denies instead of allowing."""
    redirected: bool = False
    lossless: bool = False
    unstored: tuple = ()
    owned: bool = False
    clean: bool = False
    problems: tuple = ()
    preserved: bool = False


def _bulk(paths, cwd):
    """True when a named path is `.`, `:/`, `/`, a glob or a directory, so the retry names files instead."""
    return any(p in (".", ":/", "/") or re.search(r"[*?\[\]$`%]", p)
               or (cwd and os.path.isdir(os.path.join(cwd, p))) for p in paths)


def _is_commit(name, cwd):
    """True when `name` names a commit in `cwd`, so `git checkout <name> [<path>...]` reads it as a ref; without a
    readable repository the first operand is taken as the ref, as git's own parse leans."""
    if cwd is None or name == "-" or name.startswith("@{"):
        return True
    return run_git(["rev-parse", "--verify", "-q", name + "^{commit}"], cwd) is not None


def _parse_tree(sub, rest, cwd):
    """A checkout or restore that overwrites worktree paths, a forced checkout (every uncommitted edit), or None (a
    branch switch, a branch creation, a staged-only restore). Without `--`, `git checkout <a> [<b>...]` reads `<a>` as
    a ref when it names a commit and as a path otherwise, as git does."""
    split = rest.index("--") if "--" in rest else len(rest)
    head, separated = rest[:split], "--" in rest
    parsed = _git_opts(sub, head)
    flags = tuple(a for a in head if a.startswith("-"))
    source = next((a.split("=", 1)[1] for a in flags if a.startswith("--source=")), None)
    if sub == "restore":
        if (("S" in parsed.flags or "staged" in parsed.exact)
                and not ("W" in parsed.flags or "worktree" in parsed.flags)):
            return None
        refs, paths = (), tuple(parsed.operands) + tuple(rest[split + 1:])
    else:
        if parsed.flags & {"b", "B", "orphan"}:
            return None
        forced = bool(parsed.flags & {"f", "force"})
        named = parsed.operands
        if _keeps_local_changes(sub, rest):
            return None
        if separated:
            refs, paths = tuple(named), tuple(rest[split + 1:])
        elif named and _is_commit(named[0], cwd):
            refs, paths = (named[0],), tuple(named[1:])
        else:
            refs, paths = (), tuple(named)
        if not paths and not forced:
            return None
        # v1 read `git checkout .` as an unseparated discard; it keeps that reading.
        separated = separated or (bool(paths) and "." not in rest)
    return Discard(sub, paths=paths, refs=refs, flags=flags, source=source,
                   side="theirs" if "--theirs" in flags else "ours" if "--ours" in flags else None,
                   separated=separated, bulk=_bulk(paths, cwd))


# The options a branch switch may carry and still discard nothing: git aborts a switch that would lose a local
# change unless told `--force`/`--discard-changes` or `--merge` (git-switch(1); git-checkout(1) `--merge`: "staged
# changes may be lost"). `--orphan` removes every tracked file and `-C`/`-B` reset a branch, so neither is here.
_SWITCH_KEEPS = {"checkout": frozenset(("q", "quiet", "progress", "detach", "ignore-other-worktrees", "guess")),
                 "switch": frozenset(("q", "quiet", "progress", "detach", "d", "c", "create", "guess", "track", "t",
                                      "ignore-other-worktrees"))}


def _keeps_local_changes(sub, rest):
    """True when `git <sub> <rest>` is a branch switch that discards nothing, in any repository: a `switch`, or a
    `checkout --detach` (it takes one commit and no paths), with no option outside `_SWITCH_KEEPS`."""
    keeps = _SWITCH_KEEPS.get(sub)
    if keeps is None or "--" in rest:
        return False
    parsed = _git_opts(sub, rest)
    if sub == "checkout" and ("detach" not in parsed.flags or len(parsed.operands) > 1):
        return False
    return parsed.flags <= keeps and len(parsed.operands) <= 2


def _flags(rest):
    return tuple(a for a in rest if a.startswith("-"))


def _operands(rest):
    return tuple(a for a in rest if not a.startswith("-"))


def _lost_path(d, cwd, git_env):
    """(judged, the first path whose content the discard would lose). `judged` False means the request's
    shape cannot be proven lossless: no repository, a checkout with no `--`, a flag the diff cannot judge,
    or a bulk path. A `judged` True with no path means every named path loses nothing. A restore of a path
    absent from the worktree writes bytes and overwrites none."""
    if cwd is None or (d.action == "checkout" and not d.separated):
        return False, None
    if (not d.paths or len(d.refs) > 1
            or any(o not in _NO_LOSS_OPTS and not o.startswith("--source=") for o in d.flags)
            or any(p in (".", ":/", "/") or re.search(r"[*?\[\]$`%]", p) for p in d.paths)):
        return False, None
    base = d.refs[0] if d.refs else d.source
    for path in d.paths:
        if "__pycache__" in Path(path).parts and ".." not in Path(path).parts and not path.startswith(":"):
            continue
        if d.side:
            if path.lower().endswith(_SIDE_UNSAFE):
                return True, path
            if not (run_git(["ls-files", "-u", "--", path], cwd, git_env) or "").strip():
                return True, path
            continue
        # A cwd that is no directory (a `cd` that will fail, an unresolved `-C "$VAR"`) holds no path, so its absent
        # paths prove nothing (a second consumer's aaa816fc).
        if (d.action == "restore" and not path.startswith(":") and os.path.isdir(cwd)
                and not os.path.lexists(os.path.join(cwd, path))):
            continue
        diff = ["diff", "--quiet", "--ignore-cr-at-eol"] + ([base] if base else []) + ["--", path]
        if (run_git(diff, cwd, git_env) is None and not (base and _clean_in_head(path, cwd, git_env))
                and not (_content_stored(path, cwd) and (d.action == "restore" or not base))):
            return True, path
    return True, None


def _content_stored(path, cwd):
    """True when git's object store holds the working-tree bytes of `path`, so discarding them loses nothing
    git cannot reproduce (`_delete_rule.worktree_unstored`). A restore or a checkout from the index
    qualifies; a checkout from another ref also overwrites the index, whose staged bytes this does not judge."""
    if not os.path.isfile(os.path.join(cwd, path)):
        return False
    return worktree_unstored(cwd, [path]) == []


def _clean_in_head(path, cwd, git_env=None):
    """True when HEAD tracks `path` and neither the index nor the worktree holds an edit to it: overwriting it
    from another commit loses nothing git does not still hold (landing a merge onto a shared checkout)."""
    if run_git(["cat-file", "-e", "HEAD:" + path], cwd, git_env) is None:
        # Absent from HEAD, the index and the worktree: the checkout creates it and overwrites nothing.
        return (not os.path.lexists(os.path.join(cwd, path))
                and run_git(["ls-files", "--", path], cwd, git_env) == "")
    return (run_git(["diff", "--quiet", "--ignore-cr-at-eol", "HEAD", "--", path], cwd, git_env) is not None
            and run_git(["diff", "--quiet", "--cached", "HEAD", "--", path], cwd, git_env) is not None)


def _stash_preserved(flags, targets, cwd, git_env=None):
    """True when the one stash entry `git stash drop` targets loses nothing git cannot reach: a ref outside
    refs/stash holds the entry commit, or `_stash_changes_held` finds every change it carries in one ref's tip."""
    if len(targets) > 1 or [a for a in flags if a not in ("-q", "--quiet")] or not cwd:
        return False
    sha = run_git(["rev-parse", "--verify", "--quiet", (targets or ("stash@{0}",))[0] + "^{commit}"], cwd, git_env)
    if not sha or not sha.strip():
        return False
    holders = run_git(["for-each-ref", "--contains", sha.strip(), "--format=%(refname)"], cwd, git_env)
    if any(ref and ref != "refs/stash" for ref in (holders or "").splitlines()):
        return True
    return _stash_changes_held(sha.strip(), cwd, git_env)


_STASH_PREFILTER_PATHS = 16


def _tree_names(args, cwd, git_env):
    """The NUL-separated path list of a `git diff`/`ls-tree` call as a set, or None when the call failed."""
    out = run_git(args, cwd, git_env)
    return None if out is None else {p for p in out.split("\0") if p}


def _stash_changes_held(stash, cwd, git_env=None):
    """True when one ref outside refs/stash has, at its tip, every change the stash entry carries: each tracked
    path the entry's worktree tree or its index commit (`stash^2`) changes against its base (`stash^1`), and each
    file of its untracked commit (`stash^3`), is byte- and mode-equal at that tip (the worktree and index versions
    both, so a staged version no tip holds is not lost silently). Fails closed on a deleted branch, a branch that
    moved past the change, a detached HEAD (no ref), a partial match, an entry with no change to compare, a path a
    batch query cannot name (a newline or an undecodable byte) and any git failure. `cat-file --batch-check`
    prefilters every ref tip in one process on the first `_STASH_PREFILTER_PATHS` paths, a cost bound only: the
    tree diffs on each surviving tip are the verdict."""
    index = run_git(["rev-parse", "--verify", "--quiet", stash + "^2^{tree}"], cwd, git_env)
    base = run_git(["rev-parse", "--verify", "--quiet", stash + "^1^{tree}"], cwd, git_env)
    untracked = run_git(["rev-parse", "--verify", "--quiet", stash + "^3^{tree}"], cwd, git_env)
    if not index or not base:
        return False
    worktree_paths = _tree_names(["diff", "--name-only", "-z", "--no-renames", stash + "^1", stash], cwd, git_env)
    index_paths = _tree_names(["diff", "--name-only", "-z", "--no-renames", stash + "^1", stash + "^2"], cwd, git_env)
    untracked_paths = (_tree_names(["ls-tree", "-r", "--name-only", "-z", stash + "^3"], cwd, git_env)
                       if untracked and untracked.strip() else set())
    if worktree_paths is None or index_paths is None or untracked_paths is None:
        return False
    expected = ([(stash, p) for p in sorted(worktree_paths)]
                + [(stash + "^2", p) for p in sorted(index_paths - worktree_paths)]
                + [(stash + "^3", p) for p in sorted(untracked_paths)])
    if not expected or any("\n" in p or "�" in p for _, p in expected):
        return False
    refs = run_git(["for-each-ref", "--format=%(objectname) %(refname)"], cwd, git_env)
    if refs is None:
        return False
    tips = []
    for line in refs.splitlines():
        tip, _, name = line.partition(" ")
        if tip and name != "refs/stash" and tip not in tips:
            tips.append(tip)
    probe = expected[:_STASH_PREFILTER_PATHS]
    queries = [f"{tree}:{p}" for tree, p in probe]
    for tip in tips:
        queries.extend(f"{tip}:{p}" for _, p in probe)
    batch = _git_run.soft_text(["cat-file", "--batch-check"], cwd=cwd, env=git_env, timeout=30,
                               input=("\n".join(queries) + "\n").encode("utf-8"))
    rows = (batch or "").splitlines()
    if batch is None or len(rows) != len(queries):
        return False
    answers = [None if row.endswith(" missing") else row.split(" ", 1)[0] for row in rows]
    want = answers[:len(probe)]
    for n, tip in enumerate(tips):
        if answers[len(probe) * (n + 1):len(probe) * (n + 2)] != want:
            continue
        if _tip_holds_stash(tip, stash, worktree_paths, index_paths, untracked_paths, cwd, git_env):
            return True
    return False


def _tip_holds_stash(tip, stash, worktree_paths, index_paths, untracked_paths, cwd, git_env):
    """The exact verdict for one ref tip: no path the entry's worktree tree changes differs between the tip and
    that tree, no path its index commit changes differs between the tip and that commit, and no untracked file
    differs between the tip and `stash^3`."""
    for side, paths in ((stash, worktree_paths), (stash + "^2", index_paths)):
        if paths:
            differing = _tree_names(["diff", "--name-only", "-z", "--no-renames", tip, side], cwd, git_env)
            if differing is None or differing & paths:
                return False
    if untracked_paths:
        differing = _tree_names(["diff", "--name-only", "-z", "--no-renames", "--diff-filter=AMTU", tip, stash + "^3"],
                                cwd, git_env)
        if differing is None or differing & untracked_paths:
            return False
    return True


_BRANCH_DELETE_FLAGS = ("-D", "-d", "--delete", "--force", "-f", "-q", "--quiet")


def _branch_delete(rest):
    """`git branch <rest>` as a force delete (`-D`, `-d -f`, `-df`, `--delete --force`, any prefix, either order,
    before or after the names), or None: Discard with each option spelled `-x`/`--name` and the named branches."""
    parsed = _git_opts("branch", rest)
    if not ("D" in parsed.flags or (parsed.flags & {"d", "delete"} and parsed.flags & {"f", "force"})):
        return None
    flags = tuple(sorted(("-" if len(f) == 1 else "--") + f for f in parsed.flags))
    return Discard("branch-delete", flags=flags, targets=tuple(parsed.operands))


def _branch_deletion_problems(names, flags, cwd, git_env=None):
    """Why `branch -D` would lose a commit: one line per unmet branch, empty when it loses none. A branch is safe
    when it is a `scratch/<name>` session fixture, when HEAD or origin/HEAD holds every one of its commits
    (`_delete_rule.commits_landed`: a cherry-picked or rebase-landed branch, which `-d` refuses; never read through
    a redirected repository), or when a ref outside the deleted set (a remote-tracking ref, a tag, `refs/preserve/`)
    holds its tip. Any other flag, a missing branch or a failed git call is a problem."""
    if not cwd or not names:
        return ["no branch is named, or the repository cannot be read"]
    problems = ["flag `%s` is not one `branch -D` is judged with" % a
                for a in flags if a not in _BRANCH_DELETE_FLAGS]
    bases = ["HEAD"] + (["refs/remotes/origin/HEAD"]
                        if run_git(["rev-parse", "--verify", "-q", "refs/remotes/origin/HEAD"], cwd, git_env) else [])
    doomed = {"refs/heads/" + n for n in names}
    redirected = any((git_env or {}).get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR",
                                                      "GIT_OBJECT_DIRECTORY"))
    top = None if redirected else run_git(["rev-parse", "--show-toplevel"], cwd, git_env)
    root = Path((top or "").strip() or cwd)
    for name in names:
        tip = run_git(["rev-parse", "--verify", "-q", "refs/heads/" + name], cwd, git_env)
        if tip is None or not tip.strip():
            problems.append("`%s` is not a local branch" % name)
            continue
        if name.startswith("scratch/"):
            continue
        if not redirected and any(commits_landed(root, tip.strip(), base) for base in bases):
            continue
        holders = run_git(["for-each-ref", "--contains", tip.strip(), "--format=%(refname)"], cwd, git_env)
        if not any(ref and ref not in doomed for ref in (holders or "").splitlines()):
            problems.append("`%s` holds commits no other ref has" % name)
    return problems


_BRANCH_CREATE_FLAGS = {"f", "force", "q", "quiet", "track", "no-track", "create-reflog"}


def _branch_overwrite(rest):
    """`git branch -M/-C/-f` (or `-m`/`-c` with `-f`, any prefix, either order) as a Discard naming the branch it
    writes over: the last operand of a move or copy, the first of a forced create. None for any other call
    (a delete is `_branch_delete`'s, a list or a rename without force never overwrites)."""
    parsed = _git_opts("branch", rest)
    flags, names = parsed.flags, parsed.operands
    if flags & {"d", "D", "delete"} or not names:
        return None
    forced = bool(flags & {"f", "force"})
    if flags & {"M", "C"} or (forced and flags & {"m", "move", "c", "copy"}):
        target = names[-1]
    elif forced and flags <= _BRANCH_CREATE_FLAGS:
        target = names[0]
    else:
        return None
    return Discard("branch-overwrite", flags=tuple(sorted(("-" if len(f) == 1 else "--") + f for f in flags)),
                   targets=(target,))


def _overwrite_facts(d, cwd, git_env, transcript_path):
    """A branch that does not exist yet loses nothing; an existing one is judged as `branch -D` judges it."""
    if cwd:
        tip = run_git(["rev-parse", "--verify", "-q", "refs/heads/" + d.targets[0]], cwd, git_env)
        if tip is None or not tip.strip():
            return Evidence()
    return Evidence(problems=tuple(_branch_deletion_problems(d.targets, (), cwd, git_env)))


def _update_ref_delete(rest):
    parsed = _git_opts("update-ref", rest)
    if "d" not in parsed.flags:
        return None
    return Discard("update-ref-delete", flags=_flags(rest), targets=tuple(parsed.operands[:1]))


def _ref_deletion_problems(d, cwd, git_env):
    """Why `update-ref -d` would lose a commit, as `_branch_deletion_problems` words it: a branch is judged as
    `branch -D` judges it; any other ref (tag, remote-tracking, preserve, stash) is safe when another ref holds its
    tip. An absent ref removes nothing; a name outside `refs/` or a symbolic ref cannot be proved."""
    if not cwd or not d.targets:
        return ["no ref is named, or the repository cannot be read"]
    ref = d.targets[0]
    if not ref.startswith("refs/"):
        return ["`%s` is not a full ref name (`refs/...`), so the ref it deletes is not proved" % ref]
    if run_git(["symbolic-ref", "-q", ref], cwd, git_env):
        return ["`%s` is a symbolic ref, so the delete lands on the ref it names" % ref]
    tip = run_git(["rev-parse", "--verify", "-q", ref], cwd, git_env)
    if tip is None or not tip.strip():
        return []
    if ref.startswith("refs/heads/"):
        return _branch_deletion_problems([ref[len("refs/heads/"):]], (), cwd, git_env)
    holders = run_git(["for-each-ref", "--contains", tip.strip(), "--format=%(refname)"], cwd, git_env)
    if any(r and r != ref for r in (holders or "").splitlines()):
        return []
    return ["`%s` holds commits no other ref has" % ref]


def _in_own_worktree(cwd, git_env, transcript_path):
    """True when `cwd` (resolved through `-C`) lies in a worktree this session created, a submodule checked out
    inside one included: that clone is the session's own. Redirected git state or an unknown session reads False."""
    if (not cwd or not transcript_path
            or any((git_env or {}).get(k) for k in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE'))):
        return False
    return any(session_created_worktree(top, transcript_path)
               for top in worktree_chain(cwd, lambda flag, start: run_git(["rev-parse", flag], start, git_env)))


def _worktree_clean(cwd, git_env):
    """True when the worktree holds nothing uncommitted, untracked files included. An unreadable status reads as
    dirty."""
    status = run_git(['status', '--short'], cwd, git_env)
    return status is not None and status.strip() == ''


def _tree_facts(d, cwd, git_env, transcript_path):
    if any((git_env or {}).get(k) for k in ('GIT_DIR', 'GIT_WORK_TREE')):
        return Evidence(redirected=True)
    if d.action in ("checkout", "switch") and not d.paths:  # a forced switch discards every uncommitted change
        if cwd is not None and _worktree_clean(cwd, git_env):
            return Evidence(lossless=True)
        return Evidence(owned=_in_own_worktree(cwd, git_env, transcript_path))
    judged, lost = _lost_path(d, cwd, git_env)
    if judged and lost is None:
        return Evidence(lossless=True)
    eligible = d.separated if d.action == "checkout" else bool(d.paths or d.flags or d.refs or d.separated)
    return Evidence(unstored=(lost,) if lost else (), owned=eligible and _in_own_worktree(cwd, git_env, transcript_path))


def _reset_facts(d, cwd, git_env, transcript_path):
    owned = _in_own_worktree(cwd, git_env, transcript_path)
    return Evidence(owned=owned, clean=owned and _worktree_clean(cwd, git_env))


def _tree_passes(ev):
    return not ev.redirected and (ev.lossless or ev.owned)


_SAVE_FIRST = "save it first: `git update-ref refs/preserve/<name> $(git hash-object -w <path>)`, "


def _checkout_denial(d, ev):
    if not d.paths:
        retry = "then commit or save each edit and switch without `-f`."
    elif d.bulk:
        retry = "then name the saved files, not a directory or glob: `git checkout -- <file> [<file>...]`."
    elif d.refs:
        retry = "then run `git restore --source=%s -- <file> [<file>...]`." % d.refs[0]
    else:
        retry = "then rerun this command in its own call: the guard reads the tree before any part of a call runs."
    return ("BLOCKED `git checkout` worktree discard (CLAUDE.core.md §Shell Discipline: an unsaved edit would be lost) — "
            "overwrites uncommitted edits to those paths, which may be another session's; leave another session's "
            "edit to that session. To discard your own edit, " + _SAVE_FIRST + retry)


def _restore_denial(d, ev):
    parsed = _git_opts("restore", d.flags)
    if {"W", "worktree"} & parsed.flags:
        head = "with `--worktree`/`-W`"
        retry = "then run it without `--worktree`/`-W` (restore's default), naming the saved files."
    elif "s" in parsed.flags or "source" in parsed.values:
        head = "without `--staged`"
        retry = ("then spell the source `--source=<ref>` and name the saved files." if "-s" in d.flags
                 else "then rerun this command in its own call: the guard reads the tree before any part of a call runs.")
    else:
        head = "as a bare restore"
        retry = ("then name the saved files, not a directory or glob: `git restore <file> [<file>...]`." if d.bulk
                 else "then rerun this command in its own call: the guard reads the tree before any part of a call runs.")
    return ("BLOCKED `git restore` %s (CLAUDE.core.md §Shell Discipline: an unsaved edit would be lost) — " % head +
            "discards uncommitted worktree edits, which may be another session's; leave another session's edit "
            "to that session. To discard your own edit, " + _SAVE_FIRST + retry)


def _switch_denial(d, ev):
    return ("BLOCKED `git switch -f` (CLAUDE.core.md §Shell Discipline: an unsaved edit would be lost) — "
            "`-f`/`--discard-changes` throws away every uncommitted edit in this worktree, which may be another "
            "session's; leave another session's edit to that session. To discard your own, "
            + _SAVE_FIRST + "then commit or save each edit and switch without `-f`.")


# What each ref-losing call is called in its deny: (the call, what it does to the ref, the retry noun).
_REF_VERBS = {"branch-delete": ("`git branch -D`", "force-deleting", "delete"),
              "branch-overwrite": ("`git branch -M/-C/-f`", "overwriting", "call"),
              "update-ref-delete": ("`git update-ref -d`", "deleting", "delete")}


def _branch_denial(d, ev):
    call, doing, noun = _REF_VERBS[d.action]
    unreachable = [p for p in ev.problems if p.endswith("holds commits no other ref has")]
    return ("BLOCKED %s (CLAUDE.core.md §Shell Discipline: unreachable commits would be lost) — " % call
            + ("%s %s" % (doing, ", ".join("`%s`" % t for t in d.targets)) if d.action != "branch-delete" else doing)
            + " would lose commits: " + "; ".join(ev.problems) + ". "
            + ("Name only local branches, with no flag beyond `-D`. "
               if d.action == "branch-delete" and len(unreachable) < len(ev.problems) else "")
            + ("Keep each branch's commits reachable with `git update-ref refs/preserve/<name> <branch>`, "
               "then the same %s passes." % noun if unreachable else ""))


def _stash_drop_denial(d, ev):
    target = d.targets[0] if d.targets else "stash@{0}"
    return ("BLOCKED `git stash drop` (CLAUDE.core.md §Shell Discipline: a stash no ref holds would be lost) — stashed "
            "work is unreferenced once dropped. Keep it reachable, then drop: "
            f"`git update-ref refs/preserve/<name> {target}`, then the same drop passes.")


# A loss the floor cannot read (a remote's refs, history rewritten in place, unreachable objects, files no repository
# holds) denies with the step that removes the loss; no reply, owner's or agent's, changes that verdict.
_UNREAD_LOSS = "(CLAUDE.core.md §Shell Discipline: a loss the guard cannot read goes to the runtime's check) — "
_DELETE_BY_NAME = ("Run `git clean -n` to list the files, then delete the ones you made by name with `rm <file>`; a "
                   "peer's untracked file is that peer's to remove.")


def _clean_forced(parsed):
    """`git clean` that deletes: forced, and no dry run (`-n`, or `--dry-run` spelled in full as v1 read it)."""
    return bool(parsed.flags & {"f", "force"}) and "n" not in parsed.flags and "dry-run" not in parsed.exact


def _clean_unforced(parsed):
    """`git clean` with no `-f`, no dry run and no `-i`: it deletes only where `clean.requireForce` is false."""
    return (not parsed.flags & {"f", "force", "n", "i", "interactive"} and "dry-run" not in parsed.exact)


def _clean_config_facts(d, cwd, git_env, transcript_path):
    """`clean.requireForce` as git reads it for this call (repo config, then `-c`): only an explicit false makes
    the unforced clean delete. An unset or unreadable value is git's default, which refuses. No repository to
    read leaves the call unproved."""
    if cwd is None:
        return Evidence()
    value = run_git(["config", "--type=bool", "--get", "clean.requireForce"], cwd, git_env)
    return Evidence(lossless=not (value is not None and value.strip() == "false"))


def _push_specs(parsed):
    """The refspec operands of a push: all but the remote, unless `--repo` names the remote."""
    return parsed.operands if parsed.values.get("repo") else parsed.operands[1:]


def _push_deletes(parsed):
    """A push that deletes remote refs: `--delete`/`-d`, `--mirror`, or a `:<ref>` refspec."""
    return bool(parsed.flags & {"d", "delete", "mirror"}) or any(op.startswith(":") for op in _push_specs(parsed))


def _push_delete_denial(d, ev):
    refs = ", ".join("`%s`" % t.lstrip(":") for t in d.targets)
    if any(f.startswith("--m") for f in d.flags):
        what = "`--mirror` makes the remote's refs match this clone's, deleting every ref this clone lacks"
    else:
        what = "deletes %s on the remote" % (refs or "a ref")
    return ("BLOCKED `git push` that deletes remote refs " + _UNREAD_LOSS + what + ", and the commits only that ref "
            "held with it. Leave the remote's refs.")


def _reflog_delete_denial(d, ev):
    names = ", ".join("`%s`" % t for t in d.targets) or "reflog entries"
    return ("BLOCKED `git reflog delete` " + _UNREAD_LOSS + "deleting %s drops a recovery point, and the reflog is the "
            "last recovery path for lost commits. Leave it." % names)


def _push_forced(parsed):
    """A push that may overwrite remote history: `-f`, a `--force*` option, or a `+<refspec>` (`--repo` naming the
    remote leaves every operand a refspec, `_push_specs`)."""
    return (bool(parsed.flags & {"f", "force", "force-with-lease", "force-if-includes"})
            or any(op.startswith("+") for op in _push_specs(parsed)))


@dataclass(frozen=True)
class Case:
    """One git discard the floor judges. `parse(sub, rest, cwd)` returns the parsed call or None; `facts(d, cwd,
    git_env, transcript_path)` reads the evidence once (None reads none); `passes(ev)` is True when that evidence
    shows the discard loses nothing (None never passes); `denial` is the block text, or `denial(d, ev)` renders it
    from the same request and evidence. `unread` marks a loss the floor cannot read (a remote's refs, history rewritten
    in place, unreachable objects, files no repository holds): such a case goes to the runtime's consent check through
    `_consent_for`, where a case that observes its loss denies in every mode. A new loss case is one row and its table
    test."""
    parse: object
    denial: object
    facts: object = None
    passes: object = None
    unread: bool = False


class Ask(str):
    """A git verdict that forces the owner's prompt: an allow rule would skip the runtime's check on a loss the floor
    cannot read. A caller that only tests truth reads it as a block."""


CASES = (
    Case(lambda sub, rest, cwd: _parse_tree(sub, rest, cwd) if sub == "checkout" else None, _checkout_denial,
         _tree_facts, _tree_passes),
    Case(lambda sub, rest, cwd: _parse_tree(sub, rest, cwd) if sub == "restore" else None, _restore_denial,
         _tree_facts, _tree_passes),
    Case(lambda sub, rest, cwd: Discard("reset --hard", flags=_flags(rest))
         if sub == "reset" and "hard" in _git_opts("reset", rest).flags else None,
         "BLOCKED `git reset --hard` (CLAUDE.core.md §Shell Discipline: an unsaved edit would be lost) — "
         "discards every uncommitted change in the shared worktree with "
         "no undo. Use `git reset --keep` to move HEAD and keep local edits.",
         _reset_facts, lambda ev: ev.owned and ev.clean),
    Case(lambda sub, rest, cwd: Discard("clean") if sub == "clean" and _clean_forced(_git_opts("clean", rest))
         else None,
         "BLOCKED `git clean -f` " + _UNREAD_LOSS + "deletes untracked files permanently (git has no copy). "
         + _DELETE_BY_NAME, unread=True),
    Case(lambda sub, rest, cwd: Discard("force-push") if sub == "push" and _push_forced(_git_opts("push", rest))
         else None,
         "BLOCKED force-push " + _UNREAD_LOSS + "rewrites remote history and can erase commits other checkouts still "
         "depend on. Rebase onto the remote and push normally.", unread=True),
    Case(lambda sub, rest, cwd: Discard("switch", flags=_flags(rest))
         if sub == "switch" and _git_opts("switch", rest).flags & {"f", "force", "discard-changes"} else None,
         _switch_denial, _tree_facts, _tree_passes),
    Case(lambda sub, rest, cwd: Discard("push-delete", flags=_flags(rest),
                                        targets=tuple(_push_specs(_git_opts("push", rest))))
         if sub == "push" and _push_deletes(_git_opts("push", rest)) else None,
         _push_delete_denial, unread=True),
    Case(lambda sub, rest, cwd: Discard("clean-config") if sub == "clean" and _clean_unforced(_git_opts("clean", rest))
         else None,
         "BLOCKED `git clean` without `-f` " + _UNREAD_LOSS + "`clean.requireForce` is false here, so clean deletes "
         "untracked files permanently (git has no copy) without `-f`. " + _DELETE_BY_NAME,
         _clean_config_facts, lambda ev: ev.lossless, unread=True),
    Case(lambda sub, rest, cwd: _branch_overwrite(rest) if sub == "branch" else None,
         _branch_denial, _overwrite_facts, lambda ev: not ev.problems),
    Case(lambda sub, rest, cwd: _update_ref_delete(rest) if sub == "update-ref" else None,
         _branch_denial,
         lambda d, cwd, git_env, tp: Evidence(problems=tuple(_ref_deletion_problems(d, cwd, git_env))),
         lambda ev: not ev.problems),
    Case(lambda sub, rest, cwd: Discard("reflog-delete", targets=_operands(rest[1:]))
         if sub == "reflog" and rest[:1] == ("delete",) else None,
         _reflog_delete_denial, unread=True),
    Case(lambda sub, rest, cwd: _branch_delete(rest) if sub == "branch" else None,
         _branch_denial,
         lambda d, cwd, git_env, tp: Evidence(problems=tuple(_branch_deletion_problems(d.targets, d.flags, cwd,
                                                                                         git_env))),
         lambda ev: not ev.problems),
    Case(lambda sub, rest, cwd: Discard("stash drop", flags=_flags(rest[1:]), targets=_operands(rest[1:]))
         if sub == "stash" and rest[:1] == ("drop",) else None,
         _stash_drop_denial,
         lambda d, cwd, git_env, tp: Evidence(preserved=_stash_preserved(d.flags, d.targets, cwd, git_env)),
         lambda ev: ev.preserved),
    Case(lambda sub, rest, cwd: Discard("stash clear") if sub == "stash" and rest[:1] == ("clear",) else None,
         "BLOCKED `git stash clear` " + _UNREAD_LOSS + "stashed work is unreferenced once cleared. Keep each entry "
         "reachable with `git update-ref refs/preserve/<name> stash@{<n>}`, then drop it with `git stash drop`.",
         unread=True),
    Case(lambda sub, rest, cwd: Discard("reflog-expire") if sub == "reflog" and "expire" in rest else None,
         "BLOCKED `git reflog expire` " + _UNREAD_LOSS + "the reflog is the last recovery path for lost commits. Leave "
         "expiry to git's own schedule.", unread=True),
    Case(lambda sub, rest, cwd: Discard("gc-prune") if sub == "gc" and "prune" in _git_opts("gc", rest).flags
         else None,
         "BLOCKED `git gc --prune` " + _UNREAD_LOSS + "permanently removes unreachable objects that reflog recovery "
         "depends on. Run `git gc` without `--prune`.", unread=True),
    Case(lambda sub, rest, cwd: Discard(sub) if sub in ("filter-branch", "filter-repo") else None,
         lambda d, ev: "BLOCKED `git %s` " % d.action + _UNREAD_LOSS + "rewrites every commit in place, invalidating "
         "all existing clones and hashes. Make the change as a new commit.", unread=True),
)


def verdict(args, cwd=None, git_env=None, transcript_path=None, mode=None, tool="Bash", spelled=(), judged=None):
    """A block message for one git invocation, or None; an `Ask` where the owner's prompt must answer. `cwd` is the
    repo the call targets; without it a checkout/restore discard is judged unsafe. `mode` and `tool` are the payload's:
    a discard whose loss the floor cannot read passes where the runtime judges consent (`_consent_for`). `spelled` is
    the words of the subcommand the client runs, as written: what an allow rule matches. `judged` answers whether the
    floor judges this call: False only for a throwaway probe repository, where a discard passes."""
    if not args:
        return None
    sub, rest = args[0], tuple(args[1:])
    for case in CASES:
        d = case.parse(sub, rest, cwd)
        if d is None:
            continue
        if judged is not None and not judged():
            return None
        ev = case.facts(d, cwd, git_env, transcript_path) if case.facts else Evidence()
        if case.passes and case.passes(ev):
            return None
        text = case.denial if isinstance(case.denial, str) else case.denial(d, ev)
        if not case.unread:
            return text
        consent, rules = _consent_for(mode, tool, [list(spelled) or ["git", sub, *rest]])
        if consent == "runtime":
            return None
        if consent == "ask":
            return Ask("Run `git %s` (%s)? The floor cannot read what this loses, and your permission rules approve "
                       "it without a prompt (`%s`), so this guard asks you to confirm."
                       % (sub, d.action, "`, `".join(rules)))
        return text + " If the owner asked for this, %s: report the call to your dispatcher." % (
            _NO_CHECK % _mode_name(mode))
    return None


# --- Peer losses at commit: stage records, stale blobs, amends (moved from _peer_loss.py) ---------------------
REVERT_SCAN_CAP = 500
REVERT_HISTORY = 30
TRAILER_RE = re.compile(r"claude\.ai/code/session_\w+")


@dataclass(frozen=True)
class Loss:
    kind: str
    paths: tuple = ()
    head: str | None = None
    base: str | None = None
    record: str | None = None
    trailer: str | None = None


def stage_record_loss(cwd, git_env):
    """A private index `tools/index_commit.py stage` built over a HEAD that has since moved, or whose record
    cannot be read: committing it would undo every commit since its base."""
    index = (git_env or {}).get("GIT_INDEX_FILE")
    if not index:
        return None
    record = stage_record_path(index)
    if not record.is_file():
        return None
    base = stage_record_base(record)
    head = run_git(["rev-parse", "HEAD"], cwd, git_env)
    head = head.strip() if head is not None else None
    if base and head == base:
        return None
    return Loss("stage_record", head=head, base=base, record=record.name)


def message_trailer(message_path):
    try:
        match = TRAILER_RE.search(Path(message_path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return match.group(0) if match else None


def session_trailer(session_id):
    if not session_id:
        return None
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    from _logins import core_logins
    for login in core_logins():
        for path in (Path(login) / "sessions").glob("*.json"):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict) and doc.get("sessionId") == session_id and doc.get("bridgeSessionId"):
                return "claude.ai/code/" + doc["bridgeSessionId"]
    return None


def lane_commits(root, git_env):
    dirs = (run_git(["rev-parse", "--git-dir", "--git-common-dir"], root, git_env) or "").splitlines()
    if len(dirs) < 2 or os.path.realpath(os.path.join(root, dirs[0])) == os.path.realpath(os.path.join(root, dirs[1])):
        return set()
    for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master"):
        base = run_git(["merge-base", "HEAD", ref], root, git_env)
        if base and base.strip():
            return set((run_git(["rev-list", base.strip() + "..HEAD"], root, git_env) or "").split())
    return set()


def amend_loss(rest, cwd, git_env=None, session_id=None):
    if not parse_commit_args(rest)[1]:
        return None
    root = (run_git(["rev-parse", "--show-toplevel"], cwd, git_env) or cwd).strip()
    head = (run_git(["rev-parse", "HEAD"], root, git_env) or "").strip()
    if head and head in lane_commits(root, git_env):
        return None
    trailer = session_trailer(session_id)
    body = run_git(["log", "-1", "--format=%B", "HEAD"], root, git_env) if head else None
    if trailer and body is not None and trailer in body:
        return None
    return Loss("amend", head=head if body is not None else None, trailer=trailer)


def _replaced_blobs(root, git_env, own_trailer):
    revs = (run_git(["rev-list", "-n", str(REVERT_HISTORY), "HEAD"], root, git_env) or "").split()
    own = lane_commits(root, git_env)
    if own_trailer and revs:
        own |= set((run_git(["log", "--format=%H", "-F", "--grep=" + own_trailer, "-n",
                             str(REVERT_HISTORY), "HEAD"], root, git_env) or "").split())
    peers = [r for r in revs if r not in own]
    out = run_git(["show", "--raw", "-z", "--no-abbrev", "--no-renames", "--format="] + peers,
                  root, git_env) if peers else ""
    found = {}
    for path, fields in _raw_entries((out or "").replace("\n", "")):
        if len(fields) >= 5 and fields[4] == "M":
            found.setdefault(path, set()).add(fields[2])
    return found


def _raw_entries(out):
    tokens = (out or "").split("\0")
    for meta, path in zip(tokens[::2], tokens[1::2]):
        if meta.startswith(":") and path:
            yield path, meta.split()


def _tree_blobs(ref, paths, root, git_env):
    out = run_git(["ls-tree", "-z", ref, "--"] + paths, root, git_env)
    if out is None:
        return None
    entries = (entry.partition("\t") for entry in out.split("\0"))
    return {path: meta.split()[-1] for meta, _, path in entries if path}


def stale_loss(rest, cwd, git_env=None, session_id=None, own_trailer=None):
    """Staged paths whose blob would set a peer's newer commit back: a staged blob equal to HEAD's worktree copy
    from an older index, a blob a peer commit replaced, or a file a peer deleted re-added."""
    include_dirty, _amend, pathspec = parse_commit_args(rest)
    has_spec = bool(pathspec) or _pathspec_file(rest) is not None
    if include_dirty or (has_spec and not ({"-i", "--include"} & set(rest))):
        return None
    root = run_git(["rev-parse", "--show-toplevel"], cwd, git_env)
    if root is None:
        return None
    root = root.strip()
    reverting = run_git(["rev-parse", "-q", "--verify", "REVERT_HEAD"], root, git_env)
    added = run_git(["diff", "--cached", "--name-only", "--diff-filter=A", "-z"], root, git_env)
    readded = [p for p in (added or "").split("\0") if p and not os.path.lexists(os.path.join(root, p))
               and run_git(["log", "-1", "--format=%h", "--diff-filter=D", "HEAD", "--", p], root, git_env)]
    out = run_git(["diff", "--cached", "--name-only", "--diff-filter=M", "-z"], root, git_env)
    raw = run_git(["diff", "--cached", "--raw", "-z", "--no-abbrev", "--diff-filter=M"], root, git_env)
    staged = {p: (fields[2], fields[3]) for p, fields in _raw_entries(raw) if len(fields) >= 4}
    mode_only = {p for p, (old, new) in staged.items() if old == new}
    paths = [p for p in (out or "").split("\0") if p and p not in mode_only][:REVERT_SCAN_CAP]
    stale = []
    if paths:
        head = _tree_blobs("HEAD", paths, root, git_env)
        work = run_git(["hash-object", "--"] + paths, root, git_env)
        if head is not None and work is not None:
            stale = [p for p, blob in zip(paths, work.split()) if head.get(p) == blob]
            replaced = _replaced_blobs(root, git_env, own_trailer or session_trailer(session_id))
            merging = run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], root, git_env)
            theirs = (_tree_blobs("MERGE_HEAD", paths, root, git_env) or {}) if merging else {}
            stale += [p for p in paths if p not in stale and p in staged and staged[p][1] in replaced.get(p, ())
                      and staged[p][1] != theirs.get(p)]
    found = stale + readded
    if reverting and found:
        changed = run_git(["diff-tree", "--no-commit-id", "--name-only", "-r", "-m", "-z", "REVERT_HEAD"],
                          root, git_env)
        reverted = set((changed or "").split("\0"))
        found = [p for p in found if p not in reverted]
    return Loss("stale", paths=tuple(found)) if found else None


def base_verdict(cwd, git_env):
    loss = stage_record_loss(cwd, git_env)
    if loss is None:
        return None
    reason = ("HEAD is %s but the index was read from base %s" % (loss.head[:9], loss.base[:9])
              if loss.base and loss.head is not None else "its stage record %s cannot be read" % loss.record)
    return ("BLOCKED commit (CLAUDE.core.md §Core Principles: preserve peer work) — %s, so publishing this "
            "private index would undo every commit since its base. Rerun `python3 "
            ".claude/tools/index_commit.py stage` (index_commit) with the same paths, then commit the "
            "new index." % reason)


def revert_verdict(rest, cwd, git_env, session_id=None, own_trailer=None):
    loss = stale_loss(rest, cwd, git_env, session_id, own_trailer)
    return _revert_message(loss.paths) if loss else None


def amend_verdict(rest, cwd, git_env=None, session_id=None):
    loss = amend_loss(rest, cwd, git_env, session_id)
    if loss is None:
        return None
    if loss.head is None:
        why = "HEAD cannot be read"
    elif not loss.trailer:
        why = "this session's commit trailer cannot be resolved, so HEAD %s has no known author" % loss.head[:9]
    else:
        why = "HEAD %s carries no `%s` trailer, so another author made it" % (loss.head[:9], loss.trailer)
    return ("BLOCKED git commit --amend (CLAUDE.core.md §Core Principles: preserve peer work) — %s, and the amend "
            "would rewrite it. Commit the change as a new commit." % why)


# Each commit-time check: (check(rest, cwd, git_env, session_id, own_trailer) -> denial or None, re-run by the
# commit-msg hook). The amend check reads HEAD and its trailer, which nothing between the tool call and the hook
# moves, so the hook skips it; the other two read the index git is writing.
COMMIT_CHECKS = (
    (lambda rest, cwd, git_env, session_id, own_trailer: base_verdict(cwd, git_env), True),
    (lambda rest, cwd, git_env, session_id, own_trailer: amend_verdict(rest, cwd, git_env, session_id), False),
    (revert_verdict, True),
)


def commit_verdict(rest, cwd, git_env, session_id=None, own_trailer=None, hooked=False):
    """The first commit-time loss of `git commit <rest>`, or None; `hooked` runs only the checks the hook re-runs."""
    for check, rechecked in COMMIT_CHECKS:
        message = None if hooked and not rechecked else check(rest, cwd, git_env, session_id, own_trailer)
        if message:
            return message
    return None


def _revert_message(stale):
    if not stale:
        return None
    shown = "\n  ".join(stale[:10]) + ("\n  ... %d more" % (len(stale) - 10) if len(stale) > 10 else "")
    return ("BLOCKED commit (CLAUDE.core.md §Core Principles: preserve peer work) — it would revert a peer's commit "
            "to %d file(s):\n  %s\n"
            "The index was built from an older HEAD. Rebuild it from the current HEAD, or commit "
            "your files with a pathspec (`git commit -F <msg> -- <paths>`)." % (len(stale), shown))


def commit_msg_check(message_path, environ=None, cwd=None):
    """Deny text for the commit git is about to write, or None: the `COMMIT_CHECKS` marked for it re-run inside
    git's commit-msg hook (`.claude/githooks/commit-msg`), because the PreToolUse check ran before the commit
    hooks and a peer's commit can land in between. A pathspec (`next-index-*`) or `-a` (`index.lock`) commit takes
    the working tree, and a merge has its own guard, so those pass. The message's own Claude-Session trailer is
    the session whose commits it may revert."""
    environ = os.environ if environ is None else environ
    cwd = cwd or os.getcwd()
    index = environ.get("GIT_INDEX_FILE") or ""
    name = os.path.basename(index)
    if name.startswith("next-index") or name == "index.lock":
        return None
    git_env = {k: v for k, v in environ.items() if k.startswith("GIT_")}
    if index:
        git_env["GIT_INDEX_FILE"] = os.path.abspath(os.path.join(cwd, index))
    if merge_in_progress(cwd, git_env):
        return None
    return commit_verdict([], cwd, git_env, own_trailer=message_trailer(message_path), hooked=True)


def merge_in_progress(cwd, git_env):
    """True when the repository has a `MERGE_HEAD`: the commit that closes the merge, which the commit-msg entry
    does not re-check."""
    git_dir = run_git(["rev-parse", "--git-dir"], cwd, git_env)
    return bool(git_dir) and os.path.exists(os.path.join(cwd, git_dir.strip(), "MERGE_HEAD"))


def _skips_hooks(rest):
    """True when a commit-like call's own flags skip git's commit-msg hook (`-n` in any bundle, `--no-verify` by any
    prefix)."""
    return "n" in commit_options(rest).flags


def _unhooked_publish(args, cwd, git_env, call=None):
    """Why git's commit-msg hook cannot re-check what this publication commits with every check the chain ran, or
    None when it can (D-IW, owner 2026-11-23: an index write may precede a commit only where the hook re-checks).
    The hook re-runs them (`pre_bash_dispatch.commit_time`) only for a plain `git commit` it runs in a repository
    whose commit-time entry is this harness's own, by the configuration git reads when the commit runs: with `call`,
    a change to it earlier in the same call withholds the waiver (`_hook_config_change`)."""
    if args[0] != "commit":
        return "git runs the commit-msg hook for `git commit`, not for `git %s`" % args[0]
    if _skips_hooks(args[1:]):
        return "the commit skips the hooks"
    if parse_commit_args(args[1:])[1]:
        return "an amend: the amend check read HEAD before this command moved it"
    if merge_in_progress(cwd, git_env):
        return "the commit closes a merge, which the hook passes"
    hooks = _harness_hooks(cwd, git_env)
    if hooks is None:
        return ("git reads a configuration the guard does not hold (a GIT_CONFIG_* value, HOME or XDG_CONFIG_HOME the "
                "shell does not hold)")
    changed = _hook_config_change(call, cwd, git_env) if call is not None else None
    if changed:
        return changed + ", so the hooks path git runs is not the one the guard read"
    top = run_git(["rev-parse", "--show-toplevel"], cwd, git_env)
    if not hooks or not top:
        return "the hooks path git runs is not .claude/githooks"
    if not _same_commit_time_entry(Path(top.strip()) / ".claude"):
        return ("the repository's commit-time entry is not this checkout's: its githooks/commit-msg, "
                "hooks/pre_bash_dispatch.py or commit judges differ, as in an older lane")
    return None


# --- The configuration git reads for the hooks path, changed earlier in the same call (round 3 F3) -----------------
# The hook-recheck waiver rests on git running this harness's commit-time entry, which `_harness_hooks` reads from
# the configuration when the hook runs. A command that may run before the commit and change that configuration makes
# the read stale: a config write on this repository or a scope it reads, a write to a file git reads it from, an
# environment change that moves those files, or code the walk does not read.
_HOOK_CONFIG_SECTIONS = ("core", "include", "includeif")


def _hook_key(name, section_only=False):
    """True when the config key (or section) `name` may decide the hooks path git runs: `core.hooksPath` and every
    include, by git's case rule for section and key names. An unread name may be any."""
    if name is None or name == _UNPROVABLE:
        return True
    section, _, rest = name.partition(".")
    section = section.lower()
    if section_only or section in ("include", "includeif"):
        return section in _HOOK_CONFIG_SECTIONS
    return section == "core" and rest.rpartition(".")[2].lower() == "hookspath"


def _config_files(target, git_env):
    """The normalized files git reads configuration from for a command in `target` with `git_env`: the repository's
    and the worktree's, the global ones, and every file `--show-origin` names (includes and the system file)."""
    env = dict(os.environ, **{k: v for k, v in (git_env or {}).items() if v is not None})
    files = []
    for name in ("config", "config.worktree"):
        out = run_git(["rev-parse", "--git-path", name], target, git_env)
        if out and out.strip():
            files.append(resolve_path(target, out.strip()))
    if env.get("GIT_CONFIG_GLOBAL"):
        files.append(env["GIT_CONFIG_GLOBAL"])
    elif env.get("HOME"):
        files.append(os.path.join(env["HOME"], ".gitconfig"))
    xdg = env.get("XDG_CONFIG_HOME") or (os.path.join(env["HOME"], ".config") if env.get("HOME") else None)
    if xdg:
        files.append(os.path.join(xdg, "git", "config"))
    listed = run_git(["config", "--list", "--show-origin", "--includes"], target, git_env) or ""
    for line in listed.splitlines():
        origin = line.split("\t", 1)[0]
        if origin.startswith("file:"):
            files.append(resolve_path(target, origin[len("file:"):]))
    return [os.path.normcase(os.path.abspath(path)) for path in files]


def _config_write(git, target, git_env, files):
    """True when the git invocation `git` may change a setting that decides the hooks path git runs for `target`:
    a `git config` write of such a key on that repository, on a scope every repository reads, or to a file in
    `files`. The words fix the key, the scope and the mode where they hold them; an unread word may be any."""
    if git.sub != "config":
        return False
    rest = [_UNPROVABLE if word is None else word for word in _read_rest(git)]
    sub, writes, operands, flags, scope_file = git_config_form(rest, _UNPROVABLE)
    if not writes:
        return False
    if scope_file is not None:
        if scope_file != _UNPROVABLE and git.cwd is not None and os.path.normcase(
                os.path.abspath(resolve_path(git.cwd, scope_file))) not in files:
            return False
    elif not flags & {"global", "system"} and _same_repo(git.cwd, git.git_env or {}, target, git_env) is False:
        return False
    if sub in ("edit",) or flags & {"e", "edit"}:
        return True
    if sub == "rename-section" or "rename-section" in flags:
        # A rename moves the old section's keys into the new one: either name may be one git reads for the hooks
        # path (renaming into `include` or `includeIf.*` creates an include git reads).
        names = operands[:2] if len(operands) >= 2 else [None]
        return any(_hook_key(name, section_only=True) for name in names)
    sections = sub == "remove-section" or "remove-section" in flags
    return _hook_key(operands[0] if operands else None, section_only=sections)


def _hook_config_change(call, target, git_env):
    """What may change, before `call` in the same call, the configuration git reads for `target`'s hooks path, as a
    deny names it, or None: an earlier config write, a write to a file git reads it from (code the walk does not
    read included), or an environment value that moves those files. The environment is the one git runs with
    (`git_env`, the invocation's one environment, whose shell part is `call.config_env`): an inline prefix counts, a
    name the shell never exports does not."""
    if call.report is None:
        return None
    files, env = None, git_env
    for act, own in call.report.before(call):
        if own or act.call is None or act.call.sub != "config":
            continue
        if files is None:
            files = _config_files(target, env)
        if _config_write(act.call, target, git_env, files):
            return "`git config` runs earlier in this command"
    if call.report.changes(call) and call.report.writes(
            call, files if files is not None else _config_files(target, env)):
        return "an earlier command of this call may write a file git reads its configuration from"
    shell = call.config_env  # git's own `-c` is read by the hooks-path query itself
    if shell is None or any(moves_configuration(name) for name in changed_environment(shell, call.assignments)):
        return ("this call changes the environment git finds its configuration by (a GIT_CONFIG_* value, HOME or "
                "XDG_CONFIG_HOME)")
    return None


# The files that decide what git's commit-msg hook re-runs: the hook and the dispatcher holding `COMMIT_JUDGES`.
_COMMIT_TIME_FILES = ("githooks/commit-msg", "hooks/pre_bash_dispatch.py")


def _same_commit_time_entry(theirs):
    """True when the `.claude` folder `theirs` runs this checkout's commit-time entry: it is ours, or its commit-msg
    hook and dispatcher match ours byte for byte and it holds the same commit judges. A hook that differs may re-run
    fewer checks than the chain ran."""
    ours = Path(_HOOKS_DIR).parent
    try:
        if os.path.samefile(ours, theirs):
            return True
    except OSError:
        return False
    import pre_bash_dispatch
    try:
        for rel in _COMMIT_TIME_FILES:
            if (theirs / rel).read_bytes() != (ours / rel).read_bytes():
                return False
    except OSError:
        return False
    return all((theirs / "hooks" / (name + ".py")).is_file() == (ours / "hooks" / (name + ".py")).is_file()
               for name, _argv in pre_bash_dispatch.COMMIT_JUDGES)


def _unproved_publish(args):
    """True when an opaque call (cwd=None) would write the index, publish a commit or push."""
    return bool(args) and (args[0] == "push" or publishes_index(args[0], args[1:]) or writes_index(args))


_INIT_VALUE_FLAGS = ("-b", "--initial-branch", "--template", "--separate-git-dir", "--object-format", "--ref-format")


def _read_rest(call):
    """Each word of `call.rest` as the one word bash passes, None where it is not one (all None when unread)."""
    return call.read_rest if call.read_rest is not None else [None] * len(call.rest)


def _init_target(rest, target, git_env):
    """(the path `git init <rest>` makes a repository at, its normalized key, True when no repository has its top
    there yet), or None when its directory operand is not one word the walk reads."""
    named, takes_value = [], False
    for a in rest:
        if takes_value:
            takes_value = False
        elif a in _INIT_VALUE_FLAGS:
            takes_value = True
        elif not a.startswith("-"):
            named.append(a)
    if named and named[0] == _UNPROVABLE:
        return None
    made = resolve_path(target, named[0]) if named else target
    top = run_git(["rev-parse", "--show-toplevel"], made, git_env)
    made_key = os.path.normcase(os.path.abspath(made))
    return made, made_key, top is None or os.path.normcase(os.path.abspath(top.strip())) != made_key


# v1's repair prefix for the scope check (rules/harness_tooling.md): only for repairing the guard or its runner.
SCOPE_BYPASS = "HARNESS_ALLOW_UNSTAMPED_HARNESS"


def _names_outside(word, cwd, root):
    """True when a piece of `word`'s text, split as v1 split it, resolves outside the repository `root`."""
    top = os.path.normcase(os.path.abspath(root))
    for piece in word.split():
        piece = piece.strip("$()`'\"")
        if piece and not piece.startswith("-"):
            path = os.path.normcase(os.path.abspath(resolve_cd(cwd, piece)))
            if path != top and not path.startswith(top.rstrip(os.sep) + os.sep):
                return True
    return False


def _paired(rest, raw_rest):
    """Each argument's reading with its source spelling, in order (the reading twice when no source list came)."""
    if not raw_rest or len(raw_rest) != len(rest):
        return [(word, word) for word in rest]
    return list(zip(rest, raw_rest))


def _source_words(rest, raw_rest):
    """Each argument's source spelling where its reading is opaque (`_UNPROVABLE`), else its reading: the role comes
    from the resolved view, and only an unread word keeps the text the shell still has to expand (F1)."""
    return [raw if reading == _UNPROVABLE else reading for reading, raw in _paired(rest, raw_rest)]


_PATHSPEC_FILE_FLAG = "--pathspec-from-file"


def _unread_pathspec_file(rest, raw_rest):
    """The source spelling of a `--pathspec-from-file` operand the walk cannot read, or None. An attached
    `--pathspec-from-file=$F` loses the flag with its unread word, so the selection would read the index instead of
    the file git will read; the source spelling is what the deny names and what tells the reader the next step
    (F23)."""
    pairs = _paired(rest, raw_rest)
    for index, (reading, raw) in enumerate(pairs):
        if reading != _UNPROVABLE:
            continue
        if raw.startswith(_PATHSPEC_FILE_FLAG + "="):
            return raw
        if index and pairs[index - 1][1] == _PATHSPEC_FILE_FLAG:
            return raw
    return None


def scope_verdict(sub, rest, cwd, git_env=None, inline_env=None, refs_pending=(), raw_rest=None):
    """The deny for a commit-like call whose published paths git cannot list, or None: no loss check can judge
    content it cannot name, so an unverifiable scope fails closed (v1 `git_guardrails.harness_verdict`'s denies). A
    bare merge, cherry-pick or revert of a ref an earlier step of the same command creates passes: that ref does not
    exist yet when the hook reads the command, and its content was judged where it was committed. A pathspec the
    shell still has to expand passes, as in v1, unless its text names a path outside the repository (v1 26a: v1 listed
    the word-split text and git refused that path)."""
    if bypass_declared(inline_env, SCOPE_BYPASS):
        return None
    unread_spec = _unread_pathspec_file(rest, raw_rest) if sub == "commit" else None
    if unread_spec:
        return ("BLOCKED harness `git commit` — `%s` is expanded by the shell after the hook reads the command, so "
                "the pathspec file's content cannot be listed. Write the file's path literally." % unread_spec)
    root = run_git(["rev-parse", "--show-toplevel"], cwd, git_env)
    sourced = _source_words(rest, raw_rest)
    if sub == "commit" and root is not None:
        outside = next((word for word in parse_commit_args(sourced)[2]
                        if ("$" in word or "`" in word) and _names_outside(word, cwd, root.strip())), None)
        if outside:
            return ("BLOCKED harness commit — the pathspec `%s` is expanded by the shell after the hook reads it, "
                    "and its text names a path outside the repository; cannot verify commit scope." % outside
                    + unexpanded_hint(outside))
    if root is None:
        if cwd and "$" not in cwd and not os.path.isdir(cwd):
            # `cd <dir>` into a worktree an earlier step of this command creates: only a commit that publishes the
            # index is denied, since a bare merge, cherry-pick or revert re-commits content judged where it was made.
            if not publishes_index(sub, rest):
                return None
            return ("BLOCKED harness commit — the directory `%s` does not exist yet when the hook reads the "
                    "command, so the commit scope cannot be verified; run the step that creates it in its own "
                    "call, then commit." % cwd)
        return ("BLOCKED harness commit — `git rev-parse --show-toplevel` failed; cannot "
                "verify commit scope." + unexpanded_hint(cwd))
    paths, failed_cmd = publication(sub, rest, cwd, git_env).selection
    if (paths is None and not publishes_index(sub, rest) and ref_names_created(refs_pending, sub, rest)
            and not ref_resolves(sub, rest, cwd, git_env)):
        return None
    if paths is None:
        # A ref or path the shell expands after the hook reads the command (a loop variable) names nothing yet.
        unexpanded = next((raw for reading, raw in _paired(rest, raw_rest)
                           if reading == _UNPROVABLE and "$" in raw and reading in failed_cmd), None)
        if unexpanded:
            return ("BLOCKED harness `git %s` — `%s` is expanded by the shell after the hook reads the command, so "
                    "the paths it publishes cannot be listed. Write it literally%s."
                    % (sub, unexpanded, "" if sub == "commit" else ", one `git %s` call per ref" % sub))
        return ("BLOCKED harness commit — `git %s` failed; cannot verify commit scope." % failed_cmd
                + unexpanded_hint(failed_cmd))
    return None


# --- The harness push close (v1 `git_guardrails.harness_push_verdict`, a floor guard) -----------------------------
# One refspec git pushes, resolved once: the remote, the source as the command spells it (diagnostics only), the
# destination branch, the commit git sends (None where git cannot resolve the source) and the local ref keys that
# commit is read from (`_resolve_source`). The upstream the close reads is `refs/remotes/<remote>/<target>`.
PushRef = namedtuple("PushRef", "remote source target commit refs", defaults=(None, frozenset({"*"})))


def _push_plan(rest, root, git_env, push_range):
    """(records, wide) for `git push <rest>`: one `PushRef` per refspec git pushes, resolved as git resolves them
    (`--repo`, the first operand, the configured `remote.<r>.push`, then `push.default`) down to the commit it sends
    and the local refs it reads that commit from, and `wide` holding `*` when the push names every ref (`--all`,
    `--mirror`, a matching `:`) and the bound `tags/` for `--tags`. None for a push that runs no transfer (a dry run,
    a delete),
    and `([], wide)` for one `push.default=nothing` leaves with no refspec. The one push parse: the outgoing range,
    the close it is read against, the same-call ref check and the acted-ref reader all read these records."""
    parsed = _git_opts("push", rest)
    # A long name counts only spelled in full: a prefix read as a dry run or a delete would skip the close.
    if parsed.flags & {"n", "d"} or parsed.exact & {"dry-run", "delete"}:
        return None
    operands, remote = list(parsed.operands), (parsed.values.get("repo") or [None])[-1]
    branch = (run_git(["branch", "--show-current"], root, git_env) or "").strip()

    def config(key):
        return (run_git(["config", "--get", key], root, git_env) or "").strip()
    if remote is None:
        remote = operands.pop(0) if operands else push_range.push_destination(root, git_env)[0]
    specs, args, wide = [], iter(operands), set()
    for arg in args:
        if arg == "tag":
            name = next(args, None)
            if name is None:
                raise RuntimeError("missing push tag")
            specs.append("refs/tags/" + name)
        else:
            specs.append(arg)
    if "--all" in rest or "--mirror" in rest:
        wide.add("*")
        namespace = "refs" if "--mirror" in rest else "refs/heads"
        specs += (run_git(["for-each-ref", "--format=%(refname)", namespace], root, git_env) or "").splitlines()
    if "--tags" in rest:
        wide.add("tags/")
        specs += (run_git(["for-each-ref", "--format=%(refname)", "refs/tags"], root, git_env) or "").splitlines()
    if not specs:
        specs = (run_git(["config", "--get-all", "remote." + remote + ".push"], root, git_env) or "").splitlines()
    if not specs:
        mode = config("push.default") or "simple"
        if mode == "matching":
            specs = [":"]
        elif mode == "nothing":
            return [], wide
        else:
            target = config("branch." + branch + ".merge") if mode in ("simple", "upstream") else ""
            specs = ["HEAD:" + (target or "refs/heads/" + branch)]
    records = []
    for spec in specs:
        if spec.lstrip("+") == ":":
            wide.add("*")
            heads = (run_git(["for-each-ref", "--format=%(refname)", "refs/heads"], root, git_env) or "").splitlines()
            records += [PushRef(remote, ref, ref.removeprefix("refs/heads/"), *_resolve_source(ref, root, git_env))
                        for ref in heads if run_git(["rev-parse", "--verify", "refs/remotes/" + remote + "/"
                                                     + ref.removeprefix("refs/heads/")], root, git_env)]
            continue
        source, _, target = spec.lstrip("+").partition(":")
        if not source:
            continue
        target = (target or source).removeprefix("refs/heads/")
        if target == "HEAD":
            target = branch
        records.append(PushRef(remote, source, target, *_resolve_source(source, root, git_env)))
    return records, wide


def _planned_push(rest, root, git_env):
    """(`_push_plan`'s result, None) for `git push <rest>`, or (None, the error) when the resolution cannot read it:
    each push is resolved once, and every reader takes this pair."""
    import _push_range as push_range
    try:
        return _push_plan(rest, root, git_env, push_range), None
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        return None, exc


def _push_ranges(planned, root, git_env, push_range, records=None):
    """Local evidence for each published source of a resolved push (`_planned_push`); no network calls in the hook.
    A `records` list receives each range's `PushRef`, in range order."""
    plan, error = planned
    if error is not None:
        raise error
    ranges = []
    for record in (plan[0] if plan else ()):
        if record.commit is None:
            raise RuntimeError("cannot resolve push source " + record.source)
        ref = "refs/remotes/" + record.remote + "/" + record.target
        base = push_range.close_base(root, push_ref=ref, head=record.commit, git_env=git_env, remote=record.remote)
        ranges.append((base, record.commit))
        if records is not None:
            records.append(record)
    return ranges


def _adaptation_str(key):
    """The project's `adaptation.json` string `key`; empty when it is absent or not a string (no declaration)."""
    value = project_data(key)
    return value if isinstance(value, str) else ""


def harness_push_verdict(rest, cwd, inline_env=None, git_env=None, moved=None, planned=None):
    """The deny for `git push <rest>`, or None. Where the project declares no `adaptation.json` `main_check`, each
    outgoing harness ref must be the commit a green close proved, with its base and paths; a commit landed after the
    close stays local, and the push names the proven commit. A push to a branch under `land_prefix` passes: the land
    runner integrates it and the close is not its job. Where `main_check` is declared the default branch is proved
    after the push, so no close is required; a push source the guard cannot resolve is still denied.
    `moved` is `_same_call_refs_moved`: the refs an earlier command of the same call may move. Where one of them is
    a ref this push reads its commit from or the upstream ref its range reads, the close's facts are the ones the
    hook read and not the ones git acts on, so the push takes the path it takes with no stored close. `planned` is
    the push's one resolution (`_planned_push`), resolved here when the caller holds none.
    `approving_gates.py` still approves only a push of a stored green close's commit."""
    if bypass_declared(inline_env, SCOPE_BYPASS):
        return None
    land, declared = _adaptation_str("land_prefix"), bool(_adaptation_str("main_check"))
    if land:
        next_step = ("BLOCKED harness push (rules/harness_tooling.md) — %%s; this project has a land runner: "
                     "`git push --recurse-submodules=check origin HEAD:%s<session id's first 8 chars>`; the runner "
                     "lands the branch." % land)
    else:
        next_step = ("BLOCKED harness push (rules/harness_tooling.md) — %s; run `python3 "
                     ".claude/scripts/harness_tests.py --close` in the background, then push the commit it proves.")
    try:
        import _push_range as push_range
    except Exception:  # noqa: BLE001 - without the range reader no push is proved
        return next_step % "push-range machinery unavailable"
    root = run_git(["rev-parse", "--show-toplevel"], cwd, git_env)
    if not root:
        return next_step % "cannot resolve the push checkout"
    root = root.strip()
    records = []
    try:
        ranges = _push_ranges(planned if planned is not None else _planned_push(rest, root, git_env), root, git_env,
                              push_range, records)
        outgoing = [(base, rev, push_range.close_paths(root, base, rev, record.remote, git_env))
                    for (base, rev), record in zip(ranges, records)]
    except RuntimeError as exc:
        source = str(exc).removeprefix("cannot resolve push source ")
        if source != str(exc):
            return ("BLOCKED harness push (rules/harness_tooling.md) — cannot resolve push source `%s`; the guard "
                    "resolves it before the call runs, so neither a shell variable nor a commit a fetch in the same "
                    "call brings is known to it: push a literal hash or ref the repository already holds, in its own "
                    "call." % source)
        return next_step % "cannot resolve the outgoing harness range"
    except (OSError, ValueError, subprocess.CalledProcessError):
        return next_step % "cannot resolve the outgoing harness range"
    if declared:
        return None
    harness = [(base, rev, paths, record) for (base, rev, paths), record in zip(outgoing, records)
               if paths and not (land and record.target.removeprefix("refs/heads/").startswith(land))]
    if not harness:
        return None
    close = push_range.green_close(root)
    proven = close.get("head") if close else None
    moved = frozenset(moved or ())
    for base, rev, paths, record in harness:
        remote, target = record.remote, record.target
        if moved and _ref_overlap(moved, _record_reads(record)) is not None:
            close, proven = None, None  # the refs the close proved are not the ones this push acts on
        if proven and rev != proven:
            return ("BLOCKED harness push (rules/harness_tooling.md) — the green close proved %s, not the pushed "
                    "%s; push the proven commit: `git push %s %s:%s`, or check that ref out and run `python3 "
                    ".claude/scripts/harness_tests.py --close` in the background there."
                    % (proven[:12], rev[:12], remote, proven, target))
        if not push_range.close_covers(close, base, rev, paths, root, remote, git_env):
            return next_step % ("no green close result covers %s, its outgoing base and paths" % rev[:12])
    return None


def _names_git(command, cwd=None):
    """True when a word of `command`, or of a body it runs, is git as the shell runs it (`_shell_lex.base`: any case,
    `.exe`, a path, quotes and escapes removed) once the walk reads it (`G=git; $G status` runs git). The cheap gate
    before the git parse: `GIT`, `g\\it` and `g"i"t` run git too; a word the walk cannot read keeps its spelling,
    as today (F20)."""
    return any(base(word) == "git" for segments, _depth, values in _views(command, cwd)
               for segment in segments for word in _readings(segment, values))


def _probe_repository(target):
    """True when the repository holding `target` sits strictly under the OS temp dir and is neither this project nor
    a worktree registered to it: the throwaway class `_is_regenerable_or_scratch` already lets go (D-TT). No
    repository found, or one outside the temp dir, reads False, so the floor judges it."""
    top = nearest_checkout(target)
    if top is None:
        return False
    try:
        repo, temp = _norm(top), _norm(tempfile.gettempdir())
    except OSError:
        return False
    return _strictly_under(repo, temp) and not any(
        repo == held or _strictly_under(held, repo) or _strictly_under(repo, held)
        for held in [_norm(_project_root())] + _registered_worktrees())


def git_verdict(command, cwd, transcript_path=None, session_id=None, mode=None, tool="Bash"):
    """The first git loss in `command`, or None; an `Ask` when only the owner's prompt is missing and no call in the
    command denies. A call inside a shell launcher body (`bash -c`, `eval`, ...) borrows no worktree ownership; its
    resolved repository facts still count."""
    if not _names_git(command, cwd):
        return None
    session_start = cwd or _project_root()

    def judges_discards(target):
        """True when the floor's discard checks apply to `target`: everything but a throwaway probe repository
        (`_probe_repository`). A repository outside this checkout elsewhere on disk holds another session's work."""
        return in_checkout(target, session_start) or not _probe_repository(target)

    cwd = cwd or "."
    born = set()  # repos this same command creates with `git init`
    initialized = set()  # existing repos outside this project the command runs `git init` on
    project_root = _project_root()
    ref_makers = {}  # repo -> ref names an earlier invocation of this command creates there
    asking = None  # the first `Ask` of a call; a later call's deny outranks it
    for call in git_invocations(command, cwd):
        args = [call.sub] + call.rest
        target, git_env = call.cwd, call.git_env
        launched = call.body_path is None or len(call.body_path) > 0
        owner_transcript = None if launched else transcript_path
        if target is None:
            message = verdict(args, None, git_env, None, mode, tool, call.spelled)
            if isinstance(message, Ask):
                asking, message = asking or message, None
            if not message and _unproved_publish(args) and not _keeps_local_changes(call.sub, call.rest):
                cause, step = UNPROVED_TARGET[call.opaque or "wrapper"]
                message = (_UNPROVED_PREFIX + cause + step) % {"sub": call.sub}
            if message:
                return message
            continue

        # Each argument word as the one word bash passes; one that is not reads as unprovable, never as its text.
        read = [args[0]] + [_UNPROVABLE if word is None else word for word in _read_rest(call)]
        key = os.path.normcase(os.path.abspath(target))
        if args[0] == "init":
            init = _init_target(read[1:], target, git_env)
            if init is not None and init[2]:
                born.add(init[1])
            elif init is not None and not in_project(init[0], project_root, git_env):
                initialized.add(init[1])
            continue
        # One resolved view for every verdict, never the raw text for some subcommands and readings for others (F1).
        message = verdict(read, target, git_env, owner_transcript, mode, tool, call.spelled,
                          judged=lambda: judges_discards(target))
        if isinstance(message, Ask):
            asking, message = asking or message, None
        if not message and args[0] == "push" and key not in born:
            # A repository this same command's `git init` creates holds only this command's commits: no harness
            # checkout exists yet for the close to prove, and its path is not on disk for the close to read.
            # The push source role comes from the resolved view; an unread source keeps the text it will expand to.
            planned = _planned_push(_source_words(args[1:], call.raw_rest), target, git_env)
            effects = _ref_effects(call, target, git_env) if call.report is not None else []
            message = harness_push_verdict(_source_words(args[1:], call.raw_rest), target, call.inline_env, git_env,
                                           _same_call_refs_moved(call, target, git_env, effects), planned)
            if not message:
                # A push reads the refs it sends when the hook runs; no commit-time entry re-checks them (R1's class).
                message = _same_call_ref_write(call, args[0], args[1:], target, git_env, planned, effects)
        if not message and key not in born and key not in initialized and publishes_index(args[0], args[1:]):
            message = _same_call_git_index_write(call, args[0], target, git_env)
        if (not message and (args[0] in ("commit", "merge", "cherry-pick", "revert")
                             or publishes_index(args[0], args[1:])) and key not in born):
            git_env, problem = resolve_index(git_env, target)
            if problem:
                message = "BLOCKED commit (memory gotcha_concurrent_session_hazards #16) — %s." % problem
            elif args[0] == "commit":
                message = commit_verdict(args[1:], target, git_env, session_id)
            if not message and args[0] == "commit":
                message = _same_call_spec_write(call)
            if not message:
                message = scope_verdict(args[0], args[1:], target, git_env, call.inline_env,
                                        ref_makers.get(key, ()), raw_rest=call.raw_rest)
            if not message and publishes_index(args[0], args[1:]):
                message = _same_call_ref_write(call, args[0], args[1:], target, git_env)
            if not message and publishes_index(args[0], args[1:]):
                message = _same_call_index_write(call, args[0], target, git_env)
            if not message and args[0] == "commit":
                message = _same_call_hook_write(call, args[1:], target, git_env)
        if args[0] in REF_MAKERS:
            ref_makers.setdefault(key, set()).update(refs_created(args[0], args[1:]))
        if message:
            return message
    return asking


# --- Entry points ---------------------------------------------------------------------------------------------------
def _output(decision=None, reason=None, updated=None):
    hso = {"hookEventName": "PreToolUse"}
    if decision:
        hso.update(permissionDecision=decision, permissionDecisionReason=reason)
    if updated is not None:
        hso["updatedInput"] = updated
    return {"hookSpecificOutput": hso}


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


def check(payload):
    """The floor's verdict on one PreToolUse payload: None (allow), a deny, an ask (the owner's prompt, for a delete the
    runtime's own check would skip), or a rewrite of an absent forced delete."""
    tool_input = payload.get("tool_input")
    if payload.get("tool_name") not in ("Bash", "PowerShell") or not isinstance(tool_input, dict) \
            or not isinstance(tool_input.get("command"), str):
        return None
    command, cwd, transcript = tool_input["command"], payload.get("cwd"), payload.get("transcript_path")
    tool, mode = payload["tool_name"], payload.get("permission_mode")
    if tool == "PowerShell":
        command = PowerShellText(command)  # its here-strings are data unless a shell reads them
    verdict_, message = check_bash_command(command, cwd, transcript, mode, tool)
    rewrote, asking = False, None
    if verdict_:
        rewritten = rewrite_absent_forced_deletes(command, cwd) if tool == "Bash" else None
        if rewritten is None or check_bash_command(rewritten, cwd, transcript, mode, tool)[0]:
            if verdict_ == "deny":
                return _output("deny", message)
            asking = message  # a git loss in the same call still denies
        else:
            command, rewrote = rewritten, True
    why = git_verdict(command, cwd, transcript, payload.get("session_id"), mode, tool)
    if why and not isinstance(why, Ask):
        return _output("deny", why)
    asking = asking or why
    if asking and _owner_away(payload.get("session_id")):
        return _output("deny", asking + " " + _AWAY)
    if asking:
        return _output("ask", asking)
    return _output(updated=dict(tool_input, command=str(command))) if rewrote else None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--commit-msg"]:
        try:
            why = commit_msg_check(argv[1] if len(argv) > 1 else "")
        except Exception as exc:  # a floor check: a fault refuses the commit
            print("BLOCKED commit: the commit-msg peer-revert check crashed (%s: %s). Repair "
                  ".claude/hooks/dangerous_shell_guard.py commit_msg_check until .claude/tests/floor/"
                  "test_floor_commit_msg.py passes, then commit again." % (type(exc).__name__, exc), file=sys.stderr)
            return 1
        if why:
            print(why, file=sys.stderr)
            return 1
        return 0
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        payload = None
    out = check(payload) if isinstance(payload, dict) else None
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
