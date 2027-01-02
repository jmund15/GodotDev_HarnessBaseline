#!/usr/bin/env python3
"""Hook: show the owner what was dispatched and what runs, and hold a Stop that would leave a job nobody hears.

--launch    PostToolUse on Workflow. Writes the call's line into the session's index (`tools/job_state.py`),
            then prints `▶ N agents · model effort plan: label, label` for the first group of one model, effort and
            plan, and one indented line per further group. Lines describe what RUNS: the hook waits up to
            DISPATCH_TABLE_LAUNCH_WAIT (3 s) for the started agents' first answer, and up to
            DISPATCH_TABLE_UNRESOLVED_WAIT (12 s) for one whose effort only its answer can show, else it shows the
            script's declared efforts (`low|medium`) and the next Stop prints the real one as `▶ update`.
            A sidecar launch prints the same lines (`▶ N sidecars · …`) after the session's next call: `launched`,
            which `post_edit_dispatch.py` asks.
--complete  Stop. For each job of the session (`job_state.jobs`):
            - one that ended is checked once against what served it, and only a contradiction prints:
              `⚠ lens ran sonnet-5 · medium, asked opus · high`;
            - one that ended with no live wait to tell it, and that nothing told the session of, blocks the turn once
              with its end and its result lines: this hook is the wait of last resort;
            - one that runs with nothing waiting on it blocks the turn and names the call that waits. So do a bench
              roster and a background shell. A payload with `stop_hook_active` never blocks for these.
            Last comes the running block: `⏳ still running · N · ctx 250k (25%)`, then one line per job,
            `model · effort · plan · label · elapsed · ctx 376k · 2 compactions`; an unread or zero clause is omitted,
            and a waiting job shows `waiting: <what for>` in place of its elapsed time.
            A Workflow shows its agent count, its pins and its agents' summed compactions.
            An index line whose jobs all ended, were checked and were told is closed, so later reads skip it.

CHANNEL: `systemMessage` carries only what the owner reads. Text that addresses the model rides `decision: block`
with `reason`. Must stay a SYNCHRONOUS hook: an async hook's systemMessage goes to Claude instead.

EVIDENCE for the check, strongest first:
  codex sidecar      attestedModel / attestedEffort: the proxy's server-side record
  Anthropic agents   message.model from each API response; top-level `effort` as sent each turn
                     (orchestration_metrics.run_rows / transcript_identity). A model that takes no
                     effort parameter records none, which is not a contradiction.
  other sidecars     servedModel from the record. Effort only for the native anthropic route, from the child's own
                     transcript: a proxied child records its client setting, not what the upstream served.
                     Unreported evidence is never a contradiction.

FAIL POSTURE: advisory. A crash prints nothing, blocks nothing, writes its traceback to stderr (debug log only) and
exits 0; each job is read in its own try, so one unreadable job cannot hide the others.
Proof: tests/test_dispatch_table.py.
"""
import glob
import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
sys.path.insert(0, HERE)
import _hook_state  # noqa: E402
sys.path.insert(0, TOOLS)
import job_state  # noqa: E402
import model_registry  # noqa: E402
import roster_watch  # noqa: E402
import watch_records  # noqa: E402

# The step every block ends on: make the call that waits (its one home is the sidecar_dispatch reference).
_ARM_STEP = (" Run `%s` " + watch_records.ARM_CALL + " (reference/sidecar_dispatch.md §Procedure step 6), then do the next "
             "step that needs no wake; end the turn only when none remains.")
_ARM_SESSION = _ARM_STEP % watch_records.ARM_COMMAND
NO_WATCHER_REASON = "%d sidecar(s) running with no live watcher, so nothing wakes you when one needs you."
NO_WATCHER_ROSTER_REASON = ("Bench roster(s) this session started are running with no live watcher (%s), so nothing "
                            "wakes you when one ends or fails.")
NO_WATCHER_SHELL_REASON = ("%d background shell(s) this session started are running with no live watcher, so "
                           "nothing checks on them inside your prompt cache.")
ENDED_REASON = ("A job ended with no wait to tell you. This is the one time you are told: read its result, take its work "
                "or note the loss, then go on.\n%s")
