"""Proof for the ladder cut `for-role` prints above its plan-filtered tier table.

The slice is what a dispatcher reads instead of the whole ladder: the requested tiers' work-shape rows, the
Role guidance rows whose registry `roles` claim a named tier and the selection-line bullets; the term and
axis glossaries stay in the ladder file. `model_registry.py ladder-slice` is retired and names `for-role`; crediting a delivered
table is the dispatch gate's (`tests/test_model_ladder_gate.py`).
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"
HOOKS = HERE.parent / "hooks"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mr():
    sys.path.insert(0, str(TOOLS))
    return _load("mr_ladder_slice", TOOLS / "model_registry.py")


@pytest.fixture(scope="module")
def live_lines(mr):
    return mr.ladder_path().read_text(encoding="utf-8").splitlines()


def _slice(mr, *tiers):
    return mr.ladder_slice(list(tiers))


def _guidance_rows(text):
    rows, in_guidance = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            in_guidance = line.strip() == "## Role guidance"
            continue
        if in_guidance and line.startswith("| "):
            cell = line.strip().strip("|").split("|")[0].strip()
            if cell.lower() != "model" and not set(cell) <= {"-", " ", ":"}:
                rows.append(cell)
    return rows


def test_slice_keeps_exactly_the_rows_claiming_a_named_tier(mr):
    data = mr.load()
    ladder = mr.ladder_path().read_text(encoding="utf-8")
    every = _guidance_rows(ladder)
    wanted = {"architect"}
    claiming = [c for c in every if wanted & set(mr.ladder_cell_tiers(c, data, supplementary=True))]
    assert claiming and len(claiming) < len(every)
    assert _guidance_rows(_slice(mr, "architect")) == claiming


def test_slice_covers_the_union_of_two_tiers_in_ladder_order(mr):
    data = mr.load()
    every = _guidance_rows(mr.ladder_path().read_text(encoding="utf-8"))
    wanted = {"architect", "scout"}
    expected = [c for c in every if wanted & set(mr.ladder_cell_tiers(c, data, supplementary=True))]
    assert _guidance_rows(_slice(mr, "architect", "scout")) == expected


def test_slice_carries_requested_tier_rows_and_selection_lines_whole(mr, live_lines):
    text = _slice(mr, "architect")
    lines = text.splitlines()
    guidance = live_lines.index("## Role guidance")
    table_end = max(i for i, l in enumerate(live_lines) if l.startswith("| "))
    for line in live_lines[table_end + 1:]:
        if line.startswith("## Compaction"):
            break
        assert line in lines, line
    assert "## Compaction" not in lines and "Compaction" in lines[-1]
    assert any(l.startswith("| `architect` |") for l in lines)
    for other in ("orchestrator", "executor", "fanout", "scout"):
        assert not any(l.startswith("| `%s` |" % other) for l in lines), other


def test_slice_leaves_the_glossaries_in_the_ladder_and_points_at_it(mr):
    text = _slice(mr, "executor")
    assert "Terms the cells use" not in text and "## Axis definitions" not in text
    assert "**oracle:**" not in text and "**intel:**" not in text
    assert "model_ladder_evidence.md" in text.splitlines()[-1]


def test_a_two_tier_slice_keeps_both_tier_rows_and_the_validation_line_only_with_fanout(mr):
    lines = _slice(mr, "architect", "scout").splitlines()
    assert any(l.startswith("| `architect` |") for l in lines) and any(l.startswith("| `scout` |") for l in lines)
    assert not any(l.startswith("`validation` is not a tier") for l in lines)
    assert any(l.startswith("`validation` is not a tier") for l in _slice(mr, "fanout").splitlines())


def test_the_executor_slice_is_well_under_the_whole_ladder(mr):
    whole = len(mr.ladder_path().read_bytes())
    assert len(_slice(mr, "executor").encode("utf-8")) < whole * 0.85


def test_slice_of_one_tier_is_smaller_than_the_whole_ladder_on_the_live_ladder(mr):
    whole = len(mr.ladder_path().read_bytes())
    for tier in mr.TIER_ORDER:
        assert len(_slice(mr, tier).encode("utf-8")) < whole, tier


def test_validation_folds_onto_fanout(mr):
    assert _slice(mr, "validation") == _slice(mr, "fanout")


def test_unknown_tier_fails_closed(mr):
    with pytest.raises(mr.RegistryError):
        _slice(mr, "wizard")


def test_a_ladder_without_a_claimant_fails_closed(mr, tmp_path):
    ladder = tmp_path / "ladder.md"
    ladder.write_text("# L\n\n## Role definitions\n\nx\n\n## Role guidance\n\n"
                      "| model | strengths | evidence |\n|---|---|---|\n| nomodel | x | pub |\n\n"
                      "## Axis definitions\n\nx\n", encoding="utf-8")
    with pytest.raises(mr.RegistryError):
        mr.ladder_slice(["architect"], path=ladder)


def test_a_drifted_table_fails_closed(mr, tmp_path):
    ladder = tmp_path / "ladder.md"
    ladder.write_text("## Role definitions\n\nx\n\n## Role guidance\n\n| name | notes |\n|---|---|\n| a | b |\n",
                      encoding="utf-8")
    with pytest.raises(mr.RegistryError):
        mr.ladder_slice(["architect"], path=ladder)


def test_cli_ladder_slice_is_retired_and_names_for_role(mr, capsys):
    assert mr.main(["ladder-slice", "architect"]) == 2
    err = capsys.readouterr().err
    assert "retired" in err and "for-role <tier>" in err


def test_for_role_refusals_state_the_shape_and_one_valid_call(mr, capsys):
    """§11: a refused for-role call names what it accepts and one call that works, not just `usage:`."""
    assert mr.main(["for-role"]) == 2
    err = capsys.readouterr().err
    assert "accepts:" in err and "example:" in err and "for-role executor" in err
    assert mr.main(["for-role", "executor", "--from", "no-such-transport"]) == 2
    err = capsys.readouterr().err
    assert "unknown transport" in err and "accepts:" in err and "example:" in err
    assert mr.main(["for-role", "executor", "--from"]) == 2
    err = capsys.readouterr().err
    assert "--from needs a transport name" in err and "accepts:" in err and "example:" in err


def test_for_role_prints_the_slice_above_its_table(mr, tmp_path, monkeypatch):
    """A planted capacity cache: the table reads cache-first and never probes the machine's plans."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    from _capacity_fixtures import write_capacity_cache
    cache = write_capacity_cache(tmp_path / "capacity.json", mr.load())
    monkeypatch.setenv("PROVIDER_CAPACITY_CACHE", str(cache))
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert mr.main(["for-role", "architect", "--from", "anthropic"]) == 0
    text = out.getvalue()
    assert "## Role definitions" in text
    assert text.index("## Role definitions") < text.index("for-role: tiers architect")


