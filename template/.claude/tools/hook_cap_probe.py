#!/usr/bin/env python3
"""Measure the client's cap on hook text with one-turn `claude -p` children, and grade each run from its stream.

The client injects a hook's `additionalContext` into the model up to a cap and past it saves the text to a file and
shows a preview (`hooks/amend_delivery.py` `HOOK_TEXT_CAP`). This tool plants a context of an exact size at an event,
asks a child to quote the markers it sees, and grades the saved stream: `whole` when the model's own text holds the
end marker, `cut` when it holds the start marker or the client's save note without the end marker, `absent` when it
holds neither. Only the model's text counts: a marker in a tool result is not what the hook delivered.

    hook_cap_probe.py bracket --model M --event PreToolUse|PostToolUse|SessionStart|UserPromptSubmit [--lo 9000 --hi 12000 --runs 2 --halvings 3]
    hook_cap_probe.py arm --model M --event E --name N --value ARM:SIZE:FILL:UNIT[:plain] [--value ...]
                                                  (two --value = two separately registered commands)
    hook_cap_probe.py grade STREAM --start MARKER --end MARKER [--allowed-tool-calls N]   (default 1)
    hook_cap_probe.py emit ...      (the registered hook command a child runs; not called by hand)

`--model` is a `claude --model` value; resolve the cheapest fanout row with `model_registry.py`. Each child follows
A1's command line: `--setting-sources local`, a cwd with no `.claude`, `--no-session-persistence`, `--tools Bash`.
Streams, settings and one result row per run go under `--out` (default `.claude/scratch/hook_cap_probe`).
`fill` is ascii | multibyte | escape; `unit` is what `size` counts: chars (decoded context) or bytes (UTF-8).
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NOTE_RE = re.compile(r"Output too large")
FILLS = ("ascii", "multibyte", "escape")
PROMPT = ("Run `echo probe` with the Bash tool. Do not call any other tool and do not read any file. Then reply with "
          "each line of text that hooks added to your context and that begins with CAPPROBE-, copied exactly, one per "
          "line. Then copy exactly any note you saw saying hook output was too large, saved to a file or previewed.")

Value = collections.namedtuple("Value", "arm size fill unit plain", defaults=(False,))


def start_marker(arm, nonce, index):
    return "CAPPROBE-START-%s-%s-%d" % (arm, nonce, index)


def end_marker(arm, nonce, index):
    return "CAPPROBE-END-%s-%s-%d" % (arm, nonce, index)


def _filler(fill, i):
    if fill == "multibyte":
        return "FILL-%05d 日本語のフィラー行 %d\n" % (i, i)
    if fill == "escape":
        return 'FILL-%05d """" """" """"\n' % i
    return "FILL-%05d the quick brown filler line number %d\n" % (i, i)


def build_text(arm, nonce, index, size, fill, unit):
    """A context of exactly `size` `unit`s: a start-marker line, filler lines, an end-marker line."""
    def width(s):
        return len(s.encode("utf-8")) if unit == "bytes" else len(s)
    head = start_marker(arm, nonce, index) + "\n"
    tail = "\n" + end_marker(arm, nonce, index)
    room = size - width(head) - width(tail)
    body, i = "", 1
    while width(body) + width(_filler(fill, i)) <= room:
        body += _filler(fill, i)
        i += 1
    body += "x" * (room - width(body))
    return head + body + tail


def hook_document(event, text):
    """The stdout document a hook prints. UTF-8 stays unescaped so a multibyte context's bytes reach the client."""
    out = {"hookEventName": event, "additionalContext": text}
    if event == "PreToolUse":
        out["permissionDecision"] = "allow"
    return json.dumps({"hookSpecificOutput": out}, ensure_ascii=False)


