"""
Library (not a hook): the peer-loss refusal at commit time.

    commit_msg_check(message_path, environ, cwd) -> str | None  the peer-loss refusal git's commit-msg hook prints
    session_trailers(environ)               -> list    the `Claude-Session` lines this session's commits may carry
    index_env(environ, cwd)                 -> dict | None  the git env naming the index a commit-msg hook judges
    in_progress(cwd, git_env, *heads)       -> bool    an operation holding one of `heads` is open
    stage_record_path(index) -> Path, stage_record_base(record) -> str|None
                                            the record `tools/index_commit.py stage` writes beside a private
                                            index, and the HEAD it was staged over (None when unreadable)
"""
import json
import os
import re
import sys
from pathlib import Path

_HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
if _HOOKS_DIR not in sys.path:
    sys.path.insert(0, _HOOKS_DIR)

from _git_commit import run_git, run_git_paths  # noqa: E402

STAGE_RECORD_SUFFIX = ".paths.json"


def stage_record_path(index):
    return Path(str(index) + STAGE_RECORD_SUFFIX)


def stage_record_base(record):
    try:
        base = json.loads(Path(record).read_text(encoding="utf-8")).get("base_head")
    except (OSError, ValueError, AttributeError):
        return None
    return base if isinstance(base, str) else None


# --- Peer losses at commit time: git's commit-msg hook (`pre_bash_dispatch.commit_time`) runs these on the index git
# is writing, after any peer commit that landed since the call began.
REVERT_SCAN_CAP = 500
REVERT_HISTORY = 30
SESSION_KEY = "Claude-Session"
_TRAILER = re.compile(r"claude\.ai/code/session_\w+")
_PEER = "BLOCKED commit (CLAUDE.core.md §Core Principles: preserve peer work) — "


def _lane_commits(root, git_env):
    """This linked worktree's commits since it left the remote's default branch: its own, never a peer's."""
    dirs = (run_git(["rev-parse", "--git-dir", "--git-common-dir"], root, git_env) or "").splitlines()
    if len(dirs) < 2 or os.path.realpath(os.path.join(root, dirs[0])) == os.path.realpath(os.path.join(root, dirs[1])):
        return set()
    for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master"):
        base = run_git(["merge-base", "HEAD", ref], root, git_env)
        if base and base.strip():
            return set((run_git(["rev-list", base.strip() + "..HEAD"], root, git_env) or "").split())
    return set()


def _raw_entries(out):
    tokens = (out or "").split("\0")
    for meta, path in zip(tokens[::2], tokens[1::2]):
        if meta.startswith(":") and path:
            yield path, meta.split()


def _tree_blobs(ref, paths, root, git_env):
    out = run_git_paths(["ls-tree", "-z", ref], paths, root, git_env)
    if out is None:
        return None
    entries = (entry.partition("\t") for entry in out.split("\0"))
    return {path: meta.split()[-1] for meta, _, path in entries if path}


def session_trailers(environ):
    """The `Claude-Session` lines this session's commits may carry, the one a new commit gets first: its remote link,
    then its id, which its commits carry until it has a link. A delegate's commits name its dispatcher alone
    (`SIDECAR_PARENT_BRIDGE_ID`, which `tools/job_call.py` hands every delegate)."""
    dispatcher = environ.get("SIDECAR_PARENT_BRIDGE_ID")
    names = [dispatcher] if dispatcher else [environ.get("CLAUDE_CODE_BRIDGE_SESSION_ID"),
                                             environ.get("CLAUDE_CODE_SESSION_ID")]
    lines = []
    for name in filter(None, names):
        if re.fullmatch(r"session_\w+", name):
            lines.append("%s: https://claude.ai/code/%s" % (SESSION_KEY, name))
        elif re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", name):
            lines.append("%s: %s" % (SESSION_KEY, name))
    return lines


def _replaced_blobs(root, git_env, own_trailers):
    revs = (run_git(["rev-list", "-n", str(REVERT_HISTORY), "HEAD"], root, git_env) or "").split()
    own = _lane_commits(root, git_env)
    if own_trailers and revs:
        own |= set((run_git(["log", "--format=%H", "-F", *("--grep=" + line for line in own_trailers),
                             "-n", str(REVERT_HISTORY), "HEAD"], root, git_env) or "").split())
    peers = [r for r in revs if r not in own]
    out = run_git(["show", "--raw", "-z", "--no-abbrev", "--no-renames", "--format="] + peers,
                  root, git_env) if peers else ""
    found = {}
    for path, fields in _raw_entries((out or "").replace("\n", "")):
        if len(fields) >= 5 and fields[4] == "M":
            found.setdefault(path, set()).add(fields[2])
    return found


