#!/usr/bin/env python3
"""Shared reader for `.claude/skills/project_subsystems/adaptation.json` (Design Doc §8,
plan `sync-baseline-v2.md`).

`SKILL.md` in the same folder holds the canonical subsystem registry; this file holds the
other adaptation tables the design routes through `project_subsystems` -- read-only commands,
watched submodules, high-risk prompt patterns, drive commands, teardown helpers, the test
root, the Integration quarantine filter, memory domains, paired repos, the rule file each one's commit path follows (`paired_repo_rules`), content domains and
scopes, structure exceptions, PR domains, content nouns, the work-triage tag registry
(`sensitivity_tags`, read by `tools/triage.py`), the citation checker's code extensions and
vocabulary words (`source_extensions`, `symbol_stopwords`, read by `tools/verify_doc_citations.py`), the review mandate catalog and
ledger catalog and path scope (`review_mandates`, read by `tools/review_ledger.py`; `review_scope`, read by `tools/pr_scripted_checks.py`), the proof runner's excluded/timeout tables and shard counts (`proof_shards`, {proof: count}, read by the runner and
the bridge), the directories a project proof scans whole (`proof_corpus`, {proof: [dir, ...]}), the proofs a file binds
(`proof_bindings`, {repo path: [proof name, ...]}, read by the runner's catalog; a row for a shipped file and a shipped proof
belongs in the defaults of the higher of their layers, because `adaptation.json` never ships), the absolute document roots the project reads outside the repo (`doc_roots`, re-injected after compaction by `hooks/compact_directive_anchor.py`), the key prefix a registry's lens headings share (`lens_prefixes`, {registry: prefix}, read by `tools/lens.py`; a registry with no row keeps its literal prefix, and review's literal is empty, so it takes every heading), the doctrine files a project attaches to a lens beyond its header `preload:` lines (`lens_preloads`, {lens key: [path relative to `.claude/`]}, read by `tools/lens.py`). The baseline tracks only this file's default seed (manifest `sync: seed`);
each consumer's copy is `local` and never published.

Framework data the shipped tools need lives beside it in `adaptation.<layer>.defaults.json`
(`pure`, `coding`, `godot`; manifest `sync: auto`, so a pull delivers it to every consumer that adopted
the layer). `load()` reads `DEFAULTS`, then each defaults file present on disk in that layer order, then
`adaptation.json`: a list is the earlier files' items followed by the later file's with exact
duplicates dropped, a dict merges key by key by these same rules (so a list nested in a dict key, such
as a `lens_preloads` entry, also unions, and a project cannot drop a defaults item), and a scalar takes
the last file that sets it. The godot defaults file holds `index_prebuild` (`list[str]`, default `[]`), the
commands `/reindex_search` Step 3 runs. Command line:
  - `python3 .claude/tools/adaptation.py get <key>` prints a list one item per line, a dict as one JSON
    line and a scalar as is; an unknown key exits 2. A dotted `<key>.<entry>` reads one entry of a dict key
    (`pr_pipeline.gate`); an entry the dict lacks exits 2. A candidate file that is unparseable, not a JSON
    object, or wrong-typed for a key it carries makes `get` and `run` exit 1 after naming it on stderr: these
    two verbs are a boundary read, where an unreadable answer must not read as the default.
  - `python3 .claude/tools/adaptation.py vault dir|relative` prints the project's vault folder (absolute, or relative
    to the vault root) with `/` separators; exit 1 when the lock names no vault root or project.
  - `python3 .claude/tools/adaptation.py plugin <name>` prints `state:`, `root:` and `error:` lines for one
    plugin; exit 1 when it is unreadable.
  - `python3 .claude/tools/adaptation.py run <key>` runs each entry of a list key once from the repo
    root as an argv list (`shlex.split`, no shell), prints each command's output, reports a failing
    entry and continues, and exits 0; a non-list key exits 2.

Two contracts share this loader:
  - advisory hook/script consumers (every row below except `classify`/`compose`/`publish`)
    want the lenient behavior `load()` gives: an absent file or key silently returns the
    default, and a malformed file or a known key of the wrong type returns the default plus
    one stderr line naming the file (per-VALUE validation -- an individual list/dict entry
    that fails its own shape check -- is each consumer's own job, since the shape differs
    per key). The `get` and `run` verbs refuse (exit 1) instead, because their readers sit on a boundary
    where a defaulted answer is indistinguishable from a broken file;
  - `baseline_sync.py`'s `classify`, `compose` and `publish` enforce the harder contract
    directly (exit 1, naming the key) when the lock exists and the file or the `subsystems`
    YAML block is absent, unparseable, or a known key is wrong-typed; they do not call
    `load()` for that check, because a hook must never block and these three must.

`plugins` maps a plugin name to its checkout root (relative: against the checkout holding this file; default
`{}`). `plugin()` reads `<root>/.claude/plugin.<name>.json` on each call and answers `absent` (no `plugins` key
for the name, or a missing root that `workstation_profile.py record` found not installed on this machine), `unreadable` (the root, registration, schema, a required key or the entry file is bad) or
`ready`; `plugin_entry()` loads a ready plugin's entry module by path, after naming the running checkout in
`HARNESS_CORE_ROOT`. `ENTRY_CALLS` is each plugin's declared entry calls ({plugin: {call: [parameter names]}}), the
one list the core's consumers, their proofs and the plugin's own contract proof read. The registration's
`sidecar_hooks` are the launcher's hook rows for that plugin's kinds (a row's `timeout` in seconds, default 10: a floor
guard sets a long one, because the client runs the call of a hook that it cancels), `measurement_workflows` the workflow names
`orchestration_metrics.py` skips, `core_source` and `core_commit` the checkout and commit the plugin's `core_root` was
built from, and `usage_markers` the folder-name fragments `usage_report.py` credits to `bench`.
`adaptation.py plugin <name>` prints the state, root and error.
`vault_project_dir` is where the project's agent-facing vault folder (worklog, `TODO/Overnight`, documentation) sits under the
lock's `VAULT_ROOT`: a relative path whose `{project}` word becomes the lock's `PROJECT_NAME`. Every reader of that
folder resolves it here and holds no copy of the layout: `vault_project_dir()` is the absolute path, `vault_project_rel()`
the relative form for a reader that joins its own vault root (`--vault`), `vault_root()` the lock's `VAULT_ROOT`, and
`adaptation.py vault dir|relative` prints the first two for a shell script. A project whose vault is laid out
differently sets the key.
`rigor_defaults` maps project classes to path globs and levels, read by `tools/triage.py`.
`land_prefix` is the branch prefix whose pushes a project's land runner integrates and fast-forwards onto the
default branch, with no proof run (empty: no runner), read by `/commit_push` step 6.
`main_check` names the workflow that proves the default branch after each push (empty: the project has none).
`land_watch` is the command `/commit_push` step 6 starts after a land push to wait on the land and report it
(`<land branch>` and `<pushed sha>` filled in; empty: no watcher).
`job_wake` is a command whose `<run>` word is the run folder a finished job wrote into: `tools/watch_records.py` and
`hooks/sidecar_watch_rearm.py` print its output under the job's wake (empty: no command, no lines).
`launch_refusal` is a command whose `<jobs>` word is a JSON file `{"jobs": [...]}` of a launch's jobs: `tools/sidecar_fanout.py`
refuses the launch and `tools/dispatch_size.py`'s preflight prints `preflight: unmet:` with the text it prints on stdout
under exit 1; exit 0 is no refusal and any other end is a failed command (the launch refuses, the preflight says `not
checked`) (empty: no refusal).
`gate_cadence` is a job's cadence table; `tools/gate_cadence.py` owns its shape and validator, and a malformed
table fails `get gate_cadence` (exit 1).
`areas` is the ordered list of `[area, path prefix]` rows the census reads for size by area (`tools/mechanism_census.py`): a file
takes the row whose prefix is longest among those that start its path, and a file no row matches counts as unassigned (empty: every file is unassigned).
`documentation` says which vault folder documents which source, and what needs no page; `tools/doc_sync.py` owns its shape
(empty: one folder, `Documentation` in the project's vault folder, for the whole project).
`ungated_test_dirs` is {top-level `Tests/<X>/` directory: the rationale for leaving it out of the regression gate},
read by `hooks/test_suite_gate_coverage_guard.py` (empty: every directory must be gated; an entry whose rationale is
not a non-empty string is no exclusion).
`drift_scan` is the config of `tools/drift_scan.py` ({sources, consumers, min_length, ignore}; empty: not configured).
`declared_logins` lists extra Claude config directories (beyond `~/.claude` and `CLAUDE_CONFIG_DIR`) that
`tools/_logins.py` includes in core login and transcript discovery even when no provider registry is installed
(empty: none).
`login_provider` is an optional plugin module path relative to `.claude/` (`tools/_logins.py` adds the seat
logins its `login_dirs()` returns to the core logins, which always come first; empty: core logins and
`declared_logins` only).

`pr_pipeline` holds the project steps of the shared batch PR loop (`commands/pr_pipeline.md`): one list per hook point
(`discover`, `sync`, `pre_review`, `waive`, `post_review`, `gate`, `checklist`, `pre_merge`, `post_merge`), each entry a
command line or a `/command` name; the command reads a point with `get pr_pipeline.<point>`. A point holding a blank or
non-string entry, and an unknown point, is dropped with one stderr line, and every point is present after `load()`,
empty by default.

`post_pull` lists the project steps `/clean_pull` runs after its pull, the same entry form as a hook point (a shell
command line or a `/command` name); `{pre_pull}` stands for the HEAD SHA the command recorded before pulling. The
command reads it with `get post_pull`. A list holding a blank or non-string entry is dropped whole with one stderr
line; empty by default.

`pr_ready` lists the project steps `/pr_ready` runs after its Step 0 snapshot and before its lens panel, in the same entry
form and with the same validation as `post_pull`; `{base}` and `{head}` stand for the range's refs. The command reads it
with `get pr_ready`. Empty by default.

`load()` ignores an unknown top-level key, because other readers read their own keys from the same file
(`gate_guards`, `usage_reset`, `land_refresh`); the `gate_cadence` table rejects its own unknown keys (`tools/gate_cadence.py`).
A key a reader stopped reading is a row of `RETIRED_KEYS` ({path, replacement}; `memory_domains[].triggers`
is a key inside each row of a list), and `retired_keys(data)` returns one line per such key present in a project's
`adaptation.json`: where it is and what replaces it. `baseline_sync.py compose` prints those lines and `compose --check`
exits 1 on them, the step a consumer runs after every pull. Retiring the next key is one row and its case in
`tests/test_adaptation.py`.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

DEFAULTS: dict = {
    "read_only_commands": [],
    "git_submodules": [],
    "teardown_helpers": [],
    "tests_root": "Tests",
    "test_quarantine_filter": "",
    "ungated_test_dirs": {},
    "memory_domains": [],
    "paired_repos": [],
    "paired_repo_rules": {},
    "content_domains": [],
    "structure_exceptions": [],
    "pr_domains": [],
    "content_nouns": [],
    "proof_heavy": {},
    "proof_shards": {},
    "proof_quarantine": {},
    "proof_skip_base_copies": True,
    "proof_corpus": {},
    "proof_bindings": {},
    "review_mandates": {},
    "review_scope": {},
    "sensitivity_tags": [],
    "source_extensions": [],
    "symbol_stopwords": [],
    "doc_roots": [],
    "documentation": {},
    "vault_project_dir": "DevProjects/{project}/Claude",
    "areas": [],
    "plugins": {},
    "lens_prefixes": {},
    "command_validation": {},
    "lens_preloads": {},
    "index_prebuild": [],
    "land_prefix": "",
    "main_check": "",
    "land_watch": "",
    "job_wake": "",
    "launch_refusal": "",
    "gate_cadence": {"slice": [], "merge": [], "close": []},
    "drift_scan": {},
    "declared_logins": [],
    "login_provider": "",
    "pr_pipeline": {"discover": [], "sync": [], "pre_review": [], "waive": [], "post_review": [],
                    "gate": [], "checklist": [], "pre_merge": [], "post_merge": []},
    "post_pull": [],
    "pr_ready": [],
    "rigor_defaults": {
        "harness": {"paths": [".claude/**"], "level": "normal"},
        "side-tools": {"paths": ["tools/**", "scripts/**", ".claude/tools/**", ".claude/scripts/**"], "level": "light"},
    },
}
PIPELINE_POINTS = tuple(DEFAULTS["pr_pipeline"])

# Expected Python type for each known key. `bool` is excluded from `list`/`dict` checks
# below because `isinstance(True, int)` and friends can otherwise slip a bool past a
# scalar check that never applies here, but the guard costs nothing to state.
_TYPES: dict = {
    "read_only_commands": list,
    "git_submodules": list,
    "teardown_helpers": list,
    "tests_root": str,
    "test_quarantine_filter": str,
    "ungated_test_dirs": dict,
    "memory_domains": list,
    "paired_repos": list,
    "paired_repo_rules": dict,
    "content_domains": list,
    "structure_exceptions": list,
    "pr_domains": list,
    "content_nouns": list,
    "proof_heavy": dict,
    "proof_shards": dict,
    "proof_quarantine": dict,
    "proof_skip_base_copies": bool,
    "proof_corpus": dict,
    "proof_bindings": dict,
    "review_mandates": dict,
    "review_scope": dict,
    "sensitivity_tags": list,
    "source_extensions": list,
    "symbol_stopwords": list,
    "doc_roots": list,
    "documentation": dict,
    "vault_project_dir": str,
    "areas": list,
    "plugins": dict,
    "lens_prefixes": dict,
    "command_validation": dict,
    "lens_preloads": dict,
    "index_prebuild": list,
    "land_prefix": str,
    "main_check": str,
    "land_watch": str,
    "job_wake": str,
    "launch_refusal": str,
    "gate_cadence": dict,
    "drift_scan": dict,
    "declared_logins": list,
    "login_provider": str,
    "pr_pipeline": dict,
    "post_pull": list,
    "pr_ready": list,
    "rigor_defaults": dict,
}


def adaptation_path(claude_dir) -> Path:
    """`<claude_dir>/skills/project_subsystems/adaptation.json`."""
    return Path(claude_dir) / "skills" / "project_subsystems" / "adaptation.json"


_CACHE: dict = {}
_PROBLEMS: dict = {}

LAYER_ORDER = ("pure", "coding", "godot")  # keep in step with baseline_compose.settings_overlay_files; generalize that walk when a third consumer appears


def adaptation_files(claude_dir, through_layer=None) -> list:
    """Candidate files in read order: each layer's defaults file, then `adaptation.json`. With `through_layer`,
    only the defaults of that layer and the layers below it: the rows that ship to a consumer of that layer,
    never this project's `adaptation.json`."""
    skill_dir = Path(claude_dir) / "skills" / "project_subsystems"
    if through_layer is not None:
        return [skill_dir / f"adaptation.{layer}.defaults.json"
                for layer in LAYER_ORDER[:LAYER_ORDER.index(through_layer) + 1]]
    return [skill_dir / f"adaptation.{layer}.defaults.json" for layer in LAYER_ORDER] + [adaptation_path(claude_dir)]


