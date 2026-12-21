#!/usr/bin/env python3
"""Proof for tools/dispatch_result.py: every dispatch job's full deliverable at `<outDir>/<label>.md`.

A Workflow run's jobs that could not spill (no-write agent types, or a run without spillDir) have
their final message only in the run's `journal.jsonl`. The tool writes it beside the spilled ones,
leaves a job that spilled alone, and never writes a spill digest in place of a missing spill file.
A sidecar fan-out dir gets the same file from each job's captured stdout. Every case runs the CLI
through a subprocess against a planted session layout.

Run: python3 .claude/tests/test_dispatch_result.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
TOOL = os.path.join(HERE, "..", "tools", "dispatch_result.py")
TMP = tempfile.mkdtemp(prefix="dispatch_result_")


def cli(*args, spawned=False):
    """The tool's `main()` in this process (`_hook_call.call`); `spawned` starts the interpreter, for the one case whose
    subject is the process."""
    if spawned:
        r = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        return r.returncode, r.stdout, r.stderr
    code, out, err, _ = _hook_call.call(TOOL, "", argv=args, script=True)
    return code, out, err


# The checkout a consume judges writeSet paths in: planted, so no git runs on the live checkout.
QUIET_ROOT = os.path.join(TMP, "quiet_root")
os.makedirs(QUIET_ROOT)
subprocess.run(["git", "init", "-q", QUIET_ROOT], check=True)


def plant_run(name, events, record=None):
    """<TMP>/<name>/<sid>/subagents/workflows/<runId>/journal.jsonl plus the sibling run record
    <TMP>/<name>/<sid>/workflows/<runId>.json, the layout the Workflow runtime writes."""
    sid = os.path.join(TMP, name, "sid")
    run = os.path.join(sid, "subagents", "workflows", "wf_test-1")
    os.makedirs(run)
    with open(os.path.join(run, "journal.jsonl"), "w", encoding="utf-8") as fh:
        fh.write('{"type":"launched"}\n')
        for ev in events:
            fh.write(json.dumps(ev) + "\n")
    if record is not None:
        os.makedirs(os.path.join(sid, "workflows"))
        json.dump(record, open(os.path.join(sid, "workflows", "wf_test-1.json"), "w", encoding="utf-8"))
    return run


def started(label, agent):
    return {"type": "started", "key": "k-" + agent, "agentId": agent, "label": label, "phase": "Dispatch"}


def result(agent, text):
    return {"type": "result", "key": "k-" + agent, "agentId": agent, "result": text}


def read(path):
    return open(path, encoding="utf-8").read() if os.path.isfile(path) else None


CASES = []


def case(name, fn):
    CASES.append((name, fn))


# ---- a Workflow run with a spillDir ------------------------------------------------------------
SPILL = os.path.join(TMP, "spill")
os.makedirs(SPILL)
open(os.path.join(SPILL, "author.md"), "w", encoding="utf-8").write("the author's own full spill\n")
RUN = plant_run("wf", [
    started("scout", "a1"), result("a1", "scout full deliverable\nline 2"),
    started("author", "a2"), result("a2", "digest only\ncouldNotSatisfy: none\nFULL: " + SPILL + "/author.md"),
    started("lost", "a3"), result("a3", "digest\nFULL: " + SPILL + "/lost.md"),
    started("odd label/x", "a4"), result("a4", {"structured": True}),
    started("dead", "a5"),
], record={"runId": "wf_test-1", "args": {"spillDir": SPILL}, "result": {"spillDir": SPILL}})
_code, _out, _err = cli(RUN)

case("a no-write job's journal result lands at <spillDir>/<label>.md",
     lambda: read(os.path.join(SPILL, "scout.md")) == "scout full deliverable\nline 2")
case("a job that spilled is left alone",
     lambda: read(os.path.join(SPILL, "author.md")) == "the author's own full spill\n")
case("a spill digest is never written in place of a missing spill file",
     lambda: not os.path.exists(os.path.join(SPILL, "lost.md")) and "lost" in _out)
case("a label is sanitized the way dispatch.js names its spill file",
     lambda: os.path.isfile(os.path.join(SPILL, "odd_label_x.md")))
case("a structured result is written as JSON",
     lambda: json.loads(read(os.path.join(SPILL, "odd_label_x.md")) or "null") == {"structured": True})


# The Read that consumes a materialized deliverable is a `read: workflow-result` moment (`_reach.read_artifact_kinds`):
# the procedure that reaches it runs Bash tools, so nothing under the run's own directory marks the file.
def _kind_of(path):
    sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
    import _reach
    return " ".join(_reach.read_artifact_kinds(path.replace("\\", "/")))


_NO_RESULT = plant_run("nores", [started("dead", "b1")],
                       record={"runId": "wf_test-1", "args": {"spillDir": os.path.join(TMP, "nores_spill")}})
os.makedirs(os.path.join(TMP, "nores_spill"))
cli(_NO_RESULT)
open(os.path.join(TMP, "nores_spill", "dead.md"), "w", encoding="utf-8").write("a file nothing materialized\n")
case("a deliverable the tool wrote is a workflow-result for the Read that consumes it",
     lambda: _kind_of(os.path.join(SPILL, "scout.md")) == "workflow-result")
case("so is one the job spilled itself and the tool kept",
     lambda: _kind_of(os.path.join(SPILL, "author.md")) == "workflow-result")
case("a file beside a run that landed no deliverable is not",
     lambda: _kind_of(os.path.join(TMP, "nores_spill", "dead.md")) == "")
case("a file in a directory the tool never wrote to is not",
     lambda: _kind_of(os.path.join(TMP, "wf", "notes.md")) == "")
# The marker names the deliverables, not the folder: a brief, diff or context file beside them is no result
# (a Workflow's spillDir is often the task's own scratch folder).
for _name, _text in (("context.md", "a brief a seat reads, not a result"), ("scout.reply.md", "the job's trailing reply"),
                     ("scout.json", "{}")):
    open(os.path.join(SPILL, _name), "w", encoding="utf-8").write(_text)
case("a non-deliverable file in a marked folder is not a workflow-result",
     lambda: _kind_of(os.path.join(SPILL, "context.md")) == "")
case("a deliverable's own .reply file is",
     lambda: _kind_of(os.path.join(SPILL, "scout.reply.md")) == "workflow-result")
case("a file of a deliverable's stem that is not the .md is not",
     lambda: _kind_of(os.path.join(SPILL, "scout.json")) == "")
case("a label the tool sanitized is named by its file's stem",
     lambda: _kind_of(os.path.join(SPILL, "odd_label_x.md")) == "workflow-result")
_SECOND = plant_run("second", [started("late", "c1"), result("c1", "a later run's deliverable")],
                    record={"runId": "wf_test-1", "args": {"spillDir": SPILL}})
cli(_SECOND)
case("a second run into the same folder adds its labels and keeps the first's",
     lambda: _kind_of(os.path.join(SPILL, "late.md")) == "workflow-result"
     and _kind_of(os.path.join(SPILL, "scout.md")) == "workflow-result")

# A write fault on the marker costs the trigger, never the verdict on deliverables that landed.
_BLOCKED_SPILL = os.path.join(TMP, "blocked_spill")
os.makedirs(os.path.join(_BLOCKED_SPILL, "workflow.results.json"))  # a directory where the marker file goes
_BLOCKED = plant_run("blocked", [started("solo", "d1"), result("d1", "solo deliverable")],
                     record={"runId": "wf_test-1", "args": {"spillDir": _BLOCKED_SPILL}})
_blocked_code, _blocked_out, _blocked_err = cli(_BLOCKED)
case("a marker that cannot be written leaves a landed run exiting 0 with the deliverable written",
     lambda: _blocked_code == 0 and read(os.path.join(_BLOCKED_SPILL, "solo.md")) == "solo deliverable")
case("and says so on one stderr line",
     lambda: len([l for l in _blocked_err.splitlines() if l.strip()]) == 1 and "workflow.results.json" in _blocked_err)

sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import dispatch_result  # noqa: E402
import post_check  # noqa: E402

_NATIVE_SCHEMA_RETURN = {"verdict": "ok", "claims": [{"id": "c1", "claim": "x", "file": "a.py", "line": 1}]}
_SIDECAR_STREAM = json.dumps({"type": "result", "result": "prose", "structured_output": _NATIVE_SCHEMA_RETURN})
_NATIVE_SPILL = os.path.join(TMP, "native_schema_spill")
os.makedirs(_NATIVE_SPILL)
_NATIVE_RUN = plant_run("native_schema", [started("sch", "s1"), result("s1", _NATIVE_SCHEMA_RETURN)],
                        record={"runId": "wf_test-1", "args": {"spillDir": _NATIVE_SPILL}})
cli(_NATIVE_RUN)
case("a native schema job's object lands as the text a sidecar's structured_output lands as",
     lambda: read(os.path.join(_NATIVE_SPILL, "sch.md")) == dispatch_result.final_message(_SIDECAR_STREAM))
case("post_check reads the claims of that landed deliverable and of the raw native return alike",
     lambda: post_check.result_claims("sch", json.loads(read(os.path.join(_NATIVE_SPILL, "sch.md"))))
     == post_check.result_claims("sch", _NATIVE_SCHEMA_RETURN) and post_check.result_claims("sch", _NATIVE_SCHEMA_RETURN)[0])
case("a job with no result is reported, not written",
     lambda: not os.path.exists(os.path.join(SPILL, "dead.md")) and "dead" in _out)
case("the tool prints each written path",
     lambda: os.path.join(SPILL, "scout.md").replace("\\", "/") in _out.replace("\\", "/"))
case("a job left without a deliverable exits 1",
     lambda: _code == 1)

# ---- a run without spillDir needs --out-dir ----------------------------------------------------
BARE = plant_run("bare", [started("solo", "b1"), result("b1", "solo text")],
                 record={"runId": "wf_test-1", "args": {}, "result": {"solo": "solo text"}})
_bare_code, _bare_out, _bare_err = cli(BARE)
case("a run with no spillDir and no --out-dir is unusable (exit 2)",
     lambda: _bare_code == 2 and "--out-dir" in _bare_err)
BARE_OUT = os.path.join(TMP, "bare_out")
_bo_code, _bo_out, _ = cli(BARE, "--out-dir", BARE_OUT)
case("--out-dir writes every job and exits 0",
     lambda: _bo_code == 0 and read(os.path.join(BARE_OUT, "solo.md")) == "solo text")
_again_code, _again_out, _ = cli(BARE, "--out-dir", BARE_OUT)
case("a second run keeps the written file and still exits 0",
     lambda: _again_code == 0 and read(os.path.join(BARE_OUT, "solo.md")) == "solo text")

# ---- a sidecar fan-out dir ---------------------------------------------------------------------
FAN = os.path.join(TMP, "fan")
os.makedirs(FAN)
with open(os.path.join(FAN, "a.out.json"), "w", encoding="utf-8") as fh:
    fh.write('{"type":"system"}\n{"type":"result","subtype":"success","result":"fan a final"}\n')
with open(os.path.join(FAN, "b.out.json"), "w", encoding="utf-8") as fh:
    fh.write('{"type":"result","result":"fan b final"}')
open(os.path.join(FAN, "b.md"), "w", encoding="utf-8").write("already here")
_fan_code, _fan_out, _ = cli(FAN)
case("a fan-out dir gets <label>.md from each job's stdout result",
     lambda: _fan_code == 0 and read(os.path.join(FAN, "a.md")) == "fan a final")
case("a fan-out job's existing <label>.md is kept",
     lambda: read(os.path.join(FAN, "b.md")) == "already here")

EMPTY = os.path.join(TMP, "empty")
os.makedirs(EMPTY)
_empty = cli(EMPTY)
case("a dir with neither a journal nor job stdout is unusable (exit 2, named)",
     lambda: _empty[0] == 2 and "journal.jsonl" in _empty[2])
_missing = cli(os.path.join(TMP, "nope"))
case("a missing dir is unusable (exit 2, named)",
     lambda: _missing[0] == 2 and "not a directory" in _missing[2])

# ---- a write that dies midway never leaves a deliverable that reads as finished ----------------
sys.path.insert(0, os.path.dirname(TOOL))
import dispatch_result  # noqa: E402

ATOMIC = os.path.join(TMP, "atomic")


def _write_dies(label, text="torn \ud800 text"):
    try:
        dispatch_result.write_deliverable(ATOMIC, label, text)
    except UnicodeEncodeError:
        return True
    return False


dispatch_result.write_deliverable(ATOMIC, "kept", "complete earlier text\n")
_dies_over = _write_dies("kept")
_dies_new = _write_dies("fresh")
case("a failed rewrite leaves the earlier deliverable intact",
     lambda: _dies_over and read(os.path.join(ATOMIC, "kept.md")) == "complete earlier text\n")
case("a failed first write leaves no <label>.md for a later pass to report as kept",
     lambda: _dies_new and not os.path.exists(os.path.join(ATOMIC, "fresh.md")))
case("a failed write leaves no temp file behind",
     lambda: sorted(os.listdir(ATOMIC)) == ["kept.md"])
case("a successful write is UTF-8 with LF endings",
     lambda: dispatch_result.write_deliverable(ATOMIC, "lf", "a\nb\n") and
     open(os.path.join(ATOMIC, "lf.md"), "rb").read() == b"a\nb\n")


# ---- check: fenced JSON Lines blocks in a spill ------------------------------------------------
CHECKS = os.path.join(TMP, "checks")
os.makedirs(CHECKS)


def plant_spill(name, text):
    path = os.path.join(CHECKS, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


_FENCE = "`" * 3
_CLEAN = ("prose\n" + _FENCE + "rules\n" + '{"id":"a","line":1}\n\n' + '{"id":"b","line":2}\n' + _FENCE + "\n"
          + _FENCE + "numbers\n" + '{"token":"5"}\n' + _FENCE + "\n")
_ARGS = ["--block", "rules=id,line", "--block", "numbers=token"]
_clean_path = plant_spill("clean.md", _CLEAN)
_clean = cli("check", _clean_path, *_ARGS)
_short = cli("check", plant_spill("short.md", _CLEAN.replace('{"id":"b","line":2}', '{"id":"b"}')), *_ARGS)
_nojson = cli("check", plant_spill("nojson.md", _CLEAN.replace('{"id":"b","line":2}', "not json")), *_ARGS)
_noblock = cli("check", plant_spill("noblock.md", _CLEAN.split(_FENCE + "numbers")[0]), *_ARGS)
_nonobj = cli("check", plant_spill("nonobj.md", _CLEAN.replace('{"token":"5"}', "[1]")), *_ARGS)
_twice = cli("check", plant_spill("twice.md", _CLEAN + _FENCE + "rules\n" + '{"id":"c","line":3}\n' + _FENCE + "\n"), *_ARGS)
_absent = cli("check", os.path.join(CHECKS, "absent.md"), *_ARGS)
_badspec = cli("check", _clean_path, "--block", "rules")
_noargs = cli("check", _clean_path)

# A job working in a linked worktree writes its report to the main checkout: scratch is gitignored, so only
# that checkout holds it. `consume` runs the job's checks in the worktree, where a repo-relative report path
# does not exist.
_WT_MAIN, _WT_LINKED = os.path.join(TMP, "wt_main"), os.path.join(TMP, "wt_linked")
os.makedirs(os.path.join(_WT_MAIN, "scratch"))


def _wt_git(*args):
    return subprocess.run(["git", "-c", "user.name=proof", "-c", "user.email=proof@example.invalid", *args],
                          cwd=_WT_MAIN, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _wt_check(relpath):
    r = subprocess.run([sys.executable, TOOL, "check", relpath, *_ARGS], cwd=_WT_LINKED, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return r.returncode, r.stdout, r.stderr


_wt_git("init", "-q")
_wt_git("commit", "-q", "--allow-empty", "-m", "seed")
_wt_made = _wt_git("worktree", "add", "-q", "-b", "linked", _WT_LINKED)
with open(os.path.join(_WT_MAIN, "scratch", "report.md"), "w", encoding="utf-8", newline="\n") as _fh:
    _fh.write(_CLEAN)
_wt_found = _wt_check("scratch/report.md")
_wt_absent = _wt_check("scratch/none.md")

case("a repo-relative spill missing from a linked worktree is read from the main checkout",
     lambda: _wt_made.returncode == 0 and _wt_found[0] == 0 and "rules: 2 rows" in _wt_found[1])
case("a spill missing from the worktree and the main checkout exits 2",
     lambda: _wt_absent[0] == 2 and "none.md" in _wt_absent[2])

case("a clean spill exits 0 with a row count per block",
     lambda: _clean[0] == 0 and "rules: 2 rows" in _clean[1] and "numbers: 1 rows" in _clean[1])
case("a row missing a key exits 1 naming block, row and key",
     lambda: _short[0] == 1 and "rules row 2: missing ['line']" in _short[1])
case("a row that is not JSON exits 1 naming the row",
     lambda: _nojson[0] == 1 and "rules row 2: not JSON" in _nojson[1])
case("a row that is JSON but not an object exits 1",
     lambda: _nonobj[0] == 1 and "numbers row 1: not a JSON object" in _nonobj[1])
case("a missing block exits 1 naming it",
     lambda: _noblock[0] == 1 and "MISSING block numbers" in _noblock[1])
case("a block name fenced twice is read as one block",
     lambda: _twice[0] == 0 and "rules: 3 rows" in _twice[1])
case("an unreadable spill exits 2",
     lambda: _absent[0] == 2)
case("a --block without keys exits 2",
     lambda: _badspec[0] == 2)

_PROSE = "# report\n\nDone.\n"
_claims_ok = cli("check", plant_spill("claims_ok.md", _PROSE + _FENCE + "claims\n" + '{"id":"c1","claim":"x"}\n' + _FENCE + "\n"))
_claims_bad = cli("check", plant_spill("claims_bad.md", _PROSE + _FENCE + "claims\n" + "not json\n" + _FENCE + "\n"))
_claims_arr = cli("check", plant_spill("claims_arr.md", _PROSE + _FENCE + "claims\n" + "[1]\n" + _FENCE + "\n"))
_plain = cli("check", plant_spill("plain.md", _PROSE))
_blank = cli("check", plant_spill("empty.md", "  \n\n"))
_empty_block = cli("check", plant_spill("empty_block.md", "\n"), "--block", "rules=id")
_absent_plain = cli("check", os.path.join(CHECKS, "absent_plain.md"))

case("check with no --block passes a non-empty report and says OK",
     lambda: _noargs[0] == 0 and _plain[0] == 0 and "OK" in _plain[1])
case("check with no --block parses a claims fence when present and passes a clean one",
     lambda: _claims_ok[0] == 0 and "claims: 1 rows" in _claims_ok[1])
case("check with no --block fails a claims fence whose row is not JSON, or not an object",
     lambda: _claims_bad[0] == 1 and "claims row 1: not JSON" in _claims_bad[1]
     and _claims_arr[0] == 1 and "claims row 1: not a JSON object" in _claims_arr[1])
case("check with no --block fails an empty report naming it, and an absent one exits 2",
     lambda: _blank[0] == 1 and "EMPTY report" in _blank[1] and _absent_plain[0] == 2)
case("--block stays the stricter form: an empty report fails it too",
     lambda: _empty_block[0] == 1 and "EMPTY report" in _empty_block[1])


# ---- consume: one label of a Workflow run, its checks, changed paths and diff ------------------
FIXTURE_SESSION = os.path.join(HERE, "fixtures", "workflow_replay", "session")
FIXTURE_RUN_ID = "wf_7c3b636b-5e2"
START_MS = 1791559396108  # the replay fixture's startedAt for its first agent


def script(name, body):
    """A planted Python file a check runs, as the posix path its bash shell needs."""
    path = os.path.join(TMP, "scripts", name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(body)
    return path.replace("\\", "/")


def plant_consume(name, text, task, *, label="w1", status="completed", brief_age=-120, brief_body=None):
    """A Workflow run dir built from the replay fixture's run record: one dispatch.js job `label`
    whose brief holds `task` and whose journal result is `text`. The brief's mtime sits
    `brief_age` seconds from the run start. Returns (run dir, spill dir, brief path)."""
    root = os.path.join(TMP, name)
    sid = os.path.join(root, "sid")
    run = os.path.join(sid, "subagents", "workflows", FIXTURE_RUN_ID)
    os.makedirs(run)
    spill = os.path.join(root, "spill")
    os.makedirs(spill)
    brief = os.path.join(root, "brief.md")
    if brief_body is None:
        brief_body = "Brief prose.\n" + ("" if task is None else "```task\n" + json.dumps(task) + "\n```\n")
    with open(brief, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(brief_body)
    os.utime(brief, (START_MS / 1000 + brief_age, START_MS / 1000 + brief_age))
    with open(os.path.join(run, "journal.jsonl"), "w", encoding="utf-8") as fh:
        for ev in ({"type": "launched"}, started(label, "c1"), result("c1", text)):
            fh.write(json.dumps(ev) + "\n")
    with open(os.path.join(FIXTURE_SESSION, "workflows", FIXTURE_RUN_ID + ".json"), encoding="utf-8") as fh:
        record = json.load(fh)
    record.update(status=status, result=None,
                  args={"jobs": [{"label": label, "promptPath": brief, "agentType": "lane-author"}],
                        "spillDir": spill},
                  workflowProgress=[{"type": "workflow_agent", "index": 1, "label": label, "agentId": "c1",
                                     "state": "done", "startedAt": START_MS, "queuedAt": START_MS - 1}])
    os.makedirs(os.path.join(sid, "workflows"))
    with open(os.path.join(sid, "workflows", FIXTURE_RUN_ID + ".json"), "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    return run, spill, brief


def consume(run, label, *extra, timeout="20"):
    return cli("consume", run, "--label", label, "--check-timeout", timeout, *extra)


PY_OK = "python3 -c \"print('check ran')\""
_ok_run, _ok_spill, _ = plant_consume("pass", "done\n", {"check": [PY_OK]})
_pass = consume(_ok_run, "w1")
case("consume prints PASS for a passing check and exits 0",
     lambda: _pass[0] == 0 and "CHECK 1 PASS" in _pass[1])
_indented = consume(plant_consume("indented", "done\n", None, brief_body=
                                  "```task\n" + json.dumps({"check": [PY_OK], "writeSet": ["a.py"]}, indent=1) + "\n```\n")[0], "w1",
                    "--root", QUIET_ROOT)
case("a task block printed over several lines is one JSON object and runs",
     lambda: _indented[0] == 0 and "CHECK 1 PASS" in _indented[1])
_bare = consume(plant_consume("strcheck", "done\n", {"check": PY_OK})[0], "w1")
case("a check given as one string runs as a one-entry list",
     lambda: _bare[0] == 0 and "CHECK 1 PASS" in _bare[1])
case("consume writes the label's deliverable to the spill dir",
     lambda: read(os.path.join(_ok_spill, "w1.md")) == "done\n")
case("consume's output holds no rating, verdict or commit text",
     lambda: "CHECK 1 PASS" in _pass[1] and not any(word in _pass[1] for word in ("RATED", "clean", "defects", "git commit")))

_boom = script("boom.py", "import sys\nprint('boom')\nsys.exit(3)\n")
_fail = consume(plant_consume("fail", "done\n", {"check": ["python3 " + _boom]})[0], "w1")
case("consume prints FAIL with the output tail for a failing check and exits 1",
     lambda: _fail[0] == 1 and "CHECK 1 FAIL" in _fail[1] and "boom" in _fail[1])

_sleep = script("sleep30.py", "import time\ntime.sleep(30)\n")
_timeout = consume(plant_consume("timeout", "done\n", {"check": ["python3 " + _sleep]})[0], "w1", timeout="2")
case("a check past --check-timeout reports TIMEOUT, never a pass, and exits 1",
     lambda: _timeout[0] == 1 and "TIMEOUT" in _timeout[1] and "PASS" not in _timeout[1])

GRAND_MARK = os.path.join(TMP, "grandchild.marker")
_grand_child = script("grand.py", "import time\ntime.sleep(4)\nopen(%r, 'w').write('x')\n" % GRAND_MARK)
_spawner = script("spawn.py", "import subprocess, sys, time\nsubprocess.Popen([sys.executable, %r])\n"
                  "time.sleep(30)\n" % _grand_child)
_grand = consume(plant_consume("grand", "done\n", {"check": ["python3 " + _spawner]})[0], "w1", timeout="2")
time.sleep(5)
case("a check whose grandchild outlives the deadline leaves no process that writes after it",
     lambda: _grand[0] == 1 and "TIMEOUT" in _grand[1] and not os.path.exists(GRAND_MARK))

# The cap judges the check's own run: seconds it spends queued for a machine slot do not count, a hang after admission does.
_TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, _TOOLS)
import machine_slots  # noqa: E402
POOL = os.path.join(TMP, "slot_pool")
_pool_env = {"HARNESS_SLOT_DIR": POOL, "HARNESS_MACHINE_SLOTS": "1"}
_slot_script = lambda name, after: script(name, "import sys\nsys.path.insert(0, %r)\nimport machine_slots as s\n"
                                          "held = s.take()\n%s" % (_TOOLS, after))


def _consume_while_pool_held(name, command, cap, hold_after_ticket):
    """Consume a check running `command` with the planted pool held whole; the lanes are let go `hold_after_ticket`
    seconds after the check's ticket enters the queue."""
    import threading
    saved = {k: os.environ.get(k) for k in (*_pool_env, "HARNESS_SLOT_BUDGET")}
    os.environ.update(_pool_env)
    os.environ.pop("HARNESS_SLOT_BUDGET", None)
    lanes = machine_slots.take(exclusive=True)

    def let_go():
        queue = os.path.join(POOL, "queue")
        until = time.monotonic() + 60
        while time.monotonic() < until and not (os.path.isdir(queue) and machine_slots._queued(queue)):
            time.sleep(.05)
        time.sleep(hold_after_ticket)
        machine_slots.release_all(lanes)
    holder = threading.Thread(target=let_go)
    holder.start()
    try:
        return consume(plant_consume("queued_%s" % name, "done\n", {"check": [command]})[0], "w1", timeout=str(cap))
    finally:
        holder.join(70)
        machine_slots.release_all(lanes)
        for key, value in saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)