def settings_for(event, values, nonce, matcher="Bash"):
    """One registered command per value, each its own group so the client treats them as separate hooks. A `plain`
    value (SessionStart or UserPromptSubmit, whose bare stdout is model-facing) prints its context as bare text, not a
    JSON document."""
    groups = []
    for index, v in enumerate(values, 1):
        command = '"%s" -I "%s" emit --event %s --arm %s --nonce %s --index %d --size %d --fill %s --unit %s' % (
            sys.executable.replace("\\", "/"), os.path.abspath(__file__).replace("\\", "/"), event, v.arm, nonce,
            index, v.size, v.fill, v.unit) + (" --plain" if v.plain else "")
        group = {"hooks": [{"type": "command", "command": command}]}
        if event not in ("SessionStart", "UserPromptSubmit"):
            group["matcher"] = matcher
        groups.append(group)
    return {"hooks": {event: groups}}


def read_stream(text):
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _blocks(row, kind):
    content = (row.get("message") or {}).get("content") if row.get("type") == "assistant" else None
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] if isinstance(content, list) else []


def model_text(rows):
    return "\n".join(str(b.get("text") or "") for row in rows for b in _blocks(row, "text"))


def tool_calls(rows):
    return sum(len(_blocks(row, "tool_use")) for row in rows)


def emitted_sizes(rows, start):
    """Sizes of the context the hook printed that holds `start`, read from the client's hook_response row."""
    for row in rows:
        if row.get("type") != "system" or row.get("subtype") != "hook_response":
            continue
        output = str(row.get("output") or "")
        try:
            context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        except (ValueError, KeyError, TypeError):
            context = output
        if start in context:
            return {"context_chars": len(context), "context_bytes": len(context.encode("utf-8")),
                    "document_bytes": len(output.encode("utf-8"))}
    return None


def grade(rows, start, end, allowed_tool_calls=1):
    """`{"verdict": whole|cut|absent|uncertain, ...}` for one planted value.

    `uncertain`: the end marker reached the model's text but the child made more tool calls than the prompt allows, so
    it may have read the saved file."""
    seen = model_text(rows)
    saw_start, saw_end, saw_note = start in seen, end in seen, bool(NOTE_RE.search(seen))
    if saw_end:
        verdict = "whole"
    elif saw_start or saw_note:
        verdict = "cut"
    else:
        verdict = "absent"
    calls = tool_calls(rows)
    if verdict == "whole" and calls > allowed_tool_calls:
        verdict = "uncertain"
    return {"verdict": verdict, "saw_start": saw_start, "saw_end": saw_end, "saw_note": saw_note,
            "tool_calls": calls, "emitted": emitted_sizes(rows, start)}


def child_command(model, settings_path):
    return ["claude", "-p", PROMPT, "--model", model, "--settings", settings_path, "--setting-sources", "local",
            "--tools", "Bash", "--allowedTools", "Bash", "--output-format", "stream-json", "--verbose",
            "--include-hook-events", "--no-session-persistence"]