def _stat_key(path: Path):
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), None, None)


def load(claude_dir, problems=None, through_layer=None) -> dict:
    """Every known key at its default, overridden by the layer defaults files and `adaptation.json`
    that are present and parseable, merged in read order (module docstring). An absent file
    contributes nothing, silently. An unparseable file, non-object root, or a known key of the wrong
    type contributes nothing for the affected key(s) plus one stderr line each, naming the file; the
    same lines go into `problems` when the caller passes a list, so a boundary read can refuse.
    Unknown keys are ignored; `retired_keys` names the retired ones.

    Cached per (path, mtime, size) of every candidate file so a process that reads several keys via
    `get()` re-parses the files and re-prints a malformed-value warning once, not once per key
    requested; a rewritten, added or removed file invalidates the cache and reloads.

    `through_layer` reads only what ships to a consumer of that layer (`adaptation_files`)."""
    files = adaptation_files(claude_dir, through_layer)
    cache_key = tuple(_stat_key(path) for path in files)
    if cache_key not in _CACHE:
        found: list = []
        result = merge(_read_file(path, found) for path in files)
        _CACHE[cache_key] = dict(result)
        _PROBLEMS[cache_key] = found
    if problems is not None:
        problems.extend(_PROBLEMS[cache_key])
    return dict(_CACHE[cache_key])


