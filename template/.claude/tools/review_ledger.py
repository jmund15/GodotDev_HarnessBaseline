#!/usr/bin/env python3
"""The review ledger: which (file, mandate) pairs a seat already reviewed, and which still need review.

Usage:
    review_ledger.py plan --stage <stage> --subject <subject> --roster <roster.json>
                          [--files <path>... | --files-from <file>] [--task <id>] [--ignore-ledger]
    review_ledger.py record --stage <stage> --subject <subject>
                            (--run <run id> | --seats-file <seats.json> --workflow-dir <live dir>
                             | --sidecar-result <prepared.json>
                             | --inline <command> --outcome <o> --mandate <key>)
                            [--files <path>... | --files-from <file>] [--head <commit>] [--blobs <map.json>]
                            [--from <map.json | delta.json>] [--roster <roster.json>] [--inputs <dir>]
                            [--author-model <id>] [--task <id>]
    review_ledger.py uncovered (--files <path>... | --files-from <file>) --mandates <keys | lens names | candidate>
    review_ledger.py rows (--subject <s> | --task <id> | --model <id>)... [--json | --units]
    review_ledger.py keys [--check] [--stage candidate]

Stages: candidate, pr-review, pre-merge, pr-ready, design, plan-check. Subjects: `session:<id>`, `pr:<N>`,
`plan:<path>`, `doc:<path>`.

A pair is one mandate on one file. It is covered when some row has that mandate, those exact file bytes, the
mandate's rule text in force (`rule_hash`) and an outcome of `clean` or `findings`; a row a supplementary seat
wrote (`supplementary: true`) never covers, and an `interaction` mandate is never covered. Nothing else is read:
not the row's head, effort, rigor, subject kind or the escape log. `uncovered` prints the tab-separated
`<file>\\t<mandate>` pairs no row covers, with `\\tafter:<blob>` when an earlier blob of the file was covered
(`Ledger.base`). `--mandates` takes catalog keys, lens names (each expands to the mandates the lens declares) and
`candidate` (the mandates of the `/session_audit` lenses whose `admission:` labels lack `conditional`;
HARNESS_REVIEW_CANDIDATE_KEYS names the whole set and that set when set). A `--files` path with no file in the
worktree prints no pair and one `absent, nothing to review: <path>` line on stderr. A corrupt ledger line is
skipped and counted on stderr; a ledger file that exists and cannot be read exits 2.

`plan` drops from a roster the mandates every file already has and returns `{roster, dropped}`: each kept seat
carries its still-owed `mandates`, `files` (the files where one of them is uncovered) and `bases`, the one earlier
covered blob of a file that every owed mandate of the seat shares (`ChangedSince`: a later round reads the change
from it). What it returns is a ceiling, never a width. `--ignore-ledger` keeps every seat over every file. A
prose-only harness scope owes no code lens below `thorough` rigor (`_owes`, `_prose_harness_scope`), the one place
a task's rigor is read.

A ledger row is one JSON line per (seat, mandate):
    id `<run>:<seat>:<mandate>` (panel) or `<name>:<ts>:<mandate>` (inline), ts, stage, subject, task, session, head,
    mandate, ruleHash, outcome, files, unread, reviewer (`panel` or `inline:<name>`), seat, tier, effort, model, modelObserved, identityBasis,
    authorModel, findings; and when they apply `from`, `supplementary`, `decision_hashes`, `input_hashes`.
`files` maps each path the seat read to its blob (or `deleted:<deleting commit>`); `unread` counts the rest. A row
that cannot cover writes `files: {}`. A panel seat that claims `clean` and read no subject file and covered no frozen
artifact writes `incomplete`. A seat read a file when a `checked` target names exactly that repo-relative path (a directory target
engages nothing beneath it), none of its gap strings names the file's basename, and, with a transcript, a call in
it names the file (`_engaged`); a must-read file or diff section the seat read in full counts too
(`_must_read_engaged`). Paths are stored relative to the checkout with any `.claude/worktrees/<name>/` prefix
removed, on write and on lookup. `record` writes a tombstone only for a named path absent at the reviewed head
with a committed deletion.

`from` maps each path an inline row (`--inline`) carries to the blob it was derived from, or null for a new file.
`record` refuses an inline row whose base blob is not covered for that mandate, so a stored row stands alone and
is never re-chained on read. `--from` takes a plain `{path: blob | null}` map or a `prepare` `delta.json`; the
second form is refused when the file's bytes are no longer the delta's `current`. A plan or doc inline row whose
file has a covered earlier blob is refused without `--from`. A panel row never carries `from`: its seat read the
current bytes.

`record` writes rows only for `review_mandates` keys. A panel seat's outcome comes from its typed
`checked.mandates` map, else the prepared coverage, bounded by its status and its `capabilityPartial` fact
(`_sidecar_seats`); a sidecar seat's `mandates` may name lens keys, which expand through `lens.seat_mandates`.
`--seats-file` records a running panel from its launched label-to-seat map, live journal and the agents'
`.meta.json` models, with transcript Read ranges when present; it needs `--workflow-dir`. `--run` reads a
`dispatch.js` run's journal. `--inputs <dir>` names the frozen audit inputs: the `decisions.json`, `task.json`
and `plan.md` beside a `harness-quality` seat's must-read files, whose content ids the row holds as
`decision_hashes` and `input_hashes` when one read span covered every line of the artifact. Recorded blobs are
written to the repository object database.

The ledger is `<primary checkout>/.claude/logs/review_ledger.jsonl`, appended through
`_hook_state.append_jsonl_rotating`; the newest `KEEP_LINES` rows survive a rotation past `MAX_BYTES`, and a
dropped row re-runs a review, never skips one. `record` exits 1 naming the path when the append fails. The mandate
catalog is read through `tools/adaptation.py`. Proof overrides: HARNESS_REVIEW_LEDGER, HARNESS_REVIEW_CLAUDE_DIR
(mandate catalog and rule files), HARNESS_REVIEW_SESSIONS (workflow journal root), HARNESS_REVIEW_CANDIDATE_KEYS.

Retired commands and flags exit 2 and name their replacement (`RETIRED_COMMANDS`, `RETIRED_FLAGS`).
Exit status is 2 for a usage error and for any state this tool cannot scope, 1 when a write fails or a run's
per-seat rows are not all available, else 0.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import importlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import review_result  # noqa: E402
import review_snapshot  # noqa: E402
from review_snapshot import (  # noqa: E402
    Deleted, Unreadable, normalize_files, owning_repo, submodule_paths, worktree_split,
)

TOOLS_DIR = Path(__file__).resolve().parent
CLAUDE_DIR = TOOLS_DIR.parent
sys.path.insert(0, str(CLAUDE_DIR / "hooks"))
import _git_objects  # noqa: E402
from _checkout_root import harness_root  # noqa: E402
from _git_run import run as _git_run  # noqa: E402

STAGES = ("candidate", "pr-review", "pre-merge", "pr-ready", "design", "plan-check")
REVIEW_REGISTRIES = ("review", "session_audit", "plan_check")
SUBJECT_KINDS = ("session", "pr", "plan", "doc")
OUTCOMES = review_result.OUTCOMES
COVERING_OUTCOMES = review_result.COVERING_OUTCOMES
# Sized for about two months of reviews at the measured rate (3,070 rows in 60 days); a review that outgrows the
# cap costs a re-run, never a skipped review.
MAX_BYTES = 16 * 1024 * 1024
KEEP_LINES = 3000

USAGE = __doc__

RETIRED_COMMANDS = {
    "scope": "PR scope is gone: /pr_pipeline resolves base and head with `gh pr view` and passes the changed files "
             "to `plan --files-from`",
    "project": "PR scope is gone: /pr_pipeline records the review like any session audit and writes no PR body record",
    "owed": "run `uncovered --files-from <changed files> --mandates candidate` over the files the commits changed",
    "whole-scope": "cut: when the audit reviewed more than one unit, run the `sa-cross-unit` pass once "
                   "(`session_end.md` Phase 1)",
}
_NO_BASE_REF = "none: coverage no longer reads a base ref, so drop the flag"
RETIRED_FLAGS = {
    "plan": {"--scope-json": "name the files with --files or --files-from", "--design": "none: plan-check plans name "
             "their files with --files", "--no-new-decision": "none: the flag is gone", "--base-ref": _NO_BASE_REF},
    "uncovered": {"--roster": "name lenses in --mandates (a lens name expands to its mandates)",
                  "--base-ref": _NO_BASE_REF},
    "record": {"--result": "--sidecar-result or --run (the engine return is retired)",
               "--script": "--inline <name> --outcome <o> --mandate <key>",
               "--scope-json": "name the files with --files or --files-from",
               "--premise-commits": "--inputs <dir>, the directory holding decisions.json, task.json and plan.md",
               "--delta": "--from <delta.json>", "--accounted": "none: --from <delta.json> is refused when the file "
               "changed after the delta", "--degraded": "none: the flag is gone",
               "--no-new-decision": "none: the flag is gone", "--escaped": "`escape_log.py add`, the one way to "
               "log an escape", "--rule-from": "none: rule-delta rows are gone", "--base-ref": _NO_BASE_REF},
}


class ToolError(Exception):
    """A condition reported on stderr; `code` is the exit status."""

    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


class LedgerUnreadable(Exception):
    """The ledger file exists and cannot be read."""


def _import(name: str, folder: Path = TOOLS_DIR):
    """Module `name` from `folder`, which is on `sys.path` for the import only."""
    sys.path.insert(0, str(folder))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(folder))


def _git(repo: Path, args: list[str], stdin: bytes | None = None):
    # No fixed cap: a fetch whose ref the repo lacks scales with the remote and the repository it lands in.
    try:
        return _git_run(args, cwd=str(repo), input=b"" if stdin is None else stdin, timeout=None)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError(f"git {' '.join(args)} failed: {exc}") from exc


def _claude_dir() -> Path:
    return Path(os.environ.get("HARNESS_REVIEW_CLAUDE_DIR") or CLAUDE_DIR)


def _adaptation(key: str, claude_dir: Path | None = None, through_layer: str | None = None) -> dict:
    return _import("adaptation").get(claude_dir or _claude_dir(), key, through_layer=through_layer)


def load_catalog(claude_dir: Path | None = None, through_layer: str | None = None) -> dict:
    return _adaptation("review_mandates", claude_dir, through_layer)


def _load_json(path: str, label: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ToolError(f"cannot read {label} {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolError(f"{label} {path} is not a JSON object")
    return data


def blob_map(path: str) -> dict:
    """The path -> blob sha map a `--blobs` file names: a plain map, or a blob snapshot manifest's `files`."""
    data = _load_json(path, "--blobs")
    if data.get("kind") == "blobs":
        data = data.get("files")
    if not isinstance(data, dict) or not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40,64}", sha)
                                             for sha in data.values()):
        raise ToolError(f"--blobs {path} must map each path to the blob sha the review read")
    return data


