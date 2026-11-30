"""One lookup over a proof's recorded passes, one codec for whole and case rows, the launch fingerprint and the
static reach.

A recorded pass is evidence: a row, the receipts it recorded and the inputs it read. `lookup` asks the row
matcher once and answers `Hit` (the receipts travel with the match) or `Miss` (the parts that moved);
`lookup_cases` does the same for a `_case_pool` proof's per-case rows. `pack_manifest` and `unpack_manifest` are
the one codec both kinds of row use. `stored_receipts` and `stored_reads` read a store with no key and no
write (the behavior checker's coverage read; the catalog's observed binding). `launch_key` is the digest of the
world a proof's launch puts it in; `Reach` is the static reach a proof's key is taken over when its observed reads
cannot judge a row.
"""
import ast
import base64
import functools
import hashlib
import json
import os
import re
import time
import zlib
from typing import NamedTuple

from _proof_runner import attempt as _attempt
from _proof_runner import catalog as _catalog

_TOKEN_RE = re.compile(r"[\w][\w.\-]*")
_WORD_RE = re.compile(r"\w+")

# What `launch_key` holds of the launcher's world. A change retires every row the earlier fingerprint recorded.
_LAUNCH_KEY_VERSION = 1

# A would-hit pass the main check still runs (D7): one in `DEFAULT_VERIFY_EVERY`, and any row older than
# `STALE_PASS_DAYS`. `verify_every` falls back to `DEFAULT_VERIFY_EVERY` for a non-positive or non-integer rate, so
# a typo never disables the sample; a caller that sets a positive rate chooses how often it runs.
_VERIFY_ENV = "MAIN_CHECK_REUSE_VERIFY"
DEFAULT_VERIFY_EVERY = 5
STALE_PASS_DAYS = 7


class Hit(NamedTuple):
    """A recorded pass that still holds, with the receipts the row recorded and the row itself."""
    receipts: tuple = ()
    row: object = None


class Attempt(NamedTuple):
    """One attempt through the pass cache: the run's result, the row a reused pass stands on (`None` when the proof
    ran), whether it ran only because its would-hit pass was sampled or stale, why a profile cache recorded no pass
    for it, why a verify red's row was not deleted, and the parts that moved when no row held (`Miss.reasons`; None
    when the cache was not asked or a row held). The close names each, so none reads as normal."""
    result: object
    row: object = None
    verified: bool = False
    unobserved: object = None
    evict_failed: object = None
    missed: object = None


class Miss(NamedTuple):
    """No recorded pass holds for these inputs: the parts that moved, as the row matcher named them
    (`unobserved`, `scheme`, `static`, `receipts`, or the keyed parts)."""
    reasons: tuple = ()


class CaseReuse(NamedTuple):
    """A `_case_pool` proof's case rows: `held` ({case name: manifest}) whose recorded pass still holds, and
    `missed` ({case name: why}) whose row no longer does."""
    held: dict
    missed: dict


@functools.lru_cache(maxsize=8)
def launch_policy(source, names):
    """A digest of the named top-level functions of `source`, docstrings dropped, or None when one is absent or
    the source does not parse. Comments, docstrings and line numbers do not change it."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    parts = []
    for name in names:
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                body = node.body
                if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                        and isinstance(body[0].value.value, str):
                    node.body = body[1:] or [ast.Pass()]
                parts.append(ast.dump(node))
                break
        else:
            return None
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def _local_modules(source, roots):
    """The repo modules `source` imports by absolute name and `roots` holds: the local helpers its code may run."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    found = []
    for name in sorted(names):
        for root in roots:
            for path in (os.path.join(root, name + ".py"), os.path.join(root, name, "__init__.py")):
                if os.path.isfile(path):
                    found.append(path)
                    break
            else:
                continue
            break
    return found


def launch_key(attempt, roots, recorders, interpreter, declared):
    """One digest over the world a proof's launch puts it in: the launcher's implementation, every local module
    it imports from `roots`, the recorders it installs, the interpreter and the declared proof policy. None when
    one input cannot be read, so a proof whose world is unknown reuses nothing. No checkout path or session id
    is an input, so a pass holds in a compatible checkout."""
    try:
        with open(attempt, encoding="utf-8") as fh:
            source = fh.read()
        digests = []
        for path in [attempt] + _local_modules(source, roots) + list(recorders):
            with open(path, "rb") as fh:
                digests.append(hashlib.sha256(fh.read()).hexdigest())
    except (OSError, UnicodeDecodeError):
        return None
    return hashlib.sha256(json.dumps([_LAUNCH_KEY_VERSION, digests, list(interpreter), declared],
                                     sort_keys=True).encode("utf-8")).hexdigest()