def merge(per_file) -> dict:
    """Every known key at its default, overridden by each file's `parse_values` result in read order (module
    docstring). A reader of the files at a revision passes their values here, so it merges as `load()` does."""
    result = dict(DEFAULTS)
    seen: dict = {}
    for values in per_file:
        for key, value in values.items():
            seen[key] = _merge_value(seen[key], value) if key in seen else value
    result.update(seen)
    if "pr_pipeline" in seen:
        result["pr_pipeline"] = {point: list(seen["pr_pipeline"].get(point, [])) for point in PIPELINE_POINTS}
    return result


# `path` is a key path; `name[]` walks each row of a list.
RETIRED_KEYS: list = [
    {"path": "proof_excluded",
     "replacement": "delete it: every proof is picked by a normal run; delete a proof not worth running, or name a "
                    "scheduled one in proof_heavy"},
    {"path": "content_scopes",
     "replacement": "delete it: its only reader, the playtest checklist's section merge, was removed"},
    {"path": "gate_cadence.wide",
     "replacement": "delete it: its only reader, the wide-run classifier (`_wide_runs`), was removed"},
    {"path": "memory_domains[].triggers",
     "replacement": "memory_domains[].paths: globs naming the domain's files (no reader of a row's trigger words remains)"},
    {"path": "high_risk_patterns",
     "replacement": "delete it: its only reader, prompt_memory_loader's keyword list, was removed"},
    {"path": "drive_commands",
     "replacement": "delete it: its only reader, prompt_memory_loader's drive branch, was removed"},
    {"path": "instruction_scope",
     "replacement": "delete it: its only readers, the duplicate-rule scan and its sentence units, were removed"},
    {"path": "proof_timeouts",
     "replacement": "delete it: every proof runs under one flat time limit (`_proof_runner/attempt.py` `DEFAULT_TIMEOUT`), "
                    "so no reader of a per-proof cap remains"},
    {"path": "seat_forbidden_trees",
     "replacement": "delete it: its only reader, the free OpenCode CLI launcher (`opencode_run_sidecar.sh`), was removed"},
    {"path": "regenerable_ignored",
     "replacement": "delete it: its only reader, the loss floor's delete rule (`_delete_rule`), was removed; the floor "
                    "now judges a recursive delete by tracked files and unsaved checkouts"},
    {"path": "worktree_create_tools",
     "replacement": "delete it: its only reader, the floor's worktree-ownership proof (`_own_worktree`), was removed"},
    {"path": "proof_serial",
     "replacement": "delete it: no proof runs alone any more; a proof that must not share a pytest run is fixed at its "
                    "fixture"},
    {"path": "floor_replay_plant",
     "replacement": "delete it: its only reader, the shell guards' replay tool (`floor_replay.py`), was removed"},
    {"path": "heavy_operations",
     "replacement": "delete it: every launch meets one memory floor (`launch_memory.py` `JOB_FLOOR_GIB`), so no reader "
                    "of a job's class remains"},
    {"path": "pre_bash.protected",
     "replacement": "delete it: its only reader, kill_guard's read of a target's command line, was removed; every raw "
                    "stop goes to `reap.py`, which judges ownership from records"},
]
_ROW_NAME_LIMIT = 5


