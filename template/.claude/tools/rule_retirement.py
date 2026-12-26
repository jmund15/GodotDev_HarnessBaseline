"""Scan codified rules for fired retirement triggers.

A codified rule may carry a retirement trigger (`/codify` Step 6); a file
without one is intentionally unmarked and yields no row. A trigger is a
`retire_when:` frontmatter field on a memory file, or a
`<!-- retire-when: ... -->` comment beside a rule that lives in a command,
skill or rules file. This scanner reports which rules are past their trigger.

One trigger kind, one per trigger string:

    review-by: YYYY-MM-DD                fires when --today is on or after the date

A trigger that matches no kind is reported malformed, as is frontmatter that
cannot be read: a trigger no one evaluates retires nothing.

    python3 .claude/tools/rule_retirement.py [--root .claude] [--json <path>] [--today YYYY-MM-DD]

Exit: 2 when any malformed row exists, 1 when any rule fired, else 0.

Consumer: `/autolearn` §Due reviews (reviews each file it lists).
"""
import argparse
import datetime
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

PRINT_LIMIT = 20
# `plans`: a plan is an execution contract, not a rule surface, so a marker it quotes is data.
SKIP_DIRS = {".git", "__pycache__", "node_modules", "scratch", "cache", ".cache",
             "worktrees", "logs", "retired", "plans"}

FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
RETIRE_FIELD = re.compile(r"^[ \t]*retire_when:[ \t]*(.*)$", re.M)
LIST_ITEM = re.compile(r"^[ \t]*-[ \t]*(.+?)[ \t]*$")
COMMENT = re.compile(r"<!--[ \t]*retire-when:[ \t]*(.*?)[ \t]*-->", re.S)
FENCED = re.compile(r"^[ \t]*```.*?^[ \t]*```[ \t]*$", re.S | re.M)
INLINE_CODE = re.compile(r"`[^`\n]*`|<!--.*?-->", re.S)


def prose_only(text):
    """Blank code examples without stripping backticks inside a live marker."""
    return INLINE_CODE.sub(lambda m: m.group(0) if m.group(0).startswith("<!--") else "",
                           FENCED.sub("", text))


REVIEW_RE = re.compile(r"^review-by:\s*(\d{4}-\d{2}-\d{2})$")


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.strip()


def evaluate(trigger, ctx):
    """Return (bucket, kind, reason) for one trigger string."""
    match = REVIEW_RE.match(trigger)
    if not match:
        return "malformed", "unknown", "trigger matches no known kind (`review-by: YYYY-MM-DD`): %r" % trigger
    due = match.group(1)
    if ctx["today"] >= due:
        return "fired", "review-by", "review date %s reached (today %s)" % (due, ctx["today"])
    return "live", "review-by", "review date %s not reached (today %s)" % (due, ctx["today"])


def frontmatter_triggers(text, rel, malformed):
    """Triggers declared in a memory file's frontmatter, plus malformed rows."""
    match = FRONTMATTER.match(text)
    if not match:
        if text.startswith("---") and "retire_when" in text:
            malformed.append({"path": rel, "source": "frontmatter",
                              "problem": "frontmatter opened with `---` but never closed"})
        return []
    body = match.group(1)
    found = RETIRE_FIELD.search(body)
    if not found:
        return []
    inline = unquote(found.group(1))
    if inline:
        return [inline]
    items = []
    for line in body[found.end():].splitlines():
        if not line.strip():
            continue
        item = LIST_ITEM.match(line)
        if not item:
            break
        items.append(unquote(item.group(1)))
    if not items:
        malformed.append({"path": rel, "source": "frontmatter",
                          "problem": "retire_when declared with no trigger"})
    return items


def scan(root, ctx):
    fired, live, malformed = [], [], []
    scanned = 0
    ruled = set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for filename in sorted(filenames):
            if not filename.endswith(".md"):
                continue
            path = os.path.join(dirpath, filename)
            rel = os.path.relpath(path, root).replace("\\", "/")
            scanned += 1
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError as exc:
                malformed.append({"path": rel, "source": "file", "problem": "unreadable: %s" % exc})
                continue
            triggers = [("frontmatter", t) for t in frontmatter_triggers(text, rel, malformed)]
            triggers += [("comment", unquote(m)) for m in COMMENT.findall(prose_only(text))]
            if not triggers:
                continue
            ruled.add(rel)
            rows = []
            for source, trigger in triggers:
                if not trigger:
                    malformed.append({"path": rel, "source": source,
                                      "problem": "retire-when comment carries no trigger"})
                    continue
                bucket, kind, reason = evaluate(trigger, ctx)
                rows.append((bucket, dict(path=rel, source=source, trigger=trigger, kind=kind, reason=reason)))
            has_fired = any(bucket == "fired" for bucket, _ in rows)
            for bucket, row in rows:
                if bucket == "fired":
                    fired.append(row)
                elif bucket == "live":
                    if not has_fired:
                        live.append(row)
                else:
                    malformed.append({"path": rel, "source": row["source"],
                                      "problem": row["reason"], "trigger": row["trigger"]})
    return {"scanned": scanned, "rules": len(ruled), "fired": fired, "live": live, "malformed": malformed}