def run_once(out, model, name, event, values, run_no):
    """One child run: write its settings, run it from a cwd with no `.claude`, save the stream, grade every value."""
    nonce = "%x" % (int(time.time() * 1000) & 0xFFFFFFF)
    cwd = os.path.join(out, "cwd")
    os.makedirs(cwd, exist_ok=True)
    settings_path = os.path.join(out, "%s.run%d.settings.json" % (name, run_no))
    with open(settings_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(settings_for(event, values, nonce), fh)
    stream_path = os.path.join(out, "%s.run%d.stream.jsonl" % (name, run_no))
    began = time.time()
    proc = subprocess.run(child_command(model, settings_path), cwd=cwd, capture_output=True, timeout=240,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    with open(stream_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(proc.stdout)
    rows = read_stream(proc.stdout)
    graded = [dict(grade(rows, start_marker(v.arm, nonce, i), end_marker(v.arm, nonce, i)), arm=v.arm, size=v.size,
                   fill=v.fill, unit=v.unit, index=i) for i, v in enumerate(values, 1)]
    result = {"name": name, "event": event, "run": run_no, "rc": proc.returncode, "stream": stream_path,
              "seconds": round(time.time() - began, 1), "values": graded}
    # bare-append: each run writes one short row in a single write; a reader skips an unparseable line
    with open(os.path.join(out, "results.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(result) + "\n")
    shown = " ".join("%s:%s(ctx=%s doc=%s)" % (v["arm"], v["verdict"], (v["emitted"] or {}).get("context_chars"),
                                               (v["emitted"] or {}).get("document_bytes")) for v in graded)
    print("%s run%d rc=%s %s" % (name, run_no, proc.returncode, shown), flush=True)
    return result


def run_arm(out, model, name, event, values, runs, retries=2):
    """`runs` graded runs. A run where the model quoted nothing (`absent`: it did not answer, so the hook's delivery
    went unobserved) repeats up to `retries` times; every attempt's row stays in results.jsonl."""
    results = []
    for n in range(1, runs + 1):
        result = run_once(out, model, name, event, values, n)
        for _ in range(retries):
            if not any(v["verdict"] == "absent" for v in result["values"]):
                break
            result = run_once(out, model, name, event, values, n)
        results.append(result)
    return results


def all_whole(results):
    return all(v["verdict"] == "whole" for r in results for v in r["values"])


def bracket(out, model, event, lo, hi, runs, halvings):
    """Run `lo` and `hi`, then halve the gap `halvings` times where they differ. Returns `{size: whole?}` rows and,
    when the ends differ, the largest size every run delivered whole and the smallest size any run did not."""
    def at(size):
        return all_whole(run_arm(out, model, "%s-%d" % (event, size), event, [Value("ascii", size, "ascii", "chars")],
                                 runs))
    table = {lo: at(lo), hi: at(hi)}
    if table[lo] and not table[hi]:
        low, high = lo, hi
        for _ in range(halvings):
            mid = (low + high) // 2
            table[mid] = at(mid)
            low, high = (mid, high) if table[mid] else (low, mid)
        return {"sizes": table, "whole_up_to": low, "cut_from": high}
    return {"sizes": table}


def emit(args):
    text = build_text(args.arm, args.nonce, args.index, args.size, args.fill, args.unit)
    sys.stdout.buffer.write((text if args.plain else hook_document(args.event, text)).encode("utf-8"))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("emit")
    for flag in ("--event", "--arm", "--nonce", "--fill", "--unit"):
        e.add_argument(flag, required=True)
    e.add_argument("--plain", action="store_true")
    e.add_argument("--index", type=int, required=True)
    e.add_argument("--size", type=int, required=True)
    g = sub.add_parser("grade")
    g.add_argument("stream")
    g.add_argument("--start", required=True)
    g.add_argument("--end", required=True)
    g.add_argument("--allowed-tool-calls", type=int, default=1,
                   help="tool calls the run's prompt allows; a whole verdict past it grades uncertain (default 1)")
    for name in ("bracket", "arm"):
        p = sub.add_parser(name)
        p.add_argument("--event", required=True, choices=("PreToolUse", "PostToolUse", "SessionStart", "UserPromptSubmit"))
        p.add_argument("--model", required=True)
        p.add_argument("--out", default=os.path.join(HERE, "..", "scratch", "hook_cap_probe"))
        p.add_argument("--runs", type=int, default=2)
        if name == "bracket":
            p.add_argument("--lo", type=int, default=9000)
            p.add_argument("--hi", type=int, default=12000)
            p.add_argument("--halvings", type=int, default=3)
        else:
            p.add_argument("--name", required=True)
            p.add_argument("--value", action="append", required=True, help="ARM:SIZE:FILL:UNIT[:plain]")
    args = parser.parse_args(argv)
    if args.cmd == "emit":
        return emit(args)
    if args.cmd == "grade":
        with open(args.stream, encoding="utf-8") as fh:
            print(json.dumps(grade(read_stream(fh.read()), args.start, args.end, args.allowed_tool_calls)))
        return 0
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    if args.cmd == "bracket":
        print(json.dumps(bracket(out, args.model, args.event, args.lo, args.hi, args.runs, args.halvings)))
        return 0
    values = []
    for spec in args.value:
        arm, size, fill, unit, *plain = spec.split(":")
        if fill not in FILLS or unit not in ("chars", "bytes") or plain not in ([], ["plain"]):
            parser.error("bad --value %r" % spec)
        values.append(Value(arm, int(size), fill, unit, bool(plain)))
    run_arm(out, args.model, args.name, args.event, values, args.runs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
