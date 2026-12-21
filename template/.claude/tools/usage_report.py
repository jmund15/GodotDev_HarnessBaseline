#!/usr/bin/env python3
"""Weekly usage report: where the Anthropic quota went since the last weekly reset (Sunday 13:00 unless adaptation.json says otherwise).

Usage:
    python3 .claude/tools/usage_report.py [--since ISO] [--top N] [--json] [--root DIR]
    python3 .claude/tools/usage_report.py turns --session ID [--since ISO] [--root DIR]

`turns` lists each turn of one main session: its trigger, the requests (assistant messages with a tool
call; a parallel tool-call message is one request), every message, and the tool calls.

Reads Claude Code transcripts (`~/.claude*/projects/**/*.jsonl`, one folder per Claude login; `message.usage`, one row per
`message.id`) and prices them with `model_registry.list_price` (the registry list rates: 1h cache
writes at the 1h rate, long-context tier by the call's input; `HARNESS_MODEL_REGISTRY` honored). Prints spend by source, model and day, the top sessions,
the cache-read share, the turn triggers of main sessions, and chain classes: runs of 3 or more
consecutive read-only inline calls in a main session, grouped by purpose. Files that cannot be
read and lines that cannot be parsed are counted at the end, never dropped silently.

Sources: the roots are every `~/.claude*/projects` dir that exists (or the `--root` dirs given, repeatable); a call seen
under two roots counts once by `message.id`. main = a session in the {{PROJECT_NAME}} checkout; `subagent of X` = a `subagents/`
file of a session of source X; sidecar = a session whose id is a `sessionId` in the sidecar spend ledger (any folder), or else
a child run in a `mktemp` dir (`Temp/tmp.XXXXXXXXXX`) or a checkout subfolder or worktree; bench = benchmark runs, whose
project folders carry a fragment from a plugin registration's `usage_markers` (checked first; empty: none); probe = other Temp-dir sessions
(harness proofs, python tempfile probes); other = the rest. Ledger runs
with no Claude transcript (codex, go, deepseek, opencode) are not in the transcript scan; they are listed by ledger `costUSD`.
Models outside the registry's Anthropic transport are counted as unpriced ($0), not free.
The reset (`usage_reset` {weekday, hour} in `skills/project_subsystems/adaptation.json`, default Sunday 13:00) and the
main-session folder (derived from this checkout's path) are this machine's. Reset time is read as machine-local time, so
`--since` takes a naive local ISO time.
"""

import argparse
import collections
import datetime
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adaptation  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
from _git_options import form  # noqa: E402
from _shell_lex import is_python  # noqa: E402
import model_registry  # noqa: E402
import transcript_usage  # noqa: E402

CLAUDE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DEFAULT_RESET = (6, 13)


