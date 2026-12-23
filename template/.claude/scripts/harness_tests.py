#!/usr/bin/env python3
"""Run harness proofs.

    python3 .claude/scripts/harness_tests.py --proofs-for PATH [PATH ...]
    python3 .claude/scripts/harness_tests.py --for PATH [PATH ...] [--own-for PATH [PATH ...]]
    python3 .claude/scripts/harness_tests.py --range A..B
    python3 .claude/scripts/harness_tests.py --tiers [--json]

Picked proofs run once under pytest, admitted through `tools/machine_slots.py`: exit 0 green, 1 a red, 2 a pass
that reached no verdict (missing coverage, never green). A red also prints `harness_tests: red <path>: blocked by
<proofs>` for each named path it is bound to.

`range_selection(repo, start, end)` is the main check's land selection over a revision range: the `--proofs-for`
binding of the changed paths and nothing wider. An indirect break is the nightly full pass's to show. `--range A..B`
runs that selection here, for a project with no main check. --tiers is read-only: one row per proof with its recorded
seconds, budget tier and trigger.

A base copy is a file whose `baseline.lock.json` row is `tracked`: the shared base proved it before it shipped. The
proofs this project holds itself (any other row, or none) are the ones only it can run, so `--own-for` picks those
alone: what a `baseline_sync.py pull` owes on the copies it wrote. `range_selection` asks the same of a changed base
copy unless the `proof_skip_base_copies` adaptation key is false, as it is in the project that authors the base.
"""

from contextlib import contextmanager
import posixpath
import json
import os
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_CLAUDE_DIR = os.path.dirname(_SCRIPTS_DIR)
REPO_ROOT = os.path.dirname(_CLAUDE_DIR)

if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
sys.path.insert(0, os.path.join(_CLAUDE_DIR, "hooks"))
from _hook_state import read_json_salvage, HARNESS_DIRS as DIRS, SETUP_SURFACE_FILES as SURFACES, \
    is_harness_code as _is_code  # noqa: E402
import _git_run  # noqa: E402

sys.path.insert(0, os.path.join(_CLAUDE_DIR, "tools"))
import adaptation  # noqa: E402
import baseline_rows  # noqa: E402
import machine_slots as _slot_pool  # noqa: E402
from _proof_runner import attempt as _attempt, catalog as _catalog, \
    deadline as _proof_deadline  # noqa: E402
from _proof_runner.passes import alone_seconds, pytest_pass, write_targets  # noqa: E402


# These start empty: rows come from the adopted layers' `adaptation.<layer>.defaults.json` (a shipped proof's
# rows), then the project's `adaptation.json` (its own proofs' rows) -- never from editing these dicts directly.
HEAVY = {}
DURATIONS_PATH = None


def durations_path():
    """The recorded passes: the file the pytest bridge writes, shared by every checkout of the repository."""
    return _proof_deadline.durations_path(_CLAUDE_DIR, DURATIONS_PATH)


def _merge_adaptation_proof_config(claude_dir=_CLAUDE_DIR) -> None:
    """Merge `claude_dir`'s adaptation values (the layer defaults, then `adaptation.json`): `proof_heavy` into `HEAVY`. A `proof_corpus` value that is not a list of paths is skipped with one stderr line; `proof_heavy` values are reasons and need no
    further validation. `proof_bindings` fills `PROOF_BINDINGS`; `proof_corpus` fills `PROOF_CORPUS`."""
    policy = _catalog.Policy.read_worktree(claude_dir)
    HEAVY.update(policy.heavy)
    PROOF_CORPUS.update(policy.corpus)
    PROOF_BINDINGS.update(policy.declared)


@contextmanager
def _policy_from(claude_dir):
    """Proof policy read from `claude_dir` alone for the block, then the policy loaded before it."""
    tables = (HEAVY, PROOF_BINDINGS, PROOF_CORPUS)
    saved = [dict(t) for t in tables]
    for table in tables:
        table.clear()
    _merge_adaptation_proof_config(claude_dir)
    try:
        yield
    finally:
        for table, before in zip(tables, saved):
            table.clear()
            table.update(before)


# {input repo-relpath: [proof basename, ...]}. A declared input binds these proofs beside those its name and imports bind.
PROOF_BINDINGS = {}

# {proof basename: paths it reads (`_catalog.in_corpus`)}, a project's own entries beside the catalog's `CORPUS`.
PROOF_CORPUS = {}


