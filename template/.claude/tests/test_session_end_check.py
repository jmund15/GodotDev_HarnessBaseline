#!/usr/bin/env python3
"""Re-runnable proof for tools/session_end_check.py.

instruction_quality §14: registration proves wiring, not matching. Each case builds a
synthetic transcript JSONL, then
asserts on stdout and the exit code -- so a regression in the phase table, `--resume`'s
RESUME AT line or the final-stage receipt checks shows up as a failing case.

    python3 .claude/tests/test_session_end_check.py
"""
import hashlib
import json
import importlib.util
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

TOOL = os.environ.get('SESSION_CLOSE_MODULE', str(Path(__file__).resolve().parents[1] / 'tools/session_end_check.py'))
spec = importlib.util.spec_from_file_location('session_end_check', TOOL)
checker = importlib.util.module_from_spec(spec)
sys.modules['session_end_check'] = checker
spec.loader.exec_module(checker)
SID = "abc12345-0000-0000-0000-000000000001"
OTHER_SID = "def67890-0000-0000-0000-000000000002"


def tool_use(kind, value):
    key = "file_path" if kind == "read" else "command"
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": value, "name": "Read" if kind == "read" else "Bash", "input": {key: value}}]}}


def tool_result(tool_id, is_error=False):
    return {"type": "user", "message": {"content": [{
        "type": "tool_result", "tool_use_id": tool_id, "is_error": is_error,
        "content": "finished",
    }]}}


def write_transcript(tmpdir, lines, sid=SID):
    path = os.path.join(tmpdir, sid + ".jsonl")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for rec in lines:
            fh.write(json.dumps(rec) + "\n")
    return path


def write_receipts(tmpdir, sid):
    directory = Path(tmpdir) / (sid + '.receipts')
    directory.mkdir(exist_ok=True)
    evidence = Path(tmpdir) / 'fixture-evidence.json'
    evidence.write_text('{}')
    prune = Path(tmpdir) / 'fixture-harness-prune.md'
    prune.write_text('### Plans\nfixture\n\n### Worktrees\nfixture\n\n### Scratch\nfixture\n')
    for stem in checker.required_phases('precommit'):
        phase_evidence = prune if stem == 'harness_prune' else evidence
        receipt = checker.make_receipt(sid, stem, 'completed', [str(evidence)],
            [str(phase_evidence)], 'Synthetic phase proof')
        (directory / (stem + '.json')).write_text(json.dumps(receipt))


# The checker re-evaluates a false-predicate skip through `current_predicates`; a fixture's repo holds no
# session, so every run binds that seam to the predicate values the case supplies (absent: still false).
# A stem whose value is "raise" makes the seam raise. Each call's stems are appended to `calls`, if given.
SEAM_LAUNCH = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('session_end_check', sys.argv[1])
checker = importlib.util.module_from_spec(spec)
sys.modules['session_end_check'] = checker
spec.loader.exec_module(checker)
now, calls = json.loads(sys.argv[2]), sys.argv[3]
def current_predicates(stems, repo, sid, transcript):
    if calls:
        with open(calls, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(sorted(stems)) + '\\n')
    if any(now.get(stem) == 'raise' for stem in stems):
        raise RuntimeError('fixture evaluator failure')
    return {stem: {'value': now.get(stem, False), 'predicate': 'fixture', 'basis': {}} for stem in stems}
checker.current_predicates = current_predicates
# The final stage's artifact checks read the repo and run tools; a fixture repo is no checkout, so the run binds
# the session's changed paths and each check's answer to the case's PLANT_CHANGED and PLANT_CHECKS.
import os
plant = json.loads(os.environ.get('PLANT_CHECKS', '{}'))
def run_check(argv, repo):
    text = ' '.join(argv)
    for key, (rc, out) in plant.items():
        if key in text:
            return rc, out
    return 0, ''
