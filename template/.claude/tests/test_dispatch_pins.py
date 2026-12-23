"""Proof cases for hooks/_dispatch_pins.py — the Workflow/Agent pin parser shared by the provider guard
and the dispatch table: each engine's omitted pins stay omitted, kind/railTier
passthrough, and a script read with its JS comments blanked."""
import os
import sys
import tempfile

HOOKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
sys.path.insert(0, HOOKS)


def pins():
    import _dispatch_pins
    return _dispatch_pins


def wf(script_path, args):
    return {"tool_name": "Workflow", "tool_input": {"scriptPath": script_path, "args": args}}


def by_label(jobs):
    return {j["label"]: j for j in jobs}


# A planted roster: host transport `host`, one row per tier, `h-fan` the fanout row.
SYN = {"transports": {"host": {"costModel": "plan-quota"}},
       "models": [{"transport": "host", "id": "host-arch-1", "alias": "h-arch",
                   "roles": ["orchestrator", "architect", "executor"]},
                  {"transport": "host", "id": "host-fan-1", "alias": "h-fan",
                   "roles": ["fanout", "scout"]}]}
TIERS = {"orchestrator": ["h-arch"], "architect": ["h-arch"], "executor": ["h-arch"],
         "fanout": ["h-fan"], "scout": ["h-fan"]}


def planted(fn):
    """Run `fn` with the registry, ladder and session transport planted as SYN/TIERS on `host`."""
    import _session_transport as st
    import model_registry as mr
    saved = (st.resolve, st.HOST_TRANSPORT, st._registry, mr.load, mr.role_tiers)
    try:
        st.resolve = lambda **_k: ("host", "test")
        st.HOST_TRANSPORT = "host"
        st._registry = lambda: SYN
        mr.load = lambda *_a, **_k: SYN
        mr.role_tiers = lambda *_a, **_k: TIERS
        return fn()
    finally:
        st.resolve, st.HOST_TRANSPORT, st._registry, mr.load, mr.role_tiers = saved


def test_no_engine_default_exists():
    assert not any(hasattr(pins(), name) for name in ("default_pin", "tier_pins", "ENGINE_DEFAULT_EFFORT",
                                                      "OMITTED_PIN_TIER")), "an engine default pin is back"


def test_lens_omitted_effort_stays_omitted():
    jobs = by_label(pins().dispatch_jobs(wf(".claude/workflows/any_lens_engine.js",
                                            {"lenses": [{"key": "l1", "model": "h-fan"}]})))
    assert jobs["l1"]["effort"] is None, jobs


def test_dispatch_job_has_no_effort_default():
    jobs = by_label(pins().dispatch_jobs(wf(".claude/workflows/dispatch.js",
                                            {"jobs": [{"label": "d1", "model": "h-arch"}]})))
    assert jobs["d1"]["effort"] is None and jobs["d1"]["model"] == "h-arch", jobs


def test_the_retired_agents_site_declares_no_job():
    assert pins().dispatch_jobs(wf("x/other.js", {"agents": [{"key": "a1"}]})) == []


def test_kind_and_rail_tier_pass_through():
    jobs = by_label(pins().dispatch_jobs(wf(".claude/workflows/dispatch.js", {"jobs": [
        {"label": "s1", "model": "h-arch", "effort": "low", "kind": "author", "railTier": "condensed"},
        {"label": "s2", "model": "h-arch", "effort": "low"}]})))
    assert (jobs["s1"]["kind"], jobs["s1"]["railTier"]) == ("author", "condensed"), jobs
    assert (jobs["s2"]["kind"], jobs["s2"]["railTier"]) == (None, None), jobs


def test_string_args_are_parsed():
    jobs = pins().dispatch_jobs(wf(".claude/workflows/dispatch.js", '{"jobs": [{"label": "j", "model": "h-scout"}]}'))
    assert [j["label"] for j in jobs] == ["j"], jobs


