"""What a wake prints under the line of a job that ended: its result, its verdict and its report. The next message after a wake acts on these without a tail, cat or state-check call.
Every function reads and returns text; none writes.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dispatch_result  # noqa: E402

# A head is what the orchestrator reads to decide whether to open the report: one screen line per field. The
# report path carries the rest.
HEAD_CHARS = 600


def head(value, chars=HEAD_CHARS):
    """`value` on one line, cut at `chars` with the count of the characters left out."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = " ".join(text.split())
    return text if len(text) <= chars else "%s [+%d chars]" % (text[:chars], len(text) - chars)


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _counts(counts):
    return ", ".join("%s %s" % item for item in counts.items()) if isinstance(counts, dict) and counts else ""


def job_lines(job):
    """The indented lines of one ended `job_state.Job`.

    The result is the record's `.claims.json` `result`, else the head of the report `<label>.md` this attempt wrote.
    Verification is the claims file's `verification.status` with its counts, `UNCHECKED` when it holds no verdict. A
    job that wrote in its own checkout gets the call that takes its work, and a brief whose amend file the job never
    read says so."""
    claims_path = job.record + ".claims.json"
    claims, report, result = _json(claims_path), None, None
    if job.fanout:
        path = str(dispatch_result.deliverable_path(job.folder, job.label))
        report = path if os.path.isfile(path) and os.path.getmtime(path) >= (job.began or 0) else None
    if claims is not None:
        result = claims.get("result")
    if result is None and report:
        with open(report, encoding="utf-8", errors="replace") as fh:
            result = fh.read(HEAD_CHARS * 4)
    missing = "no result in %s" if claims is not None else "no %s"
    lines = ["  result: %s" % (head(result) if result not in (None, "") else
                               "none (%s and no deliverable)" % (missing % os.path.basename(claims_path)))]
    nested = (claims or {}).get("verification")
    verdict = nested if isinstance(nested, dict) and "status" in nested else (claims or {})
    status = verdict.get("status")
    if isinstance(status, str) and status != "unavailable":
        counts = _counts(verdict.get("counts"))
        lines.append("  verification: %s%s" % (status, " (%s)" % counts if counts else ""))
    else:
        lines.append("  verification: UNCHECKED (%s)" % ("no claims verdict" if claims is not None
                                                          else "no %s" % os.path.basename(claims_path)))
    if report or claims is not None:
        lines.append("  report: %s" % (report or claims_path))
    if job.workdir:
        lines.append("  take: python3 .claude/tools/dispatch_result.py take %s --label %s" % (job.folder, job.label))
    source = dispatch_result._sidecar_source(job.folder if job.fanout else job.record, job.label)
    unread = dispatch_result.amend_unread(job.brief, source[1]) if job.brief and source else None
    return lines + (["  AMEND UNREAD %s: the job never read this amendment; its work follows the brief alone" % unread]
                    if unread else [])
