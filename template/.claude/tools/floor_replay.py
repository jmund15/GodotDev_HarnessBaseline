#!/usr/bin/env python3
"""Replay this project's real Bash calls through the loss floor at two revisions.

    python3 .claude/tools/floor_replay.py --base <rev> --since <rev> [--newest N] [--limit N] [--json OUT]

Extracts every Bash tool call that an assistant row records from this project's session transcripts, nested subagent
and workflow transcripts included — the stores `session_digest.project_dirs` finds for every checkout of this
repository — and judges each with its recorded command and cwd through
`pre_bash_dispatch.decide` at the current tree and at `--base`. It prints each row whose verdict or deny reason
changed, with both results, then the totals. A changed deny reason or rewritten input is a changed row: an agent reads
or runs it.
`--session-evidence` also sends the recorded transcript and session id; the default omits them, because a check
that reads the live session's state would answer from replay-time state and charge that drift to the code. Each
judge also runs with every `CLAUDE_*` variable but `CLAUDE_PROJECT_DIR` removed and a home of its own.

The report's header names what both sides share so that a difference is the code's (`NORMALISED`): a reason names
the judged tree and the checkout's `.claude` as `<tree>` and the judge's home as `<home>`, and provider capacity, the
machine's live quota, is one planted `available` reading per probed transport in each judge's home
(`tools/provider_capacity.py`'s planted writer), restamped before it ages out, so no judge starts a live probe.

The judge runs in one child process per tree, at the same time, so each revision's own hooks decide and the current
tree is judged as it stands, uncommitted edits included. `--base` materializes that revision's whole `.claude`
through `git archive`, inside the repository's scratch folder, so both sides carry the data their code reads and
every git read answers for this checkout; `--base-tree` and `--tree` take a prepared `.claude`-shaped directory.
The child's `CLAUDE_PROJECT_DIR` stays this checkout: the floor is the revision under test, the project it guards
is the one being replayed.

`--since <rev>` keeps transcripts modified at or after that revision's commit time; it defaults to `--base`. A
transcript still being written adds calls between runs, so `--until <iso>` drops the rows stamped later, and a run
repeated with the same `--until` reads the same rows. The output names the newest row it read. `--store DIR` replaces transcript discovery for a proof.
`--newest N` and `--limit N` bound a run. Identical calls in one transcript (same command, cwd and session)
judge once.
"""
import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = Path(__file__).resolve()


@dataclass(frozen=True)
class Call:
    command: str
    cwd: str | None
    transcript: str | None
    session: str | None


@dataclass(frozen=True)
class Result:
    kind: str
    reason: str


def decision_of(output):
    """(kind, reason) for the hook output dict `pre_bash_dispatch.decide` returns (None is allow)."""
    hso = (output or {}).get("hookSpecificOutput") or {}
    kind = hso.get("permissionDecision")
    if kind in ("deny", "ask"):
        return Result(kind, hso.get("permissionDecisionReason") or "")
    if hso.get("updatedInput") is not None:
        return Result("rewrite", json.dumps(hso["updatedInput"], sort_keys=True))
    return Result("allow", hso.get("additionalContext") or "")


SKIP_KINDS = ("unreadable", "non_json", "non_assistant", "after_until")


@dataclass
class Extraction:
    calls: list
    stores_read: int
    skipped: dict
    newest: str | None = None


def _when(text):
    """A row's ISO timestamp as an aware datetime, or None when it has none or it does not parse."""
    if not isinstance(text, str):
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def rows(path, skipped):
    """Each JSON object row of a transcript. A file that cannot be opened, a line that is not JSON and a row that is
    not an object are skipped and counted, never read."""
    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except OSError:
        skipped["unreadable"] += 1
        return
    with handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                yield row
            else:
                skipped["non_json"] += 1