def load_files_from(path: str) -> list[str]:
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ToolError(f"cannot read --files-from {path}: {exc}") from exc
    return [line.strip() for line in text.splitlines() if line.strip()]


# ---- the mandate catalog and rule hashes ----------------------------------------------------------------


def _heading_matches(text: str, want: str) -> bool:
    text = text.strip()
    if text == want:
        return True
    return text.startswith(want) and not (text[len(want)].isalnum() or text[len(want)] in "-_")


def _section(text: str, heading: str) -> str | None:
    """The text from the heading line to the next heading of the same or higher level; None when absent."""
    lines = text.replace("\r\n", "\n").split("\n")
    in_fence = False
    start = level = None
    for index, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        match = None if in_fence else re.match(r"^(#+)\s+(.*)$", line)
        if not match:
            continue
        if start is None:
            if _heading_matches(match.group(2), heading):
                start, level = index, len(match.group(1))
        elif len(match.group(1)) <= level:
            return "\n".join(lines[start:index]).rstrip("\n")
    return None if start is None else "\n".join(lines[start:]).rstrip("\n")


def _home_text(home: str, claude_dir: Path) -> str:
    rel, _, heading = home.partition("#")
    path = claude_dir / rel
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"{home}: cannot read {rel}: {exc}") from exc
    if not heading:
        return text.replace("\r\n", "\n").rstrip("\n")
    section = _section(text, heading)
    if section is None:
        raise ToolError(f"{home}: no heading {heading!r} in {rel}")
    return section


def mandate_doctrine(claude_dir: Path | None = None) -> dict[str, list[str]]:
    """Each mandate key's doctrine files, sorted: every `preload:` of every lens that declares the key in the
    review registries under `claude_dir` (`lens.py`). A registry file that is absent declares nothing."""
    claude_dir = claude_dir or _claude_dir()
    lens = _import("lens")
    agents = claude_dir / "commands" / "agents"
    found: dict = {}
    for registry in REVIEW_REGISTRIES:
        if not (agents / lens.REGISTRIES[registry][0]).is_file():
            continue
        for item in lens.parse(registry, agents)[1]:
            for key in item.mandates:
                found.setdefault(key, set()).update(item.preloads)
    return {key: sorted(files) for key, files in sorted(found.items()) if files}


def rule_text(key: str, claude_dir: Path | None = None, catalog: dict | None = None):
    """The bytes `rule_hash` digests: the mandate's home section, then each file its lenses preload
    (`mandate_doctrine`); None for a key outside the catalog."""
    claude_dir = claude_dir or _claude_dir()
    spec = (catalog if catalog is not None else load_catalog(claude_dir)).get(key)
    if not isinstance(spec, dict):
        return None
    data = _home_text(spec["home"], claude_dir).encode("utf-8")
    for rel in mandate_doctrine(claude_dir).get(key, []):
        try:
            data += b"\0" + (claude_dir / rel).read_bytes()
        except OSError as exc:
            raise ToolError(f"{key}: cannot read preloaded file {rel}: {exc}") from exc
    return data


def rule_hash(key: str, claude_dir: Path | None = None, catalog: dict | None = None):
    """SHA-256 over `rule_text`; None for a key outside the catalog."""
    data = rule_text(key, claude_dir, catalog)
    return None if data is None else "sha256:" + hashlib.sha256(data).hexdigest()


def _rigor(task_id, repo: Path):
    """The task's rigor (`finding_bar.run_rigor`), read once per command: without a task scope it is the working
    tree's status."""
    return review_snapshot.fact("rigor %s" % (task_id,), repo, lambda: _import("finding_bar").run_rigor(task_id, repo))


def check_keys(catalog: dict, claude_dir: Path, lens_sets: dict) -> list[str]:
    """Problems with the catalog and with each registry's lens declarations; [] when sound."""
    problems = []
    for key, spec in sorted(catalog.items()):
        if isinstance(spec, dict) and "cites" in spec:
            problems.append(f"catalog key {key}: `cites` is retired; declare the file as a `preload:` of a lens "
                            f"that declares {key}")
        try:
            rule_hash(key, claude_dir, catalog)
        except ToolError as exc:
            problems.append(f"catalog key {key}: {exc}")
    for registry, lenses in sorted(lens_sets.items()):
        owners: dict = {}
        for lens, keys in lenses:
            if not keys:
                problems.append(f"{registry}: lens {lens} declares no mandates")
            for key in keys:
                if key not in catalog:
                    problems.append(f"{registry}: lens {lens} declares unknown mandate {key}")
                elif key in owners:
                    problems.append(f"{registry}: lenses {owners[key]} and {lens} both declare {key}")
                else:
                    owners[key] = lens
    return problems


ADMISSION_DOC = "skills/_brainstorm_shared/execution_depth.md"


def check_admission(lenses: list, claude_dir: Path):
    """Disagreements between each `/session_audit` lens's `admission:` labels and the `execution_depth.md`
    §Mandate admission rows whose command cell is `/session_audit` and whose mandate cell is one backticked key;
    None when that doc is absent. `lenses` are `_audit_lenses` tuples."""
    path = claude_dir / ADMISSION_DOC
    if not path.is_file():
        return None
    rows = set()
    for line in (_section(path.read_text(encoding="utf-8"), "Mandate admission") or "").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        match = re.fullmatch(r"`([^`\s]+)`", cells[1]) if line.lstrip().startswith("|") and len(cells) > 1 else None
        if cells[0] == "`/session_audit`" and match:
            rows.add(match.group(1))
    problems, keys = [], set()
    for key, _, labels, descriptor in lenses:
        keys.add(key)
        conditional = "conditional" in labels
        if conditional and key not in rows:
            problems.append(f"session_audit: lens {key} declares `admission: conditional` and {ADMISSION_DOC} "
                            f"§Mandate admission has no `/session_audit` row for it")
        if key in rows and not conditional:
            problems.append(f"session_audit: {ADMISSION_DOC} §Mandate admission admits lens {key}, whose header "
                            f"declares no `admission: conditional`")
        if "CONDITIONAL" in descriptor and not conditional:
            problems.append(f"session_audit: lens {key}'s heading says CONDITIONAL and its header declares no "
                            f"`admission: conditional`")
    for key in sorted(rows - keys):
        problems.append(f"session_audit: {ADMISSION_DOC} §Mandate admission names {key}, which is no "
                        f"session_audit lens")
    return problems


def _lens_sets(registries=REVIEW_REGISTRIES) -> dict:
    lens = _import("lens")
    sets = {}
    for registry in registries:
        _, lenses = lens.parse(registry)
        sets[registry] = [(item.key, list(getattr(item, "mandates", None) or [])) for item in lenses]
    return sets


def _audit_lenses() -> list:
    """`(key, mandates, admission labels, heading descriptor)` per `/session_audit` lens. A `lens.py` without
    `Lens.admission` gives every lens no labels, so every lens reads as unconditional."""
    lens = _import("lens")
    return [(item.key, list(getattr(item, "mandates", None) or []), list(getattr(item, "admission", None) or []),
             item.descriptor) for item in lens.parse("session_audit")[1]]


def _candidate_sets() -> tuple[list[str], list[str]]:
    """(the candidate set, the unconditional set): every `/session_audit` lens's mandates, and those of the
    lenses whose labels lack `conditional`. HARNESS_REVIEW_CANDIDATE_KEYS, when set, names both."""
    override = os.environ.get("HARNESS_REVIEW_CANDIDATE_KEYS")
    if override is not None:
        keys = sorted({key for key in re.split(r"[,\s]+", override) if key})
        return keys, keys
    lenses = _audit_lenses()
    whole = sorted({key for _, keys, _, _ in lenses for key in keys})
    floor = sorted({key for _, keys, labels, _ in lenses if "conditional" not in labels for key in keys})
    return whole, floor


