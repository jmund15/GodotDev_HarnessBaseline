#!/usr/bin/env python3
"""Proof for `model_registry.launch_facts` (the launcher's one registry read) and `plan_login_facts`.

The launcher's gates share this one read. The cases plant a registry where the branch matters (an
unavailable row, a plan that does not pay, an avoided rung, an unreadable client-window input) and
call the function in process.

Run: python3 .claude/tests/test_model_registry_launch_fields.py
"""
import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "tools", "model_registry.py")
spec = importlib.util.spec_from_file_location("mrl", MOD)
mr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr)


def registry_file(data, name="external_models.json"):
    path = os.path.join(tempfile.mkdtemp(prefix="mrl_"), name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh)
    return path


@contextlib.contextmanager
def registry(data):
    """`data` as the registry this process reads, put back afterwards."""
    path = registry_file(data)
    old = os.environ.get(mr.ENV_OVERRIDE)
    os.environ[mr.ENV_OVERRIDE] = path
    try:
        yield path
    finally:
        if old is None:
            os.environ.pop(mr.ENV_OVERRIDE, None)
        else:
            os.environ[mr.ENV_OVERRIDE] = old


def cli(argv, data):
    """`mr.main(argv)` against `data`: (exit code, stdout)."""
    with registry(data):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mr.main(argv)
    return code, out.getvalue()


