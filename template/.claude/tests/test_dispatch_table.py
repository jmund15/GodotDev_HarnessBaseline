"""Proof cases for hooks/dispatch_table.py: what the owner reads of a dispatch, and what holds a Stop.

Each case feeds a real hook payload on stdin and asserts the emitted channel: `--launch` emits `systemMessage` only,
`--complete` may add `decision` and `reason`. A Workflow's and an Agent's files are planted as the client writes them; a
sidecar's are written by the launcher's own code (`_job_plant.py`).
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import SID as PLANT_SID, JobPlant  # noqa: E402
from _transport_fixture import hook_env  # noqa: E402
import _hook_state  # noqa: E402
import job_state  # noqa: E402
import model_registry  # noqa: E402
import watch_records  # noqa: E402

CLAUDE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.dirname(CLAUDE_DIR)
HOOK = os.path.join(CLAUDE_DIR, "hooks", "dispatch_table.py")
SID = "dtproof1-0000-0000-0000-000000000000"
WATCH_COMMAND = "python3 .claude/tools/watch_records.py --session --wake"
# What the table prints for a pin by bare alias, so a version move turns no case red.
OPUS, SONNET = (model_registry.resolve(a)["id"].removeprefix("claude-") for a in ("opus", "sonnet"))


def in_process(mode, stdin_text, env):
    """The hook's `main()` called here with `env` as the whole environment and the payload on stdin.
    A fresh interpreter per case re-pays the hook's imports and tests no more logic; `real=True` on
    `Env.run` keeps the real stdin-payload path for the cases that name it. Same contract as `__main__`:
    a crash prints its traceback to stderr and exits 0."""
    import contextlib
    import io
    import traceback
    import types
    from unittest.mock import patch
    spec = importlib.util.spec_from_file_location("dispatch_table_probe", HOOK)
    module = importlib.util.module_from_spec(spec)
    # Text wrappers over bytes: a tool the hook imports calls `sys.stdout.reconfigure(...)`.
    out_bytes, err_bytes = io.BytesIO(), io.BytesIO()
    out = io.TextIOWrapper(out_bytes, encoding="utf-8", write_through=True)
    err = io.TextIOWrapper(err_bytes, encoding="utf-8", write_through=True)
    with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", [HOOK, mode]), \
            patch.object(sys, "stdin", io.StringIO(stdin_text)), contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(err):
        try:
            sys.path.insert(0, os.path.dirname(HOOK))
            spec.loader.exec_module(module)
            module.main()
        except Exception:
            traceback.print_exc()
    return types.SimpleNamespace(returncode=0, stdout=out_bytes.getvalue().decode("utf-8"),
                                 stderr=err_bytes.getvalue().decode("utf-8"))


class Env:
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="dispatch_table_")
        self.state = os.path.join(self.root, "state")
        self.session = os.path.join(self.root, "project", SID)
        os.makedirs(self.state)
        os.makedirs(self.session)
        self.transcript = self.session + ".jsonl"
        open(self.transcript, "w").close()
        self.body = {}
        self.extra = {"CLAUDE_CONFIG_DIR": os.path.join(self.root, "no-login")}  # a session whose plan is unknown

    def on_plan(self, plan):
        """Declare the plan this session pays on."""
        self.extra["CLAUDE_CODE_TRANSPORT"] = plan
        return self

    def index(self):
        return os.path.join(self.state, SID + ".jobs.jsonl")

    def pending(self):
        """The index lines still open."""
        return job_state.Book(job_state.json_rows(self.index())).open

    def run(self, payload, mode, real=False):
        payload = dict(payload)
        payload.setdefault("session_id", SID)
        payload.setdefault("transcript_path", self.transcript)
        payload.setdefault("cwd", PROJECT)
        env = hook_env(HARNESS_HOOK_STATE_DIR=self.state, CLAUDE_PROJECTS_ROOT=os.path.join(self.root, "none"),
                       DISPATCH_TABLE_LAUNCH_WAIT="0", DISPATCH_TABLE_UNRESOLVED_WAIT="0",
                       CC_CACHESTAT_DIR=self.root, **self.extra)
        self.body = emitted(payload, mode, env, real)
        return self.body.get("systemMessage", "")

    def plant_run(self, run_id, status, agents):
        """agents: [(label, agentId, requested_model, served_model, recorded_effort)]"""
        os.makedirs(os.path.join(self.session, "workflows"), exist_ok=True)
        run_dir = os.path.join(self.session, "subagents", "workflows", run_id)
        os.makedirs(run_dir, exist_ok=True)
        progress = []
        with open(os.path.join(run_dir, "journal.jsonl"), "a", encoding="utf-8") as fh:
            for a in agents:
                fh.write(json.dumps({"type": "started", "agentId": a[1], "label": a[0]}) + "\n")
        for i, spec in enumerate(agents):
            label, aid, req, served, eff = spec[:5]
            agent_type = spec[5] if len(spec) > 5 else "general-purpose"
            with open(os.path.join(run_dir, "agent-%s.meta.json" % aid), "w", encoding="utf-8") as fh:
                json.dump({"agentType": agent_type, "description": label, "model": req}, fh)
            progress.append({"type": "workflow_agent", "index": i + 1, "label": label, "agentId": aid,
                             "model": req, "state": "done", "startedAt": 1790000000000})
            with open(os.path.join(run_dir, "agent-%s.jsonl" % aid), "w", encoding="utf-8") as fh:
                rec = {"type": "assistant", "timestamp": "2026-09-22T10:00:00Z", "uuid": "u-" + aid,
                       "message": {"id": "m-" + aid, "model": served, "usage": {}, "content": []}}
                if eff:
                    rec["effort"] = eff
                if served:  # an agent that has not responded yet has no assistant record
                    fh.write(json.dumps(rec) + "\n")
        journal = {"runId": run_id, "taskId": "t-" + run_id, "status": status, "workflowName": "probe",
                   "logs": [], "script": "", "workflowProgress": progress}
        if status != "running":  # Claude Code writes the per-run journal only when the run ends
            with open(os.path.join(self.session, "workflows", run_id + ".json"), "w", encoding="utf-8") as fh:
                json.dump(journal, fh)


def emitted(payload, mode, env, real=False):
    """The JSON the hook prints for `payload`, its channels checked."""
    if real:
        out = subprocess.run([sys.executable, HOOK, mode], input=json.dumps(payload), capture_output=True,
                             text=True, encoding="utf-8", env=env)
    else:
        out = in_process(mode, json.dumps(payload), env)
    assert out.returncode == 0 and "Traceback" not in out.stderr, "CRASH rc=%s %s" % (out.returncode, out.stderr)
    body = json.loads(out.stdout) if out.stdout.strip() else {}
    allowed = {"systemMessage"} if mode == "--launch" else {"systemMessage", "decision", "reason"}
    assert set(body) <= allowed, "unexpected channel emitted: %s" % sorted(body)
    return body


def cells(msg, label):
    """[label, model, effort] for `label` from its group line `model effort: a, b` (the first group rides the
    `▶ <title> · ` line; later groups are indented). [] when absent. The LAST match wins, so a message
    carrying two tables yields the later one."""
    found = []
    for line in msg.splitlines():
        if ": " not in line or not (line.startswith("  ") or line.startswith("▶ ")):
            continue
        pin, labels = line.strip().split(": ", 1)
        if line.startswith("▶ "):
            pin = pin.rsplit(" · ", 1)[-1]
        if label in labels.split(", ") and len(pin.split(" ")) in (2, 3):
            found = [label] + pin.split(" ")[:2]
    return found


def workflow_payload(tool_input, run_id="wf_proof-1"):
    return {"hook_event_name": "PostToolUse", "tool_name": "Workflow", "tool_input": tool_input,
            "effort": {"level": "high"},
            "tool_response": {"status": "async_launched", "runId": run_id, "taskId": "t-" + run_id}}


def stop_payload(background=(), stop_hook_active=False):
    return {"hook_event_name": "Stop", "stop_hook_active": stop_hook_active, "effort": {"level": "medium"},
            "background_tasks": list(background)}


# ---------------------------------------------------------------- a Workflow's pins
def test_haiku_effort_mismatch_row_says_none():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "hz", "model": "opus", "effort": "low"}]}}), "--launch")
    e.plant_run("wf_proof-1", "completed", [("hz", "hz1", "opus", "claude-haiku-4-5", None)])
    msg = e.run(stop_payload(), "--complete")
    assert msg == "⚠ hz ran haiku-4-5 · none, asked opus · low", msg


def test_dispatch_omitted_pins_show_unknown():
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "k1", "model": "opus", "effort": "low", "kind": "reviewer"},
                                                    {"label": "k2", "kind": "reviewer"}]}}),
                "--launch")
    assert msg.splitlines()[0] == f"▶ 2 agents · {OPUS} low: k1", msg
    assert cells(msg, "k1") == ["k1", OPUS, "low"], msg
    assert "high" not in msg, msg  # the session's level is never shown for a pin the engine will refuse


def test_a_one_group_launch_is_one_line_naming_model_effort_and_task_only():
    """The launch message reaches the owner with a prefix on every line: model, effort and task, one line per
    model/effort group, with no agent type, no engine script name and no `tools` line."""
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "ul-m11", "model": "sonnet", "effort": "high",
                                                     "agentType": "lane-author", "shape": "author"},
                                                    {"label": "ul-c8", "model": "sonnet", "effort": "high",
                                                     "agentType": "lane-author", "shape": "author"}]}}),
                "--launch")
    assert msg == f"▶ 2 agents · {SONNET} high: ul-m11, ul-c8", msg
    assert "tools " not in msg and "lane-author" not in msg and "dispatch" not in msg, msg


def test_a_two_group_launch_adds_one_line_per_extra_group():
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "a", "model": "sonnet", "effort": "high"},
                                                    {"label": "b", "model": "haiku45", "effort": "low"}]}}),
                "--launch")
    assert msg == f"▶ 2 agents · {SONNET} high: a\n  haiku-4-5 none: b", msg


def test_dispatch_jobs_rows():
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "j1", "model": "haiku45", "effort": "low", "agentType": "Explore"}]}}),
                "--launch")
    assert cells(msg, "j1") == ["j1", "haiku-4-5", "none"], msg


def test_dispatch_job_row_names_no_agent_type_for_its_kind():
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "r1", "model": "haiku45", "effort": "low", "kind": "reviewer"},
                                                    {"label": "w1", "model": "haiku45", "effort": "low", "kind": "author"}]}}),
                "--launch")
    assert msg == "▶ 2 agents · haiku-4-5 none: r1, w1", msg


def test_inline_script_literal_pins():
    """Live 2026-10-19 (cwe-review-fixes): an inline script pinned its one job in literal agent()
    options, its worktree agent had not started inside the launch wait, and the table printed only
    'agents listed as they start'. Literal pins are known at launch, so they print as rows."""
    e = Env()
    script = "export const meta = {name:'p'}\nconst r = await agent('go', {label: 'x1', model: 'opus', effort: 'high', agentType: 'Explore'})"
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert msg == f"▶ 1 agent · {OPUS} high: x1", msg
    assert cells(msg, "x1") == ["x1", OPUS, "high"], msg


def test_inline_script_job_table_literals():
    """A JOBS array of literal {label, model, effort} objects read through agent(j.prompt, {label:
    j.label, ...}) prints one row per job; a computed label or a template prompt before the pins
    adds none."""
    e = Env()
    script = ("export const meta = {name:'w'}\n"
              "const JOBS = [\n { label: 'a1', model: 'opus', effort: 'medium', prompt: `x ${C}` },\n"
              " { label: 'a2', model: 'sonnet', effort: 'high', prompt: `y` },\n]\n"
              "await parallel(JOBS.map(j => () => agent(j.prompt, { label: j.label, model: j.model, effort: j.effort })))\n"
              "await agent('z', { label: 'k:' + n, model: 'opus', effort: 'low' })")
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert msg.splitlines()[0] == f"▶ 2 agents · {OPUS} medium: a1" and f"{SONNET} high: a2" in msg, msg
    assert cells(msg, "a1")[1:3] == [OPUS, "medium"] and cells(msg, "a2")[2] == "high", msg
    assert "k:" not in msg, msg


def test_workflow_versions_come_from_the_journal():
    """Claude Code's own per-agent resolution: `opus` ran as claude-opus-5-5 in this session."""
    e = Env()
    e.plant_run("wf_proof-1", "running", [("review:v1", "va1", "opus", "claude-opus-5-5", "low", "Explore")])
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "v1", "model": "opus", "effort": "low", "agentType": "Explore"}]}}), "--launch")
    assert cells(msg, "review:v1") == ["review:v1", "opus-5-5", "low"], msg
    assert cells(msg, "v1") == [], "a started job must not print twice: " + msg


