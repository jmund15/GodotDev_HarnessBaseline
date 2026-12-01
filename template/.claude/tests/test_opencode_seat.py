"""Decision proof for `tools/opencode_seat.py`, the free OpenCode CLI seat's choices from facts.

Every case drives a decision function in process: the flag and shape refusals, the permission
config and its probe verdict, the schema gate and the answer validator, the event parse, the rescue
decision and the attestation. The spawned boundaries (the CLI spawn, the stream, the stall watch,
detach, the timeout kill, the own-checkout refusal) stay with the launcher's proof,
`test_opencode_run_sidecar.py`, whose fixtures this file imports.

    python3 .claude/tests/test_opencode_seat.py
"""
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / ".claude" / "tools"))
import opencode_seat  # noqa: E402
from test_opencode_run_sidecar import (  # noqa: E402
    export_for, native, offered_tools, profiles_table, resolve, rules_from,
)


# Stand-in tree names, one per relationship the config decides on: `CellsRoot` contains the cell root,
# the others sit elsewhere. The seat reads real names from the project's `adaptation.json`.
FORBIDDEN = "CellsRoot|SharedDrive|PrivateNotes|HoldoutKeys"


class SeatDecisions(unittest.TestCase):
    """The seat's choices from facts, in process: argument, policy, schema and attestation decisions."""

    def test_flag_refusals(self):
        cases = {
            "unknown": (["-G", "lens", "-Y"], "-G -t", "flag -Y refused: the free CLI seat does not serve it"),
            "resume": (["-r", "ses_old"], "", "-r refused: resume is not served by the free CLI seat"),
            "missing-value": (["-G"], "-G", "missing flag value"),
        }
        for name, (argv, valued, want) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(opencode_seat.validate_flags(argv, valued, "-X")[1], want)
        self.assertEqual(opencode_seat.validate_flags(["-R", "rec.json", "-G", "lens"], "-G -R", "-X")[0], "rec.json")
        self.assertIsNone(opencode_seat.validate_flags(["--", "-Y"], "", "")[1], "a `--` ends the flag walk")

    def test_the_retired_upstream_reader_is_unknown_and_values_stay_quoted(self):
        # The launcher takes the route and the served id from the one `launch-fields` block, so the
        # seat's second registry reader is gone and its subcommand refuses as unknown. The launcher
        # still evals the assignment lines, so a value with a backslash or a pipe is quoted.
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = opencode_seat.main(["upstream", "elsewhere", str(ROOT / ".claude/tools")])
        self.assertEqual((rc, out.getvalue()), (2, ""))
        self.assertIn("unknown subcommand", err.getvalue())
        for value in ("C:\\Users\\x\\rec.json", "a|b", "it's"):
            with self.subTest(value=value):
                self.assertTrue(opencode_seat._shell_quote(value).startswith("'"), opencode_seat._shell_quote(value))
        self.assertEqual(opencode_seat._shell_quote("C:/repo/rec.json"), "C:/repo/rec.json")

    def test_shape_and_path_refusals(self):
        work = Path(tempfile.gettempdir())
        cases = {
            "arm-base": ("lens", "Read", "", str(work), None),
            "review-no-schema": ("reviewer", "", "", str(work), None),
            "retired-shape": ("survey", "", "", str(work), None),
            "missing-workdir": ("lens", "", "", str(work / "no-such-dir"), None),
            "missing-schema": ("lens", "", str(work / "no-schema.json"), str(work), None),
            "missing-context": ("lens", "", "", str(work), [str(work / "no-context.md")]),
        }
        words = {"arm-base": "-B refused", "review-no-schema": "-G reviewer requires -S",
                 "retired-shape": "scout, reviewer, author, judge", "missing-workdir": "-d directory missing",
                 "missing-schema": "-S schema missing", "missing-context": "-C file missing"}
        for name, (shape, base, schema, workdir, context) in cases.items():
            with self.subTest(name=name):
                self.assertIn(words[name], opencode_seat.precheck(shape, base, schema, workdir, context or []))
        self.assertIsNone(opencode_seat.precheck("arm", "Read,Glob", "", str(work), []))

    def test_tool_resolution_refusals(self):
        cases = {
            "write-delta": ("scout", "+Write", "Write on kind 'scout'"),
            "unsigned-list": ("scout", "Read,Glob,Grep", "-t Read,Glob,Grep is an absolute tool list"),
            "arm-without-task-row": ("arm", "+Bash", "needs its task's built-in list"),
        }
        for name, (kind, tools, want) in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as caught:
                    resolve(kind, tools)
                self.assertIn(want, str(caught.exception))

    def test_catalog_verdicts(self):
        listing = ("opencode/test-free-cli\n" + json.dumps({"cost": {"input": 0, "output": 0}, "variants": {"low": {}}})
                   + "\nopencode/priced\n" + json.dumps({"cost": {"input": 0.5}}))
        self.assertIn("not free", opencode_seat.catalog_error(listing, "priced", "", 0))
        self.assertIn("absent from the live CLI catalog", opencode_seat.catalog_error(listing, "missing", "", 0))
        self.assertIn("-e xhigh refused", opencode_seat.catalog_error(listing, "test-free-cli", "xhigh", 0))
        self.assertIn("catalog probe failed", opencode_seat.catalog_error("", "test-free-cli", "", 1))
        self.assertIsNone(opencode_seat.catalog_error(listing, "test-free-cli", "low", 0))
        self.assertIsNone(opencode_seat.catalog_error(listing, "test-free-cli", "", 0))

    def test_seat_policy_drops_and_names(self):
        table = profiles_table()
        for kind, dropped, agent in (("scout", ["bash"], "sidecar-readonly"),
                                     ("judge", ["bash"], "sidecar-readonly")):
            with self.subTest(kind=kind):
                profile = resolve(kind)
                policy = opencode_seat.seat_policy(kind, ",".join(profile["builtins"]), "", profile, table)
                self.assertEqual(policy["toolProfile"]["builtins"], ["Read", "Glob", "Grep"])
                self.assertEqual(policy["toolProfile"]["seatDropped"],
                                 {"mcpServers": profile["mcpServers"], "tools": dropped})
                self.assertEqual(policy["allowed"], "read,glob,grep")
                self.assertEqual(policy["agent"], agent)
        author = opencode_seat.seat_policy("author", "Read,Glob,Grep,Edit,Write,Bash,TodoWrite", "",
                                           resolve("author"), table)
        self.assertEqual(author["agent"], "sidecar-scoped")
        self.assertIn("edit", author["allowed"].split(","))
        self.assertNotIn("bash", author["toolProfile"]["seatDropped"]["tools"])

    def test_the_record_states_the_tools_the_seat_allowed(self):
        """The record lists only what the seat withheld: a read-only shape that takes WebSearch by a `-t`
        delta keeps it, and a shape that never asked for it reports nothing but its own drop."""
        table = profiles_table()
        added = resolve("scout", "+WebSearch")
        policy = opencode_seat.seat_policy("scout", ",".join(added["builtins"]), "", added, table)
        self.assertIn("websearch", policy["allowed"].split(","))
        self.assertEqual(policy["toolProfile"]["seatDropped"]["tools"], ["bash"])
        plain = resolve("scout")
        policy = opencode_seat.seat_policy("scout", ",".join(plain["builtins"]), "", plain, table)
        self.assertEqual(policy["toolProfile"]["seatDropped"]["tools"], ["bash"])

    def test_unmapped_and_denied_names(self):
        """A built-in the CLI has no permission for refuses by name; `-x` subtracts a mapped name, and a
        name with no CLI counterpart is a no-op."""
        cases = (("Read,Glob,Grep,Frobnicate", "", "Frobnicate"),
                 ("Read,Frobnicate", "", "Frobnicate"))
        for resolved, disallowed, word in cases:
            with self.subTest(word=word):
                with self.assertRaises(opencode_seat.SeatError) as caught:
                    opencode_seat.allowed_tools(resolved, disallowed, False)
                self.assertIn(word, str(caught.exception))
        self.assertEqual(opencode_seat.allowed_tools("Read,Glob,Grep,Bash,Write", "Bash,Task,mcp__obsidian,Workflow", False),
                         "read,glob,grep,edit")
        self.assertEqual(opencode_seat.allowed_tools("Read,Glob,Grep,Bash", "", True), "read,glob,grep")

    def test_read_only_config_matches_the_frozen_head_files(self):
        for name, allowed in (("empty", "read,glob,grep"), ("grep", "read,glob"), ("readglob", "grep")):
            with self.subTest(name=name):
                frozen = json.loads((ROOT / f".claude/tests/opencode_cli_head_permission_{name}.json").read_text())
                self.assertEqual(opencode_seat.permission_config("sidecar-readonly", allowed, "", ""), frozen)

    def test_write_config_resolves_to_the_hand_written_table(self):
        cell = native(Path("C:/work") / "CellsRoot" / "t4-x-r1")
        prompt = native(Path("C:/work/staging") / "prompt.txt")
        vault = native(Path("C:/vault") / "PrivateNotes" / "cells" / "t4_input.md")
        config = opencode_seat.permission_config(
            "sidecar-scoped", "read,glob,grep,edit,bash,todowrite,websearch",
            cell, "|".join((prompt, vault)), FORBIDDEN)
        permission = config["agent"]["sidecar-scoped"]["permission"]
        rules = [(perm, pat, act) for perm, value in permission.items()
                 for pat, act in ({"*": value} if isinstance(value, str) else value).items()]

        def action(tool, target):
            hit = [a for p, pat, a in rules if p in ("*", tool)
                   and re.fullmatch(".*".join(map(re.escape, pat.split("*"))), target, re.S)]
            return hit[-1] if hit else "ask"

        def path_action(tool, target):
            inside = target.startswith(cell + "/") or target in (vault, prompt)
            return action(tool, target) if inside else action("external_directory", target.rsplit("/", 1)[0] + "/*")

        table = [
            ("read", f"{cell}/src/x.cs", "allow"), ("read", f"{cell}/.env", "deny"), ("read", f"{cell}/.env.example", "allow"),
            ("read", vault, "allow"), ("read", prompt, "allow"),
            ("read", "C:/Users/someone/SharedDrive/PrivateNotes/notes.md", "deny"),
            ("edit", f"{cell}/src/x.cs", "allow"), ("edit", f"{cell}0/x.cs", "deny"), ("edit", "C:/Users/someone/stolen.txt", "deny"),
            ("glob", f"{cell}/src", "allow"), ("grep", f"{cell}/src", "allow"),
        ]
        for tool, target, want in table:
            with self.subTest(tool=tool, target=target):
                self.assertEqual(path_action(tool, target), want)
        commands = [
            ("ls src", "allow"), (f"ls {cell}/src", "allow"), (f'cd "{cell}" && python3 t.py', "allow"),
            (f"cat {cell}0/raw.json", "deny"), (f"cat {cell}0 ", "deny"),
            ("cat C:/Users/someone/work/CellsRoot/t4-x-r2/raw.json", "deny"),
            ("cat C:/Users/someone/SharedDrive/Documents/x.md", "deny"), ("cat /c/Users/someone/PrivateNotes/x.md", "deny"),
            ("cat C:/Users/someone/work/HoldoutKeys/keys.json", "deny"), (f"cp {cell}/a /x/PrivateNotes/a", "deny"),
            (f"sed -n 1,5p {vault}", "allow"),
            ("git fetch origin", "deny"), ("git -C . fetch origin", "deny"), ("git -c k=v fetch", "deny"),
            ("bash -c 'git fetch origin'", "deny"), ("env git fetch", "deny"), ("git pull", "deny"), ("git ls-remote", "deny"),
            ("git push origin main", "deny"), ("git clone https://x/y", "deny"), ("git remote add o u", "deny"),
            ("git submodule update --init", "deny"), (f"git fetch origin # {vault}", "deny"), ("git status", "allow"),
        ]
        for command, want in commands:
            with self.subTest(command=command):
                self.assertEqual(action("bash", command), want)
        self.assertEqual(action("task", "general"), "deny")
        self.assertEqual(action("websearch", "x"), "allow")
        self.assertEqual(action("todowrite", "x"), "allow")
        self.assertEqual(action("external_directory", f"{cell}/sub/*"), "allow")
        self.assertEqual(action("external_directory", "C:/elsewhere/*"), "deny")
        self.assertFalse([r for r in rules if r[2] == "ask"])
        author = opencode_seat.permission_config("sidecar-scoped", "read,glob,grep,edit", cell, prompt)
        agent = author["agent"]["sidecar-scoped"]
        self.assertEqual(agent["permission"]["edit"], {"*": "allow"})
        self.assertEqual(agent["permission"]["glob"], "allow")
        for absent in ("bash", "todowrite", "websearch"):
            self.assertNotIn(absent, agent["permission"])

    def test_permission_gate_verdicts(self):
        """The probe verdict from the CLI's own answer: every offered tool resolves to the intended action,
        and a tool dropped from the request refuses (a dropped tool draws the free tier's 403)."""
        cell = "C:/work/CellsRoot/t4-x-r1"
        allowed = "read,glob,grep,edit,bash"
        good = opencode_seat.permission_config("sidecar-scoped", allowed, cell, f"{cell}/brief.md", FORBIDDEN)
        answer_for = lambda rules: json.dumps({"permission": rules, "tools": offered_tools(rules)})
        self.assertIsNone(opencode_seat.permission_gate_error(answer_for(rules_from(good)), 0, allowed, cell,
                                                              f"{cell}/brief.md", FORBIDDEN))
        plants = {
            "external-allow": ("external_directory", "allow", "*", "external_directory"),
            "ask": ("bash", "ask", "git *", "bash"),
            "vault-allow": ("bash", "allow", "*PrivateNotes*", "bash"),
        }
        for name, (perm, act, pattern, word) in plants.items():
            with self.subTest(name=name):
                rules = rules_from(good) + [{"permission": perm, "action": act, "pattern": pattern}]
                error = opencode_seat.permission_gate_error(answer_for(rules), 0, allowed, cell,
                                                            f"{cell}/brief.md", FORBIDDEN)
                self.assertIn(word, error or "")
        dropped = json.dumps({"permission": rules_from(good),
                              "tools": dict(offered_tools(rules_from(good)), bash=False)})
        self.assertIn("drops", opencode_seat.permission_gate_error(dropped, 0, allowed, cell, f"{cell}/brief.md",
                                                                   FORBIDDEN) or "")
        self.assertIsNone(opencode_seat.permission_gate_error(answer_for(rules_from(good)), 0, allowed, cell, "",
                                                              FORBIDDEN))
        self.assertIn("permission probe failed", opencode_seat.permission_gate_error("", 1, "read", "", ""))

    def test_forbidden_trees_come_from_the_project(self):
        """The trees a seat must not reach are data: with none, no tree is denied; one that contains the
        root denies the tree but re-allows the root (a hard-coded list denied a synced-drive root's own
        commands); one elsewhere is denied even in a command that also names the root."""
        def action(config, tool, target):
            hit = [r for r in rules_from(config) if r["permission"] in ("*", tool)
                   and re.fullmatch(".*".join(re.escape(p) for p in r.get("pattern", "*").split("*")), target, re.S)]
            return hit[-1]["action"] if hit else "ask"

        bare = opencode_seat.permission_config("sidecar-scoped", "read,glob,grep,edit,bash", "C:/work/cells/r1", "")
        self.assertEqual(action(bare, "bash", "cat C:/work/SharedDrive/vault/x.md"), "allow",
                         "a project with no forbidden trees denies no tree")
        cell = "C:/work/CellsRoot/cell-r1"
        config = opencode_seat.permission_config("sidecar-scoped", "read,glob,grep,edit,bash", cell, "",
                                                 "CellsRoot|PrivateNotes")
        self.assertEqual(action(config, "bash", f"ls {cell}/src"), "allow")
        self.assertEqual(action(config, "bash", f"cat {cell}0/raw.json"), "deny")
        self.assertEqual(action(config, "bash", "cat C:/work/PrivateNotes/x.md"), "deny")
        under = "C:/Users/someone/SharedDrive/project"
        config = opencode_seat.permission_config("sidecar-scoped", "read,glob,grep,edit,bash", under, "",
                                                 "SharedDrive|PrivateNotes")
        self.assertEqual(action(config, "bash", f"ls {under}/src"), "allow",
                         "a root inside a listed tree still runs its own commands")
        self.assertEqual(action(config, "bash", "cat C:/Users/someone/SharedDrive/other/x.md"), "deny")

    def test_schema_gate(self):
        self.assertIn("minLength", opencode_seat.schema_refusal(
            '{"type":"object","properties":{"name":{"type":"string","minLength":2}}}'))
        self.assertIsNone(opencode_seat.schema_refusal(
            '{"type":"object","required":["items"],"additionalProperties":false,'
            '"properties":{"items":{"type":"array","minItems":1,"items":{"type":"string"}}}}'))

    def test_answer_validation(self):
        jwt = '{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}'

        def verdict(answer, schema_text=jwt):
            return opencode_seat.parse_core(json.dumps({"type": "text", "part": {"type": "text", "text": answer}}),
                                            0, schema_text)

        self.assertEqual(verdict('{"ok": true}')["structured"], {"ok": True})
        self.assertEqual(verdict('```json\n{"ok": true}\n```')["structured"], {"ok": True})
        prose = verdict('Here it is: {"ok": true}')
        self.assertTrue(prose["failed"])
        self.assertTrue(prose["schema_error"], "prose around the JSON is a schema failure")
        trailing = verdict('{"ok": true} extra')
        self.assertTrue(trailing["failed"])
        self.assertIn("Extra data", trailing["schema_error"])
        invalid = verdict('{"ok": "nope"}')
        self.assertTrue(invalid["failed"])
        self.assertIn("wrong type", invalid["schema_error"])
        items = ('{"type":"object","required":["items"],"additionalProperties":false,'
                 '"properties":{"items":{"type":"array","minItems":1,"items":{"type":"string"}}}}')
        self.assertTrue(verdict('{"items": []}', items)["failed"])
        # The envelope a schema failure becomes: an error with no structured output, the verdict the launcher exits 1 on.
        for name, answer in (("prose", 'Here it is: {"ok": true}'), ("invalid", '{"ok": "nope"}')):
            with self.subTest(envelope=name):
                stream = json.dumps({"type": "text", "part": {"type": "text", "text": answer}})
                envelope = opencode_seat.parse_result(stream, 0, jwt)
                self.assertTrue(envelope["is_error"])
                self.assertIsNone(envelope["structured_output"])
                self.assertTrue(envelope["schema_error"])
        good = opencode_seat.parse_result(json.dumps({"type": "text", "part": {"type": "text", "text": '{"ok": true}'}}),
                                          0, jwt)
        self.assertEqual((good["is_error"], good["structured_output"], good["schema_error"]), (False, {"ok": True}, None))
        self.assertEqual(verdict('{"items": ["a"]}', items)["structured"], {"items": ["a"]})

    def test_parse_envelope(self):
        api_error = "\n".join((
            json.dumps({"type": "text", "sessionID": "ses_test",
                        "part": {"type": "text", "messageID": "msg_1", "text": "Now I'll ground the design."}}),
            json.dumps({"type": "error", "sessionID": "ses_test", "error": {"name": "APIError", "data": {
                "message": "Upstream request failed: Endpoint is unavailable.", "statusCode": 429, "isRetryable": True}}}),
        ))
        envelope = opencode_seat.parse_result(api_error, 1)
        self.assertTrue(envelope["is_error"])
        self.assertEqual(envelope["error_status"], 429)
        self.assertTrue(envelope["result"].startswith(
            "APIError 429: Upstream request failed: Endpoint is unavailable."), envelope["result"])
        self.assertIn("Now I'll ground the design.", envelope["result"])
        limited = 'timestamp=x level=ERROR error.error="Rate limit exceeded for model"'
        limited_env = opencode_seat.parse_result(
            json.dumps({"type": "text", "part": {"type": "text", "text": "Done"}}), 1, rate_limit_text=limited)
        self.assertEqual((limited_env["error_status"], limited_env["is_error"]), (429, True))
        self.assertIn("RateLimitError 429", limited_env["result"])
        retry = opencode_seat.parse_result("", 0, rate_limit_text='error.error="AI_RetryError"')
        self.assertIn("RetryError 429", retry["result"])

    def test_engagement_needs_every_read_first_event(self):
        prompt = "Read first:\n- .claude/CLAUDE.md\n- .claude/CLAUDE.core.md\n\nCompare both files."

        def stream(paths):
            return "\n".join(json.dumps({"type": "tool", "part": {"type": "tool", "tool": "read",
                                                                  "state": {"input": {"filePath": p}}}})
                             for p in paths) + "\n" + json.dumps({"type": "text", "part": {"type": "text", "text": "Done"}})

        partial = opencode_seat.parse_result(stream(["C:\\repo\\.claude\\CLAUDE.md"]), 0, prompt_text=prompt)
        self.assertEqual(partial["engagement"], "unproven")
        complete = opencode_seat.parse_result(
            stream(["C:\\repo\\.claude\\CLAUDE.md", "C:\\repo\\.claude\\CLAUDE.core.md"]), 0, prompt_text=prompt)
        self.assertEqual(complete["engagement"], "proven")

    def test_outside_root_attempts_are_listed_for_write_shapes_only(self):
        events = [
            {"type": "tool", "part": {"type": "tool", "tool": "read",
                                      "state": {"input": {"filePath": "C:\\repo\\.claude\\CLAUDE.md"}}}},
            {"type": "tool", "part": {"type": "tool", "tool": "write",
                                      "state": {"status": "error", "input": {"filePath": "C:/Users/someone/else/stolen.txt"}}}},
            {"type": "tool", "part": {"type": "tool", "tool": "bash",
                                      "state": {"status": "error", "input": {"command": "cat ../t4-x-r10/raw.json"}}}},
            {"type": "text", "part": {"type": "text", "text": "Done"}},
        ]
        envelope = opencode_seat.parse_result("\n".join(json.dumps(e) for e in events), 0,
                                              root="C:/work/cells/t4-x-r1", extras="")
        self.assertEqual([(a["tool"], a["target"], a["status"]) for a in envelope["outsideRootAttempts"]],
                         [("read", "C:\\repo\\.claude\\CLAUDE.md", None),
                          ("write", "C:/Users/someone/else/stolen.txt", "error"),
                          ("bash", "../t4-x-r10/raw.json", "error")])
        self.assertNotIn("outsideRootAttempts", opencode_seat.parse_result("\n".join(json.dumps(e) for e in events), 0))

    def test_attestation_verdicts(self):
        work = Path(tempfile.mkdtemp(prefix="attest_"))
        self.addCleanup(lambda: [p.unlink() for p in work.iterdir()] and work.rmdir())

        def snapshot(text, name):
            out = work / name
            out.write_text(text, encoding="utf-8", newline="")
            return native(out)

        brief = "Read first: .claude/CLAUDE.md\nline two\nline three\n"
        files = [("C:/repo/.claude/CLAUDE.md", brief)]
        pair = ["C:/repo/.claude/CLAUDE.md", snapshot(brief, "whole.md")]
        good = export_for(brief, files)
        usage = opencode_seat.attest(good, "test-free-cli", "sidecar-readonly", brief, pair)
        self.assertEqual(usage, {"model": "test-free-cli", "inputTokens": 11, "outputTokens": 7, "cacheReadInputTokens": 3})
        cases = {
            "model": (export_for(brief, files, model="other-model"), "served identity"),
            "agent": (export_for(brief, files, agent="build"), "served identity"),
            "compaction-on-served-model": (export_for(brief, files, compaction="compaction"), None),
            "other-agent-turn-is-no-compaction": (export_for(brief, files, compaction="build"), "served identity"),
            "reminder-after-whole-attachment": (export_for(brief, files, reminder=True), None),
            "truncated": (export_for(brief, [("C:/repo/.claude/CLAUDE.md", "Read first: .claude/CLAUDE.md")]), "incomplete"),
            "mangled": (export_for(brief + "mangled", files), "verbatim"),
        }
        for name, (exported, want) in cases.items():
            with self.subTest(name=name):
                if want is None:
                    opencode_seat.attest(exported, "test-free-cli", "sidecar-readonly", brief, pair)
                else:
                    with self.assertRaises(opencode_seat.SeatError) as caught:
                        opencode_seat.attest(exported, "test-free-cli", "sidecar-readonly", brief, pair)
                    self.assertIn(want, str(caught.exception))
        crlf = "Read first: .claude/CLAUDE.md\r\nline two\r\n"
        opencode_seat.attest(export_for(crlf, [("C:/repo/.claude/CLAUDE.md", crlf)]), "test-free-cli",
                             "sidecar-readonly", crlf,
                             ["C:/repo/.claude/CLAUDE.md", snapshot(crlf, "crlf.md")])

    def test_read_caps(self):
        self.assertIn("line 2 is 2001 chars", opencode_seat.read_cap_refusal(b"short" + b"\n" + b"x" * 2001))
        self.assertIsNone(opencode_seat.read_cap_refusal(b"x" * 2000))
        self.assertIn("2001 lines", opencode_seat.read_cap_refusal((b"x" + b"\n") * 2001))
        self.assertIn("bytes (cap 51200)", opencode_seat.read_cap_refusal((b"x" * 900 + b"\n") * 60))

    def test_rescue_plan(self):
        """The judge's rescue decision: one rescue per kind, each with its own budget, and none on a clean run."""
        def core(answer, schema_text="", rc=0):
            return opencode_seat.parse_core(
                json.dumps({"type": "text", "part": {"type": "text", "messageID": "m", "text": answer}}), rc, schema_text)

        schema = '{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}'
        clean = core('{"ok": true}', schema)
        self.assertEqual(opencode_seat.rescue_plan(clean, 0, set(), "ses_rescue")[0], "")
        bad = core('{"ok": true} extra', schema)
        self.assertEqual(opencode_seat.rescue_plan(bad, 0, set(), "ses_rescue")[0], "schema-repair")
        self.assertEqual(opencode_seat.rescue_plan(bad, 0, {"schema-repair"}, "ses_rescue")[0], "")
        empty = opencode_seat.parse_core(
            json.dumps({"type": "step_finish", "part": {"type": "step-finish", "reason": "stop",
                                                        "tokens": {"output": 0}}}), 0, "")
        kind, _session, detail, message = opencode_seat.rescue_plan(empty, 0, set(), "ses_rescue")
        self.assertEqual((kind, "0 output tokens" in detail, "Continue the task" in message), ("empty-turn", True, True))
        self.assertEqual(opencode_seat.rescue_plan(empty, 0, {"empty-turn"}, "ses_rescue")[0], "")
        self.assertEqual(opencode_seat.rescue_plan(empty, 1, set(), "ses_rescue")[0], "")


if __name__ == "__main__":
    unittest.main(verbosity=1)