# The shape most checks take: the `run` command of machine_slots between the check and the queue. The cap is wide
# because the process starts around the wait count toward it, and a loaded machine slows each start.
_queued_cli = _consume_while_pool_held(
    "cli", "python3 %s run -- python3 -c pass" % os.path.join(_TOOLS, "machine_slots.py").replace("\\", "/"), 10, 11)
case("a check that queues through `machine_slots.py run` longer than the cap and then runs briefly passes",
     lambda: _queued_cli[0] == 0 and "CHECK 1 PASS" in _queued_cli[1])
_queued_hang = _consume_while_pool_held(
    "hang", "python3 " + _slot_script("queued_hang.py", "import time\ntime.sleep(60)\n"), 3, 1)
case("a check that hangs after it is admitted is stopped at the cap",
     lambda: _queued_hang[0] == 1 and "TIMEOUT" in _queued_hang[1])

HELD_MARK = os.path.join(TMP, "held.marker")
_held_mark = script("held_mark.py", "open(%r, 'w').write('x')\n" % HELD_MARK)
_held = consume(plant_consume("held", "done\n", {"check": ["python3 " + _held_mark]}, brief_age=120)[0], "w1")
case("a brief written after the run start is HELD: nothing runs, exit 1",
     lambda: _held[0] == 1 and "HELD" in _held[1] and not os.path.exists(HELD_MARK))

