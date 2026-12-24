"""Re-runnable proof for tools/rule_retirement.py.

Builds a fixture `.claude`-shaped tree carrying planted retirement triggers of
its kind, runs the scanner as a subprocess, and asserts on its JSON:

  * an expired `review-by:` memory file is listed as fired;
  * a live one is not;
  * a trigger of another kind is reported malformed, never fired or live;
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
    """A miniature .claude tree of planted triggers: expired, live, malformed and documented-only."""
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
        "<!-- retire-when: claude >= 3.0.0 -->\n"  # another kind, in the comment form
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
        write(os.path.join(base, "CLAUDE.core.md"), "Rule.\n\n" + expired)
        write(os.path.join(base, "rules", "tool_rule.md"), "Rule.\n\n<!-- retire-when: tool:Nope absent -->\n")
        write(os.path.join(base, "auto-memory", "expired_hot.md"),
              "---\nname: hot\ndescription: d\nretire_when:\n  - review-by: 2020-01-01\n---\n\nBody.\n")
        write(os.path.join(base, "auto-memory", "MEMORY.md"), "# Index\n\n" + expired)
        write(os.path.join(base, "auto-memory", "archive", "expired_cold.md"),
              "---\nname: cold\ndescription: d\nretire_when:\n  - review-by: 2020-01-01\n---\n\nBody.\n")
        write(os.path.join(base, "commands", "expired_command.md"), "Do it.\n\n" + expired)
        rows = review_due(base, "2026-09-15")
        got = names(rows)
        check("CLAUDE*.md, rules/** and top-level memory expired rows only",
              got == ["CLAUDE.core.md", "expired_hot.md", "expired_rule.md", "nested_rule.md"], str(got))
        check("each row carries its path and review-by trigger",
              all(row.get("path") and str(row.get("trigger", "")).startswith("review-by") for row in rows), str(rows))
        check("nothing is due before the dates", review_due(base, "2019-01-01") == [])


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
            paths = [row["path"] for bucket in ("fired", "live", "malformed")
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

        check("a trigger of another kind is malformed, never fired or live",
              "planted.md" in names(data["malformed"]) and "planted.md" not in fired + live, str(data["malformed"]))

        print("case 3 — malformed frontmatter is reported, not skipped")
        malformed = names(data["malformed"])
        check("unclosed frontmatter reported", "malformed_unclosed.md" in malformed, str(malformed))
        check("unparseable trigger reported", "malformed_trigger.md" in malformed, str(malformed))
        check("empty retire_when reported", "empty_trigger.md" in malformed, str(malformed))
        documented = "documents_the_syntax.md"
        check("a documented example of the comment syntax is not a trigger",
              all(documented not in names(data[bucket])
                  for bucket in ("malformed", "fired", "live")),
              str({b: names(data[b]) for b in ("malformed", "fired", "live")}))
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
              "draft.md" not in fired + live + malformed)
        check("plans/ is outside the scan",
              "quoted_plan.md" not in fired + live + malformed, str(fired))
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

    print()
    if FAILURES:
        print("FAILED %d case(s): %s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("PASS — rule_retirement.py proof green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
