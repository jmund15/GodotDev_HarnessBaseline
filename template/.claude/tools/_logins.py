"""Core owner of login and session-transcript discovery.

A login is a Claude config directory (`~/.claude`, or the one `CLAUDE_CONFIG_DIR` names). This module owns the
core logins, the stable inventory of core-declared logins (`adaptation.json` `declared_logins`,
`HARNESS_DECLARED_LOGINS`), transcript roots, checkout slugs, and session transcript lookup (`session_transcript_hits`, `find_session_transcript`).

Core imports no provider-routing module, so a project without a provider registry still discovers its logins and
transcripts through this module. An optional plugin (named in `adaptation.json` `login_provider`) adds seat logins at this boundary; the core
logins are always listed first.
"""
from concurrent.futures import ThreadPoolExecutor
import importlib
import importlib.util
import os
import re
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_CLAUDE_DIR = _HERE.parent
if str(_CLAUDE_DIR / "hooks") not in sys.path:
    sys.path.insert(0, str(_CLAUDE_DIR / "hooks"))
from _git_run import run as git_run  # noqa: E402
from _win_path import drive_path  # noqa: E402

DEFAULT_LOGIN_DIR = "~/.claude"
DECLARED_LOGINS_ENV = "HARNESS_DECLARED_LOGINS"


class LoginSourceError(Exception):
    """Raised by a login provider when its backing config exists but is unreadable or invalid."""


def expand_login_dir(path):
    """`path` as a usable login directory: `~`, `$VAR`, `${VAR}` and `%VAR%` expanded, Git Bash
    `/c/...` read as `C:/...`, forward slashes, no trailing separator."""
    text = re.sub(r"%([^%]+)%", lambda m: os.environ.get(m.group(1), m.group(0)), str(path).strip())
    text = os.path.expandvars(os.path.expanduser(text)).replace("\\", "/")
    text = drive_path(text)
    return text.rstrip("/") or "/"


def login_dir(path):
    """The comparable form of a login (config) directory: expand_login_dir, case-folded on Windows.
    Every comparison of two login dirs goes through this."""
    text = expand_login_dir(path)
    return text.lower() if os.name == "nt" else text


def is_default_login(path):
    """True when `path` (None: unset) names the default login `~/.claude`."""
    return login_dir(path or DEFAULT_LOGIN_DIR) == login_dir(DEFAULT_LOGIN_DIR)


def projects_dir(path):
    """`<login dir>/projects`, where a login writes its session transcripts; `path` None is the default login."""
    return os.path.join(expand_login_dir(path or DEFAULT_LOGIN_DIR), "projects")


def unique_logins(paths):
    seen = set()
    out = []
    for path in paths:
        if not path:
            continue
        key = login_dir(path)
        if key not in seen:
            seen.add(key)
            out.append(expand_login_dir(path))
    return out


def core_logins():
    return unique_logins(filter(None, (DEFAULT_LOGIN_DIR, os.environ.get("CLAUDE_CONFIG_DIR"))))


def _adaptation_data(claude_dir=None):
    try:
        if str(_HERE) not in sys.path:
            sys.path.insert(0, str(_HERE))
        import adaptation
        return adaptation.load(str(claude_dir or _CLAUDE_DIR))
    except Exception:
        return {}


def declared_logins(claude_dir=None):
    """Core-declared login directories independent of the caller's `CLAUDE_CONFIG_DIR`:
    `adaptation.json` `declared_logins` plus `HARNESS_DECLARED_LOGINS` (pathsep-delimited)."""
    found = []
    cfg = _adaptation_data(claude_dir)
    for item in cfg.get("declared_logins") or ():
        if isinstance(item, str) and item.strip():
            found.append(item.strip())
    raw_env = os.environ.get(DECLARED_LOGINS_ENV) or ""
    if raw_env:
        for item in raw_env.split(os.pathsep):
            if item.strip():
                found.append(item.strip())
    return unique_logins(found)