# A brief with no task block (a hand-written lane brief) names no check and no writeSet: every other fact
# still prints, the exit is non-zero so the run cannot read as a pass, and a block that is present but
# malformed stays a refusal that names the keys.
_no_fence = consume(plant_consume("nofence", 'result\nchangedPaths: ["inside.txt"]\n', None)[0], "w1",
                    "--root", QUIET_ROOT)
_no_fence_spill = os.path.join(TMP, "nofence", "spill")
case("a brief with no task block still prints the digest, the deliverable, the manifest and a NO TASK BLOCK line, and exits 1",
     lambda: _no_fence[0] == 1 and "DIGEST" in _no_fence[1] and "NO TASK BLOCK" in _no_fence[1]
     and any(l.startswith("DELIVERABLE ") for l in _no_fence[1].splitlines())
     and any(l.startswith("MANIFEST ") and "refused" not in l for l in _no_fence[1].splitlines())
     and read(os.path.join(_no_fence_spill, "w1.md")) is not None
     and os.path.isfile(os.path.join(_no_fence_spill, "w1.manifest.json")))
case("a brief with no task block runs no check and flags no path as outside a writeSet it does not have",
     lambda: "CHECK " not in _no_fence[1] and "outside-writeSet" not in _no_fence[1]
     and any(l.startswith("CHANGED ") and "inside.txt" in l for l in _no_fence[1].splitlines()))
