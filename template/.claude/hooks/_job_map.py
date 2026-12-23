"""The `## Job map` section of a plan file, read in one place (`skills/_brainstorm_shared/plan_file_format.md`).

The plan format requires the section and states its table: one row per slice, its write set among the columns.
`tools/lens_briefs.py` reads it: a plan without the section is refused, and the paths it names feed the fix history.

Standard library only: a hook imports it.
"""
import re

JOB_MAP_HEADING = r"^#{2,6}\s*(?:\d+(?:\.\d+)*\.?\s+)?Job map\b"
JOB_MAP_RE = re.compile(JOB_MAP_HEADING, re.IGNORECASE | re.MULTILINE)
JOB_MAP_SECTION_RE = re.compile(JOB_MAP_HEADING + r".*?(?=^#{1,6}\s|\Z)", re.IGNORECASE | re.MULTILINE | re.DOTALL)


def has_job_map(text):
    """True when `text` has a `## Job map`-style heading (levels 2 to 6, case-insensitive, a section number allowed)."""
    return JOB_MAP_RE.search(text or "") is not None
