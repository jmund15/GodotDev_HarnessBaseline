#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: SessionStart - Worktree setup + development context loader

Engine and language-server steps live in the step modules `session_context_loader_godot.py` and
`session_context_loader_csharp.py`, loaded through `_optional_hooks`; each module's docstring lists
its hooks. This file runs the generic steps, and calls a hook only when its module is installed.

A local delegate (a launcher child or a `claude -p` child on this machine) gets a short context and nothing else:
whoever launched it prepared its checkout, and a sidecar's health check runs in its own launcher, which refuses with
its reason. It prints the step modules' env lines, the document roots and any step fault.

Every other session (the owner, or a cloud delegate) runs the steps below:
1. Detects if running in a git worktree or cloud environment
2. Initializes empty submodules; reports and preserves existing divergent checkouts
3. Injects git context (branch, commits, submodule status)
4. On cloud: injects the memory index (the godot module adds the cloud contract and persists env vars)
5. On a local machine: reports this checkout's setup stamp (workstation OK / STALE / UNAUDITED)
6. Runs the step-module hooks of each installed layer module (toolchain, build and language-server checks)

The client saves a hook command's output past `HOOK_TEXT_CAP` to a file and shows the agent a 2,000-character
preview. The output is built once (the setup work runs once) and, past the cap, drops whole lines until it fits: the
lines a step module or the cloud contract supplied first, last line first, then the loader's own lines from the end.
The whole text goes to `.claude/scratch/session_context_full.md`, and a last line names that file.
"""

import json
import os
import re
import subprocess
import tempfile
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import _optional_hooks
import _git_run
from _checkout_root import linked_main_root
from _claude_scope import is_cloud
from _hook_parts import HOOK_TEXT_CAP
from _hook_state import replace_path
from _prompt_provenance import in_delegate

# Windows consoles default stdout to cp1252; injected text carries em-dashes. LF only, so a line's bytes are the
# characters the client counts against the cap.
sys.stdout.reconfigure(encoding="utf-8", newline="\n")

FULL_TEXT_FILE = Path(".claude") / "scratch" / "session_context_full.md"
CUT_NOTE = ("[session-context] %%d lines did not fit the client's %d-character hook-text cap. Read %s for the full "
            "text before your next action.")
CUT_NOTE_UNSAVED = ("[session-context] %%d lines did not fit the client's %d-character hook-text cap and the full "
                    "text could not be saved (%s); they are cut.")


class _Bulk(str):
    """A line a step module or the cloud contract supplied: it drops first when the output passes the cap."""


def _bulk(items):
    return [_Bulk(line) for item in items for line in str(item).split("\n")]


def _within_cap(lines, root):
    """`lines` joined, at most HOOK_TEXT_CAP UTF-8 bytes once printed. Past it, whole lines drop (bulk lines first,
    each group from its last line) and a last line names the file that holds the full text."""
    def size(text):
        return len(text.encode("utf-8"))

    whole = "\n".join(lines)
    used = size(whole) + 1
    if used <= HOOK_TEXT_CAP:
        return whole
    path = (root / FULL_TEXT_FILE).resolve()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".md", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(whole + "\n")
        replace_path(tmp, str(path))
        note = CUT_NOTE % (HOOK_TEXT_CAP, str(path).replace("%", "%%"))
    except OSError as exc:
        note = CUT_NOTE_UNSAVED % (HOOK_TEXT_CAP, type(exc).__name__)
    room = HOOK_TEXT_CAP - size(note % len(lines)) - 1
    order = sorted(range(len(lines)), key=lambda i: (not isinstance(lines[i], _Bulk), -i))
    dropped = set()
    for i in order:
        if used <= room:
            break
        used -= size(lines[i]) + 1
        dropped.add(i)
    kept = [line for i, line in enumerate(lines) if i not in dropped]
    return "\n".join(kept + [note % len(dropped)])



# ---------------------------------------------------------------------------
# Step modules of higher layers
# ---------------------------------------------------------------------------

_STEP_FAULTS: list[str] = []


def _step_fault(name, exc):
    _STEP_FAULTS.append(f"{name} import {type(exc).__name__}: {exc}")
    return None


# An installed module supplies hooks named in its docstring; an absent one is skipped.
_STEP_MODULES = tuple(module for module in _optional_hooks.load(
    "session_context_loader_csharp", "session_context_loader_godot", on_error=_step_fault) if module)


def _step_hooks(name):
    return [getattr(module, name) for module in _STEP_MODULES if hasattr(module, name)]


def _step_results(name, *args):
    """One result per installed module that has the hook `name`; a raising hook is recorded and skipped."""
    results = []
    for hook in _step_hooks(name):
        try:
            results.append(hook(*args))
        except Exception as exc:
            _STEP_FAULTS.append(f"{name} {type(exc).__name__}: {exc}")
    return results


def get_project_root() -> Path:
    """Get the git toplevel (works in worktrees too)."""
    try:
        result = _git_run.run(["rev-parse", "--show-toplevel"], timeout=5)
        if result.returncode == 0 and result.text.strip():
            return Path(result.text.strip())
    except Exception:
        pass
    return Path.cwd()


def is_worktree() -> bool:
    """Return True if the current directory is inside a git worktree (not the main repo)."""
    return bool(linked_main_root(os.getcwd()))


# ---------------------------------------------------------------------------
# Setup steps
# ---------------------------------------------------------------------------

def submodule_status(root: Path) -> list[tuple[str, str, str]] | None:
    """[(prefix, sha, path)]; None means the probe failed or ran past its deadline, [] means no
    submodules."""
    try:
        return _git_run.submodules(root)
    except Exception:
        return None


def _submodule_is_dirty(root: Path, sub_path: str) -> bool | None:
    """Dirty state, or None when the working tree cannot be inspected."""
    try:
        result = _git_run.run(["--no-optional-locks", "-C", str(root / sub_path), "status", "--porcelain"],
                              timeout=15)
        return bool(result.text.strip()) if result.returncode == 0 else None
    except Exception:
        return None


def _advance_behind_pin(root: Path, sub_path: str, sha: str) -> bool:
    """Move a clean checkout that is a strict ancestor of the recorded pin onto the pin: it holds no
    independent work (the paired repo's rule file, `adaptation.json` `paired_repo_rules`). A branch fast-forwards; a detached HEAD detaches."""
    def git(cwd: Path, *args: str):
        return _git_run.run(["-C", str(cwd), *args], timeout=60)
    try:
        pin = git(root, "rev-parse", "--verify", "-q", f":{sub_path}").text.strip()
        sub = root / sub_path
        if not pin or _submodule_is_dirty(root, sub_path) is not False:
            return False
        if git(sub, "merge-base", "--is-ancestor", sha, pin).returncode != 0:
            return False
        on_branch = git(sub, "symbolic-ref", "-q", "HEAD").returncode == 0
        move = git(sub, "merge", "--ff-only", pin) if on_branch else git(sub, "checkout", "--detach", pin)
        return move.returncode == 0
    except Exception:
        return False


def setup_submodule(root: Path) -> str:
    """Initialize empty submodules and advance clean ones that sit behind their pin; preserve every
    other existing checkout, including dirty, ahead or diverged ones."""
    entries = submodule_status(root)
    if entries is None:
        return "UNKNOWN (submodule status failed; no automatic changes)"

    actionable = []
    advanced = []
    blocked = []
    for prefix, sha, path in entries:
        if prefix == " ":
            continue
        if prefix == "-":
            target = root / path
            try:
                if target.exists() and (not target.is_dir() or any(target.iterdir())):
                    blocked.append(f"{path}: uninitialized but nonempty; preserved")
                else:
                    actionable.append(path)
            except OSError:
                blocked.append(f"{path}: cannot inspect directory; preserved")
        elif prefix == "+":
            if _advance_behind_pin(root, path, sha):
                advanced.append(path)
            else:
                blocked.append(f"{path}: checkout {sha[:8]} differs from recorded pointer; preserved")
        else:
            blocked.append(f"{path}: conflict or unknown state; preserved")

    preserved = "; ".join(blocked)
    if not actionable and not advanced:
        return "BROKEN (not auto-fixed): " + preserved if blocked else "OK"

    if actionable:
        try:
            result = _git_run.run(["submodule", "update", "--init", "--recursive", "--", *actionable],
                                  timeout=180, cwd=str(root))
            if result.returncode != 0:
                return f"FAILED: {result.err_text.strip()[:120]}"
        except subprocess.TimeoutExpired:
            return "FAILED: timeout"
        except Exception as exc:
            return f"FAILED: {exc}"

    after = submodule_status(root)
    if after is None:
        return "UNKNOWN (update returned success; follow-up status failed)"
    if not set(actionable + advanced).issubset({path for prefix, _, path in after if prefix == " "}):
        return "BROKEN (update did not establish the recorded checkout)" + ("; " + preserved if blocked else "")
    done = ", ".join(part for part in (
        "initialized " + ", ".join(actionable) if actionable else "",
        "advanced " + ", ".join(advanced) if advanced else "") if part)
    if blocked or any(prefix != " " for prefix, _, _ in after):
        return "BROKEN (" + done + "); " + (preserved or "other submodules are not at the recorded checkout")
    return "FIXED (" + done + ")"


HISTORY_TIMEOUT_S = 120


def setup_history(root: Path) -> str:
    """Cloud only. The cloud clones the last 50 commits, and a search or a merge base over a cut log reads older work
    as missing, so this fetches the rest for the checkout and its submodules."""
    checkouts = [root] + [root / path for prefix, _, path in submodule_status(root) or [] if prefix != "-"]
    fetched, failed = [], []
    for checkout in checkouts:
        try:
            if _git_run.run(["rev-parse", "--is-shallow-repository"], timeout=15, cwd=str(checkout)).text.strip() != "true":
                continue
            result = _git_run.run(["fetch", "--quiet", "--unshallow", "origin"], timeout=HISTORY_TIMEOUT_S, cwd=str(checkout))
            if result.returncode == 0:
                fetched.append(checkout.name)
            else:
                failed.append(f"{checkout.name}: {result.err_text.strip()[:120]}")
        except Exception as exc:
            failed.append(f"{checkout.name}: {type(exc).__name__}")
    if failed:
        return ("FAILED (" + "; ".join(failed) + "); its log is cut short, so a commit missing from it may exist: "
                "run git fetch --unshallow there")
    return "FIXED (fetched the full history of " + ", ".join(fetched) + ")" if fetched else "OK"


def skill_listing_banner(root: Path, input_data: dict) -> str:
    """One line naming skill-listing entries no file of ours authors and no ruling keeps; empty when none. `main` prints it to an owner session only."""
    transcript = input_data.get("transcript_path")
    if not transcript:
        return ""
    try:
        sys.path.insert(0, os.path.join(root, ".claude", "tools"))
        import skill_listing_review
        return skill_listing_review.banner(Path(transcript).parent, Path(root) / ".claude")
    except Exception as error:
        return f"skill-listing: UNKNOWN ({type(error).__name__}: {error})"



def locations_line(root: Path) -> str:
    """The project's document roots outside the repo (`adaptation.json` `doc_roots`), or '' when it names none."""
    try:
        tools = str(Path(__file__).resolve().parent.parent / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import adaptation
        roots = [r for r in adaptation.get(str(root / ".claude"), "doc_roots") or [] if isinstance(r, str)]
    except Exception:
        return ""
    return locations_line_from(roots)


def locations_line_from(roots: list[str]) -> str:
    """One `[locations]` line; roots sharing leading directories print that prefix once."""
    if not roots:
        return ""
    split = [re.split(r"(?<=[\\/])", r) for r in roots]
    shared = 0
    if len(roots) > 1:
        while all(len(parts) > shared + 1 and parts[shared] == split[0][shared] for parts in split):
            shared += 1
    if not shared:
        return f"[locations] document roots outside the repo: {'; '.join(roots)}"
    prefix = "".join(split[0][:shared])
    return (f"[locations] document roots outside the repo, under {prefix}: "
            + "; ".join("".join(parts[shared:]) for parts in split))


def self_improvement_advisory(root: Path, source: str | None) -> str:
    """`tools/self_improvement_due.py --line`'s output on `source == "startup"` only — empty on
    resume, compact, clear or a missing source, or when nothing is due. The 15 s subprocess
    timeout bounds a stalled scan."""
    if source != "startup":
        return ""
    script = root / ".claude" / "tools" / "self_improvement_due.py"
    if not script.exists():
        return ""
    try:
        result = subprocess.run(
            [sys.executable, str(script), "--root", str(root / ".claude"), "--line"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, cwd=str(root), stdin=subprocess.DEVNULL
        )
        return (result.stdout or "").strip()
    except Exception:
        return ""



# ---------------------------------------------------------------------------
# Git context (existing functionality)
# ---------------------------------------------------------------------------

def get_git_branch() -> str:
    try:
        result = _git_run.run(["branch", "--show-current"], timeout=5)
        return result.text.strip() or "unknown"
    except Exception:
        return "unknown"


def get_uncommitted_count() -> int | None:
    try:
        result = _git_run.run(["--no-optional-locks", "status", "--porcelain"], timeout=5)
        if result.returncode != 0:
            return None
        lines = [l for l in result.text.strip().split("\n") if l]
        return len(lines)
    except Exception:
        return None


def get_upstream_drift() -> tuple[int, int, float] | None:
    """(ahead, behind, hours since the oldest unpushed commit) against the branch's upstream as last fetched, or None
    when there is no upstream or git fails."""
    try:
        counts = _git_run.run(["--no-optional-locks", "rev-list", "--left-right", "--count", "HEAD...@{u}"],
                              timeout=5)
        if counts.returncode != 0:
            return None
        ahead, behind = (int(x) for x in counts.text.split())
        oldest = 0.0
        if ahead:
            times = _git_run.run(["log", "--format=%ct", "@{u}..HEAD"], timeout=5).text.split()
            oldest = (time.time() - min(int(t) for t in times)) / 3600 if times else 0.0
        return ahead, behind, oldest
    except Exception:
        return None


def get_recent_commits(count: int = 3, cwd: str | None = None) -> list[str]:
    try:
        result = _git_run.run(["log", f"-{count}", "--format=%h %s"], timeout=5, cwd=cwd)
        return [line.strip()[:70] for line in result.text.strip().split("\n") if line.strip()]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _load_workstation_profile(root: Path):
    """`tools/workstation_profile.py` from this checkout, loaded by path.

    By path rather than by import: a hook and a tool share no sys.path, and a proof plants a copy
    under a fixture root so the whole read is exercised through main().
    """
    import importlib.util
    for path in (root / ".claude" / "tools" / "workstation_profile.py",
                 Path(__file__).resolve().parent.parent / "tools" / "workstation_profile.py"):
        if path.exists():
            spec = importlib.util.spec_from_file_location("workstation_profile", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise OSError("workstation_profile.py not found")


def workstation_status(root: Path) -> str | None:
    """This checkout's setup stamp — OK, UNAUDITED or STALE — or None to omit the step.

    The tool owns the comparison and the wording. Any failure omits the step: an unreadable profile
    must cost the session nothing, which is also why this is local-only (a cloud clone has no
    `/workstation_setup` run of its own).
    """
    try:
        return _load_workstation_profile(root).setup_status(root)
    except Exception:
        return None


def cloud_session_blocks(root: Path) -> list[str]:
    """The cloud capability contract (a step module's `cloud_lines`) and the memory index."""
    return [line for block in _step_results("cloud_lines", root) for line in block] + memory_index_lines(root)


def memory_index_lines(root: Path) -> list[str]:
    """The memory index, for a checkout that pins no memory folder. The client loads it only through
    autoMemoryDirectory in settings.local.json, which git ignores, so a cloud clone and a worktree carry none."""
    try:
        if "autoMemoryDirectory" in json.loads((root / ".claude" / "settings.local.json").read_text(encoding="utf-8")):
            return []
    except (OSError, ValueError, TypeError):
        pass
    try:
        body = (root / ".claude" / "auto-memory" / "MEMORY.md").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return []
    return ["", "<auto-memory-index dir=\".claude/auto-memory/\">", body, "</auto-memory-index>"]


def delegate_context(root: Path) -> str:
    """A local delegate's whole context. Whoever launched it prepared its checkout, so no setup, health or git step
    runs for it: the step modules' env lines, the document roots and any step fault print."""
    lines = ["<session-context>"]
    for block in _step_results("env_lines", root, False):
        lines.extend(_bulk(block))
    locations = locations_line(root)
    if locations:
        lines.append(locations)
    if _STEP_FAULTS:
        lines.extend(["", "Session step modules: FAILED (" + "; ".join(_STEP_FAULTS) + ")"])
    lines.append("</session-context>")
    lines.extend(_bulk(memory_index_lines(root)))
    return _within_cap(lines, root)


def main():
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError:
        input_data = {}

    source = str(input_data.get("source") or "startup")
    root = get_project_root()
    cloud = is_cloud()
    # A delegate executes a brief and holds a grant, not the owner's: the owner's worktree, env and git lines are noise to it,
    # and a line that steers to an owner action or a tool it lacks (a nudge, a rebuild, a /worklog replay) cannot be taken.
    delegate = in_delegate(input_data, os.environ)
    if delegate and not cloud:
        print(delegate_context(root))
        sys.exit(0)
    owner_view = not delegate
    worktree = is_worktree()

    # --- Cloud auto-install (before any other setup) ---
    setup_results = {}
    for status in _step_results("early_setup", root, cloud):
        setup_results.update(status)

    # --- Worktree/cloud setup (runs for ALL sessions, idempotent) ---
    setup_results["submodule"] = setup_submodule(root)
    if cloud:
        setup_results["history"] = setup_history(root)
    submodule_ready = setup_results["submodule"] == "OK" or setup_results["submodule"].startswith("FIXED (")
    for status in _step_results("setup", root, source, worktree, cloud, submodule_ready):
        setup_results.update(status)

    # --- Setup stamp (local only) ---
    if not cloud:
        station_status = workstation_status(root)
        if station_status:
            setup_results["workstation"] = station_status

    # --- Language-server health checks (local only) ---
    if not cloud:
        for status in _step_results("local_checks", root):
            setup_results.update(status)

    # --- Git context ---
    branch = get_git_branch()
    uncommitted = get_uncommitted_count()
    uncommitted_str = ("working tree UNKNOWN" if uncommitted is None else
                       f"{uncommitted} uncommitted" if uncommitted > 0 else "clean")
    drift = get_upstream_drift()
    drift_str = ""
    if drift and (drift[0] or drift[1]):
        drift_str = f"{drift[0]} ahead, {drift[1]} behind upstream as last fetched"
        if drift[0]:
            drift_str += f" (oldest unpushed {drift[2]:.0f}h)"
        uncommitted_str += f" | {drift_str}"

    main_commits = get_recent_commits(1)

    _step_results("persist_env", root, cloud)

    # --- Build output ---
    output_lines = ["<session-context>"]

    # Worktree/cloud report
    if owner_view and worktree:
        output_lines.append(f"Worktree: YES (root: {root})")

    if cloud:
        output_lines.append("Environment: CLOUD (CLAUDE_CODE_REMOTE=true)")

    env_parts = []
    any_fixed = False
    for step, status in (setup_results.items() if owner_view else ()):
        if status.startswith("OK"):
            continue
        env_parts.append(f"{step}: {status}")
        if "FIXED" in status:
            any_fixed = True
    if env_parts:
        output_lines.append("")
        output_lines.append("Env: " + " | ".join(env_parts))
    listing_line = skill_listing_banner(root, input_data) if owner_view else ""
    if listing_line:
        output_lines.append(listing_line)

    for lines in _step_results("env_lines", root, cloud):
        output_lines.extend(_bulk(lines))

    # A vault search needs an absolute searchDir, and CLAUDE.md names the roots only relatively.
    locations = locations_line(root)
    if locations:
        output_lines.append(locations)

    if any_fixed:
        output_lines.append("  Auto-fixed the items marked FIXED; see remaining statuses above.")

    # A fresh startup already carries the client's own branch and commit block, so it gets only
    # the upstream drift that block lacks.
    if owner_view and source != "startup":
        output_lines.append("")
        output_lines.append(f"Git: {branch} | {uncommitted_str}")
        output_lines.append("")
        output_lines.append("Recent {{PROJECT_NAME}} commits:")
        if main_commits:
            for commit in main_commits:
                output_lines.append(f"  {commit}")
        else:
            output_lines.append("  (none)")
    elif owner_view and drift_str:
        output_lines.append("")
        output_lines.append(f"Upstream: {drift_str}")

    for lines in _step_results("context_lines", root, get_recent_commits):
        output_lines.extend(_bulk(lines))

    output_lines.append("</session-context>")

    for lines in (_step_results("nudge_lines", setup_results, cloud) if owner_view else ()):
        output_lines.extend(_bulk(lines))

    # Cloud-worklog replay surface (local only). When a cloud session has queued
    # worklog mutations to .claude/worklog-pending.md (Unit D), flag the live count
    # so the user knows to run /worklog and replay them into Obsidian. Struck-through
    # (already-skipped) entries are excluded from the count.
    if owner_view and not cloud:
        pending_path = root / ".claude" / "worklog-pending.md"
        if pending_path.exists():
            try:
                raw = pending_path.read_text(encoding="utf-8")
                # Count only the queue body, AFTER the DO-NOT-HAND-EDIT comment
                # close — the header documents the entry format with example
                # "- ADD ..." lines that must not be miscounted as pending.
                body = raw.split("-->", 1)[1] if "-->" in raw else raw
                pending_lines = [
                    l for l in body.splitlines()
                    if l.strip().startswith("- ") and not l.strip().startswith("- ~~")
                ]
                if pending_lines:
                    output_lines.append("")
                    output_lines.append(
                        f"Cloud worklog: {len(pending_lines)} pending — run /worklog to replay into Obsidian."
                    )
            except Exception:
                pass

    for lines in (_step_results("report_lines", root) if owner_view else ()):
        output_lines.extend(_bulk(lines))

    # Self-improvement loop due-check — startup only, silent when nothing is due.
    due_line = self_improvement_advisory(root, input_data.get("source")) if owner_view else ""
    if due_line:
        output_lines.append("")
        output_lines.append(due_line)

    if _STEP_FAULTS:
        output_lines.extend(["", "Session step modules: FAILED (" + "; ".join(_STEP_FAULTS) + ")"])

    # Last, so the cap cuts the cloud contract and memory index, the largest blocks, before the lines above.
    output_lines.extend(_bulk(cloud_session_blocks(root) if cloud else memory_index_lines(root)))

    print(_within_cap(output_lines, root))
    sys.exit(0)


def runsettings_cli(argv: list[str]) -> int:
    """`--setup-runsettings <checkout>`: the godot step module's status; exit 1 when it generates nothing."""
    for hook in _step_hooks("runsettings_cli"):
        return hook(argv)
    print("SKIPPED (the godot layer is not installed; nothing generates .runsettings)")
    return 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--setup-runsettings":
        sys.exit(runsettings_cli(sys.argv[2:]))
    main()
