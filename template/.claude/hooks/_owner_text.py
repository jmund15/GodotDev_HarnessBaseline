#!/usr/bin/env python3
"""One parser for owner rows in a Claude Code transcript; each consumer keeps its own projection.

`classify(entry, index, raw=None)` returns an `OwnerRow` for every user-role row whose `message` is an
object, and None for anything else. The row is a superset: it drops nothing a consumer keeps, and
policy (which rows count) stays with the consumer. The owner-message record must stay complete.

Projection table (shape x consumer). `test_owner_text.py` parses this table and runs one fixture
through all three consumers, so a projection change that is not written here fails the proof.

| shape | digest | provider_guard | owner_turns |
|---|---|---|---|
| prompt | text | text | text |
| queued_prompt (mid-turn) | text | text | text |
| meta | drop | drop | drop |
| meta ARGUMENTS | label goal | drop | drop |
| meta ARGUMENTS of a typed command | drop | drop | drop |
| sidechain | drop | drop | drop |
| injection-prefixed | drop | text | text |
| envelope-only | drop | drop | drop |
| interrupt notice | text | drop | drop |
| agent-message | drop | drop | drop |
| cross-session message | drop | drop | drop |
| command with args | name args | drop | args |
| empty-args command | name args | drop | drop |
| answer via toolUseResult | answer | drop | label |
| answer via tool_result text | answer | drop | drop |
| tool_result with text blocks | text | drop | drop |
| compact summary | drop | drop | drop |
| owner comment via a comment tool's result | comments | drop | text |

Cells:
- provider_guard (`owner_quote_text`): `text` is the row text a `hooks/workflow_provider_guard.py`
  `owner:` quote is verified against -- the owner speaking. `drop` is every other row: harness
  plumbing (meta, command, envelope, injection *into* the transcript), a peer's cross-session or
  agent message, and tool results. A quote found only in a dropped row does not lift a deny, so a
  peer quoting the owner's words cannot name the transport.
- owner_turns (`owner_turn_text`): the record `tools/verify_claims.py` owner items read, to bind a
  recorded owner quote to its turn's uuid. `text` is the provider_guard projection; `label` is an
  answer's picked labels, one per line (`owner_answer_text`); `args` is the arguments the owner typed
  after a slash command (`owner_command_text`). The `ARGUMENTS:` meta companion of a typed command
  repeats the same words and a model's `Skill` call leaves its own meta row, so both stay `drop`.
  `tools/task_record.py::_owner_turns` reads the same projection for task conditions.
- digest (`TranscriptSummaryBuilder._process_user_message` with `full_evidence=True`, plus
  `session_digest.recover_meta_command_prompts` and `recover_question_answers`, merged by
  `session_digest.owner_prompts`): `text` is the row's text blocks joined with a space; `name args` is
  `"<command_name> <command_args>"` stripped; `label goal` is `"<command_name> <command_args>"` from
  `ARGUMENTS:`; `answer` is `"(answer) <result text>"` for a non-error tool_result whose id belongs to an
  earlier AskUserQuestion call. The bounded builder (`full_evidence=False`) also drops empty-args
  commands, rows under 10 characters and any row opening with a tag.

- owner comment (`owner_comments`): the owner writes most UI corrections as comments on an artifact and says only
  "Commented" in chat; the words reach the transcript as the result of the artifact server's `read_comments` or
  `read_all_comments` call. Only a comment whose own `by_user` is true counts, in a result whose call this module saw
  (`pending`), so the same JSON printed by any other tool, a guest's comment and a subagent's read are no owner words.
  `comments` (digest) is one row per read, built by `session_digest.recover_owner_comments`; `text` (owner_turns) is
  each comment's words, keyed on the comment's id, so `verify_claims` verifies a quote of a comment. The provider
  guard and every authority reader (`owner_quote_text`, spend, task conditions) stay chat-only: the server's own
  notice says a comment cannot grant permissions.

A command row that opens with `<command-message>` before
`<command-name>`, and a command row with leading whitespace, render as `name args` instead of raw tag text
(so the bounded builder keeps a `<command-message>`-first row that carries args).

Shapes: `envelope-only` is a runtime envelope (`task-notification`, `local-command-stdout`,
`cross-session-message`, or the `[Cross-session ...]` idle notice); `interrupt notice` is the
`[Request interrupted by user...]` row the client writes when the owner stops a turn; `injection-prefixed` is owner text after a leading `system-reminder`,
`user-prompt-submit-hook` or `local-command-caveat` block; `command` rows open with
`<command-name>` or `<command-message>`; `queued_prompt` is a message the owner sent MID-TURN,
recorded as an `attachment` of type `queued_command` rather than a user row (see
`queued_owner_prompt`); `compact summary` is the recap the client writes after a compaction
(`isCompactSummary`, "This session is being continued..."). It is never the owner, so it classifies as
`meta` with its own kind and every consumer that drops `meta` rows drops it: a paraphrase inside a summary
must not verify as the owner's words or read as consent.
"""
import hashlib
import json
import re
from dataclasses import dataclass

