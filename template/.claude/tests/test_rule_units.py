"""Proof for tools/rule_units.py: the rule-text units `restate_scan` reads, the scope and changed-line selection,
and the refusal of the retired claim-ledger commands. Fixtures are planted git repos under pytest's tmp_path with a
planted `instruction_scope`; `test_conformance_j4.py` and the j9 conformance proof import the repo helpers below.

    python3 .claude/tests/test_rule_units.py
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.abspath(os.path.join(HERE, ".."))
TOOLS = os.path.join(CLAUDE, "tools")
TOOL = os.path.join(TOOLS, "rule_units.py")
sys.path.insert(0, TOOLS)
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
import adaptation  # noqa: E402
import rule_units as en  # noqa: E402

SCOPE = {"paths": [".claude/rules/*.md", ".claude/workflows/*.js"], "rows_dir": ".claude/instruction_rows"}
LAYER = ".claude/skills/project_subsystems/adaptation.pure.defaults.json"


def _rm(path):
    def _onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=_onerror)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def write(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def mkrepo(tmp, name, files, scope=SCOPE):
    repo = os.path.join(tmp, name)
    os.makedirs(repo)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    if scope is not None:
        write(repo, ".claude/skills/project_subsystems/adaptation.json", json.dumps({"instruction_scope": scope}))
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    return repo


def run(repo, *args):
    code, out, err, _ = _hook_call.call(TOOL, {}, argv=["--repo", repo, *args])
    assert "Traceback" not in err, err[-800:]
    return code, out, err


SAMPLE = ("---\nname: x\n---\n# Heading 5\n\nFirst sentence here. Second one; Third?\n\n"
          "```\nfenced 7 line.\n```\n\n| a | b |\n|---|---|\n| 3 | four |\n\n- item e.g. lower case stays.\n")


def test_units_split_sentences_and_rows():
    us = en.units("x.md", SAMPLE)
    assert [u.raw for u in us if u.kind == "prose"][:3] == ["First sentence here.", "Second one;", "Third?"]
    assert any(u.raw.endswith("lower case stays.") for u in us)
    assert [u.raw for u in us if u.kind == "table"] == ["| a | b |", "| 3 | four |"]
    assert not any(w in u.raw for u in us for w in ("Heading", "fenced", "name: x"))


def test_unit_hash_follows_the_text_not_the_line():
    first = en.units("x.md", SAMPLE)[0]
    moved = [u for u in en.units("x.md", "Intro.\n\nMore text.\n\nFirst sentence here.\n") if u.raw == first.raw][0]
    assert moved.hash == first.hash and moved.line_start == 5 and first.line_start == 6
    assert en.units("x.md", "First sentence here now.\n")[0].hash != first.hash
    assert re.fullmatch(r"[0-9a-f]{16}", first.hash)
    assert en.norm("- **Never** use `X`.  Twice") == "never use x. twice"
    tricky = "- **- 2026-05-13** initial roadmap. 7 parts."
    assert en.norm(en.norm(tricky)) == en.norm(tricky)


def test_js_units_are_comments_and_code_shapes():
    js = en.units("w.js", "const a = 1;\n// keep the cap at 40 rows. Second.\nif (n > 5) go();\n")
    assert [u.kind for u in js] == ["js", "js"]


def test_scope_loads_and_matches(tmp_path):
    bare = mkrepo(str(tmp_path), "noscope", {".claude/rules/a.md": "Keep it.\n"}, scope=None)
    assert en.load_scope(os.path.join(bare, ".claude")).invalid
    good = mkrepo(str(tmp_path), "scope", {".claude/rules/a.md": "Plain.\n"})
    sc = en.load_scope(os.path.join(good, ".claude"))
    assert sc.paths == SCOPE["paths"] and sc.rows_dir == SCOPE["rows_dir"] and not sc.invalid
    assert en.in_scope(en.Scope(["a/**/*.md"], "r", []), "a/b/c/d.md")
    assert not en.in_scope(en.Scope(["a/*.md"], "r", []), "a/b/d.md")
    assert en.in_scope(en.Scope(["a/*.md"], "r", []), "a/d.md")


def test_changed_lines_selects_the_added_side_and_untracked_files(tmp_path):
    base = {".claude/rules/a.md": "Intro line.\n", ".claude/other/b.md": "Intro line.\n"}
    repo = mkrepo(str(tmp_path), "c13", base)
    write(repo, ".claude/rules/a.md", "Intro line.\n\nAdded.\n")
    write(repo, ".claude/rules/u.md", "u1\nu2\n")
    sc = en.load_scope(os.path.join(repo, ".claude"))
    changed = en.changed_lines(repo, "HEAD", sc)
    assert changed.get(".claude/rules/a.md") == {2, 3} and changed.get(".claude/rules/u.md") == {1, 2}
    assert ".claude/rules/u.md" not in en.changed_lines(repo, "HEAD", sc, staged=True)
    assert list(en.changed_lines(repo, "HEAD", sc, paths=[".claude/rules/u.md"])) == [".claude/rules/u.md"]


def test_cli_imports_and_runs_from_its_registered_command():
    spawned = subprocess.run([sys.executable, TOOL, "check"], capture_output=True, text=True, encoding="utf-8")
    assert spawned.returncode == 2 and "restate_scan" in spawned.stderr and "Traceback" not in spawned.stderr


def test_a_retired_ledger_command_is_refused_and_names_its_stand_in(tmp_path):
    for command in ("check", "stub", "add", "list"):
        code, out, err = run(str(tmp_path), command)
        assert code == 2 and command in err and "restate_scan" in err, (command, code, err[-300:])
    assert not [name for name in dir(en) if name.startswith("behavior_")], "the claim ledger's functions are gone"
    assert callable(en.units) and callable(en.sentence_hash) and callable(en.read_jsonl)


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
