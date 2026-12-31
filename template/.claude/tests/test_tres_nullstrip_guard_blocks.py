#!/usr/bin/env python3
"""What hooks/tres_nullstrip_guard.py calls a lost value: a setting gone from a block that is still the same thing.

Each case plants a scene at HEAD, stages an edit and reads the guard's exit status. A block that is gone, or that now
runs another script, has no setting left to lose; the same setting written in another block saves nothing.

    python3 .claude/tests/test_tres_nullstrip_guard_blocks.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_tres_nullstrip_guard_output import HOOK, git, planted_env  # noqa: E402

CS = {"Angle.cs": "public partial class Angle : Resource\n{\n    [Export] public float Max { get; set; } = 180f;\n"
                  "    [Export] public bool Wide { get; set; } = true;\n}\n",
      "Not.cs": "public partial class Not : Resource\n{\n    [Export] public Resource Of { get; set; }\n}\n"}
HEAD = ('[gd_scene format=3]\n\n[ext_resource type="Script" path="res://Angle.cs" id="angle"]\n'
        '[ext_resource type="Script" path="res://Not.cs" id="not"]\n\n')


def sub(ident, *lines, script="angle"):
    return '[sub_resource type="Resource" id="%s"]\nscript = ExtResource("%s")\n%s\n' % (
        ident, script, "".join(line + "\n" for line in lines))


def node(attrs, *lines):
    return '[node name="Robber" %s]\n%s\n' % (attrs, "".join(line + "\n" for line in lines))


# name, scene at HEAD, staged scene, whether the guard refuses it
CASES = [
    ("a setting dropped from its block", HEAD + sub("a", "Max = 30.0"), HEAD + sub("a"), True),
    ("a dropped setting that another block gains", HEAD + sub("a", "Max = 30.0") + sub("b"),
     HEAD + sub("a") + sub("b", "Max = 50.0"), True),
    ("a setting dropped as its block is renamed", HEAD + sub("a", "Max = 30.0"), HEAD + sub("b"), True),
    ("a setting dropped as the script's own id changes", HEAD + sub("a", "Max = 30.0"),
     HEAD.replace('id="angle"', 'id="1_x"') + sub("a", script="1_x"), True),
    ("a default nulled in its block", HEAD + sub("a"), HEAD + sub("a", "Wide = null"), True),
    ("a changed setting", HEAD + sub("a", "Max = 30.0"), HEAD + sub("a", "Max = 50.0"), False),
    ("a block that now runs another script", HEAD + sub("a", "Max = 30.0") + sub("b"),
     HEAD + sub("a", 'Of = SubResource("b")', script="not") + sub("b"), False),
    ("a block that is gone", HEAD + sub("a", "Max = 30.0") + sub("b"), HEAD + sub("b"), False),
    ("a block that is gone while one of another script comes", HEAD + sub("a", "Max = 30.0"),
     HEAD + sub("c", script="not"), False),
    ("a block that moved with its old null", HEAD + sub("a", "Wide = null") + sub("b", "Max = 30.0"),
     HEAD + sub("b", "Max = 30.0") + sub("a", "Wide = null"), False),
    ("a node that becomes an instance", HEAD + node('type="Node2D"', 'script = ExtResource("angle")', "Max = 30.0"),
     HEAD + node('instance=ExtResource("body")'), False),
]


def write(repo, name, text):
    with open(os.path.join(repo, name), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def main():
    root = tempfile.mkdtemp(prefix="tres_nullstrip_blocks_")
    failed = 0
    try:
        repo, env = os.path.join(root, "repo"), planted_env(root)
        os.makedirs(repo)
        git(repo, "init", "-q")
        for name, text in CS.items():
            write(repo, name, text)
        for name, before, after, refused in CASES:
            write(repo, "a.tscn", before)
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "--allow-empty", "-m", "before")
            write(repo, "a.tscn", after)
            git(repo, "add", "-A")
            proc = subprocess.run([sys.executable, HOOK], cwd=repo, capture_output=True, env=env)
            ok = proc.returncode == (1 if refused else 0)
            failed += not ok
            print("%-4s %s: exit %d, expected %d" % ("ok" if ok else "FAIL", name, proc.returncode, refused))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
