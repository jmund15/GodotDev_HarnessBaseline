"""A planted `.claude` tree and the shared fixture helpers of the reference-reach proofs (`test_reach_*.py`).

`Plant` builds a git repository holding two gated skills, a skill with a declaring reference, one reference that
declares nothing, and a harness file to edit, beside a private hook-state directory. `run_hook` drives a real hook
entry with that environment, in process unless a case asks for a spawn. Not named `test_*.py`: the runner discovers
proofs by that pattern.
"""
import importlib.util
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(os.path.dirname(HERE), "hooks")
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
for _path in (HERE, HOOKS, TOOLS):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from _transport_fixture import hook_env  # noqa: E402

SKILL = "---\nname: %s\ndescription: planted\n---\n\n# %s\n\nBody of %s.\n"
REFERENCE = "---\ndecision: %s\nreach:\n%s---\n\n# %s\n\n%s\n"
IQ_UNIT = "UNITBODY-IQ-HOOKS"
ORCH_UNIT = "UNITBODY-ORCH-ROWS"


def reference(decision, reach, title, body):
    """A reference file: frontmatter declaring `reach` (a list of `(kind, value)`), then a heading and `body`."""
    keys = "".join("  - %s: %s\n" % pair for pair in reach)
    return REFERENCE % (decision, keys, title, body)


