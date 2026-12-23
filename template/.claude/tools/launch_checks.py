#!/usr/bin/env python3
"""The checks every sidecar launch passes, run by the programs that launch, so no spelling of a launch skips them.

    launcher_launch                          tools/job_runner.py, before model spend: exit 0 admits and registers
                                             the launch; a refusal prints its next step and exits 2
    fanout_fit_refusal, fanout_doctrine_refusal
                                             sidecar_fanout.py, before it spawns or detaches

A launch gets: tier fit (`_dispatch_checks.tier_fit` on its `-Q` tier or `-G` kind), no declared wide test run and
the dispatch doctrine in the session's context (`model_ladder_gate.doctrine_check`). A job of
a live fan-out this session admitted (`fanout_inventory`) met all three at the fan-out call, so a compaction since
does not refuse its queued jobs. Capacity admission and unresolved inputs are sidecar_fanout.py's own.

The doctrine is read for the session's main thread: a subprocess gets no agent id, so an Agent-tool delegate's own
skill load is not seen.
"""
import glob
import json
import os
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / ".claude" / "hooks"
sys.path.insert(0, str(HOOKS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import model_ladder_gate  # noqa: E402
import model_registry  # noqa: E402
try:
    import _dispatch_checks  # noqa: E402
except Exception:  # tier fit then runs nowhere; the launchers' own gates still hold
    _dispatch_checks = None

TRACKING_REASON = ("Launch with literal -R and -l values; a session puts its launches in a jobs file for "
                   "python3 .claude/tools/sidecar_fanout.py (reference/sidecar_dispatch.md Procedure step 5).")
MAIN_THREAD_ONLY = (" The skill load counts from the session's main thread only: a delegate hands this launch back "
                    "to its dispatcher.")


def tracking_session():
    """The session whose dispatch table records this launch: none inside a tree whose owner tracks its own
    launches (`SIDECAR_DISPATCH_OWNER`, set by bench.py for its daemons, grids and studies)."""
    if os.environ.get("SIDECAR_DISPATCH_OWNER"):
        return None
    return os.environ.get("CLAUDE_CODE_SESSION_ID")


def job(label, alias, kind, tier=None, owner_pinned=False):
    """The facts the checks read about one launch: a direct launch's values, or one listed row of a fan-out job."""
    return {"label": str(label or alias), "alias": alias, "kind": kind if isinstance(kind, str) else None,
            "tier": tier if isinstance(tier, str) else None, "owner": owner_pinned}


def dispatch_checks(jobs, notes=None):
    """The refusal for a job whose written `tier`, else its kind row, implies a tier its alias's row does not serve,
    else None. A job recorded `pick: owner` may pin outside the tier; its `pick: owner` line is appended to `notes`."""
    if _dispatch_checks is None or not jobs:
        return None
    try:
        data = model_registry.load()
    except Exception:
        return None
    unfit = []
    for one in jobs:
        try:
            row = model_registry.resolve(one["alias"], data)
        except Exception:
            continue  # an alias the registry does not know is the launcher's availability gate's
        try:
            tier, source = _dispatch_checks.job_tier(one["kind"], one["tier"])
            why = _dispatch_checks.tier_fit(one["alias"], tier, row["transport"], data, owner_pinned=one["owner"],
                                            notes=notes)
        except ValueError as err:
            why, source = str(err), None
        except Exception:
            why = None
        if why:
            unfit.append(f"`{one['label']}`: {why}" + (f" (from {source})" if source else ""))
    if not unfit:
        return None
    return ("Sidecar launch outside the tier its job implies (orchestration §5) — " + "; ".join(unfit[:8])
            + ". The job's written `tier` binds its pin; a job that writes none takes its `-G` kind row's "
            "tier (guards/tool_profiles.json). Launch a row of that tier "
            "(`python3 .claude/tools/model_registry.py for-role <tier>`); raise effort before tier.")


def launch_tiers(jobs):
    """The sorted tiers `jobs` imply, else None when one names no tiered kind or there is no readable job: the
    doctrine gate then asks for the full ladder."""
    try:
        tiers = set()
        for one in jobs:
            tier = _dispatch_checks.job_tier(one["kind"], one["tier"])[0]
            if not tier:
                return None
            tiers.add(model_registry.canonical_tier(tier))
    except Exception:
        return None
    return sorted(tiers) or None


def doctrine_refusal(session, command, jobs, root, embed_slice):
    """The dispatch-doctrine deny for this launch, else None. A state fault is printed and admits."""
    import dispatch_table
    payload = {"session_id": session, "transcript_path": dispatch_table._transcript(session), "cwd": str(root),
               "tool_name": "Bash", "tool_input": {"command": command}}
    refusal, fault = model_ladder_gate.doctrine_check(payload, tiers=lambda: launch_tiers(jobs),
                                                      embed_slice=embed_slice)
    if fault:
        print(fault, file=sys.stderr)
    return refusal and refusal + MAIN_THREAD_ONLY


def fanout_inventory(session_id, record):
    """The path of the fan-out inventory that this session's admitted fan-out call wrote, whose driver process still
    lives and which names `record` as a job's; None without one. Such a job met the launch checks at that call, and a
    compaction since must not deny it. The environment names the fan-out; the inventory on disk, which
    `sidecar_fanout.run_jobs` writes, proves it (an exported `SIDECAR_FANOUT_ID` alone proves nothing)."""
    fanout_id = os.environ.get("SIDECAR_FANOUT_ID")
    if not (fanout_id and session_id and isinstance(record, str)):
        return None
    try:
        from job_state import line_gone as gone
    except (ImportError, AttributeError):
        return None
    record = os.path.normcase(os.path.abspath(record))
    pattern = os.path.join(glob.escape(os.path.dirname(record)), "fanout-*.inventory.json")
    for path in glob.glob(pattern):
        try:
            with open(path, encoding="utf-8") as fh:
                inventory = json.load(fh)
        except (OSError, ValueError):
            continue
        if (isinstance(inventory, dict) and inventory.get("fanoutId") == fanout_id
                and inventory.get("parentSessionId") == session_id
                and gone(inventory.get("fanoutProcess")) is False
                and any(isinstance(row, dict) and os.path.normcase(os.path.abspath(str(row.get("recordPath")))) == record
                        for row in inventory.get("jobs") or [])):
            return path
    return None


def launcher_launch(command, alias=None, kind=None, tier=None, label=None, record=None, owner_pinned=False):
    """One direct launch's checks, before model spend. Returns the launcher's exit code. `command` is the call the
    doctrine gate records; the rest are the values the launch names. The plan, price and endpoint gates are the
    caller's (tools/job_runner.py `admit`)."""
    session = tracking_session()
    if session and not (record or label):
        print(TRACKING_REASON, file=sys.stderr)
        return 2
    refusal = None
    inventory = fanout_inventory(session, record)
    if not inventory:
        jobs = [job(label, alias, kind, tier, owner_pinned)] if alias else []
        notes = []
        refusal = dispatch_checks(jobs, notes)
        for line in notes:
            print(line, file=sys.stderr)
        if session and not refusal:
            # The slice is not embedded: this text may be piped or logged, and embedding records it as loaded.
            refusal = doctrine_refusal(session, command, jobs, ROOT, embed_slice=False)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    if not session:
        owner = os.environ.get("SIDECAR_DISPATCH_OWNER")
        print("[sidecar] launch tracked by its owner (%s), not a session dispatch table." % owner if owner else
              "[sidecar] CLAUDE_CODE_SESSION_ID is unset: launch is not tracked in a session dispatch table.",
              file=sys.stderr)
    return 0


def fanout_jobs(argv, root, run=None):
    """`job` for each row each job of the fan-out call `argv` lists, plus the jobs `run` (the `sidecar_fanout.Fanout`
    that call is; None a plain fan-out) starts beyond its file. [] when the call or its file cannot be read: the fan-out refuses it."""
    import sidecar_fanout
    try:
        run = run or sidecar_fanout.Fanout()
        args = run.parser().parse_args(argv)
        path = args.jobs if os.path.isabs(args.jobs) else os.path.join(str(root), args.jobs)
        raw, shared, _spill = sidecar_fanout.load_jobs(path)
        data = model_registry.load()
        found = []
        for one in raw:
            one = sidecar_fanout.normalize_job(one, data, shared)
            found += [job(one.get("label"), alias, one.get("kind"), one.get("tier"), one.get("pick") == "owner")
                      for alias, _effort in sidecar_fanout.listed_rows(one) if isinstance(alias, str)]
        found += [job(*extra) for extra in run.extra_jobs(args)]
        return found
    except (Exception, SystemExit):
        return []


def fanout_fit_refusal(argv, root, notes=None, run=None):
    """`dispatch_checks` over the fan-out call's jobs, so a pin the launcher would refuse reaches the caller and not a
    detached child's `.err`."""
    return dispatch_checks(fanout_jobs(argv, root, run), notes)


def fanout_doctrine_refusal(argv, root, run=None):
    """The doctrine deny for a fan-out call, else None. It carries the slice of the missing tiers and records them, so
    the re-issued call passes."""
    session = tracking_session()
    if not session:
        return None
    tool = run.tool.name if run else "sidecar_fanout.py"
    command = shlex.join(["python3", str(Path(root) / ".claude/tools" / tool), *argv])
    return doctrine_refusal(session, command, fanout_jobs(argv, root, run), root, embed_slice=True)