_merge_adaptation_proof_config()

discover = _catalog.discover


# What `git rev-parse --local-env-vars` printed on git 2.x; used only when git cannot answer.
_GIT_LOCAL_ENV_FALLBACK = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
)


def git_local_env_vars():
    """Git's own list of repository-local environment variables (`git rev-parse
    --local-env-vars`), or `_GIT_LOCAL_ENV_FALLBACK` when git cannot answer. Asked once per git binary across
    this process and its children (`_git_run.local_env_vars`), not once per process that imports the runner."""
    return _git_run.local_env_vars(env={name: None for name in _GIT_LOCAL_ENV_FALLBACK}) or _GIT_LOCAL_ENV_FALLBACK


GIT_REPO_ENV = git_local_env_vars()
_remove_temp_root = _attempt._remove_temp_root


_TIMEOUT_SEC = _attempt.DEFAULT_TIMEOUT  # every proof's one time limit, which only ends a proof that never finishes


def run_proof(path, timeout=None, root=None, *, typed=False, shard=None, shards=None, usage=None,
              lanes=None):
    """(status, seconds, detail), or the typed `AttemptResult` with `typed=True`: `_proof_runner.attempt.run_proof`
    under the one time limit when the caller names none. `usage`, when a dict, asks the attempt to fill it with the
    proof's counted processes and CPU; `lanes` caps how many shard children run at once."""
    if timeout is None:
        timeout = _TIMEOUT_SEC
    return _attempt.run_proof(path, timeout, root, typed=typed, shard=shard, shards=shards,
                              usage=usage, lanes=lanes)


def _git(repo_root, args):
    """Raise on any git failure, so a failed enumeration never reads as an empty one."""
    result = _git_run.run(args, cwd=repo_root, timeout=None)
    if result.returncode != 0:
        raise RuntimeError("git %s failed in %s: %s"
                           % (args[0], repo_root, result.stderr.decode("utf-8", "replace").strip()))
    return result.stdout.decode("utf-8", "replace")


_norm = _catalog.norm


def _open_catalog(repo_root, proofs=None, view=None):
    """The catalog over `repo_root`; `view` shares one worktree listing with a caller that already holds it."""
    view = view or _catalog.View.worktree(repo_root)
    policy = _catalog.Policy(HEAVY, PROOF_BINDINGS, PROOF_CORPUS)
    ids = None if proofs is None else [_norm(os.path.relpath(p, repo_root)) for p in proofs]
    catalog = _catalog.Catalog.open(view, policy, proofs=ids)
    catalog.sources.parse_code = _code_text
    return catalog


def _full_bindings(catalog, obligations):
    return {rel: [catalog.view.full(p) for p in proofs] for rel, proofs in obligations.items()}


def bindings(repo_root, touched, proofs=None):
    return _full_bindings(c := _open_catalog(repo_root, proofs), c.bindings(touched))


def select_for(repo_root, touched, proofs=None, view=None):
    return _open_catalog(repo_root, proofs, view).full_selection(touched)


def select_each(repo_root, paths):
    """`{path: its own selection}` over one reading of the tree, for a caller that asks about many paths."""
    catalog = _open_catalog(repo_root)
    return {path: catalog.full_selection([path]) for path in paths}


def _local_paths(repo_root, rev, paths):
    """`paths` that are no base copy by the baseline lock at `rev`, or on disk when `rev` is None: all of them when no
    lock parses there."""
    try:
        if rev is None:
            with open(os.path.join(repo_root, ".claude", "baseline.lock.json"), encoding="utf-8") as fh:
                lock = json.load(fh)
        else:
            lock = json.loads(_git(repo_root, ["show", "%s:./.claude/baseline.lock.json" % rev]))
    except (OSError, RuntimeError, ValueError):
        return paths
    if not isinstance(lock, dict):
        return paths
    return [path for path in paths if baseline_rows.row_status(lock, path) != "tracked"]


