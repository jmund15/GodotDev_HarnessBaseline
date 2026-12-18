"""A baseline lock row's status, apart from `baseline_sync` so the proof runner reads it without importing the sync
engine: every module the runner imports is a hub, and a change to a hub widens the main check to a full pass."""
from __future__ import annotations


def entry_status(entry: dict) -> str:
    return str(entry.get("status", "tracked"))


def row_status(lock: dict, relpath: str) -> str | None:
    """A path's status: its row's (matched case-insensitively when no exact key holds), else `local` under the
    lock's `never_ship` prefixes, else None (unjudged). An unjudged path is no decision, so `candidates` lists it
    until `classify` or `judge` records one."""
    files = lock.get("files") or {}
    entry = files.get(relpath)
    if entry is None:
        folded = relpath.casefold()
        entry = next((row for key, row in files.items()
                      if isinstance(key, str) and key.casefold() == folded), None)
    if entry is not None:
        return entry_status(entry)
    if relpath.startswith(tuple(lock.get("never_ship") or ())):
        return "local"
    return None