def test_script_blobs_strip_comments_from_inline_and_file():
    fd, path = tempfile.mkstemp(suffix=".js")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("// model: 'h-scout'\nconst u = 'https://x.y'\nagent(p, {model: 'h-arch'})\n")
    blobs, incomplete = pins().script_blobs({"tool_name": "Workflow", "tool_input": {
        "script": "/* model: 'h-fan' */ agent(p, {model: 'h-orch'})", "scriptPath": path}})
    texts = dict(blobs)
    assert incomplete == [], incomplete
    assert "h-fan" not in texts["inline-script"] and "h-orch" in texts["inline-script"], texts
    file_text = texts[os.path.basename(path)]
    assert "h-scout" not in file_text and "https://x.y" in file_text and "h-arch" in file_text, file_text


def test_host_pins_a_versioned_alias_by_id():
    """The host runtime resolves only a family-name alias; a versioned alias reaches it by id."""
    def check():
        pin = pins().native_pin
        assert pin({"id": "claude-x-5-5", "alias": "x55", "family": "x"}, "host") == "claude-x-5-5"
        assert pin({"id": "claude-x-5", "alias": "x", "family": "x"}, "host") == "x"
        assert pin({"id": "host-fan-1", "alias": "h-fan"}, "host") == "h-fan"
        assert pin({"id": "p-1", "alias": "p", "family": "q"}, "proxy") == "p-1"

    planted(check)


def test_host_legal_pins_drop_a_versioned_alias():
    """A versioned alias is not a native pin on the host: the runtime would receive it unresolved."""
    import _session_transport as st
    rows = [{"transport": "host", "id": "claude-x-5-5", "alias": "x55", "family": "x", "roles": ["fanout"]},
            {"transport": "host", "id": "claude-x-5", "alias": "x", "family": "x", "roles": []},
            {"transport": "host", "id": "host-fan-1", "alias": "h-fan", "roles": ["scout"]}]
    data = {"transports": {"host": {"costModel": "plan-quota"}}, "models": rows}
    saved = st._dispatchable_rows
    try:
        st._dispatchable_rows = lambda transport, d, seat: [m for m in d["models"] if m["transport"] == transport]
        legal = planted(lambda: pins().native_legal_pins("host", data))
    finally:
        st._dispatchable_rows = saved
    assert legal == {"claude-x-5-5", "claude-x-5", "x", "host-fan-1", "h-fan"}, legal


def _scratch_file(name, body, root=None):
    import json
    root = root or tempfile.mkdtemp(prefix="pins_jf_")
    d = os.path.join(root, ".claude", "scratch", "t")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body if isinstance(body, str) else json.dumps(body))
    return root, path


def _with_root(root, fn):
    saved = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = root
    try:
        return fn()
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = saved


JOB = {"label": "a", "promptPath": "a.md", "model": "m", "effort": "low", "agentType": "Explore"}


def test_jobs_file_expands():
    root, path = _scratch_file("native.args.json", {"jobs": [JOB], "spillDir": ".claude/scratch/t"})
    ti = {"scriptPath": ".claude/workflows/dispatch.js", "args": {"jobsFile": path}}
    assert _with_root(root, lambda: pins().jobs_file_refusal(ti)) is None
    got = _with_root(root, lambda: pins()._args(ti))
    assert got.get("jobs") == [JOB] and "jobsFile" not in got, got
    rel = {"args": {"jobsFile": ".claude/scratch/t/native.args.json"}}
    assert _with_root(root, lambda: pins()._args(rel)).get("jobs") == [JOB]
    as_str = {"args": __import__("json").dumps({"jobsFile": path})}
    assert _with_root(root, lambda: pins()._args(as_str)).get("jobs") == [JOB]
    assert pins()._args({"args": {"jobs": [JOB]}}) == {"jobs": [JOB]}