def lookup(cache, proof, key, cases=None, shard=None, shards=1):
    """The proof's recorded pass under `key` for one run scope (a whole run, or `shard` of `shards`), or the reason
    none holds. One row match answers both: a `Hit` carries the row's receipts and the row, so a caller never looks
    the row up again for them. `cases` are the proof's behavior cases; the row holds only when every case recorded a
    passing receipt for the same input."""
    row = cache.matched(proof, key, shard, shards)
    if row is None:
        return Miss(cache.miss_reasons(proof, shard, shards))
    receipts = tuple(row.get("observations") or ())
    if cases and not all(any(r.get("caseId") == c["caseId"] and r.get("inputKey") == c["inputKey"]
                             and r.get("status") == "pass" for r in receipts) for c in cases):
        return Miss(("receipts",))
    return Hit(receipts, row)


def lookup_cases(cache, proof):
    """The proof's `_case_pool` case rows whose recorded pass still holds, and each that does not with the part
    that moved. A case whose manifest cannot be taken (opaque reads, git state moved) is `unrecorded`."""
    prefix = _catalog.norm(os.path.relpath(proof, cache.root)) + "::"
    held, missed = {}, {}
    for name, entry in cache._rows(cache.case_path, proof).items():
        if not name.startswith(prefix):
            continue
        short, why = name[len(prefix):], ("unrecorded",)
        for row in entry if isinstance(entry, list) else []:
            manifest = unpack_manifest(row) if isinstance(row, dict) and row.get("okey") else None
            parts = cache.observed_parts(proof, manifest) if manifest else None
            if parts is not None and cache._combine(parts) == row["okey"]:
                held[short] = manifest
                break
            if parts is not None:
                why = tuple(cache._moved(row, parts))
        else:
            missed[short] = why
    return CaseReuse(held, missed)


def eligible(path, serial=(), quarantine=()):
    """Whether a bridged proof may ever reuse a pass (D1). A `.sh`/`.ps1` proof has no recorder, so its reads are
    unknown; a `proof_serial` proof measures the machine and a `proof_quarantine` proof exists to keep observing a
    flake. A native pytest file is collected in process and never reaches a `ProofItem`, so it is not asked here."""
    return path.endswith(_attempt.RECORDABLE) and os.path.basename(path) not in serial \
        and os.path.basename(path) not in quarantine


def verify_every():
    """How many would-hit proofs still run (D7): `MAIN_CHECK_REUSE_VERIFY`, or `DEFAULT_VERIFY_EVERY` when it is
    unset or not a positive integer, so the sample can never be turned off by a typo."""
    try:
        every = int(os.environ.get(_VERIFY_ENV, ""))
    except ValueError:
        return DEFAULT_VERIFY_EVERY
    return every if every > 0 else DEFAULT_VERIFY_EVERY


def sampled(tip, proof, every=None):
    """True when a proof's deterministic verify slot comes up at `tip`: the first 16 hex digits of
    `sha256(tip + ":" + proof)`, read as an integer, mod `every == 0`, so the same tip and proof ask the same
    question at every close."""
    modulus = every or verify_every()
    digest = hashlib.sha256(("%s:%s" % (tip, proof)).encode("utf-8")).hexdigest()
    return int(digest[:16], 16) % modulus == 0


def stale(row, days=STALE_PASS_DAYS, now=None):
    """True when a row is older than `days`, or carries no age: an age cap bounds what the sample can miss for long."""
    stamp = row.get("ts") if isinstance(row, dict) else None
    return not isinstance(stamp, (int, float)) or (now if now is not None else time.time()) - stamp > days * 86400


def unobserved_evidence(reads, error):
    """One line naming why a passing observable run recorded no manifest: the manifest fault, or the recorder
    evidence the launcher kept for a run with no events (event and beacon files, and the output's fault)."""
    if error is not None:
        return "manifest failed: %s: %s" % (type(error).__name__, error)
    if not reads:
        return "no read sink"
    return "no recorder events (%d event file(s), %d recorder beacon(s))%s" % (
        reads.get("log_files", 0), reads.get("beacons", 0),
        ("; " + reads["faults"]) if reads.get("faults") else "")