class Plant:
    """One planted checkout. `hook_state` is its private state directory; `sid` a fresh session id."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="reach_plant_").replace("\\", "/")
        self.hook_state = os.path.join(self.root, "_state")
        subprocess.run(["git", "init", "-q", self.root], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        for name in ("instruction_quality", "orchestration", "plain_skill"):
            self.write(".claude/skills/%s/SKILL.md" % name, SKILL % (name, name, name))
        self.write(".claude/skills/instruction_quality/reference/hooks.md",
                   reference("What a hook edit must hold", [("companion", "instruction_quality")], "Hooks", IQ_UNIT))
        self.write(".claude/skills/instruction_quality/reference/principles.md", "# Principles\n\nNO-REACH-BODY\n")
        self.write(".claude/skills/orchestration/reference/rows.md",
                   reference("Which rows a job lists", [("companion", "orchestration")], "Rows", ORCH_UNIT))
        self.write(".claude/rules/planted_rule.md", "# Planted rule\n\nText.\n")
        self.sid = str(uuid.uuid4())  # state files key on the first 8 characters

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return path

    def path(self, rel):
        return os.path.join(self.root, rel).replace("\\", "/")

    def env(self, **extra):
        """A child environment of a main session: the sidecar-child signal is dropped unless `extra` sets it."""
        env = hook_env(HARNESS_HOOK_STATE_DIR=self.hook_state, CLAUDE_PROJECT_DIR=self.root,
                       CC_CACHESTAT_DIR=self.hook_state)
        env.pop("CLAUDE_CODE_SIDECAR_PROMPT_FILE", None)
        env.update(extra)
        return env

    def use(self):
        """Point this process at the plant (state directory and project) as a main session, as `env` does a child, for a
        proof that calls the units in process."""
        os.environ["HARNESS_HOOK_STATE_DIR"] = self.hook_state
        os.environ["CLAUDE_PROJECT_DIR"] = self.root
        os.environ.pop("CLAUDE_CODE_SIDECAR_PROMPT_FILE", None)

    def payload(self, tool, tool_input, **extra):
        return dict({"session_id": self.sid, "cwd": self.root, "tool_name": tool, "tool_input": tool_input}, **extra)

    def run_hook_text(self, script, payload, spawn=False, **env_extra):
        """`(exit code, stdout, stderr)` of `hooks/<script>` on `payload` in this plant's environment: its `main()` in
        this process (`_hook_call.call`, which imports it fresh), or with `spawn` a `python3 hooks/<script>` process,
        for the one case per hook whose subject is that the entry imports and runs from its registered command."""
        path = os.path.join(HOOKS, script)
        if spawn:
            done = subprocess.run([sys.executable, path], env=self.env(**env_extra), input=json.dumps(payload),
                                  capture_output=True, text=True, encoding="utf-8")
            return done.returncode, done.stdout, done.stderr
        from _hook_call import call
        code, stdout, stderr, _output = call(path, payload, env=self.env(**env_extra))
        return code, stdout, stderr

    def run_hook(self, script, payload, spawn=False, **env_extra):
        """`(exit code, parsed hookSpecificOutput, stderr)` of `run_hook_text`."""
        code, stdout, stderr = self.run_hook_text(script, payload, spawn, **env_extra)
        out = {}
        if stdout.strip():
            try:
                parsed = json.loads(stdout)
                out = parsed.get("hookSpecificOutput", {}) if isinstance(parsed, dict) else {}
            except ValueError:
                out = {"raw": stdout}
        return code, out, stderr

    def skill_call(self, name, **extra):
        return self.payload("Skill", {"skill": name}, **extra)

    def transcript_after_compaction(self, skills):
        """A transcript the way the client writes it after a compaction: the boundary, summary and request blob rows
        of a captured session, then an `invoked_skills` attachment holding each named skill's current body whole.
        The boundary is stamped a minute ahead so it falls after the SessionStart(compact) clear."""
        rows = {}
        with open(os.path.join(HERE, "fixtures", "compaction_state", "rows.jsonl"), encoding="utf-8") as fh:
            for line in fh:
                item = json.loads(line)
                rows[item["label"]] = item["row"]
        stamp = datetime.fromtimestamp(time.time() + 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        attached = []
        for name in skills:
            with open(self.path(".claude/skills/%s/SKILL.md" % name), encoding="utf-8") as fh:
                text = fh.read()
            body = text.split("\n---\n", 1)[1].lstrip("\n")
            attached.append({"name": name, "path": "projectSettings:" + name,
                             "content": "Base directory for this skill: %s\n\n%s" % (self.path(".claude/skills/" + name), body)})
        attachment = {"parentUuid": "00000000-0000-4000-8000-000000000000", "isSidechain": False, "type": "attachment",
                      "attachment": {"type": "invoked_skills", "skills": attached}}
        sequence = [dict(rows["boundary_manual"], timestamp=stamp), rows["compact_summary"],
                    rows["api_request_blob"], attachment]
        path = os.path.join(self.root, "_transcript.jsonl")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for item in sequence:
                fh.write(json.dumps(item, separators=(",", ":")) + "\n")
        return path.replace("\\", "/")


# --- the carry plant: orchestration references keyed to a written jobs file --------------------------------------

REFS = ".claude/skills/orchestration/reference/"
JOBS = ".claude/scratch/x/jobs.json"
JOBS_TEXT = json.dumps([{"label": "a", "kind": "scout", "rows": {"m1": "high"}}])
BODY = 4000


def unit_names(count):
    return ["car_%s" % chr(ord("a") + i) for i in range(count)]


def carry_plant(count=3, body=BODY, key=("artifact", "rows")):
    """A planted checkout with `count` references keyed `key`, each unit about `body` characters, tokened `TOKEN-<name>`."""
    plant = Plant()
    for name in unit_names(count):
        text = "TOKEN-%s " % name + "x" * body
        plant.write(REFS + name + ".md", reference("Decision of " + name, [key], name, text))
    plant.write(JOBS, JOBS_TEXT)
    plant.use()
    return plant


def reach_modules():
    import _hook_state
    import _reach
    import post_edit_dispatch
    import reach_carry
    return _hook_state, _reach, post_edit_dispatch, reach_carry


def jobs_write(plant, sid=None, agent=""):
    return plant.payload("Write", {"file_path": plant.path(JOBS), "content": JOBS_TEXT}, **(
        {"session_id": sid} if sid else {}), **({"agent_id": agent} if agent else {}))


CHAIN = (("reach_carry", "emitter"), ("task_brief_facts", "emitter"))


def post_edit_context(plant, payload=None):
    """The additionalContext value one PostToolUse write event delivers."""
    _, _, post_edit_dispatch, _ = reach_modules()
    code, out, _err = post_edit_dispatch.dispatch(payload or jobs_write(plant), chain=CHAIN)
    assert code == 0
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def read_event_context(plant, **extra):
    """The additionalContext value one PostToolUse Read of an unrelated file delivers, through the real entry."""
    code, out, err = plant.run_hook("post_read_dispatch.py", plant.payload(
        "Read", {"file_path": plant.path(".claude/rules/planted_rule.md")}, **extra))
    assert code == 0, err
    return out.get("additionalContext", "")


def unit_tokens(text):
    return [name for name in unit_names(8) if "TOKEN-%s " % name in text]


def pending_units(plant, agent=""):
    hs, _, _, _ = reach_modules()
    return [entry["path"].rsplit("/", 1)[-1][:-3] for entry in hs.pending_state(plant.sid, agent)[0]]


def added_context(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def tight_plant(count=3):
    """A planted checkout whose first two units fill a value to within 20 characters, so any extra text overflows it."""
    from _hook_parts import CONTEXT_SEP, HOOK_TEXT_CAP
    plant = carry_plant(count, body=0)
    _, reach, _, _ = reach_modules()
    each = len(reach._unit(plant.root, reach.declared(plant.root)[0]).text)
    body = (HOOK_TEXT_CAP - 20 - len(CONTEXT_SEP)) // 2 - each
    for name in unit_names(count):
        plant.write(REFS + name + ".md", reference("Decision of " + name, [("artifact", "rows")], name,
                                                   "TOKEN-%s " % name + "x" * body))
    return plant


def fake_hook(name, output):
    import types
    module = types.ModuleType(name)
    module.__file__ = name + ".py"

    def main():
        sys.stdin.read()
        sys.stdout.write(json.dumps({"hookSpecificOutput": dict(output, hookEventName="PreToolUse")}))
        return 0
    module.main = main
    return module


class PendingWritesFail:
    """Makes `add_pending`'s locked update fail, as a lock timeout does, and nothing else."""

    def __enter__(self):
        import _hook_state
        self.module, self.real = _hook_state, _hook_state.update_json_locked

        def flaky(path, updater, *args, **kwargs):
            if "add_pending" in getattr(updater, "__qualname__", ""):
                return False, None
            return self.real(path, updater, *args, **kwargs)
        _hook_state.update_json_locked = flaky
        return self

    def __exit__(self, *exc):
        self.module.update_json_locked = self.real


