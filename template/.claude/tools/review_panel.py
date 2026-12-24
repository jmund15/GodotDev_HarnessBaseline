#!/usr/bin/env python3
"""Run a review panel over a jobs file: one seat per job, then one consolidation, fold and post-check.

    python3 .claude/tools/review_panel.py <jobs.json> [--out-dir D] [--root D] [--detach | --wait] [--dry-run]
        [--fold TEMPLATE] [--fold-alias A --fold-effort E --fold-subject ROOT::MANIFEST::FILE[,FILE...]]
        [--ledger-stage S --ledger-subject X --ledger-roster R [--ledger-head C]
         [--ledger-blobs M] [--ledger-task T]]
    python3 .claude/tools/review_panel.py <jobs.json> <the same flags> --review-close --workflow-dir DIR

The jobs file, the launch, the wait and the seats' placement are `sidecar_fanout.py`'s: this tool adds the review's
stages to one fan-out through `sidecar_fanout.Fanout`. Seats run as sidecar processes or as `dispatch.js` agents of
this session; with a native seat the launch prints the NATIVE call and the `--review-close` call that consolidates
every seat once they have all ended.

A SEAT'S JOB carries `mandates` (catalog or lens keys the seat reports in checked.mandates, findings|clean|
not-reached per key; a merged seat with no map reaches none) and may carry `mustRead`: the subject files the seat
must read (each must exist under the job's workdir, else the root, or the launch refuses before any seat runs),
`{"path", "lines"}` entries (`lens_briefs.py must-read`); an entry whose lines its stream's Read calls do not
cover and no legal gap names fails the seat (commands/agents/review_agents.md *Seat coverage contract*). A seat
names one `alias` + `effort`, never `rows`, and seats never chain.

FOLD (with --fold-alias, --fold-effort and --fold-subject; --fold names another brief than
.claude/commands/agents/review_fold.md) routes each review view row to exactly one --fold-subject (the subject whose
files hold the row's cited file), writes its findings and quote verdicts, and launches one `author` job
per subject that received rows, its workdir the subject's root. The subject's snapshot manifest
(`post_check.py snapshot`, taken before the run) names the pre-fold bytes; this tool copies no file.
`--plan` is retired.

REVIEW LAUNCH CHECKS. Before any seat runs, the launch defaults the claims and quote root to the one
workdir every job names (an explicit --root wins; mixed workdirs without --root refuse), and refuses,
naming every bad entry at once: a --ledger-roster mandate that is not a lens-registry mandate id, a
--ledger-blobs entry that is not a blob object of the root (a gitlink or a missing object), and a
`mustRead` or context path that does not exist (`review_result.launch_problems`). A blob under a submodule
is checked in the submodule's store. --ledger-* flags without --ledger-blobs or --fold-subject refuse
too: the post-check would find no reviewed file.

POST-CHECK. Every run, folded or not, ends by calling `post_check.review` in-process and
writing `<out-dir>/post_check.json`: quote verdicts over every finding, the fold checks, the ledger rows
`--ledger-*` name and the next round's seats. A folded run also writes `fold_digest.json` with one
disposition per source F-id; the check's failures, never the author's exit or digest, decide the fold.

EXIT: 0 coverage is complete and the post-check passed. 1 a seat or the fold failed, coverage is partial (each
failed seat prints an `uncovered:` line naming its unread entries; it is never re-dispatched), or the
post-check failed. 2 and 13 as `sidecar_fanout.py`.
"""
import argparse
import json
import os
import shlex
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sidecar_fanout as fanout  # noqa: E402
import dispatch_result  # noqa: E402
import finding_bar  # noqa: E402  -- the run's bar line for the fold prompt
import fold_check  # noqa: E402  -- the shared post-fold checker; its verdict decides the fold
import model_registry  # noqa: E402
import post_check  # noqa: E402  -- closes every run: verdicts, fold checks, ledger rows, next seats
import review_result  # noqa: E402  -- source IDs, coverage and quote verdicts
import seat_findings  # noqa: E402  -- a seat's findings recorded one by one beside its brief
import sidecar_completion  # noqa: E402
import job_state  # noqa: E402
from sidecar_argv import USAGE_LIMIT_EXIT  # noqa: E402

REVIEW_CLAIM = "review.claim"
CLAIM_ENV = "SIDECAR_REVIEW_CLAIM"  # the launch's claim token, which its detached driver carries
FOLD_LABEL = "review-fold-{}"
FOLD_TEMPLATE = ".claude/commands/agents/review_fold.md"