UNKNOWN = "?"
NO_EFFORT = "none"       # the served model takes no effort parameter
NOT_A_PIN = (UNKNOWN, "inherit")



def _om():
    sys.path.insert(0, TOOLS)
    import orchestration_metrics
    return orchestration_metrics


def _session_dir(payload):
    t = str(payload.get("transcript_path") or "")
    return t[:-len(".jsonl")] if t.endswith(".jsonl") else None


def short(model):
    """`claude-haiku-4-5-20251001` → `haiku-4-5`; `claude-opus-5-5[1m]` → `opus-5-5`."""
    if not model:
        return UNKNOWN
    m = re.sub(r"\[[^\]]*\]$", "", str(model))
    m = re.sub(r"-\d{8}$", "", m)
    return m[len("claude-"):] if m.startswith("claude-") else m


LABELS_SHOWN = 8


def _table(title, rows):
    """`▶ title · model effort plan: labels` for the first group, one indented `model effort plan: labels` line
    per further group. A group is one model, effort and plan: the plan is the one the jobs pay on, so the owner
    tells one plan's draw from another's, and a row with no known plan names none. A job is named by model,
    effort, plan and task only; Claude Code prefixes every line of this message on the owner's screen, so a
    one-group launch is one line. A row is (label, model, effort, plan)."""
    groups = {}
    for label, model, effort, plan in rows:
        groups.setdefault((str(model), str(effort), plan), []).append(str(label))
    lines = []
    for (model, effort, plan), labels in groups.items():
        shown = ", ".join(labels[:LABELS_SHOWN]) + (" +%d" % (len(labels) - LABELS_SHOWN) if len(labels) > LABELS_SHOWN else "")
        lines.append("%s %s%s: %s" % (model, effort, " " + plan if plan else "", shown))
    return "\n".join(["▶ %s · %s" % (title, lines[0])] + ["  " + line for line in lines[1:]])


# ---------------------------------------------------------------- a Workflow's agents
def _launch_wait():
    """Seconds the launch hook may block the tool call. Effort exists nowhere until an agent's
    first API response, and a slow model answers well after a fast one, so the table never waits
    for every response."""
    return float(os.environ.get("DISPATCH_TABLE_LAUNCH_WAIT") or 3)


def _read_transcript(path):
    """(served model, recorded effort, responded) from an agent transcript. `responded` is True once
    an assistant record exists; a responded transcript with no effort means the model takes none."""
    if not os.path.isfile(path):
        return None, None, False
    served, effort = _om().transcript_identity(path)
    return served, effort, bool(served)


def _live_agents(run_dir, skip=()):
    """Agents a running Workflow has STARTED, in start order: [{id, label, requested, served, effort, responded}], from
    the run dir Claude Code writes as each agent starts."""
    order = [row["agentId"] for row in job_state.json_rows(os.path.join(run_dir, "journal.jsonl"))
             if row.get("type") == "started" and row.get("agentId")]
    order += sorted(os.path.basename(path)[len("agent-"):-len(".meta.json")]
                    for path in glob.glob(os.path.join(glob.escape(run_dir), "agent-*.meta.json")))
    agents = []
    for agent in dict.fromkeys(order):
        meta = None if agent in skip else job_state.read_json(os.path.join(run_dir, "agent-%s.meta.json" % agent))
        if meta:
            served, effort, responded = _read_transcript(os.path.join(run_dir, "agent-%s.jsonl" % agent))
            agents.append({"id": agent, "label": meta.get("description") or agent, "requested": meta.get("model"),
                           "served": served, "effort": effort, "responded": responded})
    return agents


QUIET_SECONDS = 0.75


def _unresolved_wait():
    """Seconds the launch may wait for agents whose effort only their first answer can show."""
    return float(os.environ.get("DISPATCH_TABLE_UNRESOLVED_WAIT") or 12)


def _wait_for(predicate, seconds=None):
    """The value of `predicate()` — a (done, value) pair — once done, or when the wait runs out."""
    deadline = time.time() + (_launch_wait() if seconds is None else seconds)
    while True:
        done, value = predicate()
        if done or time.time() >= deadline:
            return value
        time.sleep(0.25)


