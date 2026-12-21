#!/usr/bin/env python3
"""
Hook: PreToolUse on Bash — gate sidecar launches.

Fires for every direct `*_sidecar.sh` launch or dispatching `sidecar_fanout.py` call that
`sidecar_argv.launcher_invocations` reads: any path; segments split on `;`, `&`, `|`, newlines and
subshell parentheses; brace-group and if/while/until/for bodies; `NAME=value` and wrapper prefixes;
and `$(...)`/backtick, `eval` and `bash -c`/`sh -c` strings, each word as bash passes it (a name the call
sets is read through its value) and every body of the one production of the call's code, a script the call
writes and runs included. A sourced file or script on disk the call did not write is not read by this hook. The shared launcher calls `--launcher <path> <argv...>`
for that path, using these same checks and dispatch_table.sidecar_entries. Successful hook checks
leave receipts for the observed children (step 2); the launcher consumes them and runs the checks they
do not cover. Receipts share the table's count and age bounds.
A session dispatches through `sidecar_fanout.py`; the direct-launch branch serves the launcher's own gate
and unattended callers.
The PREFLIGHT and DOCTRINE gates use that reader, never the APPROVAL
recognizer: a gate keyed on the narrow recognizer fails open for every shape it does not recognize.

0. TIER FIT (deny path), the check the Workflow route runs (`hooks/_dispatch_checks.py`), per direct launch
   and per `sidecar_fanout.py` job (`alias`, `model` or `rows`, `kind`, written `tier`; a `rows` job is checked
   once per listed row). A job whose written `tier` (`-Q`),
   else its `-G`/`kind` row (`guards/tool_profiles.json`), declares a tier must pin a row serving it on the alias's own registry transport, else
   the launch is denied before preflight. An alias the registry does not know is left to the launcher's
   availability gate. A fan-out job's `plan` must be a live plan of its row's route (of at least one listed row's, for `rows`) for the approval in step 3.
   A fan-out whose jobs file the same call writes is checked by `sidecar_fanout.py` itself, through
   `fanout_fit_refusal`, once it can read the file and before it spawns or detaches.
0b. WIDE RUN AT LAUNCH (deny path). A job whose declared operations hold a wide test run is refused
   before the preflight: each entry of a fan-out job's `runs` and each `task` block `check` entry of its
   brief. A direct launch declares no `runs`, so only its `-f` brief's `task` block is read; the brief's
   prose never is. `gate` is the one kind that may run one. `_dispatch_checks` `wide_run_refusal` owns
   the match.
   Every relative path a check opens resolves from the directory the launch runs in (`_launch_state`). Where that is
   unknown, the hook reads no relative file and the launch's own checks cover it: the launcher repeats this one for
   a direct launch, and `sidecar_fanout.py` runs it for a fan-out. A brief or jobs file the same call writes is
   judged on its post-write text by that launcher or `sidecar_fanout.py`, not here.
1. PREFLIGHT (deny path). Direct launchers run `<launcher> --check [-m <alias>] [-A] [-U] [-W]`
   synchronously. A fan-out call has no launcher to check, so the hook uses
   `sidecar_fanout.admission_refusal` (`fanout_capacity_refusal`), confirming cached blocking readings
   through `provider_capacity.reading` within the hook deadline and its 429 cooldown. A job whose named plan,
   or whose route's every plan, has confirmed no room is refused in the call, backgrounded or not. A forecast-only shortfall
   never refuses; the fan-out paces each plan in waves (`sidecar_fanout.Waves`). A stale, missing or unreadable reading decides nothing.
   The same launcher gates each fan-out child at runtime. Availability,
   budget-band, provider-capacity, balance, and pricing refusals remain owned by the launchers.
   A direct launch whose `-R` or `-l` value comes from a shell variable is denied: tracking
   reads those values from the command text (`reference/sidecar_dispatch.md` Procedure step 5).
2. DOCTRINE (deny). A launch while the orchestration skill or the model ladder is not in this
   context (a compaction clears them) is denied with each document's load route
   (`model_ladder_gate.doctrine_check`): the full Read, or `model_registry.py for-role <tier>` for
   the tiers the launch's `-G <kind>` rows imply; a deny for another reason carries the same routes. Fan-out
   calls include their `--fold-*` authors (also under `--refold`) in doctrine and tier-fit checks. Hook-written
   receipts bind each child's label, alias, effort, kind, output directory and legal paying plans. They survive
   compaction; each increasing record attempt consumes its own use, so queued seats, plan fallbacks and memory
   retries retain the call's checks. A fan-out set occupies one receipt slot, so the count bound never cuts
   children off a checked call. Direct receipts remain one-use. Runtime capacity checks still run for each
   fan-out launch. An unplanned child runs the current doctrine check. A fan-out whose jobs file the same call
   writes has no readable contract here: `sidecar_fanout.py --detach` runs `fanout_doctrine_refusal` in the
   foreground over the file it can then read, for the agent this hook recorded as the call's caller
   (`remember_caller`: a subagent's own skill load counts, never its parent's), refuses a job that declares a
   wide run there too, and each launcher checks at runtime. `--status`, `--dry-run` and `--help` fan-out calls
   dispatch nothing and get no output.
3. APPROVAL. A validated fan-out or canonical direct launch gets `permissionDecision: allow`. A direct
   launch's `-G` must be a kind that writes nothing (`approving_gates._allowed_kinds`); shell compounds and
   extra grants fall through to normal permission.
4. CONTEXT. The hook adds `additionalContext` in two cases: the `pick: owner` lines a tier-fit pass adds, and to
   report that the doctrine gate could not read its state. The advisory never denies; unattended callers reach
   `launcher_launch`, not this branch.
   The recipe, the long-context rule, the size line, the plan rooms and the watch route reach the session
   before the call: `reference/sidecar_dispatch.md`, `/delegate`, the `[budget-posture]` line and
   `model_registry.py for-role <tier>`.

Wired in: settings.json hooks.PreToolUse matcher "Bash" (via pre_bash_dispatch.py).
"""

import json
import os
import re
import shlex
import sys
import time
import types
from pathlib import Path
from typing import NamedTuple, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bounded_run import run_bounded
import _msys
import model_ladder_gate
try:
    import _dispatch_checks
except Exception:  # tier fit then runs nowhere; the launchers' own gates still hold
    _dispatch_checks = None

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import sidecar_argv  # noqa: E402
from sidecar_argv import (  # noqa: E402  -- the one launcher exit-code table
    CAPACITY_EXIT, CAPACITY_REFUSAL_EXIT, ENDPOINT_DOWN_EXIT, PEAK_EXIT)
try:
    import approving_gates  # noqa: E402
    _APPROVING_GATES_IMPORT_ERROR = None
    _resolve = approving_gates._resolve
    _inside = approving_gates._inside
    _path_has_symlink = approving_gates._path_has_symlink
    _regular_project_file = approving_gates._regular_project_file
except Exception as exc:
    approving_gates = None
    _APPROVING_GATES_IMPORT_ERROR = "%s: %s" % (type(exc).__name__, exc)
try:
    import model_registry  # noqa: E402
except Exception:
    model_registry = None
try:
    import sidecar_fanout  # noqa: E402
except Exception:
    sidecar_fanout = None