def test_jobs_file_beside_an_inline_injected_path_expands_and_the_file_it_names_wins():
    """An agent re-issuing args copied from an expanded call sends `__jobsFile` beside `jobsFile`; it neither raises nor
    keeps the stale path."""
    root, path = _scratch_file("native.args.json", {"jobs": [JOB], "spillDir": ".claude/scratch/t"})
    for key in ("__jobsFile",):
        ti = {"args": {"jobsFile": path, key: "stale/path.json"}}
        assert _with_root(root, lambda: pins().jobs_file_refusal(ti)) is None, key
        got = _with_root(root, lambda: pins().expanded_args(ti))
        assert got["jobs"] == [JOB] and got["__jobsFile"] == path, (key, got)
        assert "jobsFile" not in got
    assert _with_root(root, lambda: pins().expanded_args({"args": {"jobsFile": path}}))["__jobsFile"] == path


def test_jobs_file_refusals():
    root, good = _scratch_file("g.json", {"jobs": [JOB]})
    outside = os.path.join(tempfile.mkdtemp(prefix="pins_out_"), "o.json")
    with open(outside, "w", encoding="utf-8") as fh:
        fh.write('{"jobs": []}')
    _r, bad_key = _scratch_file("k.json", {"jobs": [JOB], "__transport": {"ids": ["x"]}}, root=root)
    _r, junk = _scratch_file("j.json", "{not json", root=root)
    _r, arr = _scratch_file("a.json", "[1]", root=root)
    cases = [
        ("jobs beside jobsFile", {"jobsFile": good, "jobs": [JOB]}, "beside"),
        ("outside scratch", {"jobsFile": outside}, ".claude/scratch/"),
        ("dotdot escape", {"jobsFile": ".claude/scratch/../plans/x.json"}, ".claude/scratch/"),
        ("missing file", {"jobsFile": ".claude/scratch/t/none.json"}, "read"),
        ("not json", {"jobsFile": junk}, "read as JSON"),
        ("array file", {"jobsFile": arr}, "JSON object"),
        ("__ key", {"jobsFile": bad_key}, "__transport"),
        ("non-string path", {"jobsFile": 5}, "jobsFile"),
    ]
    for name, args, needle in cases:
        reason = _with_root(root, lambda: pins().jobs_file_refusal({"args": args}))
        assert isinstance(reason, str) and needle in reason, (name, reason)
    assert pins().jobs_file_refusal({"args": {"jobs": [JOB]}}) is None


def test_a_relative_jobs_file_and_script_read_resolve_in_the_calls_checkout():
    """A session started in P and run from B: the call's relative `jobsFile` and `scriptPath` are B's, so the
    jobs read and the script text are the ones the run in B will use."""
    with tempfile.TemporaryDirectory() as tmp:
        p, b = os.path.join(tmp, "P"), os.path.join(tmp, "B")
        for root, label, body in ((p, "from-P", 'const label = "P";\n'), (b, "from-B", 'const label = "B";\n')):
            for sub in ("scratch", "workflows"):
                os.makedirs(os.path.join(root, ".claude", sub))
            with open(os.path.join(root, ".claude", "scratch", "jobs.json"), "w", encoding="utf-8") as fh:
                __import__("json").dump({"jobs": [{"label": label, "model": "h-arch"}]}, fh)
            with open(os.path.join(root, ".claude", "workflows", "wf.js"), "w", encoding="utf-8") as fh:
                fh.write(body)
        payload = {"tool_name": "Workflow", "cwd": b,
                   "tool_input": {"scriptPath": ".claude/workflows/wf.js",
                                  "args": {"jobsFile": ".claude/scratch/jobs.json"}}}
        saved = os.environ.get("CLAUDE_PROJECT_DIR")
        os.environ["CLAUDE_PROJECT_DIR"] = p
        try:
            jobs = pins().dispatch_jobs(payload)
            blobs, _incomplete = pins().script_blobs(payload)
        finally:
            if saved is None:
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
            else:
                os.environ["CLAUDE_PROJECT_DIR"] = saved
        assert [job["label"] for job in jobs] == ["from-B"], jobs
        assert blobs and 'const label = "B";' in blobs[0][1], blobs


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:  # noqa: BLE001 - proof runner reports every case
                fails += 1
                print("FAIL", name, "-", type(exc).__name__, str(exc)[:300])
    sys.exit(1 if fails else 0)