def _fixed_launchers(monkeypatch):
    """Launcher counts are live state (running jobs come and go); pin them so two call sites compare."""
    sys.path.insert(0, str(TOOLS))
    import sidecar_fanout
    monkeypatch.setattr(sidecar_fanout, "plan_load", lambda data=None: {})


def test_for_role_prints_exactly_for_role_text(mr, tmp_path, monkeypatch):
    """The CLI and the dispatch deny share one body: a deny must print what `for-role` prints."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    from _capacity_fixtures import write_capacity_cache
    _fixed_launchers(monkeypatch)
    cache = write_capacity_cache(tmp_path / "capacity.json", mr.load())
    monkeypatch.setenv("PROVIDER_CAPACITY_CACHE", str(cache))
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "for-role-text")
    for tiers in (["architect"], mr.TIER_ORDER):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert mr.main(["for-role", *tiers, "--from", "anthropic"]) == 0
        text, ladder_error = mr.for_role_text(list(tiers), seat="anthropic")
        assert ladder_error is None
        assert out.getvalue() == text


def test_for_role_stages_no_receipt_when_the_ladder_cut_fails(mr, tmp_path, monkeypatch, capsys):
    """A failed cut prints no doctrine, so the gate must not credit its tiers."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    from _capacity_fixtures import write_capacity_cache
    cache = write_capacity_cache(tmp_path / "capacity.json", mr.load())
    monkeypatch.setenv("PROVIDER_CAPACITY_CACHE", str(cache))
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "for-role-cut-fails")

    def broken_cut(*_a, **_k):
        raise mr.RegistryError("planted cut failure")
    staged = []
    monkeypatch.setattr(mr, "ladder_slice", broken_cut)
    monkeypatch.setattr(mr, "_stage_ladder_receipt", lambda text, tiers: staged.append(tiers) or True)
    assert mr.main(["for-role", "architect", "--from", "anthropic"]) == 0
    assert staged == []
    assert "planted cut failure" in capsys.readouterr().err


