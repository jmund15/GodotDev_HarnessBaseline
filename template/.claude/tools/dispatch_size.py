#!/usr/bin/env python3
"""What one dispatch will read: job count, model and effort, reading per job, and the reading jobs repeat.

Usage:
    dispatch_size.py <file>      a `sidecar_fanout.py` jobs file, or `dispatch.js` / `dispatch_chains.js` /
                                 `review_fanout.js` Workflow args saved as JSON

Prints one line, for example
    dispatch size: 4 jobs (opus·high ×4); reading 172/170/231/168 KB; 150 KB read by all 4 (600 KB total)
    dispatch size: 4 jobs (opus·high ×4); reading 3/3/3/3 KB; names 157 KB more (read by all 4: 628 KB)
    dispatch size: 1 job (haiku·high); reading 401 KB; heaviest reading 109% of its window; over its usable window: wide (164250 tokens > 150000)

A job reads its prompt (`promptPath`, `promptFile`, or an inline `prompt`), each `contextFiles` and
`mustRead` path, and the dispatch's shared `contextPath` / `contextPrefixPath`. A path a job lists twice
counts once for that job. A path two or more jobs read is duplicated reading: it counts once per path at
its multiplier. An unreadable path counts 0 and is named in the line. Sizes are file bytes in KB (1024).

A seat told to read a file its prompt or a context file names reads it too. `names` counts each existing
file whose repo-relative or absolute path appears in backticks (an optional `:line` suffix is dropped) in a
job's prompt, `promptPath` / `promptFile`, `contextFiles` or the shared context, once per job and once per
file in the total, unless the job already lists that path. Two or more jobs naming one file are its
`read by` group. The scan is one level deep: a named file's own names are not followed, and a text file
over MAX_SCAN_BYTES is not scanned, and is sized by its byte count without being read.

A job's reading also gets its fit: tokens from UTF-8 decoded characters (replacement on invalid
bytes) at CHARS_PER_TOKEN (the measured rate: a median of 2.50 characters per token over 43 large tool results,
range 2.10-3.04), against the input point the job compacts at (`model_registry.compaction_point` for the job's
transport, `window_fit`): 467000 for an opus job under a 500000 login. A job's reading has three buckets, each
decided from facts in the job and its brief:
  listed        the brief, `contextFiles`, `mustRead` and the shared context; counted whole.
  named inputs  a named file that is neither inside the `writeSet` of the brief's `task` block nor cited with a
                `:N` or `:N-M` suffix; counted whole. A file cited both bare outside the `writeSet` and with a
                suffix is an input.
  named spans   a named file inside the `writeSet`, or cited with a line suffix; the job reads ranges of it.
A named file whose own tokens exceed the job's point cannot be read whole, and a named file the job's own
`searchSources` list holds is only searched: each counts 0 and is a `searchSources` entry. `lowerTokens` is listed + inputs (`readingTokens` and `tokens` equal it); `upperTokens` adds the spans.
`residentTokens` is the listed bucket alone and `residentOver` the tokens of it past the point: the refusal's measure.
Both overages add the job's harness load first (`harness_load`): what the harness loads before the brief, read from
the spend ledger's measured first turns by route and kind, with a floor across routes where the route has too few rows
and no number where the kind has none (the fit line then says `harness load unmeasured`).
The line prints the heaviest job's lower share and the point it used, and the count of backticked path-shaped names
that are no file (a vault path spelled through an alias such as `V/...`), counted 0. A job is over its point when
`lowerTokens` is; when only `upperTokens` is, the fit line says `ceiling over`. A pin the registry does not resolve
is not marked. `fit_lines(size)` is the fact per job, with both numbers and the three largest counted files,
printed by `sidecar_fanout.py` before it launches.

`fact_lines(spec)` adds, after that line, a verdict per job: one line for a job pinned above a cheaper claimant of its
tier (executor included), with the claimants' cost, `±` cell and the job's reading against the point each one would
compact at for that job and its long-context price point; a `not compared` line for a job it cannot compare, with the reason; and one closing
`pin is the cheapest claimant` line for the compared jobs with nothing cheaper. `format_line` names each job whose window
fit cannot be judged under `not sized`. These are facts read before a pin is chosen; no check denies on them.

A path a job's brief names, and the job's `workdir`, are also tested against the `permissions.deny` rules of the
project's `.claude/settings.json`, its `settings.local.json` and the user settings (under `CLAUDE_CONFIG_DIR`, else
`~/.claude`). A hit prints in the job's fit line as `denied: <path> (Read, rule "Read(.claude/worktrees/**)")`; nothing
prints when none hits. A settings file that exists and cannot be read or parsed is named in the line, never read as no rules.
Grammar (code.claude.com/docs/en/permissions, read 2026-11-01): "Read and Edit rules both use gitignore pattern syntax";
`//path` is absolute, `~/path` is from home, `/path` is "relative to the settings source" (the primary working directory for
project and local settings, `~/.claude` for user settings), `path` or `./path` is "relative to current directory"; "Write(path),
NotebookEdit(path), and Glob(path) rules never match", so only Read and Edit rules are tested; a deny rule with "a single
directory segment, such as src/**" matches "a directory named secrets at any depth"; "paths are normalized to POSIX form
before matching" (`/c/Users/...`). Every path a brief names is tested, whether or not it exists on disk. A job's route is
what `sidecar_fanout.py` would launch: a job with a `promptFile` or a `workdir` is a sidecar job (a fan-out jobs file), a
job with `promptPath` and neither is a Workflow job (a `dispatch.js` args file); a synthetic job with no brief file states
its route as a bool `sidecar`. A Workflow job runs from the session's
project root, so a relative rule anchors there; a sidecar job runs from its `workdir`, so it anchors there (the project
root when it gives none). A hit names its anchor: `against project root` or `against workdir`. Facts only.

`dispatch_size(jobs)` takes the jobs list or the whole jobs file / Workflow args object, is pure, and raises
only on a spec that holds no job list. `line(spec, root)` is its one-line form, None when the spec holds no
job or cannot be sized. `/delegate` runs it on the jobs file before launch. The tool itself blocks nothing; the
fan-out refuses a resident seat whose certain reading is past its window (`over_window_lines`, the `residentOver` that
`lens_briefs.seat_overage` refuses a review seat on). Certain reading is the brief's text, the listed bucket (a brief
file, `contextFiles`, `mustRead`, the shared context) and nothing a brief only names: naming a file points at it, and the
brief decides what is read, so named files stay a fact on `fit_lines`. `preflight_lines(spec)` prints every unmet launch precondition
as a fact: each file the launcher opens (a job's brief, schema or context file, the shared `contextPath`) that does not
resolve under the launching checkout, each job the fan-out would refuse by `kind` (in the fan-out's own text) or by a `pick`/`spec` outside its enum, each resident seat whose certain reading (not its named files) is past its window, each pinned tier its ladder credit does not cover (none loaded, or the ladder file changed since), and each governing
skill the briefs need that is not in context. Each names its load step and never the ladder itself; a check that
cannot run prints `preflight: not checked`, and one `preflight: clean` line is the launch's go. The CLI exits 1
when any `preflight: unmet:` line printed and 0 otherwise (2 is a usage or unreadable-spec error), so a caller
that chains the fan-out behind it (`dispatch_size.py <file> && sidecar_fanout.py <file> --detach`) stops before a
call the fan-out would refuse. `/delegate` runs the two as separate calls and reads the lines, so there the exit
code refuses nothing on its own; a `preflight: not checked` line is no unmet precondition and refuses nothing.

`attribution_lines(spec)` prints after the preflight, as `advisory:` lines that never refuse and never change the go: one per
job whose brief holds a sentence that names a decision as the owners' ("the owners' ... rule/pick/choice, "owners' call/lock", "owners
picked/chose/decided/locked", "your rule") with no owner source id in that same sentence (a U-id, a thread or
message id, a `[date kind source]` ledger entry, a session id, a full date, a cited `.md` or `.jsonl` record). An earlier agent's decision reaches a job as a
claim (`orchestration` §4); this names the sentence that dresses one as the owners'.
"""
from __future__ import annotations

