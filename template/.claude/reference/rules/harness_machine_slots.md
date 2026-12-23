---
decision: it changes machine-slot admission, a lane count or the proof pool
reach:
  - path: .claude/tools/machine_slots.py
  - path: .claude/tests/test_machine_slots.py
  - path: .claude/tools/semantic_search_idle_proxy.mjs
  - path: .claude/tools/job_proxy.py
---

# Machine work slots: lanes, queue and pool

A run that is one process takes no lane and never waits: a lone proof, a single test file, a one-worker pytest run. An
engine test run and a browser run are one test run each and take none either, because a lane only made them queue behind
wide takes; an engine that must limit its own runs does it in its own runner. A harness run that keeps
several processes busy holds one lane for each, because a process no lane counts loads the machine under another run's
hold and turns its timed tests red. A pytest run holds one per xdist worker (`-n`, `auto` resolved as xdist resolves it),
and any other several-process command names its count (`run --count N`), because `run` can count only pytest workers.
A planted CPU load that fills every core holds them all (`run --count every`, also spelled `--exclusive`), since a
several-process run admitted beside it measures the load, not its own code. That hold keeps out lane takes only: a run
that takes no lane, an engine run included, starts beside it, so a timing red or a timing read on either side may be the
other's load. `broker` with no `--count` holds nothing and answers at once with the core share its
workers may use beside the lanes held now; `broker --count N` holds N. `run` and the
main check loan their lanes to the run (`HARNESS_SLOT_BUDGET=1`), and each proof in it meets a private pool under its own
temp root, so nothing inside a charged run queues for a lane its parent holds.

A full pool queues a take before its proof timeout starts: whole-machine takes first, then the rest in ticket order,
round-robin across callers. A pytest run starts once half the lanes it asks for are free, sized to what it got; every
other take waits for all of its own, because only a pytest run can shrink. The main check and `harness_tests.py` wait no longer than their picked proofs take
one after another by their recorded times, then run them in one process with no lane, a dispatched job's run included:
past that point the wait costs more than the lanes save. A take that waits prints a
`machine slots: queued` line to stderr naming the holders, so a queue never reads as a hang. Inside a dispatched job other than a `gate` job, a take waits one bounded call (`JOB_WAIT_S`), then exits 2 naming the run the job owes its dispatcher; a labelled job's later bounded calls keep its first queue place (`places.json`, for `PLACE_KEPT_S`), so retrying never sends it to the back. A whole-machine take's place (`--exclusive`, `--count every`) also stands in the queue between those calls and holds back what its ticket held back, because the retry would wait out any run admitted in the gap. The job's own takes pass it. It ends when the job is served, after `PLACE_KEPT_S` with no new miss, or, on Windows, when the job's session process (`CLAUDE_PID`) exits. Nested runners spend the parent's lane serially. A
case pool runs as many children as it finds lanes free, without waiting, and one at a time with no lane when it finds
fewer than two.

The Windows pool is `%USERPROFILE%/.claude/.harness_slots`, independent of checkout and proof HOME.
WSL holds Windows handles through a Windows Python broker in that same pool; no separate preview pool.
The recorded width is shared; `HARNESS_MACHINE_SLOTS` requests a width change, which takes effect when no lane is held.
`HARNESS_SLOT_DIR` is for planted proof pools, not a way to add machine capacity.

A background consumer the harness starts (an indexer, a model server) takes only the CPU admitted work leaves free, and
the route follows who waits on it. A consumer whose clock someone reads (a model server a bench arm times) holds lanes
for its life, one per core it keeps busy (`run --count N`): admitted work waits instead of racing it, and its clock
starts after the take. A consumer whose late finish only delays freshness (the semantic-search backend's index refresh)
runs at idle priority and holds no lane, since a lease would queue it behind a long hold and the index would never
refresh.
