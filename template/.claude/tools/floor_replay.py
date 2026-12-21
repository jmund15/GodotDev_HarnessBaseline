#!/usr/bin/env python3
"""Replay this project's real Bash calls through a shell guard at two revisions: the loss floor or the worktree guard.

    python3 .claude/tools/floor_replay.py [--guard floor|worktree] --base <rev> --since <rev> [--newest N] [--limit N]
                                          [--match RE] [--json OUT]

Extracts every Bash tool call that an assistant row records from this project's session transcripts, nested subagent
and workflow transcripts included — the stores `_logins` finds for every checkout of this
repository under every login the machine holds, whichever login runs the replay; the header names each store read
and the call count — and judges each with its recorded command and cwd through
`pre_bash_dispatch.decide` (`--guard floor`, the default) at the current tree and at `--base`. It prints each row whose
verdict or deny reason changed, with both results, then the totals. A changed deny reason or rewritten input is a
changed row: an agent reads or runs it.

`--guard worktree` judges each call with `sidecar_workdir_guard.bash_violation` of each tree instead, as a job working
in a linked worktree of this repository would make it (`in_worktree`): a call recorded in a linked worktree, or
opening with a `cd` into one, has that worktree as the job's workdir; else a cwd in the main checkout, or none, maps to
the same place under a planted worktree that is not on disk, and a cwd outside the repository stays. The command text
is judged as recorded, so a write naming the main checkout by its path is a deny. No spill dir, brief or declared
writes are planted, and calls alike in command, judged cwd and workdir judge once. A guard that raises reads as
`crash`, which the live guard turns into a deny. Under either guard `--json` lists every call the new tree denies or
crashes on (`denies`) beside the changed rows, so each one can be read for a false block; a deny naming an `absent`
target may come from the disk having changed since the call ran.

`--session-evidence` (floor only) also sends the recorded transcript and session id; the default omits them, because a check
that reads the live session's state would answer from replay-time state and charge that drift to the code. Each
judge also runs with every `CLAUDE_*` variable but `CLAUDE_PROJECT_DIR` removed and a home of its own.

Each call is judged in the `permission_mode` its transcript records for it (the latest `permissionMode` row at or
before the call), and in `auto`, the mode sessions run in, when the transcript records none, on both sides: the floor
routes a loss it cannot read by that mode (`_consent_for`), so a replay with no mode never runs that route. The report
header counts the calls by recorded and defaulted mode. Each judge's home is a fresh folder, so a `permissions.allow` rule from the user's settings (`~/.claude` or `CLAUDE_CONFIG_DIR`) never reaches a judge: the
header says so as a coverage line, and only the project's own settings, read from this checkout on both sides, count.

A difference between the two sides is the code's only when both sides decided it against the same state. So the two
judges answer one row at a time — both decide a row before either takes the next — from identical homes (one
template copied per judge), and both read one copy of this checkout's index: a snapshot taken when the run started,
substituted at `_git_run.run` whenever a git read resolves to this checkout's own default index (leaving explicit
`GIT_INDEX_FILE` overrides, `rev-parse --git-path` queries and reads targeting another checkout or linked worktree
intact; a revision without `_git_run` cannot be held to it, so the run refuses it). Reads targeting another checkout
or a linked worktree read that repository's live index, which this replay cannot hold still, and the report counts
the rows by the index their reads recorded: the run-start copy or a live index. Each changed row also names the git reads its judge made and their answers, recorded
through the revision's `_git_run.run`, so a read whose answer differed between the two sides is named rather than
charged to the code. HEAD, refs and the working tree are read live; a read whose answer differed names that drift.

The report's header names what both sides shared (`normalised`): a reason names the judged tree and the checkout's
`.claude` as `<tree>` and the judge's home as `<home>`, the planted index and the recorded reads as above, and the
facts the run fixture's plant returned. The hook is the module a project's `adaptation.json` names in its
`floor_replay_plant` entry (relative to `.claude/`), so this shared tool names no project module or area: the
project's hook owns whatever state it plants. `replay_plant(home)` writes that environment into the home template
and returns an object with `facts` and `env(home)` — the only facts the report carries — `replay_facts()`
states those facts without writing, and `replay_refresh()` keeps a judge's copy fresh before every row. A
configured hook that is missing or broken, or adaptation data that does not read (so the entry cannot be told from
a lost one), fails the run before any judge starts; a project that names no hook plants nothing and says nothing
about it. The parent resolves the plant once and hands that path to each judge (`--plant`), so a setting that changes
mid-run reaches no worker.

The judge runs in one child process per tree, at the same time, so each revision's own hooks decide and the current
tree is judged as it stands, uncommitted edits included. `--base` materializes that revision's whole `.claude`
through `git archive`, into a folder in the OS temp dir, so both sides carry the data their code reads and
every git read answers for this checkout; `--base-tree` and `--tree` take a prepared `.claude`-shaped directory, a
relative one resolved once against the caller's working directory. The child's `CLAUDE_PROJECT_DIR` stays this
checkout: the floor is the revision under test, the project it guards is the one being replayed.

`--since <rev>` keeps transcripts modified at or after that revision's commit time; it defaults to `--base`. A
transcript still being written adds calls between runs, so `--until <iso>` drops the rows stamped later, and a run
repeated with the same `--until` reads the same rows. The output names the newest row it read. `--store DIR` replaces transcript discovery for a proof.
`--newest N` and `--limit N` bound a run. `--match RE` keeps only the calls whose command the regular expression
finds: a change whose moved verdicts all need a literal in the command text (a program name it now reads) replays
just those, and the header names the pattern and the count it kept. Identical calls in one transcript (same command, cwd, session and mode)
judge once.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = Path(__file__).resolve()
PLANT_KEY = "floor_replay_plant"  # adaptation.json's entry naming the project's optional hook, relative to `.claude/`
PLANT_HOOK = None  # a proof's override path; a project names its hook in adaptation data, so this tool names none
INDEX_RELATIVE = ".claude/index"
SNAPSHOT_SOURCE_ENV = "FLOOR_REPLAY_SNAPSHOT_SOURCE"


@dataclass(frozen=True)
class Place:
    """Where the worktree guard judges a call from: the main checkout it guards, the job's workdir and the cwd."""
    main: str
    work: str
    cwd: str


@dataclass(frozen=True)
class Call:
    command: str
    cwd: str | None
    transcript: str | None
    session: str | None
    mode: str | None = None  # the `permission_mode` the transcript records for the row (None: none recorded)
    place: Place | None = None  # set by `in_worktree`, for the worktree guard


@dataclass(frozen=True)
class Read:
    """One git read a judge made for a row: the argv it passed, the cwd it ran in (a place token included), its
    exit code, a digest of its answer, and which index it read (`snapshot`, `live`, `explicit`, or `""`)."""
    argv: str
    cwd: str
    code: int
    answer: str
    index: str = ""

    def as_list(self):
        return [self.argv, self.cwd, self.code, self.answer, self.index] if self.index else [
            self.argv, self.cwd, self.code, self.answer]