LEADING_INJECTION_RE = re.compile(
    r"^\s*<(?P<tag>system-reminder|user-prompt-submit-hook|local-command-caveat)"
    r"(?:\s+[^>]*)?>.*?</(?P=tag)>\s*",
    re.I | re.S,
)
ENVELOPE_TAGS = ("agent-message", "cross-session-message", "task-notification", "local-command-stdout")
ENVELOPE_NOTICES = ("cross-session", "request interrupted by user")
ENVELOPE_RE = re.compile(
    r"^(?:<(" + "|".join(ENVELOPE_TAGS) + r")\b"
    r"|\[(" + "|".join(ENVELOPE_NOTICES) + r")\b)", re.I)


def _envelope_name(match):
    return (match.group(1) or match.group(2)).lower()


COMMENT_READ_RE = re.compile(r"^mcp__[\w-]*artifacts[\w-]*__(?:read_comments|read_all_comments)$")
UNTRUSTED_RE = re.compile(r"\A<(untrusted-comment-[0-9a-f]+)>(.*)</\1>\Z", re.S)
COMMAND_LEAD_RE = re.compile(r"\s*<command-(?:name|message)>")
COMMAND_NAME_RE = re.compile(r"<command-name>(.*?)</command-name>", re.S)
COMMAND_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
COMMAND_LABEL_RE = re.compile(r"^#{1,3}\s*(/\S+)", re.M)
COMMAND_LABEL_INLINE_RE = re.compile(r"`(/[\w-]+)`")


@dataclass(frozen=True)
class OwnerRow:
    kind: str                 # prompt | queued_prompt | command | answer | meta_arguments | compact_summary | tool_result
    uuid: str                 # transcript uuid, else sha1 of the raw line (12 hex)
    index: int                # caller's line number
    text: str                 # text blocks joined, stripped, leading injections removed
    blocks: tuple             # the raw text values: the string content, or each text block
    command_name: str | None  # command name, or the `ARGUMENTS:` label on a meta_arguments row
    command_args: str | None  # command args ("" when absent), or the `ARGUMENTS:` goal
    pairs: tuple | None       # ((question, label), ...) from toolUseResult, all questions answered
    tool_results: tuple       # ((tool_use_id, result text, is_error), ...)
    injection_prefixed: bool
    envelope: str | None      # runtime envelope tag the text opens with
    sidechain: bool
    meta: bool


def meta_arguments(text):
    """(label, goal) for a command body carrying typed `ARGUMENTS:` text, else None."""
    if not isinstance(text, str) or "\nARGUMENTS:" not in text:
        return None
    head, goal = text.split("ARGUMENTS:", 1)
    goal = goal.strip()
    if not goal:
        return None
    m = COMMAND_LABEL_RE.search(head) or COMMAND_LABEL_INLINE_RE.search(text[:600])
    return (m.group(1) if m else "(command)"), goal


def _result_text(body):
    if isinstance(body, str):
        return body
    if not isinstance(body, list):
        return ""
    return "\n".join(str(b.get("text") or "") for b in body if isinstance(b, dict) and b.get("type") == "text")


def _unwrapped(value):
    """A comment tool's field without the `<untrusted-comment-...>` tag the server wraps it in; a value with no such tag
    (the server's shape changed) stays as it is, since `by_user` and the call, not the tag, say whose words it is."""
    text = value.strip() if isinstance(value, str) else ""
    found = UNTRUSTED_RE.match(text)
    return found.group(2).strip() if found else text