def test_model_without_effort_param_shows_none_at_launch_never_pending():
    """Live 2026-09-22: haiku agents printed `pending` — haiku takes no effort setting (registry
    effortParam: false), so its effort is `none` from the moment it starts."""
    e = Env()
    e.plant_run("wf_proof-1", "running", [("hk%d" % i, "hk%d" % i, "haiku45", None, None, "Explore") for i in range(2)])
    msg = e.run(workflow_payload({"script": "export const meta={name:'x'}"}), "--launch")
    assert cells(msg, "hk0") == ["hk0", "haiku-4-5", "none"] and "pending" not in msg, msg


def test_template_labels_take_the_scripts_only_literal_effort_and_one_answer_versions_all():
    """Live 2026-09-22 (bench-wave1-audit): 7 agents from one agent() call with template labels and
    `effort: 'low'`; 1 had answered, so the table read `opus-5-5 · low` for it and `opus · pending`
    for the other 6. The declared effort and the pin's resolved version apply to every agent."""
    e = Env()
    labels = ["audit:%s:%s" % (p, l) for p in "ADF" for l in ("robustness", "design")] + ["audit:E:instruments"]
    e.plant_run("wf_proof-1", "running", [(labels[0], "au0", "opus", "claude-opus-5-5", "low")] +
                [(lb, "au%d" % i, "opus", None, None) for i, lb in enumerate(labels[1:], 1)])
    script = ("export const meta={name:'bench-wave1-audit'}\n"
              "const out = await parallel(JOBS.map(j => () => agent(j.prompt,\n"
              "  { label: `audit:${j.part}:${j.lens}`, model: 'opus', effort: 'low', agentType: 'general-purpose' })))")
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert msg == "▶ 7 started · opus-5-5 low: " + ", ".join(labels), msg