def candidate_keys() -> list[str]:
    """The mandates the `/session_audit` roster's lenses declare (`keys --stage candidate`)."""
    return _candidate_sets()[0]


def resolve_candidate() -> list[str]:
    """The `candidate` owed set: the unconditional set, the mandates of the lenses that always run."""
    return _candidate_sets()[1]


# ---- ledger files -----------------------------------------------------------------------------------------


def ledger_path(repo: Path) -> Path:
    """The ledger store: `HARNESS_REVIEW_LEDGER`, a relative name resolving against `repo` (the checkout the
    command records for, which an in-process caller need not be the working directory of)."""
    override = os.environ.get("HARNESS_REVIEW_LEDGER")
    if override:
        return Path(override) if Path(override).is_absolute() else repo / override
    return _shared_ledger_path(repo)


def _shared_ledger_path(repo: Path) -> Path:
    try:
        found = review_snapshot.layout(repo)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolError(f"git {' '.join(review_snapshot._checkout_root.LAYOUT_ARGS)} failed: {exc}") from exc
    if found is None:
        return repo / ".claude" / "logs" / "review_ledger.jsonl"
    if found.superproject:
        raise ToolError(f"{repo} is a submodule checkout: the review ledger keys superproject paths, so run this "
                        f"from the superproject {found.superproject}")
    # The shared store is the main checkout's copy of the same harness root, so one ledger serves every worktree.
    return Path(review_snapshot._checkout_root.main_root(found, repo)) / ".claude" / "logs" / "review_ledger.jsonl"


def read_rows(path: Path):
    """([rows], corrupt line count, problem text or None); an absent file is a problem with no rows."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], 0, f"no review ledger at {path}"
    except OSError as exc:
        return [], 0, f"review ledger {path} is unreadable: {exc}"
    rows, corrupt = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            corrupt += 1
            continue
        if isinstance(value, dict):
            rows.append(value)
        else:
            corrupt += 1
    return rows, corrupt, None


def _append_rows(path: Path, rows: list) -> bool:
    """Append `rows` under the ledger's lock, which `append_jsonl_rotating` holds across its rotation and append,
    so a rotation in one worktree never replaces the file under another's append. Waits for a contended lock;
    False when the write fails."""
    state = _import("_hook_state", CLAUDE_DIR / "hooks")
    return state.append_jsonl_rotating(str(path), rows, max_bytes=MAX_BYTES, keep_lines=KEEP_LINES)


# ---- git facts --------------------------------------------------------------------------------------------


class Ctx:
    """The repository facts a command reads, each fetched once."""

    def __init__(self, repo: Path, snapshot: str | None = None, hashes: dict | None = None):
        self.repo = repo
        self.snapshot = snapshot
        self._snap = review_snapshot.open(repo, self._source())
        self.toplevel = self._snap.toplevel
        self._frozen_hashes = dict(hashes or {})
        self._hashes: dict = {}

    def _source(self):
        if self.snapshot == "INDEX":
            return review_snapshot.Index()
        if self.snapshot:
            return review_snapshot.Commit(self.snapshot)
        return review_snapshot.Disk()

    @property
    def head(self):
        return self.snapshot if self.snapshot else self._snap.head

    def hash_files(self, paths, overrides=None) -> dict:
        """path -> content hash now (git blob sha; SHA-256 outside a git tree); None for a missing, deleted or
        unreadable file. With a `snapshot` commit it is the blob at that commit, never the worktree. `INDEX` reads
        staged blobs."""
        hashes = self._frozen_hashes if overrides is None else overrides
        todo = [p for p in paths if p not in self._hashes and p not in hashes]
        for path, result in self._snap.blobs(todo).items():
            self._hashes[path] = result.sha if isinstance(result, review_snapshot.Blob) else None
        return {p: hashes.get(p, self._hashes.get(p)) for p in paths}

    def deleted_hash(self, path: str):
        """The last deletion at the reviewed head, never an uncommitted removal, a never-created path or an
        unreadable history. A path under a submodule takes the submodule commit that deleted it."""
        if not self.head:
            return None
        snap = self._snap if self.snapshot else review_snapshot.open(
            self.repo, review_snapshot.Commit(self.head))
        result = snap.deleted(path)
        if isinstance(result, Unreadable):
            raise LedgerUnreadable(result.reason)
        return result.tombstone if isinstance(result, Deleted) else None


def _subject_kind(subject: str) -> str:
    kind, sep, rest = (subject or "").partition(":")
    if not sep or not rest or kind not in SUBJECT_KINDS:
        raise ToolError(f"subject {subject!r} must be one of " + ", ".join(f"{k}:<id>" for k in SUBJECT_KINDS))
    return kind


# ---- coverage ---------------------------------------------------------------------------------------------


def _bare(path: str) -> str:
    """`path` without a linked worktree's `.claude/worktrees/<name>/` prefix: stored keys never carry one."""
    found = worktree_split(path)
    return found[1] if found else path


class Ledger:
    """The stored rows, read once, and the one coverage rule over them.

    Rows are indexed newest first by (mandate, path) over the rows that can cover: a covering outcome, written
    by a seat the registry qualifies (`supplementary` unset). `covered` adds the content and rule text tests."""

    def __init__(self, rows: list, catalog: dict, claude_dir: Path | None = None):
        self.rows = rows
        self.catalog = catalog
        self.claude_dir = claude_dir or _claude_dir()
        self._rules: dict = {}
        self._index: dict = {}
        for row in reversed(rows):
            mandate = row.get("mandate")
            files = row.get("files")
            if (not isinstance(mandate, str) or not isinstance(files, dict) or row.get("supplementary")
                    or row.get("outcome") not in COVERING_OUTCOMES):
                continue
            for path, blob in files.items():
                if isinstance(blob, str):
                    self._index.setdefault((mandate, path), []).append((row, blob))

    def rule(self, mandate: str):
        if mandate not in self._rules:
            self._rules[mandate] = rule_hash(mandate, self.claude_dir, self.catalog)
        return self._rules[mandate]

    def _held(self, mandate: str, path: str):
        """The (row, blob) entries that cover `mandate` on `path` at the rule text in force, newest first."""
        if (self.catalog.get(mandate) or {}).get("interaction"):
            return []
        rule = self.rule(mandate)
        if rule is None:
            return []
        return [(row, blob) for row, blob in self._index.get((mandate, _bare(path)), ())
                if row.get("ruleHash") == rule]

    def covered(self, mandate: str, path: str, blob: str | None):
        """The newest row that covers `mandate` on `path` at exactly `blob`, or None."""
        if blob is None:
            return None
        return next((row for row, held in self._held(mandate, path) if held == blob), None)

    def base(self, mandate: str, path: str, blob: str | None):
        """The newest other blob of `path` that is covered for `mandate`, or None: the version a later round reads
        its change from. A deletion tombstone is no readable version."""
        return next((held for _, held in self._held(mandate, path)
                     if held != blob and not held.startswith("deleted:")), None)

    def read_blob(self, path: str, mandates):
        """The newest blob of `path` a panel seat read that is covered for every mandate, or None."""
        key = _bare(path)
        for row in reversed(self.rows):
            held = (row.get("files") or {}).get(key) if isinstance(row.get("files"), dict) else None
            if (row.get("reviewer") == "panel" and isinstance(held, str)
                    and all(self.covered(mandate, path, held) for mandate in mandates)):
                return held
        return None

    def covering_ids(self, paths, blobs: dict) -> list[str]:
        """The sorted ids of the rows that cover any catalog mandate on a path at its blob in `blobs`."""
        found = set()
        for path in paths:
            for mandate in self.catalog:
                row = self.covered(mandate, path, blobs.get(path))
                if row is not None:
                    found.add(row.get("id"))
        return sorted(found)

    def judged(self, mandate: str, field: str) -> set:
        """The ids under `field` (`decision_hashes` or `input_hashes`) a covering row of `mandate` at the rule text
        in force holds."""
        rule = self.rule(mandate)
        return {digest for row in self.rows
                if row.get("mandate") == mandate and row.get("outcome") in COVERING_OUTCOMES
                and row.get("ruleHash") == rule for digest in row.get(field) or []}


def _note_ledger(problem, corrupt) -> None:
    if problem:
        print(f"{problem}: every pair is uncovered", file=sys.stderr)
    if corrupt:
        print(f"{corrupt} corrupt ledger line(s) skipped", file=sys.stderr)


def open_ledger(repo: Path) -> Ledger:
    """The ledger at `ledger_path(repo)`, read once. An absent file covers nothing; a file that exists and cannot
    be read raises `LedgerUnreadable`, so a failed read is never taken for coverage."""
    path = ledger_path(repo)
    rows, corrupt, problem = read_rows(path)
    if problem and path.exists():
        raise LedgerUnreadable(f"{path}: {problem}")
    _note_ledger(problem, corrupt)
    return Ledger(rows, load_catalog())


def decision_hash(row: dict) -> str:
    """A session decision row's content id: its task and decision, never the path its record sits at."""
    body = json.dumps({"task": row.get("task"), "decision": row.get("decision")}, sort_keys=True)
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def input_hash(text: str) -> str:
    """A frozen input's content id (its UTF-8 text), as the freeze writes it."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


FROZEN_INPUT_MANDATE = "harness-quality"  # the one mandate whose seat judges the frozen decisions and inputs


def _prose_harness_scope(files, kind: str, task, repo: Path) -> bool:
    """A session or PR scope of harness paths none of which runs, below thorough rigor: the code lenses have no
    code subject there (`execution_depth.md` §Candidate width). Only these two kinds read the task's rigor."""
    if kind not in ("session", "pr") or not files or _rigor(task, repo) == "thorough":
        return False
    return _import("_claude_scope", CLAUDE_DIR / "hooks").is_prose_harness_scope(files)


