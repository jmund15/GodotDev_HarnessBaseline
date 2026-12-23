#!/usr/bin/env python3
"""
baseline_identity.py -- one identity scanner for the shared repo: diff, tree and push.

A "profile" is the plaintext, consumer-side set of tokens that must never leak into
the public baseline repo: lock substitution values, `identity.abbreviations`,
PascalCase/camelCase concatenations of those, home-path shapes derived from
`USERPROFILE`/`HOME`, topology tokens (subsystem ids/paths and declared type names),
and `content_nouns`. `build_profile()` builds it from already-loaded inputs.

Every mode shares one extraction pass over each line, which also flags a Claude session link:

  scan_changed(diff_text, profile)   compares extracted candidates against the
                                      PLAINTEXT profile directly. Added diff lines
                                      only. Runs in a consumer, where the plaintext
                                      profile already exists.

  scan_tree(repo_root, digests)      compares extracted candidates, HASHED, against
                                      SHA-256 digests loaded from a digests file.
                                      Every line of every `git ls-files` entry. Runs
                                      in the (public) baseline repo, which must never
                                      hold a consumer's plaintext values.

  pre-push [--shared] REMOTE URL      the git hook mode: scans what a push to the shared repo would send.
                                      `install-push-hook --clone <dir>` wires a clone of the shared repo.

`digest --out <file>` builds this consumer's profile from its own repo and writes
(or replaces) its source entry in a digests file, so a public repo can carry hashes
only. The scanner never edits a scanned file.

Matching semantics: `name` and `concatenation` match case-insensitively over word
runs -- each line is split into alphabetic segments, each segment is further split
on camelCase boundaries, and every contiguous run of 1-3 of the resulting words
(lowercased, joined with no separator, including a run that crosses a single
space/underscore/hyphen) is tested against the digests. `abbreviation` keeps the
older boundary rule instead: an exact uppercase whole token, or a lowercase token
adjacent to `_`/`-`. `home`, `topology` and `noun` match a whole token exactly,
case-sensitively.

`digest`'s consumer label is the first 12 hex characters of
`sha256(f"{baseline_repo}|{root_name}")` -- stated once here; do not restate the
join format elsewhere.

A topology candidate (subsystem id, subsystem path, or declared type name) only
becomes a topology token when it is a COMPOUND of at least two camelCase, snake
or kebab words, AND it occurs zero times in the pinned baseline `template/`
tree at digest time -- the same absence rule `content_nouns` is seeded with
(S3 fix2, 2026-09-14; see `_topology_word_count` and `_pinned_template_tokens`).
A single generic word (a subsystem id like `tests`, a type name like `State`)
never becomes a topology token, compound or not. In a real consumer, the
pinned tree is read through `baseline_sync.ensure_baseline`'s object-store
batch reader against the already-synced `.claude/.cache/baseline-repo` cache
clone -- never a working tree, and never attempted before that cache exists,
so a pre-first-sync consumer builds an unfiltered (absence-check-skipped)
profile rather than fail. A test fixture (or `--baseline-dir`) supplies
`template_tokens` directly to `build_profile()`/`build_profile_for_repo()`,
so no test needs network access or a real baseline clone.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import os
import pickle
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

TOKEN_KINDS = ("name", "abbreviation", "concatenation", "home", "topology", "noun")
MIN_TOPOLOGY_NAME_LEN = 5
MIN_HOME_USER_LEN = 5
# Kinds hashed on their LOWERCASED value, matched via case-insensitive word runs
# or a case-folded boundary rule. `home`/`topology`/`noun` stay exact-case.
_LOWERED_KINDS = frozenset({"name", "concatenation", "abbreviation"})
DEFAULT_SUBSYSTEMS_PATH = ".claude/skills/project_subsystems/SKILL.md"


class IdentityError(RuntimeError):
    """The digests file is missing, unparseable, or internally inconsistent."""


class Hit:
    """A single identity match: `{path, line, token_kind, token_digest, excerpt}`.

    `token_digest` is the first 12 hex characters of the token's SHA-256. The id
    (`path:line:token_kind:token_digest`) is what `--accept-hit` takes verbatim.
    """

    __slots__ = ("path", "line", "token_kind", "token_digest", "excerpt", "detail")

    def __init__(self, path: str, line: int, token_kind: str, token_digest: str, excerpt: str,
                 detail: str = "") -> None:
        self.path = path
        self.line = line
        self.token_kind = token_kind
        self.token_digest = token_digest
        self.excerpt = excerpt
        self.detail = detail  # the transcript a leak-gate hit matched; "" for an identity hit

    @property
    def id(self) -> str:
        return f"{self.path}:{self.line}:{self.token_kind}:{self.token_digest}"

    def to_dict(self) -> dict:
        return {
            "path": self.path, "line": self.line, "token_kind": self.token_kind,
            "token_digest": self.token_digest, "excerpt": self.excerpt,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug aid only
        return f"Hit({self.id!r}, {self.excerpt!r})"


def _digest_full(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _pascal(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def _camel(s: str) -> str:
    return s[:1].lower() + s[1:] if s else s


# ---------------------------------------------------------------------------
# Profile construction (pure function of already-loaded inputs; a caller such as
# the `digest` subcommand owns reading the lock, SKILL.md and adaptation.json).
# ---------------------------------------------------------------------------

def build_profile(
    *,
    substitutions: dict | None = None,
    abbreviations: list | None = None,
    subsystems: list | None = None,
    type_names: list | None = None,
    content_nouns: list | None = None,
    home_users: list | None = None,
    template_tokens: set | frozenset | None = None,
) -> dict:
    """Build the plaintext, consumer-side profile: `{kind: set[str]}`.

    `type_names` is expected pre-filtered for framework declarations by the
    caller; this function applies only the length-5 exclusion, because that rule is
    profile-shape (§3), not a file-tree-walking concern.

    `template_tokens` is the whole-token vocabulary of the pinned baseline
    `template/` tree at digest time (see module docstring). A topology
    candidate (subsystem id/path or declared type name) is added only when it
    is a compound of >= 2 camelCase/snake/kebab words AND absent from
    `template_tokens` (empty/`None` `template_tokens` -- e.g. a caller that
    has not resolved the pinned tree -- means every compound candidate passes
    the absence half of the test).
    """
    substitutions = substitutions or {}
    abbreviations = [a for a in (abbreviations or []) if a]
    subsystems = subsystems or []
    type_names = type_names or []
    content_nouns = content_nouns or []
    home_users = [u for u in (home_users or []) if u]
    tree_tokens = set(template_tokens) if template_tokens else set()

    names = {v for v in substitutions.values() if isinstance(v, str) and v}
    abbrevs = set(abbreviations)

    bases = sorted(names | abbrevs)
    concatenations = set()
    for a in bases:
        for b in bases:
            if a == b:
                continue
            concatenations.add(_pascal(a) + _pascal(b))
            concatenations.add(_camel(a) + _pascal(b))

    home_paths: set[str] = set()
    for user in home_users:
        home_paths.update({
            f"C:/Users/{user}", f"C:\\Users\\{user}",
            f"/c/Users/{user}", f"/home/{user}",
        })
        if len(user) >= MIN_HOME_USER_LEN:
            home_paths.add(user)  # the contributor's bare user name (§3)

    def _is_topology_token(candidate: str) -> bool:
        return _topology_word_count(candidate) >= 2 and candidate not in tree_tokens

    topology: set[str] = set()
    for entry in subsystems:
        sid = entry.get("id") if isinstance(entry, dict) else None
        if sid and _is_topology_token(str(sid)):
            topology.add(str(sid))
        for p in (entry.get("paths") if isinstance(entry, dict) else None) or []:
            cleaned = str(p).rstrip("/")
            if cleaned and _is_topology_token(cleaned):
                topology.add(cleaned)
    for t in type_names:
        if t and len(t) >= MIN_TOPOLOGY_NAME_LEN and _is_topology_token(t):
            topology.add(t)

    nouns = {n for n in content_nouns if n}

    return {
        "name": names,
        "abbreviation": abbrevs,
        "concatenation": concatenations,
        "home": home_paths,
        "topology": topology,
        "noun": nouns,
    }


def digest_kinds(profile: dict) -> dict[str, list]:
    """Hash every profile value per kind: `{kind: [sha256, ...]}`, sorted, deduped.

    `name`/`concatenation`/`abbreviation` are hashed lowercased, so the scan side's
    case-insensitive matching compares like with like; `home`/`topology`/`noun`
    are hashed as authored (see module docstring: Matching semantics).
    """
    result: dict[str, list] = {}
    for kind in TOKEN_KINDS:
        values = profile.get(kind, ())
        if kind in _LOWERED_KINDS:
            values = {v.lower() for v in values}
        result[kind] = sorted({_digest_full(v) for v in values})
    return result


# ---------------------------------------------------------------------------
# Shared candidate extraction — the SAME shapes on both the digest-building side
# and the scan side, so hash comparison is symmetric.
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
# A bare user name may join words with `-`, `_` or `.`; `_WORD_RE` splits it, so the home kind also tries
# each joined run whole.
_JOINED_RUN_RE = re.compile(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)+")
_PATH_RE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
_SESSION_RE = re.compile(r"claude\.ai/code/session_[A-Za-z0-9]{20,}")  # a real id; fixtures use short ones
_HOME_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]Users[\\/]|/(?:[A-Za-z]/)?Users/|/home/)[^\\/\s\"']+"
)

# Word-run engine for `name`/`concatenation` (see module docstring: Matching
# semantics). `_ALPHA_RUN_RE` finds alphabetic runs; a run continues into the
# next one only across a single space/underscore/hyphen (spaced/snake/kebab
# forms), so unrelated prose two words apart never gets joined. `_CAMEL_WORD_RE`
# further splits one run on camelCase boundaries.
_ALPHA_RUN_RE = re.compile(r"[A-Za-z]+")
_CAMEL_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
_RUN_JOIN_CHARS = frozenset(" _-")
_RUN_WORD_KINDS = ("name", "concatenation")
_MAX_RUN_WORDS = 3
# Whole-token kinds unaffected by the word-run rewrite: exact case, exact string.
_EXACT_WORD_KINDS = ("topology", "noun", "home")


def _camel_words(segment: str) -> list[str]:
    return _CAMEL_WORD_RE.findall(segment)


_TOPOLOGY_SPLIT_RE = re.compile(r"[_\-/]+")


def _topology_word_count(token: str) -> int:
    """Count camelCase/snake/kebab words in a single topology CANDIDATE token
    (an id, a path segment, or a declared type name) -- not a line. Splits on
    `_`/`-`/`/` first, then camelCase-splits each piece, so `wizard` -> 1,
    `wizardGuild`/`wizard_guild`/`wizard-guild` -> 2, `AI` -> 1 (§3 compound
    rule)."""
    return sum(len(_camel_words(part)) for part in _TOPOLOGY_SPLIT_RE.split(token) if part)


def _line_word_runs(line: str) -> list[list[str]]:
    """Group camelCase-split alphabetic words into runs. A run continues across
    a gap of exactly one space, underscore or hyphen; any wider gap (or none at
    all between unrelated segments) starts a new run."""
    runs: list[list[str]] = []
    current: list[str] = []
    prev_end = None
    for m in _ALPHA_RUN_RE.finditer(line):
        if prev_end is not None:
            gap = line[prev_end:m.start()]
            if len(gap) != 1 or gap not in _RUN_JOIN_CHARS:
                if current:
                    runs.append(current)
                current = []
        current.extend(_camel_words(m.group(0)))
        prev_end = m.end()
    if current:
        runs.append(current)
    return runs


def _run_windows(line: str):
    """Every contiguous run of 1-3 words, lowercased and joined without a
    separator."""
    for words in _line_word_runs(line):
        lowered = [w.lower() for w in words]
        n = len(lowered)
        for i in range(n):
            for length in range(1, min(_MAX_RUN_WORDS, n - i) + 1):
                yield "".join(lowered[i:i + length])


def _abbreviation_candidates(line: str):
    """Whole alphanumeric tokens eligible for the abbreviation boundary rule:
    an exact-uppercase token, or any-case token adjacent to `_`/`-`."""
    for m in _WORD_RE.finditer(line):
        token = m.group(0)
        before = line[m.start() - 1] if m.start() > 0 else ""
        after = line[m.end()] if m.end() < len(line) else ""
        if token == token.upper() or before in "_-" or after in "_-":
            yield token.lower()


def _make_hit(path: str, line_no: int, kind: str, token: str, content: str) -> Hit:
    full = _digest_full(token)
    return Hit(path=path, line=line_no, token_kind=kind, token_digest=full[:12],
               excerpt=content.strip()[:160])


def _may_hit(text: str, digest_sets: dict) -> bool:
    """False when no line of `text` can hold a hit. It hashes each distinct token once, so a clean file, the usual
    case, skips the line-by-line scan. No token shape spans a line break; `_abbreviation_candidates` also takes a
    token at a line's edge, so every word is tried here."""
    if _SESSION_RE.search(text):
        return True
    words = set(_WORD_RE.findall(text))
    tokens = words.union(_run_windows(text), (word.lower() for word in words), _JOINED_RUN_RE.findall(text),
                         _PATH_RE.findall(text), _HOME_RE.findall(text))
    return not set().union(*digest_sets.values()).isdisjoint(map(_digest_full, tokens))