def _supplementary_ladder(mr, tmp_path):
    ladder = tmp_path / "ladder.md"
    ladder.write_text("# L\n\n## Role definitions\n\nx\n\n## Role guidance\n\n"
                      "| model | strengths | evidence |\n|---|---|---|\n"
                      "| supfam | a | pub |\n| nonefam | b | pub |\n\n## Axis definitions\n\nx\n",
                      encoding="utf-8")
    data = {"transports": {"t": {}}, "models": [
        {"transport": "t", "id": "sup-1", "alias": "sup", "family": "supfam", "roles": ["fanout"],
         "supplementary": ["architect"]},
        {"transport": "t", "id": "none-1", "alias": "none", "family": "nonefam", "roles": ["fanout"]},
    ]}
    return ladder, data


def test_slice_keeps_a_row_holding_the_tier_only_as_supplementary(mr, tmp_path):
    ladder, data = _supplementary_ladder(mr, tmp_path)
    text = mr.ladder_slice(["architect"], path=ladder, data=data)
    assert _guidance_rows(text) == ["supfam"]


def test_slice_still_drops_a_row_holding_neither(mr, tmp_path):
    ladder, data = _supplementary_ladder(mr, tmp_path)
    assert "nonefam" not in _guidance_rows(mr.ladder_slice(["architect"], path=ladder, data=data))
    assert "nonefam" in _guidance_rows(mr.ladder_slice(["fanout"], path=ladder, data=data))


def test_slice_keeps_only_the_rows_the_table_lists(mr):
    """A row whose every plan was dropped never reaches the reader, in the table or in the ladder cut."""
    full = _guidance_rows(_slice(mr, "architect"))
    assert len(full) > 1
    kept = _guidance_rows(mr.ladder_slice(["architect"], only={full[0]}))
    assert kept == [full[0]]


def _doctrine_lines(text):
    """The doctrine a print repeats on every call: the paragraphs and selection bullets."""
    return [l for l in text.splitlines()
            if l.startswith(("Five tiers", "A tier a row lists", "`effort` gives", "- **", "  1. ", "  2. "))]


def test_a_context_holding_the_doctrine_gets_the_cut_without_it(mr):
    full = _slice(mr, "fanout")
    lean = mr.ladder_slice(["fanout"], doctrine=False)
    assert _doctrine_lines(full) and not _doctrine_lines(lean)
    assert _guidance_rows(lean) == _guidance_rows(full)
    lines = lean.splitlines()
    assert any(l.startswith("| `fanout` |") for l in lines)
    for table_head in ("| tier | work shape |", "| model |"):
        head = next(i for i, l in enumerate(lines) if l.startswith(table_head))
        assert lines[head + 1].startswith("|---"), lines[head + 1]
    assert any(l.startswith("`validation` is not a tier") for l in lines)
    assert "\n\n\n" not in lean and "model_ladder_evidence.md" in lines[-1] and "earlier in this context" in lines[-1]
    assert len(lean) < len(full) * 0.6


def _print(mr, monkeypatch, tmp_path, session, *tiers):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    from _capacity_fixtures import write_capacity_cache
    cache = write_capacity_cache(tmp_path / "capacity.json", mr.load())
    monkeypatch.setenv("PROVIDER_CAPACITY_CACHE", str(cache))
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    if session:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    else:
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert mr.main(["for-role", *tiers, "--from", "anthropic"]) == 0
    return out.getvalue()


def test_the_doctrine_prints_once_per_context_and_the_gate_still_credits_every_tier(mr, tmp_path, monkeypatch):
    """Executor first, then fanout, then a compaction, then fanout again. Each delivery credits its tiers, the
    second print omits the doctrine, and the compaction brings it back."""
    monkeypatch.syspath_prepend(str(HOOKS))
    import _hook_state
    import model_ladder_gate
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    sid = "doctrine-once"
    cmd = "python3 .claude/tools/model_registry.py for-role %s --from anthropic"

    def deliver(*tiers):
        text = _print(mr, monkeypatch, tmp_path, sid, *tiers)
        payload = {"tool_name": "Bash", "session_id": sid, "tool_input": {"command": cmd % tiers[0]},
                   "tool_response": {"stdout": text.rstrip("\n"), "exitCode": 0}}
        assert model_ladder_gate.mark_loaded(payload) is True
        return text

    first = deliver("executor")
    second = deliver("fanout")
    assert _doctrine_lines(first) and not _doctrine_lines(second)
    assert "for-role: tiers fanout" in second and any(l.startswith("| `fanout` |") for l in second.splitlines())
    assert sorted({t for e in _hook_state.ladder_loads(
        _hook_state.read_json_salvage(_hook_state.state_path(sid))).values() for t in e["tiers"]}) == ["executor", "fanout"]
    credit = model_ladder_gate.ladder_credit(sid)
    assert credit.covers("executor") and credit.covers("fanout")
    _hook_state.clear_compaction_keys(sid)
    assert _hook_state.ladder_loads(_hook_state.read_json_salvage(_hook_state.state_path(sid))) == {}
    assert _doctrine_lines(_print(mr, monkeypatch, tmp_path, sid, "fanout"))