def _wait_for_agents(run_dir, expected):
    """The started agents once the set is complete — `expected` agents, or (count unknown) no new agent
    for QUIET_SECONDS — and every started agent has responded, or when the launch wait runs out."""
    seen = {"count": -1, "since": time.time()}

    def settled():
        agents = _live_agents(run_dir)
        now = time.time()
        if len(agents) != seen["count"]:
            seen["count"], seen["since"] = len(agents), now
        all_in = (len(agents) >= expected) if expected else (agents and now - seen["since"] >= QUIET_SECONDS)
        return bool(all_in and all(a["responded"] for a in agents)), agents

    return _wait_for(settled)


def _job_for(label, jobs):
    """The args job a started agent belongs to: same label, or an engine prefix (`review:<key>`)."""
    for j in jobs:
        if label == j["label"] or str(label).endswith(":" + j["label"]):
            return j
    return None


def _row(label, display_model, pin_effort, recorded=None, responded=False, model_for_effort=None):
    """One table row. Effort, first found: `recorded` → `none` once the agent responded without one, or
    for a model that takes no effort → `pin_effort` (a `?` pin stays `?`) → `?`."""
    if recorded:
        effort = recorded
    elif responded or not model_registry.takes_effort(model_for_effort or display_model):
        effort = NO_EFFORT
    else:
        effort = pin_effort or UNKNOWN
    return label, display_model, effort, _session_plan_name()


def _agent_row(agent, jobs, efforts, models):
    """(row, settled) for a started agent. Settled: it has answered, or its effort is an exact pin, so
    the row will not change; an unsettled row is re-reported at the next Stop.

    Model: the served id, else what the same pin resolved to for another agent of this run that already answered
    (`models`), else the pin. Effort per `_row`, the pin taken from the args job → the script's literal pin for this
    label → the script's only literal effort → every literal effort the script declares (`low|medium`), for labels the
    script computes at runtime (`efforts`)."""
    job = _job_for(agent["label"], jobs) or {}
    pin = job.get("model") or agent["requested"]
    model = agent["served"] or models.get(pin) or _resolved_id(pin) or pin
    candidates = (job.get("effort"), (efforts.get("by_label") or {}).get(agent["label"]), efforts.get("only"))
    pin_effort = next((c for c in candidates if c not in (None, UNKNOWN)), None)
    exact = pin_effort is not None
    if not exact and efforts.get("all"):
        pin_effort = "|".join(efforts["all"])
    row = _row(agent["label"], short(model), pin_effort, recorded=agent["effort"], responded=agent["responded"],
               model_for_effort=model)
    return row, bool(agent["responded"] or exact)


def _script_efforts(payload):
    """The literal efforts the call's script declares, for an agent whose label the script computes."""
    from _dispatch_pins import script_blobs
    try:
        text = "\n".join(t for _, t in script_blobs(payload)[0])
    except Exception:
        text = ""
    literals = sorted(set(re.findall(r"\beffort\s*:\s*['\"`](\w+)['\"`]", text)))
    return {"by_label": _om().efforts_for({"script": text, "logs": []}) if text else {},
            "only": literals[0] if len(literals) == 1 else None, "all": literals}


def _answered(agents):
    """{pin: served id}: a pin resolves the same way for every agent of a run, so one answer settles it for all."""
    models = {}
    for agent in agents:
        if agent["served"] and agent["requested"]:
            models.setdefault(agent["requested"], agent["served"])
    return models


def _resolved_id(pin):
    """The registry id `pin` (alias or id) names, or None when it names none (`inherit`, `?`, a typo)."""
    try:
        return model_registry.resolve(pin)["id"]
    except Exception:
        return None


def _shown(pin):
    """The table's model cell for a pin no agent has answered yet: its registry version, shortened,
    so every row of a run shows one version per model (`opus` → `opus-5-5`); an unknown pin as written."""
    return short(_resolved_id(pin) or pin)


def workflow_pins(jobs):
    """`<model> · <effort> ×<count>, ...` for a Workflow's jobs, in first-seen order; empty with no jobs."""
    pins = {}
    for j in jobs or []:
        key = "%s · %s" % (_shown(j.get("model")), j.get("effort") or UNKNOWN)
        pins[key] = pins.get(key, 0) + 1
    return ", ".join("%s ×%d" % item for item in pins.items())