@dataclass(frozen=True)
class Result:
    kind: str
    reason: str
    reads: tuple = ()


def decision_of(output):
    """(kind, reason) for the hook output dict `pre_bash_dispatch.decide` returns (None is allow)."""
    hso = (output or {}).get("hookSpecificOutput") or {}
    kind = hso.get("permissionDecision")
    if kind in ("deny", "ask"):
        return Result(kind, hso.get("permissionDecisionReason") or "")
    if hso.get("updatedInput") is not None:
        return Result("rewrite", json.dumps(hso["updatedInput"], sort_keys=True))
    return Result("allow", hso.get("additionalContext") or "")


SKIP_KINDS = ("unreadable", "non_json", "non_assistant", "after_until")
DEFAULT_MODE = "auto"  # the mode a call judges in when its transcript records none: the mode sessions run in


@dataclass
class Extraction:
    calls: list
    stores_read: int
    skipped: dict
    newest: str | None = None
    read: list = None  # the stores that were walked, as text, in the order they were read
    requested: list = None  # the stores the run named, as text, in the same order: `read` is what listed


def _when(text):
    """A row's ISO timestamp as an aware datetime, or None when it has none or it does not parse."""
    if not isinstance(text, str):
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def rows(path, skipped):
    """Each JSON object row of a transcript. A file that cannot be opened, a line that is not JSON and a row that is
    not an object are skipped and counted, never read."""
    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except OSError:
        skipped["unreadable"] += 1
        return
    with handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                yield row
            else:
                skipped["non_json"] += 1


def _store_order(stores):
    """`stores`, each once, in an order that depends on the stores alone: the calling login and the order a caller
    named them in never change which rows a bounded run takes first."""
    return sorted(dict.fromkeys(Path(store) for store in stores), key=lambda store: os.path.normcase(str(store)))


def extract(stores, newest=None, since=None, until=None):
    """The Bash tool calls that assistant rows record in every transcript under `stores` (nested subagent and
    workflow transcripts included), written at or after `since` (a commit time), in store, file then row order (stores
    by path, files newest first, then by path), one per
    (command, cwd, transcript, session, mode) tuple. With `until` (an ISO time), rows stamped later are skipped; a row with
    no timestamp is never later. `newest` is the latest stamp among the rows read."""
    calls, seen = [], set()
    skipped = dict.fromkeys(SKIP_KINDS, 0)
    stores = _store_order(stores)
    read = []
    cutoff = _when(until)
    latest = None
    for store in stores:
        try:
            listed = list(store.rglob("*.jsonl"))
        except OSError:
            skipped["unreadable"] += 1
            continue
        read.append(str(store))
        stamped = []
        for path in listed:
            try:
                stamped.append((path.stat().st_mtime, path))
            except OSError:
                skipped["unreadable"] += 1
        stamped.sort(key=lambda pair: (-pair[0], str(pair[1])))
        files = [path for stamp, path in stamped if since is None or stamp >= since]
        for path in files[:newest] if newest else files:
            mode = None  # the latest `permissionMode` a row of this transcript has recorded so far
            for row in rows(path, skipped):
                if isinstance(row.get("permissionMode"), str):
                    mode = row["permissionMode"]
                stamp = _when(row.get("timestamp"))
                if cutoff and stamp and stamp > cutoff:
                    skipped["after_until"] += 1
                    continue
                if stamp and (latest is None or stamp > latest[0]):
                    latest = (stamp, row["timestamp"])
                if row.get("type") != "assistant":
                    skipped["non_assistant"] += 1
                    continue
                content = (row.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "Bash":
                        continue
                    command = (block.get("input") or {}).get("command")
                    if not isinstance(command, str) or not command.strip():
                        continue
                    call = Call(command, row.get("cwd"), str(path), row.get("sessionId"), mode)
                    if call not in seen:
                        seen.add(call)
                        calls.append(call)
    return Extraction(calls, len(read), skipped, latest[1] if latest else None, read, [str(store) for store in stores])


def _skipped_line(skipped):
    return "skipped: unreadable %d, non-JSON %d, non-assistant %d, after --until %d" % (
        skipped["unreadable"], skipped["non_json"], skipped["non_assistant"], skipped["after_until"])


def transcript_stores(root):
    """The transcript folders that exist for every checkout of `root`'s repository under every login the machine
    holds, as `_logins` finds them: the corpus is the machine's, so the login that runs the replay
    (`CLAUDE_CONFIG_DIR`) changes the order the lookup finds the stores in and never which ones are read, or the order
    returned. The lookup is core's login seam, so it runs with no provider registry installed."""
    sys.path.insert(0, str(HERE))
    from _logins import checkouts, login_roots, slug
    names = {slug(checkout) for checkout in checkouts(str(root))}
    return _store_order(store for store in (Path(base) / name for base in login_roots() for name in names)
                        if store.is_dir())


WORKTREES = os.path.join(".claude", "worktrees")
PLANTED_WORKTREE = "floor-replay-job"


def _below(path, root):
    """`path`'s part below `root` (`.` for `root` itself), or None when it is outside."""
    try:
        rest = os.path.relpath(path, root)
    except ValueError:  # another drive
        return None
    return None if rest == os.pardir or rest.startswith(os.pardir + os.sep) else rest


def _place(cwd, main, linked):
    """The `Place` of a call recorded at `cwd` in the repository whose main checkout is `main` and whose other listed
    checkouts are `linked`. A folder under `main`'s `.claude/worktrees` is a worktree whether or not git still lists
    it, since a finished job's is removed."""
    planted = os.path.join(main, WORKTREES, PLANTED_WORKTREE)
    if not cwd:
        return Place(main, planted, planted)
    below = _below(cwd, os.path.join(main, WORKTREES))
    if below not in (None, "."):
        return Place(main, os.path.join(main, WORKTREES, below.split(os.sep)[0]), cwd)
    for tree in sorted(linked, key=len, reverse=True):
        if _below(cwd, tree) is not None:
            return Place(main, tree, cwd)
    below = _below(cwd, main)
    return Place(main, planted, cwd if below is None else os.path.normpath(os.path.join(planted, below)))


def _opening_cd(command):
    """The absolute directory `command` opens by moving to, or None."""
    match = CD_TARGET.match(command)
    if not match:
        return None
    path = GIT_BASH_DRIVE.sub(lambda m: "%s:/" % m.group(1), match.group(1).strip("\"'"))
    return os.path.normpath(path) if os.path.isabs(path) and "$" not in path else None


def in_worktree(calls, root):
    """`calls` placed as a worktree job of `root`'s repository would make them, keeping the first of each distinct
    (command, workdir, cwd): the worktree guard reads nothing else of a call. A call that opens by moving into a linked
    worktree is that worktree's job, whatever cwd it was recorded at: placed elsewhere, its writes would read as writes
    into another worktree, and once the worktree is removed its `cd` would read as one that may fail."""
    for part in (HERE, HERE.parent / "hooks"):
        sys.path.insert(0, str(part))
    from _checkout_root import layout, main_root
    from _logins import checkouts
    root = str(root)
    main = os.path.normpath(main_root(layout(root), root))
    linked = [tree for tree in map(os.path.normpath, checkouts(root))
              if os.path.normcase(tree) != os.path.normcase(main)]
    planted = os.path.join(main, WORKTREES, PLANTED_WORKTREE)
    placed = {}
    for call in calls:
        opened = _opening_cd(call.command)
        place = _place(opened, main, linked) if opened else None
        if place is None or place.work == planted:  # it does not open in a worktree
            place = _place(call.cwd, main, linked)
        placed.setdefault((call.command, place), replace(call, place=place))
    return list(placed.values())


def resolve_rev(repo, rev):
    """The full sha of the commit `rev` names in `repo`. A stored run names this sha, so a later rerun judges the same
    commit after the ref has moved."""
    done = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", rev + "^{commit}"],
                          capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if done.returncode:
        sys.exit("floor replay: `%s` is not a commit in %s" % (rev, repo))
    return done.stdout.strip()


def commit_time(repo, rev):
    done = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%ct", rev],
                          capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if done.returncode:
        sys.exit("floor replay: `%s` is not a commit in %s: %s" % (rev, repo, done.stderr.strip()))
    return int(done.stdout.strip())


def checkout_pointer(repo, root):
    """Write `root/.git` naming `repo`'s git directory, so a router imported from an archived revision derives the
    live checkout's identity through `_checkout_root` exactly as the live router does: `run_call_router._main_root`
    defers to `main_checkout_root` whenever `MAIN/.git` is a file, and `MAIN` is the archive root. Returns whether
    it wrote one."""
    done = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-dir"],
                          capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if done.returncode or not done.stdout.strip():
        return False
    (Path(root) / ".git").write_text("gitdir: %s\n" % Path(done.stdout.strip()).as_posix(), encoding="utf-8")
    return True


def revision_tree(repo, rev, scratch=None):
    """The harness of `repo` at `rev`: its whole `.claude` directory, materialized under `scratch` (default: the OS
    temp dir), with the live checkout's `.git` pointer planted at the archive root.

    Carrying every tracked file the hooks and tools read means both sides answer with their own revision's data, so
    a difference in the report is the code's, not a missing file's. The pointer gives the tree the checkout's worktree
    identity, so every git read and the worktree router answer for this checkout on both sides wherever the tree
    sits. It sits outside every checkout: a run killed before its cleanup leaves a pointer to a registered admin
    directory, which inside a checkout's scratch is a folder the delete floor must judge. A run whose git cannot name
    that directory refuses here, as it refuses an archive it cannot build, because the tree it made would carry no
    identity."""
    done = subprocess.run(["git", "-C", str(repo), "archive", rev, ".claude"], capture_output=True, stdin=subprocess.DEVNULL)
    if done.returncode:
        sys.exit("floor replay: cannot read %s from %s: %s" % (rev, repo,
                                                               done.stderr.decode("utf-8", "replace").strip()))
    if scratch:
        Path(scratch).mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="floor_replay_", dir=scratch))
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        try:
            archive.extractall(root, filter="data")
        except TypeError:  # Python before 3.12 has no extraction filter
            archive.extractall(root)
    if not checkout_pointer(repo, root):
        shutil.rmtree(root, ignore_errors=True)
        sys.exit("floor replay: cannot name %s's git directory, so the tree at %s would not carry the checkout's "
                 "identity" % (repo, root))
    return root / ".claude"


