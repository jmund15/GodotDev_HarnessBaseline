#!/usr/bin/env python3
"""Proof for the shared-repo leak gate: a push refuses a real session id and an owner's verbatim words.

    python3 .claude/tests/test_baseline_leakgate.py

Plants a fake Claude config directory (`projects/<project>/<session>.jsonl`) holding an owner prompt, a pasted
harness line, a tool-result row, a compaction row, a queued prompt, an answer and an SDK child's brief, then asserts
which added lines the scanner refuses and which fact matched. It asserts decisions, never message wording.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

IDENTITY = Path(__file__).resolve().parents[1] / "tools" / "baseline_identity.py"
spec = importlib.util.spec_from_file_location("baseline_identity_under_test", IDENTITY)
identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(identity)
sys.path.insert(0, str(IDENTITY.parent))

REAL_ID = "5b3f9c1e-7a42-4d08-9e6b-2c1d0f8a4e37"
REAL_DIR_ID = "c4d2e6f8-1a3b-4c5d-8e7f-90a1b2c3d4e5"
AUTHORED_IDS = ("00000000-0000-4000-8000-000000000001", "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")

OWNER_WORDS = "make the crystal vault door open only after the third lantern has been lit in order"
QUEUED_WORDS = "keep the moss garden tiles quiet until the courier bird finishes her slow lap"
ANSWER_WORDS = "send the amber ledger to the north archive before the lamps are trimmed tonight"
HARNESS_WORDS = "a guard that blocks justified work is a guard defect and is fixed at its owner"
TOOL_WORDS = "the quarry cart rolled past the seventh marker while the tide was still going out"
COMPACT_WORDS = "the summary says the glasshouse inventory was reconciled against the ferry manifest"
SDK_WORDS = "child brief: audit the copper kettle ledger against the tin roof receipts thoroughly"
SHORT_PHRASE = "please fix the bug"
# The owner's artifact comments reach a transcript only as a comment tool's result; rows cut from a captured one (trimmed).
COMMENT_WORDS = "the lantern stairs read as one flat wall of text and need a tabbed header instead"
GUEST_WORDS = "a guest wrote that the harbor bell tower should chime twice before the morning ferry"
ECHO_WORDS = "a file the shell printed holds a pasted comment about the moss garden gate hinges"
COMMENT_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "owner_comments" / "live_rows.jsonl"


def _comment_rows() -> list:
    live = {item["label"]: item["row"] for item in map(json.loads, COMMENT_FIXTURE.read_text(encoding="utf-8").splitlines())}
    wrap = lambda words: "<untrusted-comment-0123456789ab>%s</untrusted-comment-0123456789ab>" % words

    def result(tool_use_id, owner_words, guest_words):
        row = json.loads(json.dumps(live["read_all_comments_result"]))
        block = row["message"]["content"][0]
        body = json.loads(block["content"])
        body["threads"][0]["first_comment"]["text"] = wrap(owner_words)
        body["threads"][1]["first_comment"].update(text=wrap(guest_words), by_user=False)
        block.update(tool_use_id=tool_use_id, content=json.dumps(body, separators=(",", ":")))
        return row

    echoed = result("toolu_bash", ECHO_WORDS, ECHO_WORDS)
    return [dict(row, entrypoint="cli") for row in (live["read_all_comments_call"],
                                                    result("toolu_40", COMMENT_WORDS, GUEST_WORDS), echoed)]


def _slug(path: str) -> str:
    """A project folder's name for a working directory: every character outside [A-Za-z0-9] becomes `-`."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path).rstrip("/\\"))


def _row(**fields) -> str:
    return json.dumps(fields, separators=(",", ":"))  # a transcript row is compact JSON