_empty_check = consume(plant_consume("emptycheck", "done\n", {"check": []})[0], "w1")
_two_fences = consume(plant_consume("twofence", "done\n", None, brief_body=
                                    '```task\n{"check": ["x"]}\n```\n```task\n{"check": ["y"]}\n```\n')[0], "w1")
_no_check_key = consume(plant_consume("nocheckkey", "done\n", {"writeSet": ["a.py"]})[0], "w1")
case("a task block that is present but empty, doubled or without check is refused (exit 2), the message naming the key",
     lambda: _empty_check[0] == 2 and "check" in _empty_check[2] and "DIGEST" not in _empty_check[1]
     and _two_fences[0] == 2 and "one task block" in _two_fences[2]
     and _no_check_key[0] == 2 and "check" in _no_check_key[2])
_bad_returned = consume(plant_consume("badreturned", "result\nchangedPaths: not-a-list\n", {"check": [PY_OK]})[0], "w1")
case("a changedPaths line that is not a JSON list does not withhold the digest: a warning, the checks still run, exit 1",
     lambda: _bad_returned[0] == 1 and "DIGEST" in _bad_returned[1] and "WARNING" in _bad_returned[1]
     and "CHECK 1 PASS" in _bad_returned[1])

FLOOR_MARK = os.path.join(TMP, "floor.marker")
_floor_mark = script("floor_mark.py", "open(%r, 'w').write('x')\n" % FLOOR_MARK)
_floor = []
for _n, _cmd in enumerate(("git add .claude/scratch/floor.txt", "git commit -m refused", "git push origin main")):
    _floor.append(consume(plant_consume("floor%d" % _n, "done\n", {"check": ["python3 " + _floor_mark, _cmd]})[0], "w1"))
case("a check that writes the index, commits or pushes is refused before any check runs (exit 2)",
     lambda: all(r[0] == 2 and "floor-guarded" in r[2] for r in _floor) and not os.path.exists(FLOOR_MARK))

import importlib.util

_spec = importlib.util.spec_from_file_location("dispatch_result_tool", TOOL)
_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tool)
# `floor_reason` replays dangerous_shell_guard against `REPO`, and a discard check reads that checkout's diff: plant it,
# with `x/notes.txt` committed then edited, so `git checkout -- notes.txt` there really would discard work.
import pathlib

_FLOOR_REPO = os.path.join(TMP, "floor_repo")
os.makedirs(os.path.join(_FLOOR_REPO, "x"))
for _args in (("init", "-q"), ("config", "user.name", "proof"), ("config", "user.email", "proof@example.invalid")):
    subprocess.run(["git", "-C", _FLOOR_REPO, *_args], check=True)
open(os.path.join(_FLOOR_REPO, "x", "notes.txt"), "w", encoding="utf-8", newline="\n").write("committed\n")
subprocess.run(["git", "-C", _FLOOR_REPO, "add", "x/notes.txt"], check=True)
subprocess.run(["git", "-C", _FLOOR_REPO, "commit", "-q", "-m", "seed"], check=True)
open(os.path.join(_FLOOR_REPO, "x", "notes.txt"), "w", encoding="utf-8", newline="\n").write("edited\n")
_tool.REPO = pathlib.Path(_FLOOR_REPO)
_KILL_ALLOWED = ("grep -n kill notes.txt", "git log --grep=kill", "echo taskkill is refused",
                 "python3 .claude/tools/reap.py kill --pid 1")
_KILL_REFUSED = ("taskkill /F /PID 1", "echo reap.py; taskkill /F /PID 1", "kill -9 1234",
                 "ps | xargs kill", "pwsh -Command Stop-Process -Id 1", "python3 other.py && taskkill /PID 1")
case("a check that only names kill, or runs the reaper, is not a process kill",
     lambda: all(_tool.floor_reason(c) is None for c in _KILL_ALLOWED))
case("a check that runs taskkill, kill or Stop-Process is refused even beside a mention of reap.py",
     lambda: all(_tool.floor_reason(c) == "kills a process outside tools/reap.py" for c in _KILL_REFUSED))