def range_selection(repo_root, start, end, also=()):
    """The main check's land pass over the commits `start..end`, decided on the checkout of `end` at `repo_root`:
    `{pass, proofs, battery, changed, why, skipped}`, the full passes' record shape plus the bound proofs a base copy
    did not pick (`pass` is `range`, `why` empty).
    `proofs` is the selection `--proofs-for` makes for the changed paths, plus the proofs `also` names by file name
    (the main check's open rows). `battery` counts the proofs a whole-tree pass runs; heavy ones skip
    in both."""
    claude_dir = os.path.join(repo_root, ".claude")
    with _policy_from(claude_dir):
        changed = [p for p in _git(repo_root, ["diff", "--name-only", "--no-renames", "--relative", "-z", start, end])
                   .split("\0") if p]
        catalog = _open_catalog(repo_root)
        battery = [p for p in catalog.proofs + catalog.floor if p.rsplit("/", 1)[-1] not in HEAVY]
        bound = set(catalog.select(changed).proofs)
        chosen = set(bound)
        if adaptation.get(claude_dir, "proof_skip_base_copies"):
            chosen = (set(catalog.select(_local_paths(repo_root, end, changed)).proofs)
                      | set(_local_paths(repo_root, end, sorted(bound))))
        names = set(also)
        chosen.update(p for p in battery if p.rsplit("/", 1)[-1] in names)
        return {"pass": "range", "proofs": [p for p in battery if p in chosen], "battery": len(battery),
                "changed": len(changed), "why": [], "skipped": [p for p in battery if p in bound and p not in chosen]}


def tiers(repo_root):
    inputs = _git(repo_root, ["ls-files", "-z", "-c", "-o", "--exclude-standard", "--", *DIRS]).split("\0")
    inputs = [rel for rel in inputs if rel and _is_code(rel)] + [rel for rel in SURFACES
                                                               if os.path.isfile(os.path.join(repo_root, rel))]
    return _open_catalog(repo_root).tiers(inputs, read_json_salvage(durations_path()))


def format_tiers(rows):
    lines = ["%-48s %9s %-10s %-8s %s" % ("proof", "seconds", "budget", "runs", "trigger")]
    for row in rows:
        trig = row["trigger"]
        trigger = "%d: %s" % (trig["count"], ", ".join(trig["examples"])) if trig["count"] else "none"
        flag = ("  [%s]" % ", ".join(row["flags"])) if row["flags"] else ""
        lines.append("%-48s %9s %-10s %-8s %s%s" % (row["proof"], row["seconds"], row["budget"], row["runs"],
                                                    trigger, flag))
    return "\n".join(lines)


_code_text = _catalog.code_text


def _named_proof(root, name):
    """`(repository path, None)` of the one proof under `.claude/tests` whose file name is `name`, else `(None, why)`:
    no proof holds it, or several do. The one resolver of a bare proof name (a main-check row's `name`) for `--also`
    and `--proofs-for`."""
    held = _open_catalog(root).named(name)
    if len(held) == 1:
        return held[0], None
    return None, ("no proof named %s under .claude/tests" % name if not held else
                  "%s names several proofs (%s); pass a path" % (name, ", ".join(held)))


def _proof_paths(repo_root, names):
    """`names` with each bare proof file name (a main-check row's `name`) replaced by its repository path, since a
    selection matches paths: a bare name selects only the proofs that mention it, never the proof itself. A name with a
    directory, or a file at the repository root, is a path already. A name no proof or several proofs hold prints why
    and returns None: a run that selects some other proof reads as green on a red proof that never ran."""
    found = []
    for name in names:
        if "/" in name.replace("\\", "/") or os.path.isfile(os.path.join(repo_root, name)):
            found.append(name)
            continue
        path, why = _named_proof(repo_root, name)
        if path is None:
            print("harness_tests: " + why)
            return None
        found.append(path)
    return found


def build_parser():
    return _catalog.build_parser(REPO_ROOT)


def _take(exclusive, count=1, split=None):
    return _slot_pool.take(exclusive, count, notice=True, split=split)


def _default_launch(job):
    """`run_proof` looked up here, so a proof that plants it at module level still intercepts."""
    return run_proof(job.proof, job.timeout, job.root, typed=True, shards=job.shards,
                     usage=job.usage, lanes=job.lanes)


def _run_context(*, root):
    """What `_proof_runner.attempt.run` needs to run one proof alone, for `baseline_sync`'s judge and `proof_cost`."""
    return _attempt.RunContext(
        root=root, take=_take, release=_slot_pool.release_all, slot_error=_slot_pool.SlotStoreError,
        launch=_default_launch)


def _red_proofs(junit):
    """The proof file names with a failing or erroring case in `junit`."""
    try:
        cases = ElementTree.parse(junit).iter("testcase")
    except (OSError, ElementTree.ParseError):
        return set()
    return {posixpath.basename((case.get("file") or "").replace("\\", "/")) or case.get("name") or "?" for case in cases
            if case.find("failure") is not None or case.find("error") is not None}