def data_block(value):
    """`value` as fenced JSON: the reader parses it as data, and a finding that quotes a command is never read as
    an instruction to run it. Backticks are escaped, so a
    fence quoted inside a finding cannot close the block early; the parsed value is unchanged."""
    return "```json\n" + json.dumps(value, ensure_ascii=False).replace("`", "\\u0060") + "\n```"


def _seat_payer(seat, data):
    """The plan a seat pays: its `plan`, else the one `pick_plan` picks for its alias's route; None when unknown."""
    if seat.get("plan"):
        return seat["plan"]
    try:
        transport = model_registry.resolve(seat["alias"], data)["transport"]
        return fanout.pick_plan(seat.get("label", "?"), transport, model_registry.plans_of(transport, data), data,
                         job=seat, quiet=True)
    except Exception:
        return None


def fold_payer(args, seats=(), data=None):
    """The plan every seat pays when they agree on one and it is legal for the fold's transport, else None.
    The review's currency is a PREFERENCE the fold's placement weighs among the plans that hold the fold job
    now (`plan_job(prefer=...)`), never a name: a plan at its dispatch floor must not be launched onto, and an
    unnamed job keeps the other fitting plans as fallbacks."""
    payers = {_seat_payer(seat, data) for seat in seats}
    payer = payers.pop() if len(payers) == 1 else None
    if payer and data:
        try:
            legal = model_registry.plans_of(model_registry.resolve(args.fold_alias, data)["transport"], data)
        except Exception:
            legal = []
        payer = payer if payer in legal else None
    return payer


def fold_probe(args, seats=(), data=None):
    """The author job shape --fold launches, planned once before any seat spends. It names no plan: the fold is
    placed through the capacity check with the review's currency as its preference (`fold_payer`), so it never
    launches onto a plan at its dispatch floor and a capacity-refused launch is re-placed onto another fitting
    plan."""
    return {"label": FOLD_LABEL.format(0), "alias": args.fold_alias, "effort": args.fold_effort,
            "promptFile": args.fold, "kind": "author",
            "contextFiles": [args.fold]}


def run_review_fold(review, args, data, out_dir, seats=()):
    """Route each view row to one subject and launch one author per affected subject, its workdir the subject's
    root. Python writes the findings and the quote verdicts; the author writes only its subject files and its
    digest. `fold_jobs.json` names each subject for `post_check.review`, which decides the fold."""
    rows = review["view"]
    subjects = [fold_check.parse_subject_spec(spec) for spec in args.fold_subject]
    routed, _unrouted, _ambiguous = fold_check.route(rows, subjects)
    jobs = []
    for index, subject in enumerate(subjects, 1):
        label = FOLD_LABEL.format(index)
        jobs.append({"subject": subject, "label": label, "digest": str(out_dir / f"{label}_digest.json"),
                     "rows": [row for row in rows if routed.get(row["id"]) == index - 1]})
    _independent, verdicts = fold_check.independent_verdicts(rows, subjects, out_dir / "fold_input")
    rigor = finding_bar.run_rigor(args.ledger_task, getattr(args, "root", None) or fanout.REPO)
    payer = fold_payer(args, seats, data)
    authors = []
    for job in jobs:
        if not job["rows"]:
            with open(job["digest"], "w", encoding="utf-8", newline="\n") as stream:
                json.dump({"applied": [], "deferred": [], "changedPaths": []}, stream)
            continue
        subject = job["subject"]
        rows = finding_bar.stamp(job["rows"], rigor)
        findings = out_dir / f"{job['label']}_findings.json"
        findings.write_text(json.dumps({"findings": rows}, indent=2, ensure_ascii=False)
                            + "\n", encoding="utf-8", newline="\n")
        writes = [fanout._posix(subject.root / item) for item in subject.files + subject.new_paths]
        prompt = out_dir / f"{job['label']}_prompt.md"
        prompt.write_text("\n".join(line for line in [
            f"FOLD STAGE of a review. Read {fanout._posix(args.fold)} with the Read tool and follow it.",
            f"Root: {fanout._posix(subject.root)}",
            f"Snapshot: {fanout._posix(subject.manifest_path)}",
            f"Files: {', '.join(subject.files)}",
            f"New paths: {', '.join(subject.new_paths)}" if subject.new_paths else None,
            f"Findings file: {fanout._posix(findings)}",
            f"Verdicts file: {fanout._posix(verdicts)}",
            f"Digest file: {fanout._posix(job['digest'])}",
            f"Bar: {rigor} — each finding's `counts` says whether it counts at it (review_fold.md step 3)." if rigor else None,
            "The findings and verdicts files already exist: read them and never rewrite them. The snapshot is the "
            "caller's: never write it.",
            f"Write only: {', '.join(writes + [fanout._posix(job['digest'])])}.",
            "",
            f"CONSOLIDATED FINDINGS ({len(job['rows'])} ids: "
            + ", ".join(row["id"] for row in job["rows"]) + "):",
            data_block(rows),
            "",
        ] if line is not None), encoding="utf-8", newline="\n")
        authors.append((job, dict(fold_probe(args, seats, data), label=job["label"], promptFile=str(prompt),
                                  workdir=str(subject.root))))
    planned = fanout.add_concurrency_guard([fanout.plan_job(spec, data, out_dir, prefer=payer)
                                     for _job, spec in authors],
                                    [spec for _job, spec in authors], args.max_parallel, out_dir)
    if getattr(args, "dry_run", False):
        fanout.print_plan(planned, args.max_parallel)
        return None
    results = fanout.run_jobs(planned, args.max_parallel, out_dir, after_seats=True) if planned else {}
    author_failures = []
    for job, spec in authors:
        run = results.get(spec["label"]) or {}
        if run.get("exit") != 0:
            author_failures.append({"kind": "fold-author-failed", "subject": str(job["subject"].root),
                                    "detail": f"{spec['label']} exited {run.get('exit')!r}"})
    with open(out_dir / "fold_jobs.json", "w", encoding="utf-8", newline="\n") as stream:
        json.dump([dict(job["subject"].describe(), digest=job["digest"],
                        foldActor={"run": (results.get(job["label"]) or {}).get("record"),
                                   "label": job["label"], "source": "sidecar"},
                        artifacts=[str(out_dir / f"{job['label']}_findings.json"), str(verdicts)]) for job in jobs],
                  stream, indent=2)
        stream.write("\n")
    return {"jobs": jobs, "authors": authors, "results": results, "failures": author_failures,
            "independent": (_independent, str(verdicts))}


