#!/usr/bin/env python3
"""Proof for `lens_briefs.py prepare`: one call composes the fan-out prep the command docs hand-chain.

Every case runs the real `prepare` subcommand in a planted git checkout under its own temp root: a
planted capacity cache (PROVIDER_CAPACITY_CACHE) so no live probe runs, a planted task-record dir, and
scratch files inside that root. `review_ledger.py plan` and `session_audit_inputs.py freeze` are the real
owners, run in process.

    python3 .claude/tests/test_lens_briefs_prepare.py
"""
import shlex
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
TOOLS = REPO / ".claude" / "tools"
EXTERNAL = json.loads((REPO / ".claude" / "reference" / "external_models.json").read_text(encoding="utf-8"))
sys.path[:0] = [str(TOOLS), str(REPO / ".claude" / "hooks"), str(HERE)]
import _git_fixture  # noqa: E402
import _hook_call  # noqa: E402
import _mcp_plant  # noqa: E402
import review_ledger  # noqa: E402
from _planted_reads import planted  # noqa: E402
from _planted_checkout import enter_planted_checkout  # noqa: E402

enter_planted_checkout()  # the rigor reader asks git about the working directory

# The provider hook resolves each kind's MCP servers from the machine's and the project's registrations;
# the proof plants them, so it reads neither this machine's config nor this project's.
_mcp_plant.plant()
import lens  # noqa: E402
import lens_briefs  # noqa: E402  (the live pin and effort vocabulary, so a roster change never breaks this proof)

# The launcher seam, stubbed: `lens_briefs.launch_fanout` is the one place `prepare` starts the fan-out, so every
# in-process case records the call it would have run and starts nothing; `launch_refused` runs the real one.
LAUNCHED = []
LAUNCH_CWD = []
REAL_LAUNCH = getattr(lens_briefs, "launch_fanout", None)


def parse_call(parts):
    """`["python3", tool, *argv]` parsed by the parser of the tool it names; `review` says it is the review tool."""
    import review_panel
    import sidecar_fanout
    sidecar_fanout_call = Path(parts[1]).name == "sidecar_fanout.py"
    args = (sidecar_fanout if sidecar_fanout_call else review_panel).build_parser().parse_args(parts[2:])
    args.review = not sidecar_fanout_call
    return args


def _stub_launch(call, root):
    LAUNCHED.append(list(call))
    LAUNCH_CWD.append(Path(root))
    return 0


lens_briefs.launch_fanout = _stub_launch

PINS = sorted(lens_briefs.NATIVE_PINS)
EFFORTS = sorted(lens_briefs.NATIVE_EFFORTS)
PANEL = "sonnet" if "sonnet" in PINS else PINS[0]
ARCH = "opus" if "opus" in PINS else PINS[-1]
EFFORT = "medium" if "medium" in EFFORTS else EFFORTS[0]
EFFORT_HI = "high" if "high" in EFFORTS else EFFORTS[-1]
# A consumer owns its review-lens prefix (adaptation `lens_prefixes`), and the shipped redteam registry may still
# carry an unrendered project-name placeholder in `rt-boundary`: the proof names the prefixed seat and a placeholder-free lens.
REVIEW_SEAT = "sa-design-semantics"
RT_SEAT = "rt-abstraction"
FAILURES = []
SHIPPED = set(lens.shipped())
# A case that plants a seat or mandate from a registry skips when this install's layers ship none of it (a pure-only install).
NEEDS = {"mode_explore": "explore", "mode_plan_check": "plan_check", "mode_pr_review": "review",
         "mode_design_redteam": "redteam", "harness_seat_with_no_file": "session_audit", "mode_pr_ready": "review", "mode_session_audit": "session_audit",
         "over_window_refusal": "redteam", "sidecar_target": "redteam", "stale_kfm_snapshot": "plan_check",
         "task_text_not_backticked": "explore", "task_default_checks": "explore",
         "plan_check_default_carry": "plan_check",
         "plan_check_with_no_fold_names_the_reviewed_files": "plan_check",
         "mixed_roster_code_seat_keeps_its_files": "session_audit",
         "a_packet_seat_keeps_the_files_its_spec_names": "session_audit",
         "a_merged_seat_reads_the_subject_its_code_lens_covers": "session_audit",
         "session_audit_code_seat_reads_the_frozen_diff": "session_audit",
         "session_audit_code_seat_reads_no_citers": "session_audit",
         "retired_engine_keys_refuse": "redteam"}


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s :: %s" % (label, str(detail)[:500]))