def _scan_line(path: str, line_no: int, content: str, digest_sets: dict) -> list:
    hits = []
    for window in _run_windows(content):
        digest = _digest_full(window)
        for kind in _RUN_WORD_KINDS:
            if digest in digest_sets.get(kind, ()):
                hits.append(_make_hit(path, line_no, kind, window, content))
    for candidate in _abbreviation_candidates(content):
        if _digest_full(candidate) in digest_sets.get("abbreviation", ()):
            hits.append(_make_hit(path, line_no, "abbreviation", candidate, content))
    for m in _WORD_RE.finditer(content):
        token = m.group(0)
        digest = _digest_full(token)
        for kind in _EXACT_WORD_KINDS:
            if digest in digest_sets.get(kind, ()):
                hits.append(_make_hit(path, line_no, kind, token, content))
    for tok in _JOINED_RUN_RE.findall(content):
        if _digest_full(tok) in digest_sets.get("home", ()):
            hits.append(_make_hit(path, line_no, "home", tok, content))
    for tok in _PATH_RE.findall(content):
        if _digest_full(tok) in digest_sets.get("topology", ()):
            hits.append(_make_hit(path, line_no, "topology", tok, content))
    for tok in _HOME_RE.findall(content):
        if _digest_full(tok) in digest_sets.get("home", ()):
            hits.append(_make_hit(path, line_no, "home", tok, content))
    for tok in _SESSION_RE.findall(content):
        hits.append(_make_hit(path, line_no, "session", tok, content))
    return hits


