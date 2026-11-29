"""The dispatch preflight runs `<launcher> --check` on every `*_sidecar.sh` launch
(hooks/sidecar_dispatch_context.py), so every such script answers `--check`.

The worklog wrapper forwards it, with its model, to the launcher it hands off to.
"""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / ".claude/hooks"))
sys.path.insert(0, str(HERE))
from _walk_files import walk_files  # noqa: E402
import sidecar_dispatch_context  # noqa: E402  the preflight's own bash, so the proof runs the shell it runs
SCRIPTS = REPO / ".claude/scripts"
STUB = '#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "$(dirname "$0")/seen.txt"\necho OK\n'


def handles_check(path, seen=()):
    text = path.read_text(encoding="utf-8")
    if "--check" in text:
        return True
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith((". ", "source ")) and "_sidecar.sh" in stripped:
            name = stripped.rsplit("/", 1)[-1].strip('"')
            target = SCRIPTS / name
            if target.is_file() and target not in seen and handles_check(target, seen + (path,)):
                return True
    return False


def test_every_sidecar_script_answers_check():
    tracked = [f for f in walk_files(REPO, ".claude/scripts", ("_sidecar.sh",)) if f.count("/") == 2]
    assert tracked, "no *_sidecar.sh found: the sweep would pass vacuously"
    missing = [name for name in tracked if not handles_check(REPO / name)]
    assert not missing, "the preflight's --check probe would hit bad usage in: %s" % missing


def run_wrapper(*args):
    tmp = Path(tempfile.mkdtemp(prefix="wl_wrapper_"))
    shutil.copy(SCRIPTS / "worklog_relevance_sidecar.sh", tmp / "worklog_relevance_sidecar.sh")
    (tmp / "deepseek_sidecar.sh").write_text(STUB, encoding="utf-8", newline="\n")
    done = subprocess.run([sidecar_dispatch_context._msys.bash() or "bash", str(tmp / "worklog_relevance_sidecar.sh"), *args],
                          capture_output=True, text=True, timeout=30)
    seen = tmp / "seen.txt"
    return done.returncode, seen.read_text(encoding="utf-8").strip() if seen.is_file() else None, done.stderr


def test_check_forwards_to_the_launcher_with_the_wrapper_model():
    default = re.search(r'^MODEL="([^"]+)"', (SCRIPTS / "worklog_relevance_sidecar.sh").read_text(encoding="utf-8"), re.M)
    code, seen, _ = run_wrapper("--check")
    assert default and (code, seen) == (0, "--check -m " + default.group(1)), (code, seen)


def test_check_forwards_the_callers_flags():
    code, seen, _ = run_wrapper("--check", "-m", "synthetic-alias", "-A")
    assert code == 0 and seen.startswith("--check") and seen.endswith("-m synthetic-alias -A"), (code, seen)


def test_effort_none_refuses_before_forwarding():
    code, seen, error = run_wrapper("-e", "none", "--", "scope")
    assert code == 2 and seen is None and "effort none refused" in error, (code, seen, error)


def test_absent_notes_vault_refuses_before_dispatch():
    home = tempfile.mkdtemp(prefix="wl_home_")
    done = subprocess.run([sidecar_dispatch_context._msys.bash() or "bash", str(SCRIPTS / "worklog_relevance_sidecar.sh"), "--", "scope"],
                          capture_output=True, text=True, timeout=30, env=dict(os.environ, HOME=home))
    assert done.returncode == 2 and "vault dir missing" in done.stderr, (done.returncode, done.stderr)


def test_a_bad_option_is_still_bad_usage():
    code, seen, _ = run_wrapper("-Z")
    assert code == 2 and seen is None, (code, seen)


COHERENT = {"overlaps": [], "checked": {"indexRead": True, "obsidianOpened": True, "shortlisted": ["A"],
    "stoppedAt": "verified-none", "basis": "read the doc, none matched", "evidence": []}}
