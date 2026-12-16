#!/usr/bin/env python3
"""Proof for `provider_bands.route_hint`: a pay-per-token refusal names the plan routes serving the same ladder row.

A launcher's refusal of a pay-per-token launch (`sc_gate_band`, the two balance refusals of `sc_gate_capacity`, the
peak refusal of `sc_gate_price_window`) asks `model_registry.py route-hint <model>`. The decision under proof: a
refused marginal-usd alias lists every other current alias of its ladder row on a non-pay-per-token plan, with that
plan's launcher and room; nothing is listed for a row with no such alias, for a plan-quota alias, or for a retired
row; the hint reads the capacity cache only and never probes. Registry, ladder and readings are planted; the CLI
case runs the live registry against a planted capacity cache. Cases assert decisions (exit codes, alias ids,
launcher, order), never message wording.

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

# The one planted boundary of the launcher cases: the capacity runner (as test_sidecar_capacity_gate.sh plants it).
# The reduction from a reading to the gate's fields is the real tool's.
FAKE_RUNNER = """import json, os, sys
sys.path.insert(0, os.environ["REAL_TOOLS"])
import provider_capacity as real
if sys.argv[1:2] == ["host-band"]:
    sys.exit(2)
real.model_registry.print_launch_facts(real.capacity_fields(json.loads(os.environ["CAP_JSON"])))
"""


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
        "paid": {"costModel": "marginal-usd", "launcher": ".claude/scripts/lib/../tools/model_registry.py"},
        "go": {"costModel": "plan-quota", "launcher": ".claude/tools/model_registry.py"},
        "agy": {"costModel": "plan-quota", "launcher": ".claude/tools/model_registry.py"},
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
    case("a pay-per-token alias whose ladder row has a plan alias names it, its launcher, its plan and its room",
         "go-flash" in text and "model_registry.py" in text and go_room in text, text)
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
    launcher = os.path.basename(model_registry.load()["transports"][plan_name]["launcher"])
    r = subprocess.run([sys.executable, cli, "route-hint", "zz-paid", "--from", "anthropic"], capture_output=True,
                       text=True, encoding="utf-8", timeout=120, env=env)
    case("CLI `route-hint` names the plan alias of the refused alias's ladder row, its launcher and its plan",
         r.returncode == 0 and "zz-plan" in r.stdout and launcher in r.stdout and plan_name in r.stdout
         and "Traceback" not in r.stderr, (r.stdout + r.stderr)[-500:])
    r = subprocess.run([sys.executable, cli, "route-hint", "no-such-alias", "--from", "anthropic"],
                       capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)
    case("CLI `route-hint` on an unknown alias prints nothing on stdout and exits 2",
         r.returncode == 2 and not r.stdout.strip() and "Traceback" not in r.stderr, (r.stdout + r.stderr)[-400:])

    # The launcher gates themselves: the real `sc_gate_band`, `sc_gate_capacity`, `sc_gate_price_window` and
    # `sc_check_gates` (what a dispatch and bench preflight's `--check` run) against the planted registry and
    # cache and the real hint.
    import sidecar_launch  # noqa: E402
    bash = sidecar_launch.git_bash()
    lib = os.path.join(HERE, "..", "scripts", "lib", "sidecar_common.sh")
    fake = os.path.join(folder, "fake_root")
    os.makedirs(os.path.join(fake, "tools"))
    with open(os.path.join(fake, "tools", "provider_capacity.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(FAKE_RUNNER)
    env["SC_TEST_ROOT"] = os.path.abspath(os.path.join(HERE, ".."))
    env["REAL_TOOLS"] = os.path.abspath(TOOLS)
    env["FAKE_ROOT"] = fake

    def gate(call, alias, floor="On pace", authorized="0", cap=None, min_balance="0", at="", root="$SC_TEST_ROOT"):
        script = ('set +u; SC_TRANSPORT=deepseek; . "%s" >/dev/null 2>&1; set -u; SC_ROOT="%s"; '
                  'SC_ALIAS=%s; SC_MODEL=%s-id; SC_MIN_BAND="%s"; SC_AUTHORIZED=%s; SC_SEAT_PLAN=anthropic; '
                  'SC_TRANSPORT=deepseek; SC_COST_MODEL=marginal-usd; SC_MIN_BALANCE=%s; SC_CREDENTIAL=""; '
                  'SC_PEAK_AUTHORIZED=0; SC_UNSUSPEND=0; SIDECAR_EXHAUSTED_DIR="$SC_TEST_ROOT/none-planted"; '
                  '%s%s') % (lib.replace(os.sep, "/"), root, alias, alias, floor, authorized, min_balance,
                             ('export SC_PRICE_AT="%s"; ' % at) if at else "", call)
        run_env = dict(env, **({"CAP_JSON": json.dumps(cap)} if cap else {}))
        r = subprocess.run([bash, "-c", script], capture_output=True, text=True, encoding="utf-8", timeout=120,
                           env=run_env)
        return r.returncode, r.stdout + r.stderr

    def names_plan(err):
        return "zz-plan" in err and launcher in err

    if bash:
        rc, err = gate("sc_gate_band", "zz-paid")
        case("a pay-per-token refusal below the floor exits 5 and names the plan alias and its launcher",
             rc == 5 and names_plan(err), "rc=%s %s" % (rc, err[-700:]))
        case("the hint comes before the -A override, so the plan route is the first next step",
             0 <= err.find("zz-plan") < err.find("-A"), err[-700:])
        rc, err = gate("sc_gate_band", "zz-lone")
        case("a ladder row with no plan alias refuses with -A as the next step and names no plan alias",
             rc == 5 and "-A" in err and "zz-plan" not in err, "rc=%s %s" % (rc, err[-500:]))
        rc, err = gate("sc_gate_band", "zz-paid", floor="Bogus")
        case("the invalid-band refusal exits 5 and names the plan alias before -A",
             rc == 5 and 0 <= err.find("zz-plan") < err.find("-A"), "rc=%s %s" % (rc, err[-500:]))
        rc, err = gate("sc_gate_band", "zz-paid", authorized="1")
        case("-A still launches and prints no hint", rc == 0 and "zz-plan" not in err, "rc=%s %s" % (rc, err[-400:]))
        rc, err = gate("sc_check_gates", "zz-paid")
        case("`--check` (sc_check_gates) refuses with the same plan hint",
             rc == 5 and names_plan(err), "rc=%s %s" % (rc, err[-700:]))

        short = {"schemaVersion": 1, "transport": "fake", "costModel": "marginal-usd", "sourceKind": "live",
                 "observedAt": "2027-01-15T08:00:00Z", "status": "insufficient", "error": None, "liveFailure": None,
                 "quota": None, "balance": {"amount": 0.0, "currency": "USD"}}
        low = dict(short, status="available", balance={"amount": 0.5, "currency": "USD"})
        for label, cap, floor in (("an insufficient balance", short, "0"), ("a balance below the floor", low, "1")):
            rc, err = gate("sc_gate_capacity", "zz-paid", cap=cap, min_balance=floor, root="$FAKE_ROOT")
            case("%s exits 6 and names the plan alias and its launcher" % label,
                 rc == 6 and names_plan(err), "rc=%s %s" % (rc, err[-700:]))
        rc, err = gate("sc_gate_capacity", "zz-lone", cap=short, root="$FAKE_ROOT")
        case("a balance refusal on a row with no plan alias exits 6 and names none",
             rc == 6 and "zz-plan" not in err, "rc=%s %s" % (rc, err[-500:]))
        rc, err = gate("sc_check_gates", "zz-paid", authorized="1", cap=short, root="$FAKE_ROOT")
        case("`--check` reaching the balance refusal exits 6 and names the plan alias",
             rc == 6 and names_plan(err), "rc=%s %s" % (rc, err[-700:]))

        peak = "2026-09-16T02:00:00Z"
        rc, err = gate("sc_gate_price_window", "zz-paid", at=peak)
        case("a peak-window refusal exits 11 and names the plan alias before the -W next step",
             rc == 11 and names_plan(err) and 0 <= err.find("zz-plan") < err.find("-W"), "rc=%s %s" % (rc, err[-700:]))
        rc, err = gate("sc_gate_price_window", "zz-lone", at=peak)
        case("a peak refusal on a row with no plan alias exits 11 and names none",
             rc == 11 and "zz-plan" not in err, "rc=%s %s" % (rc, err[-500:]))
        funded = dict(short, status="available", balance={"amount": 50.0, "currency": "USD"})
        rc, err = gate("sc_check_gates", "zz-paid", authorized="1", cap=funded, at=peak, root="$FAKE_ROOT")
        case("`--check` reaching the peak refusal exits 11 and names the plan alias",
             rc == 11 and names_plan(err), "rc=%s %s" % (rc, err[-700:]))
    else:
        case("bash is available for the launcher cases", False, "no bash on PATH")
    return report(cases)


if __name__ == "__main__":
    raise SystemExit(main())