PREFLIGHT_TIMEOUT = 45   # under pre_bash_dispatch's 75 s; the codex probe is one network call
# A launcher's own launch answers no hook deadline: a slow check only delays the launch, and this bounds a hung one.
LAUNCH_PREFLIGHT_TIMEOUT = 300
SAFE_JOB_FIELDS = frozenset({
    "label", "alias", "rows", "promptFile", "effort", "kind", "tier", "armDisclosure",
    "cacheTtl", "contextFiles", "schemaFile", "workdir", "transport", "plan", "pick", "spec",
})
REQUIRED_JOB_FIELDS = frozenset({"label", "promptFile", "kind"})  # and `alias` or `rows`, per `_listed_rows`
# Auto-approval rungs. `ultra` stays out on purpose: a job at it falls to owner approval.
SAFE_EFFORTS = frozenset(model_registry.EFFORT_ORDER) - {"ultra"} if model_registry else frozenset()  # no registry: none auto-approves
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
NON_DISPATCHING_FANOUT_ARGS = frozenset({"--status", "--dry-run", "--help", "-h"})
# The whole budget stays below pre_bash_dispatch.py's 75 s settings timeout;
# tests/test_sidecar_dispatch_context.py proves the bound.
HOOK_BUDGET_SECONDS = 70.0


_REFERENCE = re.compile(r"\$(?:\{\w+\}|\w+)")


def _launch_places(piece, cwd, known, kind, gone):
    """(directory or None, the shell's values) for each place the production's `piece` (`_shell_code`) runs a
    launcher of `kind`, its bodies included. Each shell piece is read by the looser walk from where it starts: a body
    that runs where its segment's shell stands (a substitution, `eval`, `bash -c`, stdin, a written script) starts
    there, holding the shell's values where it shares the shell (`subshell`, `current`); one the production places
    elsewhere (a wrapper's directory option, git's code, a Python launch) is unknown."""
    import _shell_code
    import _shell_walk
    import _shell_writes
    strict = piece.values
    if strict is None:  # an interpreter's program: what it launches runs from the directory the production holds
        for child in piece.children:
            yield from _launch_places(child, child.base, None, kind, gone)
        return
    values = _shell_walk.literal_values(piece.text, cwd, inherit_environment=False, known=known, gone=gone)
    for segment in strict.segments:
        bodies = piece.bodies_at(segment.start)
        tokens = _shell_writes.passed(segment.words, strict.at(segment.start))
        index = sidecar_argv.program_index(tokens)
        direct = index is not None and sidecar_argv.launches(tokens, index, kind)
        if not direct and not bodies:
            continue
        state = values.at(segment.start)
        here = state.get("PWD")
        if direct:
            yield (None if sidecar_argv.moves_directory(tokens[:index]) else here), state
        shell_here = _shell_code.placed(strict.at(segment.start).get("PWD"))
        for child in bodies:
            inherits = child.entry in ("subshell", "current")
            known_there = {key: value for key, value in state.items() if key != "PWD"} if inherits else None
            where = here if child.base == shell_here and not child.chdir else None
            yield from _launch_places(child, where, known_there, kind, gone)


def _launch_state(cmd, cwd, kind):
    """(directory, names) the shell holds where `cmd`, run in `cwd`, runs its launchers of `kind` ('sidecar' or
    'fanout'), read by the shell walk the floors read (`_shell_walk.literal_values`, with a `gone` list: a `cd` to an
    existing directory is taken unless the call names it as removed). The directory is None, unknown, where the walk
    cannot name it, cannot place every launch, or places two in different directories; a caller never substitutes
    another one. `names` holds only the literal variables the call itself set, alike at every place, so a value the
    shell would inherit stays as written."""
    import _shell_walk
    import _shell_code
    places = list(_launch_places(_shell_code.code(cmd, cwd or None), cwd, None, kind, []))
    initial = _shell_walk.literal_values(cmd, cwd, inherit_environment=False).at(-1)
    held = [{(name, value) for name, value in state.items()
             if isinstance(name, str) and name.isidentifier() and isinstance(value, str)
             and name != "PWD" and initial.get(name) != value} for _directory, state in places]
    directories = {directory for directory, _state in places}
    known = len(places) == sidecar_argv.launch_count(cmd, kind) and len(directories) == 1
    return (directories.pop() if known else None), dict(set.intersection(*held) if held else ())


def _from_launch(base, path):
    """`path` as a launch running in `base` opens it. Raises where it is relative and `base` is unknown (None), so no
    check reads another directory's file."""
    import _shell_walk
    full = _shell_walk.resolve_path(str(base or ""), str(path))
    if not os.path.isabs(full):
        raise ValueError("relative to an unknown launch directory: %s" % path)
    return Path(full)


def _launch_path(base, path):
    """`path` as a launch running in `base` opens it, or None when it cannot be resolved."""
    if not isinstance(path, str) or not path.strip():
        return None
    try:
        return _from_launch(base, path)
    except (OSError, ValueError):
        return None


def _written_paths(command, cwd):
    """Normalized paths this shell call writes before it runs (`_dispatch_checks.written_paths`)."""
    if _dispatch_checks is None:
        return set()
    try:
        return _dispatch_checks.written_paths(command, cwd)
    except Exception:
        return set()


def _path_written(path, written):
    """True when `path` is one of the normalized paths in `written`."""
    return (path is not None and bool(written)
            and os.path.normcase(os.path.abspath(str(path))) in written)


def _fanout_jobs_path(fanout, base):
    """The jobs file path `fanout` opens in `base`, or None when the call names none or the directory is unknown."""
    parsed = sidecar_argv.parse_fanout_args(fanout.args) if fanout is not None else None
    return _launch_path(base, parsed[0]) if parsed and parsed[0] else None


def _expanded(word, names):
    """`word` with each `$NAME` the call set replaced (`_shell_walk.expand_literal`), or None when any reference
    stays unknown."""
    import _shell_walk
    return _shell_walk.expand_literal(word, names)


def _expand_words(words, names):
    """`words` with the call's literal variables expanded; a word that is only a reference splits as the shell splits
    it, and a word holding an unknown reference stays as written."""
    out = []
    for word in words:
        value = _expanded(word, names)
        if value is None:
            out.append(word)
        elif value != word and _REFERENCE.fullmatch(word):
            out.extend(value.split())
        else:
            out.append(value)
    return out


def _variable_tracking_value(command, args, root):
    # Apply only shell assignments before the launch. Loop variables intentionally stay unresolved:
    # the sidecar table may enumerate them, but this gate requires a literal per-job tracking value.
    _cwd, names = _launch_state(command, root, "sidecar")
    flags = sidecar_argv.sidecar_flags(args)
    if any(
        isinstance(flags.get(flag), str)
        and (_expanded(flags[flag], names) is None or sidecar_argv._SHELL_VAR.search(_expanded(flags[flag], names)))
        for flag in ("R", "l")
    ):
        return True
    command = sidecar_argv.strip_heredocs(command)
    # The launch reader removes $(...) bodies before constructing argv. Preserve this operand-only
    # check on the heredoc-stripped command so command substitutions cannot bypass the deny.
    operand = re.compile(r'(?<!\S)-(R|l)\s+(?:"([^"]*)"|\'([^\']*)\'|(\$\([^)]*\)[^\s;&|]*|[^\s;&|]+))')
    return any("$(" in next(value for value in match.groups()[1:] if value is not None)
               for match in operand.finditer(command))