OVERLAP = {"title": "T", "domain": "D", "relation": "same-scope", "why": "shared", "recommendation": "fold-in", "evidence": []}
CONTRADICT = {"overlaps": [OVERLAP], "checked": {"indexRead": True, "obsidianOpened": True, "shortlisted": ["T"],
    "stoppedAt": "verified-none", "basis": "b", "evidence": []}}


def run_full(result, *flags):
    """Run the real wrapper against a stubbed launcher, in a temp tree that resolves its sibling
    mandate, schema and vault the way the shipped checkout does."""
    tmp = Path(tempfile.mkdtemp(prefix="wl_sidecar_full_"))
    scripts = tmp / ".claude" / "scripts"
    workflows = tmp / ".claude" / "workflows"
    scripts.mkdir(parents=True)
    workflows.mkdir(parents=True)
    shutil.copy(SCRIPTS / "worklog_relevance_sidecar.sh", scripts / "worklog_relevance_sidecar.sh")
    shutil.copy(REPO / ".claude/workflows/worklog_relevance.prompt.md", workflows / "worklog_relevance.prompt.md")
    shutil.copy(REPO / ".claude/workflows/worklog_relevance.schema.json", workflows / "worklog_relevance.schema.json")
    (scripts / "deepseek_sidecar.sh").write_text('#!/usr/bin/env bash\ncat "$(dirname "$0")/envelope.json"\n',
                                                 encoding="utf-8", newline="\n")
    (scripts / "envelope.json").write_text(json.dumps({"result": json.dumps(result)}), encoding="utf-8", newline="\n")
    home = tmp / "home"
    (home / "OneDrive/Documents/ObsidianVault/DevProjects/{{PROJECT_NAME}}").mkdir(parents=True)
    done = subprocess.run([sidecar_dispatch_context._msys.bash() or "bash",
                           str(scripts / "worklog_relevance_sidecar.sh"), *flags, "--", "scope"],
                          capture_output=True, text=True, timeout=30, env=dict(os.environ, HOME=str(home)))
    return done


def test_a_coherent_result_is_printed():
    done = run_full(COHERENT)
    assert done.returncode == 0 and '"overlaps"' in done.stdout, (done.returncode, done.stdout, done.stderr)
    assert "contradict" not in (done.stdout + done.stderr).lower()


def test_a_self_contradicting_result_never_reads_as_a_clean_sweep():
    done = run_full(CONTRADICT)
    assert done.returncode == 1 and "contradict" in (done.stdout + done.stderr).lower(), \
        (done.returncode, done.stdout, done.stderr)
    assert "verified-none" in (done.stdout + done.stderr), (done.stdout, done.stderr)


def test_raw_mode_also_refuses_a_self_contradicting_result():
    done = run_full(CONTRADICT, "-r")
    assert done.returncode == 1 and "contradict" in (done.stdout + done.stderr).lower(), \
        (done.returncode, done.stdout, done.stderr)


WORKFLOWS = REPO / ".claude/workflows"
# One entry per rule of the mandate's `checked` contract, each with the verdict it must draw, so a rule that
# stopped firing on both copies at once cannot pass as parity.
PARITY_CASES = [
    ("a coherent verified-none result", True, {"overlaps": [], "checked": {
        "obsidianOpened": True, "shortlisted": ["A"], "stoppedAt": "verified-none"}}),
    ("a coherent verified-overlaps result", True, {"overlaps": [OVERLAP], "checked": {
        "obsidianOpened": True, "shortlisted": ["T"], "stoppedAt": "verified-overlaps"}}),
    ("overlaps under verified-none", False, CONTRADICT),
    ("no overlaps under verified-overlaps", False, {"overlaps": [], "checked": {
        "obsidianOpened": True, "shortlisted": ["T"], "stoppedAt": "verified-overlaps"}}),
    ("a verified position over a closed vault", False, {"overlaps": [], "checked": {
        "obsidianOpened": False, "shortlisted": ["T"], "stoppedAt": "verified-none"}}),
    ("a verified position with an empty shortlist", False, {"overlaps": [], "checked": {
        "obsidianOpened": True, "shortlisted": [], "stoppedAt": "verified-none"}}),
    ("empty-shortlist with a listed shortlist", False, {"overlaps": [], "checked": {
        "obsidianOpened": True, "shortlisted": ["T"], "stoppedAt": "empty-shortlist"}}),
    ("triviality-gate over an opened vault", False, {"overlaps": [], "checked": {
        "obsidianOpened": True, "shortlisted": [], "stoppedAt": "triviality-gate"}}),
    ("no checked record", False, {"overlaps": []}),
    ("no overlaps array", False, {"checked": {"obsidianOpened": True, "shortlisted": ["T"],
                                              "stoppedAt": "verified-none"}}),
]