def test_table_driven_efforts_never_print_pending():
    """Live 2026-09-23 (bench-wave3-fix-and-k-audit): labels built as `'audit:K:' + l.lens` with
    effort read from a LENSES table; two agents had not answered, and their rows read `pending`.
    An unanswered agent without an exact pin shows the efforts the script declares."""
    e = Env()
    e.plant_run("wf_proof-1", "running", [("fix:C7", "fx7", "opus", "claude-opus-5-5", "medium"),
                                          ("audit:K:doctrine", "akd", "opus", None, None),
                                          ("fix:C9", "fx9", "opus", None, None)])
    script = ("export const meta={name:'bench-wave3'}\n"
              "const LENSES = [{ lens: 'robustness', effort: 'low' }, { lens: 'claims', effort: 'medium' }]\n"
              "await parallel(LENSES.map(l => () => agent('x', { label: 'audit:K:' + l.lens, model: 'opus', effort: l.effort })))\n"
              "await parallel(FIXES.map(j => () => agent('x', { label: j.label, model: 'opus', effort: 'medium' })))")
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert "pending" not in msg, msg
    assert cells(msg, "fix:C9")[2] == "low|medium" and cells(msg, "audit:K:doctrine")[2] == "low|medium", msg
    assert cells(msg, "fix:C7")[1:3] == ["opus-5-5", "medium"], msg
    # Once the late agents answer, the next Stop reports their recorded effort.
    e.plant_run("wf_proof-1", "running", [("audit:K:doctrine", "akd", "opus", "claude-opus-5-5", "low"),
                                          ("fix:C9", "fx9", "opus", "claude-opus-5-5", "medium")])
    msg = e.run(stop_payload([{"id": "t-wf_proof-1", "type": "workflow", "status": "running"}]), "--complete")
    assert cells(msg, "audit:K:doctrine")[2] == "low" and cells(msg, "fix:C9")[2] == "medium", msg


def test_bespoke_script_lists_every_started_agent_then_the_late_ones():
    """Regression, live 2026-09-22: a bespoke script with 2 agent() call sites started 6 agents;
    the launch table printed the 2 call sites as agents, labels 'unresolved', one effort '?'."""
    e = Env()
    early = [("exec:%s" % p, "ea%d" % i, "opus", "claude-opus-5-5", "medium") for i, p in enumerate("ADEF")]
    late = [("plc:r2a", "eb1", "opus", None, None), ("plc:r2b", "eb2", "opus", None, None)]
    e.plant_run("wf_proof-1", "running", early + late)
    script = "export const meta={name:'bench-wave1'}\nfor (const p of parts) await agent(p.prompt, {label: p.label, model: 'opus', effort: p.eff})"
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert msg.splitlines()[0] == "▶ 6 started · opus-5-5 medium: exec:A, exec:D, exec:E, exec:F", msg
    assert [cells(msg, "exec:%s" % p) for p in "ADEF"] == [["exec:%s" % p, "opus-5-5", "medium"] for p in "ADEF"], msg
    assert cells(msg, "plc:r2a") == ["plc:r2a", "opus-5-5", "?"], msg
    assert msg == ("▶ 6 started · opus-5-5 medium: exec:A, exec:D, exec:E, exec:F\n"
                   "  opus-5-5 ?: plc:r2a, plc:r2b"), msg
    msg = e.run(stop_payload(), "--complete")
    assert "▶" not in msg and _block(msg), "nothing new until the unsettled agents respond: " + msg
    e.plant_run("wf_proof-1", "running", [("plc:r2a", "eb1", "opus", "claude-opus-5-5", "low"),
                                         ("plc:r2b", "eb2", "opus", "claude-opus-5-5", "low")])
    msg = e.run(stop_payload(), "--complete")
    assert msg.split("\n\n")[0] == "▶ update · opus-5-5 low: plc:r2a, plc:r2b", msg
    assert cells(msg, "plc:r2a") == ["plc:r2a", "opus-5-5", "low"], msg
    msg = e.run(stop_payload(), "--complete")
    assert "▶" not in msg and _block(msg), "reported agents must not repeat: " + msg


def test_a_run_that_ended_before_the_stop_prints_no_start_update():
    """Regression: review-fanout started merge, fold and verify after its launch table and
    the run ended before the next Stop. That Stop printed `▶ review-fanout · update` for agents no longer
    running, which the owner read as a live status. A finished run reports contradictions only."""
    e = Env()
    early = [("seat:a", "ea1", "opus", "claude-opus-5-5", "high")]
    late = [("review:merge", "eb1", "opus", None, None), ("review:fold", "eb2", "opus", None, None)]
    e.plant_run("wf_proof-1", "running", early + late)
    script = "export const meta={name:'review-fanout'}\nfor (const p of parts) await agent(p.prompt, {label: p.label, model: 'opus', effort: p.eff})"
    e.run(workflow_payload({"script": script}), "--launch")
    msg = e.run(stop_payload(), "--complete")
    assert "▶" not in msg and _block(msg), "nothing new until the late agents respond: " + msg
    e.plant_run("wf_proof-1", "completed", [("review:merge", "eb1", "opus", "claude-opus-5-5", "low"),
                                            ("review:fold", "eb2", "opus", "claude-opus-5-5", "low")])
    msg = e.run(stop_payload(), "--complete")
    assert "▶" not in msg and "update" not in msg, "a finished run announced its late agents as if starting: " + msg
    assert "still running" not in msg, msg
    assert e.pending() == [], e.pending()


def test_a_run_still_going_keeps_its_start_update():
    """The counterpart: the same late agents on a run that has not ended are announced, as before."""
    e = Env()
    late = [("review:merge", "eb1", "opus", None, None)]
    e.plant_run("wf_proof-1", "running", [("seat:a", "ea1", "opus", "claude-opus-5-5", "high")] + late)
    script = "export const meta={name:'review-fanout'}\nfor (const p of parts) await agent(p.prompt, {label: p.label, model: 'opus', effort: p.eff})"
    e.run(workflow_payload({"script": script}), "--launch")
    msg = e.run(stop_payload(), "--complete")
    assert "▶" not in msg and _block(msg), "nothing new until the late agent responds: " + msg
    e.plant_run("wf_proof-1", "running", [("review:merge", "eb1", "opus", "claude-opus-5-5", "low")])
    msg = e.run(stop_payload(), "--complete")
    assert msg.split("\n\n")[0] == "▶ update · opus-5-5 low: review:merge", msg


