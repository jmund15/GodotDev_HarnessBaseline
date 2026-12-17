"""Re-runnable proof for orchestration_metrics.unrated_reason: why a row is unrated, read from the row and its
session's rows, never stored.

    python3 .claude/tests/test_orchestration_metrics_archive_facts.py
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "orchestration_metrics.py")

spec = importlib.util.spec_from_file_location("orchestration_metrics_facts_under_test", TOOL)
om = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = om
spec.loader.exec_module(om)


def wf(run, label, effort, outcome, **extra):
    row = {"run": run, "label": label, "workflow": "proof", "model": "proof-model", "effort": effort,
           "requested_effort": effort, "state": "done", "cost": 1000.0, "qcost": 1000.0, "turns": 4}
    if outcome is not None:
        row["outcome"] = outcome
    row.update(extra)
    return row


def side(run, label, model, effort, outcome, usd, **extra):
    row = {"source": "sidecar", "run": run, "label": label, "model": model, "effort": effort,
           "requested_effort": effort, "state": "completed", "cost_usd": usd, "outcome": outcome}
    row.update(extra)
    return row


def main():
    failures, checks = [], []

    def check(ok, label, detail=""):
        checks.append(label)
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
        if not ok:
            failures.append(label + (": " + detail if detail else ""))

    # S7a: unrated_reason — why a row is unrated, read from the row and its session's rows, never stored.
    rated = wf("wf_r", "r1", "medium", "clean")
    unrated = wf("wf_u", "u1", "medium", "unrated")

    def one(row, session=None):
        return om.unrated_reason(row, session if session is not None else [row])

    reasons = [
        ("a sidecar row is rated only with --rate", "sidecar",
         one(side("sidecar-x", "s1", "m-one", "low", "unrated", 1.0))),
        ("a review-engine lens seat needs --mandates", "panel-seat",
         one(dict(unrated, workflow="review-fanout", phase="Review"))),
        ("a review-engine Merge/Verify/Fold step is an engine step", "engine-step",
         one(dict(unrated, workflow="review-fanout", phase="Merge"))),
        ("an unfinished or failed agent is not completed", "not-completed",
         one(dict(unrated, state="exit-1"))),
        ("a row with no recorded effort pin has no effort", "no-effort",
         one(dict(unrated, effort="?"))),
        ("a sampled-out row was deliberately not rated", "sampled-out",
         one(dict(unrated, sampled_out=True))),
        ("a row whose session was never rated is a session-never-rated row", "session-never-rated",
         one(unrated)),
    ]
    for label, expected, got in reasons:
        check(got == expected, "unrated_reason: " + label, "got %r, wanted %r" % (got, expected))
    check(om.unrated_reason(unrated, [unrated, rated]) is None,
          "a row in a rated session with no structural cause carries no reason (it is plain debt)")
    check(sorted({got for _, _, got in reasons}) == sorted(om.UNRATED_REASONS),
          "each unrated_reason value is one of the declared vocabulary", repr(sorted(om.UNRATED_REASONS)))

    return report(failures, len(checks))


def report(failures, total):
    print("\n%d/%d cases pass" % (total - len(failures), total))
    for line in failures:
        print("  FAIL " + line)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