def _plant(config: Path) -> Path:
    """A fake config directory; returns its `projects` folder."""
    projects = config / "projects"
    proj = projects / "-fake-project"
    proj.mkdir(parents=True)
    owner = [
        _row(type="user", uuid="u1", origin={"kind": "human"}, entrypoint="cli",
             message={"role": "user", "content": OWNER_WORDS + " " + SHORT_PHRASE}),
        _row(type="user", uuid="u2", origin={"kind": "human"}, entrypoint="cli",
             message={"role": "user", "content": "look at this: " + HARNESS_WORDS + " thanks"}),
        _row(type="user", uuid="u3", entrypoint="cli",
             message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                                    "content": TOOL_WORDS}]}),
        _row(type="user", uuid="u4", isCompactSummary=True, entrypoint="cli",
             message={"role": "user", "content": COMPACT_WORDS}),
        _row(type="attachment", uuid="u5", attachment={"type": "queued_command", "prompt": QUEUED_WORDS}),
        _row(type="user", uuid="u6", entrypoint="cli", toolUseResult={
            "questions": [{"question": "Which archive?"}], "answers": {"Which archive?": ANSWER_WORDS}},
             message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2",
                                                    "content": "User has answered your questions"}]}),
    ]
    owner += [_row(**row) for row in _comment_rows()]
    (proj / (REAL_ID + ".jsonl")).write_text("\n".join(owner) + "\n", encoding="utf-8")
    (proj / REAL_DIR_ID).mkdir()
    # A proof run in a throwaway checkout writes its own transcript under a temp-folder project, with an authored id.
    scratch = projects / (_slug(tempfile.gettempdir()) + "-harness-proof-abc-tmp1x2y3z")
    scratch.mkdir()
    (scratch / (AUTHORED_IDS[1] + ".jsonl")).write_text("{}\n", encoding="utf-8")
    sdk = [_row(type="user", uuid="s1", entrypoint="sdk-cli", message={"role": "user", "content": SDK_WORDS})]
    (proj / "99999999-aaaa-4bbb-8ccc-dddddddddddd.jsonl").write_text("\n".join(sdk) + "\n", encoding="utf-8")
    return projects


def _diff(*lines: str, path: str = "docs/a.md") -> str:
    body = "".join("+" + line + "\n" for line in lines)
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}"


def _raw_diff(*body: str, header: bool = True) -> str:
    """A unified diff body from raw lines (`+added`, ` context`, `-removed`), with or without a hunk header."""
    start = "--- a/docs/a.md\n+++ b/docs/a.md\n" + ("@@ -1,9 +1,9 @@\n" if header else "")
    return start + "".join(line + "\n" for line in body)


def _diff_kinds(index, diff: str) -> set:
    profile = identity.build_profile()
    profile["leaks"] = index
    return {hit.token_kind for hit in identity.scan_changed(diff, profile)}


def _kinds(index, *lines: str) -> set:
    profile = identity.build_profile()
    profile["leaks"] = index
    return {hit.token_kind for hit in identity.scan_changed(_diff(*lines), profile)}


def _index(tmp: Path, public: str = "") -> object:
    projects = _plant(tmp / "config")
    return identity.LeakIndex(projects, lambda: public, cache_dir=tmp / "cache")


def _with_tmp(case):
    def run():
        with tempfile.TemporaryDirectory() as tmp:
            case(Path(tmp))
    run.__name__ = case.__name__
    return run


@_with_tmp
def test_a_session_id_naming_a_transcript_or_its_folder_is_refused(tmp: Path) -> None:
    index = _index(tmp)
    assert "session_id" in _kinds(index, "see " + REAL_ID + " for the run")
    assert "session_id" in _kinds(index, "see " + REAL_DIR_ID.upper())


@_with_tmp
def test_an_authored_session_id_passes_even_when_a_proof_left_its_transcript_in_a_temp_project(tmp: Path) -> None:
    index = _index(tmp)
    assert _kinds(index, *AUTHORED_IDS, AUTHORED_IDS[1][:8]) == set()
    assert "session_id" in _kinds(index, REAL_ID)


