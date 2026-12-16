"""Scan codified rules for fired retirement triggers.

A codified rule may carry a retirement trigger (`/codify` Step 6); a file
without one is intentionally unmarked and yields no row. A trigger is a
`retire_when:` frontmatter field on a memory file, or a
`<!-- retire-when: ... -->` comment beside a rule that lives in a command,
skill or rules file. This scanner evaluates those triggers against supplied
evidence and reports which rules are past their trigger.

Trigger kinds (one per trigger string):

    review-by: YYYY-MM-DD                fires when --today is on or after the date

The evidence kind below is the other one. A trigger written in a retired kind (`claude >= X`,
`tool:<name> absent`, `load_census budget <name> under X`, `model-rule: <JSON>`) is reported
malformed with its stand-in kinds named, and retires nothing. A model-compensating rule is a
registry driver note: the scan lists each note with its `removeWhen`, and each owner probation
mark, each with its model's escape-row count, under `driver_notes` (from --registry, default <root>/reference/external_models.json), so an
ablation run can judge them. Missing, invalid or unresolved registry evidence is `undecidable`.

The evidence kind is its own comment, beside the rule it judges (`/codify` Step 6):

    <!-- basis: thin|reasoned; reverses-if: <the observation, in prose>;
         review-when: <source> [<field>:<value>]... since:<YYYY-MM-DD> >= <N> -->

It fires when the source holds N or more units dated on or after `since:` that match every field; a value
written `!<value>` matches every unit that the plain value does not. `since:`
is required: a count with no start date counts history the rule already saw and re-fires after its first
crossing. `N` is a positive integer. The prose of `reverses-if:` holds neither `; review-when:` nor `-->`.
A missing part, a basis other than `thin` or `reasoned`, an unknown source or an unknown field is malformed.

    source   unit counted                          fields (all exact unless noted)
    escape   escape-log rows                       path (fnmatch over `paths`), mandate, model, tier,
                                                   domain (member), writer
    ledger   reviews: distinct (stage, subject,    mandate, stage, model, seat, outcome
             ts) of review-ledger rows
    yield    archived Workflow seat rows           mandate (key in `mandates`), seat, model
                                                   (`author_model`), domain (member)
    tasks    task records, by `opened`             rigor, mode, path (fnmatch over `scope.files`)

An absent source counts zero and is reported `absent`; a source that exists and cannot be read in full, a
corrupt row included, is undecidable. A fired evidence marker is due at one: its author already chose the count.

Evidence that was not supplied makes a trigger **undecidable**, never live and
never fired. Malformed frontmatter and unparseable trigger strings are
reported in their own bucket for the same reason.

    python3 .claude/tools/rule_retirement.py [--root .claude] [--json <path>]
        [--today YYYY-MM-DD] [--escape-log <path>] [--ledger <path>] [--yield-archive <path>]
        [--tasks-dir <path>] [--registry <path>]

Each source path defaults to its owner's resolver (`escape_log.log_path`, `review_ledger.ledger_path`,
`orchestration_metrics.ARCHIVE`, `task_record.record_dir`). A source loads only when a marker names it.

Exit: 2 when any malformed row exists, 1 when any rule fired, else 0.

Consumer: `/autolearn` (proposes the retirements it lists and the driver notes whose `removeWhen` the
evidence now meets).
"""
import argparse
import datetime
import fnmatch
import json
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
from _checkout_root import harness_root  # noqa: E402
from _git_run import run as git_run  # noqa: E402

PRINT_LIMIT = 20
# `plans`: a plan is an execution contract, not a rule surface, so a marker it quotes is data.
SKIP_DIRS = {".git", "__pycache__", "node_modules", "scratch", "cache", ".cache",
             "worktrees", "logs", "retired", "plans"}

FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
RETIRE_FIELD = re.compile(r"^[ \t]*retire_when:[ \t]*(.*)$", re.M)
LIST_ITEM = re.compile(r"^[ \t]*-[ \t]*(.+?)[ \t]*$")
COMMENT = re.compile(r"<!--[ \t]*retire-when:[ \t]*(.*?)[ \t]*-->", re.S)
EVIDENCE = re.compile(r"<!--[ \t]*basis:[ \t]*(.*?)[ \t]*-->", re.S)
EVIDENCE_WHEN = re.compile(r"^(\S+)((?:\s+[A-Za-z_]+:\S+)*?)\s+since:(\S+)\s*>=\s*(\S+)$")
EVIDENCE_FIELDS = {
    "escape": ("path", "mandate", "model", "tier", "domain", "writer"),
    "ledger": ("mandate", "stage", "model", "seat", "outcome"),
    "yield": ("mandate", "seat", "model", "domain"),
    "tasks": ("rigor", "mode", "path"),
}
FENCED = re.compile(r"^[ \t]*```.*?^[ \t]*```[ \t]*$", re.S | re.M)
INLINE_CODE = re.compile(r"`[^`\n]*`|<!--.*?-->", re.S)


def prose_only(text):
    """Blank code examples without stripping backticks inside a live marker."""
    return INLINE_CODE.sub(lambda m: m.group(0) if m.group(0).startswith("<!--") else "",
                           FENCED.sub("", text))


REVIEW_RE = re.compile(r"^review-by:\s*(\d{4}-\d{2}-\d{2})$")
RETIRED_KIND_RE = re.compile(r"^(?:claude\s*>=|tool:\s*\S+\s+absent$|load_census\s+budget\s|model-rule:)")
RETIRED_FLAGS = ("--tools", "--client-version", "--census")


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.strip()


def evaluate(trigger, ctx):
    """Return (bucket, kind, reason) for one trigger string."""
    match = REVIEW_RE.match(trigger)
    if match:
        due = match.group(1)
        if ctx["today"] >= due:
            return "fired", "review-by", "review date %s reached (today %s)" % (due, ctx["today"])
        return "live", "review-by", "review date %s not reached (today %s)" % (due, ctx["today"])
    if RETIRED_KIND_RE.match(trigger):
        return "malformed", "retired", ("retired trigger kind %r: write `review-by: YYYY-MM-DD` or a "
                                        "`<!-- basis: ... -->` evidence marker" % trigger)
    return "malformed", "unknown", "trigger matches no known kind: %r" % trigger


def parse_evidence(inner):
    """(spec, None) for a well-formed evidence marker body, else (None, the problem). `inner` is the text
    between `<!-- basis:` and `-->`."""
    head, sep, rest = inner.partition(";")
    basis = head.strip()
    if basis not in ("thin", "reasoned"):
        return None, "evidence basis must be thin or reasoned, got %r" % basis
    rest = rest.strip()
    if not sep or not rest.startswith("reverses-if:"):
        return None, "evidence marker needs `reverses-if:` after the basis"
    parts = re.split(r";[ \t]*review-when:", rest[len("reverses-if:"):])
    if len(parts) == 1:
        return None, "evidence marker needs `; review-when:` after the reverses-if prose"
    if len(parts) > 2:
        return None, "the reverses-if prose holds `; review-when:`"
    if not parts[0].strip():
        return None, "reverses-if names no observation"
    found = EVIDENCE_WHEN.match(parts[1].strip())
    if not found:
        return None, "review-when needs `<source> [<field>:<value>]... since:<YYYY-MM-DD> >= <N>`"
    source, raw_filters, since, need = found.groups()
    if source not in EVIDENCE_FIELDS:
        return None, "unknown evidence source %r (one of %s)" % (source, ", ".join(sorted(EVIDENCE_FIELDS)))
    try:
        datetime.date.fromisoformat(since)
    except ValueError:
        return None, "since: %r is not a real YYYY-MM-DD date" % since
    if not need.isdigit() or int(need) < 1:
        return None, "N must be a positive integer, got %r" % need
    filters = []
    for token in raw_filters.split():
        name, _, value = token.partition(":")
        if name not in EVIDENCE_FIELDS[source]:
            return None, "unknown field %r for source %s" % (name, source)
        if any(name == seen for seen, _ in filters):
            return None, "field %r appears twice" % name
        if value == "!":
            return None, "field %r negates no value" % name
        filters.append((name, value))
    return {"basis": basis, "source": source, "filters": filters, "since": since, "need": int(need)}, None


def _absent():
    return {"status": "absent", "rows": []}


def _undecidable(reason):
    return {"status": "undecidable", "rows": [], "reason": reason}


