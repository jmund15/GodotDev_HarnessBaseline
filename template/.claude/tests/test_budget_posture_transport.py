#!/usr/bin/env python3
"""Proof for hooks/budget_posture.py's pace line, the owner lean line and its gate CLI.

The hook is the Anthropic host plan's pace line alone: each window prints its own pace band,
used percent and time to reset (`5h Hot: 85% used, resets in 3h 26m`), with no plan-level heading
band, provider rows, warm or routing advice. The owner's lean posture (`spend_mode`) is data the
line reports when set; the offer to set it left with the other routing advice. `--band` keeps its
gate fields unchanged.

Fixture strategy follows test_budget_posture_cadence.py: the real hook through the seam with
HARNESS_HOOK_STATE_DIR and TMP/TEMP/TMPDIR redirected. The host seat is the default; a provider
seat (`CLAUDE_CODE_TRANSPORT`) emits no Anthropic pace line.

    python3 .claude/tests/test_budget_posture_transport.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

from _display_words import banned_in

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_call  # noqa: E402

# The hook's plan-usage sampler writes here, never to the real ~/.claude/usage_samples.jsonl.
os.environ["HARNESS_USAGE_SAMPLES"] = os.path.join(tempfile.mkdtemp(prefix="bpt_samples_"), "samples.jsonl")
# The fixtures expect the default login as the host plan; a proof run from a secondary-plan session must not change it.
os.environ.pop("CLAUDE_CONFIG_DIR", None)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "budget_posture.py")
COMPACT_START = os.path.join(HERE, "..", "hooks", "subagent_compaction_rail.py")
SEVEN_DAY = 7 * 24 * 3600


def env_for(tmp, state, **extra):
    """The hook environment: all temp roots planted, the host seat by default."""
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=state, TMP=tmp, TEMP=tmp, TMPDIR=tmp,
               PYTHONIOENCODING="utf-8", PROVIDER_CAPACITY_CACHE=os.path.join(tmp, "pc.json"),
               HARNESS_USAGE_SAMPLES=os.path.join(tmp, "samples.jsonl"))
    for key in ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_TRANSPORT", "ANTHROPIC_BASE_URL",
                "HARNESS_MODEL_REGISTRY", "CLAUDE_CONFIG_DIR"):
        env.pop(key, None)
    env.update(extra)
    return env


def write_capture(tmpdir, session, used7=45.0, used5=30.0, reset7=None, reset5=None):
    now = time.time()
    reset7 = now + SEVEN_DAY / 2 if reset7 is None else reset7(now)
    reset5 = now + 5 * 3600 / 2 if reset5 is None else reset5(now)
    with open(os.path.join(tmpdir, "cc-cachestat-%s.json" % session), "w", encoding="utf-8") as fh:
        json.dump({"rate_limits": {
            "captured_at": now,
            "seven_day": {"used_percentage": used7, "resets_at": reset7},
            "five_hour": {"used_percentage": used5, "resets_at": reset5},
        }}, fh)


def hook_run(env, payload):
    """The hook's stdout for one payload, called in process; an abnormal exit or a traceback raises."""
    code, out, err, _ = _hook_call.call(HOOK, payload, env=env)
    if code not in (0, 2) or "Traceback" in err:
        raise RuntimeError("budget_posture failed (exit %d): %s" % (code, (out + "\n" + err)[-1000:]))
    return (out or "").strip()


def prompt(env, session, extra=None):
    return hook_run(env, dict({"session_id": session, "prompt": "go"}, **(extra or {})))


def fresh(session, used7=45.0, used5=30.0, **extra):
    root = tempfile.mkdtemp(prefix="bpttmp_")
    state = tempfile.mkdtemp(prefix="bptstate_")
    write_capture(root, session, used7, used5)
    return env_for(root, state, **extra)


def cli_run(env, argv):
    r = subprocess.run([sys.executable, HOOK] + argv, capture_output=True, text=True, env=env, timeout=60)
    return (r.stdout or "").rstrip("\r\n"), r.returncode


