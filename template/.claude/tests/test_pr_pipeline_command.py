"""Proof that the shared `/pr_pipeline` and the `pr_pipeline` reader agree, and that the loop runs its own fan-out and merge.

Each hook point `tools/adaptation.py` defines has a row in the command's table; the command reads a point through the
dotted reader. It runs the review fan-out itself (no `/review_pr` or `/merge_pr` command call), merges only on the
owner's word, and never force-pushes.
"""
import re
import sys
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLAUDE / "tools"))
import adaptation  # noqa: E402

COMMANDS = CLAUDE / "commands"


def body_of(name):
    text = (COMMANDS / name).read_text(encoding="utf-8")
    head, _, body = text.removeprefix("---\n").partition("\n---\n")
    return head, body


def test_the_table_names_exactly_the_hook_points_the_reader_defines():
    _, body = body_of("pr_pipeline.md")
    rows = re.findall(r"^\| `(\w+)` \|", body, re.M)
    assert sorted(rows) == sorted(adaptation.PIPELINE_POINTS)


def test_the_command_reads_a_point_through_the_dotted_reader():
    _, body = body_of("pr_pipeline.md")
    assert "adaptation.py get pr_pipeline.<point>" in body


def test_the_command_runs_the_review_fan_out_and_merges_only_on_the_owner_word():
    head, body = body_of("pr_pipeline.md")
    assert "disable-model-invocation: true" in head
    assert "lens_briefs.py prepare" in body
    assert "agents/orchestrator_action_protocol.md" in body
    assert "later_rounds.md" in body
    assert "gh pr merge" in body
    assert "/review_pr <N>" not in body and "/merge_pr <N>" not in body
    assert not re.search(r"git push\s+(--force\b|-f\b)", body)


def test_the_command_grants_the_tools_its_fan_out_and_ledger_calls_need():
    """The nested-fan-out guard derives a fan-out command from its `allowed-tools` grant, so the batch command that
    runs the review fan-out grants `Workflow`; the ledger tools it calls are granted too."""
    head, body = body_of("pr_pipeline.md")
    tools = set(head.split("allowed-tools:", 1)[1].split("\n", 1)[0].replace(" ", "").split(","))
    assert "Workflow" in tools
    for tool in ("review_ledger", "post_check"):
        if re.search(r"python3 \.claude/tools/%s\.py" % tool, body):
            assert "Bash(python3 .claude/tools/%s.py:*)" % tool in tools