# ---------------------------------------------------------------------------
# scan_changed — added diff lines only, against the plaintext profile.
# ---------------------------------------------------------------------------

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_NEW_FILE_RE = re.compile(r"^\+\+\+ (?:b/(.+)|/dev/null)$")
_NO_HEADER_PATH = "<diff with no file header>"


def _digest_sets(profile: dict) -> dict:
    """The profile's digests per kind, built at its first scan and kept on it: a caller scans hundreds of files."""
    if "digest_sets" in profile:
        return profile["digest_sets"]
    digest_sets = {kind: set(v) for kind, v in digest_kinds(profile).items()}
    # The baseline's stored digests (`build_profile_for_repo`) are what the publish audit scans against.
    for kind, values in (profile.get("stored_digests") or {}).items():
        digest_sets.setdefault(kind, set()).update(values)
    profile["digest_sets"] = digest_sets
    return digest_sets


def scan_changed(diff_text: str, profile: dict) -> list:
    """Scan only added lines of a unified diff against the plaintext `profile`.

    Reuses `_scan_line`'s digest comparison against a digest set built from the
    plaintext profile in-process, so both scan modes share one matching engine.
    """
    digest_sets = _digest_sets(profile)
    may_hit = _may_hit(diff_text, digest_sets)
    hits: list = []
    groups: list = []  # (path, [(line, text)]): lines adjacent in the new file, for the leak gate
    path = None
    line_no = None
    open_group = False  # the last body line was an added one, so the next added line is adjacent to it
    for raw in diff_text.splitlines():
        file_m = _NEW_FILE_RE.match(raw)
        if file_m:
            path = file_m.group(1)
            line_no = None
            open_group = False
            continue
        if raw.startswith("---"):
            continue
        hunk_m = _HUNK_RE.match(raw)
        if hunk_m:
            line_no = int(hunk_m.group(1))
            open_group = False
            continue
        if raw.startswith("+"):
            where = path or _NO_HEADER_PATH
            if may_hit:
                hits.extend(_scan_line(where, line_no or 0, raw[1:], digest_sets))
            if open_group:
                groups[-1][1].append((line_no or 0, raw[1:]))
            else:
                groups.append((where, [(line_no or 0, raw[1:])]))
            open_group = True
            if line_no is not None:
                line_no += 1
        elif raw.startswith(" "):
            open_group = False  # an unchanged line sits between the added ones
            if line_no is not None:
                line_no += 1
        # '-' (removed) lines and diff metadata neither advance the "+" counter nor split a group.
    leaks = profile.get("leaks")
    if leaks is not None:
        hits.extend(leaks.scan_groups(groups))
    return hits


# ---------------------------------------------------------------------------
# scan_tree — every git-tracked line, against SHA-256 digests.
# ---------------------------------------------------------------------------

