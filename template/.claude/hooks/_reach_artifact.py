"""The artifact seam of reference reach: which `artifact:` fields a dispatch artifact carries, read from its parse.

`fields(path, text)` returns the set of fields a written file carries, `shell_writes(command, cwd)` the artifact paths a
shell command writes (the loss floor's write grammar), and `launch_artifacts(payload)` the `(path, text)` pairs a launch
call names, so a launch whose artifact an earlier window wrote is judged on the file as it stands. A field comes from a value the launch path's own readers parse, never from words in prose:

- a jobs or args file under `.claude/scratch/` (`.json`): `sidecar_fanout.parse_jobs` and `normalize_job` give the jobs;
  `tool_profiles` gives a job's kind row and its declared `runs`; `_wide_runs.classify` over those and each job's brief
  `task` checks gives a runtime runner;
- a brief under `.claude/scratch/` (`.md`, `.txt`): `dispatch_result.task_block` gives the `task` object;
- a Workflow script, by its place and kind: a `.js` or `.mjs` file under `.claude/workflows/`.

A scratch source file that quotes a `task` fence carries nothing: its kind is not a brief.

| field | read from |
|---|---|
| `rows` | a job lists `rows` or an `alias` |
| `slice-rows` | a job that is not a review job lists `rows` or an `alias`: the slice pins and the job-set split are decided for work jobs, and a review job's rows follow its panel's width |
| `brief` | the file holds a `task` fence (a malformed one is still a brief); or a jobs file names, for a job that is not a review job, a brief that holds no `task` fence: that brief's own write carried no field, so the jobs write is the last moment before launch. A fenced brief carried the field at its own write, and a review seat's brief is its panel's |
| `plan` | a job carries a `plan` |
| `workdir` | a job's `workdir` names a checkout other than `.` |
| `owner-pin` | a job records `pick: owner` |
| `hand-effort` | an owner-pin job writes an effort (`effort`, or a `rows` value); the args hold an `args.checker` object; a review spec writes `efforts` or a seat's `effort` |
| `measurement` | the args hold `args.measurement` of the length the Workflow guard accepts as one |
| `long-context` | a job sets `longContext: true` (the fan-out's `-M`) |
| `writer-kind` | a brief's `task` block lists a `writeSet`: what a writing job's brief asks for is decided in the brief, not in the jobs file that names it |
| `review` | the object is a review panel spec (`mode` with `seats`, `roster` or `lenses`), or a job's kind row is the review guard's |
| `runtime-concurrent` | two or more jobs whose declared `runs` or brief `task` checks name a runner `gate_cadence.wide` names |
| `workflow-script` | the file is a Workflow script |

A later round's effort and a launch's `-M` flag have no artifact to parse here: a later round names no field of its own,
and `-M` rides the launch call, not a file.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
for _where in (HERE, TOOLS):
    if _where not in sys.path:
        sys.path.insert(0, _where)

FIELDS = ("brief", "rows", "slice-rows", "long-context", "owner-pin", "measurement", "hand-effort", "plan", "review",
          "runtime-concurrent", "workdir", "writer-kind", "workflow-script")
SCRATCH = "/.claude/scratch/"
WORKFLOWS = "/.claude/workflows/"
BRIEF_SUFFIXES = (".md", ".txt")
SCRIPT_SUFFIXES = (".js", ".mjs")
SPEC_SEATS = ("seats", "roster", "lenses")
# The one session-derived field. A write that carries `rows` while the owner's lean condition holds also calls for the
# `lean` unit (`spend_lean.md`); lean is the session's posture, never a field of the file, so `fields` never returns it.
LEAN_FIELD = "lean"


def _norm(path):
    return str(path).replace("\\", "/")


def checkout_of(path):
    """The checkout a scratch or workflow artifact lives in (the text before its `.claude/` folder), or None."""
    norm = _norm(path)
    for marker in (SCRATCH, WORKFLOWS):
        at = norm.rfind(marker)
        if at >= 0:
            return norm[:at]
    return None


def is_candidate(path):
    """True for a path an artifact can live at, so a writer skips reading any other file."""
    norm = _norm(path)
    return SCRATCH in norm or (WORKFLOWS in norm and os.path.splitext(norm)[1].lower() in SCRIPT_SUFFIXES)


def session_is_lean(session_id):
    """True while the owner's lean condition holds for the session (`spend_mode.current`). A posture that cannot be read
    is normal, never lean."""
    try:
        import spend_mode
        return spend_mode.current(session_id).get("mode") == "lean"
    except Exception:  # noqa: BLE001 - an unreadable posture is normal
        return False


def due_fields(found, lean):
    """The fields (a frozenset) a write or launch of an artifact carrying `found` fires: `found`, plus `LEAN_FIELD` when it carries
    `rows` and the session is `lean`. The hooks pass `session_is_lean(session_id)`; the census passes True to judge
    the lean state of the same events."""
    found = frozenset(found)
    return found | {LEAN_FIELD} if lean and "rows" in found else found


def _task_block(text):
    """`(block or None, fenced)`: `fenced` is True when the text holds a `task` fence, parsed or malformed."""
    import dispatch_result
    try:
        block = dispatch_result.task_block(text)
    except ValueError:
        return None, True
    return block, block is not None


def _brief_fields(text):
    block, fenced = _task_block(text)
    if not fenced:
        return set()
    return {"brief"} | ({"writer-kind"} if isinstance(block, dict) and block.get("writeSet") else set())


def _jobs(spec):
    """The jobs of a parsed jobs or args object, in the fan-out's own field names; [] for any other JSON."""
    import sidecar_fanout
    try:
        listed, shared, _spill = sidecar_fanout.parse_jobs(spec, "<artifact>")
    except Exception:  # noqa: BLE001 - not a jobs file: another kind of JSON carries no job field
        return []
    jobs = []
    for job in listed:
        if not isinstance(job, dict):
            continue
        try:
            job = sidecar_fanout.normalize_job(job, None, shared)
        except Exception:  # noqa: BLE001 - a job the fan-out would refuse still names its fields
            pass
        jobs.append(job)
    return jobs