def sidecar_launch(cmd):
    """The first executed `*_sidecar.sh` Invocation in `cmd` that is not a `--check` probe, or None.
    A quoted mention, or the launcher named as another program's argument, is not executed."""
    inv = next((c for c in sidecar_argv.launcher_invocations(cmd) if c.kind == "sidecar"), None)
    return None if inv is None or inv.args[:1] == ["--check"] else inv


def fanout_launch(cmd, cwd=None, call_root=None):
    """The first executed `sidecar_fanout.py` Invocation in `cmd` that can dispatch jobs, or None.
    `cwd` is where the launch runs, for a `prepare` call's relative `--spec` ('' when unknown); `call_root` is where
    the call runs, for the variables it sets."""
    for inv in sidecar_argv.launcher_invocations(cmd, cwd):
        if inv.kind != "fanout":
            continue
        inv = _assigned(inv, cmd, call_root)
        if any(arg in NON_DISPATCHING_FANOUT_ARGS or arg.startswith("--status=") for arg in inv.args):
            continue
        return inv
    return None


def _launch_root(cmd, call_root, kind):
    """(where the call's `kind` launchers run or None when unknown, the reason the walk could not run). A `cd` before
    the launch moves every relative path it opens, so the checks read that directory's files (`_launch_state`); the
    caller asks only for a command that holds a launch."""
    try:
        return _launch_state(cmd, call_root, kind)[0], None
    except Exception as exc:
        return None, ("the launcher could not resolve where this call runs (%s: %s), so its jobs file cannot be "
                           "read; repair .claude/hooks/_shell_walk.py and rerun the launch"
                           % (type(exc).__name__, exc))


def _assigned(inv, cmd, call_root):
    """`inv` with each `$NAME` the command assigned before it replaced by its literal value. Without it a jobs
    path held in a shell variable reads as a missing file and every per-job check passes silently; an
    unassigned or substituted value stays as written (`_launch_state`)."""
    try:
        _cwd, names = _launch_state(cmd, call_root, inv.kind)
    except Exception:
        return inv
    if not names:
        return inv
    return inv._replace(args=_expand_words(inv.args, names))


def launch_preflight(cmd, root):
    """(state, refusal, check exit code or None) for a launcher's own launch, which no hook deadline bounds."""
    return _preflight(cmd, root, limit=LAUNCH_PREFLIGHT_TIMEOUT)


def run_preflight(cmd, root, deadline=None, limit=None):
    """Return (state, refusal): passed, refused, or skipped when no check ran. `deadline` is the monotonic
    time by which the hook must have answered; the check gets at most what remains of it, up to `limit`
    (PREFLIGHT_TIMEOUT when unset)."""
    return _preflight(cmd, root, deadline, limit)[:2]


