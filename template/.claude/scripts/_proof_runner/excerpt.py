"""How a proof's detail is cut for a report: the shared cut under the runner's terminal report (`harness_tests.py`)
and the pytest bridge's failure message (`tests/conftest.py`).

Both keep a timeout's `TIMEOUT after Ns` line on top, the failure-marked lines above the tail, and the tail. They
differ in the two ways their readers do. `nested` is the terminal report: a case prints its detail deeper-indented
under its FAIL line, so each marked line (judged without its indent) keeps the deeper-indented lines under it and no
marked line is dropped. Flat is a pytest message, where a failure message is bounded: at most `MARKED_CAP` marked
lines (judged as printed), and a `...` line where the rest was cut.
"""
import re

FAILURE_LINE = re.compile(r"^\s*(FAIL|not ok)\b|^\w*(Error|Exception)\b:")
MARKED_CAP = 20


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
