#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: PreToolUse dispatcher for the read/search tool family.

One settings entry runs these checks in order:
  indexed_reference_guard.process — indexed whole-file Read → advise the main session, block a delegate
  file_size_preblock.process — an unbounded Read of a file at or over its ceiling → the head via `updatedInput`

Each check ships in the coding layer and runs only where its file exists. A delegate is not exempt:
per-agent input spend multiplies across a fan-out.

Output contract:
- A block writes stderr and exits 2.
- A rewrite emits `hookSpecificOutput.updatedInput` and exits 0, with its note as `additionalContext`.
- Each sub-hook self-gates on `tool_name`.
- A fault stays fail-open. A present member's import fault names the lost check and repair in
  `additionalContext`; an absent optional member is silent.

Wired in: settings.json hooks.PreToolUse with matcher
"Read|Grep|Glob|Write|WebFetch|WebSearch".
Each sub-hook exposes `process()`; one also registered or invoked directly keeps its own `main()` for a standalone
proof.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _optional_hooks

_IMPORT_ERRORS = {}


def _failed_import(name, exc):
    _IMPORT_ERRORS[name] = '%s: %s' % (type(exc).__name__, exc)
    return None


indexed_reference_guard, file_size_preblock = _optional_hooks.load(
    'indexed_reference_guard', 'file_size_preblock', on_error=_failed_import)

def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    # Index-served references: advise the main session, block a delegate (a discarded context recovers no input).
    index_advisory = None
    try:
        result = indexed_reference_guard.process(input_data) if indexed_reference_guard else None
        if result and result.get("block"):
            sys.stderr.write(str(result["block"]) + "\n")
            sys.exit(2)
        if result:
            index_advisory = result.get("advisory")
    except SystemExit:
        raise
    except Exception:
        pass

    # Large-file clamp: the one member that rewrites the call.
    rewrite, rewrite_note = None, None
    try:
        result = file_size_preblock.process(input_data) if file_size_preblock else None
        if result:
            rewrite, rewrite_note = result["rewrite"], result["note"]
    except Exception:
        pass

    faults = ['%s failed to import (%s); its checks do not run. Repair hooks/%s.py.' % (name, error, name)
              for name, error in _IMPORT_ERRORS.items()]
    context = "\n".join(c for c in (*faults, index_advisory, rewrite_note) if c)
    if rewrite or context:
        output = {"hookEventName": "PreToolUse"}
        if rewrite:
            output["updatedInput"] = dict(rewrite)
        if context:
            output["additionalContext"] = context
        sys.stdout.write(json.dumps({"hookSpecificOutput": output}))

    sys.exit(0)


if __name__ == "__main__":
    main()