def _sidecar_shown(alias):
    """A sidecar row's model cell: the registry version of the alias, the model the launcher sends."""
    ident = _resolved_id(alias)
    try:
        return short((model_registry.row_by_id(ident) or {}).get("version") or ident or alias)
    except Exception:
        return short(ident or alias)


# ---------------------------------------------------------------- launch
def _jobs(payload):
    """[{label, model, effort}] the call declares: `effort` is the value the job runs at (its pin, the inherited session
    level) or UNKNOWN."""
    from _dispatch_pins import dispatch_jobs, script_jobs
    out = []
    for job in dispatch_jobs(payload) or script_jobs(payload):
        model, effort = job.get("model"), job.get("effort")
        # The engine fills no omitted effort (it refuses the job), so an omitted pin is unknown here.
        out.append({"label": job["label"], "model": model if model not in (None, "unresolved") else UNKNOWN,
                    "effort": UNKNOWN if effort == "unresolved" else effort or UNKNOWN})
    return out


def _workflow_name(payload):
    resp = payload.get("tool_response") if isinstance(payload.get("tool_response"), dict) else {}
    ti = payload.get("tool_input") or {}
    path = str(ti.get("scriptPath") or ti.get("name") or "")
    return resp.get("workflowName") or (os.path.splitext(os.path.basename(path))[0] if path else "Workflow")


def _shown_key(agent):
    """The told key of one agent's settled row (`job_state.tell`)."""
    return "shown:%s" % agent


def launch(payload):
    """The owner's lines for one Workflow call, after its index line is written."""
    resp = payload.get("tool_response") if isinstance(payload.get("tool_response"), dict) else {}
    session, jobs = payload.get("session_id"), _jobs(payload)
    run_id, efforts, agents = resp.get("runId"), _script_efforts(payload), []
    if run_id:
        from _dispatch_pins import _call_args
        run_dir = resp.get("transcriptDir") or os.path.join(_session_dir(payload) or "", "subagents", "workflows", run_id)
        args = _call_args(payload.get("tool_input") or {})
        named = args.get("jobsFile") or args.get("__jobsFile")  # the launch hook renames it once it has read the file
        job_state.opened(session, "workflow", run_id, dir=run_dir, name=_workflow_name(payload), task=resp.get("taskId"),
                         asked=jobs, efforts=efforts,
                         file=os.path.join(payload.get("cwd") or "", named) if isinstance(named, str) and named else None)
        agents = _wait_for_agents(run_dir, len(jobs) or None)
        if any(not _agent_row(a, jobs, efforts, _answered(agents))[1] for a in agents):
            # An agent with no exact pin shows its real effort only once it answers: wait for it.
            agents = _wait_for(lambda: (all(x["responded"] for x in _live_agents(run_dir)),
                                        _live_agents(run_dir)), _unresolved_wait())
    rows = []
    for agent in agents:
        row, settled = _agent_row(agent, jobs, efforts, _answered(agents))
        rows.append(row)
        if settled:  # an unsettled row is re-reported at the next Stop
            job_state.tell(session, [_shown_key(agent["id"])])
    started = {_job_for(a["label"], jobs)["label"] for a in agents if _job_for(a["label"], jobs)}
    # Enumerated jobs not started yet: their pins are exactly what the engine will send.
    rows += [_row(j["label"], _shown(j["model"]), j["effort"], model_for_effort=j["model"])
             for j in jobs if j["label"] not in started and j["effort"] != UNKNOWN]
    total = max(len(jobs), len(agents))
    title = "%d agent%s" % (total, "" if total == 1 else "s") if jobs else "%d started" % len(agents)
    return _table(title, rows) if rows else (
        "▶ %s — the script computes its pins; each agent's row prints when it starts" % title)


