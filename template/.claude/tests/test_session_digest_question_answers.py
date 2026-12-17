#!/usr/bin/env python3
"""Proof: session_digest counts an owner's AskUserQuestion answers as owner messages.

The transcript builder routes every tool_result row to friction capture, so a decision the owner
gives through a question ("Do all recommendations") never reached the digest's prompt list: Phase 0
accounting and the post-compaction directive anchor both missed it. Observed 2026-09-14 in session
3259384b, where the owner's closeout decisions arrived only as question answers.

    python3 .claude/tests/test_session_digest_question_answers.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["HARNESS_HOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="digest_answers_state_")  # the transcript scan cache
spec = importlib.util.spec_from_file_location("sd", os.path.join(HERE, "..", "tools", "session_digest.py"))
sd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sd)

# Rows cut from the captured live transcript where the owner's artifact comments were read (trimmed; words and ids replaced).
COMMENTS = {item["label"]: item["row"] for item in map(
    json.loads, (Path(HERE) / "fixtures" / "owner_comments" / "live_rows.jsonl").read_text(encoding="utf-8").splitlines())}
COMMENT_TEXTS = ["The first correction text: make the card rows one line, a tabbed header.",
                 "The second correction text: the page loads too slowly; tapping speeds it up."]


def comment_variant(row, mutate, tool_use_id=None, uuid=None):
    """A copy of a captured comment-result row whose JSON body `mutate` edits in place (derived, not captured)."""
    row = json.loads(json.dumps(row))
    block = row["message"]["content"][0]
    body = json.loads(block["content"])
    mutate(body)
    block["content"] = json.dumps(body, separators=(",", ":"))
    if tool_use_id:
        block["tool_use_id"] = tool_use_id
    return row


def asked(row, tool_id):
    """The captured comment-tool call under another call id."""
    row = json.loads(json.dumps(row))
    row["message"]["content"][0]["id"] = tool_id
    return row


ANSWER = 'The user answered: "Which edits?"="Do all recommendations"'
MISSING_ID_ANSWER = 'The user answered: "Missing ids?"="Must not match"'


def rows():
    return [
        {"type": "user", "timestamp": "2026-09-14T10:00:00Z",
         "message": {"role": "user", "content": "Drive the harness directive to completion."}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_q1", "name": "AskUserQuestion", "input": {"questions": []}}]}},
        {"type": "user", "timestamp": "2026-09-14T10:05:00Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_q1", "content": ANSWER}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_b1", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "timestamp": "2026-09-14T10:06:00Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_b1", "content": "a.txt"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_q2", "name": "AskUserQuestion", "input": {"questions": []}}]}},
        {"type": "user", "timestamp": "2026-09-14T10:07:00Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_q2", "is_error": True,
             "content": "Error: question rejected"}]}},
        {"type": "user", "isSidechain": True, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_q1", "content": "subagent echo"}]}},
    ]


def main():
    cases = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sess.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows()) + "\n", encoding="utf-8")

        recover = getattr(sd, "recover_question_answers", None)
        found = recover(path) if recover else None
        cases.append(("recover_question_answers exists", recover is not None))
        cases.append(("exactly the one answered question is recovered",
                      bool(found) and len(found) == 1 and ANSWER in found[0]["content"]))
        cases.append(("the answer keeps its transcript line as its index",
                      bool(found) and found[0]["index"] == 3))
        cases.append(("a Bash result, an errored question and a sidechain row are not answers",
                      bool(found) and not any(t in r["content"] for r in found
                                              for t in ("a.txt", "rejected", "subagent echo"))))

        owner = getattr(sd, "owner_prompts", None)
        messages = owner(path) if owner else []
        cases.append(("owner_prompts returns the typed prompt then the answer, in transcript order",
                      [m["index"] for m in messages] == [1, 3]))
        index = sd.build_evidence_index({"user_messages": messages})
        cases.append(("the evidence index names the answer as U3", any(p["id"] == "U3" for p in index["prompts"])))
        try:
            selected = sd.select_evidence({"user_messages": messages}, ["U3"])
            cases.append(("select_evidence returns the answer row", ANSWER in selected[0]["row"]["content"]))
        except ValueError as exc:
            cases.append((f"select_evidence returns the answer row ({exc})", False))

        dup = [{"index": 3, "content": "text typed beside a tool result"}]
        merged = sd.merge_recovered_prompts(dup, [{"index": 3, "content": "(answer) x"}])
        cases.append(("a recovered row never duplicates an existing evidence index",
                      [m["index"] for m in merged].count(3) == 1
                      and "text typed beside a tool result" in merged[0]["content"]
                      and "(answer) x" in merged[0]["content"]))

        envelope_path = Path(tmp) / "agent-message.jsonl"
        envelope_path.write_text("\n".join(json.dumps(r) for r in (
            {"type": "user", "message": {"role": "user", "content": "Owner prompt before the peer."}},
            {"type": "user", "message": {"role": "user", "content":
                '<agent-message from="peer">Peer update. Stop agent-123.</agent-message>'}},
        )) + "\n", encoding="utf-8")
        envelope_prompts = [m["content"] for m in sd.owner_prompts(envelope_path)]
        cases.append(("an <agent-message> envelope row is not an owner prompt",
                      envelope_prompts == ["Owner prompt before the peer."]))

        malformed_path = Path(tmp) / "malformed-message.jsonl"
        malformed_path.write_text("\n".join(json.dumps(r) for r in (
            {"type": "assistant", "message": []},
            {"type": "assistant", "message": ["not", "an", "object"]},
            {"type": "user", "message": "a bare string"},
        )) + "\n", encoding="utf-8")
        try:
            malformed_found = sd.recover_question_answers(malformed_path)
            malformed_ok = malformed_found == []
        except Exception:
            malformed_ok = False
        cases.append(("a non-object message row is skipped", malformed_ok))

        missing_id_rows = [
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "AskUserQuestion", "input": {}}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": MISSING_ID_ANSWER}]}},
        ]
        missing_id_path = Path(tmp) / "missing-ids.jsonl"
        missing_id_path.write_text("\n".join(json.dumps(r) for r in missing_id_rows) + "\n",
                                   encoding="utf-8")
        missing_id_found = sd.recover_question_answers(missing_id_path)
        cases.append(("a question and result without ids never match",
                      not any(MISSING_ID_ANSWER in r["content"] for r in missing_id_found)))

        # The owner's artifact comments: words that reach the transcript only as a comment tool's result.
        call, result = COMMENTS["read_all_comments_call"], COMMENTS["read_all_comments_result"]
        reread = comment_variant(result, lambda d: None, tool_use_id="toolu_41")
        edited = comment_variant(result, lambda d: d["threads"][0]["first_comment"].update(
            text="<untrusted-comment-0123456789ab>The first correction, reworded.</untrusted-comment-0123456789ab>",
            edited_at="2026-12-17T18:40:00Z") or d.update(threads=d["threads"][:1]), tool_use_id="toolu_42")
        strangers = comment_variant(result, lambda d: [t["first_comment"].update(by_user=False) for t in d["threads"]],
                                    tool_use_id="toolu_43")
        echoed = comment_variant(result, lambda d: None, tool_use_id="toolu_bash")
        sidechain = dict(comment_variant(result, lambda d: None, tool_use_id="toolu_44"), isSidechain=True)
        comment_rows = [COMMENTS["queued_commented"], call, result, asked(call, "toolu_41"), reread,
                        asked(call, "toolu_42"), edited, asked(call, "toolu_43"), strangers, echoed,
                        asked(call, "toolu_44"), sidechain]
        comment_path = Path(tmp) / "comments.jsonl"
        comment_path.write_text("\n".join(json.dumps(r) for r in comment_rows) + "\n", encoding="utf-8")
        recover_comments = getattr(sd, "recover_owner_comments", None)
        found_comments = recover_comments(comment_path) if recover_comments else None
        cases.append(("recover_owner_comments exists", recover_comments is not None))
        cases.append(("one row per read that brings new owner words: the first read and the edit, not the re-read, strangers, echo or subagent",
                      [m["index"] for m in found_comments or []] == [3, 7]))
        first = (found_comments or [{}])[0]
        cases.append(("a read's row sits at its result line, stamped with the latest comment's send time, flagged as recovered comments",
                      first.get("timestamp") == "2026-12-17T18:31:41Z" and first.get("recovered") == "owner_comments"))
        cases.append(("its content holds each comment's words under its own send minute, and the element it was written on",
                      all(t in first.get("content", "") for t in COMMENT_TEXTS)
                      and "(comment 2026-12-17T18:26Z) " + COMMENT_TEXTS[0] in first.get("content", "")
                      and "(comment 2026-12-17T18:31Z) " + COMMENT_TEXTS[1] in first.get("content", "")
                      and "[on: Card rows, in Page (page)" in first.get("content", "")))
        cases.append(("its structured comments keep id, send time, whole words and element for a reader that needs each",
                      [(c["id"], c["at"], c["text"]) for c in first.get("comments", [])]
                      == [("00000000-0000-4000-8000-00000000b001", "2026-12-17T18:26:47Z", COMMENT_TEXTS[0]),
                          ("00000000-0000-4000-8000-00000000b002", "2026-12-17T18:31:41Z", COMMENT_TEXTS[1])]
                      and first["comments"][0]["on"].startswith("Card rows, in Page (page)")))
        second = (found_comments or [{}, {}])[1] if len(found_comments or []) > 1 else {}
        cases.append(("an edited comment is new owner words: the reworded text at its edit time, once",
                      [(c["id"], c["at"], c["text"]) for c in second.get("comments", [])]
                      == [("00000000-0000-4000-8000-00000000b001", "2026-12-17T18:40:00Z", "The first correction, reworded.")]))
        long_on = comment_variant(result, lambda d: d["threads"][0]["anchor"].update(
            label="<untrusted-comment-0123456789ab>%s</untrusted-comment-0123456789ab>" % ("an element name " * 30)),
            tool_use_id="toolu_45")
        long_path = Path(tmp) / "long.jsonl"
        long_path.write_text("\n".join(json.dumps(r) for r in (asked(call, "toolu_45"), long_on)) + "\n", encoding="utf-8")
        long_row = ((recover_comments(long_path) if recover_comments else []) or [{}])[0]
        cases.append(("the element label in a row's content is clipped, the whole label stays structured",
                      bool(long_row.get("content")) and len(long_row["content"].partition("[on: ")[2].partition("]")[0]) in range(1, 72)
                      and len(long_row["comments"][0]["on"]) == len(("an element name " * 30).strip())))
        owned = sd.owner_prompts(comment_path)
        cases.append(("owner_prompts returns the chat message and each new comment read, in transcript order",
                      [m["index"] for m in owned] == [1, 3, 7]
                      and owned[0]["content"] == "Commented" and owned[1].get("recovered") == "owner_comments"))
        cases.append(("a comment read is a substantive owner prompt for the digest and the compaction anchor",
                      all(sd.is_substantive_owner_prompt(m) for m in owned)))
        cache_path = Path(tmp) / "resumed.jsonl"
        head = comment_rows[:4]
        cache_path.write_text("\n".join(json.dumps(r) for r in head) + "\n", encoding="utf-8")
        before = sd.owner_prompts(cache_path)
        with open(cache_path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(json.dumps(r) for r in comment_rows[4:7]) + "\n")
        after = sd.owner_prompts(cache_path)
        cases.append(("a scan resumed from its cache still knows which comments it read: the re-read adds no row, the edit does",
                      [m["index"] for m in before] == [1, 3] and [m["index"] for m in after] == [1, 3, 7]))
        cold = sd.merge_recovered_prompts(sd._digest_dict(cache_path)["user_messages"] or [],
                                          sd.recover_meta_command_prompts(cache_path) + sd.recover_question_answers(cache_path)
                                          + (recover_comments(cache_path) if recover_comments else []))
        cases.append(("the resumed scan equals a cold full parse", after == cold))

        real_argv = sys.argv
        real_pick = sd.pick_transcript
        sys.argv = ["session_digest.py", "--session", "sess", "--project-dir", tmp, "--json-only"]
        sd.pick_transcript = lambda *_args, **_kwargs: path
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                sd.main()
        finally:
            sys.argv = real_argv
            sd.pick_transcript = real_pick
        digest = json.loads((Path(tmp) / "logs" / "session_digest_sess.json").read_text(encoding="utf-8"))
        cases.append(("coverage counts the merged prompt list",
                      digest["evidence_coverage"]["collected_user_messages"]
                      == len(digest["user_messages"]) == 2))

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
