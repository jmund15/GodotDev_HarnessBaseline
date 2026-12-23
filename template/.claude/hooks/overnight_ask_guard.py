#!/usr/bin/env python3
"""PreToolUse AskUserQuestion guard for the current session's /overnight run.

Homes: commands/overnight.md §Step 2 (the guard); commands/reference/overnight_answer.md (--open-questions
and --archive-closed, which read Close docs and never touch markers). State is active-<session-id>.json under
.claude/scratch/overnight; legacy anonymous active.json is never claimed.
Only the owner typing `/overnight off` turns unattended mode off; the session and its goal go on. A
UserPromptSubmit whose owner text, pasted blocks left out, starts a line with it or carries it as the client's
`<command-name>` tag (prompt_dispatch CHAIN member) removes the marker; any
other owner text, a mention included, keeps it and prints a one-line reminder. The marker has no expiry: its age
is no sign the owner is back. The model has no disarm command, so work
after the Close doc (a /session_end the goal names) stays unattended.
Turning it off writes ended-<session-id>.json with the Q numbers then open in this session's Close doc, and the
line it prints names them (home: commands/overnight.md §Step 4). The doc is the one `--validate-close` last accepted,
wherever it sits, plus any in the Overnight dir or in BRANCH_DIR, where a session that cannot write the vault keeps it;
with none found, the line says so and never "none open", and the record holds no Q number. `/overnight off`, with a run
armed or not, also brings the text of commands/reference/overnight_answer.md, the steps its session follows next.
Until the session calls AskUserQuestion, each later
owner prompt names the rows still open. `--validate-close` then refuses a Q row opened after the end (class:
floor, the owner's stop). The record lapses ENDED_RECORD_HOURS after the end; `--arm` clears it.
`--validate-close` checks each `Q` row's Park reason and Default, plus Reversibility (clean, residue
or none) when supplied, requires each open `Q` row's next line to be an `Evidence: {...}` file or
command item that tools/verify_claims.py VERIFIES, and, when the doc holds a `Q` row, the `Next session: <currency> · <model>`
line in `## Outcome`. `--open-questions` retains legacy missing-Default rows as open.
Both Close-doc readers default `<dir>` to `TODO/Overnight` under `adaptation.vault_project_dir` (the lock's
`VAULT_ROOT` and `PROJECT_NAME` with the `vault_project_dir` key). Whatever `<dir>` is, they read this checkout's
BRANCH_DIR too, never another branch's. A `<dir>` that is not there fails, or, beside a BRANCH_DIR that is, is listed as
unread.
`--archive-closed <dir>` moves each session's docs to <dir>/archive/ once none holds an open,
malformed or unreadable row and none of its sessions is armed and still running; it never overwrites an archived file.
`--arm` also opens a task record holding the goal as its one requirement unless the session holds one; a failure there never unarms.
Invalid state and hook errors fail open for AskUserQuestion but fail closed for CLI state changes.
Proof: tests/test_overnight_ask_guard.py.
"""
import json
import math
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import adaptation  # noqa: E402
from _checkout_root import main_checkout_root as checkout_root  # noqa: E402
from _hook_state import replace_path, update_json_locked, write_json_atomic
from _owner_text import ENVELOPE_RE, LEADING_INJECTION_RE, strip_pasted

ENDED_RECORD_HOURS = 16
BRANCH_DIR = ".claude/work/overnight"
ANSWER_STEPS = Path(__file__).resolve().parents[1] / "commands/reference/overnight_answer.md"
_ALLOWED_HEADINGS = {"Outcome", "Decisions made", "Decisions for you", "Left undone"}
_REQUIRED_HEADINGS = {"Outcome", "Decisions for you", "Left undone"}
_Q_ROW = re.compile(
    r"^\*\*Q(?P<number>\d+) — .+[?.] Options: .+\. "
    r"Park: (?P<reason>irreversible|out-of-scope|owner-domain|failed-twice) — .+\. "
    r"Recommendation: (?!none\. )(?P<recommendation>(?:(?!\. (?:Reversibility|Default):).)+?)"
    r"(?:\. Reversibility: (?P<reversibility>clean|residue|none))?"
    r"(?:\. Default: (?P<default>.+?))?\.\s*$"
)
_EVIDENCE = re.compile(r"^Evidence: (\{.*\})\s*$")
_NEXT_SESSION = re.compile(r"^(?:- )?Next session: .+ · .+$", re.MULTILINE)
_NOT_OWNER = re.compile(r"<(?:cross-session-message|task-notification|agent-message)\b", re.I)
_OFF = re.compile(r"(?:^[ \t]*/overnight[ \t]+|<command-name>/overnight</command-name>\s*<command-args>\s*)"
                  r"(?:--?)?off\b", re.I | re.M)