def finish_fold(review, fold, report, out_dir):
    """`fold_digest.json`: its status comes from the post-check's fold report and the author exits; each author's digest
    supplies only the applied ids `appliedWithAlternative` lists."""
    fold_report = json.loads(Path(report["foldReport"]).read_text(encoding="utf-8")) if report.get("foldReport") else {
        "failures": [], "dispositions": [], "independentVerdictPath": None}
    applied_ids = []
    for job in fold["jobs"]:
        try:
            value = json.loads(Path(job["digest"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        applied_ids += [entry.get("id") for entry in value.get("applied") or []
                        if isinstance(entry, dict) and isinstance(entry.get("id"), str)]
    failures = fold_report["failures"] + fold["failures"]
    if report.get('outcome', report['status']) != 'pass' and not failures:
        failures.append({'kind': 'post-check-incomplete', 'detail': f"post-check outcome is {report.get('outcome', report['status'])}"})
    digest = {"status": "fail" if failures else "pass", "failures": failures,
              "dispositions": fold_report["dispositions"],
              "appliedWithAlternative": review_result.applied_with_alternative(review["view"], applied_ids),
              "foldCheck": report.get("foldReport"),
              "report": str(out_dir / "post_check.json"),
              "independentVerdictPath": fold_report.get("independentVerdictPath"),
              "authors": [{"label": spec["label"], "subject": str(job["subject"].root), "digest": job["digest"],
                           "exit": (fold["results"].get(spec["label"]) or {}).get("exit")}
                          for job, spec in fold["authors"]]}
    with (out_dir / "fold_digest.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(digest, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    return digest


def publish_review_children(review, checked, results, out_dir, root, fold):
    report = json.loads(Path(checked['verification']['report']).read_text(encoding='utf-8'))
    by_source = {row['id']: row for row in checked['claims']}
    rows, verdicts = [], {}
    for source in review['sources']:
        original = by_source[source['id']]
        index = source['index'] + 1
        key = f"{source['seat']}#{index}"
        rows.append(dict(source['finding'], id=source['id'], lens=source['seat'], index=index,
                         sourceKey=key, __key=key, root=original.get('root', str(root))))
        verdicts[key] = report['verdicts'][source['id']]
    expanded = dict(report, verdicts=verdicts)
    fanout.publish_child_checks({'claims': rows}, results, out_dir, report=expanded)


def close_review(args, out_dir, *, independent=None, expect_total=None):
    """Run `post_check.review` over this run's `review.json` (and `fold_jobs.json`), writing `post_check.json`."""
    argv = ["review", "--sidecar-dir", str(out_dir), "--out", str(out_dir / "post_check.json")]
    for flag, value in (("--stage", args.ledger_stage), ("--subject", args.ledger_subject),
                        ("--roster", args.ledger_roster), ("--task", args.ledger_task),
                        ("--head", args.ledger_head),
                        ("--blobs", args.ledger_blobs)):
        if value:
            argv += [flag, value]
    if expect_total is not None:
        argv += ['--expect-total', str(expect_total)]
    if getattr(args, 'root', None):
        argv += ['--root', args.root]
    code = post_check.main(argv, independent=independent)
    if code == 2:
        raise fold_check.Unusable("post_check refused the review (its reason is printed above)")
    return code


def land_native_seats(jobs, run_dir, out_dir, data):
    """Write the files a sidecar seat leaves for each of `jobs` the `dispatch.js` run in `run_dir` delivered, so the
    one review tail reads every seat the same way: `<label>.out.json` (a `result` event holding the seat's object)
    and `<label>.record.json` (exit, schema validity, the pinned alias, the served model its agent metadata names,
    and `transcript`, the agent's own tool-call stream the tail judges reads from). A seat already holding an
    `.out.json`, or one the run never started, is left alone. Returns the landed labels."""
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    try:
        agents = dispatch_result.journal_agents(run_dir / "journal.jsonl")
    except OSError as err:
        raise fanout.JobError(f"--workflow-dir {fanout._posix(run_dir)}: its journal is unreadable: {err}")
    landed = []
    for job in jobs:
        label = job["label"]
        if label not in agents or (out_dir / f"{label}.out.json").exists():
            continue
        agent, result = agents[label]
        transcript = run_dir / f"agent-{agent}.jsonl"
        record = {"exitCode": 0 if result is not None else 1, "schemaValid": result is not None, "native": True,
                  "requestedModel": job.get("alias"), "tier": job.get("tier"), "effort": job.get("effort"),
                  "agentId": agent, "workflowRun": run_dir.name,
                  "transcript": fanout._posix(transcript) if transcript.is_file() else None}
        try:
            record["transport"] = model_registry.resolve(job["alias"], data)["transport"]
        except Exception:
            pass
        try:
            served = json.loads((run_dir / f"agent-{agent}.meta.json").read_text(encoding="utf-8")).get("model")
            if isinstance(served, str) and served.strip():
                record["servedModel"] = served
        except (OSError, ValueError, AttributeError):
            pass
        if result is not None:
            event = {"type": "result", "is_error": False,
                     ("result" if isinstance(result, str) else "structured_output"): result}
            (out_dir / f"{label}.out.json").write_text(json.dumps(event, ensure_ascii=False) + "\n",
                                                       encoding="utf-8", newline="\n")
        fanout.write_json(out_dir / f"{label}.record.json", record)
        landed.append(label)
    return landed


def seat_running(out_dir, label):
    """True while `label`'s newest sidecar attempt runs or waits for room."""
    record = fanout.latest_attempt_record_path(out_dir, label)
    return bool(record) and job_state.Run(record).state in ("running", "waiting")


def seat_results(jobs, out_dir):
    """{label: result} for every seat, read from the files a run left in `out_dir`: the shape `run_jobs` returns
    for the fields the review tail reads. A seat with no record and no output never ran."""
    out_dir, results = Path(out_dir), {}
    for job in jobs:
        label = job["label"]
        out_path = out_dir / f"{label}.out.json"
        record_path = fanout.latest_attempt_record_path(out_dir, label)
        if record_path is None and (out_dir / f"{label}.record.json").is_file():
            record_path = out_dir / f"{label}.record.json"
        try:
            record = json.loads(record_path.read_text(encoding="utf-8")) if record_path else None
        except (OSError, ValueError):
            record = None
        if record_path is None and not out_path.is_file():
            results[label] = {"exit": None, "error": "never ran: no record and no output in the out dir"}
            continue
        stream = (record or {}).get("transcript") or str(out_dir / f"{label}.stream")
        results[label] = {"exit": (record or {}).get("exitCode"), "stdout": str(out_path),
                          "stream": stream if os.path.isfile(stream) else None,
                          "record": str(record_path) if record is not None else None}
    return results


def recover_returns(jobs, results):
    """`results` with each review seat whose structured return failed or never landed, and who recorded findings
    one by one (`seat_findings.py`), read as returned: exit 0 and `recovered`, which `review_result.prepare_review`
    reads the rows by. A usage-limit stop stays its own outcome, since that seat resumes."""
    recovered = dict(results)
    for job in jobs:
        label = job["label"]
        run = results.get(label) or {}
        if run.get("exit") == USAGE_LIMIT_EXIT or review_result.returned(run) or not job.get("promptFile"):
            continue
        rows = seat_findings.recover(job["promptFile"])
        if rows:
            recovered[label] = {**run, "exit": 0, "recovered": True,
                                "deliveryFlag": f"its structured return failed; {len(rows['findings'])} recorded "
                                                f"finding(s) read from {fanout._posix(seat_findings.path_for(job['promptFile']))}"
                                                + ("" if "checked" in rows else ", no coverage row")}
    return recovered


def close_call(argv, jobs_path):
    """The `--review-close` call that closes the run `argv` started: its flags without the launch-only ones, the
    original jobs file, and one `--workflow-dir` slot for each NATIVE call."""
    # Absolute paths: a session pastes this call from wherever it runs, so neither the tool nor the jobs file may
    # depend on the cwd the fan-out happened to use.
    call, skip = ["python3", fanout._posix(Path(__file__).resolve()), fanout._posix(Path(jobs_path).resolve())], False
    for token in argv:
        if skip:
            skip = False
        elif token in fanout.DETACHING + ("--dry-run",):
            continue
        elif token == "--max-parallel":
            skip = True
        elif os.path.abspath(token) == os.path.abspath(jobs_path) or token.startswith("--max-parallel="):
            continue
        else:
            call.append(token)
    return " ".join(shlex.quote(part) for part in call + ["--review-close", "--workflow-dir", "<transcriptDir>"])


def close_panel(args, jobs, out_dir, data):
    """`--review-close`: land each native seat of the `--workflow-dir` runs, read every seat's result from the out
    dir, and run the review tail. Refused (2) while a sidecar seat still runs, since the tail reads each seat once."""
    landed = []
    for directory in args.workflow_dir:
        try:
            landed += land_native_seats(jobs, directory, out_dir, data)
        except fanout.JobError as err:
            print(str(err), file=sys.stderr)
            return 2
    running = [job["label"] for job in jobs if seat_running(out_dir, job["label"])]
    if running:
        print("--review-close refused: still running: " + ", ".join(running)
              + ". Close once they end (the session watcher wakes you); nothing was consolidated.")
        return 2
    results = recover_returns(jobs, seat_results(jobs, out_dir))
    for label in landed:
        print(f"[close] {label}: landed from its Workflow run")
    text, code = fanout.summarize([(job["label"], None, None) for job in jobs], results, False)
    return finish_review(args, jobs, results, out_dir, data, text, code)


def finish_review(args, jobs, results, out_dir, data, text, code):
    """The one review tail, run over every seat's result whichever transport ran it: consolidate the seats into
    `review.json`, run the fold, close with the post-check and ledger rows, apply the verdicts to the sources and
    the grouped view, print the summary and return the exit code."""
    try:
        review = review_result.consolidate(jobs, results, out_dir, verify=False)
    except (OSError, ValueError) as err:
        print(f"review consolidation failed: {err}", file=sys.stderr)
        return 1
    text += f"\nreview: {review['status']} — {out_dir / 'review.json'}"
    for entry in review["coverage"]:
        if entry["status"] == "failed":
            unread = entry.get("unread") or []
            text += (f"\nuncovered: {entry['label']} failed — "
                     + (f"unread {', '.join(unread)}" if unread else "a gap has no legal reason and the seat has no must-read list")
                     + "; fix the cause before any second run")
    if review["status"] != "complete":
        code = 1
    fold = None
    fold_error = None
    if args.fold and review["view"]:
        try:
            fold = run_review_fold(review, args, data, out_dir, jobs)
        except (OSError, ValueError, fanout.JobError, fold_check.Unusable) as err:
            fold_error = f"review fold failed before its check: {err}"
            print(fold_error, file=sys.stderr)
            code = 1
    try:
        checked = close_review(args, out_dir, independent=(fold or {}).get('independent'),
                               expect_total=len(review['view']))
    except (OSError, ValueError, fold_check.Unusable) as err:
        print(f"post-check failed before its report: {err}", file=sys.stderr)
        for failure in (fold or {}).get("failures") or []:
            print(f"{failure['kind']}: {failure['detail']}", file=sys.stderr)
        return 1
    report_path = out_dir / "post_check.json"
    if fold_error:
        report = json.loads(report_path.read_text(encoding='utf-8'))
        report['status'] = 'fail'
        report.setdefault('errors', []).append({'kind': 'fold-precheck-failed', 'detail': fold_error})
        post_check._write(report_path, report)
    roots = {source: str(job['subject'].root) for job in (fold or {}).get('jobs', [])
             for row in job['rows'] for source in fold_check._sources(row)}
    originals = [dict(source['finding'], id=source['id'],
                      root=roots.get(source['id'], str(args.root or fanout.REPO))) for source in review['sources']]
    applied = sidecar_completion.publish(originals, report_path, out_dir / 'claims.json',
                                         errors=[] if review['status'] == 'complete' else
                                         [f"review coverage is {review['status']}"])
    for directory in args.workflow_dir:
        # `dispatch_result.py consume` reads a native run's verdict from its own directory: the close's claims and verdict.
        post_check._write(Path(directory) / 'review_close.json', applied)
    publish_review_children(review, applied, results, out_dir, args.root or fanout.REPO, fold)
    by_id = {row['id']: row for row in applied['claims']}
    for source in review['sources']:
        source['finding'] = by_id[source['id']]
    for view in review['view']:
        members = [by_id[key]['verdict'] for key in fold_check._sources(view)]
        verdict = next(v for v in ('UNVERIFIED', 'UNCHECKED', 'VERIFIED') if v in members)
        view.update(verdict=verdict, confidence='verified' if verdict == 'VERIFIED' else 'unverified')
    review['verification'] = applied['verification']
    review['verdicts'] = [{'id': row['id'], 'verdict': row['verdict']} for row in applied['claims']]
    review['verdictPath'] = str(report_path)
    review['quoteCounts'] = applied['verification']['counts']
    post_check._write(out_dir / 'review.json', review)
    report = json.loads(report_path.read_text(encoding='utf-8'))
    outcome, counts = report.get('outcome', report['status']), report.get('counts') or {}
    text += (f"\npost-check: {outcome} — claims {counts.get('VERIFIED', 0)} verified, {counts.get('UNVERIFIED', 0)} "
             f"unverified, {counts.get('UNCHECKED', 0)} unchecked; {len(report.get('held') or [])} held — {report_path}")
    if checked != 0 or outcome != 'pass':
        code = 1
    if fold is not None:
        digest = finish_fold(review, fold, report, out_dir)
        text += f"\nfold: {digest['status']} — {out_dir / 'fold_digest.json'}"
        if digest["status"] != "pass":
            code = 1
    print(text)
    return code


class Panel(fanout.Fanout):
    """The stages a review adds to one fan-out."""
    after_seats = True

    @property
    def tool(self):
        return Path(__file__).resolve()

    def parser(self):
        return build_parser()

    def extra_jobs(self, args):
        if not (args.fold_alias and args.fold_effort and args.fold_subject):
            return []
        return [(FOLD_LABEL.format(index), args.fold_alias, "author")
                for index in range(1, len(args.fold_subject) + 1)]

    def check_jobs(self, args, jobs, lanes, out_dir):
        if lanes:
            raise fanout.JobError("a review takes no chains: it consolidates independent seats")
        if any(isinstance(j, dict) and "rows" in j for j in jobs):
            raise fanout.JobError("a review seat names one `alias` + `effort`; `rows` is for flat and chained fan-outs")
        args.root = review_result.review_root(jobs, args.root)
        problems = review_result.launch_problems(jobs, root=args.root, roster=args.ledger_roster,
                                                 blobs=args.ledger_blobs)
        if problems:
            raise fanout.JobError("review launch refused before any seat ran:\n  " + "\n  ".join(problems))
        review_result.validate_review_jobs(jobs)
        review_paths = ("review.json", "review_sources.json", "review_verdicts.json",
                        "fold_digest.json", "post_check.json", "fold_jobs.json")
        reserved = [job.get("label") for job in jobs
                    if str(job.get("label", "")).startswith(FOLD_LABEL.format(""))]
        if reserved and args.fold:
            raise fanout.JobError("seat labels collide with the fold author labels: " + ", ".join(reserved))
        occupied = [name for name in review_paths if (out_dir / name).exists()]
        claim = out_dir / REVIEW_CLAIM
        # review.json lands only at a run's end, so a launch while an earlier review still runs
        # in this out-dir sees none of review_paths; the claim, made at launch, is what it sees.
        if (not args.review_close and claim.exists()
                and claim.read_text(encoding="utf-8") != os.environ.get(CLAIM_ENV)):
            occupied.append(REVIEW_CLAIM)
        if occupied:
            raise fanout.JobError("review artifacts already exist (" + ", ".join(occupied)
                                  + "); use a new --out-dir to preserve their evidence")

    def plan_later(self, args, jobs, data, out_dir):
        if args.fold:
            fanout.plan_job(fold_probe(args, jobs, data), data, out_dir, prefer=fold_payer(args, jobs, data))

    def handed_off(self, argv, jobs_path):
        print("then, once the Workflow call and every sidecar seat have ended, consolidate the panel "
              "(replace <transcriptDir> with the transcriptDir the Workflow result returned): "
              + close_call(argv, jobs_path), flush=True)

    def claim(self, args, out_dir):
        if os.environ.get(CLAIM_ENV):
            return {}
        token = str(uuid.uuid4())
        try:
            with open(out_dir / REVIEW_CLAIM, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(token)
        except FileExistsError:
            raise fanout.JobError(f"review artifacts already exist ({REVIEW_CLAIM}): another review launch claimed "
                                  f"{fanout._posix(out_dir)}; use a new --out-dir to preserve their evidence")
        return {CLAIM_ENV: token}

    def finish(self, args, jobs, planned, results, out_dir, data, lanes, deferred):
        results = recover_returns(jobs, results)
        text, code = fanout.summarize(planned, results, False)
        if deferred:
            print(text + "\nseats done; the panel is consolidated by --review-close once every seat has ended")
            return code
        return finish_review(args, jobs, results, out_dir, data, text, code)


def build_parser():
    ap = fanout.launch_parser()
    ap.description = "Run a review panel over a jobs file."
    ap.add_argument("--review-close", action="store_true",
                    help="with the jobs file a split run was given: land each native seat's result from "
                         "--workflow-dir, then consolidate, fold and post-check every seat, whichever transport "
                         "ran it; dispatches no seat")
    ap.add_argument("--workflow-dir", action="append", default=[], metavar="DIR",
                    help="with --review-close: the transcriptDir of a dispatch.js run the launch printed "
                         "(repeat per NATIVE call)")
    ap.add_argument("--fold", metavar="TEMPLATE",
                    help="one author job per affected --fold-subject follows TEMPLATE "
                         f"(default {FOLD_TEMPLATE} once any --fold-* flag is given); "
                         "post_check.py decides fold_digest.json")
    ap.add_argument("--fold-alias", help="registry alias for the fold author")
    ap.add_argument("--fold-effort", help="effort rung for the fold author")
    ap.add_argument("--fold-subject", action="append", default=[], metavar="ROOT::MANIFEST::FILE[,FILE...]",
                    help="a subject a finding may fold into: the checkout the author edits, the snapshot manifest "
                         "`post_check.py snapshot` wrote, and the files findings route to; an optional fourth "
                         "`::NEW[,NEW...]` field declares files the author may create (repeat for split subjects)")
    ap.add_argument("--plan", action="append", default=[], help=argparse.SUPPRESS)
    ap.add_argument("--ledger-stage", help="the review_ledger stage the post-check records under")
    ap.add_argument("--ledger-subject", help="the ledger subject (session|pr|plan|doc:<id>)")
    ap.add_argument("--ledger-roster", help="the roster file the post-check records and plans from")
    ap.add_argument("--ledger-head", help="frozen reviewed commit passed unchanged to record")
    ap.add_argument("--ledger-blobs", help="frozen reviewed blob map passed unchanged to record")
    ap.add_argument("--ledger-task", help="with --ledger-*: the task id every ledger row carries")
    return ap


RETIRED_FLAGS = {
    "--refold": "launch an `author` job over the saved <out-dir>/review.json",
    "--review-artifact": "read the finding from <out-dir>/review.json by its id",
    "--select": "read the finding from <out-dir>/review.json by its id",
    "--fold-plan": "the fan-out places the fold author itself",
    "--ledger-scope-json": "--ledger-blobs <map.json> or --fold-subject name the reviewed files",
    "--ledger-premise-commits": "none: the ledger reads no frozen inputs, so drop the flag",
    "--no-new-decision": "none: the flag is gone",
    "--review": "none: this tool is the review launch",
    "--merge-alias": "none: exact same-file, same-claim findings are grouped with no merge sidecar",
    "--merge-effort": "none: exact same-file, same-claim findings are grouped with no merge sidecar"}


def _close(argv, args):
    """`--review-close`: the launch's own reading of the jobs file, then the tail over the seats it left."""
    fanout._LAUNCH["inventory"] = True  # a close launches no seat: neither its refusal nor a partial result is a launch's
    loaded = fanout.prepare(args, Panel())
    if isinstance(loaded, int):
        return loaded
    # A close without a fold author only consolidates, so it meets no dispatch doctrine.
    if args.fold:
        doctrine = fanout.doctrine_refusal(argv)
        if doctrine:
            return fanout._refused(doctrine, stream=sys.stdout)
    fanout._clear_refused()
    if args.detach:
        return fanout.detach_driver(argv, args.jobs, loaded.out_dir)
    return close_panel(args, loaded.jobs, loaded.out_dir, loaded.data)


def _main(argv):
    for flag in argv:
        name = flag.split("=", 1)[0]
        if name in RETIRED_FLAGS:
            print(f"{name} is retired: {RETIRED_FLAGS[name]}", file=sys.stderr)
            return 2
    args = build_parser().parse_args(argv)
    if args.workflow_dir and not args.review_close:
        print("--workflow-dir needs --review-close", file=sys.stderr)
        return 2
    if args.review_close and (args.compare or args.dry_run or args.max_parallel or args.authorize):
        print("--review-close does not combine with --compare, --dry-run, --max-parallel or --authorize: "
              "it dispatches no seat", file=sys.stderr)
        return 2
    if args.compare:
        print("a review takes no --compare: their input contracts differ", file=sys.stderr)
        return 2
    if args.plan:
        print("--plan is retired: pass --fold-subject <root>::<snapshot manifest>::<file>[,<file>...] "
              f"(take the snapshot first: python3 {shlex.quote(fanout._posix(Path(__file__).resolve().parent / 'post_check.py'))} "
              "snapshot --root <root> --files <file>... --out <manifest>)", file=sys.stderr)
        return 2
    ledger_flags = (args.ledger_stage, args.ledger_subject, args.ledger_roster)
    if (any(ledger_flags) or args.ledger_task or args.ledger_head or args.ledger_blobs):
        if not all(ledger_flags):
            print("--ledger-stage, --ledger-subject and --ledger-roster go together "
                  "(all other --ledger-* flags need them)", file=sys.stderr)
            return 2
        if not (args.ledger_blobs or args.fold_subject):
            print("--ledger-* needs the reviewed files: pass --ledger-blobs (path to blob sha) or "
                  "--fold-subject, or the post-check records no row after every seat has run", file=sys.stderr)
            return 2
    if args.fold or args.fold_alias or args.fold_effort or args.fold_subject:
        args.fold = args.fold or FOLD_TEMPLATE
        missing = [name for name, value in (("--fold-alias", args.fold_alias),
                                            ("--fold-effort", args.fold_effort),
                                            ("--fold-subject", args.fold_subject)) if not value]
        unreadable = [path for path in [args.fold or ""] if path and not Path(path).is_file()]
        if missing or unreadable:
            print("--fold needs " + ", ".join(missing) if missing else
                  "--fold template is not a file: " + ", ".join(unreadable), file=sys.stderr)
            return 2
        try:
            subjects = [fold_check.parse_subject_spec(spec) for spec in args.fold_subject]
        except fold_check.Unusable as err:
            print(f"--fold-subject: {err}", file=sys.stderr)
            return 2
        claimed = [fold_check.path_key(item, subject.root) for subject in subjects for item in subject.files]
        if len(set(claimed)) != len(claimed):
            print("--fold-subject repeats a file", file=sys.stderr)
            return 2
    if args.review_close:
        if not args.jobs:
            print("a jobs file is required", file=sys.stderr)
            return 2
        return _close(argv, args)
    return fanout.launch(argv, args, Panel())


def main(argv=None):
    return fanout.main(argv, body=_main)


if __name__ == "__main__":
    sys.exit(main())
