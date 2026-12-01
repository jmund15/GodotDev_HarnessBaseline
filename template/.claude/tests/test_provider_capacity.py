#!/usr/bin/env python3
"""Proof for the cross-provider capacity runner and normalized cache contract."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "tools" / "provider_capacity.py"


def load_tool():
    if not TOOL.is_file():
        return None
    spec = importlib.util.spec_from_file_location("provider_capacity_test", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def quota(status="available", source="live", band="On pace"):
    return {
        "schemaVersion": 1,
        "transport": "anthropic",
        "costModel": "plan-quota",
        "sourceKind": source,
        "observedAt": "2027-01-15T08:00:00Z",
        "status": status,
        "error": None,
        "liveFailure": None,
        "quota": {
            "windows": [{
                "name": "seven_day", "usedPercent": 50.0,
                "resetsAt": 1_800_000_000 + 3 * 86400, "windowDurationMins": 10080,
                "pressure": 0.5, "band": band, "runoutRatio": 0.5,
            }],
            "dispatchBand": band,
            "routingBand": band,
            "bindingWindow": "seven_day",
            "routingWindow": "seven_day",
            "credits": {"enabled": False, "available": False, "balance": None},
        },
        "balance": None,
    }


def balance(amount=5.0):
    return {
        "schemaVersion": 1,
        "transport": "deepseek",
        "costModel": "marginal-usd",
        "sourceKind": "live",
        "observedAt": "2027-01-15T08:00:00Z",
        "status": "available" if amount > 0 else "insufficient",
        "error": None,
        "liveFailure": None,
        "quota": None,
        "balance": {"amount": amount, "currency": "USD"},
    }


def main():
    pc = load_tool()
    if pc is None:
        print("FAIL provider_capacity.py exists")
        return 1

    root = Path(tempfile.mkdtemp(prefix="provider_capacity_"))
    cache = root / "capacity.json"
    samples = root / "samples.jsonl"
    saved_samples = os.environ.get("HARNESS_USAGE_SAMPLES")
    os.environ["HARNESS_USAGE_SAMPLES"] = str(samples)
    now = 1_800_000_000.0
    data = {
        "transports": {
            "anthropic": {
                "costModel": "plan-quota",
                "capacityProbe": {"command": "python", "args": ["anthropic.py"], "kind": "quota"},
            },
            "deepseek": {
                "costModel": "marginal-usd",
                "capacityProbe": {"command": "python", "args": ["deepseek.py"], "kind": "balance"},
            },
            "opencode": {
                "costModel": "marginal-usd",
                "capacityUnsupported": {"reason": "No provider amount endpoint."},
            },
        },
        "models": [
            {"transport": "anthropic", "gate": {"minBand": "Surplus"}},
            {"transport": "deepseek", "gate": {"minBalanceUSD": 1.0}},
            {"transport": "opencode", "gate": {"minBalanceUSD": 0.0}},
        ],
    }

    live_calls = []

    def live(_spec, transport):
        live_calls.append(transport)
        return quota() if transport == "anthropic" else balance()

    cases = []
    got = pc.reading("anthropic", data=data, now=now, cache_path=str(cache), runner=live)
    cases.append(("live quota is normalized and returned", got.get("status") == "available"))
    cases.append(("the live adapter is called before cache", live_calls == ["anthropic"]))
    cases.append(("successful live readings write the normalized cache", cache.is_file()))

    cached_blob = json.loads(cache.read_text(encoding="utf-8"))
    cases.append(("the cache contains no credential-shaped keys",
                  not any(k.lower().endswith("token") or "credential" in k.lower()
                          for k in json.dumps(cached_blob).split('"'))))

    def read_samples():
        if not samples.is_file():
            return []
        with open(samples, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    recorded = read_samples()
    cases.append(("a fresh plan-quota reading records a sample per window, keyed by its transport",
                  [(r.get("plan"), r.get("window")) for r in recorded] == [("anthropic", "seven_day")]))
    if [(r.get("plan"), r.get("window")) for r in recorded] != [("anthropic", "seven_day")]:
        print("  recorded:", recorded)
    two = quota()
    two["observedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 600))
    two["quota"]["windows"].append({"name": "five_hour", "usedPercent": 4.0,
                                    "resetsAt": 1_800_000_000 + 3600, "windowDurationMins": 300,
                                    "pressure": 0.08, "band": "Surplus", "runoutRatio": 0.08})
    pc.reading("anthropic", data=data, now=now, cache_path=str(root / "two.json"),
               runner=lambda _spec, _transport: two)
    cases.append(("every window of the fresh reading is sampled",
                  [(r.get("plan"), r.get("window")) for r in read_samples()][1:] == [
                      ("anthropic", "seven_day"), ("anthropic", "five_hour")]))
    pc.reading("deepseek", data=data, now=now, cache_path=str(root / "pay.json"), runner=live)
    cases.append(("a pay-per-token transport records no plan sample", len(read_samples()) == 3))
    blocked = root / "blocker"
    blocked.write_text("x", encoding="utf-8")
    os.environ["HARNESS_USAGE_SAMPLES"] = str(blocked / "s.jsonl")
    resilient = pc.reading("anthropic", data=data, now=now, cache_path=str(root / "resilient.json"),
                           runner=live)
    os.environ["HARNESS_USAGE_SAMPLES"] = str(samples)
    cases.append(("a sampler failure never raises and never drops the reading",
                  resilient.get("status") == "available"))
    # A planted cache is a planted reading: with no samples override its sample stays beside that
    # cache, never in the account-wide file (observed 2026-10-24: proofs wrote 100% rows there).
    os.environ.pop("HARNESS_USAGE_SAMPLES", None)
    beside = root / "beside.json"
    pc.reading("anthropic", data=data, now=now, cache_path=str(beside), runner=live)
    os.environ["HARNESS_USAGE_SAMPLES"] = str(samples)
    beside_samples = Path(str(beside) + ".usage_samples.jsonl")
    cases.append(("a reading settled into a non-default cache samples beside that cache",
                  beside_samples.is_file() and len(read_samples()) == 3))

    def network_failure(_spec, _transport):
        return {
            "schemaVersion": 1, "transport": "anthropic", "costModel": "plan-quota",
            "sourceKind": "live", "observedAt": "2027-01-15T08:01:00Z",
            "status": "network-error", "error": {"kind": "network", "message": "offline"},
            "liveFailure": None, "quota": None, "balance": None,
        }

    fallback = pc.reading("anthropic", data=data, now=now + 700, cache_path=str(cache),
                          runner=network_failure)
    cases.append(("network failure may use fresh normalized cache",
                  fallback.get("sourceKind") == "cache"
                  and fallback.get("liveFailure", {}).get("kind") == "network"))

    def auth_failure(_spec, _transport):
        out = network_failure(None, None)
        out["status"] = "auth-error"
        out["error"] = {"kind": "auth", "message": "re-login"}
        return out

    no_auth_fallback = pc.reading("anthropic", data=data, now=now + 700,
                                  cache_path=str(cache), runner=auth_failure)
    cases.append(("authentication failure never uses an available cache",
                  no_auth_fallback.get("status") == "auth-error"
                  and no_auth_fallback.get("sourceKind") == "live"))

    def iso(epoch):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))

    def aged(seconds):
        entry = quota()
        entry["observedAt"] = iso(now - seconds)
        return entry

    def call_counting(reading):
        calls = []

        def runner(spec, transport):
            calls.append(transport)
            return reading(spec, transport)

        return calls, runner

    fresh_100 = root / "fresh_100.json"
    fresh_100.write_text(json.dumps({"anthropic": aged(100)}), encoding="utf-8")
    calls_100, runner_100 = call_counting(live)
    got_100 = pc.reading("anthropic", data=data, now=now, cache_path=str(fresh_100), runner=runner_100)
    cases.append(("a 100 s old reading is returned as stored with no runner call",
                  calls_100 == [] and got_100.get("sourceKind") == "live"
                  and got_100.get("observedAt") == iso(now - 100)))

    old_700 = root / "old_700.json"
    old_700.write_text(json.dumps({"anthropic": aged(700)}), encoding="utf-8")
    calls_700, runner_700 = call_counting(live)
    pc.reading("anthropic", data=data, now=now, cache_path=str(old_700), runner=runner_700)
    cases.append(("a 700 s old reading triggers exactly one runner call", len(calls_700) == 1))

    reset_past = aged(100)
    reset_past["quota"]["windows"][0]["name"] = "five_hour"
    reset_past["quota"]["windows"][0]["resetsAt"] = now - 10
    reset_past["quota"]["bindingWindow"] = reset_past["quota"]["routingWindow"] = "five_hour"
    reset_cache = root / "reset_past.json"
    reset_cache.write_text(json.dumps({"anthropic": reset_past}), encoding="utf-8")
    reset_hit = pc.cached("anthropic", data=data, now=now, cache_path=str(reset_cache))
    calls_reset, runner_reset = call_counting(live)
    pc.reading("anthropic", data=data, now=now, cache_path=str(reset_cache), runner=runner_reset)
    cases.append(("a 100 s old reading whose five-hour reset has passed triggers a runner call",
                  len(calls_reset) == 1 and reset_hit is None))

    import threading
    race_cache = root / "race.json"
    race_calls = []

    def slow_runner(_spec, transport):
        race_calls.append(transport)
        time.sleep(1.0)
        return quota()

    race_out = []
    racers = [threading.Thread(target=lambda: race_out.append(
        pc.reading("anthropic", data=data, now=now, cache_path=str(race_cache), runner=slow_runner)))
        for _ in range(2)]
    for thread in racers:
        thread.start()
    for thread in racers:
        thread.join()
    cases.append(("two concurrent reads on a cold cache make one runner call and agree",
                  len(race_calls) == 1 and len(race_out) == 2
                  and race_out[0] == race_out[1]))

    lock_path = getattr(pc, "_live_lock_path", lambda *_a: None)("anthropic", str(root / "held.json"))
    held_cache = root / "held.json"
    held_cache.write_text(json.dumps({"anthropic": aged(700)}), encoding="utf-8")
    spec_hooks = importlib.util.spec_from_file_location(
        "held_file_lock", HERE.parent / "hooks" / "_file_lock.py")
    file_lock = importlib.util.module_from_spec(spec_hooks)
    spec_hooks.loader.exec_module(file_lock)
    handle = file_lock.acquire(lock_path, 1) if lock_path else None
    held_calls, held_runner = call_counting(live)
    real_budget = getattr(pc, "LIVE_BUDGET_SECONDS")
    pc.LIVE_BUDGET_SECONDS = 0.3
    try:
        held = pc.reading("anthropic", data=data, now=now, cache_path=str(held_cache), runner=held_runner)
    finally:
        pc.LIVE_BUDGET_SECONDS = real_budget
        file_lock.release(handle)
    cases.append(("a caller that cannot take the lock in time gets the stale fallback, no runner call",
                  handle is not None and held_calls == []
                  and held.get("sourceKind") == "cache"
                  and (held.get("liveFailure") or {}).get("kind") == "network"))

    from types import SimpleNamespace
    from unittest.mock import patch
    wait_cache = root / "waited.json"
    wait_cache.write_text(json.dumps({"anthropic": aged(700)}), encoding="utf-8")
    wait_lock = pc._live_lock_path("anthropic", str(wait_cache))
    wait_handle = file_lock.acquire(wait_lock, 1)
    assert wait_handle is not None

    asked = []

    def acquire_after_contention(path, timeout):
        nonlocal wait_handle
        asked.append(timeout)
        handle = file_lock.acquire(path, timeout)
        if timeout == 0 and handle is None and wait_handle is not None:
            file_lock.release(wait_handle)
            wait_handle = None
        return handle

    def contended_lock_module():
        return SimpleNamespace(acquire=acquire_after_contention, release=file_lock.release)

    waited_calls, waited_runner = call_counting(live)
    pc.LIVE_BUDGET_SECONDS = 2.0
    try:
        with patch.object(pc, "_load_file_lock", contended_lock_module):
            waited = pc.reading("anthropic", data=data, now=now, cache_path=str(wait_cache), runner=waited_runner)
    finally:
        if wait_handle is not None:
            file_lock.release(wait_handle)
        pc.LIVE_BUDGET_SECONDS = real_budget
    cases.append(("a caller that waited for the lock never probes: fallback, no runner call, within one budget",
                  waited_calls == [] and waited.get("sourceKind") == "cache"
                  and (waited.get("liveFailure") or {}).get("kind") == "network"
                  and "another" in (waited.get("liveFailure") or {}).get("message", "")
                  and asked == [0, 2.0]))

    # A rate-limited usage endpoint (HTTP 429) answers 429 for minutes, so a second probe during
    # that window only extends it: the transport is put in cooldown and the reading falls back to
    # the last good reading while its windows have not reset.
    def rate_limited(_spec, _transport):
        return {
            "schemaVersion": 1, "transport": "anthropic", "costModel": "plan-quota",
            "sourceKind": "live", "observedAt": iso(now), "status": "rate-limited",
            "error": {"kind": "rate-limit",
                      "message": "Anthropic usage endpoint returned HTTP 429 (rate limited)"},
            "liveFailure": None, "quota": None, "balance": None,
        }

    # A fallback serves the last good reading while each of its windows has not reset: a share
    # describes the allowance whose reset is still ahead. A window that has reset is dropped, and a
    # reading whose routing window has reset cannot place a job.
    reset_five = {"name": "five_hour", "usedPercent": 60.0, "resetsAt": now - 10,
                  "windowDurationMins": 300, "pressure": 0.5, "band": "On pace"}
    mixed = quota()
    mixed["quota"]["windows"].append(dict(reset_five))
    mixed["observedAt"] = iso(now - 3600)
    mixed_cache = root / "mixed_reset.json"
    mixed_cache.write_text(json.dumps({"anthropic": mixed}), encoding="utf-8")
    got_mixed = pc.reading("anthropic", data=data, now=now, cache_path=str(mixed_cache),
                           runner=network_failure)
    kept = [w["name"] for w in ((got_mixed.get("quota") or {}).get("windows") or [])]
    cases.append(("a fallback drops the window that has reset and keeps the week",
                  got_mixed.get("sourceKind") == "cache" and kept == ["seven_day"]))
    five_only = quota()
    five_only["quota"]["windows"] = [dict(reset_five)]
    five_only["quota"]["routingWindow"] = five_only["quota"]["bindingWindow"] = "five_hour"
    five_only["observedAt"] = iso(now - 3600)
    five_cache = root / "five_reset.json"
    five_cache.write_text(json.dumps({"anthropic": five_only}), encoding="utf-8")
    got_five = pc.reading("anthropic", data=data, now=now, cache_path=str(five_cache),
                          runner=network_failure)
    cases.append(("a reading whose routing window has reset is served not at all",
                  got_five.get("status") == "network-error" and got_five.get("sourceKind") == "live"))

    # Every checkout on this machine shares one account's limit, so the reading and its cooldown live
    # in the user's home, resolved at call time, and two checkouts never probe past each other's cooldown.
    home = root / "home"
    (home / ".claude").mkdir(parents=True)
    saved_home = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "PROVIDER_CAPACITY_CACHE")}
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(home)
    os.environ.pop("PROVIDER_CAPACITY_CACHE", None)
    try:
        shared = Path(pc._cache_path())
        cases.append(("the reading store is the user's, not the checkout's",
                      shared == home / ".claude" / "provider_capacity.json"))
        shared_calls, shared_runner = call_counting(live)
        pc.reading("anthropic", data=data, now=now, runner=shared_runner)
        cases.append(("a live reading is stored where every checkout reads it",
                      json.loads(shared.read_text(encoding="utf-8")).get("anthropic", {}).get("status")
                      == "available"))
        reused_calls, reused_runner = call_counting(live)
        reused = pc.reading("anthropic", data=data, now=now + 60, runner=reused_runner)
        cases.append(("a second checkout reuses that reading and probes nothing",
                      reused_calls == [] and reused.get("status") == "available"))
        shared.write_text(json.dumps({"anthropic": dict(
            five_only, observedAt=iso(now - pc.CACHE_TTL_SECONDS - 300))}), encoding="utf-8")
        probe_at = now
        first_calls, first_runner = call_counting(rate_limited)
        first = pc.reading("anthropic", data=data, now=probe_at, runner=first_runner)
        cooldown = (json.loads(shared.read_text(encoding="utf-8")).get(pc.RATE_LIMIT_KEY) or {})
        second_calls, second_runner = call_counting(rate_limited)
        second = pc.reading("anthropic", data=data, now=probe_at + 30, runner=second_runner)
        cases.append(("one cooldown serves every checkout: the second does not probe",
                      len(first_calls) == 1 and second_calls == []
                      and cooldown.get("anthropic") == probe_at + pc.RATE_LIMIT_COOLDOWN_SECONDS))
        message = (first.get("error") or {}).get("message") or ""
        cases.append(("a 429 is a rate limit with its end and the last reading's age, not a network error",
                      first.get("status") == "rate-limited"
                      and (first.get("error") or {}).get("kind") == "rate-limit"
                      and pc._utc(probe_at + pc.RATE_LIMIT_COOLDOWN_SECONDS) in message
                      and "15 min" in message))
        cases.append(("a later non-responding probe still answers with the shared cooldown",
                      second.get("status") == "rate-limited" and second_calls == []))
    finally:
        for key, value in saved_home.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # A failed read writes no usage sample, so the read's own outcome is recorded beside them: time,
    # status, HTTP code, Retry-After and the checkout that asked. That is the fact a limiting episode
    # leaves, and today's cannot be traced to its cause without it.
    reads = root / "reads_only.jsonl"
    saved_reads = os.environ.get("HARNESS_CAPACITY_READS")
    os.environ["HARNESS_CAPACITY_READS"] = str(reads)

    def http_429(_spec, _transport):
        value = rate_limited(None, None)
        value["error"].update(httpStatus=429, retryAfter="0")
        return value
    try:
        pc.reading("anthropic", data=data, now=now, cache_path=str(root / "reads.json"), runner=http_429)
        rows = [json.loads(line) for line in reads.read_text(encoding="utf-8").splitlines() if line.strip()]
    finally:
        if saved_reads is None:
            os.environ.pop("HARNESS_CAPACITY_READS", None)
        else:
            os.environ["HARNESS_CAPACITY_READS"] = saved_reads
    cases.append(("a failed read's outcome is recorded beside the samples",
                  len(rows) == 1 and rows[0].get("status") == "rate-limited"
                  and rows[0].get("httpStatus") == 429 and rows[0].get("retryAfter") == "0"
                  and rows[0].get("checkout")))

    # A rate-limited usage endpoint (HTTP 429) answers 429 for minutes, so a second probe during
    # that window only extends it: the transport is put in cooldown and the reading falls back to
    # a cache entry older than the fresh-cache TTL.
    cases.append(("a cache fallback may carry a rate-limit liveFailure",
                  pc.validate_reading(dict(aged(700), sourceKind="cache", liveFailure={
                      "kind": "rate-limit", "message": "rate limited"}),
                      "anthropic", "plan-quota") == []))
    cases.append(("a rate-limit reading validates as its own typed status",
                  pc.validate_reading(dict(rate_limited(None, None)), "anthropic", "plan-quota") == []))

    retry_calls, retrying_runner = call_counting(network_failure)
    rate_calls, rate_runner = call_counting(rate_limited)
    real_sleep = pc.RETRY_SLEEP_SECONDS
    pc.RETRY_SLEEP_SECONDS = 0.0
    try:
        retried = pc.live_reading({"timeoutSeconds": 1}, "anthropic", {}, runner=retrying_runner)
        limited = pc.live_reading({"timeoutSeconds": 1}, "anthropic", {}, runner=rate_runner)
    finally:
        pc.RETRY_SLEEP_SECONDS = real_sleep
    cases.append(("a rate-limited live read answers at once while a network failure still retries",
                  (retried.get("error") or {}).get("kind") == "network"
                  and len(retry_calls) == pc.LIVE_TRIES
                  and (limited.get("error") or {}).get("kind") == "rate-limit"
                  and len(rate_calls) == 1))

    rl_cache = root / "rate_limited.json"
    rl_cache.write_text(json.dumps({"anthropic": aged(700)}), encoding="utf-8")
    rl_calls, rl_runner = call_counting(rate_limited)
    limited_reading = pc.reading("anthropic", data=data, now=now, cache_path=str(rl_cache),
                                 runner=rl_runner)
    rl_blob = json.loads(rl_cache.read_text(encoding="utf-8"))
    cases.append(("a rate-limited read probes once, falls back and records the cooldown",
                  len(rl_calls) == 1
                  and limited_reading.get("sourceKind") == "cache"
                  and (limited_reading.get("liveFailure") or {}).get("kind") == "rate-limit"
                  and (rl_blob.get("_rateLimitedUntil") or {}).get("anthropic")
                  == now + pc.RATE_LIMIT_COOLDOWN_SECONDS))
    cases.append(("a rate-limited read's fallback names the reading's age",
                  "11 min" in ((limited_reading.get("liveFailure") or {}).get("message") or "")))

    cooldown_calls, cooldown_runner = call_counting(rate_limited)
    during = pc.reading("anthropic", data=data, now=now + 60, cache_path=str(rl_cache),
                        runner=cooldown_runner)
    cases.append(("a cooldown never starts another probe",
                  cooldown_calls == [] and during.get("sourceKind") == "cache"
                  and (during.get("liveFailure") or {}).get("kind") == "rate-limit"))

    # The prober stores its result before it releases the single-reader lock: a waiter that takes
    # the lock re-reads the cache (or the cooldown) and never probes again. A slow store widens the
    # window between release and write so an out-of-lock store fails every run, not sometimes.
    def racing_pair(tag, runner_reading, cache_name):
        calls, runner = call_counting(runner_reading)

        def slow_runner(spec, transport):
            time.sleep(0.3)
            return runner(spec, transport)

        out = []
        threads = [threading.Thread(target=lambda: out.append(pc.reading(
            "anthropic", data=data, now=now, cache_path=str(root / cache_name), runner=slow_runner)))
            for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return calls, out

    real_write, real_record = pc._write_cache, pc._record_rate_limit
    pc._write_cache = lambda *a: (time.sleep(0.5), real_write(*a))[1]
    pc._record_rate_limit = lambda *a: (time.sleep(0.5), real_record(*a))[1]
    try:
        stored_calls, stored_out = racing_pair("store", live, "race_store.json")
        limit_calls, limit_out = racing_pair("limit", rate_limited, "race_limit.json")
    finally:
        pc._write_cache, pc._record_rate_limit = real_write, real_record
    cases.append(("a waiter reads the cache the prober stored under the lock, no second probe",
                  len(stored_calls) == 1 and len(stored_out) == 2))
    cases.append(("a waiter honors the cooldown the prober recorded under the lock, no second probe",
                  len(limit_calls) == 1 and len(limit_out) == 2))

    no_cached = root / "cooldown_uncached.json"
    no_cached.write_text(json.dumps({"_rateLimitedUntil": {"anthropic": now + 300}}), encoding="utf-8")
    uncached_calls, uncached_runner = call_counting(rate_limited)
    uncached = pc.reading("anthropic", data=data, now=now, cache_path=str(no_cached),
                          runner=uncached_runner)
    cases.append(("a cooldown with no usable reading stays a typed refusal naming its end",
                  uncached_calls == [] and uncached.get("status") == "rate-limited"
                  and uncached.get("sourceKind") == "live"
                  and (uncached.get("error") or {}).get("kind") == "rate-limit"
                  and iso(now + 300) in ((uncached.get("error") or {}).get("message") or "")))

    stale_cache = root / "stale_fallback.json"
    stale_cache.write_text(json.dumps({"anthropic": aged(700)}), encoding="utf-8")
    fallback_700 = pc.reading("anthropic", data=data, now=now, cache_path=str(stale_cache),
                              runner=network_failure)
    cases.append(("a plain network failure reaches the stale fallback window",
                  fallback_700.get("sourceKind") == "cache"
                  and (fallback_700.get("liveFailure") or {}).get("kind") == "network"
                  and "700" in ((fallback_700.get("liveFailure") or {}).get("message") or "")))

    # The dispatch path (provider_bands.read_capacity) takes no runner and reads the clock itself,
    # so this case plants a wall-clock cooldown; its probe spec is a stub so that a regression
    # cannot reach the network.
    sys.path.insert(0, str(TOOL.parent))
    import provider_bands

    band_data = json.loads(json.dumps(data))
    band_data["transports"]["anthropic"]["capacityProbe"] = {
        "command": sys.executable,
        "args": ["-c", "print(%r)" % json.dumps(rate_limited(None, None))],
        "timeoutSeconds": 1,
    }
    wall = time.time()
    band_entry = quota()
    band_entry["observedAt"] = iso(wall - 700)
    band_cache = root / "band_cooldown.json"
    band_cache.write_text(json.dumps({"_rateLimitedUntil": {"anthropic": wall + 300},
                                      "anthropic": band_entry}), encoding="utf-8")
    os.environ["PROVIDER_CAPACITY_CACHE"] = str(band_cache)
    try:
        band_reading = provider_bands.read_capacity("anthropic", data=band_data, live=True)
    finally:
        os.environ.pop("PROVIDER_CAPACITY_CACHE", None)
    cases.append(("the dispatch path serves the fallback instead of probing during a cooldown",
                  band_reading is not None and band_reading.get("sourceKind") == "cache"
                  and (band_reading.get("liveFailure") or {}).get("kind") == "rate-limit"))

    fresh_cache = root / "fresh_only.json"
    fresh_cache.write_text(json.dumps({"anthropic": aged(700)}), encoding="utf-8")
    cases.append(("a fresh-cache read still rejects a 700 s old entry",
                  pc._read_cache(str(fresh_cache), "anthropic", "plan-quota", now) is None
                  and pc.cached("anthropic", data=data, now=now, cache_path=str(fresh_cache)) is None))

    cleared = root / "cleared.json"
    cleared.write_text(json.dumps({"_rateLimitedUntil": {"anthropic": now - 1},
                                   "anthropic": aged(700)}), encoding="utf-8")
    recovered = pc.reading("anthropic", data=data, now=now, cache_path=str(cleared), runner=live)
    cleared_blob = json.loads(cleared.read_text(encoding="utf-8"))
    cases.append(("a successful live read clears the transport's cooldown",
                  recovered.get("status") == "available"
                  and "anthropic" not in (cleared_blob.get("_rateLimitedUntil") or {})))

    unsupported = pc.reading("opencode", data=data, now=now, cache_path=str(cache), runner=live)
    cases.append(("explicit unsupported amount source stays distinct",
                  unsupported.get("status") == "unsupported"
                  and unsupported.get("sourceKind") == "unsupported"))

    cases.append(("valid balance envelope passes validation",
                  pc.validate_reading(balance(), "deepseek", "marginal-usd") == []))
    bad = balance()
    bad["quota"] = quota()["quota"]
    cases.append(("quota and balance together are rejected",
                  bool(pc.validate_reading(bad, "deepseek", "marginal-usd"))))
    unsupported = {"schemaVersion": 1, "transport": "box", "costModel": "free", "sourceKind": "unsupported",
                   "observedAt": "2027-01-15T08:00:00Z", "status": "unsupported", "error": None,
                   "liveFailure": None, "quota": None, "balance": None}
    cases.append(("a free route's unsupported reading is valid", pc.validate_reading(unsupported, "box", "free") == []))
    cases.append(("a free route has no amount, so an `available` reading is refused",
                  bool(pc.validate_reading(dict(balance(), transport="box", costModel="free"), "box", "free"))))
    bad_status = quota(status="mystery")
    cases.append(("unknown status is rejected",
                  bool(pc.validate_reading(bad_status, "anthropic", "plan-quota"))))

    cases.append(("a routing window naming a reported row validates",
                  pc.validate_reading(quota(), "anthropic", "plan-quota") == []))
    forged = quota()
    forged["quota"]["routingWindow"] = "monthly"
    cases.append(("a routing window naming no reported row is rejected",
                  bool(pc.validate_reading(forged, "anthropic", "plan-quota"))))
    blank = quota()
    blank["quota"]["routingWindow"] = ""
    cases.append(("a blank routing window is rejected",
                  bool(pc.validate_reading(blank, "anthropic", "plan-quota"))))
    mismatched = quota()
    mismatched["quota"]["windows"][0]["band"] = "Hot"
    cases.append(("an available routing band disagreeing with its named row is rejected",
                  bool(pc.validate_reading(mismatched, "anthropic", "plan-quota"))))
    spent = quota(status="exhausted", band="Exhausted")
    spent["quota"]["windows"][0]["band"] = "Hot"
    cases.append(("Exhausted overrides availability, so a spent capture is no band mismatch",
                  pc.validate_reading(spent, "anthropic", "plan-quota") == []))

    dormant_row = {"name": "five_hour", "usedPercent": 0.0, "resetsAt": None,
                   "windowDurationMins": 300, "pressure": 0.0, "band": "Surplus",
                   "runoutRatio": None}
    dormant = quota()
    dormant["quota"]["windows"].insert(0, dict(dormant_row))
    cases.append(("a dormant row is Surplus at pressure 0 beside a valid routing window",
                  pc.validate_reading(dormant, "anthropic", "plan-quota") == []))
    bandless = quota()
    bandless["quota"]["windows"].insert(0, dict(dormant_row, pressure=None, band=None))
    cases.append(("a bandless row is rejected even at zero use",
                  bool(pc.validate_reading(bandless, "anthropic", "plan-quota"))))
    invalid_active = quota()
    invalid_active["quota"]["windows"].insert(0, dict(dormant_row, usedPercent=1.0,
                                                      pressure=None, band=None))
    cases.append(("positive use cannot hide an uncomputable row behind a valid week",
                  bool(pc.validate_reading(invalid_active, "anthropic", "plan-quota"))))
    banded_no_reset = quota()
    banded_no_reset["quota"]["windows"].insert(0, dict(dormant_row, usedPercent=1.0, pressure=0.1))
    cases.append(("a banded row with use but no reset is rejected",
                  bool(pc.validate_reading(banded_no_reset, "anthropic", "plan-quota"))))
    dormant_only = quota(band="Surplus")
    dormant_only["quota"]["windows"] = [dict(dormant_row)]
    dormant_only["quota"]["routingWindow"] = "five_hour"
    dormant_only["quota"]["bindingWindow"] = "five_hour"
    cases.append(("a dormant-only capture is an available Surplus reading",
                  pc.validate_reading(dormant_only, "anthropic", "plan-quota") == []))

    # Cut from `console_credit_probe.py` run on this machine 2026-11-10 (anthropic-console-secondary),
    # trimmed: a reader that cannot establish the spend states why, and that is not `malformed`.
    unknown = {
        "schemaVersion": 1, "transport": "anthropic", "costModel": "plan-quota",
        "sourceKind": "live", "observedAt": iso(now), "status": "unknown",
        "error": {"kind": "unknown",
                  "message": "credit cycle ended 2026-10-31; the owner's next re-anchor sets the new cycle"},
        "liveFailure": None, "quota": None, "balance": None,
    }
    cases.append(("a reader's stated unknown validates: no quota, a typed reason",
                  pc.validate_reading(unknown, "anthropic", "plan-quota") == []))
    cases.append(("an unknown with no stated reason is rejected",
                  bool(pc.validate_reading(dict(unknown, error={"kind": "unknown", "message": ""}),
                                           "anthropic", "plan-quota"))))
    unknown_cache = root / "unknown.json"
    unknown_cache.write_text(json.dumps({"anthropic": dict(unknown, observedAt=iso(now - 700))}),
                             encoding="utf-8")
    last = getattr(pc, "last_cached", None)
    cases.append(("a stated unknown is never a fresh reading, but it is the plan's last one",
                  pc.cached("anthropic", data=data, now=now, cache_path=str(unknown_cache)) is None
                  and last is not None
                  and (last("anthropic", data=data, now=now, cache_path=str(unknown_cache))
                       or {}).get("status") == "unknown"))
    forget = getattr(pc, "forget", None)
    forget_cache = root / "forget.json"
    forget_cache.write_text(json.dumps({"anthropic": aged(100), "deepseek": balance()}), encoding="utf-8")
    dropped = bool(forget) and forget("anthropic", cache_path=str(forget_cache))
    cases.append(("forget drops one transport's cached reading and keeps its siblings",
                  dropped and sorted(json.loads(forget_cache.read_text(encoding="utf-8"))) == ["deepseek"]))

    # The cache is one file with one entry per transport, written by concurrent probes (a fan-out,
    # a gate preflight, two sessions). The write therefore goes through hooks/_hook_state.py's
    # locked read-modify-write, and a lock that cannot be taken writes NOTHING: a fallback write
    # would drop an entry a sibling probe saved in between.
    lock_cache = root / "locked.json"
    lock_cache.write_text(json.dumps({"deepseek": balance()}), encoding="utf-8")
    cases.append(("a cache write keeps the entry another transport already stored",
                  pc._write_cache(str(lock_cache), "anthropic", quota()) is True
                  and sorted(json.loads(lock_cache.read_text(encoding="utf-8"))) ==
                  ["anthropic", "deepseek"]))
    before = lock_cache.read_text(encoding="utf-8")
    real_loader = pc._load_hook_state
    pc._load_hook_state = lambda: None
    try:
        wrote = pc._write_cache(str(lock_cache), "opencode", quota())
    finally:
        pc._load_hook_state = real_loader
    cases.append(("a cache write with no lock owner writes nothing",
                  wrote is False and lock_cache.read_text(encoding="utf-8") == before))

    # A probe that may refresh a token first gets the refresh turn's time on top of the usage
    # read's, never past the registry's 35 s probe cap.
    timeout_of = getattr(pc, "probe_timeout", None)
    cases.append(("a probe with a refresh pin gets its refresh time on top, capped at 35 s",
                  timeout_of is not None
                  and timeout_of({"timeoutSeconds": 20}) == 20
                  and timeout_of({"timeoutSeconds": 20, "refresh": {"timeoutSeconds": 10}}) == 30
                  and timeout_of({"timeoutSeconds": 20, "refresh": {"timeoutSeconds": 15}}) == 35
                  and timeout_of({"timeoutSeconds": 30, "refresh": {"timeoutSeconds": 15}}) == 35))

    saved_cache = os.environ.pop("PROVIDER_CAPACITY_CACHE", None)
    default_cache = Path(pc._cache_path())
    if saved_cache is not None:
        os.environ["PROVIDER_CAPACITY_CACHE"] = saved_cache
    cases.append(("with no override, every checkout reads one cache in the user's home, since the usage endpoint "
                  "limits the account",
                  Path.home() in default_cache.parents and Path(pc.ROOT) not in default_cache.parents))
    # ---- the launcher's gate fields ---------------------------------------
    # host_band_fields reduces a reading to the band the launcher's floor gate decides on: the
    # routing window's band and pressure, a spent allowance read as Hot, and the floor comparison
    # answered in the same read. capacity_fields reduces the amount gate's six fields.
    band_fields = pc.host_band_fields
    amount_fields = pc.capacity_fields
    cases.append(("host band: the routing band and its pressure pass a Surplus floor",
                  band_fields(quota("available", band="On pace"), "Surplus") ==
                  {"status": "available", "band": "On pace", "pressure": 0.5, "satisfies": 0}))
    cases.append(("host band: the same reading is below a Hot floor",
                  band_fields(quota("available", band="On pace"), "Hot") ==
                  {"status": "available", "band": "On pace", "pressure": 0.5, "satisfies": 1}))
    cases.append(("host band: a required name the roster lacks is invalid",
                  band_fields(quota("available"), "Lukewarm") ==
                  {"status": "available", "band": "On pace", "pressure": 0.5, "satisfies": 2}))
    cases.append(("host band: an empty floor is invalid",
                  band_fields(quota("available"), "") ==
                  {"status": "available", "band": "On pace", "pressure": 0.5, "satisfies": 2}))
    cases.append(("host band: a spent allowance reads Hot/spent",
                  band_fields(quota("exhausted"), "Surplus") ==
                  {"status": "exhausted", "band": "Hot", "pressure": "spent", "satisfies": 0}))
    cases.append(("host band: a dispatch floor reads Hot/dispatch-floor",
                  band_fields(quota("dispatch-floor"), "Surplus") ==
                  {"status": "dispatch-floor", "band": "Hot", "pressure": "dispatch-floor", "satisfies": 0}))
    cases.append(("host band: an unreadable reading names no band and no comparison",
                  band_fields(quota("rate-limited"), "Surplus") ==
                  {"status": "rate-limited", "band": "On pace", "pressure": 0.5, "satisfies": ""}))
    routing = quota("available", band="On pace")
    routing["quota"].update(routingBand="Ahead", routingWindow="thirty_day")
    routing["quota"]["windows"].append({"name": "thirty_day", "pressure": 0.1})
    routing_band = band_fields(routing, "Surplus")
    cases.append(("host band: the routing window's own pressure is the one read",
                  [routing_band["band"], routing_band["pressure"]] == ["Ahead", 0.1]))
    cases.append(("capacity fields: an available plan-quota window",
                  amount_fields(quota("available")) ==
                  {"status": "available", "band": "On pace", "amount": "", "source": "live", "unreadable": 0,
                   "detail": ""}))
    cases.append(("capacity fields: an insufficient balance carries its amount",
                  amount_fields(balance(0)) ==
                  {"status": "insufficient", "band": "", "amount": 0.0, "source": "live", "unreadable": 0,
                   "detail": ""}))
    floor_reading = quota("dispatch-floor")
    floor_reading["quota"]["windows"][0]["dispatchFloorPercent"] = 20
    floor_fields = amount_fields(floor_reading)
    cases.append(("capacity fields: a dispatch floor carries the refusal evidence",
                  {k: floor_fields[k] for k in ("status", "band", "amount", "source", "unreadable")} ==
                  {"status": "dispatch-floor", "band": "On pace", "amount": "", "source": "live", "unreadable": 0}
                  and "dispatch floor" in floor_fields["detail"]))
    unreadable = quota("network-error")
    unreadable["error"] = {"kind": "network", "message": "the meter did not answer"}
    cases.append(("capacity fields: an unreadable meter carries its reason",
                  amount_fields(unreadable) ==
                  {"status": "network-error", "band": "On pace", "amount": "", "source": "live", "unreadable": 1,
                   "detail": "the meter did not answer"}))
    try:
        amount_fields({})
        malformed = False
    except KeyError:
        malformed = True
    cases.append(("capacity fields: a reading with no status is malformed, never empty", malformed))

    # A refused argument exits 2 and prints the shape it accepts and one call that works, like every
    # measured tool.
    for argv in (["host-band"], ["--bogus"]):
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                pc.main(argv)
            refused = None
        except SystemExit as stop:
            refused = stop.code
        cases.append(("a refused provider_capacity argument (%s) names its accepts and example"
                      % " ".join(argv),
                      refused == 2 and "accepts:" in err.getvalue() and "example:" in err.getvalue()))

    if saved_samples is None:
        os.environ.pop("HARNESS_USAGE_SAMPLES", None)
    else:
        os.environ["HARNESS_USAGE_SAMPLES"] = saved_samples
    failed = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print(("ok   " if ok else "FAIL ") + name)
    print("\n%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