def launched(session):
    """The launch lines of the sidecars started since the last look, from the index. `post_edit_dispatch` asks after
    each call: a background launch writes its index line seconds after its own call returned."""
    lines = job_state.unshown(session)
    fresh = job_state.tell(session, [job_state.launch_key(line) for line in lines]) if lines else ()
    rows = [(job.label, _sidecar_shown(job.model) if job.model else UNKNOWN, job.effort or UNKNOWN, job.plan)
            for job in job_state.jobs(session) if job_state.launch_key(job.line) in fresh] if fresh else []
    return _table("%d sidecar%s" % (len(rows), "" if len(rows) == 1 else "s"), rows) if rows else None


# ---------------------------------------------------------------- asked against served
def _model_ok(requested, resolved, served, transport=None):
    """True / False, or None when there is nothing to compare."""
    if not served or requested in NOT_A_PIN:
        return None
    strip = lambda m: re.sub(r"\[[^\]]*\]$", "", str(m or ""))
    if resolved and strip(resolved) == strip(served):
        return True
    requested_id = _resolved_id(requested)
    if requested_id:
        try:
            if (model_registry.row_by_id(served, transport=transport) or {}).get("id") == requested_id:
                return True
        except Exception:
            pass
    if str(requested).lower() in re.split(r"[-.:/_]", str(served).lower()):
        return True
    return not _om().model_mismatches([{"model": requested, "served_model": served}])


def _effort_ok(requested, served):
    return None if not served or requested in NOT_A_PIN else served == requested


def _contradiction(job, resolved, served_model, served_effort, recorded, transport=None):
    """The ⚠ line for one job, or None when it ran as requested (or nothing contradicts it).
    `recorded`: the effort came from a transcript, so its absence means the model takes none."""
    model, effort = job.get("model") or UNKNOWN, job.get("effort") or UNKNOWN
    if _model_ok(model, resolved, served_model, transport=transport) is not False and _effort_ok(effort, served_effort) is not False:
        return None
    ran_effort = served_effort or (NO_EFFORT if recorded else UNKNOWN)
    return "⚠ %s ran %s · %s, asked %s · %s" % (job.get("label"), short(served_model), ran_effort,
                                               short(model) if model not in NOT_A_PIN else model, effort)


def _process_contradictions(job):
    """The check of one ended sidecar job from the record its launcher published; nothing without one."""
    record = job_state.read_json(job.record) or {}
    asked = {"label": job.label, "model": job.model, "effort": job.effort}
    served, effort, recorded = record.get("attestedModel") or record.get("servedModel"), record.get("attestedEffort"), False
    if not (record.get("attestedModel") or effort):
        served = served if isinstance(served, str) or not served else "mixed:" + ",".join(served)
        # Only a native anthropic child talks to the model itself. A proxied child records its own client
        # setting, not what the upstream served.
        plan = record.get("transport") or job.plan
        try:
            native = model_registry.route_of(plan) == "anthropic"
        except Exception:
            native = plan == "anthropic"
        child = _transcript(record.get("sessionId"), plan) if native else None
        if child:
            child_model, effort = _om().transcript_identity(child)
            served, recorded = served or child_model, True
    line = _contradiction(asked, record.get("requestedModel"), served, effort, recorded, transport=record.get("transport"))
    return [line] if line else []


def _workflow_contradictions(run):
    asked, lines = {job["label"]: job for job in run.asked}, []
    session_dir = os.path.dirname(os.path.dirname(os.path.dirname(run.dir)))
    for row in _om().run_rows(session_dir, run.id):
        job = dict(asked.get(row["label"]) or {"label": row["label"]})
        job.setdefault("model", row.get("model") or UNKNOWN)
        if job.get("effort") in (None, UNKNOWN) and row.get("requested_effort") not in (None, "?"):
            job["effort"] = row["requested_effort"]
        line = _contradiction(job, row.get("model"), row.get("served_model"), row.get("served_effort"), recorded=True)
        lines += [line] if line else []
    return lines


def _projects_root(plan=None):
    """The projects root holding a transcript: `plan`'s login (a sidecar child's paying plan), else
    this session's own (CLAUDE_CONFIG_DIR). CLAUDE_PROJECTS_ROOT overrides this session's root and
    the default login's; a child on another plan's login always reads that login's."""
    override = os.environ.get("CLAUDE_PROJECTS_ROOT")
    if not plan and override:
        return override
    try:
        import _logins
        config_dir = ((model_registry.transport_meta(plan) or {}).get("configDir") if plan
                      else os.environ.get("CLAUDE_CONFIG_DIR"))
        if config_dir and not _logins.is_default_login(config_dir):
            return _logins.projects_dir(config_dir)
    except Exception:
        pass
    return override or os.path.expanduser("~/.claude/projects")


