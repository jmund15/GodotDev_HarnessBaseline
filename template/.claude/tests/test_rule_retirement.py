"""Re-runnable proof for tools/rule_retirement.py.

Builds a fixture `.claude`-shaped tree carrying planted retirement triggers of
every kind, runs the scanner as a subprocess, and asserts on its JSON:

  * an expired `review-by:` memory file is listed as fired;
  * a live one is not;
  * a retired trigger kind (`claude >= X`, `tool:<name> absent`, `load_census budget`,
    `model-rule`) and a retired flag are refused with the stand-in named;
  * the registry's driver notes are listed with their `removeWhen`;
  * malformed frontmatter and unparseable triggers are reported, not skipped.

    python3 .claude/tests/test_rule_retirement.py
"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_call  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCANNER = os.path.join(ROOT, "tools", "rule_retirement.py")

FAILURES = []

RETIRED_KINDS = {
    "client": "claude >= 3.0.0",
    "tool": "tool:ghost_tool absent",
    "census": "load_census budget cs_rule_bundle_bytes under 1",
    "model": 'model-rule: {"role":"sonnet","model":"1","weakness":"w","removeWhen":"r"}',
}
RETIRED_FLAGS = ("--tools", "--client-version", "--census")


def check(label, condition, detail=""):
    if condition:
        print("  ok   " + label)
    else:
        print("  FAIL " + label + ((" — " + detail) if detail else ""))
        FAILURES.append(label)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def build_tree(base):
    """A miniature .claude tree with one planted rule per trigger kind, and one per retired kind."""
    mem = os.path.join(base, "auto-memory", "archive")

    write(os.path.join(mem, "expired_review.md"), (
        "---\n"
        "name: expired-review-rule\n"
        "description: planted rule whose review date has passed\n"
        "metadata:\n"
        "  type: feedback\n"
        "retire_when: \"review-by: 2020-01-01\"\n"
        "---\n\n"
        "Planted rule body.\n"
    ))

    write(os.path.join(mem, "live_review.md"), (
        "---\n"
        "name: live-review-rule\n"
        "description: planted rule whose review date is far out\n"
        "metadata:\n"
        "  type: feedback\n"
        "retire_when: \"review-by: 2999-01-01\"\n"
        "---\n\n"
        "Planted rule body.\n"
    ))

    for name, trigger in RETIRED_KINDS.items():
        write(os.path.join(mem, "retired_%s.md" % name), (
            "---\n"
            "name: retired-%s-rule\n"
            "description: planted rule carrying a trigger kind the scanner no longer evaluates\n"
            "retire_when: '%s'\n"
            "---\n\n"
            "Planted rule body.\n"
        ) % (name, trigger))

    write(os.path.join(mem, "multi_trigger.md"), (
        "---\n"
        "name: multi-trigger-rule\n"
        "description: planted rule with two triggers, one of them expired\n"
        "metadata:\n"
        "  type: feedback\n"
        "retire_when:\n"
        "  - \"review-by: 2999-01-01\"\n"
        "  - \"review-by: 2019-06-01\"\n"
        "---\n\n"
        "Planted rule body.\n"
    ))

    write(os.path.join(mem, "malformed_unclosed.md"), (
        "---\n"
        "name: unclosed-frontmatter-rule\n"
        "retire_when: \"review-by: 2020-01-01\"\n"
        "\n"
        "Body with no closing frontmatter fence.\n"
    ))

    write(os.path.join(mem, "malformed_trigger.md"), (
        "---\n"
        "name: unparseable-trigger-rule\n"
        "description: planted rule whose trigger matches no known kind\n"
        "retire_when: \"when it feels stale\"\n"
        "---\n\n"
        "Planted rule body.\n"
    ))

    write(os.path.join(mem, "empty_trigger.md"), (
        "---\n"
        "name: empty-trigger-rule\n"
        "description: planted rule that declares retire_when with no value\n"
        "retire_when:\n"
        "---\n\n"
        "Planted rule body.\n"
    ))

    write(os.path.join(mem, "no_trigger.md"), (
        "---\n"
        "name: untriggered-rule\n"
        "description: an ordinary memory file with no retirement trigger\n"
        "---\n\n"
        "Planted rule body.\n"
    ))

    # Rule placed in a command: the inline-comment form.
    write(os.path.join(base, "commands", "planted.md"), (
        "---\n"
        "description: planted fixture command\n"
        "---\n\n"
        "Do the thing the old way.\n"
        "<!-- retire-when: claude >= 3.0.0 -->\n"  # a retired kind in the comment form
    ))

    # A documented example of the comment syntax, in inline code or a fence, is prose, not a trigger.
    write(os.path.join(base, "commands", "documents_the_syntax.md"), (
        "---\n"
        "description: fixture command that documents the comment syntax\n"
        "---\n\n"
        "Record it as a `<!-- retire-when: ... -->` comment below the rule.\n\n"
        "```\n"
        "<!-- retire-when: <trigger> -->\n"
        "```\n"
    ))

    # Scratch is excluded from the scan: a trigger here must not be reported.
    write(os.path.join(base, "scratch", "draft.md"), (
        "<!-- retire-when: review-by: 2020-01-01 -->\n"
    ))
    # A plan is an execution contract, not a rule surface: a marker it quotes is data.
    write(os.path.join(base, "plans", "archive", "quoted_plan.md"), (
        "| P1 | `x.md:5` — “<!-- retire-when: review-by: 2020-01-01 -->” | R |\n"
    ))
    return base


def build_fired_only_tree(base):
    """A well-formed tree with one expired rule and no malformed rows."""
    write(os.path.join(base, "auto-memory", "expired_review.md"), (
        "---\n"
        "name: expired-review-rule\n"
        "description: planted rule whose review date has passed\n"
        "retire_when: \"review-by: 2020-01-01\"\n"
        "---\n\n"
        "Planted rule body.\n"
    ))


def run(base, *args):
    out_json = os.path.join(base, "out-%d.json" % run.counter)
    run.counter += 1
    argv = ["--root", base, "--json", out_json] + list(args)
    if run.spawned:
        proc = subprocess.run([sys.executable, SCANNER, *argv], capture_output=True, text=True)
    else:  # the tool's `main()` in this process
        code, out, err, _ = _hook_call.call(SCANNER, "", argv=argv, script=True)
        proc = subprocess.CompletedProcess([SCANNER, *argv], code, out, err)
    if proc.returncode not in (0, 1, 2):
        print(proc.stdout)
        print(proc.stderr)
        raise SystemExit("CRASH: rule_retirement.py exited %d" % proc.returncode)
    if not os.path.exists(out_json):
        print(proc.stdout)
        print(proc.stderr)
        raise SystemExit("CRASH: rule_retirement.py wrote no JSON (exit %d)" % proc.returncode)
    with open(out_json, encoding="utf-8") as handle:
        return proc, json.load(handle)


run.counter = 0
run.spawned = False


def names(rows):
    return sorted(os.path.basename(row["path"]) for row in rows)


def review_due_cases():
    """case 8 — review_due reads only the review scope: CLAUDE.md, rules/** and top-level memory."""
    import importlib.util
    print("case 8 — review_due returns expired review-by rows inside the review scope only")
    spec = importlib.util.spec_from_file_location("rule_retirement_review_probe", SCANNER)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    review_due = getattr(tool, "review_due", None)
    check("review_due exists", callable(review_due))
    if not callable(review_due):
        return
    with tempfile.TemporaryDirectory(prefix="reviewdue_") as base:
        expired = "<!-- retire-when: review-by: 2020-01-01 -->\n"
        write(os.path.join(base, "CLAUDE.md"), "# Guide\n\nBody.\n\n<!-- retire-when: review-by: 2999-01-01 -->\n")
        write(os.path.join(base, "rules", "expired_rule.md"),
              "---\npaths:\n  - \"**/*.cs\"\n---\n\nRule.\n\n" + expired)
        write(os.path.join(base, "rules", "sub", "nested_rule.md"), "Rule.\n\n" + expired)
        write(os.path.join(base, "rules", "tool_rule.md"), "Rule.\n\n<!-- retire-when: tool:Nope absent -->\n")
        write(os.path.join(base, "auto-memory", "expired_hot.md"),
              "---\nname: hot\ndescription: d\nretire_when:\n  - review-by: 2020-01-01\n---\n\nBody.\n")
        write(os.path.join(base, "auto-memory", "MEMORY.md"), "# Index\n\n" + expired)
        write(os.path.join(base, "auto-memory", "archive", "expired_cold.md"),
              "---\nname: cold\ndescription: d\nretire_when:\n  - review-by: 2020-01-01\n---\n\nBody.\n")
        write(os.path.join(base, "commands", "expired_command.md"), "Do it.\n\n" + expired)
        rows = review_due(base, "2026-09-15")
        got = names(rows)
        check("CLAUDE.md, rules/** and top-level memory expired rows only",
              got == ["expired_hot.md", "expired_rule.md", "nested_rule.md"], str(got))
        check("each row carries its path and review-by trigger",
              all(row.get("path") and str(row.get("trigger", "")).startswith("review-by") for row in rows), str(rows))
        check("nothing is due before the dates", review_due(base, "2019-01-01") == [])


