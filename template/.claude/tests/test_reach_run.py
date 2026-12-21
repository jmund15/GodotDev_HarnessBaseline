"""Re-runnable proof for tools/reach_run.py: a slice runs only the checks its changed paths reach.

    python3 .claude/tests/test_reach_run.py

The tool is copied into a planted `.claude` tree beside a planted `gate_cadence` table, so the proof
reads no real project config. Commands record their argv into a log, so "ran once with these paths"
is observed, not inferred.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _module_closure import copy_closure  # noqa: E402
TMP = tempfile.mkdtemp(prefix="reach_run_")
failures = []

RECORDER = ("import json, sys\n"
            "with open('reach.log', 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "sys.exit(1 if sys.argv[1:2] == ['bad'] else 0)\n")
TABLE = {
    "reach": [
        {"name": "app", "paths": ["src/**", "shared/**"], "cmd": "python3 rec.py app {paths}"},
        {"name": "types", "paths": ["e2e/**", "src/**"], "cmd": "python3 rec.py types"},
        {"name": "bad", "paths": ["bad/**"], "cmd": "python3 rec.py bad {paths}"},
    ],
    "reach_exempt": ["docs/**", "*.md", "rec.py", ".claude/**"],
    "reach_fallback": "python3 rec.py fallback",
}


READER_TABLE = {
    "reach": [
        {"name": "app", "paths": ["src/**"], "cmd": "python3 rec.py app {paths}",
         "readers": ["probe/**/*.test.ts"]},
        {"name": "plain", "paths": ["src/**"], "cmd": "python3 rec.py plain {paths}"},
    ],
    "reach_exempt": TABLE["reach_exempt"],
    "reach_fallback": "python3 rec.py fallback",
}


DIR_TABLE = {
    "reach": [
        {"name": "app", "paths": ["src/**", "site/**"], "cmd": "python3 rec.py app {paths}",
         "readers": ["probe/**/*.test.ts", "site/**/*.test.mjs"]},
        {"name": "plain", "paths": ["src/**", "site/**"], "cmd": "python3 rec.py plain {paths}"},
    ],
    "reach_exempt": TABLE["reach_exempt"],
    "reach_fallback": "python3 rec.py fallback",
}


WIDE_TABLE = {
    "reach": TABLE["reach"] + [{"name": "second project", "paths": ["review/**"], "cmd": "python3 rec.py wide {paths}"}],
    "reach_exempt": TABLE["reach_exempt"],
    "reach_fallback": "python3 rec.py wide fallback",
    "wide": [{"runner": "python3\\s+rec\\.py\\s+wide\\b", "exempt": [], "narrow": None}],
}


def printed(lines, verb, *tokens):
    """Whether a line states the decision (`adds` or `skips`) and names every token: the reader, the word, the folder."""
    return any((" %s " % verb) in line and all(token in line for token in tokens) for line in lines)


def check(name, ok, detail=""):
    if not ok:
        failures.append("%s %s" % (name, detail))


def plant(name, table):
    root = os.path.join(TMP, name)
    os.makedirs(os.path.join(root, ".claude", "skills", "project_subsystems"))
    copy_closure(os.path.join(root, ".claude"), "tools/reach_run.py")
    if table is not None:
        with open(os.path.join(root, ".claude", "skills", "project_subsystems", "adaptation.json"),
                  "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"gate_cadence": table}, fh)
    with open(os.path.join(root, "rec.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(RECORDER)
    return root


def run(root, *args, env=None):
    base = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}  # a delegate's caller env must not leak in
    done = subprocess.run([sys.executable, os.path.join(root, ".claude", "tools", "reach_run.py")] + list(args),
                          cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**base, **(env or {})})
    log = os.path.join(root, "reach.log")
    calls = []
    if os.path.exists(log):
        with open(log, encoding="utf-8") as fh:
            calls = [json.loads(line) for line in fh if line.strip()]
        os.remove(log)
    return done.returncode, done.stdout + done.stderr, calls


def case_matched_entries():
    root = plant("matched", TABLE)
    code, out, calls = run(root, "--paths", "src/a.ts", "shared/b.ts", "src/dir/c with space.ts")
    check("a matching run passes", code == 0, out)
    check("each entry runs once", sorted(c[0] for c in calls) == ["app", "types"], str(calls))
    app = next((c for c in calls if c[0] == "app"), [])
    check("the entry gets every matched path, quoted whole",
          app[1:] == ["src/a.ts", "shared/b.ts", "src/dir/c with space.ts"], str(app))
    check("an entry without {paths} runs as written", ["types"] in calls, str(calls))
    check("a line per command", "reach: app 3 path(s) -> exit 0 in " in out and "reach: types " in out, out)
    check("the verdict line", out.strip().splitlines()[-1] == "reach: pass", out)


def case_long_path_list_splits():
    root = plant("long", TABLE)
    paths = ["src/feature_%03d/some_rather_long_component_name_%03d.tsx" % (i, i) for i in range(400)]
    code, out, calls = run(root, "--paths", *paths)
    app = [c for c in calls if c[0] == "app"]
    check("a path list past one command line passes", code == 0, out[-400:])
    check("it runs as several commands", len(app) > 1, str(len(app)))
    check("every path runs exactly once", sorted(p for c in app for p in c[1:]) == sorted(paths), str(len(app)))
    lengths = [len("python3 rec.py app ") + sum(len(p) + 3 for p in c[1:]) for c in app]
    # subprocess's shell=True runs `cmd.exe /c <command>`: a .cmd shim (npx) fails above ~8000 characters, not 8191 (measured: 7990 ran, 8090 failed).
    check("each command fits what cmd.exe runs through a .cmd shim", max(lengths or [0]) <= 7600, str(lengths))


def case_fallback_and_exempt():
    root = plant("fallback", TABLE)
    code, out, calls = run(root, "--paths", "package.json", "src/a.ts")
    check("an unmatched path runs the fallback", ["fallback"] in calls, str(calls))
    check("the fallback run names the path that sent it there", "package.json" in out and "fallback" in out, out)
    check("the matched entry still runs", any(c[0] == "app" for c in calls), str(calls))
    code, out, calls = run(root, "--paths", "docs/x.png", "README.md")
    check("exempt paths run nothing", calls == [] and code == 0, "%s %s" % (calls, out))
    check("exempt paths still end in a verdict", out.strip().splitlines()[-1] == "reach: pass", out)
    code, out, calls = run(root, "--paths", "docs/x.png", "vite.config.ts")
    check("one unmatched path among exempt ones runs the fallback", calls == [["fallback"]], str(calls))
    code, out, calls = run(root, "--paths")
    check("no paths run nothing", calls == [] and code == 0, "%s %s" % (calls, out))


def case_wide_entries_in_a_dispatched_job():
    root = plant("wide", WIDE_TABLE)
    paths = ("--paths", "src/a.ts", "review/x.mjs")
    job = {"CLAUDE_CODE_SIDECAR": "1", "CLAUDE_CODE_SIDECAR_KIND": "author"}
    code, out, calls = run(root, *paths, env=job)
    check("a non-gate sidecar skips the wide entry", not any(c[0] == "wide" for c in calls), str(calls))
    check("its narrow entries still run", any(c[0] == "app" for c in calls), str(calls))
    check("the skip names the entry as owed to the gate", "owed to the gate" in out and "second project" in out, out)
    check("an owed entry is not a failure", code == 0, out)
    check("the verdict names what is owed", out.strip().splitlines()[-1] == "reach: pass (owed to the gate: second project)", out)
    code, out, calls = run(root, "--paths", "package.json", env=job)
    check("the wide fallback is owed too, never run in a job", calls == [] and "fallback" in out and "owed to the gate" in out, "%s %s" % (calls, out))
    code, out, calls = run(root, *paths, env={**job, "CLAUDE_CODE_SIDECAR_KIND": "gate"})
    check("a gate sidecar runs the wide entry", any(c[0] == "wide" for c in calls) and "owed" not in out, "%s %s" % (calls, out))
    code, out, calls = run(root, *paths)
    check("the session (no sidecar marker) runs the wide entry", any(c[0] == "wide" for c in calls) and "owed" not in out, "%s %s" % (calls, out))
    code, out, calls = run(root, "--dry-run", *paths, env=job)
    check("a dry run in a job names the owed entry and runs nothing", calls == [] and "owed to the gate" in out, "%s %s" % (calls, out))


def case_wide_verdict_reads_every_chunk():
    table = dict(WIDE_TABLE, wide=[{"runner": "python3\\s+rec\\.py\\s+wide\\b", "exempt": ["keep_"], "narrow": None}])
    root = plant("widechunks", table)
    job = {"CLAUDE_CODE_SIDECAR": "1", "CLAUDE_CODE_SIDECAR_KIND": "author"}
    narrow = ["review/keep_%03d_some_rather_long_component_name_%03d.mjs" % (i, i) for i in range(10)]
    wide = ["review/other_%03d_some_rather_long_component_name_%03d.mjs" % (i, i) for i in range(400)]
    code, out, calls = run(root, "--paths", *(narrow + wide), env=job)
    check("a later chunk of a split path list that is wide is owed, whatever the first chunk is",
          not any(c[0] == "wide" for c in calls) and "owed to the gate" in out, "%s %s" % (calls, out[-300:]))
    code, out, calls = run(root, "--paths", *narrow, env=job)
    check("a path list whose every chunk is narrow runs", any(c[0] == "wide" for c in calls) and "owed" not in out, "%s %s" % (calls, out[-300:]))


def case_failure():
    root = plant("failing", TABLE)
    code, out, calls = run(root, "--paths", "bad/x.ts", "src/a.ts")
    check("a failing command fails the run", code == 1, out)
    check("the verdict names the failed entry", "reach: fail (bad)" in out, out)
    check("the other entries still ran", any(c[0] == "app" for c in calls), str(calls))
    check("the failing line shows its exit", "reach: bad 1 path(s) -> exit 1" in out, out)


def case_dry_run():
    root = plant("dry", TABLE)
    code, out, calls = run(root, "--dry-run", "--paths", "src/a.ts", "package.json")
    check("a dry run runs nothing", calls == [] and code == 0, "%s %s" % (calls, out))
    check("the plan names each entry, its paths and the fallback",
          "app" in out and "src/a.ts" in out and "fallback" in out and "package.json" in out, out)


def case_no_config():
    for label, table in (("an absent table", None), ("a table with no reach key", {"slice": []})):
        root = plant("noconfig-" + label.split()[1], table)
        code, out, calls = run(root, "--paths", "src/a.ts")
        check(label + " exits 2", code == 2, out)
        check(label + " says so", "reach: not configured" in out, out)
        check(label + " runs nothing", calls == [], str(calls))
    for key, label, table, needle in (
            ("globless", "a reach row with no globs", {"reach": [{"name": "app", "paths": [], "cmd": "python3 rec.py app"}]},
             "reach[0].paths"),
            ("badwide", "a malformed wide row", dict(TABLE, wide=[{"runner": "[", "exempt": [], "narrow": None}]),
             "wide[0].runner")):
        code, out, calls = run(plant("noconfig-" + key, table), "--paths", "src/a.ts")
        check(label + " is refused naming it", code == 2 and "reach: not configured" in out and needle in out, out)
        check(label + " runs nothing", calls == [], str(calls))


def case_refusal():
    root = plant("refusal", TABLE)
    code, out, calls = run(root, "--nonsense")
    check("an unknown flag exits 2", code == 2, out)
    check("the refusal prints accepts: and example:", "accepts:" in out and "example:" in out, out)


def git(root, *args):
    subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def put(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def case_git_collection():
    root = plant("repo", TABLE)
    git(root, "init", "-q", "-b", "main")
    put(root, "src/old.ts", "1")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    git(root, "checkout", "-qb", "work")
    put(root, "src/committed.ts", "1")
    git(root, "add", "src/committed.ts")
    git(root, "commit", "-qm", "work")
    put(root, "src/old.ts", "2")
    put(root, "shared/new.ts", "1")
    code, out, calls = run(root)
    app = next((c for c in calls if c[0] == "app"), [])
    check("collection takes committed, modified and untracked paths",
          sorted(app[1:]) == ["shared/new.ts", "src/committed.ts", "src/old.ts"], "%s %s" % (app, out))
    code, out, calls = run(root, "--base", "work")
    app = next((c for c in calls if c[0] == "app"), [])
    check("--base moves the comparison point",
          sorted(app[1:]) == ["shared/new.ts", "src/old.ts"], "%s %s" % (app, out))
    os.remove(os.path.join(root, "src", "committed.ts"))
    os.remove(os.path.join(root, "src", "old.ts"))
    os.remove(os.path.join(root, "shared", "new.ts"))
    code, out, calls = run(root)
    check("an entry whose paths were all deleted is skipped, not run path-less",
          not any(c[0] == "app" for c in calls) and "skipped (all deleted)" in out, "%s %s" % (calls, out))


def case_readers():
    root = plant("readers", READER_TABLE)
    git(root, "init", "-q", "-b", "main")
    target = "src/features/panels/Panel.module.css"
    put(root, "probe/same.test.ts",
        'readFileSync(new URL("../%s", import.meta.url), "utf8");\n' % target)
    put(root, "probe/root.test.ts", 'readFileSync("%s", "utf8");\n' % target)
    put(root, "probe/other.test.ts",
        'readFileSync(new URL("../src/ui/Panel.module.css", import.meta.url), "utf8");\n')
    put(root, "probe/bare.test.ts", 'readFileSync("Panel.module.css", "utf8");\n')
    put(root, "src/direct.test.ts",
        'readFileSync(new URL("./features/panels/Panel.module.css", import.meta.url), "utf8");\n')
    git(root, "add", "-A")
    git(root, "commit", "-qm", "readers")
    code, out, calls = run(root, "--paths", target)
    app = next((c for c in calls if c[0] == "app"), [])
    plain = next((c for c in calls if c[0] == "plain"), [])
    check("a reader naming the changed file is added", app[1:] == [target, "probe/root.test.ts", "probe/same.test.ts"],
          "%s %s" % (app, out))
    check("an entry without readers gets only the changed paths", plain[1:] == [target], "%s %s" % (plain, out))
    check("a reader naming a same-named file elsewhere is not added",
          "probe/other.test.ts" not in app[1:], str(app))
    check("a bare base name in a reader names no changed file", "probe/bare.test.ts" not in app[1:], str(app))
    check("a file outside the readers globs is not added", "src/direct.test.ts" not in app[1:], str(app))
    check("the run still passes", code == 0, out)


def case_directory_and_glob_readers():
    root = plant("dirreaders", DIR_TABLE)
    git(root, "init", "-q", "-b", "main")
    css = "src/features/panels/Panel.module.css"
    state = "site/live/pages/home-state.mjs"
    put(root, css, ".a { top: 0; }\n")
    put(root, state, "export default [];\n")
    put(root, "probe/tree.test.ts", 'const files = sourceFiles("src");\n')
    put(root, "probe/glob.test.ts", 'const sheets = glob("src/**/*.css");\n')
    put(root, "probe/tpl.test.ts", 'const text = readFileSync(`../src/features/panels/${name}.css`, "utf8");\n')
    put(root, "site/live/pages.test.mjs", 'const dir = path.join(here, "pages");\n')
    put(root, "site/live/heavy.test.mjs", 'const found = scripts("site/");\n')
    put(root, "probe/words.test.ts", 'const tags = ["code", "tags"];\n')
    put(root, "probe/commented.test.ts", '// readFileSync("src/features/panels/Panel.module.css")\nconst a = 1;\n')
    put(root, "probe/lib.test.ts", 'const found = collectAll("src");\n')
    put(root, "site/live/pick.test.mjs", 'const dir = findAll(here, "pages");\n')
    put(root, "site/live/pages/sibling.test.mjs", 'const all = gather("*.mjs");\n')
    put(root, "probe/stars.test.ts", 'const all = gather("*.mjs");\n')
    put(root, "probe/labels.test.ts", 'const tags = ["code", "site"];\n')
    put(root, "probe/otherdir.test.ts", 'const dir = path.join(here, "pages");\n')
    put(root, "probe/root.test.ts", 'const repoRoot = path.resolve(here, "../..");\n')
    git(root, "add", "-A")
    git(root, "commit", "-qm", "readers")
    code, out, calls = run(root, "--paths", css, state)
    app = next((c for c in calls if c[0] == "app"), [])
    check("the changed paths are in the plan", css in app and state in app, "%s %s" % (app, out))
    for reader in ("probe/glob.test.ts", "probe/tpl.test.ts",
                   "site/live/pages.test.mjs", "site/live/heavy.test.mjs",
                   "site/live/pick.test.mjs", "site/live/pages/sibling.test.mjs"):
        check("a directory, glob or template reader is added: " + reader, reader in app, "%s %s" % (app, out))
    for reader in ("probe/words.test.ts", "probe/otherdir.test.ts", "probe/root.test.ts", "probe/commented.test.ts",
                   "probe/stars.test.ts", "probe/tree.test.ts", "probe/lib.test.ts", "probe/labels.test.ts"):
        check("a literal that names no folder or file holding a changed path is not added: " + reader, reader not in app,
              "%s %s" % (app, out))
    said = [line for line in out.splitlines() if " adds " in line or " skips " in line]
    for reader, word, folder in (("site/live/pages.test.mjs", "pages", "site/live/pages"),
                                 ("site/live/pick.test.mjs", "pages", "site/live/pages")):
        check("a reader added by a bare word beside it prints the reader, the word and the folder: " + reader,
              printed(said, "adds", reader, '"%s"' % word, folder), "%s %s" % (said, out))
    for reader, word, folder in (("probe/tree.test.ts", "src", "src"), ("probe/lib.test.ts", "src", "src"),
                                 ("probe/labels.test.ts", "site", "site")):
        check("a reader naming a root folder by a bare word is skipped and printed: " + reader,
              printed(said, "skips", reader, '"%s"' % word, folder), "%s %s" % (said, out))
    for reader in ("probe/glob.test.ts", "probe/tpl.test.ts", "site/live/heavy.test.mjs", "site/live/pages/sibling.test.mjs"):
        check("a reader added by a path, glob or template prints no word line: " + reader,
              not any(" adds %s:" % reader in line for line in said), "%s" % said)
    check("a bare word beside its reader is still in the plan",
          all(r in app for r in ("site/live/pages.test.mjs", "site/live/pick.test.mjs")), "%s" % app)
    check("the run still passes", code == 0, out)


WORD_TABLE = {
    "reach": [{"name": "app", "paths": ["design/**"], "cmd": "python3 rec.py app {paths}",
               "readers": ["probe/**/*.test.ts"]}],
    "reach_exempt": TABLE["reach_exempt"],
    "reach_fallback": "python3 rec.py fallback",
}


def case_root_word_is_data():
    root = plant("rootwords", WORD_TABLE)
    git(root, "init", "-q", "-b", "main")
    changed = "design/deck/check.mjs"
    put(root, changed, "export {};\n")
    put(root, "probe/tags.test.ts", 'const tags = ["code", "design"];\n')
    put(root, "probe/label.test.ts", 'const face = label("design");\n')
    put(root, "probe/object.test.ts", 'const edit = { name: "design" };\n')
    put(root, "probe/walk.test.ts", 'const found = collectAll("design");\n')
    put(root, "probe/path.test.ts", 'readFileSync("design/deck/check.mjs", "utf8");\n')
    put(root, "probe/dir.test.ts", 'const files = sourceFiles("design/deck");\n')
    put(root, "probe/fsdirect.test.ts", 'import { readdirSync } from "node:fs";\nconst found = collectAll("design");\n')
    put(root, "probe/helper.ts", 'import { readdirSync } from "fs";\nexport const sourceFiles = () => [];\n')
    put(root, "probe/viahelper.test.ts", 'import { sourceFiles } from "./helper";\nconst found = sourceFiles("design");\n')
    put(root, "probe/nofs.ts", 'export const label = (s) => s;\n')
    put(root, "probe/vianofs.test.ts", 'import { label } from "./nofs";\nconst face = label("design");\n')
    git(root, "add", "-A")
    git(root, "commit", "-qm", "rootwords")
    code, out, calls = run(root, "--paths", changed)
    app = next((c for c in calls if c[0] == "app"), [])
    for reader in ("probe/fsdirect.test.ts", "probe/viahelper.test.ts"):
        check("a root word beside a filesystem reach adds its reader: " + reader, reader in app, "%s %s" % (app, out))
    check("a root word whose imports never reach the filesystem is skipped", "probe/vianofs.test.ts" not in app
          and printed(out.splitlines(), "skips", "probe/vianofs.test.ts"), out)
    for reader in ("probe/path.test.ts", "probe/dir.test.ts"):
        check("a reader that names the changed path or its folder is added: " + reader, reader in app,
              "%s %s" % (app, out))
    for reader in ("probe/tags.test.ts", "probe/label.test.ts", "probe/object.test.ts", "probe/walk.test.ts"):
        check("a reader whose only link is a root folder word is not added: " + reader, reader not in app,
              "%s %s" % (app, out))
        check("a root folder word skip is printed for: " + reader,
              printed(out.splitlines(), "skips", reader), out)
    check("the run still passes", code == 0, out)


def case_readers_validation():
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
    import gate_cadence
    good = {"reach": [{"name": "a", "paths": ["x/**"], "cmd": "c", "readers": ["t/**/*.test.ts"]}]}
    check("the cadence table accepts a reach entry with readers", gate_cadence.errors(good) == [],
          str(gate_cadence.errors(good)))
    for label, bad in (
            ("an empty readers list", {"reach": [{"name": "a", "paths": ["x/**"], "cmd": "c", "readers": []}]}),
            ("a non-list readers", {"reach": [{"name": "a", "paths": ["x/**"], "cmd": "c", "readers": "t/**"}]})):
        errors = gate_cadence.errors(bad)
        check("the cadence table names " + label, any("reach[0].readers" in e for e in errors), str(errors))


def case_shared_text_helpers():
    root = plant("neutral", TABLE)
    tools = os.path.join(root, ".claude", "tools")
    copies = sorted(os.listdir(tools))
    check("reach_run's import closure holds no web UI scanner (drift_scan.py)", "drift_scan.py" not in copies, str(copies))
    check("reach_run's import closure holds the shared text helper module", "source_text.py" in copies, str(copies))
    code, out, _calls = run(root, "--paths", "src/a.ts")
    check("the planted reach_run still runs", code == 0, out)
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
    try:
        import drift_scan, reach_run, source_text
    except ImportError as exc:
        failures.append("shared text helper module unavailable: %s" % exc)
        return
    check("both tools take the comment masker and template scanner from one shared module",
          reach_run._mask_lines is source_text.mask_comments and reach_run.template_parts is source_text.template_parts
          and drift_scan.mask_comments is source_text.mask_comments and drift_scan.template_parts is source_text.template_parts)


if __name__ == "__main__":
    try:
        for fn in (case_matched_entries, case_long_path_list_splits, case_fallback_and_exempt, case_wide_entries_in_a_dispatched_job, case_wide_verdict_reads_every_chunk, case_failure, case_dry_run,
                   case_no_config, case_refusal, case_git_collection,
                   case_readers, case_directory_and_glob_readers, case_root_word_is_data, case_readers_validation,
                   case_shared_text_helpers):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - a crash is a failure
                failures.append("CRASH %s: %s: %s" % (fn.__name__, type(exc).__name__, exc))
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    for line in failures:
        print("FAIL", line)
    print("FAILED %d" % len(failures) if failures else "OK")
    sys.exit(1 if failures else 0)