@_with_tmp
def test_an_8_hex_prefix_of_a_real_session_id_is_refused_and_an_unknown_one_passes(tmp: Path) -> None:
    index = _index(tmp)
    assert "session_id" in _kinds(index, "run " + REAL_ID[:8] + " ended")
    assert _kinds(index, "run 0a1b2c3d ended and feedface too") == set()
    assert _kinds(index, "an 8-digit date 20261216 and word " + REAL_ID[:7]) == set()


@_with_tmp
def test_owner_words_are_refused_after_case_and_whitespace_folding(tmp: Path) -> None:
    index = _index(tmp)
    assert "owner_words" in _kinds(index, "> " + OWNER_WORDS)
    assert "owner_words" in _kinds(index, "  " + OWNER_WORDS.upper().replace(" ", "   ") + "  ")
    split = OWNER_WORDS.split(" ")
    mid = len(split) // 2
    assert "owner_words" in _kinds(index, " ".join(split[:mid]), " ".join(split[mid:]))


@_with_tmp
def test_owner_words_inside_a_json_string_are_refused(tmp: Path) -> None:
    index = _index(tmp)
    row = json.dumps({"type": "user", "message": {"content": "first line\n" + OWNER_WORDS + "\nlast line"}})
    assert "owner_words" in _kinds(index, row)


@_with_tmp
def test_a_queued_prompt_and_an_answer_are_owner_words(tmp: Path) -> None:
    index = _index(tmp)
    assert "owner_words" in _kinds(index, QUEUED_WORDS)
    assert "owner_words" in _kinds(index, ANSWER_WORDS)


@_with_tmp
def test_an_owner_comment_read_through_the_comment_tool_is_owner_words(tmp: Path) -> None:
    assert "owner_words" in _kinds(_index(tmp), COMMENT_WORDS)


@_with_tmp
def test_another_persons_comment_and_a_comment_shaped_tool_output_pass(tmp: Path) -> None:
    assert _kinds(_index(tmp), GUEST_WORDS, ECHO_WORDS) == set()


@_with_tmp
def test_a_cache_built_before_comments_counted_is_rebuilt_not_trusted(tmp: Path) -> None:
    import pickle
    projects = _plant(tmp / "config")
    cache = tmp / "cache"
    cache.mkdir()
    old = {"version": identity._CACHE_VERSION - 1, "files": {}, "bits": bytearray(identity._GRAM_BITS >> 3)}
    (cache / "owner_words.pkl").write_bytes(pickle.dumps(old, protocol=5))
    index = identity.LeakIndex(projects, lambda: "", cache_dir=cache)
    assert "owner_words" in _kinds(index, COMMENT_WORDS)


@_with_tmp
def test_words_only_in_tool_output_compaction_or_an_sdk_child_pass(tmp: Path) -> None:
    index = _index(tmp)
    assert _kinds(index, TOOL_WORDS, COMPACT_WORDS, SDK_WORDS) == set()


@_with_tmp
def test_a_run_already_in_the_public_tree_passes(tmp: Path) -> None:
    index = _index(tmp, public="Doctrine: " + HARNESS_WORDS + ".\n")
    assert _kinds(index, "text " + HARNESS_WORDS) == set()
    unpublished = _index(tmp / "other")
    assert "owner_words" in _kinds(unpublished, "text " + HARNESS_WORDS)


TYPED_PATH = ".claude/scripts/profile_functions_for_the_leak_proof.ps1"
PATH_PROMPT = "please open " + TYPED_PATH + " and then " + ANSWER_WORDS


def _public_repo(tmp: Path, prefix: str = "") -> Path:
    """A git repository whose one commit holds `TYPED_PATH` under `prefix`: the shared tree a publish reads as
    public, where a consumer's row path sits under its layer's folder."""
    from _git_fixture import commit_all, init_repo
    repo = tmp / "shared"
    init_repo(repo)
    (repo / prefix / TYPED_PATH).parent.mkdir(parents=True)
    (repo / prefix / TYPED_PATH).write_text("echo ok\n", encoding="utf-8")
    commit_all(repo, "seed")
    return repo