def line_cases():
    cases = []

    out = prompt(fresh("bpt00001", 50.0, 30.0), "bpt00001")
    expected = ("[budget-posture] anthropic (this session): 7d On pace: 50% used, resets in 3d 12h; "
                "5h Surplus: 30% used, resets in 2h 30m")
    cases.append(("the first prompt emits the host plan's pace line in the approved wording", out == expected, out))
    cases.append(("the line carries no retired display dialect", not banned_in(out), banned_in(out)))
    cases.append(("no line says quota left or percent to go", " left" not in out and "% to go" not in out, out))

    out = prompt(fresh("bpt00002", 95.0, 60.0), "bpt00002")
    cases.append(("each window carries its own pace band and the plan heading carries none",
                  "anthropic (this session): 7d Hot: 95% used, resets in 3d 12h; "
                  "5h Ahead: 60% used, resets in 2h 30m" in out
                  and "(this session) Hot:" not in out and "(this session) Ahead:" not in out, out))

    out = prompt(fresh("bpt00003", 45.0, 45.0), "bpt00003")
    cases.append(("equal-band windows both show their own figures",
                  out.count("7d On pace: 45% used, resets in 3d 12h") == 1
                  and out.count("5h On pace: 45% used, resets in 2h 30m") == 1, out))

    env = fresh("bpt00004")
    tmp = env["TMP"]
    first = prompt(env, "bpt00004")
    cases.append(("a band and pace line emits once per change",
                  "[budget-posture]" in first and prompt(env, "bpt00004") == ""))
    write_capture(tmp, "bpt00004", 60.0, 30.0)
    moved = prompt(env, "bpt00004")
    cases.append(("a window's band change re-emits the line",
                  "7d Ahead: 60% used" in moved and "[budget-posture]" in moved, moved))
    _hook_call.compact_start(COMPACT_START, env, "bpt00004")
    cases.append(("a compaction re-emits the unchanged line",
                  prompt(env, "bpt00004") == moved))

    out = prompt(fresh("bpt00005", 100.0, 100.0), "bpt00005")
    cases.append(("a spent window reads Exhausted, never a pace band",
                  "7d Exhausted: 100% used" in out and "5h Exhausted: 100% used" in out
                  and "On pace" not in out and "Surplus" not in out, out))

    out = prompt(fresh("bpt00006", 45.0, 30.0, CLAUDE_CODE_TRANSPORT="codex"), "bpt00006")
    cases.append(("a provider seat emits no Anthropic pace line", out == "", out))

    # No capture and malformed capture: fail open and say nothing.
    empty = tempfile.mkdtemp(prefix="bptempty_")
    cases.append(("no capture emits nothing",
                  prompt(env_for(empty, tempfile.mkdtemp(prefix="bptst_")), "bpt00007") == ""))
    with open(os.path.join(empty, "cc-cachestat-bpt00008.json"), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    cases.append(("a malformed capture emits nothing",
                  prompt(env_for(empty, tempfile.mkdtemp(prefix="bptst_")), "bpt00008") == ""))
    return cases


def cli_cases():
    cases = []
    tmp = tempfile.mkdtemp(prefix="bptcli_")
    env = env_for(tmp, tempfile.mkdtemp(prefix="bptclistate_"))
    write_capture(tmp, "bptown01", 90.0, 30.0)
    old_time = time.time() - 3600
    os.utime(os.path.join(tmp, "cc-cachestat-bptown01.json"), (old_time, old_time))
    write_capture(tmp, "bptpeer1", 45.0, 30.0)
    write_capture(tmp, "bptno5h1", 45.0, 30.0)
    # Drop the five-hour window from the absent-5h capture.
    path = os.path.join(tmp, "cc-cachestat-bptno5h1.json")
    with open(path, encoding="utf-8") as fh:
        blob = json.load(fh)
    del blob["rate_limits"]["five_hour"]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(blob, fh)
    fld_tmp = tempfile.mkdtemp(prefix="bptclifld_")
    fld_env = env_for(fld_tmp, tempfile.mkdtemp(prefix="bptclifldstate_"))
    write_capture(fld_tmp, "bptfld002", 45.0, 30.0)
    write_capture(fld_tmp, "bptfld003", 90.0, 30.0)

    out, code = cli_run(env, ["--band", "--pressure", "--session", "bptown01"])
    cases.append(("`--band --pressure --session <id>` reads that session's capture, not the newest file",
                  code == 0 and out == "Hot\t1.80", "%r/%d" % (out, code)))
    out, code = cli_run(env, ["--band", "--pressure", "--five-hour", "--session", "bptown01"])
    parts = out.split("\t")
    ratio = float(parts[4]) if len(parts) == 5 else None
    cases.append(("`--five-hour` keeps four fields and appends the weekly run-out ratio",
                  code == 0 and parts[:3] == ["Hot", "1.80", "0.60"] and len(parts) == 5
                  and ratio is not None and 0.10 <= ratio <= 0.12, repr(parts)))
    out, code = cli_run(env, ["--band", "--pressure", "--session", "bptmissing"])
    cases.append(("a session with no capture falls back to the newest one",
                  code == 0 and out.endswith("\t0.90"), "%r/%d" % (out, code)))
    out, code = cli_run(env, ["--band", "--pressure", "--five-hour", "--session", "bptno5h1"])
    cases.append(("an absent 5h window leaves both 5h fields empty",
                  code == 0 and out.split("\t") == ["On pace", "0.90", "", ""], repr(out)))
    out, code = cli_run(fld_env, ["--band", "--pressure", "--five-hour", "--used", "--session", "bptfld002"])
    parts = out.split("\t")
    cases.append(("`--used` appends the 5h used percent as the sixth field",
                  code == 0 and len(parts) == 6 and parts[2] == "0.60" and parts[4] == "" and parts[5] == "30.0",
                  repr(parts)))
    out, code = cli_run(fld_env, ["--band", "--pressure", "--five-hour", "--used", "--session", "bptfld003"])
    parts = out.split("\t")
    cases.append(("`--used` keeps the run-out ratio in its own slot when the week is headroom-Hot",
                  code == 0 and len(parts) == 6 and parts[4] != "" and parts[5] == "30.0", repr(parts)))
    out, code = cli_run(env, ["--band", "--transport", "nosuchtransport"])
    cases.append(("`--transport <unknown>` says `unregistered`/4, distinct from `unknown`/3",
                  out == "unregistered" and code == 4, "%r/%d" % (out, code)))
    out, code = cli_run(env, ["--band", "--transport"])
    cases.append(("`--transport` with no name fails closed", out == "unknown" and code == 3, "%r/%d" % (out, code)))

    # An absent or expired capture: bare --band exits 3 with `unknown`.
    none_tmp = tempfile.mkdtemp(prefix="bptnone_")
    out, code = cli_run(env_for(none_tmp, tempfile.mkdtemp(prefix="bptnst_")), ["--band"])
    cases.append(("bare `--band` with no capture exits 3 with unknown",
                  out == "unknown" and code == 3, "%r/%d" % (out, code)))
    return cases


# ---- the owner's lean spend posture: data the line reports ----
SPEND_SID = "bptspend1"
SPEND_QUOTE = "Build job J3 of the lean-spend plan --lean"
SPEND_FUTURE = "2031-01-01T00:00:00Z"
SPEND_PAST = "2026-01-01T00:00:00Z"
SPEND_LINE = ("spend: lean (owner, session, until %s) — pin rule: orchestration reference "
              "spend_lean.md; rows: model_registry.py for-role <tier>")


def spend_owner_row(uuid, text):
    return {"type": "user", "uuid": uuid, "parentUuid": None, "isSidechain": False, "promptSource": "sdk",
            "entrypoint": "sdk-cli", "userType": "external", "sessionId": SPEND_SID,
            "timestamp": "2026-10-11T00:54:07.277Z", "message": {"role": "user", "content": text}}


def owner_environ(environ):
    return {key: value for key, value in environ.items()
            if not (key.startswith(("CLAUDE_CODE_", "SIDECAR_")) and key != "CLAUDE_CODE_EXECPATH")}


class SpendSession:
    """One planted session: shared hook-state and TMP across prompts, and the owner's quote in a transcript."""

    def __init__(self, sm):
        self.sm = sm
        self.root = tempfile.mkdtemp(prefix="bptspend_")
        self.state = os.path.join(self.root, "state")
        self.tmp = os.path.join(self.root, "tmp")
        os.makedirs(self.tmp)
        self.transcript = os.path.join(self.root, "owner.jsonl")
        with open(self.transcript, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(spend_owner_row("bptspend-owner-1", SPEND_QUOTE)) + "\n")

    def _in_state(self, fn):
        saved = dict(os.environ)
        planted = owner_environ(saved)
        os.environ.clear()
        os.environ.update(planted, HARNESS_HOOK_STATE_DIR=self.state)
        try:
            return fn()
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def set(self, mode, until=None):
        return self._in_state(lambda: self.sm.set_spend(mode, until=until, session_id=SPEND_SID,
                                                        transcript=self.transcript))

    def clear(self):
        return self._in_state(lambda: self.sm.clear_spend(session_id=SPEND_SID))

    def compact(self):
        sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
        import _hook_state
        return self._in_state(lambda: _hook_state.clear_compaction_keys(SPEND_SID))

    def prompt(self, used_pct=45.0, capture=True):
        if capture:
            write_capture(self.tmp, SPEND_SID, used_pct, 30.0)
        else:
            for name in os.listdir(self.tmp):
                if name.startswith("cc-cachestat-"):
                    os.remove(os.path.join(self.tmp, name))
        env = owner_environ(env_for(self.tmp, self.state))
        return hook_run(env, {"session_id": SPEND_SID, "prompt": "go"})


def spend_cases():
    cases = []

    def case(name, ok, detail=""):
        cases.append((name, bool(ok), detail))

    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import spend_mode as sm

    s = SpendSession(sm)
    s.set("lean", SPEND_FUTURE)
    out = s.prompt()
    case("lean set: the line reports the owner's directive with its owner, scope, expiry and pointers",
         SPEND_LINE % SPEND_FUTURE in out, out)
    emitted = [line for line in out.splitlines() if "spend: lean" in line]
    case("lean set: the emitted lean line carries no banned display word",
         len(emitted) == 1 and not banned_in(emitted[0]), (emitted, banned_in(" ".join(emitted))))

    s = SpendSession(sm)
    s.set("lean", SPEND_PAST)
    out = s.prompt()
    out2 = s.prompt()
    case("lean past its until: one `expired` line, then no spend line",
         ("spend: lean expired %s" % SPEND_PAST) in out and "spend: lean (owner" not in out
         and "spend:" not in out2, (out, out2))

    s = SpendSession(sm)
    out = s.prompt(used_pct=45)
    case("normal at Surplus: no spend line", "spend:" not in out, out)

    s = SpendSession(sm)
    out = s.prompt(used_pct=90)
    case("normal on a Hot plan: the hook offers no lean, only the pace line",
         "spend:" not in out and "lean available" not in out and "7d Hot: 90% used" in out, out)

    s = SpendSession(sm)
    s.set("lean", SPEND_FUTURE)
    out = s.prompt(used_pct=90)
    case("lean set on a Hot plan: the lean line reports the directive beside the pace line",
         SPEND_LINE % SPEND_FUTURE in out and "lean available" not in out, out)

    s = SpendSession(sm)
    out1 = s.prompt()
    out2 = s.prompt()
    s.set("lean", SPEND_FUTURE)
    out3 = s.prompt()
    out4 = s.prompt()
    case("set mid-session, band unchanged: the lean line emits once and the pace line stays silent",
         "budget-posture] anthropic" in out1 and out2 == ""
         and SPEND_LINE % SPEND_FUTURE in out3 and "anthropic (this session)" not in out3
         and out4 == "", (out1, out2, out3, out4))

    s = SpendSession(sm)
    s.set("lean", SPEND_FUTURE)
    out = s.prompt(capture=False)
    case("no rate-limit telemetry: the owner's lean line still reports",
         SPEND_LINE % SPEND_FUTURE in out and "anthropic (this session)" not in out, out)

    s = SpendSession(sm)
    s.set("lean", SPEND_FUTURE)
    s.prompt()
    s.prompt()
    s.compact()
    out = s.prompt()
    case("lean set, then a compaction: the next prompt re-emits the lean line",
         SPEND_LINE % SPEND_FUTURE in out, out)

    s = SpendSession(sm)
    s.set("lean", SPEND_FUTURE)
    s.prompt()
    s.clear()
    out = s.prompt()
    case("clear after lean: the next prompt carries no lean line", "spend: lean" not in out, out)
    case("clear after lean: one `lean cleared` line, then silence",
         "spend: normal (lean cleared)" in out and "lean cleared" not in s.prompt(), out)
    return cases


def main():
    cases = line_cases() + cli_cases() + spend_cases()
    failures = [name for name, ok, *_ in cases if not ok]
    for row in cases:
        name, ok = row[0], row[1]
        detail = row[2] if len(row) > 2 else ""
        print("%s %s%s" % ("ok  " if ok else "FAIL", name, (": " + str(detail)) if not ok and detail else ""))
    print("\n%d/%d passed" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