def _transcript(session_id, plan=None):
    """A session's transcript path through `_logins.find_session_transcript`, current login first. An
    explicit paying plan or root stays scoped to that root."""
    if not session_id:
        return None
    import _logins
    scoped = [_projects_root(plan)] if plan or os.environ.get("CLAUDE_PROJECTS_ROOT") else None
    found = _logins.find_session_transcript(session_id, scoped)
    return str(found) if found else None


# ---------------------------------------------------------------- completion
class Stop:
    """One Stop: what the owner reads (`lines`), the ends nothing told the session of (`ended`), the jobs that still
    run, and the index lines that are over."""

    def __init__(self, payload):
        self.payload, self.session = payload, payload.get("session_id")
        self.state = _hook_state.read_json_salvage(_hook_state.state_path(self.session)) or {}
        self.covered = watch_records.session_covered(self.state)
        self.told = job_state.book(self.session).told
        self.lines, self.ended, self.running, self.keys = [], [], [], []

    def heard(self, job):
        """True when a live wait has this job, so its end and its trouble reach the session."""
        return self.covered or watch_records.awaited(job.folder, job.label, self.state)

    def once(self, key):
        """True the first time any Stop asks for `key`."""
        if key in self.told or key in self.keys:
            return False
        self.keys.append(key)
        return True

    def process(self, job, processes):
        if job.live or job.held:
            self.running.append(job)
            self.once(job_state.launch_key(job.line))  # the running block shows the launch
            return False
        if self.once("seen:%s" % job.id):
            self.lines += _process_contradictions(job)
        found = [item for item in watch_records.end_news(job, processes) if item.key not in self.told]
        if found and self.heard(job):
            return False
        if not found or not job.detached:
            return True
        if not (found[0].wakes or job.stopped):
            return False
        if job.stopped:
            return self.once(found[0].key) or True
        self.ended.append((found[0].key, "\n".join([found[0].head] + found[0].more())))
        self.lines += ["⚠ " + found[0].head] if job.failed else []
        return True

    def workflow(self, run, _):
        if run.live:
            self.running.append(run)
            self.lines += _newly_started(run, self)
            return False
        if not run.host:
            self.lines.append("⚠ workflow %s: no completion after 24 h" % run.id)
            return True
        self.lines += _workflow_contradictions(run)
        return True

    def native(self, handoff, _):
        if handoff.labels and not handoff.lapsed:
            self.running.append(handoff)
            return False
        for item in watch_records.news(watch_records.View([handoff])):
            if item.key not in self.told:
                self.ended.append((item.key, item.head))
                self.lines.append("⚠ " + item.head)
        return True


def complete(payload):
    """(the owner's lines, the block reason) of one Stop."""
    if not payload.get("session_id"):
        return None, None
    stop, open_lines, seen = Stop(payload), set(), set()
    jobs = job_state.jobs(stop.session)
    processes = [job for job in jobs if job.kind == "process"]
    for job in jobs:
        seen.add(job.line)
        try:
            if not getattr(stop, job.kind)(job, processes):
                open_lines.add(job.line)
        except Exception as exc:  # one bad job must not hide the others, and the next Stop reads it again
            open_lines.add(job.line)
            stop.lines.append("⚠ %s %s: unreadable (%s)" % (job.kind, job.id, type(exc).__name__))
    # A wait may tell an end between the read above and here: only the ends this Stop tells first are its news.
    fresh = job_state.tell(stop.session, stop.keys + [key for key, _ in stop.ended]) if stop.keys or stop.ended else set()
    closed = sorted(seen - open_lines)
    if closed:
        job_state.append(stop.session, {"closed": closed})
    ended = [text for key, text in stop.ended if key in fresh]
    reasons = [ENDED_REASON % "\n".join(ended)] if ended else []
    if stop.running:
        stop.lines.append(_running_block(stop.running, stop.session))
    unheard, notes = _unheard(stop)
    return "\n\n".join(stop.lines + notes) or None, "\n\n".join(reasons + unheard) or None