def test_long_model_ids_are_shortened():
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "l", "model": "claude-opus-5-5[1m]", "effort": "low"}]}}), "--launch")
    assert cells(msg, "l") == ["l", "opus-5-5", "low"], msg


def test_inline_script_computed_pins_are_unresolved():
    e = Env()
    script = "export const meta = {name:'p'}\nawait agent(p, {label: 'y1', model: pick(role), effort: eff})"
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert msg == "▶ 0 started — the script computes its pins; each agent's row prints when it starts", msg


def test_stop_with_nothing_pending_is_silent():
    assert Env().run(stop_payload(), "--complete") == ""


def test_stop_prints_served_rows_and_flags_mismatch():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "ok1", "model": "haiku45", "effort": "low"},
                                              {"label": "bad1", "model": "opus", "effort": "high"}]}}), "--launch")
    e.plant_run("wf_proof-1", "completed", [("ok1", "aa1", "haiku", "claude-haiku-4-5", "low"),
                                           ("bad1", "aa2", "opus", "claude-sonnet-5", "medium")])
    msg = e.run(stop_payload(), "--complete")
    assert msg == "⚠ bad1 ran sonnet-5 · medium, asked opus · high", msg
    assert e.pending() == []


def test_stop_missing_recorded_effort_says_not_recorded():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "ne", "model": "haiku45", "effort": "low"}]}}), "--launch")
    e.plant_run("wf_proof-1", "completed", [("ne", "ab1", "haiku", "claude-haiku-4-5", None)])
    msg = e.run(stop_payload(), "--complete")
    assert msg == "", "a model that takes no effort is not a mismatch: " + msg


def test_stop_running_workflow_stays_pending():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "j1", "model": "haiku45", "effort": "low"}]}}), "--launch")
    e.plant_run("wf_proof-1", "running", [("j1", "ac1", "haiku", "claude-haiku-4-5", "low")])
    msg = e.run(stop_payload([{"id": "t-wf_proof-1", "type": "workflow", "status": "running"}]), "--complete")
    assert msg.startswith("⏳ still running · 1") and len(e.pending()) == 1, (msg, e.pending())


def test_lens_omitted_effort_is_unknown_not_the_session_level():
    """No engine fills an omitted effort (it refuses the job), so the row shows `?`, never the session's level."""
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/any_lens_engine.js",
                                  "args": {"lenses": [{"key": "lz", "model": "sonnet", "agentType": "Explore"}]}},
                                 run_id="wf_proof-2"), "--launch")
    assert "high" not in msg, msg


def test_run_file_still_being_written_stays_pending():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "pw", "model": "haiku45", "effort": "low"}]}}), "--launch")
    e.plant_run("wf_proof-1", "completed", [("pw", "pw1", "haiku", "claude-haiku-4-5", None)])
    with open(os.path.join(e.session, "workflows", "wf_proof-1.json"), "w") as fh:
        fh.write('{"runId": "wf_proof-1", "sta')
    msg = e.run(stop_payload(), "--complete")
    assert "unreadable" not in msg and len(e.pending()) == 1, (msg, e.pending())


def _handback_transcript(e, aid, tool="SubagentHandback"):
    """A subagent transcript the way this client records a finished one: the last assistant row is the handback
    tool call with no stop_reason, never an end_turn row."""
    os.makedirs(os.path.join(e.session, "subagents"), exist_ok=True)
    with open(os.path.join(e.session, "subagents", "agent-%s.jsonl" % aid), "w") as fh:
        fh.write(json.dumps({"type": "assistant", "effort": "medium",
                             "message": {"id": "m1", "model": "claude-haiku-4-5", "stop_reason": None,
                                         "content": [{"type": "tool_use", "name": tool, "input": {}}]}}) + "\n")


def _block(msg):
    """The still-running block's lines ([] when absent); it is always the message's last block."""
    lines = msg.split("\n\n")[-1].splitlines() if msg else []
    return lines if lines and lines[0].startswith("⏳ still running") else []


def test_running_workflow_prints_one_line_with_pins_and_elapsed():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "r1", "model": "haiku45", "effort": "low"},
                                              {"label": "r2", "model": "haiku45", "effort": "low"},
                                              {"label": "r3", "model": "sonnet", "effort": "medium"}]}}), "--launch")
    _age(e, 7 * 60 + 5)
    block = _block(e.run(stop_payload(), "--complete"))
    assert block[:1] == ["⏳ still running · 1"] and len(block) == 2, block
    assert "3 agents" in block[1] and "haiku-4-5 · low ×2" in block[1] and f"{SONNET} · medium ×1" in block[1] \
        and block[1].endswith(" · 7m"), block


def test_launch_output_never_carries_the_running_block():
    e = Env()
    msg = e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                                  "args": {"jobs": [{"label": "l1", "model": "haiku45", "effort": "low"}]}}), "--launch")
    assert "still running" not in msg, msg


def _plant_cachestat(e, body):
    with open(os.path.join(e.root, "cc-cachestat-%s.json" % SID), "w", encoding="utf-8") as fh:
        fh.write(body)


def _running_workflow(e):
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "j1", "model": "haiku45", "effort": "low"}]}}), "--launch")
    e.plant_run("wf_proof-1", "running", [("j1", "ac1", "haiku", "claude-haiku-4-5", "low")])
    return e.run(stop_payload([{"id": "t-wf_proof-1", "type": "workflow", "status": "running"}]), "--complete")


def test_still_running_header_shows_session_context_size():
    e = Env()
    _plant_cachestat(e, json.dumps({"last": "2023:248065:2", "context_pct": 25}))
    msg = _running_workflow(e)
    assert msg.startswith("⏳ still running · 1 · ctx 250k (25%)\n"), msg


def test_still_running_header_omits_context_when_the_gauge_is_absent_or_unreadable():
    e = Env()
    assert _running_workflow(e).startswith("⏳ still running · 1\n")
    _plant_cachestat(e, "{not json")
    assert _running_workflow(e).startswith("⏳ still running · 1\n")


def test_nothing_running_prints_no_context_line():
    e = Env()
    _plant_cachestat(e, json.dumps({"last": "2023:248065:2", "context_pct": 25}))
    assert e.run(stop_payload(), "--complete") == ""


def _init_row(sid, cwd):
    return {"type": "system", "subtype": "init", "cwd": cwd, "session_id": sid, "tools": ["Read"]}