def _read_file_source(path, read):
    if not os.path.exists(path):
        return _absent()
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        rows, unread = read(path)
    except OSError as exc:
        return _undecidable("%s unreadable: %s" % (path, exc.__class__.__name__))
    if unread:
        return _undecidable("%s holds %d row(s) that could not be read" % (path, unread))
    return {"status": "present", "rows": rows}


def _load_jsonl(path):
    import review_ledger
    from pathlib import Path
    rows, corrupt, problem = review_ledger.read_rows(Path(path))
    if problem:
        raise OSError(problem)
    return rows, corrupt


def _escape_mandate(row):
    import escape_log
    return escape_log.mandate_of(row)


def _load_escape(paths):
    import escape_log
    return _read_file_source(paths.get("escape_log") or escape_log.log_path(), _load_jsonl)


def _load_ledger(paths):
    import review_ledger
    from pathlib import Path
    path = paths.get("ledger") or review_ledger.ledger_path(Path(os.environ.get("CLAUDE_PROJECT_DIR") or harness_root()))
    return _read_file_source(path, _load_jsonl)


def _load_yield(paths):
    import orchestration_metrics
    path = paths.get("yield_archive") or orchestration_metrics.ARCHIVE
    if not os.path.exists(path) and not os.path.exists(path + ".1"):
        return _absent()
    if os.path.exists(path):
        try:
            with open(path, "rb") as handle:
                handle.read(1)
        except OSError as exc:
            return _undecidable("%s unreadable: %s" % (path, exc.__class__.__name__))
    return {"status": "present", "rows": orchestration_metrics.archive_rows(archive=path)[0]}


def _read_task_records(directory):
    """(records, count of `.json` files that are not a readable object)."""
    records, unread = [], 0
    for name in sorted(os.listdir(directory)):
        if name.endswith(".json"):
            try:
                with open(os.path.join(directory, name), encoding="utf-8") as handle:
                    record = json.load(handle)
            except (OSError, ValueError):
                unread += 1
                continue
            if isinstance(record, dict):
                records.append(record)
            else:
                unread += 1
    return records, unread


def _load_tasks(paths):
    import task_record
    directory = paths.get("tasks_dir") or task_record.record_dir()
    if not os.path.exists(directory):
        return _absent()
    try:
        records, unread = _read_task_records(directory)
    except OSError as exc:
        return _undecidable("%s unreadable: %s" % (directory, exc.__class__.__name__))
    if unread:
        return _undecidable("%s holds %d record(s) that could not be read" % (directory, unread))
    return {"status": "present", "rows": records}


def _day(value):
    return value[:10] if isinstance(value, str) else None


def _member(value, wanted):
    return wanted in value if isinstance(value, (list, tuple)) else value == wanted


def _yield_date(row):
    import orchestration_metrics
    return orchestration_metrics.row_date(row)


def _yield_seat(row):
    block = row.get("seat_overlap")
    return block.get("key") if isinstance(block, dict) else None


def _yield_id(row):
    return "%s:%s" % (row.get("run"), row.get("label"))


def _task_files(row):
    files = (row.get("scope") or {}).get("files") if isinstance(row.get("scope"), dict) else None
    return files if isinstance(files, list) else []


def _plain(key):
    return lambda row: row.get(key)


EVIDENCE_SOURCES = {
    "escape": {"load": _load_escape, "date": lambda r: _day(r.get("ts")), "id": _plain("id"),
               "match": {"path": lambda r, v: any(fnmatch.fnmatchcase(p, v) for p in r.get("paths") or []),
                         "mandate": lambda r, v: _escape_mandate(r) == v,
                         "model": lambda r, v: r.get("authorModel") == v,
                         "tier": lambda r, v: r.get("tier") == v,
                         "domain": lambda r, v: _member(r.get("domain"), v),
                         "writer": lambda r, v: r.get("writer") == v}},
    "ledger": {"load": _load_ledger, "date": lambda r: _day(r.get("ts")),
               "id": lambda r: "%s %s %s" % (r.get("stage"), r.get("subject"), r.get("ts")),
               "match": {name: (lambda r, v, n=name: r.get(n) == v)
                         for name in EVIDENCE_FIELDS["ledger"]}},
    "yield": {"load": _load_yield, "date": _yield_date, "id": _yield_id,
              "match": {"mandate": lambda r, v: v in (r.get("mandates") or {}),
                        "seat": lambda r, v: _yield_seat(r) == v,
                        "model": lambda r, v: r.get("author_model") == v,
                        "domain": lambda r, v: _member(r.get("domain"), v)}},
    "tasks": {"load": _load_tasks, "date": lambda r: _day(r.get("opened")), "id": _plain("task_id"),
              "match": {"rigor": lambda r, v: r.get("rigor") == v,
                        "mode": lambda r, v: r.get("mode") == v,
                        "path": lambda r, v: any(fnmatch.fnmatchcase(p, v) for p in _task_files(r))}},
}