def test_a_run_in_another_checkout_credits_that_checkouts_ladder_and_a_piped_one_earns_nothing(mr, tmp_path, monkeypatch):
    """The session's project P and the checkout B the run reads hold differing ladders: a delivered run credits B's
    text, never P's, and `_doctrine_in_context` reads the credit of the ladder the run cuts from."""
    monkeypatch.syspath_prepend(str(HOOKS))
    import model_ladder_gate
    roots = {}
    for name in ("P", "B"):
        root = tmp_path / name
        (root / ".claude" / "reference").mkdir(parents=True)
        (root / mr.LADDER_RELPATH).write_text(
            mr.ladder_path().read_text(encoding="utf-8") + "\n<!-- %s -->\n" % name, encoding="utf-8")
        (root / mr.REGISTRY_RELPATH).write_text(mr.find_registry().read_text(encoding="utf-8"), encoding="utf-8")
        roots[name] = root
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(roots["P"]))
    monkeypatch.setenv(mr.ENV_OVERRIDE, str(roots["B"] / mr.REGISTRY_RELPATH))
    cmd = "python3 .claude/tools/model_registry.py for-role executor --from anthropic"
    piped = _print(mr, monkeypatch, tmp_path, "otherpip", "executor")
    assert model_ladder_gate.mark_loaded({
        "tool_name": "Bash", "session_id": "otherpip", "tool_input": {"command": cmd + " | head -3"},
        "tool_response": {"stdout": "".join(piped.splitlines(True)[:3]), "exitCode": 0}}) is False
    assert model_ladder_gate.ladder_credit("otherpip", root=roots["B"]).status == model_ladder_gate.NONE
    text = _print(mr, monkeypatch, tmp_path, "otherrun", "executor")
    assert model_ladder_gate.mark_loaded({
        "tool_name": "Bash", "session_id": "otherrun", "tool_input": {"command": cmd},
        "tool_response": {"stdout": text.rstrip("\n"), "exitCode": 0}}) is True
    assert model_ladder_gate.ladder_credit("otherrun", root=roots["B"]).covers("executor")
    assert model_ladder_gate.ladder_credit("otherrun", root=roots["P"]).status == model_ladder_gate.STALE
    assert not _doctrine_lines(_print(mr, monkeypatch, tmp_path, "otherrun", "fanout"))


def test_an_undelivered_print_leaves_the_next_one_whole(mr, tmp_path, monkeypatch):
    """The cut keys on credited delivery: a print that was piped earned no credit, so the doctrine is not in context."""
    monkeypatch.syspath_prepend(str(HOOKS))
    import model_ladder_gate
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    text = _print(mr, monkeypatch, tmp_path, "doctrine-piped", "executor")
    payload = {"tool_name": "Bash", "session_id": "doctrine-piped",
               "tool_input": {"command": "python3 .claude/tools/model_registry.py for-role executor | head -3"},
               "tool_response": {"stdout": "".join(text.splitlines(True)[:3]), "exitCode": 0}}
    assert model_ladder_gate.mark_loaded(payload) is False
    assert _doctrine_lines(_print(mr, monkeypatch, tmp_path, "doctrine-piped", "fanout"))


def test_a_run_with_no_session_prints_the_whole_doctrine(mr, tmp_path, monkeypatch):
    assert _doctrine_lines(_print(mr, monkeypatch, tmp_path, None, "executor"))


def test_the_doctrine_question_reads_the_session_the_caller_names(mr, tmp_path, monkeypatch):
    """The gate embeds a slice for the payload's session from a process whose own `CLAUDE_CODE_SESSION_ID`
    can name another session (a child, a sidecar, a wrapper), so the credit the question reads is the one
    belonging to the session the caller names."""
    monkeypatch.syspath_prepend(str(HOOKS))
    import _hook_state
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    ladder = mr.ladder_path()
    assert _hook_state.mark_ladder_slice("named001", ["executor"],
                                         digest=_hook_state.ladder_text_digest(ladder))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "ambient1")
    assert mr._doctrine_in_context(ladder, session_id="named001") is True
    assert mr._doctrine_in_context(ladder, session_id="ambient1") is False