def _preflight(cmd, root, deadline=None, limit=None):
    if os.environ.get("HARNESS_SIDECAR_PREFLIGHT") == "0":
        return "skipped", None, None
    inv = next((c for c in sidecar_argv.launcher_invocations(cmd) if c.kind == "sidecar"), None)
    bash = _msys.bash()
    if inv is None or not bash:
        return "skipped", None, None
    if approving_gates is None:
        return "refused", ("REFUSED at preflight (%s) — safe launcher path checks are unavailable (%s). "
                            "Repair hooks/approving_gates.py before dispatch."
                            % (os.path.basename(inv.path), _APPROVING_GATES_IMPORT_ERROR)), None
    launcher = inv.path
    root_path = Path(root).resolve()
    candidate = Path(launcher)
    candidate = candidate if candidate.is_absolute() else root_path / candidate
    try:
        launcher_path = candidate.resolve(strict=True)
        trusted_dir = (root_path / ".claude" / "scripts").resolve(strict=True)
    except OSError:
        return "skipped", None, None
    if (candidate.is_symlink() or launcher_path.parent != trusted_dir
            or not launcher_path.is_file() or _path_has_symlink(root_path, launcher_path)):
        return "skipped", None, None
    flags = sidecar_argv.sidecar_flags(inv.args)
    args = [bash, str(launcher_path), "--check"]
    if isinstance(flags.get("m"), str):
        args += ["-m", flags["m"]]
    if flags.get("A") is True:
        args.append("-A")
    if flags.get("U") is True:
        args.append("-U")
    # -W: the user authorized a peak-pricing-window dispatch; -A does not cover it (lib exit 11).
    if flags.get("W") is True:
        args.append("-W")
    limit = PREFLIGHT_TIMEOUT if limit is None else limit
    allowed = limit if deadline is None else min(limit, deadline - time.monotonic())
    if allowed < 1:
        return "refused", ("REFUSED at preflight (%s --check never started: the earlier dispatch checks used "
                "this hook's time budget) — availability and budget were not verified. Retry the dispatch."
                % os.path.basename(launcher)), None
    try:
        # Bounded: a check whose probes outlive it would otherwise hold this hook past its deadline.
        r = run_bounded(args, allowed, cwd=root, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if r.returncode is None:
            return "refused", ("REFUSED at preflight (%s --check timed out after %d s) — availability and budget "
                    "were not verified. Retry after checking the launcher."
                    % (os.path.basename(launcher), allowed)), None
    except Exception as exc:
        return "refused", ("REFUSED at preflight (%s --check could not run: %s: %s) — availability and budget "
                "were not verified. Repair the launcher check before dispatch."
                % (os.path.basename(launcher), type(exc).__name__, exc)), None
    if r.returncode == 0:
        return "passed", None, 0
    text = ((r.stderr or "") + "\n" + (r.stdout or "")).strip()
    if r.returncode == CAPACITY_EXIT:
        return "refused", ("REFUSED at preflight (%s --check exit %d) — the provider capacity check itself failed:\n%s\n"
                "-A does not lift it: no band was read. Repair the capacity check (tools/provider_capacity.py), "
                "then retry." % (os.path.basename(launcher), r.returncode, text[-1500:])), r.returncode
    if r.returncode == CAPACITY_REFUSAL_EXIT:
        return "refused", ("REFUSED at preflight (%s --check exit %d) — capacity admission refused before spawn:\n%s\n"
                "-A does not lift this refusal; wait for reset or use another plan with room."
                % (os.path.basename(launcher), r.returncode, text[-1500:])), r.returncode
    if r.returncode == ENDPOINT_DOWN_EXIT:
        return "refused", ("REFUSED at preflight (%s --check exit %d) — the row's endpoint is unavailable right now; "
                "nothing ran:\n%s\n-A does not lift it. Another listed row may serve this job; if none has room, "
                "retry after the endpoint recovers." % (os.path.basename(launcher), r.returncode, text[-1500:])), r.returncode
    if r.returncode == PEAK_EXIT:
        return "refused", ("REFUSED at preflight (%s --check exit %d) — a peak pricing window is open:\n%s\n"
                "-A does not lift it. Pass -W only when the user explicitly authorized peak pricing in this "
                "conversation; otherwise wait for off-peak or route the work to another provider."
                % (os.path.basename(launcher), r.returncode, text[-1500:])), r.returncode
    return "refused", ("REFUSED at preflight (%s --check exit %d) — the dispatch would have died the same way in the "
            "background:\n%s\nRe-select under the ladder, or pass -A and state the spend."
            % (os.path.basename(launcher), r.returncode, text[-1500:])), r.returncode


def _parse_fanout_command(command, root):
    if approving_gates is None:
        return None
    words, _why = approving_gates.simple_argv(command)
    if words is None or len(words) < 3 or words[0] not in {"python", "python3"}:
        return None
    script = _resolve(root, words[1])
    expected = (root / ".claude" / "tools" / "sidecar_fanout.py").resolve()
    if script is None or script != expected or not script.is_file() or _path_has_symlink(root, script):
        return None

    jobs = None
    out_dir = None
    index = 2
    while index < len(words):
        word = words[index]
        if word == "--out-dir" and index + 1 < len(words) and out_dir is None:
            out_dir = words[index + 1]
            index += 2
        elif word == "--detach":
            index += 1
        elif word == "--max-parallel" and index + 1 < len(words):
            try:
                width = int(words[index + 1])
            except ValueError:
                return None
            if not 1 <= width <= 4:
                return None
            index += 2
        elif not word.startswith("-") and jobs is None:
            jobs = word
            index += 1
        else:
            return None
    if jobs is None:
        return None
    jobs_path = _resolve(root, jobs)
    scratch = (root / ".claude" / "scratch").resolve()
    if (jobs_path is None or not _inside(jobs_path, scratch) or jobs_path.suffix.lower() != ".json"
            or not jobs_path.is_file() or _path_has_symlink(root, jobs_path)):
        return None
    output_path = _resolve(root, out_dir) if out_dir else jobs_path.parent / "fanout"
    if output_path is None or not _inside(output_path, scratch) or _path_has_symlink(root, output_path):
        return None
    return jobs_path


def read_fanout_jobs(path, registry=None):
    """The jobs file's jobs in sidecar_fanout's own field names, or None where sidecar_fanout refuses it."""
    if sidecar_fanout is None:
        return None
    try:
        jobs, shared, _spill = sidecar_fanout.load_jobs(path)
        return [sidecar_fanout.normalize_job(job, registry, shared) for job in jobs]
    except Exception:
        return None


def _safe_kinds():
    """The kinds a jobs file may name and still auto-approve: the table's public rows. Empty (nothing
    approves) when the table cannot be read."""
    try:
        import tool_profiles
        return frozenset(tool_profiles.public_kinds())
    except Exception:
        return frozenset()


def _listed_rows(job):
    """[(alias, effort)] the job lists: its `rows` in order, else its one `alias` + `effort`. Empty where it names
    neither, or `rows` beside `alias` or `effort` (`sidecar_fanout.normalize_job` refuses both), or `rows` is
    not a non-empty object."""
    if "rows" in job:
        rows = job["rows"]
        if "alias" in job or "effort" in job or not isinstance(rows, dict) or not rows:
            return []
        return list(rows.items())
    return [(job["alias"], job.get("effort"))] if "alias" in job else []


def _safe_fanout_job(job, root, registry):
    if not isinstance(job, dict) or not REQUIRED_JOB_FIELDS <= job.keys():
        return False
    rows = _listed_rows(job)
    if not rows:
        return False
    if not job.keys() <= SAFE_JOB_FIELDS:
        return False
    if not isinstance(job["label"], str) or not LABEL_RE.fullmatch(job["label"]):
        return False
    if job.get("kind") not in _safe_kinds() or job.get("workdir", ".") != ".":
        return False
    if not _regular_project_file(root, job.get("promptFile")):
        return False
    context_files = job.get("contextFiles", [])
    if not isinstance(context_files, list) or not all(
        _regular_project_file(root, path) for path in context_files
    ):
        return False
    schema = job.get("schemaFile")
    if schema is not None and not _regular_project_file(root, schema):
        return False
    for field in ("alias", "effort", "transport", "plan"):
        if field in job and not isinstance(job[field], str):
            return False
    if "effort" in job and job["effort"] not in SAFE_EFFORTS:
        return False
    served = []
    for alias, effort in rows:
        if not isinstance(alias, str) or (effort is not None and effort not in SAFE_EFFORTS):
            return False
        try:
            entry = model_registry.resolve(alias, registry)
            available = model_registry.model_available(alias, registry)
            plans = model_registry.plans_of(entry.get("transport"), registry)
        except Exception:
            return False
        if not available or job.get("transport", entry.get("transport")) != entry.get("transport"):
            return False
        served.append((entry.get("transport"), plans))
    # The fan-out runs a `rows` job on the row its plan pays for, so a named plan need serve only one row.
    if "plan" in job:
        return any(job["plan"] in plans for _transport, plans in served)
    return all(transport in plans for transport, plans in served)


def fanout_allowed(payload):
    if model_registry is None or approving_gates is None:
        return False
    root = approving_gates.trusted_root(payload)
    if root is None:
        return False
    jobs_path = _parse_fanout_command((payload.get("tool_input") or {}).get("command"), root)
    if jobs_path is None:
        return False
    try:
        registry = model_registry.load()
    except Exception:
        return False
    jobs = read_fanout_jobs(jobs_path, registry)
    return (isinstance(jobs, list)
            and 0 < len(jobs) <= 8
            and len({job.get("label") for job in jobs if isinstance(job, dict)}) == len(jobs)
            and all(_safe_fanout_job(job, root, registry) for job in jobs))


def _read_fanout(fanout, root):
    """(args, path, data, jobs, spill): the call's parsed arguments, jobs file, registry, normalized jobs
    and spill directory. Raises where `sidecar_fanout` refuses the call or its file."""
    args = sidecar_fanout.build_parser().parse_args(fanout.args)
    path = _from_launch(root, args.jobs)
    raw, shared, spill = sidecar_fanout.load_jobs(path)
    data = model_registry.load()
    return args, path, data, [sidecar_fanout.normalize_job(job, data, shared) for job in raw], spill


def fanout_capacity_refusal(fanout, root, deadline):
    """Admission from cached capacity, with blocking readings confirmed by the provider reader.

    Confirmation runs once per plan through the existing CLI, bounded by the remaining hook deadline.
    The provider owns live-read locking and the 429 cooldown; an unconfirmed refusal decides nothing.
    Positive headroom admits even below the forecast; the fan-out owns pacing. A refold launches no seat.
    """
    if (fanout is None or sidecar_fanout is None or model_registry is None
            or os.environ.get("HARNESS_SIDECAR_PREFLIGHT") == "0" or time.monotonic() >= deadline):
        return None
    try:
        args, _path, data, jobs, _spill = _read_fanout(fanout, root)
        if getattr(args, "refold", False):
            return None
        capacity = sidecar_fanout.provider_bands.provider_capacity
        seen = {}

        def read(transport, table):
            if transport in seen:
                return seen[transport]
            seen[transport] = None
            got = capacity.confirmed_blocking(transport, table, min(PREFLIGHT_TIMEOUT, deadline - time.monotonic()),
                                              run_bounded, cwd=root)
            seen[transport] = got
            return got

        return sidecar_fanout.admission_refusal(jobs, data, read=read)
    except (Exception, SystemExit):
        return None


def fanout_contract(fanout, root):
    """Children observed in the call, including deferred authors and every legal paying-plan route.
    Room and memory admission may change before a queued child starts; neither changes its pin.
    """
    if fanout is None or sidecar_fanout is None or model_registry is None:
        return []
    try:
        args, path, data, jobs, spill = _read_fanout(fanout, root)
        directory = sidecar_argv.fanout_out_dir(str(path), args.out_dir, spill,
                                                sidecar_argv.fanout_repo(root, str(sidecar_fanout.REPO)))
        directory = _from_launch(root, directory)
        if getattr(args, "refold", False):
            directory = sidecar_fanout.refold_dir(directory)
        children = [] if getattr(args, "refold", False) else list(jobs)
        if args.fold_alias and args.fold_effort and args.fold_subject:
            fold_plan = args.fold_plan
            payers = {job.get("plan") for job in jobs}
            if not fold_plan and len(payers) == 1 and None not in payers:
                payer = next(iter(payers))
                route = model_registry.resolve(args.fold_alias, data)["transport"]
                if payer in model_registry.plans_of(route, data):
                    fold_plan = payer
            children += [{"label": sidecar_fanout.FOLD_LABEL.format(index), "alias": args.fold_alias,
                          "effort": args.fold_effort, "kind": "author", "plan": fold_plan}
                         for index in range(1, len(args.fold_subject) + 1)]
        contracts = []
        import tool_profiles
        for job in children:
            # One contract per row the job lists: the fan-out runs a `rows` job on the row its plan pays for,
            # so each row is a legal pin. A named plan skips a `rows` job's rows it does not serve and raises
            # when it serves none, as it does for an alias it does not serve.
            listed = [(alias, effort) for alias, effort in sidecar_fanout.listed_rows(job) if isinstance(alias, str)]
            served = 0
            for alias, effort in listed:
                route = model_registry.resolve(alias, data)["transport"]
                legal = model_registry.plans_of(route, data)
                plans = [job["plan"]] if job.get("plan") else legal
                if job.get("rows") and job.get("plan") and job["plan"] not in legal:
                    continue
                if not plans or any(plan not in legal for plan in plans):
                    raise ValueError("fan-out paying plan does not serve its alias")
                served += 1
                contracts.append({"job": (str(job.get("label") or alias), alias, job.get("kind"), job.get("plan")),
                                  "tier": job.get("tier"), "pick": job.get("pick"),
                                  "effort": effort, "plans": plans, "jobsFile": str(path),
                                  "directory": os.path.normcase(os.path.abspath(directory))})
            if listed and not served:
                raise ValueError("fan-out paying plan does not serve a listed row")
        return contracts
    except (Exception, SystemExit):
        return []


class LaunchJob(NamedTuple):
    """The four fields a launch's receipt and its tier check identify a job by. A written tier travels beside
    it (`written_tiers`), never inside it, so a receipt another hook version stored with a fifth field reads
    through `job[:4]`."""
    label: str
    alias: str
    kind: Optional[str]
    plan: Optional[str]


def launch_jobs(direct, fanout, root, contracts=None):
    """[LaunchJob] for the direct launch or each readable fan-out job, else []. The third field is the job's
    kind (a direct launch's `-G`, a fan-out job's `kind`), None when it names none. The plan is who pays: the
    launcher's own plan (`model_registry.plan_for_launcher`) for a direct launch, a fan-out job's `plan` key;
    None leaves the default to `currency`."""
    if direct is not None:
        flags = sidecar_argv.sidecar_flags(direct.args)
        alias = flags.get("m")
        if not isinstance(alias, str):
            return []
        kind = flags.get("G") if isinstance(flags.get("G"), str) else None
        label = flags.get("l") if isinstance(flags.get("l"), str) else alias
        try:
            plan = model_registry.plan_for_launcher(direct.path) if model_registry is not None else None
        except Exception:
            plan = None
        return [LaunchJob(label, alias, kind, plan)]
    return [LaunchJob(*contract["job"][:4])
            for contract in (fanout_contract(fanout, root) if contracts is None else contracts)]


def fanout_jobs_unwritten(fanout, root):
    """True when this hook cannot find the fan-out's jobs file where the launch will look (`root`, its directory, or
    None when unknown): the file is not written yet, or its relative path has no known directory. Each job's launcher
    then runs the doctrine check once it reads it. A file nothing writes never launches."""
    parsed = sidecar_argv.parse_fanout_args(fanout.args) if fanout is not None else None
    if not parsed or not parsed[0]:
        return False
    try:
        return not _from_launch(root, parsed[0]).exists()
    except ValueError:
        return True


def written_tiers(direct, fanout, root, contracts=None):
    """{label: written tier} of the launch's jobs that write one: a direct launch's `-Q`, a fan-out job's `tier`."""
    if direct is not None:
        flags = sidecar_argv.sidecar_flags(direct.args)
        jobs = launch_jobs(direct, None, root)
        return {jobs[0][0]: flags["Q"]} if jobs and isinstance(flags.get("Q"), str) else {}
    if fanout is None:
        return {}
    found = fanout_contract(fanout, root) if contracts is None else contracts
    return {c["job"][0]: c["tier"] for c in found if c.get("tier")}


def owner_pin_labels(direct, fanout, root, contracts=None):
    """{label} of the launch's jobs recorded `pick: owner`: a direct launch's `-Y <pick>,<spec>`, a fan-out job's `pick`."""
    if direct is not None:
        flags = sidecar_argv.sidecar_flags(direct.args)
        jobs = launch_jobs(direct, None, root)
        pin = flags.get("Y")
        return {jobs[0][0]} if jobs and isinstance(pin, str) and pin.split(",")[0] == "owner" else set()
    if fanout is None:
        return set()
    found = fanout_contract(fanout, root) if contracts is None else contracts
    return {c["job"][0] for c in found if c.get("pick") == "owner"}


def launch_tiers(direct, fanout, root, contracts=None):
    """The sorted tiers the launch's jobs imply through their written `tier`, else their kind row (a direct
    launch's `-G`, a fan-out job's `kind`), else None when a job names no tiered kind or the launch has no
    readable job: the doctrine gate then asks for the full ladder."""
    try:
        written = written_tiers(direct, fanout, root, contracts)
        tiers = set()
        for label, _alias, kind, _plan in launch_jobs(direct, fanout, root, contracts):
            tier = _dispatch_checks.job_tier(kind, written.get(label))[0]
            if not tier:
                return None
            tiers.add(model_registry.canonical_tier(tier))
    except Exception:
        return None
    return sorted(tiers) or None


def with_written_tiers(jobs, written):
    """`launch_jobs`' jobs with each written tier (`written_tiers`' {label: tier}) appended as a fifth field."""
    return [(*job[:4], written[job[0]]) if job[0] in written else tuple(job[:4]) for job in jobs]


def dispatch_checks(jobs, owner_labels=(), notes=None):
    """The refusal for a job whose written `tier` (a fifth field, `with_written_tiers`), else its kind row,
    implies a tier its alias's row does not serve, else None. A job of four fields or five checks alike.
    A job whose label is in `owner_labels` (recorded `pick: owner`, `owner_pin_labels`) may pin outside the tier;
    its `pick: owner` line is appended to `notes`."""
    if _dispatch_checks is None or model_registry is None or not jobs:
        return None
    try:
        data = model_registry.load()
    except Exception:
        return None
    unfit = []
    for label, alias, kind, _plan, *written in jobs:
        try:
            row = model_registry.resolve(alias, data)
        except Exception:
            continue
        try:
            tier, source = _dispatch_checks.job_tier(kind, written[0] if written else None)
            why = _dispatch_checks.tier_fit(alias, tier, row["transport"], data, owner_pinned=label in owner_labels,
                                            notes=notes)
        except ValueError as err:
            why, source = str(err), None
        except Exception:
            why = None
        if why:
            unfit.append(f"`{label}`: {why}" + (f" (from {source})" if source else ""))
    if unfit:
        return ("Sidecar launch outside the tier its job implies (orchestration §5) — " + "; ".join(unfit[:8])
                + ". The job's written `tier` binds its pin; a job that writes none takes its `-G` kind row's "
                "tier (guards/tool_profiles.json). Launch a row of that tier "
                "(`python3 .claude/tools/model_registry.py for-role <tier>`); raise effort before tier.")
    return None


def _brief_text(path, base):
    """The text of a job's brief as a launch in `base` opens it, or None when it cannot be read."""
    if not isinstance(path, str) or not path.strip():
        return None
    try:
        with open(_from_launch(base, path), encoding="utf-8") as source:
            return source.read()
    except (OSError, ValueError):
        return None


def wide_run_refusal(direct, fanout, base, root, written=()):
    """The denial when a launched job's declared operations hold a wide test run, else None.

    A fan-out job hands its declared `runs` and its `promptFile` brief; a direct launch declares no `runs` and
    hands its `-f` brief, both opened from `base`, the launch's directory (None when unknown: only absolute paths
    are read). Only a brief's `task` block is read. A brief the same call writes is not read here: the launcher
    opens its post-write text (`written` holds the paths the call writes). `_dispatch_checks.wide_run_refusals`
    owns the match and the joined denial, and a `gate` job passes."""
    if _dispatch_checks is None:
        return None
    if fanout is not None and _path_written(_fanout_jobs_path(fanout, base), written):
        return None  # the same call rewrites the jobs file: sidecar_fanout.py checks post-write text
    launched = []
    try:
        if direct is not None:
            flags = sidecar_argv.sidecar_flags(direct.args)
            brief = flags.get("f")
            if _path_written(_launch_path(base, brief), written):
                return None
            launched.append((str(flags.get("l") or flags.get("m") or "job"), flags.get("G"), None, brief))
        elif fanout is not None:
            _args, _path, _data, jobs, _spill = _read_fanout(fanout, base)
            launched = [(str(job.get("label") or "job"), job.get("kind"), _dispatch_checks.declared_runs(job),
                         None if _path_written(_launch_path(base, job.get("promptFile")), written)
                         else job.get("promptFile")) for job in jobs if isinstance(job, dict)]
    except (Exception, SystemExit):
        return None
    items = [(label, kind, runs, _brief_text(path, base)) for label, kind, runs, path in launched]
    return _dispatch_checks.wide_run_refusals(items, root)


CHECKS_KEY = "sidecar_launch_checks"
TRACKING_REASON = ("Launch with literal -R and -l values; a session puts its launches in a jobs file for "
                   "python3 .claude/tools/sidecar_fanout.py (reference/sidecar_dispatch.md Procedure step 5).")


def checked_job(job):
    pin = list(job)
    pin[3] = pin[3] or model_registry.resolve(pin[1])["transport"]
    return pin


def _write_intents(payload, contracts):
    """One launch intent per out dir this call's fan-out writes, naming the labels it launches. The fan-out
    claims its own call's intent by jobs file and labels (`sidecar_fanout.claim_launch_intent`), so its
    inventory names the call that launched it. A failed write leaves the join to the issue-time rule."""
    call, session = payload.get("tool_use_id"), payload.get("session_id")
    if not call or not session or sidecar_fanout is None or not contracts:
        return
    try:
        jobs_path = Path(contracts[0]["jobsFile"])
        by_dir = {}
        for contract in contracts:
            by_dir.setdefault(contract["directory"], []).append(contract["job"][0])
        for directory, labels in by_dir.items():
            sidecar_fanout.write_launch_intent(directory, call, session, labels, jobs_path)
    except (Exception, SystemExit):
        return


def _write_direct_intents(payload, entries):
    """One launch intent per direct launch, at its record path (X1 S2 U6): the launcher's `sc_claim_call`
    claims it by rename, so its journal rows name the call. `sidecar_entries` already drops a record path
    that names a shell variable, so an untracked launch writes nothing and records `call: null`."""
    call, session = payload.get("tool_use_id"), payload.get("session_id")
    if not call or not session or sidecar_fanout is None:
        return
    try:
        for entry in entries:
            record = entry.get("record")
            if record:
                labels = [job.get("label") for job in entry.get("jobs") or [] if job.get("label")]
                sidecar_fanout.write_record_launch_intent(record, call, session, labels)
    except (Exception, SystemExit):
        return


def remember_checks(payload, direct, fanout, root, preflight, contracts=None):
    """Hook receipts for the checked snapshot; direct launches keep the resolver's one-use identity."""
    import dispatch_table as table
    import _hook_state
    sid = payload.get("session_id")
    if not sid:
        return
    now = time.time()
    entries, _ = table.sidecar_entries(dict(payload, cwd=root)) if direct else ([], [])
    jobs = launch_jobs(direct, fanout, root, contracts)
    flags = sidecar_argv.sidecar_flags(direct.args) if direct else {}
    receipts = []
    for entry in entries:
        job = jobs[0] if direct and jobs else next((j for j in jobs if j[0] == table._label(entry)), None)
        entry.setdefault("issued_at", now)
        receipts.append({"entry": entry, "job": checked_job(job) if job else None, "at": now, "used": False,
                         "call": payload.get("tool_use_id"),
                         "preflight": preflight == "passed",
                         "capacity_flags": {k: flags[k] for k in ("m", "A", "U", "W") if k in flags}})

    if fanout:
        receipts = []
        found = fanout_contract(fanout, root) if contracts is None else contracts
        _write_intents(payload, found)
        for contract in found:
            label, alias, _kind, _plan = contract["job"][:4]
            observed, _ = table.sidecar_entries(payload, jobs=[{
                "label": label, "model": alias, "effort": contract["effort"], "kind": "fanout",
                "launcher": "sidecar_fanout", "fanout_dir": contract["directory"], "record": None}])
            entry = observed[0]
            entry["issued_at"] = now
            receipts.append({"entry": entry, "fanout": contract, "at": now, "last_attempt": 0,
                             "call": payload.get("tool_use_id")})
        if receipts:
            receipts = [{"entry": receipts[0]["entry"], "children": receipts, "at": now,
                         "call": payload.get("tool_use_id")}]
    else:
        _write_direct_intents(payload, entries)

    def save(state):
        kept = [r for r in state.get(CHECKS_KEY) or [] if now - r.get("at", 0) < table.STALE_SECONDS]
        state[CHECKS_KEY] = (kept + receipts)[-table.MAX_PENDING:]
    _hook_state.update_json_locked(_hook_state.state_path(sid), save, raising=True)


def take_checks(payload, entry, job, flags):
    import dispatch_table as table
    import _hook_state
    found = []
    sid = payload.get("session_id")
    if not sid:
        return False, False

    def take(state):
        receipts = state.get(CHECKS_KEY) or []
        pending = [r["entry"] for r in receipts] + (state.get(table.STATE_KEY) or [])
        for receipt in (child for group in receipts for child in group.get("children", [group])):
            contract = receipt.get("fanout")
            if contract:
                if time.time() - receipt.get("at", 0) >= table.STALE_SECONDS:
                    continue
                # A receipt persists across hook versions; another checkout's hook may store a longer job.
                label, alias, kind, _plan = contract["job"][:4]
                if (list(job[:3]) != [label, alias, kind] or job[3] not in contract["plans"]
                        or flags.get("e") != contract["effort"]):
                    continue
                record = entry.get("record")
                if not record or os.path.normcase(os.path.abspath(os.path.dirname(record))) != contract["directory"]:
                    continue
                match = re.fullmatch(re.escape(label) + r"(?:\.attempt([2-9]|[1-9][0-9]+))?\.record\.json",
                                     os.path.basename(record))
                attempt = int(match.group(1) or 1) if match else 0
                if attempt <= receipt.get("last_attempt", 0):
                    continue
                receipt["last_attempt"] = attempt
                found.append((True, False))
                break
            if (receipt.get("used") or time.time() - receipt.get("at", 0) >= table.STALE_SECONDS
                    or (receipt.get("job") is not None and list(receipt["job"][:4]) != checked_job(job))):
                continue
            if not table.same_sidecar(receipt["entry"], entry, sid, pending):
                continue
            receipt["used"] = True
            capacity = {k: flags[k] for k in ("m", "A", "U", "W") if k in flags}
            found.append((receipt.get("job") is not None,
                          receipt.get("preflight") and receipt.get("capacity_flags") == capacity))
            break
    _hook_state.update_json_locked(_hook_state.state_path(sid), take, raising=True)
    return found[0] if found else (False, False)


def tracking_session():
    """The session whose dispatch table records this launch: none inside a tree whose owner tracks its own
    launches (`SIDECAR_DISPATCH_OWNER`, set by bench.py for its daemons, grids and studies)."""
    if os.environ.get("SIDECAR_DISPATCH_OWNER"):
        return None
    return os.environ.get("CLAUDE_CODE_SESSION_ID")


def fanout_admitted(session_id, record):
    """True when `record` belongs to a job of a fan-out inventory that this session's admitted fan-out call wrote and
    whose driver process still lives: its queued jobs met the doctrine at that call, and a compaction since must not
    deny them. The environment names the fan-out; the inventory on disk, which `sidecar_fanout.run_jobs` writes, proves
    it (an exported `SIDECAR_FANOUT_ID` alone proves nothing)."""
    fanout_id = os.environ.get("SIDECAR_FANOUT_ID")
    if not (fanout_id and session_id and isinstance(record, str)):
        return False
    import glob
    try:
        import watch_records
        gone = watch_records._process_line_gone
    except (ImportError, AttributeError):
        return False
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
                and any(isinstance(job, dict) and os.path.normcase(os.path.abspath(str(job.get("recordPath")))) == record
                        for job in inventory.get("jobs") or [])):
            return True
    return False


