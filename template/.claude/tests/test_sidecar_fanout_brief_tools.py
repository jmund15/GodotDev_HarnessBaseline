#!/usr/bin/env python3
"""Proof: `tools/sidecar_fanout.py` sets a job's `-t` from its declared `tools` delta alone and reads no brief.

A read-only kind (scout, lens, reviewer, judge) holds Read, Glob, Grep and read-only git. A job whose brief runs
a command (`node design/live/build.mjs`, a render) declares `"tools": "+Bash"`; the fan-out neither adds that
need from the brief's wording nor refuses a job whose declaration and brief disagree (upstream retired the
brief scan; `commands/delegate.md` and `guards/tool_profiles.json` carry the declaration contract). The
captured failure that motivates the declaration: a `kind: judge` job whose brief built and rendered the app
launched with no shell and returned half its verdicts UNVERIFIED.

Fakes only, as in test_sidecar_fanout_launcher_refusal.py: nothing is spawned or billed.

Run: python3 .claude/tests/test_sidecar_fanout_brief_tools.py
"""
import importlib.util
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
import model_registry  # noqa: E402

spec = importlib.util.spec_from_file_location("sf_brief_tools", os.path.join(CLAUDE, "tools", "sidecar_fanout.py"))
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)
sf.duplicate_launches = lambda planned: ""
sf.admission_refusal = lambda jobs, data, read=None, now=None: None
sf.doctrine_refusal = lambda argv: None

TMP = tempfile.mkdtemp(prefix="sfanout_brief_tools_")
DATA = model_registry.load()


def brief(name, text):
    path = os.path.join(TMP, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


RENDERS = brief("renders.md", "# Judge\n\nBuild with `node design/live/build.mjs` and open the page with Playwright.\n")


def plan(label, prompt, kind="judge", **extra):
    job = dict({"label": label, "rows": {"sonnet": "high"}, "kind": kind, "tier": "architect",
                "promptFile": prompt, "plan": "anthropic"}, **extra)
    return sf.plan_job(sf.normalize_job(job, DATA), DATA, sf.Path(tempfile.mkdtemp(dir=TMP)), False)[1]


def delta(argv):
    return argv[argv.index("-t") + 1] if "-t" in argv else None


def judge_brief_that_runs_node_gets_no_delta_unless_declared():
    return delta(plan("judge-renders", RENDERS)) is None


def judge_declaring_bash_launches_with_it():
    return (delta(plan("judge-declares", RENDERS, tools={"add": ["Bash"]})) == "+Bash"
            and delta(plan("judge-declares-csv", RENDERS, tools="+Bash")) == "+Bash")


def author_holding_bash_gets_no_delta():
    return delta(plan("author-renders", RENDERS, kind="author")) is None


def declared_removal_of_bash_is_not_refused_over_the_brief():
    return delta(plan("author-no-shell", RENDERS, kind="author", tools={"remove": ["Bash"]})) == "-Bash"


def declared_delta_is_passed_whole():
    return delta(plan("judge-minus-grep", RENDERS, tools={"add": ["Bash"], "remove": ["Grep"]})) == "+Bash,-Grep"


CASES = [
    ("a judge whose brief runs `node` and declares no tools gets no -t: the fan-out reads no brief",
     judge_brief_that_runs_node_gets_no_delta_unless_declared),
    ("a judge that declares `+Bash` launches with -t +Bash", judge_declaring_bash_launches_with_it),
    ("an author, whose kind holds Bash, gets no -t", author_holding_bash_gets_no_delta),
    ("a job that removes Bash is planned as declared, whatever its brief runs",
     declared_removal_of_bash_is_not_refused_over_the_brief),
    ("a declared add and remove reach -t together", declared_delta_is_passed_whole),
]


def main():
    failed = 0
    for name, fn in CASES:
        try:
            ok = fn()
        except Exception as exc:  # noqa: BLE001 -- a crash is a failed case, never a pass
            ok = False
            name += f" (crashed: {type(exc).__name__}: {exc})"
        print(("PASS " if ok else "FAIL ") + name)
        failed += not ok
    print(f"{len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
