#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: PreCompact - summarize the conversation transcript at compaction

Writes a structured index of the transcript under logs/transcript_backups/, read from the client's own
transcript file, which keeps every row across compactions. It copies nothing. logs/pre_compact.json
records the live transcript's path beside each summary.

Success is silent. Only a failed summary emits context. `session_context_loader.py` owns the
post-compaction memory reminder. The old context keeps working until the new one begins, so this hook
leaves the compaction-scoped state alone; `subagent_compaction_rail.py` clears it at SessionStart(compact).

A subagent's PreCompact payload carries the parent's session_id and transcript_path; that compaction
is not the parent's, so the hook exits without any of the above (`_hook_state.is_subagent_payload`).

Note: This hook cannot block compaction.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hook_state import is_subagent_payload, log_path
from _transcript_summary import TranscriptSummaryBuilder, write_summary


def summarize(transcript_path: str, trigger: str, session_id: str) -> str | None:
    """The written summary's path, or None."""
    try:
        source = Path(transcript_path)
        if not source.exists():
            return None
        out_dir = Path(log_path("transcript_backups"))
        out_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        session_short = session_id[:8] if session_id else "unknown"
        summary_file = out_dir / f"transcript_{session_short}_{trigger}_{timestamp}.summary.json"
        builder = TranscriptSummaryBuilder(session_id, str(source))
        with open(source, 'r', encoding='utf-8') as src:
            for line in src:
                builder.process_line(line)  # Safe - catches exceptions
        return str(summary_file) if write_summary(str(summary_file), builder.finalize()) else None
    except Exception:
        return None


def log_compaction_event(input_data: dict, summary_path: str | None):
    """Log the compaction event to a JSON file."""
    try:
        log_file = Path(log_path("pre_compact.json"))
        log_file.parent.mkdir(parents=True, exist_ok=True)

        existing = []
        if log_file.exists():
            try:
                existing = json.loads(log_file.read_text())
            except json.JSONDecodeError:
                existing = []

        entry = {
            "timestamp": datetime.now().isoformat(),
            "session_id": input_data.get("session_id", "unknown"),
            "trigger": input_data.get("trigger", "unknown"),
            "transcript_path": input_data.get("transcript_path"),
            "summary_path": summary_path,
        }
        existing.append(entry)

        # Capped to the most recent entries — a full-array rewrite grows unbounded.
        log_file.write_text(json.dumps(existing[-200:], indent=2))

    except Exception:
        pass  # Don't fail the hook on logging errors


def main():
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("{}")
        sys.exit(0)

    if is_subagent_payload(input_data):
        sys.exit(0)

    transcript_path = input_data.get("transcript_path")
    summary_path = None
    if transcript_path:
        summary_path = summarize(transcript_path, input_data.get("trigger", "unknown"),
                                 input_data.get("session_id", ""))

    log_compaction_event(input_data, summary_path)

    if not summary_path:
        print("[compaction-backup] Structured summary unavailable; the original transcript remains the recovery source.")
    sys.exit(0)


if __name__ == "__main__":
    main()
