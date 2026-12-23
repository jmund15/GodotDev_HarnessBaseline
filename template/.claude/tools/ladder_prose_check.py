#!/usr/bin/env python3
"""Fail when a Role guidance `±` cell carries run narrative instead of a model tendency.

The ladder is a routing table an orchestrator reads at a glance. Its header has always said numbers,
dates and campaign narrative live in the Obsidian boards -- but nothing enforced it, so every
comparison appended one more "on the N-lens audit it ..." clause and the table drifted toward a
changelog. This checks the half a machine can see: dates, wall-clock figures, arm/lens counts, and
links to per-run write-ups. It cannot judge whether a clause reads as a tendency; that is the
author's job, and the header states the test. It also fails a cell naming a registry family no ladder
row covers: a comparison must lead the reader to a row.

An effort cell's segments (` · `) name their work shapes by the terms of the Terms table
(`commands/ladder_ingest.md` §Work-shape terms, so no reader of the ladder loads it), exactly: an item the table
does not define fails, and a row whose cells name no shape of a tier it claims fails. Coverage is a fact the table
states, never a word list over prose.

Exit 0 clean, 1 with findings, 2 if the table cannot be read (a silent pass on an unreadable file
would make this check indistinguishable from a clean one).

Run: python3 .claude/tools/ladder_prose_check.py [ladder [terms file]]
"""
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HEADING = "## Role guidance"
TERMS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "commands", "ladder_ingest.md")
# The line that opens the Terms table.
TERMS_MARKER = "Terms the cells use"

# Each: (name, pattern, why it is run narrative rather than a tendency).
BANNED = [
    ("date", r"\b20\d\d-\d\d-\d\d\b",
     "a date pins the clause to one run; a tendency has no date"),
    ("wall-clock", r"\b\d+(?:\.\d+)?\s*(?:min|minutes|hours|hrs|sec|seconds)\b",
     "a duration is one run's measurement -- say 'slow' and what it is slow relative to"),
    ("arm/lens count", r"\b\d+\s*-?\s*(?:lens|arm|arms|lenses)\b",
     "the shape of one comparison, not a property of the model"),
    # `×` (U+00D7) as well as ASCII `x`: the cell that first evaded this check wrote `2× tokens`.
    ("multiplier", r"~?\d+(?:\.\d+)?\s*[x×](?![\w-])",
     "a measured ratio against whatever else ran that day"),
    ("evidence-file link", r"`evidence_[a-z0-9_]+`",
     "a per-run write-up; fold the durable half into the clause and drop the link"),
    ("battery task id", r"\bT\d+[A-Za-z]?\b",
     "the boards are keyed by task id and the header says so once — a ± cell citing one is "
     "repeating the trace path instead of stating the tendency"),
    ("score", r"\b\d+\s*/\s*\d+\b",
     "a board figure; state the work this row is the cheapest reliable pick for, the strongest pick for, or where it fails"),
    ("board-point delta", r"\b\d+(?:\s*[–-]\s*\d+)?\s*points?\b",
     "a board figure; say what it means for a pin instead"),
    ("fraction", r"[¼½¾⅓⅔]",
     "a measured ratio against another row; say cheap or costly for the work"),
    ("price", r"\$\s?\d|per million tokens",
     "registry `price` owns prices; the `cost` column carries the pick-relevant half"),
]

# Effort levels belong to the `effort` column alone; a `±` cell that names one is a second home that drifts
# from it, and pins an effort the reader should weigh case by case.
RUNG = r"(?:low|medium|high|xhigh|max)"
PM_BANNED = [
    ("effort level", r"`" + RUNG + r"`|·" + RUNG + r"\b|\bxhigh\b|\b" + RUNG + r"\s+effort\b",
     "the `effort` column owns every effort level; compare with another row by family and scope, not by its effort"),
]

COLUMN_RULES = {"±": PM_BANNED, "effort": []}

TOP_LEVEL_BANNED = [
    ("authoring heading", r"Authoring an entry"),
    ("ingest edit rule", r"Every ingest rewrites"),
    ("comparison edit rule", r"comparison earns an edit"),
    ("version-pooling edit rule", r"Replacing an older cell is a normal edit"),
    ("candidate promotion rule", r"A claim reaches this file only"),
    ("version takeover rule", r"takes over its family's row"),
    ("owner-claim rule", r"owner's statement that a row"),
    ("contradicting-cell rule", r"contradicts an? (?:effort level|rung)"),
    ("authority rule", r"may edit any cell"),
    ("ingest proposal rule", r"proposes a change with its evidence"),
    ("cost-axis scoring rule", r"counted apart"),
]