def _owes(path: str, mandate: str, *, prose_scope: bool = False) -> bool:
    if path.endswith(".md") and (mandate.startswith("cq.") or mandate == "tq"):
        return False
    if mandate == FROZEN_INPUT_MANDATE:
        return path.startswith(".claude/") or path.rsplit("/", 1)[-1] in ("CLAUDE.md", "MEMORY.md")
    return not prose_scope


def _lens_tier(key):
    try:
        return _import("lens").seat_tier(key)
    except (Exception, SystemExit):
        return None


def _seat_mandates(key):
    try:
        return _import("lens").seat_mandates(key)
    except (Exception, SystemExit):
        return None


def _resolve_mandates(text: str, catalog: dict | None = None) -> list[str]:
    """`--mandates` as catalog keys: each item is a catalog key, a lens name (its declared mandates) or
    `candidate`; an item that is none of them exits 2 naming it."""
    catalog = load_catalog() if catalog is None else catalog
    keys, unknown = [], []
    for item in (part for part in re.split(r"[,\s]+", text) if part):
        if item == "candidate":
            found = resolve_candidate()
        elif item in catalog:
            found = [item]
        else:
            found = _seat_mandates(item) or []
            if not found:
                unknown.append(item)
        keys.extend(key for key in found if key not in keys)
    if not keys and not unknown:
        unknown = [text]
    if unknown:
        raise ToolError(f"--mandates takes catalog keys (review_ledger.py keys), lens names or `candidate`; "
                        f"unknown: {', '.join(unknown)}")
    return keys


def cmd_uncovered(args, repo: Path) -> int:
    catalog = load_catalog()
    mandates = _resolve_mandates(args.mandates, catalog)
    ledger = open_ledger(repo)
    ctx = Ctx(repo)
    files = normalize_files(ctx.toplevel, args.files)
    hashes = ctx.hash_files(files)
    for path in files:
        if hashes[path] is None:
            print(f"absent, nothing to review: {path}", file=sys.stderr)
    present = [path for path in files if hashes[path] is not None]
    prose = _prose_harness_scope(present, "session", None, repo)
    for path in present:
        for mandate in mandates:
            if not _owes(path, mandate, prose_scope=prose) or ledger.covered(mandate, path, hashes[path]):
                continue
            base = ledger.base(mandate, path, hashes[path])
            print("\t".join([path, mandate] + ([f"after:{base}"] if base else [])))
    return 0


# ---- plan -------------------------------------------------------------------------------------------------


def _load_roster(path: str, catalog: dict) -> list[dict]:
    roster, problem = review_result.roster_document(path)
    if problem == ("shape", None):
        raise ToolError(f"roster {path} is not a list of seats")
    if problem is not None:
        raise ToolError(f"cannot read roster {path}: {problem[1]}")
    for seat in roster:
        if isinstance(seat, dict) and seat.get("key"):
            seat.setdefault("mandates", _seat_mandates(seat["key"]))
            seat["tier"] = _lens_tier(seat["key"]) or seat.get("tier")
        if not isinstance(seat, dict) or not seat.get("key") or not isinstance(seat.get("mandates"), list):
            raise ToolError(f"roster {path}: each seat needs key and mandates (a lens key supplies its mandates)")
        for mandate in seat["mandates"]:
            if mandate not in catalog:
                raise ToolError(f"roster {path}: seat {seat['key']} names unknown mandate {mandate!r}")
        carried = _seat_mandates(seat["key"])
        missing = set(seat["mandates"]) - set(carried or [])
        if carried and missing:
            lenses = [key for entries in _lens_sets((*REVIEW_REGISTRIES, "redteam")).values() for key, mandates in entries
                      if set(mandates) & missing]
            raise ToolError(f"roster {path}: seat {seat['key']} cannot carry {', '.join(sorted(missing))}; "
                            f"missing lenses: {', '.join(lenses)}; key the seat by its lens names joined with '+'")
    return roster


def plan(repo: Path, *, stage, subject, roster, files=(), task=None, ignore_ledger=False) -> dict:
    """The review plan `plan` prints: `{roster, dropped}`. `roster` is the roster file's path. A kept seat carries
    the mandates still owed, the `files` where one is uncovered and `bases` (a file's one earlier covered blob that
    every owed mandate of the seat shares, set only then)."""
    if stage not in STAGES:
        raise ToolError(f"unknown review stage: {stage}")
    kind = _subject_kind(subject)
    catalog = load_catalog()
    roster = _load_roster(roster, catalog)
    ctx = Ctx(repo)
    files = normalize_files(ctx.toplevel, list(files or []))
    if ignore_ledger:
        print("ledger ignored (--ignore-ledger): every seat kept", file=sys.stderr)
    elif not files:
        print("no files named (--files or --files-from): every seat kept", file=sys.stderr)
    keep_all = ignore_ledger or not files
    ledger = None if keep_all else open_ledger(repo)
    hashes = ctx.hash_files(files)
    prose = not keep_all and _prose_harness_scope(files, kind, task, repo)
    kept, dropped = [], []
    for seat in roster:
        left, owed = [], {}
        for mandate in seat["mandates"]:
            if keep_all:
                left.append(mandate)
                owed.update({path: [mandate] for path in files})
                continue
            applicable = [path for path in files if _owes(path, mandate, prose_scope=prose)]
            if not applicable:
                continue
            held = {path: ledger.covered(mandate, path, hashes[path]) for path in applicable}
            missing = [path for path, row in held.items() if row is None]
            if not missing:
                ids = list(dict.fromkeys(row.get("id", "") for row in held.values()))
                dropped.append({"mandate": mandate, "coveredBy": ",".join(ids)})
                continue
            left.append(mandate)
            for path in missing:
                owed.setdefault(path, []).append(mandate)
        if not left:
            continue
        bases = {}
        for path, owing in owed.items():
            found = {ledger.base(mandate, path, hashes[path]) for mandate in owing} if ledger else set()
            if len(found) == 1 and None not in found:
                bases[path] = next(iter(found))
        kept.append(dict(seat, mandates=left, files=sorted(owed), **({"bases": bases} if bases else {})))
    return {"roster": kept, "dropped": dropped}


def cmd_plan(args, repo: Path) -> int:
    print(json.dumps(plan(repo, stage=args.stage, subject=args.subject, roster=args.roster,
                          task=getattr(args, "task", None), files=args.files, ignore_ledger=args.ignore_ledger)))
    return 0


# ---- record -----------------------------------------------------------------------------------------------


def served_model():
    """The session's latest assistant `message.model` from its transcript, or None when unreadable."""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        return None
    found = _import("_logins").find_session_transcript(session)
    for transcript in [found] if found else []:
        try:
            with transcript.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 262144))
                tail = handle.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(tail):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            model = ((entry.get("message") or {}).get("model")) if entry.get("type") == "assistant" else None
            if isinstance(model, str) and model:
                return model
    return None


def _named_in_gaps(path: str, gaps) -> bool:
    """True when a gap string names `path`'s basename as a whole word in any letter case (backslashes read as `/`)."""
    named = re.compile(r"(?<![\w.-])" + re.escape(path.rsplit("/", 1)[-1]) + r"(?![\w-])", re.I)
    return any(named.search(str(gap).replace("\\", "/")) for gap in gaps)


def _engaged(path: str, names: list, called, gaps, diffed=frozenset()) -> bool:
    """True when the seat engaged subject file `path`: either `diffed` (`_must_read_engaged`) holds it, or a normalized
    target in `names` (`verify_claims.resolve_path` after `review_result.target_path`) is `path`, so a directory
    target engages nothing beneath it, and normalized `called` (the paths `review_result.called_paths` observed,
    None when the seat has no transcript) holds it. In both cases `gaps` (the seat's whole gap strings, None when the bound clipped them, which engages
    nothing) has none naming its basename as a whole word in any letter case, with backslashes read as `/`. A
    gap naming the full path names the basename; a same-basename sibling named in a gap unengages this file
    too, which fails closed."""
    if gaps is None:
        return False
    if path not in diffed and (path not in names or (called is not None and path not in called)):
        return False
    return not _named_in_gaps(path, gaps)


_DIFF_HEADER = re.compile(r"^diff --git a/.+ b/(.+)$")


def _diff_subject(file: str, section: list, hashes: dict | None, toplevel) -> str | None:
    """The `hashes` key a diff section's `a/<file>` header names. A diff taken inside a submodule names its files
    relative to that submodule, so `<gitlink>/<file>` competes with `<file>`; when both are reviewed the
    section's `index <old>..<new>` line picks the one whose blob it shows, else the section engages nothing."""
    if hashes is None:
        return file
    found = [path for path in (file, *(f"{sub}/{file}" for sub in submodule_paths(toplevel))) if path in hashes]
    if len(found) > 1:
        shown = next((m.group(1) for line in section if (m := re.match(r"index \w+\.\.(\w{7,64})", line))), "")
        found = [path for path in found if shown and str(hashes[path]).startswith(shown)]
    return found[0] if len(found) == 1 else None