def capacity_cache(path):
    now = time.time()
    cache = {}
    for name, cfg in EXTERNAL["transports"].items():
        entry = {"schemaVersion": 1, "transport": name, "costModel": cfg.get("costModel"),
                 "sourceKind": "live", "observedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}
        if name == "anthropic":
            entry.update(status="available", balance=None, error=None, quota={
                "dispatchBand": "On pace", "routingBand": "On pace", "bindingWindow": "five_hour",
                "routingWindow": "five_hour",
                "windows": [{"name": "five_hour", "usedPercent": 10.0, "resetsAt": now + 3600,
                             "band": "On pace", "pressure": 0.3, "runoutRatio": 0.5,
                             "windowDurationMins": 300, "dispatchFloorPercent": 99}]})
        else:
            entry.update(status="network-error", quota=None, balance=None,
                         error={"kind": "network", "message": "planted"})
        cache[name] = entry
    path.write_text(json.dumps(cache), encoding="utf-8")


def _build_checkout(root):
    _git_fixture.init_repo(root)
    subject = root / "src/thing.py"
    for rel, text in (("src/thing.py", "def thing():\n    return 1\n"),
                      ("docs/plan.md", "# Plan\n\n**Shape:** code\n\nA plan.\n\n## Job map\n\n| Slice | Route |\n|---|---|\n| S1 | job |\n"),
                      ("ctx/context.md", "# Context\n\nplanted\n")):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    _git_fixture.commit_all(root, "base")
    subject.write_text("def thing():\n    return 2\n", encoding="utf-8")
    _git_fixture.commit_all(root, "change")


def built_checkout():
    """The two-commit checkout every case starts from, built once (`_git_fixture.built`) and copied per case: (folder,
    base commit, head commit)."""
    folder = _git_fixture.built("lens_briefs_prepare.checkout", _build_checkout)
    return folder, _base_of(folder), _git_fixture.branch_sha(folder)


@functools.cache
def _base_of(folder):
    return _git_fixture.git(folder, "rev-parse", "HEAD~1").decode().strip()


class Fixture:
    """A planted checkout: two commits, a scratch tree, a context file and one changed subject file."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="prep_proof_")).resolve()
        template, self.base, self.head = built_checkout()
        _hook_call.copy_repo(template, self.root)
        self.subject = self.root / "src/thing.py"
        self.plan = self.root / "docs/plan.md"
        self.context = self.root / "ctx/context.md"
        self.run_dir = self.scratch("run")
        self.state = self.root / "state"
        self.state.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.tasks = self.root / "tasks"
        self.tasks.mkdir()
        self.cache = self.root / "capacity.json"
        capacity_cache(self.cache)
        self.spec_path = self.run_dir / "spec.json"
        self.out = self.run_dir / "out"
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CLAUDE_PROJECT_DIR=str(self.root), HARNESS_HOOK_STATE_DIR=str(self.state),
                        HARNESS_TASK_RECORD_DIR=str(self.tasks),
                        PROVIDER_CAPACITY_CACHE=str(self.cache),
                        CLAUDE_CODE_SESSION_ID="prepsess",
                        PYTHONPATH="")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                              capture_output=True, text=True).stdout

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def scratch(self, *parts):
        path = self.root / ".claude" / "scratch"
        for part in parts:
            path = path / part
        path.mkdir(parents=True, exist_ok=True)
        return path

    def spec(self, **fields):
        base = {"prefix": "p", "root": str(self.root), "context": str(self.context),
                "subjectFiles": [str(self.plan)]}
        base.update(fields)
        self.spec_path.write_text(json.dumps(base, indent=2), encoding="utf-8", newline="\n")
        return self.spec_path

    def prepare(self, spawn=False, **fields):
        return self.prepare_as_written(spawn=spawn, **fields)

    def prepare_as_written(self, spawn=False, **fields):
        """`lens_briefs.py prepare` on the spec: in process under this fixture's environment and working directory
        (the cases decide what `prepare` writes and refuses), or, with `spawn`, as the CLI process the command docs
        run (`mode_explore` takes that path once)."""
        spec = self.spec(**fields) if fields else self.spec_path
        argv = ["prepare", "--spec", str(spec), "--out", str(self.out)]
        if spawn:
            return subprocess.run([sys.executable, str(TOOLS / "lens_briefs.py"), *argv, "--no-launch"],
                                  capture_output=True, text=True, encoding="utf-8",
                                  cwd=str(self.root), env=self.env)
        with planted(review_ledger):  # the plan's repository reads are answered from the planted checkout
            return _hook_call.run_main(lens_briefs, argv, env=self.env, cwd=self.root)

    def launch(self, proc):
        """The fan-out call `prepare` launched (the stubbed seam prints it as `launch: ...`), parsed by the fan-out's own
        parser, or None when no call was printed or the parser refused it."""
        import sidecar_fanout
        line = next((l[len("launch: "):] for l in proc.stdout.splitlines() if l.startswith("launch: python3")), "")
        try:
            return parse_call(shlex.split(line)) if line else None
        except SystemExit:
            return None


def ok(proc):
    return proc.returncode == 0, (proc.stdout[-600:], proc.stderr[-1200:])


def seat_of(job):
    """A fan-out job's seat key: its `seat`/`key`, else its label with the run prefix (`p-`) removed."""
    return job.get("seat") or job.get("key") or str(job.get("label") or "").removeprefix("p-")


def check_record(label, f, kind, seats, read=None):
    """The run's prepared job record holds the one contract, and it seats `seats` for `kind`, each
    brief file existing; `read` names a file at least one seat must read."""
    path = f.out / "jobs_p.json"
    jobs = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    problems = lens_briefs.record_problems(jobs, kind=kind) if isinstance(jobs, list) else ["no jobs_p.json"]
    check(f"{label}: the prepared job record holds its contract", bool(jobs) and not problems, problems)
    got = [seat_of(job) for job in jobs] if isinstance(jobs, list) else []
    check(f"{label}: the record seats {', '.join(seats)}", got == list(seats), got)
    prompts = [job.get("promptPath") or job.get("promptFile") for job in jobs or []]
    check(f"{label}: every seat's brief file exists",
          bool(prompts) and all(isinstance(p, str) and Path(p).is_file() for p in prompts), prompts)
    if read is not None:
        reads = [str(entry.get("path")).replace("\\", "/") for job in jobs or []
                 for entry in job.get("mustRead") or []]
        check(f"{label}: a seat reads {read}", any(entry.endswith(read) for entry in reads), reads)


def mode_explore():
    f = Fixture()
    proc = f.prepare(spawn=True, mode="explore", lenses=["exp-integration-surface"],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    jobs_path = f.out / "jobs_p.json"
    document = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.exists() else {}
    jobs = document.get("jobs") if isinstance(document, dict) else None
    check("explore: prepare needs no engine and no checker pin", good, detail)
    check("explore: prepare writes no Workflow args that would pin the session's plan",
          good and not (f.out / "args.json").exists(), sorted(x.name for x in f.out.glob("*")))
    check("explore: the jobs file is the fan-out's object form with a shared context and a spill dir",
          isinstance(jobs, list) and jobs and document.get("contextPath") and document.get("spillDir"), document)
    check("explore: each lens is a scout job listing its rows, with no plan, agentType or schemaFile",
          isinstance(jobs, list) and all(
              j.get("kind") == "scout" and j.get("rows") == {PANEL: EFFORT} and "agentType" not in j
              and not {"alias", "model", "effort", "plan", "schemaFile"} & set(j)
              and Path(j["promptFile"]).is_file() for j in jobs), jobs)

    def brief_contract(job):
        return Path(job["promptFile"]).read_text(encoding="utf-8")

    check("explore: each brief carries the claims contract, whose return channel is the json fence",
          isinstance(jobs, list) and all("CLAIMS CONTRACT" in brief_contract(j) and "```json" in brief_contract(j)
                                         for j in jobs), jobs)
    check("explore: the contract cites the claim checks as the object's one home",
          isinstance(jobs, list) and all("_is_claim" in brief_contract(j) and "_is_checked" in brief_contract(j)
                                         for j in jobs), jobs)
    import sidecar_fanout
    data = sidecar_fanout.model_registry.load()
    try:
        loaded, shared, _spill = sidecar_fanout.load_jobs(str(jobs_path))
        placed = [sidecar_fanout.normalize_job(j, data, shared) for j in loaded]
        kinds = [sidecar_fanout.check_job_kind(j, j["label"]) for j in placed]
        refused = ""
    except sidecar_fanout.JobError as exc:
        placed, kinds, refused = [], [], str(exc)
    check("explore: the fan-out accepts the jobs file and keeps the scout kind", kinds == ["scout"] and not refused,
          refused or kinds)
    line = next((l[len("next: "):] for l in proc.stdout.splitlines() if l.startswith("next: python3")), "")
    try:
        parsed = parse_call(shlex.split(line))
    except SystemExit:
        parsed = None
    check("explore: the printed next call is the fan-out, its own wait, over the jobs file",
          parsed is not None and parsed.wait and Path(parsed.jobs).name == "jobs_p.json" and not parsed.review, line)
    finish = [shlex.split(l[len("then: python3 "):]) for l in proc.stdout.splitlines() if l.startswith("then: python3 ")]
    check("explore: the printed finish call names explore_result.py over the same jobs file",
          any(Path(parts[0]).is_absolute() and Path(parts[0]).name == "explore_result.py" and "jobs_p.json" in parts[1]
              for parts in finish if len(parts) > 1), proc.stdout[-500:])
    check("explore: no Workflow call is printed", "Workflow(" not in proc.stdout, proc.stdout[-300:])
    rowed = Fixture()
    proc = rowed.prepare(mode="explore", seats=[{"key": "exp-integration-surface", "rows": {PANEL: EFFORT, ARCH: EFFORT_HI}}],
                         spillDir=str(rowed.scratch("run", "spill")))
    listed = json.loads((rowed.out / "jobs_p.json").read_text(encoding="utf-8"))["jobs"] if proc.returncode == 0 else []
    check("explore: a seat's own rows pass to the fan-out unchanged",
          listed and listed[0].get("rows") == {PANEL: EFFORT, ARCH: EFFORT_HI}, (proc.stderr[-300:], listed))


def explore_manual_seat():
    f = Fixture()
    brief = f.write("ctx/res_official.md", "You are res-official. Fetch the docs.\n")
    proc = f.prepare(mode="explore", prefix="research",
                     seats=[{"key": "res-official", "brief": str(brief), "kind": "author", "tier": "fanout",
                             "rows": {PANEL: EFFORT}}],
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    document = json.loads((f.out / "jobs_research.json").read_text(encoding="utf-8")) if good else {}
    row = (document.get("jobs") or [{}])[0]
    check("explore: a seat with no lens-registry key runs as a fan-out job of its own kind and rows",
          good and row.get("kind") == "author" and row.get("rows") == {PANEL: EFFORT} and row.get("tier") == "fanout"
          and row.get("label") == "research-res-official", (detail, row))
    text = Path(row["promptFile"]).read_text(encoding="utf-8") if row.get("promptFile") else ""
    check("explore: a manual seat's brief keeps its mandate and carries the claims contract",
          "Fetch the docs." in text and "CLAIMS CONTRACT" in text, text[-400:])


def plan_check_roster():
    return [{"key": "plc-test-readiness", "effort": EFFORT},
            {"key": "plc-memory-alignment", "effort": EFFORT}]


def explore_merged_seat():
    f = Fixture()
    seat = "exp-prior-art+exp-integration-surface"
    proc = f.prepare(mode="explore", seats=[{"key": seat, "rows": {PANEL: EFFORT}}],
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    jobs_path = f.out / "jobs_p.json"
    document = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.exists() else {}
    jobs = document.get("jobs") if isinstance(document, dict) else None
    check("explore: a seat carrying two lenses prepares as one job", good and isinstance(jobs, list)
          and len(jobs) == 1 and jobs[0].get("seat") == seat, detail)
    brief = Path(jobs[0]["promptFile"]).read_text(encoding="utf-8") if jobs else ""
    check("explore: a merged seat's brief tells it to tag each claim with its lens",
          "Set each claim's `lens`" in brief, brief[-900:])
    check("explore: a merged seat's brief asks for no review mandate map",
          "checked.mandates" not in brief and "Set each finding's `agent`" not in brief, brief[-900:])


def mode_plan_check():
    f = Fixture()
    proc = f.prepare(mode="plan-check", roster=plan_check_roster(),
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan),
                             "files": [str(f.plan)]},
                     subjectPlans=["code:" + str(f.plan)],
                     fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    call = f.launch(proc)
    check("plan-check: prepare launches the fan-out's --review run", good and call is not None and call.review, detail)
    jobs = json.loads((f.out / "jobs_p.json").read_text(encoding="utf-8")) if (f.out / "jobs_p.json").is_file() else []
    check("plan-check: the jobs map the ledger roster",
          jobs and all(j.get("promptFile") for j in jobs), jobs)
    check("plan-check: each job names the reviewer kind and no retired agentType",
          jobs and all(j.get("kind") == "reviewer" and "agentType" not in j for j in jobs), jobs)
    check_record("plan-check", f, "reviewer",
                 [seat["key"] for seat in plan_check_roster()], "docs/plan.md")
    check("plan-check: the ledger handle names the filled roster file",
          call is not None and call.ledger_roster and Path(call.ledger_roster).is_file(), call)
    check("plan-check: the fold handle carries the snapshot subject",
          call is not None and call.fold_subject
          and Path(call.fold_subject[0].split("::")[1]).is_file(), call)
    check("plan-check: the fold tier is printed among the pinned tiers",
          good and "architect" in proc.stdout and "tiers pinned" in proc.stdout, proc.stdout[-500:])
    kfm = [p for p in f.out.glob("**/index.md")]
    check("plan-check: the seat declaring `kfm: index` gets a materialized snapshot",
          bool(kfm)
          and "Known failure modes" in (f.out / "p_plc-memory-alignment.md").read_text(encoding="utf-8")
          if (f.out / "p_plc-memory-alignment.md").exists() else False, list(map(str, kfm)))


def owner_pick_survives_the_ledger_plan():
    """A seat the owner pinned (`pick: owner`) keeps its written rung after the ledger rebuilds the roster: the
    rung above the ladder's computed one runs, never the capped one."""
    top = "xhigh" if "xhigh" in EFFORTS else EFFORTS[-1]
    f = Fixture()
    proc = f.prepare(mode="plan-check",
                     roster=[{"key": "plc-test-readiness", "pin": PANEL, "effort": top, "pick": "owner"},
                             {"key": "plc-memory-alignment", "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan),
                             "files": [str(f.plan)]},
                     subjectPlans=["code:" + str(f.plan)],
                     fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI},
                     spillDir=str(f.scratch("run", "spill")))
    path = f.out / "jobs_p.json"
    jobs = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    got = {seat_of(job): job.get("effort") for job in jobs}
    check("plan-check: an owner-picked seat keeps its written rung through the ledger plan",
          ok(proc)[0] and got.get("plc-test-readiness") == top, (got, ok(proc)[1]))


def mode_pr_review():
    f = Fixture()
    proc = f.prepare(mode="pr-review", roster=[{"key": REVIEW_SEAT, "mandates": ["cq.C"], "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     prNum=1, branch="proof",
                     ledger={"stage": "pr-review", "subject": "pr:1", "files": ["src/thing.py"]},
                     fold={"tier": "executor", "model": PANEL, "effort": EFFORT},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    call = f.launch(proc)
    check("pr-review: prepare launches the fan-out's --review run", good and call is not None and call.review, detail)
    check_record("pr-review", f, "reviewer", [REVIEW_SEAT], "docs/plan.md")
    check("pr-review: the launch carries the review ledger handle with its files",
          call is not None and call.ledger_stage == "pr-review" and call.ledger_roster, call)


def mode_design_redteam():
    f = Fixture()
    design = f.write("docs/design.md", "# Design\n\nA design.\n")
    proc = f.prepare(mode="design-redteam", roster=[{"key": RT_SEAT, "effort": EFFORT_HI}],
                     pins={"panel": ARCH}, efforts={"panel": EFFORT_HI},
                     ledger={"stage": "design", "subject": "doc:" + str(design), "files": [str(design)]},
                     subjectFiles=[str(design)],
                     fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    call = f.launch(proc)
    check("design-redteam: prepare launches the fan-out with the design stage",
          good and call is not None and call.ledger_stage == "design", (detail, call))
    check_record("design-redteam", f, "reviewer", [RT_SEAT], "docs/design.md")


PR_READY_SEATS = [
    {"key": "data-reach", "mandates": ["cq.C"], "tier": "executor", "effort": EFFORT_HI,
     "brief": "You are data-reach. Judge authored-data reachability.\n"},
    {"key": "wire-reach", "mandates": ["cq.D"], "tier": "executor", "effort": EFFORT_HI,
     "brief": "You are wire-reach. Judge production-wiring reachability.\n"},
]


def mode_pr_ready():
    f = Fixture()
    proc = f.prepare(mode="pr-ready", seats=PR_READY_SEATS,
                     pins={"data-reach": PANEL, "wire-reach": PANEL},
                     efforts={"panel": EFFORT_HI},
                     ledger={"stage": "pr-ready", "subject": "session:prepsess",
                             "files": ["src/thing.py"]},
                     fold={"tier": "executor", "model": PANEL, "effort": EFFORT_HI},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    jobs_path = f.out / "jobs_p.json"
    jobs = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.is_file() else []
    check("pr-ready: prepare briefs registry-less seats from the spec's own brief text",
          good and [seat_of(j) for j in jobs] == ["data-reach", "wire-reach"], (detail, jobs))
    check("pr-ready: the spec effort reaches each seat without an --effort flag",
          bool(jobs) and all(j.get("effort") == EFFORT_HI for j in jobs), jobs)
    check_record("pr-ready", f, "reviewer", [seat["key"] for seat in PR_READY_SEATS], "docs/plan.md")


def mode_session_audit():
    f = Fixture()
    record = {"id": "task-1", "title": "planted", "requirements": ["Ship the planted feature."],
              "exclusions": ["Do not touch the ledger."]}
    (f.tasks / "task-1.json").write_text(json.dumps(record), encoding="utf-8")
    # The harness-quality mandate is owed on harness paths only (review_ledger._owes), so the session's
    # change must include one; a code-only fixture leaves the seat unowed and prepare writes nothing.
    harness = f.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    f.git("add", "-A")
    f.git("commit", "-qm", "harness change")
    f.head = f.git("rev-parse", "HEAD").strip()
    context = f.write("ctx/audit_context.md", "# Context\n\nplanted\n")
    proc = f.prepare(mode="session-audit", roster=[{"key": "sa-harness-quality", "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     context=str(context), task="task-1", subjectFiles=[str(harness)],
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base,
                                   "files": [".claude/rules/planted.md"],
                                   "session": "prepsess", "task": "task-1", "plan": "no/such/plan.md"},
                     ledger={"stage": "candidate", "subject": "session:prepsess",
                             "files": [str(harness)]},
                     fold={"tier": "executor", "model": PANEL, "effort": EFFORT},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    call = f.launch(proc)
    check("session-audit: prepare launches the fan-out's --review run", good and call is not None and call.review, detail)
    check("session-audit: a stored sessionAudit.plan is reported unread and stops nothing",
          good and "sessionAudit.plan" in proc.stderr, proc.stderr[-400:])
    check("session-audit: the frozen packet's head and blob handles ride in the launch's ledger flags",
          call is not None and call.ledger_head and call.ledger_blobs and not hasattr(call, "ledger_inputs"), call)
    check("session-audit: every ledger path in the launch is absolute, the blob map included, and names a file",
          call is not None and all(Path(p).is_absolute() and Path(p).exists()
                                   for p in (call.ledger_roster, call.ledger_blobs)), call)
    check_record("session-audit", f, "reviewer", ["sa-harness-quality"])
    check("session-audit: the harness seat's brief cites a frozen packet artifact",
          good and (f.out / "p_sa-harness-quality.md").exists()
          and "doctrine-commits.md" in (f.out / "p_sa-harness-quality.md").read_text(encoding="utf-8"),
          proc.stdout[-500:])
    brief = (f.out / "p_sa-harness-quality.md").read_text(encoding="utf-8") if good else ""
    check("session-audit: the brief points at the must-read subject diffs instead of inlining them",
          "diff --git" not in brief and "subject-" in brief, brief[-800:])
    section = acceptance_section(brief, "task-1")
    check("session-audit: the task record's acceptance test is written into the seat brief",
          "Ship the planted feature." in section, brief[-500:])
    check("session-audit: the acceptance test is never a command the seat must run",
          not any(line.strip().startswith("`python3") or line.strip().startswith("python3 .claude")
                  for line in section.splitlines()), section[-500:])
    check("session-audit: the task record's text stays out of the shared context",
          "Ship the planted feature." not in context.read_text(encoding="utf-8"))

    bare = Fixture()
    (bare.tasks / "task-1.json").write_text(json.dumps(record), encoding="utf-8")
    harness = bare.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    bare.git("add", "-A")
    bare.git("commit", "-qm", "harness change")
    bare.head = bare.git("rev-parse", "HEAD").strip()
    proc = bare.prepare(mode="session-audit", seats=[{"key": "sa-harness-quality", "effort": EFFORT}],
                        pins={"panel": PANEL}, efforts={"panel": EFFORT}, task="task-1",
                        subjectFiles=[str(harness)],
                        sessionAudit={"sessionBase": bare.base, "baseRef": bare.base,
                                      "files": [".claude/rules/planted.md"],
                                      "session": "prepsess", "task": "task-1", "plan": str(bare.plan)},
                        fold={"tier": "executor", "model": PANEL, "effort": EFFORT})
    good, detail = ok(proc)
    bare_call = bare.launch(proc)
    code = Fixture()
    (code.tasks / "task-1.json").write_text(json.dumps(record), encoding="utf-8")
    code.write("src/Thing.cs", "class Thing {}\n")
    code.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    code.git("add", "-A")
    code.git("commit", "-qm", "code and harness change")
    code.head = code.git("rev-parse", "HEAD").strip()
    both = ["src/thing.py", "src/Thing.cs", ".claude/rules/planted.md"]
    proc_code = code.prepare(mode="session-audit", seats=[{"key": "sa-harness-quality", "effort": EFFORT}],
                             pins={"panel": PANEL}, efforts={"panel": EFFORT}, task="task-1", subjectFiles=both,
                             sessionAudit={"sessionBase": code.base, "baseRef": code.base, "files": both,
                                           "session": "prepsess", "task": "task-1", "plan": str(code.plan)},
                             fold={"tier": "executor", "model": PANEL, "effort": EFFORT})
    code_call = code.launch(proc_code)
    folded = [p for part in (code_call.fold_subject if code_call else []) for p in part.split("::")[2].split(",")]
    check("session-audit: the fold subject holds production code too, since the fold runs on the sidecar route's gate",
          ok(proc_code)[0] and any(p.endswith("src/thing.py") for p in folded)
          and any(p.endswith("src/Thing.cs") for p in folded), (folded, proc_code.stdout[-400:]))
    check("session-audit: the documented spec, with no `ledger`, records against session:<sid> and the task",
          good and bare_call is not None and bare_call.ledger_subject == "session:prepsess"
          and bare_call.ledger_task == "task-1" and bare_call.ledger_stage == "candidate", (detail, bare_call))


def harness_seat_with_no_file():
    f = Fixture()
    f.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    f.git("add", "-A")
    f.git("commit", "-qm", "harness change")
    proc = f.prepare(mode="session-audit", seats=[{"key": "sa-harness-quality", "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, subjectFiles=[],
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base, "session": "prepsess"})
    check("a harness seat the ledger prints no file for does not run",
          proc.returncode == 0 and "keeps no seat" in proc.stdout and f.launch(proc) is None,
          (proc.stdout[-300:], proc.stderr[-600:]))


def doc_defined_none_placeholder():
    f = Fixture()
    designs = f.write("ctx/designs.txt", "planted design list\n")
    audit = dict(mode="session-audit", seats=[{"key": "sa-architecture-sweep", "effort": EFFORT}],
                 pins={"panel": PANEL}, efforts={"panel": EFFORT}, subjectFiles=["src/thing.py"],
                 sessionAudit={"sessionBase": f.base, "baseRef": f.base, "files": ["src/thing.py"],
                               "session": "prepsess"},
                 fold={"tier": "executor", "model": PANEL, "effort": EFFORT})
    built = f.prepare(subs=["DESIGN_LIST=" + str(designs)], **audit)
    brief = f.out / "p_sa-architecture-sweep.md"
    check("a placeholder its doc defines as `none` (SHORT_PLAN, no plan) builds the brief with `none`",
          built.returncode == 0 and brief.exists() and "{{SHORT_PLAN}}" not in brief.read_text(encoding="utf-8"),
          (built.stdout[-300:], built.stderr[-600:]))
    g = Fixture()
    audit["sessionAudit"] = dict(audit["sessionAudit"], sessionBase=g.base, baseRef=g.base)
    undefined = g.prepare(**audit)
    check("a placeholder no doc defines as `none` (DESIGN_LIST) still refuses, and names only it",
          undefined.returncode != 0 and "['DESIGN_LIST']" in undefined.stderr, undefined.stderr[-600:])


def over_window_refusal():
    f = Fixture()
    big = f.write("docs/big.md", "x\n" * 1500000)
    proc = f.prepare(mode="design-redteam", roster=[{"key": RT_SEAT, "effort": EFFORT_HI}],
                     pins={"panel": ARCH}, efforts={"panel": EFFORT_HI},
                     ledger={"stage": "design", "subject": "doc:" + str(big), "files": [str(big)]},
                     subjectFiles=[str(big)],
                     fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI})
    check("an over-window required input refuses the whole run and names the seat",
          proc.returncode != 0 and RT_SEAT in (proc.stdout + proc.stderr), proc.stderr[-600:])
    check("an over-window refusal launches no fan-out and leaves no jobs file", not (f.out / "jobs_p.json").exists(),
          list(f.out.glob("*")) if f.out.exists() else "no out")


def refusals_state_their_shape():
    f = Fixture()
    bad_mode = f.prepare(mode="nope")
    check("a spec refusal ends with an accepts: line and an example: line",
          bad_mode.returncode != 0 and "\naccepts: " in bad_mode.stderr and "\nexample: " in bad_mode.stderr,
          bad_mode.stderr[-600:])
    retired = f.prepare(mode="explore", round={"reviewed": "a.md", "current": "b.md"})
    check("a spec naming the retired `round` key is refused, naming `delta.json` as the replacement",
          retired.returncode != 0 and "`round`" in retired.stderr and "delta.json" in retired.stderr,
          retired.stderr[-600:])
    missing = f.root / "absent_context.md"
    if "plan_check" not in SHIPPED:
        print("skip a context refusal case: the plan_check registry is not installed")
        return
    no_context = f.prepare(mode="plan-check", roster=plan_check_roster(),
                           pins={"panel": PANEL}, efforts={"panel": EFFORT},
                           ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan),
                                   "files": [str(f.plan)]},
                           subjectPlans=["code:" + str(f.plan)], context=str(missing))
    check("a context refusal names the spec's `context` key and the missing path, never a --context flag",
          no_context.returncode != 0 and "--context" not in no_context.stderr
          and "`context`" in no_context.stderr and str(missing) in no_context.stderr, no_context.stderr[-600:])


def sidecar_target():
    f = Fixture()
    proc = f.prepare(mode="design-redteam", roster=[{"key": RT_SEAT, "effort": EFFORT_HI}],
                     target="sidecar", pins={"panel": PANEL}, efforts={RT_SEAT: EFFORT_HI},
                     ledger={"stage": "design", "subject": "doc:" + str(f.plan), "files": [str(f.plan)]},
                     subjectFiles=[str(f.plan)],
                     fold={"tier": "architect", "model": PANEL, "effort": EFFORT_HI},
                     spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    jobs = f.out / "jobs_p.json"
    roster = f.out / "roster.json"
    check("sidecar: a spec carrying the seat effort and no --effort flag prepares", good, detail)
    check("sidecar: prepare writes the jobs file in the sidecar schema",
          jobs.is_file() and all(j.get("kind") == "reviewer" for j in json.loads(jobs.read_text(encoding="utf-8"))),
          jobs.read_text(encoding="utf-8")[:400] if jobs.exists() else "absent")
    seats = json.loads(jobs.read_text(encoding="utf-8")) if jobs.is_file() else []
    check("sidecar: each seat's brief names the findings file the review tail reads back, beside the brief itself",
          bool(seats) and all("seat_findings.py add " + shlex.quote(Path(j["promptFile"]).resolve().as_posix())
                              in Path(j["promptFile"]).read_text(encoding="utf-8") for j in seats), seats)
    spaced = (f.out / "a b" / "seat.md").resolve().as_posix()
    check("the recording command a brief prints runs from a checkout whose path holds a space",
          f"add '{spaced}' --json" in lens_briefs.findings_block(spaced), lens_briefs.findings_block(spaced)[:500])
    sys.path.insert(0, str(TOOLS))
    import review_result
    check("sidecar: the ledger roster prep writes passes sidecar_fanout's --ledger-roster check",
          roster.is_file() and review_result._roster_problems(str(roster)) == [],
          review_result._roster_problems(str(roster)) if roster.exists() else "absent")
    import sidecar_fanout
    line = next((l[len("launch: "):] for l in proc.stdout.splitlines() if l.startswith("launch: python3")), "")
    try:
        parsed = parse_call(shlex.split(line))
    except SystemExit:
        parsed = None
    check("sidecar: the printed next call carries the spec's fold and ledger",
          parsed is not None and parsed.fold_alias == PANEL and parsed.fold_effort == EFFORT_HI
          and parsed.fold_subject and parsed.ledger_stage == "design"
          and parsed.ledger_subject == "doc:" + str(f.plan).replace("\\", "/"), line)


def stale_kfm_snapshot():
    f = Fixture()
    f.prepare(mode="plan-check", roster=plan_check_roster(), pins={"panel": PANEL},
              efforts={"panel": EFFORT},
              ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan), "files": [str(f.plan)]},
              subjectPlans=["code:" + str(f.plan)],
              fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI},
              spillDir=str(f.scratch("run", "spill")))
    import hashlib
    sys.path.insert(0, str(TOOLS))
    import kfm
    sha = hashlib.sha256(kfm.CATALOG.read_bytes()).hexdigest()[:12]
    index = f.out / "kfm" / sha / "index.md"
    stale = index.is_file()
    if stale:
        index.write_text("# Known failure modes\n\nSTALE PLANT\n", encoding="utf-8")
        shutil.rmtree(f.run_dir / "out2", ignore_errors=True)
        f.out = f.run_dir / "out2"
        f.prepare(mode="plan-check", roster=plan_check_roster(), pins={"panel": PANEL},
                  efforts={"panel": EFFORT},
                  ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan), "files": [str(f.plan)]},
                  subjectPlans=["code:" + str(f.plan)],
                  fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI},
                  spillDir=str(f.scratch("run", "spill")))
        index = f.out / "kfm" / sha / "index.md"
    check("a stale KFM snapshot is rebuilt before a brief names it",
          stale and index.is_file() and "STALE PLANT" not in index.read_text(encoding="utf-8"),
          index if index.exists() else "absent")


def plant_record(f, task_id, session, requirement, exclusion="Never run `python3 .claude/tools/review_ledger.py record`."):
    record = {"task_id": task_id, "session_id": session, "title": "planted",
              "requirements": [requirement], "exclusions": [exclusion]}
    (f.tasks / (task_id + ".json")).write_text(json.dumps(record), encoding="utf-8", newline="\n")


def seat_briefs(f):
    return "".join(p.read_text(encoding="utf-8") for p in f.out.rglob("*.md"))


def acceptance_section(text, task_id):
    """The acceptance section of `task_id` in a brief, up to the next heading; '' when absent."""
    head = "## Acceptance test (task %s)" % task_id
    if head not in text:
        return ""
    return text.split(head, 1)[1].split("\n## ")[0]


def task_text_not_backticked():
    f = Fixture()
    plant_record(f, "task-2", "other-session", "Every seat judges the planted requirement.")
    proc = f.prepare(mode="explore", lenses=["exp-integration-surface"], task="task-2",
                     pins={"panel": PANEL}, efforts={"panel": EFFORT})
    section = acceptance_section(seat_briefs(f), "task-2")
    check("a spec naming the task record writes its acceptance test into each seat brief",
          proc.returncode == 0 and "Every seat judges the planted requirement." in section,
          (proc.stderr[-400:], section[-300:]))
    check("the acceptance test is not a command line the seat must run",
          "python3 .claude/tools/review_ledger.py record" in section
          and not any(line.strip().startswith("python3 .claude") for line in section.splitlines()),
          section[-600:])


def task_default_checks():
    """A spec with no `task` key takes the session's active record; `task: false` opts out; an explicit id wins."""
    default = Fixture()
    plant_record(default, "hsr", "prepsess", "Ships the default carry.")
    from _logins import slug
    store = default.home / ".claude" / "projects" / slug(str(default.root))
    store.mkdir(parents=True, exist_ok=True)
    (store / "prepsess.jsonl").write_text(json.dumps({
        "type": "user", "uuid": "pu1", "timestamp": "2026-12-14T09:00:00Z",
        "message": {"role": "user", "content": "Owner sentence for the default carry."}}) + "\n",
        encoding="utf-8", newline="\n")
    proc = default.prepare(mode="explore", lenses=["exp-integration-surface"],
                           pins={"panel": PANEL}, efforts={"panel": EFFORT})
    default_text = seat_briefs(default)
    default_section = acceptance_section(default_text, "hsr")
    pages = sorted(default.out.glob("owner_turns_*.md"))
    check("no task key: the env session's record is each seat brief's acceptance test",
          proc.returncode == 0 and "Ships the default carry." in default_section,
          (proc.stderr[-400:], default_text[-300:]))
    check("prepare's brief carries the title and the owner turns written into the run directory",
          proc.returncode == 0 and "Title: planted" in default_section and bool(pages)
          and any("Owner sentence for the default carry." in p.read_text(encoding="utf-8") for p in pages)
          and any(p.resolve().as_posix() in default_section for p in pages)
          and ".claude/projects" not in default_text,
          (proc.stderr[-400:], default_section[-500:], [p.name for p in pages]))

    session = Fixture()
    plant_record(session, "hsr", "sessX", "Ships the named session's carry.")
    session.prepare(mode="explore", lenses=["exp-integration-surface"],
                    pins={"panel": PANEL}, efforts={"panel": EFFORT}, session="sessX")
    check("a spec's `session` names whose record is the default",
          "Ships the named session's carry." in acceptance_section(seat_briefs(session), "hsr"),
          seat_briefs(session)[-300:])

    optout = Fixture()
    plant_record(optout, "hsr", "prepsess", "Must not reach a brief.")
    optout.prepare(mode="explore", lenses=["exp-integration-surface"],
                   pins={"panel": PANEL}, efforts={"panel": EFFORT}, task=False)
    check("`task: false` writes no acceptance test into any seat brief",
          "## Acceptance test" not in seat_briefs(optout) and "Must not reach a brief." not in seat_briefs(optout))

    explicit = Fixture()
    plant_record(explicit, "hsr", "prepsess", "Session record, must lose.")
    plant_record(explicit, "task-9", "other-session", "Explicit record, must win.")
    explicit.prepare(mode="explore", lenses=["exp-integration-surface"],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, task="task-9")
    text = seat_briefs(explicit)
    check("an explicit `task` id beats the session's record",
          "Explicit record, must win." in text and "Session record, must lose." not in text,
          text[-300:])


def plan_check_default_carry():
    """The plan-check spec the review commands write names no task: the session's record reaches every seat."""
    f = Fixture()
    plant_record(f, "hsr", "prepsess", "Ships the plan-check carry.")
    proc = f.prepare(mode="plan-check", roster=plan_check_roster(),
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan),
                             "files": [str(f.plan)]},
                     subjectPlans=["code:" + str(f.plan)],
                     fold={"tier": "architect", "model": ARCH, "effort": EFFORT_HI},
                     spillDir=str(f.scratch("run", "spill")))
    seats = [p for p in f.out.rglob("*.md") if "Ships the plan-check carry." in p.read_text(encoding="utf-8")]
    check("plan-check with no task key: every seat brief carries the session's acceptance test",
          proc.returncode == 0 and len(seats) >= len(plan_check_roster()),
          (proc.stderr[-400:], len(seats)))


def mixed_roster_code_seat_keeps_its_files():
    f = Fixture()
    checklist = f.write("ctx/cds.md", "C1. planted check\n")
    harness = f.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    f.git("add", "-A")
    f.git("commit", "-qm", "harness change")
    f.head = f.git("rev-parse", "HEAD").strip()
    proc = f.prepare(mode="session-audit",
                     seats=[{"key": "sa-design-semantics", "effort": EFFORT}, {"key": "sa-harness-quality", "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, subs=[f"CHECKLIST_CDS={checklist}"],
                     seatFiles={"sa-design-semantics": ["src/thing.py"]},
                     subjectFiles=["src/thing.py", str(harness)],
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base,
                                   "files": ["src/thing.py", ".claude/rules/planted.md"],
                                   "session": "prepsess"})
    listing = f.out / "must_sa-design-semantics.txt"
    paths = [p.replace("\\", "/") for p in listing.read_text(encoding="utf-8").split()] if listing.exists() else []
    packet = json.loads((f.out / "inputs" / "inputs.json").read_text(encoding="utf-8")) \
        if (f.out / "inputs" / "inputs.json").is_file() else {}
    diff = next((entry["artifact"] for entry in packet.get("artifacts") or []
                 if entry.get("kind") == "subject-diff" and entry.get("file") == "src/thing.py"), None)
    check("mixed roster: the code seat reads its own file's frozen diff, not the harness packet",
          diff is not None and paths == [diff], (diff, paths, proc.stdout[-300:]))
    harness = f.out / "must_sa-harness-quality.txt"
    check("mixed roster: the harness seat still reads the frozen packet",
          harness.exists() and "doctrine-commits" in harness.read_text(encoding="utf-8"), proc.stdout[-300:])
    check("mixed roster: the harness seat gains no shared subject file its view leaves out",
          diff is not None and not any(path.endswith(diff) for path in seat_listing(f, "sa-harness-quality")), diff)


def a_merged_seat_reads_the_subject_its_code_lens_covers():
    """A seat merging a harness lens with a code lens reads the packet's view and every subject file's frozen diff."""
    f = Fixture()
    checklist = f.write("ctx/cds.md", "C1. planted check\n")
    f.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    f.git("add", "-A")
    f.git("commit", "-qm", "harness change")
    files = ["src/thing.py", ".claude/rules/planted.md"]
    key = "sa-design-semantics+sa-harness-quality"
    proc = f.prepare(mode="session-audit", seats=[{"key": key, "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, subs=[f"CHECKLIST_CDS={checklist}"],
                     subjectFiles=files,
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base, "files": files, "session": "prepsess"})
    paths, diff = seat_listing(f, key), packet_diff_for(f, "src/thing.py")
    check("a merged harness and code seat reads the packet and the code file's frozen diff",
          any("doctrine-commits" in path for path in paths)
          and diff is not None and sum(path.endswith(diff) for path in paths) == 1, (diff, paths, proc.stderr[-300:]))


def a_packet_seat_keeps_the_files_its_spec_names():
    """A seat the frozen packet holds a view for still reads its `seatFiles`: a named file is never dropped unsaid."""
    f = Fixture()
    owner_words = f.write("ctx/owner.md", "planted owner words\n")
    f.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
    f.git("add", "-A")
    f.git("commit", "-qm", "harness change")
    rel = ".claude/rules/planted.md"
    proc = f.prepare(mode="session-audit", seats=[{"key": "sa-harness-quality", "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     seatFiles={"sa-harness-quality": [str(owner_words), rel]}, subjectFiles=[rel],
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base, "files": [rel], "session": "prepsess"})
    listing = f.out / "must_sa-harness-quality.txt"
    paths = [line.replace("\\", "/") for line in listing.read_text(encoding="utf-8").splitlines()] if listing.exists() else []
    diff = packet_diff_for(f, rel)
    check("a packet seat reads the packet and the file its spec names",
          any("doctrine-commits" in path for path in paths)
          and any(path.endswith("ctx/owner.md") for path in paths), (paths, proc.stderr[-300:]))
    check("a named subject file stays the packet's one frozen diff",
          diff is not None and sum(path.endswith(diff) for path in paths) == 1
          and not any(path.endswith(rel) for path in paths), (diff, paths))


CODE_SEAT = "sa-design-semantics+sa-robustness-performance+sa-intuitiveness-testability"


def packet_diff_for(f, rel):
    """The run's frozen `subject-diff` artifact path for `rel`, from the packet the run itself froze."""
    packet = json.loads((f.out / "inputs" / "inputs.json").read_text(encoding="utf-8"))
    return next((entry["artifact"] for entry in packet.get("artifacts") or []
                 if entry.get("kind") == "subject-diff" and entry.get("file") == rel), None)


def seat_listing(f, key):
    """The must-read list `prepare` wrote for `key`, as POSIX spellings."""
    path = f.out / ("must_" + key.replace("+", "_") + ".txt")
    return [entry.replace("\\", "/") for entry in path.read_text(encoding="utf-8").split()] if path.exists() else []


def session_audit_code_seat_reads_the_frozen_diff():
    """A session audit's code seat reads each §1b file as the packet's frozen diff, and each new file whole."""
    f = Fixture()
    rel = "src/thing.py"
    new_rel = "src/new_thing.py"
    new = f.write(new_rel, "def fresh():\n    return 42\n")
    proc = f.prepare(mode="session-audit", seats=[{"key": CODE_SEAT, "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, subjectFiles=[str(f.subject), str(new)],
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base, "files": [rel, new_rel],
                                   "session": "sess", "widen": False})
    good, detail = ok(proc)
    paths = seat_listing(f, CODE_SEAT)
    frozen = (f.out / "inputs" / "inputs.json").is_file()
    diff = packet_diff_for(f, rel) if frozen else None
    new_diff = packet_diff_for(f, new_rel) if frozen else None
    check("session-audit code seat: prepare exits 0", good, detail)
    check("session-audit code seat: its §1b files' frozen diffs are the only must-reads",
          paths == [diff, new_diff], (diff, new_diff, paths))
    text = (f.root / diff).read_text(encoding="utf-8") if diff else ""
    check("session-audit code seat: the must-read file holds the change, not the whole file",
          "-    return 1" in text and "+    return 2" in text, text[:300])
    fresh = (f.root / new_diff).read_text(encoding="utf-8") if new_diff else ""
    check("session-audit code seat: a new file's frozen diff holds the whole file",
          "def fresh():" in fresh and "    return 42" in fresh, fresh[:300])


def session_audit_code_seat_reads_no_citers():
    """A later-round session audit's code seat reads the frozen diff, never a file that cites it."""
    f = Fixture()
    rel = "src/thing.py"
    f.write(".claude/notes/citer.md", f"The shape is read from `{rel}`.\n")
    f.git("add", "-A")
    f.git("commit", "-qm", "citer")
    for mandate in ("cq.C", "cq.D", "cq.S"):
        recorded = subprocess.run(
            [sys.executable, str(TOOLS / "review_ledger.py"), "record", "--stage", "candidate",
             "--subject", "session:sess", "--inline", "proof", "--mandate", mandate,
             "--outcome", "clean", "--files", rel],
            capture_output=True, text=True, encoding="utf-8", cwd=str(f.root), env=f.env)
        if recorded.returncode != 0:
            check("session-audit code seat citers: the earlier reviewed row records", False, recorded.stderr[-400:])
            return
    f.write(rel, "def thing():\n    return 3\n")
    proc = f.prepare(mode="session-audit", seats=[{"key": "sa-design-semantics", "effort": EFFORT}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, subjectFiles=[str(f.subject)],
                     sessionAudit={"sessionBase": f.base, "baseRef": f.base, "files": [rel],
                                   "session": "sess", "widen": False})
    good, detail = ok(proc)
    paths = seat_listing(f, "sa-design-semantics")
    diff = packet_diff_for(f, rel) if (f.out / "inputs" / "inputs.json").is_file() else None
    check("session-audit code seat citers: prepare exits 0", good, detail)
    check("session-audit code seat citers: the frozen diff is the only must-read, no citer joins it",
          paths == [diff], (diff, paths))


def base_sizes_past_a_command_line():
    tmp = Path(tempfile.mkdtemp(prefix="lbp_sizes_"))
    try:
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        (tmp / "kept.md").write_text("twelve bytes", encoding="utf-8", newline="\n")
        subprocess.run(["git", "-C", str(tmp), "add", "kept.md"], check=True)
        subprocess.run(["git", "-C", str(tmp), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a"],
                       check=True)
        files = ["kept.md"] + [f".claude/commands/subject_list_case_{i:05d}.md" for i in range(1500)]
        check("the subject list is longer than a Windows command line", sum(len(f) + 1 for f in files) > 32767)
        sizes = lens_briefs._base_sizes(tmp, "HEAD", files)
        check("base sizes read a subject list longer than a command line", sizes == {"kept.md": 12}, repr(sizes)[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def record_contract():
    """The prepared job record's one contract: a complete record passes, and each planted omission fails."""
    tmp = Path(tempfile.mkdtemp(prefix="lb_record_"))
    brief = tmp / "brief.md"
    brief.write_text("brief\n", encoding="utf-8")
    listed = tmp / "subject.md"
    listed.write_text("subject\n", encoding="utf-8")
    record = {"label": "p-seat", "seat": "seat", "mandates": ["seat"],
              "mustRead": [{"path": listed.as_posix(), "lines": 1}],
              "promptPath": brief.as_posix(), "model": PANEL, "tier": "executor",
              "effort": EFFORT, "kind": "reviewer"}
    verdict = lens_briefs.record_problems([record], kind="reviewer")
    check("a complete prepared record holds the one contract", verdict == [], verdict)
    breaks = [(f"missing {field}", {k: v for k, v in record.items() if k != field}, field)
              for field in ("label", "mandates", "mustRead", "promptPath", "effort", "kind")]
    breaks.append(("prompt path not POSIX", dict(record, promptPath=brief.as_posix().replace("/", "\\")), None))
    breaks.append(("another build's kind", dict(record, kind="author"), None))
    unmet = []
    for name, planted, field in breaks:
        problems = lens_briefs.record_problems([planted], kind="reviewer")
        if not problems or (field and field not in " ".join(problems)):
            unmet.append((name, problems))
    check("the one contract refuses every planted break, naming a missing field", unmet == [], unmet)
    side = {"label": "p-seat", "mandates": ["seat"], "mustRead": record["mustRead"],
            "promptFile": brief.as_posix(), "alias": "probe-alias", "tier": "architect", "effort": "high",
            "kind": "reviewer", "schemaFile": (tmp / "schema.json").as_posix(), "workdir": tmp.as_posix(),
            "contextFiles": [listed.as_posix()]}
    (tmp / "schema.json").write_text("{}", encoding="utf-8")
    side_problems = lens_briefs.record_problems([side], kind="reviewer")
    check("a complete sidecar record holds the same contract", side_problems == [], side_problems)


def retired_engine_keys_refuse():
    """The review engine workflow is gone: a spec asking for it (`target: "native"`) or naming a key only it read
    (`engine`, `checker`, `transcriptDir`) is refused before any file is written, naming the stand-in."""
    f = Fixture()
    base = dict(mode="design-redteam", roster=[{"key": RT_SEAT, "effort": EFFORT_HI}], pins={"panel": PANEL},
                efforts={RT_SEAT: EFFORT_HI}, subjectFiles=[str(f.plan)],
                ledger={"stage": "design", "subject": "doc:" + str(f.plan), "files": [str(f.plan)]})
    for key, value in (("target", "native"), ("engine", ".claude/workflows/review_fanout.js"),
                       ("checker", {"model": PANEL, "effort": EFFORT}), ("transcriptDir", "somewhere")):
        proc = f.prepare_as_written(**dict(base, **{key: value}))
        text = proc.stdout + proc.stderr
        check("a spec naming retired `%s` is refused naming review_fanout and its stand-in" % key,
              proc.returncode != 0 and "review_fanout" in text and "sidecar_fanout.py" in text,
              text[-500:])
        check("the refused `%s` spec wrote no brief or jobs file" % key,
              not f.out.exists() or not any(x.is_file() for x in f.out.rglob("*")),
              sorted(x.name for x in f.out.glob("*")) if f.out.exists() else "")


def spec_refused_before_any_write():
    f = Fixture()
    common = dict(mode="explore", lenses=["exp-integration-surface"],
                  pins={"panel": PANEL}, efforts={"panel": EFFORT}, spillDir=str(f.scratch("run", "spill")))
    proc = f.prepare(subjectFiles=[], seatFiles={"exp-integration-surface": [str(f.plan)]}, fold={"tier": "architect", "model": PANEL, "effort": EFFORT_HI}, **common)
    check("a fold with no subjectFiles is refused naming `subjectFiles`",
          proc.returncode != 0 and "subjectFiles" in proc.stderr, proc.stderr[-400:])
    check("the refused fold spec wrote no brief", not f.out.exists() or not any(x.is_file() for x in f.out.rglob("*")),
          sorted(x.name for x in f.out.glob("*")) if f.out.exists() else "")
    top = f.prepare(agentType="lane-author", **common)
    check("a spec naming the retired `agentType` is refused naming `kind`",
          top.returncode != 0 and "agentType" in top.stderr and "kind" in top.stderr, top.stderr[-400:])
    seat = f.prepare(seats=[{"key": "exp-integration-surface", "agentType": "lane-author"}],
                     pins={"panel": PANEL}, efforts={"panel": EFFORT}, mode="explore")
    check("a seat naming the retired `agentType` is refused naming `kind`",
          seat.returncode != 0 and "agentType" in seat.stderr and "kind" in seat.stderr, seat.stderr[-400:])


def plan_check_with_no_fold_names_the_reviewed_files():
    """A review with a ledger and no fold still hands over the blob each file was read at: `review_panel.py` refuses a
    ledger with neither, and the seats would have run for a row nothing records."""
    f = Fixture()
    proc = f.prepare(mode="plan-check", roster=plan_check_roster(), pins={"panel": PANEL}, efforts={"panel": EFFORT},
                     ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan), "files": [str(f.plan)]},
                     subjectPlans=["code:" + str(f.plan)], spillDir=str(f.scratch("run", "spill")))
    good, detail = ok(proc)
    call = f.launch(proc)
    named = call.ledger_blobs if call is not None else None
    blobs = json.loads(Path(named).read_text(encoding="utf-8")) if named and Path(named).is_file() else {}
    sha = subprocess.run(["git", "hash-object", str(f.plan)], cwd=str(f.root), capture_output=True, text=True).stdout.strip()
    check("plan-check: a spec with no fold hands over the reviewed file's blob",
          good and list(blobs.values()) == [sha], detail or (named, blobs, sha))


def default_panels_run_through_the_fanout():
    """A spec naming no `target` prepares the fan-out's jobs file and prints the fan-out call, never a Workflow call:
    the fan-out places each seat by the ladder's selection line. the engine path `target: "native"` is retired."""
    sys.path.insert(0, str(TOOLS))
    import sidecar_fanout
    builds = []
    if "plan_check" in SHIPPED:
        f = Fixture()
        builds.append(("plan-check", f, dict(
            mode="plan-check", roster=plan_check_roster(), pins={"panel": PANEL}, efforts={"panel": EFFORT},
            ledger={"stage": "plan-check", "subject": "plan:" + str(f.plan), "files": [str(f.plan)]},
            subjectPlans=["code:" + str(f.plan)], fold={"tier": "executor", "model": PANEL, "effort": EFFORT},
            spillDir=str(f.scratch("run", "spill")))))
    if "review" in SHIPPED:
        f = Fixture()
        builds.append(("pr-review", f, dict(
            mode="pr-review", roster=[{"key": REVIEW_SEAT, "mandates": ["cq.C"], "effort": EFFORT}],
            pins={"panel": PANEL}, efforts={"panel": EFFORT}, prNum=1, branch="proof",
            ledger={"stage": "pr-review", "subject": "pr:1", "files": ["src/thing.py"]},
            fold={"tier": "executor", "model": PANEL, "effort": EFFORT},
            spillDir=str(f.scratch("run", "spill")))))
        f = Fixture()
        builds.append(("pr-ready", f, dict(
            mode="pr-ready", seats=PR_READY_SEATS, pins={"data-reach": PANEL, "wire-reach": PANEL},
            efforts={"panel": EFFORT_HI},
            ledger={"stage": "pr-ready", "subject": "session:prepsess", "files": ["src/thing.py"]},
            fold={"tier": "executor", "model": PANEL, "effort": EFFORT_HI},
            spillDir=str(f.scratch("run", "spill")))))
    if "redteam" in SHIPPED:
        f = Fixture()
        builds.append(("design-redteam", f, dict(
            mode="design-redteam", roster=[{"key": RT_SEAT, "effort": EFFORT_HI}], pins={"panel": PANEL},
            efforts={RT_SEAT: EFFORT_HI},
            ledger={"stage": "design", "subject": "doc:" + str(f.plan), "files": [str(f.plan)]},
            subjectFiles=[str(f.plan)], fold={"tier": "architect", "model": PANEL, "effort": EFFORT_HI},
            spillDir=str(f.scratch("run", "spill")))))
    if "session_audit" in SHIPPED:
        f = Fixture()
        (f.tasks / "task-1.json").write_text(json.dumps({"id": "task-1", "title": "planted",
                                                         "requirements": ["Ship it."], "exclusions": []}),
                                             encoding="utf-8")
        harness = f.write(".claude/rules/planted.md", "# Rule\n\nplanted\n")
        f.git("add", "-A")
        f.git("commit", "-qm", "harness change")
        builds.append(("session-audit", f, dict(
            mode="session-audit", roster=[{"key": "sa-harness-quality", "effort": EFFORT}],
            pins={"panel": PANEL}, efforts={"panel": EFFORT}, task="task-1",
            sessionAudit={"sessionBase": f.base, "baseRef": f.base, "files": [".claude/rules/planted.md"],
                          "session": "prepsess", "task": "task-1", "plan": str(f.plan)},
            ledger={"stage": "candidate", "subject": "session:prepsess", "files": [str(harness)]},
            fold={"tier": "executor", "model": PANEL, "effort": EFFORT},
            spillDir=str(f.scratch("run", "spill")))))
    check("every review mode the registries ship is built", len(builds) >= 1, [b[0] for b in builds])
    for mode, f, fields in builds:
        proc = f.prepare_as_written(**fields)
        jobs_path = f.out / "jobs_p.json"
        document = json.loads(jobs_path.read_text(encoding="utf-8")) if jobs_path.is_file() else None
        jobs = document["jobs"] if isinstance(document, dict) else document
        check("%s: with no target, prepare writes the fan-out's jobs file (alias, promptFile, kind reviewer, schemaFile)"
              % mode, proc.returncode == 0 and isinstance(jobs, list) and jobs
              and all(j.get("kind") == "reviewer" and j.get("alias") and j.get("promptFile") and j.get("schemaFile")
                      and "rows" not in j and "plan" not in j for j in jobs), (proc.stdout[-300:], proc.stderr[-800:]))
        check("%s: no Workflow call and no engine args are written" % mode,
              "Workflow(" not in proc.stdout and not (f.out / "args.json").exists(), proc.stdout[-400:])
        line = next((l[len("launch: "):] for l in proc.stdout.splitlines() if l.startswith("launch: python3")), "")
        try:
            parsed = parse_call(shlex.split(line))
        except SystemExit:
            parsed = None
        check("%s: the next call is the fan-out's --review run, its own wait, carrying the spec's ledger" % mode,
              parsed is not None and parsed.review and parsed.wait and parsed.ledger_stage
              == fields["ledger"]["stage"], line)


def printed_tiers_are_the_guards():
    """The `tiers pinned` line names the slices the fan-out's doctrine gate asks for the printed call: the gate's own
    `launch_tiers` over that call (a job's written tier, else its kind row's, and a fold's author row)."""
    import re
    sys.path[:0] = [str(TOOLS), str(TOOLS.parent / "hooks")]
    import launch_checks as gate
    cases = {
        "a fold on the sidecar route": dict(
            roster=[{"key": RT_SEAT, "effort": EFFORT_HI}], fold={"tier": "architect", "model": PANEL, "effort": EFFORT_HI}),
        "seats with no fold": dict(roster=[{"key": RT_SEAT, "effort": EFFORT_HI}]),
    }
    for name, extra in cases.items():
        f = Fixture()
        proc = f.prepare(mode="design-redteam", target="sidecar", pins={"panel": PANEL}, efforts={RT_SEAT: EFFORT_HI},
                         ledger={"stage": "design", "subject": "doc:" + str(f.plan), "files": [str(f.plan)]},
                         subjectFiles=[str(f.plan)], spillDir=str(f.scratch("run", "spill")), **extra)
        good, detail = ok(proc)
        line = next((l[len("launch: "):] for l in proc.stdout.splitlines() if l.startswith("launch: python3")), "")
        match = re.search(r"tiers pinned: ([a-z, ]+)", proc.stdout)
        printed = {t.strip() for t in match.group(1).split(",") if t.strip()} if match else set()
        import review_panel
        asked = set(gate.launch_tiers(gate.fanout_jobs(shlex.split(line)[2:], str(f.root),
                                                       run=review_panel.Panel())) or ())
        check("the pinned-tier line is the doctrine gate's own set: " + name,
              good and bool(asked) and printed == asked, "printed %s, the gate asks %s\n%s" % (sorted(printed), sorted(asked), detail))


def prepare_fields(f, **more):
    return dict(dict(mode="design-redteam", roster=[{"key": RT_SEAT, "effort": EFFORT_HI}], target="sidecar",
                     pins={"panel": PANEL}, efforts={RT_SEAT: EFFORT_HI},
                     fold={"tier": "architect", "model": PANEL, "effort": EFFORT_HI},
                     ledger={"stage": "design", "subject": "doc:" + str(f.plan), "files": [str(f.plan)]}, subjectFiles=[str(f.plan)],
                     spillDir=str(f.scratch("run", "spill"))), **more)


def prepare_cli(f, *flags):
    """`prepare` as the CLI process on the fixture's last-written spec, with extra flags."""
    return subprocess.run([sys.executable, str(TOOLS / "lens_briefs.py"), "prepare", "--spec", str(f.spec_path),
                           "--out", str(f.out), *flags], capture_output=True, text=True, encoding="utf-8",
                          cwd=str(f.root), env=f.env)


def prepare_launches():
    """A prepare whose launch preconditions hold starts the fan-out itself, once, with the call it used to print; the
    stop-after-prepare flag starts nothing. (The launcher is stubbed at `launch_fanout`.)"""
    import sidecar_argv
    import sidecar_fanout
    f = Fixture()
    del LAUNCHED[:]
    proc = f.prepare_as_written(**prepare_fields(f))
    called = LAUNCHED[0] if LAUNCHED else []
    try:
        parsed = parse_call(called) if called else None
    except SystemExit:
        parsed = None
    check("launch: a prepare whose preconditions hold launches the fan-out once, as the --review run it printed",
          proc.returncode == 0 and len(LAUNCHED) == 1 and parsed is not None and parsed.review and parsed.wait
          and parsed.ledger_stage == "design" and bool(parsed.fold_subject), (LAUNCHED, proc.stdout[-300:], proc.stderr[-400:]))
    def prints(line, name):
        parts = shlex.split(line)
        return len(parts) > 2 and parts[0] == "python3" and Path(parts[1]).is_absolute() \
            and Path(parts[1]).name == name

    check("launch: the output names the launched call and asks the session to run no next call",
          any(l.startswith("launch: ") and prints(l[len("launch: "):], "review_panel.py")
              for l in proc.stdout.splitlines())
          and not any(l.startswith("next: python3") for l in proc.stdout.splitlines()), proc.stdout[-500:])
    command = "python3 .claude/tools/lens_briefs.py prepare --spec %s --out %s" % (shlex.quote(str(f.spec_path)), shlex.quote(str(f.out)))
    seen = sidecar_argv.fanout_calls(command)
    jobs_seen = Path(seen[0][1][0]).resolve() if seen else None
    check("launch: the hooks read the prepare call as the fan-out call it makes: the same jobs file, --review and --wait",
          len(seen) == 1 and jobs_seen == (f.out / "jobs_p.json").resolve() and called and jobs_seen == (f.root / called[2]).resolve()
          and seen[0][0] == "review_panel.py" and "--wait" in seen[0][1], (seen, called))

    del LAUNCHED[:]
    held = prepare_cli(f, "--no-launch")
    check("launch: --no-launch prints the next call and starts nothing",
          held.returncode == 0 and any(l.startswith("next: ") and prints(l[len("next: "):], "review_panel.py")
                                       for l in held.stdout.splitlines()),
          (held.stdout[-300:], held.stderr[-300:]))
    check("launch: --no-launch is no launch to the hooks",
          not sidecar_argv.fanout_calls(command + " --no-launch"))

    del LAUNCHED[:]


def a_review_with_no_fold_names_its_reviewed_files():
    """`review_panel.py` refuses ledger flags that name no reviewed file. A fold names them; without one `prepare`
    writes the blob map itself, over the ledger's files as they are when the seats are briefed."""
    f = Fixture()
    f.plan.write_text(f.plan.read_text(encoding="utf-8") + "\nan uncommitted line\n", encoding="utf-8", newline="\n")
    proc = f.prepare(**prepare_fields(f, fold=None))
    call = f.launch(proc)
    path = Path(call.ledger_blobs) if call is not None and call.ledger_blobs else None
    check("ledger: a review with no fold launches with the blob map of its ledger files",
          path is not None and path.is_absolute() and json.loads(path.read_text(encoding="utf-8"))
          == {"docs/plan.md": f.git("hash-object", str(f.plan)).strip()}, ok(proc))


def launch_runs_in_the_session_project():
    """A prepare started outside the checkout its spec names still prepares a call for the session's project: it
    judges the receipt and starts the fan-out in `CLAUDE_PROJECT_DIR`, and every path it prints is absolute, so the
    printed call runs from the session's project. The doctrine gate reads the launch's working directory, so a call
    run from the spec's checkout would be judged against a context the session never loaded."""
    f = Fixture()
    elsewhere = Path(tempfile.mkdtemp(prefix="prep_elsewhere_")).resolve()  # another checkout's cwd, no .claude tree
    f.spec(**prepare_fields(f))
    del LAUNCHED[:], LAUNCH_CWD[:]
    held = _hook_call.run_main(lens_briefs, ["prepare", "--spec", str(f.spec_path), "--out", str(f.out), "--no-launch"],
                               env=f.env, cwd=elsewhere)
    line = next((l[len("next: "):] for l in held.stdout.splitlines() if l.startswith("next: ") and "review_panel.py" in l), "")
    parts = shlex.split(line) if line else []
    jobs_arg = next((part for part in parts if part.endswith("jobs_p.json")), "")
    out_arg = parts[parts.index("--out-dir") + 1] if "--out-dir" in parts else ""
    check("launch: the printed next call names the fan-out and the run's jobs file by absolute path, so it runs from "
          "the session's project",
          held.returncode == 0 and len(parts) > 2 and Path(parts[1]).is_absolute() and Path(parts[1]).is_file()
          and Path(jobs_arg).is_absolute() and Path(jobs_arg).parent == f.out.resolve()
          and Path(out_arg).is_absolute() and Path(out_arg) == f.out.resolve(),
          (line, held.stdout[-400:], held.stderr[-800:]))
    del LAUNCHED[:], LAUNCH_CWD[:]
    proc = _hook_call.run_main(lens_briefs, ["prepare", "--spec", str(f.spec_path), "--out", str(f.out)],
                               env=f.env, cwd=elsewhere)
    check("launch: the launcher is handed the session's project, not the checkout the prepare process runs in",
          proc.returncode == 0 and LAUNCH_CWD == [f.root] and bool(LAUNCHED)
          and Path(LAUNCHED[0][2]).is_absolute() and Path(LAUNCHED[0][2]).parent == f.out.resolve(),
          (LAUNCH_CWD, LAUNCHED, proc.stdout[-300:], proc.stderr[-800:]))


def launch_refused():
    """A prepare whose launch precondition fails prints the fan-out's refusal, exits non-zero and starts no driver:
    the real launcher (the fan-out as its own process) over a planted checkout that lacks the fold's brief template."""
    f = Fixture()
    check("launch: the real launcher seam exists", callable(REAL_LAUNCH), REAL_LAUNCH)
    if not callable(REAL_LAUNCH):
        return
    lens_briefs.launch_fanout = REAL_LAUNCH
    try:
        proc = f.prepare_as_written(**prepare_fields(f))
    finally:
        lens_briefs.launch_fanout = _stub_launch
    started = list(f.out.glob("*driver*")) + list(f.out.glob("fanout-*.inventory*"))
    landed = f.out / "launch-refused.txt"  # the fan-out's own process prints the refusal; this file is its copy
    refusal = landed.is_file() and "review_fold.md" in landed.read_text(encoding="utf-8")
    check("launch: a failed precondition prints the fan-out's refusal, exits non-zero and starts no driver",
          proc.returncode != 0 and refusal and not started and (f.out / "jobs_p.json").is_file(),
          (proc.returncode, started, proc.stdout[-300:], proc.stderr[-400:]))

def main():
    check("test_lens_briefs_prepare.py finds the tool it proves", (TOOLS / "lens_briefs.py").is_file())
    for case in (mode_explore, explore_merged_seat, explore_manual_seat, mode_plan_check,
                 plan_check_with_no_fold_names_the_reviewed_files, owner_pick_survives_the_ledger_plan, mode_pr_review, mode_design_redteam, mode_pr_ready,
                 mode_session_audit, over_window_refusal, refusals_state_their_shape, sidecar_target, stale_kfm_snapshot,
                 task_text_not_backticked, task_default_checks, plan_check_default_carry,
                 base_sizes_past_a_command_line,
                 mixed_roster_code_seat_keeps_its_files, a_packet_seat_keeps_the_files_its_spec_names,
                 a_merged_seat_reads_the_subject_its_code_lens_covers,
                 session_audit_code_seat_reads_the_frozen_diff, session_audit_code_seat_reads_no_citers,
                 spec_refused_before_any_write, retired_engine_keys_refuse,
                 harness_seat_with_no_file, doc_defined_none_placeholder, default_panels_run_through_the_fanout,
                 printed_tiers_are_the_guards, record_contract, prepare_launches,
                 a_review_with_no_fold_names_its_reviewed_files, launch_runs_in_the_session_project,
                 launch_refused):
        if NEEDS.get(case.__name__, "") and NEEDS[case.__name__] not in SHIPPED:
            print("skip %s: the %s lens registry is not installed" % (case.__name__, NEEDS[case.__name__]))
            continue
        try:
            case()
        except Exception as exc:  # a crash is a failure, never a skip
            check("%s ran" % case.__name__, False, repr(exc))
    print("\n%d failed" % len(FAILURES) if FAILURES else "\nall pass")
    for failure in FAILURES:
        print("  FAIL " + failure)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