def load_source(name, ctx):
    """The named source's rows and status, loaded once per run."""
    cache = ctx.setdefault("sources", {})
    if name not in cache:
        try:
            cache[name] = EVIDENCE_SOURCES[name]["load"](ctx.get("paths") or {})
        except Exception as exc:  # an owner that cannot import or read is undecidable, never a crash
            cache[name] = _undecidable("%s: %s" % (exc.__class__.__name__, exc))
    return cache[name]


def evaluate_evidence(inner, ctx):
    """(bucket, reason, extra) for one evidence marker body."""
    spec, problem = parse_evidence(inner)
    if problem:
        return "malformed", problem, {}
    name = spec["source"]
    source = load_source(name, ctx)
    label = " ".join([name] + ["%s:%s" % f for f in spec["filters"]] + ["since:" + spec["since"]])
    if source["status"] == "undecidable":
        return "undecidable", "%s: source undecidable (%s)" % (label, source["reason"]), {"evidence_source": "undecidable"}
    table = EVIDENCE_SOURCES[name]
    counted = {}
    for row in source["rows"]:
        date = table["date"](row)
        if date and date >= spec["since"] and all(
                (not table["match"][f](row, v[1:])) if v.startswith("!") else table["match"][f](row, v)
                for f, v in spec["filters"]):
            counted.setdefault(table["id"](row), row)
    ids = sorted(str(key) for key in counted)
    count = len(ids)
    shown = ", ".join(ids[:PRINT_LIMIT]) + (" (+%d more)" % (count - PRINT_LIMIT) if count > PRINT_LIMIT else "")
    bucket = "fired" if count >= spec["need"] else "live"
    reason = "%s: count %d %s %d%s" % (label, count, ">=" if bucket == "fired" else "<", spec["need"],
                                       "; ids %s" % shown if ids else "")
    return bucket, reason, {"count": count, "need": spec["need"], "ids": ids, "evidence_source": source["status"]}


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
    fired, live, undecidable, malformed = [], [], [], []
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
            markers = EVIDENCE.findall(prose_only(text))
            if not triggers and not markers:
                continue
            ruled.add(rel)
            for inner in markers:
                bucket, reason, extra = evaluate_evidence(inner, ctx)
                row = dict(extra, path=rel, source="comment", trigger="basis: " + inner, kind="evidence",
                           reason=reason)
                if bucket == "malformed":
                    malformed.append({"path": rel, "source": "comment", "problem": reason,
                                      "trigger": row["trigger"]})
                else:
                    {"fired": fired, "live": live, "undecidable": undecidable}[bucket].append(row)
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
                elif bucket == "undecidable":
                    undecidable.append(row)
                else:
                    malformed.append({"path": rel, "source": row["source"],
                                      "problem": row["reason"], "trigger": row["trigger"]})
    return {"scanned": scanned, "rules": len(ruled), "fired": fired, "live": live,
            "undecidable": undecidable, "malformed": malformed}