def _usage_row(tokens, uid):
    return {"type": "assistant", "timestamp": "2026-11-18T17:43:00.000Z", "uuid": uid,
            "message": {"id": "msg_" + uid, "type": "message", "role": "assistant", "model": "probe-model",
                        "usage": {"input_tokens": tokens, "cache_creation_input_tokens": 0,
                                  "cache_read_input_tokens": 0, "output_tokens": 175}, "content": []}}


def _boundary_row(uid):
    return {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
            "timestamp": "2026-11-02T04:29:55.810Z", "uuid": uid,
            "compactMetadata": {"trigger": "auto", "preTokens": 218812, "durationMs": 29778}}


def _write_rows(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


def test_running_workflow_shows_its_agents_context_and_compactions():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "j1", "model": "haiku45", "effort": "low"},
                                              {"label": "j2", "model": "haiku45", "effort": "low"}]}}), "--launch")
    e.plant_run("wf_proof-1", "running", [("j1", "ag1", "haiku", "claude-haiku-4-5", "low"),
                                          ("j2", "ag2", "haiku", "claude-haiku-4-5", "low")])
    run_dir = os.path.join(e.session, "subagents", "workflows", "wf_proof-1")
    _write_rows(os.path.join(run_dir, "agent-ag1.jsonl"), [_usage_row(120000, "a1"), _boundary_row("b1")])
    _write_rows(os.path.join(run_dir, "agent-ag2.jsonl"), [_usage_row(210000, "a2")])
    msg = e.run(stop_payload([{"id": "t-wf_proof-1", "type": "workflow", "status": "running"}]), "--complete")
    line = next(l for l in msg.splitlines() if "agents" in l)
    # The Workflow panel already shows each agent's context; the line adds only what the panel lacks.
    assert line.endswith(" · <1m · 1 compaction") and "ctx" not in line, line


def _projects_root_in(env, plan=None):
    """dispatch_table._projects_root(plan) in a child whose environment is `env` plus the proof's."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import dispatch_table as d; "
            "print(d._projects_root(sys.argv[2] or None))")
    base = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CLAUDE_PROJECTS_ROOT")}
    out = subprocess.run([sys.executable, "-c", code, os.path.join(CLAUDE_DIR, "hooks"), plan or ""],
                         capture_output=True, text=True, env=dict(base, **env))
    assert out.returncode == 0, out.stderr[-500:]
    return os.path.normcase(os.path.normpath(out.stdout.strip()))


def test_own_transcript_root_follows_the_sessions_config_dir():
    """A host session on a second login writes its own transcript under that login's projects dir."""
    root = tempfile.mkdtemp(prefix="dispatch_table_login_")
    login = os.path.join(root, "second-login")
    want = os.path.normcase(os.path.normpath(os.path.join(login, "projects")))
    assert _projects_root_in({"CLAUDE_CONFIG_DIR": login}) == want, "own root follows CLAUDE_CONFIG_DIR"
    override = os.path.join(root, "override")
    got = _projects_root_in({"CLAUDE_CONFIG_DIR": login, "CLAUDE_PROJECTS_ROOT": override})
    assert got == os.path.normcase(os.path.normpath(override)), ("CLAUDE_PROJECTS_ROOT still overrides", got)
    default = os.path.normcase(os.path.normpath(os.path.expanduser("~/.claude/projects")))
    got = _projects_root_in({"HARNESS_DT_TEST_HOME": os.path.expanduser("~"),
                             "CLAUDE_CONFIG_DIR": "$HARNESS_DT_TEST_HOME/.claude/"})
    assert got == default, ("a $VAR spelling of the default login is the default root", got)


def _probe_env(code, **env):
    full = {k: v for k, v in os.environ.items() if k not in ("SIDECAR_DISPATCH_OWNER", "CLAUDE_CODE_SESSION_ID")}
    full.update(env)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=full,
                          stdin=subprocess.DEVNULL).stdout.strip().splitlines()[-1:]


def test_a_launch_inside_a_bench_owned_tree_is_not_the_sessions_dispatch():
    """A bench daemon tracks the judge and arm seats it launches; registering them in the session that
    started the daemon left Stop blocking on seats no watcher of that session can keep covered."""
    code = ("import sys; sys.path.insert(0, %r); import launch_checks as c; print(c.tracking_session())"
            % os.path.join(CLAUDE_DIR, "tools"))
    assert _probe_env(code, CLAUDE_CODE_SESSION_ID=SID) == [SID]
    assert _probe_env(code, CLAUDE_CODE_SESSION_ID=SID, SIDECAR_DISPATCH_OWNER="bench") == ["None"]


def test_table_groups_by_model_effort_and_plan_and_prints_no_plan_it_lacks():
    import dispatch_table as dt
    rows = [("a", "opus-5-5", "medium", "anthropic-secondary"), ("b", "opus-5-5", "medium", "anthropic"),
            ("c", "opus-5-5", "medium", None), ("d", "opus-5-5", "medium", "anthropic-secondary")]
    assert dt._table("4 agents", rows) == ("▶ 4 agents · opus-5-5 medium anthropic-secondary: a, d\n"
                                             "  opus-5-5 medium anthropic: b\n  opus-5-5 medium: c")


def test_a_workflow_launch_line_names_the_session_plan_and_none_when_it_is_unknown():
    jobs = {"jobs": [{"label": "a", "model": "sonnet", "effort": "high"}]}
    call = {"scriptPath": ".claude/workflows/dispatch.js", "args": jobs}
    assert Env().on_plan("anthropic-secondary").run(workflow_payload(call), "--launch") == \
        f"▶ 1 agent · {SONNET} high anthropic-secondary: a"
    assert Env().run(workflow_payload(call), "--launch") == f"▶ 1 agent · {SONNET} high: a"


def test_a_start_update_line_names_the_session_plan():
    e = Env().on_plan("anthropic-secondary")
    e.plant_run("wf_proof-1", "running", [("seat:a", "ea1", "opus", "claude-opus-5-5", "high"),
                                         ("review:merge", "eb1", "opus", None, None)])
    script = "export const meta={name:'review-fanout'}\nfor (const p of parts) await agent(p.prompt, {label: p.label, model: 'opus', effort: p.eff})"
    e.run(workflow_payload({"script": script}), "--launch")
    e.plant_run("wf_proof-1", "running", [("review:merge", "eb1", "opus", "claude-opus-5-5", "low")])
    msg = e.run(stop_payload(), "--complete")
    assert msg.split("\n\n")[0] == "▶ update · opus-5-5 low anthropic-secondary: review:merge", msg


def _age(e, seconds):
    rows = job_state.json_rows(e.index())
    with open(e.index(), "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(dict(row, at=time.time() - seconds) if row.get("open") else row) + "\n" for row in rows)


def _launched(e, **line):
    """A Workflow launch whose index line then carries `line`'s fields."""
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js",
                            "args": {"jobs": [{"label": "j1", "model": "haiku45", "effort": "low"}]}}), "--launch")
    with open(e.index(), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"open": "workflow", "at": time.time(), **line}) + "\n" if line else "")