def _read(path, bases):
    from _reach import read_text  # the reach hooks' one reader; imported here so a plain Bash call never loads it
    for base in bases:
        text = read_text(path if os.path.isabs(path) else os.path.join(base, path), errors="replace")
        if text is not None:
            return text
    return None


def prompt_file(root, job):
    """The brief file a job names (`promptFile`), as a path: absolute as written, a relative one resolved under `root`.
    None when the job names none. The one resolution the census cache key and the hook's parse share."""
    prompt = job.get("promptFile")
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    return prompt if os.path.isabs(prompt) else os.path.join(root, prompt)


def _orders_a_runner(root, job, reads):
    """True when the job declares a runner `gate_cadence.wide` names: an entry of its `runs`
    or a `check` of its brief's `task` block (`_dispatch_checks.declared_commands`). The brief's prose is never read.
    The brief, the adaptation files the cadence comes from, each script the classifier looked in and each unit file a
    declared narrowing read are appended to `reads`."""
    import _dispatch_checks
    import _wide_runs
    prompt = prompt_file(root, job)
    if prompt:
        reads.append(prompt)
    text = _read(prompt, [""]) if prompt else None
    commands = _dispatch_checks.declared_commands(_dispatch_checks.declared_runs(job), text)
    if commands:
        import adaptation
        reads.extend(str(path) for path in adaptation.adaptation_files(os.path.join(root, ".claude")))
    return any(run["runner"] != "<gate_cadence>"
               for command in commands for run in _wide_runs.classify(command, root, root, reads))


def _fenceless_brief(root, job, reads):
    """True when the job names a brief that exists and holds no `task` fence. The brief is appended to `reads`."""
    prompt = prompt_file(root, job)
    if not prompt:
        return False
    reads.append(prompt)
    text = _read(prompt, [""])
    return text is not None and not _task_block(text)[1]


def _effort_written(job):
    rows = job.get("rows")
    return bool(job.get("effort")) or (isinstance(rows, dict) and any(rows.values()))