case("a reaper call by any Python spelling is the reaper, not a process kill",
     lambda: not any(_tool._kills_process(p + " .claude/tools/reap.py kill --pid 1")
                     for p in ("python3", "py", "python3.12", "/usr/bin/python3.12", "python3.12.exe")))
_DISCARD_REFUSED = ("git reset --hard HEAD", "git clean -fd", "cd x && git checkout -- notes.txt")
_DISCARD_ALLOWED = ("git clean -n", "git status --short", "git diff --stat")
case("a check that the floor's git check would block as a discard is refused; a dry run or a read is not",
     lambda: all(_tool.floor_reason(c) == "discards work dangerous_shell_guard blocks" for c in _DISCARD_REFUSED)
     and all(_tool.floor_reason(c) is None for c in _DISCARD_ALLOWED))

_changed = consume(plant_consume("changed",'result\nchangedPaths: ["inside.txt", "outside.txt"]\n',
                                 {"check": [PY_OK], "writeSet": ["inside.txt"]})[0], "w1", "--root", QUIET_ROOT)
case("a returned changedPaths entry outside writeSet is flagged outside-writeSet",
     lambda: _changed[0] == 0 and any("outside.txt" in l and "outside-writeSet" in l for l in _changed[1].splitlines()))

# A commitMessage line past line 30 of the report still surfaces: consume reads the whole report.
os.makedirs(os.path.join(QUIET_ROOT, "msg"), exist_ok=True)
with open(os.path.join(QUIET_ROOT, "msg", "commit.msg.txt"), "w", encoding="utf-8", newline="\n") as fh:
    fh.write("feat(x): a message\n")
_cm_body = "result\n" + "".join("filler %d\n" % i for i in range(40))
_cm_found = consume(plant_consume("commitmsg", _cm_body + 'changedPaths: ["inside.txt"]\ncommitMessage: msg/commit.msg.txt\n',
                                  {"check": [PY_OK], "writeSet": ["inside.txt"]})[0], "w1", "--root", QUIET_ROOT)
_cm_missing = consume(plant_consume("commitmiss", _cm_body + 'changedPaths: ["inside.txt"]\ncommitMessage: msg/absent.msg.txt\n',
                                    {"check": [PY_OK], "writeSet": ["inside.txt"]})[0], "w1", "--root", QUIET_ROOT)
case("consume prints COMMIT_MESSAGE for a commitMessage line past line 30 of the report",
     lambda: _cm_found[0] == 0 and "COMMIT_MESSAGE msg/commit.msg.txt" in _cm_found[1].splitlines())
case("consume marks a named commit-message file that does not exist as missing",
     lambda: "COMMIT_MESSAGE msg/absent.msg.txt missing" in _cm_missing[1].splitlines())

_running = consume(plant_consume("running", "done\n", {"check": [PY_OK]}, status="running")[0], "w1")
_stopped = consume(plant_consume("stopped", "done\n", {"check": [PY_OK]}, status="stopped")[0], "w1")
case("a workflow run the host stopped is terminal, so its deliverable is consumed (not refused as not terminal)",
     lambda: "not terminal" not in _stopped[2] and _stopped[0] == 0)
_absent = consume(_ok_run, "no-such-label")
case("a run that is not terminal, or a label absent from the run, is refused (exit 2)",
     lambda: _running[0] == 2 and "not terminal" in _running[2] and _absent[0] == 2 and "no-such-label" in _absent[2])

# ---- consume: a gitignored file under writeSet is a changed path too ---------------------------
GIT_ROOT = os.path.join(TMP, "gitroot")
os.makedirs(os.path.join(GIT_ROOT, "ignored"))
subprocess.run(["git", "init", "-q", GIT_ROOT], check=True)
open(os.path.join(GIT_ROOT, ".gitignore"), "w", encoding="utf-8", newline="\n").write("ignored/\n")
open(os.path.join(GIT_ROOT, "ignored", "planted.txt"), "w", encoding="utf-8").write("planted\n")
_older = os.path.join(GIT_ROOT, "ignored", "older.txt")
open(_older, "w", encoding="utf-8").write("older\n")
os.utime(_older, (START_MS / 1000 - 100, START_MS / 1000 - 100))
open(os.path.join(GIT_ROOT, "fresh.txt"), "w", encoding="utf-8").write("untracked body\n")
_gi_run, _gi_spill, _ = plant_consume("gitignored", "done\n", {"check": [PY_OK], "writeSet": ["ignored", "fresh.txt"]})
_gi = dispatch_result.consume(_gi_run, "w1", GIT_ROOT, 20)
case("a gitignored new file under a writeSet directory is listed as !! inside writeSet",
     lambda: any(row["status"] == "!!" and row["path"] == "ignored/planted.txt" and not row["outside"]
                 for row in _gi["changed"]))
case("the diff carries the content of a new untracked file and of a new gitignored file",
     lambda: "+untracked body" in _gi.get("diff", "") and "+planted" in _gi.get("diff", "")
     and "older" not in _gi.get("diff", ""))
case("a gitignored file older than the run start is not listed",
     lambda: not any(row["path"].endswith("older.txt") for row in _gi["changed"]))
_gi_cli = consume(plant_consume("gitignored_cli", "done\n", {"check": [PY_OK], "writeSet": ["fresh.txt"]})[0], "w1",
                  "--root", GIT_ROOT)
case("the consume command judges writeSet paths in the checkout --root names, not the tool's own",
     lambda: _gi_cli[0] == 0 and "CHANGED ?? fresh.txt" in _gi_cli[1].splitlines())

# ---- consume: a sidecar source (a -R record or a fan-out out dir) with --brief -------------------
def plant_sidecar(name, task):
    """A sidecar -R record `w1.record.json` with its .exit, .pid and captured .out, and a brief whose
    mtime sits before the record's .pid (the sidecar run start). Returns (record, brief, folder)."""
    folder = os.path.join(TMP, name)
    os.makedirs(folder)
    record = os.path.join(folder, "w1.record.json")
    with open(record, "w", encoding="utf-8") as fh:
        json.dump({"label": "w1", "requestedModel": "proof-model-a", "effort": "low",
                   "servedModel": "proof-model-a", "transport": "anthropic", "exitCode": 0}, fh)
    with open(record + ".exit", "w", encoding="utf-8") as fh:
        fh.write("0")
    with open(record + ".pid", "w", encoding="utf-8") as fh:
        fh.write("pid=1 launch=proof\n")
    with open(record + ".out", "w", encoding="utf-8") as fh:
        fh.write('{"type":"result","result":"sidecar final"}\n')
    brief = os.path.join(folder, "brief.md")
    with open(brief, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("Brief prose.\n```task\n" + json.dumps(task) + "\n```\n")
    stamp = time.time()
    os.utime(brief, (stamp - 120, stamp - 120))
    os.utime(record + ".pid", (stamp - 60, stamp - 60))
    return record, brief, folder


_sc_record, _sc_brief, _sc_dir = plant_sidecar("sc_pass", {"check": [PY_OK]})
_sc_pass = cli("consume", _sc_record, "--label", "w1", "--brief", _sc_brief, "--check-timeout", "20")
_sc_nobrief = cli("consume", _sc_record, "--label", "w1", "--check-timeout", "20")
case("a sidecar -R record with --brief runs its checks: CHECK PASS, exit 0",
     lambda: _sc_pass[0] == 0 and "CHECK 1 PASS" in _sc_pass[1])
case("a sidecar -R record without --brief prints its facts, names NO TASK BLOCK with --brief and exits 1",
     lambda: _sc_nobrief[0] == 1 and "DIGEST" in _sc_nobrief[1] and "MANIFEST" in _sc_nobrief[1]
     and any(line.startswith("NO TASK BLOCK") and "--brief" in line and "amendment" in line
             for line in _sc_nobrief[1].splitlines()))
case("a sidecar deliverable is <label>.md beside its record, from the captured final message",
     lambda: read(os.path.join(_sc_dir, "w1.md")) == "sidecar final")
case("consume writes <label>.manifest.json for a sidecar source, requested fields from its record",
     lambda: json.loads(read(os.path.join(_sc_dir, "w1.manifest.json")) or "{}")
     .get("jobs", [{}])[0].get("requested", {}).get("model") == "proof-model-a")
open(os.path.join(_sc_dir, "w1.out.json"), "w", encoding="utf-8").write('{"type":"result","result":"sidecar final"}\n')
_fan_side = cli("consume", _sc_dir, "--label", "w1", "--brief", _sc_brief, "--check-timeout", "20")
case("a fan-out out dir with --brief runs its checks: CHECK PASS, exit 0",
     lambda: _fan_side[0] == 0 and "CHECK 1 PASS" in _fan_side[1])

_inv_nobrief = cli("consume", _sc_dir, "--label", "w1", "--check-timeout", "20")
with open(os.path.join(_sc_dir, "fanout-proof.inventory.json"), "w", encoding="utf-8") as _fh:
    json.dump({"jobs": [{"label": "w1", "brief": _sc_brief}]}, _fh)
_inv_brief = cli("consume", _sc_dir, "--label", "w1", "--check-timeout", "20")
case("a fan-out inventory with no brief and no --brief prints its facts and names NO TASK BLOCK, exit 1",
     lambda: _inv_nobrief[0] == 1 and "DIGEST" in _inv_nobrief[1] and "NO TASK BLOCK" in _inv_nobrief[1])
case("a fan-out inventory carrying brief lets consume run without --brief",
     lambda: _inv_brief[0] == 0 and "CHECK 1 PASS" in _inv_brief[1])

# An ended journal row is the launcher's end record; .exit is not required once it exists.
_jr_record, _jr_brief, _jr_dir = plant_sidecar("sc_journal_ended", {"check": [PY_OK]})
os.remove(_jr_record + ".exit")
with open(_jr_record + ".journal.jsonl", "w", encoding="utf-8", newline="\n") as _fh:
    _fh.write(json.dumps({"event": "ended", "rc": 0, "record": _jr_record}) + "\n")
_jr_pass = cli("consume", _jr_record, "--label", "w1", "--brief", _jr_brief, "--check-timeout", "20")
case("a sidecar with an ended journal row and no .exit is terminal: consume runs its checks, exit 0",
     lambda: _jr_pass[0] == 0 and "CHECK 1 PASS" in _jr_pass[1] and "not terminal" not in _jr_pass[2])

_sc_nb_record, _sc_nb_brief, _ = plant_sidecar("sc_noblock", {"check": [PY_OK]})
with open(_sc_nb_brief, "w", encoding="utf-8", newline="\n") as _fh:
    _fh.write("A hand-written lane brief with no task block.\n")
_sc_nb = cli("consume", _sc_nb_record, "--label", "w1", "--brief", _sc_nb_brief, "--check-timeout", "20")
case("a sidecar record whose brief has no task block prints its facts, names NO TASK BLOCK and exits 1",
     lambda: _sc_nb[0] == 1 and "NO TASK BLOCK" in _sc_nb[1] and "DIGEST" in _sc_nb[1])

_wf_np_run, _, _ = plant_consume("wf_noprompt", "done\n", {"check": [PY_OK]})
_wf_np_record = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_wf_np_run))), "workflows", FIXTURE_RUN_ID + ".json")
with open(_wf_np_record, encoding="utf-8") as _fh:
    _wf_np = json.load(_fh)
