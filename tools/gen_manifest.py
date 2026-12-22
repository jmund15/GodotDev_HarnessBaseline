#!/usr/bin/env python3
"""
gen_manifest.py — regenerate baseline.manifest.json from the template/ tree.

Each manifest entry: {"path": <relpath under template/>, "layer": ..., "sync": ...}

  layer "pure"      : any Claude Code project, including non-code content production
  layer "coding"    : any *programming* project (builds, tests, PRs, refactors)
  layer "godot"     : Godot 4.x + C# projects (absorbs the former jmodot layer)
  sync  "auto"      : hash-tracked by baseline_sync.py in consumer projects
  sync  "seed"      : copied at bootstrap, thereafter project-owned (watch-only)
  sync  "offer"     : copied at bootstrap; later new files are offered, never taken by a bare pull

A consumer subscribes to a layer *prefix* of pure -> coding -> godot
(bootstrap --layers). `tools/layer_entries.json` names each template file's layer; a
publish writes the entry for each file it adds. There is NO fallback: a file with no
entry fails generation, because a default layer mistags a file silently.

Run from the baseline repo root after adding/removing template files:
  python3 tools/gen_manifest.py
  python3 tools/gen_manifest.py --check  # verify without writing
"""
from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "template"

SEED_PATTERNS = [
    ".claude/CLAUDE.md",
    ".claude/settings.project.json",
    ".claude/worklog-titles.md",
    ".claude/skills/game_vision/*",
    ".claude/skills/project_subsystems/SKILL.md",
    ".claude/skills/project_subsystems/adaptation.json",
    ".claude/skills/project_subsystems/adaptation.coding.json",
    ".claude/skills/project_subsystems/adaptation.godot.json",
    ".claude/reference/known_failure_modes_entries.md",
    ".claude/prototype_registry.md",
    ".claude/reference/project_stack.md",
    ".claude/reference/vault_taxonomy.md",
    ".claude/skills/change_control/*",
    ".claude/skills/environment_bootstrap/*",
    ".claude/auto-memory/MEMORY.md",
]

OFFER_PATTERNS = [
    ".claude/auto-memory/*",
]


def template_files(template: Path = TEMPLATE) -> list[Path]:
    """Template files as git sees them: tracked, plus untracked files git does not ignore. A gitignored
    file (a proof run's cache, a session log) is never a template file, so no gate sees it.
    Sorted by the posix relpath STRING, not the Path object: Path comparison uses os.path.normcase,
    so it is case-insensitive on Windows and case-sensitive on Linux."""
    listed = subprocess.run(
        ["git", "-C", str(template), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout.decode("utf-8")
    files = [template / rel for rel in listed.split("\0") if rel]
    return sorted((p for p in files if p.is_file() and p.name != ".gitkeep"),
                  key=lambda p: p.relative_to(template).as_posix())


LAYER_ENTRIES_PATH = ROOT / "tools" / "layer_entries.json"
VALID_LAYERS = ("pure", "coding", "godot")
_layer_entries: dict[str, str] | None = None


def load_layer_entries(path: Path = LAYER_ENTRIES_PATH) -> dict[str, str]:
    """Template relpath -> layer, for every template file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise ValueError(f"{path.name}: 'entries' must be an object")
    bad = sorted((rel, layer) for rel, layer in entries.items() if layer not in VALID_LAYERS)
    if bad:
        raise ValueError(f"{path.name}: unknown layer(s), expected one of {', '.join(VALID_LAYERS)}: "
                         + ", ".join(f"{rel}={layer}" for rel, layer in bad))
    return dict(entries)


def layer_entries() -> dict[str, str]:
    global _layer_entries
    if _layer_entries is None:
        _layer_entries = load_layer_entries()
    return _layer_entries


def match(relpath: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(relpath, p) for p in patterns)


def sync_kind(relpath: str) -> str:
    """Seed, then offer, then auto. Shared with audit_baseline.py, like `classify`."""
    if match(relpath, SEED_PATTERNS):
        return "seed"
    if match(relpath, OFFER_PATTERNS):
        return "offer"
    return "auto"


def classify(relpath: str) -> str | None:
    """Return the layer for a template-relative path, or None if unclassified.

    Shared with audit_baseline.py so generator and audit can never disagree.
    """
    return layer_entries().get(relpath)


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")

    try:
        layer_entries()
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    files = []
    unclassified = []
    for p in template_files():
        rel = p.relative_to(TEMPLATE).as_posix()
        layer = classify(rel)
        if layer is None:
            unclassified.append(rel)
            continue
        sync = sync_kind(rel)
        files.append({"path": rel, "layer": layer, "sync": sync})
    if unclassified:
        print("ERROR: template files with no layer — add each to tools/layer_entries.json:", file=sys.stderr)
        for rel in unclassified:
            print(f"  {rel}", file=sys.stderr)
        return 1

    present = {entry["path"] for entry in files}
    dead = [rel for rel in layer_entries() if rel not in present]
    if dead and check_only:
        print("ERROR: layer entries name no template file — generation prunes them:", file=sys.stderr)
        for rel in dead:
            print(f"  {rel}", file=sys.stderr)
        return 1
    if dead:
        data = json.loads(LAYER_ENTRIES_PATH.read_text(encoding="utf-8"))
        for rel in dead:
            data["entries"].pop(rel, None)
        LAYER_ENTRIES_PATH.write_bytes((json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        print(f"pruned {len(dead)} layer entries naming no template file: {', '.join(dead)}")

    manifest = {"version": 2, "files": files}
    expected = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    manifest_path = ROOT / "baseline.manifest.json"
    if check_only:
        try:
            current = manifest_path.read_bytes()
        except OSError:
            current = None
        if current != expected:
            print("ERROR: baseline.manifest.json is stale", file=sys.stderr)
            return 1
        counts: dict[str, int] = {}
        for entry in files:
            counts[entry["layer"]] = counts.get(entry["layer"], 0) + 1
        print(f"manifest current: {len(files)} files — " +
              ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
        return 0

    manifest_path.write_bytes(expected)
    counts: dict[str, int] = {}
    for entry in files:
        counts[entry["layer"]] = counts.get(entry["layer"], 0) + 1
    print(f"{len(files)} files — " +
          ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    print("verify separation: python3 tools/audit_baseline.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