def _job_fields(root, jobs, reads):
    import tool_profiles
    reads.append(tool_profiles.TABLE_PATH)
    kinds = (tool_profiles.load_table().get("kinds") or {})
    found = set()
    for job in jobs:
        kind = job.get("kind")
        row = (kinds.get(kind) if isinstance(kind, str) else None) or {}
        if "rows" in job or "alias" in job:
            found.add("rows")
            if row.get("guard") != "review":
                found.add("slice-rows")
        if row.get("guard") != "review" and _fenceless_brief(root, job, reads):
            found.add("brief")
        if isinstance(job.get("plan"), str):
            found.add("plan")
        if isinstance(job.get("workdir"), str) and job["workdir"] != ".":
            found.add("workdir")
        if job.get("pick") == "owner":
            found.add("owner-pin")
            if _effort_written(job):
                found.add("hand-effort")
        if job.get("longContext") is True:
            found.add("long-context")
        if row.get("guard") == "review":
            found.add("review")
    if sum(1 for job in jobs if _orders_a_runner(root, job, reads)) >= 2:
        found.add("runtime-concurrent")
    return found


def _spec_fields(top):
    """The fields the object around the jobs (or a review spec) carries."""
    found = set()
    seated = [top.get(key) for key in SPEC_SEATS if top.get(key)]
    if isinstance(top.get("mode"), str) and seated:
        found.add("review")
        entries = [entry for group in seated for entry in (group.values() if isinstance(group, dict) else group)]
        if top.get("efforts") or any(isinstance(entry, dict) and entry.get("effort") for entry in entries):
            found.add("hand-effort")
    if isinstance(top.get("checker"), dict):
        found.add("hand-effort")
    import workflow_provider_guard
    if workflow_provider_guard.measurement({"tool_input": {"args": top}}):
        found.add("measurement")
    return found


def _json_fields(root, text, reads):
    try:
        spec = json.loads(text)
    except ValueError:
        return set()
    found = _job_fields(root, _jobs(spec), reads)
    return found | (_spec_fields(spec) if isinstance(spec, dict) else set())


def fields_read(path, text):
    """`(fields, reads)` for the artifact at `path` holding `text`: the set of `artifact:` field names it carries (the
    module docstring's table) and the sorted paths of every other file that parse opened: the kinds table, the briefs a
    jobs file names, the adaptation files the cadence comes from, each script the wide-runner classifier looked in for
    declared commands and each unit file a declared narrowing read. A caller that caches the fields stamps these files
    too. `reads` is [] for any file that is no jobs file."""
    norm = _norm(path)
    suffix = os.path.splitext(norm)[1].lower()
    reads = []
    if WORKFLOWS in norm and suffix in SCRIPT_SUFFIXES:
        return {"workflow-script"}, reads
    if SCRATCH not in norm:
        return set(), reads
    if suffix == ".json":
        return _json_fields(checkout_of(norm), text, reads), sorted(set(reads))
    if suffix in BRIEF_SUFFIXES:
        return _brief_fields(text), reads
    return set(), reads


def fields(path, text):
    """The set of `artifact:` field names the artifact at `path`, holding `text`, carries (`fields_read`'s first value)."""
    return fields_read(path, text)[0]


def shell_writes(command, cwd):
    """`(path, heredocs)` for each file a shell `command` run in `cwd` may write that can hold an artifact
    (`is_candidate`), in command order: the loss floor's write grammar (`_shell_writes.segment_writes` over the walk's
    segments and values, as the floor reads them) names each written path, so redirects, `tee`, heredoc writers and an
    interpreter's inline writes count and a read or a removal does not. `heredocs` is the text of the heredoc bodies of
    the command that wrote it. A path the words do not hold (a run-time value) is not decidable and is skipped."""
    from _shell_walk import literal_values, resolve_path
    from _shell_writes import segment_writes
    values = literal_values(str(command or ""), cwd, inherit_environment=False)
    found, seen = [], set()
    for seg in values.segments:
        entry = values.entry(seg.start)
        state = values.at(seg.start if entry is None else entry)
        here = state.get("PWD")
        for row in segment_writes(seg, state):
            reading = row.reading
            if row.removed or reading is None or (here is None and not os.path.isabs(reading)):
                continue
            path = _norm(os.path.normpath(resolve_path(here or "", reading)))
            if is_candidate(path) and path not in seen:
                seen.add(path)
                found.append((path, "\n".join(doc.body for doc in seg.heredocs)))
    return found


def _call_args(tool_input):
    args = tool_input.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return args if isinstance(args, dict) else {}


