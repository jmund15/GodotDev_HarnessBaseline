#!/usr/bin/env python3
"""Re-runnable proof for tools/codify_prompt.py (plan codify-r22 D5) and the dispatch_size preflight check
of a hand-edited codify prompt. The transcript fixture is two synthetic owner rows shaped like a live
transcript's (the 23:22 multi-part message and the 23:40 correction).

    python3 .claude/tests/test_codify_prompt.py
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
TOOLS = os.path.join(ROOT, ".claude", "tools")
FIXTURE = os.path.join(HERE, "codify_prompt_fixture", "00000000_owner_rows.jsonl")
SID = "00000000-0000-4000-8000-000000000001"
CLOSING = "completely plain and even-handed, right?"
sys.path.insert(0, TOOLS)


def run(root, *args, spawn=False):
    import codify_prompt

    argv = ["--root", root, "--transcript", FIXTURE, "--session", SID, *args]
    if spawn:
        return subprocess.run([sys.executable, os.path.join(TOOLS, "codify_prompt.py"), *argv],
                              capture_output=True, text=True, encoding="utf-8")
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = codify_prompt.main(argv)
    return subprocess.CompletedProcess(argv, code, stdout.getvalue(), stderr.getvalue())


class Render(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name

    def test_correction_renders_the_i4_prompt(self):
        done = run(self.root, "--at", "2026-11-18 23:40", "--closing", CLOSING, "--base", "7afed94d", spawn=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        path = os.path.join(self.root, ".claude", "scratch", "codify_00000000_1", "prompt.md")
        text = Path(path).read_text(encoding="utf-8")
        packet = Path(path).with_name("evidence.md")
        self.assertTrue(packet.is_file())
        digest = hashlib.sha256(packet.read_bytes()).hexdigest()
        self.assertIn(".claude/scratch/codify_00000000_1/evidence.md` (sha256 `%s`)" % digest, text)
        self.assertEqual(done.stdout.splitlines(), [p.as_posix() for p in (packet, Path(path))])
        for want in ("# Independent /codify derivation", "Run Steps 0 to 5 of", "commands/codify.md",
                     "Land nothing", "Session id: `%s`" % SID, "2026-11-18 at 23:40 UTC",
                     'closing "%s"' % CLOSING, "session_digest.py", "suspect's account",
                     "git show 7afed94d:<path>", "codify_00000000_1/",
                     "delegate/"):
            self.assertIn(want, text)
        self.assertNotIn("This pass covers", text)

    def test_second_render_takes_the_next_folder_and_a_suffix_joins_the_latest(self):
        run(self.root, "--at", "2026-11-18 23:40", "--closing", CLOSING)
        run(self.root, "--at", "2026-11-18 23:40", "--closing", CLOSING)
        run(self.root, "--at", "2026-11-18 23:40", "--closing", CLOSING, "--out-suffix", "-glm")
        base = os.path.join(self.root, ".claude", "scratch")
        glm = Path(base, "codify_00000000_2", "prompt-glm.md")
        self.assertIn("delegate-glm/", glm.read_text(encoding="utf-8"))
        self.assertTrue(glm.with_name("evidence-glm.md").is_file())

    def test_part_opening_names_the_part(self):
        done = run(self.root, "--at", "2026-11-18 23:22", "--closing", "is what step 7 did, right?",
                   "--part-opens", "but I figure when I list 12 chores in")
        self.assertEqual(done.returncode, 0, done.stderr)
        text = Path(self.root, ".claude", "scratch", "codify_00000000_1", "prompt.md").read_text(encoding="utf-8")
        self.assertIn('the part that opens "but I figure when I list 12 chores in"', text)
        self.assertIn("separate passes", text)

    def test_words_not_in_the_message_are_refused(self):
        done = run(self.root, "--at", "2026-11-18 23:40", "--closing", "was never even-handed, right?")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not in the owner message", done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".claude", "scratch")))
        done = run(self.root, "--at", "2026-11-18 23:22", "--closing", "is what step 7 did, right?",
                   "--part-opens", "an invented opening")
        self.assertNotEqual(done.returncode, 0)

    def test_no_message_at_the_time_is_refused(self):
        done = run(self.root, "--at", "2026-11-18 23:41", "--closing", CLOSING)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no owner message", done.stderr)


class Evidence(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.transcript = self.root / "turns.jsonl"

    def write_turns(self, reply_count):
        rows = []

        def row(kind, minute, second, content, **extra):
            rows.append({"type": kind, "timestamp": f"2026-11-18T23:{minute:02d}:{second:02d}.000Z",
                         "message": {"role": kind, "content": content}, **extra})

        row("assistant", 29, 1, "OPENING-ONLY")
        for i in range(5):
            minute = 30 + i
            row("assistant", minute, 1, [{"type": "text", "text": f"LIST-REPLY-{i}"}])
            row("assistant", minute, 2, f"STRING-REPLY-{i}")
            row("assistant", minute, 3, [{"type": "tool_use", "name": "Read", "input": {"path": f"FILE-{i}"}}])
            row("assistant", minute, 4, "SIDECHAIN-ONLY", isSidechain=True)
            if i == 3:
                for n in range(reply_count):
                    row("assistant", minute, 5, f"BULK-ROW-{n:04d}")
            row("user", minute, 10, f"OWNER-{i}\nSecond line  stays verbatim.")
        row("assistant", 34, 11, "AFTER-CORRECTION")
        row("user", 34, 12, "LATER-SAME-MINUTE")
        row("user", 35, 10, "LATER-OWNER")
        self.transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def test_transcript_packet_and_wider_window(self):
        import codify_prompt
        rows_per_turn = 170
        self.write_turns(rows_per_turn)
        owner_texts = [f"OWNER-{i}\nSecond line  stays verbatim." for i in range(5)]
        original_open = open
        for width in (None, 5):
            with self.subTest(turns=width):
                opens = []

                def track_open(path, *args, **kwargs):
                    if Path(path) == self.transcript:
                        opens.append(path)
                    return original_open(path, *args, **kwargs)

                stdout = StringIO()
                argv = ["--root", str(self.root), "--transcript", str(self.transcript), "--session", SID,
                        "--at", "2026-11-18 23:34 UTC", "--closing", "OWNER-4"]
                if width is not None:
                    argv += ["--turns", str(width)]
                with patch("builtins.open", side_effect=track_open), redirect_stdout(stdout):
                    self.assertEqual(codify_prompt.main(argv), 0)
                packet = Path(stdout.getvalue().splitlines()[0]).read_text(encoding="utf-8")
                for owner_text in owner_texts:
                    self.assertIn(owner_text, packet)
                for outside in ("SIDECHAIN-ONLY", "AFTER-CORRECTION", "LATER-SAME-MINUTE", "LATER-OWNER"):
                    self.assertNotIn(outside, packet)
                self.assertIn("last %d owner messages" % (width or 3), packet)
                self.assertIn("LIST-REPLY-4", packet)
                self.assertIn("STRING-REPLY-4", packet)
                self.assertIn('Read: {"path": "FILE-4"}', packet)
                self.assertEqual("OPENING-ONLY" in packet, width == 5)
                self.assertEqual("LIST-REPLY-0" in packet, width == 5)
                self.assertIn("BULK-ROW-0000", packet)
                self.assertIn("BULK-ROW-0169", packet)
                self.assertNotIn("BULK-ROW-0080", packet)
                self.assertEqual(packet.count("rows left out"), 1)
                self.assertEqual(len(opens), 1)


COMMENT_FIXTURE = os.path.join(HERE, "fixtures", "owner_comments", "live_rows.jsonl")
COMMENT_TEXTS = ["The first correction text: make the card rows one line, a tabbed header.",
                 "The second correction text: the page loads too slowly; tapping speeds it up."]


class OwnerComments(unittest.TestCase):
    """The owner's artifact comments reach the packet: rows cut from a live session (trimmed, words replaced) where the
    owner wrote two comments, said only "Commented" in chat, and the agent then read them with a comment tool."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        live = {item["label"]: item["row"] for item in map(
            json.loads, Path(COMMENT_FIXTURE).read_text(encoding="utf-8").splitlines())}
        rows = [
            {"type": "user", "timestamp": "2026-12-17T18:20:00.000Z",
             "message": {"role": "user", "content": "EARLIER-CHAT make the page plain."}},
            {"type": "assistant", "timestamp": "2026-12-17T18:21:00.000Z",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "ASSISTANT-REPLY-BEFORE"}]}},
            live["queued_commented"], live["read_all_comments_call"], live["read_all_comments_result"],
            {"type": "user", "timestamp": "2026-12-17T18:40:00.000Z",
             "message": {"role": "user", "content": "LATER-CHAT after the correction."}},
        ]
        self.transcript = self.root / "comments.jsonl"
        self.transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def run_codify(self, *args):
        import codify_prompt
        stdout = StringIO()
        argv = ["--root", str(self.root), "--transcript", str(self.transcript), "--session", SID, *args]
        opens, original = [], open

        def track(path, *a, **kw):
            if Path(path) == self.transcript:
                opens.append(path)
            return original(path, *a, **kw)

        with patch("builtins.open", side_effect=track), redirect_stdout(stdout), redirect_stderr(StringIO()):
            code = codify_prompt.main(argv)
        lines = stdout.getvalue().splitlines()
        return code, lines, opens

    def test_chat_correction_carries_the_comments_written_before_it_in_time_order(self):
        code, lines, opens = self.run_codify("--at", "2026-12-17 18:32", "--closing", "Commented")
        self.assertEqual(code, 0)
        packet = Path(lines[0]).read_text(encoding="utf-8")
        order = [packet.index(t) for t in ("EARLIER-CHAT", COMMENT_TEXTS[0], COMMENT_TEXTS[1], "Commented")]
        self.assertEqual(order, sorted(order))
        self.assertIn("### 2026-12-17T18:26:47Z", packet)
        self.assertIn("### 2026-12-17T18:31:41Z", packet)
        self.assertIn("(comment", packet)
        self.assertIn("Card rows, in Page (page)", packet)
        self.assertNotIn("untrusted-comment", packet)
        self.assertNotIn("LATER-CHAT", packet)
        self.assertEqual(len(opens), 1)

    def test_a_comment_is_no_turn_of_its_own(self):
        code, lines, _ = self.run_codify("--at", "2026-12-17 18:32", "--closing", "Commented", "--turns", "2")
        packet = Path(lines[0]).read_text(encoding="utf-8")
        self.assertIn("last 2 owner messages", packet)
        self.assertIn("ASSISTANT-REPLY-BEFORE", packet)
        self.assertEqual(packet.count("### Before "), 2)

    def test_a_correction_given_as_a_comment_is_taken(self):
        import codify_prompt
        code, lines, _ = self.run_codify("--at", "2026-12-17 18:31", "--closing", "the page loads too slowly")
        self.assertEqual(code, 0)
        packet, prompt = Path(lines[0]), Path(lines[1])
        text = packet.read_text(encoding="utf-8")
        self.assertIn(COMMENT_TEXTS[0], text)
        self.assertIn(COMMENT_TEXTS[1], text)
        self.assertIn("EARLIER-CHAT", text)
        self.assertNotIn("Commented", text)
        self.assertIn("last 2 owner messages", text)
        self.assertIn("### Before 2026-12-17T18:31:41Z", text)
        self.assertIn("ASSISTANT-REPLY-BEFORE", text)
        words = prompt.read_text(encoding="utf-8")
        self.assertIn("the owner's comment sent 2026-12-17 at 18:31 UTC", words)
        self.assertEqual(codify_prompt.differs(prompt), [])

    def test_closing_words_of_the_element_label_do_not_select_a_comment(self):
        code, _, _ = self.run_codify("--at", "2026-12-17 18:26", "--closing", "Rule that stays")
        self.assertNotEqual(code, 0)

    def test_the_prompt_tells_the_delegate_where_comments_are(self):
        _, lines, _ = self.run_codify("--at", "2026-12-17 18:32", "--closing", "Commented")
        text = Path(lines[1]).read_text(encoding="utf-8")
        self.assertIn("(comment", text)
        import codify_prompt
        self.assertEqual(codify_prompt.differs(lines[1]), [])