def extract(stores, newest=None, since=None, until=None):
    """The Bash tool calls that assistant rows record in every transcript under `stores` (nested subagent and
    workflow transcripts included), written at or after `since` (a commit time), in file then row order, one per
    (command, cwd, transcript, session) tuple. With `until` (an ISO time), rows stamped later are skipped; a row with
    no timestamp is never later. `newest` is the latest stamp among the rows read."""
    calls, seen = [], set()
    skipped = dict.fromkeys(SKIP_KINDS, 0)
    stores_read = 0
    cutoff = _when(until)
    latest = None
    for store in stores:
        try:
            listed = list(store.rglob("*.jsonl"))
        except OSError:
            skipped["unreadable"] += 1
            continue
        stores_read += 1
        stamped = []
        for path in listed:
            try:
                stamped.append((path.stat().st_mtime, path))
            except OSError:
                skipped["unreadable"] += 1
        stamped.sort(key=lambda pair: pair[0], reverse=True)
        files = [path for stamp, path in stamped if since is None or stamp >= since]
        for path in files[:newest] if newest else files:
            for row in rows(path, skipped):
                stamp = _when(row.get("timestamp"))
                if cutoff and stamp and stamp > cutoff:
                    skipped["after_until"] += 1
                    continue
                if stamp and (latest is None or stamp > latest[0]):
                    latest = (stamp, row["timestamp"])
                if row.get("type") != "assistant":
                    skipped["non_assistant"] += 1
                    continue
                content = (row.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "Bash":
                        continue
                    command = (block.get("input") or {}).get("command")
                    if not isinstance(command, str) or not command.strip():
                        continue
                    call = Call(command, row.get("cwd"), str(path), row.get("sessionId"))
                    if call not in seen:
                        seen.add(call)
                        calls.append(call)
    return Extraction(calls, stores_read, skipped, latest[1] if latest else None)


def _skipped_line(skipped):
    return "skipped: unreadable %d, non-JSON %d, non-assistant %d, after --until %d" % (
        skipped["unreadable"], skipped["non_json"], skipped["non_assistant"], skipped["after_until"])


def transcript_stores(root):
    """This login's transcript folders for every checkout of `root`'s repository, as `session_digest` finds them."""
    sys.path.insert(0, str(HERE))
    from session_digest import projects_dir, project_dirs
    own = projects_dir(str(root)).parent
    return [store for store in project_dirs(str(root)) if store.parent == own and store.is_dir()]


def resolve_rev(repo, rev):
    """The full sha of the commit `rev` names in `repo`. A stored run names this sha, so a later rerun judges the same
    commit after the ref has moved."""
    done = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", rev + "^{commit}"],
                          capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        sys.exit("floor replay: `%s` is not a commit in %s" % (rev, repo))
    return done.stdout.strip()


def commit_time(repo, rev):
    done = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%ct", rev],
                          capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        sys.exit("floor replay: `%s` is not a commit in %s: %s" % (rev, repo, done.stderr.strip()))
    return int(done.stdout.strip())


def revision_tree(repo, rev, scratch=None):
    """The harness of `repo` at `rev`: its whole `.claude` directory, materialized under the repository's scratch
    folder.

    Carrying every tracked file the hooks and tools read means both sides answer with their own revision's data, so
    a difference in the report is the code's, not a missing file's. The tree sits inside the repository, so every
    git read answers for this checkout."""
    done = subprocess.run(["git", "-C", str(repo), "archive", rev, ".claude"], capture_output=True)
    if done.returncode:
        sys.exit("floor replay: cannot read %s from %s: %s" % (rev, repo,
                                                               done.stderr.decode("utf-8", "replace").strip()))
    scratch = Path(scratch or Path(harness_root()) / ".claude" / "scratch")
    scratch.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="floor_replay_", dir=scratch))
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        try:
            archive.extractall(root, filter="data")
        except TypeError:  # Python before 3.12 has no extraction filter
            archive.extractall(root)
    return root / ".claude"


def _judge_rows(calls, evidence):
    rows = []
    for call in calls:
        row = {"command": call.command, "cwd": call.cwd}
        if evidence:
            row["transcript_path"], row["session_id"] = call.transcript, call.session
        rows.append(json.dumps(row))
    return "".join(row + "\n" for row in rows)


NORMALISED = ("the judged tree and the checkout's .claude read as <tree>", "each judge's home reads as <home>",
              "provider capacity is one planted `available` reading per probed transport on both sides")


def _judge_env(home):
    """The child's environment: this checkout as its project, and no live session's name or state. A guard that
    keys on the session id or the caller's home then answers from an empty one on both sides, so the comparison
    never charges this session's drift to the code. Provider capacity is read from the home's planted cache."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("CLAUDE_")}
    env["CLAUDE_PROJECT_DIR"] = str(harness_root())
    env["HOME"] = env["USERPROFILE"] = str(home)
    env["PROVIDER_CAPACITY_CACHE"] = str(Path(home) / ".claude" / "provider_capacity.json")
    return env


def capacity_template(folder):
    """One planted `available` reading per probed transport of this checkout's registry, written once to `folder`
    for both judges by the tool that owns the cache format (`provider_capacity`), or None in a project without the
    provider-capacity area to read."""
    try:
        sys.path.insert(0, str(HERE))
        import provider_capacity
    except ImportError:
        return None
    return provider_capacity.write_capacity_cache(str(Path(folder) / "capacity_template.json"))


class CapacityPlant:
    """The planted provider capacity one judge reads: the template's readings, restamped as observed now every
    `REFRESH_S`, inside the capacity cache's 600 s life, so a long run never falls through to a live probe."""
    REFRESH_S = 240

    def __init__(self, template, target):
        self.blob = json.loads(Path(template).read_text(encoding="utf-8"))
        self.target = Path(target)
        self.at = None

    def refresh(self, now=None):
        now = time.time() if now is None else now
        if self.at is not None and now - self.at < self.REFRESH_S:
            return
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        for entry in self.blob.values():
            if isinstance(entry, dict) and "observedAt" in entry:
                entry["observedAt"] = stamp
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text(json.dumps(self.blob), encoding="utf-8")
        self.at = now