def _path_index(tmp: Path, public_rev_repo: Path | None) -> object:
    """A leak index over a transcript whose owner typed `TYPED_PATH`, with the shared repo's HEAD as public text."""
    projects = tmp / "config" / "projects"
    (projects / "-typed-path").mkdir(parents=True)
    row = _row(type="user", uuid="t1", origin={"kind": "human"}, entrypoint="cli",
               message={"role": "user", "content": PATH_PROMPT})
    (projects / "-typed-path" / "3e7a1c9b-5d24-4f68-8b0a-9c1d2e3f4a5b.jsonl").write_text(row + "\n", encoding="utf-8")
    public = (lambda: identity._tree_text("HEAD", public_rev_repo)) if public_rev_repo else (lambda: "")
    return identity.LeakIndex(projects, public, cache_dir=tmp / "cache")


@_with_tmp
def test_a_repo_path_the_public_tree_holds_is_public_even_when_the_owner_typed_it(tmp: Path) -> None:
    row_line = "- " + TYPED_PATH + " (M)"
    assert "owner_words" in _kinds(_path_index(tmp / "unpublished", None), row_line)
    held = _path_index(tmp / "held", _public_repo(tmp))
    assert _kinds(held, row_line) == set()
    assert "owner_words" in _kinds(held, "- .claude/tools/a.py: " + ANSWER_WORDS)
    assert "owner_words" in _kinds(held, "text " + PATH_PROMPT.replace(TYPED_PATH, "an unrelated plain phrase of words"))


@_with_tmp
def test_a_path_the_public_tree_holds_under_a_layer_folder_is_public(tmp: Path) -> None:
    held = _path_index(tmp, _public_repo(tmp, "template"))
    assert _kinds(held, "- " + TYPED_PATH + " (A)") == set()
    assert "owner_words" in _kinds(held, "- .claude/scripts/another_path_the_tree_never_held_at_all.ps1 (A) " + ANSWER_WORDS)


@_with_tmp
def test_a_public_path_never_opens_a_session_id(tmp: Path) -> None:
    index = _index(tmp, public=".claude/tests/fixtures/" + REAL_ID + ".jsonl\n")
    assert "session_id" in _kinds(index, "- .claude/tests/fixtures/" + REAL_ID + ".jsonl (D)")


@_with_tmp
def test_a_short_common_phrase_passes(tmp: Path) -> None:
    index = _index(tmp)
    assert _kinds(index, SHORT_PHRASE, "Please Fix The Bug.") == set()


@_with_tmp
def test_a_machine_without_transcripts_reports_not_run(tmp: Path) -> None:
    empty = tmp / "nothing" / "projects"
    index = identity.LeakIndex(empty, lambda: "", cache_dir=tmp / "cache")
    assert index.ran is False and index.why_not
    assert _kinds(index, OWNER_WORDS, REAL_ID) == set()
    assert _index(tmp / "planted").ran is True


@_with_tmp
def test_the_cache_serves_an_unchanged_corpus_and_sees_a_new_transcript(tmp: Path) -> None:
    first = _index(tmp)
    assert "owner_words" in _kinds(first, OWNER_WORDS)
    again = identity.LeakIndex(tmp / "config" / "projects", lambda: "", cache_dir=tmp / "cache")
    assert again.cache_hit is True and "owner_words" in _kinds(again, OWNER_WORDS)
    late = "pin the brass weathervane to the east gable before the first frost arrives this year"
    extra = tmp / "config" / "projects" / "-fake-project" / "11111111-2222-4333-8444-555555555555.jsonl"
    extra.write_text(_row(type="user", uuid="n1", origin={"kind": "human"}, entrypoint="cli",
                          message={"role": "user", "content": late}) + "\n", encoding="utf-8")
    fresh = identity.LeakIndex(tmp / "config" / "projects", lambda: "", cache_dir=tmp / "cache")
    assert "owner_words" in _kinds(fresh, late)