class Backstop(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        run(self.root, "--at", "2026-11-18 23:40", "--closing", CLOSING)
        self.prompt = os.path.join(self.root, ".claude", "scratch", "codify_00000000_1", "prompt.md")

    def spec(self, path):
        return {"jobs": [{"label": "d", "promptFile": path}]}

    def test_rendered_prompt_is_not_flagged_and_an_edited_one_is(self):
        import dispatch_size
        import codify_prompt
        self.assertEqual(codify_prompt.differs(self.prompt), [])
        self.assertEqual(dispatch_size.codify_prompt_lines(self.spec(self.prompt)), [])
        with open(self.prompt, "a", encoding="utf-8") as fh:
            fh.write("\n- The session found the cause was the topic labels.\n")
        self.assertTrue(codify_prompt.differs(self.prompt))
        lines = dispatch_size.codify_prompt_lines(self.spec(self.prompt))
        self.assertEqual(len(lines), 1)
        self.assertIn("preflight: unmet", lines[0])
        self.assertIn("void and relaunch", lines[0])

    def test_missing_or_edited_packet_is_flagged_by_check_and_preflight(self):
        import codify_prompt
        import dispatch_size
        packet = Path(self.prompt).with_name("evidence.md")
        self.assertTrue(packet.is_file())
        for mutation in (None, lambda: packet.write_bytes(b"changed"), packet.unlink):
            if mutation is not None:
                mutation()
            stdout = StringIO()
            with redirect_stdout(stdout):
                codify_prompt.main(["--check", self.prompt])
            self.assertEqual(bool(stdout.getvalue()), mutation is not None)
            self.assertEqual(bool(dispatch_size.codify_prompt_lines(self.spec(self.prompt))), mutation is not None)

    def test_relocated_pair_does_not_validate_a_different_packet(self):
        import codify_prompt

        prompt = Path(self.prompt)
        packet = prompt.with_name("evidence.md")
        sibling = prompt.parent.with_name("codify_00000000_2")
        sibling.mkdir()
        (sibling / packet.name).write_bytes(packet.read_bytes())
        moved = prompt.rename(sibling / prompt.name)
        packet.write_bytes(b"changed at the path the prompt names")
        self.assertTrue(codify_prompt.differs(moved))

    def test_other_prompt_names_are_not_checked(self):
        import dispatch_size
        other = os.path.join(self.root, "brief.md")
        Path(other).write_text("any text", encoding="utf-8")
        self.assertEqual(dispatch_size.codify_prompt_lines(self.spec(other)), [])


if __name__ == "__main__":
    unittest.main()