def comment_words(result_text):
    """`[{id, at, text, on}]` for each owner comment in one comment-tool result: the JSON body's `threads` (a read of
    every thread), or its one `thread`, whose comments are `first_comment` and, for a thread read in full, `comments`.
    `at` is when the owner last said it (`edited_at`, else `created_at`), `on` the element the thread is anchored to.
    A comment counts only when `by_user` is the boolean true, so another person's comment and a page's own are dropped."""
    try:
        body = json.loads(result_text)
    except (TypeError, ValueError):
        return []
    if not isinstance(body, dict):
        return []
    threads = [t for t in body.get("threads") or [] if isinstance(t, dict)]
    if isinstance(body.get("thread"), dict):
        threads.append(body["thread"])
    found, seen = [], set()
    for thread in threads:
        anchor = thread.get("anchor") if isinstance(thread.get("anchor"), dict) else {}
        on = _unwrapped(anchor.get("label"))
        comments = [thread.get("first_comment")] + list(thread.get("comments") or [])
        for comment in comments:
            if not isinstance(comment, dict) or comment.get("by_user") is not True:
                continue
            ident, text = comment.get("id"), _unwrapped(comment.get("text"))
            if not text or (ident, text) in seen:
                continue
            seen.add((ident, text))
            found.append({"id": ident, "at": comment.get("edited_at") or comment.get("created_at"), "text": text, "on": on})
    return found


def owner_comments(entry, pending):
    """The owner's comments one transcript entry brings, `comment_words` of a comment-tool result this module's `pending`
    saw asked. `pending` is `{tool_use_id: True}`, JSON-native so a resumed scan keeps it: an assistant entry that calls a
    comment-read tool adds its id, and the result with that id spends it. A sidechain entry, an errored result and a result
    whose id was never asked bring nothing. A comment with no time of its own takes the entry's."""
    if not isinstance(entry, dict) or entry.get("isSidechain"):
        return []
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    found = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if entry.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("id") \
                and COMMENT_READ_RE.match(str(block.get("name") or "")):
            pending[block["id"]] = True
        elif entry.get("type") == "user" and block.get("type") == "tool_result" and pending.pop(block.get("tool_use_id"), None):
            if not block.get("is_error"):
                found += [dict(c, at=c["at"] or entry.get("timestamp")) for c in comment_words(_result_text(block.get("content")))]
    return found


def _pairs(entry, message, tool_results):
    if message.get("role") != "user" or not tool_results:
        return None
    result = entry.get("toolUseResult")
    if not isinstance(result, dict):
        return None
    questions, answers = result.get("questions"), result.get("answers")
    if not isinstance(questions, list) or not isinstance(answers, dict):
        return None
    pairs = []
    for item in questions:
        question = item.get("question") if isinstance(item, dict) else None
        label = answers.get(question) if isinstance(question, str) else None
        if isinstance(label, list) and label and all(isinstance(x, str) for x in label):
            label = ",".join(label)  # a multiSelect answer stores its picked labels as a list
        if not question or not isinstance(label, str) or not label.strip():
            return None
        pairs.append((question, label))
    return tuple(pairs) or None


def _identity(entry, raw):
    uuid = entry.get("uuid")
    if isinstance(uuid, str) and uuid:
        return uuid
    if raw is None:
        raw = json.dumps(entry, sort_keys=True)
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:12]


def queued_owner_prompt(entry):
    """The text of a message the owner sent MID-TURN, or None.

    A message sent while the model was working is recorded only as a `queue-operation` pair
    (enqueue, then remove with `reason: absorbed_mid_turn`) plus an `attachment` row of type
    `queued_command` whose `prompt` is the text: a string, or a list of blocks whose `text` blocks are
    joined one per line (a pasted image is no text). None of those is a user-role row with a `message`
    object, so `classify` reads the attachment here."""
    if not isinstance(entry, dict) or entry.get("type") != "attachment":
        return None
    attachment = entry.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
        return None
    prompt = attachment.get("prompt")
    if isinstance(prompt, list):
        prompt = "\n".join(block["text"] for block in prompt
                           if isinstance(block, dict) and block.get("type") == "text"
                           and isinstance(block.get("text"), str))
    return prompt if isinstance(prompt, str) and prompt.strip() else None