def _found(node, parts):
    """Where the path `parts` (a `name[]` segment walks each dict of a list) holds a key in `node`: one location per
    holder, the row names joined by `/` (empty for a top-level key)."""
    if not parts:
        return [""]
    if not isinstance(node, dict):
        return []
    head, *rest = parts
    name = head.removesuffix("[]")
    if name not in node:
        return []
    if head == name:
        return _found(node[name], rest) if rest else [""]
    found = []
    for index, row in enumerate(node[name] if isinstance(node[name], list) else []):
        label = str(row.get("name", index) if isinstance(row, dict) else index)
        found += [label + ("/" + inner if inner else "") for inner in _found(row, rest)]
    return found


def retired_keys(data, table=None) -> list:
    """One line per retired key present in `data` (a parsed `adaptation.json`): the key path, the rows holding it
    when it sits inside a list, and what replaces it. A key present with an empty value counts: presence is what
    names a reader that no longer exists."""
    lines = []
    for row in RETIRED_KEYS if table is None else table:
        found = _found(data, row["path"].split("."))
        if not found:
            continue
        where = ""
        if "[]" in row["path"]:
            shown = ", ".join(found[:_ROW_NAME_LIMIT]) + (" +%d more" % (len(found) - _ROW_NAME_LIMIT) if len(found) > _ROW_NAME_LIMIT else "")
            where = " (%d row%s: %s)" % (len(found), "" if len(found) == 1 else "s", shown)
        lines.append("%s%s -> %s" % (row["path"], where, row["replacement"]))
    return lines