def _provider_logins(claude_dir=None):
    """Logins returned by the optional `adaptation.json` `login_provider` plugin, or None when absent."""
    cfg = _adaptation_data(claude_dir)
    rel = cfg.get("login_provider")
    if not isinstance(rel, str) or not rel.strip():
        return None
    base = Path(claude_dir or _CLAUDE_DIR)
    target = base / rel.strip()
    mod_name = target.stem
    if mod_name in sys.modules:
        mod = sys.modules[mod_name]
        if mod is None:
            return None
    else:
        if not target.is_file():
            return None
        parent = str(target.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            return None
    finder = getattr(mod, "login_dirs", None)
    if not callable(finder):
        return None
    return list(finder())


def login_dirs(claude_dir=None):
    """Every login directory on this machine, each once, in this order: `core_logins()`, the plugin provider's
    seat logins (when one is present), then `declared_logins()`."""
    candidates = list(core_logins())
    candidates.extend(_provider_logins(claude_dir) or ())
    candidates.extend(declared_logins(claude_dir))
    return unique_logins(candidates)


def session_projects_dir():
    """This session's transcript root: its login's `projects` (`CLAUDE_CONFIG_DIR`, default `~/.claude`)."""
    return projects_dir(os.environ.get("CLAUDE_CONFIG_DIR"))


def session_project_roots(current=None):
    """Transcript roots in lookup order: current login first, then each declared login once.

    Yield the current root before loading other logins; an identity found there needs no other login.
    """
    current = session_projects_dir() if current is None else str(current)
    seen = {login_dir(os.path.dirname(current))}
    yield current
    try:
        logins = login_dirs()
    except LoginSourceError:
        logins = unique_logins(list(core_logins()) + list(declared_logins()))
    for login in logins:
        key = login_dir(login)
        if key not in seen:
            seen.add(key)
            yield projects_dir(login)


def login_roots():
    """The transcript root of every login the machine holds: core logins, declared logins, and each seat login
    an installed provider declares. A provider error falls back to core and declared logins."""
    try:
        logins = login_dirs()
    except LoginSourceError:
        logins = unique_logins(list(core_logins()) + list(declared_logins()))
    return [projects_dir(login) for login in logins]


def slug(path):
    """The folder a login's `projects` directory keeps `path`'s transcripts in."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def checkouts(cwd):
    """`cwd`, then every checkout of its repository (the main one and each linked worktree) that git lists. A
    directory outside git, or one git cannot list, is only itself."""
    found = [cwd]
    try:
        argv = ["worktree", "list", "--porcelain"]
        listing = git_run(argv, cwd=cwd, timeout=15).check(argv).text
        found += [line[len("worktree "):].strip() for line in listing.splitlines() if line.startswith("worktree ")]
    except (OSError, subprocess.SubprocessError):
        pass
    return found


_TRANSCRIPT_INDEX = {}
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _scan_transcripts(root):
    """{entry name: [paths]} under `<root>/*/`: each project's `*.jsonl` transcripts and its `<id>/` session
    directories (named by the bare session id)."""
    index = {}
    try:
        with os.scandir(root) as projects:
            for project in projects:
                if project.is_dir():
                    with os.scandir(project.path) as files:
                        for entry in files:
                            if entry.name.endswith(".jsonl") or entry.is_dir():
                                index.setdefault(entry.name, []).append(Path(entry.path))
    except OSError:
        pass
    return index


def _probe_transcripts(root, name, is_dir=False):
    """Sorted `<root>/*/<name>` entries, found by one existence probe per project directory: the question is
    whether one entry exists, so no directory is listed or stamped. `is_dir` probes session directories rather
    than transcripts. The probes run on a pool, as they wait on the filesystem (3,836 directories took 1.2 s in
    sequence, 0.3 s on 16 threads)."""
    try:
        with os.scandir(root) as projects:
            candidates = [os.path.join(project.path, name) for project in projects if project.is_dir()]
    except OSError:
        return []
    probe = os.path.isdir if is_dir else os.path.isfile
    with ThreadPoolExecutor(max_workers=16) as pool:
        present = list(pool.map(probe, candidates))
    return sorted(Path(path) for path, there in zip(candidates, present) if there)


def _scan_root(root):
    """Index `root` and remember when the scan began: a transcript older than that is in it."""
    began = time.time()
    _TRANSCRIPT_INDEX[root] = (began, _scan_transcripts(root))
    return _TRANSCRIPT_INDEX[root]


def _transcript_matches(root, name, settled_by=None, is_dir=False):
    """Sorted `<root>/*/<name>` entries. One directory scan per root serves every lookup of an entry it held (a
    repricing pass looks up hundreds of sessions). A name the index lacks is probed once per project directory,
    so a transcript written since the scan is found, and the probe's finds join the index. `is_dir` looks for a
    session directory (named by the bare session id) instead of a transcript file.

    `settled_by` is a time the session had finished by (its record's mtime): its transcript was on disk then, so
    an index scanned at or after it answers a miss for good, with no probe. An older index is rescanned once;
    the rescan serves every later lookup settled before it began."""
    entry = _TRANSCRIPT_INDEX.get(root)
    scanned = entry is None
    if scanned:
        entry = _scan_root(root)
    index = entry[1]
    keep = Path.is_dir if is_dir else Path.is_file
    found = sorted(path for path in index.get(name, ()) if keep(path))
    if found or scanned:
        return found
    if settled_by is not None:
        if entry[0] < settled_by:
            index = _scan_root(root)[1]
            found = sorted(path for path in index.get(name, ()) if keep(path))
        return found
    found = _probe_transcripts(root, name, is_dir=is_dir)
    if found:
        index[name] = found
    return found


def session_transcript_hits(session_id, roots=None, prefix=False, allow_dir=False):
    """Every transcript path `<root>/<project>/<id>.jsonl` the first root holding any match has, else []. A
    caller that reports ambiguity reads this; every other caller uses `find_session_transcript`, which holds
    the rule."""
    roots = session_project_roots() if roots is None else roots
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        return []
    seen = set()
    for root in roots:
        key = os.path.normpath(str(root))
        if os.path.normcase(key) in seen:
            continue
        seen.add(os.path.normcase(key))
        found = {Path(p) for p in _transcript_matches(key, session_id + ".jsonl")}
        if allow_dir:
            found |= {Path(str(p) + ".jsonl") for p in _transcript_matches(key, session_id, is_dir=True)}
        if not found and prefix:
            index = _scan_root(key)[1]
            for name, paths in index.items():
                stem = name[:-len(".jsonl")] if name.endswith(".jsonl") else name
                if stem.startswith(session_id) and (allow_dir or name.endswith(".jsonl")):
                    found |= {p.with_name(stem + ".jsonl") for p in paths if p.exists()}
        if found:
            return sorted(found)
    return []


def find_session_transcript(session_id, roots=None, prefix=False, allow_dir=False):
    """The one transcript `<root>/<project>/<session_id>.jsonl` for a session id, or None.

    `roots` are transcript roots (each holds `<project>/<id>.jsonl`), searched in order; the default is
    `session_project_roots()`, current login first. The first root holding any match answers and a later
    login is never read; inside it exactly one match returns and two or more return None (the same id under
    two projects): a guess could hand a caller another session's file, and reap acts on the answer.
    `prefix` accepts a unique id prefix when the root holds no exact match. `allow_dir` also counts a session
    that has only its `<id>/` directory (workflow runs, subagents): the result is then the transcript path
    that would belong to it, which need not exist; `.with_suffix('')` is the session directory. An id outside
    `[A-Za-z0-9_-]{1,128}` finds nothing, so it is never read as a glob or a path."""
    hits = session_transcript_hits(session_id, roots, prefix, allow_dir)
    return hits[0] if len(hits) == 1 else None