_wf_np["args"]["jobs"][0].pop("promptPath")
with open(_wf_np_record, "w", encoding="utf-8") as _fh:
    json.dump(_wf_np, _fh)
_wf_nobrief = consume(_wf_np_run, "w1")
case("a Workflow job whose record names no brief and no --brief prints its facts, names NO TASK BLOCK, exit 1",
     lambda: _wf_nobrief[0] == 1 and "DIGEST" in _wf_nobrief[1] and "NO TASK BLOCK" in _wf_nobrief[1]
     and "CHECK" not in _wf_nobrief[1])


# ---- consume: an amend file the job never read --------------------------------------------------
def read_events(path, ok, use_id="toolu_proof"):
    """A Read tool_use and its tool_result, cut from a captured sidecar stream (q5-waves-2.out.json)."""
    use = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": use_id, "name": "Read", "input": {"file_path": path}}]}}
    res = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": use_id, "is_error": not ok,
         "content": "1\tamended" if ok else "File does not exist."}]}}
    return json.dumps(use) + "\n" + json.dumps(res) + "\n"


def amend_scene(name, stream, amend=True):
    record, brief, folder = plant_sidecar(name, {"check": [PY_OK]})
    if amend:
        open(brief + ".amend.md", "w", encoding="utf-8").write("Amendment 1\n")
    open(record + ".out", "w", encoding="utf-8").write(
        stream(brief) + '{"type":"result","result":"sidecar final"}\n')
    return cli("consume", record, "--label", "w1", "--brief", brief, "--check-timeout", "20")


_am_none = amend_scene("am_none", lambda brief: "")
_am_failed = amend_scene("am_failed", lambda brief: read_events(brief + ".amend.md", ok=False))
_am_read = amend_scene("am_read", lambda brief: read_events(brief.replace("/", "\\") + ".amend.md", ok=True))
_am_absent = amend_scene("am_absent", lambda brief: read_events(brief + ".amend.md", ok=False), amend=False)
case("an amend file the job never read prints AMEND UNREAD with its path",
     lambda: "AMEND UNREAD" in _am_none[1] and ".amend.md" in _am_none[1])
case("an amend file the job only failed to read (read before it was written) prints AMEND UNREAD",
     lambda: "AMEND UNREAD" in _am_failed[1])
case("a successful Read of the amend file, in either slash spelling, prints nothing",
     lambda: _am_read[0] == 0 and "AMEND UNREAD" not in _am_read[1])
case("no amend file prints nothing",
     lambda: _am_absent[0] == 0 and "AMEND UNREAD" not in _am_absent[1])

os.environ["HARNESS_HOOK_STATE_DIR"] = os.path.join(TMP, "hook_state")
import amend_delivery  # noqa: E402


def receipt_scene(name, delivered_text):
    """An amend file never Read in the stream, with a hooks/amend_delivery.py receipt for `delivered_text`."""
    def stream(brief):
        payload = {"session_id": "job-" + name, "transcript_path": "", "cwd": TMP}
        os.makedirs(os.path.dirname(amend_delivery.receipt_path(brief + ".amend.md")), exist_ok=True)
        current = open(brief + ".amend.md", encoding="utf-8").read()
        open(brief + ".amend.md", "w", encoding="utf-8").write(delivered_text)
        amend_delivery.claim(payload, brief + ".amend.md")
        open(brief + ".amend.md", "w", encoding="utf-8").write(current)
        return ""
    return amend_scene(name, stream)


_am_delivered = receipt_scene("am_delivered", "Amendment 1\n")
_am_stale = receipt_scene("am_stale", "Amendment 0\n")
os.environ.pop("HARNESS_HOOK_STATE_DIR")
case("an amendment the hook delivered (a receipt for its current text) prints nothing, with no Read in the stream",
     lambda: _am_delivered[0] == 0 and "AMEND UNREAD" not in _am_delivered[1])
case("a receipt for an earlier revision only still prints AMEND UNREAD",
     lambda: "AMEND UNREAD" in _am_stale[1])


def stop_feedback_stream(feedback):
    """Report, then a Stop hook's feedback turn, then a second report: event shapes cut from the live amendment proof's
    `w1.record.json.out` (session 9660e6b7), text trimmed."""
    def text(role, body):
        return json.dumps({"type": role, "message": {"role": role, "content": [{"type": "text", "text": body}]}})
    return "\n".join([text("assistant", "Report one."), text("user", "Stop hook feedback:\n" + feedback),
                      text("assistant", "Report two, in full.")]) + "\n"


case("a job that re-issued its report after an amendment's blocked stop is not flagged as answering a later turn",
     lambda: not dispatch_result.answered_after_report(stop_feedback_stream(
         "[amendment] Your parent amended your brief after your last tool call: C:\\b.md.amend.md (revision 0adf3fc0). "
         "Apply it now; it overrides the brief where they differ. Then end with your full report again, naming what "
         "you applied. Full text:\n\nAmendment R3.\n")))
case("other stop feedback before a later reply is still flagged",
     lambda: dispatch_result.answered_after_report(stop_feedback_stream("Run the tests before you finish.")))


def git_in(work, *args):
    subprocess.run(["git", "-C", work, *args], check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_DATE="2001-01-01T00:00:00Z", GIT_COMMITTER_DATE="2001-01-01T00:00:00Z")
                   if args[0] == "commit" and "base" in args else None)


