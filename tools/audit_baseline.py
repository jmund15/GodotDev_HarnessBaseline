#!/usr/bin/env python3
"""
audit_baseline.py -- separation-health audit for the harness baseline itself.

This is the maintainer-side counterpart to baseline_sync.py (which manages
*consumer* drift). It verifies that template/ stays project-agnostic and that the
manifest stays an honest map of what's on disk, so the leaks a one-time manual
review catches get caught on every future change instead.

Checks (each emits findings with a severity):
  manifest-integrity   manifest entries <-> disk files agree (orphans / phantoms)
  manifest-staleness    on-disk manifest == what gen_manifest.py would emit now
  identity-scan         source-project identifiers / abbreviations / concatenations /
                        home paths / topology tokens, via baseline_identity.scan_tree
                        against tools/identity_digests.json (see that module's docstring)
  secret-scan           token/key/credential shapes in template/
  layer-closure         a file cites, imports or runs one a consumer of its layer
                        does not receive

Severities: ERROR (publish blocker, exit 1), WARN (review before publish, exit 0).
Run from the baseline repo root:  python3 tools/audit_baseline.py
Pass --json for machine output, --strict to fail the run on WARN as well.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys

# Windows consoles default to cp1252; findings may quote arbitrary template bytes.
sys.stdout.reconfigure(errors="replace")
sys.stderr.reconfigure(errors="replace")
from pathlib import Path

# Reuse the generator's classification so audit and gen_manifest can never disagree
# about which files belong to which layer.
import gen_manifest as gm

ROOT = gm.ROOT
TEMPLATE = gm.TEMPLATE
MANIFEST = ROOT / "baseline.manifest.json"
IDENTITY_DIGESTS = ROOT / "tools" / "identity_digests.json"

# The source-project/abbreviation/concatenation/home-path/topology scan lives in the
# template's baseline_identity.py, so a consumer pulls the same engine this audit
# runs — see that module's docstring for the profile/digest split.
_IDENTITY_PATH = ROOT / "template" / ".claude" / "tools" / "baseline_identity.py"
_identity_spec = importlib.util.spec_from_file_location("baseline_identity", _IDENTITY_PATH)
identity = importlib.util.module_from_spec(_identity_spec)
_identity_spec.loader.exec_module(identity)

SECRET_PATTERNS = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # $-leading values are shell variable expansions, not literals — skip them.
    re.compile(r"""(?:password|secret|api[_-]?key|token)\s*[:=]\s*["'][^"'{<$\s]{8,}["']""", re.I),
]


class Findings:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, severity: str, check: str, path: str, detail: str) -> None:
        self.items.append({"severity": severity, "check": check,
                           "path": path, "detail": detail})

    def by_severity(self, sev: str) -> list[dict]:
        return [f for f in self.items if f["severity"] == sev]


def iter_template_files():
    for p in gm.template_files(TEMPLATE):
        yield p, p.relative_to(TEMPLATE).as_posix()


def read_text(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def check_manifest_integrity(f: Findings) -> dict:
    if not MANIFEST.exists():
        f.add("ERROR", "manifest-integrity", str(MANIFEST.name),
              "manifest missing -- run tools/gen_manifest.py")
        return {}
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    mset = {e["path"] for e in manifest["files"]}
    disk = {rel for _, rel in iter_template_files()}
    for orphan in sorted(disk - mset):
        f.add("WARN", "manifest-integrity", orphan,
              "on disk but not in manifest -- regenerate the manifest")
    for phantom in sorted(mset - disk):
        f.add("ERROR", "manifest-integrity", phantom,
              "in manifest but not on disk -- stale entry")
    return manifest


def check_manifest_staleness(f: Findings, manifest: dict) -> None:
    if not manifest:
        return
    on_disk = {e["path"]: (e["layer"], e.get("sync")) for e in manifest["files"]}
    for _, rel in iter_template_files():
        if rel not in on_disk:
            continue  # already reported by integrity check
        layer = gm.classify(rel)
        if layer is None:
            f.add("ERROR", "manifest-staleness", rel,
                  "no layer -- add it to tools/layer_entries.json")
            continue
        sync = gm.sync_kind(rel)
        if on_disk[rel] != (layer, sync):
            f.add("ERROR", "manifest-staleness", rel,
                  f"manifest says {on_disk[rel]}, its layer and sync kind are {(layer, sync)} "
                  "-- regenerate the manifest")


def check_secrets(f: Findings) -> None:
    for p, rel in iter_template_files():
        text = read_text(p)
        if text is None:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for sp in SECRET_PATTERNS:
                if sp.search(line):
                    f.add("ERROR", "secret-scan", f"{rel}:{i}",
                          "possible secret/credential -- do not publish")


def check_identity(f: Findings) -> None:
    """Source-project/abbreviation/concatenation/home-path/topology leaks,
    via the shared consumer-side scanner (baseline_identity.scan_tree)."""
    try:
        hits = identity.scan_tree(ROOT, IDENTITY_DIGESTS)
    except identity.IdentityError as exc:
        f.add("ERROR", "identity-scan", IDENTITY_DIGESTS.name, str(exc))
        return
    for hit in hits:
        f.add("ERROR", "identity-scan", f"{hit.path}:{hit.line}",
              f"{hit.token_kind} match ({hit.id}): {hit.excerpt[:120]}")


def check_layer_closure(f: Findings, manifest: dict, template: Path = TEMPLATE) -> None:
    """A file of layer X reaches consumers holding only X and the layers below it, so everything it
    cites, imports or runs must ship at X or lower. The scanner is the template's own tool, the one
    consumers run over their locks."""
    if not manifest:
        return
    tools = str(template / ".claude" / "tools")
    sys.path.insert(0, tools)
    try:
        import layer_closure
    finally:
        sys.path.remove(tools)
    for finding in layer_closure.scan(template, layer_closure.manifest_layers(manifest)):
        f.add("ERROR", "layer-closure", finding.source,
              f"{finding.kind} {finding.target} -- a consumer of this file's layer does not receive "
              "the target: move the sentence to the target's layer, reword it to a lower-layer seam, "
              "re-layer a file, or load the module through hooks/_optional_hooks.py")


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit the harness baseline for clean separation.")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--strict", action="store_true", help="exit nonzero on WARN as well as ERROR")
    args = ap.parse_args()

    if not TEMPLATE.is_dir():
        sys.exit(f"error: {TEMPLATE} not found -- run from the baseline repo root")

    f = Findings()
    manifest = check_manifest_integrity(f)
    check_manifest_staleness(f, manifest)
    check_secrets(f)
    check_identity(f)
    check_layer_closure(f, manifest)

    errors, warns = (f.by_severity(s) for s in ("ERROR", "WARN"))

    if args.json:
        print(json.dumps({"errors": len(errors), "warns": len(warns),
                          "findings": f.items}, indent=2))
    else:
        order = {"ERROR": 0, "WARN": 1}
        for item in sorted(f.items, key=lambda x: (order[x["severity"]], x["check"], x["path"])):
            print(f"[{item['severity']:5}] {item['check']:20} {item['path']}\n"
                  f"         {item['detail']}")
        total = len(f.items)
        print(f"\n{len(errors)} error(s), {len(warns)} warn(s) "
              f"across {total} finding(s)." if total else "clean -- no separation findings.")

    if errors or (args.strict and warns):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