import calendar
import copy
import json
import math
import os
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import model_registry
except Exception:  # no registry reader: a job's window fit is simply not judged
    model_registry = None
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
try:
    import spend_ledger
except Exception:  # no ledger reader: a job's harness load is simply not measured
    spend_ledger = None
try:
    import tool_profiles
except Exception:  # no kind table: a kind's load is read across every disclosure tier
    tool_profiles = None
try:
    import _dispatch_checks
except Exception:  # no claimant facts: the fact lines are simply not printed
    _dispatch_checks = None
try:
    import dispatch_result
except Exception:  # no task-block reader: every named file counts whole
    dispatch_result = None
try:
    import model_ladder_gate
except Exception:  # no context reader: the `±` cell always prints in full
    model_ladder_gate = None


def _project_root() -> Path:
    """The default root of a check that reads the project: `CLAUDE_PROJECT_DIR`, else the harness root the cwd lies
    in. Imported at call time, as `layer_closure` does, so a checkout without `hooks/` can still import this module."""
    from _checkout_root import harness_root
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or harness_root())


KB = 1024
CHARS_PER_TOKEN = 2.5
# platform.claude.com/docs/en/build-with-claude/vision, read 2026-10-26: "Max visual tokens" 4,784 for "Claude 4.7
# and later models"; a larger image is downscaled, so a file's bytes never measure what reading it costs.
IMAGE_TOKENS = 4784
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
SHARED_KEYS = ("contextPath", "contextPrefixPath")
UNREADABLE_SHOWN = 3
LARGEST_SHOWN = 3
MAX_SCAN_BYTES = 8 * KB * KB
BACKTICKED = re.compile(r"`([^`\n]+)`")
LINE_SUFFIX = re.compile(r"(?::\d+(?:[-–]\d+)?)+$")
PATH_LIKE = re.compile(r"^[^\s<>{}*$|\\]*/[^\s<>{}*$|\\]*$")
PATH_SHAPED = re.compile(r"^[^\s<>{}*$|\\]*/[^\s<>{}*$|\\]*\.[A-Za-z0-9]{1,5}$")


def _jobs_of(spec) -> list:
    if isinstance(spec, list):
        return [job for job in spec if isinstance(job, dict)]
    if not isinstance(spec, dict):
        raise ValueError("a dispatch spec is a jobs list or an args object")
    jobs = []
    for key in ("jobs", "agents", "lenses"):
        value = spec.get(key)
        if isinstance(value, list):
            jobs += [job for job in value if isinstance(job, dict)]
    for chain in spec.get("chains") if isinstance(spec.get("chains"), list) else []:
        if isinstance(chain, dict) and isinstance(chain.get("jobs"), list):
            jobs += [job for job in chain["jobs"] if isinstance(job, dict)]
    return jobs


def _paths_of(job: dict, keys=("contextFiles", "mustRead")) -> list:
    paths = [job.get(key) for key in ("promptPath", "promptFile")]
    for key in keys:
        for entry in job.get(key) if isinstance(job.get(key), list) else []:
            paths.append(entry.get("path") if isinstance(entry, dict) else entry)
    return [p for p in paths if isinstance(p, str) and p.strip()]


def _size(path: str, root: Path):
    candidate = Path(path)
    target = candidate if candidate.is_absolute() else root / candidate
    try:
        size = target.stat().st_size
        if size > MAX_SCAN_BYTES:
            return size, size
        data = target.read_bytes()
        if candidate.suffix.lower() in IMAGE_SUFFIXES:
            return len(data), math.ceil(IMAGE_TOKENS * CHARS_PER_TOKEN)
        return len(data), len(data.decode("utf-8", errors="replace"))
    except OSError:
        return None


def _named_in(text: str, root: Path, missing=None, cites=None, spans=None) -> dict:
    """{normalized key: absolute path} of every existing file a backticked span of `text` names. A path-shaped span
    (a `/` and a file extension, no URL) that is no file is added to the `missing` set when one is passed. `cites`,
    when passed, gets `key: [cited bare, cited with a line suffix]`. `spans`, when passed, gets every backticked span
    that holds a `/` and no URL, extension or not, existing or not: the paths the deny check tests."""
    found = {}
    for span in BACKTICKED.findall(text):
        raw = span.strip()
        candidate = LINE_SUFFIX.sub("", raw)
        if spans is not None and candidate and "://" not in candidate and PATH_LIKE.match(candidate):
            spans.add(candidate)
        try:
            path = os.path.abspath(root / candidate)
            if candidate and os.path.isfile(path):
                key = os.path.normcase(path)
                found[key] = path
                if cites is not None:
                    cites.setdefault(key, [False, False])[candidate != raw] = True
            elif missing is not None and "://" not in candidate and PATH_SHAPED.match(candidate):
                missing.add(candidate)
        except (OSError, ValueError):
            continue
    return found


def _scan(path: str, root: Path, cache: dict) -> tuple:
    """(named files, unresolved path-shaped names, citations, path-like spans) of the text file at `path`, read once per `cache`."""
    key = os.path.normcase(os.path.abspath(root / path))
    if key not in cache:
        try:
            target = os.path.abspath(root / path)
            if os.stat(target).st_size > MAX_SCAN_BYTES:
                cache[key] = ({}, set(), {}, set())
            else:
                missing, cites, spans = set(), {}, set()
                with open(target, encoding="utf-8", errors="replace") as fh:
                    cache[key] = (_named_in(fh.read(), root, missing, cites, spans), missing, cites, spans)
        except (OSError, ValueError):
            cache[key] = ({}, set(), {}, set())
    return cache[key]


