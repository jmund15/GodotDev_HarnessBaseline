"""Tracked harness text holds no control byte but tab, newline and carriage return.

A Write or Edit that types `\\b` inside a raw string can land a literal backspace (0x08): the regex then matches
nothing and its proof keeps passing. Binary files (a NUL byte) are skipped. A file that shows a control byte on
purpose, as an example of the mangling, is listed in `ON_PURPOSE`."""
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTROL = re.compile(rb"[\x01-\x08\x0B\x0C\x0E-\x1F\x7F]")
ON_PURPOSE = {".claude/auto-memory/archive/gotcha_write_edit_unicode_escape_nondeterministic.md"}


def control_byte_hits(root, paths):
    """`[(path, line number)]` of each control byte in the text files among `paths` (relative to `root`)."""
    hits = []
    for rel in paths:
        try:
            data = (Path(root) / rel).read_bytes()
        except OSError:
            continue
        if b"\x00" in data:
            continue
        for number, line in enumerate(data.split(b"\n"), 1):
            if CONTROL.search(line):
                hits.append((rel, number))
    return hits


def tracked(root):
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", ".claude"], capture_output=True, check=True)
    return [p for p in out.stdout.decode("utf-8").split("\0") if p and p not in ON_PURPOSE]


def test_a_planted_backspace_is_found_and_a_clean_or_binary_file_is_not():
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "bad.py").write_bytes(b'x = 1\nCAUSE = r"\x08ERROR\x08"\n')
        (Path(tmp) / "good.py").write_bytes(b'CAUSE = r"\\bERROR\\b"\r\n\tpass\n')
        (Path(tmp) / "blob.png").write_bytes(b"\x89PNG\x00\x08\x1f")
        assert control_byte_hits(tmp, ["bad.py", "good.py", "blob.png", "absent.txt"]) == [("bad.py", 2)]


def test_no_tracked_harness_text_holds_a_control_byte():
    hits = control_byte_hits(ROOT, tracked(ROOT))
    assert not hits, "control bytes (write the escape as two characters, e.g. \\b): %s" % hits[:10]


if __name__ == "__main__":
    test_a_planted_backspace_is_found_and_a_clean_or_binary_file_is_not()
    test_no_tracked_harness_text_holds_a_control_byte()
    print("ok")