def _must_read_entries(must_read_spans, toplevel):
    """`(repo path, the file's own lines, entry)` for each readable must-read entry. `must_read_spans` is
    `review_result.must_read_spans` output; an unreadable entry yields nothing."""
    for entry in must_read_spans if toplevel is not None and isinstance(must_read_spans, list) else []:
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        rel = _import("review_result").target_path(f"Read:{entry.get('path')}", toplevel)
        if not rel:
            continue
        path = _import("verify_claims").resolve_path(toplevel, rel)
        rel = normalize_files(toplevel, [path])[0]
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, ValueError):
            continue
        yield rel, lines, entry


def _reads_whole(lines: list, entry: dict) -> bool:
    """True when one span of the entry's `read` covers the file from line 1 to its last line with content
    (`review_result.content_end`), counted by the ledger, never as the seat reported it."""
    last = _import("review_result").content_end(lines)
    return any(start <= 1 and last <= end for start, end in entry.get("read") or [])


def _must_read_engaged(must_read_spans, toplevel, hashes: dict | None = None) -> set:
    """The repo paths a seat reviewed through its must-read entries: a must-read file one span of whose `read`
    lines covers it whole (`_reads_whole`), and in a must-read diff each `diff --git a/<path> b/<path>` section
    (its header through the last line with content before the next header) that one span covers."""
    engaged = set()
    for rel, lines, entry in _must_read_entries(must_read_spans, toplevel):
        headers = [(number, match.group(1)) for number, line in enumerate(lines, 1)
                   if (match := _DIFF_HEADER.match(line))]
        if not headers and not Path(rel).is_absolute() and _reads_whole(lines, entry):
            engaged.add(rel)
        for index, (first, file) in enumerate(headers):
            last = headers[index + 1][0] - 1 if index + 1 < len(headers) else len(lines)
            end_line = _import("review_result").content_end(lines[:last])
            if any(start <= first and end_line <= end for start, end in entry.get("read") or []):
                subject = _diff_subject(file, lines[first:last], hashes, toplevel)
                if subject:
                    engaged.add(subject)
    return engaged


def _seat_outcome(status: str, token: str, stopped_at: str | None, capability_partial: bool) -> str:
    """Adapter: `review_result.seat_outcome`, the one home of the per-mandate outcome rule."""
    return review_result.seat_outcome(status, token, stopped_at, capability_partial)


ENGINE_LABEL = "review:"  # the label prefix `lens_briefs.py` gives a review job


def _live_journal_source(directory: str, seats_file: str, toplevel: Path):
    """Read launched seats and their live results without the host's completed-run record."""
    directory = Path(directory)
    seats = _load_json(seats_file, "--seats-file")
    if not seats or any(not isinstance(label, str) or not label or not isinstance(seat, dict)
                        or any(field not in seat for field in ("model", "effort", "tier", "mandates", "mustRead"))
                        for label, seat in seats.items()):
        raise ToolError("--seats-file must map labels to {model, effort, tier, mandates, mustRead}")
    try:
        events = [json.loads(line) for line in (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()
                  if line.strip()]
    except (OSError, ValueError) as exc:
        raise ToolError(f"{directory}/journal.jsonl: unreadable live journal: {exc}", 1) from exc
    labels, results, agents = {}, {}, {}
    for event in events:
        if isinstance(event, dict) and event.get("type") == "started" and event.get("label") in seats and event.get("agentId"):
            labels[event["agentId"]] = event["label"]
            agents[event["label"]] = event["agentId"]
    for event in events:
        if isinstance(event, dict) and event.get("type") == "result" and event.get("agentId") in labels:
            label = labels[event["agentId"]]
            results[label] = event.get("result")
            agents[label] = event["agentId"]
    served, jobs = {}, []
    review_result = _import("review_result")
    for label, seat in seats.items():
        jobs.append(dict(seat, label=label, seat=label.removeprefix(ENGINE_LABEL)))
        row = dict(model=seat["model"])
        agent_id = agents.get(label)
        if agent_id:
            meta = directory / f"agent-{agent_id}.meta.json"
            if meta.is_file():
                observed = _load_json(str(meta), "agent metadata").get("model")
                if isinstance(observed, str) and observed:
                    row["served_model"] = observed
            transcript = directory / f"agent-{agent_id}.jsonl"
            reads = review_result.called_reads(transcript, toplevel, seat.get("mustRead"))
            if reads is not None:
                row["reads"] = reads
        served[label] = row
    journal = {"runId": directory.name, "workflowName": "dispatch", "args": {"jobs": jobs}}
    return journal, {label: seat["effort"] for label, seat in seats.items()}, \
        {label: seat["tier"] for label, seat in seats.items()}, served, results


def _journal_source(run_id: str, toplevel: Path):
    """(run record, label -> effort, label -> tier, label -> served row, label -> agent result) for one run.

    An agent's label comes from its journal `started` event, else from the served row naming its agent id, and
    the label's latest result wins. A served row whose agent result lists `checked.toolsUsed` takes it as
    `targets`, and one whose agent result's `gaps` is absent or a list takes the item each names as `gaps`, the
    whole list the bounded return clips or counts. A label whose agent transcript `subagents/workflows/<run id>/agent-<agentId>.jsonl` exists (the
    agent of its latest result, else the agent its label names) gets a served row carrying `called`, the
    sorted repo paths `review_result.called_paths` reads from it, and `reads`, the `(path, spans)` pairs
    `review_result.called_reads` observes in it. A run's `args.agents` entry with a valid `mustRead`
    puts that list on the served row of its `review:<key>` label."""
    metrics = _import("orchestration_metrics")
    root = os.environ.get("HARNESS_REVIEW_SESSIONS")
    session = metrics._session_of_run(root).get(run_id) if root else metrics._session_of_run().get(run_id)
    if not session:
        raise ToolError(f"run {run_id} has no workflow journal; record a sidecar panel with --sidecar-result, or a "
                        f"running panel with --seats-file and --workflow-dir", 1)
    journal = json.loads(Path(session, "workflows", run_id + ".json").read_text(encoding="utf-8"))
    served = {row["label"]: row for row in metrics.run_rows(session, run_id, claims={})}
    labels = {row["agent_id"]: label for label, row in served.items() if row.get("agent_id")}
    events = []
    agents = Path(session, "subagents", "workflows", run_id, "journal.jsonl")
    if agents.is_file():
        for line in agents.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line) if line.strip() else {}
            except ValueError as exc:
                raise ToolError(f"{agents}: unreadable journal line: {exc}", 1) from exc
            if isinstance(entry, dict) and entry.get("agentId"):
                events.append(entry)
    for entry in events:
        if entry.get("type") == "started" and entry.get("label"):
            labels[entry["agentId"]] = entry["label"]
    results, agent_of = {}, {}
    for entry in events:
        if entry.get("type") == "result" and entry.get("result") is not None and entry["agentId"] in labels:
            results[labels[entry["agentId"]]] = entry["result"]
            agent_of[labels[entry["agentId"]]] = entry["agentId"]
    for label, row in served.items():
        result = results.get(label) if isinstance(results.get(label), dict) else {}
        checked = result.get("checked")
        if isinstance(checked, dict) and isinstance(checked.get("toolsUsed"), list):
            row["targets"] = checked["toolsUsed"]
        if result and isinstance(result.get("gaps", []), list):
            gap_text = _import("review_result").gap_text
            row["gaps"] = [gap_text(gap) for gap in result.get("gaps", []) if gap_text(gap)]
    for agent_id, label in labels.items():
        agent_of.setdefault(label, agent_id)
    review_result = _import("review_result")
    for agent in _journal_args(journal).get("agents") or []:
        if isinstance(agent, dict) and agent.get("key") and review_result.valid_must_read(agent.get("mustRead")):
            served.setdefault(ENGINE_LABEL + agent["key"], {})["mustRead"] = agent["mustRead"]
    for label, agent_id in agent_of.items():
        transcript = Path(session, "subagents", "workflows", run_id, f"agent-{agent_id}.jsonl")
        called = review_result.called_paths(transcript, toplevel)
        if called is not None:
            must_read = (served.get(label) or {}).get("mustRead")
            served.setdefault(label, {}).update(called=sorted(called),
                                                reads=review_result.called_reads(transcript, toplevel, must_read))
    return journal, metrics.efforts_for(journal), metrics.tiers_for(journal), served, results


def _journal_args(journal: dict) -> dict:
    """A run journal's `args`, parsed when the journal stores them as a JSON string; {} when unreadable."""
    args = journal.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    return args if isinstance(args, dict) else {}