def _review_scope(claude_root):
    """Every top-level `CLAUDE*.md`, every `rules/**/*.md`, and top-level `auto-memory/*.md` except the MEMORY.md index:
    the instruction files a session loads before any search, plus hot memory."""
    paths = [os.path.join(claude_root, name) for name in (sorted(os.listdir(claude_root)) if os.path.isdir(claude_root) else [])
             if name.startswith("CLAUDE") and name.endswith(".md")]
    for dirpath, dirnames, filenames in os.walk(os.path.join(claude_root, "rules")):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        paths.extend(os.path.join(dirpath, name) for name in sorted(filenames) if name.endswith(".md"))
    memory = os.path.join(claude_root, "auto-memory")
    if os.path.isdir(memory):
        paths.extend(os.path.join(memory, name) for name in sorted(os.listdir(memory))
                     if name.endswith(".md") and name != "MEMORY.md"
                     and os.path.isfile(os.path.join(memory, name)))
    return paths


def review_due(claude_root, today):
    """Fired `review-by` rows inside the review scope; `today` is YYYY-MM-DD.

    The SessionStart due line's view (`tools/self_improvement_due.py`).
    An unreadable file is skipped here; the full `scan` reports it."""
    rows = []
    for path in _review_scope(claude_root):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        rel = os.path.relpath(path, claude_root).replace("\\", "/")
        triggers = frontmatter_triggers(text, rel, []) + [unquote(m) for m in COMMENT.findall(prose_only(text))]
        for trigger in triggers:
            if trigger and REVIEW_RE.match(trigger):
                bucket, _, reason = evaluate(trigger, {"today": today})
                if bucket == "fired":
                    rows.append({"path": rel, "trigger": trigger, "reason": reason})
    return rows


def report(result, ctx):
    print("== Rule retirement scan ==")
    print("root: %s   markdown scanned: %d   rules with a trigger: %d"
          % (ctx["root"], result["scanned"], result["rules"]))
    print("today: %s" % ctx["today"])
    for label, key in (("DUE FOR REVIEW — check each file's claims (/autolearn, Due reviews)", "fired"),
                       ("MALFORMED — reported, not skipped", "malformed")):
        rows = result[key]
        print("\n%s: %d" % (label, len(rows)))
        for row in rows[:PRINT_LIMIT]:
            detail = row.get("reason") or row.get("problem", "")
            print("  %-60s %s" % (row["path"], detail))
        if len(rows) > PRINT_LIMIT:
            print("  ... %d more" % (len(rows) - PRINT_LIMIT))
    print("\nLIVE — trigger not yet met: %d" % len(result["live"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan codified rules for fired retirement triggers.")
    parser.add_argument("--root", default=".claude")
    parser.add_argument("--json", dest="json_path")
    parser.add_argument("--today", help="YYYY-MM-DD (default: today)")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.root):
        print("UNKNOWN: root %s is not a directory" % args.root)
        return 2

    input_errors = []
    today = args.today or datetime.date.today().isoformat()
    if args.today:
        try:
            datetime.date.fromisoformat(today)
        except ValueError:
            input_errors.append({"path": args.today, "source": "input",
                                 "problem": "--today is not a real YYYY-MM-DD date: %s" % args.today})

    ctx = {"root": args.root, "today": today}

    if input_errors:
        result = {"scanned": 0, "rules": 0, "fired": [], "live": [], "malformed": input_errors}
    else:
        result = scan(args.root, ctx)
    result["generated"] = today
    result["root"] = args.root
    result["inputs"] = {"today": today}
    report(result, ctx)
    if args.json_path:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_path)), exist_ok=True)
        with open(args.json_path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(result, handle, indent=2, sort_keys=True)
        print("\njson: %s" % args.json_path)
    if result["malformed"]:
        return 2
    return 1 if result["fired"] else 0


if __name__ == "__main__":
    sys.exit(main())