def test_a_workflow_launch_writes_its_index_line():
    e = Env()
    e.run(workflow_payload({"scriptPath": ".claude/workflows/dispatch.js", "args": {"jobsFile": "native.args.json"}}), "--launch")
    line, = e.pending()
    assert (line["open"], line["id"], line["task"]) == ("workflow", "wf_proof-1", "t-wf_proof-1"), line
    assert os.path.normpath(line["file"]) == os.path.normpath(os.path.join(PROJECT, "native.args.json")), line


def test_a_launch_from_a_jobs_file_names_it_after_the_launch_hook_read_it():
    e = Env()
    e.run(workflow_payload({"scriptPath": "dispatch.js", "args": {"jobs": [], "__jobsFile": "native.args.json"}}), "--launch")
    assert os.path.basename(e.pending()[0].get("file") or "") == "native.args.json", e.pending()


def test_a_run_file_holding_an_undecodable_byte_is_an_ended_run():
    e = Env()
    _launched(e)
    e.plant_run("wf_proof-1", "completed", [("j1", "aa2", "opus", "claude-sonnet-5", "medium")])
    host = os.path.join(e.session, "workflows", "wf_proof-1.json")
    raw = open(host, "rb").read()
    open(host, "wb").write(raw.replace(b'"logs": []', b'"logs": ["caf\xc3"]'))
    e.run(stop_payload(), "--complete")
    assert e.pending() == []


def test_a_run_silent_for_a_day_is_reported_once_and_dropped():
    e = Env()
    _launched(e)
    _age(e, 25 * 3600)
    msg = e.run(stop_payload(), "--complete")
    assert msg == "⚠ workflow wf_proof-1: no completion after 24 h" and e.pending() == [], (msg, e.pending())


def test_one_unreadable_job_does_not_hide_the_others():
    e = Env()
    _launched(e, id="wf_bad", dir=os.path.join(e.root, "none"), name="bad", asked=["not-a-dict"])
    block = _block(e.run(stop_payload(), "--complete"))
    assert block[:1] == ["⏳ still running · 2"] and len(block) == 3, block
    assert "haiku-4-5 · low ×1" in block[1] and "unreadable" in block[2], block


def test_unresolvable_pins_still_print_the_launch_table():
    """`?` reaches the registry lookup; an UnknownModel must never cost the table."""
    e = Env()
    script = "export const meta={name:'q'}\nawait agent(p, {label: 'q1', model: pick(r), effort: 'low'})"
    e.plant_run("wf_proof-1", "running", [("q1", "q1a", "?", None, None)])
    msg = e.run(workflow_payload({"script": script}), "--launch")
    assert cells(msg, "q1") == ["q1", "?", "low"], msg


def test_the_registered_command_runs():
    e = Env()
    assert e.run(stop_payload(), "--complete", real=True) == ""


# ---------------------------------------------------------------- a sidecar at a Stop
SHELL = {"id": "b1", "type": "shell", "description": "unit tests", "command": "python3 -m pytest tests"}


def stop(plant, **payload):
    """(the owner's text, the block reason) of one Stop of the planted session."""
    body = emitted({**stop_payload(), "session_id": PLANT_SID, "transcript_path": os.path.join(plant.root, "t.jsonl"),
                    **payload}, "--complete", dict(os.environ, CC_CACHESTAT_DIR=plant.root))
    assert (body.get("decision") == "block") == bool(body.get("reason")), body
    return body.get("systemMessage", ""), body.get("reason", "")


def test_a_running_job_line_names_what_was_asked_and_nothing_else():
    with JobPlant() as plant:
        plant.fanout({"label": "a"}, {"label": "q"}, {"label": "chain"})
        for label, ago in (("a", 2 * 3600 + 5 * 60), ("chain", 180)):
            with mock.patch.dict(os.environ, {"SIDECAR_FANOUT_ID": "F1"}):
                job_state.open_run(PLANT_SID, "L-" + label, plant.record(label), label=label, model="opus", effort="high",
                                   plan="anthropic")
            plant.start(label, ago=ago)
        plant.wait_line(labels=["a", "q", "chain"])
        text, reason = stop(plant)
        assert text.splitlines()[1:] == ["  %s · high · anthropic · a · 2h05m" % OPUS, "  model-one · ? · anthropic · q · queued",
                                         "  %s · high · anthropic · chain · 3m" % OPUS], text
        assert text.startswith("⏳ still running · 3") and not reason, (text, reason)


def test_a_job_its_fan_out_holds_shows_what_it_waits_for_and_no_run_time():
    with JobPlant() as plant:
        plant.fanout({"label": "a"})
        plant.row("a", hold="held until plan go resets")
        text, _ = stop(plant)
        assert text.splitlines()[1].endswith(" · a · waiting: held until plan go resets"), text


def test_a_stop_while_the_fan_out_holds_a_job_keeps_it_in_sight():
    """A usage limit ends an attempt; the fan-out starts the job again at the plan's reset, any number of times."""
    with JobPlant() as plant:
        plant.fanout({"label": "a"})
        plant.start("a", ago=7200)
        plant.wait_line(labels=["a"])
        for attempt in (1, 2):
            plant.end("a", 10, ago=3600, attempt=attempt, final=False)
            plant.row("a", hold="until the reset")
            text, reason = stop(plant)
            assert "still running · 1" in text and not reason, (attempt, text, reason)
            plant.next_attempt("a", attempt + 1)
            plant.start("a", attempt=attempt + 1)
            assert [job.state for job in plant.jobs()] == ["running"], (attempt, plant.jobs())
        plant.end("a", 0, attempt=3)
        _hook_state.update_json_locked(_hook_state.state_path(PLANT_SID), lambda state: state.pop("sidecar_watchers"))
        _, reason = stop(plant)
        assert "DONE a exit=0" in reason and plant.jobs() == [], (reason, "over once nothing will start it")


def after_a_call(plant):
    """What the owner reads after one Bash call of the planted session."""
    import post_edit_dispatch
    out = post_edit_dispatch.dispatch({"tool_name": "Bash", "session_id": plant.session,
                                       "tool_input": {"command": "git status"}})[1]
    return json.loads(out).get("systemMessage", "") if out else ""


def test_a_launch_is_shown_once_after_the_next_call_unless_a_stop_listed_it():
    with JobPlant() as plant:
        assert after_a_call(plant) == ""
        plant.fanout({"label": "a"}, {"label": "b"})
        plant.direct("c", model="model-two", effort="low", plan="go")
        first = after_a_call(plant)
        assert first.startswith("▶ 3 sidecars · ") and "a, b" in first and "model-two low go: c" in first, first
        assert after_a_call(plant) == "", "one launch is news once"
        plant.direct("d")
        plant.start("d")
        assert "d" in stop(plant)[0]
        assert after_a_call(plant) == "", "the running block named it"