def _dispatch_review(journal: dict, results: dict, served: dict, pins: dict, tiers: dict, root: Path) -> dict:
    """A `dispatch.js` run as the prepared review shape `_sidecar_seats` reads.

    Each job that names its `seat` (and `mandates` and `mustRead`, as `lens_briefs.py` writes them) is one seat. Its deliverable
    is its spill file `<spillDir>/<label>.md` (a relative spillDir resolves against `root`), else its journaled
    result unless that is a digest pointing at a missing spill. `review_result.ingest` normalizes every seat, so
    `sources` holds every valid finding with its seat. A native job's engagement is its `checked.toolsUsed`,
    which ingest requires. Its must-read coverage is judged from the `reads` its transcript shows
    (`_journal_source`), else from that self-report, and the entry's `mustReadEvidence` says which. Each
    coverage entry carries the job's served model, its pinned effort and tier."""
    args = _journal_args(journal)
    jobs = [job for job in args.get("jobs") or [] if isinstance(job, dict) and job.get("seat") and job.get("label")]
    if not jobs:
        raise ToolError(f"dispatch run {journal.get('runId')} names no job `seat`; lens_briefs.py writes one on "
                        f"every review job", 1)
    review_result, dispatch_result = _import("review_result"), _import("dispatch_result")
    result = journal.get("result") if isinstance(journal.get("result"), dict) else {}
    spill = result.get("spillDir") or args.get("spillDir")
    seats = []
    for job in jobs:
        label = job["label"]
        text = None
        if spill:
            path = dispatch_result.deliverable_path(Path(root) / spill, label)
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
        value = results.get(label)
        body = value if text is None and isinstance(value, dict) else None
        if text is None and isinstance(value, str) and not dispatch_result._spill_target(value):
            text = value
        body = body or review_result.text_body(text)
        seat = {"label": job["seat"], "mandates": list(job.get("mandates") or [job["seat"]]),
                "mustRead": job.get("mustRead"),
                "payload": {"structured_output": body} if body else None,
                "record": {"exitCode": 0 if body else None, "schemaValid": body is not None,
                           "engagement": "proven"}}
        observed = (served.get(label) or {}).get("reads")
        if observed is not None:
            seat["reads"] = observed
        seats.append(seat)
    prepared = review_result.ingest(seats)
    for entry, job in zip(prepared["coverage"], jobs):
        row = served.get(job["label"]) or {}
        entry.update(model=row.get("served_model") or row.get("model") or job.get("model"),
                     modelObserved=bool(row.get("served_model")),
                     tier=tiers.get(job["label"]) or job.get("tier"), effort=pins.get(job["label"]) or job.get("effort"))
    prepared["findings"] = [source["finding"] for source in prepared["sources"]]
    return prepared


def _roster_mandates(seat: dict, roster: dict, catalog: dict) -> None:
    """A split seat (one lens across several seat keys) names its mandates only in the roster, so the outcomes it
    reports under keys the catalog lacks stand for its roster mandates. The least covering outcome wins."""
    pinned = [m for m in (roster.get(seat["seat"]) or {}).get("mandates") or [] if m in catalog]
    stray = {key: value for key, value in seat["mandates"].items() if key not in catalog}
    if not pinned or not stray:
        return
    outcome = max(stray.values(), key=OUTCOMES.index)
    seat["mandates"] = {key: value for key, value in seat["mandates"].items() if key in catalog}
    for mandate in pinned:
        seat["mandates"].setdefault(mandate, outcome)


def _catalog_keys(key: str, catalog: dict) -> list[str]:
    """A job mandate as catalog keys: a catalog key names itself, a lens key expands through `lens.seat_mandates`."""
    return [key] if key in catalog else (_seat_mandates(key) or [key])


def _sidecar_seats(prepared: dict, catalog: dict) -> list[dict]:
    """One seat per prepared coverage entry, its mandates keyed by catalog key.

    A job mandate's token is the seat's typed `checked.mandates` value when that map is valid
    (`review_result.mandate_map`), else `not-reached` for an `uncoveredMandates` key, `findings` when a source
    finding names it and `clean` otherwise; `_seat_outcome` bounds it by the seat status and the entry's
    `capabilityPartial` (absent reads as false). A catalog key the valid map keys takes its own token; any other catalog key of a lens key takes the lens key's outcome."""
    sources = prepared.get("sources") or []
    seats = []
    for entry in prepared.get("coverage") or []:
        label = entry.get("label")
        checked = entry.get("checked") if isinstance(entry.get("checked"), dict) else {}
        missing = set(entry.get("uncoveredMandates") or [])
        keys = list(entry.get("mandates") or [])
        typed = _import("review_result").mandate_map(checked, keys)
        raw = checked.get("mandates") if typed else {}
        mandates = {}
        for mandate in keys:
            found = sum(1 for s in sources if s.get("seat") == label
                        and mandate in str((s.get("finding") or {}).get("agent", "")).split(", "))
            token = (typed[mandate] if typed else "not-reached" if mandate in missing
                     else "findings" if found else "clean")
            for key in _catalog_keys(mandate, catalog):
                mandates[key] = _seat_outcome(entry.get("status"), raw.get(key, token), checked.get("stoppedAt"),
                                              entry.get("capabilityPartial") is True)
        seats.append(review_result.seat_evidence(
            seat=label, status=entry.get("status"), stopped=checked.get("stoppedAt"), mandates=mandates,
            targets=checked.get("toolsUsed") or [],
            gaps=[text for text in map(review_result.gap_text, entry.get("gaps") or []) if text], called=None,
            count=entry.get("valid") or 0, tier=entry.get("tier"), effort=entry.get("effort"),
            model=entry.get("model"), observed=bool(entry.get("modelObserved")),
            capability_partial=entry.get("capabilityPartial") is True,
            identity_basis=entry.get("identityBasis"), record=entry.get("record"),
            must_read_evidence=entry.get("mustReadEvidence"), must_read_spans=entry.get("mustReadSpans")))
    return seats


def _supplementary(model, tier) -> bool:
    """True when the registry lists `tier` for `model` only as a supplementary seat: its rows never cover alone. A
    model the registry cannot resolve is not supplementary; a registry that cannot load fails closed, with one
    stderr line naming the error."""
    registry = _import("model_registry")
    try:
        data = registry.load()
    except Exception as err:
        print(f"review_ledger: cannot read the model registry ({err!r}); this seat's rows cover nothing alone",
              file=sys.stderr)
        return True
    entry = registry.row_by_id(model, data)
    return bool(entry) and registry.seat_standing(entry, tier) == "supplementary"


def _frozen_artifact_key(beside: Path, toplevel: Path | None) -> str:
    resolved = beside.resolve()
    return normalize_files(toplevel, [resolved])[0] if toplevel is not None else resolved.as_posix()


def _frozen_decision_artifact(inputs: str, toplevel: Path | None) -> tuple[str | None, list]:
    """`(normalized path, [decision_hash])` for the frozen `decisions.json` in `--inputs`, or `(None, [])`
    when absent or empty."""
    beside = Path(inputs) / "decisions.json"
    if not beside.is_file():
        return None, []
    try:
        hashes = [decision_hash(row) for row in json.loads(beside.read_text(encoding="utf-8"))]
    except (OSError, ValueError, AttributeError) as exc:
        raise ToolError(f"cannot read the frozen decisions {beside}: {exc}") from exc
    return (_frozen_artifact_key(beside, toplevel), hashes) if hashes else (None, [])