def _merge_value(earlier, later):
    if isinstance(later, list) and isinstance(earlier, list):
        return earlier + [item for item in later if item not in earlier]
    if isinstance(later, dict) and isinstance(earlier, dict):
        merged = dict(earlier)
        for key, value in later.items():
            merged[key] = _merge_value(merged[key], value) if key in merged else value
        return merged
    return later


def _read_file(path: Path, problems=None) -> dict:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = None
    return parse_values(path, text, problems)


def _note(line, problems):
    """Report one read problem on stderr and, when the caller collects them, into its list."""
    print(line, file=sys.stderr)
    if problems is not None:
        problems.append(line)


def wrong_type(value, expected) -> bool:
    """True when `value` does not hold the type `_TYPES` names; a bool holds only `bool`, never `int`."""
    return isinstance(value, bool) != (expected is bool) or not isinstance(value, expected)


def parse_values(label, text, problems=None) -> dict:
    """The known keys of one adaptation file's `text` that have the right type; a wrong-typed key and an
    unparseable or non-object file are reported on stderr by `label` (None `text`: the file could not be read),
    and into `problems` when the caller passes a list."""
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        _note(f"adaptation: {label} is unparseable -- using defaults", problems)
        return {}

    if not isinstance(raw, dict):
        _note(f"adaptation: {label} is not a JSON object -- using defaults", problems)
        return {}

    values: dict = {}
    for key, expected in _TYPES.items():
        if key not in raw:
            continue
        value = raw[key]
        if wrong_type(value, expected):
            _note(
                f"adaptation: {label} key '{key}' is wrong-typed (want {expected.__name__}) "
                "-- using default",
                problems,
            )
            continue
        values[key] = value
    if "pr_pipeline" in values:
        values["pr_pipeline"] = _pipeline_rows(label, values["pr_pipeline"], problems)
    for key in ("post_pull", "pr_ready"):
        if key in values and not all(isinstance(e, str) and e.strip() for e in values[key]):
            _note(f"adaptation: {label} key '{key}' is not a list of non-empty strings -- using default", problems)
            del values[key]
    return values