@_with_tmp
def test_a_proof_project_under_any_temp_root_on_this_machine_is_not_a_session(tmp: Path) -> None:
    virtual = "D:\\scratchroot\\work" if os.name == "nt" else "/scratchroot/work"  # a root no spelling list names
    projects = _plant(tmp / "config")
    odd = projects / (_slug(virtual) + "-harness-proof-xyz")
    odd.mkdir()
    odd_id = "12345678-abcd-4ef0-8123-456789abcdef"
    (odd / (odd_id + ".jsonl")).write_text("{}\n", encoding="utf-8")
    before = tempfile.tempdir
    tempfile.tempdir = virtual
    try:
        index = identity.LeakIndex(projects, lambda: "", cache_dir=tmp / "cache")
    finally:
        tempfile.tempdir = before
    assert _kinds(index, "id " + odd_id) == set()
    assert "session_id" in _kinds(index, "id " + REAL_ID)


class _Vanishing:
    """A directory entry another process removes before its stat."""

    def __init__(self, entry, gone: str) -> None:
        self._entry, self._gone = entry, gone

    def __getattr__(self, name):
        return getattr(self._entry, name)

    def stat(self, *args, **kwargs):
        if self._entry.name.startswith(self._gone):
            raise FileNotFoundError(self._entry.name)
        return self._entry.stat(*args, **kwargs)


@_with_tmp
def test_a_transcript_removed_mid_scan_leaves_the_gate_running(tmp: Path) -> None:
    projects = _plant(tmp / "config")
    gone = "77777777-aaaa-4bbb-8ccc-dddddddddddd"
    (projects / "-fake-project" / (gone + ".jsonl")).write_text("{}\n", encoding="utf-8")
    real_scandir = os.scandir
    os.scandir = lambda path: [_Vanishing(entry, gone) for entry in real_scandir(path)]
    try:
        index = identity.LeakIndex(projects, lambda: "", cache_dir=tmp / "cache")
    finally:
        os.scandir = real_scandir
    assert index.ran is True and not index.notice
    assert {"owner_words"} == _kinds(index, OWNER_WORDS)


@_with_tmp
def test_a_cache_that_cannot_be_written_does_not_disable_the_gate(tmp: Path) -> None:
    projects = _plant(tmp / "config")
    blocker = tmp / "not-a-folder"
    blocker.write_text("a file where the cache folder belongs\n", encoding="utf-8")
    index = identity.LeakIndex(projects, lambda: "", cache_dir=blocker / "cache")
    assert index.ran is True
    assert _kinds(index, OWNER_WORDS, REAL_ID) == {"owner_words", "session_id"}


@_with_tmp
def test_an_unreadable_owner_corpus_leaves_the_id_check_running_and_reports_only_itself_not_run(tmp: Path) -> None:
    projects = _plant(tmp / "config")
    real_loader = identity._load_owner_text

    def broken():
        raise ImportError("no owner-row parser here")

    identity._load_owner_text = broken
    try:
        index = identity.LeakIndex(projects, lambda: "", cache_dir=tmp / "cache")
    finally:
        identity._load_owner_text = real_loader
    assert index.ran is False and index.notice
    assert set(index.unchecked) == {"owner_words"}
    assert _kinds(index, OWNER_WORDS, "run " + REAL_ID) == {"session_id"}


@_with_tmp
def test_an_unreadable_transcript_is_reported_while_the_others_are_checked(tmp: Path) -> None:
    projects = _plant(tmp / "config")
    locked = projects / "-fake-project" / "88888888-aaaa-4bbb-8ccc-dddddddddddd.jsonl"
    locked.write_text("{}\n", encoding="utf-8")
    real_open = open

    def open_but_not_that(path, *args, **kwargs):
        if Path(path) == locked:
            raise PermissionError(str(path))
        return real_open(path, *args, **kwargs)

    identity.open = open_but_not_that
    try:
        index = identity.LeakIndex(projects, lambda: "", cache_dir=tmp / "cache")
    finally:
        del identity.open
    assert index.notice and not index.unchecked
    assert "owner_words" in _kinds(index, OWNER_WORDS)


