#!/usr/bin/env python3
"""The run record: one JSON object per launch, written beside the job and appended to the spend ledger.

    write(run, raw)    `run` is a mapping of the facts named below, `raw` the child's whole output.
                       Writes run["rec"] atomically, then appends the same object to the ledger.

run: rec, model, rc, transport, costmodel, effort, label, launch_id, parent_session, work_key, hb and hs (the workdir's
exact tag and HEAD), dsha (a stamped doctrine revision), disclosure, schema, progress, price_at, ctxwin, ctxsource,
ctxoverride, usage_limit ("1") and reset, perm, maxout, stall, workpri, pinbasis, resumed, prof (the tool profile's
JSON), prompt (the brief's path), brief_chars, toolframe (a sealed caller's, kept as `toolFrame`), append_chars, proxyver, attest, attest_effort, ledger ("__default__" takes
ledger_default, "" writes no row). An absent fact is recorded as null or left out, never as 0.

Caller: tools/job_runner.py.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

_CLAUDE = Path(__file__).resolve().parents[1]
for _part in ("scripts/lib", "hooks", "tools"):
    if str(_CLAUDE / _part) not in sys.path:
        sys.path.insert(0, str(_CLAUDE / _part))
import cli_envelope  # noqa: E402
import model_registry as _reg  # noqa: E402
import plugin_registry as _plugin_registry  # noqa: E402
import spend_ledger  # noqa: E402
from _hook_state import replace_path  # noqa: E402


def _turn1_context(sid, transport):
    try:
        path = _reg.session_transcript(sid, transport)
        if path:
            with open(path, encoding='utf-8') as fh:
                for line in fh:
                    row = json.loads(line)
                    if row.get('type') == 'assistant':
                        u = (row.get('message') or {}).get('usage') or {}
                        return sum(u.get(k) or 0 for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
    except Exception:
        return None
    return None


def _chars(path):
    # None = this launcher never produced the file; a file it produced and left empty is a real 0.
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8', errors='replace') as fh:
        return len(fh.read())


def _hook_chars(events):
    """SessionStart hook stdout, in characters, from the stream's hook_response events; None when it carries none."""
    seen, total = False, 0
    for o in events:
        if isinstance(o, dict) and o.get("subtype") == "hook_response" and o.get("hook_event") == "SessionStart":
            seen, total = True, total + len(o.get("stdout") or "")
    return total if seen else None


def _tool_versions(plan):
    """The search plugin build the child's login ran, so a reader tells runs on different builds apart; null when
    that login lacks it."""
    try:
        login = os.path.dirname(_reg.transport_projects_root(plan))
        version = _plugin_registry.build_identity(_plugin_registry.user_row(login, "semantic-search@dreb"))
    except Exception:
        version = None
    return {"semanticSearch": version}


def _context_window(run):
    model = run["model"]
    enforced_source = run.get("ctxsource")
    if enforced_source:
        return int(run.get("ctxwin") or 0) or None, enforced_source
    # Other launchers retain their existing window contract.
    if model.lower().endswith("[1m]"):
        return 1000000, "model-suffix"
    declared = int(run.get("ctxwin") or 0) or None
    if declared:
        return declared, "launcher-declared"
    try:
        listed = (_reg.resolve(model).get("limits") or {}).get("contextTokens")
    except Exception:
        listed = None
    return (int(listed), "registry") if listed else (None, "unknown")