# Retired authority lines: `/ladder_ingest`'s authority rule replaced each, so none moves anywhere.
RETIRED = [
    ("no-row rule", r"No row means no measured capability"),
    ("candidates file", r"ladder_candidates"),
    ("battery gate", r"until a battery scores it"),
]


# Both tendency columns are checked. `effort` is not decoration: it says which rung to pin, in the
# same voice as `±`, and it was where every banned figure went once `±` alone was enforced. A rule
# that binds one of two adjacent cells relocates the prose instead of removing it.
CHECKED_COLUMNS = ("±", "effort")


def cells(path):
    """(line, model, column, text) per checked cell of the Role guidance table, None if unreadable.

    The table SCAN is `model_registry.parse_ladder_rows` — the same single reader this session
    consolidated two copies into. Writing a third here would have re-created the defect while the
    commit message claimed to have removed it.

    Line numbers are recovered separately because that reader returns cells, not positions, and a
    finding a reader cannot navigate to is a finding they will not act on.
    """
    if not os.path.isfile(path):
        return None                 # unreadable is INDETERMINATE (exit 2), never a clean pass
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import model_registry           # noqa: E402 - late, so this stays runnable from any cwd

    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    rows = model_registry.parse_ladder_rows(lines, ("model",) + CHECKED_COLUMNS, HEADING)
    if not rows:
        return None if not _has_table(lines) else []

    out = []
    for row in rows:
        needle = "| %s " % row["model"]
        line_no = next((i for i, raw in enumerate(lines, 1) if raw.startswith(needle)), 0)
        for col in CHECKED_COLUMNS:
            out.append((line_no, row["model"], col, row.get(col) or ""))
    return out


def dangling_names(path, data=None):
    """(line, model, column, family) per checked cell naming a registry family no ladder row covers.

    A cell may compare its row with another by family name; the name must lead the reader to a row.
    """
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import model_registry           # noqa: E402

    data = data if data is not None else model_registry.load()
    with open(path, encoding="utf-8") as fh:
        rows = model_registry.parse_ladder_rows(fh.readlines(), ("model",) + CHECKED_COLUMNS, HEADING)
    covered = set()
    for row in rows:
        covered.update(model_registry.ladder_members(row["model"]))
        covered.update(m.get("family") for m in model_registry.ladder_rows(row["model"], data))
    loose = {str(m.get("family", "")).lower() for m in data["models"]} - {str(c).lower() for c in covered} - {""}
    out = []
    for line_no, model, col, text in cells(path) or []:
        for name in sorted(loose):
            if re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(name), text, re.I):
                out.append((line_no, model, col, name))
    return out


def _model_registry():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import model_registry           # noqa: E402
    return model_registry


def _norm(text):
    """A term as compared: case, hyphens and spacing never tell two terms apart."""
    return " ".join(re.sub(r"[-_]", " ", text.lower()).split())