def test_a_running_line_ends_on_the_childs_context_and_compactions():
    init = _init_row("c0ffee00-0000-0000-0000-000000000001", "C:\\Proof\\Project")
    own = [_usage_row(300000, "t1"), _boundary_row("b1"), _usage_row(90000, "t2"), _boundary_row("b2"), _usage_row(376015, "t3")]
    for stream, transcript, tail in (([init, _usage_row(0, "s1")], own, " · ctx 376k · 2 compactions"),
                                     ([init, _usage_row(182000, "s1")], None, " · ctx 182k"),
                                     ([{"type": "system", "subtype": "hook_started"}], None, " · 1m")):
        with JobPlant() as plant:
            plant.direct("a", plan="anthropic")
            plant.start("a")
            plant.stream("a", stream)
            projects = os.path.join(plant.root, "projects")
            if transcript:
                _write_rows(os.path.join(projects, "C--Proof-Project", init["session_id"] + ".jsonl"), transcript)
            with mock.patch.object(model_registry, "transport_projects_root", lambda plan: projects):
                text, _ = stop(plant)
            assert text.endswith(tail), text


def test_a_running_job_nothing_waits_on_blocks_and_names_the_call_that_waits():
    wait = "sidecar_fanout.py --wait-on"
    rows = {  # name: (plant the waits, the payload, the call the reason names or None)
        "no wait": (lambda plant: None, {}, wait),
        "a wait on another label": (lambda plant: plant.wait_line(labels=["z"]), {}, wait),
        "a dead session wait": (lambda plant: plant.wait_line(session=True, alive=False), {}, wait),
        "its own wait": (lambda plant: plant.wait_line(labels=["a"]), {}, None),
        "a session wait": (lambda plant: plant.wait_line(session=True), {}, None),
        "a wake on its way": (lambda plant: watch_records.mark_inflight(), {}, None),
        "a stop already held": (lambda plant: None, {"stop_hook_active": True}, None),
        "a job of another folder too": (lambda plant: (plant.direct("d"), plant.start("d")), {}, WATCH_COMMAND),
    }
    for name, (act, payload, call) in rows.items():
        with JobPlant() as plant:
            plant.fanout({"label": "a"})
            plant.start("a")
            act(plant)
            text, reason = stop(plant, **payload)
            assert (call in reason if call else not reason), (name, reason)
            assert "· a ·" in text, (name, text)


def test_an_in_flight_wake_covers_one_stop():
    with JobPlant() as plant:
        plant.fanout({"label": "a"})
        plant.start("a")
        watch_records.mark_inflight()
        assert not stop(plant)[1]
        assert "--wait-on" in stop(plant)[1]


def test_an_end_nothing_told_the_session_of_blocks_once():
    rows = {  # name: (how the job ends, the head the reason holds, whether the owner is warned)
        "clean": (lambda plant: plant.end("a"), "DONE a exit=0", False),
        "failed": (lambda plant: plant.end("a", 3), "DONE a exit=3", True),
        "refused": (lambda plant: plant.end("a", 15, ran=False, reason="paid already"), "ENDED a exit=15 paid already", True),
        "died": (lambda plant: plant.start("a", alive=False), "DIED a", True),
        "deleted": (lambda plant: os.rename(plant.out, plant.out + "-gone"), "GONE a", True),
    }
    for name, (act, head, warned) in rows.items():
        with JobPlant() as plant:
            plant.fanout({"label": "a"}, alive=False)
            plant.start("a")
            act(plant)
            text, reason = stop(plant, stop_hook_active=True)
            assert reason.count(head) == 1, (name, reason)
            assert ("⚠ " + head in text) == warned, (name, text)
            assert stop(plant) == ("", "") and not plant.jobs(), (name, "told twice, or left open")


def test_a_stop_that_tells_a_death_names_what_still_runs():
    import reap
    with JobPlant() as plant:
        plant.direct("a")
        plant.start("a", alive=False)
        with mock.patch.object(reap, "process_table", lambda: {4242: object()}), \
                mock.patch.object(reap, "launch_census", lambda table: {"L-a": [4242]}), \
                mock.patch.object(reap, "is_server_image", lambda row: False):
            _, reason = stop(plant)
    assert "DIED a" in reason and "4242" in reason, reason


def test_a_job_one_stop_could_not_read_is_read_at_the_next():
    with JobPlant() as plant:
        plant.direct("a")
        plant.end("a", 3)
        with mock.patch.object(watch_records, "end_news", side_effect=OSError("busy")):
            _, first = stop(plant)
        _, second = stop(plant)
    assert not first and "a exit=3" in second, (first, second)


def test_an_end_the_session_knows_of_never_blocks():

    def told(plant):
        job_state.tell(PLANT_SID, [job_state.end_key(plant.job("a"))])
    rows = {
        "a wait told it": lambda plant: (plant.end("a", 1), told(plant)),
        "the session read it itself": lambda plant: (plant.end("a", 1), job_state.heard(PLANT_SID, plant.record("a"))),
        "the session stopped it": lambda plant: (plant.start("a", alive=False), job_state.append(PLANT_SID, {"stopped": "L-a"})),
    }
    for name, act in rows.items():
        with JobPlant() as plant:
            plant.fanout({"label": "a"}, alive=False)
            plant.start("a")
            act(plant)
            assert stop(plant) == ("", "") and not plant.jobs(), name
    with JobPlant() as plant:
        plant.direct("a", detached=False)
        plant.start("a")
        plant.end("a", 1)
        assert stop(plant) == ("", "") and not plant.jobs(), "its caller waited for it"
    with JobPlant() as plant:
        plant.fanout({"label": "a"}, alive=False)
        plant.end("a", 1)
        plant.wait_line(labels=["a"])
        assert not stop(plant)[1] and plant.jobs(), "a live wait has it, so its line stays open until it is told"
        assert watch_records.end_news(plant.job("a"), [])[0].key not in job_state.book(PLANT_SID).told


def test_a_launch_refused_in_its_own_call_is_no_news():
    """2026-12-22: a label ran three times, and a Stop 40 minutes later printed the last refusal twice, since both
    refused calls' entries took the one ledger row of that label. A refusal has no index line: its caller has the code."""
    with JobPlant() as plant:
        plant.direct("again")
        plant.start("again")
        plant.end("again")
        plant.end("refused", 15, ran=False, reason="paid already")
        assert stop(plant)[1].count("again exit=") == 1
        assert stop(plant) == ("", "")


def test_a_group_with_a_running_member_holds_its_clean_end():
    with JobPlant() as plant:
        plant.fanout({"label": "a"}, {"label": "b"})
        plant.start("a")
        plant.start("b")
        plant.end("a")
        text, reason = stop(plant)
        assert "DONE a" not in reason and "· b ·" in text and "· a ·" not in text, (text, reason)
        plant.end("b")
        plant.fanout({"label": "a"}, {"label": "b"}, alive=False, index=False)
        reason = stop(plant)[1]
        assert "DONE a exit=0" in reason and "DONE b exit=0" in reason, reason


