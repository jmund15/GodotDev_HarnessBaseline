"""One per-checkout JSON cache for a hook-state file: `get` reads an entry only when its signature still matches, `put`
stores one under the file's lock and keeps the `keep` most recently stored keys.

A cache holds derived data, so a fault loses only the speed-up: `get` returns None and `put` returns False, never
raises. A file in the old shape (an entry that is no `{signature, payload}` object) reads as a miss and is replaced.
Callers: `_reach.declared` (a root's declarations) and `load_census.artifact_field_sets` (a tree's artifact fields).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_state  # noqa: E402


def _file(name):
    return os.path.join(_hook_state.state_dir(), name)


def get(name, key, signature):
    """The payload stored under `key` when its signature is `signature`, else None."""
    try:
        entry = _hook_state.read_json_salvage(_file(name)).get(key)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if isinstance(entry, dict) and entry.get("signature") == signature and "payload" in entry:
        return entry["payload"]
    return None


def put(name, key, signature, payload, keep):
    """Store `payload` under `key`, newest last, dropping all but the `keep` newest keys. True when written."""
    def update(state):
        for junk in [k for k, v in state.items() if not isinstance(v, dict)]:
            del state[junk]
        state.pop(key, None)
        state[key] = {"signature": signature, "payload": payload}
        for stale in list(state)[:-keep]:
            del state[stale]
    try:
        os.makedirs(_hook_state.state_dir(), exist_ok=True)
        return bool(_hook_state.update_json_locked(_file(name), update)[0])
    except (OSError, ValueError, TypeError):
        return False