def owner_quote_text(row):
    """The text a provider guard `owner:` quote is verified against, or None: the projection's last
    column. A statement about routing is the owner speaking: a prompt, a mid-turn queued prompt, or
    a prompt behind a leading injection block. Meta, sidechain, envelope (cross-session and agent
    messages), command and tool-result rows are plumbing, a peer, or a recorded action -- a quote
    found only there is not the owner naming a transport."""
    if row is None or row.meta or row.sidechain or row.envelope or row.tool_results:
        return None
    if row.kind not in ("prompt", "queued_prompt") or not row.text:
        return None
    return row.text


def owner_answer_text(row):
    """The owner's picked labels of an AskUserQuestion answer (one per line), or None: the words an answer
    carries are the owner's, the question beside them is the assistant's. Only the strict `toolUseResult`
    pairing counts; an answer visible only as tool_result text cannot be told from any other tool output."""
    if row is None or row.meta or row.sidechain or row.kind != "answer" or not row.pairs:
        return None
    return "\n".join(label for _, label in row.pairs)


def owner_command_text(row):
    """The arguments the owner typed after a slash command (`/session_end <args>`), or None. The command row is the
    owner's typed input. Its `ARGUMENTS:` meta companion repeats the same words and a model's `Skill` call leaves its
    own meta row, so neither counts; a command typed without arguments carries no words."""
    if row is None or row.meta or row.sidechain or row.envelope or row.tool_results or row.kind != "command":
        return None
    return row.command_args or None


def owner_turn_text(row):
    """What `owner_turns` takes from a row, or None: prompt text, an answer's picked labels, or a command's typed
    arguments."""
    return owner_quote_text(row) or owner_answer_text(row) or owner_command_text(row)


def _entries(path):
    """`(OwnerRow or None, [owner comments])` for every readable line of a transcript file, in order; None when it
    cannot be read. A malformed line is not an owner statement, and never a crash."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return None
    entries, pending = [], {}
    for index, line in enumerate(lines):
        try:
            entry = json.loads(line)
            entries.append((classify(entry, index + 1, raw=line), owner_comments(entry, pending)))
        except Exception:
            continue
    return entries


def _rows(path):
    """Every classifiable row of a transcript file, in order; None when it cannot be read."""
    entries = _entries(path)
    return None if entries is None else [row for row, _ in entries]


def _turns(path, project):
    rows = _rows(path)
    if rows is None:
        return None
    out = []
    for row in rows:
        text = project(row)
        if text:
            out.append((row.uuid, text))
    return out


def owner_turns(path):
    """`(OwnerRow.uuid, text)` for every turn the owner spoke, in order (`owner_turn_text`): each `owner_quote_text`
    row, each AskUserQuestion answer (`owner_answer_text`) and each command's typed arguments
    (`owner_command_text`), then each comment the owner wrote on an artifact (`owner_comments`) as `(comment id, words)`
    at the line where a comment tool returned it. None when the file cannot be read.

    An unreadable transcript must not read like one that carries nothing: both deny, but a reader of
    this proof has to be able to tell the two apart. `tools/verify_claims.py` reads the owner through
    this; the provider guard reads `owner_quote_rows`, which drops answers and command arguments.
    """
    entries = _entries(path)
    if entries is None:
        return None
    turns = []
    for row, comments in entries:
        text = owner_turn_text(row)
        if text:
            turns.append((row.uuid, text))
        turns += [(c["id"] or _identity({"text": c["text"]}, None), c["text"]) for c in comments]
    return turns


def owner_answer_pairs(path):
    """`(OwnerRow.uuid, ((question, label), ...))` for every AskUserQuestion answer of a transcript file, in
    order; None when it cannot be read. A picked label means what the question asked, so a consumer that
    verifies a label also checks its question."""
    rows = _rows(path)
    if rows is None:
        return None
    return [(row.uuid, tuple(row.pairs)) for row in rows if owner_answer_text(row)]


PASTED_RE = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>", re.S)


def strip_pasted(text):
    """`text` with every pasted block blanked, so only the owner's own words remain."""
    return PASTED_RE.sub(" ", text)