def judge_trees(trees, calls, evidence=False):
    """`[[Result]]`, one list per tree, in `trees` order: every tree's floor decides `calls` in a child of its own,
    with its own empty home, and the children run at the same time. With `evidence`, the payload carries the call's
    transcript and session; without it, every check that needs the session's live state fails closed on both sides
    alike."""
    rows_in = _judge_rows(calls, evidence)
    homes = [Path(tempfile.mkdtemp(prefix="floor_replay_home_")) for _ in trees]
    shared = Path(tempfile.mkdtemp(prefix="floor_replay_plant_"))
    results = []
    try:
        template = capacity_template(shared)
        plant = ["--capacity", str(template)] if template else []
        procs = [subprocess.Popen([sys.executable, str(TOOL), "--judge", str(tree)] + plant, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                  env=_judge_env(home))
                 for tree, home in zip(trees, homes)]
        with ThreadPoolExecutor(max_workers=len(procs)) as pool:  # both trees judge at the same time
            answers = list(pool.map(lambda proc: proc.communicate(rows_in), procs))
    finally:
        import shutil
        for folder in homes + [shared]:
            shutil.rmtree(folder, ignore_errors=True)
    for tree, proc, (out, err) in zip(trees, procs, answers):
        if proc.returncode:
            sys.exit("floor replay: the judge at %s failed (exit %s):\n%s"
                     % (tree, proc.returncode, err.strip()[-2000:]))
        parsed = []
        for line in out.splitlines():
            if line.strip():
                row = json.loads(line)
                parsed.append(Result(row["kind"], row["reason"]))
        if len(parsed) != len(calls):
            sys.exit("floor replay: the judge at %s answered %d of %d calls" % (tree, len(parsed), len(calls)))
        results.append(parsed)
    return results


def judge_tree(tree, calls, evidence=False):
    """`[Result]` for `calls` decided by the floor in `tree` (a `.claude` directory), one per call, in order."""
    return judge_trees([tree], calls, evidence)[0]


def _spellings(place):
    """The ways a reason can spell `place`: native, forward-slashed, JSON-escaped and Git Bash's `/c/...`."""
    native, posix = str(place), Path(place).as_posix()
    forms = {native, posix, json.dumps(native)[1:-1]}
    drive = re.match(r"([A-Za-z]):/", posix)
    if drive:
        forms.add("/%s/%s" % (drive.group(1).lower(), posix[3:]))
    return sorted(forms, key=len, reverse=True)


def _place_free(text, tree):
    """`text` with the places a judge names that no decision turns on read as a fixed token: the two `.claude`
    locations as `<tree>` (the judged tree's own, and the checkout's, CLAUDE_PROJECT_DIR, which a hook names when it
    reads the project; a base copy names its own tree and the current tree names the checkout), and the judge's own
    home, a fresh temp folder on every run, as `<home>`."""
    places = [(Path(tree), "<tree>")]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        places.append((Path(os.environ["CLAUDE_PROJECT_DIR"]) / ".claude", "<tree>"))
    places.append((Path(os.path.expanduser("~")), "<home>"))
    for place, token in places:
        for form in _spellings(place):
            text = text.replace(form, token)
    return text