def launcher_launch(launcher, argv):
    """The shared launcher's argv entrypoint; checks and registers before model spend."""
    import dispatch_table as table
    root = str(Path(__file__).resolve().parents[2])
    command = shlex.join(["bash", launcher, *argv])
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": os.getcwd(),
               "session_id": tracking_session()}
    payload["transcript_path"] = table._transcript(payload["session_id"])
    direct = sidecar_launch(command)
    if direct is None:
        return 0
    entries, untracked = table.sidecar_entries(payload)
    if payload["session_id"] and not entries:
        print(TRACKING_REASON, file=sys.stderr)
        return 2
    flags = sidecar_argv.sidecar_flags(argv)
    checked_direct = direct
    default = os.environ.get("SC_DISPATCH_DEFAULT_MODEL")
    if "m" not in flags and default:
        checked_direct = direct._replace(args=["-m", default, *argv])
    jobs = launch_jobs(checked_direct, None, root)
    checked, preflight = take_checks(payload, entries[0], jobs[0], flags) if entries and jobs else (False, False)
    pinned = []
    refusal = None if checked else dispatch_checks(with_written_tiers(jobs, written_tiers(checked_direct, None, root)),
                                                   owner_labels=owner_pin_labels(checked_direct, None, root),
                                                   notes=pinned)
    for line in pinned:
        print(line, file=sys.stderr)
    # An admitted fan-out's own job was checked at its fan-out call (its wide run and its doctrine), so both
    # skips decide on the same proven fact: the live inventory on disk naming this record, never an inherited name.
    fanout_job = bool(payload["session_id"]) and fanout_admitted(payload["session_id"], flags.get("R"))
    # The hook reads no relative brief when it cannot name the launch's directory; here it is this process's own.
    if refusal is None and payload["session_id"] and not fanout_job:
        refusal = wide_run_refusal(checked_direct, None, os.getcwd(), root)
    if refusal is None and not checked and payload["session_id"] and not fanout_job:
        refusal, fault = model_ladder_gate.doctrine_check(
            payload, tiers=lambda: launch_tiers(checked_direct, None, root), embed_slice=False)
        if fault:
            print(fault, file=sys.stderr)
    code = None
    if refusal is None and not preflight:
        _state, refusal, code = launch_preflight(command, root)
    if refusal:
        print(refusal, file=sys.stderr)
        # A refusal the launcher's --check made keeps its exit code (lib/sidecar_common.sh), so the caller reads the
        # launcher's own reason (sidecar_argv.LAUNCHER_EXITS, PLAN_REFUSAL_EXITS); this hook's own refusal is 2.
        return code or 2
    for line in untracked:
        print(line, file=sys.stderr)
    if payload["session_id"]:
        table.register_sidecars(payload, entries, actual=True)
    else:
        owner = os.environ.get("SIDECAR_DISPATCH_OWNER")
        print("[sidecar] launch tracked by its owner (%s), not a session dispatch table." % owner if owner else
              "[sidecar] CLAUDE_CODE_SESSION_ID is unset: launch is not tracked in a session dispatch table.",
              file=sys.stderr)
    return 0