@_with_tmp
def test_owner_words_never_join_across_an_unchanged_line(tmp: Path) -> None:
    index = _index(tmp)
    split = OWNER_WORDS.split(" ")
    first, second = " ".join(split[:4]), " ".join(split[4:8])  # each under 40 characters; together 40 or more
    assert _kinds(index, first) == set() and _kinds(index, second) == set()
    assert "owner_words" in _diff_kinds(index, _raw_diff("+" + first, "+" + second))
    assert "owner_words" in _diff_kinds(index, _raw_diff("+" + first, "-the line this replaced", "+" + second))
    for header in (True, False):
        assert _diff_kinds(index, _raw_diff("+" + first, " an unchanged line", "+" + second, header=header)) == set()


@_with_tmp
def test_a_transcript_written_with_spaced_json_is_read_and_a_spaced_sdk_child_is_skipped(tmp: Path) -> None:
    projects = tmp / "config" / "projects"
    proj = projects / "-spaced-project"
    proj.mkdir(parents=True)
    spaced_owner = "plant the glass orchard rows in pairs once the first thaw has reached the hill"
    spaced_sdk = "child brief: sort the pewter keys by their age and note every worn tooth you can find"
    own = {"type": "user", "uuid": "p1", "origin": {"kind": "human"}, "entrypoint": "cli",
           "message": {"role": "user", "content": spaced_owner + ' and keep the "tool_result" words out'}}
    child = {"type": "user", "uuid": "p2", "entrypoint": "sdk-cli", "message": {"role": "user", "content": spaced_sdk}}
    (proj / "aaaa0001-aaaa-4bbb-8ccc-dddddddddddd.jsonl").write_text(json.dumps(own) + "\n", encoding="utf-8")
    (proj / "aaaa0002-aaaa-4bbb-8ccc-dddddddddddd.jsonl").write_text(json.dumps(child) + "\n", encoding="utf-8")
    index = identity.LeakIndex(projects, lambda: "", cache_dir=tmp / "cache")
    assert "owner_words" in _kinds(index, spaced_owner)
    assert _kinds(index, spaced_sdk) == set()


@_with_tmp
def test_the_push_refuses_a_commit_carrying_owner_words_and_a_session_id(tmp: Path) -> None:
    import test_baseline_identity as base

    config = tmp / "config"
    _plant(config)
    planted_before = base.PLANTED_CONFIG_DIR
    base.PLANTED_CONFIG_DIR = str(config)
    try:
        for planted in (OWNER_WORDS, "run " + REAL_ID):
            with base._fixture() as path:
                _remote, clone = base._shared_fixture(path)
                base._commit(clone, {"docs/leak.md": "one\n" + planted + "\n"}, "add doc")
                rc, out = base._push(clone, "origin", "HEAD:refs/heads/topic")
                assert rc != 0 and "docs/leak.md:2" in out, (planted, rc, out)
        with base._fixture() as path:
            _remote, clone = base._shared_fixture(path)
            base._commit(clone, {"docs/ok.md": "one\n" + AUTHORED_IDS[0] + "\n" + SHORT_PHRASE + "\n"}, "add doc")
            rc, out = base._push(clone, "origin", "HEAD:refs/heads/topic")
            assert rc == 0, out
    finally:
        base.PLANTED_CONFIG_DIR = planted_before


def main() -> int:
    cases = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    failures = []
    for case in cases:
        try:
            case()
            print("ok " + case.__name__)
        except BaseException as exc:  # noqa: BLE001 - a proof reports every failure, including AttributeError
            failures.append(case.__name__)
            print("FAIL %s: %s: %s" % (case.__name__, type(exc).__name__, exc))
    print("%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