class Counted:
    """Counts calls of `module.name` while it stays in place."""

    def __init__(self, module, name):
        self.module, self.name, self.real, self.calls = module, name, getattr(module, name), 0

    def __enter__(self):
        def spy(*args, **kwargs):
            self.calls += 1
            return self.real(*args, **kwargs)
        setattr(self.module, self.name, spy)
        return self

    def __exit__(self, *exc):
        setattr(self.module, self.name, self.real)


# --- planted faults -------------------------------------------------------------------------------------------------

class Broken:
    """`module.name` raises `OSError("planted fault")` while the context stays open."""

    def __init__(self, module, name):
        self.module, self.name, self.real = module, name, getattr(module, name)

    def __enter__(self):
        def broken(*args, **kwargs):
            raise OSError("planted fault")
        setattr(self.module, self.name, broken)
        return self

    def __exit__(self, *exc):
        setattr(self.module, self.name, self.real)


def fault_unspent(plant, agent=""):
    """True when the window's `reach_fault` mark was never spent (asking spends it, so ask last)."""
    import _hook_state
    return _hook_state.fire_once_since_compaction(plant.sid, "reach_fault" + _hook_state._agent_suffix(agent))


# --- calls through the real dispatchers -----------------------------------------------------------------------------

RULE = ".claude/rules/planted_rule.md"


def rule_edit(plant, **extra):
    return plant.payload("Edit", {"file_path": plant.path(RULE), "old_string": "Text.", "new_string": "More."}, **extra)


def marker_files(plant):
    found = []
    for base, _dirs, names in os.walk(plant.root):
        found += [os.path.join(base, n) for n in names if n == "workflow.results.json"]
    return found


def launch_workflow(plant, args, deny=False, **extra):
    """One Workflow launch through the real dispatcher with the observer as its last member."""
    import pre_workflow_dispatch as pwd
    import reach_carry

    class Deny:
        __name__, __file__ = "deny_stub", "deny_stub.py"

        def main(self):
            sys.stdin.read()
            sys.stdout.write(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "no"}}))
            return 0

    members = ((Deny(), ()), (reach_carry, ())) if deny else ((reach_carry, ()),)
    return pwd.dispatch(json.dumps(plant.payload("Workflow", {"scriptPath": ".claude/workflows/dispatch.js",
                                                              "args": args}, **extra)), members)


def post_launch_workflow(plant, args, **extra):
    """One Workflow PostToolUse through the real post dispatcher, whose artifact reader writes the results marker."""
    import post_edit_dispatch
    payload = plant.payload("Workflow", {"scriptPath": ".claude/workflows/dispatch.js", "args": args}, **extra)
    return post_edit_dispatch.dispatch(payload, chain=(("task_brief_facts", "emitter"),))


def planted_keys(tests_dir):
    """The `(kind, value)` keys the `test_reach_*.py` modules under `tests_dir` plant, read from each `PLANTED_KEYS`."""
    planted = set()
    for path in sorted(Path(tests_dir).glob("test_reach_*.py")):
        spec = importlib.util.spec_from_file_location("planted_" + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        planted.update(tuple(key) for key in getattr(module, "PLANTED_KEYS", ()))
    return planted


def project_paths(project):
    """Every tracked path of the checkout at `project`."""
    done = subprocess.run(["git", "-C", str(project), "ls-files", "-z"], capture_output=True, check=True)
    return [rel for rel in done.stdout.decode("utf-8").split("\0") if rel]