def _frozen_input_artifacts(inputs: str, toplevel: Path | None) -> dict[str, str]:
    """`{normalized path: input_hash}` for each frozen `task.json` and `plan.md` in `--inputs`."""
    artifacts = {}
    for name in ("task.json", "plan.md"):
        beside = Path(inputs) / name
        if beside.is_file():
            try:
                artifacts[_frozen_artifact_key(beside, toplevel)] = input_hash(beside.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ToolError(f"cannot read the frozen input {beside}: {exc}") from exc
    return artifacts


def _covered_frozen_artifacts(seat: dict, toplevel, frozen_paths: set[str], names: list, called) -> set[str]:
    """Frozen input artifact paths (`decisions.json`, `task.json`, `plan.md`) that `seat` covered completely with no
    gap naming the artifact. When `mustReadSpans` is present (panel routes), an artifact counts only when one read span
    covers every line of the file (`_reads_whole`); without `mustReadSpans`, falls back to `_engaged`."""
    gaps = seat.get("gaps")
    if not frozen_paths or gaps is None:
        return set()
    spans = seat.get("mustReadSpans")
    if not (isinstance(spans, list) and toplevel is not None):
        return {path for path in frozen_paths if _engaged(path, names, called, gaps)}
    wanted = {os.path.normcase(path): path for path in frozen_paths}
    return {wanted[key] for rel, lines, entry in _must_read_entries(spans, toplevel)
            if (key := os.path.normcase(rel)) in wanted and _reads_whole(lines, entry)
            and not _named_in_gaps(wanted[key], gaps)}


class _RecordContext(NamedTuple):
    roster: dict
    ctx: object
    hashes: dict
    base: dict
    stamp: str
    rid: str
    catalog: dict
    frozen_decisions: tuple = (None, ())
    frozen_inputs: dict | None = None


def _row(base: dict, mandate: str, rule: str, outcome: str, files: dict, total: int, **fields) -> dict:
    """One ledger row. A row that cannot cover holds no files; `unread` counts the subject files it did not read.
    A path a main checkout names inside a linked worktree is stored as the worktree's own path, the key `_held` reads."""
    held = {_bare(path): blob for path, blob in files.items()} if outcome in COVERING_OUTCOMES else {}
    return dict(base, mandate=mandate, ruleHash=rule, outcome=outcome, files=held, unread=total - len(held), **fields)


def _seat_rows(seat, record: _RecordContext) -> list:
    """One row per mandate of `seat`. A covering row holds the files the seat engaged; a seat that claims `clean`
    over no engaged file and no frozen artifact writes `incomplete`."""
    roster, ctx, hashes, base, stamp, rid, catalog, frozen_decisions, frozen_inputs = record
    rows = []
    pinned = roster.get(seat["seat"]) or {}
    tier = seat["tier"] or pinned.get("tier") or _lens_tier(seat["seat"])
    effort = seat["effort"] or pinned.get("effort")
    target_path = _import("review_result").target_path
    names = [normalize_files(ctx.toplevel, [
        _import("verify_claims").resolve_path(ctx.toplevel, rel)])[0]
        for target in seat["targets"] if (rel := target_path(target, ctx.toplevel))]
    called = seat.get("called")
    if called is not None:
        called = normalize_files(ctx.toplevel, [
            _import("verify_claims").resolve_path(ctx.toplevel, path) for path in called])
    diffed = _must_read_engaged(seat.get("mustReadSpans"), ctx.toplevel, hashes)
    engaged = {p: h for p, h in hashes.items() if _engaged(p, names, called, seat.get("gaps"), diffed)}
    dec_path, dec_hashes = frozen_decisions or (None, ())
    frozen_inputs = frozen_inputs or {}
    frozen_paths = ({dec_path} if dec_path else set()) | set(frozen_inputs)
    covered_artifacts = _covered_frozen_artifacts(seat, ctx.toplevel, frozen_paths, names, called)
    stamped = {"supplementary": True} if _supplementary(seat["model"], tier) else {}
    for mandate in sorted(seat["mandates"]):
        rule = rule_hash(mandate, catalog=catalog)
        if rule is None:
            print(f"mandate {mandate} is not in the catalog: no row for seat {seat['seat']}", file=sys.stderr)
            continue
        outcome = seat["mandates"][mandate]
        seat_dec = list(dec_hashes) if (mandate == FROZEN_INPUT_MANDATE and dec_path and dec_path in covered_artifacts) else []
        seat_in = [h for p, h in frozen_inputs.items() if p in covered_artifacts] if mandate == FROZEN_INPUT_MANDATE else []
        if outcome == "clean" and not (engaged or seat_dec or seat_in):
            outcome = "incomplete"
        rows.append(_row(
            base, mandate, rule, outcome, engaged, len(hashes), id=f"{rid}:{seat['seat']}:{mandate}", ts=stamp,
            reviewer="panel", model=seat["model"] or "unknown", modelObserved=seat["observed"],
            identityBasis=seat.get("identityBasis"), tier=tier, effort=effort, seat=seat["seat"],
            findings=seat["count"] if outcome == "findings" else 0, **stamped,
            **({"decision_hashes": seat_dec} if seat_dec else {}),
            **({"input_hashes": seat_in} if seat_in else {})))
    return rows


class RecordRequest(NamedTuple):
    """One review recording request: the CLI's `record` flags as data, so `main` and an in-process caller
    (`post_check`) reach the one recorder with no argument list in between."""
    stage: str
    subject: str
    run: str | None = None
    seats_file: str | None = None
    workflow_dir: str | None = None
    sidecar_result: str | None = None
    inline: str | None = None
    outcome: str | None = None
    mandate: str | None = None
    files: list | None = None
    head: str | None = None
    blobs: str | None = None
    inputs: str | None = None
    from_map: str | None = None
    roster: str | None = None
    author_model: str | None = None
    task: str | None = None

    @classmethod
    def from_args(cls, args) -> "RecordRequest":
        return cls(**{field: getattr(args, field, None) for field in cls._fields})


def _from_origins(path: str, hashes: dict) -> dict:
    """The `from` map `--from` names, as `{path: base blob | null}`. A `prepare` `delta.json` (each path an object
    with `base`, `current` and `hunks`) is refused for a path whose bytes are no longer its `current`."""
    data = _load_json(path, "--from")
    blob = re.compile(r"[0-9a-f]{40,64}")
    if data and all(isinstance(entry, dict) for entry in data.values()):
        origins = {}
        for rel, entry in data.items():
            if not all(isinstance(entry.get(field), str) and blob.fullmatch(entry[field]) for field in ("base", "current")):
                raise ToolError(f"--from {rel}: a delta entry needs a base and a current blob id")
            if rel not in hashes:
                raise ToolError(f"--from names {rel}, which this record does not name")
            if hashes[rel] != entry["current"]:
                raise ToolError(f"--from is stale for {rel}: prepared at {entry['current']}, the recorded bytes hash "
                                f"{hashes[rel]}; run prepare again")
            origins[rel] = entry["base"]
        return origins
    if set(data) != set(hashes) or not all(value is None or (isinstance(value, str) and blob.fullmatch(value))
                                           for value in data.values()):
        raise ToolError("--from must map exactly --files to predecessor blob shas or null")
    return data


def _check_origins(ledger: Ledger, mandate: str, origins: dict | None, hashes: dict, kind: str, inline: str) -> None:
    """The write-time checks on an inline row's fold map: each base blob is covered for the mandate (null stays
    legal for a new file), and a plan or doc over a covered earlier blob carries its base."""
    if origins is not None:
        for path, base in origins.items():
            if base is not None and ledger.covered(mandate, path, base) is None:
                raise ToolError(f"--from {path}: base {base} is not covered for {mandate}, so a row derived from it "
                                f"would cover bytes no seat read")
        return
    if kind in ("plan", "doc") and inline != "fold":
        for path, blob in hashes.items():
            earlier = ledger.base(mandate, path, blob)
            if earlier:
                raise ToolError(f"--inline {inline} over {path} has a covered predecessor {earlier}: pass "
                                f"--from <prepare delta.json> so the row states the base it judged")


def record(request: RecordRequest, repo: Path) -> list:
    """Append the rows this request records and return them, so a caller reads the count it wrote."""
    args = request
    sources = [name for name in ("run", "seats_file", "sidecar_result", "inline") if getattr(args, name) is not None]
    if len(sources) != 1:
        raise ToolError("record needs exactly one of --run, --seats-file, --sidecar-result, --inline")
    if bool(args.seats_file) != bool(args.workflow_dir):
        raise ToolError("--seats-file and --workflow-dir require each other")
    kind = _subject_kind(args.subject)
    catalog = load_catalog()
    if args.inline:
        if args.outcome not in OUTCOMES:
            raise ToolError("--inline needs --outcome " + "|".join(OUTCOMES))
        if not args.mandate:
            raise ToolError("--inline needs --mandate <key>")
    if args.mandate is not None and args.mandate not in catalog:
        raise ToolError(f"--mandate {args.mandate} is not a review_mandates key (review_ledger.py keys)")

    snapshot = None
    if args.head:
        found = _git(repo, ["rev-parse", "--verify", "--quiet", args.head + "^{commit}"])
        snapshot = found.stdout.decode().strip() if found.returncode == 0 else ""
        if not snapshot:
            raise ToolError(f"--head {args.head} names no commit in {repo}")
    ctx = Ctx(repo, snapshot=snapshot)
    frozen_decisions, frozen_inputs = (None, []), {}
    if args.inputs:
        frozen_decisions = _frozen_decision_artifact(args.inputs, ctx.toplevel)
        frozen_inputs = _frozen_input_artifacts(args.inputs, ctx.toplevel)
    frozen = {normalize_files(ctx.toplevel, [path])[0]: sha for path, sha in blob_map(args.blobs).items()} if args.blobs else {}
    files_in = list(args.files or [])
    if args.inline == "fold" and not args.from_map:
        raise ToolError("--inline fold requires --from <map.json>")
    if args.from_map and not files_in:
        files_in = list(_load_json(args.from_map, "--from"))
    files = normalize_files(ctx.toplevel, files_in)
    hashes = {}
    for path, blob in ctx.hash_files(files, frozen).items():
        state = blob if blob is not None else ctx.deleted_hash(path)
        if state is not None:
            hashes[path] = state
        else:
            print(f"file not found, not recorded: {path}", file=sys.stderr)
    if files and not hashes:
        raise ToolError(f"none of the {len(files)} named files resolved in {ctx.toplevel}, so the row would cover "
                        f"nothing: name them relative to the checkout that holds them and record from there")
    origins = _from_origins(args.from_map, hashes) if args.from_map else None
    if args.inline:
        _check_origins(open_ledger(repo), args.mandate, origins, hashes, kind, args.inline)
    for path, blob in hashes.items():
        if path not in frozen:
            continue
        home, inner = owning_repo(ctx.toplevel, path)
        present = _git(home, ["cat-file", "-e", blob + "^{blob}"])
        if present.returncode:
            try:
                written = _git_objects.store_path(home, inner)
            except OSError as exc:
                raise ToolError(f"git hash-object failed: {exc}") from None
            if written != blob:
                raise ToolError(f"--blobs: {blob} for {path} is not an object and disk does not hold its bytes")
    roster = {}
    if args.roster:
        roster = {seat["key"]: seat for seat in _load_roster(args.roster, catalog)}

    author = args.author_model or served_model()
    if author is None:
        author = "unknown"
        print("author model unknown: no readable session transcript (pass --author-model)", file=sys.stderr)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    base = {"stage": args.stage, "subject": args.subject, "task": args.task,
            "session": os.environ.get("CLAUDE_CODE_SESSION_ID"), "head": ctx.head, "authorModel": author}
    rows = []
    if args.inline:
        name, mandate = args.inline, args.mandate
        rows.append(_row(base, mandate, rule_hash(mandate, catalog=catalog), args.outcome, hashes, len(hashes),
                         id=f"{name}:{stamp}:{mandate}", ts=stamp, reviewer=f"inline:{name}", model=None,
                         modelObserved=False, tier=None, effort=None, seat=name, findings=0,
                         **({"from": {_bare(path): blob for path, blob in origins.items()}} if origins is not None else {})))
    else:
        if args.seats_file:
            journal, pins, tiers, served, agent_results = _live_journal_source(
                args.workflow_dir, args.seats_file, ctx.toplevel or repo)
            seats = _sidecar_seats(_dispatch_review(journal, agent_results, served, pins, tiers,
                                                    ctx.toplevel or repo), catalog)
            rid = Path(args.workflow_dir).name
        elif args.run:
            journal, pins, tiers, served, agent_results = _journal_source(args.run, ctx.toplevel or repo)
            if journal.get("workflowName") != "dispatch":
                raise ToolError(f"run {args.run} is a {journal.get('workflowName')!r} workflow: only `dispatch` runs "
                                f"record (the engine return is retired); record a sidecar panel with --sidecar-result")
            seats = _sidecar_seats(_dispatch_review(journal, agent_results, served, pins, tiers,
                                                    ctx.toplevel or repo), catalog)
            rid = args.run
        else:
            seats = _sidecar_seats(_load_json(args.sidecar_result, "--sidecar-result"), catalog)
            rid = Path(args.sidecar_result).stem
        for seat in seats:
            _roster_mandates(seat, roster, catalog)
        empty = sorted(seat["seat"] for seat in seats if not seat["mandates"])
        mute = [key for key in empty if (roster.get(key) or {}).get("mandates")]
        unrostered = [key for key in empty if key not in mute]
        if unrostered:
            print(f"seat(s) {', '.join(unrostered)} returned no mandate outcomes and record nothing", file=sys.stderr)
        if mute:
            raise ToolError(f"roster seat(s) {', '.join(mute)} returned no mandate outcomes: a seat key maps to "
                            f"mandates through the lens catalog, so a key that names no lens records "
                            f"nothing; key each seat by its lens names joined with '+'", 1)
        record_context = _RecordContext(roster=roster, ctx=ctx, hashes=hashes, base=base, stamp=stamp, rid=rid,
                                        catalog=catalog, frozen_decisions=frozen_decisions,
                                        frozen_inputs=frozen_inputs)
        for seat in seats:
            rows.extend(_seat_rows(seat, record_context))
    path = ledger_path(repo)
    if rows and not _append_rows(path, rows):
        raise ToolError(f"cannot append to review ledger {path}", 1)
    return rows


# ---- doctrine paths, rows, keys ---------------------------------------------------------------------------


def is_doctrine_path(path: str) -> bool:
    return _import("harness_edit_skill_reminder", CLAUDE_DIR / "hooks").is_doctrine_path(path)


def cmd_rows(args, repo: Path) -> int:
    if not (args.subject or args.task or args.model):
        raise ToolError("rows needs at least one of --subject, --task, --model")
    rows, corrupt, problem = read_rows(ledger_path(repo))
    if problem:
        print(problem, file=sys.stderr)
    if corrupt:
        print(f"{corrupt} corrupt ledger line(s) skipped", file=sys.stderr)
    picked = [row for row in rows
              if (not args.subject or row.get("subject") == args.subject)
              and (not args.task or row.get("task") == args.task)
              and (not args.model or row.get("model") == args.model)]
    if args.units:
        units: dict = {}
        for row in picked:
            if row.get("reviewer") != "panel" or row.get("stage") != "candidate":
                continue
            unit = f"task:{row['task']}" if row.get("task") else f"run:{str(row.get('id', '')).partition(':')[0]}"
            units.setdefault(unit, set()).update(f for f in (row.get("files") or {}) if (repo / f).exists())
        for unit in sorted(u for u in units if units[u]):
            print(f"{unit}\t{','.join(sorted(units[unit]))}")
    elif args.json:
        print(json.dumps(picked))
    else:
        for row in picked:
            print("\t".join(str(row.get(k)) for k in ("id", "stage", "subject", "mandate", "outcome", "model")))
    return 0


def cmd_keys(args, repo: Path) -> int:
    if args.stage:
        print("\n".join(candidate_keys()))
        return 0
    catalog = load_catalog()
    if args.check:
        claude_dir = _claude_dir()
        problems = check_keys(catalog, claude_dir, _lens_sets())
        admission = check_admission(_audit_lenses(), claude_dir)
        if admission is None:
            print(f"admission cross-check did not run: {claude_dir / ADMISSION_DOC} absent", file=sys.stderr)
        problems += admission or []
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    print("\n".join(sorted(catalog)))
    return 0


# ---- CLI --------------------------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ToolError(f"{message}\n\n{USAGE.rstrip()}")


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="review_ledger.py", usage=USAGE,
                     formatter_class=argparse.RawDescriptionHelpFormatter,
                     description="The review ledger.", fromfile_prefix_chars="@")
    subs = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    plan = subs.add_parser("plan")
    plan.add_argument("--stage", required=True, choices=STAGES)
    plan.add_argument("--subject", required=True)
    plan.add_argument("--roster", required=True)
    plan.add_argument("--task", help="the task whose rigor decides a prose-only harness scope")
    plan.add_argument("--files", nargs="+")
    plan.add_argument("--files-from", help="a file of paths, one per line; the same list as --files")
    plan.add_argument("--ignore-ledger", action="store_true")

    record = subs.add_parser("record")
    record.add_argument("--stage", required=True, choices=STAGES)
    record.add_argument("--subject", required=True)
    record.add_argument("--run")
    record.add_argument("--seats-file", help="label-to-launched-seat map for an in-run panel")
    record.add_argument("--workflow-dir", help="live subagents/workflows/<run id> directory; requires --seats-file")
    record.add_argument("--sidecar-result")
    record.add_argument("--inline")
    record.add_argument("--outcome")
    record.add_argument("--mandate")
    record.add_argument("--files", nargs="+")
    record.add_argument("--files-from", help="a file of paths, one per line; the same list as --files")
    record.add_argument("--head", help="the commit the review read: rows hash its blobs and carry it as their head")
    record.add_argument("--blobs", help="a JSON map of path to the blob sha the review read (a fold's pre-fold "
                                        "bytes): rows hash those paths as these blobs, never the disk")
    record.add_argument("--inputs", help="the directory of frozen audit inputs: decisions.json, task.json, plan.md")
    record.add_argument("--from", dest="from_map",
                        help="base blobs per path ({path: blob|null}) or a prepare delta.json; required for --inline fold")
    record.add_argument("--roster")
    record.add_argument("--author-model")
    record.add_argument("--task")

    uncovered = subs.add_parser("uncovered")
    uncovered.add_argument("--files", nargs="+")
    uncovered.add_argument("--files-from", help="a file of paths, one per line; the same list as --files")
    uncovered.add_argument("--mandates", required=True)

    rows = subs.add_parser("rows")
    rows.add_argument("--subject")
    rows.add_argument("--task")
    rows.add_argument("--model")
    rows.add_argument("--json", action="store_true")
    rows.add_argument("--units", action="store_true")

    keys = subs.add_parser("keys")
    keys.add_argument("--check", action="store_true")
    keys.add_argument("--stage", choices=("candidate",))
    return parser


