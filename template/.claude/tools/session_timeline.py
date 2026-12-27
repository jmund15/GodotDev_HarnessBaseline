#!/usr/bin/env python3
"""Wall-time partition of one Claude Code transcript, or of every transcript in a date range.

Every gap between consecutive timestamped user/assistant rows goes to exactly one bucket chosen by
the LATER row's kind, so the buckets sum to the span. A gap over 30 minutes contributes its excess to
`away` and is capped at 30 minutes for its own bucket. The partition is a report classification
(`metrics_report.py --rollup` reads it); nothing here enforces anything.

A shell call is classed by the programs it starts, never by text it only mentions. A call that starts several
is classed by its first test, else its first commit, else its first program, so a compound's class is a guess.

    session_timeline.py <transcript.jsonl>     print the partition as JSON
    session_timeline.py --since YYYY-MM-DD [--until YYYY-MM-DD] [--project TEXT] [--json]
        hours by role (owner session, sidecar, subagent), bucket and shell program, over every login's transcripts
        that start in the range; --project keeps the project folders whose name holds TEXT
"""
import argparse
import collections
import concurrent.futures
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _logins  # noqa: E402
import transcript_usage  # noqa: E402

AWAY_CAP_S = 1800.0
BIG_RESULT_CHARS = 20000


def commit_budget_s():
    """The proof catalog's commit-check budget, the one owner of the figure."""
    scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    sys.path.insert(0, scripts)
    try:
        from _proof_runner import catalog
    finally:
        sys.path.remove(scripts)
    return catalog.COMMIT_BUDGET_S


TEST_PROGRAM_RE = re.compile(
    r"^(harness_tests\.py|main_check\.py|regression_gate\.ps1|verify\.ps1|run_tests?\w*\.\w+|run_integration\w*\.\w+"
    r"|test[\w:.-]*|[\w.-]+\.test\.\w+|unittest|pytest|vitest(\.mjs)?|jest|playwright|dotnet test|[\w:-]*e2e[\w:-]*)$",
    re.I)
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?\n[ \t]*\2(?=\n|$)", re.S)
TOKEN_RE = re.compile(r"""(?:[^\s'"();&|]|(?<=>)&|'[^']*'|"(?:\\.|[^"\\])*")+|\n|[();]|&&?|\|\|?""")
SEPARATORS = frozenset(("\n", "(", ")", ";", "&", "&&", "|", "||", "do", "then", "else", "{", "}", "!"))
WRAPPERS = frozenset(("timeout", "time", "nohup", "exec", "env", "xvfb-run", "nice", "if", "while", "until"))
SETUP = frozenset(("cd", "export", "set", "for", "sleep", "wait", "done", "fi", "pushd", "popd", "source", ".", "[", "[["))
RUNNERS = frozenset(("python", "python3", "py", "node", "bash", "sh", "pwsh", "powershell", "npx", "npm", "pnpm", "yarn"))
BOOKKEEPING_RE = re.compile(
    r"task_record\.py|orchestration_metrics\.py|review_ledger\.py|worklog"
    r"|git (-C \S+ )?(add|commit|status|diff|log|show|rev-parse|ls-files)\b"
    r"|post_check\.py|session_end_check|triage\.py")
NOTIFIED_TOOL_RE = re.compile(r"<tool-use-id>([\w-]+)<")
SHELLS = ("Bash", "PowerShell")


def _text(content):
    if isinstance(content, str):
        return content
    return " ".join(str(x.get("text", "")) for x in (content or []) if isinstance(x, dict))


def _kind(row):
    content = (row.get("message") or {}).get("content")
    if row["type"] == "assistant":
        return "assistant"
    if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
        return "tool_result"
    text = _text(content)
    if "<task-notification>" in text:
        return "notification"
    if row.get("isMeta") or text.startswith("<") or "Caveat:" in text[:40]:
        return "meta"
    return "owner"


def _program(words):
    """What one simple command starts: the script or subcommand behind an interpreter, else its first word."""
    words = [w for w in words if not re.match(r"^(\d*[<>]|&>)", w)]
    while words and (re.match(r"^\w+=", words[0]) or words[0] in WRAPPERS or re.match(r"^\d+[smh]?$", words[0])
                     or words[0].startswith("-")):
        words = words[1:]
    if not words:
        return None
    base = re.split(r"[/\\]", words[0].strip("'\""))[-1]
    head, rest = re.sub(r"\.exe$", "", base, flags=re.I), words[1:]
    if head in ("git", "dotnet"):
        plain = [w for i, w in enumerate(rest) if not w.startswith("-") and rest[max(i - 1, 0)] != "-C"]
        pair = head + " " + (plain[0] if plain else "")
        return pair if pair in ("git commit", "dotnet test", "dotnet build") else head
    if head not in RUNNERS:
        return head
    for i, word in enumerate(rest):
        if word in ("-c", "-e", "-", "-Command"):
            return head
        if word == "-m" and i + 1 < len(rest):
            return rest[i + 1]
        if not word.startswith("-") and word not in ("run", "exec", "Bypass"):
            return re.split(r"[/\\]", word.strip("'\""))[-1]
    return head


