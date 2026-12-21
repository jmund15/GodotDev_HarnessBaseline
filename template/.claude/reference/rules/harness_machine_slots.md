---
decision: it changes machine-slot admission, a lane count or the proof pool
reach:
  - path: .claude/tools/machine_slots.py
  - path: .claude/scripts/_slot_bootstrap/**
  - path: .claude/tests/test_machine_slots.py
  - path: .claude/tools/semantic_search_idle_proxy.mjs
  - path: .claude/scripts/local_llama_sidecar.sh
---

# Machine work slots: lanes, reserve, queue and pool

A run holds one lane per process it keeps busy at once, because a process no lane counts loads the machine under
another run's hold and turns its timed tests red: a pytest run one per xdist worker (`-n`, `auto` resolved as xdist
resolves it, one lane without workers), a planted CPU load that fills every core all of them, the reserve
included (`run --count every`), since any run admitted beside it measures the load, not its own code. `run` and the main check take those lanes and loan them to the run (`HARNESS_SLOT_BUDGET=1`), and
each proof in it meets a private pool under its own temp root, so nothing inside a charged run queues for a lane its
parent holds. `harness_tests.py` is a coordinator that admits each proof itself, and `run` passes it through with no lane.
A pool keeps `RESERVE` lanes that only a one-lane take may hold, so a single proof run never queues behind a long
hold. A whole-machine take (`--exclusive`, a serial proof) collects every other lane;
a wide take and a case pool's borrowed extra never collect a reserved lane. A wide take that wants more than half the general lanes leaves up to a quarter of them (`yield_cap`) for the one-lane takes queued behind it, so one project's gate cannot hold every lane another's bounded work needs. An every-lane take (`--count every`)
collects the reserve too, and while it is next in line or holds the pool no one-lane take is admitted.
A full pool queues work before its proof timeout starts: whole-machine takes first, then the rest, each in arrival
order, while a one-lane take behind them also takes a free reserved lane. A take that waits prints a
`machine slots: queued` line to stderr naming the holders, so a queue never reads as a hang. Inside a dispatched job other than a `gate` job, a take waits one bounded call (`JOB_WAIT_S`), then exits 2 naming the run the job owes its dispatcher; a labelled job's later bounded calls keep its first queue place (`places.json`, for `PLACE_KEPT_S`), so retrying never sends it to the back. A whole-machine take's place (`--exclusive`, `--count every`) also stands in the queue between those calls and holds back what its ticket held back, because the retry would wait out any run admitted in the gap. The job's own takes pass it. It ends when the job is served, after `PLACE_KEPT_S` with no new miss, or, on Windows, when the job's session process (`CLAUDE_PID`) exits. Nested runners spend the parent's lane serially;
case pools borrow extra lanes only when free.

The Windows pool is `%USERPROFILE%/.claude/.harness_slots`, independent of checkout and proof HOME.
WSL holds Windows handles through a Windows Python broker in that same pool; no separate preview pool.
The recorded width is shared; `HARNESS_MACHINE_SLOTS` requests a width change, which takes effect when no lane is held.
`HARNESS_SLOT_DIR` is for planted proof pools, not a way to add machine capacity.

A background consumer the harness starts (an indexer, a model server) takes only the CPU admitted work leaves free, and
the route follows who waits on it. A consumer whose clock someone reads (a model server a bench arm times) holds lanes
for its life, one per core it keeps busy (`run --count N`): admitted work waits instead of racing it, and its clock
starts after the take. A consumer whose late finish only delays freshness (the semantic-search backend's index refresh)
runs at idle priority and holds no lane, since a lease would queue it behind a long hold and the index would never
refresh. A slow proof run names its load: each main-check pass writes the machine's busy share and the cores that ran
outside the pass to `close.json` (`load`) and to its exit line.