def _unheard(stop):
    """(block reasons, notes) for live work with nothing to wake the session: a job, a bench roster, a background shell.
    A failed read never blocks the stop: its note names the lost check to the owner."""
    reasons, notes, held = [], [], not stop.payload.get("stop_hook_active")
    if held:
        jobs = [job for job in stop.running if job.kind == "process" and job.detached and not stop.heard(job)]
        folders = {job.folder if job.fanout else None for job in jobs}
        if jobs:
            # One fan-out's jobs are waited on again by its own call; a mix takes the one wait that covers them all.
            call = watch_records.wait_command(folders.pop()) if len(folders) == 1 and None not in folders \
                else watch_records.ARM_COMMAND
            reasons.append(NO_WATCHER_REASON % len(jobs) + _ARM_STEP % call)
        if not stop.covered:
            try:
                live = roster_watch.live_names(stop.session, stop.state)
                reasons += [NO_WATCHER_ROSTER_REASON % ", ".join(live) + _ARM_SESSION] if live else []
            except Exception as exc:
                notes.append("⚠ the bench roster check did not run (%s: %s); a live roster this session started would go "
                             "unwatched." % (type(exc).__name__, exc))
    if "background_tasks" in stop.payload:
        shells = {str(task.get("id")): " ".join(str(task.get("description") or task.get("command") or "").split())[:80]
                  for task in stop.payload.get("background_tasks") or [] if isinstance(task, dict)
                  and task.get("type") == "shell" and not _waits(str(task.get("command") or ""))}
        watch_records.record_shells(stop.session, shells)
        if held and shells and not stop.covered and not watch_records.wait_live(stop.state):
            reasons.append(NO_WATCHER_SHELL_REASON % len(shells) + _ARM_SESSION)
    return reasons, notes


def _waits(command):
    """True when `command` stays to wake the session: any mode of `watch_records.py`, a fan-out's `--wait` or
    `--wait-on`, or a `lens_briefs.py prepare` that launches (its fan-out runs `--wait`). The client's list of running
    shells names a shell by its command alone, and a wait is not work to wait on. A command that only names one, such
    as a proof run over that path, is work."""
    from _shell_lex import runs_script, script_runs
    if "watch_records" in command and runs_script(command, "watch_records.py"):
        return True
    if "--wait" in command and any(runs_script(command, script, flag=flag)
                                   for script in ("sidecar_fanout.py", "review_panel.py")
                                   for flag in ("--wait", "--wait-on")):
        return True
    return "prepare" in command and any("prepare" in words and "--no-launch" not in words
                                        for words in script_runs(command, "lens_briefs.py"))