JS_PARITY = r"""
const fs = require('fs')
const src = fs.readFileSync(process.argv[2], 'utf8')
const start = src.indexOf('const contradictions = (res) => {')
if (start < 0) throw new Error('contradictions() not found in the workflow source')
const end = src.indexOf('\n}\n', start)
if (end < 0) throw new Error('the contradictions() body does not end at column 0')
const fn = new Function(src.slice(start, end + 2) + '\nreturn contradictions;')()
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))
process.stdout.write(JSON.stringify(cases.map(c => fn(c))))
"""


def _shell_check_body():
    """The wrapper's contradiction check as the shell runs it: the heredoc body after `BROKEN=`."""
    text = (SCRIPTS / "worklog_relevance_sidecar.sh").read_text(encoding="utf-8")
    anchor = text.index("""BROKEN="$(OUT_V="$OUTPUT" python3 - <<'PYEOF'\n""")
    start = text.index("\n", anchor) + 1
    return text[start:text.index("\nPYEOF\n", start)]


def shell_verdicts(cases):
    """[(contradictions found, their count)] from the wrapper's own check, one process per result."""
    body = Path(tempfile.mkdtemp(prefix="wl_parity_")) / "check.py"
    body.write_text(_shell_check_body(), encoding="utf-8", newline="\n")
    verdicts = []
    for _name, _expect, res in cases:
        # The wrapper reads the launcher's envelope: `{"result": <the agent's JSON, as a string>}`.
        env = dict(os.environ, OUT_V=json.dumps({"result": json.dumps(res)}))
        done = subprocess.run([sys.executable, str(body)], capture_output=True, text=True, env=env, timeout=30)
        verdicts.append((done.returncode == 1, len([m for m in done.stdout.strip().split("; ") if m])))
    return verdicts


def js_verdicts(cases):
    """[(contradictions found, their count)] from `workflows/worklog_relevance.js`'s own `contradictions()`."""
    work = Path(tempfile.mkdtemp(prefix="wl_parity_js_"))
    (work / "run.js").write_text(JS_PARITY, encoding="utf-8", newline="\n")
    (work / "cases.json").write_text(json.dumps([res for _name, _expect, res in cases]), encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(work / "run.js"), str(WORKFLOWS / "worklog_relevance.js"), str(work / "cases.json")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return [(bool(found), len(found)) for found in json.loads(done.stdout)]


def test_the_workflow_and_the_sidecar_agree_on_every_contradiction_rule():
    """The two copies are kept in step by nothing but this case: the Workflow sandbox has no require, so the rules
    live once in `worklog_relevance.js` and once in the wrapper's heredoc. Each fixture names the verdict it must
    draw, so a rule that stopped firing on both copies is a failure too."""
    shell, js = shell_verdicts(PARITY_CASES), js_verdicts(PARITY_CASES)
    assert shell == js, [(name, s, j) for (name, _e, _r), s, j in zip(PARITY_CASES, shell, js) if s != j]
    expected = [not expect for _name, expect, _res in PARITY_CASES]
    assert [found for found, _count in js] == expected, list(zip([n for n, _e, _r in PARITY_CASES], js))
    assert all(count == (0 if expect else 1) for (_n, expect, _r), (_f, count) in zip(PARITY_CASES, js)), js


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:
                failures += 1
                print("FAIL", name, "-", type(exc).__name__, str(exc)[:300])
    sys.exit(1 if failures else 0)
