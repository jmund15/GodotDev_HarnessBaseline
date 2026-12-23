#!/usr/bin/env python3
"""Re-runnable proof for hooks/pronoun_fact_report.py, the PostToolUse advisory that reports a gendered pronoun
an edit to a `.claude/` text file adds. It reports the fact (a word was added), never who the word refers to.

    python3 .claude/tests/test_pronoun_fact_report.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(CLAUDE, ".."))
HOOKS = os.path.join(CLAUDE, "hooks")
HOOK = os.path.join(HOOKS, "pronoun_fact_report.py")
DISPATCH = os.path.join(HOOKS, "post_edit_dispatch.py")
sys.path.insert(0, HERE)
import _settings_probe  # noqa: E402
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _hook_entry  # noqa: E402

SETTINGS = _settings_probe.settings_path(CLAUDE)


def load_hook():
    spec = importlib.util.spec_from_file_location("pronoun_fact_report_probe", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def edited(path, old, new, tool="Edit"):
    payload = {"hook_event_name": "PostToolUse", "tool_name": tool, "session_id": "pron0001",
               "tool_input": {"file_path": path, "old_string": old, "new_string": new},
               "tool_response": {"filePath": path}}
    return payload


def written(path, content, original):
    return {"hook_event_name": "PostToolUse", "tool_name": "Write", "session_id": "pron0001",
            "tool_input": {"file_path": path, "content": content},
            "tool_response": {"filePath": path, "type": "update", "originalFile": original}}


def spawn(payload, env):
    r = subprocess.run([sys.executable, DISPATCH], input=json.dumps(payload), capture_output=True,
                       text=True, env=env, encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "")


def context(out):
    if not out or out == "{}":
        return ""
    return (json.loads(out).get("hookSpecificOutput") or {}).get("additionalContext") or ""


def text(result):
    return (result or {}).get("context", "")


def main():
    cases = []
    if not os.path.isfile(HOOK):
        print("FAIL: hooks/pronoun_fact_report.py does not exist")
        return 1
    module = load_hook()
    md = os.path.join(ROOT, ".claude", "rules", "probe.md")

    added = module.process(edited(md, "The plan stands.", "The plan stands.\nHe rejected the plan."))
    cases.append(("an added 'He rejected' line reports", "He rejected the plan." in text(added)))
    cases.append(("the report names the edited file it flagged",
                  ".claude/rules/probe.md" in text(added)))

    cases.append(("an added 'they' does not report",
                  module.process(edited(md, "The plan stands.", "The plan stands.\nThey rejected the plan.")) is None))
    cases.append(("an unchanged 'he' beside an edited line does not report",
                  module.process(edited(md, "He kept it.\nold line", "He kept it.\nnew line")) is None))
    cases.append(("a line that only grows keeps its old 'he' and does not report",
                  module.process(edited(md, "He kept it.", "He kept it, and shipped.")) is None))
    cases.append(("a Write that retains an old 'he' line does not report",
                  module.process(written(md, "He kept it.\nnew line\n", "He kept it.\nold line\n")) is None))
    cases.append(("a Write that adds a 'she' line reports",
                  "She kept it." in text(module.process(written(md, "a\nShe kept it.\n", "a\n")))))
    cases.append(("a create reports each added line",
                  "his own" in text(module.process({"tool_name": "Write", "tool_input": {
                      "file_path": md, "content": "x\nuse his own\n"},
                      "tool_response": {"type": "create", "filePath": md}}))))
    for word in ("him", "himself", "hers", "herself", "her"):
        cases.append((f"'{word}' reports",
                      word in text(module.process(edited(md, "a", f"a\ntell {word} now")))))
    cases.append(("a word that merely contains 'he' or 'her' does not report",
                  module.process(edited(md, "a", "a\nthere, where the other hero shelters; her_x; the_he")) is None))
    cases.append(("a jsonl file does not report",
                  module.process(edited(os.path.join(ROOT, ".claude", "x.jsonl"), "a", "a\nHe said")) is None))
    cases.append(("a json file does not report",
                  module.process(edited(os.path.join(ROOT, ".claude", "x.json"), "a", "a\nHe said")) is None))
    cases.append(("a file outside .claude/ does not report",
                  module.process(edited(os.path.join(ROOT, "Docs", "x.md"), "a", "a\nHe said")) is None))
    cases.append(("a non-edit tool does not report",
                  module.process({"tool_name": "Read", "tool_input": {"file_path": md, "new_string": "He"}}) is None))
    cases.append(("a malformed payload does not raise", module.process({"tool_name": "Edit"}) is None))
    many = module.process(edited(md, "a", "a\n" + "\n".join(f"He {c}" for c in "abcdefghi")))
    text_many = text(many)
    cases.append(("a long list is bounded and counts the rest",
                  all(f"He {c}" in text_many for c in "abcde")
                  and not any(f"He {c}" in text_many for c in "fghi") and "4" in text_many))

    tmp = tempfile.mkdtemp(prefix="pronoun_fact_")
    home = os.path.join(tmp, "home")
    state = os.path.join(home, ".claude", ".routing_state")
    os.makedirs(state, exist_ok=True)
    env = dict(os.environ, HOME=home, USERPROFILE=home, HARNESS_HOOK_STATE_DIR=state,
               CLAUDE_PROJECT_DIR=ROOT, PYTHONIOENCODING="utf-8")
    rc, out, err = spawn(edited(md, "a", "a\nHe rejected it."), env)
    cases.append(("the registered dispatcher command runs the report and exits 0",
                  rc == 0 and "He rejected it." in context(out) and "Traceback" not in err))
    rc, out, err = spawn(edited(md, "a", "a\nThey rejected it."), env)
    cases.append(("the dispatcher stays silent for 'they' and exits 0",
                  rc == 0 and "pronoun" not in context(out) and "Traceback" not in err))
    with open(SETTINGS, encoding="utf-8") as fh:
        settings = json.load(fh)
    commands = [_hook_entry.line(h) for g in settings["hooks"]["PostToolUse"]
                if g.get("matcher") == "Write|Edit|Bash|PowerShell|Workflow" for h in g.get("hooks", [])]
    cases.append(("settings.json reaches the report only through post_edit_dispatch.py",
                  any("post_edit_dispatch.py" in c for c in commands)
                  and not any("pronoun_fact_report" in c for c in commands)))

    failed = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print(("PASS " if ok else "FAIL ") + name)
    print(f"{len(cases) - len(failed)}/{len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