CALLERS_KEY = "fanout_callers"
CALLER_FRESH_SECONDS = 600


def _caller_key(fanout, base):
    """The normalized jobs-file path a fan-out call opens from `base`: the one name the hook that admitted the call
    and the fan-out process it started both derive, or None when the call names none or `base` is unknown."""
    path = _fanout_jobs_path(fanout, base)
    return os.path.normcase(os.path.abspath(str(path))) if path is not None else None


def remember_caller(payload, fanout, base):
    """Record who makes this fan-out call, for the process it starts. A subagent shares its parent's session id and
    keeps its own skill-load marker (`_hook_state._agent_suffix`), and the client gives a Bash child no agent id, so
    only this hook, which holds the payload, can name the caller. The newest record of a jobs file wins, so a main
    thread call that follows a delegate's on the same file reads as the main thread. A failed write leaves the
    fan-out judged as the main thread, the reading it had before this record."""
    sid, key = payload.get("session_id"), _caller_key(fanout, base)
    if not sid or not key:
        return
    import _hook_state
    now = time.time()
    agent = str(payload.get("agent_id") or "").strip()

    def save(state):
        kept = [r for r in state.get(CALLERS_KEY) or []
                if isinstance(r, dict) and r.get("jobs") != key and now - r.get("at", 0) < CALLER_FRESH_SECONDS]
        state[CALLERS_KEY] = kept + [{"jobs": key, "agent_id": agent, "at": now}]
    _hook_state.update_json_locked(_hook_state.state_path(sid), save)