def project_slug(path):
    """The `~/.claude/projects` folder name Claude Code gives a checkout: every non-alphanumeric becomes `-`."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


MAIN_DIR = project_slug(os.path.dirname(CLAUDE_DIR))
CHAIN_MIN = 3
CHARS_PER_TOKEN = 4
DELEGATED_TOOLS = frozenset(("Agent", "Task", "Workflow"))
BUCKETS = ((1000, "< 1k"), (3000, "1k-3k"), (10000, "3k-10k"), (30000, "10k-30k"), (float("inf"), ">= 30k"))
BIG_TOKENS = 10000
GIT_WINDOWS = (1, 2, 3)
GIT_NESTED = frozenset(("submodule", "worktree", "stash", "remote", "config"))
FILTER_VERBS = frozenset(("cd", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "echo", "printf", "true", "sleep", "pwd", "export", "set"))
PURPOSES = ("status trail", "log or transcript digging", "git history", "code or doc reading", "other")


def reset_window(claude_dir=CLAUDE_DIR):
    """(weekday index, hour) of the weekly quota reset: the project's `usage_reset` {weekday, hour} in `adaptation.json`
    (a key of this project alone, so the shared reader does not carry it), else Sunday 13:00. An invalid row reads as the
    default."""
    try:
        with open(adaptation.adaptation_path(claude_dir), encoding="utf-8") as fh:
            row = json.load(fh)["usage_reset"]
        weekday, hour = WEEKDAYS.index(str(row["weekday"]).lower()), row["hour"]
        return (weekday, hour) if isinstance(hour, int) and not isinstance(hour, bool) and 0 <= hour < 24 else DEFAULT_RESET
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_RESET


def last_reset(now, window=None):
    """Most recent weekly reset at or before `now` (a naive local datetime); `window` is (weekday, hour), default `reset_window()`."""
    weekday, hour = window or reset_window()
    days_back = (now.weekday() - weekday) % 7
    reset = (now - datetime.timedelta(days=days_back)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return reset - datetime.timedelta(days=7) if reset > now else reset


PARTS = ("fresh", "cache_read", "cache_write", "output")


def make_pricer(data=None):
    """`pricer(model, usage) -> (parts, one_hour_extra)` or None for a model the registry does not
    price on the Anthropic transport. Priced by `model_registry.list_price` (the one formula:
    long-context tier by the call's input, 1h cache writes at the 1h rate); `parts` is USD per
    PARTS, `one_hour_extra` the 1h-over-5m cache-write surcharge inside `parts`."""
    data = data or model_registry.load()

    def pricer(model, usage):
        row = model_registry.row_for_model(model, data, prefix=False)
        if not row or row.get("transport") != "anthropic":
            return None
        cr, cw = usage.get("cache_read_input_tokens") or 0, usage.get("cache_creation_input_tokens") or 0
        fresh, out = usage.get("input_tokens") or 0, usage.get("output_tokens") or 0
        w1h = min(cw, (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0)
        ctx = fresh + cr + cw

        def usd(**tokens):
            value, problem = model_registry.list_price(model, data=data, multiplier=1.0, request_input=ctx, **tokens)
            return None if problem else value
        parts = {"fresh": usd(fresh=fresh), "cache_read": usd(cache_read=cr), "output": usd(output=out),
                 "cache_write": usd(cache_write=cw - w1h, cache_write_1h=w1h)}
        if None in parts.values():
            return None
        extra = (usd(cache_write_1h=w1h) - usd(cache_write=w1h)) if w1h else 0.0
        return parts, extra
    return pricer


_MKTEMP_DIR = re.compile(r"AppData-Local-Temp-tmp-[A-Za-z0-9]{10}$")


def _bench_markers(claude_dir=CLAUDE_DIR):
    """The folder-name fragments each ready plugin's registration marks as benchmark runs (empty: none). An
    unreadable plugin adds none and names itself on stderr."""
    rows, unreadable = adaptation.plugin_list(claude_dir, "usage_markers")
    for line in unreadable:
        print(line, file=sys.stderr)
    return tuple(m for m in rows if isinstance(m, str) and m)


def source_of(project_dir, is_sub, sidecar=False, bench_markers=None):
    if any(k in project_dir for k in (_bench_markers() if bench_markers is None else bench_markers)):
        return "bench"
    if sidecar:
        return "subagent of sidecar" if is_sub else "sidecar"
    if is_sub:
        return "subagent of " + source_of(project_dir, False)
    if project_dir == MAIN_DIR:
        return "main"
    if project_dir.startswith(MAIN_DIR + "--claude") or _MKTEMP_DIR.search(project_dir):
        return "sidecar"
    if "AppData-Local-Temp" in project_dir:
        return "probe"
    return "other"


# --- inline read-class classification -------------------------------------------------------

_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
_SPLIT = re.compile(r"&&|\|\||;|\||\n")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_REDIRECT = re.compile(r"(?<![0-9&])>(?![&>]?\s*/dev/null)|(?<![0-9&])>>|\b[0-9]?>(?!&|\s*/dev/null)\S")
_ENV_PREFIX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
READ_VERBS = frozenset((
    "cd", "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "find", "wc", "sed", "awk", "sort", "uniq",
    "cut", "tr", "echo", "printf", "pwd", "stat", "file", "diff", "date", "which", "test", "[", "true", "basename",
    "dirname", "realpath", "du", "df", "jq", "ps", "tasklist", "sleep", "nl", "column", "less", "more",
    "get-content", "select-string", "get-childitem", "gc", "gci"))
GH_READ = frozenset(("view", "list", "checks", "diff", "status", "watch"))
SCRIPT_READ_ARGS = frozenset(("status", "wait", "health", "list", "show", "ls", "view", "--status", "--list", "--check",
                              "--dry-run", "--help", "-h"))
READ_SCRIPTS = frozenset(("kfm.py", "lens.py", "arm_status.py", "usage_report.py", "load_census.py", "check_probes.py"))
PY_WRITE = re.compile(r"open\([^)]*['\"][wax]\+?b?['\"]|\.write(?:_text|_bytes)?\(|shutil\.|os\.(?:remove|rename|replace|unlink|makedirs)|"
                      r"subprocess|\.unlink\(|\.mkdir\(|os\.system")
STATUS_RX = re.compile(r"\bsleep\b|--status|\bbench(?:\.py)?\s+(?:wait|status|health)|arm_status|tasks/[^\s]*\.output|\bls -t|\buntil\b|"
                       r"jobs\.json|-QueueStatus|\bgh run\b|\bgh pr checks|\bps\b|\btasklist\b")
LOG_RX = re.compile(r"\.jsonl\b|transcript|\.log\b|/logs?/|\.claude/projects|\.output\b|tool-results|ledger|\bspill/")


_SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
_ASSIGN_ONLY = re.compile(r"^(?:export\s+|local\s+)?[A-Za-z_][A-Za-z0-9_]*=\S*$")
_PREFIX = re.compile(r"^(?:(?:export|local)\s+(?=[A-Za-z_]\w*=)|[A-Za-z_]\w*=\S*\s+|time\s+|timeout\s+\S+\s+|(?:do|then|else|elif|if|while|until)\s+|!\s+)")
_FLOW_ONLY = frozenset(("done", "fi", "esac", "do", "then", "else", "{", "}", "wait", "set", "unset", "export", "local", "read"))


def _segments(cmd):
    """(segments, script_text, flat_head): shell segments outside heredoc bodies, plus the heredoc bodies and
    the commands inside `$(...)`/backticks, which are checked as segments of their own."""
    head, bodies, lines = [], [], cmd.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        head.append(line)
        m = _HEREDOC.search(line)
        i += 1
        if m:
            while i < len(lines) and lines[i].strip() != m.group(2):
                bodies.append(lines[i])
                i += 1
            i += 1
    raw_head = "\n".join(head)
    inner = [a or b for a, b in _SUBST.findall(raw_head)]
    flat = _SUBST.sub("''", _QUOTED.sub("''", raw_head))
    segs = [s.strip() for s in _SPLIT.split(flat) if s.strip()]
    for text in inner:
        segs += [s.strip() for s in _SPLIT.split(_QUOTED.sub("''", text)) if s.strip()]
    return segs, "\n".join(bodies) + "\n" + cmd, flat


def _segment_read(seg, script):
    while True:
        stripped = _PREFIX.sub("", seg, count=1)
        if stripped == seg:
            break
        seg = stripped
    words = seg.split()
    if not words or _ASSIGN_ONLY.match(seg):
        return True
    verb = words[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if verb in _FLOW_ONLY or verb == "for" or verb == "case":
        return True
    if is_python(verb):
        args = words[1:]
        if args and args[0] in ("-c", "-", "-I", "-B", "-m") or "<<" in seg:
            return not PY_WRITE.search(script)
        return any(a in SCRIPT_READ_ARGS for a in args) or any(a.replace("\\", "/").rsplit("/", 1)[-1] in READ_SCRIPTS for a in args)
    if verb == "git":
        args, k = [], 1
        while k < len(words):
            if words[k] in ("-C", "-c"):
                k += 2
                continue
            if not words[k].startswith("-"):
                args = words[k:]
                break
            k += 1
        if not args or "$" in args[0]:
            return False
        made = form(args[0], args[1:])  # the one owner of what a git call writes
        return not made.kinds and not made.files
    if verb == "gh":
        return len(words) > 2 and words[2] in GH_READ
    if verb == "find":
        return not any(w in ("-exec", "-execdir", "-delete", "-ok", "-fprint") for w in words)
    if verb == "sed":
        return not any(w == "-i" or (w.startswith("-i") and not w.startswith("--")) or w == "--in-place" for w in words[1:])
    return verb in READ_VERBS


def bash_class(cmd, background=False):
    """(read_only, purpose) for one Bash command; purpose is one of PURPOSES.

    Read-only means every shell segment is a read verb (or a read-only git, gh or inline-python
    call without write calls), with no output redirect and no background run. Command
    substitutions are treated as text.
    """
    if background or not cmd.strip():
        return False, "other"
    segs, script, flat = _segments(cmd)
    if _REDIRECT.search(flat):
        return False, "other"
    if not segs or not all(_segment_read(s, script) for s in segs):
        return False, "other"
    return True, _purpose(cmd, segs)


def _purpose(cmd, segs):
    if STATUS_RX.search(cmd):
        return "status trail"
    if LOG_RX.search(cmd):
        return "log or transcript digging"
    verbs = [(_ENV_PREFIX.sub("", s).split() or [""])[0] for s in segs]
    if "git" in verbs or any(v == "gh" for v in verbs):
        return "git history"
    if any(is_python(v) for v in verbs):
        return "other"
    return "code or doc reading"


def call_class(name, inp):
    """(read_only, purpose) for one tool_use block."""
    if name == "Bash":
        return bash_class(inp.get("command", ""), bool(inp.get("run_in_background")))
    if name in ("ListAgents", "TaskOutput"):
        return True, "status trail"
    if name in ("Read", "Grep", "Glob") or name.endswith("semantic-search__search"):
        target = " ".join(str(inp.get(k, "")) for k in ("file_path", "path", "glob", "pattern") if name != "Read" or k == "file_path")
        if STATUS_RX.search(target) and "tasks/" in target.replace("\\", "/"):
            return True, "status trail"
        return True, "log or transcript digging" if LOG_RX.search(target.replace("\\", "/")) else "code or doc reading"
    return False, "other"


def chain_purpose(purposes):
    counts = collections.Counter(purposes)
    return max(PURPOSES, key=lambda p: (counts[p], -PURPOSES.index(p)))


# --- transcript scan ------------------------------------------------------------------------

def _ts(rec):
    try:
        return datetime.datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _is_tool_result(content):
    return isinstance(content, list) and bool(content) and all(isinstance(x, dict) and x.get("type") == "tool_result" for x in content)


def trigger_of(rec):
    """Turn trigger of an owner-side user record, or None for tool results and empty text."""
    content = (rec.get("message") or {}).get("content")
    if _is_tool_result(content):
        return None
    text = content if isinstance(content, str) else " ".join(x.get("text", "") for x in content or [] if isinstance(x, dict))
    if not text.strip():
        return None
    if "task-notification" in text:
        return "background-task wake"
    if "Stop hook feedback" in text:
        return "stop-hook"
    if "heard from you" in text:
        return "progress nudge"
    if "session is being continued" in text:
        return "compaction resume"
    if "<command-name>" in text:
        return "slash command"
    return "owner message"


def _jsonl_paths(roots):
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for fn in files:
                if fn.endswith(".jsonl"):
                    yield root, os.path.join(dirpath, fn)


def ledger_sessions(ledger):
    return {str(r["sessionId"]) for r in ledger if r.get("sessionId")}


def scan(roots, cut, pricer, ledger=()):
    sidecars = ledger_sessions(ledger)
    calls, seen, bad = [], {}, {"unreadable": [], "bad_lines": 0, "bad_files": collections.Counter(), "no_time": 0}
    main_streams = []
    for root, path in _jsonl_paths(roots):
        fn = os.path.basename(path)
        try:
            if os.path.getmtime(path) < cut:
                continue
        except OSError:
            bad["unreadable"].append(path)
            continue
        rel = os.path.relpath(path, root).replace("\\", "/")
        project = rel.split("/")[0]
        is_sub = "/subagents/" in "/" + rel
        session = rel.split("/")[-3] if is_sub else fn[:-6]
        source = source_of(project, is_sub, session in sidecars)
        stream = [] if source == "main" else None
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                _scan_file(fh, path, project, source, cut, pricer, calls, seen, bad, stream)
        except OSError:
            bad["unreadable"].append(path)
            continue
        if stream is not None:
            main_streams.append(stream)
    return calls, main_streams, bad


def transcript_session_ids(roots):
    """Session ids that have a main transcript (`<id>.jsonl` outside a `subagents/` folder) under any root."""
    out = set()
    for _root, path in _jsonl_paths(roots):
        if os.path.basename(os.path.dirname(path)) != "subagents":
            out.add(os.path.basename(path)[:-6])
    return out


def unlogged_runs(ledger, cut, transcript_ids):
    """Ledger runs inside the window whose session has no Claude transcript, by transport:
    {transport: {runs, usd}}, usd the ledger's costUSD."""
    out = collections.defaultdict(lambda: {"runs": 0, "usd": 0.0})
    for r in ledger:
        t = transcript_usage.parse_ts(r.get("timestamp"))
        if t is None or t < cut or str(r.get("sessionId") or "") in transcript_ids:
            continue
        a = out[str(r.get("transport") or "(none)")]
        a["runs"] += 1
        a["usd"] += r.get("costUSD") or 0
    return dict(out)


def unpriced_by_model(calls):
    counts = collections.Counter(c["model"] for c in calls if not c["priced"])
    return [{"model": m, "calls": n} for m, n in counts.most_common()]


def default_roots(home=None):
    """Every Claude login's `projects` dir that exists: `~/.claude*/projects`."""
    home = home or os.path.expanduser("~")
    return sorted(p for p in glob.glob(os.path.join(home, ".claude*", "projects")) if os.path.isdir(p))


def _scan_file(fh, path, project, source, cut, pricer, calls, seen, bad, stream):
    sid = os.path.basename(path)[:-6] if not source.startswith("subagent") else None
    issued = {}
    for line in fh:
        if not line.strip():
            continue
        if stream is None and '"usage"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            bad["bad_lines"] += 1
            bad["bad_files"][path] += 1
            continue
        if not isinstance(rec, dict):
            bad["bad_lines"] += 1
            bad["bad_files"][path] += 1
            continue
        if stream is not None and rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            stream.append(("boundary", None))
            continue
        t = _ts(rec)
        if t is None:
            if rec.get("type") in ("assistant", "user"):
                bad["no_time"] += 1
            continue
        if t < cut:
            continue
        msg = rec.get("message") or {}
        if rec.get("type") == "user" and stream is not None:
            content = msg.get("content")
            rsid = (rec.get("sessionId") or sid or "?")[:8]
            if _is_tool_result(content):
                for block in content:
                    use = issued.get(block.get("tool_use_id"))
                    if use:
                        text = _result_text(block.get("content"))
                        stream.append(("result", {"t": t, "sid": rsid, "name": use[0], "input": use[1], "mid": use[2],
                                                  "tokens": len(text) / CHARS_PER_TOKEN,
                                                  "toks": text_tokens(text) if call_class(use[0], use[1])[0] else frozenset()}))
            elif not rec.get("isMeta"):
                trig = trigger_of(rec)
                stream.append(("turn", trig))
                text = content if isinstance(content, str) else " ".join(x.get("text", "") for x in content or [] if isinstance(x, dict))
                stream.append(("said", text_tokens(text)))
                if trig == "background-task wake":
                    stream.append(("result", {"t": t, "sid": rsid, "name": "task-notification", "input": {},
                                              "tokens": len(text) / CHARS_PER_TOKEN}))
            continue
        usage, mid = msg.get("usage"), msg.get("id")
        if rec.get("type") != "assistant" or not isinstance(usage, dict) or not mid:
            continue
        uses = [(c.get("name"), c.get("input") or {}) for c in msg.get("content") or []
                if isinstance(c, dict) and c.get("type") == "tool_use"]
        if stream is not None:
            for c in msg.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("id"):
                    issued[c["id"]] = (c.get("name"), c.get("input") or {}, mid)
        if mid in seen:
            seen[mid]["uses"].extend(uses)
            continue
        model = msg.get("model") or ""
        priced = pricer(model, usage)
        parts, extra = priced if priced else ({p: 0.0 for p in PARTS}, 0.0)
        row = {"mid": mid, "t": t, "sid": (rec.get("sessionId") or sid or "?")[:8], "project": project, "source": source,
               "model": model.replace("claude-", ""), "parts": parts, "usd": sum(parts.values()), "extra_1h": extra,
               "cr": usage.get("cache_read_input_tokens") or 0, "cw": usage.get("cache_creation_input_tokens") or 0,
               "i": usage.get("input_tokens") or 0, "o": usage.get("output_tokens") or 0, "priced": bool(priced),
               "rate": parts["cache_read"] / (usage.get("cache_read_input_tokens") or 1),
               "uses": uses if stream is not None else []}
        row["ctx"] = row["cr"] + row["cw"] + row["i"]
        seen[mid] = row
        calls.append(row)
        if stream is not None:
            stream.append(("call", row))


def _result_text(content):
    """Text of one tool_result. Its size is chars / CHARS_PER_TOKEN; the next request's usage delta is not used:
    parallel results share one delta and a cache write moves it independently."""
    if isinstance(content, str):
        return content
    return "".join(x.get("text", "") for x in content or [] if isinstance(x, dict) and x.get("type") == "text")


_RUN = re.compile(r"[A-Za-z0-9_.\-/]+")
_INNER_UPPER = re.compile(r"(?<=.)[A-Z]")


def text_tokens(text):
    """Dependence tokens of a text. Backslashes become `/`; a run is a maximal `[A-Za-z0-9_.-/]` string with
    `.`, `-`, `/` trimmed from its ends. A run of >= 3 digits is a token (line numbers, counts). A path run
    yields every `/`-suffix (so an absolute and a relative spelling of one path share one), and a suffix
    is a token when it has >= 4 chars and a digit, `/`, `.`, `_` or an inner capital: paths, snake_case and
    camelCase symbols, hashes. Plain lowercase words and 1-2 digit numbers are not tokens."""
    out = set()
    for run in _RUN.findall(text.replace("\\", "/")):
        run = run.strip(".-/")
        if run.isdigit():
            if len(run) >= 3:
                out.add(run)
            continue
        parts = run.split("/")
        for i in range(len(parts)):
            suf = "/".join(parts[i:])
            if len(suf) >= 4 and (any(c.isdigit() or c in "/._" for c in suf) or _INNER_UPPER.search(suf)):
                out.add(suf)
    return frozenset(out)


def _input_tokens(inp):
    return text_tokens(" ".join(str(v) for v in inp.values()))


def _chain(run, owner, results):
    """One chain dict. `calls` counts API requests (the chain table's unit), `tool_calls` the calls in them;
    `reqs` holds one entry per request with `indep`: None for the first, else True when no call input of the request holds a token that first appeared in the previous
    request's results (`text_tokens`; known = the owner's last message, every earlier request's inputs,
    and the results before the previous request)."""
    reqs, known, prev = [], set(owner), frozenset()
    for k, (row, _) in enumerate(run):
        inp = frozenset().union(*(_input_tokens(i) for _, i in row["uses"]))
        indep = None if k == 0 else not (inp & (prev - known))
        known |= prev | inp
        prev = frozenset().union(*(results.get(row["mid"], ())))
        reqs.append({"t": row["t"], "sid": row["sid"], "usd": row["usd"], "ctx_usd": row["usd"] - row["parts"]["output"],
                     "uses": row["uses"], "indep": indep})
    return {"calls": len(run), "tool_calls": sum(len(r["uses"]) for r in reqs), "usd": sum(r["usd"] for r in reqs), "reqs": reqs,
            "purpose": chain_purpose([p for _, p in run])}


def chains_of(streams):
    """Runs of >= CHAIN_MIN consecutive read-only tool calls per main session, as dicts."""
    out = []
    for stream in streams:
        run, owner, results = [], frozenset(), {}

        def close():
            if len(run) >= CHAIN_MIN:
                out.append(_chain(run, owner, results))
            run.clear()
        for kind, val in stream:
            if kind == "turn":
                close()
                continue
            if kind == "said":
                owner = val
                continue
            if kind == "result":
                if val.get("mid"):
                    results.setdefault(val["mid"], []).append(val["toks"])
                continue
            if kind != "call":
                continue
            if not val["uses"]:
                continue
            classes = [call_class(n, i) for n, i in val["uses"]]
            if all(ro for ro, _ in classes):
                run.append((val, chain_purpose([p for _, p in classes])))
            else:
                close()
        close()
    return out


def result_class(name, inp):
    """Carried-context class of one tool result, or None when it is neither an inline read nor a delegated return."""
    if name in DELEGATED_TOOLS or name == "task-notification":
        return "delegated: " + name
    ro, purpose = call_class(name, inp)
    if not ro:
        return None
    if name == "Bash":
        return "Bash: " + purpose
    return "search" if name.endswith("semantic-search__search") else name


def _subject(name, inp):
    if name == "Bash":
        return inp.get("command", "")
    if name == "Read":
        return inp.get("file_path", "")
    return " ".join(str(inp[k]) for k in ("pattern", "path", "glob", "query") if inp.get(k))


def carried_of(streams):
    """One dict per read-class or delegated result: its tokens, the later requests it rode along on before the
    next compaction boundary or session end, and its carried cost at those requests' cache-read rates."""
    out = []
    for stream in streams:
        n, rate = 0, 0.0
        for kind, val in reversed(stream):
            if kind == "boundary":
                n, rate = 0, 0.0
            elif kind == "call":
                n, rate = n + 1, rate + val["rate"]
            elif kind == "result":
                cls = result_class(val["name"], val["input"])
                if cls:
                    out.append({"class": cls, "tool": val["name"], "sid": val["sid"], "t": val["t"], "tokens": val["tokens"],
                                "subject": _subject(val["name"], val["input"]), "requests": n, "usd": val["tokens"] * rate})
    return out


def _carry_stats(rows, main_usd):
    usd = sum(r["usd"] for r in rows)
    by = collections.defaultdict(lambda: [0, 0.0, 0.0])
    for r in rows:
        a = by[r["class"]]
        a[0] += 1
        a[1] += r["tokens"]
        a[2] += r["usd"]
    hist = []
    for i, (hi, label) in enumerate(BUCKETS):
        lo = BUCKETS[i - 1][0] if i else 0
        sel = [r for r in rows if lo <= r["tokens"] < hi]
        part = sum(r["usd"] for r in sel)
        hist.append({"bucket": label, "results": len(sel), "usd": part, "share": part / usd if usd else 0})
    return {"results": len(rows), "usd": usd, "share_of_main": usd / main_usd if main_usd else 0,
            "by_class": [{"class": k, "results": v[0], "tokens": v[1], "usd": v[2], "share_of_main": v[2] / main_usd if main_usd else 0}
                         for k, v in sorted(by.items(), key=lambda kv: -kv[1][2])], "histogram": hist}


def carried_report(streams, main_usd, top):
    rows = carried_of(streams)
    read = [r for r in rows if not r["class"].startswith("delegated")]
    big_stats = _carry_stats([r for r in read if r["tokens"] > BIG_TOKENS], main_usd)
    stats = _carry_stats(read, main_usd)
    big_stats["share_of_read_carried"] = big_stats["usd"] / stats["usd"] if stats["usd"] else 0
    best = sorted(read, key=lambda r: -r["usd"])[:top]
    return {"read": stats, "over_10k": big_stats,
            "delegated": _carry_stats([r for r in rows if r["class"].startswith("delegated")], main_usd),
            "top": [dict(r, when=datetime.datetime.fromtimestamp(r["t"]).strftime("%a %m-%d %H:%M")) for r in best],
            "chars_per_token": CHARS_PER_TOKEN, "big_tokens": BIG_TOKENS}


def _when(t):
    return datetime.datetime.fromtimestamp(t).strftime("%a %m-%d %H:%M")


def _call_text(name, inp):
    subject = re.sub(r"^cd\s+\"[^\"]*\"\s*(?:&&|;)\s*", "", _subject(name, inp)).replace("\n", " ")
    return ("%s %s" % (name, subject))[:130]


def batchable_report(chains, top=5):
    """Requests of each chain that were independent of their predecessor (see `_chain`), their list-price cost,
    by chain class, and the `top` chains by that cost. The cost is an upper bound on batching: an independent
    request would have shared its predecessor's request, saving at most its own cost (output tokens stay);
    a run of independent requests merges pairwise, so a request independent only of its predecessor may
    still depend on an earlier merged one."""
    def stats(sel):
        reqs = [r for c in sel for r in c["reqs"]]
        ind = [r for r in reqs if r["indep"]]
        return {"chains": len(sel), "requests": len(reqs), "tool_calls": sum(c["tool_calls"] for c in sel),
                "usd": sum(c["usd"] for c in sel), "eligible": len(reqs) - len(sel), "independent": len(ind),
                "independent_usd": sum(r["usd"] for r in ind), "independent_ctx_usd": sum(r["ctx_usd"] for r in ind)}
    best = sorted((c for c in chains if any(r["indep"] for r in c["reqs"])),
                  key=lambda c: -sum(r["usd"] for r in c["reqs"] if r["indep"]))[:top]
    return {"all": stats(chains), "by_class": {p: stats([c for c in chains if c["purpose"] == p]) for p in PURPOSES},
            "examples": [{"sid": c["reqs"][0]["sid"], "when": _when(c["reqs"][0]["t"]), "purpose": c["purpose"],
                          "independent_usd": sum(r["usd"] for r in c["reqs"] if r["indep"]),
                          "calls": [{"request": k + 1, "independent": r["indep"], "call": _call_text(n, i)}
                                    for k, r in enumerate(c["reqs"]) for n, i in r["uses"]]} for c in best]}


def _topdir(word):
    w = word.replace("\\", "/").strip("'\"").split("{{PROJECT_NAME}}/", 1)[-1].removeprefix("./")
    if re.match(r"^(?:[A-Za-z]:)?/", w):
        return "<abs>"
    if "/" in w:
        return w.split("/", 1)[0]
    return "." if _is_path(w) else w


def _is_path(word):
    return "/" in word or "\\" in word or (".." not in word and re.search(r"\.[A-Za-z]{1,5}$", word) is not None)


def _seg_shape(seg):
    while True:
        stripped = _PREFIX.sub("", seg, count=1)
        if stripped == seg:
            break
        seg = stripped
    words = seg.split()
    if not words or _ASSIGN_ONLY.match(seg):
        return None
    verb = words[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if verb in FILTER_VERBS or verb in _FLOW_ONLY:
        return None
    out, sub_next, k = [verb], verb in ("git", "gh"), 1
    while k < len(words):
        w = words[k]
        k += 1
        if w in ("-C", "-c") and verb == "git" and k < len(words):
            out.append("-C " + _topdir(words[k]) if w == "-C" else "-c")
            k += 1
        elif w == "''":
            out.append("<s>")
        elif w.startswith("-"):
            out.append(re.sub(r"\d+", "N", w.split("=", 1)[0]))
        elif sub_next:
            out.append(w)
            sub_next = w in GIT_NESTED
        elif _is_path(w):
            out.append(_topdir(w))
    return " ".join(out)


def call_shape(name, inp):
    """A call reduced to its shape. Bash: the git/gh segments (else the first segment) as verb, subcommand, flags (digits -> N,
    `=value` cut) and path arguments cut to their top-level dir; quoted strings -> `<s>`; hashes, numbers and
    other words dropped. Read/Grep/Glob: the tool and the top-level dir of its path."""
    if name == "Bash":
        shapes = [x for x in (_seg_shape(s) for s in _segments(inp.get("command", ""))[0]) if x]
        git = [x for x in shapes if x.startswith(("git ", "gh "))]
        return " | ".join(git) if git else shapes[0] if shapes else "shell"
    if name in ("Read", "Grep", "Glob"):
        path = inp.get("file_path") or inp.get("path") or ""
        return "%s %s" % (name, _topdir(path) if path else ".")
    return name


def recurring_git_report(chains, window, top=10):
    """Windows of `window` consecutive call shapes inside git-history chains, counted once per chain, with the
    sessions they span, their cost (each request's list price split evenly over its calls) and one example."""
    by, git = {}, [c for c in chains if c["purpose"] == "git history"]
    for c in git:
        calls = [(call_shape(n, i), r["usd"] / len(r["uses"]), r, _call_text(n, i)) for r in c["reqs"] for n, i in r["uses"]]
        seen = set()
        for k in range(len(calls) - window + 1):
            win = calls[k:k + window]
            key = tuple(x[0] for x in win)
            if key in seen:
                continue
            seen.add(key)
            a = by.setdefault(key, {"chains": 0, "sessions": set(), "usd": 0.0, "example": None})
            a["chains"] += 1
            a["sessions"].add(c["reqs"][0]["sid"])
            a["usd"] += sum(x[1] for x in win)
            a["example"] = a["example"] or {"sid": win[0][2]["sid"], "when": _when(win[0][2]["t"]), "calls": [x[3] for x in win]}
    rows = [{"shapes": list(k), "chains": a["chains"], "sessions": len(a["sessions"]), "usd": a["usd"], "example": a["example"]}
            for k, a in by.items() if a["chains"] > 1]
    return {"window": window, "git_chains": len(git), "git_usd": sum(c["usd"] for c in git),
            "distinct_windows": len(by), "recurring_windows": len(rows),
            "top": sorted(rows, key=lambda r: (-r["chains"], -r["usd"]))[:top]}


def triggers_of(streams):
    tot = collections.defaultdict(lambda: [0, 0, 0.0])
    for stream in streams:
        cur = None
        for kind, val in stream:
            if kind == "turn":
                cur = val
                if cur:
                    tot[cur][0] += 1
            elif kind == "call" and cur:
                tot[cur][1] += 1
                tot[cur][2] += val["usd"]
    return tot


def build(calls, streams, bad, cut, now, top, unlogged=None):
    local = lambda t: datetime.datetime.fromtimestamp(t)
    total = sum(c["usd"] for c in calls)
    main_usd = sum(c["usd"] for c in calls if c["source"] == "main")
    by = lambda key: _group(calls, key, total)
    sessions = collections.defaultdict(lambda: {"calls": 0, "usd": 0.0, "sub": 0.0, "ctx": [], "first": 1e20, "last": 0, "source": ""})
    for c in calls:
        s = sessions[c["sid"]]
        s["usd"] += c["usd"]
        s["first"], s["last"] = min(s["first"], c["t"]), max(s["last"], c["t"])
        if c["source"].startswith("subagent"):
            s["sub"] += c["usd"]
            continue
        s["calls"] += 1
        s["ctx"].append(c["ctx"])
        s["source"] = s["source"] or c["source"]
    top_sessions = [{"sid": sid, "source": s["source"] or "subagent-only", "calls": s["calls"], "usd": s["usd"], "sub_usd": s["sub"],
                     "avg_ctx": sum(s["ctx"]) / len(s["ctx"]) if s["ctx"] else 0, "max_ctx": max(s["ctx"], default=0),
                     "first": local(s["first"]).strftime("%a %H:%M"), "last": local(s["last"]).strftime("%a %H:%M")}
                    for sid, s in sorted(sessions.items(), key=lambda kv: -kv[1]["usd"])[:top]]
    tokens = {}
    part = lambda name: sum(c["parts"][name] for c in calls)
    cw1h_extra = sum(c["extra_1h"] for c in calls)
    tokens["cache_read"] = sum(c["cr"] for c in calls)
    tokens["all_input"] = sum(c["ctx"] for c in calls)
    chains = chains_of(streams)
    cls = {}
    for p in PURPOSES:
        sel = [c for c in chains if c["purpose"] == p]
        cls[p] = {"chains": len(sel), "calls": sum(c["calls"] for c in sel), "usd": sum(c["usd"] for c in sel)}
    trig = {k: {"turns": v[0], "calls": v[1], "usd": v[2]} for k, v in triggers_of(streams).items()}
    return {
        "window": {"since": local(cut).isoformat(timespec="minutes"), "until": now.isoformat(timespec="minutes"),
                   "hours": (now.timestamp() - cut) / 3600},
        "totals": {"calls": len(calls), "usd": total, "main_usd": main_usd, "unpriced_calls": sum(1 for c in calls if not c["priced"])},
        "by_source": by("source"), "by_model": by("model"), "unlogged_sidecar": unlogged or {},
        "unpriced_by_model": unpriced_by_model(calls),
        "by_day": _group(calls, lambda c: local(c["t"]).strftime("%a %m-%d"), total, sort_key=True),
        "top_sessions": top_sessions,
        "cache": {"read_usd": part("cache_read"), "write_usd": part("cache_write"), "output_usd": part("output"),
                  "input_usd": part("fresh"), "write_1h_extra_usd": cw1h_extra,
                  "read_share_of_spend": part("cache_read") / total if total else 0,
                  "read_share_of_input_tokens": tokens["cache_read"] / tokens["all_input"] if tokens["all_input"] else 0},
        "triggers": trig,
        "carried": carried_report(streams, main_usd, top),
        "batchable": batchable_report(chains),
        "git_recurrence": [recurring_git_report(chains, w) for w in GIT_WINDOWS],
        "chains": {"min_len": CHAIN_MIN, "classes": cls, "total": {
            "chains": len(chains), "calls": sum(c["calls"] for c in chains), "usd": sum(c["usd"] for c in chains)},
            "main_usd": main_usd},
        "unreadable": {"files": len(bad["unreadable"]), "paths": bad["unreadable"][:5], "bad_lines": bad["bad_lines"],
                       "bad_line_files": len(bad["bad_files"]), "worst_files": [p for p, _ in bad["bad_files"].most_common(3)],
                       "records_without_time": bad["no_time"]},
    }


def _group(calls, key, total, sort_key=False):
    keyf = key if callable(key) else (lambda c, k=key: c[k])
    g = collections.defaultdict(lambda: [0, 0.0])
    for c in calls:
        a = g[keyf(c)]
        a[0] += 1
        a[1] += c["usd"]
    items = sorted(g.items()) if sort_key else sorted(g.items(), key=lambda kv: -kv[1][1])
    return [{"key": k, "calls": n, "usd": u, "share": u / total if total else 0} for k, (n, u) in items]


# --- output ---------------------------------------------------------------------------------

def render(rep, top):
    w, t = rep["window"], rep["totals"]
    out = ["# Usage since %s (%.1f h, to %s)" % (w["since"], w["hours"], w["until"]),
           "total $%.0f list-equivalent, %d calls; main sessions $%.0f; unpriced calls %d" % (
               t["usd"], t["calls"], t["main_usd"], t["unpriced_calls"])]
    out += _spend_table("by source", rep["by_source"])
    out += render_unlogged(rep["unlogged_sidecar"])
    for title, rows in (("by model", rep["by_model"][:top]), ("by day", rep["by_day"])):
        out += _spend_table(title, rows)
    out += ["", "## Top sessions (main thread calls, $ incl. subagents in 'sub')",
            "| sid | source | calls | $ | sub $ | avg ctx | max ctx | span |", "|---|---|---:|---:|---:|---:|---:|---|"]
    out += ["| %s | %s | %d | %.1f | %.1f | %.0fk | %.0fk | %s→%s |" % (
        s["sid"], s["source"], s["calls"], s["usd"], s["sub_usd"], s["avg_ctx"] / 1e3, s["max_ctx"] / 1e3, s["first"], s["last"])
        for s in rep["top_sessions"]]
    c = rep["cache"]
    out += ["", "## Cache", "cache reads $%.0f = %.0f%% of spend; %.0f%% of input tokens. writes $%.0f, output $%.0f, fresh input $%.0f; "
        "of the writes, $%.0f is the 1h-over-5m surcharge (list price already includes it)" % (
            c["read_usd"], 100 * c["read_share_of_spend"], 100 * c["read_share_of_input_tokens"], c["write_usd"], c["output_usd"],
            c["input_usd"], c["write_1h_extra_usd"])]
    out += ["", "## Main-session turn triggers (spend of the calls each turn made)",
            "| trigger | turns | calls | $ | share of main |", "|---|---:|---:|---:|---:|"]
    mu = t["main_usd"] or 1
    out += ["| %s | %d | %d | %.1f | %.1f%% |" % (k, v["turns"], v["calls"], v["usd"], 100 * v["usd"] / mu)
            for k, v in sorted(rep["triggers"].items(), key=lambda kv: -kv[1]["usd"])]
    ch = rep["chains"]
    out += ["", "## Chain classes (runs of >= %d consecutive inline read-only calls in main sessions)" % ch["min_len"],
            "| class | chains | calls | list $ | share of main |", "|---|---:|---:|---:|---:|"]
    out += ["| %s | %d | %d | %.1f | %.1f%% |" % (p, v["chains"], v["calls"], v["usd"], 100 * v["usd"] / mu)
            for p, v in sorted(ch["classes"].items(), key=lambda kv: -kv[1]["usd"])]
    tt = ch["total"]
    out.append("| **all** | %d | %d | %.1f | %.1f%% |" % (tt["chains"], tt["calls"], tt["usd"], 100 * tt["usd"] / mu))
    out += render_batchable(rep["batchable"], mu)
    out += [x for g in rep["git_recurrence"] for x in render_git(g, mu)]
    out += render_carried(rep["carried"])
    u = rep["unreadable"]
    out += ["", "## Unreadable or unparseable",
            "files unreadable: %d%s; lines unparseable: %d in %d files%s; timestamp-less records: %d" % (
                u["files"], " (%s)" % ", ".join(u["paths"]) if u["paths"] else "", u["bad_lines"], u["bad_line_files"],
                " (worst: %s)" % ", ".join(u["worst_files"]) if u["worst_files"] else "", u["records_without_time"])]
    out += ["", "## Unpriced calls by model", "| model | calls |", "|---|---:|"]
    out += ["| %s | %d |" % (r["model"], r["calls"]) for r in rep["unpriced_by_model"]]
    return "\n".join(out)


def _spend_table(title, rows):
    out = ["", "## Spend " + title, "| key | calls | $ | share |", "|---|---:|---:|---:|"]
    return out + ["| %s | %d | %.1f | %.1f%% |" % (r["key"], r["calls"], r["usd"], 100 * r["share"]) for r in rows]


def render_unlogged(u):
    out = ["", "## Sidecar runs without a Claude transcript (cost basis: ledger costUSD, not list price)",
           "| transport | runs | costUSD |", "|---|---:|---:|"]
    out += ["| %s | %d | %.2f |" % (k, v["runs"], v["usd"]) for k, v in sorted(u.items(), key=lambda kv: -kv[1]["usd"])]
    out.append("| **all** | %d | %.2f |" % (sum(v["runs"] for v in u.values()), sum(v["usd"] for v in u.values())))
    return out


def render_batchable(b, mu):
    a = b["all"]
    row = lambda k, v: "| %s | %d | %d | %d | %d | %d | %.1f | %.1f | %.1f%% |" % (
        k, v["chains"], v["requests"], v["tool_calls"], v["eligible"], v["independent"], v["usd"], v["independent_usd"],
        100 * v["independent_usd"] / mu)
    out = ["", "## Batchable requests in chains",
           "A request after a chain's first is independent when none of its call inputs holds a token that first appeared in the "
           "previous request's results. Tokens (`text_tokens`): backslashes -> `/`; runs of `[A-Za-z0-9_.-/]` trimmed of `.-/`; runs of "
           ">= 3 digits; every `/`-suffix of a path run with >= 4 chars and a digit, `/`, `.`, `_` or inner capital. Known = the owner's "
           "last message, all earlier requests' inputs, results before the previous request. Independent $ is the upper bound on "
           "batching (its non-output part: $%.1f)." % a["independent_ctx_usd"],
           "| class | chains | requests | calls | eligible (requests - chains) | independent | chain $ | independent $ | of main |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    out += [row(p, v) for p, v in sorted(b["by_class"].items(), key=lambda kv: -kv[1]["independent_usd"])]
    out.append(row("**all**", a))
    for x in b["examples"]:
        out += ["", "### %s %s, %s, independent $%.2f" % (x["sid"], x["when"], x["purpose"], x["independent_usd"])]
        out += ["- req %d%s: %s" % (c["request"], "" if c["independent"] is None else (" independent" if c["independent"] else " dependent"),
                                    c["call"]) for c in x["calls"]]
    return out


def render_git(g, mu):
    out = ["", "## Recurring git-history call sequences",
           "%d git-history chains, $%.1f = %.1f%% of main. Windows of %d consecutive call shape(s), counted once per chain; %d distinct, %d recur."
           % (g["git_chains"], g["git_usd"], 100 * g["git_usd"] / mu, g["window"], g["distinct_windows"], g["recurring_windows"]),
           "| chains | sessions | $ | shapes | example (session, time: calls) |", "|---:|---:|---:|---|---|"]
    for r in g["top"]:
        e = r["example"]
        out.append("| %d | %d | %.2f | %s | %s %s: %s |" % (r["chains"], r["sessions"], r["usd"], " -> ".join(r["shapes"]).replace("|", "/"),
                                                     e["sid"], e["when"], " ; ".join(e["calls"]).replace("|", "/")))
    return out


def render_carried(c):
    def table(stats):
        rows = ["| class | results | tokens | carried $ | share of main |", "|---|---:|---:|---:|---:|"]
        rows += ["| %s | %d | %.0fk | %.1f | %.1f%% |" % (r["class"], r["results"], r["tokens"] / 1e3, r["usd"], 100 * r["share_of_main"])
                 for r in stats["by_class"]]
        return rows
    r, b, d = c["read"], c["over_10k"], c["delegated"]
    out = ["", "## Carried context (re-read of inline results after they arrive, until compaction or session end; main sessions)",
           "Result size = text chars / %d. Carried $ = tokens x later requests x each request's cache-read rate (`model_registry.list_price`)." % c["chars_per_token"],
           "inline read results: %d, carried $%.1f = %.1f%% of main spend" % (r["results"], r["usd"], 100 * r["share_of_main"]), ""]
    out += table(r)
    out += ["", "### By result size", "| tokens | results | carried $ | share of read carried |", "|---|---:|---:|---:|"]
    out += ["| %s | %d | %.1f | %.1f%% |" % (h["bucket"], h["results"], h["usd"], 100 * h["share"]) for h in r["histogram"]]
    out += ["", "### Top %d single results by carried $" % len(c["top"]),
            "| session | when | tool | tokens | requests | carried $ | command or path |", "|---|---|---|---:|---:|---:|---|"]
    out += ["| %s | %s | %s | %.0fk | %d | %.2f | %s |" % (x["sid"], x["when"], x["tool"], x["tokens"] / 1e3, x["requests"], x["usd"],
                                                          x["subject"].replace("|", "/").replace("\n", " ")[:100]) for x in c["top"]]
    out += ["", "### Results above %dk tokens" % (c["big_tokens"] // 1000),
            "%d results, carried $%.1f = %.1f%% of main spend, %.1f%% of read carried" % (
                b["results"], b["usd"], 100 * b["share_of_main"], 100 * b["share_of_read_carried"]), ""]
    out += table(b)
    out += ["", "### Delegated returns (Agent, Workflow, task notifications), for comparison",
            "%d results, carried $%.1f = %.1f%% of main spend" % (d["results"], d["usd"], 100 * d["share_of_main"]), ""]
    out += table(d)
    return out


def turn_rows(streams, session):
    """(trigger, requests, all messages, tool calls) per turn of each main stream that holds `session`.
    A request is one assistant message id with a tool_use (scan merges a message's records into one row);
    all messages counts every message id in the turn, text-only ones included."""
    rows = []
    sid = session[:8]
    for stream in streams:
        calls = [item for kind, item in stream if kind == "call"]
        if not any(row["sid"] == sid for row in calls):
            continue
        turns = []
        for kind, item in stream:
            if kind == "turn":
                turns.append([item, []])
            elif kind == "call":
                if not turns:
                    turns.append([None, []])
                turns[-1][1].append(item)
        for trigger, turn_calls in turns:
            tool_bearing = [row for row in turn_calls if row["uses"]]
            rows.append((trigger, len(tool_bearing), len(turn_calls), sum(len(row["uses"]) for row in tool_bearing)))
    return rows


def turns_main(argv):
    ap = argparse.ArgumentParser(prog="usage_report.py turns",
                                 description="Requests and tool calls per turn of one main session.")
    ap.add_argument("--session", required=True, help="the session id (its first 8 characters)")
    ap.add_argument("--since", help="naive local ISO time; default: last Sunday 13:00")
    ap.add_argument("--root", action="append", help="a projects dir; repeat for several (default: every ~/.claude*/projects)")
    args = ap.parse_args(argv)
    now = datetime.datetime.now()
    since = datetime.datetime.fromisoformat(args.since) if args.since else last_reset(now)
    _calls, streams, _bad = scan(args.root or default_roots(), since.timestamp(), make_pricer(), list(transcript_usage.ledger_records()))
    rows = turn_rows(streams, args.session)
    if not rows:
        print(f"no main-session rows for {args.session} since {since.isoformat()}")
        return
    for i, (trigger, requests, messages, tools) in enumerate(rows, 1):
        print(f"turn {i}  {trigger or 'turn start'}  requests {requests}  all messages {messages}  tool calls {tools}")
    print(f"total  requests {sum(r[1] for r in rows)}  all messages {sum(r[2] for r in rows)}"
          f"  tool calls {sum(r[3] for r in rows)}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "turns":
        return turns_main(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", help="naive local ISO time; default: last Sunday 13:00")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", action="append", help="a projects dir; repeat for several (default: every ~/.claude*/projects)")
    args = ap.parse_args(argv)
    now = datetime.datetime.now()
    since = datetime.datetime.fromisoformat(args.since) if args.since else last_reset(now)
    cut = since.timestamp()
    roots = args.root or default_roots()
    ledger = list(transcript_usage.ledger_records())
    calls, streams, bad = scan(roots, cut, make_pricer(), ledger)
    rep = build(calls, streams, bad, cut, now, args.top, unlogged_runs(ledger, cut, transcript_session_ids(roots)))
    print(json.dumps(rep, indent=1, default=str) if args.json else render(rep, args.top))


if __name__ == "__main__":
    main()