def _pipeline_rows(path: Path, table: dict, problems=None) -> dict:
    """`table` keeping each hook point that holds a list of non-empty strings; every other point, an unknown one
    included, is dropped with one stderr line naming it."""
    kept = {}
    for point, entries in table.items():
        if point not in PIPELINE_POINTS:
            problem = "is not a hook point"
        elif not isinstance(entries, list) or not all(isinstance(e, str) and e.strip() for e in entries):
            problem = "is not a list of non-empty strings"
        else:
            kept[point] = entries
            continue
        _note(f"adaptation: {path} key 'pr_pipeline.{point}' {problem} -- using default", problems)
    return kept


_MISSING = object()


def _resolve(value, path):
    """`value` walked down the dict entries `path` names, or `_MISSING` when one is absent."""
    for part in path:
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def get(claude_dir, key, problems=None, through_layer=None):
    """One key, defaulted the same way `load()` defaults it. A dotted `<key>.<entry>` reads one entry of a dict
    key; an entry the dict lacks reads as None. `problems` collects the read's reported problems (`load()`)."""
    top, *path = key.split(".")
    value = _resolve(load(claude_dir, problems, through_layer).get(top, DEFAULTS.get(top)), path)
    return None if value is _MISSING else value


def _lock_substitution(root, name: str) -> str:
    """The lock's `{{<name>}}` substitution for the checkout at `root`. Raises ValueError naming the lock when it
    holds no readable value."""
    lock = Path(root) / ".claude" / "baseline.lock.json"
    token = "{" + "{%s}" + "}"  # a literal token here would be expanded by a consumer's install
    try:
        value = json.loads(lock.read_bytes().decode("utf-8"))["substitutions"][token % name]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{lock} has no readable {name} substitution ({exc!r})") from exc
    if not isinstance(value, str) or not value:
        raise ValueError(f"{lock} has no readable {name} substitution ({value!r})")
    return value


def expanded_vault(value) -> Path:
    """A `VAULT_ROOT` value as a path. A public project writes it under `~`, so its lock names no home folder."""
    return Path(value).expanduser()