def _named_paths(payload):
    """The artifact paths, as written, a launch call names: a Workflow call's script and jobs file; a fan-out's jobs
    file; a direct sidecar launch's brief (`-f`)."""
    tool_input = payload.get("tool_input") or {}
    named = []
    if payload.get("tool_name") == "Workflow":
        args = _call_args(tool_input)
        named = [tool_input.get("scriptPath"), args.get("jobsFile") or args.get("__jobsFile")]
    elif payload.get("tool_name") == "Bash":
        import sidecar_argv
        for call in sidecar_argv.launcher_invocations(str(tool_input.get("command") or ""), payload.get("cwd") or None):
            if call.kind == "fanout":
                parsed = sidecar_argv.parse_fanout_args(call.args)
                named.append(parsed[0] if parsed else None)
            elif call.kind == "sidecar":
                named.append(sidecar_argv.sidecar_flags(call.args).get("f"))
    return [p for p in named if isinstance(p, str) and p.strip()]


def _spill_directory(spill, payload, repo_root):
    """The directory a Workflow's `spillDir` names, as `workflows/dispatch.js` resolves it: absolute as written, a
    relative one under `repo_root` (the call's `args.__repoRoot`, else its cwd) with a linked worktree's
    `.claude/worktrees/<name>` suffix dropped, since the engine reports under the project root. None for a value that
    is no path or lies outside a `.claude/scratch/` folder, the only place the engine accepts."""
    if not isinstance(spill, str) or not spill.strip():
        return None
    norm = _norm(spill.strip()).rstrip("/")
    if not os.path.isabs(norm):
        base = repo_root if isinstance(repo_root, str) and repo_root.strip() else payload.get("cwd")
        if not isinstance(base, str) or not base.strip():
            return None
        norm = _norm(os.path.join(re.sub(r"/\.claude/worktrees/[^/]+$", "", _norm(base).rstrip("/")), norm))
    norm = _norm(os.path.normpath(norm))
    return norm if SCRATCH in norm + "/" and ".." not in norm.split("/") else None


def launch_results(payload, pairs=None):
    """`[(directory, labels)]` for the Workflow launch in `payload`: the spill directory each run reports its
    deliverables to (`spillDir`) and the labels of the jobs that write them there, read as the fan-out reads a jobs
    file (`sidecar_fanout.parse_jobs`) from the call's own `args` and from the `jobsFile` it names. `pairs`
    are the `(path, text)` pairs `launch_artifacts(payload)` returned, which a caller that already read them hands over so
    the files are read once (None reads them here). At PostToolUse the args are the ones the engine ran with: the
    dispatcher expanded `jobsFile` into the call, kept the file's path as `__jobsFile`, and
    injected `__repoRoot`, which resolves a relative `spillDir`. Those args already hold the file's jobs and any inline
    override of its `spillDir`, so the file they name is not parsed again. [] for another tool's call and for a launch
    that names no spill directory or no job."""
    if payload.get("tool_name") != "Workflow":
        return []
    args = _call_args(payload.get("tool_input") or {})
    specs = [args]
    expanded_from = [re.sub(r"^(\./)+", "", _norm(v)) for v in (args.get("__jobsFile"),)
                     if isinstance(v, str) and v.strip()]
    for path, text in (launch_artifacts(payload) if pairs is None else pairs):
        if any(_norm(path).endswith("/" + name) or _norm(path) == name for name in expanded_from):
            continue
        if os.path.splitext(path)[1].lower() == ".json":
            try:
                specs.append(json.loads(text))
            except ValueError:
                continue
    found = {}
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        directory = _spill_directory(spec.get("spillDir"), payload, args.get("__repoRoot"))
        if not directory:
            continue  # no spill directory: the jobs are never read, so the fan-out parser is never imported
        labels = [job["label"] for job in _jobs(spec) if isinstance(job.get("label"), str) and job["label"].strip()]
        if labels:
            found.setdefault(directory, set()).update(labels)
    return [(directory, sorted(labels)) for directory, labels in sorted(found.items())]


def launch_artifacts(payload):
    """The `(path, text)` pairs the launch call in `payload` names, each file read as it stands now: [] for a call that
    launches nothing or names a file that is not there. A relative path resolves from the call's cwd, then the session
    project."""
    bases = [b for b in (payload.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR")) if b]
    pairs, seen = [], set()
    for path in _named_paths(payload):
        for base in ([""] if os.path.isabs(path) else bases):
            full = _norm(os.path.join(base, path)) if base else _norm(path)
            text = _read(full, [""])
            if text is not None:
                if full not in seen:
                    seen.add(full)
                    pairs.append((full, text))
                break
    return pairs