def stale_paths(cwd, git_env=None, own_trailers=()):
    """Staged paths whose blob would set a peer's newer commit back: a staged blob equal to HEAD's worktree copy from
    an older index, a blob a peer commit replaced, or a file a peer deleted re-added."""
    import _git_objects
    root = run_git(["rev-parse", "--show-toplevel"], cwd, git_env)
    if root is None:
        return []
    root = root.strip()
    added = run_git(["diff", "--cached", "--name-only", "--diff-filter=A", "-z"], root, git_env)
    readded = [p for p in (added or "").split("\0") if p and not os.path.lexists(os.path.join(root, p))
               and run_git(["log", "-1", "--format=%h", "--diff-filter=D", "HEAD", "--", p], root, git_env)]
    raw = run_git(["diff", "--cached", "--raw", "-z", "--no-abbrev", "--diff-filter=M"], root, git_env)
    staged = {p: (fields[2], fields[3]) for p, fields in _raw_entries(raw) if len(fields) >= 4}
    paths = [p for p, (old, new) in staged.items() if old != new][:REVERT_SCAN_CAP]
    stale = []
    head = _tree_blobs("HEAD", paths, root, git_env) if paths else None
    if head is not None:
        try:
            matched = _git_objects.matches_paths(root, {p: head[p] for p in paths if p in head}, env=git_env)
        except OSError:
            matched = None
        if matched is not None:
            stale = [p for p in paths if matched.get(p)]
            replaced = _replaced_blobs(root, git_env, own_trailers)
            merging = run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], root, git_env)
            theirs = (_tree_blobs("MERGE_HEAD", paths, root, git_env) or {}) if merging else {}
            stale += [p for p in paths if p not in stale and staged[p][1] in replaced.get(p, ())
                      and staged[p][1] != theirs.get(p)]
    found = stale + readded
    if found and run_git(["rev-parse", "-q", "--verify", "REVERT_HEAD"], root, git_env):
        changed = run_git(["diff-tree", "--no-commit-id", "--name-only", "-r", "-m", "-z", "REVERT_HEAD"],
                          root, git_env)
        found = [p for p in found if p not in set((changed or "").split("\0"))]
    return found


def stage_record_verdict(cwd, git_env):
    """The refusal for a private index `tools/index_commit.py stage` built over a HEAD that has since moved, or whose
    record cannot be read: committing it would undo every commit since its base."""
    index = (git_env or {}).get("GIT_INDEX_FILE")
    record = stage_record_path(index) if index else None
    if record is None or not record.is_file():
        return None
    base = stage_record_base(record)
    head = (run_git(["rev-parse", "HEAD"], cwd, git_env) or "").strip() or None
    if base and head == base:
        return None
    reason = ("HEAD is %s but the index was read from base %s" % (head[:9], base[:9]) if base and head
              else "its stage record %s cannot be read" % record.name)
    return (_PEER + "%s, so publishing this private index would undo every commit since its base. Rerun `python3 "
            ".claude/tools/index_commit.py stage` with the same paths, then commit the new index." % reason)


def in_progress(cwd, git_env, *heads):
    """True when the repository holds one of `heads` (`MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`), the ref git keeps
    while that operation is open."""
    git_dir = run_git(["rev-parse", "--git-dir"], cwd, git_env)
    return bool(git_dir) and any(os.path.exists(os.path.join(cwd, git_dir.strip(), head)) for head in heads)


def index_env(environ, cwd):
    """{GIT_INDEX_FILE: absolute path} for the index git is writing, or None. Git itself passes every other `GIT_*`
    name to the hook's children, and one shape here lets every commit-time read of one question share its answer."""
    index = environ.get("GIT_INDEX_FILE") or ""
    return {"GIT_INDEX_FILE": os.path.abspath(os.path.join(cwd, index))} if index else None


def commit_msg_check(message_path, environ=None, cwd=None):
    """The refusal for the commit git is about to write, or None. A pathspec (`next-index-*`) or `-a` (`index.lock`)
    commit takes the working tree, and the commit closing a merge passes. It may revert the commits of the session its
    message links and of the session making it, but not a dispatcher's, whose name a delegate's commits carry."""
    environ = os.environ if environ is None else environ
    cwd = cwd or os.getcwd()
    index = environ.get("GIT_INDEX_FILE") or ""
    name = os.path.basename(index)
    if name.startswith("next-index") or name == "index.lock":
        return None
    git_env = index_env(environ, cwd)
    if in_progress(cwd, git_env, "MERGE_HEAD"):
        return None
    why = stage_record_verdict(cwd, git_env)
    if why:
        return why
    try:
        match = _TRAILER.search(Path(message_path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        match = None
    own = [match.group(0)] if match else []
    if not environ.get("SIDECAR_PARENT_BRIDGE_ID"):
        own += session_trailers(environ)
    stale = stale_paths(cwd, git_env, own)
    if not stale:
        return None
    shown = "\n  ".join(stale[:10]) + ("\n  ... %d more" % (len(stale) - 10) if len(stale) > 10 else "")
    return (_PEER + "it would revert a peer's commit to %d file(s):\n  %s\nThe index was built from an older HEAD. "
            "Rebuild it from the current HEAD, or commit your files with a pathspec (`git commit -F <msg> -- "
            "<paths>`)." % (len(stale), shown))