@contextlib.contextmanager
def env(name, value):
    old = os.environ.get(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old


REASON = "planted reason: it's \"quoted\" \\ back"


def main():
    live = mr.load()
    row = next(m for m in live["models"] if m.get("alias") == "luna")
    cases = []

    # One read: the row it resolved, both windows, the cap, and the currency it spends.
    facts = mr.launch_facts("luna")
    cases.append(("the read names the resolved row",
                  facts["SC_MODEL"] == row["id"] and facts["SC_ALIAS"] == "luna"))
    cases.append(("both windows travel, so -M needs no second read",
                  isinstance(facts["SC_WINDOW_DEFAULT"], int) and isinstance(facts["SC_WINDOW_MAX"], int)
                  and facts["SC_WINDOW_MAX"] > facts["SC_WINDOW_DEFAULT"]))
    full = mr.launch_facts("sonnet")
    cases.append(("the output cap and the currency travel",
                  isinstance(full["SC_MAX_OUTPUT_REGISTRY"], int) and full["SC_COST_MODEL"] == "plan-quota"))
    cases.append(("an absent balance floor reads empty", facts["SC_MIN_BALANCE"] == ""))
    cases.append(("an available row reads available",
                  facts["SC_TRANSPORT_STATE"] == "available" and facts["SC_TRANSPORT_REASON"] == ""))
    # The route, the served id and the endpoint ride this one read: a launcher that resolved the row
    # again to learn them made the registry answer the same fact twice.
    cases.append(("the row's route travels, and a row without an upstream id serves its own",
                  facts["SC_ROUTE"] == row["transport"] and facts["SC_UPSTREAM"] == row["id"]))
    aliased = copy.deepcopy(live)
    next(m for m in aliased["models"] if m["id"] == row["id"])["upstreamId"] = "served-id-from-the-row"
    with registry(aliased):
        served = mr.launch_facts(row["alias"])
    cases.append(("a row's upstream id travels as the served id",
                  served["SC_UPSTREAM"] == "served-id-from-the-row"))
    # A machine value's own bytes are the fact: a rewritten path names something nobody installed.
    spaced = copy.deepcopy(live)
    next(m for m in spaced["models"] if m["id"] == row["id"])["upstreamId"] = "served  id"
    with registry(spaced):
        cases.append(("a machine value keeps its own spaces",
                      mr.launch_facts("luna")["SC_UPSTREAM"] == "served  id"))
    proxied = next(m for m in live["models"] if m["transport"] == "opencode")
    cases.append(("the route's base URL travels, and a route without one reads empty",
                  mr.launch_facts(proxied["alias"])["SC_BASE_URL"] == mr.transport_meta("opencode")["baseUrl"]
                  and full["SC_BASE_URL"] == ""))
    # The seat travels in the one facts read, so the band gate spawns no second interpreter for it.
    cases.append(("an explicitly read seat travels as a fact",
                  mr.launch_facts("luna", seat="anthropic-secondary")["SC_SEAT_PLAN"] == "anthropic-secondary"))
    cases.append(("without one, the facts resolve the session's plan in this process",
                  facts["SC_SEAT_PLAN"] == mr._session_plan()))

    # A plan's login facts: where it logs in and where its key is read, resolved before a launch drops
    # CLAUDE_CONFIG_DIR.
    named = mr.plan_login_facts("anthropic", live)
    cases.append(("the default login's plan names ~/.claude and no key",
                  named["SC_PLAN_DEFAULT_LOGIN"] == "1"
                  and os.path.normcase(named["SC_PLAN_CONFIG_DIR"])
                  == os.path.normcase(os.path.join(os.path.expanduser("~"), ".claude"))
                  and named["SC_PLAN_CREDENTIAL_VAR"] == "" and named["SC_PLAN_CREDENTIAL_FILE"] == ""))
    named = mr.plan_login_facts("anthropic-console", live)
    cases.append(("...and a key plan's credential source travels with it",
                  named["SC_PLAN_DEFAULT_LOGIN"] == "0"
                  and named["SC_PLAN_CREDENTIAL_VAR"] == "ANTHROPIC_CONSOLE_KEY_PRIMARY"))

    # A plan that does not pay for the row is the resolve gate's refusal, not a field.
    try:
        mr.launch_facts("luna", plan="deepseek")
        refused = False
    except mr.RegistryError as exc:
        refused = "does not pay" in str(exc)
    cases.append(("a plan that does not pay for the row refuses", refused))

    # An unavailable row states its own reason, with no spawn to ask again.
    unavailable = copy.deepcopy(live)
    next(m for m in unavailable["models"] if m.get("alias") == "luna").update(
        status={"state": "unavailable", "reason": REASON})
    with registry(unavailable):
        facts = mr.launch_facts("luna")
    cases.append(("an unavailable row reads unavailable with its own reason",
                  facts["SC_TRANSPORT_STATE"] == "unavailable" and facts["SC_TRANSPORT_REASON"] == REASON))

    # The effort vocabulary and avoid evidence come from the row, not a second read.
    avoided = mr.launch_facts("sonnet", effort="low")
    free = mr.launch_facts("sonnet", effort="high")
    cases.append(("an avoided rung carries its evidence", bool(avoided["SC_EFFORT_AVOIDED"])))
    cases.append(("a served rung carries no avoid evidence",
                  free["SC_EFFORT_AVOIDED"] == "" and free["SC_EFFORT_ERROR"] == ""))
    cases.append(("the rung the facts were read for travels, so a later -e fails closed",
                  free["SC_FACTS_EFFORT"] == "high"))
    cases.append(("the legal list and the JSON vocabulary agree",
                  free["SC_EFFORT_LEGAL"].split("|") == json.loads(free["SC_EFFORT_VALUES_JSON"])))
    unforwardable = copy.deepcopy(live)
    next(m for m in unforwardable["models"] if m.get("alias") == "sonnet")["effortValues"] = ["ultra"]
    with registry(unforwardable):
        broken = mr.launch_facts("sonnet", effort="high")
    cases.append(("an unreadable vocabulary is a fact for its own gate, not a failed read",
                  "no effort rung its transport can forward" in broken["SC_EFFORT_ERROR"]
                  and broken["SC_EFFORT_VALUES_JSON"] == ""))

    # The Claude client's window contract travels in the same read; a bad -K is a fact for the
    # launcher's own refusal point, not a failed read.
    client = mr.launch_facts("sonnet", client="anthropic")
    cases.append(("the client window and its source travel",
                  client["SC_AC_CLIENT_MODEL"].startswith("claude-")
                  and bool(client["SC_CONTEXT_WINDOW_SOURCE"]) and isinstance(client["SC_CONTEXT_TOKENS"], int)))
    with env("SIDECAR_COMPACT_AT_TOKENS", "not-a-number"):
        bad_override = mr.launch_facts("sonnet", client="anthropic")
    cases.append(("an unreadable compact point is reported to its own gate",
                  "positive integer" in bad_override["SC_AC_ERROR"] and bad_override["SC_CONTEXT_TOKENS"] == ""))
    # 0 is not a positive integer either: it must refuse, not silently drop the registry compact point.
    with env("SIDECAR_COMPACT_AT_TOKENS", "0"):
        zero_override = mr.launch_facts("sonnet", client="anthropic")
    cases.append(("a 0 compact point refuses like any non-positive integer",
                  "positive integer" in zero_override["SC_AC_ERROR"] and zero_override["SC_CONTEXT_TOKENS"] == ""))
    # One parse for the two env caps: `anthropic-window` is the same client window `launch_facts` reports,
    # so a cap of 0 (unset) must read the same on both. The row carries a compact point, where the cap is read.
    capped = copy.deepcopy(live)
    next(m for m in capped["models"] if m.get("alias") == "sonnet")["limits"] = {
        "contextTokens": 1000000, "maxOutputTokens": 128000, "compactAtTokens": 217000}
    with registry(capped), env("SIDECAR_MAX_OUTPUT_TOKENS", "0"), env("SIDECAR_COMPACT_AT_TOKENS", None):
        from_launch = mr.launch_facts("sonnet", client="anthropic")
        code, blob = cli(["anthropic-window", "sonnet"], capped)
    cases.append(("a 0 output cap reads as unset on both client-window reads",
                  code == 0 and from_launch["SC_AC_ERROR"] == ""
                  and from_launch["SC_AC_AUTO_COMPACT_WINDOW"]
                  == (json.loads(blob).get("autoCompactWindow") or "")))

    # A launcher shows the reason on one line.
    multiline = copy.deepcopy(unavailable)
    next(m for m in multiline["models"] if m.get("alias") == "luna")["status"]["reason"] = "line one\nline two"
    with registry(multiline):
        cases.append(("a multi-line reason is collapsed to one line",
                      mr.launch_facts("luna")["SC_TRANSPORT_REASON"] == "line one line two"))

    failed = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print(("ok   " if ok else "FAIL ") + name)
    print("\n%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