_wd_check = "python3 -c \"import sys; sys.exit(open('marker.txt').read().strip() != 'job')\""
_wd_record, _wd_brief, _wd_dir = plant_sidecar("sc_workdir", {"check": [_wd_check], "writeSet": ["marker.txt"]})
open(os.path.join(_wd_dir, "w1.out.json"), "w", encoding="utf-8").write('{"type":"result","result":"sidecar final"}\n')
_wd = os.path.join(TMP, "sc_workdir_tree")
os.makedirs(_wd)
git_in(_wd, "init", "-q")
git_in(_wd, "config", "user.email", "proof@example.com")
git_in(_wd, "config", "user.name", "proof")
open(os.path.join(_wd, "marker.txt"), "w", encoding="utf-8").write("base\n")
git_in(_wd, "add", "marker.txt")
git_in(_wd, "commit", "-q", "-m", "base")
open(os.path.join(_wd, "marker.txt"), "w", encoding="utf-8").write("job\n")
git_in(_wd, "commit", "-q", "-am", "the job's commit")
for _inv_name, _entry in (("fanout-a.inventory.json", {"label": "w1", "recordPath": _wd_record, "workdir": _wd}),
                          ("fanout-b.inventory.json", {"label": "w1", "recordPath": _wd_record})):
    with open(os.path.join(_wd_dir, _inv_name), "w", encoding="utf-8") as fh:
        json.dump({"schemaVersion": 1, "jobs": [_entry]}, fh)
_wd_run = cli("consume", _wd_dir, "--label", "w1", "--brief", _wd_brief, "--check-timeout", "20")
case("a fan-out job with an inventory workdir runs its checks in that workdir, not the repo root",
     lambda: _wd_run[0] == 0 and "CHECK 1 PASS" in _wd_run[1])
case("a fan-out job's commits in its workdir since the run start list as changed, with their diff",
     lambda: "CHANGED unchanged marker.txt" not in _wd_run[1] and "marker.txt" in _wd_run[1]
     and "+job" in _wd_run[1])
open(_wd_record + ".out", "w", encoding="utf-8").write('{"type":"result","result":"sidecar final"}\n')
_wd_rec_run = cli("consume", _wd_record, "--label", "w1", "--brief", _wd_brief, "--check-timeout", "20")
case("a fan-out job consumed through its record file runs its checks in the inventory's workdir too",
     lambda: _wd_rec_run[0] == 0 and "CHECK 1 PASS" in _wd_rec_run[1])
# A worktree job's writeSet names its run folder by an absolute path outside the worktree; git refuses a pathspec
# outside the repository for the whole call, which must not hide the worktree's own committed files.
_wo_rundir = os.path.join(TMP, "sc_workdir_rundir")
os.makedirs(_wo_rundir)
_wo_record, _wo_brief, _wo_dir = plant_sidecar("sc_workdir_out", {"check": [_wd_check],
                                                                  "writeSet": ["marker.txt", _wo_rundir.replace(os.sep, "/") + "/"]})
open(os.path.join(_wo_dir, "w1.out.json"), "w", encoding="utf-8").write('{"type":"result","result":"sidecar final"}\n')
_wo_base = subprocess.run(["git", "-C", _wd, "rev-list", "--max-parents=0", "HEAD"], capture_output=True, text=True).stdout.strip()
with open(os.path.join(_wo_dir, "fanout-a.inventory.json"), "w", encoding="utf-8") as fh:
    json.dump({"schemaVersion": 1, "jobs": [{"label": "w1", "recordPath": _wo_record, "workdir": _wd, "startHead": _wo_base}]}, fh)
_wo_run = cli("consume", _wo_dir, "--label", "w1", "--brief", _wo_brief, "--check-timeout", "20")
case("a writeSet entry outside the job's checkout leaves the checkout's committed files listed as changed",
     lambda: _wo_run[0] == 0 and "CHANGED committed marker.txt" in _wo_run[1])
# A writeSet entry may name a folder inside the job's checkout by its absolute path; git lists the files under it
# by repo-relative path, and they lie inside that entry.
_wa = os.path.join(TMP, "sc_abs_tree")
os.makedirs(os.path.join(_wa, "runout"))
git_in(_wa, "init", "-q")
git_in(_wa, "config", "user.email", "proof@example.com")
git_in(_wa, "config", "user.name", "proof")
open(os.path.join(_wa, "base.txt"), "w", encoding="utf-8").write("base\n")
git_in(_wa, "add", "base.txt")
git_in(_wa, "commit", "-q", "-m", "base")
open(os.path.join(_wa, "runout", "report.md"), "w", encoding="utf-8").write("report\n")
_wa_record, _wa_brief, _wa_dir = plant_sidecar("sc_abs_out", {"check": [PY_OK],
                                                              "writeSet": [os.path.join(_wa, "runout").replace(os.sep, "/") + "/"]})
open(os.path.join(_wa_dir, "w1.out.json"), "w", encoding="utf-8").write('{"type":"result","result":"sidecar final"}\n')
with open(os.path.join(_wa_dir, "fanout-a.inventory.json"), "w", encoding="utf-8") as fh:
    json.dump({"schemaVersion": 1, "jobs": [{"label": "w1", "recordPath": _wa_record, "workdir": _wa}]}, fh)
_wa_run = cli("consume", _wa_dir, "--label", "w1", "--brief", _wa_brief, "--check-timeout", "20")
case("a file under an absolute writeSet folder inside the job's checkout is not flagged outside the writeSet",
     lambda: "runout/report.md" in _wa_run[1] and "outside-writeSet" not in _wa_run[1])

# The worktree's commits are dated after the run start, so no commit precedes it: the recorded start head is the base.
_hd_record, _hd_brief, _hd_dir = plant_sidecar("sc_start_head", {"check": [_wd_check], "writeSet": ["marker.txt"]})
open(os.path.join(_hd_dir, "w1.out.json"), "w", encoding="utf-8").write('{"type":"result","result":"sidecar final"}\n')
_hd = os.path.join(TMP, "sc_start_head_tree")
os.makedirs(_hd)
_later = dict(os.environ, GIT_AUTHOR_DATE="2099-01-01T00:00:00Z", GIT_COMMITTER_DATE="2099-01-01T00:00:00Z")
for _args in (("init", "-q"), ("config", "user.email", "proof@example.com"), ("config", "user.name", "proof")):
    subprocess.run(["git", "-C", _hd, *_args], check=True, capture_output=True)
open(os.path.join(_hd, "marker.txt"), "w", encoding="utf-8").write("base\n")
subprocess.run(["git", "-C", _hd, "add", "marker.txt"], check=True, capture_output=True)
subprocess.run(["git", "-C", _hd, "commit", "-q", "-m", "cut"], check=True, capture_output=True, env=_later)
_hd_start = subprocess.run(["git", "-C", _hd, "rev-parse", "HEAD"], check=True, capture_output=True,
                           text=True).stdout.strip()
open(os.path.join(_hd, "marker.txt"), "w", encoding="utf-8").write("job\n")
subprocess.run(["git", "-C", _hd, "commit", "-q", "-am", "the job's commit"], check=True, capture_output=True,
               env=_later)
with open(os.path.join(_hd_dir, "fanout-a.inventory.json"), "w", encoding="utf-8") as fh:
    json.dump({"schemaVersion": 1, "jobs": [{"label": "w1", "recordPath": _hd_record, "workdir": _hd,
                                             "startHead": _hd_start}]}, fh)
_hd_run = cli("consume", _hd_dir, "--label", "w1", "--brief", _hd_brief, "--check-timeout", "20")
case("a fan-out job's commits since its recorded start head list as changed, though dated after the run start",
     lambda: "CHANGED unchanged marker.txt" not in _hd_run[1] and "marker.txt" in _hd_run[1]
     and "+job" in _hd_run[1])

