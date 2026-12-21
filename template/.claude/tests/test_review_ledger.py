#!/usr/bin/env python3
"""`review_ledger.py` reports which (file, mandate) pairs a seat already reviewed: the coverage rule, `plan`, `uncovered`,
`rows` and `keys`. `test_review_ledger_record.py` holds `record`; its cases share this file's fixtures.

    python3 .claude/tests/test_review_ledger.py

Every case builds a throwaway repo by writing git objects directly (a process spawn costs seconds on a
loaded machine), a planted `.claude` directory (mandate catalog and rule files) and a planted ledger, then
calls the tool's `main` in-process; one subprocess case runs the CLI entry. The reads a plain fixture repo's own
facts decide (rigor, checkout layout, a file's blob id, an object question) are answered in process by
`_planted_reads`; `PlantedReadParityTests` runs each beside real git, and the submodule and worktree cases stay
real git.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
TOOL = TOOLS / "review_ledger.py"
LIVE_CLAUDE = TOOLS.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _ledger_rows import ledger_row  # noqa: E402
from _planted_reads import NotPlanted, Planted, blob_id, is_plain, planted_reads, write_object  # noqa: E402

CODE_QUALITY = ("# Shared Code Quality Checklist\n\n## Compliance (C)\n\n- c1\n\n## Design (D)\n\n- d1\n\n"
                "## Semantics (S)\n\n- s1\n")
PR_READY = "# /pr_ready\n\n## Step 0\n\nzero\n\n### Step 1b: the other lenses\n\nrows\n\n## Step 2\n\ntwo\n"
LITMUS = "litmus one\n"

CATALOG = {
    "cq.C": {"home": "commands/checklists/code_quality.md#Compliance (C)", "interaction": False},
    "cq.D": {"home": "commands/checklists/code_quality.md#Design (D)", "interaction": False},
    "api-consume": {"home": "commands/pr_ready.md#Step 1b", "interaction": True},
    "parity": {"home": "commands/checklists/code_quality.md", "interaction": False},
    "worklog-status": {"home": "commands/pr_ready.md#Step 2", "interaction": False},
    "architecture-sweep": {"home": "commands/agents/session_audit_agents.md#sa-architecture-sweep",
                           "interaction": False},
}
# The fixture's lens registry: cq.D's lens preloads the litmus, so the litmus is cq.D's doctrine dependency.
# `{prefix}` is the live review registry's lens prefix (`lens.REGISTRIES`), which the project's adaptation sets.
REVIEW_AGENTS = ("# Review agents\n\n### {prefix}design-fixture — fixture lens\n\nmandates: cq.D\n"
                 "preload: rules/design_litmus.md\n\n```\nprompt\n```\n")
DOCTRINE = {"cq.D": ["rules/design_litmus.md"]}
# The fixture's `/session_audit` registry: one lens that always runs and one conditional lens.
SA_AGENTS = ("# Session audit agents\n\n### sa-fixture-code (code) — fixture lens\n\nmandates: cq.C, cq.D\n\n"
             "```\nprompt\n```\n\n### sa-architecture-sweep (sweep) — CONDITIONAL\n\nmandates: architecture-sweep\n"
             "admission: conditional\n\n```\nprompt\n```\n")
REVIEW_SCOPE = {"exclude_dirs": [".claude"], "exclude_suffixes": [".png", ".json"]}


_MODULES: dict = {}
_TEMPLATE: dict = {}


def load_module(path: Path):
    key = str(path)
    if key not in _MODULES:
        spec = importlib.util.spec_from_file_location("rl_%s_%d" % (re.sub(r"\W", "_", path.stem), len(_MODULES)), path)
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(TOOLS))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(TOOLS))
        _MODULES[key] = module
    return _MODULES[key]


def section_text(text: str, heading: str) -> str:
    """Independent re-statement of the rule-text slice: heading line to the next heading of the same or higher level."""
    lines = text.splitlines()
    for start, line in enumerate(lines):
        match = re.match(r"^(#+)\s+(.*)$", line)
        if match and match.group(2).strip().startswith(heading):
            level = len(match.group(1))
            end = len(lines)
            for index in range(start + 1, len(lines)):
                other = re.match(r"^(#+)\s", lines[index])
                if other and len(other.group(1)) <= level:
                    end = index
                    break
            return "\n".join(lines[start:end]).rstrip("\n")
    raise AssertionError("no heading " + heading)


def setUpModule():
    root = Path(tempfile.mkdtemp(prefix="rl_template_"))
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    shutil.rmtree(root / ".git" / "hooks", ignore_errors=True)
    _TEMPLATE["root"] = root


def tearDownModule():
    shutil.rmtree(_TEMPLATE["root"], ignore_errors=True)
    for held in _PROTOTYPES.values():
        shutil.rmtree(held["folder"], ignore_errors=True)


_PROTOTYPES: dict = {}
_ROOT_PATHS = (".gitmodules", ".git/config", ".git/modules/lib/config")


class BuiltOnce:
    """A fixture whose setup runs real git (a submodule clone) builds it once per process, in `build()`, and keeps a
    copy of its folders and facts; each later case restores that copy under its own root, with the old root's
    path rewritten in the files that hold one, so no case sees another's commits or refs."""
    FOLDERS = ("repo", "lib_origin")

    def setUp(self):
        super().setUp()
        held = _PROTOTYPES.get(type(self))
        if held is None:
            facts = self.build()
            folder = Path(tempfile.mkdtemp(prefix="rl_proto_"))
            for name in self.FOLDERS:
                shutil.copytree(self.root / name, folder / name, symlinks=True)
            _PROTOTYPES[type(self)] = {"folder": folder, "facts": facts, "root": str(self.root)}
            return
        shutil.rmtree(self.repo)
        for name in self.FOLDERS:
            shutil.copytree(held["folder"] / name, self.root / name, symlinks=True)
        for rel in _ROOT_PATHS:
            path = self.repo / rel
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                for old, new in ((held["root"], str(self.root)), (Path(held["root"]).as_posix(), self.root.as_posix())):
                    text = text.replace(old, new)
                path.write_text(text, encoding="utf-8", newline="")
        self.restore(held["facts"])


class Result:
    def __init__(self, returncode, out, err):
        self.returncode = returncode
        self.stdout = out.encode("utf-8")
        self.stderr = err.encode("utf-8")


class Repo:
    """A git repository built by writing objects, so a fixture costs no process spawn."""

    def __init__(self, root: Path):
        shutil.copytree(_TEMPLATE["root"] / ".git", root / ".git")
        self.root = root
        self.files: dict = {}
        self.links: dict = {}
        self.branch = "main"
        self.tips: dict = {}
        self.snap: dict = {}
        self.parents: dict = {}
        self.seq: dict = {}
        self.clock = 1_700_000_000

    def _object(self, kind: str, data: bytes) -> str:
        return write_object(self.root, kind, data)

    def _tree(self, entries: dict) -> str:
        nested: dict = {}
        for path, value in entries.items():
            head, _, rest = path.partition("/")
            if rest:
                nested.setdefault(head, {})[rest] = value
            else:
                nested[head] = value
        rows = []
        for name, value in nested.items():
            if isinstance(value, dict):
                rows.append((name + "/", b"40000 " + name.encode() + b"\0" + bytes.fromhex(self._tree(value))))
            else:
                mode, sha = value
                rows.append((name, mode.encode() + b" " + name.encode() + b"\0" + bytes.fromhex(sha)))
        return self._object("tree", b"".join(row for _, row in sorted(rows, key=lambda r: r[0].encode())))

    @staticmethod
    def blob_sha(data: bytes) -> str:
        return blob_id(data)

    def write(self, rel: str, text: str):
        data = text.encode("utf-8")
        self.files[rel] = data
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def head(self):
        return self.tips.get(self.branch)

    def _point_head(self):
        (self.root / ".git" / "HEAD").write_text("ref: refs/heads/%s\n" % self.branch)

    def _set_tip(self, branch: str, sha: str):
        self.tips[branch] = sha
        ref = self.root / ".git" / "refs" / "heads" / branch
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(sha + "\n")

    def _commit_object(self, tree: str, parents: list, message: str) -> str:
        self.clock += 60
        lines = ["tree " + tree] + ["parent " + p for p in parents]
        ident = "t <t@t> %d +0000" % self.clock
        lines += ["author " + ident, "committer " + ident, "", message, ""]
        sha = self._object("commit", "\n".join(lines).encode("utf-8"))
        self.parents[sha] = list(parents)
        self.snap[sha] = (dict(self.files), dict(self.links))
        self.seq[sha] = len(self.seq)
        return sha

    def _entries(self, files: dict) -> dict:
        entries = {p: ("100644", self._object("blob", d)) for p, d in files.items()}
        entries.update({p: ("160000", s) for p, s in self.links.items()})
        return entries

    def commit(self, message: str, gitlink=None) -> str:
        if gitlink is not None:
            self.links["Jmodot"] = gitlink
        parents = [self.head()] if self.head() else []
        sha = self._commit_object(self._tree(self._entries(self.files)), parents, message)
        self._set_tip(self.branch, sha)
        self._point_head()
        return sha

    def _load(self, sha: str):
        files, links = self.snap[sha]
        for rel in list(self.files):
            if rel not in files:
                (self.root / rel).unlink(missing_ok=True)
        self.files, self.links = dict(files), dict(links)
        for rel, data in self.files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def checkout(self, name: str, create: bool = False):
        if create:
            self._set_tip(name, self.head())
        self.branch = name
        self._point_head()
        self._load(self.tips[name])

    def reset_hard(self, sha: str):
        self._set_tip(self.branch, sha)
        self._load(sha)

    def ancestors(self, sha: str) -> set:
        seen, stack = set(), [sha]
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(self.parents.get(current, []))
        return seen

    def merge_base(self, left: str, right: str) -> str:
        common = self.ancestors(left) & self.ancestors(right)
        return max(common, key=lambda sha: self.seq[sha])

    def merge(self, other: str, message: str, resolved: dict | None = None) -> str:
        ours, theirs = self.head(), self.tips[other]
        base_files = self.snap[self.merge_base(ours, theirs)][0]
        our_files, their_files = self.snap[ours][0], self.snap[theirs][0]
        merged, conflicts = {}, []
        for rel in sorted(set(base_files) | set(our_files) | set(their_files)):
            b, o, t = base_files.get(rel), our_files.get(rel), their_files.get(rel)
            if o == t or t == b:
                value = o
            elif o == b:
                value = t
            else:
                conflicts.append(rel)
                value = o
            if value is not None:
                merged[rel] = value
        for rel in conflicts:
            if not resolved or rel not in resolved:
                raise AssertionError("unresolved conflict in " + rel)
        for rel, text in (resolved or {}).items():
            merged[rel] = text.encode("utf-8")
        self.files = merged
        sha = self._commit_object(self._tree(self._entries(merged)), [ours, theirs], message)
        self._set_tip(self.branch, sha)
        self._load(sha)
        return sha

    def set_upstream(self, remote_tip: str):
        git_dir = self.root / ".git"
        with (git_dir / "config").open("a", encoding="utf-8") as handle:
            handle.write('[remote "origin"]\n\turl = %s\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
                         '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n' % (git_dir / "x").as_posix())
        ref = git_dir / "refs" / "remotes" / "origin" / "main"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(remote_tip + "\n")

    def unset_upstream(self):
        config = self.root / ".git" / "config"
        text = config.read_text(encoding="utf-8")
        config.write_text(re.sub(r'\[branch "main"\][^\[]*', "", text), encoding="utf-8")