def write(run, raw):
    _evts = cli_envelope.events(raw)
    data = cli_envelope.result_event(_evts) or {}
    if not data.get("session_id"):
        # A run that ended before its result event (killed, stalled, crashed) still names its session in every
        # other event; the record keeps it so the run can be resumed.
        _sid = cli_envelope.session_id(_evts)
        if _sid:
            data = dict(data, session_id=_sid)
    usage = data.get("usage") or {}
    mu = {k: v for k, v in (data.get("modelUsage") or {}).items() if isinstance(v, dict)}
    served = sorted({v.get("canonicalModel") for v in mu.values() if v.get("canonicalModel")})
    # Token totals from modelUsage sums, NOT the top-level usage block — the latter covers the
    # main loop only and undercounts any session with nested loops (measured 2026-08-03: a
    # spawned-subagent session's usage block omitted the subagent's ~1M tokens).
    if mu:
        fresh = sum(v.get("inputTokens") or 0 for v in mu.values())
        cache_read = sum(v.get("cacheReadInputTokens") or 0 for v in mu.values())
        out_tok = sum(v.get("outputTokens") or 0 for v in mu.values())
        cache_write = sum(v.get("cacheCreationInputTokens") or 0 for v in mu.values())
    else:
        fresh = usage.get("input_tokens") or 0
        cache_read = usage.get("cache_read_input_tokens") or 0
        out_tok = usage.get("output_tokens") or 0
        cache_write = usage.get("cache_creation_input_tokens") or 0
    cache_write, cache_write_1h = _reg.cache_write_split(cache_write, usage.get("cache_creation"))
    rate_limit_info = None
    for event in _evts:
        if (isinstance(event, dict) and event.get("type") == "rate_limit_event"
                and isinstance(event.get("rate_limit_info"), dict)):
            rate_limit_info = event["rate_limit_info"]
    # costUSD is COMPUTED from raw token counts at the per-model LIST rates in
    # .claude/reference/external_models.json (the ONE price home - never re-author a rate here,
    # in code or in a comment). NEVER read total_cost_usd: Claude Code prices non-Anthropic tokens
    # on its Anthropic table, so that field is inflated by the rate ratio - ~39x on flash.
    #
    # Keyed on servedModel, falling back to requestedModel when modelUsage is absent.
    # TRANSPORT_V is the paying plan; a plan owns no rows, so the served row is looked up on its route.
    _route = _reg.route_of(run["transport"]) if run.get("transport") else None
    _served_row = _reg.row_by_id(served[0], transport=_route) if len(served) == 1 else None
    _cost_model = (_served_row or {}).get("id") or run["model"]
    cost_tier_basis = 'untiered'
    _unmeasured = _reg.usage_unmeasured(dict(transport=run.get("transport"), servedModel=(served or [None])[0],
                                             requestedModel=run["model"], proxyVersion=run.get("proxyver") or None))
    if _unmeasured:
        print(f'[sidecar] {_unmeasured}', file=sys.stderr)
    try:
        if _unmeasured:
            raise ValueError(_unmeasured)
        cost = _reg.price_run(_cost_model, fresh, cache_read, out_tok,
                              at=run.get("price_at") or None,
                              cache_write=cache_write, cache_write_1h=cache_write_1h)
        cost_basis = _cost_model
        if run.get("costmodel") == "plan-quota":
            # A plan-quota run spends no dollars, but its list-price cost is the figure two models'
            # runs compare on. The basis marks it: consumers that total SPEND branch on costModel and
            # skip it, and a null would leave a run that has a price unpriced.
            cost_basis = _reg.LIST_PRICE_BASIS
    except Exception as exc:
        # Never lose the record over pricing: keep the tokens, flag the gap.
        cost = None
        cost_basis = ("plan-quota (no list price: %s)" if run.get("costmodel") == "plan-quota"
                      else "UNPRICED (%s)") % exc
    # The billing window the run STARTED in (sc_gate_price_window captured that instant; a run that
    # crosses a boundary is priced at its start), and the registry version of the requested model, so
    # board rows can separate versions served behind one versionless vendor name.
    try:
        _price_win = _reg.price_window(_reg.resolve(run["model"])["transport"],
                                       at=run.get("price_at") or None)
    except Exception:
        _price_win = {}
    try:
        _model_version = _reg.resolve(run["model"]).get("version")
    except Exception:
        _model_version = None
    turn1 = _turn1_context(data.get('session_id'), run.get("transport") or None)
    ctxwin, ctxwin_source = _context_window(run)
    if turn1:
        pct = f' ({100.0 * turn1 / ctxwin:.0f}% of {ctxwin})' if ctxwin else ' (window unknown)'
        print(f'[sidecar] turn-1 context {turn1} tokens{pct}', file=sys.stderr)
    record = {
        "launchId": run.get("launch_id") or None,
        "parentSessionId": run.get("parent_session") or None,
        "workKey": run.get("work_key") or None,
        "sessionId": data.get("session_id"),
        "label": run.get("label") or None,
        "transport": run.get("transport") or None,
        "costModel": run.get("costmodel") or None,
        "servedModel": served[0] if len(served) == 1 else (served or None),
        "requestedModel": run["model"],
        "effort": run["effort"] or None,
        # Why this pin was chosen and whether the slice's test intent is clearly defined, as the caller
        # wrote it (`-Y <pick>,<spec>`). Absent means the launch recorded none -- a real answer the
        # readouts count (`pins.spec-unrecorded.all`), never a value to guess at.
        "pinBasis": run.get("pinbasis") or None,
        "disclosureTier": run.get("disclosure") or None,
        "harnessBase": run["hb"],
        "harnessSession": run["hs"],
        # The .claude/ actually loaded, distinct from harnessBase/harnessSession (which are the
        # CODE tag) -- absent means the root's .claude/ is that tag's own frozen native copy.
        "doctrineSha": run.get("dsha") or None,
        "proxyVersion": run.get("proxyver") or None,
        "usageUnmeasured": _unmeasured,
        "inputTokens": None if _unmeasured else fresh,
        "cacheReadTokens": None if _unmeasured else cache_read,
        "cacheWriteTokens": None if _unmeasured else cache_write + cache_write_1h,
        "cacheWrite1hTokens": None if _unmeasured else cache_write_1h,
        "outputTokens": None if _unmeasured else out_tok,
        "costUSD": round(cost, 6) if cost is not None else None,
        "costBasis": cost_basis,
        "costTierBasis": cost_tier_basis,
        "priceWindow": _price_win.get("window"),
        "priceMultiplier": _price_win.get("multiplier"),
        "modelVersion": _model_version,
        "numTurns": data.get("num_turns"),
        # Wall clock, then the share of it spent waiting on the MODEL. The gap is local tooling --
        # MCP servers, searches, builds -- and it dominates: measured 63-89% across arms, so
        # durationMs alone rates a fast model as slow whenever it routes work to a slow local tool.
        # Any speed comparison between arms uses apiDurationMs; durationMs answers "how long until
        # I get my answer", which is a different question.
        "durationMs": data.get("duration_ms"),
        "apiDurationMs": data.get("duration_api_ms"),
        "ttftMs": data.get("ttft_ms"),
        "stopReason": data.get("stop_reason") or data.get("subtype"),
        "apiErrorStatus": data.get("api_error_status"),
        "permissionDenials": data.get("permission_denials") or [],
        "exitCode": int(run["rc"]),
        # Turn-1 context = system prompt + hooks + brief, read from the child's own transcript (its
        # first assistant usage). Measured per run so the -D cost is never a stale constant.
        "turn1ContextTokens": turn1,
        **{key: value for key, value in (("briefChars", run.get("brief_chars")), ("appendChars", run.get("append_chars")),
                                         ("hookChars", _hook_chars(_evts))) if value is not None},
        "contextWindow": ctxwin,
        **({"contextOverride": int(run["ctxoverride"])} if run.get("ctxoverride") else {}),
        "contextWindowSource": ctxwin_source,
        "turn1ContextPct": (round(100.0 * turn1 / ctxwin, 1) if (turn1 and ctxwin) else None),
        # The child's configuration, on every transport, so a board row can state it (F148): the permission
        # mode, the output cap passed to the child (null = the client's own default, nothing passed), the
        # stall watchdog limit (-Z), and the session a -r run resumed (F144).
        "permissionMode": run.get("perm") or None,
        "maxOutputTokens": int(run["maxout"]) if (run.get("maxout") or "").isdigit() else None,
        "stallSec": int(run["stall"]) if (run.get("stall") or "").isdigit() else None,
        # Which processes ran below normal: "tools" (the model loop kept its priority, so apiDurationMs carries no
        # machine load), "tree" (the whole child, API time included), null (nothing lowered).
        "workPriority": run.get("workpri") or None,
        "resumedFrom": run.get("resumed") or None,
        **({"toolFrame": run["toolframe"]} if run.get("toolframe") else {}),
        "toolVersions": _tool_versions(run.get("transport") or None),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # The tool profile this child was LAUNCHED with, resolved before spend by sc_resolve_tools and
    # carried through -r unchanged (a resumed run keeps its original inventory; a profile change is a
    # new dispatch, not a resume). `enforcement: strict` means the four flags that bound it were all
    # passed -- --tools, --strict-mcp-config and --mcp-config from this profile, with --allowedTools
    # kept only as permission preapproval. A record with no toolProfile predates the resolver: a
    # reader reports it `unknown`, never as the default.
    _prof = run.get("prof") or ""
    if _prof.strip():
        try:
            record["toolProfile"] = json.loads(_prof)
        except Exception:
            record["toolProfile"] = {"error": "unparseable profile", "raw": _prof[:400]}
    if rate_limit_info is not None:
        record["rateLimitInfo"] = rate_limit_info
    if run.get("usage_limit") == "1":
        record["stopReason"] = "provider-usage-limit"
        _reset = run.get("reset") or ""
        record["usageLimitResetsAt"] = int(_reset) if _reset.isdigit() else None
    # Under a translating proxy the child CANNOT report which model served it: Claude Code's
    # system prompt asserts a Claude identity, and a forced upstream model still leaves the
    # child's own pin in modelUsage. When the launcher captured the proxy's server-side truth,
    # it wins over servedModel, and the disagreement is kept rather than smoothed away.
    _attested = run.get("attest") or ""
    if _attested:
        record["attestedModel"] = _attested
        record["attestationAgrees"] = (record["servedModel"] == _attested)
    if run.get("attest_effort"):
        record["attestedEffort"] = run["attest_effort"]
        record["effortAttestationAgrees"] = record.get("effort") == run["attest_effort"]
    # DNF early-warning. MUST come from PER-REQUEST usage. `fresh`/`cache_read` above are session
    # CUMULATIVE sums -- they are the cost basis -- so comparing them to a context window fires on
    # any long run and means nothing. Measured 2026-08-20: a cell whose true peak request was 64,114
    # reported a cumulative 414,662 and warned, against a window it never approached.
    #
    # Only `type: assistant` events carry a per-request usage block; the terminal `result` event
    # carries the session total, which is what made the two look interchangeable. Without a
    # stream (`-P`) there is no per-request data, so no warning is emitted rather than a wrong one.
    peak_req = 0
    compactions = 0
    compaction_ms = 0
    for _line in raw.splitlines():
        try:
            _o = json.loads(_line)
        except Exception:
            continue
        if isinstance(_o, dict) and _o.get("subtype") == "compact_boundary":
            compactions += 1
            compaction_ms += ((_o.get("compact_metadata") or {}).get("duration_ms") or 0)
        if not isinstance(_o, dict) or _o.get("type") != "assistant":
            continue
        _u = (_o.get("message") or {}).get("usage") or {}
        peak_req = max(peak_req, (_u.get("input_tokens") or 0)
                       + (_u.get("cache_read_input_tokens") or 0)
                       + (_u.get("cache_creation_input_tokens") or 0))
    if peak_req:
        record["peakRequestTokens"] = peak_req
        record["compactions"] = compactions
        record["compactionMs"] = compaction_ms  # client wall time inside the summary requests
        if ctxwin and peak_req > 0.8 * ctxwin:  # the recorded window, one source (_context_window)
            record["contextCeilingWarning"] = True
    # schemaValid: with -S, the result text must parse as JSON. (Key-level conformance is the
    # caller's check; this catches the prose-instead-of-JSON failure mode cheaply.)
    if run.get("schema"):
        try:
            json.loads(data.get("result") or "")
            record["schemaValid"] = True
        except Exception:
            record["schemaValid"] = False
    pricing_events = _reg.usage_events(raw)
    _progress = run.get("progress")
    if _progress and os.path.isfile(_progress):
        with open(_progress, encoding='utf-8', errors='replace') as fh:
            pricing_events.extend(_reg.usage_events(fh.read()))
    record = _reg.reprice_record(record, run["rec"], events=pricing_events)
    if record.get('costUSD') is not None:
        record['costUSD'] = round(record['costUSD'], 6)
    record_path = os.path.abspath(run["rec"])
    record_dir = os.path.dirname(record_path) or "."
    fd, temp_path = tempfile.mkstemp(prefix=".sidecar-record-", dir=record_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        replace_path(temp_path, record_path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    ledger = run.get("ledger") or ""
    if ledger == "__default__":
        ledger = run["ledger_default"]
    if ledger:
        try:
            spend_ledger.append(ledger, record)
        except Exception:
            pass  # spend ledger is advisory; never fail the run over it
    return record