def _judge_row(call, evidence):
    """One line of the judge's input: the call, and its transcript and session only when the run sends evidence."""
    row = {"command": call.command, "cwd": call.cwd, "permission_mode": call.mode or DEFAULT_MODE}
    if call.place:
        row["cwd"], row["main"], row["work"] = call.place.cwd, call.place.main, call.place.work
    if evidence:
        row["transcript_path"], row["session_id"] = call.transcript, call.session
    return json.dumps(row)


def _adaptation_reader():
    """The live tool's own `adaptation.py`, loaded by path as the plant hook is: a judge imports the judged
    revision's module of that name first, and it must never answer for the live project's data."""
    spec = importlib.util.spec_from_file_location("floor_replay_adaptation", str(HERE / "adaptation.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plant_entry(claude_dir=None):
    """The replay-plant hook's module path, or None: `PLANT_HOOK` when a proof sets one, else the path the project's
    `adaptation.json` names in `floor_replay_plant` (relative to `.claude/`, `claude_dir` or the live tool's
    checkout). The entry is read by the live tool's own `adaptation.py`, loaded by path, so a module the judge has
    already imported from the judged revision never stands in for it. The hook owns everything an area outside the
    floor must plant in a judge's environment; a project with no such area names none, so its replay plants nothing
    and claims nothing. The shared tool names no project module: the project's data does."""
    if PLANT_HOOK is not None:
        return Path(PLANT_HOOK)
    claude = Path(claude_dir) if claude_dir is not None else HERE.parent
    problems = []
    try:
        entry = _adaptation_reader().load(str(claude), problems).get(PLANT_KEY)
    except (OSError, ValueError) as error:
        problems.append(str(error))
    if problems:  # an adaptation file that does not read may hold the plant key, so absence cannot be told from loss
        sys.exit("floor replay: the project's adaptation data does not read, so its %s entry cannot be resolved:\n%s"
                 % (PLANT_KEY, "\n".join(problems)))
    return claude / entry.strip() if isinstance(entry, str) and entry.strip() else None


def plant_hook(claude_dir=None):
    """The project's optional replay-plant hook, loaded by path so the judged revision's copy never stands in for
    it, or None when this project names none. A configured entry that is missing, cannot be loaded, or holds no
    `replay_plant(home)` fails the run here, at setup, rather than letting a judge replay against an unplanted
    environment."""
    path = plant_entry(claude_dir)
    return None if path is None else load_plant(path)


def load_plant(path):
    """The replay-plant module at `path`, loaded by path. The parent resolves the plant once (`run_fixture`) and each
    worker loads that one resolution, so a setting that changes mid-run reaches no worker."""
    path = Path(path)
    if not path.is_file():
        sys.exit("floor replay: the project's floor_replay_plant entry names %s, but no such file exists" % path)
    spec = importlib.util.spec_from_file_location("floor_replay_plant", str(path))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # the configured plant's import failure, which must name itself
        sys.exit("floor replay: the replay plant %s cannot be loaded: %s" % (path, error))
    if not callable(getattr(module, "replay_plant", None)):
        sys.exit("floor replay: the replay plant %s has no replay_plant(home)" % path)
    return module


def default_index(cwd, answers=None, git_dir=None):
    """The index file `cwd`'s git reads when the call names none (`git rev-parse --git-path index`), resolved and
    case-folded, or None when git cannot answer. Asked with `GIT_INDEX_FILE` and `GIT_DIR` stripped (unless `git_dir`
    is given), so an override a row planted never answers for another directory. `answers`, a dict the run owns,
    memoizes per `(cwd, git_dir)`, so a run asks once per distinct target and no answer outlives it. A call that
    names its own `GIT_INDEX_FILE` still reads that one, as it does live."""
    answers = {} if answers is None else answers
    key = (os.path.normcase(os.path.abspath(cwd)), os.path.normcase(git_dir) if git_dir else None)
    if key not in answers:
        answer = None
        if os.path.isdir(cwd):
            env = {name: value for name, value in os.environ.items() if name not in ("GIT_INDEX_FILE", "GIT_DIR")}
            if git_dir:
                env["GIT_DIR"] = git_dir
            try:
                done = subprocess.run(["git", "-C", cwd, "rev-parse", "--git-path", "index"],
                                      capture_output=True, text=True, encoding="utf-8", env=env, stdin=subprocess.DEVNULL)
                if done.returncode == 0 and done.stdout.strip():
                    path = Path(done.stdout.strip())
                    if not path.is_absolute():
                        path = Path(cwd) / path
                    answer = os.path.normcase(os.path.realpath(path))
            except OSError:
                answer = None
        answers[key] = answer
    return answers[key]


def _git_options_module():
    """`hooks/_git_options.py`, which owns git's global options and the one reader of them (`leading`), loaded by path and
    kept out of `sys.modules` so a judged tree's own hook modules are never shadowed by this checkout's."""
    spec = importlib.util.spec_from_file_location("_git_options", HERE.parent / "hooks" / "_git_options.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GIT_OPTIONS = _git_options_module()


def _git_read_target(args, cwd=None, env=None, prefix=()):
    """`(effective_cwd, git_dir, subcommand, sub_args)` for one `_git_run.run` invocation, following git's leading
    global options (`-C`, `--git-dir`, read by `_git_options.leading`) and `env`'s `GIT_DIR` so snapshot substitution
    matches the repository git will actually read."""
    tokens = [str(token) for token in prefix] + [str(token) for token in args]
    effective_cwd = str(cwd) if cwd else os.getcwd()
    if env is not None and "GIT_DIR" in env:
        git_dir = env["GIT_DIR"]
    else:
        git_dir = os.environ.get("GIT_DIR")
    options, at = _GIT_OPTIONS.leading(tokens)
    for option in options:
        if option.value is None:
            continue
        if option.name == "-C":
            effective_cwd = os.path.join(effective_cwd, option.value)
        elif option.name == "--git-dir":
            git_dir = option.value
    if at >= len(tokens):
        return effective_cwd, git_dir, None, []
    return effective_cwd, git_dir, tokens[at], tokens[at + 1:]


def index_path(root):
    """The index file the repository at `root` uses, or None when it has none. A linked worktree's own index is the
    one `git rev-parse --git-path index` names, not the main checkout's."""
    path = default_index(root)
    return Path(path) if path and os.path.isfile(path) else None


def index_snapshot(template_home, root):
    """The checkout's index copied into `template_home`, as its path relative to a judge's home, or None when the
    checkout has no index file. Every judge reads this copy through GIT_INDEX_FILE, so a commit-index verdict reads
    the staged bytes as they stood when the run started on both sides; a call that selects its own index still
    reads that one."""
    source = index_path(root)
    if source is None:
        return None
    target = Path(template_home) / INDEX_RELATIVE
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return INDEX_RELATIVE


def _home_template():
    return Path(tempfile.mkdtemp(prefix="floor_replay_home_"))


def _judge_home(template):
    """A judge's home: an identical copy of the template, so no file both judges read differs by its location."""
    home = Path(tempfile.mkdtemp(prefix="floor_replay_judge_home_"))
    shutil.copytree(template, home, dirs_exist_ok=True)
    return home


def _judge_env(home, index=None, snapshot_source=None):
    """The child's environment: this checkout as its project, and no live session's name or state. A guard that
    keys on the session id or the caller's home then answers from an empty one on both sides, so the comparison
    never charges this session's drift to the code. A planted index names this judge's own copy of the run-start
    snapshot and `snapshot_source` names the checkout's canonical index path that copy stands in for; with none,
    an inherited GIT_INDEX_FILE is dropped so the judge reads the repository's live index."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("CLAUDE_")}
    env["CLAUDE_PROJECT_DIR"] = str(harness_root())
    env["HOME"] = env["USERPROFILE"] = str(home)
    if index:
        env["GIT_INDEX_FILE"] = str(Path(home) / index)
        if snapshot_source:
            env[SNAPSHOT_SOURCE_ENV] = snapshot_source
        else:
            env.pop(SNAPSHOT_SOURCE_ENV, None)
    else:
        env.pop("GIT_INDEX_FILE", None)
        env.pop(SNAPSHOT_SOURCE_ENV, None)
    return env


PLACES_FACT = ("the judged tree and the checkout's .claude read as <tree>", "each judge's home reads as <home>")
INDEX_FACT = ("the run-start index copy is substituted per `_git_run` read resolving to this checkout's default "
              "index; a read targeting another checkout or linked worktree, or naming its own index, reads that "
              "index live")
NO_INDEX_FACT = "the checkout had no index file when the run started, so each judge reads its index live"
READS_FACT = ("each changed row names the git reads its judge made through the revision's `_git_run.run` and their "
              "answers; a read outside that seam is not named, and HEAD, refs and the working tree are read live")


def normalised_facts(root=None, fixture=None):
    """What both sides shared in a run, as the report's `normalised` lines: the places a reason names, the index the
    judges read (the fixture's own snapshot when the caller passes the fixture that judged, with no read of the
    live index; else the checkout's index as it stands), the optional plant hook's facts (the fixture's when it
    judged, else the hook's stated facts), and how a changed row's reads are named."""
    root = Path(root) if root is not None else Path(harness_root())
    facts = list(PLACES_FACT)
    if fixture is not None:
        facts.append(INDEX_FACT if fixture.snapshot else NO_INDEX_FACT)
    else:
        facts.append(NO_INDEX_FACT if index_path(root) is None else INDEX_FACT)
    if fixture is not None:
        facts.extend(fixture.facts)
    else:
        hook = plant_hook()
        finder = getattr(hook, "replay_facts", None) if hook is not None else None
        if finder is not None:
            facts.extend(finder())
    facts.append(READS_FACT)
    return tuple(facts)


def _trace_git_reads(tree, fixed_index=None, snapshot_source=None):
    """The list each git read is appended to; the run stops when the revision has no `_git_run` seam, which is the
    only place the run-start index can be substituted. The revision's one
    git subprocess is wrapped, and every loaded module holding the original function (a `from _git_run import run
    as git_run`) is rebound to the wrapper, so a read made through an alias is recorded too. When `fixed_index` and
    `snapshot_source` are given, each git read whose resolved default index matches `snapshot_source` gets
    `GIT_INDEX_FILE = fixed_index` (except `rev-parse --git-path`, which queries the index's path on disk), leaving
    reads of other worktrees/checkouts and explicit `GIT_INDEX_FILE` overrides intact."""
    if not (Path(tree) / "hooks" / "_git_run.py").is_file():
        sys.exit("floor replay: the tree at %s has no hooks/_git_run.py, so the run-start index cannot be substituted "
                 "at its git reads; judge a revision that carries it" % tree)
    import _git_run
    original = _git_run.run
    record = []
    index_answers = {}

    def run(args, **kwargs):
        call_kwargs = dict(kwargs)
        call_env = call_kwargs.get("env")
        explicit_index = call_env is not None and call_env.get("GIT_INDEX_FILE") is not None
        index_kind = ""
        if explicit_index:
            index_kind = "explicit"
        else:
            eff_cwd, git_dir, sub, sub_args = _git_read_target(
                args, cwd=call_kwargs.get("cwd"), env=call_env, prefix=call_kwargs.get("prefix") or ())
            if not (sub == "rev-parse" and "--git-path" in sub_args):
                target_idx = default_index(eff_cwd, index_answers, git_dir=git_dir)
                if fixed_index is not None and snapshot_source is not None and target_idx is not None \
                        and target_idx == snapshot_source:
                    patched = dict(call_env) if call_env is not None else {}
                    patched["GIT_INDEX_FILE"] = fixed_index
                    call_kwargs["env"] = patched
                    index_kind = "snapshot"
                elif target_idx is not None:
                    index_kind = "live"
        result = original(args, **call_kwargs)
        record.append(Read(" ".join(str(arg) for arg in args), _place_free(kwargs.get("cwd") or "", tree),
                           result.returncode,
                           hashlib.sha1(result.stdout + b"\0" + result.stderr).hexdigest()[:12],
                           index_kind))
        return result

    _git_run.run = run
    for module in list(sys.modules.values()):
        namespace = getattr(module, "__dict__", None)
        if not namespace:
            continue
        for name, value in list(namespace.items()):
            if value is original:
                try:
                    setattr(module, name, run)
                except (AttributeError, TypeError):
                    pass
    return record


def _read_answer(line):
    row = json.loads(line)
    return Result(row["kind"], row["reason"], tuple(Read(*entry) for entry in row.get("reads") or ()))


def _stop(tree, proc, err, reader):
    """Fail the run with the judge's stderr: its answer stream ended, so the row it was sent went undecided."""
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    reader.join(timeout=5)
    sys.exit("floor replay: the judge at %s stopped before answering a row (exit %s):\n%s"
             % (tree, proc.returncode, "".join(err).strip()[-2000:]))


def _exchange(trees, procs, calls, evidence):
    """Each judge's answers, one list per tree, in call order: the same row goes to every judge before any takes the next, so the verdicts of a row are decided against the same
    moment of live state, while both children still decide at the same time."""
    answers = [[] for _ in procs]
    errs, readers = [], []
    for proc in procs:
        buffer = []
        reader = threading.Thread(target=lambda p=proc, b=buffer: b.append(p.stderr.read()), daemon=True)
        reader.start()
        errs.append(buffer)
        readers.append(reader)
    try:
        for call in calls:
            line = _judge_row(call, evidence) + "\n"
            for position, proc in enumerate(procs):
                try:
                    proc.stdin.write(line)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    _stop(trees[position], proc, errs[position], readers[position])
            for position, proc in enumerate(procs):
                answer = proc.stdout.readline()
                if not answer.strip():
                    _stop(trees[position], proc, errs[position], readers[position])
                answers[position].append(_read_answer(answer))
    finally:
        for proc in procs:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass
        for proc in procs:
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        for reader in readers:
            reader.join(timeout=10)
    for position, (tree, proc) in enumerate(zip(trees, procs)):
        if proc.returncode:
            sys.exit("floor replay: the judge at %s failed (exit %s):\n%s"
                     % (tree, proc.returncode, "".join(errs[position]).strip()[-2000:]))
        if len(answers[position]) != len(calls):
            sys.exit("floor replay: the judge at %s answered %d of %d calls"
                     % (tree, len(answers[position]), len(calls)))
    return answers


@dataclass(frozen=True)
class Fixture:
    """One run's shared environment: `count` judge homes and their environments, whether the run took an index
    snapshot at all, and the facts the plant built. A report reads this fixture's snapshot and facts, never a later
    read of the same sources."""
    homes: list
    envs: list
    snapshot: bool = False
    facts: tuple = ()
    plant: str | None = None  # the plant module's path the parent resolved, for every worker to load


@contextlib.contextmanager
def run_fixture(count):
    """The one run environment a replay's judges share: a home template carrying the optional plant hook's
    environment and the checkout's run-start index snapshot, then `count` identical copies of it, each with its
    judge's environment. Yields a `Fixture` and removes the homes when the block ends, so every judge decides
    against the same fixture."""
    template = _home_template()
    homes = []
    try:
        root = Path(harness_root())
        path = plant_entry()
        hook = load_plant(path) if path is not None else None
        plant = hook.replay_plant(str(template)) if hook is not None else None
        if hook is not None and (not callable(getattr(plant, "env", None)) or not hasattr(plant, "facts")):
            sys.exit("floor replay: %s's replay_plant(home) returned no object with `facts` and `env(home)`"
                     % getattr(hook, "__file__", "the replay plant"))
        facts = tuple(plant.facts) if hook is not None else ()
        index = index_snapshot(template, root)
        snapshot_source = default_index(root) if index is not None else None
        envs = []
        for _ in range(count):
            home = _judge_home(template)
            homes.append(home)
            env = _judge_env(home, index, snapshot_source)
            if plant is not None:
                env.update(plant.env(str(home)))
            envs.append(env)
        yield Fixture(homes, envs, index is not None, facts, str(path) if path is not None else None)
    finally:
        shutil.rmtree(template, ignore_errors=True)
        for home in homes:
            shutil.rmtree(home, ignore_errors=True)


def judge_trees(trees, calls, evidence=False, fixture=None, guard="floor"):
    """`[[Result]]`, one list per tree, in `trees` order: every tree's `guard` (a `GUARDS` name) decides every call in a
    child of its own, and the children take the calls one row at a time, both deciding a row before either takes the next. Both
    children run the one fixture `run_fixture` builds — the caller's when it passes one, so a report reads the
    snapshot and facts that judged the rows — so a difference between the two sides is the code's. With
    `evidence`, the payload carries the call's transcript and session; without it, every check that needs the
    session's live state fails closed on both sides alike."""
    trees = [Path(tree).resolve() for tree in trees]
    if fixture is None:
        with run_fixture(len(trees)) as made:
            return judge_trees(trees, calls, evidence, made, guard)
    if len(fixture.envs) != len(trees):
        raise ValueError("floor replay: fixture has %d judge environments for %d trees"
                         % (len(fixture.envs), len(trees)))
    procs = []
    try:
        procs = [subprocess.Popen([sys.executable, str(TOOL), "--judge", str(tree), "--guard", guard,
                                   *_plant_args(fixture)],
                                  stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                  env=env)
                 for tree, env in zip(trees, fixture.envs)]
        return _exchange(trees, procs, calls, evidence)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()


def _plant_args(fixture):
    return ["--plant", fixture.plant] if fixture.plant else []


def judge_tree(tree, calls, evidence=False):
    """`[Result]` for `calls` decided by the floor in `tree` (a `.claude` directory), one per call, in order."""
    return judge_trees([tree], calls, evidence)[0]


def _spellings(place):
    """The ways a reason can spell `place`: native, forward-slashed, JSON-escaped and Git Bash's `/c/...`."""
    native, posix = str(place), Path(place).as_posix()
    forms = {native, posix, json.dumps(native)[1:-1]}
    drive = re.match(r"([A-Za-z]):/", posix)
    if drive:
        forms.add("/%s/%s" % (drive.group(1).lower(), posix[3:]))
    return sorted(forms, key=len, reverse=True)


def _place_free(text, tree):
    """`text` with the places a judge names that no decision turns on read as a fixed token: the two `.claude`
    locations as `<tree>` (the judged tree's own, and the checkout's, CLAUDE_PROJECT_DIR, which a hook names when it
    reads the project; a base copy names its own tree and the current tree names the checkout), and the judge's own
    home, a fresh temp folder on every run, as `<home>`. `tree` is absolute: the caller resolves it once."""
    places = [(Path(tree), "<tree>")]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        places.append((Path(os.environ["CLAUDE_PROJECT_DIR"]) / ".claude", "<tree>"))
    places.append((Path(os.path.expanduser("~")), "<home>"))
    for place, token in places:
        for form in _spellings(place):
            text = text.replace(form, token)
    return text


def _floor_judge():
    """The row judge of the tree on `sys.path`: the loss floor's decision for one recorded call."""
    import pre_bash_dispatch  # noqa: E402  the revision under test

    def judge(row):
        payload = {"tool_name": "Bash", "tool_input": {"command": row["command"]},
                   "hook_event_name": "PreToolUse"}
        for key in ("cwd", "transcript_path", "session_id", "permission_mode"):
            if row.get(key):
                payload[key] = row[key]
        return decision_of(pre_bash_dispatch.decide(payload))
    return judge


def _worktree_judge():
    """The row judge of the tree on `sys.path`: the worktree guard's decision for one placed call. A guard that raises
    is its own kind, so a fault one side introduced is a changed row."""
    import sidecar_workdir_guard  # noqa: E402  the revision under test

    def judge(row):
        parts = sidecar_workdir_guard.parts
        try:
            hit = sidecar_workdir_guard.bash_violation(row["command"], row["cwd"], parts(row["work"]),
                                                       parts(row["main"]), ())
        except Exception as error:  # noqa: BLE001 - the live guard denies on any fault
            return Result("crash", "%s: %s" % (type(error).__name__, error))
        return Result("deny", "%s write: %s" % (hit[1], hit[0])) if hit else Result("allow", "")
    return judge


GUARDS = {"floor": _floor_judge, "worktree": _worktree_judge}


def judge_stream(tree, plant=None, guard="floor"):
    """Read calls as JSON lines on stdin and write one `{kind, reason, reads}` line per call: the child side of
    `judge_trees`. The tree's own hooks are imported here, before any other floor module, and their git reads are
    recorded per row for the report. Each row opens its own memo, as one live hook call does, so a row's answers
    come from the state it read and its recorded reads are its own. A git read whose target resolves to this
    checkout's default index reads the run-start copy, substituted at `_git_run.run` (`_trace_git_reads`); a read of
    another repository, which this replay cannot hold still, reads its live index, and a call naming its own index
    reads that one. The optional plant hook's `replay_refresh()` keeps a planted environment fresh before every
    row."""
    tree = Path(tree).resolve()
    for part in ("hooks", "tools"):
        sys.path.insert(0, str(Path(tree) / part))
    judge = GUARDS[guard]()  # imports the guard before any other floor module
    try:
        import _git_commit  # noqa: E402
    except ImportError:
        _git_commit = None
    memo = (_git_commit and (getattr(_git_commit, "fresh", None) or getattr(_git_commit, "memoized", None)))
    fixed_index = os.environ.pop("GIT_INDEX_FILE", None)
    snapshot_source = os.environ.pop(SNAPSHOT_SOURCE_ENV, None)
    record = _trace_git_reads(tree, fixed_index=fixed_index, snapshot_source=snapshot_source)
    hook = load_plant(plant) if plant else None
    refresh = getattr(hook, "replay_refresh", None) if hook is not None else None
    for count, line in enumerate(sys.stdin, 1):
        if not line.strip():
            continue
        if callable(refresh):
            refresh()
        row = json.loads(line)
        del record[:]
        with (memo() if memo else contextlib.nullcontext()):  # this row's reads, as one hook call makes them
            result = judge(row)
        reads = [read.as_list() for read in record]
        sys.stdout.write(json.dumps({"kind": result.kind, "reason": _place_free(result.reason, tree),
                                     "reads": reads}) + "\n")
        sys.stdout.flush()
        if count % 2000 == 0:
            sys.stderr.write("judged %d\n" % count)
            sys.stderr.flush()


def harness_root():
    sys.path.insert(0, str(HERE.parent / "hooks"))
    from _checkout_root import harness_root as root
    return root(str(HERE))


def _one_line(text, width=200):
    return " ".join((text or "").split())[:width]


def _tally(results):
    counts = {}
    for result in results:
        counts[result.kind] = counts.get(result.kind, 0) + 1
    return counts


def _render(counts):
    return " ".join("%s %d" % (kind, counts[kind]) for kind in sorted(counts)) or "none"


def _changed(old, new):
    """A row changed when its verdict moved, or its deny, ask, crash or rewritten input did. An advisory context line on an
    allow is session state, not a decision."""
    if old.kind != new.kind:
        return True
    return old.kind in ("deny", "ask", "rewrite", "crash") and old.reason != new.reason


def read_evidence(old, new):
    """The reads that separate two answers, as data: the reads both judges made with the same answer (`shared`), the
    reads both made whose answer differed, and the reads only one judge made. A row whose recorded reads and answers
    are all equal was decided by different code, or by state no recorded read carried."""
    def grouped(reads):
        groups = {}
        for read in reads:
            groups.setdefault((read.argv, read.cwd), []).append([read.code, read.answer])
        return groups
    before, after = grouped(old.reads), grouped(new.reads)
    shared, differing = 0, []
    for key in sorted(before.keys() & after.keys()):
        if before[key] == after[key]:
            shared += len(before[key])
        else:
            differing.append({"read": key[0], "cwd": key[1], "before": before[key], "after": after[key]})
    return {"shared": shared,
            "differing": differing,
            "only_before": [{"read": key[0], "cwd": key[1]} for key in sorted(before.keys() - after.keys())],
            "only_after": [{"read": key[0], "cwd": key[1]} for key in sorted(after.keys() - before.keys())]}


READS_SHOWN = 6


def _answers_text(answers):
    return ", ".join("%s %s" % (code, answer) for code, answer in answers)


def _read_lines(old, new):
    """The changed row's read evidence as report lines: what only one judge read, what both read with different
    answers, and how many reads both made with the same answer."""
    if not (old.reads or new.reads):
        return ["  reads: none recorded (no read through the revision's `_git_run.run`)"]
    evidence = read_evidence(old, new)
    lines = ["  reads: %d shared, %d differing, %d only before, %d only after"
             % (evidence["shared"], len(evidence["differing"]), len(evidence["only_before"]),
                len(evidence["only_after"]))]
    for item in evidence["differing"][:READS_SHOWN]:
        lines.append("  read differs: %s%s (before %s / after %s)"
                     % (item["read"], " in " + item["cwd"] if item["cwd"] else "",
                        _answers_text(item["before"]), _answers_text(item["after"])))
    for label in ("only_before", "only_after"):
        for item in evidence[label][:READS_SHOWN]:
            lines.append("  read %s: %s%s" % (label.replace("_", " "), item["read"],
                                              " in " + item["cwd"] if item["cwd"] else ""))
    if not (evidence["differing"] or evidence["only_before"] or evidence["only_after"]):
        lines[0] += " (every recorded answer equal: no recorded read separates the two sides)"
    return lines


CD_TARGET = re.compile(r"(?:^|[;&|(\n])\s*cd\s+(?:/[dD]\s+)?(\"[^\"]*\"|'[^']*'|[^\s;&|()]+)")
GIT_C_TARGET = re.compile(r"\bgit\s+-C\s+(\"[^\"]*\"|'[^']*'|[^\s;&|()]+)")
GIT_BASH_DRIVE = re.compile(r"^/([A-Za-z])/")


def absent_targets(call):
    """The literal `cd` and `git -C` targets of a call that are not a directory on today's disk, as written. A
    relative target resolves from the call's recorded cwd; a target with a shell expansion or `-`/`~` is not literal
    and is not checked. A `cd` inside quoted text can match too: the flag is a count of the rows to read, not a
    verdict."""
    found = []
    for match in list(CD_TARGET.finditer(call.command)) + list(GIT_C_TARGET.finditer(call.command)):
        target = match.group(1).strip("\"'")
        if not target or target[0] in "-~" or any(mark in target for mark in "$`%"):
            continue
        path = GIT_BASH_DRIVE.sub(lambda m: "%s:/" % m.group(1), target)
        if call.cwd and not os.path.isabs(path):
            path = os.path.join(call.cwd, path)
        if not os.path.isdir(path):
            found.append(target)
    return found


def _used_index(kind, *results):
    return any(read.index == kind for result in results for read in result.reads)


def _used_live_index(*results):
    return _used_index("live", *results)


def changed_rows(calls, before, after):
    """Each changed row: its call, both results, the call's absent `cd`/`git -C` targets, and whether any recorded
    git read used a live index outside the run-start snapshot."""
    if not (len(calls) == len(before) == len(after)):
        raise ValueError("floor replay: mismatched lengths for calls (%d), before (%d) and after (%d)"
                         % (len(calls), len(before), len(after)))
    return [{"call": call, "old": old, "new": new, "absent": absent_targets(call),
             "live_index": _used_live_index(old, new)}
            for call, old, new in zip(calls, before, after) if _changed(old, new)]


def replay_totals(calls, before, after):
    """The totals as data: call counts, each side's verdict tally, the moves by kind (`reason-only` when the verdict
    held), the calls naming an absent cd or git -C target, and the calls whose recorded git reads read a live index
    or the run-start copy."""
    changed = changed_rows(calls, before, after)
    moves = {}
    for row in changed:
        old, new = row["old"], row["new"]
        key = "%s->%s" % (old.kind, new.kind) if old.kind != new.kind else "reason-only"
        moves[key] = moves.get(key, 0) + 1
    return {"calls": len(calls), "unchanged": len(calls) - len(changed), "changed": len(changed),
            "before": _tally(before), "after": _tally(after), "moves": moves,
            "absent_target": sum(1 for call in calls if absent_targets(call)),
            "live_index_rows": sum(1 for old, new in zip(before, after) if _used_live_index(old, new)),
            "snapshot_index_rows": sum(1 for old, new in zip(before, after) if _used_index("snapshot", old, new))}


def mode_lines(calls):
    """The report's header lines on the mode each call judged in and on the allow rules a judge reads."""
    recorded = Counter(call.mode for call in calls if call.mode)
    shown = ", ".join("%s %d" % (mode, count) for mode, count in sorted(recorded.items())) or "none"
    return ["permission_mode: recorded for %d of %d calls (%s); the other %d judge in %s, the mode sessions run in"
            % (sum(recorded.values()), len(calls), shown, len(calls) - sum(recorded.values()), DEFAULT_MODE),
            "coverage: allow rules in the user's settings (~/.claude, CLAUDE_CONFIG_DIR) are not read by either judge "
            "(its home is a fresh folder and every CLAUDE_* variable but CLAUDE_PROJECT_DIR is removed); the project's "
            "own settings are, from this checkout on both sides"]


def planted_lines():
    """The worktree guard's report header: what the replay planted and what it does not replay."""
    return ["planted: each call is judged as a job in a linked worktree would make it; a call recorded in a linked "
            "worktree, or opening with a cd into one, has it as workdir; else a cwd in the main checkout (or none) maps "
            "under %s, which is not on disk; command text is judged as recorded"
            % Path(WORKTREES, PLANTED_WORKTREE).as_posix(),
            "coverage: no spill dir, brief or declared writes are planted, so a write one of them allowed live reads "
            "as a deny; the guard's Write/Edit/NotebookEdit branch and its deadline are not replayed"]


def header_lines(guard, calls):
    """The report's header lines that depend on which guard judged."""
    if guard == "worktree":
        return planted_lines()
    return [*mode_lines(calls),
            "coverage: launcher-side gates (checks a launcher runs in its own process) are not replayed: each call is "
            "judged by the hook alone, so a deny that moved from the hook into a launcher reads as deny->allow"]


def replay_report(calls, before, after, normalised=None, guard="floor"):
    """The changed rows (both verdicts, reasons and read evidence) and the totals, as text."""
    changed = changed_rows(calls, before, after)
    totals = replay_totals(calls, before, after)
    moves = totals["moves"]
    out = ["normalised: " + "; ".join(normalised if normalised is not None else normalised_facts()),
           *header_lines(guard, calls),
           "calls %d (%d unchanged)" % (totals["calls"], totals["unchanged"]),
           "before: %s" % _render(totals["before"]),
           "after:  %s" % _render(totals["after"]),
           "changed %d: %s" % (totals["changed"], ", ".join("%s %d" % (key, moves[key]) for key in sorted(moves))
                               or "none"),
           "calls naming an absent cd or git -C target: %d (today's disk)" % totals["absent_target"],
           "calls reading a live index: %d" % totals["live_index_rows"],
           "calls reading the run-start index: %d" % totals["snapshot_index_rows"]]
    for index, row in enumerate(changed, 1):
        call, old, new = row["call"], row["old"], row["new"]
        out.append("")
        out.append("--- %d %s->%s  %s" % (index, old.kind, new.kind, call.cwd or "(no cwd)"))
        out.append("$ " + _one_line(call.command))
        out.append("  before: %s %s" % (old.kind, " ".join(old.reason.split())))
        out.append("  after:  %s %s" % (new.kind, " ".join(new.reason.split())))
        out.extend(_read_lines(old, new))
        if row["live_index"]:
            out.append("  index: live (at least one git read resolved outside the run-start snapshot)")
        if row["absent"]:
            out.append("  absent target: %s" % ", ".join(row["absent"]))
    return "\n".join(out)


def main(argv):
    parser = argparse.ArgumentParser(description="Replay this project's Bash calls through a shell guard.")
    parser.add_argument("--guard", choices=sorted(GUARDS), default="floor",
                        help="the guard that judges: the loss floor, or the sidecar worktree guard")
    parser.add_argument("--base", help="revision to judge as the tree before the change (default: HEAD)")
    parser.add_argument("--since", help="keep transcripts modified at or after this revision's commit (default: --base)")
    parser.add_argument("--until", help="drop transcript rows stamped after this ISO time, so a run repeats on the same rows")
    parser.add_argument("--base-tree", help="a prepared `.claude` directory to use instead of --base")
    parser.add_argument("--tree", help="a prepared `.claude` directory to judge as the current tree")
    parser.add_argument("--store", action="append", default=[], help="transcript store (repeatable; replaces discovery)")
    parser.add_argument("--newest", type=int, help="keep only the N newest transcripts of each store")
    parser.add_argument("--limit", type=int, help="judge only the first N calls")
    parser.add_argument("--match", help="judge only the calls whose command this regular expression finds")
    parser.add_argument("--json", help="write the changed rows and totals as JSON to this path")
    parser.add_argument("--session-evidence", action="store_true",
                        help="send each call's transcript and session id; a check that reads the live session's "
                             "state then answers from replay-time state, so the default omits them and both sides "
                             "fail closed alike")
    parser.add_argument("--plant", metavar="PATH",
                        help="the plant module the parent resolved (--judge children only)")
    parser.add_argument("--judge", metavar="TREE", help="judge calls as JSON lines on stdin with TREE's guard")
    args = parser.parse_args(argv)
    if args.judge:
        judge_stream(args.judge, args.plant, args.guard)
        return 0
    if args.guard == "worktree" and args.session_evidence:
        parser.error("--session-evidence is the floor's: the worktree guard reads no session")
    root = Path(harness_root())
    stores = args.store or transcript_stores(root)
    since = args.since or args.base
    if args.until and _when(args.until) is None:
        sys.exit("floor replay: --until %r is not an ISO time" % args.until)
    head = resolve_rev(root, "HEAD")
    base_sha = None if args.base_tree else resolve_rev(root, args.base or "HEAD")
    since_sha = resolve_rev(root, since) if since else None
    extraction = extract(stores, args.newest, commit_time(root, since_sha) if since_sha else None, args.until)
    calls = extraction.calls[:args.limit] if args.limit else extraction.calls
    scope = ""
    if args.match:
        pattern = re.compile(args.match)
        kept = [call for call in calls if pattern.search(call.command)]
        scope = " (%d calls matching /%s/ of %d)" % (len(kept), args.match, len(calls))
        calls = kept
    if args.guard == "worktree":
        found = len(calls)
        calls = in_worktree(calls, root)
        scope += " (%d distinct by command, cwd and workdir of %d)" % (len(calls), found)
    created = None if args.base_tree else revision_tree(root, base_sha)
    base_tree = Path(args.base_tree).resolve() if args.base_tree else created
    tree = Path(args.tree).resolve() if args.tree else Path(root) / ".claude"
    print("floor replay: %d calls%s from %d stores read (%s); %s; newest row %s; before %s, after %s"
          % (len(calls), scope, extraction.stores_read, ", ".join(extraction.read), _skipped_line(extraction.skipped),
             extraction.newest, base_tree, tree), flush=True)
    try:
        with run_fixture(2) as fixture:
            before, after = judge_trees([base_tree, tree], calls, args.session_evidence, fixture, args.guard)
    finally:
        if created:
            shutil.rmtree(created.parent, ignore_errors=True)  # the temp folder `revision_tree` made, not only its .claude
    facts = normalised_facts(root, fixture=fixture)
    report = replay_report(calls, before, after, facts, args.guard)
    print(report)
    if args.json:
        Path(args.json).write_text(json.dumps({
            "stores_requested": extraction.requested, "stores_scanned": extraction.read, "base": base_sha or str(base_tree), "head": head,
            "since": since_sha, "until": args.until, "match": args.match, "newest_row": extraction.newest, "tree": str(tree),
            "calls": len(calls), "stores_read": extraction.stores_read, "skipped": extraction.skipped,
            "normalised": list(facts), "guard": args.guard,
            **({"permission_mode": mode_lines(calls)} if args.guard == "floor" else {"planted": planted_lines()}),
            "denies": [{"command": call.command, "cwd": call.cwd, "transcript": call.transcript,
                        "absent": absent_targets(call), "kind": result.kind, "reason": result.reason}
                       for call, result in zip(calls, after) if result.kind in ("deny", "crash")],
            "totals": replay_totals(calls, before, after),
            "changed": [{"command": row["call"].command, "cwd": row["call"].cwd,
                         "transcript": row["call"].transcript, "absent": row["absent"],
                         "live_index": row["live_index"],
                         "reads": read_evidence(row["old"], row["new"]),
                         "before": {"kind": row["old"].kind, "reason": row["old"].reason},
                         "after": {"kind": row["new"].kind, "reason": row["new"].reason}}
                        for row in changed_rows(calls, before, after)]},
        ) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