def _run_proofs(repo_root, proofs, obligations=None):
    """Runs `proofs` (paths in `repo_root`) once under pytest, admitted through `machine_slots.py`, and returns the
    exit code: 0 green, 1 a red, 2 a pass that reached no verdict. A red names each path of `obligations`
    ({changed path: its proofs}) that it blocks, which `baseline_sync.py pull` reads."""
    _proof_deadline.keep_awake()
    rels = [_norm(os.path.relpath(path, repo_root)) for path in proofs]
    items = sum(_attempt.shard_count(path, repo_root) for path in proofs)
    workers = 1 if _slot_pool.inherited() else max(1, min(items, _slot_pool.capacity()))
    # A proof's own nested run would collect as plain pytest under the outer proof's marker.
    env = {name: value for name, value in os.environ.items() if name != "HARNESS_PROOF_TIMEOUT_S"}
    with tempfile.TemporaryDirectory(prefix="harness_run_", ignore_cleanup_errors=True) as folder:
        write_targets(folder, rels)
        command, junit = pytest_pass(folder, str(workers), rels)
        # --harness-all: a picked proof runs, heavy or not.
        command = command + ["--harness-all"]
        print("harness_tests: %d proof(s): %s" % (len(rels), " ".join(command)), flush=True)
        alone = alone_seconds(os.path.join(repo_root, ".claude"), rels)
        patience = [] if alone is None else ["--alone-after", str(alone)]
        code = subprocess.run([sys.executable, os.path.join(_CLAUDE_DIR, "tools", "machine_slots.py"),
                               "run", *patience, "--", *command], cwd=repo_root, env=env).returncode
        red = _red_proofs(junit)
    for path, bound in (obligations or {}).items():
        blocked = sorted(red & {posixpath.basename(proof) for proof in bound})
        if blocked:
            print("harness_tests: red %s: blocked by %s" % (path, ", ".join(blocked)))
    return code if code in (0, 1) else 2


def main(argv=None):
    parser = build_parser()
    args, unknown = parser.parse_known_args(argv)
    for flag in (arg.split("=", 1)[0] for arg in unknown):
        if flag in _catalog.RETIRED_FLAGS:
            print("harness_tests: %s is retired: %s" % (flag, _catalog.RETIRED_FLAGS[flag]))
            return 2
    if unknown:
        parser.error("unrecognized arguments: %s" % " ".join(unknown))
    if args.json and not args.tiers:
        parser.error("--json requires --tiers")
    if args.tiers:
        rows = tiers(args.repo)
        print(json.dumps(rows, indent=2) if args.json else format_tiers(rows))
        return 0
    repo = os.path.abspath(args.repo)
    if args.range:
        start, sep, end = args.range.partition("..")
        if not (start and sep and end):
            parser.error("--range takes A..B")
        chosen = range_selection(repo, start, end)["proofs"]
        if not chosen:
            print("harness_tests: no proof is bound to %s" % args.range)
            return 0
        return _run_proofs(repo, [os.path.join(repo, *rel.split("/")) for rel in chosen])
    named = args.proofs_for_paths or args.for_paths or []
    if not (named or args.own_for_paths):
        parser.error("name a mode: --proofs-for, --own-for, --range or --tiers")
    paths = _proof_paths(repo, named)
    if paths is None:
        return 2
    with _policy_from(os.path.join(repo, ".claude")):
        catalog = _open_catalog(repo)
        obligations = dict(catalog.select(paths).obligations)
        if paths and not any(obligations.values()):
            print("harness_tests: no proof is bound to %s" % ", ".join(paths))
            return 1
        copies = catalog.select(args.own_for_paths or [])
        own = set(_local_paths(repo, None, copies.proofs))
        for path, proofs in copies.obligations.items():
            obligations[path] = [p for p in proofs if p in own or p in obligations.get(path, ())]
    bound = {p for proofs in obligations.values() for p in proofs}
    if not bound:
        print("harness_tests: this project holds no proof of its own for the %d path(s)" % len(args.own_for_paths))
        return 0
    return _run_proofs(repo, [catalog.view.full(p) for p in catalog.proofs + catalog.floor if p in bound], obligations)


if __name__ == "__main__":
    sys.exit(main())