class Fixture(unittest.TestCase):
    tool = TOOL
    record_cmd = "record"
    live_reads = False  # a class that proves a real read of its own (a submodule, a linked worktree) sets it

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.claude = self.root / "claude"
        self.ledger = self.root / "logs" / "review_ledger.jsonl"
        self.escape_log = self.root / "escape_log.jsonl"
        self._plant_claude()
        self.r = Repo(self.repo)
        self._write("f.txt", "base\n")
        self._commit("A")
        self.base_sha = self.head()

    def _plant_claude(self):
        review_agents = REVIEW_AGENTS.format(prefix=load_module(TOOLS / "lens.py").REGISTRIES["review"][1])
        for rel, text in (("commands/checklists/code_quality.md", CODE_QUALITY),
                          ("commands/pr_ready.md", PR_READY), ("rules/design_litmus.md", LITMUS),
                          ("commands/agents/review_agents.md", review_agents),
                          ("commands/agents/session_audit_agents.md", SA_AGENTS)):
            path = self.claude / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))
        adaptation = self.claude / "skills" / "project_subsystems" / "adaptation.json"
        adaptation.parent.mkdir(parents=True, exist_ok=True)
        adaptation.write_text(json.dumps({"review_mandates": CATALOG, "review_scope": REVIEW_SCOPE}),
                              encoding="utf-8")

    def env(self):
        env = {"GIT_TERMINAL_PROMPT": "0",
               "GIT_CEILING_DIRECTORIES": str(self.root),
               "HARNESS_REVIEW_LEDGER": str(self.ledger), "HARNESS_REVIEW_CLAUDE_DIR": str(self.claude),
               "HARNESS_ESCAPE_LOG": str(self.escape_log),
               "HARNESS_REVIEW_SESSIONS": str(self.root / "sessions"),
               "CLAUDE_CONFIG_DIR": str(self.root / "config")}
        if getattr(self, "registry", None):
            env["HARNESS_MODEL_REGISTRY"] = self.registry
        return env

    def plant_registry(self, *supplementary_ids):
        """The live registry with `supplementary: ["architect"]` on each named row id, until S5a ships it."""
        data = copy.deepcopy(load_module(TOOLS / "model_registry.py").load())
        for entry in data["models"]:
            if entry["id"] in supplementary_ids:
                entry["supplementary"] = ["architect"]
        path = self.root / "registry.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.registry = str(path)

    def _write(self, rel, text):
        self.r.write(rel, text)

    def _commit(self, message, gitlink=None):
        return self.r.commit(message, gitlink)

    def head(self):
        return self.r.head()

    def blob(self, rel):
        return Repo.blob_sha((self.repo / rel).read_bytes())

    def checkout(self, name):
        self.r.checkout(name)

    def branch(self, name="feat"):
        self.r.checkout(name, create=True)

    def merge(self, other, message, resolved=None):
        return self.r.merge(other, message, resolved)

    def parent(self, sha=None):
        return self.r.parents[sha or self.head()][0]

    def run_tool(self, *args, tool=None, extra_env=None, attrs=None):
        module = load_module(tool or self.tool)
        args = list(args)
        if args and args[0] == "record" and self.record_cmd != "record":
            args[0] = self.record_cmd
        # The live `_pick` probes provider capacity through ~11 subprocesses (2.6 s a plan); only the seam cases below use it.
        planted, snap_planted, object_planted, ask = ({}, {}, {}, None) if self.live_reads else planted_reads(module)
        overrides = {**planted, **(attrs or {})}
        originals = {name: getattr(module, name) for name in overrides}
        snap_originals = {name: getattr(module.review_snapshot, name) for name in snap_planted}
        objects = module.review_snapshot._git_objects
        object_originals = {name: getattr(objects, name) for name in object_planted}
        real_ask = module.review_snapshot._Objects.ask
        if ask:
            module.review_snapshot._Objects.ask = ask
        for name, value in overrides.items():
            setattr(module, name, value)
        for name, value in snap_planted.items():
            setattr(module.review_snapshot, name, value)
        for name, value in object_planted.items():
            setattr(objects, name, value)
        saved = dict(os.environ)
        cwd = os.getcwd()
        out, err = io.StringIO(), io.StringIO()
        for name in ("CLAUDE_CODE_SESSION_ID", "HARNESS_REVIEW_CANDIDATE_KEYS", "HARNESS_ESCAPE_LOG_TOOL"):
            os.environ.pop(name, None)
        os.environ.update(dict(self.env(), **(extra_env or {})))
        os.chdir(self.repo)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = module.main(args)
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
        finally:
            os.chdir(cwd)
            os.environ.clear()
            os.environ.update(saved)
            for name, value in originals.items():
                setattr(module, name, value)
            for name, value in snap_originals.items():
                setattr(module.review_snapshot, name, value)
            for name, value in object_originals.items():
                setattr(objects, name, value)
            module.review_snapshot._Objects.ask = real_ask
        return Result(code, out.getvalue(), err.getvalue())


