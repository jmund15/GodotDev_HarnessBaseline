"""A planted `.claude` tree for the reference-reach proofs (`test_reach_injection.py`, `test_reach_observer.py`).

`Plant` builds a git repository holding two gated skills, a skill with a declaring reference, one reference that
declares nothing, and a harness file to edit, beside a private hook-state directory. `run_hook` drives a real hook
entry by subprocess with that environment. Not named `test_*.py`: the runner discovers proofs by that pattern.
"""
import json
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
        """Point this process at the plant (state directory and project), for a proof that calls the units in process."""
        os.environ["HARNESS_HOOK_STATE_DIR"] = self.hook_state
        os.environ["CLAUDE_PROJECT_DIR"] = self.root

    def payload(self, tool, tool_input, **extra):
        return dict({"session_id": self.sid, "cwd": self.root, "tool_name": tool, "tool_input": tool_input}, **extra)

    def run_hook(self, script, payload, **env_extra):
        """`(exit code, parsed hookSpecificOutput, stderr)` of `python3 hooks/<script>` on `payload`."""
        done = subprocess.run([sys.executable, os.path.join(HOOKS, script)], env=self.env(**env_extra),
                              input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                              encoding="utf-8")
        out = {}
        if done.stdout.strip():
            try:
                parsed = json.loads(done.stdout)
                out = parsed.get("hookSpecificOutput", {}) if isinstance(parsed, dict) else {}
            except ValueError:
                out = {"raw": done.stdout}
        return done.returncode, out, done.stderr

    def skill_call(self, name, **extra):
        return self.payload("Skill", {"skill": name}, **extra)

    def log_rows(self):
        path = os.path.join(self.hook_state, "reach_log.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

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
