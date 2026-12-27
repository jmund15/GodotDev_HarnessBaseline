"""Re-runnable proof for hooks/budget_posture.py's emission cadence (B5).

The posture line is emitted when it is NEW to the model: first prompt of the session, first
prompt after a compaction, a band change, or a ±0.15 pressure move. The 10-turn heartbeat is
gone — it re-sent text the model still had. Cases feed real UserPromptSubmit payloads and
assert on stdout.

Both temp roots are redirected: HARNESS_HOOK_STATE_DIR for the shared session state, TMP/TEMP/TMPDIR for
the cc-cachestat capture and the hook's own dedupe file. HARNESS_USAGE_SAMPLES redirects the plan-usage
sampler, whose cases follow the cadence cases; HOME/USERPROFILE are planted so the sampler's default
path lands in a temp home, where the last case asserts no spawn fell back to it.

    python3 .claude/tests/test_budget_posture_cadence.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _hook_call  # noqa: E402
# The transport proof's registry copy, whose host probe is planted: a blocking capture never reads the real meter.
from test_budget_posture_transport import REGISTRY  # noqa: E402
HOOKS = os.path.join(HERE, "..", "hooks")
HOOK = os.path.join(HOOKS, "budget_posture.py")
COMPACT_START = os.path.join(HOOKS, "subagent_compaction_rail.py")

SID = "bpc00001"
SEVEN_DAY = 7 * 24 * 3600


def capacity_cache():
    """A cache path that holds no reading, so the plans read cold on any machine."""
    return os.path.join(tempfile.mkdtemp(prefix="bpccache_"), "capacity.json")


def write_capture(tmpdir, session, used_pct):
    """The rate_limits snapshot statusline.py writes every turn."""
    now = time.time()
    path = os.path.join(tmpdir, "cc-cachestat-%s.json" % session)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"rate_limits": {
            "captured_at": now,
            # Half the window elapsed, so pressure == used_percentage / 50.
            "seven_day": {"used_percentage": used_pct, "resets_at": now + SEVEN_DAY / 2},
        }}, fh)


def write_windows(tmpdir, session, used7, used5, captured_at):
    """A capture carrying both windows, stamped `captured_at`."""
    now = time.time()
    path = os.path.join(tmpdir, "cc-cachestat-%s.json" % session)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"rate_limits": {
            "captured_at": captured_at,
            "seven_day": {"used_percentage": used7, "resets_at": now + SEVEN_DAY / 2},
            "five_hour": {"used_percentage": used5, "resets_at": now + 3600},
        }}, fh)


def read_samples(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def default_samples_size(home):
    """The size of the default samples path *as the planted home resolves it*.

    The last case needs this path, not the user's real one: `tools/usage_samples.py:37` resolves
    the default through `~`, and every live session's UserPromptSubmit appends to the user-level
    file (`tools/usage_samples.py:8-13`, account-wide by design). An assertion on the real file
    therefore fails whenever any concurrent session prompts during the proof, and cannot tell that
    write apart from a spawn here that ignored HARNESS_USAGE_SAMPLES. Planting HOME/USERPROFILE
    keeps the check on the spawns this proof makes, and turns a fallback write into a file this
    proof owns.
    """
    path = os.path.join(home, ".claude", "usage_samples.jsonl")
    return os.path.getsize(path) if os.path.exists(path) else None


def sampler_cases(cases, home):
    state = tempfile.mkdtemp(prefix="bpsstate_")
    tmp = tempfile.mkdtemp(prefix="bpstmp_")
    samples = os.path.join(tempfile.mkdtemp(prefix="bpssamples_"), "samples.jsonl")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=state, TMP=tmp, TEMP=tmp, TMPDIR=tmp,
               HOME=home, USERPROFILE=home, PROVIDER_CAPACITY_CACHE=capacity_cache(),
               PYTHONIOENCODING="utf-8", HARNESS_USAGE_SAMPLES=samples, HARNESS_MODEL_REGISTRY=REGISTRY,
               PLANTED_LIVE_READING=os.path.join(tmp, "live.json"))
    for key in ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_TRANSPORT", "ANTHROPIC_BASE_URL"):
        env.pop(key, None)

    captured = time.time() - 5
    write_windows(tmp, "bps00001", 40.0, 12, captured)
    prompt(env, session="bps00001")
    rows = read_samples(samples)
    cases.append(("a fresh capture appends one sample per window",
                  sorted(r.get("window") for r in rows) == ["five_hour", "seven_day"]
                  and all(r.get("provider") == "anthropic" for r in rows)))
    cases.append(("each sample's ts is the capture's captured_at",
                  rows and all(r.get("ts") == captured for r in rows)
                  and {r["window"]: r.get("used") for r in rows} == {"five_hour": 12, "seven_day": 40.0}))

    prompt(env, session="bps00001")
    cases.append(("a repeat of the same capture appends nothing", len(read_samples(samples)) == 2))

    write_windows(tmp, "bps00001", 40.0, 13, time.time() - 2)
    out = prompt(env, session="bps00001")
    cases.append(("a sample lands when the posture emission is deduped",
                  out == "" and len(read_samples(samples)) == 4))

    write_windows(tmp, "bps00001", 41.0, 14, time.time() - 700)
    prompt(env, session="bps00001")
    cases.append(("a capture older than 10 minutes is skipped", len(read_samples(samples)) == 4))

    write_windows(tmp, "bps00001", 41.0, 14, time.time() - 60)
    prompt(env, session="bps00001")
    cases.append(("a capture no newer than the last sample is skipped", len(read_samples(samples)) == 4))

    write_windows(tmp, "bps00001", 42.0, 15, time.time() - 1)
    racers = [subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8")
              for _ in range(2)]
    for proc in racers:
        proc.stdin.write(json.dumps({"session_id": "bps00001", "prompt": "go"}))
        proc.stdin.close()
    for proc in racers:
        proc.wait()
    cases.append(("two concurrent runs on one capture append one sample per window",
                  len(read_samples(samples)) == 6))

    for session in ("bps00003", "bps00004"):
        write_windows(tmp, session, 42.0, 15, time.time() - 1)
    blocker = os.path.join(tempfile.mkdtemp(prefix="bpsblock_"), "a_file")
    with open(blocker, "w", encoding="utf-8") as fh:
        fh.write("not a directory")
    control = prompt(dict(env, HARNESS_USAGE_SAMPLES=os.path.join(
        tempfile.mkdtemp(prefix="bpsctl_"), "samples.jsonl")), session="bps00003")
    broken = prompt(dict(env, HARNESS_USAGE_SAMPLES=os.path.join(blocker, "samples.jsonl")),
                    session="bps00004")
    cases.append(("an unwritable samples path leaves the posture line intact, adding nothing to stdout",
                  control.startswith("[budget-posture]") and broken == control))

    aged = os.path.join(tempfile.mkdtemp(prefix="bpsaged_"), "samples.jsonl")
    now = time.time()
    with open(aged, "w", encoding="utf-8") as fh:
        for ts in (now - 40 * 86400, now - 86400):
            fh.write(json.dumps({"ts": ts, "provider": "anthropic", "window": "seven_day",
                                 "used": 1, "resets_at": ts + 100}) + "\n")
    write_windows(tmp, "bps00005", 43.0, 16, now - 1)
    prompt(dict(env, HARNESS_USAGE_SAMPLES=aged), session="bps00005")
    kept = [r["ts"] for r in read_samples(aged)]
    cases.append(("the first append of a day drops lines older than 35 days",
                  len(kept) == 3 and min(kept) == now - 86400))


def checked_run(args, **kwargs):
    result = subprocess.run(args, **kwargs)
    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode not in (0, 2) or "Traceback (most recent call last)" in combined:
        raise RuntimeError("helper subprocess failed (exit %d): %s" % (
            result.returncode, combined[-1000:]))
    return result


def hook_run(env, payload):
    """The hook's stdout for one payload, called in process; an abnormal exit or a traceback raises."""
    code, out, err, _ = _hook_call.call(HOOK, payload, env=env)
    if code not in (0, 2) or "Traceback" in err:
        raise RuntimeError("budget_posture failed (exit %d): %s" % (code, (out + "\n" + err)[-1000:]))
    return out