def programs(command):
    """The programs a shell command starts, in order; a heredoc body or quoted text starts none."""
    out, words = [], []
    for token in TOKEN_RE.findall(HEREDOC_RE.sub(r"<<x\3", command)) + ["\n"]:
        if token not in SEPARATORS:
            words.append(token)
            continue
        name = _program(words)
        words = []
        if name and name not in SETUP:
            out.append(name)
    return out


def shell_class(command):
    """(bucket class, program) of one shell command."""
    started = programs(command)
    test = next((p for p in started if TEST_PROGRAM_RE.match(p)), None)
    if test:
        return "shell_test", test
    if "git commit" in started:
        return "shell_commit", "git commit"
    return "shell_other", started[0] if started else "none"


def tool_class(name, tool_input):
    """The bucket class of one tool call; a shell call splits into commit, test and other."""
    if name in SHELLS:
        base = shell_class(str((tool_input or {}).get("command") or ""))[0]
        return base + ("_bg" if (tool_input or {}).get("run_in_background") else "")
    if name.startswith("mcp__"):
        return "mcp"
    return name


def _result_chars(content):
    if isinstance(content, str):
        return len(content)
    return sum(len(str(x.get("text", ""))) for x in (content or []) if isinstance(x, dict))


def _empty(state):
    return dict(state=state, span=0.0, start=None, buckets={}, counts={}, programs={}, compactions=0,
                fg_test_over_budget={"n": 0, "secs": 0.0}, commit_secs=[], bookkeeping_ids=[],
                tool_messages=0, big_results={"n": 0, "chars": 0}, bad_lines=0)


def partition(transcript_path):
    """Partition one transcript's wall time. `state` is `ok`, `absent` or `unreadable`."""
    if not os.path.exists(transcript_path):
        return _empty("absent")
    bad = {}
    rows = [r for r in transcript_usage.iter_records(transcript_path, bad)
            if r.get("type") in ("user", "assistant") and transcript_usage.parse_ts(r.get("timestamp")) is not None]
    if bad.get("unreadable"):
        return _empty("unreadable")
    out = _empty("ok")
    out["bad_lines"] = bad.get("lines", 0)
    if not rows:
        return out
    fg_budget = commit_budget_s()
    buckets, counts, ran = collections.Counter(), collections.Counter(), {}
    uses, launched = {}, {}
    msg_tools = collections.OrderedDict()
    seen_msgs = set()
    prev = None
    for row in rows:
        kind = _kind(row)
        t = transcript_usage.parse_ts(row["timestamp"])
        content = (row.get("message") or {}).get("content")
        gap = t - prev[1] if prev else 0.0
        if gap > AWAY_CAP_S:
            buckets["away"] += gap - AWAY_CAP_S
            counts["away"] += 1
            gap = AWAY_CAP_S
        if row.get("isCompactSummary"):
            out["compactions"] += 1
        if kind == "assistant":
            mid = (row.get("message") or {}).get("id")
            if mid not in seen_msgs:
                seen_msgs.add(mid)
                counts["gen"] += 1
            buckets["gen"] += gap
            calls = msg_tools.setdefault(mid, [])
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name, tinput = block.get("name") or "?", block.get("input") or {}
                    cls = tool_class(name, tinput)
                    program = shell_class(str(tinput.get("command") or ""))[1] if name in SHELLS else None
                    uses[block.get("id")] = (cls, t, program)
                    launched[block.get("id")] = cls
                    calls.append((name, tinput))
        elif kind == "tool_result":
            blocks = [x for x in content if isinstance(x, dict) and x.get("type") == "tool_result"]
            matched = [uses.pop(x.get("tool_use_id")) for x in blocks if x.get("tool_use_id") in uses]
            cls = matched[0][0] if matched else "unmatched"
            buckets["tool:" + cls] += gap
            counts["tool:" + cls] += 1
            if matched:
                if matched[0][2]:
                    spent = ran.setdefault(matched[0][2], [0.0, 0])
                    spent[0] += gap
                    spent[1] += 1
                full = t - matched[0][1]
                if cls == "shell_test" and full > fg_budget:
                    out["fg_test_over_budget"]["n"] += 1
                    out["fg_test_over_budget"]["secs"] += full
                if cls == "shell_commit":
                    out["commit_secs"].append(full)
            for block in blocks:
                chars = _result_chars(block.get("content"))
                if chars > BIG_RESULT_CHARS:
                    out["big_results"]["n"] += 1
                    out["big_results"]["chars"] += chars
        elif prev is not None and prev[0] != "tool_result" and kind in ("notification", "owner"):
            if kind == "notification":
                m = NOTIFIED_TOOL_RE.search(_text(content))
                what = launched.get(m.group(1), "unknown") if m else "unknown"
                buckets["idle:" + what] += gap
                counts["idle:" + what] += 1
            else:
                buckets["owner"] += gap
                counts["owner"] += 1
        else:
            buckets["other:%s>%s" % (prev[0] if prev else "start", kind)] += gap
        prev = (kind, t)
    out["span"] = transcript_usage.parse_ts(rows[-1]["timestamp"]) - transcript_usage.parse_ts(rows[0]["timestamp"])
    out["start"] = rows[0]["timestamp"]
    out["buckets"] = dict(buckets)
    out["counts"] = dict(counts)
    out["programs"] = ran
    calling = {mid: calls for mid, calls in msg_tools.items() if calls}
    out["tool_messages"] = len(calling)
    out["bookkeeping_ids"] = [
        mid for mid, calls in calling.items()
        if all(name in SHELLS and BOOKKEEPING_RE.search(str(inp.get("command", "")))
               and shell_class(str(inp.get("command", "")))[0] != "shell_test" for name, inp in calls)]
    return out