def holds_token(text, name):
    """True when `text` holds the literal word-bounded token `--<name>` outside a pasted block."""
    token = re.compile(r"(?<![\w-])--" + re.escape(name) + r"(?![\w-])")
    return bool(token.search(strip_pasted(text)))


def owner_quote_rows(path):
    """`owner_quote_text` for every owner row of a transcript file, in order; None when it cannot be read."""
    turns = _turns(path, owner_quote_text)
    return None if turns is None else [text for _, text in turns]


def classify(entry, index, raw=None):
    """The typed owner row for one parsed transcript entry, or None when it is not a user row."""
    if not isinstance(entry, dict):
        return None
    queued = queued_owner_prompt(entry)
    if queued is not None:
        # Its own kind, so each consumer declares a cell rather than inheriting the `prompt` one:
        # a mid-turn message carries owner text (digest, provider guard) but does NOT start a turn.
        # The runtime queues its own events the same way (a background task's notification carries
        # `commandMode: task-notification`); those are envelopes, never the owner speaking.
        attachment = entry.get("attachment") or {}
        mode = attachment.get("commandMode") or (attachment.get("origin") or {}).get("kind")
        opens = ENVELOPE_RE.match(queued.strip())
        envelope = (_envelope_name(opens) if opens
                    else (str(mode).lower() if mode and str(mode).lower() != "prompt" else None))
        return OwnerRow(
            kind="queued_prompt", uuid=_identity(entry, raw), index=index, text=queued.strip(),
            blocks=(queued,), command_name=None, command_args=None, pairs=None, tool_results=(),
            injection_prefixed=False, envelope=envelope,
            sidechain=bool(entry.get("isSidechain")), meta=False,
        )
    message = entry.get("message")
    if not isinstance(message, dict):
        return None
    # A row typed other than user/assistant, such as the client's `api-request-blob` copy of a request body,
    # carries a user-role message the owner never typed.
    if entry.get("type") not in (None, "user", "assistant"):
        return None
    role = entry.get("type") or message.get("role")
    if role != "user":
        return None
    content = message.get("content", entry.get("content", ""))
    blocks, tool_results = (), ()
    if isinstance(content, list):
        tool_results = tuple(
            (block.get("tool_use_id"), _result_text(block.get("content")), bool(block.get("is_error")))
            for block in content if isinstance(block, dict) and block.get("type") == "tool_result")
        blocks = tuple(str(block.get("text") or "")
                       for block in content if isinstance(block, dict) and block.get("type") == "text")
    elif isinstance(content, str):
        blocks = (content,)

    text = "".join(blocks).strip()
    injection_prefixed = False
    while True:
        stripped = LEADING_INJECTION_RE.sub("", text, count=1)
        if stripped == text:
            break
        text, injection_prefixed = stripped.strip(), True

    envelope = ENVELOPE_RE.match(text)
    command_name = command_args = None
    if "<command-name>" in text:
        name, args = COMMAND_NAME_RE.search(text), COMMAND_ARGS_RE.search(text)
        command_name = name.group(1).strip() if name else None
        command_args = args.group(1).strip() if args else ""
    is_command = "<command-name>" in text and COMMAND_LEAD_RE.match(text) is not None

    compact_summary = bool(entry.get("isCompactSummary"))
    meta = bool(entry.get("isMeta")) or compact_summary
    arguments = (next((found for found in map(meta_arguments, blocks) if found), None)
                 if meta and not compact_summary else None)
    pairs = _pairs(entry, message, tool_results)
    if compact_summary:
        kind = "compact_summary"
    elif arguments:
        kind = "meta_arguments"
        command_name, command_args = arguments
    elif is_command:
        kind = "command"
    elif pairs:
        kind = "answer"
    elif tool_results and not text:
        kind = "tool_result"
    else:
        kind = "prompt"
    return OwnerRow(
        kind=kind, uuid=_identity(entry, raw), index=index, text=text, blocks=blocks,
        command_name=command_name, command_args=command_args, pairs=pairs, tool_results=tool_results,
        injection_prefixed=injection_prefixed, envelope=_envelope_name(envelope) if envelope else None,
        sidechain=bool(entry.get("isSidechain")), meta=meta,
    )