def _refuse_retired(argv: list) -> None:
    """Exit 2 naming the replacement for a retired command or flag, before argparse reports it as unknown."""
    if not argv:
        return
    if argv[0] in RETIRED_COMMANDS:
        raise ToolError(f"`{argv[0]}` is retired: {RETIRED_COMMANDS[argv[0]]}")
    for token in argv[1:]:
        flag = token.partition("=")[0]
        if flag in RETIRED_FLAGS.get(argv[0], {}):
            raise ToolError(f"`{argv[0]} {flag}` is retired: {RETIRED_FLAGS[argv[0]][flag]}")


def _dispatch(argv, repo=None):
    argv = list(argv)
    _refuse_retired(argv)
    args = _build_parser().parse_args(argv)
    if getattr(args, "files_from", None) is not None:
        args.files = (args.files or []) + load_files_from(args.files_from)
    if args.command == "uncovered" and args.files is None:
        raise ToolError("uncovered needs --files or --files-from")
    repo = Path(repo or harness_root())
    if args.command == "record":
        record(RecordRequest.from_args(args), repo)
        return 0
    handler = {"plan": cmd_plan, "uncovered": cmd_uncovered, "rows": cmd_rows, "keys": cmd_keys}[args.command]
    return handler(args, repo)


def _guard(work, *args):
    """(return value, exit code) for `work(*args)`, printing the CLI's error and mapping it to its status. The command
    asks each repository fact of git once (`review_snapshot.repo_facts`)."""
    try:
        with review_snapshot.repo_facts():
            return work(*args), 0
    except LedgerUnreadable as exc:
        print(exc, file=sys.stderr)
        return None, 2
    except ToolError as exc:
        print(exc, file=sys.stderr)
        return None, exc.code


def run(argv, repo=None) -> tuple[int, str, str]:
    """One CLI command in process: (exit code, stdout, stderr). `main` is this without the streams."""
    code, value, out, err = attempt(_dispatch, list(argv), repo)
    return (code if code else (value or 0)), out, err


def attempt(work, *args) -> tuple[int, object, str, str]:
    """`work(*args)` with the CLI's error mapping and captured streams: (code, return value, stdout, stderr).

    `code` is nonzero only for a LedgerUnreadable or ToolError; a command's own status is its return value."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        value, code = _guard(work, *args)
    return code, value, out.getvalue(), err.getvalue()


def main(argv=None, repo=None) -> int:
    value, code = _guard(_dispatch, sys.argv[1:] if argv is None else argv, repo)
    return code if code else (value or 0)


if __name__ == "__main__":
    sys.exit(main())