def vault_root(root) -> Path:
    """The lock's `VAULT_ROOT` for the checkout at `root`. Raises ValueError naming the lock when it holds none."""
    return expanded_vault(_lock_substitution(root, "VAULT_ROOT"))


def vault_project_rel(root) -> Path:
    """The `vault_project_dir` key with `{project}` filled from the lock's `PROJECT_NAME`, relative to the vault root:
    what a reader that joins its own vault root appends. Raises ValueError naming the lock when it holds no project."""
    root = Path(root)
    return Path(get(root / ".claude", "vault_project_dir").replace("{project}", _lock_substitution(root, "PROJECT_NAME")))


def vault_project_dir(root) -> Path:
    """`vault_root(root) / vault_project_rel(root)`: the project's vault folder as one absolute path."""
    return vault_root(root) / vault_project_rel(root)


class Plugin(NamedTuple):
    state: str
    root: Path | None
    manifest: dict
    error: str


class PluginUnreadable(Exception):
    def __init__(self, name: str, error: str):
        super().__init__("plugin %s unreadable: %s" % (name, error))
        self.name = name
        self.error = error


ENTRY_CALLS = {
    "bench": {
        "has_rosters": [],
        "rosters": ["pid_alive"],
        "running_cells": ["name"],
        "detached_units": ["session_id", "pid_alive"],
        "wait_call": ["target"],
        "live_runs": ["process_table"],
    },
}
REGISTRATION_SCHEMA = 1
_REGISTRATION_REQUIRED = {"core_root": str, "entry": str, "sidecar_hooks": list}
_REGISTRATION_OPTIONAL = {"measurement_workflows": list, "usage_markers": list, "core_source": str, "core_commit": str}
_ENTRIES: dict = {}


def _unreadable(root, error: str) -> Plugin:
    return Plugin("unreadable", root, {}, error)


def plugin_at(root, name: str) -> Plugin:
    """The registration check of one plugin root: `ready` with its parsed manifest, else `unreadable` with the cause."""
    root = Path(root)
    if not root.is_dir():
        return _unreadable(root, "root %s is not a directory" % root)
    path = root / ".claude" / ("plugin.%s.json" % name)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return _unreadable(root, "registration %s is missing" % path)
    except ValueError:
        return _unreadable(root, "registration %s does not parse" % path)
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int             or manifest["schema"] != REGISTRATION_SCHEMA:
        return _unreadable(root, "registration %s is not schema %d" % (path, REGISTRATION_SCHEMA))
    for key, expected in _REGISTRATION_REQUIRED.items():
        if not isinstance(manifest.get(key), expected):
            return _unreadable(root, "registration key %s is missing or not a %s" % (key, expected.__name__))
    for key, expected in _REGISTRATION_OPTIONAL.items():
        if key in manifest and not isinstance(manifest[key], expected):
            return _unreadable(root, "registration key %s is not a %s" % (key, expected.__name__))
    if not (root / manifest["entry"]).is_file():
        return _unreadable(root, "entry %s is missing" % (root / manifest["entry"]))
    return Plugin("ready", root, manifest, "")


def plugin_roots(claude_dir) -> dict:
    """{name: root} for each configured plugin whose value is a path, a relative one against the checkout."""
    return {name: Path(claude_dir).parent / value for name, value in get(claude_dir, "plugins").items()
            if isinstance(value, str) and value.strip()}


def _not_installed_here(root) -> bool:
    """True when this machine's setup recorded `root` as a plugin it does not have. An unrecorded missing root stays
    unreadable, so a plugin that vanishes from a machine that had it is still reported."""
    tools = str(Path(__file__).resolve().parent)
    if tools not in sys.path:
        sys.path.insert(0, tools)
    try:
        import workstation_profile
    except ImportError:
        return False
    return workstation_profile.plugin_not_installed(root)


def plugin(claude_dir, name: str) -> Plugin:
    """The state of plugin `name`, read fresh from `plugins` and its registration on every call."""
    if name not in get(claude_dir, "plugins"):
        return Plugin("absent", None, {}, "")
    root = plugin_roots(claude_dir).get(name)
    if root is None:
        return _unreadable(None, "plugins.%s is not a root path" % name)
    if not root.exists() and _not_installed_here(root):
        return Plugin("absent", None, {}, "not installed on this machine: %s" % root)
    return plugin_at(root, name)