class CliSmokeTests(Fixture):
    def test_the_cli_entry_runs_keys_and_rejects_no_arguments_and_a_retired_command(self):
        env = dict(os.environ, **self.env())
        ok = subprocess.run([sys.executable, str(TOOL), "keys"], cwd=self.repo, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(ok.returncode, 0, ok.stderr.decode())
        self.assertIn("cq.C", ok.stdout.decode())
        bad = subprocess.run([sys.executable, str(TOOL)], cwd=self.repo, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("Usage:", bad.stderr.decode())
        gone = subprocess.run([sys.executable, str(TOOL), "scope", "1"], cwd=self.repo, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(gone.returncode, 2)
        self.assertIn("/pr_pipeline", gone.stderr.decode())


class LedgerFixture(Fixture):
    """A repo with one reviewed file and helpers to plant ledger rows and read `uncovered` output."""

    def setUp(self):
        super().setUp()
        self._write("src/a.cs", "one\n")
        self._commit("B")
        self.ledger.parent.mkdir(parents=True, exist_ok=True)

    def reset_ledger(self):
        self.ledger.unlink(missing_ok=True)

    def rule_hash(self, key):
        spec = CATALOG[key]
        rel, _, heading = spec["home"].partition("#")
        text = (self.claude / rel).read_text(encoding="utf-8")
        section = section_text(text, heading) if heading else text.rstrip("\n")
        digest = hashlib.sha256(section.encode("utf-8"))
        for rel in DOCTRINE.get(key, []):
            digest.update(b"\0" + (self.claude / rel).read_bytes())
        return "sha256:" + digest.hexdigest()

    def row(self, mandate="cq.C", **over):
        fields = dict(head=self.head(), files={"src/a.cs": self.blob("src/a.cs")})
        fields.update(over)
        return ledger_row(mandate, self.rule_hash(mandate), **fields)

    def plant_rows(self, *rows, raw=()):
        lines = [json.dumps(r) for r in rows] + list(raw)
        self.ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def uncovered(self, files=("src/a.cs",), mandates="cq.C", *extra, tool=None):
        return self.run_tool("uncovered", "--files", *files, "--mandates", mandates, *extra, tool=tool)

    def pairs(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return [line.strip() for line in result.stdout.decode().splitlines() if line.strip()]

    def pair(self, mandate="cq.C", path="src/a.cs"):
        return "%s\t%s" % (path, mandate)

    def plan(self, roster, *extra, stage="candidate", subject="session:s1", files=("src/a.cs",), attrs=None):
        roster_path = self.root / "roster.json"
        roster_path.write_text(json.dumps(roster), encoding="utf-8")
        args = ["plan", "--stage", stage, "--subject", subject, "--roster", str(roster_path)]
        if files:
            args += ["--files", *files]
        return self.run_tool(*args, *extra, attrs=attrs)

    def kept(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout.decode())

    def seat(self, key="seat", mandates=("cq.C",), tier="executor", effort="high"):
        return {"key": key, "mandates": list(mandates), "tier": tier, "effort": effort}

    def record(self, *args, stage="candidate", subject="session:s1", extra_env=None):
        return self.run_tool("record", "--stage", stage, "--subject", subject, *args, extra_env=extra_env)

    def rows(self):
        if not self.ledger.is_file():
            return []
        return [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines() if line.strip()]



class CommonReaderTests(LedgerFixture):
    """`plan`, `uncovered` and the PR block read one coverage resolver."""

    GRID = (("src/a.cs",), ("docs/a.md",), ("src/a.cs", "docs/a.md"),
            (".claude/rules/x.md",), ("docs/a.md", ".claude/rules/x.md"))
    MANDATES = ("cq.C", "cq.D", "parity", "architecture-sweep")

    def test_plan_and_uncovered_agree_on_applicability(self):
        for rel in ("docs/a.md", ".claude/rules/x.md"):
            self._write(rel, "text\n")
        for files in self.GRID:
            with self.subTest(files=files):
                owed = {tuple(line.split("\t")[:2]) for key in self.MANDATES
                        for line in self.pairs(self.uncovered(files, key))}
                seats = [self.seat(key, (key,)) for key in self.MANDATES]
                planned = {(path, seat["mandates"][0]) for seat in self.kept(self.plan(seats, files=files))["roster"]
                           for path in seat["files"]}
                self.assertEqual(planned, owed)

class MandateKindTests(Fixture):
    def owed(self, path, mandate, rigor="normal"):
        module = load_module(TOOL)
        with patch.object(module, "_rigor", lambda task, repo: rigor):
            prose = module._prose_harness_scope([path], "session", None, self.repo)
        return [mandate] if module._owes(path, mandate, prose_scope=prose) else []

    def test_prose_harness_scope_owes_only_the_harness_lens_and_thorough_owes_all(self):
        for path in (".claude/rules/x.md", "CLAUDE.md", ".claude/baseline.lock.json"):
            self.assertEqual(self.owed(path, "architecture-sweep"), [], path)
            self.assertEqual(self.owed(path, "architecture-sweep", rigor="thorough"), ["architecture-sweep"], path)
        self.assertEqual(self.owed(".claude/hooks/a.py", "architecture-sweep"), ["architecture-sweep"])

    def test_markdown_owes_no_code_or_test_quality_mandate(self):
        self.assertEqual(self.owed("docs/a.md", "cq.R"), [])
        self.assertEqual(self.owed("docs/a.md", "tq"), [])

    def test_non_harness_file_owes_no_harness_quality(self):
        self.assertEqual(self.owed("src/a.cs", "harness-quality"), [])

    def test_harness_code_file_owes_both(self):
        self.assertEqual(self.owed(".claude/tools/x.py", "cq.R"), ["cq.R"])
        self.assertEqual(self.owed(".claude/tools/x.py", "harness-quality"), ["harness-quality"])

    def test_harness_markdown_and_root_doctrine_owe_harness_quality_only(self):
        self.assertEqual(self.owed(".claude/rules/x.md", "harness-quality"), ["harness-quality"])
        self.assertEqual(self.owed("CLAUDE.md", "harness-quality"), ["harness-quality"])

    def test_data_files_keep_every_mandate(self):
        self.assertEqual(self.owed("data/a.json", "cq.R"), ["cq.R"])


class CoverageClauseTests(LedgerFixture):
    def test_covering_row_prints_nothing(self):
        self.plant_rows(self.row())
        self.assertEqual(self.pairs(self.uncovered()), [])

    def test_no_row_prints_the_pair(self):
        self.plant_rows(self.row("cq.D"))
        self.assertEqual(self.pairs(self.uncovered()), [self.pair()])

    def test_missing_ledger_prints_every_pair_and_says_why(self):
        result = self.uncovered(mandates="cq.C,cq.D")
        self.assertEqual(sorted(self.pairs(result)), sorted([self.pair("cq.C"), self.pair("cq.D")]))
        self.assertIn("ledger", result.stderr.decode())

    def test_corrupt_line_is_skipped_counted_and_never_covers(self):
        self.plant_rows(raw=['{"not": "a row"', "garbage"])
        result = self.uncovered()
        self.assertEqual(self.pairs(result), [self.pair()])
        self.assertIn("2 corrupt", result.stderr.decode())
        self.plant_rows(self.row(), raw=["garbage"])
        result = self.uncovered()
        self.assertEqual(self.pairs(result), [])
        self.assertIn("1 corrupt", result.stderr.decode())

    def test_clause1_rule_text_edit_drops_coverage_and_other_sections_do_not(self):
        self.plant_rows(self.row())
        design = self.claude / "commands/checklists/code_quality.md"
        text = design.read_text(encoding="utf-8")
        design.write_text(text.replace("- d1", "- d1 edited"), encoding="utf-8")
        self.assertEqual(self.pairs(self.uncovered()), [], "an edit under Design must not drop cq.C")
        design.write_text(text.replace("- c1", "- c1 edited"), encoding="utf-8")
        self.assertEqual(self.pairs(self.uncovered()), [self.pair()])

    def test_clause1_an_edit_to_a_file_the_mandates_lens_preloads_drops_coverage(self):
        self.plant_rows(self.row("cq.D"))
        self.assertEqual(self.pairs(self.uncovered(mandates="cq.D")), [])
        (self.claude / "rules/design_litmus.md").write_text("litmus two\n", encoding="utf-8")
        self.assertEqual(self.pairs(self.uncovered(mandates="cq.D")), [self.pair("cq.D")])

    def _edit_cq_c_rule(self):
        design = self.claude / "commands/checklists/code_quality.md"
        design.write_text(design.read_text(encoding="utf-8").replace("- c1", "- c1 edited"), encoding="utf-8")

    def test_clause2_outcomes_that_do_not_cover(self):
        for outcome in ("incomplete", "not-reached", "blocked", "failed", "bogus"):
            with self.subTest(outcome=outcome):
                self.plant_rows(self.row(outcome=outcome))
                self.assertEqual(self.pairs(self.uncovered()), [self.pair()])
        self.plant_rows(self.row(outcome="findings", findings=2))
        self.assertEqual(self.pairs(self.uncovered()), [])

    def test_clause3_edited_file_is_uncovered_and_a_commit_keeps_coverage(self):
        reviewed = self.blob("src/a.cs")
        self.plant_rows(self.row())
        self._write("src/a.cs", "one\ntwo\n")
        self.assertEqual(self.pairs(self.uncovered()), [self.pair() + "\tafter:" + reviewed])
        self._write("src/a.cs", "one\n")
        self.assertEqual(self.pairs(self.uncovered()), [])
        self._write("src/b.cs", "other\n")
        self._commit("C elsewhere")
        self.assertEqual(self.pairs(self.uncovered()), [], "a later commit on other files keeps coverage")

    HAIKU = "claude-haiku-5-5"
    OPUS = "claude-opus-5-5"

    def test_plan_names_each_kept_seats_uncovered_files_so_the_subject_outside_the_delta_is_presented(self):
        self._write("src/b.cs", "two\n")
        self._commit("C")
        self.plant_rows(self.row(files={"src/a.cs": self.blob("src/a.cs")}))
        plan = self.kept(self.plan([self.seat("one", ("cq.C",)), self.seat("two", ("cq.D",))],
                                   files=("src/a.cs", "src/b.cs")))
        self.assertEqual({s["key"]: s["files"] for s in plan["roster"]},
                         {"one": ["src/b.cs"], "two": ["src/a.cs", "src/b.cs"]})
        ignored = self.kept(self.plan([self.seat("one", ("cq.C",)), self.seat("two", ("cq.D",))], "--ignore-ledger",
                                      files=("src/a.cs", "src/b.cs")))
        self.assertEqual({s["key"]: s["files"] for s in ignored["roster"]},
                         {"one": ["src/a.cs", "src/b.cs"], "two": ["src/a.cs", "src/b.cs"]})

    def test_a_retired_plan_flag_exits_2_naming_it_and_what_replaces_it(self):
        for flag, extra in (("--no-new-decision", ()), ("--design", ("docs/design.md",)), ("--base-ref", ("main",)),
                            ("--scope-json", ("scope.json",))):
            with self.subTest(flag=flag):
                result = self.plan([self.seat()], flag, *extra)
                self.assertEqual(result.returncode, 2)
                self.assertIn(flag, result.stderr.decode())

    def test_a_retired_command_exits_2_naming_its_replacement(self):
        for command, named in (("scope", "/pr_pipeline"), ("project", "/pr_pipeline"), ("owed", "uncovered"),
                               ("whole-scope", "sa-cross-unit")):
            with self.subTest(command=command):
                result = self.run_tool(command, "1")
                self.assertEqual(result.returncode, 2)
                self.assertIn(named, result.stderr.decode())

    def test_a_retired_record_or_uncovered_flag_exits_2_naming_it(self):
        for args in (("record", "--result", "x.json"), ("record", "--script", "check"), ("record", "--escaped", "F1=abc"),
                     ("record", "--premise-commits", "p.json"), ("uncovered", "--roster", "r.json"),
                     ("uncovered", "--base-ref", "main")):
            with self.subTest(args=args):
                result = self.run_tool(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn(args[1], result.stderr.decode())

    def test_uncovered_usage_errors_exit_2(self):
        self.assertEqual(self.run_tool("uncovered").returncode, 2)
        result = self.uncovered(mandates="nonsense,cq.C")
        self.assertEqual(result.returncode, 2)
        self.assertIn("candidate", result.stderr.decode())
        self.assertEqual(self.run_tool("rows").returncode, 2)
        self.assertEqual(self.run_tool("plan").returncode, 2)

    def test_candidate_alias_expands_to_the_one_mandate_set(self):
        env = {"HARNESS_REVIEW_CANDIDATE_KEYS": "cq.C,cq.D"}
        listed = self.run_tool("keys", "--stage", "candidate", extra_env=env)
        self.assertEqual(listed.stdout.decode().split(), ["cq.C", "cq.D"])
        self.plant_rows(self.row("cq.C"))
        result = self.run_tool("uncovered", "--files", "src/a.cs", "--mandates", "candidate", extra_env=env)
        self.assertEqual(self.pairs(result), [self.pair("cq.D")])

    def test_ignore_ledger_keeps_every_seat_and_says_why(self):
        self.plant_rows(self.row())
        result = self.plan([self.seat()], "--ignore-ledger")
        plan = self.kept(result)
        self.assertEqual([s["key"] for s in plan["roster"]], ["seat"])
        self.assertEqual(plan["dropped"], [])
        self.assertIn("ignore", result.stderr.decode().lower())

    def test_plan_drops_a_covered_mandate_from_a_merged_seat_and_keeps_the_rest(self):
        self.plant_rows(self.row("cq.C"))
        plan = self.kept(self.plan([self.seat(mandates=("cq.C", "cq.D"))]))
        self.assertEqual(plan["roster"][0]["mandates"], ["cq.D"])
        self.assertEqual(plan["dropped"], [{"mandate": "cq.C", "coveredBy": "run1:seat:cq.C"}])

    def test_plan_keeps_every_seat_and_says_why_with_no_ledger(self):
        result = self.plan([self.seat()])
        plan = self.kept(result)
        self.assertEqual(len(plan["roster"]), 1)
        self.assertIn("ledger", result.stderr.decode())

    def test_plan_unknown_mandate_in_the_roster_exits_2(self):
        self.assertEqual(self.plan([self.seat(mandates=("nope",))]).returncode, 2)


class RosterContractTests(LedgerFixture):
    def test_plan_object_is_a_roster_input(self):
        result = self.plan({"roster": [self.seat()]})
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_resolved_lens_cannot_claim_a_superset(self):
        if "session_audit" not in load_module(TOOLS / "lens.py").shipped():
            self.skipTest("the session_audit registry (coding layer) is not installed")
        result = self.plan([self.seat("sa-architecture-sweep", ("architecture-sweep", "cq.C"))])
        self.assertEqual(result.returncode, 2)
        self.assertIn("cq.C", result.stderr.decode())

    def test_later_round_single_seat_preserves_inherited_effort(self):
        old = self.blob("src/a.cs")
        self.plant_rows(self.row())
        self._write("src/a.cs", "new\n")
        result = self.plan([self.seat()])
        self.assertEqual(self.kept(result)["roster"][0]["effort"], self.seat()["effort"])
        self.assertNotIn("default effort", result.stderr.decode())

    def test_prose_only_harness_scope_admits_no_candidate_seat_but_executable_change_does(self):
        parity = self.seat("parity-seat", ("parity",))
        for subject in ("session:s1", "pr:7"):
            for path in (".claude/rules/x.md", "CLAUDE.md", ".claude/baseline.lock.json"):
                self.assertEqual(self.kept(self.plan([parity], subject=subject, files=(path,)))["roster"], [], path)
            for path in (".claude/hooks/a.py", ".claude/tools/t.js", ".claude/workflows/w.json",
                         ".claude/scripts/s.sh", ".claude/settings.base.json", ".claude/tests/test_x.py"):
                kept = self.kept(self.plan([parity], subject=subject, files=(path,)))["roster"]
                self.assertEqual([seat["files"] for seat in kept], [[path]], path)
        mixed = self.kept(self.plan([parity], files=(".claude/rules/x.md", ".claude/hooks/a.py")))["roster"]
        self.assertEqual([seat["files"] for seat in mixed], [[".claude/hooks/a.py", ".claude/rules/x.md"]])
        game_plan = self.kept(self.plan([parity], subject="plan:world-ui", stage="plan-check",
                                        files=(".claude/plans/world-ui.md",)))["roster"]
        self.assertEqual([seat["files"] for seat in game_plan], [[".claude/plans/world-ui.md"]])

    def test_ignore_ledger_keeps_a_named_prose_harness_seat(self):
        parity = self.seat("parity-seat", ("parity",))
        kept = self.kept(self.plan([parity], "--ignore-ledger", files=(".claude/rules/x.md",)))["roster"]
        self.assertEqual([seat["key"] for seat in kept], ["parity-seat"])

    def test_uncovered_owes_a_prose_harness_scope_no_candidate_pair(self):
        for path, owed in ((".claude/rules/x.md", False), (".claude/hooks/a.py", True)):
            self._write(path, "x\n")
            result = self.run_tool("uncovered", "--files", path, "--mandates", "parity")
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual("parity" in result.stdout.decode(), owed, (path, result.stdout.decode()))

    def test_plan_function_entry_returns_the_dict_the_cli_prints(self):
        """`plan()` is what `prepare` calls: no argv or stdout in between, the same plan the CLI prints."""
        module = load_module(TOOL)
        roster_path = self.root / "entry_roster.json"
        roster_path.write_text(json.dumps([self.seat()]), encoding="utf-8")
        saved = os.getcwd()
        os.chdir(self.repo)
        try:
            with patch.dict(os.environ, self.env()):
                direct = module.plan(self.repo, stage="candidate", subject="session:s1", roster=str(roster_path),
                                     files=["src/a.cs"])
        finally:
            os.chdir(saved)
        self.assertIsInstance(direct, dict)
        self.assertEqual([seat["key"] for seat in direct["roster"]], [self.seat()["key"]])
        printed = self.kept(self.plan([self.seat()]))
        self.assertEqual(direct["roster"], printed["roster"])
        self.assertEqual(direct["dropped"], printed["dropped"])
        with self.assertRaises(module.ToolError):
            module.plan(self.repo, stage="no-such-stage", subject="session:s1", roster=str(roster_path))


class LaterRoundFactsTests(LedgerFixture):
    """`plan` reports earlier blobs without choosing later-round width."""

    MANDATES = ("cq.C", "cq.D", "parity", "api-consume")

    def four_seats(self):
        shape = (("executor", "medium"), ("fanout", "high"), ("executor", "low"), ("fanout", "medium"))
        return [self.seat("fx-%s" % key, (key,), tier, effort) for key, (tier, effort) in zip(self.MANDATES, shape)]

    def later_round(self, reviewed=MANDATES):
        old = self.blob("src/a.cs")
        self.plant_rows(*[self.row(key, files={"src/a.cs": old}) for key in reviewed])
        self._write("src/a.cs", "edited\n")
        return old

    def test_a_later_round_keeps_four_seats_and_names_the_earlier_blob_of_each_owed_file(self):
        old = self.later_round()
        result = self.plan(self.four_seats())
        plan = self.kept(result)
        self.assertEqual(len(plan["roster"]), 4)
        for seat, original in zip(plan["roster"], self.four_seats()):
            # an interaction mandate is never covered, so it has no earlier covered blob to read the change from
            bases = {} if original["mandates"] == ["api-consume"] else {"bases": {"src/a.cs": old}}
            self.assertEqual(seat, dict(original, files=["src/a.cs"], **bases))
        self.assertNotIn("laterRound", plan)

    def test_a_file_is_owed_when_one_row_of_the_other_depth_covers_it_and_its_base_is_the_earlier_blob(self):
        self._write("src/b.cs", "b\n")
        self._commit("add b")
        old = {p: self.blob(p) for p in ("src/a.cs", "src/b.cs")}
        self._write("src/a.cs", "changed a\n")
        self._write("src/b.cs", "changed b\n")
        self.plant_rows(self.row("cq.C", files=old),
                        self.row("cq.C", files={"src/b.cs": self.blob("src/b.cs")}, tier="executor", effort="low"))
        seats = [self.seat("fx-deep", ("cq.C",), "executor", "high"),
                 self.seat("fx-shallow", ("cq.C",), "executor", "low")]
        plan = self.kept(self.plan(seats, files=("src/a.cs", "src/b.cs")))
        self.assertEqual([(seat["key"], seat["files"], seat["bases"]) for seat in plan["roster"]],
                         [(key, ["src/a.cs"], {"src/a.cs": old["src/a.cs"]}) for key in ("fx-deep", "fx-shallow")])

    def test_a_seat_whose_owed_mandates_disagree_on_the_earlier_blob_gets_no_base_for_the_file(self):
        first = self.blob("src/a.cs")
        self._write("src/a.cs", "second\n")
        second = self.blob("src/a.cs")
        self.plant_rows(self.row("cq.C", files={"src/a.cs": first}), self.row("cq.D", files={"src/a.cs": second}))
        self._write("src/a.cs", "third\n")
        plan = self.kept(self.plan([self.seat("fx-both", ("cq.C", "cq.D"))]))
        self.assertEqual(plan["roster"][0]["files"], ["src/a.cs"])
        self.assertNotIn("bases", plan["roster"][0])

    def test_ignore_ledger_keeps_four_seats_on_a_later_round(self):
        self.later_round()
        plan = self.kept(self.plan(self.four_seats(), "--ignore-ledger"))
        self.assertEqual([s["key"] for s in plan["roster"]], ["fx-%s" % key for key in self.MANDATES])
        self.assertTrue(all("bases" not in seat for seat in plan["roster"]))

    def test_a_first_round_file_names_no_base(self):
        plan = self.kept(self.plan(self.four_seats()))
        self.assertEqual(len(plan["roster"]), 4)
        self.assertTrue(all("bases" not in seat for seat in plan["roster"]))

    def test_seats_of_different_registries_stay_separate(self):
        self.later_round()
        seats = [self.seat("fx-a", ("cq.C",)), self.seat("sa-b", ("cq.D",)), self.seat("fx-c", ("parity",)),
                 self.seat("sa-d", ("api-consume",))]
        plan = self.kept(self.plan(seats))
        self.assertEqual([s["key"] for s in plan["roster"]], [s["key"] for s in seats])

    def test_explicit_joined_keys_keep_roster_order(self):
        self.later_round()
        seats = [self.seat("fx-a+fx-b", ("cq.C", "cq.D")), self.seat("fx-b+fx-c", ("parity",))]
        plan = self.kept(self.plan(seats))
        self.assertEqual([s["key"] for s in plan["roster"]], [s["key"] for s in seats])
        self.assertEqual(plan["roster"][0]["mandates"], ["cq.C", "cq.D"])


class KeysTests(LedgerFixture):
    def module(self):
        return load_module(TOOL)

    def test_keys_lists_the_planted_catalog(self):
        result = self.run_tool("keys")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.decode().split(), sorted(CATALOG))

    def test_an_empty_project_file_still_accepts_the_coding_layer_keys(self):
        if not (LIVE_CLAUDE / "skills" / "project_subsystems" / "adaptation.coding.defaults.json").is_file():
            self.skipTest("the coding layer's adaptation defaults are not installed")
        skill_dir = self.claude / "skills" / "project_subsystems"
        (skill_dir / "adaptation.json").write_text(json.dumps({"review_scope": REVIEW_SCOPE}), encoding="utf-8")
        shutil.copy(LIVE_CLAUDE / "skills" / "project_subsystems" / "adaptation.coding.defaults.json", skill_dir)
        keys = self.run_tool("keys").stdout.decode().split()
        self.assertIn("architecture-sweep", keys)
        self.assertIn("cq.C", keys)
        self.assertIsNotNone(self.module().rule_hash("architecture-sweep", self.claude))

    def test_rule_hash_changes_with_its_section_only(self):
        mod = self.module()
        before = mod.rule_hash("cq.C", self.claude)
        self.assertEqual(before, self.rule_hash("cq.C"))
        other = self.claude / "commands/checklists/code_quality.md"
        original = other.read_text(encoding="utf-8")
        other.write_text(original.replace("- d1", "- d1 x"), encoding="utf-8")
        self.assertEqual(mod.rule_hash("cq.C", self.claude), before)
        other.write_text(original.replace("- c1", "- c1 x"), encoding="utf-8")
        self.assertNotEqual(mod.rule_hash("cq.C", self.claude), before)
        self.assertEqual(mod.rule_hash("cq.C", self.claude), self.rule_hash("cq.C"))

    def check(self, lens_sets, catalog=None):
        return self.module().check_keys(catalog or CATALOG, self.claude, lens_sets)

    def test_check_passes_a_clean_declaration(self):
        self.assertEqual(self.check({"review": [("seat-a", ["cq.C"]), ("seat-b", ["cq.D"])],
                                     "session_audit": [("sa-a", ["cq.C", "cq.D"])]}), [])

    def test_check_fails_an_undeclared_lens(self):
        problems = self.check({"review": [("seat-a", ["cq.C"]), ("seat-b", [])]})
        self.assertTrue(any("seat-b" in p for p in problems))

    def test_check_fails_an_unknown_key(self):
        problems = self.check({"review": [("seat-a", ["cq.ZZ"])]})
        self.assertTrue(any("cq.ZZ" in p for p in problems))

    def test_check_fails_a_key_two_lenses_of_one_registry_declare(self):
        problems = self.check({"review": [("seat-a", ["cq.C"]), ("seat-b", ["cq.C"])]})
        self.assertTrue(any("cq.C" in p and "seat-a" in p and "seat-b" in p for p in problems))

    def test_check_accepts_the_same_key_in_two_registries(self):
        self.assertEqual(self.check({"review": [("seat-a", ["cq.C"])], "session_audit": [("sa-a", ["cq.C"])]}), [])

    def test_check_fails_a_catalog_row_that_still_names_cites(self):
        catalog = dict(CATALOG, **{"cq.X": {"home": "commands/pr_ready.md#Step 2", "cites": ["rules/design_litmus.md"],
                                            "interaction": False}})
        problems = self.check({"review": [("seat-a", ["cq.X"])]}, catalog=catalog)
        self.assertTrue(any("cq.X" in p and "preload" in p for p in problems), problems)

    def test_a_mandates_doctrine_is_every_file_its_declaring_lenses_preload(self):
        self.assertEqual(self.module().mandate_doctrine(self.claude), DOCTRINE)
        agents = self.claude / "commands/agents"
        (agents / "session_audit_agents.md").write_text(
            "# SA\n\n### sa-fixture — x\n\nmandates: cq.D, cq.C\npreload: commands/pr_ready.md\n\n```\np\n```\n",
            encoding="utf-8")
        self.assertEqual(self.module().mandate_doctrine(self.claude),
                         {"cq.C": ["commands/pr_ready.md"], "cq.D": ["commands/pr_ready.md", "rules/design_litmus.md"]})

    def test_the_production_catalog_derives_doctrine_for_the_architecture_sweep_and_every_file_resolves(self):
        mod = self.module()
        live = TOOLS.parent
        if "architecture-sweep" not in mod.load_catalog(live):
            self.skipTest("the coding layer's review mandates are not installed")
        doctrine = mod.mandate_doctrine(live)
        self.assertIn("skills/architecture_philosophy/SKILL.md", doctrine.get("architecture-sweep", []))
        catalog = mod.load_catalog(live)
        self.assertTrue(catalog)
        self.assertFalse([key for key, spec in catalog.items() if "cites" in spec])
        self.assertEqual([p for p in mod.check_keys(catalog, live, {}) if "cites" in p or "preload" in p], [])

    def test_check_fails_a_home_that_does_not_resolve(self):
        catalog = dict(CATALOG, **{"cq.X": {"home": "commands/nowhere.md#Heading", "interaction": False}})
        problems = self.check({"review": [("seat-a", ["cq.X"])]}, catalog=catalog)
        self.assertTrue(any("cq.X" in p and "nowhere" in p for p in problems))
        catalog = dict(CATALOG, **{"cq.Y": {"home": "commands/pr_ready.md#No such heading",
                                            "interaction": False}})
        problems = self.check({"review": [("seat-a", ["cq.Y"])]}, catalog=catalog)
        self.assertTrue(any("cq.Y" in p for p in problems))


class RecordBase(LedgerFixture):
    def save(self, payload, name="return.json"):
        path = self.root / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def roster(self, *seats):
        path = self.root / "roster_record.json"
        path.write_text(json.dumps(list(seats)), encoding="utf-8")
        return path


class OwedSetTests(RecordBase):
    """Owed sets over the planted `/session_audit` registry (`lens.AGENTS` points at it): without a roster,
    `candidate` owes only the lenses that always run; a roster adds its own candidate mandates."""

    def setUp(self):
        super().setUp()
        sys.path.insert(0, str(TOOLS))
        try:
            import lens
        finally:
            sys.path.remove(str(TOOLS))
        self.agents = self.claude / "commands" / "agents"
        (self.agents / "plan_check_agents.md").write_text("# Plan check agents\n", encoding="utf-8")
        saved = lens.AGENTS
        lens.AGENTS = self.agents
        self.addCleanup(setattr, lens, "AGENTS", saved)
        self.sweep = self.seat("sa-architecture-sweep", ("architecture-sweep",), tier="architect")
        self.code = self.seat("sa-fixture-code", ("cq.C", "cq.D"))

    def inline(self, mandate, path="src/a.cs"):
        return self.row(mandate, id="inline1:" + mandate, reviewer="inline", files={path: self.blob(path)})

    def owed_pairs(self, *files, mandates="candidate", lenses=(), env=None):
        """`uncovered` over `mandates`, with each lens name in `lenses` added (a lens expands to its mandates)."""
        named = ",".join([mandates, *lenses])
        return self.pairs(self.run_tool("uncovered", "--files", *(files or ("src/a.cs",)), "--mandates", named,
                                        extra_env=env))

    def test_without_a_roster_candidate_owes_no_conditional_pair(self):
        self.plant_rows(self.inline("cq.C"), self.inline("cq.D"))
        self.assertEqual(self.owed_pairs(), [])
        self.plant_rows(self.inline("cq.D"))
        self.assertEqual(self.owed_pairs(), [self.pair("cq.C")])

    def test_naming_the_sweep_lens_owes_the_sweep_and_the_unconditional_floor(self):
        self.plant_rows(self.inline("cq.C"))
        self.assertEqual(sorted(self.owed_pairs(lenses=["sa-architecture-sweep"])),
                         sorted([self.pair("architecture-sweep"), self.pair("cq.D")]))
        self.assertEqual([s["key"] for s in self.kept(self.plan([self.sweep]))["roster"]], ["sa-architecture-sweep"])

    def test_candidate_without_the_sweep_lens_owes_no_sweep_pair(self):
        self.plant_rows(self.inline("cq.D"))
        self.assertEqual(self.owed_pairs(lenses=["sa-fixture-code"]), [self.pair("cq.C")])

    def test_the_override_names_the_candidate_set(self):
        env = {"HARNESS_REVIEW_CANDIDATE_KEYS": "cq.C"}
        self.assertEqual(self.owed_pairs(env=env), [self.pair("cq.C")])

    def test_a_lens_whose_labels_include_conditional_is_conditional(self):
        (self.agents / "session_audit_agents.md").write_text(
            SA_AGENTS.replace("admission: conditional", "admission: triggered, conditional"), encoding="utf-8")
        self.plant_rows(self.inline("cq.C"), self.inline("cq.D"))
        self.assertEqual(self.owed_pairs(), [])

    def test_keys_check_reports_each_admission_disagreement(self):
        depth = self.claude / "skills" / "_brainstorm_shared" / "execution_depth.md"
        absent = self.run_tool("keys", "--check")
        self.assertEqual(absent.returncode, 0, absent.stderr.decode())
        self.assertIn(str(depth), absent.stderr.decode())
        depth.parent.mkdir(parents=True, exist_ok=True)
        table = ("# Execution depth\n\n### Mandate admission\n\n| Command | Conditional mandate or mode | Admitted when |\n"
                 "|---|---|---|\n%s| `/session_audit` and the review commands | the checklists | not doc-only |\n\n"
                 "### Entry routing\n\n| `/session_audit` | `sa-fixture-code` | elsewhere |\n")
        sweep_row = "| `/session_audit` | `sa-architecture-sweep` | open design |\n"
        depth.write_text(table % sweep_row, encoding="utf-8")
        agreed = self.run_tool("keys", "--check")
        self.assertEqual(agreed.returncode, 0, agreed.stderr.decode())
        registry = self.agents / "session_audit_agents.md"
        cases = (("a conditional lens with no row", table % "", SA_AGENTS, "sa-architecture-sweep"),
                 ("a row naming a lens without the label",
                  table % (sweep_row + "| `/session_audit` | `sa-fixture-code` | always |\n"), SA_AGENTS,
                  "sa-fixture-code"),
                 ("a CONDITIONAL heading without the label", table % sweep_row,
                  SA_AGENTS.replace("(code) — fixture lens", "(code) — CONDITIONAL"), "sa-fixture-code"))
        for name, doc, agents, lens_key in cases:
            with self.subTest(name):
                depth.write_text(doc, encoding="utf-8")
                registry.write_text(agents, encoding="utf-8")
                found = self.run_tool("keys", "--check")
                self.assertEqual(found.returncode, 1, found.stderr.decode())
                self.assertIn(lens_key, found.stderr.decode())

    def test_a_deleted_path_prints_no_pair_and_says_it_is_absent(self):
        result = self.run_tool("uncovered", "--files", "src/gone.cs", "src/a.cs", "--mandates", "cq.C")
        self.assertEqual(self.pairs(result), [self.pair("cq.C")])
        absent = [line for line in result.stderr.decode().splitlines() if "src/gone.cs" in line]
        self.assertEqual(len(absent), 1, result.stderr.decode())

    def test_a_pair_covered_at_an_earlier_blob_prints_that_blob(self):
        old = self.blob("src/a.cs")
        self._write("src/b.cs", "b\n")
        self._commit("C")
        self.plant_rows(self.row("cq.C"))
        self._write("src/a.cs", "edited\n")
        self._commit("D")
        self.assertEqual(self.pairs(self.uncovered(("src/a.cs", "src/b.cs"), "cq.C")),
                         [self.pair("cq.C") + "\tafter:" + old, self.pair("cq.C", "src/b.cs")])

    def test_units_lists_each_task_and_task_less_run_with_its_files(self):
        for rel in ("src/b.cs", "src/c.cs", "src/d.cs", "src/e.cs"):
            self._write(rel, "x\n")
        self.plant_rows(self.row("cq.C", id="runA:seat:cq.C", task="t1", files={"src/a.cs": "1" * 40}),
                        self.row("cq.D", id="runB:seat:cq.D", task="t1", files={"src/b.cs": "2" * 40}),
                        self.row("cq.C", id="runC:seat:cq.C", files={"src/c.cs": "3" * 40}),
                        self.row("cq.C", id="inline9:cq.C", reviewer="inline", files={"src/d.cs": "4" * 40}),
                        self.row("cq.C", id="runD:seat:cq.C", subject="session:s2", files={"src/e.cs": "5" * 40}))
        result = self.run_tool("rows", "--subject", "session:s1", "--units")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.decode().splitlines(), ["run:runC\tsrc/c.cs", "task:t1\tsrc/a.cs,src/b.cs"])

    def test_units_drops_a_file_absent_from_the_worktree(self):
        self._write("src/kept.cs", "k\n")
        self.plant_rows(self.row("cq.C", id="runM:seat:cq.C", files={"src/kept.cs": "1" * 40, "src/moved.cs": "2" * 40}),
                        self.row("cq.C", id="runG:seat:cq.C", files={"src/gone.cs": "3" * 40}))
        result = self.run_tool("rows", "--subject", "session:s1", "--units")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.decode().splitlines(), ["run:runM\tsrc/kept.cs"])

    def test_a_recorded_sweep_seat_covers_its_named_file_until_an_edit_makes_it_a_later_round(self):
        self._write("src/b.cs", "b\n")
        self._commit("C")
        old = self.blob("src/a.cs")
        coverage = {"label": "sa-architecture-sweep", "mandates": ["architecture-sweep"], "uncoveredMandates": [],
                    "status": "completed", "valid": 0, "gaps": [], "tier": "architect", "effort": "high",
                    "checked": {"toolsUsed": ["Read:src/a.cs"], "stoppedAt": "exhausted-leads"}}
        prepared = self.save({"counts": {}, "sources": [], "coverage": [coverage]}, "prepared.json")
        recorded = self.record("--sidecar-result", str(prepared), "--files", "src/a.cs", "src/b.cs",
                               "--roster", str(self.roster(self.sweep)))
        self.assertEqual(recorded.returncode, 0, recorded.stderr.decode())
        files = ("src/a.cs", "src/b.cs")
        self.assertEqual(self.owed_pairs(*files, mandates="architecture-sweep"),
                         [self.pair("architecture-sweep", "src/b.cs")])
        self._write("src/a.cs", "edited\n")
        self.assertEqual(self.owed_pairs(*files, mandates="architecture-sweep"),
                         [self.pair("architecture-sweep") + "\tafter:" + old,
                          self.pair("architecture-sweep", "src/b.cs")])


class LedgerPathInSubmoduleTests(unittest.TestCase):
    def test_a_submodule_checkout_is_refused_rather_than_given_a_dead_path(self):
        module = load_module(TOOL)
        base = Path(tempfile.mkdtemp(prefix="rl_submodule_"))
        self.addCleanup(shutil.rmtree, base, True)
        git = ["git", "-c", "protocol.file.allow=always", "-c", "user.name=t", "-c", "user.email=t@t"]
        for name in ("lib", "app"):
            subprocess.run(["git", "init", "-q", "-b", "main", str(base / name)], check=True)
            subprocess.run(git + ["-C", str(base / name), "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        subprocess.run(git + ["-C", str(base / "app"), "submodule", "add", "-q", str(base / "lib"), "lib"], check=True)
        with patch.dict(os.environ, {"HARNESS_REVIEW_LEDGER": ""}):
            with self.assertRaises(module.ToolError) as caught:
                module.ledger_path(base / "app" / "lib")
        self.assertIn("submodule", str(caught.exception))


class WorktreeBlobTests(unittest.TestCase):
    """A path under a linked worktree of the main repo hashes from that worktree's own commits at the snapshot."""

    GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]

    def sh(self, cwd, *args):
        done = subprocess.run(self.GIT + list(args), cwd=cwd, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rl_worktree_"))
        self.main = self.tmp / "main"
        self.main.mkdir()
        self.sh(self.main, "init", "-q", "-b", "main")
        (self.main / "a.txt").write_text("main\n", encoding="utf-8")
        self.sh(self.main, "add", "-A")
        self.sh(self.main, "commit", "-q", "-m", "M")
        self.wt = self.main / ".claude" / "worktrees" / "sub"
        self.sh(self.main, "worktree", "add", "-q", "-b", "sub", str(self.wt))
        (self.wt / "f.cs").write_text("worktree\n", encoding="utf-8")
        self.sh(self.wt, "add", "-A")
        self.sh(self.wt, "commit", "-q", "-m", "W")
        self.tip = self.sh(self.wt, "rev-parse", "HEAD")
        self.blob = self.sh(self.wt, "rev-parse", "HEAD:f.cs")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_worktree_file_hashes_at_the_snapshot_commit(self):
        ctx = load_module(TOOL).Ctx(self.main, snapshot=self.tip)
        self.assertEqual(ctx.hash_files([".claude/worktrees/sub/f.cs"])[".claude/worktrees/sub/f.cs"], self.blob)

    def test_a_worktree_file_absent_at_the_snapshot_has_no_blob(self):
        ctx = load_module(TOOL).Ctx(self.main, snapshot=self.tip)
        self.assertIsNone(ctx.hash_files([".claude/worktrees/sub/gone.cs"])[".claude/worktrees/sub/gone.cs"])


    def test_worktree_files_hash_in_one_cat_file_call_per_worktree(self):
        (self.wt / "g.cs").write_text("second\n", encoding="utf-8")
        self.sh(self.wt, "add", "-A")
        self.sh(self.wt, "commit", "-q", "-m", "W2")
        tip = self.sh(self.wt, "rev-parse", "HEAD")
        module = load_module(TOOL)
        calls = []
        real = module.review_snapshot._git

        def spy(args, cwd=None, input=None):
            if args[:1] == ["ls-tree"]:
                calls.append(str(cwd))
            return real(args, cwd=cwd, input=input)

        ctx = module.Ctx(self.main, snapshot=tip)
        with patch.object(module.review_snapshot, "_git", spy):
            got = ctx.hash_files([".claude/worktrees/sub/f.cs", ".claude/worktrees/sub/g.cs"])
        self.assertEqual(got[".claude/worktrees/sub/f.cs"], self.blob)
        self.assertIsNotNone(got[".claude/worktrees/sub/g.cs"])
        self.assertEqual(len(calls), 1, calls)

    def test_a_main_rooted_key_finds_the_row_a_worktree_subject_recorded(self):
        module = load_module(TOOL)
        key = ".claude/worktrees/sub/f.cs"
        row = {"mandate": "cq.C", "outcome": "clean", "ruleHash": "r", "files": {"f.cs": self.blob}}
        with patch.object(module, "rule_hash", return_value="r"):
            ledger = module.Ledger([row], {"cq.C": {"interaction": False}})
            self.assertIs(ledger.covered("cq.C", key, self.blob), row)
            self.assertIsNone(ledger.covered("cq.C", key, "0" * 40))
            self.assertIsNone(ledger.covered("cq.C", ".claude/worktrees/sub/other.cs", self.blob))

    def test_a_row_stores_a_main_rooted_worktree_path_without_its_prefix(self):
        module = load_module(TOOL)
        key = ".claude/worktrees/sub/f.cs"
        row = module._row({}, "cq.C", "r", "clean", {key: self.blob, "a.txt": "b" * 40}, 2)
        self.assertEqual(row["files"], {"f.cs": self.blob, "a.txt": "b" * 40})
        self.assertEqual(row["unread"], 0)
        with patch.object(module, "rule_hash", return_value="r"):
            ledger = module.Ledger([row], {"cq.C": {"interaction": False}})
            self.assertIs(ledger.covered("cq.C", key, self.blob), row)

    def test_worktree_split_names_the_worktree_root_and_the_rest_of_a_main_rooted_path(self):
        module = load_module(TOOL)
        self.assertEqual(module.worktree_split(".claude/worktrees/sub/f.cs"), (".claude/worktrees/sub", "f.cs"))
        self.assertEqual(module.worktree_split(".claude/worktrees/sub/a/b.cs"), (".claude/worktrees/sub", "a/b.cs"))
        self.assertIsNone(module.worktree_split(".claude/worktrees/sub"))
        self.assertIsNone(module.worktree_split("src/a.cs"))


class FilesFromTests(RecordBase):
    """`--files-from <file>` names the same paths as `--files`: one per line, CRLF or LF, blank lines skipped."""
    PATHS = ["src/a.cs", "src/b.cs"]

    def setUp(self):
        super().setUp()
        self._write("src/b.cs", "two\n")
        self._commit("C")
        self.list_file = self.root / "files.txt"
        self.list_file.write_bytes("\r\n\r\n".join(self.PATHS).encode("utf-8") + b"\r\n")

    def assertSameOutcome(self, by_flag, by_file):
        self.assertEqual((by_file.returncode, by_file.stdout, by_file.stderr),
                         (by_flag.returncode, by_flag.stdout, by_flag.stderr))

    def test_uncovered_reads_the_same_list(self):
        by_flag = self.run_tool("uncovered", "--files", *self.PATHS, "--mandates", "cq.C")
        by_file = self.run_tool("uncovered", "--files-from", str(self.list_file), "--mandates", "cq.C")
        self.assertSameOutcome(by_flag, by_file)
        self.assertIn("src/b.cs", by_file.stdout.decode())

    def test_uncovered_894_paths_from_a_list_file_match_the_flag_form(self):
        paths = ["gone/dir%d/file%d.cs" % (i // 30, i) for i in range(894)]
        listing = self.root / "894.txt"
        listing.write_text("\n".join(paths) + "\n", encoding="utf-8")
        by_flag = self.run_tool("uncovered", "--files", *paths, "--mandates", "cq.C")
        by_file = self.run_tool("uncovered", "--files-from", str(listing), "--mandates", "cq.C")
        self.assertSameOutcome(by_flag, by_file)
        self.assertEqual(len([l for l in by_file.stderr.decode().splitlines() if "gone/dir" in l]), 894)

    def test_uncovered_needs_files_or_files_from(self):
        result = self.run_tool("uncovered", "--mandates", "cq.C")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--files-from", result.stderr.decode())

    def test_missing_list_file_exits_2_naming_it(self):
        missing = self.root / "nope.txt"
        result = self.run_tool("uncovered", "--files-from", str(missing), "--mandates", "cq.C")
        self.assertEqual(result.returncode, 2)
        self.assertIn("nope.txt", result.stderr.decode())

    def test_plan_reads_the_same_list(self):
        roster = [self.seat("seat-code-reviewer", ("cq.C",))]
        by_flag = self.plan(roster, files=self.PATHS)
        by_file = self.plan(roster, "--files-from", str(self.list_file), files=())

        self.assertEqual((by_file.returncode, by_file.stderr), (by_flag.returncode, by_flag.stderr))
        self.assertEqual(self.kept(by_file), self.kept(by_flag))

    def test_record_files_from_records_the_same_files(self):
        base = ("--inline", "check", "--mandate", "cq.C", "--outcome", "clean")
        flagged = self.record(*base, "--files", *self.PATHS)
        by_flag = [row["files"] for row in self.rows()]
        self.reset_ledger()
        by_file = self.record(*base, "--files-from", str(self.list_file))
        self.assertEqual(by_file.returncode, flagged.returncode, by_file.stderr.decode())
        self.assertTrue(by_flag)
        self.assertEqual([row["files"] for row in self.rows()], by_flag)


class PlantedReadParityTests(LedgerFixture):
    """Each in-process plant of `planted_reads` answers as the real read does, on a repository real git built: a plant
    that drifts from git would turn every case that relies on it into a claim about the plant."""
    live_reads = True
    GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false"]
    PLANTED = ["HEAD", "main", "feat", "refs/heads/main", "origin/main", "v1", "main^{commit}", "HEAD^", "HEAD^1", "HEAD^2",
               "HEAD^3", "HEAD^{blob}", "HEAD:./a/b.txt", "HEAD^:./a/b.txt", "HEAD^2:./c.txt", "HEAD:./a", "HEAD:./nope",
               "HEAD:./a/nope", "HEAD:./a/b.txt/x", "nope", "f" * 40]
    FALL_THROUGH = ["HEAD~1", "HEAD^{commit}^2", "HEAD^{tree}", "av1", "abcdef1", "HEAD:a/b.txt"]

    reader = None

    def sh(self, *args, cwd=None):
        done = subprocess.run(self.GIT + list(args), cwd=cwd or self.repo, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def setUp(self):
        super().setUp()
        for rel, text in (("a/b.txt", "b\n"), ("c.txt", "caf\u00e9\n"), ("empty.txt", "")):
            self._write(rel, text)
        self.sh("add", "-A")
        self.sh("commit", "-q", "-m", "real")
        self.sh("checkout", "-q", "-b", "feat")
        self._write("c.txt", "feat\n")
        self.sh("commit", "-q", "-am", "feat")
        self.sh("checkout", "-q", "main")
        self._write("a/b.txt", "main\n")
        self.sh("commit", "-q", "-am", "main")
        self.sh("merge", "-q", "--no-ff", "-m", "merge", "feat")
        self.sh("tag", "v1")
        self.sh("tag", "-a", "-m", "annotated", "av1")
        self.sh("update-ref", "refs/remotes/origin/main", "HEAD")
        self.module = load_module(TOOL)
        self.snapshot = self.module.review_snapshot

    def real(self, verb, name):
        if self.reader is None:
            self.reader = self.snapshot._Objects(self.repo)
            self.addCleanup(self.reader.close)
        return type(self.reader).ask(self.reader, verb, name)

    def test_an_object_question_is_answered_as_git_answers_it(self):
        planted = Planted(self.repo)
        blob = self.sh("rev-parse", "HEAD:./c.txt")
        for verb in ("info", "contents"):
            for name in self.PLANTED + [self.sh("rev-parse", "HEAD"), blob, blob + "^{blob}", blob + "^{commit}"]:
                with self.subTest(verb=verb, name=name):
                    self.assertEqual(planted.ask(verb, name), self.real(verb, name))

    def test_a_form_the_plant_does_not_understand_falls_through_to_real_git(self):
        planted = Planted(self.repo)
        for name in self.FALL_THROUGH:
            with self.subTest(name=name), self.assertRaises(NotPlanted):
                planted.ask("info", name)

    def test_the_layout_and_the_hash_match_the_real_reads(self):
        module, snapshot = self.module, self.snapshot
        _overrides, snap_overrides, object_overrides, _ask = planted_reads(module)
        real_layout = snapshot.layout(self.repo)
        self.assertEqual([os.path.normcase(part) for part in snap_overrides["layout"](self.repo)],
                         [os.path.normcase(part) for part in real_layout])
        paths = ["a/b.txt", "c.txt", "empty.txt"]
        self.assertEqual(object_overrides["store_paths"](self.repo, paths),
                         snapshot._git_objects.store_paths(self.repo, paths))
        (self.repo / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")  # the real read applies the machine's clean filter
        self.assertEqual(object_overrides["store_paths"](self.repo, ["crlf.txt"]),
                         snapshot._git_objects.store_paths(self.repo, ["crlf.txt"]))
        self.assertEqual(object_overrides["store_paths"](self.repo, ["crlf.txt"], raw=True),
                         snapshot._git_objects.store_paths(self.repo, ["crlf.txt"], raw=True))

    def test_the_rigor_of_a_working_tree_is_read_from_its_status_and_the_project_defaults(self):
        self.assertEqual(self.module._rigor(None, self.repo), "normal")
        defaults = self.repo / ".claude" / "skills" / "project_subsystems" / "adaptation.json"
        defaults.parent.mkdir(parents=True)
        defaults.write_text(json.dumps({"rigor_defaults": {"sensitive": {"level": "thorough", "paths": ["src/*"]}}}),
                            encoding="utf-8")
        (self.repo / "src" / "x.cs").write_text("x\n", encoding="utf-8")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            self.assertEqual(self.module._rigor(None, self.repo), "thorough")


class LedgerRedesignTests(RecordBase):
    """The review ledger's whole coverage rule: a pair (one mandate on one file) is covered when some row has that
    mandate, those exact file bytes, the rule text in force and a covering outcome; and the rows that make it so."""
    HAIKU = "claude-haiku-5-5"
    OPUS = "claude-opus-5-5"

    def setUp(self):
        super().setUp()
        sys.path.insert(0, str(TOOLS))
        try:
            import lens
        finally:
            sys.path.remove(str(TOOLS))
        saved = lens.AGENTS
        lens.AGENTS = self.claude / "commands" / "agents"
        self.addCleanup(setattr, lens, "AGENTS", saved)

    def uncovered_plain(self, mandates="cq.C", files=("src/a.cs",)):
        return self.run_tool("uncovered", "--files", *files, "--mandates", mandates)

    def seat_return(self, targets, mandates=("cq.C",), model=None, tier="executor", outcomes=None):
        coverage = {"label": "sa-seat", "mandates": list(mandates), "uncoveredMandates": [], "status": "completed",
                    "valid": 0, "gaps": [], "tier": tier, "effort": "high",
                    "checked": {"toolsUsed": list(targets), "stoppedAt": "exhausted-leads"}}
        if outcomes:
            coverage["checked"]["mandates"] = outcomes
        if model:
            coverage.update(model=model, modelObserved=True)
        return self.save({"counts": {}, "sources": [], "coverage": [coverage]}, "prepared.json")

    def record_seat(self, prepared, files, mandates=("cq.C",)):
        roster = self.roster(self.seat("sa-seat", mandates))
        return self.record("--sidecar-result", str(prepared), "--files", *files, "--roster", str(roster))

    def blob_of(self, data):
        return Repo.blob_sha(data)

    def test_r1_a_row_at_lower_effort_and_rigor_with_an_unreachable_head_covers_the_same_bytes(self):
        self.plant_rows(self.row(effort="medium", rigor="normal", head="a" * 40))
        self.assertEqual(self.pairs(self.uncovered_plain()), [])

    def test_r2_a_seat_that_read_two_of_five_files_writes_one_row(self):
        names = ["src/a.cs"] + ["src/%s.cs" % letter for letter in "bcde"]
        for name in names[1:]:
            self._write(name, name + "\n")
        self._commit("more files")
        result = self.record_seat(self.seat_return(["Read:src/a.cs", "Read:src/b.cs"]), names)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual([(r["id"].endswith("#unengaged"), r["outcome"], sorted(r["files"]), r.get("unread"))
                          for r in self.rows()], [(False, "clean", ["src/a.cs", "src/b.cs"], 3)])

    def test_r3_a_clean_claim_that_read_nothing_writes_one_incomplete_row_with_no_files(self):
        result = self.record_seat(self.seat_return([]), ["src/a.cs"])
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual([(r["id"].endswith("#unengaged"), r["outcome"], r["files"], r.get("unread"))
                          for r in self.rows()], [(False, "incomplete", {}, 1)])

    def fold_args(self, base):
        return ("--inline", "fold", "--mandate", "cq.C", "--outcome", "clean", "--files", "src/a.cs",
                "--from", str(self.save({"src/a.cs": base}, "from.json")))

    def test_r4_a_fold_from_a_base_nobody_covered_is_refused_and_writes_nothing(self):
        self._write("src/a.cs", "folded\n")
        result = self.record(*self.fold_args(self.blob_of(b"never reviewed\n")))
        self.assertEqual(result.returncode, 2, result.stderr.decode())
        self.assertEqual(self.rows(), [])

    def test_r5_a_fold_row_still_covers_after_its_base_row_is_gone(self):
        old = self.blob_of(b"before the fold\n")
        self.plant_rows(self.row(reviewer="inline:fold", **{"from": {"src/a.cs": old}}))
        self.assertEqual(self.pairs(self.uncovered_plain()), [])

    def test_r6_a_later_round_panel_row_carries_no_from_and_read_blob_returns_its_blob(self):
        self.plant_rows(self.row())
        self._write("src/a.cs", "reviewed again\n")
        result = self.record_seat(self.seat_return(["Read:src/a.cs"]), ["src/a.cs"])
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertNotIn("from", self.rows()[-1])
        with patch.dict(os.environ, self.env()):
            ledger = load_module(TOOL).open_ledger(self.repo)
            self.assertEqual(ledger.read_blob("src/a.cs", ["cq.C"]), self.blob("src/a.cs"))

    def test_r7_a_supplementary_seat_row_is_stamped_and_covers_only_beside_a_qualified_row(self):
        self.plant_registry(self.HAIKU)
        prepared = self.seat_return(["Read:src/a.cs"], model=self.HAIKU, tier="architect")
        self.assertEqual(self.record_seat(prepared, ["src/a.cs"]).returncode, 0)
        self.assertIs(self.rows()[-1].get("supplementary"), True)
        self.assertEqual(self.pairs(self.uncovered_plain()), [self.pair()])
        self.plant_rows(*self.rows(), self.row(model=self.OPUS, tier="architect", id="qual"))
        self.assertEqual(self.pairs(self.uncovered_plain()), [])

    def test_r8_an_interaction_mandate_is_owed_even_when_a_matching_row_exists(self):
        self.r.set_upstream(self.head())
        self.plant_rows(self.row("api-consume", reviewer="inline:session_audit"))
        self.assertEqual(self.pairs(self.uncovered_plain("api-consume")), [self.pair("api-consume")])

    def test_r9_uncovered_expands_a_lens_name_and_refuses_an_unknown_one_by_name(self):
        expanded = self.uncovered_plain("sa-fixture-code")
        self.assertEqual(sorted(self.pairs(expanded)), [self.pair("cq.C"), self.pair("cq.D")])
        refused = self.uncovered_plain("sa-no-such-lens")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("sa-no-such-lens", refused.stderr.decode())

    def test_r10_a_delta_artifact_is_refused_once_the_file_changed_after_it_was_made(self):
        base = self.blob("src/a.cs")
        self.plant_rows(self.row())
        self._write("src/a.cs", "two\n")
        delta = {"src/a.cs": {"base": base, "current": self.blob("src/a.cs"), "hunks": [{"id": "h1"}]}}
        args = ("--inline", "session_audit", "--mandate", "cq.C", "--outcome", "clean", "--files", "src/a.cs",
                "--from", str(self.save(delta, "delta.json")))
        accepted = self.record(*args)
        self.assertEqual(accepted.returncode, 0, accepted.stderr.decode())
        self.assertEqual(self.rows()[-1]["from"], {"src/a.cs": base})
        written = len(self.rows())
        self._write("src/a.cs", "three\n")
        stale = self.record(*args)
        self.assertEqual(stale.returncode, 2, stale.stderr.decode())
        self.assertEqual(len(self.rows()), written)

    def test_r11_an_unreadable_escape_log_leaves_coverage_standing(self):
        self.plant_rows(self.row())
        self.escape_log.write_text("{not json\n", encoding="utf-8")
        self.assertEqual(self.pairs(self.uncovered_plain()), [])

    def test_an_edited_file_is_owed(self):
        old = self.blob("src/a.cs")
        self.plant_rows(self.row())
        self._write("src/a.cs", "edited\n")
        self.assertEqual(self.pairs(self.uncovered_plain()), [self.pair() + "\tafter:" + old])

    def test_a_changed_rule_text_is_owed(self):
        self.plant_rows(self.row(ruleHash="sha256:" + "0" * 64))
        self.assertEqual(self.pairs(self.uncovered_plain()), [self.pair()])

    def test_a_corrupt_ledger_line_is_skipped_and_never_covers(self):
        self.plant_rows(self.row(reviewer="inline:check"), raw=["{broken"])
        self.assertEqual(self.pairs(self.uncovered_plain()), [])
        self.plant_rows(raw=["{broken"])
        self.assertEqual(self.pairs(self.uncovered_plain()), [self.pair()])

    def test_an_unreadable_ledger_is_never_read_as_covered(self):
        self.ledger.mkdir(parents=True)
        result = self.uncovered_plain()
        self.assertTrue(result.returncode == 2 or self.pair() in result.stdout.decode())

    def test_a_row_in_the_pre_redesign_shape_still_covers(self):
        fixture = json.loads((Path(__file__).resolve().parent / "fixtures" / "review_ledger_old_row.json")
                             .read_text(encoding="utf-8"))
        row = dict(fixture, head=self.head(), mergeBase=self.head(), mandate="cq.C", ruleHash=self.rule_hash("cq.C"),
                   seatMandates=["cq.C"], files={"src/a.cs": self.blob("src/a.cs")}, id="review:pc-seat:cq.C")
        self.plant_rows(row)
        self.assertEqual(self.pairs(self.uncovered_plain()), [])


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _case_pool import run_sharded
    sys.exit(run_sharded(__file__))