def _passed():
    return _attempt.AttemptResult("pass", 0.0, "")


def _record(cache, proof, key, sink, cases, receipts, observable, tip, run, reused_cases, shard=None, shards=1):
    """Record one passing run: the manifest over the sink's recorder events, each `_case_pool` case's row, and the
    whole pass's row (`_PassCache.record`). A manifest that could not be built names why in the row. `observable`
    says the launch installed a recorder at all (a `.sh`/`.ps1` proof runs without one). A profile cache (the main
    check's) records no row whose reads could not be observed — no static row reuses there — and returns the reason,
    so its caller can name it where `0 reused` is read."""
    manifest, case_manifests, fault = None, {}, None
    try:
        per_case = (sink or {}).get("cases") or {}
        if per_case or reused_cases:
            temp = (sink or {}).get("temp")
            base = cache.manifest(proof, {"events": (sink or {}).get("base"), "temp": temp})
            for name, events in per_case.items():
                own = cache.manifest(proof, {"events": events, "temp": temp})
                if base is not None and own is not None:
                    case_manifests[name] = merge_manifests([base, own])
            # The proof's own pass rests on every case: each skipped case's recorded reads too.
            manifest = None if base is None or len(case_manifests) < len(per_case) else \
                merge_manifests([base] + list(case_manifests.values()) + list((reused_cases or {}).values()))
        else:
            manifest = cache.manifest(proof, sink) if sink else None
    except Exception as exc:  # noqa: BLE001 - a manifest fault costs only the observed key, never the run
        fault = exc
    why = unobserved_evidence(sink, fault) if observable and manifest is None else None
    if manifest is None and cache.profile_rows:
        # A profile cache records no row whose reads it could not observe, and this is the one path where the reason
        # would otherwise vanish: the close then reads `0 reused` as normal. The caller carries `why` to that output.
        if why:
            print("UNOBSERVED %s: %s" % (os.path.basename(proof), why))
        return why
    if cases:
        if receipts is not None and all(r.get("status") == "pass" for r in receipts):
            unobserved = cache.record(proof, key, receipts, manifest=manifest, observable=observable, why=why,
                                      tip=tip, run=run, shard=shard, shards=shards)
        else:
            return
    else:
        unobserved = cache.record(proof, key, manifest=manifest, observable=observable, why=why, tip=tip, run=run,
                                  shard=shard, shards=shards)
        if case_manifests:
            cache.record_cases(proof, case_manifests)
    if unobserved:
        print("UNOBSERVED %s: %s" % (os.path.basename(proof), unobserved))


def attempt(cache, proof, launch, *, lazy=None, cases=None, receipts=None, observable=True, verify=False, tip=None,
            run_id=None, reused_cases=None, stopped=None, shard=None, shards=1):
    """One proof's attempt through the pass cache: a lookup before the launch and the runner's fresh recheck after
    the slot is taken; a pass reuses the row while its observed inputs still hold. A passing run records its pass
    when the manifest taken after it keys to the key taken before; a red at a key that still holds evicts that row,
    so a red at unchanged inputs never comes back as a reused pass.

    `shard` and `shards` name the run scope the pass is evidence for: one shard of a sharded proof, or (shard None)
    the whole proof, so a green shard covers only itself.
    `launch(recheck, reads_sink)` runs the proof and returns its result; it calls `recheck()` after admission (a
    caller that waits on no slot ignores it). `observable` says the launch installs a recorder; `receipts`, a list,
    receives the matched row's behavior receipts on a reuse. Which rows may match is the cache's own (`_PassCache.profile_rows`). `verify` samples a would-hit pass:
    `sampled` runs it anyway and `stale` runs a row older than `STALE_PASS_DAYS`; a verify red evicts its row.
    `stopped()` latches a newer close superseding this one: the recheck after the slot answers MOVED. Returns
    `Attempt`."""
    if cache is None:
        return Attempt(_attempt._as_result(launch(None, None)))
    if lazy is None:
        lazy = cache.lazy_key(proof)
    found = lookup(cache, proof, lazy, cases, shard, shards) if lazy else Miss()
    verified = bool(verify and isinstance(found, Hit)
                    and (sampled(tip, proof) or stale(found.row)))
    if isinstance(found, Hit) and not verified:
        if receipts is not None:
            receipts.extend(found.receipts)
        return Attempt(_passed(), row=found.row)
    hit, key = [], [lazy() if lazy else None]

    def recheck():
        if stopped is not None and stopped():
            return _attempt.MOVED
        if not key[0]:
            return None
        key[0] = cache.key(proof, fresh=True)
        answer = lookup(cache, proof, key[0], cases, shard, shards)
        if isinstance(answer, Hit):
            hit[:] = [answer]
            return _passed()
        return None

    sink = {}
    result = _attempt._as_result(launch(recheck, sink))
    if hit:
        if receipts is not None:
            receipts.extend(hit[0].receipts)
        return Attempt(result, row=hit[0].row)
    recorded, evict_failed = None, None
    if verified and result.status == "fail":
        _, evict_failed = cache.evict(proof, key=found.row.get("okey"), shard=shard, shards=shards)
        if evict_failed:
            print("EVICT_FAILED %s: %s" % (os.path.basename(proof), evict_failed))
    elif result.status == "pass" and key[0] and cache.key(proof, fresh=True) == key[0]:
        recorded = _record(cache, proof, key[0], sink if sink else None, cases, receipts, observable, tip, run_id,
                           reused_cases, shard=shard, shards=shards)
    missed = found.reasons if isinstance(found, Miss) else None
    return Attempt(result, verified=verified, unobserved=recorded, evict_failed=evict_failed, missed=missed)