def caller_agent(session_id, fanout, base):
    """The agent id `remember_caller` recorded for this fan-out call's jobs file, "" for the main thread or when no
    fresh record names one."""
    key = _caller_key(fanout, base)
    if not session_id or not key:
        return ""
    import _hook_state
    records = _hook_state.read_json_salvage(_hook_state.state_path(session_id)).get(CALLERS_KEY) or []
    now = time.time()
    for record in reversed(records):
        if isinstance(record, dict) and record.get("jobs") == key and now - record.get("at", 0) < CALLER_FRESH_SECONDS:
            return str(record.get("agent_id") or "")
    return ""


def fanout_doctrine_refusal(fanout_args, root):
    """The doctrine deny for a fan-out call a detached driver would otherwise refuse out of the session's sight,
    else None. `sidecar_fanout.py --detach` calls it in the foreground, over the jobs file the call can now read
    (the hook cannot read one the same call writes), for the session `tracking_session` names: the one each
    launcher checks, and for the agent the admitting hook recorded as the caller (`remember_caller`), whose own
    skill load is the one that counts. The deny carries the slice of the missing tiers and records them, so the
    re-issued call passes in the foreground and in every child launcher."""
    sid = tracking_session()
    if not sid:
        return None
    fanout = types.SimpleNamespace(args=list(fanout_args))
    contracts = fanout_contract(fanout, root)
    import dispatch_table
    payload = {"session_id": sid, "transcript_path": dispatch_table._transcript(sid),
               "cwd": str(root), "tool_name": "Bash", "tool_input": {"command": shlex.join([
                   "python3", str(Path(root) / ".claude/tools/sidecar_fanout.py"), *fanout_args])}}
    agent = caller_agent(sid, fanout, root)
    if agent:
        payload["agent_id"] = agent
    refusal, _fault = model_ladder_gate.doctrine_check(
        payload, tiers=lambda: launch_tiers(None, fanout, root, contracts), embed_slice=True)
    if _fault and not refusal:
        print(_fault, file=sys.stderr)
    return refusal