def cli_run(env, argv):
    """The `--band` CLI, whose argv branch lives in the module's `__main__`: (exit code, stdout)."""
    r = subprocess.run([sys.executable, HOOK] + argv, capture_output=True, text=True, env=env)
    return r.returncode, r.stdout or ""


def prompt(env, session=SID):
    transcript = os.path.join(env['HARNESS_HOOK_STATE_DIR'], 'dispatch.jsonl')
    with open(transcript, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'Agent', 'input': {'prompt': 'review'}}]}}) + '\n')
    out = hook_run(env, {"session_id": session, "prompt": "next slice", 'transcript_path': transcript})
    return (out or "").strip()


def prompt_bare(env, session):
    """One prompt of a session with no transcript and no dispatch in it."""
    return (hook_run(env, {"session_id": session, "prompt": "next slice"}) or "").strip()


def compact_start(env, session=SID):
    _hook_call.compact_start(COMPACT_START, env, session)


def main():
    home = tempfile.mkdtemp(prefix="bpchome_")
    default_before = default_samples_size(home)
    state = tempfile.mkdtemp(prefix="bpcstate_")
    tmp = tempfile.mkdtemp(prefix="bpctmp_")
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=state, TMP=tmp, TEMP=tmp, TMPDIR=tmp,
               HOME=home, USERPROFILE=home, PROVIDER_CAPACITY_CACHE=capacity_cache(),
               PYTHONIOENCODING="utf-8",
               HARNESS_USAGE_SAMPLES=os.path.join(tempfile.mkdtemp(prefix="bpcsamples_"), "s.jsonl"),
               HARNESS_MODEL_REGISTRY=REGISTRY, PLANTED_LIVE_READING=os.path.join(tmp, "live.json"))
    env.pop("CLAUDE_CODE_ENTRYPOINT", None)
    env.pop("CLAUDE_CODE_TRANSPORT", None)
    env.pop("ANTHROPIC_BASE_URL", None)
    env.pop("CLAUDE_CONFIG_DIR", None)
    cases = []
    for label, source in (
        ("the proof helper rejects an abnormal exit", "raise SystemExit(7)"),
        ("the proof helper rejects a traceback even with exit zero",
         "print('Traceback (most recent call last):')"),
    ):
        try:
            checked_run([sys.executable, "-c", source], capture_output=True, text=True)
            rejected = False
        except RuntimeError:
            rejected = True
        cases.append((label, rejected))

    write_capture(tmp, SID, 40.0)                 # pressure 0.80 -> Surplus
    out = prompt(env)
    cases.append(("the first prompt emits the posture",
                  "[budget-posture]" in out and "7d Surplus: 40% used" in out
                  and "resets in 3d 12h" in out))
    cases.append(("the pace line carries no provider rows or routing advice",
                  "codex" not in out and "orchestration §5" not in out))

    # The pace line reaches the session before its first dispatch: no dispatch, no transcript, still speaks.
    write_capture(tmp, "bpc00020", 40.0)
    out = prompt_bare(env, "bpc00020")
    cases.append(("the first prompt of a session that has dispatched nothing carries the pace line",
                  "[budget-posture]" in out and "anthropic (this session): 7d Surplus: 40% used" in out
                  and "left" not in out))
    cases.append(("and that line is deduped on the next prompt", prompt_bare(env, "bpc00020") == ""))
    write_windows(tmp, "bpc00021", 40.0, 95.0, time.time())
    out = prompt_bare(env, "bpc00021")
    cases.append(("a hot 5-hour window shows its own pace band beside the week",
                  "5h Hot: 95% used, resets in 1h" in out and "7d Surplus: 40% used" in out))

    cases.append(("an unchanged posture is silent on the next prompt", prompt(env) == ""))
    cases.append(("and stays silent — no turn-count heartbeat", prompt(env) == ""))

    write_capture(tmp, SID, 60.0)                 # pressure 1.20 -> Ahead
    out = prompt(env)
    cases.append(("a band change re-emits", "7d Ahead: 60% used" in out))

    compact_start(env)
    out = prompt(env)
    cases.append(("a compaction re-emits the unchanged posture",
                  "[budget-posture]" in out))

    cases.append(("still deduped after that", prompt(env) == ""))

    # A spent week late in its window reads a mid-band pressure (~1.0), but nothing is left:
    # the host line must say Exhausted, as it already does for every other transport.
    now = time.time()
    with open(os.path.join(tmp, "cc-cachestat-bpc00005.json"), "w", encoding="utf-8") as fh:
        json.dump({"rate_limits": {"captured_at": now,
                                   "seven_day": {"used_percentage": 100.0, "resets_at": now + 3600}}}, fh)
    out = prompt(env, session="bpc00005")
    cases.append(("the spent capture's live read runs the planted probe, never the real meter",
                  os.path.exists(os.path.join(tmp, "live.json.probes"))))
    cases.append(("a 100%-used week reads Exhausted, never a pace band",
                  "7d Exhausted: 100% used" in out and "7d On pace" not in out and "7d Surplus" not in out))

    cli_rc, cli_out = cli_run(env, ["--band", "--pressure", "--five-hour", "--session", "bpc00005"])
    cases.append(("the CLI agrees with the spent-week posture instead of reporting On pace",
                  cli_rc == 0 and cli_out.startswith("Exhausted\t")))

    with open(os.path.join(tmp, "cc-cachestat-bpc00006.json"), "w", encoding="utf-8") as fh:
        json.dump({"rate_limits": {"captured_at": now,
                                   "seven_day": {"used_percentage": 99.0,
                                                 "resets_at": now + 22 * 3600}}}, fh)
    out = prompt(env, session="bpc00006")
    cases.append(("99% used with 22 hours left reads Hot",
                  "7d Hot: 99% used, resets in 22h" in out))
    cli_rc, cli_out = cli_run(env, ["--band", "--pressure", "--five-hour", "--session", "bpc00006"])
    parts = cli_out.rstrip("\n").split("\t")
    cases.append(("band CLI prints the four fields: band, 7d pressure and the 5h pair",
                  cli_rc == 0 and len(parts) == 4 and parts[0] == "Hot"))

    with open(os.path.join(tmp, "cc-cachestat-bpc00007.json"), "w", encoding="utf-8") as fh:
        json.dump({"rate_limits": {"captured_at": now,
                                   "seven_day": {"used_percentage": 100.0, "resets_at": now - 10},
                                   "five_hour": {"used_percentage": 10.0,
                                                 "resets_at": now + 3600}}}, fh)
    stale = prompt(env, session="bpc00007")
    cli_rc, cli_out = cli_run(env, ["--band", "--session", "bpc00007"])
    cases.append(("a stale spent week cannot claim Exhausted while the short window is valid",
                  "7d Exhausted" not in stale and "5h" in stale and cli_rc == 3
                  and cli_out.strip() == "unknown"))

    wish = os.path.join(home, ".claude", "plan_first.json")
    os.makedirs(os.path.dirname(wish), exist_ok=True)
    said = []
    for n, body in enumerate(({"plan": "anthropic-secondary", "until": now + 9e5}, {"plan": "anthropic-secondary", "until": now - 1})):
        with open(wish, "w", encoding="utf-8") as fh:
            json.dump(body, fh)
        with open(os.path.join(tmp, "cc-cachestat-bpcwish%d.json" % n), "w", encoding="utf-8") as fh:
            json.dump({"rate_limits": {"captured_at": now, "seven_day": {"used_percentage": 40.0, "resets_at": now + 3e5}}}, fh)
        said.append(prompt(env, session="bpcwish%d" % n))
    os.remove(wish)
    cases.append(("the posture names the plan the owner wants first until its end, and nothing after it",
                  "wants jobs on anthropic-secondary first until" in said[0] and said[1] and "first until" not in said[1]))

    # Negative: no telemetry to read at all.
    empty = tempfile.mkdtemp(prefix="bpcnone_")
    bare = dict(env, TMP=empty, TEMP=empty, TMPDIR=empty)
    cases.append(("no capture on disk emits nothing",
                  prompt(bare, session="bpc00002") == ""))

    sampler_cases(cases, home)
    cases.append(("no run fell back to the default path: the planted ~/.claude/usage_samples.jsonl is unwritten",
                  default_samples_size(home) == default_before))

    spawned = subprocess.run([sys.executable, HOOK], input=json.dumps({"session_id": "bpcspawn", "prompt": "x"}),
                             capture_output=True, text=True, encoding="utf-8", env=env)
    cases.append(("the hook imports and exits 0 from its registered command",
                  spawned.returncode == 0 and "Traceback" not in spawned.stderr))

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