def _stored_rows(store_dir):
    """(row name, row) for every row the pass store `store_dir` holds, read-only: no key, no migration, no write.
    A damaged file contributes nothing."""
    try:
        names = sorted(n for n in os.listdir(store_dir) if n.endswith(".json") and not n.startswith(".tmp_"))
    except OSError:
        return
    for name in names:
        try:
            with open(os.path.join(store_dir, name), encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        for key, entry in doc.items() if isinstance(doc, dict) else ():
            for row in entry if isinstance(entry, list) else [entry]:
                if isinstance(row, dict):
                    yield key, row


def stored_receipts(store_dir):
    """Every receipt the pass store `store_dir` holds: each row's `observations`, flattened. A row that recorded
    none contributes nothing."""
    return [r for _, row in _stored_rows(store_dir) for r in row.get("observations") or [] if isinstance(r, dict)]


def stored_reads(store_dir):
    """{proof: the files its recorded passes read} over every observed row the pass store `store_dir` holds, one
    union per proof across checkouts and run scopes (a row's name carries its proof path, then its shard scope). A
    row with no observed manifest, or one that does not decode, contributes nothing."""
    reads = {}
    for name, row in _stored_rows(store_dir):
        if not row.get("okey"):
            continue
        files = _packed_reads(row["zm"]) if row.get("zm") else _manifest_reads(unpack_manifest(row))
        if files is not None:
            reads.setdefault(name.partition("::")[0], set()).update(files)
    return reads


def _manifest_reads(manifest):
    return tuple(manifest.get("digests") or manifest.get("files") or ()) if isinstance(manifest, dict) else None


@functools.lru_cache(maxsize=16384)
def _packed_reads(packed):
    """The files a packed manifest names. Every catalog a process opens reads the whole store, and decoding its rows
    is most of that read, so a row's bytes are decoded once."""
    return _manifest_reads(unpack_manifest({"zm": packed}))


def pack_manifest(manifest):
    """A manifest as one short string. Raw, its probed import paths were 80% of a 118 MB cache file that
    every proof's record parsed and rewrote whole; packed, a row costs about 6 KB."""
    return base64.b64encode(zlib.compress(json.dumps(manifest, separators=(",", ":")).encode("utf-8"))).decode("ascii")


def unpack_manifest(row):
    """A row's manifest, packed or inline; None when its packed form does not decode."""
    packed = row.get("zm")
    if not packed:
        return row.get("manifest")
    try:
        return json.loads(zlib.decompress(base64.b64decode(packed)))
    except (ValueError, zlib.error, TypeError):
        return None


def packed_row(row):
    """`row` with an inline `manifest` (written before manifests were packed) moved to `zm`."""
    if not isinstance(row.get("manifest"), dict):
        return row
    return dict({k: v for k, v in row.items() if k != "manifest"}, zm=pack_manifest(row["manifest"]))


def file_digests(keyed):
    """{path: [short digest, tracked]} of a key's file rows: enough to name which file moved, never part of a key."""
    return {r: [d[:12] if d else None, t] for r, d, t in keyed}


def merge_manifests(manifests):
    """One manifest holding every read of `manifests`; opaque when any is. Each `why` cause is the first
    manifest's that names one."""
    merged = {"files": set(), "probes": set(), "dirs": set(), "static": set(), "objects": set(), "shared": set(),
              "git": set(), "opaque": False}
    why = {}
    for manifest in manifests:
        for field in ("files", "probes", "dirs", "static", "objects", "shared"):
            merged[field].update(manifest.get(field) or ())
        scopes = manifest.get("git")
        merged["git"].update({"repo"} if scopes is True else scopes or ())
        merged["opaque"] = merged["opaque"] or bool(manifest.get("opaque"))
        for scope, cause in (manifest.get("why") or {}).items():
            why.setdefault(scope, cause)
    merged["probes"] -= merged["files"]
    return dict({k: sorted(v) if isinstance(v, set) else v for k, v in merged.items()}, why=why)


class Reach(_catalog.Sources):
    """The static reach of a proof in one view (`_catalog.View`): itself, every file its text names, its
    name-rule targets, its declared inputs, the corpus it scans, the data its named or loaded code names, and the
    code any of those load, transitively. It takes no store and writes nothing, so a read-only view (a revision)
    asks it for a reach without opening a pass cache."""

    def __init__(self, view, declared=None, corpus=None):
        super().__init__(view)
        self.files = view.files
        self.by_base, self.by_stem, self.by_module = self.names
        self.declared = {}
        for rel, proofs in (declared or {}).items():
            for proof in proofs:
                self.declared.setdefault(proof, set()).add(rel)
        self.corpus = dict(corpus or {})
        self._named = {}

    def _names(self, rel, stems=True, raw=False):
        """Every file `rel` names by basename, and by code stem when `stems`; in its runnable text
        (`_code_text`) unless `raw`."""
        if (rel, stems, raw) not in self._named:
            text, found = self._text(rel) if raw else self._code_of(rel), set()
            for token in _TOKEN_RE.findall(text):
                found |= self.by_base.get(token.rstrip(".-"), set())
            if stems:
                for word in set(_WORD_RE.findall(text)):
                    found |= self.by_stem.get(word, set())
            self._named[rel, stems, raw] = found
        return self._named[rel, stems, raw]

    def _loads(self, rel):
        """The code `rel` may run: what it imports (`_imports`) and the code files its runnable text names
        by file name, which it may start or source."""
        return self._imports(rel) | {r for r in self._names(rel, stems=False) if r.endswith(_catalog.CODE_EXT)}

    def reach(self, proof):
        """The proof, what it names, the corpus it scans, the data its named or loaded code names, and the code any of those
        load, transitively. The proof's whole text names, prose included, so the reach holds every file
        `bindings` binds the proof to from its runnable text and loads; past the proof, a file only
        a comment or docstring names is not reached: that chain joins every file to every other and would
        reuse nothing."""
        rel = _catalog.norm(os.path.relpath(proof, self.view.root))
        name = rel.rsplit("/", 1)[-1]
        seen = {rel} | self.declared.get(name, set()) | self._names(rel, raw=True)
        for stem, rels in self.by_stem.items():
            if _catalog.named_for(name, stem):
                seen |= rels
        corpus = _catalog.CORPUS.get(name) or self.corpus.get(name, ())
        seen |= {r for r in self.files if _catalog.in_corpus(r, corpus)}
        return self._expand(seen, rel)

    def _expand(self, seen, rel):
        """`seen` plus the data its named code names and the code any of it loads, transitively."""
        for named in [r for r in seen if r.endswith(_catalog.CODE_EXT) and r != rel]:
            seen |= {r for r in self._names(named) if not r.endswith(_catalog.CODE_EXT)}
        pending = [r for r in seen if r.endswith(_catalog.CODE_EXT)]
        while pending:
            code = pending.pop()
            for found in self._loads(code):
                if found not in seen:
                    seen.add(found)
                    pending.append(found)
                    seen |= {r for r in self._names(found) if not r.endswith(_catalog.CODE_EXT)}
        return seen
