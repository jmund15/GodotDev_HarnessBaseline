"""Proof for tools/hook_cap_probe.py: the grader reads what the model saw, and the emitter builds exact planted sizes.

No API call. The grader runs over captured `claude -p` streams (`fixtures/hook_cap_probe/`, A1's two runs with the
machine's paths scrubbed) and planted streams cut to the same row shapes.

    python3 .claude/tests/test_hook_cap_probe.py
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "hook_cap_probe.py")
FIXTURES = os.path.join(HERE, "fixtures", "hook_cap_probe")
sys.path.insert(0, os.path.dirname(TOOL))

import hook_cap_probe as probe  # noqa: E402

FAILURES = []


def check(label, cond, detail=""):
    print("%-4s %s" % ("ok" if cond else "FAIL", label))
    if not cond:
        FAILURES.append(label + (": " + detail if detail else ""))


def rows_of(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return probe.read_stream(fh.read())


def planted(assistant_text, tool_result="probe", hook_output=None):
    """A stream in the captured row shapes: a hook_response, a tool result row, the model's text block."""
    rows = []
    if hook_output is not None:
        rows.append({"type": "system", "subtype": "hook_response", "hook_event": "PreToolUse", "output": hook_output})
    rows.append({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": tool_result, "is_error": False}]}})
    rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": assistant_text}]}})
    return rows


def main():
    # --- the grader, over captured streams ---
    whole = probe.grade(rows_of("cap9000.out.txt"), "A1-START-cap9000", "A1-END-cap9000")
    check("the A1 9,000-character control stream grades whole", whole["verdict"] == "whole", str(whole))
    cut = probe.grade(rows_of("cap12000.out.txt"), "A1-START-cap12000", "A1-END-cap12000")
    check("the A1 12,000-character stream grades cut", cut["verdict"] == "cut", str(cut))
    check("the cut stream's emitted size is read from the hook's own output row",
          cut["emitted"]["context_chars"] == 12000 and cut["emitted"]["document_bytes"] > 12000, str(cut["emitted"]))
    check("the control stream's emitted size is 9,000 characters", whole["emitted"]["context_chars"] == 9000,
          str(whole["emitted"]))
    stub = probe.grade(probe.read_stream(open(os.path.join(FIXTURES, "a1-cap.stream"), encoding="utf-8").read()),
                       "A1-START-cap", "A1-END-cap")
    check("a pointer-only stream with no model row grades absent, never whole", stub["verdict"] == "absent", str(stub))

    # --- planted streams ---
    both = probe.grade(planted("```\nP-START-x\nP-END-x\n```"), "P-START-x", "P-END-x")
    check("a stream whose model text holds the end marker grades whole", both["verdict"] == "whole", str(both))
    note_only = probe.grade(planted("P-START-x\nOutput too large (11.7KB). Full output saved to: f"), "P-START-x",
                            "P-END-x")
    check("a start marker plus the client's save note grades cut", note_only["verdict"] == "cut", str(note_only))
    start_only = probe.grade(planted("P-START-x"), "P-START-x", "P-END-x")
    check("a start marker with no end marker grades cut", start_only["verdict"] == "cut", str(start_only))
    in_result = probe.grade(planted("P-START-x\nP-END-x", tool_result="Output too large (3KB), saved to a file"),
                            "P-START-x", "P-END-x")
    check("'Output too large' in a tool result, not in hook text, still grades whole",
          in_result["verdict"] == "whole", str(in_result))
    result_only = probe.grade(planted("nothing quoted", tool_result="P-START-x P-END-x Output too large"), "P-START-x",
                              "P-END-x")
    check("markers that sit only in a tool result never count as seen", result_only["verdict"] == "absent",
          str(result_only))

    # --- a run the model never answered is rerun, not counted as a verdict ---
    answers = iter(["absent", "absent", "whole", "cut"])
    calls = []

    def fake_once(out, model, name, event, values, run_no):
        calls.append(run_no)
        return {"run": run_no, "values": [{"verdict": next(answers)}]}
    real_once, probe.run_once = probe.run_once, fake_once
    try:
        results = probe.run_arm("o", "m", "n", "PreToolUse", [probe.Value("a", 1, "ascii", "chars")], 2)
    finally:
        probe.run_once = real_once
    check("an absent run is rerun until the model answers, and the answer is the run's verdict",
          [r["values"][0]["verdict"] for r in results] == ["whole", "cut"] and len(calls) == 4, str((results, calls)))
    stuck = iter(["absent"] * 9)
    probe.run_once = lambda *a: {"run": a[-1], "values": [{"verdict": next(stuck)}]}
    try:
        results = probe.run_arm("o", "m", "n", "PreToolUse", [probe.Value("a", 1, "ascii", "chars")], 1)
    finally:
        probe.run_once = real_once
    check("a run that stays absent after the retries is reported absent, never whole",
          results[0]["values"][0]["verdict"] == "absent")
    extra = probe.grade(planted("P-START-x\nP-END-x") + [{"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash"}, {"type": "tool_use", "name": "Read"}]}}], "P-START-x", "P-END-x")
    check("an end marker seen after extra tool calls grades uncertain, since the child may have read the saved file",
          extra["verdict"] == "uncertain", str(extra))

    import contextlib
    import io
    import tempfile
    stream = os.path.join(tempfile.mkdtemp(prefix="capprobe_"), "extra.stream")
    with open(stream, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(json.dumps(row) for row in planted("P-START-x\nP-END-x") + [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"},
                                                         {"type": "tool_use", "name": "Read"}]}}]))

    def cli_verdict(*extra_args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = probe.main(["grade", stream, "--start", "P-START-x", "--end", "P-END-x", *extra_args])
        return code, json.loads(out.getvalue())["verdict"]

    check("the grade command keeps one allowed tool call by default, so extra calls grade uncertain",
          cli_verdict() == (0, "uncertain"))
    check("--allowed-tool-calls N lets a run that made N calls grade whole",
          cli_verdict("--allowed-tool-calls", "2") == (0, "whole") and cli_verdict("--allowed-tool-calls", "1")[1] == "uncertain")

    # --- the emitter ---
    for fill, unit in (("ascii", "chars"), ("multibyte", "bytes"), ("multibyte", "chars"), ("escape", "chars")):
        for size in (700, 9000):
            text = probe.build_text("arm", "n1", 1, size, fill, unit)
            measured = len(text.encode("utf-8")) if unit == "bytes" else len(text)
            check("%s text of %d %s is exactly that size" % (fill, size, unit), measured == size,
                  "got %d" % measured)
            check("%s text holds its start and end markers once" % fill,
                  text.count(probe.start_marker("arm", "n1", 1)) == 1
                  and text.rstrip().endswith(probe.end_marker("arm", "n1", 1)))
    multi = probe.build_text("arm", "n1", 1, 3000, "multibyte", "chars")
    check("a multibyte arm at a character size holds more bytes than characters",
          len(multi.encode("utf-8")) > len(multi))
    esc = probe.build_text("arm", "n1", 1, 3000, "escape", "chars")
    doc = probe.hook_document("PostToolUse", esc)
    check("an escape-dense context's stdout document is wider than the context",
          len(doc.encode("utf-8")) > len(esc.encode("utf-8")) + 500)
    check("the hook document carries the event's own name and the context",
          json.loads(doc)["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
          and json.loads(doc)["hookSpecificOutput"]["additionalContext"] == esc)
    pre = json.loads(probe.hook_document("PreToolUse", "x"))["hookSpecificOutput"]
    check("a PreToolUse document allows the call", pre.get("permissionDecision") == "allow")

    # --- the settings file registers each value as its own command ---
    settings = probe.settings_for("PostToolUse", [probe.Value("a", 6000, "ascii", "chars"),
                                                  probe.Value("b", 6000, "ascii", "chars")], "n1", "Bash")
    commands = [h["command"] for g in settings["hooks"]["PostToolUse"] for h in g["hooks"]]
    check("two values register two separate commands", len(commands) == 2 and commands[0] != commands[1], str(commands))
    check("each command runs the tool's emit subcommand", all("hook_cap_probe.py" in c and " emit " in c for c in commands))
    prompt = probe.settings_for("UserPromptSubmit", [probe.Value("a", 6000, "ascii", "chars", True)], "n1", "Bash")
    check("a UserPromptSubmit group has no matcher, as SessionStart's has none",
          "matcher" not in prompt["hooks"]["UserPromptSubmit"][0])

    # --- a SessionStart command may print plain text, which the client also injects ---
    proc = subprocess.run([sys.executable, "-I", TOOL, "emit", "--event", "SessionStart", "--arm", "a", "--nonce", "n1",
                           "--index", "1", "--size", "1500", "--fill", "multibyte", "--unit", "bytes", "--plain"],
                          capture_output=True, text=True, timeout=60, encoding="utf-8")
    check("emit --plain prints the context itself, not a JSON document",
          proc.returncode == 0 and proc.stdout.startswith(probe.start_marker("a", "n1", 1))
          and len(proc.stdout.encode("utf-8")) == 1500, proc.stdout[:80])
    plain_rows = [{"type": "system", "subtype": "hook_response", "hook_event": "SessionStart",
                   "output": proc.stdout}] + planted(proc.stdout.splitlines()[0] + chr(10) + proc.stdout.splitlines()[-1])
    plain = probe.grade(plain_rows, probe.start_marker("a", "n1", 1), probe.end_marker("a", "n1", 1))
    check("a plain-text hook output has its sizes read from the hook_response row",
          plain["emitted"] and plain["emitted"]["context_bytes"] == 1500 and plain["emitted"]["context_chars"] < 1500,
          str(plain))

    # --- spawned: the emit subcommand runs from its registered command shape and prints the document ---
    proc = subprocess.run([sys.executable, "-I", TOOL, "emit", "--event", "SessionStart", "--arm", "a", "--nonce", "n1",
                           "--index", "1", "--size", "1500", "--fill", "ascii", "--unit", "chars"],
                          capture_output=True, text=True, timeout=60, encoding="utf-8")
    out = json.loads(proc.stdout) if proc.returncode == 0 else {}
    check("emit runs from the registered command shape and prints the context",
          proc.returncode == 0 and len(out["hookSpecificOutput"]["additionalContext"]) == 1500,
          proc.stderr[:200])

    if FAILURES:
        print("\n%d FAILED" % len(FAILURES))
        for f in FAILURES:
            print(" -", f)
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
