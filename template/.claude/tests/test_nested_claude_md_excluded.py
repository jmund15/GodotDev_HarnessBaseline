"""`settings.project.json` excludes scratch doctrine copies from the client's CLAUDE.md load.

The client loads a `CLAUDE*.md` from any subdirectory an agent touches, matched against absolute paths, so a copy of
the chain under `.claude/scratch/` (a floor-replay tree, a session's probe copy, a retired fold) would load as
doctrine. `claudeMdExcludes` is the client's own switch for this. The cases hold the composed settings to it: the
document the client reads carries the exclusion, a scratch copy at any depth matches it, and the real chain does not.

The live case walks this checkout's own record roots. A fresh worktree holds no copies, so there it asserts the
invariant vacuously; the planted cases carry the decision.
"""
import json
import sys
from pathlib import Path, PurePosixPath

CLAUDE = Path(__file__).resolve().parents[1]
ROOT = CLAUDE.parent
sys.path.insert(0, str(CLAUDE / "tools"))
import baseline_compose  # noqa: E402

# The lock's composed row: base, layer overlays in profile order, then the project file.
SETTINGS_INPUTS = (".claude/settings.base.json", ".claude/settings.coding.json",
                   ".claude/settings.godot.json", ".claude/settings.project.json")
CHAIN = ("CLAUDE.md", "CLAUDE.core.md", "CLAUDE.coding.md", "CLAUDE.godot.md", "CLAUDE.interactive.md")


def composed():
    """The settings document `compose` writes to `.claude/settings.json`, from the real inputs."""
    base, *overlays, project = [json.loads((ROOT / path).read_text(encoding="utf-8"))
                                for path in SETTINGS_INPUTS]
    return baseline_compose.compose_settings(base, project, CLAUDE / "hooks", overlays)


def excluded(path):
    """The client's own question: does a `claudeMdExcludes` pattern cover this absolute path?

    The client matches with picomatch; `PurePath.full_match` reads the whole-segment `**` and a component `*` the
    same way, which is the whole of the patterns under test."""
    absolute = PurePosixPath(str(path).replace("\\", "/"))
    return any(absolute.full_match(pattern) for pattern in composed().get("claudeMdExcludes") or [])


def test_composed_settings_carry_the_exclusion():
    patterns = composed().get("claudeMdExcludes")
    assert patterns, "settings compose must carry claudeMdExcludes for the scratch record roots"
    assert all(isinstance(pattern, str) and pattern for pattern in patterns)


def test_the_file_the_client_reads_is_the_composed_document():
    assert baseline_compose.canonical_json(composed()) == (CLAUDE / "settings.json").read_bytes()


def test_a_scratch_copy_at_any_depth_is_excluded():
    copies = (
        "/proj/.claude/scratch/CLAUDE.md",
        "/proj/.claude/scratch/x/CLAUDE.md",
        "/proj/.claude/scratch/a1/mut/.claude/CLAUDE.core.md",
        "/proj/.claude/scratch/overnight_ff16/time/base/.claude/CLAUDE.godot.md",
        "/proj/.claude/scratch/retired/ffold5d/scratch/floor_replay_x/.claude/CLAUDE.md",
        "C:/Users/someone/Game_Dev/Game/.claude/scratch/t2/v5/witness_a/pp/template/.claude/CLAUDE.md",
    )
    unexcluded = [path for path in copies if not excluded(path)]
    assert not unexcluded, "scratch copies the client would load as doctrine:\n" + "\n".join(unexcluded)


def test_the_real_chain_still_loads():
    chain = [ROOT / ".claude" / name for name in CHAIN]
    chain.append(ROOT / ".claude" / "worktrees" / "any" / ".claude" / "CLAUDE.md")
    excluded_chain = [str(path) for path in chain if excluded(path)]
    assert not excluded_chain, "claudeMdExcludes must not touch the chain:\n" + "\n".join(excluded_chain)


def test_every_live_record_root_copy_is_excluded():
    # Windows resolves `rglob("CLAUDE*.md")` case-insensitively, so the selection is case-sensitive here: a record
    # file whose name only shares the letters (`claudemd_compact.md`) is no copy of the chain.
    copies = sorted(path for name in (".claude/scratch", ".claude/logs") if (ROOT / name).is_dir()
                    for path in (ROOT / name).rglob("CLAUDE*.md")
                    if path.name.startswith("CLAUDE"))
    unexcluded = [str(path) for path in copies if not excluded(path)]
    assert not unexcluded, "scratch copies the client would load as doctrine:\n" + "\n".join(unexcluded)