def judge_stream(tree, capacity=None):
    """Read calls as JSON lines on stdin and write one `{kind, reason}` line per call: the child side of
    `judge_tree`. The tree's own hooks are imported here, before any other floor module. `capacity` is the planted
    capacity template, kept fresh in this judge's PROVIDER_CAPACITY_CACHE."""
    plant = CapacityPlant(capacity, os.environ["PROVIDER_CAPACITY_CACHE"]) if capacity else None
    for part in ("hooks", "tools"):
        sys.path.insert(0, str(Path(tree) / part))
    import pre_bash_dispatch  # noqa: E402  the revision under test
    try:
        import _git_commit  # noqa: E402
    except ImportError:
        _git_commit = None
    memo = (_git_commit and (getattr(_git_commit, "fresh", None) or getattr(_git_commit, "memoized", None)))
    with (memo() if memo else contextlib.nullcontext()):  # one memo for the batch where the revision has one
        for count, line in enumerate(sys.stdin, 1):
            if not line.strip():
                continue
            if plant:
                plant.refresh()
            row = json.loads(line)
            payload = {"tool_name": "Bash", "tool_input": {"command": row["command"]},
                       "hook_event_name": "PreToolUse"}
            for key in ("cwd", "transcript_path", "session_id"):
                if row.get(key):
                    payload[key] = row[key]
            result = decision_of(pre_bash_dispatch.decide(payload))
            sys.stdout.write(json.dumps({"kind": result.kind, "reason": _place_free(result.reason, tree)}) + "\n")
            if count % 2000 == 0:
                sys.stderr.write("judged %d\n" % count)
                sys.stderr.flush()


def harness_root():
    sys.path.insert(0, str(HERE.parent / "hooks"))
    from _checkout_root import harness_root as root
    return root(str(HERE))


def _one_line(text, width=200):
    return " ".join((text or "").split())[:width]


def _tally(results):
    counts = {}
    for result in results:
        counts[result.kind] = counts.get(result.kind, 0) + 1
    return counts


def _render(counts):
    return " ".join("%s %d" % (kind, counts[kind]) for kind in sorted(counts)) or "none"


def _changed(old, new):
    """A row changed when its verdict moved, or its deny, ask or rewritten input did. An advisory context line on an
    allow is session state, not a decision."""
    if old.kind != new.kind:
        return True
    return old.kind in ("deny", "ask", "rewrite") and old.reason != new.reason


CD_TARGET = re.compile(r"(?:^|[;&|(\n])\s*cd\s+(?:/[dD]\s+)?(\"[^\"]*\"|'[^']*'|[^\s;&|()]+)")
GIT_C_TARGET = re.compile(r"\bgit\s+-C\s+(\"[^\"]*\"|'[^']*'|[^\s;&|()]+)")
GIT_BASH_DRIVE = re.compile(r"^/([A-Za-z])/")


def absent_targets(call):
    """The literal `cd` and `git -C` targets of a call that are not a directory on today's disk, as written. A
    relative target resolves from the call's recorded cwd; a target with a shell expansion or `-`/`~` is not literal
    and is not checked. A `cd` inside quoted text can match too: the flag is a count of the rows to read, not a
    verdict."""
    found = []
    for match in list(CD_TARGET.finditer(call.command)) + list(GIT_C_TARGET.finditer(call.command)):
        target = match.group(1).strip("\"'")
        if not target or target[0] in "-~" or any(mark in target for mark in "$`%"):
            continue
        path = GIT_BASH_DRIVE.sub(lambda m: "%s:/" % m.group(1), target)
        if call.cwd and not os.path.isabs(path):
            path = os.path.join(call.cwd, path)
        if not os.path.isdir(path):
            found.append(target)
    return found


def changed_rows(calls, before, after):
    """Each changed row: its call, both results, and the call's absent `cd`/`git -C` targets."""
    return [{"call": call, "old": old, "new": new, "absent": absent_targets(call)}
            for call, old, new in zip(calls, before, after) if _changed(old, new)]


def replay_totals(calls, before, after):
    """The totals as data: call counts, each side's verdict tally, the moves by kind (`reason-only` when the verdict
    held) and the calls naming an absent cd or git -C target."""
    changed = changed_rows(calls, before, after)
    moves = {}
    for row in changed:
        old, new = row["old"], row["new"]
        key = "%s->%s" % (old.kind, new.kind) if old.kind != new.kind else "reason-only"
        moves[key] = moves.get(key, 0) + 1
    return {"calls": len(calls), "unchanged": len(calls) - len(changed), "changed": len(changed),
            "before": _tally(before), "after": _tally(after), "moves": moves,
            "absent_target": sum(1 for call in calls if absent_targets(call))}