# ---- consume: the claims check on a sidecar fan-out out dir -------------------------------------
def plant_fanout_claims(name, claims_by_label):
    """A fan-out out dir with one terminal job per label; a label's value is its claims file body, or None for none."""
    folder = os.path.join(TMP, name)
    os.makedirs(folder)
    brief = os.path.join(folder, "brief.md")
    with open(brief, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("Brief prose.\n```task\n" + json.dumps({"check": ["claims"]}) + "\n```\n")
    stamp = time.time()
    os.utime(brief, (stamp - 120, stamp - 120))
    for label, body in claims_by_label.items():
        record = os.path.join(folder, label + ".record.json")
        with open(record, "w", encoding="utf-8") as fh:
            json.dump({"label": label, "requestedModel": "proof-model-a", "effort": "low"}, fh)
        for suffix, text in ((".exit", "0"), (".pid", "pid=1\n")):
            with open(record + suffix, "w", encoding="utf-8") as fh:
                fh.write(text)
        os.utime(record + ".pid", (stamp - 60, stamp - 60))
        with open(os.path.join(folder, label + ".out.json"), "w", encoding="utf-8") as fh:
            fh.write('{"type":"result","result":"final of %s"}\n' % label)
        if body is not None:
            with open(record + ".claims.json", "w", encoding="utf-8") as fh:
                json.dump(body, fh)
    return folder, brief


_claims_dir, _claims_brief = plant_fanout_claims("fan_claims", {
    "good": {"claims": [], "verification": {"status": "pass", "counts": {"VERIFIED": 1}}},
    "bad": {"claims": [], "verification": {"status": "fail", "counts": {"VERIFIED": 0, "UNVERIFIED": 2}}},
    "none": None})
_claims = {lab: cli("consume", _claims_dir, "--label", lab, "--brief", _claims_brief, "--check-timeout", "20")
           for lab in ("good", "bad", "none")}
case("a sidecar claims file with status pass reads PASS, exit 0",
     lambda: _claims["good"][0] == 0 and "CHECK 1 PASS" in _claims["good"][1])
case("a sidecar claims file with status fail reads FAIL, exit 1, with the counts",
     lambda: _claims["bad"][0] == 1 and "CHECK 1 FAIL" in _claims["bad"][1] and "UNVERIFIED 2" in _claims["bad"][1])
case("a sidecar job with no claims file reads UNCHECKED, never PASS",
     lambda: "CHECK 1 UNCHECKED" in _claims["none"][1] and "CHECK 1 PASS" not in _claims["none"][1]
     and _claims["none"][0] != 0)
case("the claims check on a sidecar source is no longer refused",
     lambda: all("Workflow run; a sidecar" not in r[1] + r[2] for r in _claims.values()))

# ---- consume: ordered steps (a failed step ends the run; later steps print NOT-RUN) ------------
STEP_MARK = os.path.join(TMP, "step3.marker")
_step3 = script("step3_mark.py", "open(%r, 'w').write('x')\n" % STEP_MARK)
_steps = consume(plant_consume("steps", "done\n", {"check": [PY_OK, "python3 " + _boom, "python3 " + _step3]})[0], "w1")
case("a failed step ends the run: PASS, FAIL, NOT-RUN in order, exit 1, the later step never runs",
     lambda: _steps[0] == 1 and "CHECK 1 PASS" in _steps[1] and "CHECK 2 FAIL" in _steps[1]
     and "CHECK 3 NOT-RUN" in _steps[1] and not os.path.exists(STEP_MARK))


# ---- consume: a dispatch_chains.js run dir, each lane's last job resolved by label -----------
def plant_chains(name, lanes, texts):
    """A dispatch_chains.js run dir in the replay fixture's layout: the journal holds `started` and `result`
    rows per job, and the run record's args hold `chains` (each lane's jobs in order, as {label, promptPath,
    model, effort, agentType}) and `spillDir`. `lanes` maps a lane name to [(label, task)]; `texts` maps a
    label to its journal result. Returns (run dir, spill dir)."""
    root = os.path.join(TMP, name)
    sid = os.path.join(root, "sid")
    run = os.path.join(sid, "subagents", "workflows", FIXTURE_RUN_ID)
    os.makedirs(run)
    spill = os.path.join(root, "spill")
    os.makedirs(spill)
    chains, progress, events = [], [], [{"type": "launched"}]
    for lane, jobs in lanes.items():
        rows = []
        for label, task in jobs:
            brief = os.path.join(root, label + ".brief.md")
            with open(brief, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("Brief prose.\n```task\n" + json.dumps(task) + "\n```\n")
            os.utime(brief, (START_MS / 1000 - 120, START_MS / 1000 - 120))
            rows.append({"label": label, "promptPath": brief, "model": "proof-model-a", "effort": "low",
                         "agentType": "lane-executor"})
            agent = "ag-" + label
            events += [started(label, agent), result(agent, texts[label])]
            progress.append({"type": "workflow_agent", "index": len(progress) + 1, "label": label,
                             "agentId": agent, "state": "done", "startedAt": START_MS, "queuedAt": START_MS - 1})
        chains.append({"name": lane, "jobs": rows})
    with open(os.path.join(run, "journal.jsonl"), "w", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev) + "\n")
    with open(os.path.join(FIXTURE_SESSION, "workflows", FIXTURE_RUN_ID + ".json"), encoding="utf-8") as fh:
        record = json.load(fh)
    record.update(status="completed", result=None, args={"chains": chains, "spillDir": spill}, workflowProgress=progress)
    os.makedirs(os.path.join(sid, "workflows"))
    with open(os.path.join(sid, "workflows", FIXTURE_RUN_ID + ".json"), "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    return run, spill


_chains_run, _chains_spill = plant_chains(
    "chains", {"gate": [("g1", {"check": [PY_OK]}), ("g2", {"check": [PY_OK]})], "bench": [("b1", {"check": [PY_OK]})]},
    {"g1": "g1 text\n", "g2": "g2 text\n", "b1": "b1 text\n"})
_c_g2 = consume(_chains_run, "g2")
_c_b1 = consume(_chains_run, "b1")
case("a chains run dir resolves each lane's last job by label: its brief's checks run, exit 0",
     lambda: _c_g2[0] == 0 and "CHECK 1 PASS" in _c_g2[1] and _c_b1[0] == 0 and "CHECK 1 PASS" in _c_b1[1])
case("a chains lane's last job writes its deliverable to the chains spill dir",
     lambda: read(os.path.join(_chains_spill, "g2.md")) == "g2 text\n")

_nat_dir = os.path.join(TMP, "native_out")
os.makedirs(_nat_dir)
with open(os.path.join(_nat_dir, "native.args.json"), "w", encoding="utf-8") as _fh:
    json.dump({"jobs": [{"label": "nat1", "model": "m", "effort": "low", "promptPath": "p.md"}],
               "spillDir": _nat_dir}, _fh)
_nat = cli("consume", _nat_dir, "--label", "nat1", "--check-timeout", "20")
_nat_other = cli("consume", _nat_dir, "--label", "other", "--check-timeout", "20")
case("a native label given the out dir is refused (exit 2), naming the Workflow run dir to give instead",
     lambda: _nat[0] == 2 and "native Workflow job" in _nat[2] and "subagents/workflows/" in _nat[2]
     and "record.json" not in _nat[2])
case("a label native.args.json does not list keeps the sidecar record refusal",
     lambda: _nat_other[0] == 2 and "native Workflow job" not in _nat_other[2])


def _inventory_with_vanished_entry():
    """`_inventory_job` over a listing whose second entry is gone by the time it is read, as when the launcher's stale
    sweep deletes a fan-out inventory between the glob and the stat."""
    import pathlib
    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import dispatch_result
    out = os.path.join(TMP, "vanishing_inventory")
    os.makedirs(out)
    with open(os.path.join(out, "fanout-kept.inventory.json"), "w", encoding="utf-8") as fh:
        json.dump({"jobs": [{"label": "j1", "workdir": "/w"}]}, fh)
    real_glob = pathlib.Path.glob

    def glob(self, pattern):
        return list(real_glob(self, pattern)) + [self / "fanout-gone.inventory.json"]
    pathlib.Path.glob = glob
    try:
        return dispatch_result._inventory_job(out, "j1") == {"label": "j1", "workdir": "/w"}
    finally:
        pathlib.Path.glob = real_glob


case("a fan-out inventory that vanishes between the listing and its stat is skipped, not a crash",
     _inventory_with_vanished_entry)


def main():
    failed = 0
    CASES.append(("the spawned CLI imports, runs and agrees with its in-process run on a usage error",
                  lambda: cli("no-such-command", spawned=True)[0] == cli("no-such-command")[0] != 0))
    for name, fn in CASES:
        try:
            ok, detail = bool(fn()), ""
        except Exception as exc:
            ok, detail = False, "  raised %s: %s" % (type(exc).__name__, exc)
        failed += not ok
        print("%s %s%s" % ("ok  " if ok else "FAIL", name, detail))
    print("\n%d/%d passed" % (len(CASES) - failed, len(CASES)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