def test_for_role_text_cuts_for_the_session_it_is_given(mr, tmp_path, monkeypatch):
    """A context that holds the doctrine gets the cut without it, keyed to the session the caller names,
    never to the process environment."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    from _capacity_fixtures import write_capacity_cache
    _fixed_launchers(monkeypatch)
    cache = write_capacity_cache(tmp_path / "capacity.json", mr.load())
    monkeypatch.setenv("PROVIDER_CAPACITY_CACHE", str(cache))
    monkeypatch.setenv("HARNESS_HOOK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.syspath_prepend(str(HOOKS))
    import _hook_state
    assert _hook_state.mark_ladder_slice("held0001", ["executor"],
                                         digest=_hook_state.ladder_text_digest(mr.ladder_path()))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "ambient1")
    held, err = mr.for_role_text(["executor"], seat="anthropic", session_id="held0001")
    other, _ = mr.for_role_text(["executor"], seat="anthropic", session_id="ambient1")
    assert err is None
    assert not _doctrine_lines(held) and _doctrine_lines(other)


# --- for-shape: one work shape across every tier ------------------------------------------------

def _shape_ladder(tmp_path, rows):
    head = "## Role guidance\n\n| model | cost | speed | effort | ± |\n|---|---|---|---|---|\n"
    path = tmp_path / "shape_ladder.md"
    path.write_text(head + "".join("| %s |\n" % " | ".join(r) for r in rows), encoding="utf-8")
    return path


def _window_read(name, _data=None):
    return {"status": "available", "quota": {"routingWindow": "seven_day", "windows": [
        {"name": "seven_day", "usedPercent": 40.0, "windowDurationMins": 10080, "resetsAt": 1000000 + 86400}]}}


def _shape_text(mr, shape, path=None, read=_window_read):
    return mr.for_shape_text(shape, seat="anthropic", path=path, read=read, now=1000000)


def _listed(text):
    return [line.split(" | ")[0] for line in text.splitlines() if " | cost " in line]


def test_for_shape_lists_exactly_the_rows_whose_effort_cell_names_it_in_ladder_order(mr, tmp_path):
    path = _shape_ladder(tmp_path, [
        ("haiku", "10", "6", "`low` extraction · `high` Debugging a fault", "+ cheap"),
        ("sonnet", "7", "7", "`medium` preview work", "- weak at debugging"),
        ("opus", "5", "5", "`medium` running a session · `medium`–`xhigh` debugging", "+ strongest; - slow"),
    ])
    text = _shape_text(mr, "debugging", path)
    assert _listed(text) == ["haiku", "opus"]            # ladder order, never ranked; a `±` mention lists nothing
    assert "effort: `medium`–`xhigh` debugging" in text and "running a session" not in text
    assert "±: + strongest; - slow" in text and "opus | cost 5 | speed 5" in text
    assert "not named" in text.lower() and "sonnet" in text.lower().split("not named", 1)[1]
    assert _listed(_shape_text(mr, "view", path)) == []   # a whole word: `preview` does not name `view`


def test_for_shape_matches_hyphen_and_case_insensitively_on_the_live_ladder(mr):
    rows = mr.parse_ladder_rows(mr.ladder_path().read_text(encoding="utf-8").splitlines(), ("model", "effort"))
    expected = [r["model"] for r in rows if "tight-spec execution" in r["effort"]]
    assert expected and len(expected) < len(rows)
    assert _listed(_shape_text(mr, "Tight spec execution")) == expected


def test_for_shape_states_live_room_and_keeps_a_row_whose_plan_is_exhausted(mr, tmp_path):
    path = _shape_ladder(tmp_path, [("opus", "5", "5", "`high` debugging", "+ x")])
    roomy = _shape_text(mr, "debugging", path)
    assert "models: " in roomy and "(anthropic" in roomy and "  plan anthropic" in roomy
    spent = _shape_text(mr, "debugging", path, read=lambda name, _data=None: {
        "status": "exhausted", "quota": {"windows": []}})
    assert _listed(spent) == ["opus"] and "exhausted" in spent


def test_for_shape_cli_prints_and_refuses_an_empty_shape(mr, capsys, monkeypatch):
    assert mr.main(["for-shape"]) == 2
    assert "model_registry.py for-shape" in capsys.readouterr().err
    monkeypatch.setattr(mr, "for_shape_text", lambda shape, seat=None, **_k: "shape=%s seat=%s\n" % (shape, seat))
    assert mr.main(["for-shape", "plan", "review", "--from", "anthropic"]) == 0
    assert capsys.readouterr().out == "shape=plan review seat=anthropic\n"


def test_for_shape_refuses_a_drifted_table(mr, tmp_path):
    path = tmp_path / "drift.md"
    path.write_text("## Role guidance\n\n| model | strengths |\n|---|---|\n| opus | x |\n", encoding="utf-8")
    with pytest.raises(mr.RegistryError):
        _shape_text(mr, "debugging", path)