def replay_report(calls, before, after):
    """The changed rows (both verdicts and reasons) and the totals, as text."""
    changed = changed_rows(calls, before, after)
    totals = replay_totals(calls, before, after)
    moves = totals["moves"]
    out = ["normalised: " + "; ".join(NORMALISED),
           "calls %d (%d unchanged)" % (totals["calls"], totals["unchanged"]),
           "before: %s" % _render(totals["before"]),
           "after:  %s" % _render(totals["after"]),
           "changed %d: %s" % (totals["changed"], ", ".join("%s %d" % (key, moves[key]) for key in sorted(moves))
                               or "none"),
           "calls naming an absent cd or git -C target: %d (today's disk)" % totals["absent_target"]]
    for index, row in enumerate(changed, 1):
        call, old, new = row["call"], row["old"], row["new"]
        out.append("")
        out.append("--- %d %s->%s  %s" % (index, old.kind, new.kind, call.cwd or "(no cwd)"))
        out.append("$ " + _one_line(call.command))
        out.append("  before: %s %s" % (old.kind, " ".join(old.reason.split())))
        out.append("  after:  %s %s" % (new.kind, " ".join(new.reason.split())))
        if row["absent"]:
            out.append("  absent target: %s" % ", ".join(row["absent"]))
    return "\n".join(out)


def main(argv):
    parser = argparse.ArgumentParser(description="Replay this project's Bash calls through the loss floor.")
    parser.add_argument("--base", help="revision to judge as the tree before the change (default: HEAD)")
    parser.add_argument("--since", help="keep transcripts modified at or after this revision's commit (default: --base)")
    parser.add_argument("--until", help="drop transcript rows stamped after this ISO time, so a run repeats on the same rows")
    parser.add_argument("--base-tree", help="a prepared `.claude` directory to use instead of --base")
    parser.add_argument("--tree", help="a prepared `.claude` directory to judge as the current tree")
    parser.add_argument("--store", action="append", default=[], help="transcript store (repeatable; replaces discovery)")
    parser.add_argument("--newest", type=int, help="keep only the N newest transcripts of each store")
    parser.add_argument("--limit", type=int, help="judge only the first N calls")
    parser.add_argument("--json", help="write the changed rows and totals as JSON to this path")
    parser.add_argument("--session-evidence", action="store_true",
                        help="send each call's transcript and session id; a check that reads the live session's "
                             "state then answers from replay-time state, so the default omits them and both sides "
                             "fail closed alike")
    parser.add_argument("--judge", metavar="TREE", help="judge calls as JSON lines on stdin with TREE's floor")
    parser.add_argument("--capacity", help=argparse.SUPPRESS)  # a judge's planted capacity template
    args = parser.parse_args(argv)
    if args.judge:
        judge_stream(args.judge, args.capacity)
        return 0
    root = Path(harness_root())
    stores = [Path(store) for store in args.store] or transcript_stores(root)
    since = args.since or args.base
    if args.until and _when(args.until) is None:
        sys.exit("floor replay: --until %r is not an ISO time" % args.until)
    head = resolve_rev(root, "HEAD")
    base_sha = None if args.base_tree else resolve_rev(root, args.base or "HEAD")
    since_sha = resolve_rev(root, since) if since else None
    extraction = extract(stores, args.newest, commit_time(root, since_sha) if since_sha else None, args.until)
    calls = extraction.calls[:args.limit] if args.limit else extraction.calls
    created = None if args.base_tree else revision_tree(root, base_sha)
    base_tree = Path(args.base_tree) if args.base_tree else created
    tree = Path(args.tree) if args.tree else Path(root) / ".claude"
    print("floor replay: %d calls from %d stores read; %s; newest row %s; before %s, after %s"
          % (len(calls), extraction.stores_read, _skipped_line(extraction.skipped), extraction.newest, base_tree,
             tree), flush=True)
    try:
        before, after = judge_trees([base_tree, tree], calls, args.session_evidence)
    finally:
        if created:
            import shutil
            shutil.rmtree(created.parent, ignore_errors=True)  # the temp folder `revision_tree` made, not only its .claude
    report = replay_report(calls, before, after)
    print(report)
    if args.json:
        Path(args.json).write_text(json.dumps({
            "stores": [str(store) for store in stores], "base": base_sha or str(base_tree), "head": head,
            "since": since_sha, "until": args.until, "newest_row": extraction.newest, "tree": str(tree),
            "calls": len(calls), "stores_read": extraction.stores_read, "skipped": extraction.skipped,
            "normalised": list(NORMALISED),
            "totals": replay_totals(calls, before, after),
            "changed": [{"command": row["call"].command, "cwd": row["call"].cwd,
                         "transcript": row["call"].transcript, "absent": row["absent"],
                         "before": {"kind": row["old"].kind, "reason": row["old"].reason},
                         "after": {"kind": row["new"].kind, "reason": row["new"].reason}}
                        for row in changed_rows(calls, before, after)]},
        ) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