def terms(path=None):
    """({normalized term: [tier/shape, ...]}, [problem]) from the Terms table, None when `path` has none.

    The table (`term | covers | meaning`, under the `Terms the cells use` line of `TERMS_FILE`) is the one place
    that names the work shapes of each tier. `covers` lists the `tier/shape` pairs a term names, or `—`; the shapes
    a tier needs are the ones its terms cover. The rows go through `parse_ladder_rows`, the single reader of the
    ladder's tables, given the table's lines under a heading of their own."""
    registry = _model_registry()
    with open(path or TERMS_FILE, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    start = next((i for i, raw in enumerate(lines) if raw.startswith(TERMS_MARKER)), None)
    if start is None:
        return None
    block = ["## Terms"]
    for raw in lines[start + 1:]:
        if raw.startswith("## "):
            break
        block.append(raw)
    rows = registry.parse_ladder_rows(block, ("term", "covers", "meaning"), "## Terms")
    if not rows:
        return None
    table, problems = {}, []
    tiers = set(registry.TIER_ORDER) | {"supplementary"}
    for row in rows:
        key, covers = _norm(row["term"]), []
        if not key or ", " in row["term"] or re.search(r"\sand\s", key):
            problems.append("term %r holds a comma or ` and `, which the cell grammar reads as a list" % row["term"])
        if key in table:
            problems.append("term %r is defined twice" % row["term"])
        for token in ([] if row["covers"] in ("—", "-") else [t.strip() for t in row["covers"].split(",")]):
            tier, _, shape = token.partition("/")
            if tier not in tiers or not shape:
                problems.append("term %r covers %r, which is not `tier/shape` of a registry tier or `supplementary`"
                                % (row["term"], token))
            else:
                covers.append(token)
        table[key] = covers
    return table, problems


def segment_items(segment):
    """The work-shape items one effort-cell segment names, None when it does not open with a backticked effort.

    A segment is `` `rung` `` or `` `rung`–`rung` ``, then its shapes joined by `, ` or ` and `. Parenthetical
    notes, `, higher ...` and anything after a `;` carry no shape."""
    match = re.match(r"`[^`]+`(?:–`[^`]+`)?\s*(.*)$", segment.strip(), re.S)
    if not match:
        return None
    depth, kept = 0, []
    for char in match.group(1):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            kept.append(char)
    head = re.split(r";|,\s*higher\b", "".join(kept), maxsplit=1)[0]
    return [item.strip() for item in re.split(r",|\s+and\s+", head) if item.strip()]


def lookup(item, table):
    """The `covers` list of the term `item` names (a plural counts as its singular), None when undefined."""
    key = _norm(item)
    for candidate in (key, key[:-1] if key.endswith("s") else None, key[:-2] if key.endswith("es") else None):
        if candidate in table:
            return table[candidate]
    return None


def effort_segments(path):
    """(line, model, [(segment, items or None)]) per ladder row's effort cell."""
    return [(line, model, [(seg, segment_items(seg)) for seg in text.split(" · ")])
            for line, model, col, text in cells(path) or [] if col == "effort"]


def term_problems(path, table=None):
    """(line, model, text, why) per effort-cell segment that names no shape, opens with no effort, or names an item
    the Terms table does not define. `why` is `no effort`, `no shape` or `undefined`."""
    table = table if table is not None else (terms() or ({}, []))[0]
    out = []
    for line_no, model, segments in effort_segments(path):
        for segment, items in segments:
            if items is None:
                out.append((line_no, model, segment, "no effort"))
            elif not items:
                out.append((line_no, model, segment, "no shape"))
            else:
                out += [(line_no, model, item, "undefined") for item in items if lookup(item, table) is None]
    return out


def coverage_gaps(path, data=None, table=None):
    """(line, model, tier, shape or None, terms) per shape of a claimed tier that no segment of the row's effort cell
    names by a defined term. A tier holding no shape in the Terms table has `None` for its shape.

    A row's effort cell names a start effort for every shape of every tier its registry rows claim, measured or
    not, so no reader guesses an effort at dispatch. A `supplementary` tier is an added review seat: the table's
    `supplementary` shapes."""
    registry = _model_registry()
    data = data if data is not None else registry.load()
    table = table if table is not None else (terms() or ({}, []))[0]
    shapes = {}
    for term, covers in table.items():
        for token in covers:
            tier, _, shape = token.partition("/")
            shapes.setdefault(tier, {}).setdefault(shape, []).append(term)
    out = []
    for line_no, model, segments in effort_segments(path):
        named = {token for _, items in segments for item in items or [] for token in lookup(item, table) or []}
        members = registry.ladder_rows(model, data)
        roles = {r for m in members for r in (m.get("roles") or [])}
        supplementary = {r for m in members for r in (m.get("supplementary") or [])} - roles
        for tier in sorted(roles | supplementary):
            home = "supplementary" if tier in supplementary else tier
            held = shapes.get(home, {})
            if not held:
                out.append((line_no, model, tier, None, []))
            out += [(line_no, model, tier, shape, held[shape]) for shape in sorted(held)
                    if "%s/%s" % (home, shape) not in named]
    return out


def avoided_efforts(path, data=None):
    """(line, model, effort) per effort an effort cell names that every current registry row of its family avoids.

    A retired version (`lifecycle` other than current) stays out: it carries no avoid list and no pin reaches it."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import model_registry           # noqa: E402

    data = data if data is not None else model_registry.load()
    out = []
    for line_no, model, col, text in cells(path) or []:
        if col != "effort":
            continue
        members = model_registry.ladder_rows(model, data)
        members = [m for m in members if m.get("lifecycle") == "current"] or members
        if not members:
            continue
        avoided = set.intersection(*(set((m.get("effort") or {}).get("avoid") or []) for m in members))
        for level in sorted({m.group(1) for m in re.finditer(r"`(" + RUNG + r")`", text)} & avoided):
            out.append((line_no, model, level))
    return out


def _has_table(lines):
    """Is there a Role guidance table at all? Distinguishes 'no rows' from 'no table'."""
    return any(raw.strip() == HEADING for raw in lines)


def main(argv, data=None):
    path = argv[0] if argv else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "reference", "model_ladder_evidence.md")
    try:
        rows = cells(path)
    except OSError as exc:
        print("cannot read %s: %s" % (path, exc))
        return 2
    if rows is None:
        print("cannot read the Role guidance table (absent file, or a missing %s column): %s"
              % (" / ".join(CHECKED_COLUMNS), path))
        return 2
    if not rows:
        print("Role guidance table has no data rows in %s" % path)
        return 2

    terms_file = argv[1] if len(argv) > 1 else TERMS_FILE
    table = terms(terms_file)
    if table is None:
        print("cannot read the Terms table (a `term | covers | meaning` table under the `%s` line): %s"
              % (TERMS_MARKER, terms_file))
        return 2
    table, table_problems = table
    if table_problems:
        print("\n".join("%s  Terms table: %s" % (terms_file, problem) for problem in table_problems))
        return 2

    bad = 0
    with open(path, encoding="utf-8") as handle:
        source_lines = handle.readlines()
    for line_no, source_line in enumerate(source_lines, 1):
        for name, pat in TOP_LEVEL_BANNED:
            if re.search(pat, source_line, re.I):
                bad += 1
                print("%s:%d  top-level  %s -- move it to `.claude/commands/ladder_ingest.md`"
                      % (path, line_no, name))
        for name, pat in RETIRED:
            if re.search(pat, source_line, re.I):
                bad += 1
                print("%s:%d  retired  %s -- delete it; `/ladder_ingest`'s authority rule replaced it"
                      % (path, line_no, name))
    for line, model, col, cell in rows:
        for name, pat, why in BANNED + COLUMN_RULES.get(col, []):
            for m in re.finditer(pat, cell, re.I):
                bad += 1
                print("%s:%d  %s  [%s]  %s %r -- %s"
                      % (path, line, model.split("(")[0].strip(), col, name, m.group(0), why))
    for line, model, col, name in dangling_names(path, data):
        bad += 1
        print("%s:%d  %s  [%s]  names %r, which no ladder row covers -- compare with a row the reader can find"
              % (path, line, model.split("(")[0].strip(), col, name))
    for line, model, text, why in term_problems(path, table):
        bad += 1
        print("%s:%d  %s  [effort]  %s -- name each shape by a term of the Terms table, exactly"
              % (path, line, model.split("(")[0].strip(), {
                  "undefined": "%r is no term the Terms table defines" % text,
                  "no shape": "segment %r names no shape" % text,
                  "no effort": "segment %r does not open with a backticked effort" % text}[why]))
    for line, model, tier, shape, held in coverage_gaps(path, data, table):
        bad += 1
        print("%s:%d  %s  [effort]  claims %s but %s -- name one, marked (unmeasured) when no source measured it"
              % (path, line, model.split("(")[0].strip(), tier,
                 "the Terms table defines no shape for it" if shape is None
                 else "no segment names its %s shape (terms: %s)" % (shape, ", ".join(held))))
    for line, model, level in avoided_efforts(path, data):
        bad += 1
        print("%s:%d  %s  [effort]  names `%s`, which the row's registry effort.avoid lists -- end the range or "
              "move the shape to an effort the row allows" % (path, line, model.split("(")[0].strip(), level))
    print("\n%d cell(s) checked across %s, %d prose-contract hit(s)"
          % (len(rows), " + ".join(CHECKED_COLUMNS), bad))
    if bad:
        print("These cells state what the model TENDS to do and which effort to pin. Rewrite the "
              "clause as a tendency, or drop it -- see `.claude/commands/ladder_ingest.md`.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