checker._run_check = run_check
checker.artifact_changes = lambda repo, sid, transcript: (set(json.loads(os.environ.get('PLANT_CHANGED', '[]'))), None)
sys.argv = [sys.argv[1]] + sys.argv[4:]
sys.exit(checker.main())
"""


def run(args, now=None, calls=None, env=None):
    transcript = Path(args[args.index('--transcript') + 1])
    args += ['--session', transcript.stem,
             '--receipts', str(transcript.parent / (transcript.stem + '.receipts')),
             '--repo', str(transcript.parent)]
    r = subprocess.run([sys.executable, '-B', "-X", "utf8", "-c", SEAM_LAUNCH, TOOL,
                        json.dumps(now or {}), str(calls or '')] + args,
                       capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    return r.returncode, r.stdout


def owner_env(**extra):
    """The caller's environment with no delegate marker: a close the owner's own session runs."""
    env = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_CODE_SIDECAR', 'CLAUDE_CODE_ENTRYPOINT')}
    env.update(extra)
    return env


def owner_turn(uuid, text):
    return {"type": "user", "uuid": uuid, "message": {"role": "user", "content": text}}


def line_with(out, needle):
    """The single output line containing `needle`, or '' if absent."""
    for ln in out.splitlines():
        if needle in ln:
            return ln
    return ""


# Some, not all, phase instructions accessed; 5.4 via scripts/roadmap_atlas.py.
PARTIAL_LINES = [
    tool_use("read", ".claude/commands/session_audit.md"),
    tool_use("bash", "cat .claude/commands/autolearn.md"),
    tool_use("bash", "python3 .claude/scripts/roadmap_atlas.py --render --json"),
    tool_use("read", ".claude/commands/regression_gate.md"),
    tool_use("read", ".claude/commands/worklog.md"),
    tool_use("read", ".claude/commands/commit_push.md"),
    # session_digest (Phase 0) and reindex_search (Phase 8) never opened.
]

ALL_MANDATORY_LINES = PARTIAL_LINES + [
    tool_use("bash", "python3 .claude/tools/session_digest.py --prompt-tail session_end"),
    tool_use("read", ".claude/commands/reindex_search.md"),
]


def main():
    failures = []

    def check(label, cond, detail=""):
        check.calls += 1
        print("%-4s %s" % ("ok" if cond else "FAIL", label))
        if not cond:
            failures.append(label + ("\n     " + detail if detail else ""))
    check.calls = 0

    with tempfile.TemporaryDirectory() as tmp:
        partial_path = write_transcript(tmp, PARTIAL_LINES, sid=SID)
        all_path = write_transcript(tmp, ALL_MANDATORY_LINES, sid=OTHER_SID)
        # --- default mode: missing mandatory phases -> exit 1, phases printed -----------
        rc, out = run(["--transcript", partial_path])
        check("default mode exits 1 on missing mandatory phases", rc == 1)
        check("default mode reports unknown session_digest completion", "[unknown]" in out and "session_digest" in out)
        check("5.4 atlas access is observed but not completed",
              "[unknown]" in line_with(out, "5.4 Roadmap atlas") and "accessed=True" in line_with(out, "5.4 Roadmap atlas"))

        # --- default mode: everything opened without receipts -> exit 1 -----------------------------------
        rc, out = run(["--transcript", all_path])
        check("command reads alone do not finish closeout", rc == 1, detail=out[-400:])
        check("command reads produce no all-clear", "All checked phases have current receipts" not in out)
        write_receipts(tmp, OTHER_SID)

        # --- successful invocation is still only an observation -------------------------
        digest_call = "python3 .claude/tools/session_digest.py --prompt-tail session_end"
        succeeded_path = write_transcript(
            tmp, ALL_MANDATORY_LINES + [tool_result(digest_call)], sid=SID + "-success")
        observed = checker.phase_observations(succeeded_path)["session_digest"]
        check("a successful tool result is observed but never marks completion",
              observed["tool_succeeded"] and not observed["completed"])

        own_path = write_transcript(tmp, [tool_use("read", ".claude/commands/worklog.md")], sid=SID + "-own")
        check("this checkout's own phase command read is observed (control for the peer cases)",
              checker.phase_observations(own_path)["worklog"]["accessed"])
        for layout in (".claude/worktrees", ".claude/.cache/task-worktrees", ".claude/.cache/baseline-worktrees"):
            peer_path = write_transcript(
                tmp, [tool_use("read", layout + "/peer/.claude/commands/worklog.md")],
                sid=SID + "-peer-" + layout.rsplit("/", 1)[-1])
            check("a peer checkout under %s opening a phase command is not this session's phase" % layout,
                  not checker.phase_observations(peer_path)["worklog"]["accessed"])
        rc, out = run(["--transcript", succeeded_path])
        check("successful invocation without a receipt does not complete the phase",
              rc == 1 and "[unknown]" in line_with(out, "session_digest"), detail=out[-400:])

        # --- --resume: some phases missing -> names the first, always exit 0 -------------
        rc, out = run(["--transcript", partial_path, "--resume"])
        check("--resume exits 0 even with gaps", rc == 0)
        check("--resume names phase 0 as RESUME AT", "RESUME AT: 0" in out,
              detail=out[-300:])

        # --- --resume: nothing missing (artifact present) -> the none-branch sentence -------
        rc, out = run(["--transcript", all_path, "--resume"])
        check("--resume exits 0 when nothing is missing", rc == 0)
        check("--resume prints the none-branch sentence",
              "RESUME AT: none" in out and "receipts are current" in out)

        # --- an earlier baseline pull left a path unproven: the close names it and fails -------------
        left, record = Path(tmp, "pulled.py"), Path(tmp, ".claude", "logs", "baseline_pull_proof.json")
        left.write_text("x = 1\n", encoding="utf-8")
        record.parent.mkdir(parents=True, exist_ok=True)

        def pulled(result):
            digest = hashlib.sha256(left.read_bytes()).hexdigest()
            record.write_text(json.dumps({"ts": 0, "paths": {"pulled.py": {"sha": digest, "result": result}}}),
                              encoding="utf-8")
        pulled("red")
        rc, out = run(["--transcript", all_path])
        check("the close fails while a pulled path's proof is still red", rc == 1
              and "unresolved baseline pull" in out and "pulled.py" in out, detail=out[-400:])
        rc, out = run(["--transcript", all_path, "--resume"])
        check("--resume names the unresolved pull and still exits 0", rc == 0 and "pulled.py" in out, detail=out[-400:])
        left.write_text("x = 2\n", encoding="utf-8")
        rc, out = run(["--transcript", all_path])
        check("a pulled path edited after its pull is not the pulled tree", rc == 0 and "unresolved baseline pull" not in out,
              detail=out[-400:])
        left.write_text("x = 1\n", encoding="utf-8")
        pulled("green")
        rc, out = run(["--transcript", all_path])
        check("a green pulled path leaves the close clean", rc == 0 and "unresolved baseline pull" not in out,
              detail=out[-400:])
        record.unlink()

    sys.path.insert(0, os.path.dirname(TOOL))
    import session_end_check  # noqa: E402

    with tempfile.TemporaryDirectory() as home:
        repo = os.path.join(home, "repo")
        transcripts = os.path.join(home, ".claude", "projects", __import__('session_digest').projects_dir(repo).name)
        os.makedirs(transcripts)
        active = write_transcript(transcripts, PARTIAL_LINES, sid=SID)
        peer = write_transcript(transcripts, ALL_MANDATORY_LINES, sid=OTHER_SID)
        os.utime(active, (100, 100))
        os.utime(peer, (200, 200))
        for label, cli, environment_sid, expected_sid, expected_rc in [
            ("default selects the active session, not the newest peer", [], SID, SID, 1),
            ("explicit session takes precedence over the environment", ["--session", OTHER_SID], SID, OTHER_SID, 1),
            ("standalone invocation requires explicit session identity", [], None, None, 2),
            ("missing active session does not select the peer", [], "missing-session", None, 2),
        ]:
            environment = dict(os.environ)
            environment.pop("CLAUDE_CODE_SESSION_ID", None)
            environment.pop("CLAUDE_CONFIG_DIR", None)
            if environment_sid is not None:
                environment["CLAUDE_CODE_SESSION_ID"] = environment_sid
            environment["HOME"] = environment["USERPROFILE"] = home
            with patch.dict(os.environ, environment, clear=True), \
                 patch.object(sys, "argv", [TOOL, "--repo", repo] + cli), \
                 redirect_stdout(StringIO()) as output:
                rc = session_end_check.main()
            text = output.getvalue()
            check(label, (f"transcript: {expected_sid}.jsonl" in text) if expected_sid else
                  ("UNKNOWN" in text and "transcript:" not in text), detail=text)
            check(label + ": selected transcript determines exit code", rc == expected_rc, detail=str(rc))

    # --- receipt freshness propagates only through declared inputs/dependencies --------
    with tempfile.TemporaryDirectory() as tmp:
        checked_input = Path(tmp) / "checked-input.txt"
        upstream_evidence = Path(tmp) / "upstream-result.json"
        downstream_evidence = Path(tmp) / "downstream-result.json"
        checked_input.write_text("v1", encoding="utf-8")
        upstream_evidence.write_text("{}", encoding="utf-8")
        downstream_evidence.write_text("{}", encoding="utf-8")

        upstream = checker.make_receipt(
            SID, "session_digest", "completed", [str(checked_input)],
            [str(upstream_evidence)], "digest complete")
        downstream = checker.make_receipt(
            SID, "session_audit", "completed", [str(checked_input)],
            [str(downstream_evidence)], "audit complete",
            dependencies={"session_digest": upstream},
            available={"session_digest": upstream})
        receipts = {"session_digest": upstream, "session_audit": downstream}
        check("fresh declared inputs and dependencies keep both receipts current",
              checker.receipt_status(upstream, SID, receipts) == "completed"
              and checker.receipt_status(downstream, SID, receipts) == "completed")
        checked_input.write_text("v2", encoding="utf-8")
        check("a changed checked input invalidates its receipt",
              checker.receipt_status(upstream, SID, receipts) == "stale")
        check("a changed upstream input invalidates dependent phase receipts",
              checker.receipt_status(downstream, SID, receipts) == "stale")

    # --- stale receipts are handled by their delta: named, refreshed, conclusion-bound -----
    with tempfile.TemporaryDirectory() as tmp:
        rsid = "refr0000-0000-0000-0000-000000000004"
        rpath = write_transcript(tmp, [], sid=rsid)
        rdir = Path(tmp) / (rsid + ".receipts")
        rdir.mkdir()
        r_in, r_ev = Path(tmp) / "digest-input.txt", Path(tmp) / "digest-result.json"
        a_in, a_ev = Path(tmp) / "audit-input.txt", Path(tmp) / "audit-result.json"
        extra = Path(tmp) / "extra-input.txt"
        for f in (r_in, r_ev, a_in, a_ev, extra):
            f.write_text("v1", encoding="utf-8")

        def record_pair():
            digest = checker.make_receipt(rsid, "session_digest", "completed", [str(r_in)], [str(r_ev)], "digest ok")
            audit = checker.make_receipt(rsid, "session_audit", "completed", [str(a_in)], [str(a_ev)], "audit ok",
                                         dependencies={"session_digest": digest}, available={"session_digest": digest})
            (rdir / "session_digest.json").write_text(json.dumps(digest))
            (rdir / "session_audit.json").write_text(json.dumps(audit))

        def stored(stem):
            return json.loads((rdir / (stem + ".json")).read_text())

        def refresh(*args):
            return run(["--transcript", rpath, "--refresh", *args])

        record_pair()
        r_in.write_text("v2", encoding="utf-8")
        _, out = run(["--transcript", rpath, "--resume"])
        line = line_with(out, "(session_digest)")
        check("A1 --resume names the changed input on a stale receipt",
              "[stale]" in line and "changed: inputs digest-input.txt" in line, detail=line)
        check("A1 --resume names only changed declared paths",
              "evidence" not in line and "digest-result.json" not in line, detail=line)
        r_in.unlink()
        _, out = run(["--transcript", rpath, "--resume"])
        line = line_with(out, "(session_digest)")
        check("A1 a missing file reads as missing, not changed",
              "missing: inputs digest-input.txt" in line and "changed" not in line, detail=line)
        r_in.write_text("v2", encoding="utf-8")

        before = stored("session_digest")
        rc, out = refresh("session_digest", "--reason", "late commit; conclusion unchanged", "--input", str(extra))
        after = stored("session_digest")
        check("A2 refresh exits 0 and keeps phase, status, original reason, dependency stems",
              rc == 0 and all(after[k] == before[k] for k in ("phase", "status", "reason", "dependencies")), detail=out)
        check("A2 refresh appends {reason, at, changed} and adds the extra input",
              len(after.get("refreshes", [])) == 1
              and after["refreshes"][0]["reason"] == "late commit; conclusion unchanged"
              and after["refreshes"][0]["at"] and str(r_in) in after["refreshes"][0]["changed"]
              and str(extra) in after["inputs"], detail=json.dumps(after.get("refreshes")))
        _, out = run(["--transcript", rpath, "--resume"])
        check("A2 a refreshed receipt reads current", "[completed]" in line_with(out, "(session_digest)"), detail=out)
        check("A3 an input-only refresh leaves the dependent current", "[completed]" in line_with(out, "(session_audit)"),
              detail=line_with(out, "(session_audit)"))
        extra.write_text("v2", encoding="utf-8")
        refresh("session_digest", "--reason", "second late change")
        check("A2 a second refresh appends to the history",
              [e["reason"] for e in stored("session_digest").get("refreshes", [])]
              == ["late commit; conclusion unchanged", "second late change"])

        rc, out = refresh("session_digest", "--reason", "nothing moved")
        check("A2 refresh refuses when nothing changed", rc == 2 and "REFUSED" in out, detail=out)
        rc, out = refresh("autolearn", "--reason", "no receipt")
        check("A2 refresh refuses when there is no receipt", rc == 2 and "REFUSED" in out, detail=out)

        r_ev.write_text("v2", encoding="utf-8")
        parents = checker.load_receipts(str(rdir), rsid)
        check("A3 changed parent evidence stales the dependent (before refresh)",
              checker.receipt_status(parents["session_audit"], rsid, parents) == "stale")
        refresh("session_digest", "--reason", "evidence changed")
        _, out = run(["--transcript", rpath, "--resume"])
        line = line_with(out, "(session_audit)")
        check("A3 refreshed parent with new evidence still stales the dependent, naming the dependency",
              "[stale]" in line and "dependency session_digest" in line, detail=line)
        rc, out = refresh("session_audit", "--reason", "digest moved")
        check("A2 refresh re-binds dependencies and the dependent reads current",
              rc == 0 and "[completed]" in line_with(run(["--transcript", rpath, "--resume"])[1], "(session_audit)"),
              detail=out)

        old_parent = stored("session_digest")
        old_child = stored("session_audit")
        old_child["dependencies"] = {"session_digest": checker._receipt_hash(old_parent)}
        check("A3 a dependency stored as the old whole-receipt hash still reads current",
              checker.receipt_status(old_child, rsid, {"session_digest": old_parent}) == "completed")

        record_pair()
        blocked = checker.make_receipt(rsid, "autolearn", "blocked", [], [], "waiting on peer")
        (rdir / "autolearn.json").write_text(json.dumps(blocked))
        a_in.write_text("v2", encoding="utf-8")
        rc, out = refresh("autolearn", "--reason", "try")
        check("A2 refresh refuses a blocked receipt", rc == 2 and "REFUSED" in out and "blocked" in out, detail=out)
        r_in.write_text("v3", encoding="utf-8")
        rc, out = refresh("session_audit", "--reason", "parent is stale")
        check("A2 refresh refuses when a dependency is not current",
              rc == 2 and "REFUSED" in out and "session_digest" in out, detail=out)

    # --- cold replay records and resumes only inside an isolated fixture ----------------
    with tempfile.TemporaryDirectory() as tmp:
        cold_sid = "cold0000-0000-0000-0000-000000000003"
        cold_path = write_transcript(tmp, ALL_MANDATORY_LINES, sid=cold_sid)
        recorded = {}
        dependency_map = {
            "session_audit": ["session_digest"],
            "autolearn": ["session_digest", "session_audit"],
            "update_roadmap": ["roadmap_atlas"],
        }
        for _, stem, mandatory in checker.PHASES:
            if stem not in checker.required_phases("precommit"):
                continue
            input_path = Path(tmp) / (stem + "-input.txt")
            evidence_path = Path(tmp) / (stem + "-result.json")
            input_path.write_text(stem, encoding="utf-8")
            evidence_path.write_text(
                "### Plans\nfixture\n\n### Worktrees\nfixture\n\n### Scratch\nfixture\n"
                if stem == "harness_prune" else "{}", encoding="utf-8")
            status = "completed" if mandatory else "skipped"
            args = ["--transcript", cold_path, "--record", stem, "--status", status,
                    "--input", str(input_path), "--reason", "isolated cold replay"]
            if status == "skipped" and stem in checker.GATED:
                predicate_path = Path(tmp) / (stem + "-predicate.json")
                predicate_path.write_text(json.dumps({stem: {"value": False, "predicate": "fixture", "basis": {}}}))
                args += ["--predicate", str(predicate_path)]
            if status == "completed":
                args += ["--evidence", str(evidence_path)]
            for dependency in dependency_map.get(stem, []):
                args += ["--depends", dependency]
            rc, out = run(args)
            recorded[stem] = (rc, out)
        check("cold replay records every precommit phase without shared state",
              all(rc == 0 for rc, _ in recorded.values()), detail=repr(recorded))
        rc, out = run(["--transcript", cold_path])
        check("cold replay reaches a complete precommit closeout", rc == 0, detail=out[-500:])
        rc, out = run(["--transcript", cold_path, "--resume"])
        check("cold replay resumes at none", rc == 0 and "RESUME AT: none" in out, detail=out[-500:])

        # --- final stage: a completed commit_push with the branch still ahead of its upstream -------
        # Phase 7 invokes /commit_push, which pushes. A receipt recorded after local commits alone
        # passed the close (2026-09-23, session e33ca9f0: 35 commits sat unpushed).
        git = lambda cwd, *a: subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,
                                             env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                      GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))
        bare, repo = os.path.join(tmp, "up.git"), os.path.join(tmp, "work")
        git(tmp, "init", "-q", "--bare", bare)
        git(tmp, "clone", "-q", bare, repo)
        Path(repo, "a.txt").write_text("1")
        git(repo, "add", "a.txt"); git(repo, "commit", "-q", "-m", "one"); git(repo, "push", "-q", "-u", "origin", "HEAD")
        Path(repo, "a.txt").write_text("2")
        git(repo, "commit", "-q", "-am", "two")
        final_sid = SID + "-final"
        final_path = write_transcript(tmp, ALL_MANDATORY_LINES, sid=final_sid)
        receipts_dir = Path(tmp) / (final_sid + '.receipts')
        receipts_dir.mkdir(exist_ok=True)
        ev = Path(tmp) / 'final-evidence.json'
        ev.write_text('{}')
        prune = Path(tmp) / 'final-harness-prune.md'
        prune.write_text('### Plans\nfixture\n\n### Worktrees\nfixture\n\n### Scratch\nfixture\n')
        for stem in checker.required_phases('final'):
            receipt = checker.make_receipt(final_sid, stem, 'completed', [str(ev)],
                                           [str(prune if stem == 'harness_prune' else ev)], 'Synthetic phase proof')
            (receipts_dir / (stem + '.json')).write_text(json.dumps(receipt))

        def run_final():
            r = subprocess.run([sys.executable, '-B', "-X", "utf8", TOOL, "--transcript", final_path,
                                "--session", final_sid, "--receipts", str(receipts_dir), "--repo", repo,
                                "--stage", "final"],
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
            return r.returncode, r.stdout
        rc, out = run_final()
        check("final stage fails a completed commit_push while the branch is ahead of its upstream",
              rc == 1 and "[unpushed]" in line_with(out, "commit_push"), detail=out[-500:])
        git(repo, "push", "-q", "origin", "HEAD:refs/heads/feature/x")
        rc, out = run_final()
        check("...and a push to a branch outside the land prefix does not count as pushed",
              rc == 1 and "[unpushed]" in line_with(out, "commit_push"), detail=out[-500:])
        land = checker.land_prefix()
        if land:  # a project with no land runner has no land branch to push to
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/" + land + "abcd1234")
            rc, out = run_final()
            check("...and passes once HEAD is on the land branch, before the runner moves the upstream",
                  rc == 0 and "[completed]" in line_with(out, "commit_push"), detail=out[-500:])
            git(repo, "push", "-q", "origin", "--delete", land + "abcd1234")
        git(repo, "push", "-q")
        rc, out = run_final()
        check("...and passes once the branch is pushed",
              rc == 0 and "[completed]" in line_with(out, "commit_push"), detail=out[-500:])
        # A land replayed onto the upstream from a scratch worktree (the route when the local branch diverged)
        # carries the same patches under new shas: the local branch then holds no unpublished change.
        replay_bare, replay_repo, replay_peer = (os.path.join(tmp, n) for n in ("replay.git", "replay", "replay-peer"))
        git(tmp, "init", "-q", "--bare", replay_bare)
        git(tmp, "clone", "-q", replay_bare, replay_repo)
        Path(replay_repo, "a.txt").write_text("1")
        git(replay_repo, "add", "a.txt"); git(replay_repo, "commit", "-q", "-m", "one")
        git(replay_repo, "push", "-q", "-u", "origin", "HEAD")
        Path(replay_repo, "a.txt").write_text("2")
        git(replay_repo, "commit", "-q", "-am", "two")
        git(tmp, "clone", "-q", replay_bare, replay_peer)
        Path(replay_peer, "b.txt").write_text("peer")
        git(replay_peer, "add", "b.txt"); git(replay_peer, "commit", "-q", "-m", "peer")
        git(replay_peer, "fetch", "-q", replay_repo, "HEAD")
        git(replay_peer, "cherry-pick", "FETCH_HEAD")
        git(replay_peer, "push", "-q", "origin", "HEAD")
        git(replay_repo, "fetch", "-q")
        r = subprocess.run([sys.executable, '-B', "-X", "utf8", TOOL, "--transcript", final_path,
                            "--session", final_sid, "--receipts", str(receipts_dir), "--repo", replay_repo,
                            "--stage", "final"],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        check("...and passes when the upstream carries every local commit as a replayed patch",
              r.returncode == 0 and "[completed]" in line_with(r.stdout, "commit_push"), detail=r.stdout[-500:])
        Path(replay_repo, "a.txt").write_text("3")
        git(replay_repo, "commit", "-q", "-am", "three")
        r = subprocess.run([sys.executable, '-B', "-X", "utf8", TOOL, "--transcript", final_path,
                            "--session", final_sid, "--receipts", str(receipts_dir), "--repo", replay_repo,
                            "--stage", "final"],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        check("...but not when one local change has no replay upstream",
              r.returncode == 1 and "[unpushed]" in line_with(r.stdout, "commit_push"), detail=r.stdout[-500:])
        # Phase 7a defers the push when it would publish another session's commits: a skipped commit_push
        # stands only while the unpushed range holds a commit whose Claude-Session trailer is not this session's.
        own, peer = "https://claude.ai/code/session_OWN", "https://claude.ai/code/session_PEER"
        write_transcript(tmp, ALL_MANDATORY_LINES + [{
            "type": "attachment", "timestamp": "2026-10-12T00:00:00Z",
            "attachment": {"type": "remote_session_change", "commit": "Claude-Session: " + own}}], sid=final_sid)
        skip = checker.make_receipt(final_sid, "commit_push", "skipped", [str(ev)], [str(ev)], "7a: peers open")
        (receipts_dir / "commit_push.json").write_text(json.dumps(skip))
        Path(repo, "a.txt").write_text("3")
        git(repo, "commit", "-q", "-am", "own\n\nClaude-Session: " + own)
        rc, out = run_final()
        check("a skipped commit_push with only this session's commits unpushed is invalid",
              rc == 1 and "[invalid-skip]" in line_with(out, "commit_push"), detail=out[-500:])
        Path(repo, "a.txt").write_text("4")
        git(repo, "commit", "-q", "-am", "peer\n\nClaude-Session: " + peer)
        rc, out = run_final()
        check("...and stands while the unpushed range holds another session's commit",
              rc == 0 and "[skipped]" in line_with(out, "commit_push"), detail=out[-500:])
        write_transcript(tmp, ALL_MANDATORY_LINES, sid=final_sid)
        rc, out = run_final()
        check("...and is invalid when the transcript names no trailer of its own (fails closed)",
              rc == 1 and "[invalid-skip]" in line_with(out, "commit_push"), detail=out[-500:])
        git(repo, "push", "-q")
        done = checker.make_receipt(final_sid, "commit_push", "completed", [str(ev)], [str(ev)], 'Synthetic phase proof')
        (receipts_dir / "commit_push.json").write_text(json.dumps(done))
        # Phase 8 is hygiene: a concurrent session's lock on the index blocks it, never the close.
        blocked = checker.make_receipt(final_sid, "reindex_search", "blocked", [str(ev)], [str(ev)],
                                       "EBUSY: another session holds search.db")
        (receipts_dir / "reindex_search.json").write_text(json.dumps(blocked))
        rc, out = run_final()
        check("a blocked reindex does not fail the final close",
              rc == 0 and "[blocked]" in line_with(out, "reindex_search"), detail=out[-500:])
        # Phase 5.4's errors are non-blocking, and a project that ships no atlas generator can only block it.
        atlas = checker.make_receipt(final_sid, "roadmap_atlas", "blocked", [str(ev)], [str(ev)],
                                     "the project ships no roadmap-atlas generator")
        (receipts_dir / "roadmap_atlas.json").write_text(json.dumps(atlas))
        rc, out = run_final()
        check("a blocked roadmap atlas does not fail the final close",
              rc == 0 and "[blocked]" in line_with(out, "roadmap_atlas"), detail=out[-500:])
        gate_path = receipts_dir / "regression_gate.json"
        gate_before = gate_path.read_bytes() if gate_path.exists() else None
        gate_blocked = checker.make_receipt(final_sid, "regression_gate", "blocked", [str(ev)], [str(ev)],
                                            "red gate left unfixed")
        gate_path.write_text(json.dumps(gate_blocked))
        rc, out = run_final()
        check("a blocked regression gate fails the close: the gate is floor whenever it applies",
              rc == 1 and "[blocked]" in line_with(out, "regression_gate"), detail=out[-500:])
        if gate_before is None:
            gate_path.unlink()
        else:
            gate_path.write_bytes(gate_before)
        mandatory_blocked = checker.make_receipt(final_sid, "worklog", "blocked", [str(ev)], [str(ev)], "x")
        (receipts_dir / "worklog.json").write_text(json.dumps(mandatory_blocked))
        rc, out = run_final()
        check("...while a blocked mandatory phase still does", rc == 1, detail=out[-500:])

    # --- gated phases: a skip records the predicate that was false ---------------------------
    with tempfile.TemporaryDirectory() as tmp:
        gate_sid = "gate0000-0000-0000-0000-000000000004"
        gate_path = write_transcript(tmp, ALL_MANDATORY_LINES, sid=gate_sid)
        gate_input = Path(tmp) / "gate-input.txt"
        gate_input.write_text("scope")

        def predicate_file(stem, value, name=None):
            path = Path(tmp) / (name or stem + "-predicate.json")
            path.write_text(json.dumps({stem: {"value": value, "predicate": "the predicate text", "basis": {}}}))
            return str(path)

        def record_skip(stem, predicate=None, reason="the predicate text"):
            args = ["--transcript", gate_path, "--record", stem, "--status", "skipped",
                    "--input", str(gate_input), "--reason", reason]
            if predicate:
                args += ["--predicate", predicate]
            return run(args)

        def phase_line(stem, now=None):
            return line_with(run(["--transcript", gate_path, "--resume"], now)[1], "(" + stem + ")")

        rc, out = record_skip("autolearn")
        check("a gated skip without --predicate exits 2", rc == 2, detail=out)
        for value in (True, None):
            rc, out = run(["--transcript", gate_path, "--record", "autolearn", "--status", "skipped",
                           "--input", str(gate_input), "--predicate", predicate_file("autolearn", value)])
            check("a gated skip on a %s predicate with no --reason exits 2" % value, rc == 2, detail=out)
            rc, out = record_skip("autolearn", predicate_file("autolearn", value))
            check("...and on a %s predicate whose reason only restates it" % value, rc == 2, detail=out)
        rc, out = record_skip("autolearn", predicate_file("regression_gate", False, "other.json"))
        check("a predicate file that names another stem exits 2", rc == 2, detail=out)
        rc, out = record_skip("autolearn", str(Path(tmp) / "absent.json"))
        check("a missing predicate file exits 2", rc == 2, detail=out)
        rc, out = record_skip("session_digest", predicate_file("session_digest", False))
        check("--predicate on a stem that is not gated exits 2", rc == 2, detail=out)
        rc, out = record_skip("autolearn", predicate_file("autolearn", True), reason="the digest had friction but no action")
        check("a true predicate plus an in-body reason records", rc == 0, detail=out)
        check("...and the final check reads it as skipped", "[skipped]" in phase_line("autolearn"), detail=phase_line("autolearn"))
        rc, out = record_skip("regression_gate", predicate_file("regression_gate", False))
        check("a false predicate records a skip of a mandatory gated phase", rc == 0, detail=out)
        check("...and the final check passes it", "[skipped]" in phase_line("regression_gate"), detail=phase_line("regression_gate"))
        for value in (True, None, "raise"):
            line = phase_line("regression_gate", {"regression_gate": value})
            check("a false-predicate skip whose predicate now reads %s is stale on resume" % value,
                  "[stale-skip]" in line, detail=line)
        rc, out = run(["--transcript", gate_path, "--stage", "final"], {"regression_gate": True})
        check("...and the final check fails on it", rc == 1 and "[stale-skip]" in line_with(out, "(regression_gate)"),
              detail=out[-500:])
        calls = Path(tmp) / "seam-calls.jsonl"
        line = phase_line("autolearn", {"autolearn": True})
        run(["--transcript", gate_path, "--resume"], {"autolearn": True}, calls)
        asked = [json.loads(l) for l in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else []
        check("a skip a true predicate already ran stays skipped: only false-predicate skips are re-evaluated",
              "[skipped]" in line and asked == [["regression_gate"]], detail=line + " " + repr(asked))
        rc, out = record_skip("session_digest")
        check("a skipped mandatory phase that is not gated is an invalid-skip",
              "[invalid-skip]" in phase_line("session_digest"), detail=phase_line("session_digest"))

        receipts_dir = Path(tmp) / (gate_sid + ".receipts")
        receipt = json.loads((receipts_dir / "regression_gate.json").read_text())
        check("the receipt stores the predicate object", receipt.get("predicate", {}).get("value") is False,
              detail=repr(receipt.get("predicate")))
        def hand_edit(stem, edit):
            edited = json.loads((receipts_dir / "regression_gate.json").read_text())
            edited["phase"] = stem
            edit(edited)
            (receipts_dir / (stem + ".json")).write_text(json.dumps(edited))
            return phase_line(stem)
        line = hand_edit("autolearn", lambda r: r.pop("predicate"))
        check("a skipped gated receipt with no stored predicate reads invalid-skip", "[invalid-skip]" in line, detail=line)
        line = hand_edit("autolearn", lambda r: r["predicate"].update(value=True))
        check("a true predicate whose reason only restates it reads invalid-skip", "[invalid-skip]" in line, detail=line)
        line = hand_edit("autolearn", lambda r: (r["predicate"].update(value=None), r.update(reason="  ")))
        check("a null predicate with a blank reason reads invalid-skip", "[invalid-skip]" in line, detail=line)
        def refuses_gated_skip_without_predicate(module):
            try:
                module.make_receipt(gate_sid, "autolearn", "skipped", [str(gate_input)], [], "no friction")
            except ValueError:
                return True
            return False
        mutant_source = Path(TOOL).read_text(encoding="utf-8").replace(
            "return 'a gated phase skip needs --predicate' if status == 'skipped' else None", "return None")
        mutant_path = Path(tmp) / "session_end_check_mutant.py"
        mutant_path.write_text(mutant_source, encoding="utf-8")
        mutant_spec = importlib.util.spec_from_file_location("session_end_check_mutant", mutant_path)
        mutant = importlib.util.module_from_spec(mutant_spec)
        mutant_spec.loader.exec_module(mutant)
        check("a copy that accepts a gated skip with no predicate is caught",
              refuses_gated_skip_without_predicate(checker) and not refuses_gated_skip_without_predicate(mutant))
        check("every gated stem is a phase", set(checker.GATED) <= {stem for _, stem, _ in checker.PHASES})
        for stem in ("worklog", "reindex_search"):
            rc, out = record_skip(stem, predicate_file(stem, False))
            check("%s accepts a checked false-predicate skip" % stem, rc == 0, detail=out)
            line = line_with(run(["--transcript", gate_path, "--resume", "--stage", "final"],
                                 {stem: True})[1], "(" + stem + ")")
            check("%s re-evaluates its false skip when input appears" % stem,
                  "[stale-skip]" in line, detail=line)
        check("the hot-set review is no phase and no gated stem: sizes are a readout",
              all(stem != "hot_set_review" for _, stem, _ in checker.PHASES) and "hot_set_review" not in checker.GATED)

    with tempfile.TemporaryDirectory() as tmp:
        blocked_sid = "blok0000-0000-0000-0000-000000000005"
        blocked_path = write_transcript(tmp, ALL_MANDATORY_LINES, sid=blocked_sid)
        write_receipts(tmp, blocked_sid)
        evidence = Path(tmp) / "fixture-evidence.json"
        blocked = checker.make_receipt(blocked_sid, "sync_subsystems", "blocked", [str(evidence)], [str(evidence)],
                                       "registry unreadable")
        (Path(tmp) / (blocked_sid + ".receipts") / "sync_subsystems.json").write_text(json.dumps(blocked))
        rc, out = run(["--transcript", blocked_path])
        check("a blocked phase that is not mandatory does not fail the close",
              rc == 0 and "[blocked]" in line_with(out, "(sync_subsystems)"), detail=out[-500:])

    # --- --plan: one call evaluates every predicate and records each skip; only the owner switches a phase off ---
    with tempfile.TemporaryDirectory() as tmp:
        plan_sid = "plan0000-0000-0000-0000-000000000007"
        said = "skip autolearn and the reindex tonight"
        plan_path = write_transcript(tmp, ALL_MANDATORY_LINES + [owner_turn("u-owner", said)], sid=plan_sid)
        receipts = Path(tmp) / (plan_sid + ".receipts")

        def plan(*extra, now=None, env=None):
            return run(["--transcript", plan_path, "--plan", *extra], now, env=env or owner_env())

        for word in ("digest", "commit"):
            rc, out = plan("--no", word, "--quote", said)
            check("--no %s is refused with its reason and records nothing" % word,
                  rc == 2 and ("--no-%s:" % word) in out and not receipts.exists(), detail=out[-400:])
        rc, out = plan("--no", "commit", "--no", "colour", "--quote", said)
        check("a refusal names every refused switch at once",
              rc == 2 and "commit" in out and "colour" in out and "accepts:" in out, detail=out[-400:])
        rc, out = plan("--no", "commit", "--no", "reindex", "--quote", "words the owner never said")
        check("a refused switch and an unheld quote are named in one refusal",
              rc == 2 and "--no-commit:" in out and "owner turn" in out, detail=out[-400:])
        rc, out = plan("--no", "autolearn", "--quote", "words the owner never said")
        check("an owner switch whose quote no owner turn holds is refused",
              rc == 2 and not receipts.exists(), detail=out[-400:])
        rc, out = plan("--no", "autolearn", "--quote", said, env=owner_env(CLAUDE_CODE_SIDECAR="1"))
        check("a delegate cannot switch a phase off", rc == 2 and not receipts.exists(), detail=out[-400:])
        rc, out = plan("--no", "autolearn")
        check("an owner switch with no --quote is refused", rc == 2 and not receipts.exists(), detail=out[-400:])

        rc, out = plan("--no", "audit", "--quote", "words the owner never said")
        check("the audit switch needs the owner's quote like any other", rc == 2 and not receipts.exists(), detail=out[-400:])

        now = {stem: True for stem in checker.GATED}
        now["sync_subsystems"] = False
        rc, out = plan("--no", "autolearn", "--no", "reindex", "--quote", said, now=now)
        check("--plan with owner switches exits 0", rc == 0, detail=out[-600:])
        stored = {p.stem: json.loads(p.read_text()) for p in receipts.glob("*.json")} if receipts.exists() else {}
        check("a false predicate is recorded as its skip, with the predicate",
              stored.get("sync_subsystems", {}).get("status") == "skipped"
              and stored["sync_subsystems"].get("predicate", {}).get("value") is False, detail=repr(stored.get("sync_subsystems")))
        owner = stored.get("autolearn", {}).get("owner") or {}
        check("an owner switch is recorded as a skip holding the quote and the owner turn",
              stored.get("autolearn", {}).get("status") == "skipped" and owner.get("quote") == said
              and owner.get("message_id") == "u-owner" and stored.get("reindex_search", {}).get("status") == "skipped",
              detail=repr(stored.get("autolearn")))
        in_body = Path(tmp) / "in-body-input.txt"
        in_body.write_text("checked")
        rc_body, out_body = run(["--transcript", plan_path, "--record", "regression_gate", "--status", "skipped",
                                 "--input", str(in_body), "--predicate", str(receipts / "predicates.json"),
                                 "--reason", "only harness prose changed; no code gate is owed"], now, env=owner_env())
        check("the plan writes predicates.json, which a phase that skips in its body records against",
              rc_body == 0, detail=out_body[-300:])
        (receipts / "regression_gate.json").unlink(missing_ok=True)
        check("a phase whose predicate holds and no owner switched records nothing and is listed to run",
              "regression_gate" not in stored and "run" in line_with(out, "regression_gate"), detail=out[-600:])
        line = line_with(run(["--transcript", plan_path, "--resume"], now, env=owner_env())[1], "(autolearn)")
        check("an owner skip reads skipped and is never re-evaluated as stale", "[skipped]" in line, detail=line)
        done = checker.make_receipt(plan_sid, "sync_subsystems", "completed", [str(in_body)], [str(in_body)], "ran")
        (receipts / "sync_subsystems.json").write_text(json.dumps(done))
        plan(now=now)
        check("a second plan call keeps a phase an earlier attempt completed",
              json.loads((receipts / "sync_subsystems.json").read_text()).get("status") == "completed")
        rc, out = plan("--no", "worklog-completion", "--quote", said, now=now)
        planned = json.loads((receipts / "plan.json").read_text()) if (receipts / "plan.json").exists() else {}
        check("the worklog completion switch skips only that half; the add-sweep still runs",
              rc == 0 and "worklog" not in {p.stem for p in receipts.glob("*.json")} - {"plan"}
              and (planned.get("worklog") or {}).get("halves", {}).get("completion") == "owner-skip"
              and (planned.get("worklog") or {}).get("halves", {}).get("add") == "run", detail=repr(planned.get("worklog")))
        check("the audit switch is an owner switch, not an always-run phase",
              "audit" in checker.OWNER_SWITCHES and "audit" not in checker.ALWAYS_RUN)
        rc_a, out_a = plan("--no", "audit", "--quote", said, now=now)
        audit_receipt = json.loads((receipts / "session_audit.json").read_text()) if (receipts / "session_audit.json").exists() else {}
        check("--no audit records the audit as skipped by the owner, with the quote and the owner turn",
              rc_a == 0 and audit_receipt.get("status") == "skipped"
              and (audit_receipt.get("owner") or {}).get("quote") == said
              and (audit_receipt.get("owner") or {}).get("message_id") == "u-owner"
              and "owner skip" in audit_receipt.get("reason", ""), detail=out_a[-400:])
        audit_line = line_with(run(["--transcript", plan_path, "--resume", "--stage", "final"], now, env=owner_env())[1], "(session_audit)")
        check("an owner-skipped audit reads skipped, not invalid-skip", "[skipped]" in audit_line, detail=audit_line)
        (receipts / "session_audit.json").unlink(missing_ok=True)
        rc_b, out_b = plan(now=now)
        check("a plan without the switch leaves the audit to run and records no skip for it",
              rc_b == 0 and not (receipts / "session_audit.json").exists() and "run" in line_with(out_b, "session_audit"),
              detail=out_b[-400:])
        bare = checker.make_receipt(plan_sid, "session_audit", "skipped", [str(receipts / "plan.json")], [], "nothing to audit")
        (receipts / "session_audit.json").write_text(json.dumps(bare))
        audit_line = line_with(run(["--transcript", plan_path, "--resume", "--stage", "final"], now, env=owner_env())[1], "(session_audit)")
        check("an audit skipped with no owner switch still fails the close as an invalid skip",
              "[invalid-skip]" in audit_line, detail=audit_line)
        (receipts / "session_audit.json").unlink(missing_ok=True)

    # --- sizes: a readout at final, and the rows `/session_audit --hot-set` reads ---
    with tempfile.TemporaryDirectory() as tmp:
        rows = [{"budget": "standing_bytes", "measured": 120, "baseline": 100, "delta": 20,
                 "files": [".claude/CLAUDE.md"], "baselineCommit": "abc"}]

        class Census:
            def build_report(self, root, profile_hooks_flag=False, need_budget_hooks=False):
                return {}

            def over_baseline(self, report):
                return rows

        with patch.dict(sys.modules, {"load_census": Census()}):
            lines = checker.size_readout(tmp, tmp)
        written = Path(tmp) / "sizes.json"
        check("the size readout lists each size past its baseline and writes its rows for --hot-set",
              len(lines) == 2 and "standing_bytes" in lines[1] and written.exists()
              and json.loads(written.read_text()).get("rows") == rows, detail=repr(lines))
        rows = []
        with patch.dict(sys.modules, {"load_census": Census()}):
            lines = checker.size_readout(tmp, tmp)
        check("no size past its baseline writes no rows file", lines[0].endswith(": 0") and not written.exists(),
              detail=repr(lines))

    # --- --current-inputs: retired in favour of the review ledger ---
    with tempfile.TemporaryDirectory() as tmp:
        cur_path = write_transcript(tmp, PARTIAL_LINES, sid=SID)
        rc, out = run(['--transcript', cur_path, '--current-inputs', 'session_audit'])
        check("--current-inputs exits 2 naming review_ledger.py uncovered",
              rc == 2 and 'review_ledger.py' in out, detail=out[-300:])

    # --- shared-checkout artifacts: one line per artifact the session changed, with its check's result ---
    def planted_runner(plant):
        """A runner answering by the first plant key found in the joined argv; any other check passes."""
        def runner(argv, repo):
            text = ' '.join(argv)
            for key, (rc, out) in plant.items():
                if key in text:
                    if rc == 'raise':
                        raise OSError('fixture runner failure')
                    return rc, out
            return 0, ''
        return runner

    def artifact_lines(changed, plant=None, reason=None):
        return checker.shared_artifact_lines('.', changed, reason, planted_runner(plant or {}))

    def named(lines, artifact):
        return [ln for ln in lines if artifact in ln]

    lines = artifact_lines({'Assets/a.cs'})
    check("an unrelated change prints the index line alone",
          len(named(lines, 'index')) == 1 and not any(a in ' '.join(lines) for a in
                                                     ('lock rows', 'model registry', 'composed settings')),
          detail=repr(lines))
    for path in ('.claude/settings.json', '.claude/settings.base.json', '.claude/settings.project.json',
                 '.claude/settings.godot.json'):
        lines = artifact_lines({path}, {'compose --check': (1, 'drift: settings.json')})
        check("a change to %s runs the compose check and reports its failure" % path,
              len(named(lines, 'composed settings')) == 1 and 'FAIL' in named(lines, 'composed settings')[0]
              and 'drift' in named(lines, 'composed settings')[0], detail=repr(lines))
    lines = artifact_lines({'.claude/settings.local.json'})
    check("settings.local.json is not a composed artifact", not named(lines, 'composed settings'), detail=repr(lines))
    lines = artifact_lines({'.claude/settings.json'}, {'compose --check': (0, 'no drift')})
    check("a clean compose check prints ok", 'ok' in named(lines, 'composed settings')[0], detail=repr(lines))
    lines = artifact_lines({'.claude/reference/external_models.json'}, {'model_registry.py': (2, 'registry invalid: x')})
    check("a changed model registry reports its failing check",
          len(named(lines, 'model registry')) == 1 and 'FAIL' in named(lines, 'model registry')[0], detail=repr(lines))
    lines = artifact_lines({'.claude/reference/external_models.json'}, {'model_registry.py': (0, 'registry OK')})
    check("a valid model registry prints ok", 'ok' in named(lines, 'model registry')[0], detail=repr(lines))
    lines = artifact_lines({'.claude/baseline.lock.json'}, {'check --json': (0, json.dumps({'layer_closure': ['a cites b']}))})
    check("changed lock rows with a layer-closure finding fail, naming it",
          'FAIL' in named(lines, 'lock rows')[0] and 'layer_closure' in named(lines, 'lock rows')[0], detail=repr(lines))
    lines = artifact_lines({'.claude/baseline.lock.json'}, {'check --json': (0, json.dumps({'results': {}, 'layer_closure': []}))})
    check("changed lock rows with no finding print ok", 'ok' in named(lines, 'lock rows')[0], detail=repr(lines))
    lines = artifact_lines({'.claude/baseline.lock.json'}, {'check --json': (0, 'not json')})
    check("lock rows whose check output cannot be read are unknown, never ok",
          'unknown' in named(lines, 'lock rows')[0] and 'ok' not in named(lines, 'lock rows')[0].split('—')[0],
          detail=repr(lines))
    lines = artifact_lines({'.claude/settings.json'}, {'compose --check': ('raise', '')})
    check("a check that cannot run is unknown, never ok", 'unknown' in named(lines, 'composed settings')[0],
          detail=repr(lines))
    lines = artifact_lines(None, reason='transcript not found')
    check("an unreadable session scope runs every check and says so",
          all(named(lines, a) for a in ('index', 'lock rows', 'model registry', 'composed settings'))
          and 'transcript not found' in ' '.join(lines), detail=repr(lines))

    with tempfile.TemporaryDirectory() as tmp:
        planted = os.path.join(tmp, 'repo')
        os.makedirs(planted)
        git_env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                       GIT_COMMITTER_EMAIL='t@t')
        subprocess.run(['git', 'init', '-q'], cwd=planted, check=True, env=git_env)
        real = checker.shared_artifact_lines(planted, set(), None)
        check("a clean index reports ok through the real runner", 'ok' in named(real, 'index')[0], detail=repr(real))
        Path(planted, 'staged.txt').write_text('x\n')
        subprocess.run(['git', 'add', 'staged.txt'], cwd=planted, check=True, env=git_env)
        real = checker.shared_artifact_lines(planted, set(), None)
        check("a staged path fails the index line, naming it",
              'FAIL' in named(real, 'index')[0] and 'staged.txt' in named(real, 'index')[0], detail=repr(real))
        real = checker.shared_artifact_lines(os.path.join(tmp, 'absent'), set(), None)
        check("an index that cannot be read is unknown", 'unknown' in named(real, 'index')[0], detail=repr(real))

    with tempfile.TemporaryDirectory() as tmp:
        final_path = write_transcript(tmp, PARTIAL_LINES, sid=SID)
        plant = {'compose --check': [1, 'drift: settings.json']}
        with patch.dict(os.environ, {'PLANT_CHANGED': json.dumps(['.claude/settings.project.json']),
                                     'PLANT_CHECKS': json.dumps(plant)}):
            rc_final, out = run(['--transcript', final_path, '--stage', 'final'])
        check("--stage final prints the changed artifact's line with its result",
              'FAIL' in line_with(out, 'composed settings') and 'index' in out, detail=out[-600:])
        with patch.dict(os.environ, {'PLANT_CHANGED': json.dumps(['.claude/settings.project.json']),
                                     'PLANT_CHECKS': json.dumps(plant)}):
            rc_pre, out_pre = run(['--transcript', final_path])
        check("the default precommit stage prints no artifact line", 'composed settings' not in out_pre, detail=out_pre[-300:])
        check("an artifact line leaves the close's exit code to its phases", rc_final == rc_pre == 1, detail=(rc_final, rc_pre))

    with tempfile.TemporaryDirectory() as config:
        repo_dir = os.path.join(config, 'repo')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': config}):
            import session_digest
            store = str(session_digest.projects_dir(repo_dir))
            os.makedirs(store)
            Path(store, 'abcd1234-second.jsonl').write_text('{}\n')
            got = checker.transcript_for('abcd1234-second', repo_dir)
        check("a session under CLAUDE_CONFIG_DIR finds its transcript there",
              got is not None and os.path.dirname(got) == store, detail=repr(got))

    # --- the close's read of this session's worklog items, through the lock's vault path ---
    token = "{" + "{%s}" + "}"
    planted_worklog = (
        "---\nstatus: active\nlast_updated: 2026-01-01\n---\n\n# Worklog\n\n"
        "## Active (2)\n\n### Alpha\n"
        "- [ ] **Tighten the alpha seam** — `chore` · scope `1` · added 2026-01-01\n"
        "  - Context: active context\n  - Session: probe-session-a\n\n"
        "- [ ] **Rename the beta probe** — `chore` · scope `1` · added 2026-01-01\n"
        "  - Context: other context\n  - Session: probe-session-b\n\n"
        "## Future Scope\n> [!example]- Future Scope (1 items)\n> ### Alpha\n"
        "> - `design` · scope `2` · Plan epsilon migration (added 2026-01-01; future context) · session probe-session-a\n")
    with tempfile.TemporaryDirectory() as home:
        vault = os.path.join(home, "vault")
        os.makedirs(os.path.join(vault, "DevProjects", "Proj", "Claude", "TODO"))
        Path(vault, "DevProjects", "Proj", "Claude", "TODO", "Worklog.md").write_text(planted_worklog, encoding="utf-8")
        root = os.path.join(home, "repo")
        os.makedirs(os.path.join(root, ".claude"))
        Path(root, ".claude", "baseline.lock.json").write_text(json.dumps({"substitutions": {
            token % "VAULT_ROOT": vault, token % "PROJECT_NAME": "Proj"}}), encoding="utf-8")
        got = checker.worklog_session_lines("probe-session-a", root)
        check("worklog read: this session's items, document order, with Context",
              got == ["worklog items this session added (open): 2",
                      "  - Tighten the alpha seam — active context",
                      "  - Plan epsilon migration — future context"], detail=got)
        got = checker.worklog_session_lines("probe-session-c", root)
        check("worklog read: a session with no items reads 0, not a missing line",
              got == ["worklog items this session added (open): 0"], detail=got)
    with tempfile.TemporaryDirectory() as bare_root:
        got = checker.worklog_session_lines("probe-session-a", bare_root)
        check("worklog read: an unreadable worklog reads unknown and names why",
              len(got) == 1 and got[0].startswith("worklog items this session added: unknown ("), detail=got)
    with tempfile.TemporaryDirectory() as home:
        vault = os.path.join(home, "vault")
        os.makedirs(os.path.join(vault, "DevProjects", "Proj", "Claude", "TODO"))
        unread = planted_worklog.replace(
            "- [ ] **Rename the beta probe**", "- [ ] a line the parse cannot read\n- [ ] **Rename the beta probe**", 1)
        Path(vault, "DevProjects", "Proj", "Claude", "TODO", "Worklog.md").write_text(unread, encoding="utf-8")
        root = os.path.join(home, "repo")
        os.makedirs(os.path.join(root, ".claude"))
        Path(root, ".claude", "baseline.lock.json").write_text(json.dumps({"substitutions": {
            token % "VAULT_ROOT": vault, token % "PROJECT_NAME": "Proj"}}), encoding="utf-8")
        got = checker.worklog_session_lines("probe-session-a", root)
        check("worklog read: an item line the parse cannot read is named in the report",
              any("a line the parse cannot read" in line for line in got), detail=str(got))

    print()
    n_checks = check.calls
    print("%d/%d cases pass" % (n_checks - len(failures), n_checks))
    for f in failures:
        print("  FAIL " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