def plugins(claude_dir) -> list:
    """[(name, Plugin)] for each configured plugin, in key order."""
    return [(name, plugin(claude_dir, name)) for name in get(claude_dir, "plugins")]


def plugin_list(claude_dir, key: str):
    """(items, unreadable): `key` of every ready plugin's registration, and one line per unreadable plugin."""
    items, unreadable = [], []
    for name, found in plugins(claude_dir):
        if found.state == "ready":
            items += found.manifest.get(key, [])
        elif found.state == "unreadable":
            unreadable.append("plugin %s unreadable: %s" % (name, found.error))
    return items, unreadable


def plugin_entry(claude_dir, name: str):
    """The plugin's entry module, loaded by path once per resolved entry file; None when the plugin is absent.
    Raises PluginUnreadable for an unreadable plugin or an entry that fails to import."""
    found = plugin(claude_dir, name)
    if found.state == "absent":
        return None
    if found.state != "ready":
        raise PluginUnreadable(name, found.error)
    path = (found.root / found.manifest["entry"]).resolve()
    os.environ["HARNESS_CORE_ROOT"] = str(Path(__file__).resolve().parents[2])
    if str(path) not in _ENTRIES:
        module_name = "harness_plugin_" + name
        spec = importlib.util.spec_from_file_location(module_name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(module_name, None)
            raise PluginUnreadable(name, "entry %s failed to import: %s: %s" % (path, type(exc).__name__, exc))
        _ENTRIES[str(path)] = module
    return _ENTRIES[str(path)]


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            # `newline="\n"`: a list prints one item per line for readers that split on `\n` and join with `|`,
            # so the value must not pick up a platform CR.
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("get", "run", "plugin", "vault"):
        print("usage: adaptation.py get|run <key> | plugin <name> | vault dir|relative", file=sys.stderr)
        return 2
    verb, key = args
    claude_dir = Path(__file__).resolve().parent.parent
    if verb == "vault":
        if key not in ("dir", "relative"):
            print("usage: adaptation.py vault dir|relative", file=sys.stderr)
            return 2
        try:
            print((vault_project_dir if key == "dir" else vault_project_rel)(claude_dir.parent).as_posix())
        except ValueError as exc:
            print(f"adaptation: {exc}", file=sys.stderr)
            return 1
        return 0
    if verb == "plugin":
        found = plugin(claude_dir, key)
        print("state: %s" % found.state)
        if found.root:
            print("root: %s" % found.root)
        if found.error:
            print("error: %s" % found.error)
        return 1 if found.state == "unreadable" else 0
    problems: list = []
    top, *path = key.split(".")
    value = _resolve(get(claude_dir, top, problems), path) if top in DEFAULTS else _MISSING
    if value is _MISSING:
        print(f"adaptation: unknown key '{key}'", file=sys.stderr)
        return 2
    if problems:
        # A boundary reader must tell "unset" from "unreadable", and a
        # defaulted answer cannot. The lines above name each file; this line names the refusal.
        print(f"adaptation: {key} refused: a config file could not be read (see above)", file=sys.stderr)
        return 1
    if verb == "get" and key == "gate_cadence":
        import gate_cadence
        errors = gate_cadence.errors(value)
        if errors:
            for error in errors:
                print("adaptation: gate_cadence %s" % error, file=sys.stderr)
            return 1
    if verb == "get":
        if isinstance(value, list):
            for item in value:
                print(item)
        elif isinstance(value, dict):
            print(json.dumps(value))
        else:
            print(value)
        return 0
    if not isinstance(value, list):
        print(f"adaptation: key '{key}' is not a list", file=sys.stderr)
        return 2
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
    from _msys import resolve_argv
    for entry in value:
        try:
            argv, problem = resolve_argv(shlex.split(entry))
            if problem:
                raise OSError(problem)
            done = subprocess.run(argv, cwd=str(claude_dir.parent), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        except (OSError, ValueError, IndexError) as exc:
            print(f"adaptation: {entry} failed to start: {exc}", file=sys.stderr)
            continue
        sys.stdout.write(done.stdout)
        sys.stderr.write(done.stderr)
        if done.returncode != 0:
            print(f"adaptation: {entry} failed (exit {done.returncode})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
