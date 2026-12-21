#!/usr/bin/env python3
"""Proof for `model_registry.py launch-fields` (the launcher's one registry read) and `price-window --fields`.

The launcher's gates share this one read. The cases plant a
registry where the branch matters (an unavailable row, a plan that does not pay, an avoided rung, an
unreadable client-window input) and call the function in process; one case sources the CLI block in
bash, because a quoting or line-ending defect is exactly what a sourced block would break on.

Run: python3 .claude/tests/test_model_registry_launch_fields.py
"""
import contextlib
import copy
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _sidecar_launch import bash_exe  # noqa: E402  (Git Bash, never WSL's, which cannot open a Win32 path)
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


def facts_of(block):
    """The `NAME='value'` assignments a launcher fact read prints, unquoted."""
    pairs = {}
    for line in block.splitlines():
        name, _, quoted = line.partition("=")
        if name:
            pairs[name] = shlex.split(quoted)[0] if quoted else ""
    return pairs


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
    cases.append(("the row's band floor travels; an absent balance floor reads empty",
                  bool(facts["SC_MIN_BAND"]) and facts["SC_MIN_BALANCE"] == ""))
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
    # A machine value's own bytes are the fact: the writer must not rewrite a path's spaces, or the
    # launcher tests a path nobody installed. The block is the transport, so the round trip is asserted
    # on it.
    spaced = copy.deepcopy(live)
    next(m for m in spaced["models"] if m["id"] == row["id"])["upstreamId"] = "served  id"
    code, block = cli(["launch-fields", "luna"], spaced)
    cases.append(("a machine value with two spaces round-trips exactly",
                  code == 0 and facts_of(block)["SC_UPSTREAM"] == "served  id"))
    # Display text is normalised at its producer (the reason case below); a machine value that still
    # carries a newline is that producer's defect, and the writer refuses rather than rewrites it.
    broken_value = copy.deepcopy(live)
    next(m for m in broken_value["models"] if m["id"] == row["id"])["upstreamId"] = "served\nid"
    try:
        cli(["launch-fields", "luna"], broken_value)
        refused_newline = ""
    except mr.RegistryError as exc:
        refused_newline = str(exc)
    cases.append(("a machine value carrying a newline is refused, not rewritten",
                  "SC_UPSTREAM" in refused_newline))
    proxied = next(m for m in live["models"] if m["transport"] == "opencode")
    cases.append(("the route's base URL travels, and a route without one reads empty",
                  mr.launch_facts(proxied["alias"])["SC_BASE_URL"] == mr.transport_meta("opencode")["baseUrl"]
                  and full["SC_BASE_URL"] == ""))
    # The seat travels in the one facts read, so the band gate spawns no second interpreter for it.
    cases.append(("an explicitly read seat travels as a fact",
                  mr.launch_facts("luna", seat="anthropic-secondary")["SC_SEAT_PLAN"] == "anthropic-secondary"))
    cases.append(("without one, the facts resolve the session's plan in this process",
                  facts["SC_SEAT_PLAN"] == mr._session_plan()))

    # --launcher names the plan one launcher path is registered to, as the same shell assignments the model
    # read prints; SC_SEAT_PLAN is resolved in the same process, before a launcher drops CLAUDE_CONFIG_DIR.
    code, block = cli(["launch-fields", "--launcher", ".claude/scripts/anthropic_sidecar.sh"], live)
    named = facts_of(block)
    cases.append(("launch-fields --launcher prints the named launcher's plan facts as shell assignments",
                  code == 0 and named.get("SC_PLAN") == "anthropic"
                  and named.get("SC_PLAN_DEFAULT_LOGIN") == "1"
                  and os.path.normcase(named.get("SC_PLAN_CONFIG_DIR", ""))
                  == os.path.normcase(os.path.join(os.path.expanduser("~"), ".claude"))
                  and named.get("SC_PLAN_CREDENTIAL_VAR") == "" and named.get("SC_PLAN_CREDENTIAL_FILE") == ""
                  and named.get("SC_SEAT_PLAN") == mr._session_plan()))
    code, block = cli(["launch-fields", "--launcher", ".claude/scripts/anthropic_console_sidecar.sh"], live)
    named = facts_of(block)
    cases.append(("...and a key plan's credential source travels with it",
                  code == 0 and named.get("SC_PLAN") == "anthropic-console"
                  and named.get("SC_PLAN_DEFAULT_LOGIN") == "0"
                  and named.get("SC_PLAN_CREDENTIAL_VAR") == "ANTHROPIC_CONSOLE_KEY_PRIMARY"))
    code, block = cli(["launch-fields", "--launcher", ".claude/scripts/no_such_sidecar.sh"], live)
    cases.append(("launch-fields --launcher exits 1 with no output for a path no single plan owns",
                  code == 1 and block == ""))
    code, block = cli(["launch-fields", "sonnet", "--launcher", ".claude/scripts/anthropic_sidecar.sh"], live)
    both = facts_of(block)
    cases.append(("launch-fields --launcher with a model emits both the plan's facts and the model's in one read",
                  code == 0 and both.get("SC_PLAN") == "anthropic" and both.get("SC_MODEL") == full["SC_MODEL"]
                  and both.get("SC_SEAT_PLAN") == mr._session_plan()))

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
    # One parse for the two env caps: `anthropic-window` is the same client window `launch-fields` reports,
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

    # The CLI block is a shell script: quoting and line endings hold, and a space/quote/backslash
    # reason survives the source unchanged.
    code, block = cli(["launch-fields", "luna"], unavailable)
    path = registry_file({}, name="facts.sh")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(block)
    sourced = subprocess.run([bash_exe(), "-c", '. "$1"; printf "%s|%s" "$SC_MODEL" "$SC_TRANSPORT_REASON"', "_", path],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
    cases.append(("the CLI block sources cleanly and keeps a quoted reason intact",
                  code == 0 and sourced.stdout == row["id"] + "|" + REASON))

    # One assignment per line is the sourcing protocol: a value that carried a newline would otherwise print a
    # continuation line that does not begin NAME=, which `sc_source_facts` refuses as a malformed block.
    multiline = copy.deepcopy(unavailable)
    next(m for m in multiline["models"] if m.get("alias") == "luna")["status"]["reason"] = "line one\nline two"
    code, block = cli(["launch-fields", "luna"], multiline)
    stray = [line for line in block.splitlines() if not re.match(r"[A-Za-z_][A-Za-z0-9_]*=", line)]
    reason_line = [line for line in block.splitlines() if line.startswith("SC_TRANSPORT_REASON=")]
    cases.append(("a multi-line value prints on one line, collapsed",
                  code == 0 and not stray and len(reason_line) == 1
                  and reason_line[0].split("=", 1)[1].strip("'") == "line one line two"))

    # A refused argument exits 2 and names the shape it accepts and one call that works.
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            mr.main(["launch-fields", "sonnet", "--client", "codex"])
        refused = None
    except SystemExit as stop:
        refused = stop.code
    cases.append(("a bad launch-fields argument refuses with its accepted shape and an example",
                  refused == 2 and "example: model_registry.py launch-fields" in err.getvalue()))

    # price-window --fields: the gate's six fields, as the launcher's fact assignments, agree with the JSON
    # form of the same read.
    code, block = cli(["price-window", "luna", "--fields"], live)
    code_json, blob = cli(["price-window", "luna"], live)
    info = json.loads(blob)
    fields = facts_of(block)
    cases.append(("price-window --fields prints the gate's six fields as the same values",
                  code == 0 and set(fields) == {"window", "multiplier", "changes", "hhmm", "policy", "out_rate"}
                  and fields["window"] == info["window"] and fields["multiplier"] == str(info["multiplier"])
                  and fields["policy"] == info["peakPolicy"]
                  and fields["out_rate"] == str((info.get("rates") or {}).get("outputPer1M", ""))))

    failed = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print(("ok   " if ok else "FAIL ") + name)
    print("\n%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