def _write_set(job: dict, root: Path) -> list:
    """The `writeSet` of the `task` block in the job's brief (inline prompt, `promptPath` or `promptFile`); [] when the
    brief holds none, the block is malformed, or `dispatch_result` did not import."""
    if dispatch_result is None:
        return []
    texts = [job["prompt"]] if isinstance(job.get("prompt"), str) else []
    for key in ("promptPath", "promptFile"):
        if isinstance(job.get(key), str):
            try:
                texts.append((root / job[key]).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    for text in texts:
        try:
            block = dispatch_result.task_block(text)
        except ValueError:
            continue
        if block:
            return block.get("writeSet", [])
    return []


def _in_write_set(path: str, root: Path, write_set: list) -> bool:
    try:
        relative = os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return False
    return (dispatch_result is not None and not relative.startswith("..")
            and dispatch_result._inside(relative, write_set))


RULE = re.compile(r"^(Read|Edit)\((.*)\)$")


def _posix(path) -> str:
    text = os.path.abspath(str(path)).replace("\\", "/")
    if len(text) > 1 and text[1] == ":":
        text = "/" + text[0] + text[2:]
    return text.lower() if os.name == "nt" else text


def _glob_re(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("/.*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)


def _config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _deny_rules(root: Path) -> tuple:
    """([(source, tool, rule text, spec)], [settings file named with its failure]): the Read and Edit deny rules of the
    project and user settings. A missing file holds no rules; one that exists and fails to read or parse is an error."""
    rules, errors = [], []
    for source, path in (("project", root / ".claude" / "settings.json"),
                         ("project", root / ".claude" / "settings.local.json"),
                         ("user", _config_dir() / "settings.json")):
        name = path.name if source == "project" else "user " + path.name
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as err:
            errors.append("%s (%s)" % (name, type(err).__name__))
            continue
        try:
            deny = json.loads(raw).get("permissions", {}).get("deny", [])
            if not isinstance(deny, list):
                raise ValueError("permissions.deny is not a list")
        except (ValueError, AttributeError) as err:
            errors.append("%s (unparseable: %s)" % (name, err))
            continue
        for text in deny:
            found = RULE.match(text.strip()) if isinstance(text, str) else None
            if found:
                rules.append((source, found.group(1), text.strip(), found.group(2).strip()))
    return rules, errors


def _rule_hits(rule: tuple, target: str, cwd: Path, project: Path) -> bool:
    """Whether `rule` matches `target` (a `_posix` path). A bare or `./` rule anchors at `cwd`, the directory the job's
    process runs from; a `/` rule anchors at the settings source (the project root, or `~/.claude` for user settings)."""
    source, _tool, _text, spec = rule
    anywhere = False
    if spec.startswith("//"):
        anchor, pattern = "/", spec[2:]
    elif spec.startswith("~/"):
        anchor, pattern = _posix(Path.home()), spec[2:]
    elif spec.startswith("/"):
        anchor, pattern = _posix(_config_dir() if source == "user" else project), spec[1:]
    else:
        anchor, pattern = _posix(cwd), spec[2:] if spec.startswith("./") else spec
        segments = pattern.strip("/").split("/")
        anywhere = len(segments) == 1 or (len(segments) == 2 and segments[1] == "**" and "*" not in segments[0])
    pattern = pattern.rstrip("/").lower() if os.name == "nt" else pattern.rstrip("/")
    regex = re.compile(("(?:.*/)?" if anywhere else "") + _glob_re(pattern))
    base = anchor.rstrip("/")
    if target != base and not target.startswith(base + "/"):
        return False
    parts = target[len(base):].strip("/").split("/")
    return parts != [""] and any(regex.fullmatch("/".join(parts[:n])) for n in range(1, len(parts) + 1))


def _is_sidecar(job: dict) -> bool:
    """`sidecar_fanout.py` launches a job that names its brief `promptFile` or gives a `workdir`; a `dispatch.js` job
    names `promptPath` and has no `workdir`, and runs in the session. A reading with no job row states `sidecar` itself
    (a bool); any other value falls through to the job's shape."""
    if isinstance(job.get("sidecar"), bool):
        return job["sidecar"]
    return isinstance(job.get("promptFile"), str) or (isinstance(job.get("workdir"), str) and bool(job["workdir"].strip()))


def _denied(job: dict, root: Path, paths: list, rules: list) -> list:
    """[{path, tool, rule, note}] for each of `paths` (read) and the job's `workdir` (read and edited) that a deny rule
    hits; one entry per target, the first rule that hits it. A Workflow job anchors relative rules at the project root,
    a sidecar job at its `workdir` (the project root when it gives none); `note` names that anchor."""
    workdir = job.get("workdir") if isinstance(job.get("workdir"), str) and job["workdir"].strip() else None
    work = Path(os.path.abspath(root / workdir)) if workdir else None
    project = Path(os.path.abspath(root))
    cwd = work if _is_sidecar(job) and work else project
    note = " against workdir" if cwd is work and work else " against project root"
    carves = [(r[0], r[1], r[3][1:]) for r in rules if r[3].startswith("!")]
    targets = [(p, False) for p in paths] + ([(work, True)] if work else [])
    out = []
    for path, is_workdir in targets:
        full = os.path.abspath(root / path)
        target = _posix(full)
        for rule in rules:
            if rule[3].startswith("!") or (rule[1] == "Edit" and not is_workdir):
                continue
            if not _rule_hits(rule, target, cwd, project) or any(
                    _rule_hits((c[0], c[1], "", c[2]), target, cwd, project) for c in carves if c[:2] == rule[:2]):
                continue
            out.append({"path": full.replace("\\", "/"), "workdir": is_workdir, "tool": rule[1], "rule": rule[2],
                        "note": note})
            break
    return out


def _denied_text(denied: list) -> str:
    shown = ["%s (%s%s, rule \"%s\")%s" % (d["path"], "workdir; " if d["workdir"] else "", d["tool"], d["rule"], d["note"])
             for d in denied[:UNREADABLE_SHOWN]]
    more = len(denied) - UNREADABLE_SHOWN
    return "denied: " + "; denied: ".join(shown) + (" +%d more" % more if more > 0 else "")


def _tokens_of(characters) -> int:
    return math.ceil((characters or 0) / CHARS_PER_TOKEN)


def window_fit(model, total_characters: int, data=None, job=None) -> dict:
    """`fit_tokens` of the reading `total_characters` at CHARS_PER_TOKEN."""
    return fit_tokens(model, math.ceil(total_characters / CHARS_PER_TOKEN), data, job)


# The harness loads text before a job's brief (rails, the CLAUDE.md chain, tool schemas): 17-32k tokens on the first turn,
# by route and kind. The spend ledger's rows carry each job's measured first turn (`turn1ContextTokens`, which also holds
# its brief), so the load is read from them and never authored here. A (route, kind) group stands on its newest
# HARNESS_LOAD_ROWS rows within HARNESS_LOAD_DAYS, once it has HARNESS_LOAD_MIN_ROWS of them. Only rows loaded at the
# kind's current disclosure tier (`disclosureTier`, per `guards/tool_profiles.json`) count: a tier change moves the
# load, and rows from the old tier would understate it until newer rows replaced them.
HARNESS_LOAD_DAYS = 14
HARNESS_LOAD_ROWS = 40
HARNESS_LOAD_MIN_ROWS = 5
_LOAD_NEEDLE = '"turn1ContextTokens": '
_load_cache: dict = {}


def _route_of(transport):
    """The route a ledger row or a pin loads on: a plan variant (`anthropic-secondary`) loads as the transport it is a plan of."""
    try:
        meta = model_registry.transport_meta(transport) if model_registry and transport else None
    except Exception:
        meta = None
    return (meta or {}).get("planOf") or transport


def _load_groups(path, since):
    """`{(route, kind, tier): [(epoch, tokens)]}` of the ledger rows stamped at or after `since` that carry a first-turn reading
    and a kind. Cached per ledger state: the fit asks for it several times a job."""
    state = []
    for file in spend_ledger.paths(path, since):
        try:
            info = os.stat(file)
            state.append((file, info.st_size, info.st_mtime_ns))
        except OSError:
            pass
    key = (str(path), int(since // 60), tuple(state))
    if key not in _load_cache:
        groups: dict = {}
        for line in spend_ledger.iter_lines(path, since, _LOAD_NEEDLE):
            try:
                row = json.loads(line)
                tokens = row.get("turn1ContextTokens")
                kind = (row.get("toolProfile") or {}).get("kind")
                stamp = calendar.timegm(time.strptime(row["timestamp"], "%Y-%m-%dT%H:%M:%SZ"))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if type(tokens) is int and tokens > 0 and isinstance(kind, str) and kind and stamp >= since:
                tier = row.get("disclosureTier")
                groups.setdefault((_route_of(row.get("transport")), kind.lower(), tier if isinstance(tier, str) else None),
                                  []).append((stamp, tokens))
        _load_cache.clear()  # one ledger state at a time
        _load_cache[key] = groups
    return _load_cache[key]


def _kind_tier(kind):
    """The disclosure tier the kind's row sets now, or None when the row sets none (`arm` takes the caller's `-D`) or
    the table cannot be read: its load is then read across every tier."""
    try:
        return (tool_profiles.load_table()["kinds"].get(kind) or {}).get("disclosure") if tool_profiles else None
    except Exception:
        return None


def _kind_groups(groups, kind):
    """`{route: [(epoch, tokens)]}` of the groups of `kind` at its current disclosure tier."""
    tier = _kind_tier(kind)
    merged: dict = {}
    for (route, group_kind, group_tier), rows in groups.items():
        if group_kind == kind and (tier is None or group_tier == tier):
            merged.setdefault(route, []).extend(rows)
    return merged


def _group_median(rows):
    newest = sorted(rows, reverse=True)[:HARNESS_LOAD_ROWS]
    return int(round(statistics.median(tokens for _stamp, tokens in newest))), len(newest)


def harness_load(transport, kind, sidecar=True, now=None) -> dict:
    """`{tokens, source, n}`: the first-turn tokens the harness loads before the brief of a `kind` job on `transport`,
    read from the spend ledger, `tokens` None when it cannot be read. `sidecar` is False for a Workflow job, which runs
    as a native seat the ledger holds no rows for.
    A sidecar job takes the median of its own (route, kind) group, at the kind's current disclosure tier, when that has
    HARNESS_LOAD_MIN_ROWS rows. A route
    or kind short of rows takes the lightest median any route has for that kind, labelled a floor: no measured route
    loads less, so a refusal on it holds. No row of the kind anywhere, an unnamed kind, or no ledger leaves it
    unmeasured, and the fit then counts the reading alone and says so. The first turn holds the brief, so the figure
    runs high by the typical brief (a median 1.5k tokens for an author, 4.9k for a reviewer)."""
    none = {"tokens": None, "source": None, "n": 0}
    if spend_ledger is None or not isinstance(kind, str) or not kind.strip():
        return none
    kind = kind.strip().lower()
    since = (time.time() if now is None else now) - HARNESS_LOAD_DAYS * 86400
    try:
        groups = _load_groups(spend_ledger.default_path(), since)
    except OSError:
        return none
    route = _route_of(transport)
    routes = _kind_groups(groups, kind)
    if sidecar and len(routes.get(route, [])) >= HARNESS_LOAD_MIN_ROWS:
        tokens, n = _group_median(routes[route])
        return {"tokens": tokens, "source": "ledger %s/%s median of %d newest" % (route, kind, n), "n": n}
    floors = [(_group_median(rows), name) for name, rows in routes.items() if len(rows) >= HARNESS_LOAD_MIN_ROWS]
    if not floors:
        return none
    (tokens, n), lightest = min(floors, key=lambda item: item[0][0])
    return {"tokens": tokens, "source": "ledger floor: lightest route for %s (%s) median of %d newest" % (kind, lightest, n),
            "n": n}


def fit_tokens(model, tokens: int, data=None, job=None) -> dict:
    """`{tokens, load, loadSource, usable, source, over, error}` for a reading of `tokens` on `model`: `usable` the
    `model_registry.compaction_point` of the pin for `job`, `source` which, `load` the harness load `harness_load`
    reads for the pin's route and the job's kind (0 with `loadSource` None when unmeasured), `over` the tokens past the
    point once the load is added to the reading (0 when it fits or cannot be judged), `error` why the pin could not be
    sized, else None. No `model` is not an error."""
    fit = {"tokens": tokens, "load": 0, "loadSource": None, "usable": None, "source": None, "over": 0, "error": None}
    if not model:
        return fit
    try:
        entry = model_registry.resolve(model, data)
    except Exception:
        fit["error"] = "does not resolve in the registry"
        return fit
    try:
        fit["usable"], fit["source"] = model_registry.compaction_point(entry, job)
    except Exception as err:
        fit["error"] = "has no resolvable compaction window (%s)" % err
        return fit
    if fit["usable"] is None:
        fit["error"] = "declares no context window in the registry, so its seat cannot be sized"
    else:
        known = harness_load(entry.get("transport"), (job or {}).get("kind"), _is_sidecar(job or {}))
        fit["load"], fit["loadSource"] = known["tokens"] or 0, known["source"]
        fit["over"] = max(0, fit["tokens"] + fit["load"] - fit["usable"])
    return fit


def _effort_that_runs(alias, explicit, job, data=None):
    """The effort the launch runs `alias` at: the same `pin_effort` decision the fan-out makes before placement.

    A `spec` that is not one of its enum's strings names no reading here; `_pin_basis_unmet` refuses it first."""
    if model_registry is None:
        return explicit
    reading = job.get("spec") if isinstance(job.get("spec"), str) else None
    try:
        effort, _status = model_registry.pin_effort(alias, job.get("kind"), reading, explicit,
                                                    job.get("pick") == "owner", False, data)
    except model_registry.UnknownModel:
        return explicit
    return effort


def _pin_of(job, data=None):
    """(model, effort) a job's window is judged on: its pin, else (a fan-out job listing `rows`) the listed row with
    the tightest window, since a reading that fits that row fits every row the job may run on. The effort is the one
    the launch runs: the computed rung when the job names none, else the explicit rung as `pin_effort` decides."""
    pin = job.get("model") or job.get("alias")
    rows = job.get("rows")
    if pin or not isinstance(rows, dict) or not rows:
        return pin, _effort_that_runs(pin, job.get("effort"), job, data) if pin else job.get("effort")
    usable = {alias: fit_tokens(alias, 0, data, job)["usable"] for alias in rows}
    known = {alias: window for alias, window in usable.items() if window}
    alias = min(known, key=known.get) if known else next(iter(rows))
    return alias, _effort_that_runs(alias, rows[alias], job, data)


def dispatch_size(jobs, root=None, data=None) -> dict:
    """`{jobs, perJob: [{label, model, effort, kb, namedKb, tokens, usable, pointSource, over, residentTokens,
    residentOver, fitError, unresolved,
    lowerTokens, upperTokens, ceilingOver, searchSources, largest: [{path, tokens}]}],
    duplicated: [{path, kb, readBy}], duplicatedKb, totalKb, unreadable, named: [{path, kb, namedBy}], namedKb,
    unresolved: [name], settingsErrors: [name]}` for one dispatch; a job's `denied` is `[{path, workdir, tool, rule, note}]`; a job's `tokens` and `readingTokens` are its `lowerTokens` and `upperTokens`
    adds its named spans (see the module docstring). `root` resolves relative paths (default: the working directory); `data` is the registry for the window fit (default: the live one)."""
    root = Path(root) if root else Path.cwd()
    shared = [spec.get(key) for spec in [jobs] if isinstance(spec, dict) for key in SHARED_KEYS
              if isinstance(spec.get(key), str)]
    rows = _jobs_of(jobs)
    sizes, characters, names, readers, unreadable, per_job = {}, {}, {}, {}, [], []
    scanned, named_by, named_paths, unresolved = {}, {}, {}, set()
    deny_rules, settings_errors = _deny_rules(root)
    for index, job in enumerate(rows):
        paths = {os.path.normcase(a): a for a in (os.path.abspath(root / p) for p in _paths_of(job) + shared)}
        total = len(job["prompt"].encode("utf-8")) if isinstance(job.get("prompt"), str) else 0
        total_characters = len(job["prompt"]) if isinstance(job.get("prompt"), str) else 0
        sources = _paths_of(job, keys=("contextFiles",)) + shared
        missing, cites, pathlike = set(), {}, set()
        named = _named_in(job["prompt"], root, missing, cites, pathlike) if isinstance(job.get("prompt"), str) else {}
        for source in sources:
            found, absent, found_cites, found_spans = _scan(source, root, scanned)
            pathlike |= found_spans
            named.update(found)
            missing |= absent
            for key, (bare, suffixed) in found_cites.items():
                mark = cites.setdefault(key, [False, False])
                mark[0], mark[1] = mark[0] or bare, mark[1] or suffixed
        unresolved |= missing
        named = {key: path for key, path in named.items() if key not in paths}
        for key, path in named.items():
            named_by.setdefault(key, []).append(index)
            named_paths[key] = path
        for key, path in {**paths, **named}.items():
            if key not in sizes:
                measured = _size(path, root)
                sizes[key], characters[key] = measured if measured is not None else (None, None)
                names[key] = path
                if measured is None:
                    unreadable.append(path)
        named_kb = round(sum(sizes[key] or 0 for key in named) / KB)
        named_characters = sum(characters[key] or 0 for key in named)
        for key in paths:
            total += sizes[key] or 0
            total_characters += characters[key] or 0
            readers.setdefault(key, []).append(index)
        model, effort = _pin_of(job, data)
        point = fit_tokens(model, 0, data, job)["usable"]
        write_set = _write_set(job, root)
        listed_search = {os.path.normcase(os.path.abspath(root / p)) for p in job.get("searchSources") or []
                         if isinstance(p, str)}
        inputs, spans, searched = [], [], []
        for key, path in named.items():
            if key in listed_search or (point and _tokens_of(characters[key]) > point):
                searched.append(path)
            elif _in_write_set(path, root, write_set) or not cites.get(key, (True, False))[0]:
                spans.append(key)
            else:
                inputs.append(key)
        lower_characters = total_characters + sum(characters[key] or 0 for key in inputs)
        upper_characters = lower_characters + sum(characters[key] or 0 for key in spans)
        counted = sorted(({"path": names[key], "tokens": _tokens_of(characters[key])}
                          for key in [*paths, *inputs, *spans] if characters[key]),
                         key=lambda item: -item["tokens"])
        fit = window_fit(model, lower_characters, data, job)
        resident = window_fit(model, total_characters, data, job)
        upper = _tokens_of(upper_characters)
        per_job.append({"label": job.get("label") or job.get("key") or "job%d" % (index + 1),
                        "model": model, "effort": effort, "kb": round(total / KB),
                        "namedKb": named_kb, "bytes": total, "characters": total_characters,
                        "namedCharacters": named_characters, "tokens": fit["tokens"], "usable": fit["usable"],
                        "pointSource": fit["source"], "over": fit["over"], "fitError": fit["error"],
                        "load": fit["load"], "loadSource": fit["loadSource"],
                        "residentTokens": resident["tokens"], "residentOver": resident["over"],
                        "kind": job.get("kind"), "window": job.get("window"),
                        "unresolved": len(missing), "lowerTokens": fit["tokens"], "upperTokens": upper,
                        "ceilingOver": bool(fit["usable"]) and not fit["over"] and upper + fit["load"] > fit["usable"],
                        "searchSources": searched, "largest": counted[:LARGEST_SHOWN],
                        "readingTokens": fit["tokens"],
                        "denied": _denied(job, root, [*paths.values(), *named.values(), *sorted(pathlike)], deny_rules)})
    duplicated = [{"path": names[key], "kb": round((sizes[key] or 0) / KB), "readBy": len(who)}
                  for key, who in readers.items() if len(who) > 1 and sizes[key]]
    named = [{"path": named_paths[key], "kb": round((sizes[key] or 0) / KB), "namedBy": len(who)}
             for key, who in named_by.items()]
    return {"jobs": len(rows), "perJob": per_job, "duplicated": duplicated,
            "duplicatedKb": sum(d["kb"] for d in duplicated), "totalKb": sum(j["kb"] for j in per_job),
            "unreadable": unreadable, "named": named, "namedKb": sum(n["kb"] for n in named),
            "unresolved": sorted(unresolved), "settingsErrors": settings_errors}


def format_line(size: dict) -> str:
    """The one-line summary of a `dispatch_size` result."""
    jobs = size["jobs"]
    pins = {}
    for job in size["perJob"]:
        pin = "%s·%s" % (job["model"] or "?", job["effort"] or "?")
        pins[pin] = pins.get(pin, 0) + 1
    shown = ", ".join(pin + (" ×%d" % count if jobs > 1 else "") for pin, count in pins.items())
    line = "dispatch size: %d job%s (%s); reading %s KB" % (
        jobs, "" if jobs == 1 else "s", shown, "/".join(str(job["kb"]) for job in size["perJob"]))
    by_multiplier = {}
    for item in size["duplicated"]:
        by_multiplier[item["readBy"]] = by_multiplier.get(item["readBy"], 0) + item["kb"]
    for times, kb in sorted(by_multiplier.items(), reverse=True):
        line += "; %d KB read by %s%d (%d KB total)" % (kb, "all " if times == jobs else "", times, kb * times)
    if size["named"]:
        groups = {}
        for item in size["named"]:
            if item["namedBy"] > 1:
                groups[item["namedBy"]] = groups.get(item["namedBy"], 0) + item["kb"]
        shared_text = "; ".join("read by %s%d: %d KB" % ("all " if times == jobs else "", times, kb * times)
                                for times, kb in sorted(groups.items(), reverse=True))
        line += "; names %d KB more%s" % (size["namedKb"], " (%s)" % shared_text if shared_text else "")
    sized = [job for job in size["perJob"] if job["usable"]]
    if sized:
        heaviest = max(sized, key=lambda job: (job["tokens"] + job["load"]) / job["usable"])
        percent = round(100 * (heaviest["tokens"] + heaviest["load"]) / heaviest["usable"])
        line += "; heaviest reading %s of its compaction point, %d tokens%s" % (
            "%d%%" % percent if percent else "<1%", heaviest["usable"], " (%s)" % heaviest["label"] if jobs > 1 else "")
    unsized = {}
    for job in size["perJob"]:
        if job.get("fitError"):
            unsized.setdefault(job["fitError"], []).append(job["label"])
    for reason, labels in unsized.items():
        line += "; not sized: %s (%s)" % (", ".join(labels), reason)
    over = [job for job in size["perJob"] if job["over"]]
    if over:
        line += "; over its usable window: " + ", ".join(
            "%s (%d tokens > %d)" % (job["label"], job["tokens"] + job["load"], job["usable"])
            for job in over[:UNREADABLE_SHOWN]) + (
            " +%d more" % (len(over) - UNREADABLE_SHOWN) if len(over) > UNREADABLE_SHOWN else "")
    if size.get("unresolved"):
        line += "; %d named path%s not resolved, counted 0: %s" % (
            len(size["unresolved"]), "" if len(size["unresolved"]) == 1 else "s",
            ", ".join(size["unresolved"][:UNREADABLE_SHOWN]) + (
                " +%d more" % (len(size["unresolved"]) - UNREADABLE_SHOWN) if len(size["unresolved"]) > UNREADABLE_SHOWN else ""))
    if size["unreadable"]:
        names = [os.path.basename(p) for p in size["unreadable"]]
        more = len(names) - UNREADABLE_SHOWN
        line += "; unreadable, counted 0: " + ", ".join(names[:UNREADABLE_SHOWN]) + (" +%d more" % more if more > 0 else "")
    if size.get("settingsErrors"):
        line += "; settings unreadable, deny rules not checked: " + ", ".join(size["settingsErrors"])
    return line


def _display_name(path: str) -> str:
    try:
        relative = os.path.relpath(path).replace("\\", "/")
    except ValueError:
        return os.path.basename(path)
    return path if relative.startswith("..") else relative


def fit_lines(size: dict) -> list:
    """One fit fact per pinned job of a `dispatch_size` result: its lower reading (brief, listed files and named
    inputs) and its upper (every named file read whole) as a share of the compaction point it was measured against,
    the point's source, the three largest counted files, the search sources, and the count of path-shaped names it
    could not resolve. A job is over its point when the lower number is over, `ceiling over` when only the upper is.
    Facts only; `sidecar_fanout.py` prints these before it launches."""
    out = []
    for job in size["perJob"]:
        if not job["model"]:
            if job.get("denied"):
                out.append("fit: `%s` %s" % (job["label"], _denied_text(job["denied"])))
            continue
        who = "`%s` (%s)" % (job["label"], job["model"])
        denied = ["; " + _denied_text(job["denied"])] if job.get("denied") else []
        if job["fitError"]:
            out.append("fit: %s not sized: %s" % (who, job["fitError"]) + "".join(denied))
            continue
        percent = round(100 * job["lowerTokens"] / job["usable"]) if job["usable"] else 0
        text = "fit: %s reading %d tokens (%d if every named file is read whole), %s of its compaction point, %d tokens (%s)" % (
            who, job["lowerTokens"], job["upperTokens"], "%d%%" % percent if percent else "<1%", job["usable"],
            job["pointSource"])
        if job["loadSource"]:
            text += "; plus harness load %d tokens (%s), %d%% of the point" % (
                job["load"], job["loadSource"], round(100 * (job["lowerTokens"] + job["load"]) / job["usable"]))
        else:
            text += "; harness load unmeasured, so the point is judged on the reading alone"
        if job["over"]:
            text += "; over its point by %d tokens" % job["over"]
        elif job["ceilingOver"]:
            text += "; ceiling over"
        if job["largest"]:
            text += "; largest: " + ", ".join("%s %dk" % (_display_name(item["path"]), max(1, round(item["tokens"] / 1000)))
                                             for item in job["largest"])
        if job["searchSources"]:
            text += "; %d search source%s, counted 0: %s" % (
                len(job["searchSources"]), "" if len(job["searchSources"]) == 1 else "s",
                ", ".join(_display_name(p) for p in job["searchSources"][:UNREADABLE_SHOWN]))
        if job["unresolved"]:
            text += "; %d named path%s not resolved, counted 0" % (job["unresolved"], "" if job["unresolved"] == 1 else "s")
        out.append(text + "".join(denied))
    return out


RESIDENT_KINDS = ("reviewer",)  # a seat that must keep one subject resident; any other kind compacts and carries on


def over_window_lines(size: dict) -> list:
    """One line per job the launch refuses for certain reading past the point it compacts at: a resident seat
    (`RESIDENT_KINDS`). Certain reading is the brief's text and the listed bucket; a file the
    brief only names is a pointer, never counted here. The measure is `perJob[].residentOver`, the number
    `lens_briefs.seat_overage` refuses a review seat on, so the fan-out's launch refusal and the panel's agree. Other
    over-window jobs, and every named file, are facts on `fit_lines`.
    A job whose pin cannot be sized is not named here (`fit_lines` says so)."""
    return ["`%s` (%s): reading %d tokens%s, past its usable window of %d tokens (%s); over by %d"
            % (job["label"], job["model"], job["residentTokens"],
               " plus %d harness load" % job["load"] if job["load"] else "", job["usable"], job["pointSource"],
               job["residentOver"])
            for job in size["perJob"] if job["model"] and job["usable"] and job["residentOver"] > 0
            and job.get("kind") in RESIDENT_KINDS]


def denied_lines(size: dict) -> list:
    """One `fit: `label` denied: ...` fact per job that a deny rule hits; [] when none does."""
    return ["fit: `%s` %s" % (job["label"], _denied_text(job["denied"])) for job in size["perJob"] if job.get("denied")]


def _kind_refusals(jobs: list) -> list:
    """Each job the fan-out would refuse by its `kind` or any other field-only refusal (`normalize_job`,
    `check_job_fields`), in the fan-out's own refusal text. The check runs the same predicates
    `sidecar_fanout.plan_job` runs, on a copy. Every job, a dispatch.js-shaped one (`promptPath`) included, is checked
    against the operations it declares (`sidecar_fanout.check_job_operations`); one that declares none is named
    not checked, since its kind was picked by hand, and that one line covers the wide-run check too (`wide_run_lines`)."""
    try:
        import sidecar_fanout
    except Exception as exc:
        return ["preflight: not checked: job kind (the fan-out reader did not import: %s)" % exc]
    refusals, undeclared = [], []
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            continue
        label = job.get("label") or "job%d" % (index + 1)
        probe = copy.deepcopy(job)
        try:
            probe = sidecar_fanout.normalize_job(probe)
            if isinstance(job.get("promptFile"), str):
                sidecar_fanout.check_job_kind(probe, label)
                sidecar_fanout.job_builtins(probe)
                sidecar_fanout.check_job_fields(probe, label)
            if not sidecar_fanout.check_job_operations(probe, label):
                undeclared.append(label)
        except Exception as exc:
            text = str(exc)
            refusals.append("preflight: unmet: " + (text if text.startswith("job ") else "job %s: %s" % (label, text)))
    if undeclared:
        refusals.append("preflight: not checked: each kind and wide run against its job's operations (%s): no `runs` "
                        "or `writes` declared (reference/sidecar_dispatch.md §Job kind)"
                        % ", ".join("`%s`" % label for label in undeclared))
    return refusals


def _pin_basis_unmet(jobs: list) -> list:
    """One unmet line per job whose `pick`/`spec` is not one of the strings `slice_pins.md` names: the fan-out
    refuses it at launch, and a non-string once reached the effort reading as an unhashable key."""
    try:
        import sidecar_fanout
    except Exception as exc:
        return ["preflight: not checked: pin basis (the fan-out reader did not import: %s)" % exc]
    out = []
    for index, job in enumerate(jobs):
        label = job.get("label") or "job%d" % (index + 1)
        for field, accepted in (("pick", sidecar_fanout.PIN_PICKS), ("spec", sidecar_fanout.PIN_SPECS)):
            value = job.get(field)
            if value is None or (isinstance(value, str) and value in accepted):
                continue
            shown = repr(value) if isinstance(value, str) else "a " + type(value).__name__
            out.append("preflight: unmet: job %s: `%s` is %s; it takes one of %s"
                       % (label, field, shown, "|".join(accepted)))
    return out


def _input_unmet(spec, jobs: list, root: Path) -> list:
    """One unmet line per file the launcher opens (a job's brief, schema, context files and the shared
    `contextPath`) that does not resolve under `root`: `sidecar_argv.unresolved_inputs` is the fan-out's own check."""
    try:
        import sidecar_argv
    except Exception as exc:
        return ["preflight: not checked: launcher input paths (sidecar_argv did not import: %s)" % exc]
    shared = spec.get("contextPath") if isinstance(spec, dict) else None
    return ["preflight: unmet: " + text for text in sidecar_argv.unresolved_inputs(jobs, shared, root)]


def _over_window_unmet(spec, root: Path) -> list:
    """One unmet line per resident seat the fan-out refuses for certain reading past its window (`over_window_lines`), so a clean
    preflight is never printed over a job the launch will refuse. A spec that cannot be sized is `not checked`."""
    try:
        lines = over_window_lines(dispatch_size(spec, root))
    except Exception as exc:
        return ["preflight: not checked: job reading against its window (%s)" % exc]
    return ["preflight: unmet: job %s; the launch refuses it (split its brief, context and must-read files across jobs)" % line
            for line in lines]


def _session_transcript(session_id: str):
    """The session's transcript path the dispatch gate reads, or None when it cannot be found."""
    try:
        import dispatch_table
        return dispatch_table._transcript(session_id)
    except Exception:
        return None


def _credit_lines(spec, root: Path, session_id: str, transcript_path) -> list:
    """One line per pinned tier the session's ladder credit does not cover, naming why (none loaded, or the ladder
    file changed since), and one when the orchestration skill is not in context. Each names the load step only; the
    ladder itself is not printed."""
    out = []
    jobs = _jobs_of(spec)
    tiers = {}
    for index, job in enumerate(jobs):
        kind = job.get("kind")
        try:
            tier = (_dispatch_checks.job_tier(kind, job.get("tier"))[0]
                    if _dispatch_checks is not None else job.get("tier"))
        except Exception:
            tier = None
        if tier:
            tiers.setdefault(tier, []).append(job.get("label") or "job%d" % (index + 1))
    credit = _ladder_credit(session_id, root)
    for tier in sorted(tiers) if credit is not None else ():
        if not credit.covers(tier):
            cause = (model_ladder_gate.STALE_CAUSE if credit.status == model_ladder_gate.STALE
                     else "this context holds no ladder slice of it")
            out.append("preflight: unmet: tier `%s` (%s): %s: %s" % (
                tier, ", ".join(tiers[tier]), cause, model_ladder_gate.SLICE_STEP.format(which=tier, tiers=tier)))
    if model_ladder_gate is None:
        out.append("preflight: not checked: skill credit (the gate reader did not import)")
        return out
    try:
        credited = model_ladder_gate.skill_in_context(
            session_id, "orchestration", transcript_path=transcript_path, root=str(root))
    except Exception:
        credited = None
    if credited is False:
        out.append("preflight: unmet: skill `orchestration` is not in this context: %s" % model_ladder_gate.skill_step(
            "orchestration", {"cwd": str(root)}, "orchestration §0"))
    return out


def codify_prompt_lines(spec) -> list:
    """Each job whose prompt is a `codify_*/prompt*.md` that differs from `codify_prompt.py`'s render."""
    try:
        jobs = _jobs_of(spec)
        import codify_prompt
    except Exception:
        return []
    out = []
    for job in jobs:
        for key in ("promptFile", "promptPath"):
            path = job.get(key)
            if not isinstance(path, str):
                continue
            norm = _posix(path)
            if not re.search(r"/codify_[^/]+/prompt[^/]*\.md$", "/" + norm.lstrip("/")):
                continue
            try:
                bad = codify_prompt.differs(path)
            except OSError:
                continue
            if bad:
                out.append("preflight: unmet: job %s: %s %s (a codify derivation prompt is written only by tools/codify_prompt.py); "
                           "a derivation that read it is void and relaunches" % (
                               job.get("label") or "?", norm, bad[0]))
    return out


def wide_run_lines(spec, root: Path) -> list:
    """One `preflight: unmet:` line per job whose declared `runs` (or brief `task` checks) hold a wide test run, else [].

    Every dispatch route refuses such a launch, so the preflight shows it before the call
    (`instruction_quality` §3); `_dispatch_checks.wide_run_refusal` owns the match, and a `gate` job passes. A job
    declaring no `runs` or `writes` is named once by the kind check's `not checked` line (`_kind_refusals`)."""
    if _dispatch_checks is None:
        return ["preflight: not checked: wide runs (the dispatch check did not import)"]
    try:
        jobs = _jobs_of(spec)
    except ValueError:
        return []
    out = []
    for job in jobs:
        runs = _dispatch_checks.declared_runs(job)
        for text in _brief_texts(job, root) or [None]:
            why = _dispatch_checks.wide_run_refusal(job.get("kind"), runs, text, root)
            if why:
                out.append("preflight: unmet: job %s: %s" % (job.get("label") or "?", why))
                break
    return out


# The bound on the project's `launch_refusal` command. It reads each job's brief once; the slowest measured run took
# about a second, so thirty seconds holds a loaded machine and still fails a hung command before a launch waits on it.
LAUNCH_REFUSAL_TIMEOUT_S = 30


def launch_refusal(jobs, root=None):
    """(refusal text, problem) of the project's `launch_refusal` command (`adaptation.py`) over `jobs`: the one call
    the fan-out launch and the preflight both make. The command's `<jobs>` word is a JSON file `{"jobs": [...]}`; exit 0
    is no refusal, exit 1 with text on stdout is the refusal, and any other end is a problem (`problem` names the
    command and how it ended). (None, None) when the project declares no command."""
    import shlex
    import tempfile
    import adaptation
    import _bounded_run
    root = str(root) if root else str(_project_root())
    command = adaptation.get(os.path.join(root, ".claude"), "launch_refusal").strip()
    if not command:
        return None, None
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "jobs.json")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"jobs": [job for job in jobs if isinstance(job, dict)]}, fh, default=str)
        try:
            words = [word.replace("<jobs>", path) for word in shlex.split(command)]
            if words[0] in ("python3", "python"):
                words[0] = sys.executable
            done = _bounded_run.run_bounded(words, LAUNCH_REFUSAL_TIMEOUT_S, cwd=root,
                                            env=dict(os.environ, CLAUDE_PROJECT_DIR=root))
        except (OSError, ValueError, IndexError) as err:
            return None, "`%s` did not start (%s)" % (command, err)
    if done.returncode is None:
        return None, "`%s` did not return within %d s" % (command, LAUNCH_REFUSAL_TIMEOUT_S)
    if done.returncode == 0:
        return None, None
    text = (done.stdout or "").strip()
    if done.returncode == 1 and text:
        return text, None
    return None, "`%s` exited %d: %s" % (command, done.returncode, " ".join((done.stderr or text).split())[-300:])


def launch_refusal_lines(jobs, root: Path) -> list:
    """The project's launch refusal for these jobs as one `preflight: unmet:` line, else []; a command that failed is
    one `preflight: not checked:` line naming it."""
    why, problem = launch_refusal(jobs, root)
    if problem:
        return ["preflight: not checked: launch refusal (%s)" % problem]
    return ["preflight: unmet: " + why] if why else []


def preflight_lines(spec, root=None, session_id=None, transcript_path=None) -> list:
    """Every unmet launch precondition, as facts, in the output `/delegate` already reads before a launch: each
    job the fan-out would refuse by `kind` or by a `pick`/`spec` outside its enum, each job whose declared `runs`
    (or brief `task` checks) hold a wide test run, each job whose `codify_*` prompt differs from its render, each job the project's `launch_refusal` command
    refuses, each job whose reading passes its window, each pinned tier its ladder credit does not cover (none loaded, or the ladder file changed since), and
    the orchestration skill when it is not in context. One `preflight: clean: ...` line means every check
    ran and passed, so a clean preflight is the launch's go. A check that cannot run prints `preflight: not
    checked: ...`, never a pass. Facts only; no check denies on these lines."""
    root = Path(root) if root else _project_root()
    try:
        jobs = _jobs_of(spec)
    except ValueError:
        return ["preflight: not checked: launch preconditions (the spec holds no job list)"]
    out = (_input_unmet(spec, jobs, root) + _kind_refusals(jobs) + _pin_basis_unmet(jobs) + codify_prompt_lines(spec)
           + wide_run_lines(spec, root) + launch_refusal_lines(jobs, root) + _over_window_unmet(spec, root))
    session_id = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session_id:
        return out + ["preflight: not checked: ladder and skill credit (CLAUDE_CODE_SESSION_ID is unset)"]
    transcript_path = transcript_path or _session_transcript(session_id)
    if not transcript_path:
        out.append("preflight: not checked: re-attached skill copies (no transcript for session %s)" % session_id)
    out.extend(_credit_lines(spec, root, session_id, transcript_path))
    if out:
        return out
    return ["preflight: clean: every launch precondition is met"]


_OWNER = r"\bowners?(?:['’]s?)?"
_GAP = r"(?:(?!(?:per|for|of|to|in|on|and|or|that|is|are|as|call|calls|lock|locks)\b)[\w-]+\s+){0,2}"
_ATTRIBUTION = re.compile(
    r"%s\s+%s(?:rules?|rulings?|decisions?|picks?|choices?)\b" % (_OWNER, _GAP)
    + r"|\bowners['’]s?\s+%s(?:calls?|locks?)\b" % _GAP
    + r"|%s\s+(?:picked|chose|decided|locked|ruled)\b" % _OWNER
    + r"|\byour\s+(?:rule|decision)\b"
    + r"|\bowner-(?:decided|locked)\b", re.I)
_OWNER_SOURCE = re.compile(
    r"\bU\d{3,6}\b"
    r"|\[\d{4}-\d\d-\d\d\s+[a-z]+\s+[^\]\n]+\]"
    r"|\b[MT](?=[0-9a-f]*\d)[0-9a-f]{7,}(?:-\d+)?\b"
    r"|\b(?=[0-9a-f]*\d)[0-9a-f]{8}\b"
    r"|\brec-\d+\b|\b\d{4}-\d\d-\d\d\b|\.(?:md|jsonl)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
ATTRIBUTION_SHOWN = 3


def _brief_texts(job: dict, root: Path) -> list:
    texts = [job["prompt"]] if isinstance(job.get("prompt"), str) else []
    for key in ("promptPath", "promptFile"):
        path = job.get(key)
        if isinstance(path, str) and path.strip():
            candidate = Path(path)
            try:
                texts.append((candidate if candidate.is_absolute() else root / candidate).read_text(
                    encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return texts


def unsourced_attributions(text: str) -> list:
    """Each sentence of `text` that names a decision as the owners' and holds no owner source id."""
    return [s.strip() for s in _SENTENCE.split(text)
            if _ATTRIBUTION.search(s) and not _OWNER_SOURCE.search(s)]


def attribution_lines(spec, root=None) -> list:
    """One `advisory:` line per job whose brief holds a sentence that attributes a decision to the owners with no
    owner source id (a U-id, a thread or message id, a ledger entry) in that sentence. Advisory: it prints and
    never refuses; a spec that holds no job list prints nothing."""
    root = Path(root) if root else _project_root()
    try:
        jobs = _jobs_of(spec)
    except ValueError:
        return []
    out = []
    for index, job in enumerate(jobs):
        found = [s for text in _brief_texts(job, root) for s in unsourced_attributions(text)]
        if found:
            label = job.get("label") or "job%d" % (index + 1)
            shown = "; ".join('"%s"' % (s if len(s) <= 140 else s[:137] + "...") for s in found[:ATTRIBUTION_SHOWN])
            out.append("advisory: job `%s` brief names a decision as the owners' with no owner source id in the "
                       "sentence (%d): %s; cite its U-id, thread id or ledger entry, or brief it as an earlier "
                       "agent's claim" % (label, len(found), shown))
    return out


def _job_tier(job: dict, by_kind: dict):
    """The tier a job's own data names: its seat's lens tier, else the tier it writes, else its kind
    row. A seat keyed by registry lenses takes `lens.seat_tier`, never a `kind` row's role (a `judge` kind
    once labelled four `plc-*` plan-review seats executor)."""
    key = job.get("seat") or job.get("key")
    if isinstance(key, str) and key:
        try:
            import lens
            tier = lens.seat_tier(key)
        except (Exception, SystemExit):
            tier = None
        if tier:
            return tier
    return job.get("tier") or (by_kind.get(job["kind"]) if job.get("kind") else None)


def _ladder_credit(session_id, root):
    """The session's `model_ladder_gate.ladder_credit` against the ladder under `root`, else None when there is no
    session or the gate reader is unavailable (the caller then states nothing it would have read from it)."""
    if not session_id or model_ladder_gate is None:
        return None
    try:
        return model_ladder_gate.ladder_credit(session_id, root=Path(root) if root else _project_root())
    except Exception:
        return None


def _claimant_text(claimant, lower, upper, drop_sign):
    text = _dispatch_checks.claimant_text(claimant, lower, upper)
    if drop_sign:
        text = text.replace("; ± " + str(claimant.get("sign")), "", 1)
    return text


def fact_lines(spec, root=None, data=None, ladder=None, now=None, read=None, session_id=None) -> list:
    """The claimant verdict of each job of a dispatch, in job order; [] for a spec holding no job. Per job, one of:
    a `cheaper claimants:` line for a job pinned above a cheaper claimant of its tier (the job's pin and cost, then each
    cheaper row on its transport with cost, prices, `±` cell, the job's measured reading against that row's usable
    window and long-context point), followed by `_dispatch_checks.spare_plan_fact`'s fact when another plan serving
    the tier projects unused quota; a `spare plan:` line carrying that fact alone for a job with no cheaper claimant;
    a `cheaper claimants: `label` (model) not compared: reason` line for a job it
    could not compare; and, once, `pin is the cheapest claimant: labels` naming the compared jobs with nothing cheaper.
    A job's tier is its own data: a seat keyed by registry lenses takes `lens.seat_tier`, else its written `tier`,
    else its kind row (`guards/tool_profiles.json`). The `±` cell is omitted when the session's ladder
    credit covers the tier, since its rows already reached context. Facts only: no check denies on these lines, and
    `_dispatch_checks.cheaper_claimants` owns the filter and raises on what it cannot compare.
    `now`/`read` plant the clock and the capacity reader; both have production defaults. `session_id` is the
    receipt's session, read only when given, so a caller with no session states the `±` cell every time."""
    try:
        jobs = _jobs_of(spec)
    except ValueError:
        return []  # not a dispatch spec: it holds no job to state a verdict for
    if _dispatch_checks is None or model_registry is None:
        return ["cheaper claimants: `%s` (%s) not compared: the registry reader or the claimant facts did not import"
                % (job.get("label") or "job %d" % index, job.get("model")) for index, job in enumerate(jobs)]
    try:
        size = dispatch_size(spec, root, data)
        data = data if data is not None else model_registry.load()
        by_kind = _dispatch_checks.kind_tiers()
    except Exception as err:
        return ["cheaper claimants: not compared for this dispatch: %s" % err]
    out, compared = [], []
    credit = _ladder_credit(session_id, root)
    for job, sized in zip(jobs, size["perJob"]):
        label, model = sized["label"], sized["model"]
        tier = _job_tier(job, by_kind)
        if not model:
            out.append("cheaper claimants: `%s` not compared: no model pin" % label)
            continue
        if not tier:
            out.append("cheaper claimants: `%s` (%s) not compared: neither its kind row nor its own tier names one"
                       % (label, model))
            continue
        try:
            transport = job.get("transport") or model_registry.resolve(model, data)["transport"]
            claimants = _dispatch_checks.cheaper_claimants(model, tier, transport, sized["lowerTokens"], data, ladder,
                                                           job=job, load=sized.get("load") or 0)
        except Exception as err:
            reason = ("does not resolve in the registry" if isinstance(err, model_registry.UnknownModel) else str(err))
            out.append("cheaper claimants: `%s` (%s) not compared: %s" % (label, model, reason))
            continue
        if claimants:
            line = "cheaper claimants: `%s` is pinned %s (cost %s) for `%s` on %s; cheaper there: %s" % (
                label, model, claimants[0]["pinCost"], tier, transport,
                "; ".join(_claimant_text(c, sized["lowerTokens"], sized["upperTokens"],
                                         credit is not None and credit.covers(tier))
                          for c in claimants))
            spare = _dispatch_checks.spare_plan_fact(tier, transport, data, now, read)
            out.append(line + ("; " + spare if spare else ""))
        else:
            compared.append(label)
            spare = _dispatch_checks.spare_plan_fact(tier, transport, data, now, read)
            if spare:
                out.append("spare plan: `%s` is pinned %s on %s; %s" % (label, model, transport, spare))
    if compared:
        out.append("pin is the cheapest claimant: " + ", ".join(compared))
    return out


def line(spec, root=None):
    """The `format_line` of `spec`, or None when it holds no job or cannot be sized."""
    try:
        size = dispatch_size(spec, root)
        return format_line(size) if size["jobs"] else None
    except Exception:
        return None


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    try:
        spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
        size = dispatch_size(spec)
        print(format_line(size))
        for fact in denied_lines(size):
            print(fact)
        for fact in fact_lines(spec, session_id=os.environ.get("CLAUDE_CODE_SESSION_ID")):
            print(fact)
        preflight = preflight_lines(spec, session_id=os.environ.get("CLAUDE_CODE_SESSION_ID"))
        for fact in preflight:
            print(fact)
        for fact in attribution_lines(spec):
            print(fact)
    except (OSError, ValueError) as exc:
        print("dispatch_size: %s" % exc, file=sys.stderr)
        return 2
    return 1 if any(fact.startswith("preflight: unmet:") for fact in preflight) else 0


if __name__ == "__main__":
    sys.exit(main())