def _elapsed(seconds):
    minutes = int(max(seconds, 0) // 60)
    if minutes < 1:
        return "<1m"
    return "%dm" % minutes if minutes < 60 else "%dh%02dm" % (minutes // 60, minutes % 60)


def _session_plan_name():
    """The plan this session pays on, which every Workflow agent shares; None when it cannot be read."""
    try:
        import _session_transport
        plan = _session_transport.session_plan()
    except Exception:  # the line still prints without its plan
        return None
    return plan if isinstance(plan, str) and plan and plan != _session_transport.UNKNOWN else None


def _gauge(job):
    """(context tokens or None, compactions) of one running job, from its child's transcript. A Workflow shows its live
    agents' summed compactions and no tokens: its panel shows each agent's context."""
    if job.kind == "process":
        return job_state.job_gauge(job)
    if job.kind == "workflow":
        return None, sum(job_state.compaction(job.transcript(agent))["count"] for agent, _, done in job.agents() if not done)
    return None, 0


def _wait_text(job):
    """`waiting: <what for>` of a job held or short of room, so time spent waiting never reads as time spent running."""
    message = (job.waiting or {}).get("message") if job.state == "waiting" else None
    return "waiting: %s" % message if message else None


def _running_line(job, now):
    """`model · effort · plan · label · elapsed · ctx · compactions` for one unfinished job; the plan is the one the job
    pays on, so the owner tells one plan's draw from another's. No engine script, launcher or agent-type name."""
    try:
        tokens, compactions = _gauge(job)
    except Exception:  # the gauge never hides the line
        tokens, compactions = None, 0
    gauge = (["ctx %dk" % round(tokens / 1000)] if tokens else []) + (
        ["%d compaction%s" % (compactions, "" if compactions == 1 else "s")] if compactions else [])
    if job.kind == "native":
        parts = ["native hand-off", ", ".join(job.labels), "Workflow call not issued", _elapsed(now - job.at)]
    elif job.kind == "workflow":
        count = len(job.asked)
        parts = (["%d agent%s" % (count, "" if count == 1 else "s"), workflow_pins(job.asked)] if count else ["Workflow"]) + [
            _session_plan_name() or "this session's plan", _elapsed(now - job.at)]
    else:
        parts = [_sidecar_shown(job.model) if job.model else UNKNOWN, job.effort or UNKNOWN, job.plan, job.label,
                 "queued" if job.state == "queued" else _wait_text(job) or _elapsed(now - (job.began or now))]
    return "  " + " · ".join([str(part) for part in parts if part] + gauge)


def _context_size(session_id):
    """`ctx 250k (25%)` from the status line's per-session gauge, or None when it is absent or
    unreadable. Its `last` field is the latest API call's cache-write:cache-read:input tokens, whose
    sum is the context that call sent."""
    safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")[:64]
    path = os.path.join(os.environ.get("CC_CACHESTAT_DIR") or tempfile.gettempdir(),
                        "cc-cachestat-%s.json" % (safe or "unknown"))
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        tokens = sum(int(part) for part in str(state["last"]).split(":"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    pct = state.get("context_pct")
    return "ctx %dk" % round(tokens / 1000) + (" (%d%%)" % pct if isinstance(pct, (int, float)) else "")


def _running_block(jobs, session):
    """The Stop message's last block: every job still running, one line each. The header carries the session's context
    size, so the user can judge a /compact while work runs."""
    context, now = _context_size(session), time.time()
    lines = ["⏳ still running · %d" % len(jobs) + (" · " + context if context else "")]
    for job in jobs:
        try:
            lines.append(_running_line(job, now))
        except Exception as exc:  # one bad job must not hide the others
            lines.append("  %s %s: unreadable (%s)" % (job.kind, job.id, type(exc).__name__))
    return "\n".join(lines)


def _newly_started(run, stop):
    """The `▶ update` table of a Workflow's agents not fully shown yet: started after the launch hook looked, or shown
    with an unsettled effort, and answered since. A job the call declared was shown with its pins at launch."""
    agents = _live_agents(run.dir, skip={key[len("shown:"):] for key in stop.told if key.startswith("shown:")})
    rows = []
    for agent in agents:
        if _job_for(agent["label"], run.asked):
            continue
        row, settled = _agent_row(agent, run.asked, run.efforts, _answered(agents))
        if settled and stop.once(_shown_key(agent["id"])):
            rows.append(row)
    return [_table("update", rows)] if rows else []


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Show dispatch pins and hold a Stop with unwatched work.")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--launch", action="store_true", help="show and index a Workflow call")
    modes.add_argument("--complete", action="store_true", help="report the session's jobs at Stop")
    args = parser.parse_args()
    payload = json.load(sys.stdin)
    if args.launch:
        text, reason = launch(payload), None
    else:
        text, reason = complete(payload)
        if reason is None and payload.get("session_id"):
            # This Stop ends the turn the in-flight wake was bridging; the next one needs a watcher.
            watch_records.clear_inflight(_hook_state.state_path(payload["session_id"]))
    body = {"systemMessage": text} if text else {}
    if reason:
        body.update({"decision": "block", "reason": reason})
    if body:
        sys.stdout.write(json.dumps(body, ensure_ascii=False))


if __name__ == "__main__":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        main()
    except Exception:
        # Advisory: a lost line never costs the tool call or the turn. The traceback goes to stderr,
        # which exit 0 routes to the debug log only, so the proof can tell a crash from a clean no-op.
        import traceback
        traceback.print_exc()
    sys.exit(0)