def fanout_fit_refusal(fanout_args, root, notes=None):
    """`dispatch_checks` over the fan-out call's jobs, fold authors included, else None: the tier-fit deny this hook
    cannot make for a jobs file the same call writes. `sidecar_fanout.py` calls it in its own call, before it spawns or
    detaches anything, so a pin the launcher would refuse reaches the caller and not a detached child's `.err`. A job
    this hook already checked for the call (a fresh fan-out receipt with its label, pin, kind and directory) is not
    checked again. A call it cannot read decides nothing; each launcher still runs its own check."""
    fanout = types.SimpleNamespace(args=list(fanout_args))
    contracts = fanout_contract(fanout, root)
    held = _receipted_fanout_jobs()
    unchecked = {(tuple(c["job"][:3]), c["directory"]) for c in contracts} - held
    return dispatch_checks(
        with_written_tiers([job for job in launch_jobs(None, fanout, root, contracts)
                            if any(key[0] == tuple(job[:3]) for key in unchecked)],
                           written_tiers(None, fanout, root, contracts)),
        owner_labels=owner_pin_labels(None, fanout, root, contracts), notes=notes)


def _receipted_fanout_jobs():
    """{((label, alias, kind), directory)} of each fresh fan-out receipt this session's hook wrote."""
    import dispatch_table as table
    import _hook_state
    sid = tracking_session()
    if not sid:
        return set()
    state = _hook_state.read_json_salvage(_hook_state.state_path(sid)) or {}
    now = time.time()
    return {(tuple(child["fanout"]["job"][:3]), child["fanout"]["directory"])
            for group in state.get(CHECKS_KEY) or [] for child in group.get("children", [group])
            if child.get("fanout") and now - child.get("at", 0) < table.STALE_SECONDS}


def main():
    started = time.monotonic()
    data = json.load(sys.stdin)
    if data.get("tool_name") != "Bash":
        return
    tool_input = data.get("tool_input") or {}
    cmd = tool_input.get("command") or ""
    root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    call_root = data.get("cwd") or os.getcwd()
    direct = sidecar_launch(cmd)
    # Every Bash call runs this hook, so only a call the launch reader sees launching pays the directory's walk.
    may_fanout = sidecar_argv.launch_count(cmd, "fanout")
    if not direct and not may_fanout:
        return
    launch_root, cwd_fault = _launch_root(cmd, call_root, "fanout") if may_fanout else (None, None)
    # A `prepare` call's jobs file is found only through the directory its launch runs in.
    fanout = fanout_launch(cmd, launch_root or "", call_root) if may_fanout else None
    if not direct and not fanout and not (cwd_fault and sidecar_argv.runs_prepare(cmd)):
        return
    direct_root = _launch_root(cmd, call_root, "sidecar")[0] if direct else None
    doctrine = None

    def deny(reason):
        # One deny names every unmet precondition (instruction_quality §3): the doctrine retry rides along.
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": " ".join(r for r in (reason, doctrine) if r),
            }
        }))

    if cwd_fault:
        deny(cwd_fault)
        return
    if fanout:
        remember_caller(data, fanout, launch_root)
    written = _written_paths(cmd, call_root)
    jobs_written = _path_written(_fanout_jobs_path(fanout, launch_root), written)
    contracts = [] if jobs_written else fanout_contract(fanout, launch_root)
    deferred = jobs_written or fanout_jobs_unwritten(fanout, launch_root)
    doctrine, doctrine_fault = (None, None) if deferred else \
        model_ladder_gate.doctrine_check(data, tiers=lambda: launch_tiers(direct, fanout, root, contracts),
                                         embed_slice=True)
    if direct:
        if _variable_tracking_value(cmd, direct.args, root):
            deny(TRACKING_REASON)
            return
    pinned = []
    fit_refusal = dispatch_checks(with_written_tiers(launch_jobs(direct, fanout, root, contracts),
                                                     written_tiers(direct, fanout, root, contracts)),
                                  owner_labels=owner_pin_labels(direct, fanout, root, contracts), notes=pinned)
    if fit_refusal:
        deny(fit_refusal)
        return
    wide_refusal = wide_run_refusal(direct, fanout, direct_root if direct else launch_root, root, written)
    if wide_refusal:
        deny(wide_refusal)
        return
    capacity_refusal = None if jobs_written else fanout_capacity_refusal(fanout, launch_root, started + HOOK_BUDGET_SECONDS)
    if capacity_refusal:
        deny(capacity_refusal)
        return
    fanout_is_allowed = bool(fanout) and not jobs_written and fanout_allowed(data)

    preflight_state = "skipped"
    if direct:
        preflight_state, refusal = run_preflight(cmd, root, started + HOOK_BUDGET_SECONDS)
        if refusal:
            deny(refusal)
            return
    if doctrine:
        deny(None)
        return

    if not doctrine_fault and not deferred:
        remember_checks(data, direct, fanout, root, preflight_state, contracts)

    output = {"hookEventName": "PreToolUse"}
    if fanout_is_allowed:
        output["permissionDecision"] = "allow"
        output["permissionDecisionReason"] = (
            "Auto-approved: the sidecar fan-out is structurally safe; "
            "its launchers retain their budget and quota gates"
        )
    approval_root = approving_gates.trusted_root(data) if approving_gates is not None else None
    if direct and preflight_state == "passed" and approval_root is not None:
        ok, _why = approving_gates.sidecar_launch_shape(cmd, approval_root)
        if ok:
            output.update(approving_gates.allow(
                "canonical sidecar launch; preflight passed"))

    context = [line for line in (doctrine_fault, *pinned) if line]
    if context:
        output["additionalContext"] = "\n".join(context)

    if len(output) > 1:
        sys.stdout.write(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--launcher"]:
        try:
            sys.exit(launcher_launch(sys.argv[2], sys.argv[3:]))
        except Exception as exc:
            print("[sidecar] launch checks/tracking failed: %s: %s; nothing started." %
                  (type(exc).__name__, exc), file=sys.stderr)
            sys.exit(2)
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
