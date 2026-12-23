#!/usr/bin/env python3
"""Proof for `provider_bands.route_hint`: a pay-per-token refusal names the plan routes serving the same ladder row.

A refused pay-per-token launch (a short balance or a peak window, tools/job_runner.py; its cases are in
test_job_runner.py) asks `provider_bands.route_hint`. The decision under proof: a
refused marginal-usd alias lists every other current alias of its ladder row on a non-pay-per-token plan, with that
plan's name and room; nothing is listed for a row with no such alias, for a plan-quota alias, or for a retired
row; the hint reads the capacity cache only and never probes. Registry, ladder and readings are planted; the CLI
case runs the live registry against a planted capacity cache. Cases assert decisions (exit codes, alias ids,
plan, order), never message wording.

    python3 .claude/tests/test_provider_bands_route_hint.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, TOOLS)
import model_registry  # noqa: E402

spec = importlib.util.spec_from_file_location("pb_route_hint", os.path.join(TOOLS, "provider_bands.py"))
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)

NOW = 1_800_000_000.0
WEEK_MIN = 7 * 24 * 60

def reading(transport, used, left, status="available"):
    win = {"name": "seven_day", "usedPercent": used, "resetsAt": NOW + left * WEEK_MIN * 60,
           "windowDurationMins": WEEK_MIN, "pressure": 1.0, "band": "Surplus"}
    return {"schemaVersion": 1, "transport": transport, "costModel": "plan-quota", "sourceKind": "live",
            "observedAt": "2027-01-15T08:00:00Z", "status": status, "error": None, "liveFailure": None,
            "balance": None, "quota": {"windows": [win], "routingWindow": "seven_day",
                                       "bindingWindow": "seven_day", "routingBand": "Surplus",
                                       "dispatchBand": "Surplus"}}


def planted(extra_models=()):
    """Pay route `paid` (flash, lone), plan routes `go` and `agy`, one ladder row `flash` over three rows."""
    transports = {
        "paid": {"costModel": "marginal-usd"},
        "go": {"costModel": "plan-quota"},
        "agy": {"costModel": "plan-quota"},
    }
    models = [
        {"transport": "paid", "id": "paid-flash", "alias": "flash", "family": "flash", "lifecycle": "current"},
        {"transport": "go", "id": "go/flash", "alias": "go-flash", "family": "flash", "lifecycle": "current"},
        {"transport": "go", "id": "go/flash-old", "alias": "go-flash-old", "family": "flash",
         "lifecycle": "retired"},
        {"transport": "go", "id": "go/other", "alias": "go-other", "family": "other", "lifecycle": "current"},
        {"transport": "paid", "id": "paid-lone", "alias": "lone", "family": "lone", "lifecycle": "current"},
    ] + list(extra_models)
    return {"transports": transports, "models": models}


def ladder_file(folder, names=("flash", "other", "lone")):
    path = os.path.join(folder, "ladder.md")
    rows = "\n".join("| %s | 1 |" % n for n in names)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("## Role guidance\n\n| model | cost |\n|---|---|\n%s\n\n## Next\n" % rows)
    return path


def reader(readings):
    def read(transport, _data=None):
        return readings.get(transport)
    return read


def report(cases):
    failed = [n for n, ok, _d in cases if not ok]
    for name, ok, detail in cases:
        print(("ok   " if ok else "FAIL ") + name + ("" if ok else "   [%s]" % detail[:600]))
    print("\n%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


def plant_live_copy(folder):
    """A planted copy of the live registry with synthetic rows on its real routes, a planted ladder and a fresh
    capacity cache: `zz-paid` (pay per token) and `zz-plan` (a plan route) share ladder row `zzfam`; `zz-lone` has
    no plan alias. Returns (env, plan name, plan row). The real resolve, ladder and room readers run on it, and no
    roster name is pinned."""
    import copy
    root = os.path.join(folder, "repo")
    os.makedirs(os.path.join(root, ".claude", "reference"))
    live = model_registry.load()
    reg = copy.deepcopy(live)
    pay_row = next(m for m in reg["models"] if reg["transports"][m["transport"]]["costModel"] == "marginal-usd")
    plan_name = "go"
    plan_row = next(m for m in reg["models"] if m["transport"] == plan_name and m.get("lifecycle") == "current")
    top = max(m["order"] for m in reg["models"])
    for n, (row, alias) in enumerate(((pay_row, "zz-paid"), (plan_row, "zz-plan")), 1):
        clone = copy.deepcopy(row)
        clone.update(alias=alias, id=alias + "-id", family="zzfam", roles=[], supplementary=[], lifecycle="current",
                     order=top + n)
        clone.pop("pool", None)
        reg["models"].append(clone)
    lone = copy.deepcopy(pay_row)
    lone.update(alias="zz-lone", id="zz-lone-id", family="zzlone", roles=[], supplementary=[], lifecycle="current",
                order=top + 3)
    lone.pop("pool", None)
    reg["models"].append(lone)
    with open(os.path.join(root, ".claude", "reference", "external_models.json"), "w", encoding="utf-8",
              newline="\n") as fh:
        json.dump(reg, fh)
    with open(os.path.join(root, str(model_registry.LADDER_RELPATH)), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("## Role guidance\n\n| model | cost |\n|---|---|\n| zzfam | 1 |\n| zzlone | 1 |\n\n## Next\n")
    now = time.time()
    blob = {}
    for name, cfg in (reg.get("transports") or {}).items():
        if cfg.get("costModel") != "plan-quota":
            continue
        entry = reading(name, 23, 0.85)
        entry["quota"]["windows"][0]["resetsAt"] = now + 0.85 * WEEK_MIN * 60
        entry["observedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        blob[name] = entry
    cache = os.path.join(folder, "provider_capacity.json")
    with open(cache, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(blob, fh)
    env = dict(os.environ, PROVIDER_CAPACITY_CACHE=cache, CLAUDE_CODE_TRANSPORT="anthropic",
               HARNESS_MODEL_REGISTRY=os.path.join(root, ".claude", "reference", "external_models.json"))
    env.pop("ANTHROPIC_BASE_URL", None)
    return env, plan_name, plan_row


def main():
    cases = []

    def case(name, ok, detail=""):
        cases.append((name, bool(ok), detail))

    folder = tempfile.mkdtemp(prefix="route_hint_")
    ladder = ladder_file(folder)
    data = planted()
    roomy = reader({"go": reading("go", 23, 0.85), "agy": reading("agy", 50, 0.5)})
    got = pb.route_hint("flash", "anthropic", data=data, read=roomy, now=NOW, ladder=ladder)
    text = "\n".join(got)
    _models, go_lines = pb.model_plans(data["models"][1:2], "anthropic", data, read=roomy, now=NOW)
    go_room = go_lines[0].split(": ", 1)[1]
    case("a pay-per-token alias whose ladder row has a plan alias names it, its plan and its room",
         ("plan go as go-flash: " + go_room) in text, text)
    case("a retired alias of the row and an alias of another row are never listed",
         "go-flash-old" not in text and "go-other" not in text, text)
    case("the refused alias itself is never listed", "paid-flash" not in text, text)

    spent = reader({"go": reading("go", 100, 0.5, status="exhausted")})
    spent_got = pb.route_hint("flash", "anthropic", data=data, read=spent, now=NOW, ladder=ladder)
    case("an exhausted plan alias is still named, and a plan with room adds the one closing next-step line",
         any("go-flash" in line for line in spent_got) and len(got) == len(spent_got) + 1, "\n".join(spent_got))

    got = pb.route_hint("lone", "anthropic", data=data, read=roomy, now=NOW, ladder=ladder)
    case("a ladder row with no plan alias hints nothing", got == [], repr(got))

    got = pb.route_hint("go-flash", "anthropic", data=data, read=roomy, now=NOW, ladder=ladder)
    case("a plan-quota alias hints nothing: the hint answers a pay-per-token refusal", got == [], repr(got))

    got = pb.route_hint("flash", "anthropic", data=data, read=roomy, now=NOW, ladder=os.path.join(folder, "none.md"))
    case("an unreadable ladder hints nothing", got == [], repr(got))

    both = planted([{"transport": "agy", "id": "agy/flash", "alias": "agy-flash", "family": "flash",
                    "lifecycle": "current"}])
    got = pb.route_hint("flash", "anthropic", data=both, read=roomy, now=NOW, ladder=ladder)
    text = "\n".join(got)
    case("every plan alternative is listed in the one hint, in registry order",
         0 <= text.find("go-flash") < text.find("agy-flash"), text)

    # model_plans' lines stay what they were before `_plan_texts` was split out of it: `plan <plan_entry>`.
    _models, lines = pb.model_plans(data["models"][1:2], "anthropic", data, read=roomy, now=NOW)
    case("model_plans still prints one `plan <plan_entry>` line per plan",
         lines == ["plan " + pb.plan_entry("go", roomy("go"), NOW, None)], repr(lines))

    # The hint path reads the cache only: a cold or stale cache never starts a probe.
    probes = []
    real_reading = pb.provider_capacity.reading
    pb.provider_capacity.reading = lambda *a, **k: probes.append(a)
    saved_cache = os.environ.get("PROVIDER_CAPACITY_CACHE")
    try:
        cold = os.path.join(folder, "cold_cache.json")
        with open(cold, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{}")
        os.environ["PROVIDER_CAPACITY_CACHE"] = cold
        cold_got = pb.route_hint("flash", "anthropic", data=data, ladder=ladder)
        case("a cold cache starts no live read and still names the plan alias",
             probes == [] and any("go-flash" in line for line in cold_got), "probes=%r %r" % (probes, cold_got))
        held = reading("go", 23, 0.85)
        held["observedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 3600))
        held["quota"]["windows"][0]["resetsAt"] = time.time() + 0.85 * WEEK_MIN * 60
        stale = os.path.join(folder, "stale_cache.json")
        with open(stale, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"go": held}, fh)
        os.environ["PROVIDER_CAPACITY_CACHE"] = stale
        stale_text = "\n".join(pb.route_hint("flash", "anthropic", data=data, ladder=ladder))
        case("a stale cache starts no live read and prints the reading it holds with its age (3 h = 10800 s)",
             probes == [] and "go-flash" in stale_text and "23%" in stale_text
             and any(str(age) in stale_text for age in range(10800, 10900)), "probes=%r %s" % (probes, stale_text))
    finally:
        pb.provider_capacity.reading = real_reading
        if saved_cache is None:
            os.environ.pop("PROVIDER_CAPACITY_CACHE", None)
        else:
            os.environ["PROVIDER_CAPACITY_CACHE"] = saved_cache

    env, plan_name, plan_row = plant_live_copy(folder)
    cli = os.path.join(TOOLS, "model_registry.py")
    r = subprocess.run([sys.executable, cli, "route-hint", "zz-paid", "--from", "anthropic"], capture_output=True,
                       text=True, encoding="utf-8", env=env)
    case("CLI `route-hint` names the plan alias of the refused alias's ladder row and its plan",
         r.returncode == 0 and ("plan %s as zz-plan" % plan_name) in r.stdout
         and "Traceback" not in r.stderr, (r.stdout + r.stderr)[-500:])
    r = subprocess.run([sys.executable, cli, "route-hint", "no-such-alias", "--from", "anthropic"],
                       capture_output=True, text=True, encoding="utf-8", env=env)
    case("CLI `route-hint` on an unknown alias prints nothing on stdout and exits 2",
         r.returncode == 2 and not r.stdout.strip() and "Traceback" not in r.stderr, (r.stdout + r.stderr)[-400:])

    return report(cases)


if __name__ == "__main__":
    raise SystemExit(main())