def jsonl(path, rows):
    write(path, "".join(json.dumps(row) + "\n" for row in rows))


def marker(when, basis="thin", reverses="the planted observation"):
    return "<!-- basis: %s; reverses-if: %s; review-when: %s -->\n" % (basis, reverses, when)


def evidence_run(base, text, **sources):
    """Scan a one-file tree holding `text`, with each named source pointed at a planted path."""
    root = os.path.join(base, "tree-%d" % evidence_run.counter)
    evidence_run.counter += 1
    write(os.path.join(root, "rules", "planted.md"), "Rule.\n\n" + text)
    flags = []
    for flag, path in sources.items():
        flags += ["--" + flag.replace("_", "-"), path]
    return run(root, "--today", "2026-09-14", *flags)


evidence_run.counter = 0


def bucket_of(data, needle="planted.md"):
    return [name for name in ("fired", "live", "undecidable", "malformed")
            if any(needle in row["path"] for row in data[name])]


def counted_row(data):
    rows = [r for r in data["fired"] + data["live"] if "planted.md" in r["path"]]
    return rows[0] if rows else {}


def evidence_cases():
    print("case 9 — the evidence kind counts source rows since a date and fires at N")
    with tempfile.TemporaryDirectory(prefix="evidence_") as base:
        escapes = os.path.join(base, "escape.jsonl")
        planted = [{"id": "a%d" % i, "ts": "2026-06-0%dT00:00:00Z" % (i + 1), "paths": ["Jmodot", "x/y.cs"],
                    "shouldHaveCaught": "m1", "authorModel": "opus", "tier": "inline",
                    "domain": ["untagged"], "writer": "debugging"} for i in range(3)]
        planted.append({"id": "old", "ts": "2019-01-01T00:00:00Z", "paths": ["Jmodot"], "shouldHaveCaught": "m1",
                        "authorModel": "opus", "tier": "inline", "domain": ["untagged"], "writer": "debugging"})
        planted.append({"id": "other", "ts": "2026-06-09T00:00:00Z", "paths": ["z.cs"], "shouldHaveCaught": "m2",
                        "authorModel": "sonnet", "tier": "executor", "domain": ["net"], "writer": "self_evaluate"})
        jsonl(escapes, planted)
        _proc, data = evidence_run(base, marker("escape path:Jmodot since:2026-01-01 >= 3"), escape_log=escapes)
        check("count N fires", bucket_of(data) == ["fired"], str(bucket_of(data)))
        row = counted_row(data)
        check("the fired row carries its kind, count and matched ids",
              row.get("kind") == "evidence" and row.get("count") == 3
              and sorted(row.get("ids", [])) == ["a0", "a1", "a2"], str(row))
        _proc, data = evidence_run(base, marker("escape path:Jmodot since:2026-01-01 >= 4"), escape_log=escapes)
        check("count N-1 is live", bucket_of(data) == ["live"], str(bucket_of(data)))
        _proc, data = evidence_run(base, marker("escape path:Jmodot since:2026-06-02 >= 3"), escape_log=escapes)
        check("rows before since: do not count", bucket_of(data) == ["live"], str(bucket_of(data)))
        for when, expect in (("mandate:m1", 3), ("model:sonnet", 1), ("tier:executor", 1), ("domain:net", 1),
                             ("writer:self_evaluate", 1), ("path:x/*.cs", 3), ("mandate:m1 model:sonnet", 0),
                             ("tier:!inline", 1), ("tier:!executor mandate:m1", 3), ("domain:!untagged", 1)):
            _proc, data = evidence_run(base, marker("escape %s since:2026-01-01 >= 1" % when), escape_log=escapes)
            check("escape filter %s counts %d" % (when, expect),
                  counted_row(data).get("count") == expect, str(counted_row(data)))
        _proc, data = evidence_run(base, marker("escape since:2026-01-01 >= 1"),
                                   escape_log=os.path.join(base, "nope.jsonl"))
        row = counted_row(data)
        check("an absent source counts zero and is live, recording source absent",
              bucket_of(data) == ["live"] and row.get("count") == 0 and row.get("evidence_source") == "absent",
              str(data["live"]))
        check("the result reconciles each loaded source",
              data.get("evidence_sources", {}).get("escape", {}).get("status") == "absent",
              str(data.get("evidence_sources")))
        unreadable = os.path.join(base, "dir.jsonl")
        os.makedirs(unreadable)
        _proc, data = evidence_run(base, marker("escape since:2026-01-01 >= 1"), escape_log=unreadable)
        check("a source that exists and cannot be read is undecidable", bucket_of(data) == ["undecidable"],
              str(bucket_of(data)))

        partial = os.path.join(base, "partial.jsonl")
        jsonl(partial, [{"id": "p0", "ts": "2026-06-05T00:00:00Z", "paths": ["Jmodot/a.cs"], "shouldHaveCaught": "m1",
                         "authorModel": "opus", "tier": "inline", "domain": ["x"], "writer": "debugging"}])
        with open(partial, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("{not json\n")
        for flag, source in (("escape_log", "escape"), ("ledger", "ledger")):
            _proc, data = evidence_run(base, marker("%s since:2026-01-01 >= 1" % source), **{flag: partial})
            check("a %s source with a corrupt line is undecidable, not present" % source,
                  bucket_of(data) == ["undecidable"], str(bucket_of(data)))
        task_dir = os.path.join(base, "task_records")
        write(os.path.join(task_dir, "good.json"), json.dumps({"task_id": "t1", "opened": "2026-06-01"}))
        write(os.path.join(task_dir, "bad.json"), "{not json")
        _proc, data = evidence_run(base, marker("tasks since:2026-01-01 >= 1"), tasks_dir=task_dir)
        check("a task directory holding an unreadable record is undecidable, not present",
              bucket_of(data) == ["undecidable"], str(bucket_of(data)))

        ledger = os.path.join(base, "ledger.jsonl")
        jsonl(ledger, [
            {"id": "r1:s:m1", "ts": "2026-05-01T00:00:00Z", "stage": "candidate", "subject": "session:x",
             "mandate": "m1", "model": "opus", "seat": "s", "outcome": "findings"},
            {"id": "r1:s:m2", "ts": "2026-05-01T00:00:00Z", "stage": "candidate", "subject": "session:x",
             "mandate": "m2", "model": "opus", "seat": "s", "outcome": "findings"},
            {"id": "r2:s:m1", "ts": "2026-05-02T00:00:00Z", "stage": "pre-merge", "subject": "pr:3",
             "mandate": "m1", "model": "sonnet", "seat": "t", "outcome": "clean"}])
        _proc, data = evidence_run(base, marker("ledger since:2026-01-01 >= 2"), ledger=ledger)
        check("a ledger review counts once however many rows one record call wrote",
              bucket_of(data) == ["fired"] and counted_row(data).get("count") == 2, str(data))
        for when, expect in (("stage:pre-merge", 1), ("mandate:m1", 2), ("model:opus", 1), ("seat:t", 1),
                             ("outcome:clean", 1)):
            _proc, data = evidence_run(base, marker("ledger %s since:2026-01-01 >= 1" % when), ledger=ledger)
            check("ledger filter %s counts %d" % (when, expect),
                  counted_row(data).get("count") == expect, str(counted_row(data)))

        archive = os.path.join(base, "archive.jsonl")
        jsonl(archive, [
            {"run": "w1", "label": "review:a", "run_date": "2026-06-01T00:00:00Z", "author_model": "opus",
             "domain": ["net"], "mandates": {"m1": {"unique": 1}}, "seat_overlap": {"key": "sa"}},
            {"run": "w2", "label": "review:b", "run_date": "2026-06-02T00:00:00Z", "author_model": "sonnet",
             "domain": ["untagged"], "mandates": {"m2": {"unique": 0}}, "seat_overlap": {"key": "sb"}},
            {"run": "w3", "label": "review:a", "run_date": "2019-06-02T00:00:00Z", "author_model": "opus",
             "domain": ["net"], "mandates": {"m1": {"unique": 1}}, "seat_overlap": {"key": "sa"}}])
        for filt, expect in ((None, 2), ("mandate:m1", 1), ("seat:sb", 1), ("model:opus", 1), ("domain:net", 1)):
            when = "yield " + (filt + " " if filt else "") + "since:2026-01-01 >= 1"
            _proc, data = evidence_run(base, marker(when), yield_archive=archive)
            check("yield filter %s counts %d" % (filt, expect),
                  counted_row(data).get("count") == expect, str(counted_row(data)))

        tasks = os.path.join(base, "tasks")
        write(os.path.join(tasks, "a.json"), json.dumps({"task_id": "a", "opened": "2026-07-01T00:00:00Z",
              "rigor": "thorough", "mode": "unattended", "scope": {"owner": None, "files": ["core/engine.py"]}}))
        write(os.path.join(tasks, "b.json"), json.dumps({"task_id": "b", "opened": "2026-07-02T00:00:00Z",
              "rigor": "light", "scope": {"owner": None, "files": ["side/helper.py"]},
              "triage": {"fields": {"reach": "shared"}}}))
        write(os.path.join(tasks, "c.json"), json.dumps({"task_id": "c", "opened": "2019-07-02T00:00:00Z",
              "rigor": "thorough", "scope": {"owner": None, "files": ["core/old.py"]}}))
        write(os.path.join(tasks, "a.archive.jsonl"), "{}\n")
        for filt, expect in ((None, 2), ("rigor:thorough", 1), ("mode:unattended", 1), ("path:core/*", 1),
                             ("path:side/*", 1)):
            when = "tasks " + (filt + " " if filt else "") + "since:2026-01-01 >= 1"
            _proc, data = evidence_run(base, marker(when), tasks_dir=tasks)
            check("tasks filter %s counts %d" % (filt, expect),
                  counted_row(data).get("count") == expect, str(counted_row(data)))

    print("case 10 — each malformed evidence shape is reported, never parsed")
    with tempfile.TemporaryDirectory(prefix="evidence_bad_") as base:
        bad = {
            "no since": marker("escape path:x >= 1"),
            "bad basis": marker("escape since:2026-01-01 >= 1", basis="guess"),
            "unknown source": marker("nowhere since:2026-01-01 >= 1"),
            "unknown field": marker("escape colour:red since:2026-01-01 >= 1"),
            "field not valid for the source": marker("ledger writer:x since:2026-01-01 >= 1"),
            "empty negation escape": marker("escape tier:! since:2026-01-01 >= 1"),
            "empty negation path": marker("escape path:! since:2026-01-01 >= 1"),
            "empty negation ledger": marker("ledger stage:! since:2026-01-01 >= 1"),
            "empty negation yield": marker("yield domain:! since:2026-01-01 >= 1"),
            "empty negation tasks": marker("tasks rigor:! since:2026-01-01 >= 1"),
            "a retired tasks sizing field": marker("tasks reach:shared since:2026-01-01 >= 1"),
            "N of 0": marker("escape since:2026-01-01 >= 0"),
            "N not a number": marker("escape since:2026-01-01 >= many"),
            "since not a real date": marker("escape since:2026-13-45 >= 1"),
            "missing reverses-if": "<!-- basis: thin; review-when: escape since:2026-01-01 >= 1 -->\n",
            "review-when inside reverses-if prose": marker(
                "escape since:2026-01-01 >= 1", reverses="x; review-when: escape since:2020-01-01 >= 1"),
            "comment terminator inside reverses-if prose": marker(
                "escape since:2026-01-01 >= 1", reverses="x --> y"),
        }
        for label, text in bad.items():
            _proc, data = evidence_run(base, text, escape_log=os.path.join(base, "none.jsonl"))
            got = bucket_of(data)
            check("malformed: " + label, got == ["malformed"], str(got))
        fenced = "```\n" + marker("escape path:x >= 1") + "```\nSee `" + marker("nowhere >= 1").strip() + "`.\n"
        _proc, data = evidence_run(base, fenced)
        check("a marker in a fenced block or inline code is not read", bucket_of(data) == [], str(bucket_of(data)))

    print("case 11 — evidence_due reads tracked markers in any .md file and skips SKIP_DIRS")
    import importlib.util
    spec = importlib.util.spec_from_file_location("rule_retirement_evidence_probe", SCANNER)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    due = getattr(tool, "evidence_due", None)
    check("evidence_due exists", callable(due))
    if not callable(due):
        return
    with tempfile.TemporaryDirectory(prefix="evidence_due_") as base:
        claude = os.path.join(base, ".claude")
        escapes = os.path.join(base, "escape.jsonl")
        jsonl(escapes, [{"id": "e1", "ts": "2026-06-01T00:00:00Z", "paths": ["Jmodot"], "shouldHaveCaught": "m1"}])
        write(os.path.join(claude, "commands", "fires.md"), "Step.\n\n" + marker("escape since:2026-01-01 >= 1"))
        write(os.path.join(claude, "commands", "live.md"), "Step.\n\n" + marker("escape since:2026-01-01 >= 2"))
        write(os.path.join(claude, "commands", "bad.md"), "Step.\n\n" + marker("escape >= 1"))
        write(os.path.join(claude, "commands", "fenced.md"), "```\n" + marker("escape since:2026-01-01 >= 1") + "```\n")
        write(os.path.join(claude, "scratch", "skipped.md"), marker("escape since:2026-01-01 >= 1"))
        write(os.path.join(claude, "commands", "plain.md"), "No marker.\n")
        subprocess.run(["git", "init", "-q", base], check=True)
        subprocess.run(["git", "-C", base, "add", "-A", "-f"], check=True)
        write(os.path.join(claude, "commands", "untracked.md"), marker("escape since:2026-01-01 >= 1"))
        saved = os.environ.get("HARNESS_ESCAPE_LOG")
        os.environ["HARNESS_ESCAPE_LOG"] = escapes
        try:
            rows = due(claude)
        finally:
            if saved is None:
                del os.environ["HARNESS_ESCAPE_LOG"]
            else:
                os.environ["HARNESS_ESCAPE_LOG"] = saved
        got = sorted((os.path.basename(r["path"]), r["bucket"]) for r in rows)
        check("fired and malformed tracked markers only",
              got == [("bad.md", "malformed"), ("fires.md", "fired")], str(got))


def retired_cases(base):
    print("case 2 — a retired trigger kind or flag is refused and names its stand-in")
    _, data = run(base, "--today", "2026-09-14")
    for name in RETIRED_KINDS:
        rows = [r for r in data["malformed"] if os.path.basename(r["path"]) == "retired_%s.md" % name]
        check("retired kind %s is malformed, never fired, live or undecidable" % name,
              len(rows) == 1 and "retired_%s.md" % name not in names(
                  data["fired"] + data["live"] + data["undecidable"]), str(rows))
        check("the %s row names the stand-in kinds" % name,
              bool(rows) and "review-by" in rows[0]["problem"] and "basis" in rows[0]["problem"],
              str(rows))
    for index, flag in enumerate(RETIRED_FLAGS):
        command = [sys.executable, SCANNER, "--root", base, flag, "x"]
        if index == 0:  # the first runs as its own interpreter: the spawned case; the rest decide in process
            proc = subprocess.run(command, capture_output=True, text=True)
        else:
            code, out, err, _ = _hook_call.call(SCANNER, "", argv=command[2:], script=True)
            proc = subprocess.CompletedProcess(command, code, out, err)
        check("retired flag %s exits 2 and names its stand-in" % flag,
              proc.returncode == 2 and flag in proc.stdout and "review-by" in proc.stdout,
              "exit %d %s %s" % (proc.returncode, proc.stdout, proc.stderr))


def driver_note_cases():
    print("case 13 — driver notes are listed from the registry")
    run.spawned = True  # the cases rewrite one registry file between runs; each run reads it in a fresh interpreter
    import copy
    with open(os.path.join(ROOT, "reference", "external_models.json"), encoding="utf-8") as handle:
        registry = json.load(handle)
    driver = next(row for row in registry["models"] if row.get("driverNotes"))
    with tempfile.TemporaryDirectory(prefix="driver_notes_") as base:
        root = os.path.join(base, ".claude")
        registry_path = os.path.join(root, "reference", "external_models.json")
        write(os.path.join(root, "rules", "planted.md"), "Rule.\n")
        write(registry_path, json.dumps(registry))
        proc, data = run(root)
        listing = data.get("driver_notes", {})
        rows = [r for r in listing.get("notes", []) if r["model"] == driver["id"]]
        check("each driver note is listed under its model with its removeWhen",
              len(rows) == len(driver["driverNotes"]) and all(r.get("removeWhen") and r.get("text") for r in rows), str(listing)[:400])
        check("listing a note changes no verdict", proc.returncode == 0 and listing.get("status") == "present",
              "exit %d" % proc.returncode)
        escapes = os.path.join(base, "escape.jsonl")
        jsonl(escapes, [{"id": "e1", "ts": "2026-06-01T00:00:00Z", "authorModel": driver["id"]},
                        {"id": "e2", "ts": "2026-07-01T00:00:00Z", "authorModel": driver["id"]},
                        {"id": "e3", "ts": "2026-08-01T00:00:00Z", "authorModel": "unknown"}])
        _, data = run(root, "--escape-log", escapes)
        rows = [r for r in data["driver_notes"]["notes"] if r["model"] == driver["id"]]
        check("each driver note carries its model's escape-row count and newest row",
              bool(rows) and all(r.get("escapes") == {"status": "present", "rows": 2, "newest": "e2 2026-07-01T00:00:00Z"}
                                 for r in rows), str(rows)[:400])
        _, data = run(root, "--escape-log", os.path.join(base, "nope.jsonl"))
        rows = [r for r in data["driver_notes"]["notes"] if r["model"] == driver["id"]]
        check("with no escape log the count is absent, never zero",
              bool(rows) and all(r.get("escapes", {}).get("status") == "absent" and "rows" not in r["escapes"]
                                 for r in rows), str(rows)[:400])
        planted = copy.deepcopy(registry)
        for row in planted["models"]:
            row.pop("driverNotes", None)
        planted_driver = next(row for row in planted["models"] if row["id"] == driver["id"])
        planted_driver["driverNotes"] = [
            {"text": "go", "evidenceRef": "e", "weakness": "w", "removeWhen": "a planted observation"}]
        write(registry_path, json.dumps(planted))
        _, data = run(root)
        got = [(r["model"], r["removeWhen"]) for r in data["driver_notes"]["notes"]]
        check("the listing reads the registry it is given", got == [(driver["id"], "a planted observation")],
              str(data["driver_notes"]))
        marks = [r for r in data["driver_notes"].get("probation", []) if r["model"] == driver["id"]]
        check("a model with no probation mark lists none", marks == [], str(marks))
        planted_driver["probation"] = [{"tier": "architect", "text": "planted", "evidenceRef": "e"}]
        write(registry_path, json.dumps(planted))
        _, data = run(root)
        marks = [r for r in data["driver_notes"].get("probation", []) if r["model"] == driver["id"]]
        check("an owner probation mark is listed with its tier and basis",
              len(marks) == 1 and marks[0]["tier"] == "architect" and marks[0].get("basis"), str(marks))
        os.remove(registry_path)
        proc, data = run(root)
        check("an absent registry is undecidable, never an empty listing",
              data["driver_notes"]["status"] == "undecidable" and data["driver_notes"]["notes"] == []
              and proc.returncode == 0, str(data["driver_notes"]))
        write(registry_path, "{broken")
        _, data = run(root)
        check("a corrupt registry is undecidable", data["driver_notes"]["status"] == "undecidable",
              str(data["driver_notes"]))


def main():
    if not os.path.exists(SCANNER):
        raise SystemExit("RED: %s does not exist" % SCANNER)

    with tempfile.TemporaryDirectory() as base:
        build_tree(base)

        with tempfile.TemporaryDirectory(prefix="rulefiredonly_") as fired_base:
            build_fired_only_tree(fired_base)
            fired_proc, fired_only = run(
                fired_base, "--today", "2026-09-14")
            check("exit code 1 when only a well-formed rule fired",
                  fired_proc.returncode == 1
                  and len(fired_only["fired"]) == 1
                  and not fired_only["malformed"],
                  "exit %d" % fired_proc.returncode)

        print("case 0 — a generated .cache mirror is not a live rule owner")
        with tempfile.TemporaryDirectory(prefix="rulecache_") as cache_base:
            planted = "Rule.\n\n<!-- retire-when: review-by: 2020-01-01 -->\n"
            write(os.path.join(cache_base, ".cache", "mirror", "rule.md"), planted)
            write(os.path.join(cache_base, "rules", "rule.md"), planted)
            _proc, cache_data = run(cache_base, "--today", "2026-09-14")
            paths = [row["path"] for bucket in ("fired", "live", "undecidable", "malformed")
                     for row in cache_data[bucket]]
            check("positive control: rules/rule.md outside .cache is scanned",
                  any(p.endswith("rules/rule.md") for p in paths), str(paths))
            check("the .cache mirror yields no row", not any(".cache" in p for p in paths), str(paths))

        print("case 1 — expired review-by fires, live one does not")
        proc, data = run(base, "--today", "2026-09-14")
        fired = names(data["fired"])
        live = names(data["live"])
        check("expired_review.md is fired", "expired_review.md" in fired, str(fired))
        check("live_review.md is not fired", "live_review.md" not in fired, str(fired))
        check("live_review.md is reported live", "live_review.md" in live, str(live))
        check("no_trigger.md is neither fired nor live",
              "no_trigger.md" not in fired and "no_trigger.md" not in live)
        check("exit code 2 when fired and malformed rows exist", proc.returncode == 2,
              "exit %d" % proc.returncode)

        retired_cases(base)

        print("case 3 — malformed frontmatter is reported, not skipped")
        malformed = names(data["malformed"])
        check("unclosed frontmatter reported", "malformed_unclosed.md" in malformed, str(malformed))
        check("unparseable trigger reported", "malformed_trigger.md" in malformed, str(malformed))
        check("empty retire_when reported", "empty_trigger.md" in malformed, str(malformed))
        documented = "documents_the_syntax.md"
        check("a documented example of the comment syntax is not a trigger",
              all(documented not in names(data[bucket])
                  for bucket in ("malformed", "fired", "live", "undecidable")),
              str({b: names(data[b]) for b in ("malformed", "fired", "live", "undecidable")}))
        check("every malformed row names the problem",
              all(row.get("problem") for row in data["malformed"]))
        check("exit code 2 when malformed rows exist", proc.returncode == 2,
              "exit %d" % proc.returncode)

        bad_date_proc, bad_date = run(base, "--today", "2026-99-99")
        check("invalid --today exits 2 and is reported as malformed",
              bad_date_proc.returncode == 2
              and any(row.get("source") == "input" and "today" in row.get("problem", "")
                      for row in bad_date["malformed"]),
              str(bad_date))
        print("case 6 — multi-trigger and scan scope")
        check("a file fires when any one of its triggers fires",
              "multi_trigger.md" in fired, str(fired))
        check("scratch/ is outside the scan",
              "draft.md" not in fired + live + malformed + names(data["undecidable"]))
        check("plans/ is outside the scan",
              "quoted_plan.md" not in fired + live + malformed + names(data["undecidable"]), str(fired))
        check("every fired row carries its trigger text and reason",
              all(row.get("trigger") and row.get("reason") for row in data["fired"]))

        print("case 7 — clean tree exits 0")
        clean = os.path.join(base, "clean")
        write(os.path.join(clean, "auto-memory", "archive", "ok.md"), (
            "---\nname: ok\ndescription: no trigger\n---\n\nBody.\n"
        ))
        proc_clean, clean_data = run(clean, "--today", "2026-09-14")
        check("clean tree exits 0", proc_clean.returncode == 0, "exit %d" % proc_clean.returncode)
        check("clean tree reports no fired rows", clean_data["fired"] == [])
        check("clean tree still reports the scanned count",
              isinstance(clean_data.get("scanned"), int))

    review_due_cases()
    evidence_cases()
    driver_note_cases()

    print()
    if FAILURES:
        print("FAILED %d case(s): %s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("PASS — rule_retirement.py proof green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
