"""How a proof's detail is cut for a report: the shared cut under the runner's terminal report (`harness_tests.py`)
and the pytest bridge's failure message (`tests/conftest.py`).

Both keep a timeout's `TIMEOUT after Ns` line on top, the failure-marked lines above the tail, and the tail. They
differ in the two ways their readers do. `nested` is the terminal report: a case prints its detail deeper-indented
under its FAIL line, so each marked line (judged without its indent) keeps the deeper-indented lines under it and no
marked line is dropped. Flat is a pytest message, where a failure message is bounded: at most `MARKED_CAP` marked
lines (judged as printed), and a `...` line where the rest was cut.
"""
import re

FAILURE_LINE = re.compile(
    r"^\s*(?:FAIL|FAILED(?! \()|ERROR|not ok)\b"
    r"|^[\w.]+(?:Error|Exception)\b(?::|\s*$)"
    r"|^E\s{2,}\S"
    r"|^\s*_{2,} .+ _{2,}\s*$"
    r"|^\S+:\d+: [\w.]*(?:Error|Exception)\b")
# pytest's short-summary line for one failed or errored test (`FAILED t.py::test_x - assert 1 == 2`, `ERROR t.py - ...`):
# the one line that holds the test's id and its assertion. unittest's `FAILED (failures=1)` count and `ERROR: test` header
# are no such line.
TEST_VERDICT_LINE = re.compile(r"^(?:FAILED|ERROR) [^\s(]\S*?(?:::| - )")
# pytest's closing count under `-q` (`15 failed, 2083 passed, 1 skipped in 650.97s (0:10:50)`, or `no tests ran in 0.01s`).
_COUNTS = r"(\d+ [a-z]+(?:, \d+ [a-z]+)*|no tests ran) in \d+(?:\.\d+)?s\b"
# A run's closing count line (unittest's `FAILED (failures=1)`, pytest's `1 failed, 2 passed in 0.21s`): names no failure.
TALLY_LINE = re.compile(r"^(?:FAILED \(|" + _COUNTS + ")")
# The same pytest line as a count source: group 1 is the counts (`=== ... ===` framing allowed), for `tally_counts`.
PYTEST_END = re.compile(r"^(?:=+ )?" + _COUNTS)
SUMMARY_HEAD = re.compile(r"^=+ short test summary info =+$")
# One line per failed test or errored file in that summary; group 1 is its file path.
PROOF_FAIL = re.compile(r"^(?:FAILED|ERROR) (?!\()(\S+?)(?:::| - |$)")
# The line a timeout or a crashed worker writes in a proof's detail: a red whose cause is one of `CAUSE_LINES` names
# itself with its line, whatever the proof printed before it was ended.
TIMEOUT_LINE = re.compile(r"TIMEOUT after \d+s")
CRASH_LINE = re.compile(r"worker '\S+' crashed while running")
CAUSE_LINES = {"timeout": TIMEOUT_LINE, "crash": CRASH_LINE}
MARKED_CAP = 20


def tally_counts(tally):
    """The counts a pytest closing line's group 1 gives. `run` is every outcome, `fail` its failures and errors,
    `cannot_run` its skips; `xfailed` and `xpassed` are outcomes the test declared, so they pass."""
    n = {word: int(num) for num, word in re.findall(r"(\d+) ([a-z]+)", tally)}
    fail = n.get("failed", 0) + n.get("error", 0) + n.get("errors", 0)
    ok = n.get("passed", 0) + n.get("xfailed", 0) + n.get("xpassed", 0)
    return {"run": ok + fail + n.get("skipped", 0), "pass": ok, "fail": fail, "cannot_run": n.get("skipped", 0)}


def red_line(detail, cause=None):
    """The one line that names a red, shared by the runner's reports and the main check's rows: a timeout or crash
    cause line first (the line `cause` names, else any cause line the detail holds), else pytest's first short-summary
    line (`TEST_VERDICT_LINE`), else the last failure-marked line (`FAILURE_LINE`), else the last line that is no run
    tally (`TALLY_LINE`), else the last line."""
    lines = [line.strip() for line in (detail or "").splitlines() if line.strip()]
    if not lines:
        return ""
    marks = [CAUSE_LINES[cause]] if cause in CAUSE_LINES else list(CAUSE_LINES.values())
    cause_line = next((line for line in lines if any(mark.search(line) for mark in marks)), None)
    if cause_line:
        return cause_line
    verdict = next((line for line in lines if TEST_VERDICT_LINE.match(line)), None)
    if verdict:
        return verdict
    marked = [line for line in lines if FAILURE_LINE.search(line)]
    if marked:
        return marked[-1]
    rest = [line for line in lines if not TALLY_LINE.match(line)]
    return (rest or lines)[-1]


def excerpt(detail, tail, lead=0, nested=False):
    """The lines of `detail` to print: its first `lead` lines, its failure-marked lines above the last `tail` lines,
    then those `tail` lines."""
    text = detail or ""
    lines = (text.strip() if nested else text).splitlines()
    kept, lines = lines[:lead], lines[lead:]
    head, last = lines[:-tail], lines[-tail:]
    if not nested:
        marked = [line for line in head if FAILURE_LINE.search(line)][:MARKED_CAP]
        return kept + marked + (["..."] if marked else []) + last
    marked_indent = None
    for line in head:
        indent = len(line) - len(line.lstrip())
        if FAILURE_LINE.search(line.strip()):
            kept.append(line)
            marked_indent = indent
        elif marked_indent is not None and line.strip() and indent > marked_indent:
            kept.append(line)
        else:
            marked_indent = None
    return kept + last
