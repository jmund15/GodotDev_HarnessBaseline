"""Proof for hooks/edit_line_break.py: an Edit that deletes the tail of a line keeps the line's break.

The client's Edit, given an empty new_string, also deletes the line break right after old_string. A
span that starts mid-line then joins its line to the next (two bullets merge into one line). The
hook rewrites that call to replace old_string plus the break with the break alone;
every other Edit passes untouched. The dispatcher case proves the member is wired into the chain.

    python3 .claude/tests/test_edit_line_break.py
"""
import atexit
import json
import os
import shutil
import sys
import tempfile

HOOKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
sys.path.insert(0, HOOKS)
import edit_line_break as hook  # noqa: E402
import pre_edit_dispatch  # noqa: E402

FAILURES = []
TMP = tempfile.mkdtemp(prefix="edit_line_break_")
atexit.register(shutil.rmtree, TMP, True)


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s :: %s" % (label, str(detail)[:300]))


def file_with(name, data):
    path = os.path.join(TMP, name)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def edit(path, old, new, tool="Edit", **extra):
    tool_input = dict(file_path=path, old_string=old, new_string=new, **extra)
    return {"tool_name": tool, "tool_input": tool_input, "session_id": "edit-line-break-proof"}


def applied(path, tool_input):
    """The client's replacement for a non-empty new_string: the first occurrence, byte for byte, on LF text."""
    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8").replace("\r\n", "\n")
    return text.replace(tool_input["old_string"], tool_input["new_string"], 1)


TAIL = b"- first bullet. Its closing sentence.\n- second bullet\n"

path = file_with("tail.md", TAIL)
got = hook.process(edit(path, " Its closing sentence.", "")) or {}
new_input = got.get("updatedInput")
check("a deleted line tail is rewritten to keep its break", new_input is not None, got)
if new_input:
    check("the rewritten call leaves both lines whole",
          applied(path, new_input) == "- first bullet.\n- second bullet\n", applied(path, new_input))

path = file_with("tail_crlf.md", TAIL.replace(b"\n", b"\r\n"))
got = hook.process(edit(path, " Its closing sentence.", "")) or {}
check("a CRLF file's deleted line tail keeps its break", (got.get("updatedInput") or {}).get("new_string") == "\n", got)

path = file_with("whole.md", b"- keep\n- drop this line\n- keep too\n")
check("deleting a whole line's text is left to the client",
      hook.process(edit(path, "- drop this line", "")) is None)

path = file_with("mid.md", TAIL)
check("a deletion inside a line is untouched", hook.process(edit(path, " Its closing", "")) is None)
check("a replacement with text is untouched", hook.process(edit(path, " Its closing sentence.", "X")) is None)
check("an old_string that ends in its break is untouched",
      hook.process(edit(path, " Its closing sentence.\n", "")) is None)
check("replace_all is untouched", hook.process(edit(path, " Its closing sentence.", "", replace_all=True)) is None)
check("a Write is untouched", hook.process({"tool_name": "Write", "tool_input": {"file_path": path, "content": ""}}) is None)

path = file_with("eof.md", b"- last bullet. Its closing sentence.")
check("a tail at the end of a file with no final break is untouched",
      hook.process(edit(path, " Its closing sentence.", "")) is None)

check("a missing file is untouched",
      hook.process(edit(os.path.join(TMP, "absent.md"), " Its closing sentence.", "")) is None)

path = file_with("start.md", b"Opening words then more.\nnext\n")
check("a span at the start of the file is a whole-line start, untouched",
      hook.process(edit(path, "Opening words then more.", "")) is None)

path = file_with("bom.md", b"\xef\xbb\xbfFirst line whole.\nnext\n")
check("a BOM file's whole first line is untouched", hook.process(edit(path, "First line whole.", "")) is None)

path = file_with("twice.md", b"- one. Repeated tail.\n- two. Repeated tail.\n")
check("a non-unique old_string is untouched (the client refuses it)",
      hook.process(edit(path, " Repeated tail.", "")) is None)

path = file_with("multi.md", b"AAA cut from here\nthrough here\nEEE\n")
got = hook.process(edit(path, "cut from here\nthrough here", "")) or {}
check("a multi-line span starting mid-line keeps the break after it",
      got.get("updatedInput") is not None and applied(path, got["updatedInput"]) == "AAA \nEEE\n", got)

path = file_with("latin1.md", b"caf\xe9 tail here.\nnext\n")
check("a file that is not UTF-8 is untouched", hook.process(edit(path, " tail here.", "")) is None)

path = file_with("chain.md", TAIL)
rc, out, err = pre_edit_dispatch.dispatch(edit(path, " Its closing sentence.", ""))
try:
    chained = json.loads(out)["hookSpecificOutput"]["updatedInput"]["new_string"] if out else None
except (ValueError, KeyError, TypeError):
    chained = None
check("the Edit chain forwards the rewrite", rc == 0 and chained == "\n", out + err)

if FAILURES:
    print("\n%d failure(s):" % len(FAILURES))
    for failure in FAILURES:
        print("  " + failure)
    sys.exit(1)
print("\nall checks passed")