def role(path):
    """Whose transcript it is: `subagent`, `sidecar` (a dispatched process) or `owner` (a typed session)."""
    if "subagents" in os.path.normpath(path).split(os.sep):
        return "subagent"
    for row in transcript_usage.iter_records(path):
        if row.get("entrypoint"):
            return "sidecar" if str(row["entrypoint"]).startswith("sdk") else "owner"
    return "owner"


def _one(path):
    return role(path), partition(path)


def rollup(roots, since, until, project=""):
    """Sum the partitions of every transcript under `roots` that starts in [since, until)."""
    paths = [p for root in roots for p in transcript_usage.transcript_files(root, since)
             if project.lower() in os.path.relpath(p, root).split(os.sep)[0].lower()]
    out = dict(files=len(paths), unreadable=0, bad_lines=0, roles={})
    if not paths:
        return out
    with concurrent.futures.ProcessPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
        for who, part in pool.map(_one, paths, chunksize=8):
            out["unreadable"] += part["state"] != "ok"
            out["bad_lines"] += part["bad_lines"]
            if not part["start"] or not since <= transcript_usage.parse_ts(part["start"]) < until:
                continue
            row = out["roles"].setdefault(who, dict(transcripts=0, buckets={}, programs={}))
            row["transcripts"] += 1
            for name, secs in part["buckets"].items():
                row["buckets"][name] = row["buckets"].get(name, 0.0) + secs
            for name, (secs, n) in part["programs"].items():
                spent = row["programs"].setdefault(name, [0.0, 0])
                spent[0] += secs
                spent[1] += n
    return out


def print_rollup(doc):
    print("%d transcripts read, %d unreadable, %d bad lines" % (doc["files"], doc["unreadable"], doc["bad_lines"]))
    for who, row in sorted(doc["roles"].items()):
        live = {k: v for k, v in row["buckets"].items() if k != "away"}
        total = sum(live.values()) or 1.0
        print("\n%s: %d transcripts, %.1f h" % (who, row["transcripts"], total / 3600))
        for name, secs in sorted(live.items(), key=lambda kv: -kv[1])[:14]:
            print("  %6.1f h %3.0f%%  %s" % (secs / 3600, 100 * secs / total, name))
        top = sorted(row["programs"].items(), key=lambda kv: -kv[1][0])[:14]
        print("  programs: " + ", ".join("%s %.1f h/%d" % (k, v[0] / 3600, v[1]) for k, v in top))


def main(argv=None):
    parser = argparse.ArgumentParser(usage=__doc__[__doc__.index("    session_timeline.py"):].strip())
    parser.add_argument("transcript", nargs="?")
    parser.add_argument("--since", type=datetime.datetime.fromisoformat)
    parser.add_argument("--until", type=datetime.datetime.fromisoformat, default=datetime.datetime.now())
    parser.add_argument("--project", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.transcript) == bool(args.since):
        parser.error("give one transcript, or --since")
    if args.transcript:
        print(json.dumps(partition(args.transcript)))
        return 0
    doc = rollup(_logins.login_roots(), args.since.timestamp(), args.until.timestamp(), args.project)
    if args.json:
        print(json.dumps(doc))
    else:
        print_rollup(doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