def _record(plant, **fields):
    with open(plant.record("a"), "w", encoding="utf-8") as fh:
        json.dump({"label": "a", **fields}, fh)


def test_what_was_asked_is_checked_against_what_served():
    def child(plant, login="none"):
        path = os.path.join(plant.root, login, "project", "child-1.jsonl")
        _write_rows(path, [{"type": "assistant", "effort": "medium", "message": {"id": "m", "model": "claude-sonnet-5", "content": []}}])
        os.environ["CLAUDE_PROJECTS_ROOT"] = os.path.join(plant.root, login)
    rows = {  # name: (asked alias, effort, the record, the line or "")
        "served as asked": ("flash", "low", {"servedModel": "deepseek-v4.1-flash", "requestedModel": "flash"}, ""),
        "nothing reported": ("luna", "max", {"servedModel": None, "requestedModel": "gpt-5.6-luna", "transport": "codex"}, ""),
        "attested effort": ("sol", "high", {"attestedModel": "gpt-5.6-sol", "attestedEffort": "xhigh", "transport": "codex",
                                            "requestedModel": "gpt-5.6-sol"}, "⚠ a ran gpt-5.6-sol · xhigh, asked sol · high"),
        "a native child's effort": ("sonnet", "low", {"servedModel": "claude-sonnet-5", "requestedModel": "sonnet",
                                                      "transport": "anthropic", "sessionId": "child-1"},
                                    "⚠ a ran sonnet-5 · medium, asked sonnet · low"),
        "a proxied child's own setting": ("luna", "low", {"servedModel": None, "requestedModel": "gpt-5.6-luna",
                                                          "transport": "codex", "sessionId": "child-1"}, ""),
        "no record": ("sonnet", "low", None, ""),
    }
    for name, (model, effort, record, line) in rows.items():
        with JobPlant() as plant:
            child(plant)
            plant.direct("a", model=model, effort=effort, plan=(record or {}).get("transport") or "anthropic")
            plant.start("a")
            plant.end("a")
            if record:
                _record(plant, **record)
            assert stop(plant)[0] == line, (name, line)
            assert stop(plant)[0] == "", (name, "checked twice")


def test_a_child_on_another_login_is_read_under_that_plans_login():
    data = model_registry.load()
    with JobPlant() as plant:
        login = os.path.join(plant.root, "second-login")
        data["transports"]["anthropic-secondary"]["configDir"] = login
        registry = os.path.join(plant.root, "external_models.json")
        with open(registry, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)
        _write_rows(os.path.join(login, "projects", "some", "child-1.jsonl"), [
            {"type": "assistant", "effort": "medium", "message": {"id": "m", "model": "claude-sonnet-5", "content": []}}])
        plant.direct("a", model="sonnet", effort="low", plan="anthropic-secondary")
        plant.start("a")
        plant.end("a")
        _record(plant, servedModel="claude-sonnet-5", requestedModel="sonnet", transport="anthropic-secondary", sessionId="child-1")
        with mock.patch.dict(os.environ, {"HARNESS_MODEL_REGISTRY": registry}):
            assert stop(plant)[0] == "⚠ a ran sonnet-5 · medium, asked sonnet · low"


def test_a_native_hand_off_waits_for_its_call_then_is_named_once():
    with JobPlant() as plant:
        job_state.opened(PLANT_SID, "native", "n1", file="native.args.json", labels=["a", "b"])
        text, reason = stop(plant)
        assert "native hand-off · a, b · Workflow call not issued" in text and not reason, (text, reason)
        with mock.patch.object(job_state, "HANDOFF_SECONDS", 0):
            text, reason = stop(plant)
        assert "NEVER STARTED a, b" in reason and "⚠ NEVER STARTED a, b" in text, (text, reason)
        assert stop(plant) == ("", "")


# ---------------------------------------------------------------- a background shell and a bench roster at a Stop
def test_a_background_shell_nothing_waits_on_blocks():
    rows = {
        "a shell": (SHELL, None, {}, True),
        "a session wait": (SHELL, {"session": True}, {}, False),
        "a fan-out wait, which checks in too": (SHELL, {"labels": ["a"]}, {}, False),
        "a dead wait": (SHELL, {"session": True, "alive": False}, {}, True),
        "a stop already held": (SHELL, None, {"stop_hook_active": True}, False),
        "the wait's own shell": (dict(SHELL, command=WATCH_COMMAND), None, {}, False),
        "a fan-out's own wait": (dict(SHELL, command="python3 .claude/tools/sidecar_fanout.py j.json --wait"), None, {}, False),
        "a proof of the wait": (dict(SHELL, command="python3 -m pytest .claude/tests/test_watch_records.py"), None, {}, True),
        "an agent": (dict(SHELL, type="subagent"), None, {}, False),
    }
    for name, (task, wait, payload, blocks) in rows.items():
        with JobPlant() as plant:
            if wait:
                plant.wait_line(**wait)
            reason = stop(plant, background_tasks=[task], **payload)[1]
            assert (WATCH_COMMAND in reason) == blocks, (name, reason)


def test_a_stop_keeps_the_shells_the_client_lists_for_the_waits():
    with JobPlant() as plant:
        listed = lambda: plant.state()[watch_records.SHELLS_KEY]["shells"]  # noqa: E731
        stop(plant, background_tasks=[SHELL, dict(SHELL, id="b2", command=WATCH_COMMAND)])
        first = listed()
        assert list(first) == ["b1"] and first["b1"]["what"] == "unit tests", first
        stop(plant, background_tasks=[SHELL])
        assert listed() == first, "a shell keeps the time it was first listed"
        payload = stop_payload()
        del payload["background_tasks"]
        emitted({**payload, "session_id": PLANT_SID}, "--complete", dict(os.environ))
        assert listed() == first, "a payload with no list says nothing of the shells"


def test_a_roster_nothing_waits_on_blocks_and_a_lost_read_is_named_to_the_owner():
    import roster_watch

    def lost(session, state):
        raise OSError("logs unreadable")
    for name, read, wait, blocks, noted in (("live", lambda *_: ["r1"], None, True, False), ("none", lambda *_: [], None, False, False),
                                            ("covered", lambda *_: ["r1"], {"session": True}, False, False),
                                            ("lost", lost, None, False, True)):
        with JobPlant() as plant, mock.patch.object(roster_watch, "live_names", read):
            if wait:
                plant.wait_line(**wait)
            text, reason = stop(plant)
            assert ("r1" in reason, "OSError" in text) == (blocks, noted), (name, text, reason)


def main():
    fails, names = 0, sorted(name for name in globals() if name.startswith("test_"))
    for name in names:
        try:
            globals()[name]()
            print("PASS", name)
        except Exception as exc:  # noqa: BLE001 - proof runner reports every case
            fails += 1
            print("FAIL", name, "-", str(exc)[:300])
    print("%d cases" % len(names))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