_RESUME = re.compile(
    r"^(?:/overnight\s*|"
    r"(?:<command-message>overnight</command-message>\s*)?"
    r"<command-name>/overnight</command-name>\s*"
    r"(?:<command-args>\s*</command-args>\s*)?)$", re.I
)

REASON = (
    "/overnight is armed — no one is here to answer. Decide or park per commands/overnight.md "
    "§Step 2; the final message lists the Q rows as text. This holds through /session_end and "
    "every hook that says to ask. Only the owner typing /overnight off turns it off."
)


def _root():
    return checkout_root(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def overnight_dir(root=None):
    try:
        return str(adaptation.vault_project_dir(root or _root()) / "TODO/Overnight")
    except ValueError as exc:
        raise ValueError(f"No Overnight dir given and {exc}; pass the dir.") from exc


def session_id(value=None):
    value = os.environ.get("CLAUDE_CODE_SESSION_ID", "") if value is None else value
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("A valid CLAUDE_CODE_SESSION_ID is required; anonymous state is not owned.")
    return value


def marker_path(root=None, sid=None):
    return os.path.join(root or _root(), ".claude", "scratch", "overnight", f"active-{session_id(sid)}.json")


def owned_state(root=None, sid=None):
    sid = session_id(sid)
    try:
        with open(marker_path(root, sid), encoding="utf-8") as stream:
            doc = json.load(stream)
        if not isinstance(doc, dict) or doc.get("session_id") != sid:
            return None
        stamp = doc.get("armed_at")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            return None
        if stamp > time.time() or not isinstance(doc.get("goal"), str):
            return None
        return doc
    except (OSError, ValueError):
        return None


def ended_path(root=None, sid=None):
    return os.path.join(root or _root(), ".claude", "scratch", "overnight", f"ended-{session_id(sid)}.json")


def ended_state(root=None, sid=None):
    """The record the owner's stop left for this session, or None. A lapsed record is removed."""
    sid = session_id(sid)
    path = ended_path(root, sid)
    try:
        with open(path, encoding="utf-8") as stream:
            doc = json.load(stream)
    except (OSError, ValueError):
        return None
    stamp = doc.get("ended_at") if isinstance(doc, dict) else None
    if doc is None or stamp is None or doc.get("session_id") != sid or isinstance(stamp, bool) \
            or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
        return None
    if time.time() - stamp > ENDED_RECORD_HOURS * 3600:
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    return doc


def _remember_doc(root, sid, target):
    """Record the accepted Close doc in this session's marker, or in its ended record once the owner is back."""
    if owned_state(root, sid) is not None:
        path = marker_path(root, sid)
    elif ended_state(root, sid) is not None:
        path = ended_path(root, sid)
    else:
        return
    update_json_locked(path, lambda state: state.update(close_doc=str(target)))


class NoCloseDoc(ValueError):
    """This session has no Close doc on this machine."""


def _session_open(root, sid, remembered):
    """Numbers of the open and malformed Q rows in this session's Close docs. Raises NoCloseDoc when it finds none, and
    ValueError when it cannot read one."""
    mine = f"*-{session_id(sid)}.md"
    docs = {Path(remembered).resolve()} if remembered and Path(remembered).is_file() else set()
    docs.update(path.resolve() for path in Path(root, BRANCH_DIR).glob(mine))
    folder = None
    try:
        folder = overnight_dir(root)
        docs.update(path.resolve() for path in Path(folder).glob(mine))
    except ValueError:
        pass
    if not docs:
        raise NoCloseDoc(f"none in {folder or 'the vault, which no lock names'}, and no validated one is on disk")
    rows = _route_questions(sorted(docs))
    if rows["unreadable"]:
        raise ValueError(f"unreadable: {rows['unreadable'][0]}")
    return sorted({row["number"] for kind in ("open", "malformed") for row in rows[kind]})


def _labels(numbers):
    return ", ".join(f"Q{number}" for number in numbers)


_LEFT_UNDONE_ROW = re.compile(r"^- .+ — blocked by Q(?P<number>\d+)\b")


def _validate_left_undone(text, q_numbers):
    """Each Left undone row names the Q row of this doc that blocks it, so the answer to that row frees the work."""
    section = re.search(r"^## Left undone\s*$(?P<body>.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    for row in section.group("body").splitlines() if section else []:
        if not row.startswith("- ") or row.strip() == "- None.":
            continue
        match = _LEFT_UNDONE_ROW.match(row)
        if not match or int(match.group("number")) not in q_numbers:
            raise ValueError(
                "Each Left undone row reads '- <work> — blocked by Q<n>', Q<n> a Q row of this doc "
                f"(overnight.md §Step 4). Failing row: {row}")


def validate_close(path, root=None):
    """Check a Close doc's shape and remember where it is. It needs no armed marker: the owner's return deletes the
    marker, and a Close doc written or edited after that still owes this check. The filename binds it to the session."""
    sid = session_id()
    target = Path(path).resolve()
    if not target.is_file() or not target.name.endswith(f"-{sid}.md"):
        raise ValueError("Close doc must exist and its filename must end with the current session id.")
    text = target.read_text(encoding="utf-8")
    headings = re.findall(r"^## (.+?)\s*$", text, re.MULTILINE)
    if len(headings) != len(set(headings)) or set(headings) - _ALLOWED_HEADINGS:
        raise ValueError("Close doc has duplicate or unsupported ## headings.")
    if not _REQUIRED_HEADINGS.issubset(headings):
        raise ValueError("Close doc requires Outcome, Decisions for you, and Left undone headings.")
    lines = text.splitlines()
    numbers, still_open = [], []
    for index, row in enumerate(lines):
        if not row.startswith("**Q"):
            continue
        match = _Q_ROW.fullmatch(row)
        if not match:
            raise ValueError("Each Q row needs Options, a named Park reason/evidence, Recommendation, "
                             "and Default; optional Reversibility must be clean, residue or none.")
        if match.group("default") is None:
            raise ValueError(
                "Each Q row ends 'Recommendation: <option>. Default: <what holds while it stays "
                "unanswered>.' Optional Reversibility must be clean, residue or none "
                f"(overnight.md §Step 2). Failing row: {row}")
        numbers.append(int(match.group("number")))
        if not _resolved_below(lines, index):
            still_open.append(int(match.group("number")))
            _check_evidence(lines, index, row, root or _root())
    if len(numbers) != len(set(numbers)):
        raise ValueError("Close doc Q numbers must be unique.")
    is_armed = armed(root, sid)
    ended = None if is_armed else ended_state(root, sid)
    note = " (still armed until the owner types /overnight off)" if is_armed else ""
    if ended and isinstance(ended.get("open"), list):
        parked = sorted(set(still_open) - set(ended["open"]))
        if parked:
            raise ValueError(
                f"The owner turned unattended mode off with /overnight off, and {_labels(parked)} was opened after "
                "that. Ask it live with AskUserQuestion, then write its Resolved line or record only what was "
                "delivered (commands/overnight.md §Step 4).")
        if still_open and not ended.get("asked_at"):
            note = (f" (the owner is back and {_labels(sorted(still_open))} is still open: ask it live with "
                    "AskUserQuestion this turn, commands/overnight.md §Step 4)")
    outcome = re.search(r"^## Outcome\s*$(?P<body>.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if numbers and not (outcome and _NEXT_SESSION.search(outcome.group("body"))):
        raise ValueError("A Close doc with a Q row needs 'Next session: <currency> · <model>' in ## Outcome "
                         "(overnight.md §Step 4).")
    _validate_left_undone(text, set(numbers))
    _remember_doc(root, sid, target)
    print(f"VALIDATED {target}{note}")


_QUESTION_LINE = re.compile(r"^\s*(?:#{1,6}\s*|[-*]\s*)?\**Q(?P<number>\d+)\b")


def _below(lines, index):
    return [later.strip() for later in lines[index + 1:] if later.strip()]


def _resolved_below(lines, index):
    """A `Resolved:` line closes the row; it may sit below the row's Evidence line."""
    below = _below(lines, index)
    if below and _EVIDENCE.match(below[0]):
        below = below[1:]
    return bool(below) and below[0].lstrip("- ").startswith("Resolved:")


def _check_evidence(lines, index, row, root):
    """The open Q row's next non-empty line is one file or command item the claim checker VERIFIES."""
    fix = ("Run the check that settles the facts this fork rests on and paste its item as the next line: "
           'Evidence: {"file": "...", "quote": "..."} or {"command": "...", "output": "..."} '
           f"(overnight.md §Step 2). Failing row: {row}")
    match = _EVIDENCE.match((_below(lines, index) or [""])[0])
    if not match:
        raise ValueError(f"Q row has no Evidence line. {fix}")
    try:
        item = json.loads(match.group(1))
    except ValueError:
        raise ValueError(f"Q row's Evidence line is not JSON. {fix}") from None
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import verify_claims
    if verify_claims.kind_of(item) not in ("file", "command"):
        raise ValueError(f"Q row's Evidence must be a file or command item. {fix}")
    verdict = verify_claims.check_claims([{"id": "evidence", "evidence": [item]}], root=root)
    if verdict["verdicts"]["evidence"]["verdict"] != verify_claims.VERIFIED:
        reason = verdict["verdicts"]["evidence"]["items"][0].get("reason")
        raise ValueError(f"Q row's Evidence is not VERIFIED ({reason}). {fix}")


def open_questions(folder):
    """`_route_questions` over every Close doc in `folder`. A missing folder raises: it is not one with no questions."""
    if not Path(folder).is_dir():
        raise ValueError(f"No Overnight dir at {folder} on this machine, so no Close doc was read; pass the dir.")
    return _route_questions(sorted(Path(folder).glob("*.md")))


def _with_branch_docs(read, folder):
    """`read(folder)` with `read(BRANCH_DIR)` added, list by list and count by count, when this checkout has one. An
    absent `folder` is then listed as unread, because its docs may hold rows no one saw."""
    folder, kept = Path(folder), Path(_root(), BRANCH_DIR)
    if not kept.is_dir() or kept.resolve() == folder.resolve():
        return read(folder)
    out = read(kept)
    if folder.is_dir():
        return {key: value + out[key] for key, value in read(folder).items()}
    if "unreadable" in out:
        out["unreadable"].append(str(folder))
    else:
        out["kept"].append({"doc": str(folder), "reason": "not-on-this-machine"})
    return out


def _route_questions(docs):
    """Route every question line of every Close doc in `docs` to exactly one list."""
    out = {"docs_scanned": 0, "open": [], "malformed": [], "resolved": [], "unreadable": []}
    for doc in docs:
        out["docs_scanned"] += 1
        try:
            text = doc.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        if not text.strip():
            out["unreadable"].append(str(doc))
            continue
        lines = text.splitlines()
        section = None
        for index, line in enumerate(lines):
            heading = re.match(r"^## (.+?)\s*$", line)
            if heading:
                section = heading.group(1)
                continue
            match = _QUESTION_LINE.match(line)
            if not match or section == "Left undone":
                continue
            row = {"doc": str(doc), "number": int(match.group("number")), "row": line.strip()}
            if _resolved_below(lines, index):
                out["resolved"].append(row)
            elif _Q_ROW.fullmatch(line):
                out["open"].append(row)
            else:
                out["malformed"].append(row)
    return out


_DOC_SESSION = re.compile(r"^\d{4}-\d{2}-\d{2}-(?P<sid8>[0-9a-f]{8})(?:-|\.md$)")


def _host_gone(sid):
    """`reap.host_gone`: True only when a readable process table proves no live host serves `sid`, so a session
    the table cannot rule out counts as running."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import reap
        return reap.host_gone(sid)
    except Exception:
        return False


def _armed_ids(root):
    """Session ids whose overnight marker still holds: the marker exists and its session still runs. A session
    that ended without the owner's stop leaves its marker, and that run is over."""
    ids = set()
    for path in Path(root, ".claude", "scratch", "overnight").glob("active-*.json"):
        sid = path.stem[len("active-"):]
        try:
            doc = owned_state(root, sid)
        except ValueError:
            continue
        if doc is not None and not _host_gone(sid):
            ids.add(sid)
    return ids


def archive_closed(folder, root=None):
    """Move every top-level doc that needs no owner action into `folder`/archive/.

    A doc's session group (`<date>-<sid8>…`: its Close doc plus same-session packets) moves only
    when no doc in it has an open, malformed or unreadable row and no session of it is armed and still running.
    An existing archive file of the same name is never overwritten.
    """
    folder = Path(folder)
    rows = open_questions(folder)
    blocked = {}
    for kind in ("open", "malformed"):
        for row in rows[kind]:
            blocked.setdefault(Path(row["doc"]).name, kind)
    for doc in rows["unreadable"]:
        blocked[Path(doc).name] = "unreadable"
    armed_ids = _armed_ids(root or _root())
    for doc in folder.glob("*.md"):
        if any(doc.name.endswith(f"-{sid}.md") for sid in armed_ids):
            blocked[doc.name] = "armed"

    def group(name):
        match = _DOC_SESSION.match(name)
        return match.group("sid8") if match else name

    blocked_groups = {group(name): reason for name, reason in blocked.items()}
    blocked_groups.update({sid[:8]: "armed" for sid in armed_ids})
    out = {"archived": [], "kept": []}
    target_dir = folder / "archive"
    for doc in sorted(folder.glob("*.md")):
        reason = blocked.get(doc.name) or blocked_groups.get(group(doc.name))
        target = target_dir / doc.name
        if reason is None and target.exists():
            reason = "archive-target-exists"
        if reason:
            out["kept"].append({"doc": str(doc), "reason": reason})
            continue
        target_dir.mkdir(exist_ok=True)
        replace_path(doc, target)
        out["archived"].append(str(target))
    return out


def arm(goal, root=None):
    sid = session_id()
    path = marker_path(root, sid)
    if os.path.exists(path) and owned_state(root, sid) is None:
        raise ValueError("Existing marker has invalid ownership or state; preserve it for inspection.")
    if not write_json_atomic(path, {"goal": goal, "session_id": sid, "armed_at": time.time()}):
        raise OSError("Could not persist overnight state.")
    try:
        os.unlink(ended_path(root, sid))
    except OSError:
        pass
    print(f"ARMED {path}")
    _open_goal_record(goal, sid)


def _open_goal_record(goal, sid):
    """An armed run is a long run, so its goal lives in a task record, which the per-prompt goal line and the
    compaction re-injection read. A session already holding one keeps it; a failure is reported and never unarms."""
    tools = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    try:
        import task_record
        if task_record.active(sid):
            return
        task_id = "overnight-" + sid[:8].lower()
        task_record.open_record(task_id, sid, "/overnight: " + goal.splitlines()[0][:150])
        task_record.add_item(task_id, "requirement", goal, provenance="owner")
        print(f"TASK RECORD {task_id} opened with the armed goal as its one requirement "
              f"(python3 .claude/tools/task_record.py show {task_id})")
    except Exception as exc:
        print(f"TASK RECORD not opened: {type(exc).__name__}: {exc}", file=sys.stderr)


def _owner_body(text):
    """The owner's text after the leading injections, or None when the prompt is not the owner's."""
    if not isinstance(text, str):
        return None
    body = text
    while True:
        match = LEADING_INJECTION_RE.match(body)
        if not match:
            break
        body = body[match.end():]
    body = body.strip()
    if not body or ENVELOPE_RE.match(body) or _NOT_OWNER.search(body) or _RESUME.match(body):
        return None
    return body


def _context(message):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": f"[overnight] {message}"}}))


def _answer_steps():
    """The steps the session follows once the owner is back, without the file's frontmatter."""
    try:
        text = ANSWER_STEPS.read_text(encoding="utf-8")
    except OSError as exc:
        return f"\n\n{ANSWER_STEPS.name} could not be read ({exc}): read it before asking a row."
    return "\n\n" + re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S).strip()


def _remind_open(root, sid):
    """Once the owner is back, name the rows still open until the session has asked a question."""
    ended = ended_state(root, sid)
    if ended is None or ended.get("asked_at"):
        return
    try:
        numbers = _session_open(root, sid, ended.get("close_doc"))
    except (ValueError, OSError):
        return
    if numbers:
        _context(f"The owner turned unattended mode off with /overnight off and {_labels(numbers)} is still open in "
                 "this session's Close doc: ask it live with AskUserQuestion this turn "
                 "(commands/overnight.md §Step 4).")


def _mark_asked(root, sid):
    if ended_state(root, sid) is None:
        return

    def stamp(state):
        state.setdefault("asked_at", time.time())

    update_json_locked(ended_path(root, sid), stamp)


def _rows_to_ask(root, sid, close_doc):
    """(the open Q numbers of this session's Close doc, the sentence that hands them over). The numbers are None when
    a doc could not be read, and empty when there is none: every Q row written later was opened after the owner's return."""
    try:
        numbers = _session_open(root, sid, close_doc)
    except (ValueError, OSError) as exc:
        return ([] if isinstance(exc, NoCloseDoc) else None,
                f"this session's Close doc was not found or read ({exc}), so whether a Q row is open is unknown; "
                "read the doc if you wrote one, and ask each fork you parked live with AskUserQuestion this turn")
    return numbers, (f"ask {_labels(numbers)} of this session's Close doc live with AskUserQuestion this turn, and carry "
                     "out and close each per commands/reference/overnight_answer.md"
                     if numbers else "no Q row is open in this session's Close doc")


def owner_return(payload):
    sid = payload.get("session_id", "")
    root = checkout_root(payload.get("cwd") or _root())
    body = _owner_body(payload.get("prompt"))
    if body is None:
        return
    state = owned_state(root, sid)
    off = _OFF.search(strip_pasted(body))
    if state is None:
        if off:
            ended = ended_state(root, sid)
            run = ("No run of this session is armed" if ended is None else "This session's unattended run ended earlier: "
                   + _rows_to_ask(root, sid, ended.get("close_doc"))[1])
            _context(f"{run}. The steps for /overnight off:" + _answer_steps())
        else:
            _remind_open(root, sid)
        return
    if off:
        os.unlink(marker_path(root, sid))
        close_doc = state.get("close_doc")
        numbers, rows = _rows_to_ask(root, sid, close_doc)
        write_json_atomic(ended_path(root, sid), {"session_id": sid, "ended_at": time.time(),
                                                  "open": numbers, "close_doc": close_doc})
        _context("The owner is back and turned unattended mode off with /overnight off; the session and its goal go on "
                 f"(commands/overnight.md §Step 4): {rows}. From here ask every fork live and write no new Q row "
                 "or Default; a Close doc written now records only what was delivered." + _answer_steps())
        return
    _context("/overnight is still armed: route each fork through commands/overnight.md §Step 2 (decide what you can "
             "defend; a Q row only for a fork that fails a Park test) and keep working. "
             "The owner turns unattended mode off with /overnight off.")


def armed(root=None, sid=None):
    return owned_state(root, sid) is not None


def main(argv=None):
    argv = sys.argv if argv is None else argv
    if len(argv) >= 2:
        try:
            if argv[1] == "--arm":
                goal = " ".join(argv[2:]).strip()
                if not goal:
                    raise ValueError("--arm requires a non-empty goal.")
                arm(goal)
            elif argv[1] == "--validate-close" and len(argv) == 3:
                validate_close(argv[2])
            elif argv[1] == "--open-questions" and len(argv) in (2, 3):
                print(json.dumps(_with_branch_docs(open_questions, argv[2] if len(argv) == 3 else overnight_dir())))
            elif argv[1] == "--archive-closed" and len(argv) in (2, 3):
                print(json.dumps(_with_branch_docs(archive_closed, argv[2] if len(argv) == 3 else overnight_dir())))
            elif argv[1] == "--status" and len(argv) == 2:
                sid = session_id()
                active = armed(sid=sid)
                print(json.dumps({"session_id": sid, "armed": active,
                                  "marker_path": marker_path(sid=sid),
                                  "goal": (owned_state(sid=sid) or {}).get("goal") if active else None}))
            else:
                raise ValueError("Use --arm <goal>, --status, --validate-close <path>, --open-questions [dir] "
                                 "or --archive-closed [dir]; "
                                 "only the owner typing /overnight off turns unattended mode off.")
            return 0
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict) and payload.get("hook_event_name") == "UserPromptSubmit":
            owner_return(payload)
            return 0
        if not isinstance(payload, dict) or payload.get("tool_name") != "AskUserQuestion":
            return 0
        root = checkout_root(payload.get("cwd") or _root())
        if armed(root, payload.get("session_id", "")):
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": REASON}}))
        else:
            _mark_asked(root, payload.get("session_id", ""))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