def load_digests(path: Path) -> dict:
    """Load and validate a digests file; return the per-kind union of digests.

    Raises `IdentityError` when the file is absent, unparseable, or a source's
    `kinds` list is empty although its `counts` entry for that kind is non-zero.
    """
    if not path.is_file():
        raise IdentityError(f"identity digests file missing: {path}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IdentityError(f"identity digests file unparseable: {path}: {exc}") from exc
    return _digest_sets_from_doc(doc, path)


def _digest_sets_from_doc(doc, path) -> dict:
    """A parsed digests document's per-kind union; `path` names it in errors."""
    sources = doc.get("sources") if isinstance(doc, dict) else None
    if sources is None:
        raise IdentityError(f"identity digests file missing 'sources': {path}")
    merged: dict[str, set] = {kind: set() for kind in TOKEN_KINDS}
    for source in sources:
        counts = source.get("counts") or {}
        kinds = source.get("kinds") or {}
        label = source.get("label", "<unlabeled>")
        for kind in TOKEN_KINDS:
            values = kinds.get(kind) or []
            if counts.get(kind, 0) and not values:
                raise IdentityError(
                    f"identity digests source {label!r} has a non-zero {kind} "
                    f"count but an empty {kind} kind list"
                )
            merged[kind].update(values)
    return merged


def scan_tree(repo_root: Path, digests: Path) -> list:
    """Scan every line of every `git ls-files` entry under `repo_root` for a
    digest match. Raises `IdentityError` for an unusable digests file."""
    digest_sets = load_digests(digests)
    result = subprocess.run(
        ["git", "ls-files"], cwd=repo_root,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, stdin=subprocess.DEVNULL,
    )
    hits: list = []
    for rel in result.stdout.decode("utf-8", errors="replace").splitlines():
        rel = rel.strip()
        if not rel:
            continue
        try:
            text = (repo_root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _may_hit(text, digest_sets):
            for i, line in enumerate(text.splitlines(), 1):
                hits.extend(_scan_line(rel, i, line, digest_sets))
    return hits


# ---------------------------------------------------------------------------
# `digest` subcommand — run in a consumer; builds that consumer's real profile.
# ---------------------------------------------------------------------------

_YAML_FENCE_RE = re.compile(r"```yaml\n(.*?)```", re.DOTALL)
_SUBSYSTEM_ITEM_RE = re.compile(
    r"^[ \t]*-[ \t]*id:[ \t]*(\S+)[ \t]*\n[ \t]*paths:[ \t]*\[([^\]]*)\]",
    re.MULTILINE,
)


def parse_subsystems_yaml(text: str) -> list[dict]:
    """Parse the `subsystems:` fenced YAML block's `id`/`paths` rows.

    Hand-rolled for this one authored shape (no `yaml` module is a project
    dependency); `summary` and any other key are ignored.
    """
    block = ""
    for m in _YAML_FENCE_RE.finditer(text):
        if "subsystems:" in m.group(1):
            block = m.group(1)
            break
    out = []
    for m in _SUBSYSTEM_ITEM_RE.finditer(block):
        sid = m.group(1).strip()
        paths = [p.strip() for p in m.group(2).split(",") if p.strip()]
        out.append({"id": sid, "paths": paths})
    return out


def _load_lock(repo_root: Path) -> dict:
    lock_path = repo_root / ".claude" / "baseline.lock.json"
    if not lock_path.is_file():
        return {}
    try:
        return json.loads(_load_baseline_sync().read_path_bytes(lock_path).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _home_users() -> list[str]:
    users = []
    for var in ("USERPROFILE", "HOME"):
        val = os.environ.get(var)
        if not val:
            continue
        name = Path(val.replace("\\", "/")).name
        if name:
            users.append(name)
    return sorted(set(users))


def _collect_type_names(repo_root: Path, subsystem_paths: list[str]) -> list[str]:
    tools_dir = str(Path(__file__).resolve().parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from type_decls import declared_types  # lazy: fixtures that import this module copy no sibling helper

    names: set[str] = set()
    for rel in subsystem_paths:
        base = repo_root / rel
        if not base.is_dir():
            continue
        for p in base.rglob("*.cs"):
            if "jmodot" in str(p).lower():
                continue  # framework declarations are excluded from topology (§3)
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line in text.splitlines():
                names.update(declared_types(line))
    return sorted(names)


_BASELINE_CACHE_RELPATH = ".claude/.cache/baseline-repo"


def _load_baseline_sync():
    """Import the sibling `baseline_sync` module by file path, the same way
    this module's own test suite loads `baseline_identity` -- both live in
    `template/.claude/tools/`, and neither is installed as a package."""
    tools_dir = Path(__file__).resolve().parent
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import baseline_sync  # type: ignore
    return baseline_sync


def _pinned_template_tokens(
    repo_root: Path, lock: dict, baseline_dir: str | None = None, source=None,
) -> set[str]:
    """The whole exact-case candidate vocabulary (`_WORD_RE`) of the pinned
    baseline `template/` tree, read through git's object store via
    `baseline_sync.ensure_baseline` -- never a working tree (module docstring:
    topology absence rule). Used only by `build_profile_for_repo`; a test (or
    a caller that already has this set) should pass `template_tokens` to
    `build_profile()`/`build_profile_for_repo()` directly instead of calling
    this function, so no test needs network access or a real baseline clone.

    Returns an empty set -- absence-check skipped, not failed -- when the
    lock has no `baseline_repo` or the local baseline cache has not been
    created yet (no sync has run). `baseline_dir` overrides the cache clone
    with an already-local baseline checkout, exactly like `baseline_sync`'s
    own `--baseline-dir` flag, and needs no network.
    """
    return _pinned_baseline_vocabulary(repo_root, lock, baseline_dir, source)[0]


STORED_DIGESTS_RELPATH = "tools/identity_digests.json"


def _pinned_baseline_vocabulary(
    repo_root: Path, lock: dict, baseline_dir: str | None = None, source=None,
) -> tuple[set[str], dict]:
    """`(template tokens, stored digests)` from one read of the pinned baseline: the tokens are
    `_pinned_template_tokens`'; the stored digests are the per-kind union of the baseline's
    `tools/identity_digests.json`, the set the publish audit scans every shipped line against, so a
    checkout whose live profile lacks a stored token (no submodule checkout, a moved type) still
    refuses it. Both are empty when the baseline cannot be read, as for the tokens."""
    if not lock.get("baseline_repo"):
        return set(), {}
    if not baseline_dir and not (repo_root / _BASELINE_CACHE_RELPATH).is_dir():
        return set(), {}
    baseline_sync = _load_baseline_sync()
    owned = source is None
    if owned:
        try:
            source = baseline_sync.ensure_baseline(lock, repo_root, baseline_dir)
        except baseline_sync.BaselineError as exc:
            raise IdentityError(f"could not resolve pinned template tree: {exc}") from exc
    try:
        listing = subprocess.run(
            ["git", "-C", str(source.path), "ls-tree", "-r", "--name-only",
             f"{source.sha}:template"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, stdin=subprocess.DEVNULL,
        )
        tokens: set[str] = set()
        for relpath in listing.stdout.decode("utf-8", errors="replace").splitlines():
            relpath = relpath.strip()
            if not relpath:
                continue
            blob = source.read(relpath)
            if blob is None:
                continue
            tokens.update(_WORD_RE.findall(blob.decode("utf-8", errors="ignore")))
        stored: dict = {}
        read_repo = getattr(source, "read_repo", None)
        raw = read_repo(STORED_DIGESTS_RELPATH) if read_repo else None
        if raw:
            where = f"{source.sha}:{STORED_DIGESTS_RELPATH}"
            try:
                doc = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise IdentityError(f"identity digests file unparseable: {where}: {exc}") from exc
            stored = _digest_sets_from_doc(doc, where)
        return tokens, stored
    finally:
        if owned:
            source.close()


def build_profile_for_repo(
    repo_root: Path, subsystems_rel_path: str | None = None, abbrev_csv: str | None = None,
    template_tokens: set | frozenset | None = None, baseline_dir: str | None = None, source=None,
) -> dict:
    """Build the real profile for the consumer rooted at `repo_root`.

    `subsystems_rel_path` (default `DEFAULT_SUBSYSTEMS_PATH`) locates the
    `subsystems:` SKILL.md; `adaptation.json` is read from that same directory
    (§8: adaptation data lives beside it, in `project_subsystems`). No legacy
    project-specific directory name is hardcoded here (report Q4 / no-legacy-name).
    `abbrev_csv` is used only when the consumer lock has no
    `identity.abbreviations` -- a lock value always wins.

    `template_tokens`, when given, is passed straight to `build_profile()` and
    no tree is read (the test/offline path). When omitted (`None`), this
    function resolves it itself via `_pinned_template_tokens` -- the real
    consumer path -- using `baseline_dir` if given (no network) or the synced
    `.claude/.cache/baseline-repo` cache clone otherwise.
    """
    lock = _load_lock(repo_root)
    substitutions = lock.get("substitutions") or {}
    lock_abbreviations = (lock.get("identity") or {}).get("abbreviations") or []
    if lock_abbreviations:
        abbreviations = lock_abbreviations
    else:
        abbreviations = [a.strip() for a in (abbrev_csv or "").split(",") if a.strip()]

    subsystems_rel_path = subsystems_rel_path or DEFAULT_SUBSYSTEMS_PATH
    skill_path = repo_root / subsystems_rel_path
    subsystems: list[dict] = []
    content_nouns: list[str] = []
    if skill_path.is_file():
        subsystems = parse_subsystems_yaml(skill_path.read_text(encoding="utf-8"))
        if not subsystems:
            raise IdentityError(
                f"{subsystems_rel_path} exists but parsed to zero subsystem rows "
                "-- check the `subsystems:` fenced YAML block's `- id: / paths:` shape"
            )
        adaptation_path = skill_path.parent / "adaptation.json"
        if adaptation_path.is_file():
            try:
                content_nouns = json.loads(
                    adaptation_path.read_text(encoding="utf-8")
                ).get("content_nouns") or []
            except (OSError, json.JSONDecodeError):
                content_nouns = []

    subsystem_paths = sorted({p for s in subsystems for p in s.get("paths", [])})
    type_names = _collect_type_names(repo_root, subsystem_paths)

    stored: dict = {}
    if template_tokens is None:
        template_tokens, stored = _pinned_baseline_vocabulary(repo_root, lock, baseline_dir, source)

    profile = build_profile(
        substitutions=substitutions, abbreviations=abbreviations,
        subsystems=subsystems, type_names=type_names,
        content_nouns=content_nouns, home_users=_home_users(),
        template_tokens=template_tokens,
    )
    if stored:
        profile["stored_digests"] = {kind: sorted(values) for kind, values in stored.items() if values}
    return profile


def _consumer_label(baseline_repo: str, root_name: str) -> str:
    return hashlib.sha256(f"{baseline_repo}|{root_name}".encode("utf-8")).hexdigest()[:12]


def file_modes(ls_output: bytes) -> dict[str, str]:
    """{path: mode} from NUL-separated `git ls-tree -z` or `git ls-files -s -z` output: the one reader of
    which paths are executable (a `100755` mode)."""
    modes: dict[str, str] = {}
    for entry in ls_output.split(b"\0"):
        if entry:
            meta, _, path = entry.decode("utf-8", errors="replace").partition("\t")
            modes[path] = meta.split(" ", 1)[0]
    return modes


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    path.write_bytes(normalized.encode("utf-8"))


def cmd_digest(
    out: Path, repo_root: Path, subsystems_rel_path: str | None = None,
    abbrev_csv: str | None = None, baseline_dir: str | None = None,
) -> int:
    profile = build_profile_for_repo(
        repo_root, subsystems_rel_path, abbrev_csv, baseline_dir=baseline_dir,
    )
    lock = _load_lock(repo_root)
    label = _consumer_label(lock.get("baseline_repo") or "", repo_root.name)
    counts = {kind: len(profile.get(kind, ())) for kind in TOKEN_KINDS}
    kinds = digest_kinds(profile)

    doc: dict = {"version": 1, "sources": []}
    if out.is_file():
        try:
            existing = json.loads(out.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("sources"), list):
                doc = existing
        except (OSError, json.JSONDecodeError):
            pass

    sources = [s for s in doc.get("sources", []) if s.get("label") != label]
    sources.append({"label": label, "counts": counts, "kinds": kinds})
    sources.sort(key=lambda s: s.get("label", ""))
    doc = {"version": doc.get("version") or 1, "sources": sources}

    _write_lf(out, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return 0


# ---------------------------------------------------------------------------
# The leak gate: facts an added line must not carry because this machine's transcripts record them.
#
# `LeakIndex` refuses two kinds of added text; the transcripts under `<config>/projects/*/` decide both:
#   session_id   a UUID, or the 8-hex prefix of one, that names a transcript file or folder there. The fact is
#                the file's existence, never the id's shape, so an authored id (`00000000-0000-4000-8000-...`)
#                passes. A bare 8-hex word equal to a real session's prefix counts: the scrub before this gate
#                found session prefixes in comments, fixtures and a registry, and a prefix names its session as
#                well as the whole id does. The false alarm is an 8-hex word that is no session id yet equals
#                one's prefix, about (sessions / 16**8) per random word. A transcript under a project folder named
#                for a directory below this machine's temp root (`_temp_root_slugs`) is a proof run's own, with an
#                authored id, and is not counted.
#   owner_words  a run of at least `MIN_OWNER_RUN` characters that occurs, after lowercasing and whitespace
#                folding, in a human-origin prompt, a queued prompt, a typed command's arguments, an
#                AskUserQuestion answer or a comment the owner wrote on an artifact (`_owner_text.owner_comments`:
#                the artifact server's result, `by_user` true) of a top-level transcript. `_owner_text.owner_turn_text` decides which
#                rows are the owner; an SDK child's transcript, a tool result, a compaction summary and a task
#                notification are not. Tokens inside a window that also occurs in the public tree (the shared
#                repo's current main) are excluded: an owner pastes harness text, and that text is public.
# Each check reports for itself: a machine with no transcripts cannot run either (`unchecked` names both), a corpus
# that cannot load leaves the session-id check running, and a transcript that cannot be read is listed in `unread`.
# A caller prints `notice` for what did not run and never words that as clean. The owner corpus is cached per
# transcript, keyed on path, mtime and size, in `<config>/cache/leakgate/`, never in the repo; a cache that cannot be
# read or written only costs a rebuild.
# ---------------------------------------------------------------------------

MIN_OWNER_RUN = 40
_CACHE_FLOOR = 24  # the shortest folded prompt the cache keeps, so a caller may try any run from here up
_ALNUM_SHARE = 0.62  # of a run's characters, so punctuation and markup never count as prose
_GRAM_BITS = 1 << 27
_CACHE_VERSION = 3  # 3: a comment the owner wrote on an artifact is owner words
_UUID_RE = re.compile(
    r"(?<![0-9A-Za-z])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9A-Za-z])", re.I)
_HEX8_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{8}(?![0-9A-Za-z])", re.I)
_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_ESCAPES = (("\\n", " "), ("\\r", " "), ("\\t", " "), ('\\"', '"'), ("\\'", "'"), ("\\\\", "\\"))
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_SHORT = 48  # characters of an added run a refusal echoes


def _fold(text: str) -> str:
    return " ".join(text.lower().split())


def _config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _gram_slot(a: str, b: str, c: str) -> int:
    return zlib.crc32(f"{a} {b} {c}".encode("utf-8", "replace")) & (_GRAM_BITS - 1)


def _add_grams(bits: bytearray, tokens: list) -> None:
    for i in range(len(tokens) - 2):
        slot = _gram_slot(tokens[i], tokens[i + 1], tokens[i + 2])
        bits[slot >> 3] |= 1 << (slot & 7)


def _has_grams(bits: bytearray, tokens: list) -> bool:
    for i in range(len(tokens) - 2):
        slot = _gram_slot(tokens[i], tokens[i + 1], tokens[i + 2])
        if not bits[slot >> 3] >> (slot & 7) & 1:
            return False
    return True


def _transcript_name(root: Path, project: str, name: str) -> str:
    """A transcript's name in a refusal and in the cache: its login folder, project folder and file."""
    return f"{root.parent.name}/{project}/{name}"


def _temp_root_slugs() -> tuple:
    """The project-folder names of this machine's temp roots, lowercase: the folder a client names for a working
    directory replaces every character outside [A-Za-z0-9] with `-`. A proof run's throwaway checkout sits below one,
    and the client keeps its transcript under the matching project folder, with an authored id. `tempfile` knows
    the root (TMPDIR, TEMP, TMP, else the platform default); its resolved form covers a link or a short Windows name."""
    roots = {tempfile.gettempdir(), *(os.environ.get(name) or "" for name in ("TMPDIR", "TEMP", "TMP"))}
    roots |= {os.path.realpath(root) for root in roots if root}
    return tuple(sorted({re.sub(r"[^A-Za-z0-9]", "-", root.rstrip("/\\")).lower() for root in roots if root}))


def _under_temp_root(project_name: str, slugs: tuple) -> bool:
    name = project_name.lower()
    return any(name == slug or name.startswith(slug + "-") for slug in slugs)


def _transcript_ids(roots: list) -> dict:
    """`{lowercase uuid: transcript name}` for each transcript file or folder directly under a project folder of
    any root in `roots` (each a login's `projects` folder)."""
    found: dict = {}
    temp_slugs = _temp_root_slugs()
    for root in roots:
        try:
            project_entries = list(os.scandir(root))
        except OSError:
            continue
        for project in project_entries:
            if _under_temp_root(project.name, temp_slugs):
                continue
            try:
                names = [entry.name for entry in os.scandir(project.path)]
            except OSError:
                continue
            for name in names:
                stem = name[:-6] if name.endswith(".jsonl") else name
                if len(stem) == 36 and _UUID_RE.fullmatch(stem):
                    found.setdefault(stem.lower(), _transcript_name(root, project.name, name))
    return found


def _owner_prompts(path: Path, owner_text) -> list:
    """`[(row, folded text)]` for each owner turn of one top-level transcript; [] for an SDK child's transcript."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()
    prompts = []
    entrypoint = None
    pending = {}
    for number, line in enumerate(lines, 1):
        # `classify` reads a row only through a `message` object or a `queued_command` attachment, so a line with
        # neither key text is a row it cannot read; the parser decides every other row, whatever the JSON spacing.
        if '"message"' not in line and '"queued_command"' not in line:
            continue
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                continue
            entrypoint = entrypoint or entry.get("entrypoint")
            origin = entry.get("origin")
            if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
                continue
            texts = [owner_text.owner_turn_text(owner_text.classify(entry, number, raw=line))]
            texts += [comment["text"] for comment in owner_text.owner_comments(entry, pending)]
        except Exception:  # a malformed row is not an owner statement
            continue
        for text in texts:
            folded = _fold(_REMINDER_RE.sub(" ", text)) if text else ""
            if len(folded) >= _CACHE_FLOOR:
                prompts.append((number, folded))
    return [] if entrypoint == "sdk-cli" else prompts


def _hooks_on_path() -> None:
    hooks = str(Path(__file__).resolve().parents[1] / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)


def _load_owner_text():
    _hooks_on_path()
    import _owner_text
    return _owner_text


def _replace_path(source, target) -> None:
    """Rename onto a cache file another push or publish may hold open: `_hook_state.replace_path` waits it out."""
    _hooks_on_path()
    import _hook_state
    _hook_state.replace_path(source, target)


class LeakIndex:
    """Session ids and owner prompts recorded under `projects`: one login's `<config>/projects` folder, or a list of
    them (a machine holds one per login, `_logins.login_dirs()`).

    Each check reports for itself. `unchecked` maps a kind (`session_id`, `owner_words`) that could not run to the
    reason, and `unread` lists the transcripts whose owner words could not be read; `scan_groups` returns the hits
    of every check that ran, whatever the others did. A caller prints `notice` when it is not empty and never words
    the result as clean then; `ran` is True only when nothing is unchecked. A cache that cannot be read or written
    only costs a rebuild. `public_text` returns the shared repo's current tree (its paths and blobs) as text, called once and only when
    an owner run matches.
    """

    def __init__(self, projects, public_text, cache_dir=None, min_run: int = MIN_OWNER_RUN) -> None:
        self.projects = [Path(p) for p in ([projects] if isinstance(projects, (str, Path)) else projects or [])]
        self.min_run = min_run
        self._public_text = public_text
        self._public = None
        self.cache_hit = False
        self.ids = _transcript_ids(self.projects)
        self.prefixes = {sid[:8]: sid for sid in self.ids}
        self.unchecked: dict = {}
        self.unread: list = []
        self._source: list = []
        self._starts: list = []
        self._big = ""
        self._bits = bytearray(_GRAM_BITS >> 3)
        self._needles: dict = {}
        if not self.ids:
            why = "no transcripts under " + (", ".join(str(p) for p in self.projects) or "any login on this machine")
            self.unchecked = {"session_id": why, "owner_words": why}
        else:
            try:
                self._load_corpus(Path(cache_dir) if cache_dir else None)
            except Exception as exc:  # no parser, no corpus: the owner-words fact is unchecked, never clean
                self.unchecked["owner_words"] = f"owner prompts unreadable: {type(exc).__name__}: {exc}"
        self.ran = not self.unchecked
        self.why_not = "; ".join(dict.fromkeys(self.unchecked.values()))

    @property
    def notice(self) -> str:
        """What this machine could not check, or "" when every check ran over every transcript."""
        parts = []
        if self.unchecked:
            parts.append(f"NOT RUN for {', '.join(sorted(self.unchecked))}: {self.why_not}")
        if self.unread:
            parts.append(f"owner words unchecked in {len(self.unread)} unreadable transcript(s), first {self.unread[0]}")
        return "; ".join(parts)

    def _read_cache(self, cache_file):
        if not (cache_file and cache_file.is_file()):
            return None
        try:
            with open(cache_file, "rb") as handle:
                cache = pickle.load(handle)
            return cache if cache.get("version") == _CACHE_VERSION else None
        except Exception:
            return None

    def _write_cache(self, cache_dir, cache_file, files: dict, bits) -> None:
        tmp = cache_file.with_name(cache_file.name + f".{os.getpid()}.tmp")
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            with open(tmp, "wb") as handle:
                pickle.dump({"version": _CACHE_VERSION, "files": files, "bits": bits}, handle, protocol=5)
            _replace_path(tmp, cache_file)
        except Exception:  # the cache only saves the next run a rebuild
            try:
                tmp.unlink()
            except OSError:
                pass

    def _load_corpus(self, cache_dir) -> None:
        owner_text = _load_owner_text()
        cache_file = cache_dir / "owner_words.pkl" if cache_dir else None
        cache = self._read_cache(cache_file)
        files = (cache or {}).get("files", {})
        bits = (cache or {}).get("bits") or bytearray(_GRAM_BITS >> 3)
        current: dict = {}
        changed = cache is None
        for root in self.projects:
            try:
                projects = [project for project in os.scandir(root) if project.is_dir()]
            except OSError:
                continue
            for project in projects:
                try:
                    entries = list(os.scandir(project.path))
                except OSError:
                    continue
                for entry in entries:
                    try:  # another process can remove a listed transcript before its stat
                        if not (entry.name.endswith(".jsonl") and entry.is_file()):
                            continue
                        stat = entry.stat()
                    except OSError:
                        continue
                    rel = _transcript_name(root, project.name, entry.name)
                    sig = (stat.st_mtime_ns, stat.st_size)
                    old = files.get(rel)
                    if old and old["sig"] == sig:
                        current[rel] = old
                        continue
                    try:
                        prompts = _owner_prompts(Path(entry.path), owner_text)
                    except OSError:
                        self.unread.append(rel)
                        continue
                    for _row, folded in prompts:
                        _add_grams(bits, folded.split(" "))
                    current[rel] = {"sig": sig, "prompts": prompts}
                    changed = True
        self.cache_hit = cache is not None and not changed and set(current) == set(files)
        if cache_file and not self.cache_hit:
            self._write_cache(cache_dir, cache_file, current, bits)
        seen: set = set()
        pieces, source = [], []
        for rel in sorted(current):
            for row, folded in current[rel]["prompts"]:
                if len(folded) >= self.min_run and folded not in seen:
                    seen.add(folded)
                    pieces.append(folded)
                    source.append((rel, row))
        starts, offset = [], 2
        for piece in pieces:
            starts.append(offset)
            offset += len(piece) + 3
        self._bits, self._source, self._starts = bits, source, starts
        self._big = "\0 " + " \0 ".join(pieces) + " \0" if pieces else ""

    def _owner_source(self, window: list):
        """`(transcript, row)` of an owner prompt holding the token run `window`, else None."""
        if not self._big or (len(window) >= 3 and not _has_grams(self._bits, window)):
            return None
        needle = " " + " ".join(window) + " "
        if needle not in self._needles:
            at = self._big.find(needle)
            self._needles[needle] = self._source[bisect.bisect_right(self._starts, at) - 1] if at >= 0 else None
        return self._needles[needle]

    def _in_public(self, window: list) -> bool:
        if self._public is None:
            self._public = " " + _fold(self._public_text() or "") + " "
        return (" " + " ".join(window) + " ") in self._public

    def _window_ends(self, tokens: list) -> list:
        """`ends[i]`: the exclusive end of the shortest token run from `i` that holds `min_run` characters and an
        alphanumeric share of `_ALNUM_SHARE`; None for every `i` once the tokens run out."""
        need_alnum = int(self.min_run * _ALNUM_SHARE)
        n = len(tokens)
        length, alnum = [0], [0]
        for token in tokens:
            length.append(length[-1] + len(token) + 1)
            alnum.append(alnum[-1] + sum(c.isalnum() for c in token))
        ends: list = []
        e = 0
        for i in range(n):
            e = max(e, i + 1)
            while e <= n and (length[e] - length[i] - 1 < self.min_run or alnum[e] - alnum[i] < need_alnum):
                e += 1
            if e > n:
                ends.extend([None] * (n - i))
                break
            ends.append(e)
        return ends

    def _owner_hits(self, where: str, tokens: list, lines: list) -> list:
        """One hit per maximal stretch of `tokens` that sits in an owner-matching window, sits in no public window,
        and still holds `min_run` characters of prose."""
        ends = self._window_ends(tokens)
        covered: set = set()
        sources: dict = {}
        for i, e in enumerate(ends):
            if e is None:
                break
            source = self._owner_source(tokens[i:e])
            if source:
                covered.update(range(i, e))
                sources[i] = source
        if not covered:
            return []
        public: set = set()
        for i, e in enumerate(ends):
            if e is None:
                break
            if any(t in covered for t in range(i, e)) and self._in_public(tokens[i:e]):
                public.update(range(i, e))
        hits = []
        run: list = []
        for t in [*sorted(covered - public), None]:
            if run and (t is None or t != run[-1] + 1):
                text = " ".join(tokens[run[0]:run[-1] + 1])
                if len(text) >= self.min_run and sum(c.isalnum() for c in text) >= self.min_run * _ALNUM_SHARE:
                    first = next((i for i in range(run[0], -1, -1) if i in sources and ends[i] > run[0]),
                                 min(sources))
                    transcript, row = sources[first]
                    hits.append(Hit(where, lines[run[0]], "owner_words", _digest_full(text)[:12],
                                    text[:_SHORT], f"{transcript} row {row}"))
                run = []
            if t is not None:
                run.append(t)
        return hits

    def _id_hits(self, where: str, number: int, text: str) -> list:
        found: dict = {}
        for match in _UUID_RE.finditer(text):
            token = match.group(0).lower()
            if token in self.ids:
                found.setdefault(token, token)
        for match in _HEX8_RE.finditer(text):
            token = match.group(0).lower()
            if token in self.prefixes:
                found.setdefault(self.prefixes[token], token)
        return [Hit(where, number, "session_id", _digest_full(token)[:12], text.strip()[:160], self.ids[sid])
                for sid, token in found.items()]

    @staticmethod
    def _unescape(text: str) -> str:
        for old, new in _ESCAPES:
            text = text.replace(old, new)
        return _UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)

    @staticmethod
    def _json_strings(text: str) -> list:
        stripped = text.strip()
        if stripped[:1] not in ("{", "["):
            return []
        try:
            stack = [json.loads(stripped)]
        except ValueError:
            return []
        out: list = []
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
        return out

    def scan_groups(self, groups: list) -> list:
        """Hits for `[(path, [(line, text)])]`, each group a run of added lines adjacent in the new file. A check
        that could not run (`unchecked`) finds nothing; the others report as usual."""
        hits: list = []
        for where, lines in groups:
            for number, text in lines:
                hits.extend(self._id_hits(where, number, text))
            if not self._big:
                continue
            views = []
            for decode in (lambda t: t, self._unescape) if any("\\" in text for _n, text in lines) else (lambda t: t,):
                tokens, labels = [], []
                for number, text in lines:
                    folded = _fold(decode(text))
                    if folded:
                        parts = folded.split(" ")
                        tokens += parts
                        labels += [number] * len(parts)
                views.append((tokens, labels))
            for number, text in lines:
                for string in self._json_strings(text):
                    parts = _fold(string).split(" ")
                    views.append((parts, [number] * len(parts)))
            found: dict = {}  # one hit per line: the views read one quote, so fixing the line clears them all
            for tokens, labels in views:
                for hit in self._owner_hits(where, tokens, labels):
                    found.setdefault(hit.line, hit)
            hits.extend(found.values())
        return hits


def _tree_text(rev: str, cwd: Path | None) -> str:
    """Every entry of `rev`'s tree as a path and as each trailing part of it, then the text of every blob of at
    most 1 MB; "" when `rev` does not exist. A path the tree holds is public text, so an owner who typed one does
    not make it a leak, and the trailing parts name it as a consumer does, without its layer's folder."""
    listing = _push_git(["ls-tree", "-r", "-l", rev], check=False, cwd=cwd)
    if not listing:
        return ""
    paths = []
    shas = []
    for row in listing.splitlines():
        head, _tab, path = row.partition("\t")
        fields = head.split()
        parts = path.split("/")
        paths.extend("/".join(parts[start:]) for start in range(len(parts)))
        if len(fields) == 4 and fields[1] == "blob" and fields[3].isdigit() and int(fields[3]) <= 1_000_000:
            shas.append(fields[2])
    blobs = _push_git(["cat-file", "--batch"], stdin="\n".join(shas) + "\n", check=False, cwd=cwd) or ""
    return "\n".join(paths) + "\n" + blobs


def _login_projects() -> list:
    """Every login's `projects` folder on this machine: `_logins.login_dirs()`, else this session's login alone."""
    try:
        if str(Path(__file__).resolve().parent) not in sys.path:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
        import _logins
        logins = [Path(login) for login in _logins.login_dirs()]
    except Exception:  # a checkout without the login owner still checks the session's own login
        logins = [_config_dir()]
    return [login / "projects" for login in logins]


def leak_index_for_repo(rev: str, cwd: Path | None = None) -> LeakIndex:
    """The leak gate over every login's transcripts, with `rev`'s tree in the repo at `cwd` as the public text.
    The cache lives in this session's login folder, never in a repo."""
    return LeakIndex(_login_projects(), lambda: _tree_text(rev, cwd),
                     cache_dir=_config_dir() / "cache" / "leakgate")


# ---------------------------------------------------------------------------
# The pre-push scan: every commit a push would add to the shared repo, scanned before it leaves the machine.
# The shared clone's hook passes `--shared` (`install_push_hook`); a consumer's `githooks/pre-push` does not, and
# scans only a push whose URL is the lock's `baseline_repo`. It tests what the repo's own CI tests (the pushed
# digest list) plus what CI never sees: this machine's user, session links, commit and tag messages, and lines a
# later commit of the same push removes.
# ---------------------------------------------------------------------------

_PUSH_HOOK_DIR = "harness-hooks"


def _push_git(args: list, stdin: str | None = None, check: bool = True, cwd: Path | None = None) -> str | None:
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args], cwd=cwd, input=None if stdin is None else stdin.encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if proc.returncode != 0:
        if not check:
            return None
        raise IdentityError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", errors="replace")


def _repo_key(url: str) -> str:
    """One spelling for a repository URL: https, ssh and scp forms of one repo compare equal."""
    key = url.strip().replace("\\", "/").lower().rstrip("/").removesuffix(".git")
    key = re.sub(r"^[a-z+]+://(?:[^/@]*@)?", "", key)
    return re.sub(r"^[^/@:]+@([^/:]+):", r"\1/", key)


def _is_shared_url(url: str, repo_root: Path) -> bool:
    try:
        lock = json.loads((repo_root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    shared = lock.get("baseline_repo")
    return bool(shared) and _repo_key(str(shared)) == _repo_key(url)


def _push_digests(remote: str, tips: list) -> dict:
    """The digest list of the pushed commit, else of the remote's main: the list the repo's own audit scans."""
    for rev in [*tips, f"refs/remotes/{remote}/main"]:
        raw = _push_git(["show", f"{rev}:{STORED_DIGESTS_RELPATH}"], check=False)
        if raw is None:
            continue
        where = f"{rev}:{STORED_DIGESTS_RELPATH}"
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise IdentityError(f"identity digests file unparseable: {where}: {exc}") from exc
        return _digest_sets_from_doc(doc, where)
    raise IdentityError(
        f"neither the pushed commit nor {remote}/main holds {STORED_DIGESTS_RELPATH}; "
        "push to the shared repo from a clone of it (baseline_sync.py worktree)"
    )


def _commit_hits(sha: str, profile: dict) -> list:
    """`[(where, Hit)]` for one outgoing commit: message, new paths, added lines."""
    where = f"commit {sha[:10]}"
    found = [(where, hit) for hit in _text_hits(f"{where} message", _push_git(["log", "-1", "--format=%B", sha]), profile)]
    # A merge is charged only with what its resolution added: its other lines arrive with their own commits.
    show = ["show", "--format=", "--diff-merges=remerge", "--no-ext-diff", "--no-textconv",
            "--src-prefix=a/", "--dst-prefix=b/"]
    for path in _push_git([*show, "--name-only", "--diff-filter=ACR", sha]).splitlines():
        found += [(f"{where} file name", hit) for hit in _text_hits(path, path, profile)]
    found += [(where, hit) for hit in scan_changed(_push_git([*show, "-p", sha]), profile)]
    return found


def _text_hits(label: str, text: str, profile: dict) -> list:
    digest_sets = _digest_sets(profile)
    lines = list(enumerate(text.splitlines(), 1))
    hits = [hit for number, line in lines for hit in _scan_line(label, number, line, digest_sets)]
    leaks = profile.get("leaks")
    return hits + (leaks.scan_groups([(label, lines)]) if leaks is not None else [])


def cmd_pre_push(remote: str, url: str, updates: str, repo_root: Path | None, shared: bool) -> int:
    """git's pre-push contract: `<local ref> <local sha> <remote ref> <remote sha>` lines; exit 1 stops the push."""
    if not shared and not _is_shared_url(url, repo_root or Path.cwd()):
        return 0
    rows = [line.split() for line in updates.splitlines() if line.strip()]
    rows = [row for row in rows if set(row[1]) != {"0"}]  # a deletion sends nothing
    if not rows:
        return 0
    profile = {"home": build_profile(home_users=_home_users())["home"],
               "stored_digests": _push_digests(remote, [row[1] for row in rows]),
               "leaks": leak_index_for_repo(f"refs/remotes/{remote}/main")}
    if profile["leaks"].notice:
        print(f"leak gate: {profile['leaks'].notice}; what it could not check is unchecked, not clean",
              file=sys.stderr)
    found: list = []
    commits: dict = {}
    for _local_ref, local_sha, remote_ref, remote_sha in rows:
        found += [("ref name", hit) for hit in _text_hits(remote_ref, remote_ref, profile)]
        if _push_git(["cat-file", "-t", local_sha]).strip() == "tag":
            where = f"tag {local_sha[:10]}"
            message = _push_git(["cat-file", "tag", local_sha]).partition("\n\n")[2]
            found += [(where, hit) for hit in _text_hits(f"{where} message", message, profile)]
        # What the remote already holds is public and is not rescanned.
        public = [f"--remotes={remote}"]
        if _push_git(["cat-file", "-e", f"{remote_sha}^{{commit}}"], check=False) is not None:
            public.append(remote_sha)
        commits.update(dict.fromkeys(_push_git(["rev-list", local_sha, "--not", *public]).split()))
    for sha in commits:
        found += _commit_hits(sha, profile)
    if not found:
        return 0
    print("identity scan BLOCKED this push: owner identity would reach the public shared repo.", file=sys.stderr)
    leaked = False
    for where, hit in found:
        commit = "" if hit.path.startswith(where) else f", {where}"
        matched = f" -- matches {hit.detail}" if hit.detail else ""
        leaked = leaked or bool(hit.detail)
        print(f"  {hit.path}:{hit.line} ({hit.token_kind}{commit}): {hit.excerpt}{matched}", file=sys.stderr)
    if leaked:
        print("A session_id or owner_words hit matches a transcript on this machine (instruction_quality H14): "
              "replace the words with synthetic text, or the id with an authored one.", file=sys.stderr)
    print("Take each one out of the commit that carries it (amend or rebuild that commit; a later commit "
          "leaves it in history), then push again.", file=sys.stderr)
    return 1


def install_push_hook(clone: Path, engine: Path) -> None:
    """Make every push from the shared-repo clone at `clone`, its linked worktrees included, run `pre-push --shared`
    through `engine`. Raises `IdentityError` when the clone already runs other hooks, which this would replace."""
    common = clone / ".git"
    if not common.is_dir():
        common = Path(_push_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=clone).strip())
    hooks = common.resolve() / _PUSH_HOOK_DIR
    script = (
        "#!/bin/sh\n"
        "# Written by baseline_identity.install_push_hook: scans every push from this clone for owner identity.\n"
        f'exec "{Path(sys.executable).as_posix()}" "{engine.resolve().as_posix()}" pre-push --shared "$@"\n'
    ).encode("utf-8")
    hook = hooks / "pre-push"
    config = (common / "config").read_text(encoding="utf-8", errors="replace")
    if hook.is_file() and hook.read_bytes() == script and _PUSH_HOOK_DIR in config:
        return
    current = (_push_git(["config", "--local", "--get", "core.hooksPath"], check=False, cwd=clone) or "").strip()
    if current and Path(current) != hooks:
        raise IdentityError(f"{clone} sets core.hooksPath to {current}; unset it so the push scan can install")
    hooks.mkdir(parents=True, exist_ok=True)
    hook.write_bytes(script)
    hook.chmod(0o755)
    _push_git(["config", "core.hooksPath", hooks.as_posix()], cwd=clone)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Identity scanner for the harness baseline.")
    sub = ap.add_subparsers(dest="command", required=True)

    push_ap = sub.add_parser("pre-push", help="git pre-push hook: scan what the push would send")
    push_ap.add_argument("remote")
    push_ap.add_argument("url")
    push_ap.add_argument("--shared", action="store_true", help="this clone is the shared repo's")
    push_ap.add_argument("--repo-root", default=None, help="consumer root holding the lock (default: cwd)")

    install_ap = sub.add_parser("install-push-hook", help="scan every push from a clone of the shared repo")
    install_ap.add_argument("--clone", required=True)

    digest_ap = sub.add_parser("digest", help="replace this consumer's source entry in a digests file")
    digest_ap.add_argument("--out", required=True, help="digests file to update")
    digest_ap.add_argument("--repo-root", default=None, help="consumer repo root (default: cwd)")
    digest_ap.add_argument(
        "--subsystems", default=None,
        help=f"subsystems SKILL.md path, relative to repo root (default: {DEFAULT_SUBSYSTEMS_PATH})",
    )
    digest_ap.add_argument(
        "--abbrev", default=None,
        help="CSV of abbreviations; used only when the consumer lock has no "
             "identity.abbreviations (a lock value wins)",
    )
    digest_ap.add_argument(
        "--baseline-dir", default=None,
        help="local baseline checkout for the topology absence rule (§3), in place of "
             "the synced .claude/.cache/baseline-repo cache clone -- no network",
    )

    args = ap.parse_args(argv)
    if args.command in ("pre-push", "install-push-hook"):
        try:
            if args.command == "install-push-hook":
                install_push_hook(Path(args.clone).resolve(), Path(__file__))
                return 0
            return cmd_pre_push(args.remote, args.url, sys.stdin.read(),
                                Path(args.repo_root) if args.repo_root else None, args.shared)
        except (IdentityError, OSError) as exc:
            print(f"identity scan could not run, so nothing was pushed: {exc}", file=sys.stderr)
            return 1
    if args.command == "digest":
        repo_root = Path(args.repo_root).resolve() if args.repo_root else _load_baseline_sync().project_root()
        try:
            return cmd_digest(
                Path(args.out), repo_root, args.subsystems, args.abbrev, args.baseline_dir,
            )
        except IdentityError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    return 2  # pragma: no cover - argparse `required=True` already rejects this


if __name__ == "__main__":
    sys.exit(main())