def _marked_files(claude_root):
    """`.md` paths under `claude_root` holding `<!-- basis:`: the tracked set when git answers, else
    a walk, so a tree outside a repository is still judged."""
    try:
        proc = git_run(["grep", "-l", "-F", "<!-- basis:", "--", "*.md"], cwd=claude_root, timeout=None)
    except OSError:
        proc = None
    if proc is not None and proc.returncode in (0, 1):
        return [line.strip() for line in proc.text.splitlines() if line.strip()]
    found = []
    for dirpath, dirnames, filenames in os.walk(claude_root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for filename in sorted(filenames):
            if filename.endswith(".md"):
                path = os.path.join(dirpath, filename)
                try:
                    with open(path, encoding="utf-8", errors="replace") as handle:
                        if "<!-- basis:" in handle.read():
                            found.append(os.path.relpath(path, claude_root))
                except OSError:
                    continue
    return found


def evidence_due(claude_root, paths=None):
    """Fired and malformed evidence markers in tracked `.claude/**/*.md`, outside SKIP_DIRS.

    The SessionStart due line's view (`tools/self_improvement_due.py`): a marker reaches it from any
    location. Each row is `{"path", "bucket": "fired"|"malformed", "reason"|"problem", ...}`. `paths`
    overrides source paths as `main` does; the default is each owner's resolver. A marker whose source
    cannot be read is not due."""
    ctx = {"paths": paths or {}, "sources": {}}
    rows = []
    for rel in sorted(_marked_files(claude_root)):
        rel = rel.replace("\\", "/")
        if any(part in SKIP_DIRS for part in rel.split("/")[:-1]):
            continue
        try:
            with open(os.path.join(claude_root, rel), encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        for inner in EVIDENCE.findall(prose_only(text)):
            bucket, reason, extra = evaluate_evidence(inner, ctx)
            if bucket == "fired":
                rows.append(dict(extra, path=rel, bucket="fired", reason=reason))
            elif bucket == "malformed":
                rows.append({"path": rel, "bucket": "malformed", "problem": reason})
    return rows


def _review_scope(claude_root):
    """CLAUDE.md, every `rules/**/*.md`, and top-level `auto-memory/*.md` except the MEMORY.md index:
    the instruction files a session loads before any search, plus hot memory."""
    paths = []
    top = os.path.join(claude_root, "CLAUDE.md")
    if os.path.isfile(top):
        paths.append(top)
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

    The SessionStart due line's cheap view (`tools/self_improvement_due.py`): only review dates are judged.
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


def _model_escapes(model_id, escapes, registry):
    """`model_id`'s escape rows from the `escape` source `escapes`: the count and the newest row, or the source's
    status when it holds none to count (absent and undecidable stay distinct from a zero count)."""
    if escapes is None or escapes.get("status") != "present":
        return {"status": (escapes or {}).get("status") or "unattempted"}
    import model_registry
    mine = []
    for row in escapes["rows"]:
        try:
            found = model_registry.row_for_model(row.get("authorModel"), registry)
        except Exception:  # an unreadable model string is no row of this model
            found = None
        if found is not None and found["id"] == model_id:
            mine.append(row)
    mine.sort(key=lambda r: str(r.get("ts") or ""))
    return {"status": "present", "rows": len(mine),
            "newest": "%s %s" % (mine[-1].get("id"), mine[-1].get("ts")) if mine else None}


def driver_notes(path, escapes=None):
    """The registry's driver notes (each carries a `removeWhen`) and owner probation marks, as listing rows,
    each with its model's escape-row count from `escapes` (the `escape` evidence source).

    Nothing here decides: a note's `removeWhen` is its own removal observation, judged by an ablation
    run. A registry that cannot load is `undecidable` with an empty listing, never an empty `present` one."""
    out = {"status": "present", "path": path.replace("\\", "/"), "notes": [], "probation": []}
    try:
        import model_registry
        registry = model_registry.load(path=path)
    except Exception as exc:
        return dict(out, status="undecidable", reason="registry unreadable: %s: %s" % (exc.__class__.__name__, exc))
    for model in registry.get("models") or []:
        counted = _model_escapes(model["id"], escapes, registry)
        for note in model.get("driverNotes") or []:
            if isinstance(note, dict):
                out["notes"].append({"model": model["id"], "text": note.get("text"), "removeWhen": note["removeWhen"],
                                     "escapes": counted})
        for mark in model.get("probation") or []:
            if isinstance(mark, dict):
                try:
                    basis = model_registry.probation(model["id"], mark.get("tier"), data=registry)
                except Exception as exc:
                    basis = "unreadable (%s)" % exc
                out["probation"].append({"model": model["id"], "tier": mark.get("tier"), "basis": basis,
                                         "escapes": counted})
    return out


def _escape_phrase(escapes):
    if escapes["status"] != "present":
        return "escape rows %s" % escapes["status"]
    return "%d escape row(s)%s" % (escapes["rows"], "; newest %s" % escapes["newest"] if escapes["newest"] else "")


def report(result, ctx):
    print("== Rule retirement scan ==")
    print("root: %s   markdown scanned: %d   rules with a trigger: %d"
          % (ctx["root"], result["scanned"], result["rules"]))
    print("evidence: today=%s" % ctx["today"])
    for label, key in (("FIRED — past their trigger", "fired"),
                       ("MALFORMED — reported, not skipped", "malformed"),
                       ("UNDECIDABLE — evidence not supplied", "undecidable")):
        rows = result[key]
        print("\n%s: %d" % (label, len(rows)))
        for row in rows[:PRINT_LIMIT]:
            detail = row.get("reason") or row.get("problem", "")
            print("  %-60s %s" % (row["path"], detail))
        if len(rows) > PRINT_LIMIT:
            print("  ... %d more" % (len(rows) - PRINT_LIMIT))
    print("\nLIVE — trigger not yet met: %d" % len(result["live"]))
    for name, source in sorted(result.get("evidence_sources", {}).items()):
        detail = ("present %d rows" % source["rows"] if source["status"] == "present"
                  else source["status"] + (" (%s)" % source["reason"] if source.get("reason") else ""))
        print("evidence source %s: %s" % (name, detail))
    notes = result["driver_notes"]
    print("\nDRIVER NOTES: %d (%s)" % (len(notes["notes"]), notes["status"]))
    for row in notes["notes"][:PRINT_LIMIT]:
        print("  %-28s %s -- remove when: %s; %s"
              % (row["model"], str(row["text"])[:60], row["removeWhen"], _escape_phrase(row["escapes"])))
    for row in notes["probation"]:
        print("  %-28s probation(%s): %s; %s" % (row["model"], row["tier"], row["basis"], _escape_phrase(row["escapes"])))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan codified rules for fired retirement triggers.")
    parser.add_argument("--root", default=".claude")
    parser.add_argument("--json", dest="json_path")
    parser.add_argument("--today", help="YYYY-MM-DD (default: today)")
    parser.add_argument("--escape-log", help="escape log for `escape` markers (default: escape_log.log_path())")
    parser.add_argument("--ledger", help="review ledger for `ledger` markers (default: review_ledger.ledger_path())")
    parser.add_argument("--yield-archive",
                        help="orchestration archive for `yield` markers (default: orchestration_metrics.ARCHIVE)")
    parser.add_argument("--tasks-dir", help="task records for `tasks` markers (default: task_record.record_dir())")
    parser.add_argument("--registry",
                        help="registry whose driver notes are listed (default: reference/external_models.json under --root)")
    args, unknown = parser.parse_known_args(argv)
    retired = [arg for arg in unknown if arg.split("=", 1)[0] in RETIRED_FLAGS]
    if retired:
        print("RETIRED: %s no longer exists: write `review-by` or `<!-- basis: ... -->` triggers, which need no "
              "supplied evidence; a driver note's `removeWhen` is listed from the registry" % ", ".join(retired))
        return 2
    if unknown:
        parser.error("unrecognized arguments: %s" % " ".join(unknown))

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

    ctx = {
        "root": args.root,
        "today": today,
        "registry_path": args.registry or os.path.join(args.root, "reference", "external_models.json"),
        "paths": {"escape_log": args.escape_log, "ledger": args.ledger,
                  "yield_archive": args.yield_archive, "tasks_dir": args.tasks_dir},
        "sources": {},
    }

    if input_errors:
        result = {"scanned": 0, "rules": 0, "fired": [], "live": [],
                  "undecidable": [], "malformed": input_errors}
    else:
        result = scan(args.root, ctx)
    result["evidence_sources"] = {
        name: {"status": src["status"], "rows": len(src["rows"]),
               **({"reason": src["reason"]} if "reason" in src else {})}
        for name, src in ctx["sources"].items()}
    result["driver_notes"] = driver_notes(ctx["registry_path"], load_source("escape", ctx))
    result["generated"] = today
    result["root"] = args.root
    result["inputs"] = {
        "today": today,
        "registry_path": ctx["registry_path"].replace("\\", "/"),
    }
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
